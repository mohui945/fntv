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
import os
import socket as _socket
import time
import urllib.request

# 启动器默认已经开了 --remote-debugging-port=9333（见 fnos-tv-launcher.py），
# 9222 是手工调试时的备用端口。
CDP_PORTS = (9333, 9222)

# ---------------------------------------------------------------- 本机 cookie 桥
# 审计 v2 F-14（2026-12-09）：CDP 端口完全没有鉴权，本机任何一个账号连上
# 就能读全部会话 cookie、导航任意页面、在页面里执行 JS。默认已经不开这个
# 端口了（要调试得显式设 FNOS_TV_DEBUG_CDP=1），改为启动器在进程内用
# Qt 的 cookieStore 读/写，再通过一个 0600 的 unix socket 暴露给同 UID 的
# 后端进程（相册 / 原生播放）。socket 文件权限由内核校验，别的账号连不上，
# 也就不用再开任何 TCP 端口。
BRIDGE_PATH = os.path.join(os.path.expanduser("~"), ".local", "state",
                           "fnos-tv", "cookie.sock")


def _bridge_call(line, timeout=1.5):
    """往桥发一行请求，读回一行应答；通道不通返回空串（调用方自己兜底）。"""
    s = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(BRIDGE_PATH)
        s.sendall(line.encode("utf-8", "replace") + b"\n")
        data = b""
        while b"\n" not in data and len(data) < 65536:
            chunk = s.recv(4096)
            if not chunk:
                break
            data += chunk
        return data.decode("utf-8", "replace").strip()
    except Exception:
        return ""
    finally:
        try:
            s.close()
        except Exception:
            pass


def bridge_available():
    return os.path.exists(BRIDGE_PATH)


# 启动器自己也在用同一套接口，但它就在持有 cookieStore 的那个进程里：
# 再绕一圈 unix socket 会把自己（主线程）卡在等应答上，所以进程内直接注册
# 直连实现，优先于 socket。
_LOCAL = {}


def set_local_provider(read_fn, write_fn):
    _LOCAL["read"] = read_fn
    _LOCAL["write"] = write_fn


def _bridge_read(host, timeout=1.5):
    resp = _bridge_call("GET %s" % host, timeout)
    if resp.startswith("OK"):
        return resp[2:].strip()
    return ""


def _bridge_write(host, header, timeout=2.0):
    header = " ".join(header.split("\n"))
    resp = _bridge_call("PUT %s\t%s" % (host, header), timeout)
    if not resp.startswith("OK"):
        return 0
    try:
        return int(resp.split()[1])
    except (IndexError, ValueError):
        return 0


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
    local = _LOCAL.get("read")
    if local is not None:
        try:
            vals = local(host) or {}
        except Exception:
            vals = {}
        return "; ".join("%s=%s" % (k, v) for k, v in vals.items()
                         if k in ("ost", "osrt") and v)
    # 优先走同 UID 的 unix socket 桥（启动器进程内读 Qt cookieStore）。
    # 桥在线就是权威：它读的是量子里的内存 cookie，读不到就真的没有，
    # 不要再退回去连（默认已关的）调试端口空等。
    if bridge_available():
        return _bridge_read(host, timeout)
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
    """cookie 通道是否可用：unix 桥在线，或显式开了调试端口。"""
    if bridge_available():
        return True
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
    local = _LOCAL.get("write")
    if local is not None:
        try:
            return int(local(host, cookie_header))
        except Exception:
            return 0
    # 优先走同 UID 的 unix socket 桥：启动器在进程内用 Qt cookieStore 写入，
    # 立刻对页面生效；不再需要任何 TCP 调试端口。
    if bridge_available():
        return _bridge_write(host, cookie_header, timeout=timeout)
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
