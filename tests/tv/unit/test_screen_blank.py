"""关闭显示器：无操作 + 无视频播满 10 分钟才真关，有操作立刻恢复。

用户要求（原话）：「超过10分钟没有任何操作和没有任何的视频播放的时候。关闭显示器。
有操作了恢复。注意，显示屏是有背光、黑屏，还是真的关闭了。」

这里钉死四件事：
1. 判定顺序必须是「先看有没有视频，再看空闲」——看视频时不能因为 10 分钟没按
   遥控器就黑屏（X 自带的 DPMS 超时就是只认输入，所以必须由我们接管）；
2. 拿不到 X 空闲（libXss 缺失 / 查询失败）时**不关**：宁可费电，不能让人正看着
   屏幕突然黑掉；
3. 关屏必须走 `xset dpms force off`（真停输出），不是画黑窗口；
4. 空闲回落后必须自动唤醒。
"""
import time
import types

import pytest

# 息屏/空闲/DPMS 的底层实现已从启动器拆到显式显示模块；这里直接验证模块边界。
import fnos_tv_launcher_display as disp


@pytest.fixture(autouse=True)
def _reset_xss():
    """_XSS 是模块级缓存，测试之间必须复位，否则 bad 状态会串场。"""
    disp._XSS.update(state="init", dpy=None, root=0, x11=None, xss=None)
    yield
    disp._XSS.update(state="init", dpy=None, root=0, x11=None, xss=None)


# --------------------------------------------------------------- dpms 状态


def _fake_drm(tmp_path, status, dpms):
    card = tmp_path / "card1-HDMI-A-1"
    card.mkdir()
    (card / "status").write_text(status + "\n")
    (card / "dpms").write_text(dpms + "\n")
    return str(card / "dpms")


def test_dpms_state_reads_connected_output(tvmod, tmp_path, monkeypatch):
    path = _fake_drm(tmp_path, "connected", "Off")
    monkeypatch.setattr(disp.glob, "glob", lambda pat: [path])
    assert disp.dpms_state() == "Off"


def test_dpms_state_skips_disconnected(tvmod, tmp_path, monkeypatch):
    """没接线的接口 dpms 永远是 Off，不能拿它当「屏幕已关」。"""
    path = _fake_drm(tmp_path, "disconnected", "Off")
    monkeypatch.setattr(disp.glob, "glob", lambda pat: [path])
    assert disp.dpms_state() is None


def test_dpms_state_without_drm(tvmod, monkeypatch):
    monkeypatch.setattr(disp.glob, "glob", lambda pat: [])
    assert disp.dpms_state() is None


def test_dpms_state_survives_unreadable_file(tvmod, tmp_path, monkeypatch):
    monkeypatch.setattr(disp.glob, "glob",
                        lambda pat: [str(tmp_path / "nope" / "dpms")])
    assert disp.dpms_state() is None


# --------------------------------------------------------- 开/关与超时接管


def test_set_dpms_off_uses_xset_force(tvmod, monkeypatch):
    calls = []
    monkeypatch.setattr(disp.subprocess, "run",
                        lambda argv, **kw: calls.append(argv))
    assert disp.set_dpms(False) is True
    assert calls == [["xset", "dpms", "force", "off"]]


def test_set_dpms_on_uses_xset_force(tvmod, monkeypatch):
    calls = []
    monkeypatch.setattr(disp.subprocess, "run",
                        lambda argv, **kw: calls.append(argv))
    assert disp.set_dpms(True) is True
    assert calls == [["xset", "dpms", "force", "on"]]


def test_set_dpms_reports_failure(tvmod, monkeypatch):
    def boom(*_a, **_kw):
        raise OSError("no xset")
    monkeypatch.setattr(disp.subprocess, "run", boom)
    assert disp.set_dpms(False) is False


def test_disable_x_auto_blank_kills_both_layers(tvmod, monkeypatch):
    """DPMS 三个超时设 0（不自动触发，不是关掉扩展——force on/off 还要用），
    **并且**必须把 Screen Saver 的 timeout 也关掉。

    只关 DPMS 是不够的：`xset s activate` 会让 saver 连带把 DPMS 打成 Off
    （真机实测），于是关屏是两层、唤醒只解一层 → 「要按好几下」。
    """
    calls = []
    monkeypatch.setattr(disp.subprocess, "run",
                        lambda argv, **kw: calls.append(argv))
    assert disp.disable_x_auto_blank() is True
    assert calls == [["xset", "dpms", "0", "0", "0"], ["xset", "s", "off"]]


