# -*- coding: utf-8 -*-
"""音频设备热插拔监听：插上/拔掉一个设备，我们立刻知道，而不是等下一次轮询。

为什么要有这个模块：输出侧 `ensure_audio()` 每 5 秒轮询一次，唤醒词每 15 秒
才复核一次输入源。插拔设备的瞬间到下一次轮询之间有一段空窗，代价是用户直接
听得出来的那种故障——

  * 拔掉 HDMI（电视关了/切了输入）：默认输出还指着已经消失的 sink，桌面直接哑掉；
  * 插上 USB 声卡或蓝牙音响：声音还在电视上，用户以为「插上没反应」；
  * 拔掉 USB 麦克风：回声消除的源还挂在 `fnos_tv_ec`，而它的 master 已经没了，
    唤醒词从此一句也听不见（用户视角就是「语音唤醒怎么又用不了了」）。

PulseAudio 自己会在设备变化时广播事件（`pactl subscribe`），把这个事件流翻译成
「该重新复核了」就行。轮询保留做兜底：事件流断了（pulseaudio 重启）不至于失聪，
但日常插拔走事件，亚秒级跟上。

这里只做「感知 + 去抖 + 描述」，具体该切到哪个设备仍归 ensure_audio()
和 tv_audio_sources.pick_input_source() 决定——决策只有一份，别在这里长第二份。
"""

from __future__ import annotations

import os
import re
import subprocess
import threading
import time

# `Event 'new' on sink #12` / `Event 'remove' on card #3` /
# `Event 'change' on server #4294967295`
#
# sink_input/source_input 必须排在 sink/source 前面，并且后面要求紧跟 " #N"
# 或行尾——否则 `on sink_input #40` 会被前缀匹配成 `sink`，把「流开始播放」
# 当成「插了个设备」，插拔判定跟着在播到一半时抢路由（单测就是这么抓到它的）。
_EVENT_RE = re.compile(
    r"Event '(?P<op>[a-z]+)' on "
    r"(?P<kind>sink_input|source_input|sink|source|card|server)"
    r"(?=\s+#|\s*$)")

# 这些设备的增删改才影响「声音该落到哪」。sink_input/source_input 是流，
# 播放开始/结束会刷出来，跟着重挑一次没有意义，反而会在播到一半时抢路由。
_WATCH_KINDS = ("sink", "source", "card", "server")


def parse_event(line):
    """把一行 subscribe 输出解析成 (op, kind)；不是设备事件就返回 None。

    >>> parse_event("Event 'remove' on sink #12")
    ('remove', 'sink')
    >>> parse_event("Event 'change' on sink_input #40") is None
    True
    """
    m = _EVENT_RE.search(line or "")
    if not m:
        return None
    kind = m.group("kind")
    if kind not in _WATCH_KINDS:
        return None
    return m.group("op"), kind


def _pactl(*args, timeout=4):
    try:
        return subprocess.run(
            ["pactl"] + list(args), capture_output=True, text=True, timeout=timeout,
            env=dict(os.environ, LANG="C", LC_ALL="C"))
    except (OSError, subprocess.SubprocessError):
        return None


def _parse_blocks(text, key):
    """从 `pactl list sinks/sources` 里抠出每个条目的 Name/Description/State。

    只认 C locale 的输出（调用方已经设了 LANG=C）：中文描述里也带
    「Name:」这类子串的概率很低，但 locale 一变字段顺序就跟着变，别自找麻烦。
    """
    items = []
    name = desc = state = ""
    for line in (text or "").splitlines():
        s = line.strip()
        if s.startswith(key.capitalize() + " #"):
            if name:
                items.append({"name": name, "desc": desc, "state": state})
            name = desc = state = ""
        elif s.startswith("Name:") and not name:
            name = s.split(":", 1)[1].strip()
        elif s.startswith("Description:") and not desc:
            desc = s.split(":", 1)[1].strip()
        elif s.startswith("State:"):
            state = s.split(":", 1)[1].strip()
    if name:
        items.append({"name": name, "desc": desc, "state": state})
    return items


