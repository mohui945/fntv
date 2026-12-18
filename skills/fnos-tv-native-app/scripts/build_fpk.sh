#!/bin/bash
# build_fpk.sh —— 把「PyQt6 电视端 + 网页设置服务」打成 fnOS 应用包（fpk）。
#
# 用法（在应用仓库根目录）：
#   bash scripts/build_fpk.sh                 # 产物 dist/<appname>.fpk
#   bash scripts/build_fpk.sh --out /tmp/x    # 指定输出目录
#   bash scripts/build_fpk.sh --keep          # 保留暂存目录便于排查
#
# 约定（少一条 fnpack 或应用中心就会报错）：
# * fpk = manifest + config/{privilege,resource} + cmd/* + ICON.PNG(64) +
#         ICON_256.PNG(256) + app.tgz；app.tgz 内容解到 $TRIM_APPDEST。
# * app/ui/config 必须是「文件」而不是目录；内容见 assets/fpk-template/ui/config。
# * manifest 里 appname / service_port 与这里 vars 必须一致，否则「打开」按钮指向错误端口。
# * 未配开发者证书时 fnpack 只允许 --nosign（本地验证够用；正式分发再 fnpack cert import）。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PKG="$ROOT/packaging/fpk"
OUT_DIR="$ROOT/dist"
KEEP=0
while [ $# -gt 0 ]; do
  case "$1" in
    --out) OUT_DIR="$2"; shift 2 ;;
    --keep) KEEP=1; shift ;;
    -h|--help) sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "未知参数: $1" >&2; exit 2 ;;
  esac
done

say() { printf '[build_fpk] %s\n' "$*"; }

# ---- 变量：优先 packaging/fpk/vars，其次环境变量 ----
VARS_FILE="$PKG/vars"
if [ -f "$VARS_FILE" ]; then
  # shellcheck disable=SC1090
  . "$VARS_FILE"
fi
APPNAME="${APPNAME:-}"
DISPLAY_NAME="${DISPLAY_NAME:-$APPNAME}"
TILE_NAME="${TILE_NAME:-}"
WEB_PORT="${WEB_PORT:-}"
MAINTAINER="${MAINTAINER:-$(id -un)}"
[ -n "$APPNAME" ] || { echo "缺少 APPNAME（在 packaging/fpk/vars 里定义）" >&2; exit 2; }
[ -n "$WEB_PORT" ] || { echo "缺少 WEB_PORT（网页设置面板端口，建议 18630-18699）" >&2; exit 2; }

[ -f "$PKG/manifest.template" ] || { echo "缺少 $PKG/manifest.template" >&2; exit 2; }
[ -f "$ROOT/app/main.py" ] || { echo "缺少 app/main.py" >&2; exit 2; }
[ -f "$ROOT/app/webconfig.py" ] || { echo "缺少 app/webconfig.py（设置面板服务）" >&2; exit 2; }
[ -f "$PKG/assets/icon.png" ] || { echo "缺少 $PKG/assets/icon.png（>=256x256 PNG）" >&2; exit 2; }

STAGE="$(mktemp -d)"
trap '[ "$KEEP" = 1 ] && echo "暂存目录保留: $STAGE" || rm -rf "$STAGE"' EXIT

# 1) 应用主体：程序和资源都放 app/ 下（解包后即安装目录根）
rsync -rl --delete \
  --exclude __pycache__ --exclude '*.pyc' --exclude 'config.local.json' \
  "$ROOT/app/" "$STAGE/app/"
mkdir -p "$STAGE/app/bin" "$STAGE/app/assets" "$STAGE/app/ui/images"
cp "$PKG/bin/app-run" "$STAGE/app/bin/${APPNAME}-run"
cp "$ROOT/scripts/tv_tile.py" "$STAGE/app/bin/tv_tile.py"
cp "$PKG/assets/icon.png" "$STAGE/app/assets/icon.png"
if [ -d "$PKG/platform" ]; then
  mkdir -p "$STAGE/app/platform"
  cp "$PKG/platform/"* "$STAGE/app/platform/" 2>/dev/null || true
  chmod 755 "$STAGE/app/platform/"*.sh 2>/dev/null || true
