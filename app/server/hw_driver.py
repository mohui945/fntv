#!/usr/bin/env python3
# coding: utf-8
"""视频 / 音频驱动体检、安装、备份与回滚。

为什么单独成模块，而不是塞进 panel.py：

1. **加载驱动必须放在子进程里**。VAAPI 驱动是第三方 .so，把对方的代码映射进
   本进程之后，libva 内部一旦 abort / 驱动自己段错误，整个进程就没了。面板
   被一份坏驱动带走，用户就永远打不开面板去修它——这是最坏的死锁。所以凡是
   「真的加载驱动」的动作（dlopen、vaInitialize）都放到子进程，父进程只读它
   输出的 JSON。
2. panel.py 已经 4800 行，这块逻辑需要能独立测。本模块不 import panel，
   可单独 `python3 hw_driver.py detect` 跑一遍看结果。

判据只用一条，且是**运行时真值**：

    vaInitialize() 返回 0

这正是播放器打开硬解走的同一条路径（va_openDriver → dlsym
"__vaDriverInit_<libva版本>"）。文件在不在、dpkg 状态是不是 installed、包版本
对不对，全都不算数——真机上飞牛用自己的 mediasrv 覆盖过系统驱动，dpkg -l 干净、
文件反而更大（36MB vs 14MB），mpv 却静默全软解。

关于「备份上一个正常驱动」的取舍：

- 只有**当前确实健康**才打 ok 备份；不健康时另存一份 broken 存档，仅供排障，
  绝不参与回滚（从坏的地方退回更坏的地方没有意义）。
- 回滚顺序是「先退备份、退不动再装官方包」。备份是本地的，断网也能退；
  官方包要联网走 apt，放在后面才不至于因为网络问题把用户卡死。
"""

import ctypes
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

APP = "fnos-desktop"

# 驱动 .so 的搜索目录。x86_64 多架构路径是主流，/usr/lib/dri 是老布局。
DRI_DIRS = ("/usr/lib/x86_64-linux-gnu/dri", "/usr/lib/dri")
VA_DRIVER_RE = re.compile(r"^[A-Za-z0-9_]+_drv_video\.so$")
# 先试 render 节点（不需要 DRM master，权限也松），老内核没有再退回 card 节点。
RENDER_NODES = ("/dev/dri/renderD128", "/dev/dri/renderD129",
                "/dev/dri/card1", "/dev/dri/card0")

# 视频驱动包：按 GPU 厂商选。Intel 是本次真机的场景（Apollo Lake / J3455）。
VIDEO_PKGS = {
    "intel": "intel-media-va-driver",
    "amd": "mesa-va-drivers",
    "nvidia": "nvidia-vaapi-driver",
}
# Intel 老平台（Gen8 以前）走 i965，iHD 不支持；留着做兜底提示。
INTEL_LEGACY_PKG = "i965-va-driver"
# 只有这些厂商的 GPU 才可能提供 VAAPI。虚拟机 bochs/qxl/virtio 等没有
# VAAPI 驱动，继续拿 card0 去试只会让 libva 扫到 i965 并误报「驱动不兼容」。
VAAPI_VENDORS = ("intel", "amd", "nvidia")
VIRTUAL_GPU_LABELS = {
    "bochs-drm": "虚拟机显卡（bochs）",
    "qxl": "虚拟机显卡（qxl）",
    "virtio_gpu": "虚拟机显卡（virtio-gpu）",
    "vmwgfx": "虚拟机显卡（vmwgfx）",
}

# 音频侧没有「可替换的驱动文件」这回事：snd_hda_intel / snd_usb_audio 都是内核
# 内置模块，apt 碰不到它们。能装、也会被系统升级动到的只有用户态的 UCM 配置和
# 固件，所以音频的「安装驱动」= 补齐这两个包 + 必要时重新 modprobe。
AUDIO_PKGS = ("alsa-ucm-conf", "alsa-utils")
AUDIO_FIRMWARE_PKG = "firmware-sof-signed"

# 保留几份 ok 备份。一份 iHD 约 14MB，三份 40MB 出头，够覆盖「升级前 / 上次修好」
# 两个时间点，又不会把应用数据目录撑爆。
KEEP_GOOD = 3

# 探测结果缓存秒数。面板前端每 5 秒拉一次，而探测要起子进程 + dpkg -V（约 1 秒），
# 不缓存的话等于让 NAS 一直跑 dpkg。
CACHE_TTL = 15

_log = lambda _msg: None          # noqa: E731 —— 由 configure() 换成真正的日志函数


def _package_mode():
    return (os.environ.get("FNOS_TV_PACKAGE_MODE") or "").strip() == "1"


def _vendor_dir():
    vendor = (os.environ.get("FNOS_TV_VENDOR") or "").strip()
    if vendor and os.path.isdir(vendor):
        return vendor
    cand = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "vendor")
    return cand if os.path.isdir(cand) else ""


def _vendor_tool(name):
    vendor = _vendor_dir()
    if not vendor:
        return ""
    path = os.path.join(vendor, "bin", name)
    return path if os.path.isfile(path) and os.access(path, os.X_OK) else ""


def _default_var_dir():
    """应用数据目录：沿用面板那套 TRIM_* 约定，但必须确认目录属于本应用。"""
    val = (os.environ.get("TRIM_PKGVAR") or "").strip()
    if val and os.path.basename(val.rstrip("/")) == APP:
        return val
    return "/var/apps/%s/var" % APP


VAR_DIR = _default_var_dir()
_CACHE = {"ts": 0.0, "data": None}


_VA_ENV_PROVIDER = None


def configure(var_dir=None, log=None, va_env=None):
    """面板在 import 之后调用一次，把数据目录、日志与 VAAPI 环境注进来。"""
    global VAR_DIR, _log, _VA_ENV_PROVIDER
    if var_dir:
        VAR_DIR = var_dir
    if log is not None:
        _log = log
    if va_env is not None:
        _VA_ENV_PROVIDER = va_env


# ------------------------------------------------------------------ 小工具

def _run(cmd, timeout=60, env=None):
    """跑命令，合并 stderr 返回。绝不抛异常——探测类代码必须总能给出答案。"""
    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              timeout=timeout, env=env, stdin=subprocess.DEVNULL)
        return proc.returncode, proc.stdout.decode("utf-8", "replace")
    except FileNotFoundError:
        return 127, "未找到命令：%s" % cmd[0]
    except subprocess.TimeoutExpired:
        return 124, "命令超时（%ss）：%s" % (timeout, " ".join(cmd))
    except OSError as exc:
        return 126, "命令执行失败：%s" % exc


