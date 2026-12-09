"""领域对象：把上游字段映射集中在这一层，UI 不直接碰上游 JSON。"""
from __future__ import annotations

from dataclasses import dataclass, field


def pick(d, keys, default=None):
    for k in keys:
        v = d.get(k)
        if v not in (None, ""):
            return v
    return default


@dataclass
class Item:
    guid: str = ""
    title: str = ""
    type: str = ""            # Movie / TV / Episode / Season / Video / Directory / LiveChannel
    poster: str = ""
    backdrops: str = ""
    logos: str = ""
    logo: str = ""            # 兼容旧字段
    poster_list: list = field(default_factory=list)
    overview: str = ""
    year: str = ""
    runtime: int = 0          # 秒
    vote_average: str = ""
    genres: list = field(default_factory=list)
    is_favorite: int = 0
    watched: int = 0
    watched_ts: int = 0
    duration: int = 0
    ts: int = 0               # 已看秒数
    season_number: int = 0
    episode_number: int = 0
    number_of_episodes: int = 0
    year_label: str = ""
    release_date: str = ""
    ancestor_guid: str = ""
    ancestor_name: str = ""
    parent_guid: str = ""
    parent_title: str = ""
    tv_title: str = ""
    media_stream: dict = field(default_factory=dict)
    can_play: int = 1
    path: str = ""
    raw: dict = field(default_factory=dict)

    # 展示辅助
    @property
    def display_title(self) -> str:
        """卡片/标题上该写的名字。

        影视后端把「第 3 集」这种单集条目的 title 直接写成该集的集名
        （太平年 第 3 集叫「新王困局」、小城良方 第 1 集叫「亮仔变老铁」），
        直接拿来当片名就会显示成一部根本不存在的剧。单集一律先取剧名 tv_title。
        """
        if self.type == "Episode":
            return self.tv_title or self.title
        return self.title

    @property
    def episode_title_label(self) -> str:
        """单集条目的集名（和剧名相同时不重复显示）。"""
        if self.type != "Episode":
            return ""
        name = (self.title or "").strip()
        if not name or name == (self.tv_title or "").strip():
            return ""
        return name

    @property
    def subtitle(self) -> str:
        if self.type == "Episode":
            bits = []
            if self.season_number:
                bits.append("第 %d 季" % self.season_number)
            if self.episode_number:
                bits.append("第 %d 集" % self.episode_number)
            if bits:
                return " · ".join(bits)
            return self.tv_title or ""
        if self.type == "TV":
            if self.number_of_episodes:
                return "共 %d 集" % self.number_of_episodes
            if self.release_date:
                return self.release_date[:4]
            return "剧集"
        if self.year_label:
            return self.year_label
        if self.release_date:
            return self.release_date[:4]
        return ""

    @property
    def continue_label(self) -> str:
        """继续播放卡片下方的副标题（对齐 Android 原版：电影/第 N 季·第 N 集/视频）。"""
        if self.type == "Episode":
            bits = []
            if self.season_number and self.season_number > 1:
                bits.append("第 %d 季" % self.season_number)
            if self.episode_number:
                bits.append("第 %d 集" % self.episode_number)
            if bits:
                ep = self.episode_title_label
                if ep:
                    bits.append(ep)
                return " · ".join(bits)
            return self.tv_title or ""
        if self.type == "Movie":
            return "电影"
        if self.type == "TV":
            return "剧集"
        if self.type == "Video":
            return ""
        return self.subtitle

    @property
    def progress_ratio(self) -> float:
        if self.duration and self.ts:
            return max(0.0, min(1.0, float(self.ts) / float(self.duration)))
        return 0.0

    @property
    def resolution_label(self) -> str:
        ms = self.media_stream or {}
        res = ms.get("resolutions") or []
        if isinstance(res, list) and res:
            return str(res[-1]).upper()
        return ""


def item_from_json(d: dict) -> Item:
    if not isinstance(d, dict):
        return Item()
    poster = pick(d, ("poster", "posters", "image", "cover"), "")
    backdrops = pick(d, ("backdrops", "backdrop"), "")
    logos = pick(d, ("logos", "logo"), "")
    watched_ts = int(d.get("watched_ts") or 0)
    ts = int(d.get("ts") or watched_ts or 0)
    return Item(
        guid=pick(d, ("guid", "item_guid", "id"), ""),
        title=pick(d, ("title", "name"), ""),
        type=pick(d, ("type", "item_type"), ""),
        poster=poster,
        backdrops=backdrops,
        logos=logos,
        poster_list=list(d.get("poster_list") or []),
        overview=pick(d, ("overview", "plot", "desc"), ""),
        year=pick(d, ("year", "release_date"), ""),
        runtime=int(d.get("runtime") or 0),
        vote_average=str(pick(d, ("vote_average", "score"), "")),
        genres=list(d.get("genres") or []),
        is_favorite=int(d.get("is_favorite") or 0),
        watched=int(d.get("watched") or 0),
        watched_ts=watched_ts,
        duration=int(d.get("duration") or 0),
        ts=ts,
        season_number=int(d.get("season_number") or 0),
        episode_number=int(d.get("episode_number") or 0),
        number_of_episodes=int(d.get("number_of_episodes") or 0),
        release_date=pick(d, ("release_date", "air_date"), ""),
        ancestor_guid=pick(d, ("ancestor_guid",), ""),
        ancestor_name=pick(d, ("ancestor_name",), ""),
        parent_guid=pick(d, ("parent_guid",), ""),
        parent_title=pick(d, ("parent_title",), ""),
        tv_title=pick(d, ("tv_title",), ""),
        media_stream=dict(d.get("media_stream") or {}),
        can_play=int(d.get("can_play") or 1),
        path=pick(d, ("path", "file_name"), ""),
        raw=d,
    )


@dataclass
class Library:
    guid: str = ""
    title: str = ""
    category: str = ""
    posters: list = field(default_factory=list)
    poster: str = ""

    @property
    def best_poster(self) -> str:
        if self.poster:
            return self.poster
        if self.posters:
            return self.posters[0]
        return ""


def library_from_json(d: dict) -> Library:
    return Library(
        guid=pick(d, ("guid",), ""),
        title=pick(d, ("title", "name"), ""),
        category=pick(d, ("category",), ""),
        posters=list(d.get("posters") or []),
        poster=pick(d, ("poster",), ""),
    )


@dataclass
class PlaySession:
    """一次播放：play/info + play/play 的结果"""
    item_guid: str = ""
    url: str = ""                  # 绝对地址（m3u8 或直链）
    media_guid: str = ""
    video_guid: str = ""
    audio_guid: str = ""
    subtitle_guid: str = ""
    subtitle_index: int = -1
    audio_index: int = -1
    video_index: int = 0
    info: dict = field(default_factory=dict)
    play: dict = field(default_factory=dict)
    info_item: dict = field(default_factory=dict)
    streams: dict = field(default_factory=dict)
    direct: bool = False
    quality: dict | None = None
    quality_index: int | None = None

    @property
    def start_ts(self) -> int:
        try:
            return int(self.info.get("ts") or 0)
        except (TypeError, ValueError):
            return 0
