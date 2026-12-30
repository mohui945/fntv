#!/usr/bin/env python3
# coding: utf-8
"""fnos-desktop 核心：包用户桌面运行时部署 / 配置 / 面板与桌面启停。

设计要点：
- 仅使用 Python 标准库，fnOS 自带 python3 即可运行；运行依赖来自随包 vendor
- 当前安装形态是 `run-as=package`（fnos-desktop 包用户，cage + XWayland + bwrap），
  不执行 apt、不管理宿主 systemd/lightdm；旧 root 分支仅作历史兼容保留
- 所有对外入口（HTTP 与生命周期脚本）共用同一套逻辑，脚本只是 CLI 薄封装
- 向导值一律视为不可信输入，在此处硬校验
- 安装任务在后台执行并写状态文件，避免安装向导长时间阻塞
"""

import os, sys
# 公共契约包（端口/路径/接口名/内置应用清单只在这里定义一次）。
# 仓库布局从 ../lib 找，装机布局同样先看应用目录里的 ../lib（随包更新、
# 与同目录 server 版本一致），再退到 /usr/local/bin 的铺开副本。
_REPO_LIB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib")
for _cand in (_REPO_LIB, "/usr/local/bin", "/usr/lib/fntv/python"):
    if os.path.isdir(os.path.join(_cand, "fntv_contracts")):
        if _cand not in sys.path:
            sys.path.insert(0, _cand)
        break
else:                                            # 契约包缺失就不启动，不猜默认值
    raise SystemExit("fntv_contracts 缺失：安装不完整（面板无法确定端口与路径）")
from fntv_contracts import api as C_API, apps as C_APPS, legacy_apt as C_LEGACY, paths as C_PATHS, ports as C_PORTS, state as C_STATE

import argparse, fnos_tv_diag as diag  # 诊断事件日志（独立 governed 模块，panel 只负责装配）
import fnos_tv_native_apps as _native_apps  # 原生应用目录合并（独立 governed 模块）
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
from urllib.parse import urlparse, parse_qs, urlsplit

from panel_services import (
    PanelAuthService, PanelConfigStore, PanelInstaller, PanelNasClient, PanelServices,
    PanelTaskManager, open_remote_pair, read_remote_pair,
    remote_pair_code as pair_file_code, remote_pair_left as pair_file_left,
    migrate_native_entries)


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
# 目录和 tests/tv/unit 里的同名模块会打架），插 sys.path 会污染别的用例。
def _load_safe_paths():
    import importlib.util as _ilu
    _p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "safe_paths.py")
    _spec = _ilu.spec_from_file_location("fnos_safe_paths", _p)
    _mod = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(_mod)
    return _mod


safe_paths = _load_safe_paths()

APP = "fnos-desktop"
PACKAGE_MODE = os.environ.get("FNOS_TV_PACKAGE_MODE") == "1"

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



REMOTE_TOKEN_PATHS = (
    os.environ.get("FNOS_TV_REMOTE_TOKEN_FILE", ""),
    "/usr/local/share/fnos-tv/remote_token",
    "/tmp/tv-remote-token",
)

# 遥控配对窗口（审计 2026-12-09 F-05，4 位配对码 2026-12-25）。
# 窗口文件为 JSON {"until": 到期时间戳, "code": "4位配对码"}；读写细节在
# panel_services 中，这里只做组合根薄封装，保持 _P.remote_pair_* 接口。
REMOTE_PAIR_FILE = os.environ.get(
    "FNOS_TV_REMOTE_PAIR_FILE", "/usr/local/share/fnos-tv/remote-pair")


def remote_pair_until():
    return read_remote_pair(REMOTE_PAIR_FILE)[0]


def remote_pair_left():
    return pair_file_left(REMOTE_PAIR_FILE)


def remote_pair_code():
    return pair_file_code(REMOTE_PAIR_FILE)


def remote_pair_open(seconds=120):
    return open_remote_pair(REMOTE_PAIR_FILE, seconds,
                            safe_paths.write_file, log)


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


def remote_agent_cmd(payload, timeout=4, device_token=""):
    """把一条遥控命令转给 TV 端代理，返回代理的 JSON 字典。"""
    import urllib.error
    import urllib.request

    body = json.dumps(payload, ensure_ascii=False).encode()
    req = urllib.request.Request(REMOTE_AGENT_URL, data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    tok = _remote_token()
    if tok:
        req.add_header("X-Tv-Token", tok)
    if device_token:
        req.add_header("X-Tv-Device-Token", device_token)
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

def remote_agent_voice(wav, timeout=45, device_token=""):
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
    if device_token:
        req.add_header("X-Tv-Device-Token", device_token)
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


def pwd_policy_error(pwd):
    """写面板口令的统一策略（审计 V4-A1，2026-12-14）。

    以前「专用改密接口」要旧密码、要 8～64 位、不许还是默认口令，而通用
    POST /api/config 只看长度上限 —— 同一条策略在两条入口上不一致，会话被
    借走（XSS、无人值守的浏览器）时可以把口令改成 1 位。现在两条入口都调
    这个函数，空串 / "__KEEP__" 由调用方先判掉。

    validate() 不走这里：CLI apply / 读盘校验要能接受老机器上已有的短口令，
    否则升级后连配置都读不出来。
    """
    p = str(pwd or "")
    if len(p) < PWD_MIN_LEN:
        return "新密码至少 %d 位" % PWD_MIN_LEN
    if len(p) > 64:
        return "新密码最多 64 位"
    if re.search(r"[\r\n]", p):
        return "新密码不能包含换行"
    if p == DEFAULT_PANEL_PWD:
        return "新密码不能还是默认密码"
    return ""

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


# ---------------------------------------------------------------- 面板密码存储
# desktop.conf 不再保存可逆的 panel_pwd 明文：统一存 PBKDF2-HMAC-SHA256 哈希。
# 默认口令是公开常量（页面会提示），用固定盐生成确定性哈希，便于快速识别
# 「仍是默认口令」；用户自己设的密码每次随机盐。
PANEL_PWD_HASH_SCHEME = "pbkdf2_sha256"
PANEL_PWD_HASH_ITERS = 200000
_DEFAULT_PWD_SALT = b"fnos-tv-default-panel-pwd-salt-v1"


def _pwd_hash_with_salt(pwd, salt):
    dk = hashlib.pbkdf2_hmac(
        "sha256", str(pwd or "").encode("utf-8"), salt, PANEL_PWD_HASH_ITERS)
    return "%s$%d$%s$%s" % (
        PANEL_PWD_HASH_SCHEME, PANEL_PWD_HASH_ITERS, salt.hex(), dk.hex())


DEFAULT_PANEL_PWD_HASH = _pwd_hash_with_salt(DEFAULT_PANEL_PWD, _DEFAULT_PWD_SALT)


def panel_pwd_is_hash(value):
    return str(value or "").startswith(PANEL_PWD_HASH_SCHEME + "$")


def panel_pwd_hash_valid(value):
    """校验哈希字符串结构，防止坏值/伪造前缀把账号锁死。"""
    try:
        scheme, iters_s, salt_hex, dk_hex = str(value or "").split("$", 3)
        if scheme != PANEL_PWD_HASH_SCHEME:
            return False
        iters = int(iters_s)
        if iters < 1000 or iters > 2000000:
            return False
        salt = bytes.fromhex(salt_hex)
        dk = bytes.fromhex(dk_hex)
        return len(salt) >= 8 and len(dk) == 32
    except (TypeError, ValueError):
        return False


def hash_panel_pwd(pwd):
    pwd = str(pwd or "")
    if pwd == DEFAULT_PANEL_PWD:
        return DEFAULT_PANEL_PWD_HASH
    return _pwd_hash_with_salt(pwd, secrets.token_bytes(16))


def panel_pwd_matches(pwd, stored):
    """校验输入口令与配置里存的值（哈希或旧版明文/空）是否一致。"""
    stored = str(stored or "")
    if not panel_pwd_is_hash(stored):
        return _const_eq(str(pwd or ""), stored or DEFAULT_PANEL_PWD)
    if _const_eq(stored, DEFAULT_PANEL_PWD_HASH):
        return _const_eq(str(pwd or ""), DEFAULT_PANEL_PWD)
    if not panel_pwd_hash_valid(stored):
        return False
    try:
        _scheme, iters_s, salt_hex, dk_hex = stored.split("$", 3)
        iters = int(iters_s)
        salt = bytes.fromhex(salt_hex)
        want = bytes.fromhex(dk_hex)
        got = hashlib.pbkdf2_hmac(
            "sha256", str(pwd or "").encode("utf-8"), salt, iters)
        return hmac.compare_digest(got, want)
    except (TypeError, ValueError):
        return False


def panel_pwd_stored_is_default(stored):
    stored = str(stored or "")
    if not stored:
        return True
    if panel_pwd_is_hash(stored):
        return _const_eq(stored, DEFAULT_PANEL_PWD_HASH)
    return _const_eq(stored, DEFAULT_PANEL_PWD)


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

    fnOS 的目录布局有两种：包用户/开发态经 /var/apps/<app>/{etc,target,var}
    （指向应用中心实际目录的软链），旧 root 运行态 TRIM_PKGETC/TRIM_APPDEST 指向
    /usr/local/apps/@appconf|@appcenter/<app>；manifest 落在应用根目录。这里把
    候选路径都试一遍，任一命中即可。读不到返回 "unknown"，面板会显示 unknown
    而不是谎报旧版本。
    """
    candidates = []
    # 1) 运行态：从 PKGETC/APPDEST 向上回溯到 /var/apps/<app> 或 @app* 的上一级
    for base in (PKGETC, APPDEST):
        if not base:
            continue
        candidates.append(os.path.join(base, "manifest"))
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
MUSIC_SPOOL = os.path.join(SPOOL_DIR, "musicweb.json")
VOICE_SPOOL = os.path.join(SPOOL_DIR, "voice.json")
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
# 启动器进程监督纯模块：放在同目录，启动器启动时导入
TV_LAUNCHER_PROCESSES = "/usr/local/bin/fnos_tv_launcher_processes.py"
# 启动器显示辅助模块：与启动器同目录显式导入
TV_LAUNCHER_DISPLAY = "/usr/local/bin/fnos_tv_launcher_display.py"
# 启动器音频辅助模块：与启动器同目录显式导入
TV_LAUNCHER_AUDIO = "/usr/local/bin/fnos_tv_launcher_audio.py"
# 启动器输入/遥控路由模块：与启动器同目录显式导入
TV_LAUNCHER_INPUT = "/usr/local/bin/fnos_tv_launcher_input.py"
# 启动器应用可用性与原生启动校验模块：与启动器同目录显式导入
TV_LAUNCHER_APPS = "/usr/local/bin/fnos_tv_launcher_apps.py"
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
ALBUM_NATIVE_RUN = "/usr/local/bin/fnos-tv-album-native"
FILES_NATIVE_RUN = "/usr/local/bin/fnos-tv-files-native"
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
# 保留 bwrap/启动器注入的 PATH（其中包含随包 vendor/bin，mpv 就在那里），
# 不能整条覆盖成系统默认，否则新机没有系统 mpv 时影视TV 会报「mpv 启动失败」。
FNOS_TV_VENDOR="${FNOS_TV_VENDOR:-/vol1/@appcenter/fnos-desktop/vendor}"
export PATH="$FNOS_TV_VENDOR/bin:${PATH:-/usr/local/bin:/usr/bin:/bin}:/usr/local/bin:/usr/bin:/bin"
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

# 音乐TV（原生音乐客户端，PyQt6 + mpv）：和影视TV 同一批并入本包，源码在
# app/native/music-tv/。之前它是独立 fpk（fn-music-tv，入口壳由 fpk 的
# usr-local-linker 软链），并入后不再单独发包：安装/升级时整份拷到
# /usr/local/bin/fnos-tv-music，入口壳写死成 /usr/local/bin/fn-music-tv-run
# ——启动器白名单（/usr/local/bin/fn- 前缀）和旧磁贴 cmd 都认这个名字，
# 磁贴不用换名就能切到新路径。
MUSIC_TV_DIR = "/usr/local/bin/fnos-tv-music"
MUSIC_TV_RUN = "/usr/local/bin/fn-music-tv-run"
MUSIC_TV_LOG = "/tmp/fn-music-tv.log"
MUSIC_TV_RUN_BODY = """#!/bin/sh
# 音乐TV 入口壳（由 fnos-desktop 生成，勿手改）。职责与 fnos-tv-media-run 相同：
# 显式环境、日志落盘（4MB 轮转）、exec 接管。
APP_DIR="/usr/local/bin/fnos-tv-music"
ENTRY="$APP_DIR/main.py"
LOG="/tmp/fn-music-tv.log"

: "${DISPLAY:=:0}"
: "${XAUTHORITY:=$HOME/.Xauthority}"
[ -z "${XDG_RUNTIME_DIR:-}" ] && export XDG_RUNTIME_DIR="/run/user/$(id -u)"
# TV 全屏应用按物理像素 1:1 渲染。Xft.dpi=144 的机器上 Qt 默认按 1.5 倍逻辑
# 缩放会把 1920 设计布局挤进 1280 逻辑宽度（播放页封面挤掉歌词列）。
export QT_ENABLE_HIGHDPI_SCALING="${QT_ENABLE_HIGHDPI_SCALING:-0}"
export DISPLAY XAUTHORITY
# 保留 bwrap/启动器注入的 PATH（其中包含随包 vendor/bin，mpv 就在那里），
# 不能整条覆盖成系统默认，否则新机没有系统 mpv 时影视TV 会报「mpv 启动失败」。
FNOS_TV_VENDOR="${FNOS_TV_VENDOR:-/vol1/@appcenter/fnos-desktop/vendor}"
export PATH="$FNOS_TV_VENDOR/bin:${PATH:-/usr/local/bin:/usr/bin:/bin}:/usr/local/bin:/usr/bin:/bin"
export PYTHONUNBUFFERED=1

mkdir -p "$(dirname "$LOG")" 2>/dev/null || true
if [ -f "$LOG" ] && [ "$(stat -c %s "$LOG" 2>/dev/null || echo 0)" -gt 4194304 ]; then
    mv -f "$LOG" "$LOG.1" 2>/dev/null || true
fi
{
    echo "=== $(date '+%F %T') 启动 entry=$ENTRY"
    echo "    uid=$(id -u) user=$(id -un) args=$*"
    echo "    DISPLAY=$DISPLAY XAUTHORITY=$XAUTHORITY XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-}"
} >> "$LOG" 2>&1 || true

# 网页设置服务：2.7.106 起设置页整体并入面板「影视 / 相册 / 音乐TV」页签，
# 18631 端口退役，入口壳不再拉 webconfig。这里只留一句日志说明，删了怕排查
# 时有人在 18631 上等半天没反应。
echo "    设置页已并入面板「影视 / 相册 / 音乐TV」（18631 已退役）" >> "$LOG" 2>&1 || true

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
        if not os.path.exists(LIVE_SOURCE_CONF):
            return False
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
    # SenseVoice：留空 = /usr/local/share/fnos-tv-voice/sense-voice。模型不再随包，
    # 由面板「语音模型」下载并校验通过后才生效；语音指令缺它时明确提示下载，
    # 不再悄悄回落到单句 7 秒的 Vosk（Vosk 只留给唤醒词/显式排障）。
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
    # 识别模型内存模式：True=常驻内存；False=按需加载（录音前预热、空闲 60s 释放）
    "asr_keep_warm": False,
}
VOICE_KEYS = tuple(VOICE_DEFAULTS)










