#!/usr/bin/env python3
# coding: utf-8
"""首页粘性回归：升级/同步不能把用户手动选进首页的应用踢出去。

背景（真机 1.10.4 升级后复现）：旧形态入口在同步时被判不可用，先从 apps 和
home 一起剔除；discover 随后以新形态把应用扫回「全部应用」，但首页空槽已被
排在前面的应用补齐，应用再也回不到首页。修复方向：
  1. 可用性判断只用于展示过滤，同步不主动移除 home 成员；
  2. 应用改名时首页旧名同步改成新名；
  3. 补齐只填空槽，保留已有成员与顺序；
  4. 暂时解析不到的首页名字保留，应用回来后自动恢复。

跑法：python3 -m pytest tests/test_home_sticky.py -q
"""

import json
import os
import sys
import tempfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app", "server"))


def _load_panel():
    tmp = tempfile.mkdtemp(prefix="home-sticky-panel-")
    # 目录名必须叫 fnos-desktop：panel._env_dir 有归属校验，名字不对会
    # 回退到真机 /var/apps/...（绝不允许碰真配置）
    os.environ["TRIM_PKGVAR"] = os.path.join(tmp, "var", "fnos-desktop")
    os.environ["TRIM_PKGETC"] = os.path.join(tmp, "etc", "fnos-desktop")
    os.makedirs(os.environ["TRIM_PKGVAR"], exist_ok=True)
    os.makedirs(os.environ["TRIM_PKGETC"], exist_ok=True)
    import panel
    return panel, tmp


panel, _TMP = _load_panel()


@pytest.fixture()
def home_env(tmp_path, monkeypatch):
    etc = tmp_path / "etc" / "fnos-desktop"
    etc.mkdir(parents=True)
    monkeypatch.setattr(panel, "TV_APPS_CONF", str(etc / "tv_apps.json"))
    monkeypatch.setattr(panel, "sync_tv_conf_mirror", lambda *a, **k: None)
    monkeypatch.setattr(panel, "backfill_app_icons", lambda apps: 0)
    monkeypatch.setattr(panel, "discover_installed_apps", lambda: [])
    panel._PORT_OWNERS.clear()
    return etc


def _write_conf(home, apps):
    # 带 slim_migrated：这些用例测的是「已经收敛过的清单」在同步时的表现，
    # 不带标记会被当成老清单，同步第一步就把它收敛成默认三件套。
    with open(panel.TV_APPS_CONF, "w", encoding="utf-8") as fh:
        json.dump({"schema": panel.TV_APPS_SCHEMA, "slim_migrated": True,
                   "home": list(home), "apps": apps}, fh,
                  ensure_ascii=False, indent=2)


def _read_conf():
    return json.load(open(panel.TV_APPS_CONF, encoding="utf-8"))


# 直连一个没人声明的端口：判活必然失败（模拟旧版第三方端口入口失效）
DEAD_PORT_URL = "http://{nashost}:19999/"


def test_unavailable_entry_kept_and_stays_in_home(home_env):
    """暂时用不了的条目保留在清单里，首页选择也保留（第 9 项：记录不丢）。

    老版本在这里把条目直接从 apps 剔掉，应用升级途中/端口还没监听时，
    用户在面板里加过的记录就没了，装回来也不会自己回来。现在只记日志，
    桌面端渲染时自己过滤。
    """
    apps = [
        {"name": "A", "url": "{nas}/a/"},
        {"name": "X", "url": DEAD_PORT_URL},
    ]
    _write_conf(["A", "X"], apps)

    panel.sync_new_apps_into_conf()

    final = _read_conf()
    assert [a["name"] for a in final["apps"]] == ["A", "X"], "扫描不许删用户记录"
    assert "X" in final["home"], "用户选进首页的 X 被同步踢出去了"


def test_discover_never_adds_back(home_env, monkeypatch):
    """扫描只供面板下拉框用，绝不往清单里加东西（精简版：全部应用手动添加）。

    老行为是「判死剔除 → discover 扫回」，用户装个应用电视上就多一块磁贴、
    卸载又少一块，名字还会随应用升级变。现在只认手动添加：扫描看到的新应用
    不进来（要去面板点添加），已有记录的顺序也不许被扫描改动。
    """
    apps = [{"name": "X", "url": DEAD_PORT_URL},
            {"name": "A", "url": "{nas}/a/"}]
    _write_conf(["X", "A"], apps)

    monkeypatch.setattr(panel, "discover_installed_apps",
                        lambda: [{"name": "X", "url": "{nas}/app/x/"},
                                 {"name": "新装的应用", "url": "{nas}/app/new/"}])

    panel.sync_new_apps_into_conf()

    final = _read_conf()
    names = [a["name"] for a in final["apps"]]
    assert names == ["X", "A"], "扫描不能新增，也不能改动现有记录的顺序"
    assert "新装的应用" not in names, "扫描结果不能自己进清单"
    assert "新装的应用" not in names
    assert "X" in final["home"], "首页选择仍保留（展示层过滤可用性）"


def test_home_name_remapped_after_app_rename(home_env):
    """应用改名（豆包 CLI → 逗包 CLI）：首页旧名同步改成新名，不能丢失。"""
    apps = [
        {"name": "豆包 CLI", "url": "{nas}/app/doubao/"},
        {"name": "音乐", "url": "{nas}/music/"},
    ]
    _write_conf(["豆包 CLI", "音乐"], apps)

    panel.sync_new_apps_into_conf()

    final = _read_conf()
    assert "逗包 CLI" in [a["name"] for a in final["apps"]]
    assert final["home"] == ["逗包 CLI", "音乐"]


def test_empty_slots_are_left_empty(home_env, monkeypatch):
    """首页没填满时留空，不按 apps 顺序补齐。

    精简版首页固定 5 格：空的那几格由桌面端画「未添加」占位，点它提示去
    面板添加。以前同步会按清单顺序把空格填满，用户排好的位置天天被改。
    """
    # 触发一次落盘（补图标计数 > 0），否则纯补齐不会单独写盘
    monkeypatch.setattr(panel, "backfill_app_icons", lambda apps: 1)
    apps = [
        {"name": "Z", "url": "{nas}/z/"},
        {"name": "A", "url": "{nas}/a/"},
        {"name": "B", "url": "{nas}/b/"},
    ]
    _write_conf(["B", "Z"], apps)

    panel.sync_new_apps_into_conf()

    final = _read_conf()
    assert final["home"] == ["B", "Z"], "空槽必须留空，不能被自动填"


def test_dangling_home_name_survives_until_app_returns(home_env, monkeypatch):
    """首页名字暂时在 apps 里找不到（应用刚被卸/升级中）也先保留，
    不被同步裁掉；展示层负责过滤，配置层不破坏用户偏好。"""
    apps = [{"name": "A", "url": "{nas}/a/"}]
    _write_conf(["A", "已卸载的应用"], apps)

    panel.sync_new_apps_into_conf()

    final = _read_conf()
    assert "已卸载的应用" in final["home"]
    assert final["home"][0] == "A"
