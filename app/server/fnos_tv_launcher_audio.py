"""启动器音频辅助：PulseAudio 健康检查、声卡 profile 与默认输出选择。

从 fnos-tv-launcher.py 拆出的音频域模块：只依赖标准库、fntv_contracts.state
（读取面板手动输出配置）和进程监督模块的 _tool（查找随包 pulseaudio），
不读取启动器全局变量。进程级缓存（插孔去抖、profile 锁、sink 重建计数）
保留在本模块内部。
"""

import glob
import os
import re
import subprocess
import time

from fntv_contracts import state as C_STATE
from fnos_tv_launcher_processes import _tool


def _pactl_ok():
    """PulseAudio 是否真的能连上。"""
    try:
        r = subprocess.run(["pactl", "info"], capture_output=True, text=True,
                           timeout=5)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def restart_audio_server():
    """PulseAudio 进程还在、但 native socket 丢了时重启它。

    真机踩坑（2026-11-07）：pulseaudio 进程活着，但 /run/user/<uid>/pulse/native
    被系统重建 runtime 目录时删掉了，于是所有 pactl 调用都是 Connection refused，
    遥控器音量键怎么按都没反应（读回来永远是 0）。

    真机第二课（2026-12-10）：这段以前 `pkill -9 -x pulseaudio` 不带用户范围，
    以 root 跑一次（调试探针用 root 起过启动器）就把普通用户那条声音服务器
    一起打死了，而且顺手在 root 名下又起了一条 —— 两条抢声卡，用户那条的
    HDMI sink 没建出来，整台电视静音，默认输出还落到平台蜂鸣器上。
    所以：只杀自己这个用户的，root 一律不碰（root 下没有该服务的会话）。
    """
    try:
        uid = os.getuid()
        if uid == 0:
            print("[tv] 以 root 运行，不重启 PulseAudio（声音服务器属于会话用户）",
                  flush=True)
            return False
        rt = os.environ.get("XDG_RUNTIME_DIR") or "/run/user/%d" % uid
        subprocess.run(["pkill", "-9", "-u", str(uid), "-x", "pulseaudio"],
                       capture_output=True, timeout=5)
        time.sleep(0.5)
        for name in ("pulse/native", "pulse/pid"):
            try:
                os.remove(os.path.join(rt, name))
            except OSError:
                pass
        subprocess.run([_tool("pulseaudio"), "--daemonize=yes",
                        "--exit-idle-time=-1", "--disallow-exit"],
                       capture_output=True, timeout=10)
        time.sleep(1.5)
        print("[tv] PulseAudio 已重启（socket 丢失自愈）", flush=True)
        return _pactl_ok()
    except (OSError, subprocess.SubprocessError):
        return False


HDMI_PROFILE = "output:hdmi-stereo"
ANALOG_PROFILE = "output:analog-stereo"


