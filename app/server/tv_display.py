"""显示模式：解析 xrandr、挑档位、算出该怎么切。

启动器（TV 会话，跑在桌面用户下）和面板（root 的 web 进程）共用这一份：
面板要「列出可选档位 + 保存」，启动器要「按配置切模式」，两边对「哪档合适」
必须是同一套规则，所以纯标准库、不带 Qt、不碰环境。

规则（用户 2026-12-09 定，替代原来写死 1080p60 的做法）：
  1. 只在 16:9 里选，画面不变形；
  2. 刷新率 ≥50Hz 的里取面积最大 —— 4K60 屏自动 4K60，4K30 屏自动退回
     1080p60，1080p 屏就是 1080p60；
  3. 一个 ≥50Hz 的 16:9 都没有，才退到 16:9 里刷新最高的（保比例，宁可低刷）；
  4. 连 16:9 都没有（4:3 老屏），用显示器自己的 preferred；
  5. 选不出来就返回 None，调用方保持现状。
"""
from __future__ import annotations

import json
import re

DISPLAY_MIN_HZ = 50.0
DISPLAY_TARGET_HZ = 60.0
PLAYBACK_MODE = "1920x1080"
PLAYBACK_RATE = 60.0

# 面板「显示」卡片写这里（0644，桌面用户读得到；和 tv_apps.json 的镜像同目录）
# 路径单源在 fntv_contracts/state.py（架构第 3 项：状态只有一个权威副本）
try:
    from fntv_contracts import state as _state
    DISPLAY_CONF = _state.DISPLAY.canonical
except ImportError:                       # 没部署契约包时退回原路径
    DISPLAY_CONF = "/usr/local/share/fnos-tv/display.json"

_MODE_RE = re.compile(r"^(\d+)x(\d+)$")
_RATE_RE = re.compile(r"^(\d+(?:\.\d+)?)([*+]{0,2})$")


def mode_area(res):
    try:
        w, h = str(res).split("x")[0:2]
        return int(w) * int(h)
    except (ValueError, AttributeError):
        return 0


def is_wide_16_9(res):
    try:
        w, h = str(res).split("x")[0:2]
        return abs(int(w) / int(h) - 16 / 9) < 0.02
    except (ValueError, ZeroDivisionError, AttributeError):
        return False


def parse_xrandr_modes(text):
    """`xrandr`（不带参数）的输出 -> 每个输出一份带刷新率的模式表。

    为什么要 `xrandr` 而不是 `xrandr --current`：后者的模式行只有名字
    （"1920x1080"），根本不知道 4K 那一档只有 30Hz。刷新率只在普通输出的
    模式行里，`*` 是当前、`+` 是 preferred：
        1920x1080     60.00*+  50.00    59.94    30.00

    返回：
        {output: {"connected": bool,
                  "current": (res, hz) | None,
                  "preferred": res | None,
                  "modes": [(res, [(hz, is_current, is_preferred), ...]), ...]}}
    """
    outs = {}
    cur = None
    for raw in (text or "").splitlines():
        if not raw.strip():
            continue
        if raw[0] not in (" ", "\t"):
            parts = raw.split()
            if not parts:
                continue
            info = {"connected": "connected" in parts[1:],
                    "current": None, "preferred": None, "modes": []}
            for p in parts[1:]:
                # 连接行里的当前模式带偏移：1920x1080+0+0
                if "x" in p and "+" in p:
                    res = p.split("+")[0]
                    if _MODE_RE.match(res):
                        info["current"] = (res, None)
                    break
            outs[parts[0]] = info
            cur = info
            continue
        if cur is None:
            continue
        parts = raw.split()
        res = parts[0].lstrip("*+")
        if not _MODE_RE.match(res):
            continue
        rates = []
        for tok in parts[1:]:
            m = _RATE_RE.match(tok)
            if m:
                rates.append((float(m.group(1)), "*" in m.group(2), "+" in m.group(2)))
            elif tok.strip("*+") == "" and rates:
                # `60.00 +  60.00`：同一分辨率有多档 60 时，标记会单独成一个
                # token，落回上一档（4K 屏的 preferred 就是这么标的）
                hz, is_cur, is_pref = rates[-1]
                rates[-1] = (hz, is_cur or "*" in tok, is_pref or "+" in tok)
        if not rates:
            continue
        cur["modes"].append((res, rates))
        for hz, is_cur, is_pref in rates:
            if is_cur:
                cur["current"] = (res, hz)
            if is_pref and not cur["preferred"]:
                cur["preferred"] = res
    return outs


def find_output(outs):
    """挑第一个接了显示器的输出，返回 (name, info)；没有就 (None, None)。"""
    for name, info in (outs or {}).items():
        if info.get("connected"):
            return name, info
    return None, None


def pick_rate(rates, min_hz=0.0):
    """某个分辨率的刷新率里挑一个：≥min_hz 中取最接近 60 的，没有就取最高。"""
    cands = [r[0] for r in rates if r[0] >= min_hz]
    if cands:
        return max(cands, key=lambda hz: (round(-abs(hz - DISPLAY_TARGET_HZ), 3), hz))
    return max(r[0] for r in rates)