def test_disable_x_dpms_timer_alias_still_works(tvmod, monkeypatch):
    """旧名保留：1.9.66 的测试与排障脚本按这个名字调用。"""
    calls = []
    monkeypatch.setattr(disp.subprocess, "run",
                        lambda argv, **kw: calls.append(argv))
    assert disp.disable_x_dpms_timer() is True
    assert ["xset", "s", "off"] in calls


def test_disable_x_auto_blank_survives_saver_failure(tvmod, monkeypatch):
    """saver 那条失败不能拖累 DPMS 那条，也不能抛异常把启动流程打断。"""
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        if argv[1] == "s":
            raise OSError("no xset s")
    monkeypatch.setattr(disp.subprocess, "run", run)
    assert disp.disable_x_auto_blank() is True
    assert calls == [["xset", "dpms", "0", "0", "0"], ["xset", "s", "off"]]


def test_reset_x_saver_uses_xset_s_reset(tvmod, monkeypatch):
    calls = []
    monkeypatch.setattr(disp.subprocess, "run",
                        lambda argv, **kw: calls.append(argv))
    assert disp.reset_x_saver() is True
    assert calls == [["xset", "s", "reset"]]


# ------------------------------------------------------------ X 空闲时间


def test_x_idle_none_when_lib_missing(tvmod, monkeypatch):
    def boom(*_a, **_kw):
        raise OSError("libXss missing")
    monkeypatch.setattr(disp.ctypes, "CDLL", boom)
    assert disp.x_idle_ms() is None
    assert disp._XSS["state"] == "bad"


def test_x_idle_none_when_display_unavailable(tvmod, monkeypatch):
    class _Lib:
        def __getattr__(self, name):
            return lambda *a, **k: 0
    monkeypatch.setattr(disp.ctypes, "CDLL", lambda name: _Lib())
    assert disp.x_idle_ms() is None
    assert disp._XSS["state"] == "bad"


def test_x_idle_returns_microseconds_from_info(tvmod, monkeypatch):
    """正常路径：query 返回非 0，idle 字段原样返回（毫秒）。"""
    class _Lib:
        XScreenSaverQueryInfo = staticmethod(lambda *a: 1)
        XDefaultRootWindow = staticmethod(lambda dpy: 1)
        XOpenDisplay = staticmethod(lambda name: 1)

    monkeypatch.setattr(disp.ctypes, "CDLL", lambda name: _Lib())
    disp._XSS["state"] = "ok"
    disp._XSS["dpy"] = 1
    disp._XSS["root"] = 1
    disp._XSS["xss"] = _Lib()
    # 让 byref 指向的结构体拿到 idle 值
    real_byref = disp.ctypes.byref

    def fake_byref(obj):
        obj.idle = 654321
        return real_byref(obj)
    monkeypatch.setattr(disp.ctypes, "byref", fake_byref)
    assert disp.x_idle_ms() == 654321


def test_x_idle_none_when_query_fails(tvmod, monkeypatch):
    class _Lib:
        XScreenSaverQueryInfo = staticmethod(lambda *a: 0)
    disp._XSS.update(state="ok", dpy=1, root=1, xss=_Lib())
    assert disp.x_idle_ms() is None


# ------------------------------------------------------------ 判定逻辑


class _FakeProc:
    def processId(self):
        return 12345


class _FakeWin:
    """只带 _screen_idle_tick 需要的那几个属性/方法。"""

    _screen_media_playing = None      # 由 fixture 绑定真实现

    def __init__(self, media=None, native=False, web=True,
                 media_age=0.0, native_player=None):
        self._page_media = media
        if media is not None:
            self._page_media_at = time.time() - media_age
        self._native_proc = _FakeProc() if native else None
        # web=None 模拟「离开应用页、视图已销毁」——这时 _page_media 不该再被采信
        self.web = object() if web else None
        self._native = native_player
        self._screen_blanked = False
        self.applied = []
        self.polled = 0

    def _ui_idle_ms(self):
        return 0

    def _screen_poll_media(self):
        self.polled += 1

    def _screen_apply(self, blank):
        if blank != self._screen_blanked:
            self._screen_blanked = blank
            self.applied.append(blank)


@pytest.fixture(autouse=True)
def _display_ready(tvmod, monkeypatch):
    """测试机可能没有已启用的 DRM 输出；息屏判定只验证状态机，不依赖真实显示器。"""
    monkeypatch.setattr(tvmod, "display_output_ready", lambda: True)


@pytest.fixture()
def fake(tvmod):
    cls = type("W", (_FakeWin,), {
        "_screen_media_playing": tvmod.MainWindow._screen_media_playing})
    return cls


