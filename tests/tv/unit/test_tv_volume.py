# -*- coding: utf-8 -*-
"""tv_volume：音量的唯一实现 + 会话级音量键抓取。

为什么值得这么多测试：音量在这套桌面里坏了四次，每次都是「某条路径没人负责」
或者「同一件事写了两遍然后漂移」。这里把两件事钉死：

1. pactl 的读/写/夹取/持久化只有这一份（别处再写就是重复实现）；
2. 抓键用 **ctypes + libX11**，且**必须**用 GrabModeAsync、**必须**接管 X 错误处理
   —— 前者搞错会把整个键盘卡死，后者搞错会让启动器在抓键失败时原地 exit(1)。
   这两条都是「一旦错了，电视就没法用」的级别，所以用源码契约额外锁一道。
"""
import builtins
import inspect
import types

import pytest

import tv_volume as V


# ---------------------------------------------------------------- pactl 层
class _Proc:
    def __init__(self, stdout="", returncode=0):
        self.stdout = stdout
        self.returncode = returncode


@pytest.fixture()
def fake_pactl(monkeypatch):
    """替换 _pactl：calls 记录每次调用，state 模拟混音器状态。"""
    st = types.SimpleNamespace(calls=[], level=40, muted=False, broken=False)

    def _pactl(*args):
        st.calls.append(args)
        if st.broken:
            return None
        if args[0] == "get-sink-volume":
            return ("Volume: front-left: 26213 /  %d%% / -23.88 dB,   "
                    "front-right: 26213 /  %d%% / -23.88 dB\n"
                    "        balance 0.00\n" % (st.level, st.level))
        if args[0] == "set-sink-volume":
            st.level = int(args[-1].rstrip("%"))
            return ""
        if args[0] == "get-sink-mute":
            return "Mute: %s\n" % ("yes" if st.muted else "no")
        if args[0] == "set-sink-mute":
            st.muted = not st.muted
            return ""
        return ""

    monkeypatch.setattr(V, "_pactl", _pactl)
    return st


@pytest.fixture()
def no_persist(tmp_path, monkeypatch):
    """持久化文件指到 tmp：不然会写进真的 $XDG_RUNTIME_DIR。"""
    path = tmp_path / "fnos-tv-volume"
    monkeypatch.setattr(V, "persist_path", lambda: str(path))
    return path


def test_pct_parses_first_percent(fake_pactl):
    assert V.pct() == 40


def test_pct_is_none_when_audio_server_is_gone(fake_pactl):
    fake_pactl.broken = True
    assert V.pct() is None
    assert V.available() is False


def test_set_pct_writes_absolute_value(fake_pactl):
    """必须写绝对量：`+5%` 会被 PulseAudio 一路加到 153%，真机上是爆音。"""
    assert V.set_pct(45) is True
    assert fake_pactl.calls[-1] == ("set-sink-volume", "@DEFAULT_SINK@", "45%")


def test_set_pct_clamps():
    """越界值夹到 0-100，不给设备留 153% 的机会。"""
    with pytest.MonkeyPatch.context() as mp:
        seen = []
        mp.setattr(V, "_pactl", lambda *a: seen.append(a) or "")
        V.set_pct(180)
        V.set_pct(-20)
    assert [c[-1] for c in seen] == ["100%", "0%"]


def test_step_moves_and_persists(fake_pactl, no_persist):
    assert V.step(5) == 45
    assert no_persist.read_text() == "45"


def test_step_at_max_does_not_touch_device(fake_pactl, no_persist):
    """到 100% 再按一下：返回当前值给 OSD 用，但不写设备。"""
    fake_pactl.level = 100
    before = len(fake_pactl.calls)
    assert V.step(5) == 100
    assert [c for c in fake_pactl.calls[before:] if c[0] == "set-sink-volume"] == []


def test_step_at_zero_does_not_touch_device(fake_pactl, no_persist):
    fake_pactl.level = 0
    before = len(fake_pactl.calls)
    assert V.step(-5) == 0
    assert [c for c in fake_pactl.calls[before:] if c[0] == "set-sink-volume"] == []


def test_step_returns_none_when_write_fails(fake_pactl, no_persist):
    """写不进去就返回 None —— 上层据此提示「音量不可用」，不能假装成功。"""
    def _pactl(*args):
        if args[0] == "get-sink-volume":
            return "Volume: front-left: 0 /  40% / -23.88 dB\n"
        return None
    V._pactl, old = _pactl, V._pactl
    try:
        assert V.step(5) is None
    finally:
        V._pactl = old


