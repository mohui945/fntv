"""全屏播放页：模糊封面背景 + 左封面（大海报 / CD）+ 右标题歌词 + 底部控制条 + 队列面板。

按键约定（遥控器；action 名与 main.py 的 key_to_action 一致）
-------------------------------------------------------------
控制条默认隐藏，5 秒无操作自动隐藏；隐藏时按任意方向键 / OK 即唤出（不改变播放状态）。

任何时候都生效的媒体键：
    play_pause   播放 / 暂停
    next         下一首
    prev         上一首
    stop         暂停（音乐不做停播语义，按暂停处理）
    menu         打开 / 关闭播放队列面板
    back         返回上一页（播放继续，不停播）

控制条可见时，焦点分两块区域（up = 进度条区，down = 按钮区）：
  进度条区（默认）：
      left / right  -10 秒 / +10 秒；连续快按按 10 → 20 → 30 秒递增；
                    长按（遥控器自动重复）由 _seek_hold 计时器持续 seek，松手后停止
      ok            播放 / 暂停
      down          进入按钮区
      up            收起控制条
  按钮区（上一首 / 播放暂停 / 下一首 / 播放模式 / 队列 / 视图）：
      left / right  左右移动焦点
      ok            执行按钮（播放模式=cycle_mode；队列=打开队列；视图=大海报 <-> CD）
      up            回到进度条区

队列面板打开时：
    up / down    移动选择        ok 切歌并关闭面板
    back         关闭面板        menu 也关闭面板
    其它按键忽略

实现要点：所有尺寸走 T.S()/T.F()（4K 同比放大）；网络 IO 全走 run_bg；
页面内不出现任何 URL（封面地址由 ctx.provider.cover_url 生成）。
"""
from __future__ import annotations

import math
import time

from PyQt6.QtCore import QPointF, QRect, QRectF, Qt, QTimer
from PyQt6.QtGui import (QColor, QFont, QFontMetrics, QLinearGradient, QPainter, QPainterPath,
                         QPen, QPixmap)
from PyQt6.QtWidgets import QGraphicsBlurEffect, QGraphicsPixmapItem, QGraphicsScene

from ui import theme as T
from ui.async_bg import run_bg
from ui.images import rounded_pixmap
from ui.lyricview import LyricView
from ui.pages.base import Page
from ui.widgets import draw_icon, draw_text

# ---------------- 设计稿尺寸（1920x1080，全部经 T.S()/T.F() 缩放） ----------------
MARGIN_L = 100          # 左封面左边距
MARGIN_R = 96           # 右侧文字 / 进度条右边距
COVER_X = 100           # 封面左上角 x
COVER_SIDE = 640        # 封面边长（方形/唱片直径）
COVER_VPAD = 200        # 封面垂直居中时给底部控制条预留的高度
RIGHT_X = 960           # 右半屏文字列 x
TITLE_Y = 92            # 标题 y
TITLE_H = 80
TITLE_F = 56
ARTIST_Y = 182
ARTIST_H = 44
ARTIST_F = 30
LYRIC_TOP = 268         # 歌词区顶（署名行由 LyricView 自己排在顶部）
LYRIC_BOTTOM_OFF = 246  # 歌词区底 = 屏高 - 该值
BAR_PROG_CY = 160       # 进度条中心距底
BAR_TIME_TOP = 132      # 时间行距底
BAR_TIME_H = 30
BAR_BTN_CY = 54         # 按钮行中心距底
MINI_D = 56             # 上一首/下一首圆钮直径
PLAY_D = 78             # 播放暂停圆钮直径
BTN_GAP = 28            # 圆形按钮间距
PILL_H = 52             # 胶囊按钮高
PILL_GAP = 22
HIDE_MS = 5000          # 控制条无操作自动隐藏
TOAST_MS = 1800


def fmt_time(sec: float) -> str:
    sec = max(0, int(sec or 0))
    hours, rem = divmod(sec, 3600)
    minutes, seconds = divmod(rem, 60)
    if hours:
        return "%d:%02d:%02d" % (hours, minutes, seconds)
    return "%d:%02d" % (minutes, seconds)


# ---------------- 图形工具 ----------------
def _blur_pixmap(pm: QPixmap, radius: float) -> QPixmap:
    """用离屏 QGraphicsScene + QGraphicsBlurEffect 做一次高斯模糊（只在换封面时调用）。"""
    if pm is None or pm.isNull():
        return QPixmap()
    scene = QGraphicsScene()
    item = QGraphicsPixmapItem(pm)
    effect = QGraphicsBlurEffect()
    effect.setBlurRadius(max(1.0, float(radius)))
    effect.setBlurHints(QGraphicsBlurEffect.BlurHint.QualityHint)
    item.setGraphicsEffect(effect)
    scene.addItem(item)
    out = QPixmap(pm.size())
    out.fill(Qt.GlobalColor.transparent)
    painter = QPainter(out)
    scene.render(painter, QRectF(out.rect()), QRectF(pm.rect()))
    painter.end()
    return out


def _circle_pixmap(pm: QPixmap, d: int) -> QPixmap:
    """把封面裁成圆形（CD 贴纸）。"""
    if pm is None or pm.isNull() or d <= 0:
        return QPixmap()
    out = QPixmap(d, d)
    out.fill(Qt.GlobalColor.transparent)
    painter = QPainter(out)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    path = QPainterPath()
    path.addEllipse(QRectF(0, 0, d, d))
    painter.setClipPath(path)
    scaled = pm.scaled(d, d, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                       Qt.TransformationMode.SmoothTransformation)
    painter.drawPixmap(int((d - scaled.width()) / 2), int((d - scaled.height()) / 2), scaled)
    painter.end()
    return out


def _vinyl_pixmap(side: int) -> QPixmap:
    """画一张黑胶唱片底（同心音轨 + 边缘反光），封面圆贴纸由调用方旋转叠加。"""
    side = max(8, int(side))
    pm = QPixmap(side, side)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    c = side / 2.0
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#0a0b0e"))
    painter.drawEllipse(QRectF(0, 0, side, side))
    for i in range(1, 40):
        r = c * (0.47 + 0.50 * i / 40.0)
        pen = QPen(QColor(255, 255, 255, 12))
        pen.setWidthF(max(1.0, T.raw(0.8)))
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QRectF(c - r, c - r, r * 2, r * 2))
    pen = QPen(QColor(255, 255, 255, 46))
    pen.setWidthF(max(1.0, T.raw(2.2)))
    painter.setPen(pen)
    painter.drawArc(QRectF(side * 0.03, side * 0.03, side * 0.94, side * 0.94), 118 * 16, 44 * 16)
    pen.setColor(QColor(255, 255, 255, 24))
    painter.setPen(pen)
    painter.drawArc(QRectF(side * 0.03, side * 0.03, side * 0.94, side * 0.94), 300 * 16, 30 * 16)
    r = c * 0.245
    painter.setPen(QPen(QColor(255, 255, 255, 22), max(1.0, T.raw(1.2))))
    painter.drawEllipse(QRectF(c - r, c - r, r * 2, r * 2))
    painter.end()
    return pm


