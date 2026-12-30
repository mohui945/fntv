"""歌曲表格与列表页共用控件（供 list / artist / album 三页复用）。

模块接口契约
============

TrackHeader(ctx, parent)
    页面头部：返回按钮 + 封面 + 类型标签 + 标题 + 元信息 + 标签页 + 橙色「播放全部」。
        header.set_data(cover_id="...", type_label="歌单", title="华语", meta="199 首歌曲",
                        tabs=["歌曲", "专辑"] 或 None, show_play_all=True, fallback_text="收藏")
        header.set_active_tab(i)             # 当前选中的标签页
        header.focus_index(i) / focus_last() / clear_focus() / has_focus()
        header.handle_key(action) -> bool    # 处理 left/right/ok；up/down 返回 False
    信号：back_clicked / tab_changed(int) / play_all_clicked
    焦点序号：0=返回键，1..len(tabs)=标签页，最后=播放全部。

TrackListView(ctx, parent)
    可复用歌曲表格：表头「# / 歌曲 / 歌手 / 时长」+ 行（序号 / 标题+专辑名 / 歌手 / 时长 / 心形）。
        view.set_tracks(list[Track])         # 重置列表
        view.append_tracks(list[Track])      # 翻页追加
        view.set_loading(bool)               # 翻页加载中
        view.set_has_next(bool)              # 有下一页：焦点到末尾时发 need_more
        view.set_current_guid(guid)          # 当前播放项高亮（序号位显示跳动条）
        view.set_focused(bool) / focus_first()
        view.handle_key(action) -> bool      # up/down/ok/right/menu；
                                             # 首行 up、left 返回 False（交回页面处理）
    信号：play_requested(行号) / favorite_requested(Track) / need_more()

TrackListPageBase(app_ctx, parent)
    列表类页面基类（list.py / album.py 复用）：头部 + 表格 + 分页加载 + 播放 + 收藏 + 按键。
    子类实现：
        _parse_payload(payload)              # 解析 payload，设置 self.kind / self.guid / self.title
        _fetch(page_no) -> (meta, Page)      # 在后台线程执行，返回元信息与一页歌曲
        _apply_header(meta, page)            # 用 self.header.set_data(...) 设置头部文案

配色说明：影视版 theme.ACCENT 是蓝色，音乐原版强调色是橙红，音乐专属色定义在本文件，
页面统一从本模块 import，避免改动共享的 theme.py。
"""
from __future__ import annotations

from PyQt6.QtCore import QRect, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (QColor, QFont, QFontMetrics, QLinearGradient, QPainter,
                         QPainterPath, QPen)
from PyQt6.QtWidgets import QWidget

from core.models import TrackSource
from ui import theme as T
from ui.async_bg import run_bg
from ui.images import rounded_pixmap
from ui.pages.base import Page
from ui.widgets import EmptyHint, Spinner, draw_icon, draw_text

# ---------------------------------------------------------------- 音乐版配色
ACCENT = QColor("#f26a3d")          # 音乐原版橙红强调色
ACCENT_HOVER = QColor("#ff7f52")
ACCENT_DARK = QColor("#6f3323")     # 选中标签页底色
TEXT_SOFT = QColor("#c3c8cf")       # 次级正文（歌手列等）
ROW_FOCUS_BG = QColor("#2a3039")    # 焦点行底色
ROW_CURRENT_BG = QColor(242, 106, 61, 26)   # 当前播放行底色
DIVIDER = QColor(255, 255, 255, 28)
HEART_OFF = QColor("#6d737d")

# ---------------------------------------------------------------- 设计稿尺寸
HEADER_H = 288          # 头部区高度
BACK_SIZE = 60          # 返回按钮直径
COVER_SIZE = 236        # 头部封面边长
TEXT_X = 404            # 头部右侧文字区起点
TABLE_HEAD_H = 44       # 表头高度
ROWS_PER_COL = 10       # 一列 10 行，两列共 20 行
COL_GAP = 56            # 两列之间的间隔
FOOTER_H = 40           # 底部留白（页码点）
PAD_X = 44              # 表格左右留白