def test_pactl_pins_c_locale(monkeypatch):
    """pactl 的输出会被本地化：中文系统上给的是 "Mute: 否"。

    钉死 LC_ALL=C 才是源头解决 —— 不然任何 `"yes" in out` 都恒为 False，
    真机表现就是「按了静音，屏幕上写取消静音、声音也确实没了」。
    """
    seen = {}

    def _run(cmd, **kw):
        seen.update(kw)
        return types.SimpleNamespace(returncode=0, stdout="Mute: no\n")

    monkeypatch.setattr(V.subprocess, "run", _run)
    assert V.muted() is False
    assert seen["env"]["LC_ALL"] == "C"
    assert seen["env"]["LANG"] == "C"


def test_muted_returns_none_when_value_is_unreadable(monkeypatch):
    """万一仍然拿到本地化值：说「读不到」，绝不能假装「没静音」。

    假装没静音 = 静音角标在真静音时消失，正是这次要修的现象。
    """
    monkeypatch.setattr(V, "_pactl", lambda *a: "Mute: 否\n")
    assert V.muted() is None


def test_muted_reads_only_the_value(fake_pactl):
    fake_pactl.muted = True
    assert V.muted() is True
    fake_pactl.muted = False
    assert V.muted() is False


def test_volume_step_clears_mute(fake_pactl, no_persist):
    """静音时按音量键必须先解静音：只改数字，用户听到的还是安静。"""
    fake_pactl.muted = True
    assert V.step(5) == 45
    assert fake_pactl.muted is False
    assert no_persist.read_text() == "45"


def test_unmute_clears_and_reports(fake_pactl):
    fake_pactl.muted = True
    assert V.unmute() is True
    assert fake_pactl.muted is False


def test_unmute_is_noop_when_already_audible(fake_pactl):
    before = len(fake_pactl.calls)
    assert V.unmute() is False
    assert [c for c in fake_pactl.calls[before:] if c[0] == "set-sink-mute"] == []


def test_restore_round_trip(fake_pactl, no_persist):
    V.save(35)
    fake_pactl.level = 100
    assert V.restore() == 35
    assert fake_pactl.level == 35


def test_persist_path_is_the_historic_one(monkeypatch):
    """文件名不能改：改了等于把用户调好的音量丢掉一次。"""
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/1000")
    assert V.persist_path() == "/run/user/1000/fnos-tv-volume"


def test_save_survives_unwritable_path(monkeypatch):
    """持久化失败不许影响调音量。"""
    monkeypatch.setattr(V, "persist_path", lambda: "/proc/no-such-dir/x")
    V.save(50)          # 不抛异常即通过


# ---------------------------------------------------------------- 抓键层
KS = {"XF86AudioRaiseVolume": 0x1008FF13,
      "XF86AudioLowerVolume": 0x1008FF11,
      "XF86AudioMute": 0x1008FF12}


class _FakeX11:
    """最小 libX11 替身：只实现 Hotkeys 用到的那几个入口。

    用真 ctypes 结构（_XEvent）收事件，event 是 byref 进来的 CArgObject，
    通过 ptr._obj 拿到原对象写字段 —— 这样连字段偏移都一起测到了。
    """

    def __init__(self, codes=(65, 68, 69), fail=False, zero_for=()):
        self._code_by_keysym = {}
        for name, code in zip(KS, codes):
            self._code_by_keysym[KS[name]] = 0 if name in zero_for else code
        self.fail = fail
        self.grabbed = []
        self.ungrabbed = []
        self.handler = None
        self.events = []
        self.display_closed = False
        self.synced = 0

    # -- Display
    def XOpenDisplay(self, name):
        return 1

    def XCloseDisplay(self, dpy):
        self.display_closed = True

    def XDefaultRootWindow(self, dpy):
        return 42

    def XStringToKeysym(self, name):
        return KS.get(name.decode() if isinstance(name, bytes) else name, 0)

    def XKeysymToKeycode(self, dpy, keysym):
        return self._code_by_keysym.get(keysym, 0)

    def XGrabKey(self, dpy, code, mods, root, owner, pointer_mode, keyboard_mode):
        self.grabbed.append(types.SimpleNamespace(
            code=code, mods=mods, root=root, owner=owner,
            pointer_mode=pointer_mode, keyboard_mode=keyboard_mode))

    def XUngrabKey(self, dpy, code, mods, root):
        self.ungrabbed.append(code)

    def XSetErrorHandler(self, handler):
        self.handler = handler

    def XSync(self, dpy, discard):
        self.synced += 1
        if self.fail and self.handler is not None:
            self.handler(None, None)        # 模拟 BadAccess 落到错误回调

    def XPending(self, dpy):
        return len(self.events)

    def XNextEvent(self, dpy, ptr):
        code, etype = self.events.pop(0)
        event = ptr._obj
        event.type = etype
        event.xkey.keycode = code


