# coding: utf-8
"""面板显式依赖注入约束。

- `panel.py` 只作为 composition root 构造 PanelServices；
- Handler / 路由的配置、认证、后台任务、安装器与 NAS 客户端都走注入的服务；
- 单测可以通过 `_panel_services` 或 `server.services` 注入 fake，不需要改模块全局。
"""
import inspect
import os
import sys
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app", "server"))
sys.path.insert(0, os.path.join(ROOT, "app", "lib"))

import panel  # noqa: E402
from panel_services import (  # noqa: E402
    PanelAuthService, PanelConfigStore, PanelInstaller, PanelNasClient,
    PanelServices, PanelTaskManager,
)


class FakeConfig:
    def __init__(self, values=None):
        self.values = dict(values or {})
        self.written = []
        self.redacted = []

    def read(self):
        return dict(self.values)

    def write(self, values):
        self.values = dict(values)
        self.written.append(dict(values))

    def redact(self, conf):
        self.redacted.append(dict(conf))
        out = dict(conf)
        out["panel_pwd"] = ""
        return out


class FakeAuth:
    def __init__(self):
        self.issued = []
        self.revoked = []
        self.revoked_all = 0

    def default_user(self):
        return "admin"

    def password_domain(self):
        return "pw-domain"

    def panel_user(self):
        return "mohui"

    def must_change_password(self):
        return False

    def password_matches(self, supplied, stored):
        return supplied == "secret" and stored == "pw-domain"

    def hash_password(self, password):
        return "hashed:" + password

    def authenticate_credentials(self, username, password, password_domain=None):
        return (username == "mohui" and password == "secret"
                and (password_domain or "pw-domain") == "pw-domain")

    def authenticate_cookie(self, password_domain, cookie):
        return password_domain == "pw-domain" and cookie == "good-token"

    def issue_token(self, password_domain):
        self.issued.append(password_domain)
        return "new-token"

    def revoke_password(self, password_domain):
        self.revoked.append(password_domain)

    def revoke_all(self):
        self.revoked_all += 1

    def token_ttl_seconds(self):
        return 3600


class FakeTasks:
    def __init__(self):
        self.submits = []
        self.cancels = []
        self.values = {"desktop": {"running": False}, "hw": {"running": False}}

    def submit(self, name, *args, **kwargs):
        self.submits.append((name, args, kwargs))
        return True, ""

    def status(self, name):
        return dict(self.values.get(name, {}))

    def cancel(self, name):
        self.cancels.append(name)
        return True


class FakeInstaller:
    def __init__(self):
        self.install_calls = []
        self.state_value = {"state": "idle", "progress": 0}

    def install(self, package_path="", options=None):
        self.install_calls.append((package_path, options))
        return {"ok": True, "error": ""}

    def rollback(self, operation_id):
        return {"ok": False, "error": "fake"}

    def state(self):
        return dict(self.state_value)


class FakeNas:
    def __init__(self):
        self.applied = []
        self.synced = 0
        self.media_logins = []
        self.helper_logins = []

    def current_user(self):
        return ""

    def has_credentials(self):
        return False

    def apply_credentials(self, conf):
        self.applied.append(dict(conf))
        return True

    def sync_media_credentials(self):
        self.synced += 1

    def login_media(self, server, username, password):
        self.media_logins.append((server, username, password))
        return "token", server

    def login_media_via_helper(self, server, username, password):
        self.helper_logins.append((server, username, password))
        return {"ok": True, "server": server, "username": username}


def make_fake_services(config=None, auth=None):
    return SimpleNamespace(
        config=config or FakeConfig({"panel_pwd": "pw-domain"}),
        auth=auth or FakeAuth(),
        tasks=FakeTasks(),
        installer=FakeInstaller(),
        nas=FakeNas(),
    )


def test_composition_root_builds_explicit_services(monkeypatch):
    monkeypatch.setattr(panel, "read_conf", lambda: {"panel_pwd": "pw"})
    monkeypatch.setattr(panel, "get_state", lambda: {"state": "done"})
    monkeypatch.setattr(panel, "start_install_async", lambda: (True, ""))
    monkeypatch.setattr(panel, "apply_album_creds", lambda conf: True)
    svc = panel.build_services()
    assert isinstance(svc, PanelServices)
    assert isinstance(svc.config, PanelConfigStore)
    assert isinstance(svc.auth, PanelAuthService)
    assert isinstance(svc.tasks, PanelTaskManager)
    assert isinstance(svc.installer, PanelInstaller)
    assert isinstance(svc.nas, PanelNasClient)
    # 默认适配器动态调用 panel 当前函数，兼容既有单测 monkeypatch。
    assert svc.config.read() == {"panel_pwd": "pw"}
    assert svc.auth.password_domain() == "pw"
    assert set(svc.tasks.names()) == {"install", "desktop", "hw"}
    assert svc.installer.state() == {"state": "done"}
    assert svc.installer.install() == {"ok": True, "error": ""}
    assert svc.tasks.submit("install") == (True, "")
    assert svc.nas.apply_credentials({"nas_user": "alice"}) is True


