#!/usr/bin/env python3
"""fnos TV 原生飞牛音乐客户端 —— 入口。

运行：
  python3 main.py                      # 全屏启动（电视上）
  python3 main.py --screenshot out.png [--page home] [--size 3840x2160] [--keys down,ok]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
import traceback

_MAIN_T0 = time.monotonic()
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# 电视全屏应用：禁用 Qt 高 DPI 逻辑缩放，按物理像素 1:1 渲染
# （Xft.dpi=144 会让 QScreen 变成 1280x720 逻辑分辨率，1920 布局溢出）。
os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "0")

from PyQt6.QtCore import QEvent, QRect, QTimer, Qt
from PyQt6.QtGui import QColor, QFont, QKeyEvent, QPainter
from PyQt6.QtWidgets import QApplication, QWidget

from core import config as config_mod
from core import voicepush
from core.api import MusicApi, MusicApiError
from core.playback import PlaybackController
from core.provider import MusicProvider
from ui import theme as T
from ui.async_bg import run_bg
from ui.images import ImageStore
from ui.pages.home import HomePage
from ui.widgets_music import ensure_auth

# 2.7.202：音量 OSD 统一实现（/usr/local/bin/tv_volume_osd.py，随包部署；本地源码回退到 app/server）
try:
    from tv_volume_osd import paint_volume_card
except ImportError:
    for _cand in (os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))) + "/server",
                  "/usr/local/bin"):
        if os.path.isfile(os.path.join(_cand, "tv_volume_osd.py")) and _cand not in sys.path:
            sys.path.insert(0, _cand)
    from tv_volume_osd import paint_volume_card

# 2.7.310：飞鼠/触控板统一鼠标点击分发（/usr/local/bin/tv_pointer_click.py）
try:
    from tv_pointer_click import install_pointer_clicks
except ImportError:
    for _cand in (os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))) + "/server",
                  "/usr/local/bin"):
        if os.path.isfile(os.path.join(_cand, "tv_pointer_click.py")) and _cand not in sys.path:
            sys.path.insert(0, _cand)
    from tv_pointer_click import install_pointer_clicks

class SafeApp(QApplication):
    """PyQt6 槽函数异常会直接 abort 进程（电视上表现为闪退回桌面），统一兜住。"""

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
    try:
        import subprocess
        subprocess.run(["pkill", "-f", "/tmp/fn-music-tv-mpv-"], timeout=3,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


class AppContext:
    def __init__(self, config: config_mod.Config):
        self.config = config
        self.api = MusicApi(config.server, config.token)
        self.provider = MusicProvider(self.api)
        # 会话失效（401 / 99999）时自动用本机保存的账号重新登录一次
        self.api.relogin = self.relogin
        self.provider.set_device_id(config.device_id)
        self.images = ImageStore(self.api)
        self.playback = None
        self.window = None
        self.user = None
        self.server = None

    def relogin(self) -> str:
        """用配置里保存的账号密码重新登录，更新 token；失败抛 MusicApiError。"""
        user = self.config.get("username") or ""
        pwd = self.config.get("password") or ""
        if not user or not pwd:
            raise MusicApiError(99999, "no saved credentials", "user/password-login")
        token, _user = self.provider.login(user, pwd, self.config.device_id)
        if token:
            self.api.token = token
            self.config.set("token", token)
        return token

    def login_if_needed(self) -> bool:
        """token 失效时用配置里的账号重新登录；成功返回 True。

        只走 MusicApi 的自动重登入口：token 失效时 me() 会在锁内调用
        relogin()，不会和漫游/首页请求并发再登一次。
        """
        try:
            if self.api.token:
                self.api.me()
                return True
            return bool(self.relogin())
        except MusicApiError as e:
            print("[auth] 登录失败:", e, flush=True)
            return False


class VolumeOsd(QWidget):
    """音量 OSD：遥控器按音量键时在屏幕上方浮出「音量: N%」+ 进度条，1.5 秒后消失。

    原生应用在前台时电视桌面的启动器是隐藏的（它才是平时画音量 OSD 的那层），
    所以音量键必须由应用自己处理并自己画 OSD。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._text = ""
        self._pct = None
        self._muted = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)
        self.hide()

    def flash(self, text, pct=None, muted=False, ms=2500):
        self._text = text
        self._pct = pct
        self._muted = muted
        self._relayout()
        self.show()
        self.raise_()
        self.update()
        self._timer.start(ms)

    def _relayout(self):
        parent = self.parentWidget()
        if parent is None:
            return
        w, h = T.S(420), T.S(150)
        self.setGeometry((parent.width() - w) // 2,
                         (parent.height() - h) // 2, w, h)

    def paintEvent(self, ev):
        # 样式统一由 tv_volume_osd.paint_volume_card 绘制（与启动器/直播/影视TV 一致）
        p = QPainter(self)
        paint_volume_card(p, self.rect(), self._text, self._pct, self._muted)
        p.end()


# 启动纯黑遮罩保留时长：只覆盖窗口刚映射、首帧还没完整呈现的极短空档。
# finish() 会同步重绘所有可见子控件再撤幕，200ms 足够挡住映射黑帧，
# 同时不让用户对着黑幕干等。
SPLASH_MS = 200


class BlackSplash(QWidget):
    """全屏纯黑遮罩（主窗口的子控件）：盖住原生窗口启动/加载的前几秒。

    作为独立顶层窗会被后映射的主窗口压到下面（raise_ 在 cage/Xwayland
    下不可靠）；作为 MainWindow 的子控件就始终在主窗口表面最上层，主窗口
    首次映射的每一帧都带这层黑色，不会露出桌面或半张加载页。加载完成后
    整页重绘再隐藏遮罩。
    """

    def __init__(self, app, parent=None):
        if parent is not None:
            super().__init__(parent)
        else:
            super().__init__(None,
                             Qt.WindowType.FramelessWindowHint
                             | Qt.WindowType.WindowStaysOnTopHint
                             | Qt.WindowType.X11BypassWindowManagerHint
                             | Qt.WindowType.WindowTransparentForInput)
            scr = app.primaryScreen() if app is not None else None
            geo = scr.geometry() if scr else None
            if geo:
                self.setGeometry(geo)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._timer = QTimer(self)
        self._timer.setInterval(150)
        self._timer.timeout.connect(self._tick)

    def _tick(self):
        if not self.isVisible():
            return
        parent = self.parentWidget()
        if parent is not None and self.geometry() != parent.rect():
            self.setGeometry(parent.rect())
        self.raise_()
        self.update()

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#000000"))
        p.end()

    def start(self):
        parent = self.parentWidget()
        if parent is not None:
            self.setGeometry(parent.rect())
        self.show()
        self.raise_()
        self._timer.start()

    def finish(self):
        self._timer.stop()
        parent = self.parentWidget()
        self.hide()
        # 遮罩是覆盖在页面之上的不透明子控件，收起会一次性暴露下面所有
        # 页面子控件。Qt/ Xwayland 把这次 expose 分成多个区域逐个刷到
        # 窗口，4K 抓帧会拍到“只画了左上 1/4 页面其余全黑”的一帧。
        # 在同一个调用栈里同步把所有可见页面整页重绘完再交还事件循环，
        # 保证暴露给合成器的是完整帧。
        if parent is not None:
            try:
                from PyQt6.QtWidgets import QWidget as _QW
                from PyQt6.QtCore import QCoreApplication
                painted = 0
                failed = 0
                for w in parent.findChildren(_QW):
                    if w is self or not w.isVisible():
                        continue
                    try:
                        w.repaint()
                        painted += 1
                    except Exception as exc:  # noqa: BLE001
                        failed += 1
                        print("[splash] 子控件重绘失败 %s: %r"
                              % (type(w).__name__, exc), flush=True)
                parent.repaint()
                QCoreApplication.processEvents()
                print("[splash] 收起遮罩，同步重绘 %d 个子控件（失败 %d，进程启动 %.2fs）"
                      % (painted, failed, time.monotonic() - _MAIN_T0), flush=True)
            except Exception as exc:  # noqa: BLE001
                print("[splash] 同步收幕失败: %r" % (exc,), flush=True)

    def hideEvent(self, ev):
        self._timer.stop()
        super().hideEvent(ev)


class MainWindow(QWidget):
    def __init__(self, ctx: AppContext):
        super().__init__()
        self.ctx = ctx
        self.setWindowTitle("音乐tv")
        self.setStyleSheet("background: #0f1013;")
        self._startup_repaints_armed = False
        self.pages = {}
        self.stack = []
        self.current = None
        self.current_name = ""
        self.current_payload = None
        self.volume_osd = VolumeOsd(self)
        self._last_key_sig = None
        # 启动器在 X root 上抓走了音量键，音乐进程收不到 Key_VolumeUp/Down；
        # 启动器把「音量: N%」写进这个请求文件，这里轮询后画中央 OSD。
        self._launcher_osd_path = os.path.join(
            os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "fnos-tv-osd-music.json")
        self._launcher_osd_seq = 0
        try:
            with open(self._launcher_osd_path, encoding="utf-8") as _fh:
                self._launcher_osd_seq = int(json.load(_fh).get("seq") or 0)
        except (OSError, ValueError, TypeError):
            pass
        self._launcher_osd_timer = QTimer(self)
        self._launcher_osd_timer.setInterval(120)
        self._launcher_osd_timer.timeout.connect(self._poll_launcher_osd)
        self._launcher_osd_timer.start()
        # 根页面「两次返回才退出」：第一次提示，5 秒内再按立即退，5 秒到也退。
        self._exit_armed_until = 0.0
        self._exit_timer = QTimer(self)
        self._exit_timer.setSingleShot(True)
        self._exit_timer.timeout.connect(self.close)
        self._build_pages()
        QTimer.singleShot(1600, self._prewarm_daily)
        self.show_page("home", None, push=False)
        self.install_key_filter()
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFocus()

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#0f1013"))
        p.end()

    def showEvent(self, ev):
        super().showEvent(ev)
        if getattr(self, "_startup_repaints_armed", False):
            return
        self._startup_repaints_armed = True
        # Xwayland/cage(4K30 i915) 下，全屏窗口刚映射时叠加 DRM pageflip
        # 偶发 EBUSY，wlroots 会按局部 damage 往旧交换缓冲上补帧，未覆盖
        # 区域就会露出上一帧（桌面或黑块）。映射后前几秒主动整页重绘几次，
        # 第一帧就把每个交换缓冲刷成完整音乐界面，不再等几十秒 damage
        # 慢慢铺满；同时避开窗口刚映射、Qt 还在分块首次绘制的过渡态。
        for ms in (0, 120, 300, 600, 1000, 1500, 2200, 2800, 3400, 3900):
            QTimer.singleShot(ms, self._force_full_repaint)

    def _poll_launcher_osd(self):
        """接收启动器转来的音量提示（音量键被启动器全局抓取）。"""
        try:
            with open(self._launcher_osd_path, encoding="utf-8") as fh:
                data = json.load(fh)
            seq = int(data.get("seq") or 0)
        except (OSError, ValueError, TypeError):
            return
        if seq == self._launcher_osd_seq:
            return
        self._launcher_osd_seq = seq
        text = str(data.get("text") or "").strip()
        if not text:
            return
        try:
            ms = int(data.get("ms") or 2000)
        except (ValueError, TypeError):
            ms = 2000
        pct = data.get("pct")
        try:
            pct = None if pct is None else max(0, min(100, int(pct)))
        except (ValueError, TypeError):
            pct = None
        muted = bool(data.get("muted"))
        print("[music] osd %s pct=%s muted=%s" % (text, pct, muted), flush=True)
        self.volume_osd.flash(text, pct, muted=muted, ms=ms)

    def _force_full_repaint(self):
        if not self.isVisible():
            return
        self.update(self.rect())
        page = getattr(self, "current", None)
        if page is not None and page.isVisible():
            page.update()

    # ---------- 页面 ----------
    # ---------- 每日推荐预热 ----------
    def _prewarm_daily(self):
        picker = getattr(self.ctx.provider, "daily", None)
        if picker is None:
            return
        picker.prewarm()
        self._daily_ticks = 0
        QTimer.singleShot(2000, self._poll_daily)

    def _poll_daily(self):
        picker = getattr(self.ctx.provider, "daily", None)
        if picker is None or not picker.prewarm_done():
            self._daily_ticks = getattr(self, "_daily_ticks", 0) + 1
            if self._daily_ticks <= 30:
                QTimer.singleShot(2000, self._poll_daily)
            return
        home = getattr(self, "home", None)
        if home is not None and home.isVisible():
            home.reload()

    def _build_pages(self):
        # 启动时只构建首页，其它页面首次导航到再创建（连同页面模块延迟导入），
        # 避免启动阶段在主线程里把 9 个页面的控件树全部建一遍。
        self.pages = {}
        self.home = self._ensure_page("home")

    def _make_page(self, name):
        if name == "home":
            from ui.pages.home import HomePage as cls
        elif name == "me":
            from ui.pages.me import MePage as cls
        elif name == "list":
            from ui.pages.list import ListPage as cls
        elif name == "artist":
            from ui.pages.artist import ArtistPage as cls
        elif name == "album":
            from ui.pages.album import AlbumPage as cls
        elif name == "player":
            from ui.pages.player import PlayerPage as cls
        elif name == "settings":
            from ui.pages.settings import SettingsPage as cls
        elif name == "eq":
            from ui.pages.eq import EqPage as cls
        elif name == "login":
            from ui.pages.login import LoginPage as cls
        else:
            return None
        page = cls(self.ctx, self)
        page.hide()
        page.navigate.connect(self._on_navigate)
        page.request_exit.connect(self._on_exit_request)
        return page

    def _ensure_page(self, name):
        page = self.pages.get(name)
        if page is not None:
            return page
        page = self._make_page(name)
        if page is None:
            return None
        self.pages[name] = page
        if name == "home":
            self.home = page
        return page

    def show_page(self, name: str, payload=None, push=True):
        page = self._ensure_page(name)
        if page is None:
            return
        if self.current is page:
            page.activate(payload)
            return
        if self.current is not None:
            self.current.deactivate()
            self.current.hide()
        if push:
            if self.stack and self.stack[-1][0] == name:
                # 返回上一页（如 设置 -> 音效自定义 -> 设置）：拿掉旧栈项，别再压一遍
                self.stack.pop()
            else:
                self.stack.append((self.current_name, self.current_payload))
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
        while self.stack:
            name, payload = self.stack.pop()
            if name and name in self.pages:
                self.show_page(name, payload, push=False)
                return
        self.show_page("home", None, push=False)

    def _on_navigate(self, action: str, payload):
        if action == "back":
            self.go_back()
            return
        if action and self._ensure_page(action) is not None:
            self.show_page(action, payload, push=True)
            return

    def _on_exit_request(self):
        """根页面按返回：两次退出，第一次只提示。

        单按就 close() 在电视上很容易被误触成「应用不见了」；只提示不超时退，
        又会留下「提示没了但退不出去」的中间态。所以 5 秒内再按立即退，5 秒到
        没人再按也退 —— 提示过就一定有出口。
        """
        now = time.monotonic()
        if now < self._exit_armed_until:
            self._exit_armed_until = 0.0
            self._exit_timer.stop()
            self.close()
            return
        self._exit_armed_until = now + 5.0
        self.volume_osd.flash("再按一次返回首页", None, False, 2300)
        self._exit_timer.start(5000)

    # ---------- 按键 ----------
    def install_key_filter(self):
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

    def _dispatch_key(self, action: str, ev: QKeyEvent):
        """按键统一分发；同一物理按键事件偶尔会被 Qt 投递两次，用 (action, 时间戳) 去重。"""
        sig = (action, int(ev.timestamp()))
        if sig == getattr(self, "_last_key_sig", None):
            return
        self._last_key_sig = sig
        if action in ("volume_up", "volume_down", "mute"):
            self.handle_volume(action)
        elif self.current is not None:
            self.current.handle_key(action)

    def eventFilter(self, obj, ev):
        try:
            if ev.type() == QEvent.Type.KeyPress and self.isActiveWindow():
                action = key_to_action(ev)
                if action is not None:
                    self._dispatch_key(action, ev)
                    return True
                log_unknown_key(ev)
        except Exception:
            traceback.print_exc()
        return super().eventFilter(obj, ev)

    def keyPressEvent(self, ev: QKeyEvent):
        action = key_to_action(ev)
        if action is None:
            log_unknown_key(ev)
            super().keyPressEvent(ev)
            return
        self._dispatch_key(action, ev)
        ev.accept()

    # ---------- 音量（pactl，和电视桌面同一套约定） ----------
    @staticmethod
    def _pactl(*args):
        try:
            env = dict(os.environ)
            env["LC_ALL"] = "C"   # 输出固定英文，避免中文 locale 下 "Mute: 是" 解析不到
            return subprocess.run(["pactl"] + list(args), capture_output=True, text=True,
                                  timeout=4, env=env)
        except (OSError, subprocess.SubprocessError):
            return None

    def _volume_pct(self):
        r = self._pactl("get-sink-volume", "@DEFAULT_SINK@")
        if r is not None and r.returncode == 0:
            m = re.search(r"(\d+)%", r.stdout)
            if m:
                return int(m.group(1))
        return None

    def _save_volume(self, level):
        """把音量写进 XDG_RUNTIME_DIR/fnos-tv-volume，退出后电视桌面启动器会恢复它。"""
        try:
            path = os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "fnos-tv-volume")
            with open(path, "w") as fh:
                fh.write(str(int(level)))
        except (OSError, ValueError):
            pass

    def handle_volume(self, action: str):
        try:
            if action == "mute":
                self._pactl("set-sink-mute", "@DEFAULT_SINK@", "toggle")
                r = self._pactl("get-sink-mute", "@DEFAULT_SINK@")
                muted = bool(r is not None and "yes" in (r.stdout or ""))
                pct = self._volume_pct()
                self.volume_osd.flash("静音" if muted else ("音量: %d%%" % (pct or 0)),
                                      pct, muted=muted)
                return
            # 先读当前音量，按绝对百分比加减并夹在 0~100（避免 PulseAudio 过载到 >100%）
            cur = self._volume_pct()
            if cur is not None:
                new_pct = max(0, min(100, cur + (5 if action == "volume_up" else -5)))
                r = self._pactl("set-sink-volume", "@DEFAULT_SINK@", "%d%%" % new_pct)
            else:
                r = self._pactl("set-sink-volume", "@DEFAULT_SINK@",
                                "+5%" if action == "volume_up" else "-5%")
            pct = self._volume_pct()
            if (r is None or r.returncode != 0) and pct is None:
                # pactl 不可用时的兜底：直接调 mpv 自己的音量（至少应用内有声）
                pb = getattr(self.ctx, "playback", None)
                if pb is not None:
                    cur = int(pb.mpv.get_prop("volume", 100) or 100)
                    nv = max(0, min(130, cur + (10 if action == "volume_up" else -10)))
                    pb.mpv.set_volume(nv)
                    self.volume_osd.flash("音量: %d%%" % nv, nv)
                return
            print("[volume] action=%s cur=%s rc=%s err=%s pct=%s" % (
                action, cur, getattr(r, "returncode", None),
                ((getattr(r, "stderr", "") or "").strip())[:100], pct), flush=True)
            if pct is not None:
                self._save_volume(pct)
            self.volume_osd.flash("音量: %d%%" % (pct or 0), pct)
        except Exception:
            traceback.print_exc()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        try:
            self.volume_osd._relayout()
        except Exception:
            pass
        for page in self.pages.values():
            page.setGeometry(self.rect())
            if hasattr(page, "on_screen_resized"):
                page.on_screen_resized()

    def closeEvent(self, ev):
        try:
            self.ctx.playback.cleanup()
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
    # 返回：遥控器「返回」键在不同遥控器上是 Escape 或 XF86Back（Qt 映射为 Key_Back），
    # 电视桌面启动器也是这么收的（ESC_KEYS = Escape + Back），这里保持一致并多兜两个。
    Qt.Key.Key_Escape: "back",
    Qt.Key.Key_Back: "back",
    Qt.Key.Key_Backspace: "back",
    Qt.Key.Key_Cancel: "back",
    # 菜单：不同遥控器的「三条横线」键 keysym 不一样，全部收进来
    Qt.Key.Key_Menu: "menu",
    Qt.Key.Key_MenuKB: "menu",
    Qt.Key.Key_MenuPB: "menu",
    Qt.Key.Key_Tools: "menu",
    Qt.Key.Key_TopMenu: "menu",
    # 音量键：原生应用在前台时启动器是隐藏的，收不到音量键，必须应用自己处理
    Qt.Key.Key_VolumeUp: "volume_up",
    Qt.Key.Key_VolumeDown: "volume_down",
    Qt.Key.Key_VolumeMute: "mute",
    Qt.Key.Key_MediaPlay: "play_pause",
    Qt.Key.Key_MediaPause: "play_pause",
    Qt.Key.Key_MediaTogglePlayPause: "play_pause",
    Qt.Key.Key_MediaNext: "next",
    Qt.Key.Key_MediaPrevious: "prev",
    Qt.Key.Key_MediaStop: "stop",
}

