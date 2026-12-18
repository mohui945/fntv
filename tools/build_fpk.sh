#!/bin/bash
# 构建 fnos-desktop 的 .fpk
#
# 为什么在 /tmp 里构建：/vol2 工作区所在的挂载会把新建文件/目录的权限记成 000/600，
# fnpack 会把这些权限原样打进 app.tgz，装到 fnOS 后应用用户（package）读不到文件。
# 因此先复制到正常权限的临时目录、统一 chmod，再 fnpack build，最后把 .fpk 拷回。
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
APPNAME=fnos-desktop
OUT="$ROOT/${APPNAME}.fpk"

echo "==> 校验：manifest / cmd / app/ui"
for f in manifest cmd/main cmd/install_callback cmd/upgrade_callback app/ui/config; do
    [ -f "$ROOT/$f" ] || { echo "缺少 $f"; exit 1; }
done
python3 - "$ROOT" <<'PY'
import json, sys, os
root = sys.argv[1]
for rel in ("config/resource", "app/ui/config"):
    with open(os.path.join(root, rel), encoding="utf-8") as fh:
        json.load(fh)
print("   JSON 合法")
PY
for f in cmd/main cmd/install_init cmd/install_callback cmd/upgrade_init \
         cmd/upgrade_callback cmd/uninstall_init cmd/uninstall_callback \
         cmd/config_init cmd/config_callback cmd/scrub_appcenter_pwd.sh cmd/gateway_fix.sh; do
    bash -n "$ROOT/$f" || { echo "语法错误: $f"; exit 1; }
done
"${PY:-python3}" "$ROOT/tools/bundle_debs_manifest.py" --check || { echo "离线 deb 清单校验失败"; exit 1; }
python3 -m py_compile "$ROOT/app/server/panel.py" \
    "$ROOT/app/server"/panel_*.py \
    "$ROOT/app/server/hw_driver.py" \
    "$ROOT/app/server/safe_paths.py" \
    "$ROOT/app/server/fnos-tv-launcher.py" \
    "$ROOT/app/server/voice_input.py" \
    "$ROOT/app/server/voice_asr_server.py" \
    "$ROOT/app/server/wake_word.py" \
    "$ROOT/app/server/tv_audio_sources.py" \
    "$ROOT/app/server/tv_audio_devices.py" \
    "$ROOT/app/server/voice_trigger.py" \
    "$ROOT/app/server/music_voice.py" \
    "$ROOT/app/server/fnos_tv_voice_intent.py" \
    "$ROOT/app/server/fnos_tv_voice_registry.py" \
    "$ROOT/app/server/voice_call.py" \
    "$ROOT/app/server/tv_voice_register.py" \
    "$ROOT/app/server/tv_display.py" \
    "$ROOT/app/server/fnos_tv_plugin.py" \
    "$ROOT/app/server/fnos_tv_plugin_host.py" \
    "$ROOT/app/server/fnos_tv_tile.py" \
    "$ROOT/app/server/fnos_tv_pet.py" \
    "$ROOT/app/server/pet_rig.py" \
    "$ROOT/app/server/fnos_tv_pet_rig.py" \
    "$ROOT/app/server/tv_home_grid.py" \
    "$ROOT/app/server/fntv_plugin.py" \
    "$ROOT/app/server/tv_plugin_register.py" \
    "$ROOT/app/server/guangya_proxy.py" \
    "$ROOT/app/server/album_client.py" \
    "$ROOT/app/www/files/server.py" \
    "$ROOT/app/server/live_native.py" \
    "$ROOT/app/server/vaapi_gpu.py" \
    "$ROOT/app/server/native_player.py" \
    "$ROOT/app/server/tv_volume.py" \
    "$ROOT/app/server/ai_bridge.py" \
    "$ROOT/app/server/local_auth.py" \
    "$ROOT/app/server/voice_ai.py" \
    "$ROOT/app/native/media-tv/main.py" \
    "$ROOT/app/native/media-tv/player/mpv.py" \
    "$ROOT/app/native/media-tv/core/vaapi_gpu.py" \
    "$ROOT/app/native/media-tv/ui/pages/player.py" \
    "$ROOT/app/native/music-tv/main.py" \
    "$ROOT/app/native/music-tv/webconfig.py" \
    "$ROOT/app/native/music-tv/player/mpv.py" \
    "$ROOT/app/native/music-tv/core/api.py" \
    "$ROOT/app/native/music-tv/ui/lrc.py" \
    "$ROOT/app/native/music-tv/ui/lyricview.py" \
    "$ROOT/app/native/music-tv/ui/pages/player.py" || exit 1
