#!/bin/bash
# 统一网关（socket 式）修复 —— install_callback / upgrade_callback 共用。
#
# 为什么单独成文件：以前这两个回调各抄一份，结果升级那条漏了。升级装完
# app_service 又变回 http://host:18620/、trim_sac.entry 的 gateway_socket
# 被清空，外网 /app/fnos-desktop/ 立刻 403；而局域网 18620 照样通，
# 看上去一切正常，极难发现（实测：装完当天能用，第二天开机就废）。
#
# 两个库都要写：
#   appcenter.app_service —— 应用中心界面里显示的地址
#   trim_sac.entry        —— 网关 trim_http_cgi 真正查的表
#
# 调用方需先设好 APPDEST / TRIM_PKGVAR。返回 0 表示两处都写成功。
fix_gateway() {
    local sock="${APPDEST}/app.sock"
    local rc1 rc2
    mkdir -p "$(dirname "${sock}")" 2>/dev/null
    su - postgres -c "psql -d appcenter -v ON_ERROR_STOP=1" >> "${TRIM_PKGVAR}/install.log" 2>&1 <<SQL
UPDATE app_service SET
  url = '://\${host}/app/fnos-desktop/',
  default_url = '://\${host}/app/fnos-desktop/',
  gateway_socket = '${sock}',
  gateway_prefix = '/app/fnos-desktop'
WHERE service_name = 'fnos-desktop.Application';
SQL
    rc1=$?
    su - postgres -c "psql -d trim_sac -v ON_ERROR_STOP=1" >> "${TRIM_PKGVAR}/install.log" 2>&1 <<SQL2
UPDATE entry SET
  state = 'running',
  gateway_socket = '${sock}',
  gateway_prefix = '/app/fnos-desktop',
  url = '{"path":"/app/fnos-desktop/"}'::jsonb
WHERE service_name = 'fnos-desktop.Application';
SQL2
    rc2=$?
    [ "${rc1}" -eq 0 ] && [ "${rc2}" -eq 0 ]
}
