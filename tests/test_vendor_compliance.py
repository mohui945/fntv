"""vendor 供应链合规：固定基线、逐文件哈希、SBOM、许可证与 MIT 范围。

这些测试不要求 app/vendor（被 gitignore，构建时生成），只验证仓库内锁定的
基线/许可证/声明/构建钩子与契约一致，避免后续改动绕过供应链校验。
"""
from __future__ import annotations

import hashlib
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASELINE_PATH = os.path.join(ROOT, "tools", "vendor_baseline.json")
NOTICE_PATH = os.path.join(ROOT, "THIRD_PARTY_NOTICES.md")


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _baseline():
    with open(BASELINE_PATH, encoding="utf-8") as fh:
        return json.load(fh)


def test_baseline_host_and_schema_locked():
    b = _baseline()
    assert b["schema"] == 1
    assert b["host"] == {"os": "debian", "release": "12", "codename": "bookworm",
                         "arch": "amd64", "libc": "2.36", "python": "3.11"}
    assert b["host_verified"] == b["host"]
    assert b["lock_version"] >= 1
    # 关键离线 deb 与哈希锁定
    assert b["deb_blobs"]["ffmpeg"]["sha256"] == (
        "2ba8ead87657c123ce6de2de5ecdbc1fb4ead9a4b317b85b8ec41e16c890fe01")
    assert b["deb_blobs"]["xwayland"]["sha256"] == (
        "ab9234a54433c69593983ffdcd92bfe4882ff0a6302fcc1e64607da35682c631")
    assert b["deb_blobs"]["ffmpeg"]["version"] == "7:5.1.9-0+deb12u1"
    assert b["deb_blobs"]["xwayland"]["version"] == "2:22.1.9-1"
    # fnOS trim 不得再作为独立组件进入供应商清单
    assert "trim" not in b["packages"] and "trim" not in b["components"]
    assert b["lib_redirects"]["libstdc++.so.6"].endswith("libstdc++.so.6.0.30")
    assert b["lib_redirects"]["libzmq.so.5"].endswith("libzmq.so.5.2.4")


def test_baseline_components_files_and_licenses_complete():
    b = _baseline()
    assert len(b["packages"]) >= 300
    assert set(b["components"]) == {"fnos-tv-cage", "fnos-tv-va-shim"}
    assert len(b["files"]) == 1454
    assert sum(1 for v in b["files"].values() if v.startswith("link:")) == 300
    # 真实 libva/libva-drm/libgbm/libdrm 跟随目标机 fnOS，不能随包构建机版本
    for gone in ("lib/libva.so.2", "lib/libva-drm.so.2", "lib/libgbm.so.1",
                 "lib/libdrm.so.2"):
        assert gone not in b["files"], gone
    for pkg in ("libgbm1", "libdrm2", "libva2", "libva-drm2",
                "libva-x11-2", "libva-wayland2"):
        assert pkg not in b["packages"], pkg
    # 只打包自建 VA 显示入口垫片（无 libva 内部 ABI 依赖）
    assert b["files"]["lib/libva-x11.so.2"] == (
        "61dc8e36abaa635232e3099ae163bc23e72187e9e77c56f2595f02ae44d8c2cc")
    assert b["files"]["lib/libva-wayland.so.2"] == (
        "a775473c74bbe984e6d6ad354ccde243797b00ff2eedcac86f55bc5e60ed395f")
    assert os.path.isfile(os.path.join(ROOT, "tools", "vendor-prebuilt",
                                       "libva-x11.so.2"))
    assert os.path.isfile(os.path.join(ROOT, "tools", "vendor-prebuilt",
                                       "va_shim.c"))
    # 每个组件都要有非空 SPDX 表达式、源码链接/来源与许可证原文
    for cid, meta in list(b["packages"].items()) + list(b["components"].items()):
        assert meta.get("license"), cid
        assert meta.get("license_file"), cid
        assert meta.get("source_url") or meta.get("source"), cid
        lf = meta["license_file"]
        assert lf in b["license_files"], (cid, lf)
        assert os.path.isfile(os.path.join(ROOT, lf)), "缺少许可证原文 " + lf
        assert os.path.getsize(os.path.join(ROOT, lf)) > 100, "许可证原文过小 " + lf
        assert _sha256(os.path.join(ROOT, lf)) == b["license_files"][lf], cid
        if meta.get("copyright_sha256"):
            assert _sha256(os.path.join(ROOT, lf)) == meta["copyright_sha256"], cid
    # ffmpeg 不是 LGPL 误判，而是启用 --enable-gpl 的 Debian 二进制
    assert b["packages"]["ffmpeg"]["license"] == "GPL-2.0-or-later"
    assert "lib/libstdc++.so.6" in b["files"]
    # 许可证文件 total 包含 debian/common/custom
    prefixes = {p.split("/")[2] for p in b["license_files"] if p.startswith("app/vendor-licenses/")}
    assert {"debian", "common", "custom"} <= prefixes


