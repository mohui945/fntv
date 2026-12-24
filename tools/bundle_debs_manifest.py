#!/usr/bin/env python3
# coding: utf-8
"""离线 deb 清单工具：生成 / 校验 app/bundle/debs.sha256。

用法：
  python3 tools/bundle_debs_manifest.py --write   # 重新生成清单
  python3 tools/bundle_debs_manifest.py --check   # 校验清单与 deb 一致（打包前用）
"""
import argparse
import hashlib
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if os.path.join(ROOT, "app", "lib") not in sys.path:
    sys.path.insert(0, os.path.join(ROOT, "app", "lib"))
from fntv_contracts import legacy_apt as C_LEGACY  # noqa: E402

OK = 0
FAIL = 1


def paths(root=ROOT):
    base = os.path.join(root, "app", C_LEGACY.BUNDLE_DEBS_DIRNAME)
    manifest = os.path.join(os.path.dirname(base), C_LEGACY.BUNDLE_DEBS_MANIFEST_NAME)
    return base, manifest


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def scan(debs_dir):
    if not os.path.isdir(debs_dir):
        return []
    names = []
    for name in sorted(os.listdir(debs_dir)):
        path = os.path.join(debs_dir, name)
        if name.endswith(".deb") and not os.path.islink(path) and os.path.isfile(path):
            names.append(name)
    return names


def write(root=ROOT):
    debs_dir, manifest = paths(root)
    names = scan(debs_dir)
    os.makedirs(os.path.dirname(manifest), exist_ok=True)
    lines = ["# 由 tools/bundle_debs_manifest.py 生成；格式：<sha256>  <文件名>\n"]
    for name in names:
        lines.append("%s  %s\n" % (sha256_file(os.path.join(debs_dir, name)), name))
    with open(manifest, "w", encoding="utf-8") as fh:
        fh.writelines(lines)
    return len(names), manifest


def check(root=ROOT):
    debs_dir, manifest = paths(root)
    names = scan(debs_dir)
    if not names:
        if os.path.exists(manifest):
            try:
                body = open(manifest, encoding="utf-8").read()
            except OSError as exc:
                return FAIL, ["读取清单失败：%s" % exc]
            entries = [ln for ln in body.splitlines()
                       if ln.strip() and not ln.strip().startswith("#")]
            if entries:
                return FAIL, ["目录里没有 .deb，但清单仍有 %d 条记录：%s"
                              % (len(entries), manifest)]
        return OK, ["无离线 deb（清单为空/不存在）"]
    if not os.path.isfile(manifest):
        return FAIL, ["有离线 deb 但缺少清单：%s" % manifest]
    entries = {}
    errs = []
    for lineno, raw in enumerate(open(manifest, encoding="utf-8").read().splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        if len(parts) != 2 or not re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
            errs.append("第 %d 行格式错误" % lineno)
            continue
        name = parts[1].strip().lstrip("*")
        if name in entries:
            errs.append("第 %d 行重复：%s" % (lineno, name))
            continue
        entries[name] = parts[0].lower()
    if set(entries) != set(names):
        missing = sorted(set(names) - set(entries))
        extra = sorted(set(entries) - set(names))
        if missing:
            errs.append("清单缺少：%s" % "、".join(missing))
        if extra:
            errs.append("目录缺少清单登记文件：%s" % "、".join(extra))
    for name in sorted(set(entries) & set(names)):
        got = sha256_file(os.path.join(debs_dir, name))
        if got != entries[name]:
            errs.append("%s sha256 不符（清单 %s，实际 %s）" % (name, entries[name], got))
    if errs:
        return FAIL, errs
    return OK, ["离线 deb 清单校验通过：%d 个" % len(names)]


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--root", default=ROOT)
    args = ap.parse_args(argv)
    if args.write:
        n, path = write(args.root)
        print("已写入 %s（%d 个 deb）" % (path, n))
        return OK
    rc, msgs = check(args.root)
    for m in msgs:
        print(("  ✗ " if rc else "  ✓ ") + m)
    return rc


if __name__ == "__main__":
    sys.exit(main())
