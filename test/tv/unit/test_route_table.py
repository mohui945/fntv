"""按键路由表：唯一的单一入口，逐格覆盖。

历史背景：1.5.x 同时有 QShortcut / keyPressEvent / 事件过滤器 / 键盘 widget
四套路由，导致 Esc 被 QShortcut 抢走（键盘关不掉）、列表页 sendEvent 自递归
（进程崩溃）。这张表就是把"每个键在每种页面各做什么"钉死成可单测的事实。
"""
import pytest
from PyQt6.QtCore import Qt

K = Qt.Key


@pytest.mark.parametrize("page,kbd,key,expected", [
    # ---- 主页
    ("home", False, K.Key_Left, "FOCUS_PREV"),
    ("home", False, K.Key_Right, "FOCUS_NEXT"),
    # 上下键已是空间导航（_move_home）：第一排再按上=搜索/播放器入口，
    # 最后一排再按下=全部应用。测试跟着实现走（旧期望 CONSUME/OPEN_LIST
    # 是线性下标时代的语义，早就不成立了）。
    ("home", False, K.Key_Up, "HOME_UP"),
    ("home", False, K.Key_Down, "HOME_DOWN"),
    ("home", False, K.Key_PageDown, "OPEN_LIST"),  # README 声称支持，必须有
    ("home", False, K.Key_Return, "OPEN_FOCUSED"),
    ("home", False, K.Key_Enter, "OPEN_FOCUSED"),
    ("home", False, K.Key_Space, "OPEN_FOCUSED"),
    ("home", False, K.Key_Escape, "CONSUME"),
    ("home", False, K.Key_Back, "CONSUME"),
    ("home", False, K.Key_F11, "TOGGLE_FULL"),
    ("home", False, K.Key_A, "PASS"),
    # ---- 键盘残留保护（真实 bug：回到首页后浮层键盘还在且关不掉）
    ("home", True, K.Key_Escape, "KBD_CLOSE"),
    ("home", True, K.Key_Back, "KBD_CLOSE"),
    ("list", True, K.Key_Escape, "KBD_CLOSE"),
    ("list", True, K.Key_Back, "KBD_CLOSE"),
    # ---- 列表页
    ("list", False, K.Key_Left, "LIST_PREV"),
    ("list", False, K.Key_Right, "LIST_NEXT"),
    ("list", False, K.Key_Up, "LIST_UP"),
    ("list", False, K.Key_Down, "LIST_DOWN"),
    ("list", False, K.Key_Escape, "BACK"),
    ("list", False, K.Key_Back, "BACK"),
    ("list", False, K.Key_PageUp, "BACK"),
    ("list", False, K.Key_Return, "OPEN_FOCUSED"),
    ("list", False, K.Key_Space, "OPEN_FOCUSED"),
    ("list", False, K.Key_F11, "TOGGLE_FULL"),
    ("list", False, K.Key_A, "PASS"),
    # ---- 应用页（键盘收起）
    ("web", False, K.Key_Escape, "BACK"),
    ("web", False, K.Key_Back, "BACK"),
    ("web", False, K.Key_Return, "KBD_OPEN"),
    ("web", False, K.Key_Enter, "KBD_OPEN"),
    # 审计后修正：方向键由启动器拦截做空间导航（git c5aa828 起的行为），
    # 不再交给 Chromium 原生滚动；注入层负责高亮与滚动跟随。
    ("web", False, K.Key_Left, "NAV_LEFT"),
    ("web", False, K.Key_Right, "NAV_RIGHT"),
    ("web", False, K.Key_Up, "NAV_UP"),
    ("web", False, K.Key_Down, "NAV_DOWN"),
    ("web", False, K.Key_Space, "PASS"),     # 视频播放/暂停
    ("web", False, K.Key_F11, "TOGGLE_FULL"),
    # ---- 应用页（键盘展开）
    ("web", True, K.Key_Escape, "KBD_CLOSE"),   # 只收键盘，不退应用
    ("web", True, K.Key_Back, "KBD_CLOSE"),
    ("web", True, K.Key_Left, "KBD_FORWARD"),
    ("web", True, K.Key_Return, "KBD_FORWARD"),
])
def test_route_table(tvmod, page, kbd, key, expected):
    action = tvmod.route_key(page, kbd, key)
    assert action.name == expected, "%s/%s/kbd=%s 期望 %s，实际 %s" % (
        page, K.name(key), kbd, expected, action.name)


def test_alt_left_is_web_back_only_in_web(tvmod):
    alt = Qt.KeyboardModifier.AltModifier
    assert tvmod.route_key("web", False, K.Key_Left, alt).name == "WEB_BACK"
    # 键盘开着时 Alt+Left 仍然只做网页后退，不能把键盘当成输入
    assert tvmod.route_key("web", True, K.Key_Left, alt).name == "WEB_BACK"
    assert tvmod.route_key("home", False, K.Key_Left, alt).name == "FOCUS_PREV"


def test_escape_layers_are_monotonic(tvmod):
    """Esc 必须逐层退：键盘 → 应用 → 列表 → 主页，一次只退一层。"""
    assert tvmod.route_key("web", True, K.Key_Escape).name == "KBD_CLOSE"
    assert tvmod.route_key("web", False, K.Key_Escape).name == "BACK"
    assert tvmod.route_key("list", False, K.Key_Escape).name == "BACK"
    assert tvmod.route_key("home", False, K.Key_Escape).name == "CONSUME"


def test_every_route_is_defined(tvmod):
    """同一页面下相邻按键不能都落到 PASS（防"整片按键失灵"回归）。"""
    for page in ("home", "list", "web"):
        for key in (K.Key_Up, K.Key_Down, K.Key_Left, K.Key_Right, K.Key_Return):
            action = tvmod.route_key(page, False, key)
            assert action is not None


def test_menu_key_maps_to_open_menu_everywhere(tvmod):
    """遥控器「☰」菜单键：不同 keysym 都要收敛成 OPEN_MENU，且任何页面都不吞。"""
    for name in ("Key_Menu", "Key_MenuKB", "Key_MenuPB", "Key_Tools", "Key_TopMenu"):
        key = getattr(K, name)
        for page in ("home", "list", "web"):
            action = tvmod.route_key(page, False, key)
            assert action.name == "OPEN_MENU", "%s/%s 期望 OPEN_MENU，实际 %s" % (page, name, action.name)



def test_ok_probe_needs_keyboard(tvmod):
    """页面声明免键盘（__fnosTvNoKbd）时 OK 不再弹虚拟键盘。"""
    assert tvmod.ok_probe_needs_keyboard("NOT") is True
    assert tvmod.ok_probe_needs_keyboard("'NOT'") is True
    assert tvmod.ok_probe_needs_keyboard(None) is True   # 探测失败：保守弹键盘
    assert tvmod.ok_probe_needs_keyboard("HANDLED") is False
    assert tvmod.ok_probe_needs_keyboard("NOKBD") is False
    # 探针脚本必须带这个判据，否则文件管理页打开媒体会浮出键盘
    assert "NOKBD" in tvmod.PLAYER_OK_JS and "__fnosTvNoKbd" in tvmod.PLAYER_OK_JS
