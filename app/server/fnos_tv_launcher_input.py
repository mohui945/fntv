"""启动器输入/遥控核心：按键语义、路由表与页面按键探针脚本。

从 fnos-tv-launcher.py 拆出的输入域模块：只依赖 PyQt6.QtCore 的键值常量、
标准库（json / urllib.parse），不读取启动器全局变量或窗口状态。Qt 窗口层
（InputMixin）继续负责事件生命周期，但“这个键在哪个页面该做什么”集中在这里
定义，便于单测逐格覆盖。
"""

import json
from enum import Enum
from urllib.parse import urlsplit

from PyQt6.QtCore import Qt


class Action(Enum):
    """按键语义。路由表（route_key）只产出这些动作，UI 层只负责执行。"""

    PASS = "pass"          # 交给 Chromium / Qt 继续处理
    CONSUME = "consume"    # 吞掉，但什么也不做
    FOCUS_PREV = "focus_prev"
    FOCUS_NEXT = "focus_next"
    HOME_UP = "home_up"          # 首页往上挪一格；第一排时=搜索/播放器入口
    HOME_DOWN = "home_down"      # 首页往下挪一格；最后一排时=全部应用
    OPEN_LIST = "open_list"
    OPEN_FOCUSED = "open_focused"
    LIST_PREV = "list_prev"
    LIST_NEXT = "list_next"
    LIST_UP = "list_up"
    LIST_DOWN = "list_down"
    BACK = "back"
    KBD_OPEN = "kbd_open"
    KBD_CLOSE = "kbd_close"
    KBD_FORWARD = "kbd_forward"
    WEB_BACK = "web_back"
    TOGGLE_FULL = "toggle_full"
    OPEN_MENU = "open_menu"
    VOLUME_UP = "volume_up"
    VOLUME_DOWN = "volume_down"
    VOLUME_MUTE = "volume_mute"
    NAV_UP = "nav_up"
    NAV_DOWN = "nav_down"
    NAV_LEFT = "nav_left"
    NAV_RIGHT = "nav_right"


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


# OK 键探针：**只问播放器层**，不问焦点层。
# 播放中按 OK 该是「呼出播放器菜单」，绝不能弹虚拟键盘；但网页表单里的 OK
# 又必须唤键盘，所以先问一句，没人认领才开键盘。
# 坑：不能复用 ASK_JS——它里面有 `__fnosTVNative` 分支，会把 'ok' 当成
# move(0,1)（下移一格）并回 HANDLED，于是普通网页表单再也唤不出键盘。
# 页面可以声明「本页自带按键处理、不需要虚拟键盘」（如 TV 文件管理页：整页
# 没有任何文本输入，OK 一律是「打开条目」）。真机反馈 2026-11-29：从文件
# 管理打开图片/音频/视频时页面上会浮出一个虚拟键盘，正是这里没人认领 OK。
PLAYER_OK_JS = ("(function(){try{var r=window.__fnosTvPlayerRemote;"
                "if(r&&r.onKey&&r.onKey('ok'))return 'HANDLED';}"
                "catch(e){}"
                "try{if(window.__fnosTvNoKbd===true)return 'NOKBD';}catch(e){}"
                "return 'NOT';})()")


def ok_probe_needs_keyboard(res):
    """OK 探测结果 → 是否还要弹虚拟键盘。

    只有页面明确回 HANDLED / NOKBD 才算「有人管」，其余（含探测没回话）
    一律按老规矩弹键盘——宁可多弹一次，也不能让网页表单没法输入。
    """
    val = str(res if res is not None else "").strip().strip('\'"')
    if not val:
        return True
    return val == "NOT"

# 遥控器「三条横线」菜单键：不同遥控器发的 keysym 不一样（Menu / XF86MenuKB /
# MenuPB / Tools 都见过），所以全部收进来，统一当「应用内菜单」。
MENU_KEYS = (Qt.Key.Key_Menu, Qt.Key.Key_MenuKB, Qt.Key.Key_MenuPB,
             Qt.Key.Key_Tools, Qt.Key.Key_TopMenu)


