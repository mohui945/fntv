#!/usr/bin/env python3
"""
直播后端（127.0.0.1:8765）：**只提供接口，不再提供网页**。

历史：1.11.27 以前「直播」磁贴打开的是这个后端上的网页版；1.11.28 起直播改成
原生窗口（`app/server/live_native.py`，mpv --wid 嵌进同一个窗口），网页版没有
任何调用方，2.7.85 把 UI 资产整体删除。`server.py` 留在这里只因为原生直播还要
通过它拉频道表（`/api/channels`，代理面板配置的 M3U）。

  GET /api/channels  代理 M3U，返回 JSON 频道列表
  GET /api/config    返回直播源配置摘要

其它路径 404（含 /、/index.html、/player.html）。这里**不再做静态文件服务**：
以前 `directory=本文件所在目录` 连 server.py 自己都能被下载走。
"""


import http.server
import socketserver
import urllib.error
import urllib.request
import urllib.parse
import re
import json
import os
import sys
# 端口/接口来自公共契约包（仓库 app/lib，装机 /usr/local/bin）
_REPO_LIB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib")
for _cand in ("/usr/local/bin", "/usr/lib/fntv/python", _REPO_LIB,
              os.path.dirname(os.path.abspath(__file__))):
    if os.path.isdir(os.path.join(_cand, "fntv_contracts")):
        if _cand not in sys.path:
            sys.path.insert(0, _cand)
        break
from fntv_contracts import api as C_API, paths as C_PATHS, ports as C_PORTS

PORT = C_PORTS.LIVE
HOST = "127.0.0.1"
# 只留目录变量给“是否跑在包目录”的诊断；不再作为静态根
APP_DIR = os.path.dirname(os.path.abspath(__file__))
NAS_URL = "http://127.0.0.1:1905"

LIVE_SOURCE_FILE = "/usr/local/share/fnos-tv/live_source.json"
PANEL_LIVE_API = C_PORTS.PANEL_URL + C_API.P_LIVE_SOURCE


class _NoCrossRedirect(urllib.request.HTTPRedirectHandler):
    """只允许同主机跳转的 opener。

    审计 v2 F-19B：/api/channels 是「把 src 拉下来原样回给页面」的代理。
    原来任意 http/https 都能拉、而且跟着 302 走到底——一个远端的 m3u 只要
    302 到 http://127.0.0.1:18620/api/config，就能把面板配置（含 NAS 账号）
    读出来再回给页面。这里把跨主机跳转直接掐掉，只放行同主机。
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old = urllib.parse.urlparse(req.full_url)
        new = urllib.parse.urlparse(newurl)
        if new.scheme not in ("http", "https") or new.hostname != old.hostname:
            raise urllib.error.HTTPError(
                newurl, code, "跨主机跳转已拒绝: %s" % (newurl,), headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_text(url, timeout=15):
    """带同主机跳转限制地拉一段文本。"""
    opener = urllib.request.build_opener(_NoCrossRedirect)
    req = urllib.request.Request(url)
    req.add_header("User-Agent", "Mozilla/5.0")
    with opener.open(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def configured_m3u():
    """当前配置的直播源地址（面板接口优先，文件兜底）。"""
    try:
        req = urllib.request.Request(PANEL_LIVE_API)
        with urllib.request.urlopen(req, timeout=5) as resp:
            got = json.loads(resp.read().decode("utf-8", "replace"))
        val = str((got or {}).get("m3u") or "").strip()
        if val:
            return val
    except Exception:
        pass
    try:
        with open(LIVE_SOURCE_FILE, encoding="utf-8") as fh:
            return str((json.load(fh) or {}).get("m3u", "")).strip()
    except (OSError, ValueError, AttributeError):
        return ""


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
    # 入向 socket 超时（FNTV-09 2026-12-10）。静态文件都是整块 send，
    # 30 秒只约束"建了连接不吭声"的那种。
    timeout = 30

    def __init__(self, *args, **kwargs):
        # 不再传 directory：本服务只回答 API，静态文件由页面所属应用自己负责
        super().__init__(*args, **kwargs)

    def end_headers(self):
        """接口结果不缓存：频道表随面板配置变化。"""
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/api/channels":
            self.handle_channels()
        elif path == "/api/config":
            self.handle_config()
        elif path in ("/", "/index.html", "/player.html"):
            # 旧入口（网页版直播）。给一个能看懂的回包，而不是 404 或错误页
            self.send_json(410, {"error": "网页版直播已移除",
                                 "hint": "桌面上点「直播」磁贴，走原生窗口"})
        else:
            self.send_json(404, {"error": "not found"})

    def handle_config(self):
        """返回面板里保存的直播源。

        优先问面板自己的 API（面板是唯一写入方，避免文件权限/镜像不同步问题），
        取不到再退回 /usr/local/share 的镜像文件。
        """
        data = {}
        try:
            req = urllib.request.Request(PANEL_LIVE_API)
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
        """拉取 M3U 源并转成 JSON：/api/channels?src=<m3u 地址>，不传 src 用配置里的。

        审计 v2 F-19B：这个接口原来接受任意 http/https 地址并把响应体原样
        回给调用方，等于一个本机 SSRF 代理（任何本机进程都能借它读内网/
        回环页面）。现在只认「面板里配置过的那一个源」——src 参数必须和
        配置值一致（或不传），并且跨主机跳转一律拒绝。
        """
        query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        asked = (query.get("src") or [""])[0].strip()
        src = configured_m3u()
        if asked:
            if not src or asked != src:
                self.send_json(403, {"error": "只允许拉取面板里配置的直播源"})
                return
        if not src:
            src = NAS_URL + "/"
        if urllib.parse.urlparse(src).scheme not in ("http", "https"):
            self.send_json(400, {"error": "只支持 http/https 的 M3U 地址"})
            return

        try:
            text = fetch_text(src, timeout=15)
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
        # 审计 v2 F-19B：原来是 `ACAO: *`，等于任何网页都能跨站读这个
        # 本机接口（配合 src 就是一个远程 SSRF）。页面本身同源，不需要它。
        origin = (self.headers.get("Origin") or "").strip()
        if origin in ("http://127.0.0.1:%d" % PORT,
                      "http://localhost:%d" % PORT):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        # 静默日志，只记录错误
        if not args or args[0] != 'GET /api/channels HTTP/1.1':
            super().log_message(format, *args)


class TVServer(socketserver.ThreadingTCPServer):
    """线程版 TCP 服务：线程设为 daemon，窗口关掉就跟着退出（FNTV-09）。"""
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64


if __name__ == "__main__":
    with TVServer((HOST, PORT), TVHandler) as httpd:
        print(f"直播后端运行在 http://{HOST}:{PORT}（仅接口，无网页）")
        httpd.serve_forever()