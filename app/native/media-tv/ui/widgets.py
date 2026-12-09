"""通用控件：卡片、横向滚动行、顶栏、图标按钮。全部自绘，保证 4K 下轻量。"""
from __future__ import annotations

from PyQt6.QtCore import (QEasingCurve, QPoint, QPropertyAnimation, QRect, QRectF, QSize, Qt,
                          QTimer, QVariantAnimation, pyqtSignal)
from PyQt6.QtGui import (QBrush, QColor, QFont, QFontMetrics, QLinearGradient, QPainter,
                         QPainterPath, QPen, QPixmap)
from PyQt6.QtWidgets import QWidget

from ui import theme as T
from .images import rounded_pixmap


# ---------------------------------------------------------------- 图标
def draw_icon(p: QPainter, kind: str, rect: QRect, color: QColor, thickness: float = 2.0):
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(color)
    pen.setWidthF(thickness)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    r = QRectF(rect)
    if kind == "search":
        d = r.width() * 0.62
        p.drawEllipse(QRectF(r.center().x() - d * 0.62, r.center().y() - d * 0.62, d, d))
        p.drawLine(QPoint(int(r.center().x() + d * 0.12), int(r.center().y() + d * 0.12)),
                   QPoint(int(r.right() - r.width() * 0.1), int(r.bottom() - r.height() * 0.1)))
    elif kind == "refresh":
        arc = QRectF(r.adjusted(r.width() * 0.12, r.height() * 0.12, -r.width() * 0.12, -r.height() * 0.12))
        p.drawArc(arc, 45 * 16, 290 * 16)
        # 箭头
        tip = QPoint(int(arc.right()), int(arc.center().y()))
        p.setBrush(color)
        p.setPen(Qt.PenStyle.NoPen)
        path = QPainterPath()
        path.moveTo(tip.x() + r.width() * 0.06, tip.y() - r.height() * 0.16)
        path.lineTo(tip.x() + r.width() * 0.20, tip.y() + r.height() * 0.02)
        path.lineTo(tip.x() + r.width() * 0.02, tip.y() + r.height() * 0.02)
        path.closeSubpath()
        p.drawPath(path)
    elif kind == "person":
        head = r.height() * 0.32
        p.setBrush(color)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QRectF(r.center().x() - head / 2, r.top() + r.height() * 0.14, head, head))
        body = QRectF(r.left() + r.width() * 0.18, r.top() + r.height() * 0.55,
                      r.width() * 0.64, r.height() * 0.5)
        path = QPainterPath()
        path.moveTo(body.left(), body.bottom())
        path.arcTo(QRectF(body.left(), body.top(), body.width(), body.height() * 1.4), 180, -180)
        path.closeSubpath()
        p.drawPath(path)
    elif kind == "menu":
        for i in range(3):
            y = r.top() + r.height() * (0.28 + 0.22 * i)
            p.drawLine(QPoint(int(r.left() + r.width() * 0.14), int(y)),
                       QPoint(int(r.right() - r.width() * 0.14), int(y)))
    elif kind == "play":
        p.setBrush(color)
        p.setPen(Qt.PenStyle.NoPen)
        path = QPainterPath()
        path.moveTo(r.left() + r.width() * 0.28, r.top() + r.height() * 0.18)
        path.lineTo(r.left() + r.width() * 0.28, r.bottom() - r.height() * 0.18)
        path.lineTo(r.right() - r.width() * 0.16, r.center().y())
        path.closeSubpath()
        p.drawPath(path)
    elif kind == "pause":
        p.setBrush(color)
        p.setPen(Qt.PenStyle.NoPen)
        w = r.width() * 0.16
        p.drawRect(QRectF(r.left() + r.width() * 0.24, r.top() + r.height() * 0.2, w, r.height() * 0.6))
        p.drawRect(QRectF(r.left() + r.width() * 0.58, r.top() + r.height() * 0.2, w, r.height() * 0.6))
    elif kind == "back":
        pen2 = QPen(color); pen2.setWidthF(thickness * 1.2); pen2.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen2)
        p.drawLine(QPoint(int(r.center().x() + r.width() * 0.2), int(r.top() + r.height() * 0.12)),
                   QPoint(int(r.center().x() - r.width() * 0.2), int(r.center().y())))
        p.drawLine(QPoint(int(r.center().x() - r.width() * 0.2), int(r.center().y())),
                   QPoint(int(r.center().x() + r.width() * 0.2), int(r.bottom() - r.height() * 0.12)))
    p.restore()


