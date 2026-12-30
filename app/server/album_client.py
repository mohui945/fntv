"""飞牛相册 API 客户端（鉴权逆向产物）。

鉴权三要素：
1. Chromium 档案里的 httpOnly 会话 cookie：ost / osrt
2. 每次请求的 authx 签名头（见 sign_authx）
3. 无第三方依赖，仅标准库

用法：
    c = AlbumClient()
    print(c.list_photos("2026:10:19 00:00:00", "2026:10:19 23:59:59", limit=10))
"""

import hashlib
import http.client
import ipaddress
import json
import os
import stat
import random
import re
import shutil
import socket
import sqlite3
import ssl
import tempfile
import threading
import time
import urllib.parse
import urllib.error
import urllib.request

try:
    import tls_pin
except ImportError:  # 部署缺文件时退回旧行为，不阻塞相册
    tls_pin = None

try:
    import tvuser
except ImportError:  # 部署缺文件时退回旧路径
    tvuser = None

if tvuser is not None:
    _SESSION_HOME = tvuser.user_home()
    _SESSION_USER = tvuser.session_user()
else:  # 缺 tvuser 模块时按当前进程用户推导，绝不写死某个用户名
    import pwd as _pwd
    try:
        _pw = _pwd.getpwuid(os.getuid())
        _SESSION_HOME, _SESSION_USER = _pw.pw_dir, _pw.pw_name
    except KeyError:
        _SESSION_HOME, _SESSION_USER = os.path.expanduser("~"), ""

SALT = "NDzZTVxnRKP8Z0jXg1VAMonaG8akvh"
API_KEY = "EAECCF25-80A6-4666-A7C2-A76904A74AB6"

# NAS 基地址不再硬编码：按「环境变量 > 启动器落盘 > 本机探测」解析。
# 早期写死一个固定 NAS 地址，换一台机器后整站打到错误主机（相册全部 401/超时）。
NAS_URL_FILE = "/tmp/fnos-tv-nas-url"


def _local_ipv4():
    """本机所有非回环 IPv4，用于探测哪个地址真的连得上 5667。"""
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


def _local_hosts():
    """本机可用的访问主机名：回环 + 本机网卡 IP + 本机主机名。"""
    hosts = {"127.0.0.1", "localhost", "::1"}
    try:
        hn = (socket.gethostname() or "").strip().lower()
        if hn:
            hosts.add(hn)
            hosts.add(hn.split(".")[0])
    except OSError:
        pass
    hosts.update(str(ip).strip().lower() for ip in _local_ipv4())
    return hosts


def _valid_nas_url(url):
    """只接受 http(s) + 本机地址（回环或本机网卡 IP）。

    相册固定只连本机 NAS，不接受手填或外部来源的远程地址。启动器把地址写
    在 /tmp，该文件可被低权用户改写；若不校验，账号密码会被发往攻击者
    主机（凭据外发）。这里同时拒绝远程内网主机、公网域名与脚本协议。
    """
    try:
        p = urllib.parse.urlparse(url)
        if p.scheme not in ("http", "https"):
            return False
        host = (p.hostname or "").strip().lower()
        if not host:
            return False
        try:
            if ipaddress.ip_address(host).is_loopback:
                return True
        except ValueError:
            pass
        return host in _local_hosts()
    except Exception:
        return False


def read_nas_url_file():
    """读启动器落下的 NAS 地址。

    /tmp 是全局可写：除校验 URL 必须是内网地址外，还要求文件不是符号链接、
    属主是当前用户或 root。否则低权用户可抢先建文件，把凭据发往自己的主机。
    """
    try:
        import stat as _stat
        st = os.lstat(NAS_URL_FILE)
        if _stat.S_ISLNK(st.st_mode):
            return ""
        if hasattr(os, "geteuid") and st.st_uid not in (0, os.geteuid()):
            return ""
        with open(NAS_URL_FILE, encoding="utf-8") as fh:
            url = fh.read().strip()
        return url if _valid_nas_url(url) else ""
    except OSError:
        return ""