def _tick(tvmod, win):
    tvmod.MainWindow._screen_idle_tick(win)


def test_blank_after_idle_limit(tvmod, fake, monkeypatch):
    monkeypatch.setattr(tvmod, "desktop_conf_screen_idle", lambda: 600)
    monkeypatch.setattr(tvmod, "x_idle_ms", lambda: 600000)
    win = fake(media=False)
    _tick(tvmod, win)
    assert win.applied == [True]


def test_no_blank_before_limit(tvmod, fake, monkeypatch):
    monkeypatch.setattr(tvmod, "desktop_conf_screen_idle", lambda: 600)
    monkeypatch.setattr(tvmod, "x_idle_ms", lambda: 599000)
    win = fake(media=False)
    _tick(tvmod, win)
    assert win.applied == []


def test_wakes_when_idle_drops(tvmod, fake, monkeypatch):
    monkeypatch.setattr(tvmod, "desktop_conf_screen_idle", lambda: 600)
    monkeypatch.setattr(tvmod, "x_idle_ms", lambda: 300)
    win = fake(media=False)
    win._screen_blanked = True
    _tick(tvmod, win)
    assert win.applied == [False]


def test_playing_video_never_blanks(tvmod, fake, monkeypatch):
    """核心需求：看视频时哪怕 5 小时不按遥控器也不能黑屏。"""
    monkeypatch.setattr(tvmod, "desktop_conf_screen_idle", lambda: 600)
    monkeypatch.setattr(tvmod, "x_idle_ms", lambda: 5 * 3600 * 1000)
    win = fake(media=True)
    _tick(tvmod, win)
    assert win.applied == []


def test_video_starting_wakes_screen(tvmod, fake, monkeypatch):
    """屏已经黑了，用户开始播视频（比如手机投屏）→ 应该亮起来。"""
    monkeypatch.setattr(tvmod, "desktop_conf_screen_idle", lambda: 600)
    monkeypatch.setattr(tvmod, "x_idle_ms", lambda: 5 * 3600 * 1000)
    win = fake(media=True)
    win._screen_blanked = True
    _tick(tvmod, win)
    assert win.applied == [False]


def test_native_app_playing_keeps_screen_awake(tvmod, fake, monkeypatch):
    """原生应用里的 mpv 确实在播时不能关屏（直播/影视/音乐都走这条）。"""
    monkeypatch.setattr(tvmod, "desktop_conf_screen_idle", lambda: 600)
    monkeypatch.setattr(tvmod, "x_idle_ms", lambda: 5 * 3600 * 1000)
    monkeypatch.setattr(tvmod, "native_proc_playing", lambda pid: True)
    win = fake(media=False, native=True)
    _tick(tvmod, win)
    assert win.applied == []


def test_native_app_open_but_idle_blanks_after_idle_limit(tvmod, fake, monkeypatch):
    """打开应用但没在播（如音乐TV 停在首页）也按空闲时间关屏。"""
    monkeypatch.setattr(tvmod, "desktop_conf_screen_idle", lambda: 600)
    monkeypatch.setattr(tvmod, "x_idle_ms", lambda: 600000)
    monkeypatch.setattr(tvmod, "native_proc_playing", lambda pid: False)
    win = fake(media=False, native=True, web=True)
    _tick(tvmod, win)
    assert win.applied == [True]


def test_native_app_unknown_media_state_does_not_blank(tvmod, fake, monkeypatch):
    """mpv 状态暂时问不到时本轮不判定，不能误关屏。"""
    monkeypatch.setattr(tvmod, "desktop_conf_screen_idle", lambda: 600)
    monkeypatch.setattr(tvmod, "x_idle_ms", lambda: 5 * 3600 * 1000)
    monkeypatch.setattr(tvmod, "native_proc_playing", lambda pid: None)
    win = fake(media=False, native=True)
    _tick(tvmod, win)
    assert win.applied == []


def test_unknown_media_state_does_not_blank(tvmod, fake, monkeypatch):
    """还没问到网页状态（刚启动）时不许关屏。"""
    monkeypatch.setattr(tvmod, "desktop_conf_screen_idle", lambda: 600)
    monkeypatch.setattr(tvmod, "x_idle_ms", lambda: 5 * 3600 * 1000)
    win = fake(media=None)
    _tick(tvmod, win)
    assert win.applied == []


def test_no_x_idle_does_not_blank(tvmod, fake, monkeypatch):
    """读不到 X 空闲就放弃判断——宁可不省电，也不能误黑屏。"""
    monkeypatch.setattr(tvmod, "desktop_conf_screen_idle", lambda: 600)
    monkeypatch.setattr(tvmod, "x_idle_ms", lambda: None)
    win = fake(media=False)
    _tick(tvmod, win)
    assert win.applied == []


