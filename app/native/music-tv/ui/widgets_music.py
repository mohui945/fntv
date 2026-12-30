"""音乐版自绘控件：胶囊标签、听点什么大卡、歌单/歌手/专辑卡、音乐库磁贴、胶囊按钮。

约定：
- 一切尺寸走 T.S()/T.F()（theme.py），禁止固定像素；
- 颜色沿用 theme.py 基调，音乐版强调色是 Android 原版的橙红 #f26a3d；
- 封面统一走 ImageStore（image_store.api.cover_url），页面里不出现 URL。
"""
from __future__ import annotations

import math
import threading

from PyQt6.QtCore import QPointF, QRect, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import (QColor, QFont, QFontMetrics, QLinearGradient, QPainter, QPainterPath,
                         QPen)
from PyQt6.QtWidgets import QWidget

from ui import theme as T
from ui.images import rounded_pixmap
from ui.widgets import Focusable, draw_icon, draw_text

# ---------------- 音乐版色板 ----------------
ORANGE = QColor("#f26a3d")          # 强调色：标签高亮 / 收藏
ORANGE_TEXT = QColor("#1c1109")     # 橙底上的深色字
GREEN = QColor("#35e0b8")           # 随机漫游（绿）
RED = QColor("#ff5f4a")             # 收藏（红）
CAPSULE_BG = QColor("#15171b")      # 标签胶囊底色
CAPSULE_BORDER = QColor("#2a2d33")
BTN_BG = QColor("#171a1f")
TEXT_SUB = QColor("#c6cad1")


def design_px(actual: float) -> float:
    """实际像素 -> 设计稿像素（T.S() 的逆运算），卡片尺寸统一按设计稿算再缩放。"""
    scale = T.scale() or 1.0
    return actual / scale


def with_alpha(color: QColor, alpha: int) -> QColor:
    c = QColor(color)
    c.setAlpha(alpha)
    return c


# ---------------------------------------------------------------- 登录兜底
_AUTH_LOCK = threading.Lock()
_AUTH_DONE = False


def ensure_auth(ctx) -> bool:
    """确保登录态可用（截图/冷启动时 main 里没人触发自动登录，这里兜一次）。"""
    global _AUTH_DONE
    with _AUTH_LOCK:
        if _AUTH_DONE:
            return True
        fn = getattr(ctx, "login_if_needed", None)
        ok = True
        if callable(fn):
            try:
                ok = bool(fn())
            except Exception:
                ok = False
        if ok:
            _AUTH_DONE = True
        return ok


# ---------------------------------------------------------------- 图标
def _arrow_head(p: QPainter, tip: QPointF, frm: QPointF, size: float, spread: float = 26.0):
    dx, dy = tip.x() - frm.x(), tip.y() - frm.y()
    length = math.hypot(dx, dy) or 1.0
    ux, uy = dx / length, dy / length
    for sign in (-1.0, 1.0):
        a = math.radians(spread * sign)
        rx = ux * math.cos(a) - uy * math.sin(a)
        ry = ux * math.sin(a) + uy * math.cos(a)
        p.drawLine(tip, QPointF(tip.x() - rx * size, tip.y() - ry * size))