def draw_text(p: QPainter, rect: QRect, text: str, font: QFont, color: QColor,
              align=Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, elide=True):
    if not text:
        return
    p.save()
    p.setFont(font)
    p.setPen(color)
    fm = QFontMetrics(font)
    if elide:
        text = fm.elidedText(text, Qt.TextElideMode.ElideRight, rect.width())
    p.drawText(rect, int(align), text)
    p.restore()


# ---------------------------------------------------------------- 基类
class Focusable(QWidget):
    """带焦点环的卡片基类：白描边 + 轻微放大。"""
    activated = pyqtSignal(object)
    context_activated = pyqtSignal(object)      # 长按 OK / 菜单键
    focus_changed = pyqtSignal(object, bool)

    def __init__(self, data=None, parent=None):
        super().__init__(parent)
        self.data = data
        self._focused = False
        self._zoom = 1.0
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(120)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_zoom)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setMouseTracking(False)

    def _on_zoom(self, v):
        self._zoom = float(v)
        self.update()

    def set_focused(self, v: bool):
        if self._focused == bool(v):
            return
        self._focused = bool(v)
        self._anim.stop()
        self._anim.setStartValue(self._zoom)
        self._anim.setEndValue(1.045 if v else 1.0)
        self._anim.start()
        self.focus_changed.emit(self, self._focused)
        self.update()

    def is_focused(self) -> bool:
        return self._focused

    def activate(self):
        self.activated.emit(self.data)

    def paint_focus_ring(self, p: QPainter, rect: QRect, radius: int = 12):
        if not self._focused:
            return
        p.save()
        pen = QPen(T.FOCUS)
        pen.setWidthF(max(2.0, T.raw(3.0)))
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        inset = T.raw(2.0)
        rr = QRectF(rect).adjusted(inset, inset, -inset, -inset)
        p.drawRoundedRect(rr, radius, radius)
        p.restore()

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        if self._zoom != 1.0:
            c = self.rect().center()
            p.translate(c)
            p.scale(self._zoom, self._zoom)
            p.translate(-c)
        self.paint_content(p)
        p.resetTransform()
        self.paint_focus_ring(p, self.rect(), self.ring_radius())
        p.end()

    def ring_radius(self) -> int:
        return T.S(6)

    def paint_content(self, p: QPainter):
        pass


class WideCard(Focusable):
    """继续播放卡：16:9 缩略图 + 进度条 + 片名 + 集数（对齐 Android 原版尺寸）。"""
    W = 268
    IMG_H = 151
    TEXT_H = 56

    def __init__(self, item, image_store, parent=None):
        super().__init__(item, parent)
        self.image_store = image_store
        self._pm = None
        self.setFixedSize(T.S(self.W), T.S(self.IMG_H + self.TEXT_H))
        self._load()

    def _load(self):
        url = self.image_store.api.image_url(getattr(self.data, "poster", ""), 600)
        self._pm = self.image_store.get(url, self._on_pm)

    def _on_pm(self, url, pm):
        self._pm = pm
        self.update()

    def paint_content(self, p: QPainter):
        w = T.S(self.W)
        img_h = T.S(self.IMG_H)
        if self._pm is not None and not self._pm.isNull():
            rp = rounded_pixmap(self._pm, w, img_h, T.S(8))
            p.drawPixmap(0, 0, rp)
        else:
            p.setBrush(T.CARD_BG)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(QRectF(0, 0, w, img_h), T.S(8), T.S(8))
        # 进度条
        ratio = self.data.progress_ratio
        if ratio > 0:
            bar_h = max(2, T.S(4))
            by = img_h - bar_h
            p.fillRect(QRect(0, by, w, bar_h), T.PROGRESS_TRACK)
            p.fillRect(QRect(0, by, int(w * ratio), bar_h), T.PROGRESS_FILL)
        # 文字（原版：卡片下方居中，片名 26px，副标题 20px）
        title_rect = QRect(T.S(4), img_h + T.S(6), w - T.S(8), T.S(28))
        title = getattr(self.data, "display_title", "") or self.data.title
        draw_text(p, title_rect, title, T.F_medium(22), T.TEXT,
                  Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)
        sub = getattr(self.data, "continue_label", None) or self.data.subtitle
        if sub:
            sub_rect = QRect(T.S(4), img_h + T.S(34), w - T.S(8), T.S(20))
            draw_text(p, sub_rect, sub, T.F_normal(17), T.TEXT_DIM,
                      Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)


