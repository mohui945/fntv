# -*- coding: utf-8 -*-
"""音频热插拔监听：完全事件驱动，实时发现 HDMI / DisplayPort / 3.5mm / USB / 蓝牙变化。

三路事件源互为补充，全部阻塞等待，不做周期轮询：

  * PulseAudio `pactl subscribe`：sink/source/card/server 变化，覆盖 USB、蓝牙、
    声卡 profile 切换以及 PulseAudio 自己感知到的端口变化；
  * 内核 udev：DRM（HDMI/DP 热插拔）、sound、usb、input、bluetooth 设备事件；
  * evdev EV_SW：HDA/USB 音频 codec 的耳机/线路/麦克风/HDMI/DP 插孔开关，
    插头一到位内核就报事件，不必等任何音频服务刷新。

DeviceWatch 把三路事件合并、去抖后回调 on_change(kinds)。这里只做「感知」，
具体该切到哪个设备仍由 ensure_audio() 和 tv_audio_sources.pick_input_source()
决定——决策只有一份，不在这里长第二份。
"""

from __future__ import annotations

import ctypes
import os
import queue
import re
import select
import shutil
import signal
import struct
import subprocess
import threading
import time

_LIBC = ctypes.CDLL(None)
_PRCTL = _LIBC.prctl


def child_die_with_parent():
    """Popen preexec：父进程退出（含被 SIGKILL）时内核给子进程发 SIGTERM。

    避免 pactl / udevadm 订阅进程在桌面或唤醒服务异常退出后变成孤儿常驻。
    """
    _PRCTL(1, signal.SIGTERM, 0, 0, 0)   # PR_SET_PDEATHSIG

# `Event 'new' on sink #12` / `Event 'remove' on card #3` /
# `Event 'change' on server #4294967295`
#
# sink_input/source_input 必须排在 sink/source 前面，并且后面要求紧跟 " #N"
# 或行尾——否则 `on sink_input #40` 会被前缀匹配成 `sink`，把「流开始播放」
# 当成「插了个设备」，插拔判定跟着在播到一半时抢路由（单测就是这么抓到它的）。
_EVENT_RE = re.compile(
    r"Event '(?P<op>[a-z]+)' on "
    r"(?P<kind>sink_input|source_input|sink|source|card|server)"
    r"(?=\s+#|\s*$)")

# 这些设备/服务的增删改才影响「声音该落到哪」。sink_input/source_input 是流，
# 播放开始/结束会刷出来，跟着重挑一次没有意义。
_WATCH_KINDS = ("sink", "source", "card", "server")

# 内核 input 子系统开关事件：EV_SW 与音频插孔相关的通用 code
# （内核 input-event-codes.h，与具体机型/声卡名无关）。
EV_SW = 5
AUDIO_SW_CODES = frozenset((2, 4, 6, 7, 8))   # HP/MIC/LINEOUT/JACK_PHYS/VIDEOOUT
_EVENT_FMT = "llHHi"
_EVENT_SIZE = struct.calcsize(_EVENT_FMT)


def is_audio_switch(etype, code, value):
    """是否为音频插孔的 EV_SW 状态变化事件。"""
    return etype == EV_SW and code in AUDIO_SW_CODES and value != 2


def parse_event(line):
    """把一行 subscribe 输出解析成 (op, kind)；不是设备事件就返回 None。

    >>> parse_event("Event 'remove' on sink #12")
    ('remove', 'sink')
    >>> parse_event("Event 'change' on sink_input #40") is None
    True
    """
    m = _EVENT_RE.search(line or "")
    if not m:
        return None
    kind = m.group("kind")
    if kind not in _WATCH_KINDS:
        return None
    return m.group("op"), kind


def _pactl(*args, timeout=4):
    try:
        return subprocess.run(
            ["pactl"] + list(args), capture_output=True, text=True, timeout=timeout,
            env=dict(os.environ, LANG="C", LC_ALL="C"))
    except (OSError, subprocess.SubprocessError):
        return None


def _parse_avail(low):
    """pactl 端口/配置可用性：True / False / None（未知）。"""
    if "not available" in low or "available: no" in low:
        return False
    if "available: yes" in low:
        return True
    if "availability unknown" in low:
        return None
    if ", available" in low or "available)" in low:
        return True
    return None


