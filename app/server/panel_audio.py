# coding: utf-8
"""panel_audio: panel.py 按职责拆出的部分。

函数的全局名一律经 _P（由 panel.py 注入的本实例模块）解析，
这样单元测试用 importlib 多次加载 panel.py 时，各实例互不串台；
测试对 panel.<name> 的 monkeypatch 也仍然生效。
"""

import ctypes
import os
import signal
import subprocess
import threading
import time

_LIBC = ctypes.CDLL(None)
_PRCTL = _LIBC.prctl


def _child_die_with_parent():
    _PRCTL(1, signal.SIGTERM, 0, 0, 0)   # PR_SET_PDEATHSIG


__all__ = ['start_audio_watch', '_usb_alsa_cards', '_mic_boost_impl', 'boost_mic_capture_gain', 'read_screen_idle', 'write_screen_idle', 'ensure_audio', 'audio_ready', 'audio_state', 'ensure_audio_group', 'ensure_tv_volume', 'cmd_mic_boost', '_audio_env', 'parse_sinks_text', 'parse_sources_text', 'audio_manual_sink', 'set_audio_sink', 'cmd_audio_sink']


def _audio_uid(user):
    try:
        return _P.pwd.getpwnam(user).pw_uid
    except KeyError:
        return os.getuid()


def _pulse_dir(user):
    return "/run/user/%d/pulse" % _audio_uid(user)


def _pulse_runtime_alive(user):
    """当前桌面用户的 PulseAudio 是否真的有运行中的服务。

    关闭桌面后随包 PulseAudio 会被停止并清掉 native/pid；面板的常驻音频
    监听必须据此休眠，不能每秒拉起一个 pactl subscribe 子进程空转。
    """
    d = _pulse_dir(user)
    try:
        pid = int(open(os.path.join(d, "pid"), encoding="utf-8").read().strip())
    except (OSError, ValueError):
        return False
    if pid <= 1 or not os.path.exists(os.path.join(d, "native")):
        return False
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _audio_env(user):
    """以桌面用户身份跑 pactl 的环境前缀。

    面板进程是 root，自己连不上用户的 PulseAudio（XDG_RUNTIME_DIR 属于 uid
    1000），必须经 runuser 换身份。包用户模式下面板本身就以桌面用户运行
    （euid=uid），这时再调 runuser 会因非 root 失败，pactl 读不到任何设备；
    直接设置环境变量即可。
    """
    uid = _audio_uid(user)
    env = ["env", "LANG=C", "LC_ALL=C",
           "XDG_RUNTIME_DIR=/run/user/%d" % uid,
           "HOME=%s" % (_P.user_home(user) or "/")]
    if os.geteuid() == 0 and uid != 0:
        return ["runuser", "-u", user, "--"] + env
    return env


