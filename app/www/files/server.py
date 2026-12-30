#!/usr/bin/env python3
"""fnos TV 文件管理后端（端口 8768）。

职责：
  1. 在电视上浏览本机 NAS 共享目录（目录 / 图片 / 音频 / 视频 / fpk 包）
  2. 以带 Range 的本地 HTTP 流把文件交给前端：图片查看、音频播放、
     视频直链（再由启动器原生 mpv 接管硬解）
  3. 识别 .fpk 包，经应用中心既有后端接口发起安装并轮询进度

设计取舍：
  - 浏览直接读本机文件系统。TV 桌面就跑在 NAS 上，共享卷已挂载在
    /vol* 下；走本地文件比逆向文件站 CGI 更稳，权限也跟随会话用户。
  - 鉴权复用相册后端那套会话（cookie / 签名 / 服务端登录），部署时
    album_client 等模块随本目录一起拷到 /usr/local/bin/fnos-tv-files。
  - 只允许读白名单根目录之内的路径，realpath 解析后拒绝符号链接逃逸。

不依赖第三方库。
"""

import os, sys
# 端口/接口来自公共契约包（仓库 app/lib，装机 /usr/local/bin）
_REPO_LIB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib")
for _cand in ("/usr/local/bin", "/usr/lib/fntv/python", _REPO_LIB,
              os.path.dirname(os.path.abspath(__file__))):
    if os.path.isdir(os.path.join(_cand, "fntv_contracts")):
        if _cand not in sys.path:
            sys.path.insert(0, _cand)
        break
from fntv_contracts import api as C_API, paths as C_PATHS, ports as C_PORTS
from fntv_contracts import typography as C_TYPO


import json
import locale
import os
import posixpath
import stat
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
import urllib.parse
import urllib.request
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# 排序跟随系统区域设置（zh_CN.UTF-8），使中文目录与字母目录的相对顺序
# 与飞牛自带文件管理器一致；取不到区域设置时退化为默认字节序。
try:
    locale.setlocale(locale.LC_COLLATE, "")
except locale.Error:
    pass


def _name_key(name):
    """文件名排序键：目录组内按区域设置（拼音/locale）排序，忽略大小写。"""
    try:
        return locale.strxfrm(name.lower())
    except locale.Error:
        return name.lower()

PORT = C_PORTS.FILES
HOST = "127.0.0.1"
HERE = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(HERE, "static")

sys.path.insert(0, HERE)
try:
    import album_client as _ac
except Exception:  # 部署缺文件时浏览/媒体仍可用，仅安装接口降级
    _ac = None
try:
    import tvuser as _tvuser
except Exception:
    _tvuser = None
try:
    import fnos_login as _flogin
except Exception:
    _flogin = None
try:
    import fnos_files_api as _files_api
except Exception:
    _files_api = None

if _tvuser is not None:
    CRED_FILE = _tvuser.album_cred_file()
else:
    CRED_FILE = os.path.join(os.path.expanduser("~"),
                             ".cache", "fnos-tv-album", "credentials.json")

VIDEO_EXTS = {"mp4", "mkv", "webm", "ts", "flv", "mov", "avi",
              "m2ts", "mts", "mpg", "mpeg", "rmvb", "wmv"}
AUDIO_EXTS = {"mp3", "aac", "flac", "ogg", "wav", "m4a", "opus",
              "ape", "wma", "amr"}
IMAGE_EXTS = {"jpg", "jpeg", "png", "webp", "gif", "bmp", "heic",
              "heif", "avif", "tiff"}
FPK_EXT = "fpk"

# 系统/应用目录：文件管理器不往里钻（root 属主、ACL 与普通共享目录不同）
SYSTEM_NAMES = {
    "@appcenter", "@appconf", "@appdata", "@apphome", "@appmeta",
    "@appshare", "@apptemp", "docker", "thumb", "appcenter-downloads",
}

_MIME = {
    "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
    "webp": "image/webp", "gif": "image/gif", "bmp": "image/bmp",
    "heic": "image/heic", "heif": "image/heic", "avif": "image/avif",
    "mp3": "audio/mpeg", "aac": "audio/aac", "flac": "audio/flac",
    "ogg": "audio/ogg", "wav": "audio/wav", "m4a": "audio/mp4",
    "opus": "audio/ogg", "mp4": "video/mp4", "mkv": "video/x-matroska",
    "webm": "video/webm", "ts": "video/mp2t", "flv": "video/x-flv",
    "mov": "video/quicktime", "avi": "video/x-msvideo",
}

MAX_FPK_BYTES = 10 * 1024 * 1024 * 1024


# ---------------------------------------------------------------- 路径安全

def _isdir_fast(path, mounts=None):
    """判断是不是目录，尽量不 stat。

    /vol2 在本机就是光鸭网盘的 FUSE 挂载点，``os.path.isdir("/vol2")`` 要
    走网络、一次一两秒；而挂载点必然是目录，可以直接从挂载表回答。其余
    情况用 lstat（只问父目录的元数据，不进目标目录）。
    """
    p = os.path.abspath(path).rstrip("/") or "/"
    mounts = mounts if mounts is not None else _mount_entries()
    if _is_mount_point(p, mounts):
        return True
    try:
        return os.path.isdir(p)
    except OSError:
        return False


def _is_slow_mount(path, mounts=None):
    """路径是否落在走网络 / 网盘的挂载里（cifs、nfs、fuse 网盘）。

    这类挂载下**任何** stat 都要等远端：实测光鸭网盘一次 1~3 秒。探测
    个人目录 / 共享根时完全没有必要碰它们 —— 它们本来就归「远程挂载」
    分区展示（真机反馈「进我的文件要好几秒」，就是这里 stat /vol2/1000
    这个网盘目录造成的）。
    """
    hit = _mount_of(path, mounts)
    if not hit:
        return False
    fstype = str(hit[2] or "")
    return fstype in ("cifs", "nfs", "nfs4") or fstype.startswith("fuse.")


def _list_volumes(root="/"):
    """列出 root 下的卷目录（/vol1、/vol2 …），走 d_type 不 stat。"""
    vols = []
    try:
        for de in os.scandir(root):
            if not de.name.startswith("vol"):
                continue
            try:
                if de.is_dir(follow_symlinks=False):
                    vols.append(de.path)
            except OSError:
                continue
    except OSError:
        pass
    vols.sort(key=lambda p: (0 if os.path.basename(p) == "vol1" else 1, p))
    return vols


