# coding: utf-8
"""文件管理器 NAS 登录（fnos_files_api）隔离测试。"""
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app", "server"))

import fnos_files_api as api  # noqa: E402


@pytest.fixture()
def session_file(tmp_path, monkeypatch):
    path = tmp_path / "session.json"
    monkeypatch.setenv("FNOS_TV_FILES_SESSION", str(path))
    return path


def test_normalize_server():
    assert api.normalize_server("192.168.5.25") == "http://192.168.5.25:5666"
    assert api.normalize_server("192.168.5.25:5667") == "http://192.168.5.25:5667"
    assert api.normalize_server("http://nas:5666/v/") == "http://nas:5666"
    assert api.normalize_server("https://nas:5667") == "https://nas:5667"
    assert api.normalize_server("") == ""


def test_virtual_path_mapping_and_rejects():
    root = "vol1/1000"
    assert api.to_virtual_path(root) == "fnfile:vol1/1000"
    assert api.virtual_to_rel("fnfile:vol1/1000", root) == root
    assert api.virtual_to_rel("fnfile:vol1/1000/Photos/a.jpg", root) == \
        "vol1/1000/Photos/a.jpg"
    assert api.virtual_to_rel("fnfile:vol1/1001/secret", root) is None
    assert api.virtual_to_rel("fnfile:vol1/1000/../1001/x", root) is None
    assert api.virtual_to_rel("fnfile:vol1/1000/.ssh/id_rsa", root) is None
    assert api.virtual_to_rel("/vol1/1000", root) is None
    assert api.is_remote_path("fnfile:vol1/1000")
    assert not api.is_remote_path("/vol1/1000")


def test_virtual_path_mapping_accepts_multiple_roots():
    roots = ["vol1/1000", "vol00/HIKSEMI"]
    assert api.virtual_to_rel("fnfile:vol00/HIKSEMI", roots) == "vol00/HIKSEMI"
    assert api.virtual_to_rel("fnfile:vol00/HIKSEMI/ventoy/a.txt", roots) == \
        "vol00/HIKSEMI/ventoy/a.txt"
    assert api.virtual_to_rel("fnfile:vol00/HIKSEMI_1", roots) is None
    assert api.virtual_to_rel("fnfile:vol1/1001/x", roots) is None
    # 未登录个人根路径仍可按第一根正常解析
    assert api.virtual_to_rel("fnfile:", roots) == "vol1/1000"


def test_list_remote_allows_external_root_and_rejects_others(session_file, monkeypatch):
    api.save_session({
        "server": "http://nas:5666", "username": "u", "password": "p",
        "cookie": "ost=x", "secret": "MDEyMzQ1Njc4OWFiY2RlZg==",
        "root_rel": "vol1/1000",
    })
    calls = []

    async def fake_ls(session, rel):
        calls.append(rel)
        return {"result": "succ", "files": [
            {"name": "ventoy", "dir": 1, "uid": 1000, "v": 1},
        ]}

    monkeypatch.setattr(api, "_file_ls_async", fake_ls)
    roots = ["vol1/1000", "vol00/HIKSEMI"]
    entries = api.list_remote("fnfile:vol00/HIKSEMI", roots=roots)
    assert calls == ["vol00/HIKSEMI"]
    assert entries[0]["path"] == "fnfile:vol00/HIKSEMI/ventoy"
    with pytest.raises(api.FileSessionError):
        api.list_remote("fnfile:vol00/HIKSEMI_1", roots=roots)
    with pytest.raises(api.FileSessionError):
        api.list_remote("fnfile:vol1/1001/secret", roots=roots)


def test_login_saves_and_logout_keeps_account(session_file, monkeypatch):
    async def fake_login_main(server, username, password, timeout=15.0):
        assert server == "http://192.168.5.25:5666"
        assert username == "mohui945"
        assert password == "pw"
        return 1000, "ticket", b"0123456789abcdef", "ost=abc; osrt=def"

    monkeypatch.setattr(api, "_login_main", fake_login_main)
    monkeypatch.setattr(api, "_probe_root_rel", lambda data, timeout=15.0: "vol1/1000")
    st = api.login("192.168.5.25", "mohui945", "pw")
    assert st["logged_in"] is True
    assert st["has_password"] is True
    assert st["server"] == "http://192.168.5.25:5666"
    saved = json.loads(session_file.read_text(encoding="utf-8"))
    assert saved["root_rel"] == "vol1/1000"
    assert saved["cookie"] == "ost=abc; osrt=def"
    assert saved["password"] == "pw"
    assert oct(os.stat(session_file).st_mode & 0o777) == "0o600"

    st2 = api.logout()
    assert st2["logged_in"] is False
    assert st2["has_password"] is True
    saved2 = json.loads(session_file.read_text(encoding="utf-8"))
    assert saved2["cookie"] == "" and saved2["secret"] == ""
    assert saved2["username"] == "mohui945" and saved2["password"] == "pw"


