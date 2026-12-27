# coding: utf-8
"""按「显示器接在哪张卡」选 mpv 的解码 GPU。

产品规则：显示器连接在哪一张显卡上，就只用那一张卡解码和渲染，不跨卡
借另一张 GPU。显示器 GPU 解不了当前编码时宁可软解，也不换卡。

这里也从根源上解决「换设备/换 CPU 就复发」的两类 GPU 栈问题：

- 随包 vendor 不再放构建机的 libgbm / libdrm / libva（见
  tools/prepare_vendor.py 的 HOST_GPU_LIBS）。GL 栈由目标机 fnOS 的 Mesa
  提供，VAAPI 栈由目标机 fnOS mediasrv 的 libva + libva-drm + dri 驱动
  配套提供；运行时在私有目录里组装并探测真实 vaInitialize 成功后才启用。
- mpv 链接的 libva-x11 / libva-wayland 由本项目的小垫片提供（不依赖任何
  libva 内部 ABI），垫片用 libva-drm 的 vaGetDisplayDRM 在所选 render node
  上建 VADisplay。因此 fnOS 升级 libva 版本、换 Intel/AMD 显卡或 CPU 都
  不会再出现「旧 libva-x11 配新 libva 段错误」或「构建机 2.25 配目标机
  驱动 1.17/1.25/1.26 失败」的情况。
"""
import os
import re
import subprocess
import sys
import tempfile

DRM_ROOT = "/sys/class/drm"
_PCI_VENDOR = {"0x8086": "intel", "0x1002": "amd", "0x10de": "nvidia"}

# fnOS 自带的成套 VAAPI 栈（mediasrv 里 libva/libva-drm 与 dri 同包），
# 其次才是宿主系统 libva。路径只作为候选，按目标机实际存在情况选择。
MEDIASRV_LIB = "/usr/trim/lib/mediasrv/lib"
MEDIASRV_DRI = os.path.join(MEDIASRV_LIB, "dri")
SYSTEM_LIB = "/usr/lib/x86_64-linux-gnu"
SYSTEM_DRI = os.path.join(SYSTEM_LIB, "dri")
_VA_DRIVER_NAMES = {
    "intel": ("iHD", "i965"),
    "amd": ("radeonsi", "r600"),
}

# 在独立短子进程里验证组合：打开所选 render node → vaGetDisplayDRM →
# vaInitialize。任何一段错配（libva 太旧、驱动入口点不匹配、无权限）都
# 只让这个子进程失败，主服务按候选顺序换下一套，不会把进程带崩。
_VA_PROBE_CODE = r"""
import ctypes, os, sys
node = os.environ.get("FNOS_TV_VA_DRM_NODE", "")
try:
    fd = os.open(node, os.O_RDWR)
except OSError:
    sys.exit(11)
try:
    va = ctypes.CDLL("libva.so.2", mode=ctypes.RTLD_GLOBAL)
    drm = ctypes.CDLL("libva-drm.so.2", mode=ctypes.RTLD_GLOBAL)
    drm.vaGetDisplayDRM.argtypes = [ctypes.c_int]
    drm.vaGetDisplayDRM.restype = ctypes.c_void_p
    va.vaInitialize.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int),
                                ctypes.POINTER(ctypes.c_int)]
    va.vaInitialize.restype = ctypes.c_int
    va.vaTerminate.argtypes = [ctypes.c_void_p]
    va.vaTerminate.restype = ctypes.c_int
    dpy = drm.vaGetDisplayDRM(fd)
    if not dpy:
        sys.exit(12)
    major, minor = ctypes.c_int(), ctypes.c_int()
    rc = va.vaInitialize(ctypes.c_void_p(dpy), ctypes.byref(major), ctypes.byref(minor))
    if rc == 0:
        va.vaTerminate(ctypes.c_void_p(dpy))
    sys.exit(0 if rc == 0 else 13)
finally:
    os.close(fd)
"""

_STACK_CACHE = {}


def _read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def _gpus():
    """按 DRM card 枚举：PCI、厂商、driver、render 节点、接了哪些显示器。"""
    gpus = []
    try:
        cards = sorted(n for n in os.listdir(DRM_ROOT)
                       if re.fullmatch(r"card[0-9]+", n))
    except OSError:
        return gpus
    for card in cards:
        cdir = os.path.join(DRM_ROOT, card)
        dev = os.path.realpath(os.path.join(cdir, "device"))
        vendor = _PCI_VENDOR.get(_read(os.path.join(dev, "vendor")).lower(), "")
        driver = os.path.basename(os.path.realpath(os.path.join(dev, "driver")))
        connected, connectors = [], []
        try:
            for ent in sorted(os.listdir(cdir)):
                if not re.fullmatch(r"card[0-9]+-.*", ent):
                    continue
                status = _read(os.path.join(cdir, ent, "status"))
                if not status:
                    continue
                port = ent.split("-", 1)[1]
                connectors.append({"name": port, "status": status})
                if status == "connected":
                    connected.append(port)
        except OSError:
            pass
        render = ""
        try:
            for rn in sorted(n for n in os.listdir(DRM_ROOT)
                             if re.fullmatch(r"renderD[0-9]+", n)):
                if os.path.realpath(os.path.join(DRM_ROOT, rn, "device")) == dev:
                    render = "/dev/dri/" + rn
                    break
        except OSError:
            pass
        gpus.append({
            "card": card, "pci": os.path.basename(dev), "vendor": vendor,
            "driver": driver, "boot_vga": _read(os.path.join(dev, "boot_vga")) == "1",
            "connected": connected, "connectors": connectors, "render": render,
        })
    return gpus


