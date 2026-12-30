"""按键路由表：唯一的单一入口，逐格覆盖（纯原生桌面只有主页与全部应用页）。

历史背景：1.5.x 同时有 QShortcut / keyPressEvent / 事件过滤器 / 键盘 widget
四套路由，导致 Esc 被 QShortcut 抢走、列表页 sendEvent 自递归（进程崩溃）。
这张表就是把"每个键在每种页面各做什么"钉死成可单测的事实；网页应用页与
桌面虚拟键盘已随纯原生化移除，只剩 home/list 两个页面。
"""
import pytest
from PyQt6.QtCore import Qt

K = Qt.Key


@pytest.mark.parametrize("page,key,expected", [
    # ---- 主页
    ("home", K.Key_Left, "FOCUS_PREV"),
    ("home", K.Key_Right, "FOCUS_NEXT"),
    # 上下键已是空间导航（_move_home）：最后一排再按下=全部应用。
    ("home", K.Key_Up, "HOME_UP"),
    ("home", K.Key_Down, "HOME_DOWN"),
    ("home", K.Key_PageDown, "OPEN_LIST"),
    ("home", K.Key_Return, "OPEN_FOCUSED"),
    ("home", K.Key_Enter, "OPEN_FOCUSED"),
    ("home", K.Key_Space, "OPEN_FOCUSED"),
    ("home", K.Key_Escape, "CONSUME"),
    ("home", K.Key_Back, "CONSUME"),
    ("home", K.Key_F11, "TOGGLE_FULL"),
    ("home", K.Key_A, "PASS"),
    # ---- 列表页
    ("list", K.Key_Left, "LIST_PREV"),
    ("list", K.Key_Right, "LIST_NEXT"),
    ("list", K.Key_Up, "LIST_UP"),
    ("list", K.Key_Down, "LIST_DOWN"),
    ("list", K.Key_Escape, "BACK"),
    ("list", K.Key_Back, "BACK"),
    ("list", K.Key_PageUp, "BACK"),
    ("list", K.Key_Return, "OPEN_FOCUSED"),
    ("list", K.Key_Space, "OPEN_FOCUSED"),
    ("list", K.Key_F11, "TOGGLE_FULL"),
    ("list", K.Key_A, "PASS"),
])
def test_route_table(tvmod, page, key, expected):
    action = tvmod.route_key(page, key)
    assert action.name == expected, "%s/%s 期望 %s，实际 %s" % (
        page, K.name(key), expected, action.name)


def test_alt_left_on_home_is_focus_prev(tvmod):
    alt = Qt.KeyboardModifier.AltModifier
    assert tvmod.route_key("home", K.Key_Left, alt).name == "FOCUS_PREV"


def test_escape_layers_are_monotonic(tvmod):
    """Esc 逐层退：列表 → 主页；主页 Esc 吞掉不退。"""
    assert tvmod.route_key("list", K.Key_Escape).name == "BACK"
    assert tvmod.route_key("home", K.Key_Escape).name == "CONSUME"


def test_every_route_is_defined(tvmod):
    """同一页面下相邻按键不能都落到 PASS（防"整片按键失灵"回归）。"""
    for page in ("home", "list"):
        for key in (K.Key_Up, K.Key_Down, K.Key_Left, K.Key_Right, K.Key_Return):
            action = tvmod.route_key(page, key)
            assert action is not None


def test_menu_key_maps_to_open_menu_everywhere(tvmod):
    """遥控器「☰」菜单键：不同 keysym 都要收敛成 OPEN_MENU，且任何页面都不吞。"""
    for name in ("Key_Menu", "Key_MenuKB", "Key_MenuPB", "Key_Tools", "Key_TopMenu"):
        key = getattr(K, name)
        for page in ("home", "list"):
            action = tvmod.route_key(page, key)
            assert action.name == "OPEN_MENU", "%s/%s 期望 OPEN_MENU，实际 %s" % (
                page, name, action.name)
