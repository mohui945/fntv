#!/usr/bin/env python3
# coding: utf-8
"""从旧版 root 架构迁移用户数据到包用户目录（一次性、幂等）。

旧版把配置/家目录/插件放在系统级路径：
  /usr/local/apps/@appconf/fnos-desktop
  /usr/local/apps/@apphome/fnos-desktop
  /var/lib/fnos-tv
包用户新架构由应用中心分配：
  TRIM_PKGETC / TRIM_PKGHOME / TRIM_PKGVAR
首次升级时把旧用户数据复制过去；完成后写 legacy_migrated 标记，
以后升级不再用旧目录覆盖新配置。
"""
from __future__ import annotations

import os
import pwd
import shutil
import sys
import time

APP = "fnos-desktop"
LEGACY_CONF = "/usr/local/apps/@appconf/fnos-desktop"
LEGACY_HOME = "/usr/local/apps/@apphome/fnos-desktop"
LEGACY_PLUGIN = "/var/lib/fnos-tv"


def _log(msg):
    print("[migrate_legacy] " + msg, flush=True)


def _env_dir(name, fallback):
    val = (os.environ.get(name) or "").strip()
    if val and os.path.basename(val.rstrip("/")) == APP:
        return val.rstrip("/")
    return fallback


def _paths():
    pkgvar = _env_dir("TRIM_PKGVAR", "/var/apps/%s/var" % APP)
    pkgconf = _env_dir("TRIM_PKGETC", "/var/apps/%s/etc" % APP)
    pkghome = _env_dir("TRIM_PKGHOME", "/var/apps/%s/home" % APP)
    return pkgconf, pkghome, pkgvar


def _copy_file(src, dst, overwrite=False, log=None):
    try:
        if not os.path.isfile(src) or os.path.islink(src):
            return False
        if os.path.exists(dst) and not overwrite:
            return False
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
        return True
    except OSError as exc:
        if log:
            log("跳过 %s：%r" % (src, exc))
        return False


def _merge_tree(src, dst, overwrite=False, log=None):
    if not os.path.isdir(src):
        return 0
    n = 0
    try:
        os.makedirs(dst, exist_ok=True)
        names = os.listdir(src)
    except OSError as exc:
        if log:
            log("跳过目录 %s：%r" % (src, exc))
        return 0
    for name in names:
        s = os.path.join(src, name)
        d = os.path.join(dst, name)
        try:
            if os.path.islink(s):
                if not os.path.lexists(d):
                    os.symlink(os.readlink(s), d)
                    n += 1
            elif os.path.isdir(s):
                # 旧插件目录里可能有旧版本堆叠；原样保留，运行只认 current
                n += _merge_tree(s, d, overwrite=overwrite, log=log)
            else:
                if _copy_file(s, d, overwrite=overwrite, log=log):
                    n += 1
        except OSError as exc:
            if log:
                log("跳过 %s：%r" % (s, exc))
    return n


def _chown_tree(path):
    if os.geteuid() != 0:
        return
    name = os.environ.get("TRIM_RUN_USERNAME") or APP
    try:
        pw = pwd.getpwnam(name)
    except KeyError:
        return
    uid, gid = pw.pw_uid, pw.pw_gid
    if os.path.islink(path) or os.path.isfile(path):
        try:
            os.lchown(path, uid, gid)
        except OSError:
            pass
        return
    for root, dirs, files in os.walk(path):
        try:
            os.chown(root, uid, gid)
        except OSError:
            pass
        for f in files:
            try:
                os.lchown(os.path.join(root, f), uid, gid)
            except OSError:
                pass



def _desktop_home_candidates(pkghome):
    """找出旧版桌面用户（非包用户）的 home，按包含本应用数据的程度排序。"""
    out = []
    try:
        names = sorted(os.listdir("/home"))
    except OSError:
        return out
    real_pkg = os.path.realpath(pkghome)
    for name in names:
        h = os.path.join("/home", name)
        if not os.path.isdir(h) or os.path.realpath(h) == real_pkg:
            continue
        score = 0
        for rel in (".config/fn-media-tv/config.json",
                    ".config/fn-music-tv/config.json",
                    ".config/fn-hongguo-tv/config.json",
                    ".cache/fnos-tv-album/credentials.json",
                    ".local/state/fnos-tv/remote-token"):
            if os.path.isfile(os.path.join(h, rel)):
                score += 1
        if score:
            out.append((score, h))
    out.sort(key=lambda x: (-x[0], x[1]))
    return [h for _score, h in out]


