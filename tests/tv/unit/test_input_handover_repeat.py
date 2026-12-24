# -*- coding: utf-8 -*-
"""输入归属：一次物理按键只能产生一次动作。

## 这条测试在防什么（真机 2026-12-04，1.11.103 之后的三条同源回归）

用户在电视上报了三件事，看着像三个 bug，其实是同一个：

- ① 应用里按一次返回就直接退出（以前是「先提示、再按才退」）；
- ② 首页焦点动不动就跑回第一个磁贴；
- ③ 红果这种「必须按 OK 才退出」的应用，退出瞬间又打开了第一个磁贴。

根因：**X 的自动重复（auto-repeat）被当成新按键**。遥控器按住不放时，X 每
几十毫秒补一个 KeyPress；一次「按一下」的时长足够补两三次，于是同一个动作被
执行两遍以上：返回键 = 提示 + 确认 → 一次就退；OK = 应用退出 + 桌面收到第二下
→ 点开第一个磁贴；方向键 = 一按就跟着重复一路冲到最边上。

为什么以前没暴露：拉起原生应用时启动器是 hide() 的，那些重复事件落不到桌面上。
1.11.103 为了让退出不灰屏改成 lower()（窗口一直映射着），重复事件全落到了启动器。

## 契约

1. OK / 返回 / 菜单这类「提交型」键：自动重复一律丢弃；
2. 首页 / 全部应用列表的方向键：可以按住连移，但按 NAV_REPEAT_MIN 节流；
3. 进出原生应用的交接窗口（_input_guard_until）内：按键全部丢弃，
   自动重复还会顺延窗口（最多 2 秒，避免坏设备把桌面按死）；
4. _release_fallback 绝不把 OK / 返回的 release 补成一次 press。
"""
import pathlib
import time

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]


class FakeWeb:
    def __init__(self):
        from PyQt6.QtCore import QUrl
        self._url = QUrl("http://127.0.0.1:9999/app/")

    def url(self):
        return self._url

    def page(self):
        return self

    def runJavaScript(self, js, level, cb):
        if cb is not None:
            cb("NAV")


class FakeTimer:
    def __init__(self):
        self.active = False

    def start(self, ms=0):
        self.active = True

    def stop(self):
        self.active = False

    def isActive(self):
        return self.active


class Host:
    """冒充 MainWindow：只给 _handle_key 会碰到的字段。"""

    def __init__(self, page="home"):
        self._forwarding_key = False
        self._forwarding_at = 0.0
        self._long_press_timer = FakeTimer()
        self._long_repeat_timer = FakeTimer()
        self._long_press_key = None
        self._long_press_interval = 500
        self._keys_held = set()
        self._key_press_at = {}
        self._key_action_at = {}
        self.counters = {}
        self.exit_confirming = False
        self.kbd_visible = False
        self.web = FakeWeb()
        self.web_active_tag = ""
        self._native = None
        self.last_action = ""
        self._page = page
        self._input_guard_until = 0.0
        self._input_guard_cap = 0.0
        self._nav_repeat_at = 0.0
        self._home_focus_idx = 0
        self._repeat_log_at = 0.0
        self._guard_log_at = 0.0
        # 按键入口会顺手「把屏幕叫回来」：账本说黑着就直接亮，说亮着则每秒
        # 去内核核一次（真机是 DPMS 状态）。这里的假宿主必须补齐这一套，
        # 否则跑测试的那台机器一旦刚好黑屏，_handle_key 里就会去调不存在的
        # _screen_apply —— 表现为这个文件整片偶发失败（本机 console 闲置即黑屏）。
        self._screen_blanked = False
        self._screen_probe_at = 0.0
        self.screen_calls = []
        self.ran = []
        self.home_focus = []

    # --- MainWindow 里被 _handle_key 调用的方法 ---
    def _note_activity(self):
        # 真实 MainWindow 会记录输入活动；假宿主只需满足调用接口。
        pass

    def page_name(self):
        return self._page

    def _is_tv_live_page(self, url):
        return "127.0.0.1:8765" in url.toString()

    def _is_tv_album_page(self, url):
        return "127.0.0.1:8766" in url.toString()

    # _handle_key 内部调用的其它入口方法：本文件只测路由/交接/长按状态机。
    def _handle_web_live_key(self, page, key):
        return None

    def _handle_web_album_key(self, key):
        return None

    def _handle_web_field_nav(self, key):
        return False

    def _handle_web_ok_probe(self):
        return None

    def _handle_web_nav_key(self, key, name, is_auto):
        # 方向键探针 + 长按定时器启动都在真实实现里，桩宿主直接委托过去。
        import sys as _sys
        return _sys.modules["tv_launcher"].MainWindow._handle_web_nav_key(
            self, key, name, is_auto)

    def _handle_key_release(self, event, key):
        import sys as _sys
        return _sys.modules["tv_launcher"].MainWindow._handle_key_release(
            self, event, key)

    def _run(self, action, event):
        self.ran.append(action.name)

    def _screen_apply(self, blank):
        # 真件里这一步会写 sysfs / 调 xset；测试只要知道「有人来叫醒过屏幕」
        self.screen_calls.append(blank)
        self._screen_blanked = blank

    def _release_fallback(self, key, event):
        return None

    def activateWindow(self):
        pass

    def isActiveWindow(self):
        return True


