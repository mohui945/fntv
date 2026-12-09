"""D 组：应用内（WebEngine）。

这一组的核心问题是：遥控器按键有没有**真的到达网页**。
1.5.x 曾用 dispatchEvent 伪造 KeyboardEvent——没有默认动作、没有 keyCode，
页面滚不动、老前端也不认。这里用两个硬判据：
- 原生滚动：window.scrollY > 0；
- 页面自己的 keydown 监听器真的收到（页面把 e.key 写进 title，从 /state 读）。
"""
import time


def _open(tv):
    st = tv.open_first_app()
    # 不能只等 loading 变 false：loadStarted 可能还没触发，那一瞬间 loading
    # 还是上一页留下的 false，于是「等加载完成」立刻返回、读到一张空白文档
    # （实测残影：active=BODY、title=''、vh=30，随后断言全红，单跑又全绿）。
    # 用页面自己的 title 当判据 —— 它只在文档真的解析出来之后才存在。
    tv.wait_state(lambda s: (s.get("web") or {}).get("title") == "TV 测试页",
                  what="测试页就绪")
    return st


def _tab_off_input(tv, limit=6):
    """把 DOM 焦点从输入框挪开，返回 web 状态。

    为什么非得挪：焦点在输入框里时，上下键是「切表单字段」——遥控器的既定
    语义（登录页 账号→密码 靠的就是它），由外壳接管，页面收不到 `keydown`、
    也不会原生滚动。要验证「按键真的到达 DOM」「页面能原生滚动」这两个契约，
    前提就是焦点不在输入框里。

    不用鼠标点击：xdotool 会给 X 服务器留下指针位置和焦点状态，污染后面共用
    同一个启动器会话的用例（实测会让键盘用例和长按 seek 用例连锁失败）。
    """
    for _ in range(limit):
        if (tv.state().get("web") or {}).get("active") != "INPUT":
            break
        tv.key("Tab", settle=0.2)
    return tv.state().get("web") or {}


def test_direction_keys_reach_page(tv):
    _open(tv)
    _tab_off_input(tv)        # 焦点在输入框时上下键归外壳（切字段），见上
    tv.key("Down")
    st = tv.state()
    assert "ArrowDown" in (st.get("web", {}).get("title") or ""), \
        "方向键没有到达网页 DOM：%s" % st.get("web")


def test_direction_keys_scroll_natively(tv):
    """方向键必须交给 Chromium，页面才能原生滚动（伪造事件不会滚）。

    这里有个必须说清的前置条件：DOM 焦点在 <input> 里时，上下键归**外壳**
    （遥控器语义 = 切上一个/下一个表单字段，见 test_kbd.py 那条登录用例），
    页面既收不到 keydown 也不会滚——这是设计，不是 bug。测试页给 #user 加了
    autofocus，所以这条用例分两半测：

      1. 焦点在输入框：方向键不该滚动（防止有人为了让它「变绿」去强滚）；
      2. 焦点离开输入框（Tab 到页面按钮）：方向键必须真的滚起来（证明按键是
         原生投递给 Chromium 的，而不是被启动器吞掉后用 JS 伪造的）。
    """
    _open(tv)
    w = tv.state().get("web") or {}
    assert w.get("active") == "INPUT", "测试页的 autofocus 输入框本该拿到焦点：%s" % w

    tv.key("Down", repeat=3, settle=0.15)
    y_input = tv.state().get("web", {}).get("y", 0)
    assert y_input == 0, \
        ("焦点在输入框里时方向键不该滚动页面（浏览器标准行为），"
         "实际 scrollY=%s；说明有人在 JS 里强滚了" % y_input)

    # 用 Tab 把 DOM 焦点从输入框挪到页面按钮上，再测原生滚动。
    # 不要用鼠标点击：鼠标会给 X 服务器留下指针位置/焦点状态，污染后面共用
    # 同一个启动器会话的用例（实测会让键盘用例和长按 seek 用例连锁失败）。
    w = _tab_off_input(tv)
    assert w.get("active") == "BUTTON", \
        "Tab 应把焦点移到页面按钮：%s" % w

    tv.key("Down", repeat=3, settle=0.2)
    y = tv.state().get("web", {}).get("y", 0)
    assert y > 0, ("方向键没有触发原生滚动（scrollY=%s）；"
                   "伪造事件不会滚，必须交给 Chromium" % y)


def test_ok_does_not_leak_into_page(tv):
    """OK/Enter 归启动器（弹键盘），不能让网页同时收到回车触发提交。"""
    _open(tv)
    tv.key("Return")
    tv.wait_state(lambda s: s.get("kbd") is True, what="键盘弹出")
    assert tv.alive()


def test_alert_does_not_block_kiosk(tv):
    """kiosk 里没有鼠标：原生 alert 对话框一弹出来就没人能关，会卡死桌面。"""
    _open(tv)
    t0 = time.time()
    tv.key("F2")
    st = tv.state()          # 事件循环被模态框阻塞时这里会超时返回 {}
    assert st, "按 F2 触发 alert 后状态口无响应（疑似原生模态框阻塞了事件循环）"
    assert st["page"] == "web"
    assert time.time() - t0 < 3
    tv.assert_alive()


def test_window_open_keeps_single_view(tv):
    """target=_blank/window.open 在 kiosk 里只能留在本视图（不能空白页）。"""
    _open(tv)
    tv.key("F3")
    for _ in range(20):
        st = tv.state()
        if "#opened" in st.get("url", ""):
            break
        time.sleep(0.2)
    st = tv.state()
    assert "#opened" in st["url"], "window.open 没有落到当前视图：%s" % st["url"]
    assert st["page"] == "web"
    tv.assert_alive()
    tv.assert_not_black(tv.shot("D-window-open"))


def test_escape_then_enter_race(tv):
    """Esc 回主页有 300ms 延迟清空网页；这期间立刻 Enter 不能黑屏。"""
    _open(tv)
    tv.key("Escape", settle=0.05)
    tv.key("Return", settle=0.05)
    time.sleep(1.5)
    st = tv.state()
    assert st["page"] in ("home", "web")
    tv.assert_alive()
    tv.assert_not_black(tv.shot("D-race"), min_mean=15)
    tv.go_home()


def test_enter_exit_loop_no_leak(tv):
    """反复进出应用：进程要活、内存不能一路涨（WebEngine 子进程容易漏）。

    退出按设计要 Esc 两次（第一次弹「再按一次返回退出」的确认，2 秒内有效），
    所以这里走 go_home()——它按同一套语义反复 Esc 直到真回到主页。早先只按
    一次就断言回主页，等于把「确认框」当成 bug 报。
    """
    tv.go_home()
    base = tv.rss_mb()
    for _ in range(8):
        tv.open_first_app()
        tv.wait_state(lambda s: not s.get("loading"), what="网页加载完成")
        tv.go_home()
    tv.assert_alive()
    tv.assert_no_traceback()
    grown = tv.rss_mb() - base
    assert grown < 300, "反复进出应用后内存涨了 %.0f MB（疑似泄漏）" % grown


def test_back_after_home_does_not_break(tv):
    """主页/列表页按 Esc 不能把网页重新调出来。"""
    tv.go_home()
    for _ in range(3):
        tv.key("Escape", settle=0.1)
    st = tv.state()
    assert st["page"] == "home"
    tv.key("Down")
    tv.wait_state(lambda s: s.get("page") == "list", what="列表页")
    tv.key("Escape")
    tv.wait_state(lambda s: s.get("page") == "home", what="回主页")
    tv.assert_alive()
