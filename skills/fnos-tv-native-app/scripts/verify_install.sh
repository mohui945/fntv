#!/bin/bash
# verify_install.sh —— 装完 fpk 后的最小验收：应用中心状态、面板可访问、停止/启动真生效。
# 用法（在电视/NAS 本机，需 root）：
#   sudo bash scripts/verify_install.sh <appname> <web_port>
# 通过标准：4 项全 OK；任何一项失败都会打印证据，按 references/fpk-contracts.md 排查。
set -u
APPNAME="${1:?用法: verify_install.sh <appname> <web_port>}"
PORT="${2:?缺少 web_port}"
UNIT="${APPNAME}-web.service"
FAIL=0

say() { printf '\n--- %s ---\n' "$*"; }
ok()  { printf 'OK   %s\n' "$*"; }
bad() { printf 'FAIL %s\n' "$*"; FAIL=1; }

say "1. 应用中心状态"
appcenter-cli list 2>/dev/null | grep -i "$APPNAME" || bad "应用中心没有 $APPNAME"

say "2. systemd 单元指向安装目录"
systemctl cat "$UNIT" 2>/dev/null | grep -E 'WorkingDirectory|ExecStart|User=' || bad "没有 $UNIT"

say "3. 设置面板 HTTP"
code="$(curl -s -m 3 -o /dev/null -w '%{http_code}' "http://127.0.0.1:${PORT}/" || echo 000)"
[ "$code" = "200" ] && ok "http://127.0.0.1:${PORT}/ = 200" || bad "面板返回 $code（看 journalctl -u $UNIT -n 40）"

say "4. 停止 → 端口关闭 / 状态 stopped"
appcenter-cli stop "$APPNAME" >/dev/null 2>&1
sleep 2
code="$(curl -s -m 3 -o /dev/null -w '%{http_code}' "http://127.0.0.1:${PORT}/" || echo 000)"
[ "$code" = "000" ] && ok "停止后面板端口已关闭" || bad "停止后仍返回 $code（cmd/main 的 stop 分支没生效）"
appcenter-cli list 2>/dev/null | grep -i "$APPNAME"

say "5. 启动 → 200 / running"
appcenter-cli start "$APPNAME" >/dev/null 2>&1
for _i in 1 2 3 4 5 6 7 8 9 10; do
  code="$(curl -s -m 2 -o /dev/null -w '%{http_code}' "http://127.0.0.1:${PORT}/" || echo 000)"
  [ "$code" = "200" ] && break
  sleep 1
done
[ "$code" = "200" ] && ok "启动后 200" || bad "启动后 $code"
appcenter-cli list 2>/dev/null | grep -i "$APPNAME"

say "6. 统一网关（FN Connect 外网）"
if ss -xl 2>/dev/null | grep -q "/${APPNAME}/app.sock"; then
  ok "app.sock 在监听（外网走统一网关）"
else
  bad "没有 ${APPNAME}/app.sock：外网 /app/${APPNAME}/ 会 403"
fi
GW="$(su - postgres -c "psql -d trim_sac -Atc \"select gateway_socket,gateway_prefix from entry where service_name='${APPNAME}.Application'\"" 2>/dev/null)"
case "$GW" in
  *app.sock*) ok "trim_sac.entry 已登记：$GW" ;;
  *)           bad "trim_sac.entry 未登记为 socket 式（当前：${GW:-空}），应用中心可能回写过" ;;
esac

echo
[ "$FAIL" = 0 ] && echo "验收通过" || { echo "验收未通过（见上面 FAIL）"; exit 1; }
