#!/bin/bash
# gateway_fix.sh —— 把本应用在飞牛统一网关注册成「socket 式」（FN Connect 外网必需）。
# 由 install_callback 与 upgrade_callback 共用；常驻进程启动 15 秒后也应再跑一次
# （应用中心会在安装/升级收尾时把这两行改回端口式，只写一次会被覆盖）。
#
# 调用方需先设好：
#   APPDEST   安装目录（$TRIM_APPDEST）
#   TRIM_PKGVAR 日志目录
set -u
APPNAME="@@APPNAME@@"
SERVICE="${APPNAME}.Application"
PREFIX="/app/${APPNAME}"
SOCK="${APPDEST}/app.sock"
LOG="${TRIM_PKGVAR:-/var/apps/${APPNAME}/var}/install.log"

log() { echo "$(date '+%F %T') $*" >> "$LOG" 2>/dev/null || true; }

mkdir -p "$(dirname "$SOCK")" 2>/dev/null || true

su - postgres -c "psql -d appcenter -q -v ON_ERROR_STOP=1" >> "$LOG" 2>&1 <<SQL
UPDATE app_service SET
  url = '://\${host}${PREFIX}/',
  default_url = '://\${host}${PREFIX}/',
  gateway_socket = '${SOCK}',
  gateway_prefix = '${PREFIX}'
WHERE service_name = '${SERVICE}';
SQL
RC1=$?

su - postgres -c "psql -d trim_sac -q -v ON_ERROR_STOP=1" >> "$LOG" 2>&1 <<SQL2
UPDATE entry SET
  state = 'running',
  gateway_socket = '${SOCK}',
  gateway_prefix = '${PREFIX}',
  url = '{"path":"${PREFIX}/"}'::jsonb
WHERE service_name = '${SERVICE}';
SQL2
RC2=$?

if [ "$RC1" -eq 0 ] && [ "$RC2" -eq 0 ]; then
  log "gateway ok: ${SERVICE} socket=${SOCK} prefix=${PREFIX}"
  exit 0
fi
log "WARN gateway 注册失败 rc1=${RC1} rc2=${RC2}（应用中心可能稍后回写为端口式）"
exit 1
