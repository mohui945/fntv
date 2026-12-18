#!/usr/bin/env python3
"""音乐 TV 的语音入口：在本机音乐库里找到最匹配的一首，直接打开音乐 TV 播放。

音乐 TV 2.7.106 起已并入桌面包，运行时在 /usr/local/bin/fnos-tv-music。
这里只 import 已经部署好的 core/ui 模块，复用它的账号配置、播放器和界面，
不改应用文件；旧独立包路径作为向后兼容的兜底。找不到音乐 TV 时返回 2，
由启动器回退「只打开音乐 TV」。
"""
from __future__ import annotations

import argparse
import json
import time
import math
import os
import re
import sys
import unicodedata
from concurrent.futures import ThreadPoolExecutor

APP_DIRS = ("/usr/local/bin/fnos-tv-music",
            "/usr/local/bin/fn-music-tv",
            "/usr/local/apps/@appcenter/fn-music-tv")

# 已经在放音乐的那个进程，用这条 unix socket 接「再放一首」。
# 为什么需要它：音乐 TV 自己没有单实例/控制通道（main.py 只认启动参数），
# 而语音切歌以前是「kill 掉当前应用 → 重新起一个进程 → 从播放页从头加载」，
# 用户看到的就是「说一句切歌，音乐软件先退出再重进」。
# 现在第一次播放起一个常驻进程并监听这里，之后每次切歌只往这里发一行 JSON，
# 同一个窗口内换队列，不重启。
CTL_PATH = "/tmp/fnos-tv-music-%d.sock" % os.getuid()


def ctl_alive():
    """已经在跑的音乐进程还在监听吗。"""
    import socket as _socket
    try:
        s = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
        s.settimeout(0.6)
        s.connect(CTL_PATH)
        s.close()
        return True
    except OSError:
        return False


def ctl_push(query, timeout=25.0):
    """把「播放 X」发给正在跑的音乐进程；返回 (ok, title 或错误原因)。"""
    import socket as _socket
    try:
        s = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
        s.settimeout(timeout)
        s.connect(CTL_PATH)
    except OSError as exc:
        return False, "没连上正在放歌的音乐TV：%r" % (exc,)
    try:
        s.sendall((json.dumps({"query": query}, ensure_ascii=False) + "\n").encode())
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(4096)
            if not chunk:
                break
            buf += chunk
    except OSError as exc:
        return False, "音乐TV 没回应：%r" % (exc,)
    finally:
        try:
            s.close()
        except OSError:
            pass
    try:
        res = json.loads(buf.decode("utf-8", "replace") or "{}")
    except ValueError:
        return False, "音乐TV 回了个看不懂的结果"
    if res.get("ok"):
        return True, str(res.get("title") or "")
    return False, str(res.get("reason") or "没找到这首歌")


PAGES = {
    "favorites": {"kind": "favorites", "title": "收藏"},
    "daily": {"kind": "playlist", "guid": "__daily__", "title": "每日推荐"},
}


def ctl_page(page, timeout=6.0, play=False):
    """让正在跑的音乐TV 跳到指定页（收藏 / 每日推荐），play=True 顺手开播。"""
    import socket as _socket
    try:
        s = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
        s.settimeout(timeout)
        s.connect(CTL_PATH)
    except OSError as exc:
        return False, "没连上音乐TV：%r" % (exc,)
    try:
        req = {"page": page}
        if play:
            req["play"] = True
        s.sendall((json.dumps(req, ensure_ascii=False) + "\n").encode())
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(4096)
            if not chunk:
                break
            buf += chunk
    except OSError as exc:
        return False, "音乐TV 没回应：%r" % (exc,)
    finally:
        try:
            s.close()
        except OSError:
            pass
    try:
        res = json.loads(buf.decode("utf-8", "replace") or "{}")
    except ValueError:
        return False, "音乐TV 回了个看不懂的结果"
    return (bool(res.get("ok")), str(res.get("reason") or PAGES.get(page, {}).get("title", "")))


def ctl_roam(timeout=8.0):
    """让正在跑的音乐TV 起随机漫游（不重启窗口）。"""
    import socket as _socket
    try:
        s = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
        s.settimeout(timeout)
        s.connect(CTL_PATH)
    except OSError as exc:
        return False, "没连上正在放歌的音乐TV：%r" % (exc,)
    try:
        s.sendall((json.dumps({"roam": True}) + "\n").encode())
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(4096)
            if not chunk:
                break
            buf += chunk
    except OSError as exc:
        return False, "音乐TV 没回应：%r" % (exc,)
    finally:
        try:
            s.close()
        except OSError:
            pass
    try:
        res = json.loads(buf.decode("utf-8", "replace") or "{}")
    except ValueError:
        return False, "音乐TV 回了个看不懂的结果"
    if res.get("ok"):
        return True, str(res.get("title") or "随机漫游")
    return False, str(res.get("reason") or "漫游没起来")