def draw_heart(p: QPainter, rect: QRect, filled: bool, color: QColor):
    """自绘心形（收藏图标）。filled=True 实心，否则描边。"""
    x, y, w, h = float(rect.x()), float(rect.y()), float(rect.width()), float(rect.height())
    cx = x + w * 0.5
    path = QPainterPath()
    path.moveTo(cx, y + h * 0.96)
    path.cubicTo(x - w * 0.02, y + h * 0.62, x + w * 0.02, y - h * 0.02, cx, y + h * 0.30)
    path.cubicTo(x + w * 0.98, y - h * 0.02, x + w * 1.02, y + h * 0.62, cx, y + h * 0.96)
    path.closeSubpath()
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    if filled:
        p.setBrush(color)
        p.setPen(Qt.PenStyle.NoPen)
    else:
        p.setBrush(Qt.BrushStyle.NoBrush)
        pen = QPen(color)
        pen.setWidthF(max(1.5, T.raw(2.0)))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
    p.drawPath(path)
    p.restore()


def paint_focus_ring(p: QPainter, rect: QRect, radius: int):
    """白色焦点描边（画在 rect 外沿）。"""
    p.save()
    pen = QPen(T.FOCUS)
    pen.setWidthF(max(2.0, T.raw(3.0)))
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    inset = T.raw(2.0)
    p.drawRoundedRect(QRectF(rect).adjusted(-inset, -inset, inset, inset),
                      radius + inset, radius + inset)
    p.restore()