def _arrow_tip(p: QPainter, cx: float, cy: float, angle_deg: float, radius: float,
               size: float, color: QColor):
    """在圆上 angle_deg 处画一个沿逆时针切线方向的实心箭头（循环图标用）。"""
    a = math.radians(angle_deg)
    x = cx + radius * math.cos(a)
    y = cy - radius * math.sin(a)
    tx, ty = -math.sin(a), -math.cos(a)
    p.save()
    p.translate(x, y)
    p.rotate(math.degrees(math.atan2(ty, tx)))
    path = QPainterPath()
    path.moveTo(-size, -size * 0.85)
    path.lineTo(size * 0.55, 0)
    path.lineTo(-size, size * 0.85)
    path.closeSubpath()
    p.setBrush(color)
    p.setPen(Qt.PenStyle.NoPen)
    p.drawPath(path)
    p.restore()


def _draw_icon(p: QPainter, kind: str, rect, color: QColor, thick: float = 2.0):
    """图标集：ui/widgets.draw_icon 已有的直接复用，这里补齐播放页需要的几个。"""
    if kind in ("play", "pause", "back", "menu", "search", "person", "refresh"):
        draw_icon(p, kind, rect, color, thick)
        return
    r = QRectF(rect)
    if kind in ("heart", "heart_fill"):
        cx, cy = r.center().x(), r.center().y()
        w, h = r.width() * 0.92, r.height() * 0.92
        path = QPainterPath()
        path.moveTo(cx, cy + h * 0.40)
        path.cubicTo(cx - w * 0.72, cy - h * 0.02, cx - w * 0.40, cy - h * 0.58, cx, cy - h * 0.20)
        path.cubicTo(cx + w * 0.40, cy - h * 0.58, cx + w * 0.72, cy - h * 0.02, cx, cy + h * 0.40)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if kind == "heart_fill":
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(color)
        else:
            pen = QPen(color)
            pen.setWidthF(max(1.0, thick))
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        p.restore()
        return
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(color)
    pen.setWidthF(max(1.0, thick))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    if kind in ("prev", "next"):
        bar_w = r.width() * 0.15
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        if kind == "prev":
            p.drawRoundedRect(QRectF(r.left() + r.width() * 0.1, r.top() + r.height() * 0.2,
                                     bar_w, r.height() * 0.6), bar_w * 0.45, bar_w * 0.45)
            path = QPainterPath()
            path.moveTo(r.left() + r.width() * 0.88, r.top() + r.height() * 0.18)
            path.lineTo(r.left() + r.width() * 0.88, r.bottom() - r.height() * 0.18)
            path.lineTo(r.left() + r.width() * 0.3, r.center().y())
        else:
            p.drawRoundedRect(QRectF(r.right() - r.width() * 0.1 - bar_w, r.top() + r.height() * 0.2,
                                     bar_w, r.height() * 0.6), bar_w * 0.45, bar_w * 0.45)
            path = QPainterPath()
            path.moveTo(r.left() + r.width() * 0.12, r.top() + r.height() * 0.18)
            path.lineTo(r.left() + r.width() * 0.12, r.bottom() - r.height() * 0.18)
            path.lineTo(r.left() + r.width() * 0.7, r.center().y())
        path.closeSubpath()
        p.setBrush(color)
        p.drawPath(path)
    elif kind == "queue":
        dot = max(2.0, r.width() * 0.1)
        for i in range(3):
            y = r.top() + r.height() * (0.24 + 0.26 * i)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(color)
            p.drawEllipse(QRectF(r.left() + r.width() * 0.06, y - dot / 2.0, dot, dot))
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawLine(QPointF(r.left() + r.width() * 0.3, y), QPointF(r.right() - r.width() * 0.06, y))
    elif kind == "repeat":
        arc = QRectF(r.left() + r.width() * 0.08, r.top() + r.height() * 0.08,
                     r.width() * 0.84, r.height() * 0.84)
        p.drawArc(arc, 55 * 16, 290 * 16)
        _arrow_tip(p, arc.center().x(), arc.center().y(), 55.0, arc.width() / 2.0,
                   r.width() * 0.16, color)
    elif kind == "shuffle":
        p.drawLine(QPointF(r.left() + r.width() * 0.1, r.top() + r.height() * 0.76),
                   QPointF(r.right() - r.width() * 0.2, r.top() + r.height() * 0.26))
        p.drawLine(QPointF(r.left() + r.width() * 0.1, r.top() + r.height() * 0.24),
                   QPointF(r.right() - r.width() * 0.2, r.top() + r.height() * 0.74))
        for cy in (r.top() + r.height() * 0.26, r.top() + r.height() * 0.74):
            path = QPainterPath()
            path.moveTo(r.right() - r.width() * 0.28, cy - r.height() * 0.12)
            path.lineTo(r.right() - r.width() * 0.06, cy + r.height() * 0.02)
            path.lineTo(r.right() - r.width() * 0.3, cy + r.height() * 0.13)
            path.closeSubpath()
            p.setBrush(color)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawPath(path)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
    elif kind == "disc":
        arc = QRectF(r.left() + r.width() * 0.08, r.top() + r.height() * 0.08,
                     r.width() * 0.84, r.height() * 0.84)
        p.drawEllipse(arc)
        inner = r.width() * 0.16
        p.drawEllipse(QRectF(r.center().x() - inner / 2, r.center().y() - inner / 2, inner, inner))
    elif kind == "poster":
        arc = QRectF(r.left() + r.width() * 0.12, r.top() + r.height() * 0.12,
                     r.width() * 0.76, r.height() * 0.76)
        p.drawRoundedRect(arc, r.width() * 0.12, r.width() * 0.12)
        p.setBrush(color)
        p.setPen(Qt.PenStyle.NoPen)
        tri = QPainterPath()
        tri.moveTo(r.center().x() - r.width() * 0.12, r.center().y() + r.height() * 0.14)
        tri.lineTo(r.center().x() + r.width() * 0.16, r.center().y())
        tri.lineTo(r.center().x() - r.width() * 0.12, r.center().y() - r.height() * 0.14)
        tri.closeSubpath()
        p.drawPath(tri)
    p.restore()


