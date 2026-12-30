"""首页：左导右内容（左侧分类常驻，右侧继续播放 + 影片墙）。"""
from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QLabel, QWidget

from ui import async_bg, theme as T
from ui.pages.base import Page
from ui.pages.library import LibraryPage
from ui.widgets import (ClassifyItem, Column, EmptyHint, Row, TopBar, WideCard)


class SectionTitle(QLabel):
    def __init__(self, text, parent=None):
        super().__init__(text, parent)
        self.setFont(T.F_medium(28))
        self.setStyleSheet("color: %s; background: transparent;" % T.TEXT.name())
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)


class HomePage(Page):
    """左导右内容：

    ┌ 顶栏 ──────────────────────────────┐
    │ 搜索 刷新 用户 更多                 │
    ├─────────┬──────────────────────────┤
    │ 分类     │ 继续播放（横排）           │
    │ 全部  8部│ ─────────────────────    │
    │ 电影  2部│ ─────────────────────    │
    │ 电视节目 │ 影片墙（当前分类，可滚动）  │
    └─────────┴──────────────────────────┘

    左栏固定不滚动，右栏自己滚；← → 在两栏之间切，↑↓ 栏内走。
    分类一移动就刷新右栏影片墙，不用再按 OK 进二级页面。
    """

    data_loaded = pyqtSignal()

    MARGIN_X = 56
    TOPBAR_H = 104
    SECTION_GAP = 18
    TITLE_H = 40
    SIDE_W = 330
    COL_GAP = 32
    GRID_MIN_H = 260

    def __init__(self, app_ctx, parent=None):
        super().__init__(app_ctx, parent)
        self.data = None
        self.top_index = 0
        self.focus_area = "top"     # top | side | row | grid
        self.row_idx = 0
        self.side_index = 0
        self.row_memory = {}

        self.topbar = TopBar(app_ctx.images, self)
        self.topbar.action.connect(self._on_top_action)

        # 左：分类（固定常驻）
        self.side = QWidget(self)
        self.side.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.side_title = SectionTitle("分类", self.side)
        self.side_col = None

        # 右：标签行 / 继续播放 / 影片墙
        self.right = QWidget(self)
        self.right.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.right_rows = []
        self.right_titles = []
        self.continue_row = None

        self.grid_title = SectionTitle("全部", self.right)
        self.fav_title = None
        self.fav_note = None

        self.browser = LibraryPage(app_ctx, self.right)
        self.browser.set_embedded(True)
        self.browser.navigate.connect(self.navigate.emit)

        self.hint = EmptyHint("正在加载…", self)
        self.visible_ready = False
        self.empty_mode = False

        self.reload()

    # ---------------- 数据 ----------------
    def reload(self):
        self.data = None
        # 加载态交给右侧影片墙自己的 spinner，首页不再叠第二个圈
        self.hint.hide()
        self._retried = False
        self._layout_children()
        async_bg.run_bg(self.ctx.provider.home, self._on_home, self._on_home_err)

    def _on_home(self, data):
        self.data = data
        if data is None or not (data.continue_items or data.libraries or data.classify):
            self.empty_mode = True
            self._build(None)
            err = getattr(self.ctx, "login_error", "")
            self.hint.setText(err or "没有内容，检查服务器或登录状态")
            self.hint.show()
            self._layout_children()
            self.data_loaded.emit()
            return
        self.hint.hide()
        self._build(data)
        self.data_loaded.emit()

    def _on_home_err(self, err):
        if not getattr(self, "_retried", False):
            self._retried = True
            self.hint.setText("加载失败，正在重试…")
            self.hint.show()
            async_bg.run_bg(self.ctx.provider.home, self._on_home, self._on_home_err)
            self.data_loaded.emit()
            return
        self.empty_mode = True
        self._build(None)
        self.hint.setText("加载失败：%s（按 ↑ 到顶栏「刷新」重试）" % err)
        self.hint.show()
        self._layout_children()
        self._focus_topbar()
        self.data_loaded.emit()

    def _build(self, data):
        for r in self.right_rows:
            r.deleteLater()
        for t in self.right_titles:
            if t is not None:
                t.deleteLater()
        self.right_rows.clear()
        self.right_titles.clear()
        self.row_memory.clear()
        if self.side_col is not None:
            self.side_col.deleteLater()
            self.side_col = None
        self.continue_row = None
        for w in (self.fav_title, self.fav_note):
            if w is not None:
                w.deleteLater()
        self.fav_title = None
        self.fav_note = None
        self.topbar.set_user_label(self.ctx.config.get("username") or "用户")

        # ---- 左栏：分类 ----
        labels = []
        if data is not None and data.classify:
            labels = [label for label, _ in data.classify]
            self.side_col = Column([ClassifyItem(label, count) for label, count in data.classify],
                                   gap=14, parent=self.side)
            self.side_col.item_activated.connect(self._on_side_activated)
            self.side_col.show()
            for c in self.side_col.cards:
                c.show()
        self.side_index = 0
        self.side_title.setVisible(bool(labels))

        # ---- 右栏：继续观看 / 收藏 ----
        specs = []
        if data is not None and data.continue_items:
            specs.append(("继续观看", [WideCard(i, self.ctx.images) for i in data.continue_items]))
            self.continue_row = len(specs) - 1
        favs = list(getattr(data, "favorites", None) or []) if data is not None else []
        if favs:
            specs.append(("收藏", [WideCard(i, self.ctx.images) for i in favs]))
        elif data is not None:
            # 收藏为空也要留出这一块：不然首页看起来「收藏没了」
            self.fav_title = SectionTitle("收藏", self.right)
            self.fav_title.show()
            self.fav_note = QLabel("还没有收藏，进影片详情页按「收藏」就会出现在这里",
                                   self.right)
            self.fav_note.setFont(T.F_normal(20))
            self.fav_note.setStyleSheet("color: %s; background: transparent;"
                                        % T.TEXT_DIM.name())
            self.fav_note.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
            self.fav_note.show()
        for title, cards in specs:
            lbl = SectionTitle(title, self.right) if title else None
            if lbl is not None:
                lbl.show()
            row = Row(cards, gap=24, parent=self.right)
            row.item_activated.connect(self._on_card)
            row.show()
            for c in row.cards:
                c.show()
            self.right_titles.append(lbl)
            self.right_rows.append(row)

        # ---- 右栏影片墙：默认加载左栏第一个媒体库 ----
        first = labels[0] if labels else "全部"
        self.grid_title.setText(first)
        self._select_side(0, focus=False)

        self.focus_area = "top"
        self._layout_children()
        self.topbar.clear_focus()
        self.browser.release_focus()
        if self.visible_ready:
            self._focus_default()

    def _side_label(self, idx):
        if self.side_col is not None and 0 <= idx < len(self.side_col.cards):
            return self.side_col.cards[idx].label
        return "全部"

    def _select_side(self, idx, focus=True):
        """选中左栏第 idx 项：影片墙按对应媒体库加载（只给 label 会拿到空列表）。"""
        label = self._side_label(idx)
        self.grid_title.setText(label)
        libs = getattr(self.data, "libraries", None) or []
        payload = None
        if 0 <= idx < len(libs):
            lib = libs[idx]
            payload = {"mdb_guid": lib.guid, "ancestor_guid": lib.guid,
                       "title": lib.title or label}
        self.browser.set_label(label, payload=payload)
        if focus:
            self._focus_side(idx)

    # ---------------- 布局 ----------------
    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self.visible_ready = True
        self._layout_children()

    def _layout_children(self):
        w, h = self.width(), self.height()
        self.topbar.setGeometry(0, 0, w, T.S(self.TOPBAR_H))
        top = T.S(self.TOPBAR_H + 16)
        vh = max(0, h - top)

        side_x = T.S(self.MARGIN_X)
        self.side.setGeometry(side_x, top, T.S(self.SIDE_W), vh)
        y = 0
        self.side_title.setGeometry(0, y, T.S(self.SIDE_W), T.S(self.TITLE_H))
        y += T.S(self.TITLE_H) + T.S(10)
        if self.side_col is not None:
            self.side_col.relayout()
            # 列比可视区高时裁到可视高度，内部自己滚动（否则焦点会走到屏幕外）
            self.side_col.set_viewport_height(max(0, vh - y - T.S(16)))
            self.side_col.setGeometry(0, y, self.side_col.width(), self.side_col.height())

        rx = T.S(self.MARGIN_X + self.SIDE_W + self.COL_GAP)
        rw = max(0, w - rx - T.S(self.MARGIN_X))
        self.right.setGeometry(rx, top, rw, vh)

        ry = 0
        for i, row in enumerate(self.right_rows):
            title = self.right_titles[i]
            if title is not None:
                title.setGeometry(0, ry + T.S(4), rw, T.S(self.TITLE_H))
                ry += T.S(self.TITLE_H) + T.S(8)
            row.setGeometry(0, ry, rw, row.height())
            row.relayout()
            ry += row.height() + T.S(self.SECTION_GAP)
        if self.fav_note is not None:
            # 空态提示跟标题同一行放，别为一句提示再占一整块高度
            self.fav_title.setGeometry(0, ry + T.S(4), T.S(96), T.S(self.TITLE_H))
            self.fav_note.setGeometry(T.S(100), ry + T.S(6), rw - T.S(100), T.S(32))
            ry += T.S(self.TITLE_H) + T.S(self.SECTION_GAP)
        # 影片墙上面挂当前分类名，切分类时跟着变
        self.grid_title.setGeometry(0, ry, rw, T.S(self.TITLE_H))
        ry += T.S(self.TITLE_H) + T.S(8)
        self.browser.setGeometry(0, ry, rw, max(T.S(self.GRID_MIN_H), vh - ry))

        if self.empty_mode:
            self.hint.setGeometry(side_x + T.S(self.SIDE_W) + T.S(self.COL_GAP), top,
                                  max(T.S(200), w - side_x - T.S(self.SIDE_W) - T.S(self.COL_GAP) - T.S(self.MARGIN_X)),
                                  vh)
        else:
            self.hint.setGeometry(0, 0, w, h)

    # ---------------- 焦点 ----------------
    def activate(self, payload=None):
        if payload == "reload":
            self.reload()
            return
        if self.visible_ready:
            self._focus_default()

    def _focus_default(self):
        """进来先落到右栏内容（继续播放 / 标签行）。"""
        if self.right_rows:
            self._focus_row(min(len(self.right_rows) - 1, self.continue_row if self.continue_row is not None else 0))
        elif self.side_col is not None:
            self._focus_side()
        else:
            self._focus_grid()

    def _clear_all_focus(self):
        self.topbar.clear_focus()
        for row in self.right_rows:
            row.clear_focus()
        if self.side_col is not None:
            self.side_col.clear_focus()
        self.browser.release_focus()

    def _focus_topbar(self):
        self._clear_all_focus()
        self.focus_area = "top"
        self.topbar.focus_index(self.top_index)

    def _focus_side(self, idx=None):
        if self.side_col is None or not self.side_col.cards:
            return
        self._clear_all_focus()
        self.focus_area = "side"
        if idx is not None:
            self.side_index = idx
        self.side_index = max(0, min(self.side_index, len(self.side_col.cards) - 1))
        self.side_col.focus_index(self.side_index)

    def _focus_row(self, idx):
        if not 0 <= idx < len(self.right_rows):
            return
        self._clear_all_focus()
        self.focus_area = "row"
        self.row_idx = idx
        row = self.right_rows[idx]
        row.focus_index(self.row_memory.get(idx, 0), viewport_width=row.width())

    def _focus_grid(self):
        self._clear_all_focus()
        self.focus_area = "grid"
        self.browser.focus_grid()

    def _remember(self):
        if self.focus_area == "row" and 0 <= self.row_idx < len(self.right_rows):
            self.row_memory[self.row_idx] = self.right_rows[self.row_idx].index
        elif self.focus_area == "top":
            self.top_index = max(0, self.topbar.index)

    def _above_grid(self):
        """影片墙往上：继续播放 → 标签行 → 分类列。"""
        if self.right_rows:
            self._focus_row(len(self.right_rows) - 1)
            return
        self._focus_side()

    def handle_key(self, action: str) -> bool:
        if action == "back":
            # 首页没有上一级：返回 = 退出应用回电视桌面
            self.request_exit.emit()
            return True
        if action == "menu":
            action = "down"

        if self.focus_area == "top":
            if action == "left":
                self.topbar.focus_index(max(0, self.topbar.index - 1))
                return True
            if action == "right":
                self.topbar.focus_index(min(len(self.topbar.buttons) - 1, self.topbar.index + 1))
                return True
            if action == "down":
                if self.right_rows:
                    self._focus_row(0)
                elif self.side_col is not None:
                    self._focus_side()
                else:
                    self._focus_grid()
                return True
            if action == "up":
                return True
            if action == "ok":
                btn = self.topbar.buttons[self.topbar.index] if self.topbar.buttons else None
                if btn:
                    btn.activate()
                return True
            return False

        if self.focus_area == "side":
            if action in ("up", "down"):
                if self.side_col is None:
                    return True
                step = -1 if action == "up" else 1
                idx = self.side_index + step
                if 0 <= idx < len(self.side_col.cards):
                    # 选到哪个媒体库，右边影片墙立刻跟着换
                    self._select_side(idx)
                elif step < 0:
                    self._focus_topbar()
                return True
            if action in ("right", "ok"):
                if action == "ok":
                    self._focus_grid()
                elif self.right_rows:
                    self._focus_row(0)
                else:
                    self._focus_grid()
                return True
            if action == "left":
                return True
            return False

        if self.focus_area == "grid":
            if action == "left":
                if self.browser.handle_key("left"):
                    return True
                self._focus_side()
                return True
            if action == "up":
                if self.browser.handle_key("up"):
                    return True
                self._above_grid()
                return True
            if action == "down":
                return self.browser.handle_key("down")
            if action == "right":
                return self.browser.handle_key("right")
            if action == "ok":
                return self.browser.handle_key("ok")
            return False

        # 右栏行（标签行 / 继续播放）
        if not (0 <= self.row_idx < len(self.right_rows)):
            return False
        row = self.right_rows[self.row_idx]
        if action == "left":
            if row.index > 0:
                row.focus_index(row.index - 1, viewport_width=row.width())
            else:
                self._remember()
                self._focus_side()
            return True
        if action == "right":
            if row.index < len(row.cards) - 1:
                row.focus_index(row.index + 1, viewport_width=row.width())
            return True
        if action == "up":
            if self.row_idx == 0:
                self._remember()
                self._focus_topbar()
            else:
                self._remember()
                self._focus_row(self.row_idx - 1)
            return True
        if action == "down":
            if self.row_idx < len(self.right_rows) - 1:
                self._remember()
                self._focus_row(self.row_idx + 1)
            else:
                self._remember()
                self._focus_grid()
            return True
        if action == "ok":
            card = row.current()
            if card:
                card.activate()
            return True
        return False

    # ---------------- 交互 ----------------
    def _on_side_activated(self, data):
        self._focus_grid()

    def _on_card(self, data):
        from core.models import Library
        # 「继续播放」行：OK 直接续播
        if (self.continue_row is not None and self.focus_area == "row"
                and self.row_idx == self.continue_row):
            self.navigate.emit("play", data)
            return
        if isinstance(data, Library):
            self.navigate.emit("library", {"mdb_guid": data.guid, "title": data.title})
            return
        if hasattr(data, "type") and hasattr(data, "guid"):
            if data.type == "Episode":
                self.navigate.emit("play", data)
            else:
                self.navigate.emit("detail", data)
            return

    def _on_top_action(self, key):
        self._remember()
        self.top_index = max(0, self.topbar.index)
        if key == "search":
            self.navigate.emit("search", None)
        elif key == "refresh":
            self.reload()
        elif key == "user":
            self.navigate.emit("account", None)
        elif key == "more":
            self.navigate.emit("more", None)