def discover_roots():
    """收集允许浏览的共享根目录。

    /vol<卷>/<用户或共享目录> 下，排除 @* 系统目录、docker、缩略图、回收站。
    兜底加入会话用户家目录，保证至少有一处可进。网盘 / 网络共享的卷不进来，
    它们归「远程挂载」分区，且探测它们每个条目都要等网络。
    """
    roots = []
    mounts = _mount_entries()
    try:
        for vdir in _list_volumes():
            if _is_slow_mount(vdir, mounts):
                continue
            for name in sorted(os.listdir(vdir)):
                if name in SYSTEM_NAMES or name.startswith("@"):
                    continue
                if name.startswith(".Trash"):
                    continue
                p = os.path.join(vdir, name)
                if _is_slow_mount(p, mounts):
                    # 卷内的网盘 / 网络共享挂载点：归远程挂载分区，不必探测
                    continue
                if _isdir_fast(p, mounts) and os.access(p, os.R_OK):
                    roots.append(os.path.realpath(p))
    except OSError:
        pass
    home = os.path.realpath(os.path.expanduser("~"))
    # 审计 v2 F-13（2026-12-09）：家目录**不再**无条件进 ROOTS。
    # 原来它一进来，整个 HOME 就是白名单：.ssh/id_ed25519、.config 里的面板
    # 密码、.cache/fnos-tv-album/credentials.json（NAS 明文账号）、
    # .local/state/fnos-tv/remote-token 全都能被 /raw?path=... 直接读走，
    # 而 /raw 既不看 uid 也不看是不是点文件。卷目录（/vol<n>/<用户>）已经覆盖
    # 用户自己的文件，家目录只在「一个可浏览的根都没有」时兜底。
    if (not roots) and home and os.path.isdir(home) and home not in roots:
        roots.append(home)
    # 去重并保持稳定顺序
    seen = set()
    out = []
    for r in roots:
        if r not in seen:
            seen.add(r)
            out.append(r)
    return out


# ROOTS 在 _mount_entries 定义之后才算（判断卷目录时要先看挂载表）。

# 个人目录在进程生命周期内不会变，但每次请求都重新探测要 stat /vol2（网盘
# 挂载点），一秒起。缓存 30 秒足够，用户切分区时不再付这笔钱。
_PERSONAL_CACHE = {"at": 0.0, "value": None}
_PERSONAL_TTL = 30.0


def personal_root(root="/"):
    """当前用户在 NAS 上的个人存储目录（飞牛文件站「我的文件」）。

    fnOS 把每个用户的个人目录放在 ``/vol<卷>/<uid>`` 下；自带文件管理器
    打开默认就进这个目录，而不是把所有卷 / 用户目录平铺成一层聚合。
    找不到匹配目录时返回 None，由调用方回退到可读共享根聚合。
    ``root`` 仅为测试注入文件系统根用。
    """
    if root == "/":
        now = time.monotonic()
        if now - _PERSONAL_CACHE["at"] < _PERSONAL_TTL:
            return _PERSONAL_CACHE["value"]
    uid = str(getattr(os, "getuid", lambda: -1)())
    mounts = _mount_entries()
    value = None
    try:
        for vdir in _list_volumes(root):
            if _is_slow_mount(vdir, mounts):
                # 网盘 / 网络共享卷下不会有本机用户的个人目录，且探测要等网络
                continue
            p = os.path.join(vdir, uid)
            if _isdir_fast(p, mounts) and os.access(p, os.R_OK):
                value = os.path.realpath(p)
                break                       # vol1 优先，命中即停
    except OSError:
        pass
    if root == "/":
        _PERSONAL_CACHE["at"] = time.monotonic()
        _PERSONAL_CACHE["value"] = value
    return value


# 文件站默认视图标题（对齐飞牛「我的文件」）
PERSONAL_LABEL = "我的文件"
# 对齐飞牛文件站分区：远程挂载（网络共享 / 网盘）与外接存储（本地外挂块盘）
REMOTE_LABEL = "远程挂载"
EXTERNAL_LABEL = "外接存储"


def _mount_entries(mounts_file="/proc/mounts"):
    """解析挂载表，返回 [(source, target, fstype)]；取不到时返回空表。"""
    entries = []
    try:
        with open(mounts_file, encoding="utf-8") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) >= 3:
                    entries.append((parts[0], parts[1], parts[2]))
    except OSError:
        pass
    return entries


def _is_mount_point(path, mounts):
    """路径本身是不是挂载点。挂载点必然是目录，省一次 stat。"""
    path = path.rstrip("/") or "/"
    for _source, target, _fstype in mounts:
        if target.rstrip("/") == path:
            return True
    return False


# ROOTS 在 _mount_of / _is_slow_mount 就绪后再算（见下方 _readable_dir_name 前）


def _mount_kind(target, mounts=None):
    """按挂载表判断挂载类型。

    返回 ``remote``（cifs/nfs/网盘 fuse 等网络与网盘挂载）、``disk``
    （本地块设备）或 ``None``（未单独挂载）。子目录向上匹配最近挂载点。
    """
    best = None
    for source, mtarget, fstype in (mounts or _mount_entries()):
        if target == mtarget or target.startswith(mtarget + os.sep):
            if best is None or len(mtarget) > len(best[1]):
                best = (source, mtarget, fstype)
    if not best:
        return None
    source, _mtarget, fstype = best
    if fstype in ("cifs", "nfs", "nfs4", "fuse.smb", "fuse.nfs"):
        return "remote"
    if fstype.startswith("fuse."):
        return "remote"
    if source.startswith("/dev/"):
        return "disk"
    return None


def _group_roots(roots, pr=None, mounts=None):
    """把非个人目录的可读根按挂载类型分组为 ``(remote, disk)``。

    对齐飞牛文件站：CIFS/NFS/网盘 fuse 归「远程挂载」，本地外挂块盘归
    「外接存储」；未单独挂载的本地目录不进入这两个分区。兜底家目录排除。
    ``roots`` / ``pr`` / ``mounts`` 仅供测试注入。
    """
    pr = pr if pr is not None else personal_root()
    remote, disk = [], []
    for r in (roots if roots is not None else ROOTS):
        if r.startswith("/home"):
            continue
        if pr and (r == pr or r.startswith(pr + os.sep)):
            continue
        kind = _mount_kind(r, mounts)
        if kind == "remote":
            remote.append(r)
        elif kind == "disk":
            # 只有挂载点本身才归外接存储。个人 HOME 等普通目录即使落在
            # 主数据卷（/dev/... -> /vol1）下，也不是外接盘。
            hit = _mount_of(r, mounts)
            if hit and hit[1].rstrip("/") == r.rstrip("/"):
                disk.append(r)
    return remote, disk


def _mount_of(target, mounts=None):
    """返回覆盖 target 的最内层挂载 (source, target, fstype)，没有则 None。"""
    best = None
    for source, mtarget, fstype in (mounts or _mount_entries()):
        if target == mtarget or target.startswith(mtarget + os.sep):
            if best is None or len(mtarget) > len(best[1]):
                best = (source, mtarget, fstype)
    return best


ROOTS = discover_roots()


def _readable_dir_name(name):
    return bool(name) and not name.startswith("vol")


def _mount_label(source, target, mounts=None):
    """远程挂载 / 外接存储条目的显示名（对齐飞牛：显示共享名/网盘名）。

    - SMB ``//host/share`` → ``share``；NFS ``host:/path`` → 末段目录名；
    - 网盘（``fuse.xxx``）的挂载根常常是 ``/vol2`` 这种卷号目录，或者它下面
      的某个子目录（``/vol2/影视大全``）。这两种都不该拿来当名字——真机反馈
      「网盘怎么叫影视大全」。同源另有可读的挂载点（``/vol1/1000/光鸭云盘``）
      时一律用那个名字。
    """
    mounts = mounts if mounts is not None else _mount_entries()
    src = str(source or "")
    if src.startswith("//") or (":" in src and not src.startswith("/dev/")):
        tail = src.rstrip("/").split("/")[-1]
        if tail:
            return tail
    sibling = ""
    hit = _mount_of(target, mounts)
    fstype = hit[2] if hit else ""
    for s, t, _fstype in mounts:
        if s == src and t != target:
            b = os.path.basename(t)
            if _readable_dir_name(b) and not sibling:
                sibling = b
    if fstype.startswith("fuse") and sibling:
        return sibling
    base = os.path.basename(target)
    if _readable_dir_name(base):
        return base
    return sibling or src or base


