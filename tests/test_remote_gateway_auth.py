"""FN Connect 网关会话只放行手机遥控三接口，其余接口仍要面板密码。"""
import http.client as http_client
import importlib.util
import json
import sys
import threading
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
PANEL = REPO / "app" / "server" / "panel.py"
sys.path.insert(0, str(REPO / "app" / "server"))

DEFAULT_PWD = "123456789"
NEW_PWD = "a-longer-secret-2026"


@pytest.fixture()
def panel(tmp_path, monkeypatch):
    etc = tmp_path / "fnos-desktop"
    var = tmp_path / "fnos-desktop-var"
    etc.mkdir()
    var.mkdir()
    monkeypatch.setenv("TRIM_PKGETC", str(etc))
    monkeypatch.setenv("TRIM_PKGVAR", str(var))
    monkeypatch.setenv("TRIM_APPDEST", str(tmp_path / "fnos-desktop-dest"))

    for name in [n for n in sys.modules if n.startswith("panel_remote_gw_test")]:
        del sys.modules[name]
    spec = importlib.util.spec_from_file_location("panel_remote_gw_test", PANEL)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "apply_album_creds", lambda conf: True)
    monkeypatch.setattr(mod, "apply_autostart", lambda *a, **k: None)
    monkeypatch.setattr(mod, "ensure_lightdm", lambda *a, **k: None)
    monkeypatch.setattr(mod, "sync_tv_conf_mirror", lambda *a, **k: None)
    mod._etc = etc
    return mod


@pytest.fixture()
def gateway_http(panel):
    """模拟 trim_http_cgi：unix socket 对端 uid=0，客户端地址是 unix:0:<pid>。"""
    class GatewayServer(panel.ThreadingHTTPServer):
        def get_request(self):
            sock, _addr = super().get_request()
            return sock, ("unix:0:4242", 0)

    srv = GatewayServer(("127.0.0.1", 0), panel.Handler)
    srv.daemon_threads = True
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    port = srv.server_address[1]

    def _call(method, path, body=None, cookie=None, form=False):
        conn = http_client.HTTPConnection("127.0.0.1", port, timeout=10)
        headers = {}
        payload = None
        if form:
            payload = body.encode("utf-8")
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        elif isinstance(body, dict):
            payload = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if cookie:
            headers["Cookie"] = cookie
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        out_headers = dict(resp.getheaders())
        conn.close()
        return resp.status, out_headers, raw

    try:
        yield _call
    finally:
        srv.shutdown()
        srv.server_close()


def _cookie_of(headers):
    raw = headers.get("Set-Cookie") or ""
    return raw.split(";")[0] if raw else ""


def _complete_first_login(http):
    code, headers, _ = http("POST", "/login", body="u=admin&p=" + DEFAULT_PWD, form=True)
    assert code == 302
    cookie = _cookie_of(headers)
    assert cookie
    code, _, body = http("POST", "/api/panel/change-password",
                         body={"old": DEFAULT_PWD, "new": NEW_PWD}, cookie=cookie)
    assert code == 200, body[:300]


def test_gateway_remote_ping_and_cmd_allowed_without_panel_cookie(panel, gateway_http):
    _complete_first_login(gateway_http)
    panel.remote_agent_cmd = lambda payload, timeout=4, **kw: {"ok": True, "page": "home"}
    panel.remote_pair_left = lambda: 0

    code, _, body = gateway_http("GET", "/api/remote/ping")
    assert code == 200, body[:300]
    got = json.loads(body.decode("utf-8"))
    assert got["ok"] is True
    assert got.get("device_name"), got

    code, _, body = gateway_http("POST", "/api/remote/cmd", body={"t": "state"})
    assert code == 200, body[:300]
    assert json.loads(body.decode("utf-8"))["ok"] is True


def test_gateway_does_not_bypass_panel_password_on_other_apis(panel, gateway_http):
    _complete_first_login(gateway_http)

    for method, path, body in (
        ("GET", "/api/config", None),
        ("GET", "/api/status", None),
        ("POST", "/api/install", {}),
    ):
        code, _, raw = gateway_http(method, path, body=body)
        assert code == 401, (path, code, raw[:200])
        assert json.loads(raw.decode("utf-8")).get("auth_required") is True


def test_remote_gateway_ok_rejects_non_gateway_peers(panel):
    h = object.__new__(panel.Handler)
    h.headers = {}
    h.command = "GET"
    cases = [
        ("unix:0:4242", "/api/remote/ping", True),
        ("unix:0:4242", "/api/remote/cmd", True),
        ("unix:0:4242", "/api/remote/voice", True),
        ("unix:0:4242", "/api/config", False),
        # bwrap 用户命名空间里，命名空间外的 root 网关显示为 overflowuid 65534
        ("unix:65534:4242", "/api/remote/ping", True),
        ("unix:65534:4242", "/api/remote/cmd", True),
        ("unix:65534:4242", "/api/remote/voice", True),
        ("unix:65534:4242", "/api/config", False),
        ("unix:947:4242", "/api/remote/ping", False),
        ("unix:1000:4242", "/api/remote/ping", False),
        ("127.0.0.1", "/api/remote/ping", False),
        ("192.168.5.7", "/api/remote/ping", False),
    ]
    for peer, path, want in cases:
        h.client_address = (peer, 0)
        assert h._remote_gateway_ok(path) is want, (peer, path)