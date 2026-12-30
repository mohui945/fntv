# -*- coding: utf-8 -*-
"""直播加载/缓冲反馈：网络慢不能误报“没配源”，卡住要转圈并显示网速。"""
import time
from types import SimpleNamespace

import live_native as L


def _win():
    w = L.LiveWindow.__new__(L.LiveWindow)
    w.channels = [{"name": "CCTV2财经", "url": "http://x/2.m3u8"}]
    w.index = 0
    w.mode = "play"
    w._play_started = time.monotonic() - 6
    w._last_pos = None
    w._last_pos_at = 0.0
    w._user_paused = False
    w._gates = []
    w._hidden = 0
    w._failed = []
    w._show_gate = lambda title, detail="", spinning=True: w._gates.append(
        (title, detail))
    w._hide_gate = lambda: setattr(w, "_hidden", w._hidden + 1)
    w._fail_channel = lambda detail: w._failed.append(detail)
    w.show_empty = lambda *a: w._gates.append(("EMPTY", ""))
    w.loading_panel = None
    w._load_poll = SimpleNamespace(stop=lambda: None, start=lambda: None)
    return w


def test_speed_format():
    assert L.LiveWindow._fmt_speed(1536 * 1024) == "网速 1.5 MB/s"
    assert L.LiveWindow._fmt_speed(620498).startswith("网速 606")
    assert L.LiveWindow._fmt_speed(None) == "网速 --"


def test_cache_pause_shows_spinner_with_speed_and_progress():
    w = _win()

    class M:
        proc = SimpleNamespace(poll=lambda: None)

        @staticmethod
        def get_properties(names):
            return {"idle-active": False, "video-format": "h264",
                    "vo-configured": True, "pause": False,
                    "paused-for-cache": True, "core-idle": True,
                    "cache-buffering-state": 42, "cache-speed": 1536 * 1024,
                    "demuxer-cache-time": 3.25, "time-pos": 12.0}

    w.mpv = M()
    # 稳态播放时缓冲浮层有 1.5 秒防抖，避免一闪而过；这里模拟已持续缓冲。
    w._buf_since = time.monotonic() - 2.0
    w._tick_play_state()
    title, detail = w._gates[-1]
    assert title == "正在缓冲…"
    assert "网速 1.5 MB/s" in detail
    assert "缓冲 42%" in detail
    assert "已缓存 3.2 秒" in detail
    assert w.mode == "buffering"


def test_normal_playback_hides_gate():
    w = _win()

    class M:
        proc = SimpleNamespace(poll=lambda: None)

        @staticmethod
        def get_properties(names):
            return {"idle-active": False, "video-format": "h264",
                    "vo-configured": True, "pause": False,
                    "paused-for-cache": False, "core-idle": False,
                    "cache-buffering-state": 100, "cache-speed": 0,
                    "demuxer-cache-time": 20.0, "time-pos": 30.0}

    w.mpv = M()
    w.mode = "buffering"
    w._tick_play_state()
    assert w._hidden == 1


def test_first_frame_hides_gate_and_slows_poll():
    """首帧就绪立即收遮罩并把轮询降回 900ms；起播阶段用 150ms 快轮询。"""
    w = _win()
    calls = []
    w._play_watch = SimpleNamespace(setInterval=lambda ms: calls.append(ms))
    w._play_started = time.monotonic() - 0.4
    w._boot_at = time.monotonic() - 1.6

    class M:
        proc = SimpleNamespace(poll=lambda: None)

        @staticmethod
        def get_properties(names):
            return {"idle-active": False, "video-format": "h264",
                    "vo-configured": True, "pause": False,
                    "paused-for-cache": False, "core-idle": False,
                    "cache-buffering-state": 100, "cache-speed": 0,
                    "demuxer-cache-time": 20.0, "time-pos": 0.1}

    w.mpv = M()
    w.mode = "buffering"
    w._tick_play_state()
    assert w._hidden == 1
    assert calls and calls[-1] == 900


def test_channel_ready_starts_play_immediately():
    src = L.LiveWindow._poll_load.__code__.co_consts
    import inspect
    src = inspect.getsource(L.LiveWindow._poll_load)
    assert "QTimer.singleShot(150" not in src
    assert "self.play(start_idx)" in src


def test_mpv_exit_shows_error_instead_of_black():
    w = _win()

    class M:
        proc = SimpleNamespace(poll=lambda: 5)

        @staticmethod
        def get_properties(names):
            return {}

    w.mpv = M()
    w._tick_play_state()
    assert w._failed and "直播流已结束或断开" in w._failed[-1]


def test_source_failure_is_not_reported_as_unconfigured():
    w = _win()
    w.mode = "loading"
    w._load_seq = 1
    w._load_result = (1, [], "http://x/never.m3u", "http://x/never.m3u",
                      "连接直播源超时或地址不可达")
    w._poll_load()
    assert w.mode == "loadfail"
    assert w._gates[-1][0] == "直播源暂时连不上"
    assert "超时" in w._gates[-1][1]


def test_really_unconfigured_still_shows_empty_source():
    w = _win()
    w.mode = "loading"
    w._load_seq = 1
    w._load_result = (1, [], "", L.DEFAULT_SOURCE, "")
    w._poll_load()
    assert w._gates[-1][0] == "EMPTY"


def test_panel_syncs_readable_live_source_mirror(tmp_path, monkeypatch):
    import json, os
    import panel
    priv = tmp_path / "private.json"
    mirror = tmp_path / "mirror.json"
    priv.write_text(json.dumps({"m3u": "http://src/interface.m3u",
                                "channels": 703}), encoding="utf-8")
    monkeypatch.setattr(panel, "LIVE_SOURCE_CONF", str(priv))
    monkeypatch.setattr(panel, "LIVE_SOURCE_MIRROR", str(mirror))
    # 钉住 panel 读私密配置 → 交给契约层发布只读镜像的接线与 0644 权限；
    # 真正发布函数是否写镜像由 test_state_ssot.py 单独覆盖。
    published = []
    state = panel.C_STATE

    def _fake_publish(name, data):
        published.append((name, dict(data)))
        state.atomic_write_json(str(mirror), data, 0o644)
        return [str(mirror)]

    monkeypatch.setattr(state, "publish_mirrors", _fake_publish)
    assert panel.sync_live_source_mirror()
    assert published and published[0][0] == "live_source"
    assert json.loads(mirror.read_text(encoding="utf-8"))["m3u"].endswith(".m3u")
    assert (os.stat(mirror).st_mode & 0o777) == 0o644
