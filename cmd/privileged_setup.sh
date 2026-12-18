#!/bin/bash
# 部署特权分离所需的系统文件（幂等，安装/升级/配置变更都调用）
#
# 做四件事：
#   1. 把 helper 装到 /usr/lib/fntv/privileged/fntv（root:root 0755），
#      并写 fntv.conf 告诉它面板和解释器在哪；
#   2. 渲染并安装系统单元到 /etc/systemd/system（面板、安装队列、启停、
#      特权服务 fntv-privd）；
#   3. 删掉旧的 sudoers 白名单（2.7.83 起提权只走 fntv-privd 守护进程，
#      不再「面板用户 sudo 调 helper」）；
#   4. 修正运行期目录属主（面板用户 fnos-desktop，不是 root）。
#      桌面会话内的用户单元装到 /etc/systemd/user（见 2b）。
set -u

APPDEST="${TRIM_APPDEST:-}"
if [ -z "${APPDEST}" ]; then
    # 兜底按应用中心两种实际安装形态找，不写死某个卷或开发目录
    for _cand in /usr/local/apps/@appcenter/fnos-desktop \
                 /var/apps/fnos-desktop/target /var/apps/fnos-desktop; do
        if [ -f "${_cand}/server/panel.py" ]; then
            APPDEST="${_cand}"
            break
        fi
    done
    [ -n "${APPDEST}" ] || APPDEST="/var/apps/fnos-desktop/target"
fi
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
# video/render：面板的硬解体检子进程要打开 /dev/dri/renderD128 做真实
# vaInitialize；不在 render 组里会直接 EACCES，把正常显卡误判成「硬解不可用」。
for g in audio OfficialAppUsers video render; do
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
# 守护进程靠 PANEL_USER/PANEL_GROUP 认面板（不按文件属主认，见 helper 里的注释）。
# 直接从面板单元里取，避免两处写死同一个用户名。
PANEL_UNIT_SRC="${SRC_UNITS}/fnos-desktop-panel.service"
PANEL_USER=$(sed -n 's/^User=//p' "${PANEL_UNIT_SRC}" 2>/dev/null | head -1)
PANEL_GROUP=$(sed -n 's/^Group=//p' "${PANEL_UNIT_SRC}" 2>/dev/null | head -1)
cat > /usr/lib/fntv/fntv.conf <<EOF
# 由 fnos-desktop 安装写入，勿手工改
PANEL=${PANEL}
PYTHON=${PYBIN}
PANEL_USER=${PANEL_USER}
PANEL_GROUP=${PANEL_GROUP}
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
DESKTOP_GROUP=$(id -gn "${DESKTOP_USER}" 2>/dev/null || echo Users)
USER_UNITS_DIR="/etc/systemd/user"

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
         fntv-desktop@.service fntv-autostart@.service fntv-desktop-apply.service \
         fntv-privd.service fntv-gwfix.service fnos-tv-monitor.service \
         fnos-tv-monitor.timer; do
    [ -f "${SRC_UNITS}/${u}" ] || { plog "缺少单元模板 ${u}"; exit 1; }
    render "${SRC_UNITS}/${u}" > "/etc/systemd/system/${u}.tmp" || exit 1
    chmod 0644 "/etc/systemd/system/${u}.tmp"
    mv "/etc/systemd/system/${u}.tmp" "/etc/systemd/system/${u}"
done
if command -v systemctl >/dev/null 2>&1; then
    systemctl daemon-reload >> "${LOG}" 2>&1
    systemctl enable fnos-desktop-panel.service >> "${LOG}" 2>&1
    # 特权服务先起来：面板一启动就会问它要状态，没起来面板会按 fail-closed
    # 报「特权服务未就绪」，而不是悄悄退回 sudo。
    systemctl enable fntv-privd.service >> "${LOG}" 2>&1
    systemctl restart fntv-privd.service >> "${LOG}" 2>&1 \
        || plog "特权服务启动失败（面板的特权功能会不可用）"
    # 本地探活定时器只 enable，不在此刻 start：安装/升级还在进行中，
    # 由 install_now / upgrade_callback 收尾时启动并清维护窗口。
    systemctl enable fnos-tv-monitor.timer >> "${LOG}" 2>&1
fi