def _parse_blocks(text, key):
    """从 `pactl list sinks/sources` 抠出 Name/Description/State/端口可用性。

    端口可用性（3.5mm、HDMI、DP）是判断插拔是否带来变化的关键：只比较设备名
    会漏掉「sink 没变、只是插孔状态变了」的热插拔。只认 C locale 输出。
    """
    items = []
    cur = None
    in_ports = False
    for raw in (text or "").splitlines():
        s = raw.strip()
        if s.startswith(key.capitalize() + " #"):
            if cur and cur.get("name"):
                items.append(cur)
            cur = {"name": "", "desc": "", "state": "",
                   "active_port": "", "ports": {}}
            in_ports = False
            continue
        if cur is None:
            continue
        if s == "Ports:":
            in_ports = True
            continue
        if in_ports and s.startswith("Active Port:"):
            cur["active_port"] = s.split(":", 1)[1].strip()
            in_ports = False
            continue
        if in_ports:
            if not s or (s.endswith(":") and "(" not in s):
                in_ports = False
                continue
            if ":" in s and "(" in s:
                pname = s.split(":", 1)[0].strip()
                cur["ports"][pname] = _parse_avail(s.lower())
            continue
        if s.startswith("Name:") and not cur["name"]:
            cur["name"] = s.split(":", 1)[1].strip()
        elif s.startswith("Description:") and not cur["desc"]:
            cur["desc"] = s.split(":", 1)[1].strip()
        elif s.startswith("State:"):
            cur["state"] = s.split(":", 1)[1].strip()
    if cur and cur.get("name"):
        items.append(cur)
    return items


def _parse_cards(text):
    """从 `pactl list cards` 抠出声卡名、活动配置与端口可用性。"""
    cards = []
    cur = None
    in_ports = False
    for raw in (text or "").splitlines():
        s = raw.strip()
        if s.startswith("Card #"):
            if cur and cur.get("name"):
                cards.append(cur)
            cur = {"name": "", "active": "", "ports": {}}
            in_ports = False
            continue
        if cur is None:
            continue
        if s == "Ports:":
            in_ports = True
            continue
        if in_ports:
            if s.startswith("Part of profile"):
                continue
            if not s:
                in_ports = False
                continue
            if ":" in s and "(" in s:
                pname = s.split(":", 1)[0].strip()
                cur["ports"][pname] = _parse_avail(s.lower())
            continue
        if s.startswith("Name:") and not cur["name"]:
            cur["name"] = s.split(":", 1)[1].strip()
        elif s.startswith("Active Profile:"):
            cur["active"] = s.split(":", 1)[1].strip()
    if cur and cur.get("name"):
        cards.append(cur)
    return cards


def snapshot():
    """当前输入/输出设备与声卡的实况（读不到就返回空结构）。"""
    out = {"sinks": [], "sources": [], "cards": [],
           "default_sink": "", "default_source": ""}
    s = _pactl("list", "sinks")
    if s and s.returncode == 0:
        out["sinks"] = _parse_blocks(s.stdout, "sink")
    s = _pactl("list", "sources")
    if s and s.returncode == 0:
        out["sources"] = _parse_blocks(s.stdout, "source")
    s = _pactl("list", "cards")
    if s and s.returncode == 0:
        out["cards"] = _parse_cards(s.stdout)
    ds = _pactl("get-default-sink")
    if ds and ds.returncode == 0:
        out["default_sink"] = ds.stdout.strip()
    dsrc = _pactl("get-default-source")
    if dsrc and dsrc.returncode == 0:
        out["default_source"] = dsrc.stdout.strip()
    return out


def _port_sig(item):
    ports = item.get("ports") or {}
    return (item.get("active_port") or "",
            tuple(sorted((k, v) for k, v in ports.items())))


