#!/usr/bin/env python3
"""插件磁贴：唯一的一套 block 渲染器 + 一个自绘 QWidget。

为什么插件不自己画像素：首页是 Qt 画的，不是网页。让每个磁贴起一个
QWebEngineView，J3455 上一个磁贴就是一个 Chromium 渲染进程，4K 下光合成就能
吃掉半台机器。所以插件只给「格子 + 块」，这里统一画。

尺寸纪律：所有尺寸都从 unit（= 屏宽/9.3，见 launcher.home_metrics）派生，
插件一个像素都不许写。4K 与 1080 上同一份版面占屏比完全一致。
"""
from __future__ import annotations

import math
import os

from PyQt6.QtCore import QPointF, QRect, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import (QColor, QFont, QIcon, QPainter, QPainterPath, QPen,
                         QPixmap, QPolygonF)
from PyQt6.QtWidgets import QWidget

import fnos_tv_plugin as P

# 每个样式对应的「单位倍数」，乘 unit 得像素——不要在这里写死 px
_FONT = {
    "title": (0.130, True, "#ffffff"),
    "hero": (0.300, True, "#ffffff"),
    "body": (0.108, False, "#eef2f6"),
    "caption": (0.092, False, "#9aa4ad"),
    "dim": (0.108, False, "#9aa4ad"),
    "accent": (0.108, False, "#4aa3ff"),
    "warn": (0.108, False, "#ffb020"),
}
# 卡片底色就是最初那版：普通 10% 白（26/255），焦点 66/255。别改这两个数——
# 这是作者定的观感。半透明控件的老毛病是 paintEvent 不清底会把上一帧的字留在
# 下面（2.7.65 因此把卡片改成不透明深色，玻璃质感丢了，是错的）。现在不解这个
# 矛盾，而是绕开它：卡片自己把壁纸裁一块铺满整块，再叠这层白——每帧全量重画，
# 不可能累积，看上去跟"真的半透明"一模一样。
CARD_BG = QColor(255, 255, 255, 26)
CARD_BG_FOCUS = QColor(255, 255, 255, 66)
CARD_BORDER = QColor(74, 163, 255)
_IMG_CACHE = {}

# 页面壁纸缓存：键是 (宽, 高)，与 apply_tv_background 同一画法（按宽铺满 16:9、
# 垂直居中、四周 #141518 兜底）。所有卡片共享一张，不会每块各缩一次 4K 图。
_PAGE_BG = {"key": None, "pix": None}
_TV_ASSETS = os.environ.get("FNOS_TV_ASSETS") or "/usr/local/share/fnos-tv/assets"


def page_background(w, h):
    """铺满 w×h 的壁纸位图；拿不到图时返回空 QPixmap。"""
    key = (int(w), int(h))
    if key[0] <= 0 or key[1] <= 0:
        return QPixmap()
    if _PAGE_BG["key"] == key and _PAGE_BG["pix"] is not None:
        return _PAGE_BG["pix"]
    canvas = QPixmap(key[0], key[1])
    canvas.fill(QColor("#141518"))
    path = os.path.join(_TV_ASSETS, "bg.jpg")
    if os.path.exists(path):
        src = QPixmap(path)
        if not src.isNull():
            draw_h = max(1, int(key[0] * 9 / 16))
            y = (key[1] - draw_h) // 2
            scaled = src.scaled(
                key[0], draw_h,
                Qt.AspectRatioMode.IgnoreAspectRatio,
                Qt.TransformationMode.SmoothTransformation)
            pnt = QPainter(canvas)
            pnt.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            pnt.drawPixmap(0, y, scaled)
            pnt.end()
            _PAGE_BG["key"] = key
            _PAGE_BG["pix"] = canvas
            return canvas
    _PAGE_BG["key"] = key
    _PAGE_BG["pix"] = canvas
    return canvas


