#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""直播（原生窗口版）。

为什么要有这个文件：网页版直播必须依赖启动器的按键回桥和 mpv 叠层，
而 kiosk 没有合成器——页面 UI 和 mpv 是两条窗口栈，谁在上面只能二选一。
原生版把「视频 + 菜单」放进同一个进程：mpv 用 --wid 嵌进我们的窗口，
侧栏/控制条是独立无边框窗口，永远压在视频之上。按键也只由这个进程处理，
不再经过任何 JS 回桥。
"""
import argparse
import json
import os
import re
import socket
import stat
import subprocess
import shutil
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request

# 音量的唯一实现在 tv_volume.py（启动器 / 直播 / 原生播放器共用一份）。
# 单独部署时这个文件与本文件同目录；再兜一个应用中心目录，防止只拷了直播。
for _extra in ("/usr/local/bin",
               (os.path.join(os.environ.get("TRIM_APPDEST", ""), "server")
                if os.environ.get("TRIM_APPDEST") else ""),
               "/var/apps/fnos-desktop/target/server",
               "/usr/local/apps/@appcenter/fnos-desktop/server"):
    if not _extra:
        continue
    if _extra not in sys.path:
        sys.path.append(_extra)
try:
    from fnos_tv_voice_intent import resolve_channel
except Exception:                     # 只部署直播时没有语音模块，不影响启动
    def resolve_channel(_channels, _query):
        return (-1, "")

try:
    from vaapi_gpu import select_decoder, present_args
except Exception:                     # 单独部署缺文件：仍按 auto-safe 走
    def select_decoder(prefer_intel=False):
        return {"hwdec": "auto-safe", "device": "", "env": {}}

    def present_args():
        return ["--x11-present=no", "--opengl-swapinterval=0"]

    def intel_decoder():
        return None
try:
    import tv_volume
except Exception as _tv_exc:          # 部署缺文件：直播照常能看，音量靠启动器
    tv_volume = None
    print("[live] tv_volume 不可用（音量键改由启动器处理）：%r" % (_tv_exc,),
          flush=True)
try:
    from tv_volume_osd import VolumeCard
except Exception as _osd_exc:  # 旧包/单文件部署兜底
    VolumeCard = None
    print("[live] tv_volume_osd 不可用：%r" % (_osd_exc,), flush=True)

from PyQt6.QtCore import QEvent, QPoint, QRect, QRectF, Qt, QTimer
from PyQt6.QtGui import (QColor, QFont, QFontMetrics, QKeyEvent,
                         QLinearGradient, QPainter, QPen, QPixmap)
from PyQt6.QtWidgets import (QAbstractItemView, QApplication, QLabel,
                             QListWidget, QVBoxLayout,
                             QWidget)
# 端口/接口来自公共契约包（仓库 app/lib，装机 /usr/local/bin）
_REPO_LIB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib")
for _cand in ("/usr/local/bin", "/usr/lib/fntv/python", _REPO_LIB,
              os.path.dirname(os.path.abspath(__file__))):
    if os.path.isdir(os.path.join(_cand, "fntv_contracts")):
        if _cand not in sys.path:
            sys.path.insert(0, _cand)
        break
from fntv_contracts import api as C_API, paths as C_PATHS, ports as C_PORTS
from fntv_contracts import typography as C_TYPO



def ui_scale(screen_height=None):
    """视觉尺寸系数：屏幕高度相对 1080p 的倍数。

    为什么需要它：侧栏宽度是按屏幕比例算的（0.26 × 屏宽），字号却是写死的
    像素值（title 34px / 正文 30px）。在 1080p 上还算协调，到真机那块
    3840×2160 上就变成「框占了 1000+px、字还是 30px」——用户在电视上看到
    的就是又宽又小、右侧五行设置只占顶上一条。所有视觉尺寸统一乘这个系数，
    1080p 下系数是 1.0，观感与以前完全一致。

    screen_height 只为测试注入（不传就用主屏高度）。
    """
    if screen_height is None:
        scr = QApplication.primaryScreen()
        try:
            screen_height = scr.geometry().height() if scr is not None else 1080
        except Exception:
            screen_height = 1080
    return C_TYPO.scale_for_height(screen_height or 1080)


def _px(v, screen_height=None):
    """按系数取整像素（字号/内边距/间距都用它）。"""
    return C_TYPO.px(v, ui_scale(screen_height), 1)



def _private_dir(*candidates):
    """取一个只属于当前用户的目录（0700）；拒绝符号链接和他人属主。

    为什么不用 /tmp/fnos-tv-native-live.sock 这种固定路径：/tmp 全局可写，
    任何本地用户都能提前把该路径做成符号链接，我们写日志/建 socket 时
    就落到别人的目标上（覆盖任意文件）。真机上 /tmp 里堆了几十个历史
    socket 也说明固定路径从不清理。
    """
    uid = os.geteuid()
    for path in candidates:
        if not path:
            continue
        try:
            os.makedirs(path, mode=0o700, exist_ok=True)
            st = os.lstat(path)
        except OSError:
            continue
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            continue
        if st.st_uid not in (0, uid):
            continue
        try:
            os.chmod(path, 0o700)
        except OSError:
            continue
        return path
    return ""


def _runtime_root():
    xdg = (os.environ.get("XDG_RUNTIME_DIR") or "").strip()
    root = _private_dir(os.path.join(xdg, "fnos-tv-live") if xdg else "",
                        "/run/user/%d/fnos-tv-live" % os.geteuid())
    if root:
        return root
    try:
        return tempfile.mkdtemp(prefix="fnos-tv-live-")
    except OSError:
        return ""


_RUN_DIR = _runtime_root()


CONF = "/usr/local/share/fnos-tv/live_source.json"
LIVE_DIR = "/usr/local/bin/fnos-tv-live"
API = ("http://127.0.0.1:%d/api/channels" % C_PORTS.LIVE)


# 启动器在无显示 GPU/关闭硬件加速时设置：XWayland/cage 软件合成下原生
# 子窗口(WA_NativeWindow) update()/repaint() 不一定提交到屏幕，需要 remap。
SOFTWARE_RENDER = os.environ.get("FNOS_TV_SOFTWARE_RENDER") == "1"

def log(msg):
    print("[live] %s" % msg, flush=True)


# ---------------------------------------------------------------- 系统音量
# 具体读/写/夹取/持久化全在 tv_volume.py。这里只留 FLASH 用的步长。
#
# 为什么不再在这里写一份 pactl：历史上音量在「启动器 / 直播 / 原生播放器」各写过
# 一遍，结果改一处坏另一处，用户看到的永远是「音量又不好使了」。现在只有一份。
#
# 这一层本身也只是**兜底**：正常情况下启动器已经在 X root 上把这些键抓走了
# （见 tv_volume.Hotkeys），直播进程根本收不到音量键。留着它是因为「两层都坏
# 才真坏」——启动器没抓到键时，直播仍然能让音量动。
VOLUME_STEP = 5


# 默认不内置任何直播源：这里曾经写着一个真实可用的 m3u 地址（作者自己 NAS 的），
# 装到别人机器上会默认去连那台机器，也把私有内网地址带进了公开仓库。
# 没配源时 load_source() 回空串，由界面按「还没配置直播源」处理。
DEFAULT_SOURCE = ""
_LAST_FETCH_ERROR = ""


def configured_source():
    """面板里真正保存过的 m3u 地址；没配置返回空串。

    以前 `load_source()` 无论配置是否存在都返回一个默认地址，于是网络慢、
    频道列表还没拉到时界面一律说「还没有配置直播源」——把加载失败误报成
    用户没配置。这个函数只负责区分「确实没配」和「配了但连不上」。
    """
    try:
        with open(CONF, encoding="utf-8") as fh:
            data = json.load(fh)
        return (data.get("m3u") or "").strip()
    except (OSError, ValueError):
        return ""


def load_source():
    url = configured_source()
    return url or DEFAULT_SOURCE


def _set_fetch_error(msg):
    global _LAST_FETCH_ERROR
    _LAST_FETCH_ERROR = (msg or "").strip()


def _state_dir():
    """跨重启保留的小状态目录（上次播到哪个台）。

    不能用 _RUN_DIR：它在 XDG_RUNTIME_DIR（/run/user/<uid>，tmpfs）里，
    重启就没了，而这里要的正是「退出再进、甚至重启后还接着播」。
    """
    base = (os.environ.get("XDG_STATE_HOME") or "").strip()
    if not base:
        base = os.path.join(os.path.expanduser("~"), ".local", "state")
    return _private_dir(os.path.join(base, "fnos-tv-live"))


def last_channel_path():
    d = _state_dir()
    return os.path.join(d, "last_channel.json") if d else ""


def load_last_channel():
    """读上次播放的频道（name + url）。读不到/坏了都返回 None，按从头播处理。"""
    path = last_channel_path()
    if not path:
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    name = str(data.get("name") or "").strip()
    url = str(data.get("url") or "").strip()
    if not name and not url:
        return None
    return {"name": name, "url": url}


def save_last_channel(ch):
    """原子写：进程被 kill / 拔电源时不会留下半个 JSON。"""
    path = last_channel_path()
    if not path:
        return
    tmp = path + ".part"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"name": ch.get("name") or "", "url": ch.get("url") or ""},
                      fh, ensure_ascii=False)
            fh.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except OSError as exc:
        log("保存上次频道失败：%r" % (exc,))


def resume_index(channels, saved):
    """上次播的频道在本次频道表里的下标；找不到就 0（从头播）。

    为什么不存索引：换源/增删台都会让索引指到别的台上。
    url 是频道唯一标识，先按 url 找；名字兜底（有的源每次给不同签名的 url）。
    """
    if not channels or not saved:
        return 0
    url = (saved.get("url") or "").strip()
    if url:
        for i, ch in enumerate(channels):
            if (ch.get("url") or "").strip() == url:
                return i
    name = (saved.get("name") or "").strip()
    if name:
        for i, ch in enumerate(channels):
            if (ch.get("name") or "").strip() == name:
                return i
    return 0


def port_open(port, timeout=0.3):
    try:
        s = socket.create_connection(("127.0.0.1", int(port)), timeout)
        s.close()
        return True
    except OSError:
        return False


def ensure_backend():
    """直播后端（127.0.0.1:8765）没起就请 systemd 拉起来。

    启动器有后端空闲回收，原生直播必须能独立拉起，否则拿不到频道列表。
    2.7.83 起后端是用户单元 fntv-side@live：原生播放器不再自己 Popen，
    否则又会造出一个不归任何人管的孤儿（这正是之前那条
    「启动器回收不掉、ppid=1 跑一整晚」的来源）。
    """
    if port_open(C_PORTS.LIVE):
        return True
    script = os.path.join(LIVE_DIR, "server.py")
    if not os.path.isfile(script):
        log("后端入口缺失：%s" % script)
        return False
    env = dict(os.environ)
    env.setdefault("XDG_RUNTIME_DIR", "/run/user/%d" % os.getuid())
    try:
        proc = subprocess.run(
            ["systemctl", "--user", "start", "fntv-side@live.service"],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=15)
        log("请 systemd 启动 fntv-side@live rc=%d %s"
            % (proc.returncode,
               (proc.stdout or b"").decode("utf-8", "replace").strip()[:160]))
        if proc.returncode != 0:
            return False
    except (OSError, subprocess.SubprocessError) as exc:
        log("拉起后端失败：%r" % (exc,))
        return False
    deadline = time.time() + 6
    while time.time() < deadline:
        if port_open(C_PORTS.LIVE):
            return True
        time.sleep(0.03)
    return False


def fetch_channels_via_api(timeout=12):
    """首选本地后端 /api/channels（它负责代理上游 m3u，也能复用面板里配的源）。"""
    try:
        with urllib.request.urlopen(API, timeout=timeout) as resp:
            data = json.load(resp)
    except Exception as exc:
        log("读 /api/channels 失败：%r" % (exc,))
        _set_fetch_error("本地直播服务暂时没有响应")
        return []
    items = data.get("channels") if isinstance(data, dict) else data
    out = []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        url = str(it.get("url") or "").strip()
        if not url:
            continue
        out.append({"name": str(it.get("name") or "频道%d" % (len(out) + 1)),
                    "url": url})
    if not out:
        _set_fetch_error("本地直播服务返回了空频道列表")
    return out


def fetch_channels(url, timeout=8):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "fnos-tv"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            text = resp.read().decode("utf-8", "replace")
    except Exception as exc:
        log("拉取频道列表失败：%r" % (exc,))
        _set_fetch_error("连接直播源超时或地址不可达")
        return []
    out = []
    name = ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#EXTINF"):
            m = re.search(r'tvg-name="([^"]*)"', line)
            if m:
                name = m.group(1)
            elif "," in line:
                name = line.rsplit(",", 1)[1].strip()
            continue
        if line.startswith("#"):
            continue
        out.append({"name": name or "频道%d" % (len(out) + 1), "url": line})
        name = ""
    if not out:
        _set_fetch_error("直播源里没有解析到频道（空文件或格式不对）")
    return out


def _mpv_child_setup():
    """子进程父死信号：主进程被 SIGKILL（升级、崩溃、会话退出）时，
    mpv 由内核补一刀 SIGTERM，绝不留在后台继续播。"""
    try:
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        # PR_SET_PDEATHSIG = 1
        libc.prctl(1, 15, 0, 0, 0)
    except Exception:
        pass


class Mpv:
    """极简 mpv 控制：--wid 嵌进给定窗口，JSON IPC 发命令。"""

    def __init__(self, wid, settings=None):
        self.wid = int(wid)
        self.settings = dict(settings or DEFAULT_SETTINGS)
        self.proc = None
        self.decoder = select_decoder()
        self.url = ""
        # 每次进程独立 socket：多个实例/残留不会互相抢（真机踩过）。
        # 路径放在私有目录里，不再是 /tmp 固定名（见 _private_dir 注释）。
        name = "native-live-%d.sock" % os.getpid()
        self.sock = (os.path.join(_RUN_DIR, name) if _RUN_DIR
                     else "/tmp/" + name)
        try:
            if os.path.exists(self.sock):
                os.unlink(self.sock)
        except OSError:
            pass

    @staticmethod
    def _logpath():
        """mpv 日志路径：私有目录优先，退回 /tmp（按 uid 区分，避免跨用户冲突）。"""
        name = "mpv-%d.log" % os.getuid()
        return os.path.join(_RUN_DIR, name) if _RUN_DIR else "/tmp/fnos-tv-native-" + name

    def start(self):
        args = [shutil.which("mpv") or "/usr/bin/mpv", "--no-config", "--no-border", "--no-osc",
                "--no-osd-bar", "--osd-level=0", "--no-input-default-bindings",
                # mpv 默认从 VO 窗口抢键盘；--wid 嵌入后它建的子窗口会把焦点抢走，
                # Qt 就再也收不到遥控器按键（真机：画面正常、按键全哑）。
                "--input-vo-keyboard=no", "--input-terminal=no",
                "--input-conf=/dev/null", "--no-terminal", "--really-quiet",
                # --idle=yes 必须加：没有它 mpv 没有输入文件时会立刻退出，
                # 我们又是「先起进程、稍后再 loadfile」，结果就是 mpv 秒退、
                # 屏幕上永远黑（真机 2026-11-18 定位）。
                # --force-window=no：不要再在「还没 loadfile」时建一个全屏黑窗。
                # 真机 2026-11-24：频道列表为空时启动器仍会起 mpv，idle 黑窗
                # 直接盖住 Qt 菜单，遥控器返回键也进不来，整屏卡死。
                "--idle=yes", "--force-window=no", "--focus-on-open=no",
                "--keep-open=no",
                "--cache=yes", "--demuxer-max-bytes=64MiB",
                "--hwdec=" + self.decoder.get("hwdec", "auto-safe"),
                # 真机 2026-11-24：Intel 显示器走 XPresent 时每帧交换被拖到 ~1s，
            # 画面像 PPT（estimated-display-fps≈1），但解码器本身是 vaapi 硬解。
            # 关掉 XPresent + 不等待垂直同步，让 X11 直接呈现，1080p60 下恢复满帧。
            # 必须显式指定 x11egl：TV 桌面跑在 cage/Wayland 会话里，环境带着
            # WAYLAND_DISPLAY，mpv 的 gpu VO 会优先探测并选中 Wayland 后端，
            # --wid（X11 窗口 id）形同虚设，结果另建一个独立 Wayland 窗口抢走
            # 键盘焦点，直播主窗口 X 焦点变 None，遥控器按键全部失效。
            # 影视TV/红果TV 都已显式用 x11egl；直播这里漏了。
            "--vo=gpu", "--gpu-context=x11egl", "--ao=pulse",
            *present_args(),
                # 「提前缓冲」直接决定 mpv 的预读秒数：网页版是
                # Hls({maxBufferLength})，原生版必须是 mpv 自己的参数，
                # 否则同一个设置项在两条路径上一个生效一个不生效。
                "--demuxer-readahead-secs=%d" % int(self.settings.get("bufferAhead", 20)),
                "--cache-secs=%d" % int(self.settings.get("bufferAhead", 20)),
                # 「画面模式」：自适应=保持比例，强制全屏=裁切铺满（网页是
                # object-fit:cover，mpv 里对应 panscan=1.0，不是拉伸变形）。
                "--panscan=%s" % ("1.0" if self.settings.get("scaleMode") == "fill"
                                  else "0.0"),
                "--wid=%d" % self.wid,
                "--log-file=%s" % self._logpath(),
                "--input-ipc-server=%s" % self.sock]
        if self.decoder.get("device"):
            args += ["--vaapi-device=" + self.decoder["device"]]
        log("启动 mpv，wid=%d（解码：%s）" % (self.wid, self.decoder.get("label", "默认")))
        # 必须持有文件对象：Popen 结束后局部变量被回收会关掉 fd，mpv 一写日志
        # 就 EPIPE 退出（真机现象：mpv 起来就消失、日志全空）。
        # 日志文件按 uid 区分并且失败不能致命：root 手跑会创建 0600 的文件，
        # 桌面会话用户（tvuser）再启动时 open 失败 → 异常 → 应用秒退
        # （真机 2026-11-18：启动器拉不起来、手动跑正常）。
        logpath = self._logpath()
        try:
            flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            fd = os.open(logpath, flags, 0o600)
            logf = os.fdopen(fd, "ab", buffering=0)
        except OSError:
            logf = subprocess.DEVNULL
        self._logf = logf
        env = dict(os.environ)
        env.update(self.decoder.get("env") or {})
        self.proc = subprocess.Popen(args, stdin=subprocess.DEVNULL,
                                     stdout=logf, stderr=logf,
                                     start_new_session=True, env=env,
                                     preexec_fn=_mpv_child_setup)
        # 等 IPC socket 就绪，避免第一条 loadfile 打空
        deadline = time.time() + 3
        while time.time() < deadline:
            if os.path.exists(self.sock) or (self.proc.poll() is not None):
                break
            time.sleep(0.05)
        if self.proc.poll() is not None:
            log("mpv 启动即退出（code=%s）" % self.proc.returncode)

    def command(self, argv):
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(0.4)
            s.connect(self.sock)
            s.sendall((json.dumps({"command": argv}) + "\n").encode())
            s.close()
            return True
        except OSError:
            return False

    def get_properties(self, names):
        """一次 IPC 连接读取多个属性；失败/超时返回空 dict。

        缓冲状态要轮询 8 个值，逐条发命令会在 UI 线程里频繁建 socket。
        这里一次写多个带 request_id 的命令，再读到全部回复为止。
        """
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(0.35)
            s.connect(self.sock)
            for i, name in enumerate(names, 1):
                s.sendall((json.dumps({"command": ["get_property", name],
                                       "request_id": i}) + "\n").encode())
            out = {}
            seen = set()
            buf = b""
            # HLS 换分片的瞬间，video-format/time-pos/cache-* 等属性会返回
            # "property unavailable"；以前只统计 success，遇到一个 unavailable
            # 就等不到全部回包、阻塞到超时返回 {}，12 秒后被误判为「播放器没有
            # 响应」把 mpv 杀掉。收到任意结果（success 或明确失败）都算已应达，
            # 只把拿到的属性交给上层，由上层按可用字段做缓冲/卡顿判断。
            while len(seen) < len(names):
                chunk = s.recv(4096)
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    try:
                        msg = json.loads(line.decode("utf-8", "ignore"))
                    except ValueError:
                        continue
                    rid = msg.get("request_id")
                    if not rid or not (1 <= rid <= len(names)):
                        continue
                    seen.add(rid)
                    if msg.get("error") in (None, "success"):
                        out[names[rid - 1]] = msg.get("data")
            s.close()
            return out
        except OSError:
            return {}

    def play(self, url):
        self.url = url
        self.command(["loadfile", url, "replace"])
        self.command(["set_property", "pause", False])

    def apply_settings(self, cfg):
        """改设置立刻作用于正在播的 mpv（网页版也是这样即改即生效）。"""
        self.settings = dict(cfg or DEFAULT_SETTINGS)
        ahead = int(self.settings.get("bufferAhead", 20))
        self.command(["set_property", "demuxer-readahead-secs", ahead])
        self.command(["set_property", "cache-secs", ahead])
        self.command(["set_property", "panscan",
                      1.0 if self.settings.get("scaleMode") == "fill" else 0.0])

    def restart_with_intel(self):
        """不再跨卡切 Intel；只使用显示器所在 GPU。"""
        return False

    def stop(self):
        """退出/换台必须真正收掉 mpv。

        1.9.78 为了删 Intel fallback，把这段 stop() 一起删掉了：直播退出时
        `win.mpv.stop()` 抛 AttributeError，Qt aboutToQuit 槽异常直接 abort
        （真机 code=134），mpv 因为 start_new_session=True 变成孤儿继续播。
        连续开关三次就叠了三路画面（撕裂 + 近 1 秒延迟）。这里恢复 stop，
        并且先 quit IPC，再 terminate，最后 SIGKILL，保证不留进程/僵尸。
        """
        proc = self.proc
        self.proc = None
        if proc is None:
            try:
                if os.path.exists(self.sock):
                    os.unlink(self.sock)
            except OSError:
                pass
            return
        self.command(["quit"])
        try:
            proc.wait(timeout=1.5)
        except Exception:
            try:
                proc.terminate()
            except OSError:
                pass
            try:
                proc.wait(timeout=2.0)
                return
            except Exception:
                pass
            try:
                proc.kill()
            except OSError:
                pass
            try:
                proc.wait(timeout=2.0)
            except Exception:
                pass
        try:
            if os.path.exists(self.sock):
                os.unlink(self.sock)
        except OSError:
            pass


class Overlay(QWidget):
    """浮层：传入 parent 时作为主窗口的原生子窗口，直接压在 mpv 子窗口之上。

    顶层浮层在 cage/Xwayland 下会受主窗口 StaysOnTop/WM 分层影响，xdotool
    windowraise 不一定能把它抬到主窗口上面（真机表现为失败后一片黑）；
    作为主窗口的 WA_NativeWindow 子控件后，raise_() 就是在同一个 X 父窗口里
    调整兄弟叠层，稳定盖住 mpv。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._as_child = parent is not None
        if self._as_child:
            self.setAttribute(Qt.WidgetAttribute.WA_NativeWindow, True)
        else:
            # X11BypassWindowManagerHint：主窗口是 WM 的 fullscreen（始终在最上层），
            # 普通顶层窗口压不上去；绕过 WM 由我们自己叠层，才能稳定盖在视频上。
            self.setWindowFlags(Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                                | Qt.WindowType.WindowStaysOnTopHint
                                | Qt.WindowType.X11BypassWindowManagerHint
                                | Qt.WindowType.WindowDoesNotAcceptFocus)
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setStyleSheet("background:#12131a;color:#eee;"
                           "font-family:'Noto Sans CJK SC';"
                           "font-size:%dpx;" % _px(30))

    def show_above(self):
        """显示并压到最上层。"""
        self.show()
        self.raise_()
        if self._as_child:
            return
        try:
            subprocess.run(["xdotool", "windowraise", str(int(self.winId()))],
                           capture_output=True, timeout=2)
        except Exception:
            pass


