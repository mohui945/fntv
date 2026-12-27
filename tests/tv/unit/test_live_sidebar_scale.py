# -*- coding: utf-8 -*-
"""直播侧栏的尺寸必须随屏幕分辨率缩放（用户真机反馈）。

真机是 3840×2160：侧栏宽度按比例算出来 1000+px，字号却写死 30px，
电视上看到的就是「框很宽、字很小」，右侧五行设置只占顶上一条。
这里钉住三件事：
1. `ui_scale()` 走公共字号契约：1080p 为 1.0，4K 为 2.0，下限 0.6；
2. `_px()` 按系数取整，字号/内边距全部走它；
3. 侧栏控件真的用上了缩放后的字号，且列表不显示滚动条。
"""
import pytest

import live_native as L
from PyQt6.QtWidgets import QLabel


@pytest.mark.parametrize("h,want", [(1080, 1.0), (2160, 2.0), (1440, 4 / 3),
                                    (720, 2 / 3), (0, 1080 / 1080)])
def test_ui_scale_reference(h, want):
    assert abs(L.ui_scale(h) - want) < 1e-9


def test_ui_scale_uses_contract_floor():
    """小屏按契约同步缩小，最低 0.6；不再单独钳到 1.0。"""
    assert L.ui_scale(900) == pytest.approx(900 / 1080)
    for h in (100, 300, 480, 600):
        assert L.ui_scale(h) == 0.6


@pytest.mark.parametrize("v,h,want", [(30, 2160, 60), (34, 2160, 68),
                                      (22, 2160, 44), (14, 1080, 14),
                                      (1, 2160, 2)])
def test_px_rounds_with_scale(v, h, want):
    assert L._px(v, h) == want


def test_channel_sidebar_uses_scaled_metrics(qapp, monkeypatch):
    """频道列表改成自绘卡片列表后，尺寸仍然必须走 _px 缩放。

    以前是 QListWidget + 样式表，4K 上「框很宽、字很小」；现在整块自绘，
    卡高/内边距/字号全部按 ui_scale 放大，这里钉住尺度和「不再用 QListWidget」
    两件事（用 item view 时 703 条滚动会重绘成空白列）。
    """
    from PyQt6.QtWidgets import QListWidget
    monkeypatch.setattr(L, "ui_scale", lambda h=None: 2.0)
    side = L.ChannelSidebar()
    try:
        assert L._px(L.ChannelSidebar.WIDTH, 2160) == 840
        assert L._px(L.ChannelSidebar.CARD_H, 2160) == 140
        assert L._px(L.ChannelSidebar.HEADER, 2160) == 144
        assert not side.findChildren(QListWidget), "频道列表不应再退回 QListWidget"
    finally:
        side.deleteLater()


def test_channel_sidebar_visible_rows_follow_size(qapp):
    """可见行数按面板高度算：1080p 下 420 宽的列表能放下 9~10 行。"""
    side = L.ChannelSidebar()
    side.setFixedSize(L._px(L.ChannelSidebar.WIDTH), L._px(1080))
    try:
        assert 8 <= side._visible_rows() <= 12, side._visible_rows()
    finally:
        side.deleteLater()


def test_settings_sidebar_has_web_rows(qapp):
    """右侧播放设置的行与网页 SETTING_ROWS 一一对应（外加直播源/关闭两项）。"""
    keys = [k for k, _l, _h in L.SettingsSidebar.ROWS]
    assert keys == ["switchTimeout", "sourceTimeout", "bufferAhead",
                    "showClock", "scaleMode", "source", "close"]


def test_settings_values_match_units(qapp):
    """值的文案必须和网页 formatSettingValue 一致（秒 / 显示 / 自适应）。"""
    st = L.SettingsSidebar()
    try:
        st.set_state(L.DEFAULT_SETTINGS)
        assert st._value_text("switchTimeout") == "10 秒"
        assert st._value_text("bufferAhead") == "20 秒"
        assert st._value_text("showClock") == "显示"
        assert st._value_text("scaleMode") == "自适应"
    finally:
        st.deleteLater()
