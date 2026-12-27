# -*- coding: utf-8 -*-
"""影视TV 浮层叠层回归：播视频时原生提示窗不能闪。

真机 2026-12-26：播放中按返回，中部「再按一次退出播放器」一直闪。
根因与直播 2.7.181–194 的浮层闪烁同类——mpv 宿主和提示条都是原生 X 子窗口，
cage/Xwayland 下没有合成器：宿主未固定压底、可见浮层反复 show/raise、提示窗
又用未声明不透明的自绘圆角窗，视频帧更新时就会透出/重排叠层导致整行字闪。
这里守住四条约定，避免又改回去：
1. 嵌入 mpv 前先把 video 宿主 show + lower 到底层；
2. OSD / 暂停 / 信息 / 提示窗只在从隐藏变显示时 raise 一次；
3. ToastBox 整窗不透明并填充背景，圆角用 mask 裁边；
4. toast 已可见时只更新文字，不再 show/raise。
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