def display_gpu():
    """接显示器的卡优先；都没接时退 boot_vga，再退第一张。"""
    gpus = _gpus()
    if not gpus:
        return {}
    pool = [g for g in gpus if g["connected"]] or gpus
    pool.sort(key=lambda g: (bool(g["boot_vga"]), len(g["connected"]), g["card"]),
              reverse=True)
    return pool[0]


def display_env():
    """让 Mesa/Chromium/mpv 的 GL 也选「接显示器的那张卡」。

    `DRI_PRIME` 用 PCI 地址而不是 0/1 编号：编号会随内核枚举顺序变，
    PCI 地址在多卡机器上是稳定的。只有一张卡时不设，避免无意义的环境变量。
    """
    gpus = _gpus()
    gpu = display_gpu()
    if len(gpus) < 2 or not gpu or not gpu.get("pci"):
        return {}
    pci = gpu["pci"].replace(":", "_").replace(".", "_")
    return {"DRI_PRIME": "pci-" + pci}


def _runtime_base():
    for key in ("FNOS_TV_RUNTIME", "XDG_RUNTIME_DIR"):
        val = (os.environ.get(key) or "").strip()
        if val:
            return val
    return tempfile.gettempdir()


def _link_force(target, link_path):
    os.makedirs(os.path.dirname(link_path), exist_ok=True)
    tmp = "%s.tmp.%d" % (link_path, os.getpid())
    try:
        if os.path.lexists(tmp):
            os.unlink(tmp)
        os.symlink(target, tmp)
        os.replace(tmp, link_path)
        return True
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return False


def _materialize_va_stack(lib_label, libs, driver_name, driver_path):
    """在应用可写的 runtime 下建只含选定 VAAPI 库/驱动的私有目录。"""
    drv_src = ("mediasrv" if driver_path.startswith(MEDIASRV_DRI)
               else "system")
    root = os.path.join(_runtime_base(), "va-stack",
                        "%s-%s-%s" % (lib_label, drv_src, driver_name))
    libdir = os.path.join(root, "lib")
    dridir = os.path.join(root, "dri")
    try:
        os.makedirs(libdir, exist_ok=True)
        os.makedirs(dridir, exist_ok=True)
    except OSError:
        return None
    if not (_link_force(libs[0], os.path.join(libdir, "libva.so.2"))
            and _link_force(libs[1], os.path.join(libdir, "libva-drm.so.2"))
            and _link_force(driver_path,
                            os.path.join(dridir, driver_name + "_drv_video.so"))):
        return None
    return libdir, dridir


def _probe_va_stack(libdir, dridir, driver_name, node):
    """子进程验证这套 libva+driver 能在指定 render node 初始化。"""
    env = dict(os.environ)
    old_ld = env.get("LD_LIBRARY_PATH") or ""
    env["LD_LIBRARY_PATH"] = libdir + ((":" + old_ld) if old_ld else "")
    env["LIBVA_DRIVERS_PATH"] = dridir
    env["LIBVA_DRIVER_NAME"] = driver_name
    env["FNOS_TV_VA_DRM_NODE"] = node
    try:
        proc = subprocess.run(
            [sys.executable or "/usr/bin/python3", "-c", _VA_PROBE_CODE],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=5)
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _va_lib_candidates():
    out = []
    med = (os.path.join(MEDIASRV_LIB, "libva.so.2"),
           os.path.join(MEDIASRV_LIB, "libva-drm.so.2"))
    if all(os.path.exists(p) for p in med):
        out.append(("mediasrv", med))
    syslib = (os.path.join(SYSTEM_LIB, "libva.so.2"),
              os.path.join(SYSTEM_LIB, "libva-drm.so.2"))
    if all(os.path.exists(p) for p in syslib):
        out.append(("system", syslib))
    return out


def _va_driver_candidates(gpu):
    names = _VA_DRIVER_NAMES.get(gpu.get("vendor") or "", ())
    out, seen = [], set()
    for dri in (MEDIASRV_DRI, SYSTEM_DRI):
        for name in names:
            path = os.path.join(dri, name + "_drv_video.so")
            if os.path.isfile(path) and path not in seen:
                seen.add(path)
                out.append((name, path))
    return out


