"""第 9 项：添加记录持久化。

清单是用户的记录：扫描、重启、升级都不许自己加、也不许自己删。这里钉住
四条契约：

1. 每条记录带来源标记（default = 随包自带三条，user = 面板里手动添加）。
2. 面板保存整份清单时不带标记，靠 key 从盘上旧记录找回，不会把默认项染成 user。
3. 扫描（sync 循环）只刷新、不增删、不改顺序、不补首页。
4. 保存走 _tv_apps_write，slim_migrated 不能丢——丢了下次启动会把用户加的项
   整份清回三个默认值（这是真机踩出来的坑）。
"""
import json
import os
import sys
import tempfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app", "server"))


def _load_panel():
    tmp = tempfile.mkdtemp(prefix="tv-persist-panel-")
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
    monkeypatch.setattr(panel, "TV_APPS_CONF", str(etc / "tv_apps.json"))
    monkeypatch.setattr(panel, "sync_tv_conf_mirror", lambda *a, **k: None)
    monkeypatch.setattr(panel, "log", lambda *a, **k: None)
    # 应用中心里"装着"的东西：default 三条 + 三个第三方应用
    monkeypatch.setattr(panel, "discover_installed_apps", lambda: [
        {"name": "文件管理", "url": "http://127.0.0.1:8768/"},
        {"name": "音乐", "url": "http://127.0.0.1:8769/"},
        {"name": "桌面面板", "url": "http://127.0.0.1:8770/"},
    ])
    monkeypatch.setattr(panel, "tv_entry_available", lambda e: True)
    # 补图标要读应用中心的真实目录，测试机上没有；这里的图标由用例自己摆
    monkeypatch.setattr(panel, "backfill_app_icons", lambda app_list: 0)
    return etc / "tv_apps.json"


