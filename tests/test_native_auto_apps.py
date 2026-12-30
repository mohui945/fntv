#!/usr/bin/env python3
# coding: utf-8
"""第二页只支持原生应用：已安装原生应用自动进清单，面板不再手工管理入口。

用户规格（2026-12-28）：
- 「全部应用（电视上的第二页）」不再支持非原生，旧网页条目直接丢弃；
- 已安装应用中心里带 target/bin/*-run 的原生应用自动出现在第二页；
- 面板不再保留全部应用的手动增删/添加已安装应用/添加原生应用入口。
"""
import json
import os
import sys
import tempfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app", "server"))
sys.path.insert(0, os.path.join(ROOT, "app", "lib"))


def _load_panel():
    tmp = tempfile.mkdtemp(prefix="native-auto-panel-")
    os.environ["TRIM_PKGVAR"] = os.path.join(tmp, "var", "fnos-desktop")
    os.environ["TRIM_PKGETC"] = os.path.join(tmp, "etc", "fnos-desktop")
    os.makedirs(os.environ["TRIM_PKGVAR"], exist_ok=True)
    os.makedirs(os.environ["TRIM_PKGETC"], exist_ok=True)
    import panel
    return panel


panel = _load_panel()


@pytest.fixture()
def env(tmp_path, monkeypatch):
    etc = tmp_path / "etc" / "fnos-desktop"
    etc.mkdir(parents=True)
    assets = tmp_path / "assets"
    assets.mkdir()
    conf = etc / "tv_apps.json"
    monkeypatch.setattr(panel, "TV_APPS_CONF", str(conf))
    monkeypatch.setattr(panel, "TV_ASSETS_DIR", str(assets))
    monkeypatch.setattr(panel, "sync_tv_conf_mirror", lambda *a, **k: None)
    monkeypatch.setattr(panel, "log", lambda *a, **k: None)
    monkeypatch.setattr(panel, "discover_installed_apps", lambda: [])
    return conf


def _read(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _seed_defaults(conf):
    data = panel.default_tv_apps()
    conf.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                    encoding="utf-8")


def test_sync_auto_adds_installed_native_and_drops_non_native(env, monkeypatch):
    _seed_defaults(env)
    data = _read(env)
    data["apps"].append({"name": "文件管理", "url": "http://127.0.0.1:8768/"})
    env.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(panel, "discover_installed_apps", lambda: [
        {"name": "红果TV", "type": "native",
         "cmd": "/var/apps/hongguotv/target/bin/fn-hongguo-tv-run"},
        {"name": "光鸭云盘", "url": "http://127.0.0.1:8767/"},
    ])

    panel.sync_new_apps_into_conf()

    after = _read(env)
    names = [a["name"] for a in after["apps"]]
    assert names == ["影视TV", "直播", "相册", "音乐TV", "文件管理器", "红果TV"]
    assert all(a.get("type") == "native" for a in after["apps"])
    assert next(a for a in after["apps"] if a["name"] == "红果TV")["added_by"] == "auto"


def test_sync_removes_auto_entry_after_uninstall(env, monkeypatch):
    _seed_defaults(env)
    fake = [{"name": "红果TV", "type": "native",
             "cmd": "/var/apps/hongguotv/target/bin/fn-hongguo-tv-run"}]
    monkeypatch.setattr(panel, "discover_installed_apps", lambda: list(fake))
    panel.sync_new_apps_into_conf()
    assert "红果TV" in [a["name"] for a in _read(env)["apps"]]

    # 应用卸载：扫描不到它，自动条目下一次同步回收，内置默认项保留
    monkeypatch.setattr(panel, "discover_installed_apps", lambda: [])
    panel.sync_new_apps_into_conf()
    names = [a["name"] for a in _read(env)["apps"]]
    assert names == ["影视TV", "直播", "相册", "音乐TV", "文件管理器"]


def test_native_catalog_dedupes_by_name_and_cmd(env, monkeypatch):
    apps = panel.default_tv_app_entries()
    monkeypatch.setattr(panel, "discover_installed_apps", lambda: [
        {"name": "影视TV", "type": "native", "cmd": "/usr/local/bin/other"},
        {"name": "红果TV", "type": "native",
         "cmd": "/var/apps/hongguotv/target/bin/fn-hongguo-tv-run"},
        {"name": "红果TV 重复", "type": "native",
         "cmd": "/var/apps/hongguotv/target/bin/fn-hongguo-tv-run"},
    ])
    got = panel.native_catalog(apps)
    names = [a["name"] for a in got]
    assert names == ["影视TV", "直播", "相册", "音乐TV", "文件管理器", "红果TV"]


