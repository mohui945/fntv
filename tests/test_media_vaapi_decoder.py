import importlib.util
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_intel_decoder_uses_vaapi_copy(tmp_path):
    drv = tmp_path / "iHD_drv_video.so"
    drv.write_bytes(b"")
    gpu = {"card": "card1", "vendor": "intel", "render": "/dev/dri/renderD128",
           "connected": ["DP-1"], "pci": "0000:00:02.0", "boot_vga": True}
    for rel in ("app/native/media-tv/core/vaapi_gpu.py", "app/server/vaapi_gpu.py"):
        mod = _load(ROOT / rel, "vaapi_test_" + rel.replace("/", "_"))
        mod.IHD_DRIVER = str(drv)
        mod.display_gpu = lambda: gpu
        dec = mod.select_decoder()
        assert dec["hwdec"] == "vaapi-copy"
        assert dec["device"] == "/dev/dri/renderD128"
        assert dec["env"] == {"LIBVA_DRIVER_NAME": "iHD"}