# ---------------------------------------------------------------------------
# 语音模型：Vosk 与 SenseVoice 都按需下载，不再随包
#
# Vosk 模型 42MB（解压 66MB）+ libvosk.so 26MB 如果随包，fpk 会白白胖一大截，
# 而绝大多数用户根本不开语音。现在两者都改成「安装完成后自动下载」：
#   - 下载前先写盘到 .voice-cache/*.part，边下边校验 sha256，校验不过直接删掉；
#   - 下载走 4 条连接分段拉，断点续传按每段已有字节继续，不会白下；
#   - 模型和推理库落在 fnos-tv-voice（升级不重铺），再软链回 fnos-tv 的标准路径，
#     这样 wake_word / voice_input / asr 三处硬编码路径都不用改；
#   - 面板「语音模型」保留手动重试按钮，自动下载失败时不用重装整个应用。
# ---------------------------------------------------------------------------
VOICE_ROOT = "/usr/local/share/fnos-tv"
# 下载来的模型和推理库放在隔壁目录：/usr/local/share/fnos-tv 是随包资源
# 每次安装都会重铺（实测升级时整个目录会被删掉重建），250MB 的下载成果
# 放进去等于每次升级让用户重下。这个目录没有任何安装/卸载脚本会碰。
VOICE_STORE = "/usr/local/share/fnos-tv-voice"
VOICE_VOSK_DIR = os.path.join(VOICE_ROOT, "vosk-model-small-cn-0.22")
VOICE_VOSK_STORE_DIR = os.path.join(VOICE_STORE, "vosk-model-small-cn-0.22")
VOICE_SENSE_DIR = os.path.join(VOICE_STORE, "sense-voice")
VOICE_RUNTIME_DIR = os.path.join(VOICE_STORE, "voice-py")
VOICE_MODEL_CACHE = os.path.join(VOICE_STORE, ".voice-cache")

_HF_MIRROR = "https://hf-mirror.com"
_HF_UPSTREAM = "https://huggingface.co"
_SENSE_REPO = ("/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17"
               "/resolve/main/")
_VOSK_MODEL_ZIP = "vosk-model-small-cn-0.22.zip"
_VOSK_MODEL_URLS = (
    _HF_MIRROR + "/xushunbin/vosk-model-cn-kaldi-multicn-0.15/resolve/main/"
    + _VOSK_MODEL_ZIP,
    "https://alphacephei.com/vosk/models/" + _VOSK_MODEL_ZIP,
)
_VOSK_WHEEL = ("vosk-0.3.45-py3-none-manylinux_2_12_x86_64."
               "manylinux2010_x86_64.whl")
_VOSK_WHEEL_URLS = (
    "https://files.pythonhosted.org/packages/fc/ca/"
    "83398cfcd557360a3d7b2d732aee1c5f6999f68618d1645f38d53e14c9ff/"
    + _VOSK_WHEEL,
    "https://pypi.tuna.tsinghua.edu.cn/packages/fc/ca/"
    "83398cfcd557360a3d7b2d732aee1c5f6999f68618d1645f38d53e14c9ff/"
    + _VOSK_WHEEL,
)
# 体积与 sha256 按上游文件实测（2026-12-13）。模型 zip 从 hf-mirror 拉，
# 官方 alphacephei 作为备用源；libvosk.so 从 PyPI 的 vosk wheel 解出，
# 仓库里不再放 26MB 的裸 .so。
VOICE_VOSK_FILES = (
    {"name": _VOSK_MODEL_ZIP, "kind": "model_zip", "label": "Vosk 中文模型",
     "size": 43898754,
     "sha256": "3af8b0e7e0f835ae9d414ce5df580237a3cfb08d586c9fbbb0f7ff29ad5b14ba",
     "urls": _VOSK_MODEL_URLS},
    {"name": _VOSK_WHEEL, "kind": "wheel", "label": "libvosk 推理库",
     "size": 7173758,
     "sha256": "25e025093c4399d7278f543568ed8cc5460ac3a4bf48c23673ace1e25d26619f",
     "urls": _VOSK_WHEEL_URLS},
)
VOICE_VOSK_TOTAL = sum(int(item["size"]) for item in VOICE_VOSK_FILES)
VOSK_MANIFEST = os.path.join(VOICE_STORE, "vosk.json")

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








class _VoiceCancel(Exception):
    pass




def _voice_start(action):
    """起一个后台线程，同一个动作在跑时拒绝重复启动。"""
    global _VOICE_JOB_THREAD
    with _VOICE_JOB_LOCK:
        if _VOICE_JOB.get("state") in ("downloading", "verifying", "installing"):
            raise ValueError("已有任务在跑：%s" % _VOICE_JOB.get("step"))
    target = _voice_download_job if action == "download" else (
        _voice_vosk_job if action == "vosk" else (
            _voice_verify_job if action == "verify" else None))
    if target is None:
        raise ValueError("未知任务：%s" % action)
    _VOICE_JOB_THREAD = threading.Thread(target=target, name="voice-" + action,
                                         daemon=True)
    _VOICE_JOB_THREAD.start()




























MIC_GAIN_CACHE = {"at": 0.0}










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

# 本应用只做 TV 电视桌面。包用户模式下显示底座是 cage + XWayland，页面渲染靠
# 随包 Qt6 WebEngine，遥控键由桌面进程与 xdotool 兼容层处理；其余通用桌面、
# 输入法、浏览器、VNC 全部移除。
# 以下包名单与 lightdm/openbox 路径属于旧 root/apt 架构，已迁到
# fntv_contracts.legacy_apt，仅作历史兼容；包用户模式运行依赖全部来自随包 vendor。
TV_DE_PKGS = list(C_LEGACY.TV_DE_PKGS)
DE_LIST = [("tv", "fnos TV 电视桌面", TV_DE_PKGS, "遥控器操作，大屏看影视/相册")]
DE_MAP = {k: (label, pkgs, note) for k, label, pkgs, note in DE_LIST}
# lightdm 用 xsessions 下的文件名（去掉 .desktop）作为会话 ID。
DE_SESSION_FILE = {"tv": "/usr/share/xsessions/fnos-tv.desktop"}
# 运行时必须真的落盘存在的关键文件（包已装 ≠ 文件可用）。
DE_RUNTIME_FILES = {"tv": ["/usr/bin/openbox-session",
                           "/usr/local/bin/fnos-tv-session"]}
