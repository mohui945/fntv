"""视觉令牌与缩放：1920×1080 设计稿，缩放公式与字号角色来自公共契约。"""
from __future__ import annotations

import os
import sys

for _cand in ("/usr/local/bin", "/usr/lib/fntv/python",
              os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "..", "lib"))):
    if os.path.isdir(os.path.join(_cand, "fntv_contracts")):
        if _cand not in sys.path:
            sys.path.insert(0, _cand)
        break

from fntv_contracts import typography as C_TYPO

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

BASE_W = float(C_TYPO.BASE_WIDTH)
BASE_H = float(C_TYPO.BASE_HEIGHT)

_scale = 1.0

_screen_w = int(BASE_W)
_screen_h = int(BASE_H)


def set_screen(width: int, height: int):
    """按公共字号契约的屏高公式计算缩放（1080p=1.0，4K=2.0）。"""
    global _scale, _screen_w, _screen_h
    _screen_w = int(width or BASE_W)
    _screen_h = int(height or BASE_H)
    _scale = C_TYPO.scale_for_height(_screen_h)
    return _scale


def scale() -> float:
    return _scale


def screen_size():
    return _screen_w, _screen_h


# 画布按统一缩放居中；16:9 屏幕下与整屏宽高一致，非 16:9 时两侧留黑。
def canvas_w() -> int:
    return int(round(BASE_W * _scale))


def canvas_h() -> int:
    return _screen_h


def origin_x() -> int:
    return max(0, (_screen_w - canvas_w()) // 2)


def origin_y() -> int:
    return 0


def S(v: float) -> int:
    """设计稿 px -> 实际 px（整数），统一走公共契约。"""
    return C_TYPO.px(v, _scale, 0)


def role(name: str) -> int:
    """返回公共契约中角色在 1080p 设计稿下的字号。"""
    return C_TYPO.role_size(name)


def F_role(name: str, weight: int = QFont.Weight.Normal,
           letter_spacing: float = 0.0) -> QFont:
    """按标题/正文等统一角色取字体。"""
    return F(C_TYPO.role_size(name), weight, letter_spacing)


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
