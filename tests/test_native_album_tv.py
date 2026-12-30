# coding: utf-8
"""原生相册 4K 缩放单测（与文件管理器同一套按屏高换算逻辑）。"""
import importlib.util
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_album(monkeypatch):
    path = os.path.join(ROOT, "app", "native", "album-tv", "main.py")
    spec = importlib.util.spec_from_file_location("album_tv_main_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "_load_photos", lambda: [])
    return mod


def test_album_4k_scales_like_1080p(monkeypatch):
    mod = _load_album(monkeypatch)
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    win = mod.AlbumWindow()
    win.resize(3840, 2160)
    try:
        assert abs(win._scale() - 2.0) < 0.01
        assert win._cols() == 6, "4K 下按 1080p 逻辑坐标仍为 6 列"
        win.grab()
    finally:
        win.close()
        app.processEvents()