# 关键文件 → 归属包，用于缺失后定位重装目标。
DE_FILE_PKG = {"/usr/bin/openbox-session": "openbox"}





















# X 服务与登录管理器：TV 会话的底座。dbus-x11 提供 dbus-launch，
# 缺它则整个会话拿不到 D-Bus，Qt/WebEngine 直接起不来，所以显式列出。
BASE_PKGS = list(C_LEGACY.BASE_PKGS)

# 包内自带的离线依赖（.deb）。电视桌面（xorg/lightdm/openbox/PyQt6/QtWebEngine
# 等）全部随包发布，安装时优先用它们，不依赖外网 apt 源。
BUNDLE_DEBS_DIR = os.path.join(APPDEST, *C_LEGACY.BUNDLE_DEBS_DIRNAME.split("/"))
BUNDLE_DEBS_MANIFEST = os.path.join(APPDEST, "bundle", C_LEGACY.BUNDLE_DEBS_MANIFEST_NAME)










# 彻底卸载时要显式清掉的包。
# apt 会把直装的 Python 包标成「手动安装」，autoremove 不碰，必须列出来；
# lightdm 由 BASE_PKGS 装上，不在桌面必装包里，不显式清会留下登录管理器。
DE_EXTRA_PKGS = list(C_LEGACY.DE_EXTRA_PKGS)
AUDIO_PKGS = list(C_LEGACY.AUDIO_PKGS)
# 彻底卸载当前安装的包清单（panel.py purge-plan 输出，与 uninstall_init 共用）
PURGE_PKGS = list(C_LEGACY.PURGE_PKGS)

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
    # 相册专用 NAS 账号：只写相册自己的凭据/会话，不联动影视TV、音乐TV
    "nas_user": "",
    "nas_pass": "",
    # 回答语音的音色（edge-tts 的 ShortName）。留空=默认 zh-CN-XiaoxiaoNeural。
    # 只有播音腔用得上；克隆声线/机械音的配置不在这里。
    "tts_voice": "",
    # 运维监控（P1/P2）：可选告警 Webhook（含密钥，脱敏不回显）与自动回滚开关。
    "ops_webhook_url": "",
    "ops_auto_rollback": "0",
    "ops_auto_rollback_confirm": "0",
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


def atomic_write(path, text, mode=0o644, uid=None, gid=None):
    """原子写小文件。uid/gid 给定时，属主/属组在**临时文件的 fd 上**改好再
    replace（审计 V4-3，2026-12-14）：以前先 replace 再按路径 os.chown，
    home 目录的拥有者可以在这两步之间把最终路径换成链接，让 root 去 chown
    任意文件。fd 上操作则与路径无关。
    """
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fchmod(fh.fileno(), mode)
            if uid is not None or gid is not None:
                try:
                    os.fchown(fh.fileno(), -1 if uid is None else uid,
                              -1 if gid is None else gid)
                except OSError:
                    pass         # 非 root 改不了别人的文件，保持原样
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
    t0 = time.monotonic(); timeout_hit = False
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
            timeout_hit = True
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
    except Exception as exc:                       # noqa: BLE001
        diag.command(cmd, 1, duration_ms=(time.monotonic() - t0) * 1000,
                     action="执行命令", error="启动命令异常：%r" % (exc,))
        raise
    diag.finish_command(cmd, rc, t0, out, timeout=timeout_hit)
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
    """旧 root 架构下调用 fntv-privd 特权服务的兼容入口。

    2.7.144 起包用户模式（PACKAGE_MODE）不再使用 helper，动作都在包用户沙箱内
    完成；此函数仅为旧 root 分支/历史单测保留，缺少 privd socket 时直接失败，
    不会退回 sudo（fail-closed）。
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
        # 包用户的 HOME 在 @apphome 下，pwd.pw_dir 仍是 /home/<user>（不存在）；
        # 必须走 user_home，否则面板读不到也写不进影视TV配置。
        home = user_home(name)
        if not home:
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
    if (not am_root()) and (not PACKAGE_MODE):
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
    if PACKAGE_MODE:
        conf["user"] = BUNDLE_USER
        conf["de"] = "tv"
        conf["root_login"] = "0"
        conf["stop_deps"] = "0"
    return conf


# ---------------------------------------------------------------- 脱敏
# 审计 v2 F-12（2026-12-09）：只给 /api/config 清了 panel_pwd/nas_pass，
# /api/status 直接把 `dict({k: conf[k] for k in DEFAULTS})` 序列化出去，
# NAS 账号密码原样回显。默认空密码时就等于"内网谁都能读到 NAS 口令"。
# 现在两条响应共用这一处脱敏，新增敏感键只要加进 SECRET_CONF_KEYS。
SECRET_CONF_KEYS = ("panel_pwd", "nas_pass", "ops_webhook_url")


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
    if PACKAGE_MODE:
        return _apply_album_creds_root(conf)
    if not am_root():
        rc, _out = helper("user-files", timeout=30)
        return rc == 0
    return _apply_album_creds_root(conf)


def _apply_album_creds_root(conf):
    """把面板里填的 NAS 账号密码写成相册后端的凭据文件。

    相册（8766）和 TV 启动器的「免登录预热」都读这个文件，所以用户只要在
    老米TV桌面面板里填一次，电视上就再也不用输密码。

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
    if PACKAGE_MODE:
        conf["user"] = BUNDLE_USER
        conf["de"] = "tv"
        conf["root_login"] = "0"
        conf["stop_deps"] = "0"
    os.makedirs(PKGETC, exist_ok=True)
    # 落盘前兜底归一：无论调用方传的是新明文 password 还是旧配置里的
    # 明文/空值，写进 desktop.conf 的 panel_pwd 一律是 PBKDF2 哈希。
    raw_pwd = str(conf.get("panel_pwd") or "")
    if not panel_pwd_is_hash(raw_pwd):
        if not raw_pwd:
            raw_pwd = DEFAULT_PANEL_PWD
            conf["panel_must_change"] = "1"
        conf["panel_pwd"] = hash_panel_pwd(raw_pwd)
        if raw_pwd == DEFAULT_PANEL_PWD:
            conf["panel_must_change"] = "1"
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
    new_pwd = str(conf.get("panel_pwd") or "")
    if disk_pwd and not panel_pwd_stored_is_default(disk_pwd) and \
            panel_pwd_stored_is_default(new_pwd):
        log("拒绝把面板密码写回默认口令：沿用已有口令（疑似陈旧配置快照）")
        # 旧盘上可能是明文，沿用时要顺手迁移成哈希，绝不能原样写回明文。
        conf["panel_pwd"] = (disk_pwd if panel_pwd_is_hash(disk_pwd)
                             else hash_panel_pwd(disk_pwd))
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
        migrated = False
        if "panel_user" not in keys or not str(conf.get("panel_user") or "").strip():
            conf["panel_user"] = DEFAULT_PANEL_USER
            changed = True
        if "panel_pwd" not in keys or not cur_pwd:
            conf["panel_pwd"] = DEFAULT_PANEL_PWD_HASH
            conf["panel_must_change"] = "1"
            changed = True
        elif not panel_pwd_is_hash(cur_pwd):
            # 老配置里的明文口令：原样校验语义不变，只把落盘形态换成哈希。
            if cur_pwd == DEFAULT_PANEL_PWD:
                conf["panel_pwd"] = DEFAULT_PANEL_PWD_HASH
                conf["panel_must_change"] = "1"
            else:
                conf["panel_pwd"] = hash_panel_pwd(cur_pwd)
                if norm_bool(conf.get("panel_must_change"), "0") == "1":
                    conf["panel_must_change"] = "0"
            changed = True
            migrated = True
        elif panel_pwd_stored_is_default(cur_pwd):
            if norm_bool(conf.get("panel_must_change"), "0") != "1":
                conf["panel_must_change"] = "1"
                changed = True
        elif norm_bool(conf.get("panel_must_change"), "0") == "1":
            # 老版本经应用中心改密后可能残留 must_change=1；既然已经是
            # 自定义口令，就不应再把人锁在强制改密页。
            conf["panel_must_change"] = "0"
            changed = True
        if changed:
            write_conf(conf)
            log("面板凭据已补齐：账号 %s%s%s" % (
                conf["panel_user"],
                "，首次登录必须修改密码"
                if panel_pwd_stored_is_default(conf["panel_pwd"]) else "",
                "（面板密码已改为哈希存储）" if migrated else ""))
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
    if PACKAGE_MODE:
        conf["user"] = BUNDLE_USER
        user = BUNDLE_USER
    if user:
        if not USERNAME_RE.match(user):
            return None, "用户名不合法：只允许小写字母、数字、下划线，1～32 位"
        try:
            pw = pwd.getpwnam(user)
        except KeyError:
            return None, "系统中不存在用户：%s" % user
        # 包用户由应用中心创建，uid 通常落在系统号段（如 947），但它是本应用
        # 自己的沙箱账号，不是 root/systemd 之类的系统账号。包用户模式下必须
        # 允许它作为桌面登录用户，否则 install_callback 升级时 validate 直接拒绝。
        if pw.pw_uid < 1000 and not (PACKAGE_MODE and user == BUNDLE_USER):
            return None, "不能使用系统账号作为桌面登录用户：%s" % user
    else:
        conf["user"] = detect_user() or ""

    for key in ("root_login", "audio", "autostart", "stop_deps",
                "ops_auto_rollback", "ops_auto_rollback_confirm"):
        conf[key] = norm_bool(conf[key], DEFAULTS[key])
    hook = str(conf.get("ops_webhook_url") or "").strip()
    if len(hook) > 512 or re.search(r"[\r\n\s]", hook):
        return None, "告警 Webhook 地址不合法（最多 512 字符、不能含空白或换行）"
    if hook:
        try:
            sp = urlsplit(hook)
        except ValueError:
            sp = None
        if not sp or sp.scheme not in ("http", "https") or not sp.hostname:
            return None, "告警 Webhook 只支持 http:// 或 https:// 地址"
    conf["ops_webhook_url"] = hook
    # 面板账号：默认 admin。只当登录标识，不做权限分级，所以允许字母数字和
    # 少量符号，长度受限，且不能含控制字符（会破坏逐行配置格式）。
    user_val = str(conf.get("panel_user") or "").strip() or DEFAULT_PANEL_USER
    if not re.match(r"^[A-Za-z0-9_.@-]{1,32}$", user_val):
        return None, "面板账号不合法：只允许字母、数字和 _ . @ -，1～32 位"
    conf["panel_user"] = user_val

    pwd_val = str(conf.get("panel_pwd") or "")
    if panel_pwd_is_hash(pwd_val):
        if len(pwd_val) > 512:
            return None, "面板密码哈希值过长"
        if re.search(r"[\r\n]", pwd_val):
            return None, "面板访问密码不能包含换行"
        if not panel_pwd_hash_valid(pwd_val):
            return None, "面板密码哈希格式不正确"
        if panel_pwd_stored_is_default(pwd_val):
            conf["panel_must_change"] = "1"
    else:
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
        conf["panel_pwd"] = hash_panel_pwd(pwd_val)
        # 兜底：口令只要还是默认值，就必须改密，不允许把默认口令当成品长期用。
        if pwd_val == DEFAULT_PANEL_PWD:
            conf["panel_must_change"] = "1"
    # must_change 只由「是否仍为默认口令」决定，不再相信调用方传入的旧
    # 标记：老版本经应用中心改过密但残留 must_change=1，会把人困在改密页；
    # 反过来默认口令也绝不允许标 0 绕过强制改密。
    conf["panel_must_change"] = (
        "1" if panel_pwd_stored_is_default(conf.get("panel_pwd")) else "0")
    return conf, None


