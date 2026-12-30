#!/usr/bin/env python3
# coding: utf-8
"""发布制品供应链工具：规范化 FPK、生成发布级 SBOM、Ed25519 签名与离线验签。

子命令：
  canonicalize --fpk PATH --epoch N
  prepare      --fpk PATH [--root REPO] [--epoch N] [--key PRIVATE_KEY]
  sign         --fpk PATH --key PRIVATE_KEY [--pubkey PUBLIC_KEY]
  verify       --fpk PATH [--root REPO] [--pubkey PUBLIC_KEY] [--require-signature]

设计约束：
- 公开验签公钥在仓库 tools/release-signing-public.pem；签名私钥必须在仓库外，权限 0600。
- SBOM 放在最终 FPK 旁边：<fpk>.cdx.json（CycloneDX 1.5）、<fpk>.files.json（逐文件清单）、
  <fpk>.build.json（构建元数据）、<fpk>.sha256、<fpk>.sig（若已签名）。
- 时间戳只来自 SOURCE_DATE_EPOCH，输出按 JSON key 排序，同一输入重复生成完全一致。
"""
from __future__ import annotations

import argparse
import base64  # noqa: F401  (保留给外部验签脚本解码签名)
import copy
import datetime
import fnmatch
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_ROOT = os.path.dirname(HERE)
PUBKEY_REL = os.path.join("tools", "release-signing-public.pem")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def canonical_json_bytes(data) -> bytes:
    return (json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def write_bytes_atomic(path: str, data: bytes) -> None:
    tmp = path + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)


def write_json(path: str, data) -> None:
    write_bytes_atomic(path, canonical_json_bytes(data))


def epoch_to_utc(epoch: int) -> str:
    return datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def epoch_from_args(args) -> int:
    if getattr(args, "epoch", None) is not None:
        epoch = int(args.epoch)
    else:
        raw = os.environ.get("SOURCE_DATE_EPOCH", "").strip()
        if not raw:
            raise RuntimeError("缺少 --epoch / SOURCE_DATE_EPOCH（可复现构建必须固定时间戳）")
        epoch = int(raw)
    if epoch < 0:
        raise RuntimeError("epoch 不能为负数")
    return epoch


def _clean_name(name: str) -> str:
    while name.startswith("./"):
        name = name[2:]
    return name or "."


def _tar_member_info(name: str, typ: bytes, mode: int, linkname: str, size: int, epoch: int) -> tarfile.TarInfo:
    ti = tarfile.TarInfo(name)
    ti.type = typ
    ti.mode = mode & 0o777
    ti.uid = 0
    ti.gid = 0
    ti.uname = ""
    ti.gname = ""
    ti.mtime = epoch
    if typ in (tarfile.REGTYPE, tarfile.AREGTYPE):
        ti.size = size
        ti.type = tarfile.REGTYPE
    elif typ == tarfile.SYMTYPE:
        ti.linkname = linkname
    elif typ == tarfile.LNKTYPE:
        ti.linkname = linkname
    elif typ == tarfile.DIRTYPE:
        ti.size = 0
    return ti


def _canonical_tar_gz(entries, epoch: int) -> bytes:
    """entries: list of (name, type, mode, linkname, bytes|None)。输出固定元数据的 tar.gz。"""
    normalized = []
    for name, typ, mode, linkname, data in entries:
        name = _clean_name(name)
        if name in ("", "."):
            continue
        if typ in (tarfile.REGTYPE, tarfile.AREGTYPE):
            data = data or b""
            normalized.append((name, tarfile.REGTYPE, mode, "", data))
        elif typ in (tarfile.DIRTYPE, tarfile.SYMTYPE, tarfile.LNKTYPE):
            normalized.append((name, typ, mode, linkname or "", None))
        else:
            raise RuntimeError("暂不支持的 tar 成员类型 %r: %s" % (typ, name))
    normalized.sort(key=lambda item: item[0])
    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode="w", format=tarfile.GNU_FORMAT) as tf:
        for name, typ, mode, linkname, data in normalized:
            size = len(data) if typ == tarfile.REGTYPE else 0
            ti = _tar_member_info(name, typ, mode, linkname, size, epoch)
            if typ == tarfile.REGTYPE:
                tf.addfile(ti, io.BytesIO(data))
            else:
                tf.addfile(ti)
    gz_buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=gz_buf, mtime=0, compresslevel=9) as gz:
        gz.write(tar_buf.getvalue())
    return gz_buf.getvalue()


