"""B/C 组：主页与应用列表页的"随意按"。

判据不是"看起来对"，而是三条不变量：
1. 进程活着、日志无 traceback；
2. 任意时刻有且只有一个焦点，且焦点在当前页的按钮上；
3. 任何状态都能靠 Esc/上键回到主页（不留焦点陷阱）。
"""
import pytest


def _names(st):
    return st.get("focus") or ""


def test_list_grid_moves(tv):
    tv.go_home()
    tv.key("Down")
    tv.wait_state(lambda s: s.get("page") == "list", what="列表页")
    seen = {_names(tv.state())}
    for k in ("Right", "Right", "Down", "Down", "Left", "Up", "Up"):
        tv.key(k, settle=0.15)
        assert tv.alive(), "列表页按 %s 后进程死亡" % k
        seen.add(_names(tv.state()))
    assert len(seen) >= 3, "列表页焦点没有真正移动：%s" % seen
    tv.assert_no_traceback()


def test_list_up_at_top_returns_home(tv):
    tv.go_home()
    tv.key("Down")
    tv.wait_state(lambda s: s.get("page") == "list", what="列表页")
    tv.key("Up")
    st = tv.wait_state(lambda s: s.get("page") == "home", what="顶部上键回主页")
    assert st["focus"] == "测试页"


def test_list_down_at_bottom_stays(tv):
    tv.go_home()
    tv.key("Down")
    tv.wait_state(lambda s: s.get("page") == "list", what="列表页")
    tv.key("Down", repeat=5, settle=0.15)
    st = tv.state()
    assert st["page"] == "list", "底部再按下键不能把焦点掉出网格"
    assert st["focus"], "底线处焦点不能丢"
    before = st["focus"]
    tv.key("Down", settle=0.2)
    assert tv.state()["focus"] == before, "已经到底还继续移动"


def test_list_rapid_keys_no_crash(tv):
    tv.go_home()
    tv.key("Down")
    tv.wait_state(lambda s: s.get("page") == "list", what="列表页")
    for k in ["Right", "Left", "Down", "Up"] * 15:
        tv.key(k, settle=0.03)
    tv.assert_alive()
    tv.assert_no_traceback()
    tv.key("Escape")
    st = tv.wait_state(lambda s: s.get("page") == "home", what="连按后仍能回主页")
    assert st["page"] == "home"


def test_list_enter_opens_focused_entry(tv):
    tv.go_home()
    tv.key("Down")
    tv.wait_state(lambda s: s.get("page") == "list", what="列表页")
    tv.key("Right", repeat=2, settle=0.15)      # 第三项
    st = tv.state()
    assert st["focus"] == "第三页", st["focus"]
    tv.key("Return")
    st = tv.wait_state(lambda s: s.get("page") == "web", what="列表页打开应用")
    assert "#3" in st["url"], "打开的不是聚焦的那一项：%s" % st["url"]


@pytest.mark.parametrize("key,expect", [
    ("Page_Up", "home"),
])
def test_list_pageup_returns_home(tv, key, expect):
    """README 声称支持 PageUp/PageDown，代码必须真的实现（文档-代码一致性）。"""
    tv.go_home()
    tv.key("Down")
    tv.wait_state(lambda s: s.get("page") == "list", what="列表页")
    tv.key(key)
    st = tv.wait_state(lambda s: s.get("page") == expect, what="PageUp 回主页")
    assert st["page"] == expect


def test_home_pagedown_opens_list(tv):
    tv.go_home()
    tv.key("Page_Down")
    st = tv.wait_state(lambda s: s.get("page") == "list", what="PageDown 进列表")
    assert st["page"] == "list"


def test_focus_always_exists_on_home(tv):
    tv.go_home()
    for k in ("Up", "Up", "Escape", "Left", "Right"):
        tv.key(k, settle=0.15)
        st = tv.state()
        assert st["page"] == "home", "主页按 %s 后不该换页" % k
        assert st["focus"], "主页按 %s 后焦点丢失（界面无高亮 = 用户以为按键坏了）" % k
