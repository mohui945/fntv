"""飞牛音乐（fnOS music / trim.music）HTTP 客户端。

接口来自本仓库 Android 客户端 core/data（com.fnmusic.tv 1.1.2）的逆向结果，
并在 laomi (192.168.5.13:5666) 真机逐条实测：

  * 直连局域网时**不需要 authx 签名**，只要 Authorization: <userToken>
  * 登录：POST {base}/api/v1/user/password-login
        {"username": "...", "password": "<sha256 hex>", "deviceId": "..."}
  * 响应信封：{"code":0,"msg":"","data":...}；code!=0 抛 MusicApiError
  * 音频：GET {base}/api/v1/track/stream?guid=<guid>（支持 Range，mpv 可直接播）
  * 封面：GET {base}/api/v1/static/cover?coverId=<id>&size=<px>（JPEG）
  * 歌词：GET {base}/api/v1/lyric/list?trackGUID=<guid>（LRC 文本）
只依赖标准库，便于离线部署到电视盒子所在设备。
"""
from __future__ import annotations

import hashlib
import json
import threading
import urllib.error
import urllib.parse
import urllib.request

API_SUFFIX = "/api/v1"

# 响应码 -> 领域语义（与 Android 客户端 ApiDecoder.mapCode 一致）
CODE_UNAUTHENTICATED = (99999, 120001)
CODE_ACCOUNT_DISABLED = 120002
CODE_UNAVAILABLE_TRACK = 100004
CODE_NOT_FOUND = 100005