def test_zero_threshold_disables_feature(tvmod, fake, monkeypatch):
    monkeypatch.setattr(tvmod, "desktop_conf_screen_idle", lambda: 0)
    monkeypatch.setattr(tvmod, "x_idle_ms", lambda: 10 ** 9)
    win = fake(media=False)
    _tick(tvmod, win)
    assert win.applied == []
    assert win.polled == 0


def test_tick_always_polls_media(tvmod, fake, monkeypatch):
    monkeypatch.setattr(tvmod, "desktop_conf_screen_idle", lambda: 600)
    monkeypatch.setattr(tvmod, "x_idle_ms", lambda: 0)
    win = fake(media=False)
    _tick(tvmod, win)
    assert win.polled == 1


# --------------------------------------------------------- 页面媒体查询


def test_media_js_counts_only_playing(tvmod):
    js = tvmod.MEDIA_PLAYING_JS
    assert "video,audio" in js
    assert "paused" in js and "ended" in js
    assert "readyState>=2" in js
    # currentTime>0：刚 load 还没起播的媒体不算播放
    assert "currentTime>0" in js


def test_media_result_stores_bool(tvmod):
    win = types.SimpleNamespace()
    tvmod.MainWindow._screen_media_result(win, 1)
    assert win._page_media is True
    tvmod.MainWindow._screen_media_result(win, 0)
    assert win._page_media is False


# --------------------------------------------------------- 启动态同步


def test_screen_blanked_now_true_when_dpms_off(tvmod, tmp_path, monkeypatch):
    path = _fake_drm(tmp_path, "connected", "Off")
    monkeypatch.setattr(disp.glob, "glob", lambda pat: [path])
    assert disp.screen_blanked_now() is True


def test_screen_blanked_now_false_when_dpms_on(tvmod, tmp_path, monkeypatch):
    path = _fake_drm(tmp_path, "connected", "On")
    monkeypatch.setattr(disp.glob, "glob", lambda pat: [path])
    assert disp.screen_blanked_now() is False


def test_screen_blanked_now_false_when_unknown(tvmod, monkeypatch):
    """读不到 /sys 时按「没关」处理：进程不会因此把屏关掉或误判要唤醒。"""
    monkeypatch.setattr(disp.glob, "glob", lambda pat: [])
    assert disp.screen_blanked_now() is False


# ------------------------------------------------ 「有没有视频在播」的判定
#
# 这一段是 1.9.67 真机回归的现场：屏幕再也不自动关，idle 2539 秒、dpms 仍是 On，
# 手动 xset dpms force off 之后 6 秒就被启动器自己点亮（日志一条「唤醒显示器」）。
# 根因是 _page_media 冻在最后一次的 True 上，而 _screen_poll_media() 在 web 视图
# 销毁后就直接 return，不再刷新。反过来还漏了「网页壳 + 本地 mpv」的叠层播放：
# 光鸭云盘这类应用画面在 mpv 上，网页 <video> 不播，只看 _page_media 会在看视频
# 十分钟后把屏幕关掉。


def test_media_playing_frozen_true_after_web_destroy_is_ignored(tvmod, fake):
    """web 视图销毁后 _page_media 仍是 True —— 不能当成「在播」。

    这正是「再也不熄屏」的直接原因：离开应用页后没人再刷新它。
    """
    win = fake(media=True, web=False)
    assert tvmod.MainWindow._screen_media_playing(win) is False


def test_media_playing_true_when_web_has_playing_video(tvmod, fake):
    win = fake(media=True)
    assert tvmod.MainWindow._screen_media_playing(win) is True


def test_media_playing_false_when_web_paused(tvmod, fake):
    win = fake(media=False)
    assert tvmod.MainWindow._screen_media_playing(win) is False


def test_media_playing_none_before_first_probe(tvmod, fake):
    """还没问到结果时既不算在播也不算没播 —— tick 直接跳过本轮。"""
    win = fake(media=None)
    assert tvmod.MainWindow._screen_media_playing(win) is None


def test_media_playing_stale_probe_is_not_trusted(tvmod, fake):
    """回调超过 TTL 没来（页面卡死 / JS 不回调）时，旧值不能再当「在播」。"""
    win = fake(media=True, media_age=tvmod.PAGE_MEDIA_TTL + 30)
    assert tvmod.MainWindow._screen_media_playing(win) is False


