#!/usr/bin/env python3
"""仪表盘磁贴——单文件插件：CPU / GPU / 内存实时占用，1×2 竖格。

数据全从本机读，不联网：
  CPU  —— /proc/stat 两次采样求差（和 top 一个算法，算的是「这 2 秒里忙的比例」）
  GPU  —— AMD 读 /sys/class/drm/card*/device/gpu_busy_percent；
          Intel i915 读 /sys/class/drm/card*/gt/gt*/rc6_residency_ms 两次
          采样的 RC6 驻留差（忙时占比 = 1 - RC6 增量 / 经过的毫秒数）；
          两种接口都读不到就显示 —（绝不编一个 0 出来）
  内存 —— /proc/meminfo 的 MemTotal / MemAvailable

为什么要「两次采样」：/proc/stat 里是开机以来的累计值，单看一次只能算出平均
负载，永远是一条平线。这里每次刷新（2 秒）拿一次、和上一次比，才是实时值。
"""
from __future__ import annotations

import glob
import threading
import time

PLUGIN = {
    "api": 1,
    "id": "sysmon",
    "name": "仪表盘",
    "version": "1.0.2",
    "author": "老米",
    "desc": "CPU / GPU / 内存实时占用，1×2 竖格",
    "tile": {
        "layout": "custom",
        "refresh": 5,
        "canvas": [5, 15],
        "size": [1, 2]
    },
    "on_ok": {
        "type": "event",
        "name": "ok"
    },
    "permissions": [
        "read:/proc",
        "read:/sys"
    ],
    "voice": {
        "keywords": ["仪表盘", "占用", "负载", "cpu", "内存"]
    }
}


from fntv_plugin import Plugin

p = Plugin(PLUGIN["id"])

_state = {"lock": threading.Lock(), "prev": None, "intel_prev": {}, "data": {}}


def _cpu_times():
    """(总时间, 空闲时间)，单位 jiffies。"""
    with open("/proc/stat", encoding="utf-8") as fh:
        parts = fh.readline().split()
    vals = [int(v) for v in parts[1:11]]          # user..guest，跳过 guest_nice
    idle = vals[3] + vals[4]                      # idle + iowait
    return sum(vals), idle


def _cpu_percent():
    """和上一拍比，算出这段区间的忙闲比。第一拍没有基准，返回 None。"""
    try:
        total, idle = _cpu_times()
    except (OSError, ValueError, IndexError):
        return None
    with _state["lock"]:
        prev = _state["prev"]
        _state["prev"] = (total, idle)
    if not prev:
        return None
    dt = total - prev[0]
    di = idle - prev[1]
    if dt <= 0:
        return None
    return max(0.0, min(100.0, 100.0 * (dt - di) / dt))


def _intel_rc6_paths():
    """Intel i915/xe 的 RC6 驻留计数 sysfs 路径（0 个 = 不是 Intel 或旧内核）。"""
    hits = []
    for pat in ("/sys/class/drm/card*/gt/gt*/rc6_residency_ms",
                "/sys/class/drm/card*/device/gt/gt*/rc6_residency_ms",
                "/sys/class/drm/card*/device/tile*/gt*/rc6_residency_ms"):
        for path in glob.glob(pat):
            if path not in hits:
                hits.append(path)
    return sorted(hits)


def _intel_gpu_percent(paths=None, now=None):
    """Intel 核显忙时占比（0~100），首拍或读不到返回 None。

    i915 没有 AMD 的 gpu_busy_percent，但每颗 GT 都暴露单调递增的
    rc6_residency_ms（GPU 进入 RC6 idle 的累计毫秒）。两次采样的墙钟间隔
    与 RC6 增量之差就是 GPU 醒着的时间占比；首拍无基准返回 None，由 2 秒
    后的 _sample 出第一个数。SysV/多 GT 取各 GT 平均。
    """
    paths = _intel_rc6_paths() if paths is None else list(paths)
    if not paths:
        return None
    now = time.monotonic() if now is None else float(now)
    vals = {}
    for path in paths:
        try:
            with open(path, encoding="utf-8") as fh:
                vals[path] = float(fh.read().strip())
        except (OSError, ValueError):
            continue
    if not vals:
        return None
    with _state["lock"]:
        prev = _state.get("intel_prev") or {}
        _state["intel_prev"] = {path: (val, now) for path, val in vals.items()}
    busies = []
    for path, val in vals.items():
        old = prev.get(path)
        if not old:
            continue
        old_val, old_t = old
        dt_ms = (now - old_t) * 1000.0
        drc6 = val - old_val
        if dt_ms <= 0 or drc6 < 0:
            # 计数器重置或同一时刻双采样：这一拍不算数，等下一拍。
            continue
        busy = 100.0 * (1.0 - drc6 / dt_ms)
        busies.append(max(0.0, min(100.0, busy)))
    if not busies:
        return None
    return sum(busies) / len(busies)


