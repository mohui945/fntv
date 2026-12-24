# -*- coding: utf-8 -*-
"""直播的返回键必须按两次才退出（用户要求，与影视TV 播放页一致）。

改之前直播是「一次 back 直接退出」：遥控器上 back 太容易误触（想关侧栏、
想换台时手滑），一按就回桌面，正在看的频道得重新找回来。现在：

1. 第一次 back 只提示「再按一次退出直播」，不退出；
2. 2 秒内再按一次才真退出；
3. 超时（armed 被定时器清掉）后再按，仍然只是提示；
4. 浮层（频道列表/设置）打开时的 back 只关浮层，且**不算**确认过一次 ——
   否则「back → 左键开列表 → back 关列表 → back」连按就能绕过确认。

这里不实例化 LiveWindow（它会全屏弹窗、还要连后端），用桩对象绑真方法测状态机。
"""
import pytest

import live_native as L
from PyQt6.QtCore import Qt


class _Timer:
    """替代 QTimer：只记录被 start 了几次，超时由测试手动触发。"""

    def __init__(self):
        self.starts = 0

    def start(self, *_a):
        self.starts += 1

    def stop(self):
        pass


class _Mpv:
    def __init__(self):
        self.cmds = []

    def command(self, cmd):
        self.cmds.append(cmd)


class _Win:
    # 直接绑真方法：测的是 LiveWindow 里的实现，不是复制的一份逻辑
    ask_exit = L.LiveWindow.ask_exit
    toggle_pause = L.LiveWindow.toggle_pause
    _disarm_exit = L.LiveWindow._disarm_exit
    close_panels = L.LiveWindow.close_panels
    on_key = L.LiveWindow.on_key

    def __init__(self):
        self.mode = "play"
        self._exit_armed = False
        self._exit_armed_at = 0.0
        self._exit_timer = _Timer()
        self.toasts = []
        self.quits = 0
        self.list_panel = None
        self.settings_panel = None
        self.mpv = _Mpv()
        self._num = ""
        self._num_at = 0.0
        self._zapped = []

    def flash(self, text, ms=1600):
        self.toasts.append(text)

    def quit(self):
        self.quits += 1

    def setFocus(self):
        pass

    def zap(self, delta):
        self._zapped.append(delta)


def test_first_back_only_prompts():
    w = _Win()
    w.ask_exit()
    assert w.quits == 0, "第一次 back 不能退出"
    assert w.toasts == ["再按一次退出直播"], w.toasts
    assert w._exit_armed is True
    assert w._exit_timer.starts == 1, "第一次 back 要起 2 秒确认窗口"


def test_second_back_within_window_quits():
    w = _Win()
    w.ask_exit()
    w._exit_armed_at -= 0.3      # 越过 250ms 防抖窗口
    w.ask_exit()
    assert w.quits == 1
    assert w._exit_armed is False


def test_after_timeout_back_prompts_again():
    w = _Win()
    w.ask_exit()
    w._disarm_exit()           # 定时器超时 → armed 被清掉
    w.ask_exit()
    assert w.quits == 0, "确认窗口过期后不能退出，要重新提示"
    assert w.toasts == ["再按一次退出直播", "再按一次退出直播"]


def test_closing_panel_does_not_count_as_confirm():
    """back 关浮层 → 这次不算确认，回到播放态后仍需连按两次。"""
    w = _Win()
    w._exit_armed = True       # 模拟按过一次 back
    w.mode = "list"
    w.close_panels()
    assert w.mode == "play"
    assert w._exit_armed is False, "关浮层必须清掉确认态"
    w.ask_exit()
    assert w.quits == 0


def test_back_key_in_play_mode_goes_through_confirm():
    """接线检查：三种「返回」都必须走 ask_exit，不能直接 quit。

    Backspace 是这次真机调试才发现的缺口：遥控器发 XF86Back、调试/键盘发
    Escape 和 Backspace，只认前两个时按 Backspace 毫无反应。
    """
    for key in (Qt.Key.Key_Back, Qt.Key.Key_Escape, Qt.Key.Key_Backspace):
        w = _Win()
        w.on_key(key)
        assert w.quits == 0, "一次按键就退出说明接线还是旧的那条（key=%s）" % key
        assert w.toasts == ["再按一次退出直播"]
        w._exit_armed_at -= 0.3  # 越过 250ms 防抖窗口
        w.on_key(key)
        assert w.quits == 1


def test_back_keys_covers_remote_and_keyboard():
    assert Qt.Key.Key_Back in L.BACK_KEYS, "遥控器 XF86Back 必须认"
    assert Qt.Key.Key_Escape in L.BACK_KEYS
    assert Qt.Key.Key_Backspace in L.BACK_KEYS, "xdotool / USB 键盘发的就是它"


def test_other_keys_do_not_quit():
    """回归保护：不能让方向键/OK 也走进退出分支。"""
    w = _Win()
    for key in (Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Return):
        w.on_key(key)
    assert w.quits == 0
    assert w._zapped == [-1, 1], w._zapped
    assert w.mpv.cmds == [["cycle", "pause"]], w.mpv.cmds


def test_mpv_has_stop_and_reaps_process():
    """直播退出必须真的收 mpv：1.9.78 丢过 stop()，Qt 槽异常 abort 留下孤儿。"""

    class _Proc:
        def __init__(self):
            self.waited = 0
            self.killed = 0

        def wait(self, timeout=None):
            self.waited += 1
            return 0

        def terminate(self):
            pass

        def kill(self):
            self.killed += 1

    assert hasattr(L.Mpv, "stop"), "Mpv 必须提供 stop()"
    m = L.Mpv(1)
    p = _Proc()
    m.proc = p
    m.stop()
    assert m.proc is None
    assert p.waited >= 1, "stop 必须 wait 回收子进程"
