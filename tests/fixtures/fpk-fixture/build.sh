#!/bin/bash
# 构建「从文件管理器直装」联调测试包 tvinstall-test.fpk
#
# 和主包一样在 /tmp 里构建：/vol2 工作区新建文件的权限会被记成 000，
# fnpack 会把这些权限原样打进 app.tgz，装到 fnOS 后应用用户读不到文件。
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/tvinstall-test" && pwd)
APPNAME=tvinstall-test
OUT="${1:-$ROOT/../$APPNAME.fpk}"

BUILD=$(mktemp -d "/tmp/${APPNAME}-build.XXXXXX")
cleanup() { rm -rf "$BUILD"; }
trap cleanup EXIT

mkdir -p "$BUILD/$APPNAME"
cp -a "$ROOT/." "$BUILD/$APPNAME/"
find "$BUILD/$APPNAME" -type d -name __pycache__ -prune -exec rm -rf {} + 2>/dev/null || true
find "$BUILD/$APPNAME" -type d -exec chmod 755 {} +
find "$BUILD/$APPNAME" -type f -exec chmod 644 {} +
chmod 755 "$BUILD/$APPNAME"/cmd/*

( cd "$BUILD/$APPNAME" && fnpack build >/dev/null )
mkdir -p "$(dirname "$OUT")"
cp -f "$BUILD/$APPNAME/${APPNAME}.fpk" "$OUT"
chmod 644 "$OUT"
echo "产物: $OUT"
tar tzf "$OUT" >/dev/null && echo "合法 tar.gz"
