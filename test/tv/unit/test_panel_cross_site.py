"""面板 POST 的 Origin/Host 校验。"""
import importlib.util
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
PANEL = REPO / "app" / "server" / "panel.py"


def load_panel():
    spec = importlib.util.spec_from_file_location("fnos_panel_csrf", PANEL)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_same_origin_is_allowed():
    p = load_panel()
    assert p._cross_site("http://192.168.1.20:18620", "192.168.1.20:18620") is False


def test_cross_site_is_rejected():
    p = load_panel()
    assert p._cross_site("http://evil.example", "192.168.1.20:18620") is True
    assert p._cross_site("null", "192.168.1.20:18620") is True


def test_default_https_port_is_normalized():
    p = load_panel()
    assert p._cross_site("https://nas.example", "nas.example") is False
    assert p._cross_site("https://nas.example", "nas.example:443") is False


def test_trusted_local_proxy_forwarded_host_is_allowed():
    p = load_panel()
    # fnOS 网关/反代把 Host 改写成本机回环，但保留浏览器 Origin。
    assert p._cross_site("https://nas.example", "127.0.0.1:18620",
                         "nas.example", "127.0.0.1") is False
    # 公网直连不能靠伪造 X-Forwarded-Host 绕过。
    assert p._cross_site("https://evil.example", "nas.example:18620",
                         "evil.example", "203.0.113.9") is True


def test_browser_same_origin_beats_rewritten_host():
    p = load_panel()
    # 手机 App / 远程网关：Host 被改成回环，但浏览器判定仍同源。
    assert p._cross_site("https://remote.example", "127.0.0.1:18620",
                         "", "", "same-origin") is False
    assert p._cross_site("https://evil.example", "nas.example:18620",
                         "", "", "cross-site") is True
