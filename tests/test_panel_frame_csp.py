"""面板 CSP 的 frame-ancestors：既要让飞牛桌面（5666）嵌得进来，又不能全开。

历史：2.7.50 入口改成裸端口（18620），`'self'` 拦掉桌面 iframe；2.7.52 于是
放开成 `http: https:`——代价是任何站点都能把面板嵌进自己的页面做点击劫持
（架构第 6 项：点状、fail-open 的安全机制）。2.7.83 改成按请求 Host 计算
白名单：'self' + 同机 5666/5667/面板端口，其他源要嵌必须显式配
FNTV_FRAME_ANCESTORS。
"""
from __future__ import annotations

import importlib.util
import panel_source
from pathlib import Path

PANEL = Path(__file__).resolve().parents[1] / "app" / "server" / "panel.py"


def _panel_module():
    spec = importlib.util.spec_from_file_location("panel_csp", PANEL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_frame_ancestors_allows_same_host_cross_port(monkeypatch):
    panel = _panel_module()
    monkeypatch.delenv("FNTV_FRAME_ANCESTORS", raising=False)
    val = panel._frame_ancestors("192.168.5.17:18620")
    # 桌面 5666 与面板 18620 端口不同，必须放行
    assert "http://192.168.5.17:5666" in val
    # 但不能是全开
    assert " http: " not in " %s " % val
    assert " https: " not in " %s " % val


def test_frame_ancestors_only_trusts_requested_host(monkeypatch):
    panel = _panel_module()
    monkeypatch.delenv("FNTV_FRAME_ANCESTORS", raising=False)
    val = panel._frame_ancestors("nas.lan:18620")
    assert "http://nas.lan:5666" in val
    assert "192.168.5.17" not in val


def test_frame_ancestors_extra_must_be_explicit(monkeypatch):
    panel = _panel_module()
    monkeypatch.setenv("FNTV_FRAME_ANCESTORS", "https://tv.example.com")
    assert "https://tv.example.com" in panel._frame_ancestors("nas.lan:18620")


def test_other_hardening_kept():
    src = panel_source.read_all()
    assert "base-uri 'none'" in src
    assert "object-src 'none'" in src
    assert "form-action 'self'" in src
