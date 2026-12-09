#!/bin/bash
# 把仓库里的 TV 启动器推到真机并重启（只换文件，不碰看门狗）。
#
# 用法：
#     bash tools/tv_deploy.sh            # 部署 + 等新进程起来
#     bash tools/tv_deploy.sh --dry-run  # 只上传并列 diff，不落地
#
# ## 为什么需要这个脚本
#
# 目标机的应用目录属 root、`/usr/local/bin` 也不可写，`tvuser` 的 sudo 要密码。
# 每轮都手敲 scp + 密码很容易敲错，而且密码会进 shell 历史和 `ps`（如果直接写在
# 命令行里）。这里统一处理：密码从**文件**读（经 stdin 喂给 sudo -S），命令行
# 和进程表里都看不到它。
#
# ## 密码放哪
#
# 默认读 `$FNOS_TV_SUDO_PW_FILE`，没设就用 `/root/.config/fnos-tv/deploy.pw`。
# 这个文件必须是 0600，且**不要放进仓库**（.gitignore 已排除同名模式）。
# 删掉它就等于撤销这台机器上的免交互部署能力。
#
# ## SSH 不用管
#
# 到 tvuser@<host> 已经是公钥认证（/root/.ssh/id_ed25519），BatchMode 免交互。
set -euo pipefail

HOST=${FNOS_TV_HOST:-192.168.1.20}
USER_=${FNOS_TV_USER:-tvuser}
PW_FILE=${FNOS_TV_SUDO_PW_FILE:-/root/.config/fnos-tv/deploy.pw}
STAGE=/tmp/tvdeploy
REPO=$(cd "$(dirname "$0")/.." && pwd)
DRY=0
[ "${1:-}" = "--dry-run" ] && DRY=1

# 注入用的 4 个 JS 必须一起带上：启动器是**按自己所在目录**读它们的
# （_read_tv_asset），漏装就会静默沿用运行位上的旧文件 —— 改了像没改。
FILES=(fnos-tv-launcher.py tv_inject.js tv_native.js tv_player_remote.js
       tv_login_helper.js panel.py live_native.py guangya_proxy.py)

if [ ! -f "$PW_FILE" ]; then
    echo "找不到 sudo 密码文件：$PW_FILE" >&2
    echo "写入方法：install -d -m 700 \$(dirname $PW_FILE); printf %s '<密码>' > $PW_FILE; chmod 600 $PW_FILE" >&2
    exit 1
fi
if [ "$(stat -c %a "$PW_FILE")" != "600" ]; then
    echo "密码文件权限必须是 600（当前 $(stat -c %a "$PW_FILE")）" >&2
    exit 1
fi

echo "== 上传到 $USER_@$HOST:$STAGE"
# 先放开 owner 写权限再删：tar 从本仓库带过去的是 555 目录（源码挂载的权限），
# 555 的目录连自己都删不掉里面的文件，第二次部署会整片 Permission denied。
ssh -o BatchMode=yes "$USER_@$HOST" "chmod -R u+rwX $STAGE 2>/dev/null; rm -rf $STAGE; mkdir -p $STAGE"
for f in "${FILES[@]}"; do
    scp -q "$REPO/app/server/$f" "$USER_@$HOST:$STAGE/$f"
done
scp -q "$REPO/tools/tv_deploy_apply.sh" "$USER_@$HOST:$STAGE/apply.sh"
# 影视TV 源码树（app/native/media-tv）也一起推。用 tar 过管道而不是 rsync/scp -r：
# 这个工作区挂载会把新建文件的权限记成 000/600，直接 scp 过去连自己都读不了；
# tar 落地后统一 chmod，服务端才能读到。
echo "== 上传 app/native/media-tv"
ssh -o BatchMode=yes "$USER_@$HOST" "chmod -R u+rwX $STAGE/native 2>/dev/null; rm -rf $STAGE/native; mkdir -p $STAGE/native"
tar -C "$REPO/app/native" --exclude=__pycache__ --exclude='*.pyc' -cf - media-tv \
    | ssh -o BatchMode=yes "$USER_@$HOST" "tar -C $STAGE/native -xf - && chmod -R u+rwX,go+rX $STAGE/native"