def _select_va_stack(gpu):
    """返回 (libdir, dridir, driver_name)；探测不到的候选不会启用。"""
    node = gpu.get("render") or ""
    if not node:
        return None
    key = (node, gpu.get("vendor") or "", gpu.get("driver") or "")
    if key in _STACK_CACHE:
        return _STACK_CACHE[key]
    chosen = None
    for label, libs in _va_lib_candidates():
        for driver_name, driver_path in _va_driver_candidates(gpu):
            dirs = _materialize_va_stack(label, libs, driver_name, driver_path)
            if not dirs:
                continue
            if _probe_va_stack(dirs[0], dirs[1], driver_name, node):
                chosen = (dirs[0], dirs[1], driver_name)
                break
        if chosen:
            break
    _STACK_CACHE[key] = chosen
    return chosen


def _va_env(gpu):
    node = (gpu or {}).get("render") or ""
    if not node:
        return None, {}
    chosen = _select_va_stack(gpu)
    if not chosen:
        return None, {"FNOS_TV_VA_DRM_NODE": node}
    libdir, dridir, driver_name = chosen
    old_parts = [p for p in (os.environ.get("LD_LIBRARY_PATH") or "").split(":")
                 if p and p != libdir]
    ld = ":".join([libdir] + old_parts)
    return chosen, {
        "LD_LIBRARY_PATH": ld,
        "FNOS_TV_VA_DRM_NODE": node,
        "LIBVA_DRIVER_NAME": driver_name,
        "LIBVA_DRIVERS_PATH": dridir,
    }


def intel_decoder():
    """兼容旧调用：只有显示器就是 Intel 且 VAAPI 实测可用才返回零拷贝。"""
    gpu = display_gpu()
    if not gpu or gpu.get("vendor") != "intel" or not gpu.get("render"):
        return None
    cfg = _decoder_config(gpu, "、".join(gpu.get("connected") or []) or "未知接口")
    if cfg.get("hwdec") != "vaapi":
        return None
    return cfg


def present_args():
    """呈现参数：单卡 Xorg 下必须开 XPresent + 垂直同步，否则高速移动会撕裂。

    1.9.81 为绕开多卡 XPresent 每次 swap 阻塞 1 秒，曾全局关掉呈现同步；
    现在 Xorg 已只启用显示卡，XPresent 是正常路径，必须重新打开。
    """
    import subprocess as _sp
    try:
        out = _sp.run(["xrandr", "--listproviders"],
                      capture_output=True, text=True, timeout=3,
                      env=dict(os.environ)).stdout
        if out.count("Provider ") == 1:
            return ["--x11-present=yes", "--opengl-swapinterval=1"]
    except Exception:
        pass
    return ["--x11-present=no", "--opengl-swapinterval=0"]


def _decoder_config(gpu, ports):
    vendor = gpu.get("vendor") or ""
    software = (not gpu.get("render")) or vendor not in ("intel", "amd", "nvidia")
    common = {"device": gpu.get("render") or "", "pci": gpu.get("pci"),
              "vendor": vendor, "software": software}
    if vendor in ("intel", "amd"):
        chosen, env = _va_env(gpu)
        if chosen:
            kind = "Intel VAAPI 硬解" if vendor == "intel" else "AMD VAAPI 硬解"
            return dict(common, hwdec="vaapi", env=env,
                        label="%s 显示输出（%s，%s）"
                              % (gpu.get("card"), ports, kind))
        # 这套机器确实没有可用 VAAPI 栈（例如 NVIDIA 或权限不足）：仍然用
        # 显示卡，但不硬塞 vaapi 造成段错误；mpv 按 auto-safe 自行处理。
        return dict(common, hwdec="auto-safe", env=env,
                    label="%s 显示输出（%s，%s，VAAPI 不可用）"
                          % (gpu.get("card"), ports, vendor))
    return dict(common, hwdec="auto-safe", env={},
                label="%s 显示输出（%s，%s）"
                      % (gpu.get("card"), ports, vendor or "unknown"))


def select_decoder():
    """mpv 解码配置：严格使用显示器所在 GPU，不跨卡。

    Intel/AMD 显示器先用 _select_va_stack 在目标机实际组装并验证一套
    libva + libva-drm + 驱动，成功才启用 vaapi 零拷贝；构建机不再固定
    某一版 libva/libva-x11，换设备、换 CPU/GPU、升级 fnOS 后都由目标机
    自己的成套栈重新探测。显示器卡不支持当前编码时 mpv 软解，这是预期。
    """
    gpu = display_gpu()
    if not gpu or not gpu.get("render"):
        return {"hwdec": "auto-safe", "device": "", "env": {},
                "software": True,
                "label": "默认 VAAPI（未找到显示 GPU）"}
    ports = "、".join(gpu.get("connected") or []) or "未知接口"
    return _decoder_config(gpu, ports)