# ------------------------------------- 2b. 桌面会话的用户单元（/etc/systemd/user）
# 会话内的服务（遥控代理 18690、本地后端 8765-8768、语音 wake/asr）属于
# 「桌面用户」而不是系统，所以用 user 单元；装到 /etc/systemd/user（系统级
# 共享，换桌面用户也不用重装）。
# 四个单元都没有 [Install]：fntv-session.target 用 Wants 带遥控代理，本地
# 后端与语音由启动器按需 start、靠 PartOf 随会话停 —— 所以这里不 enable。
install -d -m 0755 -o root -g root "${USER_UNITS_DIR}"
for u in fntv-session.target fntv-side@.service fntv-voice@.service \
         fntv-remote.service; do
    [ -f "${SRC_UNITS}/${u}" ] || { plog "缺少用户单元模板 ${u}"; exit 1; }
    render "${SRC_UNITS}/${u}" > "${USER_UNITS_DIR}/${u}.tmp" || exit 1
    chmod 0644 "${USER_UNITS_DIR}/${u}.tmp"
    mv "${USER_UNITS_DIR}/${u}.tmp" "${USER_UNITS_DIR}/${u}"
done
if command -v systemctl >/dev/null 2>&1; then
    # 让桌面用户的 user manager 立刻认识新单元；用户没登录时会失败，
    # 无所谓——会话脚本每次启动都会 daemon-reload 一次。
    systemctl --user -M "${DESKTOP_USER}@" daemon-reload >> "${LOG}" 2>&1 \
        || plog "用户单元 daemon-reload 未执行（下次会话会重扫）"
fi

# ---------------------------------------------------------------- 3. sudoers（撤）
# 2.7.83：提权不再经过 sudo。旧版把「面板用户 sudo 调 helper」逐条写进
# /etc/sudoers.d/fnos-desktop，面板进程被攻破就等于拿到那张名单上的 root
# 动作；现在只剩 fntv-privd 一个 root 守护进程，socket 权限 + SO_PEERCRED
# 双重复核。升级时把旧文件删掉——留着就是第二条提权路径。
if [ -f /etc/sudoers.d/fnos-desktop ]; then
    rm -f /etc/sudoers.d/fnos-desktop && plog "已移除旧的 sudoers 白名单"
fi
rm -f /etc/sudoers.d/fnos-desktop.tmp 2>/dev/null || true

# ---------------------------------------------------------------- 4. 目录属主
install -d -m 0751 -o root -g root /var/lib/fnos-desktop
# 0751：/var/lib/fnos-desktop 是面板 HOME 的父目录，包用户必须能穿越进入
# home；不给 r 所以列不出 root 的 monitor/rollback 等目录（它们仍是 0700）。
install -d -m 0700 -o root -g root /var/lib/fnos-desktop/monitor
install -d -m 0750 -o "${BUNDLE_USER}" -g "${BUNDLE_USER}" /var/lib/fnos-desktop/home
install -d -m 0700 -o "${BUNDLE_USER}" -g "${BUNDLE_USER}" /run/fntv
[ -d "${USERTOKDIR}" ] || install -d -m 0700 -o "${DESKTOP_USER}" -g "$(id -gn "${DESKTOP_USER}" 2>/dev/null || echo Users)" "${USERTOKDIR}"

# 这些目录是面板 unit 的 ReadWritePaths：路径不存在时 systemd 会拒绝启动面板，
# 首次安装时它们还没被安装流程创建，所以先建空目录再交属主。
for d in "${PKGETC}" "${PKGVAR}" /usr/local/share/fnos-tv \
         /usr/local/share/fnos-tv-voice; do
    install -d -m 0755 -o "${BUNDLE_USER}" -g "${BUNDLE_USER}" "${d}" 2>/dev/null
    [ -d "${d}" ] || continue
    chown -R "${BUNDLE_USER}:${BUNDLE_USER}" "${d}" 2>/dev/null
done
# /var/lib/fnos-tv 单独处理：面板要在这层写 plugins.json，所以它归包用户；
# 但 root 的日志子目录必须先建成 root 独占，否则下面 chown -R 会把它连同
# 日志文件一起交给面板（真机就是这个状态：privileged.log 属主是包用户），
# 面板随手换成链接，下一次 root 记日志就写到别处去了。
install -d -m 0755 -o "${BUNDLE_USER}" -g "${BUNDLE_USER}" /var/lib/fnos-tv 2>/dev/null
chown "${BUNDLE_USER}:${BUNDLE_USER}" /var/lib/fnos-tv 2>/dev/null
chmod 0755 /var/lib/fnos-tv 2>/dev/null
# 插件日志：插件以桌面用户身份写，面板以包用户读。
# install -d 对已存在目录不改属主，所以这里显式 chown/chmod：目录归桌面用户、
# 组给 AppUsers（包用户在这个组里）并放开组写，两边都能落盘/读取。
install -d -m 0775 /var/lib/fnos-tv/plugin-logs 2>/dev/null
if [ -d /var/lib/fnos-tv/plugin-logs ]; then
    chown "${DESKTOP_USER}:AppUsers" /var/lib/fnos-tv/plugin-logs 2>/dev/null
    chmod 0775 /var/lib/fnos-tv/plugin-logs 2>/dev/null
