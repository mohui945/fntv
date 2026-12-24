"""读 2.4G 遥控器的 Consumer Control 接口，把「语音」键交回启动器。

为什么不走 X
------------
这个键在 HID 层是 Consumer page 的 usage 0x00CF（标准定义就是 Voice Command），
内核把它映射成 KEY_KBDINPUTASSIST_PREVGROUP（582）。X 的 keycode 上限是 255，
evdev 转换时直接丢弃 —— X 层根本不存在这个键，XGrabKey / Qt 的 keyPressEvent
都收不到，日志里也不会有任何痕迹。

唯一可靠的路子是自己读 /dev/input/eventN。包用户模式下，进程通过
config/privilege 的 join-groups（audio/video/render/input）获得 input 组权限，
不需要 root；旧的 60-fnos-tv-remote.rules 仅在旧 root 架构下使用，不会安装到宿主。

为什么要独立线程
----------------
读设备是阻塞的，塞进 Qt 主线程会卡桌面；这里用后台线程读、队列传事件，
主线程用 QTimer 轮询（和音量键 _volume_hotkey_poll 同一套模式，不引入
跨线程直调 Qt 的风险）。
"""
import os
import select
import struct
import threading
import time

# HID Consumer usage 0x00CF = Voice Command。evdev 的 MSC_SCAN 值是
# (usage_page << 16) | usage，实测这台遥控器报的是 0x0c00cf。
SCAN_VOICE = 0x0C00CF
# 内核映射后的 key code。兜底判据：有的内核/固件组合不带 MSC_SCAN。
CODE_VOICE = 582

_EVENT_FMT = "llHHi"
_EVENT_SIZE = struct.calcsize(_EVENT_FMT)
_EV_KEY = 1
_EV_MSC = 4
_MSC_SCAN = 4


class VoiceKeyWatcher:
    """后台读遥控器 Consumer Control 接口，命中语音键就往队列里放一条。"""

    def __init__(self, max_backlog=4):
        self._lock = threading.Lock()
        self._events = []
        self._max_backlog = max_backlog
        self._stop = threading.Event()
        self._thread = None
        self._devices = []
        self.last_error = ""

    # ---- 对外
    def start(self):
        if self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._run, name="fnos-tv-voice-key", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    def poll(self):
        """主线程调用：取走并清空队列。"""
        with self._lock:
            out, self._events = self._events, []
        return out

    def devices(self):
        """当前识别到的 Consumer Control 接口（便于日志排查）。"""
        return list(self._devices)

    # ---- 内部
    @staticmethod
    def _scan_devices():
        found = []
        try:
            names = sorted(os.listdir("/sys/class/input"))
        except OSError:
            return found
        for ev in names:
            if not ev.startswith("event"):
                continue
            try:
                with open("/sys/class/input/%s/device/name" % ev,
                          encoding="utf-8", errors="replace") as fh:
                    dev_name = fh.read().strip()
            except OSError:
                continue
            # 只认 Consumer Control 接口，键盘/鼠标接口不碰（那些走 X 正常）
            if dev_name.endswith("Consumer Control"):
                found.append(("/dev/input/%s" % ev, dev_name))
        return found

    def _emit(self):
        with self._lock:
            if len(self._events) < self._max_backlog:
                self._events.append("VOICE")

    def _run(self):
        fds = {}
        while not self._stop.is_set():
            if not fds:
                self._devices = self._scan_devices()
                for path, _name in self._devices:
                    try:
                        fds[os.open(path, os.O_RDONLY | os.O_NONBLOCK)] = path
                    except OSError as exc:
                        # 权限没给到是最常见的原因，把错误留着，主线程打一次日志
                        self.last_error = "%s: %s" % (path, exc)
                if not fds:
                    time.sleep(2.0)
                    continue
            try:
                ready, _, _ = select.select(list(fds), [], [], 1.0)
            except (OSError, ValueError):
                for fd in list(fds):
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                fds.clear()
                continue
            for fd in ready:
                try:
                    data = os.read(fd, _EVENT_SIZE * 64)
                except OSError:
                    # 设备被拔掉/重连：关掉重扫，别让一个死 fd 拖住整个循环
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                    fds.pop(fd, None)
                    continue
                scan = None
                for off in range(0, len(data) - _EVENT_SIZE + 1, _EVENT_SIZE):
                    _sec, _usec, etype, code, value = struct.unpack(
                        _EVENT_FMT, data[off:off + _EVENT_SIZE])
                    if etype == _EV_MSC and code == _MSC_SCAN:
                        scan = value
                        continue
                    if etype != _EV_KEY:
                        continue
                    hit = (scan == SCAN_VOICE or code == CODE_VOICE)
                    scan = None
                    if hit and value == 1:          # 只要按下沿，抬起/连发都忽略
                        self._emit()
        for fd in list(fds):
            try:
                os.close(fd)
            except OSError:
                pass
