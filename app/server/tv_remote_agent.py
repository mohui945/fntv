#!/usr/bin/env python3
"""手机遥控器 —— TV 端控制代理。

M0 先用独立进程验证"手机 → 面板/代理 → xdotool → X11 → 启动器"这条链路，
M1 再把这个模块挂进 fnos-tv-launcher（QLocalServer 版），接口保持不变。

用法（在 TV 会话里跑，需要 DISPLAY 指向 :0，且以会话用户身份运行）：
    DISPLAY=:0 python3 tv_remote_agent.py --port 18690 --token-file /tmp/tv-remote-token

协议：POST /cmd，body 为单条 JSON，响应单条 JSON：
    {"t":"key","k":"up|down|left|right|ok|back|menu","hold":0}
    {"t":"pointer","dx":12,"dy":-8}
    {"t":"click","n":1|2}
    {"t":"scroll","dy":-2}
    {"t":"home"}
    {"t":"volume","v":"up|down|mute"}
    {"t":"voice"}
    {"t":"open","name":"红果TV"}
    {"t":"state"}

安全：只接受带 X-Tv-Token 的请求；token 从文件读，默认监听 0.0.0.0 供局域网
调试。M1 起改为 Unix socket + 面板转发，外部不再需要这个端口。

和启动器的分工：按键/指针这类纯 X11 动作在这里用 xdotool 做；home / volume /
voice / open 牵涉到"当前页面、焦点、音量 OSD、应用目录"，只有启动器自己知道，
所以转发到它的控制 socket（CTL_SOCKET，一行 JSON 进一行 JSON 出）。
"""


from __future__ import annotations

import argparse
import ctypes
import glob
import json
import os
import queue
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
# 端口/接口来自公共契约包（仓库 app/lib，装机 /usr/local/bin）
_REPO_LIB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib")
for _cand in ("/usr/local/bin", "/usr/lib/fntv/python", _REPO_LIB,
              os.path.dirname(os.path.abspath(__file__))):
    if os.path.isdir(os.path.join(_cand, "fntv_contracts")):
        if _cand not in sys.path:
            sys.path.insert(0, _cand)
        break
from fntv_contracts import api as C_API, paths as C_PATHS, ports as C_PORTS

KEY_MAP = {
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    "ok": "Return",
    "enter": "Return",
    "backspace": "BackSpace",
    "back": "Escape",
    "menu": "Menu",
}

POINTER_LEASE_SEC = 8.5
_POINTER = {"mode": "off", "sid": "", "at": 0.0}
_POINTER_LOCK = threading.Lock()

MAX_HOLD_MS = 3000
DISCOVER_PORT = C_PORTS.REMOTE_DISCOVERY
DISCOVER_MAGIC = "fnos-tv-discover"
DISCOVER_REPLY = "fnos-tv-here"
_AGENT_STARTED = time.time()

# 与 fnos-tv-launcher.py 里的 CTL_SOCKET 必须一致（QLocalServer 落在 /tmp 下）
CTL_SOCKET = "/tmp/fnos-tv-ctl-%d" % os.getuid()
# 启动器暴露的语音 socket：TV 自己没有麦克风，识别结果从这儿交回去执行
VOICE_SOCKET = "/tmp/fnos-tv-voice-%d" % os.getuid()
VOICE_SCRIPT = "/usr/local/bin/fnos-tv-voice-input.py"
MAX_VOICE_BYTES = 4 * 1024 * 1024


def _run(args, timeout=3):
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        return exc


def _screen_off():
    """内核 DRM 侧显示器输出是不是关着（只认已连接的输出）。"""
    for path in sorted(glob.glob("/sys/class/drm/card*-*/dpms")):
        try:
            with open(os.path.join(os.path.dirname(path), "status"),
                      encoding="ascii") as fh:
                if fh.read().strip() != "connected":
                    continue
            with open(path, encoding="ascii") as fh:
                return fh.read().strip().lower() == "off"
        except OSError:
            continue
    return False


def _wake_before_input():
    """手机按键/指针进来前先把屏拉亮。

    息屏后 X 的第一下输入经常只用来唤醒 DPMS，XTest 注入的 xdotool 事件在
    这一下里可能被吞掉：手机端回 ok、电视却还是黑的，用户要连按两三次。
    这里在注入之前直接 xset 拉亮（只读 sysfs 判一次，亮着就什么都不做），
    随后 xdotool 的事件一定落在已经点亮的 CRTC 上；启动器那头会按
    内核态 Off->On 的跳变补一次整窗重绘。
    """
    if not _screen_off():
        return
    # 新版 cage/Xwayland 会话没有 DPMS 扩展，xset 是空操作；必须让启动器
    # 通过 cage 控制 socket 重新 enable 输出，否则黑屏时在原生应用/直播里
    # 按遥控键，事件送到了应用却永远看不到画面。
    try:
        _ctl({"t": "wake"}, timeout=2.0)
    except Exception:  # noqa: BLE001
        pass
    for cmd in (["xset", "dpms", "force", "on"], ["xset", "s", "reset"]):
        try:
            subprocess.run(cmd, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=2)
        except (OSError, subprocess.SubprocessError):
            pass


def _xdo(args, timeout=3):
    """跑一条 xdotool，返回 (ok, 错误描述)。

    必须看 returncode：xdotool 拿不到 X 权限时是"正常退出但报错"的写法，
    以前只 catch 异常，于是每个键都回 ok:true 而电视毫无反应 —— 手机端看到
    全绿，实际一下都没送到，是最难查的那类假成功。
    """
    r = _run(["xdotool"] + args, timeout=timeout)
    if isinstance(r, Exception):
        return False, "xdotool_failed: %s" % (r,)
    if r.returncode != 0:
        msg = (r.stderr or r.stdout or "").strip() or "rc=%d" % r.returncode
        return False, msg
    return True, ""


