"""依赖治理兼容层：旧 apt 包名单隔离、离线 deb 校验、第三方许可声明。

当前包用户架构（2.7.144+）的运行依赖台账在 fntv_contracts/deps.py；
旧 root/apt 包表只在 legacy_apt.py 里保留历史兼容，不再进入运行自检。
"""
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
from fntv_contracts import legacy_apt as C_LEGACY  # noqa: E402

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


# ---------------------------------------------------------------- P1 旧包名单隔离
def test_legacy_package_lists_are_single_sourced_from_legacy_module():
    panel = open(os.path.join(ROOT, "app", "server", "panel.py"), encoding="utf-8").read()
    for name in ("TV_DE_PKGS", "BASE_PKGS", "DE_EXTRA_PKGS", "AUDIO_PKGS", "PURGE_PKGS"):
        assert f"{name} = list(C_LEGACY.{name})" in panel, name
    assert "LEGACY_OPTIONAL_PKGS = tuple(C_LEGACY.LEGACY_OPTIONAL_PKGS)" in panel
    assert "for pkg in _P.PURGE_PKGS:" in panel_source.read_all()
    assert "legacy_apt as C_LEGACY" in panel

    uninstall = open(os.path.join(ROOT, "cmd", "uninstall_init"), encoding="utf-8").read()
    assert "xfce4 xfce4-goodies" not in uninstall

    gen = open(os.path.join(ROOT, "cmd", "fntv-purge-pkgs.txt"), encoding="utf-8").read()
    pkgs = [ln.strip() for ln in gen.splitlines()
            if ln.strip() and not ln.strip().startswith("#")]
    assert pkgs == list(C_LEGACY.PURGE_FALLBACK_PKGS)
    for must in ("openbox", "bubblewrap", "pulseaudio", "firefox-esr", "xfce4"):
        assert must in pkgs


def test_runtime_ledger_has_no_apt_fields_or_legacy_tables():
    for d in C_DEPS.DEPS:
        assert not d.get("pkg"), d["id"]
    for attr in ("TV_DE_PKGS", "BASE_PKGS", "AUDIO_PKGS", "DE_EXTRA_PKGS",
                 "PURGE_PKGS", "PURGE_FALLBACK_PKGS", "BASELINE_PKGS",
                 "BUNDLE_DEBS_DIRNAME", "BUNDLE_DEBS_MANIFEST_NAME"):
        assert not hasattr(C_DEPS, attr), attr
    # 当前真正需要声明的运行环境都在随包 vendor/bundle 或系统解释器里
    kinds = {d["kind"] for d in C_DEPS.DEPS}
    assert kinds <= {"python", "vendor", "bundle", "sys-py", "system"}
    for want in ("bwrap", "mpv", "pyqt6", "display-session",
                 "x11-tools", "pulseaudio", "alsa-utils", "websockets"):
        assert want in C_DEPS.BY_ID, want
    assert "qtwebengine" not in C_DEPS.BY_ID
    # 随包录音客户端：唤醒/语音键都依赖 parecord，缺了会误报「没有麦克风」
    assert "vendor/bin/parecord" in C_DEPS.BY_ID["pulseaudio"]["paths"]
    assert "vendor/bin/paplay" in C_DEPS.BY_ID["pulseaudio"]["paths"]


def test_build_generates_purge_list_and_checks_bundle_manifest():
    build = open(os.path.join(ROOT, "tools", "build_fpk.sh"), encoding="utf-8").read()
    # 包用户架构不打包离线 deb，也不再做 deb 清单包装前校验
    assert "bundle_debs_manifest" not in build
    assert "fntv-purge-pkgs.txt" in build
    assert "legacy_apt as C_LEGACY" in build
    assert "PURGE_FALLBACK_PKGS" in build
    assert "THIRD_PARTY_NOTICES.md" in build
    assert "C_DEPS.THIRD_PARTY" in build


# ---------------------------------------------------------------- P1 离线 deb（旧架构兼容）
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

    deb.write_bytes(b"fake-deb-payloaX")
    logs.clear()
    assert mod.verify_bundle_debs() == []
    assert any("sha256 不符" in x for x in logs)

    deb.write_bytes(b"fake-deb-payload")
    extra = debs / "extra.deb"
    extra.write_bytes(b"x")
    logs.clear()
    assert mod.verify_bundle_debs() == []
    assert any("未登记" in x for x in logs)
    extra.unlink()

    manifest.unlink()
    logs.clear()
    assert mod.verify_bundle_debs() == []
    assert any("无法读取离线依赖清单" in x for x in logs)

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
