"""左右键长按 seek：自动重复不能重启长按定时器（否则快进/快退永不触发）。

真机现象（审查 #28）：
- Qt 按住方向键会每 ~50ms 发一次 KeyPress（isAutoRepeat()=True）；
- 旧代码在每次 KeyPress 上无条件 `_long_press_timer.start(500)`，
  单发定时器被无限推迟，500ms 长按判定永远到不了 → 长按 seek 从不触发；
- 同一路径还会每个自动重复都再派发一次 NAV，长按变成「连跳好几格」。

这里不建真窗口：只把 eventFilter 需要的属性挂到一个宿主对象上，
直接调用 MainWindow.eventFilter 这个真实实现。
"""
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]


@pytest.fixture(autouse=True)
def _isolate_screen_state(tvmod, monkeypatch):
    """本文件不读真机硬件：screen_blanked_now() 读 sysfs 的 DPMS 状态，
    测试机电视待机（DPMS Off）时会走进 _handle_key 的唤屏分支，
    而 Host 桩没有 _screen_apply → 整片长按用例 AttributeError。
    屏幕亮灭是被测逻辑之外的环境量，这里固定为「亮着」。
    （只在本文件生效：test_screen_blank 要测的就是真实探测函数。）"""
    monkeypatch.setattr(tvmod, "screen_blanked_now", lambda: False)


class FakeWeb:
    def __init__(self, url, defer=False):
        from PyQt6.QtCore import QUrl
        self._url = QUrl(url)
        self.js_calls = []
        self.defer = defer
        self.pending = []

    def url(self):
        return self._url

    def page(self):
        return self

    def runJavaScript(self, js, level, cb):
        """同步回调 'NAV'：真机是异步的，但页面里没有输入框时结果就是 'NAV'，
        同步回调只是把「异步」换成「同一轮事件循环内」，不影响被测逻辑。

        defer=True 时把回调整下来，由测试手动触发 —— 用来复现「探针回调晚于
        KeyRelease 到达」的真机时序。
        """
        self.js_calls.append(js)
        if cb is None:
            return
        if self.defer:
            self.pending.append(cb)
        else:
            cb("NAV")

    def fire_pending(self, result="NAV"):
        cbs, self.pending = self.pending, []
        for cb in cbs:
            cb(result)


class FakeTimer:
    """只实现 eventFilter 用到的那几个方法，用来数 start() 次数。"""

    def __init__(self):
        self.starts = []
        self.active = False

    def start(self, ms=0):
        self.starts.append(ms)
        self.active = True

    def stop(self):
        self.active = False

    def isActive(self):
        return self.active


class Host:
    """冒充 MainWindow：只提供 eventFilter 会碰到的字段。"""

    def __init__(self, url="http://127.0.0.1:9999/app/", page="web", kbd=False,
                 defer_probe=False):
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
        self.kbd_visible = kbd
        self.web = FakeWeb(url, defer=defer_probe)
        self.web_active_tag = ""
        self._native = None
        self.last_action = ""
        self._page = page
        self.ran = []

    # --- MainWindow 里被 filter 调用的方法 ---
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
        self.ran.append(action)

    def _release_fallback(self, key, event):
        """真实实现负责「press 丢了」的补发，与本文件被测的长按状态无关，
        这里留空以免测试里再触发一次导航。"""
        return None

    def activateWindow(self):
        pass


def _key(k, autorep):
    """构造 KeyPress；autorep=True 时模拟「按住不放」的自动重复。

    PyQt6 没有 setAutoRepeat()，真机的自动重复标志由平台插件在构造时置位。
    这里用子类覆写 isAutoRepeat()——_handle_key 读的就是这个方法，
    等价于真机行为。
    """
    from PyQt6.QtCore import QEvent, Qt
    from PyQt6.QtGui import QKeyEvent

    class _Ev(QKeyEvent):
        def isAutoRepeat(self):
            return autorep

    return _Ev(QEvent.Type.KeyPress, k, Qt.KeyboardModifier.NoModifier)


def _release(k, autorep=False):
    from PyQt6.QtCore import QEvent, Qt
    from PyQt6.QtGui import QKeyEvent

    class _Ev(QKeyEvent):
        def isAutoRepeat(self):
            return autorep

    return _Ev(QEvent.Type.KeyRelease, k, Qt.KeyboardModifier.NoModifier)


@pytest.fixture()
def host(tvmod, qapp):
    from PyQt6.QtCore import Qt
    h = Host()
    yield tvmod, h


def _press(tvmod, h, key, autorep=False, qapp=None):
    from PyQt6.QtCore import QTimer
    ev = _key(key, autorep)
    handled = tvmod.MainWindow._handle_key(h, ev)
    # 导航探测回调是 QTimer.singleShot(0) 投递的，推一轮事件循环
    from PyQt6.QtWidgets import QApplication
    QApplication.processEvents()
    return handled