class _InputWorker:
    """单线程串行输入注入：持久 X 连接 + libXtst/libxdo。

    高频指针移动如果每次 fork 一个 xdotool，进程启动和 X 连接开销会让
    移动发飘、点击和移动乱序。这里固定一个工作线程，按队列顺序执行所有
    指针/文本/按键注入；原生库不可用时自动退回同线程里的 xdotool，避免
    出现假成功（老路径拿不到 X 也回 ok）。
    """

    def __init__(self):
        self._q = queue.Queue()
        self._thread = None
        self._lock = threading.Lock()
        self._x11 = None
        self._xtst = None
        self._dpy = None
        self._xdo = None
        self._init_err = ""

    def _ensure_thread(self):
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(target=self._run, name="tv-input-worker",
                                            daemon=True)
            self._thread.start()

    def _init_native(self):
        if self._dpy is not None or self._init_err:
            return
        try:
            x11 = ctypes.CDLL("libX11.so.6")
            xtst = ctypes.CDLL("libXtst.so.6")
            x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
            x11.XOpenDisplay.restype = ctypes.c_void_p
            x11.XFlush.argtypes = [ctypes.c_void_p]
            x11.XStringToKeysym.argtypes = [ctypes.c_char_p]
            x11.XStringToKeysym.restype = ctypes.c_ulong
            x11.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
            x11.XKeysymToKeycode.restype = ctypes.c_uint
            xtst.XTestFakeRelativeMotionEvent.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                                           ctypes.c_int, ctypes.c_ulong]
            xtst.XTestFakeRelativeMotionEvent.restype = ctypes.c_int
            xtst.XTestFakeButtonEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                                                  ctypes.c_int, ctypes.c_ulong]
            xtst.XTestFakeButtonEvent.restype = ctypes.c_int
            xtst.XTestFakeKeyEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                                               ctypes.c_int, ctypes.c_ulong]
            xtst.XTestFakeKeyEvent.restype = ctypes.c_int
            dpy = x11.XOpenDisplay(None)
            if not dpy:
                raise RuntimeError("XOpenDisplay failed")
            self._x11, self._xtst, self._dpy = x11, xtst, dpy
        except Exception as exc:  # noqa: BLE001
            self._init_err = "xtst_unavailable: %r" % (exc,)
            self._x11 = None
        # libxdo 只负责中文/Unicode 文本，不影响指针路径
        try:
            xdo = ctypes.CDLL("libxdo.so.3")
            xdo.xdo_new.argtypes = [ctypes.c_char_p]
            xdo.xdo_new.restype = ctypes.c_void_p
            xdo.xdo_enter_text_window.argtypes = [ctypes.c_void_p, ctypes.c_ulong,
                                                   ctypes.c_char_p, ctypes.c_uint]
            xdo.xdo_enter_text_window.restype = ctypes.c_int
            xdo.xdo_free.argtypes = [ctypes.c_void_p]
            h = xdo.xdo_new(None)
            if h:
                self._xdo = (xdo, h)
        except Exception:
            self._xdo = None

    def _run(self):
        self._init_native()
        while True:
            item = self._q.get()
            if item is None:
                return
            kind, args, box, ev = item
            try:
                box["result"] = self._exec(kind, args)
            except Exception as exc:  # noqa: BLE001
                box["error"] = str(exc) or repr(exc)
            finally:
                ev.set()

    def submit(self, kind, args=(), timeout=2.0):
        self._ensure_thread()
        box, ev = {}, threading.Event()
        self._q.put((kind, args, box, ev))
        if not ev.wait(timeout):
            return False, "input_timeout"
        if "error" in box:
            return False, box["error"]
        return box.get("result", (True, {}))

    def _flush(self):
        try:
            self._x11.XFlush(self._dpy)
        except Exception:
            pass

    def _xdo_fallback(self, args, timeout=3):
        ok, err = _xdo(args, timeout=timeout)
        if not ok:
            return False, "xdotool_failed: %s" % err
        return True, {}

    def _exec(self, kind, args):
        if kind == "move":
            dx, dy = int(args[0]), int(args[1])
            if self._dpy is not None:
                self._xtst.XTestFakeRelativeMotionEvent(self._dpy, dx, dy, 0)
                self._flush()
                return True, {"dx": dx, "dy": dy}
            return self._xdo_fallback(["mousemove_relative", "--", str(dx), str(dy)])
        if kind == "batch":
            pts = args[0]
            if self._dpy is not None:
                for dx, dy in pts:
                    self._xtst.XTestFakeRelativeMotionEvent(self._dpy, int(dx), int(dy), 0)
                self._flush()
                return True, {}
            # 回退：合并成一条相对移动
            sx = sum(int(a) for a, _ in pts)
            sy = sum(int(b) for _, b in pts)
            if sx or sy:
                return self._xdo_fallback(["mousemove_relative", "--", str(sx), str(sy)])
            return True, {}
        if kind == "click":
            b, n = int(args[0]), int(args[1])
            if self._dpy is not None:
                for i in range(n):
                    self._xtst.XTestFakeButtonEvent(self._dpy, b, 1, 0)
                    self._xtst.XTestFakeButtonEvent(self._dpy, b, 0, 0)
                    self._flush()
                    if i + 1 < n:
                        time.sleep(0.08)
                return True, {}
            for i in range(n):
                ok, err = _xdo(["click", str(b)])
                if not ok:
                    return False, "xdotool_failed: %s" % err
                if i + 1 < n:
                    time.sleep(0.08)
            return True, {}
        if kind == "button":
            b, down = int(args[0]), bool(args[1])
            if self._dpy is not None:
                self._xtst.XTestFakeButtonEvent(self._dpy, b, 1 if down else 0, 0)
                self._flush()
                return True, {}
            ok, err = _xdo(["mousedown" if down else "mouseup", str(b)])
            return (True, {}) if ok else (False, "xdotool_failed: %s" % err)
        if kind == "scroll":
            dy = int(args[0])
            if not dy:
                return True, {}
            b = 4 if dy < 0 else 5
            n = min(5, abs(dy))
            if self._dpy is not None:
                for _ in range(n):
                    self._xtst.XTestFakeButtonEvent(self._dpy, b, 1, 0)
                    self._xtst.XTestFakeButtonEvent(self._dpy, b, 0, 0)
                self._flush()
                return True, {}
            for _ in range(n):
                ok, err = _xdo(["click", str(b)])
                if not ok:
                    return False, "xdotool_failed: %s" % err
            return True, {}
        if kind == "key":
            sym, hold_ms = str(args[0]), int(args[1] or 0)
            if self._dpy is not None:
                keysym = self._x11.XStringToKeysym(sym.encode())
                code = self._x11.XKeysymToKeycode(self._dpy, keysym) if keysym else 0
                if code:
                    self._xtst.XTestFakeKeyEvent(self._dpy, code, 1, 0)
                    self._flush()
                    if hold_ms:
                        time.sleep(hold_ms / 1000.0)
                    self._xtst.XTestFakeKeyEvent(self._dpy, code, 0, 0)
                    self._flush()
                    return True, {}
            if hold_ms:
                ok, err = _xdo(["keydown", "--clearmodifiers", sym])
                if not ok:
                    return False, "xdotool_failed: %s" % err
                time.sleep(hold_ms / 1000.0)
                ok, err = _xdo(["keyup", "--clearmodifiers", sym])
                return (True, {}) if ok else (False, "xdotool_failed: %s" % err)
            return self._xdo_fallback(["key", "--clearmodifiers", sym])
        if kind == "text":
            text = str(args[0])
            if not text:
                return True, {}
            if self._xdo is not None:
                xdo, h = self._xdo
                # CURRENTWINDOW = 0：交给 X 当前焦点窗口；中文由 libxdo 走
                # keysym 临时映射，不受手机输入法组合态影响。
                # 延迟 90ms：中文/Unicode 需要临时改 keymap，客户端处理
                # MappingNotify 后再收下一字。真机（4K cage/XWayland + Qt xcb）
                # 实测 30ms 会吞字/错字（“你好世界”变成“你界界界”/丢字），
                # 60ms 起稳定，留余量用 90ms（实测整句约 50ms/字，超时仍按
                # 90ms/字预留，避免大段文本被误判 input_timeout）。
                rc = xdo.xdo_enter_text_window(h, 0, text.encode("utf-8"), 90000)
                if rc == 0:
                    return True, {}
            ok, err = _xdo(["type", "--clearmodifiers", "--delay", "90", "--", text],
                           timeout=max(8, len(text) * 0.12 + 3))
            return (True, {}) if ok else (False, "xdotool_failed: %s" % err)
        return False, "unknown_input_op"


