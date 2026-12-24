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
        if t != "native" and not available(a.get("url")):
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
