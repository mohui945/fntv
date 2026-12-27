"""影视TV 服务器入口：必须走 fnOS 网关，不能走 trim.media 的 8005。

真机现象（laomi / kankan 2026-12-06）：同一个账号、同一台 NAS，
kankan 的影视TV 内容丰富，laomi 本机几乎空。原因是面板把本机配置的
server 写成了 http://127.0.0.1:8005（trim.media 自己的端口）。

实测（同一 token、同一台机器）：
    127.0.0.1:8005 -> mediadb_list 1 个库（「123」，共 2 条）
    127.0.0.1:5666 -> 9 个库（「123」+ 在线扩展的热门/海量库，共 17182 条）
"""
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "app" / "server"))


def panelmod():
    import panel
    return panel


def test_gateway_base_uses_system_conf(monkeypatch, tmp_path):
    mod = panelmod()
    conf = tmp_path / "network_gateway_setting.conf"
    conf.write_text(json.dumps({"schema": {"http": {"port": 8899}}}), encoding="utf-8")
    monkeypatch.setattr(mod, "fnos_web_gateway_base", mod.fnos_web_gateway_base)
    real_open = open

    def fake_open(path, *a, **kw):
        if str(path) == "/usr/trim/etc/network_gateway_setting.conf":
            return real_open(conf, *a, **kw)
        return real_open(path, *a, **kw)

    monkeypatch.setattr("builtins.open", fake_open)
    assert mod.fnos_web_gateway_base() == "http://127.0.0.1:8899"


def test_gateway_base_falls_back_to_5666(monkeypatch):
    mod = panelmod()

    def boom(*a, **kw):
        raise OSError("no conf")

    monkeypatch.setattr("builtins.open", boom)
    assert mod.fnos_web_gateway_base() == "http://127.0.0.1:5666"


def test_is_legacy_media_port():
    mod = panelmod()
    for url, expect in {
        "http://127.0.0.1:8005": True,
        "http://localhost:8005/": True,
        "127.0.0.1:8005": True,
        "http://127.0.0.1:5666": False,
        "http://192.0.2.4:5666": False,
        "http://192.168.5.17:8005": False,
        "": False,
    }.items():
        assert mod._is_legacy_media_port(url) is expect, url


def _run_write(mod, monkeypatch, tmp_path, existing, conf=None):
    home = tmp_path / "home"
    home.mkdir()
    values = {"user": "tester", "nas_user": "u", "nas_pass": "p"}
    values.update(conf or {})
    monkeypatch.setattr(mod, "read_conf", lambda: values)
    monkeypatch.setattr(mod, "user_home", lambda user: str(home))
    monkeypatch.setattr(mod, "fnos_web_gateway_base",
                        lambda: "http://127.0.0.1:5666")
    monkeypatch.setattr(mod, "log", lambda *a: None)
    monkeypatch.setattr(mod, "atomic_write",
                        lambda path, body, mode=0o644:
                        (pathlib.Path(path).parent.mkdir(parents=True, exist_ok=True),
                         pathlib.Path(path).write_text(body, encoding="utf-8"))[1])
    # 绕过 chown/chmod（测试环境不是 root 也没这个用户）
    monkeypatch.setattr(mod, "pwd", type("P", (), {"getpwnam": staticmethod(
        lambda u: type("E", (), {"pw_uid": 0, "pw_gid": 0})())}))
    monkeypatch.setattr(mod.os, "chown", lambda *a: None, raising=False)
    monkeypatch.setattr(mod.os, "chmod", lambda *a, **kw: None, raising=False)
    path = home / ".config" / "fn-media-tv" / "config.json"
    if existing is not None:
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(existing), encoding="utf-8")
    assert mod._write_media_tv_user_config() is True
    return json.loads(path.read_text(encoding="utf-8"))


def test_empty_config_gets_gateway(tmp_path, monkeypatch):
    mod = panelmod()
    data = _run_write(mod, monkeypatch, tmp_path, None)
    assert data["server"] == "http://127.0.0.1:5666"


def test_legacy_8005_is_upgraded_to_gateway(tmp_path, monkeypatch):
    mod = panelmod()
    # 旧配置带账号/token；升级只改 server，保留应用自己的账号与 token，
    # 即使面板相册账号不同也不覆盖。
    data = _run_write(mod, monkeypatch, tmp_path,
                      {"server": "http://127.0.0.1:8005", "username": "u",
                       "password": "p", "token": "tk"},
                      {"nas_user": "album_user", "nas_pass": "album_pass"})
    assert data["server"] == "http://127.0.0.1:5666"
    assert data["username"] == "u"
    assert data["password"] == "p"
    assert data["token"] == "tk"


def test_album_credentials_do_not_populate_media_account(tmp_path, monkeypatch):
    """相册账号只写相册，不能串写影视TV 的账号/密码/token（2.7.270）。"""
    mod = panelmod()
    data = _run_write(mod, monkeypatch, tmp_path, None,
                      {"nas_user": "album_user", "nas_pass": "album_pass"})
    assert data["username"] == ""
    assert data["password"] == ""
    assert data["token"] == ""


def test_user_set_remote_server_is_kept(tmp_path, monkeypatch):
    mod = panelmod()
    data = _run_write(mod, monkeypatch, tmp_path,
                      {"server": "http://192.0.2.4:5666", "token": "tk"})
    assert data["server"] == "http://192.0.2.4:5666"