class PosterCard(Focusable):
    """2:3 海报卡（对齐 Android 原版）：左上评分徽标、右下分辨率角标、下方片名+meta。"""
    W = 278
    RATIO = 1.5
    TEXT_H = 58

    def __init__(self, item, image_store, width=None, show_subtitle=True, parent=None):
        super().__init__(item, parent)
        self.image_store = image_store
        self.W = width or self.W
        self.show_subtitle = show_subtitle
        self._pm = None
        self._img_h = int(self.W * self.RATIO)
        self.setFixedSize(T.S(self.W), T.S(self._img_h + (self.TEXT_H if show_subtitle else 14)))
        self._load()

    def _load(self):
        url = self.image_store.api.image_url(getattr(self.data, "poster", ""), 500)
        self._pm = self.image_store.get(url, self._on_pm)

    def _on_pm(self, url, pm):
        self._pm = pm
        self.update()

    # ---- 数据辅助 ----
    def _year(self) -> str:
        d = getattr(self.data, "release_date", "") or ""
        return d[:4] if d else ""

    def _meta(self) -> str:
        it = self.data
        year = self._year()
        typ = getattr(it, "type", "")
        if typ == "TV":
            n = int(getattr(it, "local_number_of_episodes", 0) or 0) or int(getattr(it, "number_of_episodes", 0) or 0)
            if n:
                prefix = "共 %d 集" % n
            elif getattr(it, "season_number", 0):
                prefix = "第 %d 季" % it.season_number
            else:
                prefix = "剧集"
            return prefix + (" · " + year if year else "")
        return year

    def _resolutions(self) -> list:
        ms = getattr(self.data, "media_stream", {}) or {}
        res = ms.get("resolutions") or []
        out = []
        for r in res[:2]:
            out.append(str(r).upper())
        return out

    def paint_content(self, p: QPainter):
        w = T.S(self.W)
        h = T.S(self._img_h)
        radius = T.S(8)
        if self._pm is not None and not self._pm.isNull():
            p.drawPixmap(0, 0, rounded_pixmap(self._pm, w, h, radius))
        else:
            p.setBrush(T.CARD_BG)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(QRectF(0, 0, w, h), radius, radius)
        # 左上：评分徽标（原版是浅灰底 + 数字，无星号）
        try:
            score_val = float(getattr(self.data, "vote_average", "") or 0)
        except (TypeError, ValueError):
            score_val = 0.0
        if score_val > 0:
            text = "%.1f" % score_val
            fm = QFontMetrics(T.F_medium(19))
            bw = fm.horizontalAdvance(text) + T.S(22)
            badge = QRect(T.S(8), T.S(8), bw, T.S(30))
            p.setBrush(QColor(230, 230, 235, 235))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(QRectF(badge), T.S(6), T.S(6))
            draw_text(p, badge, text, T.F_medium(19), QColor("#14161a"),
                      Qt.AlignmentFlag.AlignCenter)
        # 右下：分辨率角标
        res = self._resolutions()
        if res:
            fm = QFontMetrics(T.F_medium(17))
            x = w - T.S(8)
            for label in reversed(res):
                bw = fm.horizontalAdvance(label) + T.S(16)
                chip = QRect(int(x - bw), int(h - T.S(38)), int(bw), T.S(28))
                p.setBrush(QColor(0, 0, 0, 190))
                p.setPen(Qt.PenStyle.NoPen)
                p.drawRoundedRect(QRectF(chip), T.S(5), T.S(5))
                draw_text(p, chip, label, T.F_medium(17), QColor("#e8e8ec"),
                          Qt.AlignmentFlag.AlignCenter)
                x -= bw + T.S(6)
        if self.show_subtitle:
            draw_text(p, QRect(T.S(2), h + T.S(4), w - T.S(4), T.S(30)),
                      getattr(self.data, "title", ""), T.F_medium(22), T.TEXT,
                      Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)
            meta = self._meta()
            if meta:
                draw_text(p, QRect(T.S(2), h + T.S(34), w - T.S(4), T.S(22)),
                          meta, T.F_normal(17), T.TEXT_DIM,
                          Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)

    def ring_radius(self) -> int:
        return T.S(8)


