"""飞牛影视 (fnOS media) HTTP 客户端。

逆向自 Web 前端 (v0.9.8) 与 Android TV 1.5.1 的真实流量：
  * 请求头 authx: nonce=<6位随机>&timestamp=<毫秒>&sign=md5(SECRET_path_nonce_ts_dataHash_apiKey)
      GET  : dataHash = md5(unquote(按 key 排序的 query 串))
      POST : dataHash = md5(json.dumps(body, separators=(",",":"), ensure_ascii=False))
  * 鉴权头 Authorization: <Trim-MC-token>（另带 cookie Trim-MC-token）
  * 客户端头 X-Trim-Client / X-Trim-Client-Version
只依赖标准库，便于离线部署到电视盒子所在设备。
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

APIKEY = "16CCEB3D-AB42-077D-36A1-F355324E4237"
SECRET = "NDzZTVxnRKP8Z0jXg1VAMonaG8akvh"
TOKEN_COOKIE = "Trim-MC-token"

# 不带签名的接口（Web 前端 ignoreSignature 列表）
_NO_SIGN = {
    "/v/api/v1/sys/config",
    "/v/api/v2/sys/config",
    "/v/api/v1/login",
    "/v/api/v2/login",
    "/v/api/v1/user/loginByPassword",
    "/v/api/v2/user/loginByPassword",
    "/v/api/v1/user/auth",
    "/v/api/v2/user/auth",
}


def md5(s: str) -> str:
    return hashlib.md5(s.encode("utf-8")).hexdigest()


def _sorted_query(params: dict) -> str:
    return "&".join("%s=%s" % (k, params[k]) for k in sorted(params) if params[k] is not None)


def build_sign(path: str, params: dict | None, data, method: str, api_key: str = APIKEY) -> str:
    if method.upper() in ("GET", "HEAD"):
        raw = _sorted_query(params or {})
        body_hash = md5(urllib.parse.unquote(raw))
    else:
        raw = "" if data is None else json.dumps(data, separators=(",", ":"), ensure_ascii=False)
        body_hash = md5(raw)
    nonce = str(random.randint(100000, 999999))
    ts = str(int(time.time() * 1000))
    sign = md5("_".join([SECRET, path, nonce, ts, body_hash, api_key]))
    return "nonce=%s&timestamp=%s&sign=%s" % (nonce, ts, sign)


class FsApiError(Exception):
    def __init__(self, code, msg, path="", status=None):
        super().__init__("%s -> %s (code=%s)" % (path, msg, code))
        self.code = code
        self.msg = msg or ""
        self.path = path
        self.status = status

    @property
    def auth_failed(self) -> bool:
        return self.code in (-2, 401, 4010) or self.status == 401


class FsApi:
    def __init__(self, base: str = "", token: str = "",
                 client: str = "web", version: str = "631", timeout: float = 12.0):
        self.base = (base or "").rstrip("/")
        self.token = token or ""
        self.client = client
        self.version = version
        self.timeout = timeout
        self._lock = threading.Lock()
        # 会话失效（401 / auth code）时由上层注入的重新登录回调。
        self.relogin = None
        self._relogin_lock = threading.Lock()

    # ---------- 基础请求 ----------
    def request(self, path: str, method: str = "GET", data=None, params=None,
                sign: bool = True, raw: bool = False, timeout: float | None = None,
                _retry: bool = True):
        url = self.base + path
        if params:
            url += "?" + urllib.parse.urlencode(sorted((k, v) for k, v in params.items() if v is not None))
        body = None
        if method.upper() not in ("GET", "HEAD") and data is not None:
            body = json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=body, method=method.upper())
        req.add_header("Content-Type", "application/json")
        req.add_header("Accept", "application/json")
        req.add_header("X-Trim-Client", self.client)
        req.add_header("X-Trim-Client-Version", self.version)
        if sign and path not in _NO_SIGN:
            req.add_header("authx", build_sign(path, params, data, method))
        used_token = self.token
        if used_token:
            req.add_header("Authorization", used_token)
            req.add_header("Cookie", "%s=%s" % (TOKEN_COOKIE, used_token))
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                payload = resp.read().decode("utf-8", "replace")
                status = resp.status
        except urllib.error.HTTPError as e:
            payload = e.read().decode("utf-8", "replace")
            status = e.code
        except Exception as e:  # 网络层错误
            raise FsApiError(-1, str(e), path, status=None)
        if status == 401 and _retry and self._try_relogin(path, used_token):
            return self.request(path, method, data, params, sign, raw, timeout,
                                _retry=False)
        if raw:
            return status, payload
        try:
            obj = json.loads(payload)
        except ValueError:
            raise FsApiError(status, payload[:160].replace("\n", " "), path, status)
        if isinstance(obj, dict):
            code = obj.get("code")
            if code not in (None, 0):
                err = FsApiError(code, obj.get("msg"), path, status)
                if _retry and err.auth_failed and self._try_relogin(path, used_token):
                    return self.request(path, method, data, params, sign, raw,
                                        timeout, _retry=False)
                raise err
            return obj.get("data")
        return obj

    def _try_relogin(self, path: str, failed_token: str = "") -> bool:
        """串行化重新登录；并发 401 只真正登录一次并复用新 token。"""
        if self.relogin is None or "loginByPassword" in path:
            return False
        with self._relogin_lock:
            if failed_token and self.token and self.token != failed_token:
                return True
            old_token = self.token
            try:
                self.relogin()
            except Exception as e:  # noqa: BLE001
                print("[api] 自动重新登录失败:", e, flush=True)
                return False
            return bool(self.token) and self.token != old_token

    def get(self, path, params=None, **kw):
        return self.request(path, "GET", None, params, **kw)

    def post(self, path, data=None, **kw):
        return self.request(path, "POST", data, None, **kw)

    def delete(self, path, data=None, **kw):
        return self.request(path, "DELETE", data, None, **kw)

    # ---------- 图片 ----------
    def image_url(self, path: str, width: int | None = None, kind: str = "img") -> str:
        if not path:
            return ""
        if path.startswith("http://") or path.startswith("https://"):
            return path
        if not path.startswith("/"):
            path = "/" + path
        url = "%s/v/api/v1/sys/%s%s" % (self.base, kind, path)
        if width:
            url += ("&" if "?" in url else "?") + "w=%d" % width
        return url

    def fetch_binary(self, url: str, timeout: float = 15.0, limit: int = 12 * 1024 * 1024,
                     _retry: bool = True) -> bytes:
        if url.startswith("/"):
            url = self.base + url
        req = urllib.request.Request(url)
        used_token = self.token
        if used_token:
            req.add_header("Authorization", used_token)
            req.add_header("Cookie", "%s=%s" % (TOKEN_COOKIE, used_token))
        req.add_header("X-Trim-Client", self.client)
        req.add_header("X-Trim-Client-Version", self.version)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read(limit)
        except urllib.error.HTTPError as e:
            if e.code == 401 and _retry and self._try_relogin(url, used_token):
                return self.fetch_binary(url, timeout=timeout, limit=limit, _retry=False)
            raise

    # ---------- 业务接口 ----------
    def server_info(self):
        return self.get("/v/api/v1/server/info")

    def sys_version(self):
        return self.get("/v/api/v1/sys/version")

    def user_info(self):
        return self.get("/v/api/v1/user/info")

    def login(self, username: str, password: str):
        """登录。不同版本 body 字段有差异，逐个尝试；成功返回 token。

        真机（trim.media 1.x）实测：v2 的 loginByPassword 认的是
        ``{username, password: sha256(password), app_name: "trimemedia-web"}``；
        直接传明文会返回 Invalid Params（缺字段）或 Password Incorrect。
        """
        sha = hashlib.sha256((password or "").encode("utf-8")).hexdigest()
        variants = [
            {"username": username, "password": sha, "app_name": "trimemedia-web"},
            {"username": username, "password": sha},
            {"user": username, "password": sha, "app_name": "trimemedia-web",
             "deviceName": "fn-media-tv", "deviceType": "tv", "stay": True,
             "did": "fn-media-tv"},
            {"username": username, "password": password},
            {"user_name": username, "password": password},
            {"account": username, "password": password},
        ]
        last = None
        for body in variants:
            try:
                data = self.post("/v/api/v2/user/loginByPassword", body)
            except FsApiError as e:
                last = e
                continue
            token = ""
            if isinstance(data, dict):
                token = data.get("token") or (data.get("user") or {}).get("token") or ""
                if not token and isinstance(data.get("user"), dict):
                    token = data["user"].get("token", "")
            if token:
                self.token = token
                return token
            last = FsApiError(-1, "no token in response", "/v/api/v2/user/loginByPassword")
        raise last or FsApiError(-1, "login failed", "/v/api/v2/user/loginByPassword")

    def mediadb_list(self):
        return self.get("/v/api/v1/mediadb/list")

    def mediadb_sum(self):
        return self.get("/v/api/v1/mediadb/sum")

    def play_list(self):
        return self.get("/v/api/v1/play/list")

    def item_list(self, parent_guid="", mdb_guid="", page=1, page_size=60, list_sort=None,
                  filter_=None, ancestor_guid=""):
        body = {}
        if parent_guid:
            body["parent_guid"] = parent_guid
        if mdb_guid:
            body["mdb_guid"] = mdb_guid
        if ancestor_guid:
            body["ancestor_guid"] = ancestor_guid
        if page:
            body["page"] = page
        if page_size:
            body["page_size"] = page_size
        if list_sort:
            body["list_sort"] = list_sort
        if filter_:
            body["filter"] = filter_
        return self.post("/v/api/v1/item/list", body)

    def item_detail(self, guid):
        return self.get("/v/api/v1/item/" + guid)

    def tv_detail(self, guid):
        return self.get("/v/api/v1/tv/" + guid)

    def season_list(self, tv_guid):
        return self.get("/v/api/v1/season/list/" + tv_guid)

    def episode_list(self, parent_guid):
        return self.get("/v/api/v1/episode/list/" + parent_guid)

    def stream_list(self, guid):
        return self.get("/v/api/v1/stream/list/" + guid)

    def play_info(self, item_guid):
        return self.post("/v/api/v1/play/info", {"item_guid": item_guid})

    def play_play(self, item_guid, info: dict | None = None):
        body = {"item_guid": item_guid}
        if info:
            for k in ("media_guid", "video_guid", "audio_guid", "subtitle_guid", "type", "ts"):
                v = info.get(k)
                if v not in (None, ""):
                    body[k] = v
        return self.post("/v/api/v1/play/play", body)

    def play_quality(self, item_guid, media_guid):
        # 实测：必须带 media_guid，否则 Invalid Params
        return self.post("/v/api/v1/play/quality", {"item_guid": item_guid, "media_guid": media_guid})

    def play_record(self, item_guid, position, duration, media_guid=""):
        body = {"item_guid": item_guid, "ts": int(position), "duration": int(duration)}
        if media_guid:
            body["media_guid"] = media_guid
        return self.post("/v/api/v1/play/record", body)

    def del_record(self, item_guid):
        return self.delete("/v/api/v1/play/record", {"item_guid": item_guid})

    def search(self, keyword, page=1, page_size=40):
        # 实测：GET /v/api/v1/search/list?q=... 返回 data 直接是列表（无分页字段）
        return self.get("/v/api/v1/search/list", {"q": keyword})

    def tag_genres(self):
        return self.get("/v/api/v1/tag/genres")

    def user_get_data(self, key, mdb_guid=""):
        return self.post("/v/api/v1/user/getData", {"mdb_guid": mdb_guid, "key": key})

    def user_set_data(self, key, value, mdb_guid=""):
        return self.post("/v/api/v1/user/setData",
                         {"key": key, "value": value, "mapValue": {}, "mdb_guid": mdb_guid})

    def favorite_list(self):
        return self.post("/v/api/v1/favorite/list", {})

    def set_item_favorite(self, item_guid, favorite=True):
        if favorite:
            return self.put_item_favorite(item_guid)
        return self.delete("/v/api/v1/item/favorite", {"item_guid": item_guid})

    def put_item_favorite(self, item_guid):
        return self.request("/v/api/v1/item/favorite", "PUT", {"item_guid": item_guid})

    def set_watched(self, item_guid, watched=True):
        if watched:
            return self.post("/v/api/v1/item/watched", {"item_guid": item_guid})
        return self.delete("/v/api/v1/item/watched", {"item_guid": item_guid})
