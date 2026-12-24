# coding: utf-8
"""不跟随符号链接的目录遍历与文件写入。

为什么需要这一层（2026-12-09 安全审计，F-01 / F-03 / F-07）：

面板是 root 跑的，却要替桌面用户准备家目录里的东西（~/.config、~/.cache、
~/.local）。旧实现是 `os.makedirs` + `os.stat` + `os.chown` + `os.chmod`，
这些调用**全部跟随符号链接**。桌面用户只要把自己的 ~/.config 换成一个指向
/etc 的链接，下一次安装/升级/保存相册账号时，root 就会把 /etc 的属主改成
这个用户、权限 755 —— 用户随即能在 /etc 里增删文件，等某个 root 服务或定时
任务去读，就是 root 代码执行。

真机复现（2026-12-09，未碰真 /etc）：把 home 指到临时目录、~/.config 指向
一个 root 属主的目录，调一次 ensure_user_xdg_dirs()，那个目录的属主就从
0 变成了 1000、权限 755。

这里的规矩：
  * 路径逐级用 os.open(O_DIRECTORY|O_NOFOLLOW, dir_fd=上一级) 打开，
    任何一级是符号链接就抛 UnsafePath，绝不顺着链接走；
  * 目录属主/权限用 fchown/fchmod 作用在已经打开的 fd 上，
    路径被换掉也影响不到别的目录；
  * 写文件用随机名 + O_CREAT|O_EXCL|O_NOFOLLOW，再 os.replace(dir_fd=)，
    不会出现「固定 .part / .tmp 被人预先做成链接」的窗口。

只在 Linux 上有意义（依赖 dir_fd / O_NOFOLLOW），本应用也只跑 fnOS。
"""

import errno
import os
import secrets
import stat

# O_NOFOLLOW / O_DIRECTORY 在非 Linux 平台可能缺失，缺失时退化成 0：
# 那样虽然不再拦截链接，但也不会因为常量不存在直接崩掉整个面板。
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)


class UnsafePath(OSError):
    """路径上出现了符号链接或不是目录，拒绝继续。"""

    def __init__(self, path, reason):
        super().__init__(errno.ELOOP, "%s：%s" % (reason, path))
        self.path = path


def _components(path):
    """把绝对路径拆成 [(名字, 累计路径)]，拒绝 '..'。"""
    if not os.path.isabs(path):
        raise ValueError("只接受绝对路径：%r" % (path,))
    out = []
    cur = "/"
    for name in path.strip("/").split("/"):
        if not name or name == ".":
            continue
        if name == "..":
            raise UnsafePath(path, "路径里不允许 ..")
        cur = os.path.join(cur, name)
        out.append((name, cur))
    return out


def _open_component(parent_fd, name, path, allow_path=False):
    flags = os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW | _O_CLOEXEC
    try:
        return os.open(name, flags, dir_fd=parent_fd)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise UnsafePath(path, "是符号链接或不是目录") from None
        # fnOS 卷根 /vol1 是 000（只允许按路径穿越，不允许列目录）；
        # 包用户模式下面板只读写卷内自己的目录。祖先目录读不开时改用
        # O_PATH 拿目录 fd（openat 仍可继续向下查找），避免误判 ENOSYS/EACCES。
        if allow_path and exc.errno in (errno.EACCES, errno.EPERM):
            try:
                return os.open(name, os.O_PATH | _O_DIRECTORY | _O_NOFOLLOW | _O_CLOEXEC,
                               dir_fd=parent_fd)
            except OSError as exc2:
                if exc2.errno in (errno.ELOOP, errno.ENOTDIR):
                    raise UnsafePath(path, "是符号链接或不是目录") from None
                raise
        raise