def _pixmap_for(path):
    """按 mtime 缓存；插件换图不用重启桌面。"""
    try:
        st = os.stat(path)
    except OSError:
        return None
    hit = _IMG_CACHE.get(path)
    if hit and hit[0] == st.st_mtime_ns:
        return hit[1]
    pm = QPixmap(path)
    if pm.isNull():
        return None
    _IMG_CACHE[path] = (st.st_mtime_ns, pm)
    return pm


def card_rect_pad(unit):
    return max(2.0, unit * 0.10)


def paint_blocks(painter, rect, blocks, canvas, unit, base_dir="",
                 radius=None, text_unit=None):
    """把 blocks 画进 rect。rect 是卡片内可用区域（已扣掉内边距）。

    两个尺度：unit 管几何（内边距/进度条/圆角），text_unit 管字号。
    首页的 unit 是屏宽比例（4K 约 413），「全部应用」页的 unit 是缩略图
    尺寸（4K 约 41）——后者拿来算字号只有 4px，字直接消失。
    任何一块画不出来就跳过那一块——一块坏数据不能把整张卡画成空白。
    """
    tu = float(text_unit or unit)
    cw, ch = (canvas or (10, 10))[:2]
    cw = max(2, int(cw))
    ch = max(2, int(ch))
    cell_w = rect.width() / float(cw)
    cell_h = rect.height() / float(ch)
    radius = max(2, int(radius if radius is not None else unit / 9.0))

    def box(pos):
        x, y, w, h = pos
        return QRectF(rect.left() + x * cell_w, rect.top() + y * cell_h,
                      max(1.0, w * cell_w), max(1.0, h * cell_h))

    for blk in blocks or []:
        typ = blk.get("type")
        r = box(blk.get("pos") or [0, 0, 1, 1])
        try:
            if typ == "panel":
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(255, 255, 255,
                                        int(255 * blk.get("alpha", 0.12))))
                painter.drawRoundedRect(r, radius, radius)
            elif typ == "text":
                _draw_text(painter, r, blk, tu)
            elif typ == "value":
                _draw_value(painter, r, blk, tu)
            elif typ == "image":
                _draw_image(painter, r, blk, base_dir)
            elif typ == "bar":
                _draw_bar(painter, r, blk, unit, radius, tu)
            elif typ == "ring":
                _draw_ring(painter, r, blk, unit, tu)
            elif typ == "spark":
                _draw_spark(painter, r, blk, unit, tu)
            elif typ == "list":
                _draw_list(painter, r, blk, unit, tu)
            elif typ == "icon":
                _draw_icon(painter, r, blk)
        except (TypeError, ValueError, ZeroDivisionError):
            continue


def _font(unit, style, bold=None):
    size, is_bold, color = _FONT.get(style or "body", _FONT["body"])
    f = QFont()
    f.setPixelSize(max(8, int(round(unit * size))))
    f.setBold(bool(is_bold if bold is None else bold))
    return f, QColor(color)


def _align_flag(blk):
    a = blk.get("align") or "left"
    if a == "center":
        return Qt.AlignmentFlag.AlignHCenter
    if a == "right":
        return Qt.AlignmentFlag.AlignRight
    return Qt.AlignmentFlag.AlignLeft


def _draw_text(painter, rect, blk, unit):
    f, color = _font(unit, blk.get("style"))
    painter.setFont(f)
    painter.setPen(QPen(color))
    painter.drawText(rect, int(_align_flag(blk) | Qt.AlignmentFlag.AlignVCenter
                               | Qt.TextFlag.TextWordWrap),
                     str(blk.get("text") or ""))