# scp 会沿用源文件权限：源文件一旦是 000/600（这个仓库以前就有这种），传过去
# 连自己都读不了（`md5sum < 文件` 直接 Permission denied）。落地前统一放开读。
ssh -o BatchMode=yes "$USER_@$HOST" "chmod 644 $STAGE/apply.sh $STAGE/fnos-tv-launcher.py $STAGE/tv_inject.js $STAGE/tv_native.js $STAGE/tv_player_remote.js $STAGE/tv_login_helper.js $STAGE/panel.py $STAGE/live_native.py $STAGE/guangya_proxy.py"
# 密码单独传，随用随删；%s 不加换行，避免 sudo 把换行算进口令
scp -q "$PW_FILE" "$USER_@$HOST:$STAGE/pw"
ssh -o BatchMode=yes "$USER_@$HOST" "chmod 600 $STAGE/pw"

if [ "$DRY" = "1" ]; then
    echo "== dry-run：对比运行位与仓库"
    ssh -o BatchMode=yes "$USER_@$HOST" "
        for f in ${FILES[*]}; do
            case \$f in
              fnos-tv-launcher.py) dst=/usr/local/bin/fnos-tv-launcher ;;
              panel.py) dst=/usr/local/apps/@appcenter/fnos-desktop/server/panel.py ;;
              live_native.py) dst=/usr/local/bin/fnos-tv-live-native.py ;;
              guangya_proxy.py) dst=/usr/local/bin/fnos-tv-guangya/server.py ;;
              *) dst=/usr/local/bin/\$f ;;
            esac
            a=\$(md5sum < $STAGE/\$f | cut -d' ' -f1)
            b=\$(md5sum < \$dst 2>/dev/null | cut -d' ' -f1 || echo MISSING)
            printf '%-22s 运行位=%s 仓库=%s %s\n' \"\$f\" \"\$b\" \"\$a\" \
                \"\$([ \"\$a\" = \"\$b\" ] && echo 相同 || echo 需更新)\"
        done"
    ssh -o BatchMode=yes "$USER_@$HOST" "rm -f $STAGE/pw"
    exit 0
fi

# 记下换文件之前的 pid：重启完必须换成别的 pid 才算真的换上了代码。
# 只看「有个 pid 在」是不够的 —— 旧进程没被收掉时它也满足，等于自欺欺人
# （apply.sh 里已经 TERM→KILL 兜底，这里再加一道部署侧的确认）。
OLD_PID=$(ssh -o BatchMode=yes "$USER_@$HOST" \
    "pgrep -f '^python3 /usr/local/bin/fnos-tv-launcher' | head -1" || true)
echo "== 旧启动器 pid=${OLD_PID:-无}"

echo "== 安装 + 重启（sudo，密码经 stdin，不进命令行）"
# -p ""：把 sudo 的提示符关掉。它写在 stderr 且**不带换行**，会和脚本第一行输出
# 粘成 "[sudo] password for x: 已停旧启动器：123"，任何按行过滤（grep -v '^\[sudo\]'）
# 都会把那一行整个丢掉，配合 pipefail 直接误判成「部署失败」（实际已经装好了）。
ssh -o BatchMode=yes "$USER_@$HOST" "cat $STAGE/pw | sudo -S -p '' bash $STAGE/apply.sh" \
    || { echo "部署失败" >&2; ssh -o BatchMode=yes "$USER_@$HOST" "rm -f $STAGE/pw"; exit 1; }
ssh -o BatchMode=yes "$USER_@$HOST" "rm -f $STAGE/pw"

echo "== 等看门狗把新进程拉起来（判据是 pid 必须换掉）"
PID=""
for i in $(seq 1 30); do
    sleep 1
    PID=$(ssh -o BatchMode=yes "$USER_@$HOST" "pgrep -f '^python3 /usr/local/bin/fnos-tv-launcher' | head -1" || true)
    if [ -n "$PID" ] && [ "$PID" != "${OLD_PID:-}" ]; then
        echo "启动器已起来：pid=$PID（旧 ${OLD_PID:-无}，${i}s）"
        break
    fi