def draw_music_icon(p: QPainter, kind: str, rect, color: QColor, thickness: float | None = None):
    """音乐版图标集（线条风格）：shuffle/heart/settings/switch/note/bars/folder/server。"""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(color)
    pen.setWidthF(thickness if thickness else max(1.5, T.raw(2.6)))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    r = QRectF(rect)
    x0, y0, w, h = r.x(), r.y(), r.width(), r.height()

    def pt(fx: float, fy: float) -> QPointF:
        return QPointF(x0 + w * fx, y0 + h * fy)

    if kind == "shuffle":
        # 两条交叉线 + 右侧箭头（素材里的随机播放图标）
        path1 = QPainterPath()
        path1.moveTo(pt(0.06, 0.66))
        path1.lineTo(pt(0.40, 0.66))
        path1.lineTo(pt(0.80, 0.26))
        p.drawPath(path1)
        _arrow_head(p, pt(0.80, 0.26), pt(0.40, 0.66), w * 0.20)
        path2 = QPainterPath()
        path2.moveTo(pt(0.06, 0.34))
        path2.lineTo(pt(0.40, 0.34))
        path2.lineTo(pt(0.80, 0.74))
        p.drawPath(path2)
        _arrow_head(p, pt(0.80, 0.74), pt(0.40, 0.34), w * 0.20)
    elif kind == "heart":
        path = QPainterPath()
        path.moveTo(pt(0.50, 0.26))
        path.cubicTo(pt(0.50, 0.06), pt(0.18, -0.02), pt(0.08, 0.20))
        path.cubicTo(pt(-0.04, 0.44), pt(0.20, 0.68), pt(0.50, 0.94))
        path.cubicTo(pt(0.80, 0.68), pt(1.04, 0.44), pt(0.92, 0.20))
        path.cubicTo(pt(0.82, -0.02), pt(0.50, 0.06), pt(0.50, 0.26))
        p.drawPath(path)
    elif kind == "settings":
        cx, cy = r.center().x(), r.center().y()
        rad = min(w, h) * 0.5
        p.drawEllipse(QRectF(cx - rad * 0.34, cy - rad * 0.34, rad * 0.68, rad * 0.68))
        for i in range(8):
            a = math.radians(i * 45.0 + 22.5)
            p.drawLine(QPointF(cx + math.cos(a) * rad * 0.56, cy + math.sin(a) * rad * 0.56),
                       QPointF(cx + math.cos(a) * rad * 0.92, cy + math.sin(a) * rad * 0.92))
    elif kind == "switch":
        p.drawLine(pt(0.08, 0.32), pt(0.74, 0.32))
        _arrow_head(p, pt(0.88, 0.32), pt(0.60, 0.32), w * 0.18)
        p.drawLine(pt(0.92, 0.68), pt(0.26, 0.68))
        _arrow_head(p, pt(0.12, 0.68), pt(0.40, 0.68), w * 0.18)
    elif kind == "note":
        p.setBrush(color)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QRectF(x0 + w * 0.10, y0 + h * 0.60, w * 0.34, h * 0.26))
        pen2 = QPen(color)
        pen2.setWidthF(thickness if thickness else max(1.5, T.raw(2.6)))
        pen2.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen2)
        p.drawLine(pt(0.42, 0.72), pt(0.42, 0.18))
        p.drawLine(pt(0.42, 0.18), pt(0.86, 0.28))
        p.drawLine(pt(0.86, 0.28), pt(0.86, 0.44))
    elif kind == "bars":
        for i, fy in enumerate((0.26, 0.5, 0.74)):
            p.setBrush(color)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QRectF(x0 + w * 0.10, y0 + h * fy - h * 0.055, w * 0.13, h * 0.11))
            pen2 = QPen(color)
            pen2.setWidthF(thickness if thickness else max(1.5, T.raw(2.6)))
            pen2.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen2)
            p.drawLine(pt(0.36, fy), pt(0.90, fy))
    elif kind == "folder":
        path = QPainterPath()
        path.moveTo(pt(0.06, 0.28))
        path.lineTo(pt(0.40, 0.28))
        path.lineTo(pt(0.50, 0.40))
        path.lineTo(pt(0.94, 0.40))
        path.lineTo(pt(0.94, 0.80))
        path.lineTo(pt(0.06, 0.80))
        path.closeSubpath()
        p.drawPath(path)
    elif kind == "server":
        for fy in (0.16, 0.54):
            p.drawRoundedRect(QRectF(x0 + w * 0.10, y0 + h * fy, w * 0.80, h * 0.28),
                              T.raw(3), T.raw(3))
            p.setBrush(color)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QRectF(x0 + w * 0.18, y0 + h * (fy + 0.095), w * 0.08, h * 0.08))
            p.setBrush(Qt.BrushStyle.NoBrush)
            pen2 = QPen(color)
            pen2.setWidthF(thickness if thickness else max(1.5, T.raw(2.6)))
            p.setPen(pen2)
            p.drawLine(pt(0.36, fy + 0.14), pt(0.80, fy + 0.14))
    else:
        draw_icon(p, kind, QRect(int(x0), int(y0), int(w), int(h)), color, thickness or T.raw(2.6))
    p.restore()


