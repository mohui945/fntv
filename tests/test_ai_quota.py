"""AI 调用配额（审计 FNTV-18，2026-12-11）。

一次提问在服务端可能自搜两轮网页，prompt 上万 token。电视上看不到花了多少，
插件又能随时打回环。这里给分钟窗口 + 日额度，日计数落盘（面板重启不清零）。
"""
import json
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "app", "server")
sys.path.insert(0, SRC)


def _panel():
    tmpdir = tempfile.mkdtemp(prefix="quota-")
    os.environ.setdefault("TRIM_PKGVAR", os.path.join(tmpdir, "fnos-desktop"))
    import panel
    return panel


def _cfg(panel, tmp_path, monkeypatch, minute=100, day=100):
    monkeypatch.setattr(panel, "AI_QUOTA_PATH", str(tmp_path / "ai_quota.json"))
    monkeypatch.setattr(panel, "AI_MIN_LIMIT", minute)
    monkeypatch.setattr(panel, "AI_DAY_LIMIT", day)
    monkeypatch.setattr(panel, "_AI_HITS", [])
    monkeypatch.setattr(panel, "_AI_DAY", {"day": "", "n": 0})


def _seed(panel, tmp_path, day, n):
    p = tmp_path / "ai_quota.json"
    p.write_text(json.dumps({"day": day, "n": n}), encoding="utf-8")


def test_minute_window(tmp_path, monkeypatch):
    panel = _panel()
    _cfg(panel, tmp_path, monkeypatch, minute=3, day=100)
    for _ in range(3):
        ok, why = panel.ai_quota_take()
        assert ok, why
    ok, why = panel.ai_quota_take()
    assert ok is False
    assert "每分钟" in why


def test_day_limit_survives_restart(tmp_path, monkeypatch):
    panel = _panel()
    _cfg(panel, tmp_path, monkeypatch, minute=100, day=2)
    today = time.strftime("%Y-%m-%d")
    _seed(panel, tmp_path, today, 2)
    # 模拟面板重启：内存清空，只从文件读
    monkeypatch.setattr(panel, "_AI_DAY", {"day": "", "n": 0})
    ok, why = panel.ai_quota_take()
    assert ok is False
    assert "上限" in why


def test_day_counter_is_persisted(tmp_path, monkeypatch):
    panel = _panel()
    _cfg(panel, tmp_path, monkeypatch, minute=100, day=10)
    assert panel.ai_quota_take()[0] is True
    data = json.loads((tmp_path / "ai_quota.json").read_text(encoding="utf-8"))
    assert data["n"] == 1
    assert data["day"] == time.strftime("%Y-%m-%d")


def test_day_rollover_resets(tmp_path, monkeypatch):
    panel = _panel()
    _cfg(panel, tmp_path, monkeypatch, minute=100, day=2)
    _seed(panel, tmp_path, "2000-01-01", 99)
    ok, why = panel.ai_quota_take()
    assert ok, why
    data = json.loads((tmp_path / "ai_quota.json").read_text(encoding="utf-8"))
    assert data["n"] == 1
    assert data["day"] == time.strftime("%Y-%m-%d")


def test_broken_quota_file_does_not_break_chat(tmp_path, monkeypatch):
    panel = _panel()
    _cfg(panel, tmp_path, monkeypatch, minute=100, day=10)
    (tmp_path / "ai_quota.json").write_text("not json", encoding="utf-8")
    ok, why = panel.ai_quota_take()
    assert ok, why
