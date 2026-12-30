#!/usr/bin/env python3
# coding: utf-8
"""统一依赖锁：把 vendor 基线、语音资源许可、开发/测试依赖和构建工具绑定成一个文件。

用法：
  python3 tools/deps_lock.py generate            # 重新生成 deps.lock.json
  python3 tools/deps_lock.py verify              # 校验 deps.lock.json 与仓库现状一致
  python3 tools/deps_lock.py verify --tools      # 额外校验当前构建机 fnpack / Python 版本
  python3 tools/deps_lock.py check-build-tools   # 只校验构建工具版本

注意：deps.lock.json 不记录生成时间，输出按 JSON key 排序，重复执行完全一致。
升级 vendor / 语音资源 / requirements-dev.lock / 版本号后必须重新 generate 并提交。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_ROOT = os.path.dirname(HERE)
LOCK_REL = "deps.lock.json"
REQUIRED_FNPACK = "1.3.3"
REQUIRED_PYTHON = "3.11"
REQUIRED_OPENSSL = "3.0"

# 十六进制不可省略；不记录时间戳，保证锁文件本身可复现。
SCHEMA = 1


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def dump_json_bytes(data) -> bytes:
    return (json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def dump_json(path: str, data) -> None:
    tmp = path + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(dump_json_bytes(data))
    os.replace(tmp, path)


def read_version(root: str) -> str:
    with open(os.path.join(root, "manifest"), encoding="utf-8") as fh:
        for line in fh:
            if line.strip().startswith("version") and "=" in line:
                return line.split("=", 1)[1].strip().strip('"\'')
    raise RuntimeError("manifest 中读不到 version")


def hash_file_map(base: str, rels) -> dict:
    """对一组相对 base 的文件生成 {相对路径: sha256}，缺失直接失败。"""
    out = {}
    for rel in sorted(rels):
        path = os.path.join(base, rel)
        if not os.path.isfile(path):
            raise RuntimeError("清单文件不存在: " + path)
        out[rel] = sha256_file(path)
    return out


def digest_mapping(mapping: dict) -> str:
    return sha256_bytes(json.dumps(mapping, ensure_ascii=False, sort_keys=True,
                                   separators=(",", ":")).encode("utf-8"))


def parse_requirements_lock(path: str):
    """解析 requirements-dev.lock（仅支持 name==version + 续行 --hash=sha256:...）。"""
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    packages = []
    current = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r"^([A-Za-z0-9][A-Za-z0-9_.-]*)==([^\s\\]+)", line)
        if m:
            if current:
                packages.append(current)
            current = {"name": m.group(1), "version": m.group(2), "hashes": []}
        hm = re.search(r"--hash=sha256:([0-9a-f]{64})", line)
        if hm:
            if current is None:
                raise RuntimeError("hash 行前缺少包声明: " + line)
            current["hashes"].append(hm.group(1))
    if current:
        packages.append(current)
    for pkg in packages:
        if not pkg["hashes"]:
            raise RuntimeError("依赖缺少 sha256 哈希: %s==%s" % (pkg["name"], pkg["version"]))
    names = [p["name"].lower() for p in packages]
    if len(names) != len(set(names)):
        raise RuntimeError("requirements-dev.lock 存在重复包")
    return sorted(packages, key=lambda p: p["name"].lower())


def load_third_party(root: str):
    lib = os.path.join(root, "app", "lib")
    if lib not in sys.path:
        sys.path.insert(0, lib)
    from fntv_contracts import deps as contracts_deps  # noqa: WPS433
    return contracts_deps


def build_lock(root: str) -> dict:
    basename_path = os.path.join(root, "tools", "vendor_baseline.json")
    with open(basename_path, encoding="utf-8") as fh:
        baseline = json.load(fh)
    if not isinstance(baseline.get("files"), dict) or not baseline["files"]:
        raise RuntimeError("vendor_baseline.json 缺少 files 锁定表")
    if not baseline.get("license_files"):
        raise RuntimeError("vendor_baseline.json 缺少 license_files 登记")

    notices_rel = "THIRD_PARTY_NOTICES.md"
    notices_path = os.path.join(root, notices_rel)
    notices_sha = sha256_file(notices_path)
    if baseline.get("notices_sha256") != notices_sha:
        raise RuntimeError("根 THIRD_PARTY_NOTICES.md 与 vendor 基线 notices_sha256 不一致；先运行 vendor_lock.py sync 或修正声明")

    voice = load_third_party(root)
    voice_components = []
    voice_license_map = {}
    for comp in voice.THIRD_PARTY:
        lic = {}
        for rel in comp["license_files"]:
            path = os.path.join(root, "app", rel)
            if not os.path.isfile(path):
                raise RuntimeError("语音资源许可证缺失: " + rel)
            digest = sha256_file(path)
            lic[rel] = digest
            voice_license_map[rel] = digest
        voice_components.append({
            "id": comp["id"],
            "name": comp["name"],
            "version": comp["version"],
            "license": comp["license"],
            "source": comp["source"],
            "files": comp["files"],
            "license_files": lic,
        })
    voice_components.sort(key=lambda c: c["id"])

    req_rel = "requirements-dev.lock"
    req_path = os.path.join(root, req_rel)
    req_sha = sha256_file(req_path)
    dev_packages = parse_requirements_lock(req_path)

    lock = {
        "schema": SCHEMA,
        "app": "fnos-desktop",
        "version": read_version(root),
        "project": {
            "root_license": {
                "path": "LICENSE",
                "sha256": sha256_file(os.path.join(root, "LICENSE")),
            },
            "license_scope": "MIT 仅覆盖项目原创源码；随包第三方组件按各自许可证分发，见 THIRD_PARTY_NOTICES.md 与 SBOM",
        },
        "vendor": {
            "baseline_path": "tools/vendor_baseline.json",
            "baseline_sha256": sha256_file(basename_path),
            "lock_version": baseline.get("lock_version"),
            "host": baseline.get("host"),
            "notices": {"path": notices_rel, "sha256": notices_sha},
            "license_files_count": len(baseline["license_files"]),
            "license_files_digest": digest_mapping(baseline["license_files"]),
            "files_count": len(baseline["files"]),
            "files_digest": digest_mapping(baseline["files"]),
            "components_count": len(set(baseline.get("packages") or {}) | set(baseline.get("components") or {})),
            "deb_blobs": baseline.get("deb_blobs") or {},
        },
        "voice_assets": {
            "deps_module": {
                "path": "app/lib/fntv_contracts/deps.py",
                "sha256": sha256_file(os.path.join(root, "app", "lib", "fntv_contracts", "deps.py")),
            },
            "notices": {
                "path": "app/server/voice-assets/THIRD_PARTY_NOTICES.md",
                "sha256": sha256_file(os.path.join(root, "app", "server", "voice-assets", "THIRD_PARTY_NOTICES.md")),
            },
            "license_files": voice_license_map,
            "license_files_digest": digest_mapping(voice_license_map),
            "components": voice_components,
        },
        "dev_dependencies": {
            "file": req_rel,
            "sha256": req_sha,
            "target": "Linux x86_64, CPython 3.11, hash-checked",
            "packages": dev_packages,
        },
        "build_toolchain": {
            "included": False,
            "fnpack": {"version": REQUIRED_FNPACK, "required": True},
            "python": {"version": REQUIRED_PYTHON},
            "openssl": {"min_version": REQUIRED_OPENSSL, "signature_algorithm": "Ed25519"},
            "reproducible": {
                "source_date_epoch": "env 指定；默认 git HEAD 提交时间",
                "fpk": "未签名构建由 tools/release_artifact.py canonicalize 规范化 tar/gzip 元数据",
            },
        },
    }
    return lock


def _actual_fnpack_version() -> str:
    for cmd in (["fnpack"], ["fnpack", "--help"]):
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        except FileNotFoundError:
            raise RuntimeError("找不到 fnpack，可执行文件不在 PATH 中")
        except subprocess.TimeoutExpired:
            continue
        out = (proc.stdout or "") + "\n" + (proc.stderr or "")
        m = re.search(r"Version\s+([0-9][^\s]*)", out)
        if m:
            return m.group(1)
    raise RuntimeError("无法解析 fnpack 版本（fnpack 无参数/ --help 均未输出 Version）")


def verify_build_toolchain(lock: dict) -> None:
    want_py = lock.get("build_toolchain", {}).get("python", {}).get("version")
    got_py = "%d.%d" % sys.version_info[:2]
    if want_py and got_py != want_py:
        raise RuntimeError("构建 Python 版本不符：当前 %s，锁定 %s" % (got_py, want_py))
    want_fn = lock.get("build_toolchain", {}).get("fnpack", {}).get("version")
    got_fn = _actual_fnpack_version()
    if want_fn and got_fn != want_fn:
        raise RuntimeError("fnpack 版本不符：当前 %s，锁定 %s（请升级基线或安装锁定版本）" % (got_fn, want_fn))
    print("  构建工具校验通过：python %s / fnpack %s" % (got_py, got_fn))


def cmd_generate(root: str) -> int:
    lock = build_lock(root)
    path = os.path.join(root, LOCK_REL)
    dump_json(path, lock)
    print("已生成 %s (sha256 %s)" % (LOCK_REL, sha256_file(path)))
    return 0


def cmd_verify(root: str, check_tools: bool) -> int:
    path = os.path.join(root, LOCK_REL)
    if not os.path.isfile(path):
        raise RuntimeError("缺少 %s；先运行 python3 tools/deps_lock.py generate" % LOCK_REL)
    with open(path, encoding="utf-8") as fh:
        stored = json.load(fh)
    fresh = build_lock(root)
    if stored != fresh:
        # 给出最高层差异，避免把 342 个许可文件整段打印出来。
        keys = sorted(set(stored) | set(fresh))
        changed = [k for k in keys if stored.get(k) != fresh.get(k)]
        raise RuntimeError("deps.lock.json 已过期，差异字段：%s；请运行 python3 tools/deps_lock.py generate 并提交结果" % ",".join(changed))
    print("  依赖锁校验通过：%s（vendor %d 组件 / %d 文件，voice %d 组件，dev %d 包）"
          % (LOCK_REL, fresh["vendor"]["components_count"], fresh["vendor"]["files_count"],
             len(fresh["voice_assets"]["components"]), len(fresh["dev_dependencies"]["packages"])))
    if check_tools:
        verify_build_toolchain(fresh)
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="fnos-tv-desktop 统一依赖锁")
    parser.add_argument("--root", default=DEFAULT_ROOT)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("generate")
    p_verify = sub.add_parser("verify")
    p_verify.add_argument("--tools", action="store_true", help="同时校验 fnpack / Python 版本")
    sub.add_parser("check-build-tools")
    args = parser.parse_args(argv)
    root = os.path.abspath(args.root)
    try:
        if args.command == "generate":
            return cmd_generate(root)
        if args.command == "verify":
            return cmd_verify(root, args.tools)
        if args.command == "check-build-tools":
            with open(os.path.join(root, LOCK_REL), encoding="utf-8") as fh:
                lock = json.load(fh)
            verify_build_toolchain(lock)
            return 0
    except Exception as exc:
        print("错误：%s" % exc, file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    sys.exit(main())