class LoadingPanel(Overlay):
    """加载/缓冲浮层：转圈 + 标题 + 实时网速/缓冲进度。

    直播以前的加载过程只有黑屏，网络慢时用户看不出是在连、已经失败，还是
    根本没配源。这个浮层始终盖在视频上，失败时同一块面板转成可重试提示。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        # 不要用 background:transparent：原生子窗口若被 Qt 选成 ARGB/透明
        # 表面，无 GPU 的 XWayland/cage 软件合成下整窗不上屏（只留黑场/旧帧）。
        # 面板本来就是全屏不透明自绘（paintEvent 填 #08090d），用同色实底。
        self.setStyleSheet("background:#08090d;")
        self._title = "正在加载…"
        self._detail = ""
        self._spinning = True
        self._angle = 0
        self._tick = QTimer(self)
        self._tick.setInterval(90)
        self._tick.timeout.connect(self._advance)
        self.hide()

    def _advance(self):
        self._angle = (self._angle + 12) % 360
        self.repaint()

    def showEvent(self, ev):
        super().showEvent(ev)
        if self._spinning:
            self._tick.start()

    def hideEvent(self, ev):
        self._tick.stop()
        super().hideEvent(ev)

    def _schedule_software_present(self):
        """无 GPU 的 XWayland/cage 软件合成下，状态切换当轮 repaint 不会
        触发合成器提交，屏幕会停留在上一帧；下一轮事件循环再整窗 repaint
        才会把完整新帧（标题/正文/图标）提交上屏。"""
        if not SOFTWARE_RENDER or self._as_child:
            return
        QTimer.singleShot(80, self.repaint)

    def show_state(self, title, detail="", spinning=True):
        changed = (title, detail, spinning) != (self._title, self._detail,
                                                self._spinning)
        if self._spinning != spinning:
            self._angle = 0
        self._title = title
        self._detail = detail
        self._spinning = spinning
        if spinning:
            self._tick.start()
        else:
            self._tick.stop()
        if changed:
            # 原生子窗口（WA_NativeWindow）在无 GPU 的 XWayland/cage 里走
            # update() 只提交局部/旧 backing store，状态切换后屏幕上仍残留
            # 旧转圈帧（VM 已复现）；同步整窗重绘才能保证新文案真正呈现。
            self.repaint()
        if not self.isVisible():
            self.show_above()
        if changed:
            self._schedule_software_present()

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.fillRect(self.rect(), QColor(8, 9, 13))
        w, h = self.width(), self.height()
        r = _px(46)
        cx, cy = w // 2, int(h * 0.40)
        if self._spinning:
            pen = QPen(QColor("#4b8dff"))
            pen.setWidth(_px(8))
            p.setPen(pen)
            p.drawArc(QRect(cx - r, cy - r, r * 2, r * 2),
                      -self._angle * 16, 300 * 16)
        else:
            pen = QPen(QColor("#e0a33a"))
            pen.setWidth(_px(6))
            p.setPen(pen)
            p.drawEllipse(QRect(cx - r, cy - r, r * 2, r * 2))
            p.setPen(QColor("#e0a33a"))
            f = QFont("Noto Sans CJK SC")
            f.setPixelSize(C_TYPO.role_px("display", ui_scale(), 8))
            f.setBold(True)
            p.setFont(f)
            p.drawText(QRect(cx - r, cy - r, r * 2, r * 2),
                       Qt.AlignmentFlag.AlignCenter, "!")
        f = QFont("Noto Sans CJK SC")
        f.setPixelSize(C_TYPO.role_px("heading", ui_scale(), 8))
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor("#f2f4f8"))
        p.drawText(QRect(0, cy + r + _px(34), w, _px(64)),
                   Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                   self._title)
        if self._detail:
            f.setPixelSize(C_TYPO.role_px("subtitle", ui_scale(), 8))
            f.setBold(False)
            p.setFont(f)
            p.setPen(QColor("#9aa3b2"))
            p.drawText(QRect(_px(80), cy + r + _px(102), w - _px(160),
                             _px(180)),
                       Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop
                       | Qt.TextFlag.TextWordWrap, self._detail)
        p.end()


# ---------------------------------------------------------------- 视觉常量
# 全部取自 app/www/tv/css/player.css：原生直播窗口与网页播放页共用同一套
# 颜色、圆角、间距、字号，1080p 下 1:1，4K 按 ui_scale 放大。
# 这样「Chromium 播」和「mpv 播」看到的菜单是同一套，不再有两副面孔。
C_BG = "#0a0a0f"
C_CARD = (255, 255, 255, 10)          # rgba(255,255,255,0.03)
C_CARD_ACTIVE = (255, 255, 255, 13)   # rgba(255,255,255,0.05)
C_BORDER = (255, 255, 255, 16)        # rgba(255,255,255,0.06)
C_BLUE = "#3b82f6"


def _rgba(t):
    return QColor(t[0], t[1], t[2], t[3])


def _ui_font(role, bold=False, mono=False):
    """字体只接受公共字号角色（caption/label/body/...），不再传裸数字。"""
    f = QFont("DejaVu Sans Mono" if mono else "Noto Sans CJK SC")
    f.setPixelSize(C_TYPO.role_px(role, ui_scale(), 8))
    f.setBold(bold)
    return f


def _grad_top(w, h):
    g = QLinearGradient(0, 0, 0, h)
    g.setColorAt(0.0, QColor(0, 0, 0, 235))
    g.setColorAt(1.0, QColor(0, 0, 0, 200))
    return g


def _grad_bottom(w, h):
    g = QLinearGradient(0, 0, 0, h)
    g.setColorAt(0.0, QColor(0, 0, 0, 200))
    g.setColorAt(1.0, QColor(0, 0, 0, 235))
    return g


def _icon(p, name, rect, color):
    """按网页那套图标手绘（网页用 FontAwesome，原生窗口没有字体图标）。"""
    p.save()
    pen = QPen(QColor(color))
    pen.setWidthF(_px(3))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    x, y, w, h = rect.x(), rect.y(), rect.width(), rect.height()
    cx, cy = x + w / 2.0, y + h / 2.0
    s = min(w, h)
    if name == "back":
        p.drawLine(QPoint(int(x + s * 0.2), int(cy)),
                   QPoint(int(x + s * 0.8), int(cy)))
        p.drawLine(QPoint(int(x + s * 0.2), int(cy)),
                   QPoint(int(x + s * 0.45), int(cy - s * 0.25)))
        p.drawLine(QPoint(int(x + s * 0.2), int(cy)),
                   QPoint(int(x + s * 0.45), int(cy + s * 0.25)))
    elif name == "list":
        for i, dy in enumerate((-0.28, 0.0, 0.28)):
            p.drawLine(QPoint(int(cx - s * 0.32), int(cy + s * dy)),
                       QPoint(int(cx + s * 0.32), int(cy + s * dy)))
    elif name == "settings":
        p.drawEllipse(QPoint(int(cx), int(cy)), int(s * 0.18), int(s * 0.18))
        for i in range(8):
            import math
            a = i * math.pi / 4.0
            p.drawLine(QPoint(int(cx + s * 0.30 * math.cos(a)),
                              int(cy + s * 0.30 * math.sin(a))),
                       QPoint(int(cx + s * 0.42 * math.cos(a)),
                              int(cy + s * 0.42 * math.sin(a))))
    elif name == "sync":
        p.drawArc(QRect(int(cx - s * 0.30), int(cy - s * 0.30),
                        int(s * 0.60), int(s * 0.60)), 40 * 16, 270 * 16)
        p.drawLine(QPoint(int(cx + s * 0.28), int(cy - s * 0.30)),
                   QPoint(int(cx + s * 0.10), int(cy - s * 0.34)))
    elif name == "expand":
        d = s * 0.30
        for sx, sy in ((-1, -1), (1, -1), (-1, 1), (1, 1)):
            ax, ay = cx + sx * d, cy + sy * d
            p.drawLine(QPoint(int(ax), int(ay)),
                       QPoint(int(ax - sx * s * 0.16), int(ay)))
            p.drawLine(QPoint(int(ax), int(ay)),
                       QPoint(int(ax), int(ay - sy * s * 0.16)))
    elif name == "play":
        p.setBrush(QColor(color))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawPolygon(QPoint(int(cx - s * 0.18), int(cy - s * 0.26)),
                      QPoint(int(cx - s * 0.18), int(cy + s * 0.26)),
                      QPoint(int(cx + s * 0.28), int(cy)))
    elif name == "pause":
        p.setBrush(QColor(color))
        p.setPen(Qt.PenStyle.NoPen)
        bw = s * 0.11
        p.drawRect(QRect(int(cx - s * 0.20), int(cy - s * 0.26),
                         int(bw), int(s * 0.52)))
        p.drawRect(QRect(int(cx + s * 0.09), int(cy - s * 0.26),
                         int(bw), int(s * 0.52)))
    elif name == "prev":
        p.setBrush(QColor(color))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawPolygon(QPoint(int(cx + s * 0.22), int(cy - s * 0.22)),
                      QPoint(int(cx + s * 0.22), int(cy + s * 0.22)),
                      QPoint(int(cx - s * 0.18), int(cy)))
        p.drawRect(QRect(int(cx - s * 0.30), int(cy - s * 0.22),
                         int(s * 0.08), int(s * 0.44)))
    elif name == "next":
        p.setBrush(QColor(color))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawPolygon(QPoint(int(cx - s * 0.22), int(cy - s * 0.22)),
                      QPoint(int(cx - s * 0.22), int(cy + s * 0.22)),
                      QPoint(int(cx + s * 0.18), int(cy)))
        p.drawRect(QRect(int(cx + s * 0.22), int(cy - s * 0.22),
                         int(s * 0.08), int(s * 0.44)))
    elif name == "volume":
        p.setBrush(QColor(color))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawPolygon(QPoint(int(cx - s * 0.32), int(cy - s * 0.11)),
                      QPoint(int(cx - s * 0.18), int(cy - s * 0.11)),
                      QPoint(int(cx - s * 0.02), int(cy - s * 0.30)),
                      QPoint(int(cx - s * 0.02), int(cy + s * 0.30)),
                      QPoint(int(cx - s * 0.18), int(cy + s * 0.11)),
                      QPoint(int(cx - s * 0.32), int(cy + s * 0.11)))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(color), _px(2)))
        for r in (0.16, 0.28):
            p.drawArc(QRect(int(cx + s * 0.02 - s * r), int(cy - s * r),
                            int(s * r * 2), int(s * r * 2)), -60 * 16, 120 * 16)
    p.restore()


class TopBar(Overlay):
    """网页播放页那条顶栏：返回 + 频道名/分类，右侧三个按钮。"""

    H = 80

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._name = ""
        self._cat = "直播"

    def set_channel(self, name, category="直播"):
        if (name, category) != (self._name, self._cat):
            self._name, self._cat = name, category
            self.update()

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = self.width(), self.height()
        p.fillRect(self.rect(), _grad_top(w, h))
        pad = _px(40)
        btn = _px(44)
        # 返回
        p.drawRoundedRect(QRectF(pad, (h - btn) / 2.0, btn, btn), _px(10), _px(10))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 26))
        p.drawRoundedRect(QRectF(pad, (h - btn) / 2.0, btn, btn), _px(10), _px(10))
        _icon(p, "back", QRect(int(pad), int((h - btn) / 2), btn, btn), "#ffffff")
        # 频道名 + 分类
        tx = pad + btn + _px(24)
        p.setFont(_ui_font("body", True))
        p.setPen(QColor("#ffffff"))
        p.drawText(QRect(tx, int(h * 0.18), w // 2, _px(32)),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   self._name or "频道")
        p.setFont(_ui_font("caption"))
        p.setPen(QColor(255, 255, 255, 153))
        p.drawText(QRect(tx, int(h * 0.55), w // 2, _px(24)),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   self._cat or "直播")
        # 右侧三个按钮
        for i, name in enumerate(("sync", "expand", "list")):
            x = w - pad - btn - i * (btn + _px(16))
            p.setBrush(QColor(255, 255, 255, 26))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(QRectF(x, (h - btn) / 2.0, btn, btn), _px(10), _px(10))
            _icon(p, name, QRect(int(x), int((h - btn) / 2), btn, btn), "#ffffff")
        p.end()


class BottomBar(Overlay):
    """网页播放页那条底栏：暂停/上一台/下一台 + 音量 + 播放设置。"""

    H = 100

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._paused = False
        self._volume = 60

    def set_state(self, paused=None, volume=None):
        changed = False
        if paused is not None and paused != self._paused:
            self._paused = paused
            changed = True
        if volume is not None and volume != self._volume:
            self._volume = volume
            changed = True
        if changed:
            self.update()

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = self.width(), self.height()
        p.fillRect(self.rect(), _grad_bottom(w, h))
        pad = _px(40)
        # 左：播放/暂停（56 圆）、上一台、下一台（44 圆角）
        cy = h / 2.0
        play = _px(56)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 38))
        p.drawEllipse(QRectF(pad, cy - play / 2.0, play, play))
        _icon(p, "pause" if self._paused else "play",
              QRect(int(pad), int(cy - play / 2), play, play), "#ffffff")
        bx = pad + play + _px(16)
        for name in ("prev", "next"):
            p.setBrush(QColor(255, 255, 255, 26))
            p.drawRoundedRect(QRectF(bx, cy - _px(22), _px(44), _px(44)),
                              _px(10), _px(10))
            _icon(p, name, QRect(int(bx), int(cy - _px(22)), _px(44), _px(44)),
                  "#ffffff")
            bx += _px(44) + _px(16)
        # 右：音量 + 滑条 + 设置
        btn = _px(44)
        x = w - pad - btn
        p.setBrush(QColor(255, 255, 255, 26))
        p.drawRoundedRect(QRectF(x, cy - btn / 2.0, btn, btn), _px(10), _px(10))
        _icon(p, "settings", QRect(int(x), int(cy - btn / 2), btn, btn), "#ffffff")
        x -= _px(20) + _px(120)
        # 音量滑条（网页宽 120，高 4，填充到当前音量）
        p.setBrush(QColor(255, 255, 255, 60))
        p.drawRoundedRect(QRectF(x, cy - _px(2), _px(120), _px(4)), _px(2), _px(2))
        p.setBrush(QColor(C_BLUE))
        p.drawRoundedRect(QRectF(x, cy - _px(2),
                                 _px(120) * max(0, min(100, self._volume)) / 100.0,
                                 _px(4)), _px(2), _px(2))
        hx = x + _px(120) * max(0, min(100, self._volume)) / 100.0
        p.setBrush(QColor("#ffffff"))
        p.drawEllipse(QRectF(hx - _px(8), cy - _px(8), _px(16), _px(16)))
        x -= _px(20) + btn
        p.setBrush(QColor(255, 255, 255, 26))
        p.drawRoundedRect(QRectF(x, cy - btn / 2.0, btn, btn), _px(10), _px(10))
        _icon(p, "volume", QRect(int(x), int(cy - btn / 2), btn, btn), "#ffffff")
        p.end()


def _x11_input_focus():
    """当前 X 输入焦点窗口 id；拿不到就返回 None（测试/无 X 环境）。"""
    try:
        import ctypes
        x = ctypes.CDLL("libX11.so.6")
        x.XOpenDisplay.restype = ctypes.c_void_p
        x.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x.XGetInputFocus.argtypes = [ctypes.c_void_p,
                                     ctypes.POINTER(ctypes.c_ulong),
                                     ctypes.POINTER(ctypes.c_int)]
        x.XCloseDisplay.argtypes = [ctypes.c_void_p]
        dpy = x.XOpenDisplay(None)
        if not dpy:
            return None
        try:
            w = ctypes.c_ulong(0)
            revert = ctypes.c_int(0)
            x.XGetInputFocus(dpy, ctypes.byref(w), ctypes.byref(rev))
            return int(w.value)
        finally:
            x.XCloseDisplay(dpy)
    except Exception:
        return None


class ClockBadge(Overlay):
    """右下角当前时间（网页 .player-clock，控制条隐藏也保留）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFixedSize(_px(110), _px(44))
        self._minute = ""

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, 160))
        p.drawRoundedRect(QRectF(0, 0, self.width(), self.height()),
                          _px(8), _px(8))
        p.setFont(_ui_font("label", True, mono=True))
        p.setPen(QColor("#ffffff"))
        p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter,
                   self._minute or time.strftime("%H:%M"))
        p.end()

    def refresh(self):
        # 只有分钟数真的变了才重绘。原生子窗口每次 update() 都会重新提交
        # 一整块 X 区域，以前每 20 秒无条件刷新一次，在 cage/Xwayland 下
        # 偶尔能看到时钟黑一下再恢复。缓存文本后 60 秒才真正重绘一次。
        minute = time.strftime("%H:%M")
        if minute != self._minute:
            self._minute = minute
            self.update()


