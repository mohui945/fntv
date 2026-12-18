#!/usr/bin/env python3
"""webconfig.py 骨架 —— 电视应用的设置面板服务（TCP + 统一网关 Unix socket 双栈）。

复制到 app/webconfig.py 后按业务加字段/接口。约定：
* TCP 监听 service_port（局域网/应用中心 iframe）；
* 同时监听 <APPDEST>/app.sock（FN Connect 外网走统一网关，端口式会被 403）；
* 自动剥掉 /app/<appname> 前缀（trim_http_cgi 只剥 Host 不剥 Path）；
* GET /api/state 必须 200（入口壳与 cmd/main 都拿它当健康检查）；
* 不发 X-Frame-Options（应用中心 iframe 要能内嵌）；
* 保存配置写电视端同一份 ~/.config/<appname>/config.json。
"""
from __future__ import annotations

import json
import os
import secrets
import socketserver
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

APPNAME = "@@APPNAME@@"
PORT = int(os.environ.get("APP_WEB_PORT") or "@@WEB_PORT@@")
APPDEST = os.path.dirname(os.path.abspath(__file__))
SOCK = os.environ.get("APP_UNIX_SOCKET") or os.path.join(APPDEST, "app.sock")
PREFIX = os.environ.get("APP_PATH_PREFIX") or ""
CONFIG_DIR = os.path.expanduser("~/.config/" + APPNAME)
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")
CSRF_COOKIE = APPNAME.replace("-", "_") + "_csrf"
PAGE = os.path.join(APPDEST, "webui", "index.html")


def read_config() -> dict:
    try:
        with open(CONFIG_PATH, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_config(data: dict) -> None:
    os.makedirs(CONFIG_DIR, exist_ok=True)
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, CONFIG_PATH)


class Handler(BaseHTTPRequestHandler):
    server_version = "app-web/0.1"

    # ---- 基础
    def _send(self, code, body, ctype="application/json; charset=utf-8", headers=()):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _path(self):
        p = self.path.split("?")[0]
        pfx = getattr(self.server, "path_prefix", "")
        if pfx and (p == pfx or p.startswith(pfx + "/")):
            p = p[len(pfx):] or "/"
        return p

    def _cookie(self, name):
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == name:
                return v
        return ""

    def _csrf_ok(self):
        cookie = self._cookie(CSRF_COOKIE)
        sent = self.headers.get("X-CSRF-Token") or ""
        return bool(cookie) and secrets.compare_digest(cookie, sent)

    def _body(self, limit=64 * 1024):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None
        if n <= 0 or n > limit:
            return None
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return None

    # ---- 路由
    def do_GET(self):
        path = self._path()
        if path == "/api/state":
            self._send(200, {"ok": True, "app": APPNAME, "config": read_config()})
            return
        if path in ("/", "/index.html"):
            try:
                with open(PAGE, "rb") as fh:
                    html = fh.read()
            except OSError:
                self._send(500, "webui/index.html 缺失", "text/plain; charset=utf-8")
                return
            csrf = secrets.token_urlsafe(24)
            self._send(200, html, "text/html; charset=utf-8",
                       [("Set-Cookie", "%s=%s; Path=/; SameSite=Strict; Max-Age=86400"
                         % (CSRF_COOKIE, csrf))])
            return
        self._send(404, {"ok": False, "error": "not_found"})

    def do_POST(self):
        path = self._path()
        if path.startswith("/api/") and not self._csrf_ok():
            self._send(403, {"ok": False, "error": "csrf"})
            return
        data = self._body()
        if not isinstance(data, dict):
            self._send(400, {"ok": False, "error": "bad_json"})
            return
        if path == "/api/save":
            merged = dict(read_config(), **data)
            write_config(merged)
            self._send(200, {"ok": True, "config": merged})
            return
        self._send(404, {"ok": False, "error": "not_found"})

    def log_message(self, fmt, *args):
        sys.stdout.write("[web] %s\n" % (fmt % args))
        sys.stdout.flush()


class UnixHTTPServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True

    def __init__(self, path, handler, prefix=""):
        self.path_prefix = prefix
        super().__init__(path, handler)

    def get_request(self):
        sock, _ = super().get_request()
        return sock, ("unix", 0)


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=PORT)
    args = ap.parse_args()

    # 外网：统一网关 socket
    if SOCK:
        import threading
        def serve_unix():
            while True:
                try:
                    if os.path.exists(SOCK):
                        os.unlink(SOCK)
                    us = UnixHTTPServer(SOCK, Handler, prefix=PREFIX)
                    os.chmod(SOCK, 0o666)
                    print("[web] gateway socket %s prefix=%r" % (SOCK, PREFIX), flush=True)
                    us.serve_forever()
                except Exception as exc:                       # noqa: BLE001
                    print("[web] socket 失败：%r（3 秒后重试）" % (exc,), flush=True)
                    import time
                    time.sleep(3)
        threading.Thread(target=serve_unix, name="gateway-socket", daemon=True).start()

    srv = ThreadingHTTPServer(("0.0.0.0", args.port), Handler)
    srv.daemon_threads = True
    srv.path_prefix = ""
    print("[web] http://0.0.0.0:%d/ 配置=%s" % (args.port, CONFIG_PATH), flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