def parse_sinks_text(text):
    """把 `pactl list sinks` 的输出解析成结构化列表。

    用全量 list 而不是 `list short`：面板要给人看「显示器 HDMI」「内置 3.5mm
    音频」，而 sink 的名字是 `alsa_output.pci-0000_04_00.1.hdmi-stereo` 这种
    机器名，没人认得出。Description 和端口可用性只在全量输出里。

    字段值可能被本地化（中文环境下是 `Mute: 否`），所以按词表认，不做
    `== "yes"` 的硬比 —— 这个坑在启动器那边已经踩过一次。
    """
    rows = []
    cur = None
    in_ports = False
    in_props = False
    for line in (text or "").splitlines():
        s = line.strip()
        if s.startswith("Sink #"):
            cur = {"index": s.split("#", 1)[1].strip(), "name": "", "desc": "",
                   "driver": "", "props": {}, "port": "", "ports": [],
                   "mute": False, "volume": 0}
            rows.append(cur)
            in_ports = False
            in_props = False
            continue
        if cur is None:
            continue
        if s.startswith("Name:"):
            cur["name"] = s.split(":", 1)[1].strip()
            continue
        if s.startswith("Description:"):
            cur["desc"] = s.split(":", 1)[1].strip()
            continue
        if s.startswith("Driver:"):
            cur["driver"] = s.split(":", 1)[1].strip()
            continue
        if s.startswith("Mute:"):
            val = s.split(":", 1)[1].strip().lower()
            cur["mute"] = val.startswith("yes") or val == "是"
            continue
        if s.startswith("Volume:") and not cur["volume"]:
            m = _P.re.search(r"(\d+)%", s)
            if m:
                cur["volume"] = int(m.group(1))
            continue
        if s.startswith("Active Port:"):
            cur["port"] = s.split(":", 1)[1].strip()
            continue
        if s == "Properties:":
            in_props = True
            in_ports = False
            continue
        if s == "Ports:":
            in_props = False
            in_ports = True
            continue
        if s == "Formats:":
            in_props = False
            in_ports = False
            continue
        if in_props:
            if " = " in s:
                k, v = s.split(" = ", 1)
                cur["props"][k.strip()] = v.strip().strip('"')
            continue
        if in_ports:
            if not s:
                in_ports = False
                continue
            if ":" in s and "(" in s:
                pname = s.split(":", 1)[0].strip()
                avail = ("available" in s) and ("not available" not in s)
                cur["ports"].append({"name": pname, "available": avail})
            continue
    out = []
    for row in rows:
        if not row["name"]:
            continue
        # 当前端口在不在可用状态：三态，None 表示对不上（没有活动端口）。
        # 手动选设备时要用它提示「选了但口子空着」。
        row["available"] = next(
            (p["available"] for p in row["ports"] if p["name"] == row["port"]), None)
        # 通用虚拟输出判定：不靠具体机型/设备名，优先看 PulseAudio 属性与驱动。
        # 过滤 filter/abstract、挂在别的 sink 上的 filter/remap、虚拟模块驱动、
        # PC 蜂鸣器/loopback/dummy 声卡驱动；名字规则只作为老输出/测试兜底。
        props = row.get("props") or {}
        cls = (props.get("device.class") or "").strip().lower()
        driver = (row.get("driver") or "").strip().lower()
        alsa_drv = (props.get("alsa.driver_name") or "").strip().lower()
        _n = row["name"].lower()
        row["junk"] = bool(
            (cls and cls != "sound")
            or props.get("device.master_device")
            or any(m in driver for m in (
                "module-echo-cancel", "module-null-sink", "module-remap-sink",
                "module-loopback", "module-virtual"))
            or alsa_drv in ("snd_pcsp", "snd_aloop", "snd_dummy")
            or "pcsp" in alsa_drv
            or "pcspkr" in _n or "snd_pcsp" in _n or "snd_aloop" in _n
            or _n.endswith(".beep") or _n.endswith(".echo-cancel")
            or _n == "auto_null" or _n.startswith("auto_null."))
        out.append(row)
    return out


def parse_sources_text(text):
    """把 `pactl list sources` 解析成 Name/Description，供面板麦克风下拉框使用。"""
    rows = []
    cur = None
    for raw in (text or "").splitlines():
        s = raw.strip()
        if s.startswith("Source #"):
            if cur and cur.get("name"):
                rows.append(cur)
            cur = {"name": "", "desc": ""}
            continue
        if cur is None:
            continue
        if s.startswith("Name:") and not cur["name"]:
            cur["name"] = s.split(":", 1)[1].strip()
        elif s.startswith("Description:") and not cur["desc"]:
            cur["desc"] = s.split(":", 1)[1].strip()
    if cur and cur.get("name"):
        rows.append(cur)
    return rows


def audio_manual_sink():
    """面板上手动指定的输出；空串表示自动。"""
    try:
        data = _P.C_STATE.AUDIO.read() or {}
    except Exception:                          # noqa: BLE001
        return ""
    return str(data.get("sink") or "").strip()


def set_audio_sink(sink, user=None):
    """设置（或清空 = 恢复自动）手动输出，返回 (ok, 说明)。

    只写配置是不够的：用户点了按钮就要立刻听到声音换过去，所以这里顺手
    把默认输出也设了；搬正在播的流、解除静音、自动重挑交给桌面那边复核
    （它会读到同一份配置，见 launcher 的 ensure_audio）。
    """
    conf = _P.read_conf()
    user = user or conf.get("user") or _P.detect_user()
    sink = (sink or "").strip()
    detail = []
    if sink:
        # 必须校验设备名：手输错一个字符，配置就会把桌面永久指向一个不存在的
        # 输出，用户看到的现象是「点了保存，之后一直没声音」。
        try:
            env = _audio_env(user)
            rc, raw = _P.run(env + ["pactl", "list", "sinks"], timeout=5)
            if rc == 0:
                detail = parse_sinks_text(raw)
        except Exception as exc:               # noqa: BLE001
            _P.log("读取输出设备失败：%r" % (exc,))
        names = [d["name"] for d in detail]
        if not names:
            return False, "读不到输出设备（声音服务没在跑？）"
        if sink not in names:
            return False, "没有这个输出设备：%s" % sink
        # 蜂鸣器 / 回声消除这类虚拟 sink 选中了也没声音，桌面端的自动规则
        # 本来就把它们排除在外；手动也不能绕过去，否则用户会得到「选了、
        # 保存成功、但一直没声」这种最难查的状态。
        for d in detail:
            if d["name"] == sink and d.get("junk"):
                return False, "这是系统虚拟输出（蜂鸣器/回声消除），不能作为声音出口"
    old = audio_manual_sink()
    # last_manual 只在「从手动切回自动」时记一笔：让启动器的自动规则别把
    # 刚清掉的那个设备当成「用户上次的选择」继续黏着，否则点回自动永远
    # 回不到 HDMI。手动选设备时一律清空它。
    last = old if (not sink and old) else ""
    data = {"sink": sink, "manual": bool(sink), "last_manual": last,
            "updated": _P.time.strftime("%Y-%m-%d %H:%M:%S")}
    try:
        _P.C_STATE.publish("audio", data)
    except OSError as exc:
        return False, "写入配置失败：%s" % exc
    _AUDIO_STATE_CACHE["data"] = None      # 立刻重读，别让界面停在旧状态
    _P.log("音频输出：%s" % ("手动指定 %s" % sink if sink else "恢复自动选择"))
    if sink:
        try:
            env = _audio_env(user)
            _P.run(env + ["pactl", "set-default-sink", sink], timeout=5)
            _P.run(env + ["pactl", "set-sink-mute", sink, "0"], timeout=5)
        except Exception as exc:               # noqa: BLE001
            _P.log("设置默认输出失败：%r" % (exc,))
    # 桌面那边复核：搬走正在播的流、补画量、必要时按自动规则重挑。
    try:
        _P.ctl_cmd({"t": "audio_apply"})
    except Exception as exc:                   # noqa: BLE001
        _P.log("通知桌面复核音频输出失败：%r" % (exc,))
    return True, ""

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
    if _P.PACKAGE_MODE:
        return _P._mic_boost_impl(force)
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


