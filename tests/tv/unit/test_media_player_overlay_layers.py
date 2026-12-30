# -*- coding: utf-8 -*-
"""影视TV 浮层叠层回归：播视频时进度条/OSD 不能闪。

真机 2026-12-29：播放中唤出进度条，整个底部 OSD 间歇消失（暂停稳定）。
根因：mpv 用 --wid 在 VideoWidget 内建 GL 子窗口，OSD 原先只是 PlayerPage 里的
原生 X 子窗口；cage/Xwayland 下 mpv 每次提交视频帧会覆盖同一顶层窗口缓冲里的
兄弟子窗口内容。--vo=x11（无 GL 子窗口）时不复现；把 OSD/提示/暂停/信息浮层
改为独立顶层 override-redirect 窗口（单独 Wayland surface，压在播放器之上）后，
GPU vo=gpu+x11egl + vaapi 播放中 OSD 连续采样 26/26 稳定。

这里守住约定，避免又改回去：
1. 嵌 mpv 前先把 video 宿主 show + lower 到底层；
2. 浮层是独立顶层浮窗（override-redirect，不抢焦点），按页面坐标映射到屏幕定位；
3. OSD 绘制用页面相对顶边 _page_top，不能依赖顶层窗口 self.y()；
4. OSD / 暂停 / 信息 / 提示窗只在从隐藏变显示时 raise 一次；
5. ToastBox / OSDStrip 整窗不透明并填充背景，圆角用 mask 裁边；
6. 500ms 进度刷新只重绘变化区域；mpv time-pos 不可用返回 None，不回落 0。
"""
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
PLAYER = REPO / "app" / "native" / "media-tv" / "ui" / "pages" / "player.py"


def _src():
    return PLAYER.read_text(encoding="utf-8")


def test_mpv_host_is_lowered_before_embedding():
    src = _src()
    embed = src.index("self.mpv = MpvPlayer(int(self.video.winId())")
    before = src[:embed]
    assert "self.video.show()" in before
    assert "self.video.lower()" in before
    assert before.rindex("self.video.lower()") > before.rindex("self.video.show()")


def test_visible_native_overlays_are_not_raised_repeatedly():
    src = _src()
    assert "if not self.toast_box.isVisible():" in src
    assert "if not self.osd.isVisible():" in src
    assert "if not self.pause_box.isVisible():" in src
    assert "if not self.info_box.isVisible():" in src
    # toast 已可见时不能再次 show/raise
    toast_block = src[src.index("def toast("):src.index("def _clear_toast")]
    assert toast_block.index("if not self.toast_box.isVisible():") < toast_block.index("self.toast_box.raise_()")


def test_toast_box_is_opaque_with_rounded_mask():
    src = _src()
    toast_cls = src[src.index("class ToastBox"):src.index("class PauseOverlay")]
    assert "WA_OpaquePaintEvent" in toast_cls
    assert "p.fillRect(self.rect(), QColor(78, 84, 92))" in toast_cls
    assert "def resizeEvent" in toast_cls and "QPainterPath" in toast_cls and "setMask" in toast_cls


def test_osd_strip_is_opaque_without_compositor():
    src = _src()
    osd_cls = src[src.index("class OSDStrip"):src.index("class PlayerPage")]
    assert "WA_OpaquePaintEvent" in osd_cls


def test_mpv_time_pos_distinguishes_unavailable_from_zero():
    mpv = (REPO / "app" / "native" / "media-tv" / "player" / "mpv.py").read_text(encoding="utf-8")
    assert 'self.get_prop("time-pos", None)' in mpv
    assert "return None" in mpv
    src = _src()
    tick = src[src.index("def _tick("):src.index("def _report_progress")]
    assert "pos = self.mpv.time_pos()" in tick
    assert "if pos is not None:" in tick
    assert "self.position = self.mpv.time_pos()" not in tick
    seek = src[src.index("def _seek("):src.index("def _seek(")+900]
    assert "pos = self.mpv.time_pos()" in seek
    assert "if pos is not None:" in seek


def test_progress_tick_only_repaints_dirty_region():
    src = _src()
    assert "def _progress_dirty_rects(" in src
    upd = src[src.index("def _update_osd_views("):src.index("def _reset_hide_timer")]
    assert "self.osd.update(rect)" in upd
    tick = src[src.index("def _tick("):src.index("def _report_progress")]
    assert "self._update_osd_views(prev_pos, prev_dur)" in tick


def test_player_overlays_are_top_level_override_windows():
    src = _src()
    helper = src[src.index("def _init_player_overlay_window"):src.index("class ToastBox")]
    assert "X11BypassWindowManagerHint" in helper
    assert "WindowDoesNotAcceptFocus" in helper
    assert "WA_ShowWithoutActivating" in helper
    for cls, nxt in (("ToastBox", "class PauseOverlay"),
                     ("PauseOverlay", "class InfoOverlay"),
                     ("InfoOverlay", "class OSDStrip"),
                     ("OSDStrip", "class PlayerPage")):
        body = src[src.index(cls):src.index(nxt)]
        assert "super().__init__(None)" in body, cls
        assert "_init_player_overlay_window(self)" in body, cls
    for old in ("ToastBox(self, self)", "PauseOverlay(self, self)",
                "InfoOverlay(self, self)", "OSDStrip(self, self)"):
        assert old not in src
    assert "def _place_player_overlay" in src and "self.mapToGlobal(" in src
    osd_cls = src[src.index("class OSDStrip"):src.index("class PlayerPage")]
    assert "p.translate(0, -top)" in osd_cls
    assert "p.translate(0, -self.y())" not in osd_cls
    assert "self.osd._page_top = strip_top" in src
    assert 'top = int(self._page_top)' in osd_cls
    rects = src[src.index("def _progress_dirty_rects"):src.index("def _update_osd_views")]
    assert 'getattr(self.osd, "_page_top", 0)' in rects