class LibraryCard(Focusable):
    """媒体库卡：3 张海报拼贴 + 底部库名（对齐原版尺寸）。"""
    W = 380
    H = 240

    def __init__(self, library, image_store, parent=None):
        super().__init__(library, parent)
        self.image_store = image_store
        self._pms = []
        self.setFixedSize(T.S(self.W), T.S(self.H))
        urls = [self.image_store.api.image_url(p, 300) for p in (library.posters or []) if p]
        if not urls and getattr(library, "poster", ""):
            urls = [self.image_store.api.image_url(library.poster, 600)]
        self._urls = urls[:3]
        for u in self._urls:
            self.image_store.get(u, self._on_pm)

    def _on_pm(self, url, pm):
        self._pms.append(pm)
        self.update()

    def paint_content(self, p: QPainter):
        w = T.S(self.W)
        h = T.S(self.H)
        p.setBrush(T.CARD_BG)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(0, 0, w, h), T.S(10), T.S(10))
        if len(self._pms) == 1:
            p.drawPixmap(0, 0, rounded_pixmap(self._pms[0], w, h, T.S(10)))
        elif len(self._pms) >= 2:
            gap = T.S(4)
            n = min(3, len(self._pms))
            cw = (w - gap * (n - 1)) / n
            for i in range(n):
                p.drawPixmap(int(i * (cw + gap)), 0,
                             rounded_pixmap(self._pms[i], int(cw), h, T.S(6)))
        # 底部渐变 + 库名
        grad = QLinearGradient(0, h * 0.45, 0, h)
        grad.setColorAt(0, QColor(0, 0, 0, 0))
        grad.setColorAt(1, QColor(0, 0, 0, 215))
        p.setBrush(QBrush(grad))
        p.setPen(Qt.PenStyle.NoPen)
        path = QPainterPath()
        path.addRoundedRect(QRectF(0, 0, w, h), T.S(10), T.S(10))
        p.setClipPath(path)
        p.drawRect(QRectF(0, h * 0.45, w, h * 0.55))
        p.setClipping(False)
        draw_text(p, QRect(T.S(12), h - T.S(58), w - T.S(24), T.S(46)),
                  getattr(self.data, "title", ""), T.F_medium(26), T.TEXT,
                  Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)

    def ring_radius(self) -> int:
        return T.S(10)


class ClassifyCard(Focusable):
    W = 274
    H = 150

    def __init__(self, label, count, image_store=None, parent=None):
        super().__init__((label, count), parent)
        self.label = label
        self.count = count
        self.setFixedSize(T.S(self.W), T.S(self.H))

    def paint_content(self, p: QPainter):
        w, h = T.S(self.W), T.S(self.H)
        p.setBrush(T.CARD_BG_FOCUS if self.is_focused() else T.CARD_BG)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(0, 0, w, h), T.S(10), T.S(10))
        draw_text(p, QRect(0, T.S(14), w, T.S(46)), self.label, T.F_medium(30), T.TEXT,
                  Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)
        draw_text(p, QRect(0, T.S(66), w, T.S(34)), "%d 部" % self.count, T.F_normal(20), T.TEXT_DIM,
                  Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)

    def ring_radius(self) -> int:
        return T.S(10)


