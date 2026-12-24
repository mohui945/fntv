"""配置热更新：只看可读文件，别被 700 权限的 TV_CONF 卡死。"""
import pytest


@pytest.fixture(autouse=True)
def _no_plugins(monkeypatch, tvmod):
    """热更新签名只验证 TV_CONF/mirror 两个来源；插件注册表属于宿主环境。"""
    monkeypatch.setattr(tvmod, "plugin_registry", None)


def test_conf_stamp_uses_mirror_when_primary_missing(tvmod, tmp_path, monkeypatch):
    mirror = tmp_path / "tv_apps.json"
    mirror.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(tvmod, "TV_CONF", str(tmp_path / "missing" / "tv_apps.json"))
    monkeypatch.setattr(tvmod, "TV_CONF_CANDIDATES", (str(mirror),))
    stamp = tvmod.MainWindow._conf_stamp(None)
    assert stamp, "mirror 可读时必须能取到签名"
    assert stamp[0][0] == str(mirror)


def test_conf_stamp_all_missing_returns_none(tvmod, tmp_path, monkeypatch):
    monkeypatch.setattr(tvmod, "TV_CONF", str(tmp_path / "a" / "tv_apps.json"))
    monkeypatch.setattr(tvmod, "TV_CONF_CANDIDATES", (str(tmp_path / "b" / "tv_apps.json"),))
    assert tvmod.MainWindow._conf_stamp(None) is None


def test_conf_stamp_changes_when_mirror_touched(tvmod, tmp_path, monkeypatch):
    mirror = tmp_path / "tv_apps.json"
    mirror.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(tvmod, "TV_CONF", str(tmp_path / "missing.json"))
    monkeypatch.setattr(tvmod, "TV_CONF_CANDIDATES", (str(mirror),))
    first = tvmod.MainWindow._conf_stamp(None)
    mirror.write_text('{"apps": []}', encoding="utf-8")
    second = tvmod.MainWindow._conf_stamp(None)
    assert first != second
