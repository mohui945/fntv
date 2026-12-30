import importlib.util
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_intel_decoder_uses_zero_copy_vaapi(tmp_path):
    gpu = {"card": "card1", "vendor": "intel", "render": "/dev/dri/renderD128",
           "connected": ["DP-1"], "pci": "0000:00:02.0", "boot_vga": True}
    srcs = []
    for rel in ("app/native/media-tv/core/vaapi_gpu.py", "app/server/vaapi_gpu.py"):
        mod = _load(ROOT / rel, "vaapi_test_" + rel.replace("/", "_"))
        mod.display_gpu = lambda: gpu
        mod._select_va_stack = lambda g: ("/runtime/va-stack/lib",
                                           "/runtime/va-stack/dri", "iHD")
        dec = mod.select_decoder()
        assert dec["hwdec"] == "vaapi"
        assert dec["device"] == "/dev/dri/renderD128"
        env = dec["env"]
        assert env["LIBVA_DRIVER_NAME"] == "iHD"
        assert env["FNOS_TV_VA_DRM_NODE"] == "/dev/dri/renderD128"
        assert env["LIBVA_DRIVERS_PATH"] == "/runtime/va-stack/dri"
        assert env["LD_LIBRARY_PATH"].startswith("/runtime/va-stack/lib")
        srcs.append((ROOT / rel).read_text(encoding="utf-8"))
    assert srcs[0] == srcs[1], "两份 vaapi_gpu.py 副本必须保持一致"
