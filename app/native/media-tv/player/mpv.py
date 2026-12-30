"""mpv 进程 + JSON IPC 控制（嵌入到指定窗口）。"""
from __future__ import annotations

import json
import os
import queue
import socket
import subprocess
import threading
import time

from core.vaapi_gpu import select_decoder, present_args


def _mpv_child_setup():
    """父进程被 SIGKILL 时让内核顺手收掉 mpv，避免后台继续放声音。"""
    try:
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        libc.prctl(1, 15, 0, 0, 0)      # PR_SET_PDEATHSIG, SIGTERM
    except Exception:
        pass


class MpvError(Exception):
    pass


class MpvPlayer:
    def __init__(self, wid: int, url: str, token: str = "", hwdec: str = "vaapi",
                 log_path: str | None = None, extra_args: list | None = None,
                 start: float | None = None, headers: dict | None = None,
                 cookie: str = ""):
        self.wid = wid
        self.url = url
        self.token = token
        if headers is not None:
            self._headers = dict(headers)
        else:
            self._headers = {}
            if token:
                self._headers["Authorization"] = token
            if cookie:
                self._headers["Cookie"] = cookie
        if cookie and "Cookie" not in self._headers:
            self._headers["Cookie"] = cookie
        self._headers_lock = threading.Lock()
        self._log_read_pos = 0
        # 不能叫 self.start：会覆盖 MpvPlayer.start() 方法，随后 mpv.start()
        # 变成调用 float → 'float' object is not callable。
        self.start_pos = start
        self.sock_path = "/tmp/fn-media-tv-mpv-%d.sock" % os.getpid()
        # 日志按用户隔离：早期 root 调试留下的 /tmp/fn-media-tv-mpv.log 会让普通用户启动 mpv 时 EACCES
        self.log_path = log_path or "/tmp/fn-media-tv-mpv-%d.log" % os.getuid()
        self.proc = None
        self._sock = None
        self._reader = None
        self._pending = {}
        self._next_id = 1
        self._lock = threading.Lock()
        self._q = queue.Queue()
        self._hwdec = hwdec
        self._decoder = select_decoder()
        self._extra_args = extra_args or []
        self._stopped = False

    # ---------- 进程 ----------
    def build_args(self) -> list:
        args = [
            "mpv",
            "--no-config",
            "--idle=yes",
            "--no-osc",
            "--no-input-default-bindings",
            "--no-input-cursor",
            "--no-terminal",
            # 必须显式关掉 vo 层的键盘处理。mpv 的 input-vo-keyboard 默认是 auto，
            # 在 X11 上「auto」就等于打开：它会对自己嵌进去的那个窗口（--wid
            # 指定的外部窗口）设置键盘事件掩码并自行读取。那个窗口是 Qt 的，
            # 于是 KeyPress 被 mpv 先吃掉，Qt 的 eventFilter 根本收不到 ——
            # 表现就是「播放中方向键不 seek、返回键退不出播放，遥控器像失灵」。
            # 又因为我们同时给了 --no-input-default-bindings，mpv 拿到键也不做
            # 任何事，形成彻底死键（真机 2026-11-19 实测：按 Right 后 time-pos
            # 只按正常速度推进，没有 +10s）。
            # 这个应用本来就该由自己的 handle_key 经 IPC 驱动播放，mpv 不该接触键盘。
            "--input-vo-keyboard=no",
            # 不能用 --really-quiet：它把 mpv 的全部输出都吞掉，硬解静默回落软解时
            # 日志里连解码器名字都查不到（本机真踩过：J3455 上 H.264 一直在软解，
            # 而日志一片空白，只看到 pipewire 的噪音）。留 warn 级足够记错误，
            # 真实解码方式由 hwdec_current() 主动查，比解析日志可靠。
            "--msg-level=all=warn",
            "--keep-open=no",
            "--vo=gpu",
            "--gpu-context=x11egl",
            # XPresent 在本机 Intel 显示输出上会把 swap 阻塞到 ~1s（真机实测
            # estimated-display-fps 只有 0.95），表现为「软解 PPT」。关掉它并
            # 不等垂直同步后，同样文件 1080p60 可满帧。
            *present_args(),
            # 请求硬解时按 render node 选真正的解码卡：显示器在 Intel 上，
            # HEVC 走 vaapi 零拷贝；只写 auto-safe 会让 mpv 选别的卡，
            # 然后对 HEVC 静默回退软解。
            "--hwdec=" + (self._decoder["hwdec"] if self._hwdec not in ("no", "")
                          else "no"),
            "--video-sync=audio",
            "--cache=yes",
            "--demuxer-max-bytes=64MiB",
            "--cache-pause=no",
            "--input-ipc-server=" + self.sock_path,
            "--wid=%d" % int(self.wid),
            "--force-window=no",
            "--osc=no",
            "--osd-level=0",
            "--network-timeout=60",
            # ffmpeg 8 的 HLS 解复用器默认只放行「带 .ts/.m4s 等扩展名」的分片，
            # 在线聚合线路给的分片却是 /seg?u=...&iv=... 这种没有扩展名的地址，
            # 于是每个分片都被判成 not in allowed_segment_extensions 直接打不开：
            # mpv 一帧画面都拿不到，界面就永远停在「正在准备播放」（真机 2026-12-04
            # 实测：同一地址 curl/ffprobe 都能正常取到 10 秒 mpegts，只有 mpv 不行）。
            "--stream-lavf-o=allowed_segment_extensions=ALL,extension_picky=0",
        ]
        if self._decoder.get("device"):
            args.append("--vaapi-device=" + self._decoder["device"])
        headers = self.headers()
        if headers:
            fields = ["%s: %s" % (k, v) for k, v in headers.items()]
            args.append("--http-header-fields=" + ",".join(fields))
        # 起播定位交给 --start：等价于加载文件前就 seek，避免起播后立刻
        # 发 seek 时文件还没加载完而被 mpv 拒绝（续播从头开始）。
        if self.start_pos is not None and self.start_pos > 1.0:
            args.append("--start=%.3f" % float(self.start_pos))
        args += self._extra_args
        args.append(self.url)
        return args

    def headers(self) -> dict:
        with self._headers_lock:
            return dict(self._headers)

    def set_headers(self, headers: dict) -> bool:
        """更新 mpv 请求头；运行中通过 IPC 热更新 http-header-fields。"""
        new_headers = dict(headers or {})
        with self._headers_lock:
            changed = new_headers != self._headers
            self._headers = new_headers
            if "Authorization" in new_headers:
                self.token = new_headers.get("Authorization", "")
        if not changed:
            return True
        if self._sock is None or self.proc is None or self.proc.poll() is not None:
            return True
        fields = ["%s: %s" % (k, v) for k, v in new_headers.items()]
        try:
            msg = self.command_raw("set_property", "http-header-fields", fields,
                                   timeout=2.0)
        except MpvError:
            return False
        return bool(msg) and msg.get("error") == "success"

    def log_tail(self, max_bytes: int = 2048) -> str:
        try:
            size = os.path.getsize(self.log_path)
            with open(self.log_path, "rb") as fh:
                fh.seek(max(0, size - int(max_bytes)))
                return fh.read().decode("utf-8", "replace")
        except OSError:
            return ""

    def read_new_log(self, max_bytes: int = 8192) -> str:
        """返回自上次调用以来新增的 mpv 日志（用于发现流内 401）。"""
        try:
            size = os.path.getsize(self.log_path)
        except OSError:
            return ""
        if size < self._log_read_pos:
            self._log_read_pos = 0
        start = max(self._log_read_pos, size - int(max_bytes))
        if size <= start:
            self._log_read_pos = size
            return ""
        try:
            with open(self.log_path, "rb") as fh:
                fh.seek(start)
                data = fh.read(size - start)
            self._log_read_pos = size
            return data.decode("utf-8", "replace")
        except OSError:
            return ""

    def start(self, timeout: float = 12.0):
        self._stopped = False
        try:
            self._log_read_pos = os.path.getsize(self.log_path)
        except OSError:
            self._log_read_pos = 0
        log = open(self.log_path, "ab", buffering=0)
        log.write(("\n=== %s start wid=%s url=%s\n" % (time.strftime("%F %T"), self.wid, self.url[:160])).encode())
        env = dict(os.environ)
        env.update(self._decoder.get("env") or {})
        self.proc = subprocess.Popen(self.build_args(), stdout=log, stderr=log,
                                     close_fds=True, env=env,
                                     preexec_fn=_mpv_child_setup)
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise MpvError("mpv exited early: code=%s" % self.proc.returncode)
            try:
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.settimeout(0.5)
                s.connect(self.sock_path)
                s.settimeout(None)   # 连接建立后必须恢复阻塞模式，否则读线程会因 0.5s 超时退出
                self._sock = s
                self._reader = threading.Thread(target=self._read_loop, daemon=True)
                self._reader.start()
                return True
            except OSError:
                time.sleep(0.15)
        raise MpvError("mpv ipc timeout")

    def _read_loop(self):
        buf = b""
        while not self._stopped:
            try:
                chunk = self._sock.recv(65536)
            except OSError:
                break
            if not chunk:
                break
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                try:
                    msg = json.loads(line.decode("utf-8", "replace"))
                except ValueError:
                    continue
                if msg.get("event"):
                    self._q.put(msg)
                    continue
                rid = msg.get("request_id")
                with self._lock:
                    slot = self._pending.pop(rid, None)
                if slot is not None:
                    slot[1] = msg
                    slot[0].set()

    # ---------- 命令 ----------
    def command_raw(self, *args, timeout: float = 3.0):
        """发命令并返回 mpv 的原始回复 dict（能区分成功/失败）；超时或连接断开返回 None。"""
        with self._lock:
            rid = self._next_id
            self._next_id += 1
            ev = threading.Event()
            slot = [ev, None]
            self._pending[rid] = slot
        payload = json.dumps({"command": list(args), "request_id": rid}).encode() + b"\n"
        try:
            self._sock.sendall(payload)
        except OSError as e:
            raise MpvError(str(e))
        if not ev.wait(timeout):
            return None
        return slot[1] or {}

    def command(self, *args, timeout: float = 3.0):
        msg = self.command_raw(*args, timeout=timeout)
        if not msg:
            return None
        if msg.get("error") and msg["error"] != "success":
            return None
        return msg.get("data")

    def set_prop(self, name, value):
        return self.command("set_property", name, value)

    def get_prop(self, name, default=None):
        v = self.command("get_property", name, timeout=1.5)
        return default if v is None else v

    def play(self):
        self.set_prop("pause", False)

    def pause(self):
        self.set_prop("pause", True)

    def toggle_pause(self):
        self.set_prop("pause", not bool(self.get_prop("pause", False)))

    def is_paused(self) -> bool:
        return bool(self.get_prop("pause", False))

    def seek(self, seconds, mode="relative"):
        self.command("seek", float(seconds), mode)

    def seek_absolute(self, seconds):
        self.command("seek", float(seconds), "absolute")

    def set_speed(self, speed):
        return self.set_prop("speed", float(speed))

    def track_ids(self, kind: str = "audio") -> list:
        """当前文件的轨道 id 列表（按文件内顺序，直连播放换轨用）。"""
        tracks = self.get_prop("track-list", []) or []
        out = []
        for t in tracks:
            if not isinstance(t, dict):
                continue
            if t.get("type") == kind and t.get("id") is not None:
                out.append(t.get("id"))
        return out

    def _set_prop_ok(self, name, value) -> bool:
        msg = self.command_raw("set_property", name, value)
        return bool(msg) and msg.get("error") == "success"

    def set_audio_track(self, ordinal: int) -> bool:
        ids = self.track_ids("audio")
        if not ids:
            return False
        tid = ids[int(ordinal)] if 0 <= int(ordinal) < len(ids) else ids[0]
        return self._set_prop_ok("aid", tid)

    def set_subtitle_track(self, ordinal: int) -> bool:
        """ordinal < 0 表示关闭字幕。"""
        ids = self.track_ids("sub")
        if ordinal is None or int(ordinal) < 0 or int(ordinal) >= len(ids):
            return self._set_prop_ok("sid", "no")
        return self._set_prop_ok("sid", ids[int(ordinal)])

    def loadfile(self, url, start: float | None = None, timeout: float = 6.0) -> bool:
        """在同一 mpv 进程里换源（切清晰度/音轨/字幕用）：比重启进程快，也不闪黑。

        返回 True 表示 mpv 已接受；False 时调用方应改为重启进程。
        mpv 的 loadfile 成功回复里 data 为 null，只能靠 command_raw 区分成功/失败。
        """
        self.url = url
        args = ["loadfile", url, "replace"]
        if start and start > 1.0:
            args.append("start=%.3f" % float(start))
        msg = self.command_raw(*args, timeout=timeout)
        return bool(msg) and msg.get("error") == "success"

    def hwdec_current(self) -> str:
        """运行时实际生效的硬解方式，例如 'vaapi'；纯软解返回 'no'。

        为什么不能只看 --hwdec 参数：那只是「请求」。当驱动与 libva 版本对不上
        （本机就是系统 iHD 驱动只导出 __vaDriverInit_1_20，而 mpv 链的 libva
        是 1.17），mpv 会**静默**回退软解，只在 verbose 日志里留一行
        "Could not create device"。hwdec-current 是唯一可靠的运行时真值。
        """
        try:
            v = self.get_prop("hwdec-current", "")
        except Exception:
            return ""
        if v is None or isinstance(v, bool):
            # 属性不存在时 mpv 回 error，get_prop 给的是默认值；bool 不是合法取值
            return ""
        return str(v)

    def switch_to_intel_copy(self) -> bool:
        """不再跨卡切 Intel。解码只跟显示器所在 GPU，解不了就软解。

        跨卡解码每帧都要拷回显示器 GPU，CPU 会先满；这是产品规则，
        不是某台机器的例外。保留方法名只为兼容旧的探测调用。
        """
        return False

    def time_pos(self):
        """播放位置（秒）；mpv 尚未就绪或 IPC 超时返回 None，不伪造 0。

        取值失败时若返回 0，影视TV 会把 OSD 进度条/时间从续播位置跳回 00:00，
        下一拍再跳回来，表现为唤出的进度条不停闪。
        """
        try:
            v = self.get_prop("time-pos", None)
            if v is None:
                return None
            return max(0.0, float(v))
        except (TypeError, ValueError):
            return None

    def duration(self) -> float:
        try:
            v = self.get_prop("duration", 0) or 0
            return float(v)
        except (TypeError, ValueError):
            return 0.0

    def set_volume(self, v):
        self.set_prop("volume", max(0, min(130, v)))

    def stop(self):
        self._stopped = True
        try:
            if self._sock:
                self.command("quit", timeout=1.0)
        except Exception:
            pass
        try:
            if self.proc and self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
        except Exception:
            pass
        try:
            if self._sock:
                self._sock.close()
        except Exception:
            pass
        try:
            if os.path.exists(self.sock_path):
                os.unlink(self.sock_path)
        except OSError:
            pass

    def idle_active(self) -> bool:
        return bool(self.get_prop("idle-active", False))

    def eof_reached(self) -> bool:
        return bool(self.get_prop("eof-reached", False))

    def drain_events(self) -> list:
        out = []
        while True:
            try:
                out.append(self._q.get_nowait())
            except queue.Empty:
                break
        return out
