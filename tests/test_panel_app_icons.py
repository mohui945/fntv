#!/usr/bin/env python3
# coding: utf-8
"""TV 桌面清单的图标兜底单测。

背景（真机 2026-11-27 反馈「首页有部分应用图标掉了」）：电视首页「直播」
「影视TV」「音乐tv」显示成纯色块 + 文字。原因是 tv_apps.json 跨卸载保留，
1.9.x 写下的条目名是「影视TV / 音乐tv」，和内置表里的「影视 / 音乐」对不上，
条目 type=native 又反查不到应用中心包，补图标逻辑找不到来源就把 icon 字段
pop 掉，启动器只能画首字方块。

修法是给自建入口加一条兜底：名字（去空格、转小写）或 cmd 命中内置表，
且 assets 里确实有那张图，就直接用，不再 pop。

跑法：
    python3 tests/test_panel_app_icons.py
"""

import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app", "server"))


def _load_panel():
    tmp = tempfile.mkdtemp(prefix="panel-icons-")
    old = os.environ.get("TRIM_PKGVAR")
    os.environ["TRIM_PKGVAR"] = os.path.join(tmp, "fnos-desktop")
    try:
        import panel
        return panel, tmp, old
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


panel, _TMP, _OLD = _load_panel()

ASSETS = [
    "media.png", "live.png", "music.png", "photos.png",
    "guangya.png", "files.png", "panel.png",
]


def setup_module(module):
    """把 assets 指到临时目录，并放入随包发布的那几张图。"""
    global _ASSETS_DIR, _OLD_ASSETS
    _OLD_ASSETS = panel.TV_ASSETS_DIR
    _ASSETS_DIR = tempfile.mkdtemp(prefix="tv-assets-")
    panel.TV_ASSETS_DIR = _ASSETS_DIR
    for name in ASSETS:
        path = os.path.join(_ASSETS_DIR, name)
        with open(path, "wb") as fh:
            fh.write(b"\x89PNG\r\n\x1a\n")  # 只用于 os.path.isfile 判定


def teardown_module(module):
    panel.TV_ASSETS_DIR = _OLD_ASSETS
    shutil.rmtree(_ASSETS_DIR, ignore_errors=True)


def _icon_file_ok(name):
    if not name:
        return False
    return os.path.isfile(os.path.join(_ASSETS_DIR, name))


def _entry(**kw):
    base = {"name": "", "type": "native", "cmd": ""}
    base.update(kw)
    return base


def test_live_native_gets_asset_icon():
    """老清单的「直播」是 native 条目，靠 cmd 认领 live.png。"""
    ent = _entry(name="直播", cmd="/usr/local/bin/fnos-tv-live-native")
    ent["icon"] = "不存在的.png"          # 历史遗留的坏名字
    out = panel.resolve_icon_field(ent)
    assert _icon_file_ok(out.get("icon"))


def test_music_tv_name_alias():
    """「音乐tv」和内置表的「音乐」不是同一个字串，别名也要认。"""
    ent = _entry(name="音乐tv", cmd="/usr/local/bin/fn-music-tv-run")
    out = panel.resolve_icon_field(ent)
    assert _icon_file_ok(out.get("icon"))


def test_media_tv_name_and_cmd():
    ent = _entry(name="影视TV", cmd="/usr/local/bin/fnos-tv-media-run")
    out = panel.resolve_icon_field(ent)
    assert _icon_file_ok(out.get("icon"))


def test_name_normalized():
    """大小写、空格不该影响认领。"""
    ent = _entry(name=" 音乐 TV ", cmd="")
    out = panel.resolve_icon_field(ent)
    assert _icon_file_ok(out.get("icon"))


def test_unknown_entry_still_pops():
    """认不出来的条目仍然清掉坏 icon 字段，避免每次重试。"""
    ent = _entry(name="某个第三方入口", cmd="/opt/other/run")
    ent["icon"] = "坏图标.png"
    out = panel.resolve_icon_field(ent)
    assert "icon" not in out


def test_backfill_fixes_home_tiles():
    apps = [
        _entry(name="直播", cmd="/usr/local/bin/fnos-tv-live-native"),
        _entry(name="影视TV", cmd="/usr/local/bin/fnos-tv-media-run"),
        _entry(name="音乐tv", cmd="/usr/local/bin/fn-music-tv-run"),
        {"name": "文件管理", "url": "{nas}/"},          # 内置条目也要补
        {"name": "桌面面板", "url": "http://127.0.0.1:18620/"},
        {"name": "认不出的", "url": "http://127.0.0.1:9999/"},
    ]
    fixed = panel.backfill_app_icons(apps)
    icons = {a["name"]: a.get("icon") for a in apps}
    # 有应用包时优先用包里那张真图（app_*.png），没包时退回随包 assets，
    # 两种都算修好——判据是「图标文件真的落在 assets 里」。
    for name in ("直播", "影视TV", "音乐tv", "文件管理", "桌面面板"):
        assert _icon_file_ok(icons[name]), name
    assert "icon" not in apps[-1]
    assert fixed >= 5


def test_rename_and_merge_duplicate():
    """应用中心改名后：旧名条目改成新名，并与同 URL 的重复条目合并，
    合并时留下有图标的那条（真机「豆包 CLI」→「逗包 CLI」）。"""
    apps = [
        {"name": "豆包 CLI", "url": "{nas}/app/doubao/"},
        {"name": "逗包 CLI", "url": "{nas}/app/doubao/", "icon": "app_3db2641bb9.png"},
        {"name": "影视", "url": "{nas}/v/", "icon": "media.png"},
    ]
    # 造一个能通过 _icon_file_present 的图标文件
    with open(os.path.join(_ASSETS_DIR, "app_3db2641bb9.png"), "wb") as fh:
        fh.write(b"\x89PNG\r\n\x1a\n")
    renamed, deduped = panel.migrate_tv_apps(apps)
    assert renamed == 1
    assert deduped == 1
    names = [a["name"] for a in apps]
    assert names == ["逗包 CLI", "影视"]
    assert apps[0]["icon"] == "app_3db2641bb9.png"