class ClassifyItem(Focusable):
    """分类的竖排条目：左边名称、右边数量，一行一条往下摞。

    首页原来用的是 ClassifyCard（274x150 的大方块）横着排一行，五个分类
    就把整行占满、最右边的还被裁掉。改成窄条竖排后，一列下来一眼能看全。
    """
    W = 310
    H = 84

    def __init__(self, label, count, parent=None):
        super().__init__((label, count), parent)
        self.label = label
        self.count = count
        self.setFixedSize(T.S(self.W), T.S(self.H))

    def paint_content(self, p: QPainter):
        w, h = T.S(self.W), T.S(self.H)
        p.setBrush(T.CARD_BG_FOCUS if self.is_focused() else T.CARD_BG)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(0, 0, w, h), T.S(10), T.S(10))
        draw_text(p, QRect(T.S(26), 0, w - T.S(120), h), self.label, T.F_medium(26), T.TEXT,
                  Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        draw_text(p, QRect(w - T.S(112), 0, T.S(90), h), "%d 部" % self.count,
                  T.F_normal(18), T.TEXT_DIM,
                  Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

    def ring_radius(self) -> int:
        return T.S(10)


class ActionCard(Focusable):
    """更多页/设置页的功能卡：图标 + 标题 + 副标题"""
    W = 239
    H = 234

    def __init__(self, key, title, subtitle="", icon="menu", parent=None):
        super().__init__((key, title, subtitle), parent)
        self.key = key
        self.title = title
        self.subtitle = subtitle
        self.icon = icon
        self.setFixedSize(T.S(self.W), T.S(self.H))

    def paint_content(self, p: QPainter):
        w, h = T.S(self.W), T.S(self.H)
        p.setBrush(T.CARD_BG_FOCUS if self.is_focused() else T.CARD_BG)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(0, 0, w, h), T.S(12), T.S(12))
        icon_size = T.S(64)
        draw_icon(p, self.icon, QRect(int(w / 2 - icon_size / 2), T.S(48), icon_size, icon_size),
                  T.TEXT, T.raw(3))
        draw_text(p, QRect(T.S(10), T.S(132), w - T.S(20), T.S(40)), self.title, T.F_medium(26),
                  T.TEXT, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)
        if self.subtitle:
            draw_text(p, QRect(T.S(10), T.S(176), w - T.S(20), T.S(34)), self.subtitle,
                      T.F_normal(18), T.TEXT_DIM,
                      Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)

    def ring_radius(self) -> int:
        return T.S(12)


# ---------------------------------------------------------------- 行容器
class Row(QWidget):
    """横向卡片行：手动布局 + 滑动动画，焦点移动时自动滚动到可见。"""
    item_activated = pyqtSignal(object)

    def __init__(self, cards: list, gap: int = 22, parent=None):
        super().__init__(parent)
        self.cards = []
        self.gap = T.S(gap)
        self.offset = 0.0
        self._base = []
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(180)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_anim)
        self.index = 0
        for c in cards:
            self.add(c)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)

    def add(self, card):
        card.setParent(self)
        card.activated.connect(self.item_activated.emit)
        card.focus_changed.connect(lambda *_: self.update())
        self.cards.append(card)
        self._layout()
        card.show()

    def _layout(self):
        self.relayout()

    def _on_anim(self, v):
        self.offset = float(v)
        self._apply_offset()

    def _apply_offset(self):
        for i, c in enumerate(self.cards):
            if i < len(self._base):
                c.move(int(self._base[i] - self.offset), 0)

    def relayout(self):
        self._base = []
        x = 0
        for c in self.cards:
            self._base.append(x)
            c.move(int(x - self.offset), 0)
            x += c.width() + self.gap
        self.content_width = max(0, (x - self.gap) if self.cards else 0)
        self.setFixedHeight(max((c.height() for c in self.cards), default=0))

    def focus_index(self, idx: int, animate=True, viewport_width: int | None = None):
        if not self.cards:
            return
        idx = max(0, min(len(self.cards) - 1, idx))
        prev = self.index
        self.index = idx
        for i, c in enumerate(self.cards):
            c.set_focused(i == idx)
        if len(self._base) != len(self.cards):
            self.relayout()
        card = self.cards[idx]
        vw = viewport_width or self.width()
        if vw <= 1:
            # 行还没被布局（宽度为 0）时无法判断可见范围：此时不滚动，
            # 否则会把首张卡片顶出屏幕左侧，看起来像「少了一张」。
            self._scroll_to(0, animate=False)
            return
        target = self.offset
        bx = self._base[idx] if idx < len(self._base) else 0
        left_pad = T.S(8)
        if bx - target < -left_pad:
            target = bx + left_pad
        elif bx + card.width() - target > vw + left_pad:
            target = bx + card.width() - vw + left_pad * 2
        target = max(0, min(target, max(0, self.content_width - vw)))
        self._scroll_to(target, animate and prev != idx)

    def _scroll_to(self, target, animate=True):
        if abs(target - self.offset) < 0.5:
            return
        self._anim.stop()
        if not animate:
            self.offset = target
            self._apply_offset()
            return
        # 起点是 float，终点也必须 float，否则整行不会横向滑动
        self._anim.setStartValue(float(self.offset))
        self._anim.setEndValue(float(target))
        self._anim.start()

    def clear_focus(self):
        """把本行所有卡片的焦点环清掉（换行/回顶栏时用）。

        只清视觉焦点，不动 self.index —— 那是「上次停在本行第几张」的记忆，
        再次回到本行时还要用它恢复位置。
        """
        for c in self.cards:
            c.set_focused(False)

    def current(self):
        if self.cards and 0 <= self.index < len(self.cards):
            return self.cards[self.index]
        return None


