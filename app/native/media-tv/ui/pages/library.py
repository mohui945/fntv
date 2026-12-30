"""媒体库 / 分类列表页（对齐 Android 飞牛TV 原版）。

原版实测（artifacts/shots/r3-42-library.png、r3-43-filter-dialog.png、
docs/ui-hierarchy/r3-42-library.xml / r3-43-filter-dialog.xml）：
  * 顶栏：「媒体库」+ 竖分隔线 + 库名 + 「共 N 项」；右侧三胶囊
    「筛选（漏斗）」「按添加日期（↑↓）」「布局（网格）」
  * 网格：5 列；卡片 260×390 海报 + 78 文字区（列距 41、左边距 70）；
    卡片样式（左上评分浅灰胶囊 / 右下分辨率深色角标 / 居中片名 + meta）
    由 Lead 在 widgets.PosterCard 里实现，本页只负责尺寸与排布
  * 筛选是顶栏下方的整幅内联面板；排序 / 布局是胶囊下的下拉菜单
  * 数据口径：item/list 实测 tags.type 与 sort_column/sort_type 可用；
    分辨率、已看/未看没有可靠服务端字段 → 客户端过滤 + 自动续拉
"""
from __future__ import annotations

import traceback

from PyQt6.QtCore import (QEasingCurve, QRect, QRectF, Qt, QTimer,
                         QVariantAnimation, pyqtSignal)
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PyQt6.QtWidgets import QWidget

from core.models import item_from_json
from ui import async_bg, theme as T
from ui.pages.base import Page
from ui.widgets import EmptyHint, PosterCard, Spinner, draw_text


# ---------------------------------------------------------------- 图标
def _draw_filter_icon(p: QPainter, rect: QRect, color: QColor, thickness: float):
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(color)
    pen.setWidthF(thickness)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    r = QRectF(rect)
    top = r.top() + r.height() * 0.16
    bottom = r.bottom() - r.height() * 0.14
    p.drawLine(int(r.left() + r.width() * 0.10), int(top),
               int(r.right() - r.width() * 0.10), int(top))
    p.drawLine(int(r.left() + r.width() * 0.24), int((top + bottom) / 2),
               int(r.right() - r.width() * 0.24), int((top + bottom) / 2))
    p.drawLine(int(r.center().x()), int((top + bottom) / 2),
               int(r.center().x()), int(bottom))
    p.restore()


def _draw_sort_icon(p: QPainter, rect: QRect, color: QColor, thickness: float):
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(color)
    pen.setWidthF(thickness)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    r = QRectF(rect)
    for i, frac in enumerate((0.18, 0.42, 0.66)):
        y = r.top() + r.height() * frac
        p.drawLine(int(r.left() + r.width() * 0.10), int(y),
                   int(r.right() - r.width() * (0.14 + i * 0.12)), int(y))
    ax = r.right() - r.width() * 0.16
    p.drawLine(int(ax), int(r.top() + r.height() * 0.10),
               int(ax), int(r.bottom() - r.height() * 0.10))
    p.drawLine(int(ax - r.width() * 0.10), int(r.bottom() - r.height() * 0.26),
               int(ax), int(r.bottom() - r.height() * 0.10))
    p.drawLine(int(ax + r.width() * 0.10), int(r.bottom() - r.height() * 0.26),
               int(ax), int(r.bottom() - r.height() * 0.10))
    p.restore()


def _draw_list_icon(p: QPainter, rect: QRect, color: QColor, thickness: float):
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(color)
    pen.setWidthF(thickness)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    r = QRectF(rect)
    for i in range(3):
        y = r.top() + r.height() * (0.22 + i * 0.28)
        p.drawLine(int(r.left() + r.width() * 0.10), int(y),
                   int(r.right() - r.width() * 0.34), int(y))
        p.drawLine(int(r.right() - r.width() * 0.24), int(y),
                   int(r.right() - r.width() * 0.10), int(y))
    p.restore()


def _draw_layout_icon(p: QPainter, rect: QRect, color: QColor, thickness: float):
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(color)
    pen.setWidthF(thickness * 0.9)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    r = QRectF(rect)
    r = r.adjusted(r.width() * 0.10, r.height() * 0.12, -r.width() * 0.10, -r.height() * 0.12)
    gap = r.width() * 0.14
    w = (r.width() - gap) / 2
    h = (r.height() - gap) / 2
    for i in range(2):
        for j in range(2):
            p.drawRoundedRect(QRectF(r.left() + j * (w + gap), r.top() + i * (h + gap), w, h),
                              w * 0.18, w * 0.18)
    p.restore()


