#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""系统音量的唯一实现 + 会话级全局热键（遥控器音量键的唯一主人）。

## 为什么要有这个文件

音量键是这套桌面里**唯一一个「跨进程也要生效」的键**：它不是页面动作，是系统
动作。而按键架构里每个进程只处理「自己在前台时」的键 —— 于是每新增一个全屏进程，
音量就掉一次，而且每次掉法都不一样：

    10-30 c3c5f28  启动器加了 route_key 音量分支，注释写「全局处理」
                   → 「全局」只在启动器进程内成立
    11-19 2acae68  直播改成原生进程，照抄「全局处理」的假设，写成裸 return
                   → 「交给启动器处理」这份合同从这一刻起就是假的
    1.9.63 55c2cf3 影视TV 并入，原生播放用 Key_AudioVolume*（Qt6 没有这三个名字）
                   → 一按就 AttributeError
    11-24 0e83395  直播自己补了 pactl —— 但仍是「每个进程各自实现一遍」

还有一层更隐蔽的：native_player 里那套 python-xlib 抓键**从来没生效过**（真机
没装 python-xlib，`from Xlib import ...` 每次都被 except 吞掉），注释里承诺的
「播放时由启动器在 X 层抓取」是空的。

所以这里做两件事：

1. **一个实现**：pactl 那一套只写这一份，启动器 / 直播 / 原生播放器全部 import。
   三处各写一遍的下场是改一处坏另一处（历史已经证明了三次）。
2. **一个主人**：启动器是会话里唯一常驻的进程，由它用 XGrabKey 在 root 上**独占**
   三个音量键。不管前台是网页、我们自己的播放器，还是光鸭/红果这类第三方全屏
   窗口（那些代码我们改不了），按键都先到启动器。「谁都能忘」于是不再重要。