def detect_user():
    """挑一个第一个普通用户作为桌面登录账号。"""
    if PACKAGE_MODE:
        return BUNDLE_USER
    for entry in sorted(pwd.getpwall(), key=lambda e: e.pw_uid):
        if 1000 <= entry.pw_uid < 65534 and entry.pw_name not in (
                "nobody", "systemd-network", "dbus"):
            return entry.pw_name
    return ""


def user_home(user):
    if PACKAGE_MODE and user == BUNDLE_USER:
        # 包用户的 HOME 由应用中心创建在 @apphome 下（pwd.pw_dir 可能仍是 /nonexistent）
        return os.environ.get("HOME") or "/vol1/@apphome/%s" % APP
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




# ---------------------------------------------------------------- 安装流程

















# 1.11 及更早版本会为「输入法 / 系统浏览器 / 远程桌面」这些可选项装一堆包。
# 精简版只留 TV 桌面，但这些包在**升级安装**时不会被 apt 自动带走 —— 新版本不再
# 引用它们并不等于卸载，会一直躺在系统里（真机升级到 2.0.0 后实测残留：
# fcitx5-frontend-gtk2、libfcitx5gclient2、x11vnc、novnc、websockify）。
# 这里做一次性清理，只动写死的白名单。
LEGACY_OPTIONAL_PKGS = tuple(C_LEGACY.LEGACY_OPTIONAL_PKGS)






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






# 统一网关（trim_http_cgi）把 /app/fnos-desktop 反代到本应用的 app.sock。
# 它的入口表不在磁盘上：应用中心停应用时它会当场摘掉这条上游（日志里
# "upstream remove [/app/fnos-desktop]"），而装回来时它不一定会立刻收到
# sac 的推送 —— 实测装完这一路能空十几分钟，这期间从手机 App / Web UI 点
# 「老米TV桌面」拿到的是网关那句 9 字节的 "Not Found"，局域网 18620 却
# 完全正常，很难想到是网关还没注册。所以装完自己核一遍，缺了就重启它
# （重启只是让它按数据库重新读一遍，1~2 秒，已注册的机器不会走到这一步）。
GATEWAY_UNIT = "trim_http_cgi"
GATEWAY_PREFIX = "/app/fnos-desktop"
















# apt-mark hold 的记录文件。这两个名字以前只在「想钉住」的那个函数里用到，
# 定义却被删了：laomi 2026-12-09 21:28 装 2.5.10 时，步骤 6「安装 X 与登录
# 管理器」直接抛 name 'CONFLICT_HOLD_LIST' is not defined，整个安装中止——
# 表现就是 lightdm 压根没装上、开机自启关着、电视那头一片黑。
CONFLICT_STATE_DIR = "/var/lib/fnos-desktop/apt-holds"
CONFLICT_HOLD_LIST = os.path.join(CONFLICT_STATE_DIR, "holds.txt")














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






# TV 桌面用的会话脚本：与 ensure_user_files 生成的内容一致，
# 但不含任何 fcitx/输入法内容（电视桌面不启用系统输入法）。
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

