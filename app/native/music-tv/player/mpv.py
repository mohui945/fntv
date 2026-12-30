"""mpv 音频播放（JSON IPC 控制，无视频窗口）。

电视桌面是 X11 kiosk：原生应用自己拥有窗口与焦点，mpv 只当音频后端。
用 --no-video --vo=null 让 mpv 不创建窗口，避免抢焦点/覆盖 UI。
"""
from __future__ import annotations

import json
import os
import queue
import socket
import subprocess
import threading
import time


def _mpv_child_setup():
    """父进程（音乐TV UI）被 SIGTERM/SIGKILL 时让内核收掉 mpv，避免后台继续放声音。"""
    try:
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        libc.prctl(1, 15, 0, 0, 0)      # PR_SET_PDEATHSIG, SIGTERM
    except Exception:
        pass


class MpvError(Exception):
    pass


class MpvAudio:
    def __init__(self, log_path: str = "/tmp/fn-music-tv-mpv.log", extra_args: list | None = None):
        self.sock_path = "/tmp/fn-music-tv-mpv-%d.sock" % os.getpid()
        self.log_path = log_path
        self.proc = None
        self._sock = None
        self._reader = None
        self._pending = {}
        self._next_id = 1
        self._lock = threading.Lock()
        self._q = queue.Queue()
        self._extra_args = extra_args or []
        self._stopped = False
        self._headers: dict = {}
        self._headers_lock = threading.Lock()

    # ---------- 进程 ----------
    def build_args(self) -> list:
        args = [
            "mpv",
            "--no-config",
            "--idle=yes",
            "--no-video",
            "--vo=null",
            "--no-osc",
            "--no-osd-bar",
            "--osd-level=0",
            "--no-input-default-bindings",
            "--no-terminal",
            "--really-quiet",
            "--keep-open=no",
            "--cache=yes",
            "--demuxer-max-bytes=32MiB",
            "--network-timeout=60",
            "--audio-display=no",
            "--input-ipc-server=" + self.sock_path,
        ]
        with self._headers_lock:
            headers = dict(self._headers)
        if headers:
            fields = ",".join("%s: %s" % (k, v) for k, v in headers.items())
            args.append("--http-header-fields=" + fields)
        # 音频输出：电视桌面用 PulseAudio（XDG_RUNTIME_DIR 由入口壳兜底）；
        # 离屏自检/无声环境用 FN_MUSIC_TV_AO=null。auto 会先试 pipewire 并报错，显式指定更稳。
        ao = os.environ.get("FN_MUSIC_TV_AO") or "pulse"
        args.append("--ao=" + ao)
        args += self._extra_args
        return args

    def set_headers(self, headers: dict) -> bool:
        """更新鉴权头；mpv 已启动时通过 IPC 热更新，后续 loadfile 立即生效。

        mpv 0.35 的 http-header-fields 是可写属性（set_property），不必重启进程。
        旧实现只改 Python 里的字典，进程命令行仍带启动时的旧 token，换 token 后
        所有 track/stream 都被服务端判 401。
        """
        new_headers = dict(headers or {})
        with self._headers_lock:
            changed = new_headers != self._headers
            self._headers = new_headers
        if not changed:
            return True
        running = (self._sock is not None and self.proc is not None
                   and self.proc.poll() is None)
        if not running:
            return True
        fields = ["%s: %s" % (k, v) for k, v in new_headers.items()]
        msg = self.command_raw("set_property", "http-header-fields", fields, timeout=2.0)
        ok = bool(msg) and msg.get("error") == "success"
        self._log("headers update -> %s" % (msg,))
        return ok

    def start(self, timeout: float = 10.0):
        if self.proc is not None and self.proc.poll() is None:
            return True
        log = open(self.log_path, "ab", buffering=0)
        log.write(("\n=== %s start pid\n" % time.strftime("%F %T")).encode())
        self.proc = subprocess.Popen(self.build_args(), stdout=log, stderr=log,
                                     close_fds=True, preexec_fn=_mpv_child_setup)
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise MpvError("mpv exited early: code=%s" % self.proc.returncode)
            try:
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.settimeout(0.5)
                s.connect(self.sock_path)
                s.settimeout(None)
                self._sock = s
                self._reader = threading.Thread(target=self._read_loop, daemon=True)
                self._reader.start()
                return True
            except OSError:
                time.sleep(0.1)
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
        if self._sock is None:
            return None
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
        if not msg or (msg.get("error") and msg["error"] != "success"):
            return None
        return msg.get("data")

    def set_prop(self, name, value):
        return self.command("set_property", name, value)

    def get_prop(self, name, default=None):
        v = self.command("get_property", name, timeout=1.2)
        return default if v is None else v

    # ---------- 播放 ----------
    def _log(self, text: str):
        try:
            with open(self.log_path, "ab", buffering=0) as f:
                f.write(("[%s] %s" % (time.strftime("%F %T"), text) + chr(10)).encode("utf-8", "replace"))
        except OSError:
            pass

    def loadfile(self, url: str, start: float | None = None, timeout: float = 8.0) -> bool:
        self._log("loadfile start=%s url=%s" % (start, url))
        args = ["loadfile", url, "replace"]
        if start and start > 1.0:
            args.append("start=%.3f" % float(start))
        msg = self.command_raw(*args, timeout=timeout)
        return bool(msg) and msg.get("error") == "success"

    def play(self):
        self.set_prop("pause", False)

    def pause(self):
        self.set_prop("pause", True)

    def toggle_pause(self):
        self.set_prop("pause", not bool(self.get_prop("pause", False)))

    def is_paused(self) -> bool:
        return bool(self.get_prop("pause", False))

    def seek_absolute(self, seconds):
        self.command("seek", float(seconds), "absolute")

    def seek(self, seconds, mode="relative"):
        self.command("seek", float(seconds), mode)

    def time_pos(self) -> float:
        try:
            return float(self.get_prop("time-pos", 0) or 0)
        except (TypeError, ValueError):
            return 0.0

    def duration(self) -> float:
        try:
            return float(self.get_prop("duration", 0) or 0)
        except (TypeError, ValueError):
            return 0.0

    def set_volume(self, v):
        self.set_prop("volume", max(0, min(150, int(v))))

    def set_audio_filter(self, value: str) -> bool:
        """设置 af 滤镜链；value 为空串表示清空（原声）。

        换歌时 mpv 会保留 af 属性，所以均衡器只需要在切换预设和启动时各下一次。
        """
        msg = self.command_raw("set_property", "af", value or "")
        self._log("af %s -> %s" % (value or "(clear)", msg))
        return bool(msg) and msg.get("error") == "success"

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

    def drain_events(self) -> list:
        out = []
        while True:
            try:
                out.append(self._q.get_nowait())
            except queue.Empty:
                break
        return out

    def eof_reached(self) -> bool:
        return bool(self.get_prop("eof-reached", False))