def _md5(path):
    h = hashlib.md5()
    try:
        with open(path, "rb") as fh:
            for blk in iter(lambda: fh.read(1 << 20), b""):
                h.update(blk)
    except OSError:
        return ""
    return h.hexdigest()


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _atomic_json(path, obj, mode=0o644):
    tmp = path + ".tmp"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=2)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def _pkg_version(pkg):
    rc, out = _run(["dpkg-query", "-W", "-f=${Version}", pkg], timeout=20)
    return out.strip() if rc == 0 else ""


def _pkg_installed(pkg):
    rc, out = _run(["dpkg-query", "-W", "-f=${db:Status-Status}", pkg], timeout=20)
    return rc == 0 and out.strip() == "installed"


def _pkg_tampered(pkg):
    """`dpkg -V`：包内文件被第三方改过时返回被改动的行。

    这是识别「系统升级 / 别家服务覆盖了驱动」的关键判据。真机上飞牛用一份
    36MB 的 iHD 驱动替换了系统包的文件，`dpkg -l` 一切正常（版本没变），
    只有 dpkg -V 会报 `??5??????  /usr/lib/x86_64-linux-gnu/dri/iHD_drv_video.so`。
    """
    rc, out = _run(["dpkg", "-V", pkg], timeout=180)
    if rc != 0:
        return []
    changed = []
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        # dpkg -V 会把「打不开 $HOME/.dpkg.cfg」这类警告混进 stdout/stderr，
        # 只有真正带 9 位校验标记（?/字母/数字）的行才是文件被改过。
        if line.startswith("dpkg:") or not re.match(r"^[A-Za-z?0-9]{6,12}\s+/\S+", line):
            continue
        changed.append(line)
    return changed


def _pkg_driver_files(pkg):
    """某个包登记的 *_drv_video.so 真实文件（跳过符号链接）。"""
    rc, out = _run(["dpkg", "-L", pkg], timeout=60)
    if rc != 0:
        return []
    paths = []
    for line in out.splitlines():
        line = line.strip()
        if not line.startswith("/") or not VA_DRIVER_RE.match(os.path.basename(line)):
            continue
        # 符号链接（d3d12_drv_video.so -> libgallium-*.so）不算：它背后是上百 MB
        # 的 mesa 大库，跟着备份没有意义。
        if os.path.islink(line) or not os.path.isfile(line):
            continue
        paths.append(line)
    return paths


def _entrypoints(path):
    """扫驱动导出的 `__vaDriverInit_<major>_<minor>` 符号（= dlsym 的等价物）。

    不用 nm/readelf：fnOS 这种精简系统上这两个工具不一定存在（真机上
    `readelf: command not found`，nm 也没有），ctypes 加载后 hasattr 反而更贴近
    libva 的实际行为。
    """
    try:
        lib = ctypes.CDLL(path)
    except OSError:
        return []
    eps = []
    for major in range(0, 3):
        for minor in range(0, 31):
            if hasattr(lib, "__vaDriverInit_%d_%d" % (major, minor)):
                eps.append("%d_%d" % (major, minor))
    return eps


def _compatible(entrypoints, va_version):
    """这些入口点能不能被这套 libva 用上；版本号读不出来时返回 None（不下结论）。

    libva 加载驱动时按自己的版本拼符号名 `__vaDriverInit_<major>_<minor>`，
    找不到就把 minor 递减到 0，再退到上一个 major。所以只有「入口点不高于
    libva 版本」才可能被找到。驱动比 libva 新的时候所有符号全落空——这正是
    飞牛私有驱动（1_25）在系统 libva（1.17）上必然失败的机制，不是玄学。
    """
    try:
        want_major, want_minor = [int(x) for x in str(va_version).split(".")[:2]]
    except (TypeError, ValueError):
        return None
    for ep in entrypoints or []:
        try:
            maj, minor = [int(x) for x in ep.split("_")]
        except (AttributeError, ValueError):
            continue
        if maj < want_major or (maj == want_major and minor <= want_minor):
            return True
    return False


DRM_ROOT = "/sys/class/drm"
_PCI_VENDOR_KIND = {"0x8086": "intel", "0x1002": "amd", "0x10de": "nvidia"}


