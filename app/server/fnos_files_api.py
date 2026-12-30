# coding: utf-8
"""fnOS 文件服务（WebSocket）登录与文件读写客户端。

由 TV 面板的「文件管理器连接」发起登录，面板与 8768 文件后端共用同一份
会话文件（包用户 HOME 下 0600）。登录流程分两步：

1. ``ws://<nas>:5666/websocket?type=main`` 加密登录（ver=2）：拿到 ticket 与
   经本次 AES-CBC 会话密钥加密的 secret（解密后是 HMAC-SHA256 的 16 字节 key）。
2. ``POST /app/ticket`` 换 ``ost`` / ``osrt`` cookie，再连
   ``ws://<nas>:5666/websocket?type=file``，``util.getSI`` + 签名请求
   ``user.authToken`` 握手。之后每条请求是 ``b64(HMAC) + 紧凑 JSON``。

文件列表走 ``file.ls``（流式多帧，必须收到带 ``result`` 的终帧），下载走
``file.download`` 拿带签名的 HTTP URL（支持 Range）。

本模块只负责协议、会话文件与目录映射；不负责 TV 面板展示，也不处理 Range
HTTP 代理（由 8768 后端完成）。
"""

import asyncio
import base64
import hashlib
import hmac
import json
import os
import random
import string
import tempfile
import time
import urllib.parse
import urllib.request

__all__ = [
    "AuthExpired",
    "FileSessionError",
    "normalize_server",
    "load_session",
    "save_session",
    "public_state",
    "login",
    "logout",
    "remote_session",
    "is_remote_path",
    "to_virtual_path",
    "virtual_to_rel",
    "list_remote",
    "remote_download_url",
]

PREFIX = "fnfile:"
PERSONAL_LABEL = "我的文件"
KEYCHARS = string.digits + string.ascii_lowercase + string.ascii_uppercase

VIDEO_EXTS = {"mp4", "mkv", "webm", "ts", "flv", "mov", "avi",
              "m2ts", "mts", "mpg", "mpeg", "rmvb", "wmv"}
AUDIO_EXTS = {"mp3", "aac", "flac", "ogg", "wav", "m4a", "opus",
              "ape", "wma", "amr"}
IMAGE_EXTS = {"jpg", "jpeg", "png", "webp", "gif", "bmp", "heic",
              "heif", "avif", "tiff"}


class FileSessionError(RuntimeError):
    """文件服务登录/访问失败（可直接展示给用户）。"""


class AuthExpired(FileSessionError):
    """文件的 cookie/secret 已失效，需要重新登录。"""


def normalize_server(value):
    """只填 IP/主机时补全 http://<IP>:5666；去掉 /v 和尾斜杠。"""
    s = str(value or "").strip()
    if not s:
        return ""
    if "://" in s:
        scheme, rest = s.split("://", 1)
    else:
        scheme, rest = "http", s
    hostport, sep, path = rest.partition("/")
    if hostport and scheme.lower() == "http":
        has_port = ("]:" in hostport) if hostport.startswith("[") else (":" in hostport)
        if not has_port:
            if hostport.count(":") > 1 and not hostport.startswith("["):
                hostport = "[" + hostport + "]"
            hostport += ":5666"
    s = "%s://%s%s%s" % (scheme, hostport, sep, path)
    s = s.rstrip("/")
    if s.endswith("/v"):
        s = s[:-2].rstrip("/")
    return s


def _session_file():
    override = os.environ.get("FNOS_TV_FILES_SESSION")
    if override:
        return override
    home = (os.environ.get("TRIM_PKGHOME") or os.environ.get("HOME")
            or os.path.expanduser("~"))
    return os.path.join(home, ".cache", "fnos-tv-files", "session.json")


def load_session():
    path = _session_file()
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_session(data):
    """原子写入会话文件，目录 0700 / 文件 0600。"""
    path = _session_file()
    directory = os.path.dirname(path) or "."
    try:
        os.makedirs(directory, mode=0o700, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".session.", dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=1)
                os.fchmod(fh.fileno(), 0o600)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except OSError as exc:
        raise FileSessionError("保存文件管理器登录信息失败：%s" % exc) from exc


def _is_logged_in(data):
    if not isinstance(data, dict):
        return False
    return bool(data.get("cookie") and data.get("secret")
                and data.get("root_rel") and data.get("server"))


def public_state():
    data = load_session()
    return {
        "ok": True,
        "server": data.get("server") or "",
        "username": data.get("username") or "",
        "has_password": bool(data.get("password")),
        "logged_in": _is_logged_in(data),
    }


