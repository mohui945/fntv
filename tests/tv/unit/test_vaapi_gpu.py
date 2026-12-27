"""解码 GPU 选择：显示器接在哪张卡，就用那张卡解码。"""
import importlib.util
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
MODULE = REPO / "app" / "server" / "vaapi_gpu.py"


def _load():
    spec = importlib.util.spec_from_file_location("vaapi_gpu_test", MODULE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _mkcard(root, card, render, pci, vendor, driver, connected_ports=()):
    dev = root / "devices" / pci
    dev.mkdir(parents=True)
    (dev / "vendor").write_text(vendor + "\n")
    (dev / "boot_vga").write_text("1\n" if card == "card0" else "0\n")
    (dev / "driver").symlink_to(root / "drivers" / driver)
    (root / "drivers" / driver).mkdir(parents=True, exist_ok=True)
    cdir = root / card
    cdir.mkdir()
    (cdir / "device").symlink_to(dev)
    for port in ("HDMI-A-1", "DP-1"):
        p = cdir / (card + "-" + port)
        p.mkdir()
        (p / "status").write_text("connected\n" if port in connected_ports
                                  else "disconnected\n")
    node = root / render
    node.mkdir()
    (node / "device").symlink_to(dev)


def _setup(tmp_path, monkeypatch, *, amd_connected=("HDMI-A-1",), intel_connected=(), amd_card=True):
    drm = tmp_path / "drm"
    drm.mkdir()
    if amd_card:
        _mkcard(drm, "card0", "renderD128", "0000:02:00.0", "0x1002", "radeon", amd_connected)
    _mkcard(drm, "card1", "renderD129", "0000:00:02.0", "0x8086", "i915", intel_connected)
    # 目标机自己的成套 VAAPI 栈（模拟 mediasrv 与系统目录）
    medlib = tmp_path / "mediasrv" / "lib"
    meddri = medlib / "dri"
    meddri.mkdir(parents=True)
    for n in ("libva.so.2", "libva-drm.so.2"):
        (medlib / n).write_bytes(b"fake")
    for n in ("iHD_drv_video.so", "i965_drv_video.so", "radeonsi_drv_video.so"):
        (meddri / n).write_bytes(b"fake")
    syslib = tmp_path / "sys" / "lib"
    sysdri = syslib / "dri"
    sysdri.mkdir(parents=True)
    for n in ("libva.so.2", "libva-drm.so.2"):
        (syslib / n).write_bytes(b"fake")
    for n in ("iHD_drv_video.so", "radeonsi_drv_video.so"):
        (sysdri / n).write_bytes(b"fake")
    mod = _load()
    monkeypatch.setattr(mod, "DRM_ROOT", str(drm))
    monkeypatch.setattr(mod, "MEDIASRV_LIB", str(medlib))
    monkeypatch.setattr(mod, "MEDIASRV_DRI", str(meddri))
    monkeypatch.setattr(mod, "SYSTEM_LIB", str(syslib))
    monkeypatch.setattr(mod, "SYSTEM_DRI", str(sysdri))
    monkeypatch.setenv("FNOS_TV_RUNTIME", str(tmp_path / "runtime"))
    monkeypatch.setenv("LD_LIBRARY_PATH", "/vendor/lib:/usr/lib/x86_64-linux-gnu")
    # 单测不起真实 vaInitialize 子进程，只验证候选/环境组装逻辑
    monkeypatch.setattr(mod, "_probe_va_stack", lambda *a, **k: True)
    monkeypatch.setattr(mod.os, "access", lambda path, mode: True)
    return mod


def test_uses_amd_display_gpu_direct(tmp_path, monkeypatch):
    """显示器接 AMD → 用 AMD 自己的 render node 和 radeonsi 零拷贝栈。"""
    mod = _setup(tmp_path, monkeypatch)
    cfg = mod.select_decoder()
    assert cfg["hwdec"] == "vaapi"
    assert cfg["device"] == "/dev/dri/renderD128"
    assert cfg["env"]["LIBVA_DRIVER_NAME"] == "radeonsi"
    assert cfg["env"]["FNOS_TV_VA_DRM_NODE"] == "/dev/dri/renderD128"
    assert cfg["env"]["LIBVA_DRIVERS_PATH"].endswith("/mediasrv-mediasrv-radeonsi/dri")
    assert "HDMI-A-1" in cfg["label"]


def test_intel_display_never_borrows_amd(tmp_path, monkeypatch):
    """产品规则：显示器接 Intel 就只用 Intel，哪怕机器上还有 AMD。

    跨卡解码会把每帧拷回内存，CPU 先满；显示器 GPU 解不了就软解。
    """
    mod = _setup(tmp_path, monkeypatch, amd_connected=(), intel_connected=("HDMI-A-1",))
    cfg = mod.select_decoder()
    assert cfg["device"] == "/dev/dri/renderD129"
    assert cfg["hwdec"] == "vaapi"
    assert cfg["env"]["LIBVA_DRIVER_NAME"] == "iHD"
    assert "Intel VAAPI 硬解" in cfg["label"]


def test_intel_only_uses_zero_copy_decoder(tmp_path, monkeypatch):
    """Intel 单卡走 vaapi 零拷贝；libva/驱动由目标机运行时私有目录组装。"""
    mod = _setup(tmp_path, monkeypatch, amd_card=False,
                 intel_connected=("HDMI-A-1",))
    cfg = mod.select_decoder()
    assert cfg["device"] == "/dev/dri/renderD129"
    assert cfg["hwdec"] == "vaapi"
    env = cfg["env"]
    assert env["LIBVA_DRIVER_NAME"] == "iHD"
    assert env["FNOS_TV_VA_DRM_NODE"] == "/dev/dri/renderD129"
    # 运行时私有目录必须排在包内/系统 LD_LIBRARY_PATH 前面
    assert env["LD_LIBRARY_PATH"].startswith(
        str(tmp_path / "runtime" / "va-stack") + "/mediasrv-mediasrv-iHD/lib:")
    assert "/vendor/lib" in env["LD_LIBRARY_PATH"]
    assert env["LIBVA_DRIVERS_PATH"].endswith("/mediasrv-mediasrv-iHD/dri")
    assert mod._va_lib_candidates()[0][0] == "mediasrv"


def test_falls_back_to_i965_when_ihd_probe_fails(tmp_path, monkeypatch):
    """老 CPU 上 iHD 初始化失败时，自动改试同套驱动里的 i965。"""
    mod = _setup(tmp_path, monkeypatch, amd_card=False,
                 intel_connected=("HDMI-A-1",))
    mod._STACK_CACHE.clear()
    monkeypatch.setattr(mod, "_probe_va_stack",
                        lambda libdir, dridir, driver, node: driver == "i965")
    cfg = mod.select_decoder()
    assert cfg["hwdec"] == "vaapi"
    assert cfg["env"]["LIBVA_DRIVER_NAME"] == "i965"


def test_probe_failure_never_forces_vaapi(tmp_path, monkeypatch):
    """目标机没有可用 VAAPI 栈时不能硬塞 --hwdec=vaapi 造成崩溃/假硬解。"""
    mod = _setup(tmp_path, monkeypatch, amd_card=False,
                 intel_connected=("HDMI-A-1",))
    mod._STACK_CACHE.clear()
    monkeypatch.setattr(mod, "_probe_va_stack", lambda *a, **k: False)
    cfg = mod.select_decoder()
    assert cfg["hwdec"] == "auto-safe"
    assert cfg["device"] == "/dev/dri/renderD129"
    assert "VAAPI 不可用" in cfg["label"]


def test_display_env_pins_prime_to_display_gpu(tmp_path, monkeypatch):
    """多卡时用 PCI 地址把 Mesa/Chromium 的 GL 也钉到显示 GPU。"""
    mod = _setup(tmp_path, monkeypatch, amd_connected=(), intel_connected=("HDMI-A-1",))
    assert mod.display_env() == {"DRI_PRIME": "pci-0000_00_02_0"}


def test_falls_back_to_boot_vga_when_no_monitor(tmp_path, monkeypatch):
    mod = _setup(tmp_path, monkeypatch, amd_connected=(), intel_connected=())
    cfg = mod.select_decoder()
    assert cfg["device"] == "/dev/dri/renderD128"   # card0 是 boot_vga
    assert cfg["software"] is False


def test_missing_display_gpu_marks_software_render(tmp_path, monkeypatch):
    """虚拟机无真实显示 GPU（bochs/无 render 节点）→ 标记软件渲染。"""
    mod = _setup(tmp_path, monkeypatch)
    monkeypatch.setattr(mod, "display_gpu", lambda: {})
    cfg = mod.select_decoder()
    assert cfg["software"] is True
    assert cfg["device"] == ""