def paint_placeholder(p: QPainter, rect, radius: int, icon: str = "note",
                      bg: QColor | None = None, tint: QColor | None = None):
    """无封面时的占位块：卡片底色 + 居中小图标。"""
    p.save()
    p.setBrush(bg or T.CARD_BG)
    p.setPen(Qt.PenStyle.NoPen)
    p.drawRoundedRect(QRectF(rect), radius, radius)
    side = min(rect.width(), rect.height()) * 0.30
    box = QRectF(rect.center().x() - side / 2, rect.center().y() - side / 2, side, side)
    draw_music_icon(p, icon, box, tint or T.TEXT_FAINT)
    p.restore()


def paint_avatar(p: QPainter, rect, name: str):
    """圆形头像：名字首字母 + 橙到青的渐变底（对齐 Android 原版）。"""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    r = QRectF(rect)
    grad = QLinearGradient(r.topLeft(), r.bottomRight())
    grad.setColorAt(0.0, QColor("#f6b56d"))
    grad.setColorAt(0.52, QColor("#e8825c"))
    grad.setColorAt(1.0, QColor("#3f9d92"))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(grad)
    p.drawEllipse(r)
    letter = (name or "?").strip()[:1].upper() or "?"
    draw_text(p, QRect(int(r.x()), int(r.y()), int(r.width()), int(r.height())), letter,
              T.F(44, QFont.Weight.DemiBold), QColor("#ffffff"), Qt.AlignmentFlag.AlignCenter)
    p.restore()


class MusicCard(Focusable):
    """音乐版卡片基类：焦点时只画白色描边，不做整体缩放。

    Focusable 默认会整体放大 4.5%，卡片贴边绘制时会把封面/文字挤出裁剪区，
    音乐卡（封面+文字占满整个控件）改用纯描边方案。
    """

    def set_focused(self, v: bool):
        if self._focused == bool(v):
            return
        self._focused = bool(v)
        self.focus_changed.emit(self, self._focused)
        self.update()


# ---------------------------------------------------------------- 首页/我的 标签胶囊
class MusicTabs(QWidget):
    """右上角「首页 / 我的」胶囊标签。

    焦点在本区块时左右键切换，OK 激活（activated 信号带 "home"/"me"）。
    """
    activated = pyqtSignal(str)
    ITEMS = (("home", "首页"), ("me", "我的"))

    def __init__(self, active: str = "home", parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)
        self._active = 0 if active == "home" else 1
        self._index = self._active
        self._focused = False
        self._font = T.F(32, QFont.Weight.DemiBold)

    # ---- 状态 ----
    def set_active(self, name: str):
        self._active = 0 if name == "home" else 1
        self._index = self._active
        self.update()

    def active_name(self) -> str:
        return self.ITEMS[self._active][0]

    def set_focused(self, v: bool):
        if self._focused == bool(v):
            return
        self._focused = bool(v)
        self.update()

    def is_focused(self) -> bool:
        return self._focused

    def focus_index(self, idx: int):
        self._index = max(0, min(len(self.ITEMS) - 1, int(idx)))
        self.update()

    def activate(self):
        if 0 <= self._index < len(self.ITEMS):
            self.activated.emit(self.ITEMS[self._index][0])
    def pointer_click(self, pos) -> bool:
        """统一鼠标点击：按点击落在左/右半区选中对应标签并激活。"""
        if self.width() <= 0 or self.height() <= 0:
            return False
        pad = max(T.raw(3.0), T.S(4))
        cell_w = (self.width() - pad * 2) / 2.0
        idx = int((pos.x() - pad) // max(1.0, cell_w))
        if idx < 0 or idx >= len(self.ITEMS):
            return False
        if not (0 <= pos.y() <= self.height()):
            return False
        self._index = idx
        self.set_focused(True)
        self.activate()
        return True

    # ---- 绘制 ----
    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = self.width(), self.height()
        pad = max(T.raw(3.0), T.S(4))
        radius = (h - 1) / 2.0
        p.setBrush(CAPSULE_BG)
        p.setPen(QPen(CAPSULE_BORDER, max(1.0, T.raw(1.2))))
        p.drawRoundedRect(QRectF(0.5, 0.5, w - 1, h - 1), radius, radius)
        tw = (w - pad * 2) / 2.0
        for i, (_key, label) in enumerate(self.ITEMS):
            cell = QRectF(pad + i * tw, pad, tw, h - pad * 2)
            if i == self._active:
                p.setBrush(ORANGE)
                p.setPen(Qt.PenStyle.NoPen)
                p.drawRoundedRect(cell, cell.height() / 2.0, cell.height() / 2.0)
            color = ORANGE_TEXT if i == self._active else TEXT_SUB
            draw_text(p, QRect(int(cell.x()), 0, int(cell.width()), h), label, self._font, color,
                      Qt.AlignmentFlag.AlignCenter)
            if self._focused and i == self._index:
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(T.FOCUS, max(2.0, T.raw(2.4))))
                ring = cell.adjusted(T.raw(2.0), T.raw(2.0), -T.raw(2.0), -T.raw(2.0))
                p.drawRoundedRect(ring, ring.height() / 2.0, ring.height() / 2.0)
        p.end()


