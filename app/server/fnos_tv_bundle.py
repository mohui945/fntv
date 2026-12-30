#!/usr/bin/python3
# coding: utf-8
"""包用户模式运行时：bwrap 叠加运行目录、cage/Xwayland 桌面与生命周期守护。

本模块只在 `run-as=package` 的安装形态下使用，不依赖 root、systemd、lightdm
或 apt。它做四件事：

1. 把应用私有目录（TRIM_PKGVAR/runtime）挂到桌面代码历史上硬编码的
   /usr/local/bin、/usr/local/share/fnos-tv*、/var/lib/fnos-tv、/run/fntv；
2. 提供最小 `systemctl --user` 兼容命令，用 pid 文件托管启动器需要的
   本地后端/语音/遥控服务；
3. 用 `cage` + `Xwayland` 以包用户直接接管 DRM 显示，保留原 X11 桌面栈；
4. 作为后台守护进程同时托管面板与桌面，响应面板的桌面启停请求。
"""
from __future__ import annotations

import errno
import json
import os
import pwd
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
import uuid

# 端口唯一来源：app/lib/fntv_contracts/ports.py（默认面板端口只在契约里写一次）。
_LIB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "lib")
if _LIB not in sys.path:
    sys.path.insert(0, _LIB)
from fntv_contracts import ports as _PORTS
import fnos_tv_diag as diag

APP = "fnos-desktop"

# cage/wlroots 启动失败时不会自己退出，会在日志里留下这些致命错误后卡住。
# Supervisor 读到它们（或等不到 Xwayland 的 X0 socket）就认定启动失败，
# 自动切到软件渲染重试，不再把卡死的进程误报成「桌面运行中」。
_DESKTOP_FATAL_MARKERS = (
    "Unable to create the wlroots renderer",
    "Failed to initialize EGL context",
    "Unable to open Wayland socket",
    "Could not make device fd drm master",
    "Unable to create the wlroots allocator",
    "Failed to create allocator",
)
# 冷启动时宿主还在忙（面板 bwrap 启动实测可到 35 秒），25 秒就判超时会把
# 正常的首次启动杀掉，紧接着重试又撞上尚未退出的旧 cage（DRM master 仍被
# 占用），最后误停整个桌面。给足 90 秒并在重试前彻底清掉旧进程组。
_DESKTOP_READY_TIMEOUT = 90.0
_DESKTOP_RETRY_DELAY = 30.0


# ---------------------------------------------------------------- 路径/环境

def _env_app_dir(var, default):
    val = (os.environ.get(var) or "").strip()
    if val and os.path.basename(val.rstrip("/")) == APP:
        return val.rstrip("/")
    return default


def app_paths():
    appdest = _env_app_dir("TRIM_APPDEST", "/var/apps/%s/target" % APP)
    if not os.path.isdir(os.path.join(appdest, "server")):
        alt = os.path.join(appdest, "target")
        if os.path.isdir(os.path.join(alt, "server")):
            appdest = alt
    pkgvar = _env_app_dir("TRIM_PKGVAR", "/var/apps/%s/var" % APP)
    pkgconf = _env_app_dir("TRIM_PKGETC", "/var/apps/%s/etc" % APP)
    return appdest, pkgvar, pkgconf


def runtime_root(pkgvar):
    return os.path.join(pkgvar, "runtime")


def package_user():
    # 以真实 euid 为准：runuser/应用中心下 uid 已经是包用户，不能受残留 USER=root 影响。
    if os.getuid() != 0:
        return pwd.getpwuid(os.getuid())
    name = os.environ.get("TRIM_RUN_USERNAME") or APP
    try:
        return pwd.getpwnam(name)
    except KeyError:
        try:
            return pwd.getpwnam(APP)
        except KeyError:
            return pwd.getpwuid(os.getuid())


RUNTIME_SUBDIRS = (
    "bin",
    "share/fnos-tv",
    "share/fnos-tv-voice",
    "var/lib/fnos-tv/shared",
    "var/lib/fnos-tv/secrets",
    "var/lib/fnos-tv/logs",
    "var/lib/fnos-desktop",
    "run/fntv",
    "run/user",
    "tmp",
    "lib-fntv-python",
    "control",
    "services",
    "logs",
)


def ensure_runtime_dirs(rt):
    for rel in RUNTIME_SUBDIRS:
        path = os.path.join(rt, rel)
        os.makedirs(path, exist_ok=True)
    try:
        os.chmod(os.path.join(rt, "tmp"), 0o1777)
    except OSError:
        pass
    run_user = os.path.join(rt, "run", "user")
    try:
        os.chmod(run_user, 0o700)
    except OSError:
        pass
    # package_env() 把 XDG_RUNTIME_DIR 设为 /run/user/<uid>，bwrap 又把
    # runtime/run/user 绑到 /run/user；因此必须真的建出 <uid> 这一层。
    # 旧版本（root 安装期）会顺手建好，laomi 升级后一直有残留目录掩盖了
    # 这个问题；全新机器只有空的 run/user，cage 创建 Wayland socket 时
    # 因 /run/user/<uid> 不存在直接报 “Unable to open Wayland socket:
    # Invalid argument” 退出，桌面因此起不来。
    pw = package_user()
    uid_dir = os.path.join(run_user, str(pw.pw_uid))
    os.makedirs(uid_dir, exist_ok=True)
    try:
        os.chmod(uid_dir, 0o700)
        if os.geteuid() == 0:
            os.chown(run_user, pw.pw_uid, pw.pw_gid)
            os.chown(uid_dir, pw.pw_uid, pw.pw_gid)
    except OSError:
        pass
    # x11 socket dir
    os.makedirs(os.path.join(rt, "tmp", ".X11-unix"), exist_ok=True)
    try:
        os.chmod(os.path.join(rt, "tmp", ".X11-unix"), 0o1777)
    except OSError:
        pass


def _vendor_dir(appdest):
    return os.path.join(appdest, "vendor")


def package_env(appdest, pkgvar, pkgconf, uid=None, user=None, extra=None):
    pw = package_user() if user is None else pwd.getpwnam(user)
    if uid is None:
        uid = pw.pw_uid
    rt = runtime_root(pkgvar)
    vendor = _vendor_dir(appdest)
    default_home = "/vol1/@apphome/%s" % APP
    home = pw.pw_dir or default_home
    candidates = [
        os.environ.get("HOME") or "",
        os.environ.get("TRIM_PKGHOME") or "",
        default_home,
    ]
    for cand in candidates:
        if cand and os.path.isdir(cand) and os.access(cand, os.W_OK):
            home = cand
            break
    env = dict(os.environ)
    libdirs = [os.path.join(vendor, "lib")]
    for sub in ("qt6/lib", "mpv/lib", "pulse/lib"):
        p = os.path.join(vendor, sub)
        if os.path.isdir(p):
            libdirs.append(p)
    old_ld = env.get("LD_LIBRARY_PATH") or ""
    if old_ld:
        libdirs.append(old_ld)
    py_paths = []
    for p in (os.path.join(vendor, "python"), "/usr/local/bin",
              "/usr/lib/fntv/python"):
        if p not in py_paths:
            py_paths.append(p)
    if env.get("PYTHONPATH"):
        py_paths.append(env["PYTHONPATH"])
    env.update({
        "FNOS_TV_PACKAGE_MODE": "1",
        "FNOS_TV_RUNTIME": rt,
        "FNOS_TV_VENDOR": vendor,
        "TRIM_APPDEST": appdest,
        "TRIM_PKGVAR": pkgvar,
        "TRIM_PKGETC": pkgconf,
        "TRIM_RUN_USERNAME": pw.pw_name,
        "HOME": home,
        "XDG_CACHE_HOME": os.path.join(home, ".cache"),
        "XDG_CONFIG_HOME": os.path.join(home, ".config"),
        "XDG_DATA_HOME": os.path.join(home, ".local", "share"),
        "XDG_STATE_HOME": os.path.join(home, ".local", "state"),
        "MESA_SHADER_CACHE_DIR": os.path.join(home, ".cache", "mesa_shader_cache"),
        "USER": pw.pw_name,
        "LOGNAME": pw.pw_name,
        "XDG_RUNTIME_DIR": "/run/user/%d" % uid,
        "DISPLAY": ":0",
        "PATH": "%s:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin" % os.path.join(vendor, "bin"),
        "PYTHONPATH": ":".join(py_paths),
        # 供应链校验锁定 vendor 目录：禁止子进程在包内写 __pycache__/*.pyc
        "PYTHONDONTWRITEBYTECODE": "1",
        "LD_LIBRARY_PATH": ":".join(libdirs),
        "QT_PLUGIN_PATH": os.path.join(vendor, "qt6", "plugins"),
        "QT_QPA_PLATFORM_PLUGIN_PATH": os.path.join(vendor, "qt6", "plugins", "platforms"),
        "QT_QPA_PLATFORM": "xcb",
        "QT_ENABLE_HIGHDPI_SCALING": "0",
        "LIBSEAT_BACKEND": "builtin",
        "SEATD_VTBOUND": "0",
        # 2.7.208：之前这里强制 pixman，cage/Xwayland 整体走 CPU 合成，
        # Xwayland glamor 初始化失败（日志 Failed to initialize glamor,
        # falling back to sw），mpv 的 OpenGL 输出也落到 llvmpipe（4K 下
        # 视频拷贝/缩放全在 CPU）。uid=999 已在 video/render 组、能打开
        # renderD128，改回 GLES2 让 wlroots/Xwayland/mpv 走 Intel GPU；
        # 光标仍禁用硬件平面、DRM 仍用线性缓冲，避免 4K 原子提交 EBUSY。
        # 不强制降级，但允许 wlroots 在 EGL 报告软件渲染时继续：虚拟机/无
        # 可用 DRI 驱动的机器（如 bochs-drm、无 renderD*）此前会直接报
        # "Software rendering detected, please use WLR_RENDERER_ALLOW_SOFTWARE"
        # 并卡在 renderer 创建失败；真 GPU 仍然优先走 GLES2 硬件渲染。
        "WLR_RENDERER": "gles2",
        "WLR_RENDERER_ALLOW_SOFTWARE": "1",
        # i915 4K30 下硬件光标平面与主平面原子提交冲突，内核频繁返回
        # EBUSY（connector HDMI-A-1: Atomic commit failed (pageflip)），
        # wlroots 保留旧帧导致桌面/半屏画面闪一下。改为软件光标随主平面
        # 一次合成提交。
        "WLR_NO_HARDWARE_CURSORS": "1",
        # i915 上 4K 原子提交对 dmabuf modifier 支持不完整时会 EBUSY，
        # 改为线性缓冲提交。
        "WLR_DRM_NO_MODIFIERS": "1",
        "WLR_XWAYLAND": os.path.join(vendor, "bin", "Xwayland"),
        "PULSE_CLIENTCONFIG": os.path.join(vendor, "pulse", "client.conf"),
        "ESPEAK_DATA_PATH": os.path.join(vendor, "share", "espeak-ng-data"),
    })
    if extra:
        env.update(extra)
    return env


