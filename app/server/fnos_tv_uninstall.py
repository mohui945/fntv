#!/usr/bin/env python3
"""卸载前兜底清理：只杀本应用包用户自己的残留进程。

应用正常停止由 fnos_tv_bundle.py stop 完成；这里再扫一遍 /proc，处理
已经脱离 supervisor 的孤儿进程（随包 pulseaudio、pactl subscribe、
udevadm monitor、卡住的 GPU 探测以及被 SIGKILL 后残留的会话子进程）。

约束：
  * 只处理当前 uid 的进程（包用户），避免误杀其他用户/应用；
  * 跳过自己及祖先进程，避免把应用中心的卸载脚本一起杀掉；
  * 带 hongguotv 路径的进程一律跳过（红果短剧 TV 与本应用共用包用户）；
  * 先 SIGTERM，短等后仍存活的再 SIGKILL。
"""

from __future__ import annotations

import os
import signal
import sys
import time


def _read_text(path):
    try:
        with open(path, "rb") as fh:
            return fh.read().replace(b"\0", b" ").decode("utf-8", "replace").strip()
    except OSError:
        return ""


def _ppid_of(pid):
    data = _read_text(f"/proc/{pid}/stat")
    if not data:
        return 0
    try:
        rest = data.rsplit(")", 1)[1].strip().split()
        return int(rest[1])
    except (IndexError, ValueError):
        return 0


def _uid_of(pid):
    try:
        return os.stat(f"/proc/{pid}").st_uid
    except OSError:
        return -1


def _ancestor_pids():
    out = set()
    pid = os.getpid()
    while pid > 1 and pid not in out:
        out.add(pid)
        pid = _ppid_of(pid)
    return out


def _is_our_command(cmd, appdest, home):
    if not cmd:
        return False
    if "hongguotv" in cmd or "/appcenter/hongguo" in cmd:
        return False
    # 应用包目录 / 运行时（含 bwrap、cage、Python 入口、随包 pulseaudio）
    for needle in (
        appdest,
        "/vol1/@appcenter/fnos-desktop",
        "/vol1/@appdata/fnos-desktop",
        "/usr/local/bin/fnos-tv-",
        "/usr/local/bin/fnos_tv_",
        "/usr/local/bin/fntv-",
        home + "/.local/share/fnos-tv",
    ):
        if needle and needle in cmd:
            return True
    if cmd in ("pactl subscribe", "/usr/bin/pactl subscribe"):
        return True
    if cmd.endswith(" pactl subscribe") and "/hongguotv" not in cmd:
        return True
    if "pulseaudio" in cmd and "fnos-desktop" in cmd:
        return True
    if "udevadm monitor" in cmd and "--subsystem-match=drm" in cmd:
        return True
    # 历史 GPU 探测命令可能卡在读取 /dev/dri 设备节点上
    if cmd.startswith("head -c 4 /dev/dri/"):
        return True
    if "head -c 4 /dev/dri/" in cmd and "sh -c" in cmd:
        return True
    return False


def find_stray_pids(appdest="", home="/vol1/@apphome/fnos-desktop", uid=None):
    if uid is None:
        uid = os.getuid()
    skip = _ancestor_pids()
    appdest = appdest or os.environ.get("FNOS_TV_APPDEST") or "/var/apps/fnos-desktop/target"
    home = home or "/vol1/@apphome/fnos-desktop"
    found = []
    try:
        names = os.listdir("/proc")
    except OSError:
        return found
    for name in names:
        if not name.isdigit():
            continue
        pid = int(name)
        if pid <= 1 or pid in skip:
            continue
        if _uid_of(pid) != uid:
            continue
        cmd = _read_text(f"/proc/{pid}/cmdline")
        if _is_our_command(cmd, appdest, home):
            found.append(pid)
    return found


def cleanup_stray_processes(appdest="", home="", uid=None, wait=0.6):
    pids = find_stray_pids(appdest, home or "/vol1/@apphome/fnos-desktop", uid)
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    if pids:
        time.sleep(wait)
    left = []
    for pid in pids:
        try:
            os.kill(pid, 0)
            left.append(pid)
        except OSError:
            continue
    for pid in left:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    return pids


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--stop" not in argv:
        print("用法：fnos_tv_uninstall.py --stop", file=sys.stderr)
        return 2
    appdest = os.environ.get("FNOS_TV_APPDEST") or ""
    home = os.environ.get("FNTV_UNINSTALL_HOME") or "/vol1/@apphome/fnos-desktop"
    cleanup_stray_processes(appdest=appdest, home=home)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())