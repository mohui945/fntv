"""面板默认密码 + 首装强制改密 + 改密后不限来源（2026-12-11 需求）。

真起一个 ThreadingHTTPServer，走真实 HTTP，盯住四件事：
  1. 装上就有密码：admin / 123456789，不登录哪儿都进不去；
  2. 首登只给改密页：改密之前，主界面和所有 /api/* 都关门；
  3. 改密后：新密码可用、默认密码失效、首页恢复；
  4. 访问不看来源：把「内网判定」按死成 False（等价公网/反代）也能进。
"""
import http.client as http_client
import importlib.util
import json
import sys
import threading
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
PANEL = REPO / "app" / "server" / "panel.py"

DEFAULT_PWD = "123456789"
NEW_PWD = "a-longer-secret-2026"


@pytest.fixture()
def panel(tmp_path, monkeypatch):
    """把 panel.py 的配置目录重定向到 tmp_path（目录名必须叫 fnos-desktop）。"""
    etc = tmp_path / "fnos-desktop"
    var = tmp_path / "fnos-desktop-var"
    etc.mkdir()
    var.mkdir()
    monkeypatch.setenv("TRIM_PKGETC", str(etc))
    monkeypatch.setenv("TRIM_PKGVAR", str(var))
    monkeypatch.setenv("TRIM_APPDEST", str(tmp_path / "fnos-desktop-dest"))

    for name in [n for n in sys.modules if n.startswith("panel_pwd_test")]:
        del sys.modules[name]
    spec = importlib.util.spec_from_file_location("panel_pwd_test", PANEL)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    assert Path(mod.CONF_PATH) == etc / "desktop.conf", mod.CONF_PATH
    # 写相册凭据会动真实家目录；autostart / lightdm 会动真机服务，一律斩掉。
    monkeypatch.setattr(mod, "apply_album_creds", lambda conf: True)
    monkeypatch.setattr(mod, "apply_autostart", lambda *a, **k: None)
    monkeypatch.setattr(mod, "ensure_lightdm", lambda *a, **k: None)
    monkeypatch.setattr(mod, "sync_tv_conf_mirror", lambda *a, **k: None)
    mod._etc = etc
    return mod


@pytest.fixture()
def http(panel):
    srv = panel.ThreadingHTTPServer(("127.0.0.1", 0), panel.Handler)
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
        headers_out = dict(resp.getheaders())
        conn.close()
        return resp.status, headers_out, raw

    try:
        yield _call
    finally:
        srv.shutdown()
        srv.server_close()


def _cookie_of(headers):
    raw = headers.get("Set-Cookie") or ""
    return raw.split(";")[0] if raw else ""


def _login(http, user, pwd):
    return http("POST", "/login", body="u=%s&p=%s" % (user, pwd), form=True)


def test_first_boot_needs_login(http):
    """全新安装：首页是登录页，接口要凭据，不再是「内网直接进」。"""
    code, _, body = http("GET", "/")
    text = body.decode("utf-8")
    assert code == 200
    assert "登录「老米TV桌面」面板" in text
    assert 'name="u"' in text, "登录页必须有账号输入框"
    assert 'value="admin"' in text, "账号默认填 admin"
    assert DEFAULT_PWD in text, "页面上要写清默认口令"

    code, _, body = http("GET", "/api/config")
    assert code == 401, "没登录不能读配置：%s" % body[:200]


def test_default_login_lands_on_force_change(http):
    """用默认口令登录 → 只能到改密页；主界面和接口都还被闸着。"""
    code, headers, _ = _login(http, "admin", DEFAULT_PWD)
    assert code == 302
    assert headers["Location"].endswith("/set-password"), headers["Location"]
    cookie = _cookie_of(headers)
    assert cookie, "登录成功必须发 cookie"

    code, _, body = http("GET", "/", cookie=cookie)
    text = body.decode("utf-8")
    assert code == 200
    assert "请先修改默认密码" in text, "改密前首页必须是强制改密页"

    for path in ("/api/config", "/api/status", "/api/tv-apps"):
        code, _, body = http("GET", path, cookie=cookie)
        assert code == 403, "%s 在改密前不该放行" % path
        data = json.loads(body.decode("utf-8"))
        assert data.get("must_change_password") is True


def test_wrong_account_does_not_login(http):
    """账号也校验：拿 admin 以外的账号 + 默认口令进不去。"""
    code, _, body = _login(http, "root", DEFAULT_PWD)
    assert code == 200
    assert "账号或密码不正确" in body.decode("utf-8")


def test_change_password_unlocks_panel(http):
    """改密成功 → 首页恢复、默认口令失效、新口令可登录。"""
    _, headers, _ = _login(http, "admin", DEFAULT_PWD)
    cookie = _cookie_of(headers)

    code, headers, body = http("POST", "/api/panel/change-password",
                               body={"old": DEFAULT_PWD, "new": NEW_PWD},
                               cookie=cookie)
    assert code == 200, body[:300]
    payload = json.loads(body.decode("utf-8"))
    assert payload["ok"] is True
    assert payload.get("relogin") is True
    # 改密成功后不再沿用旧会话：旧 cookie 立即失效，必须用新口令重新登录。
    code, _, body = http("GET", "/api/config", cookie=cookie)
    assert code == 401, body[:200]

    # 旧口令失效
    code, _, body = _login(http, "admin", DEFAULT_PWD)
    assert code == 200 and "账号或密码不正确" in body.decode("utf-8")

    # 新口令可登，且不再被送去改密页
    code, headers, _ = _login(http, "admin", NEW_PWD)
    assert code == 302
    assert "set-password" not in headers["Location"], headers["Location"]
    new_cookie = _cookie_of(headers)
    assert new_cookie
    code, _, body = http("GET", "/", cookie=new_cookie)
    assert code == 200
    assert "请先修改默认密码" not in body.decode("utf-8")
    code, _, body = http("GET", "/api/config", cookie=new_cookie)
    assert code == 200, body[:200]