def _draw_value(painter, rect, blk, unit):
    num = str(blk.get("value") or "")
    unit_txt = str(blk.get("unit") or "")
    prefix = str(blk.get("prefix") or "")
    f, color = _font(unit, blk.get("style") or "hero")
    painter.setFont(f)
    painter.setPen(QPen(color))
    fm = painter.fontMetrics()
    w_num = fm.horizontalAdvance(num)
    w_pre = fm.horizontalAdvance(prefix)
    f2 = QFont(f)
    f2.setPixelSize(max(8, int(round(unit * 0.115))))
    f2.setBold(False)
    fm2 = painter.fontMetrics()
    w_unit = fm2.horizontalAdvance(unit_txt) if unit_txt else 0
    total = w_pre + w_num + w_unit * 1.0
    align = blk.get("align") or "left"
    if align == "center":
        x = rect.center().x() - total / 2.0
    elif align == "right":
        x = rect.right() - total
    else:
        x = rect.left()
    baseline = rect.center().y() + fm.ascent() / 2.0 - fm.descent() / 4.0
    if prefix:
        painter.setFont(f2)
        painter.setPen(QPen(QColor("#9aa4ad")))
        painter.drawText(QPointF(x, baseline), prefix)
        x += w_pre
    painter.setFont(f)
    painter.setPen(QPen(color))
    painter.drawText(QPointF(x, baseline), num)
    if unit_txt:
        painter.setFont(f2)
        painter.setPen(QPen(QColor("#9aa4ad")))
        painter.drawText(QPointF(x + w_num + unit * 0.03, baseline), unit_txt)


def _draw_image(painter, rect, blk, base_dir):
    src = blk.get("src") or ""
    path = os.path.join(base_dir or "", src) if base_dir else src
    pm = _pixmap_for(path)
    if pm is None:
        return
    size = rect.size()
    scaled = pm.scaled(size.toSize(), Qt.AspectRatioMode.KeepAspectRatio,
                       Qt.TransformationMode.SmoothTransformation)
    if blk.get("fit") == "cover":
        scaled = pm.scaled(size.toSize(), Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                           Qt.TransformationMode.SmoothTransformation)
        painter.setClipRect(rect)
    x = rect.center().x() - scaled.width() / 2.0
    y = rect.center().y() - scaled.height() / 2.0
    painter.drawPixmap(int(x), int(y), scaled)
    painter.setClipping(False)


# ---- 内置矢量图标 ----------------------------------------------------------
# 全部按「正方形归一化」画：所有坐标都是边长的倍数，4K 与 1080 上形状一致，
# 放大到 2×2 磁贴也不会糊。插件只说图标名，颜色与画法由这里定。
_SUN = QColor("#ffcc4d")
_CLOUD = QColor("#e8eef5")
_CLOUD_DIM = QColor("#aeb9c4")
_WATER = QColor("#7fb8ff")
_SNOW = QColor("#dff1ff")
_BOLT = QColor("#ffd24d")


def _cloud_path(box):
    """一朵云的轮廓：底座圆角条 + 三个球，simplify 掉内部交线。"""
    w, h = box.width(), box.height()
    x, y = box.left(), box.top()
    path = QPainterPath()
    base = QRectF(x + w * 0.02, y + h * 0.56, w * 0.96, h * 0.34)
    path.addRoundedRect(base, h * 0.17, h * 0.17)
    path.addEllipse(QPointF(x + w * 0.34, y + h * 0.56), w * 0.19, h * 0.19)
    path.addEllipse(QPointF(x + w * 0.58, y + h * 0.47), w * 0.23, h * 0.23)
    path.addEllipse(QPointF(x + w * 0.24, y + h * 0.64), w * 0.15, h * 0.15)
    # 必须先设成 WindingFill：QPainterPath 默认是奇偶填充，四个图形叠在一起
    # 会把「叠了两次」的区域挖成洞，磁贴上就是一朵带窟窿的云（第一版就是这样）。
    path.setFillRule(Qt.FillRule.WindingFill)
    return path.simplified()


def _icon_sun(painter, box, r=0.26, rays=True):
    d = box.width()
    c = box.center()
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(_SUN)
    painter.drawEllipse(c, d * r, d * r)
    if not rays:
        return
    pen = QPen(_SUN)
    pen.setWidthF(max(1.4, d * 0.055))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    for i in range(8):
        a = math.radians(i * 45)
        painter.drawLine(
            QPointF(c.x() + math.cos(a) * d * 0.35, c.y() + math.sin(a) * d * 0.35),
            QPointF(c.x() + math.cos(a) * d * 0.45, c.y() + math.sin(a) * d * 0.45))
    painter.setPen(Qt.PenStyle.NoPen)


