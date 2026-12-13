#!/usr/bin/env python3
"""fnos TV 相册后端：把飞牛相册 API 包成 TV 前端可直接用的 HTTP 服务。

端口 8766。职责：
  1. 读 Chromium 档案里的会话 cookie + 生成 authx 签名，代理飞牛相册接口
  2. 提供按日期分组的照片列表 / 缩略图 / 原图
  3. 托管 TV 前端静态资源

不依赖第三方库。会话来自 TV 启动器（QtWebEngine）的登录态。
"""

import os, sys
# 端口/接口来自公共契约包（仓库 app/lib，装机 /usr/local/bin）
_REPO_LIB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib")
for _cand in ("/usr/local/bin", "/usr/lib/fntv/python", _REPO_LIB,
              os.path.dirname(os.path.abspath(__file__))):
    if os.path.isdir(os.path.join(_cand, "fntv_contracts")):
        if _cand not in sys.path:
            sys.path.insert(0, _cand)
        break
from fntv_contracts import api as C_API, paths as C_PATHS, ports as C_PORTS


import json
import os
import socket
import posixpath
import stat
import sys
import tempfile
import time
import threading
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = C_PORTS.ALBUM
HOST = "127.0.0.1"
HERE = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(HERE, "static")

sys.path.insert(0, HERE)
try:
    from fnos_login import login as fnos_login
    from album_client import (
        AlbumAuthError,
        AlbumClient,
        has_session,
        read_cookies,
        refresh_cookies,
        start_cookie_refresher,
        _save_cookie_cache,
        set_session_cookie,
        read_nas_url_file,
    )
except Exception as _imp_err:  # 部署目录里客户端与后端同目录
    print("[album] 依赖导入失败：%r" % (_imp_err,), flush=True)
    AlbumAuthError = Exception
    AlbumClient = None
    has_session = None
    fnos_login = None
    set_session_cookie = None
    read_cookies = None
    refresh_cookies = None
    start_cookie_refresher = None
    read_nas_url_file = None

# 记住的账号口令（TV 是家用单机 kiosk：文件 0600、只允许本机页面读取）
NAS_HOST = ""


def _nas_host():
    """当前 NAS 主机名（cookie 域匹配用）。"""
    try:
        from urllib.parse import urlparse
        return urlparse(detect_nas_url()).hostname or ""
    except Exception:
        return ""


try:
    import cdp_cookies
except ImportError:
    cdp_cookies = None

try:
    import tvuser
    COOKIE_CACHE_FILE = tvuser.album_cookie_cache()
    CRED_FILE = tvuser.album_cred_file()
except ImportError:  # 部署缺文件时退回旧路径
    tvuser = None
    _fallback_dir = os.path.join(os.path.expanduser("~"), ".cache", "fnos-tv-album")
    COOKIE_CACHE_FILE = os.path.join(_fallback_dir, "cookies.txt")
    CRED_FILE = os.path.join(_fallback_dir, "credentials.json")


def load_creds():
    try:
        with open(CRED_FILE, encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict) and data.get("username") and data.get("password"):
            return data
    except (OSError, ValueError):
        pass
    return None


def save_creds(username, password):
    try:
        os.makedirs(os.path.dirname(CRED_FILE), exist_ok=True)
        tmp = CRED_FILE + ".part"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"username": username, "password": password}, fh,
                      ensure_ascii=False)
        os.chmod(tmp, 0o600)
        if tvuser is not None:
            tvuser.chown_to_session_user(tmp)
        os.replace(tmp, CRED_FILE)
        return True
    except OSError:
        return False


def clear_creds():
    try:
        os.unlink(CRED_FILE)
        return True
    except OSError:
        return False


# id -> 该照片的各类 URL（由列表接口填充）
_URLS = {}
_URLS_LOCK = threading.Lock()
# 上游（NAS 相册服务）并发闸：一次只放 4 个流请求，避免把服务打限流
_UP_SEM = threading.Semaphore(4)

# 照片缓存（BUG-2/8 修复）：私有目录 + 0600 + 总量上限。
# 旧实现写死 /tmp/fnos-tv-album-cache 且 0644：本机任何用户可抢注该目录
# 投假缓存、直接读走照片原图。与 native_player._private_dir 同一套教训。
_CACHE_MAX_BYTES = 512 * 1024 * 1024
_CACHE_DIR_MEMO = {"path": ""}


