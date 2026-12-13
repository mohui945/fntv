#!/bin/bash
# 入口地址修正 —— install_callback / upgrade_callback 共用。
#
# 历史（2.7.48 → 2.7.49 → 2.7.50）：
#   2.7.48 把入口写成 '://${host}/app/fnos-desktop/'（scheme 留空，让客户端
#   自己补）。飞牛客户端会拿主界面的 https 来补，而 NAS 用的是自签证书，
#   客户端不认 → 点开应用只有一句「<主机> 拒绝连接」。
#   2.7.49 改成 http://${host}:18620/，可面板启动时的自愈线程又把库改回网关
#   式，等于白改（日志里 15 秒后 app_service 又变回 '://${host}/app/...'）。
#
# 现在整条链路只认一种写法：裸端口 + 明文 http，和 fn-music-tv（18631）、
# hongguotv（18632）完全一致。客户端读到的就是 protocol=http、port=18620，
# 拼出来 http://<NAS>:18620/，不碰 TLS，也就不存在证书问题。
#
# 两个库都要写：
#   appcenter.app_service —— 应用中心界面/客户端显示的地址
#   trim_sac.entry        —— 入口表
#
# 调用方需先设好 TRIM_PKGVAR。返回 0 表示两处都写成功。
fix_gateway() {
    local rc1 rc2
    su - postgres -c "psql -d appcenter -v ON_ERROR_STOP=1" >> "${TRIM_PKGVAR}/install.log" 2>&1 <<SQL
UPDATE app_service SET
  url = 'http://\${host}:18620/',
  default_url = 'http://\${host}:18620/',
  gateway_socket = '',
  gateway_prefix = ''
WHERE service_name = 'fnos-desktop.Application';
SQL
    rc1=$?
    su - postgres -c "psql -d trim_sac -v ON_ERROR_STOP=1" >> "${TRIM_PKGVAR}/install.log" 2>&1 <<SQL2
UPDATE entry SET
  state = 'running',
  gateway_socket = '',
  gateway_prefix = '',
  url = '{"protocol":"http","port":"18620","path":"/"}'
WHERE service_name = 'fnos-desktop.Application';
SQL2
    rc2=$?
    [ "${rc1}" -eq 0 ] && [ "${rc2}" -eq 0 ]
}
