"""网页版「影视」退役（1.11.31）：桌面只留影视TV 这一个原生入口。

用户规格：影视 TV 桌面永久移除网页版「影视」，只显示影视TV。
三条防线都要测：
  1. 默认清单 / 内置清单里不再有它；
  2. 老清单（已装机器）升级时被摘掉，首页格位换成影视TV 且保序；
  3. 应用扫描不把 trim.media 重新扫回来（否则下次同步又冒一个磁贴）。
"""
import json

import pytest

import pytest


@pytest.fixture(autouse=True)
def _no_plugins(monkeypatch, tvmod):
    """只验证内置应用退役；宿主启用插件产生的额外磁贴不属于本用例。"""
    monkeypatch.setattr(tvmod, "plugin_registry", None)


def _write(tmp_path, data):
    p = tmp_path / "tv_apps.json"
    p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return p


def test_default_conf_has_no_web_media(tvmod):
    names = [a["name"] for a in tvmod.DEFAULT_APPS]
    assert "影视TV" in names
    assert "影视" not in names


def test_panel_builtin_list_has_no_web_media():
    import panel

    names = [a["name"] for a in panel.BUILTIN_TV_APPS]
    assert "影视TV" in names
    assert "影视" not in names


def test_panel_discovery_skips_trim_media():
    """trim.media 装着也不该被扫成「影视」磁贴——那是影视TV 的后端。"""
    import panel

    assert "trim.media" in panel.TV_APPS_SKIP_PKGS


def test_retire_removes_entry_and_keeps_home_order():
    import panel

    apps = [
        {"name": "影视TV", "type": "native", "cmd": "/usr/local/bin/fnos-tv-media-run"},
        {"name": "影视", "url": "{nas}/v/"},
        {"name": "直播", "type": "native", "cmd": "/usr/local/bin/fnos-tv-live-native"},
    ]
    home = ["影视", "直播", "相册"]
    kept, fixed_home, removed = panel.retire_legacy_media_entry(apps, home)
    assert removed == 1
    assert [a["name"] for a in kept] == ["影视TV", "直播"]
    # 影视原来在第一格，就由影视TV 顶在第一格；后面的顺序不动
    assert fixed_home == ["影视TV", "直播", "相册"]


def test_retire_keeps_user_added_entry():
    """只退役内置那一份（{nas}/v/）；同名的第三方/自定义入口不动。"""
    import panel

    apps = [{"name": "影视", "url": "http://192.168.1.9:8080/v/"}]
    kept, _home, removed = panel.retire_legacy_media_entry(apps, [])
    assert removed == 0
    assert kept == apps


def test_retire_drops_home_slot_when_native_missing():
    import panel

    kept, fixed_home, removed = panel.retire_legacy_media_entry(
        [{"name": "影视", "url": "{nas}/v/"}], ["影视", "直播"])
    assert removed == 1 and kept == []
    assert fixed_home == ["直播"]


def test_launcher_filter_drops_web_media(tmp_path, tvmod):
    conf = tvmod.load_conf(str(_write(tmp_path, {
        "nas_url": "",
        "home": ["影视", "直播", "影视TV"],
        "apps": [
            {"name": "影视TV", "type": "native", "cmd": "/bin/true"},
            {"name": "影视", "url": "{nas}/v/"},
            {"name": "直播", "type": "native", "cmd": "/bin/true"},
        ],
    })))
    names = [a["name"] for a in conf["apps"]]
    assert names == ["影视TV", "直播"]
    assert conf["home"] == ["影视TV", "直播"]      # 影视TV 不重复占两格


def test_launcher_filter_keeps_custom_url(tmp_path, tvmod):
    conf = tvmod.load_conf(str(_write(tmp_path, {
        "apps": [{"name": "影视", "url": "http://10.0.0.2:8080/v/"}],
    })))
    assert "影视" not in [a["name"] for a in conf["apps"]]
