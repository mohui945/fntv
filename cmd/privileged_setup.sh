#!/bin/bash
# 部署特权分离所需的系统文件（幂等，安装/升级/配置变更都调用）
#
# 做四件事：
#   1. 把 helper 装到 /usr/lib/fntv/privileged/fntv（root:root 0755），
#      并写 fntv.conf 告诉它面板和解释器在哪；
#   2. 渲染并安装五个 systemd 单元到 /etc/systemd/system；
#   3. 写 /etc/sudoers.d/fnos-desktop（逐条命令、无通配符），visudo 校验；
#   4. 修正运行期目录属主（面板用户 fnos-desktop，不是 root）。
set -u

APPDEST="${TRIM_APPDEST:-}"
[ -n "${APPDEST}" ] || APPDEST="/var/apps/fnos-desktop/target"
[ -d "${APPDEST}/server" ] || APPDEST="${APPDEST}/target"
PANEL="${APPDEST}/server/panel.py"
SRC_UNITS="${APPDEST}/packaging"
SRC_PRIV="${APPDEST}/privileged/fntv"

BUNDLE_USER="fnos-desktop"
PKGETC="${TRIM_PKGETC:-/usr/local/apps/@appconf/fnos-desktop}"
PKGVAR="${TRIM_PKGVAR:-/usr/local/apps/@appdata/fnos-desktop}"
LOG="${PKGVAR}/install.log"

plog() { echo "[privileged_setup] $1" >> "${LOG}" 2>/dev/null; }

PYBIN=$(command -v python3 2>/dev/null || echo /usr/bin/python3)

[ -f "${PANEL}" ] || { plog "面板程序缺失：${PANEL}"; exit 1; }
[ -f "${SRC_PRIV}" ] || { plog "helper 源码缺失：${SRC_PRIV}"; exit 1; }
id -u "${BUNDLE_USER}" >/dev/null 2>&1 || {
    plog "包用户 ${BUNDLE_USER} 不存在（应用中心尚未创建？）"; exit 1; }

# ------------------------------------------------- 0. 附加组（真机验证后补）
# audio：面板用户直接写声卡控件（麦克风录音增益），失败才走 helper mic-boost。
# OfficialAppUsers：本机 postgres 的 unix socket 只授这个组 rw（socket 文件
# 0660 + ACL group:OfficialAppUsers）。不给这个组，面板连不上 socket，数据库
# 专用角色用不了 —— 真机首测就在这里栽过。
for g in audio OfficialAppUsers; do
    getent group "${g}" >/dev/null 2>&1 || continue
    if id -nG "${BUNDLE_USER}" 2>/dev/null | tr ' ' '\n' | grep -qx "${g}"; then
        continue
    fi
    if usermod -aG "${g}" "${BUNDLE_USER}" >> "${LOG}" 2>&1; then
        plog "已把 ${BUNDLE_USER} 加入 ${g} 组"
    else
        plog "把 ${BUNDLE_USER} 加入 ${g} 组失败"
    fi
done

# ---------------------------------------------------------------- 1. helper
install -d -m 0755 -o root -g root /usr/lib/fntv /usr/lib/fntv/privileged
install -m 0755 -o root -g root "${SRC_PRIV}" /usr/lib/fntv/privileged/fntv || {
    plog "helper 安装失败"; exit 1; }
cat > /usr/lib/fntv/fntv.conf <<EOF
# 由 fnos-desktop 安装写入，勿手工改
PANEL=${PANEL}
PYTHON=${PYBIN}
EOF
chmod 0644 /usr/lib/fntv/fntv.conf
chown root:root /usr/lib/fntv/fntv.conf

# ---------------------------------------------------------------- 2. units
DESKTOP_USER=$(sed -n 's/^user=//p' "${PKGETC}/desktop.conf" 2>/dev/null | head -1)
if [ -z "${DESKTOP_USER}" ]; then
    DESKTOP_USER=$(getent passwd | awk -F: '$3>=1000 && $3<65534 && $1!="nobody" {print $1; exit}')
fi
DESKTOP_HOME=$(getent passwd "${DESKTOP_USER}" 2>/dev/null | cut -d: -f6)
[ -n "${DESKTOP_HOME}" ] || DESKTOP_HOME="/home/${DESKTOP_USER}"
USERTOKDIR="${DESKTOP_HOME}/.config/fnos-tv"