def _icon_cloud(painter, box, color=_CLOUD):
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    painter.drawPath(_cloud_path(box))


def _icon_moon(painter, box):
    d = box.width()
    c = box.center()
    full = QPainterPath()
    full.addEllipse(c, d * 0.30, d * 0.30)
    bite = QPainterPath()
    bite.addEllipse(QPointF(c.x() + d * 0.14, c.y() - d * 0.10), d * 0.28, d * 0.28)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(_CLOUD)
    painter.drawPath(full.subtracted(bite))


def _icon_drops(painter, box, n, length=0.16, width=None):
    """云下几道斜雨线。n 决定雨量感，heavy-rain 用得最多。"""
    d = box.width()
    base_y = box.top() + d * 0.80
    pen = QPen(_WATER)
    pen.setWidthF(max(1.4, d * (width or 0.055)))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)
    total = n
    for i in range(total):
        fx = 0.26 + (i * (0.46 / max(1, total - 1)) if total > 1 else 0.22)
        x0 = box.left() + d * fx
        painter.drawLine(QPointF(x0, base_y),
                         QPointF(x0 - d * 0.06, base_y + d * length))
    painter.setPen(Qt.PenStyle.NoPen)


def _icon_flakes(painter, box):
    d = box.width()
    base_y = box.top() + d * 0.80
    pen = QPen(_SNOW)
    pen.setWidthF(max(1.4, d * 0.05))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)
    r = d * 0.055
    for i in range(3):
        cx = box.left() + d * (0.30 + i * 0.20)
        for a in (0, 60, 120):
            ang = math.radians(a)
            painter.drawLine(
                QPointF(cx - math.cos(ang) * r, base_y - math.sin(ang) * r),
                QPointF(cx + math.cos(ang) * r, base_y + math.sin(ang) * r))
    painter.setPen(Qt.PenStyle.NoPen)


def _icon_bolt(painter, box):
    d = box.width()
    x, y = box.left(), box.top()
    pts = [QPointF(x + d * 0.50, y + d * 0.66),
           QPointF(x + d * 0.34, y + d * 0.90),
           QPointF(x + d * 0.48, y + d * 0.90),
           QPointF(x + d * 0.38, y + d * 1.06),
           QPointF(x + d * 0.70, y + d * 0.80),
           QPointF(x + d * 0.54, y + d * 0.80),
           QPointF(x + d * 0.64, y + d * 0.66)]
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(_BOLT)
    painter.drawPolygon(QPolygonF(pts))


def _icon_wind(painter, box):
    d = box.width()
    pen = QPen(_CLOUD)
    pen.setWidthF(max(1.6, d * 0.065))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    for i, fy in enumerate((0.36, 0.52, 0.68)):
        y = box.top() + d * fy
        w = 0.62 if i != 1 else 0.74
        path = QPainterPath(QPointF(box.left() + d * 0.16, y))
        path.cubicTo(QPointF(box.left() + d * (0.16 + w * 0.45), y - d * 0.10),
                     QPointF(box.left() + d * (0.16 + w * 0.70), y + d * 0.10),
                     QPointF(box.left() + d * (0.16 + w), y - d * 0.02))
        painter.drawPath(path)
    painter.setPen(Qt.PenStyle.NoPen)