def describe_change(before, after):
    """用一句人话描述设备变化，直接进日志/面板。"""
    parts = []
    for kind, word in (("sinks", "输出"), ("sources", "输入")):
        b = {i.get("name"): i for i in (before.get(kind) or []) if i.get("name")}
        a = {i.get("name"): i for i in (after.get(kind) or []) if i.get("name")}
        for n in sorted(set(a) - set(b)):
            parts.append("新增%s设备 %s" % (word, n))
        for n in sorted(set(b) - set(a)):
            parts.append("移除%s设备 %s" % (word, n))
        for n in sorted(set(a) & set(b)):
            if _port_sig(a[n]) != _port_sig(b[n]):
                parts.append("%s设备 %s 端口/插孔变化" % (word, n))
    b = {i.get("name"): i for i in (before.get("cards") or []) if i.get("name")}
    a = {i.get("name"): i for i in (after.get("cards") or []) if i.get("name")}
    for n in sorted(set(a) - set(b)):
        parts.append("新增声卡 %s" % n)
    for n in sorted(set(b) - set(a)):
        parts.append("移除声卡 %s" % n)
    for n in sorted(set(a) & set(b)):
        if (a[n].get("active") != b[n].get("active")
                or _port_sig(a[n]) != _port_sig(b[n])):
            parts.append("声卡 %s 配置/端口变化" % n)
    if not parts:
        if before.get("default_sink") != after.get("default_sink"):
            parts.append("默认输出 %s -> %s" % (before.get("default_sink") or "(无)",
                                              after.get("default_sink") or "(无)"))
        elif before.get("default_source") != after.get("default_source"):
            parts.append("默认输入 %s -> %s" % (before.get("default_source") or "(无)",
                                              after.get("default_source") or "(无)"))
    return "；".join(parts)


def switch_device_paths(root="/sys/class/input"):
    """所有具备 EV_SW 开关能力的 input 设备路径（通用，不按设备名筛）。"""
    found = []
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return found
    for ev in names:
        if not ev.startswith("event"):
            continue
        cap = os.path.join(root, ev, "device", "capabilities", "sw")
        try:
            with open(cap, encoding="utf-8", errors="ignore") as fh:
                sw = fh.read().strip()
        except OSError:
            continue
        if sw and any(ch != "0" for ch in sw):
            found.append("/dev/input/" + ev)
    return found