def _cache_dir():
    """私有缓存目录：XDG_RUNTIME_DIR 优先，其次 ~/.cache；都不行才 mkdtemp。

    候选路径必须本人所有、是真目录（非符号链接）、模式收为 0700；
    绝不信任公共 /tmp 下的固定路径。"""
    if _CACHE_DIR_MEMO["path"] and os.path.isdir(_CACHE_DIR_MEMO["path"]):
        return _CACHE_DIR_MEMO["path"]
    candidates = []
    xdg = os.environ.get("XDG_RUNTIME_DIR")
    if xdg:
        candidates.append(os.path.join(xdg, "fnos-tv-album-cache"))
    candidates.append(os.path.join(os.path.expanduser("~"),
                                   ".cache", "fnos-tv-album", "cache"))
    for path in candidates:
        try:
            os.makedirs(path, mode=0o700, exist_ok=True)
            st = os.lstat(path)
            if (stat.S_ISDIR(st.st_mode) and not stat.S_ISLNK(st.st_mode)
                    and st.st_uid == os.geteuid()):
                os.chmod(path, 0o700)
                _CACHE_DIR_MEMO["path"] = path
                return path
        except OSError:
            continue
    path = tempfile.mkdtemp(prefix="fnos-tv-album-cache-")
    _CACHE_DIR_MEMO["path"] = path
    return path


def _cache_evict(cache_dir):
    """总量超上限时按 mtime 从旧到新删（BUG-8：缓存只增不减会打满 /tmp）。"""
    try:
        entries = []
        total = 0
        for name in os.listdir(cache_dir):
            p = os.path.join(cache_dir, name)
            try:
                st = os.stat(p)
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):
                entries.append((st.st_mtime, st.st_size, p))
                total += st.st_size
        if total <= _CACHE_MAX_BYTES:
            return
        for _mt, size, p in sorted(entries):
            try:
                os.unlink(p)
                total -= size
            except OSError:
                pass
            if total <= _CACHE_MAX_BYTES:
                break
    except OSError:
        pass


def _norm_item(it):
    """把飞牛照片对象压成前端需要的字段。"""
    pid = it.get("id")
    th = (it.get("additional") or {}).get("thumbnail") or {}
    with _URLS_LOCK:
        _URLS[pid] = {
            "xs": th.get("xxsUrl") or th.get("xsUrl") or th.get("sUrl"),
            "s": th.get("sUrl") or th.get("xsUrl"),
            "m": th.get("mUrl") or th.get("sUrl"),
            "o": th.get("originalUrl") or th.get("mUrl") or th.get("sUrl"),
            "v": th.get("videoUrl") or "",
        }
    return {
        "id": pid,
        "name": it.get("fileName") or "",
        "time": it.get("dateTime") or "",
        "day": (it.get("dateTime") or "")[:10].replace(":", "-"),
        "type": it.get("fileType") or "",
        "category": it.get("category") or "photo",
        "w": it.get("width") or 0,
        "h": it.get("height") or 0,
        "mp": it.get("mp") or "",
        "size": it.get("fileSize") or 0,
    }


_NAS = {"t": 0.0, "url": ""}


def _local_ipv4():
    """本机所有可用 IPv4（默认路由地址排第一）。"""
    ips = []
    try:
        sk = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sk.connect(("223.5.5.5", 80))     # UDP connect 不发包，只取出口地址
            ip = sk.getsockname()[0]
            if ip and not ip.startswith("127."):
                ips.append(ip)
        finally:
            sk.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip not in ips and not ip.startswith("127."):
                ips.append(ip)
    except OSError:
        pass
    return ips