def test_get_tv_apps_returns_native_only_and_is_read_only(env, monkeypatch):
    _seed_defaults(env)
    data = _read(env)
    data["apps"].append({"name": "文件管理", "url": "http://127.0.0.1:8768/"})
    env.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(panel, "discover_installed_apps", lambda: [
        {"name": "红果TV", "type": "native",
         "cmd": "/var/apps/hongguotv/target/bin/fn-hongguo-tv-run"},
    ])
    tv_mod = panel._PARTS["panel_routes_tv"]

    class Dummy(tv_mod.TVRoutesMixin):
        def _json(self, obj, code=200):
            self.resp, self.code = obj, code

    d = Dummy()
    before = os.stat(env).st_mtime_ns
    d._get_tv_apps()
    assert d.code == 200 and d.resp["ok"]
    names = [a["name"] for a in d.resp["apps"]]
    assert names == ["影视TV", "直播", "相册", "音乐TV", "文件管理器", "红果TV"]
    assert all(a["type"] == "native" for a in d.resp["apps"])
    assert os.stat(env).st_mtime_ns == before, "GET 不能写 tv_apps.json"


def test_post_tv_apps_only_saves_home_and_ignores_submitted_apps(env, monkeypatch):
    _seed_defaults(env)
    monkeypatch.setattr(panel, "discover_installed_apps", lambda: [
        {"name": "红果TV", "type": "native",
         "cmd": "/var/apps/hongguotv/target/bin/fn-hongguo-tv-run"},
    ])
    tv_mod = panel._PARTS["panel_routes_tv"]

    class Dummy(tv_mod.TVRoutesMixin):
        def _json(self, obj, code=200):
            self.resp, self.code = obj, code

    d = Dummy()
    # 旧页面/脚本试图塞回非原生条目与任意命令：一律不采信
    d._post_tv_apps(data={
        "home": ["影视TV", "红果TV", "文件管理"],
        "apps": [{"name": "文件管理", "url": "http://127.0.0.1:8768/"},
                 {"name": "恶意", "type": "native", "cmd": "/tmp/evil"}],
    })
    assert d.code == 200 and d.resp["ok"]
    after = _read(env)
    names = [a["name"] for a in after["apps"]]
    assert names == ["影视TV", "直播", "相册", "音乐TV", "文件管理器", "红果TV"]
    assert "恶意" not in names and "文件管理" not in names
    assert after["home"] == ["影视TV", "红果TV"]


def test_panel_static_has_no_all_apps_management_entry():
    src = open(os.path.join(ROOT, "app", "server", "panel_static.py"),
               encoding="utf-8").read()
    assert "homeSlots" in src and "homeSave" in src
    for gone in ("全部应用（电视上的第二页）", "listApps", "addSel",
                 "natName", "natCmd", "natAdd", "tvAdd", "tvAppSave",
                 "renderList", "loadInstalled", "/api/installed-apps"):
        assert gone not in src, gone


def test_native_tv_runner_falls_back_to_target_tv(tmp_path):
    """光鸭云盘 TV 的原生启动器在 target/tv/gy-tv-run，不在 target/bin。"""
    run = tmp_path / "guangyapan-tv" / "target" / "tv" / "gy-tv-run"
    run.parent.mkdir(parents=True)
    run.write_text("#!/bin/sh\n", encoding="utf-8")
    run.chmod(0o755)
    got = panel._native_tv_runner("guangyapan-tv", base_root=str(tmp_path))
    assert got == str(run)


def test_migrate_native_entries_keeps_pos_for_non_builtin_native_client(tmp_path):
    """升级迁移时，光鸭云盘等非内置网页入口匹配原生客户端后保留钉位。"""
    conf = tmp_path / "tv_apps.json"
    conf.write_text(json.dumps({
        "home": ["相册", "光鸭云盘"],
        "apps": [
            {"name": "相册", "url": "http://127.0.0.1:8766/", "icon": "photos.png",
             "pos": [1, 2], "added_by": "default"},
            {"name": "光鸭云盘", "url": "http://127.0.0.1:8767/app/guangyapan-tv/",
             "icon": "guangya.png", "pos": [4, 2], "added_by": "user"},
            {"name": "孤儿网页", "url": "http://127.0.0.1:9999/"},
        ],
    }, ensure_ascii=False), encoding="utf-8")

    def write(path, text, **_kw):
        open(path, "w", encoding="utf-8").write(text)

    changed = panel.migrate_native_entries(
        default_entries=panel.default_tv_app_entries(), conf_path=str(conf),
        write_fn=write, on_saved=lambda: None, log_fn=lambda _s: None,
        discover=lambda: [{"name": "光鸭云盘", "type": "native",
                           "cmd": "/var/apps/guangyapan-tv/target/tv/gy-tv-run"}])
    assert changed == 3
    got = _read(conf)
    apps = {a["name"]: a for a in got["apps"]}
    assert list(apps) == ["相册", "光鸭云盘"]
    assert apps["相册"]["type"] == "native" and apps["相册"]["cmd"].endswith("fnos-tv-album-native")
    assert apps["相册"]["pos"] == [1, 2]
    assert apps["光鸭云盘"]["type"] == "native"
    assert apps["光鸭云盘"]["cmd"].endswith("/target/tv/gy-tv-run")
    assert apps["光鸭云盘"]["pos"] == [4, 2]
    assert apps["光鸭云盘"]["icon"] == "guangya.png"
    assert apps["光鸭云盘"]["added_by"] == "user"
