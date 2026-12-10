"""语音文本路由：复合指令拆分 / 播放动词升级。

用户反馈「帮我打开音乐，播放我收藏的歌曲」只开了收藏页不唱：整句被当一个
指令，后半句的播放动词被页面词吃掉。这里锁住那两件事。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app" / "server"))

import voice_route  # noqa: E402


def test_split_two_clauses():
    assert voice_route.split_clauses("帮我打开音乐，播放我收藏的歌曲") == [
        "帮我打开音乐", "播放我收藏的歌曲"]


def test_split_keeps_single():
    assert voice_route.split_clauses("打开音乐") == ["打开音乐"]
    assert voice_route.split_clauses("") == []


def test_split_too_many_gives_back_whole():
    text = "打开音乐，放收藏，开直播，回桌面"
    assert voice_route.split_clauses(text) == [text]


def test_split_on_lianci():
    assert voice_route.split_clauses("打开音乐然后播放收藏") == ["打开音乐", "播放收藏"]


def test_wants_play():
    assert voice_route.wants_play("播放我收藏的歌曲")
    assert voice_route.wants_play("放点歌听听")
    assert not voice_route.wants_play("打开我的收藏")


def test_upgrade_only_for_page():
    assert voice_route.upgrade_op("page:favorites", "播放收藏") == "page:favorites:play"
    assert voice_route.upgrade_op("page:favorites", "打开收藏") == "page:favorites"
    assert voice_route.upgrade_op("search", "播放收藏") == "search"
    assert voice_route.upgrade_op("page:favorites:play", "播放") == "page:favorites:play"


def test_split_page_op():
    assert voice_route.split_page_op("page:favorites:play") == ("favorites", True)
    assert voice_route.split_page_op("page:daily") == ("daily", False)
    assert voice_route.split_page_op("search") == ("", False)


def test_episode_number_arabic():
    assert voice_route.episode_number("播放亮剑第10集") == 10
    assert voice_route.episode_number("亮剑 第 3 集") == 3


def test_episode_number_chinese():
    assert voice_route.episode_number("播放亮剑第十集") == 10
    assert voice_route.episode_number("播第六集") == 6
    assert voice_route.episode_number("第二十集") == 20
    assert voice_route.episode_number("第三十一集") == 31


def test_episode_number_none():
    assert voice_route.episode_number("播放电视剧亮剑") == 0
    assert voice_route.episode_number("收藏") == 0


def test_strip_episode():
    assert voice_route.strip_episode("亮剑第10集") == "亮剑"
    assert voice_route.strip_episode("亮剑第十集") == "亮剑"
    assert voice_route.strip_episode("第10集") == ""


def test_season_number():
    assert voice_route.season_number("播放亮剑第二季第十集") == 2
    assert voice_route.season_number("亮剑 第 3 季") == 3
    assert voice_route.season_number("第一部") == 0
    assert voice_route.season_number("播放亮剑第十集") == 0


def test_strip_season():
    assert voice_route.strip_season("亮剑第二季第10集") == "亮剑第10集"
    assert voice_route.strip_season("第二季") == ""


def test_season_and_episode_together():
    text = "播放亮剑第二季第十集"
    assert voice_route.season_number(text) == 2
    assert voice_route.episode_number(text) == 10
    q = voice_route.strip_episode(voice_route.strip_season(text))
    # 意图里的查询词本来就没有「播放」这类动词，这里只要保证季/集不在词里
    assert "季" not in q and "第十集" not in q and "亮剑" in q