def _find_display_card():
    """找接着显示器的 DRM card，给 wlroots 明确指定设备（多卡机器不乱选）。"""
    base = "/sys/class/drm"
    try:
        entries = sorted(os.listdir(base))
    except OSError:
        return ""
    for name in entries:
        if not re.match(r"^card\d+-", name):
            continue
        d = os.path.join(base, name)
        try:
            status = open(os.path.join(d, "status"), encoding="utf-8").read().strip()
            enabled = open(os.path.join(d, "enabled"), encoding="utf-8").read().strip()
        except OSError:
            continue
        if status == "connected" and enabled == "enabled":
            card = name.split("-", 1)[0]
            dev = "/dev/dri/" + card
            if os.path.exists(dev):
                return dev
    return ""


def build_bwrap_argv(appdest, pkgvar, cwd=None):
    rt = runtime_root(pkgvar)
    bwrap_bin = os.path.join(appdest, "vendor", "bin", "bwrap")
    if not (os.path.isfile(bwrap_bin) and os.access(bwrap_bin, os.X_OK)):
        bwrap_bin = "/usr/bin/bwrap"
    argv = [
        bwrap_bin,
        "--die-with-parent", "--new-session",
        "--bind", "/", "/",
        "--dev-bind", "/dev", "/dev",
        "--proc", "/proc",
        "--tmpfs", "/run",
        "--ro-bind-try", "/run/resolvconf", "/run/resolvconf",
        "--ro-bind-try", "/run/dbus", "/run/dbus",
        "--ro-bind-try", "/run/udev", "/run/udev",
        "--dir", "/run/fntv",
        "--bind", os.path.join(rt, "run/fntv"), "/run/fntv",
        "--dir", "/run/user",
        "--bind", os.path.join(rt, "run/user"), "/run/user",
        "--tmpfs", "/var/lib",
        "--ro-bind-try", "/var/lib/dbus", "/var/lib/dbus",
        "--dir", "/var/lib/fnos-tv",
        "--bind", os.path.join(rt, "var/lib/fnos-tv"), "/var/lib/fnos-tv",
        "--dir", "/var/lib/fnos-desktop",
        "--bind", os.path.join(rt, "var/lib/fnos-desktop"), "/var/lib/fnos-desktop",
        "--tmpfs", "/usr/local/share",
        "--dir", "/usr/local/share/fnos-tv",
        "--bind", os.path.join(rt, "share/fnos-tv"), "/usr/local/share/fnos-tv",
        "--dir", "/usr/local/share/fnos-tv-voice",
        "--bind", os.path.join(rt, "share/fnos-tv-voice"), "/usr/local/share/fnos-tv-voice",
        "--bind", os.path.join(rt, "bin"), "/usr/local/bin",
        # 不再挂 /usr/lib/fntv/python：包用户无权在宿主 /usr/lib 下 mkdir，
        # 且随包代码统一优先从 appdest/lib 导入 fntv_contracts，不依赖该路径。
        "--bind", os.path.join(rt, "tmp"), "/tmp",
    ]
    vendor = _vendor_dir(appdest)
    # 代码里有绝对路径调用 /usr/bin/xxx：逐个把 vendor 版本盖到宿主路径上
    for name in ("pulseaudio", "pactl", "mpv", "ffmpeg", "ffprobe",
                 "xdotool", "xrandr", "xset", "xprop", "xwininfo",
                 "xdpyinfo", "amixer", "aplay", "arecord", "unclutter",
                 "espeak-ng", "bwrap"):
        src = os.path.join(vendor, "bin", name)
        dst = "/usr/bin/" + name
        # bwrap 不能把文件挂到宿主的符号链接上（如 fnOS 的 /usr/bin/ffmpeg）
        if os.path.isfile(src) and os.path.exists(dst) and not os.path.islink(dst):
            argv += ["--ro-bind", src, dst]
    alsa_mixer = os.path.join(vendor, "pulse", "share", "alsa-mixer")
    # PulseAudio 的 module-udev-detect/module-alsa-card 硬编码读取
    # /usr/share/pulseaudio/alsa-mixer/profile-sets/default.conf。全新 fnOS
    # 没有 /usr/share/pulseaudio（2.7.163 momo 真机踩到），而包用户又无权
    # 在宿主 /usr/share 下 mkdir（直接 --ro-bind 目标会报 Permission denied）。
    # 做法：先把宿主 /usr/share 只读绑到 /usr/local/share/host-usr-share，
    # 再用 tmpfs 盖住 /usr/share（这是已存在目录，bwrap 无需在宿主建目录），
    # 在 tmpfs 里建 pulseaudio/alsa-mixer 挂随包 profile-sets，其余宿主
    # 子项逐个 symlink 回保留的只读视图。这样全新机和已有 /usr/share/pulseaudio
    # 的旧机都能拿到 profile-sets，且不改宿主文件系统。
    if os.path.isdir(alsa_mixer):
        argv += [
            "--dir", "/usr/local/share/host-usr-share",
            "--ro-bind", "/usr/share", "/usr/local/share/host-usr-share",
            "--tmpfs", "/usr/share",
            "--dir", "/usr/share/pulseaudio",
            "--ro-bind", alsa_mixer, "/usr/share/pulseaudio/alsa-mixer",
        ]
        try:
            _share_names = sorted(os.listdir("/usr/share"))
        except OSError:
            _share_names = []
        for _name in _share_names:
            if _name == "pulseaudio" or not _name or "/" in _name:
                continue
            argv += ["--symlink",
                     "/usr/local/share/host-usr-share/" + _name,
                     "/usr/share/" + _name]
    if cwd:
        argv += ["--chdir", cwd]
    return argv


# ---------------------------------------------------------------- systemctl 兼容

