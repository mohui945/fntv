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
import glob
import json
import os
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
    "back": "Escape",
    "menu": "Menu",
}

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


def _apply(req):
    """执行一条命令，返回 (ok, payload)。"""
    t = str(req.get("t") or "")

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
        if hold:
            ok, err = _xdo(["keydown", "--clearmodifiers", sym])
            if not ok:
                return False, {"error": "xdotool_failed", "detail": err}
            threading.Event().wait(hold / 1000.0)
            ok2, err2 = _xdo(["keyup", "--clearmodifiers", sym])
            if not ok2:
                return False, {"error": "xdotool_failed", "detail": err2}
        else:
            ok, err = _xdo(["key", "--clearmodifiers", sym])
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
        # 静默截断，表现为「划得快反而走得少」。xdotool 单次移 1200 没问题。
        dx, dy = max(-1200, min(1200, dx)), max(-1200, min(1200, dy))
        if not dx and not dy:
            return True, {"dx": 0, "dy": 0}
        ok, err = _xdo(["mousemove_relative", "--", str(dx), str(dy)])
        if not ok:
            return False, {"error": "xdotool_failed", "detail": err}
        return True, {"dx": dx, "dy": dy}

    if t == "click":
        _wake_before_input()
        try:
            n = int(req.get("n") or 1)
        except (TypeError, ValueError):
            return False, {"error": "bad_n"}
        n = 2 if n >= 2 else 1
        ok, err = _xdo(["click", "1"])
        if not ok:
            return False, {"error": "xdotool_failed", "detail": err}
        if n == 2:
            threading.Event().wait(0.08)
            ok2, err2 = _xdo(["click", "1"])
            if not ok2:
                return False, {"error": "xdotool_failed", "detail": err2}
        return True, {"n": n}

    if t == "scroll":
        _wake_before_input()
        try:
            dy = int(req.get("dy") or 0)
        except (TypeError, ValueError):
            return False, {"error": "bad_delta"}
        if not dy:
            return True, {"dy": 0}
        button = "4" if dy < 0 else "5"
        for _ in range(min(5, abs(dy))):
            ok, err = _xdo(["click", button])
            if not ok:
                return False, {"error": "xdotool_failed", "detail": err}
        return True, {"dy": dy}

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
            return True, payload
        # 启动器不在也还能报个代理自己的状态，别整条断掉
        return True, {"agent": "ok", "launcher": payload.get("error"),
                      "version": app_version()}

    if t == "pointer_mode":
        # 以前只回一句确认、什么都不做。但 TV 侧有个 unclutter 在跑（2 秒不动
        # 就藏光标），触控板模式下用户停一下看屏幕，箭头就没了，看起来像
        # 「划了没反应」。现在转给启动器，进触控板就停 unclutter，退出再开。
        v = str(req.get("v") or "on").strip().lower()
        okc, payload = _ctl({"t": "pointer_mode", "v": v})
        if okc:
            return True, dict(payload, mode=payload.get("mode") or v)
        # 老启动器没有这个分支：至少保持原来的确认语义，别把触控板弄坏
        return True, {"mode": "pad" if v in ("on", "1", "true", "pad") else "key"}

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


# 配对窗口（审计 2026-12-09 F-05）。原来发现协议是谁问谁拿长期 token：
# 同网段任何一台机器发一个 UDP 包就当上遥控器。现在默认只在「配对窗口」
# 开着的时候发 token：
#   * 窗口文件由 root 面板写（/usr/local/share/fnos-tv/remote-pair，内容是
#     到期时间戳），面板里点「允许新手机配对」就写一次；
#   * 电视装好后还没成功配过任何手机时，代理启动后自动开 10 分钟，
#     保证第一次装机不用先去点按钮；
#   * 配对成功一次就在用户目录留标记，之后只认面板开的窗口。
PAIR_FILE = os.environ.get(
    "FNOS_TV_REMOTE_PAIR_FILE", "/usr/local/share/fnos-tv/remote-pair")
PAIR_MARKER = os.path.join(
    os.path.expanduser("~"), ".local", "state", "fnos-tv", "remote-paired")
FIRST_PAIR_GRACE = 600


def _pair_window_left():
    """配对窗口剩余秒数；0 表示关闭。"""
    now = time.time()
    until = 0.0
    try:
        with open(PAIR_FILE, encoding="utf-8") as fh:
            until = float((fh.read() or "0").strip())
    except (OSError, ValueError):
        until = 0.0
    left = until - now
    if left > 0:
        return int(left)
    if not os.path.exists(PAIR_MARKER):
        boot = time.time() - _AGENT_STARTED
        if boot < FIRST_PAIR_GRACE:
            return int(FIRST_PAIR_GRACE - boot)
    return 0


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


def serve_discovery(port, cmd_port, token):
    """UDP 广播应答：手机把 DISCOVER_MAGIC 发到 18691，回一条带地址的 JSON。

    只有配对窗口开着才把 token 带回去；关着时回 need_pair，手机端（新版）
    会提示「请在电视上打开配对」。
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
        # 窗口开、或者这台手机以前配对成功过（按**来源 IP**认），就继续给 token。
        # 审计 FNTV-06：以前这里和下面的 _remember 用的都是上面被改写成
        # 本机出口地址的 ip，等于把 NAS 自己写进了白名单 —— 一台手机配对过，
        # 同网段谁来问都拿得到 token。现在只认 addr[0]。
        open_ = _pair_window_left() > 0 or src in _paired_ips()
        reply = {
            "magic": DISCOVER_REPLY,
            "name": host,
            "port": cmd_port,
            "ip": ip,
            "ver": app_version(),
            "pair": open_,
            "need_pair": not open_,
            # 审计 2026-12-09（F-05）：窗口没开就不给 token。窗口开时这一次
            # 配对成功后立刻落标记，下次起只认面板手动开的窗口。
            "token": token if open_ else "",
            "features": ["key", "pointer", "click", "scroll",
                         "home", "volume", "voice", "open",
                         "voice_begin", "voice_end", "voice_text", "pointer_mode"],
        }
        sock.sendto(json.dumps(reply, ensure_ascii=False).encode(), addr)
        if open_:
            _mark_paired()
            _remember_paired_ip(src)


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
        want = self.server.token
        got = self.headers.get("X-Tv-Token") or ""
        return bool(want) and secrets.compare_digest(got, want)

    def do_POST(self):
        path = self.path.split("?")[0].rstrip("/")
        if path not in ("/cmd", "/voice"):
            self._json({"ok": False, "error": "not_found"}, 404)
            return
        if not self._auth():
            self._json({"ok": False, "error": "unauthorized"}, 401)
            return
        if path == "/voice":
            self._handle_voice()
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

        ok, payload = _apply(req)
        # 每条回包都带版本号。以前只有 state 带，手机按完键状态行就从
        # 「面板 1.11.37 · 已响应」掉成「已响应」，看着像掉线了。
        # 放在统一出口，新加的指令类型也自动带上。
        resp = dict(payload, ok=ok)
        resp.setdefault("version", app_version())
        self._json(resp)

    def _handle_voice(self):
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