def _read_tar_members(blob: bytes):
    entries = []
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:*") as tf:
        for m in tf.getmembers():
            typ = m.type
            if typ == tarfile.AREGTYPE:
                typ = tarfile.REGTYPE
            data = None
            if typ == tarfile.REGTYPE:
                f = tf.extractfile(m)
                data = f.read() if f is not None else b""
            entries.append((m.name, typ, m.mode, m.linkname, data))
    return entries


def _read_fpk(fp: str):
    with open(fp, "rb") as fh:
        blob = fh.read()
    entries = _read_tar_members(blob)
    app_entry = [e for e in entries if _clean_name(e[0]) == "app.tgz"]
    if len(app_entry) != 1:
        raise RuntimeError("FPK 中缺少唯一 app.tgz")
    return entries, app_entry[0][4]


def canonicalize_fpk(fp: str, epoch: int) -> dict:
    """把 fnpack 的未签名输出重打成确定性 tar.gz（mtime/uid/gid/排序/gzip 头全部固定）。"""
    entries, app_bytes = _read_fpk(fp)
    inner_entries = _read_tar_members(app_bytes)
    canonical_app = _canonical_tar_gz(inner_entries, epoch)
    new_md5 = hashlib.md5(canonical_app).hexdigest()
    manifest_found = False
    out_entries = []
    for name, typ, mode, linkname, data in entries:
        clean = _clean_name(name)
        if clean == "app.tgz":
            out_entries.append((clean, tarfile.REGTYPE, mode, "", canonical_app))
        elif clean == "manifest":
            text = (data or b"").decode("utf-8")
            new_text, n = re.subn(r"(?m)^(checksum\s*=\s*).*$", lambda m: m.group(1) + new_md5, text)
            if n != 1:
                raise RuntimeError("FPK 外层 manifest 缺少唯一 checksum 字段")
            out_entries.append((clean, tarfile.REGTYPE, mode, "", new_text.encode("utf-8")))
            manifest_found = True
        else:
            out_entries.append((clean, typ, mode, linkname, data))
    if not manifest_found:
        raise RuntimeError("FPK 缺少外层 manifest")
    blob = _canonical_tar_gz(out_entries, epoch)
    write_bytes_atomic(fp, blob)
    return {
        "source_date_epoch": epoch,
        "fpk_sha256": sha256_bytes(blob),
        "fpk_size": len(blob),
        "app_tgz_sha256": sha256_bytes(canonical_app),
        "app_tgz_size": len(canonical_app),
        "app_tgz_md5": new_md5,
    }


def _outer_manifest_version(entries) -> str:
    for name, _typ, _mode, _link, data in entries:
        if _clean_name(name) == "manifest" and data:
            for line in data.decode("utf-8", "replace").splitlines():
                if "=" in line and line.split("=", 1)[0].strip() == "version":
                    return line.split("=", 1)[1].strip()
    raise RuntimeError("FPK 外层 manifest 读不到 version")


def _inner_map(app_bytes: bytes):
    out = {}
    with tarfile.open(fileobj=io.BytesIO(app_bytes), mode="r:*") as tf:
        for m in tf.getmembers():
            clean = _clean_name(m.name)
            typ = tarfile.REGTYPE if m.type == tarfile.AREGTYPE else m.type
            out[clean] = (typ, m.mode, m.linkname, m.size, m.uid, m.gid, int(m.mtime), m)
    return out


def _inner_bytes(app_bytes: bytes, wanted: str) -> bytes:
    with tarfile.open(fileobj=io.BytesIO(app_bytes), mode="r:*") as tf:
        for m in tf.getmembers():
            if _clean_name(m.name) == wanted:
                f = tf.extractfile(m)
                return f.read() if f is not None else b""
    raise RuntimeError("app.tgz 缺少 " + wanted)


