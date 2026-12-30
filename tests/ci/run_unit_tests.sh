#!/bin/bash
# 在干净环境里跑面板单元测试：
#   - 用 /tmp 下的假 TRIM_PKGETC/PKGVAR/APPDEST，不碰真实 /var/apps
#   - 额外铺一份假 /var/apps（fnOS 原生应用发现路径），只给只读测试用
#   - 需要 root：lightdm / plymouth / 权限类用例会写系统路径，runner 本身就是一次性容器
# 用法：sudo bash tests/ci/run_unit_tests.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
WORK="${FNTV_CI_FIXTURE:-/tmp/fntv-ci}"
PY="${PYTHON:-python3}"

if [ "$(id -u)" != "0" ]; then
  echo "需要在一次性容器/测试机里以 root 跑（会创建 /var/apps、/vol1、/vol2 夹具）" >&2
  exit 2
fi

rm -rf "$WORK"
mkdir -p "$WORK/appetc/fnos-desktop" "$WORK/appvar/fnos-desktop" \
         "$WORK/appdest/fnos-desktop"
# 面板按 APPDEST/server/... 找随包资源（plymouth 主题等）；软链回仓库，
# 保证测试读的是当前工作树，而不是一份过期拷贝。
ln -s "$ROOT/app/server" "$WORK/appdest/fnos-desktop/server"

# 假 /var/apps：fnOS 包目录布局。测试只读它，安装/升级类用例自己 monkeypatch。
mkdir -p /var/apps/fnos-desktop/{etc,var,target}
mkdir -p /var/apps/fn-music-tv/target/bin /var/apps/hongguotv/target/bin
printf '#!/bin/sh\nexit 0\n' > /var/apps/fn-music-tv/target/bin/fn-music-tv-run
printf '#!/bin/sh\nexit 0\n' > /var/apps/hongguotv/target/bin/fn-hongguo-tv-run
chmod 755 /var/apps/fn-music-tv/target/bin/fn-music-tv-run \
          /var/apps/hongguotv/target/bin/fn-hongguo-tv-run
ln -sfn "$ROOT/app/server/tv-assets" /var/apps/fnos-desktop/target/server 2>/dev/null || true

# bwrap 沙箱用例会检查 /vol1、/vol2 是否被挂成空 tmpfs；先让目录真实存在。
mkdir -p /vol1 /vol2

export TRIM_PKGETC="$WORK/appetc/fnos-desktop"
export TRIM_PKGVAR="$WORK/appvar/fnos-desktop"
export TRIM_APPDEST="$WORK/appdest/fnos-desktop"
export QT_QPA_PLATFORM=offscreen
export QTWEBENGINE_CHROMIUM_FLAGS="--no-sandbox --disable-gpu"

cd "$ROOT"
# 架构检查只依赖标准库，先阻断隐式全局依赖，再进入系统路径单元测试。
echo "### 架构边界与存量防退化"
"$PY" tools/check_architecture.py --root "$ROOT"
# 统一测试树：tests/ 根目录 + tests/tv/unit；e2e 需要 Xvfb/openbox，不进 CI 单元集。
exec "$PY" -m pytest tests --ignore=tests/tv/e2e -q --continue-on-collection-errors