class TopChip(QWidget):
    """顶栏胶囊：图标 + 文字；聚焦时浅胶囊底 + 白描边，未聚焦只留灰字。"""
    activated = pyqtSignal(str)
    focus_changed = pyqtSignal(object, bool)

    ICON_W = 28
    PAD_X = 14
    GAP = 9

    def __init__(self, key, text, icon="filter", parent=None):
        super().__init__(parent)
        self.key = key
        self.text = text
        self.icon = icon
        self.active = False
        self._focused = False
        self.setFixedHeight(T.S(48))
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self._recalc()

    def _recalc(self):
        fm = QFontMetrics(T.F_medium(24))
        self.setFixedWidth(T.S(self.PAD_X * 2) + T.S(self.ICON_W) + T.S(self.GAP)
                           + fm.horizontalAdvance(self.text))

    def set_text(self, text):
        if text != self.text:
            self.text = text
            self._recalc()
            self.update()

    def set_icon(self, icon):
        if icon != self.icon:
            self.icon = icon
            self.update()

    def set_active(self, active):
        if self.active != bool(active):
            self.active = bool(active)
            self.update()

    def set_focused(self, v):
        if self._focused != bool(v):
            self._focused = bool(v)
            self.update()

    def is_focused(self):
        return self._focused

    def activate(self):
        self.activated.emit(self.key)

    def paintEvent(self, ev):
        try:
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            if self._focused:
                p.setBrush(QColor(255, 255, 255, 30))
                p.setPen(QPen(QColor(255, 255, 255, 200), max(1.2, T.raw(1.6))))
                p.drawRoundedRect(r, T.S(10), T.S(10))
            color = T.TEXT if (self._focused or self.active) else QColor("#c6cad2")
            icon_rect = QRect(int(T.S(self.PAD_X)),
                              int(self.height() / 2 - T.S(self.ICON_W) / 2),
                              T.S(self.ICON_W), T.S(self.ICON_W))
            thickness = max(1.6, T.raw(2.2))
            if self.icon == "filter":
                _draw_filter_icon(p, icon_rect, color, thickness)
            elif self.icon == "sort":
                _draw_sort_icon(p, icon_rect, color, thickness)
            elif self.icon == "list":
                _draw_list_icon(p, icon_rect, color, thickness)
            else:
                _draw_layout_icon(p, icon_rect, color, thickness)
            text_x = icon_rect.right() + T.S(self.GAP)
            draw_text(p, QRect(text_x, 0, self.width() - text_x - T.S(self.PAD_X), self.height()),
                      self.text, T.F_medium(24), color,
                      Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            p.end()
        except Exception:
            traceback.print_exc()


class MenuPanel(QWidget):
    """胶囊下拉菜单（排序 / 布局）：上下选、OK 生效、返回关闭。"""
    ROW_H = 62
    PAD_Y = 12
    PAD_X = 18

    def __init__(self, parent=None):
        super().__init__(parent)
        self.items = []              # [(label, value)]
        self.index = 0
        self.current_values = []
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.hide()

    def set_items(self, items, current_values=None, index=0):
        self.items = list(items)
        self.current_values = list(current_values or [])
        self.index = max(0, min(index, max(0, len(self.items) - 1)))
        fm = QFontMetrics(T.F_medium(25))
        w = max([fm.horizontalAdvance(x[0]) for x in self.items] + [T.S(120)])
        self.setFixedSize(w + T.S(self.PAD_X * 2 + 64),
                          T.S(self.PAD_Y * 2 + self.ROW_H * max(1, len(self.items))))
        self.update()

    def set_index(self, idx):
        if not self.items:
            return
        self.index = max(0, min(idx, len(self.items) - 1))
        self.update()

    def pointer_click(self, pos) -> bool:
        if not self.items:
            return True
        row = int((pos.y() - T.S(self.PAD_Y)) // max(1, T.S(self.ROW_H)))
        if row < 0 or row >= len(self.items):
            return True
        self.index = row
        page = self.parentWidget()
        while page is not None and not hasattr(page, "_handle_menu_key"):
            page = page.parentWidget()
        if page is not None:
            page.menu_index = row
            page._handle_menu_key("ok")
        return True

    def paintEvent(self, ev):
        try:
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            p.setBrush(QColor(28, 32, 38, 252))
            p.setPen(QPen(QColor(255, 255, 255, 40), max(1.0, T.raw(1.2))))
            p.drawRoundedRect(r, T.S(12), T.S(12))
            row_h = T.S(self.ROW_H)
            pad_y = T.S(self.PAD_Y)
            pad_x = T.S(self.PAD_X)
            for i, (label, value) in enumerate(self.items):
                y = pad_y + i * row_h
                rr = QRectF(pad_x, y + T.S(4), self.width() - pad_x * 2, row_h - T.S(8))
                is_current = value in self.current_values
                if i == self.index:
                    p.setBrush(QColor("#ffffff"))
                    p.setPen(Qt.PenStyle.NoPen)
                    p.drawRoundedRect(rr, T.S(9), T.S(9))
                    color = QColor("#14161a")
                elif is_current:
                    color = T.ACCENT
                else:
                    color = QColor("#e2e5ea")
                draw_text(p, QRect(int(rr.x()) + T.S(14), int(rr.y()),
                                   int(rr.width()) - T.S(30), int(rr.height())),
                          label, T.F_medium(25), color)
                if is_current and i != self.index:
                    draw_text(p, QRect(int(rr.right()) - T.S(42), int(rr.y()), T.S(28),
                                       int(rr.height())),
                              "✓", T.F_medium(20), T.ACCENT,
                              Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            p.end()
        except Exception:
            traceback.print_exc()


class FilterPanel(QWidget):
    """顶栏下方整幅筛选面板（对齐原版 r3-43 的「标签 + 选项行」两列布局）。"""
    ROW_H = 73
    TOP_PAD = 22
    BOTTOM_PAD = 46
    LABEL_X = 80
    OPTION_X = 320
    OPT_GAP = 12

    def __init__(self, rows, selections, parent=None):
        super().__init__(parent)
        self.rows = rows              # [{'key','label','options':[(label,value)]}]
        self.selections = selections  # {key: index}
        self.row = 0
        self.col = 0
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.hide()

    def set_focus(self, row, col):
        if not self.rows:
            return
        self.row = max(0, min(row, len(self.rows) - 1))
        opts = self.rows[self.row]["options"]
        self.col = max(0, min(col, len(opts) - 1))
        self.update()

    def _option_rects(self, row_idx):
        row = self.rows[row_idx]
        fm = QFontMetrics(T.F_medium(25))
        x = T.S(self.OPTION_X)
        y = T.S(self.TOP_PAD + row_idx * self.ROW_H)
        out = []
        for label, _value in row["options"]:
            w = fm.horizontalAdvance(label) + T.S(46)
            out.append(QRect(int(x), int(y + T.S(14)), int(w), int(T.S(44))))
            x += w + T.S(self.OPT_GAP)
        return out

    def pointer_click(self, pos) -> bool:
        for ri in range(len(self.rows)):
            if self.rows[ri].get("disabled"):
                continue
            for ci, rect in enumerate(self._option_rects(ri)):
                if rect.contains(pos):
                    page = self.parentWidget()
                    while page is not None and not hasattr(page, "_sync_filter_panel"):
                        page = page.parentWidget()
                    if page is not None:
                        page.filter_row, page.filter_col = ri, ci
                        page._sync_filter_panel()
                        page._handle_filter_key("ok")
                        page._sync_filter_panel()
                    return True
        return True

    def paintEvent(self, ev):
        try:
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.fillRect(self.rect(), T.BG)
            for ri, row in enumerate(self.rows):
                y = T.S(self.TOP_PAD + ri * self.ROW_H)
                selected = self.selections.get(row["key"], 0)
                disabled = bool(row.get("disabled"))
                draw_text(p, QRect(T.S(self.LABEL_X), y + T.S(14), T.S(220), T.S(44)),
                          row["label"], T.F_normal(26),
                          QColor("#5a6069") if disabled else T.TEXT_DIM)
                rects = self._option_rects(ri)
                for ci, (label, _value) in enumerate(row["options"]):
                    rect = rects[ci]
                    focused = (ri == self.row and ci == self.col)
                    if focused:
                        p.setBrush(QColor("#ffffff") if not disabled
                                   else QColor(255, 255, 255, 120))
                        p.setPen(Qt.PenStyle.NoPen)
                        p.drawRoundedRect(QRectF(rect), rect.height() / 2, rect.height() / 2)
                        color = QColor("#14161a")
                    elif ci == selected:
                        color = QColor("#5a6069") if disabled else T.ACCENT
                    else:
                        color = QColor("#4d535c") if disabled else QColor("#dfe3e9")
                    draw_text(p, rect, label, T.F_medium(25), color,
                              Qt.AlignmentFlag.AlignCenter)
            note = "灰色维度暂不可用：当前服务端 item/list 不返回类型/国家/匹配状态字段"
            draw_text(p, QRect(T.S(self.LABEL_X),
                               self.height() - T.S(38),
                               self.width() - T.S(self.LABEL_X) * 2, T.S(28)),
                      note, T.F_normal(18), T.TEXT_FAINT)
            p.end()
        except Exception:
            traceback.print_exc()


class LibraryPage(Page):
    COLUMNS = 6                # 电视 1080p：一行 6 张（原版 5 张 260 宽在电视上偏大）
    CARD_W = 214               # 电视版卡片宽（214×321 海报 + 58 文字区）
    MARGIN_X = 48              # 左右边距
    GAP_X = 30                 # 列距
    GAP_Y = 18
    TOPBAR_H = 134
    GRID_TOP = 178
    PAGE_SIZE = 120
    LIST_PATH = "/v/api/v1/item/list"

    SORTS = (("按添加日期", "create_time"), ("按名称", "title"), ("按评分", "vote_average"))
    SORT_LABELS = {"create_time": "按添加日期", "title": "按名称", "vote_average": "按评分"}
    ORDER_ITEMS = (("升序", "__asc"), ("降序", "__desc"))
    LAYOUTS = (("海报墙", "poster"), ("列表", "list"))

    def __init__(self, app_ctx, parent=None):
        super().__init__(app_ctx, parent)
        self.items = []
        self._loaded_items = []
        self.cards = []
        self.payload = {}
        self.index = 0
        self.scroll = 0.0
        self.page = 0
        self.total = 0
        self._raw_loaded = 0
        self.has_more = False
        self.loading = False
        self._seq = 0
        self._has_loaded_once = False
        self._autofill = 0
        self._pending_focus_next = False

        self.sort_key = "create_time"
        self.sort_desc = True
        self.filter_type = ""        # "" | Movie | TV（服务端 tags.type）
        self.filter_res = ""         # "" | 4k | 1080p（客户端）
        self.filter_color = ""       # "" | DolbyVision | HDR10 | SDR（客户端）
        self.filter_audio = ""       # "" | DolbyAtmos | Stereo（客户端）
        self.filter_year = ""        # "" | 今年（客户端）
        self.filter_watched = "all"  # all | watched | unwatched（客户端）
        self.layout_mode = "poster"  # poster | list（占位）

        # 嵌入模式：当作首页右栏的影片墙用（不要顶栏 chips、铺满父容器、列数按宽度算）
        self.embedded = False
        self.columns = self.COLUMNS

        self.focus_area = "grid"     # grid | top | sortmenu | filter
        self.top_index = 0
        self.menu_index = 0
        self.filter_row = 0
        self.filter_col = 0
        self.list_index = 0
        self.list_scroll = 0.0

        self._anim = QVariantAnimation(self)
        self._anim.setDuration(180)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_scroll)

        self.top_chips = [
            TopChip("filter", "筛选", "filter", self),
            TopChip("sort", "按添加日期", "sort", self),
            TopChip("layout", "布局", "layout", self),
        ]
        for chip in self.top_chips:
            chip.activated.connect(self._on_top_action)

        # 原版筛选面板 9 行（r3-43）；带 disabled 的行服务端/列表数据暂缺，仅展示
        self.filter_rows = [
            {"key": "type", "label": "影视类型",
             "options": [("全部", ""), ("电影", "Movie"), ("电视节目", "TV")]},
            {"key": "genre", "label": "类型", "disabled": True,
             "options": [("全部", ""), ("冒险", "adv"), ("剧情", "drama"), ("动作", "action"),
                         ("悬疑", "mystery"), ("科幻奇幻", "scifi"), ("恐怖", "horror"),
                         ("惊悚", "thriller")]},
            {"key": "resolution", "label": "分辨率",
             "options": [("全部", ""), ("4K", "4k"), ("1080P", "1080p")]},
            {"key": "color", "label": "视频动态范围",
             "options": [("全部", ""), ("杜比视界", "DolbyVision"), ("HDR10", "HDR10"),
                         ("SDR", "SDR")]},
            {"key": "audio", "label": "音频规格",
             "options": [("全部", ""), ("杜比全景声", "DolbyAtmos"), ("立体声", "Stereo")]},
            {"key": "locate", "label": "国家和地区", "disabled": True,
             "options": [("全部", ""), ("美国", "US"), ("欧美", "EA"), ("华语", "CN"),
                         ("中国大陆", "CN"), ("法国", "FR"), ("德国", "DE"),
                         ("加拿大", "CA")]},
            {"key": "year", "label": "发行年份",
             "options": [("全部", ""), ("今年", "this_year")]},
            {"key": "recognition", "label": "匹配状态", "disabled": True,
             "options": [("全部", ""), ("未匹配", "0"), ("已匹配", "1"), ("读取 NFO", "2")]},
            {"key": "watched", "label": "是否已观看",
             "options": [("全部", "all"), ("已观看", "watched"), ("未观看", "unwatched")]},
        ]
        self.filter_sel = {row["key"]: 0 for row in self.filter_rows}
        self.filter_panel = FilterPanel(self.filter_rows, self.filter_sel, self)

        self.sort_menu = MenuPanel(self)

        self.content = QWidget(self)
        self.content.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.spinner = Spinner(self, 56)
        self._fallback_done = False
        self._last_err = ""
        self.hint = EmptyHint("", self)
        self.hint.hide()
        self._update_chip_texts()

    # ---------- 数据 ----------
    def activate(self, payload=None):
        try:
            if payload is not None:
                if payload == self.payload and self._has_loaded_once and self._loaded_items:
                    self._restore_focus()
                    return
                self.payload = payload or {}
                self.reload()
            elif not self._has_loaded_once:
                if not self.payload:
                    self.payload = {}
                self.reload()
            else:
                self._restore_focus()
        except Exception:
            traceback.print_exc()

    def _restore_focus(self):
        if self.focus_area == "top":
            self._focus_top()
        elif self.focus_area == "filter":
            self._sync_filter_panel()
        elif self.focus_area == "sortmenu":
            self.update()
        elif self.layout_mode == "list":
            self._focus_list()
        else:
            self._focus_current()

    def reload(self, keep_filter=False):
        try:
            self._anim.stop()
            self._clear_cards()
            self.items = []
            self._loaded_items = []
            self.index = 0
            self.scroll = 0.0
            self.list_index = 0
            self.list_scroll = 0.0
            self.page = 0
            self.total = 0
            self._raw_loaded = 0
            self.has_more = True
            self._autofill = 0
            self._pending_focus_next = False
            self.loading = False
            if not keep_filter:
                self.focus_area = "grid"
            self.top_index = 0
            self.sort_menu.hide()
            if not keep_filter:
                self.filter_panel.hide()
            self.hint.hide()
            self.spinner.show()
            self._update_chip_texts()
            self._layout_children()
            self._fetch(1)
        except Exception:
            traceback.print_exc()

    def _fetch(self, page):
        try:
            if self.loading:
                return
            self.loading = True
            self._seq += 1
            seq = self._seq
            self._fallback_done = False
            body = self._build_body(page)
            # 在线源/聚合库第一次打开要现场聚合（服务端最多要 30 秒），
            # 12 秒的默认超时会先于服务端放弃、屏幕上只剩「加载失败」。
            # 首屏给 30 秒，翻页 20 秒；超时后还会按剧集接口兜底。
            timeout = 30.0 if page <= 1 else 20.0
            async_bg.run_bg(
                lambda: self.ctx.api.request(self.LIST_PATH, "POST", body, timeout=timeout),
                lambda data: self._on_page(seq, page, data),
                lambda err: self._on_err(seq, err))
            # 慢加载提示：6 秒还没回来就告诉用户是在等在线源，不是卡死
            QTimer.singleShot(6000, lambda: self._slow_hint(seq))
        except Exception:
            traceback.print_exc()

    def _slow_hint(self, seq):
        try:
            if seq != self._seq or not self.loading:
                return
            self.hint.setText("在线源正在聚合，首次进入可能要十几秒…")
            self.hint.show()
        except Exception:
            traceback.print_exc()

    def _build_body(self, page):
        body = {"page": int(page), "page_size": int(self.PAGE_SIZE)}
        p = self.payload or {}
        if p.get("parent_guid"):
            body["parent_guid"] = p["parent_guid"]
        if p.get("mdb_guid"):
            body["mdb_guid"] = p["mdb_guid"]
        if p.get("ancestor_guid"):
            body["ancestor_guid"] = p["ancestor_guid"]
        elif p.get("mdb_guid") and not p.get("parent_guid"):
            # 官方 / fnmedia-ext 的 item/list 只认 ancestor_guid 打开库根，
            # 只发 mdb_guid 会返回 total=0（表现为「这里还没有内容」）
            body["ancestor_guid"] = p["mdb_guid"]
        if self.filter_type:
            body["tags"] = {"type": [self.filter_type]}
        if self.sort_key in ("create_time", "vote_average"):
            body["sort_column"] = self.sort_key
            body["sort_type"] = "DESC" if self.sort_desc else "ASC"
        return body

    def _on_page(self, seq, page, data):
        try:
            if seq != self._seq:
                return
            self.loading = False
            self.spinner.hide()
            self.hint.hide()
            if page == 1:
                self._loaded_items = []
                self._raw_loaded = 0
            raw = (data or {}).get("list") if isinstance(data, dict) else None
            raw = list(raw or [])
            self.page = page
            if isinstance(data, dict) and data.get("total") is not None:
                self.total = int(data.get("total") or 0)
            self._raw_loaded += len(raw)
            self.has_more = bool(raw) and self._raw_loaded < self.total
            old_len = len(self.items)
            added = 0
            for x in raw:
                if not isinstance(x, dict):
                    continue
                it = item_from_json(x)
                # item/list 里的本地集数/季数字段没有进 Item 模型，这里补挂上，
                # 供 widgets.PosterCard 的 meta（「共 N 集 · 2026」）使用
                try:
                    it.local_number_of_episodes = int(x.get("local_number_of_episodes") or 0)
                    it.local_number_of_seasons = int(x.get("local_number_of_seasons") or 0)
                except (TypeError, ValueError):
                    pass
                if not self._type_allowed(it):
                    continue
                self._loaded_items.append(it)
                added += 1
            self._derive_items()
            if page == 1:
                self.index = 0
                self.list_index = 0
                self.scroll = 0.0
                self.list_scroll = 0.0
            self._has_loaded_once = True
            if self._pending_focus_next and added:
                if self.layout_mode == "list":
                    self.list_index = min(max(0, len(self.items) - 1), old_len)
                else:
                    self.index = min(max(0, len(self.items) - 1), old_len)
            self._pending_focus_next = False
            self._rebuild_cards()
            self._layout_children()
            self._update_empty_hint()
            self._restore_focus()
            min_fill = self.columns if self.layout_mode == "poster" else 8
            if (self._client_filter_active() and len(self.items) < min_fill
                    and self.has_more and self._autofill < 6 and not self.loading):
                self._autofill += 1
                self._fetch(self.page + 1)
                return
            self._autofill = 0
        except Exception:
            traceback.print_exc()

    def _on_err(self, seq, err):
        try:
            if seq != self._seq:
                return
            # item/list 对「剧集外壳 / 季」这类节点会超时或回空（网页走的是
            # episode/list），这里先按剧集接口兜一次，拿到集就正常显示，
            # 不要直接把用户丢到「加载失败」。
            parent = (self.payload or {}).get("parent_guid") or ""
            if parent and not self._fallback_done:
                self._fallback_done = True
                self.hint.setText("正在按剧集列表重新加载…")
                self.hint.show()
                async_bg.run_bg(lambda: self.ctx.provider.episodes(parent),
                                lambda eps: self._on_episode_fallback(seq, eps),
                                lambda e2: self._on_err_final(seq, err))
                return
            self._on_err_final(seq, err)
        except Exception:
            traceback.print_exc()

    def _on_episode_fallback(self, seq, eps):
        try:
            if seq != self._seq:
                return
            rows = [getattr(e, "raw", None) or {} for e in (eps or [])]
            rows = [r for r in rows if r.get("guid")]
            if rows:
                self._on_page(seq, 1, {"list": rows, "total": len(rows)})
                return
            self.hint.setText("加载失败：%s" % (self._last_err or "没有可播放的条目"))
            self.hint.show()
        except Exception:
            traceback.print_exc()

    def _on_err_final(self, seq, err):
        try:
            if seq != self._seq:
                return
            self._last_err = err
            self.loading = False
            self.spinner.hide()
            self.hint.setText("加载失败：%s" % err)
            self.hint.show()
            self.update()
        except Exception:
            traceback.print_exc()

    def _type_allowed(self, item):
        types = ("Movie", "TV", "Video", "Episode", "Directory", "LiveChannel")
        if getattr(item, "type", "") not in types:
            return False
        label = (self.payload or {}).get("label") or ""
        if label and label not in ("全部", "分类"):
            mapping = {"电影": "Movie", "电视节目": "TV", "其他": "Video", "电视直播": "LiveChannel"}
            want = mapping.get(label)
            if want:
                allowed = {want}
                if want == "Video":
                    allowed.add("Directory")
                return item.type in allowed
        return True

    def _client_filter_active(self):
        return bool(self.filter_res or self.filter_color or self.filter_audio
                    or self.filter_year) or self.filter_watched != "all"

    @staticmethod
    def _stream_values(item, key):
        ms = getattr(item, "media_stream", {}) or {}
        return [str(v).lower() for v in (ms.get(key) or [])]

    def _derive_items(self):
        items = list(self._loaded_items)
        if self.filter_res:
            want = self.filter_res.lower()
            items = [i for i in items if want in self._stream_values(i, "resolutions")]
        if self.filter_color:
            want = self.filter_color.lower()
            items = [i for i in items if want in self._stream_values(i, "color_range_type")]
        if self.filter_audio:
            want = self.filter_audio.lower()
            items = [i for i in items if want in self._stream_values(i, "audio_type")]
        if self.filter_year:
            from datetime import datetime
            year = str(datetime.now().year)
            items = [i for i in items
                     if (getattr(i, "release_date", "") or "").startswith(year)]
        if self.filter_watched == "watched":
            items = [i for i in items if int(getattr(i, "watched", 0) or 0) != 0]
        elif self.filter_watched == "unwatched":
            items = [i for i in items if int(getattr(i, "watched", 0) or 0) == 0]
        if self.sort_key == "title":
            items.sort(key=lambda i: (getattr(i, "title", "") or ""), reverse=self.sort_desc)
        self.items = items

    def _clear_cards(self):
        for c in self.cards:
            try:
                c.hide()
                c.deleteLater()
            except Exception:
                pass
        self.cards.clear()

    def _rebuild_cards(self):
        try:
            self._clear_cards()
            if self.layout_mode != "poster":
                return
            self.content.show()
            for it in self.items:
                c = PosterCard(it, self.ctx.images, width=self.CARD_W, parent=self.content)
                c.activated.connect(self._on_card)
                c.show()
                self.cards.append(c)
        except Exception:
            traceback.print_exc()

    # ---------- 顶栏胶囊 / 弹层 ----------
    def _update_chip_texts(self):
        try:
            self.top_chips[1].set_text(self.SORT_LABELS.get(self.sort_key, "按添加日期"))
            self.top_chips[1].set_active(self.sort_key != "create_time" or not self.sort_desc)
            self.top_chips[0].set_active(bool(self.filter_type) or self._client_filter_active())
            self.top_chips[2].set_active(False)
            self.top_chips[2].set_icon("list" if self.layout_mode == "list" else "layout")
        except Exception:
            traceback.print_exc()

    def _on_top_action(self, key):
        try:
            if key == "filter":
                self._open_filter()
            elif key == "sort":
                self._open_sort_menu()
            elif key == "layout":
                self._toggle_layout()
        except Exception:
            traceback.print_exc()

    def _open_filter(self):
        self.focus_area = "filter"
        self.filter_row = 0
        self.filter_col = self.filter_sel.get(self.filter_rows[0]["key"], 0)
        for chip in self.top_chips:
            chip.set_focused(False)
        self._sync_filter_panel()
        self.filter_panel.show()
        self.filter_panel.raise_()
        self._layout_children()
        self.update()

    def _open_sort_menu(self):
        items = list(self.SORTS) + list(self.ORDER_ITEMS)
        idx = 0
        for i, (_label, value) in enumerate(self.SORTS):
            if value == self.sort_key:
                idx = i
        currents = [self.sort_key, "__desc" if self.sort_desc else "__asc"]
        self.sort_menu.set_items(items, current_values=currents, index=idx)
        self.focus_area = "sortmenu"
        self.menu_index = idx
        self.sort_menu.show()
        self.sort_menu.raise_()
        self._layout_children()
        self.update()

    def _toggle_layout(self):
        """布局胶囊：网格 ⇄ 列表（原版是图标切换；列表先做占位实现）。"""
        self._apply_layout("list" if self.layout_mode == "poster" else "poster")
        self.top_index = 2
        self._focus_top()

    def _close_overlays(self):
        self.sort_menu.hide()
        self.filter_panel.hide()
        if self.focus_area in ("sortmenu", "filter"):
            self.focus_area = "top"
        self._layout_children()
        self._focus_top()
        self.update()

    def _apply_sort(self, value):
        if value == "__asc":
            self.sort_desc = False
        elif value == "__desc":
            self.sort_desc = True
        elif value in ("create_time", "title", "vote_average"):
            self.sort_key = value
        self._update_chip_texts()
        self.reload()

    def _apply_layout(self, value):
        if value not in ("poster", "list"):
            return
        self.layout_mode = value
        self._update_chip_texts()
        if value == "poster":
            self.content.show()
            self._rebuild_cards()
        else:
            self._clear_cards()
        self._layout_children()
        self._restore_focus()
        self.update()

    def _apply_filter_selection(self):
        row = self.filter_rows[self.filter_row]
        if row.get("disabled"):
            return
        _label, value = row["options"][self.filter_col]
        self.filter_sel[row["key"]] = self.filter_col
        key = row["key"]
        if key == "type":
            self.filter_type = value
            self.reload(keep_filter=True)   # 选完类型面板保持打开，继续筛
            return
        if key == "resolution":
            self.filter_res = value
        elif key == "color":
            self.filter_color = value
        elif key == "audio":
            self.filter_audio = value
        elif key == "year":
            self.filter_year = value
        elif key == "watched":
            self.filter_watched = value
        self._update_chip_texts()
        self._autofill = 0
        self._derive_items()
        self.index = 0
        self.list_index = 0
        self._rebuild_cards()
        self._layout_children()
        self._update_empty_hint()
        self._restore_focus()
        if (self._client_filter_active() and len(self.items) < self.columns
                and self.has_more and not self.loading):
            self._autofill += 1
            self._fetch(self.page + 1)

    def _sync_filter_panel(self):
        for row in self.filter_rows:
            self.filter_panel.selections[row["key"]] = self.filter_sel.get(row["key"], 0)
        self.filter_panel.set_focus(self.filter_row, self.filter_col)

    # ---------- 布局 ----------
    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if self.items and self.layout_mode == "poster":
            self._rebuild_cards()
        self._layout_children()

    def _panel_height(self):
        return T.S(FilterPanel.TOP_PAD + FilterPanel.BOTTOM_PAD
                   + FilterPanel.ROW_H * len(self.filter_rows))

    def _layout_children(self):
        try:
            w, h = self.width(), self.height()
            margin = T.S(self.MARGIN_X)
            chip_y = T.S(69)
            gap = T.S(40)
            x = w - margin
            for chip in reversed(self.top_chips):
                x -= chip.width()
                chip.move(int(x), chip_y)
                x -= gap
            if self.embedded:
                # 嵌入首页右栏：没有自己的顶栏，内容从 0 开始铺满
                for chip in self.top_chips:
                    chip.hide()
                self.filter_panel.hide()
                self.sort_menu.hide()
                margin = 0
                top = 0
            elif self.focus_area == "filter":
                ph = self._panel_height()
                self.filter_panel.setGeometry(0, T.S(self.TOPBAR_H), w, ph)
                self.filter_panel.show()
                top = T.S(self.TOPBAR_H) + ph + T.S(12)
            else:
                self.filter_panel.hide()
                top = T.S(self.GRID_TOP)
            if self.focus_area == "sortmenu" and self.sort_menu.isVisible():
                chip = self.top_chips[1]
                mx = min(max(margin, chip.x()), w - margin - self.sort_menu.width())
                self.sort_menu.move(int(mx), chip.y() + chip.height() + T.S(10))
            self.content.setGeometry(0, top, w, max(0, h - top))
            self.viewport_h = h - top
            cw = T.S(self.CARD_W)
            ch = T.S(int(self.CARD_W * 1.5 + 58))
            self.col_width = cw + T.S(self.GAP_X)
            self.row_height = ch + T.S(self.GAP_Y)
            avail = max(0, w - margin * 2)
            fit = int((avail + T.S(self.GAP_X)) // self.col_width)
            self.columns = max(1, fit)
            for i, c in enumerate(self.cards):
                r, col = divmod(i, self.columns)
                c.move(margin + col * self.col_width, r * self.row_height - int(self.scroll))
                c.setProperty("base_y", r * self.row_height)
            rows = (len(self.cards) + self.columns - 1) // self.columns if self.cards else 0
            self.content_height = rows * self.row_height
            self.spinner.setGeometry(int(w / 2 - 28), int(h / 2 - 28), 56, 56)
            self.hint.setGeometry(0, top, w, max(T.S(80), h - top))
        except Exception:
            traceback.print_exc()

    def _on_scroll(self, v):
        self.scroll = float(v)
        self._apply_scroll()

    def _apply_scroll(self):
        try:
            for c in self.cards:
                by = c.property("base_y")
                if by is not None:
                    c.move(c.x(), int(by - self.scroll))
        except Exception:
            traceback.print_exc()

    # ---------- 焦点 ----------
    def _focus_top(self):
        self.focus_area = "top"
        idx = max(0, min(self.top_index, len(self.top_chips) - 1))
        self.top_index = idx
        for i, chip in enumerate(self.top_chips):
            chip.set_focused(i == idx)
        for c in self.cards:
            c.set_focused(False)
        self.update()

    def _focus_current(self):
        self.focus_area = "grid"
        for chip in self.top_chips:
            chip.set_focused(False)
        for i, c in enumerate(self.cards):
            c.set_focused(i == self.index)
        self._ensure_visible()
        self.update()

    def _focus_list(self):
        self.focus_area = "grid"
        for chip in self.top_chips:
            chip.set_focused(False)
        self._ensure_list_visible()
        self.update()

    def _ensure_visible(self):
        try:
            if not self.cards:
                return
            self.index = max(0, min(self.index, len(self.cards) - 1))
            c = self.cards[self.index]
            # 电视上按「整行」翻：焦点行放不进可视区时把这一行对齐到顶，
            # 而不是只挪到刚好露出焦点——否则上一行会被切掉半截，看着像画面错位。
            by = c.property("base_y")
            row_top = int(by) if by is not None else c.y() + self.scroll
            row_h = self.row_height
            target = self.scroll
            if row_top < target:
                target = row_top
            elif row_top + row_h > target + self.viewport_h:
                target = row_top
            target = max(0, min(target, max(0, self.content_height - self.viewport_h)))
            if abs(target - self.scroll) > 1:
                self._anim.stop()
                self._anim.setStartValue(float(self.scroll))
                self._anim.setEndValue(float(target))
                self._anim.start()
        except Exception:
            traceback.print_exc()

    def _list_row_h(self):
        return T.S(104)

    def _list_top(self):
        if self.focus_area == "filter":
            return T.S(self.TOPBAR_H) + self._panel_height() + T.S(12)
        return T.S(self.GRID_TOP)

    def _ensure_list_visible(self):
        try:
            if not self.items:
                return
            row_h = self._list_row_h()
            self.list_index = max(0, min(self.list_index, len(self.items) - 1))
            top = self.list_index * row_h
            target = self.list_scroll
            if top - T.S(10) < target:
                target = max(0, top - T.S(10))
            elif top + row_h + T.S(10) > target + self.viewport_h:
                target = top + row_h + T.S(10) - self.viewport_h
            total = len(self.items) * row_h
            target = max(0, min(target, max(0, total - self.viewport_h + T.S(20))))
            self.list_scroll = float(target)
        except Exception:
            traceback.print_exc()

    def _load_more(self, focus_next=False):
        if self.loading or not self.has_more:
            return
        self._pending_focus_next = focus_next
        self._fetch(self.page + 1)

    def _update_empty_hint(self):
        try:
            if self.items:
                self.hint.hide()
                return
            if self.loading:
                return
            if self._client_filter_active() or self.filter_type:
                self.hint.setText("没有符合筛选条件的影片")
            else:
                self.hint.setText("这里还没有内容")
            self.hint.show()
        except Exception:
            traceback.print_exc()

    # ---------- 按键 ----------
    # ---------- 嵌入首页右栏 ----------
    def set_embedded(self, on=True):
        """当作首页右栏的影片墙：不要自己的顶栏标题/chips，铺满父容器。"""
        self.embedded = bool(on)

    def set_label(self, label, reload=True, payload=None):
        """按分类筛选；payload 里带库 guid 时按该媒体库加载。"""
        self.payload = dict(payload or {})
        self.payload["label"] = label
        if reload:
            self.reload()

    def focus_grid(self):
        if self.layout_mode == "list":
            self._focus_list()
        elif self.cards:
            self._focus_current()
        else:
            self.focus_area = "grid"
            self.update()

    def release_focus(self):
        for c in self.cards:
            c.set_focused(False)
        for chip in self.top_chips:
            chip.set_focused(False)
        self.focus_area = "grid"
        self.update()

    def handle_key(self, action: str) -> bool:
        try:
            if action == "back":
                if self.focus_area in ("sortmenu", "filter"):
                    self._close_overlays()
                    return True
                if self.embedded:
                    return False
                self.navigate.emit("back", None)
                return True
            if action == "menu":
                action = "down"
            if self.focus_area == "filter":
                return self._handle_filter_key(action)
            if self.focus_area == "sortmenu":
                return self._handle_menu_key(action)
            if self.focus_area == "top":
                return self._handle_top_key(action)
            if self.layout_mode == "list":
                return self._handle_list_key(action)
            return self._handle_grid_key(action)
        except Exception:
            traceback.print_exc()
            return True

    def _handle_top_key(self, action):
        if action == "left":
            self.top_index = max(0, self.top_index - 1)
            self._focus_top()
            return True
        if action == "right":
            self.top_index = min(len(self.top_chips) - 1, self.top_index + 1)
            self._focus_top()
            return True
        if action == "ok":
            self.top_chips[self.top_index].activate()
            return True
        if action == "down":
            if self.layout_mode == "list" and self.items:
                self._focus_list()
            elif self.cards:
                self._focus_current()
            return True
        return True

    def _handle_menu_key(self, action):
        menu = self.sort_menu
        if action == "up":
            self.menu_index = max(0, self.menu_index - 1)
            menu.set_index(self.menu_index)
            return True
        if action == "down":
            self.menu_index = min(len(menu.items) - 1, self.menu_index + 1)
            menu.set_index(self.menu_index)
            return True
        if action == "ok":
            if 0 <= self.menu_index < len(menu.items):
                value = menu.items[self.menu_index][1]
                self.top_index = 1
                self._close_overlays()
                self._apply_sort(value)
                self._focus_top()
            return True
        return True

    def _handle_filter_key(self, action):
        rows = self.filter_rows
        if not rows:
            return True
        if action == "up":
            self.filter_row = max(0, self.filter_row - 1)
            self.filter_col = min(self.filter_col, len(rows[self.filter_row]["options"]) - 1)
            self._sync_filter_panel()
            return True
        if action == "down":
            self.filter_row = min(len(rows) - 1, self.filter_row + 1)
            self.filter_col = min(self.filter_col, len(rows[self.filter_row]["options"]) - 1)
            self._sync_filter_panel()
            return True
        if action == "left":
            self.filter_col = max(0, self.filter_col - 1)
            self._sync_filter_panel()
            return True
        if action == "right":
            self.filter_col = min(len(rows[self.filter_row]["options"]) - 1, self.filter_col + 1)
            self._sync_filter_panel()
            return True
        if action == "ok":
            self._apply_filter_selection()
            self._sync_filter_panel()
            return True
        return True

    def _handle_grid_key(self, action):
        if not self.cards:
            if action in ("up", "down"):
                if self.embedded:
                    return False
                self.top_index = min(self.top_index, len(self.top_chips) - 1)
                self._focus_top()
            return True
        cols = self.columns
        if action == "up":
            if self.index - cols >= 0:
                self.index -= cols
                self._focus_current()
            elif self.embedded:
                # 嵌入首页：第一行再往上交给首页（回「继续播放」/分类列）
                return False
            else:
                self._focus_top()
            return True
        if action == "down":
            if self.index + cols < len(self.cards):
                self.index += cols
                self._focus_current()
            elif self.has_more:
                self._load_more(focus_next=True)
            return True
        if action == "left":
            if self.index % cols > 0:
                self.index -= 1
                self._focus_current()
            elif self.embedded:
                return False
            return True
        if action == "right":
            if self.index % cols < cols - 1 and self.index + 1 < len(self.cards):
                self.index += 1
                self._focus_current()
            return True
        if action == "ok":
            self.cards[self.index].activate()
            return True
        return True

    def _handle_list_key(self, action):
        if action == "up":
            if self.list_index > 0:
                self.list_index -= 1
                self._focus_list()
            else:
                self._focus_top()
            return True
        if action == "down":
            if self.list_index + 1 < len(self.items):
                self.list_index += 1
                self._focus_list()
            elif self.has_more:
                self._load_more(focus_next=True)
            return True
        if action == "ok":
            if 0 <= self.list_index < len(self.items):
                self._on_card(self.items[self.list_index])
            return True
        return True

    def _on_card(self, item):
        try:
            if item.type == "Directory":
                self.navigate.emit("library", {"parent_guid": item.guid, "title": item.title})
            elif item.type == "Episode":
                self.navigate.emit("play", item)
            else:
                self.navigate.emit("detail", item)
        except Exception:
            traceback.print_exc()

    # ---------- 绘制 ----------
    def paintEvent(self, ev):
        try:
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.fillRect(self.rect(), T.BG)
            if not self.embedded:
                self._paint_topbar(p)
            if self.layout_mode == "list" and self.focus_area != "filter":
                self._paint_list(p)
            if self.loading and self.cards:
                draw_text(p, QRect(0, self.height() - T.S(44), self.width(), T.S(32)),
                          "正在加载更多…", T.F_normal(20), T.TEXT_FAINT,
                          Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)
            p.end()
        except Exception:
            traceback.print_exc()

    def _paint_topbar(self, p: QPainter):
        margin = T.S(self.MARGIN_X)
        draw_text(p, QRect(margin, T.S(48), T.S(180), T.S(70)), self._page_title(),
                  T.F(32, QFont.Weight.DemiBold), T.TEXT,
                  Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 90))
        p.drawRect(QRect(T.S(196), T.S(76), max(1, T.S(2)), T.S(30)))
        name = self._library_name()
        draw_text(p, QRect(T.S(217), T.S(48), T.S(420), T.S(70)), name,
                  T.F_medium(26), QColor("#e7e9ee"),
                  Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        fm = QFontMetrics(T.F_medium(26))
        count_x = T.S(217) + fm.horizontalAdvance(name) + T.S(24)
        draw_text(p, QRect(count_x, T.S(48), T.S(240), T.S(70)), self._count_text(),
                  T.F_normal(22), T.TEXT_FAINT,
                  Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        p.setPen(QPen(QColor(255, 255, 255, 40), max(1.0, T.raw(1.0))))
        p.drawLine(margin, T.S(133), self.width() - margin, T.S(133))

    def _page_title(self):
        # 分类页（r3-62）：「分类 ｜ 电影 共 2 项」；媒体库：「媒体库 ｜ 123 共 5 项」
        if (self.payload or {}).get("label"):
            return "分类"
        return "媒体库"

    def _library_name(self):
        p = self.payload or {}
        return p.get("title") or p.get("label") or "全部影片"

    def _count_text(self):
        if self._client_filter_active() or self.filter_type:
            return "共 %d 项" % len(self.items)
        return "共 %d 项" % (self.total or len(self.items))

    @staticmethod
    def _item_meta(it) -> str:
        """列表模式的第二行 meta，口径与 PosterCard 一致。"""
        year = (getattr(it, "release_date", "") or "")[:4]
        typ = getattr(it, "type", "")
        if typ == "TV":
            n = int(getattr(it, "local_number_of_episodes", 0) or 0)                 or int(getattr(it, "number_of_episodes", 0) or 0)
            if n:
                prefix = "共 %d 集" % n
            elif getattr(it, "season_number", 0):
                prefix = "第 %d 季" % int(it.season_number)
            else:
                prefix = "剧集"
            return prefix + (" · " + year if year else "")
        if typ == "Episode":
            return getattr(it, "subtitle", "") or year
        return year

    def _paint_list(self, p: QPainter):
        try:
            if not self.items:
                return
            row_h = self._list_row_h()
            margin = T.S(self.MARGIN_X)
            top = self._list_top()
            visible = max(1, (self.height() - top) // row_h + 1)
            first = max(0, int(self.list_scroll // row_h)) if row_h else 0
            for idx in range(first, min(len(self.items), first + visible + 1)):
                it = self.items[idx]
                y = top + idx * row_h - int(self.list_scroll)
                if y + row_h < top or y > self.height():
                    continue
                focused = (self.focus_area == "grid" and idx == self.list_index)
                rr = QRect(margin, y + T.S(6), self.width() - margin * 2, row_h - T.S(12))
                p.setBrush(T.CARD_BG_FOCUS if focused else T.CARD_BG)
                p.setPen(Qt.PenStyle.NoPen)
                p.drawRoundedRect(QRectF(rr), T.S(10), T.S(10))
                draw_text(p, QRect(rr.x() + T.S(22), rr.y(), rr.width() - T.S(420), rr.height()),
                          getattr(it, "title", ""), T.F_medium(26), T.TEXT)
                draw_text(p, QRect(rr.right() - T.S(390), rr.y(), T.S(220), rr.height()),
                          self._item_meta(it), T.F_normal(20), T.TEXT_DIM,
                          Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if getattr(it, "resolution_label", ""):
                    draw_text(p, QRect(rr.right() - T.S(160), rr.y(), T.S(130), rr.height()),
                              it.resolution_label, T.F_normal(19), T.TEXT_FAINT,
                              Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if focused:
                    pen = QPen(T.FOCUS)
                    pen.setWidthF(max(2.0, T.raw(2.5)))
                    p.setPen(pen)
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.drawRoundedRect(QRectF(rr).adjusted(1, 1, -1, -1), T.S(10), T.S(10))
            if self.focus_area == "grid":
                draw_text(p, QRect(margin, self.height() - T.S(52),
                                   self.width() - margin * 2, T.S(32)),
                          "列表视图（占位）· 共 %d 项" % len(self.items), T.F_normal(18),
                          T.TEXT_FAINT,
                          Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        except Exception:
            traceback.print_exc()
