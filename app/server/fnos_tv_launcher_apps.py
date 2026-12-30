#!/usr/bin/env python3
# coding: utf-8
"""启动器的应用可用性与原生启动命令校验。

从 fnos-tv-launcher.py 拆出的显式模块：磁贴可用性（NAS 应用是否安装、
第三方入口端口是否仍有归属应用、本地代理是否依赖上游应用）、清单去重，
以及原生入口命令的 argv 安全校验。

本模块只依赖标准库与 fntv_contracts，不读取启动器全局。需要外部状态的
函数通过可选关键字参数接收依赖（检查函数、路径白名单、所有者缓存），
生产调用使用默认值，测试可直接注入，避免 monkeypatch 启动器模块。
"""

import glob
import json
import os
import re
import shlex
import time
from urllib.parse import urlsplit

from fntv_contracts import apps as C_APPS

# NAS 应用页面路径 -> fnOS 应用包名。用来判断「这个磁贴指向的应用到底装没装」，
# 没装就不该出现在电视桌面上（点开只会 502）。
NAS_APP_BY_PATH = (("/v/", "trim.media"), ("/music/", "trim.music"),
                   ("/p/", "trim.photos"))
APP_CHECK_DIRS = ("/usr/local/apps/@appcenter", "/var/apps")


def nas_app_installed(pkg, check_dirs=APP_CHECK_DIRS):
    return any(os.path.isdir(os.path.join(d, pkg)) for d in check_dirs)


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
_PORT_CONFIG_GLOB = "/var/apps/*/target/ui/config"


def port_installed(port, *, owners=None, ttl=None,
                   config_glob=_PORT_CONFIG_GLOB):
    """本机是否还有应用监听这个端口（第三方自带端口的入口用）。"""
    if not port:
        return False
    cache = _PORT_OWNERS if owners is None else owners
    lifetime = _PORT_OWNERS_TTL if ttl is None else ttl
    hit = cache.get(port)
    if hit and (time.monotonic() - hit[1]) < lifetime:
        return hit[0]
    ok = False
    for cfg in glob.glob(config_glob):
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
    cache[port] = (ok, time.monotonic())
    return ok


def app_available(url, *, local_proxy_deps=None, nas_check=None, port_check=None):
    """入口是否真的可用：自建服务按上游应用判断，NAS 应用按包是否安装判断。"""
    deps = LOCAL_PROXY_DEPS if local_proxy_deps is None else local_proxy_deps
    installed = nas_app_installed if nas_check is None else nas_check
    listening = port_installed if port_check is None else port_check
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
        dep = deps.get(port)
        if dep:
            return installed(dep)
        return True
    if host == "nas-host" and port:
        return listening(port)
    path = parts.path or "/"
    for prefix, pkg in NAS_APP_BY_PATH:
        if path.startswith(prefix):
            return installed(pkg)
    return True


def filter_available(apps, *, available_fn=None):
    """滤掉指向未安装应用的入口，并按 URL 去重。

    面板自动扫描会把本应用自己（老米TV桌面，18620）也写进清单，和内置的
    桌面面板指向同一地址，屏幕上就出现两个一样的入口、其中一个还没图标。
    """
    available = app_available if available_fn is None else available_fn
    out = []
    seen = {}
    for a in apps or []:
        if not isinstance(a, dict):
            continue
        t = str(a.get("type") or "").strip().lower()
        # 纯原生模式：旧清单里的网页入口不再进桌面，只保留原生/插件/语音。
        if t not in ("native", "plugin", "voice"):
            continue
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
        if t == "voice":
            key = "voice:" + str(a.get("name") or "").strip()
            if key in seen:
                continue
            seen[key] = a
            out.append(a)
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


# 原生入口允许的可执行文件位置（与面板 native_cmd_ok 同一份规则）。
_NATIVE_ROOTS = ("/usr/local/bin/", "/usr/local/apps/", "/var/apps/")
_NATIVE_VOL_RE = re.compile(r"^/vol[0-9]+/@appcenter/")


def _native_path_ok(path, *, roots=_NATIVE_ROOTS, vol_re=_NATIVE_VOL_RE):
    if ".." in str(path).split("/"):
        return False
    if path.startswith(roots) or vol_re.match(path):
        return True
    return False


def _native_argv(cmd, *, path_ok=None):
    """把清单里的 native cmd 拆成 argv；不合规返回 None。

    审计 2026-12-09（F-02）：这里原来直接 proc.start("/bin/sh", ["-c", cmd])，
    面板里存的任何字符串都会变成 shell 命令。现在只接受「白名单目录下的
    绝对路径 + 普通参数」，直接 exec，不经过 shell。
    """
    check = _native_path_ok if path_ok is None else path_ok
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
    if not check(exe) or not check(os.path.realpath(exe)):
        return None
    return argv


# ---- 手机遥控设置页要显示的电视状态（只给文字，不截图） ----
# 页内状态由启动器每秒轮询一次当前 Web 应用；原生应用则读当前窗口标题。
# 纯标准库，不 import Qt / 启动器全局，便于单测。
import subprocess as _subprocess