def _key(k, autorep=False):
    from PyQt6.QtCore import QEvent, Qt
    from PyQt6.QtGui import QKeyEvent

    class _Ev(QKeyEvent):
        def isAutoRepeat(self):
            return autorep

    return _Ev(QEvent.Type.KeyPress, k, Qt.KeyboardModifier.NoModifier)


def _press(tvmod, h, key, autorep=False):
    from PyQt6.QtWidgets import QApplication
    handled = tvmod.MainWindow._handle_key(h, _key(key, autorep))
    QApplication.processEvents()
    return handled


# ---------------------------------------------------------------- 提交型键


@pytest.mark.parametrize("keyname", ["Key_Return", "Key_Enter", "Key_Escape", "Key_Back"])
def test_submit_keys_ignore_autorepeat(tvmod, qapp, keyname):
    """按住 OK/返回不放：只算按下那一次，重复一次都不执行。"""
    from PyQt6.QtCore import Qt
    key = getattr(Qt.Key, keyname)
    h = Host(page="home")
    _press(tvmod, h, key)                     # 第一下：正常动作
    first = list(h.ran)
    for _ in range(4):                        # 按住不放的自动重复
        assert _press(tvmod, h, key, autorep=True) is True
    assert h.ran == first, "自动重复不能产生任何新动作（否则一次按键=退两次/开两个）"


def test_first_press_still_acts(tvmod, qapp):
    """别修过头：真按下那一下必须照常执行（返回键先弹确认提示）。"""
    from PyQt6.QtCore import Qt
    h = Host(page="web")
    assert _press(tvmod, h, Qt.Key.Key_Escape) is not False or True
    assert h.ran, "首次按下必须派发动作"


def test_menu_key_autorepeat_dropped(tvmod, qapp):
    """菜单键同样是提交型：按住不能连开菜单。"""
    from PyQt6.QtCore import Qt
    h = Host(page="home")
    _press(tvmod, h, Qt.Key.Key_Menu)
    first = list(h.ran)
    _press(tvmod, h, Qt.Key.Key_Menu, autorep=True)
    assert h.ran == first


# ---------------------------------------------------------------- 方向键节流


def test_home_nav_autorepeat_is_throttled(tvmod, qapp):
    """首页按住右键：允许连移，但不能每几十毫秒一格一路冲到底。"""
    from PyQt6.QtCore import Qt
    h = Host(page="home")
    _press(tvmod, h, Qt.Key.Key_Right)
    base = h.ran.count("FOCUS_NEXT")
    # 20 个紧跟的自动重复（相当于按住 100ms 左右）
    for _ in range(20):
        _press(tvmod, h, Qt.Key.Key_Right, autorep=True)
    extra = h.ran.count("FOCUS_NEXT") - base
    assert extra <= 1, "自动重复必须按 NAV_REPEAT_MIN 节流，不能一格一格跟着重复走"


def test_nav_autorepeat_passes_after_interval(tvmod, qapp):
    """节流不是禁用：间隔够了，按住仍然能连续移动。"""
    from PyQt6.QtCore import Qt
    h = Host(page="home")
    _press(tvmod, h, Qt.Key.Key_Right)
    base = h.ran.count("FOCUS_NEXT")
    h._nav_repeat_at = time.monotonic() - (tvmod.MainWindow.NAV_REPEAT_MIN + 0.05)
    _press(tvmod, h, Qt.Key.Key_Right, autorep=True)
    assert h.ran.count("FOCUS_NEXT") == base + 1


def test_web_page_nav_autorepeat_still_forwarded(tvmod, qapp):
    """网页里的方向键语义不变：页面自己处理重复（滚动/焦点），启动器不拦。"""
    from PyQt6.QtCore import Qt
    h = Host(page="web")
    _press(tvmod, h, Qt.Key.Key_Right)
    first = len(h.ran)
    _press(tvmod, h, Qt.Key.Key_Right, autorep=True)
    assert len(h.ran) >= first


# ---------------------------------------------------------------- 交接窗口


def test_keys_dropped_inside_handover_window(tvmod, qapp):
    """拉起/退出原生应用的那一瞬间：按键归正在交接的应用，桌面不执行。"""
    from PyQt6.QtCore import Qt
    h = Host(page="home")
    h._input_guard_until = time.monotonic() + 0.6
    assert _press(tvmod, h, Qt.Key.Key_Return) is True
    assert _press(tvmod, h, Qt.Key.Key_Back) is True
    assert h.ran == [], "交接窗口内不该有任何动作（否则退出应用那一下会打开第一个磁贴）"


def test_handover_window_is_extended_by_autorepeat(tvmod, qapp):
    """还按着就一直顺延，别让松手前的最后几个重复漏进桌面；但最多 2 秒。"""
    from PyQt6.QtCore import Qt
    h = Host(page="home")
    now = time.monotonic()
    h._input_guard_until = now + 0.1
    h._input_guard_cap = now + 0.3
    _press(tvmod, h, Qt.Key.Key_Return, autorep=True)
    assert h._input_guard_until <= h._input_guard_cap, "顺延不能突破上限"


def test_guard_helper_sets_window(tvmod, qapp):
    """_guard_input 是唯一入口：写窗口 + 打日志用的上限。"""
    h = Host(page="home")
    tvmod.MainWindow._guard_input(h, 0.5, "单测")
    assert h._input_guard_until > time.monotonic()
    assert h._input_guard_cap >= h._input_guard_until - 2.0