# 旧 root 架构的会话入口（包用户模式不使用）。Name 显示在 lightdm 会话列表里；
# Exec 用 openbox-session 做会话底座——openbox 读 XDG autostart 并管理全屏窗口，真正的界面由
# /usr/local/bin/fnos-tv-launcher（本应用自 ship）画出。
TV_XSESSIONS_BODY = """[Desktop Entry]
Name=fnos TV
Comment=老米电视桌面：遥控器操作的影视/相册/音乐大屏界面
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
TV_SESSION_BODY = '#!/bin/sh\n# 由 fnos-desktop 生成：fnos TV 会话入口\n#\n# 后端（直播 8765 / 相册 8766 / 光鸭反代 8767）改为**按需启动**：\n# 启动器在打开对应应用前拉起、首页空闲 5 分钟自动回收。\n# 常驻三个 Python 进程要 ~70MB 内存，而绝大多数时间电视只停在首页。\n#\n# 应用中心升级后 /usr/local/bin/fnos-tv-album 可能还是旧副本（实测出现过\n# album_client.py 缺 has_session，导致相册页「无法读取相册 / 服务未就绪」），\n# 启动前和后端目录对齐一次，避免手工/半升级造成的版本漂移。\n# 电视桌面不启用输入法（启动器里摘掉 IM 环境变量）\nALBUM_SRC="${TRIM_APPDEST:-/var/apps/fnos-desktop/target}/server"\nALBUM_DST=/usr/local/bin/fnos-tv-album\nif [ -d "$ALBUM_SRC" ] && [ -d "$ALBUM_DST" ]; then\n    for f in album_client.py fnos_login.py tls_pin.py tvuser.py; do\n        [ -f "$ALBUM_SRC/$f" ] || continue\n        cmp -s "$ALBUM_SRC/$f" "$ALBUM_DST/$f" || cp -f "$ALBUM_SRC/$f" "$ALBUM_DST/$f"\n    done\nfi\n# 会话服务组：遥控代理（fntv-remote）、本地后端（fntv-side@）、语音\n# （fntv-voice@）都是 systemd 用户单元，不再由这个脚本 pkill / while 循环\n# 各管一套。脚本只负责两件事：会话开始时 start，会话结束时 stop。\n#\n# 为什么要显式 stop：这台机器 logind 开了 Linger（loginctl show-user 显示\n# Linger=yes），注销后 user manager 和它的单元照样活着；不 stop 就会留下\n# 一整组服务占着端口和内存，下一个会话直接撞端口。\nXDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"\nexport XDG_RUNTIME_DIR\nsystemctl --user stop fntv-session.target 2>/dev/null\n# 旧版本（<2.7.83）的后端/遥控代理是会话脚本 Popen、while 循环拉起来的，\n# 不归 systemd 管。单元刚停干净，此刻还活着的只能是旧代码留下的孤儿，\n# 清一次免得撞端口；新版本里这几条永远打不到东西（进程都在单元的 cgroup\n# 里，已随上一条一起停掉）。\npkill -f \'fnos-tv-live/server.py\' 2>/dev/null\npkill -f \'fnos-tv-album/server.py\' 2>/dev/null\npkill -f \'fnos-tv-guangya/server.py\' 2>/dev/null\npkill -f \'fnos-tv-files/server.py\' 2>/dev/null\npkill -f \'tv_remote_agent.py\' 2>/dev/null\n# 单元文件装在 /etc/systemd/user（随包安装），用户管理器要重扫一次才认得\n# 新版本；第一次会话尤其需要。\nsystemctl --user daemon-reload 2>/dev/null\nsystemctl --user import-environment DISPLAY XAUTHORITY LANG LC_ALL 2>/dev/null\nif systemctl --user start fntv-session.target 2>/dev/null; then\n    echo "[fnos-tv-session] 会话服务组已启动（fntv-session.target）"\nelse\n    echo "[fnos-tv-session] 会话服务组启动失败：单元没装？语音/遥控/本地后端将不可用"\nfi\nstop_group() {\n    systemctl --user stop fntv-session.target 2>/dev/null\n}\n# EXIT / TERM / INT 都要收：面板「停止桌面」发的是 TERM，正常退出走 EXIT。\n# 不靠「会话结束自动清理」——Linger=yes 的机器上那条路根本不存在。\ntrap \'stop_group\' EXIT\ntrap \'stop_group; exit 0\' TERM INT HUP\n#\n# 启动器看门狗：自绘 kiosk 一旦异常退出就是整屏黑，遥控器怎么按都没反应，\n# 用户只能拔电源。所以这里用 restart 循环 + 3 秒退避兜底，并把退出码写进\n# 会话日志（~/.xsession-errors / journalctl）方便事后定位。\n(\n    while :; do\n        /usr/local/bin/fnos-tv-launcher\n        code=$?\n        # 不能用「退出码 >=128 就不重启」判断：真机验证时 kill -9 得到的是\n        # 137，同样属于异常退出，必须重启。唯一该停的情况是 X 会话已经没了\n        # （关机/注销），此时 xset 连不上，直接退出即可。\n        if ! xset q >/dev/null 2>&1; then\n            echo "[fnos-tv-session] X 已不可用，停止重启（code=$code）"\n            exit 0\n        fi\n        echo "[fnos-tv-session] launcher 退出（code=$code），3 秒后重启"\n        sleep 3\n    done\n) &\n# 合成器：语音浮层的真透明（ARGB）只有存在合成器时才成立。没有合成器时\n# X 会直接忽略 alpha，浮层就是一块死黑，所以启动器发现没合成器会自动退回\n# 「抓屏磨砂」模式 —— 那条路不需要合成器，但边缘和实时性都差一档。\n# picom 优先（带 kernel/gaussian 真模糊，浮层是块磨砂玻璃），xcompmgr 只当\n# 退路（更轻，但只能硬透明）。两个都没装也不影响桌面启动。\nif command -v picom >/dev/null 2>&1; then\n    if ! pgrep -x picom >/dev/null 2>&1; then\n        # 临时文件不能写死 /tmp：以前是 /tmp/fnos-tv-picom.conf，某次用 root 跑会话\n        # 留下 644 的 root 文件，之后桌面用户每个会话都写不进去 —— picom 一次都没\n        # 起来过（日志里三条 Permission denied），没有合成器，半透明浮层只能退回\n        # 抓屏、脏帧更容易留在屏上。改放 $XDG_RUNTIME_DIR（每用户 0700，logout 自清）。\n        PICOM_DIR="${XDG_RUNTIME_DIR:-/tmp}/fnos-tv"\n        mkdir -p "$PICOM_DIR" 2>/dev/null || PICOM_DIR=/tmp\n        PICOM_CONF="$PICOM_DIR/picom.conf"\n        PICOM_LOG="$PICOM_DIR/picom.log"\n        rm -f "$PICOM_CONF" "$PICOM_LOG" 2>/dev/null\n        cat > "$PICOM_CONF" <<\'PICOM\'\n# xrender 是 CPU 合成：4K 一帧要搬整屏，桌面每秒重绘 15 次（宠物走动）时\n# 实测 GPU 有 21~27% 的采样卡在 100%、启动器吃 9~12% 单核；glx 同一场景\n# 只有 6.8% / 4.6%。老机器起不来 glx 会自动退 xrender（见下）。\nvsync = true;\n# 全屏 kiosk 窗口本来就没什么可合成的：不加这一句，宠物每走一帧 picom 都要\n# 重做一遍整屏 4K，实测 24fps 走动时 GPU 均值 35%；加上之后同一场景 11.6%。\n# 有 ARGB 浮层（语音/音量）时它会自动回到合成状态，浮层的真透明不受影响。\nunredir-if-possible = true;\nuse-damage = true;\nblur-background = true;\nblur-method = "kernel";\nblur-kernel = "gaussian";\nblur-radius = 10;\nblur-strength = 1;\nshadow = false;\nfading = false;\nPICOM\n        setsid picom --config "$PICOM_CONF" --backend glx >>"$PICOM_LOG" 2>&1 &\n        # 不在主流程里等合成器：launcher 已经先起，首帧不该被这 1.4 秒挡住。\n        # glx 起不来（没 EGL 的老机器）退一档 xrender，再不行退 xcompmgr。\n        (\n            sleep 0.8\n            if ! pgrep -x picom >/dev/null 2>&1; then\n                setsid picom --config "$PICOM_CONF" --backend xrender >>"$PICOM_LOG" 2>&1 &\n                sleep 0.6\n                if ! pgrep -x picom >/dev/null 2>&1 && command -v xcompmgr >/dev/null 2>&1; then\n                    pgrep -x xcompmgr >/dev/null 2>&1 || setsid xcompmgr -n -C >/dev/null 2>&1 &\n                fi\n            fi\n        ) &\n    fi\nelif command -v xcompmgr >/dev/null 2>&1; then\n    pgrep -x xcompmgr >/dev/null 2>&1 || setsid xcompmgr -n -C >/dev/null 2>&1 &\nfi\n\n# 窗口管理器配置：kiosk 窗口要作为「普通窗口 + 无边框」存在。\n# 不能用 Qt 的 FramelessWindowHint（xcb 会标成\n# _KDE_NET_WM_WINDOW_TYPE_OVERRIDE，openbox 当作不受管理的置顶\n# 窗口，mpv 的 --ontop 叠层会被压在下面）；也不能用 fullscreen\n# （全屏窗口在最高层）。改用 openbox 应用规则去边框。\nRC=/usr/local/bin/fnos-tv-openbox-rc.xml\n# 不能 exec：exec 把 shell 换掉之后 trap 就永远不会跑，fntv-session.target\n# 会跨会话活下去（Linger=yes）。这里前台跑 openbox，回来再收尾。\nif [ -f "$RC" ]; then\n    openbox --config-file "$RC"\nelse\n    openbox-session\nfi\ncode=$?\necho "[fnos-tv-session] openbox 退出（code=$code），结束会话"\n# 启动器看门狗在后台子 shell 里，openbox 走了它不会自己退：先收它，\n# 再由 stop_group / EXIT trap 收掉整组服务。\npkill -f \'/usr/local/bin/fnos-tv-launcher\' 2>/dev/null\nstop_group\nexit 0\n'





TV_VOLUME_MODULE = "/usr/local/bin/tv_volume.py"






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






XORG_DISPLAY_CONF = "/etc/X11/xorg.conf.d/99-fnos-tv-display.conf"
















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
    TV_LAUNCHER_PROCESSES,
    TV_LAUNCHER_DISPLAY,
    TV_LAUNCHER_AUDIO,
    TV_LAUNCHER_INPUT,
    TV_LAUNCHER_APPS,
    "/usr/local/bin/tv_display.py",
    TV_SESSION,
    "/usr/local/bin/fnos-tv-openbox-rc.xml",
    LIVE_NATIVE_RUN,
    "/usr/local/bin/fnos-tv-live-native.py",
    MEDIA_TV_RUN,
    MEDIA_TV_DIR,
    TV_VOLUME_MODULE,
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




TV_OPENBOX_RC = "/usr/local/bin/fnos-tv-openbox-rc.xml"




# 清单结构版本。1 = 老版本（自动扫描把 /var/apps 里能打开的全塞进来，真机攒到过
# 30 多条）；2 = 精简版，只认用户手动添加的三个默认项。升级时按 1→2 收敛一次。
TV_APPS_SCHEMA = 2

# 默认给五个应用：影视TV / 直播 / 相册 / 音乐TV / 文件管理器，首页五格一次填满。
DEFAULT_TV_APP_NAMES = ("影视TV", "直播", "相册", "音乐TV", "文件管理器")
# 默认集合修订号：1 = 三个默认，2 = 新增音乐TV，3 = 新增文件管理器。
# 老清单只补一次，用户删掉后不重复加。
TV_DEFAULTS_REV_MUSIC = 2
TV_DEFAULTS_REV = 3

# 五个默认应用的首装位置（5×4 网格的左上角坐标）：第三排，左上起依次是
# 影视TV、相册、直播、音乐TV、文件管理器。
DEFAULT_TV_APP_POS = {"影视TV": [0, 2], "相册": [1, 2], "直播": [2, 2],
                      "音乐TV": [3, 2], "文件管理器": [4, 2]}

# 来源标记：default=随包默认，auto=已安装原生自动发现，user=旧版手动添加。
TV_ENTRY_DEFAULT = "default"
TV_ENTRY_USER = "user"
TV_ENTRY_AUTO = "auto"


def default_tv_app_entries():
    """默认应用的清单条目（每次返回新对象，调用方可随意改）。"""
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
        {"name": "相册", "type": "native", "cmd": ALBUM_NATIVE_RUN,
         "icon": "photos.png", "added_by": TV_ENTRY_DEFAULT,
         "pos": list(DEFAULT_TV_APP_POS["相册"])},
        {"name": "音乐TV", "type": "native", "cmd": MUSIC_TV_RUN,
         "icon": "music.png", "added_by": TV_ENTRY_DEFAULT,
         "pos": list(DEFAULT_TV_APP_POS["音乐TV"]),
         "voice": default_voice_decl("音乐tv")},
        {"name": "文件管理器", "type": "native", "cmd": FILES_NATIVE_RUN,
         "icon": "files.png", "added_by": TV_ENTRY_DEFAULT,
         "pos": list(DEFAULT_TV_APP_POS["文件管理器"])},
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
        "defaults_rev": TV_DEFAULTS_REV,
        "home": list(DEFAULT_TV_APP_NAMES),
        "apps": default_tv_app_entries(),
    }


def migrate_tv_apps_schema():
    """把老清单（schema<2）收敛成默认应用，只做一次。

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
    log("电视清单已收敛为默认应用（%d -> %d），移除 %d 条：%s%s" % (
        len(old_names), len(DEFAULT_TV_APP_NAMES), len(dropped),
        "、".join(dropped[:12]), " 等" if len(dropped) > 12 else ""))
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
        log("默认应用补排位：%d 条（影视TV/相册/直播/音乐TV 落在第三排）" % fixed)
    except OSError as exc:
        log("默认应用补排位写盘失败：%r" % (exc,))
        return 0
    return fixed


def _is_music_tv_entry(app):
    """判断一条记录是不是音乐TV（兼容老名字「音乐tv」与随包入口）。"""
    if not isinstance(app, dict):
        return False
    name = re.sub(r"\s+", "", str(app.get("name") or "")).lower()
    if name in ("音乐tv", "音乐"):
        return True
    cmd = str(app.get("cmd") or "")
    return "fn-music-tv-run" in cmd or "fnos-tv-music" in cmd


def _free_default_pos(apps, want):
    """默认项排位若被用户占用，在同排向右找空位；找不到返回 None（交给自动落位）。"""
    occupied = set()
    for a in apps or []:
        if not isinstance(a, dict) or _is_music_tv_entry(a):
            continue
        pos = a.get("pos")
        if isinstance(pos, (list, tuple)) and len(pos) == 2:
            try:
                occupied.add((int(pos[0]), int(pos[1])))
            except (TypeError, ValueError):
                pass
    x0, y0 = int(want[0]), int(want[1])
    for x in range(x0, 5):
        if (x, y0) not in occupied:
            return [x, y0]
    return None