def _field_nav_js(direction):
    """生成「焦点移到上/下一个表单字段」的页面脚本（direction ∈ {up,down}）。

    为什么要专门造这个：遥控器只有方向键 + OK，没有 Tab。浏览器原生在单行
    `input` 里按 Down 的默认动作是「光标移到行尾」，焦点纹丝不动，于是密码
    框永远进不去。TV 的既定语义就是 Down=下一格、Up=上一格，所以这件事必须
    有人替浏览器做。

    只在「拿不到页面帮助」时才用它（见 eventFilter 里的调用点判断）：TV 内容页
    由注入层做同一件事，重复执行会一次跳两格。

    取的是**可见且可编辑**的字段，按 DOM 顺序首尾相接（最后一个再按 Down 回到
    第一个），和注入层、tv_login_helper 的过滤器保持同一套口径。
    """
    return (
        "(function(){"
        "var dir=" + json.dumps(direction) + ";"
        "var ins=[].slice.call(document.querySelectorAll('input,textarea,select'))"
        ".filter(function(e){return e.offsetWidth>0&&e.offsetHeight>0"
        "&&e.type!=='hidden'&&e.type!=='checkbox'&&e.type!=='radio'"
        "&&!e.disabled&&!e.readOnly;});"
        "if(ins.length<2){return 'NONE';}"          # 单字段没有「下一个」
        "var a=document.activeElement,i=ins.indexOf(a);"
        "if(i<0){i=(dir==='up')?0:-1;}"             # 焦点不在字段上：从边界进
        "var n=(dir==='up')?i-1:i+1;"
        "if(n<0){n=ins.length-1;}"
        "if(n>=ins.length){n=0;}"
        "var t=ins[n];"
        "try{t.focus({preventScroll:false});}catch(e){}"
        "try{t.scrollIntoView({block:'center'});}catch(e){}"
        "return 'DONE';})()"
    )


def route_key(page, kbd_visible, key, mods=Qt.KeyboardModifier.NoModifier):
    """唯一的按键路由表：page ∈ {home,list,web}。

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

    if page == "web":
        if (mods & Qt.KeyboardModifier.AltModifier) and key == Qt.Key.Key_Left:
            return Action.WEB_BACK
        if key in ESC_KEYS:
            # 键盘开着先关键盘，再按才退出应用（层式语义，绝不能一次退到底）
            return Action.KBD_CLOSE if kbd_visible else Action.BACK
        if kbd_visible:
            return Action.KBD_FORWARD
        if key in OK_KEYS:
            # 审计 #2：应用页 OK/Return 一律唤出虚拟键盘（单测契约
            # test_route_table[web-False-Key_Return-KBD_OPEN] 钉死的行为）。
            # 曾改为「交给网页原生处理」，但真机上焦点探测不可靠，用户按 OK
            # 得不到任何反馈；输入完成后按「完成」收键盘，网页按钮仍可再按
            # OK 点击（KBD_FORWARD 不拦截网页自己的 click 事件链）。
            return Action.KBD_OPEN
        if key == Qt.Key.Key_F11:
            return Action.TOGGLE_FULL
        # 应用页内方向键由启动器拦截，不再传给 Chromium：
        # 上下键只移动焦点/翻页，不调音量；左右键短按移动焦点，长按快进快退。
        if key == Qt.Key.Key_Up:
            return Action.NAV_UP
        if key == Qt.Key.Key_Down:
            return Action.NAV_DOWN
        if key == Qt.Key.Key_Left:
            return Action.NAV_LEFT
        if key == Qt.Key.Key_Right:
            return Action.NAV_RIGHT
        # Space/媒体键一律放行，由 Chromium 原生处理（播放/暂停等）
        return Action.PASS

    if page == "list":
        if kbd_visible and key in ESC_KEYS:
            return Action.KBD_CLOSE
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
    # 虚拟键盘可能因为异步探测在页面已经切走后残留下来（真实 bug 反馈：
    # 回到首页后键盘还在，且怎么按都关不掉）。所以任何页面只要键盘开着，
    # ESC/返回键都先关键盘。
    if kbd_visible and key in ESC_KEYS:
        return Action.KBD_CLOSE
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
