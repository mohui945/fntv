"""语音点歌时的本地曲库快速匹配。

为什么需要这一层：
  音乐 TV 的曲库里已经有 7000 多首曲名索引（音乐应用落盘的
  ``voice_index.json``）。以前用户只说一个歌名（不带「播放/搜」）时，
  规则解析返回 none，句子被丢给 AI 二次识别；AI 看不到「现在正在放音乐」，
  于是把《算你狠》当成用户在跟它说话，回了一句闲聊，而不是让音乐 TV 搜歌。

  这里只做一件事：拿用户原话去本地索引里找「完全同名的曲名 / 歌手」。
  命中说明这句话确实是一首歌，启动器就能直接走音乐 TV 的搜索落地；
  没命中（「今天天气怎么样」「讲个笑话」）仍交给 AI，不会把闲聊误当歌名。

零依赖、纯标准库；索引不存在或损坏时返回 None，不影响语音其他路径。
"""
from __future__ import annotations

import json
import os
import threading
import unicodedata

INDEX_VERSION = 1

_CACHE = {
    "path": "",
    "mtime": 0.0,
    "size": 0,
    "titles": {},       # 归一化歌名 -> 索引里的原始歌名
    "artists": {},      # 归一化歌手 -> 索引里的原始歌手
    "rows": 0,
}
_LOCK = threading.Lock()


def norm(text) -> str:
    """全角/大小写/标点/空白归一：和音乐 TV 的 TrackIndex 保持同一规则。"""
    s = unicodedata.normalize("NFKC", str(text or "")).lower()
    out = []
    for ch in s:
        if ch.isspace() or unicodedata.category(ch).startswith("P") or ch in "·—_-+&":
            continue
        out.append(ch)
    return "".join(out)


def default_index_path() -> str:
    """音乐 TV 的曲名索引落盘位置（与 core/config.py 的 config_dir 一致）。"""
    base = os.environ.get("FN_MUSIC_TV_HOME")
    if not base:
        base = os.path.join(os.path.expanduser("~"), ".config", "fn-music-tv")
    return os.path.join(base, "voice_index.json")


def _load(path: str):
    """按路径+修改时间+大小缓存，索引刷新后下一次语音就能用上新曲库。"""
    try:
        st = os.stat(path)
    except OSError:
        return {}, {}, 0
    with _LOCK:
        if (_CACHE["path"] == path and _CACHE["mtime"] == st.st_mtime
                and _CACHE["size"] == st.st_size):
            return _CACHE["titles"], _CACHE["artists"], _CACHE["rows"]
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return {}, {}, 0
        if not isinstance(data, dict) or data.get("v") != INDEX_VERSION:
            return {}, {}, 0
        titles, artists = {}, {}
        rows = 0
        for row in data.get("tracks") or []:
            if not isinstance(row, dict):
                continue
            title = str(row.get("title") or "").strip()
            artist = str(row.get("artist_name") or "").strip()
            if title:
                nt = norm(title)
                if nt and nt not in titles:
                    titles[nt] = title
                rows += 1
            if artist:
                na = norm(artist)
                if na and na not in artists:
                    artists[na] = artist
        _CACHE.update({"path": path, "mtime": st.st_mtime,
                       "size": st.st_size, "titles": titles,
                       "artists": artists, "rows": rows})
        return titles, artists, rows


def match(text, path: str | None = None):
    """整句是否正好是本地曲库里的歌名或歌手名。

    命中返回 {"query": 规范化后的歌名/歌手, "kind": "title"|"artist",
              "title": 歌曲原始名, "artist": 歌手};
    不命中返回 None。只做整串相等，不做子串匹配：否则「你好」可能撞上
    某首带「你好」的歌，把普通对话误当点歌。
    """
    q = norm(text)
    if len(q) < 2:
        return None
    path = path or default_index_path()
    titles, artists, _rows = _load(path)
    if not titles and not artists:
        return None
    if q in titles:
        title = titles[q]
        return {"query": title, "kind": "title", "title": title, "artist": ""}
    if q in artists:
        artist = artists[q]
        return {"query": artist, "kind": "artist", "title": "", "artist": artist}
    return None