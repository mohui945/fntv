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
from pathlib import Path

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
    # 空源分支不能先 hide 再 show：同一帧里 hide/show 原生子窗口会保留旧的
    # loading 帧，屏幕永不更新成空源提示（VM 无 GPU 环境已复现）。
    branch = src[src.index("if not configured:"):src.index("self.show_empty()")]
    assert "self._hide_gate()" not in branch


def test_play_rejects_url_without_scheme():
    src = inspect.getsource(L.LiveWindow.play)
    assert '"://" not in url' in src
    assert "self.show_empty(" in src


def test_empty_mode_back_returns_directly():
    src = inspect.getsource(L.LiveWindow.on_key)
    assert 'if self.mode == "empty"' in src
    assert "self.quit()" in src


def test_empty_overlay_reuses_loading_panel_static_state():
    """空源提示必须走自绘 LoadingPanel 静态态，不能换裸 Overlay 留旧帧。"""
    src = inspect.getsource(L.LiveWindow.show_empty)
    assert "self._show_gate(" in src
    assert "spinning=False" in src
    assert "Overlay(self)" not in src


def test_unconfigured_worker_skips_network_rounds():
    """没配置源时后台线程立即返回空结果，不再请求本地 /api/channels 两轮。"""
    src = inspect.getsource(L.LiveWindow._load_worker)
    assert 'not configured and not (url or "").strip()' in src
    assert src.index("not configured") < src.index("for attempt in range(2)")


def test_loading_panel_uses_sync_repaint():
    """原生子窗口 Overlay 在无 GPU 的 XWayland/cage 里 update() 不呈现新帧，
    状态切换和转圈都只能走同步 repaint()。"""
    src = inspect.getsource(L.LoadingPanel.show_state)
    assert "self.repaint()" in src
    assert "self.update()" not in src
    adv = inspect.getsource(L.LoadingPanel._advance)
    assert "self.repaint()" in adv


def test_loading_panel_uses_opaque_surface_and_gate_hides_chrome():
    """无 GPU 软件合成下，原生子窗口不能用 background:transparent（Qt 会走
    透明/ARGB 表面，整窗不上屏只剩黑场）；全屏提示期间时钟/顶栏必须收起。"""
    src = inspect.getsource(L.LoadingPanel.__init__)
    assert 'setStyleSheet("background:transparent;")' not in src
    assert 'setStyleSheet("background:#08090d;")' in src
    gate = inspect.getsource(L.LiveWindow._show_gate)
    assert "clk.hide()" in gate
    hide = inspect.getsource(L.LiveWindow._hide_gate)
    assert "clk.show_above()" in hide
    chrome = inspect.getsource(L.LiveWindow.ensure_chrome)
    assert "self.top_bar.hide()" in chrome
    assert "self.bottom_bar.hide()" in chrome


def test_cleanup_mpv_guards_none_when_never_played():
    """空源退出时 mpv 还没创建，aboutToQuit 清理不能对 None 调 stop()。"""
    src = Path(__file__).with_name("test_live_empty_source.py").parents[3].joinpath(
        "app", "server", "live_native.py").read_text(encoding="utf-8")
    idx = src.index("def _cleanup_mpv():")
    block = src[idx:src.index("app.aboutToQuit.connect", idx)]
    assert "mpv = win.mpv" in block
    assert "if mpv is None:" in block
