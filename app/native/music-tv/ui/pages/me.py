"""我的：用户行 + 歌手 / 专辑 / 音乐库 横向行。

对齐 docs/images/me.png（1920x1080 设计稿）：
- 左上 MiniPlayerBar，右上「首页 / 我的」胶囊标签（我的高亮）；
- 用户行：圆形首字母头像 + 用户名 + 服务器徽标 + 「设置」「切换账号」；
- 歌手横排（圆形头像）/ 专辑横排（方形封面）/ 音乐库横排（全部歌曲、收藏、共享库）。

焦点模型：section 0=迷你播放条 1=标签 2=用户行按钮 3=歌手 4=专辑 5=音乐库；
上下跨区（记住来路）、左右行内，OK 触发；back = 回首页。
"""
from __future__ import annotations

from PyQt6.QtCore import QRect, QRectF, Qt, QTimer
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen

from ui import async_bg, theme as T
from ui.miniplayer import MiniPlayerBar
from ui.widgets import EmptyHint, Row, Spinner, draw_text
from ui.widgets_music import (GREEN, ORANGE, RED, ArtistCard, AlbumCard, LibraryTile, MusicTabs,
                              PillButton, design_px, draw_music_icon, ensure_auth, paint_avatar)
from ui.pages.base import Page


class MePage(Page):
    # ---- 设计稿坐标（1920x1080）----
    MARGIN_X = 130
    TOP_Y = 70
    TOP_H = 82
    MINI_W = 400
    TAB_W = 330
    USER_Y = 176
    AVATAR = 100
    BTN_Y = 192
    BTN_GAP = 24
    T_ARTISTS_Y = 296
    T_ALBUMS_Y = 488
    T_LIBS_Y = 880
    TITLE_H = 50
    ART_ROW_Y = 352
    ART_COLS = 5
    ART_GAP = 26
    ALB_ROW_Y = 542
    ALB_COLS = 6
    ALB_GAP = 28
    ALB_TEXT_H = 72
    LIB_ROW_Y = 934
    LIB_GAP = 30

    SEC_MINI, SEC_TABS, SEC_ACTIONS, SEC_ARTISTS, SEC_ALBUMS, SEC_LIBS = range(6)

    def __init__(self, app_ctx, parent=None):
        super().__init__(app_ctx, parent)
        self.loading = False
        self._attempts = 0
        self._touched = False
        self._up_from = {}

        self.user_name = self.ctx.config.get("username") or "用户"
        self.server_name = ""
        self.artists = []
        self.albums = []
        self.libraries = []
        self.all_total = 0
        self.fav_total = 0
        self._lib_titles = {}

        self.section = self.SEC_ARTISTS
        self.tab_index = 1
        self.buttons_index = 0
        self.artists_index = 0
        self.albums_index = 0
        self.libs_index = 0

        self.artists_row = None
        self.albums_row = None
        self.libs_row = None
        self._art_card_w = 310
        self._alb_card_w = 253

        # ---- 静态控件 ----
        self.mini = MiniPlayerBar(self.ctx, self)
        self.mini.activated.connect(self._open_player)
        self.tabs = MusicTabs("me", self)
        self.tabs.activated.connect(self._on_tab)
        self.buttons = [
            PillButton("settings", "设置", "settings", self),
            PillButton("login", "切换账号", "switch", self),
        ]
        for btn in self.buttons:
            btn.activated.connect(self._on_button)

        self.spinner = Spinner(self, 56)
        self.hint = EmptyHint("正在加载…", self)
        self.spinner.hide()
        self.hint.hide()

        self._loaded = False      # 首次进入本页才拉数据（首页冷启动时少一轮并发请求）

    # ================================================================ 数据
    def reload(self):
        if self.loading:
            return
        self._loaded = False
        self._attempts = 0
        self.loading = True
        self.hint.setText("正在加载…")
        if not self.artists and not self.albums:
            self.hint.show()
        self.spinner.show()
        self._layout_loading()
        async_bg.run_bg(self._load_work, self._on_data, self._on_error)

    def _load_work(self):
        """后台线程：登录兜底 + 用户/服务器/歌手/专辑/音乐库。"""
        ensure_auth(self.ctx)
        provider = self.ctx.provider
        user = None
        server = None
        try:
            user = provider.user()
        except Exception:
            user = None
        try:
            server = provider.server_info()
        except Exception:
            server = None
        artists = provider.artists(1, 20).items
        albums = provider.albums(1, 20).items
        libraries = provider.libraries()
        all_total = 0
        fav_total = 0
        try:
            all_total = int(provider.all_tracks(1, 1).total or 0)
        except Exception:
            pass
        try:
            fav_total = int(provider.favorites(1, 1).total or 0)
        except Exception:
            pass
        return {"user": user, "server": server, "artists": artists, "albums": albums,
                "libraries": libraries, "all_total": all_total, "fav_total": fav_total}

    def _on_data(self, data):
        self._attempts = 0
        self.loading = False
        self.spinner.hide()
        data = data or {}
        user = data.get("user")
        server = data.get("server")
        if user is not None and getattr(user, "name", ""):
            self.user_name = user.name
        if server is not None and getattr(server, "name", ""):
            self.server_name = server.name
        self.artists = list(data.get("artists") or [])
        self.albums = list(data.get("albums") or [])
        self.libraries = list(data.get("libraries") or [])
        self.all_total = int(data.get("all_total") or 0)
        self.fav_total = int(data.get("fav_total") or 0)
        self._lib_titles = {lib.guid: self._lib_name(lib) for lib in self.libraries}
        self._loaded = True

        if not self.artists and not self.albums:
            self.hint.setText("暂无内容，检查服务器或登录状态")
            self.hint.show()
            self.section = self.SEC_TABS
            self._sync_focus()
            self.update()
            return
        self.hint.hide()
        self._build_rows()
        # 数据到达后把焦点从标签挪到内容（除非用户已经自己按过键）
        if not self._touched and self.section in (self.SEC_TABS, self.SEC_MINI):
            self.section = self.SEC_ARTISTS
        self._layout()
        self._sync_focus()
        self.update()

    def _on_error(self, err):
        self.loading = False
        self.spinner.hide()
        self._attempts += 1
        if self._attempts <= 3:
            self.loading = True
            self.hint.setText("加载失败，正在重试…")
            self.hint.show()
            self.spinner.show()
            # 退避重试，避开服务端瞬时抖动
            QTimer.singleShot(1500 * self._attempts, lambda: async_bg.run_bg(
                self._load_work, self._on_data, self._on_error))
            return
        self.hint.setText("加载失败：%s" % err)
        self.hint.show()
        self.section = self.SEC_TABS
        self._sync_focus()

    def _build_rows(self):
        inner = self._inner_width()
        art_w = max(140, int((inner - self.ART_GAP * (self.ART_COLS - 1)) / self.ART_COLS))
        alb_w = max(120, int((inner - self.ALB_GAP * (self.ALB_COLS - 1)) / self.ALB_COLS))
        self._art_card_w, self._alb_card_w = art_w, alb_w

        self._replace_row("artists_row",
                          [ArtistCard(a, self.ctx.images, art_w) for a in self.artists],
                          self.ART_GAP)
        self._replace_row("albums_row",
                          [AlbumCard(a, self.ctx.images, alb_w) for a in self.albums],
                          self.ALB_GAP)
        tiles = [
            LibraryTile("all", "全部歌曲",
                        ("共 %d 首" % self.all_total) if self.all_total else "全部曲目",
                        "bars", ORANGE),
            LibraryTile("favorites", "收藏",
                        ("共 %d 首" % self.fav_total) if self.fav_total else "我喜欢的音乐",
                        "heart", RED),
        ]
        for lib in self.libraries:
            tiles.append(LibraryTile("lib:%s" % lib.guid, self._lib_name(lib), "共享音乐库",
                                     "folder", GREEN))
        self._replace_row("libs_row", tiles, self.LIB_GAP)

        self.artists_index = min(self.artists_index, max(0, len(self.artists) - 1))
        self.albums_index = min(self.albums_index, max(0, len(self.albums) - 1))
        self.libs_index = min(self.libs_index, max(0, len(tiles) - 1))

    def _replace_row(self, attr: str, cards, gap: int):
        old = getattr(self, attr, None)
        if old is not None:
            old.hide()
            old.deleteLater()
        row = Row(cards, gap=gap, parent=self)
        row.item_activated.connect(self._on_item)
        for card in row.cards:
            card.show()
        row.show()
        setattr(self, attr, row)

    @staticmethod
    def _lib_name(lib) -> str:
        name = (getattr(lib, "name", "") or "").strip()
        if name:
            return name
        path = (getattr(lib, "path", "") or "").rstrip("/")
        return path.rsplit("/", 1)[-1] if path else "音乐库"

    def _inner_width(self) -> float:
        """内容区宽度（设计稿像素）。"""
        inner = design_px(self.width()) - self.MARGIN_X * 2
        return inner if inner > 0 else 1660.0

    # ================================================================ 布局
    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._layout()

    def on_screen_resized(self):
        self._layout()

    def _layout(self):
        w, h = self.width(), self.height()
        m = T.S(self.MARGIN_X)
        inner = max(0, w - m * 2)

        self.mini.setGeometry(m, T.S(self.TOP_Y), T.S(self.MINI_W), T.S(self.TOP_H))
        self.tabs.setGeometry(w - m - T.S(self.TAB_W), T.S(self.TOP_Y),
                              T.S(self.TAB_W), T.S(self.TOP_H))

        # 用户行右侧两个胶囊按钮（右对齐）
        x = w - m
        for btn in reversed(self.buttons):
            x -= btn.width()
            btn.move(int(x), T.S(self.BTN_Y))
            x -= T.S(self.BTN_GAP)

        # 三行内容（卡片宽度随屏宽重算）
        inner_design = self._inner_width()
        art_w = max(140, int((inner_design - self.ART_GAP * (self.ART_COLS - 1)) / self.ART_COLS))
        alb_w = max(120, int((inner_design - self.ALB_GAP * (self.ALB_COLS - 1)) / self.ALB_COLS))
        if art_w != self._art_card_w:
            self._art_card_w = art_w
            self._resize_cards(self.artists_row, "set_card_width", art_w)
        if alb_w != self._alb_card_w:
            self._alb_card_w = alb_w
            self._resize_cards(self.albums_row, "set_card_width", alb_w)

        if self.artists_row is not None:
            self.artists_row.setGeometry(m, T.S(self.ART_ROW_Y), inner, T.S(112))
            self.artists_row.relayout()
        if self.albums_row is not None:
            self.albums_row.setGeometry(m, T.S(self.ALB_ROW_Y), inner,
                                        T.S(alb_w + self.ALB_TEXT_H))
            self.albums_row.relayout()
        if self.libs_row is not None:
            self.libs_row.setGeometry(m, T.S(self.LIB_ROW_Y), inner, T.S(122))
            self.libs_row.relayout()
        self._layout_loading()
        self._sync_focus()      # 尺寸变化后让行内焦点/滚动落在正确位置

    def _resize_cards(self, row, method: str, width: int):
        if row is None:
            return
        for card in row.cards:
            fn = getattr(card, method, None)
            if callable(fn):
                fn(width)
        row.relayout()

    def _layout_loading(self):
        w = self.width()
        m = T.S(self.MARGIN_X)
        inner = max(0, w - m * 2)
        self.spinner.setGeometry(int(w / 2 - self.spinner.width() / 2), T.S(620),
                                 self.spinner.width(), self.spinner.height())
        self.hint.setGeometry(m, T.S(self.ART_ROW_Y), inner, T.S(704))

    # ================================================================ 焦点
    def _sync_focus(self):
        self.mini.set_focused(self.section == self.SEC_MINI)
        self.tabs.set_focused(self.section == self.SEC_TABS)
        self.tabs.focus_index(self.tab_index)
        for i, btn in enumerate(self.buttons):
            btn.set_focused(self.section == self.SEC_ACTIONS and i == self.buttons_index)
        self._sync_row(self.artists_row, self.SEC_ARTISTS, self.artists_index)
        self._sync_row(self.albums_row, self.SEC_ALBUMS, self.albums_index)
        self._sync_row(self.libs_row, self.SEC_LIBS, self.libs_index)

    def _sync_row(self, row, sec: int, idx: int):
        if row is None or not row.cards:
            return
        if self.section == sec:
            row.focus_index(min(idx, len(row.cards) - 1), viewport_width=row.width())
        else:
            for card in row.cards:
                card.set_focused(False)

    def _row_cards(self, sec: int):
        if sec == self.SEC_ARTISTS:
            return self.artists_row.cards if self.artists_row is not None else []
        if sec == self.SEC_ALBUMS:
            return self.albums_row.cards if self.albums_row is not None else []
        if sec == self.SEC_LIBS:
            return self.libs_row.cards if self.libs_row is not None else []
        return []

    def _row_index(self, sec: int, delta: int):
        cards = self._row_cards(sec)
        if not cards:
            return
        if sec == self.SEC_ARTISTS:
            self.artists_index = max(0, min(len(cards) - 1, self.artists_index + delta))
        elif sec == self.SEC_ALBUMS:
            self.albums_index = max(0, min(len(cards) - 1, self.albums_index + delta))
        else:
            self.libs_index = max(0, min(len(cards) - 1, self.libs_index + delta))
        self._sync_focus()

    # ================================================================ 按键
    def handle_key(self, action: str) -> bool:
        self._touched = True
        if action == "back":
            self.navigate.emit("back", None)
            return True
        if action == "play_pause":
            try:
                self.ctx.playback.toggle_pause()
            except Exception:
                pass
            return True

        sec = self.section
        if sec == self.SEC_MINI:
            if action in ("left", "right"):
                self.section = self.SEC_TABS
                self.tab_index = 1
                self._sync_focus()
                return True
            if action == "down":
                self._up_from[self.SEC_ARTISTS] = self.SEC_MINI
                self.section = self.SEC_ARTISTS
                self._sync_focus()
                return True
            if action == "ok":
                self.mini.activate()
                return True
            return action == "up"

        if sec == self.SEC_TABS:
            if action == "left":
                self.tab_index = max(0, self.tab_index - 1)
                self._sync_focus()
                return True
            if action == "right":
                self.tab_index = min(1, self.tab_index + 1)
                self._sync_focus()
                return True
            if action == "up":
                self.section = self.SEC_MINI
                self._sync_focus()
                return True
            if action == "down":
                self.section = self.SEC_ACTIONS
                self.buttons_index = 0
                self._sync_focus()
                return True
            if action == "ok":
                self.tabs.activate()
                return True
            return False

        if sec == self.SEC_ACTIONS:
            if action == "left":
                self.buttons_index = max(0, self.buttons_index - 1)
                self._sync_focus()
                return True
            if action == "right":
                self.buttons_index = min(len(self.buttons) - 1, self.buttons_index + 1)
                self._sync_focus()
                return True
            if action == "up":
                self.section = self.SEC_TABS
                self._sync_focus()
                return True
            if action == "down":
                self._up_from[self.SEC_ARTISTS] = self.SEC_ACTIONS
                self.section = self.SEC_ARTISTS
                self._sync_focus()
                return True
            if action == "ok":
                if self.buttons:
                    self.buttons[self.buttons_index].activate()
                return True
            return False

        if sec in (self.SEC_ARTISTS, self.SEC_ALBUMS, self.SEC_LIBS):
            if action == "left":
                self._row_index(sec, -1)
                return True
            if action == "right":
                self._row_index(sec, 1)
                return True
            if action == "up":
                if sec == self.SEC_ARTISTS:
                    self.section = self._up_from.get(self.SEC_ARTISTS, self.SEC_ACTIONS)
                elif sec == self.SEC_ALBUMS:
                    self.section = self.SEC_ARTISTS
                else:
                    self.section = self.SEC_ALBUMS
                self._sync_focus()
                return True
            if action == "down":
                if sec == self.SEC_ARTISTS:
                    self.section = self.SEC_ALBUMS
                elif sec == self.SEC_ALBUMS:
                    self.section = self.SEC_LIBS
                self._sync_focus()
                return True
            if action == "ok":
                cards = self._row_cards(sec)
                if cards:
                    idx = {self.SEC_ARTISTS: self.artists_index, self.SEC_ALBUMS: self.albums_index,
                           self.SEC_LIBS: self.libs_index}[sec]
                    cards[min(idx, len(cards) - 1)].activate()
                return True
            return False
        return False

    def activate(self, payload=None):
        if payload == "reload":
            self.reload()
            return
        self.tabs.set_active("me")
        if not self._loaded and not self.loading:
            self.reload()
            return
        if self.section in (self.SEC_ARTISTS, self.SEC_ALBUMS, self.SEC_LIBS):
            if not self._row_cards(self.section):
                self.section = self.SEC_TABS
        self._sync_focus()

    # ================================================================ 交互
    def _open_player(self):
        self.navigate.emit("player", None)

    def _on_tab(self, name: str):
        if name == "home":
            # 我的页压在首页之上，返回即回首页（栈空时 MainWindow 会兜底回首页）
            self.navigate.emit("back", None)

    def _on_button(self, key: str):
        if key == "settings":
            self.navigate.emit("settings", None)
        elif key == "login":
            self.navigate.emit("login", None)

    def _on_item(self, data):
        from core.models import Album, Artist
        if isinstance(data, Artist):
            self.navigate.emit("artist", {"guid": data.guid, "name": data.name})
            return
        if isinstance(data, Album):
            self.navigate.emit("album", {"guid": data.guid, "name": data.name})
            return
        if isinstance(data, str):
            if data == "all":
                self.navigate.emit("list", {"kind": "all", "title": "全部歌曲"})
            elif data == "favorites":
                self.navigate.emit("list", {"kind": "favorites", "title": "收藏"})
            elif data.startswith("lib:"):
                guid = data[4:]
                title = self._lib_titles.get(guid) or "音乐库"
                # 共享库按「全部歌曲」口径打开（list 页只认 kind=all）
                self.navigate.emit("list", {"kind": "all", "title": title, "library_guid": guid})

    # ================================================================ 绘制
    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.fillRect(self.rect(), T.BG)
        self._paint_user(p)
        m = T.S(self.MARGIN_X)
        inner = max(0, self.width() - m * 2)
        if not (self.artists or self.albums or self.libraries):
            p.end()       # 加载中/失败：只画用户行，正文交给 Spinner / EmptyHint
            return
        for text, y in (("歌手", self.T_ARTISTS_Y), ("专辑", self.T_ALBUMS_Y),
                        ("音乐库", self.T_LIBS_Y)):
            draw_text(p, QRect(m, T.S(y), inner, T.S(self.TITLE_H)), text,
                      T.F(38, QFont.Weight.DemiBold), T.TEXT)
        p.end()

    def _paint_user(self, p: QPainter):
        m = T.S(self.MARGIN_X)
        d = T.S(self.AVATAR)
        paint_avatar(p, QRect(m, T.S(self.USER_Y), d, d), self.user_name)
        name_x = m + d + T.S(24)
        name_w = max(T.S(200), self.width() - name_x - T.S(560))
        draw_text(p, QRect(name_x, T.S(self.USER_Y + 2), name_w, T.S(52)), self.user_name,
                  T.F(40, QFont.Weight.DemiBold), T.TEXT)
        # 服务器徽标：服务器名 + 音乐
        badge_text = ("%s 音乐" % self.server_name) if self.server_name else "飞牛音乐"
        fm = QFontMetrics(T.F_normal(21))
        bw = fm.horizontalAdvance(badge_text) + T.S(86)
        badge = QRect(name_x, T.S(self.USER_Y + 62), bw, T.S(40))
        p.setBrush(QColor("#15181d"))
        p.setPen(QPen(QColor("#2a2d33"), max(1.0, T.raw(1.2))))
        p.drawRoundedRect(QRectF(badge).adjusted(0.5, 0.5, -0.5, -0.5),
                          badge.height() / 2.0, badge.height() / 2.0)
        draw_music_icon(p, "server",
                        QRect(badge.left() + T.S(16), badge.center().y() - T.S(10),
                              T.S(20), T.S(20)), T.TEXT_DIM, max(1.5, T.raw(2.0)))
        draw_text(p, QRect(badge.left() + T.S(46), badge.top(), badge.width() - T.S(56),
                           badge.height()), badge_text, T.F_normal(21), T.TEXT_DIM)
