"""通过 Chromium DevTools Protocol 直接读 Cookie（含 HttpOnly）。

为什么需要这个：相册后端要靠 NAS 域下的 ost / osrt 两个 HttpOnly cookie 调接口。
以前只能去读 Chromium 的 SQLite Cookie 库，而浏览器是**批量落盘**的——刚登录完
库里还是旧数据，导致「登录成功却读不到相册」，只能轮询等待，实测 20~60 秒。

QtWebEngine 支持开远程调试端口（QTWEBENGINE_CHROMIUM_FLAGS=--remote-debugging-port），
用 CDP 的 Network.getAllCookies 可以直接拿到内存里的全部 cookie（包括 HttpOnly），
不需要落盘。这样登录完成的那一刻，后端就能立刻拿到凭证，等盘的时间直接归零。
"""

import asyncio
import json
import time
import urllib.request

# 启动器默认已经开了 --remote-debugging-port=9333（见 fnos-tv-launcher.py），
# 9222 是手工调试时的备用端口。
CDP_PORTS = (9333, 9222)


def _targets(timeout=1.5, retries=3):
    """列 DevTools 目标。

    实测开机阶段 /json 会偶尔返回空或连接被拒（Chromium 还在起），所以这里
    多试几个路径、多试几轮，避免上层把「端口没就绪」误判成「没有 cookie」。
    """
    for attempt in range(retries):
        for port in CDP_PORTS:
            for path in ("/json", "/json/list"):
                try:
                    url = "http://127.0.0.1:%d%s" % (port, path)
                    with urllib.request.urlopen(url, timeout=timeout) as resp:
                        data = json.loads(resp.read().decode("utf-8"))
                    if data:
                        return data
                except Exception:
                    continue
        if attempt + 1 < retries:
            time.sleep(0.4)
    return []


def _ws_url():
    """取一个 page target 的调试地址；没有 page 就取任意 target。"""
    targets = _targets()
    for kind in ("page", "webview", "other"):
        for t in targets:
            if t.get("type") == kind and t.get("webSocketDebuggerUrl"):
                return t["webSocketDebuggerUrl"]
    for t in targets:
        if t.get("webSocketDebuggerUrl"):
            return t["webSocketDebuggerUrl"]
    return ""


async def _all_cookies(ws_url, timeout=3.0):
    import websockets

    async with websockets.connect(ws_url, max_size=16 * 1024 * 1024,
                                  open_timeout=timeout) as ws:
        await ws.send(json.dumps({"id": 1, "method": "Network.getAllCookies"}))
        while True:
            msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=timeout))
            if msg.get("id") == 1:
                return msg.get("result", {}).get("cookies", []) or []


def read_cookies(host, timeout=3.0):
    """返回 'ost=...; osrt=...' 形式的 Cookie 头；拿不到返回空串。

    host 例如 "192.168.1.10"（不带端口、不带协议）。只在 cookie 域匹配时采用，
    避免把别的站点的凭证串进来。
    """
    if not host:
        return ""
    ws_url = _ws_url()
    if not ws_url:
        return ""
    try:
        cookies = asyncio.run(_all_cookies(ws_url, timeout=timeout))
    except Exception:
        return ""
    picked = {}
    for c in cookies:
        domain = str(c.get("domain") or "")
        if domain.startswith("."):
            domain = domain[1:]
        if domain.split(":")[0] != host:
            continue
        name = c.get("name")
        if name in ("ost", "osrt") and c.get("value"):
            picked[name] = str(c["value"])
    parts = ["%s=%s" % (k, v) for k, v in picked.items()]
    return "; ".join(parts)


def available():
    """调试端口是否可用（启动器没开 CDP 时后端要退回读盘方案）。"""
    return bool(_targets())

def _run(coro, timeout=3.0):
    return asyncio.run(coro)


async def _set_cookies(ws_url, cookies, timeout=3.0):
    import websockets

    async with websockets.connect(ws_url, max_size=16 * 1024 * 1024,
                                  open_timeout=timeout) as ws:
        ok = 0
        for i, c in enumerate(cookies, start=1):
            await ws.send(json.dumps({"id": i, "method": "Network.setCookie",
                                      "params": c}))
            while True:
                msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=timeout))
                if msg.get("id") == i:
                    if (msg.get("result") or {}).get("success"):
                        ok += 1
                    break
        return ok


def write_cookies(host, cookie_header, timeout=3.0):
    """把 'ost=..; osrt=..' 形式的 cookie 写回 Chromium。

    用途：开机时如果浏览器里没有会话，但本地缓存里还留着上次登录的 cookie
    （osrt 有效期约一年），直接用 CDP 注入即可——影视/音乐/相册打开时就是
    已登录状态，完全不需要再走登录页。
    """
    if not host or not cookie_header:
        return 0
    ws_url = _ws_url()
    if not ws_url:
        return 0
    items = []
    for part in cookie_header.split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        name, _, value = part.partition("=")
        if not value:
            continue
        items.append({
            "name": name.strip(),
            "value": value.strip(),
            "domain": host,
            "path": "/",
            "secure": True,
            "httpOnly": name.strip() in ("ost", "osrt"),
        })
    if not items:
        return 0
    try:
        return _run(_set_cookies(ws_url, items, timeout=timeout), timeout=timeout * 2)
    except Exception:
        return 0