def _migrate_desktop_home(pkghome, pkgvar, log):
    """把旧版桌面用户 home 下的应用配置/登录态迁到包用户 @apphome。

    旧版 TV 会话跑在系统桌面用户（如 mohui945）下，配置在
    /home/<user>/.config/fn-*、.cache/fnos-tv*、.local/share/fnos-tv。
    2.7.146 只迁了 root 架构的 /usr/local/apps/@apphome，遗漏了这里，
    导致升级后影视/音乐 TV 重新读空配置、提示 Auth Failed。
    """
    marker = os.path.join(pkgvar, "home_user_migrated")
    if os.path.exists(marker):
        return 0
    candidates = _desktop_home_candidates(pkghome)
    if not candidates:
        # /home 下明明有普通用户目录却读不到：典型是包用户无权读旧桌面用户
        # 0700 的 home。不要写完成标记，留给管理员/root 执行一次迁移。
        try:
            home_names = [n for n in os.listdir("/home")
                          if os.path.isdir(os.path.join("/home", n))]
        except OSError:
            home_names = []
        if home_names:
            log("检测到 /home 下有旧用户目录但当前身份读不到（需 root 执行一次迁移）：%s"
                % ", ".join(home_names))
            return 0
        try:
            os.makedirs(pkgvar, exist_ok=True)
            with open(marker, "w", encoding="utf-8") as fh:
                fh.write("none %s\n" % time.strftime("%Y-%m-%d %H:%M:%S"))
        except OSError:
            pass
        return 0
    src_home = candidates[0]
    log("开始迁移旧桌面用户数据：%s" % src_home)
    moved = 0

    # 关键配置文件（含影视/音乐登录 token）以旧桌面用户为准覆盖空默认文件
    for rel in (".config/fn-media-tv/config.json",
                ".config/fn-music-tv/config.json",
                ".config/fn-hongguo-tv/config.json",
                ".config/fnos-desktop/voice.json"):
        src = os.path.join(src_home, rel)
        dst = os.path.join(pkghome, rel)
        if _copy_file(src, dst, overwrite=True, log=log):
            moved += 1
            log("用户配置迁移：%s" % rel)

    # 影视/音乐/红果的本地数据文件（不含 imgcache 大缓存）
    for rel, overwrite in (
        (".config/fn-music-tv/library.json", False),
        (".config/fn-music-tv/daily.json", False),
        (".config/fn-music-tv/voice_index.json", False),
        (".config/fn-hongguo-tv/favorites.json", False),
        (".config/fn-hongguo-tv/progress.json", False),
        (".config/fn-hongguo-tv/search_history.json", False),
        (".local/state/fnos-tv-live/last_channel.json", False),
        (".local/state/fnos-tv/remote-paired", False),
        (".local/state/fnos-tv/remote-paired-ips.json", False),
    ):
        src = os.path.join(src_home, rel)
        dst = os.path.join(pkghome, rel)
        if _copy_file(src, dst, overwrite=overwrite, log=log):
            moved += 1
            log("用户数据迁移：%s" % rel)

    # 相册凭据/小缓存、插件缓存、浏览器登录态 profile
    for rel in (".cache/fnos-tv-album", ".cache/fnos-tv",
                ".local/share/fn-hongguo-tv"):
        n = _merge_tree(os.path.join(src_home, rel),
                        os.path.join(pkghome, rel),
                        overwrite=False, log=log)
        if n:
            moved += n
            log("用户目录迁移：%s（%d 个文件）" % (rel, n))
    old_prof = os.path.join(src_home, ".local/share/fnos-tv/profile")
    new_prof = os.path.join(pkghome, ".local/share/fnos-tv/profile")
    if os.path.isdir(old_prof):
        # 新包首次启动可能已生成空的 Chromium profile/Cookies，旧登录态必须覆盖
        n = _merge_tree(old_prof, new_prof, overwrite=True, log=log)
        if n:
            moved += n
            log("浏览器 profile 迁移：%d 个文件" % n)

    if os.geteuid() == 0:
        _chown_tree(pkghome)
    try:
        os.makedirs(pkgvar, exist_ok=True)
        with open(marker, "w", encoding="utf-8") as fh:
            fh.write("migrated %s from=%s files=%d\n"
                     % (time.strftime("%Y-%m-%d %H:%M:%S"), src_home, moved))
    except OSError as exc:
        log("写桌面用户迁移标记失败：%r" % (exc,))
    log("旧桌面用户数据迁移完成，共 %d 个文件" % moved)
    return moved