def _draw_icon(painter, rect, blk):
    """把内置图标画进 rect（居中、等比）。

    图标名由 fnos_tv_plugin.ICONS 白名单把关，走到这里的一定认识；万一将来
    加了名字忘了加画法，退化成「多云」而不是空白格。
    """
    name = str(blk.get("name") or "cloudy")
    d = min(rect.width(), rect.height())
    if d < 6:
        return
    box = QRectF(rect.center().x() - d / 2.0, rect.center().y() - d / 2.0, d, d)
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    if name == "sun":
        _icon_sun(painter, box)
    elif name == "moon":
        _icon_moon(painter, box)
    elif name == "partly":
        small = QRectF(box.left() + d * 0.02, box.top() + d * 0.02,
                       d * 0.66, d * 0.66)
        _icon_sun(painter, small, r=0.22, rays=True)
        _icon_cloud(painter, QRectF(box.left() + d * 0.12, box.top() + d * 0.34,
                                    d * 0.88, d * 0.62))
    elif name == "overcast":
        _icon_cloud(painter, QRectF(box.left() + d * 0.22, box.top() + d * 0.06,
                                    d * 0.74, d * 0.52), _CLOUD_DIM)
        _icon_cloud(painter, QRectF(box.left() + d * 0.02, box.top() + d * 0.30,
                                    d * 0.88, d * 0.62))
    elif name == "fog":
        _icon_cloud(painter, QRectF(box.left() + d * 0.04, box.top() + d * 0.04,
                                    d * 0.92, d * 0.62))
        pen = QPen(_CLOUD_DIM)
        pen.setWidthF(max(1.4, d * 0.05))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        for fy, l, r in ((0.74, 0.18, 0.78), (0.86, 0.28, 0.88)):
            painter.drawLine(QPointF(box.left() + d * l, box.top() + d * fy),
                             QPointF(box.left() + d * r, box.top() + d * fy))
        painter.setPen(Qt.PenStyle.NoPen)
    elif name in ("drizzle", "rain", "heavy-rain"):
        _icon_cloud(painter, QRectF(box.left() + d * 0.04, box.top() + d * 0.02,
                                    d * 0.92, d * 0.64))
        n = {"drizzle": 2, "rain": 3, "heavy-rain": 4}[name]
        length = {"drizzle": 0.12, "rain": 0.17, "heavy-rain": 0.20}[name]
        _icon_drops(painter, box, n, length,
                    width=0.05 if name == "drizzle" else 0.06)
    elif name == "snow":
        _icon_cloud(painter, QRectF(box.left() + d * 0.04, box.top() + d * 0.02,
                                    d * 0.92, d * 0.64))
        _icon_flakes(painter, box)
    elif name == "thunder":
        _icon_cloud(painter, QRectF(box.left() + d * 0.04, box.top() + d * 0.02,
                                    d * 0.92, d * 0.60))
        _icon_bolt(painter, box)
    elif name == "wind":
        _icon_wind(painter, box)
    else:
        _icon_cloud(painter, box)

    painter.restore()


def _draw_bar(painter, rect, blk, unit, radius, text_unit=None):
    tu = float(text_unit or unit)
    val = float(blk.get("value") or 0.0)
    label = str(blk.get("label") or "")
    right = str(blk.get("text") or "")
    if label or right:
        f, color = _font(tu, "caption")
        painter.setFont(f)
        painter.setPen(QPen(color))
        head = QRectF(rect.left(), rect.top(), rect.width(),
                      rect.height() * 0.45)
        painter.drawText(head, int(Qt.AlignmentFlag.AlignLeft
                                   | Qt.AlignmentFlag.AlignVCenter), label)
        painter.drawText(head, int(Qt.AlignmentFlag.AlignRight
                                   | Qt.AlignmentFlag.AlignVCenter), right)
        track_top = rect.top() + rect.height() * 0.55
    else:
        track_top = rect.center().y()
    h = max(3.0, unit * 0.05)
    track = QRectF(rect.left(), track_top, rect.width(), h)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(255, 255, 255, 38))
    painter.drawRoundedRect(track, h / 2.0, h / 2.0)
    if val > 0:
        painter.setBrush(QColor("#4aa3ff"))
        painter.drawRoundedRect(QRectF(track.left(), track.top(),
                                       max(h, track.width() * val), h),
                                h / 2.0, h / 2.0)


