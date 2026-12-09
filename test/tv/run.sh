#!/usr/bin/env bash
# fnos TV 启动器测试入口。
#
#   ./test/tv/run.sh l0     静态检查（30 秒，不启 GUI）
#   ./test/tv/run.sh unit   单元测试（离屏，含 tests/ 下的安全/驱动测试）
#   ./test/tv/run.sh e2e    端到端（Xvfb + openbox + 真实按键，约 3 分钟）
#   ./test/tv/run.sh fuzz   只跑模糊测试（约 40 秒）
#   ./test/tv/run.sh all    全部
#
# 依赖（本机应用中心已有）：Xvfb、openbox、xdotool、ImageMagick(import)、
# python3 + PyQt6 + PIL + pytest。缺任何一个 e2e 会直接报出来，不会静默跳过。
set -uo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PY="${PYTHON:-/usr/bin/python3}"
cd "$ROOT"

run_l0()   { ./test/tv/l0/check_static.sh; }
run_unit() {
  # 清掉外部注入的 TRIM_SERVICE_PORT：空串会让 panel.build_parser() 直接抛
  # ValueError，测试必须在干净环境下跑才有意义。
  env -u TRIM_SERVICE_PORT QT_QPA_PLATFORM=offscreen \
    "$PY" -m pytest test/tv/unit tests -q
}
run_e2e()  { "$PY" -m pytest test/tv/e2e -q; }
run_fuzz() { "$PY" -m pytest test/tv/e2e/test_fuzz.py -q; }

target="${1:-all}"
rc=0
case "$target" in
  l0)   run_l0 ;;
  unit) run_unit ;;
  e2e)  run_e2e ;;
  fuzz) run_fuzz ;;
  all)
    echo "### L0 静态检查"
    run_l0 || rc=1
    echo "### L1 单元测试"
    run_unit || rc=1
    echo "### L2 端到端（含模糊）"
    run_e2e || rc=1
    ;;
  *)
    echo "用法：$0 [l0|unit|e2e|fuzz|all]" >&2
    exit 2
    ;;
esac

if [ "$rc" -eq 0 ]; then
  printf '\n\033[32m全部通过\033[0m\n'
else
  printf '\n\033[31m有失败用例\033[0m\n'
fi
exit "$rc"
