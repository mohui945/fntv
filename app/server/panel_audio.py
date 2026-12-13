# coding: utf-8
"""panel_audio: panel.py 按职责拆出的部分。

函数的全局名一律经 _P（由 panel.py 注入的本实例模块）解析，
这样单元测试用 importlib 多次加载 panel.py 时，各实例互不串台；
测试对 panel.<name> 的 monkeypatch 也仍然生效。
"""

__all__ = ['_usb_alsa_cards', '_mic_boost_impl', 'boost_mic_capture_gain', 'read_screen_idle', 'write_screen_idle', 'ensure_audio', 'audio_ready', 'audio_state', 'ensure_audio_group', 'ensure_tv_volume', 'cmd_mic_boost']

def _usb_alsa_cards():
    """`/proc/asound/cards` 里 USB 声卡的索引。

    不能用 pactl 找：面板进程是 root，没有桌面的 XDG_RUNTIME_DIR，连不上
    用户的 PulseAudio，列表永远是空的。内核这张表谁都能读。
    """
    out = []
    try:
        text = open("/proc/asound/cards", encoding="utf-8", errors="replace").read()
    except OSError:
        return out
    for block in text.split("\n "):
        m = _P.re.match(r"\s*(\d+)\s*\[[^]]*\]:\s*([^\n]*)", block)
        if not m:
            continue
        if "USB" in m.group(2).upper() or "USB-Audio" in block.upper():
            out.append(int(m.group(1)))
    return out


def _mic_boost_impl(force=False):
    """把 USB 麦克风的硬件录音增益推到顶（调用者身份决定权限）。

    实测这台机器的 PCM2902：`Mic Capture Volume` 出厂停在 0/16（0dB），
    而它最高能给 +23.8dB —— 等于拾音一直踩在最低档，音响放出来的声音进
    麦克风只剩 -50dB 上下，唤醒词自然听不见。这个控件只有 root 能写，
    桌面跑在普通用户下改不动，所以由面板（root）补这一刀。
    按 numid 写，不按控件名：名字带不带 index、Simplify 后的别名都容易对不上，
    第一次就是这么失败的（「Unable to find simple control」）。
    """
    if not force and _P.time.time() - _P.MIC_GAIN_CACHE["at"] < 30:
        return
    # 只有真写进去了才算数：面板刚起来时声卡可能还在初始化，amixer 打不开，
    # 那次失败不能也缓存 30 秒，否则就一直停在 0dB 不动。
    wrote = 0
    for idx in _P._usb_alsa_cards():
        rc, text = _P.run(["amixer", "-c", str(idx), "contents"], timeout=10)
        if rc != 0:
            continue
        numid = None
        for block in text.split("numid=")[1:]:
            head, _, rest = block.partition("\n")
            if "iface=MIXER" not in head:
                numid = None
                continue
            m = _P.re.match(r"(\d+)", head)
            numid = m.group(1) if m else None
            if numid is None:
                continue
            ctrl = head.split("name=", 1)[1] if "name=" in head else ""
            if "Capture" not in ctrl and "Mic" not in ctrl:
                continue
            if "Volume" in ctrl and "INTEGER" in rest:
                mx = _P.re.search(r"max=(\d+)", rest)
                if mx:
                    if _P.run(["amixer", "-c", str(idx), "cset", "numid=%s" % numid,
                            mx.group(1)], timeout=10)[0] == 0:
                        wrote += 1
            elif "Switch" in ctrl and "BOOLEAN" in rest:
                if _P.run(["amixer", "-c", str(idx), "cset", "numid=%s" % numid,
                        "on"], timeout=10)[0] == 0:
                    wrote += 1
    if wrote:
        _P.MIC_GAIN_CACHE["at"] = _P.time.time()
    return wrote