抓不到（别的程序已经占了这几个键）不算错误：各进程自己的处理仍在，退回
「谁前台谁处理」的老行为，并让调用方打一行日志说明。
"""
import ctypes
import os
import re
import subprocess

# 一次按键的音量步长（百分点）。与历史行为一致：40 -> 45 -> 50。
STEP = 5

# 遥控器音量键对应的 X keysym。mpv 0.35 的键名表里没有 XF86Audio*，所以这些键
# 必须由我们自己在 X 层接住 —— 这也正是「一个主人」要解决的问题。
KEYSYM_UP = "XF86AudioRaiseVolume"
KEYSYM_DOWN = "XF86AudioLowerVolume"
KEYSYM_MUTE = "XF86AudioMute"

# keysym -> 动作名。动作名是给上层（Qt 定时器）看的，不在这里执行任何 UI。
ACTIONS = {KEYSYM_UP: "VOLUME_UP",
           KEYSYM_DOWN: "VOLUME_DOWN",
           KEYSYM_MUTE: "VOLUME_MUTE"}

# 遥控器「返回」键的 keysym。mpv 0.35 的键名表里同样没有 XF86Back（实测
# `mpv --input-test` 只报 `Key 0x21ff26`，input.conf 里写 XF86Back 会被忽略），
# 而原生播放时 mpv 占着焦点，于是返回键谁都不认，用户在播放器里退不出去
# （真机反馈 2026-11-30）。播放期间由启动器临时抓这个键。
KEYSYM_BACK = "XF86Back"
ACTION_BACK = "PLAYER_BACK"


# ---------------------------------------------------------------- 系统混音
def _pactl(*args):
    """跑一条 pactl，返回 stdout；失败（含没装 pactl）返回 None。

    **必须钉死 C locale**：这套机器的中文系统上 `pactl get-sink-mute` 输出的是
    `Mute: 否`，站点上所有 `"yes" in out` 都恒为 False —— 真机表现就是「按静音
    键，声音确实没了，屏幕上却写『取消静音』」。这不是解析写得不严，是输出被
    本地化了；按语言猜词永远追不上，直接让 pactl 说英文才是源头解决。
    """
    try:
        r = subprocess.run(["pactl"] + list(args), capture_output=True,
                           text=True, timeout=5,
                           env=dict(os.environ, LANG="C", LC_ALL="C"))
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    return r.stdout or ""


def available():
    """音频服务可用吗（用来区分「调不动」和「服务挂了」）。"""
    out = _pactl("get-sink-volume", "@DEFAULT_SINK@")
    return bool(out and re.search(r"(\d+)%", out))


def pct():
    """默认 sink 的音量百分比（0-100）；读不到返回 None。"""
    out = _pactl("get-sink-volume", "@DEFAULT_SINK@")
    if not out:
        return None
    m = re.search(r"(\d+)%", out)
    return int(m.group(1)) if m else None


def set_pct(value):
    """把默认 sink 设成 value%（绝对量）。成功返回 True。

    用绝对量而不是 `+5%`：pactl 的相对量会越过 100%（PulseAudio 允许软件增益到
    153%），真机上的表现是「越按越大，最后爆音」。
    """
    try:
        v = max(0, min(100, int(value)))
    except (TypeError, ValueError):
        return False
    return _pactl("set-sink-volume", "@DEFAULT_SINK@", "%d%%" % v) is not None


def muted():
    """"静音中吗"；读不到返回 None。

    只在 "Mute:" 后面那一段里认 yes/no：整串 `"yes" in out` 会把设备名、前半句
    的其它字段也算进去，而且一旦输出换语言就直接失效（见 _pactl 的注释）。
    认不出来宁可返回 None（上层显示「音量不可用」），也不能假装「没静音」——
    后者会让角标在真静音时消失，正是这次要修的那个现象。
    """
    out = _pactl("get-sink-mute", "@DEFAULT_SINK@")
    if not out:
        return None
    m = re.search(r"Mute\s*:\s*(yes|no)\b", out, re.IGNORECASE)
    if not m:
        return None
    return m.group(1).lower() == "yes"


def toggle_mute():
    """切换静音，返回切换后的状态；失败返回 None。"""
    out = _pactl("set-sink-mute", "@DEFAULT_SINK@", "toggle")
    if out is None:
        return None
    return muted()


def unmute():
    """解除静音。本来就没静音返回 False，音频服务不可用返回 None。

    音量键要用的：静音状态下按音量+/-，用户的意思一定是「我要听声音」，
    只在 0 的音量上加减是听不见的，属于看起来有反应、实际没用的操作。
    """
    state = muted()
    if state is None:
        return None
    if not state:
        return False
    if _pactl("set-sink-mute", "@DEFAULT_SINK@", "0") is None:
        return None
    return not bool(muted())


# ---------------------------------------------------------------- 持久化
def persist_path():
    """与历史实现共用同一个文件：$XDG_RUNTIME_DIR/fnos-tv-volume。

    PulseAudio 自己不记默认 sink 的音量，重启会话后会回到 100%。文件名不能改，
    改了等于把用户调好的音量丢掉一次。
    """
    return os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"),
                        "fnos-tv-volume")


def saved():
    """上次保存的音量；没有/坏了返回 None。"""
    try:
        with open(persist_path()) as fh:
            return max(0, min(100, int(fh.read().strip())))
    except (OSError, ValueError):
        return None


def save(value):
    try:
        with open(persist_path(), "w") as fh:
            fh.write(str(int(value)))
    except (OSError, TypeError, ValueError):
        pass


def restore():
    """启动时恢复上次的音量，返回恢复到的值（没恢复返回 None）。"""
    value = saved()
    if value is None:
        return None
    if not set_pct(value):
        return None
    return value


# ---------------------------------------------------------------- 一步操作
def step(delta):
    """把音量加/减 delta 个百分点（夹在 0-100），返回**新值**。

    返回 None 表示音频服务不可用或写入失败 —— 上层据此提示「音量不可用」，
    而不是静默什么都不发生（静默正是「按了没反应」最难查的形态）。

    边界（已经在 0 或 100）仍然返回当前值，**不写设备**：既能给用户反馈，
    又不会让 PulseAudio 起到 105%。
    """
    cur = pct()
    if cur is None:
        return None
    # 静音状态下按音量键，先解除静音再调：只改数字不解除，用户听到的还是
    # 一片安静，得到的反馈是「音量条在走，声音没变」。放在 step 里而不是
    # 各个调用方，是为了直播 / 原生播放器 / 手机遥控走同一条路时行为一致。
    if muted():
        _pactl("set-sink-mute", "@DEFAULT_SINK@", "0")
    try:
        new = max(0, min(100, cur + int(delta)))
    except (TypeError, ValueError):
        return None
    if new == cur:
        return cur
    if not set_pct(new):
        return None
    save(new)
    return new


# ---------------------------------------------------------------- 全局热键
# Xlib 的 GrabMode：0=Sync 1=Async。**只能用 Async**：任何一处 Sync 都会让整个
# 键盘卡在 X server 里等人回 XAllowEvents —— 那不是音量坏了，是整台电视没反应。
_GRAB_MODE_ASYNC = 1
# 抓「所有修饰键组合」：遥控器按音量时若 NumLock/CapsLock 亮着，修饰位不同，
# 只抓 NoModifier 会收不到。
_ANY_MODIFIER = 1 << 15
_TYPE_KEY_PRESS = 2

# XEvent 是 24 个 long 的联合体；XKeyEvent 里我们只需要 type 和 keycode，
# 但必须按真实布局声明，否则 keycode 的偏移会错（ctypes 负责对齐）。
_XEVENT_PAD = 24


class _XKeyEvent(ctypes.Structure):
    _fields_ = [("type", ctypes.c_int),
                ("serial", ctypes.c_ulong),
                ("send_event", ctypes.c_int),
                ("display", ctypes.c_void_p),
                ("window", ctypes.c_ulong),
                ("root", ctypes.c_ulong),
                ("subwindow", ctypes.c_ulong),
                ("time", ctypes.c_ulong),
                ("x", ctypes.c_int), ("y", ctypes.c_int),
                ("x_root", ctypes.c_int), ("y_root", ctypes.c_int),
                ("state", ctypes.c_uint),
                ("keycode", ctypes.c_uint),
                ("same_screen", ctypes.c_int)]


class _XEvent(ctypes.Union):
    _fields_ = [("type", ctypes.c_int),
                ("xkey", _XKeyEvent),
                ("pad", ctypes.c_long * _XEVENT_PAD)]


_X_ERROR_HANDLER = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)

_LIBS = {}


def _load_x11():
    """取 libX11（系统自带）。取不到返回 None —— 上层照常降级，不影响启动。"""
    if "x11" in _LIBS:
        return _LIBS["x11"]
    lib = None
    for name in ("libX11.so.6", "libX11.so"):
        try:
            lib = ctypes.CDLL(name)
            break
        except OSError:
            continue
    if lib is not None:
        lib.XOpenDisplay.restype = ctypes.c_void_p
        lib.XOpenDisplay.argtypes = [ctypes.c_char_p]
        lib.XCloseDisplay.argtypes = [ctypes.c_void_p]
        lib.XDefaultRootWindow.restype = ctypes.c_ulong
        lib.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        lib.XStringToKeysym.restype = ctypes.c_ulong
        lib.XStringToKeysym.argtypes = [ctypes.c_char_p]
        lib.XKeysymToKeycode.restype = ctypes.c_ubyte
        lib.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        lib.XGrabKey.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_uint,
                                 ctypes.c_ulong, ctypes.c_int,
                                 ctypes.c_int, ctypes.c_int]
        lib.XUngrabKey.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                   ctypes.c_uint, ctypes.c_ulong]
        lib.XPending.restype = ctypes.c_int
        lib.XPending.argtypes = [ctypes.c_void_p]
        lib.XNextEvent.argtypes = [ctypes.c_void_p, ctypes.POINTER(_XEvent)]
        lib.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.XSetErrorHandler.restype = ctypes.c_void_p
        lib.XSetErrorHandler.argtypes = [ctypes.c_void_p]
    _LIBS["x11"] = lib
    return lib


class Hotkeys:
    """在 root 窗口上独占几个键，把它们的 KeyPress 交回调用方。

    为什么是 root 窗口 + owner_events=False：这样**别的窗口的焦点状态完全不影响**
    收键。前台是网页、是全屏 mpv、是第三方 TV 应用，结果都一样。

    为什么自己接管 X 错误处理：XGrabKey 失败（别人已经抓了）走的是 X 协议错误，
    Xlib 的**默认错误处理直接 exit(1)** —— 不接管的话启动器会在启动时原地退出，
    而现场只留一行 "X Error of failed request: BadAccess"。

    只抓我们自己的那条 X 连接；Qt 用的是另一条，互不干扰。
    """

    def __init__(self):
        self._lib = None
        self._dpy = None
        self._codes = {}
        self._grabbed = False
        self._error = False
        self._handler = None

    # ---- 生命周期
    def grab(self):
        """抓键。成功返回 True；LCD 没有 / 抓不到返回 False（不是错误）。"""
        if self._grabbed:
            return True
        if not self._open():
            return False
        lib, dpy = self._lib, self._dpy
        self._error = False
        self._handler = _X_ERROR_HANDLER(self._on_error)
        lib.XSetErrorHandler(self._handler)
        root = lib.XDefaultRootWindow(dpy)
        codes = {}
        for keysym_name in (KEYSYM_UP, KEYSYM_DOWN, KEYSYM_MUTE):
            ks = lib.XStringToKeysym(keysym_name.encode())
            if not ks:
                continue                        # 这台机器的键表里没这个键
            code = lib.XKeysymToKeycode(dpy, ks)
            if not code:
                continue
            lib.XGrabKey(dpy, int(code), _ANY_MODIFIER, root,
                         False, _GRAB_MODE_ASYNC, _GRAB_MODE_ASYNC)
            codes[int(code)] = ACTIONS[keysym_name]
        lib.XSync(dpy, False)                   # 让协议错误立刻回调到 _on_error
        if self._error or not codes:
            # 一个都没抓成（典型：xbindkeys / 别的桌面已经占了）。全部撤掉，
            # 别留下半抓状态 —— 半抓是最难查的：有时灵有时不灵。
            self._codes = codes
            self.release()
            return False
        self._codes = codes
        self._grabbed = True
        return True

    def release(self):
        if self._lib is not None and self._dpy:
            root = self._lib.XDefaultRootWindow(self._dpy)
            for code in list(self._codes):
                self._lib.XUngrabKey(self._dpy, code, _ANY_MODIFIER, root)
            self._lib.XSync(self._dpy, False)
        self._codes = {}
        self._grabbed = False

    def grab_extra(self, keysym_name, action):
        """临时再抓一个键（不去动已经抓到的音量键）。

        返回键只在原生播放期间抓：播放器占着焦点时没人处理它，不抓就退不
        出去；播放一结束必须 ungrab，否则网页里的返回全被吞掉。
        """
        if not self._open():
            return False
        lib, dpy = self._lib, self._dpy
        try:
            ks = lib.XStringToKeysym(keysym_name.encode())
            if not ks:
                return False
            code = int(lib.XKeysymToKeycode(dpy, ks))
            if not code:
                return False
            self._error = False
            if self._handler is None:
                self._handler = _X_ERROR_HANDLER(self._on_error)
            lib.XSetErrorHandler(self._handler)
            root = lib.XDefaultRootWindow(dpy)
            lib.XGrabKey(dpy, code, _ANY_MODIFIER, root,
                         False, _GRAB_MODE_ASYNC, _GRAB_MODE_ASYNC)
            lib.XSync(dpy, False)
            if self._error:
                return False
        except Exception:
            return False
        self._codes[code] = action
        self._grabbed = True
        return True

    def ungrab_action(self, action):
        """放开某个动作对应的键（按动作名，不关心 keycode）。"""
        if self._lib is None or not self._dpy:
            return False
        root = self._lib.XDefaultRootWindow(self._dpy)
        removed = False
        for code in [c for c, a in self._codes.items() if a == action]:
            try:
                self._lib.XUngrabKey(self._dpy, code, _ANY_MODIFIER, root)
            except Exception:
                pass
            self._codes.pop(code, None)
            removed = True
        if removed:
            try:
                self._lib.XSync(self._dpy, False)
            except Exception:
                pass
        if not self._codes:
            self._grabbed = False
        return removed

    def close(self):
        self.release()
        if self._lib is not None and self._dpy:
            try:
                self._lib.XCloseDisplay(self._dpy)
            except Exception:
                pass
        self._dpy = None

    @property
    def grabbed(self):
        return self._grabbed

    def keycodes(self):
        """抓到的 keycode -> 动作（调试/测试用）。"""
        return dict(self._codes)

    # ---- 取事件
    def poll(self):
        """取走这一轮收到的动作，返回动作名列表（按住不放会连发多个）。

        必须由调用方用定时器周期性调用（Qt 的 QTimer 即可，120ms 够用）：
        抓来的事件躺在我们这条 X 连接的队列里，不取就会一直堆着。
        """
        if not self._grabbed or not self._dpy:
            return []
        out = []
        event = _XEvent()
        try:
            while self._lib.XPending(self._dpy) > 0:
                self._lib.XNextEvent(self._dpy, ctypes.byref(event))
                if event.type != _TYPE_KEY_PRESS:
                    continue                    # KeyRelease 不处理：连发已经够用
                action = self._codes.get(int(event.xkey.keycode))
                if action:
                    out.append(action)
        except Exception:
            return out
        return out

    # ---- 内部
    def _open(self):
        if self._dpy:
            return True
        if not (os.environ.get("DISPLAY") or "").strip():
            return False                        # 无 X（含 offscreen 测试）
        lib = _load_x11()
        if lib is None:
            return False
        dpy = lib.XOpenDisplay(None)
        if not dpy:
            return False
        self._lib = lib
        self._dpy = dpy
        return True

    def _on_error(self, _dpy, _err):
        self._error = True
        return 0                                # 0 = 已处理；绝不能让它 exit
