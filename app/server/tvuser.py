"""解析 TV 会话用户与其家目录。

早期把会话用户写死成某台机器上的具体用户名，带来两类真实故障：
  1. 向导里填了别的桌面用户 → 相册免登录、cookie 缓存、凭据文件全部失效；
  2. 服务以 root 跑时会在那个用户的家目录下凭空建目录写 0600 文件，
     真实登录用户读不到，表现为「填了账号密码但电视还是要登录」。

解析顺序：环境变量 FNOS_TV_USER → desktop.conf 的 user= → 活跃图形会话
→ 第一个普通用户 → 当前进程用户。
"""

import os
import pwd
import subprocess

_CONF_CANDIDATES = (
    "/var/apps/fnos-desktop/etc/desktop.conf",
    "/var/lib/fnos-desktop/desktop.conf",
)

_FALLBACK = os.environ.get("FNOS_TV_USER", "")


def _conf_user():
    for path in _CONF_CANDIDATES:
        try:
            with open(path, encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if line.startswith("user="):
                        value = line.split("=", 1)[1].strip()
                        if value:
                            return value
        except OSError:
            continue
    return ""


def _session_user_from_loginctl():
    try:
        out = subprocess.run(
            ["loginctl", "list-sessions", "--no-legend"],
            capture_output=True, text=True, timeout=2).stdout
    except Exception:
        return ""
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        name = parts[2]
        try:
            if pwd.getpwnam(name).pw_uid >= 1000:
                return name
        except KeyError:
            continue
    return ""


def _first_regular_user():
    try:
        for entry in sorted(pwd.getpwall(), key=lambda e: e.pw_uid):
            if 1000 <= entry.pw_uid < 65534 and entry.pw_name != "nobody":
                return entry.pw_name
    except Exception:
        pass
    return ""


def session_user():
    return (os.environ.get("FNOS_TV_USER", "").strip()
            or _conf_user() or _session_user_from_loginctl()
            or _first_regular_user() or _FALLBACK or _current_user())


def _current_user():
    try:
        return pwd.getpwuid(os.getuid()).pw_name
    except KeyError:
        return ""


def user_home(user=None):
    user = user or session_user()
    if not user:
        return os.path.expanduser("~")
    # 应用中心包用户的 passwd home 仍是 /home/<pkguser>（通常不存在），真实 HOME
    # 由应用中心通过 TRIM_PKGHOME/HOME 指向 /vol1/@apphome/<app>。相册、文件、
    # 云盘服务都走这里取凭据/cookie，不能只信 pwd.pw_dir。
    try:
        cur = pwd.getpwuid(os.getuid()).pw_name
    except (KeyError, AttributeError):
        cur = ""
    if user in (cur, os.environ.get("TRIM_RUN_USERNAME", ""),
                os.environ.get("TRIM_USERNAME", "")):
        env_home = (os.environ.get("TRIM_PKGHOME")
                    or os.environ.get("HOME"))
        if env_home:
            return env_home
    try:
        home = pwd.getpwnam(user).pw_dir
    except KeyError:
        return os.path.join("/home", user)
    if (not home or home == "/nonexistent"
            or (not os.path.isdir(home) and os.environ.get("HOME"))):
        return os.environ.get("HOME") or home
    return home


def album_cache_dir(user=None):
    return os.path.join(user_home(user), ".cache", "fnos-tv-album")


def album_cred_file(user=None):
    return os.path.join(album_cache_dir(user), "credentials.json")


def album_cookie_cache(user=None):
    return os.path.join(album_cache_dir(user), "cookies.txt")


def chromium_cookie_db(user=None):
    return os.path.join(user_home(user), ".local", "share", "fnos-tv",
                        "profile", "Cookies")


def chown_to_session_user(path, user=None):
    """root 写文件后把属主交还给会话用户；非 root 静默跳过。"""
    if not (hasattr(os, "geteuid") and os.geteuid() == 0):
        return
    try:
        pw = pwd.getpwnam(user or session_user())
        os.chown(path, pw.pw_uid, pw.pw_gid)
    except (KeyError, OSError):
        pass
