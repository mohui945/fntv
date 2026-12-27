"""语音指令解析：频道别名、影视/音乐分流、暂停/继续。"""
import fnos_tv_voice_intent as vi


CHANNELS = [
    {"name": "CCTV1综合"},
    {"name": "CCTV2财经"},
    {"name": "CCTV5体育"},
    {"name": "CCTV5+体育赛事"},
    {"name": "CCTV11戏曲"},
    {"name": "CCTV13新闻"},
    {"name": "湖南卫视"},
    {"name": "东方卫视"},
]


def test_live_channel_commands():
    for text, want in (
        ("播放中央一台", "CCTV1综合"),
        ("播放中央五台", "CCTV5体育"),
        ("播放中央十一台", "CCTV11戏曲"),
        ("播放CCTV13", "CCTV13新闻"),
        ("打开湖南卫视", "湖南卫视"),
        ("播放 CCTV5+", "CCTV5+体育赛事"),
    ):
        intent = vi.parse_command(text)
        assert intent["action"] == "live", (text, intent)
        idx, name = vi.resolve_channel(CHANNELS, intent["query"])
        assert name == want, (text, intent, name)


def test_cctv_prefix_does_not_match_longer_number():
    # CCTV1 不能匹配到 CCTV11
    idx, name = vi.resolve_channel(CHANNELS, "中央一台")
    assert name == "CCTV1综合"
    idx, name = vi.resolve_channel(CHANNELS, "CCTV1")
    assert name == "CCTV1综合"


def test_video_and_music_split():
    assert vi.parse_command("播放某个视频")["action"] == "video"
    assert vi.parse_command("播放流浪地球")["action"] == "video"
    assert vi.parse_command("播放某个音乐")["action"] == "music"
    assert vi.parse_command("播放周杰伦的歌") == {
        "action": "music", "query": "周杰伦", "raw": "播放周杰伦的歌"}
    assert vi.parse_command("打开飞牛音乐TV")["action"] == "music"
    assert vi.parse_command("打开飞牛TV")["action"] == "video"


def test_pause_resume_and_unknown():
    assert vi.parse_command("暂停播放")["action"] == "pause"
    assert vi.parse_command("继续播放")["action"] == "resume"
    assert vi.parse_command("今天天气怎么样")["action"] == "none"
    assert vi.parse_command("播放")["action"] == "resume"


def test_music_ranking_title_beats_artist_and_album():
    from types import SimpleNamespace
    from music_voice import _score
    title = SimpleNamespace(title="稻香", artist_name="周杰伦", album_name="魔杰座")
    artist = SimpleNamespace(title="菊花台", artist_name="周杰伦", album_name="满城尽带黄金甲")
    album = SimpleNamespace(title="夜曲", artist_name="周杰伦", album_name="十一月的萧邦")
    assert _score(title, "稻香") > _score(artist, "稻香")
    assert _score(artist, "周杰伦") > _score(album, "杰伦")


def test_generic_video_and_music_do_not_search_placeholder_words():
    assert vi.parse_command("播放某个视频")["query"] == ""
    assert vi.parse_command("播放某个音乐")["query"] == ""


def test_extra_commands():
    """音量/跳转/导航/集切换/字幕/倍速/时间：这些是遥控器最常用的几句。"""
    cases = [
        ("声音大点", "volume", "up"),
        ("小点声", "volume", "down"),
        ("太吵了", "volume", "down"),
        ("静音", "volume", "mute"),
        ("取消静音", "volume", "unmute"),
        ("音量调到三十", "volume", "30"),
        ("音量调到100", "volume", "100"),
        ("快进三十秒", "seek", "+30"),
        ("快退一分钟", "seek", "-60"),
        ("快进", "seek", "+30"),
        ("快进一点", "seek", "+10"),
        ("快进1分30秒", "seek", "+90"),
        ("跳到第十分钟", "seek", "600"),
        ("上一集", "prev", ""),
        ("下一集", "next", ""),
        ("返回", "key", "back"),
        ("确定", "key", "ok"),
        ("往右", "key", "right"),
        ("回桌面", "home", ""),
        ("退出", "exit", ""),
        ("开字幕", "subtitle", "on"),
        ("关字幕", "subtitle", "off"),
        ("字幕", "subtitle", "toggle"),
        ("1.5倍速", "speed", "1.5"),
        ("两倍速", "speed", "2"),
        ("正常速度", "speed", "normal"),
        ("现在几点", "time", ""),
    ]
    for text, action, query in cases:
        intent = vi.parse_command(text)
        assert intent["action"] == action, (text, intent)
        assert intent["query"] == query, (text, intent)


