# coding: utf-8
"""语音配置权限回归：面板降权到 fnos-desktop 后不能再写桌面用户 0700 家目录。

2.7.119 起 canonical 改为 /var/lib/fnos-tv/shared/voice.json：
  * 面板（非 root）投递 /run/fntv/voice.json -> helper voice-config(root 写)；
  * root 写入时属主 panel、属组桌面用户主组、0640；
  * 桌面语音进程 shared 优先，旧家目录与 /usr/local/share 只做回退；
  * 升级时把旧家目录配置迁移到 shared，已有合法 shared 不覆盖。
"""
import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app" / "server"))

import panel  # noqa: E402


class _FakePw:
    pw_uid = os.getuid()
    pw_gid = os.getgid()


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, str(ROOT / rel))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_voice_conf_path_uses_shared_contract():
    from fntv_contracts import paths, state
    assert panel.voice_conf_path() == paths.SHARED_VOICE
    assert state.VOICE.canonical == paths.SHARED_VOICE
    assert state.VOICE.mode == 0o640


def test_write_voice_config_root_writes_shared_0640(tmp_path, monkeypatch):
    target = tmp_path / "shared" / "voice.json"
    monkeypatch.setattr(panel, "voice_conf_path", lambda: str(target))
    part = panel._PARTS["panel_voice"]
    monkeypatch.setattr(part, "_voice_desktop_gid", lambda: os.getgid())
    monkeypatch.setattr(panel.pwd, "getpwnam", lambda name: _FakePw())

    saved = panel.write_voice_config({
        "engine": "sensevoice",
        "sense_threads": 4,
        "http_api_key": "sk-secret",
        "unknown_key": "drop-me",
    })
    assert saved["engine"] == "sensevoice"
    assert saved["sense_threads"] == 4
    assert saved["http_api_key"] == "sk-secret"
    assert "unknown_key" not in saved
    on_disk = json.loads(target.read_text(encoding="utf-8"))
    assert on_disk["engine"] == "sensevoice"
    assert on_disk["http_api_key"] == "sk-secret"
    assert (os.stat(target).st_mode & 0o777) == 0o640


def test_write_voice_config_nonroot_uses_helper_spool(tmp_path, monkeypatch):
    captured = {}
    monkeypatch.setattr(panel, "am_root", lambda: False)

    def fake_spool(name, value):
        captured["name"] = name
        captured["body"] = value
        return "/run/fntv/voice.json"

    def fake_helper(*args, timeout=60):
        captured["args"] = args
        captured["timeout"] = timeout
        return 0, json.dumps({"ok": True})

    monkeypatch.setattr(panel, "spool_write", fake_spool)
    monkeypatch.setattr(panel, "helper", fake_helper)

    saved = panel.write_voice_config({"engine": "sensevoice", "sense_threads": 3})
    assert captured["name"] == "voice.json"
    assert captured["args"] == ("voice-config",)
    assert captured["timeout"] == 30
    assert json.loads(captured["body"])["engine"] == "sensevoice"
    assert saved["engine"] == "sensevoice"


def test_write_voice_config_surfaces_helper_error(monkeypatch):
    monkeypatch.setattr(panel, "am_root", lambda: False)
    monkeypatch.setattr(panel, "spool_write", lambda name, value: "/run/fntv/voice.json")
    monkeypatch.setattr(
        panel, "helper",
        lambda *args, timeout=60: (1, json.dumps({"ok": False, "error": "磁盘只读"})))
    with pytest.raises(OSError, match="磁盘只读"):
        panel.write_voice_config({"engine": "sensevoice"})