def _mount_kind_label(fstype, kind):
    """挂载条目的类型文案。"""
    fstype = str(fstype or "")
    if kind == "disk":
        return "外接存储"
    if fstype == "cifs":
        return "SMB 共享"
    if fstype in ("nfs", "nfs4"):
        return "NFS 共享"
    if fstype.startswith("fuse."):
        return "网盘挂载"
    return "远程挂载"


# statvfs 对 CIFS/网盘要走网络：实测 3 个挂载串行取容量要 4 秒。缓存之外
# 还做 stale-while-revalidate：过期了也先把旧数字给前端，后台再刷新，绝不
# 让「远程挂载」这一屏等网络（真机反馈「每次进都要加载好几秒」）。
_FREE_CACHE = {}
_FREE_TTL = 300.0
_FREE_LOCK = threading.Lock()
_FREE_REFRESHING = set()


def _read_free(path):
    try:
        st = os.statvfs(path)
        return st.f_blocks * st.f_frsize, st.f_bavail * st.f_frsize
    except OSError:
        return 0, 0


def _refresh_free_async(path):
    with _FREE_LOCK:
        if path in _FREE_REFRESHING:
            return
        _FREE_REFRESHING.add(path)

    def work():
        try:
            total, free = _read_free(path)
            with _FREE_LOCK:
                _FREE_CACHE[path] = (total, free, time.monotonic())
        finally:
            with _FREE_LOCK:
                _FREE_REFRESHING.discard(path)

    threading.Thread(target=work, daemon=True).start()


def _free_bytes(path):
    now = time.monotonic()
    with _FREE_LOCK:
        hit = _FREE_CACHE.get(path)
    if hit:
        if now - hit[2] >= _FREE_TTL:
            _refresh_free_async(path)
        return hit[0], hit[1]
    total, free = _read_free(path)
    with _FREE_LOCK:
        _FREE_CACHE[path] = (total, free, now)
    return total, free


def _usage_text(total, free):
    """飞牛式容量文案：已用 X / 共 Y。"""
    if not total:
        return ""
    used = max(0, total - free)
    return "已用 %s / 共 %s" % (_fmt_size(used), _fmt_size(total))


_NET_FSTYPES = ("cifs", "nfs", "nfs4")


def _is_net_fstype(fstype):
    f = str(fstype or "")
    return f in _NET_FSTYPES or f.startswith("fuse.")


_DISK_FSTYPES = ("ext4", "ext3", "xfs", "btrfs", "vfat", "exfat", "ntfs",
                 "ntfs3", "msdos", "f2fs", "hfsplus", "apfs")


def _mount_partition(abs_path, mounts=None):
    """路径按「最近挂载点」归属的分区，判不出返回 None。

    主数据卷（挂载点就是 /vol1 这种卷根，fstype 是本地块设备）不算外接
    存储，返回 None 交给上层按个人目录判断。
    """
    hit = _mount_of(abs_path, mounts)
    if not hit:
        return None
    _source, target, fstype = hit
    f = str(fstype or "")
    if _is_net_fstype(f):
        return "remote"
    if f in _DISK_FSTYPES and (target.rstrip("/").count("/") > 1):
        return "external"
    return None


def _remote_mount_roots(mounts=None, pr=None):
    """远程挂载分区的根：直接取挂载表里的网络 / 网盘挂载点。

    不能靠扫描 /vol2 的目录来找（那是网盘，读一层目录就等一次网络），也不
    靠 discover_roots 的白名单（那里为了快已经跳过网络挂载）。同一 source
    的多条挂载（光鸭网盘同时挂 /vol2 和 /vol1/1000/光鸭云盘）合并成一条，
    优先用可读目录名的那条做路径。
    """
    mounts = mounts if mounts is not None else _mount_entries()
    pr = pr if pr is not None else personal_root()
    best = {}
    order = []
    for source, target, fstype in mounts:
        t = target.rstrip("/")
        if not t.startswith("/vol"):
            continue
        if not _is_net_fstype(fstype):
            continue
        if pr and (pr == t or pr.startswith(t + os.sep)):
            continue                    # 覆盖整个个人目录的挂载点不单列
        key = (source, fstype)
        inside_pr = bool(pr and (t == pr or t.startswith(pr + os.sep)))
        rank = (0 if inside_pr else 1,
                1 if _readable_dir_name(os.path.basename(t)) else 0)
        prev = best.get(key)
        if prev is None:
            best[key] = (t, rank)
            order.append(key)
        elif rank > prev[1]:
            best[key] = (t, rank)
    return [best[k][0] for k in order]


def _is_efi_partition(source):
    """块设备是否为 EFI 系统分区（U 盘 Ventoy 的 32MB VTOYEFI 等不列出）。"""
    name = os.path.basename(str(source or ""))
    if not name:
        return False
    try:
        with open("/sys/class/block/%s/dev" % name, encoding="utf-8") as fh:
            major_minor = fh.read().strip()
        with open("/run/udev/data/b%s" % major_minor, encoding="utf-8",
                  errors="ignore") as fh:
            for line in fh:
                if line.startswith("E:ID_PART_ENTRY_TYPE="):
                    ptype = line.split("=", 1)[1].strip().lower()
                    return ptype in ("0xef",
                                     "c12a7328-f81f-11d2-ba4b-00a0c93ec93b")
    except OSError:
        pass
    return False


def _external_mount_roots(mounts=None):
    """外接存储根：挂载表里的本地块盘挂载点（/vol00/HIKSEMI 这类）。

    包用户无权遍历 /vol00，但挂载表可读；实际列目录/下载在已登录时走
    fnOS 文件服务的 vol00/... 相对路径。EFI 系统分区不展示。
    """
    mounts = mounts if mounts is not None else _mount_entries()
    out = []
    for source, target, fstype in mounts:
        t = target.rstrip("/")
        if not t.startswith("/vol") or t.count("/") <= 1:
            continue
        if str(fstype or "") not in _DISK_FSTYPES:
            continue
        if _is_efi_partition(source):
            continue
        if t not in out:
            out.append(t)
    out.sort(key=lambda p: (0 if p.startswith("/vol00/") else 1, _name_key(os.path.basename(p))))
    return out


def _remote_external_roots(mounts=None):
    """已登录文件服务时，外接存储的虚拟根列表（fnfile:vol00/HIKSEMI）。"""
    if _files_api is None:
        return []
    return [_files_api.to_virtual_path(t.lstrip("/"))
            for t in _external_mount_roots(mounts)]


def _remote_allowed_roots(rs):
    """文件服务会话在 TV 端允许浏览的全部相对根：个人目录 + 外接存储。"""
    root_rel = str((rs or {}).get("root_rel") or "").strip("/")
    roots = [root_rel] if root_rel else []
    if _files_api is not None:
        for vroot in _remote_external_roots():
            rel = vroot[len(_files_api.PREFIX):]
            if rel and rel not in roots:
                roots.append(rel)
    return roots