# ================================================================ 页面头部
class TrackHeader(QWidget):
    """页面头部区：返回 + 封面 + 类型/标题/元信息 + 标签页 + 播放全部（自绘）。"""

    back_clicked = pyqtSignal()
    tab_changed = pyqtSignal(int)
    play_all_clicked = pyqtSignal()

    def __init__(self, ctx, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)
        self.cover_id = None
        self.type_label = ""
        self.title = ""
        self.meta = ""
        self.tabs = []
        self.show_play_all = True
        self.play_label = "播放全部"
        self.fallback_text = ""
        self._pm = None
        self._cover_url = ""
        self._focus_index = -1
        self._active_tab = 0
        self._items = []
        self._rebuild()

    # ---------- 数据 ----------
    def _rebuild(self):
        self._items = [("back", -1)]
        for i in range(len(self.tabs)):
            self._items.append(("tab", i))
        if self.show_play_all:
            self._items.append(("play", -1))

    def set_data(self, cover_id=None, type_label="", title="", meta="",
                 tabs=None, show_play_all=True, fallback_text="", play_label="播放全部"):
        changed = (self.cover_id != (cover_id or None))
        self.cover_id = cover_id or None
        self.type_label = type_label or ""
        self.title = title or ""
        self.meta = meta or ""
        self.tabs = list(tabs or [])
        self.show_play_all = bool(show_play_all)
        self.fallback_text = fallback_text or ""
        self.play_label = play_label or "播放全部"
        # 重建条目时按“条目身份”保留焦点（标签页数量变化会让序号错位）
        prev = None
        if 0 <= self._focus_index < len(self._items):
            prev = self._items[self._focus_index]
        self._rebuild()
        if prev is not None and prev in self._items:
            self._focus_index = self._items.index(prev)
        elif self._focus_index >= len(self._items):
            self._focus_index = len(self._items) - 1
        if changed:
            self._load_cover()
        self.update()

    def _load_cover(self):
        self._pm = None
        self._cover_url = ""
        if not self.cover_id:
            self.update()
            return
        # 按屏幕倍率取图（4K 下请求 800px，避免封面糊）
        url = self.ctx.provider.cover_url(self.cover_id, max(400, int(400 * T.scale())))
        self._cover_url = url
        pm = self.ctx.images.get(url, self._on_cover)
        if pm is not None:
            self._pm = pm
        self.update()

    def _on_cover(self, url, pm):
        if url != self._cover_url:
            return
        self._pm = pm
        self.update()

    def set_active_tab(self, i: int):
        self._active_tab = max(0, min(len(self.tabs) - 1, int(i))) if self.tabs else 0
        self.update()

    # ---------- 焦点 ----------
    def focus_index(self, i: int):
        if not self._items:
            return
        self._focus_index = max(0, min(len(self._items) - 1, int(i)))
        self.update()

    def focus_first(self):
        self.focus_index(0)

    def focus_last(self):
        if self._items:
            self._focus_index = len(self._items) - 1
            self.update()

    def clear_focus(self):
        if self._focus_index != -1:
            self._focus_index = -1
            self.update()

    def has_focus(self) -> bool:
        return self._focus_index >= 0

    def _focused_kind(self):
        if 0 <= self._focus_index < len(self._items):
            return self._items[self._focus_index][0]
        return None

    def handle_key(self, action: str) -> bool:
        if action == "left":
            self.focus_index(max(0, self._focus_index - 1))
            return True
        if action == "right":
            self.focus_index(self._focus_index + 1 if self._focus_index >= 0 else 0)
            return True
        if action == "ok":
            return self._activate()
        return False

    def _activate(self) -> bool:
        if not (0 <= self._focus_index < len(self._items)):
            return False
        kind, idx = self._items[self._focus_index]
        if kind == "back":
            self.back_clicked.emit()
        elif kind == "tab":
            self._active_tab = idx
            self.update()
            self.tab_changed.emit(idx)
        elif kind == "play":
            self.play_all_clicked.emit()
        return True

    def pointer_click(self, pos) -> bool:
        """统一鼠标点击：返回、标签页、播放全部按钮。"""
        m = self._metrics()
        if m["back"].contains(pos):
            self._focus_index = 0
            return self._activate()
        for i, rect in enumerate(m["tabs"]):
            if rect.contains(pos):
                self._focus_index = 1 + i
                return self._activate()
        if m["play"] is not None and m["play"].contains(pos):
            self._focus_index = len(self._items) - 1
            return self._activate()
        return False

    # ---------- 绘制 ----------
    def _metrics(self):
        w = self.width()
        back = QRect(T.S(44), T.S(26), T.S(BACK_SIZE), T.S(BACK_SIZE))
        cover = QRect(T.S(132), T.S(20), T.S(COVER_SIZE), T.S(COVER_SIZE))
        x0 = T.S(TEXT_X)
        right = w - T.S(44)
        type_rect = QRect(x0, T.S(26), max(T.S(60), right - x0), T.S(32))
        title_rect = QRect(x0, T.S(58), max(T.S(60), right - x0), T.S(64))
        meta_rect = QRect(x0, T.S(126), max(T.S(60), right - x0), T.S(34))
        btn_y, btn_h = T.S(184), T.S(58)
        fm_tab = QFontMetrics(T.F_medium(26))
        x = x0
        tab_rects = []
        for name in self.tabs:
            tw = fm_tab.horizontalAdvance(name) + T.S(56)
            tab_rects.append(QRect(x, btn_y, tw, btn_h))
            x += tw + T.S(18)
        play_rect = None
        if self.show_play_all:
            fm_play = QFontMetrics(T.F_medium(28))
            pw = T.S(30) + T.S(28) + T.S(14) + fm_play.horizontalAdvance(self.play_label) + T.S(40)
            px = x + (T.S(26) if self.tabs else 0)
            play_rect = QRect(px, btn_y, max(pw, T.S(200)), btn_h)
        return {"back": back, "cover": cover, "type": type_rect, "title": title_rect,
                "meta": meta_rect, "tabs": tab_rects, "play": play_rect}

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        m = self._metrics()
        self._paint_back(p, m["back"], self._focused_kind() == "back")
        self._paint_cover(p, m["cover"])
        draw_text(p, m["type"], self.type_label, T.F_normal(22), T.TEXT_DIM)
        draw_text(p, m["title"], self.title, T.F(46, QFont.Weight.DemiBold), T.TEXT)
        draw_text(p, m["meta"], self.meta, T.F_normal(22), T.TEXT_DIM)
        for i, rect in enumerate(m["tabs"]):
            active = (i == self._active_tab)
            if active:
                p.setBrush(ACCENT_DARK)
                p.setPen(Qt.PenStyle.NoPen)
                p.drawRoundedRect(QRectF(rect), T.S(10), T.S(10))
            draw_text(p, rect, self.tabs[i], T.F_medium(26),
                      T.TEXT if active else TEXT_SOFT, Qt.AlignmentFlag.AlignCenter)
            if self._focus_index == 1 + i:
                paint_focus_ring(p, rect, T.S(10))
        if m["play"] is not None:
            rect = m["play"]
            focused = (self._focused_kind() == "play")
            p.setBrush(ACCENT_HOVER if focused else ACCENT)
            p.setPen(Qt.PenStyle.NoPen)
            radius = rect.height() / 2
            p.drawRoundedRect(QRectF(rect), radius, radius)
            icon = QRect(rect.left() + T.S(30), rect.center().y() - T.S(13), T.S(26), T.S(26))
            draw_icon(p, "play", icon, QColor("#ffffff"), T.raw(2.2))
            text_rect = QRect(icon.right() + T.S(14), rect.top(),
                              rect.right() - icon.right() - T.S(22), rect.height())
            draw_text(p, text_rect, self.play_label, T.F_medium(28), QColor("#ffffff"))
            if focused:
                paint_focus_ring(p, rect, int(radius))
        # 底部分隔线
        pen = QPen(DIVIDER)
        pen.setWidthF(max(1.0, T.raw(1.4)))
        p.setPen(pen)
        y = self.height() - T.S(1)
        p.drawLine(T.S(44), y, self.width() - T.S(44), y)
        p.end()

    def _paint_back(self, p: QPainter, rect: QRect, focused: bool):
        p.setBrush(QColor("#262b34") if focused else QColor("#1b1e24"))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(rect), rect.width() / 2, rect.width() / 2)
        draw_icon(p, "back", rect.adjusted(T.S(18), T.S(18), -T.S(18), -T.S(18)),
                  T.TEXT, T.raw(2.6))
        if focused:
            paint_focus_ring(p, rect, int(rect.width() / 2))

    def _paint_cover(self, p: QPainter, rect: QRect):
        radius = T.S(14)
        if self._pm is not None and not self._pm.isNull():
            p.drawPixmap(rect, rounded_pixmap(self._pm, rect.width(), rect.height(), radius))
            return
        grad = QLinearGradient(rect.left(), rect.top(), rect.right(), rect.bottom())
        grad.setColorAt(0.0, QColor("#2b3038"))
        grad.setColorAt(1.0, QColor("#191c22"))
        p.setBrush(grad)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(rect), radius, radius)
        label = self.fallback_text or (self.title[:1] if self.title else "")
        if label:
            draw_text(p, rect, label, T.F(64, QFont.Weight.DemiBold),
                      QColor("#6d737d"), Qt.AlignmentFlag.AlignCenter)


