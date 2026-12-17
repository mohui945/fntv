"""语音推送：让「播放 X」在当前这个窗口里换歌，而不是把应用杀了重开。

背景：fnos-desktop 的语音入口（/usr/local/bin/fnos-tv-voice-music.py）会先看
这条 socket 在不在——在就把歌名发过去，不在才走「替换当前原生应用」的老路。
以前只有语音入口自己起的那个进程监听，从桌面磁贴点进来的本应用不监听，于是
用户先在桌面上进音乐、再说一句「播放某某」，看到的就是音乐软件先退出、再重新
进入一遍。现在应用本体也监听同一条路径，两个入口谁在跑谁接管。

协议（一行 JSON 进、一行 JSON 出）：
    收 {"query": "晴天"}     -> {"ok": true, "title": "晴天"}
                               {"ok": false, "reason": "没找到「晴天」"}
    收 {"ping": true}        -> {"ok": true, "title": "pong"}（桌面 20 秒巡检用）

两条硬约束（12-13 卡死之后定的，别改回去）：
  1. accept 之后一条连接一个线程。以前扫库和 accept 挤在同一个线程里，一次
     扫库十几秒，这期间的 ping 和下一句点歌全躺在 backlog 里没人 accept；
     再碰上一个只连不发的客户端，控制口就永久焊死。
  2. 点歌查内存索引（core/trackindex.py），不在请求路径上扫全库。扫库只在
     后台建索引时发生一次，之后点歌是毫秒级的。
"""
from __future__ import annotations

import json
import os
import socket
import threading
from queue import Empty, Queue

from core.trackindex import TrackIndex, norm, score

# 必须和 fnos-tv-voice-music.py 里的 CTL_PATH 一模一样，谁在跑谁 bind。
CTL_PATH = "/tmp/fnos-tv-music-%d.sock" % os.getuid()


def ctl_alive():
    """已经有别的进程在监听吗（同路径只能有一个）。"""
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(0.6)
        s.connect(CTL_PATH)
        s.close()
        return True
    except OSError:
        return False


def _norm(text):
    return norm(text)


def _score(track, query):
    """对 Track 对象打分（与 trackindex.score 同一套权重）。"""
    return score(norm(getattr(track, "title", "")),
                 norm(getattr(track, "artist_name", "")),
                 norm(getattr(track, "album_name", "")), norm(query))


def find_track(provider, query, max_pages=400, index=None):
    """返回 (Track, 比较了多少首)。

    先查内存索引（毫秒级）；索引还没建好（刚装完第一次用）才退回分页扫全库，
    顺手把扫到的结果灌进索引，下一次就不用再扫。
    """
    if index is not None and index.ready():
        return index.search(query)
    best, best_score, scanned = None, 0, 0
    rows = []
    first = provider.all_tracks(1, 50)
    first_items = list(getattr(first, "items", []) or [])
    total = int(getattr(first, "total", 0) or len(first_items))
    page_count = max(1, min(int(max_pages), -(-total // 50)))

    def consume(items):
        nonlocal best, best_score, scanned
        scanned += len(items)
        rows.extend(items)
        for track in items:
            s = _score(track, query)
            if s > best_score:
                best, best_score = track, s

    consume(first_items)
    if page_count > 1:
        from concurrent.futures import ThreadPoolExecutor

        def fetch(page):
            try:
                return list(getattr(provider.all_tracks(page, 50), "items", []) or [])
            except Exception:  # noqa: BLE001 — 单页失败不该毁掉整次搜索
                return []

        with ThreadPoolExecutor(max_workers=12) as pool:
            for items in pool.map(fetch, range(2, page_count + 1)):
                consume(items)
    return best, scanned


def serve(apply_track, provider, index=None):
    """开始监听，返回 (定时器, server socket)；bind 失败直接抛 OSError。

    搜索走内存索引、socket 每连接一个线程，UI 线程只收「该播哪首」。
    """
    from PyQt6.QtCore import QTimer

    todo = Queue()
    if index is None:
        index = TrackIndex(provider)
    index.ensure_refreshed()

    # 先看有没有活着的监听者：有就不能动那条路径。否则删掉再 bind 会把
    # 正在放歌的那个进程的 socket 抢走，它的窗口还在、却再也收不到指令。
    if ctl_alive():
        raise OSError("已有实例在监听 %s" % CTL_PATH)
    if os.path.exists(CTL_PATH):      # 残留文件（上一个进程被强杀）才清
        try:
            os.unlink(CTL_PATH)
        except OSError:
            pass
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(CTL_PATH)
    srv.listen(8)

    def reply(conn, ok, title="", reason=""):
        body = json.dumps({"ok": ok, "title": title, "reason": reason},
                          ensure_ascii=False) + "\n"
        try:
            conn.sendall(body.encode())
        except OSError:
            pass

    def handle(conn):
        with conn:
            conn.settimeout(6.0)      # 只连不发/发一半的客户端不能把线程焊住
            buf = b""
            try:
                while not buf.endswith(b"\n"):
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
            except socket.timeout:
                print("[ctl] 半开连接（6 秒没发完），断开", flush=True)
                reply(conn, False, reason="请求没收全（6 秒超时）")
                return
            except OSError:
                return
            try:
                req = json.loads(buf.decode("utf-8", "replace") or "{}")
            except ValueError:
                reply(conn, False, reason="请求看不懂")
                return
            if not isinstance(req, dict):
                reply(conn, False, reason="请求看不懂")
                return
            if req.get("ping"):
                # 桌面巡检只想知道「你还活着」，别去碰队列、别去扫库
                reply(conn, True, title="pong")
                return
            q = str(req.get("query") or "").strip()
            if not q:
                reply(conn, False, reason="没说歌名")
                return
            try:
                track, scanned = find_track(provider, q, index=index)
            except Exception as exc:  # noqa: BLE001
                print("[ctl] 搜歌失败: %r" % (exc,), flush=True)
                reply(conn, False, reason="音乐库没连上")
                return
            if track is None:
                reply(conn, False, reason="没找到「%s」" % q)
                return
            print("[ctl] -> %s - %s (compared %d)" % (
                getattr(track, "title", ""), getattr(track, "artist_name", ""), scanned),
                flush=True)
            todo.put(track)
            reply(conn, True, title=getattr(track, "title", ""))
            # 索引过期就在后台核一遍（本地时间判断，不发请求、不挡这条回复）
            index.ensure_refreshed()

    def loop():
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            threading.Thread(target=handle, args=(conn,), daemon=True).start()

    threading.Thread(target=loop, daemon=True).start()

    def drain():
        try:
            while True:
                apply_track(todo.get_nowait())
        except Empty:
            pass

    timer = QTimer()
    timer.timeout.connect(drain)
    timer.start(150)
    return timer, srv


def close(srv):
    try:
        srv.close()
    except OSError:
        pass
    try:
        os.unlink(CTL_PATH)
    except OSError:
        pass
