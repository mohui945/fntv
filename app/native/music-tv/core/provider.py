"""Provider 层：把上游 DTO 映射成领域对象，UI 不接触任何 URL/字段名。"""
from __future__ import annotations

import json
import os

from core.api import MusicApiError
from core.daily import DailyPicker
from core.models import (
    Album, Artist, LyricDocument, Page, PlayableTrack, Playlist, ServerInfo,
    SharedLibrary, Track, User,
)


def _pick(d, *keys, default=None):
    for k in keys:
        if isinstance(d, dict) and d.get(k) not in (None, ""):
            return d[k]
    return default


def _artists_text(artists) -> str | None:
    names = []
    for a in artists or []:
        if isinstance(a, dict):
            n = a.get("name")
            if n:
                names.append(n)
    return " / ".join(names) or None


def _audio_format(spec) -> str | None:
    if not isinstance(spec, dict):
        return None
    fmt = (spec.get("container") or spec.get("format") or spec.get("codec") or "").strip()
    return fmt.upper() or None


def track_from_dto(d) -> Track:
    album = d.get("album") or {}
    spec = d.get("audioSpec") or {}
    artists = d.get("artists") or []
    return Track(
        guid=_pick(d, "guid", "id", default=""),
        title=_pick(d, "title", "name", default=""),
        artist_name=_pick(d, "artist") or _artists_text(artists),
        album_name=_pick(d, "albumName") or (album.get("name") if isinstance(album, dict) else None),
        album_guid=(album.get("guid") if isinstance(album, dict) else None),
        artist_guids=[a.get("guid") for a in artists if isinstance(a, dict) and a.get("guid")],
        cover_id=_pick(d, "coverId") or (album.get("coverId") if isinstance(album, dict) else None),
        duration_ms=int(_pick(d, "duration", "duration_ms", default=0) or 0),
        is_cue=bool(d.get("isCue")),
        audio_format=_audio_format(spec),
        is_favorite=bool(d.get("isFavorite")),
        access_status=d.get("accessStatus"),
        track_no=d.get("trackNo"),
    )


def playlist_from_dto(d) -> Playlist:
    return Playlist(
        guid=_pick(d, "guid", default=""),
        name=_pick(d, "name", default=""),
        cover_id=_pick(d, "coverId"),
        track_count=int(_pick(d, "trackCount", default=0) or 0),
        is_daily=bool(d.get("isDaily")),
    )


def artist_from_dto(d) -> Artist:
    return Artist(
        guid=_pick(d, "guid", default=""),
        name=_pick(d, "name", default=""),
        cover_id=_pick(d, "coverId"),
        track_count=int(_pick(d, "trackCount", default=0) or 0),
        album_count=int(_pick(d, "albumCount", default=0) or 0),
    )


def album_from_dto(d) -> Album:
    return Album(
        guid=_pick(d, "guid", default=""),
        name=_pick(d, "name", default=""),
        artist_name=_artists_text(d.get("artists")),
        cover_id=_pick(d, "coverId"),
        track_count=int(_pick(d, "trackCount", default=0) or 0),
        release_date=_pick(d, "releaseDate"),
    )


DAILY_GUID = "__daily__"


