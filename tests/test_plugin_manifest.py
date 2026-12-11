"""插件清单与注册表：校验要严，但不能抛异常把桌面带走。

锁住三件事：
1. 坏清单只报错、不抛异常（面板上传畸形包时不能让请求 500）；
2. span/layout 越界要收回到合法值（宽卡最多 2 格，版式只认白名单）；
3. 注册表读写是原子的，且 enabled_plugins 的顺序稳定（磁贴位置不能乱跳）。
"""
import importlib.util
import json
import os

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRV = os.path.join(ROOT, "app", "server")

_spec = importlib.util.spec_from_file_location(
    "fnos_tv_plugin", os.path.join(SRV, "fnos_tv_plugin.py"))
P = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(P)


def _base(**kw):
    data = {"id": "demo", "name": "示例", "version": "1.0.0",
            "api": P.PLUGIN_API, "tile": {"layout": "hero", "span": 1},
            "pages": [], "permissions": []}
    data.update(kw)
    return data


def test_ok_manifest_has_no_errors():
    man, errs = P.normalize_manifest(_base())
    assert errs == []
    assert man["id"] == "demo" and man["version"] == "1.0.0"


@pytest.mark.parametrize("bad", [
    {}, {"id": "Demo"}, {"id": "demo"}, {"id": "demo", "name": "", "version": "1"},
    {"id": "../etc", "name": "x", "version": "1.0.0"},
    {"id": "demo", "name": "x", "version": "1.0.0", "api": 99},
    {"id": "demo", "name": "x", "version": "1.0.0", "tile": "oops"},
])
def test_bad_manifest_returns_errors_never_raises(bad):
    man, errs = P.normalize_manifest(bad)
    assert errs, bad
    assert isinstance(man, dict)


def test_non_dict_input_is_survivable():
    for junk in (None, [], "x", 3, object()):
        man, errs = P.normalize_manifest(junk)
        assert errs


def test_span_and_layout_rejected_but_value_still_safe():
    # 安装时严格拒（作者必须改），但返回的 manifest 仍要落在合法值上——
    # 面板拿到这份东西直接落注册表也不会画出越界宽卡。
    man, errs = P.normalize_manifest(_base(tile={"layout": "wild", "span": 9}))
    assert errs
    assert man["tile"]["span"] == 1          # 越界的宽卡一律退回 1 格
    assert man["tile"]["layout"] in P.LAYOUTS


def test_permissions_whitelist():
    man, errs = P.normalize_manifest(_base(permissions=["net.internet", "root.shell"]))
    assert errs                      # 不认识的能力必须报错（装的时候就要拦住）
    assert man["permissions"] == ["net.internet"]


def test_registry_roundtrip_and_stable_order(tmp_path, monkeypatch):
    monkeypatch.setattr(P, "REGISTRY", str(tmp_path / "plugins.json"))
    monkeypatch.setattr(P, "PLUGINS_ROOT", str(tmp_path / "plugins"))
    os.makedirs(P.PLUGINS_ROOT)
    for pid in ("zeta", "alpha", "mid"):
        d = tmp_path / "plugins" / pid / "1.0.0"
        d.mkdir(parents=True)
        man, errs = P.normalize_manifest(_base(id=pid, name=pid))
        assert errs == []
        P.upsert(man, str(d))
    assert [e["id"] for e in P.enabled_plugins()] == ["alpha", "mid", "zeta"]
    P.set_enabled("mid", False)
    assert [e["id"] for e in P.enabled_plugins()] == ["alpha", "zeta"]
    P.remove_plugin = getattr(P, "remove", None)
    P.remove("zeta")
    assert [e["id"] for e in P.enabled_plugins()] == ["alpha"]


def test_corrupt_registry_is_empty_not_crash(tmp_path, monkeypatch):
    p = tmp_path / "plugins.json"
    p.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(P, "REGISTRY", str(p))
    assert P.enabled_plugins() == []
    assert P.app_records() == []


def test_app_record_shape_matches_tv_apps():
    man, _ = P.normalize_manifest(_base(tile={"layout": "list", "span": 2}))
    rec = P.app_record(man, "/tmp/demo")
    assert rec["type"] == "plugin" and rec["plugin"] == "demo"
    assert rec["span"] == 2 and rec["layout"] == "list"
    assert rec["name"] == "示例" and rec["dir"] == "/tmp/demo"


def test_entry_command_prefers_existing_main(tmp_path):
    d = tmp_path / "p"
    d.mkdir()
    assert P.entry_command({"id": "p", "dir": str(d)}) == []
    (d / "main.py").write_text("print(1)\n", encoding="utf-8")
    cmd = P.entry_command({"id": "p", "dir": str(d)})
    assert cmd and cmd[-1].endswith("main.py")


def test_base_url_only_loopback():
    assert P.base_url({"kind": "web", "port": 8080}) == "http://127.0.0.1:8080/"
    # 自带绝对地址一律不认：页面必须由本机端口提供，否则「插件」就成了
    # 往桌面上塞远程网页的后门。
    assert P.base_url({"kind": "web", "url": "http://example.com/"}) == ""
    assert P.base_url({"kind": "web", "port": 99999}) == ""
    assert P.base_url({"kind": "native"}) == ""