# ---------------------------------------------------------------- 竖列容器
class Column(QWidget):
    """竖向卡片列：接口和 Row 一样，只是往下摞、没有横向滚动。

    首页的「分类」用它。焦点在列内上下走，走到头再按 ↑ / ↓ 由页面接管，
    切到上一行 / 不再往下。
    """
    item_activated = pyqtSignal(object)

    def __init__(self, cards: list, gap: int = 14, parent=None):
        super().__init__(parent)
        self.cards = []
        self.gap = T.S(gap)
        self.index = 0
        # 列可能比可视区域高（首页 9 个媒体库塞不下 1080 屏），
        # 这里自己管一个纵向滚动量，焦点走到看不见的卡片时自动跟过去。
        self.offset = 0.0
        self.view_h = 0
        self.content_height = 0
        for c in cards:
            self.add(c)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)

    def add(self, card):
        card.setParent(self)
        card.activated.connect(self.item_activated.emit)
        card.focus_changed.connect(lambda *_: self.update())
        self.cards.append(card)
        card.show()
        self.relayout()

    def relayout(self):
        y = 0
        for c in self.cards:
            c.setProperty("base_y", int(y))
            c.move(0, int(y - self.offset))
            y += c.height() + self.gap
        self.setFixedWidth(max((c.width() for c in self.cards), default=0))
        self.content_height = max(0, int(y - self.gap)) if self.cards else 0
        self.setFixedHeight(self.content_height)

    def set_viewport_height(self, h):
        """父布局给的可视高度：比内容矮就裁掉并允许内部滚动。"""
        self.view_h = max(0, int(h))
        self.setFixedHeight(min(self.content_height, self.view_h))
        self._ensure_visible()

    def _ensure_visible(self):
        if not self.cards or self.view_h <= 0:
            return
        card = self.cards[max(0, min(self.index, len(self.cards) - 1))]
        top = int(card.property("base_y") or 0)
        bottom = top + card.height()
        target = self.offset
        if top - T.S(8) < target:
            target = top - T.S(8)
        elif bottom + T.S(8) > target + self.view_h:
            target = bottom + T.S(8) - self.view_h
        target = max(0, min(target, max(0, self.content_height - self.view_h)))
        if abs(target - self.offset) > 0.5:
            self.offset = float(target)
            for c in self.cards:
                c.move(0, int((c.property("base_y") or 0) - self.offset))

    def focus_index(self, idx: int, animate=True, viewport_width: int | None = None):
        if not self.cards:
            return
        idx = max(0, min(len(self.cards) - 1, idx))
        self.index = idx
        for i, c in enumerate(self.cards):
            c.set_focused(i == idx)
        self._ensure_visible()

    def clear_focus(self):
        for c in self.cards:
            c.set_focused(False)

    def current(self):
        if self.cards and 0 <= self.index < len(self.cards):
            return self.cards[self.index]
        return None