class MusicApiError(Exception):
    def __init__(self, code, msg, path="", status=None):
        super().__init__("%s -> %s (code=%s)" % (path, msg, code))
        self.code = code
        self.msg = msg or ""
        self.path = path
        self.status = status

    @property
    def auth_failed(self) -> bool:
        return self.code in CODE_UNAUTHENTICATED or self.status == 401

    @property
    def not_found(self) -> bool:
        return self.code == CODE_NOT_FOUND or self.status == 404


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class MusicApi:
    def __init__(self, base: str = "", token: str = "", timeout: float = 15.0):
        self.base = (base or "").rstrip("/")
        self.token = token or ""
        self.timeout = timeout
        # 会话失效时由上层注入的“重新登录”回调（返回新 token 或抛异常）。
        # 串行化重登：启动阶段 auth 检查、漫游、封面等多个请求可能同时撞 401，
        # 并发 login 会互相顶掉 token，并让其中一个调用方抛 120001。
        self.relogin = None
        self._relogin_lock = threading.Lock()

    # ---------- 基础 ----------
    def api(self, path: str) -> str:
        return self.base + API_SUFFIX + "/" + path.lstrip("/")

    def request(self, path: str, method: str = "GET", params=None, data=None,
                timeout: float | None = None, _retry: bool = True):
        url = self.api(path)
        if params:
            url += "?" + urllib.parse.urlencode([(k, v) for k, v in params.items() if v is not None])
        body = None
        headers = {"Accept": "application/json"}
        if data is not None:
            body = json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        used_token = self.token
        # 登录接口不需要旧 token；旧会话失效时继续带 Authorization 容易让
        # 服务端在登录前先按旧会话拒绝（真机曾返回 120001）。
        if used_token and not path.startswith("user/password-login"):
            headers["Authorization"] = used_token
        req = urllib.request.Request(url, data=body, headers=headers, method=method.upper())
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                payload = resp.read()
                status = resp.status
        except urllib.error.HTTPError as e:
            payload = e.read()
            status = e.code
        except Exception as e:  # 网络层错误
            raise MusicApiError(-1, str(e), path, status=None)
        if status == 401:
            if _retry and self._try_relogin(path, used_token):
                return self.request(path, method, params, data, timeout, _retry=False)
            raise MusicApiError(99999, "unauthorized", path, status)
        if status >= 400:
            raise MusicApiError(-2, "http %d" % status, path, status)
        try:
            obj = json.loads(payload.decode("utf-8", "replace"))
        except ValueError:
            raise MusicApiError(-3, "invalid json", path, status)
        if isinstance(obj, dict):
            code = obj.get("code")
            if code not in (None, 0):
                if _retry and code in CODE_UNAUTHENTICATED and self._try_relogin(path, used_token):
                    return self.request(path, method, params, data, timeout, _retry=False)
                raise MusicApiError(code, obj.get("msg"), path, status)
            return obj.get("data")
        return obj

    def _try_relogin(self, path: str, failed_token: str = "") -> bool:
        """会话失效时调用上层注入的回调重新登录一次；成功返回 True。

        failed_token 是本次请求实际带出去的 token。并发请求都拿着旧 token
        撞 401 时，只有第一个真正登录；后面的拿到锁发现 token 已被同伴换新，
        直接复用新 token 重试，避免重复 login 把刚换的新会话顶掉。
        """
        if self.relogin is None or path.startswith("user/password-login"):
            return False
        with self._relogin_lock:
            if failed_token and self.token and self.token != failed_token:
                return True
            old_token = self.token
            try:
                self.relogin()
            except Exception as e:
                print("[api] 自动重新登录失败:", e, flush=True)
                return False
            return bool(self.token) and self.token != old_token

    def get(self, path, params=None, **kw):
        return self.request(path, "GET", params=params, **kw)

    def post(self, path, data=None, **kw):
        return self.request(path, "POST", data=data, **kw)

    def fetch_binary(self, url: str, timeout: float = 20.0, limit: int = 16 * 1024 * 1024) -> bytes:
        """拉取图片/封面等二进制（带鉴权头）。"""
        if url.startswith("/"):
            url = self.base + url
        headers = {"Accept": "*/*"}
        if self.token:
            headers["Authorization"] = self.token
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read(limit)

    # ---------- 账号 ----------
    def sys_config(self):
        return self.get("sys/config")

    def login(self, username: str, password: str, device_id: str):
        data = self.post("user/password-login", {
            "username": username,
            "password": sha256_hex(password),
            "deviceId": device_id,
        })
        token = (data or {}).get("userToken") or ""
        if token:
            self.token = token
        return data or {}

    def me(self):
        return self.get("user/me")

    def logout(self):
        try:
            self.post("user/logout")
        except MusicApiError:
            pass

    # ---------- 歌单 ----------
    def playlists(self):
        data = self.get("playlist/list") or {}
        return data.get("list") or []

    def playlist(self, guid: str):
        return self.get("playlist/detail", {"guid": guid})

    def playlist_tracks(self, guid: str, page: int = 1, size: int = 50):
        return self.get("track/playlist-detail/list", {
            "playlistGUID": guid, "page": page, "size": size, "sort": "trackAddedAt,desc"})

    # ---------- 歌手 ----------
    def artists(self, page: int = 1, size: int = 50):
        return self.get("artist/list", {"page": page, "size": size, "sort": "trackCount,desc"})

    def artist(self, guid: str):
        return self.get("artist/detail", {"guid": guid})

    def artist_tracks(self, guid: str, page: int = 1, size: int = 50):
        return self.get("track/artist-detail/list", {
            "artistGUID": guid, "page": page, "size": size, "sort": "createdAt,desc"})

    def artist_albums(self, guid: str, page: int = 1, size: int = 50):
        return self.get("album/artist-detail/list", {
            "artistGUID": guid, "page": page, "size": size, "sort": "newTrackAddedAt,desc"})

    # ---------- 专辑 ----------
    def albums(self, page: int = 1, size: int = 50):
        return self.get("album/list", {"page": page, "size": size, "sort": "newTrackAddedAt,desc"})

    def album(self, guid: str):
        return self.get("album/detail", {"guid": guid})

    def album_tracks(self, guid: str, page: int = 1, size: int = 50):
        return self.get("track/album-detail/list", {
            "albumGUID": guid, "page": page, "size": size, "sort": "trackNo,asc"})

    # ---------- 曲库 ----------
    def all_tracks(self, page: int = 1, size: int = 50):
        return self.get("track/list", {"page": page, "size": size, "sort": "createdAt,desc"})

    def favorites(self, page: int = 1, size: int = 50):
        return self.get("favorite-track/list", {"page": page, "size": size, "sort": "favoriteAt,desc"})

    def create_favorite(self, track_guid: str):
        return self.post("favorite-track/create", {"trackGUID": track_guid})

    def delete_favorite(self, track_guid: str):
        return self.post("favorite-track/delete", {"trackGUID": track_guid})

    def libraries(self):
        data = self.get("shared-library/list") or {}
        return data.get("list") or []

    def metadata(self, guid: str):
        return self.get("track/metadata", {"guid": guid})

    def lyrics(self, guid: str):
        return self.get("lyric/list", {"trackGUID": guid})

    # ---------- 漫游 ----------
    def roam_start(self, device_id: str):
        return self.get("track/roam-start", {"deviceId": device_id})

    def roam_next(self, device_id: str, roam_id: str):
        return self.get("track/roam-next", {"deviceId": device_id, "relativeRoamId": roam_id})

    def roam_previous(self, device_id: str, roam_id: str):
        return self.get("track/roam-previous", {"deviceId": device_id, "relativeRoamId": roam_id})

    # ---------- 资源地址 ----------
    def stream_url(self, guid: str) -> str:
        return self.api("track/stream") + "?" + urllib.parse.urlencode({"guid": guid})

    def cover_url(self, cover_id: str | None, size: int | None = None) -> str:
        if not cover_id:
            return ""
        params = {"coverId": cover_id}
        if size:
            params["size"] = str(size)
        return self.api("static/cover") + "?" + urllib.parse.urlencode(params)

    def stream_headers(self) -> dict:
        return {"Authorization": self.token} if self.token else {}
