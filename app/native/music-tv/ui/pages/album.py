"""专辑页。

payload（由歌手页/我的页/搜索等页面传入）：
    {"guid": str, "name": str}
      provider.album(guid) 取封面与曲目数，provider.album_tracks(guid, page, 50) 分页取歌。

不带 payload 进入（--page album 自检）时取曲库第一张专辑作为演示数据。
交互：OK 播放并跳播放页，右键/菜单键切换收藏，back 返回。
"""
from __future__ import annotations

from ui.tracklist import TrackListPageBase


class AlbumPage(TrackListPageBase):
    EMPTY_TEXT = "这张专辑还没有歌曲"
    TYPE_LABEL = "专辑"

    # ---------- payload ----------
    def _parse_payload(self, payload):
        payload = payload or {}
        self.kind = "album"
        self.guid = payload.get("guid") or ""
        # 不写死默认标题：没有时用 provider.album() 返回的专辑名
        self.title = payload.get("name") or payload.get("title") or ""

    # ---------- 数据（后台线程） ----------
    def _fetch(self, page_no):
        p = self.ctx.provider
        guid = self.guid
        if not guid:                          # 自检兜底：没有 guid 时取第一张专辑
            first = p.albums(1, 1)
            if first.items:
                guid = first.items[0].guid
        meta = p.album(guid)
        page = p.album_tracks(guid, page_no, self.PAGE_SIZE)
        return meta, page

    # ---------- 头部文案 ----------
    def _apply_header(self, meta, page):
        title = self.title or getattr(meta, "name", "") or "专辑"
        total = page.total or 0
        parts = ["%d 首歌曲" % ((meta.track_count if meta is not None else 0) or total)]
        if meta is not None:
            if meta.artist_name:
                parts.append(meta.artist_name)
            if meta.release_date:
                parts.append(meta.release_date)
        cover_id = getattr(meta, "cover_id", None) if meta is not None else None
        if not cover_id and self.tracks:
            cover_id = self.tracks[0].cover_id
        self.header.set_data(cover_id=cover_id, type_label="专辑", title=title,
                            meta=" · ".join(parts), tabs=None, show_play_all=True,
                            fallback_text="专辑")
