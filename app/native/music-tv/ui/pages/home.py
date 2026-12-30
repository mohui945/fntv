"""首页：听点什么（随机漫游 / 收藏）+ 歌单网格。

布局对齐 docs/images/hub.png（1920x1080 设计稿，4K 下按 T.S() 等比放大）：
- 左上 MiniPlayerBar，右上「首页 / 我的」胶囊标签；
- 「听点什么」两张宽卡：随机漫游（绿，三张封面扇形）/ 收藏（红，一张封面）；
- 下方歌单网格（横向滚动，一屏 5 列）。

焦点模型：section 0=迷你播放条 1=标签 2=听点什么 3=歌单网格；
上下跨区、左右行内，OK 触发；back = 退出应用。
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor

from PyQt6.QtCore import QRect, Qt, QTimer
from PyQt6.QtGui import QColor, QFont, QPainter

from ui import async_bg, theme as T
from ui.miniplayer import MiniPlayerBar
from ui.widgets import EmptyHint, Row, Spinner, draw_text
from ui.widgets_music import HeroCard, MusicTabs, PlaylistCard, design_px, ensure_auth
from ui.pages.base import Page


class HomePage(Page):
    # ---- 设计稿坐标（1920x1080）----
    MARGIN_X = 130
    TOP_Y = 70
    TOP_H = 82
    MINI_W = 400
    TAB_W = 330
    TITLE_Y = 196
    TITLE_H = 66
    HERO_Y = 312
    HERO_H = 290
    HERO_GAP = 36
    GRID_Y = 646
    GRID_COLS = 5
    GRID_GAP = 32
    GRID_TEXT_H = 78

    SEC_MINI, SEC_TABS, SEC_HERO, SEC_GRID = 0, 1, 2, 3

    def __init__(self, app_ctx, parent=None):
        super().__init__(app_ctx, parent)
        self.playlists = []
        self.loading = False
        self._attempts = 0
        self._up_from = {}

        self.section = self.SEC_HERO
        self.hero_index = 0
        self.tab_index = 0
        self.grid_index = 0

        self.grid_row = None
        self._grid_card_w = 306

        # ---- 静态控件 ----
        self.mini = MiniPlayerBar(self.ctx, self)
        self.mini.activated.connect(self._open_player)
        self.tabs = MusicTabs("home", self)
        self.tabs.activated.connect(self._on_tab)

        self.hero_cards = [
            HeroCard("roam", "随机漫游", self.ctx.images, self),
            HeroCard("favorites", "收藏", self.ctx.images, self),
        ]
        for card in self.hero_cards:
            card.activated.connect(self._on_hero)

        self.spinner = Spinner(self, 56)
        self.hint = EmptyHint("正在加载歌单…", self)
        self.spinner.hide()
        self.hint.hide()

        self.reload()

    # ================================================================ 数据
    def reload(self):
        if self.loading:
            return
        self._attempts = 0
        self._load_started = time.monotonic()
        self.loading = True
        self.hint.setText("正在加载歌单…")
        if not self.playlists:
            self.hint.show()
        self.spinner.show()
        self._layout_loading()
        async_bg.run_bg(self._load_work, self._on_data, self._on_error)

    def _load_work(self):
        """后台线程：登录兜底 + 并发射出歌单/收藏封面。"""
        ensure_auth(self.ctx)
        provider = self.ctx.provider

        def _fav_cover():
            try:
                for track in provider.favorites(1, 3).items:
                    if track.cover_id:
                        return track.cover_id
            except Exception:
                pass
            return None

        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="home-load") as pool:
            f_playlists = pool.submit(provider.playlists)
            f_fav = pool.submit(_fav_cover)
            playlists = f_playlists.result()
            fav_cover = f_fav.result()
        return playlists, fav_cover

    def _on_data(self, result):
        self._attempts = 0
        self.loading = False
        self.spinner.hide()
        playlists, fav_cover = result if result else ([], None)
        self.playlists = list(playlists or [])

        # 听点什么大卡封面：随机漫游用前三张歌单封面；服务端歌单为空或没有
        # 封面时用本地每日推荐/曲库封面兜底，避免「有时三张、有时空白」。
        roam_covers = [p.cover_id for p in self.playlists if p.cover_id][:3]
        if len(roam_covers) < 3:
            extra = self.ctx.provider.hero_cover_ids(3)
            roam_covers = (roam_covers + [c for c in extra
                                         if c and c not in roam_covers])[:3]
        self.hero_cards[0].set_cover_ids(roam_covers)
        fav_ids = [fav_cover] if fav_cover else roam_covers[:1]
        self.hero_cards[1].set_cover_ids(fav_ids)
        if not getattr(self, "_first_data_logged", False):
            self._first_data_logged = True
            started = getattr(self, "_load_started", 0.0)
            if started:
                print("[home] 首次数据就绪：%d 个歌单，%.2fs"
                      % (len(self.playlists), time.monotonic() - started), flush=True)

        if not self.playlists:
            self.hint.setText("暂无歌单，按返回键退出")
            self.hint.show()
            self._sync_focus()
            return
        self.hint.hide()
        self._rebuild_grid()
        self._layout()
        self._sync_focus()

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
        self._sync_focus()

    def _rebuild_grid(self):
        if self.grid_row is not None:
            self.grid_row.deleteLater()
            self.grid_row = None
        self._grid_card_w = self._grid_card_width()
        cards = [PlaylistCard(p, self.ctx.images, self._grid_card_w) for p in self.playlists]
        self.grid_row = Row(cards, gap=self.GRID_GAP, parent=self)
        self.grid_row.item_activated.connect(self._on_playlist)
        for card in self.grid_row.cards:
            card.show()
        self.grid_row.show()
        self.grid_index = 0
        self.grid_row.focus_index(0, animate=False)

    def _grid_card_width(self) -> int:
        """返回设计稿像素宽度（卡片内部再走 T.S()）。"""
        inner = design_px(self.width()) - self.MARGIN_X * 2
        if inner <= 0:
            inner = 1660.0
        return max(120, int((inner - self.GRID_GAP * (self.GRID_COLS - 1)) / self.GRID_COLS))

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

        hero_w = max(0, (inner - T.S(self.HERO_GAP)) // 2)
        for i, card in enumerate(self.hero_cards):
            card.setGeometry(m + i * (hero_w + T.S(self.HERO_GAP)), T.S(self.HERO_Y),
                             hero_w, T.S(self.HERO_H))

        card_w = self._grid_card_width()
        if self.grid_row is not None:
            if card_w != self._grid_card_w:
                self._grid_card_w = card_w
                for card in self.grid_row.cards:
                    card.set_card_width(card_w)
            self.grid_row.setGeometry(m, T.S(self.GRID_Y), inner,
                                      T.S(card_w + self.GRID_TEXT_H))
            self.grid_row.relayout()
            # 只有焦点在网格时才动焦点/滚动，避免 resize 时把焦点抢回网格
            if self.section == self.SEC_GRID:
                self.grid_row.focus_index(self.grid_index, animate=False, viewport_width=inner)
        self._layout_loading()

    def _layout_loading(self):
        w = self.width()
        inner = max(0, w - T.S(self.MARGIN_X) * 2)
        grid_h = T.S(self._grid_card_w + self.GRID_TEXT_H)
        self.spinner.setGeometry(int(w / 2 - self.spinner.width() / 2),
                                 T.S(self.GRID_Y) + int(grid_h / 2 - self.spinner.height() / 2),
                                 self.spinner.width(), self.spinner.height())
        self.hint.setGeometry(T.S(self.MARGIN_X), T.S(self.GRID_Y), inner, grid_h)

    # ================================================================ 焦点
    def _sync_focus(self):
        self.mini.set_focused(self.section == self.SEC_MINI)
        self.tabs.set_focused(self.section == self.SEC_TABS)
        self.tabs.focus_index(self.tab_index)
        for i, card in enumerate(self.hero_cards):
            card.set_focused(self.section == self.SEC_HERO and i == self.hero_index)
        if self.grid_row is not None:
            if self.section == self.SEC_GRID and self.grid_row.cards:
                self.grid_row.focus_index(self.grid_index, viewport_width=self.grid_row.width())
            else:
                for card in self.grid_row.cards:
                    card.set_focused(False)

    def _focus_grid(self):
        if self.grid_row is None or not self.grid_row.cards:
            return False
        self.section = self.SEC_GRID
        self.grid_index = max(0, min(len(self.grid_row.cards) - 1, self.grid_index))
        self._sync_focus()
        return True

    # ================================================================ 按键
    def handle_key(self, action: str) -> bool:
        if action == "back":
            self.request_exit.emit()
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
                self._up_from[self.SEC_TABS] = self.SEC_MINI
                self.section = self.SEC_TABS
                self.tab_index = 0
                self._sync_focus()
                return True
            if action == "down":
                self._up_from[self.SEC_HERO] = self.SEC_MINI
                self.section = self.SEC_HERO
                self.hero_index = 0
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
                self._up_from[self.SEC_HERO] = self.SEC_TABS
                self.section = self.SEC_HERO
                self.hero_index = 0
                self._sync_focus()
                return True
            if action == "ok":
                self.tabs.activate()
                return True
            return False

        if sec == self.SEC_HERO:
            if action == "left":
                self.hero_index = max(0, self.hero_index - 1)
                self._sync_focus()
                return True
            if action == "right":
                self.hero_index = min(len(self.hero_cards) - 1, self.hero_index + 1)
                self._sync_focus()
                return True
            if action == "up":
                self.section = self._up_from.get(self.SEC_HERO, self.SEC_TABS)
                self._sync_focus()
                return True
            if action == "down":
                if not self._focus_grid():
                    return True
                return True
            if action == "ok":
                self.hero_cards[self.hero_index].activate()
                return True
            return False

        # 歌单网格
        if action == "left":
            self.grid_index = max(0, self.grid_index - 1)
            self._sync_focus()
            return True
        if action == "right":
            total = len(self.grid_row.cards) if self.grid_row is not None else 0
            self.grid_index = min(max(0, total - 1), self.grid_index + 1)
            self._sync_focus()
            return True
        if action == "up":
            self.section = self.SEC_HERO
            self._sync_focus()
            return True
        if action == "ok":
            if self.grid_row is not None and self.grid_row.cards:
                self.grid_row.cards[self.grid_index].activate()
            return True
        return action == "down"

    def activate(self, payload=None):
        if payload == "reload":
            self.reload()
            return
        if self.section == self.SEC_GRID and not (self.grid_row and self.grid_row.cards):
            self.section = self.SEC_HERO
        self._sync_focus()

    # ================================================================ 交互
    def _open_player(self):
        self.navigate.emit("player", None)

    def _on_tab(self, name: str):
        if name == "me":
            self.navigate.emit("me", None)

    def _on_hero(self, kind):
        if kind == "roam":
            try:
                self.ctx.playback.start_roam()
            except Exception:
                pass
            self.navigate.emit("player", None)
        elif kind == "favorites":
            self.navigate.emit("list", {"kind": "favorites", "title": "收藏"})

    def _on_playlist(self, playlist):
        if playlist is None:
            return
        self.navigate.emit("list", {"kind": "playlist", "guid": playlist.guid,
                                    "title": playlist.name})

    # ================================================================ 绘制
    def paintEvent(self, ev):
        p = QPainter(self)
        p.fillRect(self.rect(), T.BG)
        m = T.S(self.MARGIN_X)
        inner = max(0, self.width() - m * 2)
        draw_text(p, QRect(m, T.S(self.TITLE_Y), inner, T.S(self.TITLE_H)), "听点什么",
                  T.F(52, QFont.Weight.DemiBold), T.TEXT)
        # 底部操作提示（遥控器）：让「怎么退出」一眼可见
        hint = "方向键 移动    OK 进入    返回 退出应用"
        p.setPen(QColor("#5b6069"))
        p.setFont(T.F(18))
        p.drawText(QRect(m, self.height() - T.S(56), inner, T.S(30)),
                   Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, hint)
        p.end()
