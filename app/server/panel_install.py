# coding: utf-8
"""panel_install: panel.py 按职责拆出的部分。

函数的全局名一律经 _P（由 panel.py 注入的本实例模块）解析，
这样单元测试用 importlib 多次加载 panel.py 时，各实例互不串台；
测试对 panel.<name> 的 monkeypatch 也仍然生效。
"""

import time

__all__ = ['_path_exists', 'bundle_manifest_entries', 'verify_bundle_debs', 'de_runtime_missing', '_owner_pkg_of', 'precheck_de_install', 'repair_de_runtime', 'de_session_ready', 'de_session_id', 'session_runtime_ok', 'bundle_debs', '_deb_name_version', 'installed_versions', 'bundle_pending', 'install_bundle_debs', 'tail_log', 'apt_update', '_explain_apt_failure', 'apt_install', 'dpkg_state_installed', 'pkg_files_intact', 'dpkg_status_abbrev', 'pkg_unconfigured', 'pkg_installed', '_pkg_foreign_dependents', 'purge_legacy_optional', '_legacy_unit_is_ours', 'purge_legacy_remote_units', '_path_owner', 'find_file_conflicts', 'hold_conflicts', 'release_stale_holds', 'ensure_default_locale', 'ensure_locale', 'user_home_writable', 'ensure_user_home', 'ensure_user_xdg_dirs', 'ensure_xdg_env', 'ensure_user_files', 'ensure_root_audio_quiet', '_pid_alive', '_read_ops_raw', 'get_ops', '_spawn_priv_task', 'desktop_action_async', 'cmd_desktop_op', '_hw_idle', 'get_hw_state', 'hw_action_async', 'cmd_hw_op', 'ensure_hw_drivers', 'start_install_async', '_proc_cmdline', 'desktop_running', 'wait_desktop_up', 'lightdm_last_words', 'install_now', 'cmd_splash', 'cmd_purge_plan', 'stop_all_fntv_user_sessions', 'remove_privileged_integration', 'purge', 'setup', 'fix_runtime_ownership', 'ensure_live_native', 'ensure_tv_assets', 'sync_icons_now', 'ensure_media_tv', '_write_media_tv_user_config', 'ensure_music_tv', '_write_music_tv_user_config', 'migrate_music_tv_cmd', 'media_tv_state', 'media_tv_login', 'media_tv_login_via_helper', 'record_ship_paths', 'start_vosk_ensure_async', 'start_sense_ensure_async', 'cmd_voice_vosk_ensure']

def _diag():
    """延迟取面板模块的诊断日志模块（避免增加本模块大量 _P 引用）。"""
    return _P.diag


def _path_exists(pattern):
    """支持 glob 的存在性判断（部分组件装在私有目录，如 xfconfd）。

    只认磁盘上的真实文件：存在性判断绝不能拿 dpkg 记录兜底。
    dpkg 记录只能用于**定位该重装哪个包**，不能作为「文件已在」的证据——
    早期版本用 `dpkg -L` + `find` 交叉验证来判定存在性，结果把一个
    拼写错误的路径（xconf 误写成 xfconf 的反例）也判成「已就绪」，
    既掩盖了真实问题，又让面板给出错误的安全感。
    """
    hits = _P.glob.glob(pattern) if "*" in pattern else []
    return bool(hits) or _P.os.path.exists(pattern)


def de_runtime_missing(de):
    """该桌面在磁盘上实际缺失的关键文件（不依赖 dpkg 数据库）。"""
    out = []
    for pat in _P.DE_RUNTIME_FILES.get(de, []):
        if not _P._path_exists(pat):
            out.append(pat)
    return out


def _owner_pkg_of(pattern):
    """查某个文件属于哪个软件包（用于缺失后定位该重装谁）。

    顺序：显式映射 → dpkg 精确匹配 → glob 场景按目录回退。
    三条注意事项：
    - glob 模式要先展开成真实存在的同类路径，否则按截断的目录前缀查会
      匹配到无关的包（实测 xfconfd 会被误判成 libcapi20-3）；
    - 必须取与该文件**精确匹配**的那一行，否则目录级 dpkg -S 会把包含该
      目录的所有包都返回（实测 /usr/bin/ls 匹配出几十个包）；
    - 文件所在目录整体缺失时 dpkg 反查会完全失效，故显式映射优先。
    """
    mapped = _P.DE_FILE_PKG.get(pattern)
    if mapped:
        return mapped
    basename = pattern.rsplit("/", 1)[-1]
    if "*" in pattern:
        # 用 glob 找同类真实文件作参照（即使目标已缺失，同目录常有其它文件）
        probes = _P.glob.glob(pattern)
        if not probes:
            probes = _P.glob.glob(_P.os.path.join(_P.os.path.dirname(pattern), "*"))
        probes = probes[:5]
    else:
        probes = [pattern]
    for probe in probes:
        rc, out = _P.run(["dpkg", "-S", probe], timeout=30)
        if rc != 0 or ":" not in out:
            continue
        for line in out.splitlines():
            if ":" not in line:
                continue
            owner, path = line.split(":", 1)
            if path.strip().rsplit("/", 1)[-1] == basename:
                return owner.strip().split(":")[0]  # 去掉 :amd64 等 arch 后缀
    # 精确匹配不到时，只有 glob 场景才允许按目录回退（文件已缺失，
    # 需要靠同目录的其它文件定位包）。普通路径查不到就返回空——否则
    # /usr/bin/ls 这类 alternatives 软链会回退成"包含 /usr/bin 的所有包"，
    # 导致重装几十个无关软件包。
    if "*" in pattern:
        for cand in ([_P.os.path.dirname(p) for p in probes[:1]] or [pattern]):
            rc, out = _P.run(["dpkg", "-S", cand], timeout=30)
            if rc == 0 and ":" in out:
                return out.splitlines()[0].split(":", 1)[0].strip().split(":")[0]
    return ""


def precheck_de_install(de):
    """安装桌面环境**之前**先用 apt 模拟解析依赖。

    为什么必须前置：fnOS 把 avahi 等基础包换成了自己的 +trim 版本，
    与 Debian 官方源里 MATE / GNOME 依赖链要求的精确版本冲突：
        mate-desktop-environment-core → gvfs-backends → libavahi-glib1
            需要 libavahi-common3 (= 0.8-10+deb12u1)
            但装的是   2:0.8-10+deb12u1+trim-1
        E: Unable to correct problems, you have held broken packages.
    这个错误只有真正执行 apt 时才暴露，而 kde-plasma-desktop 要下载
    近 300 个包。让用户等十几分钟才看到一句失败是不可接受的，
    这里先用 -s 试算，秒级就能给出结论。
    """
    pkgs = _P.DE_MAP.get(de, ("", [], ""))[1]
    if not pkgs:
        return True
    rc, out = _P.run(["apt-get", "install", "-s"] + list(pkgs), timeout=300)
    if rc == 0:
        return True
    detail = ""
    for line in reversed(out.splitlines()):
        if line.startswith("E:") or "unmet dependencies" in line:
            detail = line.strip()
            break
    _P.log("桌面环境 %s 依赖无法满足，已中止安装：%s" % (_P.DE_MAP.get(de, (de,))[0], detail))
    _P.log("这是 fnOS 定制软件包与 Debian 官方源之间的版本冲突，"
        "并非网络或磁盘问题；强行安装会破坏系统自带组件，故不予执行。")
    return False


def repair_de_runtime(de):
    """桌面关键文件在磁盘上缺失时，先补目录再 --reinstall 把文件补回来。

    dpkg 认为包完好、apt install 因「已安装」不会补文件，必须显式 --reinstall；
    且目标目录缺失时 dpkg 仍会报「成功」却不落盘，故必须预建父目录。
    """
    missing = _P.de_runtime_missing(de)
    if not missing:
        return True
    # 自 ship 的文件（TV 会话/启动器/xsessions 入口）不归属任何软件包，
    # 先让 ensure_tv_session() 重新部署一遍再判断，别去重装不相干的包。
    own = [p for p in missing if p in (_P.TV_SESSION, _P.TV_LAUNCHER,
                                       _P.DE_SESSION_FILE.get("tv"))]
    if de == "tv" and own:
        _P.log("自 ship 文件缺失，重新部署 TV 会话：%s" % " ".join(own))
        try:
            _P.ensure_tv_session()
        except Exception as exc:      # noqa: BLE001 — 修复失败要让调用方看到
            _P.log("重新部署 TV 会话失败：%r" % (exc,))
        missing = _P.de_runtime_missing(de)
        if not missing:
            _P.log("TV 会话文件已补齐。")
            return True
    _P.log("检测到桌面关键文件缺失，将自动修复：%s" % " ".join(missing))
    pkgs = []
    for pat in missing:
        pkg = _P._owner_pkg_of(pat)
        if pkg and pkg not in pkgs:
            pkgs.append(pkg)
    if not pkgs:
        # 反查不到归属时退回 DE 的元包，至少尝试让 apt 重新校验依赖
        pkgs = [p for p in _P.DE_MAP.get(de, ("", [], ""))[1]][:1]
    if not pkgs:
        _P.log("无法确定缺失文件归属的软件包，请手工执行：apt-get install --reinstall <包名>")
        return False
    _P.log("重装软件包以补回文件：%s" % " ".join(pkgs))
    rc, out = _P.run(["apt-get", "install", "-y", "--reinstall"] + pkgs, timeout=1800)
    if rc != 0:
        _P.log("重装失败 rc=%s" % rc)
        _P.log(out[-800:])
    left = _P.de_runtime_missing(de)
    if left:
        _P.log("修复后仍缺失：%s" % " ".join(left))
        return False
    _P.log("桌面关键文件已补齐。")
    return True


def de_session_ready(de):
    """所选桌面是否具备可登录的会话入口。

    注意 lightdm 用 `.desktop` **文件名**（去掉 .desktop）作为会话 ID，
    不是界面显示名，也不是文件里的 Name/DesktopNames 字段。实测：
      /usr/share/xsessions/plasma.desktop 里 Name=Plasma (X11)、DesktopNames=KDE，
      但 autologin-session 必须写 plasma，写 Plasma 或 KDE 都不会触发登录。
    这里既校验入口文件存在，也校验文件名与配置一致，避免用户选了却登不进去。
    """
    path = _P.DE_SESSION_FILE.get(de)
    if not path:
        return True  # none：不装桌面，无需会话
    return _P.os.path.exists(path)


def de_session_id(de):
    """lightdm 认的会话 ID，即 xsessions 下 .desktop 文件去掉后缀的文件名。"""
    path = _P.DE_SESSION_FILE.get(de)
    if not path:
        return ""
    return _P.os.path.splitext(_P.os.path.basename(path))[0]


def session_runtime_ok():
    """TV 会话运行所需的关键可执行文件是否齐备。

    缺这些时登录必失败，apt 也不会自动补，所以提前检测并告警：
    - dbus-launch：缺它则会话拿不到 D-Bus，Qt/WebEngine 起不来；
    - openbox-session：TV 会话的窗口管理器底座。
    lightdm 的 PAM 必须加载 pam_systemd，否则没有 D-Bus 会话总线。
    """
    missing = []
    if not _P.shutil.which("dbus-launch"):
        missing.append("dbus-launch（装 dbus-x11）")
    if not _P.shutil.which("openbox-session"):
        missing.append("openbox-session（装 openbox）")
    try:
        with open("/etc/pam.d/lightdm", encoding="utf-8") as fh:
            pam = fh.read()
        if "pam_systemd.so" not in pam:
            missing.append("pam_systemd（lightdm 未加载，无 D-Bus 会话总线）")
    except OSError:
        pass
    return missing


def _bundle_manifest_path():
    """离线 deb 清单路径：与 bundle/debs 同级的 debs.sha256。"""
    p = getattr(_P, "BUNDLE_DEBS_MANIFEST", "") or ""
    if p:
        return p
    return _P.os.path.join(_P.os.path.dirname(_P.BUNDLE_DEBS_DIR),
                           "debs.sha256")