fi
# 特权 helper 日志：真实文件放 /var/lib/fnos-tv/logs（面板单元的 ReadWritePaths
# 内），/var/log 下只留软链给人看。原因见 app/privileged/fntv 顶部 LOG_PATH 注释：
# helper 继承面板的只读 /var，写 /var/log 会静默丢日志。
# logs/ 与日志文件都归 root：root 的写入路径不能建在面板能动的目录里。
LOG_DIR="/var/lib/fnos-tv/logs"
install -d -m 0755 -o root -g root "${LOG_DIR}" 2>/dev/null
chown root:root "${LOG_DIR}" 2>/dev/null
chmod 0755 "${LOG_DIR}" 2>/dev/null
if [ -f /var/lib/fnos-tv/privileged.log ] && [ ! -s "${LOG_DIR}/privileged.log" ]; then
    cat /var/lib/fnos-tv/privileged.log >> "${LOG_DIR}/privileged.log" 2>/dev/null || :
fi
[ -f "${LOG_DIR}/privileged.log" ] || : > "${LOG_DIR}/privileged.log"
chown root:root "${LOG_DIR}/privileged.log" 2>/dev/null
chmod 0644 "${LOG_DIR}/privileged.log" 2>/dev/null
rm -f /var/lib/fnos-tv/privileged.log 2>/dev/null || true
ln -sfn "${LOG_DIR}/privileged.log" /var/log/fntv-privileged.log 2>/dev/null
# 本机口令（架构第 6 项的唯一副本）：安装脚本以 root 建好，
# 属主给面板用户，属组给桌面用户读得到的组，0640。
# 以前只处理了旧路径 /var/lib/fnos-tv/local.token，shared/ 这份由面板（非 root）
# 自己创建——chown 0 静默失败，最后是 fnos-desktop:AppUsers 0640；而桌面用户
# 不在 AppUsers 组，桌面侧的本机调用（app-start / ai）全 401。
SHARED_DIR="/var/lib/fnos-tv/shared"
SHARED_TOKEN="${SHARED_DIR}/local.token"
# 目录可能已被更早一步（root 跑 panel.py apply）创建成 root:root：
# install -d 对已存在目录不改属主，必须显式 chown，否则面板后面写 tmp 时
# 只能继承错误属组，chgrp 又没权限 —— 口令最终还是桌面用户读不到。
install -d -m 0755 "${SHARED_DIR}" 2>/dev/null
chown -R "${BUNDLE_USER}:${DESKTOP_GROUP}" "${SHARED_DIR}" 2>/dev/null
chmod 0755 "${SHARED_DIR}" 2>/dev/null
if [ ! -s "${SHARED_TOKEN}" ]; then
    "${PYBIN}" -c 'import secrets; print(secrets.token_hex(24))' > "${SHARED_TOKEN}" 2>/dev/null || :
fi
if [ -s "${SHARED_TOKEN}" ]; then
    chown "${BUNDLE_USER}:${DESKTOP_GROUP}" "${SHARED_TOKEN}" 2>/dev/null
    chmod 0640 "${SHARED_TOKEN}" 2>/dev/null
    plog "本机口令已就绪：${BUNDLE_USER}:${DESKTOP_GROUP} 0640"
fi
# 语音配置从桌面用户家目录（0700，面板降权后读写都 EACCES）迁到 shared。
# 旧文件保留不动，只复制一份到新路径；已是合法 shared 配置时不覆盖。
if [ -n "${DESKTOP_HOME}" ]; then
    FNTV_DESKTOP_USER="${DESKTOP_USER}" \
    TRIM_APPDEST="${APPDEST}" TRIM_PKGETC="${PKGETC}" TRIM_PKGVAR="${PKGVAR}" \
        "${PYBIN}" "${PANEL}" voice-migrate-root >> "${LOG}" 2>&1 \
        || plog "旧语音配置迁移失败（不影响安装，保存一次语音配置即可重建）"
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
