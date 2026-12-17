"""歌手页。

payload（由我的页/搜索页传入）：
    {"guid": str, "name": str}
      provider.artist(guid) 取封面与统计，provider.artist_tracks(guid, page, 50) 分页取歌，
      provider.artist_albums(guid, 1, 50) 取专辑。

布局：头部（封面 + 「歌手」标签 + 名字 + N 首歌曲 · M 张专辑 + 歌曲/专辑标签页 + 播放全部），
      标签页「歌曲」下是可滚动歌曲表格，「专辑」下是专辑横排卡片（OK 进专辑页）。
不带 payload 进入（--page artist 自检）时取曲库第一位歌手作为演示数据。
"""
from __future__ import annotations

from PyQt6.QtCore import QRect, QRectF, Qt, QTimer
from PyQt6.QtGui import QColor, QPainter

from core.models import TrackSource
from ui import theme as T
from ui.async_bg import run_bg
from ui.images import rounded_pixmap
from ui.pages.base import Page
from ui.tracklist import HEADER_H, TrackHeader, TrackListView
from ui.widgets import EmptyHint, Focusable, Row, Spinner, draw_text


class AlbumStripCard(Focusable):
    """专辑横排卡：左侧方形封面 + 专辑名 + 年月 · 首数（参考 docs/images/album.png）。"""

    W = 594
    H = 168

    def __init__(self, ctx, album, parent=None):
        super().__init__(album, parent)
        self.ctx = ctx
        self._pm = None
        self._url = ""
        self.setFixedSize(T.S(self.W), T.S(self.H))
        self._load()

    def _load(self):
        cover = getattr(self.data, "cover_id", None)
        if not cover:
            return
        url = self.ctx.provider.cover_url(cover, max(300, int(300 * T.scale())))
        self._url = url
        pm = self.ctx.images.get(url, self._on_pm)
        if pm is not None:
            self._pm = pm

    def _on_pm(self, url, pm):
        if url != self._url:
            return
        self._pm = pm
        self.update()

    def paint_content(self, p: QPainter):
        w, h = self.width(), self.height()
        p.setBrush(T.CARD_BG_FOCUS if self.is_focused() else T.CARD_BG)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(0, 0, w, h), T.S(12), T.S(12))
        size = T.S(120)
        x = T.S(24)
        y = (h - size) // 2
        cover_rect = QRect(x, y, size, size)
        if self._pm is not None and not self._pm.isNull():
            p.drawPixmap(cover_rect, rounded_pixmap(self._pm, size, size, T.S(8)))
        else:
            p.setBrush(QColor("#2a2d34"))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(cover_rect, T.S(8), T.S(8))
        album = self.data
        tx = x + size + T.S(24)
        tw = w - tx - T.S(20)
        draw_text(p, QRect(tx, T.S(38), tw, T.S(40)), album.name, T.F_medium(27), T.TEXT)
        parts = []
        if album.release_date:
            parts.append(str(album.release_date)[:10])
        parts.append("%d 首" % (album.track_count or 0))
        draw_text(p, QRect(tx, T.S(84), tw, T.S(32)), " · ".join(parts),
                  T.F_normal(21), T.TEXT_DIM)

    def ring_radius(self) -> int:
        return T.S(12)


