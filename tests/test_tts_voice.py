"""回答语音（播音腔音色）的选型规则。

面板里换音色真的会落到 desktop.conf 的 tts_voice，tts_engine 下一句就按
它合成——这条链路断了会出现「面板显示已改，电视还是老声音」，所以单测
把优先级和读写两头都钉住。
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app" / "server"))

import tts_engine  # noqa: E402


def _write_conf(tmp_path, line):
    etc = tmp_path / "etc"
    etc.mkdir()
    (etc / "desktop.conf").write_text(
        "# test\nversion=2.5.17\nuser=mohui945\n" + line, encoding="utf-8")
    return etc


def test_conf_voice_read(monkeypatch, tmp_path):
    etc = _write_conf(tmp_path, "tts_voice=zh-CN-YunyangNeural\n")
    monkeypatch.setenv("TRIM_PKGETC", str(etc))
    assert tts_engine._conf_voice() == "zh-CN-YunyangNeural"


def test_conf_voice_absent(monkeypatch, tmp_path):
    etc = _write_conf(tmp_path, "autostart=1\n")
    monkeypatch.setenv("TRIM_PKGETC", str(etc))
    assert tts_engine._conf_voice() == ""


def test_edge_voice_priority(monkeypatch, tmp_path):
    # 面板配置 > voice.txt > 默认
    etc = _write_conf(tmp_path, "tts_voice=zh-CN-YunjianNeural\n")
    monkeypatch.setenv("TRIM_PKGETC", str(etc))
    edge_dir = tmp_path / "edge-tts"
    edge_dir.mkdir()
    (edge_dir / "voice.txt").write_text("zh-CN-YunxiNeural\n", encoding="utf-8")
    monkeypatch.setattr(tts_engine, "EDGE_DIRS", (edge_dir,))
    assert tts_engine.edge_voice() == "zh-CN-YunjianNeural"

    (etc / "desktop.conf").write_text("tts_voice=\n", encoding="utf-8")
    assert tts_engine.edge_voice() == "zh-CN-YunxiNeural"

    (edge_dir / "voice.txt").unlink()
    assert tts_engine.edge_voice() == tts_engine.EDGE_VOICE_DEFAULT


def test_set_runtime_voice_readable(monkeypatch, tmp_path):
    """语音写到 0644 的 voice.txt：桌面用户读得到才算生效。"""
    edge_dir = tmp_path / "edge-tts"
    edge_dir.mkdir(mode=0o700)
    monkeypatch.setattr(tts_engine, "EDGE_DIRS", (edge_dir,))
    assert tts_engine.set_runtime_voice("zh-CN-YunjianNeural") is True
    path = edge_dir / "voice.txt"
    assert path.read_text(encoding="utf-8").strip() == "zh-CN-YunjianNeural"
    assert path.stat().st_mode & 0o777 == 0o644
    assert edge_dir.stat().st_mode & 0o777 == 0o755
    assert tts_engine.set_runtime_voice("") is False


def test_synthesize_piece_none_without_engine(monkeypatch, tmp_path):
    """没有播音腔/克隆时返 None，调用方才知道该退回 espeak。"""
    monkeypatch.setattr(tts_engine, "edge_ready", lambda: False)
    monkeypatch.setattr(tts_engine, "cloned_ready", lambda: False)
    out = tmp_path / "a.wav"
    assert tts_engine.synthesize_piece("测试一句", str(out)) is None
    assert not out.exists()


def test_synthesize_piece_empty_text(monkeypatch, tmp_path):
    monkeypatch.setattr(tts_engine, "edge_ready", lambda: True)
    assert tts_engine.synthesize_piece("   ", str(tmp_path / "b.wav")) is None


def test_edge_ready_false_without_runtime(monkeypatch, tmp_path):
    monkeypatch.setattr(tts_engine, "EDGE_DIRS", (tmp_path / "nope",))
    monkeypatch.setattr(tts_engine, "_edge_paths", lambda: None)
    assert tts_engine.edge_ready() is False