def _eld_connected_cards(root="/proc/asound"):
    """哪些声卡上真有显示器/电视连着（读 ELD，不是看插孔开关）。

    eld#<编解码器>.<接口> 里 monitor_present 与 eld_valid 同时为 1，才说明
    对面有设备、而且它报了音频能力。只看 HDMI 插孔 on 不够：ALC662 这类
    模拟声卡没有真实插孔检测，也得靠 ELD 才分得清哪条 HDMI 接着东西。
    """
    cards = set()
    for path in glob.glob(os.path.join(root, "card*", "eld#*")):
        card = os.path.basename(os.path.dirname(path))
        vals = {}
        try:
            with open(path, encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    if "\t" not in line:
                        continue
                    key, val = line.split("\t", 1)
                    vals[key.strip()] = val.strip()
        except OSError:
            continue
        if vals.get("monitor_present") == "1" and vals.get("eld_valid") == "1":
            cards.add(card[4:])          # card2 -> "2"
    return cards


def _parse_cards(text):
    """解析 `LANG=C pactl list cards`，返回 {卡名: {alsa_card, active, profiles}}。

    profiles 是 {profile名: (available, priority)}。整段必须用 C 语言环境跑：
    中文 locale 下这些键全被译过（「活动配置」「可用性：是」），按值解析必崩。
    """
    cards = {}
    cur = None
    in_profiles = False
    in_ports = False
    for raw in text.splitlines():
        stripped = raw.strip()
        if stripped.startswith("Card #"):
            cur = {"alsa_card": None, "active": "", "profiles": {}, "ports": []}
            in_profiles = False
            in_ports = False
            continue
        if cur is None:
            continue
        if stripped.startswith("Name:"):
            cards[stripped.split(":", 1)[1].strip()] = cur
            continue
        if stripped.startswith("alsa.card ="):
            cur["alsa_card"] = stripped.split("=", 1)[1].strip().strip('"')
            continue
        if stripped == "Profiles:":
            in_profiles = True
            continue
        if stripped.startswith("Active Profile:"):
            cur["active"] = stripped.split(":", 1)[1].strip()
            in_profiles = False
            continue
        if stripped == "Ports:":
            in_profiles = False
            in_ports = True
            continue
        if in_ports and stripped.lower().startswith("part of profile"):
            continue
        if in_ports and ":" in stripped and "(" in stripped:
            # analog-output-headphones: Headphones (type: Headphones, priority: 9900, available: yes)
            pname = stripped.split(":", 1)[0].strip()
            ptype = ""
            pm = re.search(r"type:\s*([A-Za-z]+)", stripped)
            if pm:
                ptype = pm.group(1)
            # pactl 的写法是 `..., available)` / `..., not available)`，
            # 冒号型（available: yes）只有 sink 的 Ports 段才有。
            avail = ("available)" in stripped) and ("not available" not in stripped)
            cur["ports"].append((pname, ptype, avail))
            continue
        if in_ports and not stripped:
            in_ports = False
            continue
        if in_profiles and ":" in stripped:
            # profile 名字自己带冒号（output:hdmi-stereo: Digital Stereo ...），
            # 按第一个冒号切会得到 "output"，所以只认「两段名 + 冒号」的形状。
            pm = re.match(r"^([A-Za-z0-9-]+:[A-Za-z0-9+_-]+):\s", stripped)
            if not pm:
                continue
            avail = bool(re.search(r"available:\s*yes", stripped))
            pm2 = re.search(r"priority:\s*(\d+)", stripped)
            cur["profiles"][pm.group(1)] = (avail, int(pm2.group(1)) if pm2 else 0)
            continue
        if in_profiles and not stripped:
            in_profiles = False
    return cards


_JACK_IGNORE = ("phantom", "hdmi", "mic", "speaker")

# 插孔状态多久复读一次、连续两次一致才采信（秒）。
# 真机（kankan，2026-12-06）现场：插头刚进孔的几秒里 codec 的 jack switch
# 还是旧值（off），30 秒巡检恰好读到这一拍，就把正在从音响出声的模拟输出
# 切去 HDMI —— 用户听到的是「响了 5 秒声音自己跑到电视上去了」。
# jack 侦测是硬件去抖做得最差的一环，读一次就当真就是这次抖动换设备的根因。
JACK_SETTLE_SEC = 0.25

# profile 刚切完的静默期（秒）：这期间不许再反向切。
# 没有这个窗口，一次误读会立刻引发反向切换，两次误读就是来回跳。
PROFILE_LOCK_SEC = 4.0

_JACK_CACHE = {}          # alsa_idx -> 上一次采信过的插孔状态
_PROFILE_LOCK_UNTIL = 0.0

# 插孔读数怎么算「插着」：按 codec 当下的开关读，不再攒历史。
#
# 上一版为了躲开「Line Out 常年报 on」的误判，要求「本会话里先见过稳定没插、
# 之后才插上」才算人插的。真机 2026-12-10（laomi，迷你主机，只有一路耳机孔，
# 音响常年插着）证明这条路是死的：开机就是插着的状态，那个「先没插」永远等
# 不到，规则一次都不触发 —— 息屏 HDMI sink 消失才落到 3.5（有声音），一亮屏
# HDMI 回来按优先级把默认输出抢走（没声音），回声消除的参考信号跟着来回重建，
# 语音唤醒一起时灵时不灵。
#
# 现在只认「准的那个插孔开关」：ALC222 上 `Front Headphone Jack` 真反映插拔
# （插着 on、拔掉 off），`Line Out Jack` / `Speaker Phantom Jack` 不可信，
# 这条甄别在 _analog_jack_switches() 里做；settle 防抖仍保留，用来吃掉开机
# 那一两拍 codec 初始化时的抖动。
_JACK_CACHE = {}          # alsa_idx -> 上一次采信过的插孔状态
_PROFILE_LOCK_UNTIL = 0.0

# 「profile 说这条输出在，但 sink 根本没建出来」的重建记账。
# 真机踩到（2026-12-10，laomi）：开机那一下两张 pulseaudio 抢设备，用户会话
# 这条把声卡挂上了 output:hdmi-stereo 却没能把 sink 建出来 —— 于是默认输出
# 落到平台蜂鸣器上，整台电视没声音，而 profile 读起来完全正常，30 秒巡检也
# 觉得「已经是 HDMI 了，不用动」。所以这里必须按「sink 在不在」判，不能按
# profile 判；重建有次数上限，避免拔线时每 30 秒拆装一次声卡。
SINK_REBUILD_MIN_SEC = 60.0   # 两次重建之间至少隔这么久
SINK_REBUILD_MAX = 3          # 连续失败这么多次就只写一行日志，不再试
_SINK_REBUILD = {}            # card 名 -> (上次重建时间, 连续失败次数)

# 「刚还在播」的容忍时长（秒）：起播/切集那一下 sink-inputs 会短暂为空。
PLAY_GUARD_SEC = 5.0
_LAST_PLAY_AT = 0.0
_LAST_PLAY_SINK = ""


def _analog_jack_switches(alsa_idx):
    """读 codec 的插孔开关，返回 {开关名: 是否 on}（只含模拟输出类插孔）。

    不能信 PulseAudio 的端口 available：ALC662 上 `analog-output-lineout`
    没插也常年 available，照着判断等于永远"插着"。可靠的是 codec 自己的
    jack switch：`amixer -c 3 contents` 里的 `Front Headphone Jack` /
    `Line Out Jack` / `Line Jack`，插上才 on。Speaker Phantom Jack 是假的
    （无喇叭也 on），HDMI/DP Jack 与本判定无关，一律排除。
    """
    if alsa_idx in (None, ""):
        return {}
    try:
        out = subprocess.run(["amixer", "-c", str(alsa_idx), "contents"],
                             capture_output=True, text=True, timeout=5,
                             env=dict(os.environ, LC_ALL="C")).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    switches = {}
    name = ""
    for line in out.splitlines():
        if "name='" in line:
            name = line.split("name='", 1)[1].split("'", 1)[0]
            continue
        stripped = line.strip()
        if not stripped.startswith(": values="):
            continue
        low = name.lower()
        if "jack" not in low or any(k in low for k in _JACK_IGNORE):
            continue
        switches[name] = stripped.split("=", 1)[1].strip().lower() == "on"
    return switches


def _analog_jack_plugged(alsa_idx, settle=True):
    """板载 3.5mm 口（耳机/线路输出）是不是真插了东西。

    返回值是三态：True（插着）/ False（没插）/ None（**这一拍不可信，别动**）。
    settle=True 时，读数若与上一次采信值不同，隔 JACK_SETTLE_SEC 复读一次，
    两次一致才采信；不一致就是正在翻转，返回 None 让调用方这一轮什么都不做。
    这比"读一次就切设备"重要得多：切 profile 会销毁整条 sink，误判的代价是
    用户正在听的声音当场消失。
    """
    switches = _analog_jack_switches(alsa_idx)
    if not switches:
        return False
    now = any(switches.values())
    prev = _JACK_CACHE.get(str(alsa_idx))
    if settle and prev is not None and now != prev:
        time.sleep(JACK_SETTLE_SEC)
        again = _analog_jack_switches(alsa_idx)
        if not again:
            return None
        confirm = any(again.values())
        if confirm != now:
            return None
        now = confirm
    _JACK_CACHE[str(alsa_idx)] = now
    return now


def _jack_user_wants_analog():
    """3.5mm 上现在有没有东西（以最近一次采信的读数为准）。

    v2.7.13 改：以前这里要求「本会话里先见过没插、之后才插上」才算人插的。
    laomi 是迷你主机——只有一路耳机孔、一路麦克风孔，音响常年插在耳机孔上。
    开机时就已经插着，永远凑不出「先 off 后 on」，于是插孔规则一次也没生效：
    结果息屏时 HDMI sink 消失才落到 3.5（有声音），一亮屏 HDMI 一出现就把默认
    抢回去（声音跑到显示器），回声消除的参考信号跟着来回重建，语音唤醒跟着
    失灵。现在按读数算：咬着就有声音的那个孔优先，别让 HDMI 抢。
    """
    return any(_JACK_CACHE.values())


def _profile_target(card, connected, playing="", jack=None):
    """这张声卡该用哪个 profile（空串 = 不用动）。

    HDMI 那头接着设备 → 走 HDMI；拔掉了还停在 HDMI → 退回模拟，否则
    后面板的 3.5mm 会跟着一起消失。

    三条不许插手的场景（真机踩到的）：
      * 插孔状态这一拍不可信（jack is None）：插头刚插上的几百毫秒里 codec
        的 jack switch 还是旧值，按旧值切一次就是把正在响的声音抢走；
      * 3.5mm 口插着音箱/耳机：那是人刚做的选择，抢回 HDMI 等于把声音
        从刚插上的音箱里拽走；
      * 有声音正在从模拟口出：切 profile 会把那条 sink 整个销毁，播放当场断。
    """
    idx = card.get("alsa_card")
    if idx is None:
        return ""
    active = card.get("active") or ""
    profiles = card.get("profiles") or {}
    hdmi_ok = profiles.get(HDMI_PROFILE, (False, 0))[0]
    analog_ok = profiles.get(ANALOG_PROFILE, (False, 0))[0]
    if jack is None:
        jack = _analog_jack_plugged(idx)
    if jack is None:
        return ""
    if idx in connected:
        if "hdmi" not in active and hdmi_ok:
            if jack:
                return ""
            if playing and "analog" in playing:
                return ""
            return HDMI_PROFILE
        if "hdmi" in active and analog_ok and jack:
            # 反方向：显示器接着、但刚往 3.5mm 插了耳机/音箱 —— 跟系统一样
            # 让插孔赢，否则用户插上了还是从显示器出声。
            if playing and "hdmi" in playing:
                return ""
            return ANALOG_PROFILE
        return ""
    if "hdmi" in active and analog_ok:
        if playing and "hdmi" in playing:
            return ""
        return ANALOG_PROFILE
    return ""


def _expected_sink(card_name, active_profile):
    """这张卡按当前 profile 应该有的那条 sink 名（推不出来返回空串）。

    PulseAudio 的命名是死的：声卡 `alsa_card.pci-0000_04_00.1` + profile
    `output:hdmi-stereo` → 信宿 `alsa_output.pci-0000_04_00.1.hdmi-stereo`。
    """
    if not card_name or not active_profile or active_profile == "off":
        return ""
    if card_name.startswith("alsa_card."):
        base = "alsa_output." + card_name[len("alsa_card."):]
    else:
        base = card_name
    part = active_profile.split(":", 1)[-1]
    if not part:
        return ""
    return "%s.%s" % (base, part)


def _sink_missing(card_name, active_profile, sink_names):
    want = _expected_sink(card_name, active_profile)
    if not want:
        return False
    # echo-cancel 造出来的那条不算数：它挂在 master 上，master 没了它也会没。
    if want in sink_names:
        return False
    return True


def _rebuild_sink(card_name, active_profile, why):
    """profile 对、sink 不在 → 拆一次再装回来，逼 PulseAudio 重建信宿。"""
    last, fails = _SINK_REBUILD.get(card_name, (0.0, 0))
    now = time.time()
    if fails >= SINK_REBUILD_MAX:
        return False
    if now - last < SINK_REBUILD_MIN_SEC:
        return False
    _SINK_REBUILD[card_name] = (now, fails + 1)
    env = dict(os.environ, LANG="C", LC_ALL="C")
    try:
        subprocess.run(["pactl", "set-card-profile", card_name, "off"],
                       capture_output=True, text=True, timeout=5, env=env)
        time.sleep(0.3)
        r = subprocess.run(["pactl", "set-card-profile", card_name, active_profile],
                           capture_output=True, text=True, timeout=5, env=env)
        # set-card-profile 成功 ≠ sink 建出来了：模块加载是异步的，失败也只
        # 写日志不回错误。所以必须回读一次「那条 sink 到底在不在」。
        time.sleep(0.3)
        out = subprocess.run(["pactl", "list", "short", "sinks"],
                             capture_output=True, text=True, timeout=5,
                             env=env).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    names = set()
    for line in (out or "").splitlines():
        parts = line.split("\t")
        if len(parts) >= 2 and parts[1].strip():
            names.add(parts[1].strip())
    want = _expected_sink(card_name, active_profile)
    if r.returncode == 0 and want and want in names:
        _SINK_REBUILD.pop(card_name, None)
        print("[tv] 声卡 %s 的 sink 没建出来（%s），已按 profile %s 重建"
              % (card_name, why, active_profile), flush=True)
        return True
    print("[tv] 声卡 %s 的 sink 重建失败（%s）：profile=%s，sink 仍不在（%s）"
          % (card_name, why, active_profile,
             (r.stderr or r.stdout or "").strip()[:120]), flush=True)
    return False


def ensure_audio_profiles(verbose=False):
    """让每张声卡的 profile 跟 HDMI 实际插拔对上。

    这一步不做，HDMI 就**根本不存在 sink**：真机（2026-12-03，kankan）上
    ALC662 的 output:analog-stereo 优先级 39268，比 output:hdmi-stereo 的
    38668 高，PulseAudio 加载声卡时选的是模拟输出 → HDMI 那条 sink 没被创建
    → ensure_audio() 再怎么挑都只能看到模拟输出。后面板没插音箱，于是
    「电视桌面整个没声音」，而放测试音时 sink 还是 RUNNING，看着一切正常。

    第二件事（2026-12-10 真机）：profile 已经是对的，但 sink 压根没建出来
    —— 开机时两条 pulseaudio 抢声卡就是这个后果。所以除了「该不该切」，
    还要查「切完之后那条 sink 到底在不在」，不在就拆装一次重建。
    """
    global _PROFILE_LOCK_UNTIL
    # 刚切完的静默期：插拔瞬间 jack 会抖，一次误读加一次立刻反向切换，
    # 用户听到的就是「声音自己来回跳」。静默期内一律不动。
    if time.time() < _PROFILE_LOCK_UNTIL:
        return 0
    env = dict(os.environ, LANG="C", LC_ALL="C")
    try:
        text = subprocess.run(["pactl", "list", "cards"], capture_output=True,
                              text=True, timeout=5, env=env).stdout
        sinks_out = subprocess.run(["pactl", "list", "short", "sinks"],
                                   capture_output=True, text=True, timeout=5,
                                   env=env).stdout
    except (OSError, subprocess.SubprocessError):
        return 0
    cards = _parse_cards(text)
    if not cards:
        return 0
    sink_names = set()
    for line in (sinks_out or "").splitlines():
        parts = line.split("\t")
        if len(parts) >= 2 and parts[1].strip():
            sink_names.add(parts[1].strip())
    connected = _eld_connected_cards()
    playing = _audio_playing_sink() or _recently_playing()
    changed = 0
    for name, card in cards.items():
        # 插孔只测一次，判定与日志用同一份读数：分两次读会出现
        # 「日志写插着、实际按没插切的」这种自相矛盾的现场。
        jack = _analog_jack_plugged(card.get("alsa_card"))
        target = _profile_target(card, connected, playing, jack=jack)
        if target:
            r = subprocess.run(["pactl", "set-card-profile", name, target],
                               capture_output=True, text=True, timeout=5, env=env)
            if r.returncode == 0:
                changed += 1
                _PROFILE_LOCK_UNTIL = time.time() + PROFILE_LOCK_SEC
                # 音频被"抢走"是用户唯一能直接听出来的故障，切换必须留日志，
                # 不能只在启动时 verbose 打印 —— 否则事后查起来一片空白。
                if target == ANALOG_PROFILE:
                    why = "3.5mm 插着音箱/耳机" if jack else "HDMI 已拔掉"
                else:
                    why = "HDMI 已接显示器"
                print("[tv] 声卡 %s profile：%s -> %s（%s）"
                      % (name, card.get("active") or "?", target, why), flush=True)
            continue
        # 没要切，但这个 profile 对应的 sink 可能根本不存在（见函数注释）。
        active = card.get("active") or ""
        if _sink_missing(name, active, sink_names):
            idx = card.get("alsa_card")
            # 只在「这条输出真的有东西接」时重建：HDMI 拔了却还挂着 hdmi
            # profile 是另一种情况，交给上面的切换逻辑，别在这里反复拆装。
            if idx in connected and "hdmi" in active:
                if _rebuild_sink(name, active, "HDMI 接着但没有 hdmi sink"):
                    changed += 1
                    _PROFILE_LOCK_UNTIL = time.time() + PROFILE_LOCK_SEC
            elif jack and "analog" in active:
                if _rebuild_sink(name, active, "3.5mm 插着但没有模拟 sink"):
                    changed += 1
                    _PROFILE_LOCK_UNTIL = time.time() + PROFILE_LOCK_SEC
    return changed


def _parse_sinks(text):
    """解析 pactl list sinks，返回 {名称: {port, ports, mute, volume, index, driver, props}}。"""
    sinks = {}
    cur = None
    in_ports = False
    in_props = False
    for line in text.splitlines():
        raw = line.rstrip("\n")
        stripped = raw.strip()
        if stripped.startswith("Sink #"):
            cur = {"index": stripped.split("#", 1)[1].strip(),
                   "port": "", "ports": [], "mute": False, "volume": 0,
                   "driver": "", "props": {}}
            in_ports = False
            in_props = False
            continue
        if cur is None:
            continue
        if stripped.startswith("Name:"):
            sinks[stripped.split(":", 1)[1].strip()] = cur
            continue
        if stripped.startswith("Driver:"):
            cur["driver"] = stripped.split(":", 1)[1].strip()
            continue
        if stripped.startswith("Mute:"):
            # 值可能被本地化（中文系统下是 "Mute: 否"），所以按词表认，
            # 且只在这里认 yes —— 不能 `== "yes"` 硬比，否则所有设备都判成没静音。
            _val = stripped.split(":", 1)[1].strip().lower()
            cur["mute"] = _val.startswith("yes") or _val == "是"
            continue
        if stripped.startswith("Volume:") and not cur["volume"]:
            m = re.search(r"(\d+)%", stripped)
            if m:
                cur["volume"] = int(m.group(1))
            continue
        if stripped.startswith("Active Port:"):
            cur["port"] = stripped.split(":", 1)[1].strip()
            continue
        if stripped == "Properties:":
            in_props = True
            in_ports = False
            continue
        if stripped == "Ports:":
            in_props = False
            in_ports = True
            continue
        if stripped == "Formats:":
            in_props = False
            in_ports = False
            continue
        if in_props:
            if " = " in stripped:
                key, val = stripped.split(" = ", 1)
                cur["props"][key.strip()] = val.strip().strip('"')
            continue
        if in_ports and ":" in stripped and "(" in stripped:
            name = stripped.split(":", 1)[0].strip()
            ptype = ""
            pm = re.search(r"type:\s*([A-Za-z]+)", stripped)
            if pm:
                ptype = pm.group(1)
            prio = 0
            pm2 = re.search(r"priority:\s*(\d+)", stripped)
            if pm2:
                prio = int(pm2.group(1))
            avail = "available" in stripped and "not available" not in stripped
            cur["ports"].append((name, ptype, prio, avail))
            continue
        if in_ports and not stripped:
            in_ports = False
    return sinks


def _audio_playing_sink():
    """当前**真的在出声**的 sink 名（没有返回空串）。

    只看 sink-inputs 会误判：暂停的播放器、Chromium 的空音频流都是 Corked
    （已挂起），它们仍挂在某个 sink 上但不发声。以前按「第一条流」取，于是
    一个挂起的流就能把「绝不切走」这条规则一直锁在模拟输出上。

    同时记下「最近一次看到流的时间」：起播瞬间、切集瞬间、流刚被销毁的
    一瞬间，这里都会返回空串，而那一刻正是巡检最容易把 sink 切走的窗口。
    调用方用 _recently_playing() 把这段空档也算成「还在播」。
    """
    global _LAST_PLAY_AT, _LAST_PLAY_SINK
    try:
        out = subprocess.run(["pactl", "list", "sink-inputs"],
                             capture_output=True, text=True, timeout=5,
                             env=dict(os.environ, LANG="C", LC_ALL="C")).stdout
    except (OSError, subprocess.SubprocessError):
        return ""
    idx = ""
    for block in out.split("Sink Input #")[1:]:
        sink = ""
        corked = False
        for line in block.splitlines():
            stripped = line.strip()
            if stripped.startswith("Sink:"):
                sink = stripped.split(":", 1)[1].strip()
            elif stripped.startswith("Corked:"):
                corked = stripped.split(":", 1)[1].strip().lower().startswith("yes")
        if sink and not corked:
            idx = sink
            break
    if not idx:
        return ""
    try:
        sinks_txt = subprocess.run(["pactl", "list", "sinks"],
                                   capture_output=True, text=True, timeout=5,
                                   env=dict(os.environ, LANG="C",
                                            LC_ALL="C")).stdout
    except (OSError, subprocess.SubprocessError):
        return ""
    for name, info in _parse_sinks(sinks_txt).items():
        if info["index"] == idx:
            _LAST_PLAY_AT = time.time()
            _LAST_PLAY_SINK = name
            return name
    return ""


def _recently_playing():
    """把「刚还在播、这一拍刚好读到空」的窗口也算成正在播。

    起播、切集、播放器重建流的那几百毫秒里 sink-inputs 是空的；如果巡检
    正好落在这个窗口，就会把用户正在听的模拟输出整个切走（切 profile 会
    销毁 sink），听感上就是「响了几秒忽然没了」。PLAY_GUARD_SEC 是那段
    空档的容忍时长。
    """
    if _LAST_PLAY_SINK and (time.time() - _LAST_PLAY_AT) < PLAY_GUARD_SEC:
        return _LAST_PLAY_SINK
    return ""


def _is_junk_sink(name, info=None):
    """通用虚拟输出判定（不依赖具体机型名称）。

    优先看 PulseAudio 的通用元数据：device.class 不是 sound（filter/abstract
    等）、挂在其它 sink 上的 filter/remap（有 device.master_device）、虚拟
    module 驱动（echo-cancel/null-sink/remap/loopback/virtual）以及非真实声卡
    的 ALSA 驱动（pcspkr/loopback/dummy）。名字规则只作为缺少属性时的兜底，
    覆盖蜂鸣器、回声消除、auto_null 等常见虚拟输出。
    """
    n = (name or "").lower()
    if ("pcspkr" in n or "snd_pcsp" in n or "snd_aloop" in n
            or n.endswith(".beep") or n.endswith(".echo-cancel")
            or n == "auto_null" or n.startswith("auto_null.")):
        return True
    if not isinstance(info, dict):
        return False
    props = info.get("props") or {}
    cls = str(props.get("device.class") or "").strip().lower()
    if cls and cls != "sound":
        return True
    if props.get("device.master_device"):
        return True
    driver = str(info.get("driver") or "").strip().lower()
    if any(m in driver for m in ("module-echo-cancel", "module-null-sink",
                                 "module-remap-sink", "module-loopback",
                                 "module-virtual")):
        return True
    alsa_drv = str(props.get("alsa.driver_name") or "").strip().lower()
    if alsa_drv in ("snd_pcsp", "snd_aloop", "snd_dummy") or "pcsp" in alsa_drv:
        return True
    return False


_AUDIO_NULL_RESTART_AT = 0.0


def _physical_audio_card_ids(root="/proc/asound"):
    """有真实声卡时返回它的 id 列表；pcsp 蜂鸣器/loopback 这类虚拟卡不算。"""
    out = []
    for path in sorted(glob.glob(os.path.join(root, "card*", "id"))):
        try:
            with open(path, encoding="utf-8", errors="ignore") as fh:
                ident = fh.read().strip()
        except OSError:
            continue
        low = ident.lower()
        if not low or "pcsp" in low or "loopback" in low:
            continue
        out.append(ident)
    return out


def _has_physical_audio_card():
    return bool(_physical_audio_card_ids())


def _should_restart_for_null_sink():
    """有真实声卡却只有假输出时，允许重启 PulseAudio（60 秒冷却）。

    典型现场（全新 fnOS，2.7.163 momo）：旧 pulseaudio 启动时没挂到随包
    alsa-mixer profile-set，声卡一个都没建出来；但进程还活着、native socket
    也在，所以 ensure_audio 的「pactl 不通才重启」不会触发，它只会一直看到
    auto_null。升级后新会话的 bwrap 挂载已补齐，但 pid 1 的旧 pulseaudio
    会跨会话存活；这里识别出「有硬件卡却只有 auto_null」后主动重启一次，
    新进程就能按 profile-sets 建出 HDMI / 模拟 sink。
    """
    global _AUDIO_NULL_RESTART_AT
    if not _has_physical_audio_card():
        return False
    now = time.time()
    if now - _AUDIO_NULL_RESTART_AT < 60.0:
        return False
    _AUDIO_NULL_RESTART_AT = now
    return True


def _manual_sink_conf():
    """面板上手动指定的输出，返回 (当前手动, 上一次手动过)。

    空串表示自动。配置落在 /usr/local/share/fnos-tv/audio.json（面板 root
    写、桌面用户 0644 读）。文件不在或坏了统一当自动：配置读不出来不该
    让电视没声音。
    """
    try:
        data = C_STATE.AUDIO.read() or {}
    except Exception:                       # noqa: BLE001
        return "", ""
    if not isinstance(data, dict):
        return "", ""
    return (str(data.get("sink") or "").strip(),
            str(data.get("last_manual") or "").strip())


def _port_available(sink):
    """该 sink 的当前端口是否可用（没有端口信息的按可用处理）。"""
    if not sink["ports"]:
        return True
    for name, _t, _p, avail in sink["ports"]:
        if name == sink["port"]:
            return avail
    return any(a for _n, _t, _p, a in sink["ports"])


def _analog_jack_state():
    """板载 3.5mm 口（耳机/线路输出）当前是否插着东西。

    返回 True（插着）/ False（没插）/ None（这一拍读数不可信，别动）。
    为什么要遍历所有声卡：这台机器 HDMI 是独立一块 codec（04:00.1），模拟
    输出在另一块（04:00.6），「同一张卡上插孔赢过 HDMI」那套判断根本不适用，
    必须单独问「模拟卡上的孔有没有插东西」。
    """
    try:
        text = subprocess.run(["pactl", "list", "cards"], capture_output=True,
                              text=True, timeout=5,
                              env=dict(os.environ, LANG="C", LC_ALL="C")).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    for _name, card in _parse_cards(text).items():
        profiles = card.get("profiles") or {}
        if profiles.get(ANALOG_PROFILE, (False, 0))[0]:
            return _analog_jack_plugged(card.get("alsa_card"))
    return None


def _sink_index_map(sinks):
    return {info.get("index"): name for name, info in sinks.items()}


def _move_sink_inputs(target, sinks):
    """把正在响的流搬到目标 sink 上，插音响那一下声音当场跟着走。"""
    idx2name = _sink_index_map(sinks)
    try:
        out = subprocess.run(["pactl", "list", "short", "sink-inputs"],
                             capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return 0
    moved = 0
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        sid, sink_idx = parts[0].strip(), parts[2].strip()
        if idx2name.get(sink_idx) == target:
            continue
        r = subprocess.run(["pactl", "move-sink-input", sid, target],
                           capture_output=True, timeout=5)
        if r.returncode == 0:
            moved += 1
    return moved


def _best_sink_by_priority(sinks):
    """按端口优先级挑最好的可用输出。

    PulseAudio 自带的端口优先级：Speaker(10000) > Headphones(9900) >
    Line(9000) > HDMI(5900)。这里再补一条电视场景的规则：如果 HDMI 端口
    可用（显示器/电视接着），且当前没有任何声音在播，HDMI 优先——电视的声音
    本来就走 HDMI。
    """
    def _score(item):
        name, info = item
        best = max([p for _n, _t, p, a in info["ports"] if a] or [0])
        is_hdmi = ("hdmi" in name.lower()) or any(
            t.lower() == "hdmi" and a for _n, t, _p, a in info["ports"])
        return (1 if is_hdmi else 0, best)

    cands = [(n, i) for n, i in sinks.items() if _port_available(i)]
    if not cands:
        cands = list(sinks.items())
    if not cands:
        return ""
    # HDMI 优先：只要 HDMI 可用就用它（电视/显示器自带喇叭）
    hdmi = [n for n, i in cands
            if "hdmi" in n.lower()
            or any(t.lower() == "hdmi" and a for _pn, t, _p, a in i["ports"])]
    if hdmi:
        return hdmi[0]
    cands.sort(key=lambda kv: max([p for _n, _t, p, a in kv[1]["ports"] if a] or [0]),
               reverse=True)
    return cands[0][0]


def ensure_audio(verbose=False):
    """自动挑选音频输出（有优先级，不需要人管）。

    决策顺序：
      1. 正在出声的那个输出 —— 绝不切走（避免播到一半换设备）
      2. 当前默认输出如果还在、端口可用 —— 保持用户上次的选择
      3. 否则按优先级自动挑：HDMI/显示器（电视场景优先）> 端口优先级最高的可用输出
    在挑 sink 之前先调 ensure_audio_profiles()：HDMI 接显示器时把声卡 profile
    切到 HDMI，否则 HDMI sink 不存在，第 3 条根本无从谈起。
      4. 选中的设备若是静音或音量 0，解除静音并给一个可听的起始音量
    PulseAudio 连不上时会先自动重启音频服务。
    """
    if not _pactl_ok():
        if not restart_audio_server():
            return
    try:
        # 第一步永远是「让 profile 对」：profile 不对，HDMI 那条 sink 连
        # 创建都不会创建，后面按 sink 挑设备等于白挑（见 ensure_audio_profiles）。
        ensure_audio_profiles(verbose=verbose)
        # 设备热插拔自动切换（USB 声卡/蓝牙耳机接上就切过去）
        # 这个模块每 30 秒巡检都要用一次，必须先查再加载：pactl load-module
        # 不去重，反复 load 会在同一次会话里堆出一串同名模块。
        try:
            mods = subprocess.run(["pactl", "list", "short", "modules"],
                                  capture_output=True, text=True, timeout=5).stdout
            if "switch-on-connect" not in mods:
                subprocess.run(["pactl", "load-module", "module-switch-on-connect"],
                               capture_output=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            pass
        def _read_sinks():
            text = subprocess.run(["pactl", "list", "sinks"], capture_output=True,
                                  text=True, timeout=5,
                                  env=dict(os.environ, LANG="C", LC_ALL="C")).stdout
            return _parse_sinks(text)

        sinks = _read_sinks()
        # 蜂鸣器 / auto_null 不是喇叭：留在候选里就会把"保持上次选择"这条
        # 规则锁死在它们身上，真实 HDMI/模拟输出永远没机会被选中。
        real = {n: i for n, i in sinks.items() if not _is_junk_sink(n, i)}
        if sinks and not real and _should_restart_for_null_sink():
            print("[tv] 有真实声卡但只有假输出（auto_null/蜂鸣器）：重启 PulseAudio 重新加载声卡配置",
                  flush=True)
            if restart_audio_server():
                time.sleep(1.0)
                try:
                    ensure_audio_profiles(verbose=verbose)
                except Exception:               # noqa: BLE001
                    pass
                sinks = _read_sinks()
                real = {n: i for n, i in sinks.items() if not _is_junk_sink(n, i)}
        if real:
            sinks = real
        elif sinks:
            # 只剩蜂鸣器/auto_null 这类假输出，说明真声卡压根没建出 sink（见
            # ensure_audio_profiles）。这时候把默认输出设成假输出，等于把
            # 「没有声音」钉死在这台机器上，下次开机也照抄这份默认值 ——
            # 真机（2026-12-10）就是这么把电视弄哑的，宁可不动。
            print("[tv] 只有蜂鸣器或 auto_null 一类的假输出，暂不改默认输出（等声卡 sink 建出来）",
                  flush=True)
            return
        if not sinks:
            return
        try:
            cur = subprocess.run(["pactl", "get-default-sink"], capture_output=True,
                                 text=True, timeout=5).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            cur = ""

        playing = _audio_playing_sink() or _recently_playing()
        # 面板手动选定的输出：压过下面所有自动规则（插孔、正在出声、上次默认）。
        # 用户点过按钮就是明确意图，自动逻辑不能再把它抢走——否则「手动切到
        # 3.5mm，一插 HDMI 又被抢回显示器」，等于按钮没用。
        manual, last_manual = _manual_sink_conf()
        manual_ok = bool(manual) and manual in sinks
        if manual and not manual_ok:
            print("[tv] 手动指定的输出 %s 当前不存在，按自动规则挑" % manual,
                  flush=True)
        # 3.5mm 插着音箱/耳机：插孔赢过 HDMI。原来这里先是「正在出声的不动」，
        # 再是「保持上次的默认输出」，而 HDMI 又常年可用 —— 三条叠起来的结果
        # 就是插上音响后声音还在电视上，插孔那条规则永远轮不到执行。
        analog_sink = next((n for n in sinks if "analog" in n.lower()), "")
        jack = _analog_jack_state() if analog_sink else None
        # 3.5mm 插着东西就赢过 HDMI，而且**不看历史**：这台迷你主机只有一路
        # 耳机孔，音响常年插着，开机读数就是 on。以前要求「先见过没插、后来
        # 才插上」，等于这条规则永远不触发 —— 息屏时 HDMI sink 消失才落到
        # 3.5，一亮屏又被 HDMI 抢走（2026-12-10 真机原话：息屏有声、亮屏被抢）。
        # 读数「正在翻转」（None）时也算赢：宁可这一轮留在 3.5，等下一轮巡检
        # 确认，也不要开机那一拍就把声音交给显示器（真机日志里那条
        # `(无) -> hdmi-stereo（jack=None）` 就是它）。
        jack_wins = (jack is not False and bool(analog_sink)
                     and _port_available(sinks[analog_sink]))
        if manual_ok:
            target = manual
        elif jack_wins:
            target = analog_sink
        elif playing and playing in sinks:
            target = playing
        elif cur in sinks and _port_available(sinks[cur]) and cur != last_manual:
            hdmi_sink = next((n for n in sinks if "hdmi" in n.lower()), "")
            if "analog" in cur and hdmi_sink and not jack_wins:
                # 默认输出停在空着的模拟口上（上一次误判留下的）：HDMI 那头
                # 有 sink 就说明接着显示器，让回去。否则电视会一直哑着。
                target = hdmi_sink
            else:
                target = cur
        else:
            # 兜底也按「HDMI 有 ELD 就优先」，别让优先级数字把电视让给空孔。
            target = _best_sink_by_priority(sinks)

        if not target:
            return
        if target != cur:
            subprocess.run(["pactl", "set-default-sink", target],
                           capture_output=True, timeout=5)
            # 切到 3.5 时把正在响的流一起搬过去：只改默认输出的话，已经从
            # HDMI 起播的那条流还挂在 HDMI 上 —— 用户看到默认换了、声音却没回来。
            # 手动指定同理：用户点了按钮，正在播的那条必须当场跟过去。
            moved = (_move_sink_inputs(target, sinks)
                     if (manual_ok or "analog" in target.lower()) else 0)
            # 音频被"抢走/挪走"是用户唯一能直接听出来的故障，一律留日志
            print("[tv] 音频输出切换：%s -> %s（%s%s；jack=%s）"
                  % (cur or "(无)", target,
                     "面板手动指定" if manual_ok
                     else ("3.5mm 插着音箱/耳机" if jack_wins else "按优先级选可用输出"),
                     ("，搬走 %d 条流" % moved) if moved else "",
                     jack),
                  flush=True)
        # 只在静音/音量为 0 时补一个可听值，之后交给用户自己调
        info = sinks.get(target) or {}
        if info.get("mute"):
            subprocess.run(["pactl", "set-sink-mute", target, "0"],
                           capture_output=True, timeout=5)
        if info.get("volume", 0) <= 0:
            subprocess.run(["pactl", "set-sink-volume", target, "70%"],
                           capture_output=True, timeout=5)
    except (OSError, subprocess.SubprocessError, FileNotFoundError):
        pass