def resolve_base():
    """解析当前 NAS 基地址（优先同一会话的 origin，避免 cookie 分身）。"""
    env = (os.environ.get("FNOS_NAS_URL") or "").strip()
    if env and _valid_nas_url(env):
        return env.rstrip("/")
    url = read_nas_url_file()
    if url:
        return url.rstrip("/")
    for ip in _local_ipv4():
        try:
            socket.create_connection((ip, 5667), timeout=0.5).close()
            return "https://%s:5667" % ip
        except OSError:
            continue
    return "https://127.0.0.1:5667"
# 纯原生模式：会话 cookie 只存本应用缓存文件，不再读 Chromium 档案。
COOKIE_DB = os.path.join(_SESSION_HOME, ".cache", "fnos-tv-album", "cookies.txt")


def _md5(s):
    return hashlib.md5(s.encode("utf-8")).hexdigest()


def _hash_payload(x):
    """前端 it()：先非法百分号转义修正，再 decodeURIComponent，再 md5。"""
    x2 = re.sub(r"%(?![0-9A-Fa-f]{2})", "%25", x)
    return _md5(urllib.parse.unquote(x2))


def sign_authx(path, method="GET", params=None, data=None):
    """按前端算法生成 authx 头。path 需含 /p 或 /v 前缀。"""
    if method.upper() == "GET":
        src = "&".join("%s=%s" % (k, params[k]) for k in sorted(params or {}))
    else:
        src = json.dumps(data, separators=(",", ":"), ensure_ascii=False) if data is not None else ""
    payload = _hash_payload(src)
    nonce = str(random.randint(100000, 999999))
    ts = str(int(time.time() * 1000))
    sign = _md5("%s_%s_%s_%s_%s_%s" % (SALT, path, nonce, ts, payload, API_KEY))
    return "nonce=%s&timestamp=%s&sign=%s" % (nonce, ts, sign)


class AlbumAuthError(Exception):
    """上游返回 401/403：会话失效，需要重新登录。"""


_CK_SERVER_AUTH = [False]
_CK_CACHE = {"t": 0.0, "v": ""}
_CK_LOCK = threading.Lock()
_CK_TTL = 60.0          # 缓存有效期；后台刷新线程负责更新
_CK_REFRESHING = [False]


# 我们自己落盘的会话备份：Chromium 的 ost 是「会话 cookie」，正常退出浏览器
# 会被清掉。只要 osrt（持久 cookie）还在，把上次读到的整份 cookie 存下来继续用，
# 用户就不必重新登录。
COOKIE_CACHE_FILE = os.path.join(_SESSION_HOME, ".cache", "fnos-tv-album",
                                 "cookies.txt")


def _save_cookie_cache(val):
    """把 cookie 备份落盘。

    服务可能以 root（人工调试）或会话用户（启动器拉起）运行，两种情况下都要
    保证下一次谁都能写：文件属主统一成会话用户。
    """
    try:
        os.makedirs(os.path.dirname(COOKIE_CACHE_FILE), exist_ok=True)
        tmp = COOKIE_CACHE_FILE + ".part"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(val)
        os.chmod(tmp, 0o600)
        if tvuser is not None:
            tvuser.chown_to_session_user(tmp, _SESSION_USER)
        os.replace(tmp, COOKIE_CACHE_FILE)
    except OSError:
        pass


