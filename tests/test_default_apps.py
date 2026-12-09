"""电视清单的默认内容与老清单收敛。

精简版只认三件事：默认就是相册/直播/影视TV；老清单升级时收敛一次并留备份；
之后扫描不再往清单里加东西（新装应用必须在面板手动添加才出现在电视上）。

真机背景：老版本靠 discover 把 /var/apps 里所有能打开的应用塞进清单，
一年的升级攒下来 36 条，首页被自动补齐成 5 个（音乐TV/红果TV/相册/文件管理/直播），
用户想清都清不掉。
"""
import json
import os
import sys
import tempfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app", "server"))


def _load_panel():
    tmp = tempfile.mkdtemp(prefix="default-apps-panel-")
    os.environ["TRIM_PKGVAR"] = os.path.join(tmp, "var", "fnos-desktop")
    os.environ["TRIM_PKGETC"] = os.path.join(tmp, "etc", "fnos-desktop")
    os.makedirs(os.environ["TRIM_PKGVAR"], exist_ok=True)
    os.makedirs(os.environ["TRIM_PKGETC"], exist_ok=True)
    import panel
    return panel


panel = _load_panel()


@pytest.fixture()
def conf_env(tmp_path, monkeypatch):
    etc = tmp_path / "etc" / "fnos-desktop"
    etc.mkdir(parents=True)
    logs = []
    monkeypatch.setattr(panel, "TV_APPS_CONF", str(etc / "tv_apps.json"))
    monkeypatch.setattr(panel, "sync_tv_conf_mirror", lambda *a, **k: None)
    monkeypatch.setattr(panel, "log", logs.append)
    return etc / "tv_apps.json", logs


def test_default_is_three_apps():
    d = panel.default_tv_apps()
    assert [a["name"] for a in d["apps"]] == ["影视TV", "直播", "相册"]
    assert d["home"] == ["影视TV", "直播", "相册"]
    assert d["schema"] == panel.TV_APPS_SCHEMA
    # 原生入口必须带 cmd，否则启动器当网页打开是空白页
    by = {a["name"]: a for a in d["apps"]}
    assert by["影视TV"].get("type") == "native" and by["影视TV"].get("cmd")
    assert by["直播"].get("type") == "native" and by["直播"].get("cmd")
    assert by["相册"].get("url")


def test_fresh_install_writes_three(conf_env):
    path, logs = conf_env
    panel.ensure_tv_apps_conf()
    data = json.load(open(path, encoding="utf-8"))
    assert [a["name"] for a in data["apps"]] == ["影视TV", "直播", "相册"]
    assert any("默认三个应用" in m for m in logs)


def test_old_catalog_is_collapsed_once_with_backup(conf_env):
    """老清单（没有 schema 字段）升级后只剩三个，且整份备份还在。"""
    path, logs = conf_env
    old = {
        "nas_url": "",
        "hwaccel": True,
        "home": ["音乐tv", "红果TV", "相册", "文件管理", "直播"],
        "apps": [
            {"name": "音乐tv", "type": "native", "cmd": "/usr/local/apps/@appcenter/fn-music-tv/bin/x"},
            {"name": "红果TV", "type": "native", "cmd": "/vol1/@appcenter/hongguotv/bin/x"},
            {"name": "影视TV", "type": "native", "cmd": panel.MEDIA_TV_RUN, "icon": "media.png"},
            {"name": "直播", "type": "native", "cmd": panel.LIVE_NATIVE_RUN, "icon": "live.png"},
            {"name": "相册", "url": "http://127.0.0.1:8766/", "icon": "photos.png"},
            {"name": "文件管理", "url": "http://127.0.0.1:8768/"},
            {"name": "光鸭云盘", "url": "http://127.0.0.1:8767/app/guangyapan-tv/"},
            {"name": "百度网盘", "url": "{nas}/app-baidu-netdisk?ver=0.0.1"},
            {"name": "桌面面板", "url": "http://127.0.0.1:18620/"},
        ],
    }
    path.write_text(json.dumps(old, ensure_ascii=False, indent=2), encoding="utf-8")

    panel.ensure_tv_apps_conf()

    data = json.load(open(path, encoding="utf-8"))
    assert [a["name"] for a in data["apps"]] == ["影视TV", "直播", "相册"]
    assert data["home"] == ["影视TV", "直播", "相册"]
    assert data["schema"] == panel.TV_APPS_SCHEMA
    bak = json.load(open(str(path) + ".v1.bak", encoding="utf-8"))
    assert len(bak["apps"]) == 9, "备份必须是整份老清单，一条不丢"
    assert any("收敛为默认三个应用" in m for m in logs)
    assert any("老清单已备份" in m for m in logs)