def _read_text(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def _pci_key(pci):
    """`0000:02:00.0` 与 lspci 的 `02:00.0` 对齐。"""
    parts = (pci or "").split(":")
    return ":".join(parts[-2:]) if len(parts) >= 2 else (pci or "")


def _gpu_name_map():
    """lspci 的 PCI 地址 → 显示控制器名称。没有 lspci 时返回空表。"""
    rc, out = _run(["lspci", "-nn"], timeout=20)
    if rc != 0:
        return {}
    names = {}
    for line in out.splitlines():
        low = line.lower()
        if not any(k in low for k in ("vga compatible controller", "3d controller",
                                      "display controller")):
            continue
        m = re.match(r"([0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-9a-fA-F])\s+.*?:\s+(.*)$", line)
        if m:
            names[m.group(1)] = m.group(2).strip()
    return names


def _gpu_short_name(name, kind):
    """把 lspci 的长名称压成「AMD Oland」「Intel HD Graphics 500」。"""
    s = (name or "").strip()
    s = re.sub(r"\[[^\]]*\]", "", s).strip()   # 去掉 [AMD/ATI]、[1002:6611]、[Radeon ...]
    s = re.sub(r"\s+", " ", s)
    s = re.sub(r"\s*\(rev [0-9a-fA-F]+\)$", "", s, flags=re.I)  # lspci 的 (rev 0b)
    s = re.sub(r"^(Advanced Micro Devices, Inc\.|Intel Corporation|NVIDIA Corporation)\s*",
               "", s, flags=re.I).strip()
    label = {"amd": "AMD", "intel": "Intel", "nvidia": "NVIDIA"}.get(kind, "")
    if label and s and not s.lower().startswith(label.lower()):
        s = label + " " + s
    return s or (label or "未知显卡")


def _drm_gpus():
    """枚举所有 DRM 显卡，带「哪张卡接着显示器」的运行时事实。

    这台真机的坑：主板核显是 Intel，显示器却插在 AMD 独显上。以前
    `_gpu_vendor()` 只看 lspci 第一行，永远判成 Intel，于是给核显装
    intel-media-va-driver；实际 VAAPI 打开的是 AMD 的 r600，面板却显示
    「Intel 核显」。硬件解码/显示输出要以 `/sys/class/drm` 的 connected
    连接器为准，而不是 lspci 枚举顺序。
    """
    gpus = []
    names = _gpu_name_map()
    try:
        cards = sorted(n for n in os.listdir(DRM_ROOT)
                       if re.fullmatch(r"card[0-9]+", n))
    except OSError:
        return gpus
    for card in cards:
        card_dir = os.path.join(DRM_ROOT, card)
        dev_path = os.path.realpath(os.path.join(card_dir, "device"))
        pci = os.path.basename(dev_path)
        pci_key = _pci_key(pci)
        vendor_id = _read_text(os.path.join(dev_path, "vendor")).lower()
        kind = _PCI_VENDOR_KIND.get(vendor_id, "")
        if not kind:
            low = names.get(pci_key, "").lower()
            if "intel" in low:
                kind = "intel"
            elif "amd" in low or "ati" in low:
                kind = "amd"
            elif "nvidia" in low:
                kind = "nvidia"
        connectors, connected = [], []
        try:
            for ent in sorted(os.listdir(card_dir)):
                if not re.fullmatch(r"card[0-9]+-.*", ent):
                    continue
                status = _read_text(os.path.join(card_dir, ent, "status"))
                if not status:
                    continue
                connectors.append({"name": ent.split("-", 1)[1], "status": status})
                if status == "connected":
                    connected.append(ent.split("-", 1)[1])
        except OSError:
            pass
        render = ""
        try:
            for rn in sorted(n for n in os.listdir(DRM_ROOT)
                             if re.fullmatch(r"renderD[0-9]+", n)):
                if os.path.realpath(os.path.join(DRM_ROOT, rn, "device")) == dev_path:
                    render = "/dev/dri/" + rn
                    break
        except OSError:
            pass
        driver = os.path.basename(os.path.realpath(os.path.join(dev_path, "driver")))
        label = _gpu_short_name(names.get(pci_key, ""), kind)
        if not kind and driver in VIRTUAL_GPU_LABELS:
            label = VIRTUAL_GPU_LABELS[driver]
        gpus.append({
            "card": card,
            "pci": pci,
            "vendor": kind or "unknown",
            "name": names.get(pci_key, "") or label or (card + " 显示控制器"),
            "label": label,
            "driver": driver,
            "boot_vga": _read_text(os.path.join(dev_path, "boot_vga")) == "1",
            "connectors": connectors,
            "connected": connected,
            "render": render,
            "is_active": False,
        })
    return gpus


def _active_gpu(gpus):
    """接显示器的 GPU 优先；都没接时退 boot_vga，再退第一张。

    多屏接在不同卡上时，优先 boot_vga（BIOS 主显示），再按 connected 数量。
    """
    if not gpus:
        return {}
    connected = [g for g in gpus if g.get("connected")]
    pool = connected or gpus
    pool = sorted(pool, key=lambda g: (bool(g.get("boot_vga")),
                                      len(g.get("connected") or []), g.get("card", "")),
                  reverse=True)
    return pool[0]


def _gpu_vendor(pci=""):
    """判厂商：优先用「接显示器的 GPU」的 PCI 地址，而不是 lspci 第一行。"""
    if pci:
        vid = _read_text("/sys/bus/pci/devices/%s/vendor" % pci).lower()
        if vid in _PCI_VENDOR_KIND:
            return _PCI_VENDOR_KIND[vid]
        for g in _drm_gpus():
            if g.get("pci") == pci:
                return g.get("vendor") or ""
    rc, out = _run(["lspci"], timeout=20)
    if rc != 0:
        return ""
    for line in out.splitlines():
        low = line.lower()
        if not any(k in low for k in ("vga compatible controller", "3d controller",
                                      "display controller")):
            continue
        if "intel" in low:
            return "intel"
        if "amd" in low or "ati" in low or "advanced micro devices" in low:
            return "amd"
        if "nvidia" in low:
            return "nvidia"
    return ""


# ------------------------------------------------------- 子进程：真的打开一次驱动

def _va_open(node):
    """在当前进程里走一遍 libva 打开驱动的完整流程。

    必须是 libva-drm 的 vaGetDisplayDRM：`vainfo` 不能用来判断这件事——它自己
    带 RUNPATH 指向 /usr/trim/lib/mediasrv/lib，测出来会脱离播放器实际环境。
    播放器现在由 vaapi_gpu 运行时组装目标机 mediasrv 的 libva + 驱动；
    video_probe() 会把同一套 env 传给本探测子进程，判据保持和播放器一致。
    """
    try:
        va = ctypes.CDLL("libva.so.2", mode=ctypes.RTLD_GLOBAL)
        va_drm = ctypes.CDLL("libva-drm.so.2")
    except OSError as exc:
        return {"rc": None, "error": "libva 运行库缺失：%s" % exc}
    va.vaInitialize.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int),
                                ctypes.POINTER(ctypes.c_int)]
    va.vaInitialize.restype = ctypes.c_int
    va.vaErrorStr.argtypes = [ctypes.c_int]
    va.vaErrorStr.restype = ctypes.c_char_p
    va.vaQueryVendorString.argtypes = [ctypes.c_void_p]
    va.vaQueryVendorString.restype = ctypes.c_char_p
    va.vaTerminate.argtypes = [ctypes.c_void_p]
    va.vaTerminate.restype = ctypes.c_int
    va_drm.vaGetDisplayDRM.argtypes = [ctypes.c_int]
    va_drm.vaGetDisplayDRM.restype = ctypes.c_void_p

    try:
        fd = os.open(node, os.O_RDWR)
    except OSError as exc:
        return {"rc": None, "error": "%s 打不开：%s" % (node, exc)}
    try:
        dpy = va_drm.vaGetDisplayDRM(fd)
        if not dpy:
            return {"rc": None, "error": "vaGetDisplayDRM 返回空（%s 不是 DRM 设备？）" % node}
        major, minor = ctypes.c_int(), ctypes.c_int()
        rc = va.vaInitialize(ctypes.c_void_p(dpy), ctypes.byref(major), ctypes.byref(minor))
        if rc != 0:
            msg = va.vaErrorStr(rc) or b""
            return {"rc": rc,
                    "error": "vaInitialize 失败 rc=%d %s" % (rc, msg.decode("utf-8", "replace"))}
        vendor = va.vaQueryVendorString(ctypes.c_void_p(dpy)) or b""
        info = {"rc": 0, "error": "",
                "va": "%d.%d" % (major.value, minor.value),
                "vendor": vendor.decode("utf-8", "replace")}
        va.vaTerminate(ctypes.c_void_p(dpy))
        return info
    finally:
        os.close(fd)


