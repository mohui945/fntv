#!/bin/bash
# 建/更新数据库专用角色 fntv_gw（幂等，安装/升级都调用）
#
# 目标：面板自愈写入口表时不再借 postgres 超级用户，而用一个只有
# 「读 service_name、改自己那一行网关字段」权限的登录角色。
# 认证走密码：本机 pg_hba 对普通角色是 local all all md5。
set -u

PKGVAR="${TRIM_PKGVAR:-/usr/local/apps/@appdata/fnos-desktop}"
STATEFILE="/var/lib/fnos-tv/db.pass"
LOG="${PKGVAR}/install.log"
ROLE="fntv_gw"

plog() { echo "[db_setup] $1" >> "${LOG}" 2>/dev/null; }

command -v psql >/dev/null 2>&1 || { plog "没有 psql，跳过数据库角色"; exit 0; }
id -u fnos-desktop >/dev/null 2>&1 || { plog "包用户不存在，跳过数据库角色"; exit 0; }

mkdir -p /var/lib/fnos-tv
if [ -s "${STATEFILE}" ]; then
    PASS=$(head -c 200 "${STATEFILE}" | tr -d '[:space:]')
fi
case "${PASS:-}" in
    *[!0-9a-fA-F]*|"") PASS=""; ;;
esac
if [ -z "${PASS}" ] || [ "${#PASS}" -lt 32 ]; then
    PASS=$(python3 -c 'import secrets; print(secrets.token_hex(16))') || exit 0
    printf '%s\n' "${PASS}" > "${STATEFILE}.new"
    chmod 0600 "${STATEFILE}.new"
    chown fnos-desktop:fnos-desktop "${STATEFILE}.new" 2>/dev/null
    mv "${STATEFILE}.new" "${STATEFILE}"
fi
chown fnos-desktop:fnos-desktop "${STATEFILE}" 2>/dev/null
chmod 0600 "${STATEFILE}"

# 角色：不存在就建，存在就把口令对齐到本地文件（幂等）
if ! su - postgres -c "psql -d postgres -q -v ON_ERROR_STOP=1" >> "${LOG}" 2>&1 <<SQL
DO \$\$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '${ROLE}') THEN
    CREATE ROLE ${ROLE} LOGIN PASSWORD '${PASS}';
  ELSE
    ALTER ROLE ${ROLE} LOGIN PASSWORD '${PASS}';
  END IF;
END
\$\$;
ALTER ROLE ${ROLE} NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;
SQL
then
    plog "创建/更新角色 ${ROLE} 失败"
    exit 0
fi

# 授权：只给两库里这条应用那一行涉及的列（UPDATE 仍带 WHERE，见面板 SQL）
# 注意：面板写入口前要先「读回」现有 url/gateway_*（ENTRY_READ_SQL），
# 所以这些列必须同时有 SELECT。上一版只给了 SELECT(service_name)，真机上
# 读回直接 permission denied，入口自愈静默失败 —— 首装必须一次给全。
su - postgres -c "psql -d appcenter -q -v ON_ERROR_STOP=1" >> "${LOG}" 2>&1 <<'SQL'
GRANT USAGE ON SCHEMA public TO fntv_gw;
GRANT SELECT (id, app_id, service_name, type, url, default_url, gateway_socket, gateway_prefix),
      UPDATE (type, url, default_url, gateway_socket, gateway_prefix)
  ON TABLE app_service TO fntv_gw;
-- 应用中心每次升级都会重建 app_service（自增新 id），但 app_shortcut 仍指着
-- 旧 service_id，导致 service/list 的 shortcuts 变空、手机端快捷方式点不开。
-- 入口自愈顺手把这条应用的快捷方式对到当前 service 行。
GRANT SELECT (id, app_id, service_id, type),
      UPDATE (service_id)
  ON TABLE app_shortcut TO fntv_gw;
SQL
rc_app=$?

su - postgres -c "psql -d trim_sac -q -v ON_ERROR_STOP=1" >> "${LOG}" 2>&1 <<'SQL'
GRANT USAGE ON SCHEMA public TO fntv_gw;
GRANT SELECT (service_name, open_type, state, url, gateway_socket, gateway_prefix),
      UPDATE (open_type, state, gateway_socket, gateway_prefix, url)
  ON TABLE entry TO fntv_gw;
SQL
rc_sac=$?

if [ "${rc_app}" != "0" ] || [ "${rc_sac}" != "0" ]; then
    plog "列级授权失败（appcenter rc=${rc_app} / trim_sac rc=${rc_sac}）"
fi

# 用角色自己的口令验一次连通性（失败只记日志：面板侧还有 root 兜底路径）
if PGPASSWORD="${PASS}" psql -X -q -U "${ROLE}" -d appcenter -tAc 'SELECT 1' \
        >> "${LOG}" 2>&1; then
    plog "数据库专用角色 ${ROLE} 可用（口令文件 ${STATEFILE}）"
else
    plog "数据库专用角色 ${ROLE} 连通性检查失败"
fi
exit 0