def test_unknown_stays_unknown():
    for text in ("今天天气怎么样", "随便说点什么", "帮我订个机票"):
        assert vi.parse_command(text)["action"] == "none", text


# ── 上下文默认：手上开着哪个应用，就往哪个里搜 ──────────────────────
# 用户原话：「我已经启动某一个软件了比如音乐，那么只要没明确表示我要搜的
# 是电视剧电影切换其他应用等，那么就是要搜音乐。其他应用已经打开的状态
# 下也是同理。」

def test_play_without_context_defaults_to_video():
    assert vi.parse_command("播放 后来")["action"] == "video"


def test_play_in_music_context_stays_music():
    got = vi.parse_command("播放 后来", context="music")
    assert got["action"] == "music" and got["query"] == "后来"


def test_play_in_video_context_stays_video():
    assert vi.parse_command("播放 庆余年", context="video")["action"] == "video"


def test_explicit_music_word_beats_video_context():
    """在影视TV 里说「播放音乐 后来」，仍然按音乐走（明确说了品类）。"""
    assert vi.parse_command("播放歌曲 后来", context="video")["action"] == "music"


def test_explicit_video_word_beats_music_context():
    assert vi.parse_command("播放电视剧 庆余年", context="music")["action"] == "video"


def test_context_does_not_override_explicit_actions():
    """「音量五十」「暂停」这类明确动作不受上下文影响。"""
    assert vi.parse_command("音量调到50", context="music")["action"] == "volume"
    assert vi.parse_command("暂停", context="video")["action"] == "pause"


def test_unknown_context_falls_back_to_video():
    assert vi.parse_command("播放 后来", context="gallery")["action"] == "video"


# ── 应用名指令：ASR 常带句号，且不能被当前应用上下文吃掉 ─────────────
APP_NAMES = ["影视TV", "直播", "相册", "音乐TV", "红果短剧 TV", "设置"]


def test_app_command_normalizes_punctuation_and_verbs():
    assert vi.match_app_command("打开相册。", APP_NAMES) == "相册"
    assert vi.match_app_command("帮我打开相册。", APP_NAMES) == "相册"
    assert vi.match_app_command("相册", APP_NAMES) == "相册"
    assert vi.match_app_command("打开红果短剧", APP_NAMES) == "红果短剧 TV"
    assert vi.match_app_command("关闭相册。", APP_NAMES) == ""
    assert vi.match_app_command("播放相册", APP_NAMES) == ""
    assert vi.match_app_command("打开音乐", APP_NAMES) == ""


def test_launcher_routes_open_album_to_app_in_music_context(tvmod):
    from types import SimpleNamespace

    mixin = tvmod.VoiceControlMixin
    obj = SimpleNamespace(
        catalog=[{"name": n, "type": "web"} for n in APP_NAMES],
        _native_cmd="/usr/local/bin/fnos-tv-voice-music.py --query x",
    )
    for name in ("_voice_app_names", "_voice_exact_app", "_voice_match_app",
                 "_voice_decl_of", "_voice_context"):
        setattr(obj, name, getattr(mixin, name).__get__(obj))
    old_reg, old_lookup = tvmod.voice_registry, tvmod.music_lookup
    tvmod.voice_registry = None
    tvmod.music_lookup = None
    try:
        assert mixin._voice_context(obj) == "music"
        for text, query in (
            ("打开相册。", "相册"),
            ("打开相册", "相册"),
            ("帮我打开相册。", "相册"),
            ("相册", "相册"),
            ("打开红果短剧", "红果短剧 TV"),
        ):
            got = mixin._voice_intent_for(obj, text)
            assert got.get("action") == "open_app", (text, got)
            assert got.get("query") == query, (text, got)
        # 没带打开动词的「播放相册」仍按音乐搜索，不误开相册
        got = mixin._voice_intent_for(obj, "播放相册")
        assert got.get("action") == "music" and got.get("query") == "相册", got
    finally:
        tvmod.voice_registry, tvmod.music_lookup = old_reg, old_lookup
