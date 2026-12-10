#!/usr/bin/env python3
"""fnos TV 原生飞牛影视客户端 —— 入口。

运行：
  python3 main.py                 # 全屏启动（电视上用）
  python3 main.py --screenshot out.png [--page home] [--size 3840x2160]   # 离屏渲染自检
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PyQt6.QtCore import QMetaObject, QTimer, Qt, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QColor, QGuiApplication, QKeyEvent, QPainter, QPalette
import traceback

from PyQt6.QtWidgets import QApplication, QWidget

from core import config as config_mod
from core.api import FsApi, FsApiError
from core.provider import MediaProvider
from ui import theme as T
from ui.images import ImageStore
from ui.pages.detail import DetailPage
from ui.pages.home import HomePage
from ui.pages.library import LibraryPage
from ui.pages.player import PlayerPage
from ui.pages.more import MorePage
from ui.pages.settings import SettingsPage
from ui.pages.account import AccountPage
from ui.pages.search import SearchPage

# 已经在跑的这个窗口，用这条 socket 接「再搜一个」。
# 为什么需要它：语音说「播放某某」以前走的是启动器的「替换正在跑的应用」——
# 先 terminate 再起新进程，用户看到的是影视TV 整个退一遍、再从头加载。
# 现在第一次由语音打开时这个进程就常驻并监听这里，之后每次搜索只把关键词
# 发过来，同一个窗口换搜索词，不重启。
CTL_PATH = "/tmp/fnos-tv-mediatv-%d.sock" % os.getuid()


def ctl_alive():
    import socket as _socket
    try:
        s = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
        s.settimeout(0.6)
        s.connect(CTL_PATH)
        s.close()
        return True
    except OSError:
        return False


def ctl_push(query, autoplay=False, timeout=6.0, episode=0, season=0):
    """把「搜这个」发给已经在跑的影视TV；返回 (ok, reason)。

    episode>0 / season>0 表示「直接播第 N 季第 M 集」：搜索词为空时就是
    让当前详情页跳季/跳集。
    """
    import json
    import socket as _socket
    try:
        s = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
        s.settimeout(timeout)
        s.connect(CTL_PATH)
    except OSError as exc:
        return False, "没连上正在跑的影视TV：%r" % (exc,)
    try:
        req = {"search": query, "autoplay": bool(autoplay)}
        if int(episode or 0) > 0:
            req["episode"] = int(episode)
        if int(season or 0) > 0:
            req["season"] = int(season)
        s.sendall((json.dumps(req, ensure_ascii=False) + "\n").encode())
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(4096)
            if not chunk:
                break
            buf += chunk
    except OSError as exc:
        return False, "影视TV 没回应：%r" % (exc,)
    finally:
        try:
            s.close()
        except OSError:
            pass
    try:
        res = json.loads(buf.decode("utf-8", "replace") or "{}")
    except ValueError:
        return False, "影视TV 回了个看不懂的结果"
    return bool(res.get("ok")), str(res.get("reason") or "")


def _serve_ctl(win):
    """后台线程收指令，主线程切页/灌搜索词。

    socket accept 必须在后台线程（不能占着 Qt 事件循环），而 show_page /
    start_external_search 必须在主线程——两边用一个队列交接。
    搜索本身是页面里的异步任务，这里回 ok 就够了，不用等结果。
    """
    import json
    import queue as _queue
    import socket as _socket
    import threading

    todo = _queue.Queue()
    if os.path.exists(CTL_PATH):
        try:
            os.unlink(CTL_PATH)
        except OSError:
            pass
    srv = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    srv.bind(CTL_PATH)
    srv.listen(4)

    def loop():
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            with conn:
                buf = b""
                try:
                    while not buf.endswith(b"\n"):
                        chunk = conn.recv(4096)
                        if not chunk:
                            break
                        buf += chunk
                except OSError:
                    continue
                try:
                    req = json.loads(buf.decode("utf-8", "replace") or "{}")
                except ValueError:
                    req = {}
                q = str(req.get("search") or "").strip()
                try:
                    ep = int(req.get("episode") or 0)
                except (TypeError, ValueError):
                    ep = 0
                try:
                    sea = int(req.get("season") or 0)
                except (TypeError, ValueError):
                    sea = 0
                if not q and ep <= 0 and sea <= 0:
                    body = {"ok": False, "reason": "没说搜什么"}
                else:
                    # 空搜索词 + 季/集 = 在当前详情页跳（「第六集」「第二季」）
                    todo.put((q, bool(req.get("autoplay")), ep, sea))
                    body = {"ok": True}
                try:
                    conn.sendall((json.dumps(body, ensure_ascii=False) + "\n").encode())
                except OSError:
                    pass

    threading.Thread(target=loop, daemon=True).start()

    def drain():
        try:
            while True:
                q, autoplay, ep, sea = todo.get_nowait()
                print("[ctl] search %r autoplay=%s season=%d episode=%d"
                      % (q, autoplay, sea, ep), flush=True)
                if q and (ep > 0 or sea > 0):
                    # 已经在看同一部：别再搜一遍（搜一次要好几秒，还会把正在
                    # 播的画面切走），直接在详情页跳季/跳集。
                    page = win.pages.get("detail")
                    cur = ""
                    try:
                        obj = getattr(page, "item", None) or getattr(page, "detail", None)
                        cur = str(getattr(obj, "title", "") or "")
                    except Exception:
                        cur = ""
                    # 这套库的季是各自一个条目：正在看「庆余年 第二季」时说
                    # 第一季，不能原地跳，得重新搜条目；只有标题里就是这一季
                    # （或没指定季/第一季）才原地跳。
                    from core.textnum import cn_num
                    import re as _re
                    m = _re.search(r"第([一二三四五六七八九十0-9]+)季", cur or "")
                    if m:
                        # 标题里写了季：只有就是这一季，才能原地跳
                        got = m.group(1)
                        want = cn_num(sea) if sea > 0 else ""
                        title_has_season = bool(want) and got in (want, str(sea))
                    else:
                        # 标题没写季：这条一般是整部（等于第一季），只认第一季/
                        # 不指定季；说第二季必须去搜真正的第二季条目
                        title_has_season = int(sea or 0) <= 1
                    if cur and (q in cur or cur in q) and title_has_season:
                        # 标题已经是这一季的条目时，条目内部那一季就是 season 1
                        eff = 1 if (sea > 1 and title_has_season) else sea
                        if page is not None and ep > 0:
                            # 条目内部只有一季，集号按条目算
                            ok = bool(page.play_episode_number(ep, 0))
                        elif page is not None and eff > 0:
                            # 这部剧正在放（播放页上的那集就在本片集列表里）：
                            # 「播放第二季」只是指这部片，别把人从第 12 集打回第 1 集
                            playing = None
                            pl = win.pages.get("player")
                            if pl is not None and win.current_name == "player":
                                playing = getattr(pl, "item", None)
                            same_show = bool(
                                playing is not None and any(
                                    str(getattr(e, "guid", "")) == str(
                                        getattr(playing, "guid", ""))
                                    for e in (getattr(page, "episodes", None) or [])))
                            if same_show:
                                print("[ctl] 这部剧正在放，季请求原地不动", flush=True)
                                ok = True
                            else:
                                ok = bool(page.play_season_number(eff))
                            if not ok and not page.episodes_ready():
                                # 集数还在路上：记下待续播，等加载完直接接上，
                                # 别为了同一部片再搜一遍（要多等五秒）
                                ok = bool(page.queue_season(eff))
                        else:
                            # 只说片名、人就在这部片详情页：原地不动就算成功
                            ok = True
                        print("[ctl] 同片直跳 season=%d episode=%d -> %s"
                              % (sea, ep, ok), flush=True)
                        if ok:
                            continue
                if not q and (ep > 0 or sea > 0):
                    # 就在当前详情页跳季/跳集，找不到就明说
                    page = win.pages.get("detail")
                    if page is not None and ep > 0:
                        ok = bool(page.play_episode_number(ep, sea))
                    elif page is not None:
                        ok = bool(page.play_season_number(sea))
                    else:
                        ok = False
                    print("[ctl] jump season=%d episode=%d -> %s"
                          % (sea, ep, ok), flush=True)
                    continue
                win.show_page("search", None, push=False)
                win.pages["search"].start_external_search(q, autoplay, ep, sea)
        except _queue.Empty:
            pass

    t = QTimer()
    t.timeout.connect(drain)
    t.start(120)
    return t, srv


class SafeApp(QApplication):
    # PyQt6 里槽函数异常会直接 abort 进程（电视上表现为闪退回桌面）。
    # 统一兜住并记录，保证 UI 不因为单个回调出错而整体崩溃。
    def notify(self, receiver, event):
        try:
            return super().notify(receiver, event)
        except Exception:
            try:
                traceback.print_exc()
            except Exception:
                pass
            return False


def cleanup_stale_mpv():
    """清理上次异常退出遗留的 mpv：它们会一直占着服务端转码通道（导致 System busy）。"""
    try:
        import subprocess
        subprocess.run(["pkill", "-f", "/tmp/fn-media-tv-mpv-"], timeout=3,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


class AppContext:
    def __init__(self, config: config_mod.Config):
        self.config = config
        self.api = FsApi(config.server, config.token)
        self.provider = MediaProvider(self.api)
        self.images = ImageStore(self.api)
        self.window = None
        # 语音「播亮剑第 10 集」：等详情页的剧集列表到位后按集数挑，挑完清掉
        self.play_episode = 0
        # 语音里的「第二季」：0 = 不指定季
        self.play_season = 0
        # 登录失败原因（首页空态用它给出可操作提示，而不是只写「没有内容」）
        self.login_error = ""
        # 本次启动是否真的现场登录过（token 为空/失效）——登录成功后要重拉首页，
        # 否则首页那次早于登录的请求会把页面永久停在 Auth Failed 的空态。
        self.did_login = False

    def login_if_needed(self):
        """token 为空或失效时尝试用配置里的账号登录。"""
        try:
            if self.api.token:
                self.api.user_info()
                return True
        except FsApiError as e:
            if not e.auth_failed:
                return True
        user = self.config.get("username") or ""
        pwd = self.config.get("password") or ""
        if user and pwd:
            try:
                token = self.api.login(user, pwd)
                self.config.set("token", token)
                self.did_login = True
                return True
            except FsApiError as e:
                print("[auth] 登录失败:", e)
                msg = str(e)
                if "Password Incorrect" in msg or "Invalid Params" in msg:
                    self.login_error = (
                        "影视服务还没有初始化，或该账号未同步到影视。\n"
                        "请先在 NAS 的「影视」应用完成首次设置"
                        "（账号密码与 NAS 相同），再回电视按「刷新」重试。")
                elif "timed out" in msg.lower() or "connect" in msg.lower():
                    self.login_error = "连不上影视服务（%s），按「刷新」重试。" % msg
                else:
                    self.login_error = "影视登录失败：%s" % msg
        return False


def _sink_volume():
    """读取当前系统音量（pactl），失败返回 None。"""
    try:
        out = subprocess.run(["pactl", "get-sink-volume", "@DEFAULT_SINK@"],
                             capture_output=True, text=True, timeout=2,
                             env=dict(os.environ, LANG="C", LC_ALL="C")).stdout
        m = re.search(r"(\d+)%", out)
        return int(m.group(1)) if m else None
    except Exception:
        return None


def _sink_muted():
    try:
        out = subprocess.run(["pactl", "get-sink-mute", "@DEFAULT_SINK@"],
                             capture_output=True, text=True, timeout=2,
                             env=dict(os.environ, LANG="C", LC_ALL="C")).stdout
        return "yes" in out.lower()
    except Exception:
        return False


def _set_sink_volume(level):
    try:
        subprocess.run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", "%d%%" % max(0, min(150, int(level)))],
                       capture_output=True, timeout=2)
    except Exception:
        pass


def _toggle_sink_mute():
    try:
        subprocess.run(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "toggle"],
                       capture_output=True, timeout=2)
    except Exception:
        pass


class VolumeOSD(QWidget):
    """音量提示条（独立 override-redirect 窗口，盖在全屏视频上也看得见）。

    以前它是主窗口的原生子控件：主窗口是 WM 管的 fullscreen，mpv 的视频层和它
    在同一个顶层窗口里抢层级，真机上出现过「音量调得动、提示看不见」。
    现在和启动器的 ElevatedOsd、直播的 OSD 一样绕过 WM
    （X11BypassWindowManagerHint）自己叠层 —— 这条路径只在启动器没抓走音量键
    （兜底）时才会走到，但两条路径都必须能看见提示。
    """

    def __init__(self):
        super().__init__(None,
                         Qt.WindowType.Tool
                         | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint
                         | Qt.WindowType.X11BypassWindowManagerHint
                         | Qt.WindowType.WindowTransparentForInput
                         | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.level = 50
        self.muted = False
        self.hide()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)

    def show_level(self, level, muted=False):
        self.level = max(0, min(100, int(level or 0)))
        self.muted = bool(muted)
        scr = QApplication.primaryScreen().geometry()
        bw = int(scr.width() * 0.22)
        bh = int(scr.width() * 0.055)
        self.setGeometry(scr.x() + int((scr.width() - bw) / 2),
                         scr.y() + int(scr.width() * 0.07), bw, bh)
        self.show()
        self.raise_()
        try:      # override-redirect 窗口不受 WM 管理，自己压到最上层
            subprocess.run(["xdotool", "windowraise", str(int(self.winId()))],
                           capture_output=True, timeout=2)
        except Exception:
            pass
        self.update()
        self._timer.start(2200)

    def paintEvent(self, ev):
        from PyQt6.QtCore import QRectF
        from PyQt6.QtGui import QFontMetrics
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            r = QRectF(self.rect())
            # 先把整窗口刷黑：没有合成器，透明区域会露成上一条内容的残影
            p.fillRect(self.rect(), QColor(0, 0, 0))
            p.setBrush(QColor(0, 0, 0, 225))
            p.setPen(QColor(255, 255, 255, 40))
            p.drawRoundedRect(r, r.height() * 0.28, r.height() * 0.28)
            # 文字
            label = "静音" if self.muted else "音量 %d%%" % self.level
            p.setPen(QColor("#f2f3f5"))
            f = T.F_normal(30)
            p.setFont(f)
            fm = QFontMetrics(f)
            tw = fm.horizontalAdvance(label)
            bar_w = r.width() - tw - T.S(70)
            bar_x = r.left() + T.S(30)
            bar_y = r.center().y()
            p.drawText(int(bar_x), int(bar_y + fm.ascent() / 2 - 2), label)
            # 进度条
            track = QRectF(bar_x + tw + T.S(24), r.center().y() - T.S(6), bar_w - T.S(40), T.S(12))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 255, 255, 55))
            p.drawRoundedRect(track, track.height() / 2, track.height() / 2)
            fill = QRectF(track)
            fill.setWidth(track.width() * (0 if self.muted else (self.level / 100.0)))
            p.setBrush(QColor("#4f7cff") if not self.muted else QColor(120, 120, 130))
            p.drawRoundedRect(fill, track.height() / 2, track.height() / 2)
        finally:
            p.end()


class MainWindow(QWidget):
    def __init__(self, ctx: AppContext):
        super().__init__()
        self.ctx = ctx
        self.setWindowTitle("影视TV")
        self.setStyleSheet("background: #0d0f13;")
        self.pages = {}
        self.stack = []          # [(name, payload)]
        self.current = None
        self.current_name = ""
        self._build_pages()
        self.show_page("home", None, push=False)
        self.install_key_filter()
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFocus()
        self.volume_osd = VolumeOSD()
        self.volume_osd.hide()

    # ---------- 页面管理 ----------
    @pyqtSlot()
    def reload_home(self):
        """认证线程结束后由主线程重拉首页（否则空态会一直停在旧文案）。"""
        self.home.reload()

    def _build_pages(self):
        self.home = HomePage(self.ctx, self)
        self.library = LibraryPage(self.ctx, self)
        self.detail = DetailPage(self.ctx, self)
        self.player = PlayerPage(self.ctx, self)
        self.more = MorePage(self.ctx, self)
        self.settings = SettingsPage(self.ctx, self)
        self.account = AccountPage(self.ctx, self)
        self.search = SearchPage(self.ctx, self)
        self.pages = {"home": self.home, "library": self.library, "detail": self.detail,
                      "player": self.player, "more": self.more, "settings": self.settings,
                      "account": self.account, "search": self.search}
        for name, page in self.pages.items():
            page.hide()
            page.navigate.connect(self._on_navigate)
            page.request_exit.connect(self._on_exit_request)
        self.player.request_exit.connect(lambda: self.show_page("detail", None, push=False))

    def show_page(self, name: str, payload=None, push=True):
        page = self.pages.get(name)
        if page is None:
            return
        if self.current is page:
            page.activate(payload)
            return
        if self.current is not None:
            self.current.deactivate()
            self.current.hide()
        if push:
            self.stack.append((self.current_name, self.current_payload if hasattr(self, "current_payload") else None))
        self.current_payload = payload
        self.current = page
        self.current_name = name
        page.setGeometry(self.rect())
        page.activate(payload)
        page.show()
        page.raise_()
        page.setFocus()

    def go_back(self):
        if self.current_name == "home":
            self._on_exit_request()
            return
        # 播放页返回 -> 回详情
        if self.current_name == "player":
            self.show_page("detail", self.player.item, push=False)
            return
        while self.stack:
            name, payload = self.stack.pop()
            if name and name in self.pages:
                if name == "detail":
                    payload = getattr(self.detail, "item", None) or payload
                self.show_page(name, payload, push=False)
                return
        self.show_page("home", None, push=False)

    def _on_navigate(self, action: str, payload):
        if action == "back":
            self.go_back()
        elif action == "detail":
            self.stack.append((self.current_name, getattr(self, "current_payload", None)))
            self.show_page("detail", payload, push=False)
        elif action == "play":
            self.stack.append((self.current_name, getattr(self, "current_payload", None)))
            self.show_page("player", payload, push=False)
        elif action == "library":
            self.stack.append((self.current_name, getattr(self, "current_payload", None)))
            self.show_page("library", payload, push=False)
        elif action == "classify":
            self.stack.append((self.current_name, getattr(self, "current_payload", None)))
            self.show_page("library", payload, push=False)
        elif action in ("search", "more", "account", "settings"):
            self.stack.append((self.current_name, getattr(self, "current_payload", None)))
            self.show_page(action, payload, push=False)
        elif action == "home":
            self.show_page("home", None, push=False)

    def _on_exit_request(self):
        self.close()

    # ---------- 按键 ----------
    def install_key_filter(self):
        """焦点可能落在 mpv/原生子窗口上导致 MainWindow.keyPressEvent 收不到按键，
        这里在 QApplication 层面兜一层：只要是本窗口是活动窗口，就把按键转给当前页。"""
        from PyQt6.QtCore import QEvent
        app = QApplication.instance()
        if app is None:
            return
        self._key_event_types = (QEvent.Type.KeyPress,)
        app.installEventFilter(self)

    def eventFilter(self, obj, ev):
        try:
            from PyQt6.QtCore import QEvent
            if ev.type() == QEvent.Type.KeyPress and self.isActiveWindow():
                action = key_to_action(ev)
                if action is not None:
                    if action == "voice":
                        self._trigger_voice()
                        return True
                    if action.startswith("volume_"):
                        self._handle_volume(action)
                        return True
                    if self.current is not None and self.current.handle_key(action):
                        return True
                    return True
        except Exception:
            pass
        return super().eventFilter(obj, ev)

    def _trigger_voice(self):
        """F8（或 2.4G 拾音器映射的语音键）拉起桌面语音助手。

        助手是启动器里的同一个进程：这里只通过本地 socket 发一个 start，
        不复制一套录音/识别逻辑，也不会把媒体应用自己的按键状态弄乱。
        """
        try:
            subprocess.Popen(["/usr/local/bin/fnos-tv-voice-trigger"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
        except Exception:
            pass

    def _handle_volume(self, action):
        """音量键：调整系统音量并显示提示条（原版启动器里也是 pactl 控制系统音量）。"""
        try:
            print("[vol]", action, "->", flush=True)
            if action == "volume_mute":
                _toggle_sink_mute()
                muted = _sink_muted()
                self.volume_osd.show_level(_sink_volume() or 0, muted)
            else:
                cur = _sink_volume()
                if cur is None:
                    return True
                delta = 5 if action == "volume_up" else -5
                new = max(0, min(100, cur + delta))
                _set_sink_volume(new)
                if _sink_muted() and new > 0:
                    _toggle_sink_mute()
                self.volume_osd.show_level(new, False)
            # 注意：mpv 走系统混音（pulse），这里不要再改 mpv 自身 volume，否则会二次衰减
        except Exception:
            pass
        return True

    def keyPressEvent(self, ev: QKeyEvent):
        action = key_to_action(ev)
        if action is None:
            super().keyPressEvent(ev)
            return
        if action == "voice":
            self._trigger_voice()
            ev.accept()
            return
        if action.startswith("volume_"):
            self._handle_volume(action)
            ev.accept()
            return
        if self.current is not None and self.current.handle_key(action):
            ev.accept()
            return
        ev.accept()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        for page in self.pages.values():
            page.setGeometry(self.rect())

    def closeEvent(self, ev):
        try:
            self.player.cleanup()
        except Exception:
            pass
        super().closeEvent(ev)


_KEYMAP = {
    Qt.Key.Key_Up: "up",
    Qt.Key.Key_Down: "down",
    Qt.Key.Key_Left: "left",
    Qt.Key.Key_Right: "right",
    Qt.Key.Key_Return: "ok",
    Qt.Key.Key_Enter: "ok",
    Qt.Key.Key_Space: "ok",
    Qt.Key.Key_F8: "voice",
    Qt.Key.Key_Escape: "back",
    Qt.Key.Key_Backspace: "back",
    Qt.Key.Key_Back: "back",              # 遥控器「返回」= XF86Back
    Qt.Key.Key_VolumeUp: "volume_up",     # 遥控器音量+ = XF86AudioRaiseVolume
    Qt.Key.Key_VolumeDown: "volume_down",  # 遥控器音量- = XF86AudioLowerVolume
    Qt.Key.Key_VolumeMute: "volume_mute",  # 遥控器静音 = XF86AudioMute
    Qt.Key.Key_Menu: "menu",
    Qt.Key.Key_MediaPlay: "play_pause",
    Qt.Key.Key_MediaPause: "play_pause",
    Qt.Key.Key_MediaTogglePlayPause: "play_pause",
    Qt.Key.Key_MediaNext: "next",
    Qt.Key.Key_MediaPrevious: "prev",
}


def key_to_action(ev: QKeyEvent):
    return _KEYMAP.get(ev.key(), None)


def make_app(argv):
    parser = argparse.ArgumentParser()
    parser.add_argument("--screenshot", default="")
    parser.add_argument("--page", default="home")
    parser.add_argument("--size", default="")
    parser.add_argument("--server", default="")
    parser.add_argument("--token", default="")
    parser.add_argument("--demo-wait", type=float, default=2.5)
    parser.add_argument("--keys", default="")
    parser.add_argument("--open-guid", default="")
    parser.add_argument("--search", default="", help="启动后直接搜索这个关键词")
    parser.add_argument("--autoplay", action="store_true",
                        help="配合 --search：搜到第一个影视结果后直接播放")
    parser.add_argument("--episode", type=int, default=0,
                        help="配合 --search/--autoplay：直接播第 N 集")
    parser.add_argument("--season", type=int, default=0,
                        help="配合 --episode：第 N 季（不填按剧集自带的季）")
    args, qt_args = parser.parse_known_args(argv)

    # 已经有影视TV 在跑：把关键词发过去，自己不开第二个窗口。
    # 语音「播放某某」以前是杀掉重开，用户看到的就是「先退出再进来」。
    if args.search and not args.screenshot and ctl_alive():
        import json as _json
        ok, why = ctl_push(args.search, args.autoplay, args.episode, args.season)
        print("[ctl] push %r -> ok=%s %s" % (args.search, ok, why), flush=True)
        # 启动器要按这一行判断成败，别让它去猜中文日志
        print(_json.dumps({"ok": ok, "reason": why}, ensure_ascii=False), flush=True)
        return (0 if ok else 3), None, None

    if args.screenshot and "QT_QPA_PLATFORM" not in os.environ:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"

    app = SafeApp(qt_args or [sys.argv[0]])
    app.setApplicationName("fn-media-tv")

    size = args.size
    if size:
        w, h = [int(x) for x in size.lower().split("x")]
    else:
        screen = app.primaryScreen()
        geo = screen.geometry() if screen else None
        w, h = (geo.width(), geo.height()) if geo else (1920, 1080)
    T.set_screen(w, h)

    cleanup_stale_mpv()
    cfg = config_mod.Config()
    if args.server:
        cfg.set("server", args.server)
    if args.token:
        cfg.set("token", args.token)
    print("[start] config server=%s token=%s" % (cfg.server, "yes" if cfg.token else "no"), flush=True)
    ctx = AppContext(cfg)
    win = MainWindow(ctx)
    ctx.window = win
    win.setFixedSize(w, h)
    win.resize(w, h)

    if args.screenshot:
        win.show()
        app.processEvents()
        # 切到指定页
        if args.page == "detail" and args.open_guid:
            from core.models import Item
            win.show_page("detail", Item(guid=args.open_guid, type="Movie"), push=False)
        elif args.page and args.page != "home" and args.page in win.pages:
            win.show_page(args.page, None, push=False)
            app.processEvents()
        # 等待数据/图片加载
        deadline = [0]

        keys = [k.strip() for k in args.keys.split(",") if k.strip()]
        key_step = [0]

        def tick():
            deadline[0] += 1
            app.processEvents()
            # 依次注入模拟按键（每 300ms 一个）
            if keys and key_step[0] < len(keys) and deadline[0] % 3 == 0:
                act = keys[key_step[0]]
                key_step[0] += 1
                try:
                    if win.current is not None:
                        win.current.handle_key(act)
                        app.processEvents()
                except Exception:
                    traceback.print_exc()
            if deadline[0] > max(10, int(args.demo_wait * 10)):
                pm = win.grab()
                pm.save(args.screenshot)
                print("saved", args.screenshot, pm.width(), pm.height())
                app.quit()
            else:
                QTimer.singleShot(100, tick)

        QTimer.singleShot(200, tick)
        app.exec()
        return 0, win, ctx

    win.showFullScreen()
    win.setFocus()
    print("[start] window shown %dx%d scale=%.2f" % (w, h, T.scale()), flush=True)
    if args.search:
        # 语音入口：搜索页正常显示（用户能看到搜了什么/几个结果），autoplay
        # 只负责把第一个结果送进详情/播放，不改变搜索页的交互。
        win.show_page("search", None, push=False)
        win.pages["search"].start_external_search(args.search, args.autoplay,
                                                  args.episode, args.season)
    # 常驻控制口：之后语音再说什么，同一窗口换搜索词，不重启进程。
    ctl_timer, ctl_srv = _serve_ctl(win)
    app._fn_media_ctl = (ctl_timer, ctl_srv)      # 防回收
    # 登录检查放到窗口显示之后，避免网络慢时白屏/无窗口
    def _auth():
        ok = ctx.login_if_needed()
        print("[start] auth check done:", ok, flush=True)
        if ok:
            # 首页的首次请求几乎总是早于这次登录检查：token 还没就绪时
            # play/list 会返回空，首页就少掉「继续观看」这一行。登录检查
            # 通过后统一再拉一次，无论这次是现场登录还是复用已有 token。
            QMetaObject.invokeMethod(win, "reload_home",
                                     Qt.ConnectionType.QueuedConnection)
        else:
            # 首页的首次请求早于登录完成，空态会先落成「没有内容」；
            # 登录失败原因补上后让主线程再拉一次，用户才能看到可操作提示。
            QMetaObject.invokeMethod(win, "reload_home",
                                     Qt.ConnectionType.QueuedConnection)
    import threading
    threading.Thread(target=_auth, daemon=True).start()
    rc = app.exec()
    try:
        ctl_srv.close()
    except OSError:
        pass
    try:
        os.unlink(CTL_PATH)
    except OSError:
        pass
    return rc, win, ctx


def main():
    rc, win, ctx = make_app(sys.argv[1:])
    return rc


if __name__ == "__main__":
    sys.exit(main())