def _migrate_voice_store(pkgvar, log):
    """把旧 root 架构下载的语音模型/运行时搬进包用户 runtime/share。

    bwrap 会把 /usr/local/share 换成私有目录，只挂载 runtime/share/fnos-tv
    和 runtime/share/fnos-tv-voice，因此旧 /usr/local/share/fnos-tv-voice 在
    TV 会话里不可见。模型（Vosk/SenseVoice/edge-tts）体积大、用户已下载，
    升级时原样复制避免重新下载。用独立标记，老升级路径也补迁一次。
    """
    src_root = "/usr/local/share/fnos-tv-voice"
    dst_root = os.path.join(pkgvar, "runtime", "share", "fnos-tv-voice")
    marker = os.path.join(pkgvar, "voice_store_migrated")
    if os.path.exists(marker):
        return 0
    if not os.path.isdir(src_root):
        try:
            os.makedirs(pkgvar, exist_ok=True)
            with open(marker, "w", encoding="utf-8") as fh:
                fh.write("none %s\n" % time.strftime("%Y-%m-%d %H:%M:%S"))
        except OSError:
            pass
        return 0
    try:
        names = sorted(os.listdir(src_root))
    except OSError as exc:
        log("旧语音资源目录暂不可读，稍后重试：%r" % (exc,))
        return 0
    try:
        os.makedirs(dst_root, exist_ok=True)
    except OSError as exc:
        log("创建语音资源目录失败：%r" % (exc,))
        return 0
    moved = 0
    for name in names:
        if name in (".vosk.lock", ".voice-cache"):
            continue
        src = os.path.join(src_root, name)
        dst = os.path.join(dst_root, name)
        try:
            if os.path.isdir(src) and not os.path.islink(src):
                if name in ("voice-py", "edge-tts"):
                    n = _merge_tree(src, dst, overwrite=False, log=log)
                elif not os.path.exists(dst) or not os.listdir(dst):
                    n = _merge_tree(src, dst, overwrite=False, log=log)
                else:
                    n = 0
            elif os.path.isfile(src) and not os.path.exists(dst):
                n = 1 if _copy_file(src, dst, overwrite=False, log=log) else 0
            else:
                n = 0
        except OSError as exc:
            log("语音资源迁移跳过 %s：%r" % (name, exc))
            n = 0
        if n:
            moved += n
            log("语音资源迁移：%s（%d 个文件）" % (name, n))
    try:
        os.makedirs(pkgvar, exist_ok=True)
        with open(marker, "w", encoding="utf-8") as fh:
            fh.write("migrated %s files=%d\n"
                     % (time.strftime("%Y-%m-%d %H:%M:%S"), moved))
    except OSError:
        pass
    return moved


