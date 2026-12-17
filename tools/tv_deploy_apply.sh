#!/bin/bash
# 在目标机上以 root 执行：把 /tmp/tvdeploy 里的启动器相关文件装到运行位，然后
# 只杀启动器进程 —— 由会话看门狗（fnos-tv-session 里的 restart 循环）自己把新
# 版本拉起来。
#
# 为什么不照着 deploy_tv.sh 那样「杀看门狗 + 自己 runuser 起一个」：那样会把
# 看门狗一起打死，之后崩了没人兜底（真机上表现为整屏黑、遥控器无反应）。这里
# 只换文件 + 重启进程，看门狗保持存活，异常时仍能自愈。
set -e
SRC=/tmp/tvdeploy
APP=/usr/local/apps/@appcenter/fnos-desktop/server
BIN=/usr/local/bin

if [ "$(id -u)" != "0" ]; then
    echo "必须 root 运行" >&2
    exit 1
fi

# 先验语法再落地：装一个有语法错误的启动器 = 电视整屏黑，且看门狗会无限重启它
for f in fnos-tv-launcher.py; do
    python3 -c "import ast,sys;ast.parse(open('$SRC/$f',encoding='utf-8').read())" \
        || { echo "语法检查失败：$f（未安装，运行位保持原样）" >&2; exit 1; }
done

install -m 755 "$SRC/fnos-tv-launcher.py" "$BIN/fnos-tv-launcher"
install -m 644 "$SRC/fnos-tv-launcher.py" "$APP/fnos-tv-launcher.py"

# 注入用的 JS：启动器用 _read_tv_asset() 从**自己所在目录**读，所以运行位
# （/usr/local/bin）和包目录（server/）各要一份。以前只装了 tv_inject.js，
# 另外三个（tv_native / tv_player_remote / tv_login_helper）漏装 —— 改了
# 播放器遥控层却毫无变化，排查时会误以为「代码没生效」。
for f in tv_inject.js tv_native.js tv_player_remote.js tv_login_helper.js; do
    if [ -f "$SRC/$f" ]; then
        install -m 644 "$SRC/$f" "$BIN/$f"
        install -m 644 "$SRC/$f" "$APP/$f"
    else
        echo "警告：$SRC/$f 不存在，运行位保持旧文件" >&2
    fi
done

# panel.py 也同步一份：它决定「装/升级时把什么落到 /usr/local/bin」，
# 只改启动器不改它，以后一次升级就会把这里的改动覆盖回去。
if [ -f "$SRC/panel.py" ]; then
    python3 -c "import ast;ast.parse(open('$SRC/panel.py',encoding='utf-8').read())" \
        || { echo "语法检查失败：panel.py（未安装）" >&2; exit 1; }
    install -m 644 "$SRC/panel.py" "$APP/panel.py"
fi

# 光鸭云盘反代：源码落包目录，再拷到 /usr/local/bin/fnos-tv-guangya/server.py
# （启动器 8767 那条按需后端就是这个文件）。它以前不在部署链里，改了代码跑完
# 部署其实还是旧进程旧代码 —— 排查时会误以为「改了没用」。
if [ -f "$SRC/guangya_proxy.py" ]; then
    python3 -c "import ast;ast.parse(open('$SRC/guangya_proxy.py',encoding='utf-8').read())" \
        || { echo "语法检查失败：guangya_proxy.py（未安装）" >&2; exit 1; }
    install -m 644 "$SRC/guangya_proxy.py" "$APP/guangya_proxy.py"
    install -d -m 755 /usr/local/bin/fnos-tv-guangya
    install -m 644 "$SRC/guangya_proxy.py" /usr/local/bin/fnos-tv-guangya/server.py
    # 旧进程还跑着旧代码：停掉，让启动器按需重新拉起（首页闲置回收也会停它，
    # 这里只是不等那 5 分钟）。
    pkill -f 'fnos-tv-guangya/serve[r].py' 2>/dev/null || true
    echo "光鸭反代：$(md5sum < /usr/local/bin/fnos-tv-guangya/server.py)"
fi

# 直播（原生窗口版）：和影视TV 同一套路 —— 先落包目录，再调 panel 自己的
# ensure_live_native() 拷到 /usr/local/bin/fnos-tv-live-native.py。
# 少这一步的话，改了 live_native.py 部署完屏幕上还是老行为（而且没有任何报错，
# 因为桌面起的是 /usr/local/bin 里那份旧副本）。
if [ -f "$SRC/live_native.py" ]; then
    python3 -c "import ast;ast.parse(open('$SRC/live_native.py',encoding='utf-8').read())" \
        || { echo "语法检查失败：live_native.py（未安装）" >&2; exit 1; }
    install -m 644 "$SRC/live_native.py" "$APP/live_native.py"
    python3 -c "import sys; sys.path.insert(0, '$APP'); import panel; panel.ensure_live_native()"
    echo "直播原生：$(test -f /usr/local/bin/fnos-tv-live-native.py && echo OK || echo 缺失)"
fi

