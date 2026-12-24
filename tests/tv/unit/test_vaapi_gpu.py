"""解码 GPU 选择：显示器接在哪张卡，就用哪张卡解码。"""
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
    ihd = tmp_path / "iHD_drv_video.so"
    ihd.write_text("")
    mod = _load()
    monkeypatch.setattr(mod, "DRM_ROOT", str(drm))
    monkeypatch.setattr(mod, "IHD_DRIVER", str(ihd))
    monkeypatch.setattr(mod.os, "access", lambda path, mode: True)
    return mod


def test_uses_amd_display_gpu_direct(tmp_path, monkeypatch):
    """显示器接 AMD → 解码设备必须是 AMD 的 renderD128，不能偷换 Intel。"""
    mod = _setup(tmp_path, monkeypatch)
    cfg = mod.select_decoder()
    assert cfg["hwdec"] == "auto-safe"
    assert cfg["device"] == "/dev/dri/renderD128"
    assert cfg["env"] == {}
    assert "HDMI-A-1" in cfg["label"]


def test_intel_display_never_borrows_amd(tmp_path, monkeypatch):
    """产品规则：显示器接 Intel 就只用 Intel，哪怕机器上还有 AMD。

    跨卡解码会把每帧拷回内存，CPU 先满；显示器 GPU 解不了就软解。
    """
    mod = _setup(tmp_path, monkeypatch, amd_connected=(), intel_connected=("HDMI-A-1",))
    cfg = mod.select_decoder()
    assert cfg["device"] == "/dev/dri/renderD129"
    assert cfg["hwdec"] == "vaapi-copy", "Intel 零拷贝在 X11 下会段错误"
    assert "Intel VAAPI 硬解 copy" in cfg["label"]


def test_intel_only_uses_copy_decoder(tmp_path, monkeypatch):
    """Intel 单卡也走 vaapi-copy：iHD 零拷贝在 X11 下会段错误。"""
    mod = _setup(tmp_path, monkeypatch, amd_card=False,
                 intel_connected=("HDMI-A-1",))
    cfg = mod.select_decoder()
    assert cfg["device"] == "/dev/dri/renderD129"
    assert cfg["env"] == {"LIBVA_DRIVER_NAME": "iHD"}
    assert cfg["hwdec"] == "vaapi-copy"


def test_display_env_pins_prime_to_display_gpu(tmp_path, monkeypatch):
    """多卡时用 PCI 地址把 Mesa/Chromium 的 GL 也钉到显示 GPU。"""
    mod = _setup(tmp_path, monkeypatch, amd_connected=(), intel_connected=("HDMI-A-1",))
    assert mod.display_env() == {"DRI_PRIME": "pci-0000_00_02_0"}


def test_falls_back_to_boot_vga_when_no_monitor(tmp_path, monkeypatch):
    mod = _setup(tmp_path, monkeypatch, amd_connected=(), intel_connected=())
    cfg = mod.select_decoder()
    assert cfg["device"] == "/dev/dri/renderD128"   # card0 是 boot_vga