_MEDIA_STATUS_JS = r"""(function(){
  var out={playing:false,media_title:'',doc_title:'',og_title:''};
  try{out.doc_title=(document.title||'').trim();}catch(e){}
  try{
    var meta=document.querySelector('meta[property="og:title"],meta[name="title"]');
    if(meta) out.og_title=(meta.content||'').trim();
  }catch(e){}
  try{
    var ms=(navigator.mediaSession&&navigator.mediaSession.metadata);
    if(ms&&ms.title) out.media_title=ms.title;
  }catch(e){}
  try{
    var els=document.querySelectorAll('video,audio');
    for(var i=0;i<els.length;i++){
      var m=els[i];
      if(!m.paused && !m.ended && m.readyState>=1){
        out.playing=true;
        if(!out.media_title) out.media_title=m.getAttribute('title')||m.getAttribute('data-title')||'';
      }
    }
  }catch(e){}
  return JSON.stringify(out);
})()"""


def clean_media_title(raw, app=""):
    s = " ".join(str(raw or "").split())
    for suffix in (" - mpv", " — mpv", " | mpv", " - VLC", " - VLC media player"):
        if s.endswith(suffix):
            s = s[:-len(suffix)].strip()
    for prefix in ("mpv: ", "mpv - ", "VLC: "):
        if s.startswith(prefix):
            s = s[len(prefix):].strip()
    if s.lower() in ("mpv", "vlc", "fnos-tv-launcher"):
        s = ""
    # 窗口标题常直接就是应用名（音乐TV 的窗口叫「音乐tv」），别让遥控器
    # 显示成「音乐TV · 正在播放 音乐tv」。
    if s and app and s.casefold() == str(app).strip().casefold():
        s = ""
    if len(s) > 120:
        s = s[:119] + "…"
    return s


def parse_web_status(raw):
    if isinstance(raw, dict):
        return raw
    try:
        obj = json.loads(str(raw or ""))
    except (TypeError, ValueError):
        return {}
    return obj if isinstance(obj, dict) else {}


def web_status_callback(win, raw):
    try:
        win._web_status = parse_web_status(raw)
        win._web_status_at = time.time()
    except Exception:
        pass


def _active_window_title(win):
    """当前前台窗口标题；优先当前激活窗口，退而按原生进程 pid 找。"""
    try:
        r = _subprocess.run(["xdotool", "getactivewindow", "getwindowname"],
                            capture_output=True, text=True, timeout=0.6)
        title = (r.stdout or "").strip()
        if title and title != "fnos-tv-launcher":
            return title
    except Exception:
        pass
    proc = getattr(win, "_native_proc", None)
    if proc is None:
        return ""
    try:
        pid = int(proc.processId())
        if pid > 0:
            ids = _subprocess.run(
                ["xdotool", "search", "--onlyvisible", "--pid", str(pid), "--name", "."],
                capture_output=True, text=True, timeout=0.6).stdout.split()
            for wid in reversed(ids):
                if not wid.isdigit():
                    continue
                r = _subprocess.run(["xdotool", "getwindowname", wid],
                                    capture_output=True, text=True, timeout=0.6)
                title = (r.stdout or "").strip()
                if title:
                    return title
    except Exception:
        pass
    return ""


def native_display_name(app_name, cmd):
    """原生应用在前台/遥控器状态里显示的名字。"""
    name = str(app_name or "").strip()
    low = str(cmd or "").lower()
    if "fnos-tv-voice-music.py" in low or "fn-music-tv" in low:
        return "音乐TV"
    return name


def parse_music_voice_title(text):
    """从语音点歌进程的输出里提取当前曲名（如「算你狠 - 陈小春」）。"""
    out = ""
    for line in str(text or "").splitlines():
        m = re.match(r"^\[music-voice\]\s+(.+?)(?:\s+\(scanned \d+\))?\s*$",
                     line.strip())
        if m and m.group(1).strip():
            out = m.group(1).strip()
    return out


def tv_status_tick(win):
    """由启动器定时器调用；1 秒最多轮询一次，失败静默不影响遥控。"""
    now = time.monotonic()
    last = getattr(win, "_tv_status_poll_at", None)
    if last is not None and now - float(last) < 1.0:
        return
    win._tv_status_poll_at = now
    try:
        page = str(win.page_name() or "")
    except Exception:
        page = ""
    if getattr(win, "_native_proc", None) is not None:
        # 原生应用前台时启动器窗口是隐藏的，stack 停在 home；状态只能看
        # _native_proc，不能按 page_name() 判成首页。
        title = _active_window_title(win)
        app = str(getattr(win, "_current_app_name", "") or "")
        cleaned = clean_media_title(title, app)
        if cleaned:
            win._native_title = cleaned
        return
    if page == "web":
        try:
            web = getattr(win, "web", None)
            if web is not None:
                web.page().runJavaScript(
                    _MEDIA_STATUS_JS, 0, lambda raw, w=win: web_status_callback(w, raw))
        except Exception:
            pass


def tv_status_snapshot(win):
    """当前电视状态：首页或某个应用，以及应用正在播放的内容（纯文字）。"""
    try:
        page = str(win.page_name() or "home")
    except Exception:
        page = "home"
    native = getattr(win, "_native_proc", None)
    if page in ("home", "list") and native is None:
        return {"mode": "home", "page": page, "app": "", "content": "",
                "playing": False}
    if native is not None:
        page = "native"
    app = str(getattr(win, "_current_app_name", "") or "")
    playing = False
    content = ""
    if page == "web":
        st = getattr(win, "_web_status", None) or {}
        if not isinstance(st, dict):
            st = {}
        playing = bool(st.get("playing"))
        content = clean_media_title(
            st.get("media_title") or st.get("og_title") or st.get("doc_title"), app)
    else:
        playing = native is not None
        content = clean_media_title(getattr(win, "_native_title", ""), app)
    if content and app and content == app:
        content = ""
    return {"mode": "app", "page": page, "app": app, "content": content,
            "playing": playing}


