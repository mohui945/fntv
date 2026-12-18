#!/usr/bin/env python3
# coding: utf-8
"""面板密码不能被「陈旧配置快照」打回默认口令（BUG-5）。

真机现场（2026-12-12，干净快照首装）：装上 → 用默认口令 123456789 登录 →
被强制改密成自己的口令 → 点「开启桌面」，桌面一拉起来，密码又变回
123456789，还被踢去重新设置密码。

根因：install_now() 在安装开始时 read_conf() 存了一份快照，跑完几分钟的
安装流程（X / lightdm / 自动登录）后整份 write_conf(conf) 写回。用户在这
几分钟里正好完成首次强制改密，于是旧快照把 panel_pwd 和 panel_must_change
一起覆盖回默认值。

修法两道：
1) install_now() 收尾不再整份写回旧快照（只在配置文件真的丢了时写）；
2) write_conf() 加源头闸：盘上已经是用户自己的口令时，任何「写回默认口令」
   的请求一律不认——挡住所有未来可能出现的陈旧快照路径。
"""

from __future__ import annotations

import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app", "server"))

import panel  # noqa: E402


@pytest.fixture()
def panel_env(tmp_path, monkeypatch):
    etc = tmp_path / "etc" / "fnos-desktop"
    etc.mkdir(parents=True)
    monkeypatch.setattr(panel, "CONF_PATH", str(etc / "desktop.conf"))
    monkeypatch.setattr(panel, "apply_album_creds", lambda conf: True)
    monkeypatch.setattr(panel, "ensure_lightdm", lambda *a, **k: None)
    monkeypatch.setattr(panel, "apply_autostart", lambda *a, **k: None)
    monkeypatch.setattr(panel, "sync_tv_conf_mirror", lambda *a, **k: None)
    panel.TOKENS.clear()
    return etc


def _set_pwd(pwd, must_change="0"):
    conf, err = panel.validate({"panel_pwd": pwd, "panel_must_change": must_change})
    assert err is None, err
    panel.write_conf(conf)
    return conf


def test_stale_snapshot_cannot_reset_password(panel_env):
    """首装改密后，安装收尾写回旧快照（默认口令）不得生效。"""
    _set_pwd("fnos12345678", must_change="0")

    # 模拟 install_now() 在安装最开始读到的那份快照
    stale = dict(panel.DEFAULTS)
    assert stale["panel_pwd"] == panel.DEFAULT_PANEL_PWD
    stale["panel_must_change"] = "1"
    panel.write_conf(stale)

    disk = panel.read_conf()
    assert panel.panel_pwd_matches("fnos12345678", disk["panel_pwd"]), \
        "密码被陈旧快照打回默认口令了"
    assert not panel.panel_pwd_stored_is_default(disk["panel_pwd"])
    assert disk["panel_must_change"] == "0", "改完密又被要求重新设置密码"
    raw = open(panel.CONF_PATH, encoding="utf-8").read()
    assert "panel_pwd=fnos12345678" not in raw, "密码不能明文落盘"


def test_blank_password_write_keeps_existing(panel_env):
    """「留空＝保持原密码」：CLI apply --panel-pwd "" 也不能把口令清回默认。"""
    _set_pwd("fnos12345678", must_change="0")
    conf, err = panel.validate({"panel_pwd": ""})
    assert err is None, err
    assert conf["panel_pwd"] == panel.DEFAULT_PANEL_PWD_HASH  # validate 归一成默认口令哈希
    panel.write_conf(conf)
    disk = panel.read_conf()
    assert panel.panel_pwd_matches("fnos12345678", disk["panel_pwd"])
    assert disk["panel_must_change"] == "0"


def test_first_install_still_gets_default_password(panel_env):
    """空盘首装：默认口令 + 强制改密，源头闸不得误伤。"""
    conf, err = panel.validate({"panel_pwd": ""})
    assert err is None, err
    panel.write_conf(conf)
    disk = panel.read_conf()
    assert disk["panel_pwd"] == panel.DEFAULT_PANEL_PWD_HASH
    assert panel.panel_pwd_matches(panel.DEFAULT_PANEL_PWD, disk["panel_pwd"])
    assert disk["panel_must_change"] == "1"
    raw = open(panel.CONF_PATH, encoding="utf-8").read()
    assert "panel_pwd=" + panel.DEFAULT_PANEL_PWD not in raw


@pytest.mark.parametrize("pwd", ["fnos12345678", "another-pass-9"])
def test_real_change_password_always_applies(panel_env, pwd):
    """正常改密（新口令非默认）不受影响。"""
    _set_pwd(panel.DEFAULT_PANEL_PWD, must_change="1")
    _set_pwd(pwd, must_change="0")
    disk = panel.read_conf()
    assert panel.panel_pwd_matches(pwd, disk["panel_pwd"])
    assert panel.panel_pwd_is_hash(disk["panel_pwd"])
    assert pwd not in open(panel.CONF_PATH, encoding="utf-8").read()


def test_legacy_plaintext_password_migrates_to_hash(panel_env):
    """老版本 desktop.conf 里的明文口令：启动补齐时迁移为哈希，旧口令仍可登录。"""
    path = panel_env / "desktop.conf"
    path.write_text("de=tv\nuser=\npanel_user=admin\npanel_pwd=LegacyPass9\n"
                    "panel_must_change=0\n", encoding="utf-8")
    panel.ensure_default_panel_cred()
    raw = path.read_text(encoding="utf-8")
    assert "LegacyPass9" not in raw
    disk = panel.read_conf()
    assert panel.panel_pwd_is_hash(disk["panel_pwd"])
    assert panel.panel_pwd_matches("LegacyPass9", disk["panel_pwd"])
    assert not panel.panel_pwd_matches("wrong-pass", disk["panel_pwd"])
    assert disk["panel_must_change"] == "0"


def test_custom_password_clears_stale_must_change(panel_env):
    """老配置自定义口令却残留 must_change=1：升级校验/启动补齐要清掉。"""
    path = panel_env / "desktop.conf"
    path.write_text("de=tv\npanel_user=admin\npanel_pwd=LegacyPass9\n"
                    "panel_must_change=1\n", encoding="utf-8")
    panel.ensure_default_panel_cred()
    disk = panel.read_conf()
    assert panel.panel_pwd_matches("LegacyPass9", disk["panel_pwd"])
    assert disk["panel_must_change"] == "0"

    conf, err = panel.validate({"panel_pwd": "AnotherPass9",
                                "panel_must_change": "1"})
    assert err is None
    assert conf["panel_must_change"] == "0"
    conf, err = panel.validate({"panel_pwd": panel.DEFAULT_PANEL_PWD,
                                "panel_must_change": "0"})
    assert err is None
    assert conf["panel_must_change"] == "1"