def boost_mic_capture_gain(force=False):
    """面板侧入口：先以包用户身份自己试（面板已加入 audio 组），不行再经 helper。

    用户已拍板：优先「面板用户加入 audio 组」，真机上校验不过再交给 helper。
    以 root 运行时（安装期）直接走实现。
    """
    if not _P.am_root():
        try:
            wrote = _P._mic_boost_impl(force)
        except Exception as exc:                   # noqa: BLE001
            _P.log("麦克风增益（普通用户）失败：%r" % (exc,))
            wrote = 0
        if wrote:
            return wrote
        _P.helper("mic-boost", timeout=40)
        return 0
    return _P._mic_boost_impl(force)


def read_screen_idle():
    """面板/启动器当前生效的息屏秒数；文件不在或坏了按默认 600。"""
    try:
        with open(_P.SCREEN_CONF, encoding="utf-8") as fh:
            data = _P.json.load(fh)
        sec = int(data.get("idle_sec"))
    except (OSError, ValueError, TypeError, AttributeError):
        return _P.SCREEN_IDLE_DEFAULT
    return max(0, min(sec, _P.SCREEN_IDLE_MAX))


def write_screen_idle(sec):
    body = _P.json.dumps({"idle_sec": max(0, min(int(sec), _P.SCREEN_IDLE_MAX)),
                       "updated": _P.time.strftime("%Y-%m-%d %H:%M:%S")},
                      ensure_ascii=False, indent=2)
    _P.atomic_write(_P.SCREEN_CONF, body + "\n", mode=0o644)