def _load_voice_contracts(root: str):
    lib = os.path.join(root, "app", "lib")
    if lib not in sys.path:
        sys.path.insert(0, lib)
    from fntv_contracts import deps as contracts_deps  # noqa: WPS433
    return contracts_deps


def _make_component_matcher(root: str, app_bytes: bytes):
    vendor_meta = json.loads(_inner_bytes(app_bytes, "vendor/VENDOR_MANIFEST.json").decode("utf-8"))
    exact = {}
    for f in vendor_meta.get("files") or []:
        # fnpack 内层路径直接是 vendor/<相对路径>（见 build_fpk.sh 解流校验）
        exact["vendor/" + f["path"]] = f.get("component") or "vendor"
    for rel in ("vendor/VENDOR_MANIFEST.json", "vendor/VENDOR_MANIFEST.txt", "vendor/SBOM.cdx.json"):
        exact[rel] = "vendor-metadata"
    voice = _load_voice_contracts(root)
    rules = []
    for comp in voice.THIRD_PARTY:
        cid = comp["id"]
        for lf in comp["license_files"]:
            exact[lf] = cid
        rules.append((len(comp["files"]), comp["files"], cid))
    rules.sort(reverse=True)

    def match(rel: str) -> str:
        if rel in exact:
            return exact[rel]
        for _n, pattern, cid in rules:
            if rel == pattern or rel.startswith(pattern.rstrip("/") + "/") or fnmatch.fnmatch(rel, pattern):
                return cid
        return "fnos-desktop"

    return match, voice, vendor_meta


def _bundle_digest(files_entries) -> str:
    h = hashlib.sha256()
    for entry in files_entries:
        body = entry.get("sha256") or ("link:" + entry.get("target", ""))
        h.update((entry["path"] + "\0" + body + "\n").encode("utf-8"))
    return h.hexdigest()


def build_inventory(fp: str, epoch: int, root: str) -> dict:
    entries, app_bytes = _read_fpk(fp)
    version = _outer_manifest_version(entries)
    fpk_sha = sha256_file(fp)
    match, _voice, _vendor_meta = _make_component_matcher(root, app_bytes)
    files = []
    outer_files = []
    inner = _inner_map(app_bytes)
    with tarfile.open(fileobj=io.BytesIO(app_bytes), mode="r:*") as tf:
        for name in sorted(inner):
            typ, mode, linkname, size, uid, gid, mtime, m = inner[name]
            item = {
                "path": name,
                "layer": "app",
                "component": match(name),
                "type": {tarfile.REGTYPE: "file", tarfile.SYMTYPE: "symlink",
                         tarfile.DIRTYPE: "dir", tarfile.LNKTYPE: "hardlink"}.get(typ, "other"),
                "mode": mode & 0o777,
                "uid": uid,
                "gid": gid,
                "mtime": mtime,
            }
            if typ == tarfile.REGTYPE:
                h = hashlib.sha256()
                f = tf.extractfile(m)
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    h.update(chunk)
                item["size"] = size
                item["sha256"] = h.hexdigest()
            elif typ == tarfile.SYMTYPE:
                item["target"] = linkname
            files.append(item)
    outer_meta = {}
    with tarfile.open(fp, "r:*") as tf:
        for m in tf.getmembers():
            outer_meta[_clean_name(m.name)] = m
    for name, typ, mode, linkname, data in sorted(entries, key=lambda e: _clean_name(e[0])):
        clean = _clean_name(name)
        om = outer_meta.get(clean)
        obs_uid = int(om.uid) if om else 0
        obs_gid = int(om.gid) if om else 0
        obs_mtime = int(om.mtime) if om else epoch
        item = {
            "path": clean,
            "layer": "outer",
            "type": {tarfile.REGTYPE: "file", tarfile.SYMTYPE: "symlink",
                     tarfile.DIRTYPE: "dir", tarfile.LNKTYPE: "hardlink"}.get(typ, "other"),
            "mode": mode & 0o777,
            "uid": obs_uid,
            "gid": obs_gid,
            "mtime": obs_mtime,
        }
        if clean == "app.tgz":
            item["size"] = len(app_bytes)
            item["sha256"] = sha256_bytes(app_bytes)
        elif typ == tarfile.REGTYPE:
            item["size"] = len(data or b"")
            item["sha256"] = sha256_bytes(data or b"")
        elif typ == tarfile.SYMTYPE:
            item["target"] = linkname
        outer_files.append(item)
    return {
        "schema": 1,
        "app": "fnos-desktop",
        "version": version,
        "source_date_epoch": epoch,
        "fpk_sha256": fpk_sha,
        "fpk_size": os.path.getsize(fp),
        "app_tgz_sha256": sha256_bytes(app_bytes),
        "app_tgz_size": len(app_bytes),
        "files": files,
        "outer_files": outer_files,
    }