FAKE_SYSTEMCTL = r'''#!/usr/bin/python3
# -*- coding: utf-8 -*-
"""包用户模式下最小 systemctl --user 兼容实现（仅本应用单元）。"""
import os, pwd, signal, subprocess, sys, time

RT = os.environ.get("FNOS_TV_RUNTIME") or "/run/fntv"
APPDEST = os.environ.get("TRIM_APPDEST") or ""
RT_BIN = "/usr/local/bin"
SVC = os.path.join(APPDEST, "server", "fnos_tv_svc.py")
SERVICES = os.path.join(RT, "services")
os.makedirs(SERVICES, exist_ok=True)
DIAG = (os.environ.get("FNOS_TV_DIAG_LOG")
        or os.path.join(RT, "logs", "diag.log"))

def _diag(op, res, target="", detail="", error="", rc=None):
    try:
        os.makedirs(os.path.dirname(DIAG), exist_ok=True)
        try:
            if os.path.getsize(DIAG) > 4 * 1024 * 1024:
                os.replace(DIAG, DIAG + ".1")
        except OSError:
            pass
        parts = [time.strftime("%Y-%m-%d %H:%M:%S"),
                 "[systemctl-user]", "操作=%s" % op, "结果=%s" % res,
                 "组件=service"]
        if target:
            parts.append("对象=%s" % target)
        if rc is not None:
            parts.append("退出码=%s" % rc)
        if error:
            parts.append("原因=%s" % str(error).replace("\n", " ")[:600])
        if detail:
            parts.append("说明=%s" % str(detail).replace("\n", " ")[:600])
        with open(DIAG, "a", encoding="utf-8") as fh:
            fh.write(" | ".join(parts) + "\n")
    except Exception:
        pass

def _tail(path, n=500):
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            end = fh.tell()
            fh.seek(max(0, end - n))
            return fh.read().decode("utf-8", "replace").strip()
    except OSError:
        return ""

KNOWN = ("fntv-session.target", "fntv-remote.service", "fntv-side@.service",
         "fntv-voice@.service")

def _unit_name(u):
    return u if "." in u else u + ".service"

def _alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True

def _pidfile(unit):
    safe = unit.replace("/", "_")
    return os.path.join(SERVICES, safe + ".pid")

def _read_pid(unit):
    try:
        pid = int(open(_pidfile(unit)).read().strip())
    except (OSError, ValueError):
        return 0
    return pid if _alive(pid) else 0

def _cmd_for(unit):
    if unit == "fntv-remote.service":
        return ["remote"], "/tmp/fnos-tv-remote.out"
    if unit == "fntv-session.target":
        return ["session"], "/tmp/fnos-tv-session.out"
    if unit.startswith("fntv-side@") and unit.endswith(".service"):
        name = unit[len("fntv-side@"):-len(".service")]
        if name not in ("live", "album", "files", "guangya"):
            return None, ""
        return ["side", name], "/tmp/fnos-tv-side-%s.out" % name
    if unit.startswith("fntv-voice@") and unit.endswith(".service"):
        name = unit[len("fntv-voice@"):-len(".service")]
        if name not in ("wake", "asr"):
            return None, ""
        return ["voice", name], "/tmp/fnos-tv-%s.out" % name
    return None, ""

def _all_units():
    out = ["fntv-remote.service", "fntv-voice@wake.service",
           "fntv-voice@asr.service"]
    for n in ("live", "album", "files", "guangya"):
        out.append("fntv-side@%s.service" % n)
    return out

def _stop(unit):
    if unit == "fntv-session.target":
        for u in _all_units():
            _stop(u)
        return True
    pid = _read_pid(unit)
    if not pid:
        try:
            os.unlink(_pidfile(unit))
        except OSError:
            pass
        try: os.unlink(os.path.join(SERVICES, unit + ".stop"))
        except OSError: pass
        _diag("停止后台服务", "成功", unit, "服务未运行，已清理 pid 文件", rc=0)
        return True
    try: os.killpg(pid, signal.SIGTERM)
    except OSError:
        try: os.kill(pid, signal.SIGTERM)
        except OSError: pass
    deadline = time.time() + 4.0
    while time.time() < deadline and _alive(pid):
        time.sleep(0.1)
    forced = False
    if _alive(pid):
        forced = True
        try: os.killpg(pid, signal.SIGKILL)
        except OSError:
            try: os.kill(pid, signal.SIGKILL)
            except OSError: pass
    try: os.unlink(_pidfile(unit))
    except OSError: pass
    try: os.unlink(os.path.join(SERVICES, unit + ".stop"))
    except OSError: pass
    _diag("停止后台服务", "成功", "%s pid=%s" % (unit, pid),
          "已发送 SIGTERM%s" % (" + SIGKILL" if forced else ""), rc=0)
    return True

def _start(unit):
    if unit == "fntv-session.target":
        if not _start("fntv-remote.service"):
            return False
        _diag("启动后台服务", "成功", unit, "随包会话目标已启动", rc=0)
        return True
    args, logpath = _cmd_for(unit)
    if not args:
        _diag("启动后台服务", "失败", unit, error="未知服务单元", rc=1)
        return False
    # 已在运行则幂等
    old_pid = _read_pid(unit)
    if old_pid:
        _diag("启动后台服务", "成功", "%s pid=%s" % (unit, old_pid),
              "服务已在运行，跳过启动", rc=0)
        return True
    # 清掉残留 pid 文件
    try: os.unlink(_pidfile(unit))
    except OSError: pass
    env = dict(os.environ)
    env["FNOS_TV_UNIT"] = unit
    try:
        os.makedirs(os.path.dirname(logpath), exist_ok=True)
        log = open(logpath, "ab", buffering=0)
    except OSError:
        log = subprocess.DEVNULL
    try:
        proc = subprocess.Popen(
            ["/usr/bin/python3", "/usr/local/bin/systemctl", "__rununit", unit],
            stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
            env=env, start_new_session=True, close_fds=True)
    except Exception as exc:
        _diag("启动后台服务", "失败", unit, error="创建进程异常：%r" % (exc,), rc=1)
        try:
            os.write(2, ("fnos-tv-systemctl: %r\n" % (exc,)).encode())
        except OSError:
            pass
        return False
    finally:
        try:
            if log is not subprocess.DEVNULL:
                log.close()
        except Exception:
            pass
    with open(_pidfile(unit), "w") as fh:
        fh.write(str(proc.pid) + "\n")
    time.sleep(0.15)
    if not _alive(proc.pid):
        try: os.unlink(_pidfile(unit))
        except OSError: pass
        tail = _tail(logpath)
        detail = "服务进程 pid=%s 启动后立即退出；输出: %s" % (
            proc.pid, tail or "无输出")
        _diag("启动后台服务", "失败", "%s pid=%s" % (unit, proc.pid),
              detail, rc=1)
        try:
            os.write(2, ("fnos-tv-systemctl: %s\n" % detail).encode())
        except OSError:
            pass
        return False
    cmdline = "/usr/bin/python3 %s %s" % (SVC, " ".join(args))
    _diag("启动后台服务", "成功", "%s pid=%s" % (unit, proc.pid),
          "命令=%s 日志=%s" % (cmdline, logpath), rc=0)
    return True

def _run_unit(unit):
    args, _logpath = _cmd_for(unit)
    if not args:
        return 2
    stop_file = os.path.join(SERVICES, unit.replace("/", "_") + ".stop")
    try: os.unlink(stop_file)
    except OSError: pass
    while True:
        if os.path.exists(stop_file):
            return 0
        try:
            proc = subprocess.Popen(
                ["/usr/bin/python3", SVC] + args,
                stdin=subprocess.DEVNULL, close_fds=True)
        except Exception:
            time.sleep(1.0)
            continue
        rc = proc.wait()
        if os.path.exists(stop_file):
            return 0
        # 异常退出写诊断日志（同一单元 30 秒内不重复刷屏）
        stamp = os.path.join(SERVICES, unit + ".crash.at")
        try:
            last = float(open(stamp).read().strip() or "0")
        except (OSError, ValueError):
            last = 0.0
        if time.time() - last > 30.0:
            try:
                open(stamp, "w").write(str(time.time()))
            except OSError:
                pass
            _, lp = _cmd_for(unit)
            tail = _tail(lp)
            _diag("后台服务退出", "失败", unit,
                  "进程异常退出，1 秒后由 systemctl 兼容层重启；输出: %s"
                  % (tail or "无输出"),
                  error="后台服务异常退出（退出码 %s）" % rc, rc=rc)
        try:
            os.write(2, ("fnos-tv-service[%s]: exit rc=%s, restarting\n"
                         % (unit, rc)).encode())
        except OSError:
            pass
        time.sleep(1.0)

def main(argv):
    raw = list(argv[1:])
    user = False
    quiet = False
    rest = []
    skip_next = False
    for i, a in enumerate(raw):
        if skip_next:
            skip_next = False
            continue
        if a == "--user":
            user = True
        elif a in ("--quiet", "-q", "--now", "--no-block"):
            quiet = quiet or a in ("--quiet", "-q")
        elif a in ("-p", "--property", "--state"):
            skip_next = True
        else:
            rest.append(a)
    if not rest:
        return 0
    action = rest[0]
    units = [_unit_name(u) for u in rest[1:]]
    if action == "list-unit-files":
        want = units or list(KNOWN)
        for u in want:
            if u in KNOWN:
                print("%s enabled" % u)
        return 0
    if action in ("daemon-reload", "import-environment", "reset-failed"):
        return 0
    if action in ("is-active", "is-enabled"):
        u = units[0] if units else ""
        if action == "is-enabled":
            ok = u in KNOWN
            if not quiet:
                print("enabled" if ok else "disabled")
            return 0 if ok else 1
        if u == "fntv-session.target":
            ok = bool(_read_pid("fntv-remote.service"))
        else:
            ok = bool(_read_pid(u))
        if not quiet:
            print("active" if ok else "inactive")
        return 0 if ok else 3
    if action == "show":
        # 极简：给 --property=MainPID 之类返回 0/主进程号
        for a in rest[1:]:
            if a.startswith("--property") or a in ("--value",):
                continue
        u = units[0] if units else ""
        pid = _read_pid("fntv-remote.service") if u == "fntv-session.target" else _read_pid(u)
        print(str(pid or 0))
        return 0
    if action == "status":
        u = units[0] if units else ""
        active = bool(_read_pid("fntv-remote.service") if u == "fntv-session.target" else _read_pid(u))
        print("active" if active else "inactive")
        return 0 if active else 3
    if action == "stop":
        for u in units:
            _stop(u)
        return 0
    if action == "restart":
        if not units:
            return 0
        # 支持 restart 一个实例或 restart unit
        u = units[0]
        _stop(u)
        ok = _start(u)
        return 0 if ok else 1
    if action == "start":
        ok_all = True
        for u in units:
            if not _start(u):
                if not quiet:
                    print("Failed to start %s" % u, file=sys.stderr)
                ok_all = False
        return 0 if ok_all else 1
    if action == "kill":
        return 0
    return 0

if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "__rununit":
        raise SystemExit(_run_unit(sys.argv[2]))
    raise SystemExit(main(sys.argv))
'''