def test_task_manager_and_installer_are_explicit_adapters():
    calls = []
    tasks = PanelTaskManager(
        starters={"demo": lambda value: (calls.append(value) or True, "")},
        statuses={"demo": lambda: {"state": "running"}},
    )
    assert tasks.submit("demo", "x") == (True, "")
    assert calls == ["x"]
    assert tasks.status("demo") == {"state": "running"}
    assert tasks.submit("missing")[0] is False
    assert tasks.status("missing")["state"] == "unknown"
    assert tasks.cancel("demo") is False

    installer = PanelInstaller(
        start_fn=lambda: (False, "busy"),
        state_fn=lambda: {"state": "failed"},
        rollback_fn=lambda op: {"ok": True, "operation": op},
    )
    assert installer.install() == {"ok": False, "error": "busy"}
    assert installer.install("x.fpk")["ok"] is False
    assert installer.state() == {"state": "failed"}
    assert installer.rollback("op-1") == {"ok": True, "operation": "op-1"}


def test_nas_client_uses_injected_credentials_and_login_fns():
    config = FakeConfig({"nas_user": "alice", "nas_pass": "secret"})
    applied = []
    synced = []
    nas = PanelNasClient(
        config,
        apply_album_creds=lambda conf: (applied.append(dict(conf)) or True),
        sync_media_config=lambda: synced.append(True),
        login_media=lambda server, user, pwd: ("tok", server),
        login_media_via_helper=lambda server, user, pwd: {"ok": True},
    )
    assert nas.current_user() == "alice"
    assert nas.has_credentials() is True
    assert nas.apply_credentials({"nas_user": "alice"}) is True
    assert applied == [{"nas_user": "alice"}]
    nas.sync_media_credentials()
    assert synced == [True]
    assert nas.login_media("http://nas", "alice", "secret") == ("tok", "http://nas")
    assert nas.login_media_via_helper("http://nas", "alice", "secret") == {"ok": True}


def test_handler_prefers_injected_services(monkeypatch):
    fake_config = FakeConfig({"panel_pwd": "pw-domain", "panel_user": "mohui"})
    fake_auth = FakeAuth()
    fake_services = SimpleNamespace(config=fake_config, auth=fake_auth)

    # server.services 注入优先于 composition root
    h = panel.Handler.__new__(panel.Handler)
    h.server = SimpleNamespace(services=fake_services)
    h.headers = {"Cookie": "fdpwd=good-token"}
    monkeypatch.setattr(panel, "get_services", lambda: (_ for _ in ()).throw(
        AssertionError("不应回退到全局 get_services")))
    assert h.services is fake_services
    assert h._password() == "pw-domain"
    assert h._panel_user() == "mohui"
    assert h._auth_ok() is True
    assert h._issue_token() == "new-token"
    assert fake_auth.issued == ["pw-domain"]

    # 单测直接注入 _panel_services 优先于 server
    h2 = panel.Handler.__new__(panel.Handler)
    other = SimpleNamespace(config=fake_config, auth=fake_auth)
    h2._panel_services = other
    h2.server = SimpleNamespace(services=fake_services)
    assert h2.services is other


def test_system_routes_use_injected_config(monkeypatch):
    fake_config = FakeConfig({"panel_pwd": "pw-domain", "user": "mohui",
                              "autostart": "0"})
    fake_auth = FakeAuth()
    fake_services = SimpleNamespace(config=fake_config, auth=fake_auth)
    monkeypatch.setattr(panel, "read_screen_idle", lambda: 300)
    monkeypatch.setattr(panel, "apply_autostart", lambda v: None)

    h = panel.Handler.__new__(panel.Handler)
    h._panel_services = fake_services
    captured = []
    h._json = lambda body, code=200: captured.append((code, body))

    h._get_config()
    assert captured[-1][0] == 200
    assert captured[-1][1]["panel_pwd"] == ""
    assert captured[-1][1]["screen_idle_sec"] == "300"
    assert fake_config.redacted

    h._post_autostart()
    assert fake_config.values["autostart"] == "1"
    assert captured[-1][1] == {"ok": True, "enabled": True}
    assert fake_config.written[-1]["autostart"] == "1"