echo "   cmd/* 与 panel.py / 影视TV / 音乐TV 语法合法"

echo "==> 复制到临时构建目录并规范化权限"
BUILD=$(mktemp -d /tmp/${APPNAME}-build.XXXXXX)
cleanup() { rm -rf "$BUILD"; }
trap cleanup EXIT
mkdir -p "$BUILD/$APPNAME"
cp -a --no-preserve=mode "$ROOT/." "$BUILD/$APPNAME/"

# cmd/ 下的 shell 脚本跑在 fnOS 调包前后的阶段，那时契约包还没铺到
# /usr/local/bin，所以端口在这里（打包时）从契约包生成一份只有一行的 env。
"${PY:-python3}" - "$BUILD/$APPNAME" <<'PYGEN'
import os, sys
root = sys.argv[1]
sys.path.insert(0, os.path.join(root, "app", "lib"))
from fntv_contracts import ports
path = os.path.join(root, "cmd", "fntv-port.env")
with open(path, "w", encoding="utf-8") as fh:
    fh.write("# 由 tools/build_fpk.sh 从 app/lib/fntv_contracts/ports.py 生成，勿手改\n")
    fh.write("FNTV_PANEL_PORT=%d\n" % ports.PANEL)
assert os.path.isfile(path)
from fntv_contracts import deps as C_DEPS
purge_path = os.path.join(root, "cmd", "fntv-purge-pkgs.txt")
with open(purge_path, "w", encoding="utf-8") as fh:
    fh.write("# 由 tools/build_fpk.sh 从 app/lib/fntv_contracts/deps.py 的 PURGE_FALLBACK_PKGS 生成，勿手改\n")
    for pkg in C_DEPS.PURGE_FALLBACK_PKGS:
        fh.write(pkg + "\n")
assert os.path.isfile(purge_path)
PYGEN
# 别把上一次的产物也复制进去：fnos-desktop.fpk 有 400MB，复制它既拖慢构建，
# 又有被 fnpack 一起打进 app.tgz 的风险（那会让包体积翻倍）。
rm -rf "$BUILD/$APPNAME/.git" "$BUILD/$APPNAME/test" "$BUILD/$APPNAME/tests" \
       "$BUILD/$APPNAME/docs" "$BUILD/$APPNAME/${APPNAME}.fpk" \
       "$BUILD/$APPNAME/regression_shots" "$BUILD/$APPNAME"/__pycache__ \
       "$BUILD/$APPNAME"/app/server/__pycache__ "$BUILD/$APPNAME"/app/www/album/__pycache__
# Vosk 66MB 模型与 26MB libvosk.so 不再随包：安装完成后由面板后台下载到
# fnos-tv-voice（升级不重铺）。这里显式删，防止本地残留文件把包又撑大。
rm -rf "$BUILD/$APPNAME/app/server/voice-assets/vosk-model-small-cn-0.22" \
       "$BUILD/$APPNAME/app/server/voice-assets/voice-py/vosk"
find "$BUILD/$APPNAME" -type d -name __pycache__ -prune -exec rm -rf {} + 2>/dev/null || true

# 内置插件：仓库里只维护 plugins/examples/ 一份源码，打包时拷成 app/server/
# builtin-plugins/<id>.py 随包发下去。安装器（panel.ensure_builtin_plugins）按
# id 找这几个文件，装进注册表但默认不启用——用户点「启用」才上桌面。
mkdir -p "$BUILD/$APPNAME/app/server/builtin-plugins"
for pid in weather sysmon pet_douya; do
    src="$ROOT/plugins/examples/$pid.py"
    [ -f "$src" ] || { echo "缺少内置插件源码：$src"; exit 1; }
    cp -f "$src" "$BUILD/$APPNAME/app/server/builtin-plugins/$pid.py"
    chmod 644 "$BUILD/$APPNAME/app/server/builtin-plugins/$pid.py"
done
echo "   内置插件：weather / sysmon / pet_douya（默认关闭）"