# ---------------------------------------------------------------- 听点什么 大卡
class HeroCard(MusicCard):
    """「听点什么」宽卡：随机漫游（三张封面扇形叠放）/ 收藏（一张封面）。"""

    def __init__(self, kind: str, title: str, image_store, parent=None):
        super().__init__(kind, parent)
        self.kind = kind
        self.title = title
        self.image_store = image_store
        self._cover_ids = []
        self._pms = {}
        self._url_to_cid = {}
        if kind == "roam":
            self.tint_top = QColor("#11261f")
            self.tint_bottom = QColor("#0a1310")
            self.accent = GREEN
            self.icon = "shuffle"
        else:
            self.tint_top = QColor("#251214")
            self.tint_bottom = QColor("#140b0c")
            self.accent = RED
            self.icon = "heart"
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)

    # ---- 数据 ----
    def set_cover_ids(self, cover_ids):
        ids = [c for c in (cover_ids or []) if c]
        if ids == self._cover_ids:
            return
        self._cover_ids = ids
        self._pms = {}
        self._url_to_cid = {}
        for cid in ids[:3 if self.kind == "roam" else 1]:
            url = self.image_store.api.cover_url(cid, 500)
            if not url:
                continue
            self._url_to_cid[url] = cid
            pm = self.image_store.get(url, self._on_pm)
            if pm is not None:
                self._pms[cid] = pm
        self.update()

    def _on_pm(self, url, pm):
        cid = self._url_to_cid.get(url)
        if cid:
            self._pms[cid] = pm
            self.update()

    # ---- 绘制 ----
    def paint_content(self, p: QPainter):
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        w, h = self.width(), self.height()
        radius = T.S(18)
        grad = QLinearGradient(0, 0, w, h)
        grad.setColorAt(0.0, self.tint_top)
        grad.setColorAt(1.0, self.tint_bottom)
        p.setBrush(grad)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(0, 0, w, h), radius, radius)

        # 圆形图标底
        d = T.S(100)
        ix, iy = T.S(36), T.S(36)
        p.setBrush(QColor(0, 0, 0, 95))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QRectF(ix, iy, d, d))
        draw_music_icon(p, self.icon, QRectF(ix + d * 0.26, iy + d * 0.26, d * 0.48, d * 0.48),
                        self.accent, max(2.0, T.raw(3.4)))

        # 封面
        if self.kind == "roam":
            self._paint_fan(p, w, h)
        else:
            self._paint_single(p, w, h)

        # 标题（左下）
        draw_text(p, QRect(T.S(36), h - T.S(98), int(w * 0.60), T.S(52)), self.title,
                  T.F(38, QFont.Weight.DemiBold), T.TEXT)

    def _paint_fan(self, p: QPainter, w: int, h: int):
        side = T.S(200)
        if side > h - T.S(44):
            side = h - T.S(44)
        centers = (w * 0.47, w * 0.67, w * 0.87)
        angles = (-14.0, -2.0, 12.0)
        offsets = (T.S(14), T.S(4), -T.S(6))
        cids = self._cover_ids[:3]
        for i, cx in enumerate(centers):
            pm = self._pms.get(cids[i]) if i < len(cids) else None
            cy = h * 0.5 + offsets[i]
            p.save()
            p.translate(QPointF(cx, cy))
            p.rotate(angles[i])
            if pm is not None and not pm.isNull():
                p.drawPixmap(int(-side / 2), int(-side / 2),
                             rounded_pixmap(pm, int(side), int(side), T.S(12)))
            else:
                paint_placeholder(p, QRect(int(-side / 2), int(-side / 2), int(side), int(side)),
                                  T.S(12), "note", bg=QColor("#1d2027"))
            p.restore()

    def _paint_single(self, p: QPainter, w: int, h: int):
        side = T.S(210)
        if side > h - T.S(44):
            side = h - T.S(44)
        cx = w * 0.70
        cy = h * 0.5
        cids = self._cover_ids[:1]
        pm = self._pms.get(cids[0]) if cids else None
        if pm is not None and not pm.isNull():
            p.drawPixmap(int(cx - side / 2), int(cy - side / 2),
                         rounded_pixmap(pm, int(side), int(side), T.S(14)))
        else:
            paint_placeholder(p, QRect(int(cx - side / 2), int(cy - side / 2), int(side), int(side)),
                              T.S(14), "heart", bg=QColor("#241416"), tint=with_alpha(RED, 120))

    def ring_radius(self) -> int:
        return T.S(18)


