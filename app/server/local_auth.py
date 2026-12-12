#!/usr/bin/env python3
"""本机回环接口的共享口令（审计 FNTV-17，2026-12-11）。

面板的 /api/ai/*、/api/app-start、/api/tv-voice 一直是「来自 127.0.0.1
就免认证」。可插件同样是本机进程、同一个用户：这条口子等于把付费的 AI Key
白送给任何插件，也让它能借 root 面板去起应用。改成：本机请求还要带
X-FNTV-Local 头，值取自随机 token。

token 落两份：
  * /var/lib/fnos-tv/local.token —— 面板（root）写的权威副本，0600
  * <桌面用户家>/.config/fnos-tv/local.token —— 桌面进程读的那份，0600 属主
插件被 bwrap 关起来之后 /var 与 /home 都是空 tmpfs，两份都看不见。
"""
import os
import secrets
import stat

AUTH_PATH = "/var/lib/fnos-tv/local.token"
HEADER = "X-FNTV-Local"
USER_REL = os.path.join(".config", "fnos-tv", "local.token")

_TOK = ""
_HOME = None


def _read(path):
    if not path:
        return ""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            tok = fh.read(200).strip()
    except OSError:
        return ""
    return tok if 16 <= len(tok) <= 128 else ""


def _write(path, tok, owner=None):
    if not path:
        return False
    tmp = path + ".tmp"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(tok + "\n")
        if owner is not None:
            try:
                os.chown(tmp, owner[0], owner[1])
            except OSError:
                pass
        os.replace(tmp, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return True
    except OSError:
        return False


def desktop_home():
    """桌面用户的家目录：fnOS 上就是 uid 1000。找不到返回空串。"""
    global _HOME
    if _HOME is not None:
        return _HOME
    _HOME = ""
    try:
        names = sorted(os.listdir("/home"))
    except OSError:
        return _HOME
    for name in names:
        p = os.path.join("/home", name)
        try:
            st = os.stat(p)
        except OSError:
            continue
        if stat.S_ISDIR(st.st_mode) and st.st_uid == 1000:
            _HOME = p
            break
    return _HOME


def user_path():
    home = desktop_home()
    return os.path.join(home, USER_REL) if home else ""


def ensure():
    """面板侧：读权威 token，没有就生成并镜像给桌面用户。

    返回 (token, created)；created 为真表示这是本次刚生成的（此时老客户端
    还没来得及带头，调用方可以放行一次，落盘之后一律校验）。
    """
    global _TOK
    tok = _read(AUTH_PATH) or _TOK
    created = False
    if not tok:
        tok = secrets.token_hex(24)
        created = True
        _write(AUTH_PATH, tok)
    _TOK = tok
    up = user_path()
    if up and _read(up) != tok:
        owner = None
        try:
            st = os.stat(desktop_home())
            owner = (st.st_uid, st.st_gid)
        except OSError:
            pass
        _write(up, tok, owner)
    return tok, created


def current():
    """客户端侧：能用哪份用哪份（桌面用户读不到 /var 里那份）。"""
    return _read(AUTH_PATH) or _read(user_path())


def headers():
    tok = current()
    return {HEADER: tok} if tok else {}


def check(got):
    """面板侧校验。"""
    tok, _ = ensure()
    return bool(tok) and secrets.compare_digest(str(got or ""), tok)