def _remote_external_entries():
    """外接存储分区根视图（虚拟路径条目）。"""
    out = []
    for vroot in _remote_external_roots():
        rel = vroot[len(_files_api.PREFIX):]
        entry = _entry(vroot, os.path.basename(rel), True, size=0, mtime=0)
        entry["kind"] = "disk"
        entry["sub"] = EXTERNAL_LABEL
        out.append(entry)
    out.sort(key=lambda e: _name_key(e["name"]))
    return out


def _partition_mount_entries(kind, roots=None, pr=None, mounts=None):
    """远程挂载 / 外接存储分区的根视图：列出**挂载点**，不展开其内容。

    飞牛文件管理就是这么处理的——「远程挂载」里先看到 DSH、opencode、
    光鸭云盘 这些挂载条目，点进去才浏览文件；把各挂载的顶层目录平铺聚合
    在一起对不上它的层级（真机反馈 2026-11-29）。
    """
    mounts = mounts if mounts is not None else _mount_entries()
    pr = pr if pr is not None else personal_root()
    if kind == "remote":
        roots = list(roots) if roots is not None else _remote_mount_roots(mounts, pr)
    else:
        _remote, disk = _group_roots(roots if roots is not None else ROOTS,
                                    pr=pr, mounts=mounts)
        roots = list(disk)
    info = []
    for root in roots:
        hit = _mount_of(root, mounts)
        source, _t, fstype = hit if hit else ("", root, "")
        info.append((root, source, fstype))
    # 容量并行取：每个挂载的 statvfs 都可能等网络，串行会叠加。
    sizes = {}
    if roots:
        with ThreadPoolExecutor(max_workers=min(4, len(roots))) as pool:
            for root, size in zip(roots, pool.map(_free_bytes, roots)):
                sizes[root] = size
    out = []
    for root, source, fstype in info:
        # 挂载点本身就是慢 stat 的源头（网盘 / CIFS），名字和容量已另外算好，
        # 这里不再 stat。
        entry = _entry(root, _mount_label(source, root, mounts), True,
                       size=0, mtime=0)
        entry["kind"] = "remote" if kind == "remote" else "disk"
        sub = _mount_kind_label(fstype, kind)
        usage = _usage_text(*sizes.get(root, (0, 0)))
        if usage:
            sub += " · " + usage
        entry["sub"] = sub
        out.append(entry)
    out.sort(key=lambda e: _name_key(e["name"]))
    return out


def _fmt_size(n):
    if not n and n != 0:
        return ""
    units = ["B", "KB", "MB", "GB", "TB", "PB"]
    v = float(n)
    i = 0
    while v >= 1024 and i < len(units) - 1:
        v /= 1024.0
        i += 1
    return ("%d " % v if v >= 100 or i == 0 else "%.1f " % v) + units[i]


def _remote_session():
    """文件服务远程登录态（TV 面板登录后可用），不可用返回 None。"""
    if _files_api is None:
        return None
    try:
        return _files_api.remote_session()
    except Exception:
        return None


def partitions():
    """文件管理分区清单（对齐飞牛文件站左侧栏）。

    固定三项、固定顺序：我的文件 → 外接存储 → 远程挂载。**外接存储没有
    设备时也保留**（飞牛同样常驻这个入口，点进去是空列表），否则用户会
    以为分类丢了（真机反馈 2026-11-29：「三个分类只有两个」）。

    「我的文件」在包用户模式下不可直接读 /vol1/<用户 uid>，TV 面板登录
    NAS 文件服务后改走远程协议，分区根使用虚拟路径 fnfile:vol1/<uid>。

    返回 [{"key", "label", "root", "kind", "roots"}]。各分区可能聚合多个
    挂载根，``roots`` 给出全部根目录，``root`` 取首个。
    """
    parts = []
    rs = _remote_session()
    if rs:
        vroot = _files_api.to_virtual_path(rs.get("root_rel") or "")
        parts.append({"key": "personal", "label": PERSONAL_LABEL,
                      "root": vroot, "kind": "personal", "roots": [vroot]})
        pr = None
    else:
        pr = personal_root()
        if pr and _isdir_fast(pr):
            parts.append({"key": "personal", "label": PERSONAL_LABEL,
                          "root": pr, "kind": "personal", "roots": [pr]})
    if rs:
        disk = _remote_external_roots()
    else:
        _remote, disk = _group_roots(ROOTS, pr=pr)
    parts.append({"key": "external", "label": EXTERNAL_LABEL,
                  "root": disk[0] if disk else "", "kind": "external",
                  "roots": disk})
    remote = [r for r in _remote_mount_roots(pr=pr) if r not in disk]
    parts.append({"key": "remote", "label": REMOTE_LABEL,
                  "root": remote[0] if remote else "", "kind": "remote",
                  "roots": remote})
    return parts


def _mount_roots_extra(mounts=None):
    """白名单之外还要放行的挂载根：网盘 / 网络共享 / 外挂块盘。

    discover_roots 为了不踩网络已经把网盘卷排除了，但远程挂载分区里的条目
    （/vol2 光鸭网盘、/vol02/1000-0-xxx SMB）点进去必须能读，否则 safe_resolve
    一律拒绝（真机表现：挂载列表能看见，点进去报「路径不可访问」）。
    主数据卷的卷根不放行，个人目录由 ROOTS 覆盖。
    """
    out = []
    for _src, target, fstype in (mounts if mounts is not None
                                 else _mount_entries()):
        t = target.rstrip("/")
        if not t.startswith("/vol"):
            continue
        if _is_net_fstype(fstype):
            out.append(t)
        elif fstype in _DISK_FSTYPES and t.count("/") > 1:
            out.append(t)
    return out


def _has_dot_segment(real_path, root):
    """realpath 之后复查：相对白名单根的那几段里不许出现点开头的段。

    只看「根之下」的部分：根以上的目录（/vol1、/vol02/1000-0-xxxx）本来就
    可能带点或 @，不属于用户可控范围，不该因此把整棵共享卷判死。
    """
    try:
        rel = os.path.relpath(real_path, root)
    except (OSError, ValueError):
        return True
    for seg in rel.split(os.sep):
        if seg and seg != "." and seg.startswith("."):
            return True
    return False


def safe_resolve(path):
    """把请求路径解析成本机 realpath；越界 / 非法返回 None。"""
    if not path or not isinstance(path, str):
        return None
    path = path.strip()
    if not path or path == "/":
        return None
    parts = path.split("/")
    if ".." in parts:
        return None
    # 审计 v2 F-13：点开头的路径段一律不放行。文件站是拿来给人看照片/视频的，
    # 不需要 .ssh / .config / .cache / .local —— 而 NAS 明文账号、面板密码、
    # 遥控 token、浏览器 profile 恰好都在这些目录里。列表本来就把点文件藏了，
    # 只是「藏起来」挡不住知道路径的直接请求，这里从入口拒掉。
    if any(p.startswith(".") and p not in ("", ".") for p in parts):
        return None
    try:
        cand = os.path.realpath(path)
    except OSError:
        return None
    if cand == "/" or not cand.startswith("/"):
        return None
    for root in ROOTS + _mount_roots_extra():
        if cand == root or cand.startswith(root + os.sep):
            # 审计 F-13 补口（FNTV-02 2026-12-10）：上面只查了「用户输入的原始串」，
            # 真正打开的是 realpath 之后的结果。白名单目录里放一个普通名字的
            # 软链指向 .ssh / .config，就能把点文件洗白。这里按「相对白名单根」
            # 的路径段再复查一次，软链、硬链、mount 都逃不掉。
            if _has_dot_segment(cand, root):
                return None
            return cand
    return None


