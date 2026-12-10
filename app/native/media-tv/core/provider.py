"""Provider 层：把 HTTP 细节收在这一层，UI 只拿领域对象。"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field

from .api import FsApi, FsApiError
from .models import Item, Library, PlaySession, item_from_json, library_from_json, pick


def _clean_lib_title(title: str) -> str:
    """媒体库名带 emoji（🎬📺 等），电视端字体缺这些字形会显示成方框，这里去掉。"""
    return "".join(ch for ch in (title or "")
                   if not (0x1F000 <= ord(ch) <= 0x1FAFF)
                   and ord(ch) not in (0xFE0F, 0x200D, 0x20E3)).strip()


@dataclass
class HomeData:
    continue_items: list = field(default_factory=list)   # list[Item]
    favorites: list = field(default_factory=list)        # list[Item]
    libraries: list = field(default_factory=list)        # list[Library]
    classify: list = field(default_factory=list)         # list[(label, count)]
    server_name: str = ""


@dataclass
class BrowsePage:
    items: list = field(default_factory=list)
    total: int = 0
    page: int = 1
    page_size: int = 60
    title: str = ""
    jump_list: list = field(default_factory=list)

    @property
    def has_more(self) -> bool:
        return self.page * self.page_size < self.total


class MediaProvider:
    def __init__(self, api: FsApi):
        self.api = api
        self._cache = {}
        self._lock = threading.Lock()
        self.server_name = ""

    # ---------- 首页 ----------
    def home(self) -> HomeData:
        data = HomeData()
        # 首页首次请求常和登录检查撞在一起：play/list 偶尔会超时/被拒，
        # 一次失败就整行「继续观看」消失，所以失败后补一次。
        plays = []
        for attempt in range(2):
            try:
                plays = self.api.play_list() or []
                break
            except FsApiError:
                continue
        if isinstance(plays, list):
            data.continue_items = [item_from_json(x) for x in plays]
        try:
            fav = self.api.favorite_list() or {}
            lst = fav.get("list") if isinstance(fav, dict) else fav
            if isinstance(lst, list):
                data.favorites = [item_from_json(x) for x in lst]
        except FsApiError:
            pass
        try:
            libs = self.api.mediadb_list() or []
            if isinstance(libs, list):
                data.libraries = [library_from_json(x) for x in libs]
        except FsApiError:
            pass
        try:
            total = self.api.mediadb_sum() or {}
            if isinstance(total, dict):
                # 左栏改为按“媒体库”驱动：官方 item/list 只认库根/目录 guid，
                # 不带 guid 的“全部”一律返回空，类型分类计数也恒为 0。
                # 顺序必须与 data.libraries 一致，首页按同一索引取库 guid。
                if data.libraries:
                    data.classify = [
                        (_clean_lib_title(lib.title) or "媒体库", int(total.get(lib.guid) or 0))
                        for lib in data.libraries
                    ]
                else:
                    data.classify = [
                        ("全部", int(total.get("total") or 0)),
                        ("电影", int(total.get("movie") or 0)),
                        ("电视节目", int(total.get("tv") or 0)),
                        ("电视直播", int(total.get("live") or 0)),
                        ("其他", int(total.get("video") or 0)),
                    ]
        except FsApiError:
            pass
        try:
            info = self.api.server_info() or {}
            data.server_name = pick(info, ("name",), "") if isinstance(info, dict) else ""
            self.server_name = data.server_name
        except FsApiError:
            pass
        return data

    # ---------- 列表 ----------
    def browse(self, parent_guid="", mdb_guid="", page=1, page_size=60,
               list_sort=None, ancestor_guid="") -> BrowsePage:
        """列目录。

        注意：影视服务端对「剧集外壳 / 季」这类节点，item/list 要么直接回空，
        要么在库很大时扫库扫到超时（真机：宝珠·全26集 报 item/list timed out，
        网页却能进）。这类节点的子项本来就是剧集，官方给的是 episode/list，
        所以 item/list 失败或回空时改用剧集接口兜底，别把用户卡在「共 0 项」。
        """
        err = None
        r = {}
        try:
            r = self.api.item_list(parent_guid=parent_guid, mdb_guid=mdb_guid, page=page,
                                   page_size=page_size, list_sort=list_sort,
                                   ancestor_guid=ancestor_guid) or {}
        except FsApiError as e:
            err = e
        raw = r.get("list") or []
        items = [item_from_json(x) for x in raw]
        if (err is not None or not items) and parent_guid and page <= 1:
            eps = []
            try:
                eps = self.episodes(parent_guid)
            except FsApiError:
                eps = []
            if eps:
                return BrowsePage(items=eps, total=len(eps), page=1, page_size=page_size,
                                  title=pick(r, ("mdb_name", "dir"), ""),
                                  jump_list=r.get("jump_list") or [])
        if err is not None:
            raise err
        # 平铺列表里混入 Season/Episode 时，优先展示剧集外壳
        return BrowsePage(items=items, total=int(r.get("total") or len(items)), page=page,
                          page_size=page_size, title=pick(r, ("mdb_name", "dir"), ""),
                          jump_list=r.get("jump_list") or [])

    def search(self, keyword: str, page=1, page_size=40) -> BrowsePage:
        try:
            r = self.api.search(keyword, page, page_size)
        except FsApiError:
            return BrowsePage(page=page, page_size=page_size)
        if r is None:
            return BrowsePage(page=page, page_size=page_size)
        if isinstance(r, list):
            raw = r
            total = len(r)
        else:
            raw = r.get("list") or r.get("items") or []
            total = int(r.get("total") or len(raw))
        return BrowsePage(items=[item_from_json(x) for x in raw], total=total,
                          page=page, page_size=page_size)

    # ---------- 详情 ----------
    def detail(self, guid: str) -> Item:
        r = self.api.item_detail(guid) or {}
        return item_from_json(r if isinstance(r, dict) else {})

    def episodes(self, tv_guid: str) -> list:
        out = []
        try:
            seasons = self.api.season_list(tv_guid) or []
        except FsApiError:
            seasons = []
        if isinstance(seasons, list) and seasons:
            for idx, s in enumerate(seasons, start=1):
                s_guid = pick(s, ("guid",), "")
                try:
                    eps = self.api.episode_list(s_guid) or []
                except FsApiError:
                    eps = []
                # 服务端常在「季」这一层才给季号，单集字典里没有 season_number；
                # 不补这一下，所有集都会落进 season_number=0 的同一个分组，
                # 语音说「第二季第十集」就永远落不到具体集上。
                try:
                    sn = int(pick(s, ("season_number", "season", "no"), 0) or 0)
                except (TypeError, ValueError):
                    sn = 0
                if sn <= 0:
                    sn = idx
                for e in eps:
                    if isinstance(e, dict):
                        e.setdefault("parent_title", pick(s, ("title",), ""))
                        if not int(e.get("season_number") or 0):
                            e["season_number"] = sn
                        out.append(item_from_json(e))
        else:
            try:
                eps = self.api.episode_list(tv_guid) or []
            except FsApiError:
                eps = []
            if isinstance(eps, list):
                out = [item_from_json(e) for e in eps]
        return out

    def children(self, guid: str):
        return self.browse(parent_guid=guid)

    # ---------- 播放 ----------
    def prepare_play(self, item_guid: str, quality_index: int | None = None,
                     audio_guid: str | None = None, subtitle_guid: str | None = None,
                     prefer_height: int | None = None) -> PlaySession:
        """准备播放。

        实测（2026-11-14）：play/play 的 video_guid + audio_guid **必须显式给**，
        play/info 有时返回空串，直接透传会让服务端 nil deref（响应伪装成 1001 System busy）。
        所以这里以 stream/list 的轨道为准，play/info 只取 media_guid/type/ts。
        quality_index 可选：传则按 play/quality 返回的 resolution+bitrate 转码。
        """
        info = self.api.play_info(item_guid) or {}
        streams = {}
        try:
            streams = self.api.stream_list(item_guid) or {}
        except FsApiError:
            streams = {}
        videos = streams.get("video_streams") or []
        audios = streams.get("audio_streams") or []
        subs = streams.get("subtitle_streams") or []

        video_guid = ""
        if videos:
            video_guid = videos[0].get("guid") or ""
        audio_pick = ""
        if audio_guid:
            audio_pick = audio_guid
        else:
            chosen = None
            for a in audios:
                if int(a.get("is_default") or 0) == 1:
                    chosen = a
                    break
            chosen = chosen or (audios[0] if audios else None)
            audio_pick = (chosen or {}).get("guid") or ""
        sub_pick = "" if subtitle_guid is None else subtitle_guid
        if subtitle_guid is None and subs:
            sub_pick = ""

        body = {"item_guid": item_guid, "media_guid": info.get("media_guid") or "",
                "type": info.get("type") or "", "ts": info.get("ts") or 0,
                "video_guid": video_guid, "audio_guid": audio_pick,
                "subtitle_guid": sub_pick}
        quality = None
        qi = quality_index
        qs = []
        # 面板里配的「清晰度偏好」：auto 走原画直连，其余按目标高度就近挑档。
        if qi is None and prefer_height:
            try:
                qs = self.api.play_quality(item_guid, info.get("media_guid") or "") or []
            except FsApiError:
                qs = []
            best = None
            for i, q in enumerate(qs):
                try:
                    h = int(str(q.get("resolution") or "").rsplit("x", 1)[-1])
                except (TypeError, ValueError):
                    h = 0
                if h <= 0:
                    continue
                if best is None or abs(h - prefer_height) < abs(best[1] - prefer_height):
                    best = (i, h)
            if best is not None:
                qi = best[0]
        if qi is not None:
            if not qs:
                try:
                    qs = self.api.play_quality(item_guid, info.get("media_guid") or "") or []
                except FsApiError:
                    qs = []
            quality_index = qi
            if 0 <= quality_index < len(qs):
                quality = qs[quality_index]
                if quality.get("resolution"):
                    body["resolution"] = quality["resolution"]
                if quality.get("bitrate"):
                    body["bitrate"] = quality["bitrate"]
        play = self.api.request("/v/api/v1/play/play", "POST", body, timeout=50) or {}
        link = pick(play, ("play_link",), "") or ""
        url = (self.api.base + link) if link.startswith("/") else link
        session = PlaySession(
            item_guid=item_guid,
            url=url,
            media_guid=pick(play, ("media_guid",), info.get("media_guid") or ""),
            video_guid=pick(play, ("video_guid",), video_guid),
            audio_guid=pick(play, ("audio_guid",), audio_pick),
            subtitle_guid=pick(play, ("subtitle_guid",), sub_pick),
            audio_index=int(play.get("audio_index") or -1),
            video_index=int(play.get("video_index") or 0),
            subtitle_index=int(play.get("subtitle_index") or -1),
            info=info if isinstance(info, dict) else {},
            play=play if isinstance(play, dict) else {},
            info_item=(info.get("item") if isinstance(info, dict) else {}) or {},
        )
        session.streams = streams
        session.quality_index = quality_index
        session.quality = quality
        session.audio_guid = audio_pick
        return session

    def prepare_direct(self, item_guid: str, media_guid: str | None = None) -> PlaySession:
        """**直连播放**：/v/api/v1/media/range/<media_guid> 走 HTTP Range 读原始文件。

        实测（2026-11-14）：返回 206 + Content-Range，可 seek，不经过转码 → 无会话过期、
        无 15-40s 首帧等待、原画质（4K HEVC 由 mpv/VAAPI 硬解）。**首选播放方式**。
        """
        info = self.api.play_info(item_guid) or {}
        media = media_guid or info.get("media_guid") or ""
        streams = {}
        try:
            streams = self.api.stream_list(item_guid) or {}
        except FsApiError:
            streams = {}
        if not media:
            files = (streams.get("files") or [])
            if files:
                media = files[0].get("guid") or ""
        url = "%s/v/api/v1/media/range/%s" % (self.api.base, media)
        session = PlaySession(
            item_guid=item_guid,
            url=url,
            media_guid=media,
            video_guid="", audio_guid="", subtitle_guid="",
            info=info if isinstance(info, dict) else {},
            play={"mode": "direct"},
            info_item=(info.get("item") if isinstance(info, dict) else {}) or {},
        )
        session.streams = streams
        session.direct = True
        return session

    def play_quality(self, item_guid: str) -> list:
        info = self.api.play_info(item_guid) or {}
        try:
            return self.api.play_quality(item_guid, info.get("media_guid") or "") or []
        except FsApiError:
            return []

    def stream_tracks(self, item_guid: str) -> dict:
        try:
            return self.api.stream_list(item_guid) or {}
        except FsApiError:
            return {}

    def report_progress(self, item_guid, position, duration, media_guid=""):
        try:
            self.api.play_record(item_guid, position, duration, media_guid)
            return True
        except FsApiError:
            return False

    # ---------- 图片地址 ----------
    def poster_url(self, item: Item, width=400) -> str:
        return self.api.image_url(item.poster, width)

    def backdrop_url(self, item: Item, width=1600) -> str:
        return self.api.image_url(item.backdrops or item.poster, width)

    def logo_url(self, item: Item, width=600) -> str:
        return self.api.image_url(item.logos, width)

    def library_poster_urls(self, lib: Library, width=300) -> list:
        return [self.api.image_url(p, width) for p in (lib.posters or []) if p]
