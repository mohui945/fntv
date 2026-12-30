# -*- coding: utf-8 -*-
"""本地曲库匹配：音乐场景下只念歌名时，确认是歌才走点歌。"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app" / "server"))

import fnos_tv_music_lookup as lookup  # noqa: E402


def _write_index(path, tracks):
    path.write_text(json.dumps({
        "v": 1, "built": 0, "total": len(tracks), "tracks": tracks,
    }, ensure_ascii=False), encoding="utf-8")


def test_norm_strips_punctuation_and_case():
    assert lookup.norm("爱江山，更爱美人。") == "爱江山更爱美人"
    assert lookup.norm(" You And Me ") == "youandme"


def test_match_exact_song_title_with_punctuation(tmp_path):
    p = tmp_path / "voice_index.json"
    _write_index(p, [
        {"guid": "1", "title": "爱江山更爱美人", "artist_name": "李丽芬"},
        {"guid": "2", "title": "算你狠", "artist_name": "陈小春"},
    ])
    hit = lookup.match("爱江山，更爱美人。", str(p))
    assert hit["kind"] == "title"
    assert hit["query"] == "爱江山更爱美人"
    assert lookup.match("算你狠。", str(p))["query"] == "算你狠"


def test_match_artist_name(tmp_path):
    p = tmp_path / "voice_index.json"
    _write_index(p, [
        {"guid": "1", "title": "青花瓷", "artist_name": "周杰伦"},
    ])
    hit = lookup.match("周杰伦", str(p))
    assert hit["kind"] == "artist"
    assert hit["query"] == "周杰伦"


def test_non_song_chat_not_matched(tmp_path):
    p = tmp_path / "voice_index.json"
    _write_index(p, [
        {"guid": "1", "title": "你好吗", "artist_name": "某人"},
        {"guid": "2", "title": "爱江山更爱美人", "artist_name": "李丽芬"},
    ])
    # 只做整句相等，不做子串匹配：普通闲聊不能误当歌
    assert lookup.match("今天天气怎么样", str(p)) is None
    assert lookup.match("讲个笑话", str(p)) is None
    assert lookup.match("你好", str(p)) is None
    assert lookup.match("爱江山", str(p)) is None


def test_missing_or_bad_index_returns_none(tmp_path):
    assert lookup.match("算你狠", str(tmp_path / "missing.json")) is None
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert lookup.match("算你狠", str(bad)) is None


def test_index_refresh_after_file_change(tmp_path):
    p = tmp_path / "voice_index.json"
    _write_index(p, [{"guid": "1", "title": "旧歌", "artist_name": "甲"}])
    assert lookup.match("旧歌", str(p))["kind"] == "title"
    _write_index(p, [{"guid": "2", "title": "新歌", "artist_name": "乙"}])
    assert lookup.match("旧歌", str(p)) is None
    assert lookup.match("新歌", str(p))["kind"] == "title"