def snapshot():
    """当前输入/输出设备的实况，给日志和面板用（读不到就返回空结构）。"""
    out = {"sinks": [], "sources": [], "default_sink": "", "default_source": ""}
    s = _pactl("list", "sinks")
    if s and s.returncode == 0:
        out["sinks"] = _parse_blocks(s.stdout, "sink")
    s = _pactl("list", "sources")
    if s and s.returncode == 0:
        out["sources"] = _parse_blocks(s.stdout, "source")
    ds = _pactl("get-default-sink")
    if ds and ds.returncode == 0:
        out["default_sink"] = ds.stdout.strip()
    dsrc = _pactl("get-default-source")
    if dsrc and dsrc.returncode == 0:
        out["default_source"] = dsrc.stdout.strip()
    return out


def describe_change(before, after):
    """用一句人话描述设备变化，直接进日志/面板。

    比「Event change on card」有用得多：用户看到的应该是「拔掉了 USB 音频」
    这类他能对上自己刚才动作的句子。
    """
    def names(snap, kind):
        return {i["name"] for i in snap.get(kind) or []}

    parts = []
    for kind, word in (("sinks", "输出"), ("sources", "输入")):
        added = names(after, kind) - names(before, kind)
        removed = names(before, kind) - names(after, kind)
        for n in sorted(added):
            parts.append("新增%s设备 %s" % (word, n))
        for n in sorted(removed):
            parts.append("移除%s设备 %s" % (word, n))
    if not parts:
        if before.get("default_sink") != after.get("default_sink"):
            parts.append("默认输出 %s -> %s" % (before.get("default_sink") or "(无)",
                                              after.get("default_sink") or "(无)"))
        elif before.get("default_source") != after.get("default_source"):
            parts.append("默认输入 %s -> %s" % (before.get("default_source") or "(无)",
                                              after.get("default_source") or "(无)"))
    return "；".join(parts)


class DeviceWatch(object):
    """后台线程订阅 `pactl subscribe`，去抖后回调 on_change(kinds)。

    on_change 在工作线程里跑，调用方自己决定要不要再开线程——launcher 里
    ensure_audio() 会 spawn pactl，几秒都是可能的，别阻塞订阅本身。
    """

    def __init__(self, on_change, debounce=0.8, log=None):
        self.on_change = on_change
        self.debounce = debounce
        self.log = log or (lambda msg: None)
        self._stop = threading.Event()
        self._proc = None
        self._thread = None
        self._seen_kinds = set()
        self._fired_at = 0.0

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._run, name="audio-devwatch",
                                        daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        p = self._proc
        if p is not None:
            try:
                p.terminate()
            except OSError:
                pass

    def _run(self):
        backoff = 1.0
        while not self._stop.is_set():
            try:
                # env 必须钉成 C locale：桌面进程跑在 zh_CN 下，pactl 会把事件
                # 也翻译掉——真机抓到的是「事件"移除"于 客户端 #363」，
                # 而下面的正则只认 `Event 'remove' on ...`，于是订阅线程活着、
                # 事件一条也没认出来（2.7.98 装机后插拔没反应就是这么来的）。
                proc = subprocess.Popen(["pactl", "subscribe"], stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, text=True,
                                        bufsize=1,
                                        env=dict(os.environ, LANG="C", LC_ALL="C"))
            except (OSError, subprocess.SubprocessError):
                self._sleep(backoff)
                backoff = min(backoff * 2, 30.0)
                continue
            self._proc = proc
            backoff = 1.0
            try:
                for line in proc.stdout:
                    if self._stop.is_set():
                        break
                    ev = parse_event(line)
                    if not ev:
                        continue
                    self._seen_kinds.add(ev[1])
                    # 去抖：一次插拔会连刷 sink + card + server 好几行，
                    # 攒够 debounce 秒再复核一次，别一轮插拔触发五次切换。
                    now = time.monotonic()
                    if now - self._fired_at < self.debounce:
                        continue
                    self._fired_at = now
                    time.sleep(self.debounce)
                    kinds = set(self._seen_kinds)
                    self._seen_kinds.clear()
                    try:
                        self.on_change(kinds)
                    except Exception as exc:      # noqa: BLE001
                        self.log("设备监听回调出错：%s" % exc)
            finally:
                try:
                    proc.kill()
                except OSError:
                    pass
                self._proc = None
            if not self._stop.is_set():
                # subscribe 自己退出（pulseaudio 重启过一次就会这样），歇一下重连
                self._sleep(1.0)

    def _sleep(self, sec):
        deadline = time.monotonic() + sec
        while time.monotonic() < deadline and not self._stop.is_set():
            time.sleep(0.1)