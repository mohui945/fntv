# -*- coding: utf-8 -*-
"""音乐TV / 影视TV 服务器地址：只填 IP 自动补全默认地址。"""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load(rel):
    path = ROOT / rel
    spec = importlib.util.spec_from_file_location(
        "autofill_" + path.stem, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_music_server_autofill():
    mod = _load("app/native/music-tv/core/config.py")
    for raw, expected in {
        "192.168.5.17": "http://192.168.5.17:5666/music",
        "192.168.5.17:5666": "http://192.168.5.17:5666/music",
        "http://192.168.5.17": "http://192.168.5.17:5666/music",
        "http://192.168.5.17:5666/music/": "http://192.168.5.17:5666/music",
        "https://music.example.com": "https://music.example.com/music",
        "http://192.168.5.17:8005/custom": "http://192.168.5.17:8005/custom",
    }.items():
        assert mod.normalize_server(raw) == expected, raw


def test_media_server_autofill():
    mod = _load("app/native/media-tv/core/config.py")
    for raw, expected in {
        "192.168.5.17": "http://192.168.5.17:5666",
        "192.168.5.17/": "http://192.168.5.17:5666",
        "http://192.168.5.17": "http://192.168.5.17:5666",
        "192.168.5.17:8005": "http://192.168.5.17:8005",
        "https://media.example.com": "https://media.example.com",
    }.items():
        assert mod.normalize_server(raw) == expected, raw


def test_panel_inputs_use_autofill():
    page = (ROOT / "app/server/panel_static.py").read_text(encoding="utf-8")
    assert "function autoServer(raw, kind)" in page
    assert "autoServerInput('muServer','music')" in page
    assert "autoServerInput('tvServer','media')" in page
    assert "填 IP，自动补全" in page