class MusicProvider:
    def __init__(self, api, store_dir=None):
        self.api = api
        base = os.environ.get("FN_MUSIC_TV_HOME") or os.path.join(
            os.path.expanduser("~"), ".config", "fn-music-tv")
        self.store_dir = store_dir or base
        self.daily = DailyPicker(api, self.store_dir)
        try:
            os.makedirs(self.store_dir, exist_ok=True)
        except OSError:
            pass

    def _cache_get(self, name):
        try:
            with open(os.path.join(self.store_dir, name), encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return None

    def _cache_put(self, name, obj):
        try:
            path = os.path.join(self.store_dir, name)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(obj, fh, ensure_ascii=False)
            os.replace(tmp, path)
        except OSError:
            pass

    # ---------- 账号 ----------
    def login(self, username, password, device_id):
        data = self.api.login(username, password, device_id)
        u = data.get("user") or {}
        return data.get("userToken") or "", User(
            guid=u.get("guid", ""), name=u.get("name", ""), role=u.get("role", ""))

    def user(self) -> User:
        d = self.api.me() or {}
        return User(guid=d.get("guid", ""), name=d.get("name", ""), role=d.get("role", ""))

    def server_info(self) -> ServerInfo:
        d = self.api.sys_config() or {}
        return ServerInfo(
            name=d.get("serverName", ""), guid=d.get("serverGUID", ""),
            version=d.get("serverVersion", ""), media_version=d.get("mediasrvVersion", ""))

    # ---------- 歌单 ----------
    def playlists(self):
        # 每日推荐统一由本地抽卡提供（每天 100 首、权重规则）；服务端若也下发
        # isDaily / “每日推荐 x-xx”歌单，会和本地卡并排出现两张同名卡，这里过滤掉。
        out = [self.daily_playlist()]
        try:
            for d in self.api.playlists():
                p = playlist_from_dto(d)
                name = str(getattr(p, "name", "") or "")
                if getattr(p, "is_daily", False) or "每日推荐" in name:
                    continue
                out.append(p)
        except MusicApiError as exc:
            print("[provider] 歌单列表失败，仅保留每日推荐: %s" % exc, flush=True)
        return out

    def daily_playlist(self) -> Playlist:
        info = self.daily.cached_info()
        covers = [c for c in info.get("covers") or [] if c]
        return Playlist(guid=DAILY_GUID, name="每日推荐",
                        cover_id=covers[0] if covers else None,
                        track_count=info.get("count") or 100, is_daily=True)

    def hero_cover_ids(self, n=3):
        covers = [c for c in (self.daily.cached_info().get("covers") or []) if c]
        return covers[:n]

    def playlist(self, guid) -> Playlist:
        if guid == DAILY_GUID:
            return self.daily_playlist()
        return playlist_from_dto(self.api.playlist(guid) or {})

    def playlist_tracks(self, guid, page=1, size=50) -> Page:
        if guid == DAILY_GUID:
            items = [track_from_dto(d) for d in self.daily.today()]
            start = max(0, (page - 1) * size)
            return Page(items=items[start:start + size], page=page, size=size,
                        total=len(items))
        return self._page(self.api.playlist_tracks(guid, page, size), page, size)

    # ---------- 歌手 ----------
    def artists(self, page=1, size=50) -> Page:
        return self._page(self.api.artists(page, size), page, size, artist_from_dto)

    def artist(self, guid) -> Artist:
        return artist_from_dto(self.api.artist(guid) or {})

    def artist_tracks(self, guid, page=1, size=50) -> Page:
        return self._page(self.api.artist_tracks(guid, page, size), page, size)

    def artist_albums(self, guid, page=1, size=50) -> Page:
        return self._page(self.api.artist_albums(guid, page, size), page, size, album_from_dto)

    # ---------- 专辑 ----------
    def albums(self, page=1, size=50) -> Page:
        try:
            raw = self.api.albums(page, size)
            page_obj = self._page(raw, page, size, album_from_dto)
            if page == 1:
                self._cache_put("albums.json", (raw or {}).get("list") or [])
            return page_obj
        except MusicApiError as exc:
            cached = self._cache_get("albums.json") or []
            if page == 1 and cached:
                items = [album_from_dto(d) for d in cached][:size]
                print("[provider] 专辑接口失败，用本地缓存 %d 张" % len(items), flush=True)
                return Page(items=items, page=1, size=size, total=len(items))
            raise

    def album(self, guid) -> Album:
        return album_from_dto(self.api.album(guid) or {})

    def album_tracks(self, guid, page=1, size=50) -> Page:
        return self._page(self.api.album_tracks(guid, page, size), page, size)

    # ---------- 曲库 ----------
    def all_tracks(self, page=1, size=50) -> Page:
        return self._page(self.api.all_tracks(page, size), page, size)

    def favorites(self, page=1, size=50) -> Page:
        return self._page(self.api.favorites(page, size), page, size)

    def libraries(self):
        out = []
        for d in self.api.libraries():
            out.append(SharedLibrary(
                guid=d.get("guid", ""), name=d.get("name", ""), path=d.get("path", ""),
                access_status=int(d.get("accessStatus", 0) or 0)))
        return out

    @staticmethod
    def _page(data, page, size, mapper=track_from_dto) -> Page:
        data = data or {}
        items = [mapper(d) for d in (data.get("list") or [])]
        total = int(data.get("total") or len(items))
        return Page(items=items, page=page, size=size, total=total)

    # ---------- 播放 ----------
    def prepare(self, track: Track) -> PlayableTrack:
        """刷新元数据（拿最新 cover/accessStatus/audioSpec），返回可直接播的地址。

        注意：/track/metadata 返回的是 {"track": {...}, "audioSpec": {...}} 两层结构，
        必须取里面的 track 再映射；否则 guid 会变成空串，流地址就成了 ?guid=（服务端返回 JSON 错误体）。
        """
        meta = None
        try:
            meta = self.api.metadata(track.guid)
        except MusicApiError:
            meta = None
        payload = meta
        spec = None
        if isinstance(meta, dict):
            if isinstance(meta.get("track"), dict):
                payload = meta["track"]
                spec = meta.get("audioSpec")
            else:
                spec = meta.get("audioSpec")
        fresh = track_from_dto(payload) if isinstance(payload, dict) else track
        # 兜底：任何字段缺失都退回列表里那份数据，保证 guid 一定有效
        if not fresh.guid:
            fresh.guid = track.guid
        if not fresh.title:
            fresh.title = track.title
        if not fresh.cover_id:
            fresh.cover_id = track.cover_id
        if not fresh.duration_ms:
            fresh.duration_ms = track.duration_ms
        if not fresh.artist_name:
            fresh.artist_name = track.artist_name
        if not fresh.album_name:
            fresh.album_name = track.album_name
        if isinstance(spec, dict):
            fmt = _audio_format(spec)
            if fmt:
                fresh.audio_format = fmt
            dur = spec.get("duration")
            if dur and not fresh.duration_ms:
                fresh.duration_ms = int(dur)
        if fresh.access_status not in (None, 0):
            raise MusicApiError(-10, "该曲目当前不可播放", "track/metadata")
        return PlayableTrack(
            track=fresh,
            stream_url=self.api.stream_url(fresh.guid),
            headers=self.api.stream_headers(),
            cover_url=self.cover_url(fresh.cover_id, 800) or None,
        )

    def cover_url(self, cover_id, size=400) -> str:
        return self.api.cover_url(cover_id, size)

    def lyrics(self, track: Track) -> LyricDocument:
        d = self.api.lyrics(track.guid) or {}
        preferred = d.get("preferred")
        items = d.get("list") or []
        chosen = None
        for item in items:
            if preferred and item.get("guid") == preferred:
                chosen = item
                break
        if chosen is None and items:
            chosen = items[0]
        if not chosen:
            return LyricDocument()
        return LyricDocument(
            guid=chosen.get("guid", ""), content=chosen.get("content", ""),
            is_lrc=bool(chosen.get("isLRC")), offset_ms=int(chosen.get("offset") or 0))

    def toggle_favorite(self, track: Track, favorite: bool) -> bool:
        if favorite:
            self.api.create_favorite(track.guid)
        else:
            self.api.delete_favorite(track.guid)
        return favorite

    # ---------- 漫游 ----------
    def roam_start(self):
        d = self.api.roam_start(self.api_device_id()) or {}
        return self._roam_nodes(d)

    def roam_next(self, roam_id):
        return self._roam_nodes(self.api.roam_next(self.api_device_id(), roam_id) or {})

    def roam_previous(self, roam_id):
        return self._roam_nodes(self.api.roam_previous(self.api_device_id(), roam_id) or {})

    def _roam_nodes(self, d):
        def node(n):
            if not isinstance(n, dict):
                return None
            return {"roam_id": n.get("roamId", ""), "track": track_from_dto(n.get("track") or {})}
        return {"previous": node(d.get("previous")), "current": node(d.get("current")),
                "next": node(d.get("next"))}

    _device_id = "fnos-tv-native"

    def set_device_id(self, value):
        self._device_id = value or "fnos-tv-native"

    def api_device_id(self):
        return self._device_id