def _load_cookie_cache():
    try:
        if os.path.islink(COOKIE_CACHE_FILE):
            return ""
        st = os.stat(COOKIE_CACHE_FILE)
        if not stat.S_ISREG(st.st_mode) or (st.st_mode & 0o077):
            return ""
        with open(COOKIE_CACHE_FILE, encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def _read_cookie_file(path):
    """读纯 Python 登录落盘的 cookie（整行 `ost=...`）。"""
    try:
        with open(path, encoding="utf-8") as fh:
            val = fh.read().strip()
        return val if "ost=" in val or "osrt=" in val else ""
    except OSError:
        return ""


_OST_RE = re.compile(r"(?:^|;\s*)(?:ost|osrt)=([^;\s]+)")
_OST_ONLY_RE = re.compile(r"(?:^|;\s*)ost=([^;\s]+)")


def has_session(cookie_header):
    """cookie 里真的有非空 ost 才算登录态。

    踩过的坑：清理过浏览器 cookie 后库里会残留 "ost="，只判断子串 "ost="
    会把它当成已登录，于是一直 401 而不是去重新登录。
    """
    return bool(_OST_RE.search(cookie_header or ""))


def _nas_host():
    """当前 NAS 的主机名（cookie 域匹配用）。"""
    try:
        from urllib.parse import urlparse
        host = urlparse(resolve_base()).hostname or ""
        return host
    except Exception:
        return ""


def _read_cookies_once(db_path=None):
    """只读纯 Python 登录/缓存落下的会话，不再经 Chromium 或 CDP。"""
    val = _read_cookie_file(COOKIE_CACHE_FILE)
    if not val and db_path:
        val = _read_cookie_file(db_path)
    if val:
        _save_cookie_cache(val)
        return val
    return _load_cookie_cache()




def _has_ost(header):
    """是否含**非空**的 ost（osrt 不算；空 ost= 也不算）。"""
    m = _OST_ONLY_RE.search(header or "")
    return bool(m and len(m.group(1)) > 8)


def refresh_cookies(db_path=COOKIE_DB):
    """强制刷新缓存；并发调用会被合并。

    注意：如果手里已经有**服务端登录**拿到的会话（set_session_cookie 置位），
    就不要再从 Chromium 里读——浏览器里那份可能是过期的 ost 或空值，覆盖回来
    会让每个请求都 401（表现为每次打开相册都要 3 秒重登）。
    """
    with _CK_LOCK:
        if _CK_SERVER_AUTH[0] and _has_ost(_CK_CACHE["v"]):
            return _CK_CACHE["v"]
        if _CK_REFRESHING[0]:
            return _CK_CACHE["v"]
        _CK_REFRESHING[0] = True
    try:
        val = _read_cookies_once(db_path)
        with _CK_LOCK:
            cur = _CK_CACHE["v"] or ""
            # 不要用「没有 ost 的浏览器 cookie」覆盖掉服务端登录拿到的有效会话：
            # Chromium 里可能只剩 osrt 或干脆没有，后台刷新线程每 30 秒会跑一次，
            # 一旦覆盖，下一个请求又会 401（表现为首次打开相册 3.7 秒）。
            if val and (_has_ost(val) or not _has_ost(cur)):
                _CK_CACHE["t"] = time.time()
                _CK_CACHE["v"] = val
            return _CK_CACHE["v"]
    finally:
        with _CK_LOCK:
            _CK_REFRESHING[0] = False


def read_cookies(db_path=COOKIE_DB, use_cache=True):
    """读会话 cookie（含 httpOnly）。

    设计：请求线程只读内存缓存（毫秒级、零文件 IO），文件读取由后台线程每
    30 秒做一次。Chromium 正在写 cookie 库时并发读很容易拿到半截文件
    （no such table: cookies），这是之前缩略图批量 500 的根因。
    """
    with _CK_LOCK:
        v = _CK_CACHE["v"]
        fresh = (time.time() - _CK_CACHE["t"]) < _CK_TTL
    if v and (fresh or not use_cache):
        return v
    return refresh_cookies(db_path)


def set_session_cookie(header):
    """把服务端登录拿到的 cookie 直接灌进内存缓存（并落盘）。

    为什么需要：read_cookies() 优先读内存缓存（30 秒 TTL），后台刷新线程只从
    Chromium 里读。服务端登录拿到的 ost 不经过浏览器，光写缓存文件的话，
    下一个请求还是拿到内存里那份过期的旧 cookie，于是继续 401。
    """
    if not header:
        return False
    try:
        with _CK_LOCK:
            _CK_CACHE["v"] = header
            _CK_CACHE["t"] = time.time()
            _CK_SERVER_AUTH[0] = True
        try:
            _save_cookie_cache(header)
        except Exception:
            pass
        return True
    except Exception:
        return False


def start_cookie_refresher(db_path=COOKIE_DB, interval=30.0):
    """后台线程定期刷新 cookie 缓存；返回 Thread。"""
    def _loop():
        while True:
            try:
                refresh_cookies(db_path)
            except Exception:
                pass
            time.sleep(interval)

    t = threading.Thread(target=_loop, name="cookie-refresher", daemon=True)
    t.start()
    return t


class AlbumClient:
    def __init__(self, base=None, cookie_db=COOKIE_DB):
        base = (base or "").strip().rstrip("/")
        if base and not _valid_nas_url(base):
            base = ""
        self.base = (base or resolve_base()).rstrip("/")
        self.cookie_db = cookie_db
        if tls_pin is not None:
            # 自签证书 + TOFU 指纹固定：既不因 CA 校验失败而瘫痪，
            # 又能挡住证书替换型中间人（详见 tls_pin.py）。
            self.opener = tls_pin.pinned_opener()
        else:
            # 部署缺 tls_pin.py 时退回旧行为，避免整站不可用
            ctx = ssl._create_unverified_context()

            class _NoVerify(urllib.request.HTTPSHandler):
                def https_open(self, req):
                    return self.do_open(http.client.HTTPSConnection, req, context=ctx)

            self.opener = urllib.request.build_opener(_NoVerify)

    def request(self, path, method="GET", params=None, data=None):
        url = self.base + path
        if params:
            q = "&".join(
                "%s=%s" % (k, urllib.parse.quote(str(params[k]), safe=":"))
                for k in params
            ).replace("%20", "+")
            url += "?" + q
        headers = {
            "authx": sign_authx(path, method, params, data),
            "Accept": "application/json, text/plain, */*",
            "Cookie": read_cookies(self.cookie_db),
        }
        body = None
        if method.upper() != "GET" and data is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=body, headers=headers, method=method.upper())
        try:
            with self.opener.open(req, timeout=20) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                raise AlbumAuthError("upstream %d" % exc.code) from exc
            raise

    def list_photos(self, start, end, limit=60, offset=0, mode="index"):
        return self.request(
            "/p/api/v1/gallery/getList",
            params={
                "start_time": start,
                "end_time": end,
                "limit": limit,
                "offset": offset,
                "mode": mode,
            },
        )

    def stream(self, stream_path):
        """stream_path 形如 /p/api/v1/stream/p/t/3/s/<uuid>。返回 bytes。"""
        path = stream_path.split("?")[0]
        req = urllib.request.Request(
            self.base + stream_path,
            headers={
                "authx": sign_authx(path, "GET", {}),
                "Cookie": read_cookies(self.cookie_db),
            },
        )
        try:
            with self.opener.open(req, timeout=30) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                raise AlbumAuthError("upstream %d" % exc.code) from exc
            raise

def prewarm_session(nas_url, username, password, timeout=10.0, login_fn=None):
    """纯 Python 登录 NAS 并写入相册会话缓存（不依赖浏览器/CDP）。

    ``login_fn`` 由调用方显式注入（通常是 fnos_login.login），本模块不直接
    依赖登录实现；返回 True 表示已拿到非空 ost 并缓存。
    """
    if not username or not password or not callable(login_fn):
        return False
    _fnos_login = login_fn
    try:
        ck = _fnos_login(nas_url, username, password, timeout=timeout)
    except Exception:
        ck = ""
    if not ck or not _has_ost(ck):
        return False
    set_session_cookie(ck)
    return True
