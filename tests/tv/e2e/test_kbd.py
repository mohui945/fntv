"""E 组：虚拟键盘。

真机踩过的坑，逐条变成判据：
1.5.21 键盘遮挡输入框 → 弹键盘时网页缩到上半屏
1.5.25 切 123 仍输出字母 → 输出必须与键面一致
1.5.26 完成收起后输入内容消失 → 收起后值必须还在
1.5.31 方向键递归崩溃 → 任意方向连按不崩
1.5.34 功能行到不了 → Up 三次能到 row 0
1.5.36 功能行后半段不可达 → 空格/退格/完成都能选中
1.5.37 密码栏 OK 后被拽回用户名栏 → 焦点必须留在密码框
"""
import time


def _open(tv):
    tv.open_first_app()
    tv.wait_state(lambda s: not s.get("loading"), what="网页加载完成")
    tv.key("F4")      # 清空输入框，给用例一个确定起点
    time.sleep(0.3)
    return tv.state()


def _open_kbd(tv):
    _open(tv)
    tv.key("Return")
    return tv.wait_state(lambda s: s.get("kbd") is True, what="键盘弹出")


def test_ok_opens_keyboard_and_shrinks_page(tv):
    before = tv.shot("E-before-kbd")
    st = _open_kbd(tv)
    assert st["kbd"] is True
    assert (st["kbd_row"], st["kbd_col"]) == (1, 0)
    after = tv.shot("E-kbd-open")
    assert tv.diff(before, after) > 2.0, "键盘弹出没有改变画面（网页没让位／键盘没画出来）"
    tv.assert_not_black(after, min_mean=10)


def test_type_char_lands_in_input(tv):
    st = _open_kbd(tv)
    assert st["web"]["vlen"] == 0
    tv.key("Return")                       # q
    st = tv.wait_state(lambda s: s.get("web", {}).get("vlen") == 1, what="输入 1 个字符")
    assert st["web"]["vhead"] == "q", st["web"]


def test_backspace_removes_char(tv):
    _open_kbd(tv)
    tv.key("Return")
    tv.key("Return")
    tv.wait_state(lambda s: s.get("web", {}).get("vlen") == 2, what="输入 2 个字符")
    tv.key("Up")                            # 功能行
    st = tv.state()
    assert st["kbd_row"] == 0, "没上到功能行，当前行 %s" % st["kbd_row"]
    # 按状态里的列号走到「退格」（col 8），不写死 Right 次数：功能行后来加了
    # 「语音」（col 3），原来写死的 3+1 次会落在「空格」（col 4）上 —— 症状是
    # 「按了退格却多出一个空格」，而不是删掉一个字符。
    for _ in range(12):
        if st["kbd_col"] >= 8:
            break
        tv.key("Right", settle=0.08)
        st = tv.state()
    assert st["kbd_col"] == 8, "没走到退格键，当前列 %d" % st["kbd_col"]
    tv.key("Return")
    st = tv.wait_state(lambda s: s.get("web", {}).get("vlen") == 1, what="退格后剩 1 个")
    assert st["web"]["vhead"] == "q", "退格删错了内容：%r" % st["web"]["vhead"]


def test_mode_switch_outputs_matching_char(tv):
    _open_kbd(tv)
    tv.key("Up")                            # 功能行
    tv.key("Right", repeat=2, settle=0.1)   # abc -> ABC -> 123
    st = tv.state()
    assert st["kbd_mode"] == "lower"
    tv.key("Return")                        # 切到数字
    st = tv.wait_state(lambda s: s.get("kbd_mode") == "num", what="切到数字键面")
    tv.key("Down")                          # 字符行
    tv.key("Return")
    st = tv.wait_state(lambda s: s.get("web", {}).get("vlen") == 1, what="输入 1 个字符")
    # 切模式后光标列保留（功能行第 3 列 → 字符行第 3 列），输出必须是数字
    assert st["web"]["vhead"] and st["web"]["vhead"][0].isdigit(), \
        "数字模式输出的不是数字：%r" % st["web"]["vhead"]


