"""「播放音乐」这类只说品类的话要进随机漫游，不是只打开应用。

2026-12-10 laomi 真机：说「播放音乐」，日志是
`{'app': '音乐tv', 'op': 'open', 'query': ''}` —— 应用被打开后停在那儿，
用户得自己拿遥控器去点首页那张「随机漫游」绿卡。根因是 match() 里
「命中关键词但没剩下查询词」一律退化成 open。
"""
import fnos_tv_voice_registry as reg


CATALOG = [{
    "name": "音乐tv",
    "voice": {
        "kinds": ["music"],
        "keywords": ["歌曲", "歌", "音乐", "歌手", "专辑", "听歌", "单曲"],
        "roam": {"words": ["随机漫游", "随机播放", "漫游", "随便放", "放首歌"]},
        "search": {"run": "/usr/local/bin/fnos-tv-voice-music.py"},
    },
}]


def test_bare_music_goes_roam():
    """没给歌名、只说品类 → roam，而不是 open。"""
    it = reg.match("播放音乐", CATALOG)
    assert it["op"] == "roam", it
    assert it["query"] == "", it


def test_roam_card_name_is_a_word():
    """用户照着应用里的卡片名念「随机漫游」。"""
    it = reg.match("随机漫游", CATALOG)
    assert it["op"] == "roam", it


def test_specific_name_still_searches():
    """带具体歌名的不能被吞成 roam。"""
    it = reg.match("红果搜赵传", [{
        "name": "红果",
        "voice": {"keywords": ["红果"],
                  "search": {"run": "/usr/local/bin/x"}},
    }])
    assert it["op"] == "search", it
    assert it["query"] == "赵传", it


def test_no_roam_decl_keeps_open():
    """没声明 roam 的应用别被硬塞一个不存在的动作。"""
    it = reg.match("天气", [{"name": "天气", "voice": {"keywords": ["天气"]}}])
    assert it["op"] == "open", it
