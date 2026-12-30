# coding: utf-8
"""panel_display: panel.py 按职责拆出的部分。

函数的全局名一律经 _P（由 panel.py 注入的本实例模块）解析，
这样单元测试用 importlib 多次加载 panel.py 时，各实例互不串台；
测试对 panel.<name> 的 monkeypatch 也仍然生效。
"""

import time

__all__ = ['va_env_for_probe', '_pci_to_busid', 'ensure_display_gpu_xorg', '_tv_desktop_user', 'display_xrandr', 'native_apps_running', 'display_state', 'display_apply', 'ensure_tv_session', 'ensure_openbox_rc', 'set_greeter_last_session', 'ensure_session_entry', 'strip_autologin', 'lightdm_dropin_body', 'ensure_lightdm', '_ensure_lightdm_root', 'stop_user_session_units', 'lightdm_pullers', 'disable_pullers', 'restore_pullers', 'plymouth_lock', 'plymouth_present', 'plymouth_active', 'splash_begin', 'splash_end', 'ensure_plymouth_pkg', 'splash_prepare', 'add_splash_to_grub_line', 'ensure_kernel_splash', '_plymouth_theme_now', '_write_plymouth_conf_theme', '_spawn_systemd_oneshot', '_spawn_plymouth_rebuild', '_spawn_plymouth_apply', '_plymouth_set_theme', '_theme_stamp', 'deploy_plymouth_theme_files', '_plymouth_busy', 'ensure_plymouth_theme', 'restore_plymouth_theme', 'cmd_plymouth_apply', 'apply_autostart', 'apply_autostart_result', '_apply_autostart_root', 'proc_cgroup', 'user_pids_snapshot', 'proc_status', 'session_leftovers', 'kill_session_leftovers', 'stuck_x_clients', 'systemd_probe', '_lightdm_state', 'desktop_stop_issue', 'desktop_action']

def va_env_for_probe():
    """供 hw_driver.video_probe 子进程复用的目标机 VAAPI 环境增量。"""
    try:
        from vaapi_gpu import select_decoder
        return dict(select_decoder().get("env") or {})
    except Exception:
        return {}


def _pci_to_busid(pci):
    """0000:00:02.0 -> PCI:0:2:0（Xorg BusID 不带 domain）。"""
    try:
        _dom, bus, rest = pci.split(":")
        dev, func = rest.split(".")
        return "PCI:%d:%d:%d" % (int(bus, 16), int(dev, 16), int(func, 16))
    except Exception:
        return ""


def ensure_display_gpu_xorg():
    """让 Xorg 只启用「接显示器」的那张卡。

    多卡机器上 Mesa/Xorg 默认会选 boot_vga，不一定是接显示器的卡；结果是
    解码在一张、GL 渲染在另一张，每帧跨卡拷贝，CPU 比单卡还差。
    这里按 /sys/class/drm 的 connected 结果写一份单卡 Xorg 配置，重启会话后
    Xorg 只剩显示卡一个 provider，mpv/Chromium/Qt 都不会再碰另一张卡。
    这是按显示卡走的通用规则，不写死某一台机器的型号或 render 节点。
    """
    if _P.PACKAGE_MODE:
        # 包用户模式由 cage/wlroots 按 WLR_DRM_DEVICES 选显示卡，不写 /etc/X11。
        return True
    try:
        from vaapi_gpu import _gpus, display_gpu
        gpus = _gpus()
        gpu = display_gpu()
        if len(gpus) <= 1 or not gpu or not gpu.get("pci"):
            try:
                _P.os.unlink(_P.XORG_DISPLAY_CONF)
            except FileNotFoundError:
                pass
            return True
        busid = _P._pci_to_busid(gpu["pci"])
        if not busid:
            _P.log("显示 GPU BusID 解析失败：%r" % (gpu.get("pci"),))
            return False
        body = """Section "ServerFlags"
    Option "AutoAddGPU" "false"
EndSection

Section "Device"
    Identifier "fnos-tv-display"
    Driver "modesetting"
    BusID "%s"
EndSection

Section "Screen"
    Identifier "fnos-tv-screen"
    Device "fnos-tv-display"
EndSection

Section "ServerLayout"
    Identifier "fnos-tv-layout"
    Screen 0 "fnos-tv-screen"
EndSection
""" % busid
        old = ""
        try:
            with open(_P.XORG_DISPLAY_CONF, encoding="utf-8") as fh:
                old = fh.read()
        except FileNotFoundError:
            pass
        if old != body:
            _P.os.makedirs(_P.os.path.dirname(_P.XORG_DISPLAY_CONF), exist_ok=True)
            _P.atomic_write(_P.XORG_DISPLAY_CONF, body, mode=0o644)
            _P.log("Xorg 单卡配置已更新：%s（显示 GPU %s，%s）"
                % (_P.XORG_DISPLAY_CONF, gpu.get("card"), busid))
        return True
    except Exception as exc:
        _P.log("Xorg 单卡配置失败（不影响启动）：%r" % (exc,))
        return False


def _tv_desktop_user():
    """面板视角的桌面用户（配置里写的，没写就自动挑一个）。"""
    if _P.PACKAGE_MODE:
        return _P.BUNDLE_USER
    try:
        user = str(_P.read_conf().get("user") or "").strip()
    except Exception:                             # noqa: BLE001 — 配置读不到也要能用
        user = ""
    return user or _P.detect_user()


