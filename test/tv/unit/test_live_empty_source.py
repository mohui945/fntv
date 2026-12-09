# -*- coding: utf-8 -*-
"""直播空源/坏源不能黑屏：真机 2026-11-24 回归。

真机现场：直播源为空时启动器仍起一个 `--idle` 的 mpv，mpv 即使没有可见
窗口也会抓走键盘；直播窗口本身只有黑底，于是「进去全黑 + 返回键全哑」。
这里钉住三条：
1. mpv 不再用 --force-window=yes 造 idle 黑窗；
2. 没频道时 boot 直接走 show_empty，不碰 mpv；
3. 频道地址不含 :// 时走 show_empty，不把空串丢给 mpv。
"""
import inspect

import live_native as L


def test_no_force_window_at_idle():
    src = inspect.getsource(L.Mpv.start)
    assert '"--force-window=no"' in src
    assert '"--force-window=yes"' not in src


def test_boot_loads_async_and_never_starts_mpv_without_channels():
    src = inspect.getsource(L.LiveWindow.boot)
    assert "threading.Thread" in src          # 网络慢不能卡住 UI 线程
    assert "show_loading(" in src
    assert "ensure_mpv" not in src             # 频道没到之前绝不起 mpv
    apply_src = inspect.getsource(L.LiveWindow._poll_load)
    channels = apply_src.index("if channels:")
    play = apply_src.index("self.play(start_idx)")
    assert channels < play


def test_unconfigured_and_network_failure_are_distinct():
    src = inspect.getsource(L.LiveWindow._poll_load)
    assert "if not configured:" in src
    assert "self.show_empty()" in src
    assert "直播源暂时连不上" in src
    assert "self._show_gate(" in src


def test_play_rejects_url_without_scheme():
    src = inspect.getsource(L.LiveWindow.play)
    assert '"://" not in url' in src
    assert "self.show_empty(" in src


def test_empty_mode_back_returns_directly():
    src = inspect.getsource(L.LiveWindow.on_key)
    assert 'if self.mode == "empty"' in src
    assert "self.quit()" in src