def test_system_routes_use_injected_tasks_installer_and_nas(monkeypatch):
    fake_config = FakeConfig({
        "panel_pwd": "pw-domain", "root_login": "0", "autostart": "0",
        "nas_user": "", "nas_pass": "",
    })
    fake_services = make_fake_services(config=fake_config)
    monkeypatch.setattr(panel, "validate", lambda merged: (merged, ""))
    monkeypatch.setattr(panel, "apply_autostart", lambda v: None)
    monkeypatch.setattr(panel, "write_screen_idle", lambda v: None)
    monkeypatch.setattr(panel, "ensure_lightdm", lambda v: None)

    h = panel.Handler.__new__(panel.Handler)
    h._panel_services = fake_services
    h._secret_ok = lambda: True
    captured = []
    h._json = lambda body, code=200: captured.append((code, body))

    h._post_install()
    assert fake_services.installer.install_calls == [("", None)]
    assert captured[-1] == (200, {"ok": True, "error": ""})

    h._post_desktop(data={"action": "start"})
    assert fake_services.tasks.submits[-1] == ("desktop", ("start",), {})
    assert captured[-1][1]["accepted"] is True

    h._post_hw_drivers(data={"action": "check"})
    assert fake_services.tasks.submits[-1] == ("hw", ("check",), {})
    assert captured[-1][1]["accepted"] is True

    h._post_config(data={"nas_user": "alice", "nas_pass": "secret",
                         "autostart": "1"})
    assert captured[-1][0] == 200
    assert fake_services.nas.applied[-1]["nas_user"] == "alice"
    assert fake_services.nas.synced == 1
    assert fake_config.values["nas_user"] == "alice"


def test_media_route_uses_injected_nas_login(monkeypatch):
    fake_services = make_fake_services()
    monkeypatch.setattr(panel, "am_root", lambda: False)
    monkeypatch.setattr(panel, "PACKAGE_MODE", False)

    h = panel.Handler.__new__(panel.Handler)
    h._panel_services = fake_services
    captured = []
    h._json = lambda body, code=200: captured.append((code, body))
    h._post_mediatv_login(data={"server": "http://nas", "username": "alice",
                                "password": "secret"})
    assert captured[-1][0] == 200
    assert fake_services.nas.helper_logins == [
        ("http://nas", "alice", "secret"),
    ]
    assert captured[-1][1]["logged_in"] is True


def test_server_startup_injects_services_into_both_servers():
    routes_mod = panel._PARTS["panel_routes"]
    serve_src = inspect.getsource(routes_mod.cmd_serve)
    assert "services = _P.get_services()" in serve_src
    assert "server.services = services" in serve_src
    assert "_serve_gateway_socket(services=services)" in serve_src
    gw_src = inspect.getsource(routes_mod._serve_gateway_socket)
    assert "srv.services = services" in gw_src
    assert routes_mod._PanelHTTPServer.services is None
    assert routes_mod._UnixHTTPServer.services is None


def test_auth_methods_no_longer_touch_panel_globals():
    routes_mod = panel._PARTS["panel_routes"]
    forbidden = ("_P.TOKENS", "_P.read_conf", "_P.write_conf",
                 "_P.panel_pwd_matches", "_P.hash_panel_pwd",
                 "_P.panel_pwd_stored_is_default", "_P.DEFAULT_PANEL_PWD_HASH",
                 "_P.DEFAULT_PANEL_USER", "_P.TOKEN_TTL",
                 "_P._const_eq", "_P.time", "_P.secrets")
    for name in ("_password", "_panel_user", "_must_change_pwd",
                 "_auth_ok", "_issue_token", "_post_login",
                 "_post_change_password", "_post_logout"):
        src = inspect.getsource(getattr(routes_mod.Handler, name))
        for token in forbidden:
            assert token not in src, "%s 仍在直接访问 %s" % (name, token)
    sys_mod = panel._PARTS["panel_routes_system"]
    for name in ("_get_config", "_get_login_diag", "_post_autostart"):
        src = inspect.getsource(getattr(sys_mod.SystemRoutesMixin, name))
        assert "_P.read_conf" not in src
        assert "_P.write_conf" not in src

    for name in ("_post_install", "_post_desktop", "_post_hw_drivers"):
        src = inspect.getsource(getattr(sys_mod.SystemRoutesMixin, name))
        assert "_P.start_install_async" not in src
        assert "_P.desktop_action_async" not in src
        assert "_P.hw_action_async" not in src
    cfg_src = inspect.getsource(sys_mod.SystemRoutesMixin._post_config)
    assert "_P.apply_album_creds" not in cfg_src
    assert "_P._write_media_tv_user_config" not in cfg_src

    media_mod = panel._PARTS["panel_routes_media"]
    login_src = inspect.getsource(media_mod.MediaRoutesMixin._post_mediatv_login)
    assert "_P.media_tv_login(" not in login_src
    assert "_P.media_tv_login_via_helper" not in login_src

    tv_mod = panel._PARTS["panel_routes_tv"]
    tv_src = inspect.getsource(tv_mod.TVRoutesMixin._get_tv_apps)
    assert "_P.read_conf" not in tv_src
    assert "self.services.nas.has_credentials()" in tv_src

    status_src = inspect.getsource(panel.collect_status)
    assert '"install": services.installer.state()' in status_src
    assert 'services.tasks.status("desktop")' in status_src
    assert 'services.tasks.status("hw")' in status_src