def test_login_blank_password_reuses_saved(session_file, monkeypatch):
    seen = []

    async def fake_login_main(server, username, password, timeout=15.0):
        seen.append(password)
        return 1000, "ticket", b"0123456789abcdef", "ost=abc"

    monkeypatch.setattr(api, "_login_main", fake_login_main)
    monkeypatch.setattr(api, "_probe_root_rel", lambda data, timeout=15.0: "vol1/1000")
    api.login("192.168.5.25", "mohui945", "pw")
    api.login("192.168.5.25", "mohui945", "")
    assert seen == ["pw", "pw"]
    with pytest.raises(api.FileSessionError):
        api.login("192.168.5.25", "someone-else", "")


def test_list_remote_builds_virtual_entries(session_file, monkeypatch):
    api.save_session({
        "server": "http://nas:5666", "username": "u", "password": "p",
        "cookie": "ost=x", "secret": "MDEyMzQ1Njc4OWFiY2RlZg==",
        "root_rel": "vol1/1000",
    })
    calls = []

    async def fake_ls(session, rel):
        calls.append(rel)
        return {"result": "succ", "files": [
            {"name": ".hidden", "dir": 1, "uid": 1000, "v": 1},
            {"name": "Photos", "dir": 1, "uid": 1000, "v": 1, "mtim": 11},
            {"name": "clip.mp4", "size": "123", "mtim": 12},
        ]}

    monkeypatch.setattr(api, "_file_ls_async", fake_ls)
    entries = api.list_remote("")
    assert calls == ["vol1/1000"]
    assert [e["name"] for e in entries] == ["Photos", "clip.mp4"]
    assert entries[0]["path"] == "fnfile:vol1/1000/Photos"
    assert entries[0]["kind"] == "dir" and entries[0]["dir"] is True
    assert entries[1]["kind"] == "video" and entries[1]["size"] == 123
    assert entries[1]["path"] == "fnfile:vol1/1000/clip.mp4"

    sub = api.list_remote("fnfile:vol1/1000/Photos")
    assert calls[-1] == "vol1/1000/Photos"
    assert sub
    with pytest.raises(api.FileSessionError):
        api.list_remote("fnfile:vol1/1001")


def test_list_remote_relogins_on_expired_token(session_file, monkeypatch):
    api.save_session({
        "server": "http://nas:5666", "username": "u", "password": "p",
        "cookie": "ost=old", "secret": "MDEyMzQ1Njc4OWFiY2RlZg==",
        "root_rel": "vol1/1000",
    })
    calls = []

    async def fake_ls(session, rel):
        calls.append(session.get("cookie"))
        if session.get("cookie") == "ost=old":
            raise api.AuthExpired("expired")
        return {"result": "succ", "files": [{"name": "ok.txt", "size": 1}]}

    async def fake_login_main(server, username, password, timeout=15.0):
        return 1000, "ticket2", b"0123456789abcdef", "ost=new"

    monkeypatch.setattr(api, "_file_ls_async", fake_ls)
    monkeypatch.setattr(api, "_login_main", fake_login_main)
    monkeypatch.setattr(api, "_probe_root_rel", lambda data, timeout=15.0: "vol1/1000")
    entries = api.list_remote("")
    assert calls == ["ost=old", "ost=new"]
    assert [e["name"] for e in entries] == ["ok.txt"]
    assert api.load_session()["cookie"] == "ost=new"


def test_auth_failure_recognizes_invalid_token_errno():
    assert api._is_auth_failure(135168, "无效的凭证")
    assert api._is_auth_failure(135168, "")
    assert api._is_auth_failure(401, "")
    assert api._is_auth_failure(65534, "")
    assert api._is_auth_failure(None, "invalid token")
    assert not api._is_auth_failure(4101, "目录访问失败")


def test_download_url_requires_logged_in(session_file):
    with pytest.raises(api.AuthExpired):
        api.remote_download_url("vol1/1000/a.mp4")