#!/usr/bin/env python3
"""
fnos-tv-launcher 的 TV 后端服务器 (端口 8765)
提供：
1. 静态文件服务 (app/www/tv/*)
2. /api/channels - 代理 1905 端口 M3U，返回 JSON 格式频道列表
"""

import http.server
import socketserver
import urllib.request
import urllib.parse
import re
import json
import os
import sys

PORT = 8765
HOST = "127.0.0.1"
TV_STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)))
NAS_URL = "http://127.0.0.1:1905"


# 前端分类 id（与 js/app.js 的 CATEGORIES 保持一致）
VALID_CATEGORIES = ("news", "sports", "movie", "music", "kids", "other")

# 频道名关键词 -> 分类，M3U 的 group-title 通常是"央视频"这类来源名，不能直接当分类用
CATEGORY_RULES = (
    ("kids", ("少儿", "动画", "卡通")),
    ("sports", ("体育", "赛事", "足球", "篮球", "高尔夫")),
    ("movie", ("电影", "影院", "剧场", "电视剧")),
    ("music", ("音乐", "MV", "演唱会")),
    ("news", ("新闻", "综合", "财经", "资讯", "国际", "社会与法")),
)


def classify(name, group_title):
    for category, words in CATEGORY_RULES:
        if any(w in name for w in words):
            return category
    if group_title in VALID_CATEGORIES:
        return group_title
    return "other"


def parse_m3u(text):
    """解析 M3U 文本，返回频道列表"""
    channels = []
    seen = set()
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if line.startswith("#EXTINF:-1"):
            tvg_id = tvg_name = tvg_logo = group_title = ""

            # 提取 tvg-id, tvg-name, tvg-logo, group-title 等
            m = re.search(r'tvg-id="([^"]*)"', line)
            if m:
                tvg_id = m.group(1)
            m = re.search(r'tvg-name="([^"]*)"', line)
            if m:
                tvg_name = m.group(1)
            m = re.search(r'tvg-logo="([^"]*)"', line)
            if m:
                tvg_logo = m.group(1)
            m = re.search(r'group-title="([^"]*)"', line)
            if m:
                group_title = m.group(1)

            # 最后是频道名称
            parts = line.split(",", 1)
            name = parts[1].strip() if len(parts) > 1 else ""

            # 下一行是 URL
            i += 1
            if i < len(lines):
                url = lines[i].strip()
                if url and not url.startswith("#"):
                    name = name or tvg_name or "未知频道"
                    # 同一 tvg-id 会有多个线路（如 CCTV16 的 4K 版），id 需唯一
                    cid = tvg_id or tvg_name or name
                    unique_id, n = cid, 2
                    while unique_id in seen:
                        unique_id = f"{cid}_{n}"
                        n += 1
                    seen.add(unique_id)
                    channels.append({
                        "id": unique_id,
                        "name": name,
                        "category": classify(name, group_title),
                        "url": url,
                        "logo": tvg_logo,
                        "hd": True,
                    })
        i += 1
    return channels


class TVHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=TV_STATIC_DIR, **kwargs)

    def end_headers(self):
        """html/js 不缓存，避免升级后浏览器继续用旧脚本。"""
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/api/channels":
            self.handle_channels()
        elif path == "/api/config":
            self.handle_config()
        else:
            super().do_GET()

    def handle_config(self):
        """返回面板里保存的直播源。

        优先问面板自己的 API（面板是唯一写入方，避免文件权限/镜像不同步问题），
        取不到再退回 /usr/local/share 的镜像文件。
        """
        data = {}
        try:
            req = urllib.request.Request("http://127.0.0.1:18620/api/live-source")
            with urllib.request.urlopen(req, timeout=5) as resp:
                got = json.loads(resp.read().decode("utf-8", "replace"))
            if isinstance(got, dict) and got.get("ok"):
                data = got
        except Exception:
            data = {}
        if not data:
            conf = os.path.join("/usr/local/share/fnos-tv", "live_source.json")
            try:
                with open(conf, encoding="utf-8") as fh:
                    data = json.load(fh)
            except (OSError, ValueError):
                data = {}
        if not isinstance(data, dict):
            data = {}
        self.send_json(200, {"m3u": data.get("m3u", ""),
                             "channels": data.get("channels", 0),
                             "updated": data.get("updated", "")})

    def handle_channels(self):
        """拉取 M3U 源并转成 JSON：/api/channels?src=<m3u 地址>，不传 src 用默认 1905"""
        query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        src = (query.get("src") or [""])[0].strip()
        if not src:
            try:
                req = urllib.request.Request(
                    "http://127.0.0.1:18620/api/live-source")
                with urllib.request.urlopen(req, timeout=5) as resp:
                    got = json.loads(resp.read().decode("utf-8", "replace"))
                src = str((got or {}).get("m3u") or "").strip()
            except Exception:
                src = ""
        if not src:
            conf = os.path.join("/usr/local/share/fnos-tv", "live_source.json")
            try:
                with open(conf, encoding="utf-8") as fh:
                    src = (json.load(fh) or {}).get("m3u", "").strip()
            except (OSError, ValueError, AttributeError):
                src = ""
        if not src:
            src = NAS_URL + "/"
        if urllib.parse.urlparse(src).scheme not in ("http", "https"):
            self.send_json(400, {"error": "只支持 http/https 的 M3U 地址"})
            return

        try:
            req = urllib.request.Request(src)
            req.add_header("User-Agent", "Mozilla/5.0")
            with urllib.request.urlopen(req, timeout=15) as resp:
                text = resp.read().decode("utf-8", errors="replace")
        except Exception as e:
            self.send_json(502, {"error": f"拉取直播源失败: {e}"})
            return

        channels = parse_m3u(text)
        if not channels:
            self.send_json(502, {"error": "这个地址里没有解析到频道（不是 M3U？）"})
            return
        self.send_json(200, channels)

    def send_json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        # 静默日志，只记录错误
        if not args or args[0] != 'GET /api/channels HTTP/1.1':
            super().log_message(format, *args)


if __name__ == "__main__":
    os.chdir(TV_STATIC_DIR)
    with socketserver.ThreadingTCPServer((HOST, PORT), TVHandler) as httpd:
        print(f"fnos TV 服务器运行在 http://{HOST}:{PORT}")
        httpd.serve_forever()