def _norm(text):
    s = unicodedata.normalize("NFKC", str(text or "")).lower()
    return re.sub(r"[\s，。！？、,.!?：:；;“”‘’\"'（）()《》<>·—_-]+", "", s)


def _find_app_dir():
    for d in APP_DIRS:
        if os.path.isfile(os.path.join(d, "main.py")):
            return d
    return ""


def _score(track, query):
    q = _norm(query)
    if not q:
        return 0
    title = _norm(getattr(track, "title", ""))
    artist = _norm(getattr(track, "artist_name", ""))
    album = _norm(getattr(track, "album_name", ""))
    if title == q:
        return 240
    if q in title:
        return 190
    if artist == q:
        return 170
    if q in artist:
        return 140
    if q in album:
        return 100
    return -1


def find_track(query, max_pages=400):
    """返回 (Track, total_scanned) 或 (None, 数量)。

    音乐后端没有搜索接口（/api/v1 只有 track/list 分页），只能扫全库。
    真机 7540 首串行要几十秒；分页彼此独立，用 12 个线程并发把等待压到
    5 秒左右，语音才等得起。
    """
    d = _find_app_dir()
    if not d:
        raise RuntimeError("没有找到音乐 TV")
    if d not in sys.path:
        sys.path.insert(0, d)
    from core.api import MusicApi
    from core.config import Config
    from core.provider import MusicProvider

    cfg = Config()
    api = MusicApi(cfg.server, cfg.token)

    def relogin():
        username = cfg.get("username") or ""
        password = cfg.get("password") or ""
        device_id = cfg.get("device_id") or ""
        data = api.login(username, password, device_id)
        token = data.get("userToken") or ""
        if token:
            api.token = token
            cfg.set("token", token)
        return token

    api.relogin = relogin
    provider = MusicProvider(api)
    # 音乐 TV 1.1.20 起维护一份本地曲名索引（7540 首内存里查 1~2 毫秒，落在
    # ~/.config/fn-music-tv/voice_index.json）。有索引就先查索引，冷启动这一步
    # 不用再分页扫全库——以前每次冷启动都 12 线程扫 151 页、5~20 秒，桌面那边
    # 的超时全靠 30 秒硬撑。索引不存在（老版本应用 / 第一次用）才走下面的扫库。
    try:
        from core.trackindex import TrackIndex
        index = TrackIndex(provider)
        if index.ready():
            hit, compared = index.search(query)
            if hit is not None:
                print("[music-voice] 本地索引命中（%d 首，毫秒级）" % compared, flush=True)
                return hit, compared
            # 索引可能是几分钟前的：没命中再扫一遍真库，别把新加的歌判成没有
            print("[music-voice] 本地索引没命中（%d 首），扫库复核" % compared, flush=True)
    except Exception as exc:  # noqa: BLE001
        print("[music-voice] 本地索引不可用，退回扫库：%r" % (exc,), flush=True)
    first = provider.all_tracks(1, 50)
    first_items = list(getattr(first, "items", []) or [])
    total = int(getattr(first, "total", 0) or len(first_items))
    page_count = max(1, min(int(max_pages), math.ceil(total / 50.0)))
    best, best_score, scanned = None, 0, 0

    def consume(items):
        nonlocal best, best_score, scanned
        scanned += len(items)
        for track in items:
            score = _score(track, query)
            if score > best_score:
                best, best_score = track, score

    consume(first_items)
    if page_count > 1:
        def fetch(page):
            try:
                return list(getattr(provider.all_tracks(page, 50), "items", []) or [])
            except Exception:
                return []
        with ThreadPoolExecutor(max_workers=12) as pool:
            for items in pool.map(fetch, range(2, page_count + 1)):
                consume(items)
    return best, scanned