def detect_nas_url():
    """推断飞牛网关地址：挑一个 5667 端口真的能连上的本机 IP。

    与启动器里的 detect_nas_url 同一套思路；结果缓存 60 秒。
    """
    now = time.time()
    if _NAS["url"] and now - _NAS["t"] < 60:
        return _NAS["url"]
    # 优先用启动器落下的地址：登录 origin 必须和应用页一致，否则 cookie 分身。
    # read_nas_url_file 已校验属主/符号链接/内网地址，防 /tmp 投毒。
    url = read_nas_url_file() if read_nas_url_file else ""
    if url:
        _NAS["t"], _NAS["url"] = now, url.rstrip("/")
        return _NAS["url"]
    for ip in _local_ipv4():
        try:
            socket.create_connection((ip, 5667), timeout=0.5).close()
            url = "https://%s:5667" % ip
            _NAS["t"], _NAS["url"] = now, url
            return url
        except OSError:
            continue
    return _NAS["url"] or "https://127.0.0.1:5667"


class Handler(BaseHTTPRequestHandler):
    server_version = "fnos-tv-album/1.0"
    # 入向 socket 超时（FNTV-09 2026-12-10）：默认 None 会让慢速连接永久占线程。
    timeout = 30

    def log_message(self, fmt, *args):
        pass

    # ---------- 基础设施 ----------
    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    def _query(self):
        parsed = urllib.parse.urlparse(self.path)
        return parsed.path, urllib.parse.parse_qs(parsed.query)

    def _same_origin(self):
        """挡跨站 CSRF：浏览器发起的写请求必须来自本站。

        没有 Origin/Referer 的请求（本机 curl、服务间调用）放行——它们本就
        等价于本地权限；真正由其它网站发起的 POST 一定会带 Origin。
        """
        origin = (self.headers.get("Origin") or "").strip()
        if not origin:
            referer = (self.headers.get("Referer") or "").strip()
            if not referer:
                return True
            parsed = urllib.parse.urlparse(referer)
            origin = "%s://%s" % (parsed.scheme, parsed.netloc)
        return origin in ("http://127.0.0.1:%d" % PORT,
                          "http://localhost:%d" % PORT)

    def _referer_is_album(self):
        """auto-login 只接受相册页自己发起的顶层跳转。

        审计 2026-11-24：这个接口会把 NAS 密码拼进 302 Location，而
        `127.0.0.1` 对本机所有用户可见。原来任何本机进程 curl 一次就能拿到
        明文口令。这里要求 Referer 必须是相册页本身，并尽量用
        Sec-Fetch-* 再收一道；curl 可以伪造头，但至少挡住了「随手扫端口
        就能读密码」的路径。彻底方案需按桌面用户做本地鉴权（见审计报告）。
        """
        ref = (self.headers.get("Referer") or "").strip()
        if not ref:
            return False
        parsed = urllib.parse.urlparse(ref)
        origin = "%s://%s" % (parsed.scheme, parsed.netloc)
        if origin not in ("http://127.0.0.1:%d" % PORT,
                          "http://localhost:%d" % PORT):
            return False
        site = (self.headers.get("Sec-Fetch-Site") or "").strip()
        if site and site not in ("same-origin", "none"):
            return False
        mode = (self.headers.get("Sec-Fetch-Mode") or "").strip()
        if mode and mode != "navigate":
            return False
        return True

    def _emit_auto_login(self, back="/"):
        """用已保存的凭据**服务端**登录，然后把会话写回浏览器。

        审计 v2 F-09（2026-12-09）：原来这里把 NAS 密码拼进 302 的 Location
        （`/login#tvu=<user>&tvp=<pass>`），只要有人能触发这个跳转（curl 伪造
        Referer 即可），密码就落进浏览器历史/地址栏/崩溃快照。现在完全不走
        登录页：后端自己登录（`ensure_server_session`，0.1 秒级），再把这个
        ost 注入 Chromium，最后 302 回相册自己的页面。URL 里只有页码。
        """
        if not self._referer_is_album():
            return self._json(403, {"ok": False, "error": "forbidden"})
        creds = load_creds()
        if not creds:
            return self._json(401, {"ok": False, "error": "no_creds"})
        if not back.startswith("/"):
            back = "/"          # 只允许站内回跳，防开放重定向
        ok = False
        try:
            ok = bool(ensure_server_session(force=True))
        except Exception:
            traceback.print_exc()
        if ok:
            # 浏览器里也要有会话，否则桌面内的 NAS 页面（影视/音乐）还是未登录
            try:
                if cdp_cookies is not None and read_cookies:
                    ck = read_cookies()
                    host = _nas_host()
                    if ck and host:
                        cdp_cookies.write_cookies(host, ck)
            except Exception:
                traceback.print_exc()
        dest = "http://127.0.0.1:%d%s" % (PORT, back)
        dest += ("&" if "?" in dest else "?") + ("justlogin=1" if ok else "loginfail=1")
        self.send_response(302)
        self.send_header("Location", dest)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Length", "0")
        self.end_headers()

    # ---------- 路由 ----------
    def do_GET(self):
        path, q = self._query()
        try:
            if path == "/api/status":
                return self._api_status()
            if path in ("/api/photos", "/thumb", "/orig"):
                # 这三个才真的要 NAS 会话；页面静态资源必须立刻发出去，
                # 否则电视上先白屏，用户以为又卡死了。
                wait_session_ready()
            if path == "/api/photos":
                return self._api_photos(q)
            if path == "/api/refresh_cookies":
                try:
                    val = refresh_cookies() if refresh_cookies else ""
                except Exception:
                    val = ""
                return self._json(200, {"ok": True, "hasCookies": "ost=" in (val or "")})
            if path == "/api/creds":
                c = load_creds()
                if c:
                    # 安全：绝不回显密码。原来这里直接返回 password，本机任何
                    # 进程 GET 一次就能拿到 NAS 明文口令。
                    return self._json(200, {"ok": True, "saved": True,
                                            "username": c["username"],
                                            "has_password": bool(c["password"])})
                return self._json(200, {"ok": True, "saved": False})
            if path == "/api/auto-login":
                return self._emit_auto_login((q.get("back") or ["/"])[0])
            if path == "/thumb":
                size = (q.get("s") or ["m"])[0]
                return self._binary(q, size)
            if path == "/orig":
                return self._binary(q, "o")
            return self._static(path)
        except Exception:
            traceback.print_exc()
            self._json(500, {"ok": False, "error": "internal"})

    def do_POST(self):
        path, _q = self._query()
        try:
            # 跨站页面不得改写本机凭据（CSRF 防护）
            if not self._same_origin():
                return self._json(403, {"ok": False, "error": "cross-origin"})
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            if length < 0 or length > 1024 * 1024:
                return self._json(413, {"ok": False, "error": "body too large"})
            raw = self.rfile.read(length) if length else b"{}"
            try:
                body = json.loads(raw.decode("utf-8") or "{}")
            except ValueError:
                body = {}
            if path == "/api/creds":
                user = (body.get("username") or "").strip()
                pwd = body.get("password") or ""
                if not user or not pwd:
                    return self._json(400, {"ok": False, "error": "empty"})
                return self._json(200, {"ok": save_creds(user, pwd)})
            if path == "/api/creds/clear":
                return self._json(200, {"ok": clear_creds()})
            return self._json(404, {"ok": False, "error": "not found"})
        except Exception:
            traceback.print_exc()
            return self._json(500, {"ok": False, "error": "internal"})

    # ---------- API ----------
    def _client(self):
        if AlbumClient is None:
            raise RuntimeError("album_client 缺失")
        return AlbumClient()

    def _api_status(self):
        try:
            ck = read_cookies() if read_cookies else ""
        except Exception:
            ck = ""
        self._json(200, {
            "ok": True,
            "loggedIn": bool(has_session(ck)) if has_session else ("ost=" in ck),
            "nasUrl": detect_nas_url(),
            "hasCreds": load_creds() is not None,
        })

    def _api_photos(self, q):
        start = (q.get("start") or ["2020:01:01 00:00:00"])[0]
        end = (q.get("end") or ["2099:12:31 23:59:59"])[0]
        # BUG-8 修复：非法参数原来直接 int() 抛错变 500；limit 无上限可让
        # 上游一次拉全量。改为显式 400 + 夹取范围。
        try:
            limit = int((q.get("limit") or ["300"])[0])
            offset = int((q.get("offset") or ["0"])[0])
        except (TypeError, ValueError):
            return self._json(400, {"ok": False,
                                    "error": "limit/offset 必须是整数"})
        limit = max(1, min(limit, 1000))
        offset = max(0, offset)
        c = self._client()

        def _fetch():
            return c.list_photos(start, end, limit=limit, offset=offset)

        try:
            r = _fetch()
        except AlbumAuthError:
            # 会话过期：反复重读 cookie 再试几次——刚在浏览器里登录完时，
            # Chromium 落盘 cookie 有几百毫秒延迟，太早判定会误报「未登录」。
            r = None
            for attempt in range(4):
                if refresh_cookies is None:
                    break
                time.sleep(0.35 * (attempt + 1))
                refresh_cookies()
                try:
                    r = _fetch()
                    break
                except AlbumAuthError:
                    continue
            if r is None:
                # 缓存里的 cookie 可能只剩 osrt（长效刷新令牌），列表接口要 ost。
                # 直接用面板账号服务端重登一次（0.1 秒），再重试。
                try:
                    if ensure_server_session(force=True):
                        r = _fetch()
                except Exception:
                    r = None
            if r is None:
                return self._json(401, {"ok": False, "error": "auth"})
        if r.get("code") not in (0, None):
            # 飞牛用 code 表达失败（401 语义也在里面）
            if refresh_cookies is not None:
                refresh_cookies()
                r = _fetch()
        if r.get("code") not in (0, None):
            return self._json(401, {"ok": False, "error": "auth", "detail": r})
        data = r.get("data") or {}
        items = [_norm_item(x) for x in (data.get("list") or [])]
        items.sort(key=lambda x: x["time"], reverse=True)
        days = []
        cur = None
        for it in items:
            if cur is None or cur["day"] != it["day"]:
                cur = {"day": it["day"], "items": []}
                days.append(cur)
            cur["items"].append(it)
        self._json(200, {"ok": True, "total": len(items), "days": days})

    def _binary(self, q, size):
        pid = (q.get("id") or [""])[0]
        try:
            pid = int(pid)
        except (TypeError, ValueError):
            return self._json(400, {"ok": False, "error": "bad id"})
        # size 参与缓存文件名拼接：只认固定档位，杜绝路径分量注入
        if size not in ("xs", "s", "m", "o", "v"):
            size = "m"
        with _URLS_LOCK:
            urls = _URLS.get(pid)
        if not urls:
            return self._json(404, {"ok": False, "error": "unknown photo"})
        target = urls.get(size) or urls.get("m")
        if not target:
            return self._json(404, {"ok": False, "error": "no url"})
        cache_dir = _cache_dir()
        cache_file = os.path.join(cache_dir, "%s-%s.bin" % (pid, size))
        try:
            if os.path.isfile(cache_file):
                with open(cache_file, "rb") as f:
                    return self._send_blob(f.read())
        except OSError:
            pass
        c = self._client()
        blob = None
        last_err = None
        for attempt in range(2):
            try:
                with _UP_SEM:
                    blob = c.stream(target)
                break
            except AlbumAuthError as exc:
                return self._json(401, {"ok": False, "error": "auth"})
            except Exception as exc:          # 上游偶发超时：重试一次
                last_err = exc
                time.sleep(0.25 * (attempt + 1))
        if blob is None:
            return self._json(503, {"ok": False, "error": "upstream",
                                    "detail": str(last_err)[:120]})
        try:
            os.makedirs(cache_dir, exist_ok=True)
            tmp = cache_file + ".part"
            # 0600：照片内容不给本机其他用户读（BUG-2）
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(blob)
            os.replace(tmp, cache_file)
            _cache_evict(cache_dir)
        except OSError:
            pass
        self._send_blob(blob)

    def _send_blob(self, blob):
        ctype = "image/jpeg"
        if blob[:4] == b"\x89PNG":
            ctype = "image/png"
        elif blob[:4] == b"RIFF":
            ctype = "image/webp"
        self._send(200, blob, ctype, {"Cache-Control": "public, max-age=86400"})

    # ---------- 静态文件 ----------
    def _static(self, path):
        if path in ("", "/"):
            path = "/index.html"
        safe = posixpath.normpath(path).lstrip("/")
        if safe.startswith(".."):
            return self._json(403, {"ok": False, "error": "forbidden"})
        full = os.path.join(STATIC_DIR, safe)
        if not os.path.isfile(full):
            return self._json(404, {"ok": False, "error": "not found"})
        ctype = "application/octet-stream"
        if full.endswith(".html"):
            ctype = "text/html; charset=utf-8"
        elif full.endswith(".js"):
            ctype = "application/javascript; charset=utf-8"
        elif full.endswith(".css"):
            ctype = "text/css; charset=utf-8"
        elif full.endswith(".svg"):
            ctype = "image/svg+xml"
        elif full.endswith(".png"):
            ctype = "image/png"
        elif full.endswith(".jpg"):
            ctype = "image/jpeg"
        with open(full, "rb") as f:
            self._send(200, f.read(), ctype)


