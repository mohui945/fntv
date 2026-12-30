#!/usr/bin/env python3
# coding: utf-8
"""面板密码安全回归：应用中心不再能改密/回显，本地只存 PBKDF2 哈希。"""
from __future__ import annotations

import http.client
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app" / "server"))
import panel  # noqa: E402


def _wizard_items(rel):
    data = json.loads((ROOT / rel).read_text(encoding="utf-8"))
    return [it for step in data for it in step.get("items", [])]


def test_appcenter_wizards_do_not_collect_panel_password():
    """应用中心会可逆保存并明文回显向导字段，所以不允许再出现面板密码项。"""
    for rel in ("wizard/config", "wizard/install"):
        items = _wizard_items(rel)
        assert not [it for it in items if it.get("field") == "wizard_panel_pwd"]
        assert not [it for it in items if it.get("type") == "password"]


def test_callbacks_never_forward_wizard_password():
    cfg = (ROOT / "cmd" / "config_callback").read_text(encoding="utf-8")
    ins = (ROOT / "cmd" / "install_callback").read_text(encoding="utf-8")
    upg = (ROOT / "cmd" / "upgrade_callback").read_text(encoding="utf-8")
    init = (ROOT / "cmd" / "config_init").read_text(encoding="utf-8")
    assert "--keep-pwd" in cfg and "--panel-pwd-stdin" not in cfg
    assert "--panel-pwd-stdin" not in ins
    assert "conf_get panel_pwd" not in ins
    assert "--keep-pwd" in upg and '--panel-pwd ""' not in upg
    assert "${wizard_panel_pwd" not in init
    # 合规：不再直接读写应用中心内部数据库/表，回调里也不能残留 psql 清理步骤
    for rel in ("cmd/install_callback", "cmd/upgrade_callback",
                "cmd/config_callback", "cmd/main"):
        body = (ROOT / rel).read_text(encoding="utf-8")
        assert "psql" not in body and "app_env" not in body
    assert not (ROOT / "cmd" / "scrub_appcenter_pwd.sh").exists()


