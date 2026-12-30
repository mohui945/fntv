#!/bin/bash
# 构建 fnos-desktop 的 .fpk
#
# 为什么在 /tmp 里构建：/vol2 工作区所在的挂载会把新建文件/目录的权限记成 000/600，
# fnpack 会把这些权限原样打进 app.tgz，装到 fnOS 后应用用户（package）读不到文件。
# 因此先复制到正常权限的临时目录、统一 chmod，再 fnpack build，最后把 .fpk 拷回。
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
APPNAME=fnos-desktop
OUT="${FNTV_BUILD_OUTPUT:-$ROOT/${APPNAME}.fpk}"
PY="${PY:-python3}"

# 可复现构建时间基准：优先显式 SOURCE_DATE_EPOCH，否则取 git HEAD 提交时间；
# 非 git 的稀疏树退化为 0（epoch），保证同一输入仍是确定的。
if [ -z "${SOURCE_DATE_EPOCH:-}" ]; then
    SOURCE_DATE_EPOCH=$(git -C "$ROOT" log -1 --format=%ct 2>/dev/null || true)
    [ -n "$SOURCE_DATE_EPOCH" ] || SOURCE_DATE_EPOCH=0
fi
case "$SOURCE_DATE_EPOCH" in
    ''|*[!0-9]*) echo "SOURCE_DATE_EPOCH 非法：$SOURCE_DATE_EPOCH" >&2; exit 1 ;;
esac
export SOURCE_DATE_EPOCH
echo "==> 可复现构建时间基准 SOURCE_DATE_EPOCH=$SOURCE_DATE_EPOCH"

echo "==> 校验：manifest / cmd / app/ui / 依赖锁"
for f in manifest cmd/main cmd/install_callback cmd/upgrade_callback app/ui/config; do
    [ -f "$ROOT/$f" ] || { echo "缺少 $f"; exit 1; }
done
"$PY" "$ROOT/tools/deps_lock.py" verify --tools || { echo "依赖锁或构建工具版本校验失败"; exit 1; }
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
         cmd/config_init cmd/config_callback; do
    bash -n "$ROOT/$f" || { echo "语法错误: $f"; exit 1; }
done
python3 -m py_compile "$ROOT/app/server/panel.py" \
    "$ROOT/app/server"/panel_*.py \
    "$ROOT/app/server/hw_driver.py" \
    "$ROOT/app/server/safe_paths.py" \
    "$ROOT/app/server/fnos-tv-launcher.py" \
    "$ROOT/app/server/fnos_tv_launcher_processes.py" \
    "$ROOT/app/server/fnos_tv_launcher_display.py" \
    "$ROOT/app/server/fnos_tv_launcher_audio.py" \
    "$ROOT/app/server/fnos_tv_launcher_input.py" \
    "$ROOT/app/server/fnos_tv_launcher_apps.py" \
    "$ROOT/app/server/voice_input.py" \
    "$ROOT/app/server/voice_asr_server.py" \
    "$ROOT/app/server/wake_word.py" \
    "$ROOT/app/server/tv_audio_sources.py" \
    "$ROOT/app/server/tv_audio_devices.py" \
    "$ROOT/app/server/voice_trigger.py" \
    "$ROOT/app/server/music_voice.py" \
    "$ROOT/app/server/fnos_tv_voice_intent.py" \
    "$ROOT/app/server/fnos_tv_uninstall.py" \
    "$ROOT/app/server/fnos_tv_diag.py" \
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
    "$ROOT/app/server/fnos_files_api.py" \
    "$ROOT/app/www/files/server.py" \
    "$ROOT/app/server/live_native.py" \
    "$ROOT/app/server/vaapi_gpu.py" \
    "$ROOT/app/server/tv_volume.py" \
    "$ROOT/app/server/tv_volume_osd.py" \
    "$ROOT/app/server/tv_pointer_click.py" \
    "$ROOT/app/server/ai_bridge.py" \
    "$ROOT/app/server/local_auth.py" \
    "$ROOT/app/server/voice_ai.py" \
    "$ROOT/app/native/media-tv/main.py" \
    "$ROOT/app/native/media-tv/core/session.py" \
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
from fntv_contracts import legacy_apt as C_LEGACY
purge_path = os.path.join(root, "cmd", "fntv-purge-pkgs.txt")
with open(purge_path, "w", encoding="utf-8") as fh:
    fh.write("# 由 tools/build_fpk.sh 从 app/lib/fntv_contracts/legacy_apt.py 的 PURGE_FALLBACK_PKGS 生成，勿手改\n")
    for pkg in C_LEGACY.PURGE_FALLBACK_PKGS:
        fh.write(pkg + "\n")