def pick_max(modes):
    """面积最大 + 该分辨率最高刷新（手动选「最大」/旧 FNOS_TV_DESKTOP_4K=1 用）。"""
    best = None
    for res, rates in modes:
        entry = (mode_area(res), max(r[0] for r in rates), res)
        if best is None or entry > best:
            best = entry
    if not best:
        return None, None
    return best[2], best[1]


def pick_display_mode(modes, preferred=None, min_hz=DISPLAY_MIN_HZ):
    """自动选目标档位，返回 (res, hz)；选不出来时 (None, None)。规则见模块头。"""
    fast = []
    any_wide = []
    for res, rates in modes:
        if not is_wide_16_9(res):
            continue
        any_wide.append((mode_area(res), pick_rate(rates, min_hz), res))
        if max(r[0] for r in rates) >= min_hz:
            fast.append((mode_area(res), pick_rate(rates, min_hz), res))
    if fast:
        area, hz, res = max(fast, key=lambda e: (e[0], e[1]))
        return res, hz
    if any_wide:
        area, hz, res = max(any_wide, key=lambda e: (e[1], e[0]))
        return res, hz
    if preferred:
        for res, rates in modes:
            if res == preferred:
                return res, pick_rate(rates, 0.0)
    return None, None


def parse_display_target(want, info):
    """把面板/环境变量里的值（"1920x1080@60"、"4k"、"1080p"）落到实际档位。"""
    s = str(want or "").strip().lower()
    hz = None
    if "@" in s:
        s, _, hz_s = s.partition("@")
        try:
            hz = float(hz_s)
        except ValueError:
            hz = None
    alias = {"1080p": "1920x1080", "4k": "3840x2160", "2160p": "3840x2160",
             "1440p": "2560x1440", "720p": "1280x720"}
    res_want = alias.get(s, s)
    for res, rates in info.get("modes") or []:
        if res != res_want:
            continue
        if hz and any(abs(r[0] - hz) < 0.6 for r in rates):
            return res, hz
        return res, pick_rate(rates, DISPLAY_MIN_HZ)
    return None, None


def read_conf(path=None):
    """读面板保存的显示设置；文件不在/坏了都当没设过。"""
    try:
        with open(path or DISPLAY_CONF, encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {}


def desired_mode(conf=None, env=None):
    """看的目标："auto"（默认）/ "max" / "WxH@hz" / "WxH" / "off"。

    优先级：面板保存的 display.json > FNOS_TV_DISPLAY_MODE > FNOS_TV_DESKTOP_4K=1（=max）。
    """
    env = env if env is not None else {}
    conf = conf if conf is not None else {}
    val = str(conf.get("mode") or "").strip()
    if not val:
        val = str(env.get("FNOS_TV_DISPLAY_MODE") or "").strip()
    if not val and env.get("FNOS_TV_DESKTOP_4K") == "1":
        val = "max"
    return val or "auto"


def decide(outs, want="auto"):
    """算出「该不该切、切到哪」。纯函数，不执行任何命令。

    返回 {"output","res","hz","why","switch","current","preferred"}；
    选不出档位时 res 为 None（调用方保持现状）。
    """
    name, info = find_output(outs)
    if not info or not info.get("modes"):
        return {"output": name, "res": None, "hz": None, "why": "没有可用模式",
                "switch": False, "current": (None, None), "preferred": None}
    cur = info.get("current") or (None, None)
    want = str(want or "auto").strip()
    why = ""
    if want.lower() in ("auto", "max"):
        if want.lower() == "max":
            res, hz = pick_max(info["modes"])
            why = "最大分辨率"
        else:
            res, hz = pick_display_mode(info["modes"], info.get("preferred"))
            why = "自动：16:9 且 ≥50Hz 里挑最大"
            big = max(info["modes"], key=lambda m: mode_area(m[0]))
            big_hz = max(r[0] for r in big[1])
            if res and mode_area(big[0]) > mode_area(res) and big_hz < DISPLAY_MIN_HZ:
                why += "，排除 %s@%g（刷新 <50Hz）" % (big[0], big_hz)
    else:
        res, hz = parse_display_target(want, info)
        why = "指定档位"
    switch = bool(res) and not (
        cur[0] == res and (hz is None or (cur[1] and abs(cur[1] - hz) < 0.6)))
    return {"output": name, "res": res, "hz": hz, "why": why,
            "switch": switch, "current": cur, "preferred": info.get("preferred")}


def playback_fallback(outs, mode=PLAYBACK_MODE, min_hz=DISPLAY_MIN_HZ):
    """进应用前要不要降档：当前刷新 <50Hz 才返回 (res, hz)，否则 None。

    4K60 的机器不该为了播视频先黑一下切 1080p —— 桌面和应用同一模式更稳。
    """
    name, info = find_output(outs)
    if not info:
        return None
    cur = info.get("current") or (None, None)
    if cur[1] and cur[1] >= min_hz:
        return None
    for res, rates in info.get("modes") or []:
        if res == mode:
            hz = pick_rate(rates, min_hz)
            if cur[0] == res and cur[1] and abs(cur[1] - hz) < 0.6:
                return None
            return res, hz
    return None