def test_migration_runs_once_and_keeps_user_added(conf_env):
    """迁移过的清单不再动：用户手动加的应用必须留着。"""
    path, _logs = conf_env
    mine = {
        "schema": panel.TV_APPS_SCHEMA,
        "slim_migrated": True,
        "nas_url": "", "hwaccel": True,
        "home": ["影视TV", "百度网盘"],
        "apps": [{"name": "影视TV", "type": "native", "cmd": panel.MEDIA_TV_RUN},
                 {"name": "百度网盘", "url": "{nas}/app-baidu-netdisk?ver=0.0.1"}],
    }
    path.write_text(json.dumps(mine, ensure_ascii=False), encoding="utf-8")

    panel.ensure_tv_apps_conf()

    after = json.load(open(path, encoding="utf-8"))
    assert [a["name"] for a in after["apps"]] == ["影视TV", "百度网盘"]
    assert after["home"] == ["影视TV", "百度网盘"]
    assert not os.path.exists(str(path) + ".v1.bak"), "已迁移过的清单不该再备份"


def test_schema_written_by_save_does_not_block_migration(conf_env):
    """真机 2.3.0 事故：同步先写盘带上了 schema=2，迁移就以为做过了，
    结果装完清单还是 38 条。判定必须看独立的 slim_migrated 标记。"""
    path, logs = conf_env
    stuck = {
        "schema": panel.TV_APPS_SCHEMA,          # 已经被写过，但没有迁移标记
        "nas_url": "", "hwaccel": True,
        "home": ["音乐tv", "红果TV", "相册"],
        "apps": [{"name": "音乐tv", "type": "native", "cmd": "/tmp/x"},
                 {"name": "红果TV", "type": "native", "cmd": "/tmp/y"},
                 {"name": "相册", "url": "http://127.0.0.1:8766/"}],
    }
    path.write_text(json.dumps(stuck, ensure_ascii=False), encoding="utf-8")

    panel.sync_new_apps_into_conf()          # 同步循环里也要能收敛

    after = json.load(open(path, encoding="utf-8"))
    assert [a["name"] for a in after["apps"]] == ["影视TV", "直播", "相册"]
    assert after.get("slim_migrated") is True
    assert any("收敛为默认三个应用" in m for m in logs)


def test_manual_save_writes_schema(conf_env):
    path, _logs = conf_env
    panel._tv_apps_write(["影视TV"], [{"name": "影视TV", "type": "native",
                                       "cmd": panel.MEDIA_TV_RUN}])
    data = json.load(open(path, encoding="utf-8"))
    assert data["schema"] == panel.TV_APPS_SCHEMA
    assert data["home"] == ["影视TV"]


def test_manual_save_keeps_migration_flag(conf_env):
    """面板保存不能把迁移标记弄丢，否则下次启动又把用户加的项清掉。"""
    path, _logs = conf_env
    panel.ensure_tv_apps_conf()               # 首次：写默认三件套
    panel.migrate_tv_apps_schema()            # 已迁移（空操作）
    panel._tv_apps_write(["影视TV"], [{"name": "影视TV", "type": "native",
                                       "cmd": panel.MEDIA_TV_RUN},
                                      {"name": "百度网盘", "url": "{nas}/app-baidu-netdisk"}])
    after = json.load(open(path, encoding="utf-8"))
    assert after.get("slim_migrated") is True, "保存把标记丢了"
    assert len(after["apps"]) == 2
    panel.ensure_tv_apps_conf()               # 再启动一次：不能清掉百度网盘
    again = json.load(open(path, encoding="utf-8"))
    assert [a["name"] for a in again["apps"]] == ["影视TV", "百度网盘"]