class ChannelSidebar(Overlay):
    """左侧频道列表：照网页 .channel-sidebar / .sidebar-channel 复刻。

    只画可见行：真机有 703 个频道，703 个 QLabel 重建要 1~2 秒，这里用手工
    滚动 + 可见区裁剪，滚到哪画到哪，703 条和 12 条一样快。
    """

    WIDTH = 420
    HEADER = 72
    PAD = 24
    CARD_H = 70
    GAP = 12
    THUMB_W, THUMB_H = 60, 38

    def __init__(self, parent=None):
        super().__init__(parent)
        self.channels = []
        self.current = 0
        self.cursor = 0
        self.top = 0

    # ---- 数据 ----
    def set_state(self, channels, current):
        self.channels = list(channels or [])
        self.current = max(0, min(current, max(0, len(self.channels) - 1)))
        self.cursor = self.current
        self._ensure_visible()
        self.update()

    def _body_rect(self):
        return QRect(0, _px(self.HEADER), self.width(), self.height() - _px(self.HEADER))

    def _pitch(self):
        return _px(self.CARD_H) + _px(self.GAP)

    def _visible_rows(self):
        body_h = self._body_rect().height() - _px(self.PAD) * 2
        return max(1, body_h // self._pitch())

    def _ensure_visible(self):
        rows = self._visible_rows()
        if self.cursor < self.top:
            self.top = self.cursor
        elif self.cursor >= self.top + rows:
            self.top = self.cursor - rows + 1
        self.top = max(0, min(self.top, max(0, len(self.channels) - rows)))

    def move_sel(self, delta):
        if not self.channels:
            return
        self.cursor = max(0, min(len(self.channels) - 1, self.cursor + delta))
        self._ensure_visible()
        self.update()

    def jump_to(self, idx):
        if not self.channels:
            return
        self.cursor = max(0, min(len(self.channels) - 1, idx))
        self._ensure_visible()
        self.update()

    # ---- 绘制 ----
    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = self.width(), self.height()
        p.fillRect(self.rect(), QColor(C_BG))
        # 右边一条分隔线
        p.setPen(QPen(QColor(255, 255, 255, 20), 1))
        p.drawLine(w - 1, 0, w - 1, h)
        # 标题栏
        hh = _px(self.HEADER)
        p.setFont(_ui_font("subtitle", True))
        p.setPen(QColor("#ffffff"))
        p.drawText(QRect(_px(32), 0, w - _px(120), hh),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   "频道列表")
        # 关闭按钮（网页有 X，遥控器用返回/左键关）
        bx = w - _px(32) - _px(44)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 26))
        p.drawRoundedRect(QRectF(bx, (hh - _px(44)) / 2.0, _px(44), _px(44)),
                          _px(10), _px(10))
        p.setPen(QPen(QColor("#ffffff"), _px(2)))
        p.drawLine(int(bx + _px(15)), int(hh / 2 - _px(7)),
                   int(bx + _px(29)), int(hh / 2 + _px(7)))
        p.drawLine(int(bx + _px(29)), int(hh / 2 - _px(7)),
                   int(bx + _px(15)), int(hh / 2 + _px(7)))
        p.setPen(QPen(QColor(255, 255, 255, 20), 1))
        p.drawLine(0, hh, w, hh)
        # 卡片列表
        rows = self._visible_rows()
        y = hh + _px(self.PAD)
        fm_name = QFontMetrics(_ui_font("label", True))
        fm_desc = QFontMetrics(_ui_font("caption"))
        for i in range(self.top, min(len(self.channels), self.top + rows)):
            ch = self.channels[i]
            rect = QRectF(_px(self.PAD), y, w - _px(self.PAD) * 2, _px(self.CARD_H))
            active = (i == self.current)
            focus = (i == self.cursor)
            radius = _px(12)
            # 卡片底
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(_rgba((255, 255, 255, 13 if active else 10)))
            p.drawRoundedRect(rect, radius, radius)
            # 边框：正在播放时保持低调，焦点才是蓝色
            if focus:
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(QColor(59, 130, 246, 77), _px(3)))
                p.drawRoundedRect(rect.adjusted(-_px(2), -_px(2),
                                                _px(2), _px(2)), radius, radius)
                p.setPen(QPen(QColor(C_BLUE), 1))
                p.drawRoundedRect(rect, radius, radius)
            else:
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(_rgba((255, 255, 255, 16)), 1))
                p.drawRoundedRect(rect, radius, radius)
            if active:
                # 正在播放：左侧 3px 竖条
                bar = QRectF(rect.left() + 1, rect.top() + _px(12), _px(3),
                             rect.height() - _px(24))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(C_BLUE))
                p.drawRoundedRect(bar, _px(2), _px(2))
            inner = rect.adjusted(_px(16), 0, -_px(16), 0)
            # 序号徽标
            badge = QRectF(inner.left(), rect.center().y() - _px(17),
                           max(_px(34), _px(34)), _px(34))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(C_BLUE) if (active or focus)
                       else _rgba((255, 255, 255, 20)))
            p.drawRoundedRect(badge, _px(8), _px(8))
            p.setFont(_ui_font("caption", True, mono=True))
            p.setPen(QColor("#ffffff") if (active or focus)
                     else QColor(255, 255, 255, 191))
            p.drawText(badge, Qt.AlignmentFlag.AlignCenter, str(i + 1))
            # 缩略图占位（网页是台标图，这里用同款渐变块）
            tx = inner.left() + badge.width() + _px(16)
            thumb = QRectF(tx, rect.center().y() - _px(self.THUMB_H) / 2.0,
                           _px(self.THUMB_W), _px(self.THUMB_H))
            grad = QLinearGradient(thumb.topLeft(), thumb.bottomRight())
            grad.setColorAt(0, QColor("#1a1a2e"))
            grad.setColorAt(1, QColor("#16213e"))
            p.setBrush(grad)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(thumb, _px(8), _px(8))
            # 名称 + 描述
            ix = tx + thumb.width() + _px(16)
            iw = inner.right() - ix
            name = ch.get("name") or "频道%d" % (i + 1)
            p.setFont(_ui_font("label", True))
            p.setPen(QColor("#ffffff"))
            p.drawText(QRectF(ix, rect.center().y() - _px(20), iw, _px(22)),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                       fm_name.elidedText(name, Qt.TextElideMode.ElideRight,
                                          int(iw)))
            p.setFont(_ui_font("caption"))
            p.setPen(QColor(255, 255, 255, 127))
            desc = ch.get("group") or "直播"
            p.drawText(QRectF(ix, rect.center().y() + _px(1), iw, _px(18)),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                       fm_desc.elidedText(desc, Qt.TextElideMode.ElideRight,
                                          int(iw)))
            y += self._pitch()
        # 滚动条（只在需要时画一条细的，网页有）
        total = len(self.channels)
        if total > rows:
            track = QRectF(w - _px(8), hh + _px(self.PAD), _px(4),
                           h - hh - _px(self.PAD) * 2)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 255, 255, 18))
            p.drawRoundedRect(track, _px(2), _px(2))
            frac = rows / float(total)
            hy = track.top() + track.height() * (self.top / float(total))
            p.setBrush(QColor(255, 255, 255, 70))
            p.drawRoundedRect(QRectF(track.left(), hy, track.width(),
                                     max(_px(30), track.height() * frac)),
                              _px(2), _px(2))
        p.end()