_INPUT = _InputWorker()


def _pointer_sid_ok(sid):
    sid = str(sid or "")
    with _POINTER_LOCK:
        mode = _POINTER["mode"]
        cur = _POINTER["sid"]
        at = _POINTER["at"]
    if mode not in ("air", "pad") or not cur or sid != cur:
        return False
    return time.monotonic() - at <= POINTER_LEASE_SEC


def _pointer_mark(mode, sid, active=True):
    with _POINTER_LOCK:
        if active and mode in ("air", "pad"):
            _POINTER["mode"] = mode
            if sid:
                _POINTER["sid"] = str(sid)
            _POINTER["at"] = time.monotonic()
        else:
            _POINTER["mode"] = "off"
            _POINTER["sid"] = ""
            _POINTER["at"] = 0.0


def _pointer_touch():
    with _POINTER_LOCK:
        _POINTER["at"] = time.monotonic()


def _ctl(req, timeout=6.0):
    """问启动器要结果。返回 (ok, payload)。"""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(CTL_SOCKET)
            s.sendall(json.dumps(req, ensure_ascii=False).encode("utf-8"))
            try:
                s.shutdown(socket.SHUT_WR)
            except OSError:
                pass
            chunks = []
            while True:
                try:
                    b = s.recv(4096)
                except socket.timeout:
                    break
                if not b:
                    break
                chunks.append(b)
                if len(b"".join(chunks)) > 65536:
                    break
        raw = b"".join(chunks).decode("utf-8", "ignore").strip()
        if not raw:
            return False, {"error": "launcher_no_reply"}
        data = json.loads(raw)
        if not isinstance(data, dict):
            return False, {"error": "launcher_bad_reply"}
        return bool(data.get("ok")), data
    except FileNotFoundError:
        return False, {"error": "launcher_not_running",
                       "detail": "启动器没在跑，或不在当前用户的 /tmp 下"}
    except json.JSONDecodeError:
        return False, {"error": "launcher_bad_json"}
    except Exception as exc:  # noqa: BLE001
        return False, {"error": "launcher_unreachable", "detail": str(exc)}