def test_media_playing_sees_overlay_player(tvmod, fake, monkeypatch):
    """光鸭云盘：叠层 mpv 在播时网页 <video> 是停的，也必须判「在播」。

    否则会出现反方向的 bug：正看着视频，10 分钟后屏幕被关掉。
    """
    seen = []
    monkeypatch.setattr(tvmod, "mpv_playing_sock",
                        lambda sock: seen.append(sock) or True)
    nat = types.SimpleNamespace(
        active=False,
        _overlay=types.SimpleNamespace(active=True, _sock="/tmp/ov.sock"))
    win = fake(media=False, native_player=nat)
    assert tvmod.MainWindow._screen_media_playing(win) is True
    assert seen == ["/tmp/ov.sock"]


def test_media_playing_ignores_paused_overlay_player(tvmod, fake, monkeypatch):
    """叠层 mpv 进程还在但暂停/播完：不算在播，到时间应能关屏。"""
    monkeypatch.setattr(tvmod, "mpv_playing_sock", lambda sock: False)
    nat = types.SimpleNamespace(
        active=False,
        _overlay=types.SimpleNamespace(active=True, _sock="/tmp/ov.sock"))
    win = fake(media=False, native_player=nat)
    assert tvmod.MainWindow._screen_media_playing(win) is False


def test_media_playing_sees_fullscreen_native_player(tvmod, fake, monkeypatch):
    monkeypatch.setattr(tvmod, "mpv_playing_sock", lambda sock: True)
    nat = types.SimpleNamespace(
        active=True, _sock="/tmp/native.sock",
        _overlay=types.SimpleNamespace(active=False))
    win = fake(media=False, native_player=nat)
    assert tvmod.MainWindow._screen_media_playing(win) is True


def test_media_playing_ignores_paused_fullscreen_native_player(
        tvmod, fake, monkeypatch):
    monkeypatch.setattr(tvmod, "mpv_playing_sock", lambda sock: False)
    nat = types.SimpleNamespace(
        active=True, _sock="/tmp/native.sock",
        _overlay=types.SimpleNamespace(active=False))
    win = fake(media=False, native_player=nat)
    assert tvmod.MainWindow._screen_media_playing(win) is False


def test_media_playing_native_app_does_not_use_hidden_web_state(
        tvmod, fake, monkeypatch):
    """原生应用在前台时，隐藏网页里冻结的 _page_media=True 不能当成在播。"""
    monkeypatch.setattr(tvmod, "native_proc_playing", lambda pid: False)
    win = fake(media=True, native=True, web=True)
    assert tvmod.MainWindow._screen_media_playing(win) is False


def test_media_playing_native_app_idle_is_false(tvmod, fake, monkeypatch):
    monkeypatch.setattr(tvmod, "native_proc_playing", lambda pid: False)
    win = fake(media=False, native=True, web=False)
    assert tvmod.MainWindow._screen_media_playing(win) is False


def test_media_playing_native_app_playing_is_true(tvmod, fake, monkeypatch):
    monkeypatch.setattr(tvmod, "native_proc_playing", lambda pid: True)
    win = fake(media=False, native=True, web=False)
    assert tvmod.MainWindow._screen_media_playing(win) is True


def test_media_playing_native_app_unknown_is_none(tvmod, fake, monkeypatch):
    monkeypatch.setattr(tvmod, "native_proc_playing", lambda pid: None)
    win = fake(media=False, native=True, web=False)
    assert tvmod.MainWindow._screen_media_playing(win) is None


def test_pause_after_long_playback_waits_for_idle_since_stop(
        tvmod, fake, monkeypatch):
    """看/听了很久再暂停时，不能沿用播放期间攒下的 X 空闲立刻关屏。"""
    monkeypatch.setattr(tvmod, "desktop_conf_screen_idle", lambda: 600)
    monkeypatch.setattr(tvmod, "x_idle_ms", lambda: 5 * 3600 * 1000)
    win = fake(media=False)
    win._media_playing_at = time.monotonic()
    _tick(tvmod, win)
    assert win.applied == []
    win._media_playing_at = time.monotonic() - 601
    _tick(tvmod, win)
    assert win.applied == [True]


def test_blank_resumes_after_leaving_app_page(tvmod, fake, monkeypatch):
    """真机回归的完整链路：离开应用页后 idle 够久，必须能重新关屏。"""
    monkeypatch.setattr(tvmod, "desktop_conf_screen_idle", lambda: 600)
    monkeypatch.setattr(tvmod, "x_idle_ms", lambda: 2539 * 1000)
    win = fake(media=True, web=False)      # 冻结的 True + 视图已销毁
    _tick(tvmod, win)
    assert win.applied == [True]