class SettingsSidebar(Overlay):
    """右侧播放设置：五项设置全部真正作用于 mpv，不再是「网页有、原生没有」。"""

    WIDTH = 460
    HEADER = 72
    PAD = 24
    ROW_H = 86
    GAP = 12

    # (key, label, hint)
    ROWS = (
        ("switchTimeout", "换台超时", "卡住这么久自动换下一个频道"),
        ("sourceTimeout", "换源超时", "同一频道多源时，卡住这么久换下一个源"),
        ("bufferAhead", "提前缓冲", "直播流预先缓冲的秒数"),
        ("showClock", "当前时间", "右下角显示系统时间"),
        ("scaleMode", "画面模式", "自适应保持比例，强制全屏铺满"),
        ("source", "直播源设置", "更换 M3U 地址、重新拉取频道"),
        ("close", "关闭设置", "返回播放画面"),
    )

    def __init__(self, parent=None):
        super().__init__(parent)
        self.settings = {}
        self.cursor = 0

    def set_state(self, settings):
        self.settings = dict(settings or {})
        self.update()

    def move_sel(self, delta):
        self.cursor = max(0, min(len(self.ROWS) - 1, self.cursor + delta))
        self.update()

    def _value_text(self, key):
        s = self.settings
        if key == "switchTimeout":
            return "%s 秒" % s.get("switchTimeout", 10)
        if key == "sourceTimeout":
            return "%s 秒" % s.get("sourceTimeout", 5)
        if key == "bufferAhead":
            return "%s 秒" % s.get("bufferAhead", 20)
        if key == "showClock":
            return "显示" if s.get("showClock", True) else "隐藏"
        if key == "scaleMode":
            return "强制全屏" if s.get("scaleMode") == "fill" else "自适应"
        return "›"

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = self.width(), self.height()
        p.fillRect(self.rect(), QColor(C_BG))
        p.setPen(QPen(QColor(255, 255, 255, 20), 1))
        p.drawLine(0, 0, 0, h)
        hh = _px(self.HEADER)
        p.setFont(_ui_font("subtitle", True))
        p.setPen(QColor("#ffffff"))
        p.drawText(QRect(_px(32), 0, w - _px(120), hh),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   "播放设置")
        p.setPen(QPen(QColor(255, 255, 255, 20), 1))
        p.drawLine(0, hh, w, hh)
        y = hh + _px(self.PAD)
        fm_hint = QFontMetrics(_ui_font("caption"))
        for i, (key, label, hint) in enumerate(self.ROWS):
            rect = QRectF(_px(self.PAD), y, w - _px(self.PAD) * 2, _px(self.ROW_H))
            focus = (i == self.cursor)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(59, 130, 246, 26) if focus
                       else _rgba((255, 255, 255, 10)))
            p.drawRoundedRect(rect, _px(12), _px(12))
            if focus:
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(QColor(59, 130, 246, 77), _px(3)))
                p.drawRoundedRect(rect.adjusted(-_px(2), -_px(2),
                                                _px(2), _px(2)),
                                  _px(12), _px(12))
                p.setPen(QPen(QColor(C_BLUE), 1))
                p.drawRoundedRect(rect, _px(12), _px(12))
            else:
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(_rgba((255, 255, 255, 16)), 1))
                p.drawRoundedRect(rect, _px(12), _px(12))
            inner_x = rect.left() + _px(20)
            p.setFont(_ui_font("label", True))
            p.setPen(QColor("#ffffff"))
            p.drawText(QRectF(inner_x, rect.top() + _px(16), rect.width() / 2.0,
                              _px(24)),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                       label)
            val = self._value_text(key)
            p.setFont(_ui_font("label", True, mono=True))
            p.setPen(QColor(C_BLUE))
            p.drawText(QRectF(rect.center().x(), rect.top() + _px(16),
                              rect.width() / 2.0 - _px(20), _px(24)),
                       Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                       val)
            p.setFont(_ui_font("caption"))
            p.setPen(QColor(255, 255, 255, 115))
            p.drawText(QRectF(inner_x, rect.top() + _px(48),
                              rect.width() - _px(40), _px(20)),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                       fm_hint.elidedText(hint, Qt.TextElideMode.ElideRight,
                                          int(rect.width() - _px(40))))
            y += _px(self.ROW_H) + _px(self.GAP)
        # 底部提示
        tip_h = _px(46)
        p.setPen(QPen(QColor(255, 255, 255, 20), 1))
        p.drawLine(0, h - tip_h, w, h - tip_h)
        p.setFont(_ui_font("caption"))
        p.setPen(QColor(255, 255, 255, 115))
        p.drawText(QRect(0, h - tip_h, w, tip_h), Qt.AlignmentFlag.AlignCenter,
                   "← → 调值，OK 切换")
        p.end()

