"""A 组：冒烟闸门。这 10 条不绿，后面的用例结果没有意义。

每条用例都对应一次真机事故：
A-01 首帧黑屏 / A-02 焦点丢 / A-03 列表进不去 / A-04 列表按键崩溃（1.5.40）
A-05 Esc 回主页崩溃 / A-06 Enter 打不开应用（stack 未加 web）
A-07 回主页黑屏（300ms 竞态）/ A-08 OK 无反应 / A-09 键盘关不掉（QShortcut 抢 Esc）
A-10 进程异常
"""
import time


def test_A01_home_renders_with_focus(tv):
    st = tv.focus_first()
    assert st["page"] == "home"
    # 6 项测试清单 + 启动器恒定并进来的「语音助手」入口（见 _build_home 的
    # catalog = filter_available(...) + [VOICE_APP]）。它会出现在「全部应用」里，
    # 但不占首页卡片。
    assert st["apps"] == 7, "清单 6 项 + 语音助手入口，实际 %d" % st["apps"]
    assert st["focus"] == "测试页", "首帧焦点应在第一张卡片，实际 %r" % st["focus"]
    shot = tv.shot("A01-home")
    tv.assert_not_black(shot, min_mean=20)
    tv.assert_focus_visible(shot)


def test_A02_home_left_right_bounded(tv):
    tv.focus_first()
    shot = tv.shot("A02-before")
    st = tv.state()
    assert (st["tiles"], st["apps"]) == (5, 7), \
        "主页只放 5 张卡，第 6 个（含语音助手）进全部应用（实际 tiles=%d apps=%d）" \
        % (st["tiles"], st["apps"])
    tv.key("Right", repeat=20, delay=25, settle=0.3)
    st = tv.state()
    assert st["focus"] == "第五页", "右键连按应停在最后一张卡片，实际 %r" % st["focus"]
    shot_last = tv.shot("A02-at-last")
    tv.key("Left", repeat=20, delay=25, settle=0.3)
    st = tv.state()
    assert st["focus"] == "测试页", "左键连按应停在第一张卡片，实际 %r" % st["focus"]
    tv.assert_alive()
    tv.assert_no_traceback()
    # 焦点确实动过（不是一直画在第一张卡上）
    assert tv.diff(shot, shot_last) > 0.5, "焦点移动没有改变画面（高亮没跟手）"


def test_A03_down_opens_list(tv):
    tv.go_home()
    tv.key("Down")
    st = tv.wait_state(lambda s: s.get("page") == "list", what="进入列表页")
    assert st["focus"] == "测试页"
    tv.assert_not_black(tv.shot("A03-list"))


def test_A04_list_four_directions_no_crash(tv):
    tv.go_home()
    tv.key("Down")
    tv.wait_state(lambda s: s.get("page") == "list", what="列表页")
    for _ in range(5):
        for k in ("Right", "Down", "Left", "Up"):
            tv.key(k, settle=0.12)
            tv.assert_alive()
    tv.assert_no_traceback()
    st = tv.state()
    assert st["page"] in ("home", "list")


def test_A05_escape_returns_home(tv):
    tv.go_home()
    tv.key("Down")
    tv.wait_state(lambda s: s.get("page") == "list", what="列表页")
    tv.key("Escape")
    st = tv.wait_state(lambda s: s.get("page") == "home", what="Esc 回主页")
    assert st["focus"] == "测试页"
    shot = tv.shot("A05-home-again")
    tv.assert_not_black(shot)
    tv.assert_focus_visible(shot)


def test_A06_enter_opens_web(tv):
    st = tv.open_first_app()
    assert st["page"] == "web"
    assert st["url"].endswith("index.html"), st["url"]
    tv.wait_state(lambda s: not s.get("loading"), what="网页加载完成")
    shot = tv.shot("A06-web")
    tv.assert_not_black(shot, min_mean=15)


def test_A07_escape_from_web_returns_home(tv):
    """应用页返回桌面是**两步**：先提示「再按一次返回键退出」，2 秒内再按才退出。

    这是 `_exit_confirm_show()` 的刻意设计（防误触退出），用例以前只按一次
    Esc 就等页面变 home，必然超时——是断言与设计不一致，不是启动器不返回。
    真机实测：第一次 Esc 只出提示，第二次 Esc 才回桌面。
    """
    tv.open_first_app()
    tv.wait_state(lambda s: not s.get("loading"), what="网页加载完成")
    tv.key("Escape")
    st = tv.state()
    assert st["page"] == "web", "第一次 Esc 不该直接退出应用（防误触确认）"
    tv.key("Escape")                     # 2 秒内第二次 = 确认退出
    st = tv.wait_state(lambda s: s.get("page") == "home", what="第二次 Esc 回主页")
    assert not st["kbd"]
    time.sleep(0.6)   # 跨过 300ms 的 about:blank 延迟清空
    st = tv.state()
    assert st["page"] == "home", "延迟清空网页把首页盖掉了（黑屏竞态）"
    shot = tv.shot("A07-home-after-web")
    tv.assert_not_black(shot, min_mean=20)


def _focus_input(tv):
    """让输入框**确定**拿到焦点再按 OK。

    坑：`loading` 变 false 不等于页面焦点已就绪。QtWebEngine 的 autofocus
    比 loading 标志更晚落到 DOM 上，此时按 OK，启动器探测到
    `document.activeElement` 还是 BODY，于是**正确地**不弹键盘——面板行为
    没问题，是用例的起点没准备好（实测加 1.5s 等待后 active=INPUT、键盘弹开）。
    测试页自带 F4 = 清空并聚焦用户名框（见 page/index.html），用它把前置
    条件变成确定事件，别赌时序。
    """
    tv.key("F4")
    return tv.wait_state(lambda s: s.get("web", {}).get("active") == "INPUT",
                         what="输入框获得焦点")


def test_A08_ok_opens_keyboard(tv):
    tv.open_first_app()
    tv.wait_state(lambda s: not s.get("loading"), what="网页加载完成")
    _focus_input(tv)
    tv.key("Return")
    st = tv.wait_state(lambda s: s.get("kbd") is True, what="OK 唤出键盘")
    assert st["page"] == "web"
    tv.assert_not_black(tv.shot("A08-kbd"))


def test_A09_escape_closes_keyboard_only(tv):
    tv.open_first_app()
    tv.wait_state(lambda s: not s.get("loading"), what="网页加载完成")
    _focus_input(tv)          # 同 A08：焦点必须先真的在输入框上
    tv.key("Return")
    tv.wait_state(lambda s: s.get("kbd") is True, what="键盘弹出")
    tv.key("Escape")
    st = tv.wait_state(lambda s: s.get("kbd") is False, what="Esc 收起键盘")
    assert st["page"] == "web", "Esc 只应收起键盘，不能一起退出应用（实际 page=%s）" % st["page"]


def test_A10_no_traceback_across_flow(tv):
    tv.assert_alive()
    tv.assert_no_traceback()