def ext_of(name):
    if "." not in name:
        return ""
    return name.rsplit(".", 1)[-1].lower()


def kind_of(name, is_dir):
    if is_dir:
        return "dir"
    ext = ext_of(name)
    if ext == FPK_EXT:
        return "fpk"
    if ext in VIDEO_EXTS:
        return "video"
    if ext in AUDIO_EXTS:
        return "audio"
    if ext in IMAGE_EXTS:
        return "image"
    return "other"


def _entry(abs_path, name, is_dir, size=None, mtime=None):
    """构造列表条目。

    ``size`` / ``mtime`` 已由调用方给出时不再 stat。列目录时目录条目一律
    不 stat：NAS 的 /vol1/1000 里就挂着光鸭网盘 FUSE 挂载点，stat 它要走
    网络，一秒起（真机反馈「进我的文件要好几秒」）。
    """
    if size is None or mtime is None:
        try:
            st = os.stat(abs_path)
            size = 0 if is_dir else st.st_size
            mtime = int(st.st_mtime)
        except OSError:
            size, mtime = 0, 0
    return {
        "name": name,
        "path": abs_path,
        "dir": is_dir,
        "size": size,
        "mtime": mtime,
        "kind": kind_of(name, is_dir),
        "ext": ext_of(name),
    }


def list_dir(abs_path):
    """列目录；返回 (parent, entries)。root 视图时 parent 为 ""。

    走 ``os.scandir``：目录 / 软链类型直接来自 readdir 的 d_type，不再对
    每个条目 stat。旧实现每个条目要 isdir + islink + stat 三次系统调用，
    碰到目录里的 FUSE 挂载点（光鸭网盘）就是三次网络往返，把首屏拖到 3~5
    秒（真机反馈「远没有飞牛的文件管理器快」）。
    """
    if abs_path in ROOTS:
        parent = ""
    else:
        parent = os.path.dirname(abs_path)
        if parent not in ROOTS and not any(
                parent == r or parent.startswith(r + os.sep) for r in ROOTS):
            parent = ""
    entries = []
    try:
        scan = os.scandir(abs_path)
    except OSError:
        return parent, None
    mounts = None
    with scan:
        for de in scan:
            name = de.name
            if name.startswith("."):
                continue
            p = de.path
            try:
                is_link = de.is_symlink()
                is_dir = False if is_link else de.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if is_link:
                # 软链目标若逃逸出白名单，不展示，避免点进去读越界文件
                target = safe_resolve(os.path.realpath(p))
                if target is None:
                    continue
                try:
                    is_dir = os.path.isdir(p)
                except OSError:
                    is_dir = False
            if not is_link and not is_dir and mounts is None:
                # d_type 认不出（DT_UNKNOWN）时才有必要看挂载表兜底
                mounts = _mount_entries()
                is_dir = _is_mount_point(p, mounts)
            size = 0
            mtime = 0
            if not is_dir:
                try:
                    st = de.stat(follow_symlinks=False)
                    size = st.st_size
                    mtime = int(st.st_mtime)
                except OSError:
                    pass
            entries.append(_entry(p, name, is_dir, size=size, mtime=mtime))
    entries.sort(key=lambda e: (not e["dir"], _name_key(e["name"])))
    return parent, entries


def mime_for(ext):
    return _MIME.get(ext, "application/octet-stream")


# ---------------------------------------------------------------- 应用中心

class AppCenterError(Exception):
    """应用中心调用失败（含未登录、向导/许可需人工确认等）。"""

    def __init__(self, message, kind="error", detail=None):
        super().__init__(message)
        self.message = message
        self.kind = kind
        self.detail = detail


def load_creds():
    """读取面板保存的账号密码（与相册后端同一凭据文件）。"""
    try:
        with open(CRED_FILE, encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict) and data.get("username") and data.get("password"):
            return data
    except (OSError, ValueError):
        pass
    return None


def _session_cookie():
    if _ac is None:
        return ""
    try:
        return _ac.read_cookies() or ""
    except Exception:
        return ""


def _relogin():
    """会话过期时用保存的账号密码重新登录，刷新内存/磁盘 cookie。

    真机实测：应用中心只认当前有效的 ost；相册缓存在 TV 侧可能是
    上一轮会话的旧 token，直接调应用中心会 401。这里在 401/403 时
    现场走一次纯 Python WS 登录换新 token，而不是把旧 cookie 反复重试。
    """
    if _ac is None or _flogin is None:
        return False
    creds = load_creds()
    if not creds:
        return False
    ck = _flogin.login(_ac.resolve_base(),
                       creds.get("username", ""),
                       creds.get("password", ""))
    if not ck:
        return False
    try:
        _ac.set_session_cookie(ck)
    except Exception:
        pass
    return True


def _ac_headers(method, path, data=None):
    """组装应用中心请求头：只带会话 cookie（真机抓包应用中心不发 Authorization/authx）。"""
    headers = {"Accept": "application/json, text/plain, */*"}
    cookie = _session_cookie()
    if cookie:
        headers["Cookie"] = cookie
    return headers


def _ac_open(method, path, data, timeout):
    base = _ac.resolve_base()
    url = base + path
    headers = _ac_headers(method, path, data)
    body = None
    if method.upper() != "GET" and data is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    try:
        opener = _ac.tls_pin.pinned_opener()
    except Exception as exc:
        # 审计 2026-12-14：以前这里静默退回 _create_unverified_context()——
        # 证书校验模块一缺（打包漏文件、导入期异常），整个应用中心会话就
        # 在「不验证书」的状态下跑，而且没人知道。TLS 固定必须失败关闭。
        raise AppCenterError("应用中心证书校验模块不可用：%s" % exc,
                             kind="tls") from None
    if opener is None:
        raise AppCenterError("应用中心证书校验模块未就绪", kind="tls")
    req = urllib.request.Request(url, data=body, headers=headers,
                                 method=method.upper())
    with opener.open(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", "replace")
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except ValueError:
        return {"raw": raw[:200]}


def ac_request(method, path, data=None, timeout=20):
    """直连本机应用中心后端，返回解析后的 JSON；401/403 现场重登一次重试。"""
    if _ac is None:
        raise AppCenterError("文件后端缺少会话模块", kind="unavailable")
    try:
        return _ac_open(method, path, data, timeout)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403) and _relogin():
            return _ac_open(method, path, data, timeout)
        if exc.code in (401, 403):
            raise AppCenterError("应用中心登录态失效", kind="auth")
        raise AppCenterError("应用中心返回 HTTP %d" % exc.code,
                             kind="upstream", detail=exc.read()[:200])