def _va_candidate_nodes():
    """探测顺序：接显示器的卡 → 其他支持的 GPU；只试 VAAPI 厂商的节点。

    以前会无条件把静态 RENDER_NODES 里的 card0/card1 兜进去，虚拟机
    bochs 显卡没有 renderD 节点时，libva 就会拿 card0 试 i965 并报
    「驱动与系统 libva 不兼容」，把「纯软件显卡」误诊成驱动坏了。
    现在只对 intel/amd/nvidia 的 DRM 卡取 renderD（老内核可退回 cardN）；
    sysfs 完全读不到显卡列表时才保留静态兜底。
    """
    gpus = _drm_gpus()
    active = _active_gpu(gpus)
    ordered = []
    if active:
        ordered.append(active)
    ordered.extend(g for g in gpus if g is not active)
    nodes = []
    for g in ordered:
        if g.get("vendor") not in VAAPI_VENDORS:
            continue
        render = g.get("render") or ""
        if render:
            if render not in nodes:
                nodes.append(render)
            continue
        if g.get("card"):
            cand = "/dev/dri/" + str(g["card"])
            if cand not in nodes and os.path.exists(cand):
                nodes.append(cand)
    if not gpus:
        # sysfs 不可读（测试/极老内核）时按老逻辑探测现有节点
        for n in RENDER_NODES:
            if n not in nodes and os.path.exists(n):
                nodes.append(n)
        try:
            for n in sorted(x for x in os.listdir(DRM_ROOT)
                            if re.fullmatch(r"renderD[0-9]+", x)):
                p = "/dev/dri/" + n
                if p not in nodes:
                    nodes.append(p)
        except OSError:
            pass
    return nodes


def _capture_va(node):
    """打开一次 VAAPI，并把 libva 的诊断日志一起带回来。"""
    logfh = tempfile.TemporaryFile()
    saved = os.dup(2)
    try:
        os.dup2(logfh.fileno(), 2)
        try:
            info = _va_open(node)
        finally:
            os.dup2(saved, 2)
            os.close(saved)
    finally:
        logfh.seek(0)
        log = logfh.read().decode("utf-8", "replace")[-4000:]
        logfh.close()
    return info, log


def _probe_va_child():
    """子进程入口：逐张显卡试 VAAPI，输出一段 JSON。

    以前只试第一块 `/dev/dri/renderD128`，多显卡机器上可能正好是没接
    显示器的核显，或者核显驱动坏了而独显是好的。现在按「接显示器的卡优先」
    逐块试，任何一块能打开就采用；全都失败时把每块卡的报错都带回去，
    面板才能说清楚是哪张卡、哪个节点失败。
    """
    out = {"ok": False, "rc": None, "va": "", "vendor": "", "driver": "",
           "error": "", "log": "", "render": "", "entrypoints": {},
           "node": "", "tried": [], "software_only": False}

    nodes = _va_candidate_nodes()
    if not nodes:
        gpus = _drm_gpus()
        active = _active_gpu(gpus)
        if active and active.get("vendor") not in VAAPI_VENDORS:
            out["software_only"] = True
            out["error"] = ("当前显示设备是%s，不支持 VAAPI 硬件解码，"
                            "将使用软件解码" % (active.get("label") or "未知显卡"))
        else:
            out["error"] = "系统里没有可用的 DRM 渲染设备，无法硬件解码"
        return out

    first_failure = None
    for node in nodes:
        info, log = _capture_va(node)
        row = {"node": node, "rc": info.get("rc"), "ok": bool(info.get("rc") == 0),
               "error": info.get("error", ""), "vendor": info.get("vendor", "")}
        out["tried"].append(row)
        if info.get("rc") == 0:
            out.update({k: info.get(k) for k in ("rc", "error", "vendor")})
            out["va"] = info.get("va", "") or ""
            out["render"] = node
            out["node"] = node
            out["ok"] = True
            out["log"] = log
            break
        if first_failure is None:
            first_failure = (node, info, log)

    if not out["ok"]:
        node, info, log = first_failure
        out["render"] = node
        out["node"] = node
        out.update({k: info.get(k) for k in ("rc", "error", "vendor")})
        out["va"] = info.get("va", "") or ""
        out["log"] = log

    # 从日志里抠出「实际打开了哪个 .so」和「libva 自己的版本」。
    m = re.search(r"Trying to open (\S+_drv_video\.so)", out["log"])
    if m:
        out["driver"] = m.group(1)
    if not out["va"]:
        m = re.search(r"VA-API version:?\s*([\d.]+)", out["log"])
        if m:
            out["va"] = m.group(1)

    # 每个候选驱动的入口点也扫出来，供面板解释「为什么没打开」。
    for d in DRI_DIRS:
        try:
            names = sorted(os.listdir(d))
        except OSError:
            continue
        for name in names:
            if not VA_DRIVER_RE.match(name):
                continue
            path = os.path.join(d, name)
            if os.path.islink(path) or not os.path.isfile(path):
                continue
            out["entrypoints"][path] = _entrypoints(path)
    drv = out.get("driver") or ""
    if drv and drv not in out["entrypoints"] and os.path.isfile(drv):
        out["entrypoints"][drv] = _entrypoints(drv)
    return out


# ------------------------------------------------------------------ 视频驱动

def _libva_key_lines(log, limit=5):
    """从 libva 的诊断里挑出「不是 info 那类」的关键行。

    libva 一成功就刷一堆 "libva info:"，真正有用的只有 error/not found 这些，
    面板只展示这几行，用户就不用去翻整个日志文件。
    """
    return [ln.strip() for ln in (log or "").splitlines()
            if re.search(r"error|not found|cannot|failed|no function", ln, re.I)][:limit]


