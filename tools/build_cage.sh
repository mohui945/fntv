#!/bin/bash
# 构建带 FPK 息屏控制 socket 的 cage（上游 cage 0.1.4 + Debian wlroots 0.15 补丁 + ctl.c）
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SRC="$ROOT/tools/cage-src/cage-0.1.4"
OUT="$ROOT/tools/cage/cage"
BUILD="$ROOT/tools/cage-src/build"
if [ ! -f "$SRC/meson.build" ]; then
  echo "缺少 cage 源码：$SRC" >&2
  exit 1
fi
if ! pkg-config --exists wlroots 2>/dev/null; then
  echo "缺少 libwlroots-dev（apt-get install -y libwlroots-dev）" >&2
  exit 1
fi
rm -rf "$BUILD"
meson setup "$BUILD" "$SRC" -Dman-pages=disabled -Dxwayland=true -Dbuildtype=release >/tmp/fntv-cage-setup.log 2>&1
ninja -C "$BUILD" >/tmp/fntv-cage-build.log 2>&1
mkdir -p "$ROOT/tools/cage"
cp "$BUILD/cage" "$OUT"
chmod 755 "$OUT"
echo "built $OUT"
