"""视觉令牌与缩放：一切尺寸以 1920x1080 设计稿为准，按实际屏宽缩放。"""
from __future__ import annotations

from PyQt6.QtGui import QColor, QFont, QFontDatabase

BG = QColor("#0d0f13")
BG_HEADER = QColor("#0d0f13")
TEXT = QColor("#f2f3f5")
TEXT_DIM = QColor("#9096a0")
TEXT_FAINT = QColor("#6d737d")
CARD_BG = QColor("#1a1d23")
CARD_BG_FOCUS = QColor("#23272f")
FOCUS = QColor("#ffffff")
ACCENT = QColor("#3E8BFF")
ACCENT_DIM = QColor("#1e3a63")
SCORE = QColor("#ffd166")
PROGRESS_TRACK = QColor(255, 255, 255, 55)
PROGRESS_FILL = QColor("#f2f3f5")
SHADOW = QColor(0, 0, 0, 160)

BASE_W = 1920.0
BASE_H = 1080.0

_scale = 1.0


def set_screen(width: int, height: int):
    """按屏高计算缩放系数（与直播、网页同一基准）。

    以前按宽算（width/1920）：16:9 屏上和按高完全等价，但接 21:9 / 4:3 屏时
    会和直播（高/1080）、网页（逻辑高/1080）对不上，一个偏大一个偏小。
    注意 Qt 报的是逻辑尺寸：这台机器 Xft.dpi=144、dpr=1.5，1080p 下
    geometry 是 1280x720，height/1080 = 0.667，乘 dpr 后物理像素正好 1.0。
    """
    global _scale
    try:
        h = float(height or 0)
    except (TypeError, ValueError):
        h = 0.0
    if h <= 0:
        h = BASE_H
    _scale = max(0.6, min(4.0, h / BASE_H))
    return _scale


def scale() -> float:
    return _scale


def S(v: float) -> int:
    """设计稿 px -> 实际 px（整数）。"""
    return int(round(v * _scale))


def raw(v: float) -> float:
    return v * _scale


_FAMILY_CACHE = None


def font_family() -> str:
    global _FAMILY_CACHE
    if _FAMILY_CACHE:
        return _FAMILY_CACHE
    prefer = ["Noto Sans CJK SC", "Noto Sans SC", "Source Han Sans SC", "Source Han Sans CN",
              "WenQuanYi Zen Hei", "WenQuanYi Micro Hei", "Droid Sans Fallback",
              "Microsoft YaHei", "PingFang SC", "DejaVu Sans", "sans-serif"]
    families = set(QFontDatabase.families())
    for name in prefer:
        if name in families:
            _FAMILY_CACHE = name
            return name
    _FAMILY_CACHE = "sans-serif"
    return _FAMILY_CACHE


def F(size: float, weight: int = QFont.Weight.Normal, letter_spacing: float = 0.0) -> QFont:
    f = QFont(font_family())
    f.setPixelSize(max(8, S(size)))
    f.setWeight(QFont.Weight(weight))
    if letter_spacing:
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, raw(letter_spacing))
    return f


def F_normal(size: float) -> QFont:
    return F(size, QFont.Weight.Normal)


def F_medium(size: float) -> QFont:
    return F(size, QFont.Weight.Medium)


def F_bold(size: float) -> QFont:
    return F(size, QFont.Weight.DemiBold)