class AlbumServer(ThreadingHTTPServer):
    # 相册网格首屏会并发拉十几张缩略图；默认 backlog=5 会把连接直接打回 500。
    # listen backlog 属于 server 而不是 handler，必须在这里声明。
    request_queue_size = 128


# 会话预热完成标志。main() 先 bind，再做登录/注入这类要打 NAS 的慢活，
# 这期间 API 请求等这个事件，而不是直接 401。
SESSION_READY = threading.Event()
SESSION_WARMING = False          # main() 真的起了预热线程才置 True
SESSION_READY_WAIT = 25.0        # 单个 API 请求最多等这么久（NAS 慢也不报错）


def wait_session_ready(timeout=None):
    """等预热完成；超时也继续处理（宁可让上层 API 自己报 401 让页面引导登录）。"""
    if SESSION_READY.is_set() or not SESSION_WARMING:
        return True
    return SESSION_READY.wait(SESSION_READY_WAIT if timeout is None else timeout)


def _ensure_static_readable():
    """确保静态目录权限正确。

    部署时如果不小心把目录 chmod 成 644（丢了 x 位），root 起的服务照样能读，
    换成 tvuser 起就整站 404——真机上表现为「退出再进相册是一片 JSON 404」。
    这里启动时自检并纠正一次。
    """
    index = os.path.join(STATIC_DIR, "index.html")
    if os.access(index, os.R_OK):
        return True
    try:
        for root, dirs, files in os.walk(STATIC_DIR):
            os.chmod(root, 0o755)
            for name in files:
                os.chmod(os.path.join(root, name), 0o644)
        os.chmod(STATIC_DIR, 0o755)
    except OSError:
        pass
    ok = os.access(index, os.R_OK)
    if not ok:
        print("[album] 静态目录不可读：%s（权限或路径有问题）" % STATIC_DIR, flush=True)
    return ok