def _fnpack_version() -> str:
    try:
        proc = subprocess.run(["fnpack"], capture_output=True, text=True, timeout=20)
        out = (proc.stdout or "") + "\n" + (proc.stderr or "")
        m = re.search(r"Version\s+([0-9][^\s]*)", out)
        if m:
            return m.group(1)
    except Exception:
        pass
    return "unknown"


def _build_sbom_with_app(root: str, version: str, epoch: int, fpk_meta: dict,
                         app_bytes: bytes, lock_sha: str, inventory: dict,
                         inventory_bytes: bytes, tools: dict) -> dict:
    match, voice, vendor_meta = _make_component_matcher(root, app_bytes)
    vendor_sbom = json.loads(_inner_bytes(app_bytes, "vendor/SBOM.cdx.json").decode("utf-8"))
    vendor_components = sorted(copy.deepcopy(vendor_sbom.get("components") or []),
                               key=lambda c: c.get("bom-ref") or c.get("name") or "")
    for comp in vendor_components:
        props = comp.setdefault("properties", [])
        props.append({"name": "fntv:release-layer", "value": "vendor"})
    app_files = inventory["files"]
    voice_components = []
    for vc in sorted(voice.THIRD_PARTY, key=lambda c: c["id"]):
        cid = vc["id"]
        comp_files = [f for f in app_files if f.get("component") == cid and f.get("type") == "file"]
        links = [f for f in app_files if f.get("component") == cid and f.get("type") == "symlink"]
        purl = "pkg:generic/%s@%s" % (cid, vc["version"])
        voice_components.append({
            "type": "library",
            "bom-ref": purl,
            "name": vc["name"],
            "version": vc["version"],
            "purl": purl,
            "licenses": [{"expression": vc["license"]}],
            "externalReferences": [{"type": "distribution", "url": vc["source"]}],
            "properties": [
                {"name": "fntv:release-layer", "value": "voice-assets"},
                {"name": "fntv:voice-source-tree", "value": vc["files"]},
                {"name": "fntv:voice-bundle-sha256", "value": _bundle_digest(comp_files + links)},
                {"name": "fntv:voice-file-count", "value": str(len(comp_files) + len(links))},
            ] + [
                {"name": "fntv:license-text", "value": os.path.join("app", lf)}
                for lf in vc["license_files"]
            ],
        })
    root_ref = "pkg:generic/fnos-desktop@%s" % version
    lock_abs = os.path.join(root, "deps.lock.json")
    lock_obj = json.load(open(lock_abs, encoding="utf-8"))
    baseline_sha = lock_obj["vendor"]["baseline_sha256"]
    props = {
        "fntv:fpk-sha256": fpk_meta["fpk_sha256"],
        "fntv:fpk-size": str(fpk_meta["fpk_size"]),
        "fntv:app-tgz-sha256": fpk_meta["app_tgz_sha256"],
        "fntv:app-tgz-size": str(fpk_meta["app_tgz_size"]),
        "fntv:deps-lock-sha256": lock_sha,
        "fntv:source-date-epoch": str(epoch),
        "fntv:file-inventory-sha256": sha256_bytes(inventory_bytes),
        "fntv:file-count": str(len(app_files)),
        "fntv:vendor-baseline-sha256": baseline_sha,
        "fntv:license-scope": lock_obj["project"]["license_scope"],
    }
    root_component = {
        "type": "application",
        "bom-ref": root_ref,
        "name": "fnos-desktop",
        "version": version,
        "purl": root_ref,
        "licenses": [{"license": {"id": "MIT"}}],
        "properties": [{"name": k, "value": v} for k, v in sorted(props.items())],
    }
    all_components = vendor_components + voice_components
    dep_refs = [c["bom-ref"] for c in all_components if c.get("bom-ref")]
    serial_src = "%s:%s:%s:%s" % (
        fpk_meta["fpk_sha256"], fpk_meta["app_tgz_sha256"], epoch, lock_sha)
    serial = "urn:uuid:" + str(uuid.uuid5(uuid.NAMESPACE_URL, "fntv-release:" + serial_src))
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "serialNumber": serial,
        "version": 1,
        "metadata": {
            "timestamp": epoch_to_utc(epoch),
            "tools": {"components": [
                {"type": "application", "name": "fntv-release-artifact", "version": "1"},
                {"type": "application", "name": "fnpack", "version": tools.get("fnpack", "unknown")},
                {"type": "application", "name": "python", "version": tools.get("python", "unknown")},
                {"type": "application", "name": "openssl", "version": tools.get("openssl", "unknown")},
            ]},
            "component": root_component,
        },
        "components": all_components,
        "dependencies": [{"ref": root_ref, "dependsOn": sorted(dep_refs)}] + [
            {"ref": ref, "dependsOn": []} for ref in sorted(dep_refs)
        ],
        "properties": [
            {"name": "fntv:vendor-sbom-serial", "value": vendor_sbom.get("serialNumber", "")},
            {"name": "fntv:vendor-manifest-sha256", "value": vendor_meta.get("manifest_sha256", "")},
            {"name": "fntv:vendor-components", "value": str(len(vendor_components))},
            {"name": "fntv:voice-components", "value": str(len(voice_components))},
        ],
    }