def _draw_ring(painter, rect, blk, unit, text_unit=None):
    tu = float(text_unit or unit)
    val = float(blk.get("value") or 0.0)
    txt = str(blk.get("value_text") or "")
    side = min(rect.width(), rect.height())
    box = QRectF(rect.center().x() - side / 2.0,
                 rect.center().y() - side / 2.0, side, side).adjusted(
        unit * 0.04, unit * 0.04, -unit * 0.04, -unit * 0.04)
    w = max(3.0, unit * 0.07)
    pen = QPen(QColor(255, 255, 255, 40), w)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawEllipse(box)
    pen = QPen(QColor("#4aa3ff"), w)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)
    # 从 12 点开始顺时针，Qt 的角度单位是 1/16 度
    painter.drawArc(box, 90 * 16, int(-360 * 16 * max(0.0, min(1.0, val))))
    if txt:
        f, color = _font(tu, blk.get("style") or "body")
        painter.setFont(f)
        painter.setPen(QPen(color))
        inner = QRectF(box.left() + w, box.top() + w,
                       box.width() - 2 * w, box.height() - 2 * w)
        painter.drawText(inner, int(Qt.AlignmentFlag.AlignCenter), txt)


def _draw_spark(painter, rect, blk, unit, text_unit=None):
    pts = [float(v) for v in (blk.get("points") or [])]
    if len(pts) < 2:
        return
    lo, hi = min(pts), max(pts)
    span = (hi - lo) or 1.0
    step = rect.width() / float(len(pts) - 1)
    poly = QPolygonF()
    for i, v in enumerate(pts):
        poly.append(QPointF(rect.left() + i * step,
                            rect.bottom() - (v - lo) / span * rect.height()))
    pen = QPen(QColor("#4aa3ff"), max(2.0, unit * 0.02))
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.drawPolyline(poly)


def _draw_list(painter, rect, blk, unit, text_unit=None):
    items = blk.get("items") or []
    if not items:
        return
    row_h = rect.height() / float(len(items))
    f, color = _font(text_unit or unit, "body")
    painter.setFont(f)
    for i, it in enumerate(items):
        row = QRectF(rect.left(), rect.top() + i * row_h, rect.width(), row_h)
        painter.setPen(QPen(color))
        painter.drawText(row, int(Qt.AlignmentFlag.AlignLeft
                                  | Qt.AlignmentFlag.AlignVCenter),
                         str(it.get("label") or ""))
        painter.setPen(QPen(QColor("#ffffff")))
        painter.drawText(row, int(Qt.AlignmentFlag.AlignRight
                                  | Qt.AlignmentFlag.AlignVCenter),
                         str(it.get("value") or ""))