# ---------------------------------------------------------------- 顶栏
class IconButton(QWidget):
    activated = pyqtSignal(str)
    focus_changed = pyqtSignal(object, bool)
    width_changed = pyqtSignal()

    def __init__(self, key: str, icon: str, label: str, parent=None):
        super().__init__(parent)
        self.key = key
        self.icon = icon
        self.label = label
        self._focused = False
        self._expanded = 0.0
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(160)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_anim)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self._circle = T.S(58)
        self._expanded_w = T.S(58 + 22 + QFontMetrics(T.F_medium(22)).horizontalAdvance(label) + 26)
        self.setFixedHeight(self._circle)
        self.setFixedWidth(self._circle)

    def _on_anim(self, v):
        self._expanded = float(v)
        self.setFixedWidth(int(self._circle + (self._expanded_w - self._circle) * self._expanded))
        self.width_changed.emit()
        self.update()

    def set_focused(self, v):
        if self._focused == bool(v):
            return
        self._focused = bool(v)
        self._anim.stop()
        self._anim.setStartValue(self._expanded)
        self._anim.setEndValue(1.0 if v else 0.0)
        self._anim.start()
        self.focus_changed.emit(self, self._focused)
        self.update()

    def is_focused(self):
        return self._focused

    def activate(self):
        self.activated.emit(self.key)

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = self.width(), self.height()
        if self._focused:
            p.setBrush(QColor(255, 255, 255, 38))
            p.setPen(QPen(QColor(255, 255, 255, 200), max(1.0, T.raw(1.5))))
            p.drawRoundedRect(QRectF(0.5, 0.5, w - 1, h - 1), h / 2, h / 2)
        icon_rect = QRect(int(T.S(16)), int(h / 2 - T.S(14)), int(T.S(28)), int(T.S(28)))
        draw_icon(p, self.icon, icon_rect, T.TEXT, T.raw(2.2))
        if self._expanded > 0.05:
            p.setOpacity(min(1.0, self._expanded * 1.4))
            text_rect = QRect(icon_rect.right() + int(T.S(10)), 0, w - icon_rect.right() - int(T.S(20)), h)
            draw_text(p, text_rect, self.label, T.F_medium(21), T.TEXT)
            p.setOpacity(1.0)
        p.end()


