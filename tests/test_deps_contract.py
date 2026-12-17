"""依赖台账与自检：钉住数据结构、探测逻辑、面板接线三件事。

台账（fntv_contracts/deps.py）只放数据；panel_deps.py 负责探测。
这里用注入的 which/exists/access 保证不依赖当前机器装了什么，
只有「真机基线版自检」相关断言才看本机。
"""
from __future__ import annotations

import importlib.util
import os
import sys
import types

import panel_source

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIB = os.path.join(ROOT, "app", "lib")
for _n in [n for n in list(sys.modules)
           if n == "fntv_contracts" or n.startswith("fntv_contracts.")]:
    del sys.modules[_n]
if LIB in sys.path:
    sys.path.remove(LIB)
sys.path.insert(0, LIB)

from fntv_contracts import deps as C_DEPS  # noqa: E402

DEPS_PART = os.path.join(ROOT, "app", "server", "panel_deps.py")
KINDS = {"python", "bin", "py", "bundle", "system"}


def _load_deps_part(appdest=""):
    spec = importlib.util.spec_from_file_location("panel_deps_under_test", DEPS_PART)
    mod = importlib.util.module_from_spec(spec)
    mod._P = types.SimpleNamespace(APPDEST=appdest)
    spec.loader.exec_module(mod)
    return mod


def test_ledger_entries_are_complete_and_unique():
    ids = [d["id"] for d in C_DEPS.DEPS]
    assert len(ids) == len(set(ids)), "依赖 id 重复"
    assert C_DEPS.BY_ID["bwrap"]["hard"] is True
    assert C_DEPS.BY_ID["ffmpeg-trim"]["kind"] == "system"
    for d in C_DEPS.DEPS:
        assert d["kind"] in KINDS, d
        assert isinstance(d["hard"], bool), d
        for key in ("id", "name", "what", "baseline", "missing"):
            assert d.get(key), "%s 缺字段 %s" % (d.get("id"), key)
        if d["kind"] == "bin":
            assert d.get("bins"), d["id"]
        elif d["kind"] == "py":
            assert d.get("module"), d["id"]
        elif d["kind"] == "bundle":
            assert d.get("path") and d.get("deploy"), d["id"]
        elif d["kind"] == "system":
            assert d.get("path"), d["id"]
    assert C_DEPS.HARD and C_DEPS.SOFT
    assert all(d["hard"] for d in C_DEPS.HARD)
    assert all(not d["hard"] for d in C_DEPS.SOFT)


def test_ledger_is_data_only():
    """契约包只放数据：AST 里不能有函数/类/import 语句。"""
    import ast
    path = os.path.join(LIB, "fntv_contracts", "deps.py")
    tree = ast.parse(open(path, encoding="utf-8").read())
    bad = [type(n).__name__ for n in tree.body
           if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef,
                             ast.Import, ast.ImportFrom))]
    assert bad == [], bad


def test_probe_bin_absolute_and_path():
    mod = _load_deps_part()
    assert mod._probe_bin(
        ["/usr/bin/foo", "foo"],
        which=lambda c: None,
        exists=lambda p: p == "/usr/bin/foo",
        access=lambda p, m: True) == "/usr/bin/foo"
    # 绝对路径存在但不可执行 → 不算
    assert mod._probe_bin(
        ["/usr/bin/foo"], which=lambda c: None,
        exists=lambda p: True, access=lambda p, m: False) is None
    # 裸名走 which
    assert mod._probe_bin(
        ["bar"], which=lambda c: "/opt/" + c,
        exists=lambda p: False, access=lambda p, m: True) == "/opt/bar"


