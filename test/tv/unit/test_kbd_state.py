"""虚拟键盘状态机：行列导航、功能行可达性、高亮几何、模式切换。

这些是 1.5.31/1.5.34/1.5.36 三个真机 bug 的直接回归：
- 高亮不动（方法挂错对象）
- 功能行第一行永远到不了
- 功能行后半段按键被空隙列卡住
"""
from PyQt6.QtCore import Qt

K = Qt.Key


def _press(kbd, *keys):
    from PyQt6.QtGui import QKeyEvent
    from PyQt6.QtCore import QEvent
    for key in keys:
        kbd.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, key,
                                    Qt.KeyboardModifier.NoModifier))


def test_initial_state(tvmod, kbd):
    assert kbd.mode == "lower"
    assert (kbd.row, kbd.col) == (1, 0)
    assert kbd.hl.isVisible()


def test_highlight_geometry_matches_button(tvmod, kbd):
    """高亮框必须真的落在当前键位上（几何判据，不靠截图）。"""
    for _ in range(3):
        _press(kbd, K.Key_Right)
    idx = (kbd.row - 1) * kbd.COLS + kbd.col
    btn = kbd._char_btns[idx]
    geo, bgeo = kbd.hl.geometry(), btn.geometry()
    assert abs(geo.x() + 3 - bgeo.x()) <= 1
    assert abs(geo.y() + 3 - bgeo.y()) <= 1
    assert geo.width() == bgeo.width() + 6


def test_row0_reachable_from_chars(tvmod, kbd):
    """字符行连续按上必须能到功能行（1.5.34：以前直接收键盘）。"""
    closed = []
    kbd.on_close = lambda: closed.append(1)
    _press(kbd, K.Key_Up)          # row1 -> row0
    assert kbd.row == 0
    assert not closed, "从字符行按上不应直接收键盘"
    _press(kbd, K.Key_Up)          # row0 再按上才收起
    assert closed, "功能行再按上应收起键盘"


def test_row0_all_buttons_reachable(tvmod, kbd):
    """功能行七键必须全部可达（1.5.36 六键 + 1.9.92 语音键）。"""
    _press(kbd, K.Key_Up)
    assert kbd.row == 0
    seen = [kbd.col]
    for _ in range(7):
        _press(kbd, K.Key_Right)
        seen.append(kbd.col)
    assert {0, 1, 2, 3, 4, 8, 10}.issubset(set(seen)), "功能行有键不可达：%s" % seen
    for _ in range(8):
        _press(kbd, K.Key_Left)
    assert kbd.col == 0


def test_char_emitted_on_ok(tvmod, kbd):
    out = []
    kbd.on_char = out.append
    _press(kbd, K.Key_Return)
    assert out == ["q"]
    _press(kbd, K.Key_Right, K.Key_Return)
    assert out == ["q", "w"]


def test_mode_switch_changes_output(tvmod, kbd):
    """1.5.25：切到 123 后输出的还是字母（闭包捕获旧字符）。"""
    out = []
    kbd.on_char = out.append
    kbd.set_mode("num")
    _press(kbd, K.Key_Return)
    assert out == ["1"], "数字模式输出的应是数字，实际 %s" % out
    kbd.set_mode("upper")
    _press(kbd, K.Key_Return)
    assert out[-1] == "Q"


def test_mode_switch_keeps_col_in_range(tvmod, kbd):
    # num 模式最后一行只有 1 个字符（"+"），光标不能越界
    kbd.set_mode("num")
    kbd.row = 3
    kbd.col = 10
    kbd.set_mode("num")
    assert kbd.col == kbd._row_len(3) - 1
    kbd.apply_focus()
    assert kbd.hl.isVisible()


def test_right_edge_does_not_escape(tvmod, kbd):
    _press(kbd, *[K.Key_Right] * 30)
    assert 0 <= kbd.col < kbd.COLS
    idx = (kbd.row - 1) * kbd.COLS + kbd.col
    assert idx < len(kbd._char_btns)
    assert kbd.hl.isVisible()


def test_space_and_backspace_callbacks(tvmod, kbd):
    chars, backspaces = [], []
    kbd.on_char = chars.append
    kbd.on_backspace = lambda: backspaces.append(1)
    _press(kbd, K.Key_Up)                  # 功能行
    _press(kbd, K.Key_Right, K.Key_Right, K.Key_Right, K.Key_Right)  # 0->1->2->3->4(空格)
    assert kbd.col == 4
    _press(kbd, K.Key_Return)
    assert chars == [" "]
    _press(kbd, K.Key_Right)               # -> 退格
    assert kbd.col == 8
    _press(kbd, K.Key_Return)
    assert backspaces == [1]


def test_done_button(tvmod, kbd):
    done = []
    kbd.on_done = lambda: done.append(1)
    _press(kbd, K.Key_Up)
    for _ in range(6):
        _press(kbd, K.Key_Right)
    assert kbd.col == 10
    _press(kbd, K.Key_Return)
    assert done == [1]


def test_keyboard_covers_all_modes(tvmod, kbd):
    """每种键面的字符必须完整铺满，且尾部空位只能是"没字符"而不是"串位"。"""
    for mode in ("lower", "upper", "num"):
        kbd.set_mode(mode)
        keys = tvmod.VirtualKeyboard.LAYOUTS[mode]
        labels = [b.text() for b in kbd._char_btns]
        assert labels[:len(keys)] == keys, "模式 %s 键面与布局不一致" % mode
        assert all(lb == "" for lb in labels[len(keys):]), "模式 %s 尾部残留旧字符" % mode


def test_voice_button_triggers_callback(tvmod, kbd):
    calls = []
    kbd.on_voice = lambda: calls.append(1)
    _press(kbd, K.Key_Up)
    _press(kbd, K.Key_Right, K.Key_Right, K.Key_Right)  # 0->1->2->3(语音)
    assert kbd.col == 3
    _press(kbd, K.Key_Return)
    assert calls == [1]
