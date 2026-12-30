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


def test_bundled_edge_runtime_ready(monkeypatch):
    """随包 edge-tts 运行时必须能直接 import，换设备不再退回机械音。"""
    runtime = ROOT / "app" / "server" / "voice-assets" / "edge-tts"
    monkeypatch.setattr(tts_engine, "EDGE_DIRS", (runtime,))
    assert tts_engine.edge_ready() is True
    import subprocess
    proc = subprocess.run(
        [str(runtime / "bin" / "python"), "-c",
         "import edge_tts, aiohttp; print(edge_tts.__name__)"],
        capture_output=True, text=True, timeout=20)
    assert proc.returncode == 0, proc.stderr
    assert "edge_tts" in proc.stdout


def test_deploy_edge_runtime_preserves_voice(monkeypatch, tmp_path):
    """安装部署 edge-tts 时保留已选音色，补齐 python 执行位和版本标记。"""
    import importlib.util
    import os
    import shutil
    from types import SimpleNamespace

    spec = importlib.util.spec_from_file_location(
        "panel_display_under_test",
        ROOT / "app" / "server" / "panel_display.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    logs = []
    monkeypatch.setattr(mod, "_P", SimpleNamespace(
        os=os, shutil=shutil, log=logs.append,
        _detect_version=lambda: "9.9.9"), raising=False)

    src = tmp_path / "voice-assets" / "edge-tts"
    (src / "bin").mkdir(parents=True)
    (src / "bin" / "python").write_text("x", encoding="utf-8")
    (src / "lib").mkdir()
    dst = tmp_path / "runtime-voice" / "edge-tts"
    dst.mkdir(parents=True)
    (dst / "voice.txt").write_text("zh-CN-YunjianNeural\n", encoding="utf-8")

    mod._deploy_edge_tts_bundle(str(tmp_path / "voice-assets"), dst=str(dst))
    assert (dst / "bin" / "python").is_file()
    assert (dst / "bin" / "python").stat().st_mode & 0o111
    assert (dst / "voice.txt").read_text(encoding="utf-8").strip() == "zh-CN-YunjianNeural"
    assert (dst / ".bundle-version").read_text(encoding="utf-8").strip() == "9.9.9"
    assert logs
