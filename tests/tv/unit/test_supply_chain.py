# coding: utf-8
"""供应链工具测试：依赖锁、FPK 规范化可复现、发布 SBOM 与 Ed25519 签名/验签。"""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
TOOLS = ROOT / "tools"
PY = sys.executable


def _tar_bytes(entries, mtime=1234567890, uid=1000, gid=1001) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.GNU_FORMAT) as tf:
        for name, data in sorted(entries.items()):
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            ti.mode = 0o644
            ti.mtime = mtime
            ti.uid = uid
            ti.gid = gid
            tf.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


def _gz(data: bytes, mtime=0) -> bytes:
    buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buf, mtime=mtime, compresslevel=9) as gz:
        gz.write(data)
    return buf.getvalue()


def _make_fake_fpk(path: Path, *, inner_mtime: int, uid: int, gid: int, outer_mtime: int) -> None:
    vendor_manifest = {
        "schema": 1,
        "app": "fnos-desktop",
        "app_version": "9.9.9",
        "manifest_sha256": "test",
        "files": [
            {"path": "bin/foo", "type": "file", "component": "foo", "sha256": "x"},
        ],
    }
    vendor_sbom = {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "serialNumber": "urn:uuid:11111111-1111-4111-8111-111111111111",
        "version": 1,
        "metadata": {"timestamp": "1970-01-01T00:00:00Z"},
        "components": [{
            "type": "library",
            "bom-ref": "pkg:generic/foo@1.0",
            "name": "foo",
            "version": "1.0",
            "licenses": [{"expression": "MIT"}],
        }],
    }
    app_entries = {
        "vendor/bin/foo": b"#!/bin/sh\necho foo\n",
        "vendor/VENDOR_MANIFEST.json": json.dumps(vendor_manifest).encode(),
        "vendor/SBOM.cdx.json": json.dumps(vendor_sbom).encode(),
        "server/panel.py": b"print('hello')\n",
    }
    app_tgz = _gz(_tar_bytes(app_entries, mtime=inner_mtime, uid=uid, gid=gid), mtime=outer_mtime)
    md5 = hashlib.md5(app_tgz).hexdigest()
    manifest = ("appname = fnos-desktop\nversion = 2.7.217\nchecksum = %s\n" % md5).encode()
    outer = {
        "app.tgz": app_tgz,
        "manifest": manifest,
        "LICENSE": b"MIT\n",
        "cmd/main": b"#!/bin/sh\n",
    }
    path.write_bytes(_gz(_tar_bytes(outer, mtime=outer_mtime, uid=uid, gid=gid), mtime=outer_mtime))


def _run(script: str, *args: str, env=None) -> subprocess.CompletedProcess:
    return subprocess.run([PY, str(TOOLS / script), *args], cwd=ROOT, text=True,
                          capture_output=True, env=env)


def test_deps_lock_matches_repo():
    proc = _run("deps_lock.py", "verify")
    assert proc.returncode == 0, proc.stderr
    lock = json.loads((ROOT / "deps.lock.json").read_text(encoding="utf-8"))
    manifest_version = next(
        line.split("=", 1)[1].strip()
        for line in (ROOT / "manifest").read_text(encoding="utf-8").splitlines()
        if line.startswith("version")
    )
    assert lock["version"] == manifest_version
    assert lock["vendor"]["license_files_count"] > 300
    assert len(lock["voice_assets"]["components"]) == 8
    assert len(lock["dev_dependencies"]["packages"]) >= 10
    assert lock["dev_dependencies"]["sha256"] == hashlib.sha256(
        (ROOT / "requirements-dev.lock").read_bytes()).hexdigest()