def _openssl_version() -> str:
    try:
        out = subprocess.check_output(["openssl", "version"], text=True, timeout=15).strip()
        parts = out.split()
        return parts[1] if len(parts) > 1 else out
    except Exception:
        return "unknown"


def prepare(fp: str, root: str, epoch: int, sign_key: str | None = None) -> None:
    fp = os.path.abspath(fp)
    root = os.path.abspath(root)
    fpk_sha = sha256_file(fp)
    fpk_size = os.path.getsize(fp)
    entries, app_bytes = _read_fpk(fp)
    version = _outer_manifest_version(entries)
    lock_rel = "deps.lock.json"
    lock_path = os.path.join(root, lock_rel)
    if not os.path.isfile(lock_path):
        raise RuntimeError("缺少 deps.lock.json；先运行 python3 tools/deps_lock.py generate")
    lock_sha = sha256_file(lock_path)
    inventory = build_inventory(fp, epoch, root)
    inventory_bytes = canonical_json_bytes(inventory)
    write_bytes_atomic(fp + ".files.json", inventory_bytes)
    meta = {
        "schema": 1,
        "app": "fnos-desktop",
        "version": version,
        "source_date_epoch": epoch,
        "fpk_sha256": fpk_sha,
        "fpk_size": fpk_size,
        "app_tgz_sha256": inventory["app_tgz_sha256"],
        "app_tgz_size": inventory["app_tgz_size"],
        "app_file_count": len(inventory["files"]),
        "outer_file_count": len(inventory["outer_files"]),
        "vendor_baseline_sha256": json.load(open(lock_path, encoding="utf-8"))["vendor"]["baseline_sha256"],
        "deps_lock_sha256": lock_sha,
        "files_json_sha256": sha256_bytes(inventory_bytes),
        "tools": {
            "fnpack": _fnpack_version(),
            "python": "%d.%d.%d" % sys.version_info[:3],
            "openssl": _openssl_version(),
        },
    }
    sbom = _build_sbom_with_app(
        root, version, epoch,
        {"fpk_sha256": fpk_sha, "fpk_size": fpk_size,
         "app_tgz_sha256": meta["app_tgz_sha256"], "app_tgz_size": meta["app_tgz_size"]},
        app_bytes, lock_sha, inventory, inventory_bytes, meta["tools"])
    sbom_bytes = canonical_json_bytes(sbom)
    write_bytes_atomic(fp + ".cdx.json", sbom_bytes)
    meta["sbom_sha256"] = sha256_bytes(sbom_bytes)
    write_json(fp + ".build.json", meta)
    write_bytes_atomic(fp + ".sha256", ("%s  %s\n" % (fpk_sha, os.path.basename(fp))).encode("utf-8"))
    if sign_key:
        sign_fpk(fp, sign_key, None)
    print("已生成发布元数据：%s (.cdx.json / .files.json / .build.json / .sha256)" % os.path.basename(fp))
    print("  fpk_sha256=%s size=%s app_files=%s sbom_components=%s"
          % (fpk_sha, fpk_size, len(inventory["files"]), len(sbom["components"])))