def ensure_audio(user):
    _P.log("配置桌面声音 ...")
    if not _P.apt_install(_P.AUDIO_PKGS):
        return False
    _P.ensure_root_audio_quiet()
    _P.ensure_audio_group(user)
    helper = (
        "#!/bin/sh\n"
        "# 由 fnos-desktop 生成：登录桌面后选择可用的音频输出并解除静音\n"
        "sleep 3\n"
        "command -v pactl >/dev/null 2>&1 || exit 0\n"
        "# 等声音服务器就绪：pactl 起来之前查不到设备，下面的逻辑会整段跳过\n"
        "i=0\n"
        "while [ $i -lt 20 ]; do\n"
        "  [ -n \"$(pactl get-default-sink 2>/dev/null)\" ] && break\n"
        "  i=$((i+1)); sleep 1\n"
        "done\n"
        "# 先选设备。电视场景优先级：HDMI/DisplayPort（显示器自带喇叭）→\n"
        "# 任意输出。不写死具体 PCI 设备名，保证换机器也能匹配。\n"
        "cur=$(pactl get-default-sink 2>/dev/null)\n"
        "# 默认输出是主板蜂鸣器(pcspkr)时视为没选：它永远\"可用\"，会让下面的\n"
        "# 保持逻辑把声音永久锁在机箱小喇叭上，HDMI 一声也出不来。\n"
        "case \"$cur\" in *pcspkr*) cur=\"\";; esac\n"
        "if [ -z \"$cur\" ] || ! pactl list sinks 2>/dev/null | grep -q \"Name: $cur\"; then\n"
        "  for pref in 'alsa_output.*hdmi' 'alsa_output.*analog-stereo' \\\n"
        "             'alsa_output.*' 'bluez_output.*'; do\n"
        "    for dev in $(pactl list short sinks 2>/dev/null | awk '{print $2}'); do\n"
        "      case \"$dev\" in\n"
        "        $pref) pactl set-default-sink \"$dev\" 2>/dev/null; cur=\"$dev\";\n"
        "                 break 2;;\n"
        "      esac\n"
        "    done\n"
        "  done\n"
        "fi\n"
        "# 再解除静音。实测装好桌面后真实输出设备是 Mute: yes，底层 ALSA 的\n"
        "# Headphone/Speaker 同样是 [off] 0%（对应 -65.25dB），用户一点声都听不到。\n"
        "# 注意 pactl 输出的是「Mute: yes」，行首不是 yes，按 ^yes 匹配永不命中，\n"
        "# 这个判断曾经静默地什么都不做。\n"
        "#\n"
        "# 对**所有**输出设备解除静音，而不只是默认设备：接了显示器自带音响、\n"
        "# 又插了电脑音响的机器上，用户随时可能切到另一个输出；若只有默认那个\n"
        "# 被解除，切过去之后又是静音的，等于没修。板载蜂鸣器(pcspkr)除外，\n"
        "# 它不是用户会选的输出，动它没意义。\n"
        "# 音量只在被静音时才给一个可听的起始值，之后完全交给用户自己调。\n"
        "for dev in $(pactl list short sinks 2>/dev/null | awk '{print $2}'); do\n"
        "  case \"$dev\" in\n"
        "    *pcspkr*) continue;;\n"
        "  esac\n"
        "  if LC_ALL=C pactl get-sink-mute \"$dev\" 2>/dev/null | grep -q 'yes'; then\n"
        "    pactl set-sink-mute \"$dev\" 0 2>/dev/null\n"
        "    pactl set-sink-volume \"$dev\" 70%% >/dev/null 2>&1\n"
        "  fi\n"
        "done\n"
        "# 底层 ALSA 混音器。这是「插了音箱也一点声都没有」的最后一块拼图：\n"
        "# PulseAudio 只把音量映射到 Master，而实际的物理输出通道走的是\n"
        "# Speaker / Headphone 另一组控件，它不但不管，还会在启动时把它们归零。\n"
        "# 实测设好 Speaker/Headphone=70% on 后，一启动 pulseaudio 立刻变回 0% off，\n"
        "# Master 却正常——声卡驱动与混音器映射不匹配，不是静音开关的问题。\n"
        "# 只处理处于关闭或 0% 的播放类控件，不碰采集类，也不覆盖用户已调好的音量。\n"
        "if command -v amixer >/dev/null 2>&1; then\n"
        "  fix_mixer(){\n"
        "    for c in Master Speaker Headphone 'Line Out' PCM; do\n"
        "      st=$(amixer -c 0 get \"$c\" 2>/dev/null)\n"
        "      [ -n \"$st\" ] || continue\n"
        "      case \"$st\" in\n"
        "        *'[off]'*|*'Playback 0 '*)\n"
        "          amixer -c 0 set \"$c\" 70%% unmute >/dev/null 2>&1 \\\n"
        "            || amixer -c 0 set \"$c\" unmute >/dev/null 2>&1;;\n"
        "      esac\n"
        "    done\n"
        "  }\n"
        "  fix_mixer\n"
        "  # 必须再来一轮：pulseaudio 初始化完成时会把 Speaker/Headphone 重新归零，\n"
        "  # 第一次修正会被它覆盖掉。实测修正后 8 秒不被改回，说明是时序而非冲突，\n"
        "  # 等它稳定后补一轮即可。\n"
        "  sleep 6\n"
        "  fix_mixer\n"
        "fi\n"
        "exit 0\n")
    _P.atomic_write(_P.AUDIO_HELPER, helper, mode=0o755)
    if not user:
        return True
    home = _P.user_home(user)
    if not home or not _P.os.path.isdir(home):
        return True
    try:
        uid = _P.pwd.getpwnam(user).pw_uid
    except KeyError:
        return True
    autostart_dir = _P.os.path.join(home, ".config", "autostart")
    entry = _P.os.path.join(autostart_dir, "fnos-desktop-audio.desktop")
    # 审计 2026-12-09（F-07 第 4 项）：这里原来是 makedirs + chown(目录)，
    # ~/.config/autostart 若是链接，root 会把链接目标交出去。改走 safe_paths，
    # 只修真实目录，不跟链接。
    try:
        _P.safe_paths.ensure_dir(autostart_dir, mode=0o755, uid=uid,
                              fix_existing=True, log=_P.log)
    except (_P.safe_paths.UnsafePath, OSError) as exc:
        _P.log("autostart 目录不可用，跳过自启项：%s" % exc)
        autostart_dir = ""
    if autostart_dir and not _P.os.path.exists(entry):
        try:
            _P.safe_paths.write_file(
                entry,
                "[Desktop Entry]\nType=Application\nName=FNOS Desktop Audio\n"
                "Exec=%s\nNoDisplay=true\nX-GNOME-Autostart-enabled=true\n" % _P.AUDIO_HELPER,
                mode=0o644, uid=uid, log=_P.log)
        except (_P.safe_paths.UnsafePath, OSError) as exc:
            _P.log("写音频自启项失败：%s" % exc)
    unit_dir = _P.os.path.join(home, ".config", "systemd", "user")
    for unit, target in (("pulseaudio.service", "default.target.wants"),
                        ("pulseaudio.socket", "sockets.target.wants")):
        src = "/usr/lib/systemd/user/%s" % unit
        dst_dir = _P.os.path.join(unit_dir, target)
        dst = _P.os.path.join(dst_dir, unit)
        if _P.os.path.exists(src) and not _P.os.path.exists(dst):
            _P.os.makedirs(dst_dir, exist_ok=True)
            _P.os.symlink(src, dst)
            try:
                _P.os.lchown(dst, uid, uid)
            except OSError:
                pass
    _P.log("声音配置完成。")
    return True


