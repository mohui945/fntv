"""LRC 歌词解析与当前行计算。"""
from __future__ import annotations

import re

_TAG = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")
_META = re.compile(r"^\[(ti|ar|al|by|offset|length|re|ve):(.*)\]$", re.IGNORECASE)

# 同一句文本相邻两次出现的间隔不超过该值时，视为卡拉OK式密集时间戳（逐字时间轴
# 被压成逐行的坏数据），合并为一行；真正的副歌复唱一般间隔十几秒以上，不受影响。
_MERGE_GAP = 6.0


def _collapse_bursts(rows: list) -> list:
    """合并同一句文本在短时间内的密集重复，返回 [(秒, 文本)]。"""
    out = []
    last_kept: dict[str, float] = {}
    for t, text in rows:
        prev = last_kept.get(text)
        if prev is not None and t - prev <= _MERGE_GAP:
            continue
        out.append((t, text))
        last_kept[text] = t
    return out


def parse_lrc(content: str) -> list:
    """返回 [(秒, 文本)]，按时间升序；解析不了的元信息行会被丢弃。

    一行挂多个时间戳会展开成多行；同一句文本在 _MERGE_GAP 秒内的密集重复
    （卡拉OK式坏数据）会被合并，避免歌词列表同句连排、当前行反复跳动。
    """
    if not content:
        return []
    lines = []
    for raw in content.splitlines():
        raw = raw.strip()
        if not raw:
            continue
        m = _META.match(raw)
        if m:
            continue
        tags = list(_TAG.finditer(raw))
        if not tags:
            continue
        text = _TAG.sub("", raw).strip()
        if not text:
            continue
        for tag in tags:
            minute = int(tag.group(1))
            second = int(tag.group(2))
            frac = tag.group(3) or "0"
            frac_val = int(frac) / (10 ** len(frac)) if frac else 0.0
            lines.append((minute * 60 + second + frac_val, text))
    lines.sort(key=lambda x: x[0])
    return _collapse_bursts(lines)


def current_index(lines: list, position: float) -> int:
    """二分找当前行下标；早于第一行返回 -1。"""
    if not lines:
        return -1
    lo, hi = 0, len(lines) - 1
    ans = -1
    while lo <= hi:
        mid = (lo + hi) // 2
        if lines[mid][0] <= position + 0.2:
            ans = mid
            lo = mid + 1
        else:
            hi = mid - 1
    return ans