class PluginTile(QWidget):
    """首页/全部应用页里的一块插件磁贴。

    宿主只给 snapshot；本控件自己判断 version 变没变，变了才重绘（4K 上一次
    全量重绘不便宜，不能每秒无脑 update）。
    """

    clicked = pyqtSignal()

    def __init__(self, app, host, unit, radius, font_px, parent=None,
                 text_unit=None):
        super().__init__(parent)
        self.app = app or {}
        self.pid = str(self.app.get("plugin") or "")
        self.host = host
        self.unit = float(unit)
        self.radius = int(radius)
        self.font_px = int(font_px)
        # 几何尺度（内边距/进度条）与字号尺度分开：列表页的 unit 是缩略图
        # 尺寸，直接拿来算字号会得到 4px，字就没了。
        self.text_unit = float(text_unit or unit)
        self._version = -1
        self._payload = {}
        self._status = "idle"
        self._err = ""
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        # 卡片是实心色，自己负责整块重画：不透明 + 先铺底色，旧帧不会留下。
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        man = {}
        try:
            ent = (host.workers.get(self.pid).entry if host else None) or {}
            man = ent.get("manifest") or {}
        except (AttributeError, KeyError):
            man = {}
        self.layout_name = ((man.get("tile") or {}).get("layout")) or "hero"
        self.base_dir = ""
        try:
            self.base_dir = (host.workers.get(self.pid).entry or {}).get("dir") or ""
        except (AttributeError, KeyError):
            self.base_dir = ""

    # ---- 数据
    def tick(self):
        if not self.host:
            return
        snap = self.host.snapshot(self.pid)
        if snap.get("version") != self._version or snap.get("status") != self._status:
            self._version = snap.get("version")
            self._payload = snap.get("payload") or {}
            self._status = snap.get("status") or "idle"
            self._err = snap.get("error") or ""
            self.update()

    def payload(self):
        return self._payload

    # ---- 点击（手机遥控的触控板 / 鼠标）
    def mouseReleaseEvent(self, ev):
        if ev.button() == Qt.MouseButton.LeftButton and self.rect().contains(
                ev.position().toPoint()):
            self.setFocus()
            self.clicked.emit()
            ev.accept()
            return
        super().mouseReleaseEvent(ev)

    # ---- 绘制
    def paintEvent(self, _ev):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        # 1) 先铺自己那一块的壁纸：整块（含圆角外）都画满，等于把"透明"手工做出来。
        #    不这么做就得靠半透明控件 + 不清底，那样每帧累积，文字会叠。
        page = self.parentWidget()
        bg = QPixmap()
        if page is not None:
            bg = page_background(page.width(), page.height())
        if not bg.isNull():
            off = self.mapTo(page, self.rect().topLeft())
            painter.drawPixmap(self.rect(), bg,
                               QRect(off.x(), off.y(), self.width(), self.height()))
        else:
            painter.fillRect(self.rect(), QColor("#141518"))
        # 2) 圆角里叠玻璃：薄纱压一层保证白字可读，再叠 10% 白提亮。
        card = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        r = self.radius
        focused = self.hasFocus()
        path = QPainterPath()
        path.addRoundedRect(card, r, r)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.fillPath(path, CARD_BG_FOCUS if focused else CARD_BG)

        pad = card_rect_pad(self.unit)
        inner = card.adjusted(pad, pad, -pad, -pad)
        payload = self._payload or {}
        canvas = payload.get("canvas")
        if payload and (payload.get("blocks") or not payload.get("_preset_done")):
            cw, ch, blocks = P.tile_blocks(payload, self.layout_name)
        else:
            cw, ch, blocks = 10, 10, []
        if blocks:
            paint_blocks(painter, inner, blocks, (cw, ch), self.unit,
                         self.base_dir, r, text_unit=self.text_unit)
        else:
            self._paint_placeholder(painter, inner)

        if self._status == "error":
            dot = max(4.0, self.unit * 0.045)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#ffb020"))
            painter.drawEllipse(QPointF(card.right() - dot * 1.6,
                                        card.top() + dot * 1.6), dot / 2, dot / 2)
        if focused:
            pen = QPen(CARD_BORDER, max(1.0, self.unit / 85.0))
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(card, r, r)

    def _paint_placeholder(self, painter, inner):
        """还没有数据：画名字 + 状态，绝不留一张空白卡（像坏了）。"""
        f, color = _font(self.text_unit, "body")
        name = str(self.app.get("name") or self.pid)
        if self._status == "error":
            tip = "插件未响应"
        elif self._status in ("starting", "idle"):
            tip = "加载中…"
        else:
            tip = ""
        top = QRectF(inner.left(), inner.top(), inner.width(), inner.height() / 2)
        painter.setFont(f)
        painter.setPen(QPen(color))
        painter.drawText(top, int(Qt.AlignmentFlag.AlignLeft
                                  | Qt.AlignmentFlag.AlignBottom), name)
        if tip:
            f2, c2 = _font(self.text_unit, "caption")
            painter.setFont(f2)
            painter.setPen(QPen(QColor("#ffb020") if self._status == "error" else c2))
            painter.drawText(QRectF(inner.left(), inner.center().y(),
                                    inner.width(), inner.height() / 2),
                             int(Qt.AlignmentFlag.AlignLeft
                                 | Qt.AlignmentFlag.AlignTop
                                 | Qt.TextFlag.TextWordWrap),
                             tip if not self._err else tip + "\n" + self._err[:40])

    # ---- 与 QToolButton 对齐的最小接口（焦点/日志/无障碍都按 .text() 取名字）
    def text(self):
        return str(self.app.get("name") or self.pid)

    def focusInEvent(self, ev):
        super().focusInEvent(ev)
        self.update()

    def focusOutEvent(self, ev):
        super().focusOutEvent(ev)
        self.update()