def _check_private_key_mode(path: str) -> None:
    st = os.stat(path)
    if st.st_mode & 0o077:
        raise RuntimeError("签名私钥权限过宽（需 0600）: %s 当前 %o" % (path, st.st_mode & 0o777))


def sign_fpk(fp: str, key: str, pubkey: str | None) -> None:
    fp = os.path.abspath(fp)
    key = os.path.abspath(key)
    if not os.path.isfile(key):
        raise RuntimeError("签名私钥不存在: " + key)
    _check_private_key_mode(key)
    if not shutil.which("openssl"):
        raise RuntimeError("找不到 openssl 命令（需要 OpenSSL 3.x 支持 Ed25519）")
    sig = fp + ".sig"
    tmp = sig + ".tmp"
    proc = subprocess.run(
        ["openssl", "pkeyutl", "-sign", "-inkey", key, "-rawin", "-in", fp, "-out", tmp],
        capture_output=True, text=True)
    if proc.returncode != 0:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise RuntimeError("Ed25519 签名失败: " + (proc.stderr or proc.stdout).strip())
    os.replace(tmp, sig)
    if pubkey and os.path.isfile(pubkey):
        verify_signature(fp, pubkey)
    print("已签名：%s（Ed25519 / sha256 %s）" % (os.path.basename(sig), sha256_file(sig)))


