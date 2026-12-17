"""迷你播放条：首页/我的页左上角的「当前播放」胶囊。"""
from __future__ import annotations

from PyQt6.QtCore import QRect, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter, QPainterPath
from PyQt6.QtWidgets import QWidget

from ui import theme as T
from ui.images import rounded_pixmap


class MiniPlayerBar(QWidget):
    activated = pyqtSignal()       # OK：打开播放页
    toggle = pyqtSignal()          # 播放/暂停（可选）

    def __init__(self, ctx, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self._focused = False
        self._pixmap = None
        self._cover_id = None
        self._track = None
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)
        pb = getattr(ctx, "playback", None)
        if pb is not None:
            pb.trackChanged.connect(self._on_track)
            pb.stateChanged.connect(self._on_state)
            pb.positionChanged.connect(self._on_pos)
        self._load_cover()

    # ---------- 数据 ----------
    def _pb(self):
        return getattr(self.ctx, "playback", None)

    def _on_track(self, track):
        self._track = track
        self._cover_id = track.cover_id if track else None
        self._pixmap = None
        self._load_cover()
        self.update()

    def _on_state(self, _state):
        self.update()

    def _on_pos(self, *_a):
        self.update()

    def _load_cover(self):
        if not self._cover_id:
            self._pixmap = None
            return
        url = self.ctx.provider.cover_url(self._cover_id, 200)
        pm = self.ctx.images.get(url, self._on_pixmap)
        if pm is not None:
            self._pixmap = pm

    def _on_pixmap(self, url, pm):
        self._pixmap = pm
        self.update()

    # ---------- 焦点 ----------
    def set_focused(self, v: bool):
        if self._focused == v:
            return
        self._focused = v
        self.update()

    def is_focused(self) -> bool:
        return self._focused

    def activate(self):
        self.activated.emit()

    def handle_key(self, action: str) -> bool:
        if action == "ok":
            self.activated.emit()
            return True
        return False

    # ---------- 绘制 ----------
    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        rect = self.rect().adjusted(0, 0, -1, -1)
        radius = T.S(34)
        path = QPainterPath()
        path.addRoundedRect(0, 0, rect.width(), rect.height(), radius, radius)
        p.fillPath(path, QColor("#1b1d22") if self._focused else QColor("#17191e"))
        if self._focused:
            pen = p.pen()
            pen.setColor(QColor("#ffffff"))
            pen.setWidth(max(2, T.S(2)))
            p.setPen(pen)
            p.drawPath(path)

        # 封面
        size = T.S(58)
        x = T.S(11)
        y = (self.height() - size) // 2
        cover_rect = QRect(x, y, size, size)
        if self._pixmap is not None and not self._pixmap.isNull():
            p.drawPixmap(cover_rect, rounded_pixmap(self._pixmap, size, size, T.S(12)))
        else:
            p.setBrush(QColor("#2a2d34"))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(cover_rect, T.S(12), T.S(12))

        # 文案
        track = self._track or (self._pb().current() if self._pb() else None)
        pb = self._pb()
        state = getattr(pb, "state", "stopped") if pb else "stopped"
        if track is None:
            status = "未在播放"
            title = "选择一首歌开始"
            sub = ""
        else:
            status = {"playing": "正在播放", "paused": "已暂停", "loading": "载入中"}.get(state, "已暂停")
            title = track.title
            sub = track.artist_name or ""
        tx = x + size + T.S(14)
        tw = rect.width() - tx - T.S(30)
        p.setPen(QColor("#9aa0a8"))
        p.setFont(T.F(15))
        p.drawText(QRect(tx, y - T.S(2), tw, T.S(20)), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, status)
        p.setPen(QColor("#f2f3f5"))
        p.setFont(T.F(19, QFont.Weight.DemiBold))
        title_text = p.fontMetrics().elidedText(title, Qt.TextElideMode.ElideRight, int(tw * 0.62))
        p.drawText(QRect(tx, y + T.S(17), tw, T.S(24)), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, title_text)
        if sub:
            p.setPen(QColor("#8b9099"))
            p.setFont(T.F(15))
            fm = p.fontMetrics()
            sub_text = fm.elidedText(sub, Qt.TextElideMode.ElideRight, tw - int(fm.horizontalAdvance(title_text)) - T.S(16))
            p.drawText(QRect(tx + fm.horizontalAdvance(title_text) + T.S(10), y + T.S(17), tw, T.S(24)),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, sub_text)

        # 右侧 chevron
        cx = rect.width() - T.S(22)
        cy = rect.height() // 2
        p.setPen(QColor("#6d737d"))
        pen = p.pen()
        pen.setWidth(max(2, T.S(2)))
        p.setPen(pen)
        p.drawLine(cx - T.S(4), cy - T.S(6), cx + T.S(2), cy)
        p.drawLine(cx + T.S(2), cy, cx - T.S(4), cy + T.S(6))
        p.end()