def test_read_voice_config_prefers_shared_then_legacy(tmp_path, monkeypatch):
    shared = tmp_path / "shared.json"
    legacy = tmp_path / "legacy.json"
    part = panel._PARTS["panel_voice"]
    monkeypatch.setattr(panel, "voice_conf_path", lambda: str(shared))
    monkeypatch.setattr(part, "_voice_legacy_paths", lambda: [str(legacy)])

    legacy.write_text(json.dumps({"engine": "vosk", "wake_word": "旧唤醒词"}),
                      encoding="utf-8")
    cfg = panel.read_voice_config()
    assert cfg["engine"] == "vosk"
    assert cfg["wake_word"] == "旧唤醒词"

    shared.write_text(json.dumps({"engine": "sensevoice", "wake_word": "你好飞牛"}),
                      encoding="utf-8")
    cfg = panel.read_voice_config()
    assert cfg["engine"] == "sensevoice"
    assert cfg["wake_word"] == "你好飞牛"


def test_cmd_voice_migrate_root_once(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    legacy_dir = home / ".config" / "fnos-desktop"
    legacy_dir.mkdir(parents=True)
    legacy = legacy_dir / "voice.json"
    legacy.write_text(json.dumps({"engine": "sensevoice", "sense_threads": 4}),
                      encoding="utf-8")
    shared = tmp_path / "shared" / "voice.json"

    monkeypatch.setenv("FNTV_DESKTOP_USER", "tester")
    monkeypatch.setattr(panel, "voice_conf_path", lambda: str(shared))
    monkeypatch.setattr(panel, "user_home", lambda user: str(home))
    monkeypatch.setattr(panel, "am_root", lambda: True)
    monkeypatch.setattr(panel.pwd, "getpwnam", lambda name: _FakePw())
    part = panel._PARTS["panel_voice"]
    monkeypatch.setattr(part, "_voice_desktop_gid", lambda: os.getgid())

    capsys.readouterr()
    assert panel.cmd_voice_migrate_root(None) == 0
    out1 = json.loads(capsys.readouterr().out.strip())
    assert out1["migrated"] is True
    assert json.loads(shared.read_text(encoding="utf-8"))["sense_threads"] == 4
    assert legacy.exists()  # 旧文件保留，删除由用户自行决定

    legacy.write_text(json.dumps({"engine": "vosk"}), encoding="utf-8")
    capsys.readouterr()
    assert panel.cmd_voice_migrate_root(None) == 0
    out2 = json.loads(capsys.readouterr().out.strip())
    assert out2["migrated"] is False
    assert out2["reason"] == "shared-exists"
    assert json.loads(shared.read_text(encoding="utf-8"))["engine"] == "sensevoice"


def test_voice_desktop_readers_prefer_shared(tmp_path, monkeypatch):
    shared = tmp_path / "voice.json"
    shared.write_text(json.dumps({
        "engine": "sensevoice", "wake_word": "你好小飞", "sense_threads": 3,
    }), encoding="utf-8")
    missing1 = tmp_path / "missing-home.json"
    missing2 = tmp_path / "missing-mirror.json"

    vi = _load("voice_input_shared_test", "app/server/voice_input.py")
    ww = _load("wake_word_shared_test", "app/server/wake_word.py")
    asr = _load("voice_asr_shared_test", "app/server/voice_asr_server.py")
    for mod in (vi, ww, asr):
        monkeypatch.setattr(mod, "SHARED", shared)
        monkeypatch.setattr(mod, "CONF", missing1)
        monkeypatch.setattr(mod, "MIRROR", missing2)

    assert vi.load_config()["engine"] == "sensevoice"
    assert ww.load_config()["wake_word"] == "你好小飞"
    assert asr.read_voice_conf()["engine"] == "sensevoice"


@pytest.mark.skip(reason='历史测试：指向 2.7.144 包用户改造前的 privd / systemd / LightDM / 旧安装脚本，相关模块已移除，待按新架构重写')
def test_helper_and_panel_commands_registered():
    helper = (ROOT / "app" / "privileged" / "fntv").read_text(encoding="utf-8")
    panel_py = (ROOT / "app" / "server" / "panel.py").read_text(encoding="utf-8")
    setup = (ROOT / "cmd" / "privileged_setup.sh").read_text(encoding="utf-8")
    assert '"voice-config": act_voice_config' in helper
    assert 'sub.add_parser("voice-save")' in panel_py
    assert 'sub.add_parser("voice-migrate-root")' in panel_py
    assert "voice-migrate-root" in setup