def test_first_press_starts_long_press_timer(tvmod, qapp):
    from PyQt6.QtCore import Qt
    h = Host()
    _press(tvmod, h, Qt.Key.Key_Left)
    assert h._long_press_timer.starts == [500], "首次按下必须启动长按定时器"
    assert h._long_press_key == Qt.Key.Key_Left


def test_autorepeat_does_not_restart_timer(tvmod, qapp):
    from PyQt6.QtCore import Qt
    h = Host()
    _press(tvmod, h, Qt.Key.Key_Right)
    assert h._long_press_timer.starts == [500]
    # 模拟按住不放：连来 5 个自动重复
    for _ in range(5):
        assert _press(tvmod, h, Qt.Key.Key_Right, autorep=True) is True
    assert h._long_press_timer.starts == [500], \
        "自动重复不能重启长按定时器（否则 500ms 永远到不了，seek 不触发）"
    # 自动重复也不该再派发导航（否则长按=连跳多格）
    assert [a.name for a in h.ran].count("NAV_RIGHT") <= 1


def test_autorepeat_without_timer_still_navigates(tvmod, qapp):
    """定时器没起来时的自动重复仍应正常派发导航（不能把按键吞掉）。"""
    from PyQt6.QtCore import Qt
    h = Host()
    _press(tvmod, h, Qt.Key.Key_Left)     # 建立 timer
    h._long_press_timer.stop()            # 模拟已被别的路径停掉
    h.ran.clear()
    assert _press(tvmod, h, Qt.Key.Key_Left, autorep=True) is True
    assert [a.name for a in h.ran] == ["NAV_LEFT"]


def test_kbd_visible_no_seek_timer(tvmod, qapp):
    """虚拟键盘打开时左右键是移动光标，不能启动 seek。"""
    from PyQt6.QtCore import Qt
    h = Host(kbd=True)
    _press(tvmod, h, Qt.Key.Key_Left)
    assert h._long_press_timer.starts == [], \
        "虚拟键盘打开时不应启动长按 seek"


# ---------------------------------------------------------------- 短按竞态
#
# 真机现象（2026-11-18，审查第二轮 P2-1 的回归）：
# 短按一次右键，画面直接快进到片尾，而且松手后还在继续跳。
#
# 时序：KeyPress → 投递异步导航探针 → KeyRelease（早于探针回调）→ 探针回调。
# 旧逻辑在 release 里用 `if isActive()` 判断要不要 stop，此刻定时器还没 start，
# isActive() 是假 → 既不 stop 也不清 _long_press_key；探针随后 start(500)，
# 于是「短按一次」被当成「一直按住」，每 200ms 连发到用户再按一次为止。
# 真机实测：短按一次后 3.5 秒内 currentTime 从 0 涨到 95 秒。


def test_release_before_probe_callback_does_not_start_timer(tvmod, qapp):
    """短按：release 先到、探针回调后到 → 绝不能再启动长按定时器。"""
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QApplication
    h = Host(defer_probe=True)
    tvmod.MainWindow._handle_key(h, _key(Qt.Key.Key_Right, False))
    QApplication.processEvents()       # 让 singleShot(0) 真的把探针发出去
    assert len(h.web.pending) == 1, "探针应已发出但回调未回"
    # 探针还没回来，用户已经松手
    tvmod.MainWindow._handle_key(h, _release(Qt.Key.Key_Right))
    assert h._long_press_key is None, "松手后必须清掉长按键"
    # 探针回调姗姗来迟
    h.web.fire_pending("NAV")
    assert h._long_press_timer.starts == [], \
        "探针回调必须在键已松开时不启动长按定时器（否则短按=永久快进）"
    assert h._long_press_key is None


def test_hold_through_probe_callback_still_starts_timer(tvmod, qapp):
    """长按：探针回调时键仍按着 → 正常启动 500ms 长按判定。"""
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QApplication
    h = Host(defer_probe=True)
    tvmod.MainWindow._handle_key(h, _key(Qt.Key.Key_Left, False))
    QApplication.processEvents()
    h.web.fire_pending("NAV")          # 键还按着
    assert h._long_press_timer.starts == [500]
    assert h._long_press_key == Qt.Key.Key_Left


def test_long_repeat_stops_after_release(tvmod, qapp):
    """长按进入连发后松手 → 重复定时器必须停，不能再 seek。"""
    from PyQt6.QtCore import Qt
    h = Host()
    _press(tvmod, h, Qt.Key.Key_Right)
    h._long_press_timer.stop()
    h._long_press_key = Qt.Key.Key_Right
    h._long_repeat_timer.start(200)     # 模拟已进入连发
    tvmod.MainWindow._handle_key(h, _release(Qt.Key.Key_Right))
    assert h._long_repeat_timer.isActive() is False
    assert h._long_press_key is None


