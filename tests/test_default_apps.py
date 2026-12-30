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
    # 自动发现单独有测试；这些用例只验证默认清单/迁移，不受宿主 /var/apps 影响
    monkeypatch.setattr(panel, "discover_installed_apps", lambda: [])
    return etc / "tv_apps.json", logs


def test_default_is_three_apps():
    d = panel.default_tv_apps()
    assert [a["name"] for a in d["apps"]] == ["影视TV", "直播", "相册", "音乐TV", "文件管理器"]
    assert d["home"] == ["影视TV", "直播", "相册", "音乐TV", "文件管理器"]
    assert d["schema"] == panel.TV_APPS_SCHEMA
    assert d.get("defaults_rev") == panel.TV_DEFAULTS_REV
    # 原生入口必须带 cmd，否则启动器当网页打开是空白页
    by = {a["name"]: a for a in d["apps"]}
    assert by["影视TV"].get("type") == "native" and by["影视TV"].get("cmd")
    assert by["直播"].get("type") == "native" and by["直播"].get("cmd")
    assert by["相册"].get("type") == "native"
    assert by["相册"].get("cmd") == panel.ALBUM_NATIVE_RUN
    assert by["音乐TV"].get("type") == "native"
    assert by["音乐TV"]["cmd"] == panel.MUSIC_TV_RUN
    assert by["音乐TV"]["icon"] == "music.png"
    assert by["音乐TV"].get("voice")
    assert by["文件管理器"]["type"] == "native"
    assert by["文件管理器"]["cmd"] == panel.FILES_NATIVE_RUN
    assert by["文件管理器"]["icon"] == "files.png"


def test_fresh_install_writes_three(conf_env):
    path, logs = conf_env
    panel.ensure_tv_apps_conf()
    data = json.load(open(path, encoding="utf-8"))
    assert [a["name"] for a in data["apps"]] == ["影视TV", "直播", "相册", "音乐TV", "文件管理器"]
    assert any("默认五个应用" in m for m in logs)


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
    assert [a["name"] for a in data["apps"]] == ["影视TV", "直播", "相册", "音乐TV", "文件管理器"]
    assert data["home"] == ["影视TV", "直播", "相册", "音乐TV", "文件管理器"]
    assert data["schema"] == panel.TV_APPS_SCHEMA
    bak = json.load(open(str(path) + ".v1.bak", encoding="utf-8"))
    assert len(bak["apps"]) == 9, "备份必须是整份老清单，一条不丢"
    assert any("收敛为默认应用" in m for m in logs)
    assert any("老清单已备份" in m for m in logs)


def test_migration_runs_once_and_keeps_user_added(conf_env):
    """迁移过的清单不再动：用户手动加的应用必须留着。"""
    path, _logs = conf_env
    mine = {
        "schema": panel.TV_APPS_SCHEMA,
        "slim_migrated": True,
        "nas_url": "", "hwaccel": True,
        "home": ["影视TV", "我的工具"],
        "apps": [{"name": "影视TV", "type": "native", "cmd": panel.MEDIA_TV_RUN},
                 {"name": "我的工具", "type": "native", "cmd": "/usr/local/bin/fnos-tv-tool"}],
    }
    path.write_text(json.dumps(mine, ensure_ascii=False), encoding="utf-8")

    panel.ensure_tv_apps_conf()

    after = json.load(open(path, encoding="utf-8"))
    assert [a["name"] for a in after["apps"]] == ["影视TV", "我的工具"]
    assert after["home"] == ["影视TV", "我的工具"]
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
    assert [a["name"] for a in after["apps"]] == ["影视TV", "直播", "相册", "音乐TV", "文件管理器"]
    assert after.get("slim_migrated") is True
    assert any("收敛为默认应用" in m for m in logs)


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
                                      {"name": "我的工具", "type": "native",
                                       "cmd": "/usr/local/bin/fnos-tv-tool"}])
    after = json.load(open(path, encoding="utf-8"))
    assert after.get("slim_migrated") is True, "保存把标记丢了"
    assert len(after["apps"]) == 2
    panel.ensure_tv_apps_conf()               # 再启动一次：不能清掉百度网盘
    again = json.load(open(path, encoding="utf-8"))
    assert [a["name"] for a in again["apps"]] == ["影视TV", "我的工具"]


def test_default_apps_pinned_to_third_row():
    """首装三个默认应用落在第三排：影视TV、相册、直播（用户 2026-12-12 定的）。"""
    by = {a["name"]: a for a in panel.default_tv_app_entries()}
    assert by["影视TV"]["pos"] == [0, 2]
    assert by["相册"]["pos"] == [1, 2]
    assert by["直播"]["pos"] == [2, 2]
    assert by["音乐TV"]["pos"] == [3, 2]
    assert by["文件管理器"]["pos"] == [4, 2]
    # 五个都要在第三排在视觉上连成一排，且互不重叠
    xs = sorted(a["pos"][0] for a in by.values())
    assert xs == [0, 1, 2, 3, 4]
    assert {a["pos"][1] for a in by.values()} == {2}