def test_canonicalize_prepare_and_verify(tmp_path):
    a = tmp_path / "a.fpk"
    b = tmp_path / "b.fpk"
    _make_fake_fpk(a, inner_mtime=100, uid=1000, gid=1001, outer_mtime=100)
    _make_fake_fpk(b, inner_mtime=200, uid=0, gid=0, outer_mtime=200)
    assert a.read_bytes() != b.read_bytes()

    epoch = "1700000000"
    for fp in (a, b):
        proc = _run("release_artifact.py", "canonicalize", "--fpk", str(fp), "--epoch", epoch)
        assert proc.returncode == 0, proc.stderr
    assert a.read_bytes() == b.read_bytes()

    proc = _run("release_artifact.py", "prepare", "--fpk", str(a), "--root", str(ROOT), "--epoch", epoch)
    assert proc.returncode == 0, proc.stderr
    assert (tmp_path / "a.fpk.cdx.json").exists()
    sbom = json.loads((tmp_path / "a.fpk.cdx.json").read_text(encoding="utf-8"))
    assert sbom["bomFormat"] == "CycloneDX" and sbom["specVersion"] == "1.5"
    assert sbom["metadata"]["timestamp"] == "2023-11-14T22:13:20Z"
    props = {p["name"]: p["value"] for p in sbom["metadata"]["component"]["properties"]}
    assert props["fntv:fpk-sha256"] == hashlib.sha256(a.read_bytes()).hexdigest()
    assert any(c["name"] == "foo" for c in sbom["components"])
    assert any(p["name"] == "fntv:release-layer" and p["value"] == "voice-assets"
               for c in sbom["components"] for p in c.get("properties", []))

    proc = _run("release_artifact.py", "verify", "--fpk", str(a), "--root", str(ROOT))
    assert proc.returncode == 0, proc.stderr

    # 篡改任意字节必须失败
    data = bytearray(a.read_bytes())
    data[-1] ^= 0x01
    a.write_bytes(bytes(data))
    proc = _run("release_artifact.py", "verify", "--fpk", str(a), "--root", str(ROOT))
    assert proc.returncode != 0


def test_ed25519_sign_and_verify(tmp_path):
    key = tmp_path / "release-key.pem"
    pub = tmp_path / "release-pub.pem"
    subprocess.run(["openssl", "genpkey", "-algorithm", "ED25519", "-out", str(key)],
                   check=True, capture_output=True)
    os.chmod(key, 0o600)
    subprocess.run(["openssl", "pkey", "-in", str(key), "-pubout", "-out", str(pub)],
                   check=True, capture_output=True)

    fp = tmp_path / "x.fpk"
    _make_fake_fpk(fp, inner_mtime=100, uid=1000, gid=1001, outer_mtime=100)
    proc = _run("release_artifact.py", "canonicalize", "--fpk", str(fp), "--epoch", "1700000000")
    assert proc.returncode == 0, proc.stderr
    proc = _run("release_artifact.py", "prepare", "--fpk", str(fp), "--root", str(ROOT), "--epoch", "1700000000")
    assert proc.returncode == 0, proc.stderr
    proc = _run("release_artifact.py", "sign", "--fpk", str(fp), "--key", str(key), "--pubkey", str(pub))
    assert proc.returncode == 0, proc.stderr
    assert (tmp_path / "x.fpk.sig").exists()

    proc = _run("release_artifact.py", "verify", "--fpk", str(fp), "--root", str(ROOT),
                "--pubkey", str(pub), "--require-signature")
    assert proc.returncode == 0, proc.stderr

    # 签名文件被篡改必须失败
    sig_path = tmp_path / "x.fpk.sig"
    sig = bytearray(sig_path.read_bytes())
    sig[0] ^= 0x01
    sig_path.write_bytes(bytes(sig))
    proc = _run("release_artifact.py", "verify", "--fpk", str(fp), "--root", str(ROOT),
                "--pubkey", str(pub), "--require-signature")
    assert proc.returncode != 0

    # 私钥权限过宽必须拒绝签名
    os.chmod(key, 0o644)
    proc = _run("release_artifact.py", "sign", "--fpk", str(fp), "--key", str(key))
    assert proc.returncode != 0
    os.chmod(key, 0o600)