# 音频实况的短缓存；设备事件到达时由 start_audio_watch 立即置零失效。
_AUDIO_STATE_CACHE = {"at": 0.0, "key": "", "data": None}
_AUDIO_WATCH_LOCK = threading.Lock()
_AUDIO_WATCH = {"on": False}


def start_audio_watch(user=""):
    """订阅 PulseAudio 设备事件，设备变化时立即让音频实况缓存失效。

    只做缓存失效，不做路由决策（桌面侧 ensure_audio 负责切输出）。这样面板
    输出列表靠事件第一时间更新，不依赖定时刷新去探测设备。
    """
    with _AUDIO_WATCH_LOCK:
        if _AUDIO_WATCH["on"]:
            return False
        _AUDIO_WATCH["on"] = True

    def _run():
        prefix = _audio_env(user) if user else ["env", "LANG=C", "LC_ALL=C"]
        while True:
            if not _pulse_runtime_alive(user):
                time.sleep(1.0)
                continue
            try:
                proc = subprocess.Popen(
                    prefix + ["pactl", "subscribe"],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    text=True, bufsize=1, preexec_fn=_child_die_with_parent,
                    env=dict(os.environ, LANG="C", LC_ALL="C"))
            except (OSError, subprocess.SubprocessError):
                time.sleep(1.0)
                continue
            try:
                for line in proc.stdout:
                    if "Event '" in line and any(
                            k in line for k in (" on sink #", " on source #",
                                                " on card #", " on server #")):
                        _AUDIO_STATE_CACHE["at"] = 0.0
            finally:
                try:
                    proc.kill()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=2)
                except Exception:
                    pass
            time.sleep(1.0)

    threading.Thread(target=_run, name="panel-audio-watch", daemon=True).start()
    return True


def audio_state(user):
    """音频实况（带 3 秒缓存；写配置后由 set_audio_sink 主动失效）。"""
    now = _P.time.time()
    hit = _AUDIO_STATE_CACHE
    if (hit["data"] is not None and hit["key"] == (user or "")
            and now - hit["at"] < 3):
        return dict(hit["data"])
    out = _audio_state_impl(user)
    _AUDIO_STATE_CACHE.update({"at": now, "key": user or "", "data": dict(out)})
    return out