def _read(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _save(home, apps):
    """走面板 POST 的真实路径：归一化 + _tv_apps_write。"""
    prev = []
    try:
        prev = _read(panel.TV_APPS_CONF).get("apps") or []
    except (OSError, ValueError):
        pass
    clean = panel.normalize_tv_app_entries(apps, prev)
    assert panel._tv_apps_write(home, clean)
    return clean


# ---------------------------------------------------------------- 来源标记

def test_default_entries_mark_default():
    for entry in panel.default_tv_app_entries():
        assert entry["added_by"] == panel.TV_ENTRY_DEFAULT, entry


def test_origin_prefers_submitted_then_disk_then_user():
    assert panel.tv_entry_origin({"added_by": "user"}, "default") == "user"
    assert panel.tv_entry_origin({"added_by": "default"}, "user") == "default"
    assert panel.tv_entry_origin({}, "default") == "default"
    assert panel.tv_entry_origin({}, None) == "user"
    assert panel.tv_entry_origin({}, "垃圾值") == "user"


def test_panel_save_keeps_default_mark(env):
    """面板提交整份清单不带 added_by，默认三条不能因此被记成用户添加。"""
    panel.ensure_tv_apps_conf()
    data = _read(env)
    apps = [dict(a) for a in data["apps"]]
    for a in apps:                       # 模拟前端：只回传名字/url/icon
        a.pop("added_by", None)
    apps.append({"name": "文件管理", "type": "native",
                 "cmd": "/usr/local/bin/fnos-tv-file"})

    _save(["影视TV", "直播", "相册", "文件管理"], apps)

    after = _read(env)
    marks = {a["name"]: a["added_by"] for a in after["apps"]}
    assert marks == {"影视TV": "default", "直播": "default",
                     "相册": "default", "音乐TV": "default",
                     "文件管理器": "default", "文件管理": "user"}


# ---------------------------------------------------------------- 保存 / 重启

def test_save_keeps_schema_and_migration_flag(env):
    """保存不能把 slim_migrated 弄丢，否则下次启动把用户加的项清回三默认。"""
    panel.ensure_tv_apps_conf()
    apps = [dict(a) for a in _read(env)["apps"]]
    apps.append({"name": "文件管理", "type": "native",
                 "cmd": "/usr/local/bin/fnos-tv-file"})

    _save(["影视TV", "直播", "相册", "文件管理"], apps)
    data = _read(env)
    assert data["schema"] == panel.TV_APPS_SCHEMA
    assert data.get("slim_migrated") is True

    # 模拟重启：面板重新起来走 ensure + 一轮 sync
    panel.ensure_tv_apps_conf()
    panel.sync_new_apps_into_conf()
    again = _read(env)
    assert [a["name"] for a in again["apps"]] == [
        "影视TV", "直播", "相册", "音乐TV", "文件管理器", "文件管理"], "重启后记录被改动了"


def test_added_three_survive_restart_with_order_and_icons(env):
    """验收：添加 3 个 → 重启 → 记录还是那 3 个，顺序和图标不变。"""
    panel.ensure_tv_apps_conf()
    apps = [dict(a) for a in _read(env)["apps"]]
    for name, cmd, icon in (("文件管理", "/usr/local/bin/fnos-tv-file", "file.png"),
                            ("音乐", "/usr/local/bin/fnos-tv-music", "music.png"),
                            ("桌面面板", "/usr/local/bin/fnos-tv-panel", "panel.png")):
        apps.append({"name": name, "type": "native", "cmd": cmd, "icon": icon})
    home = ["影视TV", "文件管理", "音乐", "相册", "桌面面板"]
    _save(home, apps)

    # 先让扫描把这轮的图标定下来（第一次扫描会把图标换成应用自带的那张），
    # 之后才是「重启、升级都不许再动」的部分。
    panel.sync_new_apps_into_conf()
    before = _read(env)
    snapshot = [(a["name"], a.get("icon")) for a in before["apps"]]

    for _ in range(3):                   # 反复重启 / 几轮扫描
        panel.ensure_tv_apps_conf()
        panel.sync_new_apps_into_conf()

    after = _read(env)
    assert [(a["name"], a.get("icon")) for a in after["apps"]] == snapshot
    assert after["home"] == home, "用户排的首页顺序被改了"
    assert [a["added_by"] for a in after["apps"]] == [
        "default", "default", "default", "default", "default", "user", "user", "user"]


# ---------------------------------------------------------------- 扫描

def test_scan_never_adds_and_never_fills_home(env):
    panel.ensure_tv_apps_conf()
    panel.sync_new_apps_into_conf()
    data = _read(env)
    assert [a["name"] for a in data["apps"]] == [
        "影视TV", "直播", "相册", "音乐TV", "文件管理器"]
    assert data["home"] == [
        "影视TV", "直播", "相册", "音乐TV", "文件管理器"], "首页默认五格由默认清单填满"


def test_scan_keeps_unavailable_entry(env, monkeypatch):
    """应用暂时用不了（升级中 / 端口没监听）时，记录保留，装回来就自动恢复。"""
    panel.ensure_tv_apps_conf()
    apps = [dict(a) for a in _read(env)["apps"]]
    apps.append({"name": "音乐", "type": "native", "cmd": "/usr/local/bin/fnos-tv-music"})
    _save(["影视TV", "直播", "相册", "音乐"], apps)

    monkeypatch.setattr(panel, "tv_entry_available", lambda e: False)
    panel.sync_new_apps_into_conf()
    assert [a["name"] for a in _read(env)["apps"]][-1] == "音乐", "扫描删了用户记录"

    monkeypatch.setattr(panel, "tv_entry_available", lambda e: True)
    panel.sync_new_apps_into_conf()
    assert [a["name"] for a in _read(env)["apps"]][-1] == "音乐"


def test_scan_updates_icon_in_place(env, monkeypatch):
    """扫描可以刷新已添加项的图标，但不能动顺序、不能新增。"""
    panel.ensure_tv_apps_conf()
    apps = [dict(a) for a in _read(env)["apps"]]
    apps.append({"name": "音乐", "type": "native", "cmd": "/usr/local/bin/fnos-tv-music"})
    _save(["影视TV", "直播", "相册", "音乐"], apps)

    def _fake_backfill(app_list):
        for a in app_list:
            if a.get("name") == "音乐":
                a["icon"] = "music.png"
                return 1
        return 0
    monkeypatch.setattr(panel, "backfill_app_icons", _fake_backfill)
    panel.sync_new_apps_into_conf()
    data = _read(env)
    assert [a["name"] for a in data["apps"]] == [
        "影视TV", "直播", "相册", "音乐TV", "文件管理器", "音乐"]
    assert data["apps"][-1]["icon"] == "music.png"


# ---------------------------------------------------------------- 迁移

def test_migration_runs_once_only(env):
    """老清单收敛只做一次：之后用户加的东西不再被清。"""
    old = {
        "schema": 1, "nas_url": "", "hwaccel": True,
        "home": ["音乐tv", "相册"],
        "apps": [{"name": "音乐tv", "type": "native", "cmd": "/tmp/x"},
                 {"name": "相册", "url": "http://127.0.0.1:8766/"}],
    }
    env.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")

    panel.ensure_tv_apps_conf()
    assert [a["name"] for a in _read(env)["apps"]] == [
        "影视TV", "直播", "相册", "音乐TV", "文件管理器"]

    apps = [dict(a) for a in _read(env)["apps"]]
    apps.append({"name": "音乐", "type": "native", "cmd": "/usr/local/bin/fnos-tv-music"})
    _save(["影视TV", "直播", "相册", "音乐"], apps)

    panel.ensure_tv_apps_conf()
    panel.sync_new_apps_into_conf()
    assert [a["name"] for a in _read(env)["apps"]] == [
        "影视TV", "直播", "相册", "音乐TV", "文件管理器", "音乐"], "迁移做了第二次，把用户加的项清了"


# ---------------------------------------------------------------- 接口行为

def test_normalize_drops_junk_but_keeps_records():
    items = [
        {"name": "有效", "url": "http://127.0.0.1:8769/"},
        {"name": "空地址", "url": "  "},
        {"name": "  "},
        "不是字典",
        {"name": "原生没命令", "type": "native", "cmd": ""},
    ]
    clean = panel.normalize_tv_app_entries(items, [])
    assert [a["name"] for a in clean] == ["有效"]
    assert clean[0]["added_by"] == "user"


def test_old_records_get_origin_backfilled_once(env):
    """2.4.0 及更早的清单没有来源标记，同步时补一次：默认三件套记 default。"""
    legacy = {
        "schema": 2, "slim_migrated": True, "nas_url": "", "hwaccel": True,
        "home": ["影视TV", "直播", "相册", "音乐"],
        "apps": [{"name": "影视TV", "type": "native",
                  "cmd": panel.MEDIA_TV_RUN, "icon": "media.png"},
                 {"name": "直播", "type": "native",
                  "cmd": panel.LIVE_NATIVE_RUN, "icon": "live.png"},
                 {"name": "相册", "type": "native",
                  "cmd": panel.ALBUM_NATIVE_RUN},
                 {"name": "音乐", "type": "native",
                  "cmd": "/usr/local/bin/fnos-tv-music"}],
    }
    env.write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")

    panel.sync_new_apps_into_conf()

    marks = {a["name"]: a.get("added_by") for a in _read(env)["apps"]}
    assert marks == {"影视TV": "default", "直播": "default",
                     "相册": "default", "音乐": "user"}

    # 补过之后不再动：再跑一轮，文件内容一模一样
    before = _read(env)
    panel.sync_new_apps_into_conf()
    assert _read(env) == before


def test_defaults_stay_default_after_backfill_and_save(env):
    """补过标记的老机器，面板保存一次也不能把默认项染成手动添加。"""
    legacy = {
        "schema": 2, "slim_migrated": True, "nas_url": "", "hwaccel": True,
        "home": ["影视TV", "直播", "相册"],
        "apps": [{"name": "影视TV", "type": "native", "cmd": panel.MEDIA_TV_RUN},
                 {"name": "直播", "type": "native", "cmd": panel.LIVE_NATIVE_RUN},
                 {"name": "相册", "url": "http://127.0.0.1:8766/"}],
    }
    env.write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
    panel.sync_new_apps_into_conf()

    apps = [dict(a) for a in _read(env)["apps"]]
    apps.append({"name": "音乐", "url": "http://127.0.0.1:8769/"})
    _save(["影视TV", "直播", "相册", "音乐"], apps)

    marks = {a["name"]: a.get("added_by") for a in _read(env)["apps"]}
    assert marks["影视TV"] == "default" and marks["音乐"] == "user"


def test_builtin_icon_does_not_pingpong(env, monkeypatch, tmp_path):
    """内置入口的图标只写一次，不能和应用中心图标每轮互覆盖。

    真机 2.4.1 日志里每分钟一条「已为 3 个应用补上应用中心图标」：
    refresh_entry_icon 换成包自带图标，refresh_builtin_entries 下一轮又换回
    内置图标，清单和图标文件被反复重写。
    """
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "media.png").write_bytes(b"png")
    monkeypatch.setattr(panel, "TV_ASSETS_DIR", str(assets))
    entry = {"name": "影视TV", "type": "native", "cmd": panel.MEDIA_TV_RUN,
             "icon": "app_deadbeef.png"}

    assert panel.refresh_entry_icon(entry) is True
    assert entry["icon"] == "media.png"
    assert panel.refresh_entry_icon(entry) is False, "第二轮不该再改"
    assert panel.refresh_builtin_entries([entry]) == 0, "内置定义对齐不该再动图标"