# ================================================================ 歌曲表格
class TrackListView(QWidget):
    """可复用歌曲表格：滚动、焦点、当前播放高亮、收藏心形。"""

    play_requested = pyqtSignal(int)        # 按 OK 播放第 index 行
    favorite_requested = pyqtSignal(object)  # 按右键/菜单切换收藏（携带 Track）
    need_more = pyqtSignal()                # 焦点到末尾且还有下一页

    def __init__(self, ctx, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)
        self.tracks = []
        self.index = 0
        self.top = 0
        self.has_next = False
        self.loading = False
        self.current_guid = ""
        self._focused = False
        self._phase = 0
        self._timer = QTimer(self)
        self._timer.setInterval(420)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    # ---------- 数据 ----------
    def set_tracks(self, tracks):
        self.tracks = list(tracks or [])
        self.index = 0
        self.top = 0
        self.update()

    def append_tracks(self, tracks):
        if not tracks:
            return
        self.tracks.extend(tracks)
        self.update()

    def set_has_next(self, value: bool):
        self.has_next = bool(value)

    def set_loading(self, value: bool):
        self.loading = bool(value)
        self.update()

    def set_current_guid(self, guid):
        guid = guid or ""
        if guid == self.current_guid:
            return
        self.current_guid = guid
        self.update()

    def set_focused(self, value: bool):
        self._focused = bool(value)
        if self._focused:
            self._ensure_visible()
        self.update()

    def is_focused(self) -> bool:
        return self._focused

    def focus_first(self):
        self.index = 0
        self.top = 0
        self.update()

    # ---------- 几何 ----------
    # 两列并排：左列 top..top+rows-1，右列接着往下排，两列各 10 行、共 20 行一屏。
    # 行高按列高均分（4K 下行更高），保证列底不留空档——单列铺满全屏时右侧那半
    # 屏全是空的，这才是真正要解决的问题。
    def _rows_per_col(self) -> int:
        # 正常就是 10 行/列；嵌在小区域里（如歌手页）时按可用高度往下减，
        # 免得行高被压到挤成一团。
        avail = self.height() - T.S(TABLE_HEAD_H) - self._footer_h()
        return max(1, min(ROWS_PER_COL, avail // max(1, T.S(56))))

    def _page_size(self) -> int:
        return self._rows_per_col() * 2

    def _footer_h(self) -> int:
        return T.S(FOOTER_H)

    def _row_h(self) -> int:
        avail = self.height() - T.S(TABLE_HEAD_H) - self._footer_h()
        return max(T.S(48), avail // max(1, self._rows_per_col()))

    def _ensure_visible(self):
        ps = self._page_size()
        self.top = (self.index // ps) * ps
        self.top = max(0, min(self.top, max(0, len(self.tracks) - 1)))

    def _tick(self):
        if self.current_guid:
            self._phase = (self._phase + 1) % 3
            self.update()

    # ---------- 按键 ----------
    def handle_key(self, action: str) -> bool:
        if not self.tracks:
            return False
        rows = self._rows_per_col()
        if action == "up":
            if self.index <= 0:
                return False        # 首行向上：交回页面（回头部）
            self.index -= 1
            self._ensure_visible()
            self.update()
            return True
        if action == "down":
            if self.index < len(self.tracks) - 1:
                self.index += 1
                self._ensure_visible()
                self.update()
                if self.has_next and self.index >= len(self.tracks) - 1:
                    self.need_more.emit()
                return True
            if self.has_next:
                self.need_more.emit()
            return True
        if action == "right":
            # 右：跳到右列同一行（没有右列才交回页面）
            target = self.index + rows
            if target < len(self.tracks) and (self.index - self.top) < rows:
                self.index = target
                self.update()
                return True
            return False
        if action == "left":
            if (self.index - self.top) >= rows:
                self.index -= rows
                self.update()
                return True
            return False            # 左列再往左：交回页面（回头部）
        if action == "ok":
            self.play_requested.emit(self.index)
            return True
        if action == "menu":
            track = self.current_track()
            if track is not None:
                self.favorite_requested.emit(track)
            return True
        return False

    def current_track(self):
        if 0 <= self.index < len(self.tracks):
            return self.tracks[self.index]
        return None

    # ---------- 列宽 ----------
    def _col_width(self) -> int:
        return max(T.S(320), (self.width() - 2 * T.S(PAD_X) - T.S(COL_GAP)) // 2)

    def _columns(self, col: int = 0):
        left = T.S(PAD_X) + col * (self._col_width() + T.S(COL_GAP))
        right = left + self._col_width()
        seq_x = left + T.S(8)
        seq_w = T.S(46)
        title_x = left + T.S(64)
        artist_x = left + int(self._col_width() * 0.56)
        dur_w = T.S(96)
        dur_x = right - T.S(58) - dur_w
        title_w = max(T.S(80), artist_x - title_x - T.S(20))
        artist_w = max(T.S(60), dur_x - artist_x - T.S(16))
        heart_cx = right - T.S(26)
        return {"x0": left, "right": right, "seq_x": seq_x, "seq_w": seq_w,
                "title_x": title_x, "title_w": title_w, "artist_x": artist_x,
                "artist_w": artist_w, "dur_x": dur_x, "dur_w": dur_w,
                "heart_cx": heart_cx}

    def pointer_click(self, pos) -> bool:
        """统一鼠标点击：左/右两列歌曲行与行尾心形收藏。"""
        if not self.tracks or self.width() <= 0:
            return False
        head_h = T.S(TABLE_HEAD_H)
        if pos.y() < head_h:
            return False
        rows = self._rows_per_col()
        row_h = self._row_h()
        row = int((pos.y() - head_h) // max(1, row_h))
        if row < 0 or row >= rows:
            return False
        col = 0
        for c in (0, 1):
            cols = self._columns(c)
            if cols["x0"] <= pos.x() <= cols["right"]:
                col = c
                break
        else:
            return False
        idx = self.top + col * rows + row
        if idx >= len(self.tracks) or (idx - self.top) < 0:
            return False
        if col == 1 and (idx - self.top) < rows:
            return False
        cols = self._columns(col)
        if abs(pos.x() - cols["heart_cx"]) <= T.S(30):
            track = self.tracks[idx]
            self.index = idx
            self.update()
            self.favorite_requested.emit(track)
            return True
        self.index = idx
        self._ensure_visible()
        self.update()
        self.play_requested.emit(idx)
        return True

    # ---------- 绘制 ----------
    def paintEvent(self, ev):
        if not self.tracks or self.width() <= 0:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        head_h = T.S(TABLE_HEAD_H)
        row_h = self._row_h()
        rows = self._rows_per_col()
        total = len(self.tracks)
        pages = max(1, (total + self._page_size() - 1) // self._page_size())
        page = self.top // self._page_size() + 1
        for col in (0, 1):
            cols = self._columns(col)
            base = self.top + col * rows
            if base >= total:
                break
            pen = QPen(DIVIDER)
            pen.setWidthF(max(1.0, T.raw(1.2)))
            p.setPen(pen)
            p.drawLine(cols["x0"], 0, cols["right"], 0)
            p.drawLine(cols["x0"], head_h - 1, cols["right"], head_h - 1)
            draw_text(p, QRect(cols["seq_x"], 0, cols["seq_w"], head_h), "#",
                      T.F_normal(21), T.TEXT_FAINT,
                      Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            draw_text(p, QRect(cols["title_x"], 0, cols["title_w"], head_h), "歌曲",
                      T.F_normal(21), T.TEXT_FAINT)
            draw_text(p, QRect(cols["artist_x"], 0, cols["artist_w"], head_h), "歌手",
                      T.F_normal(21), T.TEXT_FAINT)
            draw_text(p, QRect(cols["dur_x"], 0, cols["dur_w"], head_h), "时长",
                      T.F_normal(21), T.TEXT_FAINT,
                      Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            for r in range(rows):
                i = base + r
                if i >= total:
                    break
                y = head_h + r * row_h
                self._paint_row(p, i, QRect(cols["x0"], y, cols["right"] - cols["x0"], row_h), cols)
        # 页码点：每屏 20 首，多于 20 首时给个位置感
        if pages > 1:
            dot = T.S(7)
            gap = T.S(12)
            cy = self.height() - self._footer_h() // 2
            total_w = pages * dot + (pages - 1) * gap
            x = self.width() // 2 - total_w // 2
            p.setPen(Qt.PenStyle.NoPen)
            for k in range(pages):
                p.setBrush(QColor(255, 255, 255, 210 if k == page - 1 else 55))
                p.drawEllipse(QRectF(x + k * (dot + gap), cy - dot / 2, dot, dot))
        p.end()

    def _paint_row(self, p: QPainter, i: int, rect: QRect, cols):
        track = self.tracks[i]
        is_current = bool(self.current_guid and track.guid == self.current_guid)
        is_focus = self._focused and i == self.index
        radius = T.S(10)
        inner = rect.adjusted(0, T.S(2), 0, -T.S(2))
        if is_focus:
            p.setBrush(ROW_FOCUS_BG)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(QRectF(inner), radius, radius)
            pen = QPen(QColor(255, 255, 255, 55))
            pen.setWidthF(max(1.0, T.raw(1.4)))
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(QRectF(inner), radius, radius)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(ACCENT)
            p.drawRoundedRect(QRectF(rect.left() + T.S(3), rect.top() + T.S(18),
                                     T.S(4), rect.height() - T.S(36)), T.S(2), T.S(2))
        elif is_current:
            p.setBrush(ROW_CURRENT_BG)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(QRectF(inner), radius, radius)
        # 序号 / 当前播放跳动条
        seq_rect = QRect(cols["seq_x"], rect.top(), cols["seq_w"], rect.height())
        if is_current:
            self._paint_bars(p, seq_rect)
        else:
            draw_text(p, seq_rect, "%02d" % (i + 1), T.F_normal(22),
                      T.TEXT if is_focus else T.TEXT_FAINT,
                      Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        # 标题 + 专辑名（两行整体在行内垂直居中：行高随列高变化，不能写死偏移）
        has_sub = bool(track.album_name)
        block_h = T.S(60) if has_sub else T.S(34)
        top = rect.center().y() - block_h // 2
        draw_text(p, QRect(cols["title_x"], top + T.S(2), cols["title_w"], T.S(34)),
                  track.title, T.F_medium(26), ACCENT if is_current else T.TEXT)
        if has_sub:
            draw_text(p, QRect(cols["title_x"], top + T.S(34), cols["title_w"], T.S(25)),
                      track.album_name, T.F_normal(19), T.TEXT_FAINT)
        # 歌手
        draw_text(p, QRect(cols["artist_x"], rect.top(), cols["artist_w"], rect.height()),
                  track.artist_name or "未知歌手", T.F_normal(22), TEXT_SOFT)
        # 时长
        draw_text(p, QRect(cols["dur_x"], rect.top(), cols["dur_w"], rect.height()),
                  track.duration_text, T.F_normal(22), T.TEXT_DIM,
                  Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        # 收藏心形
        size = T.S(26)
        heart = QRect(int(cols["heart_cx"] - size / 2), int(rect.center().y() - size / 2),
                      size, size)
        draw_heart(p, heart, track.is_favorite, ACCENT if track.is_favorite else HEART_OFF)

    def _paint_bars(self, p: QPainter, rect: QRect):
        """当前播放项：三根跳动条。"""
        bar_w = max(2, T.S(3))
        gap = max(2, T.S(4))
        base_h = max(4, T.S(20))
        total = 3 * bar_w + 2 * gap
        x = rect.center().x() - total // 2
        factors = (0.55, 1.0, 0.75)
        p.save()
        p.setBrush(ACCENT)
        p.setPen(Qt.PenStyle.NoPen)
        for k in range(3):
            h = max(2, int(base_h * factors[(k + self._phase) % 3]))
            p.drawRoundedRect(QRectF(x + k * (bar_w + gap), rect.center().y() - h / 2.0,
                                     bar_w, h), bar_w / 2.0, bar_w / 2.0)
        p.restore()


# ================================================================ 列表类页面基类
class TrackListPageBase(Page):
    """列表类页面基类：头部 + 歌曲表格 + 分页 + 播放 + 收藏。

    子类必须实现 _parse_payload / _fetch / _apply_header。
    """

    PAGE_SIZE = 50
    EMPTY_TEXT = "这里还没有歌曲"
    TYPE_LABEL = ""          # 失败兜底头部用的类型标签（子类可覆盖）

    def __init__(self, app_ctx, parent=None):
        super().__init__(app_ctx, parent)
        self.header = TrackHeader(app_ctx, self)
        self.view = TrackListView(app_ctx, self)
        self.spinner = Spinner(self)
        self.empty = EmptyHint(self.EMPTY_TEXT, self)
        self.spinner.hide()
        self.empty.hide()
        self.header.back_clicked.connect(self._go_back)
        self.header.play_all_clicked.connect(self._play_all)
        self.view.play_requested.connect(self._play_index)
        self.view.favorite_requested.connect(self._toggle_favorite)
        self.view.need_more.connect(self._load_more)
        self.kind = ""
        self.guid = ""
        self.title = ""
        self.meta = None
        self.tracks = []
        self.page_no = 0
        self.zone = "header"
        self._gen = 0
        self._loading = False
        self._loading_more = False
        self._loaded = False
        self._retry = 0
        self._preparing = False
        pb = getattr(app_ctx, "playback", None)
        if pb is not None:
            pb.trackChanged.connect(self._on_track_changed)
        self._layout()

    # ---------- 子类钩子 ----------
    def _parse_payload(self, payload):
        raise NotImplementedError

    def _fetch(self, page_no):
        """后台线程执行：返回 (meta, Page)。不得碰任何 UI 对象。"""
        raise NotImplementedError

    def _apply_header(self, meta, page):
        raise NotImplementedError

    # ---------- 生命周期 ----------
    def activate(self, payload=None):
        old = (self.kind, self.guid, self.title)
        self._parse_payload(payload)
        self._layout()
        if self._loaded and old == (self.kind, self.guid, self.title):
            # 从播放页返回：保留列表与焦点，只刷新当前播放高亮
            self._on_track_changed(self._current_track())
            return
        self._reset()
        self._load(1)

    def deactivate(self):
        self.view.set_focused(False)

    def _reset(self):
        self._gen += 1
        self.tracks = []
        self.meta = None
        self.page_no = 0
        self._loaded = False
        self._retry = 0
        self._loading = False
        self._loading_more = False
        self.view.set_tracks([])
        self.view.set_has_next(False)
        self.view.set_loading(False)
        self.view.set_focused(False)
        self.zone = "header"
        self.header.clear_focus()
        self.header.focus_last()
        self.empty.hide()
        self.spinner.show()
        self.spinner.raise_()
        self._layout()

    # ---------- 加载 ----------
    def _load(self, page_no: int):
        if page_no > 1 and self._loading_more:
            return
        self._gen += 1
        gen = self._gen
        if page_no == 1:
            self._loading = True
            self.spinner.show()
            self.spinner.raise_()
            self.empty.hide()
        else:
            self._loading_more = True
            self.view.set_loading(True)
        run_bg(lambda: self._fetch(page_no),
               lambda result: self._on_loaded(gen, page_no, result),
               lambda err: self._on_error(gen, err))

    def _fetch_all(self):
        """后台线程：把所有分页拉完（供「播放全部」使用）。"""
        out = []
        page_no = 1
        while page_no <= 40:
            _meta, page = self._fetch(page_no)
            out.extend(page.items)
            if not page.has_next:
                break
            page_no += 1
        return out

    def _on_loaded(self, gen, page_no, result):
        if gen != self._gen:
            return
        meta, page = result
        self._loading = False
        self._loading_more = False
        self.meta = meta
        self.spinner.hide()
        self.view.set_loading(False)
        if page_no <= 1:
            self.tracks = list(page.items)
            self.view.set_tracks(self.tracks)
            self._apply_header(meta, page)
        else:
            self.tracks.extend(page.items)
            self.view.append_tracks(page.items)
        self.page_no = max(self.page_no, page.page)
        self.view.set_has_next(bool(page.has_next))
        self._loaded = True
        self._retry = 0
        if not self.tracks:
            self.empty.setText(self.EMPTY_TEXT)
            self.empty.show()
            self.empty.raise_()
        else:
            self.empty.hide()
        self._on_track_changed(self._current_track())
        self._layout()

    def _on_error(self, gen, err):
        if gen != self._gen:
            return
        self._loading = False
        self._loading_more = False
        self.view.set_loading(False)
        self.spinner.hide()
        print("[list] 加载失败:", err, flush=True)
        if not self.tracks:
            self._apply_error_header()
        if not self.tracks and self._retry < 3:
            self._retry += 1
            self.empty.setText("加载失败，正在重试…")
            self.empty.show()
            self.empty.raise_()
            self._layout()
            QTimer.singleShot(1500, self._retry_load)
            return
        if not self.tracks:
            # UI 只给友好提示，具体错误已打到日志
            self.empty.setText("加载失败，请检查网络后重试")
            self.empty.show()
            self.empty.raise_()

    def _apply_error_header(self):
        """首屏加载失败：至少显示标题+类型，并把焦点放到返回键上，方便退出。"""
        self.header.set_data(cover_id=None, type_label=self.TYPE_LABEL,
                             title=self.title, meta="加载失败，返回后重试",
                             tabs=None, show_play_all=False)
        self.header.clear_focus()
        self.header.focus_index(0)

    def _retry_load(self):
        if not self._loaded and not self._loading:
            self._load(1)

    def _load_more(self):
        if self._loading_more or not self.view.has_next:
            return
        self._load(self.page_no + 1)

    # ---------- 播放 ----------
    def _current_track(self):
        pb = getattr(self.ctx, "playback", None)
        return pb.current() if pb is not None else None

    def _on_track_changed(self, track):
        self.view.set_current_guid(track.guid if track else "")

    def _track_source(self) -> TrackSource:
        return TrackSource(kind=self.kind, guid=self.guid, title=self.title)

    def _play_index(self, index: int):
        if not (0 <= index < len(self.tracks)):
            return
        pb = getattr(self.ctx, "playback", None)
        if pb is None:
            return
        pb.set_queue(list(self.tracks), index, self._track_source())
        self.navigate.emit("player", None)

    def _play_all(self):
        if self._preparing or not self._loaded:
            return
        pb = getattr(self.ctx, "playback", None)
        if pb is None:
            return
        if not self.view.has_next:
            self._play_index(0)
            return
        # 还有未加载的分页：先把整张列表拉完，保证“播放全部”队列完整
        self._preparing = True
        self.spinner.show()
        self.spinner.raise_()

        def ok(tracks):
            self._preparing = False
            self.spinner.hide()
            if not tracks:
                return
            pb.set_queue(list(tracks), 0, self._track_source())
            self.navigate.emit("player", None)

        def err(e):
            self._preparing = False
            self.spinner.hide()
            print("[list] 准备播放失败:", e, flush=True)

        run_bg(self._fetch_all, ok, err)

    def _toggle_favorite(self, track):
        """乐观更新收藏状态，失败回滚。"""
        new_value = not track.is_favorite
        track.is_favorite = new_value
        self.view.update()

        def ok(_value):
            pass

        def err(e):
            track.is_favorite = not new_value
            self.view.update()
            print("[list] 收藏操作失败:", e, flush=True)

        run_bg(lambda: self.ctx.provider.toggle_favorite(track, new_value), ok, err)

    # ---------- 按键 ----------
    def handle_key(self, action: str) -> bool:
        if action == "back":
            self._go_back()
            return True
        if self.zone == "header":
            if self.header.handle_key(action):
                return True
            if action == "down":
                self._enter_body()
            return True
        if self.view.handle_key(action):
            return True
        if action in ("up", "left"):
            self._enter_header()
            return True
        return False

    def _enter_body(self):
        if not self.tracks:
            return
        self.zone = "body"
        self.header.clear_focus()
        self.view.set_focused(True)
        self.view.focus_first()

    def _enter_header(self):
        self.zone = "header"
        self.view.set_focused(False)
        self.header.focus_last()

    def _go_back(self):
        self.navigate.emit("back", None)

    # ---------- 布局 ----------
    def on_screen_resized(self):
        self._layout()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._layout()

    def _body_rect(self):
        w, h = self.width(), self.height()
        hh = T.S(HEADER_H)
        return QRect(0, hh, w, max(T.S(120), h - hh))

    def _layout(self):
        w, h = self.width(), self.height()
        if w <= 0 or h <= 0:
            return
        hh = T.S(HEADER_H)
        self.header.setGeometry(0, 0, w, hh)
        body = self._body_rect()
        self.view.setGeometry(body)
        self.empty.setGeometry(body)
        self.spinner.move(body.center().x() - self.spinner.width() // 2,
                          body.center().y() - self.spinner.height() // 2)