# ---------------------------------------------------------------- 歌单卡
class PlaylistCard(MusicCard):
    """歌单卡：方形封面 + 名称 + 「歌单」副标题（首页网格用）。"""
    TEXT_H = 78

    def __init__(self, playlist, image_store, width: int, parent=None):
        super().__init__(playlist, parent)
        self.image_store = image_store
        self._pm = None
        self.card_width = max(80, int(width))
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setFixedSize(T.S(self.card_width), T.S(self.card_width + self.TEXT_H))
        self._load()

    def set_card_width(self, width: int):
        width = max(80, int(width))
        if width == self.card_width:
            return
        self.card_width = width
        self.setFixedSize(T.S(width), T.S(width + self.TEXT_H))
        self.update()

    def _cover_id(self):
        return getattr(self.data, "cover_id", None)

    def _load(self):
        cid = self._cover_id()
        if not cid:
            return
        url = self.image_store.api.cover_url(cid, 500)
        pm = self.image_store.get(url, self._on_pm) if url else None
        if pm is not None:
            self._pm = pm

    def _on_pm(self, url, pm):
        self._pm = pm
        self.update()

    def paint_content(self, p: QPainter):
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        w = T.S(self.card_width)
        pad = T.S(3)          # 内缩一点，焦点描边不压住封面和文字
        side = w - pad * 2
        radius = T.S(12)
        if self._pm is not None and not self._pm.isNull():
            p.drawPixmap(pad, pad, rounded_pixmap(self._pm, side, side, radius))
        else:
            paint_placeholder(p, QRect(pad, pad, side, side), radius, "note")
        tx = T.S(8)           # 文字再内缩一点，焦点描边不压字
        tw = w - tx * 2
        draw_text(p, QRect(tx, pad + side + T.S(10), tw, T.S(38)),
                  getattr(self.data, "name", ""), T.F_medium(27), T.TEXT)
        draw_text(p, QRect(tx, pad + side + T.S(48), tw, T.S(28)), "歌单", T.F_normal(21),
                  T.TEXT_DIM)

    def ring_radius(self) -> int:
        return T.S(12)