def test_change_password_rejects_weak_values(http):
    """新密码基本校验：太短 / 还是默认口令都不收。"""
    _, headers, _ = _login(http, "admin", DEFAULT_PWD)
    cookie = _cookie_of(headers)

    code, _, body = http("POST", "/api/panel/change-password",
                         body={"old": DEFAULT_PWD, "new": "123"}, cookie=cookie)
    assert code == 400 and "至少" in body.decode("utf-8")

    code, _, body = http("POST", "/api/panel/change-password",
                         body={"old": DEFAULT_PWD, "new": DEFAULT_PWD},
                         cookie=cookie)
    assert code == 400 and "默认密码" in body.decode("utf-8")


def test_change_password_needs_current_password(http):
    """拿着别人会话也必须知道当前口令才能改密。"""
    _, headers, _ = _login(http, "admin", DEFAULT_PWD)
    cookie = _cookie_of(headers)
    code, _, body = http("POST", "/api/panel/change-password",
                         body={"old": "guess-guess", "new": NEW_PWD},
                         cookie=cookie)
    assert code == 403


def test_access_does_not_depend_on_source(panel, http, monkeypatch):
    """改密之后任意来源都能登录：把「内网判定」按死成 False 也照样进。

    等价于请求从公网 / 反向代理进来——旧实现这段是 _peer_lan 把门的。
    """
    _, headers, _ = _login(http, "admin", DEFAULT_PWD)
    cookie = _cookie_of(headers)
    http("POST", "/api/panel/change-password",
         body={"old": DEFAULT_PWD, "new": NEW_PWD}, cookie=cookie)

    monkeypatch.setattr(panel.Handler, "_peer_lan", lambda self: False)
    monkeypatch.setattr(panel.Handler, "_peer_local", lambda self: False)

    _, headers, _ = _login(http, "admin", NEW_PWD)
    cookie = _cookie_of(headers)
    assert cookie

    code, _, body = http("GET", "/api/config", cookie=cookie)
    assert code == 200, "有密码保护后不该再按来源拦人：%s" % body[:200]


def test_legacy_empty_password_upgrades_to_forced_change(panel, http):
    """老配置（留空 = 免密）升级上来：默认口令生效且必须先改。"""
    (panel._etc / "desktop.conf").write_text(
        "de=tv\nuser=\nroot_login=0\naudio=1\nautostart=1\nstop_deps=1\n"
        "panel_pwd=\n", encoding="utf-8")
    panel.ensure_default_panel_cred()
    conf = panel.read_conf()
    assert conf["panel_pwd"] == panel.DEFAULT_PANEL_PWD_HASH
    assert panel.panel_pwd_matches(DEFAULT_PWD, conf["panel_pwd"])
    assert conf["panel_must_change"] == "1"
    assert conf["panel_user"] == "admin"

    code, _, body = http("GET", "/api/config")
    assert code == 401, "升级后也不再是内网免密：%s" % body[:200]


def test_blank_password_box_in_settings_keeps_current_password(panel, http):
    """设置页保存时密码框留空 = 保持原密码，不能把密码打回默认口令。

    旧语义「留空 = 免密」下空串是有效值；现在空串若当清空，用户改个音量
    就会被踢去改密页。
    """
    _, headers, _ = _login(http, "admin", DEFAULT_PWD)
    cookie = _cookie_of(headers)
    http("POST", "/api/panel/change-password",
         body={"old": DEFAULT_PWD, "new": NEW_PWD}, cookie=cookie)
    _, headers, _ = _login(http, "admin", NEW_PWD)
    cookie = _cookie_of(headers)

    code, _, body = http("POST", "/api/config", body={"panel_pwd": ""},
                         cookie=cookie)
    assert code == 200, body[:200]
    conf = panel.read_conf()
    assert panel.panel_pwd_matches(NEW_PWD, conf["panel_pwd"]), "空密码框把已设的密码清掉了"
    assert panel.panel_pwd_is_hash(conf["panel_pwd"])
    assert conf["panel_must_change"] == "0"


def test_local_tv_api_not_blocked_before_change(panel, http, monkeypatch):
    """改密前，本机回环的电视接口（/api/ai/*）不能被改密闸挡死。

    电视端没有键盘：首装未改密时把这一小撮接口挡了，语音问 AI 直接废掉。
    本机接口还要求 X-FNTV-Local 共享口令（由 local_auth 校验），这里只验证
    改密闸不会拦截已认证的本机调用。
    """
    monkeypatch.setattr(panel.local_auth, "trusted_local", lambda handler: True)
    _, headers, _ = _login(http, "admin", DEFAULT_PWD)
    cookie = _cookie_of(headers)
    code, _, body = http("GET", "/api/ai/status", cookie=cookie)
    assert code != 403, body[:200]
    assert b"must_change_password" not in body