# X11 keysym 兜底（Qt 没映射到我们认识的 Qt::Key 时，用 nativeVirtualKey 再判一次）
# 参考 /usr/include/X11/keysymdef.h
_KEYSYM_MAP = {
    0xFF1B: "back",        # Escape
    0xFF08: "back",        # BackSpace
    0x1008FF26: "back",    # XF86Back（绝大多数电视/投影遥控器「返回」）
    0x1008FF27: "right",   # XF86Forward（当右移用）
    0xFF67: "menu",        # Menu
    0x1008FF35: "menu",    # XF86MenuKB
    0x1008FF36: "menu",    # XF86MenuPB
    0x1008FF14: "play_pause",  # XF86AudioPlay
    0x1008FF31: "play_pause",  # XF86AudioPause
    0x1008FF16: "prev",    # XF86AudioPrev
    0x1008FF17: "next",    # XF86AudioNext
    0x1008FF15: "stop",    # XF86AudioStop
    0x1008FF13: "volume_up",    # XF86AudioRaiseVolume
    0x1008FF11: "volume_down",  # XF86AudioLowerVolume
    0x1008FF12: "mute",         # XF86AudioMute
}


def key_to_action(ev: QKeyEvent):
    action = _KEYMAP.get(ev.key(), None)
    if action is not None:
        return action
    try:
        return _KEYSYM_MAP.get(int(ev.nativeVirtualKey()))
    except Exception:
        return None


