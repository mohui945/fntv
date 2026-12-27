"""配置：服务器地址、token、用户；token 可来自 config.json / 环境变量。"""
from __future__ import annotations

import json
import os
import threading

APP_NAME = "fn-media-tv"


DEFAULT_GATEWAY_PORT = 5666


def _has_port(hostport: str) -> bool:
    """hostport 是否已显式带端口（支持 [IPv6]:port）。"""
    if hostport.startswith("["):
        return "]:" in hostport
    return ":" in hostport


def normalize_server(value: str) -> str:
    """把用户输入的影视服务器地址规范成 FsApi 的 base。

    只填 IP/主机时自动补 ``http://`` 和默认网关端口 5666（HTTP 且未写端口）；
    已显式写端口或 https 的主机保持原样。FsApi 自己会拼 ``/v/...``，
    所以这里去掉末尾斜杠和误填的 ``/v``。
    """
    s = (value or "").strip()
    if not s:
        return ""
    if "://" in s:
        scheme, rest = s.split("://", 1)
    else:
        scheme, rest = "http", s
    hostport, sep, path = rest.partition("/")
    if hostport and scheme.lower() == "http" and not _has_port(hostport):
        if hostport.count(":") > 1 and not hostport.startswith("["):
            hostport = "[" + hostport + "]"
        hostport += ":%d" % DEFAULT_GATEWAY_PORT
    s = "%s://%s%s%s" % (scheme, hostport, sep, path)
    s = s.rstrip("/")
    if s.endswith("/v"):
        s = s[:-2].rstrip("/")
    return s


def validate_server(value: str) -> str:
    """规范化并校验服务器地址；非法时抛 ValueError（给 UI 直接显示的文案）。"""
    from urllib.parse import urlparse
    s = normalize_server(value)
    if not s:
        raise ValueError("服务器地址不能为空")
    p = urlparse(s)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise ValueError("地址需包含 IP 或主机名")
    return s
DEFAULT_CONFIG = {
    "server": "",
    "token": "",
    "username": "",
    "password": "",
    "device_name": "fnos-tv-native",
    "quality": "auto",
    "subtitle_language": "zh-CN",
    "audio_language": "zh-CN",
}


def config_dir() -> str:
    base = os.environ.get("FN_MEDIA_TV_HOME") or os.path.join(os.path.expanduser("~"), ".config", APP_NAME)
    os.makedirs(base, exist_ok=True)
    return base


class Config:
    def __init__(self, path: str | None = None):
        self.path = path or os.path.join(config_dir(), "config.json")
        self._lock = threading.Lock()
        self.data = dict(DEFAULT_CONFIG)
        self.load()

    def _bundled_default_path(self) -> str:
        here = os.path.dirname(os.path.abspath(__file__))
        return os.path.join(os.path.dirname(here), "config.default.json")

    def load(self):
        # 先读随包默认配置（部署时带着服务器地址与 token），再读用户配置覆盖
        for path in (self._bundled_default_path(), self.path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    disk = json.load(f)
                if isinstance(disk, dict):
                    self.data.update({k: v for k, v in disk.items() if v is not None})
            except (OSError, ValueError):
                pass
        # 环境变量优先
        for env_key, cfg_key in (("FN_MEDIA_TV_SERVER", "server"), ("FN_MEDIA_TV_TOKEN", "token"),
                                 ("FN_MEDIA_TV_USER", "username"), ("FN_MEDIA_TV_PASSWORD", "password")):
            v = os.environ.get(env_key)
            if v:
                self.data[cfg_key] = v

    def save(self):
        with self._lock:
            try:
                os.makedirs(os.path.dirname(self.path), exist_ok=True)
                tmp = self.path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(self.data, f, ensure_ascii=False, indent=2)
                os.chmod(tmp, 0o600)  # 里面可能存 token / 密码，不能让同机其他用户读
                os.replace(tmp, self.path)
            except OSError:
                pass

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value, save=True):
        self.data[key] = value
        if save:
            self.save()

    # 常用
    @property
    def server(self) -> str:
        return normalize_server(self.data.get("server") or "")

    @property
    def token(self) -> str:
        return self.data.get("token") or ""
