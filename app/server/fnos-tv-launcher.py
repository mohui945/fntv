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

键盘/遥控映射（单一入口 + 分层语义）：
  方向键      主页移动焦点 / 列表页移动网格焦点
  Enter/OK    主页打开卡片 / 列表页打开应用
  Esc/Back    列表页返回主页
  F11         全屏切换（调试用）

为什么只有一个入口（历史教训，别改回去）：
  1.5.x 同时存在 QShortcut（窗口级）、MainWindow.keyPressEvent、
  QApplication 事件过滤器、旧网页输入层四套路由。真机实测：
  QShortcut 在快捷键分发阶段就把 Esc/F11 吃掉，事件过滤器永远收不到，
  输入层的 Esc 会走成「回主页」。
  现在全部收进 route_key() 一个纯函数，事件过滤器只做分发。

已知限制（如实告知，不装懂）：
- Debian 的 WebEngine 无 Widevine DRM，第三方 DRM 视频源会黑屏；
  飞牛影视自己的转码直链可以播。
- 影视/相册应用内部是鼠标导向 UI，方向键交给 Chromium 做原生滚动；
  焦点级深度适配（注入 JS 移动焦点）只覆盖登录表单的输入框。
"""

import ctypes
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
import struct
import subprocess
import shutil
import sys
import urllib.request
from urllib.parse import quote
from enum import Enum

# 纯原生模式：不再使用 QtWebEngine/Chromium，启动过程不设置任何
# Chromium 环境变量，也不创建 Web 引擎对象。
SOFTWARE_RENDER = False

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
_LAUNCHER_DIR = os.path.dirname(os.path.abspath(__file__))
if _LAUNCHER_DIR not in _sys.path:
    _sys.path.insert(0, _LAUNCHER_DIR)
import fnos_tv_launcher_processes as _process_supervision
from fntv_contracts import api as C_API, apps as C_APPS, nav as C_NAV, paths as C_PATHS, ports as C_PORTS, state as C_STATE, typography as C_TYPO
import tempfile

from PyQt6.QtCore import (QByteArray, QCoreApplication, QDateTime, QEvent, QObject,
                             QPointF, QProcess, QRect, QRectF, QSize, QTimer, QUrl, Qt,
                             pyqtSignal)
from PyQt6.QtNetwork import (QHostAddress, QLocalServer, QNetworkCookie,
                             QTcpServer)
from PyQt6.QtGui import (QColor, QCursor, QFont, QFontMetrics, QIcon, QImage, QLinearGradient,
                         QPainter, QPainterPath, QPalette, QPen, QPixmap, QRegion)
from PyQt6.QtWidgets import (QApplication, QFrame, QGridLayout, QHBoxLayout, QLabel,
                             QMainWindow, QPushButton, QStackedWidget, QToolButton,
                             QVBoxLayout, QWidget)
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
ASR_PROTOCOL = 6            # 和 voice_asr_server.py 的 PROTOCOL 对齐（6 = 指令识别 + 冷却/预热控制）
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

# 应用可用性与原生启动命令校验拆到显式模块 fnos_tv_launcher_apps.py。
from fnos_tv_launcher_apps import (
    _native_argv, filter_available, native_display_name,
    parse_music_voice_title, tv_status_snapshot, tv_status_tick,
)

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

# 输入/遥控路由与按键探针脚本拆到显式模块 fnos_tv_launcher_input.py。
from fnos_tv_launcher_input import (
    BACK_PROBE_JS,
    Action,
    ESC_KEYS,
    MENU_KEYS,
    OK_KEYS,
    VOLUME_KEYS,
    route_key,
    same_app_origin,
)


# ---------------------------------------------------------------- UI 缩放
# 原生/网页字号统一走公共契约（1080p 设计稿按屏高缩放，0.6~4.0 钳制）。
UI_ZOOM_BASE_H = C_TYPO.BASE_HEIGHT
UI_ZOOM_MIN = C_TYPO.MIN_SCALE
UI_ZOOM_MAX = C_TYPO.MAX_SCALE


def font_px_role(role, widget=None):
    scr = widget.screen() if widget is not None else QApplication.primaryScreen()
    h = int(scr.geometry().height()) if scr is not None else 0
    return C_TYPO.role_px(role, C_TYPO.scale_for_height(h or 1080), 8)


def ui_zoom_factor(screen_h, override=None):
    """网页缩放（纯函数）：按公共字号契约定封顶，FNOS_TV_UI_ZOOM 可现场覆盖。"""
    if isinstance(override, str):
        ov = override.strip().lower()
        if ov in ("off", "no", "none", "0"):
            return 1.0
        try:
            val = float(ov)
        except ValueError:
            val = 0.0
        if val > 0:
            return C_TYPO.clamp_scale(val)
    try:
        h = float(screen_h or 0)
    except (TypeError, ValueError):
        h = 0.0
    if h <= 0:
        return 1.0
    return round(C_TYPO.scale_for_height(h), 3)


# 返回键探针：页面自己处理(HANDLED) / 页面是应用首页(ROOT) / 都不会(NOT)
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
    return ("window.__FNTV_PORTS = %s;\nwindow.__FNTV_TYPO = %s;\n%s"
            % (cfg, json.dumps(C_TYPO.payload(), ensure_ascii=False), TV_INJECT_JS))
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
                    # 纯原生模式：旧清单里的同名内置应用自动升级成原生入口；
                    # 其他网页入口直接丢弃，不再进桌面也不再加载 Chromium。
                    _bi = C_APPS.builtin_by_name().get(name)
                    if _bi and _bi.get("type") == "native":
                        entry = {"name": name, "type": "native",
                                 "cmd": str(_bi.get("cmd") or "")}
                        if isinstance(item.get("icon"), str) and item["icon"].strip():
                            entry["icon"] = item["icon"].strip()
                        elif _bi.get("icon"):
                            entry["icon"] = _bi["icon"]
                        apps.append(_carry_pos(entry, item))
                        continue
                    continue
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


# 进程监督拆到显式模块 fnos_tv_launcher_processes.py：启动器通过导入
# 使用，side_unit_name 依赖的 LOCAL_BACKENDS 由本模块显式传入，不再让
# 子模块反向读取启动器全局变量。
from fnos_tv_launcher_processes import (
    NATIVE_APP_CMDS,
    NATIVE_APP_MARKERS,
    NATIVE_APP_NOT,
    mpv_idle_active,
    mpv_playing_sock,
    native_proc_playing,
    _proc_children_map,
    _proc_cmdline,
    _pids_with_arg,
    _tool,
    _unit_active,
    _user_systemctl,
    backend_pids_on,
    is_native_app_pid,
    native_app_cmds,
    orphan_mpv_pids,
    orphan_native_app_pids,
    pid_alive,
    reap_stale_native_apps,
    set_unclutter,
    stale_native_windows,
    terminate_pids,
    tree_pids,
    x_visible_windows,
    x_window_pid,
)


def side_unit_name(port):
    """端口 → 用户单元名（显式把本模块的后端表注入纯监督模块）。"""
    return _process_supervision.side_unit_name(port, LOCAL_BACKENDS)


# ---------------------------------------------------------------- 屏幕休眠
#
# 需求（用户原话）：超过 10 分钟没有任何操作、也没有任何视频播放时关闭显示器，
# 有操作就恢复。
#
# 「关闭显示器」必须是真的关：`xset dpms force off` 让显卡 CRTC 停止输出，
# 显示器进待机、背光熄灭。**不能**画一个全屏黑窗口冒充——那样背光照样亮着，
# 面板功耗一点没省，从外面看却「像是关了」。两者在截图里都可能一片黑，
# 唯一的硬区别在 /sys/class/drm/card*-*/dpms：真关是 Off，画黑窗仍是 On。

# 显示辅助拆到显式模块 fnos_tv_launcher_display.py（纯标准库 + tv_display）。
from fnos_tv_launcher_display import (
    PAGE_MEDIA_TTL,
    PLAYBACK_MODE,
    PLAYBACK_RATE,
    DISPLAY_CONF,
    SCREEN_CONF,
    SCREEN_IDLE_SEC,
    SCREEN_MIN_HEIGHT,
    SCREEN_MIN_WIDTH,
    _cage_ctl_power,
    _xrandr_text,
    apply_display_mode,
    desktop_conf_screen_idle,
    disable_x_auto_blank,
    disable_x_dpms_timer,
    display_output_ready,
    display_status,
    display_status_needs_enable,
    dpms_state,
    desired_display_mode,
    ensure_display_outputs,
    ensure_widescreen,
    enter_playback_mode,
    parse_xrandr_outputs,
    reset_x_saver,
    screen_blanked_now,
    set_dpms,
    set_root_black,
    valid_screen_geometry,
    x_idle_ms,
)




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

    def __init__(self, host, font_px=None, pad="20px 60px"):
        super().__init__(None,
                         Qt.WindowType.Tool
                         | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint
                         | Qt.WindowType.X11BypassWindowManagerHint
                         | Qt.WindowType.WindowTransparentForInput
                         | Qt.WindowType.WindowDoesNotAcceptFocus)
        self._host = host
        if font_px is None:
            font_px = font_px_role("title", host)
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

    def __init__(self, host, font_px=None):
        super().__init__(None,
                         Qt.WindowType.Tool
                         | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint
                         | Qt.WindowType.X11BypassWindowManagerHint
                         | Qt.WindowType.WindowTransparentForInput
                         | Qt.WindowType.WindowDoesNotAcceptFocus)
        self._host = host
        if font_px is None:
            font_px = font_px_role("title", host)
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
        return self._scale if self._scale > 0 else C_TYPO.scale_for_height(self.height())

    def _f_title(self, u):
        f = QFont("Noto Sans CJK SC")
        f.setPixelSize(C_TYPO.role_px("title", u, 8))
        f.setBold(True)
        return f

    def _f_detail(self, u):
        f = QFont("Noto Sans CJK SC")
        f.setPixelSize(C_TYPO.role_px("body", u, 8))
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
        return C_TYPO.scale_for_height(self.height())

    def _f_title(self, u):
        f = QFont("Noto Sans CJK SC")
        f.setPixelSize(C_TYPO.role_px("title", u, 8))
        f.setBold(True)
        return f

    def _f_body(self, u):
        f = QFont("Noto Sans CJK SC")
        f.setPixelSize(C_TYPO.role_px("body", u, 8))
        return f

    def _f_small(self, u):
        f = QFont("Noto Sans CJK SC")
        f.setPixelSize(C_TYPO.role_px("caption", u, 8))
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
        "font": float(C_TYPO.role_px("title", C_TYPO.scale_for_height(h))), "radius": cell_w / 9.0,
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
    k = w / 1920.0                 # 只用于边距/标题占位这类“版式”比例
    fs = C_TYPO.scale_for_height(h)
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
        'm_x': m_x, 'm_y': m_y, 'title_font': float(C_TYPO.role_px('title', fs)),
        'font': float(C_TYPO.role_px('title', fs)),
        'hint_font': float(C_TYPO.role_px('caption', fs)),
        'radius': unit / 9.0, 'pad_top': unit / 13.0,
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


class _SystemCursorHider:
    """指针会话期间收起 X 系统光标（XFixes + 根窗口空白光标兜底）。

    只用 unclutter 不够：它靠空闲计时，而自绘箭头要即时隐藏系统箭头。
    XFixesHideCursor 按窗口生效，所以激活时枚举整棵窗口树逐个隐藏，并
    每 0.5 秒补一遍新冒出的窗口；退出时成对恢复。失败只降级，不阻断桌面。
    """

    def __init__(self):
        self._dpy = None
        self._root = None
        self._blank = None
        self._x11 = None
        self._xfixes = None
        self._hidden = set()
        self._cb = None
        self._warned = False

    def _load(self):
        if self._dpy:
            return True
        try:
            x11 = ctypes.CDLL("libX11.so.6")
            xfixes = ctypes.CDLL("libXfixes.so.3")
            x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
            x11.XOpenDisplay.restype = ctypes.c_void_p
            x11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
            x11.XDefaultRootWindow.restype = ctypes.c_ulong
            x11.XQueryTree.argtypes = [ctypes.c_void_p, ctypes.c_ulong,
                                       ctypes.POINTER(ctypes.c_ulong),
                                       ctypes.POINTER(ctypes.c_ulong),
                                       ctypes.POINTER(ctypes.POINTER(ctypes.c_ulong)),
                                       ctypes.POINTER(ctypes.c_uint)]
            x11.XQueryTree.restype = ctypes.c_int
            x11.XFree.argtypes = [ctypes.c_void_p]
            x11.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
            x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
            x11.XDefineCursor.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong]
            x11.XUndefineCursor.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
            x11.XCreateBitmapFromData.argtypes = [ctypes.c_void_p, ctypes.c_ulong,
                                                  ctypes.c_char_p, ctypes.c_uint, ctypes.c_uint]
            x11.XCreateBitmapFromData.restype = ctypes.c_ulong
            x11.XCreatePixmapCursor.argtypes = [ctypes.c_void_p, ctypes.c_ulong,
                                                ctypes.c_ulong, ctypes.c_void_p,
                                                ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint]
            x11.XCreatePixmapCursor.restype = ctypes.c_ulong
            x11.XFreePixmap.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
            xfixes.XFixesHideCursor.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
            xfixes.XFixesShowCursor.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
            dpy = x11.XOpenDisplay(None)
            if not dpy:
                return False
            # 忽略 BadWindow 之类的异步错误：窗口在 sweep 间隙销毁是正常的。
            EH = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
            cb = EH(lambda _d, _e: 0)
            x11.XSetErrorHandler.argtypes = [EH]
            x11.XSetErrorHandler.restype = ctypes.c_void_p
            x11.XSetErrorHandler(cb)
            self._x11, self._xfixes, self._dpy, self._cb = x11, xfixes, dpy, cb
            self._root = x11.XDefaultRootWindow(dpy)
            return True
        except Exception as exc:
            if not self._warned:
                self._warned = True
                print("[pointer] XFixes 不可用，退回 unclutter：%r" % (exc,), flush=True)
            self._dpy = None
            return False

    def _windows(self):
        """递归取当前窗口 id 列表（限深防止异常树）。"""
        out = []
        stack = [self._root]
        guard = 0
        while stack and guard < 1024:
            guard += 1
            w = stack.pop()
            out.append(w)
            root_ret = ctypes.c_ulong()
            parent_ret = ctypes.c_ulong()
            kids = ctypes.POINTER(ctypes.c_ulong)()
            nkids = ctypes.c_uint()
            ok = self._x11.XQueryTree(self._dpy, w, ctypes.byref(root_ret),
                                      ctypes.byref(parent_ret), ctypes.byref(kids),
                                      ctypes.byref(nkids))
            if not ok or not kids:
                continue
            try:
                for i in range(min(int(nkids.value), 256)):
                    stack.append(int(kids[i]))
            finally:
                self._x11.XFree(kids)
        return out

    def activate(self):
        if not self._load():
            return False
        try:
            # 根窗口空白光标：子窗口默认继承，作为 XFixes 的第二道保险。
            bm = self._x11.XCreateBitmapFromData(self._dpy, self._root, b"\x00", 1, 1)
            class _XColor(ctypes.Structure):
                _fields_ = [("pixel", ctypes.c_ulong), ("red", ctypes.c_ushort),
                            ("green", ctypes.c_ushort), ("blue", ctypes.c_ushort),
                            ("flags", ctypes.c_ubyte), ("pad", ctypes.c_ubyte)]
            zero = _XColor(0, 0, 0, 0, 0, 0)
            if bm:
                self._blank = self._x11.XCreatePixmapCursor(
                    self._dpy, bm, bm, ctypes.byref(zero), ctypes.byref(zero), 0, 0)
                self._x11.XFreePixmap(self._dpy, bm)
            if self._blank:
                self._x11.XDefineCursor(self._dpy, self._root, self._blank)
            self.sweep()
            self._x11.XSync(self._dpy, 0)
            return True
        except Exception as exc:
            print("[pointer] 隐藏系统光标失败：%r" % (exc,), flush=True)
            return False

    def sweep(self):
        if not self._dpy:
            return
        try:
            for w in self._windows():
                if w in self._hidden:
                    continue
                self._xfixes.XFixesHideCursor(self._dpy, w)
                self._hidden.add(w)
            self._x11.XSync(self._dpy, 0)
        except Exception:
            pass

    def deactivate(self):
        if not self._dpy:
            return
        try:
            for w in self._windows():
                self._xfixes.XFixesShowCursor(self._dpy, w)
            self._xfixes.XFixesShowCursor(self._dpy, self._root)
            self._x11.XUndefineCursor(self._dpy, self._root)
            if self._blank:
                from PyQt6.QtGui import QGuiApplication  # noqa: F401（保留导入探测）
            self._x11.XSync(self._dpy, 0)
        except Exception:
            pass
        self._hidden.clear()
        self._blank = None


class _CustomCursorOverlay(QObject):
    """自绘鼠标箭头：置顶、穿透、不抢焦点，模式关闭即隐藏。

    无合成器的 XWayland 拿不到可用的 ARGB 小窗，QWidget 的 setMask 也不会落到
    X shape 上（真机实测会带一块黑矩形）。所以箭头由随包的 Wayland 小程
    fnos-pointer-overlay 用真 ARGB 表面显示，cage 按标题坐标把它放到光标位置
    并保持最上层；这里只负责渲染箭头帧、发坐标和点击反馈动画。
    """

    BASE_W, BASE_H = 64, 80
    HOTSPOT_X, HOTSPOT_Y = 6.0, 5.0
    PRESS_MS = 140
    MAGIC = 0x31504e46
    CMD_FRAME, CMD_POS, CMD_HIDE, CMD_QUIT = 1, 2, 3, 4

    def __init__(self, parent=None):
        super().__init__(parent)
        self._u = 0.0
        self._pm = None
        self._img = None
        self._shown = False
        self._helper = None
        self._queue = None
        self._last_pos = None
        self._last_err = ""
        self._press_t0 = 0.0
        self._anim = QTimer(self)
        self._anim.setInterval(16)
        self._anim.timeout.connect(self._tick_press)

    # ---- 进程与管道
    def _helper_path(self):
        here = os.path.dirname(os.path.abspath(__file__))
        root = os.path.dirname(os.path.dirname(here))
        candidates = (
            "/usr/local/bin/fnos-pointer-overlay",
            os.path.join(root, "app", "bin", "fnos-pointer-overlay"),
            os.path.join(root, "tools", "pointer-overlay", "fnos-pointer-overlay"),
        )
        for path in candidates:
            if os.path.isfile(path) and os.access(path, os.X_OK):
                return path
        return ""

    def _ensure_helper(self):
        p = self._helper
        if p is not None and p.poll() is None:
            return True
        path = self._helper_path()
        if not path:
            if self._last_err != "missing":
                self._last_err = "missing"
                print("[pointer] 找不到 fnos-pointer-overlay，箭头无法显示", flush=True)
            return False
        try:
            p = subprocess.Popen(
                [path], stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                bufsize=0)
        except Exception as exc:  # noqa: BLE001
            if self._last_err != repr(exc):
                self._last_err = repr(exc)
                print("[pointer] 启动箭头浮层失败：%r" % (exc,), flush=True)
            return False
        q = queue.Queue(maxsize=96)
        t = threading.Thread(target=self._writer_loop, args=(p, q),
                             name="pointer-overlay-writer", daemon=True)
        t.start()
        self._helper, self._queue = p, q
        self._last_err = ""
        return True

    @staticmethod
    def _writer_loop(p, q):
        while True:
            item = q.get()
            if item is None:
                break
            hdr, payload = item
            try:
                p.stdin.write(hdr)
                if payload:
                    p.stdin.write(payload)
                p.stdin.flush()
            except Exception:  # noqa: BLE001
                break
        try:
            p.stdin.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            p.wait(timeout=1.0)
        except Exception:  # noqa: BLE001
            try:
                p.terminate()
            except Exception:  # noqa: BLE001
                pass

    def _send(self, cmd, a=0, b=0, payload=None, drop_if_full=False):
        if not self._ensure_helper():
            return False
        item = (struct.pack("<IIII", self.MAGIC, int(cmd),
                            int(a) & 0xffffffff, int(b) & 0xffffffff), payload)
        try:
            if drop_if_full:
                self._queue.put_nowait(item)
            else:
                self._queue.put(item, timeout=0.2)
            return True
        except Exception:  # noqa: BLE001
            return False

    # ---- 渲染
    def _scale(self):
        try:
            scr = QApplication.primaryScreen()
        except Exception:
            scr = None
        h = scr.geometry().height() if scr is not None else 0
        return max(1.0, h / 1080.0) if h > 0 else 1.0

    def _render(self, u):
        w = int(round(self.BASE_W * u))
        h = int(round(self.BASE_H * u))
        pm = QPixmap(w, h)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.scale(u, u)
        path = QPainterPath()
        path.moveTo(6, 5)
        path.lineTo(43, 34)
        path.lineTo(24.5, 36)
        path.lineTo(33, 55)
        path.lineTo(25, 60)
        path.lineTo(16, 41)
        path.lineTo(6, 52)
        path.closeSubpath()
        # 深色描边先画一遍，再填充主体
        p.setPen(QPen(QColor("#162033"), 3.2, Qt.PenStyle.SolidLine,
                      Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(QColor("#162033"))
        p.drawPath(path)
        grad = QLinearGradient(6, 5, 38, 58)
        grad.setColorAt(0.0, QColor("#F8FAFC"))
        grad.setColorAt(0.55, QColor("#E7EFFA"))
        grad.setColorAt(1.0, QColor("#D3E1F4"))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(grad)
        p.drawPath(path)
        # 左上高光细线
        p.setPen(QPen(QColor(255, 255, 255, 150), 1.1, Qt.PenStyle.SolidLine,
                      Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.drawLine(QPointF(9.5, 11.0), QPointF(34.0, 31.5))
        # 箭尾品牌橙点
        p.setPen(QPen(QColor("#FFFFFF"), 0.8))
        p.setBrush(QColor("#F26A3D"))
        p.drawEllipse(QRectF(27.2, 48.8, 4.6, 4.6))
        p.end()
        return pm

    @staticmethod
    def _img_bytes(img):
        return img.constBits().asstring(img.sizeInBytes())

    def _prepare(self):
        u = self._scale()
        if self._pm is not None and abs(u - self._u) < 0.01:
            return False
        self._u = u
        self._pm = self._render(u)
        self._img = self._pm.toImage().convertToFormat(
            QImage.Format.Format_ARGB32_Premultiplied)
        return True

    def _send_frame(self, img):
        payload = self._img_bytes(img)
        self._send(self.CMD_FRAME, img.width(), img.height(), payload)

    def _hotspot(self):
        u = self._u or self._scale()
        return int(round(self.HOTSPOT_X * u)), int(round(self.HOTSPOT_Y * u))

    # ---- 对外接口（与旧 QWidget 版保持一致）
    def show_cursor(self):
        changed = self._prepare()
        if not self._ensure_helper():
            self._shown = True
            return
        self._send_pos(force=True)
        self._send_frame(self._img)
        self._shown = True

    def _send_pos(self, force=False):
        if self._pm is None:
            return
        pos = QCursor.pos()
        hx, hy = self._hotspot()
        x, y = pos.x() - hx, pos.y() - hy
        if not force and self._last_pos == (x, y):
            return
        self._last_pos = (x, y)
        self._send(self.CMD_POS, x, y, drop_if_full=True)

    def sync_position(self):
        if not self._shown:
            return
        self._send_pos(force=False)

    def keep_on_top(self):
        # cage 会把 fnos-pointer-overlay 固定在视图最顶，不需要反复 raise
        pass

    def press_feedback(self, button=1):
        if not self._shown or self._img is None:
            return
        self._press_t0 = time.monotonic()
        if not self._anim.isActive():
            self._anim.start()
            self._tick_press()

    def _tick_press(self):
        if self._img is None:
            self._anim.stop()
            return
        t = (time.monotonic() - self._press_t0) / (self.PRESS_MS / 1000.0)
        if t >= 1.0:
            self._anim.stop()
            self._send_frame(self._img)
            return
        sc = 1.0 - 0.10 * math.sin(math.pi * max(0.0, t))
        img = QImage(self._img.width(), self._img.height(),
                     QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(0)
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        hx, hy = self._u * self.HOTSPOT_X, self._u * self.HOTSPOT_Y
        p.translate(hx, hy)
        p.scale(sc, sc)
        p.translate(-hx, -hy)
        p.drawPixmap(0, 0, self._pm)
        p.end()
        self._send_frame(img)

    def hide(self):
        self._anim.stop()
        self._shown = False
        self._send(self.CMD_HIDE, drop_if_full=True)

    def isVisible(self):
        return self._shown

    def close(self):
        self._anim.stop()
        self._shown = False
        p = self._helper
        if p is None:
            return
        try:
            self._send(self.CMD_QUIT, drop_if_full=True)
            if self._queue is not None:
                self._queue.put(None, timeout=0.2)
        except Exception:  # noqa: BLE001
            pass
        self._helper = None
        self._queue = None


class _PointerSessionController:
    """TV 端全局唯一的指针会话：off / air / pad 互斥 + 租约超时自动收光标。"""

    LEASE_SEC = 8.0
    POS_MS = 16
    RAISE_EVERY = 24
    SWEEP_EVERY = 30

    def __init__(self, host):
        self.host = host
        self.overlay = _CustomCursorOverlay()
        self.hider = _SystemCursorHider()
        self.mode = "off"
        self.sid = ""
        self.last_seen = 0.0
        self._ticks = 0
        self._timer = QTimer(host)
        self._timer.setInterval(self.POS_MS)
        self._timer.timeout.connect(self._tick)
        self._lease = QTimer(host)
        self._lease.setInterval(500)
        self._lease.timeout.connect(self._lease_tick)
        self._active_logged = False

    def _state(self, ok=True, **extra):
        out = {"ok": ok, "t": "pointer_mode",
               "mode": self.mode if self.mode != "off" else "off",
               "cursor_visible": self.mode != "off",
               "sid": self.sid, "version": 2}
        out.update(extra)
        return out

    def _activate(self, mode, sid):
        first = self.mode == "off"
        self.mode = mode
        self.sid = sid
        self.last_seen = time.monotonic()
        if first:
            self.hider.activate()
            try:
                set_unclutter(False)
            except Exception as exc:
                print("[pointer] 停 unclutter 失败：%r" % (exc,), flush=True)
            self.overlay.show_cursor()
            self._timer.start()
            self._lease.start()
            self._ticks = 0
        else:
            self.overlay.show_cursor()
            self.overlay.keep_on_top()
        print("[pointer] 会话开启 mode=%s sid=%s" % (mode, sid), flush=True)

    def _off(self, why=""):
        was = self.mode
        self.mode = "off"
        self.sid = ""
        self.last_seen = 0.0
        self._timer.stop()
        self._lease.stop()
        self.overlay.hide()
        self.hider.deactivate()
        try:
            set_unclutter(True)
        except Exception as exc:
            print("[pointer] 恢复 unclutter 失败：%r" % (exc,), flush=True)
        if was != "off":
            print("[pointer] 会话关闭（%s）" % (why or "off"), flush=True)

    def apply(self, req):
        v = str(req.get("v") or "").strip().lower()
        op = str(req.get("op") or "").strip().lower()
        sid = str(req.get("sid") or "").strip()[:64]
        # 心跳：只续租，不换会话
        if op == "heartbeat":
            want = self._parse_mode(v)
            if self.mode == "off":
                return self._state(ok=False, error="pointer_inactive")
            if sid and self.sid and sid != self.sid:
                return self._state(ok=False, error="stale_session")
            if want and want != self.mode:
                return self._state(ok=False, error="mode_conflict")
            self.last_seen = time.monotonic()
            return self._state()
        if v in ("off", "0", "false", "key", "none", "关闭"):
            if self.mode == "off":
                self._off("")
                return self._state()
            if sid and self.sid and sid != self.sid:
                # 旧会话迟到的 stop 不能关掉当前别人的会话
                return self._state(ok=True, ignored=True)
            self._off("手机关闭")
            return self._state()
        mode = self._parse_mode(v)
        if not mode:
            return self._state(ok=False, error="bad_pointer_mode", v=v)
        # 同一会话的重复 start 直接幂等续租；切模式（air↔pad）保持箭头不闪
        if self.mode == mode and (not sid or not self.sid or sid == self.sid):
            if sid:
                self.sid = sid
            self.last_seen = time.monotonic()
            return self._state()
        if self.mode != "off" and self.sid and sid and self.mode == mode and sid != self.sid:
            pass
        if self.mode != "off" and not sid:
            # 兼容老客户端不带 sid 的切换
            sid = self.sid or secrets.token_hex(6)
        if not sid:
            sid = secrets.token_hex(6)
        self._activate(mode, sid)
        return self._state()

    @staticmethod
    def _parse_mode(v):
        v = str(v or "").strip().lower()
        if v in ("air", "airmouse", "mouse", "飞鼠"):
            return "air"
        if v in ("pad", "touchpad", "on", "1", "true", "触控板"):
            return "pad"
        return ""

    def feedback(self, req):
        try:
            b = int(req.get("b") or 1)
        except (TypeError, ValueError):
            b = 1
        self.overlay.press_feedback(b)
        return {"ok": True, "t": "pointer_feedback", "b": b}

    def _tick(self):
        if self.mode == "off":
            self._timer.stop()
            return
        self.overlay.sync_position()
        self._ticks += 1
        if self._ticks % self.RAISE_EVERY == 0:
            self.overlay.keep_on_top()
        if self._ticks % self.SWEEP_EVERY == 0:
            self.hider.sweep()

    def _lease_tick(self):
        if self.mode == "off":
            self._lease.stop()
            return
        if time.monotonic() - self.last_seen > self.LEASE_SEC:
            self._off("租约超时")

    def shutdown(self):
        try:
            self._timer.stop()
            self._lease.stop()
            self.overlay.close()
            if self.mode != "off":
                self._off("启动器退出")
            else:
                self.hider.deactivate()
        except Exception:
            pass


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
            hint = ElevatedOsd(self, pad="18px 46px")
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
            hint = ElevatedOsd(self, pad="18px 46px")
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
        # 她平时优先在格子以外走动；即使经过磁贴区域，透明叠加层也在最上层，
        # 不会被磁贴挡住，也不会用不透明底图盖掉磁贴内容。
        QTimer.singleShot(400, self._sync_pet_obstacles)

    # ---- 应用列表页（6 列 + 分页：尺寸与条目数无关）
    def _build_listpage(self, conf):
        listpage = QWidget()
        apply_tv_background(listpage)      # 与首页同一张背景图、同一画法
        lv = QVBoxLayout(listpage)
        # 第二页只放原生应用（+ 语音助手固定入口）：旧网页入口、插件挂件都
        # 不进第二页；已安装原生应用由面板自动同步进清单。
        _catalog = [a for a in filter_available(conf["apps"])
                    if str(a.get("type") or "").strip().lower() == "native"] \
            + [dict(VOICE_APP)]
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
    """遥控器/键盘按键入口：纯原生桌面只操作首页/全部应用页。"""

    def eventFilter(self, obj, event):
        return self._handle_key(event)

    def _handle_key(self, event):
        """按键处理主体。由 TVApplication.notify() 调用（见类注释）。"""
        et = event.type()
        if et not in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            return False
        self._note_activity()
        now = time.monotonic()
        self._screen_probe_at = now
        if getattr(self, "_screen_blanked", False) or screen_blanked_now():
            self._screen_apply(False)
        if getattr(self, "_forwarding_key", False):
            if time.monotonic() - getattr(self, "_forwarding_at", 0) > 0.5:
                self._forwarding_key = False
            else:
                return True
        key = event.key()
        name = Qt.Key(key).name if key in Qt.Key.__members__.values() else str(key)

        # ---------- KeyRelease：用于方向键长按检测 ----------
        if et == QEvent.Type.KeyRelease:
            return self._handle_key_release(event, key)
        if et != QEvent.Type.KeyPress:
            return False

        # ---------- 输入归属：交接窗口 + 自动重复 ----------
        if now < getattr(self, "_input_guard_until", 0.0):
            nav_keys = (Qt.Key.Key_Up, Qt.Key.Key_Down,
                        Qt.Key.Key_Left, Qt.Key.Key_Right)
            if event.isAutoRepeat():
                self._input_guard_until = min(
                    now + 0.25,
                    max(getattr(self, "_input_guard_cap", 0.0), now + 0.25))
            elif (key in nav_keys
                  and now >= getattr(self, "_input_guard_nav_until", 0.0)):
                pass
            else:
                if now - getattr(self, "_guard_log_at", 0.0) > 1.0:
                    self._guard_log_at = now
                    print("[tv] 交接窗口内忽略按键：%s" % name, flush=True)
                return True
        if event.isAutoRepeat():
            if key in OK_KEYS or key in ESC_KEYS or key in MENU_KEYS:
                if now - getattr(self, "_repeat_log_at", 0.0) > 1.0:
                    self._repeat_log_at = now
                    print("[tv] 忽略自动重复的提交键：%s（一次按键只算一次动作）"
                          % name, flush=True)
                return True
            if (key in (Qt.Key.Key_Up, Qt.Key.Key_Down,
                        Qt.Key.Key_Left, Qt.Key.Key_Right)
                    and self.page_name() in ("home", "list")):
                if (now - getattr(self, "_nav_repeat_at", 0.0)
                        < getattr(self, "NAV_REPEAT_MIN", 0.18)):
                    return True
                self._nav_repeat_at = now

        # 语音输入是临时模态：录音/识别期间按键结束或取消。
        vm = getattr(self, "_voice_mode", "idle")
        if vm == "answer":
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
            self._voice_reset()
        if key == Qt.Key.Key_F8:
            self._voice_toggle()
            return True

        try:
            self._key_press_at[key] = time.monotonic()
        except Exception:
            pass
        held = getattr(self, "_keys_held", None)
        if held is not None:
            held.add(key)
        if self.counters.get(name, 0) < 10 ** 9:
            self.counters[name] = self.counters.get(name, 0) + 1
        if getattr(self, "exit_confirming", False) and key not in (
                Qt.Key.Key_Escape, Qt.Key.Key_Back):
            self._exit_confirm_cancel()

        action = route_key(self.page_name(), key, event.modifiers())
        self.last_action = action.name
        try:
            self._key_action_at[key] = time.monotonic()
        except Exception:
            pass
        if IS_DEBUG and action is not Action.PASS:
            print("[key] %s -> %s (page=%s)" % (name, action.name,
                                               self.page_name()),
                  file=sys.stderr, flush=True)
        if action is Action.PASS:
            return False
        self._run(action, event)
        return True

    def _handle_key_release(self, event, key):
        if event.isAutoRepeat():
            return True
        held = getattr(self, "_keys_held", None)
        if held is not None:
            held.discard(key)
        if key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            was_active = (self._long_press_timer.isActive()
                          or self._long_repeat_timer.isActive())
            self._long_press_timer.stop()
            self._long_repeat_timer.stop()
            self._long_press_key = None
            if was_active:
                return True
        self._release_fallback(key, event)
        return False

    NAV_FALLBACK_KEYS = (
        Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Left, Qt.Key.Key_Right,
        Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Escape, Qt.Key.Key_Back,
        Qt.Key.Key_Space, Qt.Key.Key_PageDown, Qt.Key.Key_PageUp,
    )
    KEY_DEDUPE_SECONDS = 0.6
    NAV_REPEAT_MIN = 0.18

    def _page_click_active(self):
        return

    def _release_fallback(self, key, event):
        now = time.monotonic()
        if now < getattr(self, "_input_guard_until", 0.0):
            return
        if now - self._key_press_at.get(key, 0.0) < self.KEY_DEDUPE_SECONDS:
            return
        if now - self._key_action_at.get(key, 0.0) < self.KEY_DEDUPE_SECONDS:
            return
        if key not in self.NAV_FALLBACK_KEYS:
            return
        if key in OK_KEYS or key in ESC_KEYS or key in MENU_KEYS:
            return
        try:
            if not (self.isActiveWindow() or QApplication.activeWindow() is self):
                return
        except (RuntimeError, AttributeError):
            pass
        try:
            action = route_key(self.page_name(), key,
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
        if action is Action.FOCUS_PREV:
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

    def _on_long_press(self):
        self._long_press_key = None

    def _on_long_repeat(self):
        self._long_repeat_timer.stop()

    def _seek_step(self, key):
        pass

    def _ask_page(self, action, cb=None):
        if cb:
            cb("NOT")

    def _open_menu(self):
        if self.page_name() in ("home", "list"):
            self.show_list()

    def _navigate(self, direction):
        return

    def _navigate_left_right(self, key):
        return

    def _seek_forward(self):
        return

    def _seek_backward(self):
        return

    def keyPressEvent(self, ev):
        super().keyPressEvent(ev)


class NativeAppMixin:
    """原生应用启动/退出/幕布/后端依赖与返回键栈。"""

    # ---- 页面切换
    def _open_plugin(self, app, idx):
        """打开插件磁贴。纯原生模式仅支持 kind=native 页；web 页不再支持。"""
        pid = str(app.get("plugin") or "")
        host = self._ensure_plugin_host()
        man = {}
        try:
            ent = (host.workers.get(pid).entry if host else None) or {}
            man = ent.get("manifest") or {}
        except (AttributeError, KeyError):
            man = {}
        pages = man.get("pages") or []
        native = next((p for p in pages if p.get("kind") == "native"), None)
        if native:
            base = str(man.get("_dir") or app.get("dir") or "")
            cmd = os.path.join(base, native["cmd"]) if base else ""
            if cmd and os.path.isfile(cmd):
                self._launch_native({"name": app.get("name") or pid, "cmd": cmd})
                return False
        on_ok = (man.get("on_ok") or {}) if isinstance(man, dict) else {}
        if host is not None:
            host.action(pid, str(on_ok.get("name") or "ok"))
        if not on_ok:
            self._plugin_toast("%s 是纯数据挂件" % (app.get("name") or pid)
                               if not pages else "插件仅支持原生页面")
        return False

    def open_app(self, idx):
        if not (0 <= idx < len(self.urls)):
            return
        catalog = getattr(self, "catalog", [])
        app = catalog[idx] if 0 <= idx < len(catalog) else None
        if isinstance(app, dict) and app.get("type") == "voice":
            self._voice_active_name = self._active_window_name()
            self._voice_start()
            return
        self._current_app_name = str(app.get("name") or "") if isinstance(app, dict) else ""
        if isinstance(app, dict) and app.get("type") == "plugin":
            self._open_plugin(app, idx)
            return
        if isinstance(app, dict) and app.get("type") == "native":
            if getattr(self, "_native_proc", None) is not None:
                self._switch_from_native(idx, app)
                return
            self._launch_native(app)
            return
        # 纯原生模式：网页/未登记的入口一律忽略
        self._show_native_hint("仅支持原生应用")

    def closeEvent(self, ev):
        """退出电视桌面/会话时，先收掉子应用和 mpv，绝不留后台播放。"""
        try:
            ptr = getattr(self, "_pointer", None)
            if ptr is not None:
                ptr.shutdown()
        except Exception:
            pass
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

    def _switch_from_native(self, idx, app):
        """原生应用在前台时切到另一个应用：先收掉原生进程，退出后再打开目标。

        不能直接走 open_app 后半段：原生应用接管前台时启动器已经 hide()，
        只 setCurrentWidget 不会让窗口显示出来。这里先盖幕布把启动器抬到
        前台，再终止原生进程树；_native_finished 收尾后按 _pending_open_idx
        继续 open_app，期间不露桌面首页。
        """
        proc = getattr(self, "_native_proc", None)
        if proc is None:
            return False
        name = str(app.get("name") or "") if isinstance(app, dict) else ""
        self._pending_open_idx = int(idx)
        print("[tv] 切换应用：先终止前台原生应用，再打开 %s" % (name or idx),
              flush=True)
        self._show_curtain(name or "应用")
        try:
            self.show()
            self.raise_()
            self.activateWindow()
            self.enter_kiosk()
        except (RuntimeError, AttributeError):
            pass
        self._guard_input(0.6, "切换应用")
        try:
            pid = int(proc.processId())
        except (TypeError, ValueError, AttributeError):
            pid = 0
        if pid > 0:
            self._kill_tree(pid, signal.SIGTERM)
        else:
            try:
                proc.terminate()
            except Exception:
                pass
        # 正常由 QProcess.finished -> _native_finished 收尾；不响应时兜底强杀
        QTimer.singleShot(1800, lambda p=proc: self._force_stop_for_switch(p))
        return True

    def _force_stop_for_switch(self, proc):
        if getattr(self, "_native_proc", None) is not proc:
            return
        try:
            pid = int(proc.processId())
            if pid > 0:
                self._kill_tree(pid, signal.SIGKILL)
            try:
                proc.kill()
            except Exception:
                pass
            print("[tv] 切换应用：原生应用未响应，已强制结束", flush=True)
        except Exception:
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
        self._pending_open_idx = None
        self._current_app_name = native_display_name(app.get("name"), cmd)
        self._native_title = ""
        # 黑幕必须第一个盖上去：下面的收尸、切页、特别是 enter_playback_mode()
        # 的 xrandr 切模式都是阻塞调用（4K30 下能花几百毫秒）。以前幕布放在它们
        # 后面，语音指令先在 _voice_launch_cmd 里把语音浮层收掉，再等 xrandr
        # 返回才盖幕布 —— 这段空档桌面首页就整屏露出来了（音乐启动闪一回桌面）。
        self._show_curtain(app.get("name") or "")
        try:
            self._overlay_stop_quiet()
        except Exception:
            pass
        # 进新应用前先收尸：上一轮（或更早）留下的孤儿窗口必须清掉。
        # 不清的话，hide() 的瞬间那张旧窗口就露出来了（「闪一下红果首页」），
        # 而且单实例的应用会以为「已经有一个实例在跑」直接退出，永远进不去。
        self._reap_stale_native("进新应用前")
        _bp = int(app.get("backend_port") or 0)
        if not _bp and "fnos-tv-album-native" in cmd:
            _bp = C_PORTS.ALBUM
        if not _bp and "fnos-tv-files-native" in cmd:
            _bp = C_PORTS.FILES
        if not _bp and "fnos-tv-live-native" in cmd:
            # 直播后端进程和原生窗口并行起：先发一条 --no-block 的 systemctl
            # start 让 systemd 立刻拉起 Python 服务，随后马上 QProcess 起
            # live_native；原生界面初始化和后端加载重叠，省掉串行等端口的
            # 时间。native 侧 ensure_backend 仍会兜底等待端口就绪。
            self._prewarm_backend(C_PORTS.LIVE)
        if _bp:
            try:
                self._ensure_backend(_bp)
            except Exception as _exc:
                print("[tv] 启动后端 :%d 失败：%r" % (_bp, _exc), flush=True)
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
        state = mpv_idle_active(pid)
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
            if proc is getattr(self, "_native_proc", None):
                track = parse_music_voice_title(text)
                if track:
                    self._current_app_name = "音乐TV"
                    self._native_title = track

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
        pending_idx = getattr(self, "_pending_open_idx", None)
        self._pending_open_idx = None
        self._native_proc = None
        self._native_cmd = self._current_app_name = ""
        self._native_title = ""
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
        if (isinstance(pending_idx, int)
                and 0 <= pending_idx < len(getattr(self, "urls", ()) or ())):
            print("[tv] 原生应用已退出，继续打开待切换应用 #%d" % pending_idx,
                  flush=True)
            self.open_app(pending_idx)

    def go_back(self):
        """Esc/Back：列表页回主页；纯原生模式下没有桌面内网页层级。"""
        cur = self.stack.currentWidget()
        if cur is self.listpage:
            self.stack.setCurrentWidget(self.home)
            self._restore_home_focus()
            return

    def _on_web_back_checked(self, res):
        return

    def _go_back_from_root(self):
        return

    def _web_back_stays_in_app(self):
        return False

    def _go_back_now(self):
        self.go_back()

    def _exit_app_to_home(self):
        """回到主页（纯原生：仅重建首页焦点并收尸）。"""
        self._current_app_name, self._web_status, self._native_title = "", None, ""
        self.stack.setCurrentWidget(self.home)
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

    def _prewarm_backend(self, port):
        """异步踢一下用户后端单元，不等待端口就绪（仅用于直播启动重叠）。"""
        unit = side_unit_name(port)
        if not unit or port_open(port):
            return
        spec = LOCAL_BACKENDS.get(int(port or 0))
        if not spec or not os.path.isfile(os.path.join(spec[0], spec[1])):
            return
        env = dict(os.environ)
        env.setdefault("XDG_RUNTIME_DIR", "/run/user/%d" % os.getuid())
        try:
            subprocess.run(["systemctl", "--user", "start", "--no-block", unit],
                           env=env, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=3)
        except Exception:
            pass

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
        """当前是否真的在播媒体：原生应用 mpv / 播放器 mpv / 网页 video。

        「进程活着」不等于「正在播」：音乐TV 停在首页时 mpv 也是 idle，旧实现
        把任何原生应用都当在播，结果进入应用后屏幕永不息屏。现在原生应用和
        播放器都问各自 mpv JSON IPC 的真实状态（idle/pause/eof/core-idle）；
        返回 None 表示暂时问不到，本轮不判定。
        """
        proc = getattr(self, "_native_proc", None)
        if proc is not None:
            try:
                pid = int(proc.processId())
            except (TypeError, ValueError, AttributeError):
                pid = 0
            return native_proc_playing(pid) if pid > 0 else None
        nat = getattr(self, "_native", None)
        if nat is not None:
            for obj in (nat, getattr(nat, "_overlay", None)):
                if obj is None or not getattr(obj, "active", False):
                    continue
                sock = str(getattr(obj, "_sock", "") or "")
                return mpv_playing_sock(sock) if sock else None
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
            if getattr(self, "_native_proc", None) is not None:
                return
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
            if playing is None:
                return                      # 还没问到，先不决定
            if playing:
                self._media_playing_at = time.monotonic()
                self._screen_apply(False)
                return
            if idle is None:
                return                      # 拿不到 X 空闲，宁可不关
            # 看完视频/听完歌后，空闲要从「播放停止」重新算，而不是沿用
            # 播放期间攒下的 X 空闲；否则一暂停/播完就被立刻关屏。
            last_play = getattr(self, "_media_playing_at", 0.0)
            if last_play:
                idle = min(int(idle), int(max(0.0, time.monotonic() - last_play) * 1000))
            # 排障：touch /tmp/fnos-tv-screen-debug，就每 10 秒打一行判定依据
            if os.path.exists("/tmp/fnos-tv-screen-debug"):
                print("[tv] screen tick sec=%s playing=%r idle=%r (x=%r ui=%r)"
                      % (sec, playing, idle, xidle, uii), flush=True)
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
    """纯原生模式占位：桌面不再内嵌 Web 视图或 Chromium 运行时。"""

    def _blank_web(self):
        return

    def _web_destroy(self):
        return

    def _web_surface_hide(self):
        return

    def _web_surface_show(self):
        return

    def _web_recreate(self):
        return

    def _software_present_tick(self):
        self.repaint()

    def _web_back(self):
        return

    def _nudge_web_repaint(self):
        return

    def _show_native_hint(self, text, ms=2500):
        try:
            self._native_hint.flash(text, ms, y_ratio=0.78)
        except (RuntimeError, AttributeError):
            try:
                self.exit_hint.flash(text, ms)
            except (RuntimeError, AttributeError):
                pass

    def _is_tv_key_page(self):
        return False

    def _is_film_page(self, url=None):
        try:
            u = url or ((getattr(self, "web", None).url()) if getattr(self, "web", None) is not None else None)
            if u is None or not u.isValid():
                return False
            host = u.host() or ""
            path = u.path() or ""
            return host == getattr(self, "nas_host", "") and (
                path.startswith("/v/") or path == "/v")
        except (AttributeError, RuntimeError):
            return False

    def _is_tv_live_page(self, url=None):
        try:
            u = url or ((getattr(self, "web", None).url()) if getattr(self, "web", None) is not None else None)
            if u is None or not u.isValid():
                return False
            return ((u.host() or "") == "127.0.0.1"
                    and u.port() == C_PORTS.LIVE)
        except (AttributeError, RuntimeError):
            return False

    def _is_tv_album_page(self, url=None):
        try:
            u = url or ((getattr(self, "web", None).url()) if getattr(self, "web", None) is not None else None)
            if u is None or not u.isValid():
                return False
            return ((u.host() or "") == "127.0.0.1"
                    and u.port() == C_PORTS.ALBUM)
        except (AttributeError, RuntimeError):
            return False

    def _album_url_is_album(self, url):
        try:
            return url.isValid() and url.port() == C_PORTS.ALBUM
        except AttributeError:
            return False

    def _apply_ui_zoom(self):
        return

    def _app_focus(self, ok=False):
        return

    def _on_load_finished(self, ok=False):
        self.loading = False

    def _scan_broken_video(self):
        return

    def _on_scan_result(self, txt):
        return

    def _grab_player_back(self, on):
        return

    def _player_back_pressed(self, ev=None):
        return False

    def _sample_active_tag(self, cb=None):
        if cb:
            cb("")

    def enter_kiosk(self):
        """kiosk 窗口 = 无边框普通窗口铺满屏幕（不用 fullscreen 状态）。"""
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

    def _kiosk_focus_tick(self):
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
            if active == wid and wid:
                return
            if active is None:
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
        if not hasattr(self, "_last_geo_wh"):
            self._last_geo_wh = (self.width(), self.height())
        w0, h0 = self._last_geo_wh
        if (abs(self.width() - w0) > max(w0, self.width()) * 0.05 or
                abs(self.height() - h0) > max(h0, self.height()) * 0.05):
            self._last_geo_wh = (self.width(), self.height())
            QTimer.singleShot(600, self._rebuild_pages_for_new_size)

    def _apply_conf_live(self):
        """应用清单变更后就地更新首页卡片。"""
        conf = load_conf()
        nas = detect_nas_url(conf["nas_url"])
        self._home_conf = conf
        self._home_nas = nas
        live_catalog = filter_available(conf["apps"])
        old_catalog = getattr(self, "catalog", [])
        self.catalog = live_catalog
        self._sync_plugin_host(live_catalog)
        self.urls = [_app_entry_url(a, nas) for a in live_catalog]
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

    def _asr_prewarm(self):
        """录音一开始就通知识别服务加载模型（冷启动默认下开机不占内存）。

        后台重试几次，避免刚拉起服务时 socket 尚未就绪漏掉预热；不阻塞界面。
        """
        def _send():
            for _ in range(12):
                try:
                    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                        sock.settimeout(0.3)
                        sock.connect(ASR_SOCKET)
                        sock.sendall(b'{"t":"warm"}\n')
                        return
                except OSError:
                    time.sleep(0.15)
        threading.Thread(target=_send, daemon=True).start()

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
                    self._voice_start()
                elif payload.startswith("text:"):
                    # 手机录的音，识别成文字之后走这里：TV 上没有麦克风，录音端在手机，
                    # 意图解析和执行仍复用这一套，别在别处再写一遍。
                    text = " ".join(payload[5:].split())
                    if text:
                        self._voice_mode = "done"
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
        "pointer_feedback": "media",
        "home": "ui",
        "open": "ui",
    }

    def _ctl_apply(self, req):
        """手机遥控控制口：按动作名分到对应业务域处理函数。"""
        t = str(req.get("t") or "")
        group = self._CTL_ACTION_GROUPS.get(t)
        if group is None:
            return {"ok": False, "error": "unknown_type", "t": t}
        if group != "state": self._note_activity()  # 只读 state/pet_state/plugin_state 轮询不算操作，避免息屏被反复清零
        return getattr(self, "_ctl_actions_" + group)(req, t)

    def _ctl_actions_state(self, req, t):
        """状态/自检类：桌面与子服务状态、宠物姿态与挂件、插件磁贴。"""
        if t == "state":
            # native 以前读的是 self._native_proc —— 这个属性根本不存在，于是
            # 一直在播也报 false，排查语音问题时被这个假信号带偏过。
            return {"ok": True, "page": self.page_name(),
                    "status": tv_status_snapshot(self),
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
            self._voice_start()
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
            self._asr_prewarm()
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
            # 全局唯一指针会话：air（飞鼠）/ pad（触控板）/ off 三者互斥，
            # 箭头显隐、系统光标收起、unclutter 启停全部由控制器统一负责。
            ctl = getattr(self, "_pointer", None)
            if ctl is None:
                return {"ok": False, "error": "pointer_unavailable"}
            return ctl.apply(req)
        if t == "pointer_feedback":
            ctl = getattr(self, "_pointer", None)
            if ctl is None:
                return {"ok": False, "error": "pointer_unavailable"}
            return ctl.feedback(req)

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
        self._pending_open_idx = None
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

    def _voice_start(self):
        """启动一次录音，识别结果进入语音指令分发。"""
        if self._voice_proc is not None:
            if self._voice_mode == "listening":
                self._voice_finalize()
            return
        # 开口 = 有人在场，先把屏幕叫回来。按语音键、手机推文本两条路
        # 都从这里进，一处挡住就全覆盖；否则黑屏时说完话屏幕还是黑的，
        # 「语音唤不醒桌面」就是这么来的。
        self._screen_wake("语音")
        if not os.path.isfile(VOICE_SCRIPT):
            self._voice_mode = "error"
            self._voice_show("语音服务未安装",
                             "缺少 %s，请重新安装桌面应用。" % VOICE_SCRIPT,
                             "按任意键关闭", "error")
            self._voice_hide.start(3000)
            return
        # 识别服务不在就先拉起来，再通知识别服务预热模型：录音要 1.2~3 秒，
        # 模型加载和收音并行跑，等录音结束基本准备好了。拉不起来也不影响，
        # 识别请求会自行加载兜底。
        try:
            self._asr_ensure()
        except Exception as exc:
            print("[tv] 常驻识别服务检查失败：%r" % (exc,), flush=True)
        self._asr_prewarm()
        self._voice_mode = "listening"
        self._voice_buffer = ""
        self._voice_started = time.monotonic()
        print("[voice] 开始录音 page=%s" % (self.page_name(),), flush=True)
        wake_mode = bool(getattr(self._voice_wake, False))
        if wake_mode:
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
            self._voice_start()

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

    def _voice_app_names(self):
        return [str(a.get("name") or "").strip()
                for a in getattr(self, "catalog", []) or []
                if isinstance(a, dict) and a.get("type") != "voice"]

    def _voice_exact_app(self, text):
        """明确「打开/看 + 应用名」或整句就是应用名，返回应用名。

        标点/空白/全角归一和包含匹配统一放 fnos_tv_voice_intent，ASR 带
        句号（「打开相册。」）也不会漏成当前应用里的搜索词。
        """
        if voice_intent is None or not hasattr(voice_intent, "match_app_command"):
            return ""
        return voice_intent.match_app_command(text, self._voice_app_names())

    def _voice_match_app(self, text):
        """非明确打开句的兜底应用名匹配（parse 为 video/none 时）。"""
        if voice_intent is None or not hasattr(voice_intent, "match_app"):
            return ""
        return voice_intent.match_app(text, self._voice_app_names())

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
            self._pending_open_idx = None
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


class SessionLoginMixin:
    """启动阶段用纯 Python 预登录 NAS 并写入相册会话缓存。"""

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
        """只读纯 Python 登录落盘的 cookie 缓存，不碰浏览器/CDP。"""
        try:
            with open(self.ALBUM_COOKIE_CACHE, encoding="utf-8") as fh:
                ck = fh.read().strip()
            return ("ost=" in ck) or ("osrt=" in ck)
        except OSError:
            return False

    def _splash(self, text):
        try:
            self._splash_lbl = getattr(self, "_splash_lbl", None)
            if self._splash_lbl is None:
                lbl = QLabel(self.central)
                lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                lbl.setStyleSheet(
                    "background:#101720;color:#d8e4f0;font-size:28px;")
                lbl.setGeometry(self.central.rect())
                self._splash_lbl = lbl
            self._splash_lbl.setText(text or "")
            self._splash_lbl.raise_()
            self._splash_lbl.show()
        except (RuntimeError, AttributeError):
            pass

    def _splash_done(self):
        try:
            lbl = getattr(self, "_splash_lbl", None)
            if lbl is not None:
                lbl.hide()
                lbl.deleteLater()
                self._splash_lbl = None
        except (RuntimeError, AttributeError):
            pass

    def _boot_login(self):
        """后台纯 Python 预登录相册会话（不创建任何 WebEngine 对象）。"""
        if getattr(self, "_boot_login_thread", None) is not None and \
                self._boot_login_thread.is_alive():
            return
        self._boot_login_thread = threading.Thread(
            target=self._boot_login_worker, name="boot-login", daemon=True)
        self._boot_login_thread.start()

    def _boot_login_worker(self):
        try:
            creds = self._album_creds()
            if not creds:
                return
            for cand in ("/usr/local/bin/fnos-tv-album",
                         os.path.dirname(os.path.abspath(__file__))):
                if os.path.isdir(cand) and cand not in sys.path:
                    sys.path.insert(0, cand)
            # 显式调用已允许的纯 Python 登录实现；不 import album_client，
            # 也不在启动器里引入新的 legacy 依赖边。
            from fnos_login import login as _fnos_login
            ck = _fnos_login(self.nas_url, creds[0], creds[1], timeout=10.0)
            ok = bool(ck and "ost=" in ck)
            if ok:
                _p = self.ALBUM_COOKIE_CACHE
                os.makedirs(os.path.dirname(_p), exist_ok=True)
                _tmp = _p + ".part"
                with open(_tmp, "w", encoding="utf-8") as _fh:
                    _fh.write(ck)
                os.chmod(_tmp, 0o600)
                os.replace(_tmp, _p)
                print("[tv] 相册纯 Python 预登录成功", flush=True)
            else:
                print("[tv] 相册纯 Python 预登录失败（无 ost）", flush=True)
        except Exception as exc:
            print("[tv] 相册纯 Python 预登录异常：%r" % (exc,), flush=True)

    def _boot_login_page_fallback(self):
        return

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
        """整窗硬重绘：先把旧一帧彻底擦掉，再让宠物整块重画并保持置顶。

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
                pet.invalidate_bg()       # 透明层也要整块重画，避免残留旧帧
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

    # 插件事件从宿主线程来（每个插件一个线程），那些线程同样没有事件循环：
    # 用 QTimer.singleShot(0, ...) 排队，回调永远不会被派发。症状是
    # 「宠物拿不到帧」「toast/speak/open 静默失效」，日志里却一切正常。
    _plugin_evt = pyqtSignal(str, str, object)

    def __init__(self, conf, nas_url):
        super().__init__()
        self.nas_url = nas_url
        self._plugin_evt.connect(self._plugin_event_ui)
        # 相册凭据/cookie 缓存跟随当前会话用户，而不是写死 tvuser
        _tv_home = _tv_session_home()
        self.ALBUM_CRED_FILE = os.path.join(
            _tv_home, ".cache", "fnos-tv-album", "credentials.json")
        self.ALBUM_COOKIE_CACHE = os.path.join(
            _tv_home, ".cache", "fnos-tv-album", "cookies.txt")
        self.nas_host = _nas_host(nas_url)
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

        # 中央容器：stack 撑满布局。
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
        """纯原生模式：不创建 WebEngine profile/page/view，也没有隐藏预热页。"""
        self.profile = None
        self.page = None
        self.web = None
        self.loading = False
        self.web_active_tag = ""
        self._app_entry_url = ""
        self._native_hint = ElevatedOsd(self, pad="14px 34px")
        self._native_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._native_hint.setStyleSheet(
            "QLabel{background:rgba(0,0,0,175);color:#fff;font-size:%dpx;"
            "border-radius:14px;padding:22px 40px;}" % font_px_role("subtitle", self))
        self._native_hint.hide()
        self._native_hint_timer = QTimer(self)
        self._native_hint_timer.setSingleShot(True)
        self._native_hint_timer.timeout.connect(self._native_hint.hide)
        # ---- 切原生应用时的幕布 ----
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
            "color:#9aa4ad;font-size:%dpx;background:transparent;"
            % font_px_role("subtitle", self))
        _clay.addWidget(self._curtain_label)
        self._curtain.hide()
        self._curtain_ticks = 0
        self._curtain_timer = QTimer(self)
        self._curtain_timer.setInterval(120)
        self._curtain_timer.timeout.connect(self._curtain_tick)
        self._vis_guard = QTimer(self)
        self._vis_guard.setInterval(2000)
        self._vis_guard.timeout.connect(self._vis_guard_tick)
        self._vis_guard.start()
        # 相册会话预热改在后台线程调用 album_client.prewarm_session（纯 Python）
        QTimer.singleShot(8000, self._boot_login)

    def _init_overlays(self):
        """退出确认、音量 OSD 与静音角标。"""
        self._pointer = _PointerSessionController(self)
        self._last_activity_at = time.monotonic()
        # 「双击返回退出应用」状态机
        self.exit_confirming = False
        self.exit_hint = ElevatedOsd(self, pad="24px 48px")
        self._exit_confirm_t0 = 0.0
        # 审计 #3：提示条 2 秒自动取消。此前没有任何隐藏机制，
        # 用户按一次返回后不动，提示条会永久挂在屏幕中央。
        self._exit_confirm_timer = QTimer(self)
        self._exit_confirm_timer.setSingleShot(True)
        self._exit_confirm_timer.timeout.connect(self._exit_confirm_cancel)
        self.exit_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.exit_hint.setStyleSheet(
            "QLabel{background:rgba(0,0,0,170);color:#fff;font-size:%dpx;"
            "border-radius:14px;padding:30px 56px;}"
            % font_px_role("subtitle", self))
        self.exit_hint.hide()
        self.exit_hint.setGeometry(self.central.rect())

        # 音量 OSD 提示：按音量加减键时屏幕中央显示当前音量，2秒后自动消失。
        # 2.7.202：改用全应用统一的 VolumeCard（圆角卡片+橙色进度条，居中），
        # 与音乐TV/直播/影视TV 同一实现；旧包回退 ElevatedOsd。
        if _VolumeCard is not None:
            self._volume_osd = _VolumeCard(None, top_level=True)
        else:
            self._volume_osd = ElevatedOsd(self)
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
        self.setStyleSheet("QMainWindow{background:#141518;}")

        if self.tile_btns:
            self._home_focus_set(0)

        # 唯一入口：应用级事件过滤器。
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
        if cur is getattr(self, "listpage", None):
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

    为什么需要它：截图只能证明「画面变了」，证明不了焦点归属、stack 索引
    这些状态；而这些恰恰是「焦点丢失」类 bug 的判据。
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
        # 纯原生模式没有网页 DOM 可采样
        return

    def _payload(self):
        w = self.win
        return {
            "pid": os.getpid(),
            "version": VERSION,
            "page": w.page_name(),
            "stack": w.stack.currentIndex(),
            "focus": w.focus_name(),
            "apps": len(w.urls),
            "tiles": len(w.tile_btns),
            "list_items": len(w.list_btns),
            "url": "",
            "injected": False,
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

# 显示模式相关函数已拆到 fnos_tv_launcher_display.py，通过顶部显式导入使用。



# 音频辅助拆到显式模块 fnos_tv_launcher_audio.py（标准库 + 契约状态 + 进程模块 _tool）。
from fnos_tv_launcher_audio import (
    ANALOG_PROFILE,
    HDMI_PROFILE,
    JACK_SETTLE_SEC,
    PLAY_GUARD_SEC,
    PROFILE_LOCK_SEC,
    SINK_REBUILD_MAX,
    SINK_REBUILD_MIN_SEC,
    _AUDIO_NULL_RESTART_AT,
    _JACK_CACHE,
    _JACK_IGNORE,
    _LAST_PLAY_AT,
    _LAST_PLAY_SINK,
    _PROFILE_LOCK_UNTIL,
    _SINK_REBUILD,
    _analog_jack_plugged,
    _analog_jack_state,
    _analog_jack_switches,
    _audio_playing_sink,
    _best_sink_by_priority,
    _eld_connected_cards,
    _expected_sink,
    _has_physical_audio_card,
    _is_junk_sink,
    _jack_user_wants_analog,
    _manual_sink_conf,
    _move_sink_inputs,
    _pactl_ok,
    _parse_cards,
    _parse_sinks,
    _physical_audio_card_ids,
    _port_available,
    _profile_target,
    _rebuild_sink,
    _recently_playing,
    _should_restart_for_null_sink,
    _sink_index_map,
    _sink_missing,
    ensure_audio,
    ensure_audio_profiles,
    restart_audio_server,
)


def main():
    global SOFTWARE_RENDER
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
    # DRI_PRIME 用 PCI 地址指定显示卡，mpv 等子进程继承。
    _sw_display = False
    try:
        from vaapi_gpu import display_env, select_decoder
        for _k, _v in display_env().items():
            os.environ[_k] = _v
        _dec = select_decoder()
        _sw_display = bool(_dec.get("software"))
        for _k, _v in (_dec.get("env") or {}).items():
            os.environ[_k] = _v
        print("[tv] 显示 GPU：%s；解码：%s；DRI_PRIME=%s"
              % (_dec.get("label"), _dec.get("hwdec"), os.environ.get("DRI_PRIME", "默认")),
              flush=True)
    except Exception as _exc:
        print("[tv] 显示 GPU 选择失败（继续默认）：%r" % (_exc,), flush=True)

    # 原生应用运行在 XWayland/cage 软件合成上：标记给直播等原生应用，
    # 让它们对原生子窗口浮层走异步 remap 兜底，避免新帧不提交到屏幕。
    SOFTWARE_RENDER = _sw_display or not bool(conf.get("hwaccel", True))
    if SOFTWARE_RENDER:
        os.environ["FNOS_TV_SOFTWARE_RENDER"] = "1"
    else:
        os.environ.pop("FNOS_TV_SOFTWARE_RENDER", None)

    # 电视桌面不需要输入法（应用内的输入界面由应用自己绘制）：把 IM 环境变量摘掉，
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

    # 音频热插拔全走事件（PulseAudio subscribe + 内核 udev + evdev 插孔开关），
    # 不设周期轮询。启动时先按当前设备选一次，之后插拔立即在后台线程复核。
    try:
        import tv_audio_devices as _tad
    except Exception:                       # noqa: BLE001
        _tad = None
    _audio_lock = threading.Lock()
    _audio_pending = {"reason": ""}
    _audio_worker = {"on": False}
    _audio_snap = {"at": _tad.snapshot() if _tad else {}}

    def _audio_apply(reason=""):
        with _audio_lock:
            if reason:
                _audio_pending["reason"] = reason
            if _audio_worker["on"]:
                return
            _audio_worker["on"] = True

        def _work():
            while True:
                with _audio_lock:
                    why = _audio_pending["reason"]
                    _audio_pending["reason"] = ""
                try:
                    if why:
                        print("[tv] %s" % why, flush=True)
                    ensure_audio()
                    if why and _tad:
                        now = _tad.snapshot()
                        _audio_snap["at"] = now
                        sink = now.get("default_sink") or ""
                        desc = next((i.get("desc") or "" for i in now.get("sinks") or []
                                     if i.get("name") == sink), "")
                        print("[tv] 当前音频输出：%s%s"
                              % (sink or "(无)", ("（%s）" % desc) if desc else ""),
                              flush=True)
                except Exception:           # noqa: BLE001
                    pass
                with _audio_lock:
                    if not _audio_pending["reason"]:
                        _audio_worker["on"] = False
                        return
        threading.Thread(target=_work, name="audio-apply", daemon=True).start()

    def _on_dev_change(kinds):
        if not _tad:
            return
        before = _audio_snap["at"] or {}
        after = _tad.snapshot()
        text = _tad.describe_change(before, after) if before else ""
        # 设备/端口/默认都没变的孤立 change（音量、播放状态）忽略；插孔/udev/
        # 声卡/服务事件一律复核，3.5mm、HDMI/DP、USB、蓝牙都能当场跟上。
        if before and not text and kinds <= {"sink", "source"}:
            _audio_snap["at"] = after
            return
        _audio_snap["at"] = after
        _audio_apply("音频设备变化（%s）%s"
                     % ("、".join(sorted(kinds)), ("：" + text) if text else ""))

    if _tad:
        _tad.DeviceWatch(_on_dev_change,
                         log=lambda m: print("[tv] %s" % m, flush=True)).start()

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
    # 窗口对象够不到），否则面板点了「手动切换」只会写配置，桌面不会立即复核。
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

    # 纯原生模式没有网页 loadFinished：窗口显示后延时收启动画面。
    QTimer.singleShot(300, _drop_splash)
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
        _display_watch.timeout.connect(lambda: tv_status_tick(win))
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