def logout():
    """退出文件服务登录：清 cookie/secret，保留服务器与账号密码。"""
    data = load_session()
    data["cookie"] = ""
    data["secret"] = ""
    data["root_rel"] = ""
    save_session(data)
    return public_state()


def remote_session():
    """当前可用的文件服务会话；未登录返回 None。"""
    data = load_session()
    return data if _is_logged_in(data) else None


# ---------------------------------------------------------------- 路径映射

def is_remote_path(path):
    return isinstance(path, str) and path.startswith(PREFIX)


def to_virtual_path(rel):
    return PREFIX + str(rel or "").strip("/")


def virtual_to_rel(path, root_rel):
    """把虚拟路径 ``fnfile:vol1/1000/...`` 还原为服务端相对路径。

    ``root_rel`` 可以是单个根或根列表（个人目录 + 外接存储卷）。只允许
    给定根及其子路径；``..``、点开头的路径段一律拒绝。
    """
    if not is_remote_path(path) or not root_rel:
        return None
    roots = [root_rel] if isinstance(root_rel, str) else list(root_rel)
    roots = [str(r).strip("/") for r in roots if str(r).strip("/")]
    if not roots:
        return None
    rel = str(path)[len(PREFIX):].strip("/")
    parts = [p for p in rel.split("/") if p]
    if any(p in (".", "..") or p.startswith(".") for p in parts):
        return None
    rel = "/".join(parts)
    if not rel:
        return roots[0]
    for root in roots:
        if rel == root or rel.startswith(root + "/"):
            return rel
    return None


def _ext_of(name):
    if "." not in name:
        return ""
    return name.rsplit(".", 1)[-1].lower()


def _kind_of(name, is_dir):
    if is_dir:
        return "dir"
    ext = _ext_of(name)
    if ext == "fpk":
        return "fpk"
    if ext in VIDEO_EXTS:
        return "video"
    if ext in AUDIO_EXTS:
        return "audio"
    if ext in IMAGE_EXTS:
        return "image"
    return "other"


def _entry_from_row(row, rel_dir):
    name = str(row.get("name") or "")
    is_dir = bool(row.get("dir"))
    try:
        size = 0 if is_dir else int(row.get("size") or 0)
    except (TypeError, ValueError):
        size = 0
    try:
        mtime = int(row.get("mtim") or 0)
    except (TypeError, ValueError):
        mtime = 0
    child_rel = (rel_dir.rstrip("/") + "/" + name).lstrip("/")
    return {
        "name": name,
        "path": to_virtual_path(child_rel),
        "dir": is_dir,
        "size": size,
        "mtime": mtime,
        "kind": _kind_of(name, is_dir),
        "ext": _ext_of(name),
    }


# ---------------------------------------------------------------- 协议

def _b64(data):
    return base64.b64encode(data).decode()


def _unpad_pkcs7(data):
    from cryptography.hazmat.primitives import padding as sympad
    unpadder = sympad.PKCS7(128).unpadder()
    return unpadder.update(data) + unpadder.finalize()


def _ws_connect_kwargs(ssl_ctx, timeout):
    kwargs = {"max_size": 64 * 1024 * 1024, "open_timeout": timeout}
    if ssl_ctx is not None:
        kwargs["ssl"] = ssl_ctx
    return kwargs


def _tls_context(server_url, host):
    parsed = urllib.parse.urlparse(server_url)
    if (parsed.scheme or "http").lower() != "https":
        return None
    try:
        import tls_pin
    except ImportError as exc:
        raise FileSessionError("tls_pin 模块缺失，无法安全连接 HTTPS NAS") from exc
    return tls_pin.make_context()


async def _ws_connect(url, timeout, ssl_ctx=None, headers=None):
    import websockets
    kwargs = _ws_connect_kwargs(ssl_ctx, timeout)
    if headers:
        try:
            return await websockets.connect(url, additional_headers=headers, **kwargs)
        except TypeError:
            return await websockets.connect(url, extra_headers=headers, **kwargs)
    return await websockets.connect(url, **kwargs)


