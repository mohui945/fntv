"""单文件插件：一个 .py 就是整个插件。

面板收的是源码，只能静态解析（ast）——上传的字节绝不能在 root 进程里 import。
这三条是硬约束：清单从 PLUGIN 字典来、装完落成 main.py、注册表记到具体版本目录。
"""
import importlib.util
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "app", "server")
sys.path.insert(0, SRC)

_spec = importlib.util.spec_from_file_location(
    "fnos_tv_plugin", os.path.join(SRC, "fnos_tv_plugin.py"))
P = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(P)


SRC_OK = '''#!/usr/bin/env python3
"""最小插件。"""
from fntv_plugin import Plugin

PLUGIN = {
    "id": "demo", "name": "示例", "version": "0.1.0",
    "tile": {"layout": "custom", "size": [2, 2], "canvas": [10, 10]},
    "on_ok": {"type": "event", "name": "ok"},
}

p = Plugin(PLUGIN["id"])
p.run()
'''


def test_manifest_from_source_reads_plugin_dict():
    man, errs = P.manifest_from_source(SRC_OK)
    assert errs == []
    assert man["id"] == "demo"
    assert man["name"] == "示例"
    assert man["version"] == "0.1.0"
    assert man["tile"]["size"] == [2, 2]


def test_manifest_requires_plugin_dict():
    man, errs = P.manifest_from_source("print('hi')\n")
    assert man is None
    assert any("PLUGIN" in e for e in errs)


def test_manifest_rejects_non_literal():
    src = "PLUGIN = build_manifest()\n"
    man, errs = P.manifest_from_source(src)
    assert man is None
    assert any("字面量" in e for e in errs)


def test_manifest_rejects_syntax_error():
    man, errs = P.manifest_from_source("PLUGIN = {\n")
    assert man is None
    assert any("Python" in e for e in errs)


def test_manifest_clamps_oversize_tile():
    src = SRC_OK.replace('"size": [2, 2]', '"size": [9, 7]')
    man, errs = P.manifest_from_source(src)
    assert errs == []
    assert man["tile"]["size"] == [P.MAX_TILE_W, P.MAX_TILE_H]


def test_manifest_never_executes_uploaded_code(monkeypatch):
    """文件里写个 raise：解析照旧成功——证明没有执行它。"""
    src = SRC_OK.replace("p.run()", "p.run()\nraise SystemExit('不该被执行')")
    man, errs = P.manifest_from_source(src)
    assert man is not None and errs == []


@pytest.fixture()
def plugin_home(tmp_path, monkeypatch):
    monkeypatch.setattr(P, "PLUGIN_DATA", str(tmp_path))
    monkeypatch.setattr(P, "PLUGINS_ROOT", str(tmp_path / "plugins"))
    monkeypatch.setattr(P, "REGISTRY", str(tmp_path / "plugins.json"))
    monkeypatch.setattr(P, "LEGACY_ROOT", str(tmp_path / "legacy"))
    monkeypatch.setattr(P, "LEGACY_REGISTRY", str(tmp_path / "legacy.json"))
    P.ensure_data_root()
    return tmp_path


def test_install_source_writes_single_main_py(plugin_home):
    got, errs = P.install_source(SRC_OK)
    assert errs == []
    main = os.path.join(got["dir"], "main.py")
    assert os.path.isfile(main)
    with open(main, encoding="utf-8") as fh:
        assert "PLUGIN" in fh.read()
    # 目录里只有这一个文件：单文件插件不该散出一堆附属物
    assert os.listdir(got["dir"]) == ["main.py"]
    ent = P.load_registry()["plugins"]["demo"]
    assert ent["dir"] == got["dir"]
    assert ent["manifest"]["version"] == "0.1.0"
    # 入口命令仍按 main.py 找，宿主侧不用改
    assert P.entry_command(ent)


def test_install_source_keeps_pinned_position(plugin_home):
    P.install_source(SRC_OK)
    P.set_pos("demo", [3, 1])
    v2 = SRC_OK.replace("0.1.0", "0.1.1")
    got, errs = P.install_source(v2)
    assert errs == []
    ent = P.load_registry()["plugins"]["demo"]
    assert ent["manifest"]["version"] == "0.1.1"
    assert ent["pos"] == [3, 1]          # 升级不许把用户拖的格子抹掉
    assert P.app_records()[0]["pos"] == [3, 1]


def test_install_source_upgrade_switches_current_symlink(plugin_home):
    P.install_source(SRC_OK)
    got, _ = P.install_source(SRC_OK.replace("0.1.0", "0.2.0"))
    link = os.path.join(str(plugin_home / "plugins"), "demo", "current")
    assert os.path.islink(link)
    assert os.readlink(link) == "0.2.0"
    assert got["dir"].endswith("0.2.0")


def test_install_source_rejects_zip_bytes(plugin_home):
    got, errs = P.install_source(b"PK\x03\x04garbage")
    assert got is None
    assert errs


def test_set_pos_clears_with_none(plugin_home):
    P.install_source(SRC_OK)
    P.set_pos("demo", [1, 2])
    assert P.read_layout() == {"demo": [1, 2]}
    P.set_pos("demo", None)
    assert P.read_layout() == {}
    assert json.loads(json.dumps(P.load_registry()))["plugins"]["demo"]["id"] == "demo"