def open_dir(path, create=False, mode=0o755, uid=None, gid=None,
             fix_existing=False, log=None, fix_ancestors=False):
    """逐级打开绝对路径 path，返回目录 fd（调用方负责 os.close）。

    create=True：缺的层级用 mkdir 建（只建缺的），新建的那一级立即
                 fchown / fchmod。
    fix_existing=True：只修**最后一级**（真正要写进去的那个目录）。审计 V4-2
                 （2026-12-14）：以前对每一级已存在目录都 fchown，于是 root 在
                 /home/<user>/.cache 里写东西会顺手把 /home（或卷根）改给这个
                 用户——属主一变，对方 chmod 一下就能改别人的家目录。现在的
                 规矩是「祖先只解析不修改」，需要连祖先一起修的调用方显式传
                 fix_ancestors=True（目前没有这种调用方）。
    """
    comps = _components(path)
    fd = os.open("/", os.O_RDONLY | _O_DIRECTORY | _O_CLOEXEC)
    try:
        for idx, (name, full) in enumerate(comps):
            created = False
            try:
                child = _open_component(fd, name, full, allow_path=idx < len(comps) - 1)
            except FileNotFoundError:
                if not create:
                    raise
                os.mkdir(name, mode, dir_fd=fd)
                created = True
                child = _open_component(fd, name, full,
                                        allow_path=idx < len(comps) - 1)
            last = idx == len(comps) - 1
            if created or (fix_existing and (last or fix_ancestors)):
                _fix_fd(child, full, uid, gid, mode if created else None, log)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def _fix_fd(fd, path, uid, gid, mode, log):
    if uid is not None:
        try:
            st = os.fstat(fd)
            need_uid = st.st_uid != uid
            need_gid = gid is not None and st.st_gid != gid
            if need_uid or need_gid:
                if not need_uid and os.geteuid() == uid:
                    # 包用户模式下进程本身就是目标用户，新建/已有目录的属主
                    # 已经正确；bwrap 的 user namespace 只映射主 gid，目标 gid
                    # （如实机 AppUsers=901）在命名空间内不可表达，fchown(-1, gid)
                    # 会返回 EINVAL。属组改不了不影响本人读写，安静跳过即可。
                    try:
                        os.fchown(fd, -1, gid)
                    except OSError as exc:
                        if exc.errno not in (errno.EINVAL, errno.EPERM):
                            raise
                else:
                    os.fchown(fd, uid, gid if gid is not None else -1)
        except OSError as exc:
            if log:
                log("修正目录属主失败 %s：%s" % (path, exc))
    if mode is not None:
        try:
            os.fchmod(fd, mode)
        except OSError as exc:
            if log:
                log("修正目录权限失败 %s：%s" % (path, exc))


def ensure_dir(path, mode=0o755, uid=None, gid=None, fix_existing=False, log=None):
    """确保目录存在（不跟随链接），返回 None；出错抛 UnsafePath / OSError。"""
    fd = open_dir(path, create=True, mode=mode, uid=uid, gid=gid,
                  fix_existing=fix_existing, log=log)
    os.close(fd)


def is_plain_dir(path):
    """lstat 判断：存在、是真实目录、不是符号链接。"""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISDIR(st.st_mode)


def write_file(path, data, mode=0o600, uid=None, gid=None,
               dir_mode=0o700, log=None):
    """原子写文件：父目录逐级不跟随链接，文件用随机临时名 + O_EXCL。

    返回最终写入的路径。任何一级是符号链接都抛 UnsafePath。
    """
    parent, base = os.path.split(path)
    if not base:
        raise ValueError("路径缺少文件名：%r" % (path,))
    dir_fd = open_dir(parent, create=True, mode=dir_mode, uid=uid, gid=gid,
                      fix_existing=True, log=log)
    tmp = ".%s.%s.tmp" % (base, secrets.token_hex(6))
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW
                     | _O_CLOEXEC, mode, dir_fd=dir_fd)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
                if uid is not None:
                    st = os.fstat(fh.fileno())
                    need_uid = st.st_uid != uid
                    need_gid = gid is not None and st.st_gid != gid
                    if need_uid or need_gid:
                        if not need_uid and os.geteuid() == uid:
                            # 同 _fix_fd：bwrap 里目标属组可能未映射（EINVAL），
                            # 新建文件属主已是目标用户，属组不改也能安全读写。
                            try:
                                os.fchown(fh.fileno(), -1, gid)
                            except OSError as exc:
                                if exc.errno not in (errno.EINVAL, errno.EPERM):
                                    raise
                        else:
                            os.fchown(fh.fileno(), uid,
                                      gid if gid is not None else -1)
                os.fchmod(fh.fileno(), mode)
        except BaseException:
            try:
                os.unlink(tmp, dir_fd=dir_fd)
            except OSError:
                pass
            raise
        os.replace(tmp, base, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
    finally:
        os.close(dir_fd)
    return path


def read_file(path, max_bytes=1 << 20):
    """不跟随链接地读一个小文件；不存在返回空串，链接/非普通文件抛 UnsafePath。"""
    fd = os.open(path, os.O_RDONLY | _O_NOFOLLOW | _O_CLOEXEC)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise UnsafePath(path, "不是普通文件")
        with os.fdopen(fd, "r", encoding="utf-8", closefd=False) as fh:
            return fh.read(max_bytes)
    finally:
        os.close(fd)