# 遥控器「返回」在 X11 上是 XF86Back（Qt.Key_Back）；键盘/调试用 Escape、
# xdotool 发的是 Backspace。三个都要认 —— 只认前两个的话，用 xdotool 或
# USB 键盘按 Backspace 会毫无反应，现象看起来像「返回键坏了」。
BACK_KEYS = (Qt.Key.Key_Escape, Qt.Key.Key_Back, Qt.Key.Key_Backspace)


# ---------------------------------------------------------------- 播放设置
# 与网页 player.js 的 PLAYER_SETTINGS_KEY / SETTING_ROWS 一一对应：
# switchTimeout / sourceTimeout / bufferAhead / showClock / scaleMode。
# 网页存 localStorage，原生窗口存 state 目录；两边都能改，含义一致。
DEFAULT_SETTINGS = {
    "switchTimeout": 10,
    "sourceTimeout": 5,
    "bufferAhead": 20,
    "showClock": True,
    "scaleMode": "adaptive",
}
SETTING_LIMITS = {
    "switchTimeout": (3, 60, 1),
    "sourceTimeout": (2, 30, 1),
    "bufferAhead": (5, 60, 5),
}


def settings_path():
    d = _state_dir()
    return os.path.join(d, "player_settings.json") if d else ""


def load_settings():
    path = settings_path()
    data = {}
    if path:
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            data = {}
    out = dict(DEFAULT_SETTINGS)
    if isinstance(data, dict):
        for k, v in data.items():
            if k in DEFAULT_SETTINGS and isinstance(v, type(DEFAULT_SETTINGS[k])
                                                    if not isinstance(
                                                        DEFAULT_SETTINGS[k],
                                                        bool) else bool):
                out[k] = v
    return out


def save_settings(cfg):
    path = settings_path()
    if not path:
        return
    tmp = path + ".part"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, ensure_ascii=False)
            fh.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except OSError as exc:
        log("保存播放设置失败：%r" % (exc,))