def test_config_callback_ignores_wizard_password_and_keeps_existing(tmp_path):
    """即使旧版应用中心缓存还提交 wizard_panel_pwd，设置保存也不得改密。"""
    etc = tmp_path / "etc" / "fnos-desktop"
    var = tmp_path / "var" / "fnos-desktop"
    etc.mkdir(parents=True)
    var.mkdir(parents=True)
    conf_path = etc / "desktop.conf"
    conf_path.write_text(
        "version=2.7.119\nde=tv\nuser=\nroot_login=0\naudio=1\n"
        "autostart=1\nstop_deps=1\npanel_user=admin\n"
        "panel_pwd=ExistingPass9\npanel_must_change=0\n",
        encoding="utf-8")
    env = dict(os.environ, TRIM_APPDEST=str(ROOT / "app"),
               TRIM_PKGETC=str(etc), TRIM_PKGVAR=str(var),
               wizard_user="", wizard_root_login="0", wizard_audio="1",
               wizard_autostart="1", wizard_stop_deps="1",
               wizard_panel_pwd="EvilPass123")
    proc = subprocess.run(["bash", str(ROOT / "cmd" / "config_callback")],
                          env=env, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    raw = conf_path.read_text(encoding="utf-8")
    assert "ExistingPass9" not in raw, "明文面板密码仍落在 desktop.conf"
    assert "EvilPass123" not in raw, "应用中心运行设置改掉了面板密码"
    # 用独立模块按同样的路径读回，避免 pytest 进程里 panel.CONF_PATH 干扰。
    saved = dict(panel.DEFAULTS)
    for line in raw.splitlines():
        if "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1)
            saved[k.strip()] = v.strip()
    assert panel.panel_pwd_is_hash(saved["panel_pwd"])
    assert panel.panel_pwd_matches("ExistingPass9", saved["panel_pwd"])
    assert not panel.panel_pwd_matches("EvilPass123", saved["panel_pwd"])


def test_password_hash_is_salted_and_non_plaintext():
    h1 = panel.hash_panel_pwd("Passw0rd!2026")
    h2 = panel.hash_panel_pwd("Passw0rd!2026")
    assert h1.startswith(panel.PANEL_PWD_HASH_SCHEME + "$")
    assert "Passw0rd!2026" not in h1
    assert h1 != h2, "相同密码每次应使用随机盐"
    assert panel.panel_pwd_matches("Passw0rd!2026", h1)
    assert panel.panel_pwd_matches("Passw0rd!2026", h2)
    assert not panel.panel_pwd_matches("wrong-password", h1)
    assert panel.panel_pwd_matches("123456789", panel.DEFAULT_PANEL_PWD_HASH)


@pytest.fixture()
def panel_env(tmp_path, monkeypatch):
    etc = tmp_path / "fnos-desktop"
    etc.mkdir()
    conf = etc / "desktop.conf"
    monkeypatch.setattr(panel, "CONF_PATH", str(conf))
    monkeypatch.setattr(panel, "PKGETC", str(etc))
    monkeypatch.setattr(panel, "apply_album_creds", lambda _c: True)
    monkeypatch.setattr(panel, "ensure_lightdm", lambda *a, **k: None)
    monkeypatch.setattr(panel, "apply_autostart", lambda *a, **k: None)
    monkeypatch.setattr(panel, "sync_tv_conf_mirror", lambda *a, **k: None)
    panel.TOKENS.clear()
    yield conf
    panel.TOKENS.clear()


def test_panel_change_password_requires_current_and_stores_hash(panel_env):
    """面板内改密：必须当前密码正确，新密码只以哈希落盘。"""
    panel.ensure_default_panel_cred()
    srv = panel.ThreadingHTTPServer(("127.0.0.1", 0), panel.Handler)
    srv.daemon_threads = True
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    port = srv.server_address[1]

    def call(method, path, body=None, cookie=None, form=False):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        headers = {}
        payload = None
        if form:
            payload = str(body).encode("utf-8")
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
        code, headers, _ = call("POST", "/login", "u=admin&p=123456789", form=True)
        assert code == 302
        cookie = (headers.get("Set-Cookie") or "").split(";")[0]
        assert cookie

        code, _, body = call("POST", "/api/panel/change-password",
                             {"old": "wrong-old", "new": "NewPassw0rd!"},
                             cookie=cookie)
        assert code == 403 and json.loads(body)["ok"] is False

        code, headers, body = call("POST", "/api/panel/change-password",
                                   {"old": "123456789", "new": "NewPassw0rd!"},
                                   cookie=cookie)
        assert code == 200 and json.loads(body)["ok"] is True
        assert json.loads(body).get("relogin") is True
        # 改密成功后不续登：清掉 Cookie，且响应不换发可用 token
        assert "Max-Age=0" in (headers.get("Set-Cookie") or "")
        assert panel.panel_pwd_is_hash(panel.read_conf()["panel_pwd"])
        # 旧登录态立刻失效（当前页也会被前端踢回登录页）
        code, _, _ = call("GET", "/api/config", cookie=cookie)
        assert code == 401
        raw = panel_env.read_text(encoding="utf-8")
        assert "NewPassw0rd!" not in raw
        assert panel.panel_pwd_matches("NewPassw0rd!", panel.read_conf()["panel_pwd"])

        # 新密码可以登录，旧默认密码不行
        code, headers, body = call("POST", "/login", "u=admin&p=123456789", form=True)
        assert code == 200 and "账号或密码不正确" in body.decode("utf-8")
        code, headers, _ = call("POST", "/login", "u=admin&p=NewPassw0rd!", form=True)
        assert code == 302 and "set-password" not in (headers.get("Location") or "")
    finally:
        srv.shutdown()
        srv.server_close()


def test_panel_page_script_is_syntactically_valid():
    """主面板内联脚本必须能通过 JS 解析（2.7.118 曾因 Python 字符串里
    未转义的换行导致整个页面脚本 SyntaxError，页面只剩标签栏）。"""
    import re
    import shutil
    import subprocess

    import panel_static
    scripts = re.findall(r"<script[^>]*>(.*?)</script>", panel_static.PAGE, re.S)
    assert scripts
    node = shutil.which("node")
    if not node:
        return
    for js in scripts:
        proc = subprocess.run([node, "--check"], input=js, text=True,
                              capture_output=True)
        assert proc.returncode == 0, proc.stderr


def test_remote_device_inline_onclick_quotes_are_html_escaped():
    """2.7.225 的遥控设备管理把 \' 写进 Python 三引号，渲染成 JS 后
    变成 onclick="saveRdGroup(''+esc(...)+'')"，整段页面脚本直接 SyntaxError。
    这几个动态参数的内联事件必须用 HTML 实体包住 JS 单引号。"""
    import panel_static

    page = panel_static.PAGE
    for name in ("saveRdGroup", "delRdGroup", "saveRdDev", "delRdDev"):
        assert 'onclick="%s(&#39;' % name in page
        assert "%s(''+esc(" % name not in page


def test_panel_page_has_dedicated_password_change_entry():
    """面板设置页提供需当前密码的独立改密入口，通用保存不再带 panel_pwd。"""
    import panel_static

    page = panel_static.PAGE
    assert 'id="pwdOld"' in page and 'id="pwdNew"' in page and 'id="pwdNew2"' in page
    assert 'id="btnPwdChange"' in page
    assert "/api/panel/change-password" in page
    assert "panel_pwd:$('pwd')" not in page
    assert 'id="pwd"' not in page


def test_change_password_does_not_issue_new_token():
    """2.7.130：改密接口不得自动换发新 token，否则当前页仍是登录态。"""
    import inspect
    import panel
    src = inspect.getsource(panel.Handler._post_change_password)
    assert "_issue_token" not in src
    assert "Max-Age=0" in src
    import panel_static
    assert "location.href=(window._ftvP||function(u){return u})('/login')" in panel_static.PAGE
    assert "location.href=PFX+'/login'" in panel_static.FORCE_PWD_PAGE


def test_login_and_force_pwd_pages_are_mobile_friendly():
    """2.7.131：手机 WebView 登录页必须有 viewport 且宽度自适应，输入框够大。"""
    import panel_static
    for page in (panel_static.LOGIN_PAGE, panel_static.FORCE_PWD_PAGE):
        assert 'name="viewport"' in page
        assert "width=device-width" in page
        assert "width:min(" in page
        assert "min-height:44px" in page and "font-size:16px" in page