class TopBar(QWidget):
    action = pyqtSignal(str)
    focus_changed = pyqtSignal(object, bool)

    def __init__(self, image_store=None, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.buttons = []
        self.index = -1
        self.logo_pm = None
        self.setFixedHeight(T.S(120))
        for key, icon, label in (("search", "search", "搜索"), ("refresh", "refresh", "刷新"),
                                 ("user", "person", "用户"), ("more", "menu", "更多")):
            b = IconButton(key, icon, label, self)
            b.activated.connect(self._on_btn)
            b.focus_changed.connect(self._on_btn_focus)
            b.width_changed.connect(self._relayout_buttons)
            self.buttons.append(b)
        self.user_label = "用户"
        self.set_clock_visible(True)

    def set_clock_visible(self, v: bool):
        self.clock_visible = v
        self.update()

    def set_user_label(self, name: str):
        for b in self.buttons:
            if b.key == "user":
                b.label = name or "用户"
                b._expanded_w = T.S(58 + 22 + QFontMetrics(T.F_medium(22)).horizontalAdvance(b.label) + 26)
        self.update()

    def _on_btn(self, key):
        self.action.emit(key)

    def _on_btn_focus(self, btn, focused):
        self.focus_changed.emit(btn, focused)

    CLOCK_W = 220

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._relayout_buttons()

    def focus_index(self, idx: int):
        idx = max(0, min(len(self.buttons) - 1, idx))
        self.index = idx
        for i, b in enumerate(self.buttons):
            b.set_focused(i == idx)
        self.updateGeometry()
        self._relayout_buttons()

    def _relayout_buttons(self):
        x = self.width() - T.S(40) - (T.S(self.CLOCK_W) if getattr(self, "clock_visible", True) else 0)
        for b in reversed(self.buttons):
            x -= b.width()
            b.move(int(x), int(self.height() / 2 - b.height() / 2))
            x -= T.S(16)

    def clear_focus(self):
        self.index = -1
        for b in self.buttons:
            b.set_focused(False)
        self._relayout_buttons()

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        # 左侧 logo：圆角蓝底 + 白色播放符号 + 品名
        logo_rect = QRect(T.S(60), int(self.height() / 2 - T.S(34)), T.S(68), T.S(68))
        p.setBrush(T.ACCENT)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(logo_rect), T.S(18), T.S(18))
        tri = QPainterPath()
        cx, cy = logo_rect.center().x(), logo_rect.center().y()
        tri.moveTo(cx - T.S(9), cy - T.S(13))
        tri.lineTo(cx + T.S(14), cy)
        tri.lineTo(cx - T.S(9), cy + T.S(13))
        tri.closeSubpath()
        p.setBrush(QColor("#ffffff"))
        p.drawPath(tri)
        draw_text(p, QRect(logo_rect.right() + T.S(18), int(self.height() / 2 - T.S(26)),
                           T.S(320), T.S(52)), "影视TV", T.F(38, QFont.Weight.DemiBold), T.TEXT)
        # 时钟
        if self.clock_visible:
            from datetime import datetime
            now = datetime.now()
            hour = now.hour % 12 or 12
            ampm = "上午" if now.hour < 12 else "下午"
            text = "%s%d:%02d" % (ampm, hour, now.minute)
            draw_text(p, QRect(self.width() - T.S(36) - T.S(self.CLOCK_W), 0, T.S(self.CLOCK_W - 20), self.height()), text,
                      T.F_normal(24), T.TEXT_DIM,
                      Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        p.end()


# ---------------------------------------------------------------- 其他
class Spinner(QWidget):
    """简单旋转加载指示器。"""
    def __init__(self, parent=None, size=48):
        super().__init__(parent)
        self._angle = 0
        self.setFixedSize(T.S(size), T.S(size))
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(40)

    def _tick(self):
        self._angle = (self._angle + 12) % 360
        self.update()

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(T.raw(4), T.raw(4), self.width() - T.raw(8), self.height() - T.raw(8))
        pen = QPen(QColor(255, 255, 255, 60))
        pen.setWidthF(T.raw(4))
        p.setPen(pen)
        p.drawArc(rect, 0, 360 * 16)
        pen.setColor(T.TEXT)
        p.setPen(pen)
        p.drawArc(rect, int(-self._angle * 16), 100 * 16)
        p.end()


class EmptyHint(QWidget):
    def __init__(self, text="暂无内容", parent=None):
        super().__init__(parent)
        self.text = text
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)

    def setText(self, text):
        self.text = text
        self.update()

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        draw_text(p, self.rect(), self.text, T.F_normal(24), T.TEXT_FAINT,
                  Qt.AlignmentFlag.AlignCenter)
        p.end()