def ensure_server_session(force=False):
    """没有会话（或 force=True 时会话已失效）时用面板账号密码服务端直接登录。

    这是「零登录页」的关键：不再依赖浏览器登录页和 Chromium 落盘，
    后端自己拿到 ost（登录返回的 token 就是 ost cookie）。
    """
    try:
        cur = read_cookies() if read_cookies else ""
        if not force and has_session and has_session(cur):
            return True
        creds = load_creds()
        if not creds or fnos_login is None:
            return False
        ck = fnos_login(detect_nas_url(), creds.get("username", ""),
                        creds.get("password", ""))
        if not ck:
            print("[album] 服务端登录失败（账号密码或网络问题）", flush=True)
            return False
        try:
            if set_session_cookie is not None:
                set_session_cookie(ck)
            else:
                _save_cookie_cache(ck)
        except Exception:
            pass
        print("[album] 服务端登录成功（纯 Python，无需浏览器）", flush=True)
        return True
    except Exception as exc:
        print("[album] 服务端登录异常：%r" % (exc,), flush=True)
        return False


def start_cookie_injector():
    """开机把会话 cookie 注入回 Chromium（影视/音乐/相册共用）。

    为什么放在相册后端而不是启动器：注入要走 DevTools 协议，而 Chromium 的
    调试端口在开机后十几秒才就绪，Qt 主线程里重试容易和界面/加载抢资源
    （实测启动器里一直读不到端口，同一个调用在普通 Python 进程里秒成）。
    后端是独立进程，用普通线程重试最稳。

    注入两拨：
      1. NAS 会话 ost（从缓存文件，或者现场用账号密码登录）
      2. 影视/音乐的 app token（Trim-MC-token / music-token，纯 HTTP 现取）
    """
    def _loop():
        import time as _t
        host = _nas_host()
        got_session = False
        got_apps = False
        for _ in range(45):                      # 最多 90 秒
            try:
                if cdp_cookies is None:
                    return
                if not cdp_cookies.available():
                    _t.sleep(2)
                    continue

                if not got_session:
                    cur = cdp_cookies.read_cookies(host) if host else ""
                    if cur and ("ost=" in cur or "osrt=" in cur):
                        got_session = True
                    else:
                        cached = ""
                        try:
                            with open(COOKIE_CACHE_FILE, encoding="utf-8") as fh:
                                cached = fh.read().strip()
                        except OSError:
                            cached = ""
                        if not cached and fnos_login and host:
                            creds = load_creds()
                            if creds:
                                cached = fnos_login(
                                    detect_nas_url(), creds.get("username", ""),
                                    creds.get("password", ""))
                                if cached:
                                    try:
                                        _save_cookie_cache(cached)
                                    except Exception:
                                        pass
                        if cached:
                            n = cdp_cookies.write_cookies(host, cached)
                            if n:
                                print("[album] NAS 会话 cookie 注入完成（%d 个）" % n,
                                      flush=True)
                                got_session = True

                if not got_apps and fnos_login is not None and host:
                    creds = load_creds()
                    if creds:
                        try:
                            from fnos_login import app_cookies as _app_cookies
                            cs = _app_cookies(detect_nas_url(),
                                              creds.get("username", ""),
                                              creds.get("password", ""))
                        except Exception:
                            cs = {}
                        if cs:
                            header = "; ".join("%s=%s" % (k, v) for k, v in cs.items())
                            n = cdp_cookies.write_cookies(host, header)
                            if n:
                                print("[album] 影视/音乐 token 注入完成（%d 个）" % n,
                                      flush=True)
                                got_apps = True
                        else:
                            got_apps = True          # 拿不到就别死循环
                if got_session and got_apps:
                    return
            except Exception:
                pass
            _t.sleep(2)

    threading.Thread(target=_loop, name="cookie-inject", daemon=True).start()


