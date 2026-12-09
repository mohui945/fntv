"""唤醒词：匹配规则、前缀剥离、配置校验。

真实麦克风不出现在这里——拾音与 AEC 要上真机验；单测只钉住「听到什么算
命中」「唤醒后那句指令怎么剪」这两条容易回退的逻辑。
"""
import json

import panel
import voice_input as vi
import wake_word as ww


def test_phrase_hit_exact_and_spaced():
    assert ww.phrase_hit("你好飞牛", "你好飞牛")
    assert ww.phrase_hit("你好 飞牛 打开音乐", "你好飞牛")
    assert ww.phrase_hit("嗯，你好飞牛。", "你好飞牛")


def test_phrase_hit_requires_full_four_chars():
    """4 字唤醒词不容错：只听到「你好 飞」不能算喊了。"""
    assert not ww.phrase_hit("你好 飞", "你好飞牛")
    assert not ww.phrase_hit("你好", "你好飞牛")
    # 更长的唤醒词才允许错一个字
    assert ww.phrase_hit("你好小飞侠", "你好小飞侠")
    assert ww.phrase_hit("你好小飞霞", "你好小飞侠")


def test_phrase_hit_ignores_unrelated_speech():
    assert not ww.phrase_hit("打开中央一台", "你好飞牛")
    assert not ww.phrase_hit("", "你好飞牛")


def test_grammar_words_include_split_and_chars():
    words = ww.grammar_words("你好飞牛")
    assert "你好飞牛" in words and "你好" in words and "飞" in words
    assert "[unk]" in words


def test_strip_wake_word_from_command_text():
    cfg = dict(vi.DEFAULTS, wake_word="你好飞牛")
    assert vi.strip_wake_word("你好飞牛 打开音乐", cfg) == "打开音乐"
    assert vi.strip_wake_word("你好打开音乐", cfg) == "打开音乐"
    # 不在开头的不动：避免把指令里的字吃掉
    assert vi.strip_wake_word("播放你好飞牛这首歌", cfg) == "播放你好飞牛这首歌"


def test_voice_defaults_cover_wake_keys():
    """面板与录音进程共用同一份 voice.json，键集必须对齐。"""
    for key in ("wake_enabled", "wake_word", "wake_reply", "aec"):
        assert key in vi.DEFAULTS
        assert key in panel.VOICE_DEFAULTS


def test_voice_patch_accepts_and_validates_wake():
    cur = dict(panel.VOICE_DEFAULTS)
    out = panel.voice_patch(cur, {"wake_word": "小飞小飞", "wake_reply": "来了",
                                  "wake_enabled": True, "aec": False})
    assert out["wake_word"] == "小飞小飞"
    assert out["wake_reply"] == "来了"
    assert out["aec"] is False
    for bad in ({"wake_word": "你"}, {"wake_word": "一" * 20},
                {"wake_reply": "回" * 30}):
        try:
            panel.voice_patch(cur, bad)
        except ValueError:
            continue
        raise AssertionError("应当拒绝 %r" % (bad,))


def test_voice_patch_keeps_wake_when_only_editing_voice():
    """只改识别参数时，唤醒词不能被顺手清掉。"""
    cur = dict(panel.VOICE_DEFAULTS, wake_word="你好飞牛", wake_reply="主人我在")
    out = panel.voice_patch(cur, {"threshold_db": -42})
    assert out["wake_word"] == "你好飞牛"
    assert out["threshold_db"] == -42


def test_voice_config_roundtrip_keeps_wake(tmp_path, monkeypatch):
    monkeypatch.setattr(panel, "voice_conf_path", lambda: str(tmp_path / "voice.json"))
    panel.write_voice_config(dict(panel.VOICE_DEFAULTS, wake_word="你好小飞"))
    data = json.loads((tmp_path / "voice.json").read_text(encoding="utf-8"))
    assert data["wake_word"] == "你好小飞"