def log_unknown_key(ev: QKeyEvent):
    """把没映射上的按键写进日志，方便排查「遥控器某个键没反应」。"""
    try:
        print("[key] 未映射: qt_key=%s nvk=%#x text=%r" % (ev.key(), ev.nativeVirtualKey(), ev.text()),
              flush=True)
    except Exception:
        pass


def start_voice_ctl(app, win, ctx):
    """让本应用接「再放一首」（详见 core/voicepush.py）。

    以前只有 fnos-desktop 语音入口起的那个进程监听这条 socket，从桌面磁贴点
    进来的本应用不监听，于是「先手动进音乐、再说播放某某」会走「杀掉再起」的
    老路，用户看到音乐软件先退出再重进。现在本应用也监听同一路径，谁在跑谁接管。
    """
    def apply_track(track):
        try:
            ctx.playback.set_queue([track], 0, None)
            win.show_page("player", track, push=False)
        except Exception:
            traceback.print_exc()

    try:
        timer, srv = voicepush.serve(apply_track, ctx.provider)
    except OSError as exc:
        # 同一条路径只能有一个监听者（语音入口起的进程已在跑时走到这里）
        print("[ctl] 已有实例在监听，本实例跳过：%r" % (exc,), flush=True)
        return None
    app._fn_music_ctl = (timer, srv)          # 防回收，否则切一次歌就哑了
    print("[ctl] 语音推送已就绪 %s" % voicepush.CTL_PATH, flush=True)
    return timer, srv


