# coding: utf-8
"""按「显示器接在哪张卡」选 mpv 的解码 GPU。

产品规则：显示器连接在哪一张显卡上，就只用那一张卡解码和渲染，不跨卡
借另一张 GPU。显示器 GPU 解不了当前编码时宁可软解，也不换卡。

实现上从 `/sys/class/drm/card*/card-*/status` 找到 connected 的卡，映射到
同一 PCI 的 `/dev/dri/renderD*`，把设备号显式传给 mpv。Xorg 已按显示卡
单卡启动时，Intel iHD 的 X11 VA display 可用，直接 `vaapi` 零拷贝，不再
走 `vaapi-copy` 把每帧拷回内存。
"""
import os
import re

DRM_ROOT = "/sys/class/drm"
_PCI_VENDOR = {"0x8086": "intel", "0x1002": "amd", "0x10de": "nvidia"}
IHD_DRIVER = "/usr/lib/x86_64-linux-gnu/dri/iHD_drv_video.so"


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


def intel_decoder():
    """兼容旧调用：只有显示器就是 Intel 时才返回 Intel 零拷贝。"""
    gpu = display_gpu()
    if not gpu or gpu.get("vendor") != "intel" or not gpu.get("render"):
        return None
    if not os.path.isfile(IHD_DRIVER):
        return None
    return {"hwdec": "vaapi-copy", "device": gpu["render"],
            "env": {"LIBVA_DRIVER_NAME": "iHD"},
            "label": "Intel 核显（VAAPI 硬解 copy）", "pci": gpu["pci"]}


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


def select_decoder():
    """mpv 解码配置：严格使用显示器所在 GPU，不跨卡。

    - AMD 显示器：`vaapi`/auto-safe 零拷贝；
    - Intel 显示器：iHD 在 X11 下走零拷贝 vaapi 会段错误，使用 `vaapi-copy`；
      有 iHD 驱动就显式 `LIBVA_DRIVER_NAME=iHD`，没有就交给 auto-safe；
    - 其它厂商：auto-safe + 该卡 render 节点。
    显示器卡不支持当前编码时，mpv 会软解；这是预期行为，不再偷换另一张卡。
    """
    gpu = display_gpu()
    if not gpu or not gpu.get("render"):
        return {"hwdec": "auto-safe", "device": "", "env": {},
                "label": "默认 VAAPI（未找到显示 GPU）"}
    vendor = gpu.get("vendor") or ""
    ports = "、".join(gpu.get("connected") or []) or "未知接口"
    if vendor == "intel":
        env = {"LIBVA_DRIVER_NAME": "iHD"} if os.path.isfile(IHD_DRIVER) else {}
        # iHD 在 X11(EGL) 下走零拷贝 vaapi 会在新建机（momo）上让 mpv/vo
        # 直接段错误（exit 139，页面报“mpv 启动失败”）；vaapi-copy 用同一张
        # Intel 卡解码再拷回显存，实测 4K H264 正常硬解且不崩。统一走 copy。
        return {"hwdec": "vaapi-copy", "device": gpu["render"], "env": env,
                "label": "%s 显示输出（%s，Intel VAAPI 硬解 copy）"
                         % (gpu.get("card"), ports),
                "pci": gpu.get("pci"), "vendor": vendor}
    return {"hwdec": "auto-safe", "device": gpu["render"], "env": {},
            "label": "%s 显示输出（%s，%s）" % (gpu.get("card"), ports, vendor or "unknown"),
            "pci": gpu.get("pci"), "vendor": vendor}