def _apply(req, device=None):
    """执行一条命令，返回 (ok, payload)。"""
    t = str(req.get("t") or "")
    if isinstance(device, dict) and t != "state":
        if not _device_schedule_ok(device):
            return False, {"error": "outside_schedule"}
        if t == "open" and not _device_app_allowed(device, req.get("name")):
            return False, {"error": "app_forbidden", "name": req.get("name") or ""}

    if t == "key":
        _wake_before_input()
        k = str(req.get("k") or "").lower()
        sym = KEY_MAP.get(k)
        if not sym:
            return False, {"error": "bad_key", "k": k}
        try:
            hold = int(req.get("hold") or 0)
        except (TypeError, ValueError):
            return False, {"error": "bad_hold"}
        hold = max(0, min(hold, MAX_HOLD_MS))
        sid = str(req.get("sid") or "")
        if sid and not _pointer_sid_ok(sid):
            return False, {"error": "stale_session"}
        if k in ("backspace", "enter") and _POINTER["mode"] != "off" and not sid:
            return False, {"error": "stale_session"}
        ok, err = _INPUT.submit("key", (sym, hold), timeout=hold / 1000.0 + 2.5)
        if not ok:
            return False, {"error": "xdotool_failed", "detail": err}
        return True, {"k": k, "sym": sym, "hold": hold}

    if t == "pointer":
        _wake_before_input()
        try:
            dx = int(req.get("dx") or 0)
            dy = int(req.get("dy") or 0)
        except (TypeError, ValueError):
            return False, {"error": "bad_delta"}
        # 上限 1200：手机端攒批后一次可能带几百像素（增益 3 倍），卡 400 会
        # 静默截断，表现为「划得快反而走得少」。XTest 单次移 1200 没问题。
        dx, dy = max(-1200, min(1200, dx)), max(-1200, min(1200, dy))
        if not dx and not dy:
            return True, {"dx": 0, "dy": 0}
        ok, err = _INPUT.submit("move", (dx, dy))
        if not ok:
            return False, {"error": "xdotool_failed", "detail": err}
        return True, {"dx": dx, "dy": dy}

    if t == "click":
        _wake_before_input()
        try:
            n = int(req.get("n") or 1)
            b = int(req.get("b") or 1)
        except (TypeError, ValueError):
            return False, {"error": "bad_n"}
        n = 2 if n >= 2 else 1
        b = b if b in (1, 2, 3) else 1
        sid = str(req.get("sid") or "")
        if sid and not _pointer_sid_ok(sid):
            return False, {"error": "stale_session"}
        ok, err = _INPUT.submit("click", (b, n), timeout=1.5)
        if not ok:
            return False, {"error": "xdotool_failed", "detail": err}
        return True, {"n": n, "b": b}

    if t == "scroll":
        _wake_before_input()
        try:
            dy = int(req.get("dy") or 0)
        except (TypeError, ValueError):
            return False, {"error": "bad_delta"}
        if not dy:
            return True, {"dy": 0}
        sid = str(req.get("sid") or "")
        if sid and not _pointer_sid_ok(sid):
            return False, {"error": "stale_session"}
        dy = max(-10, min(10, dy))
        ok, err = _INPUT.submit("scroll", (dy,), timeout=1.5)
        if not ok:
            return False, {"error": "xdotool_failed", "detail": err}
        return True, {"dy": dy}

    if t == "pointer_batch":
        _wake_before_input()
        sid = str(req.get("sid") or "")
        if not _pointer_sid_ok(sid):
            return False, {"error": "stale_session"}
        raw = req.get("pts")
        if not isinstance(raw, list):
            return False, {"error": "bad_pts"}
        pts, sx, sy = [], 0, 0
        for item in raw[:64]:
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                continue
            try:
                px = max(-1200, min(1200, int(item[0])))
                py = max(-1200, min(1200, int(item[1])))
            except (TypeError, ValueError):
                continue
            # 整批累计限幅，防止异常客户端一次把光标甩出屏幕
            px = max(-1200 - sx, min(1200 - sx, px))
            py = max(-1200 - sy, min(1200 - sy, py))
            if not px and not py:
                continue
            pts.append((px, py))
            sx += px
            sy += py
            if abs(sx) >= 1200 and abs(sy) >= 1200:
                break
        if not pts:
            return True, {"dx": 0, "dy": 0, "n": 0}
        ok, err = _INPUT.submit("batch", (pts,), timeout=1.5)
        if not ok:
            return False, {"error": "xdotool_failed", "detail": err}
        return True, {"dx": sx, "dy": sy, "n": len(pts)}

    if t == "button":
        _wake_before_input()
        sid = str(req.get("sid") or "")
        if not _pointer_sid_ok(sid):
            return False, {"error": "stale_session"}
        try:
            b = int(req.get("b") or 1)
        except (TypeError, ValueError):
            return False, {"error": "bad_button"}
        b = b if b in (1, 2, 3) else 1
        action = str(req.get("action") or "").lower()
        if action not in ("down", "up"):
            return False, {"error": "bad_action"}
        ok, err = _INPUT.submit("button", (b, action == "down"))
        if not ok:
            return False, {"error": "xdotool_failed", "detail": err}
        return True, {"b": b, "action": action}

    if t == "text":
        _wake_before_input()
        sid = str(req.get("sid") or "")
        if not _pointer_sid_ok(sid):
            return False, {"error": "stale_session"}
        text = str(req.get("s") or "")
        if len(text) > 512:
            return False, {"error": "text_too_long", "max": 512}
        if not text:
            return True, {"len": 0}
        ok, err = _INPUT.submit("text", (text,), timeout=max(7.5, len(text) * 0.10 + 2.5))
        if not ok:
            return False, {"error": "text_failed", "detail": err}
        return True, {"len": len(text)}

    if t == "pointer_feedback":
        b = req.get("b") or 1
        return _ctl({"t": "pointer_feedback", "b": b}, timeout=1.5)

    if t in ("home", "volume", "voice", "open", "voice_begin", "voice_end",
             "voice_text", "voice_cancel", "voice_error"):
        # 这些要么得知道当前页面（home），要么得自己显示 OSD（volume），
        # 要么得读应用目录（open），要么得复用唯一那套录音实现（voice），
        # 外部进程都做不到，交给启动器。
        body = {"t": t}
        for k in ("v", "name", "text", "error"):
            if req.get(k) is not None:
                body[k] = req.get(k)
        return _ctl(body)

    if t == "state":
        ok, payload = _ctl({"t": "state"}, timeout=3.0)
        # 带版本号：App 状态行远程显示"面板 1.11.36 · 已响应"，局域网只回
        # ok/page 的话就只剩"已响应"，两条链路看着像两个东西
        if ok:
            payload["version"] = app_version()
            payload.update(_pair_public_state())
            return True, _attach_device_state(payload, device)
        # 启动器不在也还能报个代理自己的状态，别整条断掉
        out = {"agent": "ok", "launcher": payload.get("error"),
               "version": app_version()}
        out.update(_pair_public_state())
        return True, _attach_device_state(out, device)

    if t == "pointer_mode":
        # 指针会话唯一权威在启动器。代理只负责：转发 op/sid、维护本进程的
        # sid/租约缓存给 pointer_batch/text 做门控、如实上抛失败（不再假成功）。
        raw_v = str(req.get("v") or "on").strip().lower()
        if raw_v in ("off", "0", "false", "key", "none", "关闭"):
            v = "off"
        elif raw_v in ("air", "airmouse", "mouse", "飞鼠"):
            v = "air"
        elif raw_v in ("pad", "touchpad", "on", "1", "true", "触控板"):
            v = "pad"
        else:
            return False, {"error": "bad_pointer_mode", "v": raw_v}
        body = {"t": "pointer_mode", "v": v}
        for key in ("op", "sid"):
            if req.get(key) is not None:
                body[key] = req.get(key)
        okc, payload = _ctl(body)
        if not okc:
            if isinstance(payload, dict):
                return False, payload
            return False, {"error": "launcher_unreachable"}
        if not isinstance(payload, dict):
            payload = {"ok": True, "mode": v}
        if payload.get("ok") is False:
            return False, payload
        op = str(req.get("op") or "").strip().lower()
        if op == "heartbeat":
            _pointer_touch()
            return True, payload
        mode = str(payload.get("mode") or "").strip().lower()
        visible = payload.get("cursor_visible", mode in ("air", "pad"))
        sid = str(payload.get("sid") or req.get("sid") or "")
        if v == "off" or mode not in ("air", "pad") or visible is False:
            _pointer_mark("off", "", active=False)
        else:
            _pointer_mark(mode, sid, active=True)
        return True, payload

    return False, {"error": "unknown_type", "t": t}


APP_VERSION = ""


def app_version():
    """读 fpk 装出来的版本号（/var/apps/<app>/manifest 的 version 行）。

    以前这里写死 "0.2-m0"，升级后手机扫到的还是老版本，排查时特别误导。
    读不到就回 "?"，不至于把发现流程拖死。
    """
    global APP_VERSION
    if APP_VERSION:
        return APP_VERSION
    appdest = (os.environ.get("TRIM_APPDEST") or "").strip()
    candidates = ["/var/apps/fnos-desktop/manifest",
                  "/usr/local/apps/@appcenter/fnos-desktop/manifest",
                  "/usr/local/apps/@appconf/fnos-desktop/manifest"]
    if appdest and os.path.basename(appdest.rstrip("/")) == "fnos-desktop":
        candidates.insert(0, os.path.join(appdest, "manifest"))
    for path in candidates:
        try:
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    if line.startswith("version") and "=" in line:
                        APP_VERSION = line.split("=", 1)[1].strip()
                        return APP_VERSION
        except OSError:
            continue
    return "?"