def _gpu_percent():
    """GPU 忙时占比；AMD 接口优先，其次 Intel RC6，都没有返回 None。"""
    best = None
    for path in glob.glob("/sys/class/drm/card*/device/gpu_busy_percent"):
        try:
            with open(path, encoding="utf-8") as fh:
                val = float(fh.read().strip())
        except (OSError, ValueError):
            continue
        best = val if best is None else max(best, val)
    if best is not None:
        return best
    return _intel_gpu_percent()


def _mem():
    info = {}
    try:
        with open("/proc/meminfo", encoding="utf-8") as fh:
            for line in fh:
                key, _, rest = line.partition(":")
                info[key] = float(rest.split()[0])        # kB
    except OSError:
        return None, None, None
    total = info.get("MemTotal")
    avail = info.get("MemAvailable")
    if not total or avail is None:
        return None, None, None
    used = max(0.0, total - avail)
    return used / total * 100.0, used / 1048576.0, total / 1048576.0


def _sample(ctx=None):
    cpu = _cpu_percent()
    gpu = _gpu_percent()
    mem, used_gb, total_gb = _mem()
    with _state["lock"]:
        _state["data"] = {"cpu": cpu, "gpu": gpu, "mem": mem,
                          "used_gb": used_gb, "total_gb": total_gb}
    p.push(_payload())


def _fmt(v):
    return "—" if v is None else "%d" % round(v)


def _payload():
    with _state["lock"]:
        d = dict(_state["data"])
    if not d:
        # 第一拍还没算完（CPU 要两次采样）。先给个骨架，别让磁贴空着。
        d = {"cpu": None, "gpu": None, "mem": None}
    cpu, gpu, mem = d.get("cpu"), d.get("gpu"), d.get("mem")
    used_gb, total_gb = d.get("used_gb"), d.get("total_gb")
    mem_label = "内存"
    if used_gb is not None and total_gb:
        mem_label = "内存 %.1f/%.0fG" % (used_gb, total_gb)

    def bar(v):
        return max(0.0, min(1.0, (v or 0.0) / 100.0))

    return {"canvas": [5, 15], "blocks": [
        {"type": "text", "text": "CPU", "pos": [0, 0, 5, 1], "style": "caption"},
        {"type": "value", "value": _fmt(cpu), "unit": "%",
         "pos": [0, 1, 5, 3], "style": "hero"},
        {"type": "bar", "value": bar(cpu), "pos": [0, 4, 5, 1]},

        {"type": "text", "text": "GPU", "pos": [0, 5, 5, 1], "style": "caption"},
        {"type": "value", "value": _fmt(gpu), "unit": "%" if gpu is not None else "",
         "pos": [0, 6, 5, 3], "style": "hero"},
        {"type": "bar", "value": bar(gpu), "pos": [0, 9, 5, 1]},

        {"type": "text", "text": mem_label, "pos": [0, 10, 5, 1], "style": "caption"},
        {"type": "value", "value": _fmt(mem), "unit": "%",
         "pos": [0, 11, 5, 3], "style": "hero"},
        {"type": "bar", "value": bar(mem), "pos": [0, 14, 5, 1]},
    ]}


@p.tile
def tile(ctx):
    if not _state["data"]:
        _sample()
    return _payload()


@p.on("ok")
def on_ok(ctx):
    _sample()
    return None


# 2 秒一拍：CPU 百分比本来就是区间量，拍得再密也只是噪声。
p.every(2, _sample)

p.run()
