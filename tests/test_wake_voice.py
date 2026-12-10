"""唤醒回应语也要跟回答同一个音色（播音腔优先，机械音兜底）。"""
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app" / "server"))

import wake_word  # noqa: E402


def _fake_engine(ok=True):
    calls = {"synth": 0, "play": 0, "app": ""}

    def synthesize_piece(text, out_path):
        calls["synth"] += 1
        Path(out_path).write_bytes(b"RIFF" + b"0" * 64)
        return "edge-tts" if ok else None

    def play_piece(path, app_name="fnos-tv-ai-answer"):
        calls["play"] += 1
        calls["app"] = app_name
        return True

    return types.SimpleNamespace(
        synthesize_piece=synthesize_piece, play_piece=play_piece), calls


def test_wake_speak_prefers_edge(monkeypatch):
    fake, calls = _fake_engine(True)
    monkeypatch.setitem(sys.modules, "fnos_tv_tts_engine", fake)
    monkeypatch.setitem(wake_word._TTS_ENGINE, "tried", True)
    monkeypatch.setitem(wake_word._TTS_ENGINE, "mod", fake)

    assert wake_word.speak("主人我在", app_name="fnos-tv-wake-reply") is True
    assert calls["synth"] == 1 and calls["play"] == 1
    assert calls["app"] == "fnos-tv-wake-reply"


def test_wake_speak_falls_back_to_espeak(monkeypatch):
    """没有播音腔运行时（合成没结果）不能哑：还要退回 espeak。"""
    fake, calls = _fake_engine(False)
    monkeypatch.setitem(wake_word._TTS_ENGINE, "tried", True)
    monkeypatch.setitem(wake_word._TTS_ENGINE, "mod", fake)

    used = {"espeak": 0}
    monkeypatch.setattr(wake_word, "_tts_argv",
                        lambda text: (["sh", "-c", "exit 0"], {}))
    real_run = wake_word.subprocess.run

    def fake_run(*args, **kwargs):
        used["espeak"] += 1
        fh = kwargs.get("stdout")
        if fh is not None and hasattr(fh, "write"):
            fh.write(b"0" * 1200)          # 骗过「小于 1KB 就是合成失败」的检查
        return types.SimpleNamespace(returncode=0)

    monkeypatch.setattr(wake_word.subprocess, "run", fake_run)
    try:
        assert wake_word.speak("主人我在") is True
    finally:
        monkeypatch.setattr(wake_word.subprocess, "run", real_run)
    assert used["espeak"] >= 1
    assert calls["play"] == 0


def _install_fake(monkeypatch, voice="zh-CN-XiaoxiaoNeural", ok=True):
    calls = {"synth": 0, "play": 0}

    def synthesize_piece(text, out_path):
        calls["synth"] += 1
        Path(out_path).write_bytes(b"RIFF" + b"0" * 1200)
        return "edge-tts" if ok else None

    def play_piece(path, app_name="fnos-tv-ai-answer"):
        calls["play"] += 1
        calls["played"] = Path(path).read_bytes()
        return True

    fake = types.SimpleNamespace(
        synthesize_piece=synthesize_piece, play_piece=play_piece,
        edge_voice=lambda: voice)
    monkeypatch.setitem(wake_word._TTS_ENGINE, "tried", True)
    monkeypatch.setitem(wake_word._TTS_ENGINE, "mod", fake)
    return fake, calls


def test_cache_reused_second_time(monkeypatch, tmp_path):
    monkeypatch.setattr(wake_word, "_CACHE_DIR", tmp_path)
    fake, calls = _install_fake(monkeypatch)
    assert wake_word.speak("主人我在", cache=True) is True
    assert wake_word.speak("主人我在", cache=True) is True
    assert calls["synth"] == 1 and calls["play"] == 2
    assert list(tmp_path.glob("say-*.wav"))


def test_cache_not_used_without_flag(monkeypatch, tmp_path):
    monkeypatch.setattr(wake_word, "_CACHE_DIR", tmp_path)
    fake, calls = _install_fake(monkeypatch)
    wake_word.speak("随便一句很长的回答内容", cache=False)
    wake_word.speak("随便一句很长的回答内容", cache=False)
    assert calls["synth"] == 2 and not list(tmp_path.glob("say-*.wav"))


def test_cache_key_changes_with_text(monkeypatch, tmp_path):
    monkeypatch.setattr(wake_word, "_CACHE_DIR", tmp_path)
    _install_fake(monkeypatch)
    p1 = wake_word._cache_path("主人我在")
    p2 = wake_word._cache_path("我在呢")
    assert p1 != p2


def test_cache_key_changes_with_voice(monkeypatch, tmp_path):
    """换音色必须换 key——否则会出现「面板换了音色，唤醒还在播旧声音」。"""
    monkeypatch.setattr(wake_word, "_CACHE_DIR", tmp_path)
    _install_fake(monkeypatch, voice="zh-CN-XiaoxiaoNeural")
    p1 = wake_word._cache_path("主人我在")
    _install_fake(monkeypatch, voice="zh-CN-YunyangNeural")
    p2 = wake_word._cache_path("主人我在")
    assert p1 != p2


def test_warm_reply_only_synthesizes(monkeypatch, tmp_path):
    monkeypatch.setattr(wake_word, "_CACHE_DIR", tmp_path)
    fake, calls = _install_fake(monkeypatch)
    assert wake_word.warm_reply("主人我在") is True
    assert calls["synth"] == 1 and calls["play"] == 0


def test_tts_engine_resolves_sibling_module(monkeypatch):
    """唤醒进程被复制到 /usr/local/bin，兄弟模块不在旁边也要能找到。"""
    monkeypatch.setattr(wake_word, "_TTS_ENGINE", {"mod": None, "tried": False})
    monkeypatch.delitem(sys.modules, "fnos_tv_tts_engine", raising=False)
    mod = wake_word._tts_engine()
    assert mod is not None
    assert Path(mod.__file__).name == "tts_engine.py"