def _serve_ctl(apply_track, start_roam=None, show_page=None):
    """在后台线程收「再放一首」，交给主线程换队列。

    搜索走 HTTP、一次要几秒，不能放在 UI 线程里（遥控器会卡住）；socket
    也必须在后台线程 accept，否则和 Qt 的事件循环抢。两边用一个队列交接。
    """
    import queue as _queue
    import socket as _socket
    import threading

    from PyQt6.QtCore import QTimer

    todo = _queue.Queue()
    # 扫全库很重（7540 首、12 并发页），两个搜索叠在一起只会互相拖慢：
    # 串起来排队，但别挡住 ping / page / roam 这些毫秒级请求。
    search_lock = threading.Lock()

    if os.path.exists(CTL_PATH):
        try:
            os.unlink(CTL_PATH)
        except OSError:
            pass
    srv = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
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
        """一条连接一个线程。

        以前 accept 和「扫全库找歌」挤在同一个线程里：一次搜索十几二十秒，
        期间所有「再放一首」都躺在 backlog 里没人 accept；再来一个只连不发
        （或发一半就断）的客户端，控制口就永久焊死。12-13 早上两句语音正是
        这么挂的：桌面把歌名推进来，等到 3 秒超时，屏幕写「发不进去：
        TimeoutError」，而请求那一行还在 socket 里没人读。
        """
        with conn:
            conn.settimeout(6.0)
            buf = b""
            try:
                while not buf.endswith(b"\n"):
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
            except _socket.timeout:
                print("[music-voice] ctl 半开连接（6 秒没发完），断开", flush=True)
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
                # 桌面巡检用（拉起后 20 秒还没开播就重开一次）：只回 pong，
                # 不碰播放队列，也不去扫库。
                reply(conn, True, title="pong")
                return
            if req.get("page"):
                name = str(req.get("page") or "")
                if show_page is None or name not in PAGES:
                    reply(conn, False, reason="不认识的页面")
                    return
                # 「播放我收藏的歌」：开页和开播是两件事，一起交过去
                todo.put(("page", name, bool(req.get("play"))))
                reply(conn, True, title=PAGES[name]["title"])
                return
            if req.get("roam"):
                if start_roam is None:
                    reply(conn, False, reason="这个版本不支持漫游")
                    return
                todo.put("roam")
                reply(conn, True, title="随机漫游")
                return
            q = str(req.get("query") or "").strip()
            if not q:
                reply(conn, False, reason="没说歌名")
                return
            try:
                with search_lock:
                    track, scanned = find_track(q)
            except Exception as exc:              # noqa: BLE001
                print("[music-voice] ctl search failed: %r" % (exc,), flush=True)
                reply(conn, False, reason="音乐库没连上")
                return
            if track is None:
                reply(conn, False, reason="没找到「%s」" % q)
                return
            print("[music-voice] ctl -> %s - %s (scanned %d)"
                  % (getattr(track, "title", ""),
                     getattr(track, "artist_name", ""), scanned), flush=True)
            todo.put(track)
            reply(conn, True, title=getattr(track, "title", ""))

    def loop():
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            # 每条连接单独一个线程：一次扫库不挡住后面的切歌请求
            threading.Thread(target=handle, args=(conn,), daemon=True).start()

    threading.Thread(target=loop, daemon=True).start()

    def drain():
        while True:
            try:
                t = todo.get_nowait()
            except _queue.Empty:
                return
            if t == "roam":
                try:
                    start_roam()
                except Exception as exc:          # noqa: BLE001
                    print("[music-voice] roam failed: %r" % (exc,), flush=True)
                continue
            if isinstance(t, tuple) and t[0] == "page":
                try:
                    show_page(t[1], play=bool(t[2]) if len(t) > 2 else False)
                except Exception as exc:          # noqa: BLE001
                    print("[music-voice] page failed: %r" % (exc,), flush=True)
                continue
            apply_track(t)

    # 定时器必须挂在应用上：play() 里的局部变量在 exec() 期间虽然还活着，
    # 但没人持有时容易被回收，表现是「切了一次歌，之后再也不响应」。
    timer = QTimer()
    timer.timeout.connect(drain)
    timer.start(150)
    return timer, srv


def _autoplay_list(win, tries=24, gap=250):
    """列表页加载完再点「播放全部」。

    刚 activate 的时候列表还是空的：早一步点等于什么都没点（用户反馈的
    「只开了收藏页不唱」就是漏了这一步）。所以每 250ms 看一眼，最多 6 秒，
    没好就老实不动——别把播放页压到空列表上。
    """
    from PyQt6.QtCore import QTimer
    page = getattr(win, "pages", {}).get("list")
    state = {"left": tries}

    def tick():
        state["left"] -= 1
        ready = (page is not None and getattr(page, "_loaded", False)
                 and not getattr(page, "_preparing", False))
        if ready and hasattr(page, "_play_all"):
            try:
                page._play_all()
                print("[music-voice] 列表已就绪，直接开播（播放全部）", flush=True)
                return
            except Exception as exc:              # noqa: BLE001
                print("[music-voice] 开播失败：%r" % (exc,), flush=True)
                return
        if state["left"] <= 0:
            print("[music-voice] 列表迟迟没加载完，没有开播", flush=True)
            return
        QTimer.singleShot(gap, tick)

    QTimer.singleShot(gap, tick)