def ensure_default_music_tv():
    """2.7.117：把音乐TV 作为第四个默认应用补进老清单（一次性）。

    只在 `defaults_rev < TV_DEFAULTS_REV` 时执行；补完写标记，之后用户自己删掉
    也不会再被加回来。已有 音乐TV/音乐tv 条目的机器只补标记、不重复添加；
    首页还有空位才追加，不挤掉用户已经选好的 5 格。
    """
    try:
        with open(TV_APPS_CONF, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return 0
    if not isinstance(data, dict):
        return 0
    try:
        rev = int(data.get("defaults_rev") or 1)
    except (TypeError, ValueError):
        rev = 1
    if rev >= TV_DEFAULTS_REV_MUSIC:
        return 0
    apps = data.get("apps")
    if not isinstance(apps, list):
        apps = []
        data["apps"] = apps
    home = data.get("home")
    if not isinstance(home, list):
        home = []
        data["home"] = home
    added = 0
    # 只给仍保留旧版三件套默认布局的机器补音乐TV；用户已经自定义过清单
    # （删过默认应用/换过首页）就不强行塞回去，避免破坏用户的记录。
    old_defaults = ("影视TV", "直播", "相册")
    app_names = {str(a.get("name") or "") for a in apps if isinstance(a, dict)}
    keep_custom = not all(n in app_names for n in old_defaults)
    if not keep_custom and not any(_is_music_tv_entry(a) for a in apps):
        entry = next((e for e in default_tv_app_entries()
                      if e.get("name") == "音乐TV"), None)
        if entry:
            pos = _free_default_pos(apps, DEFAULT_TV_APP_POS["音乐TV"])
            if pos is None:
                entry.pop("pos", None)
            else:
                entry["pos"] = pos
            apps.append(entry)
            added = 1
    if not keep_custom and not any(
            re.sub(r"\s+", "", str(n or "")).lower() in ("音乐tv", "音乐")
            for n in home):
        if len(home) < 5:
            home.append("音乐TV")
            added = 1
    data["defaults_rev"] = TV_DEFAULTS_REV_MUSIC
    try:
        atomic_write(TV_APPS_CONF, json.dumps(data, ensure_ascii=False, indent=2),
                     mode=0o644)
        sync_tv_conf_mirror()
        if added:
            log("默认应用升级：补入 音乐TV（第 %d 个默认应用）" % len(DEFAULT_TV_APP_NAMES))
        elif keep_custom:
            log("默认应用升级：当前清单已自定义，跳过补入 音乐TV")
        else:
            log("默认应用升级：音乐TV 已在清单中，仅更新默认修订号")
    except OSError as exc:
        log("默认应用升级写盘失败：%r" % (exc,))
        return 0
    return added


def _is_files_tv_entry(app):
    if not isinstance(app, dict):
        return False
    name = re.sub(r"\s+", "", str(app.get("name") or "")).lower()
    if name in ("文件管理器", "文件管理"):
        return True
    return "fnos-tv-files-native" in str(app.get("cmd") or "")


def ensure_default_files_tv():
    """2.7.286：把文件管理器作为第五个默认应用补进老清单（一次性）。

    只在 defaults_rev < 3 且仍保留四个默认应用的机器上补，首页有空位才追加；
    补完写标记，用户删掉后不会再被加回来。
    """
    try:
        with open(TV_APPS_CONF, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return 0
    if not isinstance(data, dict):
        return 0
    try:
        rev = int(data.get("defaults_rev") or 1)
    except (TypeError, ValueError):
        rev = 1
    if rev >= TV_DEFAULTS_REV:
        return 0
    apps = data.get("apps")
    if not isinstance(apps, list):
        apps = []
        data["apps"] = apps
    home = data.get("home")
    if not isinstance(home, list):
        home = []
        data["home"] = home
    added = 0
    old_defaults = ("影视TV", "直播", "相册", "音乐TV")
    app_names = {str(a.get("name") or "") for a in apps if isinstance(a, dict)}
    keep_custom = not all(n in app_names for n in old_defaults)
    if not keep_custom and not any(_is_files_tv_entry(a) for a in apps):
        entry = next((e for e in default_tv_app_entries()
                      if e.get("name") == "文件管理器"), None)
        if entry:
            pos = _free_default_pos(apps, DEFAULT_TV_APP_POS["文件管理器"])
            if pos is None:
                entry.pop("pos", None)
            else:
                entry["pos"] = pos
            apps.append(entry)
            added = 1
    if not keep_custom and not any(
            str(n or "").strip() in ("文件管理器", "文件管理") for n in home):
        if len(home) < 5:
            home.append("文件管理器")
            added = 1
    data["defaults_rev"] = TV_DEFAULTS_REV
    try:
        atomic_write(TV_APPS_CONF, json.dumps(data, ensure_ascii=False, indent=2),
                     mode=0o644)
        sync_tv_conf_mirror()
        if added:
            log("默认应用升级：补入 文件管理器（第 %d 个默认应用）" % len(DEFAULT_TV_APP_NAMES))
        elif keep_custom:
            log("默认应用升级：当前清单已自定义，跳过补入 文件管理器")
        else:
            log("默认应用升级：文件管理器 已在清单中，仅更新默认修订号")
    except OSError as exc:
        log("默认应用升级写盘失败：%r" % (exc,))
        return 0
    return added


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
        try:
            # 2.7.117：第四个默认应用 音乐TV（一次性补齐，用户删掉后不再加）。
            ensure_default_music_tv()
        except Exception as exc:                     # noqa: BLE001
            log("补默认音乐TV异常：%r" % (exc,))
        try:
            # 2.7.286：第五个默认应用 文件管理器（一次性补齐，用户删掉后不再加）。
            ensure_default_files_tv()
        except Exception as exc:                     # noqa: BLE001
            log("补默认文件管理器异常：%r" % (exc,))
        try:
            migrate_native_entries(default_entries=default_tv_app_entries(), conf_path=TV_APPS_CONF,
                                   write_fn=atomic_write, on_saved=sync_tv_conf_mirror,
                                   log_fn=log, discover=discover_installed_apps)
        except Exception as exc:                     # noqa: BLE001
            log("纯原生清单迁移异常：%r" % (exc,))
        sync_tv_conf_mirror()
        return True
    default = default_tv_apps()
    os.makedirs(os.path.dirname(TV_APPS_CONF), exist_ok=True)
    atomic_write(TV_APPS_CONF, json.dumps(default, ensure_ascii=False, indent=2),
                 mode=0o644)
    log("已生成 TV 应用清单：%s（默认五个应用）" % TV_APPS_CONF)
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
# 音乐TV 已并入本包随包分发（native/music-tv -> /usr/local/bin/fnos-tv-music），
# 独立 fpk「fn-music-tv」退役。过渡期（独立应用还没卸载）不让它进「电视桌面
# 应用」候选列表，避免 discover 又把应用中心入口扫回来。这个包名不进
# contracts：契约包按装机副本优先加载（/usr/local/bin），新常量得装包后才
# 生效，单测会先在这里炸——本地写死更省事。
TV_APPS_SKIP_PKGS.add("fn-music-tv")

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
    if got in (TV_ENTRY_DEFAULT, TV_ENTRY_USER, TV_ENTRY_AUTO):
        return got
    prev = str(prev or "").strip().lower()
    if prev in (TV_ENTRY_DEFAULT, TV_ENTRY_USER, TV_ENTRY_AUTO):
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
        if a.get("added_by") in (TV_ENTRY_DEFAULT, TV_ENTRY_USER, TV_ENTRY_AUTO):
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
    "光鸭云盘 TV": "光鸭云盘",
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
# 「老米TV桌面」入口，和内置的「桌面面板」重复。
OWN_APP_NAMES = {"fnos-desktop", "老米TV桌面", "飞牛TV桌面"}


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
    """应用自带电视端 *-run 启动器：先查 target/bin，再查 target/tv。"""
    if not pkg:
        return ""
    for sub in ("bin", "tv"):
        base = os.path.join(base_root, pkg, "target", sub)
        strict = os.path.join(base, pkg + "-run")
        if os.path.isfile(strict) and os.access(strict, os.X_OK):
            return strict
        try:
            names = sorted(os.listdir(base))
        except OSError:
            continue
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
        # 应用中心改名后，老 tv_apps.json/home 仍用旧名字：扫描结果统一成
        # 老名字，原生目录合并才能按名字迁移并保留首页钉位。
        name = TV_APP_RENAMES.get(name, name)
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


def native_catalog(existing_apps=None):
    return _native_apps.merge_native_catalog(
        existing_apps, discover_installed_apps, auto_origin=TV_ENTRY_AUTO,
        resolve_icon=resolve_icon_field, log=log)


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

PLYMOUTH_CONFIG_BODY = """# 由老米TV桌面写入：把默认启动主题指向本应用的主题。
# 卸载时会还原成安装前记录的主题（%s）。
[Daemon]
Theme=%s
""" % (PLYMOUTH_BAK, PLYMOUTH_THEME_NAME)
















GRUB_DEFAULT = "/etc/default/grub"
GRUB_CMDLINE_LINUX_DEFAULT = "GRUB_CMDLINE_LINUX_DEFAULT="










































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








_SD = {"ok": None, "checked": 0.0, "ttl": 15.0}














OPS_PATH = os.path.join(PKGVAR, "ops.state")


_OPS_IDLE = {"action": "", "running": False, "ok": True, "error": "", "ts": 0}














# --------------------------------------------- 视频 / 音频驱动（体检 / 安装 / 回滚）

HW_STATE_PATH = os.path.join(PKGVAR, "hw.state")




























PRIV_FILE_PATHS = [
    "/etc/sudoers.d/fnos-desktop",
    "/usr/lib/fntv",
    "/run/fntv",
    "/var/lib/fnos-desktop/home",
]
PRIV_UNITS = ["fnos-desktop-panel.service", "fntv-install.service",
              "fntv-desktop@.service", "fntv-hw@.service",
              "fntv-autostart@.service", "fntv-desktop-apply.service",
              "fntv-privd.service", "fntv-privd.socket",
              "fntv-privd@.service", "fntv-gwfix.service",
              "fnos-tv-monitor.service", "fnos-tv-monitor.timer"]
# 桌面会话内的服务（2.7.83）：装在 /etc/systemd/user，由 fntv-session.target
# 分组启停。卸载时要先把各用户的会话组停下再删文件——它们没有 [Install]，
# 删了文件不等于停掉正在跑的进程。
USER_UNITS = ["fntv-session.target", "fntv-side@.service",
              "fntv-voice@.service", "fntv-remote.service"]
USER_UNITS_DIR = "/etc/systemd/user"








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
    if PACKAGE_MODE:
        try:
            data = _root_status_impl()
        except Exception as exc:                   # noqa: BLE001
            log("状态采集失败：%r" % (exc,))
            data = {}
    elif am_root():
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
    services = get_services()
    if PACKAGE_MODE:
        user = BUNDLE_USER
        try:
            import fnos_tv_bundle as _bundle
            _rt = _bundle.runtime_root(PKGVAR)
            _desk_on = _bundle.desktop_running(_rt)
            _desk_state = _bundle.read_desktop_state(_rt)
        except Exception:                          # noqa: BLE001
            _desk_on = False
            _desk_state = {}
        try:
            _audio = audio_state(user)
        except Exception:                          # noqa: BLE001
            _audio = {"sinks": [], "default": "", "server": False}
        return {
            "app": APP, "version": _detect_version(),
            "conf": redact_conf(conf),
            "panel_pwd_set": bool(conf.get("panel_pwd")),
            "panel_must_change": bool(
                norm_bool(conf.get("panel_must_change"), "0") == "1"
                or panel_pwd_stored_is_default(conf.get("panel_pwd"))),
            "de_label": DE_MAP["tv"][0],
            "de_ready": True,
            "de_session": True,
            "de_session_file": "package:cage+xwayland",
            "de_session_id": "package",
            "de_files_missing": [],
            "session_runtime_missing": [],
            "tv_launcher_ready": tv_launcher_ready(),
            "desktop_running": _desk_on,
            "desktop_starting": bool(_desk_state.get("starting")) and not _desk_on,
            "desktop_error": str(_desk_state.get("error") or ""),
            "desktop_renderer": str(_desk_state.get("renderer") or ""),
            "desktop_user": user,
            "desktop_uid": os.getuid(),
            "autostart_enabled": str(conf.get("autostart") or "1") == "1",
            "running_de": user if _desk_on else "",
            "de_mismatch": False,
            "login_diag": [],
            "base_ready": True,
            "audio_ready": bool(_audio.get("sinks")),
            "audio_sinks": list(_audio.get("sinks") or []),
            "lightdm_active": _desk_on,
            "lightdm_enabled": True,
            "lightdm_state": "active" if _desk_on else "inactive",
            "stop_issue": "",
            "systemd_ok": True,
            "default_target": "package",
            "sessions": ([{"session": "package", "uid": str(os.getuid()),
                           "user": user, "seat": "seat0"}] if _desk_on else []),
            "lightdm_pullers": [],
            "root_has_password": False,
            "locale_ok": True,
            "home_ok": True,
            "audio_state": _audio,
            "install": services.installer.state(),
            "deps": deps_summary(),
            "apt_issue": "",
            "ops": services.tasks.status("desktop"),
            "ops_monitor": read_public_snapshot(),
            "install_steps": read_install_steps(limit=20),
            "hw": services.tasks.status("hw"),
            "hw_last": (hw_driver.cached() if hw_driver is not None else None),
            "hw_available": hw_driver is not None,
            "log": tail_log(30),
            "package_mode": True,
        }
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
            or panel_pwd_stored_is_default(conf.get("panel_pwd"))),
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
        # 这里刻意不用 root_status 的 30 秒缓存：面板上「音频输出」点一下就
        # 要看到结果，缓存会把界面卡在旧设备上最多半分钟，用户以为按钮没生效。
        # audio_state 自己带 3 秒短缓存，成本可控。
        "audio_state": audio_state(conf["user"]),
        "install": services.installer.state(),
        # 依赖台账自检摘要：只做 which/exists/find_spec，不起子进程
        #（台账在 fntv_contracts.deps，明细用 `panel.py deps` 看）。
        "deps": deps_summary(),
        "apt_issue": tail_apt_issue(),
        "ops": services.tasks.status("desktop"),
        "ops_monitor": read_public_snapshot(),
        "install_steps": read_install_steps(limit=20),
        # 驱动体检结果很贵（子进程 + dpkg -V 约 1 秒），绝不放进这个每 2 秒
        # 轮询一次的接口；这里只回「上一次体检的缓存」和后台动作的状态。
        "hw": services.tasks.status("hw"),
        "hw_last": (hw_driver.cached() if hw_driver is not None else None),
        "hw_available": hw_driver is not None,
        "log": tail_log(30),
    }