def trigger_voice():
    try:
        subprocess.Popen(["/usr/local/bin/fnos-tv-voice-trigger"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except Exception as exc:
        log("拉起语音助手失败：%r" % (exc,))


class LiveWindow(QWidget):
    def __init__(self, channel_query=""):
        super().__init__()
        self._channel_query = str(channel_query or "").strip()
        self.setWindowTitle("fnos-tv-live")
        self.setStyleSheet("background:#000;")
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint
                            | Qt.WindowType.WindowStaysOnTopHint)
        self.channels = []
        self.index = 0
        self.mode = "play"          # play | list | settings
        self._num = ""              # 频道列表里按数字跳台
        self._num_at = 0.0
        # 退出确认：遥控器 back 很容易误触（想关浮层、想换台时手滑），一次 back
        # 就直接退到桌面等于正在看的频道没了。所以和影视TV 一致：第一次 back
        # 只提示，2 秒内再按一次才真退出。浮层打开时的 back 仍然只是关浮层。
        self._exit_armed = False
        self._exit_armed_at = 0.0
        self._exit_timer = QTimer(self)
        self._exit_timer.setSingleShot(True)
        self._exit_timer.setInterval(2000)
        self._exit_timer.timeout.connect(self._disarm_exit)
        self.mpv = None
        self.list_panel = None
        self.settings_panel = None
        self.empty_panel = None
        self.loading_panel = None
        # 播放设置：原生窗口这一份与网页 localStorage 那份同名同义
        self.settings = load_settings()
        self.volume_level = 60
        self.paused = False
        # 顶栏/底栏/时钟：网页播放页那三条常驻 UI，原生窗口照抄
        self.top_bar = None
        self.bottom_bar = None
        self.clock = None
        self._chrome_timer = QTimer(self)
        self._chrome_timer.setSingleShot(True)
        self._chrome_timer.setInterval(3000)
        self._chrome_timer.timeout.connect(self.hide_chrome)
        self._clock_timer = QTimer(self)
        # 每秒检查一次分钟是否变化（refresh 内有缓存，只有跨分钟才重绘），
        # 不再每 20 秒无条件刷新时钟窗口。
        self._clock_timer.setInterval(1000)
        self._clock_timer.timeout.connect(self._tick_clock)
        # 稳态播放时短暂缓冲不能立刻压全屏黑屏加载层，否则网络抖一下、
        # HLS 换片或缓存短暂低于阈值就会整屏闪一下；连续缓冲超过这个时长
        # 才显示「正在缓冲…」。
        self._buf_since = 0.0
        # 卡住多久换源/换台：网页用看门狗 + switchTimeout/sourceTimeout，
        # 原生版以前根本没有这两个逻辑，设置项等于摆设。
        self._stall_since = 0.0
        self._source_cursor = {}
        self._load_seq = 0
        self._load_result = None
        self._load_stage = ""
        self._load_started = 0.0
        self._play_seq = 0
        self._play_started = 0.0
        self._last_pos = None
        self._last_pos_at = 0.0
        self._user_paused = False
        # 独立的视频承载子窗口：mpv 只嵌入它，永远在所有原生浮层的下面。
        # 之前 mpv 直接 --wid 主窗口，mpv 进程稍后创建的子 X 窗口会压到
        # 时钟/菜单上面；靠每 2 秒 raise 浮层又会让 cage/Xwayland 下一直闪。
        # 把 mpv 关进一个始终 lower() 的容器后，浮层只需显示时 raise 一次。
        self.video_host = QWidget(self)
        self.video_host.setAttribute(Qt.WidgetAttribute.WA_NativeWindow, True)
        self.video_host.setStyleSheet("background:#000;")
        self.video_host.setGeometry(0, 0, self.width(), self.height())
        self.video_host.hide()
        # OSD 改成主窗口的原生 X 子控件（和 Overlay(parent=self) 同一思路）：
        # cage/Xwayland 下独立顶层浮层会被全屏主窗口/mpv 盖住或时隐时现，
        # 「再按一次退出直播」和音量提示都曾因此看不见。作为子控件后 raise_()
        # 只是在同一个 X 父窗口里调整兄弟叠层，稳定盖在 mpv 之上。
        # 2.7.202：音量/提示 OSD 改用全应用统一的 VolumeCard（居中圆角卡片+橙色
        # 进度条，与音乐TV/影视TV/启动器一致）；native=True 盖在 mpv 之上。
        if VolumeCard is not None:
            self.osd = VolumeCard(self, native=True)
        else:
            self.osd = QLabel(self)
            self.osd.setAttribute(Qt.WidgetAttribute.WA_NativeWindow, True)
            self.osd.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            self.osd.setStyleSheet("background:rgba(0,0,0,200);color:#fff;"
                                   "padding:%dpx %dpx;border-radius:%dpx;"
                                   "font-size:%dpx;"
                                   % (_px(14), _px(26), _px(10), _px(24)))
            self.osd.hide()
        self._osd_timer = QTimer(self)
        self._osd_timer.setSingleShot(True)
        self._osd_timer.timeout.connect(self.osd.hide)
        # 启动器在 X root 上独占音量键，直播进程收不到 Key_VolumeUp/Down，
        # 所以由启动器写 OSD 请求文件，这里 120ms 轮询并画到视频上面。
        self._osd_ipc_path = os.path.join(_RUN_DIR or "/tmp", "osd.json")
        # 记住启动前已有的 seq，避免把上一次直播留下的旧提示当新消息闪出来；
        # 若文件还不存在则用 0（启动器写入的第一个 seq 是纳秒时间戳，必然不同）。
        self._osd_ipc_seq = 0
        try:
            with open(self._osd_ipc_path, encoding="utf-8") as _fh:
                self._osd_ipc_seq = int(json.load(_fh).get("seq") or 0)
        except (OSError, ValueError, TypeError):
            pass
        self._osd_ipc_timer = QTimer(self)
        self._osd_ipc_timer.setInterval(120)
        self._osd_ipc_timer.timeout.connect(self._poll_launcher_osd)
        self._osd_ipc_timer.start()
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.resize(QApplication.primaryScreen().size())
        self.showFullScreen()
        self.video_host.setGeometry(0, 0, self.width(), self.height())
        self.raise_()
        self.activateWindow()
        self.setFocus()
        # 物理按键按下集合：X 自动重复/遥控器连发都只对应一次物理按下。
        # KeyRelease 后延迟 90ms 才移出：X 自动重复会在按下期间连续发
        # Release+Press 对，按下的重复 Press 落在延迟窗口里被直接忽略；
        # 真松手后 90ms 没有新 Press，才允许下一次真实按键。
        self._down_keys = set()
        self._key_up_timers = {}
        # 顶层 QWidget 默认 NoFocus，按键会直接丢；应用级过滤器兜底（真机踩过）
        QApplication.instance().installEventFilter(self)
        self._focus_tick = QTimer(self)
        self._focus_tick.setInterval(2000)
        self._focus_tick.timeout.connect(self._keep_focus)
        self._focus_tick.start()
        self._clock_timer.start()
        # 右下角时钟（默认显示）单独初始化：不能再依赖 _hide_gate → show_chrome，
        # 否则启动/切台后要按键才出现。
        if self.settings.get("showClock", True):
            self._update_clock_visible()
        self._load_poll = QTimer(self)
        self._load_poll.setInterval(100)
        self._load_poll.timeout.connect(self._poll_load)
        self._play_watch = QTimer(self)
        self._play_watch.setInterval(900)
        self._play_watch.timeout.connect(self._tick_play_state)
        QTimer.singleShot(300, self.boot)

    def _keep_focus(self):
        # 顶栏/底栏的隐藏兜底：QTimer 在忙时可能被推迟，这里每 2 秒再判一次。
        shown = self.__dict__.get("_chrome_shown_at", 0.0)
        if shown and time.monotonic() - shown > 3.2:
            tb = self.__dict__.get("top_bar")
            if tb is not None and tb.isVisible():
                log("chrome timeout hide")
                self.hide_chrome()
        # 只校正 X 输入焦点，不主动 raise 主窗口，也不每 2 秒反复 activateWindow。
        # 以前 QApplication.activeWindow() 在 cage 下经常是 None，于是每 2 秒
        # 对顶层窗口 raise_()/activateWindow() 一次，会让整帧重新合成，
        # 播放中偶尔闪一下。焦点已经在主窗口时 _grab_focus 什么也不做。
        self._grab_focus()
        # 不能周期性对已显示的浮层调 raise_()：顶栏/底栏/时钟/OSD 现在是
        # 主窗口的原生 X 子窗口，cage/Xwayland 下每 2 秒重新调整兄弟叠层
        # 会让可见的菜单、时钟和音量提示不断闪烁。浮层只在 show_above() /
        # flash() 显示时 raise 一次。

    @staticmethod
    def _raise_window(widget):
        if widget is None:
            return
        try:
            widget.raise_()
            if widget.parentWidget() is None:
                subprocess.run(["xdotool", "windowraise", str(int(widget.winId()))],
                               capture_output=True, timeout=2)
        except Exception:
            pass

    def _raise_visible_overlays(self):
        for w in (self.loading_panel, self.empty_panel, self.list_panel,
                  self.settings_panel, self.osd,
                  self.__dict__.get("top_bar"), self.__dict__.get("bottom_bar"),
                  self.__dict__.get("clock")):
            if w is not None and w.isVisible():
                self._raise_window(w)

    def _defer_key_release(self, key):
        """KeyRelease 后 90ms 再把键移出按下集合，滤掉 X/遥控器的连发 Press。"""
        t = self._key_up_timers.get(key)
        if t is None:
            t = QTimer(self)
            t.setSingleShot(True)
            t.setInterval(90)
            t.timeout.connect(lambda k=key: self._down_keys.discard(k))
            self._key_up_timers[key] = t
        t.start()

    def eventFilter(self, obj, ev):
        if ev.type() in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            key = ev.key()
            if ev.type() == QEvent.Type.KeyRelease:
                self._defer_key_release(key)
                return True
            # 长按返回/OK 时 X 自动重复会补发多次 KeyPress（isAutoRepeat），
            # 且自动重复的 Release 有时不带 autoRepeat 标记；不只信标记，
            # 统一靠「按下集合 + Release 延迟移出」去重，一次物理按下只算一次。
            if key in self._down_keys:
                return True
            self._down_keys.add(key)
            t = self._key_up_timers.get(key)
            if t is not None:
                t.stop()
            self.on_key(key)
            return True
        return False

    # ---------------- 启动 ----------------
    def boot(self):
        """异步拉频道：先转圈，成功再开播；失败说清是网络还是没配源。

        以前这里在 UI 线程里同步 `urlopen`（12s + 8s），网络差时先卡死整屏，
        超时后又把「一个频道都没拿到」当成「没配直播源」。现在网络请求全部
        放到守护线程，界面立即显示加载浮层；只有配置确实为空时才说没配源。
        """
        self._load_seq += 1
        seq = self._load_seq
        self._load_result = None
        self._load_stage = "正在连接本地直播服务…"
        self._load_started = time.monotonic()
        self._boot_at = self._load_started
        self.show_loading("正在加载直播源…",
                          "正在连接，网络慢时会多等一会儿…")
        threading.Thread(target=self._load_worker, args=(seq,),
                         daemon=True).start()
        self._load_poll.start()

    def _load_worker(self, seq):
        """后台线程：本地后端 + 直连 m3u 两条路，最多试两轮。"""
        url = load_source()
        configured = configured_source()
        channels = []
        err = ""
        # 空配置直接出空状态页：此时本地后端没有直播源可读，/api/channels
        # 会回退到不存在的 NAS 地址并拖两轮 502，界面会白转十几秒。
        if not configured and not (url or "").strip():
            if seq == self._load_seq:
                self._load_result = (seq, channels, configured, url, "")
            return
        try:
            for attempt in range(2):
                if seq != self._load_seq:
                    return
                self._load_stage = ("正在连接本地直播服务…" if attempt == 0
                                    else "网络较慢，正在第 2 次尝试…")
                ensure_backend()
                if seq != self._load_seq:
                    return
                self._load_stage = "正在读取频道列表…"
                channels = fetch_channels_via_api(timeout=6)
                if not channels and url:
                    self._load_stage = "本地服务没取到，正在直连直播源…"
                    channels = fetch_channels(url, timeout=6)
                if channels:
                    break
                err = _LAST_FETCH_ERROR
                if attempt == 0:
                    time.sleep(1)
        except Exception as exc:       # 线程不能把异常吞成永久转圈
            err = "加载异常：%r" % (exc,)
            log("加载直播源异常：%r" % (exc,))
        if seq == self._load_seq:
            self._load_result = (seq, channels, configured, url, err)

    def _poll_load(self):
        if self.mode == "loading" and self.loading_panel is not None:
            waited = max(0, int(time.monotonic() - self._load_started))
            detail = self._load_stage or "正在连接…"
            if waited >= 3:
                detail += " · 已等 %d 秒" % waited
            self.loading_panel.show_state("正在加载直播源…", detail)
        result = self._load_result
        if not result or result[0] != self._load_seq:
            return
        self._load_result = None
        self._load_poll.stop()
        _, channels, configured, url, err = result
        if channels:
            self.channels = channels
            self._index_sources()
            boot_at = self.__dict__.get("_boot_at", 0.0)
            if boot_at:
                log("频道数：%d（源 %s，加载 %.2fs）"
                    % (len(channels), url, time.monotonic() - boot_at))
            else:
                log("频道数：%d（源 %s）" % (len(channels), url))
            self._hide_gate()
            self.mpv = None
            saved = load_last_channel()
            start_idx = resume_index(channels, saved)
            if self._channel_query:
                idx, matched = resolve_channel(channels, self._channel_query)
                if idx >= 0:
                    start_idx = idx
                    log("语音指定频道 %r -> #%d %s"
                        % (self._channel_query, idx, matched))
                else:
                    log("语音指定频道没找到：%r，回退上次频道" % self._channel_query)
                    QTimer.singleShot(1800, lambda: self.flash(
                        "没找到频道：%s" % self._channel_query))
            log("从 #%d 开始播（上次频道 %s）"
                % (start_idx, (saved or {}).get("name") or "无"))
            # 频道表一就绪立刻开播：原先额外等 150ms 只是为了先画一帧加载层，
            # 但 boot() 早已把加载层显示出来了，这段等待纯属拖慢起播。
            self.play(start_idx)
            return
        if not configured:
            log("没有配置直播源")
            # 不要先 _hide_gate() 再 show_empty()：同一帧内把原生子窗口
            # hide/show 一遍会保留旧帧，空源提示文案不会重绘（VM 无 GPU 环境
            # 已复现）。直接让 _show_gate() 原地更新 LoadingPanel 的静态态。
            self.show_empty()
            return
        log("直播源加载失败：%s" % (err or "无可用频道"))
        self._show_gate(
            "直播源暂时连不上",
            "%s\n\n检查网络后按 OK 重试；按返回退出直播。" % (err or "没有取到频道列表"),
            spinning=False)
        self.mode = "loadfail"

    def geometry_for(self, w_ratio, side):
        scr = self.screen().geometry()
        w = int(scr.width() * w_ratio)
        if side == "left":
            rect = QRect(scr.left(), scr.top(), w, scr.height())
        else:
            rect = QRect(scr.right() - w, scr.top(), w, scr.height())
        return rect

    def _show_gate(self, title, detail="", spinning=True):
        """显示全屏加载/错误浮层。调用方负责设置 self.mode。"""
        self.hide_chrome()
        # 时钟是独立原生子窗口，全屏提示期间必须收起，避免压在提示页上。
        clk = self.__dict__.get("clock")
        if clk is not None and clk.isVisible():
            clk.hide()
        if self.loading_panel is None:
            # 软件合成下不要用原生子窗口：XWayland/cage 对高分辨率原生子
            # 窗口只提交前 256 行，其余仍是黑场（VM bochs 实测）。用独立的
            # 全屏顶层提示窗，opaque 自绘 + 延迟 repaint，整屏稳定上屏；
            # 有硬件 GPU 时仍保留原生子窗口压在 mpv 之上的旧路径。
            parent = None if SOFTWARE_RENDER else self
            self.loading_panel = LoadingPanel(parent)
        if self.loading_panel._as_child:
            rect = QRect(0, 0, self.width(), self.height())
        else:
            rect = QRect(self.x(), self.y(), self.width(), self.height())
        self.loading_panel.setFixedSize(rect.size())
        self.loading_panel.setGeometry(rect)
        self.loading_panel.show_state(title, detail, spinning)
        # show_state 在面板已可见时只是重绘文案，不会重新抬窗；主窗口有
        # StaysOnTop，_keep_focus 又会周期性 raise 主窗口，必须每次显式把
        # 加载/错误面板压在它上面，否则失败后只会看到主窗口一片黑。
        self._raise_window(self.loading_panel)

    def show_loading(self, title, detail=""):
        if self.empty_panel is not None:
            self.empty_panel.hide()
        self._show_gate(title, detail, spinning=True)
        self.mode = "loading"

    def _hide_gate(self):
        if self.loading_panel is not None:
            self.loading_panel.hide()
        clk = self.__dict__.get("clock")
        if clk is not None and self.settings.get("showClock", True):
            clk.refresh()
            clk.show_above()
        if self.mode in ("loading", "buffering", "loadfail", "playfail"):
            self.mode = "play"
            # 不能在这里自动 show_chrome：直播偶尔缓冲一下就会走
            # _tick_play_state → _hide_gate，每次恢复都把底栏音量条和右下角
            # 时间闪出来 3 秒。只有用户按键时才唤出控制条。

    def _grab_focus(self):
        """把键盘焦点抢回自己的顶层窗口。

        mpv 用 --wid 嵌进来后会在我们窗口里建一个子窗口，焦点可能落到子窗口，
        Qt 就再也收不到按键（真机现象：画面正常、按什么都没反应）。
        先直接读 X 焦点：已经在主窗口就不调用 xdotool（以前每 2 秒起一个
        xdotool 进程并写一行日志，既刷屏又可能触发无谓的焦点事件）。
        """
        try:
            wid = int(self.winId())
            if _x11_input_focus() == wid:
                return
            log("focus -> %d" % wid)
            subprocess.run(["xdotool", "windowfocus", str(wid)],
                           capture_output=True, timeout=2)
        except Exception:
            pass

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        host = self.__dict__.get("video_host")
        if host is not None:
            host.setGeometry(0, 0, self.width(), self.height())

    def ensure_mpv(self):
        if self.mpv is None:
            host = self.video_host
            host.setGeometry(0, 0, self.width(), self.height())
            host.show()
            host.lower()
            self.mpv = Mpv(int(host.winId()), self.settings)
            self.mpv.start()
        return self.mpv

    def play(self, idx):
        if not self.channels:
            self.show_empty()
            return
        self.index = max(0, min(idx, len(self.channels) - 1))
        ch = self.channels[self.index]
        url = (ch.get("url") or "").strip()
        if "://" not in url:
            log("频道地址无效：#%d %s %r" % (self.index, ch.get("name"), url))
            self.show_empty("这个频道的地址是空的，请在面板里重新填写直播源。")
            return
        # 本地播放接口依赖 8765 后端；启动器回收/后端异常退出后，切台或按 OK
        # 重试不能直接拿死端口去撞 connection refused，先按需把 fntv-side@live
        # 拉起来（正常已监听时只是一次毫秒级端口探测）。
        if url.startswith("http://127.0.0.1:%d/" % C_PORTS.LIVE) and not ensure_backend():
            log("播放失败：本地直播服务没有启动")
            self._play_watch.stop()
            try:
                if self.mpv is not None:
                    self.mpv.stop()
            except Exception:
                pass
            self.mpv = None
            self._show_gate("频道暂时打不开",
                            "本地直播服务没有启动，请返回桌面后重试。\n"
                            "上下键换台 · OK 重试这个频道 · 左键打开频道列表。",
                            spinning=False)
            self.mode = "playfail"
            return
        boot_at = self.__dict__.get("_boot_at", 0.0)
        if boot_at:
            log("播放 #%d %s（进入直播后 %.2fs）"
                % (self.index, ch["name"], time.monotonic() - boot_at))
        else:
            log("播放 #%d %s" % (self.index, ch["name"]))
        save_last_channel(ch)          # 换台即记：退出后再进接着这个台
        try:
            self._mpv_log_pos = os.path.getsize(Mpv._logpath())
        except OSError:
            self._mpv_log_pos = 0
        self._play_seq += 1
        self._play_started = time.monotonic()
        self._first_frame_logged = False
        try:
            self._play_watch.setInterval(150)
        except Exception:
            pass
        self._last_poll_ok = self._play_started
        self._last_pos = None
        self._last_pos_at = 0.0
        self._user_paused = False
        self.paused = False
        self._stall_since = 0.0
        self._buf_since = 0.0
        self._show_gate("正在打开频道…",
                        "%d  %s\n正在连接直播流，网络慢时会多等一会儿…"
                        % (self.index + 1, ch["name"]))
        self.mode = "buffering"
        self._play_watch.start()
        self.ensure_mpv().play(url)
        # mpv 嵌在较低的 video_host 里，不会盖住加载浮层/时钟；加载浮层
        # 自己已在 show_above() 抬过一次，这里只在首次嵌入窗口时补一次。
        self._raise_window(self.loading_panel)
        QTimer.singleShot(600, self._grab_focus)
        QTimer.singleShot(2500, lambda: self._check_play_failed(self.index))
        # AMD 解不了的编码（HEVC）会静默落 soft；日志明确出现后再切 Intel。
        QTimer.singleShot(4000, lambda: self._check_software(self.index, url))
        self.flash("%d  %s" % (self.index + 1, ch["name"]))
        self.setFocus()

    def _check_software(self, idx, url):
        """当前频道落到软解时尝试切 Intel 核显硬解（兼容旧探测流程）。

        现在产品规则是不跨卡，restart_with_intel() 保留兼容但直接返回 False；
        解不了就明确留在软解，不再把帧拷回内存。
        """
        if idx != self.index or self.mpv is None or url != self.mpv.url:
            return
        try:
            with open(Mpv._logpath(), "rb") as f:
                f.seek(getattr(self, "_mpv_log_pos", 0))
                tail = f.read()[-4000:].decode("utf-8", "ignore")
        except OSError:
            return
        if "Using software decoding" not in tail:
            return
        log("检测到软解，尝试切 Intel 核显硬解")
        if not self.mpv.restart_with_intel():
            return
        self.mpv.play(url)
        try:
            self._mpv_log_pos = os.path.getsize(Mpv._logpath())
        except OSError:
            self._mpv_log_pos = 0
        self.flash("已切换 Intel 核显解码")

    def _check_play_failed(self, idx):
        """mpv 加载失败时把黑屏收掉，回到可见的频道列表/提示页。"""
        if idx != self.index or self.mpv is None:
            return
        try:
            with open(Mpv._logpath(), "rb") as f:
                f.seek(self._mpv_log_pos)
                tail = f.read()[-4000:].decode("utf-8", "ignore")
        except OSError:
            return
        if ("loading failed" not in tail and "Failed to open" not in tail
                and "Opening failed or was aborted" not in tail):
            return
        # 本地 /api/hls 代理已经区分了上游状态：429=IPTV 源反探测限流
        # （例如短时间连续请求 6 个不同频道后暂停解析约 5 秒），
        # 503=上游频道源自身报错（CDN 403 / 频道下线）。以前一律说
        # 「连接失败」，用户会以为 7 号以后的频道全挂了。
        if "HTTP error 429" in tail:
            detail = ("换台太快，直播源临时限流了\n"
                      "上游暂停解析约 5 秒，停几秒再按 OK 重试这个频道。")
        elif "HTTP error 503" in tail:
            detail = ("这个频道的上游源暂时不可用\n"
                      "直播源服务返回错误（CDN 403 或频道地址失效），"
                      "可以上下键换台或稍后再试。")
        else:
            detail = ("直播流连接失败（loading failed）\n"
                      "网络断开、直播源服务限流或频道地址已失效。")
        self._fail_channel(detail)

    @staticmethod
    def _fmt_speed(bps):
        try:
            v = float(bps)
        except (TypeError, ValueError):
            return "网速 --"
        if v <= 0:
            return "网速 0 KB/s"
        for unit, scale in (("MB/s", 1024 * 1024), ("KB/s", 1024)):
            if v >= scale:
                return "网速 %.1f %s" % (v / scale, unit)
        return "网速 %d B/s" % int(v)

    def _tick_play_state(self):
        """轮询 mpv 缓冲状态：卡了就转圈，并显示实时网速/缓冲进度。"""
        if self.mpv is None:
            return
        now = time.monotonic()
        elapsed = now - self._play_started
        proc = getattr(self.mpv, "proc", None)
        if proc is not None and proc.poll() is not None:
            self._fail_channel("直播流已结束或断开\n频道可能临时下线，或网络连接被中断。")
            return
        st = self.mpv.get_properties((
            "idle-active", "video-format", "vo-configured", "pause",
            "paused-for-cache", "core-idle", "cache-buffering-state",
            "cache-speed", "demuxer-cache-time", "time-pos"))
        if not st:
            # 单次 IPC 空回包可能只是 HLS 换片瞬间属性暂时不可用；只有从最后一次
            # 成功读到状态起连续十几秒都读不到（而不是从起播时间算总时长），才认为
            # 播放器真的没响应。否则会把正常播放中的 mpv 误杀成「播放器没有响应」。
            last_ok = self.__dict__.get("_last_poll_ok", self._play_started)
            if now - last_ok > 12:
                self._fail_channel("播放器没有响应\n视频进程可能启动失败。")
            return
        self._last_poll_ok = now
        if bool(st.get("pause")):
            if self.mode == "buffering":
                self._hide_gate()
            self._user_paused = True
            return
        self._user_paused = False

        pos = st.get("time-pos")
        stalled = False
        if isinstance(pos, (int, float)):
            if self._last_pos is None or abs(pos - self._last_pos) > 0.05:
                self._last_pos = pos
                self._last_pos_at = now
            elif now - self._last_pos_at > 2.0:
                stalled = True

        loaded = not bool(st.get("idle-active", True))
        has_video = bool(st.get("video-format")) and bool(st.get("vo-configured"))
        paused_cache = bool(st.get("paused-for-cache"))
        if bool(st.get("core-idle")) and loaded and elapsed > 3:
            stalled = True
        # 「换源超时 / 换台超时」在这里才真正生效：以前这两个设置项在原生窗口
        # 里根本没有代码读，用户改了永远没反应（就是「设置不起效」的根因）。
        # 只有已经出过画面（loaded & has_video）才算「卡住」，纯打开阶段
        # 交给加载浮层，避免网络慢时一秒换一个台到处乱跳。
        since = self.__dict__.get("_stall_since", 0.0)
        if stalled and loaded and has_video and elapsed > 3:
            if not since:
                self._reset_stall(now)
            elif self._auto_switch(now - since):
                return
        else:
            self._reset_stall(now)
        if paused_cache or stalled or not loaded or not has_video:
            # 稳态播放（mode=play）里只出现一个轮询周期（900ms）的
            # paused-for-cache / core-idle / 属性暂缺，不算真的卡住：
            # 以前立刻 _show_gate 全屏黑底遮住视频，下一拍恢复又 hide，
            # 用户看到的就是播放中偶尔整屏闪一下。连续超过 1.5 秒才显示
            # 缓冲浮层；中途恢复直接清零，全程不闪。
            if self.mode == "play":
                if not self.__dict__.get("_buf_since", 0.0):
                    self._buf_since = now
                    return
                if now - self._buf_since < 1.5:
                    return
            if self.mode not in ("play", "buffering"):
                return
            title = "正在缓冲…" if (loaded and has_video) else "正在打开频道…"
            if elapsed > 10 and not (loaded and has_video):
                title = "直播流响应很慢…"
            bits = ["%s %s" % (self.index + 1,
                               (self.channels[self.index]["name"]
                                if self.channels else "频道"))]
            speed = self._fmt_speed(st.get("cache-speed"))
            bs = st.get("cache-buffering-state")
            if isinstance(bs, (int, float)):
                speed += " · 缓冲 %d%%" % int(max(0, min(100, bs)))
            cache_t = st.get("demuxer-cache-time")
            if isinstance(cache_t, (int, float)) and cache_t > 0:
                speed += " · 已缓存 %.1f 秒" % cache_t
            if elapsed >= 3:
                speed += " · 已等 %d 秒" % int(elapsed)
            self._show_gate(title, "%s\n%s" % (bits[0], speed))
            self.mode = "buffering"
            return
        if not self.__dict__.get("_first_frame_logged", False):
            self._first_frame_logged = True
            boot_at = self.__dict__.get("_boot_at", 0.0)
            parts = ["mpv %.2fs" % (now - self._play_started)]
            if boot_at:
                parts.insert(0, "进入直播后 %.2fs" % (now - boot_at))
            log("首帧就绪：%s" % "，".join(parts))
        # 这一次轮询已经恢复正常：清零连续缓冲计时，界面保持播放不做任何切换。
        self._buf_since = 0.0
        if self.mode == "buffering":
            self._hide_gate()
        try:
            self._play_watch.setInterval(900)
        except Exception:
            pass

    def _reset_stall(self, value=0.0):
        """记录/清零「卡住起始时刻」。桩对象上没有这个属性时静默跳过。"""
        try:
            self._stall_since = value
        except Exception:
            pass

    def _index_sources(self):
        """同名频道视为同一路的多条源（m3u 里常见），用于「换源超时」。"""
        self._sources = {}
        for i, ch in enumerate(self.channels):
            self._sources.setdefault((ch.get("name") or "").strip(), []).append(i)

    def _next_source(self, idx):
        name = (self.channels[idx].get("name") or "").strip() if self.channels else ""
        group = getattr(self, "_sources", {}).get(name) or []
        if len(group) <= 1 or idx not in group:
            return None
        return group[(group.index(idx) + 1) % len(group)]

    def _auto_switch(self, waited):
        cfg = self.__dict__.get("settings", DEFAULT_SETTINGS)
        src_to = float(cfg.get("sourceTimeout", 5))
        ch_to = float(cfg.get("switchTimeout", 10))
        if waited >= src_to:
            nxt = self._next_source(self.index)
            if nxt is not None:
                log("卡住 %.1fs，同频道切下一个源 -> #%d" % (waited, nxt))
                self._reset_stall()
                self.play(nxt)
                self.flash("这个源卡住，已切到同频道下一条源", 1800)
                return True
        if waited >= ch_to:
            log("卡住 %.1fs，按「换台超时」自动换台" % waited)
            self._reset_stall()
            self.zap(1)
            self.flash("播放卡住，已自动切到下一个频道", 1800)
            return True
        return False

    def _fail_channel(self, detail):
        log("播放失败：%s" % detail.replace("\n", " / "))
        self._play_watch.stop()
        try:
            if self.mpv is not None:
                self.mpv.stop()
        except Exception:
            pass
        self.mpv = None
        self._show_gate("频道暂时打不开",
                        "%s\n\n上下键换台 · OK 重试这个频道 · 左键打开频道列表。" % detail,
                        spinning=False)
        self.mode = "playfail"

    def zap(self, delta):
        if not self.channels:
            return
        self.play((self.index + delta) % len(self.channels))

    def flash(self, text, ms=1600, center=False, pct=None, muted=False):
        if VolumeCard is not None and isinstance(self.osd, VolumeCard):
            # 统一卡片：音量提示居中；换台/暂停等普通提示仍放顶部 8%。
            # 连续按键时 VolumeCard 内部重启同一个定时器，不会提前隐藏。
            self.osd.flash(text, pct=pct, muted=muted, ms=ms, center=bool(center),
                           top_ratio=0.08)
            return
        self.osd.setText(text)
        self.osd.adjustSize()
        x = (self.width() - self.osd.width()) // 2
        if center:
            # 音量提示沿用启动器旧 OSD 的位置：屏幕正中间。
            y = (self.height() - self.osd.height()) // 2
        else:
            y = int(self.height() * 0.08)
        self.osd.move(x, y)
        self.osd.show()
        self.osd.raise_()
        self._osd_timer.start(max(1, int(ms)))

    def _poll_launcher_osd(self):
        """接收启动器转来的音量/静音 OSD 提示（音量键被启动器全局抓走）。"""
        try:
            with open(self._osd_ipc_path, encoding="utf-8") as fh:
                data = json.load(fh)
            seq = int(data.get("seq") or 0)
        except (OSError, ValueError, TypeError):
            return
        if seq == self._osd_ipc_seq:
            return
        self._osd_ipc_seq = seq
        text = str(data.get("text") or "").strip()
        if not text:
            return
        try:
            ms = int(data.get("ms") or 2000)
        except (ValueError, TypeError):
            ms = 2000
        print("[live] osd %s" % text, flush=True)
        pct = data.get("pct")
        if pct is not None:
            try:
                pct = int(pct)
            except (ValueError, TypeError):
                pct = None
        self.flash(text, ms, center=True, pct=pct, muted=bool(data.get("muted")))

    # ---------------- 浮层 ----------------
    def show_empty(self, detail=None):
        """没有可播频道时的兜底页：复用 LoadingPanel 的静态提示态。

        旧实现另建一个裸 Overlay，没有自绘背景/文字重绘能力，会把隐藏的
        LoadingPanel 旧帧或纯黑留在屏幕上；统一走 _show_gate(spinning=False)
        保证文字和背景一定覆盖整个窗口，返回键一次就能回桌面。
        """
        self._play_watch.stop()
        if self.empty_panel is not None:
            self.empty_panel.hide()
        self._show_gate(
            "还没有配置直播源",
            detail or "请在面板「直播源」里填入 m3u 地址，保存后重新进入直播。\n按返回键回到桌面。",
            spinning=False)
        self.mode = "empty"
        self.setFocus()

    # ---------------- 顶栏 / 底栏 / 时钟 ----------------
    def ensure_chrome(self):
        """网页播放页那三条常驻 UI：顶栏、底栏、右下角时钟。"""
        scr = self.geometry()
        if self.top_bar is None:
            self.top_bar = TopBar(self)
            self.top_bar.hide()
        if self.bottom_bar is None:
            self.bottom_bar = BottomBar(self)
            self.bottom_bar.hide()
        if self.clock is None:
            self.clock = ClockBadge(self)
        top_h = _px(TopBar.H)
        bot_h = _px(BottomBar.H)
        self.top_bar.setFixedSize(scr.width(), top_h)
        self.top_bar.setGeometry(QRect(scr.left(), scr.top(), scr.width(), top_h))
        self.bottom_bar.setFixedSize(scr.width(), bot_h)
        self.bottom_bar.setGeometry(QRect(scr.left(), scr.bottom() - bot_h + 1,
                                          scr.width(), bot_h))
        cw, chh = self.clock.width(), self.clock.height()
        self.clock.setGeometry(QRect(scr.right() - _px(24) - cw,
                                     scr.bottom() - _px(112) - chh,
                                     cw, chh))

    def _update_clock_visible(self):
        if "settings" not in self.__dict__:
            return
        if self.clock is None:
            self.ensure_chrome()
        if self.settings.get("showClock", True):
            self.clock.refresh()
            self.clock.show_above()
        else:
            self.clock.hide()

    def show_chrome(self, ms=3000):
        """唤出顶栏/底栏（网页是 3 秒后自动隐藏）。"""
        if self.mode in ("list", "settings", "loading", "empty",
                         "loadfail", "playfail"):
            return
        if self.__dict__.get("_chrome_timer", None) is None:
            return      # 单元测试的桩对象：没有窗口，不必画 chrome
        self.ensure_chrome()
        name = self.channels[self.index]["name"] if self.channels else ""
        self.top_bar.set_channel(name)
        self.bottom_bar.set_state(paused=self.paused, volume=self.volume_level)
        self.top_bar.show_above()
        self.bottom_bar.show_above()
        self._update_clock_visible()
        self._chrome_shown_at = time.monotonic()
        log("show_chrome ms=%s" % ms)
        if ms:
            self._chrome_timer.start(ms)

    def hide_chrome(self):
        hidden = False
        for w in (self.__dict__.get("top_bar"), self.__dict__.get("bottom_bar")):
            if w is not None and w.isVisible():
                w.hide()
                hidden = True
        if hidden:
            log("hide_chrome")

    def _tick_clock(self):
        if self.clock is not None and self.settings.get("showClock", True):
            self.clock.refresh()

    # ---------------- 侧栏 ----------------
    def open_list(self):
        log("open_list: channels=%d" % len(self.channels))
        if self.mode == "buffering":
            self._hide_gate()
        self.hide_chrome()
        if self.list_panel is None:
            self.list_panel = ChannelSidebar(self)
        self.list_panel.set_state(self.channels, self.index)
        scr = self.geometry()
        rect = QRect(scr.left(), scr.top(), _px(ChannelSidebar.WIDTH),
                     scr.height())
        self.list_panel.setFixedSize(rect.size())
        self.list_panel.setGeometry(rect)
        self.list_panel.show_above()
        self.mode = "list"
        log("open_list: panel geometry=%s visible=%s"
            % (self.list_panel.geometry(), self.list_panel.isVisible()))

    def refresh_settings(self):
        if self.settings_panel is not None:
            self.settings_panel.set_state(self.settings)

    def open_settings(self):
        if self.mode == "buffering":
            self._hide_gate()
        self.hide_chrome()
        if self.settings_panel is None:
            self.settings_panel = SettingsSidebar(self)
        scr = self.geometry()
        rect = QRect(scr.right() - _px(SettingsSidebar.WIDTH) + 1, scr.top(),
                     _px(SettingsSidebar.WIDTH), scr.height())
        # 顶层窗口 show() 时会被 sizeHint 拉回小尺寸，必须显式定死
        self.settings_panel.setFixedSize(rect.size())
        self.settings_panel.setGeometry(rect)
        self.refresh_settings()
        self.settings_panel.show_above()
        self.mode = "settings"
        log("open_settings: rect=%s actual=%s"
            % (rect, self.settings_panel.geometry()))

    def apply_settings(self):
        """设置改动立刻作用于正在播的 mpv，并落盘（网页存 localStorage）。"""
        save_settings(self.settings)
        if self.mpv is not None:
            self.mpv.apply_settings(self.settings)
        self._update_clock_visible()

    def adjust_setting(self, direction=1):
        """侧栏里 ←→ 调值 / OK 切换，语义与网页 adjustSetting 一致。"""
        panel = self.settings_panel
        if panel is None:
            return
        key = SettingsSidebar.ROWS[panel.cursor][0]
        if key == "close":
            self.close_panels()
            return
        if key == "source":
            self.flash("直播源请在桌面面板「直播源」里修改")
            return
        if key == "showClock":
            self.settings["showClock"] = not self.settings.get("showClock", True)
        elif key == "scaleMode":
            cur = self.settings.get("scaleMode", "adaptive")
            self.settings["scaleMode"] = "adaptive" if cur == "fill" else "fill"
        elif key in SETTING_LIMITS:
            lo, hi, step = SETTING_LIMITS[key]
            v = int(self.settings.get(key, DEFAULT_SETTINGS[key])) + direction * step
            self.settings[key] = max(lo, min(hi, v))
        self.apply_settings()
        panel.set_state(self.settings)

    def close_panels(self):
        for p in (self.list_panel, self.settings_panel):
            if p is not None:
                p.hide()
        self.mode = "play"
        # 关浮层的那次 back 不算「退出确认」的一次：否则「back → 左键开列表 →
        # back 关列表 → back」连按就能一步退出去，等于绕过了确认。
        self._disarm_exit()
        self.setFocus()
        getattr(self, "show_chrome", lambda *a, **k: None)()

    def pick(self, idx):
        self.close_panels()
        self.play(idx)

    # ---------------- 音量 ----------------
    def volume(self, delta):
        """遥控器音量键：调系统混音，结果用 flash 显示（它已压在视频上面）。

        正常情况下**收不到**这个调用 —— 启动器在 X root 上会话级抓走了音量键。
        这里是兜底：启动器没抓到（别的程序占了那几个键）时，直播自己也能让音量动。
        """
        level = None if tv_volume is None else tv_volume.step(delta)
        if level is None:
            self.flash("音量不可用（音频服务无响应）", center=True)
            return
        log("volume -> %d%%" % level)
        self.volume_level = int(level)
        if self.__dict__.get("bottom_bar") is not None:
            self.bottom_bar.set_state(volume=self.volume_level)
            if self.mode == "play":
                self.bottom_bar.show_above()
                self._chrome_timer.start(2000)
        muted = bool(tv_volume.muted()) if tv_volume is not None else False
        self.flash("音量: %d%%" % level, 1000, center=True, pct=int(level), muted=muted)

    # ---------------- 按键 ----------------
    def keyPressEvent(self, ev: QKeyEvent):
        if ev.key() in self._down_keys:
            return
        self._down_keys.add(ev.key())
        self.on_key(ev.key())

    def keyReleaseEvent(self, ev: QKeyEvent):
        self._defer_key_release(ev.key())

    def on_key(self, key):
        log("key=%s mode=%s" % (int(key), self.mode))
        # 键盘 F8 / 2.4G 拾音器映射的语音键：交给桌面启动器统一录音和分发，
        # 直播自己不做 ASR、不抢音频设备。
        if key == Qt.Key.Key_F8:
            self.trigger_voice()
            return
        # 音量键必须在这里自己处理，**不能**「让给启动器统一处理」。
        #
        # 以前这条分支写的是 `return`，注释说「音量由启动器统一处理（系统混音）」，
        # 但直播是独立进程：它在前台时启动器的 eventFilter 根本收不到按键
        # （这一条启动器自己在 `x_idle_ms()` 的注释里也写了）。于是两个进程谁
        # 都没处理，遥控器音量键就是哑的 —— 1.9.67 真机复现：连按 3 次音量+，
        # 系统 sink 与 mpv 的 volume 都纹丝不动（40% / 100）。
        #
        # 放在 mode 判定之前：频道列表/设置浮层开着时按音量也该生效，且不能
        # 顺手把列表选项挪走（浮层里上下键是选项，音量键不是）。
        if key == Qt.Key.Key_VolumeUp:
            self.volume(VOLUME_STEP)
            return
        if key == Qt.Key.Key_VolumeDown:
            self.volume(-VOLUME_STEP)
            return
        if self.mode == "loading":
            if key in BACK_KEYS:
                self.quit()
            return
        if self.mode == "loadfail":
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self.boot()
            elif key in BACK_KEYS:
                self.quit()
            return
        if self.mode == "playfail":
            # 某一路源坏了不该把遥控器锁死：这里和正常播放一样能上下换台。
            # 用户的原话是「频道暂时打不开。这个时候可以通过上下键切台」——
            # 以前这个分支只认 OK/左/返回，按上下毫无反应，看着像整个直播卡死。
            if key == Qt.Key.Key_Up:
                self._hide_gate()
                self.zap(-1)
            elif key == Qt.Key.Key_Down:
                self._hide_gate()
                self.zap(1)
            elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._hide_gate()
                self.play(self.index)
            elif key in (Qt.Key.Key_Left,):
                self._hide_gate()
                self.open_list()
            elif key == Qt.Key.Key_Right:
                self._hide_gate()
                self.open_settings()
            elif key in BACK_KEYS:
                self.quit()
            return
        if self.mode == "empty":
            if key in BACK_KEYS:
                self.quit()
            return
        if self.mode == "list":
            if Qt.Key.Key_0 <= key <= Qt.Key.Key_9:
                digit = str(int(key) - int(Qt.Key.Key_0))
                now = time.monotonic()
                if now - self._num_at > 1.2:
                    self._num = ""
                self._num += digit
                self._num_at = now
                self.list_panel.jump_to(int(self._num) - 1)
            elif key in (Qt.Key.Key_Up,):
                self.list_panel.move_sel(-1)
            elif key in (Qt.Key.Key_Down,):
                self.list_panel.move_sel(1)
            elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self.pick(self.list_panel.cursor)
            elif key in BACK_KEYS + (Qt.Key.Key_Left,):
                self.close_panels()
            return
        if self.mode == "settings":
            if key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
                self.settings_panel.move_sel(1 if key == Qt.Key.Key_Down else -1)
            elif key == Qt.Key.Key_Left:
                self.adjust_setting(-1)
            elif key == Qt.Key.Key_Right:
                self.adjust_setting(1)
            elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self.adjust_setting(1)
            elif key in BACK_KEYS:
                self.close_panels()
            return
        # 返回键只负责「再按一次退出」提示，不唤出顶/底栏：否则按一次返回
        # 会让底栏音量条和右下角时间闪出来 3 秒（用户反馈的闪进度条/时间）。
        if key in BACK_KEYS:
            self.ask_exit()
            return
        # 播放页：其它导航键把顶栏/底栏唤出来（网页也是按键显示、3 秒后隐藏）
        getattr(self, "show_chrome", lambda *a, **k: None)()
        if key in (Qt.Key.Key_Up,):
            self.zap(-1)
        elif key in (Qt.Key.Key_Down,):
            self.zap(1)
        elif key == Qt.Key.Key_Left:
            self.open_list()
        elif key == Qt.Key.Key_Right:
            self.open_settings()
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.toggle_pause()
        elif key in (Qt.Key.Key_Menu, Qt.Key.Key_MenuKB, Qt.Key.Key_Tools):
            self.open_settings()

    def toggle_pause(self):
        if self.mpv is None:
            return
        self.mpv.command(["cycle", "pause"])
        self.paused = not self.__dict__.get("paused", False)
        if self.__dict__.get("bottom_bar") is not None:
            self.bottom_bar.set_state(paused=self.paused)
        self.flash("已暂停" if self.paused else "继续播放", 1000)
    def ask_exit(self):
        """第一次 back 只提示，2 秒内的第二次才真的退出。

        和影视TV 播放页的 `_handle_hidden_key` 同一套语义：定时器只负责把
        armed 清掉（超时不退出），真正退出必须再收到一次 back。
        250ms 内的重复 back 视为同一物理按键的抖动（remote 偶发双发），
        不当作第二次确认。
        """
        now = time.monotonic()
        if self._exit_armed:
            if now - self._exit_armed_at < 0.25:
                return
            self._exit_armed = False
            self._exit_timer.stop()
            self.quit()
            return
        self._exit_armed = True
        self._exit_armed_at = now
        self._exit_timer.start()
        self.flash("再按一次退出直播")

    def _disarm_exit(self):
        self._exit_armed = False
        self._exit_armed_at = 0.0
        self._exit_timer.stop()

    def quit(self):
        log("退出直播")
        self._load_seq += 1
        self._play_seq += 1
        try:
            self._load_poll.stop()
            self._play_watch.stop()
        except Exception:
            pass
        try:
            self.mpv.stop()
        except Exception:
            pass
        QApplication.quit()


def main():
    os.environ.setdefault("QT_IM_MODULE", "")
    parser = argparse.ArgumentParser()
    parser.add_argument("--channel", default="", help="开机直接切到的频道名/别名")
    args, qt_unknown = parser.parse_known_args()
    app = QApplication([sys.argv[0]] + list(qt_unknown))
    win = LiveWindow(channel_query=args.channel)
    # mpv 是用 start_new_session 起的独立会话子进程：主进程被 SIGTERM 杀掉时
    # 它收不到任何信号，会变成孤儿进程继续播（屏幕上一个摘不掉的画面）。
    # 所以 SIGTERM/SIGINT/SIGHUP 必须走 win.quit()，先停 mpv 再退 Qt。
    def _on_sig(*_a):
        try:
            win.quit()
        except Exception:
            QApplication.quit()

    try:
        import signal as _sig
        for _name in ("SIGTERM", "SIGINT", "SIGHUP"):
            _s = getattr(_sig, _name, None)
            if _s is not None:
                _sig.signal(_s, _on_sig)
    except Exception:
        pass
    # 兜底：不管从哪里退出（正常 quit / 异常），都保证 mpv 被回收一次
    def _cleanup_mpv():
        mpv = win.mpv
        if mpv is None:
            return
        try:
            mpv.stop()
        except Exception as exc:
            log("退出清理 mpv 失败（已忽略）：%r" % (exc,))
    app.aboutToQuit.connect(_cleanup_mpv)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()