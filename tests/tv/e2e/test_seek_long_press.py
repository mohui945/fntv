"""左右键长按 seek 的真机链路回归（真实 X 按键 -> Qt -> launcher -> 页面）。

为什么必须有这一层：`tests/tv/unit/test_long_press_autorepeat.py` 用假事件
覆盖了状态机，但它测不到两件只有真环境才会暴露的事：

1. **XKB 的自动重复是 release+press 成对发的**。单元测试里"按住"是我们
   手动喂 press；真机上每一轮还夹一个 `KeyRelease(isAutoRepeat=True)`。
   把那个伪 keyup 当成松手，就会清掉长按状态、停掉连发定时器。
   实测（Xvfb + XTest，`/tmp/arprobe.py`）：
       0.660 RELEASE autorep=True
       0.660 PRESS   autorep=True
       0.700 RELEASE autorep=True   ← 每 40ms 一对
   …最后 1.500 RELEASE autorep=False 才是真松手。

2. **导航探针是异步的**。短按时 KeyRelease 往往先于探针回调到达，
   探针随后 `start(500)` → 短按一次变成"永久快进"。

两个 bug 在真机上都是"看画面"发现的（短按跳到片尾 / 按住只跳 5 秒），
所以这里也用画面 + currentTime 双通道断言。

会话复用：不另起启动器。启动器把 CDP 固定绑在 127.0.0.1:9333 上，
再起一个实例会和既有会话抢端口，连带把别的模块的 CDP 断言全部搞错
（实测：全量跑时 17 条 e2e 被带红，单独跑全绿）。所以这里复用 conftest
的会话，用 CDP 把当前页面导航到 seek 测试页，收尾再回到首页。

- A：短按一次不许引发任何 seek（P2-13 回归，需占住渲染线程复刻真机时序）
- B：按住 2 秒必须连跳很多步（P2-14 回归）
- C：松手立刻停（真 keyup 必须收尾）
"""
import time

import pytest


@pytest.fixture()
def seek_page(tv):
    """把当前应用页导航到 seek 测试页；结束后回首页，不污染其他模块。"""
    tv.open_first_app()
    tv.wait_state(lambda s: not s.get("loading"), what="应用页加载")
    # 用 location.replace 而不是 location.href：不往网页历史里塞条目。
    # 塞了之后 Esc 会去 web.back() 而不是走「再按一次返回退出」的确认流程，
    # 收尾的 go_home() 就会卡在 web 页出不来（历史里有 seek.html 的上一级）。
    _cdp().one_rpc(
        "location.replace('http://127.0.0.1:%d/seek.html'); 1" % tv.http_port)
    deadline = time.time() + 10
    while time.time() < deadline:
        if _cdp().one_rpc("typeof window.__getCt === 'function'") is True:
            break
        time.sleep(0.2)
    else:
        raise AssertionError("seek 测试页没加载出来，日志：\n%s" % tv.tail_log())
    yield tv
    try:
        tv.go_home()
    except AssertionError:
        pass


def _cdp():
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import cdp_rpc
    return cdp_rpc


def _ct(tv):
    """读页面里的 currentTime（测试页劫持了读写）。"""
    v = _cdp().one_rpc("window.__getCt && window.__getCt()")
    assert isinstance(v, (int, float)), "读不到 currentTime：%r" % (v,)
    return float(v)


def _log(tv):
    return _cdp().one_rpc("window.__seekLog && window.__seekLog.slice(-40)") or []


def _reset(tv):
    _cdp().one_rpc("window.__setCt(0); window.__seekLog.length = 0; 1")
    time.sleep(0.2)


def test_seek_A_short_press_never_starts_seeking(seek_page):
    """短按一次不许引发任何 seek —— 更不许引发「永久快进」。

    launcher 的语义：短按左右 = 焦点移动（问页面 `right`/`left`），
    只有按住满 500ms 才进入 seek（问页面 `fwd`/`back`）。测试页故意不实现
    `right`，所以短按应该一个字节都不动。

    真机回归（P2-13）：旧代码短按一次，currentTime 3.5 秒内从 0 涨到 95，
    正是因为 release 早于异步探针回调，探针回调把长按定时器点着了。

    注意这里要**故意把探针拖慢**（`window.__burnSoon`）：轻量页面上探针
    总是抢在 keyup 之前返回，竞态不会出现；真机的影视播放页很重，探针回调
    稳定晚于 keyup —— 必须复刻那个时序，否则这条用例只是摆设。
    """
    tv = seek_page
    _reset(tv)
    assert _ct(tv) == 0

    # 让渲染线程忙 250ms：探针回调必然排到 KeyRelease 之后
    _cdp().one_rpc("window.__burnSoon(250)")
    time.sleep(0.02)
    tv.xdotool(["keydown", "Right"])
    time.sleep(0.03)
    tv.xdotool(["keyup", "Right"])

    # 采样跨过长按判定点（500ms）与好几轮连发（200ms）
    samples = []
    for _ in range(10):
        time.sleep(0.2)
        samples.append(_ct(tv))
    assert samples == [0] * 10, \
        "短按一次之后画面自己开始快进了：%s（记录 %s）" % (samples, _log(tv))

    shot = tv.shot("seek-A-short")
    tv.assert_not_black(shot)


def test_seek_B_hold_repeats_many_steps(seek_page):
    """按住 2 秒必须连跳很多步（远超一步）。

    真机回归（P2-14）：旧代码按住 3 秒只跳了 5 秒——XKB 每 40ms 发一个
    isAutoRepeat=True 的 KeyRelease，把连发定时器反复打断。

    期望步数：500ms 长按判定 + 之后每 200ms 一步，2 秒内约 1 + 7 步。
    判据取宽松下界 3 步，只要求"确实在连发"，不锁死具体节奏。
    """
    tv = seek_page
    _reset(tv)

    tv.xdotool(["keydown", "Right"])
    time.sleep(2.0)
    tv.xdotool(["keyup", "Right"])
    time.sleep(0.3)

    ct = _ct(tv)
    steps = round(ct / 5)
    assert steps >= 3, (
        "按住 2 秒只跳了 %d 步（currentTime=%.1f），连发没有生效。\n"
        "典型原因：自动重复的伪 keyup 被当成松手。记录：%s" % (steps, ct, _log(tv)))
    shot = tv.shot("seek-B-hold")
    tv.assert_not_black(shot)


def test_seek_C_stops_right_after_keyup(seek_page):
    """松手立刻停：不能松手后还在快进（连发定时器必须被真 keyup 停掉）。"""
    tv = seek_page
    _reset(tv)

    tv.xdotool(["keydown", "Right"])
    time.sleep(1.5)
    tv.xdotool(["keyup", "Right"])
    time.sleep(0.25)
    at_release = _ct(tv)

    samples = []
    for _ in range(6):
        time.sleep(0.2)
        samples.append(_ct(tv))
    assert all(s == pytest.approx(at_release, abs=0.01) for s in samples), \
        "松手后仍在快进：松手时 %.1f，之后 %s（连发定时器没停）" % (at_release, samples)
    assert at_release > 5, "1.5 秒长按连一帧都没跳，连发没生效"