def voice_recognize(wav_path, timeout=45):
    """把手机录的 WAV 交给本机识别脚本，取回文字。

    复用 voice_input.py 的 --wav 模式，不重写录音/识别：那里面已经处理了
    Vosk 离线模型、HTTP 接口、本机命令三种引擎的选择。
    """
    if not os.path.isfile(VOICE_SCRIPT):
        return False, {"error": "voice_unavailable"}
    try:
        r = subprocess.run(
            [sys.executable or "/usr/bin/python3", VOICE_SCRIPT,
             "--wav", wav_path, "--json"],
            capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, {"error": "voice_timeout"}
    except OSError as exc:
        return False, {"error": "voice_spawn_failed", "detail": str(exc)}
    text = ""
    err = ""
    for line in (r.stdout or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("event") == "text":
            text = " ".join(str(ev.get("text") or "").split())
        elif ev.get("event") == "error":
            err = str(ev.get("code") or "asr_failed")
    if text:
        return True, {"text": text}
    return False, {"error": err or "empty_text"}


def voice_error(code):
    """识别失败时也给启动器一声，别让浮层一直停在「识别中…」。"""
    try:
        _ctl({"t": "voice_error", "error": code}, timeout=3.0)
    except Exception:                        # noqa: BLE001
        pass


def voice_execute(text):
    """把识别出来的话交给启动器，应用打开/播放控制都在它那边，别重复实现。

    走控制口而不是 /tmp/fnos-tv-voice-*：那个口是给「按 F8 开始录音」用的单向
    socket，Qt 那边 newConnection 触发时数据未必已经到，发什么都被吃掉；
    控制口是一行 JSON 进一行 JSON 出，这里正好需要知道有没有执行成功。
    """
    ok, _ = _ctl({"t": "voice_text", "text": text}, timeout=5.0)
    return ok


# 配对窗口（审计 2026-12-09 F-05，4 位配对码 2026-12-25）。
#   * 窗口文件由 root 面板写（/usr/local/share/fnos-tv/remote-pair，JSON：
#     {"until": 到期时间戳, "code": "4位配对码"}），面板里点「允许新手机配对」
#     就写一次并显示配对码；
#   * 电视装好后还没成功配过任何手机时，代理启动后自动开 2 分钟（与面板
#     「允许新手机配对（2 分钟）」按钮保持一致），配对码由代理临时生成，
#     面板通过 state 查询展示，保证第一次装机不用先点按钮；
#   * 手机发现设备后必须 POST /pair 带配对码换 token，发现回包不再下发 token；
#     已配对的来源 IP 仍按白名单直接拿 token，老手机不用重复配对。
PAIR_FILE = os.environ.get(
    "FNOS_TV_REMOTE_PAIR_FILE", "/usr/local/share/fnos-tv/remote-pair")
PAIR_MARKER = os.path.join(
    os.path.expanduser("~"), ".local", "state", "fnos-tv", "remote-paired")
FIRST_PAIR_GRACE = 120
_PAIR_FALLBACK = {"until": 0.0, "code": ""}
_PAIR_FAILS = {}
_PAIR_MAX_FAILS = 8
_PAIR_FAIL_TTL = 300


def _read_pair_file():
    """读配对文件，兼容旧版纯到期时间戳与新版 JSON。返回 (until, code)。"""
    try:
        with open(PAIR_FILE, encoding="utf-8") as fh:
            raw = (fh.read() or "").strip()
    except OSError:
        return 0.0, ""
    if not raw:
        return 0.0, ""
    try:
        obj = json.loads(raw)
    except ValueError:
        try:
            return float(raw), ""
        except ValueError:
            return 0.0, ""
    if isinstance(obj, dict):
        try:
            until = float(obj.get("until") or 0)
        except (TypeError, ValueError):
            until = 0.0
        code = str(obj.get("code") or "").strip()
        return until, code if len(code) == 4 and code.isdigit() else ""
    try:
        return float(obj), ""
    except (TypeError, ValueError):
        return 0.0, ""


def _fallback_pair_code(until):
    """旧格式窗口 / 首次宽限期没有落盘配对码时，按窗口生成一个稳定的码。"""
    if _PAIR_FALLBACK["until"] != until or not _PAIR_FALLBACK["code"]:
        _PAIR_FALLBACK["until"] = until
        _PAIR_FALLBACK["code"] = "%04d" % secrets.randbelow(10000)
    return _PAIR_FALLBACK["code"]


def _pair_window_state():
    """返回 (剩余秒数, 4位配对码)；窗口关闭时 (0, "")。"""
    now = time.time()
    until, code = _read_pair_file()
    if until > now:
        if not code:
            code = _fallback_pair_code(until)
        return int(until - now), code
    if not os.path.exists(PAIR_MARKER):
        grace_until = _AGENT_STARTED + FIRST_PAIR_GRACE
        if grace_until > now:
            return int(grace_until - now), _fallback_pair_code(grace_until)
    return 0, ""


def _pair_window_left():
    """配对窗口剩余秒数；0 表示关闭。"""
    return _pair_window_state()[0]


def _pair_public_state():
    """给 state 查询回传的配对窗口状态（面板拿来显示 4 位配对码）。"""
    left, code = _pair_window_state()
    return {"pair_left": left, "pair_code": code if left > 0 else ""}


def _pair_rate_limited(ip):
    now = time.time()
    ent = _PAIR_FAILS.get(ip)
    if not ent:
        return False
    count, first = ent
    if now - first > _PAIR_FAIL_TTL:
        _PAIR_FAILS.pop(ip, None)
        return False
    return count >= _PAIR_MAX_FAILS


def _pair_record_fail(ip):
    now = time.time()
    ent = _PAIR_FAILS.get(ip)
    if not ent or now - ent[1] > _PAIR_FAIL_TTL:
        _PAIR_FAILS[ip] = (1, now)
    else:
        _PAIR_FAILS[ip] = (ent[0] + 1, ent[1])


def _mark_paired():
    try:
        os.makedirs(os.path.dirname(PAIR_MARKER), mode=0o700, exist_ok=True)
        with open(PAIR_MARKER, "w", encoding="utf-8") as fh:
            fh.write("%.0f\n" % time.time())
        os.chmod(PAIR_MARKER, 0o600)
    except OSError:
        pass


PAIRED_IPS_FILE = os.path.join(
    os.path.expanduser("~"), ".local", "state", "fnos-tv", "remote-paired-ips.json")
# 配对记忆的有效期。以前过一次窗口就永久发 token；给个 30 天，长期不用的
# 手机下次还得在电视上点一下，代价很小。
PAIRED_TTL = 30 * 86400


def _paired_entries():
    """读白名单文件，返回 [{"ip": str, "at": float}]。

    兼容老格式（纯字符串数组）：老条目按"现在还在有效期内"算，升级后第一次
    写入就换成新格式。
    """
    try:
        with open(PAIRED_IPS_FILE, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return []
    out = []
    if not isinstance(data, list):
        return out
    now = time.time()
    for item in data:
        if isinstance(item, str) and item:
            out.append({"ip": item, "at": now})
        elif isinstance(item, dict):
            ip = str(item.get("ip") or "")
            try:
                at = float(item.get("at") or 0)
            except (TypeError, ValueError):
                at = 0.0
            if ip:
                out.append({"ip": ip, "at": at})
    return out


def _paired_ips():
    """还在有效期内的已配对手机 IP。

    审计 FNTV-06（2026-12-10）：两条一起修。
      1. 记的是**真正的来源地址**。原来这里存的是 probe.getsockname() 拿到
         的本机出口地址（相当于把 NAS 自己的 IP 写进白名单），于是同一网段
         任何设备来问都会命中，等于一台手机配对、全网段永久拿 token。
      2. 加 30 天有效期（PAIRED_TTL），长期不用的记忆自动失效。
    """
    now = time.time()
    return {e["ip"] for e in _paired_entries() if now - e["at"] <= PAIRED_TTL}


def _remember_paired_ip(ip):
    """把来源 IP 记进白名单（带时间戳）。"""
    ip = str(ip or "").strip()
    if not ip:
        return
    now = time.time()
    entries = _paired_entries()
    entries = [e for e in entries if now - e["at"] <= PAIRED_TTL and e["ip"] != ip]
    entries.append({"ip": ip, "at": now})
    try:
        d = os.path.dirname(PAIRED_IPS_FILE)
        if d:
            os.makedirs(d, mode=0o700, exist_ok=True)
        with open(PAIRED_IPS_FILE, "w", encoding="utf-8") as fh:
            json.dump(entries, fh)
        os.chmod(PAIRED_IPS_FILE, 0o600)
    except OSError as exc:
        print("[remote] 记录配对 IP 失败：%r" % (exc,), flush=True)



# ---- 遥控器设备管理（编号/别名/应用分组/权限/显示开关/使用时段） ----
# 面板写同一个文件（/usr/local/share/fnos-tv/remote-control.json），代理读它
# 做权限校验并更新 last_seen。旧版 remote-paired-ips.json 仍保留为"已配对 IP"
# 白名单，载入时自动合并成带编号的设备记录。
CONTROL_FILE = os.environ.get(
    "FNOS_TV_REMOTE_CONTROL_FILE", "/usr/local/share/fnos-tv/remote-control.json")
_CONTROL_LOCK = threading.RLock()
_TOUCH_AT = {}


def _schedule_default():
    return {"enabled": False, "days": [1, 2, 3, 4, 5, 6, 7],
            "start": "08:00", "end": "22:00"}


def _hm_min(val):
    try:
        h, m = str(val or "").strip().split(":", 1)
        h, m = int(h), int(m)
        if 0 <= h < 24 and 0 <= m < 60:
            return h * 60 + m
    except (TypeError, ValueError):
        pass
    return None


def _norm_schedule(raw):
    base = _schedule_default()
    if not isinstance(raw, dict):
        return base
    base["enabled"] = bool(raw.get("enabled"))
    days = raw.get("days")
    if isinstance(days, (list, tuple)):
        good = sorted({int(d) for d in days
                       if str(d).strip().isdigit() and 1 <= int(d) <= 7})
        base["days"] = good or [1, 2, 3, 4, 5, 6, 7]
    for k in ("start", "end"):
        if _hm_min(raw.get(k)) is not None:
            h, m = str(raw.get(k)).split(":", 1)
            base[k] = "%02d:%02d" % (int(h), int(m))
    return base


def _new_control():
    return {"next_id": 1, "groups": [], "devices": [], "removed_ips": []}


def _new_device(cfg, ip, token=""):
    num = int(cfg.get("next_id") or 1)
    cfg["next_id"] = num + 1
    dev = {"id": "d%d" % num, "num": num, "ip": str(ip or ""),
           "token": str(token or secrets.token_urlsafe(16)),
           "alias": "", "at": time.time(), "last_seen": 0.0,
           "show_status": True, "blocked_groups": [], "blocked_apps": [],
           "schedule": _schedule_default()}
    cfg.setdefault("devices", []).append(dev)
    return dev


def _norm_control(data):
    cfg = _new_control()
    if not isinstance(data, dict):
        return cfg
    groups = []
    for g in (data.get("groups") if isinstance(data.get("groups"), list) else []):
        if not isinstance(g, dict):
            continue
        gid = str(g.get("id") or "").strip()
        name = str(g.get("name") or "").strip()
        if not gid or not name:
            continue
        apps = [str(a).strip() for a in (g.get("apps") or []) if str(a).strip()]
        groups.append({"id": gid, "name": name, "apps": apps})
    cfg["groups"] = groups
    cfg["removed_ips"] = [str(x) for x in (data.get("removed_ips") or []) if str(x).strip()]
    devices = []
    seen_ip = set()
    next_num = 1
    for d in (data.get("devices") if isinstance(data.get("devices"), list) else []):
        if not isinstance(d, dict):
            continue
        ip = str(d.get("ip") or "").strip()
        if not ip or ip in seen_ip:
            continue
        seen_ip.add(ip)
        try:
            num = int(d.get("num") or 0)
        except (TypeError, ValueError):
            num = 0
        if num <= 0:
            num = next_num
        next_num = max(next_num, num + 1)
        dev = {"id": str(d.get("id") or ("d%d" % num)), "num": num, "ip": ip,
               "token": str(d.get("token") or secrets.token_urlsafe(16)),
               "alias": str(d.get("alias") or "").strip()[:60],
               "at": 0.0, "last_seen": 0.0,
               "show_status": bool(d.get("show_status", True)),
               "blocked_groups": [str(x) for x in (d.get("blocked_groups") or [])
                                  if str(x).strip()],
               "blocked_apps": [str(x) for x in (d.get("blocked_apps") or [])
                                if str(x).strip()],
               "schedule": _norm_schedule(d.get("schedule"))}
        for k in ("at", "last_seen"):
            try:
                dev[k] = float(d.get(k) or 0)
            except (TypeError, ValueError):
                dev[k] = 0.0
        devices.append(dev)
    cfg["devices"] = devices
    try:
        cfg["next_id"] = max(int(data.get("next_id") or 1), next_num)
    except (TypeError, ValueError):
        cfg["next_id"] = next_num
    return cfg


def _control_save(cfg):
    with _CONTROL_LOCK:
        try:
            d = os.path.dirname(CONTROL_FILE)
            if d:
                os.makedirs(d, mode=0o700, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".remote-control.", dir=d or ".")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(cfg, fh, ensure_ascii=False, indent=1)
            os.chmod(tmp, 0o600)
            os.replace(tmp, CONTROL_FILE)
        except OSError as exc:
            print("[remote] 写遥控设备配置失败：%r" % (exc,), flush=True)


def _control_load():
    with _CONTROL_LOCK:
        data = None
        try:
            with open(CONTROL_FILE, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            data = None
        cfg = _norm_control(data)
        changed = data is None
        # 旧版已配对 IP 合并成设备记录（只增不删）
        removed = set(cfg.get("removed_ips") or [])
        for ent in _paired_entries():
            ip = ent.get("ip")
            if not ip or ip in removed:
                continue
            hit = next((d for d in cfg["devices"] if d.get("ip") == ip), None)
            if hit is None:
                dev = _new_device(cfg, ip)
                dev["at"] = float(ent.get("at") or time.time())
                changed = True
            elif float(ent.get("at") or 0) > hit.get("at", 0):
                hit["at"] = float(ent.get("at") or 0)
                changed = True
        if changed and (data is not None or cfg["devices"]):
            _control_save(cfg)
        return cfg


def _device_by_ip(ip):
    ip = str(ip or "").strip()
    if not ip:
        return None
    for dev in _control_load().get("devices", []):
        if dev.get("ip") == ip:
            return dev
    return None


def _device_by_token(tok):
    tok = str(tok or "").strip()
    if not tok:
        return None
    for dev in _control_load().get("devices", []):
        want = str(dev.get("token") or "")
        if want and secrets.compare_digest(tok, want):
            return dev
    return None


def _remember_device(ip, token=""):
    ip = str(ip or "").strip()
    if not ip:
        return None
    with _CONTROL_LOCK:
        cfg = _control_load()
        dev = next((d for d in cfg["devices"] if d.get("ip") == ip), None)
        if dev is None:
            dev = _new_device(cfg, ip, token)
        else:
            if token:
                dev["token"] = str(token)
            dev["at"] = time.time()
        cfg["removed_ips"] = [x for x in (cfg.get("removed_ips") or []) if x != ip]
        _control_save(cfg)
        return dict(dev)


def _touch_device(dev):
    if not isinstance(dev, dict):
        return
    did = str(dev.get("id") or "")
    if not did:
        return
    now = time.time()
    if now - float(_TOUCH_AT.get(did, 0) or 0) < 15:
        return
    _TOUCH_AT[did] = now
    with _CONTROL_LOCK:
        cfg = _control_load()
        hit = next((d for d in cfg["devices"] if d.get("id") == did), None)
        if hit is not None:
            hit["last_seen"] = now
            hit["ip"] = dev.get("ip") or hit.get("ip") or ""
            _control_save(cfg)


def _device_schedule_ok(dev, now=None):
    """设备是否处于允许使用的时段；未启用时段限制时恒为 True。"""
    if not isinstance(dev, dict):
        return True
    sch = dev.get("schedule")
    if not isinstance(sch, dict) or not sch.get("enabled"):
        return True
    lt = time.localtime(time.time() if now is None else now)
    cur_day = lt.tm_wday + 1          # 1=周一 ... 7=周日
    cur = lt.tm_hour * 60 + lt.tm_min
    days = sch.get("days") or [1, 2, 3, 4, 5, 6, 7]
    try:
        days = {int(d) for d in days}
    except (TypeError, ValueError):
        days = {1, 2, 3, 4, 5, 6, 7}
    start = _hm_min(sch.get("start"))
    end = _hm_min(sch.get("end"))
    if start is None or end is None or start == end:
        return True
    if start < end:
        return cur_day in days and start <= cur < end
    # 跨午夜：今天 start 之后，或昨天属于允许日、今天 end 之前
    if cur >= start and cur_day in days:
        return True
    prev_day = 7 if cur_day == 1 else cur_day - 1
    return cur < end and prev_day in days


def _device_blocked_apps(dev, cfg=None):
    if not isinstance(dev, dict):
        return set()
    cfg = cfg if isinstance(cfg, dict) else _control_load()
    blocked = {str(x) for x in (dev.get("blocked_apps") or []) if str(x).strip()}
    for gid in dev.get("blocked_groups") or []:
        for g in cfg.get("groups") or []:
            if g.get("id") == gid:
                blocked.update(str(a) for a in (g.get("apps") or []) if str(a).strip())
    return blocked


def _device_app_allowed(dev, name):
    if not isinstance(dev, dict):
        return True
    name = str(name or "").strip()
    if not name:
        return True
    low = name.lower()
    return not any(b.lower() == low for b in _device_blocked_apps(dev))


def _attach_device_state(payload, device):
    if not isinstance(payload, dict) or not isinstance(device, dict):
        return payload
    payload["device_id"] = device.get("id") or ""
    payload["device_num"] = device.get("num") or 0
    payload["device_alias"] = device.get("alias") or ""
    payload["available"] = bool(_device_schedule_ok(device))
    if not payload["available"]:
        payload["available_reason"] = "outside_schedule"
    show = bool(device.get("show_status", True))
    payload["show_status"] = show
    if not show:
        payload.pop("status", None)
        payload["tv_state"] = {}
        return payload
    st = payload.get("status")
    if isinstance(st, dict):
        tv = {"mode": str(st.get("mode") or "home"),
              "page": str(st.get("page") or payload.get("page") or ""),
              "app": str(st.get("app") or ""),
              "content": str(st.get("content") or ""),
              "playing": bool(st.get("playing"))}
    else:
        page = str(payload.get("page") or "home")
        tv = {"mode": "home" if page in ("home", "list") else "app",
              "page": page, "app": "", "content": "", "playing": False}
    payload["status"] = tv
    payload["tv_state"] = tv
    return payload

def serve_discovery(port, cmd_port, token):
    """UDP 广播应答：手机把 DISCOVER_MAGIC 发到 18691，回一条带地址的 JSON。

    发现回包不再直接下发 token：未配对设备即使在配对窗口内也只拿到
    pair_open=true，必须让用户输入 4 位配对码并 POST /pair 才能换到 token。
    已配对过的来源 IP 仍直接带 token，避免老手机重复配对。
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.bind(("", port))
    host = socket.gethostname()
    while True:
        data, addr = sock.recvfrom(1024)
        if not data or DISCOVER_MAGIC not in data.decode("utf-8", "ignore"):
            continue
        src = addr[0]                       # 真正的来源地址（白名单只认它）
        ip = src
        try:
            # 用发请求的那条链路地址回，多网卡(VPN/局域网)才不发错
            probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            probe.connect((src, port))
            ip = probe.getsockname()[0]
            probe.close()
        except OSError:
            pass
        # 只有已配对来源 IP 直接给 token；是否在配对窗口内只告诉手机能否配对。
        paired = src in _paired_ips()
        pair_left, _code = _pair_window_state()
        pair_open = pair_left > 0
        dev = _device_by_ip(src) if paired else None
        if paired and dev is None and src in (_control_load().get("removed_ips") or []):
            paired = False
        tok = (dev or {}).get("token") or token
        reply = {
            "magic": DISCOVER_REPLY,
            "name": host,
            "port": cmd_port,
            "ip": ip,
            "ver": app_version(),
            "pair": pair_open or paired,
            "pair_open": pair_open,
            "need_pair": not paired,
            "token": tok if paired else "",
            "features": ["key", "pointer", "click", "scroll",
                         "home", "volume", "voice", "open",
                         "voice_begin", "voice_end", "voice_text", "pointer_mode",
                         "pointer_air", "pointer_batch", "text_input", "pointer_lease"],
        }
        sock.sendto(json.dumps(reply, ensure_ascii=False).encode(), addr)


class Handler(BaseHTTPRequestHandler):
    server_version = "tv-remote-agent/0.2"
    # 入向 socket 超时（FNTV-09 2026-12-10）。这个后端是唯一挂在 0.0.0.0
    # 上的（手机遥控 18690），没有超时的话局域网随便几条慢连接就能把线程
    # 全占住，遥控直接失灵。
    timeout = 15

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _auth(self):
        want = self.server.token or ""
        for hdr in ("X-Tv-Token", "X-Tv-Device-Token"):
            got = self.headers.get(hdr) or ""
            if not got:
                continue
            if want and secrets.compare_digest(got, want):
                return True
            if _device_by_token(got):
                return True
        return False

    def _request_device(self):
        """识别当前手机遥控器；面板转发用 X-Tv-Device-Token 区分具体设备。"""
        dtok = (self.headers.get("X-Tv-Device-Token") or "").strip()
        tok = (self.headers.get("X-Tv-Token") or "").strip()
        if dtok:
            dev = _device_by_token(dtok)
        elif tok and tok != (self.server.token or ""):
            dev = _device_by_token(tok)
        else:
            # 老版手机/面板转发没带设备 token 时按来源 IP 兜底
            dev = _device_by_ip((self.client_address or ("",))[0])
        if dev is not None:
            _touch_device(dev)
        return dev

    def do_POST(self):
        path = self.path.split("?")[0].rstrip("/")
        if path == "/pair":
            self._handle_pair()
            return
        if path not in ("/cmd", "/voice"):
            self._json({"ok": False, "error": "not_found"}, 404)
            return
        if not self._auth():
            self._json({"ok": False, "error": "unauthorized"}, 401)
            return
        device = self._request_device()
        if path == "/voice":
            if isinstance(device, dict) and not _device_schedule_ok(device):
                self._json({"ok": False, "error": "outside_schedule"})
                return
            self._handle_voice(device)
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0 or n > 4096:
                raise ValueError("bad length")
            req = json.loads(self.rfile.read(n).decode("utf-8"))
            if not isinstance(req, dict):
                raise ValueError("bad json")
        except Exception as exc:  # noqa: BLE001
            self._json({"ok": False, "error": "bad_request", "detail": str(exc)}, 400)
            return

        ok, payload = _apply(req, device)
        # 每条回包都带版本号。以前只有 state 带，手机按完键状态行就从
        # 「面板 1.11.37 · 已响应」掉成「已响应」，看着像掉线了。
        # 放在统一出口，新加的指令类型也自动带上。
        resp = dict(payload, ok=ok)
        resp.setdefault("version", app_version())
        self._json(resp)

    def _handle_pair(self):
        """未配对手机提交 4 位配对码，校验通过才发 token 并记住来源 IP。"""
        src = (self.client_address or ("",))[0]
        if _pair_rate_limited(src):
            self._json({"ok": False, "error": "too_many_attempts"}, 429)
            return
        left, want = _pair_window_state()
        if left <= 0 or not want:
            self._json({"ok": False, "error": "pair_closed"}, 403)
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0 or n > 4096:
                raise ValueError("bad length")
            req = json.loads(self.rfile.read(n).decode("utf-8"))
            if not isinstance(req, dict):
                raise ValueError("bad json")
        except Exception:  # noqa: BLE001
            self._json({"ok": False, "error": "bad_request"}, 400)
            return
        got = str(req.get("code") or "").strip()
        if len(got) != 4 or not got.isdigit() or not secrets.compare_digest(got, want):
            _pair_record_fail(src)
            self._json({"ok": False, "error": "bad_code",
                        "pair_left": max(0, left)}, 403)
            return
        _PAIR_FAILS.pop(src, None)
        _mark_paired()
        _remember_paired_ip(src)
        dev = _remember_device(src)
        tok = (dev or {}).get("token") or self.server.token
        self._json({
            "ok": True,
            "token": tok,
            "name": socket.gethostname(),
            "port": self.server.server_address[1],
            "version": app_version(),
        })

    def _handle_voice(self, device=None):
        """收一段手机录的 WAV，识别，然后交给启动器执行。

        raw body 传 WAV（16k/mono/16bit），不用 multipart：手机侧少一层编码，
        也不用为此引库。
        """
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 44 or n > MAX_VOICE_BYTES:
                raise ValueError("bad length")
            body = self.rfile.read(n)
            if not body.startswith(b"RIFF") or body[8:12] != b"WAVE":
                raise ValueError("not wav")
        except Exception as exc:  # noqa: BLE001
            self._json({"ok": False, "error": "bad_request", "detail": str(exc)}, 400)
            return

        fd, path = tempfile.mkstemp(prefix="tv-voice-", suffix=".wav")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(body)
            os.chmod(path, 0o600)
            ok, payload = voice_recognize(path)
        finally:
            # 音频只在识别期间存在，不留在盘上
            try:
                os.unlink(path)
            except OSError:
                pass

        if not ok:
            # 手机拿到的是错误，电视那边还挂着「识别中…」——必须补这一声，
            # 否则浮层要等到兜底超时才收（以前是永远不收）。
            voice_error(str(payload.get("error") or "asr_failed"))
            code = 504 if payload.get("error") == "voice_timeout" else 200
            self._json(dict(payload, ok=False), code)
            return
        text = payload["text"]
        if isinstance(device, dict):
            low = text.lower()
            if any(b.lower() in low for b in _device_blocked_apps(device) if b):
                self._json({"ok": False, "error": "app_forbidden", "text": text})
                return
        executed = voice_execute(text)
        if not executed:
            voice_error("exec_failed")
        self._json({"ok": True, "text": text, "executed": executed})

    def log_message(self, fmt, *a):  # 静默，避免刷 journal
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=C_PORTS.REMOTE)
    ap.add_argument("--host", default="0.0.0.0")
    # 默认落在用户自己的 state 目录：/tmp 是全局可写，别人能抢先建同名文件
    # 或链接（审计 2026-12-09 F-05）。面板按同一路径读。
    ap.add_argument("--token-file", default=os.path.join(
        os.path.expanduser("~"), ".local", "state", "fnos-tv", "remote-token"))
    ap.add_argument("--discover-port", type=int, default=DISCOVER_PORT)
    args = ap.parse_args()

    token = ""
    # token 文件是给面板转发的，权限必须是 0600、且不能被人预先做成链接。
    try:
        if os.path.islink(args.token_file):
            raise OSError("token 文件是符号链接")
        with open(args.token_file, "r", encoding="utf-8") as f:
            token = f.read().strip()
        if not token:
            raise OSError("token 文件是空的")
        os.chmod(args.token_file, 0o600)
    except OSError:
        token = secrets.token_urlsafe(16)
        d = os.path.dirname(args.token_file) or "."
        try:
            os.makedirs(d, mode=0o700, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".tv-remote-token.", dir=d)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(token)
            os.chmod(tmp, 0o600)
            os.replace(tmp, args.token_file)
        except OSError as exc:
            # 写不下就只在内存里用（面板转发会读不到，但局域网遥控不受影响）
            print("[remote] token 落盘失败：%r" % (exc,), flush=True)

    th = threading.Thread(target=serve_discovery,
                     args=(args.discover_port, args.port, token), daemon=True)
    th.start()

    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    srv.token = token
    # 审计 2026-12-09（F-05）：token 不再打进会话日志。它以前会落进
    # ~/.xsession-errors / journal，任何能读日志的人都能直接遥控电视。
    print("[remote] listening %s:%d token-file=%s pair-window=%ds"
          % (args.host, args.port, args.token_file, _pair_window_left()), flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
