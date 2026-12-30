#!/usr/bin/env python3
# coding: utf-8
"""fnos_tv_native_apps 隔离单测：原生目录合并规则（不依赖 panel/launcher）。"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app", "server"))

import fnos_tv_native_apps as N  # noqa: E402


def _native(name, cmd, **kw):
    d = {"name": name, "type": "native", "cmd": cmd}
    d.update(kw)
    return d


def test_keeps_existing_native_order_and_drops_web():
    existing = [
        _native("X", "/usr/local/bin/x", icon="x.png"),
        {"name": "网页", "url": "http://127.0.0.1:8768/"},
        _native("A", "/usr/local/bin/a", pos=[0, 2]),
    ]
    out = N.merge_native_catalog(existing, discovered=[])
    assert [a["name"] for a in out] == ["X", "A"]
    assert out[0]["icon"] == "x.png" and out[1]["pos"] == [0, 2]


def test_appends_discovered_native_only_dedupes_name_and_cmd():
    existing = [_native("X", "/usr/local/bin/x")]
    found = [
        {"name": "网页候选", "type": "web", "url": "http://x/"},
        {"name": "新原生", "type": "native", "cmd": "/var/apps/a/run"},
        {"name": "重复命令", "type": "native", "cmd": "/var/apps/a/run"},
        {"name": "X", "type": "native", "cmd": "/var/apps/b/run"},
    ]
    seen_icons = []

    def resolve(entry):
        seen_icons.append(entry["name"])
        entry["icon"] = "resolved.png"
        return entry

    out = N.merge_native_catalog(existing, discovered=found,
                                 resolve_icon=resolve)
    assert [a["name"] for a in out] == ["X", "新原生"]
    assert out[1]["added_by"] == "auto" and out[1]["icon"] == "resolved.png"
    assert seen_icons == ["新原生"]


def test_auto_entry_removed_when_app_uninstalled():
    existing = [
        _native("内置", "/usr/local/bin/base"),
        _native("红果", "/var/apps/hongguo/run", added_by="auto"),
        _native("手动", "/usr/local/bin/manual", added_by="user"),
    ]
    out = N.merge_native_catalog(existing, discovered=[])
    assert [a["name"] for a in out] == ["内置", "手动"]


def test_discover_exception_is_swallowed_and_logged():
    logs = []

    def boom():
        raise RuntimeError("scan failed")

    out = N.merge_native_catalog(
        [_native("X", "/usr/local/bin/x")], discover=boom,
        log=logs.append)
    assert [a["name"] for a in out] == ["X"]
    assert logs and "scan failed" in logs[0]


def test_legacy_web_entry_upgrades_to_native_and_keeps_pos_icon_source():
    """老网页磁贴遇到已安装的同名原生客户端时应就地升级，不丢首页钉位。"""
    existing = [
        _native("影视TV", "/usr/local/bin/media", pos=[0, 2], added_by="default"),
        {"name": "相册", "url": "http://127.0.0.1:8766/", "icon": "photos.png",
         "pos": [1, 2], "added_by": "default"},
        {"name": "光鸭云盘", "url": "http://127.0.0.1:8767/app/guangyapan-tv/",
         "icon": "guangya.png", "pos": [4, 2], "added_by": "user"},
    ]
    found = [
        {"name": "相册", "type": "native", "cmd": "/usr/local/bin/album"},
        {"name": "光鸭云盘", "type": "native",
         "cmd": "/var/apps/guangyapan-tv/target/tv/gy-tv-run"},
    ]
    out = N.merge_native_catalog(existing, discovered=found)
    assert [a["name"] for a in out] == ["影视TV", "相册", "光鸭云盘"]
    assert all(a["type"] == "native" for a in out)
    assert out[1]["cmd"] == "/usr/local/bin/album"
    assert out[1]["pos"] == [1, 2] and out[1]["icon"] == "photos.png"
    assert out[1]["added_by"] == "default"
    assert out[2]["pos"] == [4, 2] and out[2]["icon"] == "guangya.png"
    assert out[2]["cmd"].endswith("/gy-tv-run") and out[2]["added_by"] == "user"
