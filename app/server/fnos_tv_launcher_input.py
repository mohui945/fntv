"""启动器输入/遥控核心：按键语义与路由表。

从 fnos-tv-launcher.py 拆出的输入域模块：只依赖 PyQt6.QtCore 的键值常量、
标准库（urllib.parse），不读取启动器全局变量或窗口状态。Qt 窗口层
（InputMixin）继续负责事件生命周期，但“这个键在哪个页面该做什么”集中在这里
定义，便于单测逐格覆盖。
"""

from enum import Enum
from urllib.parse import urlsplit

from PyQt6.QtCore import Qt


class Action(Enum):
    """按键语义。路由表（route_key）只产出这些动作，UI 层只负责执行。"""

    PASS = "pass"          # 交给 Qt 继续处理
    CONSUME = "consume"    # 吞掉，但什么也不做
    FOCUS_PREV = "focus_prev"
    FOCUS_NEXT = "focus_next"
    HOME_UP = "home_up"          # 首页往上挪一格
    HOME_DOWN = "home_down"      # 首页往下挪一格；最后一排时=全部应用
    OPEN_LIST = "open_list"
    OPEN_FOCUSED = "open_focused"
    LIST_PREV = "list_prev"
    LIST_NEXT = "list_next"
    LIST_UP = "list_up"
    LIST_DOWN = "list_down"
    BACK = "back"
    TOGGLE_FULL = "toggle_full"
    OPEN_MENU = "open_menu"
    VOLUME_UP = "volume_up"
    VOLUME_DOWN = "volume_down"
    VOLUME_MUTE = "volume_mute"


ESC_KEYS = (Qt.Key.Key_Escape, Qt.Key.Key_Back)
OK_KEYS = (Qt.Key.Key_Return, Qt.Key.Key_Enter)
VOLUME_KEYS = (Qt.Key.Key_VolumeUp, Qt.Key.Key_VolumeDown)


BACK_PROBE_JS = "(function(){var r=window.__fnosTvPlayerRemote;if(r&&r.onKey&&r.onKey('back'))return 'HANDLED';var n=window.__fnosTVNative;if(n&&n.state().visible){n.hide();return 'HANDLED';}var b=window.__fnosTvBack;if(typeof b==='function'&&b())return 'HANDLED';if(window.__fnosTvRoot)return 'ROOT';var p=window.fnosTvPlayer;return (p&&p.closeSidebars&&p.closeSidebars())?'HANDLED':'NOT';})()"

def same_app_origin(cur_url, back_url):
    """两个地址是否属于同一个应用（scheme + host + port 全同）。

    返回键只在应用内部往回走。相册这类页面登录时会把 NAS 登录页走一遍再
    跳回来，Chromium 历史里就留着 NAS web UI——照 canGoBack() 直接 back()，
    用户一按返回就被丢到飞牛的网页桌面（真机 2026-12-08）。
    """
    def origin(u):
        try:
            parts = urlsplit(str(u or ""))
            if not parts.scheme or not parts.hostname:
                return None
            port = parts.port or (443 if parts.scheme.lower() == "https" else 80)
        except (ValueError, TypeError):
            return None
        return (parts.scheme.lower(), parts.hostname.lower(), port)

    here, prev = origin(cur_url), origin(back_url)
    return bool(here and prev and here == prev)


# 遥控器「三条横线」菜单键：不同遥控器发的 keysym 不一样（Menu / XF86MenuKB /
# MenuPB / Tools 都见过），所以全部收进来，统一当「应用内菜单」。
MENU_KEYS = (Qt.Key.Key_Menu, Qt.Key.Key_MenuKB, Qt.Key.Key_MenuPB,
             Qt.Key.Key_Tools, Qt.Key.Key_TopMenu)


def route_key(page, key, mods=Qt.KeyboardModifier.NoModifier):
    """唯一的按键路由表：page ∈ {home,list}。

    纯函数，不碰控件——单测可以逐格覆盖（tests/tv/unit/test_route_table.py）。
    """
    # 音量键：任何页面都生效，直接控制系统音量。
    #
    # 注意：正常情况下这三个键**到不了这里** —— 启动器已经在 X root 上抓走了
    # （见 _volume_hotkeys_start），Qt 侧根本收不到。这条路由只在抓取失败时
    # 兜底（别人占了这几个键），保留它是为了「两层都坏才真坏」。
    if key == Qt.Key.Key_VolumeUp:
        return Action.VOLUME_UP
    if key == Qt.Key.Key_VolumeDown:
        return Action.VOLUME_DOWN
    if key == Qt.Key.Key_VolumeMute:
        return Action.VOLUME_MUTE
    if key in MENU_KEYS:
        return Action.OPEN_MENU

    if page == "list":
        if key in ESC_KEYS or key == Qt.Key.Key_PageUp:
            return Action.BACK
        if key == Qt.Key.Key_F11:
            return Action.TOGGLE_FULL
        if key == Qt.Key.Key_Left:
            return Action.LIST_PREV
        if key == Qt.Key.Key_Right:
            return Action.LIST_NEXT
        if key == Qt.Key.Key_Up:
            return Action.LIST_UP
        if key == Qt.Key.Key_Down:
            return Action.LIST_DOWN
        if key in OK_KEYS or key == Qt.Key.Key_Space:
            return Action.OPEN_FOCUSED
        return Action.PASS

    # home
    if key in ESC_KEYS:
        return Action.CONSUME
    if key == Qt.Key.Key_Up:
        return Action.HOME_UP
    if key == Qt.Key.Key_Left:
        return Action.FOCUS_PREV
    if key == Qt.Key.Key_Right:
        return Action.FOCUS_NEXT
    if key == Qt.Key.Key_Down:
        return Action.HOME_DOWN
    if key == Qt.Key.Key_PageDown:
        return Action.OPEN_LIST
    if key in OK_KEYS or key == Qt.Key.Key_Space:
        return Action.OPEN_FOCUSED
    if key == Qt.Key.Key_F11:
        return Action.TOGGLE_FULL
    return Action.PASS