class ArtistPage(Page):
    EMPTY_TEXT = "这位歌手还没有歌曲"

    def __init__(self, app_ctx, parent=None):
        super().__init__(app_ctx, parent)
        self.header = TrackHeader(app_ctx, self)
        self.view = TrackListView(app_ctx, self)
        self.album_row = Row([], gap=24, parent=self)   # Row 内部会做 T.S() 缩放
        self.spinner = Spinner(self)
        self.empty = EmptyHint(self.EMPTY_TEXT, self)
        self.spinner.hide()
        self.empty.hide()
        self.header.back_clicked.connect(self._go_back)
        self.header.play_all_clicked.connect(self._play_all)
        self.header.tab_changed.connect(self._on_tab)
        self.view.play_requested.connect(self._play_index)
        self.view.favorite_requested.connect(self._toggle_favorite)
        self.view.need_more.connect(self._load_more)
        self.album_row.item_activated.connect(self._open_album)
        self.guid = ""
        self.name = ""
        self.artist = None
        self.tracks = []
        self.albums = []
        self.tab = 0                 # 0=歌曲 1=专辑
        self.page_no = 0
        self.zone = "header"         # header | body(歌曲) | albums(专辑)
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

    # ---------- 生命周期 ----------
    def activate(self, payload=None):
        payload = payload or {}
        guid = payload.get("guid") or ""
        name = payload.get("name") or ""
        same = self._loaded and guid == self.guid and name == self.name
        self.guid = guid
        self.name = name
        self._layout()
        if same:
            self._on_track_changed(self._current_track())
            return
        self.tab = 0
        self._reset()
        self._load(1)

    def deactivate(self):
        self.view.set_focused(False)
        self._clear_album_focus()

    # ---------- 解析 ----------
    def _resolved_guid(self) -> str:
        if self.artist is not None and self.artist.guid:
            return self.artist.guid
        return self.guid

    # ---------- 数据 ----------
    def _reset(self):
        self._gen += 1
        self.artist = None
        self.tracks = []
        self.albums = []
        self.page_no = 0
        self._loaded = False
        self._retry = 0
        self._loading = False
        self._loading_more = False
        self.view.set_tracks([])
        self.view.set_has_next(False)
        self.view.set_loading(False)
        self.view.set_focused(False)
        self._set_albums([])
        self.zone = "header"
        self.header.clear_focus()
        self.header.focus_last()
        self.empty.hide()
        self.spinner.show()
        self.spinner.raise_()
        self._apply_tab_visibility()
        self._layout()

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

    def _fetch(self, page_no):
        """后台线程：取歌手信息、一页歌曲、第一页专辑。"""
        p = self.ctx.provider
        guid = self.guid
        if not guid:                          # 自检兜底：没有 guid 时取第一位歌手
            first = p.artists(1, 1)
            if first.items:
                guid = first.items[0].guid
        artist = p.artist(guid)
        page = p.artist_tracks(guid, page_no, 50)
        albums = p.artist_albums(guid, 1, 50) if page_no == 1 else None
        return artist, page, albums

    def _on_loaded(self, gen, page_no, result):
        if gen != self._gen:
            return
        artist, page, albums = result
        self._loading = False
        self._loading_more = False
        self.spinner.hide()
        self.view.set_loading(False)
        if page_no <= 1:
            self.artist = artist
            self.tracks = list(page.items)
            self.view.set_tracks(self.tracks)
            self._set_albums(albums.items if albums is not None else [])
            self._apply_header()
        else:
            self.tracks.extend(page.items)
            self.view.append_tracks(page.items)
        self.page_no = max(self.page_no, page.page)
        self.view.set_has_next(bool(page.has_next))
        self._loaded = True
        self._retry = 0
        self._refresh_empty()
        self._on_track_changed(self._current_track())
        self._layout()

    def _on_error(self, gen, err):
        if gen != self._gen:
            return
        self._loading = False
        self._loading_more = False
        self.view.set_loading(False)
        self.spinner.hide()
        print("[artist] 加载失败:", err, flush=True)
        if not self.tracks and not self.albums:
            # 首屏失败：显示名字与类型，焦点放到返回键
            self.header.set_data(cover_id=None, type_label="歌手",
                                 title=self.name or "歌手", meta="加载失败，返回后重试",
                                 tabs=None, show_play_all=False)
            self.header.clear_focus()
            self.header.focus_index(0)
        if not self.tracks and not self.albums and self._retry < 3:
            self._retry += 1
            self.empty.setText("加载失败，正在重试…")
            self.empty.show()
            self.empty.raise_()
            QTimer.singleShot(1500, self._retry_load)
            return
        if not self.tracks and not self.albums:
            self.empty.setText("加载失败，请检查网络后重试")
            self.empty.show()
            self.empty.raise_()
            return
        self._refresh_empty()

    def _retry_load(self):
        if not self._loaded and not self._loading:
            self._load(1)

    def _load_more(self):
        if self._loading_more or not self.view.has_next:
            return
        self._load(self.page_no + 1)

    # ---------- 头部 / 专辑卡 ----------
    def _apply_header(self):
        artist = self.artist
        name = self.name or (artist.name if artist else "歌手")
        if artist is not None:
            meta = "%d 首歌曲 · %d 张专辑" % (artist.track_count, artist.album_count)
            cover_id = artist.cover_id
        else:
            meta = "%d 首歌曲 · %d 张专辑" % (len(self.tracks), len(self.albums))
            cover_id = self.tracks[0].cover_id if self.tracks else None
        self.header.set_data(cover_id=cover_id, type_label="歌手", title=name,
                            meta=meta, tabs=["歌曲", "专辑"], show_play_all=True,
                            fallback_text="歌手")
        self.header.set_active_tab(self.tab)

    def _set_albums(self, albums):
        self.albums = list(albums or [])
        for card in list(self.album_row.cards):
            card.setParent(None)
            card.deleteLater()
        self.album_row.cards = []
        self.album_row._base = []
        self.album_row.index = 0
        self.album_row.offset = 0.0
        for album in self.albums:
            self.album_row.add(AlbumStripCard(self.ctx, album))
        self.album_row.relayout()
        self.album_row.setVisible(self.tab == 1)

    def _clear_album_focus(self):
        for card in self.album_row.cards:
            card.set_focused(False)

    def _refresh_empty(self):
        empty = not self.tracks if self.tab == 0 else not self.albums
        if empty and not self.spinner.isVisible():
            self.empty.setText(self.EMPTY_TEXT if self.tab == 0 else "这位歌手还没有专辑")
            self.empty.show()
            self.empty.raise_()
        else:
            self.empty.hide()

    def _on_tab(self, index):
        self.tab = 0 if int(index) == 0 else 1
        self.header.set_active_tab(self.tab)
        self._apply_tab_visibility()
        if self.zone in ("body", "albums"):
            self._enter_body()
        self._refresh_empty()

    def _apply_tab_visibility(self):
        songs = self.tab == 0
        self.view.setVisible(songs)
        self.album_row.setVisible(not songs)
        if not songs:
            self.view.set_focused(False)

    # ---------- 播放 ----------
    def _current_track(self):
        pb = getattr(self.ctx, "playback", None)
        return pb.current() if pb is not None else None

    def _on_track_changed(self, track):
        self.view.set_current_guid(track.guid if track else "")

    def _track_source(self) -> TrackSource:
        return TrackSource(kind="artist", guid=self._resolved_guid(), title=self.title_name())

    def title_name(self):
        return self.name or (self.artist.name if self.artist else "歌手")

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
        # 歌手可能有很多首歌：先把分页拉完，保证“播放全部”队列完整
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
            print("[artist] 准备播放失败:", e, flush=True)

        run_bg(self._fetch_all_tracks, ok, err)

    def _fetch_all_tracks(self):
        p = self.ctx.provider
        guid = self._resolved_guid()
        out = []
        page_no = 1
        while page_no <= 40:
            page = p.artist_tracks(guid, page_no, 50)
            out.extend(page.items)
            if not page.has_next:
                break
            page_no += 1
        return out

    def _toggle_favorite(self, track):
        new_value = not track.is_favorite
        track.is_favorite = new_value
        self.view.update()

        def ok(_value):
            pass

        def err(e):
            track.is_favorite = not new_value
            self.view.update()
            print("[artist] 收藏操作失败:", e, flush=True)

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
        if self.zone == "albums":
            return self._handle_albums_key(action)
        if self.view.handle_key(action):
            return True
        if action in ("up", "left"):
            self._enter_header()
            return True
        return False

    def _handle_albums_key(self, action: str) -> bool:
        cards = self.album_row.cards
        if action == "right":
            if cards:
                i = min(self.album_row.index + 1, len(cards) - 1)
                self.album_row.focus_index(i, viewport_width=self.album_row.width())
            return True
        if action == "left":
            if not cards or self.album_row.index <= 0:
                self._enter_header()
                return True
            self.album_row.focus_index(self.album_row.index - 1,
                                        viewport_width=self.album_row.width())
            return True
        if action == "ok":
            current = self.album_row.current()
            if current is not None:
                self._open_album(current.data)
            return True
        if action == "up":
            self._enter_header()
            return True
        return True

    def _enter_body(self):
        if self.tab == 0:
            if not self.tracks:
                return
            self.zone = "body"
            self.header.clear_focus()
            self._clear_album_focus()
            self.view.set_focused(True)
            self.view.focus_first()
        else:
            if not self.albums:
                return
            self.zone = "albums"
            self.header.clear_focus()
            self.view.set_focused(False)
            self.album_row.focus_index(0, viewport_width=self.album_row.width())

    def _enter_header(self):
        self.zone = "header"
        self.view.set_focused(False)
        self._clear_album_focus()
        self.header.focus_last()

    def _go_back(self):
        self.navigate.emit("back", None)

    def _open_album(self, album):
        if album is None:
            return
        self.navigate.emit("album", {"guid": album.guid, "name": album.name})

    # ---------- 布局 ----------
    def on_screen_resized(self):
        self._layout()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._layout()

    def _layout(self):
        w, h = self.width(), self.height()
        if w <= 0 or h <= 0:
            return
        hh = T.S(HEADER_H)
        self.header.setGeometry(0, 0, w, hh)
        body_y = hh
        body_h = max(T.S(120), h - body_y)
        self.view.setGeometry(0, body_y, w, body_h)
        self.album_row.setGeometry(T.S(44), body_y + T.S(24),
                                   max(T.S(100), w - 2 * T.S(44)), T.S(AlbumStripCard.H))
        self.empty.setGeometry(0, body_y, w, body_h)
        self.spinner.move(w // 2 - self.spinner.width() // 2,
                          body_y + body_h // 2 - self.spinner.height() // 2)
