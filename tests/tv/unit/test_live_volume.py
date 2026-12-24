# -*- coding: utf-8 -*-
"""直播里的音量键必须真的改音量（用户报「直播。音量加减怎么又失效了」）。

根因不是 pactl 坏了，是这一下按键被吞了两遍：

1. `LiveWindow.eventFilter` 对**所有** KeyPress 返回 True（吃掉，不留后手）；
2. `on_key` 里音量分支写的是裸 `return`，注释说「由启动器统一处理」—— 可直播
   是独立进程，它在前台时启动器的 eventFilter 收不到任何按键。

现在分两层：
- **主路径**：启动器在 X root 上会话级抓走音量键（tv_volume.Hotkeys），直播进程
  根本收不到 —— 那部分在 test_tv_volume.py 里测；
- **兜底**：万一启动器没抓到，直播自己调 tv_volume.step()（不许再自己写 pactl，
  「各写一遍」的下场历史已经证明过三次）。

这里测兜底层，以及几条「不许再退回老路」的契约。
"""
import types

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

import live_native as L


class _Mpv:
    def __init__(self):
        self.cmds = []

    def command(self, cmd):
        self.cmds.append(cmd)

    def stop(self):
        pass


class _Panel:
    """只记录「被挪过几格」——音量键不该碰它。"""

    def __init__(self):
        self.moves = []

    def move_sel(self, n):
        self.moves.append(n)

    def jump_to(self, i):
        pass

    def commit(self):
        pass


class _Win:
    # 直接绑真方法：测的是 LiveWindow 里的实现，不是复制的一份逻辑
    on_key = L.LiveWindow.on_key
    volume = L.LiveWindow.volume

    def __init__(self, mode="play"):
        self.mode = mode
        self.toasts = []
        self.zapped = []
        self.mpv = _Mpv()
        self.list_panel = _Panel()
        self.settings_panel = None
        self._num = ""
        self._num_at = 0.0
        self.channels = []
        self.index = 0

    def flash(self, text, ms=1600, **kw):
        self.toasts.append(text)

    def zap(self, delta):
        self.zapped.append(delta)

    def open_list(self):
        self.mode = "list"

    def open_settings(self):
        self.mode = "settings"

    def close_panels(self):
        self.mode = "play"

    def toggle_pause(self):
        self.mpv.command(["cycle", "pause"])

    def ask_exit(self):
        pass


@pytest.fixture()
def vol(monkeypatch):
    """把共享实现的 step() 换成记录器（真实 pactl 逻辑在 test_tv_volume.py 里测）。"""
    st = types.SimpleNamespace(level=40, calls=[], fail=False)

    def _step(delta):
        st.calls.append(delta)
        if st.fail:
            return None
        st.level = max(0, min(100, st.level + delta))
        return st.level

    monkeypatch.setattr(L.tv_volume, "step", _step)
    return st


def test_volume_up_moves_system_mixer(vol):
    win = _Win()
    win.on_key(Qt.Key.Key_VolumeUp)
    assert vol.calls == [L.VOLUME_STEP]
    assert win.toasts[-1] == "音量: 45%"
    # 音量键绝不能同时触发换台/开侧栏
    assert win.zapped == []
    assert win.mode == "play"


def test_volume_down_moves_system_mixer(vol):
    win = _Win()
    win.on_key(Qt.Key.Key_VolumeDown)
    assert vol.calls == [-L.VOLUME_STEP]
    assert win.toasts[-1] == "音量: 35%"


def test_volume_at_max_still_gives_feedback(vol):
    """100% 再按一下：设备不动，但必须显示当前音量。

    刚修好的病就是「按了没反应」，边界不能留死角。
    """
    vol.level = 100
    win = _Win()
    win.on_key(Qt.Key.Key_VolumeUp)
    assert win.toasts[-1] == "音量: 100%"


def test_volume_at_zero_still_gives_feedback(vol):
    vol.level = 0
    win = _Win()
    win.on_key(Qt.Key.Key_VolumeDown)
    assert win.toasts[-1] == "音量: 0%"