assert os.path.isfile(purge_path)
PYGEN
# 别把上一次的产物也复制进去：fnos-desktop.fpk 有 400MB，复制它既拖慢构建，
# 又有被 fnpack 一起打进 app.tgz 的风险（那会让包体积翻倍）。
rm -rf "$BUILD/$APPNAME/.git" "$BUILD/$APPNAME/test" "$BUILD/$APPNAME/tests" \
       "$BUILD/$APPNAME/docs" "$BUILD/$APPNAME/release-artifacts" \
       "$BUILD/$APPNAME/release-archive" "$BUILD/$APPNAME/${APPNAME}.fpk" \
       "$BUILD/$APPNAME/regression_shots" "$BUILD/$APPNAME"/__pycache__ \
       "$BUILD/$APPNAME"/app/server/__pycache__ "$BUILD/$APPNAME"/app/www/album/__pycache__
rm -f "$BUILD/$APPNAME"/*.fpk "$BUILD/$APPNAME"/*.fpk.* 2>/dev/null || true
# Vosk 66MB 模型与 26MB libvosk.so 不再随包：安装完成后由面板后台下载到
# fnos-tv-voice（升级不重铺）。这里显式删，防止本地残留文件把包又撑大。
rm -rf "$BUILD/$APPNAME/app/vendor"
python3 "$ROOT/tools/prepare_vendor.py" "$BUILD/$APPNAME/app/vendor" || { echo "vendor 运行时依赖打包失败"; exit 1; }
# 供应链合规文件随包：根声明副本、锁定基线副本；许可证文本在 app/vendor-licenses/
# （由仓库直接复制进 BUILD，这里核对非空并校验哈希一致）。
cp -f "$ROOT/THIRD_PARTY_NOTICES.md" "$BUILD/$APPNAME/app/THIRD_PARTY_NOTICES.md"
cp -f "$ROOT/tools/vendor_baseline.json" "$BUILD/$APPNAME/app/vendor-baseline.json"
chmod 644 "$BUILD/$APPNAME/app/THIRD_PARTY_NOTICES.md" "$BUILD/$APPNAME/app/vendor-baseline.json"
python3 "$ROOT/tools/vendor_lock.py" verify "$BUILD/$APPNAME/app" || { echo "vendor 清单/哈希/许可证/SBOM 复核失败"; exit 1; }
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
chmod 755 "$BUILD/$APPNAME"/app/bin/* 2>/dev/null || true
chmod 755 "$BUILD/$APPNAME"/app/vendor/bin/* 2>/dev/null || true
chmod 755 "$BUILD/$APPNAME"/app/vendor/libexec/pulseaudio 2>/dev/null || true
chmod 755 "$BUILD/$APPNAME"/app/vendor/pulse/modules/*.so 2>/dev/null || true
for _f in "$BUILD/$APPNAME"/cmd/*; do
    [ -f "$_f" ] || continue
    case "$_f" in
        *.txt|*.env) chmod 644 "$_f" ;;
        *) chmod 755 "$_f" ;;
    esac
done
# 把源树所有成员的时间戳钉死到 SOURCE_DATE_EPOCH，fnpack 写内层/外层 tar 时即可复现。
find "$BUILD/$APPNAME" -exec touch -h -d "@$SOURCE_DATE_EPOCH" {} +
touch -h -d "@$SOURCE_DATE_EPOCH" "$BUILD/$APPNAME"

echo "==> fnpack build"
# 开发证书没配就别硬失败：fnpack 1.3.3 起没有证书会直接 "Developer certificate
# is not configured" 退出，以前这行把错误吞进 /dev/null，表现为「打完包找不到
# 输出文件」。这里显式判断：有证书正常签名，没有就 --nosign 出包并说清楚
# 这是本地验证包，不要拿去发布。
# fnpack cert status 的就绪文案随版本变过（旧版 "is configured"，1.3.3 "is ready"），
# 两个都认，避免再因为文案改动误走 --nosign 分支。
SIGNED=0
if fnpack cert status 2>/dev/null | grep -qE "is (configured|ready)"; then
    SIGNED=1
    ( cd "$BUILD/$APPNAME" && fnpack build >/dev/null )
else
    echo "   ! 未配置开发证书，按 --nosign 出包（仅限本机安装验证，不要发布）"
    ( cd "$BUILD/$APPNAME" && fnpack build --nosign )
fi
cp -f "$BUILD/$APPNAME/${APPNAME}.fpk" "$OUT"
chmod 644 "$OUT"
# 未签名包由本工具重打为确定性 tar.gz：固定成员排序、mtime、uid/gid、gzip 头，
# 并把外层 manifest 的 checksum 更新为规范化后 app.tgz 的 md5。
# 已由 fnpack 证书签名的包不做重打，避免破坏平台签名；发布签名另由 Ed25519 附件完成。
if [ "$SIGNED" = "0" ]; then
    "$PY" "$ROOT/tools/release_artifact.py" canonicalize --fpk "$OUT" --epoch "$SOURCE_DATE_EPOCH"
fi
echo "==> 完成: $OUT ($(du -h "$OUT" | cut -f1))"
tar tzf "$OUT" >/dev/null && echo "   产物是合法 tar.gz"
python3 - "$OUT" "$ROOT" <<'PY'
import hashlib, io, json, os, sys, tarfile, tempfile
fpk, root = sys.argv[1], sys.argv[2]
def sha_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()
def sha_member(tf, m):
    h = hashlib.sha256()
    f = tf.extractfile(m)
    for chunk in iter(lambda: f.read(1 << 20), b""):
        h.update(chunk)
    return h.hexdigest()
ver = ""
for line in open(root + "/manifest", encoding="utf-8"):
    if line.startswith("version"):
        ver = line.split("=", 1)[1].strip()
baseline_path = os.path.join(root, "tools", "vendor_baseline.json")
baseline = json.load(open(baseline_path, encoding="utf-8"))
baseline_sha = sha_file(baseline_path)
with tarfile.open(fpk, "r:gz") as tf:
    names = tf.getnames()
    assert "manifest" in names and "app.tgz" in names, names[:6]
    outer_manifest = tf.extractfile("manifest").read().decode("utf-8", "replace")
    outer_ver = ""
    for line in outer_manifest.splitlines():
        if "=" in line and line.split("=", 1)[0].strip() == "version":
            outer_ver = line.split("=", 1)[1].strip()
    assert outer_ver == ver, "fpk manifest 版本与仓库不一致: %r != %r" % (outer_ver, ver)
    tmp_handle = tempfile.NamedTemporaryFile(prefix="fntv-app-verify-", suffix=".tgz", delete=False)
    tmp_path = tmp_handle.name
    try:
        with tf.extractfile("app.tgz") as src:
            while True:
                chunk = src.read(1 << 20)
                if not chunk:
                    break
                tmp_handle.write(chunk)
        tmp_handle.close()
        with tarfile.open(tmp_path, "r:gz") as app:
            members = {m.name: m for m in app.getmembers() if m.isfile() or m.issym()}
            inner = set(members)
            # 语音模型与 libvosk.so 只能安装后下载：误打进包会让 fpk 多 94MB。
            for bad in ("server/voice-assets/vosk-model-small-cn-0.22/am/final.mdl",
                        "server/voice-assets/voice-py/vosk/libvosk.so"):
                assert bad not in inner, "app.tgz 不应随包: " + bad
            for rel in ("native/media-tv/config.default.json",
                        "native/music-tv/config.default.json"):
                if rel in inner:
                    body = app.extractfile(members[rel]).read().decode("utf-8")
                    data = json.loads(body)
                    leaked = [k for k in ("password", "token", "username", "server")
                              if str(data.get(k) or "").strip()]
                    assert not leaked, "config.default.json 仍含凭据/地址: %s" % leaked
            # —— 供应链合规文件必须在包内，且按锁定基线复核 ——
            assert "THIRD_PARTY_NOTICES.md" in inner, "app.tgz 缺少第三方声明"
            assert "vendor-baseline.json" in inner, "app.tgz 缺少固定基线副本"
            assert sha_member(app, members["vendor-baseline.json"]) == baseline_sha, "包内基线与源码不一致"
            assert sha_member(app, members["THIRD_PARTY_NOTICES.md"]) == baseline.get("notices_sha256"), "包内声明哈希不符"
            assert sha_file(os.path.join(root, "THIRD_PARTY_NOTICES.md")) == baseline.get("notices_sha256"), "仓库声明与基线不一致"
            assert "vendor/VENDOR_MANIFEST.json" in inner, "app.tgz 缺少 VENDOR_MANIFEST.json"
            assert "vendor/SBOM.cdx.json" in inner, "app.tgz 缺少 SBOM.cdx.json"
            vm = json.loads(app.extractfile(members["vendor/VENDOR_MANIFEST.json"]).read().decode("utf-8"))
            mbody = {k: v for k, v in vm.items() if k != "manifest_sha256"}
            assert hashlib.sha256(json.dumps(mbody, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest() == vm.get("manifest_sha256"), "包内 VENDOR_MANIFEST.json 自身摘要不符"
            assert vm.get("baseline_sha256") == baseline_sha, "包内清单 baseline_sha256 不一致"
            assert vm.get("host") == baseline.get("host"), "包内清单宿主指纹与基线不一致"
            assert vm.get("app_version") == ver, "包内 vendor 清单版本与 manifest 不一致"
            sbom = json.loads(app.extractfile(members["vendor/SBOM.cdx.json"]).read().decode("utf-8"))
            assert sbom.get("bomFormat") == "CycloneDX" and sbom.get("specVersion") == "1.5", "SBOM 格式错误"
            assert len(sbom.get("components") or []) == len(vm.get("components") or []), "SBOM 组件数不符"
            # 逐文件哈希：app.tgz 内 vendor/ 下每个文件/链接都必须等于清单与基线
            got = {}
            for name, m in members.items():
                if not name.startswith("vendor/"):
                    continue
                rel = name[len("vendor/"):]
                if rel in ("VENDOR_MANIFEST.json", "VENDOR_MANIFEST.txt", "SBOM.cdx.json"):
                    continue
                got[rel] = ("link:" + m.linkname) if m.issym() else sha_member(app, m)
            want = {}
            for f in vm["files"]:
                want[f["path"]] = ("link:" + f["target"]) if f["type"] == "symlink" else f["sha256"]
            assert set(got) == set(want), "包内 vendor 文件集合与清单不一致"
            assert got == want, "包内 vendor 文件哈希与清单不一致"
            assert got == baseline.get("files"), "包内 vendor 文件哈希与锁定基线不一致"
            # 许可证全文：路径与哈希逐一核对
            lic_files = baseline.get("license_files") or {}
            assert lic_files, "基线缺少许可证文件登记"
            for rel, digest in lic_files.items():
                trel = rel[len("app/"):] if rel.startswith("app/") else rel
                assert trel in inner, "app.tgz 缺少许可证 " + rel
                assert sha_member(app, members[trel]) == digest, "包内许可证哈希不符 " + rel
            for c in vm.get("components") or []:
                assert c.get("license"), "组件缺少许可证: " + c.get("id", "?")
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
    # app.tgz 里是 app/ 目录的内容（server/ ui/ www/ config/ 直接在顶层）
    # 磁贴入口与图标：desktop_uidir=ui 指向 app/ui，平台安装时会读 ui/config
    # 里的 "icon": "images/icon_{0}.png" 生成 /var/apps/<app>/ICON.PNG(64)
    # 和 ICON_256.PNG(256)，并把 ui/config 原样带过去。这几样漏了不会报错，
    # 只会表现为「桌面磁贴图标空白」或「点了没反应」，所以放进必检清单。
    for need in ("ui/config", "ui/images/icon_64.png",
                 "ui/images/icon_256.png"):
        assert need in inner, "app.tgz 缺少 " + need
    for need in ("server/panel.py", "server/panel_services.py",
                 "server/panel_routes.py",
                 "server/panel_routes_system.py", "server/panel_routes_media.py",
                 "server/panel_routes_ai.py", "server/panel_routes_tv.py",
                 "server/panel_install.py", "server/panel_audio.py",
                 "server/panel_display.py", "server/panel_voice.py",
                 "server/panel_static.py", "server/hw_driver.py",
                 "server/fnos_tv_diag.py",
                 "server/fnos-tv-launcher.py",
                 "server/fnos_tv_launcher_processes.py",
                 "server/fnos_tv_launcher_display.py",
                 "server/fnos_tv_launcher_audio.py",
                 "server/fnos_tv_launcher_input.py",
                 "server/fnos_tv_launcher_apps.py",
                 "server/tv_inject.js", "server/tv_native.js",
                                  # 音量唯一实现：漏了不会报错，只会表现为「音量键又失灵」，
                 # 而那正是这次要根治的东西 —— 所以必须进必检清单。
                 "server/tv_volume.py",
                 "server/tv_volume_osd.py",
                 "server/tv_pointer_click.py",
                 "server/guangya_proxy.py", "server/fnos_login.py",
                 "server/fnos_files_api.py",
                 # 会话模块只有 server 下一份（www/album 的副本已删）
                 "server/album_client.py",
                 "www/album/server.py",
                 # 公共契约包：缺了所有进程启动就 SystemExit
                 "lib/fntv_contracts/__init__.py", "lib/fntv_contracts/ports.py",
                 "lib/fntv_contracts/paths.py", "lib/fntv_contracts/api.py",
                 "lib/fntv_contracts/apps.py", "lib/fntv_contracts/boot.py",
                 "lib/fntv_contracts/deps.py", "lib/fntv_contracts/typography.py",
                 "server/panel_deps.py",
                 "www/album/static/js/app.js",
                 "www/files/server.py",
                 "www/files/static/index.html",
                 "www/files/static/js/app.js",
                 # 影视TV 原生客户端：漏打进去的话装完磁贴点了没反应，
                 # 而且只在真机上才看得出来，所以放进必检清单。
                 "native/media-tv/main.py",
                 "native/media-tv/core/api.py",
                 "native/media-tv/core/session.py",
                 "native/media-tv/player/mpv.py",
                 "native/media-tv/ui/pages/player.py",
                 # 音乐TV 原生客户端（随包，不再单独发包）
                 "native/files-tv/main.py",
                 "native/music-tv/main.py",
                 "native/music-tv/webconfig.py",
                 "native/music-tv/core/api.py",
                 "native/music-tv/ui/lrc.py",
                 "native/music-tv/ui/lyricview.py",
                 "native/music-tv/ui/pages/player.py",
                 # 包用户模式必需文件
                 "server/panel_ops.py",
                 "server/fnos_tv_bundle.py",
                 "bin/fnos-tv-plugin",
                 "bin/fnos-tv-voice-register",
                 "server/fnos_tv_svc.py",
                 "vendor/bin/cage",
                 "vendor/bin/Xwayland",
                 "vendor/bin/bwrap",
                 "vendor/lib/libQt6Widgets.so.6",
                 "vendor/python/PyQt6/QtWidgets.abi3.so",
                 "lib/fntv_contracts/ports.py",
                 "lib/fntv_contracts/api.py",
                 "lib/fntv_contracts/apps.py",
                 "lib/fntv_contracts/state.py",
                 "lib/fntv_contracts/nav.py",
                 "lib/fntv_contracts/typography.py"):
        assert need in inner, "app.tgz 缺少 " + need
    # P2：随包第三方声明、许可证全文与随包契约必须一致
    assert "server/voice-assets/THIRD_PARTY_NOTICES.md" in inner, "缺少语音资源第三方声明"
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
print("   供应链校验通过：manifest/SBOM/基线/许可证全文/逐文件哈希")
PY
"$PY" "$ROOT/tools/release_artifact.py" prepare --fpk "$OUT" --root "$ROOT" --epoch "$SOURCE_DATE_EPOCH"
echo "   发布元数据：$OUT.cdx.json / .files.json / .build.json / .sha256"
if [ "$SIGNED" = "0" ]; then
    echo "   ! 当前为未签名本地验证包；正式发布请在仓库外用私钥执行 release_artifact.py sign 并验签"
fi