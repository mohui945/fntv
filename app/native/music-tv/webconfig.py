#!/usr/bin/env python3
# coding: utf-8
"""fn-music-tv 网页设置：在浏览器里配置服务器地址与账号。

为什么要有它：电视上只能用遥控器一个字母一个字母地敲服务器地址和密码，
配一次要好几分钟，地址一换又得重来。这里把「服务器地址 / 用户名 / 密码」
搬到浏览器：打开 http://<电视IP>:18631 填好点保存，后台直接完成一次登录，
把 server / 账号 / 密码 / token 写进电视端同一份 config.json，
电视上打开「音乐tv」就是已登录状态，遥控器只留给选歌和音量。

只用标准库；配置读写复用 core/config.py，登录复用 core/api.py，
和电视端遵循完全相同的规则（同一份配置、同一个登录接口）。
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from core import audiofx
from core import config as config_mod
from core.api import MusicApi, MusicApiError
from core.provider import MusicProvider

DEFAULT_PORT = 18631
DEFAULT_DEVICE_ID = "fnos-tv-native"
CSRF_COOKIE = "fnmt_csrf"
APP_CMD = "fn-music-tv-run"
PAGE_PATH = os.path.join(HERE, "webui", "index.html")
MAX_BODY = 16 * 1024

_write_lock = threading.Lock()

PLAY_MODES = {
    "list_loop": "列表循环",
    "shuffle": "随机播放",
    "single": "单曲循环",
    "sequential": "顺序播放",
}
PLAYER_STYLES = {"cover": "CD 封面", "poster": "大海报"}
VOLUME_MAX = 150
EQ_KEYS = tuple(p["key"] for p in audiofx.PRESETS) + (audiofx.CUSTOM_KEY,)


# ---------------------------------------------------------------------------
# 逻辑层（与 HTTP 解耦，便于单测）
# ---------------------------------------------------------------------------
def normalize_server(raw: str) -> str:
    """补 http:// 前缀并去掉尾部 /；局域网地址平时都不带协议。"""
    s = (raw or "").strip()
    if not s:
        return ""
    if not s.startswith(("http://", "https://")):
        s = "http://" + s
    return s.rstrip("/")


def probe(server: str, username: str, password: str, device_id: str, timeout: float = 8.0):
    """连服务器 + 登录，返回 (ServerInfo, User, token)；不改任何配置。"""
    api = MusicApi(server, "", timeout=timeout)
    provider = MusicProvider(api)
    info = provider.server_info()
    token, user = provider.login(username, password, device_id or DEFAULT_DEVICE_ID)
    if not token:
        raise MusicApiError(-1, "服务器未返回登录 token", "user/password-login")
    return info, user, token


def app_running() -> bool:
    try:
        out = subprocess.run(["pgrep", "-f", APP_CMD],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             timeout=3)
        return out.returncode == 0
    except Exception:
        return False


