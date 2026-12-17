#!/usr/bin/env python3
"""本机回环接口的共享口令 + 「这是不是可信本机调用」的唯一判定（审计 FNTV-17）。

面板的 /api/ai/*、/api/app-start、/api/tv-voice 一直是「来自 127.0.0.1 就免
认证」。可插件同样是本机进程、同一个用户：这条口子等于把付费的 AI Key 白送
给任何插件，也让它能借 root 面板去起应用。改成：本机请求还要带
X-FNTV-Local 头，值取自随机 token。

2.7.83 起口令只留一份：`/var/lib/fnos-tv/shared/local.token`（root 写，
0640、属组 AppUsers）。面板用户与桌面用户都在 AppUsers 组里，两个人读的是
同一个文件——以前面板写 /var 一份、helper 再往桌面用户家目录抄一份，两份
任何一次写失败就出现「面板认、桌面不认」的静默分叉。插件被 bwrap 关起来后
/var 是空 tmpfs，看不见这份。

以前的「刚生成口令的第一次请求放行」也删了：那是为了让升级后的第一条语音
请求别哑掉，代价是升级窗口里谁都能不带口令打本机接口。现在安装/升级脚本
在启动面板之前先把口令生成好（见 cmd/install_callback），面板不再放行。
"""
import grp
import hmac
import os
import secrets
import stat

# 唯一的权威位置（与 fntv_contracts/paths.py 的 SHARED_DIR 一致）
SHARED_DIR = "/var/lib/fnos-tv/shared"
AUTH_PATH = os.path.join(SHARED_DIR, "local.token")
HEADER = "X-FNTV-Local"
GROUP_NAME = "AppUsers"

# 旧副本位置：只读不写，升级时清掉（读它只是为了老机器平滑过渡）
LEGACY_PATHS = (
    "/var/lib/fnos-tv/local.token",
    os.path.join(".config", "fnos-tv", "local.token"),   # 桌面用户家目录
)

_TOK = ""
_HOME = None


def _read(path):
    """读口令：不跟随符号链接，只接受普通文件（审计 V4-P1）。"""
    if not path:
        return ""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return ""
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return ""
        with os.fdopen(fd, "r", encoding="utf-8", closefd=False) as fh:
            tok = fh.read(200).strip()
    except OSError:
        return ""
    finally:
        os.close(fd)
    return tok if 16 <= len(tok) <= 128 else ""


def desktop_user():
    """桌面登录用户名（家目录名）；找不到返回空串。"""
    home = desktop_home()
    return os.path.basename(home) if home else ""


def _desktop_gid():
    """桌面用户的主组 gid（fnOS 上是 Users）。"""
    try:
        return os.stat(desktop_home()).st_gid
    except OSError:
        return os.getgid()


def _shared_gid():
    """token 的属组：桌面用户真读得到的那一个。

    设计原意是「面板用户与桌面用户在同一个 AppUsers 组」，但应用中心只把
    AppUsers 当面板用户的主组，桌面用户（uid 1000）并不自动加入；真机上
    `getent group AppUsers` 是空组，于是 0640 的口令桌面进程读不到，
    /api/app-start、/api/ai/* 全变 401。所以先确认桌面用户确实在 AppUsers，
    否则退回它的主组——面板用户是文件 owner，换属组不影响它自己读。
    """
    du = desktop_user()
    try:
        g = grp.getgrnam(GROUP_NAME)
        if du and (du in g.gr_mem or _desktop_gid() == g.gr_gid):
            return g.gr_gid
    except KeyError:
        pass
    return _desktop_gid()


