"""视觉令牌与缩放：一切尺寸以 1920x1080 设计稿为准，按实际屏宽缩放。"""
from __future__ import annotations

import os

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
# 4K 上一律按屏高算（2160/1080 = 2.0），画布正好 3840×2160 铺满整屏。
# 以前封顶 1.5，画布只有 2880 宽，播放页就缩在屏幕中间：真机量出来内容
# 只占宽 67%、高 57%（2026-12-11 截图），四周一圈黑，用户的原话是
# 「为什么这个比例不对」。而且横向 ×1.5、纵向用满 2160，横纵比都不一样。
# 想再省密度用 FN_MUSIC_TV_MAX_SCALE 覆盖即可。
MAX_SCALE = 2.0

_screen_w = int(BASE_W)
_screen_h = int(BASE_H)


def set_screen(width: int, height: int):
    """按屏高计算缩放系数（1080 -> 1.0，2160 -> 2.0，画布刚好铺满）。

    按屏宽算的老问题：4K 屏宽 3840 会得到 2.0 但被 1.5 的封顶拦住，画布只剩
    2880，横纵缩放比还不一致（横 1.5、纵 2.0）。按屏高算，16:9 的屏不管是
    1080p、4K 还是 8K，画布宽高都正好等于屏幕，不再有黑边。
    """
    global _scale, _screen_w, _screen_h
    try:
        cap = float(os.environ.get("FN_MUSIC_TV_MAX_SCALE", "") or MAX_SCALE)
    except ValueError:
        cap = MAX_SCALE
    _screen_w = int(width or BASE_W)
    _screen_h = int(height or BASE_H)
    _scale = max(0.6, min(max(1.0, cap), (height or BASE_H) / BASE_H))
    return _scale


def scale() -> float:
    return _scale


def screen_size():
    return _screen_w, _screen_h


# 4K 上缩放封顶 1.5，设计稿只铺到 2880，剩下的 960 必须由使用者决定怎么办。
# 一律「把画布水平居中、两侧留黑」是唯一能同时保住构图与信息密度的做法：封面还
# 是占画布宽 1/3、文字列还在中线、进度条两端还是对齐设计边距，只是两侧多了黑边。
# 竖直方向不缩：设计稿的纵向锚点本来就是「距底多少」「垂直居中」，按真实屏高算
# 才对齐得上（4320 更是如此），所以 canvas_h 就是屏高、origin_y 恒为 0。
def canvas_w() -> int:
    return int(round(BASE_W * _scale))


def canvas_h() -> int:
    return _screen_h


def origin_x() -> int:
    return max(0, (_screen_w - canvas_w()) // 2)


def origin_y() -> int:
    return 0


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