def _explain_va_failure(video):
    """把 libva 的诊断翻成人话，返回 (一句话原因, 关键日志行)。

    关键是别自己编原因。libva 已经把话说得很清楚：
        iHD_drv_video.so has no function __vaDriverInit_1_0
    它说的是「我从 __vaDriverInit_1_17 一路退到 1_0，一个都没找到」。如果面板
    只回一句「VAAPI 初始化失败」，用户就只能靠猜——所以这里连同原文一起带上。
    """
    log = video.get("log") or ""
    va = video.get("va") or "?"
    key = video.get("key_lines") or _libva_key_lines(log)

    m = re.search(r"(\S+?) has no function (__vaDriverInit_\S+)", log)
    if m:
        path = m.group(1)
        name = os.path.basename(path)
        have = []
        for row in video.get("entrypoints") or []:
            # 先按完整路径认人，再退回文件名：/usr/lib 和 /tmp 下可能各有一份
            # 同名驱动，入口点完全不同，只按名字找会说错原因。
            if row.get("path") == path or row.get("name") == name:
                have = row.get("entrypoints") or []
                if row.get("path") == path:
                    break
        have_txt = "、".join("__vaDriverInit_" + e for e in have) or "（未扫到入口点）"
        return ("驱动 %s 只导出了 %s，而系统 libva %s 只会按「不高于自己版本」的方式"
                "查找入口点，一个都对不上，加载必然失败——播放器于是静默回落软解"
                % (name, have_txt, va)), key

    if re.search(r"Permission denied", log, re.I):
        return "打开 DRM 设备被拒绝（权限不足）", key

    if not key:
        return (video.get("sub_error") or "VAAPI 初始化失败，libva 没有给出具体原因"), key
    return (video.get("sub_error") or "VAAPI 初始化失败"), key


def _gpu_brief(gpu):
    """面板里一行能读完的 GPU 描述：名字 + 连接器状态。"""
    if not gpu:
        return ""
    name = (gpu.get("label") or gpu.get("name") or gpu.get("card") or "未知显卡").strip()
    if len(name) > 58:
        name = name[:57] + "…"
    ports = gpu.get("connected") or []
    state = ("%s 已连接" % "、".join(ports)) if ports else "未接显示器"
    return "%s（%s）" % (name, state)