# ---------------------------------------------------------------- 歌手卡
class ArtistCard(MusicCard):
    """歌手卡：圆形头像 + 名字 + 「N 首歌曲」（我的页横排用）。"""
    H = 112

    def __init__(self, artist, image_store, width: int, parent=None):
        super().__init__(artist, parent)
        self.image_store = image_store
        self._pm = None
        self.card_width = max(120, int(width))
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setFixedSize(T.S(self.card_width), T.S(self.H))
        self._load()

    def set_card_width(self, width: int):
        width = max(120, int(width))
        if width == self.card_width:
            return
        self.card_width = width
        self.setFixedSize(T.S(width), T.S(self.H))
        self.update()

    def _load(self):
        cid = getattr(self.data, "cover_id", None)
        if not cid:
            return
        url = self.image_store.api.cover_url(cid, 300)
        pm = self.image_store.get(url, self._on_pm) if url else None
        if pm is not None:
            self._pm = pm

    def _on_pm(self, url, pm):
        self._pm = pm
        self.update()

    def paint_content(self, p: QPainter):
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        d = T.S(96)
        y = (T.S(self.H) - d) // 2
        if self._pm is not None and not self._pm.isNull():
            p.drawPixmap(0, y, rounded_pixmap(self._pm, d, d, d // 2))
        else:
            p.setBrush(T.CARD_BG)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QRectF(0, y, d, d))
            name = getattr(self.data, "name", "") or ""
            draw_text(p, QRect(0, y, d, d), (name.strip()[:1] or "?").upper(),
                      T.F(38, QFont.Weight.DemiBold), T.TEXT_FAINT, Qt.AlignmentFlag.AlignCenter)
        w = T.S(self.card_width)
        tx = d + T.S(16)
        draw_text(p, QRect(tx, T.S(16), w - tx, T.S(38)),
                  getattr(self.data, "name", ""), T.F_medium(27), T.TEXT)
        count = int(getattr(self.data, "track_count", 0) or 0)
        draw_text(p, QRect(tx, T.S(58), w - tx, T.S(28)),
                  ("%d 首歌曲" % count) if count else "歌手", T.F_normal(21), T.TEXT_DIM)


# ---------------------------------------------------------------- 专辑卡
class AlbumCard(MusicCard):
    """专辑卡：方形封面 + 名称 + 歌手（我的页横排用）。"""
    TEXT_H = 72

    def __init__(self, album, image_store, width: int, parent=None):
        super().__init__(album, parent)
        self.image_store = image_store
        self._pm = None
        self.card_width = max(100, int(width))
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setFixedSize(T.S(self.card_width), T.S(self.card_width + self.TEXT_H))
        self._load()

    def set_card_width(self, width: int):
        width = max(100, int(width))
        if width == self.card_width:
            return
        self.card_width = width
        self.setFixedSize(T.S(width), T.S(width + self.TEXT_H))
        self.update()

    def _load(self):
        cid = getattr(self.data, "cover_id", None)
        if not cid:
            return
        url = self.image_store.api.cover_url(cid, 400)
        pm = self.image_store.get(url, self._on_pm) if url else None
        if pm is not None:
            self._pm = pm

    def _on_pm(self, url, pm):
        self._pm = pm
        self.update()

    def paint_content(self, p: QPainter):
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        w = T.S(self.card_width)
        pad = T.S(3)          # 内缩一点，焦点描边不压住封面和文字
        side = w - pad * 2
        radius = T.S(10)
        if self._pm is not None and not self._pm.isNull():
            p.drawPixmap(pad, pad, rounded_pixmap(self._pm, side, side, radius))
        else:
            paint_placeholder(p, QRect(pad, pad, side, side), radius, "note")
        tx = T.S(8)           # 文字再内缩一点，焦点描边不压字
        tw = w - tx * 2
        draw_text(p, QRect(tx, pad + side + T.S(8), tw, T.S(36)),
                  getattr(self.data, "name", ""), T.F_medium(26), T.TEXT)
        artist = getattr(self.data, "artist_name", None) or "未知歌手"
        draw_text(p, QRect(tx, pad + side + T.S(44), tw, T.S(26)), artist, T.F_normal(20),
                  T.TEXT_DIM)

    def ring_radius(self) -> int:
        return T.S(10)


# ---------------------------------------------------------------- 音乐库磁贴
class LibraryTile(MusicCard):
    """音乐库磁贴：图标块 + 名称 + 副标题（全部歌曲 / 收藏 / 共享库）。"""
    W = 320
    H = 122

    def __init__(self, key: str, title: str, subtitle: str, icon: str, tint: QColor, parent=None):
        super().__init__(key, parent)
        self.key = key
        self.title = title
        self.subtitle = subtitle
        self.icon = icon
        self.tint = QColor(tint)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setFixedSize(T.S(self.W), T.S(self.H))

    def paint_content(self, p: QPainter):
        w, h = T.S(self.W), T.S(self.H)
        p.setBrush(T.CARD_BG_FOCUS if self.is_focused() else T.CARD_BG)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(0, 0, w, h), T.S(14), T.S(14))
        box = T.S(72)
        bx, by = T.S(20), (h - box) // 2
        p.setBrush(with_alpha(self.tint, 42))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(bx, by, box, box), T.S(18), T.S(18))
        draw_music_icon(p, self.icon, QRectF(bx + box * 0.26, by + box * 0.26, box * 0.48, box * 0.48),
                        self.tint, max(2.0, T.raw(2.8)))
        tx = bx + box + T.S(20)
        draw_text(p, QRect(tx, T.S(26), w - tx - T.S(16), T.S(40)), self.title,
                  T.F_medium(28), T.TEXT)
        draw_text(p, QRect(tx, T.S(70), w - tx - T.S(16), T.S(28)), self.subtitle,
                  T.F_normal(21), T.TEXT_DIM)

    def ring_radius(self) -> int:
        return T.S(14)


