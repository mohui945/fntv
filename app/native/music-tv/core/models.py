"""领域模型：UI 只依赖这些对象，不直接碰上游字段名。"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Track:
    guid: str
    title: str
    artist_name: str | None = None
    album_name: str | None = None
    album_guid: str | None = None
    artist_guids: list = field(default_factory=list)
    cover_id: str | None = None
    duration_ms: int = 0
    is_cue: bool = False
    audio_format: str | None = None
    is_favorite: bool = False
    access_status: int | None = None
    track_no: int | None = None

    @property
    def duration_text(self) -> str:
        total = int((self.duration_ms or 0) / 1000)
        return "%d:%02d" % (total // 60, total % 60)


@dataclass
class Playlist:
    guid: str
    name: str
    cover_id: str | None = None
    track_count: int = 0
    is_daily: bool = False


@dataclass
class Artist:
    guid: str
    name: str
    cover_id: str | None = None
    track_count: int = 0
    album_count: int = 0


@dataclass
class Album:
    guid: str
    name: str
    artist_name: str | None = None
    cover_id: str | None = None
    track_count: int = 0
    release_date: str | None = None


@dataclass
class SharedLibrary:
    guid: str
    name: str
    path: str = ""
    access_status: int = 0
    track_count: int = 0


@dataclass
class User:
    guid: str
    name: str
    role: str = ""


@dataclass
class ServerInfo:
    name: str = ""
    guid: str = ""
    version: str = ""
    media_version: str = ""


@dataclass
class LyricDocument:
    guid: str = ""
    content: str = ""
    is_lrc: bool = False
    offset_ms: int = 0


@dataclass
class Page:
    items: list
    page: int = 1
    size: int = 50
    total: int = 0

    @property
    def has_next(self) -> bool:
        return self.page * self.size < self.total


@dataclass
class PlayableTrack:
    """可直接交给播放器的一条音轨。"""
    track: Track
    stream_url: str
    headers: dict = field(default_factory=dict)
    cover_url: str | None = None


@dataclass
class TrackSource:
    """播放队列的上下文（歌单/歌手/专辑/全部/收藏/漫游）。"""
    kind: str          # playlist | artist | album | all | favorites | roam
    guid: str = ""
    title: str = ""
