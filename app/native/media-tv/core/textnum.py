"""中文数字：搜索词里要拼「第二季」，阿拉伯数字搜不到。"""
from __future__ import annotations

_CN = "零一二三四五六七八九"


def cn_num(n: int) -> str:
    """1 -> 一，10 -> 十，21 -> 二十一（这套库的标题只用到 1~99）。"""
    n = int(n or 0)
    if n <= 0:
        return ""
    if n < 10:
        return _CN[n]
    if n < 20:
        return "十" + (_CN[n % 10] if n % 10 else "")
    if n < 100:
        return _CN[n // 10] + "十" + (_CN[n % 10] if n % 10 else "")
    return str(n)