def test_normalize_dedupes_same_entry():
    """同一入口提交两次只留一条（前端重复点添加 / 多标签页同时保存时会发生）。"""
    items = [
        {"name": "文件管理", "url": "http://127.0.0.1:8768/"},
        {"name": "文件管理", "url": "http://127.0.0.1:8768/"},
        {"name": "直播", "type": "native", "cmd": "/usr/local/bin/live"},
        {"name": "直播", "type": "native", "cmd": "/usr/local/bin/live"},
    ]
    clean = panel.normalize_tv_app_entries(items, [])
    assert [a["name"] for a in clean] == ["文件管理", "直播"]


# ---------------------------------------------------------------- 首页钉位保存

def test_panel_save_keeps_default_home_positions(env):
    """加新应用保存整份清单时，默认四项的第三排钉位不能丢。

    真机 2026-12-21：面板保存把 pos 过滤掉了，加一个红果TV 后默认四项
    全从第三排跑回第一排。提交值优先，提交没带就按 key 从盘上旧记录找回。
    """
    panel.ensure_tv_apps_conf()
    data = _read(env)
    apps = [dict(a) for a in data["apps"]]
    for a in apps:                       # 模拟老前端只回传基础字段，不带 pos
        a.pop("pos", None)
        a.pop("added_by", None)
    apps.append({"name": "红果TV", "type": "native",
                 "cmd": "/usr/local/bin/fnos-tv-media-run", "icon": "hg.png"})

    _save(["影视TV", "直播", "相册", "音乐TV", "红果TV"], apps)

    after = _read(env)
    pos = {a["name"]: a.get("pos") for a in after["apps"]}
    for name in ("影视TV", "直播", "相册", "音乐TV"):
        assert pos[name] == panel.DEFAULT_TV_APP_POS[name], name
    assert pos["红果TV"] is None

    placed, _ = panel.home_grid.plan_home_grid(after["home"], after["apps"])
    at = {p["app"]["name"]: (p["x"], p["y"]) for p in placed}
    for name in ("影视TV", "直播", "相册", "音乐TV"):
        assert at[name] == tuple(panel.DEFAULT_TV_APP_POS[name]), name
    assert at["红果TV"] == (0, 0)


def test_panel_save_prefers_submitted_pos_and_drops_invalid(env):
    panel.ensure_tv_apps_conf()
    apps = [dict(a) for a in _read(env)["apps"]]
    for a in apps:
        if a["name"] == "影视TV":
            a["pos"] = [4, 3]            # 用户拖过的新位置，提交值要生效
        if a["name"] == "相册":
            a["pos"] = [99, -1]          # 越界坐标丢弃
    apps.append({"name": "网页", "url": "http://127.0.0.1:9999/"})

    _save(["影视TV", "直播", "相册", "音乐TV", "网页"], apps)

    pos = {a["name"]: a.get("pos") for a in _read(env)["apps"]}
    assert pos["影视TV"] == [4, 3]
    assert pos["直播"] == panel.DEFAULT_TV_APP_POS["直播"]
    assert pos["相册"] == panel.DEFAULT_TV_APP_POS["相册"]  # 非法提交回落旧值
    assert pos["网页"] is None