# 发布前密钥扫描：默认配置里不允许出现任何非空凭据，也不允许把口令写进脚本。
python3 - "$BUILD/$APPNAME" <<'PY'
import json, os, re, sys
root = sys.argv[1]
bad = []
for dirpath, _dirs, files in os.walk(os.path.join(root, "app")):
    for name in files:
        if not name.endswith(".json"):
            continue
        path = os.path.join(dirpath, name)
        try:
            data = json.load(open(path, encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        for key in ("password", "passwd", "token", "secret", "api_key"):
            val = data.get(key)
            if isinstance(val, str) and val.strip():
                bad.append("%s: %s 非空" % (os.path.relpath(path, root), key))
for dirpath, _dirs, files in os.walk(os.path.join(root, "app")):
    for name in files:
        if not name.endswith((".py", ".sh", ".js")):
            continue
        path = os.path.join(dirpath, name)
        try:
            text = open(path, encoding="utf-8", errors="ignore").read()
        except OSError:
            continue
        if re.search(r'SUDO\s*=\s*"echo\s+.*sudo\s+-S', text):
            bad.append("%s: 脚本内硬编码 sudo 口令" % os.path.relpath(path, root))
if bad:
    print("  发现疑似凭据：")
    for item in bad:
        print("   -", item)
    sys.exit(1)
print("   未发现明文凭据")
PY

find "$BUILD/$APPNAME" -type d -exec chmod 755 {} +
find "$BUILD/$APPNAME" -type f -exec chmod 644 {} +
for _f in "$BUILD/$APPNAME"/cmd/*; do
    [ -f "$_f" ] || continue
    case "$_f" in
        *.txt|*.env) chmod 644 "$_f" ;;
        *) chmod 755 "$_f" ;;
    esac
done

echo "==> fnpack build"
# 开发证书没配就别硬失败：fnpack 1.3.3 起没有证书会直接 "Developer certificate
# is not configured" 退出，以前这行把错误吞进 /dev/null，表现为「打完包找不到
# 输出文件」。这里显式判断：有证书正常签名，没有就 --nosign 出包并说清楚
# 这是本地验证包，不要拿去发布。
# fnpack cert status 的就绪文案随版本变过（旧版 "is configured"，1.3.3 "is ready"），
# 两个都认，避免再因为文案改动误走 --nosign 分支。
if fnpack cert status 2>/dev/null | grep -qE "is (configured|ready)"; then
    ( cd "$BUILD/$APPNAME" && fnpack build >/dev/null )
else
    echo "   ! 未配置开发证书，按 --nosign 出包（仅限本机安装验证，不要发布）"
    ( cd "$BUILD/$APPNAME" && fnpack build --nosign )
fi
cp -f "$BUILD/$APPNAME/${APPNAME}.fpk" "$OUT"
chmod 644 "$OUT"
echo "==> 完成: $OUT ($(du -h "$OUT" | cut -f1))"
tar tzf "$OUT" >/dev/null && echo "   产物是合法 tar.gz"
python3 - "$OUT" "$ROOT" <<'PY'
import os, sys, tarfile, io, json
fpk, root = sys.argv[1], sys.argv[2]
ver = ""
for line in open(root + "/manifest", encoding="utf-8"):
    if line.startswith("version"):
        ver = line.split("=", 1)[1].strip()
with tarfile.open(fpk, "r:gz") as tf:
    names = tf.getnames()
    assert "manifest" in names and "app.tgz" in names, names[:6]
    with tarfile.open(fileobj=io.BytesIO(tf.extractfile("app.tgz").read())) as app:
        inner = app.getnames()
        # 语音模型与 libvosk.so 只能安装后下载：误打进包会让 fpk 多 94MB。
        for bad in ("server/voice-assets/vosk-model-small-cn-0.22/am/final.mdl",
                    "server/voice-assets/voice-py/vosk/libvosk.so"):
            assert bad not in inner, "app.tgz 不应随包: " + bad
        for rel in ("native/media-tv/config.default.json",
                    "native/music-tv/config.default.json"):
            if rel in inner:
                body = app.extractfile(rel).read().decode("utf-8")
                data = json.loads(body)
                leaked = [k for k in ("password", "token", "username", "server")
                          if str(data.get(k) or "").strip()]
                assert not leaked, "config.default.json 仍含凭据/地址: %s" % leaked
    # app.tgz 里是 app/ 目录的内容（server/ ui/ www/ config/ 直接在顶层）
    # 磁贴入口与图标：desktop_uidir=ui 指向 app/ui，平台安装时会读 ui/config
    # 里的 "icon": "images/icon_{0}.png" 生成 /var/apps/<app>/ICON.PNG(64)
    # 和 ICON_256.PNG(256)，并把 ui/config 原样带过去。这几样漏了不会报错，
    # 只会表现为「桌面磁贴图标空白」或「点了没反应」，所以放进必检清单。
    for need in ("ui/config", "ui/images/icon_64.png",
                 "ui/images/icon_256.png"):
        assert need in inner, "app.tgz 缺少 " + need
    for need in ("server/panel.py", "server/panel_routes.py",
                 "server/panel_routes_system.py", "server/panel_routes_media.py",
                 "server/panel_routes_ai.py", "server/panel_routes_tv.py",
                 "server/panel_install.py", "server/panel_audio.py",
                 "server/panel_display.py", "server/panel_voice.py",
                 "server/panel_static.py", "server/hw_driver.py",
                 "server/fnos-tv-launcher.py",
                 "server/tv_inject.js", "server/tv_native.js",
                 "server/native_player.py",
                 # 音量唯一实现：漏了不会报错，只会表现为「音量键又失灵」，
                 # 而那正是这次要根治的东西 —— 所以必须进必检清单。
                 "server/tv_volume.py",
                 "server/guangya_proxy.py", "server/fnos_login.py",
                 # 会话模块只有 server 下一份（www/album 的副本已删）
                 "server/album_client.py", "server/cdp_cookies.py",
                 "www/album/server.py",
                 # 公共契约包：缺了所有进程启动就 SystemExit
                 "lib/fntv_contracts/__init__.py", "lib/fntv_contracts/ports.py",
                 "lib/fntv_contracts/paths.py", "lib/fntv_contracts/api.py",
                 "lib/fntv_contracts/apps.py", "lib/fntv_contracts/boot.py",
                 "lib/fntv_contracts/deps.py", "server/panel_deps.py",
                 "www/album/static/js/app.js",
                 "www/files/server.py",
                 "www/files/static/index.html",
                 "www/files/static/js/app.js",
                 # 影视TV 原生客户端：漏打进去的话装完磁贴点了没反应，
                 # 而且只在真机上才看得出来，所以放进必检清单。
                 "native/media-tv/main.py",
                 "native/media-tv/core/api.py",
                 "native/media-tv/player/mpv.py",
                 "native/media-tv/ui/pages/player.py",
                 # 音乐TV 原生客户端（随包，不再单独发包）
                 "native/music-tv/main.py",
                 "native/music-tv/webconfig.py",
                 "native/music-tv/core/api.py",
                 "native/music-tv/ui/lrc.py",
                 "native/music-tv/ui/lyricview.py",
                 "native/music-tv/ui/pages/player.py",
                 # 特权分离：helper 与单元模板必须随包进去，漏了装完面板
                 # 只会退化成「以旧方式运行」，不会报错，所以放进必检清单。
                 "privileged/fntv",
                 "server/panel_ops.py",
                 "packaging/fnos-desktop-panel.service",
                 "packaging/fnos-tv-monitor.service",
                 "packaging/fnos-tv-monitor.timer",
                 "packaging/fntv-install.service",
                 "packaging/fntv-hw@.service",
                 "packaging/fntv-desktop@.service",
                 "packaging/fntv-autostart@.service",
                 "packaging/fntv-desktop-apply.service",
                # 网关路由重注册的固定单元：helper rekick 动词直接 start 它，
                # 漏了这个动词会静默失败（2.7.94 起不再 systemd-run 拼 shell 串）。
                "packaging/fntv-gwfix.service",
                 # 特权 helper 已是独立 root 守护（fntv-privd），不再走 sudoers；
                 # 少了单元文件装出来就只剩一个 CLI，运维才发现，故必检。
                 "packaging/fntv-privd.service",
                 "packaging/fntv-session.target",
                 "packaging/fntv-side@.service",
                 "packaging/fntv-voice@.service",
                 "packaging/fntv-remote.service",
                 "server/fnos_tv_svc.py",
                 "lib/fntv_contracts/ports.py",
                 "lib/fntv_contracts/api.py",
                 "lib/fntv_contracts/apps.py",
                 "lib/fntv_contracts/state.py",
                 "lib/fntv_contracts/nav.py"):
        assert need in inner, "app.tgz 缺少 " + need
        # P2：随包第三方声明、许可证全文与随包契约必须一致
        assert "server/voice-assets/THIRD_PARTY_NOTICES.md" in inner, "缺少第三方声明"
        sys.path.insert(0, os.path.join(root, "app", "lib"))
        from fntv_contracts import deps as C_DEPS
        for comp in C_DEPS.THIRD_PARTY:
            for rel in comp["license_files"]:
                assert rel in inner, "app.tgz 缺少许可证 " + rel
    assert "cmd/fntv-purge-pkgs.txt" in names, "fpk 缺少卸载兜底包清单"
    assert "cmd/ops_snapshot.py" in names, "fpk 缺少回滚快照脚本"
    assert "cmd/rollback_restore.py" in names, "fpk 缺少回滚恢复脚本"
print("   版本:", ver)
print("   app.tgz 关键文件齐全（panel / launcher / inject / native / guangya_proxy）")
PY
