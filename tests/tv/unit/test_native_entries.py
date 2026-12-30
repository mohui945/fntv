"""原生入口（type=native）解析与可用性。

原生入口不加载网页，直接起子进程：清单里必须同时有 name 与 cmd 才算合法。
"""
import json

import pytest


@pytest.fixture(autouse=True)
def _no_plugins(monkeypatch, tvmod):
    """只验证配置解析；插件并入由专门测试负责，避免宿主环境干扰。"""
    monkeypatch.setattr(tvmod, "plugin_registry", None)


def _write(tmp_path, data):
    p = tmp_path / "tv_apps.json"
    p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return p


def test_native_entry_parsed(tvmod, tmp_path):
    p = _write(tmp_path, {
        "apps": [
            {"name": "我的影院", "type": "native",
             "cmd": "/usr/local/bin/my-tv-app", "icon": "myapp.png"},
        ],
        "home": ["我的影院"],
    })
    conf = tvmod.load_conf(str(p))
    assert len(conf["apps"]) == 1
    app = conf["apps"][0]
    assert app["name"] == "我的影院"
    assert app["type"] == "native"
    assert app["cmd"] == "/usr/local/bin/my-tv-app"
    assert app["icon"] == "myapp.png"
    assert conf["home"] == ["我的影院"]


def test_native_entry_without_cmd_dropped(tvmod, tmp_path):
    p = _write(tmp_path, {"apps": [{"name": "坏了", "type": "native"}]})
    conf = tvmod.load_conf(str(p))
    # 非法条目被丢弃；清单为空时按既有语义回退到内置默认清单。
    # 不能断言「一个原生条目都没有」——默认清单现在自带「影视TV」这个
    # 合法原生入口（1.9.63 起它随包分发）。断言坏的那条没了、留下的都带 cmd。
    names = [a.get("name") for a in conf["apps"]]
    assert "坏了" not in names
    for a in conf["apps"]:
        if a.get("type") == "native":
            assert a.get("cmd"), a


def test_web_entries_are_rejected_in_native_mode(tvmod, tmp_path):
    p = _write(tmp_path, {
        "apps": [
            {"name": "ok", "url": "http://127.0.0.1:9000/"},
            {"name": "bad", "url": "file:///etc/passwd"},
        ],
    })
    names = [a["name"] for a in tvmod.load_conf(str(p))["apps"]]
    assert "ok" not in names
    assert "bad" not in names


def test_native_always_available(tvmod):
    apps = [{"name": "n", "type": "native", "cmd": "/bin/true"}]
    assert len(tvmod.filter_available(apps)) == 1
