"""依赖治理 P1/P2：包名单单一来源、离线 deb 校验、版本基线、第三方许可声明。"""
from __future__ import annotations

import hashlib
import importlib.util
import os
import re
import sys
import types

import panel_source

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIB = os.path.join(ROOT, "app", "lib")
for _n in [n for n in list(sys.modules)
           if n == "fntv_contracts" or n.startswith("fntv_contracts.")]:
    del sys.modules[_n]
sys.path.insert(0, LIB)
from fntv_contracts import deps as C_DEPS  # noqa: E402

INSTALL_PART = os.path.join(ROOT, "app", "server", "panel_install.py")


def _load_install_part(tmp_path):
    spec = importlib.util.spec_from_file_location("panel_install_p1_test", INSTALL_PART)
    mod = importlib.util.module_from_spec(spec)
    logs = []
    debs = tmp_path / "bundle" / "debs"
    manifest = tmp_path / "bundle" / "debs.sha256"
    mod._P = types.SimpleNamespace(
        os=os, re=re, hashlib=hashlib,
        log=lambda m: logs.append(str(m)),
        BUNDLE_DEBS_DIR=str(debs),
        BUNDLE_DEBS_MANIFEST=str(manifest),
    )
    spec.loader.exec_module(mod)
    return mod, debs, manifest, logs


# ---------------------------------------------------------------- P1 包名单
def test_package_lists_are_single_sourced_from_contract():
    panel = open(os.path.join(ROOT, "app", "server", "panel.py"), encoding="utf-8").read()
    for name in ("TV_DE_PKGS", "BASE_PKGS", "DE_EXTRA_PKGS", "AUDIO_PKGS", "PURGE_PKGS"):
        assert f"{name} = list(C_DEPS.{name})" in panel, name
    assert "LEGACY_OPTIONAL_PKGS = tuple(C_DEPS.LEGACY_OPTIONAL_PKGS)" in panel
    assert "for pkg in _P.PURGE_PKGS:" in panel_source.read_all()

    uninstall = open(os.path.join(ROOT, "cmd", "uninstall_init"), encoding="utf-8").read()
    # 卸载脚本不再手抄包名清单，兜底读打包时生成的 txt
    assert "xfce4 xfce4-goodies" not in uninstall
    assert "fntv-purge-pkgs.txt" in uninstall
    assert "tr -cd 'a-zA-Z0-9.+- '" in uninstall

    gen = open(os.path.join(ROOT, "cmd", "fntv-purge-pkgs.txt"), encoding="utf-8").read()
    pkgs = [ln.strip() for ln in gen.splitlines()
            if ln.strip() and not ln.strip().startswith("#")]
    assert pkgs == list(C_DEPS.PURGE_FALLBACK_PKGS)
    for must in ("openbox", "bubblewrap", "pulseaudio", "firefox-esr", "xfce4"):
        assert must in pkgs


def test_build_generates_purge_list_and_checks_bundle_manifest():
    build = open(os.path.join(ROOT, "tools", "build_fpk.sh"), encoding="utf-8").read()
    assert "bundle_debs_manifest.py\" --check" in build
    assert "fntv-purge-pkgs.txt" in build
    assert "PURGE_FALLBACK_PKGS" in build
    assert "THIRD_PARTY_NOTICES.md" in build
    assert "C_DEPS.THIRD_PARTY" in build


# ---------------------------------------------------------------- P1 离线 deb
def test_manifest_parse_rejects_bad_paths(tmp_path):
    mod, _debs, _manifest, logs = _load_install_part(tmp_path)
    p = tmp_path / "bad.sha256"
    h = "0" * 64
    p.write_text("%s  ../evil.deb\n%s  sub/x.deb\n%s  ok.deb\nnotahash  y.deb\n" % (h, h, h))
    entries, errs = mod.bundle_manifest_entries(str(p))
    assert "ok.deb" in entries
    assert len(errs) == 3, errs


def test_verify_bundle_debs_good_tampered_missing_extra(tmp_path):
    mod, debs, manifest, logs = _load_install_part(tmp_path)
    debs.mkdir(parents=True)
    deb = debs / "demo_1.0_amd64.deb"
    deb.write_bytes(b"fake-deb-payload")
    digest = hashlib.sha256(deb.read_bytes()).hexdigest()
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text("# comment\n%s  demo_1.0_amd64.deb\n" % digest, encoding="utf-8")

    assert mod.verify_bundle_debs() == [str(deb)]
    assert mod.bundle_debs() == [str(deb)]
    assert any("校验通过" in x for x in logs)

    # 篡改 1 字节 → fail-closed 全部拒绝
    deb.write_bytes(b"fake-deb-payloaX")
    logs.clear()
    assert mod.verify_bundle_debs() == []
    assert any("sha256 不符" in x for x in logs)

    # 修回后多放一个未登记 deb → 拒绝
    deb.write_bytes(b"fake-deb-payload")
    extra = debs / "extra.deb"
    extra.write_bytes(b"x")
    logs.clear()
    assert mod.verify_bundle_debs() == []
    assert any("未登记" in x for x in logs)
    extra.unlink()

    # 清单缺失 → 包内有 deb 也拒绝
    manifest.unlink()
    logs.clear()
    assert mod.verify_bundle_debs() == []
    assert any("无法读取离线依赖清单" in x for x in logs)

    # 无离线 deb 目录/空目录 → 空列表且不报错
    assert mod.verify_bundle_debs(debs=[]) == []