done
[ -z "${PID:-}" ] && { echo "30 秒内没等到启动器，去看 ~/.xsession-errors" >&2; exit 1; }
if [ "$PID" = "${OLD_PID:-}" ]; then
    echo "启动器 pid 还是 $PID：旧进程没被换掉，屏幕上跑的仍是旧代码（部署无效）" >&2
    exit 1
fi
# 进程启动时间也要晚于运行位文件的 mtime，才算「跑的是刚装进去的那份」
ssh -o BatchMode=yes "$USER_@$HOST" "
    S=\$(ps -o lstart= -p $PID)
    F=\$(stat -c %y /usr/local/bin/fnos-tv-launcher)
    echo \"  进程启动：\$S\"
    echo \"  文件时间：\$F\"
    [ \"\$(date -d \"\$S\" +%s)\" -ge \"\$(date -d \"\$F\" +%s)\" ] \
        && echo '  OK  进程比文件新' \
        || { echo '  进程比文件旧：装上去的文件没被加载' >&2; exit 1; }" \
    || exit 1

echo "== 运行位校验"
ssh -o BatchMode=yes "$USER_@$HOST" "
    for f in fnos-tv-launcher.py tv_inject.js tv_native.js tv_player_remote.js tv_login_helper.js panel.py live_native.py guangya_proxy.py; do
        a=\$(md5sum < $STAGE/\$f | cut -d' ' -f1)
        case \$f in
          fnos-tv-launcher.py) dst=/usr/local/bin/fnos-tv-launcher ;;
          panel.py) dst=/usr/local/apps/@appcenter/fnos-desktop/server/panel.py ;;
          live_native.py) dst=/usr/local/bin/fnos-tv-live-native.py ;;
          guangya_proxy.py) dst=/usr/local/bin/fnos-tv-guangya/server.py ;;
          *) dst=/usr/local/bin/\$f ;;
        esac
        b=\$(md5sum < \$dst | cut -d' ' -f1)
        [ \"\$a\" = \"\$b\" ] && echo \"  OK  \$dst\" || echo \"  差异 \$dst\" ;
    done
    grep -c 'host === \"127.0.0.1:8765\"' /usr/local/bin/tv_inject.js | sed 's/^/  端口判定：/'
    grep -c '_field_nav_js' /usr/local/bin/fnos-tv-launcher | sed 's/^/  字段导航：/'"

# 相册/云盘是「两份副本」结构：运行位（LOCAL_BACKENDS 按需拉起）和包目录各一份。
# 部署方式是 rmtree + 整树 copytree，一旦某次只成功了一半，两份就会静默分叉——
# 症状是「面板里改了相册，电视上打开还是老样子」，且没有任何报错。
# 这里只读比对，不修；发现差异要人工决定以哪份为准。
echo "== 相册双副本一致性（只读）"
ssh -o BatchMode=yes "$USER_@$HOST" '
    A=/usr/local/bin/fnos-tv-album
    B=/var/apps/fnos-desktop/target/www/album
    if [ ! -d "$A" ] || [ ! -d "$B" ]; then
        echo "  跳过（目录不全）：A=$([ -d "$A" ] && echo 有 || echo 无) B=$([ -d "$B" ] && echo 有 || echo 无)"
        exit 0
    fi
    n=0; d=0
    cd "$A" || exit 0
    for f in $(find . -path ./__pycache__ -prune -o -type f -print); do
        n=$((n + 1))
        if ! cmp -s "$A/$f" "$B/$f"; then
            d=$((d + 1)); echo "  差异 $f"
        fi
    done
    echo "  比对 $n 个文件，差异 $d 个"
    [ "$d" -eq 0 ] || echo "  ↑ 两份已分叉，需人工确认以哪份为准"'