def audio_ready():
    """声音组件是否真的就绪，而不是「dpkg 里有个包名」。

    只看 pkg_installed("pulseaudio") 会漏掉解包后未配置的状态（iU）：dpkg 认为
    装过了，配置文件 /etc/pulse/default.pa 却根本没生成，pulseaudio 启动时
    「守护进程未加载任何负载模块，拒绝工作」，面板却一直绿着「PulseAudio 已就绪」。
    真机 2026-12-06 无声事故就是被这一行绿字盖住的，必须一起校验配置产物。
    """
    if not _P.pkg_installed("pulseaudio"):
        return False
    if _P.pkg_unconfigured("pulseaudio"):
        return False
    return _P.os.path.exists("/etc/pulse/default.pa")


def audio_state(user):
    """音频实况：服务在不在、有没有输出设备、用户能不能碰声卡。

    「装了 pavucontrol」不等于「有声音」——实测 fnOS 上 pulseaudio.socket
    是 enabled 却 inactive，pactl 直接 Connection refused，桌面里一点声音
    都没有。面板必须如实报出「声音服务器没跑」，而不是只显示一个音量图标。

    这里踩过一个坑：早期版本只按「输出行数」统计，于是 pactl 连不上时返回的
        Connection failure: Connection refused
        pa_context_connect() failed: Connection refused
    这两行错误信息被当成两个「输出设备」，面板反而报「声音正常，共 2 个输出
    设备」——正是最不该出现的那种虚假安全感。必须先看退出码，再校验字段结构。
    """
    out = {"running": False, "sinks": [], "in_audio_group": False,
           "cards": 0, "note": ""}
    if not user:
        out["note"] = "未指定登录用户"
        return out
    try:
        out["in_audio_group"] = "audio" in _P._group_members_cached().get(user, ())
    except Exception:
        pass
    try:
        uid = _P.pwd.getpwnam(user).pw_uid
    except KeyError:
        return out
    # pactl 走 runuser 较慢且可能挂起（pulse socket 状态不稳时），而本函数
    # 每 2 秒被状态轮询调用。先用廉价 pgrep 判断 pulseaudio 是否在跑，
    # 没跑就跳过 pactl，直接返回“声音服务未运行”。
    try:
        uid0 = _P.pwd.getpwnam(user).pw_uid
        rc0, _p = _P.run(["pgrep", "-u", str(uid0), "-x", "pulseaudio"], timeout=3)
        if rc0 != 0:
            out["running"] = False
            out["note"] = "声音服务未运行，桌面里不会有声音"
            return out
    except Exception:
        pass
    env = ["runuser", "-u", user, "--", "env",
           "XDG_RUNTIME_DIR=/run/user/%d" % uid, "HOME=%s" % (_P.user_home(user) or "/")]
    rc, raw = _P.run(env + ["pactl", "list", "short", "sinks"], timeout=4)
    if rc == 0:
        # `pactl list short sinks` 每行形如： 0 <名字> <模块> <格式> <状态>
        for line in raw.splitlines():
            f = line.split()
            if len(f) >= 2 and f[0].isdigit():
                out["sinks"].append(f[1])
    rc2, cards = _P.run(env + ["pactl", "list", "short", "cards"], timeout=4)
    if rc2 == 0:
        out["cards"] = len([ln for ln in cards.splitlines()
                            if len(ln.split()) >= 2 and ln.split()[0].isdigit()])
    rc3, proc = _P.run(["pgrep", "-u", str(uid), "-x", "pulseaudio"], timeout=10)
    out["running"] = rc3 == 0 and bool(proc.strip())
    if out["sinks"]:
        out["note"] = "声音正常，共 %d 个输出设备（默认 %s）" % (
            len(out["sinks"]), out["sinks"][0])
    elif not out["running"]:
        out["note"] = "声音服务未运行，桌面里不会有声音"
    elif out["cards"]:
        out["note"] = "声音服务在运行、声卡已识别，但没有任何输出设备（检查接线）"
    else:
        out["note"] = "声音服务在运行，但没识别到声卡"
    if not out["in_audio_group"]:
        out["note"] += "；用户不在 audio 组，非图形会话下可能无权访问声卡"
    return out


