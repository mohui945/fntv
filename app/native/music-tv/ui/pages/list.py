"""列表页：歌单 / 歌手歌曲 / 专辑歌曲 / 全部歌曲 / 收藏。

payload（由首页/我的/搜索等页面传入）：
    {"kind": "playlist|artist|album|all|favorites", "guid": str, "title": str}
      kind="playlist"  -> provider.playlist(guid) + provider.playlist_tracks(guid, page, 50)
      kind="artist"    -> provider.artist(guid) + provider.artist_tracks(guid, page, 50)
      kind="album"     -> provider.album(guid) + provider.album_tracks(guid, page, 50)
      kind="all"       -> provider.all_tracks(page, 50)
      kind="favorites" -> provider.favorites(page, 50)

不带 payload 进入（--page list 自检）时按 kind="all" 处理；列表分页加载，
焦点滚到末尾自动续页；OK 播放并跳播放页，右键/菜单键切换收藏。
"""
from __future__ import annotations

from ui.tracklist import TrackListPageBase

KIND_LABELS = {
    "playlist": "歌单",
    "artist": "歌手",
    "album": "专辑",
    "all": "歌曲",
    "favorites": "收藏",
}


class ListPage(TrackListPageBase):
    EMPTY_TEXT = "这个列表还没有歌曲"

    # ---------- payload ----------
    def _parse_payload(self, payload):
        payload = payload or {}
        kind = payload.get("kind") or "all"
        if kind not in KIND_LABELS:
            kind = "all"
        self.kind = kind
        self.TYPE_LABEL = KIND_LABELS.get(kind, "")
        self.guid = payload.get("guid") or ""
        title = payload.get("title") or ""
        if not title:
            title = "全部歌曲" if kind == "all" else KIND_LABELS[kind]
        # 收藏页：类型标签已经写「收藏」，标题换成更自然的说法，避免重复
        if kind == "favorites" and title == KIND_LABELS["favorites"]:
            title = "我喜欢的音乐"
        self.title = title

    # ---------- 数据（后台线程） ----------
    def _fetch(self, page_no):
        p = self.ctx.provider
        kind, size = self.kind, self.PAGE_SIZE
        guid = self.guid
        meta = None
        if kind == "playlist":
            if not guid:                      # 自检兜底：没有 guid 时取第一个歌单
                pls = p.playlists()
                guid = pls[0].guid if pls else ""
            meta = p.playlist(guid)
            page = p.playlist_tracks(guid, page_no, size)
        elif kind == "artist":
            if not guid:
                arts = p.artists(1, 1)
                guid = arts.items[0].guid if arts.items else ""
            meta = p.artist(guid)
            page = p.artist_tracks(guid, page_no, size)
        elif kind == "album":
            if not guid:
                albs = p.albums(1, 1)
                guid = albs.items[0].guid if albs.items else ""
            meta = p.album(guid)
            page = p.album_tracks(guid, page_no, size)
        elif kind == "favorites":
            page = p.favorites(page_no, size)
        else:
            page = p.all_tracks(page_no, size)
        return meta, page

    # ---------- 头部文案 ----------
    def _apply_header(self, meta, page):
        label = KIND_LABELS.get(self.kind, "列表")
        title = self.title or getattr(meta, "name", "") or label
        total = page.total or 0
        if self.kind == "artist" and meta is not None:
            meta_text = "%d 首歌曲 · %d 张专辑" % (meta.track_count, meta.album_count)
        elif self.kind == "album" and meta is not None:
            parts = ["%d 首歌曲" % (meta.track_count or total)]
            if meta.artist_name:
                parts.append(meta.artist_name)
            if meta.release_date:
                parts.append(meta.release_date)
            meta_text = " · ".join(parts)
        elif self.kind == "playlist" and meta is not None:
            meta_text = "%d 首歌曲" % (meta.track_count or total)
        else:
            meta_text = "%d 首歌曲" % total
        # 只有歌单/歌手/专辑有真正属于自己的封面；全部歌曲/收藏用文字兜底封面
        cover_id = getattr(meta, "cover_id", None) if meta is not None else None
        fallback = ""
        if not cover_id:
            fallback = "收藏" if self.kind == "favorites" else ("全部" if self.kind == "all" else label[:2])
        self.header.set_data(cover_id=cover_id, type_label=label, title=title,
                            meta=meta_text, tabs=None, show_play_all=True,
                            fallback_text=fallback)