def test_notices_document_scope_and_hash():
    b = _baseline()
    assert _sha256(NOTICE_PATH) == b["notices_sha256"]
    text = open(NOTICE_PATH, encoding="utf-8").read()
    assert "MIT 许可证**只覆盖本项目原创源码" in text
    assert "不表示整个 FPK 都是 MIT" in text
    assert "app/vendor/VENDOR_MANIFEST.json" in text
    assert "app/vendor/SBOM.cdx.json" in text
    assert "CycloneDX 1.5" in text
    assert "package-vendor" not in text
    for must in ("qt6-base", "QtWebEngine", "mpv", "PulseAudio", "ffmpeg", "xwayland",
                 "cage", "libva", "espeak-ng", "bubblewrap"):
        assert must.lower() in text.lower(), must
    # 逐组件表必须覆盖全部 Debian 包与项目组件
    for cid in list(b["packages"]) + list(b["components"]):
        assert cid in text, "声明缺少组件 " + cid
    assert "sources.debian.org/src/ffmpeg/7:5.1.9-0+deb12u1/" in text
    assert "2ba8ead87657c123ce6de2de5ecdbc1fb4ead9a4b317b85b8ec41e16c890fe01" in text
    assert "ab9234a54433c69593983ffdcd92bfe4882ff0a6302fcc1e64607da35682c631" in text
    assert "enable-nonfree" in text


def test_readme_and_voice_notice_scope_consistent():
    readme = open(os.path.join(ROOT, "README.md"), encoding="utf-8").read()
    lic = readme[readme.index("## 许可"):]
    assert "MIT 仅覆盖本项目原创代码" in lic
    assert "不覆盖随包分发的第三方" in lic
    assert "THIRD_PARTY_NOTICES.md" in lic
    voice = open(os.path.join(ROOT, "app", "server", "voice-assets",
                              "THIRD_PARTY_NOTICES.md"), encoding="utf-8").read()
    assert "不是运行时安装的系统包" in voice
    assert "不覆盖上述随包第三方组件" in voice
    assert "不在本目录重复分发" not in voice


def test_build_and_lock_tools_enforce_supply_chain():
    build = open(os.path.join(ROOT, "tools", "build_fpk.sh"), encoding="utf-8").read()
    assert 'prepare_vendor.py" "$BUILD/$APPNAME/app/vendor"' in build
    assert "vendor_lock.py\" verify" in build
    assert "vendor-baseline.json" in build
    assert "app/THIRD_PARTY_NOTICES.md" in build
    for token in ("VENDOR_MANIFEST.json", "SBOM.cdx.json", "baseline_sha256",
                  "manifest_sha256", "license_files", "got == want",
                  "包内 vendor 文件哈希与锁定基线不一致", "包内许可证哈希不符"):
        assert token in build, token
    lock = open(os.path.join(ROOT, "tools", "vendor_lock.py"), encoding="utf-8").read()
    assert "LICENSE_OVERRIDES" in lock
    assert "旧式自由文本 copyright" in lock
    assert "GPL-3.0-or-later WITH GCC-exception-3.1" in lock
    assert "verify_vendor_tree" in lock
    prep = open(os.path.join(ROOT, "tools", "prepare_vendor.py"), encoding="utf-8").read()
    assert "构建宿主不在固定基线内" in prep
    assert "lib_redirects" in prep
    assert "--unlocked" in prep
    assert '"libgbm.so.1"' in prep
    assert '"libdrm.so.2"' in prep
    assert '"libva.so.2"' in prep
    assert "HOST_GPU_LIBS" in prep
    assert "fnos-tv-va-shim" in prep
    assert "libva-x11.so.2" in prep


def test_deps_contract_exposes_vendor_baseline_data():
    lib = os.path.join(ROOT, "app", "lib")
    for n in [n for n in list(sys.modules) if n.startswith("fntv_contracts")]:
        del sys.modules[n]
    if lib not in sys.path:
        sys.path.insert(0, lib)
    from fntv_contracts import deps as C_DEPS
    vb = C_DEPS.VENDOR_BASELINE
    assert vb["schema"] == 1
    assert vb["host"] == {"os": "debian", "release": "12", "codename": "bookworm",
                          "arch": "amd64", "libc": "2.36", "python": "3.11"}
    assert vb["manifest"] == "vendor/VENDOR_MANIFEST.json"
    assert vb["sbom"] == "vendor/SBOM.cdx.json"
    assert vb["notices"] == "THIRD_PARTY_NOTICES.md"
    assert vb["license_dir"] == "vendor-licenses"
    assert "MIT" in vb["note"] and "第三方" in vb["note"]
    # 依赖台账 ffmpeg 条目应写清楚 Debian 官方包而非“与 mpv 同一套 libav”
    assert "5.1.9-0+deb12u1" in C_DEPS.BY_ID["ffmpeg"]["baseline"]
    docs = open(os.path.join(ROOT, "docs", "dependencies.md"), encoding="utf-8").read()
    assert "tools/vendor_baseline.json" in docs
    assert "CycloneDX 1.5" in docs
    assert "GPL-2.0-or-later" in docs
    assert "不再运行时 `apt-get download`" in docs
