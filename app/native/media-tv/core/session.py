"""影视TV 会话辅助：纯 Python 获取 NAS ost cookie（不依赖浏览器/CDP）。

mpv 播放直连/转码流时除影视自己的 Authorization token 外，还带上 NAS 的
``Cookie: ost=<token>``。ost 由 app/server/fnos_login.py 的纯 Python
WebSocket 登录取得；过期时由调用方重新登录并通过 mpv IPC 热更新
``http-header-fields``。
"""
from __future__ import annotations

import importlib.util
import os
import sys
import threading
from urllib.parse import urlsplit


def _candidate_dirs():
    here = os.path.dirname(os.path.abspath(__file__))
    pkg = os.path.dirname(here)                     # .../media-tv
    app_root = os.path.dirname(os.path.dirname(pkg))
    out = [
        os.environ.get("FNOS_TV_SERVER_DIR", ""),
        pkg,
        "/usr/local/bin/fnos-tv-media",
        "/usr/local/bin/fnos-tv-album",
        "/usr/local/bin",
        os.path.join(app_root, "server"),
    ]
    return [d for d in out if d and os.path.isdir(d)]


def load_fnos_login():
    """加载 fnos_login.login；找不到返回 None。"""
    try:
        import fnos_login  # type: ignore
        if callable(getattr(fnos_login, "login", None)):
            return fnos_login.login
    except Exception:
        pass
    for d in _candidate_dirs():
        path = os.path.join(d, "fnos_login.py")
        if not os.path.isfile(path):
            continue
        if d not in sys.path:
            sys.path.insert(0, d)
        try:
            mod = sys.modules.get("fnos_login")
            if mod is None:
                spec = importlib.util.spec_from_file_location("fnos_login", path)
                if spec is None or spec.loader is None:
                    continue
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                sys.modules["fnos_login"] = mod
            fn = getattr(mod, "login", None)
            if callable(fn):
                return fn
        except Exception:
            continue
    return None


def login_gateway_url(server: str) -> str:
    """把影视服务器地址换算成 fnOS 系统网关地址（fnos_login 用）。

    影视 API 网关是 ``http://host:5666``，但账号登录走的是系统网关的
    WebSocket ``wss://host:5667/websocket``；把 5666 直接交给 fnos_login
    会连错端口，登录恒失败、mpv 请求头缺少 ost Cookie。
    """
    raw = str(server or "").strip().rstrip("/")
    if not raw:
        return ""
    if "://" not in raw:
        raw = "http://" + raw
    u = urlsplit(raw)
    host = u.hostname or ""
    if not host:
        return raw
    if ":" in host and not host.startswith("["):
        host = "[%s]" % host
    try:
        port = u.port
    except ValueError:
        port = None
    if u.scheme == "https" and port not in (None, 5666):
        return raw
    return "https://%s:5667" % host


class OstSession:
    """缓存并刷新 NAS ost cookie；线程安全。"""

    def __init__(self, server="", username="", password="", login_fn=None):
        self.server = str(server or "")
        self.username = str(username or "")
        self.password = str(password or "")
        self._login_fn = login_fn
        self.cookie = ""
        self._lock = threading.Lock()

    def set_credentials(self, server, username, password):
        self.server = str(server or "")
        self.username = str(username or "")
        self.password = str(password or "")

    def _resolve_login(self):
        if self._login_fn is None:
            self._login_fn = load_fnos_login()
        return self._login_fn

    def refresh(self, force: bool = False, timeout: float = 10.0) -> str:
        """登录 NAS 并返回 'ost=<token>'；失败返回空串（保留旧值）。"""
        if not self.username or not self.password or not self.server:
            return ""
        with self._lock:
            if self.cookie and not force:
                return self.cookie
            fn = self._resolve_login()
            if not callable(fn):
                return ""
            try:
                ck = fn(self.server, self.username, self.password, timeout=timeout)
            except Exception:
                ck = ""
            ck = str(ck or "").strip()
            if ck.startswith("ost=") and len(ck) > 4:
                self.cookie = ck
            return self.cookie

    def clear(self):
        with self._lock:
            self.cookie = ""