fi
chmod 755 "$STAGE/app/bin/${APPNAME}-run" "$STAGE/app/bin/tv_tile.py"

# 2) fpk 顶层：manifest / config / cmd
cp "$PKG/manifest.template" "$STAGE/manifest"
cp -r "$PKG/config" "$STAGE/config"
cp -r "$PKG/cmd" "$STAGE/cmd"
chmod +x "$STAGE"/cmd/*

# 3) 图标 64/256 + 应用中心 iframe 入口
python3 - "$STAGE" "$PKG/assets" <<'PY'
import sys, os
stage, adir = sys.argv[1], sys.argv[2]
src = os.path.join(adir, "icon.png")
try:
    from PIL import Image
    im = Image.open(src).convert("RGBA")
    for size, name in ((256, "ICON_256.PNG"), (64, "ICON.PNG")):
        im.resize((size, size), Image.LANCZOS).save(os.path.join(stage, name))
    print("[build_fpk] icons ok (PIL)")
except ImportError:
    # 没有 PIL 的机器：要求 assets 里已经备好两个尺寸，直接拷贝
    pairs = (("icon_256.png", "ICON_256.PNG"), ("icon_64.png", "ICON.PNG"))
    for s, d in pairs:
        p = os.path.join(adir, s)
        if not os.path.exists(p):
            sys.exit("[build_fpk] 无 PIL 且缺少 %s：准备 assets/icon_64.png 与 icon_256.png，或安装 Pillow" % p)
        open(os.path.join(stage, d), "wb").write(open(p, "rb").read())
    print("[build_fpk] icons ok (prebuilt)")
PY
cp "$STAGE/ICON.PNG" "$STAGE/app/ui/images/icon_64.png"
cp "$STAGE/ICON_256.PNG" "$STAGE/app/ui/images/icon_256.png"
cp "$PKG/ui/config" "$STAGE/app/ui/config"

# 4) 统一展开占位符（只处理文本文件）
python3 - "$STAGE" "$APPNAME" "$DISPLAY_NAME" "$TILE_NAME" "$WEB_PORT" "$MAINTAINER" <<'PY'
import os, sys
stage = sys.argv[1]
repl = {
    "@@APPNAME@@": sys.argv[2],
    "@@DISPLAY_NAME@@": sys.argv[3],
    "@@TILE_NAME@@": sys.argv[4],
    "@@WEB_PORT@@": sys.argv[5],
    "@@MAINTAINER@@": sys.argv[6],
}
for root, _dirs, files in os.walk(stage):
    for fn in files:
        if fn.endswith((".PNG", ".png", ".jpg", ".ico", ".so", ".bin")):
            continue
        p = os.path.join(root, fn)
        try:
            with open(p, encoding="utf-8") as fh:
                text = fh.read()
        except (UnicodeDecodeError, OSError):
            continue
        if not any(k in text for k in repl):
            continue
        for k, v in repl.items():
            text = text.replace(k, v)
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(text)
print("[build_fpk] placeholders ok")
PY

# 5) 打包
mkdir -p "$OUT_DIR"
( cd "$STAGE" && fnpack build --nosign )
FPK="$STAGE/$APPNAME.fpk"
[ -f "$FPK" ] || { echo "fnpack 未产出 $APPNAME.fpk" >&2; exit 3; }
mv "$FPK" "$OUT_DIR/$APPNAME.fpk"
say "完成: $OUT_DIR/$APPNAME.fpk ($(du -h "$OUT_DIR/$APPNAME.fpk" | cut -f1))"
tar -tzf "$OUT_DIR/$APPNAME.fpk" | head -20