def test_report_flags_missing_bwrap_as_hard(tmp_path):
    mod = _load_deps_part(str(tmp_path))
    (tmp_path / "server" / "voice-assets" / "pinyin" / "pypinyin").mkdir(parents=True)
    (tmp_path / "server" / "voice-assets" / "pinyin" / "pypinyin" / "__init__.py").write_text("")
    (tmp_path / "server" / "voice-assets" / "voice-py" / "cffi").mkdir(parents=True)
    (tmp_path / "server" / "voice-assets" / "voice-py" / "cffi" / "__init__.py").write_text("")

    def fake_exists(p):
        return os.path.exists(p) or str(p).startswith(str(tmp_path))

    # 除了 bwrap 其他命令都在
    def fake_which(c):
        return None if c == "bwrap" else "/fake/bin/" + c

    def fake_exists_bins(p):
        if p == "/usr/bin/bwrap":
            return False
        return True

    rep = mod.deps_report(deep=False, which=fake_which, exists=fake_exists_bins,
                          access=lambda p, m: True)
    missing_ids = [i["id"] for i in rep["missing_hard"]]
    assert "bwrap" in missing_ids
    assert rep["ok"] is False
    bwrap = next(i for i in rep["items"] if i["id"] == "bwrap")
    assert bwrap["hard"] and not bwrap["ok"]
    assert "409" in bwrap["missing"] or "拒绝" in bwrap["missing"]
    # 摘要与报告口径一致
    orig = mod.deps_report
    try:
        mod.deps_report = lambda deep=False: rep
        summ = mod.deps_summary()
    finally:
        mod.deps_report = orig
    assert summ["ok"] is False
    assert any("bubblewrap" in x or "bwrap" in x for x in summ["missing"])


def test_bundle_probe_accepts_appdest_or_deploy(tmp_path):
    mod = _load_deps_part(str(tmp_path))
    rel = "server/voice-assets/pinyin/pypinyin/__init__.py"
    f = tmp_path / rel
    f.parent.mkdir(parents=True)
    f.write_text("")
    assert mod._probe_bundle(rel, "/nonexistent/deploy") == str(f)
    # 源目录不在但装机部署副本在 → 也算在
    assert mod._probe_bundle("nope", str(f)) == str(f)
    assert mod._probe_bundle("nope", "/nope") is None


def test_cmd_deps_strict_exit_and_json(capsys):
    mod = _load_deps_part()
    fake_rep = {
        "ok": False, "baseline_at": "x", "verified_on": "y", "verified_date": "z",
        "items": [{"id": "bwrap", "name": "bubblewrap 插件沙箱", "hard": True, "kind": "bin",
                   "ok": False, "found": None, "pkg": "bubblewrap", "module": "",
                   "baseline": "1", "installed": "", "what": "w", "missing": "拒跑", "note": ""}],
        "missing_hard": [{"name": "bubblewrap 插件沙箱"}],
        "missing_soft": [],
    }
    mod.deps_report = lambda deep=False: fake_rep
    args = types.SimpleNamespace(json=False, strict=True)
    assert mod.cmd_deps(args) == 1
    out = capsys.readouterr().out
    assert "bubblewrap 插件沙箱" in out
    assert "apt-get install -y bubblewrap" in out
    args = types.SimpleNamespace(json=True, strict=False)
    assert mod.cmd_deps(args) == 0
    import json as _json
    payload = _json.loads(capsys.readouterr().out)
    assert payload["ok"] is False


def test_panel_wiring_and_ui():
    src = panel_source.read_all()
    assert "panel_deps" in src
    assert '"deps": deps_summary()' in src
    assert 'sub.add_parser("deps")' in src
    assert "运行时依赖" in src
    assert "s.deps.missing" in src
    init = open(os.path.join(LIB, "fntv_contracts", "__init__.py"), encoding="utf-8").read()
    assert "deps" in init and '"deps"' in init


def test_bwrap_is_explicit_install_package():
    """2.7.111 起 bwrap 显式进包表；2.7.112 起包表单一来源在 fntv_contracts.deps。"""
    assert "bubblewrap" in C_DEPS.BASE_PKGS
    assert "bubblewrap" in C_DEPS.DE_EXTRA_PKGS
    assert "bubblewrap" in C_DEPS.PURGE_PKGS
    src = open(os.path.join(ROOT, "app", "server", "panel.py"), encoding="utf-8").read()
    assert "BASE_PKGS = list(C_DEPS.BASE_PKGS)" in src
    assert "DE_EXTRA_PKGS = list(C_DEPS.DE_EXTRA_PKGS)" in src