@pytest.fixture()
def fake_x(monkeypatch):
    def _install(fake):
        monkeypatch.setenv("DISPLAY", ":0")
        monkeypatch.setitem(V._LIBS, "x11", fake)
        return fake
    return _install


def test_grab_binds_three_volume_keys(fake_x):
    fake = fake_x(_FakeX11())
    hot = V.Hotkeys()
    assert hot.grab() is True
    assert hot.grabbed is True
    assert sorted(hot.keycodes().values()) == ["VOLUME_DOWN", "VOLUME_MUTE",
                                               "VOLUME_UP"]
    # 三个键都用 root + AnyModifier + owner_events=False：
    # 这样前台是谁、小键盘灯亮不亮都不影响收键
    assert {g.root for g in fake.grabbed} == {42}
    assert {g.mods for g in fake.grabbed} == {V._ANY_MODIFIER}
    assert {g.owner for g in fake.grabbed} == {False}


def test_grab_failure_returns_false_instead_of_killing_process(fake_x):
    """别人已经占了这几个键（BadAccess）：返回 False，**绝不能退出进程**。

    Xlib 的默认错误处理是 exit(1) —— 不接管的话启动器会在启动时就没了，
    现场只留一行 "X Error of failed request: BadAccess"。
    """
    fake = fake_x(_FakeX11(fail=True))
    hot = V.Hotkeys()
    assert hot.grab() is False
    assert hot.grabbed is False
    # 抓失败要把已抓的撤干净：半抓状态最难查（有时灵有时不灵）
    assert sorted(fake.ungrabbed) == [65, 68, 69]
    assert hot.keycodes() == {}


def test_grab_skips_unknown_keysyms(fake_x):
    """键表里没有某个 keysym 时跳过它，其余照抓。"""
    fake_x(_FakeX11(zero_for=("XF86AudioMute",)))
    hot = V.Hotkeys()
    assert hot.grab() is True
    assert "VOLUME_MUTE" not in hot.keycodes().values()
    assert len(hot.keycodes()) == 2


def test_poll_translates_keypresses(fake_x):
    fake = fake_x(_FakeX11())
    fake.events = [(65, 2), (68, 2), (65, 3), (999, 2), (69, 2)]
    hot = V.Hotkeys()
    hot.grab()
    assert hot.poll() == ["VOLUME_UP", "VOLUME_DOWN", "VOLUME_MUTE"]


def test_poll_is_empty_when_not_grabbed(fake_x):
    fake_x(_FakeX11())
    hot = V.Hotkeys()
    assert hot.poll() == []


def test_grab_without_display_is_not_an_error(monkeypatch):
    """没有 DISPLAY（offscreen 测试、纯服务端场景）：直接说抓不了，不炸。"""
    monkeypatch.delenv("DISPLAY", raising=False)
    assert V.Hotkeys().grab() is False


def test_release_unbinds_everything(fake_x):
    fake = fake_x(_FakeX11())
    hot = V.Hotkeys()
    hot.grab()
    hot.release()
    assert sorted(fake.ungrabbed) == [65, 68, 69]
    assert hot.grabbed is False


def test_close_releases_and_closes_display(fake_x):
    fake = fake_x(_FakeX11())
    hot = V.Hotkeys()
    hot.grab()
    hot.close()
    assert fake.display_closed is True
    assert hot.grabbed is False


# ---------------------------------------------------------------- 源码契约
def test_grab_uses_async_modes_only():
    """**硬要求**：两种 grab_mode 都必须是 Async。

    任何一处用 GrabModeSync，整个键盘就会卡在 X server 里等人回 XAllowEvents ——
    那不是音量坏了，是整台电视没反应。真机上没有第二台机器可调试。
    """
    src = inspect.getsource(V.Hotkeys.grab)
    assert "_GRAB_MODE_ASYNC, _GRAB_MODE_ASYNC" in src
    assert "GrabModeSync" not in src
    assert V._GRAB_MODE_ASYNC == 1


def test_error_handler_installed_before_grabbing():
    """必须先接管错误处理再抓键（顺序反了就等于没接管）。"""
    src = inspect.getsource(V.Hotkeys.grab)
    assert src.index("XSetErrorHandler") < src.index("XGrabKey")


def test_error_handler_never_returns_nonzero():
    """回调返回 0 = 已处理；返回非 0 会让 Xlib 继续走默认处理（= exit）。"""
    hot = V.Hotkeys()
    assert hot._on_error(None, None) == 0
    assert hot._error is True
