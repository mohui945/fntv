#!/bin/bash
# 入口地址修正 —— install_callback / upgrade_callback / cmd/main 共用。
#
# 只认一种写法：裸端口 + 明文 http（http://${host}:${PORT}/），和 fn-music-tv
# (18631)、hongguotv (18632) 一致。客户端读到的就是 protocol=http、port=${PORT}，
# 拼出来 http://<NAS>:${PORT}/，不碰 TLS，自签证书拦不到它。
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
  url = 'http://\${host}:${PORT}/',
  default_url = 'http://\${host}:${PORT}/',
  gateway_socket = '',
  gateway_prefix = ''
WHERE service_name = 'fnos-desktop.Application';"
    rc1=$?
    db_psql_fix trim_sac "UPDATE entry SET
  state = 'running',
  gateway_socket = '',
  gateway_prefix = '',
  url = '{\"protocol\":\"http\",\"port\":\"${PORT}\",\"path\":\"/\"}'
WHERE service_name = 'fnos-desktop.Application';"
    rc2=$?
    [ "${rc1}" -eq 0 ] && [ "${rc2}" -eq 0 ]
}