def test_release_clears_key_even_when_timer_never_started(tvmod, qapp):
    """纯 release（press 丢了）：也要把长按状态清干净，不留残留。"""
    from PyQt6.QtCore import Qt
    h = Host()
    h._long_press_key = Qt.Key.Key_Left
    h._keys_held.add(Qt.Key.Key_Left)
    tvmod.MainWindow._handle_key(h, _release(Qt.Key.Key_Left))
    assert h._long_press_key is None
    assert Qt.Key.Key_Left not in h._keys_held


# ------------------------------------------------- XKB 自动重复的伪 keyup
#
# 真机现象（2026-11-18，审查第二轮 P2-14）：
# 按住右键不放，3 秒只跳了一步（currentTime 20 → 25），长按连发等于没有。
#
# 根因：XKB 的 auto-repeat 有两种模式，目标机实测是 **release+press** 模式
# ——按住期间每一轮都发一对 KeyRelease(isAutoRepeat=True)+KeyPress。
# 旧 release 分支把它当成真松手：清掉 _long_press_key、停掉长按和连发定时器，
# 于是定时器被每 ~30ms 打断一次，500ms 长按判定勉强勉强能到（靠某一轮 press
# 重新 start），但连发定时器几乎立刻就被下一轮伪 keyup 干掉。
# 证据：/home/tvuser/.xsession-errors 里按住 3 秒出现 228 条 nav-probe CB。
#
# 修复：KeyRelease 分支开头 `if event.isAutoRepeat(): return True`。


def _fake_keyup(k):
    """XKB release+press 模式下的伪 keyup：isAutoRepeat() 为真。"""
    return _release(k, autorep=True)


def test_autorepeat_release_does_not_stop_long_press(tvmod, qapp):
    """伪 keyup 不能打断长按连发定时器（否则按住不放只跳一步）。"""
    from PyQt6.QtCore import Qt
    h = Host()
    _press(tvmod, h, Qt.Key.Key_Right)
    h._long_press_key = Qt.Key.Key_Right
    h._long_repeat_timer.start(200)          # 已进入连发阶段
    tvmod.MainWindow._handle_key(h, _fake_keyup(Qt.Key.Key_Right))
    assert h._long_repeat_timer.isActive() is True, \
        "自动重复的伪 keyup 不能停掉连发定时器（否则长按只跳一格）"
    assert h._long_press_key == Qt.Key.Key_Right, \
        "伪 keyup 不能清掉长按键"


def test_autorepeat_release_does_not_clear_held_key(tvmod, qapp):
    """伪 keyup 不能让 _keys_held 以为键已松开。

    _keys_held 同时是探针回调 still_down 守卫和 _on_long_repeat 自愈的依据，
    被伪 keyup 清掉就会误判「用户松手了」而自我停掉连发。
    """
    from PyQt6.QtCore import Qt
    h = Host()
    _press(tvmod, h, Qt.Key.Key_Left)
    assert Qt.Key.Key_Left in h._keys_held
    tvmod.MainWindow._handle_key(h, _fake_keyup(Qt.Key.Key_Left))
    assert Qt.Key.Key_Left in h._keys_held, \
        "伪 keyup 不能把键从按住集合里删掉"


def test_autorepeat_release_is_swallowed(tvmod, qapp):
    """伪 keyup 必须被吞掉：网页不该看到「松手」事件。

    注入层的长按 seek 用 keyup 清理 setInterval；真松手才该清理。
    """
    from PyQt6.QtCore import Qt
    h = Host()
    _press(tvmod, h, Qt.Key.Key_Right)
    assert tvmod.MainWindow._handle_key(h, _fake_keyup(Qt.Key.Key_Right)) is True


def test_real_release_after_autorepeat_still_stops(tvmod, qapp):
    """一串伪 keyup 之后来一个真 keyup → 必须正常停掉长按。

    防止修复过度：把带 isAutoRepeat 的 release 一律吞掉，必须有真松手能收尾。
    """
    from PyQt6.QtCore import Qt
    h = Host()
    _press(tvmod, h, Qt.Key.Key_Right)
    h._long_press_key = Qt.Key.Key_Right
    h._long_repeat_timer.start(200)
    for _ in range(5):                       # 按住期间的自动重复
        tvmod.MainWindow._handle_key(h, _fake_keyup(Qt.Key.Key_Right))
        assert h._long_repeat_timer.isActive() is True
    # 真松手：isAutoRepeat() 为假
    tvmod.MainWindow._handle_key(h, _release(Qt.Key.Key_Right))
    assert h._long_repeat_timer.isActive() is False, \
        "真 keyup 必须停掉连发（长按 seek 收尾）"
    assert h._long_press_key is None