def _audio_state_impl(user):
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
    out = {"running": False, "sinks": [], "sink_detail": [], "mics": [],
           "mic_detail": [],
           "in_audio_group": False, "manual_sink": "",
           "cards": 0, "note": "", "default_sink": "", "default_source": ""}
    try:
        out["manual_sink"] = audio_manual_sink()
    except Exception:                          # noqa: BLE001
        pass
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
    env = _audio_env(user)
    # 全量 list 一次拿到「名字 + 描述 + 端口可用性 + 音量」，面板的音频输出
    # 切换列表要用的就这些；`list short` 只有机器名，界面上没法给人选。
    parsed_sinks = []
    rc, raw = _P.run(env + ["pactl", "list", "sinks"], timeout=5)
    if rc == 0:
        parsed_sinks = parse_sinks_text(raw)
        # 虚拟输出（蜂鸣器/回声消除/null/remap 等）不进入列表，也不计数。
        out["sink_detail"] = [d for d in parsed_sinks if not d.get("junk")]
        out["sinks"] = [d["name"] for d in out["sink_detail"]]
    # 输入侧：面板以前只报输出，于是「唤醒听不见」时用户只能猜。这里把真
    # 麦克风数出来（排除 .monitor 回环和回声消除自己造的 fnos_tv_ec），
    # 0 个就说 0 个，别让界面显得一切正常。
    rc_mic, mics_raw = _P.run(env + ["pactl", "list", "sources"], timeout=4)
    if rc_mic == 0:
        for row in parse_sources_text(mics_raw):
            name = row.get("name") or ""
            if not name:
                continue
            if name.endswith(".monitor") or name == "fnos_tv_ec" \
                    or "echo-cancel" in name:
                continue
            out["mics"].append(name)
            out["mic_detail"].append({
                "name": name, "desc": row.get("desc") or name,
            })
    for key, cmd in (("default_sink", "get-default-sink"),
                     ("default_source", "get-default-source")):
        rc_d, val = _P.run(env + ["pactl", cmd], timeout=4)
        if rc_d == 0:
            out[key] = val.strip()
    rc2, cards = _P.run(env + ["pactl", "list", "short", "cards"], timeout=4)
    if rc2 == 0:
        out["cards"] = len([ln for ln in cards.splitlines()
                            if len(ln.split()) >= 2 and ln.split()[0].isdigit()])
    rc3, proc = _P.run(["pgrep", "-u", str(uid), "-x", "pulseaudio"], timeout=10)
    out["running"] = rc3 == 0 and bool(proc.strip())
    if out["sinks"]:
        out["note"] = "声音正常，共 %d 个输出设备（默认 %s）" % (
            len(out["sinks"]), out["default_sink"] or out["sinks"][0])
    elif parsed_sinks:
        # 只剩蜂鸣器/回声消除/null 等虚拟输出：声卡在、但没有可用真实输出。
        # 不报「声音正常」，避免用户以为电视/接线有问题。
        out["note"] = "只识别到系统虚拟输出，没有可用的声音输出设备（检查声卡/接线）"
    elif not out["running"]:
        out["note"] = "声音服务未运行，桌面里不会有声音"
    elif out["cards"]:
        out["note"] = "声音服务在运行、声卡已识别，但没有任何输出设备（检查接线）"
    else:
        out["note"] = "声音服务在运行，但没识别到声卡"
    if out["running"]:
        if out["mics"]:
            out["note"] += "；麦克风 %d 个（默认 %s）" % (
                len(out["mics"]), out["default_source"] or out["mics"][0])
        else:
            out["note"] += "；没有可用麦克风，语音唤醒和语音键会提示没听清"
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
    except OSError as exc:
        _P.log("音量模块部署失败：%r" % (exc,))
        return False
    # 2.7.202：四套音量 OSD 样式统一到 tv_volume_osd.py，同样放 /usr/local/bin
    # （PYTHONPATH 含该目录，启动器/直播/音乐TV/影视TV 都 import 它）。
    osd_src = _P.os.path.join(_P.APPDEST, "server", "tv_volume_osd.py")
    osd_dst = _P.os.path.join(_P.os.path.dirname(_P.TV_VOLUME_MODULE), "tv_volume_osd.py")
    if _P.os.path.isfile(osd_src):
        try:
            _P.shutil.copyfile(osd_src, osd_dst)
            _P.os.chmod(osd_dst, 0o644)
        except OSError as exc:
            _P.log("音量 OSD 模块部署失败：%r" % (exc,))
            return False
    else:
        _P.log("音量 OSD 模块源缺失：%s" % osd_src)
        return False
    return True


def cmd_mic_boost(_args):
    wrote = _P._mic_boost_impl(force=True)
    print(_P.json.dumps({"ok": True, "wrote": int(wrote or 0)}, ensure_ascii=False))
    return 0


def cmd_audio_sink(args):
    """命令行排障入口：panel.py audio-sink [设备名]，留空 = 恢复自动。

    面板按钮走的是同一个 set_audio_sink，这条命令用来在 ssh 里直接验一遍
    （或者面板登不上时救急），不用非得开浏览器。
    """
    sink = str(getattr(args, "sink", "") or "").strip()
    ok, err = set_audio_sink(sink)
    payload = {"ok": ok, "error": err, "manual": audio_manual_sink()}
    try:
        payload["sinks"] = [d["name"] for d in
                            (_audio_state_impl(_P.read_conf().get("user")
                                               or _P.detect_user()).get("sink_detail")
                             or [])]
    except Exception:                        # noqa: BLE001
        pass
    print(_P.json.dumps(payload, ensure_ascii=False))
    return 0 if ok else 1