def migrate():
    pkgconf, pkghome, pkgvar = _paths()
    # 旧桌面用户 home 的迁移用独立标记：2.7.146 已经写过 legacy_migrated
    # 的老升级路径也必须补迁一次。
    _migrate_desktop_home(pkghome, pkgvar, _log)
    _migrate_voice_store(pkgvar, _log)
    marker = os.path.join(pkgvar, "legacy_migrated")
    if os.path.exists(marker):
        return 0

    # 旧架构没装过 → 全新安装，无需迁移，直接落标记
    if not any(os.path.isdir(p) for p in (LEGACY_CONF, LEGACY_HOME, LEGACY_PLUGIN)):
        try:
            os.makedirs(pkgvar, exist_ok=True)
            with open(marker, "w", encoding="utf-8") as fh:
                fh.write("fresh %s\n" % time.strftime("%Y-%m-%d %H:%M:%S"))
        except OSError as exc:
            _log("写标记失败：%r" % (exc,))
        return 0

    log_path = os.path.join(pkgvar, "legacy_migrate.log")

    def log(msg):
        _log(msg)
        try:
            with open(log_path, "a", encoding="utf-8") as fh:
                fh.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
        except OSError:
            pass

    log("开始从旧 root 架构迁移用户数据")
    moved = 0

    # 1) @appconf：面板密码/账号、首页应用清单、直播源、AI 配置。
    #    新目录是应用中心刚建的空默认配置，首次迁移以旧用户配置为准。
    overwrite_conf = {"desktop.conf", "tv_apps.json", "live_source.json",
                      "ai.conf", "ai-history.json", "ai_models.json"}
    if os.path.isdir(LEGACY_CONF):
        try:
            os.makedirs(pkgconf, exist_ok=True)
        except OSError as exc:
            log("创建配置目录失败：%r" % (exc,))
        for name in sorted(os.listdir(LEGACY_CONF)):
            if ".bak" in name or name.endswith(".bak"):
                continue  # 历史备份不搬，避免把 @appconf 堆成垃圾场
            src = os.path.join(LEGACY_CONF, name)
            dst = os.path.join(pkgconf, name)
            if os.path.isfile(src):
                if _copy_file(src, dst, overwrite=(name in overwrite_conf), log=log):
                    moved += 1
                    log("配置迁移：%s" % name)
            elif os.path.isdir(src):
                moved += _merge_tree(src, dst, overwrite=False, log=log)

    # 2) 家目录：影视/音乐 TV 用户配置、遥控 token、旧浏览器 profile。
    if os.path.isdir(LEGACY_HOME):
        for rel, overwrite in (
            (".config/fn-media-tv/config.json", True),
            (".config/fn-music-tv/config.json", True),
            (".local/state/fnos-tv/remote-token", False),
        ):
            src = os.path.join(LEGACY_HOME, rel)
            dst = os.path.join(pkghome, rel)
            if _copy_file(src, dst, overwrite=overwrite, log=log):
                moved += 1
                log("用户配置迁移：%s" % rel)
        # 旧登录态（影视/音乐 TV 网页 cookie）。只在首次迁移且新目录不存在时整份搬。
        old_prof = os.path.join(LEGACY_HOME, ".local/share/fnos-tv/profile")
        new_prof = os.path.join(pkghome, ".local/share/fnos-tv/profile")
        if os.path.isdir(old_prof) and not os.path.exists(new_prof):
            n = _merge_tree(old_prof, new_prof, overwrite=False, log=log)
            if n:
                moved += n
                log("浏览器 profile 迁移：%d 个文件" % n)
        # 插件缓存（天气等）不是关键数据，能搬则搬，加速首页首屏
        _merge_tree(os.path.join(LEGACY_HOME, ".cache/fnos-tv"),
                    os.path.join(pkghome, ".cache/fnos-tv"),
                    overwrite=False, log=log)

    # 3) 插件注册表/插件包/共享状态：旧 /var/lib/fnos-tv → 包用户 runtime/var/lib/fnos-tv
    new_plugin = os.path.join(pkgvar, "runtime", "var", "lib", "fnos-tv")
    if os.path.isdir(LEGACY_PLUGIN):
        try:
            os.makedirs(new_plugin, exist_ok=True)
        except OSError as exc:
            log("创建插件目录失败：%r" % (exc,))
        if _copy_file(os.path.join(LEGACY_PLUGIN, "plugins.json"),
                      os.path.join(new_plugin, "plugins.json"),
                      overwrite=True, log=log):
            moved += 1
            log("插件注册表迁移：plugins.json")
        n = _merge_tree(os.path.join(LEGACY_PLUGIN, "plugins"),
                        os.path.join(new_plugin, "plugins"),
                        overwrite=False, log=log)
        if n:
            moved += n
            log("插件文件迁移：%d 个文件" % n)
        n = _merge_tree(os.path.join(LEGACY_PLUGIN, "shared"),
                        os.path.join(new_plugin, "shared"),
                        overwrite=False, log=log)
        if n:
            moved += n
            log("共享状态迁移：%d 个文件" % n)
        _merge_tree(os.path.join(LEGACY_PLUGIN, "secrets"),
                    os.path.join(new_plugin, "secrets"),
                    overwrite=False, log=log)
        _merge_tree(os.path.join(LEGACY_PLUGIN, "plugin-logs"),
                    os.path.join(new_plugin, "plugin-logs"),
                    overwrite=False, log=log)

    if os.geteuid() == 0:
        for p in (pkgconf, pkghome, pkgvar):
            _chown_tree(p)

    try:
        os.makedirs(pkgvar, exist_ok=True)
        with open(marker, "w", encoding="utf-8") as fh:
            fh.write("migrated %s files=%d\n"
                     % (time.strftime("%Y-%m-%d %H:%M:%S"), moved))
    except OSError as exc:
        log("写迁移标记失败：%r" % (exc,))
        return 1
    log("迁移完成，共 %d 个文件" % moved)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(migrate())
    except Exception as exc:                     # noqa: BLE001
        _log("迁移异常（不阻塞安装）：%r" % (exc,))
        sys.exit(0)