def _write(tok):
    """写唯一一份：0640，属主＝面板用户，属组＝_shared_gid()。

    安装脚本（root）会先把这份建好并设好属主/属组；面板侧只在缺失时兜底写。
    非 root 时 chown 到 root 一定失败（以前就是静默失败，留下 fnos-desktop:AppUsers
    的空组属组），所以这里不再假装能 chown 给 root：只有 root 才改属主。

    审计 V4-P1（2026-12-14）：以前是固定名 `local.token.tmp` + O_CREAT|O_TRUNC，
    没有任何 O_EXCL / O_NOFOLLOW，写完后还按**路径** chown / chmod。shared 目录
    属主就是面板用户，于是面板 UID（或任何以面板 UID 执行的代码）可以预先把
    `local.token.tmp` 做成指向别处的链接，再经合法的 local-token 动作让 root
    跟随链接截断目标、写入令牌、把目标 chown 成面板 UID —— 目标是
    /var/apps 里会被 root 执行的面板代码时就是 root 代码执行。

    现在的做法：
      * 目录用 O_DIRECTORY|O_NOFOLLOW 打开，之后所有动作都作用在这个 fd 上，
        目录被换成链接只会让打开失败，不会顺着链接跑；
      * 临时文件用随机名 + O_CREAT|O_EXCL|O_NOFOLLOW，不可能被预置成链接；
      * fchown / fchmod / write / fsync 全在同一个 fd 上完成，最后
        os.replace(src_dir_fd=, dst_dir_fd=) 原子替换，全程不碰路径字符串。
    """
    # 目录从 AUTH_PATH 推出来（而不是写死 SHARED_DIR）：测试/特殊部署把
    # AUTH_PATH 指到别处时，写盘必须跟着走，否则会出现「测试里永远写不进去」。
    directory = os.path.dirname(AUTH_PATH) or SHARED_DIR
    name = os.path.basename(AUTH_PATH) or "local.token"
    o_nofollow = getattr(os, "O_NOFOLLOW", 0)
    o_dir = getattr(os, "O_DIRECTORY", 0)
    o_cloexec = getattr(os, "O_CLOEXEC", 0)
    dfd = -1
    try:
        os.makedirs(directory, mode=0o755, exist_ok=True)
        dfd = os.open(directory, os.O_RDONLY | o_dir | o_nofollow | o_cloexec)
        try:
            os.fchmod(dfd, 0o755)
        except OSError:
            pass
        try:
            owner = os.fstat(dfd).st_uid if os.geteuid() == 0 else -1
        except OSError:
            owner = -1
        gid = _shared_gid()
        tmp = ".%s.%s.tmp" % (name, secrets.token_hex(8))
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | o_nofollow
                     | o_cloexec, 0o600, dir_fd=dfd)
        try:
            data = (tok + "\n").encode("utf-8")
            off = 0
            while off < len(data):
                off += os.write(fd, data[off:])
            try:
                os.fchown(fd, owner, gid)
            except OSError:
                pass             # 安装脚本会再修一次；读不到时 ensure 会重试
            os.fchmod(fd, 0o640)
            try:
                os.fsync(fd)
            except OSError:
                pass
        except BaseException:
            os.close(fd)
            try:
                os.unlink(tmp, dir_fd=dfd)
            except OSError:
                pass
            raise
        os.close(fd)
        os.replace(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd)
        return True
    except OSError:
        return False
    finally:
        if dfd >= 0:
            try:
                os.close(dfd)
            except OSError:
                pass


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
    return os.path.join(home, LEGACY_PATHS[1]) if home else ""


def legacy_paths():
    out = [LEGACY_PATHS[0]]
    up = user_path()
    if up:
        out.append(up)
    return out


def ensure():
    """面板侧：读唯一那份，没有就生成。返回 (token, created)。

    created 只用于日志，不再有任何「刚生成就放行」的语义（调用方不许拿它
    当认证依据）。
    """
    global _TOK
    tok = _read(AUTH_PATH) or _TOK
    created = False
    if not tok:
        # 升级过渡：旧副本里已有口令就沿用，避免所有客户端同时失效
        for p in (LEGACY_PATHS[0], user_path()):
            tok = _read(p)
            if tok:
                break
    if not tok:
        tok = secrets.token_hex(24)
        created = True
    if not _write(tok):
        return "", created       # 写不进去就是没有口令，调用方一律拒绝
    _TOK = tok
    return tok, created


def current():
    """客户端侧：先读唯一那份；老机器上还没生成时退回旧副本（只读）。"""
    tok = _read(AUTH_PATH) or _TOK
    if tok:
        return tok
    for p in (LEGACY_PATHS[0], user_path()):
        tok = _read(p)
        if tok:
            return tok
    return ""


def headers():
    tok = current()
    return {HEADER: tok} if tok else {}


def check(got):
    """校验口令。模块拿不到口令（没生成/写不进去）时一律 False。"""
    if not got:
        return False
    tok = current() or ensure()[0]
    if not tok:
        return False
    return hmac.compare_digest(str(got).strip(), tok)


def is_loopback(peer):
    return str(peer or "") in ("127.0.0.1", "::1", "::ffff:127.0.0.1")


def trusted_local(handler):
    """唯一的「可信本机调用」判定，所有服务都调这一个。

    四条同时成立才算：对端是回环、Host 是回环、没有任何 X-Forwarded-*、
    口令正确。任何一条不确定（包括 local_auth 自己读不到口令）都返回 False。
    """
    try:
        peer = handler.client_address[0] if handler.client_address else ""
    except (AttributeError, IndexError, TypeError):
        return False
    if not is_loopback(peer):
        return False
    try:
        host = (handler.headers.get("Host") or "").strip().lower()
        hostname = host.split(":")[0]
        if hostname not in ("127.0.0.1", "localhost", "::1"):
            return False
        for h in ("X-Forwarded-For", "X-Forwarded-Host",
                  "X-Forwarded-Uri", "X-Real-IP"):
            if handler.headers.get(h):
                return False
        return check(handler.headers.get(HEADER))
    except AttributeError:
        return False


def cleanup_legacy():
    """升级时删掉旧副本（调用方是 root）：读不到也别报错，只返回删掉的路径。"""
    removed = []
    for p in legacy_paths():
        try:
            os.unlink(p)
            removed.append(p)
        except OSError:
            continue
    return removed


if __name__ == "__main__":       # 安装/升级脚本在启面板之前先跑一次
    import json
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "cleanup":
        print(json.dumps({"removed": cleanup_legacy()}, ensure_ascii=False))
        sys.exit(0)
    tok, created = ensure()
    print(json.dumps({"ok": bool(tok), "created": created,
                      "path": AUTH_PATH}, ensure_ascii=False))
    sys.exit(0 if tok else 1)
