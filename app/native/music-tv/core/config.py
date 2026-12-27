"""配置：服务器地址、token、账号、播放偏好。

配置来源优先级：环境变量 > 用户配置(~/.config/fn-music-tv/config.json) > 随包默认(config.default.json)
"""
from __future__ import annotations

import json
import os
import threading
import uuid

APP_NAME = "fn-music-tv"
DEFAULT_GATEWAY_PORT = 5666
DEFAULT_MUSIC_PATH = "/music"


def _has_port(hostport: str) -> bool:
    """hostport 是否已显式带端口（支持 [IPv6]:port）。"""
    if hostport.startswith("["):
        return "]:" in hostport
    return ":" in hostport


def normalize_server(raw: str) -> str:
    """只填 IP/主机时补全 fnOS 网关地址：http://<IP>:5666/music。

    已显式写端口或 https 的主机保持原样；路径为空时补 /music。
    """
    s = (raw or "").strip()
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
    path = ("/" + path) if sep else ""
    s = "%s://%s%s" % (scheme, hostport, path)
    s = s.rstrip("/")
    if "://" not in s:
        return s
    # 只保留主机/根路径时补音乐路径；自定义路径原样保留
    rest = s.split("://", 1)[1]
    if "/" not in rest:
        s += DEFAULT_MUSIC_PATH
    return s


DEFAULT_CONFIG = {
    # 飞牛音乐（trim.music）网关地址。默认留空：由「网页设置」(webconfig.py) 写入，
    # 不再把某台机器的 IP 写死在包里——换了地址/换 NAS 只需在浏览器里改一次。
    "server": "",
    "token": "",
    "username": "",
    "password": "",
    "device_id": "",
    # 播放偏好
    "play_mode": "list_loop",      # list_loop | shuffle | single | sequential
    "player_style": "cover",       # cover（CD/封面）| poster（大海报）
    "show_lyrics": True,
    "volume": 100,
    "eq_preset": "off",            # 音效均衡器预设（core/audiofx.py），custom = 自定义曲线
    "eq_custom": [0.0] * 10,       # 自定义均衡曲线：10 段增益（dB）
    "last_track": "",
}


def config_dir() -> str:
    base = os.environ.get("FN_MUSIC_TV_HOME") or os.path.join(os.path.expanduser("~"), ".config", APP_NAME)
    os.makedirs(base, exist_ok=True)
    return base


class Config:
    def __init__(self, path: str | None = None):
        self.path = path or os.path.join(config_dir(), "config.json")
        self._lock = threading.Lock()
        self.data = dict(DEFAULT_CONFIG)
        self.load()
        if not self.data.get("device_id"):
            self.data["device_id"] = uuid.uuid4().hex
            self.save()

    def _bundled_default_path(self) -> str:
        here = os.path.dirname(os.path.abspath(__file__))
        return os.path.join(os.path.dirname(here), "config.default.json")

    def _local_path(self) -> str:
        """本机调试用的凭据文件（config.local.json，不进 git，也不进部署包）。

        账号密码现在由「网页设置」(webconfig.py) 写进用户配置，这里只为开发机
        临时覆盖留个口子，优先级低于用户配置（~/.config）。
        """
        here = os.path.dirname(os.path.abspath(__file__))
        return os.path.join(os.path.dirname(here), "config.local.json")

    def load(self):
        for path in (self._bundled_default_path(), self._local_path(), self.path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    disk = json.load(f)
                if isinstance(disk, dict):
                    self.data.update({k: v for k, v in disk.items() if v is not None})
            except (OSError, ValueError):
                pass
        for env_key, cfg_key in (
            ("FN_MUSIC_TV_SERVER", "server"),
            ("FN_MUSIC_TV_TOKEN", "token"),
            ("FN_MUSIC_TV_USER", "username"),
            ("FN_MUSIC_TV_PASSWORD", "password"),
        ):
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
                # 配置里有账号密码和 token，只给属主读写
                try:
                    os.chmod(tmp, 0o600)
                except OSError:
                    pass
                os.replace(tmp, self.path)
            except OSError:
                pass

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value, save=True):
        self.data[key] = value
        if save:
            self.save()

    @property
    def server(self) -> str:
        return normalize_server(self.data.get("server") or "")

    @property
    def token(self) -> str:
        return self.data.get("token") or ""

    @property
    def device_id(self) -> str:
        return self.data.get("device_id") or "fnos-tv-native"
