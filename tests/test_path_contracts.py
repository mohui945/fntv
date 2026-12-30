# -*- coding: utf-8 -*-
"""路径契约回归：不应再依赖某台开发机或已退役的旧部署目录。"""
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "app" / "server"


def _load(name, module_name):
    spec = importlib.util.spec_from_file_location(module_name, SERVER / name)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_edge_tts_uses_persistent_voice_dir_not_dev_volume():
    tts = _load("tts_engine.py", "path_audit_tts_engine")
    dirs = [str(p) for p in tts.EDGE_DIRS]
    assert "/usr/local/share/fnos-tv-voice/edge-tts" in dirs
    assert not any(p.startswith("/vol") for p in dirs)


def test_music_voice_looks_in_bundled_deploy_dir():
    music = _load("music_voice.py", "path_audit_music_voice")
    assert music.APP_DIRS[0] == "/usr/local/bin/fnos-tv-music"


def test_remote_agent_reads_version_from_trim_appdest(monkeypatch, tmp_path):
    remote = _load("tv_remote_agent.py", "path_audit_tv_remote_agent")
    appdest = tmp_path / "fnos-desktop"
    appdest.mkdir()
    (appdest / "manifest").write_text("appname=fnos-desktop\nversion = 9.9.9\n",
                                      encoding="utf-8")
    monkeypatch.setenv("TRIM_APPDEST", str(appdest))
    monkeypatch.setattr(remote, "APP_VERSION", "")
    assert remote.app_version() == "9.9.9"


def test_no_machine_specific_repo_or_lan_ip_in_runtime_source():
    checked = [
        SERVER / "tts_engine.py",
        SERVER / "music_voice.py",
        SERVER / "tv_remote_agent.py",
        ROOT / "app" / "native" / "music-tv" / "ui" / "pages" / "login.py",
        ROOT / "skills" / "fnos-tv-native-app" / "assets" / "fpk-template" / "cmd" / "main",
    ]
    for path in checked:
        text = path.read_text(encoding="utf-8", errors="replace")
        assert "/vol2/1000/" not in text, path
        assert "192.168.5.17" not in text, path