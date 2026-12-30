"""运行时依赖台账与自检：钉住数据结构、探测逻辑、面板接线三件事。

台账（fntv_contracts/deps.py）只放数据，描述包用户架构下真正的运行依赖
（随包 vendor/bundle + 系统 Python）；旧 root/apt 包表已隔离到 legacy_apt.py。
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
from fntv_contracts import legacy_apt as C_LEGACY  # noqa: E402

DEPS_PART = os.path.join(ROOT, "app", "server", "panel_deps.py")
KINDS = {"python", "vendor", "bundle", "sys-py", "system"}
RETIRED_IDS = {
    "openbox", "xorg", "lightdm", "picom", "xcompmgr",
    "ffmpeg-trim", "python3-websockets",
}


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
    assert C_DEPS.BY_ID["bwrap"]["kind"] == "vendor"
    assert C_DEPS.BY_ID["mpv"]["kind"] == "vendor"
    for d in C_DEPS.DEPS:
        assert d["kind"] in KINDS, d
        assert isinstance(d["hard"], bool), d
        for key in ("id", "name", "what", "baseline", "missing"):
            assert d.get(key), "%s 缺字段 %s" % (d.get("id"), key)
        if d["kind"] == "vendor":
            paths = d.get("paths") or []
            assert paths, d["id"]
            assert all(isinstance(p, str) and p.startswith("vendor/") for p in paths), d["id"]
            assert isinstance(bool(d.get("executable")), bool)
            assert "pkg" not in d, d["id"]
        elif d["kind"] == "bundle":
            assert d.get("path") and d.get("deploy"), d["id"]
        elif d["kind"] == "sys-py":
            assert d.get("module"), d["id"]
        elif d["kind"] == "python":
            assert d.get("min"), d["id"]
        elif d["kind"] == "system":
            assert d.get("path"), d["id"]
    assert C_DEPS.HARD and C_DEPS.SOFT
    assert all(d["hard"] for d in C_DEPS.HARD)
    assert all(not d["hard"] for d in C_DEPS.SOFT)
    # 旧架构条目不得再混进当前台账
    assert not (set(ids) & RETIRED_IDS), set(ids) & RETIRED_IDS
    # 当前台账不应再声明 apt 包名/离线 deb/dpkg 基线
    for d in C_DEPS.DEPS:
        assert not d.get("pkg"), "当前依赖不应走 apt：" + d["id"]
    for attr in ("TV_DE_PKGS", "BASE_PKGS", "PURGE_PKGS",
                 "BUNDLE_DEBS_DIRNAME", "BASELINE_PKGS"):
        assert not hasattr(C_DEPS, attr), attr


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
    assert mod._probe_bin(
        ["/usr/bin/foo"], which=lambda c: None,
        exists=lambda p: True, access=lambda p, m: False) is None
    assert mod._probe_bin(
        ["bar"], which=lambda c: "/opt/" + c,
        exists=lambda p: False, access=lambda p, m: True) == "/opt/bar"


def test_probe_vendor_requires_group_and_exec_bit(tmp_path):
    mod = _load_deps_part(str(tmp_path))
    v = tmp_path / "vendor" / "bin"
    v.mkdir(parents=True)
    (v / "cage").write_text("x")
    (v / "Xwayland").write_text("x")
    assert mod._probe_vendor(["vendor/bin/cage", "vendor/bin/Xwayland"],
                             executable=True,
                             exists=lambda p: (v / os.path.basename(p)).exists(),
                             access=lambda p, m: True) == str(tmp_path / "vendor")
    # 组内缺一个就整组判缺失
    assert mod._probe_vendor(["vendor/bin/cage", "vendor/bin/missing"],
                             executable=True,
                             exists=lambda p: (v / os.path.basename(p)).exists(),
                             access=lambda p, m: True) is None
    # 可执行位不满足也判缺失
    assert mod._probe_vendor(["vendor/bin/cage"], executable=True,
                             exists=lambda p: True,
                             access=lambda p, m: False) is None


def test_report_flags_missing_bwrap_as_hard(tmp_path, monkeypatch):
    mod = _load_deps_part(str(tmp_path))
    monkeypatch.delenv("FNOS_TV_VENDOR", raising=False)
    (tmp_path / "server" / "voice-assets" / "pinyin" / "pypinyin").mkdir(parents=True)
    (tmp_path / "server" / "voice-assets" / "pinyin" / "pypinyin" / "__init__.py").write_text("")
    (tmp_path / "server" / "voice-assets" / "voice-py" / "cffi").mkdir(parents=True)
    (tmp_path / "server" / "voice-assets" / "voice-py" / "cffi" / "__init__.py").write_text("")
    (tmp_path / "server" / "voice-assets" / "tts").mkdir(parents=True)
    (tmp_path / "server" / "voice-assets" / "tts" / "espeak-ng").write_text("")

    def fake_exists_bins(p):
        return not str(p).endswith("/vendor/bin/bwrap")

    rep = mod.deps_report(which=lambda c: None, exists=fake_exists_bins,
                          access=lambda p, m: True)
    missing_ids = [i["id"] for i in rep["missing_hard"]]
    assert "bwrap" in missing_ids
    assert rep["ok"] is False
    bwrap = next(i for i in rep["items"] if i["id"] == "bwrap")
    assert bwrap["hard"] and not bwrap["ok"]
    assert "拒跑" in bwrap["missing"] or "无法启动" in bwrap["missing"]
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
    assert mod._probe_bundle("nope", str(f)) == str(f)
    assert mod._probe_bundle("nope", "/nope") is None


def test_cmd_deps_strict_exit_and_no_apt_fix(capsys):
    mod = _load_deps_part()
    fake_rep = {
        "ok": False, "baseline_at": "x", "verified_on": "y", "verified_date": "z",
        "items": [{"id": "bwrap", "name": "bubblewrap 插件沙箱（随包）",
                   "hard": True, "kind": "vendor", "ok": False, "found": None,
                   "pkg": "", "module": "", "paths": ["vendor/bin/bwrap"],
                   "baseline": "1", "installed": "", "what": "w",
                   "missing": "拒跑", "note": ""}],
        "missing_hard": [{"name": "bubblewrap 插件沙箱（随包）"}],
        "missing_soft": [],
    }
    mod.deps_report = lambda deep=False: fake_rep
    args = types.SimpleNamespace(json=False, strict=True)
    assert mod.cmd_deps(args) == 1
    out = capsys.readouterr().out
    assert "bubblewrap 插件沙箱（随包）" in out
    assert "重新安装当前应用包" in out
    assert "apt-get install" not in out
    args = types.SimpleNamespace(json=True, strict=False)
    assert mod.cmd_deps(args) == 0
    import json as _json
    payload = _json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert "baseline_versions" not in payload


def test_panel_wiring_and_ui():
    src = panel_source.read_all()
    assert "panel_deps" in src
    assert '"deps": deps_summary()' in src
    assert 'sub.add_parser("deps")' in src
    assert "运行时依赖" in src
    assert "s.deps.missing" in src
    init = open(os.path.join(LIB, "fntv_contracts", "__init__.py"), encoding="utf-8").read()
    assert "deps" in init and '"deps"' in init


def test_legacy_apt_lists_are_separated_from_runtime_ledger():
    """2.7.144 后包用户模式不再用 apt 包表；旧名单只存在 legacy_apt 兼容层。"""
    assert "bubblewrap" in C_LEGACY.BASE_PKGS
    assert "bubblewrap" in C_LEGACY.DE_EXTRA_PKGS
    assert "bubblewrap" in C_LEGACY.PURGE_PKGS
    src = open(os.path.join(ROOT, "app", "server", "panel.py"), encoding="utf-8").read()
    assert "from fntv_contracts import api as C_API, apps as C_APPS, legacy_apt as C_LEGACY" in src
    assert "TV_DE_PKGS = list(C_LEGACY.TV_DE_PKGS)" in src
    assert "BASE_PKGS = list(C_LEGACY.BASE_PKGS)" in src
    assert "C_DEPS" not in src