class PlayerPage(Page):
    def __init__(self, app_ctx, parent=None):
        super().__init__(app_ctx, parent)

        # 曲目 / 封面
        self._track = None
        self._cover_id = None
        self._cover_src = None
        self._poster_pm = None
        self._poster_key = None
        self._disc_pm = None
        self._disc_art = None
        self._disc_key = None
        self._bg = None
        self._bg_key = None
        self._lyric_bg = None
        self._lyric_bg_key = None
        self._disc_angle = 0.0

        # 收藏（播放页红心按钮）
        self._favorite = False
        self._fav_guid = ""

        # 播放状态
        self._state = "stopped"
        self._pos = 0.0
        self._dur = 0.0
        self._style = "disc"          # disc=CD 唱片 | poster=大海报

        # 控制条
        self._bar_visible = False
        self._zone = "seek"           # seek=进度条区 | buttons=按钮区
        self._btn_index = 1
        self._btn_rects = []
        self._progress_rect = QRect()
        self._seek_streak = 0
        self._last_seek_press = 0.0
        self._seek_dir = 1
        self._toast_text = ""

        # 队列面板
        self._queue_open = False
        self._queue_focus = 0
        self._queue_first = 0

        # 歌词（子控件）
        self.lyric = LyricView(self)
        self.lyric.set_backdrop(self._lyric_backdrop)
        self._lyric_gen = 0

        # 定时器
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.setInterval(HIDE_MS)
        self._hide_timer.timeout.connect(self._auto_hide_bar)

        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.setInterval(TOAST_MS)
        self._toast_timer.timeout.connect(self._clear_toast)

        self._seek_hold = QTimer(self)
        self._seek_hold.setSingleShot(True)
        self._seek_hold.setInterval(420)
        self._seek_hold.timeout.connect(self._on_seek_hold)

        self._seek_repeat = QTimer(self)
        self._seek_repeat.setInterval(240)
        self._seek_repeat.timeout.connect(self._on_seek_repeat)

        self._disc_timer = QTimer(self)
        self._disc_timer.setInterval(66)
        self._disc_timer.timeout.connect(self._on_disc_tick)

        self._style = self._read_style()
        self._connect()
        self._layout_all()

    # ---------------- 初始化 / 信号 ----------------
    def _read_style(self) -> str:
        """配置 player_style：poster=大海报，cover=CD 唱片（与设置页保持一致）。"""
        try:
            value = self.ctx.config.get("player_style") or "cover"
        except Exception:
            value = "cover"
        return "poster" if str(value).strip().lower() == "poster" else "disc"

    def _connect(self):
        pb = getattr(self.ctx, "playback", None)
        if pb is None:
            return
        pb.trackChanged.connect(self._on_track)
        pb.stateChanged.connect(self._on_state)
        pb.positionChanged.connect(self._on_position)
        pb.queueChanged.connect(self._on_queue)
        pb.error.connect(self._on_error)

    # ---------------- 生命周期 ----------------
    def activate(self, payload=None):
        pb = getattr(self.ctx, "playback", None)
        self._style = self._read_style()
        self._queue_open = False
        if pb is not None:
            self._pos, self._dur = pb.position()
            self._state = getattr(pb, "state", "stopped")
            self._sync_track(pb.current())
        self._layout_all()
        self._show_bar()
        self._sync_disc_timer()
        self.update()

    def deactivate(self):
        self._bar_visible = False
        self._queue_open = False
        self._hide_timer.stop()
        self._disc_timer.stop()
        self._seek_hold.stop()
        self._seek_repeat.stop()
        self._toast_timer.stop()
        self._toast_text = ""
        self.lyric.show()

    def showEvent(self, ev):
        super().showEvent(ev)
        self._sync_disc_timer()

    def hideEvent(self, ev):
        super().hideEvent(ev)
        self._disc_timer.stop()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._layout_all()

    def on_screen_resized(self):
        self._layout_all()

    # ---------------- 曲目 / 封面 / 歌词 ----------------
    def _sync_track(self, track, force: bool = False):
        """同步当前曲目（切歌或从别的页面回到播放页时）。"""
        same = (track is self._track) and not force
        if same:
            return
        old_cover = self._cover_id
        self._track = track
        self._fav_guid = getattr(track, "guid", "") if track is not None else ""
        self._favorite = bool(getattr(track, "is_favorite", False)) if track is not None else False
        self._cover_id = getattr(track, "cover_id", None) if track is not None else None
        if self._cover_id != old_cover or force:
            self._cover_src = None
            self._poster_pm = None
            self._poster_key = None
            self._disc_pm = None
            self._disc_art = None
            self._disc_key = None
            self._bg = None
            self._bg_key = None
            self._load_cover()
        self._load_lyrics(track)
        self._layout_all()

    def _load_cover(self):
        if not self._cover_id:
            return
        url = self.ctx.provider.cover_url(self._cover_id, 800)
        if not url:
            return
        pm = self.ctx.images.get(url, self._on_cover)
        if pm is not None:
            self._on_cover(url, pm)

    def _on_cover(self, _url, pm):
        try:
            self._cover_src = pm
            self._poster_pm = None
            self._poster_key = None
            self._disc_pm = None
            self._disc_art = None
            self._disc_key = None
            self._bg = None
            self._bg_key = None
            self._lyric_bg = None
            self._lyric_bg_key = None
            self._ensure_bg()
            self.update()
            self.lyric.update()
        except Exception:
            pass

    def _load_lyrics(self, track):
        self._lyric_gen += 1
        gen = self._lyric_gen
        if track is None:
            self.lyric.clear()
            self.lyric.setVisible(False)
            return
        self.lyric.setVisible(not self._queue_open)
        self.lyric.set_message("歌词加载中…")

        def work():
            return self.ctx.provider.lyrics(track)

        def ok(doc):
            if gen != self._lyric_gen:
                return
            try:
                self.lyric.set_lyrics(getattr(doc, "content", "") or "",
                                      getattr(doc, "offset_ms", 0) or 0)
                self.lyric.set_position(self._pos)
            except Exception:
                pass

        def err(_e):
            if gen != self._lyric_gen:
                return
            self.lyric.set_message("歌词加载失败")

        run_bg(work, ok, err)

    # ---------------- 播放状态信号 ----------------
    def _on_track(self, track):
        self._sync_track(track)
        self.update()

    def _on_state(self, state):
        self._state = state or "stopped"
        self._sync_disc_timer()
        self.update()

    def _on_position(self, pos, dur):
        self._pos = float(pos or 0.0)
        self._dur = float(dur or 0.0)
        self.lyric.set_position(self._pos)
        if self._bar_visible and not self._queue_open:
            self.update(self._bar_update_rect())

    def _on_queue(self):
        self._layout_bar()
        if self._queue_open:
            queue_len = len(getattr(self.ctx.playback, "queue", []) or [])
            self._queue_focus = max(0, min(self._queue_focus, max(0, queue_len - 1)))
            self._ensure_queue_visible(force=True)
        self.update()

    def _on_error(self, message):
        self.toast(str(message or "播放出错"))

    # ---------------- 布局 ----------------
    # 播放页整套坐标都以「设计画布」为准：画布宽 = 1920 × scale（4K 下 2880），
    # 绘制时整体平移到屏幕中央。不能拿 self.width() 当右边界——4K 上它比画布宽
    # 960px，用它会把这页横向拉散（封面缩到 1/4、标题右边空出两千像素、进度条
    # 越过画布）。1080 屏 canvas_w == width，行为与以前一致。
    def _canvas_w(self) -> int:
        return T.canvas_w()

    def _canvas_h(self) -> int:
        return T.canvas_h()

    def _to_screen(self, rect: QRect) -> QRect:
        """画布坐标 -> 窗口坐标（局部重绘用）。"""
        return rect.translated(T.origin_x(), T.origin_y())

    def _right_width(self) -> int:
        return max(T.S(200), self._canvas_w() - T.S(RIGHT_X) - T.S(MARGIN_R))

    def _cover_rect(self) -> QRect:
        side = T.S(COVER_SIDE)
        y = (self._canvas_h() - T.S(COVER_VPAD)) // 2 - side // 2
        return QRect(T.S(COVER_X), max(T.S(24), y), side, side)

    def _bar_update_rect(self) -> QRect:
        top = self._canvas_h() - T.S(340)
        return self._to_screen(QRect(0, max(0, top), self._canvas_w(),
                                     self._canvas_h() - max(0, top)))

    def _layout_all(self):
        self._layout_lyric()
        self._layout_bar()
        self.update()

    def _layout_lyric(self):
        top = T.S(LYRIC_TOP)
        bottom = self._canvas_h() - T.S(LYRIC_BOTTOM_OFF)
        self.lyric.setGeometry(T.S(RIGHT_X) + T.origin_x(), top + T.origin_y(),
                               self._right_width(), max(T.S(120), bottom - top))
        self.lyric.setVisible(self._track is not None and not self._queue_open)
        self.lyric.on_screen_resized()

    def _pill_width(self, label: str) -> int:
        fm = QFontMetrics(T.F(22, QFont.Weight.Medium))
        return T.S(20) + T.S(22) + T.S(10) + fm.horizontalAdvance(label or "") + T.S(24)

    def _layout_bar(self):
        w = self._canvas_w()
        h = self._canvas_h()
        if w <= 0 or h <= 0:
            return
        left = T.S(MARGIN_R)
        self._progress_rect = QRect(left, h - T.S(BAR_PROG_CY) - T.S(3),
                                    max(T.S(80), w - left * 2), T.S(6))
        # 圆形按钮组：整体水平居中
        d_mini = T.S(MINI_D)
        d_play = T.S(PLAY_D)
        gap = T.S(BTN_GAP)
        total = d_mini * 2 + d_play + gap * 2
        x = (w - total) // 2
        cy = h - T.S(BAR_BTN_CY)
        # 左侧胶囊：收藏（红心）—— 对齐 Android 原版播放页左下角的心形
        fav_label = "已收藏" if self._favorite else "收藏"
        fav_icon = "heart_fill" if self._favorite else "heart"
        fav_w = self._pill_width(fav_label)
        rects = [
            ["fav", QRect(T.S(MARGIN_R), cy - T.S(PILL_H) // 2, int(fav_w), T.S(PILL_H)),
             "pill", fav_icon, fav_label],
            ["prev", QRect(x, cy - d_mini // 2, d_mini, d_mini), "circle", "prev", ""],
        ]
        x += d_mini + gap
        rects.append(["play", QRect(x, cy - d_play // 2, d_play, d_play), "circle", "play", ""])
        x += d_play + gap
        rects.append(["next", QRect(x, cy - d_mini // 2, d_mini, d_mini), "circle", "next", ""])
        # 右侧胶囊：播放模式 / 队列 / 视图
        pb = getattr(self.ctx, "playback", None)
        mode_label = pb.mode_label() if pb is not None else "列表循环"
        mode_icon = "shuffle" if getattr(pb, "mode", "") == "shuffle" else "repeat"
        view_label = "海报" if self._style == "poster" else "唱片"
        view_icon = "poster" if self._style == "poster" else "disc"
        pills = [("mode", mode_icon, mode_label), ("queue", "queue", "队列"),
                 ("view", view_icon, view_label)]
        pill_h = T.S(PILL_H)
        gap2 = T.S(PILL_GAP)
        widths = [self._pill_width(label) for _key, _icon, label in pills]
        px = w - T.S(MARGIN_R) - (sum(widths) + gap2 * (len(widths) - 1))
        for idx, (key, icon, label) in enumerate(pills):
            rects.append([key, QRect(int(px), cy - pill_h // 2, int(widths[idx]), pill_h),
                          "pill", icon, label])
            px += widths[idx] + gap2
        self._btn_rects = rects
        self._btn_index = max(0, min(self._btn_index, len(rects) - 1))

    # ---------------- 背景 ----------------
    def _ensure_bg(self):
        key = (self._cover_id, self.width(), self.height())
        if self._bg_key == key:
            return
        self._bg_key = key
        self._bg = None
        src = self._cover_src
        if src is None or src.isNull() or self.width() <= 0 or self.height() <= 0:
            return
        w, h = self.width(), self.height()
        sw = max(16, int(w / 8))
        sh = max(9, int(h / 8))
        small = src.scaled(sw, sh, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                           Qt.TransformationMode.SmoothTransformation)
        blurred = _blur_pixmap(small, max(2.0, sw * 0.02))
        if blurred.isNull():
            return
        self._bg = blurred.scaled(w, h, Qt.AspectRatioMode.IgnoreAspectRatio,
                                  Qt.TransformationMode.SmoothTransformation)

    # ---------------- 封面素材 ----------------
    def _ensure_poster(self, side: int):
        key = ("poster", self._cover_id, side)
        if self._poster_key == key:
            return
        self._poster_key = key
        src = self._cover_src
        if src is None or src.isNull() or side <= 0:
            self._poster_pm = None
            return
        self._poster_pm = rounded_pixmap(src, side, side, T.S(14))

    def _ensure_disc(self, side: int):
        key = ("disc", self._cover_id, side)
        if self._disc_key == key:
            return
        self._disc_key = key
        src = self._cover_src
        if src is None or src.isNull() or side <= 0:
            self._disc_pm = None
            self._disc_art = None
            return
        self._disc_pm = _vinyl_pixmap(side)
        self._disc_art = _circle_pixmap(src, max(8, int(side * 0.44)))

    # ---------------- 唱片旋转 ----------------
    def _sync_disc_timer(self):
        playing = (self._state == "playing")
        if playing and self._style == "disc" and self.isVisible():
            if not self._disc_timer.isActive():
                self._disc_timer.start()
        else:
            self._disc_timer.stop()

    def _on_disc_tick(self):
        if self._style != "disc":
            self._disc_timer.stop()
            return
        self._disc_angle = (self._disc_angle + 0.6) % 360.0
        rect = self._cover_rect()
        self.update(self._to_screen(rect.adjusted(-T.S(4), -T.S(4), T.S(4), T.S(4))))

    # ---------------- 绘制 ----------------
    def _paint_backdrop(self, p):
        """铺整窗背景（含两侧黑边区）：模糊封面 + 压暗渐变。歌词控件也复用这一份。"""
        sw, sh = self.width(), self.height()
        p.fillRect(self.rect(), T.BG)
        self._ensure_bg()
        if self._bg is not None and not self._bg.isNull():
            p.drawPixmap(0, 0, self._bg)
            horizontal = QLinearGradient(0, 0, sw, 0)
            horizontal.setColorAt(0.0, QColor(6, 8, 12, 205))
            horizontal.setColorAt(0.45, QColor(6, 8, 12, 165))
            horizontal.setColorAt(1.0, QColor(6, 8, 12, 215))
            p.fillRect(self.rect(), horizontal)
            vertical = QLinearGradient(0, sh * 0.5, 0, sh)
            vertical.setColorAt(0.0, QColor(0, 0, 0, 0))
            vertical.setColorAt(1.0, QColor(0, 0, 0, 170))
            p.fillRect(QRect(0, int(sh * 0.5), sw, sh - int(sh * 0.5)), vertical)
        else:
            fallback = QLinearGradient(0, 0, 0, sh)
            fallback.setColorAt(0.0, QColor("#14161b"))
            fallback.setColorAt(1.0, QColor("#0a0c10"))
            p.fillRect(self.rect(), fallback)

    def _lyric_backdrop(self):
        """歌词控件那一块窗口底色的切片（按 封面/尺寸/位置 缓存）。

        LyricView 设了 WA_NoSystemBackground：Qt 不会替它擦底，只能由它自己每帧铺满。
        这里把整窗背景画进一张「歌词区大小」的 pixmap，画时按控件左上角偏移，
        于是切片像素与播放页背景完全一致，看不出边界。
        """
        geom = self.lyric.geometry()
        key = (self._bg_key, self._cover_id, geom.x(), geom.y(), geom.width(), geom.height())
        if self._lyric_bg_key == key:
            return self._lyric_bg
        self._lyric_bg_key = key
        self._lyric_bg = None
        if geom.width() <= 0 or geom.height() <= 0:
            return None
        self._ensure_bg()
        pm = QPixmap(geom.width(), geom.height())
        pm.fill(T.BG)
        p = QPainter(pm)
        p.translate(-geom.x(), -geom.y())
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        self._paint_backdrop(p)
        p.end()
        self._lyric_bg = pm
        return pm

    def pointer_click(self, pos) -> bool:
        """统一鼠标点击：控制条按钮、进度条、中央暂停与播放队列。"""
        pb = getattr(self.ctx, "playback", None)
        if pb is None:
            return False
        if self._queue_open:
            panel, list_rect, row_h, visible = self._queue_metrics()
            if not panel.contains(pos):
                self._close_queue()
                return True
            if list_rect.contains(pos) and row_h > 0:
                row = int((pos.y() - list_rect.top()) // row_h)
                idx = self._queue_first + row
                queue = list(getattr(pb, "queue", []) or [])
                if 0 <= idx < len(queue):
                    self._queue_focus = idx
                    self.update()
                    self._key_queue("ok", pb)
                return True
            return True
        if not self._bar_visible:
            self._show_bar()
            return True
        for i, item in enumerate(self._btn_rects):
            key, rect = item[0], item[1]
            if rect.contains(pos):
                self._zone = "buttons"
                self._btn_index = i
                self._activate_button(key)
                return True
        prog = getattr(self, "_progress_rect", None)
        if prog is not None and QRect(prog.left(), prog.top() - T.S(20),
                                      prog.width(), prog.height() + T.S(40)).contains(pos):
            dur = float(getattr(self, "_dur", 0) or 0)
            if dur > 0:
                ratio = max(0.0, min(1.0, (pos.x() - prog.left()) / float(max(1, prog.width()))))
                pb.seek_to(dur * ratio)
                self._show_bar()
            return True
        # 中央画面：轻点显示/隐藏控制条或暂停
        if pos.y() < self.height() * 0.78:
            pb.toggle_pause()
            self._show_bar()
            return True
        return False

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        # 1) 背景：封面模糊放大 + 压暗（整窗铺满，含两侧黑边区）
        self._paint_backdrop(p)

        # 以下全部是设计画布坐标
        p.translate(T.origin_x(), T.origin_y())
        w, h = self._canvas_w(), self._canvas_h()

        # 2) 封面 + 右侧信息
        if self._track is None:
            self._paint_empty(p, w, h)
        else:
            self._paint_cover(p, w, h)
            self._paint_info(p, w, h)

        # 3) 控制条 / 队列面板 / 提示
        if self._bar_visible and not self._queue_open:
            self._paint_bar(p, w, h)
        if self._queue_open:
            self._paint_queue(p, w, h)
        self._paint_toast(p, w, h)
        p.end()

    def _paint_cover_placeholder(self, p, rect: QRect):
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 16))
        p.drawRoundedRect(QRectF(rect), T.S(16), T.S(16))
        d = rect.width() * 0.22
        _draw_icon(p, "disc", QRectF(rect.center().x() - d / 2.0, rect.center().y() - d / 2.0, d, d),
                   QColor(255, 255, 255, 90), T.raw(3))

    def _paint_empty(self, p, w, h):
        self._paint_cover_placeholder(p, self._cover_rect())
        right_x = T.S(RIGHT_X)
        right_w = self._right_width()
        draw_text(p, QRect(right_x, T.S(TITLE_Y), right_w, T.S(TITLE_H)),
                  "未在播放", T.F(TITLE_F, QFont.Weight.DemiBold), T.TEXT)
        draw_text(p, QRect(right_x, T.S(ARTIST_Y + 16), right_w, T.S(44)),
                  "在歌曲列表中选择一首歌开始播放", T.F(28, QFont.Weight.Normal), T.TEXT_DIM)

    def _paint_cover(self, p, w, h):
        rect = self._cover_rect()
        if self._style == "poster":
            self._ensure_poster(rect.width())
            pm = self._poster_pm
            if pm is None or pm.isNull():
                self._paint_cover_placeholder(p, rect)
                return
            radius = T.S(14)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 120))
            p.drawRoundedRect(QRectF(rect.adjusted(T.S(2), T.S(14), -T.S(2), T.S(16))),
                              radius, radius)
            p.drawPixmap(rect.topLeft(), pm)
        else:
            self._ensure_disc(rect.width())
            if self._disc_pm is None or self._disc_pm.isNull():
                self._paint_cover_placeholder(p, rect)
                return
            p.drawPixmap(rect.topLeft(), self._disc_pm)
            art = self._disc_art
            if art is not None and not art.isNull():
                art_d = art.width()
                cx = rect.center().x() + 0.5
                cy = rect.center().y() + 0.5
                p.save()
                p.translate(cx, cy)
                p.rotate(self._disc_angle)
                p.drawPixmap(int(-art_d / 2), int(-art_d / 2), art)
                p.restore()
                # 中心轴孔
                hole = max(T.S(8), int(art_d * 0.1))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(228, 231, 236, 225))
                p.drawEllipse(QRectF(cx - hole / 2.0, cy - hole / 2.0, hole, hole))
                p.setBrush(QColor(12, 14, 18))
                p.drawEllipse(QRectF(cx - hole / 6.0, cy - hole / 6.0, hole / 3.0, hole / 3.0))

    def _paint_info(self, p, w, h):
        track = self._track
        if track is None:
            return
        right_x = T.S(RIGHT_X)
        right_w = self._right_width()
        # 音质徽标（FLAC / MP3 / WAV …）
        badge = str(getattr(track, "audio_format", "") or "").upper()
        badge_w = 0
        if badge:
            fm = QFontMetrics(T.F(22, QFont.Weight.Medium))
            badge_w = fm.horizontalAdvance(badge) + T.S(30)
            badge_rect = QRect(right_x + right_w - badge_w, T.S(TITLE_Y) + T.S(16),
                               badge_w, T.S(40))
            pen = QPen(QColor(255, 255, 255, 120))
            pen.setWidthF(max(1.0, T.raw(1.4)))
            p.setPen(pen)
            p.setBrush(QColor(0, 0, 0, 50))
            p.drawRoundedRect(QRectF(badge_rect), T.S(4), T.S(4))
            draw_text(p, badge_rect, badge, T.F(22, QFont.Weight.Medium),
                      QColor(232, 235, 240), Qt.AlignmentFlag.AlignCenter)
        # 标题
        title_w = right_w - (badge_w + T.S(28) if badge_w else 0)
        draw_text(p, QRect(right_x, T.S(TITLE_Y), title_w, T.S(TITLE_H)),
                  getattr(track, "title", "") or "未知曲目",
                  T.F(TITLE_F, QFont.Weight.DemiBold), T.TEXT)
        # 歌手 · 专辑
        parts = [x for x in (getattr(track, "artist_name", None),
                             getattr(track, "album_name", None)) if x]
        if parts:
            draw_text(p, QRect(right_x, T.S(ARTIST_Y), right_w, T.S(ARTIST_H)),
                      " · ".join(parts), T.F(ARTIST_F, QFont.Weight.Normal), T.TEXT_DIM)

    # ---------------- 控制条 ----------------
    def _ratio(self) -> float:
        dur = self._dur or 0.0
        if dur <= 0:
            return 0.0
        return max(0.0, min(1.0, (self._pos or 0.0) / dur))

    def _paint_bar(self, p, w, h):
        # 底部渐变，保证控制条上的文字可读
        top = h - T.S(340)
        grad = QLinearGradient(0, top, 0, h)
        grad.setColorAt(0.0, QColor(0, 0, 0, 0))
        grad.setColorAt(0.55, QColor(0, 0, 0, 120))
        grad.setColorAt(1.0, QColor(0, 0, 0, 215))
        p.fillRect(QRect(0, top, w, h - top), grad)
        # 左上角：返回提示（返回不停止播放）
        _draw_icon(p, "back", QRect(T.S(MARGIN_R), T.S(34), T.S(28), T.S(28)),
                   T.TEXT_DIM, T.raw(2.4))
        draw_text(p, QRect(T.S(MARGIN_R) + T.S(36), T.S(32), T.S(140), T.S(34)),
                  "返回", T.F(24, QFont.Weight.Normal), T.TEXT_DIM)
        # 进度条
        r = self._progress_rect
        focus_seek = (self._zone == "seek")
        ratio = self._ratio()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 46))
        p.drawRoundedRect(QRectF(r), r.height() / 2.0, r.height() / 2.0)
        fill_w = int(r.width() * ratio)
        if fill_w > 0:
            p.setBrush(QColor(255, 255, 255, 235))
            p.drawRoundedRect(QRectF(r.left(), r.top(), max(r.height(), fill_w), r.height()),
                              r.height() / 2.0, r.height() / 2.0)
        d = T.S(30) if focus_seek else T.S(18)
        tx = r.left() + fill_w
        p.setBrush(QColor(255, 255, 255))
        p.drawEllipse(QRectF(tx - d / 2.0, r.center().y() - d / 2.0, d, d))
        if focus_seek:
            pen = QPen(QColor(255, 255, 255, 150))
            pen.setWidthF(max(1.0, T.raw(2.0)))
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QRectF(tx - d / 2.0 - T.raw(7), r.center().y() - d / 2.0 - T.raw(7),
                                 d + T.raw(14), d + T.raw(14)))
        # 时间
        time_y = h - T.S(BAR_TIME_TOP)
        draw_text(p, QRect(r.left(), time_y, T.S(220), T.S(BAR_TIME_H)),
                  fmt_time(self._pos), T.F(24, QFont.Weight.Medium),
                  T.TEXT if focus_seek else T.TEXT_DIM)
        draw_text(p, QRect(r.right() - T.S(220), time_y, T.S(220), T.S(BAR_TIME_H)),
                  fmt_time(self._dur), T.F(24, QFont.Weight.Normal), T.TEXT_DIM,
                  Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        # 按钮
        for i, (key, rect, kind, icon, label) in enumerate(self._btn_rects):
            focused = (self._zone == "buttons" and i == self._btn_index)
            self._paint_button(p, key, rect, kind, icon, label, focused)

    def _paint_button(self, p, key: str, rect: QRect, kind: str, icon: str, label: str,
                      focused: bool):
        if kind == "circle":
            if key == "play":
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(255, 255, 255, 245))
                p.drawEllipse(QRectF(rect))
                inner = rect.adjusted(int(rect.width() * 0.3), int(rect.height() * 0.3),
                                      -int(rect.width() * 0.3), -int(rect.height() * 0.3))
                _draw_icon(p, "pause" if self._state == "playing" else "play", inner,
                           QColor("#14161a"), T.raw(2.6))
            else:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(255, 255, 255, 30))
                p.drawEllipse(QRectF(rect))
                inner = rect.adjusted(int(rect.width() * 0.26), int(rect.height() * 0.26),
                                      -int(rect.width() * 0.26), -int(rect.height() * 0.26))
                _draw_icon(p, icon, inner, T.TEXT, T.raw(2.4))
            if focused:
                pen = QPen(QColor(255, 255, 255))
                pen.setWidthF(max(1.0, T.raw(2.6)))
                p.setPen(pen)
                p.setBrush(Qt.BrushStyle.NoBrush)
                off = T.raw(6)
                p.drawEllipse(QRectF(rect).adjusted(-off, -off, off, off))
        else:  # 胶囊按钮
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 255, 255, 235) if focused else QColor(255, 255, 255, 28))
            p.drawRoundedRect(QRectF(rect), rect.height() / 2.0, rect.height() / 2.0)
            if key == "fav" and self._favorite and not focused:
                color = QColor("#f26a3d")
            else:
                color = QColor("#14161a") if focused else T.TEXT
            icon_rect = QRect(rect.left() + T.S(18), rect.center().y() - T.S(11),
                              T.S(22), T.S(22))
            _draw_icon(p, icon, QRectF(icon_rect), color, T.raw(2.2))
            draw_text(p, QRect(icon_rect.right() + T.S(10), rect.top(),
                               rect.right() - icon_rect.right() - T.S(26), rect.height()),
                      label, T.F(22, QFont.Weight.Medium), color)

    # ---------------- 队列面板 ----------------
    def _queue_metrics(self):
        w, h = self._canvas_w(), self._canvas_h()
        panel_w = min(T.S(760), max(T.S(420), int(w * 0.46)))
        header_y = T.S(124)
        footer_h = T.S(96)
        list_rect = QRect(w - panel_w, header_y, panel_w,
                          max(T.S(60), h - header_y - footer_h))
        row_h = T.S(72)
        visible = max(1, list_rect.height() // row_h)
        return QRect(w - panel_w, 0, panel_w, h), list_rect, row_h, visible

    def _ensure_queue_visible(self, force: bool = False):
        queue_len = len(getattr(self.ctx.playback, "queue", []) or [])
        _panel, _list_rect, _row_h, visible = self._queue_metrics()
        if force or self._queue_focus < self._queue_first:
            self._queue_first = self._queue_focus
        elif self._queue_focus >= self._queue_first + visible:
            self._queue_first = self._queue_focus - visible + 1
        self._queue_first = max(0, min(self._queue_first, max(0, queue_len - visible)))

    def _open_queue(self):
        pb = getattr(self.ctx, "playback", None)
        self._queue_open = True
        index = getattr(pb, "index", 0) if pb is not None else 0
        self._queue_focus = max(0, index if index is not None else 0)
        if pb is not None and not pb.queue:
            self._queue_focus = 0
        self._ensure_queue_visible(force=True)
        self._bar_visible = False
        self._hide_timer.stop()
        self.lyric.setVisible(False)
        self.update()

    def _close_queue(self):
        self._queue_open = False
        if self._track is not None:
            self.lyric.setVisible(True)
        self._show_bar()
        self.update()

    def _paint_queue(self, p, w, h):
        pb = getattr(self.ctx, "playback", None)
        queue = list(getattr(pb, "queue", []) or [])
        panel, list_rect, row_h, visible = self._queue_metrics()
        # 左侧未覆盖区域压暗，视觉聚焦到面板上（也遮住被面板边缘切断的标题）
        p.fillRect(QRect(0, 0, panel.left(), h), QColor(0, 0, 0, 130))
        p.fillRect(panel, QColor(11, 13, 17, 250))
        p.fillRect(QRect(panel.left(), 0, max(1, T.S(1)), h), QColor(255, 255, 255, 28))
        pad = T.S(36)
        draw_text(p, QRect(panel.left() + pad, T.S(40), panel.width() - pad * 2, T.S(56)),
                  "播放队列", T.F(36, QFont.Weight.DemiBold), T.TEXT)
        draw_text(p, QRect(panel.left() + pad, T.S(48), panel.width() - pad * 2, T.S(40)),
                  "共 %d 首" % len(queue), T.F(22, QFont.Weight.Normal), T.TEXT_DIM,
                  Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if not queue:
            draw_text(p, list_rect, "队列为空", T.F(28, QFont.Weight.Normal), T.TEXT_FAINT,
                      Qt.AlignmentFlag.AlignCenter)
        else:
            current = getattr(pb, "index", -1)
            p.setClipRect(list_rect)
            for i in range(self._queue_first, min(len(queue), self._queue_first + visible)):
                track = queue[i]
                row = QRect(list_rect.left(), list_rect.top() + (i - self._queue_first) * row_h,
                            list_rect.width(), row_h)
                focused = (i == self._queue_focus)
                if focused:
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(QColor(255, 255, 255, 22))
                    p.drawRoundedRect(QRectF(row.adjusted(T.S(14), T.S(2), -T.S(16), -T.S(4))),
                                      T.S(10), T.S(10))
                if i == current:
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(T.ACCENT)
                    p.drawRoundedRect(QRectF(row.left() + T.S(14), row.center().y() - T.S(15),
                                             T.S(4), T.S(30)), T.S(2), T.S(2))
                draw_text(p, QRect(row.left() + T.S(32), row.top() + T.S(8), T.S(56), T.S(30)),
                          "%02d" % (i + 1), T.F(20, QFont.Weight.Normal),
                          T.ACCENT if i == current else T.TEXT_FAINT)
                text_x = row.left() + T.S(94)
                text_w = row.width() - T.S(94) - T.S(124)
                title_color = T.ACCENT if i == current else (T.TEXT if focused else QColor("#d7dbe1"))
                draw_text(p, QRect(text_x, row.top() + T.S(8), text_w, T.S(32)),
                          getattr(track, "title", "") or "",
                          T.F(25, QFont.Weight.Medium), title_color)
                artist = getattr(track, "artist_name", "") or ""
                if artist:
                    draw_text(p, QRect(text_x, row.top() + T.S(40), text_w, T.S(26)),
                              artist, T.F(19, QFont.Weight.Normal), T.TEXT_DIM)
                draw_text(p, QRect(row.right() - T.S(114), row.top() + T.S(8), T.S(90), T.S(32)),
                          getattr(track, "duration_text", "") or "",
                          T.F(20, QFont.Weight.Normal), T.TEXT_DIM,
                          Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if i == current:
                    draw_text(p, QRect(row.right() - T.S(224), row.top() + T.S(40),
                                       T.S(120), T.S(26)),
                              "播放中", T.F(18, QFont.Weight.Normal), T.ACCENT,
                              Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            p.setClipping(False)
        draw_text(p, QRect(panel.left(), h - T.S(72), panel.width(), T.S(44)),
                  "OK 播放 · 返回 关闭", T.F(21, QFont.Weight.Normal), T.TEXT_FAINT,
                  Qt.AlignmentFlag.AlignCenter)

    # ---------------- 提示 ----------------
    def toast(self, text: str, ms: int = TOAST_MS):
        self._toast_text = text or ""
        self._toast_timer.start(ms)
        self.update()

    def _clear_toast(self):
        self._toast_text = ""
        self.update()

    def _paint_toast(self, p, w, h):
        if not self._toast_text:
            return
        font = T.F(26, QFont.Weight.Medium)
        fm = QFontMetrics(font)
        tw = min(w - T.S(200), fm.horizontalAdvance(self._toast_text) + T.S(80))
        th = T.S(60)
        rect = QRect(int((w - tw) / 2), h - T.S(300), int(tw), th)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(10, 12, 16, 225))
        p.drawRoundedRect(QRectF(rect), th / 2.0, th / 2.0)
        draw_text(p, rect, self._toast_text, font, T.TEXT, Qt.AlignmentFlag.AlignCenter)

    # ---------------- 控制条显隐 ----------------
    def _show_bar(self):
        self._bar_visible = True
        self._layout_bar()
        self._reset_hide_timer()
        self.update()

    def _hide_bar(self):
        self._bar_visible = False
        self._hide_timer.stop()
        self.update()

    def _reset_hide_timer(self):
        self._hide_timer.stop()
        if self._bar_visible and not self._queue_open:
            self._hide_timer.start()

    def _auto_hide_bar(self):
        if self._queue_open:
            return
        self._bar_visible = False
        self.update()

    # ---------------- 按钮 / seek ----------------
    def _set_zone(self, zone: str):
        self._zone = "buttons" if zone == "buttons" else "seek"
        self.update()

    def _move_button(self, delta: int):
        if not self._btn_rects:
            return
        self._btn_index = (self._btn_index + delta) % len(self._btn_rects)
        self.update()

    def _activate_button(self, key: str):
        pb = getattr(self.ctx, "playback", None)
        if pb is None:
            return
        if key == "fav":
            self._toggle_favorite()
            return
        if key == "prev":
            pb.prev()
        elif key == "play":
            pb.toggle_pause()
        elif key == "next":
            pb.next()
        elif key == "mode":
            pb.cycle_mode()
            self._layout_bar()
            self.toast(pb.mode_label())
        elif key == "queue":
            self._open_queue()
            return
        elif key == "view":
            self._toggle_style()
        self._reset_hide_timer()
        self.update()

    def _toggle_favorite(self):
        """收藏 / 取消收藏当前曲目（乐观更新，失败回滚）。"""
        pb = getattr(self.ctx, "playback", None)
        track = pb.current() if pb is not None else None
        if track is None:
            return
        want = not self._favorite
        self._favorite = want
        try:
            track.is_favorite = want
        except Exception:
            pass
        self._layout_bar()
        self.update()
        self.toast("已收藏" if want else "已取消收藏")

        def work():
            return self.ctx.provider.toggle_favorite(track, want)

        def err(e):
            self._favorite = not want
            try:
                track.is_favorite = not want
            except Exception:
                pass
            self._layout_bar()
            self.update()
            self.toast("收藏失败：%s" % e)

        run_bg(work, None, err)

    def _toggle_style(self):
        new_style = "poster" if self._style == "disc" else "disc"
        self._style = new_style
        try:
            self.ctx.config.set("player_style", "poster" if new_style == "poster" else "cover")
        except Exception:
            pass
        self._poster_pm = None
        self._poster_key = None
        self._disc_pm = None
        self._disc_art = None
        self._disc_key = None
        self._layout_bar()
        self._sync_disc_timer()
        self.toast("大海报模式" if new_style == "poster" else "CD 唱片模式")
        self.update()

    def _seek_step(self, direction: int):
        pb = getattr(self.ctx, "playback", None)
        if pb is None:
            return
        now = time.monotonic()
        self._seek_streak = self._seek_streak + 1 if (now - self._last_seek_press) < 0.4 else 0
        self._last_seek_press = now
        # 连续快按加速：10s -> 20s -> 30s
        step = 10 * (1 + min(2, self._seek_streak // 4))
        self._seek_dir = 1 if direction >= 0 else -1
        pb.seek_rel(self._seek_dir * step)
        self._pos, self._dur = pb.position()
        self._seek_hold.start()
        self._reset_hide_timer()
        self.update(self._bar_update_rect())

    def _on_seek_hold(self):
        # 只有在一直收到按键（遥控器自动重复）时才进入连续 seek
        if time.monotonic() - self._last_seek_press < 0.35:
            self._seek_repeat.start()

    def _on_seek_repeat(self):
        pb = getattr(self.ctx, "playback", None)
        if pb is None or time.monotonic() - self._last_seek_press >= 0.35:
            self._seek_repeat.stop()
            return
        pb.seek_rel(self._seek_dir * 10)
        self._pos, self._dur = pb.position()
        self._reset_hide_timer()
        self.update(self._bar_update_rect())

    # ---------------- 按键 ----------------
    def handle_key(self, action: str) -> bool:
        pb = getattr(self.ctx, "playback", None)
        if pb is None:
            return False
        if self._queue_open:
            return self._key_queue(action, pb)
        # 媒体键：任何时候都生效
        if action == "play_pause":
            pb.toggle_pause()
            self._show_bar()
            return True
        if action == "next":
            pb.next()
            self._show_bar()
            return True
        if action == "prev":
            pb.prev()
            self._show_bar()
            return True
        if action == "stop":
            pb.pause()
            self._show_bar()
            return True
        if action == "menu":
            self._open_queue()
            return True
        if action == "back":
            self.navigate.emit("back", None)
            return True
        # 控制条隐藏时：任意方向键 / OK 唤出控制条（不改变播放状态）
        if not self._bar_visible:
            self._show_bar()
            return True
        self._reset_hide_timer()
        if self._zone == "seek":
            if action == "left":
                self._seek_step(-1)
                return True
            if action == "right":
                self._seek_step(1)
                return True
            if action == "ok":
                pb.toggle_pause()
                return True
            if action == "down":
                self._set_zone("buttons")
                return True
            if action == "up":
                self._hide_bar()
                return True
            return True
        if action == "left":
            self._move_button(-1)
            return True
        if action == "right":
            self._move_button(1)
            return True
        if action == "ok":
            if self._btn_rects:
                self._activate_button(self._btn_rects[self._btn_index][0])
            return True
        if action == "up":
            self._set_zone("seek")
            return True
        return True

    def _key_queue(self, action: str, pb) -> bool:
        queue = list(getattr(pb, "queue", []) or [])
        if action in ("back", "menu"):
            self._close_queue()
            return True
        if action == "play_pause":
            pb.toggle_pause()
            return True
        if action == "next":
            pb.next()
            return True
        if action == "prev":
            pb.prev()
            return True
        if not queue:
            return True
        if action == "up":
            self._queue_focus = max(0, self._queue_focus - 1)
            self._ensure_queue_visible()
            self.update()
            return True
        if action == "down":
            self._queue_focus = min(len(queue) - 1, self._queue_focus + 1)
            self._ensure_queue_visible()
            self.update()
            return True
        if action == "ok":
            if 0 <= self._queue_focus < len(queue):
                track = queue[self._queue_focus]
                pb.play_track(track, queue=list(pb.queue), index=self._queue_focus,
                              source=getattr(pb, "source", None))
            self._close_queue()
            return True
        return True

