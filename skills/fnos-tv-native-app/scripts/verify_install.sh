#!/bin/bash
# verify_install.sh —— 装完 fpk 后的只读基础验收（包用户架构，无需 root）。
# 用法：bash scripts/verify_install.sh <appname> <web_port>
# 检查：manifest/版本、入口文件、HTTP /api/state、app.sock、webconfig 进程非 root。
# 应用中心「停止/启动」请在 Web UI 手动操作后，再用本脚本或端口检查确认。
set -u
APPNAME="${1:?用法: verify_install.sh <appname> <web_port>}"
PORT="${2:?缺少 web_port}"
FAIL=0

say() { printf '\n--- %s ---\n' "$*"; }
ok()  { printf 'OK   %s\n' "$*"; }
bad() { printf 'FAIL %s\n' "$*"; FAIL=1; }

say "1. 安装 manifest 与版本"
MAN="/var/apps/${APPNAME}/manifest"
if [ -r "$MAN" ]; then
  VER="$(sed -n 's/^version[[:space:]]*=[[:space:]]*//p' "$MAN" | head -n1)"
  [ -n "$VER" ] && ok "$MAN version=$VER" || bad "manifest 未读到 version"
  grep -q '^install_type[[:space:]]*=[[:space:]]*package' "$MAN" && ok "install_type=package" || bad "manifest 不是 install_type=package"
else
  bad "找不到 $MAN（应用可能未安装）"
fi

say "2. 入口文件"
if [ -x "/usr/local/bin/${APPNAME}-run" ]; then
  ok "/usr/local/bin/${APPNAME}-run 可执行"
elif [ -x "/var/apps/${APPNAME}/target/bin/${APPNAME}-run" ]; then
  ok "/var/apps/${APPNAME}/target/bin/${APPNAME}-run 可执行"
else
  bad "找不到 ${APPNAME}-run 入口（检查 config/resource usr-local-linker 与安装目录）"
fi

say "3. 设置面板 HTTP"
code="$(curl -s -m 3 -o /dev/null -w '%{http_code}' "http://127.0.0.1:${PORT}/api/state" 2>/dev/null || echo 000)"
[ "$code" = "200" ] && ok "http://127.0.0.1:${PORT}/api/state = 200" || bad "面板 /api/state 返回 $code"

say "4. 统一网关 socket"
if [ -S "/var/apps/${APPNAME}/target/app.sock" ] || [ -S "/vol1/@appcenter/${APPNAME}/app.sock" ]; then
  ok "app.sock 存在（统一网关可反代）"
else
  bad "找不到 ${APPNAME} 的 app.sock（外网 /app/${APPNAME}/ 可能 403）"
fi

say "5. webconfig 进程归属（必须非 root）"
PIDS="$(pgrep -f "webconfig\\.py --port ${PORT}( |$)" 2>/dev/null || true)"
if [ -z "$PIDS" ]; then
  bad "未找到 webconfig.py --port ${PORT} 进程（可能未启动或命令不同）"
else
  for pid in $PIDS; do
    owner="$(ps -o user= -p "$pid" 2>/dev/null | tr -d '[:space:]')"
    if [ -z "$owner" ]; then
      bad "无法读取 PID $pid 的属主"
    elif [ "$owner" = "root" ]; then
      bad "PID $pid 以 root 运行（包用户架构不允许）"
    else
      ok "PID $pid 属主=$owner（非 root）"
    fi
  done
fi

echo
[ "$FAIL" = 0 ] && echo "验收通过（应用中心停止/启动请继续在 Web UI 手动验证）" || { echo "验收未通过（见上面 FAIL）"; exit 1; }