# ---------------------------------------------------------------- HTTP 面板


# 空密码 + 非内网来源时的落地页。这里不能给登录表单：面板根本没有密码可对，
# 表单提交也只会跳回本页，用户会卡在死循环里，所以直接说清原因和两条出路。




# 首登强制改密页。刻意做成「除改密外没有任何出口」：没有跳过按钮、没有导航、
# 浏览器后退也只会回到登录页（改密前 / 一律返回这一页）。后端还有一道守卫，
# 未改密时所有 /api/* 与主界面都 403，改这一页的 DOM 也绕不过去。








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








# 审计 FNTV-01（2026-12-10）：这些接口要么握着密钥（AI 上游/Key、NAS 账号），
# 要么能以 root 装包/起应用。空密码时**只认本机这一跳**，不跟着「同网段免密」
# 一起放宽——否则局域网内任何人改一下 base 就能让面板把已存的 Key 送出去。
# 只对写入生效的敏感路径：GET /api/tv-plugins 是列表（面板页面自己要用），
# POST 同一条路是装/卸/开关插件——后者和 upload 一样能让桌面跑任意代码。
# 应用中心自己的包名规则（小写字母数字 + . _ -）。审计 FNTV-07：
# 以前只禁 "/"，"pkg=.." 能过 isdir("/var/apps/..") 那一关。

# 「默认密码未改」状态下仅这两条路可用：改密页与改密接口。其余一切（主界面、
# 状态、配置、装包、启应用）都不放行——这是「首装强制改密、不可绕过」的闸。




# ---------------------------------------------------------------- CLI 入口

# 原生入口允许的可执行文件位置：只放应用中心装的包和随包发的 /usr/local/bin。
# 桌面用户对这些目录没有写权限，管理员也不会把 shell 塞进去。
_NATIVE_CMD_ROOTS = ("/usr/local/bin/", "/usr/local/apps/", "/var/apps/")
_NATIVE_CMD_VOL_RE = re.compile(r"^/vol[0-9]+/@appcenter/")
# 参数里出现这些字符就不当参数看：它们只在 shell 里有意义，说明写的人
# 以为是 shell 命令。直接拒绝，比猜他想干什么安全。
_NATIVE_ARG_BAD_RE = re.compile(r"[;|&$`<>(){}\[\]*?~!\"'\\\r\n\t]")












_DEAD_ENTRIES_REPORTED = set()


# ---- 插件（面板「插件」页）
PLUGIN_CLI = "/usr/local/bin/fnos-tv-plugin"
PLUGIN_UPLOAD_MAX = 16 * 1024 * 1024


# ---- 首页 5×4 网格（拖动摆放，不许重叠）
















# 随包自带的内置插件：源码在 app/server/builtin-plugins/（打包时从
# plugins/examples/ 拷进来），安装时扫一遍、缺哪个补哪个，装进注册表但
# enabled=False——桌面默认不显示，用户在面板「插件」页点「启用」才上桌面。
BUILTIN_PLUGIN_IDS = ("weather", "sysmon", "pet_douya")






_PLUGIN_SANDBOX_CACHE = {"at": 0.0, "ok": None, "reason": ""}




























def cmd_desktop_apply(_args):
    if PACKAGE_MODE:
        print(json.dumps({"ok": True, "mode": "package"}, ensure_ascii=False))
        return 0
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


def music_tv_config_info():
    """找桌面用户的音乐TV 配置：返回 (用户名, 家目录, 配置文件路径)。

    配置属于桌面用户（~/.config/fn-music-tv/config.json，0600），面板用户
    读不了也写不了；root 侧动作必须降权到该用户执行（否则 root 一写，文件
    属主变成 root，应用下次就写不动了）。用户枚举与影视TV 同一份清单。
    """
    for name in media_tv_users():
        home = user_home(name)
        if not home:
            continue
        p = os.path.join(home, ".config", "fn-music-tv", "config.json")
        if os.path.isfile(p) or os.path.isdir(os.path.dirname(p)):
            return name, home, p
    return "", "", ""


def cmd_music_web(_args):
    """root 侧执行音乐TV 设置动作（helper 动词 music-web 落到这里）。

    读 /run/fntv/musicweb.json 的 {"op":..., "payload":...}，setuid 到桌面
    用户后加载随包 webconfig 的逻辑层执行，结果 JSON 打 stdout，带 "_code"
    （HTTP 语义状态码，面板侧原样回给浏览器）。
    """
    req = _read_spool_json(MUSIC_SPOOL) or {}
    op = str(req.get("op") or "").strip()
    payload = req.get("payload") if isinstance(req.get("payload"), dict) else {}
    allowed = ("state", "test", "save", "settings", "cache-clear", "restart")
    if op not in allowed:
        print(json.dumps({"ok": False, "_code": 400,
                          "error": "未知动作：%r" % op}, ensure_ascii=False))
        return 1
    try:
        user, home, cfg_path = music_tv_config_info()
        if not user:
            raise RuntimeError("没找到音乐TV 的配置目录：先在电视上打开一次「音乐TV」再回来")
        ent = pwd.getpwnam(user)
        # 降权：先组后用户，顺序错了就回不去了（本进程一次性，不回去）。
        os.initgroups(user, ent.pw_gid)
        os.setgid(ent.pw_gid)
        os.setuid(ent.pw_uid)
        os.environ["HOME"] = home
        os.environ["USER"] = user
        try:
            os.chdir(home)
        except OSError:
            os.chdir("/tmp")
        # webconfig 的逻辑层在面板 part 里（root 路径同一份实现，别复制）。
        code, result = music_web_root_execute(op, payload, cfg_path)
        result = dict(result)
        result["_code"] = code
        print(json.dumps(result, ensure_ascii=False))
        return 0 if code < 400 else 1
    except Exception as exc:                       # noqa: BLE001
        print(json.dumps({"ok": False, "_code": 500, "error": str(exc)},
                         ensure_ascii=False))
        return 1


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


def cmd_voice_save(_args):
    """helper 动作 voice-config：把投递的语音配置以 root 写入 shared。

    面板以 fnos-desktop 运行，不能直接写桌面用户家目录（0700）也不能
    改属组；这里用 safe_paths 不跟随链接地原子写 canonical 路径，并把
    属主设成面板用户、属组设成桌面用户主组、权限 0640。
    """
    if (not am_root()) and (not PACKAGE_MODE):
        print(json.dumps({"ok": False, "error": "需要 root 权限"},
                         ensure_ascii=False))
        return 1
    try:
        body = safe_paths.read_file(VOICE_SPOOL, max_bytes=256 * 1024)
        req = json.loads(body)
        if not isinstance(req, dict):
            raise ValueError("投递内容不是 JSON 对象")
        saved = write_voice_config(req)
    except Exception as exc:                       # noqa: BLE001
        print(json.dumps({"ok": False, "error": str(exc)},
                         ensure_ascii=False))
        return 1
    print(json.dumps({"ok": True, "engine": saved.get("engine")},
                     ensure_ascii=False))
    return 0


def cmd_voice_migrate_root(_args):
    """安装/升级时把旧家目录 voice.json 迁到 shared（root 动作）。"""
    if (not am_root()) and (not PACKAGE_MODE):
        print(json.dumps({"ok": False, "error": "需要 root 权限"},
                         ensure_ascii=False))
        return 1
    shared = voice_conf_path()
    result = {"ok": True, "migrated": False, "path": shared}
    try:
        if shared and os.path.lexists(shared):
            existing = None
            try:
                existing = json.loads(
                    safe_paths.read_file(shared, max_bytes=256 * 1024))
            except Exception:                      # noqa: BLE001
                existing = None
            if isinstance(existing, dict):
                result["reason"] = "shared-exists"
                print(json.dumps(result, ensure_ascii=False))
                return 0
        user = (os.environ.get("FNTV_DESKTOP_USER")
                or read_conf().get("user") or detect_user())
        home = user_home(user)
        legacy = (os.path.join(home, ".config", "fnos-desktop", "voice.json")
                  if home else "")
        if not legacy or not os.path.lexists(legacy):
            result["reason"] = "no-legacy"
            print(json.dumps(result, ensure_ascii=False))
            return 0
        data = json.loads(safe_paths.read_file(legacy, max_bytes=256 * 1024))
        if not isinstance(data, dict):
            raise ValueError("旧语音配置不是 JSON 对象")
        saved = write_voice_config(data)
        result["migrated"] = True
        result["engine"] = saved.get("engine")
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except Exception as exc:                       # noqa: BLE001
        result["ok"] = False
        result["error"] = str(exc)
        print(json.dumps(result, ensure_ascii=False))
        return 1