def _warm_session():
    """服务端登录 + cookie 刷新/注入。可能打 NAS，所以只在后台线程跑。"""
    try:
        if start_cookie_refresher is not None:
            # 开机直接做一次服务端登录（0.1 秒）：缓存里的 ost 可能已过期，只有
            # osrt 时列表接口会 401。与其等第一个请求去踩 401 再补登（3.7 秒），
            # 不如启动时就换成新的。
            ensure_server_session(force=True)
            start_cookie_refresher()      # 后台每 30s 刷新一次会话 cookie
            start_cookie_injector()       # 开机把缓存 cookie 注入 Chromium（免登录）
            refresh_cookies()             # 启动时先同步读一次，首个请求不用等
    except Exception:
        traceback.print_exc()
    finally:
        SESSION_READY.set()


def main():
    _ensure_static_readable()
    # 先把端口绑上，再做会话预热。
    # 真机 2026-11-29：相册打不开，电视上是 Chromium 的
    # 「127.0.0.1 拒绝连接 / ERR_CONNECTION_REFUSED」。原因是预热全都排在
    # bind 之前同步执行，而 ensure_server_session() 要打 NAS，那一次慢了十几
    # 秒，端口一直没监听；启动器等 6 秒就照旧加载页面，于是只剩错误页
    #（而且那个错误页不会自己重试）。现在 bind 和预热解耦，端口立刻可用，
    # 预热期间 /api/photos、/thumb、/orig 在 wait_session_ready() 上等，
    # 页面能先渲染出「加载中」，登录好了列表自然出来。
    ThreadingHTTPServer.allow_reuse_address = True
    httpd = AlbumServer((HOST, PORT), Handler)
    print("fnos TV album server on http://%s:%d" % (HOST, PORT), flush=True)
    global SESSION_WARMING
    SESSION_WARMING = True
    threading.Thread(target=_warm_session, name="session-warm", daemon=True).start()
    httpd.serve_forever()


if __name__ == "__main__":
    main()