def restart_app() -> bool:
    """结束正在跑的电视端应用；下次从磁贴打开就会读到新配置。"""
    try:
        subprocess.run(["pkill", "-f", APP_CMD], timeout=5,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except Exception:
        return False


def describe_error(err: Exception) -> str:
    if isinstance(err, MusicApiError):
        if err.auth_failed:
            return "用户名或密码错误"
        if err.not_found:
            return "接口不存在，请检查地址是否指向 /music"
        if err.code == -1:
            return "连不上服务器：%s" % (err.msg or err)
        return "服务器返回错误：%s（code=%s）" % (err.msg or err, err.code)
    return "网络异常：%s" % err


def settings_payload(cfg) -> dict:
    """播放 / 音效 / 外观的全部可配置项，和电视端设置页一一对应。"""
    mode = cfg.get("play_mode")
    style = cfg.get("player_style")
    preset = cfg.get("eq_preset") or audiofx.DEFAULT_KEY
    return {
        "play_mode": mode if mode in PLAY_MODES else "list_loop",
        "volume": _clamp_int(cfg.get("volume"), 100, 0, VOLUME_MAX),
        "player_style": style if style in PLAYER_STYLES else "cover",
        "show_lyrics": bool(cfg.get("show_lyrics", True)),
        "eq_preset": preset if preset in EQ_KEYS else audiofx.DEFAULT_KEY,
        "eq_custom": list(audiofx.clamp_gains(cfg.get("eq_custom") or audiofx.DEFAULT_CUSTOM)),
    }


def eq_presets_payload():
    return [{"key": p["key"], "label": p["label"],
             "gains": list(p["gains"]) if p["gains"] else None}
            for p in audiofx.PRESETS]


def _clamp_int(value, default, lo, hi) -> int:
    try:
        n = int(round(float(value)))
    except (TypeError, ValueError):
        n = int(default)
    return max(lo, min(hi, n))


def save_settings(cfg, payload) -> dict:
    """校验并落盘播放/音效/外观设置；失败抛 ValueError，配置原样不动。"""
    current = settings_payload(cfg)
    mode = payload.get("play_mode", current["play_mode"])
    if mode not in PLAY_MODES:
        raise ValueError("播放模式无效")
    style = payload.get("player_style", current["player_style"])
    if style not in PLAYER_STYLES:
        raise ValueError("播放页样式无效")
    preset = payload.get("eq_preset", current["eq_preset"])
    if preset not in EQ_KEYS:
        raise ValueError("音效预设无效")
    volume = _clamp_int(payload.get("volume"), current["volume"], 0, VOLUME_MAX)
    lyrics = payload.get("show_lyrics", current["show_lyrics"])
    custom = audiofx.clamp_gains(payload.get("eq_custom", current["eq_custom"]))
    with _write_lock:
        cfg.data.update({
            "play_mode": mode,
            "volume": volume,
            "player_style": style,
            "show_lyrics": bool(lyrics),
            "eq_preset": preset,
            "eq_custom": list(custom),
        })
        cfg.save()
    return settings_payload(cfg)


def cache_root(cfg) -> str:
    """封面缓存目录：与电视端 config_dir()/imgcache 等价，按配置所在目录算。"""
    return os.path.join(os.path.dirname(os.path.abspath(cfg.path)), "imgcache")


def cache_stats(cfg) -> dict:
    root = cache_root(cfg)
    total = 0
    count = 0
    try:
        for name in os.listdir(root):
            path = os.path.join(root, name)
            try:
                if os.path.isfile(path):
                    total += os.path.getsize(path)
                    count += 1
            except OSError:
                pass
    except OSError:
        pass
    return {"bytes": total, "count": count}


def clear_cache(cfg) -> dict:
    root = cache_root(cfg)
    try:
        shutil.rmtree(root, ignore_errors=True)
        os.makedirs(root, exist_ok=True)
    except OSError as e:
        raise ValueError("清理失败：%s" % e)
    return cache_stats(cfg)


def collect_state(cfg, timeout: float = 5.0) -> dict:
    """给页面用的当前状态：配置值 + 服务器/账号探活结果。"""
    state = {
        "server": cfg.server,
        "username": cfg.get("username") or "",
        "has_password": bool(cfg.get("password")),
        "has_token": bool(cfg.token),
        "server_name": "",
        "server_version": "",
        "media_version": "",
        "user_name": "",
        "online": False,
        "error": "",
        "app_running": app_running(),
        "config_path": cfg.path,
        "settings": settings_payload(cfg),
        "eq_presets": eq_presets_payload(),
        "bands": list(audiofx.BAND_LABELS),
        "play_modes": dict(PLAY_MODES),
        "player_styles": dict(PLAYER_STYLES),
        "limits": {"volume_max": VOLUME_MAX, "gain": audiofx.GAIN_LIMIT},
        "cache": cache_stats(cfg),
    }
    if not state["server"]:
        state["error"] = "尚未配置服务器地址"
        return state
    try:
        api = MusicApi(state["server"], cfg.token, timeout=timeout)
        provider = MusicProvider(api)
        info = provider.server_info()
        state["server_name"] = info.name or ""
        state["server_version"] = info.version or ""
        state["media_version"] = info.media_version or ""
        if cfg.token:
            user = provider.user()
            state["user_name"] = user.name or ""
            state["online"] = True
        else:
            state["error"] = "已连通服务器，但还没有登录"
    except Exception as e:  # noqa: BLE001
        state["error"] = describe_error(e)
    return state


def save_and_login(cfg, raw_server, username, password) -> dict:
    """校验 → 登录 → 落盘。失败抛 ValueError / MusicApiError，由 HTTP 层转成提示。"""
    server = normalize_server(raw_server)
    user = (username or "").strip()
    pwd = password or ""
    if not pwd:
        pwd = cfg.get("password") or ""
    if not server:
        raise ValueError("请填写服务器地址")
    if not user:
        raise ValueError("请填写用户名")
    if not pwd:
        raise ValueError("请填写密码")

    info, account, token = probe(server, user, pwd, cfg.device_id)
    with _write_lock:
        cfg.data.update({
            "server": server,
            "username": user,
            "password": pwd,
            "token": token,
        })
        cfg.save()
    return {
        "server_name": info.name or "",
        "server_version": info.version or "",
        "user_name": account.name or user,
    }


# ---------------------------------------------------------------------------
# HTTP 层
# ---------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "fn-music-tv-web/1.0"

    # ---------- 工具 ----------
    def _send(self, code: int, body: bytes, ctype: str, extra=()):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in extra:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _json(self, code: int, obj, extra=()):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send(code, body, "application/json; charset=utf-8", extra)

    def _cookie(self, name: str) -> str:
        raw = self.headers.get("Cookie") or ""
        for part in raw.split(";"):
            k, _, v = part.strip().partition("=")
            if k == name:
                return v
        return ""

    def _read_json(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_BODY:
            raise ValueError("请求体无效")
        try:
            obj = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError("请求体不是合法 JSON")
        if not isinstance(obj, dict):
            raise ValueError("请求体格式错误")
        return obj

    def _csrf_ok(self) -> bool:
        cookie = self._cookie(CSRF_COOKIE)
        header = self.headers.get("X-CSRF") or ""
        return bool(cookie) and bool(header) and secrets.compare_digest(cookie, header)

    def log_message(self, fmt, *args):
        sys.stderr.write("[web] %s %s\n" % (self.address_string(), fmt % args))

    # ---------- 路由 ----------
    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            try:
                with open(PAGE_PATH, "rb") as f:
                    page = f.read()
            except OSError as e:
                self._send(500, ("页面缺失：%s" % e).encode("utf-8"), "text/plain; charset=utf-8")
                return
            csrf = secrets.token_urlsafe(24)
            self._send(200, page, "text/html; charset=utf-8", [
                ("Set-Cookie", "%s=%s; Path=/; SameSite=Strict; Max-Age=86400" % (CSRF_COOKIE, csrf)),
            ])
            return
        if path == "/api/state":
            self._json(200, collect_state(self.server.cfg))
            return
        if path == "/favicon.ico":
            self._send(204, b"", "image/x-icon")
            return
        self._json(404, {"error": "not found"})

    def do_HEAD(self):
        self.do_GET()

    def do_POST(self):
        path = self.path.split("?")[0]
        if path not in ("/api/test", "/api/save", "/api/settings",
                        "/api/cache/clear", "/api/restart"):
            self._json(404, {"error": "not found"})
            return
        if not self._csrf_ok():
            self._json(403, {"error": "页面令牌已失效，请刷新后重试"})
            return
        try:
            payload = self._read_json()
        except ValueError as e:
            self._json(400, {"error": str(e)})
            return

        cfg = self.server.cfg
        try:
            if path == "/api/test":
                server = normalize_server(payload.get("server"))
                user = (payload.get("username") or "").strip()
                pwd = payload.get("password") or cfg.get("password") or ""
                if not server or not user:
                    raise ValueError("请填写服务器地址和用户名")
                if not pwd:
                    raise ValueError("请填写密码")
                info, account, _token = probe(server, user, pwd, cfg.device_id, timeout=8)
                self._json(200, {
                    "ok": True,
                    "server_name": info.name or "",
                    "server_version": info.version or "",
                    "media_version": info.media_version or "",
                    "user_name": account.name or user,
                })
                return

            if path == "/api/save":
                result = save_and_login(cfg, payload.get("server"),
                                        payload.get("username"), payload.get("password"))
                self._json(200, {"ok": True, "result": result, "state": collect_state(cfg)})
                return

            if path == "/api/settings":
                self._json(200, {"ok": True, "settings": save_settings(cfg, payload),
                                 "app_running": app_running()})
                return

            if path == "/api/cache/clear":
                self._json(200, {"ok": True, "cache": clear_cache(cfg)})
                return

            if path == "/api/restart":
                running = app_running()
                if running:
                    restart_app()
                self._json(200, {"ok": True, "was_running": running,
                                 "app_running": app_running()})
                return
        except ValueError as e:
            self._json(400, {"error": str(e)})
        except MusicApiError as e:
            self._json(502, {"error": describe_error(e)})
        except Exception as e:  # noqa: BLE001
            self._json(500, {"error": "内部错误：%s" % e})

    def do_OPTIONS(self):
        self._send(204, b"", "text/plain")


def make_server(host: str, port: int, cfg) -> ThreadingHTTPServer:
    srv = ThreadingHTTPServer((host, port), Handler)
    srv.daemon_threads = True
    srv.cfg = cfg
    return srv


def main(argv=None):
    parser = argparse.ArgumentParser(description="fn-music-tv 网页设置")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=int(os.environ.get("FN_MUSIC_TV_WEB_PORT", DEFAULT_PORT)))
    parser.add_argument("--config", default="", help="配置文件路径（默认同电视端 ~/.config/fn-music-tv/config.json）")
    args = parser.parse_args(argv)

    cfg = config_mod.Config(args.config or None)
    srv = make_server(args.host, args.port, cfg)
    print("[web] 音乐 tv 设置页 http://%s:%d/  配置=%s" % (args.host, args.port, cfg.path), flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
