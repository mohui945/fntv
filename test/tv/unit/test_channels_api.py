"""直播源 M3U 解析（app/www/tv/server.py）：分类映射、logo、重复 id。"""
import importlib.util
import sys
from pathlib import Path

import pytest

SERVER = Path(__file__).resolve().parents[3] / "app" / "www" / "tv" / "server.py"


@pytest.fixture(scope="module")
def mod():
    spec = importlib.util.spec_from_file_location("tv_server", SERVER)
    m = importlib.util.module_from_spec(spec)
    sys.modules["tv_server"] = m
    spec.loader.exec_module(m)
    return m


SAMPLE = """#EXTM3U
#EXTINF:-1 tvg-id="CCTV6电影" tvg-name="CCTV6电影" tvg-logo="http://127.0.0.1:1905/logo.png" group-title="央视频",CCTV6电影
http://127.0.0.1:1905/relay/ysp-cctv6.m3u8
#EXTINF:-1 tvg-id="CCTV16奥林匹克" group-title="央视频",CCTV16奥林匹克
http://127.0.0.1:1905/relay/ysp-cctv16.m3u8
#EXTINF:-1 tvg-id="CCTV16奥林匹克" group-title="央视频",CCTV16奥林匹克
http://127.0.0.1:1905/relay/ysp-cctv164k.m3u8
#EXTINF:-1 group-title="地方台",某个地方台
http://example.com/a.m3u8
#EXTINF:-1 tvg-id="CCTV14少儿" group-title="央视频",CCTV14少儿
http://127.0.0.1:1905/relay/ysp-cctv14.m3u8
"""


@pytest.mark.parametrize("name,expected", [
    ("CCTV6电影", "movie"),
    ("CCTV5体育", "sports"),
    ("CCTV14少儿", "kids"),
    ("CCTV15音乐", "music"),
    ("CCTV13新闻", "news"),
    ("CCTV9纪录", "other"),
])
def test_classify(mod, name, expected):
    assert mod.classify(name, "央视频") == expected


def test_group_title_used_when_it_is_a_known_category(mod):
    assert mod.classify("某某台", "sports") == "sports"


def test_parse_m3u_fields(mod):
    channels = mod.parse_m3u(SAMPLE)
    assert len(channels) == 5
    first = channels[0]
    assert first["name"] == "CCTV6电影"
    assert first["category"] == "movie"
    assert first["url"] == "http://127.0.0.1:1905/relay/ysp-cctv6.m3u8"
    assert first["logo"] == "http://127.0.0.1:1905/logo.png"


def test_parse_m3u_dedupes_ids(mod):
    channels = mod.parse_m3u(SAMPLE)
    ids = [c["id"] for c in channels]
    assert len(ids) == len(set(ids))
    # 缺 tvg-id 的频道也要有可用的 id，不能抛 NameError
    assert all(c["id"] for c in channels)
