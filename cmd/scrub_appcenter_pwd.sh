#!/bin/bash
# 清理应用中心 app_env 里遗留的面板密码向导字段。
# 旧版本向导有 wizard_panel_pwd，应用中心会把它可取回地存进 appcenter.app_env
# 并在「运行设置」里明文回显。2.7.120 起面板密码不再经应用中心提交/修改，
# 升级后把旧行一并删掉，避免残留可逆口令；失败不影响应用启动。
set -u
if [ "${1:-}" = "--delayed" ] && command -v systemd-run >/dev/null 2>&1; then
    # 应用中心在升级回调返回后还可能回写旧 app_env 行；排一个独立瞬态单元
    # 延迟清理，不受回调进程组退出影响。
    systemd-run --quiet --no-block --collect \
        --unit="fntv-scrub-appcenter-pwd-$$-$(date +%s)" \
        --on-active=15s /bin/bash "$0" >/dev/null 2>&1 || true
    exit 0
fi
if command -v psql >/dev/null 2>&1; then
    su - postgres -c "psql -d appcenter -q -v ON_ERROR_STOP=1" >/dev/null 2>&1 <<'SQL' || true
DELETE FROM app_env
WHERE k = 'wizard_panel_pwd'
  AND app_id IN (SELECT id FROM app WHERE app_name = 'fnos-desktop');
SQL
fi
exit 0