def ensure_audio_group(user):
    """把用户加入 audio 组，否则拿不到声卡。

    实测（192.168.1.11）：/dev/snd/controlC0 等设备是 crw-rw----+ root audio，
    ACL 里没有任何普通用户条目，而 tvuser 只在 Users/Administrators 组里，
    直接打开声卡得到 Permission denied。ALSA 以 root 播放却是正常的
    （Time per period = 2.686486），说明声卡硬件没问题，纯粹是组权限。

    图形登录时 logind 会按 seat 给用户补 ACL，所以「登录桌面后有声音、
    SSH 里 pactl 却连不上」这种分裂现象很常见。加入 audio 组是一劳永逸的做法。
    加组要重新登录才生效，安装阶段先补上，并如实告知。
    """
    if not user:
        return True
    try:
        pw = _P.pwd.getpwnam(user)
    except KeyError:
        return True
    if not _P.grp.getgrnam("audio"):
        _P.log("系统没有 audio 组，跳过加组。")
        return True
    if "audio" in [g.gr_name for g in _P.grp.getgrall() if user in g.gr_mem]:
        return True
    try:
        _P.run(["usermod", "-a", "-G", "audio", user], timeout=60)
        _P.log("已将 %s 加入 audio 组（需重新登录后完全生效）。" % user)
    except Exception as exc:  # usermod 在个别环境不可用
        _P.log("将 %s 加入 audio 组失败：%s" % (user, exc))
    return True


def ensure_tv_volume():
    """部署音量模块到 /usr/local/bin，升级不丢。

    启动器、原生直播、原生播放器都从这里 import。**必须和宿主程序同目录**：
    它们运行时的 sys.path 首项就是自己所在目录，拷到别处等于没拷。

    这个文件缺失时不会崩（各处都是软导入 + 回退），但「会话级抓键」和
    「音量只有一个实现」这两条会静默失效 —— 也就是 1.9.68 之前那个反复
    复发的坑。所以部署失败要留日志，别当成无所谓。
    """
    src = _P.os.path.join(_P.APPDEST, "server", "tv_volume.py")
    if not _P.os.path.isfile(src):
        _P.log("音量模块源缺失：%s（音量键退回各进程自行处理）" % src)
        return False
    try:
        _P.shutil.copyfile(src, _P.TV_VOLUME_MODULE)
        _P.os.chmod(_P.TV_VOLUME_MODULE, 0o644)
        return True
    except OSError as exc:
        _P.log("音量模块部署失败：%r" % (exc,))
        return False


def cmd_mic_boost(_args):
    wrote = _P._mic_boost_impl(force=True)
    print(_P.json.dumps({"ok": True, "wrote": int(wrote or 0)}, ensure_ascii=False))
    return 0