def test_volume_works_while_channel_list_is_open(vol):
    """浮层开着时音量也要生效，但不能把列表选中项挪走（那是上下键的活）。"""
    win = _Win(mode="list")
    win.on_key(Qt.Key.Key_VolumeUp)
    assert vol.calls == [L.VOLUME_STEP]
    assert win.list_panel.moves == []
    assert win.mode == "list"          # 也没被顺手关掉


def test_volume_failure_is_reported_not_silent(monkeypatch):
    """音频服务没起来：给提示，绝不静默、绝不抛异常。"""
    monkeypatch.setattr(L.tv_volume, "step", lambda delta: None)
    win = _Win()
    win.on_key(Qt.Key.Key_VolumeUp)
    assert "不可用" in win.toasts[-1]


def test_volume_survives_missing_shared_module(monkeypatch):
    """部署只拷了直播、漏了 tv_volume.py：直播照常能看，按键给提示而不是崩。

    这是真实可能的故障（两个部署位置），所以单独钉一条。
    """
    monkeypatch.setattr(L, "tv_volume", None)
    win = _Win()
    win.on_key(Qt.Key.Key_VolumeUp)
    assert "不可用" in win.toasts[-1]


def test_volume_branch_precedes_mode_routing():
    """源码契约：音量分支必须在 mode 判定之前 return。

    历史病历：这条分支本来就有，但只是在最前面 `return`（什么也不做），注释写着
    「由启动器统一处理」。挪到 mode 分支之后同样会坏 —— 列表打开时音量键先被
    `self.mode == "list"` 吃掉。
    """
    import inspect
    body = inspect.getsource(L.LiveWindow.on_key)
    i_vol = body.index("Key_VolumeUp")
    i_mode = body.index('self.mode == "list"')
    assert i_vol < i_mode
    assert "self.volume(" in body[i_vol:i_mode]
    assert L.VOLUME_STEP == 5


def test_live_does_not_reimplement_pactl():
    """直播里不许再出现自己的 pactl 调用 —— 音量只有 tv_volume 一份实现。

    防的是「好心人」重构时把它抄回来：抄回来的那一刻两处又开始漂移，
    用户看到的还是「音量又不好使了」。
    """
    import inspect
    src = inspect.getsource(L)
    assert "set-sink-volume" not in src
    assert "get-sink-volume" not in src


# ---------------------------------------------------------------- 原生播放回退
def test_native_handle_key_unknown_key_is_not_fatal():
    """`handle_key` 曾用不存在的 Key_AudioVolume* 枚举，按任意其它键就抛
    AttributeError —— 而 eventFilter 里未捕获的异常会走 qFatal，整个启动器没了。"""
    import native_player as NP

    class _NV:
        handle_key = NP.NativePlayer.handle_key
        _fallback_volume = NP.NativePlayer._fallback_volume

        def __init__(self):
            self.cmds = []
            self.win = types.SimpleNamespace(
                _volume_up=lambda: self.cmds.append("up"),
                _volume_down=lambda: self.cmds.append("down"),
                _volume_mute_toggle=lambda: self.cmds.append("mute"))

        def command(self, argv):
            self.cmds.append(argv)

        def stop(self):
            self.cmds.append("stop")

    obj = _NV()
    assert obj.handle_key(Qt.Key.Key_Menu) is False       # 不再抛异常
    obj.handle_key(Qt.Key.Key_VolumeUp)                   # 抓取失败时回退系统混音
    obj.handle_key(Qt.Key.Key_VolumeDown)
    obj.handle_key(Qt.Key.Key_VolumeMute)
    assert obj.cmds == ["up", "down", "mute"]


def test_native_player_has_no_dead_xlib_grab():
    """python-xlib 抓键那套已经删掉：真机没装 python-xlib，它从来没生效过。

    留着比删掉更坏 —— 注释会继续承诺「播放时由启动器在 X 层抓取」，下一个人又
    会据此写出一条没人执行的路径。
    """
    import inspect
    import native_player as NP
    src = inspect.getsource(NP)
    assert "_grab_volume_keys" not in src
    assert "_drain_x_events" not in src


def test_qapp_alive(qapp):
    """防止 offscreen QApplication 在别的测试里被回收（Qt 枚举要用）。"""
    assert QApplication.instance() is not None