def make_app(argv):
    parser = argparse.ArgumentParser()
    parser.add_argument("--screenshot", default="")
    parser.add_argument("--page", default="home")
    parser.add_argument("--size", default="")
    parser.add_argument("--server", default="")
    parser.add_argument("--token", default="")
    parser.add_argument("--user", default="")
    parser.add_argument("--password", default="")
    parser.add_argument("--keys", default="")
    parser.add_argument("--demo-wait", type=float, default=3.0)
    parser.add_argument("--payload", default="")
    parser.add_argument("--play-first", action="store_true", help="截图前先播放全部歌曲第一首（自检播放页用）")
    parser.add_argument("--play-guid", default="", help="截图前播放指定曲目 guid")
    args, qt_args = parser.parse_known_args(argv)

    if args.screenshot and "QT_QPA_PLATFORM" not in os.environ:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"

    app = SafeApp(qt_args or [sys.argv[0]])
    app.setApplicationName("fn-music-tv")
    install_pointer_clicks(app)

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
    if args.user:
        cfg.set("username", args.user)
    if args.password:
        cfg.set("password", args.password)
    print("[start] server=%s token=%s" % (cfg.server, "yes" if cfg.token else "no"), flush=True)
    ctx = AppContext(cfg)
    ctx.playback = PlaybackController(ctx)
    win = MainWindow(ctx)
    ctx.window = win
    win.setFixedSize(w, h)
    win.resize(w, h)

    splash = None if args.screenshot else BlackSplash(app, win)
    if splash is not None:
        splash.start()

    if args.screenshot:
        win.show()
        app.processEvents()
        if args.play_first or args.play_guid:
            def _demo_play():
                try:
                    if args.play_guid:
                        from core.models import Track
                        track = ctx.provider.prepare(Track(guid=args.play_guid, title="")).track
                    else:
                        tracks = ctx.provider.all_tracks(1, 1).items
                        if not tracks:
                            return
                        track = tracks[0]
                    ctx.playback.set_queue([track], 0, None)
                    print("[demo] play", track.title, flush=True)
                except Exception as e:
                    print("[demo] play failed:", e, flush=True)
            threading.Thread(target=_demo_play, daemon=True).start()
        if args.page and args.page != "home" and args.page in win.pages:
            payload = args.payload or None
            if isinstance(payload, str) and payload.strip().startswith("{"):
                import json as _json
                try:
                    payload = _json.loads(payload)
                except ValueError:
                    payload = None
            win.show_page(args.page, payload, push=False)
            app.processEvents()
        keys = [k.strip() for k in args.keys.split(",") if k.strip()]
        state = {"tick": 0, "key": 0}

        def tick():
            state["tick"] += 1
            app.processEvents()
            if keys and state["key"] < len(keys) and state["tick"] % 3 == 0:
                act = keys[state["key"]]
                state["key"] += 1
                try:
                    if act in ("volume_up", "volume_down", "mute"):
                        win.handle_volume(act)
                    elif win.current is not None:
                        win.current.handle_key(act)
                    app.processEvents()
                except Exception:
                    traceback.print_exc()
            if state["tick"] > max(10, int(args.demo_wait * 10)):
                pm = win.grab()
                pm.save(args.screenshot)
                print("saved", args.screenshot, pm.width(), pm.height())
                app.quit()
            else:
                QTimer.singleShot(100, tick)

        QTimer.singleShot(300, tick)
        app.exec()
        return 0, win, ctx

    win.showFullScreen()
    if splash is not None:
        splash.start()
        QTimer.singleShot(SPLASH_MS, splash.finish)
    win.setFocus()
    print("[start] window shown %dx%d scale=%.2f (进程启动 %.2fs)"
          % (w, h, T.scale(), time.monotonic() - _MAIN_T0), flush=True)

    def _on_auth(result):
        ok = bool(result)
        print("[start] auth check:", ok, flush=True)
        if not ok:
            # 没有可用会话（首次使用 / token 失效且自动登录失败）-> 进登录页
            win.show_page("login", None, push=False)

    def _on_auth_err(err):
        print("[start] auth check error:", err, flush=True)
        win.show_page("login", None, push=False)

    # 首页后台线程已经在做 ensure_auth；这里也走同一个锁，避免启动时并发发两次 me()。
    run_bg(lambda: ensure_auth(ctx), _on_auth, _on_auth_err)

    def _start_ctl_later():
        try:
            start_voice_ctl(app, win, ctx)
        except Exception:
            traceback.print_exc()

    # 语音控制口（含曲库索引加载）等首帧事件循环起来后再启动，不挡窗口首绘；
    # 80ms 后仍在遮罩期内完成，不影响语音点歌接管。
    QTimer.singleShot(80, _start_ctl_later)
    rc = app.exec()
    ctl = getattr(app, "_fn_music_ctl", None)
    if ctl is not None:
        voicepush.close(ctl[1])
    return rc, win, ctx


def main():
    rc, win, ctx = make_app(sys.argv[1:])
    return rc


if __name__ == "__main__":
    sys.exit(main())