def write_fake_systemctl(rt):
    path = os.path.join(rt, "bin", "systemctl")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(FAKE_SYSTEMCTL)
    os.chmod(path, 0o755)
    return path


def write_resource_links(appdest, rt):
    """config/resource 由平台建的 /usr/local/bin 软链在我们的 bind 后面，
    需要在本应用的 runtime/bin 里重建，否则插件/语音登记命令找不到。"""
    bin_dir = os.path.join(rt, "bin")
    for name in ("fnos-tv-plugin", "fnos-tv-voice-register"):
        src = os.path.join(appdest, "bin", name)
        if not os.path.isfile(src):
            continue
        dst = os.path.join(bin_dir, name)
        try:
            if os.path.lexists(dst):
                os.unlink(dst)
            os.symlink(src, dst)
        except OSError:
            pass


# ---------------------------------------------------------------- 控制文件

def control_dir(rt):
    d = os.path.join(rt, "control")
    os.makedirs(d, exist_ok=True)
    return d


def desktop_state_file(rt):
    return os.path.join(control_dir(rt), "desktop.json")


def _process_group_alive(pgid):
    if not pgid:
        return False
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def desktop_session_ready(rt):
    """桌面是否真的可用：Xwayland 已经创建 DISPLAY :0 的 socket。

    cage 0.1.4 在 wlroots renderer 初始化失败时并不退出（父进程 do_wait、
    子进程卡在 poll），只看 bwrap/cage 进程存活会把「黑屏卡死」误报成
    「桌面运行中」。Xwayland 只有在会话真正连上 DISPLAY 后才会创建 X0；
    renderer 失败时不存在这个 socket，launcher 退出后 Xwayland 也会把它
    清理掉。因此把 X0 作为就绪/存活探针，不依赖具体 cage 版本的退出行为。
    """
    return os.path.exists(os.path.join(rt, "tmp", ".X11-unix", "X0"))


