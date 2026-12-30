#!/bin/bash
# 双构建可复现性校验：同一源码树连续构建两次，要求未签名 FPK 及发布元数据逐字节一致。
#
# 用法：
#   bash tools/verify_reproducible_build.sh
#   SOURCE_DATE_EPOCH=1700000000 bash tools/verify_reproducible_build.sh
#
# 说明：必须在锁定构建宿主（Debian 12 bookworm amd64 / Python 3.11 / fnpack 1.3.3）上运行；
# 每次构建约 1–2 分钟。脚本不修改仓库根目录的 fnos-desktop.fpk。
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"
PY="${PY:-python3}"
TMP=$(mktemp -d /tmp/fntv-repro.XXXXXX)
cleanup() { rm -rf "$TMP"; }
trap cleanup EXIT

echo "==> 依赖锁校验"
"$PY" tools/deps_lock.py verify --tools

for i in 1 2; do
    echo "==> 构建 #$i -> $TMP/build-$i.fpk"
    PATH=/usr/bin:$PATH FNTV_BUILD_OUTPUT="$TMP/build-$i.fpk" \
        bash tools/build_fpk.sh > "$TMP/build-$i.log" 2>&1 || {
        tail -n 60 "$TMP/build-$i.log" >&2
        echo "第 $i 次构建失败" >&2
        exit 1
    }
    "$PY" tools/release_artifact.py verify --fpk "$TMP/build-$i.fpk" --root "$ROOT" >/dev/null
done

echo "==> 对比两次构建"
"$PY" - "$TMP" <<'PY'
import hashlib, os, sys

tmp = sys.argv[1]
def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()

ok = True
for suffix in (".fpk", ".fpk.cdx.json", ".fpk.files.json", ".fpk.build.json"):
    a = os.path.join(tmp, "build-1" + suffix)
    b = os.path.join(tmp, "build-2" + suffix)
    ha, hb = sha(a), sha(b)
    same = ha == hb
    ok = ok and same
    print("  %-18s %s  %s" % (suffix, "IDENTICAL" if same else "DIFFER", ha))
    if not same:
        print("    #1 %s (%d bytes)" % (ha, os.path.getsize(a)))
        print("    #2 %s (%d bytes)" % (hb, os.path.getsize(b)))
# .sha256 内容含文件名（build-1/build-2），比较哈希字段而不是整文件
h1 = open(os.path.join(tmp, "build-1.fpk.sha256"), encoding="utf-8").read().split()[0]
h2 = open(os.path.join(tmp, "build-2.fpk.sha256"), encoding="utf-8").read().split()[0]
same = h1 == h2
ok = ok and same
print("  %-18s %s  %s" % (".fpk.sha256", "IDENTICAL" if same else "DIFFER", h1))
if not ok:
    raise SystemExit("可复现性校验失败：两次构建产物不一致")
print("  可复现性校验通过：两次构建的 FPK / SBOM / 文件清单 / 构建元数据完全一致")
PY