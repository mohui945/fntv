# -*- coding: utf-8 -*-
"""播放中的按键映射：自有遥控逻辑的应用（1.9.66）。

用户报：「你再看一下播放过程中这些按键的映射对不对？」

真机（光鸭 127.0.0.1:8767，CDP 实测 `__fnosTvPlayerRemote.onKey` 四个键全 false）：
  ← →  不快进快退（被启动器拦成焦点导航）
  ↑ ↓  不呼出侧边菜单
  OK   弹虚拟键盘（route_key 里 web 页的 OK 一律 KBD_OPEN）
  返回 不退播放器，直接退整个应用（BACK_PROBE_JS 问不到人）

根因：光鸭 preview.js 自己有一套完整按键处理（document 捕获阶段 keydown），
但启动器在网页页里先把方向键拦下来问 tv_player_remote，而那个模块对
8765/8766/8767 直接 `return false` —— 于是键既没被遥控层处理，也没送到页面。

修法两处：
  1. tv_player_remote.js：自有遥控应用在**它自己的播放器开着**时，把语义键
     翻译成真实 KeyboardEvent 派发给页面，由页面自己处理；没开播放器就
     照旧 return false，焦点导航不受影响。
  2. launcher：OK 先问播放器层（PLAYER_OK_JS），没人认领才弹虚拟键盘。
"""
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
REMOTE_JS = REPO / "app" / "server" / "tv_player_remote.js"


@pytest.fixture(scope="module")
def L(tvmod):
    return tvmod


@pytest.fixture(scope="module")
def remote_src():
    return REMOTE_JS.read_text(encoding="utf-8")


# ---------------------------------------------------------------- 遥控层 JS

def test_own_remote_hosts_still_covered(remote_src):
    """自有遥控应用名单只能来自契约包，JS 里不许再写端口字面量。

    2.7.x 把名单从 `tv_player_remote.js` 的 `/(8765|8766|8767)/` 搬进
    `fntv_contracts/ports.OWN_REMOTE`，由启动器随 `__FNTV_PORTS.ownRemote`
    下发；这里守两件事：JS 读注入值，契约里三个自有后端都在名单上。
    """
    import sys as _sys
    _sys.path.insert(0, str(REPO / "app" / "lib"))
    from fntv_contracts import ports as CPORTS
    assert "OWN_REMOTE_HOST" in remote_src
    assert "__FNTV_PORTS" in remote_src and "ownRemote" in remote_src
    tail = remote_src.split("OWN_REMOTE_HOST", 1)[1][:120]
    for port in (CPORTS.LIVE, CPORTS.ALBUM, CPORTS.GUANGYA):
        assert str(port) not in tail, "JS 里还在写端口字面量：%s" % port
        assert port in CPORTS.OWN_REMOTE, port


def test_own_remote_key_map(remote_src):
    """语义键 -> 真实键名，必须是页面自己认的那一套。"""
    for pair in ('up: "ArrowUp"', 'down: "ArrowDown"',
                 'left: "ArrowLeft"', 'right: "ArrowRight"',
                 'ok: "Enter"', 'back: "Escape"'):
        assert pair in remote_src, pair


def test_own_remote_redispatch_is_real_keydown(remote_src):
    """必须是 KeyboardEvent('keydown') 且 bubbles —— 页面监听挂在 document 上。"""
    assert 'new KeyboardEvent("keydown"' in remote_src
    assert "bubbles: true" in remote_src
    assert "dispatchEvent(ev)" in remote_src


def test_own_remote_only_when_own_player_open(remote_src):
    """播放器没开时必须 return false，否则云盘文件列表的方向键导航会死。"""
    assert "function ownPlayerOpen" in remote_src
    assert ".pv-overlay" in remote_src, "光鸭播放器根节点"
    body = remote_src[remote_src.index("function onKey"):]
    head = body[:500]
    assert re.search(r"if\s*\(\s*!ownPlayerOpen\(\)\s*\)\s*(return false|\{)", head), \
        "onKey 里没有「播放器没开就放行」的分支"


def test_own_remote_old_short_circuit_removed(remote_src):
    """回归守卫：以前命中 8765/8766/8767 就一刀切 return false，
    正是它让光鸭播放器收不到任何遥控键。"""
    flat = re.sub(r"\s+", "", remote_src)
    assert "test(location.host))returnfalse;" not in flat, \
        "旧的「命中即 return false」写法还在，播放器仍然收不到键"


# ---------------------------------------------------------------- 启动器

def test_ok_asks_player_first(L):
    """OK 必须先问播放器层，不能直接弹键盘。"""
    js = L.PLAYER_OK_JS
    assert "__fnosTvPlayerRemote" in js
    assert "onKey('ok')" in js
    assert "HANDLED" in js and "NOT" in js


def test_ok_probe_ignores_focus_layer(L):
    """只问播放器层：ASK_JS 的 __fnosTVNative 分支会把 ok 当 move(0,1) 吃掉，
    复用它会害得普通网页表单再也唤不出虚拟键盘。"""
    js = L.PLAYER_OK_JS
    assert "__fnosTVNative" not in js


def test_ok_has_keyboard_fallback(L):
    """播放器不认领时仍要弹键盘 —— 否则网页输入框就再也输入不了了。"""
    src = Path(L.__file__).read_text(encoding="utf-8")
    body = src[src.index("def _kbd_open_or_player"):]
    body = body[:900]
    assert "_kbd_open()" in body, "缺虚拟键盘兜底"


def test_kbd_open_routes_through_player_probe(L):
    src = Path(L.__file__).read_text(encoding="utf-8")
    body = src[src.index("def _run(self, action"):]
    assert "_kbd_open_or_player()" in body[:4000]


def test_local_app_back_asks_player_first(L):
    """8766/8767 的返回键必须逐级退：播放器 -> 应用层级钩子 -> 桌面。

    光鸭 preview.js 的 wrapTvBack() 是一次性守卫，而 index.html 里 preview.js
    排在 app.js 之前，首屏执行时 window.__tvBack 还没定义 -> 守卫直接跳过、
    之后再也不会补（真机实测：刚加载完 __tvBack 是 433 字符的原始版本）。
    只有 openPreview 里再调一次 wrapTvBack 才补上，所以「播放器开着时
    __tvBack 会关播放器」是运气，不能当作契约。这里断言启动器自己先把 back
    翻成 Escape 交给 preview.js 的 onKeyDown（它内部有 侧栏/菜单/关窗 分层）。
    """
    src = Path(L.__file__).read_text(encoding="utf-8")
    start = src.index("def _fire_local_back")
    # 切到「派发这一下」为止，再**剔掉注释行**：注释里本来就会写
    # window.__tvBack() 和预处理顺序，混在一起做 index() 会得到假结论
    # （曾出现 784 < 341 的假失败），而且注释一改长就会顶掉固定长度切片。
    stop = src.index("QTimer.singleShot(0, _fire_local_back)", start)
    body = "\n".join(
        ln for ln in src[start:stop].splitlines()
        if ln.strip() and not ln.strip().startswith("#"))
    assert "__fnosTvPlayerRemote" in body, "返回键没有先问播放器层"
    assert "onKey('back')" in body
    assert "__tvBack" in body, "应用自己的层级返回钩子丢了"
    js_player = 'try{var r=window.__fnosTvPlayerRemote;'
    js_appback = 'try{return window.__tvBack ?'
    assert js_player in body, "播放器探针的 JS 字面量不见了"
    assert js_appback in body, "应用层级返回探针的 JS 字面量不见了"
    assert body.index(js_player) < body.index(js_appback), \
        "必须播放器优先：否则播放中按返回会直接退应用"