def read_desktop_state(rt):
    try:
        with open(desktop_state_file(rt), encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def desktop_running(rt):
    st = read_desktop_state(rt)
    if st.get("running") is False:
        return False
    pid = int(st.get("pid") or 0)
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    # 新版状态会带 session_ready；老版本没有该字段时仍按 pid 兼容。
    if st.get("session_ready") is False:
        return False
    return True


def request_control(action, timeout=20.0, extra=None):
    """面板/回调 -> 守护进程：通过原子文件交换一条请求并等响应。"""
    appdest, pkgvar, _pkgconf = app_paths()
    rt = runtime_root(pkgvar)
    cdir = control_dir(rt)
    req_id = uuid.uuid4().hex
    req = {"id": req_id, "action": action, "ts": time.time()}
    if extra:
        req.update(extra)
    req_path = os.path.join(cdir, "req.json")
    resp_path = os.path.join(cdir, "resp.json")
    tmp = os.path.join(cdir, ".req.%s" % req_id)
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(req, fh, ensure_ascii=False)
        os.replace(tmp, req_path)
    except OSError as exc:
        return False, "写控制请求失败：%r" % (exc,)
    deadline = time.time() + float(timeout)
    while time.time() < deadline:
        try:
            with open(resp_path, encoding="utf-8") as fh:
                resp = json.load(fh)
            if resp.get("id") == req_id:
                if resp.get("ok"):
                    return True, str(resp.get("error") or "")
                return False, str(resp.get("error") or "桌面操作失败")
        except (OSError, ValueError):
            pass
        time.sleep(0.12)
    return False, "桌面守护进程未响应（超时）"


# ---------------------------------------------------------------- 会话脚本

PACKAGE_TV_SESSION = r'''#!/bin/sh
# 包用户模式 TV 会话入口（由 fnos-desktop 生成）：cage 已经提供 Wayland/Xwayland
# 窗口管理，这里只起后台服务组 + 启动器看门狗。
export DISPLAY="${DISPLAY:-:0}"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
systemctl --user stop fntv-session.target >/dev/null 2>&1
systemctl --user daemon-reload >/dev/null 2>&1
if systemctl --user start fntv-session.target >/dev/null 2>&1; then
    echo "[fnos-tv-session] 会话服务组已启动（fntv-session.target）"
else
    echo "[fnos-tv-session] 会话服务组启动失败：语音/遥控/本地后端将不可用"
fi
stop_group() { systemctl --user stop fntv-session.target >/dev/null 2>&1; }
trap 'stop_group' EXIT
trap 'stop_group; exit 0' TERM INT HUP
echo "[fnos-tv-session] DISPLAY=$DISPLAY XDG_RUNTIME_DIR=$XDG_RUNTIME_DIR"
while :; do
    /usr/local/bin/fnos-tv-launcher
    code=$?
    if ! xset q >/dev/null 2>&1; then
        echo "[fnos-tv-session] X 已不可用，停止重启（code=$code）"
        exit 0
    fi
    echo "[fnos-tv-session] launcher 退出（code=$code），3 秒后重启"
    sleep 3
done
'''


# ---------------------------------------------------------------- 面板内引导

def bootstrap_inside():
    """在 bwrap 内的面板进程里执行：部署 runtime 文件/配置/清单。"""
    appdest, pkgvar, pkgconf = app_paths()
    rt = runtime_root(pkgvar)
    # panel.py 与本模块同目录，确保 import 到同一份
    srv = os.path.join(appdest, "server")
    if srv not in sys.path:
        sys.path.insert(0, srv)
    import panel as P
    log_path = os.path.join(rt, "logs", "bootstrap.log")

    def _log(msg):
        try:
            os.makedirs(os.path.dirname(log_path), exist_ok=True)
            with open(log_path, "a", encoding="utf-8") as fh:
                fh.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
        except OSError:
            pass

    try:
        conf = P.read_conf()
        changed = False
        if conf.get("user") != P.BUNDLE_USER:
            conf["user"] = P.BUNDLE_USER
            changed = True
        if conf.get("de") != "tv":
            conf["de"] = "tv"
            changed = True
        if conf.get("root_login") != "0":
            conf["root_login"] = "0"
            changed = True
        if conf.get("stop_deps") != "0":
            conf["stop_deps"] = "0"
            changed = True
        if changed:
            P.write_conf(conf)
        diag.event("初始化运行时配置", "成功", component="bootstrap",
                   detail="已归一=%s user=%s de=tv root_login=0 stop_deps=0"
                   % (changed, P.BUNDLE_USER))
    except Exception as exc:                       # noqa: BLE001
        _log("配置归一失败：%r" % (exc,))
        diag.event("初始化运行时配置", "失败", component="bootstrap",
                   error=repr(exc))
    try:
        ok = P.ensure_tv_session()
        _log("ensure_tv_session=%s" % ok)
        diag.event("生成 TV 会话入口", "成功" if ok else "失败",
                   component="bootstrap", command="ensure_tv_session()",
                   error="" if ok else "ensure_tv_session 返回 False")
    except Exception as exc:                       # noqa: BLE001
        _log("ensure_tv_session 异常：%r" % (exc,))
        diag.event("生成 TV 会话入口", "失败", component="bootstrap",
                   command="ensure_tv_session()", error=repr(exc))
    try:
        P.atomic_write(P.TV_SESSION, PACKAGE_TV_SESSION, mode=0o755)
        diag.event("写入包用户会话脚本", "成功", component="bootstrap",
                   target=P.TV_SESSION)
    except Exception as exc:                       # noqa: BLE001
        _log("写 package session 失败：%r" % (exc,))
        diag.event("写入包用户会话脚本", "失败", component="bootstrap",
                   target=P.TV_SESSION, error=repr(exc))
    for fn in ("ensure_tv_apps_conf", "ensure_live_native", "ensure_media_tv",
               "ensure_music_tv"):
        try:
            getattr(P, fn)()
            diag.event("初始化内置资源", "成功", component="bootstrap",
                       target=fn)
        except Exception as exc:                   # noqa: BLE001
            _log("%s 异常：%r" % (fn, exc))
            diag.event("初始化内置资源", "失败", component="bootstrap",
                       target=fn, error=repr(exc))
    try:
        if P.get_state().get("state") != "done":
            P.set_state("done", "全部完成", 100)
    except Exception:
        pass
    marker = {
        "version": getattr(P, "_detect_version", lambda: "unknown")(),
        "at": time.time(),
        "appdest": appdest,
        "runtime": rt,
    }
    try:
        P.atomic_write(os.path.join(rt, "bootstrap.done"),
                       json.dumps(marker, ensure_ascii=False), mode=0o644)
    except Exception as exc:                       # noqa: BLE001
        _log("写 bootstrap 标记失败：%r" % (exc,))
        diag.event("写入 bootstrap 标记", "失败", component="bootstrap",
                   error=repr(exc))
    _log("bootstrap 完成 version=%s" % marker["version"])
    diag.event("包用户运行时初始化完成", "成功", component="bootstrap",
               target="version=%s" % marker["version"],
               command="panel.py install-now",
               detail="appdest=%s runtime=%s" % (appdest, rt))
    return True


# ---------------------------------------------------------------- 守护进程

class Supervisor:
    def __init__(self):
        self.appdest, self.pkgvar, self.pkgconf = app_paths()
        self.rt = runtime_root(self.pkgvar)
        self.logpath = os.path.join(self.rt, "logs", "supervisor.log")
        # 面板/守护/命令共用同一份结构化诊断日志
        os.environ.setdefault("FNOS_TV_DIAG_LOG",
                              os.path.join(self.rt, "logs", "diag.log"))
        self.pw = package_user()
        self.uid = self.pw.pw_uid
        self.pidfile = os.path.join(self.rt, "supervisor.pid")
        # 包用户 HOME 若只有空目录，补上 XDG 缓存/状态目录（Mesa/Qt/遥控 token 要写）
        try:
            env_home = package_env(self.appdest, self.pkgvar, self.pkgconf,
                                   uid=self.uid, user=self.pw.pw_name).get("HOME", "")
            if env_home and os.path.isdir(env_home) and os.access(env_home, os.W_OK):
                for rel in (".cache", ".config", ".local/state", ".local/share"):
                    os.makedirs(os.path.join(env_home, rel), exist_ok=True)
        except OSError:
            pass
        self.panel_proc = None
        self.desktop_proc = None
        self.desired = False
        self.stopping = False
        self.last_panel_start = 0.0
        self.panel_restart_at = 0.0
        self.desktop_restart_at = 0.0
        self.desktop_ready_state = False
        self.desktop_started_at = 0.0
        self.desktop_log_off = 0
        self.desktop_failures = 0
        self.prefer_software = False
        self.desktop_renderer = "gles2"
        self.panel_ready = False
        self.control_seq = 0

    def log(self, msg):
        try:
            os.makedirs(os.path.dirname(self.logpath), exist_ok=True)
            with open(self.logpath, "a", encoding="utf-8") as fh:
                fh.write("%s - %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
        except OSError:
            pass

    def _write_pid(self):
        with open(self.pidfile, "w") as fh:
            fh.write(str(os.getpid()) + "\n")

    def _remove_pid(self):
        try:
            if open(self.pidfile).read().strip() == str(os.getpid()):
                os.unlink(self.pidfile)
        except OSError:
            pass

    def _autostart_conf(self):
        try:
            with open(os.path.join(self.pkgconf, "desktop.conf"), encoding="utf-8") as fh:
                for line in fh:
                    if line.startswith("autostart="):
                        return line.split("=", 1)[1].strip() == "1"
        except OSError:
            pass
        return os.environ.get("FNOS_TV_AUTOSTART", "1") == "1"

    def _panel_cmd(self):
        env = package_env(self.appdest, self.pkgvar, self.pkgconf,
                          uid=self.uid, user=self.pw.pw_name)
        port = os.environ.get("TRIM_SERVICE_PORT") or str(_PORTS.PANEL)
        env["TRIM_SERVICE_PORT"] = port
        # 飞牛统一网关（trim_http_cgi → app.sock）不会裁掉 /app/fnos-desktop
        # 前缀；面板必须知道挂载前缀才能在路由前剥掉，并用它生成登录表单
        # action / 302 Location。包用户重构后漏传这两个变量时，从应用中心
        # 或 FN Connect 打开网关地址会命中未知路径，被鉴权兜底回成一段
        # JSON 401（“请先登录并修改安装时的默认密码”），连登录页都到不了。
        env["FNOS_TV_PATH_PREFIX"] = "/app/fnos-desktop"
        env["FNOS_TV_UNIX_SOCKET"] = os.path.join(self.appdest, "app.sock")
        inner = ["/usr/bin/python3", os.path.join(self.appdest, "server", "panel.py"),
                 "serve", "--port", str(port)]
        return build_bwrap_argv(self.appdest, self.pkgvar) + inner, env

    def _start_panel(self):
        if self.panel_proc and self.panel_proc.poll() is None:
            return
        argv, env = self._panel_cmd()
        t0 = time.monotonic()
        log = open(os.path.join(self.pkgvar, "panel.log"), "ab", buffering=0)
        try:
            self.panel_proc = subprocess.Popen(
                argv, env=env, stdin=subprocess.DEVNULL, stdout=log,
                stderr=subprocess.STDOUT, start_new_session=True, close_fds=True)
        except Exception as exc:                   # noqa: BLE001
            self.panel_proc = None
            self.panel_restart_at = time.time() + 3.0
            self.log("panel 启动失败：%r" % (exc,))
            diag.event("启动面板服务", "失败", component="supervisor",
                       command="bwrap … panel.py serve --port %s" % env.get("TRIM_SERVICE_PORT"),
                       duration_ms=(time.monotonic() - t0) * 1000,
                       error="启动进程异常：%r" % (exc,))
            return
        finally:
            try:
                log.close()
            except Exception:
                pass
        self.last_panel_start = time.time()
        self.panel_restart_at = 0.0
        self.panel_ready = False
        self.log("panel 已启动 pid=%s" % self.panel_proc.pid)
        diag.event("启动面板服务", "成功", component="supervisor",
                   target="pid=%s port=%s" % (self.panel_proc.pid, env.get("TRIM_SERVICE_PORT")),
                   command="bwrap … panel.py serve --port %s" % env.get("TRIM_SERVICE_PORT"),
                   duration_ms=(time.monotonic() - t0) * 1000,
                   detail="uid=%s package_mode=1" % self.uid)

    def _write_desktop_state(self, running, error="", starting=False):
        state = {"running": bool(running), "pid": 0, "error": error,
                 "at": time.time(), "renderer": self.desktop_renderer,
                 "session_ready": bool(running)}
        if starting:
            state["starting"] = True
        if running and self.desktop_proc:
            state["pid"] = self.desktop_proc.pid
        try:
            tmp = desktop_state_file(self.rt) + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(state, fh, ensure_ascii=False)
            os.replace(tmp, desktop_state_file(self.rt))
        except OSError:
            pass

    def _start_desktop(self):
        if self.desktop_proc and self.desktop_proc.poll() is None:
            return
        vendor = _vendor_dir(self.appdest)
        cage_bin = os.path.join(vendor, "bin", "cage")
        if not os.path.isfile(cage_bin):
            self._write_desktop_state(False, "缺少运行时 cage：%s" % cage_bin)
            diag.event("启动桌面", "失败", component="supervisor",
                       target="renderer=%s" % self.desktop_renderer,
                       command=cage_bin, error="缺少运行时 cage：%s" % cage_bin)
            return
        # 清掉上次异常退出留下的 X socket 与 cage 控制 socket，避免旧的
        # X0 让新启动的 cage 被误判为已就绪。
        for name in ("X0", "X1"):
            try:
                os.unlink(os.path.join(self.rt, "tmp", ".X11-unix", name))
            except OSError:
                pass
        try:
            os.unlink(os.path.join(self.rt, "run", "fntv", "cage-ctl.sock"))
        except OSError:
            pass
        env = package_env(self.appdest, self.pkgvar, self.pkgconf,
                          uid=self.uid, user=self.pw.pw_name)
        # wlroots 看到 DISPLAY 会误选 X11 后端；cage 必须直接走 DRM/KMS。
        env.pop("DISPLAY", None)
        env.pop("WAYLAND_DISPLAY", None)
        if self.prefer_software:
            # 硬件 GLES2 初始化失败后的兜底：pixman 直接 CPU 合成，
            # 不依赖目标机任何 EGL/DRI 驱动；真 GPU 不会走到这里。
            env["WLR_RENDERER"] = "pixman"
            env["WLR_RENDERER_ALLOW_SOFTWARE"] = "1"
            env["LIBGL_ALWAYS_SOFTWARE"] = "1"
            self.desktop_renderer = "pixman"
        else:
            self.desktop_renderer = str(env.get("WLR_RENDERER") or "gles2")
        card = _find_display_card()
        if card:
            env["WLR_DRM_DEVICES"] = card
        # 包用户环境无 root/DPMS 扩展：由持有 DRM master 的 cage 执行真正的
        # 输出关闭/点亮，启动器通过这个包内 socket 通知 cage。
        env["FNTV_CAGE_CTL"] = "/run/fntv/cage-ctl.sock"
        inner = [cage_bin, "-d", "--", "/usr/local/bin/fnos-tv-session"]
        argv = build_bwrap_argv(self.appdest, self.pkgvar) + inner
        logpath = os.path.join(self.rt, "logs", "desktop.log")
        try:
            self.desktop_log_off = os.path.getsize(logpath)
        except OSError:
            self.desktop_log_off = 0
        log = open(logpath, "ab", buffering=0)
        t0 = time.monotonic()
        try:
            self.desktop_proc = subprocess.Popen(
                argv, env=env, stdin=subprocess.DEVNULL, stdout=log,
                stderr=subprocess.STDOUT, start_new_session=True, close_fds=True)
        except Exception as exc:                   # noqa: BLE001
            self._write_desktop_state(False, "桌面启动异常：%r" % (exc,))
            self.log("desktop 启动异常：%r" % (exc,))
            diag.event("启动桌面", "失败", component="supervisor",
                       target="renderer=%s DRM=%s" % (self.desktop_renderer, card or "auto"),
                       command="%s -d -- /usr/local/bin/fnos-tv-session" % cage_bin,
                       duration_ms=(time.monotonic() - t0) * 1000,
                       error="启动进程异常：%r" % (exc,))
            return
        finally:
            try:
                log.close()
            except Exception:
                pass
        self.desktop_ready_state = False
        self.desktop_started_at = time.time()
        self.desktop_restart_at = 0.0
        self._write_desktop_state(False, "桌面启动中", starting=True)
        self.log("desktop 已启动 pid=%s DRM=%s renderer=%s" %
                 (self.desktop_proc.pid, card or "auto", self.desktop_renderer))
        diag.event("启动桌面", "开始", component="supervisor",
                   target="pid=%s renderer=%s DRM=%s" % (
                       self.desktop_proc.pid, self.desktop_renderer, card or "auto"),
                   command="%s -d -- /usr/local/bin/fnos-tv-session" % cage_bin,
                   duration_ms=(time.monotonic() - t0) * 1000,
                   detail="cage+bwrap 启动，等待 Xwayland X0 就绪")

    def _desktop_new_log(self):
        """读取本次启动后写入 desktop.log 的新增内容（不重扫历史日志）。"""
        path = os.path.join(self.rt, "logs", "desktop.log")
        try:
            size = os.path.getsize(path)
            if size < self.desktop_log_off:
                self.desktop_log_off = 0
            if size == self.desktop_log_off:
                return ""
            with open(path, "rb") as fh:
                fh.seek(self.desktop_log_off)
                data = fh.read(65536)
            self.desktop_log_off += len(data)
            return data.decode("utf-8", "replace")
        except OSError:
            return ""

    def _desktop_startup_failure(self):
        text = self._desktop_new_log()
        for marker in _DESKTOP_FATAL_MARKERS:
            if marker in text:
                return "cage 渲染器初始化失败：%s" % marker
        if not desktop_session_ready(self.rt) and                 time.time() - self.desktop_started_at > _DESKTOP_READY_TIMEOUT:
            return "等待 Xwayland 就绪超时"
        return ""

    def _desktop_running_now(self):
        return bool(self.desktop_proc and self.desktop_proc.poll() is None
                    and self.desktop_ready_state)

    def _tick_desktop(self, now):
        """推进桌面就绪检测 / 失败回退；返回当前是否已有可用桌面。"""
        proc = self.desktop_proc
        if proc is None or proc.poll() is not None:
            if proc is not None:
                rc = proc.returncode
                tail = self._desktop_new_log()
                self.desktop_proc = None
                self.desktop_ready_state = False
                killed = self._kill_service_pids()
                self._write_desktop_state(False, "桌面进程异常退出")
                self.desktop_restart_at = now + 2.0
                self.log("desktop 进程退出 code=%s，准备重启" % rc)
                diag.event("桌面进程退出", "失败", component="supervisor",
                           target="renderer=%s 已运行=%.1fs" % (
                               self.desktop_renderer,
                               max(0.0, time.time() - self.desktop_started_at)),
                           command="cage + fnos-tv-session",
                           rc=rc, error="桌面进程异常退出（退出码 %s）" % rc,
                           detail="已清理服务=%s | desktop.log: %s" % (
                               killed or "无", (tail or "无新增输出")[-900:]))
            return False
        if self.desktop_ready_state:
            if not desktop_session_ready(self.rt):
                # Xwayland 没了说明会话实际已结束，不能继续报运行中；
                # 主动清理残留 cage，让下一轮按正常流程重启。
                self.log("desktop 会话探针 X0 消失，按异常退出处理")
                diag.event("桌面会话消失", "失败", component="supervisor",
                           target="Xwayland X0 探针消失",
                           command="check desktop_session_ready",
                           error="Xwayland X0 socket 不存在，会话已结束")
                self._stop_desktop("Xwayland 已退出")
                self.desktop_restart_at = now + 2.0
                return False
            return True
        reason = self._desktop_startup_failure()
        if reason:
            tail = self._desktop_new_log()
            self.log("desktop 启动失败（renderer=%s）：%s" %
                     (self.desktop_renderer, reason))
            diag.event("启动桌面", "失败", component="supervisor",
                       target="pid=%s renderer=%s" % (
                           proc.pid, self.desktop_renderer),
                       command="cage + fnos-tv-session",
                       duration_ms=max(0.0, time.time() - self.desktop_started_at) * 1000,
                       error=reason,
                       detail="desktop.log: %s" % ((tail or "无新增输出")[-900:]))
            self._stop_desktop(reason)
            self.desktop_failures = int(getattr(self, "desktop_failures", 0) or 0) + 1
            if not self.prefer_software:
                self.prefer_software = True
                self.desktop_restart_at = time.monotonic() + 3.0
                self.log("启用软件渲染（pixman），3 秒后自动重试")
                diag.event("桌面渲染降级", "开始", component="supervisor",
                           target="gles2 → pixman",
                           detail="硬件 GLES2 启动失败，3 秒后切换软件渲染重试")
            else:
                # 仍然保留开机自启意图：冷启动/显示线热插拔等瞬时失败不应让
                # 桌面永久停摆，下一轮重新尝试硬件渲染，失败则退避重试。
                self.prefer_software = False
                self.desktop_restart_at = time.monotonic() + _DESKTOP_RETRY_DELAY
                self.log("软件渲染仍无法启动桌面，%.0f 秒后重试" % _DESKTOP_RETRY_DELAY)
                diag.event("桌面自动重试安排", "失败", component="supervisor",
                           target="renderer=pixman",
                           error="软件渲染仍无法启动桌面，%.0f 秒后重试" % _DESKTOP_RETRY_DELAY)
            return False
        if desktop_session_ready(self.rt):
            self.desktop_ready_state = True
            self.desktop_failures = 0
            self._write_desktop_state(True)
            self.log("desktop 已就绪 pid=%s renderer=%s" %
                     (self.desktop_proc.pid, self.desktop_renderer))
            diag.event("启动桌面", "成功", component="supervisor",
                       target="pid=%s renderer=%s" % (
                           self.desktop_proc.pid, self.desktop_renderer),
                       command="等待 Xwayland X0 就绪",
                       duration_ms=max(0.0, time.time() - self.desktop_started_at) * 1000,
                       detail="X0 socket 已就绪，桌面可操作")
            return True
        return False

    def _kill_service_pids(self):
        svc_dir = os.path.join(self.rt, "services")
        try:
            names = os.listdir(svc_dir)
        except OSError:
            names = []
        pids = []
        for name in names:
            if not name.endswith(".pid"):
                continue
            try:
                pid = int(open(os.path.join(svc_dir, name)).read().strip())
            except (OSError, ValueError):
                continue
            if pid > 0:
                pids.append(pid)
            try:
                os.unlink(os.path.join(svc_dir, name))
            except OSError:
                pass
        killed = []
        for pid in pids:
            before = pid
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(pid, sig)
                except OSError:
                    try:
                        os.kill(pid, sig)
                    except OSError:
                        break
                time.sleep(0.05 if sig == signal.SIGKILL else 0.12)
            killed.append(str(before))
        audio = self._kill_audio_server()
        # 清理残留控制 socket
        try:
            os.unlink(os.path.join(self.rt, "tmp", ".X11-unix", "X0"))
        except OSError:
            pass
        return "服务pid=%s 音频pid=%s" % (
            ",".join(killed) or "无", ",".join(str(x) for x in (audio or [])) or "无")

    @staticmethod
    def _proc_cmdline(pid):
        try:
            with open("/proc/%d/cmdline" % pid, "rb") as fh:
                return fh.read().replace(b"\0", b" ").decode(
                    "utf-8", "replace").strip()
        except OSError:
            return ""

    def _kill_audio_server(self):
        """停止随包 PulseAudio：它用 --daemonize=yes 脱离桌面进程组。

        不能只杀 cage 进程组，也不依赖 launcher 退出时自动带走（daemonize
        后 PPID=1 且独立会话）。优先读 PulseAudio 自己写的 pid 文件，再按
        当前包用户 + 随包 vendor 路径扫 /proc 兜底，避免误杀系统级 PulseAudio。
        """
        pulse_dir = os.path.join(self.rt, "run", "user", str(self.uid), "pulse")
        cand = set()
        pid_path = os.path.join(pulse_dir, "pid")
        try:
            pid = int(open(pid_path, encoding="utf-8").read().strip())
            if pid > 1:
                cand.add(pid)
        except (OSError, ValueError):
            pass
        try:
            names = os.listdir("/proc")
        except OSError:
            names = []
        for name in names:
            if not name.isdigit():
                continue
            pid = int(name)
            try:
                if os.stat("/proc/%d" % pid).st_uid != self.uid:
                    continue
            except OSError:
                continue
            cmd = self._proc_cmdline(pid)
            if cmd.split(" ", 1)[0].endswith("/vendor/libexec/pulseaudio"):
                cand.add(pid)
        pids = []
        for pid in cand:
            if pid == os.getpid():
                continue
            cmd = self._proc_cmdline(pid)
            if not cmd.split(" ", 1)[0].endswith("/vendor/libexec/pulseaudio"):
                continue
            try:
                if os.stat("/proc/%d" % pid).st_uid != self.uid:
                    continue
            except OSError:
                continue
            pids.append(pid)
        for pid in pids:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
        if pids:
            deadline = time.time() + 2.0
            while time.time() < deadline:
                alive = []
                for pid in pids:
                    try:
                        os.kill(pid, 0)
                        alive.append(pid)
                    except OSError:
                        pass
                if not alive:
                    break
                time.sleep(0.05)
            for pid in pids:
                try:
                    os.kill(pid, 0)
                except OSError:
                    continue
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
            self.log("已停止随包 PulseAudio pid=%s" %
                     ",".join(str(x) for x in pids))
            diag.event("停止随包 PulseAudio", "成功", component="supervisor",
                       target="pid=%s" % ",".join(str(x) for x in pids),
                       command="SIGTERM/SIGKILL vendor/libexec/pulseaudio",
                       detail="已清理 pulse native socket 与 pid 文件")
        # PulseAudio 被终止后可能留下旧 native socket/pid，不清理会让面板
        # 音频监听误以为服务仍在而反复空转。
        for name in ("native", "pid"):
            try:
                os.unlink(os.path.join(pulse_dir, name))
            except OSError:
                pass
        return pids

    def _stop_desktop(self, error=""):
        t0 = time.monotonic()
        proc = self.desktop_proc
        pid = proc.pid if proc else 0
        forced = False
        if proc and (proc.poll() is None or _process_group_alive(proc.pid)):
            pgid = proc.pid
            if proc.poll() is None:
                try:
                    os.killpg(pgid, signal.SIGTERM)
                except OSError:
                    try: proc.terminate()
                    except OSError: pass
            deadline = time.time() + 5.0
            while time.time() < deadline:
                if proc.poll() is not None and not _process_group_alive(pgid):
                    break
                time.sleep(0.1)
            # 即使 bwrap 主进程已经退出，同进程组里的 cage/Xwayland 可能还没
            # 释放 DRM master；必须等整个进程组退出，必要时再补一次 SIGKILL，
            # 否则 4ms 后立即重试会报 "Could not make device fd drm master"。
            if proc.poll() is None or _process_group_alive(pgid):
                forced = True
                try:
                    os.killpg(pgid, signal.SIGKILL)
                except OSError:
                    try: proc.kill()
                    except OSError: pass
                if proc.poll() is None:
                    try:
                        proc.wait(timeout=2)
                    except Exception:
                        pass
                deadline = time.time() + 2.0
                while time.time() < deadline and _process_group_alive(pgid):
                    time.sleep(0.05)
        rc = proc.returncode if proc else None
        self.desktop_proc = None
        self.desktop_ready_state = False
        killed = self._kill_service_pids()
        self._write_desktop_state(False, error)
        self.log("desktop 已停止" + (("：%s" % error) if error else ""))
        diag.event("停止桌面", "成功", component="supervisor",
                   target="pid=%s" % (pid or "无"),
                   command="SIGTERM/SIGKILL cage 进程组 + 清理服务/音频",
                   rc=rc, duration_ms=(time.monotonic() - t0) * 1000,
                   detail="触发原因=%s | 强制SIGKILL=%s | 清理=%s" % (
                       error or "用户/守护请求停止",
                       "是" if forced else "否", killed))

    def _panel_reachable(self):
        port = int(os.environ.get("TRIM_SERVICE_PORT") or str(_PORTS.PANEL))
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.4):
                return True
        except OSError:
            return False

    def _handle_control(self):
        cdir = control_dir(self.rt)
        req_path = os.path.join(cdir, "req.json")
        try:
            with open(req_path, encoding="utf-8") as fh:
                req = json.load(fh)
        except (OSError, ValueError):
            return
        try:
            os.unlink(req_path)
        except OSError:
            pass
        action = str(req.get("action") or "")
        t0 = time.monotonic()
        ok, err = True, ""
        if action == "start":
            self.desired = True
            self._start_desktop()
        elif action == "stop":
            self.desired = False
            self._stop_desktop()
        elif action == "restart":
            self.desired = True
            self._stop_desktop()
            self._start_desktop()
        elif action == "set-autostart":
            val = req.get("enabled")
            if isinstance(val, str):
                enabled = val.strip().lower() in ("1", "true", "yes", "on")
            else:
                enabled = bool(val)
            self.desired = enabled
            if enabled:
                self._start_desktop()
            else:
                self._stop_desktop()
        elif action == "status":
            ok = self._desktop_running_now()
        else:
            ok, err = False, "未知动作：%s" % action
        running_now = self._desktop_running_now()
        resp = {"id": req.get("id"), "ok": ok, "error": err,
                "desktop_running": running_now,
                "at": time.time()}
        diag.event("处理桌面控制请求", "成功" if ok else "失败",
                   component="supervisor",
                   target="action=%s" % action,
                   command="控制文件 %s" % req_path, rc=0 if ok else 1,
                   duration_ms=(time.monotonic() - t0) * 1000,
                   error=err,
                   detail="desired=%s desktop_running=%s" % (
                       self.desired, running_now))
        try:
            tmp = os.path.join(cdir, ".resp.tmp")
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(resp, fh, ensure_ascii=False)
            os.replace(tmp, os.path.join(cdir, "resp.json"))
        except OSError:
            pass

    def _on_signal(self, signum, _frame):
        self.stopping = True

    def serve(self):
        ensure_runtime_dirs(self.rt)
        write_fake_systemctl(self.rt)
        write_resource_links(self.appdest, self.rt)
        # 新守护启动：要求面板重新 bootstrap 后才允许起桌面
        try:
            os.unlink(os.path.join(self.rt, "bootstrap.done"))
        except OSError:
            pass
        self._write_pid()
        signal.signal(signal.SIGTERM, self._on_signal)
        signal.signal(signal.SIGINT, self._on_signal)
        self.desired = self._autostart_conf()
        self.log("supervisor 启动 uid=%s autostart=%s" % (self.uid, self.desired))
        diag.event("守护进程启动", "成功", component="supervisor",
                   target="uid=%s autostart=%s" % (self.uid, self.desired),
                   command="fnos-tv-bundle serve",
                   detail="runtime=%s log=%s" % (self.rt, diag.diag_path()))
        self._start_panel()
        while not self.stopping:
            now = time.time()
            # 面板保活
            if self.panel_proc is None or self.panel_proc.poll() is not None:
                if self.panel_restart_at <= 0.0:
                    rc = self.panel_proc.returncode if self.panel_proc is not None else None
                    tail = ""
                    try:
                        with open(os.path.join(self.pkgvar, "panel.log"), "rb") as fh:
                            fh.seek(0, os.SEEK_END)
                            end = fh.tell()
                            fh.seek(max(0, end - 700))
                            tail = fh.read().decode("utf-8", "replace")
                    except OSError:
                        pass
                    self.panel_restart_at = now + 3.0
                    self.panel_ready = False
                    self.log("panel 已退出，3 秒后重启")
                    diag.event("面板进程退出", "失败", component="supervisor",
                               target="pid=%s" % (
                                   self.panel_proc.pid if self.panel_proc else "无"),
                               command="bwrap … panel.py serve",
                               rc=rc,
                               error="面板进程退出（退出码 %s），3 秒后重启" % rc,
                               detail="panel.log 尾部: %s" % (tail or "无输出"))
                elif now >= self.panel_restart_at:
                    self._start_panel()
            elif not self.panel_ready and self._panel_reachable():
                self.panel_ready = True
                self.log("panel 端口已就绪")
                diag.event("面板端口就绪", "成功", component="supervisor",
                           target="pid=%s port=%s" % (
                               self.panel_proc.pid if self.panel_proc else "未知",
                               os.environ.get("TRIM_SERVICE_PORT") or str(_PORTS.PANEL)),
                           duration_ms=max(0.0, time.time() - self.last_panel_start) * 1000,
                           detail="127.0.0.1 端口探测成功，代理/网关可用")
            # 处理面板控制请求
            self._handle_control()
            # 桌面状态与启动：就绪由 X0 socket 确认；启动失败（cage 卡死、
            # 渲染器报错）由 _tick_desktop 自动降级/清理，不再只看进程存活。
            boot_ok = os.path.exists(os.path.join(self.rt, "bootstrap.done"))
            self._tick_desktop(now)
            if self.desired and boot_ok and self.desktop_proc is None and \
                    now >= self.desktop_restart_at:
                self._start_desktop()
            elif (not self.desired) and self.desktop_proc is not None:
                self._stop_desktop()
            time.sleep(0.25)
        self.log("supervisor 收尾中")
        self._stop_desktop()
        if self.panel_proc and self.panel_proc.poll() is None:
            try:
                os.killpg(self.panel_proc.pid, signal.SIGTERM)
            except OSError:
                try: self.panel_proc.terminate()
                except OSError: pass
            try:
                self.panel_proc.wait(timeout=4)
            except Exception:
                try: self.panel_proc.kill()
                except Exception: pass
        self._remove_pid()

    def stop(self):
        pid = read_pidfile(self.pidfile)
        if not pid:
            # 兜底：只收本 runtime 的残留桌面
            self._stop_desktop()
            return 0
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
        deadline = time.time() + 12.0
        while time.time() < deadline:
            try:
                os.kill(pid, 0)
            except OSError:
                break
            time.sleep(0.2)
        else:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        self._stop_desktop()
        self._remove_pid()
        return 0


def read_pidfile(path):
    try:
        pid = int(open(path).read().strip())
    except (OSError, ValueError):
        return 0
    try:
        os.kill(pid, 0)
        return pid
    except OSError:
        return 0


def status():
    appdest, pkgvar, pkgconf = app_paths()
    rt = runtime_root(pkgvar)
    pid = read_pidfile(os.path.join(rt, "supervisor.pid"))
    if not pid:
        return 3, "not running"
    # 面板端口也探一下，避免守护僵死时误报正常
    port = int(os.environ.get("TRIM_SERVICE_PORT") or _PORTS.PANEL)
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            pass
        return 0, "running pid=%s" % pid
    except OSError:
        return 3, "supervisor pid=%s but port %s not listening" % (pid, port)


def start_daemon(wait_panel=True):
    appdest, pkgvar, pkgconf = app_paths()
    rt = runtime_root(pkgvar)
    # 旧 root 架构用户数据一次性迁移（幂等；标记存在时立刻返回）
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import migrate_legacy
        migrate_legacy.migrate()
    except Exception as exc:                     # noqa: BLE001
        print("[bundle] legacy migration skipped: %r" % (exc,), file=sys.stderr)
    ensure_runtime_dirs(rt)
    write_fake_systemctl(rt)
    write_resource_links(appdest, rt)
    # 已有活进程则幂等
    pid = read_pidfile(os.path.join(rt, "supervisor.pid"))
    if pid:
        return 0
    log_path = os.path.join(pkgvar, "panel-service.log")
    log = open(log_path, "ab", buffering=0)
    try:
        proc = subprocess.Popen(
            ["/usr/bin/python3", os.path.abspath(__file__), "supervise"],
            stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
            start_new_session=True, close_fds=True)
    finally:
        try: log.close()
        except Exception: pass
    if not wait_panel:
        return 0
    port = int(os.environ.get("TRIM_SERVICE_PORT") or _PORTS.PANEL)
    deadline = time.time() + 90.0
    while time.time() < deadline:
        if proc.poll() is not None:
            return 1
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return 0
        except OSError:
            time.sleep(0.4)
    return 1


def main(argv):
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd == "supervise":
        Supervisor().serve()
        return 0
    if cmd == "start":
        return start_daemon(wait_panel=True)
    if cmd == "stop":
        return Supervisor().stop()
    if cmd == "status":
        code, msg = status()
        if "-v" in argv or code != 0:
            print(msg)
        return code
    if cmd == "control":
        # control <action> [key=value...]
        action = argv[2] if len(argv) > 2 else ""
        extra = {}
        for item in argv[3:]:
            if "=" in item:
                k, v = item.split("=", 1)
                if k == "enabled":
                    v = v.strip().lower() in ("1", "true", "yes", "on")
                extra[k] = v
        ok, err = request_control(action, extra=extra)
        if not ok:
            print(err, file=sys.stderr)
            return 1
        return 0
    if cmd == "bootstrap":
        return 0 if bootstrap_inside() else 1
    if cmd == "env":
        appdest, pkgvar, pkgconf = app_paths()
        env = package_env(appdest, pkgvar, pkgconf)
        for k in sorted(env):
            if k.startswith(("FNOS_TV_", "TRIM_", "QT", "XDG_", "LD_", "PYTHON")):
                print("%s=%s" % (k, env[k]))
        return 0
    print("用法：fnos_tv_bundle.py start|stop|status|supervise|control ...", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