# ---------------------------------------------------------------- 胶囊按钮
class PillButton(QWidget):
    """「设置 / 切换账号」小胶囊按钮（我的页用户行右侧）。"""
    activated = pyqtSignal(str)

    def __init__(self, key: str, label: str, icon: str, parent=None):
        super().__init__(parent)
        self.key = key
        self.label = label
        self.icon = icon
        self._focused = False
        self._font = T.F(26, QFont.Weight.Medium)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)
        pad_l, gap, pad_r = T.S(26), T.S(12), T.S(30)
        self._icon = T.S(28)
        text_w = QFontMetrics(self._font).horizontalAdvance(label)
        width = pad_l + self._icon + gap + text_w + pad_r
        self.setFixedSize(width, T.S(68))

    def set_focused(self, v: bool):
        if self._focused == bool(v):
            return
        self._focused = bool(v)
        self.update()

    def is_focused(self) -> bool:
        return self._focused

    def activate(self):
        self.activated.emit(self.key)

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = self.width(), self.height()
        radius = h / 2.0
        p.setBrush(T.CARD_BG_FOCUS if self._focused else BTN_BG)
        p.setPen(QPen(T.FOCUS, max(2.0, T.raw(2.4))) if self._focused
                 else QPen(CAPSULE_BORDER, max(1.0, T.raw(1.2))))
        ins = T.raw(1.0)
        p.drawRoundedRect(QRectF(ins, ins, w - ins * 2, h - ins * 2), radius, radius)
        icon_rect = QRectF(T.S(26), (h - self._icon) / 2.0, self._icon, self._icon)
        draw_music_icon(p, self.icon, icon_rect, T.TEXT if self._focused else TEXT_SUB,
                        max(1.5, T.raw(2.2)))
        tx = T.S(26) + self._icon + T.S(12)
        draw_text(p, QRect(int(tx), 0, int(w - tx - T.S(12)), h), self.label, self._font,
                  T.TEXT if self._focused else TEXT_SUB)
        p.end()