def install_fpk(abs_path):
    """发起远程 fpk 安装。

    流程（与应用中心 Web UI / fnos-cli 同一条后端链路）：
      1. download/task（packageSourceType=file，path=本机路径）解析包
      2. 轮询 download/status 直到包就绪
      3. install/task 提交安装
    需要向导参数 / 许可确认 / 依赖变更的包，后端会拒绝并提示去应用中心 UI。
    返回 {"taskId": ..., "package": {...}}。
    """
    if not abs_path.endswith("." + FPK_EXT):
        raise AppCenterError("不是 fpk 安装包", kind="bad_package")
    try:
        st = os.stat(abs_path)
    except OSError:
        raise AppCenterError("包不存在或不可读", kind="bad_package")
    if not stat.S_ISREG(st.st_mode):
        raise AppCenterError("fpk 必须是普通文件", kind="bad_package")
    if st.st_size > MAX_FPK_BYTES:
        raise AppCenterError("包超过 10GB 限制", kind="bad_package")

    # 1) 远程包任务
    dl = ac_request("POST", "/app-center/v1/download/task", {
        "packageSourceType": "file",
        "path": abs_path,
    })
    if dl.get("result") == "fail" or dl.get("errno") not in (0, None):
        raise AppCenterError(dl.get("errmsg") or "解析安装包失败",
                             kind="upstream", detail=dl)
    download_task_id = dl.get("downloadTaskId") or (dl.get("data") or {}).get("downloadTaskId")
    if not download_task_id:
        raise AppCenterError("应用中心未返回下载任务", kind="upstream", detail=dl)

    # 2) 轮询包就绪（最多 60 秒）
    ready = False
    for _ in range(30):
        time.sleep(2)
        stt = ac_request(
            "GET",
            "/app-center/v1/download/status?downloadTaskId=%s"
            % urllib.parse.quote(str(download_task_id)))
        data = stt.get("data") or stt
        state = str(data.get("status") or data.get("state") or "")
        if state in ("success", "succ", "done", "ready", "installable", "2"):
            ready = True
            break
        if state in ("fail", "failed", "error"):
            raise AppCenterError("安装包解析失败", kind="upstream", detail=stt)
    if not ready:
        raise AppCenterError("安装包解析超时", kind="upstream")

    # 3) 向导 / 许可守卫：install/info 拿不到明细时不阻断，提交任务时后端会再校验。
    info_data = data
    info = ac_request(
        "GET",
        "/app-center/v1/install/info?downloadTaskId=%s"
        % urllib.parse.quote(str(download_task_id)))
    info_code = info.get("code")
    idata = info.get("data") or info
    if isinstance(idata, dict) and idata and info_code not in (10030,):
        info_data = idata
        if idata.get("hasWizard") or idata.get("wizardInfo"):
            raise AppCenterError("该包需要安装向导参数，请在应用中心安装",
                                 kind="needs_ui", detail=idata)
        if idata.get("hasLicense"):
            raise AppCenterError("该包需要许可确认，请在应用中心安装",
                                 kind="needs_ui", detail=idata)

    # 默认安装卷（应用中心系统配置里的 downloadAndInstallVolumeID）。
    volume_id = ""
    try:
        cfg = ac_request("GET", "/app-center/v1/sysconfig?language=zh-CN")
        cfg_data = cfg.get("data") or cfg
        volume_id = str(cfg_data.get("downloadAndInstallVolumeID")
                        or cfg_data.get("volumeID") or "")
    except AppCenterError:
        volume_id = ""

    # 请求体与 Web UI 手动安装完全一致（CDP 抓包核对）：
    # 顶层只要 appName/version/packageType；卷号必须放在 systemParameters 的
    # dataVolumeId 里，否则后端一律按 0 处理并报 "volume id is invalid"。
    vol_num = 1
    try:
        if volume_id and volume_id not in ("-1", "0"):
            vol_num = int(volume_id)
    except ValueError:
        vol_num = 1
    body = {
        "appName": data.get("appName") or "",
        "version": data.get("version") or "",
        "packageType": data.get("packageType") or "path",
        "systemParameters": {
            "agreedToProtocol": True,
            "installVolumeID": 0,
            "dataVolumeId": vol_num,
            "immediateStart": True,
            "apiScope": {},
        },
        "customParameters": [],
    }
    inst = ac_request("POST", "/app-center/v1/install/task", body)
    inst_code = inst.get("code", inst.get("errno"))
    if inst.get("result") == "fail" or inst_code not in (0, None):
        raise AppCenterError(inst.get("errmsg") or inst.get("msg") or "提交安装失败",
                             kind="upstream", detail=inst)
    task_id = inst.get("taskId") or (inst.get("data") or {}).get("taskId")
    if not task_id:
        raise AppCenterError("应用中心未返回安装任务", kind="upstream", detail=inst)
    return {"taskId": str(task_id), "package": info_data}


def install_status(task_id):
    """轮询安装任务状态。"""
    if not task_id:
        raise AppCenterError("缺少任务号", kind="bad_request")
    res = ac_request("POST", "/app-center/v1/common/task-status",
                     {"taskID": str(task_id)})
    data = res.get("data") or res
    return {
        "state": str(data.get("status") or data.get("state") or "running"),
        "message": data.get("errmsg") or data.get("message") or "",
        "raw": data,
    }


# ---------------------------------------------------------------- HTTP 服务

