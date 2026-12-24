"""遥控器上下键切表单字段 + 方向键接管范围的契约测试。

为什么单独有这一组：这两条能力此前是**白捡**的 —— e2e 测试页
（`127.0.0.1:<随机端口>/index.html`）恰好被 `tv_inject.js` 误注入，注入层
替启动器做了字段切换，于是「Down 从账号到密码」看起来一直是对的。把注入
作用域收紧到真正的 TV 页之后真相才露出来：真机登录页 `https://<nas>/login`
上按 Down **到不了密码框** —— 注入层在 /login 直接 return，tv_login_helper
只负责填表，启动器又把「焦点在输入框」的按键一律放行给浏览器，而浏览器原生
在单行 input 里按 Down 只是把光标挪到行尾。

所以这两件事必须由外壳层做，并且要有测试钉住，不能再让 e2e 测试页的偶然
被注入掩盖一遍。
"""
import json
import re
import shutil
import subprocess

import pytest

LAUNCHER = "app/server/fnos-tv-launcher.py"
INPUT = "app/server/fnos_tv_launcher_input.py"


def _read(rel=LAUNCHER):
    from pathlib import Path
    root = Path(__file__).resolve().parents[3]
    return (root / rel).read_text(encoding="utf-8")


def _src():
    return _read(LAUNCHER)


def _region(start_marker, end_marker, rel=LAUNCHER):
    src = _read(rel)
    start = src.index(start_marker)
    return src[start:src.index(end_marker, start)]


# ---------------------------------------------------------------- JS 本身

def test_field_nav_js_is_valid_javascript(tvmod):
    """生成的脚本必须真能被 JS 引擎解析 —— 它是一大串字符串拼接，
    少一个括号在 Python 侧完全看不出来（只会安静地什么都不发生）。"""
    node = shutil.which("node")
    if not node:
        pytest.skip("没有 node，跳过 JS 语法校验")
    for direction in ("up", "down"):
        js = tvmod._field_nav_js(direction)
        # new Function() 只编译不执行：够语法校验，也不会真的去碰 DOM
        r = subprocess.run([node, "-e", "new Function(%s)" % json.dumps(js)],
                           capture_output=True, text=True, timeout=20)
        assert r.returncode == 0, "方向 %r 的脚本语法错误：%s" % (direction, r.stderr)


def test_field_nav_js_moves_to_next_and_wraps(tvmod):
    """Down 取 i+1、Up 取 i-1，两端首尾相接。

    首尾相接不是花活：登录页只有「账号 / 密码」两格，用户在密码框按 Down
    应该回到账号（TV 上的既有语义，注入层和它一致），而不是卡死在原地。
    """
    down = tvmod._field_nav_js("down")
    up = tvmod._field_nav_js("up")
    assert 'var dir="down";' in down
    assert 'var dir="up";' in up
    for js in (down, up):
        assert "ins.length-1" in js and "n>=ins.length" in js, "缺少首尾环绕"
        assert "t.focus(" in js and "scrollIntoView(" in js


def test_field_nav_js_leaves_single_field_alone(tvmod):
    """只有一个字段的表单不该被吞：没有「下一个」可去，交回原生处理。"""
    assert "'NONE'" in tvmod._field_nav_js("down")
    assert "if(ins.length<2){return 'NONE';}" in _read(INPUT)


def test_field_nav_js_uses_same_filter_as_inject(tvmod):
    """字段过滤器要和注入层同一套口径，否则同一个页面上两套行为。

    注入层过滤：可见 + 非 hidden/checkbox/radio + 未 disabled/readonly。
    """
    js = tvmod._field_nav_js("down")
    for needle in ("offsetWidth>0", "offsetHeight>0", "e.type!=='hidden'",
                   "e.type!=='checkbox'", "e.type!=='radio'",
                   "!e.disabled", "!e.readOnly"):
        assert needle in js, "字段过滤器缺少 %r" % needle


# ------------------------------------------------- 按键归属（源码契约）

def test_input_focus_updown_is_consumed_by_launcher(tvmod):
    """焦点在输入框时：左右放行（光标），上下必须被启动器接管。

    如果这里退化成「方向键全部 return False」，Down 就只是把光标移到行尾，
    密码框永远进不去 —— 这正是收窄注入范围后暴露的真机行为。
    """
    body = _region("def _handle_web_field_nav(self, key):",
                   "def _handle_web_ok_probe(self):")
    assert "_field_nav_js" in body, "输入框内没有做字段导航"
    assert "return True" in body, "上下键没有被接管（会被原生当成光标移动）"
    early = re.findall(r"if key in \(Qt\.Key\.Key_Left, Qt\.Key\.Key_Right\):\s*\n\s*return False",
                       body)
    assert early, "左右键应单独放行给浏览器原生"


def test_field_nav_skipped_on_pages_that_handle_it_themselves(tvmod):
    """TV 内容页 / 8766 / 8767 由页面自己切字段，启动器不能再切一遍。

    两边都做的话一次 Down 跳两格（登录页只有两个字段，等于原地不动），
    排查起来非常费劲。
    """
    body = _region("def _handle_web_field_nav(self, key):",
                   "def _handle_web_ok_probe(self):")
    assert "_is_tv_key_page()" in body, "TV 内容页没有排除（会和注入层双跳）"
    assert "_is_tv_album_page(url)" in body, "相册/云盘页没有排除（会和页面双跳）"


def test_vertical_gate_only_covers_up_and_down(tvmod):
    """接管范围的闸只拦上下键；左右键必须继续走页面 API。

    左右键不触发滚动，语义是「焦点移动 / 快进快退」。一并拦掉的后果是：
    任何不在 TV 白名单里的播放页（e2e 用本地 HTTP 服务器扮演的那种）按住
    左右再也快进不了 —— 那不是加固，是把功能砍了（实测 e2e 两条长按用例
    当场归零）。
    """
    body = _region("def _handle_web_nav_key(self, key, name, is_auto):",
                   "def _ask_page(self")
    assert "key in (Qt.Key.Key_Up, Qt.Key.Key_Down)" in body, "闸没有限定成上下键"
    assert "not self._is_tv_key_page()" in body
    # 反面：不允许存在「四个方向一律放行」的裸判定
    assert "if not self._is_tv_key_page():" not in body, \
        "这里退回了「方向键整体放行」，左右键的快进会被一起砍掉"


def test_active_tag_sampled_fast_enough_for_keypress(tvmod):
    """焦点标签的采样间隔必须小于一次按键的间隔。

    这个 tag 是「焦点是否在输入框」唯一的同步信号：2 秒采样意味着
    「刚点进输入框就按 Down」会被当成普通网页放行给浏览器，用户得再按一次
    才有反应。只校验上界，不锁死具体数值。
    """
    src = _src()
    m = re.search(r"_active_tag_timer\.setInterval\((\d+)\)", src)
    assert m, "找不到焦点标签采样定时器"
    assert int(m.group(1)) <= 500, "采样间隔 %sms 太长，按键会用到过期判定" % m.group(1)
