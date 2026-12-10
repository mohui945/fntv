"""语音指令的文本路由小工具（纯函数，便于单测）。

两件事：
1. 一句话里塞了两件事（「打开音乐，播放我收藏的歌曲」）要拆开、按顺序执行。
   老实现把整句丢给声明匹配，命中最长词就只做那一件——用户看到的就是
   「执行对了一半」。
2. 「播放/放/听」这类动词决定了同样一个收藏页是「打开看你按」还是
   「打开并直接放」。声明只认页面词，得靠动词把动作补全。
"""
from __future__ import annotations

import re

# 断句：中文逗号/分号/句号，以及「然后/接着/之后/并且/顺便/再」
_SPLIT_RE = re.compile(r"[，,；;。]|然后|接着|之后|并且|顺便|再帮我|再帮")

# 播放类动词：出现这些词才算「要放东西」，只有「打开/看看」不放
_PLAY_RE = re.compile(
    r"播放|放一?下?|放首|放点|来一首|来点|听着|听一?下?|开播|开始放|接着放")

MAX_CLAUSES = 3


def split_clauses(text, max_n=MAX_CLAUSES):
    """把一句话拆成若干可独立执行的子句；拆不了就原样返回一句。"""
    raw = " ".join(str(text or "").split())
    if not raw:
        return []
    parts = [p.strip(" ，,、") for p in _SPLIT_RE.split(raw)]
    parts = [p for p in parts if p]
    if len(parts) <= 1:
        return [raw]
    if len(parts) > max_n:                       # 说得太碎：不硬拆，交回整句
        return [raw]
    return parts


def wants_play(text):
    """这句话是不是要「放」东西，而不只是「打开/看」。"""
    return bool(_PLAY_RE.search(str(text or "")))


def upgrade_op(op, text):
    """把 page:favorites 升成 page:favorites:play（只有要放东西时才升）。"""
    op = str(op or "")
    if not op.startswith("page:"):
        return op
    if ":play" in op:
        return op
    if not wants_play(text):
        return op
    return op + ":play"


def split_page_op(op):
    """page:favorites:play -> ("favorites", True)。"""
    op = str(op or "")
    if not op.startswith("page:"):
        return "", False
    rest = op[5:]
    play = rest.endswith(":play")
    if play:
        rest = rest[:-5]
    return rest, play

# ---------------------------------------------------------------- 集数
_EP_RE = re.compile(r"第\s*([0-9]+|[零〇一二三四五六七八九十百]+)\s*[集话話]")

_CN_DIGIT = {"零": 0, "〇": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
             "六": 6, "七": 7, "八": 8, "九": 9}


def _cn2int(s):
    """中文数字转整数，够用就行：一 ~ 九十九（「一百」也只到百位）。"""
    if not s:
        return 0
    if s.isdigit():
        return int(s)
    if "百" in s:
        head, _, tail = s.partition("百")
        h = _CN_DIGIT.get(head, 1) if head else 1
        t = _cn2int(tail) if tail else 0
        return h * 100 + t
    if "十" in s:
        head, _, tail = s.partition("十")
        h = _CN_DIGIT.get(head, 1) if head else 1
        return h * 10 + (_CN_DIGIT.get(tail, 0) if tail else 0)
    return _CN_DIGIT.get(s, 0)


def episode_number(text):
    """「播放亮剑第十集」→ 10；说了「第几集」以外的东西一律返回 0。"""
    found = _EP_RE.search(str(text or ""))
    if not found:
        return 0
    return _cn2int(found.group(1))


def strip_episode(text):
    """把「第 N 集」从搜索词里摘掉：搜「亮剑第 10 集」是搜不到东西的。"""
    return _EP_RE.sub("", str(text or "")).strip(" ，,、。？?")

# ---------------------------------------------------------------- 季
_SEASON_RE = re.compile(r"第\s*([0-9]+|[零〇一二三四五六七八九十]+)\s*季|season\s*([0-9]+)",
                        re.I)


def season_number(text):
    """「亮剑第二季」→ 2；没说季就返回 0。"""
    found = _SEASON_RE.search(str(text or ""))
    if not found:
        return 0
    return _cn2int(found.group(1) or found.group(2) or "")


def strip_season(text):
    """摘掉「第 N 季」，同上：季数不能混进搜索词。"""
    return _SEASON_RE.sub("", str(text or "")).strip(" ，,、。？?")