def test_value_retained_after_close(tv):
    _open_kbd(tv)
    tv.key("Return")
    tv.key("Return")
    tv.wait_state(lambda s: s.get("web", {}).get("vlen") == 2, what="输入 2 个字符")
    tv.key("Escape")
    st = tv.wait_state(lambda s: s.get("kbd") is False, what="收起键盘")
    time.sleep(0.4)
    st = tv.state()
    assert st["page"] == "web"
    assert st["web"]["vlen"] == 2, "收起键盘后输入内容丢了：%r" % st["web"]
    tv.key("Return")
    st = tv.wait_state(lambda s: s.get("kbd") is True, what="再次弹出键盘")
    assert st["web"]["vlen"] == 2


def test_esc_closes_keyboard_not_app(tv):
    """Esc 是层式的：先收键盘，再退出应用（退出还要一次防误触确认）。"""
    _open_kbd(tv)
    tv.key("Escape")
    st = tv.wait_state(lambda s: s.get("kbd") is False, what="Esc 收键盘")
    assert st["page"] == "web", "Esc 一次退了两层（键盘+应用）"
    # 回桌面是两步：第一次只弹「再按一次返回键退出」，2 秒内第二次才真退出
    # （`_exit_confirm_show()` 的防误触设计，用例以前少按了一次，必然超时）。
    tv.key("Escape")
    assert tv.state()["page"] == "web", "第一次 Esc 不该直接退出应用"
    tv.key("Escape")
    st = tv.wait_state(lambda s: s.get("page") == "home", what="确认后 Esc 回主页")


def test_up_walks_to_function_row_then_closes(tv):
    _open_kbd(tv)
    tv.key("Up")
    st = tv.wait_state(lambda s: s.get("kbd_row") == 0, what="到达功能行")
    assert st["kbd"] is True, "从字符行按上不应该直接收键盘"
    tv.key("Up")
    st = tv.wait_state(lambda s: s.get("kbd") is False, what="功能行再按上收起")
    assert st["page"] == "web"


def test_function_row_all_keys_reachable(tv):
    _open_kbd(tv)
    tv.key("Up")
    seen = {tv.state()["kbd_col"]}
    for _ in range(8):
        tv.key("Right", settle=0.08)
        seen.add(tv.state()["kbd_col"])
    assert {0, 1, 2, 4, 8, 10}.issubset(seen), "功能行有键不可达：%s" % sorted(seen)
    tv.assert_alive()
    tv.assert_no_traceback()


def test_direction_edges_no_crash(tv):
    _open_kbd(tv)
    for _ in range(20):
        tv.key("Right", settle=0.02)
    for _ in range(6):
        tv.key("Down", settle=0.02)
    for _ in range(6):
        tv.key("Left", settle=0.02)
    st = tv.state()
    assert st["kbd"] is True
    assert 0 <= st["kbd_row"] <= 3
    assert 0 <= st["kbd_col"] <= 10
    tv.assert_alive()
    tv.assert_no_traceback()


def test_password_field_keeps_focus(tv):
    """1.5.37 回归：密码框按 OK 唤出键盘后，焦点不能被拽回用户名框。"""
    _open(tv)
    tv.key("Down")                        # 注入的导航把焦点从账号移到密码
    st = tv.wait_state(lambda s: s.get("web", {}).get("id") == "pwd", what="焦点移到密码框")
    assert st["web"]["type"] == "password"
    tv.key("Return")
    st = tv.wait_state(lambda s: s.get("kbd") is True, what="键盘弹出")
    assert st["web"]["id"] == "pwd", "键盘弹出后焦点被拽回 %r" % st["web"]["id"]
    tv.key("Return")
    st = tv.wait_state(lambda s: s.get("web", {}).get("vlen") == 1, what="密码框收到输入")
    assert st["web"]["vhead"] == "", "密码内容不该出现在状态口"


def test_close_restores_full_page(tv):
    _open_kbd(tv)
    tv.key("Escape")
    tv.wait_state(lambda s: s.get("kbd") is False, what="收起键盘")
    time.sleep(0.3)
    shot = tv.shot("E-after-kbd-close")
    tv.assert_not_black(shot, min_mean=10)
    st = tv.state()
    assert st["page"] == "web"
    tv.go_home()
