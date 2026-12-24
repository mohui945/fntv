#!/usr/bin/env python3
"""fnos TV 启动器：飞牛 fnOS 的电视桌面入口。

设计目标（为什么是这个形态，而不是现成电视桌面）：
- fnOS 的影视(/v/)、相册(/p/)、音乐(/music/)都是 Web 应用，挂在 fnOS 自带
  nginx(5667 网关)后面，实测不依赖飞牛桌面外壳即可打开，响应头也没有
  X-Frame-Options 之类的拦截。所以"电视桌面"本质上是一个**遥控器友好的
  启动器**：全屏卡片主页 + 方向键焦点导航 + 进入应用时用同一个浏览器
  内核全屏打开对应 URL。
- 内核用 QtWebEngine（Debian 12 源 python3-pyqt6.qtwebengine）：一个进程
  同时负责主页与所有 Web 应用，Cookie 持久化在用户目录，登录一次全部可用。
- 会话链：lightdm → /usr/share/xsessions/fnos-tv.desktop → 本启动器。
  不用窗口管理器：kiosk 全屏自绘，less 一层出问题的组件；声音由
  .xsessionrc 拉起的 pulseaudio 提供，登录后此处再跑一次音频修正助手。

键盘/遥控映射（1.6.0 重写：单一入口 + 分层语义）：
  方向键      主页移动焦点 / 列表页移动网格焦点 / 应用内交给 Chromium（原生滚动）
  Enter/OK    主页打开卡片；应用内唤出虚拟键盘
  Esc/Back    逐层后退：键盘 → 应用 → 列表 → 主页
  Alt+Left    应用内网页后退
  F11         全屏切换（调试用）
  Up(键盘顶行)/Esc  收起虚拟键盘

为什么只有一个入口（历史教训，别改回去）：
  1.5.x 同时存在 QShortcut（窗口级）、MainWindow.keyPressEvent、
  QApplication 事件过滤器、虚拟键盘 keyPressEvent 四套路由。真机实测：
  QShortcut 在快捷键分发阶段就把 Esc/F11 吃掉，事件过滤器永远收不到，
  于是「键盘开着按 Esc」走成「回主页」，键盘留在屏幕上关不掉。
  现在全部收进 route_key() 一个纯函数，事件过滤器只做分发。

已知限制（如实告知，不装懂）：
- Debian 的 WebEngine 无 Widevine DRM，第三方 DRM 视频源会黑屏；
  飞牛影视自己的转码直链可以播。
- 影视/相册应用内部是鼠标导向 UI，方向键交给 Chromium 做原生滚动；
  焦点级深度适配（注入 JS 移动焦点）只覆盖登录表单的输入框。
"""

import ctypes
import glob
import json
import math
import os
import queue
import re
import secrets
import signal
import shlex
from urllib.parse import urlsplit
import socket
import subprocess
import shutil
import sys
import urllib.request
from urllib.parse import quote
from enum import Enum

# QtWebEngine 必须在 QApplication 之前初始化（Qt6 widgets 同样要求）。
# 调试端口**默认不开**：CDP 没有任何鉴权，本机任何账号连上就能读全部会话
# cookie、导航任意页面、在页面里执行 JS（审计 v2 F-14）。要抓页面状态时
# `FNOS_TV_DEBUG_CDP=1 fnos-tv-launcher` 手工开，排查完别常驻。
#
# 审计 FNTV-08（2026-12-10）：默认安全这件事以前只写在注释里，开着的时候
# 一个字都不打日志 —— 排障完忘了删环境变量，电视就一直挂着一条能接管会话
# 的调试口。现在三条：① 显式绑回环；② 只接受回环 Origin（挡浏览器里的
# 跨站方问 CDP）；③ 启动时把这件事嚷嚷出来。
_DEBUG_CDP = (os.environ.get("FNOS_TV_DEBUG_CDP") or "").strip().lower() in (
    "1", "true", "yes", "on")
_CDP_FLAGS = (
    " --remote-debugging-port=9333 --remote-debugging-address=127.0.0.1"
    " --remote-allow-origins=http://127.0.0.1:9333,http://localhost:9333"
    if _DEBUG_CDP else "")
os.environ.setdefault(
    "QTWEBENGINE_CHROMIUM_FLAGS",
    # 视频硬解：Vega 核显走 VAAPI；渲染异常时 tv_apps.json 里 "hwaccel": false
    # 会追加 --disable-gpu 兜底。
    "--enable-features=VaapiVideoDecoder --ignore-gpu-blocklist" + _CDP_FLAGS)
if _DEBUG_CDP:
    print("[tv] !!! FNOS_TV_DEBUG_CDP=1：9333 上开了 CDP 调试口（无鉴权），"
          "本机任何账号都能接管电视会话；排查完请删掉这个环境变量并重启桌面",
          flush=True)

import threading
import time
import sys as _sys
_REPO_LIB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib")
for _cand in ("/usr/local/bin", "/usr/lib/fntv/python", _REPO_LIB):
    if os.path.isdir(os.path.join(_cand, "fntv_contracts")):
        if _cand not in _sys.path:
            _sys.path.insert(0, _cand)
        break
else:
    raise SystemExit("fntv_contracts 缺失：安装不完整（启动器无法确定端口与路径）")
from fntv_contracts import api as C_API, apps as C_APPS, nav as C_NAV, paths as C_PATHS, ports as C_PORTS, state as C_STATE
import tempfile

from PyQt6.QtCore import (QByteArray, QCoreApplication, QDateTime, QEvent, QObject,
                             QProcess, QRect, QRectF, QSize, QTimer, QUrl, Qt,
                             pyqtSignal)
from PyQt6.QtNetwork import (QHostAddress, QLocalServer, QNetworkCookie,
                             QTcpServer)
from PyQt6.QtGui import (QColor, QFont, QFontMetrics, QIcon, QImage, QLinearGradient,
                         QPainter, QPainterPath, QPalette, QPen, QPixmap, QRegion)
from PyQt6.QtWidgets import (QApplication, QFrame, QGridLayout, QHBoxLayout, QLabel,
                             QMainWindow, QPushButton, QStackedWidget, QToolButton,
                             QVBoxLayout, QWidget)
from PyQt6.QtWebEngineCore import (QWebEnginePage, QWebEngineProfile, QWebEngineScript,
                                   QWebEngineSettings)
from PyQt6.QtWebEngineWidgets import QWebEngineView

import native_player  # 原生播放接管（H.265 → mpv）
try:
    import tv_remote_keys  # 遥控器语音键：X 层收不到，直接读 /dev/input
except Exception as _rk_exc:          # 模块没部署时只是没有语音键，不影响桌面
    tv_remote_keys = None
    print("[tv] 遥控器语音键模块未加载：%r" % (_rk_exc,), flush=True)
try:
    import fnos_tv_voice_intent as voice_intent
except Exception:                     # 模块没部署时语音只影响听写，不影响启动
    voice_intent = None
# 本地曲库索引：音乐场景下用户只念歌名时，先确认它真是曲库里的歌，
# 确认命中直接走点歌；不是歌名（闲聊/提问）仍交给 AI。
try:
    import fnos_tv_music_lookup as music_lookup
except Exception:                     # 缺模块只是少这条快捷路径，不影响启动
    music_lookup = None
# 语音能力声明：谁声明了 search/keywords，语音就按声明路由（不认识具体应用名）。
# 没部署这个模块时，退回老的三品类写死路由，桌面照样能用。
try:
    import fnos_tv_voice_registry as voice_registry
except Exception as _vr_exc:
    voice_registry = None
    print("[tv] 语音能力声明模块未加载：%r（退回内置路由）" % (_vr_exc,), flush=True)

# 插件：清单 schema / 进程宿主 / 磁贴渲染，三个模块一起部署到启动器同目录。
# 缺任何一个都只是「插件功能没有」，桌面照常起（这是 2.3.0 立下的规矩：
# 扩展能力不许成为启动依赖）。
try:
    import fnos_tv_plugin as plugin_registry
    import fnos_tv_plugin_host as plugin_host_mod
    import fnos_tv_tile as plugin_tile_mod
    import fnos_tv_pet as plugin_pet_mod
except Exception as _pl_exc:          # noqa: BLE001
    plugin_registry = None
    plugin_host_mod = None
    plugin_tile_mod = None
    plugin_pet_mod = None
    print("[tv] 插件模块未加载：%r（插件磁贴不显示，其余正常）" % (_pl_exc,),
          flush=True)

# 骨骼宠物引擎：新东西，单独兜住——它坏掉只该「退回帧版宠物」，
# 不能连累上面那组插件模块（否则一次 import 失败整桌磁贴消失）。
try:
    import fnos_tv_pet_rig as pet_rig_mod
except Exception as _rig_exc:      # noqa: BLE001
    pet_rig_mod = None
    print("[tv] 骨骼宠物引擎未加载：%r（退回帧版宠物）" % (_rig_exc,), flush=True)

# 复合指令拆分 / 「打开收藏」升「打开并播收藏」这类文本判断，纯函数放独立
# 模块。不能在这里 import：启动器实际跑在 /usr/local/bin，那个目录里没有
# voice_route.py（2.5.27 真机就是 ModuleNotFoundError，拆分形同没装）。
voice_route = None
_VOICE_ROUTE_TRIED = False

VOICE_SCRIPT = "/usr/local/bin/fnos-tv-voice-input.py"
# 常驻唤醒词监听：自己开麦克风、自己判断有没有「你好飞牛」，命中后通过
# VOICE_TRIGGER_SOCKET 发 "start wake"，走的就是按语音键那条链路。
def _rotate_quiet(path, limit=2 * 1024 * 1024, keep=1):
    """按大小轮转启动器自己的日志（FNTV-12）：以前 setStandardOutputFile
    用 Append 打开，没有任何上限。失败一律吞掉，日志滚不了不能影响开机。"""
    try:
        if os.path.getsize(path) < limit:
            return
    except OSError:
        return
    try:
        for i in range(keep, 0, -1):
            src = path if i == 1 else "%s.%d" % (path, i - 1)
            dst = "%s.%d" % (path, i)
            if os.path.exists(src):
                if os.path.exists(dst):
                    os.unlink(dst)
                os.replace(src, dst)
    except OSError:
        pass


WAKE_SCRIPT = "/usr/local/bin/fnos-tv-wake-word.py"
WAKE_LOG = "/tmp/fnos-tv-wake.out"
# 识别服务单元的标准输出（它自己另外写 /tmp/fnos-tv-asr-<uid>.log）。
ASR_OUT_LOG = "/tmp/fnos-tv-asr.out"
# 常驻识别服务：语音键每次都要新起识别进程，Vosk 模型（66MB）每次加载约
# 0.8 秒，短句识别一半时间耗在这。服务在会话里只加载一次，语音输入把 wav
# 路径发过去拿文字；服务没起来时 voice_input.py 会自动回退本地加载。
ASR_SERVER = "/usr/local/bin/fnos-tv-asr-server.py"
ASR_SOCKET = "/tmp/fnos-tv-asr-%d.sock" % os.getuid()
ASR_PROTOCOL = 5            # 和 voice_asr_server.py 的 PROTOCOL 对齐（5 = SenseVoice 指令 + Vosk 仅唤醒/排障）
# 常驻子服务（唤醒词 / 识别服务 / 本地后端 / 遥控代理）的重启与退避
# 2.7.83 起不在启动器里算了：它们都是 systemd 用户单元（fntv-voice@wake、
# fntv-voice@asr、fntv-side@<name>、fntv-remote），
#   Restart=on-failure / RestartSec 由 systemd 保证，连续崩溃还有
#   StartLimitBurst 兜底（见 app/packaging/fntv-voice@.service）。
# 以前这里是 QProcess + 自建退避 + 熔断 + 重复实例检查四套逻辑，正是
# 「在错误的抽象层重造进程编排」——PID 1 已经做过的事，又做了一遍。
# 唤醒后那次录音：无人声 3 秒收尾（面板里「停顿结束」对唤醒同样生效，
# 这里是唤醒默认，语音键仍按面板值 1.2 秒）
WAKE_SILENCE_MS = 3000
# 语音问答：识别出来的问题交给面板（面板再走用户填的外部接口，见 ai_bridge.py）。
# 单独进程跑，几秒的等待不能压在 Qt 主线程上。
VOICE_AI_SCRIPT = "/usr/local/bin/fnos-tv-voice-ai.py"
VOICE_MUSIC_SCRIPT = "/usr/local/bin/fnos-tv-voice-music.py"
# 声明式落地调用器：把一条 JSON 推给应用的 socket / HTTP，回一行 JSON。
# 单独进程跑，应用搜一次要几秒到二十几秒，压主线程遥控器就卡住了。
VOICE_CALL_SCRIPT = "/usr/local/bin/fnos-tv-voice-call"
# 已经在放歌的那个音乐进程监听的 socket（和 music_voice.CTL_PATH 一致）。
MUSIC_CTL_PATH = "/tmp/fnos-tv-music-%d.sock" % os.getuid()
# 已经在跑的影视TV 监听的 socket（和 media-tv/main.py 的 CTL_PATH 一致）。
MEDIA_CTL_PATH = "/tmp/fnos-tv-mediatv-%d.sock" % os.getuid()
# 必须带 /tmp 前缀：QLocalServer 对裸名字走 abstract namespace，`voice_trigger.py`
# 和手机链路都是按文件路径连的，两边对不上就一直连不上（老问题）
VOICE_TRIGGER_SOCKET = "/tmp/fnos-tv-voice-%d" % os.getuid()
VOICE_APP = {"name": "语音助手", "type": "voice", "icon": ""}
# 手机遥控器的控制口。和 VOICE_TRIGGER_SOCKET 分开：那个只认纯文本 "start"
# （原生应用 F8 在用），且只触发语音；这里要能开应用/回首页/调音量，必须是
# 带应答的 JSON 协议，不能共用一个连接。
CTL_SOCKET = "fnos-tv-ctl-%d" % os.getuid()
# 宠物气泡说完后再挂多久（毫秒）：立刻收掉会让人来不及看最后一句
BUBBLE_LINGER_MS = 2200


class _NoVolume:
    """tv_volume 缺失时的替身。

    为什么不用裸 `import tv_volume`：这个模块是**新的独立文件**，
    升级时若 panel 的部署那一步失败（权限/磁盘/被 lock），裸 import 会让
    启动器**根本起不来** —— 为了一个音量键把整个电视桌面搞没，代价不对等。
    这里退化成「音量不可用」，OSD 会明说，日志会留痕，桌面照常能用。
    """

    STEP = 5

    def available(self):
        return False

    def pct(self):
        return None

    def set_pct(self, _value):
        return False

    def muted(self):
        return None

    def toggle_mute(self):
        return None

    def step(self, _delta):
        return None

    def persist_path(self):
        return ""

    def saved(self):
        return None

    def save(self, _value):
        return False

    def restore(self):
        return None

    class Hotkeys:
        """抓键替身：抓不到，各进程兜底继续生效。"""

        def __init__(self, *_a, **_kw):
            pass

        @property
        def grabbed(self):
            return False

        def grab(self):
            return False

        def release(self):
            pass

        def close(self):
            pass

        def keycodes(self):
            return {}

        def poll(self):
            return []


try:
    import tv_volume       # 系统音量 + 会话级音量键抓取（唯一实现，别处不许再写 pactl）
except Exception as _tv_exc:                    # noqa: BLE001 —— 缺文件不该拖垮桌面
    tv_volume = _NoVolume()
    print("[tv] 音量模块不可用（%r），音量键退回各进程自行处理" % (_tv_exc,),
          flush=True)
try:
    from tv_volume_osd import VolumeCard as _VolumeCard
except Exception as _vosd_exc:                  # noqa: BLE001 —— 旧包缺文件时退回旧 ElevatedOsd
    _VolumeCard = None
    print("[tv] 音量 OSD 统一模块不可用（%r），退回内置提示" % (_vosd_exc,), flush=True)

# 兜底扫描：JS 的 error 事件有竞态（autoplay 的错误可能早于注入、或在子 frame），
# 所以再加一个定时扫描，直接看每个 <video> 的错误码，命中就交给原生播放。
NATIVE_SCAN_JS = r"""
(function(){
  var out = [];
  try {
    var vs = document.querySelectorAll('video');
    for (var i = 0; i < vs.length; i++) {
      var v = vs[i];
      var src = v.currentSrc || v.src || '';
      if (!/^https?:/i.test(src)) continue;
      out.push({s: src.slice(0, 400), e: (v.error ? v.error.code : 0),
                r: v.readyState, p: v.paused, t: Math.floor(v.currentTime || 0),
                w: v.videoWidth || 0, h: v.videoHeight || 0});
    }
  } catch (e) {}
  return JSON.stringify(out);
})()
"""

# 路径。FNOS_TV_CONF 供自动化测试指向临时清单（正常运行时不存在该变量）。
TV_CONF = os.environ.get("FNOS_TV_CONF") or "/var/apps/fnos-desktop/etc/tv_apps.json"
TV_ASSETS = os.environ.get("FNOS_TV_ASSETS") or "/usr/local/share/fnos-tv/assets"
AUDIO_FIX = "/usr/local/bin/fnos-desktop-audio-fix.sh"
MANIFEST_CANDIDATES = (
    # 同目录/仓库内的 manifest 优先：开发环境本机可能残留旧版
    # /var/apps/fnos-desktop/manifest，先读它会拿到过期版本号。
    # 真机部署在 /usr/local/bin，../.. 下没有 manifest，自然回退到 /var/apps。
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "manifest"),
    "/var/apps/fnos-desktop/manifest",
)
TEST_STATE_PORT = int(os.environ.get("FNOS_TV_TEST_PORT") or 9334)
IS_TEST = os.environ.get("FNOS_TV_TEST") == "1"
IS_DEBUG = IS_TEST or os.environ.get("FNOS_TV_DEBUG") == "1"


def _version():
    """版本号只有 manifest 一个来源，代码里不再写常量（曾与包版本脱节）。"""
    for path in MANIFEST_CANDIDATES:
        try:
            with open(path, encoding="utf-8") as fh:
                for line in fh:
                    # 应用中心的 manifest 是「version                    = 1.5.41」
                    # 这种对齐格式，仓库里的是「version=1.5.41」；两种都要认。
                    m = re.match(r"\s*version\s*=\s*(\S+)", line)
                    if m:
                        return m.group(1)
        except OSError:
            continue
    return "unknown"


VERSION = _version()

# 强制宽屏：TV 桌面就是给电视用的，遇到 4:3/5:4 显示器时切到最常见的
# 720p 而不是按 4:3 拉伸——宁可上下留边也不变形。
WIDESCREEN_MIN = (1280, 720)
WIDESCREEN_MODES = ["1920x1080", "1600x900", "1280x720"]

# 内置应用清单。URL 里的 {nas} 会被替换成 nas_url（见 detect_nas_url）。
# icon 为 tv-assets 下的文件名（来自飞牛桌面 /usr/trim/www/static/app/icons，
# 升级时随应用一起部署到 /usr/local/share/fnos-tv/assets），留空则画首字方块。
# 注意：与 panel.py ensure_tv_apps_conf() 的默认清单保持一致（审计 #7/#18）。
# 「直播」入口是原生窗口（mpv --wid 嵌进窗口，菜单照网页 player.css 复刻）。
# 1.11.28 起不再用 8765 网页版：网页版的声音/画面/菜单分别是 mpv、网页、
# 启动器三套栈，kiosk 没有合成器，谁盖住谁只能二选一；改成原生内嵌后只有
# 一个窗口、一套菜单。8765 后端仍保留（原生版自己拉起，用来拉 m3u 频道表）。
# 内置清单只有一份（契约包）：面板与启动器以前各抄一份（审计 #7/#18）。
# {nas} 保留占位，运行时由 detect_nas_url 的结果填进去。
DEFAULT_APPS = C_APPS.builtin_apps(with_source=False)

# NAS 应用页面路径 -> fnOS 应用包名。用来判断「这个磁贴指向的应用到底装没装」，
# 没装就不该出现在电视桌面上（点开只会 502）。
NAS_APP_BY_PATH = (("/v/", "trim.media"), ("/music/", "trim.music"),
                   ("/p/", "trim.photos"))
APP_CHECK_DIRS = ("/usr/local/apps/@appcenter", "/var/apps")


def nas_app_installed(pkg):
    return any(os.path.isdir(os.path.join(d, pkg)) for d in APP_CHECK_DIRS)


# 本地代理端口 -> 上游 fnOS 应用包。这些入口是我们自己的服务，但内容来自
# 别的应用：上游没装时页面不是打不开，而是「打开没内容」或直接 502/503
# （实测：上游应用没装时，代理端口会返回 503 或空页）。
# 相册(8766) 的后端随本包部署（www/album -> /usr/local/bin/fnos-tv-album），
# 不依赖 NAS 装没装「相册」应用。用户规格：NAS 没装相册，电视桌面上也要有
# 相册这块磁贴，点进去由相册页给「无法读取相册」的提示。只有真正依赖应用中心
# 上游包的光鸭(8767) 才登记依赖。
LOCAL_PROXY_DEPS = dict(C_APPS.LOCAL_PORT_PKGS)


_PORT_OWNERS = {}
# 同 panel.tv_port_installed：缓存必须过期，否则卸载应用后磁贴还被判可用。
_PORT_OWNERS_TTL = 30.0


def port_installed(port):
    """本机是否还有应用监听这个端口（第三方自带端口的入口用）。"""
    if not port:
        return False
    hit = _PORT_OWNERS.get(port)
    if hit and (time.monotonic() - hit[1]) < _PORT_OWNERS_TTL:
        return hit[0]
    import glob as _glob
    ok = False
    for cfg in _glob.glob("/var/apps/*/target/ui/config"):
        try:
            with open(cfg, encoding="utf-8") as fh:
                ui = json.load(fh)
        except (OSError, ValueError):
            continue
        entries = ui.get(".url") if isinstance(ui, dict) else None
        if not isinstance(entries, dict):
            continue
        for ent in entries.values():
            if isinstance(ent, dict) and str(ent.get("port") or "").strip() == str(port):
                ok = True
                break
        if ok:
            break
    _PORT_OWNERS[port] = (ok, time.monotonic())
    return ok


def app_available(url):
    """入口是否真的可用：自建服务按上游应用判断，NAS 应用按包是否安装判断。"""
    u = str(url or "").replace("{nas}", "http://nas.invalid")
    u = u.replace("{nashost}", "nas-host")
    try:
        parts = urlsplit(u)
    except ValueError:
        return True
    host = (parts.hostname or "").lower()
    try:
        port = parts.port
    except ValueError:
        port = None
    if host in ("127.0.0.1", "localhost"):
        dep = LOCAL_PROXY_DEPS.get(port)
        if dep:
            return nas_app_installed(dep)
        return True
    if host == "nas-host" and port:
        return port_installed(port)
    path = parts.path or "/"
    for prefix, pkg in NAS_APP_BY_PATH:
        if path.startswith(prefix):
            return nas_app_installed(pkg)
    return True


def filter_available(apps):
    """滤掉指向未安装应用的入口，并按 URL 去重。

    面板自动扫描会把本应用自己（老米TV桌面，18620）也写进清单，和内置的
    桌面面板指向同一地址，屏幕上就出现两个一样的入口、其中一个还没图标。
    """
    out = []
    seen = {}
    for a in apps or []:
        if not isinstance(a, dict):
            continue
        t = str(a.get("type") or "").strip().lower()
        if t == "plugin":
            # 插件磁贴没有 URL，可用性由插件进程自己体现（未响应画黄点）。
            # 去重键必须带上插件 id：早期一律按 URL 去重时，空串会把除第一个
            # 之外的原生应用全吃掉，插件也会一模一样地只剩一个。
            key = "plugin:" + str(a.get("plugin") or a.get("name") or "").strip()
            if key in seen:
                continue
            seen[key] = a
            out.append(a)
            continue
        if t != "native" and not app_available(a.get("url")):
            continue
        # 原生条目没有 URL：早期一律按 URL 去重，key 都是空串 →
        # 只保留第一个原生应用，其余的屏幕上根本不出现（真机反馈）。
        if t == "native":
            key = "native:" + str(a.get("name") or "").strip()
        else:
            key = str(a.get("url") or "").strip().rstrip("/").lower()
        if key in seen:
            # 同一个地址被面板扫成两条（一条没图标、一条有图标）时，不能只留
            # 第一条：真机上重复扫描到的应用就这样变成了红底首字占位符，而旁边
            # 带官方图标的同名条目被丢掉。保留先出现的名字/顺序，把后出现
            # 的图标补进来。
            old = seen[key]
            if not old.get("icon") and a.get("icon"):
                old["icon"] = a["icon"]
            continue
        seen[key] = a
        out.append(a)
    return out

# 卡片配色循环：无图标时按序取色画字，比全灰一列好认
TILE_COLORS = ["#2b7de9", "#e67e22", "#27ae60", "#8e44ad",
               "#c0392b", "#16a085", "#f39c12", "#7f8c8d"]

UINT_MAX = 16777215
# 首页 = 4 排 × 5 列 = 20 格（用户规格 2026-12-10：屏幕等分 20 格）。
# 普通应用占 1 格，插件按自己声明的 size 占 w×h 格；装不下的进「全部应用」。
# 网格几何与落位算法跟面板共用一份（tv_home_grid.py）：面板拖动的预览和这里
# 画的必须一模一样，否则用户拖完到电视上一看位置变了。模块缺失时退回内置值。
try:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import tv_home_grid as _home_grid
except Exception:                     # noqa: BLE001
    _home_grid = None
HOME_COLS = getattr(_home_grid, "HOME_COLS", 5)
HOME_ROWS = getattr(_home_grid, "HOME_ROWS", 4)
MAX_HOME_TILES = HOME_COLS * HOME_ROWS


# ---------------------------------------------------------------- 按键路由

class Action(Enum):
    """按键语义。路由表（route_key）只产出这些动作，UI 层只负责执行。"""

    PASS = "pass"          # 交给 Chromium / Qt 继续处理
    CONSUME = "consume"    # 吞掉，但什么也不做
    FOCUS_PREV = "focus_prev"
    FOCUS_NEXT = "focus_next"
    HOME_UP = "home_up"          # 首页往上挪一格；第一排时=搜索/播放器入口
    HOME_DOWN = "home_down"      # 首页往下挪一格；最后一排时=全部应用
    OPEN_LIST = "open_list"
    OPEN_FOCUSED = "open_focused"
    LIST_PREV = "list_prev"
    LIST_NEXT = "list_next"
    LIST_UP = "list_up"
    LIST_DOWN = "list_down"
    BACK = "back"
    KBD_OPEN = "kbd_open"
    KBD_CLOSE = "kbd_close"
    KBD_FORWARD = "kbd_forward"
    WEB_BACK = "web_back"
    TOGGLE_FULL = "toggle_full"
    OPEN_MENU = "open_menu"
    VOLUME_UP = "volume_up"
    VOLUME_DOWN = "volume_down"
    VOLUME_MUTE = "volume_mute"
    NAV_UP = "nav_up"
    NAV_DOWN = "nav_down"
    NAV_LEFT = "nav_left"
    NAV_RIGHT = "nav_right"


ESC_KEYS = (Qt.Key.Key_Escape, Qt.Key.Key_Back)
OK_KEYS = (Qt.Key.Key_Return, Qt.Key.Key_Enter)
VOLUME_KEYS = (Qt.Key.Key_VolumeUp, Qt.Key.Key_VolumeDown)

# ---------------------------------------------------------------- UI 缩放
# 原生首页是「按屏幕比例」算尺寸的（home_metrics：unit = 屏宽/9.3），换分辨率
# 会自己变大；网页视图不会——各网页应用和 tv_inject.js 的 CSS 全是**固定 px、
# 按 1080p 写的**。不补一个倍数，4K 上媒体库海报就只有屏宽的 6%（1080p 是 12%），
# 用户看到的就是「分辨率高了，显示反而变小了」。
#
# 这里的坑是「逻辑像素」：Qt 报的 geometry 是逻辑尺寸，而 dpr 由 Xft.dpi 决定。
# 这台机器 Xft.dpi=144 → dpr 恒 1.5，1080p 下 geometry.height()=720、4K 下 1440。
# Chromium 渲染 CSS px 时还会再乘一次 dpr，所以正确的倍数是 **逻辑高/1080**
# （1080p→0.667、4K→1.333），物理像素正好是「1080p 设计稿 × 物理高/1080」。
# 以前按「物理高/1080 再取 0.25 的倍数」算：dpr=1 时对，dpr=1.5 时 1080p 得 0.75
# （网页大 12.5%）、4K 得 1.25（小 6%），跟原生首页的比例对不上。
UI_ZOOM_BASE_H = 1080
UI_ZOOM_MIN = 0.5
UI_ZOOM_MAX = 3.0


def ui_zoom_factor(screen_h, override=None):
    """按屏幕**逻辑**高度算网页缩放倍数（纯函数，可单测）。

    1080p（逻辑 720）-> 0.667，4K（逻辑 1440）-> 1.333。
    override 来自 FNOS_TV_UI_ZOOM，`off`/`1`/`1.5` 都可以；非法值忽略。
    """
    if isinstance(override, str):
        ov = override.strip().lower()
        if ov in ("off", "no", "none", "0"):
            return 1.0
        try:
            val = float(ov)
        except ValueError:
            val = 0.0
        if val > 0:
            return max(UI_ZOOM_MIN, min(UI_ZOOM_MAX, val))
    try:
        h = float(screen_h or 0)
    except (TypeError, ValueError):
        h = 0.0
    if h <= 0:
        return 1.0
    factor = round(h / UI_ZOOM_BASE_H, 3)
    return max(UI_ZOOM_MIN, min(UI_ZOOM_MAX, factor))

# 返回键探针：页面自己处理(HANDLED) / 页面是应用首页(ROOT) / 都不会(NOT)
BACK_PROBE_JS = "(function(){var r=window.__fnosTvPlayerRemote;if(r&&r.onKey&&r.onKey('back'))return 'HANDLED';var n=window.__fnosTVNative;if(n&&n.state().visible){n.hide();return 'HANDLED';}var b=window.__fnosTvBack;if(typeof b==='function'&&b())return 'HANDLED';if(window.__fnosTvRoot)return 'ROOT';var p=window.fnosTvPlayer;return (p&&p.closeSidebars&&p.closeSidebars())?'HANDLED':'NOT';})()"

def same_app_origin(cur_url, back_url):
    """两个地址是否属于同一个应用（scheme + host + port 全同）。

    返回键只在应用内部往回走。相册这类页面登录时会把 NAS 登录页走一遍再
    跳回来，Chromium 历史里就留着 NAS web UI——照 canGoBack() 直接 back()，
    用户一按返回就被丢到飞牛的网页桌面（真机 2026-12-08）。
    """
    def origin(u):
        try:
            parts = urlsplit(str(u or ""))
            if not parts.scheme or not parts.hostname:
                return None
            port = parts.port or (443 if parts.scheme.lower() == "https" else 80)
        except (ValueError, TypeError):
            return None
        return (parts.scheme.lower(), parts.hostname.lower(), port)

    here, prev = origin(cur_url), origin(back_url)
    return bool(here and prev and here == prev)


# OK 键探针：**只问播放器层**，不问焦点层。
# 播放中按 OK 该是「呼出播放器菜单」，绝不能弹虚拟键盘；但网页表单里的 OK
# 又必须唤键盘，所以先问一句，没人认领才开键盘。
# 坑：不能复用 ASK_JS——它里面有 `__fnosTVNative` 分支，会把 'ok' 当成
# move(0,1)（下移一格）并回 HANDLED，于是普通网页表单再也唤不出键盘。
# 页面可以声明「本页自带按键处理、不需要虚拟键盘」（如 TV 文件管理页：整页
# 没有任何文本输入，OK 一律是「打开条目」）。真机反馈 2026-11-29：从文件
# 管理打开图片/音频/视频时页面上会浮出一个虚拟键盘，正是这里没人认领 OK。
PLAYER_OK_JS = ("(function(){try{var r=window.__fnosTvPlayerRemote;"
                "if(r&&r.onKey&&r.onKey('ok'))return 'HANDLED';}"
                "catch(e){}"
                "try{if(window.__fnosTvNoKbd===true)return 'NOKBD';}catch(e){}"
                "return 'NOT';})()")


def ok_probe_needs_keyboard(res):
    """OK 探测结果 → 是否还要弹虚拟键盘。

    只有页面明确回 HANDLED / NOKBD 才算「有人管」，其余（含探测没回话）
    一律按老规矩弹键盘——宁可多弹一次，也不能让网页表单没法输入。
    """
    val = str(res if res is not None else "").strip().strip('\'"')
    if not val:
        return True
    return val == "NOT"

# 遥控器「三条横线」菜单键：不同遥控器发的 keysym 不一样（Menu / XF86MenuKB /
# MenuPB / Tools 都见过），所以全部收进来，统一当「应用内菜单」。
MENU_KEYS = (Qt.Key.Key_Menu, Qt.Key.Key_MenuKB, Qt.Key.Key_MenuPB,
             Qt.Key.Key_Tools, Qt.Key.Key_TopMenu)


def _field_nav_js(direction):
    """生成「焦点移到上/下一个表单字段」的页面脚本（direction ∈ {up,down}）。

    为什么要专门造这个：遥控器只有方向键 + OK，没有 Tab。浏览器原生在单行
    `input` 里按 Down 的默认动作是「光标移到行尾」，焦点纹丝不动，于是密码
    框永远进不去。TV 的既定语义就是 Down=下一格、Up=上一格，所以这件事必须
    有人替浏览器做。

    只在「拿不到页面帮助」时才用它（见 eventFilter 里的调用点判断）：TV 内容页
    由注入层做同一件事，重复执行会一次跳两格。

    取的是**可见且可编辑**的字段，按 DOM 顺序首尾相接（最后一个再按 Down 回到
    第一个），和注入层、tv_login_helper 的过滤器保持同一套口径。
    """
    return (
        "(function(){"
        "var dir=" + json.dumps(direction) + ";"
        "var ins=[].slice.call(document.querySelectorAll('input,textarea,select'))"
        ".filter(function(e){return e.offsetWidth>0&&e.offsetHeight>0"
        "&&e.type!=='hidden'&&e.type!=='checkbox'&&e.type!=='radio'"
        "&&!e.disabled&&!e.readOnly;});"
        "if(ins.length<2){return 'NONE';}"          # 单字段没有「下一个」
        "var a=document.activeElement,i=ins.indexOf(a);"
        "if(i<0){i=(dir==='up')?0:-1;}"             # 焦点不在字段上：从边界进
        "var n=(dir==='up')?i-1:i+1;"
        "if(n<0){n=ins.length-1;}"
        "if(n>=ins.length){n=0;}"
        "var t=ins[n];"
        "try{t.focus({preventScroll:false});}catch(e){}"
        "try{t.scrollIntoView({block:'center'});}catch(e){}"
        "return 'DONE';})()"
    )


def route_key(page, kbd_visible, key, mods=Qt.KeyboardModifier.NoModifier):
    """唯一的按键路由表：page ∈ {home,list,web}。

    纯函数，不碰控件——单测可以逐格覆盖（test/tv/unit/test_route_table.py）。
    """
    # 音量键：任何页面都生效，直接控制系统音量。
    #
    # 注意：正常情况下这三个键**到不了这里** —— 启动器已经在 X root 上抓走了
    # （见 _volume_hotkeys_start），Qt 侧根本收不到。这条路由只在抓取失败时
    # 兜底（别人占了这几个键），保留它是为了「两层都坏才真坏」。
    if key == Qt.Key.Key_VolumeUp:
        return Action.VOLUME_UP
    if key == Qt.Key.Key_VolumeDown:
        return Action.VOLUME_DOWN
    if key == Qt.Key.Key_VolumeMute:
        return Action.VOLUME_MUTE
    if key in MENU_KEYS:
        return Action.OPEN_MENU

    if page == "web":
        if (mods & Qt.KeyboardModifier.AltModifier) and key == Qt.Key.Key_Left:
            return Action.WEB_BACK
        if key in ESC_KEYS:
            # 键盘开着先关键盘，再按才退出应用（层式语义，绝不能一次退到底）
            return Action.KBD_CLOSE if kbd_visible else Action.BACK
        if kbd_visible:
            return Action.KBD_FORWARD
        if key in OK_KEYS:
            # 审计 #2：应用页 OK/Return 一律唤出虚拟键盘（单测契约
            # test_route_table[web-False-Key_Return-KBD_OPEN] 钉死的行为）。
            # 曾改为「交给网页原生处理」，但真机上焦点探测不可靠，用户按 OK
            # 得不到任何反馈；输入完成后按「完成」收键盘，网页按钮仍可再按
            # OK 点击（KBD_FORWARD 不拦截网页自己的 click 事件链）。
            return Action.KBD_OPEN
        if key == Qt.Key.Key_F11:
            return Action.TOGGLE_FULL
        # 应用页内方向键由启动器拦截，不再传给 Chromium：
        # 上下键只移动焦点/翻页，不调音量；左右键短按移动焦点，长按快进快退。
        if key == Qt.Key.Key_Up:
            return Action.NAV_UP
        if key == Qt.Key.Key_Down:
            return Action.NAV_DOWN
        if key == Qt.Key.Key_Left:
            return Action.NAV_LEFT
        if key == Qt.Key.Key_Right:
            return Action.NAV_RIGHT
        # Space/媒体键一律放行，由 Chromium 原生处理（播放/暂停等）
        return Action.PASS

    if page == "list":
        if kbd_visible and key in ESC_KEYS:
            return Action.KBD_CLOSE
        if key in ESC_KEYS or key == Qt.Key.Key_PageUp:
            return Action.BACK
        if key == Qt.Key.Key_F11:
            return Action.TOGGLE_FULL
        if key == Qt.Key.Key_Left:
            return Action.LIST_PREV
        if key == Qt.Key.Key_Right:
            return Action.LIST_NEXT
        if key == Qt.Key.Key_Up:
            return Action.LIST_UP
        if key == Qt.Key.Key_Down:
            return Action.LIST_DOWN
        if key in OK_KEYS or key == Qt.Key.Key_Space:
            return Action.OPEN_FOCUSED
        return Action.PASS

    # home
    # 虚拟键盘可能因为异步探测在页面已经切走后残留下来（真实 bug 反馈：
    # 回到首页后键盘还在，且怎么按都关不掉）。所以任何页面只要键盘开着，
    # ESC/返回键都先关键盘。
    if kbd_visible and key in ESC_KEYS:
        return Action.KBD_CLOSE
    if key in ESC_KEYS:
        return Action.CONSUME
    if key == Qt.Key.Key_Up:
        return Action.HOME_UP
    if key == Qt.Key.Key_Left:
        return Action.FOCUS_PREV
    if key == Qt.Key.Key_Right:
        return Action.FOCUS_NEXT
    if key == Qt.Key.Key_Down:
        return Action.HOME_DOWN
    if key == Qt.Key.Key_PageDown:
        return Action.OPEN_LIST
    if key in OK_KEYS or key == Qt.Key.Key_Space:
        return Action.OPEN_FOCUSED
    if key == Qt.Key.Key_F11:
        return Action.TOGGLE_FULL
    return Action.PASS


# ---------------------------------------------------------------- 配置

def _url_allowed(url):
    """应用清单只接受 http/https。

    kiosk 里没有地址栏，file:// 等于把本机文件系统交给遥控器——必须拒绝。
    """
    low = url.strip().lower()
    return low.startswith("http://") or low.startswith("https://") or low.startswith("{nas}") or low.startswith("{nashost}")


def _expand_app_url(url, nas_url):
    """把清单里的占位替换成真实地址。

    {nas}     → https://host:5667（飞牛统一入口，走网关）
    {nashost} → host（不带端口协议）：给「只监听自己端口」的第三方应用用，
                例如夸克网盘 http://{nashost}:18600/
    """
    out = (url or "").replace("{nas}", (nas_url or "").rstrip("/"))
    if "{nashost}" in out:
        out = out.replace("{nashost}", _nas_host(nas_url or "") or "127.0.0.1")
    return out


def _nas_host(nas_url):
    """从 nas_url 里提取 host（不含端口、协议），用于判断是否为飞牛影视页面。"""
    try:
        from urllib.parse import urlparse
        return urlparse(nas_url).hostname or ""
    except Exception:
        return ""


# 原生入口允许的可执行文件位置（与面板 native_cmd_ok 同一份规则）。
_NATIVE_ROOTS = ("/usr/local/bin/", "/usr/local/apps/", "/var/apps/")
_NATIVE_VOL_RE = re.compile(r"^/vol[0-9]+/@appcenter/")


def _native_path_ok(path):
    if path.startswith(_NATIVE_ROOTS) or _NATIVE_VOL_RE.match(path):
        return True
    return False


def _mpv_idle_active(pid):
    """问 mpv 的 IPC：现在是不是 idle。

    返回 True=没有文件在播（idle），False=正在播，None=问不到。
    音乐tv 把 IPC 开在 /tmp/fn-music-tv-mpv-<应用pid>.sock（它的 tmp/mpv.conf
    里写死了 pid 展开），所以这里只要应用自己的 pid。
    """
    try:
        pid = int(pid or 0)
    except (TypeError, ValueError):
        pid = 0
    if pid <= 0:
        return None
    path = "/tmp/fn-music-tv-mpv-%d.sock" % pid
    if not os.path.exists(path):
        return None
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(1.5)
    try:
        s.connect(path)
        s.sendall(json.dumps({"command": ["get_property", "idle-active"],
                              "request_id": 1}).encode() + b"\n")
        buf = b""
        while len(buf) < 8192:
            chunk = s.recv(4096)
            if not chunk:
                break
            buf += chunk
            if b"\n" in buf:
                break
        for line in buf.decode("utf-8", "replace").splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict) and "data" in obj:
                return bool(obj.get("data"))
        return None
    except OSError:
        return None
    finally:
        try:
            s.close()
        except OSError:
            pass


def _native_argv(cmd):
    """把清单里的 native cmd 拆成 argv；不合规返回 None。

    审计 2026-12-09（F-02）：这里原来直接 proc.start("/bin/sh", ["-c", cmd])，
    面板里存的任何字符串都会变成 shell 命令。现在只接受「白名单目录下的
    绝对路径 + 普通参数」，直接 exec，不经过 shell。
    """
    try:
        argv = shlex.split(cmd, posix=True)
    except ValueError:
        return None
    if not argv or len(argv) > 32:
        return None
    exe = argv[0]
    if not exe.startswith("/") or ".." in exe.split("/"):
        return None
    if any(set(a) & set(";|&$`<>") for a in argv):
        return None
    if not _native_path_ok(exe) or not _native_path_ok(os.path.realpath(exe)):
        return None
    return argv


def _read_tv_asset(name):
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), name),
                  encoding="utf-8") as _fh:
            return _fh.read()
    except OSError:
        return ""


# 注入脚本只有磁盘文件一份（app/server/tv_inject.js，随包部署到
# /usr/local/bin/tv_inject.js）。以前这里内嵌一整份、靠 tools/sync_tv_inject.py
# 手工同步，抄漏过多次（审计 #9）。现在内嵌副本已删：磁盘上缺文件时
# 记错误并**不注入**，而不是拿一份可能过期的副本顶上。
TV_INJECT_JS = ""
_inject_src = _read_tv_asset("tv_inject.js")
if _inject_src.strip():
    TV_INJECT_JS = (_inject_src + chr(10)
                    + _read_tv_asset("tv_native.js") + chr(10)
                    + _read_tv_asset("tv_player_remote.js") + chr(10)
                    + _read_tv_asset("tv_login_helper.js"))


def inject_js():
    """注入文本：先给 JS 一份端口名单，再拼脚本本身。

    JS 里不再写端口字面量（audit 第 2 条）——本机后端、面板的端口都从
    fntv_contracts.ports 来，这里转成 JSON 交给 window.__FNTV_PORTS。
    """
    if not TV_INJECT_JS:
        return ""
    # 端口与站点表各一份：端口给「让路」判断，站点表给「要不要注入/接管按键」。
    # 两者都来自 fntv_contracts，JS 端不再自己写端口或路径名单。
    cfg = json.dumps({"noInject": list(C_PORTS.NO_INJECT),
                      "ownRemote": list(C_PORTS.OWN_REMOTE),
                      "live": C_PORTS.LIVE,
                      "sites": C_NAV.payload()["sites"]},
                     ensure_ascii=False)
    return "window.__FNTV_PORTS = %s;\n%s" % (cfg, TV_INJECT_JS)
# 光鸭云盘（127.0.0.1:8767）登录页：二维码必须**有人点一下**「获取登录二维码」
# 才会生成，而电视上光标是隐藏的、遥控器没有指针 —— 于是永远停在
# 「点击右侧刷新 获取登录二维码」，用户看到的就是「打不开」。
#
# 这里替用户按一次：
#   * 已登录 / 已经有二维码 → 什么都不做；
#   * 没有二维码 → POST /api/login 触发一次，然后刷新页面让它渲染出来。
# 每次触发之间留 20 秒冷却（sessionStorage 记时间戳），万一刷新后还是没二维码
# 也不会变成死循环把应用打爆。
GUANGYA_AUTOLOGIN_JS = r"""(function(){
  try {
    if (window.__fnosGuangyaAutoLogin) { return; }
    window.__fnosGuangyaAutoLogin = true;
    var KEY = "__fnos_guangya_login_at";
    function lastAt() {
      try { return parseInt(sessionStorage.getItem(KEY) || "0", 10) || 0; }
      catch (e) { return 0; }
    }
    fetch("/api/login/status", {credentials: "same-origin"})
      .then(function (r) { return r.json(); })
      .then(function (d) {
        var l = (d && d.login) || {};
        if (l.logged_in || l.pending) { return null; }   // 已登录或已有二维码，别打扰
        if (Date.now() - lastAt() < 20000) { return null; }
        try { sessionStorage.setItem(KEY, String(Date.now())); } catch (e) {}
        return fetch("/api/login", {method: "POST", credentials: "same-origin"})
          .then(function () { location.reload(); });
      })
      .catch(function () {});
  } catch (e) {}
})();"""


def is_guangya_url(url):
    """这个 URL 是不是光鸭（反代地址或官方站点）。

    判定收在契约包 nav 的站点表里（架构第 5 项：站点特判只留一处），
    这里只是薄封装，免得改掉全部调用点。
    """
    site = C_NAV.choose(url)
    return bool(site and site.id in ("guangya", "guangya-local"))


# 光鸭云盘：登录成功但页面停在二维码界面 —— 应用自身的 busy 竞态。
#
# 根因（1.9.66，真机 CDP 定位）：pollLogin() 里 state.busy = true 之后才调
# applyLogin()，而 applyLogin 切到 cloud 后会调 loadCloud()，loadCloud 第一行是
# `if (state.busy) return;` —— 于是它立刻早退，什么都没渲染。等 finally 把 busy
# 放回 false 时，state.view 已经是 'cloud'，登录页 DOM 却还留在 main 里；此后
# 每 2 秒的轮询条件 `state.view === 'login'` 也不再成立，彻底停在二维码页面。
# 实测证据：/api/login/status 返回 logged_in:true、点「刷新登录状态」确实发出
# 请求并拿到 200、页面无任何异常，但 DOM 不变；重新载入页面（走 boot()，此时
# busy=false）立刻进云盘。
#
# 那是第三方包（guangyapan-tv 2.3.9）的内部实现，改它会被应用升级覆盖，所以
# 兜底放在注入层：每 3 秒问一次服务端，若「服务端已登录」而「界面还是登录页」，
# 就重载一次页面（boot() 会正确进云盘）。15 秒冷却防止极端情况下连环刷新。
GUANGYA_UNSTICK_JS = r"""(function(){
  try {
    if (window.__fnosGuangyaUnstick) { return; }
    window.__fnosGuangyaUnstick = true;
    var KEY = "__fnos_guangya_unstick_at";

    function lastAt() {
      try { return parseInt(sessionStorage.getItem(KEY) || "0", 10) || 0; }
      catch (e) { return 0; }
    }

    /* 界面上还能看到扫码登录的痕迹吗 */
    function stillLoginView() {
      if (document.querySelector("section.login-view")) { return true; }
      var img = document.querySelector('img[alt="登录二维码"]');
      if (img && img.offsetParent !== null) { return true; }
      return /扫码登录|获取登录二维码/.test(document.body ? document.body.innerText : "");
    }

    function check() {
      if (!stillLoginView()) { return; }
      if (Date.now() - lastAt() < 15000) { return; }
      fetch("/api/login/status?fresh=1", {credentials: "same-origin", cache: "no-store"})
        .then(function (r) { return r.json(); })
        .then(function (d) {
          var l = (d && d.login) || {};
          /* 服务端已登录，界面却还在登录页 -> 应用没把状态画出来，重载 */
          if (l.logged_in && stillLoginView()) {
            try { sessionStorage.setItem(KEY, String(Date.now())); } catch (e) {}
            location.reload();
          }
        })
        .catch(function () {});
    }

    /* 首屏可能还在渲染，先等 4 秒再开始盯 */
    setTimeout(function () {
      check();
      setInterval(check, 3000);
    }, 4000);
  } catch (e) {}
})();"""


# /var/apps/fnos-desktop/etc 是 @appconf 的软链，某些机器上该目录带 ACL，
# 桌面用户读不到，启动器就只能退回内置清单（表现为：面板里改过首页/图标不生效、
# 「直播」等自建入口消失）。面板会同时往 /usr/local/share 写一份 0644 镜像，
# 启动器按顺序挑第一个能读通的。
LIVE_NATIVE_CMD = "/usr/local/bin/fnos-tv-live-native"


def _is_legacy_live_url(url):
    """旧版「直播」磁贴的网页地址（本地 8765 的 index/player 页）。"""
    u = (url or "").strip()
    if not u:
        return False
    live = str(C_PORTS.LIVE)
    return ("127.0.0.1:%s" % live in u) or ("localhost:%s" % live in u)


TV_CONF_CANDIDATES = ("/var/apps/fnos-desktop/etc/tv_apps.json",
                      "/usr/local/share/fnos-tv/tv_apps.json")

# 1.11.31：网页版「影视」退役，由影视TV 原生客户端接管点播。
# 面板侧的 retire_legacy_media_entry() 负责改文件；启动器这里再挡一层，
# 免得面板还没跑到迁移、或者清单被手改过时，桌面上又冒出第二个「影视」。
RETIRED_MEDIA_APP = "影视"
RETIRED_MEDIA_REPLACEMENT = "影视TV"
_RETIRED_MEDIA_URLS = ("{nas}/v/", "{nas}/v", "/v/", "/v")


def _is_retired_media(item):
    return (isinstance(item, dict)
            and item.get("name") == RETIRED_MEDIA_APP
            and str(item.get("type") or "").strip().lower() != "native"
            and str(item.get("url") or "").strip() in _RETIRED_MEDIA_URLS)


def _drop_retired_media(conf):
    """就地摘掉网页版「影视」：apps 删条目，home 那一格换成影视TV。"""
    apps = [a for a in conf.get("apps") or [] if not _is_retired_media(a)]
    conf["apps"] = apps
    home = conf.get("home")
    if not isinstance(home, list):
        return
    names = {a.get("name") for a in apps if isinstance(a, dict)}
    fixed, seen = [], set()
    for n in home:
        if not isinstance(n, str):
            continue
        if n == RETIRED_MEDIA_APP:
            if RETIRED_MEDIA_REPLACEMENT not in names:
                continue
            n = RETIRED_MEDIA_REPLACEMENT
        if n in seen:
            continue
        seen.add(n)
        fixed.append(n)
    conf["home"] = fixed


def _carry_pos(entry, item):
    """把面板里拖好的格子搬进规范化后的条目。

    load_conf 每个字段都是白名单式重建的，漏一个键就等于用户拖完刷新桌面
    位置又跳回去（2.7.0 真机踩到：面板显示已存，电视上原地不动）。
    """
    pos = (item or {}).get("pos")
    if isinstance(pos, (list, tuple)) and len(pos) == 2:
        try:
            entry["pos"] = [int(pos[0]), int(pos[1])]
        except (TypeError, ValueError):
            pass
    return entry


def load_conf(path=None):
    """读 tv_apps.json；缺失/损坏时返回内置默认。绝不因配置写坏而起不来。"""
    conf = {"nas_url": "", "hwaccel": True, "apps": list(DEFAULT_APPS)}
    paths = [path] if path else ([TV_CONF] + list(TV_CONF_CANDIDATES))
    data = None
    for p in paths:
        try:
            with open(p, encoding="utf-8") as fh:
                data = json.load(fh)
            break
        except (OSError, ValueError):
            data = None
            continue
    try:
        if not isinstance(data, dict):
            # 清单缺失/写坏：仍然要把插件并进来，否则「装完插件重启电视就没了」
            _drop_retired_media(conf)
            _append_plugin_apps(conf)
            return conf
        if isinstance(data, dict):
            if isinstance(data.get("nas_url"), str):
                conf["nas_url"] = data["nas_url"].strip()
            try:
                mt = int(data.get("max_tiles") or 0)
                if mt > 0:
                    conf["max_tiles"] = mt
            except (TypeError, ValueError):
                pass
            if isinstance(data.get("apps"), list):
                apps = []
                for item in data["apps"]:
                    if not (isinstance(item, dict)
                            and isinstance(item.get("name"), str)):
                        continue
                    name = item["name"].strip()
                    if not name:
                        continue
                    # 原生入口：name + type=native + cmd（不加载网页，起子进程）
                    if str(item.get("type") or "").strip().lower() == "native":
                        cmd = str(item.get("cmd") or "").strip()
                        if not cmd:
                            continue
                        entry = {"name": name, "type": "native", "cmd": cmd}
                        if isinstance(item.get("icon"), str) and item["icon"].strip():
                            entry["icon"] = item["icon"].strip()
                        if voice_registry is not None:
                            decl = voice_registry.normalize_voice(
                                item.get("voice"), name)
                            if decl:
                                entry["voice"] = decl
                        apps.append(_carry_pos(entry, item))
                        continue
                    url = item.get("url")
                    if not isinstance(url, str):
                        continue
                    url = url.strip()
                    if not url or not _url_allowed(url):
                        continue
                    # 老清单（<=1.11.27）里「直播」指向 8765 网页版。网页版
                    # 和原生版是两套菜单，升级后必须就地切过去，否则用户看到的
                    # 还是「Chromium 一套、mpv 一套」。用户自己改成别的地址就
                    # 不动（只有 127.0.0.1:8765 的本地页会被改写）。
                    if name == "直播" and _is_legacy_live_url(url):
                        entry = {"name": name, "type": "native",
                                 "cmd": LIVE_NATIVE_CMD}
                        if isinstance(item.get("icon"), str) and item["icon"].strip():
                            entry["icon"] = item["icon"].strip()
                        apps.append(_carry_pos(entry, item))
                        continue
                    entry = {"name": name, "url": url}
                    if isinstance(item.get("icon"), str) and item["icon"].strip():
                        entry["icon"] = item["icon"].strip()
                    # 网页型应用也能声明语音能力（落地一般走它自己的 HTTP 接口）
                    if voice_registry is not None:
                        decl = voice_registry.normalize_voice(item.get("voice"), name)
                        if decl:
                            entry["voice"] = decl
                    apps.append(_carry_pos(entry, item))
                if apps:
                    conf["apps"] = apps
                elif isinstance(data.get("apps"), list) and not data["apps"]:
                    conf["apps"] = []      # 明确写了空清单：尊重用户，主页给提示
            if "hwaccel" in data:
                conf["hwaccel"] = bool(data["hwaccel"])
            # 首页固定 5 格：home 是名字列表（面板里选），必须带出来
            home = data.get("home")
            if isinstance(home, list):
                conf["home"] = [n.strip() for n in home
                                if isinstance(n, str) and n.strip()]
    except (OSError, ValueError):
        pass
    _drop_retired_media(conf)
    _append_plugin_apps(conf)
    return conf


def _append_plugin_apps(conf):
    """把已启用的插件并进清单（就地改 conf）。

    插件不写进 tv_apps.json：那份文件是用户/面板记的「我加过哪些应用」，插件
    有自己的注册表（root 持有），这里只做「并集」。好处是——面板保存清单时
    不会把插件抹掉，卸载插件也不用去动那份文件。

    装完即出现在「全部应用」页；首页仍然要用户在面板里勾（2.3.0 的口径：
    扫描/安装不许改用户的首页）。
    """
    if plugin_registry is None:
        return
    try:
        recs = plugin_registry.app_records()
    except Exception as exc:            # noqa: BLE001 — 注册表坏了不影响桌面
        print("[tv] 读插件注册表失败：%r" % (exc,), flush=True)
        return
    apps = conf.get("apps")
    if not isinstance(apps, list):
        return
    have = set()
    for a in apps:
        if isinstance(a, dict):
            if a.get("plugin"):
                have.add("p:" + str(a["plugin"]))
            if a.get("name"):
                have.add("n:" + str(a["name"]))
    for rec in recs:
        if "p:" + rec["plugin"] in have or "n:" + rec["name"] in have:
            # 用户自己在清单里写过同名条目时以用户那条为准，但把插件句柄补上，
            # 否则磁贴会被当成普通网页入口（点开空白）。
            for a in apps:
                if isinstance(a, dict) and str(a.get("name")) == rec["name"]:
                    a.setdefault("type", "plugin")
                    a.setdefault("plugin", rec["plugin"])
                    a.setdefault("span", rec.get("span", 1))
                    a.setdefault("layout", rec.get("layout", "hero"))
                    a.setdefault("dir", rec.get("dir", ""))
                    # 面板里拖好的位置在注册表那边，条目上没有就搬过来
                    if rec.get("pos") and not a.get("pos"):
                        a["pos"] = list(rec["pos"])
            continue
        apps.append(rec)
        have.add("p:" + rec["plugin"])

    # 装完即上首页：插件是「挂件」，用户装它就是为了在首页看到；空位按
    # span 计算，放不下就只进「全部应用」。用户自己排过的名字不动。
    home = conf.get("home")
    if not isinstance(home, list):
        home = []
        conf["home"] = home
    names = {a.get("name") for a in apps if isinstance(a, dict)}
    cells = 0
    for name in home:
        if not isinstance(name, str) or name not in names:
            continue
        for a in apps:
            if isinstance(a, dict) and a.get("name") == name:
                w, h = tile_size_cells(a)
                cells += w * h
                break
    for rec in recs:
        if rec.get("name") in home:
            continue
        w, h = tile_size_cells(rec)
        if cells + w * h > MAX_HOME_TILES:
            continue
        home.append(rec["name"])
        cells += w * h
        have.add("n:" + rec["name"])


def _probe_tcp(host, port=5667, timeout=0.35):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _local_ipv4():
    """列出本机 IPv4，按「像不像真实局域网口」排前面。

    实测踩坑：默认路由走的是 Docker/OVS 网桥（192.168.101.7），而 NAS 真正
    的局域网地址是 192.168.1.10。拿网桥 IP 拼 URL，电视上的应用全都打不开，
    用户还看不出是为什么。所以网桥/容器口降权，物理网口（en*/eth*/wl*）优先。
    """
    out = ""
    try:
        out = subprocess.run(["ip", "-4", "-o", "addr", "show"],
                             capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    good = []
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 4 or parts[2] != "inet":
            continue
        iface, addr = parts[1], parts[3].split("/")[0]
        if addr.startswith("127.") or addr.startswith("169.254."):
            continue
        name = iface.split(":")[0]
        # 网桥判定：docker/br-/lxcbr/virbr/veth/tun/tap，以及 hash 命名的
        # OVS 内部口（如 0e04c6814e2-ovs）。注意 eno1-ovs 是物理网卡的
        # OVS 桥，属于真实局域网口，不能误杀。
        base = name[:-4] if name.endswith("-ovs") else name
        virtual = (name.startswith(("docker", "br-", "lxcbr", "virbr", "veth", "tun", "tap"))
                   or name.startswith("@")
                   or bool(re.fullmatch(r"[0-9a-f]{8,}", base)))
        if not virtual:
            good.append(addr)
    # 容器/网桥地址不参与探测：它们在本机也通（nginx 绑 0.0.0.0），
    # 一旦被选中，电视上的应用就指向一个外部设备永远到不了的地址。
    return good or ["127.0.0.1"]


TV_NAS_URL_FILE = "/tmp/fnos-tv-nas-url"
TV_COOKIE_MIRROR = "/tmp/fnos-tv-cookies"   # 浏览器内存 cookie 的实时镜像


def detect_nas_url(conf_url="", candidates=None, probe=_probe_tcp):
    """推断 fnOS 网关地址：优先用户配置，再挑**真实可达**的局域网 IP。

    candidates 可注入（单测用）；probe 可注入（单测用）。
    """
    if conf_url:
        return conf_url.rstrip("/")
    tried = []
    for host in (candidates if candidates is not None else _local_ipv4()):
        if host in tried:
            continue
        tried.append(host)
        if probe(host):
            return "https://%s:5667" % host
    return "https://127.0.0.1:5667"


# ---------------------------------------------------------------- 图标

# 本地后端（按需启动）：电视桌面空闲时不常驻，省 ~70MB 内存。
# port -> (目录, 入口文件)
LOCAL_BACKENDS = {
    C_PORTS.LIVE: ("/usr/local/bin/fnos-tv-live", "server.py"),
    C_PORTS.ALBUM: ("/usr/local/bin/fnos-tv-album", "server.py"),
    C_PORTS.GUANGYA: ("/usr/local/bin/fnos-tv-guangya", "server.py"),
    C_PORTS.FILES: ("/usr/local/bin/fnos-tv-files", "server.py"),
}
# 壳型后端：端口在听不等于上游活着。光鸭云盘这类应用由应用中心托管、入口走本机
# 反代，应用被停了以后反代照样 listen，只是回 503 —— 只看 port_open 会以为一切
# 正常，然后把 503 文本页直接铺给用户（真机 2026-12-08「光鸭启动不了」）。
# 这里按端口登记「这个壳背后是哪个应用中心的包」，磁贴打开前探一次健康状态，
# 5xx 就请面板把上游拉起来。以后别的 socket 型应用照这个表加一行即可，不用改逻辑。
LOCAL_BACKENDS_UPSTREAM = dict(C_APPS.LOCAL_PORT_PKGS)
UPSTREAM_PROBE_TIMEOUT = 1.5
UPSTREAM_START_WAIT = 30
PANEL_BASE = C_PORTS.PANEL_URL

BACKEND_IDLE_STOP_SEC = int(os.environ.get("FNOS_TV_BACKEND_IDLE_SEC") or 300)


def port_open(port, timeout=0.2):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def _user_systemctl(*args, timeout=15):
    """在桌面会话里调 `systemctl --user`（会话内的服务都是用户单元）。

    会话里 XDG_RUNTIME_DIR 一般已由 PAM 设好；从面板、遥控代理、手机链路
    进来时可能没有，这里按 uid 兜一下，免得 systemctl 找不到 user manager
    直接报 "Failed to connect to bus"。返回 (rc, 输出)。
    """
    env = dict(os.environ)
    env.setdefault("XDG_RUNTIME_DIR", "/run/user/%d" % os.getuid())
    try:
        proc = subprocess.run(["systemctl", "--user"] + [str(a) for a in args],
                              env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, timeout=timeout)
        return proc.returncode, (proc.stdout or b"").decode("utf-8", "replace").strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return 127, repr(exc)


def side_unit_name(port):
    """端口 → 用户单元名。目录名去掉 fnos-tv- 前缀就是单元实例名。"""
    spec = LOCAL_BACKENDS.get(int(port or 0))
    if not spec:
        return ""
    name = spec[0].rstrip("/").rsplit("/", 1)[-1]
    return "fntv-side@%s.service" % name.replace("fnos-tv-", "")


def _unit_active(unit):
    rc, _ = _user_systemctl("is-active", "--quiet", unit)
    return rc == 0


def backend_pids_on(port):
    """（保留）反查正在监听 127.0.0.1:port 的进程 pid。

    2.7.83 后端的生命周期归 systemd，回收只发 stop，不再需要反查 pid；
    这个函数留着给诊断脚本用（面板「环境状态」查端口被谁占着时仍有用），
    业务路径上不要再调它。

    为什么不用 `ss -ltnp`：电视桌面以会话用户身份运行，`-p` 只显示自己名下
    的进程，可一旦后端是 root 或别的用户起的就看不出 pid。所以直接读
    /proc/net/tcp{,6} 拿 socket inode，再扫 /proc/<pid>/fd 找 socket:[inode]
    ——只需要「能读自己的 /proc」，不依赖任何权限提升。读不到（进程属于
    别人）就返回空列表，调用方按「没找到」处理。
    """
    inodes = set()
    for name in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            with open(name, encoding="ascii", errors="replace") as fh:
                next(fh, None)                     # 跳过表头
                for line in fh:
                    f = line.split()
                    # f[1]=local_address(hexip:hexport) f[3]=st f[9]=inode
                    if len(f) < 10 or f[3] != "0A":    # 0A = TCP_LISTEN
                        continue
                    try:
                        if int(f[1].rsplit(":", 1)[1], 16) != int(port):
                            continue
                    except (IndexError, ValueError):
                        continue
                    if f[9] not in ("", "0"):
                        inodes.add(f[9])
        except OSError:
            continue
    if not inodes:
        return []
    want = {"socket:[%s]" % i for i in inodes}
    pids = []
    try:
        entries = os.listdir("/proc")
    except OSError:
        return []
    for ent in entries:
        if not ent.isdigit():
            continue
        fddir = "/proc/%s/fd" % ent
        try:
            for fd in os.listdir(fddir):
                try:
                    if os.readlink(os.path.join(fddir, fd)) in want:
                        pids.append(int(ent))
                        break
                except OSError:
                    continue
        except OSError:
            continue
    return pids




# ------------------------------------------------------------ 原生应用收尸
#
# 一次只允许一个原生应用活着（type: native 的入口会 hide() 启动器、独占屏幕）。
# 但有两种情况会留下「孤儿窗口」：① 启动器自己重启（升级、看门狗拉起）时，正在
# 跑的应用不会跟着退，新主页就盖在它上面；② 应用崩溃/被 SIGKILL 留下半死状态。
#
# 孤儿窗口的后果是双份的，而且都很显眼：
#   - 它还在后台放声音。红果TV 实测：退出后仍在自动下一集，声音从黑着的屏幕里出来；
#   - 启动器每次 hide()（进别的原生应用）或某个应用窗口销毁时，这张旧窗口会被露
#     出来。用户看到的就是「进/退任何应用都闪一下红果TV 首页」——从一帧到一秒。
#
# 所以启动器必须自己收尸：启动时、进新应用前、应用退出后各收一次。

# 「像电视桌面里的原生应用」的判据：入口一定落在应用中心目录，或 /usr/local/bin
# 下的启动壳。两个前缀都要写：
#   /usr/local/bin/fn-      第三方/老式壳（fn-hongguo-tv-run、fn-music-tv-run）
#   /usr/local/bin/fnos-tv- 随本包分发的原生应用（fnos-tv-media[-run]、
#                           fnos-tv-live-native.py）
# 只写 fn- 会漏掉 fnos-tv-*（"fnos" 不是 "fn-"），只写 fnos-tv- 会漏掉第三方壳。
# 这样既不会误伤系统进程，也不会误伤 mpv（在 /usr/bin/mpv）。
NATIVE_APP_MARKERS = ("/@appcenter/", "/usr/local/bin/fn-", "/usr/local/bin/fnos-tv-")
NATIVE_APP_NOT = ("fnos-tv-launcher", "fnos-tv-session",
                  "qtwebengineprocess", "/usr/bin/mpv", "/vendor/bin/mpv")


def _tool(name):
    """优先用随包 vendor 里的命令，避免依赖目标机 apt 装过的工具。"""
    vendor = os.environ.get("FNOS_TV_VENDOR") or ""
    if vendor:
        cand = os.path.join(vendor, "bin", name)
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    found = shutil.which(name)
    return found or ("/usr/bin/" + name)

# 桌面自己会拉起的那几个原生应用的可执行文件名。用来抓「窗口已经没了、进程
# 还在跑」的残留——它们扫不到窗口，但占着单实例锁，下次进同一个应用会直接
# 退出，表现为「点了没反应」。
# 不能用 NATIVE_APP_MARKERS 去扫 /proc：`/@appcenter/` 会把 quarkdrive、
# handnas 这些常驻服务全算进来，一收就是事故。
NATIVE_APP_CMDS = ("fnos-tv-media-run", "fnos-tv-live-native",
                   "fn-hongguo-tv-run", "fn-music-tv-run")


def native_app_cmds(apps=()):
    """已知原生应用的 basename 集合：内置几个 + catalog 里 type=native 的 cmd。"""
    names = set(NATIVE_APP_CMDS)
    for app in apps or ():
        try:
            if str(app.get("type") or "") != "native":
                continue
            cmd = str(app.get("cmd") or "").strip()
            if cmd:
                names.add(os.path.basename(cmd.split()[0]))
        except (AttributeError, TypeError, IndexError):
            continue
    return names


def _proc_cmdline(pid):
    """读 /proc/<pid>/cmdline（空格连接）；读不到返回空串（已退出或无权限）。"""
    try:
        with open("/proc/%d/cmdline" % int(pid), "rb") as fh:
            return fh.read().replace(b"\0", b" ").decode("utf-8", "replace").strip()
    except (OSError, TypeError, ValueError):
        return ""


def is_native_app_pid(pid, own_pid=None):
    """这个 pid 是不是「本桌面里的一个原生应用」。

    启动器自己、QtWebEngine 的渲染/GPU 进程、mpv 都排除掉：前两个是自家的，
    mpv 属于应用（应用退出时自己收，收不掉时由 reap 按 --wid 补刀）。
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0 or (own_pid is not None and pid == int(own_pid)):
        return False
    cmd = _proc_cmdline(pid)
    if not cmd:
        return False
    low = cmd.lower()
    for bad in NATIVE_APP_NOT:
        if bad in low:
            return False
    return any(m in cmd for m in NATIVE_APP_MARKERS)


def pid_alive(pid):
    """进程还活着吗。僵尸算死：等着被 init 收尸的进程已经不再占屏幕/占音频了，
    把它算成「还活着」只会让收尸逻辑白白升级到 SIGKILL 并报一次假失败。"""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:                   # kill(0)/kill(-1) 会打到整个进程组，绝不能这么问
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:
        with open("/proc/%d/stat" % pid, "rb") as fh:
            raw = fh.read().decode("utf-8", "replace")
        # 格式：pid (comm) state ...；comm 里可能有空格/括号，取最后一个 ')' 之后
        return raw[raw.rindex(")") + 2:][:1] != "Z"
    except (OSError, ValueError, IndexError):
        return True


def x_visible_windows():
    """当前可见（已 map）的顶层窗口 id 列表；xdotool 不可用就返回空。"""
    try:
        out = subprocess.run(["xdotool", "search", "--onlyvisible", "--name", "."],
                             capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return []
    return [w.strip() for w in (out.stdout or "").split() if w.strip().isdigit()]


def x_window_pid(win):
    """窗口的 _NET_WM_PID；没有这个属性（或已销毁）返回 0。"""
    try:
        out = subprocess.run(["xprop", "-id", str(win), "_NET_WM_PID"],
                             capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return 0
    m = re.search(r"=\s*(\d+)", out.stdout or "")
    return int(m.group(1)) if m else 0


def stale_native_windows(own_pid, keep_pids=()):
    """还留在屏幕上、但不属于当前应用的原生窗口：[(winid, pid)]。"""
    keep = {int(p) for p in keep_pids if p}
    out = []
    for win in x_visible_windows():
        pid = x_window_pid(win)
        if not pid or pid == int(own_pid) or pid in keep:
            continue
        if not is_native_app_pid(pid, own_pid):
            continue
        out.append((win, pid))
    return out


def _pids_with_arg(needle):
    """扫 /proc 找命令行里含 needle 的进程（用来补刀应用的 mpv 子进程）。"""
    found = []
    try:
        entries = os.listdir("/proc")
    except OSError:
        return found
    for ent in entries:
        if not ent.isdigit():
            continue
        if needle in _proc_cmdline(ent):
            found.append(int(ent))
    return found


def _mpv_window_id(cmd):
    """`mpv --wid=123` 里的窗口 id；不是嵌在窗口里的 mpv 返回 0。"""
    m = re.search(r"--wid=(\d+)", cmd or "")
    return int(m.group(1)) if m else 0


def orphan_mpv_pids():
    """扫描本桌面应用留下的 mpv（直播 / 影视 TV / 红果这类第三方壳）。

    不能用「可见窗口」判断：应用窗口已经销毁、mpv 的 --wid 子窗口还在时，
    xdotool 找不到它，原来的收尸逻辑就漏掉了，结果退出应用后声音/画面还在。
    这里按命令行里独有的 IPC socket 标记精确识别，只收自家应用，不误伤系统 mpv。

    `--wid=` 是第三条判据（真机 2026-12-03）：mpv 嵌在应用窗口里，桌面已经
    在前台、那个宿主窗口却不在可见列表里，就说明宿主已经退了，mpv 是孤儿。
    这比 socket 名字可靠——第三方壳（红果TV）的 socket 叫
    `fn-hongguo-tv-mpv-<pid>`，不在任何一家内置应用的命名规则里，只认名字
    永远漏；而 `--wid` 是应用把自己的窗口 id 交给 mpv 这个动作本身留下的痕迹。
    宿主窗口还在可见列表里时绝不动它（正在播）。
    """
    found = []
    try:
        entries = os.listdir("/proc")
    except OSError:
        return found
    # 可见窗口只问一次：每个带 --wid 的 mpv 都要对一遍，逐个跑 xdotool
    # 会在退出那一下多花几百毫秒，用户感知就是「按了返回，桌面卡了一下」。
    try:
        visible = {int(w) for w in x_visible_windows() if str(w).isdigit()}
    except (TypeError, ValueError):
        visible = set()
    for ent in entries:
        if not ent.isdigit():
            continue
        cmd = _proc_cmdline(ent)
        if not cmd:
            continue
        if not (cmd.startswith("/usr/bin/mpv ") or cmd.startswith("mpv ")
                or "/vendor/bin/mpv " in cmd):
            continue
        # 三个来源：
        #   native-live-*        —— 直播原生窗口自己起的 mpv
        #   fn-media-tv-mpv-*    —— 影视TV 原生播放
        #   fnos-tv-ov-*.sock    —— 叠层播放器（OverlayPlayer）的 IPC socket
        # 最后这个原来漏了：真机 2026-11-30，启动器崩一次（F8 语音浮层
        # NameError）后，叠层 mpv 变成孤儿一直压在桌面上，还挡着按键。
        if ("native-live-" in cmd or "fn-media-tv-mpv-" in cmd
                or "fnos-tv-ov-" in cmd):
            found.append(int(ent))
            continue
        # 宿主窗口已经不在可见列表里 → 嵌着它的应用早退了，mpv 还在放。
        wid = _mpv_window_id(cmd)
        if wid and wid not in visible:
            found.append(int(ent))
    return found


def terminate_pids(pids, grace=1.2, step=0.15):
    """SIGTERM → 等 grace 秒 → 还活着就 SIGKILL。返回最终仍活着的 pid。"""
    pids = [int(p) for p in pids if p]
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    waited = 0.0
    alive = [p for p in pids if pid_alive(p)]
    while alive and waited < grace:
        time.sleep(step)
        waited += step
        alive = [p for p in alive if pid_alive(p)]
    for pid in alive:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    time.sleep(min(step, 0.1))
    return [p for p in pids if pid_alive(p)]


def orphan_native_app_pids(own_pid, keep_pids=(), cmd_names=()):
    """命令行长成自家原生应用、但已经没有窗口的残留进程。

    被 hide() 掉窗口、崩在窗口销毁之前、或者是从终端手动起的那一份，都还在
    跑、还握着单实例锁，但 x_visible_windows 里一个字都看不到，老收尸逻辑
    就漏了。这里按命令行里的可执行文件全路径精确认，只认桌面的这几个应用，
    不碰系统服务。
    """
    names = set(cmd_names or ()) or set(NATIVE_APP_CMDS)
    keep = set()
    for p in keep_pids:
        try:
            keep.add(int(p))
        except (TypeError, ValueError):
            continue
    out = []
    try:
        entries = os.listdir("/proc")
    except OSError:
        return out
    for ent in entries:
        if not ent.isdigit():
            continue
        pid = int(ent)
        if pid == own_pid or pid in keep:
            continue
        cmd = _proc_cmdline(pid)
        if not cmd:
            continue
        hit = False
        for tok in cmd.split():
            # 不要求绝对路径（真机 2026-12-03）：红果TV 的壳是脚本里
            # `cd /var/apps/hongguotv/target && ./bin/fn-hongguo-tv-run` 起的，
            # 命令行里是相对路径，只认 `/` 开头的 token 就一个都匹配不上，
            # 于是「退出应用后整条链路还在后台跑」永远收不掉。按 basename
            # 精确比，名字来自 catalog 与内置清单，不会碰到系统进程。
            if os.path.basename(tok) in names:
                hit = True
                break
        if not hit:
            continue
        if not pid_alive(pid):
            continue
        out.append(pid)
    return out


def _proc_children_map():
    """{ppid: [pid...]}，一次扫完 /proc/*/stat。

    专门扫一遍而不是对每个候选 pid 读 /proc/<pid>/task/<pid>/children：
    后者只能看到「还是它儿子」的进程，壳被 SIGTERM 之后孙辈会被 init 收养，
    到时候再顺着 children 找就断了。先拿全量父子表，一次算清楚整棵树。
    """
    kids = {}
    try:
        entries = os.listdir("/proc")
    except OSError:
        return kids
    for ent in entries:
        if not ent.isdigit():
            continue
        try:
            with open("/proc/%s/stat" % ent, "rb") as fh:
                raw = fh.read().decode("utf-8", "replace")
        except OSError:
            continue
        # comm 里可能有空格和括号，取最后一个 ')' 之后才是 state/ppid
        try:
            rest = raw[raw.rindex(")") + 2:].split()
            ppid = int(rest[1])
        except (ValueError, IndexError):
            continue
        kids.setdefault(ppid, []).append(int(ent))
    return kids


def tree_pids(pid, kids=None):
    """pid 及其全部后代（含被 init 收养前那一层的快照）。"""
    kids = kids if kids is not None else _proc_children_map()
    out, stack = [], [int(pid)]
    seen = set()
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        out.append(cur)
        stack.extend(kids.get(cur, ()))
    return out


_UNCLUTTER = {"proc": None}


def set_unclutter(enabled):
    """开/关「2 秒不动就藏光标」。

    触控板模式必须关：手机那头每划一下鼠标就动一下、然后停在那儿看屏幕，
    unclutter 两秒就把箭头收了，用户看到的是「划了没反应」。退出触控板再
    拉起来（手机端发 pointer_mode=off）。
    """
    proc = _UNCLUTTER.get("proc")
    if not enabled:
        if proc is not None:
            try:
                proc.terminate()
                # 收一下尸：不 wait 会留一个 <defunct>，`pgrep unclutter` 照样
                # 数得到它，下次排查「到底停没停」又会被这个假信号带偏。
                proc.wait(1.0)
            except Exception:
                pass
            _UNCLUTTER["proc"] = None
        return False
    if proc is not None and proc.poll() is None:
        return True
    unclutter_bin = _tool("unclutter")
    if not os.path.exists(unclutter_bin):
        return False
    try:
        _UNCLUTTER["proc"] = subprocess.Popen(
            [unclutter_bin, "-idle", "2", "-root"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True)
        return True
    except Exception:
        return False


def reap_stale_native_apps(own_pid, keep_pids=(), log=None, cmd_names=()):
    """收掉残留在屏幕上的其它原生应用（含它起的 mpv）。返回被杀掉的 pid 列表。"""
    wins = stale_native_windows(own_pid, keep_pids)
    orphans = orphan_native_app_pids(own_pid, keep_pids, cmd_names)
    if not wins and not orphans:
        return []
    if orphans and log:
        log("收尸：无窗口残留进程 %s" % (orphans,))
    pids = sorted({p for _w, p in wins} | set(orphans))
    extra = []
    for win, _pid in wins:
        # 应用多半自己会停 mpv，但崩溃/被 KILL 时不会。按 --wid 精确定位，
        # 不要用 pkill mpv 这种宽匹配（会把正在播的那个也带走）。
        for mpv_pid in _pids_with_arg("--wid=%s" % win):
            if mpv_pid not in pids:
                extra.append(mpv_pid)
    # 杀掉的不只是一个可执行文件：第三方壳（红果TV）是一层 sh 套一层 node
    # 再套一层 python main.py，壳死了孙辈会被 init 收养继续跑，还握着单实例
    # 锁和 mpv。所以先把每个命中点的整棵子树摊开，一次全收。
    try:
        kids = _proc_children_map()
        tree = []
        for p in pids:
            tree.extend(tree_pids(p, kids))
        pids = sorted({p for p in pids + tree if p})
    except Exception:                                   # 收尸不能反过来把退出搞崩
        pass
    if log:
        log("收尸：窗口 %s → 进程 %s" % ([w for w, _ in wins], pids + extra))
    left = terminate_pids(pids + extra)
    if left and log:
        log("收尸后仍存活：%s" % (left,))
    return pids + extra


# ---------------------------------------------------------------- 屏幕休眠
#
# 需求（用户原话）：超过 10 分钟没有任何操作、也没有任何视频播放时关闭显示器，
# 有操作就恢复。
#
# 「关闭显示器」必须是真的关：`xset dpms force off` 让显卡 CRTC 停止输出，
# 显示器进待机、背光熄灭。**不能**画一个全屏黑窗口冒充——那样背光照样亮着，
# 面板功耗一点没省，从外面看却「像是关了」。两者在截图里都可能一片黑，
# 唯一的硬区别在 /sys/class/drm/card*-*/dpms：真关是 Off，画黑窗仍是 On。

SCREEN_IDLE_SEC = int(os.environ.get("FNOS_TV_SCREEN_IDLE_SEC") or 600)
# 面板「桌面息屏」存这里（面板也是这份路径）：单独的小 json、0644，桌面用户读得到。
# 不能存 desktop.conf —— 那份是 root 0600，启动器读它会被权限挡回来。
SCREEN_CONF = os.environ.get("FNOS_TV_SCREEN_CONF") or "/usr/local/share/fnos-tv/screen.json"
# 按 mtime 缓存重读：面板改完，下一次 tick（10 秒内）就按新值判，不用重启桌面。
_SCREEN_IDLE_CACHE = {"stamp": None, "sec": SCREEN_IDLE_SEC}


def desktop_conf_screen_idle():
    """当前生效的息屏阈值（秒），0 = 不自动关屏。

    优先级：环境变量 FNOS_TV_SCREEN_IDLE_SEC > screen.json > 默认 600。
    环境变量只给排障用（临时钉住一个值），面板改的是 screen.json。
    """
    if os.environ.get("FNOS_TV_SCREEN_IDLE_SEC"):
        return SCREEN_IDLE_SEC
    try:
        stamp = os.stat(SCREEN_CONF).st_mtime_ns
    except OSError:
        return _SCREEN_IDLE_CACHE["sec"]
    if stamp == _SCREEN_IDLE_CACHE["stamp"]:
        return _SCREEN_IDLE_CACHE["sec"]
    sec = _SCREEN_IDLE_CACHE["sec"]
    try:
        with open(SCREEN_CONF, encoding="utf-8") as fh:
            sec = max(0, min(int(json.load(fh).get("idle_sec")), 7200))
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    _SCREEN_IDLE_CACHE.update(stamp=stamp, sec=sec)
    return sec
# 网页「有没有视频在播」的探测结果最多信这么久。超过就说明 runJavaScript 的
# 回调早停了（页面卡死、视图正在销毁），旧值不能继续当成「在播」——否则屏幕
# 永远不会关。取值远大于 10 秒的 tick 周期，正常探测不会误判。
PAGE_MEDIA_TTL = 60.0


class _XSSInfo(ctypes.Structure):
    """XScreenSaverInfo（X11/extensions/scrnsaver.h）的镜像。

    字段顺序/类型必须与 C 完全一致，错一个就是读到垃圾值：
      Window window; int state; int kind;
      unsigned long til_or_since; unsigned long idle; unsigned long eventMask;
    """

    _fields_ = [("window", ctypes.c_ulong),
                ("state", ctypes.c_int),
                ("kind", ctypes.c_int),
                ("til_or_since", ctypes.c_ulong),
                ("idle", ctypes.c_ulong),
                ("eventMask", ctypes.c_ulong)]


_XSS = {"state": "init", "dpy": None, "root": 0, "x11": None, "xss": None}


def _xss_open():
    """惰性打开一条独立的 X 连接查空闲时间。失败只记一次，之后不再重试。"""
    if _XSS["state"] == "ok":
        return True
    if _XSS["state"] == "bad":
        return False
    try:
        x11 = ctypes.CDLL("libX11.so.6")
        xss = ctypes.CDLL("libXss.so.1")
        x11.XOpenDisplay.restype = ctypes.c_void_p
        x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x11.XDefaultRootWindow.restype = ctypes.c_ulong
        x11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        x11.XQueryExtension.restype = ctypes.c_int
        x11.XQueryExtension.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p,
            ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int)]
        xss.XScreenSaverQueryInfo.restype = ctypes.c_int
        xss.XScreenSaverQueryInfo.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(_XSSInfo)]
        dpy = x11.XOpenDisplay(None)
        if not dpy:
            _XSS["state"] = "bad"
            return False
        _op = ctypes.c_int(); _ev = ctypes.c_int(); _er = ctypes.c_int()
        # cage/Xwayland 的 X server 没有 MIT-SCREEN-SAVER 扩展：直接调用
        # XScreenSaverQueryInfo 只会在每次 tick 打一行 Xlib 警告并返回 0，
        # 导致空闲时间永远读不到、自动息屏永远不触发（2.7.204 真机）。
        # 先探测扩展，没有就退出本次连接，让调用方走启动器的输入活动计时。
        if not x11.XQueryExtension(dpy, b"MIT-SCREEN-SAVER",
                                   ctypes.byref(_op), ctypes.byref(_ev),
                                   ctypes.byref(_er)):
            try:
                x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
                x11.XCloseDisplay(dpy)
            except (OSError, AttributeError):
                pass
            _XSS["state"] = "bad"
            return False
        _XSS.update(state="ok", x11=x11, xss=xss, dpy=dpy,
                    root=x11.XDefaultRootWindow(dpy))
        return True
    except (OSError, AttributeError):
        _XSS["state"] = "bad"
        return False


def x_idle_ms():
    """X 层全局空闲毫秒数；读不到返回 None。

    为什么不用 Qt 自己记的「最后按键时间」：直播是独立进程，它在前台时
    启动器收不到任何按键，按本进程计时会把「正在看直播」当成无人使用。
    XScreenSaverQueryInfo 统计的是整个 X server 的输入事件，谁按都算数。
    """
    if not _xss_open():
        return None
    info = _XSSInfo()
    try:
        if not _XSS["xss"].XScreenSaverQueryInfo(
                _XSS["dpy"], _XSS["root"], ctypes.byref(info)):
            return None
    except Exception:
        return None
    return int(info.idle)


def dpms_state():
    """内核 DRM 侧的 dpms 状态（"On"/"Off"/...），读不到返回 None。

    只看已连接的输出。这是判断「真的关掉了」的唯一可靠依据：xset force off
    之后它是 Off，而全屏黑窗口时仍是 On。
    """
    for path in sorted(glob.glob("/sys/class/drm/card*-*/dpms")):
        try:
            with open(os.path.join(os.path.dirname(path), "status"),
                      encoding="ascii") as fh:
                if fh.read().strip() != "connected":
                    continue
            with open(path, encoding="ascii") as fh:
                return fh.read().strip()
        except OSError:
            continue
    return None


def screen_blanked_now():
    """屏幕现在是不是真的关着——读内核态，不读自己记的账。

    进程重启后内存里的 _screen_blanked 是空的，而屏幕可能本来是关的；
    不同步就会出现「按键唤不醒」或者「明明关着却以为亮着」。
    """
    return (dpms_state() or "").strip().lower() == "off"


def _cage_ctl_power(on):
    """让随包 cage 直接关/开 HDMI 输出（cage 持有 DRM master，包用户即可）。

    Xwayland 没有 DPMS 扩展，xset 在包用户 cage 会话里是空操作；cage 控制
    socket 由 tools/cage-src 的 ctl.c 提供，成功返回 True。
    """
    path = os.environ.get("FNTV_CAGE_CTL") or "/run/fntv/cage-ctl.sock"
    try:
        import socket as _socket
        with _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM) as s:
            s.settimeout(1.0)
            s.connect(path)
            s.sendall(b"on\n" if on else b"off\n")
            resp = s.recv(32)
        if resp.startswith(b"ok"):
            return True
        print("[tv] cage 控制 socket 返回异常：%r" % (resp,), flush=True)
        return False
    except OSError:
        return False


def set_dpms(on):
    """真开 / 真关显示器输出。"""
    # 新架构：cage 直接执行输出 disable/enable（DRM DPMS Off/On）。
    if _cage_ctl_power(on):
        return True
    # 旧 Xorg 会话兼容兜底（无 cage 控制 socket 时）。
    try:
        subprocess.run(["xset", "dpms", "force", "on" if on else "off"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=5)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def reset_x_saver():
    """把 X 的 screen saver 复位（deactivate）。

    为什么唤醒时一定要复位：X 的 saver 层不是独立的，它**会往 DPMS 层写一笔**。
    真机实测（2026-11-20，目标机 192.168.1.20，HDMI-A-1）：
        xset s activate  ->  saver=On，紧接着
                             /sys/class/drm/card1-HDMI-A-1/dpms 从 On 变 Off
    也就是说「关一次屏」在 X 内部是两层联动，只 force dpms on 而不复位 saver，
    会留下一个还处于激活态的 saver：下一次输入、下一次 tick 都可能再触发一遍，
    表现为「明明按了，屏幕又黑回去 / 要多按几下」。
    """
    try:
        subprocess.run(["xset", "s", "reset"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=5)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def disable_x_auto_blank():
    """关掉 X 自带的两套自动黑屏（DPMS 超时 + Screen Saver 超时），
    统一由启动器按「无操作 + 无视频」决定。

    X 的超时只认输入事件：看两小时电影一直不碰遥控器，屏幕照样黑 —— 这正是
    必须接管的原因。但接管必须**接管干净**：

    · `xset dpms 0 0 0` 只把 DPMS 的三个超时设 0（表示不自动触发该状态，
      不是「立刻」）。DPMS 扩展仍然可用，所以 set_dpms() 的 force on/off 照常有效。
    · 但只做这一条是**不够的**：`xset q` 里 Screen Saver 段原本是
      `prefer blanking: yes  timeout: 600  cycle: 600`，闲置 10 分钟照样激活
      saver，而 saver 激活会连带把 DPMS 打成 Off（见 reset_x_saver 的实测）。
      于是关屏变成「saver + DPMS」两层同时生效，恢复却只解一层 —— 这就是
      「唤醒要按好几下」的来源。`xset s off` 把 timeout 清零、state 变成
      Disabled，只留启动器这一层。
    · `xset s off` 不影响 x_idle_ms()：真机实测关掉 saver 之后
      XScreenSaverQueryInfo 的 idle 仍在正常增长（26.9s -> 31.0s），
      所以「最后操作时间」这个判据不受影响。

    返回值只反映 DPMS 那一条是否成功（saver 那一条失败也不致命：最多退化成
    「两层」的旧行为，不会把关屏搞坏）。
    """
    ok = False
    try:
        subprocess.run(["xset", "dpms", "0", "0", "0"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=5)
        ok = True
    except (OSError, subprocess.SubprocessError):
        ok = False
    try:
        subprocess.run(["xset", "s", "off"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=5)
    except (OSError, subprocess.SubprocessError):
        pass
    return ok


# 旧名保留：1.9.66 及以前的测试与排障脚本按这个名字调用。
disable_x_dpms_timer = disable_x_auto_blank


SCREEN_MIN_WIDTH = 320
SCREEN_MIN_HEIGHT = 200


def valid_screen_geometry(geo):
    """Qt 看到的屏幕尺寸是否可用于铺桌面。

    Xorg 在 HDMI 未接入/未点亮时启动，会建一个无 CRTC 的 1024x768 假屏幕；
    等显示器后来接入，Qt 6 的 XCB 插件在 RandR monitor 列表为空时会给出
    geometry=0x0 的假 QScreen。把这个 0x0 直接交给 setGeometry()/resize()，
    X 窗口会缩成 2x2（只剩边框），整屏就成灰底/控制台画面了。
    """
    try:
        return bool(geo is not None
                    and geo.width() >= SCREEN_MIN_WIDTH
                    and geo.height() >= SCREEN_MIN_HEIGHT)
    except (AttributeError, TypeError, RuntimeError):
        return False


def display_output_ready():
    """是否至少有一路 connected 的 DRM 输出处于 enabled。"""
    try:
        for status_path in sorted(glob.glob("/sys/class/drm/card*-*/status")):
            try:
                with open(status_path, encoding="ascii") as fh:
                    if fh.read().strip() != "connected":
                        continue
                enabled_path = os.path.join(
                    os.path.dirname(status_path), "enabled")
                with open(enabled_path, encoding="ascii") as fh:
                    if fh.read().strip() == "enabled":
                        return True
            except OSError:
                continue
    except OSError:
        pass
    return False


def display_status_needs_enable():
    """内核里已有 connected 输出、但没有任何一路 enabled（X 没把 CRTC 点起来）。"""
    connected_any = False
    try:
        for status_path in sorted(glob.glob("/sys/class/drm/card*-*/status")):
            try:
                with open(status_path, encoding="ascii") as fh:
                    if fh.read().strip() != "connected":
                        continue
                connected_any = True
                enabled_path = os.path.join(
                    os.path.dirname(status_path), "enabled")
                with open(enabled_path, encoding="ascii") as fh:
                    if fh.read().strip() == "enabled":
                        return False
            except OSError:
                continue
    except OSError:
        pass
    return connected_any


def parse_xrandr_outputs(text):
    """解析 xrandr --query 输出，返回每个输出的连接/激活状态。"""
    outputs = []
    cur = None
    for line in (text or "").splitlines():
        if line and not line[0].isspace():
            parts = line.split()
            if len(parts) >= 2 and parts[1] in ("connected", "disconnected"):
                cur = {
                    "name": parts[0],
                    "connected": parts[1] == "connected",
                    "active": bool(re.search(
                        r"\b\d+x\d+\+\d+\+\d+\b", line)),
                    "current_mode": False,
                    "preferred": None,
                }
                outputs.append(cur)
            else:
                cur = None
            continue
        if cur is None:
            continue
        s = line.strip()
        if not s or " " not in s:
            continue
        tok = s.split()[0]
        if not re.match(r"^\d+x\d+$", tok):
            continue
        if "*" in s:
            cur["current_mode"] = True
        if "+" in s and cur["preferred"] is None:
            cur["preferred"] = tok
    for out in outputs:
        out["active"] = bool(out["active"] and out["current_mode"])
    return outputs


def ensure_display_outputs(log=print):
    """把 connected 但没激活的输出用 xrandr --auto 点亮。

    Xorg 在显示器没接上时启动：开机后 X 只建了 1024x768 的假 frame buffer，
    之后显示器接入（内核 detected connected）Xorg 不会自动给 CRTC 配模式，
    输出一直停在 enabled=disabled，显示器只能显示控制台。这里按 xrandr 的
    实际状态把这种输出自动点起来（优先 --auto，不行就试 preferred mode）。
    """
    try:
        q = subprocess.run(["xrandr", "--query"], capture_output=True,
                           text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return False
    if q.returncode != 0:
        return False
    outputs = parse_xrandr_outputs(q.stdout)
    if any(o["connected"] and o["active"] for o in outputs):
        return False
    targets = [o for o in outputs
               if o["connected"] and not o["active"]]
    if not targets:
        return False
    recovered = False
    for out in targets:
        name = out["name"]
        cmds = [["xrandr", "--output", name, "--auto"]]
        if out["preferred"]:
            cmds.append(["xrandr", "--output", name,
                         "--mode", out["preferred"]])
        for cmd in cmds:
            try:
                r = subprocess.run(cmd, capture_output=True, text=True,
                                   timeout=8)
            except (OSError, subprocess.SubprocessError):
                continue
            if r.returncode == 0:
                recovered = True
                if callable(log):
                    try:
                        log("输出 %s 已自动启用（%s）" % (name, " ".join(cmd[1:])))
                    except Exception:
                        pass
                break
    return recovered


# 页面里有没有「正在播」的媒体。currentTime>0 是防加载瞬间误判为播放。
MEDIA_PLAYING_JS = (
    "(function(){"
    "  var els=document.querySelectorAll('video,audio');"
    "  for(var i=0;i<els.length;i++){"
    "    var m=els[i];"
    "    if(!m.paused && !m.ended && m.readyState>=2 && m.currentTime>0)"
    "      return true;"
    "  }"
    "  return false;"
    "})()"
)


def apply_tv_background(widget):
    """给页面铺 TV 背景图：首页与「全部应用」用完全相同的画法。

    背景永远是「按窗口宽度铺满 16:9、垂直居中」：不同分辨率下背景相对卡片
    的比例一致（卡片行对齐背景中线）。
    """
    if getattr(widget, "_bg_ready", False):
        return
    bg_path = os.path.join(TV_ASSETS, "bg.jpg")
    widget._bg = QPixmap(bg_path) if os.path.exists(bg_path) else QPixmap()
    widget._bg_cache = None
    widget._bg_cache_size = None
    # 首页是 QWidget 栅格绘制（不是 GPU 场景图）。背景图如果每帧都用
    # SmoothPixmapTransform 缩放整张 4K JPEG，一次焦点重绘就能吃掉一个核；
    # 这里按窗口尺寸预缩放一次并缓存，paintEvent 只做一次 drawPixmap。
    widget.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
    widget.setAutoFillBackground(False)

    def _paint(event, w=widget):
        painter = QPainter(w)
        painter.fillRect(w.rect(), QColor("#141518"))
        if not w._bg.isNull():
            draw_w = w.width()
            draw_h = int(draw_w * 9 / 16)
            y = (w.height() - draw_h) // 2
            key = (draw_w, draw_h)
            if w._bg_cache is None or w._bg_cache_size != key:
                w._bg_cache = w._bg.scaled(
                    draw_w, draw_h,
                    Qt.AspectRatioMode.IgnoreAspectRatio,
                    Qt.TransformationMode.SmoothTransformation)
                w._bg_cache_size = key
            if not w._bg_cache.isNull():
                painter.drawPixmap(0, y, w._bg_cache)
        painter.end()

    widget.paintEvent = _paint
    widget._bg_ready = True


def make_tile_icon(name, color, icon_file=None):
    """优先用飞牛桌面自带的图标文件；没有才退回首字方块。"""
    if icon_file:
        path = (icon_file if os.path.isabs(icon_file)
                else os.path.join(TV_ASSETS, icon_file))
        if os.path.exists(path):
            ic = QIcon(path)
            if not ic.isNull():
                return ic
    size = 128
    pm = QPixmap(size, size)
    pm.fill(QColor(color))
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QColor("#ffffff"))
    f = QFont()
    f.setPixelSize(64)
    f.setBold(True)
    p.setFont(f)
    p.drawText(pm.rect(), Qt.AlignmentFlag.AlignCenter, name[:2])
    p.end()
    return QIcon(pm)


# ---------------------------------------------------------------- 网页

def icon_for_size(icon, px):
    """把图标缩放到目标像素后再交给按钮。

    为什么必须做：QIcon(文件) 的 availableSizes() 只有源图尺寸（我们自带的
    图标是 198x198）。按钮的 iconSize 设成 413（4K 下 unit）时，Qt 会按
    actualSize() 只用 198 绘制，不会自动放大 —— 结果就是「卡片按比例放大了，
    图标却没放大」，分辨率越高图标相对越小。这里显式生成目标尺寸的 pixmap。
    """
    try:
        px = max(1, int(round(px)))
        pm = icon.pixmap(QSize(px, px))
        if pm.isNull():
            return icon
        # QIcon 只会缩小、不会放大源图（198px 的图标在 4K 下仍按 198 画），
        # 这里自己补一次放大，保证实际绘制尺寸 == 设计尺寸。
        if pm.width() != px or pm.height() != px:
            pm = pm.scaled(px, px,
                           Qt.AspectRatioMode.KeepAspectRatio,
                           Qt.TransformationMode.SmoothTransformation)
        return QIcon(pm)
    except (AttributeError, TypeError, ValueError):
        return icon


def make_open_interceptor():
    """把 window.open 改写为当前页跳转（kiosk 无多窗口）。

    真机实测：createWindow 返回 self 时，影视登录页 open→赋址两步
    会把视图留在 about:blank（SPA 拿到的 window 引用与 Qt 复用行为
    相互踩踏）。改为文档创建时注入脚本直接改写 window.open，
    新窗口请求一律变成 location.assign，行为确定，Esc 语义不变。"""
    js = """(function() {
    window.open = function(url, name, features) {
        try {
            if (url && url !== "about:blank") { window.location.assign(url); }
        } catch (e) {}
        return {
            closed: false,
            opener: window,
            document: { write: function(){}, writeln: function(){}, close: function(){} },
            focus: function(){}, blur: function(){}, close: function(){},
            postMessage: function(){},
            addEventListener: function(){}, removeEventListener: function(){}
        };
    };
    })();"""
    script = QWebEngineScript()
    script.setSourceCode(js)
    script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
    script.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
    script.setRunsOnSubFrames(True)
    return script


# 应用页方向键兜底导航：基于元素的真实屏幕位置计算上下左右下一个焦点。
# 很多 TV 页面的方向键导航只在局部循环（比如只在右上角几个按钮间），
# 导致大部分按钮选不到。这里在页面内拦截方向键，按元素空间位置
# 循环移动焦点，并给当前选中元素加明显的蓝色高亮边框，让遥控器用户
# 一眼看出选中了哪里。
# OK/Return 仍由启动器路由：输入框唤出键盘，其余传给网页确认/勾选。



class TvCookieBridge(QObject):
    """进程内 cookie 桥：Qt cookieStore ↔ 本机 unix socket（0600）。

    审计 v2 F-14 的替代方案。以前相册/原生播放靠 `--remote-debugging-port`
    读浏览器 cookie，而 CDP 没有鉴权——本机任何账号连上就能读全部会话、
    导航页面、执行 JS。现在浏览器这边一个端口都不开：启动器自己在进程里
    用 Qt 的 cookieStore 读写，再把结果通过这个 socket 给同 UID 的后端。
    别的账号连不上（S_IFSOCK 0600 + I_IPC 由内核按 UID 校验）。

    协议（一行一个请求，一行一个应答）：
      GET <host>              -> OK <cookie header> / OK（空）
      PUT <host>\t<cookie>    -> OK <写入个数>
    """

    _readJob = pyqtSignal(object)
    _writeJob = pyqtSignal(object)

    def __init__(self, profile, path, read_fn=None, parent=None):
        super().__init__(parent)
        self._profile = profile
        self._path = path
        self._read_fn = read_fn      # 读走主窗口现有的 cookie 镜像（name -> value）
        self._srv = None
        self._readJob.connect(self._do_read)
        self._writeJob.connect(self._do_write)

    # ---- 后台线程：监听 ----
    def start(self):
        try:
            os.makedirs(os.path.dirname(self._path), mode=0o700, exist_ok=True)
            try:
                os.chmod(os.path.dirname(self._path), 0o700)
            except OSError:
                pass
            if os.path.exists(self._path):
                os.unlink(self._path)
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(self._path)
            os.chmod(self._path, 0o600)      # 只有本账号能连
            srv.listen(16)
            self._srv = srv
        except OSError as exc:
            print("[tv] cookie 桥启动失败：%r" % (exc,), flush=True)
            return False
        threading.Thread(target=self._accept_loop, name="ck-bridge", daemon=True).start()
        print("[tv] cookie 桥就绪：%s" % self._path, flush=True)
        return True

    def _accept_loop(self):
        while True:
            try:
                conn, _ = self._srv.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(conn,),
                             name="ck-conn", daemon=True).start()

    def _handle(self, conn):
        try:
            conn.settimeout(3.0)
            buf = b""
            while b"\n" not in buf and len(buf) < 65536:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                buf += chunk
            line = buf.split(b"\n")[0].decode("utf-8", "replace").strip()
            if line.startswith("GET "):
                job = {"host": line[4:].strip(), "box": {},
                       "event": threading.Event()}
                self._readJob.emit(job)
                job["event"].wait(2.0)
                parts = ["%s=%s" % (k, v) for k, v in job["box"].items()]
                conn.sendall(("OK " + "; ".join(parts) + "\n").encode())
            elif line.startswith("PUT "):
                host, _, header = line[4:].partition("\t")
                job = {"host": host.strip(), "header": header, "n": 0,
                       "event": threading.Event()}
                self._writeJob.emit(job)
                job["event"].wait(2.0)
                conn.sendall(("OK %d\n" % job["n"]).encode())
            else:
                conn.sendall(b"ERR\n")
        except Exception:
            pass
        finally:
            try:
                conn.close()
            except Exception:
                pass

    # ---- 主线程：真正碰 cookieStore ----
    @staticmethod
    def _ck_str(ba):
        # PyQt6 里 name()/value() 是 QByteArray，domain()/path() 是 str，
        # 两种都得认（混用会让「按域名过滤」永远不成立，读出来是空的）。
        if isinstance(ba, str):
            return ba
        try:
            return bytes(ba.data()).decode("latin-1")
        except Exception:
            return ""

    # ---- 本进程内可直接调用（必须是主线程）：供启动器自己读写用 ----
    def read_now(self, host):
        box = {}
        self._read_job({"host": host, "box": box})
        return box

    def write_now(self, host, header):
        return self._write_job({"host": host, "header": header, "n": 0})

    def _do_read(self, job):
        job["box"].update(self._read_job({"host": job["host"], "box": {}}))
        job["event"].set()

    def _do_write(self, job):
        job["n"] = self._write_job({"host": job["host"],
                                    "header": job["header"], "n": 0})
        job["event"].set()

    def _read_job(self, job):
        """读：直接用主窗口那份 cookie 镜像。

        不再自己 loadAllCookies 现读——实测这台机上 loadAllCookies 不触发
        cookieAdded，只有浏览器真的写入 cookie 时才有信号；主窗口
        `_setup_cookie_mirror()` 已经常驻监听并把 name->value 存好了，
        domain 过滤在这里没有意义（整机只有一个 NAS）。
        """
        host = job["host"]
        box = job["box"]
        if self._read_fn is None:
            return box
        try:
            for name, value in (self._read_fn(host) or {}).items():
                if name in ("ost", "osrt") and value:
                    box[name] = value
        except Exception:
            pass
        return box

    def _write_job(self, job):
        host = job["host"]
        store = self._profile.cookieStore()
        n = 0
        for part in (job["header"] or "").split(";"):
            part = part.strip()
            if not part or "=" not in part:
                continue
            name, _, value = part.partition("=")
            name, value = name.strip(), value.strip()
            if not name or not value:
                continue
            ck = QNetworkCookie()
            ck.setName(QByteArray(name.encode("latin-1", "ignore")))
            ck.setValue(QByteArray(value.encode("latin-1", "ignore")))
            ck.setDomain(host)
            ck.setPath("/")
            # 必须给过期时间：Qt 的 loadAllCookies 不回话「会话 cookie」
            # （实测不设过期时间，写完立刻读就是空的）。
            try:
                ck.setExpirationDate(QDateTime.currentDateTime().addSecs(
                    30 * 24 * 3600))
            except Exception:
                pass
            for setter in ("setSecure", "setHttpOnly"):
                try:
                    getattr(ck, setter)(True)
                except Exception:
                    pass
            try:
                store.setCookie(ck)          # Qt 6 的签名是 setCookie(cookie)
                n += 1
            except Exception:
                try:
                    store.setCookie(ck, QWebEngineCookieStore.CookieSource.FirstParty)
                    n += 1
                except Exception:
                    pass
        return n


class ElevatedOsd(QLabel):
    """置顶提示卡片：独立小窗口，能压在 mpv 叠层之上。

    播放 HEVC 时画面是 mpv 自己的窗口（_NET_WM_STATE_ABOVE），启动器窗口里的
    QLabel 一定被它盖住——「音量: 30%」「再按一次返回键退出应用」这类提示
    在播放时用户根本看不到。做成置顶小窗口（只占卡片大小，不铺满屏）即可。

    光有 WindowStaysOnTop 还不够，必须 X11BypassWindowManagerHint：原生应用
    （影视TV / 直播）的主窗口是 WM 管的 fullscreen，openbox 把 fullscreen
    放在最高层，ABOVE 层的普通顶层窗口压不上去——首页（启动器是普通无边框
    窗口）能看见提示，一进视频播放就「音量能调但没提示」，根因就在这里。
    绕过 WM 变 override-redirect 由我们自己叠层，X 里的顺序就只由
    xdotool windowraise 决定（直播的 OSD 在 1.9.63 已经这么做了）。

    注意：不能用「全屏 + 半透明背景」的做法——这台机器没有合成器，
    全屏 ARGB 窗口会直接显示成整屏黑（实测踩过）。
    """

    def __init__(self, host, font_px=34, pad="20px 60px"):
        super().__init__(None,
                         Qt.WindowType.Tool
                         | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint
                         | Qt.WindowType.X11BypassWindowManagerHint
                         | Qt.WindowType.WindowTransparentForInput
                         | Qt.WindowType.WindowDoesNotAcceptFocus)
        self._host = host
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setStyleSheet(
            "QLabel{background:rgba(0,0,0,200);color:#fff;font-size:%dpx;"
            "border-radius:14px;padding:%s}" % (font_px, pad))
        self.hide()

    def flash(self, text, ms=2000, y_ratio=0.5):
        """显示在屏幕指定高度（0=顶 1=底），ms<=0 表示不自动隐藏。"""
        try:
            self.setText(text)
            self.adjustSize()
            scr = self._host.screen().geometry()
            x = scr.x() + (scr.width() - self.width()) // 2
            y = scr.y() + int(max(0.0, min(1.0, y_ratio)) * (scr.height() - self.height()))
            self.move(x, y)
            self.show()
            self.raise_()
            try:      # X11：与 mpv 同属 ABOVE 层时按 raise 顺序决胜
                subprocess.run(["xdotool", "windowraise", str(int(self.winId()))],
                               timeout=2, capture_output=True)
            except (OSError, subprocess.SubprocessError):
                pass
            if ms > 0:
                QTimer.singleShot(ms, self.hide)
        except (RuntimeError, AttributeError):
            pass


AUTO_MUTE_MARK = "/tmp/fnos-tv-auto-mute"


def _auto_muted(ttl=20.0):
    """唤醒流程是否正处在自动静音窗口里（标记文件存在且够新）。"""
    try:
        if not os.path.exists(AUTO_MUTE_MARK):
            return False
        return time.time() - os.path.getmtime(AUTO_MUTE_MARK) < ttl
    except OSError:
        return False


class MuteBadge(QLabel):
    """静音常驻角标：静音时一直挂在右上角，取消静音才消失。

    为什么不复用 ElevatedOsd.flash：它 1.2 秒就自己藏了。「静音中」不是一次
    动作反馈，是一个持续状态 —— 用户放下遥控器之后还得知道现在没声是为什么。
    两级信息因此分开：flash 报「刚才按了什么」，这个角标报「现在是什么状态」。

    窗口属性与 ElevatedOsd 完全一致（override-redirect + ABOVE），否则一进
    mpv 全屏就被盖住，等于白做。另外 mpv 自己也是 ABOVE 层，同级之间谁后
    raise 谁在上，所以角标可见期间要定期 raise 一次。
    """

    RAISE_MS = 1500

    def __init__(self, host, font_px=36):
        super().__init__(None,
                         Qt.WindowType.Tool
                         | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint
                         | Qt.WindowType.X11BypassWindowManagerHint
                         | Qt.WindowType.WindowTransparentForInput
                         | Qt.WindowType.WindowDoesNotAcceptFocus)
        self._host = host
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        # 为什么是实色而不是半透明圆角：这台机器的 override-redirect 小窗口
        # 拿不到 ARGB visual —— WA_TranslucentBackground 设了也不透明，
        # setMask 也落不到 X 的 shape 上（两种都试过，截图里仍是直角黑块）。
        # 既然形状改不了，就把颜色收进体系：深蓝底 + 一圈细边，在首页那种
        # 蓝灰背景上像嵌进去的标签，在视频画面上也有轮廓，不至于是一块死黑。
        self.setStyleSheet(
            "QLabel{background:#1E2A35;color:#fff;font-size:%dpx;"
            "border:1px solid rgba(255,255,255,45);padding:12px 30px}" % font_px)
        self.setText("静音")
        self.hide()
        self._raise_timer = QTimer(self)
        self._raise_timer.setInterval(self.RAISE_MS)
        self._raise_timer.timeout.connect(self._keep_on_top)

    def _keep_on_top(self):
        if not self.isVisible():
            self._raise_timer.stop()
            return
        self.raise_()
        try:
            subprocess.run(["xdotool", "windowraise", str(int(self.winId()))],
                           timeout=2, capture_output=True)
        except (OSError, subprocess.SubprocessError):
            pass

    def set_state(self, on):
        """on=True 显示，False 隐藏。只做状态切换，不做文案动画。"""
        try:
            if not on:
                self._raise_timer.stop()
                self.hide()
                return
            self.adjustSize()
            scr = self._host.screen().geometry()
            margin = max(16, int(scr.width() * 0.03))
            self.move(scr.x() + scr.width() - self.width() - margin,
                      scr.y() + max(16, int(scr.height() * 0.05)))
            self.show()
            self._keep_on_top()
            if not self._raise_timer.isActive():
                self._raise_timer.start()
        except (RuntimeError, AttributeError):
            pass

    def follow(self):
        """按系统真实状态同步一次（静音可能被别的程序、别的按键改掉）。

        例外：语音唤醒流程为了听清指令会临时把整条输出压静音，那个标记
        文件在就说明「这几秒的静音不是用户按的」，角标不要跟着亮 —— 手动
        静音是持续状态，要提示；自动静音是一次内部动作，不能冒充成状态。
        """
        if _auto_muted():
            return
        state = tv_volume.muted()
        self.set_state(bool(state))


class VoiceOverlay(QWidget):
    """语音状态：屏幕底部一条会动的字，压在所有画面之上。

    窗口是全屏的，但用 setMask 把可见区域裁成一个胶囊：其余部分对 X11 来说
    不存在，不遮挡、不吃鼠标、不参与重绘。用户看到的就只是画面底下多了行字。

    透明底有两条路，开机时按有没有 compositor 自动选：

    - 有合成器（xcompmgr / picom）：走真 ARGB。窗口设 WA_TranslucentBackground，
      胶囊直接用半透明底色画，边缘是真抗锯齿，透明度也是真的 alpha。
    - 没有合成器：alpha 会被直接忽略、窗口黑成一块。退回去把胶囊背后的屏幕
      内容抓下来、缩小再放大当底（最便宜的模糊），再压一层半透明品牌色。
      窗口本身不透明，但看上去是块磨砂玻璃后面透出画面。
    """

    # 胶囊底色：背后画面之上再压一层品牌蓝灰。alpha 越小越"透"，也越考验
    # 文字对比度。
    #
    # 单一常数做不到两头讨好：深色画面（电影、夜景）压到 60 都很清楚、很"玻璃"，
    # 一遇到白底页面白字就糊成一片。所以改成按胶囊背后的平均亮度现算 ——
    # 深色底给下限、浅色底给上限，中间线性过渡。每显示一次算一次，几乎不耗。
    TINT_ALPHA_DARK = 62       # 背后很暗时的染色（最透）
    TINT_ALPHA_LIGHT = 176     # 背后很亮时的染色（保证白字能看清）
    TINT_ALPHA = 120           # 抓不到亮度时的兜底（旧实色版观感）
    WAYLAND_ALPHA = 132        # Wayland 真 ARGB 模式下的固定半透明浓度（约 52%）
    VOICE_OVERLAY_BIN = "/usr/local/bin/fnos-voice-overlay"

    @staticmethod
    def _has_compositor():
        """有没有合成器在跑。

        不看 `_NET_WM_CM_S0`：这台机器上 xcompmgr 1.1.8 干活但不设这个
        selection，实际 ARGB 照样能合成（实测过）。直接看进程更准。
        """
        for name in ("xcompmgr", "picom", "compton"):
            try:
                if subprocess.run(["pgrep", "-x", name],
                                  capture_output=True).returncode == 0:
                    return True
            except (OSError, subprocess.SubprocessError):
                pass
        return False

    def __init__(self, host):
        super().__init__(None,
                         Qt.WindowType.Tool
                         | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint
                         | Qt.WindowType.X11BypassWindowManagerHint
                         | Qt.WindowType.WindowTransparentForInput)
        self._host = host
        self._argb = self._has_compositor()
        # cage + Xwayland 没有 X 合成器，但 cage 自己是 Wayland 合成器：
        # 通过随包 fnos-voice-overlay 小程序用 Wayland ARGB 表面显示浮层，
        # 就能得到真透明 + 圆角，不再退化成不透明实色底条/黑矩形。
        self._wayland = (not self._argb) and self._wl_available()
        self._wl_proc = None
        self._wl_queue = None
        self._wl_thread = None
        self._wl_visible = False
        if self._wayland:
            self._targb = self.WAYLAND_ALPHA
        if self._argb:
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self._title = ""
        self._detail = ""
        self._tone = "listen"
        self._level = 0.0
        self._phase = 0.0
        self._born = 0.0
        self._tick = 0
        self._targb = self.TINT_ALPHA   # 本次显示用的染色浓度，按背后亮度算
        if self._wayland:
            self._targb = self.WAYLAND_ALPHA
        self._bg = None          # 抓来的模糊背景
        self._bg_key = None      # 背景对应的胶囊位置，位置/宽度变了要重抓
        # cage/Xwayland 无合成器时，整屏不透明窗口会把桌面/视频全部盖成黑；
        # 之前靠 setMask 裁胶囊，在这套 Xwayland 上实测没生效。改为「窗口只
        # 有胶囊那么大」：窗口本身紧贴胶囊，四个圆角位置用抓屏底色补齐，
        # 不依赖 shape mask，也不会遮挡胶囊之外的画面。
        self._screen_rect = QRect()
        self._scale = 1.0
        self._compact = False
        self._capsule_rect = QRect()
        self._target_geo = QRect()
        self._timer = QTimer(self)
        self._timer.setInterval(50)
        self._timer.timeout.connect(self._advance)
        self.hide()

    # ---- 尺寸
    def _u(self):
        return self._scale if self._scale > 0 else max(1.0, self.height() / 1080.0)

    def _f_title(self, u):
        f = QFont("Noto Sans CJK SC")
        f.setPixelSize(int(32 * u))
        f.setBold(True)
        return f

    def _f_detail(self, u):
        f = QFont("Noto Sans CJK SC")
        f.setPixelSize(int(21 * u))
        return f

    @staticmethod
    def _wl_available():
        """有没有可用的 Wayland 会话与随包浮层小程序。"""
        path = os.environ.get("FNTV_VOICE_OVERLAY") or VoiceOverlay.VOICE_OVERLAY_BIN
        if not (os.path.isfile(path) and os.access(path, os.X_OK)):
            return False
        wd = os.environ.get("WAYLAND_DISPLAY") or ""
        if not wd:
            return False
        if not os.path.isabs(wd):
            xdg = os.environ.get("XDG_RUNTIME_DIR") or ""
            if not xdg:
                return False
            wd = os.path.join(xdg, wd)
        return os.path.exists(wd)

    def _wl_spawn(self):
        path = os.environ.get("FNTV_VOICE_OVERLAY") or self.VOICE_OVERLAY_BIN
        try:
            proc = subprocess.Popen(
                [path], stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                close_fds=True)
            self._wl_proc = proc
            print("[voice] wayland 浮层已启动 pid=%d" % proc.pid, flush=True)
            return proc
        except (OSError, ValueError) as exc:
            print("[voice] wayland 浮层启动失败：%r" % (exc,), flush=True)
            return None

    def _wl_writer_loop(self):
        """后台线程把最新一帧写给 fnos-voice-overlay，绝不阻塞 GUI 线程。"""
        import struct
        magic = 0x4f564e46
        while True:
            frame = self._wl_queue.get()
            if frame is None:
                break
            w, h, data = frame
            for _ in range(2):
                proc = self._wl_proc
                if proc is None or proc.poll() is not None:
                    proc = self._wl_spawn()
                    if proc is None:
                        break
                try:
                    proc.stdin.write(struct.pack("<IIII", magic, w, h, len(data)))
                    proc.stdin.write(data)
                    proc.stdin.flush()
                    break
                except (BrokenPipeError, OSError, ValueError):
                    try:
                        proc.kill()
                    except OSError:
                        pass
                    self._wl_proc = None

    def _wl_render(self, transparent=False):
        r = self._capsule()
        w, h = r.width(), r.height()
        if w <= 0 or h <= 0:
            return None
        ss = 4  # 4x 超采样再缩回目标尺寸，消除圆角胶囊和圆形图标的边缘锯齿
        hi = QImage(w * ss, h * ss, QImage.Format.Format_ARGB32_Premultiplied)
        hi.fill(Qt.GlobalColor.transparent)
        if transparent:
            img = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
            img.fill(Qt.GlobalColor.transparent)
        else:
            p = QPainter(hi)
            try:
                p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
                p.scale(ss, ss)
                self._paint_content(p)
            finally:
                p.end()
            img = hi.scaled(w, h, Qt.AspectRatioMode.IgnoreAspectRatio,
                            Qt.TransformationMode.SmoothTransformation)
        ptr = img.constBits()
        ptr.setsize(img.sizeInBytes())
        return (w, h, bytes(ptr))

    def _wl_enqueue(self, transparent=False):
        frame = self._wl_render(transparent)
        if frame is None:
            return
        if self._wl_queue is None:
            self._wl_queue = queue.Queue(maxsize=2)
            self._wl_thread = threading.Thread(target=self._wl_writer_loop,
                                                daemon=True)
            self._wl_thread.start()
        try:
            self._wl_queue.put_nowait(frame)
        except queue.Full:
            try:
                self._wl_queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self._wl_queue.put_nowait(frame)
            except queue.Full:
                pass

    def _measure_capsule(self, u):
        """按屏幕尺寸算胶囊的全局矩形（不依赖当前窗口大小）。"""
        sr = self._screen_rect if self._screen_rect.isValid() else self._host.screen().geometry()
        w, h = sr.width(), sr.height()
        ico = 46 * u
        pad = 28 * u
        need = QFontMetrics(self._f_title(u)).horizontalAdvance(self._title)
        if self._detail:
            need = max(need, QFontMetrics(self._f_detail(u)).horizontalAdvance(self._detail))
        bw = ico + pad * 2 + need + 52 * u
        bw = min(bw, w * 0.86)
        bh = (92 if not self._detail else 108) * u
        x = (w - bw) / 2.0
        y = h - 112 * u - bh          # 贴底但让开字幕，别压内容
        return QRect(int(sr.x() + x), int(sr.y() + y), int(bw), int(bh))

    def _capsule(self):
        if self._capsule_rect.isValid():
            return QRect(self._capsule_rect)
        return self._measure_capsule(self._u())

    def _backdrop_rect(self):
        """要抓屏/模糊的本地矩形。

        - 无合成器紧凑窗口：窗口本身就是胶囊，直接覆整个窗口（含圆角外
          那几块像素，用抓到的桌面/视频原样垫着，看起来就是透明圆角）。
        - 有合成器 ARGB 整屏：比可见胶囊四周大 2px，让 1 bit mask 锯齿切在
          实色内部；现在 ARGB 也清掉 mask 了，仍保留 2px 避免边框抗锯齿贴边。
        """
        if self._compact:
            return QRect(0, 0, self.width(), self.height())
        r = self._capsule()
        return r.adjusted(-2, -2, 2, 2)

    def _relayout(self):
        """按当前屏幕尺寸和是否有合成器，摆好整屏/紧凑窗口。"""
        try:
            screen = self._host.screen() or QApplication.primaryScreen()
            sr = screen.geometry()
        except Exception:
            sr = self._screen_rect
        if not sr.isValid():
            return
        self._screen_rect = QRect(sr)
        self._scale = max(1.0, sr.height() / 1080.0)
        cap = self._measure_capsule(self._scale)
        if self._wayland:
            # Wayland ARGB 小窗：缓冲区就是胶囊本身，cage 负责贴底居中
            self._compact = False
            self._target_geo = QRect(cap)
            self._capsule_rect = QRect(0, 0, cap.width(), cap.height())
            self._apply_mask()
            return
        if self._argb:
            self._compact = False
            self._target_geo = QRect(sr)
            self._capsule_rect = cap.translated(-sr.x(), -sr.y())
            self.setGeometry(sr)
        else:
            self._compact = True
            self._target_geo = QRect(cap)
            self._capsule_rect = QRect(0, 0, cap.width(), cap.height())
            self.setGeometry(cap)
        self._apply_mask()

    def _apply_mask(self):
        if self._compact or self._argb or self._wayland:
            # 紧凑窗口不再用 shape mask；ARGB 整屏/Wayland 表面是真透明，无需裁切。
            try:
                self.clearMask()
            except Exception:
                pass
            return
        r = self._capsule()
        path = QPainterPath()
        path.addRoundedRect(QRectF(r), r.height() / 2.0, r.height() / 2.0)
        try:
            self.setMask(QRegion(path.toFillPolygon().toPolygon(),
                                 Qt.FillRule.WindingFill))
        except Exception:
            self.setMask(QRegion(r))

    @staticmethod
    def _mean_luma(img):
        """一张图有多亮，0 全黑 1 全白。缩到 8x4 再采样，够用且几乎不耗时。"""
        if img is None or img.isNull():
            return 0.5
        small = img.scaled(8, 4,
                           Qt.AspectRatioMode.IgnoreAspectRatio,
                           Qt.TransformationMode.SmoothTransformation)
        tot = 0.0
        n = 0
        for y in range(small.height()):
            for x in range(small.width()):
                c = small.pixelColor(x, y)
                tot += 0.2126 * c.redF() + 0.7152 * c.greenF() + 0.0722 * c.blueF()
                n += 1
        return tot / max(1, n)

    @classmethod
    def _tint_for(cls, luma):
        """亮度 → 染色 alpha。0.10 以下全按"暗"算，0.65 以上全按"亮"算。"""
        k = (luma - 0.10) / 0.55
        k = max(0.0, min(1.0, k))
        return int(round(cls.TINT_ALPHA_DARK
                         + (cls.TINT_ALPHA_LIGHT - cls.TINT_ALPHA_DARK) * k))

    def _calibrate_tint(self):
        """真 ARGB 下按胶囊背后的亮度定染色。

        必须在 show() 之前抓：抓的时候自己不可见，抓到的才是"背后"；
        显示之后抓会把自己也拍进去（越抓越实）。
        """
        if not self._argb:
            return
        r = self._capsule()
        if r.width() < 8 or r.height() < 8:
            return
        try:
            shot = self._host.screen().grabWindow(0, r.x(), r.y(),
                                                  r.width(), r.height())
            self._targb = self._tint_for(self._mean_luma(shot.toImage()))
        except Exception:
            self._targb = self.TINT_ALPHA

    def _refresh_backdrop(self):
        """抓胶囊背后的屏幕内容，缩到 1/12 再放大回来当模糊底。

        抓之前必须先 hide 自己，否则抓到的是上一次的浮层（自己叠自己，
        越叠越暗）。紧凑模式下抓的就是整个胶囊窗口的全局位置。
        """
        if self._argb:
            return                      # 有合成器就不抓屏，直接让 alpha 透
        if self._compact:
            # cage/Xwayland 下 grabWindow 只抓到 X root 黑色，紧凑窗不抓屏。
            return
        r = self._backdrop_rect()
        if r.width() < 8 or r.height() < 8:
            return
        if self._compact:
            gr = QRect(self._target_geo)
        else:
            gr = r.translated(self._screen_rect.topLeft())
        was = self.isVisible()
        try:
            if was:
                self.hide()
                QApplication.processEvents()
            shot = self._host.screen().grabWindow(0, gr.x(), gr.y(),
                                                  gr.width(), gr.height())
        except Exception:
            shot = None
        finally:
            if was:
                self.show()
                self.raise_()
                self._keep_on_top()
        if shot is None or shot.isNull():
            self._bg = None
            self._bg_key = None
            return
        img = shot.toImage()
        # 缩到 1/12 再放回来：双线性放大天然就是一层模糊，比逐像素卷积快得多
        small = img.scaled(max(4, img.width() // 12), max(3, img.height() // 12),
                           Qt.AspectRatioMode.IgnoreAspectRatio,
                           Qt.TransformationMode.SmoothTransformation)
        self._bg = small.scaled(r.width(), r.height(),
                                Qt.AspectRatioMode.IgnoreAspectRatio,
                                Qt.TransformationMode.SmoothTransformation)
        self._bg_key = (gr.x(), gr.y(), gr.width(), gr.height())
        # 没有合成器时也是同一套逻辑：抓到的画面越亮，染色越实
        self._targb = self._tint_for(self._mean_luma(self._bg))

    # ---- 状态
    def _advance(self):
        self._phase += 0.09
        self._tick += 1
        if self._wayland:
            if self._wl_visible:
                self._wl_enqueue(False)
            return
        # 每 400ms 重新提一次，不然全屏播放器会把自己画到浮层上面
        if self._tick % 8 == 0:
            self._keep_on_top()
            # 底下可能正在放视频，背景不跟着动一眼就露馅（紧凑实色条不需要抓屏）
            if not self._compact:
                self._refresh_backdrop()
        # 合成器可能被杀掉（用户手动 kill / 崩溃）。真 ARGB 一旦没了合成器就
        # 是一块黑，2 秒内切回抓屏模式，宁可糊一点也别黑屏。
        if self._tick % 40 == 0:
            self._sync_compositor()
        self.update()

    def _sync_compositor(self):
        now = self._has_compositor()
        if now == self._argb:
            return
        self._argb = now
        self._bg = None
        self._bg_key = None
        self._relayout()
        if not now:
            self._refresh_backdrop()

    def _keep_on_top(self):
        try:
            subprocess.run(["xdotool", "windowraise", str(int(self.winId()))],
                           timeout=2, capture_output=True)
        except (OSError, subprocess.SubprocessError, TypeError, RuntimeError):
            pass


    def show_state(self, title, detail="", hint="", tone="listen", level=None):
        changed = (title != self._title) or (detail != self._detail)
        self._title = title or ""
        self._detail = detail or ""
        self._tone = tone or "listen"
        if level is not None:
            self._level = max(0.0, min(1.0, float(level)))
        if changed:
            self._born = time.time()
        if self._wayland:
            self._relayout()
            was = self._wl_visible
            self._wl_visible = True
            if not was:
                self._born = time.time()
                self._tick = 0
                self._timer.start()
            self._wl_enqueue(False)
            return
        was = self.isVisible()
        self._relayout()
        if not was:
            # 还看不见的时候先抓一次背后：ARGB 用来定染色，无合成器用来垫底。
            if self._argb:
                self._calibrate_tint()
            else:
                self._refresh_backdrop()
            self._tick = 0
            self.show()
            self.raise_()
            if self._argb:
                self._refresh_backdrop()
            self._keep_on_top()
            self._timer.start()
        else:
            r = self._backdrop_rect()
            if self._compact:
                gr = QRect(self._target_geo)
            else:
                gr = r.translated(self._screen_rect.topLeft())
            key = (gr.x(), gr.y(), gr.width(), gr.height())
            if self._bg_key != key:
                # 文字长短变了胶囊就变宽/变高，位置也重新贴底，背景要重抓
                self._refresh_backdrop()
            self.raise_()
            self._keep_on_top()
        self.update()

    def set_level(self, value):
        self._level = max(0.0, min(1.0, float(value or 0.0)))
        self.update()

    def hide_overlay(self):
        self._timer.stop()
        if self._wayland:
            if self._wl_visible:
                self._wl_visible = False
                self._wl_enqueue(True)
            return
        self.hide()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        # 紧凑模式窗口尺寸就是胶囊尺寸，不再从窗口高度反算；整屏模式才重套 mask
        if not self._compact:
            self._apply_mask()

    # ---- 画
    def paintEvent(self, _ev):
        p = QPainter(self)
        self._paint_content(p)

    def _paint_content(self, p):
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        u = self._u()
        r = self._capsule()
        # 入场只做淡入，不再上浮：遮罩是静态的，画面上浮会被 mask 切掉一截
        age = time.time() - self._born
        enter = max(0.0, min(1.0, age / 0.22))

        if self._argb or self._wayland:
            # 有 X 合成器或走 Wayland ARGB 浮层：真 alpha。胶囊直接半透明画，
            # 没有抓屏、没有 1 bit 遮罩，边缘是干净的曲线。
            rad = r.height() / 2.0
            clip = QPainterPath()
            clip.addRoundedRect(QRectF(r), rad, rad)
            p.save()
            p.setClipPath(clip)
            p.setOpacity(enter)
            p.fillRect(r, QColor(57, 86, 104, self._targb))
            grad = QLinearGradient(0, r.top(), 0, r.bottom())
            grad.setColorAt(0.0, QColor(255, 255, 255, 34))
            grad.setColorAt(0.55, QColor(255, 255, 255, 0))
            p.fillRect(r, grad)
            p.restore()
            p.setOpacity(1.0)
            # 白边用“宽柔光 + 细高光”两层叠出来，并限制在胶囊内部：
            # 不再是单像素级硬描边，缩放和曲面过渡都更柔和，不会出现台阶状锯齿。
            bw = max(1.0, 1.15 * u)
            p.save()
            p.setClipPath(clip)
            p.setBrush(Qt.BrushStyle.NoBrush)
            outer = QRectF(r).adjusted(bw * 0.9, bw * 0.9, -bw * 0.9, -bw * 0.9)
            p.setPen(QPen(QColor(255, 255, 255, int(30 * enter)), bw * 2.2))
            p.drawRoundedRect(outer, outer.height() / 2.0, outer.height() / 2.0)
            hi = QRectF(r).adjusted(bw, bw, -bw, -bw)
            p.setPen(QPen(QColor(255, 255, 255, int(42 * enter)), bw))
            p.drawRoundedRect(hi, hi.height() / 2.0, hi.height() / 2.0)
            p.restore()
        else:
            # 抓来的画面当底：圆角裁好铺进去，再压一层品牌蓝灰。
            # 窗口本身不透明，但看到的是「背后的画面 + 一层薄蓝灰」——
            # 没有 compositor 也就这个办法能做到透。
            # 底色画在外扩 2px 的框里，让 1 bit 遮罩的锯齿切在实色内部，边缘才干净。
            if self._compact:
                # cage/Xwayland 无 compositor/shape，窗口无法真透明；不再抓屏垫圆角。
                # 整窗铺实色品牌蓝灰底条，干净贴底显示提示，不遮挡条外画面。
                p.fillRect(self.rect(), QColor(57, 86, 104, 255))
                grad = QLinearGradient(0, r.top(), 0, r.bottom())
                grad.setColorAt(0.0, QColor(255, 255, 255, 26))
                grad.setColorAt(0.55, QColor(255, 255, 255, 0))
                p.fillRect(r, grad)
                p.setOpacity(1.0)
            else:
                rr = self._backdrop_rect()
                rrad = rr.height() / 2.0
                clip = QPainterPath()
                clip.addRoundedRect(QRectF(rr), rrad, rrad)
                p.save()
                p.setClipPath(clip)
                p.setOpacity(enter)
                if self._bg is not None:
                    p.drawImage(QRectF(rr), self._bg)
                    p.fillRect(rr, QColor(57, 86, 104, self._targb))
                else:
                    p.fillRect(rr, QColor(57, 86, 104, 255))
                grad = QLinearGradient(0, rr.top(), 0, rr.bottom())
                grad.setColorAt(0.0, QColor(255, 255, 255, 40))
                grad.setColorAt(0.55, QColor(255, 255, 255, 0))
                p.fillRect(rr, grad)
                p.restore()
                p.setOpacity(1.0)
                hi = r.adjusted(2, 2, -2, -2)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(QColor(255, 255, 255, int(30 * enter)),
                              int(max(1.0, 1.2 * u))))
                p.drawRoundedRect(QRectF(hi), hi.height() / 2.0, hi.height() / 2.0)

        tone_col = {
            "listen": QColor(96, 160, 255),
            "think": QColor(96, 160, 255),
            "done": QColor(96, 200, 140),
            "error": QColor(230, 170, 70),
        }.get(self._tone, QColor(96, 160, 255))
        tone_col.setAlpha(int(255 * enter))

        # 左侧图标区
        cx = r.left() + int(r.height() * 0.5) + int(6 * u)
        cy = r.center().y()
        ir = int(r.height() * 0.30)
        if self._tone == "listen":
            # 呼吸环 + 中间脉动实心：电平越大越亮，看一眼就知道麦在收
            pulse = 0.5 + 0.5 * math.sin(self._phase * 2.2)
            ring = QColor(tone_col)
            ring.setAlpha(int((70 + 90 * pulse) * enter))
            p.setPen(QPen(ring, int(max(1.0, 2.0 * u))))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QRectF(cx - ir, cy - ir, ir * 2, ir * 2))
            core = int(ir * (0.34 + 0.22 * self._level + 0.08 * pulse))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(tone_col)
            p.drawEllipse(QRectF(cx - core, cy - core, core * 2, core * 2))
        elif self._tone == "think":
            pen = QPen(tone_col)
            pen.setWidth(int(max(2.0, 2.6 * u)))
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            start = int((self._phase * 240) % 360)
            p.drawArc(QRectF(cx - ir, cy - ir, ir * 2, ir * 2),
                      start * 16, 260 * 16)
        elif self._tone == "done":
            pen = QPen(tone_col)
            pen.setWidth(int(max(2.0, 3.0 * u)))
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            k = min(1.0, age / 0.3)
            p.drawLine(int(cx - ir * 0.62), int(cy + ir * 0.02),
                       int(cx - ir * 0.62 + ir * 0.55 * k), int(cy + ir * 0.5 * k))
            if k > 0.45:
                k2 = (k - 0.45) / 0.55
                p.drawLine(int(cx - ir * 0.10), int(cy + ir * 0.52 * k),
                           int(cx - ir * 0.10 + ir * 1.0 * k2),
                           int(cy + ir * 0.5 - ir * 1.05 * k2))
        else:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(tone_col)
            p.drawEllipse(QRectF(cx - ir * 0.9, cy - ir * 0.9, ir * 1.8, ir * 1.8))
            f = QFont("Noto Sans CJK SC")
            f.setPixelSize(int(ir * 1.3))
            f.setBold(True)
            p.setFont(f)
            p.setPen(QColor(14, 18, 26))
            p.drawText(QRect(cx - ir, cy - ir, ir * 2, ir * 2),
                       Qt.AlignmentFlag.AlignCenter, "!")

        # 右侧文字
        tx = cx + ir + int(16 * u)
        tw = r.right() - tx - int(20 * u)
        if self._detail:
            f = self._f_title(u)
            p.setFont(f)
            _t = self._elide(p, f, self._title, tw)
            # 底是「背后的画面」，字不能只靠白，先垫一层偏移投影
            p.setPen(QColor(0, 0, 0, int(130 * enter)))
            p.drawText(QRect(tx, r.top() + int(15 * u), tw, int(38 * u)),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, _t)
            p.setPen(QColor(242, 246, 252, int(255 * enter)))
            p.drawText(QRect(tx, r.top() + int(14 * u), tw, int(38 * u)),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, _t)
            f2 = self._f_detail(u)
            p.setFont(f2)
            _d = self._elide(p, f2, self._detail, tw)
            p.setPen(QColor(0, 0, 0, int(120 * enter)))
            p.drawText(QRect(tx, r.top() + int(53 * u), tw, int(32 * u)),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, _d)
            p.setPen(QColor(206, 218, 234, int(255 * enter)))
            p.drawText(QRect(tx, r.top() + int(52 * u), tw, int(32 * u)),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, _d)
        else:
            f = self._f_title(u)
            p.setFont(f)
            _t = self._elide(p, f, self._title, tw)
            p.setPen(QColor(0, 0, 0, int(130 * enter)))
            p.drawText(QRect(tx, r.top() + int(1 * u), tw, r.height()),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, _t)
            p.setPen(QColor(242, 246, 252, int(255 * enter)))
            p.drawText(QRect(tx, r.top(), tw, r.height()),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, _t)

    @staticmethod
    def _elide(p, font, text, width):
        return QFontMetrics(font).elidedText(text, Qt.TextElideMode.ElideRight,
                                            max(10, int(width)))

def _voice_route_mod():
    """取语音文本路由模块（懒加载一次，失败不刷日志）。"""
    global voice_route, _VOICE_ROUTE_TRIED
    if voice_route is None and not _VOICE_ROUTE_TRIED:
        _VOICE_ROUTE_TRIED = True
        voice_route = _load_app_module("voice_route")
        if voice_route is None:
            print("[tv] 语音文本路由模块未加载（复合指令不拆）", flush=True)
    return voice_route


def _load_app_module(name):
    """按绝对路径导入桌面自己的模块。

    为什么不能用普通 import：启动器被复制到 /usr/local/bin 跑，那个目录里只有
    native_player.py 等被单独拷过去的模块，wake_word.py 还留在 server 目录，
    `import wake_word` 会 ModuleNotFoundError（2.5.14 真机就是这样，AI 回答
    一个字没念出来，只留一句「朗读模块不可用」）。
    """
    import importlib.util
    bases = [os.path.dirname(os.path.abspath(__file__))]
    _appdest = (os.environ.get("TRIM_APPDEST") or "").strip()
    if _appdest:
        bases.append(os.path.join(_appdest, "server"))
    bases += [
        "/var/apps/fnos-desktop/target/server",
        "/var/apps/fnos-desktop/server",
        "/usr/local/apps/@appcenter/fnos-desktop/server",
        "/usr/local/bin",
    ]
    for base in bases:
        path = os.path.join(base, name + ".py")
        if not os.path.isfile(path):
            continue
        key = "fnos_tv_" + name
        if key in sys.modules:
            return sys.modules[key]
        try:
            spec = importlib.util.spec_from_file_location(key, path)
            if spec is None or spec.loader is None:
                continue
            mod = importlib.util.module_from_spec(spec)
            sys.modules[key] = mod
            spec.loader.exec_module(mod)
            return mod
        except Exception as exc:              # noqa: BLE001
            print("[tv] 加载 %s 失败：%r" % (name, exc), flush=True)
            sys.modules.pop(key, None)
    return None


def _speech_audio_hold_begin():
    """豆芽回复/试听前压住其他音频流，返回本次持有 token（失败返回 None）。"""
    try:
        wake = _load_app_module("wake_word")
        if wake is None or not hasattr(wake, "hold_other_audio"):
            return None
        return wake.hold_other_audio()
    except Exception as exc:                  # noqa: BLE001
        print("[voice] 回复静音失败（继续播报）：%r" % (exc,), flush=True)
        return None


def _speech_audio_hold_end(token):
    if not token:
        return
    try:
        wake = _load_app_module("wake_word")
        if wake is not None and hasattr(wake, "release_other_audio"):
            wake.release_other_audio(token)
    except Exception as exc:                  # noqa: BLE001
        print("[voice] 恢复其他声音失败：%r" % (exc,), flush=True)


class AnswerCard(QWidget):
    """语音问答的回答页：整屏、与桌面色系一致、上下翻页。

    为什么不塞进 VoiceOverlay：那个胶囊是给「一句话状态」用的，宽 86% 屏宽、
    只有一行，几百字的回答根本放不下。回答是要读的，所以用整屏深底 + 分页，
    返回键退出。

    按键不在这里处理：窗口设成 WindowTransparentForInput，键全由启动器的
    事件过滤器走（和浮层同一套，避免焦点在两个窗口之间来回抢）。
    """

    PAD_X = 96
    BODY_TOP = 122
    FOOT_H = 78

    def __init__(self, host):
        super().__init__(None,
                         Qt.WindowType.Tool
                         | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint
                         | Qt.WindowType.X11BypassWindowManagerHint
                         | Qt.WindowType.WindowTransparentForInput)
        self._host = host
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self._title = "AI 回答"
        self._note = ""
        self._pages = [[""]]
        self._idx = 0
        self.hide()

    # ---- 字体
    def _u(self):
        return max(1.0, self.height() / 1080.0)

    def _f_title(self, u):
        f = QFont("Noto Sans CJK SC")
        f.setPixelSize(int(34 * u))
        f.setBold(True)
        return f

    def _f_body(self, u):
        f = QFont("Noto Sans CJK SC")
        f.setPixelSize(int(30 * u))
        return f

    def _f_small(self, u):
        f = QFont("Noto Sans CJK SC")
        f.setPixelSize(int(20 * u))
        return f

    # ---- 排版
    @staticmethod
    def clean(text):
        """去掉 markdown 记号。

        CLI 回来的是 markdown，直接画在屏幕上就是满屏 `**`「…」、
        行首一堆 `#`，看着像没渲染完的网页。
        """
        out = []
        for raw in str(text or "").split("\n"):
            line = raw.rstrip()
            line = line.replace("**", "").replace("__", "")
            stripped = line.lstrip()
            if stripped.startswith("#"):
                line = stripped.lstrip("#").strip()
            elif stripped.startswith("> "):
                line = stripped[2:].strip()
            out.append(line)
        while out and not out[-1].strip():
            out.pop()
        return "\n".join(out)

    @staticmethod
    def _wrap(text, fm, maxw):
        lines = []
        for para in (text or "").split("\n"):
            if not para.strip():
                lines.append("")
                continue
            cur = ""
            for ch in para:
                if cur and fm.horizontalAdvance(cur + ch) > maxw:
                    lines.append(cur)
                    cur = ch
                else:
                    cur += ch
            if cur:
                lines.append(cur)
        return lines or [""]

    def _paginate(self, text):
        u = self._u()
        fm = QFontMetrics(self._f_body(u))
        maxw = max(200, self.width() - int(self.PAD_X * 2 * u))
        line_h = int(50 * u)
        avail = self.height() - int((self.BODY_TOP + self.FOOT_H) * u)
        per_page = max(5, int(avail // line_h))
        lines = self._wrap(text, fm, maxw) or [""]
        total = len(lines)
        if total <= per_page:
            return [lines]
        # 平均分配，别按 per_page 硬切：584 字那种刚好溢出两行，硬切会得到
        # 「第一页塞满、第二页孤零零一行」，看着像内容丢了。
        pages = (total + per_page - 1) // per_page
        per = (total + pages - 1) // pages
        return [lines[i:i + per] for i in range(0, total, per)]

    # ---- 对外
    def show_card(self, geo, title, text, note=""):
        self._title = title or "AI 回答"
        self._note = note or ""
        self.setGeometry(geo)
        self._pages = self._paginate(self.clean(text))
        self._idx = 0
        self.show()
        self.raise_()
        self.update()

    def page(self, delta):
        if not self._pages:
            return
        self._idx = max(0, min(len(self._pages) - 1, self._idx + delta))
        self.update()

    def has_more(self):
        return self._idx < len(self._pages) - 1

    # ---- 绘制
    def paintEvent(self, _ev):
        u = self._u()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        # 与首页同色系：深底 + 顶部一条极淡的渐变，不用纯黑，避免看起来像没信号
        p.fillRect(self.rect(), QColor(20, 21, 24))
        grad = QLinearGradient(0, 0, 0, int(160 * u))
        grad.setColorAt(0.0, QColor(30, 36, 48))
        grad.setColorAt(1.0, QColor(20, 21, 24))
        p.fillRect(QRect(0, 0, self.width(), int(160 * u)), grad)

        p.setPen(QColor(242, 246, 252))
        p.setFont(self._f_title(u))
        p.drawText(QRect(int(self.PAD_X * u), int(34 * u),
                         self.width() - int(self.PAD_X * 2 * u), int(48 * u)),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   self._title)

        if self._note:
            p.setPen(QColor(140, 152, 172))
            p.setFont(self._f_small(u))
            p.drawText(QRect(int(self.PAD_X * u), int(78 * u),
                             self.width() - int(self.PAD_X * 2 * u), int(32 * u)),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                       self._note)

        p.setPen(QColor(226, 232, 240))
        p.setFont(self._f_body(u))
        line_h = int(50 * u)
        rows = self._pages[self._idx] if self._pages else []
        # 内容不满一屏时垂直居中：短回答只有七八行，贴顶会显得下半屏是空白的
        avail = self.height() - int((self.BODY_TOP + self.FOOT_H) * u)
        y = int(self.BODY_TOP * u) + max(0, (avail - len(rows) * line_h) // 2)
        for line in rows:
            p.drawText(QRect(int(self.PAD_X * u), y,
                             self.width() - int(self.PAD_X * 2 * u), line_h),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                       line)
            y += line_h

        total = len(self._pages)
        p.setPen(QColor(120, 132, 152))
        p.setFont(self._f_small(u))
        p.drawText(QRect(int(self.PAD_X * u), self.height() - int(56 * u),
                         self.width() - int(self.PAD_X * 2 * u), int(36 * u)),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   ("↑↓ 翻页 · 返回关闭" if total > 1 else "按返回关闭") +
                   ("　·　%d/%d" % (self._idx + 1, total) if total > 1 else ""))


class TVWebPage(QWebEnginePage):
    """忽略自签名证书错误。

    fnOS 网关是自签证书（CN=fnOS），内网媒体场景没有中间人风险；
    不忽略就永远 ERR_CERT_AUTHORITY_INVALID——真机实测：影视页面
    全白打不开就是这个原因。

    注意：PyQt6 6.4 里 certificateError 是**信号**不是虚方法（真机实测
    子类覆写根本不被调用），必须 connect 槽函数处理。
    """

    def __init__(self, profile, parent=None, trusted_hosts=()):
        super().__init__(profile, parent)
        # 审计 #11：只对 fnOS 网关（自签证书）放行证书错误，其余 host
        # 一概按默认拒绝。此前无条件 acceptCertificate()，等于给 kiosk
        # 关掉了整个 TLS 校验（tv_apps.json 可配置任意外部 URL）。
        self._trusted_hosts = frozenset(trusted_hosts)
        self.certificateError.connect(self._accept_cert_error)

    def javaScriptConsoleMessage(self, level, message, line, source):
        if getattr(self, "_tv_log_js", False):
            print("[js] %s:%s %s" % (source, line, message),
                  file=sys.stderr, flush=True)

    def _accept_cert_error(self, error):
        host = (error.url().host() if error.url() else "") or ""
        if host in self._trusted_hosts:
            print("[cert] accept for trusted host %s" % host,
                  file=sys.stderr, flush=True)
            error.acceptCertificate()
            return True
        print("[cert] reject for untrusted host %r" % host,
              file=sys.stderr, flush=True)
        return False

    def createWindow(self, _type):
        """新窗口请求（target=_blank）留在本视图，kiosk 没有第二个窗口。"""
        return self

    # JS 对话框在 kiosk 里没有鼠标可以关（真机会直接卡死），一律自动处理。
    def javaScriptAlert(self, origin, msg):  # noqa: N802 (Qt 虚函数命名)
        print("[js-alert] %s" % msg, file=sys.stderr, flush=True)

    def javaScriptConfirm(self, origin, msg):  # noqa: N802
        print("[js-confirm] %s" % msg, file=sys.stderr, flush=True)
        return True

    def javaScriptPrompt(self, origin, msg, default_value):  # noqa: N802
        print("[js-prompt] %s" % msg, file=sys.stderr, flush=True)
        return (False, "")


# ---------------------------------------------------------------- 虚拟键盘

class VirtualKeyboard(QWidget):
    """遥控器虚拟键盘。自带按键导航：
    Up/Down/Left/Right 在键位间移动，Enter/OK 输入字符，Esc 关闭。"""

    LAYOUTS = {
        "lower": list("qwertyuiop") + list("asdfghjkl") + list("zxcvbnm") + ["-", "_"],
        "upper": list("QWERTYUIOP") + list("ASDFGHJKL") + list("ZXCVBNM") + ["-", "_"],
        "num": list("1234567890") + list("@#$%&*()") + list(".:;/?=") + ["+"],
    }
    COLS = 11
    ROW0_VALID = [0, 1, 2, 3, 4, 8, 10]   # 功能行里真正有按钮的列

    def __init__(self, parent):
        super().__init__(parent)
        self.mode = "lower"
        self.row = 1   # 0=功能行 1..3=字符行
        self.col = 0
        self.on_char = None
        self.on_backspace = None
        self.on_done = None
        self.on_close = None
        self.on_voice = None
        self.setAutoFillBackground(True)
        pal = self.palette()
        pal.setColor(QPalette.ColorRole.Window, QColor("#1c1e22"))
        self.setPalette(pal)
        self._build()

    # ---- 构建
    def _keys(self):
        return self.LAYOUTS[self.mode]

    def _btn_style(self, bg="rgba(255,255,255,0.10)"):
        return ("QPushButton{background:%s;border:none;border-radius:8px;"
                "color:#fff;font-size:18px;}" % bg) + \
            "QPushButton:focus{background:#2b7de9;border:2px solid #fff;}"

    def _build(self):
        lay = QGridLayout(self)
        lay.setSpacing(6)
        lay.setContentsMargins(10, 10, 10, 10)
        self._mode_btns = []
        for col, (label, m) in enumerate([("abc", "lower"), ("ABC", "upper"), ("123", "num")]):
            b = QPushButton(label)
            b.setFixedSize(96, 50)
            b.setStyleSheet(self._btn_style())
            b.clicked.connect(lambda checked=False, mm=m: self.set_mode(mm))
            lay.addWidget(b, 0, col)
            self._mode_btns.append((col, b, m))
        self._voice_btn = b_voice = QPushButton("语音")
        b_voice.setFixedSize(96, 50)
        b_voice.setStyleSheet(self._btn_style("rgba(75,141,255,0.22)"))
        b_voice.clicked.connect(lambda: self._voice_clicked())
        lay.addWidget(b_voice, 0, 3)
        self._sp_btn = b_sp = QPushButton("空格")
        b_sp.setFixedSize(150, 50)
        b_sp.setStyleSheet(self._btn_style())
        b_sp.clicked.connect(lambda: self._emit(" "))
        lay.addWidget(b_sp, 0, 4, 1, 3)
        self._bs_btn = b_bs = QPushButton("退格")
        b_bs.setFixedSize(110, 50)
        b_bs.setStyleSheet(self._btn_style())
        b_bs.clicked.connect(self._backspace)
        lay.addWidget(b_bs, 0, 8, 1, 2)
        self._ok_btn = b_ok = QPushButton("完成")
        b_ok.setFixedSize(110, 50)
        b_ok.setStyleSheet(self._btn_style())
        b_ok.clicked.connect(self._done)
        lay.addWidget(b_ok, 0, 10)

        self._char_btns = []
        keys = self._keys()
        for i in range(len(keys)):
            b = QPushButton("")
            b.setFixedSize(62, 50)
            b.setStyleSheet(self._btn_style())
            b.clicked.connect(self._on_char_clicked)
            lay.addWidget(b, i // self.COLS + 1, i % self.COLS)
            self._char_btns.append(b)

        # 高亮框：独立 QFrame 直接移到当前键位（逐键改样式在真机上不渲染）
        self.hl = QFrame(self)
        self.hl.setStyleSheet("QFrame{background:rgba(255,221,0,40);"
                              "border:4px solid #ffdd00;}")
        self.hl.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.hl.hide()

        self.set_mode("lower")
        self.row = 1
        self.col = 0
        self.apply_focus()

    # ---- 键位状态
    def _row_len(self, row):
        if row <= 0:
            return len(self.ROW0_VALID)
        keys = self._keys()
        return max(0, min(self.COLS, len(keys) - (row - 1) * self.COLS))

    def set_mode(self, m):
        self.mode = m
        keys = self._keys()
        for i, b in enumerate(self._char_btns):
            b.setText(keys[i] if i < len(keys) else "")
        self.row = min(max(0, self.row), 3)
        if self.row > 0:
            self.col = min(self.col, max(0, self._row_len(self.row) - 1))
        self.apply_focus()

    def apply_focus(self):
        """移动高亮框到当前键位。row 0 = 功能行，row 1-3 = 字符行。"""
        hl = getattr(self, "hl", None)
        if hl is None:
            return
        if self.row == 0:
            buttons = {0: self._mode_btns[0][1], 1: self._mode_btns[1][1],
                       2: self._mode_btns[2][1], 3: self._voice_btn, 4: self._sp_btn,
                       8: self._bs_btn, 10: self._ok_btn}
            if self.col not in buttons:
                near = {5: 4, 6: 4, 7: 8, 9: 8}.get(self.col)
                if near is None:
                    hl.hide()
                    return
                self.col = near
            b = buttons[self.col]
        else:
            btns = self._char_btns
            idx = (self.row - 1) * self.COLS + self.col
            if not btns or idx < 0:
                hl.hide()
                return
            b = btns[min(idx, len(btns) - 1)]
        pos = b.pos()
        sz = b.size()
        hl.setGeometry(pos.x() - 3, pos.y() - 3, sz.width() + 6, sz.height() + 6)
        hl.show()
        hl.raise_()

    def keyPressEvent(self, ev):
        key = ev.key()
        keys = self._keys()
        if key in ESC_KEYS:
            if self.on_close:
                self.on_close()
            ev.accept()
            return
        if self.row == 0:
            valid = self.ROW0_VALID
            try:
                pos = valid.index(self.col)
            except ValueError:
                pos = 0
            if key == Qt.Key.Key_Right:
                self.col = valid[min(pos + 1, len(valid) - 1)]
            elif key == Qt.Key.Key_Left:
                self.col = valid[max(pos - 1, 0)]
            elif key == Qt.Key.Key_Up:
                if self.on_close:      # 功能行再按上 = 收起键盘
                    self.on_close()
                ev.accept()
                return
            elif key == Qt.Key.Key_Down:
                self.row = 1
                self.col = min(self.col, max(0, self._row_len(1) - 1))
            elif key in OK_KEYS or key == Qt.Key.Key_Space:
                if self.col <= 2:
                    self.set_mode(["lower", "upper", "num"][min(self.col, 2)])
                elif self.col == 3:
                    self._voice_clicked()
                elif self.col == 4:
                    self._emit(" ")
                elif self.col == 8:
                    self._backspace()
                elif self.col == 10:
                    self._done()
                ev.accept()
                return
            self.apply_focus()
            ev.accept()
            return

        # 字符行
        row_len = self._row_len(self.row)
        if key == Qt.Key.Key_Left:
            self.col = max(0, self.col - 1)
        elif key == Qt.Key.Key_Right:
            self.col = min(max(0, row_len - 1), self.col + 1)
        elif key == Qt.Key.Key_Up:
            self.row -= 1
            if self.row == 0:
                self.col = 0
            else:
                self.col = min(self.col, max(0, self._row_len(self.row) - 1))
        elif key == Qt.Key.Key_Down:
            if self.row < 3:
                self.row += 1
                self.col = min(self.col, max(0, self._row_len(self.row) - 1))
        elif key in OK_KEYS or key == Qt.Key.Key_Space:
            idx = (self.row - 1) * self.COLS + self.col
            if 0 <= idx < len(keys):
                self._emit(keys[idx])
            ev.accept()
            return
        self.apply_focus()
        ev.accept()

    # ---- 输出
    def _on_char_clicked(self):
        b = self.sender()
        if b and b.text():
            self._emit(b.text())

    def _emit(self, ch):
        if self.on_char:
            self.on_char(ch)

    def _backspace(self):
        if self.on_backspace:
            self.on_backspace()

    def _done(self):
        if self.on_done:
            self.on_done()

    def _voice_clicked(self):
        if self.on_voice:
            self.on_voice()


# ---------------------------------------------------------------- 主窗口

class TVApplication(QApplication):
    """按键从 notify() 统一入口进，不依赖事件过滤器的安装顺序。

    为什么必须这么做（真机踩坑）：QtWebEngine 每创建一个 web 视图都会在应用上
    装自己的事件过滤器，而且过滤器是 LIFO（后装的先执行）。只要网页被加载过
    一次，它就可能排到我们前面，把方向键先吃掉——表现就是"桌面方向键时灵时
    不灵/完全不灵"，返回键却还能用。notify() 在一切过滤器之前执行，是唯一
    稳定拿到按键的位置。
    """

    key_handler = None
    activity_hook = None

    def notify(self, obj, event):
        et = event.type()
        if self.activity_hook is not None and et in (
                QEvent.Type.KeyPress, QEvent.Type.KeyRelease,
                QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease,
                QEvent.Type.MouseMove, QEvent.Type.Wheel,
                QEvent.Type.TouchBegin, QEvent.Type.TouchUpdate,
                QEvent.Type.TabletMove):
            try:
                self.activity_hook()
            except Exception:  # noqa: BLE001
                pass
        handler = self.key_handler
        if handler is not None and et in (QEvent.Type.KeyPress,
                                          QEvent.Type.KeyRelease):
            try:
                if handler(event):
                    return True
            except Exception:
                pass
        return super().notify(obj, event)


# ---- 布局度量：唯一尺寸来源
#
# 用户要求（项目一开始就提的）：任何分辨率下，卡片/图标占画面的比例必须完全一样。
# 以前的实现有三处会破坏这个：
#   1) 行内固定 60px 边距、120px 总留白 —— 屏幕越窄占比越大，2560 以下直接超出屏宽被裁；
#   2) max(48, ...) / max(16, ...) 这类下限 —— 小分辨率时比例被抬高；
#   3) 列表页曾经按“应用数量”自适应且有 200/44 的固定上下限与固定字号。
# 现在所有尺寸都由窗口宽高乘固定比例得到，没有任何像素常数参与「大小」计算。
HOME_UNIT_DIV = 9.3          # 卡片单位 = 宽 / 9.3
HOME_TILE_W = 1.5            # 卡片宽 = unit × 1.5
HOME_TILE_H = 1.45           # 卡片高 = unit × 1.45
HOME_GAP = 0.35              # 间距   = unit × 0.35
BG_ASPECT = 9.0 / 16.0       # 背景图 16:9


HOME_GRID_MX = 0.018         # 左右留白占屏宽
HOME_GRID_MY = 0.030         # 上下留白占屏高
HOME_CELL_GAP = 0.018        # 卡片间距占可用宽


def home_metrics(width, height):
    """首页 4 排 × 5 列 = 20 格的度量（全部相对窗口宽高，返回浮点）。

    屏幕等分：左右各留 1.8% 屏宽、上下各留 3% 屏高，剩下的按 5 列 4 行切开，
    每张卡再各让一个间距。所以「20 格」在任何分辨率上都是同一套比例，卡片
    不随分辨率变形，也不随应用数量变大变小。

    图标边长取 min(格子宽, 格子高)×0.78：格子是横的（4K 上 5 列比 4 排更扁），
    按高度算才不会把「图标 + 文字」挤出卡片。
    """
    w = float(max(320, int(width or 0)))
    h = float(max(240, int(height or 0)))
    mx = w * HOME_GRID_MX
    my = h * HOME_GRID_MY
    usable_w = max(1.0, w - 2 * mx)
    usable_h = max(1.0, h - 2 * my)
    gap = usable_w * HOME_CELL_GAP
    cell_w = max(1.0, (usable_w - (HOME_COLS - 1) * gap) / HOME_COLS)
    cell_h = max(1.0, (usable_h - (HOME_ROWS - 1) * gap) / HOME_ROWS)
    side = min(cell_w, cell_h)
    return {
        "w": w, "h": h,
        "unit": side * 0.78,          # 图标边长
        "cell_w": cell_w, "cell_h": cell_h,
        "tile_w": cell_w, "tile_h": cell_h,
        "gap": gap, "mx": mx, "my": my, "side": side,
        "row_top": my, "row_w": HOME_COLS * cell_w + (HOME_COLS - 1) * gap,
        "font": side * 0.135, "radius": cell_w / 9.0,
        "pad_top": side / 13.0, "border": max(1.0, cell_w / 85.0),
    }


def list_metrics(width, height, count=None):
    """全部应用页的度量：与首页**完全相同**的卡片/图标比例，只换排版方式和分页。

    用户的要求是「图标大小不分分辨率、显示比例一样」，进一步说：首页与全部应用
    两页的图标也必须一样大。旧实现这两页用了两套尺寸（首页 1.5u、列表 1.6u，
    且列表按应用数量自适应），所以总在变。现在统一用 HOME_ 系列常数：
      卡片宽 = 宽/9.3×1.5，卡片高 = ×1.45，间距 = ×0.35，一页 5 列
    放不下就分页，尺寸永不改变。
    """
    w = float(max(320, int(width or 0)))
    h = float(max(240, int(height or 0)))
    k = w / 1920.0                 # 只用于边距/字号这类“版式”比例
    unit = w / HOME_UNIT_DIV       # 与首页同一个 unit
    tile_w = unit * HOME_TILE_W
    tile_h = unit * HOME_TILE_H
    gap = unit * HOME_GAP
    cols = 5
    m_x, m_y = 60 * k, 40 * k
    title_h, hint_h = 66 * k, 40 * k
    avail_h = max(1.0, h - 2 * m_y - title_h - hint_h)
    rows = max(1, int(avail_h // (tile_h + gap)))
    return {
        'cols': cols, 'rows': rows, 'unit': unit, 'gap': gap,
        'tile_w': tile_w, 'tile_h': tile_h,
        'm_x': m_x, 'm_y': m_y, 'title_font': 30 * k, 'font': unit * 0.13,
        'hint_font': 15 * k, 'radius': unit / 9.0, 'pad_top': unit / 13.0,
        'border': max(1.0, unit / 85.0),
        'per_page': cols * rows,
    }


PLACEHOLDER_TEXT = "未添加"


def tile_size_cells(app):
    """一条记录占几格（实现见 tv_home_grid，面板侧也用它）。"""
    if _home_grid is not None:
        return _home_grid.tile_size_cells(app, HOME_COLS, HOME_ROWS)
    if str((app or {}).get("type")) != "plugin":
        return 1, 1
    size = (app or {}).get("size")
    if isinstance(size, (list, tuple)) and len(size) == 2:
        try:
            w, h = int(size[0]), int(size[1])
        except (TypeError, ValueError):
            w = h = 1
    else:
        w, h = int((app or {}).get("span") or 1), 1
    return max(1, min(HOME_COLS, w)), max(1, min(HOME_ROWS, h))


def _free_rect(occ, w, h, cols=HOME_COLS, rows=HOME_ROWS):
    if _home_grid is not None:
        return _home_grid.free_rect(occ, w, h, cols, rows)
    if w > cols or h > rows:
        return None
    for y in range(rows - h + 1):
        for x in range(cols - w + 1):
            ok = True
            for yy in range(y, y + h):
                for xx in range(x, x + w):
                    if occ[yy][xx]:
                        ok = False
                        break
                if not ok:
                    break
            if ok:
                return x, y
    return None


def plan_home_grid(home_names, catalog, cols=HOME_COLS, rows=HOME_ROWS):
    """首页 5×4 落位（含用户钉的 pos）。实现见 tv_home_grid.plan_home_grid。"""
    if _home_grid is not None:
        return _home_grid.plan_home_grid(home_names, catalog, cols, rows)
    return [], [(x, y) for y in range(rows) for x in range(cols)]


def _app_entry_url(app, nas_url):
    """清单条目 → 打开用的地址。插件取它自己声明的网页入口（没有就是空）。"""
    if not isinstance(app, dict):
        return ""
    t = str(app.get("type") or "").strip().lower()
    if t == "native":
        return ""
    if t == "plugin":
        man = (app.get("manifest") if isinstance(app.get("manifest"), dict) else None)
        page = None
        if man:
            page = next((p for p in (man.get("pages") or [])
                         if p.get("kind") == "web"), None)
        if page and plugin_registry is not None:
            return plugin_registry.base_url(page)
        return ""
    return _expand_app_url(app.get("url") or "", nas_url)


def _tv_session_home():
    """当前 TV 会话用户的家目录。

    启动器正常由会话用户拉起，~ 就是其家目录；root 手动调试时 ~ 是 /root，
    改用 desktop.conf 里配置的桌面用户。早期这里写死 /home/tvuser，
    换用户后相册凭据与 cookie 缓存全部失效。
    """
    import pwd
    home = os.path.expanduser("~")
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        try:
            with open("/var/apps/fnos-desktop/etc/desktop.conf", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if line.startswith("user="):
                        user = line.split("=", 1)[1].strip()
                        if user:
                            try:
                                return pwd.getpwnam(user).pw_dir
                            except KeyError:
                                return os.environ.get("HOME") or "/vol1/@apphome/%s" % user
        except OSError:
            pass
    return home


def plan_list_nav(idx, cols, rows, count, page_idx, page_count, dx, dy):
    """「全部应用」网格导航的纯计算：返回 ('focus', 新下标) / ('page', 增量, 行号) / None。

    单独抽出来是为了能单测（真机上直接按遥控器验代价太高）：
      - 左右键走到行尾/行首直接翻页，翻过去停在**同一排**，不是甩到第一行；
      - 上下键在第一行再按上、第一页才交回桌面（翻上一页优先）；
      - 末页再往右/下不动。
    """
    if count <= 0 or cols <= 0:
        return None
    rows = max(1, int(rows or 1))
    row, col = idx // cols, idx % cols
    if dy < 0:
        if row == 0:
            if page_idx > 0:
                return ("page", -1, None)
            return None
        return ("focus", (row - 1) * cols + col)
    if dy > 0:
        if idx >= count - 1 or row + 1 >= rows:
            if page_idx + 1 < page_count:
                return ("page", 1, None)
            return None
        return ("focus", min(idx + cols, count - 1))
    if dx > 0:
        if col >= cols - 1 or idx >= count - 1:
            if page_idx + 1 < page_count:
                return ("page", 1, row)
            return None
        return ("focus", idx + 1)
    if dx < 0:
        if col == 0 or idx == 0:
            if page_idx > 0:
                return ("page", -1, row)
            return None
        return ("focus", idx - 1)
    return None


class BootSplash(QWidget):
    """桌面画出来之前顶在屏幕上的那一屏。

    plymouth 只能撑到 X 起来，之后到网页首帧之间还有一段：QtWebEngine 初始
    化、首页加载、注入脚本跑完，真机 1~2 秒。这段时间不画东西就是黑屏，看着
    像没开机。这里的画法和 plymouth 主题是同一套（深色渐变 + 应用图标 + 三个
    跑马灯点，相位也一样），切换时看不出换过一屏。
    """

    def __init__(self, logo_path=""):
        super().__init__(None,
                         Qt.WindowType.SplashScreen
                         | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint)
        # 不抢焦点、不吃鼠标：遥控器按键必须全部落到还没画出来的主窗口上
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._logo = QPixmap(logo_path) if (logo_path and os.path.exists(logo_path)) \
            else QPixmap()
        self._phase = 0
        self._timer = QTimer(self)
        self._timer.setInterval(120)
        self._timer.timeout.connect(self._tick)

    def start(self):
        scr = QApplication.primaryScreen()
        if scr is not None:
            self.setGeometry(scr.geometry())
        self.show()
        self.raise_()
        self._timer.start()

    def _tick(self):
        self._phase = (self._phase + 1) % 16
        self.update()

    def stop(self):
        try:
            self._timer.stop()
        except RuntimeError:
            pass
        self.close()

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        grad = QLinearGradient(0, 0, 0, self.height())
        grad.setColorAt(0.0, QColor("#333f4e"))
        grad.setColorAt(1.0, QColor("#151b23"))
        p.fillRect(self.rect(), grad)
        w, h = self.width(), self.height()
        if not self._logo.isNull():
            logo = self._logo.scaled(160, 160,
                                     Qt.AspectRatioMode.KeepAspectRatio,
                                     Qt.TransformationMode.SmoothTransformation)
            p.drawPixmap(int(w / 2 - logo.width() / 2),
                         int(h * 0.40 - logo.height() / 2), logo)
        # 三个点：和 plymouth 主题同一套相位，接得上
        cy = int(h * 0.68)
        radius = 5
        p.setPen(Qt.PenStyle.NoPen)
        for i in range(3):
            v = 0.5 + 0.5 * math.cos(2 * math.pi * (self._phase / 16.0 - i / 3.0))
            p.setBrush(QColor(255, 255, 255, int((0.22 + 0.78 * v) * 255)))
            p.drawEllipse(int(w / 2 - 30 + i * 30 - radius), cy - radius,
                          radius * 2, radius * 2)
        p.end()


class HomeMixin:
    """首页/列表页布局、插件磁贴与桌宠（不依赖额外文件，仍由 panel_display 单文件部署）。"""

    # ---- 主页
    def _kiosk_geometry(self):
        """取启动器所在屏幕的几何。

        不能用 QApplication.primaryScreen()：多显示器（TV + DP/HDMI 副屏）时
        主屏可能是副屏，按主屏算出来的卡片尺寸在电视上就不对 —— 这也是
        「同一个应用换台机器/换块屏图标大小就变」的一个来源。
        """
        scr = None
        try:
            wh = self.windowHandle()
            if wh is not None:
                scr = wh.screen()
        except (AttributeError, RuntimeError):
            scr = None
        if scr is None:
            try:
                scr = self.screen()
            except (AttributeError, RuntimeError):
                scr = None
        if scr is None:
            scr = QApplication.primaryScreen()
        return scr.geometry()

    # ---- 首页卡片：真实应用 / 虚线占位，两种画法在同一批按钮上切换
    def _home_metrics_or(self):
        m = getattr(self, "_home_metrics", None)
        if not m:
            scr = self._kiosk_geometry()
            m = home_metrics(scr.width(), scr.height())
            self._home_metrics = m
        return m

    def _paint_home_slot(self, btn, app, idx):
        """把一张卡片画成某个应用。

        尺寸比例只有 home_metrics 一个来源（分辨率热切换后重建也走这里），
        不要在别处算第二套，否则不同屏之间卡片大小会走样。
        """
        m = self._home_metrics_or()
        unit = int(round(m["unit"]))
        radius = max(2, int(round(m["radius"])))
        font_px = max(8, int(round(m["font"])))
        pad_top = max(1, int(round(m["pad_top"])))
        border_w = max(1, int(round(m["border"])))
        btn.setProperty("placeholder", False)
        btn.setProperty("app_index", idx)
        btn.setText(app["name"])
        btn.setIconSize(QSize(unit, unit))
        btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        btn.setIcon(icon_for_size(
            make_tile_icon(app["name"], TILE_COLORS[idx % len(TILE_COLORS)],
                           app.get("icon")), unit))
        btn.setStyleSheet(
            "QToolButton{background:rgba(255,255,255,0.10);border:none;"
            "border-radius:%dpx;color:#fff;font-size:%dpx;padding-top:%dpx;}"
            "QToolButton:hover{background:rgba(255,255,255,0.18);}"
            "QToolButton:focus{background:rgba(255,255,255,0.26);"
            "border:%dpx solid #4aa3ff;}" % (
                radius, font_px, pad_top, border_w))
        btn.setToolTip("")

    def _paint_placeholder(self, btn):
        """空格：什么都不画，也不接焦点（用户规格 2026-12-10 / 2026-12-11）。

        先是去掉了 10% 白的虚线（整屏浮着一层网格虚影，像没擦干净的底纹），
        现在连焦点也不给了：空格只负责撑住 5×4 的版式，遥控器不许走进去。
        想知道能放几格看面板就够了，不必让用户在空环里空按。
        """
        m = self._home_metrics_or()
        radius = max(2, int(round(m["radius"])))
        btn.setProperty("placeholder", True)
        btn.setProperty("app_index", -1)
        btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn.setText("")
        btn.setIcon(QIcon())
        btn.setStyleSheet(
            "QToolButton{background:transparent;border:none;"
            "border-radius:%dpx;}" % radius)
        btn.setToolTip(PLACEHOLDER_TEXT)

    def _tag_home_cell(self, btn, place):
        """把格子坐标记在控件上：2D 焦点导航直接读属性，不用回头算几何。"""
        btn.setProperty("gx", int(place["x"]))
        btn.setProperty("gy", int(place["y"]))
        btn.setProperty("gw", int(place["w"]))
        btn.setProperty("gh", int(place["h"]))

    def _activate_home_slot(self, btn):
        """OK/点击落在某一格：有应用就打开，占位就告诉用户去哪加。"""
        if btn.property("placeholder"):
            self._home_add_hint()
            return
        self.open_app(int(btn.property("app_index") or 0))

    def _home_add_hint(self):
        """占位卡片上按 OK 的提示（B 方案：弹一句「请在面板添加应用」）。"""
        hint = getattr(self, "_home_hint", None)
        if hint is None:
            hint = ElevatedOsd(self, font_px=30, pad="18px 46px")
            self._home_hint = hint
        # 放在卡片行下方：压在磁贴上会挡住旁边的应用，看着像故障
        hint.flash("请在面板添加应用", ms=2200, y_ratio=0.88)

    # ---- 插件（tile 形态）：宿主只给数据，磁贴自己画
    def _ensure_plugin_host(self):
        """懒创建插件宿主。任何一个插件都没装时它只是个空壳，不起线程。"""
        host = getattr(self, "_plugin_host", None)
        if host is not None:
            return host
        if plugin_host_mod is None:
            return None
        cache = os.path.expanduser("~/.cache/fnos-tv/plugins")
        try:
            os.makedirs(cache, exist_ok=True)
        except OSError:
            pass
        # 日志固定放 /var/lib/fnos-tv/plugin-logs：面板已降权成包用户，
        # 读不了桌面用户家目录里的 ~/.cache（0600），但能读这个 0755 目录。
        log_root = "/var/lib/fnos-tv/plugin-logs"
        if not os.path.isdir(log_root) or not os.access(log_root, os.W_OK):
            log_root = os.path.join(cache, "logs")
        self._plugin_host = plugin_host_mod.PluginHost(
            cache_dir=cache, log_dir=log_root,
            on_event=self._plugin_event)
        return self._plugin_host

    def _sync_plugin_host(self, catalog):
        """按本次清单里出现的插件对齐宿主：装卸都在这里收口。"""
        host = self._ensure_plugin_host()
        if host is None:
            return
        try:
            ents = {e.get("id"): e for e in plugin_registry.enabled_plugins()}
        except Exception as exc:        # noqa: BLE001
            print("[tv] 读插件注册表失败：%r" % (exc,), flush=True)
            return
        need = []
        for a in catalog or []:
            if str(a.get("type")) != "plugin":
                continue
            ent = ents.get(a.get("plugin"))
            if ent is None:
                continue
            # 清单里的 span/layout 可能来自注册表，宿主用注册表那份为准
            need.append(ent)
        # 宠物插件不占格子、不进 apps 清单，但它同样要起一个进程：
        # 漏掉这一句的表现是「宠物永远不出现」，而日志里一切正常。
        try:
            for ent in plugin_registry.pet_entries():
                need.append(ent)
        except Exception:       # noqa: BLE001
            pass
        try:
            host.sync(need)
        except Exception as exc:        # noqa: BLE001
            print("[tv] 插件宿主同步失败：%r" % (exc,), flush=True)

    def _make_plugin_tile(self, app, idx, unit, m, w, h):
        """插件磁贴：几何尺度跟卡片走，字号单独给——2×2 的卡文字不能还是 1×1 的。"""
        host = self._ensure_plugin_host()
        side = min(w, h)
        # 注意 PluginTile 的 unit 是「一格 = 多少像素」的尺度，字号 = unit×0.108
        # 这类系数（见 fnos_tv_tile._FONT），不是像素字号。直接传像素会把字
        # 缩到 1/8，2.6.2 真机第一版就是这样，天气卡的「12°C」只剩一个小点。
        tile = plugin_tile_mod.PluginTile(
            app, host, int(round(side * 0.78)), m["radius"],
            int(round(side * 0.135)))
        tile.setFixedSize(w, h)
        tile.setProperty("placeholder", False)
        tile.setProperty("app_index", idx)
        tile.clicked.connect(
            lambda b=tile: self._activate_home_slot(b))
        return tile

    def _plugin_tiles(self):
        out = []
        for b in list(getattr(self, "tile_btns", [])) + list(
                getattr(self, "list_btns", [])):
            if plugin_tile_mod is not None and isinstance(
                    b, plugin_tile_mod.PluginTile):
                out.append(b)
        return out

    def _plugin_tick(self):
        """1 秒一拍：只做两件事——判可见性、把变了的 payload 画上去。"""
        host = getattr(self, "_plugin_host", None)
        if host is None:                # 兜底：磁贴拿着宿主就先用它
            for tile in self._plugin_tiles():
                host = getattr(tile, "host", None)
                if host is not None:
                    self._plugin_host = host
                    break
        if host is None:
            return
        stack = getattr(self, "stack", None)
        if stack is None:
            return
        try:
            # 原生应用运行（或已拉起、幕布还没收起）时桌面不在前台：
            # 既不该让宠物/磁贴继续每 66ms 重绘，也不能让桌面窗口留在
            # cage 合成树里——4K30 下 DRM pageflip 偶发 EBUSY 时，残留在
            # 交换缓冲里的旧桌面帧会从全屏应用下面闪出来。
            native_busy = (getattr(self, "_native_proc", None) is not None
                           or getattr(self, "_curtain_timer", None) is not None
                           and self._curtain_timer.isActive())
            visible = (not native_busy
                       and stack.currentWidget() in (getattr(self, "home", None),
                                                     getattr(self, "listpage", None))
                       and self.isVisible())
            pet = getattr(self, "_pet", None)
            if pet is not None:
                # 关屏时停掉宠物的重绘节拍：没有输出却还在每 66ms 合成一次
                pet.set_awake(bool(visible) and not screen_blanked_now())
            host.set_visible(bool(visible))
            if not visible:
                return
            for tile in self._plugin_tiles():
                tile.tick()
        except (RuntimeError, AttributeError):
            pass

    def _plugin_event(self, pid, kind, params):
        """插件主动推来的东西。**这个函数在插件线程里**，除了发信号什么都不做。

        以前这里是 QTimer.singleShot(0, ...)：Qt 的定时器只有在自己线程有事件
        循环时才会派发，插件线程没有，于是 toast/speak/open 从来没生效过，宠物
        也永远拿不到帧。信号跨线程是安全的（排队到主线程）。
        """
        try:
            self._plugin_evt.emit(str(pid), str(kind), dict(params or {}))
        except (RuntimeError, TypeError):
            pass

    def _plugin_event_ui(self, pid, kind, params):
        """主线程这一侧：真正去改界面。"""
        if kind == "pet.def":
            self._pet_apply_def(pid, params)
        elif kind == "pet.state":
            self._pet_apply_state(pid, params)
        elif kind == "toast":
            text = str((params or {}).get("text") or "")[:60]
            if text:
                self._plugin_toast(text)
        elif kind == "speak":
            text = str((params or {}).get("text") or "")[:200]
            if text:
                self._plugin_speak(text)
        elif kind == "open":
            page = str((params or {}).get("page") or "")
            if page:
                self._plugin_open_page(pid, page)

    def _plugin_toast(self, text):
        hint = getattr(self, "_home_hint", None)
        if hint is None:
            hint = ElevatedOsd(self, font_px=30, pad="18px 46px")
            self._home_hint = hint
        hint.flash(text, ms=1800, y_ratio=0.88)

    def _plugin_speak(self, text):
        """走和助手朗读同一条通道：没有声音资源时静默跳过，不弹错误。"""
        try:
            self._speak_text(text)
        except (AttributeError, RuntimeError):
            self._plugin_toast(text)

    def _speak_text(self, text):
        self._answer_speak(self._split_speech(text), "")

    def _plugin_open_page(self, pid, page_id):
        """插件让自己跳页：找到对应磁贴，按它的入口打开（M1 只有 web 页）。"""
        for i, a in enumerate(getattr(self, "catalog", [])):
            if str(a.get("type")) == "plugin" and str(a.get("plugin")) == pid:
                self.open_app(i)
                return

    # ---- 桌面宠物 ------------------------------------------------------
    # 一只宠物 = 首页上的一个子控件（不是磁贴、不是置顶窗口）。位置插值、翻面、
    # 播帧都在 PetLayer 里；这里只负责「哪只、什么时候把帧给它」。
    def _pet_entry(self):
        """当前放哪只：注册表里第一只启用的宠物插件（同一时刻只放一只）。"""
        if plugin_registry is None:
            return None
        try:
            ents = plugin_registry.pet_entries()
        except Exception:           # noqa: BLE001
            return None
        return ents[0] if ents else None

    def _pet_release(self):
        # 换宠物/卸载时猫要走了，头顶的气泡也别留着
        self._pet_rest()
        pet = self._pet
        self._pet = None
        self._pet_id = ""
        if pet is None:
            return
        try:
            pet.hide()
            pet.setParent(None)
            pet.deleteLater()
        except RuntimeError:
            pass

    def _ensure_pet(self):
        """按注册表对齐宠物对象：没装就一个都不建，换了别的宠物就换对象。"""
        if plugin_pet_mod is None:
            return None
        ent = self._pet_entry()
        if ent is None:
            if self._pet is not None:
                self._pet_release()
            return None
        pid = str(ent.get("id") or "")
        if self._pet is not None and self._pet_id != pid:
            self._pet_release()
        if self._pet is None:
            man = ent.get("manifest") or {}
            cfg = man.get("pet") or {}
            try:
                h = self._kiosk_geometry().height()
            except Exception:       # noqa: BLE001
                h = 2160
            # 两种引擎：帧版（老橘猫，清单里给 base64 帧）和骨骼版（新豆芽，
            # 清单里 pet.engine="rig"，贴图放在插件目录的 assets/ 下）。
            # 骨骼版加载失败就退回帧版，不把宠物搞没。
            pet = None
            if str(cfg.get("engine") or "frames").lower() == "rig" and pet_rig_mod is not None:
                # 贴图有两个地方可放：插件目录的 assets/（开发时直接指仓库），
                # 或随包部署的 /usr/local/share/fnos-tv/pet/<id>/（宠物插件是单文件，
                # 正规安装只能走这条路）。谁先有就用谁。
                aid = str(cfg.get("assets") or pid or "")
                for adir in (os.path.join(str(ent.get("dir") or ""), "assets"),
                             os.path.join("/usr/local/share/fnos-tv/pet", aid)):
                    try:
                        cand = pet_rig_mod.RigPetLayer(adir)
                    except Exception:              # noqa: BLE001
                        continue
                    if getattr(cand, "rig", None) is not None:
                        pet = cand
                        print("[tv] 宠物引擎=rig，贴图目录 %s（%d 件）"
                              % (adir, len(cand.rig.parts)), flush=True)
                        break
                    cand.deleteLater()
            if pet is None:
                pet = plugin_pet_mod.PetLayer()
            pet.configure(size=cfg.get("size", 200), fps=cfg.get("fps", 8),
                          speed=cfg.get("speed", 240), height_ref=h)
            self._pet = pet
            self._pet_id = pid
            # 帧可能比首页先到（插件进程起得早），补上
            pending = self._pet_def
            if pending and pending[0] == pid:
                pet.set_frames(pending[1].get("frames") or {})
                self._pet_def = None
        return self._pet

    def _pet_attach(self, home):
        """首页建好/重建后把宠物挂上去，并按记录的位置重新落一回。"""
        pet = self._ensure_pet()
        if pet is None or home is None:
            return
        # 首次创建宠物时首页往往还没布局（_kiosk_geometry 还是 640x480），照着
        # 那个高度算出来的 size 会小一大截，而 configure 只在建对象时跑过一次
        # —— 真机 4K 上猫只剩百来像素，比壁纸里那只还小（2026-12-10 截图）。
        # 每次挂到首页都按首页真实高度重算：值没变时 setFixedSize 是空操作。
        ent = self._pet_entry() or {}
        cfg = (ent.get("manifest") or {}).get("pet") or {}
        # 480 是首页还没布局时的默认高度，按它算出来的尺寸会把猫缩小一大截；
        # 真正的重算在 PetLayer._rescale 里做（父尺寸一变就跟着涨）。
        if home.height() > 480:
            pet.configure(size=cfg.get("size", 200), fps=cfg.get("fps", 8),
                          speed=cfg.get("speed", 240), height_ref=home.height())
        # 首页重建/换宠物之后，首页下可能还挂着一只"前世的自己"：几何按旧父高
        # 算的（4K 上放大好几倍）、内容停在最后一帧，肉眼就是一块灰白的人影压在
        # 磁贴前面，焦点走来走去也不擦（它不是磁贴，没人让它重绘）。挂新的之前
        # 先把不是自己的宠物实例清掉，从源头保证首页只有一只宠物。
        try:
            pets_cls = []
            if pet_rig_mod is not None:
                pets_cls.append(pet_rig_mod.RigPetLayer)
            if plugin_pet_mod is not None:
                pets_cls.append(plugin_pet_mod.PetLayer)
            for child in home.findChildren(
                    QWidget, "", Qt.FindChildOption.FindDirectChildrenOnly):
                if child is pet or not pets_cls:
                    continue
                if not isinstance(child, tuple(pets_cls)):
                    continue
                print("[tv] 首页上还挂着一只旧宠物（%s），清掉"
                      % type(child).__name__, flush=True)
                child.hide()
                child.setParent(None)
                child.deleteLater()
        except RuntimeError:
            pass
        pet.attach(home)
        if pet.has_frames():
            pet.place(*self._pet_pos)
        # 留一行现场值：「猫看着太小/太大」这类问题只能靠这行对，
        # 首页究竟是 4K、还是缩放过后的逻辑尺寸，一读就知道。
        print("[tv] 宠物挂上首页：首页 %dx%d，猫 %dpx（配置 size=%s）"
              % (home.width(), home.height(), pet.size_px, cfg.get("size")),
              flush=True)
        # 首页重建时气泡是挂在旧 home 上的，得跟过来，否则说话说到一半就没了
        bub = self._pet_bubble_w
        if bub is not None and bub.isVisible():
            try:
                bub.setParent(home)
                bub.reposition(pet)
            except RuntimeError:
                self._pet_bubble_w = None

    # ---- 宠物 × AI：说话期间把猫叫住，头顶冒字（流式）
    #
    # 回答「说在哪儿」由插件在清单里定死：pet.say = "bubble" 就把底部字幕让出来，
    # 桌面只喂气泡；= "subtitle"（默认）时宠物不参与，底部字幕照旧。两处不并存——
    # 一个屏幕上下各滚一版答案，没人想看第二遍（2026-12-11 用户规格）。
    def _pet_say_mode(self):
        """当前宠物插件要求 AI 回答在哪儿说：bubble / subtitle。"""
        ent = self._pet_entry() or {}
        cfg = (ent.get("manifest") or {}).get("pet") or {}
        mode = str(cfg.get("say") or "subtitle").lower()
        return "bubble" if mode == "bubble" else "subtitle"

    def _pet_bubble_ready(self):
        """能不能真的冒泡：要有宠物、有首页、模块加载了。"""
        return (plugin_pet_mod is not None
                and getattr(self, "_pet", None) is not None
                and getattr(self, "home", None) is not None
                and self._pet_say_mode() == "bubble")

    def _pet_stream_start(self, text):
        """AI 开口：猫停下、转朝屏幕，气泡开一个流等着吐字。"""
        if not self._pet_bubble_ready():
            return False
        pet = self._pet
        home = self.home
        try:
            pet.hold(True)
            bub = self._pet_bubble_w
            if bub is None:
                bub = plugin_pet_mod.PetBubble(home)
                self._pet_bubble_w = bub
            elif bub.parentWidget() is not home:
                bub.setParent(home)
            bub.open(pet)
        except (RuntimeError, AttributeError) as exc:
            print("[tv] 宠物冒泡失败：%s" % (exc,), flush=True)
            return False
        # 打字机节奏：每 120ms 吐两个字（约 16 字/秒），比朗读快半拍，
        # 但不至于一屏字瞬间刷完——那样就不像「边想边说」了。
        self._pet_stream_stop(timer_only=True)      # 先清上一轮的定时器和缓冲
        self._pet_pending = " ".join(str(text or "").split())
        self._pet_typer = QTimer(self)
        self._pet_typer.setInterval(120)
        self._pet_typer.timeout.connect(self._pet_typer_tick)
        self._pet_typer.start()
        print("[tv] 宠物冒泡开流：%d 字（每拍 2 字）" % (len(self._pet_pending),),
              flush=True)
        return True

    def _pet_typer_tick(self):
        """每拍从待吐文字里取两个字符推进气泡。"""
        bub = getattr(self, "_pet_bubble_w", None)
        buf = getattr(self, "_pet_pending", "")
        if bub is None or not buf:
            if not buf and getattr(self, "_pet_typer", None) is not None:
                self._pet_typer.stop()
            return
        take, buf = buf[:2], buf[2:]
        self._pet_pending = buf
        try:
            bub.feed(take)
        except RuntimeError:
            self._pet_bubble_w = None
            self._pet_typer.stop()

    def _pet_stream_finish(self):
        """朗读结束：把剩下的字一次吐完，留一会儿再收，别让人看不完最后一句。"""
        bub = getattr(self, "_pet_bubble_w", None)
        rest = getattr(self, "_pet_pending", "")
        if bub is not None and rest:
            try:
                bub.feed(rest)
            except RuntimeError:
                self._pet_bubble_w = None
        self._pet_pending = ""
        self._pet_stream_stop(timer_only=True)
        QTimer.singleShot(int(BUBBLE_LINGER_MS), self._pet_rest)

    def _pet_stream_stop(self, timer_only=False):
        typer = getattr(self, "_pet_typer", None)
        if typer is not None:
            typer.stop()
            typer.deleteLater()
            self._pet_typer = None
        self._pet_pending = ""
        if not timer_only:
            bub = getattr(self, "_pet_bubble_w", None)
            if bub is not None:
                try:
                    bub.close()
                except RuntimeError:
                    self._pet_bubble_w = None

    def _pet_rest(self):
        """回答结束/被中断：收气泡、放开猫。位置不用猜，插件下一拍会重发。"""
        self._pet_stream_stop()
        pet = getattr(self, "_pet", None)
        if pet is not None:
            try:
                pet.unhold()
            except (RuntimeError, AttributeError):
                pass

    def _pet_apply_def(self, pid, params):
        ent = self._pet_entry()
        if ent is None:
            # 注册表还没读进来（插件可能比首页起得早）。帧只发一次，丢掉就再也
            # 不会有：先攒着，_ensure_pet 建宠物时补上。
            self._pet_def = (str(pid), dict(params or {}))
            return
        if str(ent.get("id") or "") != str(pid):
            return                  # 多装几只时只放第一只，别互相抢位置
        frames = dict(params or {}).get("frames") or {}
        pet = self._ensure_pet()
        if pet is None:
            self._pet_def = (str(pid), dict(params or {}))
            return
        errs = pet.set_frames(frames)
        for e in errs[:3]:
            print("[tv] 宠物帧被拒：%s" % (e,), flush=True)
        if not pet.has_frames():
            print("[tv] 宠物 %s 没有可用帧（pet.def 全是坏图？）" % (pid,), flush=True)
            return
        home = getattr(self, "home", None)
        if pet.parentWidget() is None and home is not None:
            pet.attach(home)
            QTimer.singleShot(400, self._sync_pet_obstacles)
        pet.place(*self._pet_pos)

    def _sync_pet_obstacles(self):
        """把首页磁贴占的格子报给宠物，让她绕开走。"""
        pet = getattr(self, "_pet", None)
        if pet is None or not hasattr(pet, "set_obstacles"):
            return
        rects = []
        for b in (getattr(self, "tile_btns", None) or []):
            try:
                if b.isVisible():
                    r = b.geometry()
                    rects.append((r.x(), r.y(), r.width(), r.height()))
            except RuntimeError:             # 首页刚重建，控件已销毁
                continue
        try:
            pet.set_obstacles(rects)
        except RuntimeError:
            pass
            pass

    def _pet_apply_state(self, pid, params):
        msg = dict(params or {})
        to = msg.get("to")
        if isinstance(to, (list, tuple)) and len(to) == 2:
            try:
                self._pet_pos = (float(to[0]), float(to[1]))
            except (TypeError, ValueError):
                pass
        pet = self._pet
        if pet is None or not pet.has_frames():
            return                  # 位置先记下：帧到齐后 _pet_apply_def 会落位
        if self._pet_id and str(pid) != self._pet_id:
            return
        pet.apply_state(msg)

    def _build_home(self, conf, nas_url):
        self._home_conf = conf
        self._home_nas = nas_url
        home = QWidget()
        v = QVBoxLayout(home)
        v.setContentsMargins(0, 0, 0, 0)
        apply_tv_background(home)

        # 首页 = 屏幕等分 20 格（4 排 × 5 列）。普通应用 1 格；插件按自己
        # 声明的 size 占 w×h 格，落位由 plan_home_grid 找第一块完整空矩形。
        # 尺寸唯一来源：home_metrics（纯比例），任何分辨率同一套版式。
        scr = self._kiosk_geometry()
        m = home_metrics(scr.width(), scr.height())
        self._home_metrics = m
        unit = int(round(m["unit"]))
        gap = int(round(m["gap"]))
        cell_w, cell_h = m["cell_w"], m["cell_h"]

        catalog = filter_available(conf["apps"]) + [dict(VOICE_APP)]
        self.catalog = catalog
        self._sync_plugin_host(catalog)
        self.urls = [_app_entry_url(a, nas_url) for a in catalog]
        placed, holes = plan_home_grid(conf.get("home") or [], catalog)
        self._home_places = placed

        grid = QGridLayout()
        grid.setContentsMargins(int(round(m["mx"])), int(round(m["my"])),
                                int(round(m["mx"])), int(round(m["my"])))
        grid.setHorizontalSpacing(gap)
        grid.setVerticalSpacing(gap)
        for c in range(HOME_COLS):
            grid.setColumnMinimumWidth(c, int(round(cell_w)))
        for r in range(HOME_ROWS):
            grid.setRowMinimumHeight(r, int(round(cell_h)))

        self.tile_btns = []
        for p in placed:
            app = p["app"]
            w = int(round(p["w"] * cell_w + (p["w"] - 1) * gap))
            h = int(round(p["h"] * cell_h + (p["h"] - 1) * gap))
            if str(app.get("type")) == "plugin" and plugin_tile_mod is not None:
                btn = self._make_plugin_tile(app, p["idx"], unit, m, w, h)
            else:
                btn = QToolButton()
                btn.setFixedSize(w, h)
                btn.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
                self._paint_home_slot(btn, app, p["idx"])
                # 点卡片时现读 app_index：应用清单热更新只改属性，不用重连信号
                btn.clicked.connect(
                    lambda checked=False, b=btn: self._activate_home_slot(b))
            self._tag_home_cell(btn, p)
            grid.addWidget(btn, p["y"], p["x"], p["h"], p["w"],
                           Qt.AlignmentFlag.AlignCenter)
            self.tile_btns.append(btn)

        for (x, y) in holes:
            ph = QToolButton()
            ph.setFixedSize(int(round(cell_w)), int(round(cell_h)))
            # 空格不进焦点链、也不进 tile_btns：方向键只能在真有磁贴的格子间走
            # （用户规格 2026-12-11）。以前它 StrongFocus 且混在同一张表里，
            # 遥控器一路按下去全是空环，"焦点落到没磁贴的网格里"就是这么来的。
            ph.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self._paint_placeholder(ph)
            self._tag_home_cell(ph, {"x": x, "y": y, "w": 1, "h": 1})
            grid.addWidget(ph, y, x, 1, 1, Qt.AlignmentFlag.AlignCenter)

        v.addLayout(grid, 1)
        self.home = home
        self.stack.addWidget(home)
        # 首页重建（换分辨率/改了清单）会把子控件全丢给新 home：宠物要重新
        # 挂一次，否则位置还指着已经 deleteLater 的旧首页，整只消失。
        self._pet_attach(home)
        # 磁贴的真实矩形得等布局跑完才有，所以延后一拍把障碍物告诉宠物：
        # 她只在这些格子以外走动，磁贴就不会被她那块不透明的舞台盖住。
        QTimer.singleShot(400, self._sync_pet_obstacles)

    # ---- 应用列表页（6 列 + 分页：尺寸与条目数无关）
    def _build_listpage(self, conf):
        listpage = QWidget()
        apply_tv_background(listpage)      # 与首页同一张背景图、同一画法
        lv = QVBoxLayout(listpage)
        # 插件只住首页：全部应用页是「应用入口清单」，挂件混进去既不是应用、
        # 也破坏每个图标一样大的规矩（用户规格 2026-12-10）。
        _catalog = [a for a in filter_available(conf["apps"])
                    if str(a.get("type")) != "plugin"] + [dict(VOICE_APP)]
        _scr = self._kiosk_geometry()
        lm = list_metrics(_scr.width(), _scr.height(), len(_catalog))
        self._list_metrics = lm
        lv.setContentsMargins(int(round(lm["m_x"])), int(round(lm["m_y"])),
                              int(round(lm["m_x"])), int(round(lm["m_y"])))
        ltitle = QLabel("全部应用")
        lf = QFont()
        lf.setPixelSize(max(10, int(round(lm["title_font"]))))
        lf.setBold(True)
        ltitle.setFont(lf)
        ltitle.setStyleSheet("color:#fff;")
        lv.addWidget(ltitle)
        self.list_btns = []
        self._list_grid = QGridLayout()
        self._list_grid.setSpacing(max(1, int(round(lm["gap"]))))
        lv.addLayout(self._list_grid, 1)
        self._list_hint = QLabel("↑ 返回首页 · Esc 返回首页")
        self._list_hint.setStyleSheet("color:#8a8f96;font-size:%dpx;"
                                     % max(8, int(round(lm["hint_font"]))))
        lv.addWidget(self._list_hint)
        self.listpage = listpage
        self.stack.addWidget(listpage)
        self.list_cols = lm["cols"]
        self.list_rows = lm["rows"]
        self.list_per_page = max(1, lm["per_page"])
        self._list_catalog = _catalog
        self.list_page_idx = 0
        self._render_list_page(focus=False)

    def _list_page_count(self):
        n = len(getattr(self, "_list_catalog", []) or [])
        return max(1, (n + self.list_per_page - 1) // self.list_per_page)

    def _render_list_page(self, focus=True):
        """渲染当前页：固定 6 列，尺寸来自 list_metrics。"""
        try:
            while self._list_grid.count():
                item = self._list_grid.takeAt(0)
                wdg = item.widget()
                if wdg is not None:
                    wdg.setParent(None)
                    wdg.deleteLater()
        except RuntimeError:
            pass
        self.list_btns = []
        lm = self._list_metrics
        unit = max(4, int(round(lm["unit"])))
        tw = max(8, int(round(lm["tile_w"])))
        th = max(8, int(round(lm["tile_h"])))
        radius = max(2, int(round(lm["radius"])))
        font_px = max(8, int(round(lm["font"])))
        pad = max(1, int(round(lm["pad_top"])))
        border = max(1, int(round(lm["border"])))
        cat = self._list_catalog
        start = self.list_page_idx * self.list_per_page
        for slot, gi in enumerate(range(start, min(start + self.list_per_page, len(cat)))):
            app = cat[gi]
            # 列表过滤掉过插件，gi 是「过滤后」的下标，打开应用要的是全局下标
            real = self._catalog_index(app)
            lb = QToolButton()
            lb.setText(app["name"])
            lb.setIcon(icon_for_size(
                make_tile_icon(app["name"], TILE_COLORS[gi % len(TILE_COLORS)],
                               app.get("icon")), unit))
            lb.setIconSize(QSize(unit, unit))
            lb.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            lb.setFixedSize(tw, th)
            lb.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            lb.setStyleSheet(
                "QToolButton{background:rgba(255,255,255,0.08);border:none;"
                "border-radius:%dpx;color:#fff;font-size:%dpx;padding-top:%dpx;}"
                "QToolButton:focus{background:rgba(255,255,255,0.24);"
                "border:%dpx solid #4aa3ff;}" % (radius, font_px, pad, border))
            lb.setProperty("app_index", real)
            lb.clicked.connect(lambda checked=False, idx=real: self.open_app(idx))
            self.list_btns.append(lb)
            self._list_grid.addWidget(lb, slot // self.list_cols, slot % self.list_cols,
                                      Qt.AlignmentFlag.AlignCenter)
        total = self._list_page_count()
        if total > 1:
            self._list_hint.setText("第 %d/%d 页 · ↑ 返回首页 · Esc 返回首页"
                                    % (self.list_page_idx + 1, total))
        else:
            self._list_hint.setText("↑ 返回首页 · Esc 返回首页")
        if focus and self.list_btns:
            self.list_btns[0].setFocus()

    # ---- 焦点移动（显式，不注入事件；注入会重入过滤器并无限递归）
    def _home_focus_set(self, idx):
        """把焦点放到首页第 idx 格，并记住它（退出应用回来时恢复到这里）。"""
        btns = self.tile_btns
        if not btns:
            return
        idx = max(0, min(len(btns) - 1, int(idx)))
        self._home_focus_idx = idx
        btns[idx].setFocus()

    def _restore_home_focus(self):
        """回首页时的焦点落点：回到上次停留的那一格。

        以前一律 `tile_btns[0].setFocus()`：每退一次应用、每回一次首页，光标都
        被甩回第一个，"焦点老是往第一个跑"就是这么来的（真机 2026-12-04）。
        """
        self._home_focus_set(getattr(self, "_home_focus_idx", 0))

    def _move_focus(self, dx):
        """左右：按格子坐标找同一排里最近的一个，不再线性扫整页。"""
        self._move_home(dx, 0)

    def _cell_of(self, btn):
        try:
            return (int(btn.property("gx") or 0), int(btn.property("gy") or 0),
                    max(1, int(btn.property("gw") or 1)),
                    max(1, int(btn.property("gh") or 1)))
        except (TypeError, ValueError):
            return (0, 0, 1, 1)

    def _move_home(self, dx, dy):
        """首页 5×4 的方向键：按矩形边找最近邻，跳到最后一排再按下才进列表。

        线性下标在 20 格里根本不够用：从第 2 排第 1 列按右，线性会跳到第 1 排
        第 2 列（往左上跑）。这里按 x/y 距离挑最近的邻居，跨行跨列都顺。
        """
        btns = [b for b in getattr(self, "tile_btns", []) if b is not None]
        if not btns:
            return
        fw = self._focus_widget()
        if fw not in btns:
            self._home_focus_set(0)
            return
        gx, gy, gw, gh = self._cell_of(fw)
        best, best_score = None, None
        for b in btns:
            if b is fw:
                continue
            bx, by, bw, bh = self._cell_of(b)
            if dx > 0:
                if bx < gx + gw:
                    continue
                score = (bx - (gx + gw)) * 1000 + abs(by - gy)
            elif dx < 0:
                if bx + bw > gx:
                    continue
                score = (gx - (bx + bw)) * 1000 + abs(by - gy)
            elif dy > 0:
                if by < gy + gh:
                    continue
                score = (by - (gy + gh)) * 1000 + abs(bx - gx)
            elif dy < 0:
                if by + bh > gy:
                    continue
                score = (gy - (by + bh)) * 1000 + abs(bx - gx)
            else:
                return
            if best_score is None or score < best_score:
                best, best_score = b, score
        if best is not None:
            self._home_focus_idx = btns.index(best)
            best.setFocus()
            return
        if dy > 0:
            self.show_list()            # 已经是最后一排：再按下 = 全部应用
        elif dy < 0:
            self._kbd_open_or_player()  # 已在第一排：上=打开搜索/播放器入口

    def _list_index(self):
        fw = self._focus_widget()
        return self.list_btns.index(fw) if fw in self.list_btns else 0

    def _move_list(self, dx, dy):
        """固定网格 + 分页导航。第一页第一行再按上 = 回首页（不留焦点陷阱）。

        行/列走到头就翻页：最右列再按右 → 下一页同排，最左列再按左 → 上一页
        同排（真机反馈「左右键不翻页，得先按到末行再按下」太别扭）。
        """
        btns = self.list_btns
        if not btns:
            return
        idx = self._list_index()
        cols = self.list_cols
        rows = max(1, getattr(self, "list_rows", 1))
        plan = plan_list_nav(idx, cols, rows, len(btns),
                             getattr(self, "list_page_idx", 0),
                             self._list_page_count(), dx, dy)
        if plan is None:
            # 第一页第一行再按上：交回桌面（不留焦点陷阱）
            if dy < 0 and idx // cols == 0 and getattr(self, "list_page_idx", 0) == 0:
                self.go_back()
            return
        if plan[0] == "page":
            self._turn_list_page(plan[1], row=plan[2])
            return
        btns[min(plan[1], len(btns) - 1)].setFocus()

    def _turn_list_page(self, delta, row=None):
        total = self._list_page_count()
        new = self.list_page_idx + delta
        if not (0 <= new < total):
            return
        self.list_page_idx = new
        self._render_list_page(focus=False)
        if not self.list_btns:
            return
        if row is not None:
            # 左右翻页保持同一排，别把焦点甩到别的行
            idx = min(row * self.list_cols, len(self.list_btns) - 1)
        elif delta > 0:
            idx = 0
        else:
            idx = min(len(self.list_btns) - 1,
                      max(0, (self.list_rows - 1) * self.list_cols))
        self.list_btns[max(0, idx)].setFocus()

    def show_list(self):
        self._kbd_close()          # 切页前先收键盘，避免它盖在列表页上
        # 注意：不能用 currentIndex() == 0 判断「当前是主页」。分辨率热切换会
        # 重建主页（remove + add），home 在 stack 里的下标就不是 0 了，那样
        # 从主页按「下」永远进不了「全部应用」页。按控件身份判断才可靠。
        if self.stack.currentWidget() is self.home:
            print("[tv] 显示全部应用", flush=True)
            if getattr(self, "list_page_idx", 0) != 0 and getattr(
                    self, "_list_catalog", None):
                self.list_page_idx = 0
                self._render_list_page(focus=False)
            self.stack.setCurrentWidget(self.listpage)
            if self.list_btns:
                self.list_btns[0].setFocus()

    def activate_focused(self):
        fw = self._focus_widget()
        btns = self.list_btns if self.page_name() == "list" else self.tile_btns
        for i, b in enumerate(btns):
            if b is fw:
                if b.property("placeholder"):
                    # 占位格：告诉用户去面板加，绝不能「顺手」打开第 0 个应用
                    self._home_add_hint()
                    return
                # 主页卡片只显示前 N 个，真实的清单下标存在 app_index 上
                self.open_app(int(b.property("app_index") or 0))
                return
        if btns:
            self.open_app(int(btns[0].property("app_index") or 0))


class InputMixin:
    """遥控器/键盘按键入口与页面内导航、虚拟键盘交互。"""

    # ---- 按键：唯一入口
    def eventFilter(self, obj, event):
        return self._handle_key(event)

    def _handle_key(self, event):
        """按键处理主体。由 TVApplication.notify() 调用（见类注释）。"""
        et = event.type()
        if et not in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            return False
        self._note_activity()
        # 有操作就先把屏幕叫回来。DPMS off 之后 X 一般会自己响应输入唤醒，
        # 但「谁在哪个进程收这一下」并不确定；这里在按键入口兜一层，
        # 保证「第一下按键就该看到画面」。只在关屏状态下多花一次 xset。
        #
        # 判据不能只看自己记的账（_screen_blanked）：启动器可能重启过（账本是
        # 空的），也可能别的进程动过 DPMS，账本说亮着而屏幕其实黑着 —— 那样
        # 第一下就白按了，正是「要按好几下」的一种来源。所以账本说亮着时，
        # 再用内核态核一次。核一次要读 4 个 sysfs 文件，而遥控器长按每秒能来
        # 几十个按键，所以节流到 1 秒一次，不影响手感。
        now = time.monotonic()
        self._screen_probe_at = now
        if getattr(self, "_screen_blanked", False) or screen_blanked_now():
            # 每一拍都按内核态判，不再节流。这里只读 4 个 sysfs 文件（几十微秒），
            # 但节流成 1 秒会漏掉「账本说亮着、实际刚被别的进程/X saver 关掉」
            # 的那一下：第一下按键被跳过，用户就得再按一次——这正是「要按
            # 两三次才醒」的来源之一。长按几十键/秒也不值得为这点开销赌手感。
            self._screen_apply(False)
        # 防重入：直播页用 QApplication.sendEvent 把按键投给 Web 视图，而
        # sendEvent 会再次走 QApplication 的事件分发 → 又进到这里 → 再 sendEvent...
        # 递归下去就是「按一下卡好几秒 / 直接卡死」（真机 2026-11-17）。
        if getattr(self, "_forwarding_key", False):
            # 自愈：标记卡住（转发路径抛了非预期异常）就会永久吞掉所有按键，
            # 表现为「整个页面按什么都没反应」。超过 0.5 秒必然是卡住，清掉。
            if time.monotonic() - getattr(self, "_forwarding_at", 0) > 0.5:
                self._forwarding_key = False
            else:
                return True
        key = event.key()
        name = Qt.Key(key).name if key in Qt.Key.__members__.values() else str(key)

        # ---------- KeyRelease：用于左右键长按检测 ----------
        if et == QEvent.Type.KeyRelease:
            return self._handle_key_release(event, key)

        if et != QEvent.Type.KeyPress:
            return False
        # 原生播放（mpv）进行中：遥控器按键全部交给播放器，不再走页面路由。
        # mpv 是嵌在启动器窗口里的子窗口，X 焦点仍在 Qt 这边，所以按键必须
        # 由这里转发（见 native_player.NativePlayer.handle_key）。
        native = getattr(self, "_native", None)
        if native is not None and native.active:
            return native.handle_key(key)

        # ---------- 输入归属：交接窗口 + 自动重复 ----------
        # 判据只有一条：**一次物理按键 = 一次动作**。自动重复是「键还按着」的
        # 补发，不是用户又按了一下；交接窗口里的按键属于正在交接的那个应用。
        if now < getattr(self, "_input_guard_until", 0.0):
            nav_keys = (Qt.Key.Key_Up, Qt.Key.Key_Down,
                        Qt.Key.Key_Left, Qt.Key.Key_Right)
            if event.isAutoRepeat():
                # 还按着：顺延窗口，别让松手前最后几个重复漏到桌面（上限 2 秒，
                # 坏设备一直补发也不能把桌面按死）
                self._input_guard_until = min(
                    now + 0.25,
                    max(getattr(self, "_input_guard_cap", 0.0), now + 0.25))
            elif (key in nav_keys
                  and now >= getattr(self, "_input_guard_nav_until", 0.0)):
                # 退出应用后用户马上按方向键是正常操作：只挡交接瞬间的重复/
                # 残留事件（80ms），不能把 0.6s 内的第一下方向键整块吞掉。
                pass
            else:
                if now - getattr(self, "_guard_log_at", 0.0) > 1.0:
                    self._guard_log_at = now
                    print("[tv] 交接窗口内忽略按键：%s" % name, flush=True)
                return True
        if event.isAutoRepeat():
            if key in OK_KEYS or key in ESC_KEYS or key in MENU_KEYS:
                # 提交型键绝不重复触发：按住 OK/返回不放，只算一次。
                if now - getattr(self, "_repeat_log_at", 0.0) > 1.0:
                    self._repeat_log_at = now
                    print("[tv] 忽略自动重复的提交键：%s（一次按键只算一次动作）"
                          % name, flush=True)
                return True
            if (key in (Qt.Key.Key_Up, Qt.Key.Key_Down,
                        Qt.Key.Key_Left, Qt.Key.Key_Right)
                    and self.page_name() in ("home", "list")):
                # 首页/全部应用：按住方向键可以连移，但按固定节流走（~5 格/秒），
                # 不能跟着 X 的重复间隔（几十毫秒）一路冲到最边上。
                if (now - getattr(self, "_nav_repeat_at", 0.0)
                        < getattr(self, "NAV_REPEAT_MIN", 0.18)):
                    return True
                self._nav_repeat_at = now

        # 语音输入是应用页上的临时模态：录音/识别期间按键只用来结束或取消，
        # 绝不能漏给网页（否则用户按 OK 收尾，网页也把表单提交了）。
        vm = getattr(self, "_voice_mode", "idle")
        # AI 回答是整屏阅读页：上下翻页、OK/返回关掉，其它键一律吞掉。
        # 这里必须先于 listening/done 分支判断，否则「没听懂」那两个状态会
        # 抢先把手里的键吃掉，回答页永远翻不动。
        if vm == "answer":
            # 2.5.14 起答案是「念给你听」+ 底部字幕，没有翻页了：
            # 任意键（含方向键）都当"别念了"，顺手把字幕收掉。
            self._answer_close()
            return True
        if vm in ("listening", "thinking"):
            if key in OK_KEYS:
                self._voice_finalize()
            elif key in ESC_KEYS:
                self._voice_cancel()
            return True
        if vm in ("done", "error"):
            if key in OK_KEYS or key in ESC_KEYS:
                self._voice_reset()
                return True
            self._voice_reset()       # 其它键：收起提示，继续正常操作
        # F8 是调试/实体拾音器映射用的语音键；遥控器没有这个键也能用虚拟键盘
        # 功能行里的「语音」按钮。只在应用页生效，避免主页误触。
        if key == Qt.Key.Key_F8:
            self._voice_toggle()
            return True

        # 记录 press 到达时间：release 兜底靠它区分「press 丢了」和
        # 「press 正常、只是遥控器又多发了一个 release」。
        try:
            self._key_press_at[key] = time.monotonic()
        except Exception:
            pass
        held = getattr(self, "_keys_held", None)
        if held is not None:
            held.add(key)

        # 审计 #15：kiosk 常驻进程，计数封顶防失控增长（键名集合有限，
        # 真正的风险是异常输入设备连发把单个计数推到天文数字）。
        if self.counters.get(name, 0) < 10 ** 9:
            self.counters[name] = self.counters.get(name, 0) + 1
        # 退出确认期内，任意非 ESC 键都取消确认并恢复正常处理
        if self.exit_confirming and key not in (Qt.Key.Key_Escape, Qt.Key.Key_Back):
            self._exit_confirm_cancel()
        # 审计 #1：应用页内 OK/Return 唤出虚拟键盘。焦点探测改用
        # _sample_active_tag 的实时采样（StateProbe 只在测试模式存在，
        # 此前 probe=None 时 OK 永远 PASS——真机键盘弹不出来的根因）。
        page = self.page_name()
        # 直播页（自建页面）：返回键走 go_back，方向/OK 交回 Chromium。
        live_res = self._handle_web_live_key(page, key)
        if live_res is not None:
            return live_res
        # 自建相册页（127.0.0.1:8766）：方向键/OK 原样递给页面；返回键先问页面。
        if page == "web" and self.web is not None and self._is_tv_album_page(self.web.url()):
            return self._handle_web_album_key(key)
        # 焦点在网页输入框内：左右键放行给浏览器，上下键按遥控器语义切字段。
        if (page == "web" and not self.kbd_visible
                and getattr(self, "web_active_tag", "") in ("INPUT", "TEXTAREA")
                and key in (Qt.Key.Key_Up, Qt.Key.Key_Down,
                            Qt.Key.Key_Left, Qt.Key.Key_Right)):
            return self._handle_web_field_nav(key)
        # 左右键「按住不放」的自动重复：不再派发导航，也不再（重）启动长按定时器。
        # 否则 Qt 每 ~50ms 一次自动重复会不断 start() 这个单发定时器，
        # 500ms 永远到不了 → 快进/快退永远不触发（审查 #28）。
        # 自动重复本身不是用户的新按键，第一下 press 已经派发过导航了。
        is_auto = event.isAutoRepeat()
        if (is_auto and key in (Qt.Key.Key_Left, Qt.Key.Key_Right)
                and (self._long_press_timer.isActive()
                     or self._long_repeat_timer.isActive())):
            return True
        if page == "web" and not self.kbd_visible and key in OK_KEYS:
            self._handle_web_ok_probe()
            return False
        if page == "web" and not self.kbd_visible and key in (
                Qt.Key.Key_Up, Qt.Key.Key_Down,
                Qt.Key.Key_Left, Qt.Key.Key_Right):
            self._handle_web_nav_key(key, name, is_auto)
            return True  # 方向键已接管（探测回调决定后续行为）
        else:
            action = route_key(self.page_name(), self.kbd_visible, key, event.modifiers())
        self.last_action = action.name
        try:
            self._key_action_at[key] = time.monotonic()
        except Exception:
            pass
        if IS_DEBUG and action is not Action.PASS:
            print("[key] %s -> %s (page=%s kbd=%s)" % (name, action.name,
                                                       self.page_name(), self.kbd_visible),
                  file=sys.stderr, flush=True)
        if action is Action.PASS:
            return False

        # 应用页内方向键：按下时启动左右键长按定时器（直播页左右是侧栏，不做 seek）
        # 自动重复不重启定时器；虚拟键盘打开时左右键是移动光标/焦点，不做 seek。
        held = getattr(self, "_keys_held", None)
        if (page == "web" and not is_auto and not self.kbd_visible
                and (held is None or key in held)
                and key in (Qt.Key.Key_Left, Qt.Key.Key_Right)):
            if self.web is not None and not self._is_tv_live_page(self.web.url()):
                self._long_press_key = key
                self._long_press_timer.start(self._long_press_interval)

        self._run(action, event)
        return True

    def _handle_key_release(self, event, key):
        """KeyRelease：停长按定时器，并在 press 丢失时补一次动作。"""
        if et == QEvent.Type.KeyRelease:
            if event.isAutoRepeat():
                # 自动重复的 release **不是**真松手。XKB 的 auto-repeat 有两种
                # 模式，release+press 模式（目标机实测就是这种）每轮都发
                # KeyRelease+KeyPress 对。把这种 release 当成松手会：
                #   1) 清掉 _long_press_key、停掉长按/连发定时器；
                #   2) 于是长按期间定时器被反复打断，每 500ms 才勉强跳一步，
                #      表现为「按住不放只跳 5 秒」。
                # 直接吞掉这一个伪 keyup：网页也不该看到「松手」。
                return True
            held = getattr(self, "_keys_held", None)
            if held is not None:
                held.discard(key)
            if key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
                # **无条件** 停两个定时器并清 key：导航探针是异步投递的，
                # 短按时 release 先到、定时器还没 start，isActive() 是假的。
                # 只有 isActive() 才停的旧写法会让探针随后 start(500)，于是
                # 短按一次 → 500ms 后进入长按 → 每 200ms 连发，直到再按一次
                # 方向键（真机表现为「点一下右键跳到片尾」）。
                was_active = (self._long_press_timer.isActive()
                              or self._long_repeat_timer.isActive())
                self._long_press_timer.stop()
                self._long_repeat_timer.stop()
                self._long_press_key = None
                if was_active:
                    # 注意：**不能**在这里再派发一次方向动作。按下时已经走过
                    # _run(NAV_LEFT/RIGHT) -> _navigate()，释放再派发就是一次
                    # 按键两次动作（真机上表现为「按一下跳两格 / 跳两倍时长」）。
                    return True
            # 审计 #4：其余 KeyRelease 一律放行。此前无条件 return True，
            # 网页收不到任何 keyup——注入层的长按 seek 用 keyup 清理
            # setInterval，事件被吞会导致松开按键后快进/快退永不停止。
            #
            # 真机补丁（2026-11-04）：USB 遥控器/复合设备在部分内核+libinput
            # 组合下，方向键的 **KeyPress 会丢，只有 KeyRelease 到达**（xev 里
            # 能看到完整的 press/release，但 Qt 只收到 release）。表现就是
            # 「上下左右按了没反应」，而 Esc/Return 偶尔还能用。
            # 这里兜底：release 到达时如果这个键的 press 我们没收到（或已经
            # 处理过），就按 press 语义补一次，并用 0.4 秒窗口去重防双触发。
            self._release_fallback(key, event)
            return False

    def _handle_web_live_key(self, page, key):
        """直播页按键：返回键走 go_back，方向/OK 等交回 Chromium 原生派发。

        返回 None 表示不归这里处理（继续后面的通用路由）。
        """
        if page != "web" or self.web is None:
            return None
        if not self._is_tv_live_page(self.web.url()):
            return None
        if key == Qt.Key.Key_Back:
            try:
                self._key_press_at[key] = time.monotonic()
            except Exception:
                pass
            self.go_back()
            return True
        if key in (Qt.Key.Key_Up, Qt.Key.Key_Down,
                    Qt.Key.Key_Left, Qt.Key.Key_Right,
                    Qt.Key.Key_Return, Qt.Key.Key_Enter,
                    Qt.Key.Key_Escape,
                    Qt.Key.Key_Menu, Qt.Key.Key_MenuKB,
                    Qt.Key.Key_MenuPB, Qt.Key.Key_Tools):
            try:
                self._key_press_at[key] = time.monotonic()
            except Exception:
                pass
            # 直接 sendEvent 给 Web 视图：只返回 False 并不可靠——事件会发给
            # 「当前焦点控件」，而 kiosk 里焦点经常停在隐藏的磁贴/顶层窗口上，
            # 按键就被静默丢掉（真机现象：页面完全收不到键，像应用坏了）。
            # 真机 2026-11-30 实测：`QApplication.sendEvent(self.web, ev)` 在
            # QtWebEngine 上**根本没送到页面**（Chromium 只认 render widget，
            # 不认外层的 QWebEngineView），于是直播页收不到方向键——上下换台、
            # 左右侧栏全失效，看起来就是「按键失灵」。而没走这条分支的
            # 空格/OK 一直是好的（页面自己 keydown 处理暂停），说明「把控制权
            # 交回 Qt、让事件按正常派发进 web」才是通的。
            # 所以这里只负责把焦点抢到 web 上，然后返回 False 放行。
            try:
                self.activateWindow()
                self.web.setFocus()
            except (AttributeError, RuntimeError):
                pass
            return False
        return None

    def _handle_web_album_key(self, key):
        """自建相册/云盘页按键：返回键先问页面逐级退，其余交给页面。"""
        if (key in (Qt.Key.Key_Escape, Qt.Key.Key_Back)
                and not self._album_url_is_album(self.web.url())):
            # 光鸭云盘这类自带层级的应用会暴露 window.__tvBack()：
            # 有上一级就自己回，返回 false 说明已在根目录，才退出到桌面。
            def _on_local_back(res, w=self):
                if res is True:
                    return
                try:
                    w._go_back_now()
                except Exception:
                    pass

            def _fire_local_back(w=self):
                try:
                    if w.web is not None:
                        w.web.page().runJavaScript(
                            # 逐级退：① 页面里的播放器 ② 应用自己的层级
                            # 返回钩子 window.__tvBack() ③ 退出到桌面。
                            #
                            # 为什么先问播放器，而不是只调 __tvBack（1.9.65
                            # 就是这样）：光鸭确实暴露了 __tvBack（app.js
                            # 第 325 行，按 侧栏/菜单/搜索/视图/目录 逐级退），
                            # preview.js 也想把它包一层接管播放器 —— 但那个
                            # wrapTvBack() 是一次性守卫，且 index.html 是
                            # preview.js 在前、app.js 在后，首次执行时
                            # window.__tvBack 还不存在，于是永久跳过。
                            # 真机实测：页面刚加载完 String(__tvBack) 是
                            # 433 字符的原始版本、没有 wrappedTvBack，只有
                            # 开过一次播放器（openPreview 里会再调一次
                            # wrapTvBack）才补上。也就是说「播放器开着 ->
                            # __tvBack 会关播放器」靠的是运气，取决于这中间
                            # 有没有触发过 openPreview。
                            # 直接把 back 翻成 Escape 交给 preview.js 自己的
                            # onKeyDown（第 1762 行）是稳的：它自己就在
                            # Escape 里做 侧栏 -> 播放器菜单 -> 关窗 的逐级
                            # 判断，与我们想表达的语义完全一致。
                            "(function(){"
                            "try{var r=window.__fnosTvPlayerRemote;"
                            "if(r&&r.onKey&&r.onKey('back'))return true;}catch(e){}"
                            "try{return window.__tvBack ? window.__tvBack() : false;}"
                            "catch(e){return false;}})()", 0, _on_local_back)
                except RuntimeError:
                    pass

            QTimer.singleShot(0, _fire_local_back)
            return True
        if key in (Qt.Key.Key_Escape, Qt.Key.Key_Back):
            def _on_album_back(res, w=self):
                if res is True:
                    return
                try:
                    w._go_back_now()
                except Exception:
                    pass

            def _fire_album_back(w=self):
                try:
                    if w.web is not None:
                        w.web.page().runJavaScript(
                            "(function(){try{return window.__albumBack ? window.__albumBack() : false;}"
                            "catch(e){return false;}})()", 0, _on_album_back)
                except RuntimeError:
                    pass

            QTimer.singleShot(0, _fire_album_back)
            return True
        return False

    def _handle_web_field_nav(self, key):
        """网页输入框内上下键切表单字段；左右键放行给浏览器。"""
        if key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            return False        # 光标左右移动交给浏览器原生
        # 上下键 = 切字段，必须由**外壳层**做，不能指望页面：
        #   - 浏览器原生在单行 input 里按 Down 只是「光标到行尾」，焦点
        #     不动 —— 遥控器用户永远进不了密码框（真机登录页就是这样）；
        #   - tv_inject.js 在 /login 直接 return（第 435 行），
        #     tv_login_helper.js 只负责填表，两者都不做字段导航。
        # 例外一：TV 内容页（/v/、/music/、直播页）——那里注入层已经实现
        # 同一套字段切换，两边都做会一次跳两格。
        # 例外二：8766/8767 是自带完整按键处理的独立应用（相册、云盘），
        # 它们的表单由页面自己管。
        try:
            url = self.web.url() if self.web is not None else None
        except (RuntimeError, AttributeError):
            url = None
        if url is not None and (self._is_tv_key_page()
                                or self._is_tv_album_page(url)):
            return False
        d2 = "up" if key == Qt.Key.Key_Up else "down"
        self.last_action = "FIELD_" + d2.upper()

        def _fire_field_nav(w=self, dd=d2):
            try:
                if w.web is not None:
                    w.web.page().runJavaScript(_field_nav_js(dd), 0)
            except RuntimeError:
                pass
        # 和导航探针同理：回调式 runJavaScript 不能在这个上下文同步发起
        QTimer.singleShot(0, _fire_field_nav)
        return True             # 已接管：不让原生再把光标挪到行尾

    def _handle_web_ok_probe(self):
        """应用页 OK：先问页面是否处理，页面不管时探测输入框并弹软键盘。"""
        # OK 键：单一协议 —— 先问页面「你处理了吗」，只有页面不管（'NOT'）
        # 时才由 launcher 兜底探测输入框、必要时弹软键盘。
        # 按键本身仍然放行给 Chromium（返回 False），保留原生 Enter 语义
        # （按钮激活/表单提交），但键盘弹不弹由页面的回答决定，避免
        # “页面已经处理了、launcher 还去弹键盘”的双副作用。
        probe = ("(function(){var a=document.activeElement;"
                 "if(a&&(a.tagName==='INPUT'||a.tagName==='TEXTAREA'||a.isContentEditable))"
                 "return 'INPUT';return 'PAGE';})()")

        def _on_ok_handled(handled, w=self):
            """页面是否已经处理了这次 OK。'NOT' 才需要 launcher 兜底。"""
            if handled == "HANDLED":
                return
            if w.page_name() != "web":
                return          # 期间可能已经退出应用
            try:
                w.web.page().runJavaScript(probe, 0, _on_ok_probe)
            except RuntimeError:
                pass

        def _on_ok_probe(res, w=self):
            try:
                # 回调是异步的：期间用户可能已经退出应用，必须再确认一次
                # 仍然在应用页，否则键盘会弹到首页上去（真实 bug）。
                if res == "INPUT" and w.page_name() == "web":
                    w._kbd_open()
            except Exception:
                pass

        def _fire_ok_probe(w=self):
            try:
                if w.web is not None:
                    w._ask_page("ok", _on_ok_handled)
            except RuntimeError:
                pass

        QTimer.singleShot(0, _fire_ok_probe)

    def _handle_web_nav_key(self, key, name, is_auto):
        """应用页方向键：交给页面探针；页面不管则走 NAV 动作。"""
        # 上下键要不要由启动器接管，取决于这个页面是不是 TV 内容页：普通
        # 网页（面板、系统信息页…）的上下键必须原样递给 Chromium，否则页面
        # 滚不动（真机现象就是「网页滚不动」，e2e 里 last_action 记成
        # NAV_DOWN）。判据用 URL，同步可得；不能用「注入标记」，那是异步点上
        # 的，按键常常比它先到。
        #
        # 左右键**不设这道闸**：它们不触发滚动，语义是「焦点移动 / 快进快退」，
        # 本来就要走页面 API（_ask_page('left'/'right')）——页面不认就什么都不
        # 做，认了才 seek。真机 8765 直播页的左右是侧栏、不该 seek，那一条由
        # 长按判定里的 _is_tv_live_page 单独排除，不靠这里拦。若在这里一并拦掉，
        # 非影视页（例如 e2e 用本地 HTTP 服务器扮演的播放页）按住左右就再也
        # 快进不了——那不是安全加固，是把功能砍了。
        if (key in (Qt.Key.Key_Up, Qt.Key.Key_Down)
                and not self._is_tv_key_page()):
            self.last_action = Action.PASS.name
            return False
        # 方向键实时探测：焦点在输入框内（登录页/表单）→ 聚焦下一/上一表单字段
        # （登录页按 Down 到密码框）；否则执行原 NAV 动作（卡片导航等）。
        # 用 runJavaScript 回调分支，替代滞后的 2 秒采样。
        d2 = {"Key_Up": "up", "Key_Down": "down",
              "Key_Left": "left", "Key_Right": "right"}[name]

        def _on_nav_probe(res, w=self, k=key, dd=d2, auto=is_auto):
            print("[key] nav-probe CB:", repr(res), flush=True)
            try:
                if res == "DONE":
                    return  # 页面端已处理（聚焦输入框/字段导航）
                w.last_action = "NAV_" + dd.upper()
                if k in (Qt.Key.Key_Left, Qt.Key.Key_Right):
                    # 探针是异步的：回调回来时用户可能早就松手了。
                    # 只有这个键此刻仍按着才启动长按判定，否则就变成
                    # 「短按一次 → 永久快进」（真机 2026-11-18 复现）。
                    held = getattr(w, "_keys_held", None)
                    still_down = held is None or k in held
                    if (not auto and still_down and not w.kbd_visible
                            and not w._is_tv_live_page(w.web.url())):
                        w._long_press_key = k
                        w._long_press_timer.start(w._long_press_interval)
                w._run({"up": Action.NAV_UP, "down": Action.NAV_DOWN,
                        "left": Action.NAV_LEFT,
                        "right": Action.NAV_RIGHT}[dd], None)
            except Exception as e:
                print("[key] nav-probe EXC:", repr(e), flush=True)

        probe_nav = (
            "(function(){"
            "var inputs=[].slice.call(document.querySelectorAll("
            "'input,textarea,select')).filter(function(e){"
            "return e.offsetWidth>0 && e.type!=='hidden';});"
            "var a=document.activeElement;"
            "if(a&&(a.tagName==='INPUT'||a.tagName==='TEXTAREA'||a.isContentEditable)){"
            "var i=inputs.indexOf(a);"
            "var n=inputs[i+1];"
            "if(n){try{n.focus({preventScroll:false});}catch(e){}"
            "try{n.scrollIntoView({block:'center'});}catch(e){}}"
            "return 'DONE';}"
            "if(inputs.length>0){"
            "try{inputs[0].focus({preventScroll:false});}catch(e){}"
            "try{inputs[0].scrollIntoView({block:'center'});}catch(e){}}"
            "return 'DONE';}"
            "return 'NAV';"
            "})()"
        )
        # runJavaScript 的回调不能在 eventFilter（按键处理上下文）里同步发起，
        # 否则回调丢失。挪到 QTimer.singleShot(0) 的下一轮事件循环执行。
        def _fire_nav_probe():
            try:
                if self.web is not None:
                    self.web.page().runJavaScript(probe_nav, 0, _on_nav_probe)
            except RuntimeError:
                pass
        QTimer.singleShot(0, _fire_nav_probe)

    NAV_FALLBACK_KEYS = (
        Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Left, Qt.Key.Key_Right,
        Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Escape, Qt.Key.Key_Back,
        Qt.Key.Key_Space, Qt.Key.Key_PageDown, Qt.Key.Key_PageUp,
    )

    KEY_DEDUPE_SECONDS = 0.6

    # 首页/列表页按住方向键的连移节流（秒）：X 的自动重复间隔只有几十毫秒，
    # 直接用会让「按一下」变成「一路冲到底」（真机 2026-12-04）。
    NAV_REPEAT_MIN = 0.18

    def _page_click_active(self):
        """给当前焦点元素补一次 click（自绘卡片不响应 Return 时兜底）。"""
        try:
            if self.web is None:
                return
            js = ("(function(){try{"
                  "var r=window.__fnosTvPlayerRemote;"
                  "if(r&&r.onKey&&r.onKey('ok'))return 'HANDLED';"
                  "if(window.__fnosTVNative&&window.__fnosTVNative.state().visible)"
                  "{window.__fnosTVNative.activate();return 'HANDLED';}"
                  "var a=document.activeElement;"
                  "if(a&&typeof a.click==='function'){a.click();return 'CLICKED';}"
                  "return 'NONE';}catch(e){return 'ERR';}})()")
            self.web.page().runJavaScript(js, 0, lambda r: None)
        except RuntimeError:
            pass

    def _release_fallback(self, key, event):
        """KeyPress 丢失时的兜底：把这次 release 当作一次按键处理。

        真机的 USB 遥控器经常一次按键送来 KeyPress + KeyRelease + 又一个
        KeyRelease（重复 release）。所以去重不能看「有没有 press 记录」——
        那第二次 release 会当成 press 丢失，于是同一个动作做两遍（跳两格）。
        统一按「这个键最近一次触发动作的时间」做 0.6 秒去重。
        """
        now = time.monotonic()
        # 交接窗口里没有「press 丢了」这回事，只有「这一下是应用那边的」。
        if now < getattr(self, "_input_guard_until", 0.0):
            return
        if now - self._key_press_at.get(key, 0.0) < self.KEY_DEDUPE_SECONDS:
            return      # press 正常收到了（可能走了探针分支），别重复触发
        if now - self._key_action_at.get(key, 0.0) < self.KEY_DEDUPE_SECONDS:
            return
        if key not in self.NAV_FALLBACK_KEYS:
            return
        # 只给「移动/翻页」这类幂等键兜底。OK/返回合成出来的是一次货真价实的
        # 提交动作——真机 2026-12-04：红果按 OK 退出，应用消失的瞬间那个 KeyRelease
        # 落到刚恢复的桌面，被这里补成一次 OK，于是第一个磁贴被点开。
        if key in OK_KEYS or key in ESC_KEYS or key in MENU_KEYS:
            return
        # 窗口刚被切走过（交接、被压到后面）就别补了：焦点不在自己手上时，
        # release 只是上一段交互的尾巴。
        try:
            if not (self.isActiveWindow() or QApplication.activeWindow() is self):
                return
        except (RuntimeError, AttributeError):
            pass
        try:
            action = route_key(self.page_name(), self.kbd_visible, key,
                               Qt.KeyboardModifier.NoModifier)
        except Exception:
            return
        if action is Action.PASS:
            return
        self._key_action_at[key] = now
        self._run(action, event)

    def _run(self, action, event):
        if action is Action.CONSUME:
            return
        if action is Action.KBD_OPEN:
            self._kbd_open_or_player()
        elif action is Action.KBD_CLOSE:
            self._kbd_close()
        elif action is Action.KBD_FORWARD:
            self.kbd.keyPressEvent(event)
        elif action is Action.FOCUS_PREV:
            self._move_focus(-1)
        elif action is Action.FOCUS_NEXT:
            self._move_focus(1)
        elif action is Action.HOME_UP:
            self._move_home(0, -1)
        elif action is Action.HOME_DOWN:
            self._move_home(0, 1)
        elif action is Action.OPEN_LIST:
            self.show_list()
        elif action is Action.OPEN_FOCUSED:
            self.activate_focused()
        elif action is Action.LIST_PREV:
            self._move_list(-1, 0)
        elif action is Action.LIST_NEXT:
            self._move_list(1, 0)
        elif action is Action.LIST_UP:
            self._move_list(0, -1)
        elif action is Action.LIST_DOWN:
            self._move_list(0, 1)
        elif action is Action.BACK:
            self.go_back()
        elif action is Action.WEB_BACK:
            self._web_back()
        elif action is Action.TOGGLE_FULL:
            self._toggle_full()
        elif action is Action.OPEN_MENU:
            self._open_menu()
        elif action is Action.VOLUME_UP:
            self._volume_up()
        elif action is Action.VOLUME_DOWN:
            self._volume_down()
        elif action is Action.VOLUME_MUTE:
            self._volume_mute_toggle()
        elif action is Action.NAV_UP:
            self._navigate("ArrowUp")
        elif action is Action.NAV_DOWN:
            self._navigate("ArrowDown")
        elif action is Action.NAV_LEFT:
            self._navigate("ArrowLeft")
        elif action is Action.NAV_RIGHT:
            self._navigate("ArrowRight")

    def _on_long_press(self):
        """左右键长按触发：先跳一步，然后进入连续快进/快退。"""
        key = self._long_press_key
        if key not in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            self._long_press_key = None
            return
        # 保险：定时器可能是上一次按键残留的（短按竞态），键已松开就不再连发
        held = getattr(self, "_keys_held", None)
        if held is not None and key not in held:
            self._long_press_key = None
            self._long_repeat_timer.stop()
            return
        self._long_press_key = key        # 保留，供重复定时器使用
        self._seek_step(key)
        self._long_repeat_timer.start()

    def _on_long_repeat(self):
        key = self._long_press_key
        if key not in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            self._long_repeat_timer.stop()
            return
        # 自愈：键已松开（release 丢了或竞态）→ 立刻停，不能让画面一直快进
        held = getattr(self, "_keys_held", None)
        if held is not None and key not in held:
            self._long_press_key = None
            self._long_repeat_timer.stop()
            return
        self._seek_step(key)

    def _seek_step(self, key):
        if key == Qt.Key.Key_Right:
            self._seek_forward()
        elif key == Qt.Key.Key_Left:
            self._seek_backward()

    # ---- 按键单一所有权：launcher 只负责「问页面要不要处理」 ----
    # 约定：页面侧返回 'HANDLED' 表示已处理，'NOT' 表示没人管。
    # 播放页的 seek / 焦点移动 / OSD 都是页面自己的事（tv_player_remote.js、
    # tv_inject.js），launcher 不再自己动 video.currentTime —— 之前两处都在 seek，
    # 一次按键会跳两倍时长。
    # 方向键必须先问页面自己的导航（fnosTvPlayer.navigate）。
    # 坑：以前直接把 'left' 传进去，而播放页的 navigate() 只认 'ArrowLeft'，
    # 于是直播里左右键完全没反应（遥控器实测 2026-11-16）。
    ASK_JS = (
        "(function(a){"
        "var p=window.fnosTvPlayer;"
        "var r=window.__fnosTvPlayerRemote;"
        "var n=window.__fnosTVNative;"
        "var dir={up:'ArrowUp',down:'ArrowDown',left:'ArrowLeft',right:'ArrowRight'}[a];"
        "if(dir&&p&&p.navigate&&p.navigate(dir))return 'HANDLED';"
        "if(a==='fwd'||a==='back'){"
        "var d=(a==='fwd')?'right':'left';"
        "if(r&&r.onKey&&r.onKey(d))return 'HANDLED';"
        "var v=document.querySelector('video');"
        "if(v&&v.duration){"
        "v.currentTime=Math.max(0,Math.min(v.duration,"
        "v.currentTime+((a==='fwd')?5:-5)));return 'HANDLED';}"
        "return 'NOT';}"
        "if(r&&r.onKey&&r.onKey(a))return 'HANDLED';"
        "if(n&&n.state&&n.state().visible){"
        "if(a==='up')n.move(-1,0);else if(a==='down')n.move(1,0);"
        "else if(a==='left')n.move(0,-1);else n.move(0,1);"
        "return 'HANDLED';}"
        "if(window.__fnosTV&&window.__fnosTV.navigate&&"
        "window.__fnosTV.navigate(a))return 'HANDLED';"
        "return 'NOT';"
        "})(%s)"
    )

    def _ask_page(self, action, cb=None):
        """把按键语义交给页面，返回是否有人处理。"""
        try:
            js = self.ASK_JS % json.dumps(action)
            self.web.page().runJavaScript(js, 0, cb or (lambda r: None))
        except (RuntimeError, AttributeError):
            if cb:
                cb("NOT")

    def _open_menu(self):
        """菜单键（☰）：网页应用交给页面自己的 __fnosTvMenu 钩子，
        首页/列表页当作「全部应用」入口。"""
        if self.page_name() != "web":
            self.show_list()
            return
        js = ("(function(){try{var f=window.__fnosTvMenu;"
              "if(typeof f==='function'){f();return 'HANDLED';}}"
              "catch(e){}return 'NOT';})()")

        def _done(res):
            if str(res).strip().strip('\'"') != "HANDLED":
                self._show_native_hint("本页没有应用内菜单")
        try:
            self.web.page().runJavaScript(js, _done)
        except (AttributeError, RuntimeError):
            pass

    def _navigate(self, direction):
        """方向键：交给页面（播放器遥控 → 原生焦点层 → 注入层兜底）。"""
        d2 = {"ArrowUp": "up", "ArrowDown": "down",
              "ArrowLeft": "left", "ArrowRight": "right"}[direction]
        self._ask_page(d2)

    def _navigate_left_right(self, key):
        """左右键短按释放：移动焦点。"""
        direction = "ArrowLeft" if key == Qt.Key.Key_Left else "ArrowRight"
        self._navigate(direction)

    def _seek_forward(self):
        """快进 5 秒（由页面执行，launcher 不重复插手）。"""
        self._ask_page("fwd")

    def _seek_backward(self):
        """快退 5 秒（由页面执行）。"""
        self._ask_page("back")

    # keyPressEvent 故意不做路由：事件过滤器已经统一处理，这里再处理一次
    # 就是重复处理（1.5.x 的双处理 bug）。PASS 的键交给 Qt 默认行为。
    def keyPressEvent(self, ev):
        super().keyPressEvent(ev)


class NativeAppMixin:
    """原生应用启动/退出/幕布/后端依赖与返回键栈。"""

    # ---- 页面切换
    NAS_CK_TTL = 900          # 15 分钟主动续一次

    def _ensure_nas_cookie(self, force=False):
        """确保浏览器里有一份**有效**的 NAS 会话（ost）。

        为什么要主动续：飞牛统一网关（/app/<pkg>/、/cgi/ThirdParty/...）校验的就是
        ost，过期后整页只剩一行 "invalid token"——面板新添加的第三方应用全是这类
        URL，用户看到的就是白屏 + invalid token。
        这里用面板里的账号在服务端重新登录（0.12 秒）再把 cookie 注入 Chromium。
        """
        now = time.time()
        if not force and now - getattr(self, "_nas_ck_at", 0.0) < self.NAS_CK_TTL:
            return
        if getattr(self, "_nas_ck_thread", None) is not None and                 self._nas_ck_thread.is_alive():
            return

        def _work():
            try:
                creds = self._album_creds()
                if not creds:
                    return
                sys.path.insert(0, "/usr/local/bin/fnos-tv-album")
                import cdp_cookies
                import fnos_login
                ck = fnos_login.login(self.nas_url, creds[0], creds[1])
                if not ck:
                    return
                n = cdp_cookies.write_cookies(self.nas_host, ck)
                if n:
                    self._nas_ck_at = time.time()
                    print("[tv] NAS 会话已续期并注入（%d）" % n, flush=True)
            except Exception as exc:
                print("[tv] 续期 NAS 会话失败：%r" % (exc,), flush=True)

        self._nas_ck_thread = threading.Thread(target=_work, name="nas-ck", daemon=True)
        self._nas_ck_thread.start()

    def _open_plugin(self, app, idx):
        """打开一个插件磁贴。返回 True 表示「当作网页页继续走 open_app 后半段」。

        三种落地：
          * 有 web 页 → 拼回环地址，走现有网页流程（Cookie/焦点/返回都白拿）
          * 有 native 页 → 走现有原生应用流程（幕布、收尸、分辨率都白拿）
          * 都没有 → 只给插件发一次 action（纯数据挂件，OK 就是「按一下」）
        """
        pid = str(app.get("plugin") or "")
        host = self._ensure_plugin_host()
        man = {}
        try:
            ent = (host.workers.get(pid).entry if host else None) or {}
            man = ent.get("manifest") or {}
        except (AttributeError, KeyError):
            man = {}
        pages = man.get("pages") or []
        web = next((p for p in pages if p.get("kind") == "web"), None)
        native = next((p for p in pages if p.get("kind") == "native"), None)
        if web and plugin_registry is not None:
            url = plugin_registry.base_url(web)
            if url:
                self.urls[idx] = url
                return True
        if native:
            base = str(man.get("_dir") or app.get("dir") or "")
            cmd = os.path.join(base, native["cmd"]) if base else ""
            if cmd and os.path.isfile(cmd):
                self._launch_native({"name": app.get("name") or pid, "cmd": cmd})
                return False
        # 纯数据挂件：OK 就是「按一下」。有 on_ok 的插件自己会弹提示，
        # 这里再弹一句「没有页面」就成了报错（用户会以为装坏了）。
        on_ok = (man.get("on_ok") or {}) if isinstance(man, dict) else {}
        if host is not None:
            host.action(pid, str(on_ok.get("name") or "ok"))
        if not on_ok:
            self._plugin_toast("%s 是纯数据挂件" % (app.get("name") or pid)
                               if not pages else "插件页面还没就绪")
        return False

    def open_app(self, idx):
        if not (0 <= idx < len(self.urls)):
            return
        catalog = getattr(self, "catalog", [])
        app = catalog[idx] if 0 <= idx < len(catalog) else None
        if isinstance(app, dict) and app.get("type") == "voice":
            self._voice_active_name = self._active_window_name()
            self._voice_start(force_command=True)
            return
        if isinstance(app, dict) and app.get("type") == "plugin":
            if not self._open_plugin(app, idx):
                return
            app = dict(app)
            app["type"] = "web"
        if isinstance(app, dict) and app.get("type") == "native":
            self._launch_native(app)
            return
        self._kbd_close()
        self._web_recreate()               # 新建视图：Chromium 管线随之重启
        # 不手动 remap 合成面：新视图的窗口由 Chromium 自行创建并映射；
        # 旧周期残留的已-unmap 合成面保持不可见，等 Chromium 回收。
        # 恢复网页渲染
        self.web.page().setVisible(True)
        self.web.page().setLifecycleState(QWebEnginePage.LifecycleState.Active)
        self.web.move(0, 0)
        self.web.show()
        url = self.urls[idx]
        backend_port = 0
        try:
            parts = urlsplit(url)
            if parts.hostname in ("127.0.0.1", "localhost") and parts.port:
                backend_port = int(parts.port)
        except (ValueError, TypeError):
            backend_port = 0
        backend_ready = True
        if backend_port:
            backend_ready = self._ensure_backend(backend_port)
            if backend_ready:
                # 端口在听不代表上游活着（壳型后端会回 503），这里再验一次。
                backend_ready = self._ensure_upstream(url, backend_port)
        try:
            if url.startswith(self.nas_url):
                self._ensure_nas_cookie()
        except Exception:
            pass
        # 记录本次应用的入口地址：返回键判断「上一页还在不在这个应用里」用
        self._app_entry_url = url
        if backend_ready:
            self._pending_load_url = ""
            self.web.load(QUrl(url))
        else:
            # 后端还没监听就 load 只会得到 Chromium 的错误页，且错误页不自
            # 己重试。改成就绪再加载（真机 2026-11-29：相册打不开就是这个）。
            name = ""
            if isinstance(app, dict):
                name = str(app.get("name") or "")
            self._load_when_backend_ready(url, backend_port, name)
        self.stack.setCurrentWidget(self.web)
        self.web.setFocus()
        try:
            self._native_scan.start()      # 兜底扫描：编码不支持的视频交给 mpv
        except (AttributeError, RuntimeError):
            pass

    def _load_when_backend_ready(self, url, port, name="", deadline=None):
        """本地后端还没监听时先别 load，等它起来再加载。

        为什么不再「照旧加载」：连不上时 Chromium 渲染的是自己的错误页
        （ERR_CONNECTION_REFUSED），那个页面**不会自动重试**，用户就一直
        卡在「无法访问此网站」上（真机 2026-11-29 相册就是这样）。这里给一
        条「正在启动…」提示，轮询端口，就绪后 load；超时才硬着头皮加载。
        """
        if deadline is None:
            deadline = time.time() + 20.0
        self._pending_load_url = url
        try:
            self.exit_hint.flash("正在启动%s…" % (name or "应用"), ms=0)
        except (AttributeError, RuntimeError):
            pass

        def poll():
            # 等待期间换成别的应用或回首页：这次加载作废，别把页面抢回来
            if getattr(self, "_pending_load_url", "") != url:
                return
            try:
                if self.stack.currentWidget() is not self.web:
                    self._pending_load_url = ""
                    try:
                        self.exit_hint.hide()
                    except (AttributeError, RuntimeError):
                        pass
                    return
            except (AttributeError, RuntimeError):
                pass
            if port_open(port):
                self._pending_load_url = ""
                try:
                    self.exit_hint.hide()
                except (AttributeError, RuntimeError):
                    pass
                print("[tv] 后端 :%d 就绪，加载页面" % port, flush=True)
                self.web.load(QUrl(url))
                self.web.setFocus()
                return
            if time.time() >= deadline:
                self._pending_load_url = ""
                try:
                    self.exit_hint.hide()
                except (AttributeError, RuntimeError):
                    pass
                print("[tv] 后端 :%d 等不到监听（20 秒），直接加载页面" % port,
                      flush=True)
                self.web.load(QUrl(url))
                return
            QTimer.singleShot(250, poll)

        QTimer.singleShot(250, poll)

    def closeEvent(self, ev):
        """退出电视桌面/会话时，先收掉子应用和 mpv，绝不留后台播放。"""
        try:
            self._wake_stop()
        except Exception:
            pass
        try:
            self._asr_stop()
        except Exception:
            pass
        self._shutdown_native()
        host = getattr(self, "_plugin_host", None)
        if host is not None:
            try:
                host.stop()      # 插件是子进程，桌面退出不能留孤儿
            except Exception as exc:      # noqa: BLE001
                print("[tv] 停插件宿主失败：%r" % (exc,), flush=True)
        super().closeEvent(ev)

    def _fit_desktop_size(self):
        """把启动器窗口重新压到当前屏幕尺寸。

        xrandr 从播放模式(1080p)切回 4K 后，Qt 的 screen geometry 事件可能
        比 xrandr 返回晚；只在 _native_finished 里 resize 一次会仍按 1080p
        尺寸铺，屏幕左上角 1/4 是桌面、其余全黑（真机 2026-11-24 实测）。
        这里按实际窗口 screen 的 geometry 再压一次，并延时补一次兜底。
        """
        try:
            scr = self.screen()
            if scr is None:
                return
            geo = scr.geometry()
            if not valid_screen_geometry(geo):
                return
            self.setMinimumSize(1, 1)
            if self.width() != geo.width() or self.height() != geo.height():
                self.resize(geo.size())
            self.move(geo.topLeft())
            self.enter_kiosk()
        except (AttributeError, RuntimeError):
            pass

    def _shutdown_native(self):
        proc = getattr(self, "_native_proc", None)
        self._native_proc = None
        if proc is not None:
            try:
                pid = int(proc.processId())
            except (TypeError, ValueError):
                pid = 0
            try:
                proc.terminate()
                proc.waitForFinished(2000)
            except Exception:
                pass
            if pid:
                try:
                    terminate_pids([pid], grace=1.5)
                except Exception:
                    pass
        self._reap_orphan_mpv("退出桌面")

    def _reap_stale_native(self, where):
        """收掉除「正在跑的那个应用」之外，还留在屏幕上的原生应用窗口/进程。

        触发点见 reap_stale_native_apps 的注释。这里只负责把当前子进程 pid
        排除掉——正在播的应用绝不能被自己人杀掉。
        """
        keep = set()
        proc = getattr(self, "_native_proc", None)
        if proc is not None:
            try:
                pid = int(proc.processId())
                if pid > 0:
                    keep.add(pid)
            except (TypeError, ValueError):
                pass
        try:
            killed = reap_stale_native_apps(
                os.getpid(), keep,
                log=lambda m: print("[tv] %s %s" % (where, m), flush=True),
                cmd_names=native_app_cmds(getattr(self, "catalog", ())))
        except Exception as exc:                       # 收尸失败不能影响进/退应用
            print("[tv] %s 收尸异常：%r" % (where, exc), flush=True)
            return
        if killed:
            print("[tv] %s 收掉残留原生应用 pid=%s" % (where, killed), flush=True)

    def _show_curtain(self, name):
        """拉应用前先盖黑幕，等子进程真建出窗口再收。"""
        try:
            self._curtain_label.setText(("正在打开 %s…" % name) if name else "")
            self._curtain.setGeometry(self.rect())
            self._curtain.raise_()
            self._curtain.show()
        except RuntimeError:
            pass
        self._curtain_ticks = 0
        self._curtain_timer.start()

    def _hide_curtain(self):
        try:
            self._curtain_timer.stop()
        except RuntimeError:
            pass
        try:
            self._curtain.hide()
        except RuntimeError:
            pass

    def _curtain_tick(self):
        """等原生应用接管键盘（= 它的窗口已经在前台），再把幕布收起来并让出屏幕。

        让出屏幕必须真正 hide()/unmap 启动器，不能只 lower()：
        1. 启动器停在应用窗口下面时 isVisible() 仍为 True，宠物/磁贴/网页
           定时器会继续绘制，4K30 的 cage 合成压力大，DRM pageflip 偶发
           EBUSY，旧桌面帧会残留在交换缓冲里从全屏应用下方闪出来；
        2. X 根窗口启动时已刷成黑色（set_root_black），应用退出瞬间
           finished 回调会立刻 show() 启动器，空档是黑色而不是旧版默认
           的灰色织纹，不会出现之前的灰屏。
        """
        self._curtain_ticks += 1
        proc = getattr(self, "_native_proc", None)
        if proc is None:
            self._hide_curtain()
            return
        ready = False
        try:
            act = int(subprocess.run(["xdotool", "getactivewindow"],
                                     capture_output=True, text=True,
                                     timeout=2).stdout.strip() or 0)
        except (OSError, ValueError, subprocess.SubprocessError):
            act = 0
        if act and act != int(self.winId()):
            ready = True
        # 8 秒兜底：应用如果一直不抢焦点，也先把幕布收了（窗口已在下面，看不见）
        if ready or self._curtain_ticks >= 66:
            print("[tv] 原生应用已接管前台（%.1f 秒），收起幕布并让出屏幕"
                  % (self._curtain_ticks * 0.12), flush=True)
            self._hide_curtain()
            try:
                self.hide()
            except RuntimeError:
                pass
            # 刚刚换成应用持有前台：键盘焦点这一两帧还在换手，按键不归桌面。
            self._guard_input(0.3, "应用已接管前台")

    def _vis_guard_tick(self):
        """没有任何原生应用在跑、桌面却不在前台 → 立刻把它拉回来。

        真机出现过一次：应用秒退/子进程没起来，启动器已经让出屏幕，屏幕上只剩
        一片没有 UI 的空白，遥控器全部失灵，只能重登。正常切应用时
        _native_proc 一定在跑，这里不会误触发；网页应用和对话框的焦点窗口
        仍然是启动器自己，也不会被误判。
        """
        try:
            proc = getattr(self, "_native_proc", None)
            if proc is not None:
                if proc.state() != QProcess.ProcessState.NotRunning:
                    return
                # 进程已退出但 finished 还没回来：交给 _native_finished，别抢
                if self._curtain_timer.isActive():
                    return
            if not self.isVisible():
                print("[tv] 桌面窗口被藏起来了，强制恢复", flush=True)
            else:
                try:
                    out = subprocess.run(["xdotool", "getactivewindow"],
                                         capture_output=True, text=True,
                                         timeout=2)
                    if out.returncode != 0:
                        # cage/Xwayland 根less 模式没有 EWMH WM，读不到
                        # _NET_ACTIVE_WINDOW；以前把失败当 0 → 每 2 秒都
                        # show/raise/activateWindow/enter_kiosk，桌面可见却被
                        # 反复「恢复」，首页磁贴焦点一会儿有一会儿没。
                        # 看不到焦点就不要抢：桌面本身是可见的。
                        return
                    act = int((out.stdout or "0").strip() or 0)
                except (OSError, ValueError, subprocess.SubprocessError):
                    return
                if not act or act == int(self.winId()):
                    return
                print("[tv] 桌面不在前台（无原生应用在跑），强制恢复", flush=True)
            self.stack.setCurrentWidget(self.home)
            self.show()
            self.raise_()
            self.activateWindow()
            self.enter_kiosk()
        except (RuntimeError, AttributeError):
            pass

    def _guard_input(self, seconds, why="", nav_seconds=None):
        """交接窗口：这段时间内收到的按键丢弃（自动重复还会顺延窗口）。

        进出原生应用时，屏幕上的"前台"在启动器和应用之间换手：应用刚建出窗口
        的那一两百毫秒、应用窗口刚销毁的那一两百毫秒，按下/松开的按键到底该归
        谁本来就是糊涂账。以前靠 hide() 让启动器收不到，现在改成 lower() 之后
        它会照单全收——于是同一个按键在应用里执行一次、回桌面又执行一次。

        nav_seconds：应用退出后的方向键可放行时间（默认与整段 guard 相同）。
        退出后用户常立刻按方向键：应用窗口销毁本身要几十到几百毫秒，固定再等
        80ms 仍会吃掉第一下，所以退出场景对非自动重复的方向键立即放行；只挡
        自动重复与迟到 release，其它键仍守满 0.6s。
        """
        now = time.monotonic()
        until = max(getattr(self, "_input_guard_until", 0.0),
                    now + float(seconds))
        self._input_guard_until = until
        self._input_guard_cap = now + 2.0
        nav_until = until if nav_seconds is None else now + float(nav_seconds)
        self._input_guard_nav_until = min(
            until, max(getattr(self, "_input_guard_nav_until", 0.0), nav_until))
        if why:
            print("[tv] 输入交接窗口 %.1fs（%s）" % (float(seconds), why), flush=True)

    def _launch_native(self, app):
        """启动原生（非网页）应用：藏起 kiosk 窗口，子进程退出后自动回首页。"""
        cmd = str(app.get("cmd") or "").strip()
        if not cmd:
            return
        if getattr(self, "_native_proc", None) is not None:
            return
        # 黑幕必须第一个盖上去：下面的收尸、切页、特别是 enter_playback_mode()
        # 的 xrandr 切模式都是阻塞调用（4K30 下能花几百毫秒）。以前幕布放在它们
        # 后面，语音指令先在 _voice_launch_cmd 里把语音浮层收掉，再等 xrandr
        # 返回才盖幕布 —— 这段空档桌面首页就整屏露出来了（音乐启动闪一回桌面）。
        self._show_curtain(app.get("name") or "")
        self._kbd_close()
        try:
            self._native_scan.stop()
        except (AttributeError, RuntimeError):
            pass
        try:
            self._overlay_stop_quiet()
        except Exception:
            pass
        # 进新应用前先收尸：上一轮（或更早）留下的孤儿窗口必须清掉。
        # 不清的话，hide() 的瞬间那张旧窗口就露出来了（「闪一下红果首页」），
        # 而且单实例的应用会以为「已经有一个实例在跑」直接退出，永远进不去。
        self._reap_stale_native("进新应用前")
        self.stack.setCurrentWidget(self.home)
        # 先切 1080p60 再拉应用：4K30 输出下 GPU 合成只有 ~12fps，怎么调解码
        # 都是 PPT。切换要在子进程创建前完成，应用窗口才会按新屏尺寸铺满。
        self._playback_mode = enter_playback_mode()
        # 注意：这里**不能**立刻 self.hide()，也绝不能把幕布盖在切模式之后：
        # 黑幕一直盖到 _curtain_tick 确认子进程真的把窗口映射到前台。
        # 拉起应用这一下本身不该被当成操作（用户是"按 OK 打开"，那一下的自动
        # 重复不能落进新应用里）。
        self._guard_input(0.8, "拉起 %s" % (app.get("name") or "原生应用"))
        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        proc.finished.connect(lambda *_, _p=proc: self._native_finished(_p))
        proc.errorOccurred.connect(lambda *_, _p=proc: self._native_finished(_p))
        # 子进程的输出以前进了 QProcess 的管道就没人读：直播的 log()、Python 的
        # 异常栈、pactl 的报错，在 ~/.xsession-errors 里一行都看不到。结果是
        # 「按了没反应」时没有任何第一手证据（排查音量那次就吃了这个亏，只能靠
        # xdotool 反推）。转出来，子进程说什么就落到会话日志里。
        proc.readyReadStandardOutput.connect(
            lambda p=proc: self._native_pump(p))
        self._native_proc = proc
        # 记下现在开着哪个应用：语音说「播放某某」时要按它默认搜（见
        # _voice_context）。只看命令行，不依赖窗口名——第三方壳的窗口名
        # 五花八门（红果叫「红果短剧 TV」），里面有没有关键词全靠运气。
        self._native_cmd = cmd
        print("[tv] 启动原生应用: %s" % cmd, flush=True)
        argv = _native_argv(cmd)
        if argv is None:
            print("[tv] 原生入口命令不合规，拒绝执行: %r" % (cmd,), flush=True)
            self._native_finished()
            return
        # 审计 2026-12-09（F-02）：不再经过 /bin/sh -c。面板已经只放行
        # 「指向已安装应用的绝对路径」，这里再兜一层：拆成 argv 直接 exec，
        # 清单里就算混进了 `;` `|` `$()` 也只是参数，不会变成 shell 语法。
        proc.start(argv[0], argv[1:])
        # 语音点名放的歌：音乐tv 取数偶发卡死（进程活着、一帧不画、mpv 一直
        # idle），拉起来就开始看得见的 20 秒巡检（看门狗自己重开的那次不算新单）
        self._music_watchdog_arm(cmd, retry=bool(app.get("wd_retry")))

    def _music_watchdog_arm(self, cmd, retry=False):
        """给「语音播放音乐」上表：20 秒还没开播就杀掉重开一次。

        音乐tv 已并入本仓库（随包部署在 /usr/local/bin/fnos-tv-music），它内部
        find_track/prepare 卡在哪个 HTTP 请求上没法从这边根治，只能在桌面这侧
        兜底：宁可重开一次，也不要留一个吃了指令却永远不出声的实例。
        """
        text = str(cmd or "")
        if "fnos-tv-voice-music.py" not in text or "--query" not in text:
            return
        try:
            if not retry:
                # 只有「新的一句语音」才把重试次数清零；看门狗自己重开那次
                # 要接着数，否则每 20 秒杀一次，永远停在「只重试一次」外面。
                self._music_watchdog_tries = 0
                self._music_watchdog_grace = False
            if getattr(self, "_music_watchdog", None) is None:
                self._music_watchdog = QTimer(self)
                self._music_watchdog.setSingleShot(True)
                self._music_watchdog.timeout.connect(self._music_watchdog_fire)
            self._music_watchdog_cmd = text
            self._music_watchdog.start(20000)
            print("[voice] 音乐tv 看门狗上表：20 秒还没开播就杀掉重开%s"
                  % ("（重开后的复查）" if retry else ""), flush=True)
        except Exception as exc:                   # noqa: BLE001
            print("[voice] 音乐tv 看门狗上表异常：%r" % (exc,), flush=True)

    def _music_watchdog_fire(self):
        proc = getattr(self, "_native_proc", None)
        cmd = str(getattr(self, "_music_watchdog_cmd", "") or "")
        if (proc is None or not cmd
                or str(getattr(self, "_native_cmd", "") or "") != cmd):
            # 已经退出或换了别的应用，没它的事了
            return
        try:
            pid = int(proc.processId())
        except (TypeError, ValueError, AttributeError):
            pid = 0
        state = _mpv_idle_active(pid)
        if state is False:
            print("[voice] 音乐tv 20 秒巡检：已经在播，不管它", flush=True)
            return
        tries = int(getattr(self, "_music_watchdog_tries", 0) or 0)
        print("[voice] 音乐tv 20 秒巡检：idle-active=%s，试过 %d 次"
              % (state, tries), flush=True)
        if not getattr(self, "_music_watchdog_grace", False):
            # 扫 7540 首要 5~20 秒，20 秒这一拍常常正好卡在「刚开始取数」上：
            # 先给 10 秒宽限再判死，免得把马上要播的那个也杀了（真机复测里
            # 重开出来的实例就被多杀过一次）。
            self._music_watchdog_grace = True
            self._music_watchdog.start(10000)
            print("[voice] 音乐tv 20 秒还没开播，再给 10 秒（可能还在扫库）", flush=True)
            return
        self._music_watchdog_grace = False
        if tries >= 1:
            print("[voice] 音乐tv 重开一次还是不播，放弃", flush=True)
            self._voice_mode = "error"
            self._voice_show("音乐没放出来",
                             "音乐tv 两次都没开始播，歌名可能没搜对",
                             "按任意键关闭", "error")
            self._voice_finish(2600, ok=False)
            return
        self._music_watchdog_tries = tries + 1
        print("[voice] 音乐tv 30 秒还没开始播放，杀掉重开一次", flush=True)
        self._voice_show("音乐没放出来", "正在重开音乐tv…", "请稍等", "think")
        self._voice_launch_cmd(cmd, wd_retry=True)

    def _reap_orphan_mpv(self, where):
        """收掉应用退出后残留的 mpv；原生应用还在跑时不动它。"""
        if getattr(self, "_native_proc", None) is not None:
            return
        try:
            pids = orphan_mpv_pids()
            if not pids:
                return
            print("[tv] %s 收掉残留 mpv pid=%s" % (where, pids), flush=True)
            terminate_pids(pids)
        except Exception as exc:
            print("[tv] %s 收 mpv 异常：%r" % (where, exc), flush=True)

    def _native_pump(self, proc):
        """把原生应用的 stdout/stderr 转到自己的 stdout（= ~/.xsession-errors）。"""
        try:
            chunk = bytes(proc.readAllStandardOutput())
        except (AttributeError, RuntimeError):
            return
        if not chunk:
            return
        text = chunk.decode("utf-8", "replace").rstrip()
        if text:
            print(text, flush=True)

    def _native_finished(self, proc=None):
        cur = getattr(self, "_native_proc", None)
        if proc is not None and proc is not cur:
            # 迟到的退出信号（旧实例）：换应用、看门狗重开时都会有。以前这里
            # 直接拿 self._native_proc 去收，旧进程的 finished 一到就误伤新进程：
            # 把新 QProcess deleteLater 掉——QProcess 析构会顺手把还在跑的子进程
            # 杀掉，于是「看门狗重开一次」重开出来的那个刚起就没了（真机日志：
            # 重开后立刻「原生应用退出 code=0，回首页」+ Destroyed while running）。
            print("[tv] 忽略过期退出信号（旧实例），当前应用不动", flush=True)
            try:
                proc.deleteLater()
            except Exception:
                pass
            return
        proc = cur
        if proc is None:
            return
        self._native_pump(proc)          # 退出前最后一段输出别丢
        wd = getattr(self, "_music_watchdog", None)
        if wd is not None:
            try:
                wd.stop()
            except Exception:
                pass
        code = proc.exitCode()
        self._native_proc = None
        self._native_cmd = ""
        print("[tv] 原生应用退出 code=%s，回首页" % code, flush=True)
        # 原生应用独占前台时按键归应用消费，不经过启动器 notify()，所以
        # _last_activity_at 还停在进应用之前。退出那一下本身就是用户操作：
        # 回首页前必须重新计时并把 X saver 归零，否则播放期间攒下的旧空闲值
        # 会让紧接着的一拍 _screen_idle_tick 立刻判定「已闲置 600s」直接关屏
        #（真机：从红果TV按键退出，同毫秒 dpms=Off）。放在改 _native_proc
        # 之后立刻做，赶在幕布收起/定时器下一拍之前。
        self._screen_wake("原生应用退出")
        try:
            proc.deleteLater()
        except Exception:
            pass
        self._hide_curtain()
        # 应用窗口刚消失、前台正回到桌面：这一瞬间的按键属于刚才那个应用
        # （典型就是"按 OK 退出"的那一下，它的自动重复会落在这里）。
        self._guard_input(0.6, "应用退出，回桌面", nav_seconds=0.0)
        # 先 show 再收拾残局：应用窗口已经没了，这段空档如果仍藏着启动器，
        # 屏幕上又是一片根窗口的灰（"退出时灰 1~2 秒"）。启动器是不透明全屏，
        # 先把它拉起来，后面的收尸、分辨率恢复都在它盖着的状态下做。
        self.stack.setCurrentWidget(self.home)
        try:
            self.show()
            self.raise_()
            self.activateWindow()
            self.enter_kiosk()
        except RuntimeError:
            pass
        # 应用窗口销毁后 X 焦点不会自动回到启动器；只依赖 3 秒一次的看门狗
        # 会让用户回首页后的第一下方向键丢进空洞。这里立即拉一次，并在
        # 300/900ms 再兜两次（给 openbox 完成窗口销毁留余量）。
        self._restore_desktop_focus(force=True)
        QTimer.singleShot(300, lambda: self._restore_desktop_focus(force=True))
        QTimer.singleShot(900, lambda: self._restore_desktop_focus(force=True))
        # 退出也可能留下东西：应用自己没停掉的 mpv、或者它拉的子窗口。
        self._reap_stale_native("应用退出后")
        self._reap_orphan_mpv("应用退出后")
        # 播放时切过 1080p，回首页前恢复显示器原生模式（4K 桌面保持清晰）。
        if getattr(self, "_playback_mode", False):
            self._playback_mode = False
            try:
                ensure_widescreen()
            except Exception:
                pass
            # xrandr 已切回 4K，但 Qt 的 screen geometry 通知可能还没到；
            # 立即 + 延时各压一次，避免回首页只占左上 1/4。
            self._fit_desktop_size()
            QTimer.singleShot(300, self._fit_desktop_size)
            QTimer.singleShot(900, self._fit_desktop_size)
        if self.tile_btns:
            self._restore_home_focus()

    def go_back(self):
        """Esc/Back 的统一语义：只退一层。

        应用页内：播放器遥控层 → 原生焦点层 → 页面自己的返回钩子
        （window.__fnosTvBack）依次处理；页面声明自己是应用首页
        （window.__fnosTvRoot）时直接确认回桌面；其余情况才看网页历史。
        """
        self._kbd_close()
        cur = self.stack.currentWidget()
        if cur is self.web:
            try:
                self.web.page().runJavaScript(BACK_PROBE_JS, 0,
                                              self._on_web_back_checked)
                return
            except RuntimeError:
                pass
        self._go_back_now()

    def _on_web_back_checked(self, res):
        tag = str(res).strip().strip(chr(39) + chr(34))
        if tag == "HANDLED":
            return
        if tag == "ROOT":
            self._go_back_from_root()
            return
        self._go_back_now()

    def _go_back_from_root(self):
        """应用自己的首页按返回：确认后回桌面主页。

        不能走 web.back()——应用多是 location.replace 进来的，历史里是空白页，
        退回去就是黑屏（真机踩过）。"""
        if (self.exit_confirming
                and time.time() - self._exit_confirm_t0 <= 2.0):
            self.exit_confirming = False
            self.exit_hint.hide()
            print("[tv] 应用首页确认返回 → 回桌面", flush=True)
            self._exit_app_to_home()
            return
        self.exit_confirming = False
        self._exit_confirm_show()

    def _web_back_stays_in_app(self):
        """网页历史里的上一页是否仍属于当前应用（同一 scheme/host/port）。"""
        try:
            hist = self.web.history()
            if not hist.canGoBack():
                return False
            item = hist.backItem()
            back_url = item.url().toString() if item is not None else ""
            cur_url = str(getattr(self, "_app_entry_url", "") or
                          self.web.url().toString())
        except (AttributeError, RuntimeError):
            return False
        return same_app_origin(cur_url, back_url)

    def _go_back_now(self):
        # 审计 #13：go_back 的网页询问是异步的；回调回来时 web 视图可能已被
        # _exit_app_to_home → _web_destroy 销毁（用户连按两次 Esc）。
        # 不加守卫时这里访问已删 C++ 对象抛 RuntimeError，逃进 Qt 事件循环
        # 会直接打死启动器（session 脚本 3 秒重启 → 整屏闪黑）。
        # 注意：web is None 的守卫只保护 web 分支——不能挡住 list→home 的返回，
        # 否则开机未进过应用时，全部应用列表按返回/上键永远回不了主页。
        cur = self.stack.currentWidget()
        if cur is self.web:  # 应用页
            if self.web is None:
                return
            # 第二次 ESC：确认退出到主页
            if self.exit_confirming:
                if time.time() - self._exit_confirm_t0 > 2.0:
                    # 已超过2秒，视为确认过期：重新显示提示，不退出
                    self.exit_confirming = False
                    self.exit_hint.hide()
                    self._exit_confirm_show()
                    return
                print(f"[tv] go_back SECOND_ESC -> exit_app_to_home", flush=True)
                self.exit_hint.hide()
                self.exit_confirming = False
                self._exit_app_to_home()
                return
            # 网页仍有上一级历史：先返回上一级——但只在应用内部走。
            # 跨端口/跨站点的上一页（相册登录时路过的 NAS 登录页、NAS web UI）
            # 一律不走，否则一按返回就被丢到飞牛的网页桌面。
            if self._web_back_stays_in_app():
                self.web.back()
                return
            # 无可返回的上一级：提示再按返回键退出
            self._exit_confirm_show()
            return
        elif cur is self.listpage:  # 列表页 → 主页
            self._kbd_close()      # 切页时顺手收键盘（残留会盖在首页上）
            self.stack.setCurrentWidget(self.home)
            self._restore_home_focus()

    def _exit_app_to_home(self):
        """应用页彻底退出到主页（销毁 Web 视图 + Chromium 管线）。"""
        self._kbd_close()
        # 退出应用时必须收掉浮层键盘，否则它会留在屏幕上。
        # 两层都要判空：原生应用自己退出的路径上 _native / _overlay 已经被
        # 清过一遍了，硬访问就是 AttributeError: 'NoneType' has no attribute
        # 'stop'（真机日志里那条"遥控回首页失败"就是它）。
        try:
            native = getattr(self, "_native", None)
            overlay = getattr(native, "_overlay", None) if native is not None else None
            if overlay is not None:
                overlay.stop(quiet=True)
        except (AttributeError, RuntimeError):
            pass
        try:
            if self.web is not None:
                self.web.stop()
                self.web.page().setVisible(False)
                try:
                    self.web.page().setLifecycleState(
                        QWebEnginePage.LifecycleState.Frozen)
                except Exception:
                    pass
        except (AttributeError, RuntimeError):
            pass
        self._web_destroy()              # 停掉 Chromium 渲染管线
        self._web_surface_hide()         # 把残留的合成面 unmapping 掉，不遮首页
        self.stack.setCurrentWidget(self.home)
        # 延迟把网页位置换成 about:blank：下次重建时视图是干净的；
        # 且 _blank_web 已对 web is None 作守卫。
        QTimer.singleShot(300, self._blank_web)
        # 回桌面 = 应用真的结束了。网页型应用（红果TV 这类壳打开的本地面板）
        # 背后有一整套本地服务 + 它自己起的 mpv，停掉 web 视图不会碰到它们：
        # 用户看到桌面回来了，声音还在放、单实例锁还被占着，下次进应用直接
        # 「已有一个实例在运行」闪退（真机 2026-12-03 现场：桌面在前台，红果
        # 的 sh/node/python/mpv 四个进程活了 20 多分钟还在自动下一集）。
        # 收尸放在这里而不是只放 native 分支：Esc 退出、首页键、语音「退出」
        # 三条路最后都走这个函数，收一次就都干净。
        self._reap_stale_native("退出应用后")
        self._reap_orphan_mpv("退出应用后")
        self.repaint()
        self.home.update()
        self._restore_home_focus()

    def _exit_confirm_show(self):
        """显示「再按返回键退出应用」提示，2 秒后自动取消。"""
        print(f"[tv] _exit_confirm_show START_TIMER", flush=True)
        self.exit_confirming = True
        self._exit_confirm_t0 = time.time()
        self.exit_hint.flash("再按一次返回键退出应用", 3000)
        self._exit_confirm_timer.start(2000)   # 审计 #3：自动取消

    # ---------------------------------------------------------------- 本地后端
    def _probe_tile_url(self, url):
        """HEAD 一下磁贴地址，返回状态码；连不上/超时返回 0。"""
        try:
            req = urllib.request.Request(url, method="HEAD")
            with urllib.request.urlopen(req, timeout=UPSTREAM_PROBE_TIMEOUT) as resp:
                return int(getattr(resp, "status", 0) or 0)
        except Exception:
            return 0

    def _panel_start_app(self, pkg):
        """请面板（root）去应用中心启动一个包；面板只放行本机回环。"""
        data = json.dumps({"pkg": pkg}).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        # 回环免密现在还要 X-FNTV-Local 口令（local_auth.py）。
        try:
            import local_auth
            headers.update(local_auth.headers())
        except Exception:                              # noqa: BLE001
            pass
        req = urllib.request.Request(PANEL_BASE + C_API.P_APP_START, data=data,
                                     headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                resp.read()
            print("[tv] 上游没在跑，已请面板启动 %s" % pkg, flush=True)
            return True
        except Exception as exc:
            print("[tv] 请面板启动 %s 失败：%r" % (pkg, exc), flush=True)
            return False

    def _ensure_upstream(self, url, port):
        """壳型磁贴：上游 5xx 就先把它拉起来，等健康了再加载页面。"""
        pkg = LOCAL_BACKENDS_UPSTREAM.get(int(port or 0))
        if not pkg:
            return True
        code = self._probe_tile_url(url)
        if code and code < 500:
            return True
        print("[tv] 磁贴 :%d 回 %s，上游 %s 没在跑" % (port, code or "（连不上）", pkg),
              flush=True)
        self._panel_start_app(pkg)
        deadline = time.time() + UPSTREAM_START_WAIT
        while time.time() < deadline:
            code = self._probe_tile_url(url)
            if code and code < 500:
                print("[tv] 上游 %s 已起来（:%d 回 %s）" % (pkg, port, code), flush=True)
                return True
            time.sleep(1.0)
        print("[tv] 上游 %s %d 秒内没起来，先按原地址加载" % (pkg, UPSTREAM_START_WAIT),
              flush=True)
        return False

    def _ensure_backend(self, port):
        """按需拉起本地后端（直播/相册/光鸭反代/文件管理）。

        2.7.83 起后端是 systemd 用户单元 fntv-side@<name>：这里只发一条
        `systemctl --user start`，进程归属、崩溃重启、退出收尸都由 systemd
        负责；启动器不再 Popen、也不再自持 Popen 句柄去「管内存」。
        端口就绪仍由自己等——systemd 说「started」不等于 port 已在 listen，
        调用方（磁贴加载）要的是「能连上」。
        """
        unit = side_unit_name(port)
        if not unit:
            return True
        if port_open(port):
            return True
        spec = LOCAL_BACKENDS[int(port)]
        if not os.path.isfile(os.path.join(spec[0], spec[1])):
            print("[tv] 后端入口缺失：%s" % os.path.join(spec[0], spec[1]), flush=True)
            return False
        # reset-failed：上次崩过留下的 failed 状态会挡住 start 的语义判断，
        # 但 start 本身仍然可用；这里清一下，日志里就是干净的 active。
        rc, out = _user_systemctl("start", unit)
        print("[tv] 按需启动 %s rc=%d %s" % (unit, rc, out[:200]), flush=True)
        if rc != 0:
            return False
        deadline = time.time() + 6.0
        while time.time() < deadline:
            if port_open(port):
                return True
            time.sleep(0.15)
        print("[tv] 后端 :%d 6 秒内没起来，交给 _load_when_backend_ready 继续等" % port,
              flush=True)
        return False

    def _stop_backends(self, force=False):
        """首页闲置时回收按需后端，把内存还给系统。

        以前要「杀自己的 Popen + 按端口反查别人的进程」两套逻辑，因为后端
        可能被原生直播/相册自己 Popen 出来、也可能是上一次会话留下的孤儿。
        现在所有后端都是单元，`systemctl --user stop` 一次就是全部：
        SIGTERM → TimeoutStopSec=10 兜底 SIGKILL（见 fntv-side@.service）。
        反查 pid 的那套（backend_pids_on / is_own_backend）不再是业务路径。
        """
        for port in sorted(LOCAL_BACKENDS):
            unit = side_unit_name(port)
            if not unit:
                continue
            if not port_open(port) and not _unit_active(unit):
                continue                     # 没在跑就别发无意义的 stop
            rc, out = _user_systemctl("stop", unit)
            print("[tv] 回收后端 %s rc=%d %s" % (unit, rc, out[:120]), flush=True)

    def _backend_idle_tick(self):
        """定时器：首页停留超过阈值就回收后端。"""
        try:
            # 原生应用（直播/相册等）是独立全屏窗口，启动器的网页还停在 home，
            # 只看 page_name() 会把仍在用的后端当空闲停掉：2.7.179 真机在直播
            # 播放 5 分钟后触发回收 fntv-side@live，随后切台/重试全部 8765
            # Connection refused。原生进程在跑时不算空闲；mpv 叠层播放同理。
            if getattr(self, "_native_proc", None) is not None:
                self._backend_idle_since = time.time()
                return
            nat = getattr(self, "_native", None)
            if nat is not None and getattr(nat, "active", False):
                self._backend_idle_since = time.time()
                return
            if self.page_name() != "home":
                self._backend_idle_since = time.time()
                return
            now = time.time()
            if not getattr(self, "_backend_idle_since", None):
                self._backend_idle_since = now
                return
            if now - self._backend_idle_since >= BACKEND_IDLE_STOP_SEC:
                self._stop_backends()
        except Exception:
            pass

    def _exit_confirm_cancel(self):
        """取消退出确认，隐藏提示。"""
        self._exit_confirm_timer.stop()
        self.exit_confirming = False
        self.exit_hint.hide()


class ScreenVolumeMixin:
    """屏幕休眠与音量 OSD/热键。"""

    # ------------------------------------------------------ 屏幕休眠
    def _note_activity(self):
        """记录「人在操作」的时刻（cage/Xwayland 没有 MIT-SCREEN-SAVER 时的
        空闲计时来源）。按键/鼠标/语音/手机遥控/面板控制命令、以及任何一次
        显式唤醒都会刷新它。"""
        try:
            self._last_activity_at = time.monotonic()
        except Exception:  # noqa: BLE001
            pass

    def _ui_idle_ms(self):
        try:
            last = float(getattr(self, "_last_activity_at", 0.0) or 0.0)
            if last <= 0:
                self._last_activity_at = time.monotonic()
                return 0
            return int(max(0.0, time.monotonic() - last) * 1000)
        except Exception:  # noqa: BLE001
            return 0

    def _screen_media_playing(self):
        """当前是否「有视频在播」——原生应用、播放器侧 mpv，或网页 video。

        返回 None 表示「网页那边还没问到结果」，此时不当作「没在播」：
        刚启动就凭一个空值把屏幕关掉太蠢。

        踩过的两个坑（1.9.67 真机，表现是「再也不会自动熄屏」）：
        ① `_page_media` 会冻住。它只在 runJavaScript 的回调里赋值，而
           `_screen_poll_media()` 在 web 视图被销毁后就直接 return —— 于是
           最后一次读到的 True 永远留着，判定永远「有视频在播」，屏幕再也
           不关（实测 idle 2539 秒、dpms 还是 On；手动 xset dpms force off
           之后 6 秒就被启动器自己点亮，日志一条「唤醒显示器」）。现在视图
           不存在就返回 False，并有 TTL 兜底：回调超过 60 秒没来，说明探测
           早就停了，不能拿旧值当「在播」。
        ② 光鸭云盘这类「网页壳 + 本地 mpv」是叠层播放（OverlayPlayer），
           画面盖在网页上、网页里的 <video> 根本不播，只看 _page_media 会
           反着漏判 —— 看着视频，10 分钟后屏幕黑了。所以播放器侧的 active
           必须单独问。
        """
        if getattr(self, "_native_proc", None) is not None:
            return True
        # 播放器侧：_native.active 是全屏接管，_native._overlay.active 是叠层
        try:
            nat = getattr(self, "_native", None)
            if nat is not None:
                if getattr(nat, "active", False):
                    return True
                ov = getattr(nat, "_overlay", None)
                if ov is not None and getattr(ov, "active", False):
                    return True
        except (AttributeError, RuntimeError):
            pass
        # 网页 video/audio：只有 web 视图还在、且探测还在更新时才采信
        if getattr(self, "web", None) is None:
            return False
        media = getattr(self, "_page_media", None)
        if media is None:
            return None
        if time.time() - getattr(self, "_page_media_at", 0.0) > PAGE_MEDIA_TTL:
            return False
        return media

    def _screen_poll_media(self):
        """问当前网页有没有 video/audio 正在播，结果异步回到 _screen_media_result。"""
        try:
            view = getattr(self, "web", None)
            if view is None:
                # 没有网页视图 = 没有网页视频。必须显式置 False：视图销毁后
                # 没人再跑这段 JS，`_page_media` 会冻在 True 上，屏幕永不关。
                self._page_media = False
                return
            view.page().runJavaScript(MEDIA_PLAYING_JS, 0,
                                      self._screen_media_result)
        except (AttributeError, RuntimeError):
            pass

    def _screen_media_result(self, result):
        self._page_media = bool(result)
        self._page_media_at = time.time()

    def _screen_apply(self, blank, force=False):
        """切换显示器输出状态。

        幂等是对**现实**幂等，不是对账本幂等：`_screen_blanked` 只是本进程记的账，
        进程重启后是空的，别的进程也可能动过 DPMS。账本说「已经是这个状态」时
        再用内核态核一次，避免「明明黑着却因为账本说亮着而不去唤醒」。

        force=True 时即使内核态已经是亮的也重画一次：远程代理会先把 DPMS
        拉亮再把按键注入，此时现实已亮、账本可能还没跟上，不强制就会跳过
        唤醒重绘，屏幕亮了但画面还是黑的。
        """
        if not force and blank == getattr(self, "_screen_blanked", False) \
                and screen_blanked_now() == blank:
            return
        if not set_dpms(not blank):
            return
        if blank:
            # cage/Xwayland（包用户模式）没有 DPMS 扩展，xset 会打印
            # “server does not have extension for dpms option” 并返回 0，
            # 但内核态仍是 On。必须验现实，不能把失败当成功反复“关屏”。
            try:
                time.sleep(0.15)
            except Exception:
                pass
            verify = (dpms_state() or "").strip().lower()
            if verify and verify != "off":
                if not getattr(self, "_screen_dpms_broken", False):
                    self._screen_dpms_broken = True
                    print("[tv] 当前显示环境不支持 DPMS（cage/Xwayland？），"
                          "无法真正关闭显示器输出（dpms=%s）" % verify,
                          flush=True)
                return
        # X 的 saver 层会连带把 DPMS 打成 Off，恢复时就必须把它一起复位，
        # 否则留下一个还在激活态的 saver，下一轮输入/下一轮 tick 又黑回去。
        # 只在唤醒侧做：关屏侧靠 disable_x_auto_blank() 已经把 saver 关掉了。
        if not blank:
            reset_x_saver()
            self._note_activity()
        self._screen_blanked = blank
        state = dpms_state() or "?"
        if blank:
            self._screen_blank_at = time.monotonic()
            print("[tv] 关闭显示器（dpms=%s，空闲阈值 %ss）"
                  % (state, desktop_conf_screen_idle()), flush=True)
            return
        dark = ""
        since = getattr(self, "_screen_blank_at", None)
        if since:
            dark = "，已暗屏 %.1f 分钟" % ((time.monotonic() - since) / 60.0)
            self._screen_blank_at = None
        print("[tv] 唤醒显示器（dpms=%s%s，空闲阈值 %ss）"
              % (state, dark, desktop_conf_screen_idle()), flush=True)
        # 暗屏期间攒下的清单变更：醒来先建好，别在还黑着的位图上画第 N 代首页。
        if getattr(self, "_conf_pending", False):
            self._conf_pending = False
            try:
                self._apply_conf_live()
                print("[tv] 醒屏补做应用清单更新（首页/全部应用已刷新）", flush=True)
            except Exception as exc:
                print("[tv] 醒屏补做清单更新失败：%r" % (exc,), flush=True)
        # HDMI 从 Off 回来要重新握手，显示器这几百毫秒里是黑的。立刻主动
        # 重绘一次，让画面恢复的第一帧就是完整内容，而不是等 Qt 下一次自然
        # 刷新 —— 那段空窗正是用户「以为没醒、继续按」的来源。
        #
        # 但"重绘窗口自己"不够：磁贴是子控件、壁纸是页面画的，暗屏期间的重建
        # 已经在旧位图上叠了几代。所以立刻做一次整窗硬重绘，并在握手窗口的
        # 末尾（400ms / 1500ms）再各补一次——这一段里的绘制有可能被 CRTC 丢掉。
        self._force_full_repaint("唤醒")
        # 400/1500 覆盖 HDMI 重新握手；3000 是给慢面板的一档，真机上有个别
        # 显示器要到 2 秒后才真正出图，补一次避免用户以为没醒又去按键。
        for ms in (400, 1500, 3000):
            QTimer.singleShot(ms, lambda: self._force_full_repaint("唤醒补绘"))

    def _screen_wake(self, where="", force=False):
        """把显示器叫醒，并把 X 的空闲计时清零。

        为什么需要单独一个入口：睡屏的唤醒一直只挂在 `_handle_key` 上，而
        语音根本不经过按键事件——遥控器语音键是 evdev 直读（VoiceKeyWatcher），
        手机那头是 socket 推 voice_text。屏幕黑着的时候用户说「退出」、说
        「音量小一点」，指令其实执行了，可屏幕上什么都不出现（浮层是画在
        已经关掉的 CRTC 上的），用户看到的就是「语音唤不醒桌面」。
        语义上也该如此：人开口了，就是有人在场。

        屏幕亮着时也必须 reset：`_screen_idle_tick` 判的是 X 全局 idle，
        而语音指令不产生 X 输入事件。只叫醒不复位的话，刚用语音返回首页，
        idle 仍是上一次按键以来的几分钟，下一次 tick 立刻又按旧值息屏。
        真机实测 `xset s reset` 会把 XScreenSaverQueryInfo 的 idle 清零
        （1245979ms -> 2ms），所以这里统一用它，所有语音入口都覆盖到。
        """
        reset_x_saver()
        self._note_activity()
        if force:
            self._screen_apply(False, force=True)
            if where:
                print("[tv] %s：强制补一次唤醒重绘" % where, flush=True)
        elif getattr(self, "_screen_blanked", False) or screen_blanked_now():
            self._screen_apply(False)
            if where:
                print("[tv] %s：屏幕在关着，先唤醒" % where, flush=True)

    def _screen_state_watch(self):
        """快速跟一下内核态 DPMS，专门收「第一下按键被 X/XTest 吞掉」。

        真实遥控器的第一下按键有时只被 X 用来把 DPMS 拉亮，事件本身没送到
        任何客户端（启动器收不到，网页也收不到）；手机遥控经过 xdotool 也有
        同类竞态。表现就是屏幕亮了但仍是黑的，用户再按一次才看到桌面。
        这里每 300ms 读一次 dpms：发现 Off -> On 而唤醒不是启动器自己做的，
        就按「外部输入唤醒」补一次整窗重绘，不再要求用户多按。
        """
        try:
            cur = (dpms_state() or "").strip().lower()
            if not cur:
                return
            last = getattr(self, "_screen_last_dpms", None)
            self._screen_last_dpms = cur
            blanked = bool(getattr(self, "_screen_blanked", False))
            if last == "off" and cur != "off":
                if blanked or getattr(self, "_screen_blank_at", None):
                    self._screen_blanked = False
                    self._screen_blank_at = None
                    reset_x_saver()
                    print("[tv] 显示器被外部输入点亮，补绘首帧", flush=True)
                    self._force_full_repaint("外部唤醒")
                    fit = getattr(self, "_fit_desktop_size", None)
                    if callable(fit):
                        try:
                            fit()
                        except Exception:
                            pass
                    for ms in (400, 1500, 3000):
                        QTimer.singleShot(
                            ms, lambda: self._force_full_repaint("外部唤醒补绘"))
            elif last and last != "off" and cur == "off" and not blanked:
                # 别的进程（或 X saver 漏网）关的屏：账本跟上，下一键/下一 tick
                # 才会走唤醒分支，不会因为「账本说亮着」白按一下。
                self._screen_blanked = True
                self._screen_blank_at = time.monotonic()
                print("[tv] 检测到外部关屏，账本同步为 Off", flush=True)
        except Exception:
            pass

    def _display_guard_tick(self):
        """每秒兜底：显示器接入后点亮 X 输出，并把 0x0 缩小的窗口铺回全屏。

        真机 2026-12-18：应用中心安装时电视/显示器关着，lightdm 重启后
        Xorg 因 HDMI disconnected 只建了 1024x768 假 frame buffer；电视后来
        打开，内核 detected connected 但 Xorg 没有给 CRTC 配模式，输出停在
        enabled=disabled。Qt 随后收到 0x0 的假屏幕尺寸，_fit_window 把主窗口
        resize(0,0)，X 落到 2x2 最小窗口；显示端又没信号，电视上只剩控制台。
        这里同时做两件事：自动 xrandr --auto 点亮输出；屏幕有效后强制重铺。
        """
        try:
            # 2.7.207：cage 息屏会真正 disabled 输出，sysfs enabled 随之变成
            # disabled。这里不能把「我们自己关的屏」当成开机时显示没起来去
            # xrandr --auto 抢救——那样既启用不了，还会卡住事件循环、反复报
            # “自动启用失败”，并让 idle tick 无法唤醒。醒屏由 _screen_apply
            # 负责重新 enable 输出。
            if getattr(self, "_screen_blanked", False):
                return
            now = time.monotonic()
            if (display_status_needs_enable()
                    and now >= getattr(self, "_display_heal_next_at", 0.0)):
                ok = ensure_display_outputs(
                    log=lambda m: print("[tv] %s" % m, flush=True))
                self._display_heal_next_at = now + (3.0 if ok else 10.0)
                if ok:
                    self._display_heal_failures = 0
                    reset_x_saver()
                    self._screen_blanked = False
                    self._screen_blank_at = None
                    self._screen_last_dpms = (dpms_state() or "").strip().lower()
                    print("[tv] 显示器已接入，启用输出并恢复桌面", flush=True)
                    self._force_full_repaint("显示器接入")
                    for ms in (0, 300, 1200, 2500):
                        QTimer.singleShot(ms, self._fit_desktop_size)
                    return
                n = int(getattr(self, "_display_heal_failures", 0) or 0) + 1
                self._display_heal_failures = n
                if n <= 3:
                    print("[tv] 显示器已接入但自动启用失败（第 %d 次），稍后重试" % n,
                          flush=True)
            scr = self.screen()
            geo = scr.geometry() if scr is not None else None
            if valid_screen_geometry(geo):
                if self.width() != geo.width() or self.height() != geo.height():
                    self._fit_desktop_size()
        except (AttributeError, RuntimeError):
            pass

    def _screen_idle_tick(self):
        """每 10 秒：没视频 + 空闲够久 → 真关输出；有任何输入 → 立刻恢复。"""
        try:
            if getattr(self, "_screen_dpms_broken", False):
                return                      # 当前环境无 DPMS，别每 10 秒白试
            sec = desktop_conf_screen_idle()
            if sec <= 0:
                return                      # 面板选了「不自动息屏」
            if not getattr(self, "_screen_blanked", False) and not display_output_ready():
                # 输出没点亮（显示器没接/未启用）时 xset force off 不会改 DRM
                # dpms 状态，幂等判断失效会每 10 秒狂打「关闭显示器」；这里直接跳过。
                # 但已经由我们息屏（cage disable 输出）时 enabled 本来就是
                # disabled，必须继续跑，才能在有人操作后唤醒。
                return
            self._screen_poll_media()
            playing = self._screen_media_playing()
            xidle = x_idle_ms()
            uii = self._ui_idle_ms()
            # cage/Xwayland 无 MIT-SCREEN-SAVER（xidle=None）时退回启动器
            # 自己记的输入活动时间；两者都有时取较大值（任一来源看到最近
            # 有操作都算有人，宁可晚点息屏也别刚按完就黑屏）。
            if xidle is None:
                idle = uii
            else:
                idle = max(int(xidle), int(uii))
            # 排障：touch /tmp/fnos-tv-screen-debug，就每 10 秒打一行判定依据
            if os.path.exists("/tmp/fnos-tv-screen-debug"):
                print("[tv] screen tick sec=%s playing=%r idle=%r (x=%r ui=%r)"
                      % (sec, playing, idle, xidle, uii), flush=True)
            if playing is None:
                return                      # 还没问到，先不决定
            if playing:
                self._screen_apply(False)
                return
            if idle is None:
                return                      # 拿不到 X 空闲，宁可不关
            self._screen_apply(idle >= sec * 1000)
        except Exception:
            pass

    # ---------------- 音量：唯一实现在 tv_volume.py ----------------
    # 这里只留「怎么显示、什么时候自愈」这类启动器本地的事；pactl 的读/写/夹取/
    # 持久化全部在 tv_volume 里，直播进程和原生播放器 import 的是同一份代码。
    #
    # 为什么音量键要在启动器里做**会话级全局抓取**（见 _volume_hotkeys_start）：
    # 音量是系统动作，不归属任何页面。以前它靠「谁前台谁处理」，于是每加一个
    # 全屏进程（直播、影视TV 原生播放、光鸭/红果这类第三方应用）就掉一次。
    # 启动器是整个会话里唯一常驻的进程，由它独占这三个键，前台是谁都不影响。
    def _get_volume_pct(self):
        """当前默认输出设备的音量百分比（读不到按 0 处理，供旧调用点使用）。"""
        value = tv_volume.pct()
        return 0 if value is None else value

    def _live_osd_path(self):
        """直播进程的 OSD 请求文件（与 live_native._RUN_DIR 同一个目录）。"""
        xdg = (os.environ.get("XDG_RUNTIME_DIR") or "").strip()
        if not xdg:
            return ""
        d = os.path.join(xdg, "fnos-tv-live")
        return os.path.join(d, "osd.json") if os.path.isdir(d) else ""

    def _notify_live_osd(self, text, ms=2000, pct=None, muted=False):
        """启动器全局抓了音量键，原生直播自己收不到；写请求文件让它把提示
        画成主窗口内的子控件（cage 下启动器的独立顶层 OSD 会被直播盖住）。
        2.7.202：带上 pct/muted，直播用统一 VolumeCard 画文字+橙色进度条。"""
        path = self._live_osd_path()
        if not path:
            return False
        try:
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"seq": time.time_ns(), "text": str(text),
                           "ms": int(ms), "pct": pct, "muted": bool(muted)}, fh,
                          ensure_ascii=False)
                fh.write("\n")
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)
            return True
        except OSError:
            return False

    def _music_osd_path(self):
        """音乐TV 的 OSD 请求文件（与音乐进程读同一个 XDG_RUNTIME_DIR）。"""
        xdg = (os.environ.get("XDG_RUNTIME_DIR") or "").strip()
        return os.path.join(xdg, "fnos-tv-osd-music.json") if xdg else ""

    def _notify_music_osd(self, text, ms=2000, pct=None, muted=False):
        """音量键被启动器全局抓走，音乐TV 收不到按键；写请求文件让音乐窗口
        自己把音量 OSD 画成主窗口子控件，否则提示会落到隐藏的启动器上。"""
        path = self._music_osd_path()
        if not path:
            return False
        try:
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"seq": time.time_ns(), "text": str(text),
                           "ms": int(ms), "pct": pct, "muted": bool(muted)}, fh,
                          ensure_ascii=False)
                fh.write("\n")
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)
            return True
        except OSError:
            return False

    def _show_volume_text(self, text, ms=2000, pct=None, muted=False):
        """音量提示：原生直播/音乐在前台时交给应用窗口内画，否则用启动器 OSD。"""
        self._note_activity()
        if getattr(self, "_native_proc", None) is not None:
            kind = self._voice_context()
            if kind == "music" and self._notify_music_osd(text, ms, pct, muted):
                return
            if kind == "live" and self._notify_live_osd(text, ms, pct, muted):
                return
        self._volume_osd.flash(text, pct=pct, muted=muted, ms=ms)

    def _show_volume_osd(self, level: int):
        """屏幕中央显示音量 OSD，2 秒后自动消失。"""
        self._show_volume_text(f"音量: {level}%", 2000, pct=level, muted=False)

    def _volume_persist_path(self):
        return tv_volume.persist_path()

    def _volume_save(self, level: int):
        tv_volume.save(level)

    def _volume_restore(self):
        """启动时恢复上次保存的系统音量。"""
        level = tv_volume.restore()
        if level is not None:
            print(f"[tv] volume restored -> {level}%", flush=True)

    def _volume_recover_async(self):
        """音频服务无响应时后台自愈，绝不阻塞 Qt 主线程。

        原来这里同步 pkill -9 pulseaudio + sleep 0.5 + 拉起 + sleep 1.5，
        一次按键能把整个界面冻 2 秒以上；音量键自动重复时会连续冻。
        """
        if getattr(self, "_audio_recovering", False):
            return
        self._audio_recovering = True

        def work():
            try:
                restart_audio_server()
                ensure_audio()
            except Exception as exc:      # noqa: BLE001
                print("[tv] 音频自愈失败：%r" % (exc,), flush=True)
            finally:
                self._audio_recovering = False

        threading.Thread(target=work, name="audio-recover", daemon=True).start()

    def _volume_step(self, delta):
        """加/减 delta 个百分点，返回新值；失败返回 None。

        失败时把「重启音频服务」丢到后台线程，本函数立即返回，
        主线程只负责显示 OSD。
        """
        new = tv_volume.step(delta)
        if new is None and not tv_volume.available():
            self._volume_recover_async()
        return new

    def _volume_apply(self, delta, label):
        level = self._volume_step(delta)
        if level is None:
            self._show_volume_text("音量不可用", 1500)
            print("[tv] %s 失败（音频服务无响应）" % label, flush=True)
            return
        # 保留原来的日志格式：取证时用 grep VOLUME 一条就能看出「按键有没有到」。
        print(f"[tv] {label} -> {level}%", flush=True)
        self._show_volume_osd(level)
        # tv_volume.step 在静音时会先解除静音，角标要跟着灭
        self._mute_badge.follow()

    def _volume_up(self):
        """调大音量（遥控器音量+键）。"""
        self._volume_apply(tv_volume.STEP, "VOLUME_UP")

    def _volume_down(self):
        """调小音量（遥控器音量-键）。"""
        self._volume_apply(-tv_volume.STEP, "VOLUME_DOWN")

    def _volume_mute_toggle(self):
        """静音开/关。"""
        state = tv_volume.toggle_mute()
        if state is None:
            self._show_volume_text("音量不可用", 1500)
            return
        print("[tv] VOLUME_MUTE -> %s" % ("muted" if state else "unmuted"),
              flush=True)
        # 角标是「现在是什么状态」，flash 是「刚才按了什么」，两级信息分开。
        # 静音时不再闪中央提示：角标本身就在屏幕上，同一句话同时出现两处
        # 只会显得界面在刷两层。取消静音要闪一下 —— 角标消失不如一句话明确。
        if state:
            self._mute_badge.set_state(True)
            # 原生应用前台时启动器角标被全屏窗口盖住，静音也要给一次应用内提示。
            if getattr(self, "_native_proc", None) is not None:
                self._show_volume_text("静音", 2000, pct=tv_volume.pct(), muted=True)
        else:
            self._show_volume_text("取消静音", 1200, pct=tv_volume.pct(), muted=False)
            self._mute_badge.set_state(False)

    # ---- 会话级音量键：启动器独占，前台是谁都收得到 ----
    def _volume_hotkeys_start(self):
        """在 X root 上抓三个音量键，并起一个 120ms 的取事件定时器。

        先 _volume_restore() 再抓键：恢复音量会写一次 pactl，和按键无关，顺序
        只是为了日志好读（先看到 "volume restored"，再看到 "hotkeys grabbed"）。

        抓不到（典型：别的程序已经占了这几个键）不是错误 —— 直播和原生播放器
        各自的处理还在，退回「谁前台谁处理」。但一定要打日志，否则以后又变成
        「按了没反应，谁也不知道为什么」。
        """
        self._volume_hotkeys = tv_volume.Hotkeys()
        ok = self._volume_hotkeys.grab()
        if ok:
            print("[tv] 音量键已全局抓取（前台是什么应用都生效）: %s"
                  % sorted(self._volume_hotkeys.keycodes().values()), flush=True)
        else:
            print("[tv] 音量键全局抓取失败，退回「各进程自行处理」", flush=True)
        self._volume_hotkey_timer = QTimer(self)
        self._volume_hotkey_timer.setInterval(120)
        self._volume_hotkey_timer.timeout.connect(self._volume_hotkey_poll)
        self._volume_hotkey_timer.start()

    def _volume_hotkey_poll(self):
        """把抓到的按键翻译成动作。全局抓取成功时，这是音量键**唯一**的入口。

        审计 2026-11-24：一次轮询里把同方向按键合并成一次 pactl 调用。
        遥控器长按自动重复时，原来 10 个事件会 spawn 20 个 pactl 子进程，
        每个还可能等 5 秒超时；合并后每 120ms 最多一次。
        """
        hotkeys = getattr(self, "_volume_hotkeys", None)
        if hotkeys is None:
            return
        ups = downs = mutes = backs = 0
        for action in hotkeys.poll():
            if action == "VOLUME_UP":
                ups += 1
            elif action == "VOLUME_DOWN":
                downs += 1
            elif action == "VOLUME_MUTE":
                mutes += 1
            elif action == "PLAYER_BACK":
                backs += 1
        if backs:
            self._player_back_pressed()
        if mutes:
            self._volume_mute_toggle()
        delta = tv_volume.STEP * (ups - downs)
        if delta:
            self._volume_apply(delta, "VOLUME_UP" if delta > 0 else "VOLUME_DOWN")


class WebRuntimeMixin:
    """WebEngine 页面生命周期、焦点/缩放/虚拟键盘与配置热更新。"""

    def _blank_web(self):
        if self.web is not None and self.page_name() != "web":
            self.web.load(QUrl("about:blank"))

    def _web_destroy(self):
        """销毁 Web 视图（及 Chromium 渲染管线）。

        QtWebEngine 在启用 threaded-compositing 的真机上会直接往窗口
        提交帧：只要视图还在，离开应用页后它仍会持续覆写主窗口，
        repaint() 根本刷不掉。销毁视图才能让 Chromium 立即停止渲染；
        下次进入应用页由 _web_recreate() 重建。profile 由 MainWindow
        持有，Cookie 与脚本拦截器都在 profile 上，不会丢。
        """
        if self.web is None:
            return
        try:
            self.web.loadFinished.disconnect(self._on_load_finished)
            self.web.loadFinished.disconnect(self._app_focus)
        except TypeError:
            pass
        self.stack.removeWidget(self.web)
        self.web.deleteLater()
        QCoreApplication.processEvents()  # 立即完成销毁，让 Chromium 管线停下来
        self.web = None
        self.page = None
        # 视图没了，网页视频的「在播」结论也就没有意义了。不清的话它会冻在
        # 最后一次的 True 上，屏幕再也不关（_screen_poll_media 已经不再跑 JS）。
        self._page_media = False

    # ---------------------------------------------------------------- cookie 镜像
    def _setup_cookie_mirror(self):
        """把浏览器内存里的 cookie 实时镜像到文件，供自建相册服务使用。

        为什么需要：Chromium 的 cookie 是**批量落盘**的，登录后要 30~60 秒才写进
        Cookies 数据库。相册服务如果只读数据库，用户刚登录完那段时间会一直 401，
        表现为「登录成功了但还是进不去」。这里用 Qt 的 cookieStore 直接拿内存中的
        值，登录完成后立刻就能读到。
        """
        self._mirror = {}
        try:
            store = self.profile.cookieStore()

            def _on_added(cookie):
                try:
                    name = bytes(cookie.name()).decode("utf-8", "ignore")
                    value = bytes(cookie.value()).decode("utf-8", "ignore")
                    if not name:
                        return
                    self._mirror[name] = value
                    self._flush_cookie_mirror()
                except Exception:
                    pass

            def _on_removed(cookie):
                try:
                    name = bytes(cookie.name()).decode("utf-8", "ignore")
                    if name:
                        self._mirror.pop(name, None)
                        self._flush_cookie_mirror()
                except Exception:
                    pass

            store.cookieAdded.connect(_on_added)
            store.cookieRemoved.connect(_on_removed)
            store.loadAllCookies()
        except Exception as exc:  # 别因为镜像失败影响启动
            print("[tv] cookie mirror setup failed: %r" % (exc,), flush=True)

    def _cookie_mirror_snapshot(self, host=None):
        """给 cookie 桥用的只读快照（name -> value）。"""
        try:
            return dict(self._mirror or {})
        except Exception:
            return {}

    def _flush_cookie_mirror(self):
        tmp = None
        try:
            if not self._mirror:
                return
            text = "; ".join("%s=%s" % (k, v) for k, v in self._mirror.items())
            # 审计 2026-12-09（F-09）：原来固定写 /tmp/fnos-tv-cookies.part，
            # /tmp 是全局可写，别人抢先建同名文件/链接就能让这次写入落到
            # 别处，或者让 replace 失败。随机名 + O_EXCL + 0600，一次成功。
            tmp = "%s.%s.tmp" % (TV_COOKIE_MIRROR, secrets.token_hex(6))
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                         | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text)
                os.fchmod(fh.fileno(), 0o600)
            os.replace(tmp, TV_COOKIE_MIRROR)
            tmp = None
        except OSError:
            pass
        finally:
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass

    def _web_recreate(self):
        """重建 Web 视图（进入应用页时调用）。"""
        if self.web is not None:
            return
        self.web = QWebEngineView(self)
        self.page = TVWebPage(self.profile, self.web, trusted_hosts=(self.nas_host,))
        try:
            self.page._tv_log_js = bool(IS_DEBUG)
        except Exception:
            pass
        self.web.setPage(self.page)
        self.stack.addWidget(self.web)
        self._apply_ui_zoom()
        self.web.loadStarted.connect(lambda: setattr(self, "loading", True))
        self.web.loadFinished.connect(self._on_load_finished)
        self.web.loadFinished.connect(self._app_focus)

    def _web_back(self):
        if self.page_name() == "web" and self._web_back_stays_in_app():
            self.web.back()

    def enter_kiosk(self):
        """kiosk 窗口 = 无边框普通窗口铺满屏幕（**不用** fullscreen 状态）。

        为什么不用 showFullScreen：openbox 把全屏窗口放在最高层，mpv 的
        --ontop 小窗叠不上去——而 A 级 shim（mpv 只当渲染层、页面保留 UI）
        需要 mpv 覆盖在网页视频区域之上。普通窗口 + 无边框 + 屏幕尺寸，
        视觉上与全屏一致，层级仍是 normal 层。
        """
        try:
            scr = self.screen()
            geo = scr.geometry() if scr is not None else None
        except (AttributeError, RuntimeError):
            geo = None
        try:
            if self.isFullScreen():
                self.setWindowState(self.windowState()
                                    & ~Qt.WindowState.WindowFullScreen)
            if valid_screen_geometry(geo):
                self.setMinimumSize(1, 1)
                self.setGeometry(geo)
            self.show()
            self.raise_()
        except RuntimeError:
            pass

    def _toggle_full(self):
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()

    def _grab_player_back(self, on):
        """原生播放期间独占遥控器返回键。

        mpv 0.35 不认识 XF86Back（`mpv --input-test` 只打印 Key 0x21ff26），
        所以播放时返回键落不到任何人手里 —— 用户在原生播放器里按返回没反
        应，只能干等视频放完（真机反馈 2026-11-30）。这里在 X root 上抓它，
        和音量键同一套机制，焦点在 mpv 上也收得到。
        """
        hotkeys = getattr(self, "_volume_hotkeys", None)
        grab = getattr(hotkeys, "grab_extra", None)
        ungrab = getattr(hotkeys, "ungrab_action", None)
        if grab is None or ungrab is None:
            return
        try:
            if on:
                if getattr(self, "_player_back_grabbed", False):
                    return
                ok = grab(tv_volume.KEYSYM_BACK, tv_volume.ACTION_BACK)
                self._player_back_grabbed = bool(ok)
                print("[tv] 播放器返回键抓取：%s" % ("成功" if ok else "失败"),
                      flush=True)
            elif getattr(self, "_player_back_grabbed", False):
                ungrab(tv_volume.ACTION_BACK)
                self._player_back_grabbed = False
                print("[tv] 播放器返回键已放开", flush=True)
        except Exception as exc:
            print("[tv] 播放器返回键抓取异常：%r" % (exc,), flush=True)

    def _player_back_pressed(self):
        """播放中按了返回：收掉播放器，画面交回文件管理页。"""
        nat = getattr(self, "_native", None)
        if nat is None:
            return
        try:
            if getattr(nat, "active", False):
                nat.stop()
                return
            ov = getattr(nat, "_overlay", None)
            if ov is not None and getattr(ov, "active", False):
                # 叠层播放（直播/网页视频）：返回先走页面自己的逐级退
                # （__fnosTvBack / Escape），页面会顺手通知停流；800ms 后
                # 页面没动静再兜底收 mpv。以前这里只合成一个 Escape，页面
                # 侧栏关掉就停住了，用户得连按好几下才退得出去。
                self.go_back()
                QTimer.singleShot(800, self._overlay_stop_if_alive)
        except (RuntimeError, AttributeError):
            pass

    def _overlay_back_to_page(self):
        """把「返回」翻译成页面里的 Escape 事件。

        为什么用合成事件而不是调 window.__fnosTvBack()：Escape 是页面自己那套
        逐级返回的入口（先关侧栏，再退播放页），调 __fnosTvBack 会跳过侧栏判断。
        """
        try:
            self.web.page().runJavaScript(
                "(function(){try{document.dispatchEvent(new KeyboardEvent("
                "'keydown',{key:'Escape',code:'Escape',keyCode:27,which:27,"
                "bubbles:true,cancelable:true}));}catch(e){}return 1;})()", 0)
        except (RuntimeError, AttributeError):
            pass

    def _overlay_stop_if_alive(self):
        nat = getattr(self, "_native", None)
        ov = getattr(nat, "_overlay", None) if nat is not None else None
        if ov is not None and getattr(ov, "active", False):
            try:
                ov.stop(quiet=True)
            except (RuntimeError, AttributeError):
                pass
            # mpv 窗口收了，网页很可能整屏被盖过整整一段：叫它重画一帧，
            # 否则回来的是「盖住前的最后一帧」。
            QTimer.singleShot(120, self._nudge_web_repaint)

    def _on_load_finished(self, ok):
        self.loading = False
        try:
            # 原生播放接管：盯住 <video> 的「编码不支持」错误，交给 mpv 播
            if ok and self.web is not None:
                self.web.page().runJavaScript(native_player.HOOK_JS)
        except (RuntimeError, AttributeError):
            pass
        try:
            self._check_invalid_token(ok)
        except Exception:
            pass

    def _scan_broken_video(self):
        """看页面上有没有「编码不支持」的视频，有就交给 mpv（兜底路径）。"""
        try:
            if self.web is None or self.stack.currentWidget() is not self.web:
                self._native_scan.stop()
                return
            if getattr(self, "_native", None) is None:
                return
            if self._native.active:
                self._native_scan.stop()      # 正在原生播放，不用再扫
                return
            self.web.page().runJavaScript(NATIVE_SCAN_JS, 0, self._on_scan_result)
        except (RuntimeError, AttributeError):
            self._native_scan.stop()

    def _on_scan_result(self, txt):
        """旧的全屏接管探测：**直链视频已由 A 级 shim（overlay）负责**。

        保留探测日志便于排查，但不再从这里交给全屏 mpv——否则会和 shim 的
        叠层播放打架（两路 mpv 同时起、全屏那路还会 pause 页面视频，把叠层
        那路一起暂停，表现为「一进页面就卡住不动」）。
        """
        if IS_DEBUG:
            print("[tv] scan: %r" % (str(txt)[:200],), flush=True)
        return
        try:
            items = json.loads(txt)
        except (ValueError, TypeError):
            return
        for it in items:
            # HEVC 在 QtWebEngine 里经常「不报错但只出黑屏」：error=0、readyState>=2、
            # 时间在走，但 videoWidth=0（没有视频解码器）。这种也要交给 mpv。
            no_video_track = (
                int(it.get("w") or 0) == 0
                and int(it.get("r") or 0) >= 2
                and not it.get("p")
                and float(it.get("t") or 0) > 3
            )
            if it.get("e") in (3, 4) or no_video_track:
                print("[tv] 检测到浏览器解不了的视频（e=%s w=%s），交给原生播放：%s"
                      % (it.get("e"), it.get("w"), str(it.get("s", ""))[:90]), flush=True)
                self._native.play(it.get("s", ""), float(it.get("t") or 0))
                return

    def _show_native_hint(self, text, ms=2500):
        """屏幕下方的临时提示（原生播放开始/失败时用）。"""
        try:
            self._native_hint.flash(text, ms, y_ratio=0.78)
        except (RuntimeError, AttributeError):
            pass

    def _check_invalid_token(self, ok):
        """页面只剩 "invalid token" 时：续期会话并重载一次。

        飞牛统一网关对第三方应用（/app/<pkg>/）只认 ost；ost 过期时整页就是
        这行字。自动重登+重载，用户完全无感，不用知道什么是 token。
        """
        if not ok or self.web is None:
            return
        url = self.web.url()
        try:
            if url.host() != self.nas_host:
                return
        except AttributeError:
            return
        key = url.toString()

        def _on_text(txt, w=self, k=key):
            if not isinstance(txt, str):
                return
            if txt.strip().lower() != "invalid token":
                return
            if getattr(w, "_token_fix_url", "") == k:
                return                       # 同一个页面只修一次，防死循环
            w._token_fix_url = k
            print("[tv] 页面提示 invalid token，续期会话后重载：%s" % k[:80], flush=True)
            w._ensure_nas_cookie(force=True)

            def _reload(w2=w):
                try:
                    w2.web.reload()
                except RuntimeError:
                    pass
            QTimer.singleShot(1800, _reload)

        try:
            self.web.page().runJavaScript(
                "(document.body?document.body.innerText:'').slice(0,40)", 0, _on_text)
        except RuntimeError:
            pass

    def _is_tv_key_page(self):
        """方向键是否该由 TV 层接管（否则原样放行给 Chromium）。

        必须和 JS 端 tv_inject.js 的作用域判定保持一致：飞牛影视 /v/、音乐
        /music/、相册 /p/、本地直播页、127.0.0.1:8765。相册自建页（8766）和
        光鸭云盘反代（8767）**不在**范围内——它们自带完整按键处理，launcher
        只负责原样递键，接管反而会和页面抢键盘。

        判据用 URL，不用「注入标记」：标记是异步点上的，按键可能比它先到。
        """
        if self.web is None:
            return False
        try:
            url = self.web.url()
            if not url.isValid():
                return False
            path = url.path() or ""
            host = url.host() or ""
            if self._is_tv_live_page(url) or self._is_film_page(url):
                return True
            # 音乐 / 相册（飞牛自家应用页）：注入模块认这两个前缀
            if host == self.nas_host and (path.startswith("/music/")
                                          or path.startswith("/p/")):
                return True
            return False
        except (AttributeError, RuntimeError):
            return False

    def _is_film_page(self, url):
        """是否为飞牛影视页面（{nas}/v/...）：只对这类页面注入 TV 注入模块。

        其它页面（登录页、音乐、相册、面板）由注入脚本自身的作用域判定兜底
        （不匹配 /v/、/music/ 等路径时自动退出）；普通浏览器访问不受影响。
        """
        try:
            return (
                url.isValid()
                and url.host() == self.nas_host
                and url.path().startswith("/v/")
            )
        except AttributeError:
            return False

    def _is_tv_live_page(self, url):
        """是否为本地直播页面（file:///.../tv/index.html 或 http://127.0.0.1:8765/...）：
        对直播页面也注入 TV 注入模块，实现遥控器方向键导航、OK播放等。
        """
        try:
            if not url.isValid():
                return False
            path = url.path() or ""
            host = url.host() or ""
            port = url.port()
            # 本地文件：/vol2/.../app/www/tv/index.html
            # 本地 HTTP 服务器：127.0.0.1:8765/index.html
            # 或者任何 /tv/ 路径
            return (
                "/app/www/tv/" in path
                or path.startswith("/tv/")
                or "/tv/" in path
                or (host == "127.0.0.1" and port == C_PORTS.LIVE)
            )
        except AttributeError:
            return False

    TV_LOCAL_APP_PORTS = (C_PORTS.ALBUM, C_PORTS.GUANGYA, C_PORTS.FILES)  # 相册 / 光鸭 / 文件管理

    def _is_tv_album_page(self, url):
        """是否为本地自建应用页（127.0.0.1:8766 / 8767）。

        这类页面自带完整的遥控器按键处理（网格导航、扫码登录 UI 等），launcher 只
        负责把按键原样递给页面；返回键对相册先问页面「大图是否已关闭」。
        """
        try:
            if not url.isValid():
                return False
            return ((url.host() or "") == "127.0.0.1"
                    and url.port() in self.TV_LOCAL_APP_PORTS)
        except AttributeError:
            return False

    def _album_url_is_album(self, url):
        """8766 = 相册（返回键要先问页面），8767 = 其它本地应用（直接回主页）。"""
        try:
            return url.isValid() and url.port() == C_PORTS.ALBUM
        except AttributeError:
            return False

    def _apply_ui_zoom(self):
        """把网页按屏幕高度放大（4K → 2.0x），原因见 ui_zoom_factor 的注释。

        网页 CSS 按 1080p 写死，4K 上 1:1 渲染只有一半大；原生首页是按比例
        算的，所以不缩放就会「原生正常、网页偏小」。
        """
        web = getattr(self, "web", None)
        if web is None:
            return
        h = 0
        try:
            scr = web.screen() or QApplication.primaryScreen()
            if scr is not None:
                h = int(scr.geometry().height())
        except (AttributeError, RuntimeError, TypeError):
            h = 0
        factor = ui_zoom_factor(h, os.environ.get("FNOS_TV_UI_ZOOM"))
        try:
            if abs(float(web.zoomFactor()) - factor) > 0.001:
                web.setZoomFactor(factor)
                print("[tv] 网页缩放 %.2fx（屏高 %dpx，基准 %dpx）"
                      % (factor, h, UI_ZOOM_BASE_H), flush=True)
        except (AttributeError, RuntimeError, TypeError, ValueError):
            pass

    def _app_focus(self, ok):
        """页面加载完成后把键盘焦点交给网页，并按页面类型装上遥控器导航。

        对所有 web 页面注入 TV 注入模块，JS 端自行判断是否启用
        （飞牛影视 /v/、本地直播 /tv/ 或 127.0.0.1:8765 会生效，其它页面会自动返回）。
        """
        if self.web is None:
            return
        self._apply_ui_zoom()
        # 只有在应用页才把焦点交给网页：后台视图加载完成也这么干的话，首页的
        # 焦点会被悄悄挪走，下一次按方向键就"从第一个磁贴重新开始"（真机 2026-12-04）。
        if self.page_name() == "web":
            self.web.setFocus()
        self.web.page().runJavaScript(inject_js(), 0, lambda res: None)
        # 光鸭云盘的登录页只有「点一下」才会出二维码，而电视没有鼠标指针：
        # 这一句就是替用户点那一下（已登录/已有二维码时它自己什么都不做）。
        try:
            cur_url = self.web.url().toString()
        except (RuntimeError, AttributeError):
            cur_url = ""
        if is_guangya_url(cur_url):
            try:
                self.web.page().runJavaScript(GUANGYA_AUTOLOGIN_JS, 0, lambda res: None)
                # 已登录却停在二维码界面（应用自身 busy 竞态）→ 自动重载一次
                self.web.page().runJavaScript(GUANGYA_UNSTICK_JS, 0, lambda res: None)
            except RuntimeError:
                pass
        # TV 原生焦点层：/v/ 主页加载完成后显示自绘 overlay（焦点不依赖网页 DOM）。
        # SPA 首屏渲染有延迟，用短周期重试直到 overlay 真正显示（最多 ~6 秒）。
        self._native_retry = 0
        def _show_native():
            self._native_retry += 1
            if self._native_retry > 8 or self.web is None:
                return
            try:
                self.web.page().runJavaScript(
                    "(function(){"
                    "if(window.__fnosTVNative&&location.pathname==='/v/'){"
                    "if(!window.__fnosTVNative.state().visible)"
                    "window.__fnosTVNative.show();"
                    "return window.__fnosTVNative.state().visible;}"
                    "return false;})()",
                    0, lambda r: _retry_if_needed(r))
            except RuntimeError:
                pass
        def _retry_if_needed(vis):
            if not vis and self._native_retry <= 8:
                QTimer.singleShot(700, _show_native)
        QTimer.singleShot(1000, _show_native)

    def _sample_active_tag(self):
        """审计 #1：周期采样 document.activeElement 的标签名。

        只取 INPUT/TEXTAREA 这类布尔判据，供 OK 键决定是否唤出虚拟键盘；
        不像 StateProbe 那样抓 value/标题（避免密码进内存快照）。
        web 视图销毁时静默跳过。
        """
        web = getattr(self, "web", None)
        if web is None:
            self.web_active_tag = ""
            return
        js = ("(function(){var a=document.activeElement;"
              "return a?(a.tagName||''):'';})()")
        try:
            web.page().runJavaScript(js, 0, self._on_active_tag)
        except RuntimeError:
            self.web_active_tag = ""

    def _on_active_tag(self, res):
        self.web_active_tag = res if isinstance(res, str) else ""

    def _web_surface_hide(self):
        """把 QtWebEngine 的独立合成窗口 unmapping 掉，不让它遮住首页。"""
        self._web_surface_map(False)

    def _web_surface_show(self):
        """进应用页前把合成窗口 remapping 回来。"""
        self._web_surface_map(True)

    def _nudge_web_repaint(self):
        """逼 Chromium 重画一帧。

        合成面是独立 X 窗口：被 mpv（--ontop，整屏）盖过、或者被 unmap/remap
        过之后，Chromium 有时不再出帧，屏幕就定在被盖住前的最后一帧——按键
        其实还在生效，看起来却是「画面死了、退不出去」（真机 2026-11-30）。
        缩放 1px 再还原会强制走一次完整重绘，比 hide/show 轻，也不会丢焦点。
        """
        web = self.web
        if web is None:
            return
        try:
            w, h = web.width(), web.height()

            def _restore():
                wv = self.web
                if wv is None:
                    return
                try:
                    wv.resize(w, h)
                    wv.update()
                except RuntimeError:
                    pass

            web.resize(w, max(1, h - 1))
            QTimer.singleShot(60, _restore)
        except (RuntimeError, AttributeError):
            pass

    def _web_surface_map(self, show: bool):
        """真机专用：QtWebEngine 的合成面是独立原生窗口，在 X 树里和
        主窗口同属外壳窗口下的兄弟节点，Qt 的 hide()/repaint() 都不能
        让它消失，只能直接操作 X 窗口。离开应用页时 unmap 合成面，首页
        才会立刻可见；进入应用页时 remap 回来。"""
        print("[tv] _web_surface_map show=%s" % show, flush=True)
        try:
            tree = subprocess.run([_tool("xwininfo"), "-root", "-tree"],
                                  capture_output=True, text=True, timeout=3).stdout
        except Exception as e:
            print("[tv] xwininfo failed: %s" % e, flush=True)
            return
        try:
            me = int(self.winId())
        except Exception:
            me = -1
        me_hex = hex(me)

        def is_ancestor_of_me(gid):
            """gid 的 -children 里是否直接包含主窗口（即 gid 是外壳层）。"""
            try:
                out = subprocess.run([_tool("xwininfo"), "-id", hex(gid), "-children"],
                                     capture_output=True, text=True, timeout=3).stdout
                return me_hex in out
            except Exception:
                return False

        nbig = 0
        # 审计 #12：候选行 = 「尺寸不小于 640x480 的全屏/大尺寸窗口」。
        # 此前硬编码 "1024x768+0+0"，1080p 电视上合成面是 1920x1080+0+0，
        # 永远匹配不到，unmap/remap 全部空转。改为按几何解析：
        # 宽高都 >= 640 且起点在 (0,0) 附近，即视为合成面候选；
        # 主窗口本身与主窗口的祖先（外壳层）继续排除。
        for line in tree.splitlines():
            if "fnos-tv-launcher" in line:   # 主窗口本身
                continue
            gm = re.search(r"\b(\d+)x(\d+)\+(\d+)\+(\d+)", line)
            if not gm:
                continue
            w, h, x, y = (int(v) for v in gm.groups())
            if w < 640 or h < 640 or x > 4 or y > 4:
                continue
            mm = re.search(r"\b0x([0-9a-f]+)\b", line)
            gid = int(mm.group(1), 16) if mm else -1
            if gid == me or is_ancestor_of_me(gid):
                continue
            nbig += 1
            print("[tv] SURFACE gid=%s op=%s" % (hex(gid), "map" if show else "unmap"), flush=True)
            try:
                if show:
                    subprocess.run([_tool("xdotool"), "windowmap", hex(gid)], timeout=3)
                else:
                    subprocess.run([_tool("xdotool"), "windowunmap", hex(gid)], timeout=3)
                print("[tv] surface %s %s ok" % (hex(gid), "map" if show else "unmap"), flush=True)
            except Exception as e:
                print("[tv] surface %s op failed: %s" % (hex(gid), e), flush=True)
        print("[tv] nbig=%d" % nbig, flush=True)

    # ---- 虚拟键盘
    def _kbd_layout(self):
        # 浮层模式：不再压缩 stack 高度（压缩会让 QtWebEngine 视口跟着缩放，
        # 用户看到的是"分辨率变了"且输入框错位）。键盘直接覆盖在下半部，
        # 输入框由 _kbd_open 里的 scrollIntoView 滚到上半安全区。
        h = self.central.height()
        w = self.central.width()
        top = int(h * 0.55)
        self.kbd.setGeometry(0, top, w, h - top)

    def _kbd_open_or_player(self):
        """OK 键：先问播放器层要不要，没人认领才弹虚拟键盘。

        播放中按 OK 弹键盘是错的（而且键盘盖在视频上，用户根本没法退回）；
        但普通网页表单必须能唤出键盘，所以不能一律改成「交给页面」。
        """
        web = getattr(self, "web", None)
        if web is None:
            self._kbd_open()
            return

        def _done(res):
            if not ok_probe_needs_keyboard(res):
                return
            self._kbd_open()

        try:
            web.page().runJavaScript(PLAYER_OK_JS, _done)
        except (AttributeError, RuntimeError):
            self._kbd_open()

    def _kbd_open(self):
        # 只在应用页弹键盘：异步探测（OK 键的 activeElement 查询）会在页面
        # 已经退出后才回来，不挡的话就会在首页/列表页冒出键盘并留在那里。
        if self.page_name() != "web" or self.web is None:
            return
        if getattr(self, "kbd", None) is None:
            self.kbd = VirtualKeyboard(self.central)
            self.kbd.on_char = self._kbd_char
            self.kbd.on_backspace = self._kbd_backspace
            self.kbd.on_done = self._kbd_close
            self.kbd.on_close = self._kbd_close
            self.kbd.on_voice = self._voice_dictate
        self._kbd_layout()
        self.kbd.row = 1
        self.kbd.col = 0
        self.kbd.set_mode("lower")
        self.kbd.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.kbd.setFocus()
        self.kbd.show()
        self.kbd.raise_()
        self.kbd_visible = True
        # 输入框已经在焦点上就保持不动（密码框不能被拽回用户名框）；
        # 同时把它滚进键盘上方的安全区（视口上半 50%），不被浮层键盘盖住
        js = ("(function(){var a=document.activeElement;"
              "if(a && (a.tagName=='INPUT' || a.tagName=='TEXTAREA')){return 'keep';}"
              "var i=document.querySelector('input');"
              "if(i){i.focus();}"
              "return 'ok';})()")
        scroll_js = (
            "(function(){"
            "var a=document.activeElement;"
            "if(!a||a.tagName!=='INPUT'&&a.tagName!=='TEXTAREA')return;"
            "var safeH=window.innerHeight*0.5;"
            "var r=a.getBoundingClientRect();"
            "if(r.bottom>safeH){"
            " window.scrollBy(0,r.bottom-safeH+20);"
            "}else if(r.top<0){"
            " window.scrollBy(0,r.top-20);"
            "}"
            "try{a.scrollIntoView({block:'nearest'});}catch(e){}"
            "})()"
        )
        if self.web is not None:
            self.web.page().runJavaScript(js, 0, lambda r: None)
            self.web.page().runJavaScript(scroll_js, 0, lambda r: None)
        self.kbd.apply_focus()
        if self.web is not None:
            self.web.page().runJavaScript(js, 0, lambda r: None)
        self.kbd.apply_focus()

    def _kbd_guard_tick(self):
        """键盘只在应用页合法；别的页面上一律收掉。"""
        try:
            if self.kbd_visible and self.page_name() != "web":
                self._kbd_close()
        except (RuntimeError, AttributeError):
            pass

    def _kbd_close(self):
        if getattr(self, "kbd", None) is None or not self.kbd_visible:
            return
        self.kbd_visible = False
        self.kbd.hide()
        pass  # 浮层模式：stack 高度从未被压缩，无需恢复
        if self.web is not None:
            self.web.setFocus()

    def _active_field_js(self, expr):
        return ("(function(){var a=document.activeElement;"
                "if(!a || (a.tagName!=='INPUT' && a.tagName!=='TEXTAREA')) return 'no-input';"
                "var proto=(a.tagName==='INPUT')?HTMLInputElement.prototype:HTMLTextAreaElement.prototype;"
                "var sp=Object.getOwnPropertyDescriptor(proto,'value');"
                "var cur=sp.get.call(a);" + expr +
                "a.dispatchEvent(new Event('input',{bubbles:true}));"
                "a.dispatchEvent(new Event('change',{bubbles:true}));"
                "return 'ok';})()")

    def _kbd_char(self, ch):
        """输入字符：用原生 value setter 写值 + 派发 input/change 事件。

        React/Vue 用自己的 value 属性遮蔽原生 setter，直接 a.value=xxx
        框架感知不到；必须走原型上的原生 setter 再派发事件（真机反馈：
        完成收起键盘后内容消失）。"""
        expr = "sp.set.call(a, cur + %s);" % json.dumps(ch)
        self.web.page().runJavaScript(self._active_field_js(expr), 0, lambda r: None)

    def _kbd_backspace(self):
        expr = "sp.set.call(a, cur.slice(0, -1));"
        self.web.page().runJavaScript(self._active_field_js(expr), 0, lambda r: None)

    # ---- 窗口尺寸变化：键盘开着时重算几何（分辨率热切换）
    # ---- Kiosk focus keeper: X focus stolen by Chromium compositor window
    # makes remote keys bypass Qt eventFilter (typing works, arrows die).
    # Check every 3s; activate main window if X focus moved away.
    def _kiosk_focus_tick(self):
        # 前台在交接（拉起/退出原生应用）或应用正持有前台时，绝不抢焦点：
        # 以前这里只比窗口名，名字取不到就等于什么都没做，纯属侥幸；改成 lower()
        # 之后 windowactivate 真的会把桌面拉到应用上面去。
        try:
            if getattr(self, "_native_proc", None) is not None:
                return
            if self._curtain_timer.isActive():
                return
            if time.monotonic() < getattr(self, "_input_guard_until", 0.0):
                return
        except (RuntimeError, AttributeError):
            pass
        self._restore_desktop_focus()

    def _restore_desktop_focus(self, force=False):
        """把 X 键盘焦点拉回启动器窗口。

        不能只看 Qt 的 isActiveWindow()：原生应用窗口销毁后，Qt 可能已经认为
        自己 active，但 X 的输入焦点还停在已消失的窗口/root 上，遥控器第一下
        方向键就落空了（2.7.154 真机回归实测，要等 3 秒定时器才恢复）。这里
        直接比对 xdotool 的真实 activewindow，不一致就立刻 activate + focus。

        2.7.204：cage/Xwayland 无 WM，xdotool getactivewindow 必然失败
        （_NET_ACTIVE_WINDOW 不存在）。以前失败 → active=0 → 每次 3 秒看门狗
        都无条件 raise/activateWindow + windowactivate/windowfocus，首页焦点
        反复被重置。现在先查再动；非强制（周期看门狗）查不到焦点时直接返回，
        不再打扰桌面。强制路径（退出应用回首页）保持原来的拉焦点动作。
        """
        if not force and getattr(self, "_native_proc", None) is not None:
            return
        wid = 0
        try:
            wid = int(self.winId())
        except (RuntimeError, AttributeError):
            pass
        active = None
        try:
            out = subprocess.run(["xdotool", "getactivewindow"],
                                 capture_output=True, text=True, timeout=2)
            if out.returncode == 0 and (out.stdout or "").strip().isdigit():
                active = int(out.stdout.strip())
        except (OSError, ValueError, subprocess.SubprocessError):
            active = None
        if not force:
            # 周期看门狗：已知窗口就是焦点，或环境根本不支持查询（无 WM）且
            # Qt 认为自己在激活态/至少可见 —— 都不要动它。
            if active == wid and wid:
                return
            if active is None:
                # 查询不到（cage/Xwayland 无 EWMH WM）：周期看门狗不抢焦点，
                # 退出原生应用回首页走 force=True 的显式拉焦点路径。
                return
        try:
            self.raise_()
            self.activateWindow()
        except (RuntimeError, AttributeError):
            pass
        try:
            if not wid or active == wid:
                return
            hwid = hex(wid)
            subprocess.run(["xdotool", "windowactivate", hwid],
                           capture_output=True, timeout=2)
            subprocess.run(["xdotool", "windowfocus", hwid],
                           capture_output=True, timeout=2)
        except Exception:
            pass

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if self.kbd_visible:
            self._kbd_layout()
        # 分辨率热切换：尺寸变化超过 5% 就按新尺寸重建（背景/卡片/列表全部重算）。
        # 卡片尺寸只由屏幕宽高乘固定比例得到，重建只是保证背景 cover 与列表换行正确。
        if not hasattr(self, "_last_geo_wh"):
            self._last_geo_wh = (self.width(), self.height())
        w0, h0 = self._last_geo_wh
        if (abs(self.width() - w0) > max(w0, self.width()) * 0.05 or
                abs(self.height() - h0) > max(h0, self.height()) * 0.05):
            self._last_geo_wh = (self.width(), self.height())
            QTimer.singleShot(600, self._rebuild_pages_for_new_size)

    def _apply_conf_live(self):
        """应用清单变更后就地更新首页 5 张卡片（不换控件，避免不重绘）。"""
        conf = load_conf()
        nas = detect_nas_url(conf["nas_url"])
        self._home_conf = conf
        self._home_nas = nas
        live_catalog = filter_available(conf["apps"])
        old_catalog = getattr(self, "catalog", [])
        self.catalog = live_catalog
        self._sync_plugin_host(live_catalog)
        self.urls = [_app_entry_url(a, nas) for a in live_catalog]
        # 20 格版式里加一个应用就可能挪动整排、插件还会改自己的格子数——没有
        # 「就地改属性」这回事，一律重建（首页在屏幕上时走 _swap_home，不闪）。
        was_list = self.stack.currentWidget() is self.listpage
        if was_list:
            old_home = getattr(self, "home", None)
            self._build_home(conf, nas)
            if old_home is not None and old_home is not self.home:
                self.stack.removeWidget(old_home)
                old_home.deleteLater()
        else:
            self._swap_home(conf, nas)
        old_list = getattr(self, "listpage", None)
        self._build_listpage(conf)
        if old_list is not None and old_list is not self.listpage:
            self.stack.removeWidget(old_list)
            old_list.deleteLater()
        if was_list:
            self.stack.setCurrentWidget(self.listpage)
            if self.list_btns:
                self.list_btns[0].setFocus()
            self._force_full_repaint("列表页重建")
        del old_catalog


class VoiceControlMixin:
    """语音识别/唤醒/朗读、音乐联动与手机遥控控制口。"""

    def _voice_key_poll(self):
        """把内核读到的语音键翻译成一次语音切换。

        第一次轮询时打一行日志说明接管结果：成功列出设备，失败给出具体错误。
        原来语音链路全程静默，用户按了没反应时根本无从查起 —— 这次把
        「有没有接管到设备」和「每次按了几次」都写进日志。
        """
        watcher = getattr(self, "_voice_key_watcher", None)
        if watcher is None:
            return
        if not self._voice_key_logged:
            # 设备扫描是后台线程做的，第一次轮询时可能还没扫完 —— 只有拿到
            # 确定结果（有设备 或 明确的打开错误）才落日志，否则下一次再看。
            # 之前写成「第一次就置位」，线程稍慢一点就什么都不打，又变成
            # 「按了没反应、日志里也没有」。
            devs = watcher.devices()
            if devs:
                self._voice_key_logged = True
                print("[tv] 遥控器语音键已接管：%s" % ", ".join(
                    "%s(%s)" % (os.path.basename(p), n) for p, n in devs), flush=True)
            elif watcher.last_error:
                self._voice_key_logged = True
                print("[tv] 遥控器语音键读不到设备：%s（检查进程是否在 input 组）"
                      % watcher.last_error, flush=True)
        for _ in watcher.poll():
            print("[voice] 遥控器语音键 -> 切换语音", flush=True)
            self._voice_toggle()

    # ---- 语音输入
    def _voice_show(self, title, detail="", hint="", tone="listen", level=None):
        if self._voice_overlay is None:
            self._voice_overlay = VoiceOverlay(self)
        self._voice_overlay.show_state(title, detail, hint or
                                       "按 OK 结束 · 按返回取消", tone, level)

    def _voice_units_ready(self):
        """语音单元装没装：没装就明说（不要在真机上表现成「语音键没反应」）。"""
        rc, out = _user_systemctl("list-unit-files", "fntv-voice@.service",
                                  timeout=5)
        if rc != 0 or "fntv-voice@" not in out:
            print("[tv] 语音单元 fntv-voice@.service 未安装：%s"
                  % (out.strip()[:200] or rc), flush=True)
            return False
        return True

    def _wake_launch(self):
        """起唤醒监听：交给 fntv-voice@wake 单元。

        systemd 保证「一个实例」和「挂了重来」（Restart=on-failure，
        连续快速失败由 StartLimitBurst 熔断），启动器这边的重复实例检查、
        退避定时器、熔断标志随之全部退场。
        """
        if not os.path.isfile(WAKE_SCRIPT):
            print("[tv] 唤醒词模块未安装：%s" % WAKE_SCRIPT, flush=True)
            return
        if not getattr(self, "_voice_units_ok", True):
            return
        unit = "fntv-voice@wake.service"
        if _unit_active(unit):
            return
        _rotate_quiet(WAKE_LOG)          # 单元的输出 append 到这个文件
        # 上一次会话可能把单元撞成 failed（StartLimit 熔断）；桌面重启本身
        # 就是「再来一次」的逃生口，所以先清掉失败计数。
        _user_systemctl("reset-failed", unit)
        rc, out = _user_systemctl("start", unit)
        print("[tv] 唤醒词监听 start %s rc=%d %s" % (unit, rc, out[:160]), flush=True)

    def _svc_state(self, which):
        """给控制口看的子服务状态：由 systemd 报，结果缓存 5 秒。

        控制口是同步应答的，每条请求都去 fork 一个 systemctl 会拖慢遥控器；
        而语音服务的状态变化以秒计，5 秒的旧值完全够用。
        """
        unit = "fntv-voice@%s.service" % which
        now = time.time()
        cache = getattr(self, "_svc_state_cache", None)
        if cache is None:
            cache = self._svc_state_cache = {}
        hit = cache.get(which)
        if hit and now - hit[0] < 5.0:
            return dict(hit[1])
        rc, out = _user_systemctl("is-active", unit, timeout=2)
        state = out.splitlines()[0].strip() if out.strip() else "unknown"
        info = {"running": rc == 0 and state == "active",
                "state": state, "unit": unit}
        cache[which] = (now, info)
        return dict(info)

    def _svc_restart(self, which="all"):
        """从面板/语音键恢复：restart 单元（systemd 自带状态重置）。"""
        names = ("wake", "asr") if which in ("all", None) else (which,)
        for name in names:
            unit = "fntv-voice@%s.service" % name
            _user_systemctl("reset-failed", unit)   # 熔断后要 restart 得先清状态
            rc, out = _user_systemctl("restart", unit, timeout=20)
            print("[tv] 重启 %s rc=%d %s" % (unit, rc, out[:160]), flush=True)
        if hasattr(self, "_svc_state_cache"):
            self._svc_state_cache.clear()

    def _wake_stop(self):
        if not getattr(self, "_voice_units_ok", True):
            return
        _user_systemctl("stop", "fntv-voice@wake.service", timeout=5)

    def _asr_launch(self):
        """起常驻识别服务：交给 fntv-voice@asr 单元（--parent 0，随会话走）。

        单实例与崩溃重启归 systemd；启动器只负责「该在的时候让它起来」。
        上一版会话可能留着同 socket 的旧进程（那时候还没有单元），先请它退，
        保证同一时刻只有一个主人。
        """
        if not os.path.isfile(ASR_SERVER):
            print("[tv] 常驻识别服务未安装：%s" % ASR_SERVER, flush=True)
            return
        if not getattr(self, "_voice_units_ok", True):
            return
        unit = "fntv-voice@asr.service"
        if _unit_active(unit):
            return
        self._asr_evict()
        _rotate_quiet(ASR_OUT_LOG)       # 单元的输出 append 到这个文件
        _user_systemctl("reset-failed", unit)
        rc, out = _user_systemctl("start", unit)
        print("[tv] 常驻识别服务 start %s rc=%d %s"
              % (unit, rc, out[:160]), flush=True)

    def _asr_ensure(self):
        """按语音键时兜底：服务不在就拉起（start 只等单元激活，几十毫秒）。"""
        unit = "fntv-voice@asr.service"
        if _unit_active(unit):
            return
        if self._asr_live(0.2):
            return
        _user_systemctl("reset-failed", unit)   # 用户主动按了语音键 = 逃生口
        self._asr_launch()

    def _asr_ping(self, timeout=0.4):
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                sock.settimeout(timeout)
                sock.connect(ASR_SOCKET)
                sock.sendall(b'{"t":"ping"}\n')
                line = sock.makefile("rb").readline()
                reply = json.loads(line.decode("utf-8", "ignore") or "{}")
                return reply if isinstance(reply, dict) else None
        except (OSError, ValueError):
            return None

    def _asr_live(self, timeout=0.4):
        """socket 上已有同协议版本的服务就复用，不去起第二个（会占两份内存）。"""
        reply = self._asr_ping(timeout)
        return bool(reply and reply.get("ok")
                    and int(reply.get("version") or 0) == ASR_PROTOCOL)

    def _asr_evict(self):
        """上一版会话遗留的服务：请它自己退，免得新桌面复用旧代码。"""
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                sock.settimeout(0.6)
                sock.connect(ASR_SOCKET)
                sock.sendall(b'{"t":"quit"}\n')
                sock.makefile("rb").readline()
        except (OSError, ValueError):
            pass
        for _ in range(10):               # 最多等 2 秒它把 socket 清掉
            if not self._asr_ping(0.2):
                return
            time.sleep(0.2)

    def _asr_stop(self):
        _user_systemctl("stop", "fntv-voice@asr.service", timeout=5)
        # 被 SIGKILL 或上次异常退出时 socket 文件会残留，确认没人在用再清
        try:
            if not self._asr_live(0.2):
                os.unlink(ASR_SOCKET)
        except OSError:
            pass

    def _voice_ipc(self):
        try:
            while self._voice_server.hasPendingConnections():
                sock = self._voice_server.nextPendingConnection()
                try:
                    # newConnection 触发时对端数据未必已经到内核缓冲，先等一下；
                    # 手机发来的是 "text:识别结果"，比原来的 "start" 长得多，不能想当然
                    sock.waitForReadyRead(400)
                    payload = bytes(sock.readAll()).decode("utf-8", "ignore").strip()
                except Exception:
                    payload = ""
                try:
                    sock.disconnectFromServer()
                except Exception:
                    pass
                if payload in ("start", "start wake"):
                    # "start wake" 来自常驻唤醒词监听：和按语音键同一套流程，
                    # 区别只有「无人声 3 秒收尾」和浮层文案。
                    self._voice_wake = (payload == "start wake")
                    self._voice_active_name = self._active_window_name()
                    self._voice_start(force_command=True)
                elif payload.startswith("text:"):
                    # 手机录的音，识别成文字之后走这里：TV 上没有麦克风，录音端在手机，
                    # 意图解析和执行仍复用这一套，别在别处再写一遍。
                    text = " ".join(payload[5:].split())
                    if text:
                        self._voice_mode = "done"
                        self._voice_purpose = "command"
                        self._voice_command(text)
        except Exception as exc:
            print("[tv] 语音触发处理失败：%r" % (exc,), flush=True)

    def _ctl_ipc(self):
        """手机遥控器的控制口。一条连接一条命令，回一行 JSON 再断开。

        为什么不塞进 _voice_ipc：那个口是单向的（写 "start" 就走人，不回话），
        且原生应用 F8 依赖它，加应答会改变时序。这里独立成口，出错也不影响
        语音键。
        """
        while self._ctl_server.hasPendingConnections():
            sock = self._ctl_server.nextPendingConnection()
            try:
                sock.waitForReadyRead(1500)
                raw = bytes(sock.readAll()).decode("utf-8", "ignore").strip()
            except Exception:
                raw = ""
            try:
                req = json.loads(raw) if raw else {}
            except ValueError:
                req = {}
            if not isinstance(req, dict):
                req = {}
            if not req:
                reply = {"ok": False, "error": "bad_request",
                         "detail": "需要一行 JSON"}
            else:
                try:
                    reply = self._ctl_apply(req)
                except Exception as exc:      # noqa: BLE001
                    print("[tv] 控制命令失败：%r" % (exc,), flush=True)
                    reply = {"ok": False, "error": "ctl_failed",
                             "detail": repr(exc)}
            try:
                sock.write(json.dumps(reply, ensure_ascii=False).encode("utf-8"))
                sock.flush()
                sock.waitForBytesWritten(1500)
            except Exception:
                pass
            try:
                sock.disconnectFromServer()
            except Exception:
                pass

    def _app_windows(self, app):
        """找出这个原生应用已经开着的窗口 id 列表。

        为什么要找：红果TV 这类应用带单实例锁，已经有一个在跑时再启动会立刻
        以 rc=3 退出，启动器判定"启动失败"→ 回首页，用户看到的是"点了一下，
        闪回首页，什么也没开"。正确行为是把已经存在的窗口叫到前面。

        匹配方式：拿应用 cmd 路径里的关键词去对窗口 class。红果 cmd 是
        .../hongguotv/bin/fn-hongguo-tv-run，窗口 class 是 fn-hongguo-tv，
        "hongguo" 两边都有；音乐 fn-music-tv-run / fn-music-tv 同理。
        """
        cmd = str(app.get("cmd") or "").lower()
        if not cmd:
            return []
        try:
            out = subprocess.run(["xdotool", "search", "--class", "."],
                                 capture_output=True, text=True, timeout=2)
            ids = [x for x in (out.stdout or "").split() if x.isdigit()]
        except Exception:
            return []
        hits = []
        for wid in ids:
            try:
                cls = subprocess.run(["xdotool", "getwindowclassname", wid],
                                     capture_output=True, text=True,
                                     timeout=1).stdout.strip().lower()
            except Exception:
                continue
            if not cls or "selection owner" in cls:
                continue
            # 只取够长的词：fn / tv / run 这类两三个字母的词到处都是，会误伤
            tokens = [t for t in re.split(r"[-_.\s]+", cls) if len(t) >= 4]
            if any(t in cmd for t in tokens):
                hits.append(wid)
        return hits

    def _activate_window(self, wid):
        try:
            subprocess.run(["xdotool", "windowraise", str(wid)],
                           capture_output=True, timeout=2)
            subprocess.run(["xdotool", "windowactivate", "--sync", str(wid)],
                           capture_output=True, timeout=3)
            return True
        except Exception as exc:
            print("[tv] 激活窗口 %s 失败：%r" % (wid, exc), flush=True)
            return False

    _CTL_ACTION_GROUPS = {
        "state": "state",
        "pet_state": "state",
        "pet_wear": "state",
        "plugin_state": "state",
        "voice_service": "voice",
        "wake": "voice",
        "voice": "voice",
        "voice_text": "voice",
        "voice_begin": "voice",
        "voice_end": "voice",
        "voice_error": "voice",
        "speak": "media",
        "volume": "media",
        "audio_apply": "media",
        "pointer_mode": "media",
        "home": "ui",
        "open": "ui",
    }

    def _ctl_apply(self, req):
        """手机遥控控制口：按动作名分到对应业务域处理函数。"""
        self._note_activity()
        t = str(req.get("t") or "")
        group = self._CTL_ACTION_GROUPS.get(t)
        if group is None:
            return {"ok": False, "error": "unknown_type", "t": t}
        return getattr(self, "_ctl_actions_" + group)(req, t)

    def _ctl_actions_state(self, req, t):
        """状态/自检类：桌面与子服务状态、宠物姿态与挂件、插件磁贴。"""
        if t == "state":
            # native 以前读的是 self._native_proc —— 这个属性根本不存在，于是
            # 一直在播也报 false，排查语音问题时被这个假信号带偏过。
            return {"ok": True, "page": self.page_name(),
                    "native": self._voice_native() is not None,
                    "busy_voice": bool(getattr(self, "_voice_proc", None)),
                    # FNTV-10：把两个常驻子服务的健康度也报出来，面板/遥控
                    # 能看出「唤醒词服务是不是已经熔断了」，而不是只看到没反应。
                    "wake": self._svc_state("wake"),
                    "asr": self._svc_state("asr")}
        if t == "pet_state":
            # 自检用：把宠物直接钉在某个姿态（stand/sit/sleep），方便截图核对
            # 关节接缝与落地位，不必等插件自己算。
            st = str(req.get("state") or "").strip().lower()
            if st not in ("idle", "sit", "sleep", "happy", "think"):
                return {"ok": False, "error": "state 只认 idle/sit/sleep/happy/think"}
            pet = getattr(self, "_pet", None)
            fn = getattr(pet, "apply_state", None)
            if fn is None:
                return {"ok": False, "error": "宠物不是 rig 引擎"}
            to = req.get("to")
            try:
                pet._frozen = True
                if isinstance(to, (list, tuple)) and len(to) == 2:
                    pet.place(float(to[0]), float(to[1]))
            except (AttributeError, TypeError, ValueError):
                pass
            fn({"state": st, "_force": True})
            pw = pet.parentWidget()
            print("[tv] 自检 %s：ay=%.0f y=%d stage=%d 父高=%s 尺寸=%.0f"
                  % (st, float(getattr(pet, "_ay", -1)), int(pet.y()),
                     int(getattr(pet, "_stage", 0)),
                     pw.height() if pw else "无", float(getattr(pet, "_size_px", 0))),
                  flush=True)
            print("[tv] 自检：宠物钉在 %s" % st, flush=True)
            return {"ok": True, "t": "pet_state", "state": st}
        if t == "pet_wear":
            # 自检/后续插件用：{"wears":["scarf","phones","mug"]}，传 "all" 全戴、"none" 全摘
            pet = getattr(self, "_pet", None)
            rig = getattr(pet, "rig", None)
            if rig is None or not getattr(rig, "wears", None):
                return {"ok": False, "error": "宠物没有挂件资产"}
            arg = req.get("wears")
            if arg == "all":
                rig.worn = set(rig.wears.keys())
            elif arg == "none":
                rig.worn = set()
            elif isinstance(arg, (list, tuple)):
                rig.worn = {str(x) for x in arg if str(x) in rig.wears}
            else:
                return {"ok": False, "error": "wears 只认 all/none/名字数组"}
            try:
                pet.invalidate_bg()
                pet.update()
            except Exception:          # noqa: BLE001
                pass
            print("[tv] 挂件：%s（可选 %s）"
                  % (",".join(sorted(rig.worn)) or "无", ",".join(sorted(rig.wears))),
                  flush=True)
            return {"ok": True, "t": "pet_wear", "worn": sorted(rig.worn)}
        if t == "plugin_state":
            # 自检用：插件磁贴到底拿到 payload 没有（控制口仅本机可连）。
            tiles = []
            for tile in self._plugin_tiles():
                pid = str(getattr(tile, "pid", "") or "")
                th = getattr(tile, "host", None)
                snap = th.snapshot(pid) if th is not None else {}
                pay = snap.get("payload") or {}
                tiles.append({"pid": pid, "name": tile.text(),
                              "version": snap.get("version"),
                              "status": snap.get("status"),
                              "blocks": len(pay.get("blocks") or [])})
            hosts = [getattr(x, "host", None) for x in self._plugin_tiles()]
            th0 = hosts[0] if hosts else None
            return {"ok": True, "t": "plugin_state",
                    "workers": sorted(getattr(th0, "workers", {}) or {}),
                    "tiles": tiles}

    def _ctl_actions_voice(self, req, t):
        """语音链路：服务重启、唤醒、开始/结束识别、文本注入与错误兜底。"""
        if t == "voice_service":
            # 面板保存语音配置后调一次：清熔断、按新配置重启两个子服务。
            which = str(req.get("which") or "all")
            if which not in ("all", "wake", "asr"):
                return {"ok": False, "error": "which 只能是 all/wake/asr"}
            QTimer.singleShot(0, lambda w=which: self._svc_restart(w))
            return {"ok": True, "t": "voice_service", "which": which}
        if t == "wake":
            # 远程代理在注入按键/指针前先拉亮 DPMS；这里补一次强制重绘，
            # 因为「现实已亮」会让普通 _screen_apply 的幂等判断直接返回。
            QTimer.singleShot(0, lambda: self._screen_wake(
                "远程输入", force=bool(req.get("force"))))
            return {"ok": True, "t": "wake"}
        if t == "voice":
            # 和首页「语音」磁贴、原生应用 F8 走同一套：录音/识别/分发只有一份实现
            self._voice_active_name = self._active_window_name()
            self._voice_start(force_command=True)
            return {"ok": True, "t": "voice"}
        if t == "voice_text":
            # 自检/验收用：把一段文本当成识别结果灌进来，后面走的是同一条
            # 分发链路（声明匹配 → 意图 → 落地），不碰麦克风。
            # 只在本机控制口上：遥控器、手机都不发这个。
            text = str(req.get("text") or "").strip()
            if not text:
                return {"ok": False, "error": "text 为空"}
            QTimer.singleShot(0, lambda: self._voice_command(text))
            return {"ok": True, "t": "voice_text", "text": text}
        if t == "voice_begin":
            # 手机按下语音键就发过来，比音频早好几秒。有了这一声，用户手指
            # 一按电视上立刻有反应，不用等录完、传完、识别完才出现东西。
            self._screen_wake("语音")
            self._voice_active_name = self._active_window_name()
            self._voice_mode = "listening"
            self._voice_show("聆听中…", "", "松手就发过来", "listen")
            self._voice_watchdog_arm(60000, "listening")
            return {"ok": True, "t": "voice_begin"}
        if t == "voice_end":
            self._voice_mode = "thinking"
            self._voice_show("识别中…", "", "请稍等", "think")
            # 识别在代理那边（voice_input.py，最坏 45 秒超时），结果本来由
            # 代理直接回手机；代理报错时会补一条 voice_error，正常情况轮不到
            # 这个兜底。只有「手机根本没把 WAV 传上来」时才走到这里。
            self._voice_watchdog_arm(55000, "thinking")
            return {"ok": True, "t": "voice_end"}
        if t == "voice_error":
            # 识别这一步在代理里（voice_input.py），失败/超时的结果只回了手机，
            # 电视这边没人通知，浮层就一直停在「识别中…」。代理现在会补这一声。
            err = str(req.get("error") or "").strip() or "asr_failed"
            # 一句话在电视上已经执行过了（比如「播放歌曲把根留住」已经开始起应用），
            # 代理那边又补报一次识别失败：这时候在屏幕上弹「没听清 · 再按一次说一遍」
            # 是误导——用户明明说清了，动作也做了。只在没执行过指令时才提示。
            if time.monotonic() - float(getattr(self, "_voice_cmd_at", 0.0) or 0.0) < 12.0:
                print("[voice] 已执行过指令，忽略这次迟到的识别失败：%s" % err, flush=True)
                return {"ok": True, "t": "voice_error", "error": err, "ignored": True}
            print("[voice] 识别失败：%s" % err, flush=True)
            self._voice_watchdog_stop()
            self._voice_mode = "error"
            hint = {
                "no_speech": "没听到说话",
                "voice_timeout": "识别超时了",
                "empty_text": "没听清",
                "voice_unavailable": "识别组件没装好",
            }.get(err, "识别失败")
            self._voice_show(hint, "再按一次说一遍", "按任意键关闭", "error")
            self._voice_hide.start(2400)
            return {"ok": True, "t": "voice_error", "error": err}

    def _ctl_actions_media(self, req, t):
        """媒体与外设：TTS 试听、音量、音频输出重载、触控板模式。"""
        if t == "speak":
            # 面板「回答语音」卡片的试听：让电视念一句指定文本。
            # 只发声，不录音、不改浮层状态；合成放到线程里，别堵住控制口。
            text = " ".join(str(req.get("text") or "").split())[:120]
            if not text:
                return {"ok": False, "error": "text 为空"}

            def _preview():
                hold_token = None
                try:
                    engine = _load_app_module("tts_engine")
                    if engine is None:
                        print("[tts] 试听失败：tts_engine 没找到", flush=True)
                        return
                    hold_token = _speech_audio_hold_begin()
                    engine.speak(text, app_name="fnos-tv-tts-preview")
                except Exception as exc:  # noqa: BLE001
                    print("[tts] 试听异常：%r" % (exc,), flush=True)
                finally:
                    _speech_audio_hold_end(hold_token)

            print("[tts] 面板试听：%s" % text[:40], flush=True)
            threading.Thread(target=_preview, daemon=True).start()
            return {"ok": True, "t": "speak", "text": text}
        if t == "volume":
            v = str(req.get("v") or "up").lower()
            if v == "up":
                self._volume_up()
            elif v == "down":
                self._volume_down()
            elif v == "mute":
                self._volume_mute_toggle()
            else:
                return {"ok": False, "error": "bad_volume", "v": v}
            level = None
            try:
                level = tv_volume.pct()
            except Exception:
                pass
            return {"ok": True, "t": "volume", "v": v, "level": level}
        if t == "audio_apply":
            # 面板改了音频输出（手动指定/恢复自动）后叫一次：重新按配置挑
            # 设备、搬走正在播的流、补音量。面板自己只是写了配置 + 设了默认
            # 输出，真正的复核在桌面这一侧，两边共用同一份 audio.json。
            hook = getattr(self, "_audio_apply_hook", None)
            if hook is None:
                return {"ok": False, "error": "音频控制还没就绪"}
            QTimer.singleShot(0, lambda: hook("面板音频输出设置"))
            return {"ok": True, "t": "audio_apply"}
        if t == "pointer_mode":
            # 触控板模式必须停掉 unclutter：手停两秒光标就被收走，用户看到的是
            # 「划了没反应」。退回按键模式后再隔 30 秒拉起来。
            v = str(req.get("v") or "on").strip().lower()
            on = v in ("on", "1", "true", "pad", "touchpad", "触控板")
            set_unclutter(not on)
            if not on:
                QTimer.singleShot(30000, lambda: set_unclutter(True))
            return {"ok": True, "t": "pointer_mode", "mode": "pad" if on else "key",
                    "unclutter": bool(not on)}

    def _ctl_actions_ui(self, req, t):
        """桌面与应用：回首页、按名字打开应用（原生应用已有窗口则激活）。"""
        if t == "home":
            # 必须延后执行：_exit_app_to_home() 会重建窗口/收 Chromium 管线，
            # 期间事件循环被嵌套处理，这条 QLocalSocket 会被判成断连，回包写
            # 不出去（真机日志：waitForBytesWritten() in UnconnectedState）。
            # 先把 "ok" 发走，动作交给下一轮事件循环。
            QTimer.singleShot(0, self._ctl_home_now)
            return {"ok": True, "t": "home"}
        if t == "open":
            name = str(req.get("name") or "").strip()
            if not name:
                return {"ok": False, "error": "bad_name"}
            idx = -1
            for i, app in enumerate(getattr(self, "catalog", [])):
                if isinstance(app, dict) and str(app.get("name") or "") == name:
                    idx = i
                    break
            if idx < 0:
                return {"ok": False, "error": "app_not_found", "name": name}
            app = self.catalog[idx]
            if isinstance(app, dict) and app.get("type") == "native":
                wins = self._app_windows(app)
                if wins:
                    self._activate_window(wins[0])
                    return {"ok": True, "t": "open", "name": name,
                            "idx": idx, "reused": True}
            # 同 home：open_app 会重建 Web 视图/Chromium 管线，期间嵌套事件
            # 循环会把这条 QLocalSocket 判成断连，回包写不出去。先回包再动作。
            QTimer.singleShot(0, lambda i=idx: self.open_app(i))
            return {"ok": True, "t": "open", "name": name, "idx": idx}

    def _kill_tree(self, pid, sig=signal.SIGTERM):
        """杀一棵进程树（自底向上）。

        为什么不能只 terminate QProcess：我们起的是 /bin/sh -c "<cmd>"，
        terminate 只打到那层 sh，真正的应用（红果TV 的 python main.py）成了
        孤儿继续跑，还占着单实例锁 —— 下一次 open 得到的是"已有一个实例在
        运行，本次退出"rc=3，用户看到的是点了没反应。实测残留了 2 个 sh +
        1 个 python。
        """
        try:
            with open("/proc/%d/task/%d/children" % (pid, pid)) as f:
                kids = [int(x) for x in f.read().split()]
        except OSError:
            kids = []
        for k in kids:
            self._kill_tree(k, sig)
        try:
            os.kill(pid, sig)
        except OSError:
            pass

    def _ctl_home_now(self):
        # 「回首页」也是人在操作。语音/手机控制走 socket，不产生 X 输入事件，
        # 不在这里复位的话 X idle 还是老值，刚回首页下一次 tick 就息屏。
        self._screen_wake("回首页")
        try:
            # 原生应用在跑时，home 的语义是"把它关掉回首页"。以前只调
            # _exit_app_to_home，它管的是网页视图，压根没碰 _native_proc ——
            # 结果遥控按首页，电视上的视频照播，state 里 native 一直是 true。
            # 终止整棵进程树后 _native_finished 会自己走完整的回首页流程
            # （恢复分辨率、收尸、show），这里不要重复做。
            proc = getattr(self, "_native_proc", None)
            if proc is not None:
                try:
                    pid = int(proc.processId())
                except Exception:
                    pid = 0
                if pid > 0:
                    self._kill_tree(pid, signal.SIGTERM)
                else:
                    proc.terminate()
                if not proc.waitForFinished(2000):
                    if pid > 0:
                        self._kill_tree(pid, signal.SIGKILL)
                    proc.kill()
                    proc.waitForFinished(1200)
                print("[tv] 遥控回首页：已终止原生应用", flush=True)
                return
            self._exit_app_to_home()
            self.show()
            self.raise_()
            self.activateWindow()
            try:
                self.enter_kiosk()
            except Exception:
                pass
        except Exception as exc:      # noqa: BLE001
            print("[tv] 遥控回首页失败：%r" % (exc,), flush=True)

    def _active_window_name(self):
        try:
            out = subprocess.run(["xdotool", "getactivewindow", "getwindowname"],
                                 capture_output=True, text=True, timeout=2)
            return (out.stdout or "").strip()
        except Exception:
            return ""

    def _voice_dictate(self):
        self._voice_start(force_dictation=True)

    def _voice_start(self, force_command=False, force_dictation=False):
        """启动一次录音。听写只用于网页输入框；其余场景都走语音指令。"""
        if self._voice_proc is not None:
            if self._voice_mode == "listening":
                self._voice_finalize()
            return
        # 开口 = 有人在场，先把屏幕叫回来。按语音键、手机推文本、听写三条路
        # 都从这里进，一处挡住就全覆盖；否则黑屏时说完话屏幕还是黑的，
        # 「语音唤不醒桌面」就是这么来的。
        self._screen_wake("语音")
        can_dictate = (self.page_name() == "web" and self.web is not None
                       and self.kbd_visible)
        if force_command:
            purpose = "command"
        elif force_dictation:
            purpose = "dictate"
        else:
            purpose = "dictate" if can_dictate else "command"
        if purpose == "dictate":
            if not can_dictate:
                # 键盘没开：先开键盘拿到真实输入框；语音本身不依赖焦点，
                # 但识别完必须知道往哪里写。
                self._kbd_open()
                QTimer.singleShot(120, self._voice_dictate)
                return
            if not self._voice_active_name:
                self._voice_active_name = self._active_window_name()
        if not os.path.isfile(VOICE_SCRIPT):
            self._voice_mode = "error"
            self._voice_show("语音服务未安装",
                             "缺少 %s，请重新安装桌面应用。" % VOICE_SCRIPT,
                             "按任意键关闭", "error")
            self._voice_hide.start(3000)
            return
        self._voice_purpose = purpose
        if purpose == "dictate":
            self._voice_wake = False
        # 识别服务不在就先拉起来：录音要 1.2~3 秒，模型加载和它并行跑，
        # 等录音结束服务早准备好了。拉不起来也不影响，识别会回退本地加载。
        try:
            self._asr_ensure()
        except Exception as exc:
            print("[tv] 常驻识别服务检查失败：%r" % (exc,), flush=True)
        self._voice_mode = "listening"
        self._voice_buffer = ""
        self._voice_started = time.monotonic()
        print("[voice] 开始录音 purpose=%s page=%s" % (purpose, self.page_name()),
              flush=True)
        wake_mode = bool(getattr(self, "_voice_wake", False)) and purpose != "dictate"
        if purpose == "dictate":
            self._voice_show("正在聆听…", "正在打开麦克风…")
        elif wake_mode:
            self._voice_show("我在听…", "唤醒成功，请说指令：打开音乐 / 播放某首歌 / 回首页",
                             "说完停 3 秒自动结束 · 按返回取消")
        else:
            self._voice_show("正在聆听…", "请说：播放中央一台 / 播放某个视频 / 暂停播放")
        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.SeparateChannels)
        proc.readyReadStandardOutput.connect(self._voice_read_stdout)
        proc.readyReadStandardError.connect(self._voice_read_stderr)
        proc.finished.connect(self._voice_finished)
        proc.errorOccurred.connect(self._voice_proc_error)
        self._voice_proc = proc
        argv = [VOICE_SCRIPT, "--json"]
        if wake_mode:
            # 唤醒后的指令常常是「你好飞牛，打开音乐」一口气说完，尾巴留长点
            argv.extend(["--silence-ms", str(WAKE_SILENCE_MS)])
        proc.start(sys.executable or "/usr/bin/python3", argv)
        self._voice_tick.start()
        self._voice_watchdog_arm(60000, "listening")

    def _voice_toggle(self):
        if self._voice_mode == "listening":
            self._voice_finalize()
        elif self._voice_mode in ("thinking", "done", "error"):
            self._voice_cancel()
        else:
            self._voice_active_name = self._active_window_name()
            self._voice_start(force_command=True)

    def _voice_finalize(self):
        if self._voice_mode != "listening" or self._voice_proc is None:
            return
        self._voice_mode = "thinking"
        self._voice_tick.stop()
        self._voice_show("正在识别…", "已听完，正在转成文字…", "请稍等", "think")
        self._voice_watchdog_arm(25000, "thinking")
        try:
            os.kill(int(self._voice_proc.processId()), signal.SIGINT)
        except (OSError, ValueError):
            pass

    def _voice_cancel(self):
        self._voice_watchdog_stop()
        self._voice_tick.stop()
        proc, self._voice_proc = self._voice_proc, None
        if proc is not None:
            try:
                proc.readyReadStandardOutput.disconnect(self._voice_read_stdout)
            except (TypeError, RuntimeError):
                pass
            try:
                proc.terminate()
                if not proc.waitForFinished(800):
                    proc.kill()
            except RuntimeError:
                pass
            proc.deleteLater()
        self._voice_mode = "idle"
        if self._voice_overlay is not None:
            self._voice_overlay.hide_overlay()
        self._voice_hide.stop()
        if self.kbd_visible:
            self.kbd.setFocus()

    def _voice_watchdog_arm(self, ms, expect):
        """给当前状态挂一个到点兜底；expect 是「到点时还停在这个状态才动手」。"""
        self._voice_watchdog_expect = expect
        self._voice_watchdog.start(ms)

    def _voice_watchdog_stop(self):
        self._voice_watchdog_expect = ""
        try:
            self._voice_watchdog.stop()
        except RuntimeError:
            pass

    def _voice_watchdog_fire(self):
        expect = self._voice_watchdog_expect
        self._voice_watchdog_expect = ""
        if not expect or self._voice_mode != expect:
            return                       # 期间已经走到别的状态，别插手
        print("[voice] 兜底：%s 超时（模式仍停在 %s），收尾"
              % (expect, self._voice_mode), flush=True)
        self._voice_mode = "error"
        if expect == "listening":
            self._voice_show("没收到声音", "再按一次说一遍", "按任意键关闭", "error")
        else:
            self._voice_show("没听清", "识别没回来，再按一次说一遍", "按任意键关闭", "error")
        self._voice_hide.start(2400)

    def _voice_read_stdout(self):
        if self._voice_proc is None:
            return
        raw = bytes(self._voice_proc.readAllStandardOutput()).decode("utf-8", "ignore")
        self._voice_buffer += raw
        while "\n" in self._voice_buffer:
            line, self._voice_buffer = self._voice_buffer.split("\n", 1)
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if isinstance(ev, dict):
                self._voice_event(ev)

    def _voice_read_stderr(self):
        # 后台把诊断写 stderr；不抽走会填满管道把进程卡死，stdout 又必须
        # 保持纯 JSON 事件，不能合并通道。
        if self._voice_proc is not None:
            self._voice_proc.readAllStandardError()

    def _voice_event(self, ev):
        name = str(ev.get("event") or "")
        if name == "ready":
            self._voice_mode = "listening"
            if getattr(self, "_voice_wake", False):
                # 唤醒进来的：麦克风和识别器已经就绪，文案要认得出这次是「被叫醒」
                self._voice_show("我在听…", "唤醒成功，请说指令：打开音乐 / 播放某首歌 / 回首页",
                                 "说完停 3 秒自动结束 · 按返回取消")
            else:
                self._voice_show("正在聆听…", "请说话，停顿后会自动结束")
        elif name == "level":
            if self._voice_overlay is not None:
                self._voice_overlay.set_level(float(ev.get("value") or 0))
        elif name == "speech":
            self._voice_show("听到了…", "正在听，停顿约 1 秒自动结束")
        elif name == "recognizing":
            self._voice_mode = "thinking"
            self._voice_tick.stop()
            self._voice_show("正在识别…", "已听完，正在转成文字…", "请稍等", "think")
        elif name == "text":
            text = " ".join(str(ev.get("text") or "").split())
            if not text:
                return
            self._voice_mode = "done"
            if self._voice_purpose == "dictate":
                self._voice_insert(text)
                self._voice_show("已输入", "“%s”" % text[:48],
                                 "继续说话可再按语音键", "listen", level=0.2)
                self._voice_hide.start(1800)
            else:
                self._voice_command(text)
        elif name == "error":
            self._voice_mode = "error"
            code = str(ev.get("code") or "")
            msg = str(ev.get("message") or "语音识别失败")
            titles = {
                "no_mic": "没有可用的麦克风",
                "no_speech": "没有听到说话",
                "asr_failed": "语音识别失败",
                "empty_text": "没有识别出文字",
                "disabled": "语音输入未启用",
                "asr_not_configured": "语音指令还没配置",
                "sensevoice_missing": "语音指令需要 SenseVoice",
                "sensevoice_unavailable": "SenseVoice 加载失败",
                "vosk_missing": "Vosk 模型没下载完",
                "bad_engine": "识别引擎配置有误",
            }
            need_model = code in ("asr_not_configured", "sensevoice_missing",
                                  "sensevoice_unavailable", "vosk_missing")
            self._voice_show(titles.get(code, "语音输入失败"), msg,
                             "面板 → 语音模型 → 下载 SenseVoice" if need_model
                             else "按任意键关闭", "error")
            self._voice_hide.start(5000 if need_model else 3000)
        elif name == "devices":
            pass

    def _voice_exact_app(self, text):
        """整句（剥掉「打开/启动」这类动词后）正好等于某个磁贴名时返回它。

        只认整串相等，不做子串匹配：说「红果搜赵传」不能被它吃掉。
        """
        s = re.sub(r"^(请|帮我|给我|我要|我想|打开|启动|进入|切到)+",
                   "", str(text or "").strip()).strip()
        s = re.sub(r"(吧|啊|呀|一下|看看)$", "", s).strip()
        if not s:
            return ""
        for app in getattr(self, "catalog", []) or []:
            if app.get("type") == "voice":
                continue
            if str(app.get("name") or "").strip() == s:
                return s
        return ""

    def _voice_match_app(self, text):
        """「打开相册」这种按应用名说的指令。

        应用清单只有启动器自己有，意图解析模块刻意不碰 UI，所以应用匹配放在这一层：
        先把「打开/启动/进入」这些动词剥掉，剩下的整串去和清单里的名字比。
        宁可返回空也别乱猜——猜错就去搜影视了，用户会觉得「它听不懂人话」。
        """
        s = str(text or "").strip()
        if not s:
            return ""
        norm = re.sub(r"^(请|帮我|给我|我要|我想要|我想|打开|启动|进入|切到|去看|去看一下|看看)+",
                      "", s).strip()
        norm = re.sub(r"(吧|啊|呀|一下|看看)$", "", norm).strip()
        if not norm:
            return ""
        # 「关闭相册」「退出设置」是关掉，不是打开：不排除的话下面
        # `name in norm` 会命中「相册」，把它们变成「打开相册」
        if re.search(r"(关闭|关掉|退出|别开|不要开|退掉)", norm):
            return ""
        best = ""
        for app in getattr(self, "catalog", []) or []:
            name = str(app.get("name") or "").strip()
            if not name or app.get("type") == "voice":
                continue
            hit = (norm == name) or (name in norm) or (len(norm) >= 3 and norm in name)
            if hit and len(name) > len(best):
                best = name
        return best

    # 语音问答的触发词。为什么要有前缀而不是「听不懂就丢给 AI」：
    # 本地意图不认识的话多了去了（口音、口误、背景音），一律走 AI 就会变成
    # 「随便说一句要等 8 秒，最后还答非所问」。用前缀把「我这是在提问」这件事
    # 说清楚，误触率几乎为零，代价是用户要多说三个字。
    AI_PREFIXES = ("问一下", "问下", "帮我查一下", "帮我查", "查一下", "查查",
                   "我想知道", "请问", "问一句", "帮我问问", "搜一下",
                   "介绍一下", "介绍下", "说说", "讲讲", "聊一聊", "聊下",
                   # 「看下天气」「说下这周该干嘛」其实是问话，不是让应用搜东西；
                   # 缺了这几条会被应用声明当成「在音乐里搜『下天气』」。
                   "看下", "看一下", "看看", "查下", "说下", "讲下", "问个")

    def _voice_decl_of(self, name):
        """按应用名取它在清单里的 voice 声明（没有就返回空 dict）。"""
        for app in getattr(self, "catalog", []) or []:
            if isinstance(app, dict) and str(app.get("name") or "") == str(name or ""):
                decl = app.get("voice")
                return decl if isinstance(decl, dict) else {}
        return {}

    @staticmethod
    def _decl_can_search(decl):
        """这个应用的声明里到底有没有「怎么搜」的落地方式。"""
        spec = (decl or {}).get("search") if isinstance(decl, dict) else None
        if not isinstance(spec, dict):
            return False
        return any(spec.get(k) for k in ("run", "socket", "http", "args"))

    def _voice_ai_prompt(self, text):
        """命中 AI 前缀就返回要去掉前缀的问题，否则返回空串。"""
        t = (text or "").strip()
        for p in self.AI_PREFIXES:
            if t.startswith(p):
                rest = t[len(p):].strip(" ，,、：:。？?")
                return rest
        return ""

    def _voice_intent_for(self, text):
        """一句话 → 意图；认不出来返回 None。

        顺序是「应用名 → 应用声明 → 通用意图 → 应用名兜底」，和原来一致；
        区别只是抽成函数，好让复合指令逐句算意图。
        """
        intent = None
        # 应用名优先：「打开红果短剧 TV」整句就是名字，必须先认出来。名字里
        # 常含应用自己的关键词（红果短剧 TV 含「红果」），不先拦这一下就会被
        # 声明匹配当成「在红果里搜『短剧 TV』」。
        exact = self._voice_exact_app(text)
        if exact:
            intent = {"action": "open_app", "query": exact}
        # 声明优先：哪个应用在自己的 voice 里声明了关键词/页词，这句话就归它。
        if intent is None and voice_registry is not None:
            try:
                intent = voice_registry.match(text, getattr(self, "catalog", []))
            except Exception as exc:                     # noqa: BLE001
                print("[voice] 声明匹配异常：%r" % (exc,), flush=True)
                intent = None
        if intent is not None:
            # 声明只认对了品类、却没有「怎么搜」的落地方式：这句话不是在让它
            # 搜东西，而是在问它 —— 天气插件就是这么被误吞的。用户说「明天
            # 成都天气」，声明命中「天气」得到 op=search，插件没有 search 落地，
            # 于是退化成「刷新了一下磁贴」，屏幕上什么都没回答（2026-12-10
            # 真机：日志里 `{'app': '天气', 'op': 'search', 'query': '成都明日'}`）。
            # 这类交回 AI 去答，别当成命令执行一半。
            if (str(intent.get("op") or "") == "search"
                    and not self._decl_can_search(
                        self._voice_decl_of(str(intent.get("app") or "")))):
                print("[voice] 声明只认了品类、没有搜索落地，交 AI 回答：%s"
                      % (intent,), flush=True)
                return None
            print("[voice] 命中声明：%s" % (intent,), flush=True)
        elif voice_intent is not None:
            intent = voice_intent.parse_command(text, context=self._voice_context())
        else:
            return None
        action = str(intent.get("action") or "none")
        # 应用名匹配只在「可能是在说某个应用」时做：说「打开相册」会被解析成
        # video(相册)，交给应用清单兜一下；说「音量五十」是明确动作，
        # 再去比应用名只会拖慢并增加误判。
        if action in ("video", "none"):
            app_name = self._voice_match_app(text)
            if app_name:
                intent = {"action": "open_app", "query": app_name}
                action = "open_app"
        # 音乐正在开着 / 正在放歌时，用户可能只念一个歌名（「爱江山更爱美人」
        # 「算你狠」），不说「播放/搜」。用本地曲库索引确认它真是一首歌再走
        # 点歌，避免把「今天天气怎么样」「讲个笑话」这种闲聊误当歌名；
        # 索引没命中的仍交给 AI 二次识别。
        if (str(intent.get("action") or "none") == "none"
                and music_lookup is not None
                and self._voice_context() == "music"
                and not self._voice_ai_prompt(text)):
            try:
                hit = music_lookup.match(text)
            except Exception as exc:                 # noqa: BLE001
                hit = None
                print("[voice] 本地曲库匹配异常：%r" % (exc,), flush=True)
            if hit:
                print("[voice] 曲库命中%s：%r -> %r"
                      % ("歌名" if hit.get("kind") == "title" else "歌手",
                         text[:40], hit.get("query")), flush=True)
                intent = {"action": "music",
                          "query": str(hit.get("query") or ""),
                          "raw": text,
                          "library": str(hit.get("kind") or "")}
                action = "music"
        if str(intent.get("action") or "none") == "none":
            return None
        route = _voice_route_mod()
        if route is not None:
            ep = route.episode_number(text)
            sea = route.season_number(text)
            if ep > 0 or sea > 0:
                intent = dict(intent)
                if ep > 0:
                    intent["episode"] = ep
                if sea > 0:
                    intent["season"] = sea
                q_now = str(intent.get("query") or "")
                if q_now:
                    # 「亮剑第二季第10集」里的季集只用来选片，别当关键词去搜
                    stripped = route.strip_episode(route.strip_season(q_now))
                    if stripped:
                        intent["query"] = stripped
                    else:
                        print("[voice] 搜索词只剩季/集数，按空词处理", flush=True)
                        intent["query"] = ""
        # 「播放我收藏的歌曲」也会先被通用意图认成 musicfavorites（只有页面、
        # 没有 op）。这里把「要放」转成 op，执行时不看品类看 op。
        action_now = str(intent.get("action") or "")
        if (action_now in ("musicfavorites", "musicdaily") and route is not None
                and route.wants_play(text)):
            intent = dict(intent)
            page = "favorites" if action_now == "musicfavorites" else "daily"
            intent["op"] = "page:%s:play" % page
        # 声明只认页面词（收藏/每日推荐），是不是「要放」得看动词：
        # 「播放我收藏的歌曲」= 打开收藏并开播，不是只打开让你自己按。
        if route is not None:
            op = str(intent.get("op") or "")
            if op.startswith("page:") and route.wants_play(text):
                intent = dict(intent)
                intent["op"] = route.upgrade_op(op, text)
        return intent

    def _voice_command(self, text, second=False):
        # 文本到手，识别这一步已经结束；后面的执行/AI 问答各有自己的兜底
        self._voice_watchdog_stop()
        if not second:
            ask = self._voice_ai_prompt(text)
            if ask:
                self._voice_ai_ask(ask)
                return
        if voice_intent is None and voice_registry is None:
            self._voice_show("语音指令不可用", "语音模块没有部署完整。",
                             "按任意键关闭", "error")
            self._voice_hide.start(2200)
            return
        # 一句话里塞了两件事：「打开音乐，播放我收藏的歌曲」。老实现整句交给
        # 声明匹配，只做了第一件，用户看到的就是「执行对了一半」。
        # 拆开逐句执行的前提是每一句都能认出来——有一句认不出就退回整句，
        # 该问助手还是问助手，别把半句闲话当指令。
        clauses = []
        route = _voice_route_mod()
        if route is not None and not second:
            clauses = route.split_clauses(text)
        if len(clauses) > 1:
            items = []
            for clause in clauses:
                it = self._voice_intent_for(clause)
                if it is None:
                    items = None
                    break
                items.append((clause, it))
            if items:
                items = self._voice_coalesce(items)
                print("[voice] 复合指令拆成 %d 段：%s"
                      % (len(items), " / ".join(c for c, _ in items)), flush=True)
                self._voice_queue.extend(items)
                self._voice_cmd_at = time.monotonic()
                self._voice_pump()
                return
        intent = self._voice_intent_for(text)
        if intent is None:
            if second:
                self._voice_show("没听懂", "换个说法，或直接在面板里点播",
                                 "按任意键关闭", "error")
                self._voice_hide.start(2600)
                return
            # 规则没看懂的句子别直接判「没听懂」：开着语音助手就交给她，
            # 让她自己判断是「再来一条准确指令」还是「直接回答」（二次操作）。
            print("[voice] 规则没解析出动作，交给助手识别：%s" % text[:40],
                  flush=True)
            self._voice_ai_ask(text, route=True)
            return
        self._voice_queue.append((text, intent))
        # 记下「这条指令真的进执行队列了」的时刻：代理补发 voice_error 时靠它判断
        # 该不该弹「没听清」（见 ctl 的 voice_error 分支）。
        self._voice_cmd_at = time.monotonic()
        self._voice_pump()

    def _voice_same_app(self, a, b):
        """两个应用名是不是同一个（容忍「音乐」/「音乐tv」这种写法差）。"""
        def norm(x):
            x = "".join(str(x or "").split()).lower()
            return x[:-2] if x.endswith("tv") else x
        return bool(norm(a)) and norm(a) == norm(b)

    def _voice_coalesce(self, items):
        """「打开音乐TV，播放我收藏的歌曲」合成一条：在音乐里打开收藏并开播。

        分开执行的话，第一条刚拉起应用、第二条多半还没看到它在跑，
        就会再起一个音乐窗口（两个进程互相盖、两路声音一起响）。
        """
        if len(items) < 2:
            return items
        out = []
        for text, it in items:
            action = str(it.get("action") or "")
            if out:
                prev_text, prev = out[-1]
                prev_action = str(prev.get("action") or "")
                prev_plain = (prev_action == "open_app"
                              or (prev_action == "app"
                                  and str(prev.get("op") or "open") in ("", "open")))
                same = (action == "app" and prev_plain
                        and self._voice_same_app(prev.get("query") or prev.get("app"),
                                                 it.get("app")))
                if same:
                    # 只留下「打开并做点什么」这一条；应用由它自己带起来
                    out[-1] = (prev_text + "，" + text, it)
                    continue
            out.append((text, it))
        return out

    def _voice_ai_ask(self, prompt, route=False):
        """把问题丢给子进程，等它回一行 JSON。

        为什么用 QProcess 而不是在主线程里直接请求：一次问答要好几秒，
        主线程等就是在卡桌面（连遥控器都按不动）。

        route=True 是二次识别：这句话桌面自己没解析出动作，让模型判断该
        补一条指令还是直接回答。
        """
        if self._voice_ai_proc is not None:
            self._voice_show("上一个问题还在等回答", "稍等一下再问", "请稍等", "think")
            return
        if not os.path.isfile(VOICE_AI_SCRIPT):
            self._voice_mode = "error"
            self._voice_show("AI 问答未安装", "缺少 %s，请重新安装桌面应用。"
                             % VOICE_AI_SCRIPT, "按任意键关闭", "error")
            self._voice_hide.start(3000)
            return
        self._voice_mode = "thinking"
        self._voice_show("正在问 AI…", "“%s”" % prompt[:36], "通常 7~10 秒", "think")
        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.SeparateChannels)
        proc.readyReadStandardOutput.connect(self._voice_ai_read)
        proc.readyReadStandardError.connect(self._voice_ai_read)
        proc.finished.connect(self._voice_ai_finished)
        proc.errorOccurred.connect(self._voice_ai_failed)
        self._voice_ai_buf = ""
        self._voice_ai_err = ""
        self._voice_ai_proc = proc
        self._voice_ai_route = bool(route)
        cmd = [VOICE_AI_SCRIPT]
        if route:
            cmd.append("--route")
            ctx = self._voice_context()
            if ctx:
                cmd += ["--context", ctx]
        cmd.append(prompt)
        proc.start(sys.executable or "/usr/bin/python3", cmd)
        self._voice_ai_timer.start(75000)

    def _voice_ai_read(self):
        proc = self._voice_ai_proc
        if proc is None:
            return
        self._voice_ai_buf += bytes(proc.readAllStandardOutput()).decode(
            "utf-8", "ignore")
        # stderr 必须抽走，否则管道填满会把子进程卡死。抽走不等于扔掉：
        # 子进程零输出退出时，这里就是唯一的现场（见 _voice_ai_finished）。
        err = bytes(proc.readAllStandardError()).decode("utf-8", "ignore")
        if err:
            self._voice_ai_err = (getattr(self, "_voice_ai_err", "") + err)[-400:]

    def _voice_ai_failed(self, err):
        """子进程根本没起来（解释器路径不对、脚本丢了权限之类）。

        这种时候不会走 finished，干等 75 秒超时才给提示，屏幕上一直是「正在问
        AI…」。起不来就当场说清楚。
        """
        try:
            if err != QProcess.ProcessError.FailedToStart:
                return          # 崩溃/被杀还有 finished，那边有完整收尾
        except AttributeError:
            pass
        proc = self._voice_ai_proc
        if proc is None:
            return
        self._voice_ai_proc = None
        self._voice_ai_timer.stop()
        reason = proc.errorString()
        print("[voice] AI 问答进程起不来：%s" % (reason,), flush=True)
        self._voice_ai_route = False
        self._voice_mode = "error"
        self._voice_show("AI 问答没能启动", reason[:60] or "换句话再试",
                         "按任意键关闭", "error")
        self._voice_hide.start(3200)
        proc.deleteLater()

    def _voice_ai_finished(self, *_args):
        # proc 必须在一进门就取出来。原来只在收尾那行写
        # `proc, self._voice_ai_proc = self._voice_ai_proc, None`，Python 因此把
        # proc 判定成整个函数的局部变量，上面「没交出结果」的 print 里引用它就抛
        # UnboundLocalError；而这跑在 Qt 槽里，异常直接把整个桌面 abort 掉
        # （2026-12-15 真机：识别出「.」→ 解析不出动作 → 交 AI → 子进程空输出 →
        # 桌面重启，用户看到的就是「唤醒完说什么都没反应」）。
        proc = self._voice_ai_proc
        # finished 可能先于最后一次 readyReadStandardOutput 派发。子进程答得快
        # （deepseek-flash 一秒就回）时这个竞态很容易撞上：回答明明已经写进管道，
        # 这里不补读一次就当成了空输出，屏幕上只剩「没听懂」。真机 21:0x 那次
        # 「讲个笑话」什么都没回来，就是栽在这。
        self._voice_ai_read()
        self._voice_ai_timer.stop()
        data = {}
        for line in reversed(self._voice_ai_buf.splitlines()):
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                data = json.loads(line)
                break
            except ValueError:
                continue
        if not data:
            print("[voice] AI 子进程没有交出结果：退出码=%s stderr=%s"
                  % (proc.exitCode() if proc is not None else "?",
                     (getattr(self, "_voice_ai_err", "") or "").strip()[-200:] or "-"),
                  flush=True)
        self._voice_ai_buf = ""
        self._voice_ai_err = ""
        self._voice_ai_proc = None
        if proc is not None:
            proc.deleteLater()
        meta = data.get("meta") or {}
        if meta.get("disabled"):
            # 面板里把 AI 助手关了：直接说清楚，别显示成「调用失败」
            self._voice_ai_route = False
            self._voice_mode = "error"
            self._voice_show("AI 助手已关闭", "要问答可在面板「AI 助手 → 启用」里打开",
                             "按任意键关闭", "error")
            self._voice_hide.start(3200)
            return
        route = data.get("route") or {}
        was_route = bool(getattr(self, "_voice_ai_route", False))
        self._voice_ai_route = False
        if data.get("ok") and str(route.get("kind") or "") == "command":
            cmd = str(route.get("text") or "").strip()
            if cmd and self._voice_mode == "thinking":
                print("[voice] 助手改写成指令：%s" % cmd[:48], flush=True)
                # 二次执行：这次不再回问模型（second=True），解析不出就提示没听懂，
                # 免得来回改成死循环。
                QTimer.singleShot(0, lambda: self._voice_command(cmd, second=True))
                return
        if data.get("ok") and data.get("text"):
            if self._voice_mode != "thinking":
                # 用户已经按键取消，回来的答案就别再弹了
                print("[voice] 回答到达时已被取消，丢弃", flush=True)
                return
            self._answer_show(str(data["text"]), data.get("meta") or {})
            return
        if was_route:
            # 二次识别没成（多半是 AI 还没配好或接口不通）：退回原来那句
            # 「没听懂」，别让一次闲话把电视说成网络故障。
            print("[voice] 二次识别没结果：%s"
                  % str(data.get("text") or "")[:60], flush=True)
            self._voice_mode = "error"
            self._voice_finish(3200, ok=False)
            self._voice_show("没听懂", "换个说法，或直接在面板里点播",
                             "按任意键关闭", "error")
            return
        self._voice_mode = "error"
        self._voice_show("AI 没有回答",
                         str(data.get("text") or "调用失败，稍后再试")[:60],
                         "按任意键关闭", "error")
        self._voice_hide.start(3200)

    def _voice_ai_timeout(self):
        proc, self._voice_ai_proc = self._voice_ai_proc, None
        if proc is not None:
            try:
                proc.kill()
                proc.waitForFinished(1500)
            except (RuntimeError, OSError):
                pass
            proc.deleteLater()
        self._voice_mode = "error"
        self._voice_show("AI 超时", "等了 75 秒还没回，可能网络或登录态有问题",
                         "按任意键关闭", "error")
        self._voice_hide.start(3600)

    def _answer_show(self, text, meta):
        """AI 回答：直接念出来，底部浮层当字幕。

        为什么不弹整屏答案页（2026-12-09 用户原话：回答不要单独弹页面，
        内容合成语音直接回答）：提问是躺着看电视时张个嘴的事，弹一整页还得
        按键关掉，比不说话更烦。所以现在只念，字幕跟着句子走，读完自己消失，
        想打断按任意键。
        """
        text = " ".join(str(text or "").split())
        if not text:
            return
        meta = meta or {}
        smeta = meta.get("search") or {}
        note = ""
        if smeta.get("engine"):
            note = "已联网 · %s" % smeta["engine"]
        elif smeta.get("weather"):
            note = "实时天气"
        try:
            secs = float(meta.get("seconds") or 0)
        except (TypeError, ValueError):
            secs = 0.0
        if secs:
            note = (note + " · " if note else "") + "%.1f 秒" % secs
        pieces = self._split_speech(text)
        print("[voice] AI 回答 %d 字，朗读 %d 段（%s）"
              % (len(text), len(pieces), note or "-"), flush=True)
        # 回答说在哪儿由宠物插件在清单里定死（pet.say）：bubble = 只走气泡，
        # 底部字幕整个让出来；subtitle（默认）= 底部字幕，宠物不参与。
        # 朗读永远照走，只是画不画那一版字幕的区别。
        bubble = self._pet_stream_start(text)
        if bubble:
            print("[voice] 字幕交给宠物气泡（插件 pet.say=bubble）", flush=True)
        self._pet_flash_mood(meta.get("mood"))
        self._answer_speak(pieces, note, subtitle=not bubble)

    def _pet_flash_mood(self, mood):
        """回答自带的情绪标签让宠物闪一下表情（happy/think），不认得的当没说。"""
        name = str(mood or "").strip().lower()
        if not name:
            return
        pet = getattr(self, "_pet", None)
        fn = getattr(pet, "flash_mood", None)
        if fn is None:
            return
        try:
            fn(name, 2600)
            print("[voice] 宠物表情：%s" % name, flush=True)
        except (RuntimeError, TypeError, AttributeError):
            pass

    def _split_speech(self, text):
        try:
            wake = _load_app_module("wake_word")
            return wake.split_pieces(text) or [text]
        except Exception as exc:          # noqa: BLE001
            print("[voice] 分段失败，整段读：%r" % (exc,), flush=True)
            return [text]

    def _answer_speak(self, pieces, note="", subtitle=True):
        self._speak_pieces = list(pieces)
        self._speak_idx = 0
        self._speak_stop = False
        self._speak_done = False
        self._speak_subtitle = bool(subtitle)
        # 豆芽一开口就把其他声音压住，整段回答播完/取消后再恢复，
        # 不能等每一句各自开关（分段间隙会让音乐抢进来）。
        hold_token = _speech_audio_hold_begin()
        self._voice_mode = "answer"
        self._voice_hide.stop()
        if self._answer_card is not None:
            self._answer_card.hide()
        if self._speak_subtitle:
            title = "AI 回答" + ("（%s）" % note if note else "")
            self._voice_show(title, self._speak_pieces[0], "任意键停止朗读", "done")
        elif self._voice_overlay is not None:
            # 气泡接管字幕时，请求阶段那块「正在问 AI…」也要收：它不属于字幕，
            # 挂着会跟气泡叠成两处显示（2.7.37 真机复现）。这里只隐画面，
            # 不走 _voice_hide —— 那个定时器连的是 _voice_reset，会把朗读掐断。
            self._voice_overlay.hide_overlay()
        self._speak_tick.start()
        threading.Thread(target=self._speak_worker,
                         args=(self._speak_pieces, hold_token), daemon=True).start()

    def _speak_worker(self, pieces, hold_token=None):
        try:
            self._speak_worker_body(pieces)
        finally:
            _speech_audio_hold_end(hold_token)

    def _speak_worker_body(self, pieces):
        tts = _load_app_module("tts_engine")
        wake = _load_app_module("wake_word") if tts is None else None
        if tts is None and wake is None:
            print("[voice] 朗读模块不可用（tts_engine / wake_word 都没找到）",
                  flush=True)
        self._speak_shown = -1
        ok_any = False
        temps = []

        def _kick(i):
            """后台把第 i 段合成成 wav（与播放并行），返回 (线程, 路径)。"""
            if tts is None or i >= len(pieces) or not pieces[i]:
                return None
            tmp = tempfile.NamedTemporaryFile(prefix="fnos-speak-", suffix=".wav",
                                              delete=False)
            tmp.close()
            path = tmp.name
            temps.append(path)

            def work():
                try:
                    tts.synthesize_piece(pieces[i], path)
                except Exception as exc:          # noqa: BLE001
                    print("[voice] 预合成第 %d 段异常：%r" % (i + 1, exc), flush=True)

            thread = threading.Thread(target=work, daemon=True)
            thread.start()
            return thread, path

        nxt = _kick(0)
        try:
            for i, piece in enumerate(pieces):
                if self._speak_stop:
                    break
                self._speak_idx = i
                if not piece:
                    nxt = _kick(i + 1)
                    continue
                print("[voice %s] 朗读第 %d/%d 段：%s"
                      % (time.strftime("%H:%M:%S"), i + 1, len(pieces), piece[:24]),
                      flush=True)
                # 先把下一段丢给后台，再放当前这段：边播边合成，
                # 段与段之间不再各停一次合成时间（长回答尤其明显）。
                ahead = _kick(i + 1)
                played = False
                if nxt is not None:
                    thread, path = nxt
                    thread.join()
                    try:
                        ready = (os.path.isfile(path)
                                 and os.path.getsize(path) > 2000)
                    except OSError:
                        ready = False
                    if ready:
                        played = tts.play_piece(path, app_name="fnos-tv-ai-answer")
                if not played:
                    # 合成失败或只有机械音（espeak 边合成边出声，拆不出文件）
                    if tts is not None:
                        played = tts.speak(piece, app_name="fnos-tv-ai-answer")
                    elif wake is not None:
                        played = wake.speak(piece, app_name="fnos-tv-ai-answer")
                if played:
                    ok_any = True
                nxt = ahead
        finally:
            for path in temps:
                try:
                    os.unlink(path)
                except OSError:
                    pass
        self._speak_done = True
        print("[voice] 朗读结束（%d 段，%s）"
              % (len(pieces), "出声" if ok_any else "没出声"), flush=True)

    def _speak_tick_timeout(self):
        if self._speak_stop or self._speak_done:
            self._speak_tick.stop()
            if self._voice_mode == "answer":
                self._voice_mode = "idle"
                if self._speak_subtitle:
                    self._voice_hide.start(1200)
                elif self._voice_overlay is not None:
                    self._voice_overlay.hide_overlay()
            print("[voice] 字幕收尾（第 %d/%d 段）"
                  % (self._speak_idx + 1, len(self._speak_pieces)), flush=True)
            if self._speak_subtitle:
                self._pet_rest()
            else:
                self._pet_stream_finish()
            return
        if not self._speak_pieces:
            return
        i = max(0, min(self._speak_idx, len(self._speak_pieces) - 1))
        if i == getattr(self, "_speak_shown", -1):
            return
        self._speak_shown = i
        if not getattr(self, "_speak_subtitle", True):
            return                  # 字幕被宠物气泡接管了，这一版不画
        self._voice_show("AI 回答", self._speak_pieces[i], "任意键停止朗读", "done")

    def _answer_page(self, delta):
        if self._answer_card is not None:
            self._answer_card.page(delta)

    def _answer_close(self):
        self._speak_stop = True
        self._speak_done = True
        self._speak_tick.stop()
        if self._answer_card is not None:
            self._answer_card.hide()
        if self._voice_overlay is not None:
            self._voice_overlay.hide_overlay()
        self._voice_hide.stop()
        self._voice_mode = "idle"
        self._pet_rest()

    def _voice_pump(self):
        """队列里取一条来执行。busy 期间新指令只入队，不抢执行位。"""
        if self._voice_busy or not self._voice_queue:
            return
        text, intent = self._voice_queue.pop(0)
        self._voice_busy = True
        if len(self._voice_queue) > 0:
            # 队列里还压着，浮层上加个计数，用户能看出「我说的都收到了」
            self._voice_queued_n = len(self._voice_queue)
        else:
            self._voice_queued_n = 0
        action = str(intent.get("action") or "none")
        q = str(intent.get("query") or "")
        if action == "open_app":
            self._voice_show("正在打开…", "“%s”" % q, "请稍等", "think")
            self._voice_open_app(q, [], "正在打开 %s…" % q)
            return
        labels = {
            "live": "正在打开直播…",
            "video": "正在打开影视TV…",
            "music": "正在打开音乐TV…",
            "pause": "正在暂停…",
            "resume": "正在继续播放…",
        }
        if action == "none":
            self._voice_mode = "error"
            self._voice_finish(3200, ok=False)
            self._voice_show("没听懂",
                             "“%s”\n可说：打开相册 / 播放中央一台 / 快进两分钟\n"
                             "暂停 / 下一集 / 声音大点 / 字幕 / 回桌面" % text[:32],
                             "按任意键关闭", "error")
            return
        self._voice_mode = "done"
        label = labels.get(action)
        if label is None and action == "app":
            op = str(intent.get("op") or "")
            label = {"search": "正在搜索…", "roam": "正在放…"}.get(
                op, "正在打开 %s…" % (intent.get("app") or ""))
        self._voice_show(label or "正在执行…",
                         "“%s”" % (text[:48] + ("（还有 %d 条）" % self._voice_queued_n
                                                if self._voice_queued_n else "")),
                         "请稍等", "think")
        self._voice_pending = intent
        self._voice_exec.start(350)

    def _voice_finish(self, hold=1400, ok=True):
        """一条指令执行完。队列还有货就接着跑，空了才让浮层自己淡出。

        原来每个分支各自 `_voice_hide.start()`，多条一起走时后一条的计时器
        会把前一条还没显示完的结果直接抹掉。
        """
        self._voice_busy = False
        self._voice_pending = None
        if self._voice_queue:
            self._voice_gap.start(900)
        else:
            self._voice_hide.start(hold)

    def _voice_hide_ui(self):
        """只收浮层，不动队列（打开应用这种要交棒给别的进程）。"""
        if self._voice_overlay is not None:
            self._voice_overlay.hide_overlay()

    def _voice_run_pending(self):
        intent, self._voice_pending = self._voice_pending, None
        if intent is not None:
            self._voice_execute(intent)

    # 语音指令 -> X11 键名。只放方向键和确认返回这类「看了就想按」的，
    # 播放/音量走上层自己的实现，别混在一起。
    _VOICE_KEYMAP = {
        "up": "Up", "down": "Down", "left": "Left",
        "right": "Right", "ok": "Return", "back": "Escape",
    }

    def _voice_native(self):
        """当前有没有原生播放（mpv）在跑。有的话精确控制走 mpv IPC。

        不能只看 NativePlayer.active 这个标记：叠层播放接管、页面重载、mpv 被
        别的路径拉起时，进程明明在播、socket 也还在，标记却停在 False，于是语音
        被当成「没有播放器」去按方向键——表现为说了「快进三十秒」，画面上什么都没
        发生。ipc socket 在，就说明播放器活着，以它为准。
        """
        native = getattr(self, "_native", None)
        if native is None:
            return None
        if getattr(native, "active", False):
            return native
        try:
            if os.path.exists(native._sock):
                return native
        except (AttributeError, OSError):
            pass
        return None

    def _voice_action(self, action, q):
        """执行「按一下就完事」的动作，返回 (ok, 给用户看的一句话)。

        这类动作要立刻反馈：说得对没对、动了多少，屏幕上得写清楚，
        否则用户不知道是没听见还是没执行。
        """
        if action == "seek":
            return self._voice_seek(q)
        if action == "volume":
            return self._voice_volume(q)
        if action == "key":
            key = self._VOICE_KEYMAP.get(q)
            if not key:
                return False, "不认识的按键"
            subprocess.run(["xdotool", "key", "--clearmodifiers", key],
                           capture_output=True, timeout=3)
            return True, ""
        if action == "speed":
            mpv = self._voice_native()
            if mpv is None:
                return False, "当前播放器不支持调倍速"
            rate = "1.0" if q == "normal" else q
            try:
                float(rate)
            except ValueError:
                return False, "倍速值看不懂"
            mpv.command(["set", "speed", rate])
            # mpv 忙的时候不一定会回 IPC 的 response，命令回了 success 反而不
            # 能当证据。直接回读属性：真到值了才算成。
            if not self._voice_settle(mpv, "speed", lambda v: abs(float(v) - float(rate)) < 0.01):
                return False, "播放器没响应，倍速没改成"
            return True, "倍速 %sx" % rate
        if action == "subtitle":
            mpv = self._voice_native()
            if mpv is None:
                return False, "当前播放器不支持字幕开关"
            if q == "on":
                mpv.command(["set", "sub-visibility", "yes"])
                if not self._voice_settle(mpv, "sub-visibility", lambda v: bool(v)):
                    return False, "播放器没响应，字幕没打开"
                return True, "字幕已开"
            if q == "off":
                mpv.command(["set", "sub-visibility", "no"])
                if not self._voice_settle(mpv, "sub-visibility", lambda v: not v):
                    return False, "播放器没响应，字幕没关掉"
                return True, "字幕已关"
            mpv.command(["cycle", "sub-visibility"])
            return True, "字幕已切换"
        if action in ("next", "prev"):
            mpv = self._voice_native()
            if mpv is not None:
                mpv.command(["playlist-next" if action == "next" else "playlist-prev",
                             "force"])
                return True, "下一集" if action == "next" else "上一集"
            # 网页/第三方：媒体键，播放器自己认
            subprocess.run(["xdotool", "key", "--clearmodifiers",
                            "XF86AudioNext" if action == "next" else "XF86AudioPrev"],
                           capture_output=True, timeout=3)
            return True, "下一集" if action == "next" else "上一集"
        return False, "这个指令还没接上"

    def _voice_settle(self, mpv, prop, ok, budget=2.0):
        """回读属性直到满足 ok(value) 或超时。mpv 收到命令要先排进主循环，
        属性不会立刻变；只查一次容易读到旧值，误报成"没做成"。"""
        deadline = time.time() + budget
        while time.time() < deadline:
            v = mpv.query(prop)
            try:
                if v is not None and ok(v):
                    return True
            except (TypeError, ValueError):
                pass
            time.sleep(0.15)
        return False

    def _voice_seek(self, spec):
        """spec："+30" 相对秒、"-60" 后退、"600" 绝对秒。

        相对跳转必须自己算目标秒再走 absolute，不能用 mpv 的 `seek N relative`：
        实测一条「快进三十秒」实际跳了 90 秒，说明这条命令被执行了三遍（IPC 收
        命令、回到主循环再执行，重连/重发都可能叠上去）。absolute 是幂等的，
        重复执行也只落到同一个位置。
        """
        try:
            sec = int(str(spec).strip())
        except ValueError:
            return False, "秒数没听清"
        mpv = self._voice_native()
        if mpv is not None:
            # 相对跳转先问出当前进度，自己算目标秒再发 absolute（幂等，重发也只
            # 落一个位置）。执行完再回读一次进度：只认「位置真的到了」，
            # 命令有没有回 success 反而不重要——mpv 忙的时候回包会迟到。
            if str(spec).strip().startswith(("+", "-")):
                cur = mpv.query("time-pos")
                if not isinstance(cur, (int, float)):
                    return False, "读不到播放进度"
                target = max(0.0, float(cur) + sec)
                mpv.command(["seek", target, "absolute"])
                if not self._voice_settle(mpv, "time-pos",
                                          lambda v: abs(float(v) - target) <= 3):
                    return False, "播放器没响应，快进没做成"
                return True, ("快进 %d 秒" % sec) if sec > 0 else ("快退 %d 秒" % -sec)
            mpv.command(["seek", sec, "absolute"])
            if not self._voice_settle(mpv, "time-pos", lambda v: abs(float(v) - sec) <= 3):
                return False, "播放器没响应，跳转没做成"
            return True, "跳到 %d:%02d" % (sec // 60, sec % 60)
        if not sec:
            return False, "要跳多少？"
        # 网页播放器没有 IPC：方向键左右 10 秒、上下 60 秒（和 native_player
        # 的按键映射一致）。连按上限 12 次，再多页面会忙不过来。
        step = 60 if abs(sec) >= 60 else 10
        times = max(1, min(12, int(round(abs(sec) / float(step)))))
        key = ("Up" if sec > 0 else "Down") if step == 60 else ("Right" if sec > 0 else "Left")
        print("[voice] seek 走按键兜底 %r 键=%s 次=%d" % (spec, key, times), flush=True)
        for _ in range(times):
            subprocess.run(["xdotool", "key", "--clearmodifiers", key],
                           capture_output=True, timeout=3)
        return True, ("快进约 %d 秒" if sec > 0 else "快退约 %d 秒") % (times * step)

    def _voice_volume(self, q):
        try:
            if q == "up":
                self._volume_up()
            elif q == "down":
                self._volume_down()
            elif q == "mute":
                if not tv_volume.muted():
                    self._volume_mute_toggle()
                return True, "已静音"
            elif q == "unmute":
                if tv_volume.muted():
                    self._volume_mute_toggle()
                return True, "已取消静音"
            else:
                try:
                    tv_volume.set_pct(int(q))
                except ValueError:
                    return False, "音量值没听清"
            try:
                level = int(round(float(tv_volume.pct())))
            except Exception:
                level = -1
            return True, ("音量 %d%%" % level) if level >= 0 else ""
        except Exception as exc:      # noqa: BLE001
            return False, "音量没调成：%r" % (exc,)

    def _voice_execute(self, intent):
        action = str(intent.get("action") or "")
        q = str(intent.get("query") or "").strip()
        try:
            if action in ("pause", "resume"):
                self._voice_media_key(action)
                return
            if action in ("seek", "volume", "key", "speed",
                          "subtitle", "next", "prev"):
                ok, note = self._voice_action(action, q)
                # 语音执行结果必须看得见：这条日志是排查「说了没反应」的唯一线索
                # （之前 seek 悄悄走兜底按方向键，屏幕上什么都不显示，日志也没有）。
                print("[voice] %s q=%r -> ok=%s note=%r native=%s"
                      % (action, q, ok, note, self._voice_native() is not None),
                      flush=True)
                self._voice_mode = "done" if ok else "error"
                if ok:
                    self._voice_show(note or "好的", "", "按语音键可再说一次", "listen")
                else:
                    self._voice_show("没做成", note or "这个操作现在不可用",
                                     "按任意键关闭", "error")
                self._voice_finish(1200 if ok else 2600, ok)
                return
            if action == "home":
                self._voice_show("回桌面", "", "请稍等", "think")
                QTimer.singleShot(120, self._ctl_home_now)
                QTimer.singleShot(140, lambda: self._voice_finish(600))
                return
            if action == "exit":
                self._voice_show("退出", "回到桌面", "请稍等", "think")
                QTimer.singleShot(120, self._ctl_home_now)
                QTimer.singleShot(140, lambda: self._voice_finish(600))
                return
            if action == "time":
                import datetime
                now = datetime.datetime.now()
                self._voice_show(now.strftime("%H:%M"),
                                 now.strftime("%m月%d日 ") + "周一二三四五六日"[now.weekday()],
                                 "按任意键关闭", "listen")
                self._voice_mode = "done"
                self._voice_finish(2400)
                return
            if action == "app":
                # 声明命中：应用名和动作都来自清单里的 voice 字段
                self._voice_app_op(str(intent.get("app") or ""),
                                   str(intent.get("op") or "search"), q,
                                   episode=int(intent.get("episode") or 0),
                                   season=int(intent.get("season") or 0))
                return
            if action in ("live", "video", "music", "musicfavorites", "musicdaily"):
                # 通用意图（说了品类、没说应用）：交给声明里有这个品类的应用。
                # 没任何应用声明该品类时才退回内置名字，保证老清单照旧能用。
                kind = {"musicfavorites": "music", "musicdaily": "music"}.get(
                    action, action)
                app = (voice_registry.kind_app(self.catalog, kind)
                       if voice_registry is not None else None)
                if app is None:
                    app = self._voice_legacy_app(action)
                if app is None:
                    self._voice_mode = "error"
                    self._voice_show("没有能接的应用",
                                     "清单里没有声明「%s」能力的应用" % kind,
                                     "按任意键关闭", "error")
                    self._voice_finish(2400, ok=False)
                    return
                if action in ("musicfavorites", "musicdaily"):
                    # 意图里已经算好 op（比如「播放我收藏的歌曲」是
                    # page:favorites:play）就用它，别把开播又抹掉
                    op = str(intent.get("op") or "") or (
                        "page:" + ("favorites" if action == "musicfavorites"
                                   else "daily"))
                elif action == "music" and not q:
                    op = "roam"          # 「放首歌」这类没给歌名的
                else:
                    op = "search"
                self._voice_app_op(str(app.get("name") or ""), op, q,
                                   episode=int(intent.get("episode") or 0),
                                   season=int(intent.get("season") or 0))
                return
            self._voice_finish(900)
        except Exception as exc:
            self._voice_mode = "error"
            self._voice_show("执行失败", "%r" % (exc,), "按任意键关闭", "error")
            self._voice_finish(2600, ok=False)

    # 内置应用的兜底入口：老清单（2.5.0 之前）里没有 voice 声明，或者某个
    # 品类压根没人声明时，还按老名字找，不至于「升级完语音就不认人了」。
    _LEGACY_APP_BY_KIND = {"video": ("影视TV",), "music": ("音乐tv", "音乐"),
                           "live": ("直播",)}

    def _voice_legacy_app(self, action):
        kind = {"musicfavorites": "music", "musicdaily": "music"}.get(action, action)
        for name in self._LEGACY_APP_BY_KIND.get(kind, ()):
            idx = self._voice_app_index(name)
            if idx >= 0:
                return self.catalog[idx]
        return None

    def _voice_app_running(self, app):
        """这个应用现在是不是正开着（看 declare 的 detect 片段 / 磁贴命令）。"""
        if getattr(self, "_native_proc", None) is None:
            return False
        cmd = str(app.get("cmd") or "").strip()
        frags = []
        decl = app.get("voice") if isinstance(app, dict) else None
        if isinstance(decl, dict):
            frags = [d for d in decl.get("detect") or [] if d]
        # 磁贴命令名也要比：影视TV 的 declare 写的是 media-tv，实际命令行是
        # fnos-tv-media-run，只比 detect 会永远判成「没开」，于是一次语音就
        # 重启一次应用（用户看到影视TV 退一遍再进来）。
        if cmd:
            frags.append(cmd.rsplit("/", 1)[-1])
        return self._voice_cmdline_matches(frags)

    def _voice_cmdline_matches(self, fragments):
        low = str(getattr(self, "_native_cmd", "") or "").lower()
        return bool(low) and any(str(f).lower() in low for f in fragments if f)

    def _voice_app_op(self, name, op, q, episode=0, season=0):
        """按声明执行一个应用的语音动作：socket → http → 换进程起 args。

        episode>0 / season>0 = 「播第 N 季第 M 集」：影视TV 认这两个参数
        （季集只用来选片，不混进搜索词）。
        """
        idx = self._voice_app_index(name)
        app = self.catalog[idx] if idx >= 0 else None
        if not app:
            self._voice_mode = "error"
            self._voice_show("没有这个应用", "应用清单里没有「%s」" % name,
                             "按任意键关闭", "error")
            self._voice_finish(2400, ok=False)
            return
        if voice_registry is None:
            self._voice_open_app(name, [], "正在打开 %s…" % name)
            return
        # page:favorites:play —— 页面 + 要放东西。声明里只有页面本身（args/payload
        # 都是「打开页」），开播那一步由应用在页面声明里用 "play" 补上（args 和
        # payload extras）。应用没声明就只开页，别把不认识的参数丢给它。
        page, want_play = "", False
        route = _voice_route_mod()
        if route is not None and op.startswith("page:"):
            page, want_play = route.split_page_op(op)
            op = "page:" + page
        spec = voice_registry.op_spec(app, op) if op not in ("", "open") else None
        if spec is None:
            # 没声明这个动作：不猜，只把应用打开（和「打开某某」一致）
            self._voice_open_app(name, [], "正在打开 %s…" % name)
            return
        if (episode > 0 or season > 0) and not q and not op.startswith("page:"):
            # 「播第十集」「第二季」：没有片名，就只在当前详情页跳季/跳集。
            if self._voice_app_running(app):
                label = ("正在跳到第 %d 季第 %d 集" % (season, episode)
                         if season > 0 and episode > 0 else
                         "正在跳到第 %d 季" % season if season > 0 else
                         "正在跳到第 %d 集" % episode)
                self._voice_call(app, spec, q, label, episode=episode, season=season)
            else:
                # 光说「第六集」而没有打开的影片：拉起一个空窗口什么也不会
                # 发生，不如直接说清楚。
                self._voice_mode = "error"
                self._voice_show("先选部片",
                                 "说「播放亮剑第二季第 10 集」，或先在影视TV 里进详情",
                                 "按任意键关闭", "error")
                self._voice_finish(2600, ok=False)
            return
        play_spec = spec.get("play") if isinstance(spec.get("play"), dict) else None
        if want_play and not play_spec:
            print("[voice] %s 的「%s」页没声明开播参数，只开页"
                  % (name, page), flush=True)
            want_play = False
        title = {"search": "正在搜索", "roam": "随便放点"}.get(
            op, "正在打开")
        if op.startswith("page:"):
            title = "正在打开「%s」" % (spec.get("words") or [op[5:]])[0]
        if want_play:
            title = title + "并播放"
        sock = str(spec.get("socket") or "")
        if sock and self._voice_app_running(app):
            # 应用已经在跑：把请求打进它自己的接口，同一个窗口换内容，
            # 不退出重进（影视/音乐因此不会「先黑一下再从头加载」）。
            # 跳页例外：商店版的音乐 App 那个 socket 只认歌名（回「没说歌名」），
            # 把页请求发过去等于丢进黑洞，交给下面的 --page 入口。
            self._voice_call(app, spec, q, title, play=want_play,
                             page_op=op.startswith("page:"), episode=episode,
                             season=season)
            return
        http = str(spec.get("http") or "")
        if http:
            self._voice_call(app, spec, q, title, play=want_play,
                             page_op=op.startswith("page:"), episode=episode,
                             season=season)
            return
        cmd = voice_registry.build_argv(spec, app, q, os.getuid())
        if cmd and season > 0:
            cmd += " --season %d" % int(season)
        if cmd and episode > 0:
            cmd += " --episode %d" % int(episode)
        if cmd and want_play:
            cmd = self._voice_argv_with_play(cmd, spec, app)
        if cmd:
            self._voice_show(title, "正在启动，请稍等…", "请稍等", "think")
            QTimer.singleShot(300, lambda: self._voice_launch_cmd(cmd))
            return
        self._voice_open_app(name, [], "正在打开 %s…" % name)

    def _voice_argv_with_play(self, cmd, spec, app):
        """把 --page favorites 那条命令补成 --page favorites --play。"""
        play = (spec or {}).get("play")
        args = play.get("args") if isinstance(play, dict) else None
        # 只加参数，别再拼一遍 run：build_argv 会兜回 app 的 cmd，重复起命令
        extra = [shlex.quote(str(a)) for a in (args or [])
                 if isinstance(a, str) and "{" not in a]
        return (cmd + " " + " ".join(extra)).strip() if extra else cmd

    def _voice_call(self, app, spec, q, title, fallback=True, play=False,
                    page_op=False, episode=0, season=0):
        """socket / http 落地：起 fnos-tv-voice-call，回包再决定显示什么。"""
        name = str(app.get("name") or "")
        sock = str(spec.get("socket") or "")
        http = str(spec.get("http") or "")
        if sock and self._voice_app_running(app):
            target = ["--socket", sock.replace("{uid}", str(os.getuid()))]
        elif http:
            target = ["--http", str(voice_registry.fill(
                http, q, os.getuid(), name))]
            if str(spec.get("method") or "POST") == "GET":
                target += ["--method", "GET"]
        elif sock:
            target = ["--socket", sock.replace("{uid}", str(os.getuid()))]
        else:
            self._voice_open_app(name, [], "正在打开 %s…" % name)
            return
        payload = voice_registry.payload_for(spec, q, os.getuid(), name)
        if play:
            extra = (spec.get("play") or {}).get("payload")
            if isinstance(extra, dict):
                payload.update(extra)
            else:
                payload["play"] = True
        if episode > 0:
            # 影视TV 的 socket 协议认 episode：搜到片后直接落第 N 集
            payload["episode"] = int(episode)
        if season > 0:
            payload["season"] = int(season)
        timeout = float(spec.get("timeout") or 3.0)
        if q:
            # 带关键词的搜索要先在应用里找一遍：音乐tv 没有搜索接口，只能
            # 扫全库（真机 7540 首，12 线程并发 10~20 秒）。声明里的 3 秒是给
            # 「写进播放队列」这种毫秒级接口的，拿它卡搜索必然超时——12-13
            # 早上「播放音乐爱你」就是这么被 3 秒掐断的。
            timeout = max(timeout, 20.0)
        if not os.path.isfile(VOICE_CALL_SCRIPT):
            # 老机器上没这个脚本：退回「换进程起」，至少这句指令不掉地上
            cmd = voice_registry.build_argv(spec, app, q, os.getuid())
            if cmd and play:
                cmd = self._voice_argv_with_play(cmd, spec, app)
            if cmd:
                self._voice_launch_cmd(cmd)
            else:
                self._voice_open_app(name, [], "正在打开 %s…" % name)
            return
        self._voice_show(title, ("正在搜「%s」…" % q) if q else "请稍等",
                         "请稍等", "think")
        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        state = {"out": ""}

        def _read(p=proc):
            try:
                state["out"] += bytes(p.readAllStandardOutput()).decode(
                    "utf-8", "replace")
            except (AttributeError, RuntimeError):
                pass

        proc.readyReadStandardOutput.connect(_read)
        proc.finished.connect(
            lambda *_: self._voice_call_done(app, spec, q, title,
                                             state["out"], fallback,
                                             play=play, page_op=page_op))
        self._voice_push_proc = proc          # 防回收：被 GC 就收不到 finished
        args = target + ["--payload", json.dumps(payload, ensure_ascii=False),
                         "--timeout", "%.1f" % min(timeout, 40.0)]
        print("[voice] %s 落地 %r 最多等 %.1fs"
              % (str(app.get("name") or ""), q, min(timeout, 40.0)), flush=True)
        proc.start(VOICE_CALL_SCRIPT, args)

    def _voice_call_done(self, app, spec, q, title, out, fallback=True,
                         play=False, page_op=False, episode=0):
        ok = False
        note = ""
        title_txt = ""
        for line in reversed((out or "").strip().splitlines()):
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                res = json.loads(line)
            except ValueError:
                continue
            ok = bool(res.get("ok"))
            title_txt = str(res.get("title") or "")
            note = str(res.get("reason") or "")
            break
        name = str(app.get("name") or "")
        print("[voice] %s 落地 %r -> ok=%s title=%r reason=%r"
              % (name, q, ok, title_txt, note), flush=True)
        if ok:
            self._voice_mode = "done"
            self._voice_show(title_txt or title, ("「%s」" % q) if q else "已经打开",
                             "按语音键可再说一次", "listen")
            self._voice_finish(1400, ok=True)
            return
        cmd = voice_registry.build_argv(spec, app, q, os.getuid()) if fallback else ""
        if cmd and page_op:
            # 在跑的实例不认跳页（商店版音乐 App 的 socket 只认歌名）：
            # 换成本桌面自己的入口，带页参数（要开播就带 --play）重起一次。
            if play:
                cmd = self._voice_argv_with_play(cmd, spec, app)
            print("[voice] %s 跳页没通（%s），改用本桌面入口重起"
                  % (str(app.get("name") or ""), note or "无回包"), flush=True)
            self._voice_launch_cmd(cmd)
            return
        if cmd and not self._voice_app_running(app):
            # 接口没通但应用本来就没开：直接带参数把它拉起来，别让这句话掉地上
            self._voice_launch_cmd(cmd)
            return
        low = (note or "").lower()
        stuck = any(x in low for x in ("发不进去", "没回应", "timed out", "timeout"))
        if stuck and cmd:
            # 应用开着却一声不吭：这个实例已经僵了（控制口不接活）。杀掉带参数
            # 重起一次，比把「TimeoutError('timed out')」甩到屏幕上强。
            print("[voice] %s 没应答，按卡死处理：杀掉按参数重起" % name, flush=True)
            self._voice_show("应用卡住了", "正在重开 %s…" % name, "请稍等", "think")
            self._voice_launch_cmd(cmd)
            return
        self._voice_mode = "error"
        if stuck:
            note = "%s 没应答" % name
        self._voice_show("没做成", note or "「%s」没有响应" % name,
                         "按任意键关闭", "error")
        self._voice_finish(2400, ok=False)

    def _voice_app_index(self, name):
        for i, app in enumerate(getattr(self, "catalog", []) or []):
            if str(app.get("name") or "") == name:
                return i
        return -1

    def _voice_open_app(self, name, extra, title):
        idx = self._voice_app_index(name)
        app = self.catalog[idx] if idx >= 0 else None
        if not app:
            self._voice_mode = "error"
            self._voice_show("没有这个应用", "应用清单里没有「%s」" % name,
                             "按任意键关闭", "error")
            self._voice_finish(2400, ok=False)
            return
        cmd = str(app.get("cmd") or "").strip()
        if cmd and app.get("type") == "native":
            if extra:
                cmd += " " + " ".join(shlex.quote(x) for x in extra)
            self._voice_show(title, "正在启动，请稍等…", "请稍等", "think")
            QTimer.singleShot(300, lambda: self._voice_launch_cmd(cmd))
            return
        # 网页应用（没有原生命令）：交给现有 open_app，语音命令只当入口
        self._voice_hide_ui()
        self._voice_mode = "idle"
        self._voice_tick.stop()
        self.open_app(idx)
        self._voice_finish(0)

    def _voice_context(self):
        """现在开着哪个应用：music / video / live / ""（桌面或网页应用）。

        给 voice_intent.parse_command 当默认值用。判断只看命令行——窗口名
        不可靠，第三方壳什么名字都有；命令行是本桌面自己拼的，稳定。
        品类来自应用自己的声明（voice.kinds + voice.detect）；没声明的老清单
        才退回下面这几条内置片段。
        """
        low = str(getattr(self, "_native_cmd", "") or "").lower()
        if not low:
            return ""
        if voice_registry is not None:
            kind = voice_registry.context_kind(getattr(self, "catalog", []), low)
            if kind:
                return kind
        if "voice-music" in low or "music_voice" in low or "fn-music-tv" in low:
            return "music"
        if "media-tv" in low:
            return "video"
        if "live-native" in low or "fnos-tv-live" in low:
            return "live"
        return ""

    def _media_ctl_alive(self):
        if not os.path.exists(MEDIA_CTL_PATH):
            return False
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(0.4)
            s.connect(MEDIA_CTL_PATH)
            s.close()
            return True
        except OSError:
            return False

    def _media_ctl_send(self, q, episode=0, timeout=1.5):
        """直接连影视TV 的控制口发一句搜索；返回 (ok, reason)。

        为什么不走子进程 stdout：fnos-tv-media-run 这层壳把 stdout 全量
        重定向到 /tmp/fnos-tv-media.log（为了让崩溃日志进得去），启动器
        一个字节都收不到。控制口这边的回包是「已排队」而不是「搜完了」，
        毫秒级，同步发一次比再起一个进程干净。
        """
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(timeout)
            s.connect(MEDIA_CTL_PATH)
        except OSError as exc:
            return False, "影视TV 没接上：%r" % (exc,)
        try:
            req = {"search": q, "autoplay": True}
            if int(episode or 0) > 0:
                req["episode"] = int(episode)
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

    def _voice_media_push(self, q, episode=0):
        """把关键词交给正在跑的影视TV，不重启应用。

        和音乐同一个毛病：以前和「打开应用」共用 _voice_launch_cmd，先杀
        再起。影视TV 现在自己带控制口，第二次起就是往那儿发一句话。
        """
        idx = self._voice_app_index("影视TV")
        app = self.catalog[idx] if idx >= 0 else None
        cmd = str((app or {}).get("cmd") or "").strip()
        if not cmd:
            self._voice_open_app("影视TV", ["--search", q, "--autoplay"],
                                 "正在打开影视TV…")
            return
        self._voice_show("搜索", "正在影视库里找「%s」…" % q, "请稍等", "think")
        ok, reason = self._media_ctl_send(q, episode)
        print("[voice] media push %r -> ok=%s reason=%r" % (q, ok, reason), flush=True)
        self._voice_mode = "done" if ok else "error"
        if ok:
            self._voice_show("正在搜", q, "结果在影视TV 里", "listen")
            self._voice_finish(1200, ok=True)
        else:
            # 控制口在但发不进去：退回「打开影视TV 并搜」的老路，别让这
            # 句话直接掉地上
            self._voice_open_app("影视TV", ["--search", q, "--autoplay"],
                                 "正在打开影视TV…")

    def _music_ctl_alive(self):
        """已经在放歌的音乐进程在不在。"""
        if not os.path.exists(MUSIC_CTL_PATH):
            return False
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(0.4)
            s.connect(MUSIC_CTL_PATH)
            s.close()
            return True
        except OSError:
            return False

    def _voice_music_page_push(self, page, title):
        """已经在放歌时说「我的收藏 / 每日推荐」：只让原窗口跳页。"""
        self._voice_show(title, "正在打开「%s」…" % title, "请稍等", "think")
        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        state = {"out": ""}

        def _read(p=proc):
            try:
                state["out"] += bytes(p.readAllStandardOutput()).decode(
                    "utf-8", "replace")
            except (AttributeError, RuntimeError):
                pass

        proc.readyReadStandardOutput.connect(_read)
        proc.finished.connect(
            lambda *_: self._voice_music_page_done(page, title, state["out"]))
        self._voice_push_proc = proc
        proc.start(VOICE_MUSIC_SCRIPT, ["--page", page])

    def _voice_music_page_done(self, page, title, out):
        ok = False
        reason = ""
        for line in reversed((out or "").strip().splitlines()):
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                res = json.loads(line)
            except ValueError:
                continue
            ok = bool(res.get("ok"))
            reason = str(res.get("reason") or "")
            break
        print("[voice] music page %s -> ok=%s reason=%r" % (page, ok, reason),
              flush=True)
        self._voice_mode = "done" if ok else "error"
        if ok:
            self._voice_show(title, "已经打开", "按语音键可再说一次", "listen")
            self._voice_finish(1400, ok=True)
        else:
            self._voice_show("没打开", reason or "音乐TV 没响应",
                             "按任意键关闭", "error")
            self._voice_finish(2400, ok=False)

    def _voice_music_roam_push(self):
        """已经在放歌时说「放首歌」：只发 roam，不重启窗口。"""
        self._voice_show("放首歌", "正在进入随机漫游…", "请稍等", "think")
        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        state = {"out": ""}

        def _read(p=proc):
            try:
                state["out"] += bytes(p.readAllStandardOutput()).decode(
                    "utf-8", "replace")
            except (AttributeError, RuntimeError):
                pass

        proc.readyReadStandardOutput.connect(_read)
        proc.finished.connect(lambda *_: self._voice_music_roam_done(state["out"]))
        self._voice_push_proc = proc
        proc.start(VOICE_MUSIC_SCRIPT, ["--roam"])

    def _voice_music_roam_done(self, out):
        ok = False
        title = "随机漫游"
        reason = ""
        for line in reversed((out or "").strip().splitlines()):
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                res = json.loads(line)
            except ValueError:
                continue
            ok = bool(res.get("ok"))
            title = str(res.get("title") or "随机漫游")
            reason = str(res.get("reason") or "")
            break
        print("[voice] music roam -> ok=%s title=%r reason=%r"
              % (ok, title, reason), flush=True)
        self._voice_mode = "done" if ok else "error"
        if ok:
            self._voice_show("随机漫游", title, "按语音键可再说一次", "listen")
            self._voice_finish(1400, ok=True)
        else:
            self._voice_show("没做成", reason or "漫游没起来",
                             "按任意键关闭", "error")
            self._voice_finish(2400, ok=False)

    def _voice_music_push(self, q):
        """把歌名交给正在放的那个音乐进程，不重启应用。

        以前这里和「打开影视TV」共用 _voice_launch_cmd：先 terminate 当前
        原生应用、再起新进程，用户看到的就是「说一句切歌，音乐软件退出、
        黑一下、重新进来、从播放页从头加载」。音乐本来就该像按一下下一首。
        """
        self._voice_show("切歌", "正在音乐库找「%s」…" % q, "请稍等", "think")
        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        state = {"out": ""}

        def _read(p=proc):
            try:
                state["out"] += bytes(p.readAllStandardOutput()).decode(
                    "utf-8", "replace")
            except (AttributeError, RuntimeError):
                pass

        proc.readyReadStandardOutput.connect(_read)
        proc.finished.connect(lambda *_: self._voice_music_push_done(q, state["out"]))
        self._voice_push_proc = proc          # 防回收：QProcess 被 GC 就收不到 finished
        proc.start(VOICE_MUSIC_SCRIPT, ["--push", "--query", q])

    def _voice_music_push_done(self, q, out):
        title = ""
        ok = False
        reason = ""
        for line in reversed((out or "").strip().splitlines()):
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                res = json.loads(line)
            except ValueError:
                continue
            ok = bool(res.get("ok"))
            title = str(res.get("title") or "")
            reason = str(res.get("reason") or "")
            break
        print("[voice] music push %r -> ok=%s title=%r reason=%r"
              % (q, ok, title, reason), flush=True)
        self._voice_mode = "done" if ok else "error"
        if ok:
            self._voice_show("正在播放", title or q, "按语音键可再说一次", "listen")
            self._voice_finish(1400, ok=True)
        else:
            self._voice_show("没找到", reason or "音乐库里没有「%s」" % q,
                             "按任意键关闭", "error")
            self._voice_finish(2400, ok=False)

    def _voice_launch_cmd(self, cmd, tries=0, wd_retry=False):
        """替换正在跑的原生应用；旧进程退出需要几百毫秒，轮询等它让位。"""
        if tries == 0:
            # 先盖黑幕再收语音浮层：浮层是全屏黑幕之上的胶囊，收掉它时下面的
            # 幕布已经就位，屏幕只会由胶囊切成纯黑，不会露出桌面首页。
            # （以前先收浮层、再进 _launch_native 盖幕布，中间隔着收尸和
            # enter_playback_mode() 的 xrandr 阻塞，桌面会整屏闪出来。）
            if self.isVisible():
                self._show_curtain("语音启动")
            # 只收浮层，队列留着——「打开影视TV」后面紧跟的「播放中央一台」
            # 还要接着跑，不能被这一句顺手清掉
            self._voice_hide_ui()
            self._voice_tick.stop()
            self._voice_mode = "idle"
        if getattr(self, "_native_proc", None) is not None:
            if tries == 0:
                try:
                    self._native_proc.terminate()
                except Exception:
                    pass
            if tries < 14:
                QTimer.singleShot(
                    250, lambda: self._voice_launch_cmd(cmd, tries + 1, wd_retry))
                return
            # 极端情况：旧进程不响应 terminate，别把语音卡死在这里
            try:
                self._native_proc.kill()
            except Exception:
                pass
            self._native_proc = None
        self._launch_native({"cmd": cmd, "name": "语音启动", "wd_retry": wd_retry})
        self._voice_finish(1200)

    def _voice_media_key(self, action):
        name = self._voice_active_name or self._active_window_name()
        if not name or "fnos-tv-launcher" in name:
            self._voice_mode = "error"
            self._voice_show("现在没有在播放",
                             "先打开直播/影视/音乐，再说「暂停播放」。",
                             "按任意键关闭", "error")
            self._voice_finish(2400, ok=False)
            return
        # 直播的 OK（Return）就是 cycle pause；影视/音乐用媒体播放键，
        # 这样不会把当前 OSD/菜单状态打乱。
        key = "Return" if "fnos-tv-live" in name else "XF86AudioPlay"
        try:
            subprocess.run(["xdotool", "key", "--clearmodifiers", key],
                           timeout=3, capture_output=True)
            self._voice_mode = "done"
            self._voice_show("已暂停" if action == "pause" else "已继续",
                             "按语音键可再说一次", "提示 1 秒后消失", "listen")
            self._voice_finish(1000)
        except Exception as exc:
            self._voice_mode = "error"
            self._voice_show("控制失败", "%r" % (exc,), "按任意键关闭", "error")
            self._voice_finish(2200, ok=False)

    def _voice_insert(self, text):
        if self.web is None:
            return
        expr = "sp.set.call(a, cur + %s);" % json.dumps(text, ensure_ascii=False)
        self.web.page().runJavaScript(
            self._active_field_js(expr), 0, self._voice_insert_result)

    def _voice_insert_result(self, res):
        if str(res).strip() == "ok":
            return
        self._voice_mode = "error"
        self._voice_show("没有输入框",
                         "先让光标停在网页输入框里，再按语音键。",
                         "按任意键关闭", "error")
        self._voice_hide.start(2600)

    def _voice_tick_update(self):
        if self._voice_mode != "listening":
            return
        left = max(0, int(time.monotonic() - self._voice_started))
        if getattr(self, "_voice_wake", False):
            self._voice_show("我在听…", "唤醒成功，请说指令：打开音乐 / 播放某首歌 / 回首页",
                             "说完停 3 秒自动结束 · 已录 %d 秒" % left)
        else:
            self._voice_show("正在聆听…", "请说话，停顿后会自动结束 · 已录 %d 秒" % left)

    def _voice_proc_error(self, _err):
        if self._voice_proc is None:
            return
        self._voice_mode = "error"
        self._voice_tick.stop()
        self._voice_show("语音服务启动失败",
                         "请检查麦克风/音频服务，或重新打开桌面。",
                         "按任意键关闭", "error")
        self._voice_hide.start(3000)

    def _voice_finished(self, exit_code, _status):
        # finished 可能先于最后一次 readyReadStandardOutput 派发：voice_input
        # 识别完打印一行 text JSON 就退出时，先清 proc 会把最后这句丢掉，表现为
        # 唤醒后明明转写出了文字、桌面却静默回到待机。收尾前先把管道读空。
        if self._voice_proc is not None:
            self._voice_read_stdout()
        proc, self._voice_proc = self._voice_proc, None
        if proc is not None:
            proc.deleteLater()
        self._voice_tick.stop()
        if self._voice_mode in ("done", "error"):
            return
        self._voice_reset()

    def _voice_reset(self):
        self._speak_stop = True
        if getattr(self, "_speak_tick", None) is not None:
            self._speak_tick.stop()
        self._voice_mode = "idle"
        self._voice_watchdog_stop()
        self._voice_tick.stop()
        self._voice_exec.stop()
        self._voice_pending = None
        # 按键打断 = 全部作废，包括还没轮到的那些
        self._voice_queue = []
        if self._answer_card is not None:
            self._answer_card.hide()
        # 取消提问就把还在跑的 CLI 也停掉，不留孤儿进程占着登录态
        if self._voice_ai_proc is not None:
            self._voice_ai_timer.stop()
            proc, self._voice_ai_proc = self._voice_ai_proc, None
            self._voice_ai_buf = ""
            try:
                proc.kill()
                proc.waitForFinished(1200)
            except (RuntimeError, OSError):
                pass
            proc.deleteLater()
        self._voice_gap.stop()
        self._voice_busy = False
        # 按键打断时朗读 tick 已经被停掉，收尾分支跑不到：气泡和猫得在这里放开，
        # 否则气泡挂在猫头顶、猫一直停着（只有 bubble 模式会遇到，别处调用无害）。
        self._pet_rest()
        if self._voice_overlay is not None:
            self._voice_overlay.hide_overlay()
        if self.kbd_visible:
            self.kbd.setFocus()


class SessionLoginMixin:
    """启动 splash、服务器登录与相册 cookie 预登录。"""

    def _album_creds(self):
        try:
            with open(self.ALBUM_CRED_FILE, encoding="utf-8") as fh:
                data = json.load(fh)
            user = (data.get("username") or "").strip()
            pwd = data.get("password") or ""
            if user and pwd:
                return user, pwd
        except (OSError, ValueError):
            pass
        return None

    def _album_cookies_ready(self):
        """已经有 ost 就什么都不用做（CDP 读内存，秒级）。"""
        try:
            sys.path.insert(0, "/usr/local/bin/fnos-tv-album")
            import cdp_cookies
            ck = cdp_cookies.read_cookies(self.nas_host, timeout=5.0)
            if not getattr(self, "_cdp_dbg_done", False):
                self._cdp_dbg_done = True
                print("[tv] CDP 读 cookie host=%r -> %r" % (self.nas_host, (ck or "")[:24]),
                      flush=True)
            return ("ost=" in (ck or "")) or ("osrt=" in (ck or ""))
        except Exception as exc:
            print("[tv] CDP 读 cookie 异常：%r" % (exc,), flush=True)
            return False

    # ---- 开机静默登录：影视 / 音乐 / 相册共用同一份 NAS 会话
    def _splash(self, text):
        """全屏遮罩。登录在它下面进行，用户看不到 NAS 登录页。"""
        try:
            self._splash_lbl = getattr(self, "_splash_lbl", None)
            if self._splash_lbl is None:
                lbl = QLabel(self.central)
                lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                lbl.setStyleSheet(
                    "background:#141518;color:#e8e8ea;font-size:34px;letter-spacing:2px;")
                self._splash_lbl = lbl
            lbl = self._splash_lbl
            lbl.setText(text)
            lbl.setGeometry(self.central.rect())
            lbl.raise_()
            lbl.show()
        except Exception as exc:
            print("[tv] splash 失败：%r" % (exc,), flush=True)

    def _splash_hide(self):
        lbl = getattr(self, "_splash_lbl", None)
        if lbl is not None:
            try:
                lbl.hide()
            except RuntimeError:
                pass

    def _cached_cookie_header(self):
        try:
            with open(self.ALBUM_COOKIE_CACHE, encoding="utf-8") as fh:
                val = fh.read().strip()
            return val if ("ost=" in val or "osrt=" in val) else ""
        except OSError:
            return ""

    def _server_login(self):
        """用面板里的账号密码在服务端直接登录，返回 'ost=...'（纯 Python，约 0.1 秒）。

        这条路完全不需要浏览器登录页：电影/音乐/相册共用的就是这一个 cookie。
        """
        try:
            creds = self._album_creds()
            if not creds:
                return ""
            sys.path.insert(0, "/usr/local/bin/fnos-tv-album")
            import fnos_login
            ck = fnos_login.login(self.nas_url, creds[0], creds[1])
            if not ck:
                print("[tv] 服务端登录失败", flush=True)
                return ""
            try:
                path = self.ALBUM_COOKIE_CACHE
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(ck)
                os.chmod(path, 0o600)
            except OSError:
                pass
            print("[tv] 服务端登录成功（无需登录页）", flush=True)
            return ck
        except Exception as exc:
            print("[tv] 服务端登录异常：%r" % (exc,), flush=True)
            return ""

    def _ensure_app_cookies(self):
        """补齐影视/音乐各自的 token（Trim-MC-token / music-token）。

        这两个不是 NAS 的 ost，得分别调它们自己的登录接口；纯 HTTP，0.6 秒内
        两个都能拿到。拿到后统一写进 Chromium，打开应用就是已登录状态。
        """
        try:
            creds = self._album_creds()
            if not creds:
                return False
            sys.path.insert(0, "/usr/local/bin/fnos-tv-album")
            import cdp_cookies
            import fnos_login
            cookies = fnos_login.app_cookies(self.nas_url, creds[0], creds[1])
            if not cookies:
                return False
            header = "; ".join("%s=%s" % (k, v) for k, v in cookies.items())
            n = cdp_cookies.write_cookies(self.nas_host, header)
            print("[tv] 影视/音乐 token 已注入：%d 个" % n, flush=True)
            return n > 0
        except Exception as exc:
            print("[tv] 影视/音乐 token 注入失败：%r" % (exc,), flush=True)
            return False

    def _inject_cached_cookies(self):
        """开机把上次登录留下的 cookie 直接写回 Chromium。

        osrt 有效期约一年，所以绝大多数开机会走这条：影视/音乐/相册打开即已
        登录，完全没有登录页、没有等待。只有缓存失效时才退回页面登录。
        """
        try:
            if self._album_cookies_ready():
                return True
            header = self._cached_cookie_header()
            if not header:
                header = self._server_login()
            if not header:
                return False
            sys.path.insert(0, "/usr/local/bin/fnos-tv-album")
            import cdp_cookies
            n = cdp_cookies.write_cookies(self.nas_host, header)
            print("[tv] 从缓存注入 %d 个 cookie（免登录）" % n, flush=True)
            return n > 0 and self._album_cookies_ready()
        except Exception as exc:
            print("[tv] 注入缓存 cookie 失败：%r" % (exc,), flush=True)
            return False

    def _boot_login(self):
        """开机时用面板里的账号密码静默登录一次。

        为什么必须「可见但被遮住」：QtWebEngine 里没有 view（或 view 尺寸 0x0）
        的页面不会真正布局，NAS 的 Vue 登录页连表单都渲染不出来（实测 inputs=0）。
        所以这里把 web 视图铺满屏幕、上面盖一层遮罩，Chromium 正常渲染并提交，
        用户只看到一行「正在准备影视 / 音乐 / 相册…」。
        """
        # 关键：这里所有的 cookie 读写都要走 DevTools 协议，遇到 Chromium
        # 忙/端口未就绪时单次能卡好几秒。以前这些调用跑在 Qt 主线程里，
        # 开机头几分钟界面就会「按了没反应」（事件循环被网络 IO 堵住）。
        # 现在整体丢到后台线程，主线程只有 UI 操作。
        if getattr(self, "_boot_login_thread", None) is not None and                 self._boot_login_thread.is_alive():
            return
        self._boot_login_thread = threading.Thread(
            target=self._boot_login_worker, name="boot-login", daemon=True)
        self._boot_login_thread.start()

    def _boot_login_worker(self):
        """后台线程：尽力把会话和 app token 注入 Chromium，不碰 UI。"""
        ok = False
        for _ in range(40):
            try:
                if self._album_cookies_ready():
                    ok = True
                    break
                if self._inject_cached_cookies():
                    print("[tv] 开机已用 cookie 恢复会话（影视/音乐/相册免登录）",
                          flush=True)
                    ok = True
                    break
            except Exception:
                pass
            time.sleep(0.8)
        if ok:
            try:
                self._ensure_app_cookies()
            except Exception:
                pass
            return
        # 拿不到会话再退回浏览器登录（真正需要 UI，回主线程做）
        self._boot_login_failed.emit()

    def _boot_login_page_fallback(self):
        try:
            creds = self._album_creds()
            if not creds:
                print("[tv] 面板里没填相册账号密码，跳过开机登录", flush=True)
                return
            if self.web is None:
                return
            user, pwd = creds
            self._splash("正在登录…")
            self.stack.setCurrentWidget(self.web)
            self.web.resize(self.central.width(), self.central.height())
            self._boot_login_deadline = time.time() + 60
            self._boot_login_poll = QTimer(self)
            self._boot_login_poll.timeout.connect(self._boot_login_check)
            self._boot_login_poll.start(1200)
            base = self.nas_url.rstrip("/")
            # 审计 v2 F-09：绝不再把账号口令拼进 /login#tvu=…&tvp=…。
            # 这里只打开干净的登录页，口令由主进程用 runJavaScript 直接写进
            # 表单字段（不进 URL、不进浏览器历史）。这条只是服务端登录彻底
            # 失败后的兜底 UI。
            self.web.load(QUrl(base + "/login"))
            print("[tv] 开机静默登录：已打开登录页（表单由此处填充）", flush=True)
        except Exception as exc:
            print("[tv] 开机登录失败：%r" % (exc,), flush=True)
            self._splash_hide()
            try:
                self.stack.setCurrentWidget(self.home)
            except Exception:
                pass

    def _boot_login_fill(self):
        """自己动手把登录表单填好并点一次登录。

        注入的 tv_login_helper.js 只负责「看到两个可见输入框才填」，实测在
        开机场景下页面会连续重导航（SPA 路由），helper 有时错过窗口期就不再
        动手；这里由启动器每轮再推一次，幂等且不依赖 helper 的时机。
        """
        creds = self._album_creds()
        if not creds or self.web is None:
            return
        user, pwd = creds
        # raw 字面量：JS 里用了 /\s/ 正则，非 raw 会触发 invalid escape sequence
        js = r"""
        (function(){
          try {
            var u = %s, p = %s;
            function setVal(el, v) {
              var proto = el.tagName === 'TEXTAREA'
                ? window.HTMLTextAreaElement.prototype
                : window.HTMLInputElement.prototype;
              var d = Object.getOwnPropertyDescriptor(proto, 'value');
              d.set.call(el, v);
              el.dispatchEvent(new Event('input', {bubbles:true}));
              el.dispatchEvent(new Event('change', {bubbles:true}));
            }
            var pwdEl = document.querySelector('input[type=password]');
            if (!pwdEl) return 'no-form';
            var userEl = document.querySelector('input[type=text],input[type=email]');
            if (!userEl) return 'no-user';
            if (userEl.value !== u) setVal(userEl, u);
            if (pwdEl.value !== p) setVal(pwdEl, p);
            var box = document.querySelector('input[type=checkbox]');
            if (box && !box.checked) box.click();
            var btns = [].slice.call(document.querySelectorAll('button'));
            var btn = btns.filter(function(b){
              return (b.textContent||'').replace(/\s/g,'') === '登录';})[0];
            if (!btn) return 'no-btn';
            if (btn.disabled) return 'btn-disabled';
            btn.click();
            return 'clicked';
          } catch (e) { return 'err:' + e; }
        })()
        """ % (json.dumps(user), json.dumps(pwd))
        try:
            self.web.page().runJavaScript(
                js, 0, lambda res: print("[tv] 开机登录填表：%s" % (res,), flush=True))
        except RuntimeError:
            pass

    def _boot_login_check(self):
        try:
            # 页面地址里不再带 tvu/tvp（见 F-09），注入的 tv_login_helper 不会
            # 主动填表，所以这里每轮自己推一次（幂等，已填过就只点登录）。
            if not self._album_cookies_ready():
                self._boot_login_fill()
            if self._album_cookies_ready():
                self._boot_login_poll.stop()
                self._splash_hide()
                self.stack.setCurrentWidget(self.home)
                self._restore_home_focus()
                print("[tv] 开机静默登录完成（影视/音乐/相册都不用再登录）", flush=True)
                self._album_notify_backend()
                return
            if time.time() > self._boot_login_deadline:
                self._boot_login_poll.stop()
                self._splash_hide()
                self.stack.setCurrentWidget(self.home)
                print("[tv] 开机静默登录超时（60s），各应用按需自行登录", flush=True)
        except Exception as exc:
            print("[tv] 开机登录轮询异常：%r" % (exc,), flush=True)

    def _album_prelogin(self):
        try:
            if self._album_cookies_ready():
                print("[tv] 相册 cookie 已在，跳过登录", flush=True)
                return
            creds = self._album_creds()
            if not creds:
                print("[tv] 没有相册账号密码，跳过免登录（用户首次进相册时手动登录）",
                      flush=True)
                return
            user, pwd = creds
            base = self.nas_url.rstrip("/")
            url = QUrl(base + "/login")
            # 必须用 TVWebPage：fnOS 网关是自签证书，普通 QWebEnginePage 会
            # 直接拒绝加载（表现为 loadFinished 永远不来），登录页根本打不开。
            # 不新建隐藏页面：QtWebEngine 里无 view 的 page 不渲染 SPA（实测
            # 表单永远不出现），屏幕外的 view 也不可靠。直接复用**已经在栈里
            # 的 web 视图**，但把栈保持停在主页——用户看到的是桌面，Chromium
            # 在后台把 NAS 登录页正常渲染、正常提交，登录一完成 cookie 就有了。
            if self.web is None:
                return
            page = self.web.page()
            # 视图没进过栈时尺寸可能是 0x0，SPA 会渲染不出来（实测 inputs=0）
            self.web.resize(self.width() or 1920, self.height() or 1080)
            self._album_prelogin_active = True
            page._tv_user = user
            page._tv_pwd = pwd
            try:
                page.loadFinished.disconnect()
            except TypeError:
                pass
            page.loadFinished.connect(
                lambda ok, w=self, pg=page: w._album_fill_login(pg, ok))
            page.load(url)
            self._album_login_page = page     # 持有引用，避免被回收
            self._album_login_deadline = time.time() + 45
            self._album_fill_tries = 0
            self._album_diag_done = False
            self._album_poll = QTimer(self)
            self._album_poll.timeout.connect(self._album_check_cookies)
            self._album_poll.start(700)
            print("[tv] 相册免登录：隐藏页面开始登录", flush=True)
        except Exception as exc:
            print("[tv] 相册免登录启动失败：%r" % (exc,), flush=True)

    def _album_fill_login(self, page, ok):
        if not ok:
            return
        # raw 字面量：JS 里用了 /登\s*录/ 正则，非 raw 会触发 invalid escape sequence
        js = r"""
        (function(){
          var u = %s, p = %s;
          function setVal(el, v) {
            var setter = Object.getOwnPropertyDescriptor(
                el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype
                                          : HTMLInputElement.prototype, 'value').set;
            setter.call(el, v);
            el.dispatchEvent(new Event('input', {bubbles: true}));
            el.dispatchEvent(new Event('change', {bubbles: true}));
          }
          var pwd = document.querySelector('input[type=password]');
          var user = document.querySelector('input[type=text],input[type=email],input:not([type])');
          if (!user || !pwd) return false;
          setVal(user, u);
          setVal(pwd, p);
          var box = document.querySelector('input[type=checkbox]');
          if (box && !box.checked) box.click();
          var btn = document.querySelector('button[type=submit]')
                 || Array.from(document.querySelectorAll('button'))
                      .filter(function(b){return /登\s*录|login|sign\s*in/i.test(b.textContent||'');})[0];
          if (btn) { btn.click(); return true; }
          var form = pwd.closest('form');
          if (form) { form.submit(); return true; }
          return false;
        })()
        """ % (json.dumps(page._tv_user), json.dumps(page._tv_pwd))
        page.runJavaScript(
            js, 0,
            lambda res: print("[tv] 免登录填充：%s" % (res,), flush=True))
        if not getattr(self, "_album_diag_done", False):
            self._album_diag_done = True
            page.runJavaScript(
                "(function(){return JSON.stringify({ready:document.readyState,"
                "title:document.title,inputs:document.querySelectorAll('input').length,"
                "btns:document.querySelectorAll('button').length,href:location.href,"
                "body:(document.body&&document.body.innerHTML.length)||0,"
                "text:((document.body&&document.body.innerText)||'').slice(0,120),"
                "vw:window.innerWidth,vh:window.innerHeight});})()",
                0, lambda res: print("[tv] 免登录页面诊断：%s" % (res,), flush=True))

    def _album_check_cookies(self):
        try:
            if self._album_cookies_ready():
                self._album_poll.stop()
                self._album_prelogin_active = False
                self._album_reset_web()
                print("[tv] 相册免登录完成（已拿到 ost）", flush=True)
                self._album_notify_backend()
                return
            # 登录页是 Vite 单页应用：loadFinished 时表单还没渲染，所以这里
            # 每隔一轮再填一次，直到点下去或超时。
            page = getattr(self, "_album_login_page", None)
            if page is not None and getattr(self, "_album_fill_tries", 0) < 12:
                self._album_fill_tries = getattr(self, "_album_fill_tries", 0) + 1
                self._album_fill_login(page, True)
            if time.time() > self._album_login_deadline:
                self._album_poll.stop()
                self._album_close_login_view()
                print("[tv] 相册免登录超时（45s），留给用户手动登录", flush=True)
        except Exception as exc:
            print("[tv] 免登录轮询异常：%r" % (exc,), flush=True)

    def _album_reset_web(self):
        """登录预热结束后把 web 视图清空并回到主页，避免残留登录页。"""
        try:
            if self.web is not None and self.stack.currentWidget() is not self.web:
                self.web.load(QUrl("about:blank"))
        except RuntimeError:
            pass

    def _album_close_login_view(self):
        view = getattr(self, "_album_login_view", None)
        if view is not None:
            try:
                view.hide()
                view.deleteLater()
            except RuntimeError:
                pass
            self._album_login_view = None
        self._album_login_page = None

    def _album_notify_backend(self):
        """让相册后端立刻刷新一次 cookie 缓存。"""
        try:
            req = urllib.request.Request(
                "http://127.0.0.1:%d/api/refresh_cookies" % C_PORTS.ALBUM, data=b"{}",
                headers={"Content-Type": "application/json"}, method="POST")
            urllib.request.urlopen(req, timeout=5).read()
        except Exception:
            pass


class RepaintConfMixin:
    """配置监听与页面重绘/重建。"""

    def _conf_stamp(self):
        """所有**可读**候选配置文件的 (path, mtime_ns, size)。

        不能只 stat TV_CONF：这个路径是 /usr/local/apps/@appconf 的软链、
        权限 700，桌面用户 stat 会直接 PermissionError，热更新就永远不触发
        （真机 2026-11-15：面板改了首页，电视一直不生效；实际生效的是可读的
        mirror 文件 /usr/local/share/fnos-tv/tv_apps.json）。
        """
        out = []
        paths = [TV_CONF] + list(TV_CONF_CANDIDATES)
        # 插件注册表也要看：面板装/升级/停用插件只改 plugins.json，不看这个
        # 文件的话，装完新版本桌面还在跑旧进程（2.6.3 真机踩到）。
        if plugin_registry is not None:
            paths.append(getattr(plugin_registry, "REGISTRY", ""))
        for p in paths:
            if not p:
                continue
            try:
                st = os.stat(p)
            except OSError:
                continue
            out.append((p, st.st_mtime_ns, st.st_size))
        return tuple(out) or None

    def _watch_conf(self):
        """面板改了应用清单就热更新首页 / 全部应用页，不用重启桌面。"""
        stamp = self._conf_stamp()
        if stamp is None or stamp == getattr(self, "_conf_mtime", None):
            return
        self._conf_mtime = stamp
        # 暗屏期间**不重建**首页：重建的每一次绘制都落在已经关掉的 CRTC/位图上，
        # 醒屏只是把那张位图重新点亮，于是屏幕上是两三代桌面叠在一起。
        # 真机 2026-12-12：装插件那阵子连着重启 13 次首页（17:33），19:55 才有人
        # 按遥控器，醒来满屏重叠。攒着，醒屏时一次性建好并整窗重绘。
        if screen_blanked_now():
            self._conf_pending = True
            print("[tv] 屏幕关着，应用清单变更先攒着（醒屏后一次性重建）", flush=True)
            return
        try:
            self._apply_conf_live()
            print("[tv] 应用清单已更新（首页/全部应用已刷新）", flush=True)
        except Exception as exc:
            print("[tv] 应用清单热更新失败：%r" % (exc,), flush=True)

    def _blank_page_widget(self):
        """一张只有主页背景的空页，专门用于「强制重排重绘」的页面翻转。

        为什么需要：真机上定时器里就地改控件不会重绘（旧帧一直留在屏上），
        必须切一下页面才会触发重排——但原来切的是「全部应用」页，用户就会
        看到应用列表闪一下。改成切这张与主页背景完全一致的空页，肉眼看不出。
        """
        page = getattr(self, "_blank_page", None)
        if page is not None:
            return page
        page = QWidget()
        bg_path = os.path.join(TV_ASSETS, "bg.jpg")
        pix = QPixmap(bg_path) if os.path.exists(bg_path) else QPixmap()

        def paint_bg(event, w=page, pm=pix):
            painter = QPainter(w)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.fillRect(w.rect(), QColor("#141518"))
            if not pm.isNull():
                draw_w = w.width()
                draw_h = int(draw_w * 9 / 16)
                painter.drawPixmap(0, (w.height() - draw_h) // 2, draw_w, draw_h, pm)

        page.paintEvent = paint_bg
        self.stack.addWidget(page)
        self._blank_page = page
        return page

    def _repaint_flip(self):
        """切到背景空页再切回主页：强制整窗重绘，且不露出列表页。"""
        if self.stack.currentWidget() is not self.home:
            return
        blank = self._blank_page_widget()
        self.stack.setCurrentWidget(blank)
        self.stack.setCurrentWidget(self.home)

    def _force_full_repaint(self, why=""):
        """整窗硬重绘：先把旧一帧彻底擦掉，再让宠物作废它烤好的底盘。

        为什么需要单独一个入口：磁贴是半透明卡片、壁纸是页面自己画的，Qt 只按
        脏矩形重绘时，新一帧没覆盖到的地方会留着**上一代**像素。首页重建、分辨率
        变化、息屏唤醒都踩过这个坑（真机 2026-12-12：醒来屏幕上两三代桌面叠着，
        老一帧的天气卡停在新卡左边，文字还剩半截）。
        """
        try:
            self._repaint_flip()          # 切页能逼 QStackedWidget 重画整块 backing store
        except (AttributeError, RuntimeError):
            pass
        try:
            self.update()
            self.repaint()
        except (AttributeError, RuntimeError):
            pass
        pet = getattr(self, "_pet", None)
        if pet is not None:
            try:
                pet.invalidate_bg()       # 底盘烤的是旧那一帧，跟着作废
            except (AttributeError, RuntimeError):
                pass
        if why:
            print("[tv] 整窗重绘（%s）" % why, flush=True)

    def _swap_home(self, conf, nas_url):
        """重建主页控件并原子切换（不经过「全部应用」页）。

        关键顺序：**先建新页、切过去，再删旧页**。反过来写（先 remove 当前页）
        时 QStackedWidget 会把栈里下一个页面临时顶上来——也就是「全部应用」，
        现象就是退出应用/改分辨率时先闪一下应用列表再回主页。
        """
        old_home = getattr(self, "home", None)
        self._build_home(conf, nas_url)       # 内部会设置 self.home 并 addWidget
        self.stack.setCurrentWidget(self.home)
        if old_home is not None and old_home is not self.home:
            self.stack.removeWidget(old_home)
            old_home.deleteLater()
        self._restore_home_focus()
        # 新页是新的控件，但窗口里那块 backing store 还是旧的：不整窗重绘的话，
        # 新页没画到的位置就留着上一代磁贴（半透明卡片下最明显）。
        self._force_full_repaint("首页重建")

    def _rebuild_home(self):
        """分辨率热切换后按新尺寸重建主页（背景 cover、图标自适应）。"""
        try:
            if self.stack.currentWidget() is not self.home:
                return
            self._swap_home(self._home_conf, self._home_nas)
            print("[tv] home rebuilt for new resolution "
                  f"{self.width()}x{self.height()}", flush=True)
        except Exception as e:
            print("[tv] rebuild home failed:", repr(e), flush=True)

    def _rebuild_pages_for_new_size(self):
        """屏幕尺寸变了：首页与列表页都按新比例重建。"""
        self._rebuild_home()
        try:
            if not hasattr(self, "_home_conf") or getattr(self, "listpage", None) is None:
                return
            old = self.listpage
            self._build_listpage(self._home_conf)
            if old is not None and old is not self.listpage:
                self.stack.removeWidget(old)
                old.deleteLater()
        except Exception as e:
            print("[tv] rebuild listpage failed:", repr(e), flush=True)

    def _dump_metrics(self):
        """诊断口（FNOS_TV_DUMP_METRICS=1）：打印布局比例，便于核对不等比。"""
        try:
            g = self._kiosk_geometry()
            scr = QApplication.primaryScreen()
            w = float(g.width()) or 1.0
            h = float(g.height()) or 1.0
            print("[tv-metrics] win=%dx%d screen=%dx%d dpr=%.2f"
                  % (self.width(), self.height(), g.width(), g.height(),
                     scr.devicePixelRatio()), flush=True)
            m = home_metrics(g.width(), g.height())
            print("[tv-metrics] tile_w=%.6f tile_h=%.6f icon=%.6f gap=%.6f "
                  "row_total=%.6f row_top=%.6f"
                  % (m["tile_w"] / w, m["tile_h"] / w, m["unit"] / w,
                     m["gap"] / w, m["row_w"] / w, m["row_top"] / h), flush=True)
            for i, b in enumerate(getattr(self, "tile_btns", [])):
                geo = b.geometry()
                try:
                    sz = b.iconSize()
                    actual = b.icon().actualSize(sz)
                    avail = b.icon().availableSizes()
                    fpx = b.font().pixelSize()
                except Exception:
                    sz = actual = None
                    avail = []
                    fpx = -1
                print("[tv-metrics] btn%d w=%.6f h=%.6f iconSize=%s "
                      "actualIcon=%s avail=%s fontPx=%s dpr=%.2f"
                      % (i, geo.width() / w, geo.height() / w,
                         (sz.width(), sz.height()) if sz else None,
                         (actual.width(), actual.height()) if actual else None,
                         [(a.width(), a.height()) for a in avail][:4],
                         fpx, b.devicePixelRatioF()), flush=True)
        except Exception as e:
            print("[tv-metrics] dump failed:", repr(e), flush=True)


class MainWindow(HomeMixin, InputMixin, NativeAppMixin, ScreenVolumeMixin,
                 WebRuntimeMixin, VoiceControlMixin, SessionLoginMixin,
                 RepaintConfMixin, QMainWindow):
    # 后台线程（boot-login）不能直接操作 Qt 对象，也不能依赖 QTimer：
    # 该线程没有事件循环，QTimer.singleShot 的零延时回调永远不会被派发，
    # 结果就是「开机拿不到会话时登录页也弹不出来」。用信号排队回主线程执行。
    _boot_login_failed = pyqtSignal()

    # 插件事件从宿主线程来（每个插件一个线程），那些线程同样没有事件循环：
    # 用 QTimer.singleShot(0, ...) 排队，回调永远不会被派发。症状是
    # 「宠物拿不到帧」「toast/speak/open 静默失效」，日志里却一切正常。
    _plugin_evt = pyqtSignal(str, str, object)

    def __init__(self, conf, nas_url):
        super().__init__()
        self.nas_url = nas_url
        self._boot_login_failed.connect(self._boot_login_page_fallback)
        self._plugin_evt.connect(self._plugin_event_ui)
        # 相册凭据/cookie 缓存跟随当前会话用户，而不是写死 tvuser
        _tv_home = _tv_session_home()
        self.ALBUM_CRED_FILE = os.path.join(
            _tv_home, ".cache", "fnos-tv-album", "credentials.json")
        self.ALBUM_COOKIE_CACHE = os.path.join(
            _tv_home, ".cache", "fnos-tv-album", "cookies.txt")
        self.nas_host = _nas_host(nas_url)
        self.kbd_visible = False
        self.counters = {}
        # 桌面宠物：一只（同一时刻只放一只），挂在首页上当子控件
        self._pet = None
        self._pet_id = ""
        self._pet_pos = (0.82, 0.86)
        self._pet_def = None
        self._pet_bubble_w = None   # 宠物头顶的 AI 气泡（首页子控件，懒建）
        self.last_action = ""
        self._init_shell(conf, nas_url)
        self._init_web_engine()
        self._init_overlays()
        self._init_voice_and_ctl()
        self._init_input_state()
        self._init_app_hooks_and_timers()

    def _init_shell(self, conf, nas_url):
        """中央布局 + 首页/全部应用页（后续各初始化阶段都依赖它们）。"""
        # kiosk 去边框由窗口管理器规则完成（panel 生成的 fnos-tv-openbox-rc.xml
        # 对 class=fnos-tv-launcher 设 <decor>no</decor>）。
        # **不要**用 FramelessWindowHint：xcb 下它会把窗口标成
        # _KDE_NET_WM_WINDOW_TYPE_OVERRIDE，openbox 当作「不受管理的置顶窗口」，
        # mpv 的 --ontop 叠层（A 级 shim 的渲染层）就永远被压在下面。

        # 中央容器：stack 在布局里，键盘作为覆盖层。键盘弹出时把 stack 压到
        # 45% 高度（布局负责重排），而不是给 web 设 geometry（布局会覆盖掉）。
        central = QWidget()
        lay = QVBoxLayout(central)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.stack = QStackedWidget()
        lay.addWidget(self.stack)
        self.central = central
        self.setCentralWidget(central)

        self._build_home(conf, nas_url)
        self._build_listpage(conf)

    def _init_web_engine(self):
        """WebEngine profile、原生播放/嗅探、幕布、cookie 桥与页面视图。"""
        # ---- 应用页：WebEngine 全屏 ----
        self.profile = QWebEngineProfile("fnos-tv", self)
        # 原生播放接管（H.265 等浏览器解不了的编码交给 mpv 硬解）
        self._native = native_player.NativePlayer(self)
        # 网络层媒体地址嗅探（JS 抓不到的 m3u8 由它兜底）
        self._sniffer = native_player.MediaSniffer(self)
        self._native.sniffer = self._sniffer
        self._native_hint = ElevatedOsd(self, font_px=28, pad="14px 34px")
        self._native_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._native_hint.setStyleSheet(
            "QLabel{background:rgba(0,0,0,175);color:#fff;font-size:26px;"
            "border-radius:14px;padding:22px 40px;}")
        self._native_hint.hide()
        self._native_hint_timer = QTimer(self)
        self._native_hint_timer.setSingleShot(True)
        self._native_hint_timer.timeout.connect(self._native_hint.hide)
        # 兜底：键盘只应存在于应用页。每 2 秒核对一次，页面切走后残留的浮层
        # 键盘会被强制收掉（真实 bug：回到首页键盘还在且关不掉）。
        self._kbd_guard = QTimer(self)
        self._kbd_guard.setInterval(2000)
        self._kbd_guard.timeout.connect(self._kbd_guard_tick)
        self._kbd_guard.start()
        self._native_scan = QTimer(self)
        self._native_scan.setInterval(1500)
        self._native_scan.timeout.connect(self._scan_broken_video)
        # ---- 切原生应用时的"幕布" ----
        # 以前拉起应用是先 self.hide() 再 start()，应用建窗要 1~2 秒，这段时间
        # 屏幕上只剩 X 根窗口的灰织纹；退出时旧窗口已销毁、启动器还没 show，
        # 又是同一片灰。现在盖一层黑幕，等子进程真的建出窗口再收起幕布。
        self._curtain = QWidget(self)
        self._curtain.setAutoFillBackground(True)
        _pal = self._curtain.palette()
        _pal.setColor(self._curtain.backgroundRole(), QColor("#000000"))
        self._curtain.setPalette(_pal)
        _clay = QVBoxLayout(self._curtain)
        _clay.setContentsMargins(0, 0, 0, 0)
        self._curtain_label = QLabel("")
        self._curtain_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._curtain_label.setStyleSheet(
            "color:#9aa4ad;font-size:26px;background:transparent;")
        _clay.addWidget(self._curtain_label)
        self._curtain.hide()
        self._curtain_ticks = 0
        self._curtain_timer = QTimer(self)
        self._curtain_timer.setInterval(120)
        self._curtain_timer.timeout.connect(self._curtain_tick)
        # 兜底：窗口被藏起来但没有任何原生应用在跑（应用秒退、子进程没起来），
        # 以前会一直停在一片没有 UI 的桌面上，遥控器按什么都没反应。
        self._vis_guard = QTimer(self)
        self._vis_guard.setInterval(2000)
        self._vis_guard.timeout.connect(self._vis_guard_tick)
        self._vis_guard.start()
        try:
            self.profile.installUrlSchemeHandler(
                native_player.SCHEME, native_player.SchemeHandler(self._native))
        except Exception as _exc:
            print("[tv] 安装原生播放协议处理器失败：%r" % (_exc,), flush=True)
        self._setup_cookie_mirror()
        # 相册免登录预热：拿面板里存的账号密码，在**隐藏页面**里完成 NAS 登录，
        # 登录一完成就用 CDP 读出 ost/osrt（不等 Chromium 落盘）。
        # 用户打开相册时后端已经有 cookie，一进去就是照片，没有登录页、没有等待。
        # 开机静默登录：影视/音乐/相册共用同一套 NAS 会话，开机先把 cookie
        # 拿好，之后这三个应用都不会再弹登录页。
        # 等 Chromium 内核真正起来再登录：实测开机 1 秒就导航时，登录页要
        # 30 多秒才渲染出表单（helper 直接放弃）；等 8 秒后再进通常 2~3 秒完成。
        QTimer.singleShot(8000, self._boot_login)
        self.profile.scripts().insert(make_open_interceptor())
        # 原生播放 hook 必须在文档创建阶段注入：视频 autoplay 的「编码不支持」
        # 错误常常早于 loadFinished，晚注入就会漏掉（实测时好时坏）。
        try:
            self.profile.scripts().insert(native_player.make_hook_script())
            # A 级 shim：直链视频交给 mpv 叠层渲染，页面 UI/按键/焦点全保留
            self.profile.scripts().insert(native_player.make_shim_script())
            # 网络层嗅探：播放器从接口/worker 拉流时 JS hook 抓不到，用请求拦截器兜底
            try:
                self._interceptor = native_player.make_interceptor(self._sniffer, self)
                self.profile.setUrlRequestInterceptor(self._interceptor)
            except (AttributeError, RuntimeError) as exc:
                print("[tv] 媒体嗅探拦截器安装失败：%r" % (exc,), flush=True)
        except Exception as _exc:
            print("[tv] 注入原生播放 hook 脚本失败：%r" % (_exc,), flush=True)
        # Cookie/存储持久化到用户目录：登录一次，以后开机直接进。
        self.profile.setPersistentStoragePath(
            os.path.expanduser("~/.local/share/fnos-tv/profile"))
        self.profile.setHttpCacheType(QWebEngineProfile.HttpCacheType.DiskHttpCache)
        try:  # 6.4 有该枚举；缺了也不影响（默认即持久）
            self.profile.setPersistentCookiesPolicy(
                QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies)
        except (AttributeError, TypeError):
            pass
        # 审计 v2 F-14：CDP 端口默认不开了，后端（相册/原生播放）改用这个
        # unix socket 桥读写浏览器会话。socket 0600 只认本账号，别的账号连不上。
        try:
            self.cookie_bridge = TvCookieBridge(
                self.profile,
                os.path.expanduser("~/.local/state/fnos-tv/cookie.sock"),
                read_fn=self._cookie_mirror_snapshot)
            if not self.cookie_bridge.start():
                print("[tv] cookie 桥未启动：后端会退回自己服务端登录（不影响页面）",
                      flush=True)
            # 本进程自己读写 cookie 走直连（同一个进程里绕 socket 会卡主线程）。
            # 注意 cdp_cookies.py 装在 APPDEST/server（以及相册服务副本目录），
            # 不在 /usr/local/bin 里，必须先补路径，否则这里 import 会失败，
            # 之后每次读都要绕 socket —— 而主线程读就会自己等自己（实测 2.5.4
            # 真机日志：cookie 直连注册失败 / No module named 'cdp_cookies'）。
            try:
                for _p in ("/usr/local/bin/fnos-tv-album",
                           os.path.dirname(os.path.abspath(__file__))):
                    if os.path.isdir(_p) and _p not in sys.path:
                        sys.path.insert(0, _p)
                import cdp_cookies as _cdp
                _cdp.set_local_provider(self.cookie_bridge.read_now,
                                        self.cookie_bridge.write_now)
            except Exception as _exc:
                print("[tv] cookie 直连注册失败：%r" % (_exc,), flush=True)
        except Exception as _exc:
            print("[tv] cookie 桥初始化异常：%r" % (_exc,), flush=True)
        st = self.profile.settings()
        st.setAttribute(QWebEngineSettings.WebAttribute.PlaybackRequiresUserGesture, False)

        self.page = TVWebPage(self.profile, self, trusted_hosts=(self.nas_host,))
        self.web = QWebEngineView(self)
        # 真机踩坑：只 new 了 page 从未 setPage，网页用的其实是默认 profile，
        # Cookie 落不到 ~/.local/share/fnos-tv；同时视图也从未被 addWidget 进
        # stack，open_app 的 setCurrentWidget 是空操作（Qt 直接警告
        # "widget ... not contained in stack"），表现为「按 OK 什么都不发生」。
        self.web.setPage(self.page)
        self.stack.addWidget(self.web)
        self.loading = False
        # 4K 屏必须在这里就设一次：`_app_focus` 要等首个 loadFinished，
        # 在那之前页面已经按 1:1 渲染过一屏，会先闪一下小字。
        self._apply_ui_zoom()
        # 审计 #1：网页焦点元素标签的实时采样。OK 唤虚拟键盘、上下键切表单
        # 字段都要知道 document.activeElement 是不是输入框；StateProbe 只在
        # 测试模式存在，生产环境用它自己的轻量定时器。
        #
        # 间隔从 2s 收到 250ms：这两个判据都是**按键当拍**要用的同步信号，2s
        # 的滞后意味着「焦点刚进输入框就按 Down」会被当成普通网页放行给浏览器
        # （光标移到行尾，焦点不动）。脚本只回一个标签名字符串，4 次/秒的开销
        # 在电视盒子上可忽略。
        self.web_active_tag = ""
        self._active_tag_timer = QTimer(self)
        self._active_tag_timer.setInterval(250)
        self._active_tag_timer.timeout.connect(self._sample_active_tag)
        self._active_tag_timer.start()

    def _init_overlays(self):
        """退出确认、音量 OSD 与静音角标。"""
        self._last_activity_at = time.monotonic()
        # 「双击返回退出应用」状态机
        self.exit_confirming = False
        self.exit_hint = ElevatedOsd(self, font_px=30, pad="24px 48px")
        self._exit_confirm_t0 = 0.0
        # 审计 #3：提示条 2 秒自动取消。此前没有任何隐藏机制，
        # 用户按一次返回后不动，提示条会永久挂在屏幕中央。
        self._exit_confirm_timer = QTimer(self)
        self._exit_confirm_timer.setSingleShot(True)
        self._exit_confirm_timer.timeout.connect(self._exit_confirm_cancel)
        self.exit_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.exit_hint.setStyleSheet(
            "QLabel{background:rgba(0,0,0,170);color:#fff;font-size:28px;"
            "border-radius:14px;padding:30px 56px;}")
        self.exit_hint.hide()
        self.exit_hint.setGeometry(self.central.rect())

        # 音量 OSD 提示：按音量加减键时屏幕中央显示当前音量，2秒后自动消失。
        # 2.7.202：改用全应用统一的 VolumeCard（圆角卡片+橙色进度条，居中），
        # 与音乐TV/直播/影视TV 同一实现；旧包回退 ElevatedOsd。
        if _VolumeCard is not None:
            self._volume_osd = _VolumeCard(None, top_level=True)
        else:
            self._volume_osd = ElevatedOsd(self, font_px=36)
            self._volume_osd.flash = lambda text, ms=2000, pct=None, muted=False, **kw: ElevatedOsd.flash(self._volume_osd, text, ms)
        self._volume_osd_timer = QTimer(self)
        self._volume_osd_timer.setSingleShot(True)
        self._volume_osd_timer.timeout.connect(self._volume_osd.hide)
        # 静音常驻角标：状态提示，不随 flash 消失
        self._mute_badge = MuteBadge(self)
        # 每 2 秒对一次系统真实状态：语音指令、别的程序、面板都可能改静音，
        # 角标不能只认遥控器那一次按键。唤醒流程的自动静音由 follow 自己跳过。
        self._mute_badge_timer = QTimer(self)
        self._mute_badge_timer.setInterval(2000)
        self._mute_badge_timer.timeout.connect(self._mute_badge.follow)
        self._mute_badge_timer.start()

    def _init_voice_and_ctl(self):
        """语音/朗读/AI 状态，唤醒与识别服务，以及手机遥控控制口。"""
        # 语音输入：浮层 + 独立后台进程（录音/识别都不能占 UI 线程）
        self._voice_overlay = None
        self._voice_proc = None
        self._voice_mode = "idle"      # idle / listening / thinking / done / error / answer
        # AI 回答改成朗读：文字只用来当浮层字幕，不再弹整屏答案页。
        # 状态用普通属性，读它的只有同进程线程和定时器，够用了。
        self._speak_stop = False
        self._speak_pieces = []
        self._speak_idx = 0
        self._speak_done = True
        self._speak_tick = QTimer(self)
        self._speak_tick.setInterval(240)
        self._speak_tick.timeout.connect(self._speak_tick_timeout)
        # 语音问答：回答页 + 一个独立的 QProcess（大模型一次要好几秒）
        self._answer_card = None
        self._voice_ai_proc = None
        self._voice_ai_buf = ""
        self._voice_ai_timer = QTimer(self)
        self._voice_ai_timer.setSingleShot(True)
        self._voice_ai_timer.timeout.connect(self._voice_ai_timeout)
        self._voice_buffer = ""
        self._voice_started = 0.0
        self._voice_last_level = 0.0
        self._voice_purpose = "command"   # command | dictate
        self._voice_active_name = ""
        self._voice_tick = QTimer(self)
        self._voice_tick.setInterval(500)
        self._voice_tick.timeout.connect(self._voice_tick_update)
        self._voice_hide = QTimer(self)
        self._voice_hide.setSingleShot(True)
        self._voice_hide.timeout.connect(self._voice_reset)
        self._voice_pending = None
        self._voice_exec = QTimer(self)
        self._voice_exec.setSingleShot(True)
        self._voice_exec.timeout.connect(self._voice_run_pending)
        # 语音兜底：手机那条路（voice_begin / voice_end）背后没有本机进程可等，
        # 手机识别失败、传不上来或者中途断连时，TV 就一直停在「识别中…」，
        # 除了重启桌面没有别的出路。给 listening / thinking 各加一个到点收尾。
        self._voice_watchdog = QTimer(self)
        self._voice_watchdog.setSingleShot(True)
        self._voice_watchdog.timeout.connect(self._voice_watchdog_fire)
        self._voice_watchdog_expect = ""
        # 连着说好几句时不能并发执行：原先 `_voice_pending` 只有一个槽，
        # 后一句直接把前一句盖掉，实测「音量调到四十五」被后面的切集吞了。
        # 改成队列：执行期间新来的排后面，执行完再取下一条。
        self._voice_queue = []
        self._voice_busy = False
        self._voice_gap = QTimer(self)
        self._voice_gap.setSingleShot(True)
        self._voice_gap.timeout.connect(self._voice_pump)
        # 原生应用（直播/影视）里按 F8 时，通过这个本地 socket 把语音请求
        # 送回常驻的启动器：录音/识别/分发只有一套实现。
        self._voice_server = QLocalServer(self)
        try:
            QLocalServer.removeServer(VOICE_TRIGGER_SOCKET)
            self._voice_server.newConnection.connect(self._voice_ipc)
            if self._voice_server.listen(VOICE_TRIGGER_SOCKET):
                os.chmod(VOICE_TRIGGER_SOCKET, 0o600)
            else:
                print("[tv] 语音触发 socket 监听失败：%s"
                      % self._voice_server.errorString(), flush=True)
        except Exception as exc:
            print("[tv] 语音触发 socket 初始化失败：%r" % (exc,), flush=True)
        # 语音的两个常驻服务（唤醒词 / 常驻识别）现在是 systemd 用户单元：
        #   fntv-voice@wake  —— 唤醒监听，独立麦克风与独立识别器
        #   fntv-voice@asr   —— 模型常驻，语音键不再等加载
        # 崩溃重启、连续失败熔断、单实例都在单元里（Restart=on-failure +
        # StartLimitBurst），启动器只发 start，不再自己守 QProcess 和退避定时器。
        self._voice_units_ok = self._voice_units_ready()
        self._voice_launch_note = None
        self._wake_launch()

        # 常驻识别服务：桌面起来就预热模型。语音键按下时它已经在监听，
        # 识别只付解码的钱，不再每次重载模型。
        self._asr_launch()

        # 手机遥控器控制口：req 一行 JSON，回一行 JSON。
        self._ctl_server = QLocalServer(self)
        try:
            QLocalServer.removeServer(CTL_SOCKET)
            self._ctl_server.newConnection.connect(self._ctl_ipc)
            if self._ctl_server.listen(CTL_SOCKET):
                os.chmod("/tmp/" + CTL_SOCKET, 0o600)
            else:
                print("[tv] 控制 socket 监听失败：%s"
                      % self._ctl_server.errorString(), flush=True)
        except Exception as exc:
            print("[tv] 控制 socket 初始化失败：%r" % (exc,), flush=True)

    def _init_input_state(self):
        """长按/自动重复/输入交接窗口所需的按键状态。"""
        # 方向键长按检测：左右键长按才快进/快退，短按只移动焦点
        self._long_press_timer = QTimer(self)
        self._long_press_timer.setSingleShot(True)
        self._long_press_timer.timeout.connect(self._on_long_press)
        self._long_press_key = None
        # 长按连续快进/快退：500ms 进入长按后每 200ms 再跳一步，直到松手
        self._long_repeat_timer = QTimer(self)
        self._long_repeat_timer.setInterval(200)
        self._long_repeat_timer.timeout.connect(self._on_long_repeat)
        # 真机 KeyPress 丢失兜底用：记录每个键最近一次 press 的时间
        self._key_action_at = {}
        self._key_press_at = {}
        # 当前按住的键。导航探针是异步的：短按时 KeyRelease 往往先于探针回调
        # 到达，那时长按定时器还没 start（isActive() 为假），旧逻辑既不 stop
        # 也不清 _long_press_key，探针随后 start(500) → 短按一次变成「永久
        # 快进/快退」（真机 2026-11-18 实测：短按右键后 currentTime 一路涨到
        # 片尾）。探针启动定时器前必须确认这个键仍按着。
        self._keys_held = set()
        self._long_press_interval = 500  # ms
        # ---- 输入归属：交接窗口 + 自动重复 ----
        # 真机 2026-12-04（1.11.103 之后）三条同源回归：
        #   ① 应用里按一下返回就直接退出（应「先提示、再按才退」）；
        #   ② 首页焦点一按就跑回第一个磁贴；
        #   ③ 红果这种「OK 才退出」的应用，退出瞬间又打开了第一个磁贴。
        # 根因不是谁多调了一次，而是**自动重复被当成了新按键**：按住不放时 X 每
        # 几十毫秒补一个 KeyPress，一次物理按键因此被执行两到四次。以前启动器在
        # 拉起原生应用时是 hide()，那些重复事件送不到桌面；1.11.103 改成 lower()
        # 之后窗口一直映射着，重复事件全落在启动器上，于是退出应用那一下的重复
        # 正好点开了第一个磁贴。
        # 另一个来源是交接窗口：应用窗口刚销毁/刚建出来的一两百毫秒里，按键的
        # 归属本来就是模糊的，不该让桌面再执行一遍。
        self._input_guard_until = 0.0     # 此刻之前收到的按键一律丢弃
        self._input_guard_nav_until = 0.0 # 交接窗口内方向键的短保护截止时间
        self._input_guard_cap = 0.0       # 被自动重复顺延的上限
        self._nav_repeat_at = 0.0         # 首页/列表按住连移的上一次放行时间
        self._home_focus_idx = 0          # 首页焦点记忆（退出应用回来不跳回第一个）
        self._repeat_log_at = 0.0
        self._guard_log_at = 0.0

    def _init_app_hooks_and_timers(self):
        """页面信号、事件过滤器、配置/插件/焦点定时器与设备监听。"""
        self.web.loadStarted.connect(lambda: setattr(self, "loading", True))
        self.web.loadFinished.connect(self._on_load_finished)
        self.web.loadFinished.connect(self._app_focus)

        self.setStyleSheet("QMainWindow{background:#141518;}")

        if self.tile_btns:
            self._home_focus_set(0)

        # 唯一入口：应用级事件过滤器。必须尽早装；800ms 后再装一次是为了排在
        # QtWebEngine 自己装的过滤器之后（LIFO，后装的先执行）。
        app = QApplication.instance()
        if isinstance(app, TVApplication):
            app.key_handler = self._handle_key
            app.activity_hook = self._note_activity
        else:
            app.installEventFilter(self)
        self._kiosk_focus_timer = QTimer(self)
        self._kiosk_focus_timer.timeout.connect(self._kiosk_focus_tick)
        self._kiosk_focus_timer.start(3000)
        # 面板改了应用清单要热生效：3 秒轮询配置文件 mtime
        self._conf_mtime = self._conf_stamp()
        self._conf_timer = QTimer(self)
        self._conf_timer.timeout.connect(self._watch_conf)
        self._conf_timer.start(3000)
        # 插件：宿主要随「桌面在前台 / 在后台」起停，磁贴要按 payload 版本重绘。
        # 1 秒一拍，空转成本是一次判空 + 一次可见性比较。
        # 注意不能无条件写 None：_build_home 在上面已经把宿主建好了，磁贴也
        # 拿着同一个宿主。2.6.0 真机就是被这行清空，_plugin_tick 直接 return，
        # 磁贴永远停在「加载中…」。
        if not hasattr(self, "_plugin_host"):
            self._plugin_host = None
        self._plugin_timer = QTimer(self)
        self._plugin_timer.timeout.connect(self._plugin_tick)
        self._plugin_timer.start(1000)
        try:
            self._volume_restore()
        except Exception:
            pass
        # 音量键的归属在这里定案：启动器在 X 层独占，前台换成任何应用都收得到。
        # 放在最后启动：即便抓取出问题，也不影响前面那些必须装好的东西。
        try:
            self._volume_hotkeys_start()
        except Exception as exc:      # 抓不到键不该拖垮桌面
            print("[tv] 音量键抓取未启用：%r" % (exc,), flush=True)
        # 开机时系统可能本来就是静音的（上一个会话留下的 sink 状态），
        # 角标要按真实状态点亮，不能等用户再按一次才出现。
        QTimer.singleShot(1500, self._mute_badge.follow)

        # 遥控器语音键：这个键在 HID 层是 Consumer usage 0x00CF，内核映射成
        # KEY_KBDINPUTASSIST_PREVGROUP(582)，超出 X keycode 8..255，evdev 转
        # X keycode 时直接丢弃 —— XGrabKey 和 Qt 的 keyPressEvent 都收不到，
        # 所以只能自己读 /dev/input。同样放在最后启动，失败也不影响桌面。
        self._voice_key_watcher = None
        self._voice_key_logged = False
        if tv_remote_keys is not None:
            try:
                self._voice_key_watcher = tv_remote_keys.VoiceKeyWatcher()
                self._voice_key_watcher.start()
                self._voice_key_timer = QTimer(self)
                self._voice_key_timer.setInterval(150)
                self._voice_key_timer.timeout.connect(self._voice_key_poll)
                self._voice_key_timer.start()
            except Exception as exc:
                print("[tv] 遥控器语音键未启用：%r" % (exc,), flush=True)

    # ---- 页面状态
    def page_name(self):
        cur = self.stack.currentWidget()
        if cur is self.web:
            return "web"
        if cur is self.listpage:
            return "list"
        return "home"

    def _catalog_index(self, app):
        """全局 catalog 里的下标：列表页过滤过插件，不能拿过滤后的下标去开应用。"""
        cat = getattr(self, "catalog", []) or []
        name = (app or {}).get("name")
        kind = str((app or {}).get("type") or "")
        for i, a in enumerate(cat):
            if a.get("name") == name and str(a.get("type") or "") == kind:
                return i
        return 0

    def _focus_widget(self):
        """当前焦点控件。

        无 WM 环境下窗口可能未激活，QApplication.focusWidget() 会是 None；
        窗口自身的 focusWidget() 仍指向真正的焦点控件（真机有 openbox 时两者一致）。
        """
        return QApplication.focusWidget() or self.focusWidget()

    def focus_name(self):
        fw = self._focus_widget()
        for b in getattr(self, "tile_btns", []) + getattr(self, "list_btns", []):
            if b is fw:
                return b.text()
        return ""




# ---------------------------------------------------------------- 测试观测口

class StateProbe(QTcpServer):
    """FNOS_TV_TEST=1 时才启动，只绑 127.0.0.1。

    为什么需要它：截图只能证明「画面变了」，证明不了 kbd_visible、焦点归属、
    stack 索引这些状态；而这些恰恰是「键盘卡住/焦点丢失」类 bug 的判据。
    """

    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.snap = {}
        self.newConnection.connect(self._on_conn)
        if not self.listen(QHostAddress.SpecialAddress.LocalHost, TEST_STATE_PORT):
            print("[probe] 监听 127.0.0.1:%d 失败" % TEST_STATE_PORT,
                  file=sys.stderr, flush=True)
            return
        self.timer = QTimer(self)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self._sample)
        self.timer.start()
        print("[probe] http://127.0.0.1:%d/state" % TEST_STATE_PORT,
              file=sys.stderr, flush=True)

    def _sample(self):
        if self.win.web is None:
            return
        js = ("(function(){var a=document.activeElement;"
              "return JSON.stringify({"
              "y:Math.round(window.scrollY||0),"
              "sh:document.body?document.body.scrollHeight:0,"
              "vh:window.innerHeight,"
              "active:a?a.tagName:'',"
              "vlen:(a&&'value' in a)?String(a.value).length:-1,"
              "vhead:(a&&'value' in a&&a.type!=='password')?String(a.value).slice(0,12):'',"
              "id:(a&&a.id)?a.id:'',type:(a&&a.type)?a.type:'',"
              "title:document.title||'',injected:window.__fnosTVInjected?1:0});})()")
        try:
            self.win.web.page().runJavaScript(js, 0, self._on_snap)
        except RuntimeError:
            pass

    def _on_snap(self, res):
        if isinstance(res, str):
            try:
                self.snap = json.loads(res)
            except ValueError:
                pass

    def _payload(self):
        w = self.win
        kbd = getattr(w, "kbd", None)
        return {
            "pid": os.getpid(),
            "version": VERSION,
            "page": w.page_name(),
            "stack": w.stack.currentIndex(),
            "kbd": w.kbd_visible,
            "kbd_row": kbd.row if kbd else -1,
            "kbd_col": kbd.col if kbd else -1,
            "kbd_mode": kbd.mode if kbd else "",
            "focus": w.focus_name(),
            "apps": len(w.urls),
            "tiles": len(w.tile_btns),
            "list_items": len(w.list_btns),
            "url": w.web.url().toString() if w.web is not None else "",
            "injected": bool(
                w.web is not None and w._is_film_page(w.web.url())),
            "loading": bool(w.loading),
            "last_action": w.last_action,
            "counters": w.counters,
            "web": self.snap,
        }

    def _on_conn(self):
        while self.hasPendingConnections():
            sock = self.nextPendingConnection()
            if sock is None:
                break
            sock.waitForReadyRead(300)
            req = bytes(sock.readAll())
            path = b"/"
            parts = req.split(b" ")
            if len(parts) > 1:
                path = parts[1]
            if path.startswith(b"/state"):
                body = json.dumps(self._payload(), ensure_ascii=False)
                ctype = "application/json"
            else:
                body = "ok"
                ctype = "text/plain"
            data = body.encode("utf-8")
            head = ("HTTP/1.1 200 OK\r\nContent-Type: %s; charset=utf-8\r\n"
                    "Content-Length: %d\r\nConnection: close\r\n\r\n"
                    % (ctype, len(data)))
            sock.write(head.encode("ascii") + data)
            sock.flush()
            sock.disconnectFromHost()


# ---------------------------------------------------------------- 显示

def set_root_black():
    """把 X 根窗口刷成黑色。

    TV 会话里没有桌面管理器画壁纸，根窗口就是 X 的默认灰色织纹；只要某个瞬间
    没有任何窗口盖住屏幕（切原生应用时先 hide、应用还没建窗；退出时旧窗口已
    销毁、启动器还没 show），用户看到的就是那片灰。灰改成黑之后，同一段空档
    看起来像正常的黑场过渡，而不是"灰屏卡住"。
    """
    try:
        subprocess.run(["xsetroot", "-solid", "#000000"],
                       capture_output=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        pass


# ---------------------------------------------------------------- 显示模式
# 规则与解析都在 tv_display.py（面板也用同一份），这里只负责「读 xrandr、
# 调 xrandr、打日志」。模块没部署上时宁可什么都不做，也不能让桌面起不来。
try:
    import tv_display as _disp
except Exception as _disp_exc:                 # noqa: BLE001 — 缺模块不挡桌面
    _disp = None
    print("[tv] 显示模式模块缺失：%r（本次不调整分辨率）" % (_disp_exc,), flush=True)

PLAYBACK_MODE = getattr(_disp, "PLAYBACK_MODE", "1920x1080")
PLAYBACK_RATE = getattr(_disp, "PLAYBACK_RATE", 60.0)
DISPLAY_CONF = getattr(_disp, "DISPLAY_CONF", "/usr/local/share/fnos-tv/display.json")


def _xrandr_text():
    """`xrandr` 原文（带刷新率与 * / + 标记）；拿不到就空串。"""
    try:
        proc = subprocess.run(["xrandr"], capture_output=True, text=True, timeout=10)
        return proc.stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def desired_display_mode():
    """auto（默认）/ max / WxH@hz / WxH / off —— 面板配置 > 环境变量。"""
    if _disp is None:
        return "auto"
    return _disp.desired_mode(_disp.read_conf(DISPLAY_CONF), os.environ)


def display_status():
    """当前输出/档位/可选档位（面板也自己算一份，这里给日志与调试用）。"""
    if _disp is None:
        return {}
    outs = _disp.parse_xrandr_modes(_xrandr_text())
    name, info = _disp.find_output(outs)
    if not info:
        return {}
    cur = info.get("current") or (None, None)
    return {
        "output": name, "current": cur[0], "rate": cur[1],
        "preferred": info.get("preferred"),
        "modes": [{"res": res, "rates": [r[0] for r in rates]}
                  for res, rates in info.get("modes") or []],
        "want": desired_display_mode(),
    }


def apply_display_mode(quiet=False):
    """按 auto / 手动档位设一次输出模式；已经在目标档位就不动。

    为什么「不动」：多下一次 modeset 会整块屏重配置一次，用户看到的就是
    「屏在晃」。启动、3 秒复查、退出应用三条路都会走到这里。
    """
    if _disp is None:
        return False
    want = desired_display_mode()
    if want.lower() in ("off", "keep", "none", "0"):
        return False
    decision = _disp.decide(_disp.parse_xrandr_modes(_xrandr_text()), want)
    if not decision["res"]:
        if not quiet and decision["why"]:
            print("[tv] 显示模式：%r 没有可用档位，保持现状" % (want,), flush=True)
        return False
    if not decision["switch"]:
        return False
    args = ["xrandr", "--output", decision["output"], "--mode", decision["res"]]
    if decision["hz"]:
        args += ["--rate", "%.2f" % decision["hz"]]
    try:
        subprocess.run(args, capture_output=True, text=True, timeout=15)
        if not quiet:
            cur = decision["current"]
            print("[tv] 显示模式：%s -> %s@%s（%s）"
                  % (("%s@%g" % cur) if cur[0] else "?", decision["res"],
                     ("%g" % decision["hz"]) if decision["hz"] else "?", decision["why"]),
                  flush=True)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def enter_playback_mode():
    """进应用前把输出降到 1080p60 —— 只在当前档位撑不住的时候降。

    旧实现无条件降：4K60 的机器每进一次应用就黑一下、退出再黑回来。现在先看
    当前刷新率，≥50Hz 就不动（桌面和应用同一模式）；只有 4K30 / 1080i 这类
    档位才降到 1080p60 播。返回 True 表示确实切了，退出时要恢复。
    """
    if _disp is None:
        return False
    outs = _disp.parse_xrandr_modes(_xrandr_text())
    target = _disp.playback_fallback(outs)
    if not target:
        return False
    name, _info = _disp.find_output(outs)
    res, hz = target
    try:
        subprocess.run(["xrandr", "--output", name, "--mode", res,
                        "--rate", "%.2f" % hz],
                       capture_output=True, text=True, timeout=10)
        print("[tv] 播放模式：-> %s@%g" % (res, hz), flush=True)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def ensure_widescreen():
    """保留这个名字给老的调用点：现在一律按 tv_display 的自动规则设一次。

    4K60 屏自动 4K60、4K30 屏自动 1080p60、4:3 老屏用 preferred；切不动就
    保持现状，不报错。
    """
    try:
        apply_display_mode()
    except Exception as exc:                   # 任何异常都不该拦着桌面起来
        print("[tv] 设置显示模式失败：%r" % (exc,), flush=True)


def _pactl_ok():
    """PulseAudio 是否真的能连上。"""
    try:
        r = subprocess.run(["pactl", "info"], capture_output=True, text=True,
                           timeout=5)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def restart_audio_server():
    """PulseAudio 进程还在、但 native socket 丢了时重启它。

    真机踩坑（2026-11-07）：pulseaudio 进程活着，但 /run/user/<uid>/pulse/native
    被系统重建 runtime 目录时删掉了，于是所有 pactl 调用都是 Connection refused，
    遥控器音量键怎么按都没反应（读回来永远是 0）。

    真机第二课（2026-12-10）：这段以前 `pkill -9 -x pulseaudio` 不带用户范围，
    以 root 跑一次（调试探针用 root 起过启动器）就把普通用户那条声音服务器
    一起打死了，而且顺手在 root 名下又起了一条 —— 两条抢声卡，用户那条的
    HDMI sink 没建出来，整台电视静音，默认输出还落到平台蜂鸣器上。
    所以：只杀自己这个用户的，root 一律不碰（root 下没有该服务的会话）。
    """
    try:
        uid = os.getuid()
        if uid == 0:
            print("[tv] 以 root 运行，不重启 PulseAudio（声音服务器属于会话用户）",
                  flush=True)
            return False
        rt = os.environ.get("XDG_RUNTIME_DIR") or "/run/user/%d" % uid
        subprocess.run(["pkill", "-9", "-u", str(uid), "-x", "pulseaudio"],
                       capture_output=True, timeout=5)
        time.sleep(0.5)
        for name in ("pulse/native", "pulse/pid"):
            try:
                os.remove(os.path.join(rt, name))
            except OSError:
                pass
        subprocess.run([_tool("pulseaudio"), "--daemonize=yes",
                        "--exit-idle-time=-1", "--disallow-exit"],
                       capture_output=True, timeout=10)
        time.sleep(1.5)
        print("[tv] PulseAudio 已重启（socket 丢失自愈）", flush=True)
        return _pactl_ok()
    except (OSError, subprocess.SubprocessError):
        return False


HDMI_PROFILE = "output:hdmi-stereo"
ANALOG_PROFILE = "output:analog-stereo"


def _eld_connected_cards(root="/proc/asound"):
    """哪些声卡上真有显示器/电视连着（读 ELD，不是看插孔开关）。

    eld#<编解码器>.<接口> 里 monitor_present 与 eld_valid 同时为 1，才说明
    对面有设备、而且它报了音频能力。只看 HDMI 插孔 on 不够：ALC662 这类
    模拟声卡没有真实插孔检测，也得靠 ELD 才分得清哪条 HDMI 接着东西。
    """
    cards = set()
    for path in glob.glob(os.path.join(root, "card*", "eld#*")):
        card = os.path.basename(os.path.dirname(path))
        vals = {}
        try:
            with open(path, encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    if "\t" not in line:
                        continue
                    key, val = line.split("\t", 1)
                    vals[key.strip()] = val.strip()
        except OSError:
            continue
        if vals.get("monitor_present") == "1" and vals.get("eld_valid") == "1":
            cards.add(card[4:])          # card2 -> "2"
    return cards


def _parse_cards(text):
    """解析 `LANG=C pactl list cards`，返回 {卡名: {alsa_card, active, profiles}}。

    profiles 是 {profile名: (available, priority)}。整段必须用 C 语言环境跑：
    中文 locale 下这些键全被译过（「活动配置」「可用性：是」），按值解析必崩。
    """
    cards = {}
    cur = None
    in_profiles = False
    in_ports = False
    for raw in text.splitlines():
        stripped = raw.strip()
        if stripped.startswith("Card #"):
            cur = {"alsa_card": None, "active": "", "profiles": {}, "ports": []}
            in_profiles = False
            in_ports = False
            continue
        if cur is None:
            continue
        if stripped.startswith("Name:"):
            cards[stripped.split(":", 1)[1].strip()] = cur
            continue
        if stripped.startswith("alsa.card ="):
            cur["alsa_card"] = stripped.split("=", 1)[1].strip().strip('"')
            continue
        if stripped == "Profiles:":
            in_profiles = True
            continue
        if stripped.startswith("Active Profile:"):
            cur["active"] = stripped.split(":", 1)[1].strip()
            in_profiles = False
            continue
        if stripped == "Ports:":
            in_profiles = False
            in_ports = True
            continue
        if in_ports and stripped.lower().startswith("part of profile"):
            continue
        if in_ports and ":" in stripped and "(" in stripped:
            # analog-output-headphones: Headphones (type: Headphones, priority: 9900, available: yes)
            pname = stripped.split(":", 1)[0].strip()
            ptype = ""
            pm = re.search(r"type:\s*([A-Za-z]+)", stripped)
            if pm:
                ptype = pm.group(1)
            # pactl 的写法是 `..., available)` / `..., not available)`，
            # 冒号型（available: yes）只有 sink 的 Ports 段才有。
            avail = ("available)" in stripped) and ("not available" not in stripped)
            cur["ports"].append((pname, ptype, avail))
            continue
        if in_ports and not stripped:
            in_ports = False
            continue
        if in_profiles and ":" in stripped:
            # profile 名字自己带冒号（output:hdmi-stereo: Digital Stereo ...），
            # 按第一个冒号切会得到 "output"，所以只认「两段名 + 冒号」的形状。
            pm = re.match(r"^([A-Za-z0-9-]+:[A-Za-z0-9+_-]+):\s", stripped)
            if not pm:
                continue
            avail = bool(re.search(r"available:\s*yes", stripped))
            pm2 = re.search(r"priority:\s*(\d+)", stripped)
            cur["profiles"][pm.group(1)] = (avail, int(pm2.group(1)) if pm2 else 0)
            continue
        if in_profiles and not stripped:
            in_profiles = False
    return cards


_JACK_IGNORE = ("phantom", "hdmi", "mic", "speaker")

# 插孔状态多久复读一次、连续两次一致才采信（秒）。
# 真机（kankan，2026-12-06）现场：插头刚进孔的几秒里 codec 的 jack switch
# 还是旧值（off），30 秒巡检恰好读到这一拍，就把正在从音响出声的模拟输出
# 切去 HDMI —— 用户听到的是「响了 5 秒声音自己跑到电视上去了」。
# jack 侦测是硬件去抖做得最差的一环，读一次就当真就是这次抖动换设备的根因。
JACK_SETTLE_SEC = 0.25

# profile 刚切完的静默期（秒）：这期间不许再反向切。
# 没有这个窗口，一次误读会立刻引发反向切换，两次误读就是来回跳。
PROFILE_LOCK_SEC = 4.0

_JACK_CACHE = {}          # alsa_idx -> 上一次采信过的插孔状态
_PROFILE_LOCK_UNTIL = 0.0

# 插孔读数怎么算「插着」：按 codec 当下的开关读，不再攒历史。
#
# 上一版为了躲开「Line Out 常年报 on」的误判，要求「本会话里先见过稳定没插、
# 之后才插上」才算人插的。真机 2026-12-10（laomi，迷你主机，只有一路耳机孔，
# 音响常年插着）证明这条路是死的：开机就是插着的状态，那个「先没插」永远等
# 不到，规则一次都不触发 —— 息屏 HDMI sink 消失才落到 3.5（有声音），一亮屏
# HDMI 回来按优先级把默认输出抢走（没声音），回声消除的参考信号跟着来回重建，
# 语音唤醒一起时灵时不灵。
#
# 现在只认「准的那个插孔开关」：ALC222 上 `Front Headphone Jack` 真反映插拔
# （插着 on、拔掉 off），`Line Out Jack` / `Speaker Phantom Jack` 不可信，
# 这条甄别在 _analog_jack_switches() 里做；settle 防抖仍保留，用来吃掉开机
# 那一两拍 codec 初始化时的抖动。
_JACK_CACHE = {}          # alsa_idx -> 上一次采信过的插孔状态
_PROFILE_LOCK_UNTIL = 0.0

# 「profile 说这条输出在，但 sink 根本没建出来」的重建记账。
# 真机踩到（2026-12-10，laomi）：开机那一下两张 pulseaudio 抢设备，用户会话
# 这条把声卡挂上了 output:hdmi-stereo 却没能把 sink 建出来 —— 于是默认输出
# 落到平台蜂鸣器上，整台电视没声音，而 profile 读起来完全正常，30 秒巡检也
# 觉得「已经是 HDMI 了，不用动」。所以这里必须按「sink 在不在」判，不能按
# profile 判；重建有次数上限，避免拔线时每 30 秒拆装一次声卡。
SINK_REBUILD_MIN_SEC = 60.0   # 两次重建之间至少隔这么久
SINK_REBUILD_MAX = 3          # 连续失败这么多次就只写一行日志，不再试
_SINK_REBUILD = {}            # card 名 -> (上次重建时间, 连续失败次数)

# 「刚还在播」的容忍时长（秒）：起播/切集那一下 sink-inputs 会短暂为空。
PLAY_GUARD_SEC = 5.0
_LAST_PLAY_AT = 0.0
_LAST_PLAY_SINK = ""


def _analog_jack_switches(alsa_idx):
    """读 codec 的插孔开关，返回 {开关名: 是否 on}（只含模拟输出类插孔）。

    不能信 PulseAudio 的端口 available：ALC662 上 `analog-output-lineout`
    没插也常年 available，照着判断等于永远"插着"。可靠的是 codec 自己的
    jack switch：`amixer -c 3 contents` 里的 `Front Headphone Jack` /
    `Line Out Jack` / `Line Jack`，插上才 on。Speaker Phantom Jack 是假的
    （无喇叭也 on），HDMI/DP Jack 与本判定无关，一律排除。
    """
    if alsa_idx in (None, ""):
        return {}
    try:
        out = subprocess.run(["amixer", "-c", str(alsa_idx), "contents"],
                             capture_output=True, text=True, timeout=5,
                             env=dict(os.environ, LC_ALL="C")).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    switches = {}
    name = ""
    for line in out.splitlines():
        if "name='" in line:
            name = line.split("name='", 1)[1].split("'", 1)[0]
            continue
        stripped = line.strip()
        if not stripped.startswith(": values="):
            continue
        low = name.lower()
        if "jack" not in low or any(k in low for k in _JACK_IGNORE):
            continue
        switches[name] = stripped.split("=", 1)[1].strip().lower() == "on"
    return switches


def _analog_jack_plugged(alsa_idx, settle=True):
    """板载 3.5mm 口（耳机/线路输出）是不是真插了东西。

    返回值是三态：True（插着）/ False（没插）/ None（**这一拍不可信，别动**）。
    settle=True 时，读数若与上一次采信值不同，隔 JACK_SETTLE_SEC 复读一次，
    两次一致才采信；不一致就是正在翻转，返回 None 让调用方这一轮什么都不做。
    这比"读一次就切设备"重要得多：切 profile 会销毁整条 sink，误判的代价是
    用户正在听的声音当场消失。
    """
    switches = _analog_jack_switches(alsa_idx)
    if not switches:
        return False
    now = any(switches.values())
    prev = _JACK_CACHE.get(str(alsa_idx))
    if settle and prev is not None and now != prev:
        time.sleep(JACK_SETTLE_SEC)
        again = _analog_jack_switches(alsa_idx)
        if not again:
            return None
        confirm = any(again.values())
        if confirm != now:
            return None
        now = confirm
    _JACK_CACHE[str(alsa_idx)] = now
    return now


def _jack_user_wants_analog():
    """3.5mm 上现在有没有东西（以最近一次采信的读数为准）。

    v2.7.13 改：以前这里要求「本会话里先见过没插、之后才插上」才算人插的。
    laomi 是迷你主机——只有一路耳机孔、一路麦克风孔，音响常年插在耳机孔上。
    开机时就已经插着，永远凑不出「先 off 后 on」，于是插孔规则一次也没生效：
    结果息屏时 HDMI sink 消失才落到 3.5（有声音），一亮屏 HDMI 一出现就把默认
    抢回去（声音跑到显示器），回声消除的参考信号跟着来回重建，语音唤醒跟着
    失灵。现在按读数算：咬着就有声音的那个孔优先，别让 HDMI 抢。
    """
    return any(_JACK_CACHE.values())


def _profile_target(card, connected, playing="", jack=None):
    """这张声卡该用哪个 profile（空串 = 不用动）。

    HDMI 那头接着设备 → 走 HDMI；拔掉了还停在 HDMI → 退回模拟，否则
    后面板的 3.5mm 会跟着一起消失。

    三条不许插手的场景（真机踩到的）：
      * 插孔状态这一拍不可信（jack is None）：插头刚插上的几百毫秒里 codec
        的 jack switch 还是旧值，按旧值切一次就是把正在响的声音抢走；
      * 3.5mm 口插着音箱/耳机：那是人刚做的选择，抢回 HDMI 等于把声音
        从刚插上的音箱里拽走；
      * 有声音正在从模拟口出：切 profile 会把那条 sink 整个销毁，播放当场断。
    """
    idx = card.get("alsa_card")
    if idx is None:
        return ""
    active = card.get("active") or ""
    profiles = card.get("profiles") or {}
    hdmi_ok = profiles.get(HDMI_PROFILE, (False, 0))[0]
    analog_ok = profiles.get(ANALOG_PROFILE, (False, 0))[0]
    if jack is None:
        jack = _analog_jack_plugged(idx)
    if jack is None:
        return ""
    if idx in connected:
        if "hdmi" not in active and hdmi_ok:
            if jack:
                return ""
            if playing and "analog" in playing:
                return ""
            return HDMI_PROFILE
        if "hdmi" in active and analog_ok and jack:
            # 反方向：显示器接着、但刚往 3.5mm 插了耳机/音箱 —— 跟系统一样
            # 让插孔赢，否则用户插上了还是从显示器出声。
            if playing and "hdmi" in playing:
                return ""
            return ANALOG_PROFILE
        return ""
    if "hdmi" in active and analog_ok:
        if playing and "hdmi" in playing:
            return ""
        return ANALOG_PROFILE
    return ""


def _expected_sink(card_name, active_profile):
    """这张卡按当前 profile 应该有的那条 sink 名（推不出来返回空串）。

    PulseAudio 的命名是死的：声卡 `alsa_card.pci-0000_04_00.1` + profile
    `output:hdmi-stereo` → 信宿 `alsa_output.pci-0000_04_00.1.hdmi-stereo`。
    """
    if not card_name or not active_profile or active_profile == "off":
        return ""
    if card_name.startswith("alsa_card."):
        base = "alsa_output." + card_name[len("alsa_card."):]
    else:
        base = card_name
    part = active_profile.split(":", 1)[-1]
    if not part:
        return ""
    return "%s.%s" % (base, part)


def _sink_missing(card_name, active_profile, sink_names):
    want = _expected_sink(card_name, active_profile)
    if not want:
        return False
    # echo-cancel 造出来的那条不算数：它挂在 master 上，master 没了它也会没。
    if want in sink_names:
        return False
    return True


def _rebuild_sink(card_name, active_profile, why):
    """profile 对、sink 不在 → 拆一次再装回来，逼 PulseAudio 重建信宿。"""
    last, fails = _SINK_REBUILD.get(card_name, (0.0, 0))
    now = time.time()
    if fails >= SINK_REBUILD_MAX:
        return False
    if now - last < SINK_REBUILD_MIN_SEC:
        return False
    _SINK_REBUILD[card_name] = (now, fails + 1)
    env = dict(os.environ, LANG="C", LC_ALL="C")
    try:
        subprocess.run(["pactl", "set-card-profile", card_name, "off"],
                       capture_output=True, text=True, timeout=5, env=env)
        time.sleep(0.3)
        r = subprocess.run(["pactl", "set-card-profile", card_name, active_profile],
                           capture_output=True, text=True, timeout=5, env=env)
        # set-card-profile 成功 ≠ sink 建出来了：模块加载是异步的，失败也只
        # 写日志不回错误。所以必须回读一次「那条 sink 到底在不在」。
        time.sleep(0.3)
        out = subprocess.run(["pactl", "list", "short", "sinks"],
                             capture_output=True, text=True, timeout=5,
                             env=env).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    names = set()
    for line in (out or "").splitlines():
        parts = line.split("\t")
        if len(parts) >= 2 and parts[1].strip():
            names.add(parts[1].strip())
    want = _expected_sink(card_name, active_profile)
    if r.returncode == 0 and want and want in names:
        _SINK_REBUILD.pop(card_name, None)
        print("[tv] 声卡 %s 的 sink 没建出来（%s），已按 profile %s 重建"
              % (card_name, why, active_profile), flush=True)
        return True
    print("[tv] 声卡 %s 的 sink 重建失败（%s）：profile=%s，sink 仍不在（%s）"
          % (card_name, why, active_profile,
             (r.stderr or r.stdout or "").strip()[:120]), flush=True)
    return False


def ensure_audio_profiles(verbose=False):
    """让每张声卡的 profile 跟 HDMI 实际插拔对上。

    这一步不做，HDMI 就**根本不存在 sink**：真机（2026-12-03，kankan）上
    ALC662 的 output:analog-stereo 优先级 39268，比 output:hdmi-stereo 的
    38668 高，PulseAudio 加载声卡时选的是模拟输出 → HDMI 那条 sink 没被创建
    → ensure_audio() 再怎么挑都只能看到模拟输出。后面板没插音箱，于是
    「电视桌面整个没声音」，而放测试音时 sink 还是 RUNNING，看着一切正常。

    第二件事（2026-12-10 真机）：profile 已经是对的，但 sink 压根没建出来
    —— 开机时两条 pulseaudio 抢声卡就是这个后果。所以除了「该不该切」，
    还要查「切完之后那条 sink 到底在不在」，不在就拆装一次重建。
    """
    global _PROFILE_LOCK_UNTIL
    # 刚切完的静默期：插拔瞬间 jack 会抖，一次误读加一次立刻反向切换，
    # 用户听到的就是「声音自己来回跳」。静默期内一律不动。
    if time.time() < _PROFILE_LOCK_UNTIL:
        return 0
    env = dict(os.environ, LANG="C", LC_ALL="C")
    try:
        text = subprocess.run(["pactl", "list", "cards"], capture_output=True,
                              text=True, timeout=5, env=env).stdout
        sinks_out = subprocess.run(["pactl", "list", "short", "sinks"],
                                   capture_output=True, text=True, timeout=5,
                                   env=env).stdout
    except (OSError, subprocess.SubprocessError):
        return 0
    cards = _parse_cards(text)
    if not cards:
        return 0
    sink_names = set()
    for line in (sinks_out or "").splitlines():
        parts = line.split("\t")
        if len(parts) >= 2 and parts[1].strip():
            sink_names.add(parts[1].strip())
    connected = _eld_connected_cards()
    playing = _audio_playing_sink() or _recently_playing()
    changed = 0
    for name, card in cards.items():
        # 插孔只测一次，判定与日志用同一份读数：分两次读会出现
        # 「日志写插着、实际按没插切的」这种自相矛盾的现场。
        jack = _analog_jack_plugged(card.get("alsa_card"))
        target = _profile_target(card, connected, playing, jack=jack)
        if target:
            r = subprocess.run(["pactl", "set-card-profile", name, target],
                               capture_output=True, text=True, timeout=5, env=env)
            if r.returncode == 0:
                changed += 1
                _PROFILE_LOCK_UNTIL = time.time() + PROFILE_LOCK_SEC
                # 音频被"抢走"是用户唯一能直接听出来的故障，切换必须留日志，
                # 不能只在启动时 verbose 打印 —— 否则事后查起来一片空白。
                if target == ANALOG_PROFILE:
                    why = "3.5mm 插着音箱/耳机" if jack else "HDMI 已拔掉"
                else:
                    why = "HDMI 已接显示器"
                print("[tv] 声卡 %s profile：%s -> %s（%s）"
                      % (name, card.get("active") or "?", target, why), flush=True)
            continue
        # 没要切，但这个 profile 对应的 sink 可能根本不存在（见函数注释）。
        active = card.get("active") or ""
        if _sink_missing(name, active, sink_names):
            idx = card.get("alsa_card")
            # 只在「这条输出真的有东西接」时重建：HDMI 拔了却还挂着 hdmi
            # profile 是另一种情况，交给上面的切换逻辑，别在这里反复拆装。
            if idx in connected and "hdmi" in active:
                if _rebuild_sink(name, active, "HDMI 接着但没有 hdmi sink"):
                    changed += 1
                    _PROFILE_LOCK_UNTIL = time.time() + PROFILE_LOCK_SEC
            elif jack and "analog" in active:
                if _rebuild_sink(name, active, "3.5mm 插着但没有模拟 sink"):
                    changed += 1
                    _PROFILE_LOCK_UNTIL = time.time() + PROFILE_LOCK_SEC
    return changed


def _parse_sinks(text):
    """解析 pactl list sinks，返回 {名称: {port, ports:[(port,type,prio,avail)], mute, volume, index}}。"""
    sinks = {}
    cur = None
    in_ports = False
    for line in text.splitlines():
        raw = line.rstrip("\n")
        stripped = raw.strip()
        if stripped.startswith("Sink #"):
            cur = {"index": stripped.split("#", 1)[1].strip(),
                   "port": "", "ports": [], "mute": False, "volume": 0}
            in_ports = False
            continue
        if cur is None:
            continue
        if stripped.startswith("Name:"):
            sinks[stripped.split(":", 1)[1].strip()] = cur
            continue
        if stripped.startswith("Mute:"):
            # 值可能被本地化（中文系统下是 "Mute: 否"），所以按词表认，
            # 且只在这里认 yes —— 不能 `== "yes"` 硬比，否则所有设备都判成没静音。
            _val = stripped.split(":", 1)[1].strip().lower()
            cur["mute"] = _val.startswith("yes") or _val == "是"
            continue
        if stripped.startswith("Volume:") and not cur["volume"]:
            m = re.search(r"(\d+)%", stripped)
            if m:
                cur["volume"] = int(m.group(1))
            continue
        if stripped.startswith("Active Port:"):
            cur["port"] = stripped.split(":", 1)[1].strip()
            continue
        if stripped == "Ports:":
            in_ports = True
            continue
        if in_ports and ":" in stripped and "(" in stripped:
            name = stripped.split(":", 1)[0].strip()
            ptype = ""
            pm = re.search(r"type:\s*([A-Za-z]+)", stripped)
            if pm:
                ptype = pm.group(1)
            prio = 0
            pm2 = re.search(r"priority:\s*(\d+)", stripped)
            if pm2:
                prio = int(pm2.group(1))
            avail = "available" in stripped and "not available" not in stripped
            cur["ports"].append((name, ptype, prio, avail))
            continue
        if in_ports and not stripped:
            in_ports = False
    return sinks


def _audio_playing_sink():
    """当前**真的在出声**的 sink 名（没有返回空串）。

    只看 sink-inputs 会误判：暂停的播放器、Chromium 的空音频流都是 Corked
    （已挂起），它们仍挂在某个 sink 上但不发声。以前按「第一条流」取，于是
    一个挂起的流就能把「绝不切走」这条规则一直锁在模拟输出上。

    同时记下「最近一次看到流的时间」：起播瞬间、切集瞬间、流刚被销毁的
    一瞬间，这里都会返回空串，而那一刻正是巡检最容易把 sink 切走的窗口。
    调用方用 _recently_playing() 把这段空档也算成「还在播」。
    """
    global _LAST_PLAY_AT, _LAST_PLAY_SINK
    try:
        out = subprocess.run(["pactl", "list", "sink-inputs"],
                             capture_output=True, text=True, timeout=5,
                             env=dict(os.environ, LANG="C", LC_ALL="C")).stdout
    except (OSError, subprocess.SubprocessError):
        return ""
    idx = ""
    for block in out.split("Sink Input #")[1:]:
        sink = ""
        corked = False
        for line in block.splitlines():
            stripped = line.strip()
            if stripped.startswith("Sink:"):
                sink = stripped.split(":", 1)[1].strip()
            elif stripped.startswith("Corked:"):
                corked = stripped.split(":", 1)[1].strip().lower().startswith("yes")
        if sink and not corked:
            idx = sink
            break
    if not idx:
        return ""
    try:
        sinks_txt = subprocess.run(["pactl", "list", "sinks"],
                                   capture_output=True, text=True, timeout=5,
                                   env=dict(os.environ, LANG="C",
                                            LC_ALL="C")).stdout
    except (OSError, subprocess.SubprocessError):
        return ""
    for name, info in _parse_sinks(sinks_txt).items():
        if info["index"] == idx:
            _LAST_PLAY_AT = time.time()
            _LAST_PLAY_SINK = name
            return name
    return ""


def _recently_playing():
    """把「刚还在播、这一拍刚好读到空」的窗口也算成正在播。

    起播、切集、播放器重建流的那几百毫秒里 sink-inputs 是空的；如果巡检
    正好落在这个窗口，就会把用户正在听的模拟输出整个切走（切 profile 会
    销毁 sink），听感上就是「响了几秒忽然没了」。PLAY_GUARD_SEC 是那段
    空档的容忍时长。
    """
    if _LAST_PLAY_SINK and (time.time() - _LAST_PLAY_AT) < PLAY_GUARD_SEC:
        return _LAST_PLAY_SINK
    return ""


def _is_junk_sink(name):
    """机箱蜂鸣器之类的伪输出，以及回声消除自己造出来的那条。

    PulseAudio 会把 chipset 的 pcspkr 也注册成一条 sink（platform-pcspkr），
    它"永远可用、永远不会静音"，一旦被当成默认输出，声音就进了主板小喇叭，
    HDMI / 模拟口全都听不到——而这恰恰是"看着一切正常但没声音"的经典现场。

    `…echo-cancel` 那条是 module-echo-cancel 的副产物（给录音当参考信号的），
    不是给人听的输出。把它选成默认，声音会绕一圈 AEC 再出来，而且下一次
    巡检又会在「真 sink」和「它」之间来回切 —— 真机（2026-12-10）日志里
    那串 pcspkr ↔ pcspkr.echo-cancel 的来回切换就是它。
    """
    n = name.lower()
    return ("pcspkr" in n or "snd_pcsp" in n or n.endswith(".beep")
            or n.endswith(".echo-cancel")
            # module-always-sink 建的占位输出：没有任何真实声卡时才会出现。
            # 不能把它当成可用设备，否则「保持默认输出」会锁死在无声的
            # auto_null 上，真实 HDMI/模拟 sink 永远没机会被选中。
            or n == "auto_null" or n.startswith("auto_null."))


_AUDIO_NULL_RESTART_AT = 0.0


def _physical_audio_card_ids(root="/proc/asound"):
    """有真实声卡时返回它的 id 列表；pcsp 蜂鸣器/loopback 这类虚拟卡不算。"""
    out = []
    for path in sorted(glob.glob(os.path.join(root, "card*", "id"))):
        try:
            with open(path, encoding="utf-8", errors="ignore") as fh:
                ident = fh.read().strip()
        except OSError:
            continue
        low = ident.lower()
        if not low or "pcsp" in low or "loopback" in low:
            continue
        out.append(ident)
    return out


def _has_physical_audio_card():
    return bool(_physical_audio_card_ids())


def _should_restart_for_null_sink():
    """有真实声卡却只有假输出时，允许重启 PulseAudio（60 秒冷却）。

    典型现场（全新 fnOS，2.7.163 momo）：旧 pulseaudio 启动时没挂到随包
    alsa-mixer profile-set，声卡一个都没建出来；但进程还活着、native socket
    也在，所以 ensure_audio 的「pactl 不通才重启」不会触发，它只会一直看到
    auto_null。升级后新会话的 bwrap 挂载已补齐，但 pid 1 的旧 pulseaudio
    会跨会话存活；这里识别出「有硬件卡却只有 auto_null」后主动重启一次，
    新进程就能按 profile-sets 建出 HDMI / 模拟 sink。
    """
    global _AUDIO_NULL_RESTART_AT
    if not _has_physical_audio_card():
        return False
    now = time.time()
    if now - _AUDIO_NULL_RESTART_AT < 60.0:
        return False
    _AUDIO_NULL_RESTART_AT = now
    return True


def _manual_sink_conf():
    """面板上手动指定的输出，返回 (当前手动, 上一次手动过)。

    空串表示自动。配置落在 /usr/local/share/fnos-tv/audio.json（面板 root
    写、桌面用户 0644 读）。文件不在或坏了统一当自动：配置读不出来不该
    让电视没声音。
    """
    try:
        data = C_STATE.AUDIO.read() or {}
    except Exception:                       # noqa: BLE001
        return "", ""
    if not isinstance(data, dict):
        return "", ""
    return (str(data.get("sink") or "").strip(),
            str(data.get("last_manual") or "").strip())


def _port_available(sink):
    """该 sink 的当前端口是否可用（没有端口信息的按可用处理）。"""
    if not sink["ports"]:
        return True
    for name, _t, _p, avail in sink["ports"]:
        if name == sink["port"]:
            return avail
    return any(a for _n, _t, _p, a in sink["ports"])


def _analog_jack_state():
    """板载 3.5mm 口（耳机/线路输出）当前是否插着东西。

    返回 True（插着）/ False（没插）/ None（这一拍读数不可信，别动）。
    为什么要遍历所有声卡：这台机器 HDMI 是独立一块 codec（04:00.1），模拟
    输出在另一块（04:00.6），「同一张卡上插孔赢过 HDMI」那套判断根本不适用，
    必须单独问「模拟卡上的孔有没有插东西」。
    """
    try:
        text = subprocess.run(["pactl", "list", "cards"], capture_output=True,
                              text=True, timeout=5,
                              env=dict(os.environ, LANG="C", LC_ALL="C")).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    for _name, card in _parse_cards(text).items():
        profiles = card.get("profiles") or {}
        if profiles.get(ANALOG_PROFILE, (False, 0))[0]:
            return _analog_jack_plugged(card.get("alsa_card"))
    return None


def _sink_index_map(sinks):
    return {info.get("index"): name for name, info in sinks.items()}


def _move_sink_inputs(target, sinks):
    """把正在响的流搬到目标 sink 上，插音响那一下声音当场跟着走。"""
    idx2name = _sink_index_map(sinks)
    try:
        out = subprocess.run(["pactl", "list", "short", "sink-inputs"],
                             capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return 0
    moved = 0
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        sid, sink_idx = parts[0].strip(), parts[2].strip()
        if idx2name.get(sink_idx) == target:
            continue
        r = subprocess.run(["pactl", "move-sink-input", sid, target],
                           capture_output=True, timeout=5)
        if r.returncode == 0:
            moved += 1
    return moved


def _best_sink_by_priority(sinks):
    """按端口优先级挑最好的可用输出。

    PulseAudio 自带的端口优先级：Speaker(10000) > Headphones(9900) >
    Line(9000) > HDMI(5900)。这里再补一条电视场景的规则：如果 HDMI 端口
    可用（显示器/电视接着），且当前没有任何声音在播，HDMI 优先——电视的声音
    本来就走 HDMI。
    """
    def _score(item):
        name, info = item
        best = max([p for _n, _t, p, a in info["ports"] if a] or [0])
        is_hdmi = ("hdmi" in name.lower()) or any(
            t.lower() == "hdmi" and a for _n, t, _p, a in info["ports"])
        return (1 if is_hdmi else 0, best)

    cands = [(n, i) for n, i in sinks.items() if _port_available(i)]
    if not cands:
        cands = list(sinks.items())
    if not cands:
        return ""
    # HDMI 优先：只要 HDMI 可用就用它（电视/显示器自带喇叭）
    hdmi = [n for n, i in cands
            if "hdmi" in n.lower()
            or any(t.lower() == "hdmi" and a for _pn, t, _p, a in i["ports"])]
    if hdmi:
        return hdmi[0]
    cands.sort(key=lambda kv: max([p for _n, _t, p, a in kv[1]["ports"] if a] or [0]),
               reverse=True)
    return cands[0][0]


def ensure_audio(verbose=False):
    """自动挑选音频输出（有优先级，不需要人管）。

    决策顺序：
      1. 正在出声的那个输出 —— 绝不切走（避免播到一半换设备）
      2. 当前默认输出如果还在、端口可用 —— 保持用户上次的选择
      3. 否则按优先级自动挑：HDMI/显示器（电视场景优先）> 端口优先级最高的可用输出
    在挑 sink 之前先调 ensure_audio_profiles()：HDMI 接显示器时把声卡 profile
    切到 HDMI，否则 HDMI sink 不存在，第 3 条根本无从谈起。
      4. 选中的设备若是静音或音量 0，解除静音并给一个可听的起始音量
    PulseAudio 连不上时会先自动重启音频服务。
    """
    if not _pactl_ok():
        if not restart_audio_server():
            return
    try:
        # 第一步永远是「让 profile 对」：profile 不对，HDMI 那条 sink 连
        # 创建都不会创建，后面按 sink 挑设备等于白挑（见 ensure_audio_profiles）。
        ensure_audio_profiles(verbose=verbose)
        # 设备热插拔自动切换（USB 声卡/蓝牙耳机接上就切过去）
        # 这个模块每 30 秒巡检都要用一次，必须先查再加载：pactl load-module
        # 不去重，反复 load 会在同一次会话里堆出一串同名模块。
        try:
            mods = subprocess.run(["pactl", "list", "short", "modules"],
                                  capture_output=True, text=True, timeout=5).stdout
            if "switch-on-connect" not in mods:
                subprocess.run(["pactl", "load-module", "module-switch-on-connect"],
                               capture_output=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            pass
        def _read_sinks():
            text = subprocess.run(["pactl", "list", "sinks"], capture_output=True,
                                  text=True, timeout=5,
                                  env=dict(os.environ, LANG="C", LC_ALL="C")).stdout
            return _parse_sinks(text)

        sinks = _read_sinks()
        # 蜂鸣器 / auto_null 不是喇叭：留在候选里就会把"保持上次选择"这条
        # 规则锁死在它们身上，真实 HDMI/模拟输出永远没机会被选中。
        real = {n: i for n, i in sinks.items() if not _is_junk_sink(n)}
        if sinks and not real and _should_restart_for_null_sink():
            print("[tv] 有真实声卡但只有假输出（auto_null/蜂鸣器）：重启 PulseAudio 重新加载声卡配置",
                  flush=True)
            if restart_audio_server():
                time.sleep(1.0)
                try:
                    ensure_audio_profiles(verbose=verbose)
                except Exception:               # noqa: BLE001
                    pass
                sinks = _read_sinks()
                real = {n: i for n, i in sinks.items() if not _is_junk_sink(n)}
        if real:
            sinks = real
        elif sinks:
            # 只剩蜂鸣器/auto_null 这类假输出，说明真声卡压根没建出 sink（见
            # ensure_audio_profiles）。这时候把默认输出设成假输出，等于把
            # 「没有声音」钉死在这台机器上，下次开机也照抄这份默认值 ——
            # 真机（2026-12-10）就是这么把电视弄哑的，宁可不动。
            print("[tv] 只有蜂鸣器或 auto_null 一类的假输出，暂不改默认输出（等声卡 sink 建出来）",
                  flush=True)
            return
        if not sinks:
            return
        try:
            cur = subprocess.run(["pactl", "get-default-sink"], capture_output=True,
                                 text=True, timeout=5).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            cur = ""

        playing = _audio_playing_sink() or _recently_playing()
        # 面板手动选定的输出：压过下面所有自动规则（插孔、正在出声、上次默认）。
        # 用户点过按钮就是明确意图，自动逻辑不能再把它抢走——否则「手动切到
        # 3.5mm，一插 HDMI 又被抢回显示器」，等于按钮没用。
        manual, last_manual = _manual_sink_conf()
        manual_ok = bool(manual) and manual in sinks
        if manual and not manual_ok:
            print("[tv] 手动指定的输出 %s 当前不存在，按自动规则挑" % manual,
                  flush=True)
        # 3.5mm 插着音箱/耳机：插孔赢过 HDMI。原来这里先是「正在出声的不动」，
        # 再是「保持上次的默认输出」，而 HDMI 又常年可用 —— 三条叠起来的结果
        # 就是插上音响后声音还在电视上，插孔那条规则永远轮不到执行。
        analog_sink = next((n for n in sinks if "analog" in n.lower()), "")
        jack = _analog_jack_state() if analog_sink else None
        # 3.5mm 插着东西就赢过 HDMI，而且**不看历史**：这台迷你主机只有一路
        # 耳机孔，音响常年插着，开机读数就是 on。以前要求「先见过没插、后来
        # 才插上」，等于这条规则永远不触发 —— 息屏时 HDMI sink 消失才落到
        # 3.5，一亮屏又被 HDMI 抢走（2026-12-10 真机原话：息屏有声、亮屏被抢）。
        # 读数「正在翻转」（None）时也算赢：宁可这一轮留在 3.5，等下一轮巡检
        # 确认，也不要开机那一拍就把声音交给显示器（真机日志里那条
        # `(无) -> hdmi-stereo（jack=None）` 就是它）。
        jack_wins = (jack is not False and bool(analog_sink)
                     and _port_available(sinks[analog_sink]))
        if manual_ok:
            target = manual
        elif jack_wins:
            target = analog_sink
        elif playing and playing in sinks:
            target = playing
        elif cur in sinks and _port_available(sinks[cur]) and cur != last_manual:
            hdmi_sink = next((n for n in sinks if "hdmi" in n.lower()), "")
            if "analog" in cur and hdmi_sink and not jack_wins:
                # 默认输出停在空着的模拟口上（上一次误判留下的）：HDMI 那头
                # 有 sink 就说明接着显示器，让回去。否则电视会一直哑着。
                target = hdmi_sink
            else:
                target = cur
        else:
            # 兜底也按「HDMI 有 ELD 就优先」，别让优先级数字把电视让给空孔。
            target = _best_sink_by_priority(sinks)

        if not target:
            return
        if target != cur:
            subprocess.run(["pactl", "set-default-sink", target],
                           capture_output=True, timeout=5)
            # 切到 3.5 时把正在响的流一起搬过去：只改默认输出的话，已经从
            # HDMI 起播的那条流还挂在 HDMI 上 —— 用户看到默认换了、声音却没回来。
            # 手动指定同理：用户点了按钮，正在播的那条必须当场跟过去。
            moved = (_move_sink_inputs(target, sinks)
                     if (manual_ok or "analog" in target.lower()) else 0)
            # 音频被"抢走/挪走"是用户唯一能直接听出来的故障，一律留日志
            print("[tv] 音频输出切换：%s -> %s（%s%s；jack=%s）"
                  % (cur or "(无)", target,
                     "面板手动指定" if manual_ok
                     else ("3.5mm 插着音箱/耳机" if jack_wins else "按优先级选可用输出"),
                     ("，搬走 %d 条流" % moved) if moved else "",
                     jack),
                  flush=True)
        # 只在静音/音量为 0 时补一个可听值，之后交给用户自己调
        info = sinks.get(target) or {}
        if info.get("mute"):
            subprocess.run(["pactl", "set-sink-mute", target, "0"],
                           capture_output=True, timeout=5)
        if info.get("volume", 0) <= 0:
            subprocess.run(["pactl", "set-sink-volume", target, "70%"],
                           capture_output=True, timeout=5)
    except (OSError, subprocess.SubprocessError, FileNotFoundError):
        pass
def main():
    # 音频：runuser/nohup 手动拉起时可能缺 XDG_RUNTIME_DIR，QtWebEngine 连不上
    # PulseAudio 会无声。正常 fnos-tv-session 启动链会设置它，这里兜底。
    uid = os.getuid()
    os.environ.setdefault("XDG_RUNTIME_DIR", f"/run/user/{uid}")

    conf = load_conf()
    nas_url = detect_nas_url(conf["nas_url"])
    # 把最终使用的网关地址落到文件：相册等自建服务要按同一个 origin 发起登录，
    # 否则 cookie 会落在另一个 IP 上，应用页用不到。
    try:
        with open(TV_NAS_URL_FILE, "w", encoding="utf-8") as _fh:
            _fh.write(nas_url)
    except OSError:
        pass
    # 渲染/解码必须和显示器在同一张 GPU 上：这是通用规则，不针对某台机器。
    # 多卡机器上 Mesa 默认可能选 boot_vga（不一定是接显示器的那张），
    # Chromium 的 GL 与 VAAPI 会跟着默认卡走，于是“显示在 A 卡、解码在 B 卡”。
    # DRI_PRIME 用 PCI 地址指定显示卡，QtGL/Chromium/mpv 子进程都继承。
    try:
        from vaapi_gpu import display_env, select_decoder
        for _k, _v in display_env().items():
            os.environ[_k] = _v
        _dec = select_decoder()
        for _k, _v in (_dec.get("env") or {}).items():
            os.environ.setdefault(_k, _v)
        print("[tv] 显示 GPU：%s；解码：%s；DRI_PRIME=%s"
              % (_dec.get("label"), _dec.get("hwdec"), os.environ.get("DRI_PRIME", "默认")),
              flush=True)
    except Exception as _exc:
        print("[tv] 显示 GPU 选择失败（继续默认）：%r" % (_exc,), flush=True)

    # Chromium 内存上限：JS 堆、渲染进程数、磁盘/媒体缓存上限。
    # 电视盒子内存有限，默认值会随页面越开越大（实测单页可涨到 300MB+）。
    _flags = os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "")
    if "--js-flags" not in _flags:
        _flags += (" --js-flags=--max-old-space-size=128"
                   " --renderer-process-limit=2"
                   " --disk-cache-size=33554432"
                   " --media-cache-size=16777216"
                   " --disable-features=Translate,MediaRouter,"
                   "OptimizationHints,BackForwardCache,"
                   # 页面被别的窗口整块盖住时，Chromium 会把窗口判成
                   # 「被遮挡」→ 停掉合成、连 <video> 都停帧。mpv 叠层就是
                   # 这样一块盖满屏的窗口，它一收掉，Chromium 未必及时收到
                   # 「不再遮挡」，屏幕就停在被盖住前的最后一帧（真机 2026-11-30：
                   # 播放设置侧栏 + 黑画面定格，按键其实在生效但画面不动）。
                   "CalculateNativeWinOcclusion")
        os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = _flags
    if conf["hwaccel"]:
        # Chromium 默认把 Linux 视频解码判成“Software only”，电视上所有
        # 网页视频（H.264）都在 CPU 软解，GPU 全程不动。真机 chrome://gpu
        # 实测：加下面这组开关后 Video Decode 变成 Hardware accelerated，
        # 网页 1080p H.264 播放 CPU 从 70%+ 降到个位数。
        flags = os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "")
        for _opt in ("--enable-accelerated-video-decode", "--ignore-gpu-blocklist"):
            if _opt not in flags:
                flags += " " + _opt
        _feat = ("VaapiVideoDecoder,VaapiVideoDecodeLinuxGL,"
                 "UseVaapiVideoDecodeLinuxGL")
        if "--enable-features=" in flags:
            # 已有 --enable-features 时不能整段跳过，否则只留下默认的
            # VaapiVideoDecoder，LinuxGL 那两个 feature 不会生效。
            _head, _rest = flags.split("--enable-features=", 1)
            _tail = _rest.split(" ", 1)
            _now = _tail[0]
            _after = (" " + _tail[1]) if len(_tail) > 1 else ""
            _missing = [f for f in _feat.split(",") if f not in _now.split(",")]
            if _missing:
                flags = _head + "--enable-features=" + _now + "," + ",".join(_missing) + _after
        else:
            flags += " --enable-features=" + _feat
        os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = flags
    else:
        flags = os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "")
        os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = flags + " --disable-gpu"

    # 原生播放接管：fnosnative:// 自定义协议必须在 QApplication 之前注册
    try:
        native_player.register_scheme()
    except Exception as _exc:
        print("[main] 注册原生播放协议失败：%r" % (_exc,), flush=True)

    # 电视桌面不需要输入法（遥控器 + 内置虚拟键盘）：把 IM 环境变量摘掉，
    # 否则 Qt 会通过 dbus 去激活 fcitx5，白占 58MB。
    for _k in ("QT_IM_MODULE", "GTK_IM_MODULE", "XMODIFIERS",
               "INPUT_METHOD", "SDL_IM_MODULE", "CLUTTER_IM_MODULE"):
        os.environ.pop(_k, None)

    app = TVApplication(sys.argv)
    app.setApplicationName("fnos-tv-launcher")
    app.setApplicationVersion(VERSION)
    if IS_DEBUG:
        print("[main] version=%s nas=%s apps=%d conf=%s"
              % (VERSION, nas_url, len(conf["apps"]), TV_CONF),
              file=sys.stderr, flush=True)

    # 强制宽屏：要在窗口创建前切，否则首帧是 4:3 的
    ensure_widescreen()

    # 根窗口刷黑：任何"没有任何窗口盖着屏幕"的瞬间都不要露出 X 的灰织纹
    set_root_black()

    # 自动发现并设置默认音频输出（优先 3.5mm 耳机孔，其次 HDMI）
    ensure_audio(verbose=True)

    # 每 5 秒核对一次输出设备：插拔 HDMI / 蓝牙耳机、插拔 3.5mm 后能立刻跟上。
    # 原来是 30 秒，插上音响后要等半分钟才切，而这半分钟里若巡检正好读到
    # codec 的旧 jack 值，就会被判成「HDMI 已接显示器」把声音抢走 ——
    # 现在有插孔复读（JACK_SETTLE_SEC）和切换静默期（PROFILE_LOCK_SEC），
    # 周期短一点才能做到「插上立刻走音响、拔掉立刻回 HDMI」。
    # 放后台线程执行，避免 pactl 卡住主线程。
    #
    # 2.7.98 起再加一层事件：pactl subscribe 说「有设备来了/走了」就当场复核，
    # 5 秒轮询退成兜底（事件流断了、pulseaudio 重启过也不至于失聪）。插拔是
    # 用户手上有动作、耳里立刻有期待的事，等 5 秒足以让他认定「没反应」。
    try:
        import tv_audio_devices as _tad
    except Exception:                       # noqa: BLE001
        _tad = None
    _audio_busy = {"on": False}
    _audio_snap = {"at": _tad.snapshot() if _tad else {}}

    def _audio_apply(reason=""):
        def _work():
            if _audio_busy["on"]:
                return
            _audio_busy["on"] = True
            try:
                if reason:
                    print("[tv] %s" % reason, flush=True)
                ensure_audio()
                if reason and _tad:
                    now = _tad.snapshot()
                    _audio_snap["at"] = now
                    sink = now.get("default_sink") or ""
                    desc = next((i.get("desc") or "" for i in now.get("sinks") or []
                                 if i.get("name") == sink), "")
                    print("[tv] 当前音频输出：%s%s"
                          % (sink or "(无)", ("（%s）" % desc) if desc else ""),
                          flush=True)
            except Exception:               # noqa: BLE001
                pass
            finally:
                _audio_busy["on"] = False
        threading.Thread(target=_work, name="audio-apply", daemon=True).start()

    def _on_dev_change(kinds):
        if not _tad:
            return
        before = _audio_snap["at"] or {}
        after = _tad.snapshot()
        text = _tad.describe_change(before, after) if before else ""
        # 设备集合没变、默认输出也没变，只是 change（改音量、切端口）：不值得
        # 重挑一次路由。遥控器长按音量键每秒要刷好几条 change，每条都跑
        # ensure_audio 会跟音量键抢 pactl，还可能被「音量<=0 就补到 70%」的
        # 兜底改回去——用户只会觉得音量键不听话。
        if before and not text and kinds <= {"sink", "source"}:
            _audio_snap["at"] = after
            return
        _audio_snap["at"] = after
        # 只是 sink_input 起落这类与路由无关的事件不会走到这里（DeviceWatch 已过滤），
        # 剩下的都值得把「谁走了、谁来了」写进日志——用户插拔后第一句问的就是这个。
        _audio_apply("音频设备变化（%s）%s"
                     % ("、".join(sorted(kinds)), ("：" + text) if text else ""))

    if _tad:
        _tad.DeviceWatch(_on_dev_change,
                         log=lambda m: print("[tv] %s" % m, flush=True)).start()

    def _audio_watch():
        _audio_apply("")
        QTimer.singleShot(5000, _audio_watch)
    QTimer.singleShot(5000, _audio_watch)

    # 隐藏鼠标光标（unclutter 装了就用；失败不影响启动）
    set_unclutter(True)

    # 声音修正助手：TV 会话没有 XDG autostart，.xsessionrc 只拉起 pulseaudio，
    # 底层混音器修正（Speaker/Headphone 归零问题）在这里补跑。
    if os.path.exists(AUDIO_FIX) and os.access(AUDIO_FIX, os.X_OK):
        subprocess.Popen([AUDIO_FIX], stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)

    # 启动画面：plymouth 已经退场、首页还没画出来的那 1~2 秒，屏幕不能是空的。
    # 画的和 plymouth 主题一致，所以从开机动画切过来看不出换过一屏。
    try:
        if display_status_needs_enable():
            ensure_display_outputs(
                log=lambda m: print("[tv] 启动检测：%s" % m, flush=True))
    except Exception:
        pass
    splash = BootSplash(os.path.join(TV_ASSETS, "boot-logo.png"))
    splash.start()

    win = MainWindow(conf, nas_url)
    # 面板那边通过控制口发来的 audio_apply 要落到这个闭包上（它在 main 里，
    # 窗口对象够不到），否则面板点了「手动切换」只会写配置，要等 5 秒巡检。
    win._audio_apply_hook = _audio_apply
    if IS_TEST:
        win.probe = StateProbe(win)
    win.enter_kiosk()

    _splash_deadline = [time.time() + 10]

    def _drop_splash():
        """首页铺上了才收 splash：先收再画会露出黑底，等于白做。"""
        try:
            if not win.isVisible() and time.time() < _splash_deadline[0]:
                QTimer.singleShot(200, _drop_splash)
                return
            splash.stop()
        except RuntimeError:
            pass

    win.web.loadFinished.connect(lambda *_a: QTimer.singleShot(150, _drop_splash))
    QTimer.singleShot(8000, _drop_splash)

    def _fit_window():
        """把窗口压回屏幕尺寸（全屏窗口可能被子控件最小尺寸撑大）。"""
        try:
            scr = win.screen()
            if scr is None:
                return
            geo = scr.geometry()
            if not valid_screen_geometry(geo):
                return
            if win.width() != geo.width() or win.height() != geo.height():
                win.setMinimumSize(1, 1)
                win.resize(geo.size())
                win.move(geo.topLeft())
            win.enter_kiosk()
        except (AttributeError, RuntimeError):
            pass

    def _on_screen_changed(*_args):
        try:
            QTimer.singleShot(200, _fit_window)
        except RuntimeError:
            pass
    try:
        scr = win.screen()
        if scr is not None:
            scr.geometryChanged.connect(_on_screen_changed)
            scr.availableGeometryChanged.connect(_on_screen_changed)
    except (AttributeError, RuntimeError):
        pass


    # openbox 首帧后可能重设几何：延时再压一次全屏
    def _reforce_fullscreen():
        win.enter_kiosk()
        # 按键入口现在挂在 TVApplication.notify()（不受过滤器顺序影响），
        # 这里只需保证回调还在。
        if isinstance(app, TVApplication):
            app.key_handler = win._handle_key
        else:
            app.installEventFilter(win)
    QTimer.singleShot(800, _reforce_fullscreen)

    # 启动时收尸：上一次会话（升级重启、看门狗拉起、崩溃）里没退出的原生应用
    # 会一直留在 X 上——它压在主页后面继续放声音，而且每次进/退应用都会露一下。
    # 放到 1.5s 后：等窗口先铺满，别和首帧抢时间。
    def _reap_on_start():
        try:
            win._reap_stale_native("启动时")
        except Exception:
            pass
        try:
            win._reap_orphan_mpv("启动时")
        except Exception:
            pass
    QTimer.singleShot(1500, _reap_on_start)

    def _recheck_mode():
        try:
            ensure_widescreen()
        except Exception:
            pass
        _fit_window()
    QTimer.singleShot(3000, _recheck_mode)

    # 后端闲置回收：首页停留 5 分钟就把直播/相册/光鸭后端停掉，省 ~70MB。
    try:
        _idle_timer = QTimer(win)
        _idle_timer.setInterval(60000)
        _idle_timer.timeout.connect(win._backend_idle_tick)
        _idle_timer.start()
    except (AttributeError, RuntimeError):
        pass

    # 屏幕休眠：先关掉 X 自带的两套超时 —— DPMS 的三个超时**和** Screen Saver
    # 的 timeout。只关 DPMS 是不够的：saver 闲置 10 分钟照样激活，而它激活会
    # 连带把 DPMS 打成 Off（实测见 reset_x_saver），于是关屏变成两层、唤醒却
    # 只解一层，表现为「要按好几下」。关干净之后只留启动器这一层，行为可预测。
    # 10 秒一查：既是恢复延迟的上限，也够快发现「用户开始播视频」。
    try:
        disable_x_auto_blank()
        # 启动时先跟硬件对一次账：屏幕可能还停在上一个进程关掉的状态。
        win._screen_blanked = screen_blanked_now()
        win._screen_last_dpms = (dpms_state() or "").strip().lower()
        _screen_timer = QTimer(win)
        _screen_timer.setInterval(10000)
        _screen_timer.timeout.connect(win._screen_idle_tick)
        _screen_timer.start()
        # 300ms 跟一次内核态：接住「第一下按键只唤醒了 X、没送到客户端」。
        # 读 sysfs 两个小文件，代价可以忽略；只在 Off->On 跳变时重绘。
        _screen_watch = QTimer(win)
        _screen_watch.setInterval(300)
        _screen_watch.timeout.connect(win._screen_state_watch)
        _screen_watch.start()
    except (AttributeError, RuntimeError):
        pass
    # 1 秒巡检显示器接入/屏幕尺寸：HDMI 在 X 建屏后才连上时，自动点亮输出并
    # 把窗口从 0x0/2x2 铺回全屏。平时只读 sysfs，不拉起 xrandr 子进程。
    try:
        _display_watch = QTimer(win)
        _display_watch.setInterval(1000)
        _display_watch.timeout.connect(win._display_guard_tick)
        _display_watch.start()
        QTimer.singleShot(200, win._display_guard_tick)
    except (AttributeError, RuntimeError):
        pass
    if os.environ.get("FNOS_TV_DUMP_METRICS"):
        QTimer.singleShot(2500, win._dump_metrics)

    def _on_term(*_a):
        try:
            win.close()
        except Exception:
            QApplication.quit()

    try:
        import signal as _sig
        for _name in ("SIGTERM", "SIGINT", "SIGHUP"):
            _s = getattr(_sig, _name, None)
            if _s is not None:
                _sig.signal(_s, _on_term)
    except Exception:
        pass

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