def verify_signature(fp: str, pubkey: str) -> None:
    sig = fp + ".sig"
    if not os.path.isfile(sig):
        raise RuntimeError("缺少签名文件: " + sig)
    if not os.path.isfile(pubkey):
        raise RuntimeError("缺少验签公钥: " + pubkey)
    proc = subprocess.run(
        ["openssl", "pkeyutl", "-verify", "-pubin", "-inkey", pubkey, "-rawin",
         "-in", fp, "-sigfile", sig],
        capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError("签名校验失败: " + (proc.stderr or proc.stdout).strip())


def verify_fpk(fp: str, root: str, pubkey: str | None = None, require_signature: bool = False) -> None:
    fp = os.path.abspath(fp)
    root = os.path.abspath(root)
    if not os.path.isfile(fp):
        raise RuntimeError("FPK 不存在: " + fp)
    for suffix in (".sha256", ".build.json", ".files.json", ".cdx.json"):
        if not os.path.isfile(fp + suffix):
            raise RuntimeError("缺少发布元数据: %s%s（先运行 release_artifact.py prepare）" % (fp, suffix))
    fpk_sha = sha256_file(fp)
    fpk_size = os.path.getsize(fp)
    sha_line = open(fp + ".sha256", encoding="utf-8").read().strip().split()
    if not sha_line or sha_line[0] != fpk_sha:
        raise RuntimeError("FPK sha256 与 .sha256 不一致")
    build = json.load(open(fp + ".build.json", encoding="utf-8"))
    if build.get("fpk_sha256") != fpk_sha or build.get("fpk_size") != fpk_size:
        raise RuntimeError("FPK 与 .build.json 不一致")
    epoch = int(build.get("source_date_epoch", -1))
    if epoch < 0:
        raise RuntimeError(".build.json 缺少合法 source_date_epoch")
    entries, app_bytes = _read_fpk(fp)
    version = _outer_manifest_version(entries)
    if build.get("version") != version:
        raise RuntimeError("FPK 版本与 .build.json 不一致: %s != %s" % (version, build.get("version")))
    lock_path = os.path.join(root, "deps.lock.json")
    if not os.path.isfile(lock_path):
        raise RuntimeError("缺少 deps.lock.json")
    lock_sha = sha256_file(lock_path)
    if build.get("deps_lock_sha256") != lock_sha:
        raise RuntimeError("构建所用 deps.lock.json 与当前仓库不一致")
    inventory = build_inventory(fp, epoch, root)
    inventory_bytes = canonical_json_bytes(inventory)
    stored_inventory_bytes = open(fp + ".files.json", "rb").read()
    if stored_inventory_bytes != inventory_bytes:
        raise RuntimeError(".files.json 与当前 FPK 解流结果不一致")
    if build.get("files_json_sha256") != sha256_bytes(inventory_bytes):
        raise RuntimeError(".build.json 的 files_json_sha256 不一致")
    if build.get("app_tgz_sha256") != inventory["app_tgz_sha256"]:
        raise RuntimeError(".build.json 的 app_tgz_sha256 不一致")
    meta = {
        "fpk_sha256": fpk_sha, "fpk_size": fpk_size,
        "app_tgz_sha256": inventory["app_tgz_sha256"], "app_tgz_size": inventory["app_tgz_size"],
    }
    expected_sbom = _build_sbom_with_app(
        root, version, epoch, meta, app_bytes, lock_sha, inventory, inventory_bytes,
        build.get("tools") or {})
    expected_sbom_bytes = canonical_json_bytes(expected_sbom)
    stored_sbom_bytes = open(fp + ".cdx.json", "rb").read()
    if stored_sbom_bytes != expected_sbom_bytes:
        raise RuntimeError("发布 SBOM 与当前 FPK/锁文件/组件清单不一致")
    if build.get("sbom_sha256") != sha256_bytes(expected_sbom_bytes):
        raise RuntimeError(".build.json 的 sbom_sha256 不一致")
    pub = pubkey or os.path.join(root, PUBKEY_REL)
    sig_present = os.path.isfile(fp + ".sig")
    if require_signature:
        if not sig_present:
            raise RuntimeError("需要签名但缺少 " + fp + ".sig")
        verify_signature(fp, pub)
    elif sig_present:
        verify_signature(fp, pub)
    print("验签/供应链校验通过：version=%s fpk_sha256=%s components=%d files=%d signature=%s"
          % (version, fpk_sha, len(expected_sbom["components"]), len(inventory["files"]),
             "verified" if sig_present else "none"))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="fnos-tv-desktop 发布制品供应链工具")
    sub = parser.add_subparsers(dest="command", required=True)
    p_can = sub.add_parser("canonicalize")
    p_can.add_argument("--fpk", required=True)
    p_can.add_argument("--epoch", type=int, required=True)

    p_prep = sub.add_parser("prepare")
    p_prep.add_argument("--fpk", required=True)
    p_prep.add_argument("--root", default=DEFAULT_ROOT)
    p_prep.add_argument("--epoch", type=int)
    p_prep.add_argument("--key")

    p_sign = sub.add_parser("sign")
    p_sign.add_argument("--fpk", required=True)
    p_sign.add_argument("--key", required=True)
    p_sign.add_argument("--pubkey")

    p_verify = sub.add_parser("verify")
    p_verify.add_argument("--fpk", required=True)
    p_verify.add_argument("--root", default=DEFAULT_ROOT)
    p_verify.add_argument("--pubkey")
    p_verify.add_argument("--require-signature", action="store_true")

    args = parser.parse_args(argv)
    try:
        if args.command == "canonicalize":
            info = canonicalize_fpk(os.path.abspath(args.fpk), int(args.epoch))
            print("已规范化 FPK：sha256=%s size=%s app_tgz_sha256=%s"
                  % (info["fpk_sha256"], info["fpk_size"], info["app_tgz_sha256"]))
            return 0
        if args.command == "prepare":
            prepare(args.fpk, args.root, epoch_from_args(args), args.key)
            return 0
        if args.command == "sign":
            sign_fpk(args.fpk, args.key, args.pubkey)
            return 0
        if args.command == "verify":
            verify_fpk(args.fpk, args.root, args.pubkey, args.require_signature)
            return 0
    except Exception as exc:
        print("错误：%s" % exc, file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    sys.exit(main())