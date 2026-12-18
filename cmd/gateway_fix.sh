#!/bin/bash
# 入口地址修正 —— install_callback / upgrade_callback / cmd/main 共用。
#
# 统一网关 socket 式（与夸克网盘/光鸭云盘/红果TV 同款）：
#   type=iframe，url=://${host}/app/fnos-desktop/，
#   gateway_socket=/var/apps/fnos-desktop/target/app.sock，gateway_prefix=/app/fnos-desktop。
# 手机 App 走 /app/fnos-desktop/ 统一网关路径；裸端口 http://<NAS>:18620/ 会让
# 客户端进本地代理虚拟主机分支并拼出坏主机名 fnos-desktop.
#
# 两个库都要写：
#   appcenter.app_service —— 应用中心界面/客户端显示的地址
#   trim_sac.entry        —— 入口表
#
# 数据库身份：优先用专用角色 fntv_gw（口令文件 /var/lib/fnos-tv/db.pass）；
# 角色还没建出来的首次安装才退回 postgres。面板运行期不再借超级用户。
#
# 调用方需先设好 TRIM_PKGVAR。返回 0 表示两处都写成功。
. "$(dirname "$0")/fntv-port.env"
PORT="${FNTV_PANEL_PORT:?缺少 cmd/fntv-port.env：打包不完整}"
GATEWAY_SOCKET="/var/apps/fnos-desktop/target/app.sock"
GATEWAY_PREFIX="/app/fnos-desktop"

db_psql_fix() {
    local db="$1" sql="$2"
    if [ -s /var/lib/fnos-tv/db.pass ]; then
        PGPASSWORD="$(cat /var/lib/fnos-tv/db.pass)" psql -X -q \
            -v ON_ERROR_STOP=1 -U fntv_gw -d "${db}" \
            >> "${TRIM_PKGVAR}/install.log" 2>&1 <<< "${sql}"
    else
        su - postgres -c "psql -d ${db} -q -v ON_ERROR_STOP=1" \
            >> "${TRIM_PKGVAR}/install.log" 2>&1 <<< "${sql}"
    fi
}

fix_gateway() {
    local rc1 rc2
    db_psql_fix appcenter "UPDATE app_service SET
  type = 'iframe',
  url = '://\${host}/app/fnos-desktop/',
  default_url = '://\${host}/app/fnos-desktop/',
  gateway_socket = '${GATEWAY_SOCKET}',
  gateway_prefix = '${GATEWAY_PREFIX}'
WHERE service_name = 'fnos-desktop.Application';"
    rc1=$?
    db_psql_fix appcenter "UPDATE app_shortcut s SET
  service_id = a.id
FROM app_service a
WHERE a.service_name = 'fnos-desktop.Application'
  AND s.app_id = a.app_id
  AND s.service_id IS DISTINCT FROM a.id;"
    rc1b=$?
    [ "${rc1b}" -eq 0 ] || rc1=1
    db_psql_fix trim_sac "UPDATE entry SET
  state = 'running',
  open_type = 'iframe',
  gateway_socket = '${GATEWAY_SOCKET}',
  gateway_prefix = '${GATEWAY_PREFIX}',
  url = '{\"path\":\"/app/fnos-desktop/\"}'
WHERE service_name = 'fnos-desktop.Application';"
    rc2=$?
    [ "${rc1}" -eq 0 ] && [ "${rc2}" -eq 0 ]
}
