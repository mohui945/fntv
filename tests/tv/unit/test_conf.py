"""应用清单解析与安全边界。

kiosk 里没有地址栏：清单里出现 file:// 等于把本机文件系统交给遥控器，
所以 url 只允许 http/https（{nas} 前缀先替换成 https）。
"""
import json

import pytest


@pytest.fixture(autouse=True)
def _no_plugins(monkeypatch, tvmod):
    """配置读取只验证内置清单；插件并入由专门测试负责，避免宿主环境干扰。"""
    monkeypatch.setattr(tvmod, "plugin_registry", None)


def _write(tmp_path, data):
    p = tmp_path / "tv_apps.json"
    p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return p


def test_missing_file_falls_back_to_defaults(tvmod, tmp_path):
    conf = tvmod.load_conf(str(tmp_path / "nope.json"))
    assert len(conf["apps"]) == len(tvmod.DEFAULT_APPS)
    assert conf["hwaccel"] is True


def test_broken_json_falls_back(tvmod, tmp_path):
    p = tmp_path / "tv_apps.json"
    p.write_text("{ this is not json", encoding="utf-8")
    conf = tvmod.load_conf(str(p))
    assert len(conf["apps"]) == len(tvmod.DEFAULT_APPS)


def test_valid_entries_kept(tvmod, tmp_path):
    p = _write(tmp_path, {"nas_url": "https://10.0.0.2:5667",
                          "apps": [{"name": "音乐", "type": "native",
                                    "cmd": "/usr/local/bin/fn-music-tv-run",
                                    "icon": "music.png"}]})
    conf = tvmod.load_conf(str(p))
    assert conf["nas_url"] == "https://10.0.0.2:5667"
    assert conf["apps"][0]["name"] == "音乐"
    assert conf["apps"][0]["icon"] == "music.png"


@pytest.mark.parametrize("bad_url", [
    "file:///etc/shadow",
    "javascript:alert(1)",
    "data:text/html,<h1>x</h1>",
    "ftp://10.0.0.2/",
])
def test_dangerous_scheme_rejected(tvmod, tmp_path, bad_url):
    p = _write(tmp_path, {"apps": [{"name": "坏条目", "url": bad_url}]})
    conf = tvmod.load_conf(str(p))
    names = [a["name"] for a in conf["apps"]]
    assert "坏条目" not in names, "%s 不该被接受" % bad_url


def test_mixed_entries_only_native_kept(tvmod, tmp_path):
    p = _write(tmp_path, {"apps": [
        {"name": "ok", "type": "native", "cmd": "/usr/local/bin/fn-music-tv-run"},
        {"name": "bad", "url": "file:///root/.ssh/id_rsa"},
        {"name": "web", "url": "https://10.0.0.2:5667/v/"},
        {"name": "", "url": "https://x/"},
        "不是字典",
    ]})
    conf = tvmod.load_conf(str(p))
    assert [a["name"] for a in conf["apps"]] == ["ok"]


def test_explicit_empty_apps_respected(tvmod, tmp_path):
    """明确写空清单要尊重用户（主页给提示），不能悄悄塞回默认 5 个。"""
    p = _write(tmp_path, {"apps": []})
    conf = tvmod.load_conf(str(p))
    assert conf["apps"] == []


def test_long_and_unicode_names(tvmod, tmp_path):
    name = "超长名称" * 20
    p = _write(tmp_path, {"apps": [
        {"name": name, "type": "native", "cmd": "/usr/local/bin/a"},
        {"name": "媒体 🎬", "type": "native", "cmd": "/usr/local/bin/b"},
    ]})
    conf = tvmod.load_conf(str(p))
    assert conf["apps"][0]["name"] == name
    assert conf["apps"][1]["name"] == "媒体 🎬"


def test_hwaccel_flag(tvmod, tmp_path):
    p = _write(tmp_path, {"hwaccel": False, "apps": [{"name": "a", "url": "https://x/"}]})
    assert tvmod.load_conf(str(p))["hwaccel"] is False


# ---------------------------------------------------------------- 网关地址探测

def test_detect_prefers_configured_url(tvmod):
    got = tvmod.detect_nas_url("https://nas.example:5667/", candidates=["1.1.1.1"],
                               probe=lambda h: True)
    assert got == "https://nas.example:5667"


def test_detect_skips_unreachable_candidates(tvmod):
    """多网卡实测坑：默认路由指向 Docker/OVS 网桥，拼出来的 URL 电视打不开。"""
    calls = []

    def probe(host):
        calls.append(host)
        return host == "192.168.1.10"

    got = tvmod.detect_nas_url("", candidates=["192.168.101.7", "192.168.1.10"], probe=probe)
    assert got == "https://192.168.1.10:5667"
    assert calls == ["192.168.101.7", "192.168.1.10"]


def test_detect_falls_back_to_loopback(tvmod):
    got = tvmod.detect_nas_url("", candidates=["10.0.0.9"], probe=lambda h: False)
    assert got == "https://127.0.0.1:5667"


def test_local_ipv4_excludes_container_bridges(tvmod, monkeypatch):
    """真机实测：192.168.101.7 是 OVS 网桥，不该排在局域网口前面。"""
    import subprocess

    fake = """\
1: lo    inet 127.0.0.1/8 scope host lo
2: enx00e04c680221    inet 192.168.1.10/24 brd 192.168.5.255 scope global
3: 0e04c6814e2-ovs    inet 192.168.101.7/24 scope global
4: docker0    inet 172.17.0.1/16 scope global docker0
5: br-78b419be6ee9    inet 172.22.0.1/16 scope global
6: eno1-ovs    inet 192.168.5.17/24 scope global
"""
    class R:
        stdout = fake

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: R())
    ips = tvmod._local_ipv4()
    assert "127.0.0.1" not in ips
    assert "172.17.0.1" not in ips
    assert "172.22.0.1" not in ips
    # 物理网口排前面，OVS 网桥（-ovs 结尾）排后面
    assert "192.168.101.7" not in ips          # OVS 网桥，外部设备到不了
    assert set(ips) == {"192.168.1.10", "192.168.5.17"}