def test_default_apps_plan_lands_on_third_row():
    """落位算法跑一遍：不能因为没 pos 就掉回第一排。"""
    import tv_home_grid
    d = panel.default_tv_apps()
    placed, _holes = tv_home_grid.plan_home_grid(d["home"], d["apps"])
    pos = {p["app"]["name"]: (p["x"], p["y"]) for p in placed}
    assert pos == {"影视TV": (0, 2), "相册": (1, 2), "直播": (2, 2),
                   "音乐TV": (3, 2), "文件管理器": (4, 2)}
    assert all(p["pinned"] for p in placed), "默认项应该是钉住的"


def test_apply_default_positions_backfills_old_conf(conf_env):
    """老清单（三个默认项都没 pos）升级后补成第三排，用户拖过的不动。"""
    path, logs = conf_env
    old = {
        "schema": panel.TV_APPS_SCHEMA, "slim_migrated": True,
        "nas_url": "", "hwaccel": True,
        "home": ["影视TV", "直播", "相册", "百度网盘"],
        "apps": [
            {"name": "影视TV", "type": "native", "cmd": "/tmp/a"},
            {"name": "直播", "type": "native", "cmd": "/tmp/b"},
            {"name": "相册", "url": "http://127.0.0.1:8766/"},
            {"name": "百度网盘", "url": "{nas}/app-baidu-netdisk", "pos": [4, 0]},
        ],
    }
    path.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")

    assert panel.apply_default_positions() == 3

    after = json.load(open(path, encoding="utf-8"))
    by = {a["name"]: a for a in after["apps"]}
    assert by["影视TV"]["pos"] == [0, 2]
    assert by["相册"]["pos"] == [1, 2]
    assert by["直播"]["pos"] == [2, 2]
    assert by["百度网盘"]["pos"] == [4, 0], "用户自己钉的位置不许改"

    # 幂等：再跑一次一条都不补，也不再写盘
    assert panel.apply_default_positions() == 0
    assert any("默认应用补排位" in m for m in logs)


def test_apply_default_positions_skips_untouched_user_apps(conf_env):
    """用户自己加的应用没 pos，也绝不替他钉。"""
    path, _logs = conf_env
    panel.ensure_tv_apps_conf()
    data = json.load(open(path, encoding="utf-8"))
    data["apps"].append({"name": "某站点", "url": "http://example.com/"})
    data["home"].append("某站点")
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    panel.apply_default_positions()
    after = json.load(open(path, encoding="utf-8"))
    by = {a["name"]: a for a in after["apps"]}
    assert "pos" not in by["某站点"]


def test_old_three_defaults_get_music_tv_once(conf_env):
    """2.7.117：还保留旧三件套默认布局的老清单补一次音乐TV。"""
    path, logs = conf_env
    old = {
        "schema": panel.TV_APPS_SCHEMA, "slim_migrated": True,
        "nas_url": "", "hwaccel": True,
        "home": ["影视TV", "直播", "相册"],
        "apps": [
            {"name": "影视TV", "type": "native", "cmd": panel.MEDIA_TV_RUN,
             "icon": "media.png", "added_by": "default", "pos": [0, 2]},
            {"name": "直播", "type": "native", "cmd": panel.LIVE_NATIVE_RUN,
             "icon": "live.png", "added_by": "default", "pos": [2, 2]},
            {"name": "相册", "url": "http://127.0.0.1:8766/", "icon": "photos.png",
             "added_by": "default", "pos": [1, 2]},
        ],
    }
    path.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")

    panel.ensure_tv_apps_conf()

    after = json.load(open(path, encoding="utf-8"))
    assert after["home"] == ["影视TV", "直播", "相册", "音乐TV", "文件管理器"]
    by = {a["name"]: a for a in after["apps"]}
    assert by["音乐TV"]["cmd"] == panel.MUSIC_TV_RUN
    assert by["音乐TV"]["pos"] == [3, 2]
    assert by["文件管理器"]["cmd"] == panel.FILES_NATIVE_RUN
    assert by["文件管理器"]["pos"] == [4, 2]
    assert after["defaults_rev"] == panel.TV_DEFAULTS_REV

    # 用户之后自己删掉音乐TV，后续启动不能再加回来
    after["home"] = ["影视TV", "直播", "相册"]
    after["apps"] = [a for a in after["apps"] if a["name"] != "音乐TV"]
    path.write_text(json.dumps(after, ensure_ascii=False), encoding="utf-8")
    panel.ensure_tv_apps_conf()
    again = json.load(open(path, encoding="utf-8"))
    assert "音乐TV" not in [a["name"] for a in again["apps"]]


def test_music_tv_default_avoids_occupied_pos(conf_env):
    """用户先占了第三排第 4 格，补进来的音乐TV 顺延到下一格而不是重叠。"""
    path, _logs = conf_env
    old = {
        "schema": panel.TV_APPS_SCHEMA, "slim_migrated": True,
        "nas_url": "", "hwaccel": True,
        "home": ["影视TV", "直播", "相册", "某应用"],
        "apps": [
            {"name": "影视TV", "type": "native", "cmd": panel.MEDIA_TV_RUN},
            {"name": "直播", "type": "native", "cmd": panel.LIVE_NATIVE_RUN},
            {"name": "相册", "url": "http://127.0.0.1:8766/"},
            {"name": "某应用", "url": "http://example.com/", "pos": [3, 2]},
        ],
    }
    path.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
    panel.ensure_tv_apps_conf()
    after = json.load(open(path, encoding="utf-8"))
    by = {a["name"]: a for a in after["apps"]}
    assert by["音乐TV"]["pos"] == [4, 2]
