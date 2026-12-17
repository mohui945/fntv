#!/bin/bash
# 发布前检查 & 发布记录生成（灰度 Ring 1 前的本机门禁）
#
# 默认流程：校验 -> pytest -> 打包 -> 计算校验值 -> 归档当前/上一版 fpk ->
# 生成 release-<version>.txt。不推送 GitHub、不发布应用中心。
# 用法：
#   bash tools/release_check.sh              # 全量检查并打包
#   bash tools/release_check.sh --no-build   # 复用现有 fnos-desktop.fpk
#   bash tools/release_check.sh --skip-tests # 只做打包与记录（不推荐发布用）
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"
PY="${PY:-python3}"
DO_BUILD=1
DO_TESTS=1
for arg in "$@"; do
    case "$arg" in
        --no-build) DO_BUILD=0 ;;
        --skip-tests) DO_TESTS=0 ;;
        -h|--help) sed -n '1,16p' "$0"; exit 0 ;;
        *) echo "未知参数：$arg" >&2; exit 2 ;;
    esac
done

VERSION=$(sed -n 's/^version[[:space:]]*=[[:space:]]*//p' manifest 2>/dev/null | head -1 | tr -d '"'"'"' \r')
[ -n "$VERSION" ] || { echo "manifest 中读不到 version" >&2; exit 1; }
COMMIT=$(git rev-parse --short HEAD 2>/dev/null || echo unknown)
BRANCH=$(git branch --show-current 2>/dev/null || echo unknown)
STAMP=$(date '+%Y-%m-%d %H:%M:%S %z')
ARCHIVE_DIR="${FNTV_RELEASE_ARCHIVE:-$ROOT/release-archive}"
REPORT="$ROOT/release-${VERSION}.txt"
FPK="$ROOT/fnos-desktop.fpk"
mkdir -p "$ARCHIVE_DIR"

echo "==> 版本 ${VERSION}（${BRANCH}@${COMMIT}）"
if [ -n "$(git status --porcelain --untracked-files=no 2>/dev/null || true)" ]; then
    echo "  ! 工作区有未提交改动（发布记录仍会记录当前 HEAD；正式发布前请先提交）"
fi

if [ "$DO_TESTS" = "1" ]; then
    echo "==> pytest"
    PATH=/usr/bin:$PATH "$PY" -m pytest -q tests > /tmp/fntv-release-pytest.log 2>&1 || {
        tail -n 40 /tmp/fntv-release-pytest.log >&2
        echo "pytest 失败" >&2
        exit 1
    }
    TEST_LINE=$(tail -n 1 /tmp/fntv-release-pytest.log)
else
    TEST_LINE="skipped"
fi

# 重建前先保住旧 fpk：旧版本可能正是回滚目标
if [ -f "$FPK" ]; then
    OLD_MD5=$(md5sum "$FPK" | awk '{print $1}')
    OLD_ARCH="$ARCHIVE_DIR/fnos-desktop-prev-${OLD_MD5}.fpk"
    [ -f "$OLD_ARCH" ] || cp -f "$FPK" "$OLD_ARCH"
fi

if [ "$DO_BUILD" = "1" ]; then
    echo "==> build_fpk"
    PATH=/usr/bin:$PATH bash tools/build_fpk.sh
fi
[ -f "$FPK" ] || { echo "缺少构建产物：$FPK（先运行 build_fpk.sh）" >&2; exit 1; }

SIZE=$(stat -c '%s' "$FPK" 2>/dev/null || stat -f '%z' "$FPK")
MD5=$(md5sum "$FPK" | awk '{print $1}')
SHA256=$(sha256sum "$FPK" | awk '{print $1}')
ARCH="$ARCHIVE_DIR/fnos-desktop-${VERSION}.fpk"
cp -f "$FPK" "$ARCH"
# 归档只保留最近 6 个（含 prev），避免占满空间
ls -1t "$ARCHIVE_DIR"/fnos-desktop-*.fpk 2>/dev/null | tail -n +7 | xargs -r rm -f

{
    echo "fnos-desktop release check"
    echo "version=${VERSION}"
    echo "commit=${COMMIT}"
    echo "branch=${BRANCH}"
    echo "built_at=${STAMP}"
    echo "tests=${TEST_LINE}"
    echo "fpk_size_bytes=${SIZE}"
    echo "fpk_md5=${MD5}"
    echo "fpk_sha256=${SHA256}"
    echo "fpk_archive=${ARCH}"
    echo "--- key files ---"
    for f in app/server/panel.py app/server/panel_ops.py \
             app/server/fnos-tv-launcher.py cmd/ops_snapshot.py \
             cmd/rollback_restore.py cmd/record_step.py cmd/upgrade_init \
             cmd/upgrade_callback cmd/install_callback cmd/privileged_setup.sh \
             tools/release_gate.py manifest; do
        [ -f "$f" ] && echo "$(md5sum "$f" | awk '{print $1}')  $f"
    done
    echo "--- git status ---"
    git status --short 2>/dev/null || true
} > "$REPORT"

# P1 发布门禁：确保本版本有 R1/R2 记录文件，打包完成后打印待办状态。
GATE_FILE="python3 tools/release_gate.py init ${VERSION} >/dev/null 2>&1 || true"
eval "$GATE_FILE"
echo "==> 门禁状态（R1 kankan 回归 / R2 观察期）"
"$PY" tools/release_gate.py show "${VERSION}" || true

echo "==> 完成"
echo "  version=${VERSION} md5=${MD5} size=${SIZE}"
echo "  fpk 归档：${ARCH}"
echo "  发布记录：${REPORT}"