# 影视TV（原生点播客户端）：源码树先落到包目录（和 fpk 装出来的结构一致），
# 再调 panel 自己的 ensure_media_tv() 整份拷到 /usr/local/bin/fnos-tv-media
# 并生成入口壳 —— 开发部署走的就是安装时那段逻辑，不会两套实现分叉。
PKGROOT=$(dirname "$APP")
if [ -d "$SRC/native/media-tv" ]; then
    rm -rf "$PKGROOT/native/media-tv"
    mkdir -p "$PKGROOT/native"
    cp -r "$SRC/native/media-tv" "$PKGROOT/native/media-tv"
    find "$PKGROOT/native/media-tv" -name __pycache__ -type d -prune -exec rm -rf {} + 2>/dev/null || true
    find "$PKGROOT/native/media-tv" -type d -exec chmod 755 {} +
    find "$PKGROOT/native/media-tv" -type f -exec chmod 644 {} +
    python3 -c "import sys; sys.path.insert(0, '$APP'); import panel; panel.ensure_media_tv()"
    echo "影视TV：$(test -f /usr/local/bin/fnos-tv-media/main.py && echo OK || echo 缺失)"
    echo "影视TV 入口：$(test -x /usr/local/bin/fnos-tv-media-run && echo OK || echo 缺失)"
else
    echo "影视TV 源码未上传（$SRC/native/media-tv 不在），跳过" >&2
fi

# 音乐TV（原生客户端）：源码树先落到包目录（和 fpk 装出来的结构一致），
# 再调 panel 自己的 ensure_music_tv() 整份拷到 /usr/local/bin/fnos-tv-music
# 并生成入口壳 + 迁移磁贴 cmd —— 开发部署走的就是安装时那段逻辑，不会两套
# 实现分叉。并入本包后不再单独发 fn-music-tv 的 fpk。
if [ -d "$SRC/native/music-tv" ]; then
    PKGROOT=$(dirname "$APP")
    rm -rf "$PKGROOT/native/music-tv"
    mkdir -p "$PKGROOT/native"
    cp -r "$SRC/native/music-tv" "$PKGROOT/native/music-tv"
    find "$PKGROOT/native/music-tv" -name __pycache__ -type d -prune -exec rm -rf {} + 2>/dev/null || true
    find "$PKGROOT/native/music-tv" -type d -exec chmod 755 {} +
    find "$PKGROOT/native/music-tv" -type f -exec chmod 644 {} +
    python3 -c "import sys; sys.path.insert(0, '$APP'); import panel; panel.ensure_music_tv(); panel.migrate_music_tv_cmd()"
    echo "音乐TV：$(test -f /usr/local/bin/fnos-tv-music/main.py && echo OK || echo 缺失)"
    echo "音乐TV 入口：$(test -x /usr/local/bin/fn-music-tv-run && echo OK || echo 缺失)"
else
    echo "音乐TV 源码未上传（$SRC/native/music-tv 不在），跳过" >&2
fi

# 只收 launcher，留着看门狗。注意不能用 pkill -f fnos-tv-launcher 了事：
# 那会连看门狗（命令行里含 fnos-tv-launcher）一起打中。
#
# 「发了 kill」不等于「进程死了」。启动器的 SIGTERM 处理挂在 Qt 事件循环里，
# Qt 阻塞在自己的 poll 上时 Python 的信号 handler 根本不跑 —— 真机上实测
# kill TERM 之后进程还在，脚本却已经打印「已停旧启动器」，部署完屏幕上跑的
# 还是旧代码（而且看门狗看到进程健在，也不会重启）。所以这里：
#   TERM -> 等 3 秒 -> 若还在就 KILL -> 再等；以 kill -0 / pgrep 失败为准，
#   最后仍活着就直接失败退出，不装死。
STOP_PAT='^python3 /usr/local/bin/fnos-tv-launcher'
still_running() { pgrep -f "$STOP_PAT" >/dev/null 2>&1; }
OLD=$(pgrep -f "$STOP_PAT" || true)
if [ -n "$OLD" ]; then
    echo "旧启动器 pid=$(echo $OLD)（发 SIGTERM）"
    kill $OLD 2>/dev/null || true
    TERM_WORKED=0
    for _ in $(seq 1 30); do
        still_running || { TERM_WORKED=1; break; }
        sleep 0.1
    done
    if still_running; then
        echo "SIGTERM 3 秒没退出（Qt 循环里 Python 信号 handler 不跑），改 SIGKILL" >&2
        kill -9 $OLD 2>/dev/null || true
        for _ in $(seq 1 30); do
            still_running || break
            sleep 0.1
        done
    fi
    if still_running; then
        echo "旧启动器杀不掉（pid=$(pgrep -f "$STOP_PAT" | tr '\n' ' ')还在），部署中止：" \
             "屏幕上跑的还是旧代码" >&2
        exit 1
    fi
    if [ "$TERM_WORKED" = "1" ]; then
        echo "旧启动器已退出：pid=$(echo $OLD)（SIGTERM 生效）"
    else
        echo "旧启动器已退出：pid=$(echo $OLD)（SIGTERM 无效，SIGKILL 收掉）"
    fi
else
    echo "旧启动器：无（无需停）"
fi