def test_bundle_manifest_tool_write_and_check(tmp_path):
    tool = os.path.join(ROOT, "tools", "bundle_debs_manifest.py")
    spec = importlib.util.spec_from_file_location("bundle_tool_under_test", tool)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    debs = tmp_path / "app" / "bundle" / "debs"
    debs.mkdir(parents=True)
    (debs / "a.deb").write_bytes(b"aaa")
    n, mpath = mod.write(str(tmp_path))
    assert n == 1 and os.path.isfile(mpath)
    rc, msgs = mod.check(str(tmp_path))
    assert rc == 0, msgs
    (debs / "a.deb").write_bytes(b"tampered")
    rc, msgs = mod.check(str(tmp_path))
    assert rc == 1 and any("sha256 不符" in m for m in msgs)


# ---------------------------------------------------------------- P1 版本基线
def test_baseline_covers_all_current_install_packages():
    for pkg in (C_DEPS.TV_DE_PKGS + C_DEPS.BASE_PKGS +
                C_DEPS.DE_EXTRA_PKGS + C_DEPS.AUDIO_PKGS):
        assert pkg in C_DEPS.BASELINE_PKGS, "缺少基线版本：" + pkg
    assert C_DEPS.BASELINE_PKGS["bubblewrap"] == "0.8.0-2+deb12u1"


def test_deep_report_reports_baseline_drift(monkeypatch):
    part = os.path.join(ROOT, "app", "server", "panel_deps.py")
    spec = importlib.util.spec_from_file_location("panel_deps_p1_test", part)
    mod = importlib.util.module_from_spec(spec)
    mod._P = types.SimpleNamespace(APPDEST="")
    spec.loader.exec_module(mod)
    fake_versions = {p: v for p, v in C_DEPS.BASELINE_PKGS.items()}
    fake_versions["bubblewrap"] = "9.9.9-drift"
    mod._apt_versions = lambda pkgs: {p: fake_versions.get(p, "") for p in pkgs}
    rep = mod.deps_report(deep=True, which=lambda c: "/fake/" + c,
                          exists=lambda p: True, access=lambda p, m: True)
    bv = rep["baseline_versions"]
    assert bv["checked"] is True
    assert [d["pkg"] for d in bv["drift"]] == ["bubblewrap"]
    assert bv["total"] == len(C_DEPS.BASELINE_PKGS)


def test_cmd_deps_prints_baseline_drift():
    part = os.path.join(ROOT, "app", "server", "panel_deps.py")
    spec = importlib.util.spec_from_file_location("panel_deps_p1_cli_test", part)
    mod = importlib.util.module_from_spec(spec)
    mod._P = types.SimpleNamespace(APPDEST="")
    spec.loader.exec_module(mod)
    mod.deps_report = lambda deep=False: {
        "ok": True, "items": [], "missing_hard": [], "missing_soft": [],
        "baseline_at": "2.7.112", "verified_on": "test", "verified_date": "2026-12-17",
        "baseline_versions": {
            "checked": True, "total": 2, "ok_count": 1,
            "drift": [{"pkg": "mpv", "expected": "0.35.1-4", "installed": "0.36.0-1"}],
            "items": [],
        },
    }
    import io
    from contextlib import redirect_stdout
    buf = io.StringIO()
    with redirect_stdout(buf):
        mod.cmd_deps(types.SimpleNamespace(json=False, strict=True))
    out = buf.getvalue()
    assert "版本基线" in out
    assert "mpv" in out and "0.36.0-1" in out and "0.35.1-4" in out


# ---------------------------------------------------------------- P2 第三方
def test_third_party_contract_matches_files_and_notices():
    notices_path = os.path.join(ROOT, "app", "server", "voice-assets", "THIRD_PARTY_NOTICES.md")
    notices = open(notices_path, encoding="utf-8").read()
    ids = [t["id"] for t in C_DEPS.THIRD_PARTY]
    assert len(ids) == len(set(ids))
    for comp in C_DEPS.THIRD_PARTY:
        for key in ("id", "name", "version", "license", "source", "files",
                    "license_files", "usage"):
            assert comp.get(key), (comp.get("id"), key)
        assert comp["source"].startswith("https://")
        assert comp["name"] in notices
        assert comp["version"] in notices or comp["license"] in notices
        for rel in comp["license_files"]:
            full = os.path.join(ROOT, "app", rel)
            assert os.path.isfile(full), "缺少许可证文件 " + rel
            assert os.path.getsize(full) > 200, "许可证文件为空 " + rel
        prefix = os.path.join(ROOT, "app", comp["files"].split("*", 1)[0])
        assert os.path.exists(prefix), "随包文件不存在 " + comp["files"]
    assert "GPL-3.0-or-later" in notices and "Apache-2.0" in notices
    assert "MIT-0" in notices and "MPL-2.0 AND MIT" in notices
    assert "vosk" in notices and "不随包" in notices


def test_dev_deps_are_listed_separately_from_runtime_ledger():
    runtime_ids = {d["id"] for d in C_DEPS.DEPS}
    assert C_DEPS.DEV_DEPS
    for d in C_DEPS.DEV_DEPS:
        assert d["name"] and d["use"]
        assert d["name"] not in runtime_ids
    docs = open(os.path.join(ROOT, "docs", "dependencies.md"), encoding="utf-8").read()
    assert "DEV_DEPS" in docs or "开发依赖" in docs


def test_panel_display_deploys_notices_and_licenses():
    src = panel_source.read_all()
    assert "THIRD_PARTY_NOTICES.md" in src
    assert '"/usr/local/share/fnos-tv"' in src or "usr/local/share/fnos-tv" in src
    assert "随包第三方许可证已部署" in src