def video_probe():
    """视频（VAAPI）驱动实况。返回 dict，面板直接渲染。"""
    res = {"ok": False, "reason": "", "render": "", "va": "", "vendor": "",
           "driver": "", "entrypoints": [], "pkgs": {}, "tampered": {},
           "vendor_kind": "", "pkg": "", "missing_pkgs": [], "log": "",
           "key_lines": [], "gpus": [], "active_gpu": {}, "working_gpu": {},
           "software_only": False}

    cmd = [sys.executable or "python3", os.path.abspath(__file__), "probe-va"]
    # 与播放器使用同一套目标机 VAAPI 栈：环境由面板通过 configure(va_env=...)
    # 显式注入（旧模块不再新增对 vaapi_gpu 的导入边），缺省沿用当前环境。
    probe_env = dict(os.environ)
    if _VA_ENV_PROVIDER is not None:
        try:
            probe_env.update(_VA_ENV_PROVIDER() or {})
        except Exception:
            pass
    rc, raw = _run(cmd, timeout=60, env=probe_env)
    child = None
    for line in reversed((raw or "").splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                child = json.loads(line)
                break
            except ValueError:
                continue
    if child is None:
        # 子进程连 JSON 都没吐出来：多半是 dlopen 驱动时把进程带崩了。
        res["reason"] = ("驱动探测子进程异常退出（rc=%s）：%s"
                         % (rc, (raw or "").strip()[-400:] or "无输出"))
        res["ok"] = False
        child = {}

    res["ok"] = bool(child.get("ok"))
    res["render"] = child.get("render", "")
    res["va"] = child.get("va", "")
    res["vendor"] = child.get("vendor", "")
    res["driver"] = child.get("driver", "")
    res["log"] = child.get("log", "")
    res["sub_error"] = child.get("error", "")
    res["software_only"] = bool(child.get("software_only"))
    # 无论最后走哪条解释分支，libva 的报错原文都带上——面板要展示它。
    res["key_lines"] = _libva_key_lines(res["log"])

    # 多显卡：以「接显示器的卡」为主动显示，以「实际打开 VAAPI 的卡」为
    # 工作卡。两者可以不同（显示器卡驱动坏了，另一张卡仍然能硬解），
    # 面板必须分别说清楚，不能拿 lspci 第一行糊弄。
    gpus = _drm_gpus()
    active = _active_gpu(gpus)
    working = {}
    for g in gpus:
        if g.get("render") == (child.get("node") or res.get("render")):
            working = g
            break
    if active:
        active["is_active"] = True
    res["gpus"] = gpus
    res["active_gpu"] = active
    res["working_gpu"] = working

    target = (working if res["ok"] and working else active)
    kind = (target or {}).get("vendor") or _gpu_vendor()
    res["vendor_kind"] = kind or "unknown"
    res["pkg"] = VIDEO_PKGS.get(kind, "")

    eps = child.get("entrypoints") or {}
    rows = []
    for path, entrypoints in eps.items():
        name = os.path.basename(path)
        try:
            size = os.path.getsize(path)
        except OSError:
            size = 0
        rows.append({"name": name, "path": path, "size": size,
                     "md5": _md5(path), "entrypoints": entrypoints,
                     "compatible": _compatible(entrypoints, res["va"]),
                     "used": path == res["driver"]})
    rows.sort(key=lambda r: (not r["used"], r["name"]))
    res["entrypoints"] = rows

    pkgs_to_show = [res["pkg"], "libva2"]
    if kind == "intel":
        # i965 只对 Intel 老平台有意义；AMD 机器上列出来只会误导。
        pkgs_to_show.insert(1, INTEL_LEGACY_PKG)
    for pkg in pkgs_to_show:
        if not pkg:
            continue
        ver = _pkg_version(pkg)
        if ver:
            res["pkgs"][pkg] = ver
    res["tampered"] = {p: _pkg_tampered(p) for p in (res["pkg"],) if p}

    # 「缺包」只在厂商明确、且包确实不在时才算——不要在没有 GPU 的机器上
    # 也报「驱动缺失」，那会让用户白装一堆东西。
    if res["pkg"] and not _pkg_installed(res["pkg"]) and kind:
        res["missing_pkgs"] = [res["pkg"]]

    if res["ok"]:
        brief = _gpu_brief(working or active)
        drv = os.path.basename(res["driver"] or "") or (res["vendor"] or "未知驱动")
        res["reason"] = "硬件解码可用：%s，驱动 %s（VA-API %s）" % (
            brief or "未知显卡", drv, res["va"] or "?")
    elif res["reason"]:
        pass                                   # 子进程崩溃的原因已经写好了
    elif res["software_only"]:
        res["reason"] = res["sub_error"] or "当前显示设备不支持 VAAPI，将使用软件解码"
    elif not res["render"]:
        res["reason"] = res["sub_error"] or "没有可用的 DRM 渲染设备"
    elif res["missing_pkgs"]:
        res["reason"] = "VAAPI 驱动包未安装：%s" % "、".join(res["missing_pkgs"])
    elif res["tampered"].get(res["pkg"]):
        res["reason"] = ("驱动文件被第三方替换（dpkg -V 报 %s），与系统 libva %s 对不上"
                         % ("、".join(sorted({os.path.basename(x.split()[-1])
                                              for x in res["tampered"][res["pkg"]]})),
                            res["va"] or "?"))
    else:
        res["reason"], res["key_lines"] = _explain_va_failure(res)
    return res


# ------------------------------------------------------------------ 音频驱动

def audio_probe():
    """音频驱动实况。

    和视频不同，这里没有「可替换的 .so」：声卡驱动是内核模块（snd_hda_intel /
    snd_usb_audio），apt 动不到。所以检测落在三件事上：内核认没认出声卡、
    有没有能播放的设备节点、用户态的 UCM/工具齐不齐。
    """
    res = {"ok": False, "reason": "", "cards": [], "modules": [],
           "playback": 0, "capture": 0, "nodes": 0,
           "pkgs": {}, "missing_pkgs": []}

    try:
        with open("/proc/asound/cards", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                # 形如： 2 [PCH            ]: HDA-Intel - HDA Intel PCH
                m = re.match(r"\s*(\d+)\s+\[([^\]]*)\]:\s*(\S+)\s*-\s*(.*)", line)
                if m:
                    res["cards"].append({"id": int(m.group(1)),
                                         "name": m.group(2).strip(),
                                         "driver": m.group(3),
                                         "desc": m.group(4).strip()})
    except OSError:
        pass

    try:
        with open("/proc/asound/modules", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) >= 2:
                    res["modules"].append(parts[1])
    except OSError:
        pass

    try:
        nodes = os.listdir("/dev/snd")
    except OSError:
        nodes = []
    res["nodes"] = len(nodes)
    for name in nodes:
        if re.match(r"^pcmC\d+D\d+p$", name):
            res["playback"] += 1
        elif re.match(r"^pcmC\d+D\d+c$", name):
            res["capture"] += 1

    if _package_mode():
        # 包用户模式不依赖宿主 dpkg：aplay/amixer 等工具随 app/vendor 打包，
        # 系统没装 alsa-utils 不影响桌面音量/播放；只有随包工具也缺了才算坏。
        bundled = []
        for tool in ("aplay", "amixer"):
            if _vendor_tool(tool):
                bundled.append(tool)
        if len(bundled) == 2:
            res["pkgs"]["alsa-utils"] = "随包"
        else:
            res["missing_pkgs"].append("alsa-utils")
        # UCM 配置/固件只影响部分 Intel SOF/HDMI 平台，缺失不判硬失败。
        res["pkgs"].setdefault("alsa-ucm-conf", "系统/可选")
        res["pkgs"].setdefault(AUDIO_FIRMWARE_PKG, "系统/可选")
    else:
        for pkg in AUDIO_PKGS + (AUDIO_FIRMWARE_PKG,):
            ver = _pkg_version(pkg)
            if ver:
                res["pkgs"][pkg] = ver
            else:
                res["missing_pkgs"].append(pkg)

    # alsa-utils 是关键包：缺了它 aplay/amixer 都不在，桌面上的音量控制、
    # 应用里的音频探测全废。固件包缺失只在 SOF 平台（新 Intel）才致命，
    # 所以不算硬失败，只提示。
    hard_missing = [p for p in res["missing_pkgs"] if p in AUDIO_PKGS]
    res["ok"] = bool(res["cards"]) and res["playback"] > 0 and not hard_missing
    if res["ok"]:
        res["reason"] = "声卡正常：%s，%d 路播放设备" % (
            "、".join(c["desc"] or c["name"] for c in res["cards"]), res["playback"])
    elif hard_missing:
        res["reason"] = "音频用户态组件缺失：%s" % "、".join(hard_missing)
    elif not res["cards"]:
        res["reason"] = "内核没有识别到任何声卡（/proc/asound/cards 为空）"
    elif res["playback"] == 0:
        res["reason"] = "声卡已识别，但没有播放设备节点（只有录音设备？）"
    return res


# ------------------------------------------------------------------ 备份 / 回滚

def backup_dir():
    return os.path.join(VAR_DIR, "driver-backup")


def list_backups():
    """所有备份，新的在前。id 就是目录名，时间戳保证可排序。"""
    root = backup_dir()
    try:
        names = sorted(os.listdir(root), reverse=True)
    except OSError:
        return []
    out = []
    for name in names:
        path = os.path.join(root, name)
        if not os.path.isdir(path):
            continue
        meta = _read_json(os.path.join(path, "meta.json")) or {}
        meta["id"] = name
        meta["path"] = path
        files = meta.get("files") or []
        meta["files_ok"] = bool(files) and all(
            os.path.isfile(os.path.join(path, f.get("name", ""))) for f in files)
        out.append(meta)
    # 目录名带序号（…-ok、…-ok-2），单纯按名字倒序会把 -ok-2 排在 -ok-10 前面，
    # 所以按时间戳排序、同名同秒再用 id 兜底。
    out.sort(key=lambda b: (b.get("ts") or 0, b.get("id") or ""), reverse=True)
    return out


def _prune(keep_good=KEEP_GOOD):
    """只裁剪 ok 备份（新的留下），broken 存档各留 1 份够排障了。"""
    good = [b for b in list_backups() if b.get("tag") == "ok"]
    broken = [b for b in list_backups() if b.get("tag") != "ok"]
    for b in good[keep_good:]:
        shutil.rmtree(b["path"], ignore_errors=True)
    for b in broken[1:]:
        shutil.rmtree(b["path"], ignore_errors=True)


def snapshot(video, tag="ok"):
    """把当前这套视频驱动存一份，返回备份 id（失败返回 ""）。

    tag=ok 才参与回滚。tag=broken 只是「动手前先把现场留证」，它本身是坏的，
    退回去毫无意义——这一点必须写死在代码里，不能靠调用方自觉。
    """
    files = []
    seen = set()
    candidates = []
    if video.get("driver"):
        candidates.append(video["driver"])
    for pkg in (video.get("pkg"), INTEL_LEGACY_PKG):
        if pkg:
            candidates.extend(_pkg_driver_files(pkg))
    for path in candidates:
        if path in seen or os.path.islink(path) or not os.path.isfile(path):
            continue
        seen.add(path)
        try:
            size = os.path.getsize(path)
        except OSError:
            continue
        if size > 96 * 1024 * 1024:            # 不是驱动就是别的东西，别搬
            continue
        files.append({"name": os.path.basename(path), "path": path,
                      "size": size, "md5": _md5(path),
                      "entrypoints": _entrypoints(path)})
    if not files:
        _log("[驱动] 没有可备份的驱动文件，跳过快照")
        return ""

    stamp = time.strftime("%Y%m%d-%H%M%S")
    base = "%s-%s" % (stamp, tag)
    bid = base
    # 时间戳只到秒。同一秒里连做两次备份（比如「修好之后再建基线」）会撞 id，
    # 后来的把前一份直接盖掉——内容还不同的时候，等于悄悄丢了一份备份。
    # 加序号才是唯一 id。
    seq = 1
    while os.path.exists(os.path.join(backup_dir(), bid)):
        seq += 1
        bid = "%s-%d" % (base, seq)
    path = os.path.join(backup_dir(), bid)
    try:
        os.makedirs(path, exist_ok=True)
        for item in files:
            shutil.copy2(item["path"], os.path.join(path, item["name"]))
    except OSError as exc:
        _log("[驱动] 备份失败：%s" % exc)
        shutil.rmtree(path, ignore_errors=True)
        return ""
    _atomic_json(os.path.join(path, "meta.json"), {
        "id": bid, "ts": int(time.time()), "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "tag": tag, "va": video.get("va", ""), "vendor": video.get("vendor", ""),
        "driver": video.get("driver", ""), "healthy": bool(video.get("ok")),
        "pkgs": video.get("pkgs") or {}, "files": files,
    })
    _prune()
    _log("[驱动] 已备份当前驱动（%s）：%s" % (tag, bid))
    return bid


def ensure_baseline(video):
    """状态健康、但还没有任何 ok 备份时，补一份。

    这样「第一次装上就是好的」会自动形成基线，以后系统升级把驱动覆盖掉，
    用户点回滚就有东西可退——不需要他先手动点一次备份。
    """
    if not video.get("ok"):
        return ""
    for b in list_backups():
        if b.get("tag") == "ok" and b.get("files_ok"):
            return ""
    return snapshot(video, tag="ok")


def _restore_files(backup):
    """把备份里的驱动写回原位。先写 .new 再 rename，避免半截文件。"""
    meta = _read_json(os.path.join(backup["path"], "meta.json")) or {}
    restored = []
    for item in meta.get("files") or []:
        src = os.path.join(backup["path"], item["name"])
        dst = item.get("path") or os.path.join(DRI_DIRS[0], item["name"])
        if not os.path.isfile(src):
            _log("[驱动] 备份缺少文件：%s" % src)
            return []
        tmp = dst + ".fnos-restore"
        try:
            shutil.copy2(src, tmp)
            os.chmod(tmp, 0o644)
            os.replace(tmp, dst)
        except OSError as exc:
            _log("[驱动] 写回 %s 失败：%s" % (dst, exc))
            try:
                os.unlink(tmp)
            except OSError:
                pass
            return []
        restored.append(dst)
    return restored


def rollback(backup_id=None):
    """把驱动退回上一份「确认健康」的备份。返回 (ok, 说明)。"""
    backups = [b for b in list_backups()
               if b.get("tag") == "ok" and b.get("files_ok")]
    if not backups:
        return False, "没有可用的健康备份，无法回滚"
    target = None
    if backup_id:
        for b in backups:
            if b["id"] == backup_id:
                target = b
                break
        if target is None:
            return False, "指定的备份不存在或不可用：%s" % backup_id
    else:
        target = backups[0]

    _log("[驱动] 开始回滚到备份 %s（%s）" % (target["id"], target.get("time", "")))
    restored = _restore_files(target)
    if not restored:
        return False, "回滚失败：备份文件写入出错（详见面板日志）"

    video = video_probe()
    if video["ok"]:
        _log("[驱动] 回滚成功，硬解已恢复：%s" % video["reason"])
        return True, "已回滚到 %s 的备份（%s），硬解已恢复" % (
            target.get("time", target["id"]), video["reason"])
    msg = "已写回备份文件，但复检仍未通过：%s" % video.get("reason", "")
    _log("[驱动] 回滚后复检失败：%s" % video.get("reason", ""))
    return False, msg


# -------------------------------------------------- 安装 / 修复（视频 + 音频）

def _apt_reinstall(pkg):
    _log("[驱动] 重装软件包：%s" % pkg)
    rc, out = _run(["apt-get", "install", "-y", "--reinstall",
                    "-o", "Dpkg::Options::=--force-confnew", pkg], timeout=1800)
    if rc != 0:
        tail = "\n".join((out or "").strip().splitlines()[-6:])
        _log("[驱动] 重装 %s 失败(rc=%s)：%s" % (pkg, rc, tail))
        return False, tail
    return True, ""


def _apt_install(pkg):
    _log("[驱动] 安装软件包：%s" % pkg)
    rc, out = _run(["apt-get", "install", "-y",
                    "-o", "Dpkg::Options::=--force-confold", pkg], timeout=1800)
    if rc != 0:
        tail = "\n".join((out or "").strip().splitlines()[-6:])
        _log("[驱动] 安装 %s 失败(rc=%s)：%s" % (pkg, rc, tail))
        return False, tail
    return True, ""


def install_video(video=None):
    """检测 → 备份 → 先试本地回滚 → 再重装官方包 → 复检 → 失败自动退回。

    顺序是刻意的：本地备份不依赖网络、不依赖 apt 源，绝大多数「系统升级把
    驱动覆盖了」都能在这一步解决；只有备份也救不回来（比如 libva 一起升级了，
    老驱动入口点更对不上）才去联网重装官方包。
    """
    video = video or video_probe()
    if video["ok"]:
        made = ensure_baseline(video)
        return True, ("视频驱动本来就正常（%s）" % video["reason"]
                      + ("，已建立备份基线" if made else ""))

    # 动手之前先留现场。注意这里只会打 broken：能走到这行说明当前状态已经不健康，
    # 把坏驱动标成 ok 会让回滚退回到一个同样坏的状态。
    snapshot(video, tag="broken")

    # ① 先试本地备份：不依赖网络，也不依赖 apt 源，绝大多数「升级覆盖」都能
    #    在这一步直接解决。
    good = [b for b in list_backups() if b.get("tag") == "ok" and b.get("files_ok")]
    tried_backup = ""
    if good:
        tried_backup = good[0]["id"]
        ok, msg = rollback(tried_backup)
        if ok:
            return True, "已用本地备份修复视频驱动：" + msg
        _log("[驱动] 本地备份回滚未成功（%s），改走重装官方包" % msg)

    # ② 重装官方包
    if _package_mode():
        # 包用户没有 root、也不允许 apt 改宿主系统；硬解运行库随包提供，
        # 驱动检测不通过应先升级应用包而不是重装系统包。
        return False, "随包硬件解码运行库不可用：%s（包用户模式不会修改系统驱动，请升级应用）" % (
            video.get("reason") or "VAAPI 初始化失败")
    pkg = video.get("pkg") or ""
    if not pkg:
        return False, "没识别出显卡厂商，不知道该装哪个 VAAPI 驱动包（%s）" % (
            video.get("vendor_kind") or "unknown")
    ok, err = (_apt_reinstall(pkg) if _pkg_installed(pkg) else _apt_install(pkg))
    if not ok:
        return False, "安装 %s 失败：%s" % (pkg, err)

    after = video_probe()
    if after["ok"]:
        ensure_baseline(after)
        _log("[驱动] 视频驱动修复成功：%s" % after["reason"])
        return True, "视频驱动已修好：" + after["reason"]

    # ③ 装完还是不行：已经试过本地备份了，这里只能如实报失败，不再假装能退。
    tail = ""
    if tried_backup:
        tail = "（本地备份 %s 也试过，同样没通过复检）" % tried_backup
    return False, "重装 %s 后仍未通过复检：%s%s" % (pkg, after.get("reason", ""), tail)


def install_audio(audio=None):
    """补齐音频用户态组件；内核没认出声卡时重新 modprobe 一次。

    绝不在有声卡、有播放设备的机器上乱重载模块：那会把用户正在听的音频打断，
    而且 TV 盒子往往正在播片。
    """
    audio = audio or audio_probe()
    missing = [p for p in (audio.get("missing_pkgs") or []) if p in AUDIO_PKGS]
    if missing and _package_mode():
        return False, "随包音频组件缺失：%s（包用户模式不会修改宿主软件包，请升级应用）" % (
            "、".join(missing))
    if missing:
        ok, err = _apt_install(" ".join(missing))
        if not ok:
            return False, "安装音频组件失败（%s）：%s" % ("、".join(missing), err)
    # 固件包单独装，失败不算致命
    if AUDIO_FIRMWARE_PKG in (audio.get("missing_pkgs") or []):
        _apt_install(AUDIO_FIRMWARE_PKG)

    if not audio.get("cards"):
        _log("[驱动] 内核未识别声卡，尝试重新加载 snd_hda_intel")
        for mod in ("snd_hda_intel", "snd_usb_audio"):
            _run(["modprobe", mod], timeout=60)
        time.sleep(1)
        audio = audio_probe()

    if audio["ok"]:
        return True, "音频驱动正常：" + audio["reason"]
    return False, "音频驱动仍异常：" + (audio.get("reason") or "未知原因")


def repair(video=None, audio=None):
    """面板「检测并安装」按钮的完整动作。返回 (ok, 说明, 明细)。"""
    video = video or video_probe()
    audio = audio or audio_probe()
    details = []
    ok_v, msg_v = install_video(video)
    details.append(("视频", ok_v, msg_v))
    ok_a, msg_a = install_audio(audio)
    details.append(("音频", ok_a, msg_a))
    _CACHE["ts"] = 0.0                       # 动作改过状态，缓存必须作废
    ok = ok_v and ok_a
    summary = "；".join(m for _, _, m in details)
    return ok, summary, details


def detect(force=False):
    """一次体检：视频 + 音频 + 可用备份。带短缓存，面板轮询不会打爆系统。"""
    now = time.time()
    if not force and _CACHE["data"] and now - _CACHE["ts"] < CACHE_TTL:
        data = dict(_CACHE["data"])
        data["cached"] = True
        return data
    video = video_probe()
    audio = audio_probe()
    video["backups"] = [{"id": b["id"], "time": b.get("time", ""),
                         "tag": b.get("tag", ""), "healthy": b.get("healthy"),
                         "files_ok": b.get("files_ok")}
                        for b in list_backups()]
    data = {"ok": bool(video.get("ok")) and bool(audio.get("ok")),
            "video": video, "audio": audio,
            "ts": int(now), "cached": False}
    _CACHE["ts"], _CACHE["data"] = now, data
    return data


def invalidate_cache():
    _CACHE["ts"] = 0.0


def cached():
    """上次体检结果（可能为 None）。给面板的 /api/status 用——那个接口每 2 秒
    被轮询一次，绝不能在里面真跑一遍检测。"""
    return _CACHE["data"]


# ------------------------------------------------------------------ CLI

def main(argv):
    action = argv[1] if len(argv) > 1 else "detect"
    if action == "probe-va":
        # 子进程模式：只输出一行 JSON，父进程解析。
        sys.stdout.write(json.dumps(_probe_va_child(), ensure_ascii=False) + "\n")
        sys.stdout.flush()
        return 0
    if action == "detect":
        data = detect(force=True)
        sys.stdout.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        return 0 if data["ok"] else 1
    if action == "install":
        ok, msg, details = repair()
        for name, ok_i, msg_i in details:
            print("%s：%s %s" % (name, "OK" if ok_i else "失败", msg_i))
        return 0 if ok else 1
    if action == "rollback":
        ok, msg = rollback(argv[2] if len(argv) > 2 else None)
        print(msg)
        return 0 if ok else 1
    if action == "backup":
        bid = snapshot(video_probe(), tag="ok")
        print("备份 id：%s" % bid if bid else "备份失败")
        return 0 if bid else 1
    print("用法：hw_driver.py {probe-va|detect|install|rollback [id]|backup}")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
