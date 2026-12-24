"""F 组：全局键与应用内键的竞争（"一个按键只能被处理一次"）。

真机事故：QShortcut 在快捷键分发阶段就吃掉 Esc/F11，应用级事件过滤器永远
收不到 → 「键盘开着按 Esc」走成「回主页」，键盘留在屏幕上关不掉。
所以这里断言的是**行为契约**，不是实现细节：
- 按一次键，过滤器只收到一次（counters 增量 = 1）；
- 每个键产出的语义动作唯一（last_action）；
- 应用页的方向键不被启动器截获（能到网页、能滚动）。
"""
import time


def _delta(tv, counter, keysym):
    """counter 是 Qt 里的键名（Key_Right），keysym 是 xdotool 的名字（Right）。"""
    before = tv.state()["counters"].get(counter, 0)
    tv.key(keysym)
    after = tv.state()["counters"].get(counter, 0)
    return after - before


def test_single_key_handled_once(tv):
    tv.focus_first()
    assert _delta(tv, "Key_Right", "Right") == 1, "一次按键被处理了多次（事件重复投递）"
    assert _delta(tv, "Key_Left", "Left") == 1


def test_escape_and_f11_not_eaten_twice(tv):
    tv.go_home()
    assert _delta(tv, "Key_Escape", "Escape") == 1
    tv.key("F11")            # 全屏切换，键必须被路由到
    time.sleep(0.3)
    tv.key("F11")            # 切回来
    time.sleep(0.3)
    tv.assert_alive()
    st = tv.state()
    assert st["page"] == "home"


def test_last_action_matches_route(tv):
    tv.focus_first()
    tv.key("Right")
    assert tv.state()["last_action"] == "FOCUS_NEXT"
    tv.key("Down")
    assert tv.state()["last_action"] == "OPEN_LIST"
    tv.key("Escape")
    assert tv.state()["last_action"] == "BACK"
    tv.key("Down")
    tv.key("Return")
    assert tv.state()["last_action"] == "OPEN_FOCUSED"
    tv.wait_state(lambda s: s.get("page") == "web", what="应用页")
    tv.key("Down")
    act = tv.state()["last_action"]
    # 唯一不能出现的是 NAV_DOWN：那表示方向键被启动器劫持成「卡片导航」，
    # 页面既收不到 keydown，也不会原生滚动（这就是当初「网页滚不动」的现场）。
    # 两种合法结局，取决于按键当拍焦点在哪：
    #   PASS       —— 焦点不在输入框，键原样递给 Chromium；
    #   FIELD_DOWN —— 焦点在输入框，按遥控器语义切到下一个表单字段。
    # 测试页的 #user 带 autofocus，所以这里落到 FIELD_DOWN（登录页按 Down
    # 进密码框靠的就是这条，见 test_kbd.py::test_password_field_keeps_focus）。
    assert act in ("PASS", "FIELD_DOWN"), \
        "应用页方向键被启动器改成了导航（last_action=%r），页面收不到按键" % act
    tv.go_home()


def test_no_window_shortcuts_left(tv):
    """Esc/F11 若还被 QShortcut 截获，事件过滤器就收不到（counters 不增）。"""
    tv.go_home()
    base = tv.state()["counters"].get("Key_F11", 0)
    tv.key("F11")
    tv.key("F11")
    time.sleep(0.4)
    st = tv.state()
    assert st["counters"].get("Key_F11", 0) - base == 2, \
        "F11 没有走统一入口（仍存在窗口级 QShortcut？）"