class DeviceWatch(object):
    """后台订阅 PulseAudio / udev / evdev 开关事件，去抖后回调 on_change(kinds)。"""

    def __init__(self, on_change, debounce=0.25, log=None, udev=True):
        self.on_change = on_change
        self.debounce = debounce
        self.log = log or (lambda msg: None)
        self._udev = udev
        self._stop = threading.Event()
        self._events = queue.Queue()
        self._proc_lock = threading.Lock()
        self._procs = set()
        self._threads = []
        self._wake_r, self._wake_w = os.pipe()
        os.set_blocking(self._wake_r, False)
        os.set_blocking(self._wake_w, False)

    def start(self):
        if any(t.is_alive() for t in self._threads):
            return
        targets = [("audio-dispatch", self._dispatch),
                   ("audio-pa", self._pulse_loop),
                   ("audio-evdev", self._evdev_loop)]
        if self._udev:
            targets.append(("audio-udev", self._udev_loop))
        self._threads = [threading.Thread(target=fn, name=name, daemon=True)
                         for name, fn in targets]
        for t in self._threads:
            t.start()

    def stop(self):
        """停止订阅线程并回收子进程（Listener 重启时不能泄漏 pactl subscribe）。"""
        self._stop.set()
        self._wake_evdev()
        with self._proc_lock:
            procs = list(self._procs)
        for p in procs:
            try:
                p.terminate()
            except OSError:
                pass
        self._events.put(None)
        for t in list(self._threads):
            if t is not threading.current_thread():
                t.join(timeout=2.0)
        with self._proc_lock:
            procs = list(self._procs)
        for p in procs:
            try:
                p.kill()
            except OSError:
                pass
        for t in list(self._threads):
            if t is not threading.current_thread():
                t.join(timeout=1.0)
        self._threads = [t for t in self._threads if t.is_alive()]

    def _push(self, kind):
        if kind:
            self._events.put(kind)

    def _wake_evdev(self):
        try:
            os.write(self._wake_w, b"x")
        except OSError:
            pass

    def _spawn(self, argv):
        if self._stop.is_set():
            raise OSError("device watch stopped")
        p = subprocess.Popen(argv, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, text=True, bufsize=1,
                             preexec_fn=child_die_with_parent,
                             env=dict(os.environ, LANG="C", LC_ALL="C"))
        with self._proc_lock:
            self._procs.add(p)
        return p

    def _finish_proc(self, p):
        with self._proc_lock:
            self._procs.discard(p)
        try:
            p.kill()
        except OSError:
            pass

    def _sleep(self, sec):
        deadline = time.monotonic() + sec
        while time.monotonic() < deadline and not self._stop.is_set():
            time.sleep(0.1)

    def _pulse_loop(self):
        backoff = 1.0
        while not self._stop.is_set():
            started = time.monotonic()
            try:
                proc = self._spawn(["pactl", "subscribe"])
            except (OSError, subprocess.SubprocessError):
                self._sleep(backoff)
                backoff = min(backoff * 2, 30.0)
                continue
            # 每次连上（含 pulseaudio 重启后重连）做一次状态对齐：
            # 断线期间漏掉的插拔不会因为取消轮询而永久失聪。
            self._push("server")
            try:
                for line in proc.stdout:
                    if self._stop.is_set():
                        break
                    ev = parse_event(line)
                    if not ev:
                        continue
                    self._push(ev[1])
                    if ev[1] == "card" and ev[0] in ("new", "remove"):
                        self._wake_evdev()
            finally:
                self._finish_proc(proc)
            if not self._stop.is_set():
                if time.monotonic() - started >= 5.0:
                    backoff = 1.0
                self._sleep(backoff)
                backoff = min(backoff * 2, 30.0)

    def _udev_loop(self):
        udevadm = shutil.which("udevadm")
        if not udevadm:
            return
        argv = [udevadm, "monitor", "--kernel",
                "--subsystem-match=drm", "--subsystem-match=sound",
                "--subsystem-match=usb", "--subsystem-match=input",
                "--subsystem-match=bluetooth"]
        backoff = 1.0
        while not self._stop.is_set():
            started = time.monotonic()
            try:
                proc = self._spawn(argv)
            except (OSError, subprocess.SubprocessError):
                self._sleep(backoff)
                backoff = min(backoff * 2, 30.0)
                continue
            try:
                for line in proc.stdout:
                    if self._stop.is_set():
                        break
                    if "KERNEL[" not in line:
                        continue
                    self._push("udev")
                    self._wake_evdev()
            finally:
                self._finish_proc(proc)
            if not self._stop.is_set():
                if time.monotonic() - started >= 5.0:
                    backoff = 1.0
                self._sleep(backoff)
                backoff = min(backoff * 2, 30.0)

    def _evdev_loop(self):
        fds = {}                       # path -> fd
        while not self._stop.is_set():
            for path in switch_device_paths():
                if path in fds:
                    continue
                try:
                    fds[path] = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
                except OSError:
                    continue
            watch = [self._wake_r] + list(fds.values())
            try:
                ready, _, _ = select.select(watch, [], [])
            except (OSError, ValueError):
                for fd in fds.values():
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                fds.clear()
                self._sleep(0.2)
                continue
            if self._wake_r in ready:
                try:
                    while os.read(self._wake_r, 64):
                        pass
                except OSError:
                    pass
                continue               # 回到顶部重扫新出现的开关设备
            for path, fd in list(fds.items()):
                if fd not in ready:
                    continue
                try:
                    data = os.read(fd, _EVENT_SIZE * 64)
                except OSError:
                    data = b""
                if not data:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                    fds.pop(path, None)
                    continue
                for off in range(0, len(data) - _EVENT_SIZE + 1, _EVENT_SIZE):
                    _s, _u, etype, code, val = struct.unpack(
                        _EVENT_FMT, data[off:off + _EVENT_SIZE])
                    if is_audio_switch(etype, code, val):
                        self._push("jack")
        for fd in fds.values():
            try:
                os.close(fd)
            except OSError:
                pass

    def _dispatch(self):
        pending = set()
        deadline = None
        while not self._stop.is_set():
            timeout = (None if deadline is None
                       else max(0.0, deadline - time.monotonic()))
            try:
                kind = self._events.get(timeout=timeout)
            except queue.Empty:
                kind = ""
            if kind is None:
                break
            if kind:
                pending.add(kind)
                deadline = time.monotonic() + self.debounce
            if pending and deadline is not None and time.monotonic() >= deadline:
                kinds = set(pending)
                pending.clear()
                deadline = None
                try:
                    self.on_change(kinds)
                except Exception as exc:          # noqa: BLE001
                    self.log("设备监听回调出错：%s" % exc)