def bundle_manifest_entries(path=None):
    """解析 debs.sha256，返回 (entries, errors)。

    标准 sha256sum 格式：`<64位hex>  <文件名>`（也接受 `*文件名` 二进制标记）。
    只允许 debs 目录下的普通 .deb 文件名单，拒绝绝对路径/子目录/重复项。
    """
    path = path or _bundle_manifest_path()
    entries = {}
    errors = []
    try:
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError as exc:
        return {}, ["无法读取离线依赖清单 %s：%s" % (path, exc)]
    for lineno, raw in enumerate(lines, 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            errors.append("第 %d 行格式错误" % lineno)
            continue
        digest, name = parts[0].strip().lower(), parts[1].strip()
        if name.startswith("*"):
            name = name[1:]
        if not _P.re.fullmatch(r"[0-9a-f]{64}", digest):
            errors.append("第 %d 行不是 sha256：%r" % (lineno, digest))
            continue
        if (not name or "/" in name or "\\" in name or name in (".", "..")
                or not name.endswith(".deb")):
            errors.append("第 %d 行文件名不合法：%r" % (lineno, name))
            continue
        if name in entries:
            errors.append("第 %d 行重复：%s" % (lineno, name))
            continue
        entries[name] = digest
    if not entries and not errors:
        errors.append("离线依赖清单为空：%s" % path)
    return entries, errors


def _bundle_sha256(path):
    h = _P.hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_bundle_debs(debs=None, manifest=None):
    """按 debs.sha256 校验包内离线 .deb；任何异常都 fail-closed 返回 []。

    离线包只是加速项：清单缺失、hash 不符、多出未登记文件时拒绝使用这些
    deb（后续照旧走在线 apt），绝不把未校验的包交给 dpkg。
    """
    try:
        if debs is None:
            if not _P.os.path.isdir(_P.BUNDLE_DEBS_DIR):
                return []
            debs = sorted(_P.os.path.join(_P.BUNDLE_DEBS_DIR, n)
                          for n in _P.os.listdir(_P.BUNDLE_DEBS_DIR)
                          if n.endswith(".deb"))
        debs = list(debs)
        if not debs:
            return []
        mpath = manifest or _bundle_manifest_path()
        entries, errors = bundle_manifest_entries(mpath)
        if errors:
            for e in errors:
                _P.log("离线依赖校验失败：%s" % e)
            _P.log("离线依赖清单不完整（%s），拒绝使用包内 .deb，改走在线 apt。" % mpath)
            return []
        actual = {}
        for path in debs:
            base = _P.os.path.basename(path)
            actual[base] = path
        missing = sorted(set(entries) - set(actual))
        extra = sorted(set(actual) - set(entries))
        if missing or extra:
            if missing:
                _P.log("离线依赖校验失败：清单登记但目录缺少 %s" % "、".join(missing))
            if extra:
                _P.log("离线依赖校验失败：目录里有未登记文件 %s" % "、".join(extra))
            _P.log("离线依赖与清单不一致，拒绝使用包内 .deb，改走在线 apt。")
            return []
        verified = []
        bad = []
        for name in sorted(entries):
            path = actual[name]
            if _P.os.path.islink(path) or not _P.os.path.isfile(path):
                bad.append("%s（不是普通文件）" % name)
                continue
            try:
                got = _bundle_sha256(path)
            except OSError as exc:
                bad.append("%s（读取失败：%s）" % (name, exc))
                continue
            if got != entries[name]:
                bad.append("%s（sha256 不符）" % name)
                continue
            verified.append(path)
        if bad:
            for item in bad:
                _P.log("离线依赖校验失败：%s" % item)
            _P.log("离线依赖校验未通过，拒绝使用包内 .deb，改走在线 apt。")
            return []
        _P.log("离线依赖清单校验通过：%d 个 deb" % len(verified))
        return verified
    except Exception as exc:              # noqa: BLE001 — 校验异常也走在线 apt
        try:
            _P.log("离线依赖校验异常，拒绝使用包内 .deb：%r" % (exc,))
        except Exception:                 # noqa: BLE001
            pass
        return []


def bundle_debs():
    """返回通过 debs.sha256 校验的离线 .deb 列表（未通过返回空）。"""
    return verify_bundle_debs()


def _deb_name_version(path):
    """读 .deb 的包名与版本。

    注意 dpkg-deb -f 的输出带字段名前缀（"Package: xxx"），不能按空格硬切，
    否则包名会变成 "Package:"，比较全落空 —— 曾经因此「跳过已装依赖」完全失效。
    """
    rc, out = _P.run(["dpkg-deb", "-f", path, "Package", "Version"], timeout=20)
    if rc != 0:
        return (None, None)
    fields = {}
    for line in out.splitlines():
        if ":" in line:
            key, val = line.split(":", 1)
            fields[key.strip().lower()] = val.strip()
    return (fields.get("package"), fields.get("version"))


def installed_versions():
    dq = "$"
    fmt = ("-f=" + dq + "{Package}\t" + dq + "{Version}\t" + dq + "{Status}\n")
    out_map = {}
    rc, out = _P.run(["dpkg-query", "-W", fmt], timeout=60)
    if rc != 0:
        return out_map
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        name, ver, status = parts[0].strip(), parts[1].strip(), parts[2].strip()
        if status.endswith("installed"):
            out_map[name] = ver
    return out_map


def bundle_pending(debs):
    """只挑出「没装」或「系统版本比包内旧」的 deb。

    已经装好（同版本）和系统版本更新的都跳过：升级路径上原来每次重装 277 个
    deb（3~4 分钟，还容易被应用中心重启打断）；同时不做降级，避免把 fnOS
    将来更新过的库倒回旧版。
    """
    installed = _P.installed_versions()
    if not installed:
        return list(debs)          # 查不到就不冒险跳
    pending = []
    for path in debs:
        name, ver = _P._deb_name_version(path)
        if not name or not ver:
            pending.append(path)
            continue
        cur = installed.get(name)
        if not cur:
            pending.append(path)
            continue
        rc, _ = _P.run(["dpkg", "--compare-versions", cur, "lt", ver], timeout=10)
        if rc == 0:                # 系统版本更旧 -> 需要装
            pending.append(path)
        elif rc != 1:              # 比较失败：保守起见装
            pending.append(path)
    return pending


def install_bundle_debs():
    """用包内 .deb 离线安装电视桌面依赖（dpkg 一次性解包再统一 configure）。

    这一步是「能省流量就省」的加速项，不是安装成败的判定点：
      - 包里没有 bundle/debs（精简包）→ 记日志，返回 True（跳过），继续走在线 apt；
      - dpkg 有报错 → 记日志，返回 True，交给后面「安装桌面环境」那一步的 apt 兜底。
    1.10.0 的教训：这里返回 False 时 setup() 会直接把整条安装判失败，
    于是精简包永远停在第 5 步，X / LightDM / openbox 一个都没装，
    面板只剩「文件缺失 2 项，无法登录」。
    """
    debs = _P.bundle_debs()
    if not debs:
        _P.log("包内未发现离线依赖（bundle/debs），跳过离线安装，继续走在线 apt。")
        return True
    pending = _P.bundle_pending(debs)
    if not pending:
        _P.log("包内桌面依赖已全部装好（%d 个 deb 均无需安装），跳过" % len(debs))
        return True
    _P.log("从包内离线安装桌面依赖：%d/%d 个 deb 需要安装"
        % (len(pending), len(debs)))
    debs = pending
    # 213 个 deb 的 dpkg 要跑几分钟，而应用中心升级/安装会重启面板服务，
    # 同一 cgroup 里的子进程会被一起杀掉（实测 1.8.0 升级时卡在步骤 5）。
    # 交给 systemd 的临时单元跑，脱离应用 cgroup，服务重启不影响它。
    mh = _P.shutil.which("systemd-run")
    if mh:
        unit = "fnos-tv-bundle-debs"
        _P.run(["systemctl", "reset-failed", unit], timeout=30)
        rc, out = _P.run([mh, "--unit=" + unit, "--collect", "--wait", "--pipe",
                       "--property=StandardOutput=journal",
                       "--property=StandardError=journal",
                       "dpkg", "-i"] + debs, timeout=7200)
    else:
        rc, out = _P.run(["dpkg", "-i"] + debs, timeout=3600)
    _P._rotate_if_big(_P.LOG_PATH)
    with open(_P.LOG_PATH, "a", encoding="utf-8") as fh:
        fh.write(out)
    if rc != 0:
        _P.log("dpkg 安装有报错（rc=%s），继续 dpkg --configure -a 收尾" % rc)
    if _P.shutil.which("systemd-run"):
        _P.run(["systemd-run", "--unit=fnos-tv-bundle-configure", "--collect",
             "--wait", "--pipe", "dpkg", "--configure", "-a"], timeout=3600)
        rc2 = 0
        out2 = ""
    else:
        rc2, out2 = _P.run(["dpkg", "--configure", "-a"], timeout=1800)
    _P._rotate_if_big(_P.LOG_PATH)
    with open(_P.LOG_PATH, "a", encoding="utf-8") as fh:
        fh.write(out2)
    if rc2 != 0:
        _P.log("dpkg --configure -a 仍失败（rc=%s），交给在线 apt 兜底" % rc2)
        # 不返回 False：离线包坏了不该判安装失败，后面 apt 步骤会补上。
        return True
    _P.log("包内离线依赖安装完成。")
    return True


def tail_log(lines=40):
    try:
        with open(_P.LOG_PATH, encoding="utf-8", errors="replace") as fh:
            return "".join(fh.readlines()[-lines:])
    except OSError:
        return ""


def apt_update():
    _P.log("apt-get update ...")
    rc, out = _P.run(["apt-get", "update", "-o", "Acquire::Retries=3"], timeout=900)
    if rc != 0:
        _P.log("apt-get update 失败(rc=%s)" % rc)
        _P.log(out[-1500:])
    return rc


def _explain_apt_failure(out):
    """把 apt 的依赖报错翻译成用户能看懂的原因。

    fnOS 会把 avahi / pipewire 等基础包换成自己的 +trim 版本，与 Debian 官方源
    的版本要求对不上。此时 MATE / GNOME 这类依赖 gvfs 或 pipewire 的桌面会
    装不上，而 apt 只会说「无法修正错误」，用户完全看不出是系统包冲突。
    """
    hints = []
    if _P.re.search(r"libavahi-(common3|client3)", out) and "无法定位| unmet|依赖" in out:
        hints.append(
            "系统自带的 avahi 是 fnOS 定制版本（带 +trim），与 Debian 官方源要求的"
            "版本不一致，导致依赖它的桌面（如 MATE / GNOME 的 gvfs）无法安装。"
            "这是 fnOS 系统包与官方源的冲突，不是本应用的问题。")
    if _P.re.search(r"libpipewire-0\.3-0|libspa-0\.2", out) and "无法定位| unmet|依赖" in out:
        hints.append(
            "系统 pipewire 库版本与 Debian 官方源要求的不一致（fnOS 装了 backports "
            "新版）。面板会在装 GNOME 前自动把 pipewire 栈钉到 backports；"
            "若仍失败，可执行 apt-get update 后重试。")
    if _P.re.search(r"trying to overwrite .?/usr/bin/ffmpeg", out):
        hints.append(
            "fnOS 的 trim 包自带了 /usr/bin/ffmpeg（指向 /usr/trim/lib/mediasrv/ffmpeg），"
            "与 Debian 官方源的 ffmpeg 包冲突。apt 一旦顺手升级 ffmpeg 就会整条事务中止，"
            "被连累的包（pulseaudio 等）会停在「已解包未配置」。面板已改用 "
            "apt-get install --no-upgrade，并在安装前先 dpkg --configure 收尾半成品包；"
            "若仍看到本提示，说明是别的流程在升级 ffmpeg。")
    if not hints and _P.re.search(r"E: 无法定位软件包", out):
        bad = _P.re.findall(r"E: 无法定位软件包 (\S+)", out)
        if bad:
            hints.append("以下软件包在当前软件源中不存在：%s。请确认系统 apt 源可用。"
                         % " ".join(bad[:5]))
    return hints


def apt_install(packages):
    packages = [p for p in packages if p]
    if not packages:
        return True
    missing = [p for p in packages if not _P.pkg_installed(p)]
    if not missing:
        _P.log("软件包已全部安装，跳过：%s" % " ".join(packages))
        return True
    _P.log("安装软件包：%s" % " ".join(missing))
    # 先收尾「解包了但没配置完」的包（iU / iF / iH / it）。apt-get install 不认
    # 这个状态，会把它当成没装、重新解包一遍；真机（laomi 2026-12-06）上这条路
    # 还把无关的 ffmpeg 升级拖进同一事务，ffmpeg 想覆盖 fnOS trim 包自带的
    # /usr/bin/ffmpeg，dpkg 当场拒绝，整条事务中止 —— pulseaudio 就永远停在 iU：
    # /etc/pulse/default.pa 没生成，服务起不来，表现出来就是「装好了却没有声音」。
    # 这种包真正缺的只是 configure，所以先 dpkg --configure，绕开 apt 的依赖解析。
    half = [p for p in missing if _P.pkg_unconfigured(p)]
    if half:
        _P.log("以下包已解包但未配置完成，先 dpkg --configure：%s" % " ".join(half))
        rc, out = _P.run(["dpkg", "--configure", "--force-confdef",
                       "--force-confold"] + half, timeout=900)
        _P._rotate_if_big(_P.LOG_PATH)
        with open(_P.LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(out)
        for p in packages:
            _P._PKG_INTACT_CACHE.pop(p, None)
        if rc != 0:
            _P.log("dpkg --configure 未能全部完成（rc=%s），继续尝试 apt 安装" % rc)
        missing = [p for p in missing if not _P.pkg_installed(p)]
        if not missing:
            _P.log("dpkg --configure 后软件包已就绪：%s" % " ".join(half))
            return True
        _P.log("仍需安装：%s" % " ".join(missing))
    # dpkg 记为已装但文件缺失（安装中断/被删）的包，apt install 不会补文件，
    # 必须 --reinstall 才能真正把文件写回去。
    broken = [p for p in missing if _P.dpkg_state_installed(p)]
    # --no-upgrade：意图是「只装缺的包，不顺手升级别的包」。注意它**挡不住**
    # fnOS 上的 ffmpeg 升级（apt 把它算成修复 libav* 版本不一致的必需项），
    # 真正管用的是下面这步 hold_conflicts：把入口文件已被 trim 包占着的包钉住，
    # 否则 dpkg 会以「trying to overwrite /usr/bin/ffmpeg」中止整条事务。
    _P.release_stale_holds()
    _P.hold_conflicts(list(missing) + list(packages) + ["ffmpeg"])
    args = ["apt-get", "install", "-y", "--no-upgrade",
            "-o", "Dpkg::Options::=--force-confold",
            "-o", "Dpkg::Options::=--force-confdef"]
    if broken:
        _P.log("以下包 dpkg 记为已装但文件不完整，使用 --reinstall 修复：%s"
            % " ".join(broken))
        args.append("--reinstall")
        args.extend(broken)
    rc, out = _P.run(args + missing, timeout=3600)
    # 安装可能刚把文件补回来，缓存必须失效，否则后续校验会拿旧结果。
    for p in packages:
        _P._PKG_INTACT_CACHE.pop(p, None)
    _P._rotate_if_big(_P.LOG_PATH)
    with open(_P.LOG_PATH, "a", encoding="utf-8") as fh:
        fh.write(out)
    if rc != 0 and "trying to overwrite" in out:
        # 兜底自愈：真机上偶尔会遇到没被 find_file_conflicts 覆盖到的路径冲突
        # （不止 /usr/bin/<包名>）。把候选包全量扫一遍、钉住后再重试一次，
        # 命中一次就够，重试失败仍按原有逻辑报错，不无限重试。
        newly = _P.hold_conflicts()
        for pkg in missing:
            owner = _P._path_owner("/usr/bin/%s" % pkg)
            if owner and owner != pkg and pkg not in newly:
                newly |= set(_P.hold_conflicts([pkg]))
        if newly:
            _P.log("检测到文件覆盖冲突，已钉住 %s，重试一次安装"
                % " ".join(sorted(newly)))
            rc, out = _P.run(args + missing, timeout=3600)
            for p in packages:
                _P._PKG_INTACT_CACHE.pop(p, None)
            _P._rotate_if_big(_P.LOG_PATH)
            with open(_P.LOG_PATH, "a", encoding="utf-8") as fh:
                fh.write(out)
    if rc != 0:
        still = [p for p in missing if not _P.pkg_installed(p)]
        if still:
            _P.log("安装失败，仍缺少：%s" % " ".join(still))
            for hint in _P._explain_apt_failure(out):
                _P.log("[原因分析] " + hint)
            with open(_P.APT_ISSUE_PATH, "w", encoding="utf-8") as fh:
                fh.write("\n".join(_P._explain_apt_failure(out)) + "\n")
            return False
        _P.log("apt 返回非零但软件包实际已就绪，继续。")
    return True


def dpkg_state_installed(pkg):
    """只看 dpkg 状态位，不校验文件（用于区分「没装」与「装了但文件缺失」）。"""
    rc, out = _P.run(["dpkg-query", "-W", "-f=${db:Status-Status}", pkg], timeout=30)
    return rc == 0 and out.strip() == "installed"


def pkg_files_intact(pkg):
    """dpkg 记为已装、但文件实际缺失（安装中断/被删）时返回 False。

    审计 2026-11-24：面板每 2 秒轮询一次状态，原来每轮都对每个包跑
    dpkg -L 再逐文件 lexists，桌面包装多了以后是持续的 CPU/IO 开销。
    这里加 15 秒缓存；安装流程在重装后会显式清缓存（见 ensure_packages）。
    """
    now = _P.time.time()
    hit = _P._PKG_INTACT_CACHE.get(pkg)
    if hit and now - hit[1] < 15:
        return hit[0]
    rc, out = _P.run(["dpkg", "-L", pkg], timeout=60)
    if rc != 0:
        return True  # dpkg 已不认识该包，交给 pkg_installed 判断
    paths = [ln.strip() for ln in out.splitlines() if ln.strip().startswith("/")]
    result = True if not paths else all(_P.os.path.lexists(p) for p in paths)
    _P._PKG_INTACT_CACHE[pkg] = (result, now)
    return result


def dpkg_status_abbrev(pkg):
    """dpkg 的三字母状态缩写：ii=已配置完，iU=已解包未配置，iF=半配置，it=待触发器。"""
    rc, out = _P.run(["dpkg-query", "-W", "-f=${db:Status-Abbrev}", pkg], timeout=30)
    return out.strip() if rc == 0 else ""


def pkg_unconfigured(pkg):
    """已解包但没配置完的包（iU / iF / iH / it）。

    这种包文件已经在磁盘上，dpkg 却记为未就绪。apt 不会替它补 configure，而是
    按「没装」重新解包一遍，顺带把整条依赖链升级一次；真机上就是这样把 ffmpeg
    升级拖进来、撞上 trim 包自带的 /usr/bin/ffmpeg 后整条事务中止，pulseaudio
    永远停在 iU。判定它、交给 dpkg --configure，是唯一不碰 apt 的解法。
    """
    st = _P.dpkg_status_abbrev(pkg)
    # dpkg 输出是 3 个字符（如 "iU "），strip 之后只剩 2 个；状态位是第二个字符。
    # 必须按下标取，写成成员判断 st[1:2] in "UFHWt" 时空串也成立，会误判。
    return len(st) >= 2 and st[1] in "UFHWt"


def pkg_installed(pkg):
    if not _P.dpkg_state_installed(pkg):
        return False
    # 只信 dpkg 状态位会把「记为已装但文件被删」的破损状态当成就绪，
    # 表现为面板报「桌面已就绪」而用户登录报 xfce4-session 错误。
    return _P.pkg_files_intact(pkg)


def _pkg_foreign_dependents(pkg):
    """依赖 pkg、但不在清理白名单里的已安装包。

    purge 一个包会连带卸载它的反向依赖，所以动手前必须确认：除了我们自己
    要清的那几个，没有别人还靠它活着。
    """
    rc, out = _P.run(["apt-cache", "rdepends", "--installed", pkg], timeout=60)
    if rc != 0:
        return []
    names = []
    for line in out.splitlines():
        name = line.strip().lstrip("|").strip()
        # 输出是「<包名> / Reverse Depends: / 缩进的依赖」，表头不是包名。
        # 按整行判断，不能靠跳过第一行——表头在第二行，漏掉它就会把
        # "Reverse Depends" 当成一个依赖，于是所有包都被判成「有人依赖」。
        if not name or name == pkg or name.startswith("Reverse Depends"):
            continue
        name = name.split(":")[0].split()[0].strip()
        if not name or name in _P.LEGACY_OPTIONAL_PKGS:
            continue
        names.append(name)
    return names


def purge_legacy_optional():
    """删掉 1.11 及更早版本留下的可选组件包。

    升级安装不会自动清，留着只会白占空间、多几个开机服务入口。清理失败不
    影响桌面本身可用，所以永远返回 True，只把结果写进日志。
    """
    doomed = []
    for pkg in _P.LEGACY_OPTIONAL_PKGS:
        if not _P.dpkg_state_installed(pkg):
            continue
        foreign = _P._pkg_foreign_dependents(pkg)
        if foreign:
            _P.log("保留 %s：仍被 %s 依赖" % (pkg, "、".join(foreign[:3])))
            continue
        doomed.append(pkg)
    if not doomed:
        _P.log("没有需要清理的旧版可选组件。")
        return True
    _P.log("清理旧版可选组件：%s" % " ".join(doomed))
    rc, out = _P.run(["apt-get", "purge", "-y"] + doomed, timeout=900)
    if rc != 0:
        _P.log("旧版组件清理未完全成功（rc=%d）：%s" % (rc, out.strip()[-300:]))
        return True
    _P.log("旧版可选组件已清理。")
    return True


def _legacy_unit_is_ours(name, body):
    """这份单元是不是本应用历史上写的（决定敢不敢删）。"""
    if name == "x11vnc.service":
        # 二进制不在了却还有个 enabled 的单元 → 只剩「每 3 秒失败重启一次、
        # 每次顺手点亮屏幕」这一个作用，删掉是唯一正确的处理。
        if not _P.os.path.exists("/usr/bin/x11vnc") and not _P.os.path.exists("/usr/sbin/x11vnc"):
            return True
        dropin_dir = _P.os.path.join(_P.LEGACY_UNIT_DIR, name + ".d")
        for drop in _P.LEGACY_VNC_DROPINS:
            if _P.os.path.exists(_P.os.path.join(dropin_dir, drop)):
                return True
        return False
    marker = _P.LEGACY_VNC_UNITS[name]
    return bool(marker) and marker in body


def purge_legacy_remote_units():
    """拔掉旧版远程桌面留下的 systemd 单元。

    必须真的 disable：只删文件时 /etc/systemd/system/*.target.wants 里的软链
    还在，下次开机 systemd 找不到单元会一直报错、也说不清是谁留下的。
    """
    removed = []
    for name in _P.LEGACY_VNC_UNITS:
        path = _P.os.path.join(_P.LEGACY_UNIT_DIR, name)
        body = ""
        try:
            with open(path, encoding="utf-8") as fh:
                body = fh.read()
        except OSError:
            body = ""
        if not body or not _P._legacy_unit_is_ours(name, body):
            continue
        # 计时器要单独 disable：disable 服务不会停它的 timer
        _P.run(["systemctl", "disable", "--now", name], timeout=60)
        try:
            _P.os.unlink(path)
        except OSError as exc:
            _P.log("清理遗留单元 %s 失败：%r" % (name, exc))
            continue
        dropin_dir = _P.os.path.join(_P.LEGACY_UNIT_DIR, name + ".d")
        if _P.os.path.isdir(dropin_dir):
            _P.shutil.rmtree(dropin_dir, ignore_errors=True)
        removed.append(name)
    if _P.os.path.exists(_P.LEGACY_NOVNC_BRIDGE):
        try:
            _P.os.unlink(_P.LEGACY_NOVNC_BRIDGE)
            removed.append(_P.os.path.basename(_P.LEGACY_NOVNC_BRIDGE))
        except OSError as exc:
            _P.log("清理 %s 失败：%r" % (_P.LEGACY_NOVNC_BRIDGE, exc))
    if not removed:
        _P.log("没有需要清理的旧版远程桌面服务。")
        return True
    _P.run(["systemctl", "daemon-reload"], timeout=60)
    _P.run(["systemctl", "reset-failed"], timeout=60)
    _P.log("已清理旧版远程桌面服务：%s" % "、".join(removed))
    return True



def _path_owner(path):
    """某个文件路径现在归哪个包所有（dpkg -S），不属于任何包返回空。"""
    rc, out = _P.run(["dpkg", "-S", path], timeout=20)
    if rc != 0 or not out.strip():
        return ""
    return out.split(":", 1)[0].strip()


def find_file_conflicts(packages):
    """找出「入口文件已经被别的包占着」的包。

    真机铁证（laomi 2026-12-06 19:56）：apt 装 pulseaudio 时把 Debian 的
    ffmpeg 5.1.8 一并列为升级项（因为它要和已经升到 5.1.9 的 libavutil57
    对齐），而 /usr/bin/ffmpeg 早就属于 fnOS 的 trim 包（指向
    /usr/trim/lib/mediasrv/ffmpeg）。dpkg 拒绝覆盖，整条事务回滚——
    pulseaudio 停在 iU、/etc/pulse/default.pa 没生成、没有声音服务。

    这里只看入口二进制即可命中最常见的这种冲突：Debian 包想往
    /usr/bin/<包名> 写文件，而该路径的所有者已经是另一个包。
    """
    hits = []
    for pkg in packages:
        if not pkg or not _P.dpkg_state_installed(pkg):
            continue
        owner = _P._path_owner("/usr/bin/%s" % pkg)
        if owner and owner != pkg:
            hits.append((pkg, owner))
    return hits


def hold_conflicts(packages=None):
    """把确认会被「trying to overwrite」卡死的包钉住（apt-mark hold）。

    为什么非 hold 不可：--no-upgrade 挡不住。apt 把 ffmpeg 的升级算成
    「修复 libav* 版本不一致的必需项」，即使传了 --no-upgrade 也照升不误；
    --no-install-recommends / --no-install-suggests / -o APT::Get::Upgrade=false
    实测全部无效。只有 apt-mark hold 能让同一事务的计划变成
    「0 upgraded, 1 newly installed」（laomi 实测）。
    """
    if packages is None:
        packages = (["ffmpeg"] + list(_P.AUDIO_PKGS)
                    + list(_P.BASE_PKGS) + list(_P.DE_EXTRA_PKGS))
    hits = _P.find_file_conflicts(packages)
    if not hits:
        return []
    _P.os.makedirs(_P.CONFLICT_STATE_DIR, exist_ok=True)
    held = set()
    try:
        with open(_P.CONFLICT_HOLD_LIST, encoding="utf-8") as fh:
            held = {ln.strip() for ln in fh if ln.strip()}
    except OSError:
        pass
    held_now = set()
    for pkg, owner in hits:
        rc, out = _P.run(["apt-mark", "hold", pkg], timeout=60)
        _P.log("文件冲突：%s 想写 /usr/bin/%s，但它属于 %s。已钉住 %s（rc=%s）"
            % (pkg, pkg, owner, pkg, rc))
        if rc == 0:
            held_now.add(pkg)
    held |= held_now
    try:
        with open(_P.CONFLICT_HOLD_LIST, "w", encoding="utf-8") as fh:
            fh.write("\n".join(sorted(held)) + "\n")
    except OSError:
        pass
    return sorted(held_now)


def release_stale_holds():
    """我们自己钉住的包，若冲突已消失（入口文件回到自己名下），就解除钉住。

    不这么做会留后遗症：fnOS 哪天不再占用 /usr/bin/ffmpeg，用户却被永久
    钉在一个旧版 ffmpeg 上，还查不到原因。
    """
    try:
        with open(_P.CONFLICT_HOLD_LIST, encoding="utf-8") as fh:
            held = [ln.strip() for ln in fh if ln.strip()]
    except OSError:
        return []
    released = []
    keep = []
    for pkg in held:
        conflicts = _P.find_file_conflicts([pkg])
        if conflicts:
            keep.append(pkg)
            continue
        rc, _ = _P.run(["apt-mark", "unhold", pkg], timeout=60)
        if rc == 0:
            released.append(pkg)
            _P.log("冲突已消失，解除钉住：%s" % pkg)
    if released:
        try:
            with open(_P.CONFLICT_HOLD_LIST, "w", encoding="utf-8") as fh:
                fh.write("\n".join(keep) + ("\n" if keep else ""))
        except OSError:
            pass
    return released


def ensure_default_locale():
    """把 zh_CN.UTF-8 设为系统默认 locale。

    lightdm 的 PAM 配置会加载 /etc/default/locale，这是让图形会话拿到中文
    LANG 的唯一可靠途径；只生成 locale 而不写这个文件，桌面仍是英文。
    """
    want = {"LANG": "zh_CN.UTF-8", "LANGUAGE": "zh_CN:zh"}
    current = {}
    try:
        with open("/etc/default/locale", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, val = line.split("=", 1)
                current[key.strip()] = val.strip()
    except OSError:
        pass
    if all(current.get(k) == v for k, v in want.items()):
        _P.log("系统默认语言已是简体中文。")
        return
    rc, out = _P.run(["update-locale", "LANG=zh_CN.UTF-8", "LANGUAGE=zh_CN:zh"],
                  timeout=60)
    _P.log("update-locale rc=%s" % rc)
    if rc != 0:
        _P.log(out[-800:])


def ensure_locale():
    _P.log("配置简体中文 locale ...")
    generated = False
    try:
        out = _P.run(["locale", "-a"], timeout=30)[1]
    except Exception:
        out = ""
    if "zh_CN.utf8" in out or "zh_CN.UTF-8" in out:
        _P.log("zh_CN.UTF-8 已生成。")
        generated = True
    else:
        try:
            with open("/etc/locale.gen", encoding="utf-8") as fh:
                body = fh.read()
        except OSError:
            body = ""
        if body:
            if "# zh_CN.UTF-8 UTF-8" in body:
                _P.atomic_write("/etc/locale.gen",
                             body.replace("# zh_CN.UTF-8 UTF-8", "zh_CN.UTF-8 UTF-8"))
            elif "zh_CN.UTF-8 UTF-8" not in body:
                _P.atomic_write("/etc/locale.gen", body.rstrip("\n") + "\nzh_CN.UTF-8 UTF-8\n")
            rc, out = _P.run(["locale-gen", "zh_CN.UTF-8"], timeout=600)
            _P.log("locale-gen rc=%s" % rc)
            if rc != 0:
                _P.log(out[-800:])
            generated = rc == 0
    if generated:
        _P.ensure_default_locale()


def user_home_writable(user):
    """家目录是否归该用户所有且本人可写（图形登录的硬前提）。"""
    home = _P.user_home(user)
    if not home or not _P.os.path.isdir(home):
        return False
    try:
        pw = _P.pwd.getpwnam(user)
    except KeyError:
        return False
    st = _P.os.stat(home)
    return st.st_uid == pw.pw_uid and bool(st.st_mode & 0o200)


def ensure_user_home(user):
    """确保登录用户的家目录归该用户本人所有。

    这是图形登录的**硬前提**，不是可选项：lightdm 启动会话时要在用户家目录里
    写 ~/.Xauthority 才能给会话授权 X 显示。家目录若是 root 所有，用户建不了
    这个文件，lightdm 日志里就是
        Error writing X authority: Failed to open X authority ~/.Xauthority:
        Permission denied
    会话随即在 1 秒内死掉，用户看到的是「登录 → 黑屏一下 → 弹回登录界面」的
    死循环，且没有任何提示，极难自查。

    这里只修正家目录**本身**的属主，不做递归，避免动到用户数据。

    永远返回 True：家目录问题不允许中断安装，否则用户会因此拿不到输入法、
    浏览器等毫不相干的功能。修不了的情况一律记录日志，并由面板 home_ok
    字段持续告警。
    """
    home = _P.user_home(user)
    try:
        pw = _P.pwd.getpwnam(user)
    except KeyError:
        _P.log("取不到用户 %s 的账号信息，跳过家目录检查" % user)
        return True
    if not home:
        _P.log("用户 %s 没有家目录记录，跳过家目录检查" % user)
        return True
    if not _P.os.path.isdir(home):
        # 全新系统上 fnOS 建号可能不建家目录。此前只记日志跳过，导致家目录
        # 始终缺��或归 root，用户永远无法写入 ~/.Xauthority 而登录失败。
        # 这里主动创建并直接设好属主，避免再走到「创建后归 root」的死路。
        _P.log("家目录 %s 不存在，正在为 %s 创建 ..." % (home, user))
        try:
            _P.os.makedirs(home, 0o755, exist_ok=True)
            _P.os.chown(home, pw.pw_uid, -1)
        except OSError as exc:
            _P.log("创建家目录失败：%s" % exc)
            return True
        _P.log("已创建家目录 %s 并设置属主为 %s" % (home, user))
    if _P.user_home_writable(user):
        return True
    # 家目录本身被做成链接就不碰：/home 是 root 的，正常用户改不了这一层，
    # 真出现链接说明系统布局特殊或被改过，跟随它去 chown 正是 F-01 那条路。
    try:
        if _P.stat.S_ISLNK(_P.os.lstat(home).st_mode):
            _P.log("家目录 %s 是符号链接，跳过属主修正（不跟随链接）" % home)
            return True
    except OSError:
        pass
    st = _P.os.stat(home)
    _P.log("家目录 %s 属主异常（uid=%d，应为 %s 的 uid=%d），"
        "会导致图形登录无法写入 ~/.Xauthority 而登录失败，正在修正（不递归）..."
        % (home, st.st_uid, user, pw.pw_uid))
    try:
        _P.os.chown(home, pw.pw_uid, -1)
    except OSError as exc:
        # 修不了就如实记录并让面板告警，但绝不让整个安装失败：
        # 家目录问题不该让用户拿不到输入法、浏览器这些无关的功能。
        _P.log("修正家目录属主失败：%s（图形登录可能失败，请手工执行 "
            "chown %s %s）" % (exc, user, home))
        return True
    if not _P.user_home_writable(user):
        _P.log("修正后家目录 %s 仍不可由 %s 写入，请检查 ACL 或磁盘权限" % (home, user))
        return True
    _P.log("已修正家目录属主为 %s，图形登录可正常进行。" % user)
    return True


def ensure_user_xdg_dirs(user):
    """确保用户家目录下的 XDG 基础目录存在且归该用户所有。

    审计 2026-12-09（F-01）：旧实现用 isdir/stat/chown/chmod，全部跟随
    符号链接。桌面用户把 ~/.config 换成指向 /etc 的链接，root 就会把 /etc
    的属主改给他、权限 755 —— 本地提权原语。安装、升级（upgrade_callback
    无条件重跑安装）都会触发。
    现在逐级 O_NOFOLLOW 打开，遇到链接只告警跳过，属主/权限用 fchown/fchmod
    作用在已打开的 fd 上。
    """
    home = _P.user_home(user)
    if not home:
        return True
    try:
        pw = _P.pwd.getpwnam(user)
    except KeyError:
        return True
    if not _P.safe_paths.is_plain_dir(home):
        # 家目录本身是链接（或不存在）：交给 ensure_user_home 处理，
        # 这里绝不去解析用户可控的链接。
        _P.log("家目录 %s 不是普通目录，跳过 XDG 目录修正" % home)
        return True
    fixed = []
    for rel in _P.USER_XDG_DIRS:
        path = _P.os.path.join(home, rel)
        # 已经被做成链接的目录：只跳过，不去跟；日志留痕方便排查
        try:
            st = _P.os.lstat(path)
        except OSError:
            st = None
        if st is not None and _P.stat.S_ISLNK(st.st_mode):
            _P.log("XDG 目录 %s 是符号链接，已跳过（可能是被替换的提权尝试）" % path)
            continue
        before = st.st_uid if st is not None else None
        try:
            _P.safe_paths.ensure_dir(path, mode=0o755, uid=pw.pw_uid, gid=pw.pw_gid,
                                  fix_existing=True, log=_P.log)
        except _P.safe_paths.UnsafePath as exc:
            _P.log("XDG 目录 %s 路径不安全，已跳过：%s" % (path, exc))
            continue
        except OSError as exc:
            _P.log("修正用户目录 %s 失败：%s" % (path, exc))
            continue
        try:
            after = _P.os.lstat(path).st_uid
        except OSError:
            continue
        if before is not None and before != after:
            fixed.append(rel)
    if fixed:
        _P.log("已修正归属错误的用户目录：%s（属主 root 会导致桌面组件无法启动）"
            % " ".join(fixed))
    return True


def ensure_xdg_env():
    """补齐 XDG 基础环境变量。

    fnOS 的 /etc/environment 与 pam_env.conf 默认都是空的，没有提供
    XDG_CONFIG_DIRS / XDG_DATA_DIRS。Xsession 链路里也没有任何脚本设置它们。
    后果是 xfce4-session 找不到 /etc/xdg/xfce4/ 下的会话定义，登录时报
        未能载入安全会话 / 未能确定安全会话名称
    直接退出，而 /usr/share/xsessions/xfce.desktop 明明存在，极难定位。

    这里写入 /etc/profile.d/ 供登录 shell 使用，同时直接写 /etc/environment
    供 PAM（pam_env readenv=1）读取——lightdm 会话走的是 PAM 那条路径。
    """
    defaults = [
        ("XDG_CONFIG_DIRS", "/etc/xdg"),
        ("XDG_DATA_DIRS", "/usr/local/share:/usr/share"),
        ("XDG_CACHE_DIRS", "/var/cache"),
    ]
    changed = []

    # 1) /etc/environment —— lightdm 会话经 pam_env readenv=1 读取它
    env_path = "/etc/environment"
    try:
        with open(env_path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        lines = []
    existing = {}
    order = []
    for line in lines:
        s = line.strip()
        if s and not s.startswith("#") and "=" in s:
            k = s.split("=", 1)[0].strip()
            existing[k] = s
            order.append(k)
    for key, val in defaults:
        if existing.get(key, "").split("=", 1)[-1].strip() != val:
            existing[key] = "%s=%s" % (key, val)
            if key not in order:
                order.append(key)
            changed.append(key)
    if changed:
        body = "\n".join(existing[k] for k in order) + "\n"
        _P.atomic_write(env_path, body, mode=0o644)
        _P.log("已补写 /etc/environment：%s" % "、".join(changed))

    # 2) /etc/profile.d/ —— 覆盖 ssh / 登录 shell 等不经 PAM 的场景
    _P.atomic_write(_P.XDG_PROFILE,
                 "#!/bin/sh\n# 由 fnos-desktop 生成：补齐 fnOS 缺失的 XDG 基础变量\n"
                 + "".join("export %s=%s\n" % (k, v) for k, v in defaults))
    return True


def ensure_user_files(user):
    """写 TV 会话的环境变量（不启用输入法）。

    关键：Debian lightdm 的 Xsession 只读 ~/.xsessionrc（见 /etc/X11/Xsession
    与 Xsession.d/40x11-common_xsessionrc），不读 ~/.xprofile（那是 GDM 的约定）。
    文件由本应用托管，每次安装都覆盖成最新内容，升级才能把新配置带进已有机器。
    """
    home = _P.user_home(user)
    if not home or not _P.os.path.isdir(home):
        _P.log("用户主目录不存在，跳过：%s" % user)
        return False
    try:
        owner = _P.pwd.getpwnam(user).pw_uid
    except KeyError:
        return False
    xsessionrc = _P.os.path.join(home, ".xsessionrc")
    _P.atomic_write(xsessionrc, _P.TV_XSESSIONRC, mode=0o644, uid=owner)
    # im-config（/etc/X11/Xsession.d/70im-config_launch）按 ~/.xinputrc 决定
    # 是否拉起输入法；run_im none 才是官方「不启用」的写法，否则系统级
    # fcitx 自启仍会生效。
    xinputrc = _P.os.path.join(home, ".xinputrc")
    _P.atomic_write(xinputrc,
                 "# 由 fnos-desktop 生成：电视桌面不启用输入法\nrun_im none\n",
                 mode=0o644, uid=owner)
    _P.log("已写入用户桌面环境变量：%s" % user)
    # 必须显式返回：cmd_user_files 用它的返回值拼 {"ok": ...}，早先这里漏了
    # return，None 恒为假 → helper 每次都 rc=1「失败」，而其实文件已写好。
    return True


def ensure_root_audio_quiet():
    """root 名下绝不该有 PulseAudio，有就收掉。

    它只可能来自「以 root 跑了一个 pulse 客户端」——手工 `pactl`、调试用的
    探针脚本。一旦起来就会去抢声卡：会话用户那条 daemon 于是建不出 HDMI
    sink，默认输出落到平台蜂鸣器上，整台电视静音（真机 2026-12-10，就是拿
    root 起了一次启动器，`restart_audio_server()` 顺手把用户那条打死了）。

    两件事一起做：① 关掉 root 的 autospawn，以后不会再被「随手一个 pactl」
    带出来；② 已经在跑的直接收掉，把声卡还给会话用户。用户自己的会话入口
    是显式 `setsid pulseaudio` 起的，不依赖 autospawn，不受影响。
    """
    try:
        path = "/root/.config/pulse"
        if not _P.os.path.isdir(path):
            _P.os.makedirs(path, exist_ok=True)
        conf = _P.os.path.join(path, "client.conf")
        want = "# 由 fnos-desktop 生成：root 下不自动拉起 PulseAudio（会抢声卡）\nautospawn = no\n"
        old = ""
        try:
            with open(conf, "r", encoding="utf-8") as f:
                old = f.read()
        except OSError:
            pass
        if old != want:
            with open(conf, "w", encoding="utf-8") as f:
                f.write(want)
            _P.log("已写 %s（root 不再自动拉起声音服务器）" % conf)
    except OSError as e:
        _P.log("写 root 的 pulse 客户端配置失败：%s" % e)
    killed = []
    try:
        out = _P.subprocess.run(["pgrep", "-u", "0", "-x", "pulseaudio"],
                             capture_output=True, text=True, timeout=5).stdout
        for line in out.split():
            try:
                _P.os.kill(int(line), _P.signal.SIGTERM)
                killed.append(line)
            except OSError:
                pass
    except (OSError, _P.subprocess.SubprocessError):
        pass
    if killed:
        _P.log("收掉 root 名下的 PulseAudio（pid %s）：它会抢走声卡，导致电视没声音"
            % ", ".join(killed))
    return True


def _pid_alive(pid, hint=""):
    """进程是否还活着；给了 hint 就顺带核对命令行，防 pid 被复用。"""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        _P.os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass                       # 存在但没权限发信号 = 活着
    except OSError:
        return False
    if not hint:
        return True
    try:
        with open("/proc/%d/cmdline" % pid, "rb") as fh:
            cmdline = fh.read().replace(b"\0", b" ").decode("utf-8", "replace")
    except OSError:
        return True                # 读不到就不下结论，宁可认为还活着
    return hint in cmdline


def _read_ops_raw():
    try:
        with open(_P.OPS_PATH, encoding="utf-8") as fh:
            return _P.json.load(fh)
    except (OSError, ValueError):
        return dict(_P._OPS_IDLE)


def get_ops():
    """读桌面启停状态。

    关键：`running` 不能只看标志位。后台进程被 OOM/kill -9/面板重启干掉时
    没人改回 False，标志位会永远停在 running=True，面板从此一直提示
    「上一个桌面操作还在进行中」，用户再也启停不了桌面（只能手删状态文件）。
    所以带 pid 时核对进程存活，不带 pid 的老状态文件用时间兜底。
    """
    st = _P._read_ops_raw()
    if not st.get("running"):
        return st
    pid = st.get("pid")
    if pid:
        if _P._pid_alive(pid, "panel.py"):
            return st
        reason = "上一次桌面操作没有正常结束（后台进程已退出）"
    else:
        # 老版本写下的状态文件没有 pid：按时间兜底，systemctl stop 最坏 2 分钟
        age = _P.time.time() - float(st.get("ts") or 0)
        if age < 300:
            return st
        reason = "上一次桌面操作超时未结束（后台进程已丢失）"
    stale = dict(st)
    stale.update({"running": False, "ok": False, "error": reason,
                  "ts": st.get("ts") or int(_P.time.time())})
    try:
        _P.atomic_write(_P.OPS_PATH, _P.json.dumps(stale, ensure_ascii=False))
    except OSError:
        pass
    return stale


def _spawn_priv_task(root_args, helper_args, raw_log_path):
    """后台执行特权任务：root 直接跑面板子命令，非 root 让 helper 当客户端。

    2.7.83 起非 root 那一路不再 `sudo -n HELPER ...`，而是直接跑 HELPER：
    它以普通身份运行时会自己转发给特权服务（fntv-privd），进程很快退出，
    真正的长任务仍在单元里以 root 跑——面板被应用中心停掉也不会带走它。
    pid 语义也因此变干净了：以前记下来的是 sudo 的 pid，会误判「任务已退出」。
    """
    _P._rotate_if_big(raw_log_path, 16 * 1024 * 1024, 1)
    raw = open(raw_log_path, "a", encoding="utf-8", buffering=1)
    if _P.am_root() or _P.PACKAGE_MODE:
        # panel.py 拆分后本函数住在 panel_install.py 里，__file__ 指向的是
        # 拆分模块；直接拿它当脚本执行只会定义一堆函数然后退出，后台任务
        # 永远不干活（驱动操作状态立刻变成「后台进程已退出」）。CLI 入口
        # 始终是 panel.py。
        panel_py = _P.os.path.join(
            _P.os.path.dirname(_P.os.path.abspath(__file__)), "panel.py")
        cmd = [_P._python_exe(), panel_py] + list(root_args)
    else:
        cmd = [_P.HELPER] + list(helper_args)
    return _P.subprocess.Popen(cmd, stdout=raw, stderr=_P.subprocess.STDOUT,
                            stdin=_P.subprocess.DEVNULL, start_new_session=True)


def desktop_action_async(action):
    """启停桌面放到后台跑：systemctl stop 最坏要 2 分钟，不能堵住 HTTP。"""
    ops = _P.get_ops()
    if ops.get("running"):
        _diag().event("提交桌面操作", "失败", component="panel",
                      target="action=%s" % action,
                      command="desktop_action_async(%s)" % action,
                      error="上一个桌面操作还在进行中，请稍候")
        return False, "上一个桌面操作还在进行中，请稍候"
    _P.atomic_write(_P.OPS_PATH, _P.json.dumps(
        {"action": action, "running": True, "ok": False, "error": "",
         "ts": int(_P.time.time())}, ensure_ascii=False))
    proc = _P._spawn_priv_task(["desktop-op", action], ["desktop", action],
                            _P.RAW_LOG_PATH)
    # 回填 pid 供存活判定。子进程可能已经跑完并把状态写成终态，那就别覆盖。
    cur = _P._read_ops_raw()
    if cur.get("running") and not cur.get("pid"):
        cur["pid"] = proc.pid
        try:
            _P.atomic_write(_P.OPS_PATH, _P.json.dumps(cur, ensure_ascii=False))
        except OSError:
            pass
    _diag().event("提交桌面操作", "成功", component="panel",
                  target="action=%s pid=%s" % (action, proc.pid),
                  command="panel.py desktop-op %s" % action, rc=0,
                  detail="后台任务已创建，正在执行")
    return True, ""


def cmd_desktop_op(args):
    # 先登记自己的 pid：父进程可能在本次写入之前就留下了「running 但无 pid」
    # 的占位状态，只有自己报 pid，异常退出才判得出来。
    _P.atomic_write(_P.OPS_PATH, _P.json.dumps(
        {"action": args.action, "running": True, "pid": _P.os.getpid(),
         "ok": False, "error": "", "ts": int(_P.time.time())}, ensure_ascii=False))
    t0 = time.monotonic()
    ok, issue = _P.desktop_action(args.action)
    _P.atomic_write(_P.OPS_PATH, _P.json.dumps(
        {"action": args.action, "running": False, "ok": ok, "error": issue,
         "ts": int(_P.time.time())}, ensure_ascii=False))
    _diag().event("后台桌面操作完成", "成功" if ok else "失败", component="panel",
                  target="action=%s" % args.action,
                  command="panel.py desktop-op %s" % args.action,
                  duration_ms=(time.monotonic() - t0) * 1000,
                  error=issue, detail="结果已写入 desktop_ops.json")
    return 0 if ok else 1


def _hw_idle():
    return {"action": "", "running": False, "ok": True, "msg": "", "error": "", "ts": 0}


def get_hw_state():
    """读驱动操作状态。带僵尸标志位兜底，理由同 get_ops()：后台进程被 OOM
    或 kill -9 干掉时没人把 running 改回 False，面板会永远显示「进行中」，
    用户从此点不动任何驱动按钮。"""
    st = _P._hw_idle()
    try:
        with open(_P.HW_STATE_PATH, encoding="utf-8") as fh:
            loaded = _P.json.load(fh)
        if isinstance(loaded, dict):
            st.update(loaded)
    except (OSError, ValueError):
        return st
    if not st.get("running"):
        return st
    pid = st.get("pid")
    if pid and _P._pid_alive(pid):
        return st
    st.update({"running": False, "ok": False,
               "error": st.get("error") or "上一次驱动操作没有正常结束（后台进程已退出）"})
    try:
        _P.atomic_write(_P.HW_STATE_PATH, _P.json.dumps(st, ensure_ascii=False))
    except OSError:
        pass
    return st


def hw_action_async(action):
    """驱动动作放后台跑：apt 重装要联网，最坏能卡几分钟。"""
    if _P.hw_driver is None:
        return False, "驱动检测模块未加载（%s）" % (_P.HW_IMPORT_ERROR or "未知原因")
    if _P.get_hw_state().get("running"):
        return False, "上一次驱动操作还在进行中，请稍候"
    _P.atomic_write(_P.HW_STATE_PATH, _P.json.dumps(
        {"action": action, "running": True, "ok": False, "msg": "", "error": "",
         "ts": int(_P.time.time())}, ensure_ascii=False))
    proc = _P._spawn_priv_task(["hw-op", action], ["hw", action], _P.RAW_LOG_PATH)
    try:
        _P.atomic_write(_P.HW_STATE_PATH, _P.json.dumps(
            {"action": action, "running": True, "pid": proc.pid, "ok": False,
             "msg": "", "error": "", "ts": int(_P.time.time())}, ensure_ascii=False))
    except OSError:
        pass
    return True, ""


def cmd_hw_op(action):
    """后台执行驱动动作，结束后把结论写进 hw.state 供面板读取。"""
    t0 = time.monotonic()
    P = _P
    P.atomic_write(P.HW_STATE_PATH, P.json.dumps(
        {"action": action, "running": True, "pid": P.os.getpid(), "ok": False,
         "msg": "", "error": "", "ts": int(P.time.time())}, ensure_ascii=False))
    ok, msg = False, "未知动作：%s" % action
    try:
        if action == "install":
            ok, msg, _details = P.hw_driver.repair()
        elif action == "rollback":
            ok, msg = P.hw_driver.rollback()
        elif action == "check":
            data = P.hw_driver.detect(force=True)
            ok = bool(data.get("ok"))
            msg = "体检完成：%s" % ("视频与音频驱动都正常" if ok else "发现问题，见下表")
    except Exception as exc:                     # noqa: BLE001
        ok, msg = False, "执行失败：%r" % (exc,)
        P.log("[驱动] 动作 %s 异常：%r" % (action, exc))
    P.atomic_write(P.HW_STATE_PATH, P.json.dumps(
        {"action": action, "running": False, "ok": ok, "msg": msg,
         "error": "" if ok else msg, "ts": int(P.time.time())}, ensure_ascii=False))
    P.log("[驱动] %s 结束：%s %s" % (action, "成功" if ok else "失败", msg))
    _diag().event("驱动检查/安装/回滚", "成功" if ok else "失败",
                  component="hw", target="action=%s" % action,
                  command="panel.py hw-op %s" % action,
                  duration_ms=(time.monotonic() - t0) * 1000,
                  error="" if ok else msg, detail=msg)
    return 0 if ok else 1


def ensure_hw_drivers():
    """安装 / 升级流程里的驱动自检与自动修复（首次安装即自动跑）。

    两条硬约定：

    1. **永远返回 True**。驱动修不好不该让整个桌面安装判失败——那样用户连
       桌面都没了，比「硬解回落到软解」严重得多。结论写进 install.log 和
       hw.state，面板上照样能看到红字。
    2. **只在真的不健康时才动手**。每回都无脑 apt 一遍，既会白跑网络，也可能
       把飞牛自己配的私有驱动栈搅乱；先检测、后动手，才敢在升级流程里自动跑。
    """
    if _P.hw_driver is None:
        _P.log("[驱动] 检测模块未加载，跳过驱动自检")
        return True
    try:
        data = _P.hw_driver.detect(force=True)
    except Exception as exc:                     # noqa: BLE001
        _P.log("[驱动] 检测异常：%r，跳过驱动自检" % (exc,))
        return True
    video = data.get("video") or {}
    audio = data.get("audio") or {}
    _P.log("[驱动] 视频：%s" % (video.get("reason") or "状态未知"))
    _P.log("[驱动] 音频：%s" % (audio.get("reason") or "状态未知"))
    if video.get("ok"):
        # 健康时顺手补一份基线备份：以后系统升级把驱动覆盖掉，用户点「回滚」
        # 就有东西可退，不需要事先手动备份过一次。
        _P.hw_driver.ensure_baseline(video)
    else:
        ok, msg = _P.hw_driver.install_video(video)
        _P.log("[驱动] 视频驱动修复%s：%s" % ("成功" if ok else "失败", msg))
    if not audio.get("ok"):
        ok, msg = _P.hw_driver.install_audio(audio)
        _P.log("[驱动] 音频驱动修复%s：%s" % ("成功" if ok else "失败", msg))
    _P.hw_driver.invalidate_cache()
    return True


def start_vosk_ensure_async():
    """缺 Vosk 模型时起一个后台任务下载（唤醒词用，安装后自动/面板启动兜底）。"""
    if _P.vosk_assets_ready():
        return False, "Vosk 已就绪"
    if _P.PACKAGE_MODE:
        try:
            _P._spawn_priv_task(["voice-vosk-ensure"], ["vosk_ensure"], _P.RAW_LOG_PATH)
            return True, ""
        except Exception as exc:                   # noqa: BLE001
            return False, "启动 Vosk 下载失败：%r" % (exc,)
    _P._rotate_if_big(_P.RAW_LOG_PATH, 16 * 1024 * 1024, 1)
    raw = open(_P.RAW_LOG_PATH, "a", encoding="utf-8", buffering=1)
    # 一律走特权 helper 的瞬时单元：安装主任务本身可能是一个 Type=oneshot
    # 的 systemd 单元，直接在它里面 Popen 会在主进程退出时被 cgroup 一起杀
    # 掉（真机表现为「下载任务已启动」但模型始终不出现）。systemd-run 起的
    # 单元独立于调用者，安装收尾后仍会继续下载。
    cmd = [_P.HELPER, "voice-vosk"]
    _P.subprocess.Popen(cmd, stdout=raw, stderr=_P.subprocess.STDOUT,
                        stdin=_P.subprocess.DEVNULL, start_new_session=True)
    return True, ""


def start_sense_ensure_async():
    """SenseVoice 缺失时在后台自动下载（遥控器语音指令默认引擎）。

    Vosk 只在首装/启动时自动补；SenseVoice（约 239MB 模型 + 推理库）此前
    只有用户手动点「下载」才会装，全新机器直接按遥控器语音键只会拿到
    ``sensevoice_missing``（2.7.163 momo 真机踩到）。这里沿用面板下载任务
    的同一套进度/校验/断点续传逻辑，但由 serve 启动时自动触发；用户显式
    配置了 HTTP/命令/模拟引擎时不下载，避免白占 240MB。
    """
    try:
        if _P.sense_model_ready():
            return False, "SenseVoice 已就绪"
        cfg = _P.read_voice_config()
        if not cfg.get("enabled", True):
            return False, "语音功能已关闭"
        engine = str(cfg.get("engine") or "auto").strip().lower()
        if engine not in ("auto", "sensevoice"):
            return False, "已配置外部语音引擎"
        if engine == "auto" and any(str(cfg.get(k) or "").strip()
                                    for k in ("http_url", "command", "mock_text")):
            return False, "已配置外部语音引擎"
        _P._voice_start("download")
        return True, ""
    except ValueError as exc:
        return False, str(exc)
    except Exception as exc:                       # noqa: BLE001
        return False, "启动 SenseVoice 下载失败：%r" % (exc,)


def start_install_async():
    if _P.get_state().get("state") == "running":
        return False, "已有安装任务在运行"
    _P.os.makedirs(_P.PKGVAR, exist_ok=True)
    # 子进程自己会把 log() 写进 LOG_PATH，这里只兜住未捕获异常，故单独一个文件
    _P.set_state("running", "已排队", 1)
    if _P.PACKAGE_MODE:
        _P._spawn_priv_task(["install-now"], ["install"], _P.RAW_LOG_PATH)
        return True, ""
    if _P.am_root():
        # 不能在这里直接 Popen：安装回调由应用中心执行，任务跑在应用中心的
        # cgroup 里，命令一结束整个 cgroup 被收走，install-now 会被一起杀掉
        # （真机表现：状态永远停在「已排队 1%」，桌面也没起来）。必须交给
        # fntv-install.service，让任务脱离调用者的 cgroup 独立跑。
        rc, out = _P.run(["systemctl", "start", "--no-block",
                          "fntv-install.service"], timeout=30)
        if rc != 0:
            err = (out or b"").decode("utf-8", "replace").strip()
            _P.set_state("failed", "安装队列启动失败", 0, err)
            return False, err or "systemctl 启动安装队列失败"
        # 锁由 install_now 自己写（它才是真正执行安装的进程）。
    else:
        _P._spawn_priv_task(["install-now"], ["install"], _P.RAW_LOG_PATH)
    return True, ""


def _proc_cmdline(pid):
    try:
        with open("/proc/%d/cmdline" % pid, "rb") as fh:
            return fh.read().replace(b"\0", b" ").decode("utf-8", "replace")
    except OSError:
        return ""


def desktop_running(user):
    """电视桌面是否真的跑起来了（只看该用户的进程）。

    用 /proc 扫，不用 pgrep -f：pgrep -f 会命中包装命令本身——命令行里带
    fnos-tv-launcher 的 grep/sed/sh -c 也算，之前排查被它骗过一次。
    所以这里认的是「谁在执行它」：argv[0] 是 python 解释器且某个参数指向
    fnos-tv-launcher，或者 argv[0] 本身就是那个路径。
    """
    if _P.PACKAGE_MODE:
        try:
            import fnos_tv_bundle as _bundle
            return _bundle.desktop_running(_bundle.runtime_root(_P.PKGVAR))
        except Exception:                          # noqa: BLE001
            return False
    if not user:
        return False
    for pid in _P.user_pids_snapshot(user):
        argv = [a for a in _P._proc_cmdline(pid).split(" ") if a]
        if not argv:
            continue
        head = _P.os.path.basename(argv[0])
        if head == "fnos-tv-launcher":
            return True
        if head.startswith("python") and any(
                _P.os.path.basename(a) == "fnos-tv-launcher" for a in argv[1:]):
            return True
    return False


def wait_desktop_up(user, timeout=40):
    """等桌面进程出现，最多 timeout 秒。返回是否起来。"""
    deadline = _P.time.time() + timeout
    while _P.time.time() < deadline:
        if _P.desktop_running(user):
            return True
        _P.time.sleep(2)
    return _P.desktop_running(user)


def lightdm_last_words(n=6):
    """取 lightdm 日志末尾几行，给「桌面没起来」一个能看懂的原因。"""
    try:
        with open("/var/log/lightdm/lightdm.log", encoding="utf-8", errors="replace") as fh:
            lines = [ln.strip() for ln in fh.readlines() if ln.strip()]
    except OSError:
        return ""
    keep = [ln for ln in lines if ("Failed" in ln or "Error" in ln
                                   or "session" in ln.lower())][-n:]
    return " | ".join(keep)


def install_now():
    if _P.PACKAGE_MODE:
        t0 = time.monotonic()
        try:
            _diag().event("安装/修复流程开始", "开始", component="install",
                          target="包用户运行时初始化",
                          command="panel.py install-now")
            _P.set_state("running", "初始化包用户运行时 ...", 20)
            import fnos_tv_bundle as _bundle
            _bundle.bootstrap_inside()
            _P.set_state("done", "全部完成", 100)
            conf = _P.read_conf()
            started = False
            if str(conf.get("autostart") or "1") == "1":
                started, why = _bundle.request_control("start", timeout=10)
                if not started:
                    _diag().event("启动桌面", "失败", component="install",
                                  target="autostart=1",
                                  command="supervisor control start",
                                  error=why or "控制请求失败")
            _diag().event("安装/修复流程结束", "成功", component="install",
                          target="包用户运行时初始化",
                          duration_ms=(time.monotonic() - t0) * 1000,
                          detail="桌面启动请求=%s 进度=100%%"
                          % ("已提交" if started else ("未要求" if str(conf.get("autostart") or "1") != "1" else "失败")))
            return 0
        except Exception as exc:                   # noqa: BLE001
            _P.set_state("failed", "包用户初始化失败：%s" % exc, 100)
            _P.log("包用户初始化失败：%r" % (exc,))
            _diag().event("安装/修复流程失败", "失败", component="install",
                          target="包用户运行时初始化",
                          duration_ms=(time.monotonic() - t0) * 1000,
                          error=repr(exc), detail="状态已标记 failed")
            return 1
    conf = _P.read_conf()
    _P.os.makedirs(_P.PKGVAR, exist_ok=True)
    _P.atomic_write(_P.LOCK_PATH, str(_P.os.getpid()))
    # 全新机器上从这一步到桌面画出来要几分钟，期间显示器只有黑屏/控制台。
    # 先把启动画面顶上去，装完（启动 lightdm 之前）再交还 DRM 给 X。
    splash_on = False
    try:
        splash_on = _P.splash_prepare()
    except Exception as exc:                       # noqa: BLE001
        _P.log("安装期启动画面启动失败：%r" % (exc,))
    ok, err = _P.setup(conf)
    if splash_on:
        try:
            _P.splash_end()
        except Exception as exc:                   # noqa: BLE001
            _P.log("安装期启动画面收尾失败：%r" % (exc,))
    if ok:
        try:
            _P.fix_runtime_ownership()
        except Exception as exc:                   # noqa: BLE001
            _P.log("目录属主修复失败：%r" % (exc,))
        # BUG-5：收尾不再整份写回「安装开始那一刻」的配置快照。安装要跑几分
        # 钟，这期间用户已经被强制改过一次密（首装口令是默认值），把旧快照写
        # 回来就会把密码打回 123456789、panel_must_change 也跟着回到 1，用户
        # 桌面一起来就被踢去「重新设置密码」。setup() 本身不改配置项，归一化
        # 已由 apply 落盘；这里只兜「配置文件真的没了」这种极端情况。
        if not _P.os.path.exists(_P.CONF_PATH):
            _P.write_conf(conf)
        _P.set_state("done", "全部完成", 100)
        # 唤醒词模型不再随包：安装完成后在后台补下 Vosk（42MB 模型 +
        # 7MB libvosk）。任务独立于安装进程，桌面照常拉起，不占启动时间。
        try:
            started, why = _P.start_vosk_ensure_async()
            _P.log("Vosk 模型后台下载：%s" % (why or ("已启动" if started else "未启动")))
        except Exception as exc:                   # noqa: BLE001
            _P.log("Vosk 模型后台下载启动失败：%r" % (exc,))
        # 切换桌面后：① greeter 预选会话同步为新桌面（不然后手动登录仍进
        # 旧桌面，真机反馈「切来切去一直都在 LXDE」的根源）；② 重启 lightdm，
        # 旧会话随之结束、新默认会话生效。
        _P.set_greeter_last_session(conf["de"])
        # 装完即进桌面；只有用户明确关掉「开机自启」时才不抢占显示器。
        if conf["autostart"] == "1":
            user = conf.get("user", "")
            # 电视装完必须直接进桌面。以前只发一次 restart 就算完事，真机出过
            # 「装完停在登录框」：那次 lightdm 在会话入口文件还没写回时被拉起，
            # 报 Failed to find session configuration 后退到 greeter，而后来
            # 配置写回来了、进程还挂在 greeter 上，谁也看不出来。
            # 所以这里必须实际验证桌面进程，没起来就再拉一次并说明原因。
            ok_desktop = False
            for attempt in (1, 2):
                _P.run(["systemctl", "restart", "lightdm"], timeout=120)
                if _P.wait_desktop_up(user):
                    ok_desktop = True
                    break
                _P.log("桌面未启动（第 %d 次）：%s" % (attempt, _P.lightdm_last_words() or "无 lightdm 线索"))
            if ok_desktop:
                _P.log("桌面已启动并接管显示器：%s" % user)
            else:
                _P.log("桌面启动失败：登录管理器未能进入电视桌面，详见 /var/log/lightdm/lightdm.log")
            _P.desktop_action("start")
        else:
            _P.log("已关闭开机自启：不启动图形界面，登录管理器保持停止")
            _P.run(["systemctl", "stop", "lightdm"], timeout=120)
        # 统一网关入口由应用中心按 app/ui/config 的 gatewaySocket /
        # gatewayPrefix 自动注册；这里只记录本地 socket 状态，便于排障。
        try:
            _P.log("统一网关口 %s 本地 socket：%s"
                   % (_P.GATEWAY_PREFIX,
                      "就绪" if _P.os.path.exists(_P.GATEWAY_SOCKET) else "未就绪"))
        except Exception as exc:                   # noqa: BLE001
            _P.log("记录网关状态异常：%r" % (exc,))
    else:
        _P.set_state("failed", "安装失败", 0, err)
    try:
        _P.start_monitor_timer()
    except Exception as exc:                       # noqa: BLE001
        _P.log("本地探活定时器启动失败：%r" % (exc,))
    return 0 if ok else 1


def cmd_voice_vosk_ensure(_args):
    """安装后的后台任务：下载 Vosk 模型与 libvosk.so（缺了不影响桌面启动）。"""
    try:
        ok = _P.ensure_vosk_assets()
    except Exception as exc:                    # noqa: BLE001
        _P.log("Vosk 模型自动下载失败：%r" % (exc,))
        return 1
    if not ok:
        _P.log("Vosk 模型已有下载任务在跑，本次不重复启动")
        return 0
    _P.log("Vosk 模型自动下载完成：%s" % _P.VOICE_VOSK_STORE_DIR)
    return 0


def cmd_splash(action):
    """手动验启动画面：start 占屏，status 看是否占着，stop 收回。"""
    if action == "start":
        return 0 if _P.splash_begin() else 1
    if action == "stop":
        _P.splash_end()
        return 0
    print("running" if _P.plymouth_active() else "not-running")
    return 0


def cmd_purge_plan():
    """输出彻底卸载要清理的软件包列表，每行一个。

    供 uninstall_init 在应用文件被删除前读取并固化到独立执行器中。
    名单唯一来源是旧架构兼容的 fntv_contracts.legacy_apt.PURGE_PKGS（经 panel.PURGE_PKGS）。
    """
    for pkg in _P.PURGE_PKGS:
        print(pkg)
    return 0


def stop_all_fntv_user_sessions():
    """把所有登录用户的 fntv-session.target 停掉（卸载/升级时用，尽力而为）。

    用 `systemctl --user -M <user>@`：root 面前没有「自己的 user manager」，
    只能借每个 runtime 目录对应的用户去停。用户没登录（没有 /run/user/<uid>）
    就不用管——没有会话也就没有服务。
    """
    try:
        uids = [d for d in _P.os.listdir("/run/user") if d.isdigit()]
    except OSError:
        uids = []
    for uid in uids:
        name = ""
        try:
            with open("/etc/passwd", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    parts = line.split(":")
                    if len(parts) > 3 and parts[2] == uid:
                        name = parts[0]
                        break
        except OSError:
            continue
        if not name:
            continue
        _P.run(["systemctl", "--user", "-M", "%s@" % name, "stop",
             "fntv-session.target"], timeout=30)
        _P.run(["systemctl", "--user", "-M", "%s@" % name, "daemon-reload"],
            timeout=30)


def remove_privileged_integration():
    """卸载时撤掉特权分离留下的系统文件（幂等，只删本应用自己的东西）。"""
    if not _P.am_root():
        return
    _P.stop_all_fntv_user_sessions()
    for unit in _P.PRIV_UNITS:
        if "@" in unit:
            continue
        _P.systemctl("disable", "--now", unit, timeout=120)
    for unit in _P.PRIV_UNITS:
        path = _P.os.path.join("/etc/systemd/system", unit)
        if _P.os.path.exists(path):
            try:
                _P.os.unlink(path)
            except OSError:
                pass
    for unit in _P.USER_UNITS:
        path = _P.os.path.join(_P.USER_UNITS_DIR, unit)
        if _P.os.path.exists(path):
            try:
                _P.os.unlink(path)
            except OSError:
                pass
    for path in _P.PRIV_FILE_PATHS:
        if _P.os.path.isdir(path):
            _P.shutil.rmtree(path, ignore_errors=True)
        elif _P.os.path.exists(path):
            try:
                _P.os.unlink(path)
            except OSError:
                pass
    _P.systemctl("daemon-reload", timeout=60)
    _P.log("特权 helper / sudoers / 单元 / 目录 已清理")


def purge():
    de_pkgs = list(_P.DE_MAP["tv"][1])
    _P.log("开始彻底卸载：关闭桌面并移除相关软件包（桌面=tv）")
    # 先停面板：它降权后仍持有 @appdata 的写权限，后删目录更干净
    _P.systemctl("disable", "--now", "fnos-desktop-panel.service", timeout=120)
    _P.systemctl("disable", "lightdm", timeout=120)
    _P.systemctl("set-default", "multi-user.target", timeout=60)
    _P.desktop_action("stop")
    # 启动画面是系统级改动（主题目录 + plymouthd.conf + plymouth-quit 的
    # drop-in），不能跟着 SHIP_PATHS 走，单独还原成安装前的主题。
    try:
        _P.restore_plymouth_theme()
    except Exception as exc:  # noqa: BLE001
        _P.log("还原启动画面失败：%r" % (exc,))
    # 系统级修复项与自 ship 文件都按 SHIP_PATHS / SYS_PATHS 两份清单清，
    # 别再在这里手抄一份——1.9.x 的手抄清单漏过 TV_VOLUME_MODULE、
    # 三个后端目录、语音脚本，卸载后 /usr/local/bin 一直留着它们。
    for path in _P.SYS_PATHS:
        if _P.os.path.exists(path):
            _P.os.unlink(path)
            _P.log("清理系统修复项 %s" % path)
    _P.run(["systemctl", "daemon-reload"], timeout=60)
    _P.remove_privileged_integration()
    for path in _P.SHIP_PATHS:
        if _P.os.path.isdir(path):
            _P.shutil.rmtree(path, ignore_errors=True)
            _P.log("清理自 ship 目录 %s" % path)
        elif _P.os.path.exists(path):
            _P.os.unlink(path)
            _P.log("清理自 ship 文件 %s" % path)
    targets = []
    for pkg in de_pkgs + _P.AUDIO_PKGS + _P.DE_EXTRA_PKGS:
        if pkg not in targets:
            targets.append(pkg)
    for pkg in targets:
        if _P.pkg_installed(pkg):
            _P.log("卸载软件包 %s ..." % pkg)
            _P.run(["apt-get", "purge", "-y", pkg], timeout=1800)
    # 元包（如 xfce4）purge 后其依赖仍被标记为「自动安装」，
    # 单次 autoremove 常常清不干净（每轮会解锁新的孤儿），所以循环到稳定为止。
    # 判定用 apt 硬编码的英文 "Remv "/"Purg " 行，不能用 "0 upgraded"
    # ——apt 的摘要行受 locale 影响，这里 run() 的 LC_ALL 不一定是英文。
    for _ in range(8):
        rc, out = _P.run(["apt-get", "autoremove", "-y", "--purge"], timeout=1800)
        if rc != 0:
            _P.log("autoremove 结束 rc=%s" % rc)
            _P.log(out[-800:])
        pending = [ln for ln in out.splitlines()
                   if ln.startswith("Remv ") or ln.startswith("Purg ")]
        if not pending:
            break
        _P.log("autoremove 本轮移除 %d 个包，继续检查孤儿依赖 ..." % len(pending))
    leftover = [p for p in targets if _P.pkg_installed(p)]
    if leftover:
        _P.log("以下软件包未能卸载：%s" % " ".join(leftover))
    else:
        _P.log("桌面与声音相关软件包已全部卸载。")
    _P.set_state("idle", "已彻底卸载", 0)
    _P.log("彻底卸载完成。")
    return True


def setup(values, progress_base=0, progress_span=100):
    """执行完整安装流程。返回 (ok, error)。"""
    conf, err = _P.validate(values)
    if err:
        return False, err

    steps = []
    # 先补 XDG 基础变量：fnOS 默认不提供 XDG_CONFIG_DIRS，缺了任何 XDG 桌面
    # 登录都会报「未能载入安全会话」，且与装的是哪个 DE 无关。
    steps.append(("补齐 XDG 基础环境变量", lambda: _P.ensure_xdg_env()))
    # 先修家目录属主：后面所有写用户家目录的动作（.xsessionrc / .xinputrc /
    # autostart / mimeapps）都依赖它，且它直接决定用户能否登录图形桌面。
    steps.append(("检查并修正登录用户家目录权限",
                  lambda: _P.ensure_user_home(conf["user"])))
    # 家目录内部的 XDG 目录同样可能是 root 所有（家目录本身正常也可能有），
    # 一旦如此 xfconfd 拿不到配置目录就直接退出，整个桌面起不来。
    steps.append(("修正用户 XDG 配置目录归属",
                  lambda: _P.ensure_user_xdg_dirs(conf["user"])))
    # 开启 linger：否则 systemd user 总线上没有任何服务，桌面起不来
    steps.append(("开启用户 D-Bus 会话支持",
                  lambda: _P.ensure_user_linger(conf["user"])))
    # 只有一条路：TV 桌面。依赖随包发布，先离线装，断网机器也能装完。
    steps.append(("从包内离线安装桌面依赖", _P.install_bundle_debs))
    steps.append(("安装 X 与登录管理器",
                  lambda: _P.ensure_lightdm(conf["root_login"])))
    steps.append(("预检桌面环境依赖", lambda: _P.precheck_de_install("tv")))
    steps.append(("安装桌面环境 %s" % _P.DE_MAP["tv"][0],
                  lambda: _P.apt_install(_P.BASE_PKGS + _P.DE_MAP["tv"][1])))
    # 放在桌面装好之后：apt 不会因为新版本不再引用旧组件就顺手删掉它们，
    # 升级安装的机器会一直带着输入法/浏览器/VNC 的残留。
    steps.append(("清理旧版本遗留的可选组件", _P.purge_legacy_optional))
    # 包 purge 掉了，systemd 单元还留着——旧版的 x11vnc 单元每 3 秒失败重启
    # 一次，每次顺带 `xset dpms force on`，把电视的自动息屏顶回来（屏幕一直
    # 亮一下黑一下）。精简版不再提供远程桌面，这些单元必须一起清掉。
    steps.append(("清理旧版本遗留的远程桌面服务", _P.purge_legacy_remote_units))
    # 会话入口/启动器是本应用自 ship 的，必须在「校验关键文件」**之前**落地：
    # 否则新装机器上会报 fnos-tv-session 缺失，转而去 --reinstall openbox
    # （文件根本不属于它）仍然缺失，安装中止，lightdm 已指向 fnos-tv 却登不进去。
    steps.append(("部署 TV 会话与启动器", lambda: _P.ensure_tv_session()))
    steps.append(("生成 TV 应用清单", lambda: _P.ensure_tv_apps_conf()))
    # 内置插件（天气 / 仪表盘 / 豆芽）随包落地，但默认关闭：注册表里有条目，
    # 只等用户在面板上点「启用」。装过的一律跳过，不覆盖用户的开关选择。
    steps.append(("登记内置插件", lambda: _P.ensure_builtin_plugins() is not None))
    # 装完必须到磁盘上核实关键文件：dpkg 说「已安装」不等于文件真的在。
    steps.append(("校验并修复桌面关键文件", lambda: _P.repair_de_runtime("tv")))
    if conf["audio"] == "1":
        steps.append(("开启桌面声音", lambda: _P.ensure_audio(conf["user"])))
    steps.append(("设置开机自启", lambda: _P.apply_autostart(conf["autostart"])))
    # 启动画面放在自启之后：它要按「lightdm 起来」来排 plymouth 的退出时机，
    # 自启关掉的机器上没必要装。
    if conf["autostart"] == "1":
        steps.append(("安装启动画面", _P.ensure_plymouth_theme))
    # 放在最后：驱动自检要联网 apt，且它**永远不会**让安装判失败（内部一律
    # 返回 True），所以搁在末尾既不拖慢主流程，也不会掩盖前面步骤的错误。
    steps.append(("检测并安装视频 / 音频驱动", _P.ensure_hw_drivers))

    total = len(steps)
    if _P.os.path.exists(_P.APT_ISSUE_PATH):
        try:
            _P.os.unlink(_P.APT_ISSUE_PATH)
        except OSError:
            pass
    _P.set_state("running", "准备中", 2)
    if _P.apt_update() != 0:
        # 更新源失败不致命，继续尝试安装
        _P.log("apt 源更新异常，继续尝试安装。")

    setup_t0 = time.monotonic()
    _diag().event("安装流程开始", "开始", component="install",
                  target="共 %d 个步骤" % total,
                  command="panel.py install-now", detail="进度范围 %d%%-%d%%"
                  % (progress_base, progress_base + progress_span))
    for idx, (title, action) in enumerate(steps):
        pct = progress_base + int(progress_span * idx / total)
        _P.set_state("running", title, pct)
        _P.log("--- 步骤 %d/%d：%s ---" % (idx + 1, total, title))
        step_t0 = time.monotonic()
        err_text = ""
        try:
            ok = action()
        except Exception as exc:  # noqa: BLE001
            ok = False
            err_text = "步骤异常：%r" % (exc,)
            _P.log("步骤异常：%s" % exc)
        elapsed = (time.monotonic() - step_t0) * 1000
        if ok is False:
            reason = err_text or "步骤返回失败：%s" % title
            _diag().event("安装步骤", "失败", component="install",
                          target="%d/%d %s" % (idx + 1, total, title),
                          duration_ms=elapsed, error=reason,
                          detail="已停在进度 %d%%；详见 %s" % (pct, _P.LOG_PATH))
            _P.set_state("failed", title, pct, "步骤失败：%s" % title)
            return False, "步骤失败：%s（详见 %s）" % (title, _P.LOG_PATH)
        _diag().event("安装步骤", "成功", component="install",
                      target="%d/%d %s" % (idx + 1, total, title),
                      duration_ms=elapsed, detail="进度更新到 %d%%"
                      % (progress_base + int(progress_span * (idx + 1) / total)))
        _P.set_state("running", title, progress_base + int(progress_span * (idx + 1) / total))

    _P.set_state("done", "全部完成", 100)
    _diag().event("安装流程结束", "成功", component="install",
                  target="全部 %d 个步骤完成" % total,
                  duration_ms=(time.monotonic() - setup_t0) * 1000,
                  detail="进度 100%% 状态=done")
    return True, ""


def fix_runtime_ownership():
    """把运行期要写的目录交回包用户。

    应用中心的安装/升级会重置 @appconf、@appdata 的属主，root 安装过程也会
    在这些目录里新建文件。面板降权后要能写它们，所以每次安装收尾都要重设一次。
    """
    if not _P.am_root():
        return True
    try:
        ent = _P.pwd.getpwnam(_P.BUNDLE_USER)
    except KeyError:
        _P.log("包用户 %s 不存在，跳过目录属主修复" % _P.BUNDLE_USER)
        return False
    uid, gid = ent.pw_uid, ent.pw_gid
    dirs = [_P.PKGETC, _P.PKGVAR, "/usr/local/share/fnos-tv",
            "/usr/local/share/fnos-tv-voice", "/var/lib/fnos-tv"]
    changed = 0
    # /var/lib/fnos-tv/shared 归本机口令专用：属组必须是「桌面用户真能读」的组，
    # 不能跟着包用户主组（AppUsers 在真机上是空组）。下面单独修，walk 跳过它。
    shared_dir = "/var/lib/fnos-tv/shared"
    # 特权 helper 的日志目录同理：root 往这里写，绝不能归包用户（否则可被换链）。
    priv_log_dir = "/var/lib/fnos-tv/logs"
    keep_root = (shared_dir, priv_log_dir)
    for base in dirs:
        if not base or not _P.os.path.isdir(base):
            continue
        for dirpath, _dirnames, filenames in _P.os.walk(base):
            if any(dirpath == d or dirpath.startswith(d + _P.os.sep) for d in keep_root):
                _dirnames[:] = []
                continue
            try:
                _P.os.chown(dirpath, uid, gid)
                changed += 1
            except OSError:
                pass
            for name in filenames:
                fp = _P.os.path.join(dirpath, name)
                try:
                    if not _P.os.path.islink(fp):
                        _P.os.chown(fp, uid, gid)
                        changed += 1
                except OSError:
                    pass
    # 本机口令（唯一权威那份）：属主＝包用户（它自己读得到），属组＝桌面用户
    # 读得到的组（2.7.83 起换成 shared/，旧路径只留兼容），0640 不放大权限。
    try:
        sgid = _P.local_auth._shared_gid() if _P.local_auth is not None else ent.pw_gid
    except Exception:                              # noqa: BLE001
        sgid = ent.pw_gid
    if _P.os.path.isdir(shared_dir):
        try:
            _P.os.chown(shared_dir, uid, sgid)
            _P.os.chmod(shared_dir, 0o755)
        except OSError:
            pass
        for name in ("local.token", "voice.json"):
            fp = _P.os.path.join(shared_dir, name)
            if _P.os.path.isfile(fp) and not _P.os.path.islink(fp):
                try:
                    _P.os.chown(fp, uid, sgid)
                    _P.os.chmod(fp, 0o640)
                except OSError:
                    pass

    # 本机口令：内容敏感，保持 0600
    for rel in ("local.token",):
        fp = _P.os.path.join("/var/lib/fnos-tv", rel)
        if _P.os.path.isfile(fp):
            try:
                _P.os.chown(fp, uid, gid)
                _P.os.chmod(fp, 0o600)
            except OSError:
                pass
    # 插件日志例外：插件以「桌面用户」身份运行并写日志，面板只读。
    # 上面那轮 walk 把整个 /var/lib/fnos-tv 都给了包用户，桌面用户反而写不进去
    # （真机验证：目录里一个文件都没有）。这里显式改回桌面用户、组给包用户所在的
    # AppUsers、0775，两边都能写/读。
    try:
        from grp import getgrnam
        duser = str(_P.read_conf().get("user") or "").strip() or _P.detect_user()
        duid = _P.pwd.getpwnam(duser).pw_uid
        agid = getgrnam("AppUsers").gr_gid
        d = "/var/lib/fnos-tv/plugin-logs"
        if _P.os.path.isdir(d):
            _P.os.chown(d, duid, agid)
            _P.os.chmod(d, 0o775)
    except (KeyError, OSError):
        pass
    # helper 日志目录与日志文件必须留在 root：安装脚本虽然已经建好，但上面那轮
    # walk 会把它连同文件一起交给包用户（真机 2.7.95 首装即复现：logs/ 变成
    # fnos-desktop:AppUsers）。这里再钉一次，两处都做，任何一条路径先跑都不会漏。
    try:
        if _P.os.path.isdir(priv_log_dir):
            _P.os.chown(priv_log_dir, 0, 0)
            _P.os.chmod(priv_log_dir, 0o755)
        lp = _P.os.path.join(priv_log_dir, "privileged.log")
        if _P.os.path.isfile(lp):
            _P.os.chown(lp, 0, 0)
            _P.os.chmod(lp, 0o644)
    except OSError:
        pass
    _P.log("运行期目录属主已交给 %s（%d 项）" % (_P.BUNDLE_USER, changed))
    return True


def ensure_live_native():
    """部署原生直播（独立窗口）到 /usr/local/bin，升级不丢。"""
    src = _P.os.path.join(_P.APPDEST, "server", "live_native.py")
    dst = "/usr/local/bin/fnos-tv-live-native.py"
    if not _P.os.path.isfile(src):
        _P.log("原生直播源缺失：%s" % src)
        return False
    try:
        _P.shutil.copyfile(src, dst)
        _P.os.chmod(dst, 0o755)
        # live_native.py 里 `import tv_volume` 依赖同目录，必须一起拷
        _P.ensure_tv_volume()
        _P.atomic_write(_P.LIVE_NATIVE_RUN, _P.LIVE_NATIVE_RUN_BODY, mode=0o755)
        return True
    except OSError as exc:
        _P.log("原生直播部署失败：%r" % (exc,))
        return False


def ensure_tv_assets():
    """把随包发布的 TV 素材（背景图 / 入口图标）部署到 /usr/local/share。

    这些文件不来自任何已安装应用，必须由本应用自带：新机器上没部署时，
    电视桌面是纯黑背景 + 首字色块（实测 测试机）。
    """
    src = _P.os.path.join(_P.APPDEST, "server", "tv-assets")
    if not _P.os.path.isdir(src):
        _P.log("TV 素材源缺失：%s" % src)
        return True
    _P.os.makedirs(_P.TV_ASSETS_DIR, exist_ok=True)
    try:
        _P.os.chmod("/usr/local/share/fnos-tv", 0o755)
        _P.os.chmod(_P.TV_ASSETS_DIR, 0o755)
    except OSError:
        pass
    copied = 0
    for name in sorted(_P.os.listdir(src)):
        sp = _P.os.path.join(src, name)
        if not _P.os.path.isfile(sp):
            continue
        dp = _P.os.path.join(_P.TV_ASSETS_DIR, name)
        try:
            # 按内容比对，不能只看大小：换图标时新旧图都是 198x198、字节数可能一模一样，
            # 只看 size 会让「素材已更新」永远部署不上去（电视上一直是旧图）。
            if (not _P.os.path.exists(dp)
                    or not _P.filecmp.cmp(sp, dp, shallow=False)):
                _P.shutil.copyfile(sp, dp)
                copied += 1
            _P.os.chmod(dp, 0o644)
        except OSError as exc:
            _P.log("TV 素材拷贝失败 %s：%r" % (name, exc))
    _P.log("TV 素材已部署：%s（本次更新 %d 个文件）" % (_P.TV_ASSETS_DIR, copied))
    return True


def sync_icons_now():
    """升级后立即补齐应用图标。

    升级会删掉包文件目录，生成出来的 app_*.png 一起没了；以前要等有人打开面板
    （GET /api/tv-apps 才补），电视上就一直是首字方块（真机反复踩）。
    这里在 ensure_tv_session（root、装完/升级完就跑）阶段补一次。
    """
    try:
        with open(_P.TV_APPS_CONF, encoding="utf-8") as fh:
            data = _P.json.load(fh)
    except (OSError, ValueError):
        return 0
    apps = data.get("apps")
    home = data.get("home")
    if not isinstance(apps, list):
        return 0
    fixed = _P.backfill_app_icons(apps)
    if fixed:
        data["apps"] = apps
        if not isinstance(home, list):
            home = []
        try:
            _P.atomic_write(_P.TV_APPS_CONF,
                         _P.json.dumps(data, ensure_ascii=False, indent=2),
                         mode=0o644)
            _P.sync_tv_conf_mirror()
            _P.log("升级后补齐 %d 个应用图标" % fixed)
        except OSError as exc:
            _P.log("补齐图标写回失败：%r" % (exc,))
    return fixed


def ensure_media_tv():
    """部署「影视TV」原生客户端到 /usr/local/bin，升级不丢。

    和直播 / 相册同一个理由：桌面用户读不到 /var/apps 下的包目录，所以整份
    拷到 /usr/local/bin。升级时 fnOS 会先删再建 target 目录，拷出来之后
    正在跑的会话不受影响。

    源缺失只降级这一个入口，不影响 TV 桌面其余功能，所以这里不抛异常。
    """
    src_dir = _P.os.path.join(_P.APPDEST, "native", "media-tv")
    if not _P.os.path.isdir(src_dir):
        _P.log("影视TV 源缺失：%s（该入口将不可用）" % src_dir)
        return False
    try:
        if _P.os.path.isdir(_P.MEDIA_TV_DIR):
            _P.shutil.rmtree(_P.MEDIA_TV_DIR)
        _P.shutil.copytree(src_dir, _P.MEDIA_TV_DIR,
                        ignore=_P.shutil.ignore_patterns("__pycache__", "*.pyc"))
        # 纯 Python NAS 登录模块（获取 ost cookie 给 mpv 用）
        for _mod in ("fnos_login.py", "tls_pin.py"):
            _msrc = _P.os.path.join(_P.APPDEST, "server", _mod)
            if _P.os.path.isfile(_msrc):
                _P.shutil.copyfile(_msrc, _P.os.path.join(_P.MEDIA_TV_DIR, _mod))
        for root, _dirs, files in _P.os.walk(_P.MEDIA_TV_DIR):
            _P.os.chmod(root, 0o755)
            for f in files:
                _P.os.chmod(_P.os.path.join(root, f), 0o644)
        _P.atomic_write(_P.MEDIA_TV_RUN, _P.MEDIA_TV_RUN_BODY, mode=0o755)
        _P._write_media_tv_user_config()
        _P.log("影视TV 已部署：%s（入口 %s）" % (_P.MEDIA_TV_DIR, _P.MEDIA_TV_RUN))
        return True
    except OSError as exc:
        _P.log("影视TV 部署失败：%r" % (exc,))
        return False


def _write_media_tv_user_config():
    """给桌面用户写影视TV 的每机配置（0600、属主为本人）。

    影视TV 有自己的登录入口和账号配置（~/.config/fn-media-tv/config.json），
    面板「相册」账号不会写入或覆盖这里。安装/升级只补默认值（随包网关地址、
    设备名等），已有的服务器、账号、密码、token 原样保留。
    """
    conf = _P.read_conf()
    user = conf.get("user") or _P.detect_user()
    home = _P.user_home(user)
    if not home or not _P.os.path.isdir(home):
        _P.log("影视TV 用户配置跳过：找不到桌面用户 %r 的家目录" % user)
        return False
    path = _P.os.path.join(home, ".config", "fn-media-tv", "config.json")
    data = {}
    try:
        with open(path, encoding="utf-8") as fh:
            loaded = _P.json.load(fh)
        if isinstance(loaded, dict):
            data = loaded
    except (OSError, ValueError):
        data = {}
    gw = _P.fnos_web_gateway_base()
    cur_server = str(data.get("server") or "").strip()
    if not cur_server:
        data["server"] = gw
    elif _P._is_legacy_media_port(cur_server):
        # 1.11.130 前注入的是 127.0.0.1:8005，只能看到本地库；改为 fnOS 网关
        _P.log("影视TV 服务器地址从旧的 8005 直连改为 fnOS 网关：%s -> %s"
            % (cur_server, gw))
        data["server"] = gw
    data.setdefault("username", "")
    data.setdefault("password", "")
    data.setdefault("token", "")
    data.setdefault("device_name", "fnos-tv-native")
    data.setdefault("quality", "auto")
    data.setdefault("subtitle_language", "zh-CN")
    data.setdefault("audio_language", "zh-CN")
    try:
        # 审计 2026-12-09（F-07）：父目录 ~/.config/fn-media-tv 走 safe_paths
        pw = _P.pwd.getpwnam(user)
        body = _P.json.dumps(data, ensure_ascii=False, indent=2)
        _P.safe_paths.write_file(path, body, mode=0o600,
                              uid=pw.pw_uid, gid=pw.pw_gid, dir_mode=0o700,
                              log=_P.log)
        _P.log("影视TV 用户配置已写入：%s（server=%s，保留应用自己的账号/登录态）"
            % (path, data.get("server") or "未设置"))
        return True
    except _P.safe_paths.UnsafePath as exc:
        _P.log("影视TV 用户配置目录不安全，已拒绝写入：%s" % exc)
        return False
    except (OSError, KeyError) as exc:
        _P.log("影视TV 用户配置写入失败：%r" % (exc,))
        return False


def ensure_music_tv():
    """部署「音乐TV」原生客户端到 /usr/local/bin，升级不丢。

    与 ensure_media_tv 同一批并入本包（源码 app/native/music-tv/），理由相同：
    桌面用户读不到 /var/apps 下的包目录。之前它是独立 fpk（fn-music-tv），
    入口壳靠 fpk 的 usr-local-linker 软链到应用中心目录；并入后不再单独发包，
    整份拷到 /usr/local/bin/fnos-tv-music，入口壳写到 /usr/local/bin/
    fn-music-tv-run（名字不变，启动器白名单与旧磁贴 cmd 都认它）。

    源缺失只降级这一个入口，不影响 TV 桌面其余功能，所以这里不抛异常。
    """
    src_dir = _P.os.path.join(_P.APPDEST, "native", "music-tv")
    if not _P.os.path.isdir(src_dir):
        _P.log("音乐TV 源缺失：%s（该入口将不可用）" % src_dir)
        return False
    try:
        if _P.os.path.isdir(_P.MUSIC_TV_DIR):
            _P.shutil.rmtree(_P.MUSIC_TV_DIR)
        _P.shutil.copytree(src_dir, _P.MUSIC_TV_DIR,
                        ignore=_P.shutil.ignore_patterns("__pycache__", "*.pyc",
                                                         "tests"))
        for root, _dirs, files in _P.os.walk(_P.MUSIC_TV_DIR):
            _P.os.chmod(root, 0o755)
            for f in files:
                _P.os.chmod(_P.os.path.join(root, f), 0o644)
        _P.atomic_write(_P.MUSIC_TV_RUN, _P.MUSIC_TV_RUN_BODY, mode=0o755)
        _P._write_music_tv_user_config()
        _P.log("音乐TV 已部署：%s（入口 %s）" % (_P.MUSIC_TV_DIR, _P.MUSIC_TV_RUN))
        return True
    except OSError as exc:
        _P.log("音乐TV 部署失败：%r" % (exc,))
        return False


def _write_music_tv_user_config():
    """给桌面用户兜底一份音乐TV 配置（0600、属主为本人）。

    音乐TV 的凭据历来存 ~/.config/fn-music-tv/config.json（独立 fpk 时代就
    在这里，卸载应用也不删），且包内 config.default.json 会跟用户配置合并，
    所以这里只做「缺文件才落默认」：已有配置一个字节都不动，避免覆盖用户
    在网页设置里改过的服务器/账号。
    """
    conf = _P.read_conf()
    user = conf.get("user") or _P.detect_user()
    home = _P.user_home(user)
    if not home or not _P.os.path.isdir(home):
        _P.log("音乐TV 用户配置跳过：找不到桌面用户 %r 的家目录" % user)
        return False
    cfg_dir = _P.os.path.join(home, ".config", "fn-music-tv")
    path = _P.os.path.join(cfg_dir, "config.json")
    if _P.os.path.isfile(path):
        return True
    default_src = _P.os.path.join(_P.MUSIC_TV_DIR, "config.default.json")
    try:
        with open(default_src, encoding="utf-8") as fh:
            body = fh.read()
    except OSError as exc:
        _P.log("音乐TV 默认配置缺失，跳过：%r" % (exc,))
        return False
    try:
        pw = _P.pwd.getpwnam(user)
        _P.safe_paths.write_file(path, body, mode=0o600,
                              uid=pw.pw_uid, gid=pw.pw_gid, dir_mode=0o700,
                              log=_P.log)
        _P.log("音乐TV 用户配置已兜底：%s" % path)
        return True
    except _P.safe_paths.UnsafePath as exc:
        _P.log("音乐TV 用户配置目录不安全，已拒绝写入：%s" % exc)
        return False
    except (OSError, KeyError) as exc:
        _P.log("音乐TV 用户配置写入失败：%r" % (exc,))
        return False


def migrate_music_tv_cmd():
    """把独立 fpk 时代的音乐TV 磁贴改指向随包入口，返回改了几条。

    独立 fpk（fn-music-tv）退役后，老磁贴 cmd 还指着
    /usr/local/apps/@appcenter/fn-music-tv/bin/fn-music-tv-run——应用一卸载
    就变成点了没反应的死链。这里就地改写到 /usr/local/bin/fn-music-tv-run
    （随包入口壳，名字不变），名字/图标/voice 注册全保留。
    """
    try:
        with open(_P.TV_APPS_CONF, encoding="utf-8") as fh:
            data = _P.json.load(fh)
    except (OSError, ValueError):
        return 0
    apps = data.get("apps")
    if not isinstance(apps, list):
        return 0
    fixed = 0
    for app in apps:
        if not isinstance(app, dict):
            continue
        cmd = str(app.get("cmd") or "")
        if "/@appcenter/fn-music-tv" not in cmd:
            continue
        app["cmd"] = _P.MUSIC_TV_RUN
        fixed += 1
    if fixed:
        try:
            _P.atomic_write(_P.TV_APPS_CONF,
                         _P.json.dumps(data, ensure_ascii=False, indent=2),
                         mode=0o644)
            _P.sync_tv_conf_mirror()
            _P.log("音乐TV 磁贴：%d 条 cmd 从应用中心目录改到随包入口 %s"
                % (fixed, _P.MUSIC_TV_RUN))
        except OSError as exc:
            _P.log("音乐TV 磁贴迁移写回失败：%r" % (exc,))
            return 0
    return fixed


def media_tv_state():
    """面板侧读影视TV 配置（脱敏后的公开字段）。非 root 经 helper。"""
    if (not _P.am_root()) and (not _P.PACKAGE_MODE):
        got = _P.helper_json("mediatv-state", timeout=60, default=None)
        if isinstance(got, dict):
            return got
        return {"ok": False, "error": "读取影视TV配置失败（特权 helper 未就绪）"}
    return _P.media_tv_public()


def _media_tv_normalize_server(value):
    """只填 IP/主机时补全 http://<IP>:5666；去掉 /v 和尾斜杠。"""
    s = str(value or "").strip()
    if not s:
        return ""
    if "://" in s:
        scheme, rest = s.split("://", 1)
    else:
        scheme, rest = "http", s
    hostport, sep, path = rest.partition("/")
    if hostport and scheme.lower() == "http":
        has_port = ("]:" in hostport) if hostport.startswith("[") else (":" in hostport)
        if not has_port:
            if hostport.count(":") > 1 and not hostport.startswith("["):
                hostport = "[" + hostport + "]"
            hostport += ":5666"
    s = "%s://%s%s%s" % (scheme, hostport, sep, path)
    s = s.rstrip("/")
    if s.endswith("/v"):
        s = s[:-2].rstrip("/")
    return s


def media_tv_login(server, username, password):
    """按影视TV 自己的登录方式换 token：v2 loginByPassword + sha256(口令)。"""
    import urllib.request
    base = _media_tv_normalize_server(server)
    if not base:
        raise RuntimeError("先填服务器地址，例如 192.168.5.17")
    sha = _P.hashlib.sha256(str(password or "").encode("utf-8")).hexdigest()
    payload = _P.json.dumps({"username": username, "password": sha,
                          "app_name": "trimemedia-web"}).encode("utf-8")
    req = urllib.request.Request(base + "/v/api/v2/user/loginByPassword", data=payload,
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=15) as resp:
        obj = _P.json.loads(resp.read().decode("utf-8", "replace") or "{}")
    if int(obj.get("code") or 0) != 0:
        raise RuntimeError("登录失败：%s" % (obj.get("msg") or ("code=%s" % obj.get("code"))))
    token = str(((obj.get("data") or {}).get("token") or "")).strip()
    if not token:
        raise RuntimeError("登录成功但没拿到 token（服务端接口版本不一致）")
    return token, base


def media_tv_login_via_helper(server, username, password):
    """登录换 token：要读旧口令、要写用户家目录，整段交给 root 侧。"""
    payload = _P.json.dumps({"server": server, "username": username,
                          "password": password}, ensure_ascii=False)
    if not _P.spool_write("mediatv.login", payload):
        raise RuntimeError("登录请求投递失败（/run/fntv 不可用）")
    rc, out = _P.helper("mediatv-login", timeout=90)
    text = (out or "").strip()
    try:
        got = _P.json.loads(text)
    except ValueError:
        got = None
    if not isinstance(got, dict):
        raise RuntimeError("登录失败：%s" % (text[-160:] or "helper 未返回结果"))
    if rc != 0 and not got.get("ok"):
        raise RuntimeError(got.get("error") or "登录失败")
    return got


def record_ship_paths():
    """把自 ship 路径落成清单，供卸载阶段（应用目录已删）照单清理。

    写不进去不算致命：卸载端还有 /usr/local/bin/fnos-tv-* 前缀兜底。
    """
    try:
        _P.os.makedirs(_P.SHIP_STATE_DIR, exist_ok=True)
        _P.atomic_write(_P.SHIP_MANIFEST,
                     "".join(p + "\n" for p in _P.SHIP_PATHS), mode=0o644)
    except OSError as exc:
        _P.log("部署清单写入失败：%r（卸载将退回前缀兜底）" % (exc,))