render() {
    sed -e "s|@@PY@@|${PYBIN}|g" \
        -e "s|@@PANEL@@|${PANEL}|g" \
        -e "s|@@HOME@@|/var/lib/fnos-desktop/home|g" \
        -e "s|@@USERTOKDIR@@|${USERTOKDIR}|g" \
        -e "s|@@ETC@@|${PKGETC}|g" \
        -e "s|@@VAR@@|${PKGVAR}|g" \
        -e "s|@@DEST@@|${APPDEST}|g" "$1"
}

for u in fnos-desktop-panel.service fntv-install.service fntv-hw@.service \
         fntv-desktop@.service fntv-autostart@.service fntv-desktop-apply.service; do
    [ -f "${SRC_UNITS}/${u}" ] || { plog "缺少单元模板 ${u}"; exit 1; }
    render "${SRC_UNITS}/${u}" > "/etc/systemd/system/${u}.tmp" || exit 1
    chmod 0644 "/etc/systemd/system/${u}.tmp"
    mv "/etc/systemd/system/${u}.tmp" "/etc/systemd/system/${u}"
done
if command -v systemctl >/dev/null 2>&1; then
    systemctl daemon-reload >> "${LOG}" 2>&1
    systemctl enable fnos-desktop-panel.service >> "${LOG}" 2>&1
fi

# ---------------------------------------------------------------- 3. sudoers
install -m 0440 -o root -g root "${SRC_UNITS}/fnos-desktop.sudoers" \
    /etc/sudoers.d/fnos-desktop.tmp || { plog "sudoers 写入失败"; exit 1; }
if visudo -cf /etc/sudoers.d/fnos-desktop.tmp >> "${LOG}" 2>&1; then
    mv /etc/sudoers.d/fnos-desktop.tmp /etc/sudoers.d/fnos-desktop
    chmod 0440 /etc/sudoers.d/fnos-desktop
else
    rm -f /etc/sudoers.d/fnos-desktop.tmp
    plog "sudoers 校验失败，已放弃写入（面板仍以旧方式运行）"
    exit 1
fi

# ---------------------------------------------------------------- 4. 目录属主
install -d -m 0750 -o root -g root /var/lib/fnos-desktop
install -d -m 0750 -o "${BUNDLE_USER}" -g "${BUNDLE_USER}" /var/lib/fnos-desktop/home
install -d -m 0700 -o "${BUNDLE_USER}" -g "${BUNDLE_USER}" /run/fntv
[ -d "${USERTOKDIR}" ] || install -d -m 0700 -o "${DESKTOP_USER}" -g "$(id -gn "${DESKTOP_USER}" 2>/dev/null || echo Users)" "${USERTOKDIR}"

# 这些目录是面板 unit 的 ReadWritePaths：路径不存在时 systemd 会拒绝启动面板，
# 首次安装时它们还没被安装流程创建，所以先建空目录再交属主。
for d in "${PKGETC}" "${PKGVAR}" /usr/local/share/fnos-tv \
         /usr/local/share/fnos-tv-voice /var/lib/fnos-tv; do
    install -d -m 0755 -o "${BUNDLE_USER}" -g "${BUNDLE_USER}" "${d}" 2>/dev/null
    [ -d "${d}" ] || continue
    chown -R "${BUNDLE_USER}:${BUNDLE_USER}" "${d}" 2>/dev/null
done
# 插件日志：插件以桌面用户身份写，面板以包用户读。
# install -d 对已存在目录不改属主，所以这里显式 chown/chmod：目录归桌面用户、
# 组给 AppUsers（包用户在这个组里）并放开组写，两边都能落盘/读取。
install -d -m 0775 /var/lib/fnos-tv/plugin-logs 2>/dev/null
if [ -d /var/lib/fnos-tv/plugin-logs ]; then
    chown "${DESKTOP_USER}:AppUsers" /var/lib/fnos-tv/plugin-logs 2>/dev/null
    chmod 0775 /var/lib/fnos-tv/plugin-logs 2>/dev/null
fi
# 两个口令文件必须 0600：本机口令、数据库口令
for f in /var/lib/fnos-tv/local.token /var/lib/fnos-tv/db.pass; do
    [ -f "${f}" ] || continue
    chown "${BUNDLE_USER}:${BUNDLE_USER}" "${f}" 2>/dev/null
    chmod 0600 "${f}"
done
# 插件目录本身要能被桌面用户读（磁贴、插件源码）
[ -d /var/lib/fnos-tv/plugins ] && chmod 0755 /var/lib/fnos-tv/plugins

plog "helper / sudoers / 单元 / 目录属主 已就绪（面板用户 ${BUNDLE_USER}，桌面用户 ${DESKTOP_USER}）"
exit 0
