# -*- coding: utf-8 -*-
"""麦克风选源 + 回声消除，语音键录音（voice_input）和常驻唤醒（wake_word）共用。

为什么要抽出来：两处都要「跳过 .monitor 拿真实麦克风」和「把电视机自己放的
声音从拾音里减掉」。各写一份的结果就是改一处漏一处——语音键修好了，唤醒
仍然会听到电视里的台词，把「你好飞牛」按错词识别出来。

回声消除走 PulseAudio 的 module-echo-cancel（webrtc AEC）：它把 sink 的
monitor 当参考信号，从麦克风里减掉同一路声音。加载后多出一个 source
`fnos_tv_ec`，录音只用这个名字，播放仍走默认 sink（不改系统路由）。
"""

from __future__ import annotations

import subprocess
import time

EC_SOURCE = "fnos_tv_ec"
EC_SINK = "fnos_tv_ec_out"


def _pactl(*args, timeout=3):
    try:
        return subprocess.run(["pactl"] + list(args), capture_output=True,
                              text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None


def list_sources():
    out = _pactl("list", "short", "sources")
    names = []
    for line in (out.stdout if out else "").splitlines():
        parts = line.split("\t")
        if len(parts) >= 2 and parts[1].strip():
            names.append(parts[1].strip())
    return names


def default_sink():
    out = _pactl("get-default-sink")
    return (out.stdout or "").strip() if out and out.returncode == 0 else ""


def real_mics():
    """排除回环和不属于我们的虚拟源，只留真麦克风。"""
    return [n for n in list_sources()
            if not n.endswith(".monitor") and n != EC_SOURCE
            and not n.startswith(EC_SINK)]


def pick_mic():
    """挑一个真实麦克风：usb 优先，其次 mic / input，最后随便一个真人能说话的。

    不能直接信 PulseAudio 默认源——它可能是 alsa_output.*.monitor，录音录的是
    电脑自己放的声音，安静屋里永远 -90dB，VAD 一句也切不出来。
    """
    names = real_mics()
    if not names:
        return ""
    for kw in ("usb-", "mic", "input"):
        for n in names:
            if kw in n.lower():
                return n
    return names[0]


def _ec_masters():
    """现成 module-echo-cancel 的 (模块号, source_master, sink_master) 列表。"""
    out = _pactl("list", "short", "modules")
    items = []
    for line in (out.stdout if out else "").splitlines():
        parts = line.split("\t")
        if len(parts) < 3 or parts[1] != "module-echo-cancel":
            continue
        args = parts[2]
        src = dst = ""
        for token in args.split():
            if token.startswith("source_master="):
                src = token.split("=", 1)[1]
            elif token.startswith("sink_master="):
                dst = token.split("=", 1)[1]
        items.append((parts[0], src, dst))
    return items


def _plain_sink(name):
    """把「回声消除自己造出来的那条 sink」还原成它的 master。

    真机踩到（2026-12-10）：默认输出曾经被设成
    `alsa_output.platform-pcspkr.mono-fallback.echo-cancel` —— 那是
    module-echo-cancel 自己建的 sink。再拿它当 sink_master 去加载模块，
    PulseAudio 只会回「Master sink not found」，然后这条路径每 15 秒重试
    一次、永远失败（日志里刷满了同一行）。所以进这个函数前必须先剥掉后缀，
    master 只能是真实设备。
    """
    name = (name or "").strip()
    if not name:
        return ""
    if name.endswith(".echo-cancel"):
        return name[:-len(".echo-cancel")]
    return name


def echo_cancel_source(mic, sink=None, force=False):
    """确保 `fnos_tv_ec` 存在且对着「当前默认输出」；做不到返回空串。

    幂等但会自我纠正：默认输出从 HDMI 换成 3.5mm 音响后，参考信号还挂在旧
    sink 上就减错了声音——残留的电视对白会被当成有人在说话，唤醒词和指令
    都跟着乱。所以 masters 对不上就重建。
    """
    mic = mic or pick_mic()
    sink = _plain_sink(sink or default_sink())
    if not mic or not sink:
        return ""
    names = list_sources()
    have = _ec_masters()
    if not force and EC_SOURCE in names and len(have) == 1:
        _mid, src, dst = have[0]
        if (not src or src == mic) and dst == sink:
            return EC_SOURCE
    if have or EC_SOURCE in names:
        unload_echo_cancel()
    mic = mic or pick_mic()
    sink = sink or default_sink()
    if not mic or not sink:
        return ""
    cmd = ["load-module", "module-echo-cancel",
           "source_name=%s" % EC_SOURCE,
           "source_master=%s" % mic,
           "sink_master=%s" % sink]
    out = _pactl(*cmd)
    # 成功时 pactl 只回一个模块号；失败回「失败：模块初始化失败」
    if not out or out.returncode != 0:
        return ""
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        if EC_SOURCE in list_sources():
            return EC_SOURCE
        time.sleep(0.1)
    return ""


def unload_echo_cancel():
    out = _pactl("list", "short", "modules")
    ids = []
    for line in (out.stdout if out else "").splitlines():
        parts = line.split("\t")
        if len(parts) >= 3 and parts[1] == "module-echo-cancel":
            ids.append(parts[0])
    for mid in ids:
        _pactl("unload-module", mid)
    return ids


def pick_input_source(aec=True):
    """录音/监听该用的源。aec 为真时优先回声消除源。"""
    mic = pick_mic()
    if aec:
        ec = echo_cancel_source(mic)
        if ec:
            return ec
    return mic