def cmd_status_root(_args):
    print(json.dumps(_root_status_impl(), ensure_ascii=False))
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
        # 只写相册自己的凭据，不联动影视TV / 音乐TV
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

    # 音频输出手动切换的命令行入口（面板按钮走同一个实现）：留空 = 恢复自动
    p = sub.add_parser("audio-sink")
    p.add_argument("sink", nargs="?", default="")
    p.set_defaults(func=cmd_audio_sink)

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

    p = sub.add_parser("music-web")
    p.set_defaults(func=cmd_music_web)

    p = sub.add_parser("local-token-sync")
    p.set_defaults(func=cmd_local_token_sync)

    p = sub.add_parser("status-root")
    p.set_defaults(func=cmd_status_root)

    p = sub.add_parser("mic-boost")
    p.set_defaults(func=cmd_mic_boost)

    p = sub.add_parser("status")
    p.set_defaults(func=cmd_status)

    # 运行时依赖自检：按 fntv_contracts.deps 台账逐项探测，只读不改。
    p = sub.add_parser("deps")
    p.add_argument("--json", action="store_true", help="输出 JSON")
    p.add_argument("--strict", action="store_true", help="缺硬依赖时退出码 1")
    p.set_defaults(func=cmd_deps)

    # 本地主动探活与告警（fnos-tv-monitor.timer 调用；--once 只跑一轮）
    p = sub.add_parser("ops-monitor")
    p.add_argument("--once", action="store_true", default=True)
    p.add_argument("--state-dir", default="")
    p.add_argument("--json", action="store_true")
    p.add_argument("--maintenance", type=float, default=0,
                   help="设置维护窗口秒数（抑制预期重启类告警）")
    p.add_argument("--reason", default="manual")
    p.add_argument("--clear-maintenance", action="store_true")
    p.set_defaults(func=cmd_ops_monitor)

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

    # 安装完成后自动补 Vosk 模型（仓库不再随包），也供面板手动重试。
    p = sub.add_parser("voice-vosk-ensure")
    p.set_defaults(func=lambda a: cmd_voice_vosk_ensure(a))

    # 特权 helper 写语音配置：面板非 root，经 /run/fntv/voice.json 投递。
    p = sub.add_parser("voice-save")
    p.set_defaults(func=cmd_voice_save)

    # 升级迁移：旧版语音配置在桌面用户家目录，搬迁到 shared/voice.json。
    p = sub.add_parser("voice-migrate-root")
    p.set_defaults(func=cmd_voice_migrate_root)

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


# 飞牛统一网关入口由应用中心读取 app/ui/config 中的 gatewaySocket /
# gatewayPrefix 注册，并自动写入应用中心内部表。应用本身不再直连数据库，
# 也不通过 root 去重启平台网关或重拉应用，避免依赖未公开的内部接口。
GATEWAY_PREFIX = "/app/fnos-desktop"
GATEWAY_SOCKET = "/var/apps/%s/target/app.sock" % APP
GATEWAY_PATH = "/app/fnos-desktop/"


def gateway_status():
    """只读诊断：应用自带的 socket 与入口配置是否就位（不访问内部数据库）。"""
    out = {}
    try:
        out["socket"] = GATEWAY_SOCKET
        out["socket_exists"] = os.path.exists(GATEWAY_SOCKET)
        out["prefix"] = GATEWAY_PREFIX
        out["config"] = {
            "url": "/app/fnos-desktop/",
            "gatewaySocket": "app.sock",
            "gatewayPrefix": GATEWAY_PREFIX,
        }
    except Exception as exc:                       # noqa: BLE001
        out["error"] = repr(exc)
    return out


def bootstrap_serve_state():
    """面板 serve 启动前的幂等自愈：插件注册表、清单排位、本机口令。

    包用户架构下应用中心升级只拉起 cmd/main → panel.py serve，不再执行旧
    安装流程里的登记步骤。这里把随包内置插件补进注册表，并把历史保存弄丢
    的默认应用排位补回；两件事都幂等且不覆盖用户已有选择。
    """
    if tv_plugin is not None:
        # 插件数据目录（/var/lib/fnos-tv）随面板起一次就够：老位置里的插件
        # 在这里搬过来，之后升级不再丢。
        try:
            tv_plugin.ensure_data_root()
        except Exception as exc:               # noqa: BLE001
            log("插件数据目录初始化失败：%r" % (exc,))
        # 随包内置插件（天气 / 仪表盘 / 豆芽）每次 serve 启动幂等地补进
        # 注册表：包用户架构下应用中心升级走的是 cmd/main → 面板 serve，
        # 不会跑旧安装流程里的「登记内置插件」步骤，全新安装机器插件页
        # 因此是空的（真机 2026-12-21 踩到）。已登记的不动用户开关。
        try:
            ensure_builtin_plugins()
        except Exception as exc:               # noqa: BLE001
            log("内置插件登记失败：%r" % (exc,))
    # 老清单若因历史保存丢过默认项钉位（面板保存曾把 pos 抹掉），
    # 启动时按设计排位补回；已经带着 pos 的条目一条都不碰。
    try:
        apply_default_positions()
    except Exception as exc:                   # noqa: BLE001
        log("默认应用补排位失败：%r" % (exc,))
    # 本机回环口令趁启动先落盘：桌面那边的语音问答第一句就能带上，
    # 不用等谁先撞一次 401 才生成（见 local_auth.py）。
    if local_auth is not None:
        try:
            local_auth.ensure()
        except Exception as exc:               # noqa: BLE001
            log("本机口令初始化失败：%r" % (exc,))
    if ai_bridge is not None: ai_bridge.start_default_monitor()

def main():
    ap = build_parser()
    args = ap.parse_args()
    if not getattr(args, "func", None):
        ap.print_help()
        return 1
    if "serve" in sys.argv[1:]:
        bootstrap_serve_state(); start_audio_watch(read_conf().get("user") or detect_user())
    try:
        return args.func(args) or 0
    except Exception as exc:  # noqa: BLE001
        print("执行失败: %s" % exc, file=sys.stderr)
        return 1


# ---------------------------------------------------------------- 模块装配
# panel.py 只保留配置/状态/CLI 这些粘合层；路由、安装、音频、显示、语音、
# 前端静态文件分别在 panel_routes / panel_install / panel_audio /
# panel_display / panel_voice / panel_static；路由处理再按业务域拆在
# panel_routes_{system,media,ai,tv}，由 panel_routes.Handler 继承。每个部分都注入同一个面板模块
# 实例（_P），因此 monkeypatch panel.<name> 与直接调用行为完全一致。
import importlib.util as _importlib_util


class _PanelProxy:
    """读 panel.py 当前 globals 的代理；测试 monkeypatch panel.x 后立刻可见。"""

    __slots__ = ()

    def __getattr__(self, _name):
        try:
            return globals()[_name]
        except KeyError:
            raise AttributeError(_name) from None


_PANEL_PROXY = _PanelProxy()


def _load_part(_stem):
    _path = os.path.join(os.path.dirname(os.path.abspath(__file__)), _stem + ".py")
    _spec = _importlib_util.spec_from_file_location(
        "%s_%s_%x" % (_stem, os.getpid(), id(_spec_holder)), _path)
    _mod = _importlib_util.module_from_spec(_spec)
    _mod._P = _PANEL_PROXY
    _spec.loader.exec_module(_mod)
    return _mod


_spec_holder = object()
_PARTS = {}                                      # stem -> module（供运维/测试取回）
for _stem in ("panel_static", "panel_voice", "panel_install", "panel_audio",
              "panel_display", "panel_routes_system", "panel_routes_media",
              "panel_routes_ai", "panel_routes_tv", "panel_routes",
              "panel_musicweb", "panel_deps", "panel_ops"):
    _part = _load_part(_stem)
    _PARTS[_stem] = _part
    for _name in _part.__all__:
        globals()[_name] = getattr(_part, _name)

if hw_driver is not None:
    hw_driver.configure(va_env=va_env_for_probe)

Handler.server_version = "fnos-desktop/" + _detect_version()


# ---------------------------------------------------------------- 服务装配
# composition root：具体实现只在这里构造一次，再显式交给 HTTP server。
# 路由/Handler 通过 services 接口访问配置与认证，不再直接摸模块 globals。
_SERVICES = None


def build_services():
    """按当前模块配置构造一套独立服务（测试可显式调用得到干净实例）。"""
    config = PanelConfigStore(
        read_fn=lambda: read_conf(),
        write_fn=lambda values: write_conf(values),
        redact_fn=lambda conf: redact_conf(conf),
    )
    auth = PanelAuthService(
        config,
        password_matches=lambda supplied, stored: panel_pwd_matches(supplied, stored),
        stored_is_default=lambda stored: panel_pwd_stored_is_default(stored),
        hash_password=lambda password: hash_panel_pwd(password),
        norm_bool=lambda value, default="0": norm_bool(value, default),
        default_user=DEFAULT_PANEL_USER,
        default_pwd_hash=DEFAULT_PANEL_PWD_HASH,
        token_store=TOKENS,
        token_ttl=TOKEN_TTL,
        clock=lambda: time.time(),
        token_factory=lambda: secrets.token_urlsafe(32),
        const_eq=lambda a, b: _const_eq(a, b),
    )
    tasks = PanelTaskManager(
        starters={
            "install": lambda: start_install_async(),
            "desktop": lambda action: desktop_action_async(action),
            "hw": lambda action: hw_action_async(action),
        },
        statuses={
            "install": lambda: get_state(),
            "desktop": lambda: get_ops(),
            "hw": lambda: get_hw_state(),
        },
    )
    installer = PanelInstaller(
        start_fn=lambda: start_install_async(),
        state_fn=lambda: get_state(),
    )
    nas = PanelNasClient(
        config,
        apply_album_creds=lambda conf: apply_album_creds(conf),
        login_media=lambda server, username, password: media_tv_login(
            server, username, password),
        login_media_via_helper=lambda server, username, password: media_tv_login_via_helper(
            server, username, password),
    )
    return PanelServices(config=config, auth=auth,
                         tasks=tasks, installer=installer, nas=nas)


def get_services():
    global _SERVICES
    if _SERVICES is None:
        _SERVICES = build_services()
    return _SERVICES


if __name__ == "__main__":
    sys.exit(main())