class Handler(BaseHTTPRequestHandler):
    server_version = "fnos-tv-files/1.0"
    # 入向 socket 超时（FNTV-09 2026-12-10）：BaseHTTPRequestHandler 默认
    # timeout=None，连接建上来却一直不发请求会永久占住一个线程。
    # 30 秒够传完一帧 4K 图的请求头，也不会让慢速连接长期挂着。
    timeout = 30

    def log_message(self, fmt, *args):
        pass

    # ---------- 基础 ----------
    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        # 返回的可能是任意共享盘文件；禁止浏览器猜类型（以前 .txt 里的 HTML
        # 会在 8768 这个源下被当页面执行）。
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    def _query(self):
        parsed = urllib.parse.urlparse(self.path)
        return parsed.path, urllib.parse.parse_qs(parsed.query)

    def _same_origin(self):
        origin = (self.headers.get("Origin") or "").strip()
        if not origin:
            referer = (self.headers.get("Referer") or "").strip()
            if not referer:
                return True
            parsed = urllib.parse.urlparse(referer)
            origin = "%s://%s" % (parsed.scheme, parsed.netloc)
        return origin in ("http://127.0.0.1:%d" % PORT,
                          "http://localhost:%d" % PORT)

    def _host_ok(self):
        """Host 必须是本机回环（FNTV-03 2026-12-10）。

        8768 只听 127.0.0.1，但「只听回环」挡不住在浏览器里跑的网页：
        恶意站点把域名解析到 127.0.0.1（DNS rebinding）就能同源读 /raw。
        这一层只认回环 Host，rebinding 发来的 Host 是攻击者域名，直接被拒。
        """
        host = (self.headers.get("Host") or "").strip().lower()
        return host in ("127.0.0.1:%d" % PORT, "localhost:%d" % PORT,
                        "127.0.0.1", "localhost")

    def _guard(self):
        """GET/POST 共用的入口校验：Host 回环 + 同源。"""
        if self._host_ok() and self._same_origin():
            return True
        self._json(403, {"ok": False, "error": "cross-origin"})
        return False

    # ---------- 路由 ----------
    def do_GET(self):
        path, q = self._query()
        try:
            # 审计 FNTV-03：以前只有 do_POST 查同源，/raw、/api/list、/api/stat
            # 全是裸的。GET 同样过一遍（无 Origin/Referer 的本机调用照旧放行，
            # 电视端 urllib 不带这两个头）。
            if not self._guard():
                return
            if path == "/api/list":
                return self._api_list(q)
            if path == "/api/partitions":
                return self._api_partitions()
            if path == "/api/config":
                return self._api_config()
            if path == "/api/stat":
                return self._api_stat(q)
            if path == "/api/install/status":
                return self._api_install_status(q)
            if path == "/raw":
                return self._raw(q)
            return self._static(path)
        except AppCenterError as exc:
            self._json(502 if exc.kind in ("upstream",) else 400,
                       {"ok": False, "error": exc.message,
                        "kind": exc.kind, "detail": exc.detail})
        except Exception:
            import traceback
            traceback.print_exc()
            self._json(500, {"ok": False, "error": "internal"})

    def do_POST(self):
        path, _q = self._query()
        try:
            if not self._guard():
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            if length < 0 or length > 1024 * 1024:
                return self._json(413, {"ok": False, "error": "body too large"})
            raw = self.rfile.read(length) if length else b"{}"
            try:
                body = json.loads(raw.decode("utf-8") or "{}")
            except ValueError:
                body = {}
            if path == "/api/install":
                return self._api_install(body)
            return self._json(404, {"ok": False, "error": "not found"})
        except AppCenterError as exc:
            self._json(502 if exc.kind in ("upstream",) else 400,
                       {"ok": False, "error": exc.message,
                        "kind": exc.kind, "detail": exc.detail})
        except Exception:
            import traceback
            traceback.print_exc()
            self._json(500, {"ok": False, "error": "internal"})

    # ---------- API ----------
    def _api_partitions(self):
        self._json(200, {"ok": True, "partitions": partitions()})

    def _partition_of(self, abs_path):
        """判断路径所属分区。

        先看最近挂载点：网盘 / 网络共享的挂载点哪怕就挂在个人目录里面
        （本机光鸭网盘挂在 /vol1/1000/光鸭云盘），也算「远程挂载」，否则
        进去以后面包屑会写成个人目录、返回键也会退到 /vol1/1000。主数据
        卷（/vol1 这种卷根）不算外接存储。
        """
        kind = _mount_partition(abs_path)
        if kind == "remote":
            return "remote", REMOTE_LABEL
        if kind == "external":
            return "external", EXTERNAL_LABEL
        pr = personal_root()
        if pr and (abs_path == pr or abs_path.startswith(pr + os.sep)):
            return "personal", PERSONAL_LABEL
        if _mount_kind(abs_path) == "remote":
            return "remote", REMOTE_LABEL
        return "external", EXTERNAL_LABEL

    def _api_list(self, q):
        part = (q.get("part") or [""])[0] or "personal"
        raw_path = (q.get("path") or [""])[0]
        rs = _remote_session()
        if rs and part == "external" and not raw_path:
            return self._json(200, {"ok": True, "path": "", "root": "",
                                    "parent": "", "label": EXTERNAL_LABEL,
                                    "part": "external",
                                    "entries": _remote_external_entries()})
        if rs and (_files_api.is_remote_path(raw_path)
                   or (part == "personal" and not raw_path)):
            return self._api_remote_list(raw_path, rs)
        if not raw_path:
            # 远程挂载 / 外接存储分区根视图：列挂载点，点进去才看文件。
            if part in ("remote", "external"):
                entries = _partition_mount_entries(part)
                label = REMOTE_LABEL if part == "remote" else EXTERNAL_LABEL
                return self._json(200, {"ok": True, "path": "", "root": "",
                                        "parent": "", "label": label,
                                        "part": part, "entries": entries})
            # 默认视图：对齐飞牛文件站，直接进入当前用户个人目录「我的文件」，
            # 而不是先列一层卷 / 用户目录聚合。找不到个人目录时回退共享根。
            pr = personal_root()
            if pr and _isdir_fast(pr):
                _parent, entries = list_dir(pr)
                return self._json(200, {"ok": True, "path": "", "root": pr,
                                        "parent": "", "label": PERSONAL_LABEL,
                                        "part": "personal", "entries": entries})
            entries = [_entry(r, os.path.basename(r), True, size=0, mtime=0)
                       for r in ROOTS]
            return self._json(200, {"ok": True, "path": "", "parent": "",
                                    "label": "共享目录", "part": "shared",
                                    "entries": entries})
        abs_path = safe_resolve(raw_path)
        if abs_path is None:
            return self._json(400, {"ok": False, "error": "路径不可访问"})
        if not _isdir_fast(abs_path):
            return self._json(400, {"ok": False, "error": "不是目录"})
        parent, entries = list_dir(abs_path)
        if entries is None:
            return self._json(403, {"ok": False, "error": "目录不可读"})
        pkey, plabel = self._partition_of(abs_path)
        pr = personal_root()
        # 挂载名给前端做面包屑：进了 DSH 之后第一级该显示「DSH」，
        # 而不是卷号目录 1000-0-3ff50ca0（真机看出来的）。
        mount_root = ""
        mount_name = ""
        if pkey in ("remote", "external"):
            mounts = _mount_entries()
            hit = _mount_of(abs_path, mounts)
            if hit:
                mount_root = hit[1]
                mount_name = _mount_label(hit[0], mount_root, mounts)
        self._json(200, {"ok": True, "path": abs_path, "parent": parent,
                         "root": pr or "", "label": plabel, "part": pkey,
                         "mountRoot": mount_root, "mountName": mount_name,
                         "entries": entries})

    def _api_remote_list(self, raw_path, rs):
        """TV 面板登录 NAS 文件服务后的目录列表（个人目录 + 外接存储）。"""
        root_rel = str(rs.get("root_rel") or "").strip("/")
        if not root_rel:
            return self._json(400, {"ok": False, "error": "文件管理器尚未登录"})
        allowed = _remote_allowed_roots(rs)
        vroot = _files_api.to_virtual_path(root_rel)
        matched = root_rel
        if raw_path:
            rel = _files_api.virtual_to_rel(raw_path, allowed)
            if not rel:
                return self._json(400, {"ok": False, "error": "路径不可访问"})
            for cand in allowed:
                if rel == cand or rel.startswith(cand + "/"):
                    matched = cand
                    break
        else:
            rel = root_rel
        try:
            entries = _files_api.list_remote(rel, roots=allowed)
        except Exception as exc:
            code = 401 if exc.__class__.__name__ == "AuthExpired" else 502
            return self._json(code, {"ok": False, "error": str(exc) or "无法读取目录"})
        if matched == root_rel:
            if rel == root_rel:
                path_out = ""
                parent_out = ""
            else:
                path_out = _files_api.to_virtual_path(rel)
                parent_rel = rel.rsplit("/", 1)[0]
                parent_out = "" if parent_rel == root_rel else _files_api.to_virtual_path(parent_rel)
            return self._json(200, {
                "ok": True, "path": path_out, "root": vroot,
                "parent": parent_out, "label": PERSONAL_LABEL,
                "part": "personal", "entries": entries,
            })
        mount_vroot = _files_api.to_virtual_path(matched)
        if rel == matched:
            path_out = mount_vroot
            parent_out = ""
        else:
            path_out = _files_api.to_virtual_path(rel)
            parent_rel = rel.rsplit("/", 1)[0]
            parent_out = (mount_vroot if parent_rel == matched
                          else _files_api.to_virtual_path(parent_rel))
        return self._json(200, {
            "ok": True, "path": path_out, "root": "",
            "parent": parent_out, "label": EXTERNAL_LABEL,
            "part": "external", "mountRoot": mount_vroot,
            "mountName": os.path.basename(matched), "entries": entries,
        })

    def _api_config(self):
        nas_url = ""
        if _ac is not None:
            try:
                nas_url = _ac.resolve_base()
            except Exception:
                nas_url = ""
        self._json(200, {"ok": True, "nasUrl": nas_url})

    def _api_stat(self, q):
        raw_path = (q.get("path") or [""])[0]
        rs = _remote_session()
        if rs and _files_api.is_remote_path(raw_path):
            root_rel = str(rs.get("root_rel") or "").strip("/")
            rel = _files_api.virtual_to_rel(raw_path, root_rel)
            if not rel or rel == root_rel:
                return self._json(400, {"ok": False, "error": "路径不可访问"})
            parent_rel, name = rel.rsplit("/", 1)
            try:
                entries = _files_api.list_remote(parent_rel)
            except Exception as exc:
                return self._json(502, {"ok": False, "error": str(exc)})
            hit = next((e for e in entries if e.get("name") == name), None)
            if hit is None:
                return self._json(404, {"ok": False, "error": "文件不存在"})
            return self._json(200, {"ok": True, "entry": hit})
        abs_path = safe_resolve(raw_path)
        if abs_path is None:
            return self._json(400, {"ok": False, "error": "路径不可访问"})
        is_dir = os.path.isdir(abs_path)
        self._json(200, {"ok": True, "entry": _entry(abs_path,
                                                      os.path.basename(abs_path),
                                                      is_dir)})

    def _api_install(self, body):
        raw_path = body.get("path") or ""
        abs_path = safe_resolve(raw_path)
        if abs_path is None:
            return self._json(400, {"ok": False, "error": "路径不可访问"})
        result = install_fpk(abs_path)
        self._json(200, {"ok": True, **result})

    def _api_install_status(self, q):
        task_id = (q.get("taskId") or [""])[0]
        self._json(200, {"ok": True, **install_status(task_id)})

    # ---------- 文件流 ----------
    def _raw(self, q):
        raw_path = (q.get("path") or [""])[0]
        if _files_api is not None and _files_api.is_remote_path(raw_path):
            return self._raw_remote(raw_path)
        abs_path = safe_resolve(raw_path)
        if abs_path is None:
            return self._json(400, {"ok": False, "error": "路径不可访问"})
        if not os.path.isfile(abs_path):
            return self._json(404, {"ok": False, "error": "文件不存在"})
        try:
            st = os.stat(abs_path)
        except OSError:
            return self._json(404, {"ok": False, "error": "文件不存在"})
        ext = ext_of(abs_path)
        ctype = mime_for(ext)
        size = st.st_size

        range_header = self.headers.get("Range")
        start, end = 0, size - 1
        partial = False
        if range_header and range_header.startswith("bytes="):
            rng = range_header[6:].split("-", 1)
            try:
                if rng[0]:
                    start = int(rng[0])
                if len(rng) > 1 and rng[1]:
                    end = int(rng[1])
                if start > end or start < 0 or end >= size:
                    self._send(416, b"", "text/plain",
                               {"Content-Range": "bytes */%d" % size})
                    return
                partial = True
            except ValueError:
                start, end, partial = 0, size - 1, False

        length = end - start + 1
        self.send_response(206 if partial else 200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        if partial:
            self.send_header("Content-Range",
                             "bytes %d-%d/%d" % (start, end, size))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            with open(abs_path, "rb") as fh:
                fh.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = fh.read(min(1024 * 256, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except OSError:
            pass

    def _raw_remote(self, raw_path):
        """远程个人文件的 Range 代理：向 NAS 换签名 URL 后流式转发。"""
        rs = _remote_session()
        if not rs:
            return self._json(401, {"ok": False, "error": "文件管理器尚未登录"})
        allowed = _remote_allowed_roots(rs)
        rel = _files_api.virtual_to_rel(raw_path, allowed)
        if not rel or rel in allowed:
            return self._json(400, {"ok": False, "error": "路径不可访问"})
        try:
            url = _files_api.remote_download_url(rel, roots=allowed)
        except Exception as exc:
            return self._json(502, {"ok": False, "error": str(exc) or "获取下载地址失败"})
        headers = {"User-Agent": "fnos-tv-files"}
        range_header = self.headers.get("Range")
        if range_header:
            headers["Range"] = range_header
        req = urllib.request.Request(url, headers=headers)
        try:
            resp = urllib.request.urlopen(req, timeout=30)
        except urllib.error.HTTPError as exc:
            if exc.code == 416:
                cr = exc.headers.get("Content-Range") if exc.headers else None
                return self._send(416, b"", "text/plain",
                                  {"Content-Range": cr} if cr else None)
            code = 404 if exc.code in (404, 410) else 502
            return self._json(code, {"ok": False, "error": "文件读取失败"})
        except Exception as exc:
            return self._json(502, {"ok": False, "error": "文件读取失败：%s" % exc})
        try:
            with resp:
                code = getattr(resp, "status", 200)
                ctype = resp.headers.get("Content-Type") or mime_for(ext_of(rel))
                length = resp.headers.get("Content-Length")
                crange = resp.headers.get("Content-Range")
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                if length:
                    self.send_header("Content-Length", length)
                else:
                    self.close_connection = True
                self.send_header("Accept-Ranges", "bytes")
                if crange:
                    self.send_header("Content-Range", crange)
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                while True:
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            pass

    # ---------- 静态 ----------
    def _static(self, path):
        if path in ("", "/"):
            path = "/index.html"
        if path == "/css/typography.css":
            return self._send(200, C_TYPO.css_variables().encode("utf-8"),
                              "text/css; charset=utf-8", {"Cache-Control": "no-cache"})
        safe = posixpath.normpath(path).lstrip("/")
        if safe.startswith(".."):
            return self._json(403, {"ok": False, "error": "forbidden"})
        full = os.path.join(STATIC_DIR, safe)
        if not os.path.isfile(full):
            return self._json(404, {"ok": False, "error": "not found"})
        ctype = "application/octet-stream"
        if full.endswith(".html"):
            ctype = "text/html; charset=utf-8"
        elif full.endswith(".js"):
            ctype = "application/javascript; charset=utf-8"
        elif full.endswith(".css"):
            ctype = "text/css; charset=utf-8"
        elif full.endswith(".svg"):
            ctype = "image/svg+xml"
        elif full.endswith(".png"):
            ctype = "image/png"
        elif full.endswith(".jpg") or full.endswith(".jpeg"):
            ctype = "image/jpeg"
        with open(full, "rb") as f:
            self._send(200, f.read(), ctype)


class FilesServer(ThreadingHTTPServer):
    request_queue_size = 128


def _warm_mount_sizes():
    """后台预热远程挂载的容量：statvfs 走网络，首次可能要几秒。"""
    try:
        _partition_mount_entries("remote")
        _partition_mount_entries("external")
    except Exception as exc:          # 预热失败不影响服务
        print("[files] warm sizes failed: %r" % (exc,), flush=True)


def main():
    FilesServer.allow_reuse_address = True
    httpd = FilesServer((HOST, PORT), Handler)
    print("fnos TV files server on http://%s:%d" % (HOST, PORT), flush=True)
    threading.Thread(target=_warm_mount_sizes, daemon=True).start()
    httpd.serve_forever()


if __name__ == "__main__":
    main()