def display_xrandr(args, timeout=15):
    """以桌面用户身份跑 xrandr。

    面板是 root，DISPLAY / XAUTHORITY 都不在自己身上；而「这台显示器支持哪些
    档位」只有接到那个 X 会话上才看得到，所以必须 runuser 过去。
    """
    if _P.PACKAGE_MODE:
        env = {"DISPLAY": ":0", "XDG_RUNTIME_DIR": "/run/user/%d" % _P.os.getuid(),
               "PATH": _P.os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin")}
        return _P.run(list(args), timeout=timeout, env=env)
    user = _P._tv_desktop_user()
    try:
        uid = _P.pwd.getpwnam(user).pw_uid
        home = _P.user_home(user)
    except KeyError:
        return 127, "找不到桌面用户：%r" % (user,)
    return _P.run(["runuser", "-u", user, "--", "env",
                "DISPLAY=:0", "XAUTHORITY=%s/.Xauthority" % home,
                "XDG_RUNTIME_DIR=/run/user/%d" % uid] + list(args),
               timeout=timeout)


def native_apps_running():
    """当前有没有原生电视应用正在跑（影视TV / 音乐TV / 红果……）。

    为什么要问：这些应用的窗口尺寸在启动那一刻按屏高/屏宽定死（影视TV 直接
    setFixedSize），中途换分辨率它们不会自己重排，画面会超出屏幕。面板切档前
    先看一眼，切换后如实提醒「退出重进才会按新尺寸重排」，而不是让用户对着一
    屏错位的画面猜。
    """
    pids = []
    try:
        names = _P.os.listdir("/proc")
    except OSError:
        return []
    for name in names:
        if not name.isdigit():
            continue
        try:
            with open("/proc/%s/cmdline" % name, "rb") as fh:
                raw = fh.read(4096)
        except OSError:
            continue
        if not raw:
            continue
        toks = [t.decode("utf-8", "replace") for t in raw.split(b"\0") if t]
        for tok in toks:
            base = _P.os.path.basename(tok)
            if not base.endswith("-run"):
                continue
            # 启动器是 `sh -c .../fn-xxx-run` 起的，argv[0] 是 sh，所以按整条
            # 命令行里的每个 token 认；本应用自己的 *-run 不算。
            if "/var/apps/fnos-desktop" in tok:
                continue
            pids.append(base)
            break
    return sorted(set(pids))


def display_state():
    """当前输出/档位/可选档位 + 面板里存的设置（给「显示」卡片用）。"""
    if (not _P.am_root()) and (not _P.PACKAGE_MODE):
        got = _P.helper_json("display-state", timeout=40, default=None)
        return got if isinstance(got, dict) else {
            "ok": False, "error": "读取显示状态失败（特权 helper 未就绪）"}
    if _P.tv_display is None:
        return {"ok": False, "error": "显示模块未加载：%s"
                % (_P.DISPLAY_IMPORT_ERROR or "未知原因")}
    _rc, out = _P.display_xrandr(["xrandr"], timeout=10)
    outs = _P.tv_display.parse_xrandr_modes(out)
    name, info = _P.tv_display.find_output(outs)
    if not info:
        return {"ok": False, "error": "没检测到已接显示器的输出（电视关了或线松了？）"}
    cur = info.get("current") or (None, None)
    conf = _P.tv_display.read_conf(_P.tv_display.DISPLAY_CONF)
    want = _P.tv_display.desired_mode(conf, _P.os.environ)
    modes = []
    for res, rates in info.get("modes") or []:
        modes.append({"res": res, "rates": sorted({round(r[0], 2) for r in rates},
                                                  reverse=True),
                      "wide": _P.tv_display.is_wide_16_9(res)})
    auto = _P.tv_display.decide(outs, "auto")
    return {
        "ok": True, "output": name,
        "current": cur[0], "rate": cur[1],
        "preferred": info.get("preferred"),
        "want": want, "modes": modes,
        "auto": ("%s@%g" % (auto["res"], auto["hz"])) if auto.get("res") else "",
    }


def display_apply(mode):
    """保存并立即应用。mode：auto / max / off / WxH@hz / WxH。"""
    if _P.tv_display is None:
        raise ValueError("显示模块未加载：%s" % (_P.DISPLAY_IMPORT_ERROR or "未知原因"))
    mode = str(mode or "auto").strip() or "auto"
    if (not _P.am_root()) and (not _P.PACKAGE_MODE):
        # 档位经固定投递文件交给 helper，再以 root 身份 runuser 到桌面用户执行 xrandr
        if not _P.spool_write("display.mode", mode):
            raise ValueError("写显示档位失败（/run/fntv 不可用）")
        rc, out = _P.helper("display-set", "saved", timeout=60)
        text = (out or "").strip()
        try:
            got = _P.json.loads(text)
        except ValueError:
            got = None
        if rc != 0:
            raise ValueError("切换失败：%s" % (text[-160:] or "特权 helper 执行失败"))
        if isinstance(got, dict):
            return got
        return _P.display_state()
    _rc, out = _P.display_xrandr(["xrandr"], timeout=10)
    outs = _P.tv_display.parse_xrandr_modes(out)
    _name, info = _P.tv_display.find_output(outs)
    if not info:
        raise ValueError("没检测到已接显示器的输出")
    low = mode.lower()
    if low not in ("auto", "max", "off"):
        res, hz = _P.tv_display.parse_display_target(mode, info)
        if not res:
            raise ValueError("这台显示器没有这个档位：%s" % mode)
        mode = ("%s@%g" % (res, hz)) if hz else res
    conf = _P.tv_display.read_conf(_P.tv_display.DISPLAY_CONF)
    conf["mode"] = mode
    conf["updated"] = _P.time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        _P.os.makedirs(_P.os.path.dirname(_P.tv_display.DISPLAY_CONF), exist_ok=True)
        _P.atomic_write(_P.tv_display.DISPLAY_CONF,
                     _P.json.dumps(conf, ensure_ascii=False), mode=0o644)
    except OSError as exc:
        raise ValueError("写显示配置失败：%s" % exc)
    # 立刻生效，不等启动器下一次复查
    decision = _P.tv_display.decide(outs, mode)
    if decision["res"] and decision["switch"]:
        args = ["xrandr", "--output", decision["output"], "--mode", decision["res"]]
        if decision["hz"]:
            args += ["--rate", "%.2f" % decision["hz"]]
        rc, out2 = _P.display_xrandr(args, timeout=20)
        if rc != 0:
            _P.log("显示模式切换失败：%s" % out2.strip()[:200])
            raise ValueError("切换失败：%s" % out2.strip()[:120])
        _P.log("显示模式已切到 %s@%s（%s）"
            % (decision["res"], decision["hz"], decision["why"]))
    state = _P.display_state()
    running = _P.native_apps_running()
    if running and decision.get("switch"):
        # 应用窗口尺寸是启动时定死的，换档后它们会错位
        state["warn"] = ("已切换。%s 还开着，它们按旧尺寸画的，退出重进才会排满新屏幕。"
                        % "、".join(running[:3]))
    return state


def _deploy_tree_clean(src, dst, extra_files=()):
    """把后端目录部署到 dst：先完整复制到同目录临时目录，再整体换入。

    旧版直接 rmtree(dst) 后 copytree：历史上 root 架构留下的
    __pycache__ 属 root，包用户删不掉，rmtree 抛异常后整个后端目录
    只剩空壳（2.7.176 在 momo 上直播后端 server.py 缺失就是这条）。
    这里改走临时目录 + rename 切换；即使旧目录里有无权限残留，也只
    影响旧目录清理，不影响新代码落地。
    """
    import shutil as _sh
    import time as _time
    parent = _P.os.path.dirname(dst)
    _P.os.makedirs(parent, exist_ok=True)
    tmp = dst + ".new-%d" % _P.os.getpid()
    _sh.rmtree(tmp, ignore_errors=True)
    _sh.copytree(src, tmp, ignore=_sh.ignore_patterns("__pycache__", "*.pyc"))
    for name, src_path in extra_files:
        if _P.os.path.isfile(src_path):
            _sh.copyfile(src_path, _P.os.path.join(tmp, name))
    for root, _dirs, files in _P.os.walk(tmp):
        _P.os.chmod(root, 0o755)
        for f in files:
            _P.os.chmod(_P.os.path.join(root, f), 0o644)
    if _P.os.path.exists(dst) or _P.os.path.islink(dst):
        old = dst + ".old-%d-%d" % (_P.os.getpid(), int(_time.time()))
        try:
            _P.os.rename(dst, old)
        except OSError:
            # 极端情况下无法重命名旧目录，就在原目录增量覆盖新文件。
            _sh.copytree(tmp, dst, dirs_exist_ok=True)
            _sh.rmtree(tmp, ignore_errors=True)
        else:
            _P.os.rename(tmp, dst)
            _sh.rmtree(old, ignore_errors=True)
    else:
        _P.os.rename(tmp, dst)
    _P.os.chmod(dst, 0o755)


def _deploy_edge_tts_bundle(voice_assets, dst="/usr/local/share/fnos-tv-voice/edge-tts"):
    """把随包的 edge-tts 播音腔运行时铺到语音数据卷。

    新装设备没有旧 root 架构留下的 /usr/local/share/fnos-tv-voice/edge-tts，
    不铺这份运行时就会一直退回 espeak 机械音。按安装版本号幂等重铺，
    保留用户已选的 voice.txt（面板音色配置）。
    """
    P = _P
    src = P.os.path.join(voice_assets, "edge-tts")
    if not P.os.path.isdir(src):
        return
    marker = P.os.path.join(dst, ".bundle-version")
    ver = str(P._detect_version() or "")
    cur = ""
    try:
        with open(marker, encoding="utf-8") as fh:
            cur = fh.read().strip()
    except OSError:
        pass
    py = P.os.path.join(dst, "bin", "python")
    if cur == ver and P.os.path.isfile(py):
        try:
            P.os.chmod(py, 0o755)
        except OSError:
            pass
        return
    saved_voice = ""
    vp = P.os.path.join(dst, "voice.txt")
    try:
        with open(vp, encoding="utf-8") as fh:
            saved_voice = fh.read()
    except OSError:
        pass
    tmp = dst + ".new-%d" % P.os.getpid()
    old = dst + ".old-%d" % P.os.getpid()
    try:
        P.os.makedirs(P.os.path.dirname(dst), exist_ok=True)
        P.shutil.rmtree(tmp, ignore_errors=True)
        P.shutil.copytree(src, tmp)
        for root, _dirs, files in P.os.walk(tmp):
            P.os.chmod(root, 0o755)
            for f in files:
                fp = P.os.path.join(root, f)
                exe = (f == "python" or f.endswith(".so"))
                P.os.chmod(fp, 0o755 if exe else 0o644)
        if saved_voice:
            vtmp = P.os.path.join(tmp, "voice.txt")
            with open(vtmp, "w", encoding="utf-8") as fh:
                fh.write(saved_voice)
            P.os.chmod(vtmp, 0o644)
        with open(P.os.path.join(tmp, ".bundle-version"), "w",
                  encoding="utf-8") as fh:
            fh.write(ver + "\n")
        P.os.chmod(P.os.path.join(tmp, ".bundle-version"), 0o644)
        P.shutil.rmtree(old, ignore_errors=True)
        if P.os.path.exists(dst) or P.os.path.islink(dst):
            P.os.rename(dst, old)
        P.os.rename(tmp, dst)
        P.shutil.rmtree(old, ignore_errors=True)
        P.log("播音腔语音运行时已部署：edge-tts（随包）")
    except Exception as exc:          # noqa: BLE001 — 语音次要，别拖垮桌面安装
        P.shutil.rmtree(tmp, ignore_errors=True)
        # 旧目录重命名失败时尝试增量覆盖，至少补齐缺失文件
        try:
            P.shutil.copytree(src, dst, dirs_exist_ok=True)
            P.os.chmod(py, 0o755)
            with open(marker, "w", encoding="utf-8") as fh:
                fh.write(ver + "\n")
            P.log("播音腔语音运行时增量部署完成：edge-tts")
        except Exception as exc2:      # noqa: BLE001
            P.log("播音腔语音运行时部署失败：%r / %r" % (exc, exc2))


def ensure_tv_session():
    """部署 TV 桌面的会话入口与启动器（install 时与升级补装时都会跑）。"""
    # 旧版随包模型必须在 ensure_tv_assets 重铺资源前搬走：那个目录是随包
    # 资源，安装时会被整体清掉重建，晚一步就没得搬了。
    try:
        _P.voice_migrate_legacy()
    except Exception as _exc:          # noqa: BLE001 — 迁移失败不挡安装
        _P.log("旧版语音模型迁移异常：%r" % (_exc,))
    _P.ensure_display_gpu_xorg()
    _P.ensure_tv_assets()
    try:
        _P.sync_icons_now()
    except Exception as _exc:
        _P.log("升级后补图标异常：%r" % (_exc,))
    try:
        _P.ensure_live_native()
    except Exception as _exc:
        _P.log("原生直播部署异常：%r" % (_exc,))
    try:
        _P.ensure_media_tv()
    except Exception as _exc:
        _P.log("影视TV 部署异常：%r" % (_exc,))
    try:
        _P.ensure_music_tv()
    except Exception as _exc:
        _P.log("音乐TV 部署异常：%r" % (_exc,))
    try:
        _P.migrate_music_tv_cmd()
    except Exception as _exc:
        _P.log("音乐TV 磁贴迁移异常：%r" % (_exc,))
    # 相册原生前端（Qt 自绘，不依赖 WebEngine）：源码 app/native/album-tv
    try:
        _at_src = _P.os.path.join(_P.APPDEST, "native", "album-tv")
        _at_dir = "/usr/local/bin/fnos-tv-album-native-dir"
        _at_run = "/usr/local/bin/fnos-tv-album-native"
        if _P.os.path.isdir(_at_src):
            if _P.os.path.isdir(_at_dir):
                _P.shutil.rmtree(_at_dir)
            _P.shutil.copytree(_at_src, _at_dir,
                               ignore=_P.shutil.ignore_patterns("__pycache__", "*.pyc"))
            for _root, _dirs, _files in _P.os.walk(_at_dir):
                _P.os.chmod(_root, 0o755)
                for _f in _files:
                    _P.os.chmod(_P.os.path.join(_root, _f), 0o644)
            _body = """#!/bin/sh
APP_DIR="/usr/local/bin/fnos-tv-album-native-dir"
: "${DISPLAY:=:0}"
: "${XAUTHORITY:=$HOME/.Xauthority}"
[ -z "${XDG_RUNTIME_DIR:-}" ] && export XDG_RUNTIME_DIR="/run/user/$(id -u)"
export DISPLAY XAUTHORITY
export QT_ENABLE_HIGHDPI_SCALING=0
exec /usr/bin/python3.11 "$APP_DIR/main.py" "$@" >> /tmp/fnos-tv-album-native.log 2>&1
"""
            _P.atomic_write(_at_run, _body, mode=0o755)
            _P.log("原生相册已部署：%s" % _at_run)
        else:
            _P.log("原生相册源缺失：%s" % _at_src)
    except Exception as _exc:
        _P.log("原生相册部署异常：%r" % (_exc,))
    # 文件管理器原生前端（Qt 自绘，不依赖 WebEngine）：源码 app/native/files-tv
    try:
        _ft_src = _P.os.path.join(_P.APPDEST, "native", "files-tv")
        _ft_dir = "/usr/local/bin/fnos-tv-files-native-dir"
        _ft_run = "/usr/local/bin/fnos-tv-files-native"
        if _P.os.path.isdir(_ft_src):
            if _P.os.path.isdir(_ft_dir):
                _P.shutil.rmtree(_ft_dir)
            _P.shutil.copytree(_ft_src, _ft_dir,
                               ignore=_P.shutil.ignore_patterns("__pycache__", "*.pyc"))
            for _root, _dirs, _files in _P.os.walk(_ft_dir):
                _P.os.chmod(_root, 0o755)
                for _f in _files:
                    _P.os.chmod(_P.os.path.join(_root, _f), 0o644)
            _body = """#!/bin/sh
APP_DIR="/usr/local/bin/fnos-tv-files-native-dir"
: "${DISPLAY:=:0}"
: "${XAUTHORITY:=$HOME/.Xauthority}"
[ -z "${XDG_RUNTIME_DIR:-}" ] && export XDG_RUNTIME_DIR="/run/user/$(id -u)"
export DISPLAY XAUTHORITY
export QT_ENABLE_HIGHDPI_SCALING=0
exec /usr/bin/python3.11 "$APP_DIR/main.py" "$@" >> /tmp/fnos-tv-files-native.log 2>&1
"""
            _P.atomic_write(_ft_run, _body, mode=0o755)
            _P.log("原生文件管理器已部署：%s" % _ft_run)
        else:
            _P.log("原生文件管理器源缺失：%s" % _ft_src)
    except Exception as _exc:
        _P.log("原生文件管理器部署异常：%r" % (_exc,))
    # 0) 合成器：语音浮层的真透明靠它，装不上就退回抓屏
    if not _P.PACKAGE_MODE:
        try:
            _P.ensure_compositor()
        except Exception as _exc:
            _P.log("合成器部署异常：%r" % (_exc,))
        # 1) 会话入口：lightdm 认的是 /usr/share/xsessions 下的 .desktop 文件名
        _P.atomic_write(_P.TV_XSESSIONS, _P.TV_XSESSIONS_BODY, mode=0o644)
    # 2) 启动器：从应用目录拷到 /usr/local/bin。
    #    会话运行期不引用应用目录：应用升级时 fnOS 会先删再建
    #    /var/apps/fnos-desktop/target，若启动器还住在里面，正在跑的 TV
    #    会话会随文件消失而死。/usr/local/bin 里的副本与升级完全解耦。
    # 直播后端部署：server.py + 静态资源 -> /usr/local/bin/fnos-tv-live/
    # （与升级解耦；源缺失只降级直播入口，不影响其它功能）
    import shutil as _sh
    live_src = _P.os.path.join(_P.APPDEST, "www", "tv")
    live_dst = "/usr/local/bin/fnos-tv-live"
    try:
        if _P.os.path.isdir(live_src):
            _deploy_tree_clean(live_src, live_dst)
            _P.log("TV 直播后端已部署：" + live_dst)
        else:
            _P.log("TV 直播后端源缺失：%s（直播入口将不可用）" % live_src)
    except Exception as e:
        _P.log("TV 直播后端部署失败：" + repr(e))

    # 相册后端部署：server.py + static + album_client -> /usr/local/bin/fnos-tv-album/
    album_src = _P.os.path.join(_P.APPDEST, "www", "album")
    album_dst = "/usr/local/bin/fnos-tv-album"
    try:
        if _P.os.path.isdir(album_src):
            # 会话模块只有 app/server 下一份；www/album 不再自带副本
            _deploy_tree_clean(album_src, album_dst, extra_files=[
                (mod, _P.os.path.join(_P.APPDEST, "server", mod))
                for mod in ("album_client.py", "fnos_login.py",
                            "tls_pin.py", "tvuser.py")
            ])
            _P.log("TV 相册后端已部署：" + album_dst)
        else:
            _P.log("TV 相册后端源缺失：%s（相册入口将不可用）" % album_src)
    except Exception as e:
        _P.log("TV 相册后端部署失败：" + repr(e))

    # 文件管理后端部署：server.py + static + 相册同源的会话模块 -> /usr/local/bin/fnos-tv-files
    files_src = _P.os.path.join(_P.APPDEST, "www", "files")
    files_dst = "/usr/local/bin/fnos-tv-files"
    try:
        if _P.os.path.isdir(files_src):
            _deploy_tree_clean(files_src, files_dst, extra_files=[
                (mod, _P.os.path.join(_P.APPDEST, "server", mod))
                for mod in ("album_client.py", "fnos_login.py",
                            "fnos_files_api.py", "tls_pin.py", "tvuser.py")
            ])
            _P.log("TV 文件管理后端已部署：" + files_dst)
            # 升级后旧进程还守着被 rmtree 掉的旧代码（inode 仍在内存里），
            # 用户装完新版看到的还是旧行为。部署完就把 8768 的服务收掉，
            # 下次打开文件管理由启动器按需拉起新代码（真机踩过）。
            try:
                _P._reap_files_server()
            except Exception as e:
                _P.log("TV 文件管理后端重启失败：" + repr(e))
        else:
            _P.log("TV 文件管理后端源缺失：%s（文件管理入口将不可用）" % files_src)
    except Exception as e:
        _P.log("TV 文件管理后端部署失败：" + repr(e))

    # 光鸭云盘反代部署：server/guangya_proxy.py -> /usr/local/bin/fnos-tv-guangya/server.py
    try:
        gy_src = _P.os.path.join(_P.APPDEST, "server", "guangya_proxy.py")
        gy_dir = "/usr/local/bin/fnos-tv-guangya"
        if _P.os.path.isfile(gy_src):
            _P.os.makedirs(gy_dir, exist_ok=True)
            _sh.copyfile(gy_src, _P.os.path.join(gy_dir, "server.py"))
            _P.os.chmod(_P.os.path.join(gy_dir, "server.py"), 0o644)
            _P.os.chmod(gy_dir, 0o755)
            _P.log("TV 光鸭云盘反代已部署：" + gy_dir)
        else:
            _P.log("TV 光鸭云盘反代源缺失：%s" % gy_src)
    except Exception as e:
        _P.log("TV 光鸭云盘反代部署失败：" + repr(e))
    src = _P.os.path.join(_P.APPDEST, "server", "fnos-tv-launcher.py")
    if not _P.os.path.exists(src):
        _P.log("TV 启动器源文件缺失：%s，无法部署" % src)
        return False
    _P.shutil.copyfile(src, _P.TV_LAUNCHER)
    _P.os.chmod(_P.TV_LAUNCHER, 0o755)
    # 启动器同目录导入的辅助模块：缺了启动器直接 import 失败，按启动器
    # 同等级别必部署，不降级。
    for mod_name, attr_name in (
            ("fnos_tv_launcher_processes.py", "TV_LAUNCHER_PROCESSES"),
            ("fnos_tv_launcher_display.py", "TV_LAUNCHER_DISPLAY"),
            ("fnos_tv_launcher_audio.py", "TV_LAUNCHER_AUDIO"),
            ("fnos_tv_launcher_input.py", "TV_LAUNCHER_INPUT"),
            ("fnos_tv_launcher_apps.py", "TV_LAUNCHER_APPS")):
        pm_src = _P.os.path.join(_P.APPDEST, "server", mod_name)
        if not _P.os.path.exists(pm_src):
            _P.log("TV 启动器辅助模块缺失：%s，无法部署" % pm_src)
            return False
        pm_dst = getattr(_P, attr_name)
        _P.shutil.copyfile(pm_src, pm_dst)
        _P.os.chmod(pm_dst, 0o644)
        _P.log("TV 启动器辅助模块已部署：%s" % pm_dst)
    # Wayland 语音浮层小窗（真 ARGB 半透明圆角）：随包二进制铺到 /usr/local/bin
    ov_src = _P.os.path.join(_P.APPDEST, "bin", "fnos-voice-overlay")
    ov_dst = "/usr/local/bin/fnos-voice-overlay"
    if _P.os.path.isfile(ov_src):
        try:
            _P.shutil.copyfile(ov_src, ov_dst)
            _P.os.chmod(ov_dst, 0o755)
            _P.log("语音浮层 Wayland 程序已部署：" + ov_dst)
        except Exception as e:
            _P.log("语音浮层程序部署失败：%r" % (e,))
    # Wayland 鼠标箭头浮层：真 ARGB 小窗，cage 按坐标置顶摆放
    pov_src = _P.os.path.join(_P.APPDEST, "bin", "fnos-pointer-overlay")
    pov_dst = "/usr/local/bin/fnos-pointer-overlay"
    if _P.os.path.isfile(pov_src):
        try:
            _P.shutil.copyfile(pov_src, pov_dst)
            _P.os.chmod(pov_dst, 0o755)
            _P.log("鼠标箭头 Wayland 程序已部署：" + pov_dst)
        except Exception as e:
            _P.log("鼠标箭头程序部署失败：%r" % (e,))
    # 语音输入后台：独立进程，启动器只按绝对路径拉起。放 /usr/local/bin
    # 同样是为了升级时不被 /var/apps 的删目录带走。
    voice_files = (
        ("voice_input.py", "fnos-tv-voice-input.py", 0o755),
        # 常驻识别服务：模型在桌面会话里只加载一次，语音键不再每次重载
        ("voice_asr_server.py", "fnos-tv-asr-server.py", 0o755),
        ("voice_trigger.py", "fnos-tv-voice-trigger", 0o755),
        ("music_voice.py", "fnos-tv-voice-music.py", 0o755),
        ("fnos_tv_voice_intent.py", "fnos_tv_voice_intent.py", 0o644),
        # 本地曲库索引匹配：音乐场景下裸歌名（不带「播放」）直接命中点歌
        ("fnos_tv_music_lookup.py", "fnos_tv_music_lookup.py", 0o644),
        # 常驻唤醒词监听（启动器按绝对路径拉起）
        ("wake_word.py", "fnos-tv-wake-word.py", 0o755),
        # 原生 TV 应用统一鼠标点击分发（各应用 main 里安装一次）
        ("tv_pointer_click.py", "tv_pointer_click.py", 0o644),
        # 麦克风选源 + 回声消除：语音键和唤醒共用，少一份就有一路听回环
        ("tv_audio_sources.py", "tv_audio_sources.py", 0o644),
        # 设备热插拔监听（pactl subscribe）：启动器和唤醒进程各订一份，
        # 少了它插拔声卡只能等 5~15 秒的轮询，中间那段时间声音会落到没了的设备上
        ("tv_audio_devices.py", "tv_audio_devices.py", 0o644),
        # 语音能力声明：启动器/面板共用的 schema 与匹配（纯标准库，0644 即可）
        ("fnos_tv_voice_registry.py", "fnos_tv_voice_registry.py", 0o644),
        # socket / http 落地调用器（启动器用 QProcess 起，必须可执行）
        ("voice_call.py", "fnos-tv-voice-call", 0o755),
        # 显示模式：解析 xrandr / 挑档位 / 读写 display.json，启动器与面板共用
        ("tv_display.py", "tv_display.py", 0o644),
        # 插件体系：清单/注册表、进程宿主、磁贴渲染、作者 SDK；
        # 安装 CLI 由 config/resource usr-local-linker 暴露为 fnos-tv-plugin。
        ("fnos_tv_plugin.py", "fnos_tv_plugin.py", 0o644),
        ("fnos_tv_plugin_host.py", "fnos_tv_plugin_host.py", 0o644),
        # 本机回环口令（审计 FNTV-17）：启动器、语音问答客户端、光鸭反代、
        # 语音登记 CLI 都要带这个头，模块得跟它们同目录（/usr/local/bin）。
        ("local_auth.py", "local_auth.py", 0o644),
        ("fnos_tv_tile.py", "fnos_tv_tile.py", 0o644),
        # 宠物（kind=pet）：启动器那条 import 是四连，少这一个整组都废——
        # 表现是天气/仪表盘磁贴一起消失，日志只有一行「插件模块未加载」。
        # 2.7.20 装机就是这个样子（漏在本表里）。
        ("fnos_tv_pet.py", "fnos_tv_pet.py", 0o644),
        ("pet_rig.py", "pet_rig.py", 0o644),
        ("fnos_tv_pet_rig.py", "fnos_tv_pet_rig.py", 0o644),
        # 首页 5×4 网格的落位算法：启动器和面板共用（面板拖动预览要跟电视一致）
        ("tv_home_grid.py", "tv_home_grid.py", 0o644),
        ("fntv_plugin.py", "fntv_plugin.py", 0o644),
    )
    # 公共契约包：所有进程都 import 它，整目录铺到运行时 /usr/local/bin
    # （入口脚本同目录，import 直接能找到）；旧 root 架构才额外写一份到
    # /usr/lib/fntv/python，包用户模式不再写宿主目录。
    contracts_src = _P.os.path.join(_P.APPDEST, "lib", "fntv_contracts")
    if _P.os.path.isdir(contracts_src):
        dst_dirs = ["/usr/local/bin/fntv_contracts"]
        if not _P.PACKAGE_MODE:
            dst_dirs.append("/usr/lib/fntv/python/fntv_contracts")
        for dst_dir in dst_dirs:
            try:
                if _P.os.path.isdir(dst_dir):
                    _sh.rmtree(dst_dir)
                _sh.copytree(contracts_src, dst_dir,
                             ignore=_sh.ignore_patterns("__pycache__", "*.pyc"))
                for root, _dirs, files in _P.os.walk(dst_dir):
                    _P.os.chmod(root, 0o755)
                    for f in files:
                        _P.os.chmod(_P.os.path.join(root, f), 0o644)
                _P.log("契约包已部署：" + dst_dir)
            except Exception as e:                 # noqa: BLE001
                _P.log("契约包部署失败（%s）：%r" % (dst_dir, e))
    else:
        _P.log("契约包源缺失：%s（所有进程将无法启动）" % contracts_src)

    for src_name, dst_name, mode in voice_files:
        src_path = _P.os.path.join(_P.APPDEST, "server", src_name)
        dst_path = _P.os.path.join("/usr/local/bin", dst_name)
        if _P.os.path.islink(dst_path):
            # 已由 fnOS 按 config/resource usr-local-linker 创建稳定软链，不覆盖
            continue
        if _P.os.path.exists(src_path):
            _P.shutil.copyfile(src_path, dst_path)
            _P.os.chmod(dst_path, mode)
        else:
            _P.log("%s 缺失，对应语音能力不可用（不影响启动）" % src_name)
    # 离线识别：Vosk 中文小模型 + 内嵌 Python 依赖，TTS 与拼音表给唤醒回应语用。
    # 安装会清空 /usr/local/share/fnos-tv（实测升级后整个目录被删，只剩下次生成的
    # assets），所以每次 install 都要补；模型目录已在则跳过，避免反复拷 66MB。
    # voice-py 是 Python 依赖目录：升级后如果还在（部分升级路径不删）也要增量
    # 合并，不能整段跳过，否则新版补进去的模块会缺席。
    voice_assets = _P.os.path.join(_P.APPDEST, "server", "voice-assets")
    # 模型与 libvosk.so 不再随包：安装后由面板下载到 fnos-tv-voice 并软链。
    for name in ("voice-py", "tts", "pinyin"):
        src_path = _P.os.path.join(voice_assets, name)
        dst_path = _P.os.path.join("/usr/local/share/fnos-tv", name)
        if not _P.os.path.isdir(src_path):
            continue
        if _P.os.path.isdir(dst_path) and name != "voice-py":
            continue
        try:
            _P.shutil.copytree(src_path, dst_path, dirs_exist_ok=(name == "voice-py"))
            for root, _dirs, files in _P.os.walk(dst_path):
                _P.os.chmod(root, 0o755)
                for f in files:
                    fp = _P.os.path.join(root, f)
                    exe = f.endswith(".so") or ".so." in f or f == "espeak-ng"
                    _P.os.chmod(fp, 0o755 if exe else 0o644)
            _P.log("离线语音引擎已部署：%s" % name)
        except Exception as exc:      # noqa: BLE001 — 语音次要，别拖垮桌面安装
            _P.log("离线语音引擎部署失败 %s：%r" % (name, exc))
    _deploy_edge_tts_bundle(voice_assets)
    # P2：随包第三方声明与许可证全文跟着语音资源一起落到 /usr/local/share/fnos-tv
    # （该目录升级会被清空重建，所以每次安装都要补，且不依赖上面的目录是否存在）。
    notices_src = _P.os.path.join(voice_assets, "THIRD_PARTY_NOTICES.md")
    notices_dst = _P.os.path.join("/usr/local/share/fnos-tv", "THIRD_PARTY_NOTICES.md")
    lic_src = _P.os.path.join(voice_assets, "licenses")
    lic_dst = _P.os.path.join("/usr/local/share/fnos-tv", "licenses")
    try:
        if _P.os.path.isfile(notices_src):
            _P.os.makedirs(_P.os.path.dirname(notices_dst), exist_ok=True)
            _P.shutil.copyfile(notices_src, notices_dst)
            _P.os.chmod(notices_dst, 0o644)
        if _P.os.path.isdir(lic_src):
            _P.shutil.copytree(lic_src, lic_dst, dirs_exist_ok=True)
            for root, _dirs, files in _P.os.walk(lic_dst):
                _P.os.chmod(root, 0o755)
                for f in files:
                    _P.os.chmod(_P.os.path.join(root, f), 0o644)
            _P.log("随包第三方许可证已部署：%s" % lic_dst)
    except Exception as exc:          # noqa: BLE001 — 声明文件次要，别拖垮安装
        _P.log("随包第三方声明部署失败：%r" % (exc,))
    # 桌面宠物的贴图（骨骼版「豆芽」）：宠物插件必须是单文件、不允许带图片目录，
    # 所以贴图随包发到 /usr/local/share/fnos-tv/pet/<id>/，由启动器按 id 找。
    pet_assets = _P.os.path.join(_P.APPDEST, "server", "pet-assets")
    if _P.os.path.isdir(pet_assets):
        for name in sorted(_P.os.listdir(pet_assets)):
            src_path = _P.os.path.join(pet_assets, name)
            if not _P.os.path.isdir(src_path):
                continue
            dst_path = _P.os.path.join("/usr/local/share/fnos-tv/pet", name)
            try:
                _P.shutil.copytree(src_path, dst_path, dirs_exist_ok=True)
                for root, _dirs, files in _P.os.walk(dst_path):
                    _P.os.chmod(root, 0o755)
                    for f in files:
                        _P.os.chmod(_P.os.path.join(root, f), 0o644)
                _P.log("宠物贴图已部署：pet/%s" % name)
            except Exception as exc:      # noqa: BLE001 — 贴图缺失只是没宠物，不许拖垮安装
                _P.log("宠物贴图部署失败 %s：%r" % (name, exc))
    # 必须放在拷贝之后：voice-py 是增量合并，包里已经不带 sense/ sherpa 了，
    # 旧文件不会因为「新版没有」而消失，只能显式删。
    freed = _P.keep_voice_assets()
    if freed > 0:
        _P.log("精简版语音资源回收 %.0fMB" % freed)
    try:
        _P.voice_migrate_legacy()
    except Exception as _exc:          # noqa: BLE001 — 迁移失败不挡安装
        _P.log("旧版语音模型迁移异常：%r" % (_exc,))
    # 目录已存在时上面的拷贝整段跳过，但可执行位必须每次都对上：升级到这里
    # 的用户，tts 目录是上一版留下的 644 二进制，合成会直接 EACCES。
    tts_bin = "/usr/local/share/fnos-tv/tts/espeak-ng"
    if _P.os.path.isfile(tts_bin):
        try:
            _P.os.chmod(tts_bin, 0o755)
        except OSError:
            pass
    # 播放器控制条（自绘 ass 底栏）。
    osc_src = _P.os.path.join(_P.APPDEST, "server", "fnos_osc.lua")
    if _P.os.path.exists(osc_src):
        osc_dst = "/usr/local/bin/fnos_osc.lua"
        _P.shutil.copyfile(osc_src, osc_dst)
        _P.os.chmod(osc_dst, 0o644)
        _P.log("TV 播放器控制条已部署：" + osc_dst)
    else:
        _P.log("fnos_osc.lua 缺失，播放器退回 mpv 自带 OSC")
    # 显示 GPU 选择模块：启动器/直播都从同目录 import。
    vg_src = _P.os.path.join(_P.APPDEST, "server", "vaapi_gpu.py")
    if _P.os.path.exists(vg_src):
        vg_dst = "/usr/local/bin/vaapi_gpu.py"
        _P.shutil.copyfile(vg_src, vg_dst)
        _P.os.chmod(vg_dst, 0o644)
        _P.log("TV 显示 GPU 选择模块已部署：" + vg_dst)
    else:
        _P.log("vaapi_gpu.py 缺失，GPU 选择退回默认")
    # 遥控器语音键模块：启动器从同目录 import。漏部署的话 tv_remote_keys
    # 为 None，语音键一路静默 —— 正是这次要根治的那种「按了没反应也没日志」。
    rk_src = _P.os.path.join(_P.APPDEST, "server", "tv_remote_keys.py")
    if _P.os.path.exists(rk_src):
        rk_dst = "/usr/local/bin/tv_remote_keys.py"
        _P.shutil.copyfile(rk_src, rk_dst)
        _P.os.chmod(rk_dst, 0o644)
        _P.log("TV 遥控器按键模块已部署：" + rk_dst)
    else:
        _P.log("tv_remote_keys.py 缺失，遥控器语音键不可用（不影响启动）")
    # 语音问答：启动器用 QProcess 拉它，它再去请求面板的 /api/ai/chat。
    # 漏部署不影响启动，只会让「问一下…」一直转圈，所以日志里写明。
    ai_src = _P.os.path.join(_P.APPDEST, "server", "voice_ai.py")
    if _P.os.path.exists(ai_src):
        ai_dst = "/usr/local/bin/fnos-tv-voice-ai.py"
        _P.shutil.copyfile(ai_src, ai_dst)
        _P.os.chmod(ai_dst, 0o644)
        _P.log("TV 语音问答模块已部署：" + ai_dst)
    else:
        _P.log("voice_ai.py 缺失，语音问答不可用（不影响启动）")
    # 音量模块：启动器/直播/播放器共用的唯一实现 + 会话级抓键，必须同目录
    if _P.ensure_tv_volume():
        _P.log("TV 音量模块已部署：" + _P.TV_VOLUME_MODULE)
    # TV 注入/焦点/播放器 JS：启动器按自身路径加载，必须同目录部署。
    # tv_inject.js 曾漏部署 → 启动器只能回退到内嵌旧副本（与磁盘差 64 行，
    # 登录页跳过、8765 让路等修复全部失效），这是「改完不生效」的根因。
    for name, dest in (("tv_inject.js", "/usr/local/bin/tv_inject.js"),
                       ("tv_native.js", _P.TV_NATIVE_JS_PATH),
                       ("tv_player_remote.js", _P.TV_PLAYER_REMOTE_PATH),
                       ("tv_login_helper.js", _P.TV_LOGIN_HELPER_PATH)):
        src_extra = _P.os.path.join(_P.APPDEST, "server", name)
        if _P.os.path.exists(src_extra):
            _P.shutil.copyfile(src_extra, dest)
            _P.os.chmod(dest, 0o644)
        else:
            _P.log(name + " 缺失，对应功能降级（不影响启动）")
    if _P.PACKAGE_MODE:
        try:
            import fnos_tv_bundle as _bundle
            _P.atomic_write(_P.TV_SESSION, _bundle.PACKAGE_TV_SESSION, mode=0o755)
        except Exception as _exc:
            _P.log("写包用户会话脚本失败：%r" % (_exc,))
            _P.atomic_write(_P.TV_SESSION, _P.TV_SESSION_BODY, mode=0o755)
    else:
        _P.atomic_write(_P.TV_SESSION, _P.TV_SESSION_BODY, mode=0o755)
        _P.ensure_openbox_rc()
    _P.log("已部署 TV 会话入口与启动器：%s" % _P.TV_LAUNCHER)
    # 部署完立刻落清单：卸载时应用目录已不存在，只有这份清单能把上面这些
    # 文件（含以后新增的）点对点清掉。
    _P.record_ship_paths()
    return True


def ensure_openbox_rc():
    """生成 openbox 配置：kiosk 窗口无边框 + 普通层。

    为什么不用 Qt 的 FramelessWindowHint：xcb 平台下它会加
    _KDE_NET_WM_WINDOW_TYPE_OVERRIDE，openbox 把这种窗口当「不受管理、永远
    置顶」，mpv 的 --ontop 叠层永远被压在下面——而 A 级 shim（mpv 只当渲染层，
    叠在网页 <video> 区域上）必须能让 mpv 盖住启动器。
    所以改由窗口管理器按 class 规则去边框，窗口本身保持普通类型。
    """
    try:
        with open("/etc/xdg/openbox/rc.xml", encoding="utf-8") as fh:
            txt = fh.read()
    except OSError as exc:
        _P.log("读取 openbox 配置失败（用系统默认）：%r" % (exc,))
        return False
    rule = ('    <application class="fnos-tv-launcher">\n'
            '      <decor>no</decor>\n'
            '      <layer>normal</layer>\n'
            '    </application>\n')
    if 'class="fnos-tv-launcher"' not in txt:
        marker = "</applications>"
        if marker not in txt:
            _P.log("openbox 配置里没有 </applications>，跳过规则注入")
            return False
        txt = txt.replace(marker, rule + "  " + marker, 1)
    _P.atomic_write(_P.TV_OPENBOX_RC, txt, mode=0o644)
    return True


def set_greeter_last_session(de):
    """把 lightdm-gtk-greeter 记住的「上次会话」改成指定桌面。

    真机实测（用户反馈「切来切去一直都在 LXDE」）：面板切换桌面后
    lightdm 重启出登录界面，greeter 会预选它自己记的 last-session
    （state 文件里往往是切换前的旧会话），用户输密码登录就又进了
    旧桌面——default-session 只对自动登录生效，管不到手动登录的预选。
    所以切完桌面必须同步改写这个 state。"""
    sid = _P.de_session_id(de)
    if not sid:
        return
    try:
        try:
            with open(_P.GREETER_STATE, encoding="utf-8") as fh:
                lines = fh.readlines()
        except OSError:
            lines = ["[greeter]\n"]
        out, found = [], False
        for ln in lines:
            if ln.startswith("last-session="):
                out.append("last-session=%s\n" % sid)
                found = True
            else:
                out.append(ln)
        if not found:
            if out and not out[-1].endswith("\n"):
                out[-1] += "\n"
            out.append("last-session=%s\n" % sid)
        _P.os.makedirs(_P.os.path.dirname(_P.GREETER_STATE), exist_ok=True)
        _P.atomic_write(_P.GREETER_STATE, "".join(out), mode=0o644)
        _P.log("greeter 预选会话已设为 %s" % sid)
    except Exception as exc:
        _P.log("写 greeter state 失败：%s" % exc)


def ensure_session_entry(de="tv"):
    """写 /usr/share/xsessions 下的会话入口。

    lightdm 的 autologin-session 认的是这个文件名。文件不在时 lightdm 会报
    「Failed to find session configuration <id>」并退回登录界面——真机踩过：
    卸载(保留配置)删掉入口文件后 lightdm 被任何东西拉起一次，就停在登录框，
    之后即便重装、配置写回来了，那次已经起来的 greeter 也不会自己换成桌面。
    """
    path = _P.DE_SESSION_FILE.get(de)
    if not path:
        return False
    if _P.os.path.exists(path):
        return True
    try:
        _P.os.makedirs(_P.os.path.dirname(path), exist_ok=True)
        _P.atomic_write(path, _P.TV_XSESSIONS_BODY, mode=0o644)
        _P.log("已补齐桌面会话入口 %s" % path)
    except OSError as exc:
        _P.log("写会话入口失败：%r" % (exc,))
        return False
    return True


def strip_autologin():
    """只摘掉 drop-in 里的自动登录项，保留 root 登录等其它设置。

    删会话入口的地方必须一起摘，否则留下的是一个指向不存在会话的自动登录。
    """
    try:
        with open(_P.LIGHTDM_DROPIN, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return False
    kept = [ln for ln in lines
            if not ln.startswith(("autologin-user=", "autologin-user-timeout=",
                                  "autologin-session="))]
    if kept == lines:
        return False
    try:
        _P.atomic_write(_P.LIGHTDM_DROPIN, "\n".join(kept) + "\n")
        _P.log("已摘掉指向已删除会话的自动登录配置")
    except OSError as exc:
        _P.log("摘自动登录配置失败：%r" % (exc,))
        return False
    return True


def lightdm_dropin_body(root_login, de="tv"):
    """生成我们的 lightdm drop-in 正文（不含日志）。"""
    body = ""
    if root_login == "1":
        body += ("greeter-show-manual-login=true\n"
                 "greeter-hide-users=false\n"
                 "greeter-allow-guest=false\n")
    sid = _P.de_session_id(de)
    if not sid:
        return body
    body += "sessions-directory=/usr/share/xsessions\n"
    body += "default-session=%s\n" % sid
    login_user = _P.read_conf().get("user", "")
    if login_user and login_user != "root":
        body += "autologin-user=%s\n" % login_user
        body += "autologin-user-timeout=0\n"
        body += "autologin-session=%s\n" % sid
    return body


def ensure_lightdm(root_login, de="tv"):
    """登录管理器配置：面板身份交给 helper（它读的是刚写好的桌面配置）。"""
    if _P.PACKAGE_MODE:
        return True
    if not _P.am_root():
        rc, _out = _P.helper("desktop-apply", timeout=30)
        return rc == 0
    return _P._ensure_lightdm_root(root_login, de)


def _ensure_lightdm_root(root_login, de="tv"):
    _P.log("配置登录管理器 LightDM ...")
    if not _P.apt_install(_P.BASE_PKGS):
        return False
    # 卸载时写下的「回退会话」必须清掉，否则重装后它仍然生效：
    # 登录会话会被判成 xfce，lightdm 停在登录界面而不自动进电视桌面。
    try:
        stale = "/etc/lightdm/lightdm.conf.d/50-fnos-desktop-uninstall.conf"
        if _P.os.path.exists(stale):
            _P.os.unlink(stale)
            _P.log("已清除卸载时写入的登录回退配置")
    except OSError:
        pass
    _P.ensure_lightdm_override()
    _P.ensure_pam_systemd()
    # 先落会话入口，再写自动登录：顺序反了就会出现「autologin-session 指向
    # 一个还不存在的会话」，lightdm 当场退回登录界面。
    _P.ensure_session_entry(de)
    if root_login == "1":
        _P.log("已允许手动输入用户名登录（含 root）。")
    # 把所选桌面设为默认会话：装了多个桌面时，greeter 不预选的话用户
    # 很容易登进别的桌面，误以为「装的不是我要的那个」。
    # 会话 ID 取 .desktop 文件名，不是显示名——见 de_session_id()。
    sid = _P.de_session_id(de)
    if sid:
        _P.log("已将默认登录会话设为 %s。" % sid)
        # 自动登录：电视没有键盘，停在登录界面等于开不了机。按配置的登录
        # 用户启用自动登录，开机/重启都能直接落到 TV 桌面。
        login_user = _P.read_conf().get("user", "")
        if login_user and login_user != "root":
            _P.log("已启用自动登录：用户 %s，会话 %s" % (login_user, sid))
    body = _P.lightdm_dropin_body(root_login, de)
    if body:
        _P.atomic_write(_P.LIGHTDM_DROPIN, "[Seat:*]\n" + body)
    elif _P.os.path.exists(_P.LIGHTDM_DROPIN):
        _P.os.unlink(_P.LIGHTDM_DROPIN)
        _P.log("已恢复 LightDM 默认（不允许 root 直接登录）。")
    return True


def stop_user_session_units(user):
    """停掉图形会话遗留的用户级 systemd 单元。

    linger=yes 时用户 systemd 实例不会随会话退出，GNOME 拉起的 gvfs / at-spi /
    tumblerd 等会留下来。它们在桌面关闭后没有任何用途，逐个停掉（不动用户下载类
    服务，那些由系统级 systemd 管理）。
    """
    if not user:
        return []
    try:
        uid = int(_P.run(["id", "-u", user], timeout=8)[1].strip())
    except (ValueError, IndexError):
        return []
    units = ("at-spi-dbus-bus.service", "gvfs-daemon.service",
             "gvfs-metadata.service", "gvfs-udisks2-volume-monitor.service",
             "tumblerd.service", "gpg-agent.service")
    stopped = []
    for unit in units:
        rc, _ = _P.run(["runuser", "-u", user, "--", "env",
                     "XDG_RUNTIME_DIR=/run/user/%d" % uid,
                     "systemctl", "--user", "stop", unit], timeout=15)
        if rc == 0:
            stopped.append(unit)
    return stopped


def lightdm_pullers():
    """反向依赖里、会把 lightdm 一起拉起来的服务单元。

    实测坑：fnOS 自带的 x11vnc.service 里有 Wants=lightdm.service 且
    WantedBy=multi-user.target，所以只要它开着，开机必然进图形界面。
    """
    if not _P.systemd_probe():
        return []
    rc, out = _P.run(["systemctl", "list-dependencies", "--reverse", "lightdm.service",
                   "--plain", "--no-pager"], timeout=12)
    if rc != 0:
        return []
    units = []
    for line in out.splitlines()[1:]:
        name = line.strip().split(" ")[0]
        if not name.endswith(".service") or name == "lightdm.service":
            continue
        # 只处理 /etc 下由本机定义的单元，不碰 /lib 里的发行版/关键服务
        frag = _P.run(["systemctl", "show", "-p", "FragmentPath", "--value", name],
                   timeout=8)[1].strip()
        if frag.startswith("/etc/systemd/system/"):
            units.append(name)
    return units


def disable_pullers():
    """停用并禁用会把桌面拉起来的服务（记录下来，便于恢复）。"""
    units = _P.lightdm_pullers()
    if not units:
        return []
    conf = _P.read_conf()
    done = [u for u in conf.get("disabled_units", "").split(",") if u]
    stopped = []
    for unit in units:
        _P.log("停用依赖桌面的服务：%s" % unit)
        if unit not in done:
            _P.systemctl("disable", unit, timeout=25)
            done.append(unit)
        _P.systemctl("stop", unit, timeout=30)
        stopped.append(unit)
    conf["disabled_units"] = ",".join(done)
    _P.write_conf(conf)
    return stopped


def restore_pullers():
    """恢复本应用曾经停用的服务。"""
    conf = _P.read_conf()
    units = [u for u in conf.get("disabled_units", "").split(",") if u]
    if not units:
        return []
    restored = []
    for unit in units:
        _P.log("恢复服务：%s" % unit)
        _P.systemctl("enable", unit, timeout=25)
        _P.systemctl("start", unit, timeout=30)
        restored.append(unit)
    conf["disabled_units"] = ""
    _P.write_conf(conf)
    return restored


def plymouth_lock(timeout=120):
    """串行化「改启动主题」这件事，返回可用的文件对象（用完关掉即解锁）。

    拿不到锁就等，最多 timeout 秒；超时也照常继续——宁可冒险并发一次，
    也不能让安装卡死在一步日志上。
    """
    import fcntl
    _P.os.makedirs(_P.os.path.dirname(_P.PLYMOUTH_LOCK), exist_ok=True)
    fh = open(_P.PLYMOUTH_LOCK, "a+")
    deadline = _P.time.time() + timeout
    while True:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fh
        except OSError:
            if _P.time.time() >= deadline:
                _P.log("等待启动画面锁超时 %ss，继续执行（可能并发重建 initramfs）"
                    % timeout)
                return fh
            _P.time.sleep(0.5)


def plymouth_present():
    for p in ("/usr/sbin/plymouthd", "/sbin/plymouthd", "/usr/bin/plymouth"):
        if _P.os.path.exists(p):
            return True
    return False


def plymouth_active():
    """plymouthd 现在是不是在跑（ping 得通）。"""
    if not _P.plymouth_present():
        return False
    rc, _out = _P.run(["plymouth", "--ping"], timeout=8)
    return rc == 0


def splash_begin():
    """安装 / 首次启动期间先把显示器占住。

    全新机器上从「点了安装」到「桌面画出来」有两三分钟，中间显示器只是一片
    黑或者控制台滚动——真机反馈就是「没看到开机画面，等一分钟直接进了桌面」。
    这里用同一个 plymouth 主题顶上去，装完再交给 X。

    只在当前没有桌面会话时做：升级安装时用户眼前的桌面是活的，plymouth 抢走
    DRM 会直接把它变黑。
    """
    if _P.os.environ.get("FNOS_TV_NO_SPLASH"):
        _P.log("FNOS_TV_NO_SPLASH 已设置，安装期间不占屏")
        return False
    if not _P.plymouth_present():
        _P.log("系统里没有 plymouth，安装期间不占屏")
        return False
    if not _P.os.path.isdir(_P.PLYMOUTH_THEME_DIR):
        _P.log("启动主题尚未部署，安装期间不占屏")
        return False
    # 升级安装时桌面对着人呢，plymouth 一抢 DRM 屏幕上就黑了；只有「没有图形
    # 界面（全新机器）」才需要顶画面。
    if _P.run(["systemctl", "is-active", "lightdm"], timeout=8)[1].strip() == "active":
        _P.log("lightdm 已在运行，安装期间不占屏")
        return False
    if _P.plymouth_active():
        _P.log("plymouth 已在运行，沿用当前画面")
        return True
    rc, out = _P.run(["plymouthd", "--mode=boot",
                   "--pid-file=/run/plymouth/pid"], timeout=30)
    if rc != 0:
        _P.log("启动 plymouthd 失败 rc=%s：%s" % (rc, out.strip()[-200:]))
        return False
    rc, out = _P.run(["plymouth", "show-splash"], timeout=20)
    if rc != 0:
        _P.log("plymouth show-splash 失败 rc=%s：%s" % (rc, out.strip()[-200:]))
        _P.run(["plymouth", "quit"], timeout=15)
        return False
    _P.log("安装期启动画面已接管显示器")
    return True


def splash_end():
    """把显示器还给控制台 / X：plymouth 拿着 DRM 时 X 起不来。"""
    if not _P.plymouth_present() or not _P.plymouth_active():
        return
    _P.run(["plymouth", "quit"], timeout=20)
    _P.log("安装期启动画面已退出，显示器交给图形界面")


def ensure_plymouth_pkg():
    """没装 plymouth 就装上——否则整台机器连开机画面都没有。"""
    if _P.plymouth_present() and _P.pkg_installed("plymouth"):
        return True
    _P.log("系统里没有 plymouth，尝试安装（开机画面需要它）")
    try:
        _P.apt_install(["plymouth"])
    except Exception as exc:                       # noqa: BLE001
        _P.log("安装 plymouth 异常：%r" % (exc,))
        return False
    if not _P.plymouth_present():
        _P.log("plymouth 仍未就绪，跳过启动画面（不影响桌面）")
        return False
    return True


def splash_prepare():
    """安装一开始就顶画面：装 plymouth、拷主题，不重建 initrd。

    重建 initrd 要好几分钟，那是安装中段的事；但用户点安装的头几分钟（装
    X、装桌面环境）同样是一片黑，这里先把主题摆好、splash 顶上去。
    """
    if _P.os.environ.get("FNOS_TV_NO_SPLASH"):
        _P.log("FNOS_TV_NO_SPLASH 已设置，安装期间不占屏")
        return False
    if _P.run(["systemctl", "is-active", "lightdm"], timeout=8)[1].strip() == "active":
        _P.log("lightdm 已在运行，安装期间不占屏")
        return False
    _P.ensure_plymouth_pkg()
    if not _P.plymouth_present():
        return False
    ok, _changed = _P.deploy_plymouth_theme_files()
    if not ok:
        return False
    try:
        # 这次 plymouthd 立刻就用我们的主题；写进 initramfs 是后面那一步的事
        _P._write_plymouth_conf_theme(_P.PLYMOUTH_THEME_NAME)
    except OSError as exc:
        _P.log("写入启动主题配置失败：%r" % (exc,))
    return _P.splash_begin()


def add_splash_to_grub_line(line):
    """给 GRUB_CMDLINE_LINUX_DEFAULT 那一行补上 quiet splash。

    返回 (新行, 是否命中)。不是这一行就原样返回，注释、其它键一概不动。
    """
    s = line.strip()
    if not s.startswith(_P.GRUB_CMDLINE_LINUX_DEFAULT):
        return line, False
    body = s[len(_P.GRUB_CMDLINE_LINUX_DEFAULT):].strip()
    quote = ""
    if len(body) >= 2 and body[0] in ("'", '"') and body[-1] == body[0]:
        quote = body[0]
        body = body[1:-1]
    words = body.split()
    for word in ("quiet", "splash"):
        if word not in words:
            words.append(word)
    return _P.GRUB_CMDLINE_LINUX_DEFAULT + quote + " ".join(words) + quote, True


def ensure_kernel_splash():
    """内核命令行没有 splash 时补上。

    plymouth 只有在命令行带 splash 时才画图，只写 quiet 的机器会退化成文字
    模式——主题装得再齐，屏幕上也是什么都没有。fnOS 部分版本就是只写 quiet。
    """
    try:
        with open("/proc/cmdline", encoding="utf-8") as fh:
            current = fh.read()
    except OSError:
        return True
    if "splash" in current.split():
        _P.log("内核命令行已带 splash，开机画面可用")
        return True
    _P.log("内核命令行缺少 splash（%s），补进 GRUB 配置" % current.strip()[:200])
    key = _P.GRUB_CMDLINE_LINUX_DEFAULT
    try:
        with open(_P.GRUB_DEFAULT, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        _P.log("读不到 %s，无法自动补 splash" % _P.GRUB_DEFAULT)
        return False
    out = []
    done = False
    for line in lines:
        new_line, matched = _P.add_splash_to_grub_line(line)
        out.append(new_line)
        done = done or matched
    if not done:
        out.append(key + '"quiet splash"')
    _P.atomic_write(_P.GRUB_DEFAULT, "\n".join(out) + "\n", mode=0o644)
    rc, res = _P.run(["update-grub"], timeout=600)
    if rc != 0:
        rc, res = _P.run(["grub-mkconfig", "-o", "/boot/grub/grub.cfg"],
                      timeout=600)
    if rc != 0:
        _P.log("重建 grub 失败 rc=%s：%s" % (rc, res.strip()[-300:]))
        return False
    _P.log("已把 quiet splash 写进内核命令行，重启后生效")
    return True


def _plymouth_theme_now():
    """读 plymouthd.conf 里当前生效的主题名，读不到返回空。"""
    try:
        with open(_P.PLYMOUTH_CONF, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line.startswith("Theme="):
                    return line.split("=", 1)[1].strip()
    except OSError:
        pass
    return ""


def _write_plymouth_conf_theme(name):
    """直接改 plymouthd.conf：plymouth-set-default-theme 不可用时才走这条路。

    只重建 [Daemon] 段里的 Theme=，其余注释与配置原样保留——fnOS 的
    plymouthd.conf 里还留着 ShowDelay 之类的项，整份覆盖会丢。
    """
    lines = []
    try:
        with open(_P.PLYMOUTH_CONF, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        lines = []
    out = []
    done = False
    in_daemon = False
    for line in lines:
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            in_daemon = (s == "[Daemon]")
        elif in_daemon and s.startswith("Theme="):
            out.append("Theme=" + name)
            done = True
            continue
        out.append(line)
    if not done:
        out.append("[Daemon]")
        out.append("Theme=" + name)
    _P.atomic_write(_P.PLYMOUTH_CONF, "\n".join(out) + "\n", mode=0o644)


def _spawn_systemd_oneshot(unit, script, desc):
    """把一段 shell 丢给 systemd 一次性跑完，立刻返回。

    固定 unit 名 + --collect：重复触发时 systemd 会拒掉第二次，那不是失败
    —— 同一件事已经在后台做了，再起一份只会排在锁上白等。
    """
    try:
        _P.os.makedirs(_P.os.path.dirname(_P.PLYMOUTH_REBUILD_LOG), exist_ok=True)
    except OSError:
        pass
    rc, out = _P.run(["systemd-run", "--unit=" + unit, "--collect", "--no-block",
                   "--property=Type=oneshot", "--", "/bin/sh", "-c", script],
                  timeout=30)
    if rc == 0:
        _P.log("%s已排到后台（unit %s）" % (desc, unit))
        return True
    text = (out or "").strip()
    rc2, _ = _P.run(["systemctl", "is-active", "--quiet", unit], timeout=10)
    if rc2 == 0 or "already" in text.lower() or "exists" in text.lower():
        _P.log("%s已在后台排队（unit %s）" % (desc, unit))
        return True
    try:
        _P.subprocess.Popen(["/bin/sh", "-c", script], start_new_session=True,
                         stdin=_P.subprocess.DEVNULL,
                         stdout=_P.subprocess.DEVNULL,
                         stderr=_P.subprocess.DEVNULL)
        _P.log("systemd-run 失败（%s），改为后台进程执行：%s" % (text[:120], desc))
        return True
    except OSError as exc:
        _P.log("%s起不来：%r" % (desc, exc))
        return False


def _spawn_plymouth_rebuild(reason=""):
    """把 initramfs 重建丢到后台跑一次，立刻返回。

    为什么必须后台：2.7.22 真机首次装主题，update-initramfs -u -k all 花了
    3 分 18 秒，整段时间都算在安装队列里，第二次升级直接被挡；而且这一步
    对「当前这台机器能不能用桌面」毫无影响 —— splash 要下次开机才生效。
    重建排队期间自己拿同一把 flock，和卸载脚本互斥，不会并发写 initrd。
    """
    script = (
        "exec 9>>%s\n"
        "flock -w 1200 9 || exit 0\n"
        'echo "$(date "+%%F %%T") 开始重建 initramfs%s" > %s\n'
        "update-initramfs -u -k all >>%s 2>&1\n"
        "rc=$?\n"
        'echo "$(date "+%%F %%T") 重建结束 rc=$rc" >>%s\n'
        % (_P.PLYMOUTH_LOCK, ("：" + reason) if reason else "",
           _P.PLYMOUTH_REBUILD_LOG, _P.PLYMOUTH_REBUILD_LOG, _P.PLYMOUTH_REBUILD_LOG)
    )
    return _P._spawn_systemd_oneshot(_P.PLYMOUTH_REBUILD_UNIT, script,
                                  "initramfs 重建")


def _spawn_plymouth_apply(reason=""):
    """排一个后台任务：等锁释放 → 补部署主题 → 切主题并重建 initramfs。

    升级时 uninstall_init 的 restore-boot-splash 会先删掉
    /usr/share/plymouth/themes/fnos-tv、把默认主题还成 portrait，再重建
    initramfs（三分钟，全程持锁）。安装「步骤 16」不能等它，否则升级又被
    拖住；但也不能就这么跳过 —— 2.7.28 真机就是这么把开机画面弄丢的：
    装完主题目录已经没了，plymouthd.conf 停在 portrait。
    """
    panel_py = _P.os.path.abspath(__file__)
    py = _P.sys.executable or "/usr/bin/python3"
    script = (
        'echo "$(date "+%%F %%T") 开始补部署启动主题%s" >> %s\n'
        "%s %s plymouth-apply >> %s 2>&1\n"
        "rc=$?\n"
        'echo "$(date "+%%F %%T") 补部署结束 rc=$rc" >> %s\n'
        % (("：" + reason) if reason else "", _P.PLYMOUTH_REBUILD_LOG,
           _P.shlex.quote(py), _P.shlex.quote(panel_py), _P.PLYMOUTH_REBUILD_LOG,
           _P.PLYMOUTH_REBUILD_LOG)
    )
    return _P._spawn_systemd_oneshot(_P.PLYMOUTH_APPLY_UNIT, script,
                                  "启动主题补部署")


def _plymouth_set_theme(name, rebuild=None, background=False):
    """把启动主题切成 name，必要时重建 initramfs。调用方负责持锁。

    rebuild=None 表示只在当前主题不是 name 时重建；True/False 强制。
    background=True 时只改主题配置、把重建丢后台（安装路径用它）。
    先用 plymouth-set-default-theme（它会顺带改 plymouthd.conf），它不可用
    或失败时才退化为直接改配置。
    """
    if rebuild is None:
        rebuild = _P._plymouth_theme_now() != name
    if not rebuild:
        _P.log("启动画面已是 %s，跳过重建 initramfs" % name)
        return True

    if background:
        # 不带 -R 只改配置（毫秒级），重建交给后台。
        rc, out = _P.run(["plymouth-set-default-theme", name], timeout=60)
        if rc != 0:
            _P.log("plymouth-set-default-theme %s 失败 rc=%s，退化为只改配置：%s"
                % (name, rc, out.strip()[-200:]))
            try:
                _P._write_plymouth_conf_theme(name)
            except OSError as exc:
                _P.log("写入 plymouthd.conf 失败：%r" % (exc,))
                return False
        _P._spawn_plymouth_rebuild("主题切成 %s" % name)
        return True

    rc, out = _P.run(["plymouth-set-default-theme", name, "-R"], timeout=900)
    if rc != 0:
        _P.log("plymouth-set-default-theme %s 失败 rc=%s，退化为只改配置：%s"
            % (name, rc, out.strip()[-200:]))
        try:
            _P._write_plymouth_conf_theme(name)
        except OSError as exc:
            _P.log("写入 plymouthd.conf 失败：%r" % (exc,))
        return False
    _P.log("启动画面已切换到 %s（initramfs 已重建）" % name)
    return True


def _theme_stamp(root):
    """主题目录的内容指纹：相对路径 + 大小 + mtime。

    只比文件名列表是不够的：改了一张 logo.png 但文件名照旧时，旧逻辑判
    「没变」，initrd 里永远留着老图；反过来文件数一变就重建，3 分钟就白跑。
    copytree 用 copy2 会保留 mtime，所以两边同源时指纹一致。
    """
    out = []
    for root_dir, dirs, files in _P.os.walk(root):
        dirs.sort()
        for name in sorted(files):
            path = _P.os.path.join(root_dir, name)
            try:
                st = _P.os.stat(path)
            except OSError:
                continue
            out.append((_P.os.path.relpath(path, root), st.st_size,
                        st.st_mtime_ns))
    return tuple(out)


def deploy_plymouth_theme_files():
    """把主题拷进 /usr/share/plymouth/themes，并记下原来的主题。

    返回 (ok, changed)：changed 表示主题内容变了、需要重建 initramfs。
    不重建 initrd，所以很快——安装一开始就能用它把画面顶上去。
    """
    src = _P.os.path.join(_P.APPDEST, "server", "tv-assets", "plymouth")
    if not _P.os.path.isdir(src):
        _P.log("包内缺少启动画面资源（tv-assets/plymouth），跳过。")
        return False, False
    changed = True
    try:
        if _P.os.path.isdir(_P.PLYMOUTH_THEME_DIR):
            try:
                changed = _P._theme_stamp(_P.PLYMOUTH_THEME_DIR) != _P._theme_stamp(src)
            except OSError:
                changed = True
            _P.shutil.rmtree(_P.PLYMOUTH_THEME_DIR, ignore_errors=True)
        _P.shutil.copytree(src, _P.PLYMOUTH_THEME_DIR)
        for root_dir, _dirs, files in _P.os.walk(_P.PLYMOUTH_THEME_DIR):
            _P.os.chmod(root_dir, 0o755)
            for name in files:
                _P.os.chmod(_P.os.path.join(root_dir, name), 0o644)
    except OSError as exc:
        _P.log("部署启动画面主题失败：%r（继续安装）" % (exc,))
        return False, False

    # 只在第一次装时记原主题：升级不能被自己覆盖，否则卸载时还原成自己
    try:
        if not _P.os.path.exists(_P.PLYMOUTH_BAK):
            prev = _P._plymouth_theme_now()
            if prev and prev != _P.PLYMOUTH_THEME_NAME:
                _P.os.makedirs(_P.os.path.dirname(_P.PLYMOUTH_BAK), exist_ok=True)
                _P.atomic_write(_P.PLYMOUTH_BAK, prev + "\n", mode=0o644)
                _P.log("已记下原启动主题：%s（卸载时还原）" % prev)
    except OSError as exc:
        _P.log("记录原启动主题失败：%r" % (exc,))
    return True, changed


def _plymouth_busy():
    """锁现在是否被别人占着（后台重建 / 卸载还原正在跑）。"""
    import fcntl
    try:
        _P.os.makedirs(_P.os.path.dirname(_P.PLYMOUTH_LOCK), exist_ok=True)
        fh = open(_P.PLYMOUTH_LOCK, "a+")
    except OSError:
        return False
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        return False
    except OSError:
        return True
    finally:
        fh.close()


def ensure_plymouth_theme():
    """部署并启用「老米TV桌面」启动画面。

    换主题要重建 initramfs（splash 在 initrd 里就已经开工了），这一步真机
    实测能到 3 分 18 秒。安装路径一律不在这里等：只改主题配置，重建丢后台
    （_spawn_plymouth_rebuild），否则安装队列被占着，紧接着的第二次升级会被
    「已有安装任务在运行」拒掉。整段都是尽力而为：机器上没有 plymouth、
    重建失败，都只记日志。
    """
    _P.ensure_plymouth_pkg()
    if not _P.plymouth_present():
        _P.log("系统里没有 plymouth，跳过启动画面（不影响桌面）。")
        return True
    src = _P.os.path.join(_P.APPDEST, "server", "tv-assets", "plymouth")
    if not _P.os.path.isdir(src):
        return True

    # 锁被占说明重建正在跑（后台任务或卸载还原）。这时既不能等（2.7.26 真机：
    # 同步 plymouth_lock 把「步骤 16」从 2 秒拖到 6 分钟，比原来的同步重建还慢），
    # 也不能 rmtree 主题目录 —— mkinitramfs 正读着里面的图。
    if _P._plymouth_busy():
        _P._spawn_plymouth_apply("等卸载侧的还原跑完再补")
        _P.log("initramfs 正在后台重建，本次只确认主题配置（不重建、不动主题目录）")
    else:
        # 从拷贝主题到重建 initramfs 全程持锁：卸载时的还原在另一边做同一件事，
        # 并发重建会把 initrd 写坏。
        lock = _P.plymouth_lock(timeout=60)
        try:
            ok, changed = _P.deploy_plymouth_theme_files()
            if not ok:
                return True
            _P._plymouth_set_theme(_P.PLYMOUTH_THEME_NAME, rebuild=changed,
                                background=True)
        finally:
            lock.close()

    # 主题归位只是「有画面」的一半：命令行不带 splash，plymouth 全程文字模式。
    _P.ensure_kernel_splash()

    # 2.7.92：这里以前写 After=lightdm.service，但 lightdm.service 本身有
    # After=plymouth-quit.service 和 OnFailure=plymouth-quit.service，两边
    # 一合就是 systemd ordering cycle：`systemctl restart lightdm` 直接被拒
    # （Found ordering cycle on plymouth-quit.service/stop），干净 VM 首装后
    # 桌面永远起不来，面板上只看到「无图形会话」。lightdm 启动时会自己
    # quit plymouth（单元注释写明了），所以这个 drop-in 本来就不需要；
    # 这里顺手把老版本写下的清掉。
    try:
        if _P.os.path.exists(_P.PLYMOUTH_QUIT_DROPIN):
            _P.os.unlink(_P.PLYMOUTH_QUIT_DROPIN)
            try:
                _P.os.rmdir(_P.os.path.dirname(_P.PLYMOUTH_QUIT_DROPIN))
            except OSError:
                pass
            _P.run(["systemctl", "daemon-reload"], timeout=60)
            _P.log("已移除 plymouth-quit 的 After=lightdm 依赖（ordering cycle）")
    except OSError as exc:
        _P.log("清理 plymouth-quit 依赖失败：%r" % (exc,))
    return True


def restore_plymouth_theme():
    """卸载时把启动画面还给原来那个主题。"""
    if not _P.plymouth_present():
        return True
    prev = ""
    try:
        with open(_P.PLYMOUTH_BAK, encoding="utf-8") as fh:
            prev = (fh.readline() or "").strip()
    except OSError:
        prev = ""
    lock = _P.plymouth_lock()
    try:
        if prev:
            _P._plymouth_set_theme(prev, rebuild=True)
    finally:
        lock.close()
    try:
        if _P.os.path.isdir(_P.PLYMOUTH_THEME_DIR):
            _P.shutil.rmtree(_P.PLYMOUTH_THEME_DIR, ignore_errors=True)
            _P.log("已移除本应用的启动主题目录")
        if _P.os.path.exists(_P.PLYMOUTH_QUIT_DROPIN):
            _P.os.unlink(_P.PLYMOUTH_QUIT_DROPIN)
            try:
                _P.os.rmdir(_P.os.path.dirname(_P.PLYMOUTH_QUIT_DROPIN))
            except OSError:
                pass
        if _P.os.path.exists(_P.PLYMOUTH_BAK):
            _P.os.unlink(_P.PLYMOUTH_BAK)
        _P.run(["systemctl", "daemon-reload"], timeout=60)
    except OSError as exc:
        _P.log("清理启动画面残留失败：%r" % (exc,))
    return True


def cmd_plymouth_apply():
    """后台收尾（CLI）：等锁 → 补部署主题 → 切主题并重建 initramfs。

    由 _spawn_plymouth_apply 排到 systemd 里跑。这里是同步的 —— 反正整段
    已经在后台进程里，不再占安装队列。
    """
    lock = _P.plymouth_lock(timeout=1800)
    try:
        ok, _changed = _P.deploy_plymouth_theme_files()
        if not ok:
            _P.log("后台补部署启动主题失败：包内资源缺失")
            return 1
        _P._plymouth_set_theme(_P.PLYMOUTH_THEME_NAME, rebuild=True)
        try:
            _P.ensure_kernel_splash()
        except Exception as exc:
            _P.log("补部署时确认内核 splash 参数失败：%r" % (exc,))
        _P.log("后台补部署启动主题完成")
        return 0
    finally:
        lock.close()


def apply_autostart(enable):
    """开机自启开关：面板身份走 helper，安装期（root）直接改。

    返回是否成功（原来是恒 True，现在如实反映 helper 的失败）。
    """
    if _P.PACKAGE_MODE:
        val = "1" if str(enable) == "1" else "0"
        try:
            import fnos_tv_bundle as _bundle
            rt = _bundle.runtime_root(_P.PKGVAR)
            pid = _bundle.read_pidfile(_P.os.path.join(rt, "supervisor.pid"))
            if pid:
                ok, _err = _bundle.request_control(
                    "set-autostart", timeout=25, extra={"enabled": val == "1"})
            else:
                ok = True
        except Exception as exc:                   # noqa: BLE001
            _P.log("包用户自启切换失败：%r" % (exc,))
            ok = False
        _P.apply_autostart_result(val, ok)
        return ok
    if not _P.am_root():
        rc, _out = _P.helper("autostart", "on" if str(enable) == "1" else "off",
                          timeout=30)
        _P.apply_autostart_result(enable, rc == 0)
        return rc == 0
    return _P._apply_autostart_root(enable)


def apply_autostart_result(enable, ok):
    """把开关结果落盘（helper 单元改的是真实的 lightdm/systemd 状态）。"""
    try:
        conf = _P.read_conf()
        conf["autostart"] = "1" if str(enable) == "1" else "0"
        _P.write_conf(conf)
    except Exception as exc:                       # noqa: BLE001
        _P.log("记录开机自启状态失败：%r" % (exc,))
    return ok


def _apply_autostart_root(enable):
    if enable == "1":
        # 只要打开了自启，就必须保证「入口文件 + 指向它的自动登录」成对存在：
        # 卸载(保留配置)会把两者拆开过，这里按配置重写一次。
        conf = _P.read_conf()
        _P.ensure_session_entry(conf.get("de", "tv"))
        body = _P.lightdm_dropin_body(conf.get("root_login", "0"), conf.get("de", "tv"))
        if body:
            try:
                _P.atomic_write(_P.LIGHTDM_DROPIN, "[Seat:*]\n" + body)
            except OSError as exc:
                _P.log("重写登录配置失败：%r" % (exc,))
        _P.systemctl("enable", "lightdm")
        rc, _ = _P.systemctl("set-default", "graphical.target")
        _P.log("开机自启：已开启（默认启动目标 graphical.target，rc=%s）" % rc)
    else:
        _P.systemctl("disable", "lightdm")
        # 关自启往往紧接着要删会话入口（卸载保留配置就是这条路），
        # 不一起摘掉自动登录，lightdm 一旦被别的服务拉起来就会卡在登录框。
        _P.strip_autologin()
        rc, _ = _P.systemctl("set-default", "multi-user.target")
        _P.log("开机自启：已关闭（默认启动目标 multi-user.target，rc=%s）" % rc)
        if _P.read_conf().get("stop_deps") == "1" and _P.systemd_probe():
            stopped = _P.disable_pullers()
            if stopped:
                _P.log("已一并停用（否则它们会把桌面重新拉起）：%s" % "、".join(stopped))
    return True


def proc_cgroup(pid):
    """读 /proc/<pid>/cgroup 的第一行（cgroup v2 unified 层级）。"""
    try:
        with open("/proc/%d/cgroup" % pid, encoding="utf-8") as fh:
            return fh.readline().strip().split(":", 2)[-1]
    except OSError:
        return ""


def user_pids_snapshot(user):
    """记录某用户当前所有存活 PID，供停止桌面后比对出「会话残留」。"""
    try:
        uid = _P.pwd.getpwnam(user).pw_uid
    except KeyError:
        return set()
    out = set()
    for entry in _P.os.listdir("/proc"):
        if not entry.isdigit():
            continue
        info = _P.proc_status(int(entry))
        if info and info["uid"] == uid:
            out.add(int(entry))
    return out


def proc_status(pid):
    """读 /proc/<pid>/status，返回 uid/ppid/tty/name。

    刻意不用 /proc/<pid>/stat：comm 字段里可能带空格和括号，字段位置
    会随内核版本变动，早期版本按固定下标取 uid，结果杀错了进程
    （实测把 NFS 的 rpc.idmapd 当成会话残留杀掉）。
    """
    try:
        with open("/proc/%d/status" % pid, encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        return None
    out = {}
    for line in text.splitlines():
        key, _, val = line.partition(":")
        val = val.strip()
        if key == "Uid":
            out["uid"] = int(val.split()[0])
        elif key == "PPid":
            out["ppid"] = int(val)
        elif key == "TTY":
            out["tty"] = val
        elif key == "Name":
            out["name"] = val
    if "uid" not in out:
        return None
    out.setdefault("tty", "")
    out.setdefault("name", "")
    return out


def session_leftovers(user, before):
    """找出停止桌面「之前就在、之后仍然存活、且属于图形会话」的进程。

    单靠 PPID 判定会漏掉一大类：被 D-Bus 激活的桌面服务，其父进程是
    systemd --user 而不是 init。实测
        xfconfd  PPid=4005(=systemd --user)  cgroup=user@1000.service/session.slice/dbus.service
    PPID 是 1 的判据完全抓不到它。而用 PPID==1 放宽去抓，又会误杀
    管理员的 sudo（实测真的杀掉了）。

    正确的判别是 cgroup：属于该用户 systemd user 管理器下、且不在任何
    logind 登录会话（session-*.scope，ssh 登录用它）里的进程，才是桌面
    会话自己拉起来的。系统服务在 /system.slice 下，天然被排除。

    条件：
      - 属主是该登录用户，且在停止前的快照内；
      - 没有控制终端（有终端的是用户自己的 SSH 会话）；
      - cgroup 在 user@<uid>.service 之下，或父进程已成 1（自行 daemonize）；
      - 不在系统服务黑名单里。
    """
    out = []
    try:
        uid = _P.pwd.getpwnam(user).pw_uid
    except KeyError:
        return out
    for pid in sorted(before):
        info = _P.proc_status(pid)
        if not info or info["uid"] != uid:
            continue
        if info["tty"] or info["name"] in _P.NEVER_KILL_NAMES:
            continue
        cg = _P.proc_cgroup(pid)
        # 在某个 logind 登录会话里（SSH/控制台）的属于管理员，不碰
        if "session-" in cg:
            continue
        # 只有两类才算桌面会话的产物：
        #   1) D-Bus 按需激活的服务——cgroup 落在用户会话总线的 dbus.service 下，
        #      实测 xfconfd 正是如此，父进程是 systemd --user 而非 init；
        #   2) 自己 daemonize 掉、PPID 已被 init 收养的孤儿。
        # 其余 user@<uid>.service 下的常驻服务（at-spi、xdg-portal、gvfs 等）
        # 是用户会话的基础设施，不该在停桌面时被一并拆掉。
        dbus_activated = "dbus.service" in cg
        if not dbus_activated and info["ppid"] != 1:
            continue
        out.append((pid, info["name"]))
    return out


def kill_session_leftovers(user, before):
    """结束停止桌面后仍存活的会话进程，把内存真正还给系统。"""
    left = _P.session_leftovers(user, before)
    if not left:
        return []
    _P.log("清理会话残留进程：%s"
        % "、".join("PID %d(%s)" % i for i in left))
    for pid, _ in left:
        try:
            _P.os.kill(pid, 15)
        except OSError:
            pass
    _P.time.sleep(2)
    for pid, name in _P.session_leftovers(user, before):
        try:
            _P.os.kill(pid, 9)
            _P.log("强制结束残留进程 PID %d(%s)" % (pid, name))
        except OSError:
            pass
    still = _P.session_leftovers(user, before)
    if still:
        _P.log("仍有残留无法结束：%s" % "、".join("PID %d(%s)" % i for i in still))
    else:
        _P.log("会话残留进程已全部清理。")
    return left


def stuck_x_clients():
    """找出卡在不可中断睡眠(D)的 X 客户端。

    实测坑：Xorg 会在 drm_fb_helper_refresh_console -> fb_set_var 这条路径上
    自己持有 console_lock 再去拿，形成内核自死锁，进程进入 D 状态，
    SIGKILL 也杀不掉，systemctl stop lightdm 会永远卡在 final-sigterm。
    """
    stuck = []
    for entry in _P.os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open("/proc/%s/comm" % entry, encoding="utf-8") as fh:
                comm = fh.read().strip()
            if comm not in ("Xorg", "X", "Xwayland"):
                continue
            with open("/proc/%s/stat" % entry, encoding="utf-8") as fh:
                state = fh.read().rsplit(")", 1)[1].split()[0]
            if state == "D":
                stuck.append((int(entry), comm))
        except OSError:
            continue
    return stuck


def systemd_probe():
    """探测 systemd 是否还能响应。

    内核 console_lock 死锁时 PID 1 也会卡住，此时任何 systemctl 调用都会挂死。
    这里做一次短超时探测并缓存结果，避免状态接口把几十秒耗在等待上。
    """
    if _P.PACKAGE_MODE:
        return True
    now = _P.time.time()
    if _P._SD["ok"] is not None and now - _P._SD["checked"] < _P._SD["ttl"]:
        return _P._SD["ok"]
    rc, _ = _P.run(["systemctl", "show", "-p", "Version", "--value"], timeout=4)
    _P._SD["ok"] = (rc == 0)
    _P._SD["checked"] = now
    if not _P._SD["ok"]:
        _P.log("警告：systemd 无响应，已切换为快速失败模式")
    return _P._SD["ok"]


def _lightdm_state():
    if _P.PACKAGE_MODE:
        try:
            import fnos_tv_bundle as _bundle
            rt = _bundle.runtime_root(_P.PKGVAR)
            if _bundle.desktop_running(rt):
                return "active"
            return "inactive"
        except Exception:                          # noqa: BLE001
            return "inactive"
    rc, out = _P.systemctl("is-active", "lightdm", timeout=8)
    state = out.strip()
    if rc == 124:
        return "systemd-unresponsive"
    return state or "unknown"


def desktop_stop_issue():
    """返回「桌面本该是关的、却没关掉」的原因；无问题返回空字符串。

    注意：桌面处于 active（正在运行）是正常状态，不算问题——只有在
    「正在关闭却卡住(deactivating)」、「内核死锁」或「上次停止失败」时
    才应提示，避免刚装好、桌面正常运行时也弹出「未能停止」的吓人警告。
    """
    state = _P._lightdm_state()
    if _P.PACKAGE_MODE:
        return ""
    if state == "inactive":
        return ""
    if state == "deactivating":
        stuck = _P.stuck_x_clients()
        if stuck:
            return ("内核显示驱动死锁：%s 卡在 D 状态（console_lock 自死锁），"
                    "SIGKILL 无法终止，系统重启后才会彻底释放。"
                    "开机自启已关闭，重启后桌面不会再出现。"
                    % "、".join("PID %d(%s)" % item for item in stuck))
        return "桌面正在关闭但长时间未结束，可能被内核显示驱动卡住，稍后重试或重启。"
    # active / activating / failed：运行中或启动中本身不是「停止失败」。
    return ""


def desktop_action(action):
    t0 = time.monotonic()
    ok, issue = _desktop_action_impl(action)
    try:
        _P.diag.event("开启/关闭桌面", "成功" if ok else "失败",
                      component="panel", target="action=%s" % action,
                      command="desktop_action(%s)" % action,
                      duration_ms=(time.monotonic() - t0) * 1000,
                      error=issue, detail="操作%s" % ("成功" if ok else "失败"))
    except Exception:
        pass
    return ok, issue


def _desktop_action_impl(action):
    P = _P
    if P.PACKAGE_MODE:
        try:
            import fnos_tv_bundle as _bundle
            rt = _bundle.runtime_root(P.PKGVAR)
            if action == "start":
                ok, err = _bundle.request_control("start", timeout=25)
                if not ok:
                    return False, err or "桌面启动失败"
                # 包用户 cage/Xwayland 冷启动（虚拟机软件渲染）可能超过 6 秒；
                # 给足 30 秒等 X0 就绪，超时后再把 Supervisor 记录的真实原因带回去。
                deadline = P.time.time() + 30.0
                while P.time.time() < deadline:
                    if _bundle.desktop_running(rt):
                        return True, ""
                    P.time.sleep(0.2)
                st = _bundle.read_desktop_state(rt)
                why = str(st.get("error") or "").strip()
                if why and why != "桌面启动中":
                    return False, "桌面启动失败：%s" % why
                return False, "桌面进程未起来，请查看 runtime/logs/desktop.log"
            if action == "stop":
                ok, err = _bundle.request_control("stop", timeout=25)
                if not ok:
                    return False, err or "桌面停止失败"
                return True, ""
        except Exception as exc:                   # noqa: BLE001
            return False, "包用户桌面控制异常：%r" % (exc,)
        return False, "未知动作"
    if not P.systemd_probe():
        return False, ("系统管理接口(systemd)无响应，无法启停桌面，"
                       "需重启 NAS 才能恢复。")
    if action == "start":
        issue = P.desktop_stop_issue()
        if issue:
            P.log("拒绝启动：%s" % issue)
            return False, issue
        try:                     # 恢复前先清掉停止标记，看门狗才能继续保活
            P.os.unlink("/run/fnos-desktop/desktop-stopped")
        except OSError:
            pass
        # 电视没有键鼠，lightdm 停在登录框等于没开机。关开机自启时 apply_autostart(0)
        # 会顺手把 drop-in 里的 autologin 摘掉（那是为了「别被别的服务拉起来就卡登录框」），
        # 所以点「开启桌面」这一下必须先把自动登录补回来。
        # 真机证据（laomi 2.5.11 21:40）：只 start lightdm，会话是 lightdm 自己的
        # greeter（session c466），屏幕上一片登录框，用户看到的就是「没画面 / 一串乱码」。
        try:
            conf = P.read_conf()
            if conf.get("de", "tv") == "tv":
                P.ensure_session_entry(conf.get("de", "tv"))
                body = P.lightdm_dropin_body(conf.get("root_login", "0"),
                                           conf.get("de", "tv"))
                if body:
                    P.atomic_write(P.LIGHTDM_DROPIN, "[Seat:*]\n" + body)
                    P.log("开启桌面前已补齐自动登录：用户 %s" % conf.get("user", ""))
        except Exception as exc:                  # noqa: BLE001
            P.log("开启桌面前补自动登录失败：%r" % (exc,))
        rc, out = P.systemctl("start", "lightdm", timeout=60)
        P.log("启动桌面 rc=%s" % rc)
        if rc != 0:
            P.log(out[-800:])
        if P.read_conf().get("stop_deps") == "1":
            restored = P.restore_pullers()
            if restored:
                P.log("已恢复先前停用的服务：%s" % "、".join(restored))
        return rc == 0, ""

    if action == "stop":
        # 停之前先给该用户的进程拍张快照：只有「停之前就在、停之后还活着
        # 且已成孤儿」的才算会话残留，据此精准清理，不误伤 NFS 等系统服务。
        before = P.user_pids_snapshot(P.read_conf().get("user", ""))
        # 先给外部看门狗打标记：novnc-bridge.sh 之类的保活脚本看到这个文件
        # 就不会再去拉 x11vnc（x11vnc 的 Wants=lightdm 会把桌面拉回来）。
        try:
            P.os.makedirs("/run/fnos-desktop", exist_ok=True)
            with open("/run/fnos-desktop/desktop-stopped", "w") as fh:
                fh.write("1\n")
        except OSError as exc:
            P.log("写桌面停止标记失败：%r" % (exc,))
        # 必须先停「会把 lightdm 拉起来的服务」（x11vnc 等），否则会出现：
        # 停了 lightdm → X 没了 → x11vnc 退出 → Restart=always 3 秒后重启 →
        # 它的 Wants=lightdm.service 把 lightdm 又拉起来 → 看起来「怎么都关不掉」。
        if P.read_conf().get("stop_deps") == "1":
            stopped_early = P.disable_pullers()
            if stopped_early:
                P.log("先停用依赖桌面的服务：%s" % "、".join(stopped_early))
        # 不要 chvt：切 VT 会走 show_cons_active / drm_fb_helper 这条路径，
        # 一旦 console_lock 已被 Xorg 持有，chvt 与 systemd(PID 1) 都会被拖进
        # 同一个内核自死锁（实测把 PID 1 拖成了 D 状态）。
        # 这里只正常结束 seat0 上的图形会话，再停 lightdm。
        P.run(["loginctl", "terminate-seat", "seat0"], timeout=20)
        rc, out = P.systemctl("stop", "lightdm", timeout=40)
        P.log("关闭桌面 rc=%s" % rc)
        if rc != 0:
            P.log(out[-800:])
        if P._lightdm_state() != "inactive":
            # 升级：强杀 lightdm cgroup 内残留进程，让 systemd 尽快收敛
            P.log("常规停止未完成，升级为 SIGKILL 清理 ...")
            P.run(["systemctl", "kill", "-s", "SIGKILL", "lightdm"], timeout=15)
            P.run(["systemctl", "stop", "lightdm"], timeout=20)
        # （依赖服务已在上面提前停用；这里只处理 lightdm 真停不下来时再补一刀）
        if P.read_conf().get("stop_deps") == "1":
            stopped = P.disable_pullers()
            if stopped:
                P.log("补停依赖服务：%s" % "、".join(stopped))
        # lightdm 停了不等于内存释放了：会话里启动、随后自行脱离跟踪的
        # 进程会以 PPID=1 继续存活（实测 lxqt-runner 与 CUPS 托盘程序）。
        # 「关闭桌面」的意义就是把资源还给 NAS，这一步不能省。
        P.kill_session_leftovers(P.read_conf().get("user", ""), before)
        left_units = P.stop_user_session_units(P.read_conf().get("user", ""))
        if left_units:
            P.log("已停掉图形会话遗留的用户单元：%s" % "、".join(left_units))
        # 被 SIGKILL 停掉的单元会停在 failed 状态：清理一下，让状态显示干净
        P.systemctl("reset-failed", "lightdm", timeout=10)
        for unit in P.lightdm_pullers():
            P.systemctl("reset-failed", unit, timeout=10)
        # 停止操作的成败只看「现在是否真的 inactive」，如实反馈，不受警告逻辑影响
        state = P._lightdm_state()
        if state != "inactive":
            stuck = P.stuck_x_clients()
            if stuck:
                issue = ("内核显示驱动死锁：%s 卡在 D 状态（console_lock 自死锁），"
                         "SIGKILL 无法终止，系统重启后才会彻底释放。"
                         "开机自启已关闭，重启后桌面不会再出现。"
                         % "、".join("PID %d(%s)" % item for item in stuck))
            else:
                issue = "LightDM 仍处于 %s，未能停止。" % state
            P.log("停止桌面未完成：%s" % issue)
            return False, issue
        return True, ""
    return False, "action 必须是 start 或 stop"