def play(track, app=None, roam=False, page="", play_page=False):
    d = _find_app_dir()
    if d not in sys.path:
        sys.path.insert(0, d)
    os.chdir(d)
    from main import AppContext, MainWindow, cleanup_stale_mpv
    from core.config import Config
    from core.playback import PlaybackController

    cleanup_stale_mpv()
    if app is None:
        from main import SafeApp
        app = SafeApp([sys.argv[0]])
        app.setApplicationName("fn-music-tv-voice")
    cfg = Config()
    ctx = AppContext(cfg)
    ctx.playback = PlaybackController(ctx)
    scr = app.primaryScreen()
    geo = scr.geometry() if scr else None
    # 缩放基准必须先于 MainWindow：首页/播放页在构造时就把设计稿尺寸换算成
    # 像素缓存下来了，等窗口建完再调 set_screen，已经算好的那份不会重算。
    if geo:
        # theme 里的默认值是 1920x1080 / scale=1.0，少了这一步，4K 上画布只铺到
        # 1920x1080 —— 整个播放页缩在左上角，面积正好是屏幕的四分之一
        # （2.7.38 真机截图就是这么一副样子）。main.py 的启动流程里一直有
        # T.set_screen()，这条语音入口是照着它抄的，抄漏了这一句：走 rm 脚本
        # 启动时正常，走语音启动就只剩 1/4 屏。
        try:
            from ui import theme as _theme
            _theme.set_screen(geo.width(), geo.height())
        except Exception as exc:      # noqa: BLE001
            print("[music-voice] 缩放基准设置失败：%r" % (exc,), flush=True)
    win = MainWindow(ctx)
    ctx.window = win
    if geo:
        win.setFixedSize(geo.size())
    win.showFullScreen()
    win.setFocus()

    def apply_track(t):
        """同一窗口里换歌：只换队列和页面，不重建窗口、不重启进程。"""
        ctx.playback.set_queue([t], 0, None)
        win.show_page("player", t, push=False)

    def start_roam():
        """「放首歌」没给歌名：直接进随机漫游，别停在首页等用户再按一下。"""
        ctx.playback.start_roam()
        win.show_page("player", None, push=False)

    def show_page(name, play=False):
        payload = dict(PAGES[name])
        win.show_page("list", payload, push=False)
        if play:
            _autoplay_list(win)

    if roam:
        start_roam()
    elif track is not None:
        apply_track(track)
    if page and page in PAGES:
        # 等首页先画出来再跳，不然窗口刚映射就切页，用户看到一阵白/黑
        from PyQt6.QtCore import QTimer
        QTimer.singleShot(500, lambda: show_page(page, play=play_page))
    timer, srv = _serve_ctl(apply_track, start_roam, show_page)
    app._fn_music_ctl = (timer, srv)          # 防止被回收
    try:
        return app.exec()
    finally:
        try:
            srv.close()
        except OSError:
            pass
        try:
            os.unlink(CTL_PATH)
        except OSError:
            pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--query", default="")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--push", action="store_true",
                    help="只把歌名发给正在放的那个音乐进程，自己不起窗口")
    ap.add_argument("--page", default="",
                    help="直接跳到固定页：favorites（收藏）/ daily（每日推荐）")
    ap.add_argument("--play", action="store_true",
                    help="配合 --page：进页面后直接开播（播放全部）")
    ap.add_argument("--roam", action="store_true",
                    help="随机漫游（「放首歌」这类没给歌名的说法）")
    ap.add_argument("--alive", action="store_true",
                    help="打印正在放歌的音乐进程是否在跑（0/1）并退出")
    args = ap.parse_args()
    query = args.query.strip()
    if args.alive:
        print("1" if ctl_alive() else "0")
        return 0
    if args.page:
        if args.page not in PAGES:
            print("[music-voice] 不认识 --page %r" % (args.page,), flush=True)
            return 2
        if ctl_alive():
            ok, text = ctl_page(args.page, play=args.play)
            print("[music-voice] page %s -> ok=%s %s" % (args.page, ok, text),
                  flush=True)
            if ok:
                print(json.dumps({"ok": True, "title": PAGES[args.page]["title"]},
                                 ensure_ascii=False))
                return 0
            # 老实例（商店版 App）不认跳页：不再回一句失败就完事，
            # 自己开一个窗口跳过去，人至少能看到收藏页在播。
            print("[music-voice] 在跑的实例不支持跳页，另起窗口打开 %s"
                  % args.page, flush=True)
        query = args.page                       # 只用来判断「要不要建窗口」
    elif args.roam:
        # 已经在放歌：发一条 roam 过去，同一个窗口开漫游；没在放才自己起窗口。
        if ctl_alive():
            ok, text = ctl_roam()
            print("[music-voice] roam -> ok=%s %s" % (ok, text), flush=True)
            print(json.dumps({"ok": ok, "title": text if ok else "",
                              "reason": "" if ok else text}, ensure_ascii=False))
            # 应用已经在跑就绝不另起一个窗口：这会多出一个音乐进程，
            # 两个窗口互相盖、两路声音一起放。
            return 0 if ok else 3
        if args.dry_run:
            return 0
        query = ""                      # 走下面的建窗口分支
    elif not query:
        return 2
    # 已经在放歌：把这句「播放 X」发过去，同一个窗口换队列。
    # 不走这里的后果就是用户看到的现象——音乐软件先退干净、再重新进入。
    if (args.push or (not args.dry_run and ctl_alive())) and not args.page:
        ok, text = ctl_push(query)
        print("[music-voice] push %r -> ok=%s %s" % (query, ok, text), flush=True)
        if ok:
            print(json.dumps({"ok": True, "title": text}, ensure_ascii=False))
            return 0
        print(json.dumps({"ok": False, "reason": text}, ensure_ascii=False))
        return 3
    app = None
    splash = None
    if not args.dry_run:
        # 搜索要 5 秒左右（后端没有搜索接口），先把屏压住，别让用户看着
        # 上一个应用/桌面发呆，误以为语音没响应。
        d = _find_app_dir()
        if d not in sys.path:
            sys.path.insert(0, d)
        from main import SafeApp
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QLabel
        app = SafeApp([sys.argv[0]])
        app.setApplicationName("fn-music-tv-voice")
        splash = QLabel("正在打开「%s」…" % PAGES[args.page]["title"] if args.page
                        else "正在进入随机漫游…" if args.roam
                        else "正在音乐库找「%s」…" % query)
        splash.setAlignment(Qt.AlignmentFlag.AlignCenter)
        splash.setStyleSheet("background:#080a0e;color:#f2f4f8;font-size:42px;")
        splash.setWindowFlags(Qt.WindowType.FramelessWindowHint
                              | Qt.WindowType.WindowStaysOnTopHint)
        scr = app.primaryScreen()
        if scr:
            splash.setGeometry(scr.geometry())
        splash.show()
        app.processEvents()
    if args.page:
        print("[music-voice] page：直接打开 %s" % args.page, flush=True)
        print(json.dumps({"ok": True, "title": PAGES[args.page]["title"]},
                         ensure_ascii=False))
        if splash is not None:
            splash.close()
            splash = None
        return play(None, app, page=args.page, play_page=args.play)
    if args.roam:
        print("[music-voice] roam：直接进随机漫游", flush=True)
        print(json.dumps({"ok": True, "title": "随机漫游"}, ensure_ascii=False))
        if splash is not None:
            splash.close()
            splash = None
        return play(None, app, roam=True)
    try:
        track, scanned = find_track(query)
    except Exception as exc:
        print("[music-voice] search failed: %r" % (exc,), flush=True)
        return 2
    if track is None:
        # 没搜到不代表什么都不该发生：用户要的是「进音乐」，歌名只是顺带的
        # 条件。以前这里直接 return 3，窗口一关就回桌面，看起来像语音没反应。
        # 现在留在音乐 TV 里，先把「没找到」写清楚，再照常进主界面。
        print("[music-voice] no match for %r (scanned %d)" % (args.query, scanned),
              flush=True)
        print(json.dumps({"ok": False, "reason": "没找到「%s」" % query,
                          "opened": True}, ensure_ascii=False))
        if splash is not None:
            splash.setText("音乐库里没找到「%s」\n先打开音乐TV" % query)
            splash.setAlignment(Qt.AlignmentFlag.AlignCenter)
            splash.setWordWrap(True)
            t0 = time.monotonic()
            while time.monotonic() - t0 < 1.4:
                app.processEvents()
                time.sleep(0.05)
            splash.close()
            splash = None
        return play(None, app)
    print("[music-voice] %s - %s (scanned %d)"
          % (getattr(track, "title", ""), getattr(track, "artist_name", ""), scanned),
          flush=True)
    if args.dry_run:
        print(json.dumps({"guid": track.guid, "title": track.title,
                          "artist": track.artist_name}, ensure_ascii=False))
        return 0
    if splash is not None:
        splash.close()
    return play(track, app)


if __name__ == "__main__":
    sys.exit(main())