async def _login_main(server_url, username, password, timeout=15.0):
    """第一步：main 通道加密登录，返回 (uid, ticket, secret_bytes, cookie)。"""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    parsed = urllib.parse.urlparse(server_url)
    host = parsed.hostname or ""
    port = parsed.port or (443 if (parsed.scheme or "http").lower() == "https" else 80)
    if not host:
        raise FileSessionError("服务器地址无效")
    secure = (parsed.scheme or "http").lower() == "https"
    ws_scheme = "wss" if secure else "ws"
    ssl_ctx = _tls_context(server_url, host)
    main_url = "%s://%s:%s/websocket?type=main" % (ws_scheme, host, port)

    try:
        ws = await _ws_connect(main_url, timeout, ssl_ctx)
    except Exception as exc:
        raise FileSessionError("连不上 NAS 登录服务：%s" % exc) from exc
    try:
        if ssl_ctx is not None:
            import tls_pin
            tls_pin.verify_websocket(ws, host)
        await ws.send(json.dumps({"reqid": "1", "req": "util.crypto.getRSAPub"}))
        first = json.loads(await asyncio.wait_for(ws.recv(), timeout))
        pub_pem = first.get("pub") or ""
        si = first.get("si") or ""
        if not pub_pem:
            raise FileSessionError("NAS 登录握手失败")

        key = "".join(random.choice(KEYCHARS) for _ in range(32))
        iv = os.urandom(16)
        pub = serialization.load_pem_public_key(pub_pem.encode())
        rsa = _b64(pub.encrypt(key.encode(), padding.PKCS1v15()))
        did = hashlib.sha256(("%s|%s" % (host, username)).encode()).hexdigest()[:24]
        payload = {
            "reqid": "2", "req": "user.login", "si": si,
            "user": username, "password": password,
            "ver": 2, "deviceType": "browser",
            "deviceName": "fnos-tv-files", "stay": True, "did": did,
        }
        data = json.dumps(payload, separators=(",", ":")).encode()
        pad = 16 - len(data) % 16
        data += bytes([pad]) * pad
        enc = Cipher(algorithms.AES(key.encode()), modes.CBC(iv)).encryptor()
        aes = _b64(enc.update(data) + enc.finalize())
        await ws.send(json.dumps({
            "reqid": "2", "req": "encrypted",
            "iv": _b64(iv), "rsa": rsa, "aes": aes,
        }))
        resp = json.loads(await asyncio.wait_for(ws.recv(), timeout))
    finally:
        try:
            await ws.close()
        except Exception:
            pass

    if (resp or {}).get("result") != "succ":
        raise FileSessionError("NAS 账号或密码错误")
    ticket = resp.get("ticket") or ""
    secret_b64 = resp.get("secret") or ""
    if not ticket or not secret_b64:
        raise FileSessionError("NAS 未返回文件服务登录票据")
    try:
        dec = Cipher(algorithms.AES(key.encode()), modes.CBC(iv)).decryptor()
        raw = dec.update(base64.b64decode(secret_b64)) + dec.finalize()
        secret = _unpad_pkcs7(raw)
    except Exception as exc:
        raise FileSessionError("NAS 登录响应解密失败") from exc
    if not secret:
        raise FileSessionError("NAS 返回的文件密钥为空")
    try:
        uid = int(resp.get("uid") or 0)
    except (TypeError, ValueError):
        uid = 0

    # 第二步：ticket 换 ost/osrt cookie
    ticket_url = "%s://%s:%s/app/ticket" % ("https" if secure else "http", host, port)
    req = urllib.request.Request(
        ticket_url,
        data=json.dumps({"ticket": ticket}).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        if secure:
            import tls_pin
            opener = tls_pin.pinned_opener()
        else:
            opener = urllib.request.build_opener()
        with opener.open(req, timeout=timeout) as http_resp:
            set_cookies = http_resp.headers.get_all("Set-Cookie") or []
    except Exception as exc:
        raise FileSessionError("换取 NAS 文件服务票据失败：%s" % exc) from exc
    cookie = "; ".join(c.split(";", 1)[0] for c in set_cookies if "=" in c)
    if "ost=" not in cookie:
        raise FileSessionError("NAS 未下发登录 Cookie")
    return uid, ticket, secret, cookie


class _FileWS:
    """单次 file 通道会话（连接 -> getSI -> authToken -> 请求）。"""

    def __init__(self, server_url, cookie, secret, timeout=15.0):
        self.server_url = server_url
        self.cookie = cookie
        self.secret = secret
        self.timeout = timeout
        self.ws = None
        self.si = ""
        self.seq = 0

    async def __aenter__(self):
        parsed = urllib.parse.urlparse(self.server_url)
        host = parsed.hostname or ""
        port = parsed.port or (443 if (parsed.scheme or "http").lower() == "https" else 80)
        if not host:
            raise FileSessionError("服务器地址无效")
        secure = (parsed.scheme or "http").lower() == "https"
        ws_scheme = "wss" if secure else "ws"
        ssl_ctx = _tls_context(self.server_url, host)
        url = "%s://%s:%s/websocket?type=file" % (ws_scheme, host, port)
        try:
            self.ws = await _ws_connect(
                url, self.timeout, ssl_ctx, headers={"Cookie": self.cookie})
        except Exception as exc:
            raise FileSessionError("连不上 NAS 文件服务：%s" % exc) from exc
        try:
            if ssl_ctx is not None:
                import tls_pin
                tls_pin.verify_websocket(self.ws, host)
            await self.ws.send(json.dumps({"reqid": "g1", "req": "util.getSI"}))
            msg = json.loads(await asyncio.wait_for(self.ws.recv(), self.timeout))
            self.si = msg.get("si") or ""
            auth = await self.req({"req": "user.authToken", "si": self.si})
            if auth.get("result") != "succ":
                raise AuthExpired("NAS 文件服务登录已失效")
        except BaseException:
            await self.aclose()
            raise
        return self

    async def __aexit__(self, *_exc):
        await self.aclose()

    async def aclose(self):
        if self.ws is not None:
            try:
                await self.ws.close()
            except Exception:
                pass
            self.ws = None

    def sign(self, obj):
        text = json.dumps(obj, separators=(",", ":"), ensure_ascii=False)
        sig = base64.b64encode(
            hmac.new(self.secret, text.encode("utf-8"), hashlib.sha256).digest()
        ).decode()
        return sig + text

    async def req(self, obj, timeout=None):
        timeout = timeout or self.timeout
        self.seq += 1
        msg = dict(obj)
        msg["reqid"] = "q%d" % self.seq
        await self.ws.send(self.sign(msg))
        loop = asyncio.get_event_loop()
        end = loop.time() + timeout
        frames = []
        while True:
            remain = end - loop.time()
            if remain <= 0:
                raise FileSessionError("NAS 文件服务响应超时")
            try:
                raw = await asyncio.wait_for(self.ws.recv(), remain)
            except asyncio.TimeoutError as exc:
                raise FileSessionError("NAS 文件服务响应超时") from exc
            except Exception as exc:
                raise AuthExpired("NAS 文件服务连接已断开") from exc
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8", "replace")
            try:
                frame = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(frame, dict):
                continue
            if frame.get("reqid") not in (None, msg["reqid"]):
                continue
            frames.append(frame)
            result = frame.get("result")
            if result and result not in ("doing", "wait"):
                break
        merged = {}
        files = []
        for frame in frames:
            if isinstance(frame.get("files"), list):
                files.extend(frame["files"])
            merged.update(frame)
        if files:
            merged["files"] = files
        if merged.get("result") == "fail":
            errno = merged.get("errno")
            errmsg = str(merged.get("errmsg") or merged.get("msg") or "")
            if _is_auth_failure(errno, errmsg):
                raise AuthExpired("NAS 文件服务登录已失效")
            raise FileSessionError(errmsg or ("目录访问失败（%s）" % errno))
        return merged


AUTH_EXPIRED_ERRNOS = (401, 65534, 135168)  # fnOS E_INVALID_TOKEN = 135168


def _is_auth_failure(errno, errmsg=""):
    """fnOS 文件服务把登录失效报成 errno 135168（无效的凭证）。"""
    try:
        if int(errno) in AUTH_EXPIRED_ERRNOS:
            return True
    except (TypeError, ValueError):
        pass
    text = str(errmsg or "").lower()
    return "auth" in text or "invalid token" in text or "凭证" in text


def _decode_secret(session):
    try:
        return base64.b64decode(session.get("secret") or "")
    except Exception as exc:
        raise AuthExpired("会话密钥损坏") from exc


async def _file_ls_async(session, rel):
    secret = _decode_secret(session)
    async with _FileWS(session["server"], session["cookie"], secret) as cli:
        req = {"req": "file.ls"}
        if rel and rel != session.get("root_rel"):
            req["path"] = rel
        return await cli.req(req)


async def _file_download_async(session, rel):
    secret = _decode_secret(session)
    async with _FileWS(session["server"], session["cookie"], secret) as cli:
        return await cli.req({"req": "file.download", "files": [rel]})


def _run_with_relogin(operation):
    session = remote_session()
    if not session:
        raise AuthExpired("文件管理器尚未登录")
    try:
        return operation(session)
    except AuthExpired:
        password = session.get("password") or ""
        if not password:
            raise
        LOGIN_LOCK.acquire()
        try:
            # 别的请求可能已经重新登录过，先复查再决定是否重登
            fresh = remote_session()
            if not fresh or fresh.get("cookie") == session.get("cookie"):
                login(session.get("server"), session.get("username"), password)
                fresh = remote_session()
        finally:
            LOGIN_LOCK.release()
        if not fresh:
            raise
        return operation(fresh)


import threading as _threading
LOGIN_LOCK = _threading.Lock()


def _probe_root_rel(session, timeout=15.0):
    """用已拿到的 cookie/secret 连 file 通道并列出个人根，推断 vol<N>/<uid>。"""
    async def probe():
        secret = _decode_secret(session)
        async with _FileWS(session["server"], session["cookie"], secret,
                           timeout=timeout) as cli:
            resp = await cli.req({"req": "file.ls"})
            files = resp.get("files") or []
            for row in files:
                if row.get("v") and row.get("uid"):
                    return "vol%s/%s" % (row.get("v"), row.get("uid"))
            if files and files[0].get("uid"):
                return "vol1/%s" % files[0].get("uid")
            return ""
    return asyncio.run(probe())


def login(server, username, password, timeout=15.0):
    """保存并登录文件服务；成功返回 public_state()。"""
    server = normalize_server(server)
    username = str(username or "").strip()
    password = str(password or "")
    prev = load_session()
    if not server:
        raise FileSessionError("请填写服务器地址")
    if not username:
        raise FileSessionError("请填写账号")
    if not password:
        if (prev.get("server") == server
                and prev.get("username") == username
                and prev.get("password")):
            password = str(prev.get("password"))
        else:
            raise FileSessionError("请填写密码")
    uid, _ticket, secret, cookie = asyncio.run(
        _login_main(server, username, password, timeout=timeout))
    data = {
        "server": server,
        "username": username,
        "password": password,
        "cookie": cookie,
        "secret": _b64(secret),
        "uid": uid,
        "root_rel": "",
        "updated": int(time.time()),
    }
    try:
        root_rel = _probe_root_rel(data, timeout=timeout)
    except Exception:
        root_rel = ""
    if not root_rel and uid:
        root_rel = "vol1/%d" % uid
    if not root_rel:
        raise FileSessionError("无法确定 NAS 个人目录")
    data["root_rel"] = root_rel
    save_session(data)
    return public_state()


def list_remote(rel=None, roots=None):
    """列远程目录；rel 为空表示首个允许根目录。返回条目列表（虚拟路径）。

    ``roots`` 为允许访问的相对根列表；省略时仅允许会话个人目录。
    """
    session = remote_session()
    if not session:
        raise AuthExpired("文件管理器尚未登录")
    root_rel = str(session.get("root_rel") or "").strip("/")
    if not root_rel:
        raise FileSessionError("文件服务个人目录未知")
    allowed = ([str(r).strip("/") for r in roots if str(r).strip("/")]
               if roots is not None else [root_rel]) or [root_rel]
    target = str(rel or allowed[0]).strip("/")
    # 只允许给定根目录范围内，防止越权访问其他用户目录
    virtual = target if is_remote_path(target) else to_virtual_path(target)
    checked = virtual_to_rel(virtual, allowed)
    if not checked:
        raise FileSessionError("路径不可访问")
    target = checked

    def op(sess):
        resp = asyncio.run(_file_ls_async(sess, target))
        rows = resp.get("files") or []
        entries = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            name = str(row.get("name") or "")
            if not name or name.startswith("."):
                continue
            entries.append(_entry_from_row(row, target))
        entries.sort(key=lambda e: (not e["dir"], e["name"].lower()))
        return entries

    return _run_with_relogin(op)


def remote_download_url(rel, roots=None):
    """获取远程文件的带签名 HTTP 下载地址（支持 Range）。"""
    session = remote_session()
    if not session:
        raise AuthExpired("文件管理器尚未登录")
    root_rel = str(session.get("root_rel") or "").strip("/")
    allowed = ([str(r).strip("/") for r in roots if str(r).strip("/")]
               if roots is not None else [root_rel]) or [root_rel]
    target = str(rel or "").strip("/")
    virtual = target if is_remote_path(target) else to_virtual_path(target)
    checked = virtual_to_rel(virtual, allowed)
    if not checked or checked in allowed:
        raise FileSessionError("路径不可访问")
    target = checked

    def op(sess):
        resp = asyncio.run(_file_download_async(sess, target))
        rows = resp.get("download") or []
        if not rows or not isinstance(rows[0], dict):
            raise FileSessionError("NAS 未返回下载地址")
        uri = str(rows[0].get("uri") or "")
        if not uri:
            raise FileSessionError("NAS 未返回下载地址")
        if uri.startswith("http://") or uri.startswith("https://"):
            return uri
        return sess["server"].rstrip("/") + "/" + uri.lstrip("/")

    return _run_with_relogin(op)