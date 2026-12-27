"""双显卡识别：显示器接在哪张卡，驱动就按哪张卡认。

真机 192.168.1.20：Intel 核显是 card1、没有 connected 输出；AMD 独显是
card0、HDMI-A-2 connected、boot_vga=1。旧实现取 lspci 第一行 Intel，
于是装 intel-media-va-driver，实际 VAAPI 打开的是 AMD r600。这里用假
sysfs 锁住「connected 优先、boot_vga 次之」的选择逻辑。
"""
import importlib.util
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
MODULE = REPO / "app" / "server" / "hw_driver.py"

LSPCI = """00:02.0 VGA compatible controller [0300]: Intel Corporation HD Graphics 500 [8086:5a85]
02:00.0 VGA compatible controller [0300]: Advanced Micro Devices, Inc. [AMD/ATI] Oland [Radeon HD 8570 / R5 430 OEM] [1002:6611]
"""


def _mkdev(base, pci, vendor, boot_vga, driver):
    dev = base / "devices" / "pci0000:00" / pci
    dev.mkdir(parents=True)
    (dev / "vendor").write_text(vendor + "\n")
    (dev / "boot_vga").write_text(("1" if boot_vga else "0") + "\n")
    (dev / "driver").symlink_to(base / "drivers" / driver)
    (base / "drivers" / driver).mkdir(parents=True, exist_ok=True)
    return dev


@pytest.fixture
def drm(tmp_path, monkeypatch):
    drm = tmp_path / "drm"
    drm.mkdir()
    amd = _mkdev(tmp_path, "0000:02:00.0", "0x1002", True, "radeon")
    intel = _mkdev(tmp_path, "0000:00:02.0", "0x8086", False, "i915")
    for name, dev, conns in (("card0", amd, ["HDMI-A-2"]),
                             ("card1", intel, ["DP-1", "HDMI-A-1"])):
        card = drm / name
        card.mkdir()
        (card / "device").symlink_to(dev)
        for conn in conns:
            c = card / (name + "-" + conn)
            c.mkdir()
            (c / "status").write_text("connected\n" if conn == "HDMI-A-2" else "disconnected\n")
    for name, dev in (("renderD128", amd), ("renderD129", intel)):
        node = drm / name
        node.mkdir()
        (node / "device").symlink_to(dev)

    spec = importlib.util.spec_from_file_location("hw_driver_test", MODULE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "DRM_ROOT", str(drm))
    monkeypatch.setattr(mod, "_run", lambda cmd, timeout=20: (0, LSPCI))
    return mod


def test_active_gpu_prefers_connected_display(drm):
    gpus = drm._drm_gpus()
    assert [g["vendor"] for g in gpus] == ["amd", "intel"]
    active = drm._active_gpu(gpus)
    assert active["vendor"] == "amd"
    assert active["pci"] == "0000:02:00.0"
    assert active["connected"] == ["HDMI-A-2"]
    assert active["boot_vga"] is True
    assert active["render"] == "/dev/dri/renderD128"
    intel = [g for g in gpus if g["vendor"] == "intel"][0]
    assert intel["connected"] == []
    assert intel["render"] == "/dev/dri/renderD129"


def test_probe_order_puts_display_gpu_first(drm):
    nodes = drm._va_candidate_nodes()
    assert nodes[0] == "/dev/dri/renderD128"
    assert "/dev/dri/renderD129" in nodes


def test_vendor_by_pci_not_lspci_first_line(drm):
    assert drm._gpu_vendor("0000:02:00.0") == "amd"
    assert drm._gpu_vendor("0000:00:02.0") == "intel"


def test_short_gpu_label(drm):
    gpus = drm._drm_gpus()
    assert gpus[0]["label"] == "AMD Oland"
    assert gpus[1]["label"] == "Intel HD Graphics 500"


def test_virtual_bochs_gpu_is_software_only_not_i965_mismatch(tmp_path, monkeypatch):
    """虚拟机 bochs 显卡没有 renderD 节点：应识别为软件解码，不拿 card0 误报 i965。"""
    drm = tmp_path / "drm"
    drm.mkdir()
    dev = _mkdev(tmp_path, "0000:00:02.0", "0x1234", True, "bochs-drm")
    card = drm / "card0"
    card.mkdir()
    (card / "device").symlink_to(dev)
    conn = drm / "card0-Virtual-1"
    conn.mkdir()
    (conn / "status").write_text("connected\n")
    spec = importlib.util.spec_from_file_location("hw_driver_vm_test", MODULE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "DRM_ROOT", str(drm))
    monkeypatch.setattr(mod, "_run", lambda cmd, timeout=20: (0, "00:02.0 VGA compatible controller: Device [1234:1111]\n"))
    out = mod._probe_va_child()
    assert out["ok"] is False
    assert out["software_only"] is True
    assert "软件解码" in out["error"]
    gpus = mod._drm_gpus()
    assert gpus[0]["label"] == "虚拟机显卡（bochs）"
    assert mod._va_candidate_nodes() == []
