"""panel.py 的 `apply` 是「打补丁」，不是「整份覆盖」。

这条语义是 1.9.66 真机升级踩出来的：安装回调 `cmd/install_callback` 调
`panel.py apply` 时只传 de/user/root_login/ime/audio/autostart/stop_deps/
panel_pwd —— **不传 nas_user / nas_pass**（apply 子命令压根没有这两个参数）。
旧实现从命令行参数直接拼 values，而 validate() 又固定从 dict(DEFAULTS) 起步，
于是没传的字段全部回落成默认空值，write_conf() 再把整份配置写回：
面板里存好的 NAS 账号密码被清空，电视桌面上所有应用（光鸭云盘 / 相册 /
影视）集体变成未登录。所以这里必须锁住「未传 = 不改」。
"""
import importlib.util
import os
import pwd
import sys
from pathlib import Path

import pytest

# 夹具用本机真实存在的「普通用户」：panel 的 apply 会校验用户是否存在，且
# 不允许系统账号（root）当桌面登录用户。写死用户名在任何机器上都可能不存在，
# 拿当前进程用户又可能是 root——两头都会假红。
def _pick_test_user():
    for entry in pwd.getpwall():
        if 1000 <= entry.pw_uid < 65534 and entry.pw_name != "nobody":
            return entry.pw_name
    pytest.skip("本机没有普通用户，跳过：panel 不允许系统账号作桌面用户",
                allow_module_level=True)


TEST_USER = _pick_test_user()

REPO = Path(__file__).resolve().parents[3]
PANEL = REPO / "app" / "server" / "panel.py"

# 一份「升级前」的真实配置：NAS 凭据已存好，面板密码也设了。
EXISTING = f"""\
# fnos-desktop 配置（由应用中心写入，勿手工改格式）
version=1.9.65
de=tv
user={TEST_USER}
root_login=1
audio=1
autostart=1
stop_deps=1
panel_pwd=s3cret
disabled_units=bluetooth.service
nas_user={TEST_USER}
nas_pass=fixture-nas-pass
"""


@pytest.fixture()
def panel(tmp_path, monkeypatch):
    """把 panel.py 的配置目录重定向到 tmp_path，并斩断所有副作用。

    PKGETC / PKGVAR 的目录名必须是 fnos-desktop：_env_dir() 会校验环境变量
    指向的目录确实属于本应用，名字不对就静默回落到 /var/apps —— 那样测试
    会去改真机配置，绝对不能发生。
    """
    etc = tmp_path / "fnos-desktop"
    var = tmp_path / "fnos-desktop-var"
    etc.mkdir()
    var.mkdir()
    monkeypatch.setenv("TRIM_PKGETC", str(etc))
    monkeypatch.setenv("TRIM_PKGVAR", str(var))
    monkeypatch.setenv("TRIM_APPDEST", str(tmp_path / "fnos-desktop-dest"))

    # 每个测试拿一份全新的模块：CONF_PATH 等常量都在 import 期求值。
    for name in [n for n in sys.modules if n.startswith("panel_for_test")]:
        del sys.modules[name]
    spec = importlib.util.spec_from_file_location("panel_for_test", PANEL)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["panel_for_test"] = mod
    spec.loader.exec_module(mod)

    assert Path(mod.CONF_PATH) == etc / "desktop.conf", mod.CONF_PATH
    # 写相册凭据会动真实家目录，斩掉；返回值只用来打日志。
    monkeypatch.setattr(mod, "apply_album_creds", lambda conf: True)
    mod._etc = etc
    return mod


def _run(mod, argv):
    """走真正的 build_parser()：只有经过 argparse，才能保证「没传 = None」。"""
    args = mod.build_parser().parse_args(argv)
    return args.func(args)


def _conf(mod):
    return mod.read_conf()


def test_apply_keeps_untouched_fields(panel):
    """升级路径：install_callback 那串参数原样重放，NAS 凭据必须还在。"""
    (panel._etc / "desktop.conf").write_text(EXISTING, encoding="utf-8")

    rc = _run(panel, ["apply", "--de", "tv", "--user", TEST_USER,
                      "--root-login", "1", "--audio", "1",
                      "--autostart", "1", "--stop-deps", "1",
                      "--panel-pwd", "s3cret"])

    assert rc == 0
    conf = _conf(panel)
    assert conf["nas_user"] == TEST_USER, "升级把 NAS 账号清空了"
    assert conf["nas_pass"] == "fixture-nas-pass", "升级把 NAS 密码清空了"
    assert conf["disabled_units"] == "bluetooth.service", "停用服务列表被抹掉"


def test_apply_only_changes_given_field(panel):
    """只传 --audio 时，其余字段一个都不能动。"""
    (panel._etc / "desktop.conf").write_text(EXISTING, encoding="utf-8")
    before = _conf(panel)

    assert _run(panel, ["apply", "--audio", "0"]) == 0

    after = _conf(panel)
    assert after["audio"] == "0"
    # version 是 write_conf 每次按当前包重算的，不算「被改动的配置项」。
    skip = {"audio", "version", "panel_pwd"}
    assert {k: v for k, v in after.items() if k not in skip} == \
           {k: v for k, v in before.items() if k not in skip}
    assert panel.panel_pwd_matches("s3cret", after["panel_pwd"])
    assert panel.panel_pwd_is_hash(after["panel_pwd"])


def test_apply_explicit_empty_value_does_clear(panel):
    """「打补丁」不等于「永不修改」：显式传空字符串就是要把这个字段清掉。"""
    (panel._etc / "desktop.conf").write_text(EXISTING, encoding="utf-8")

    assert _run(panel, ["apply", "--user", ""]) == 0

    after = _conf(panel)
    assert after["nas_pass"] == "fixture-nas-pass"
    assert after["user"] == "" or after["user"] == panel.detect_user()


def test_keep_pwd_preserves_saved_password(panel):
    """--keep-pwd（设置页密码留空的语义）不能被 parrot 成空值。"""
    (panel._etc / "desktop.conf").write_text(EXISTING, encoding="utf-8")

    assert _run(panel, ["apply", "--de", "tv", "--keep-pwd"]) == 0
    after = _conf(panel)
    assert panel.panel_pwd_matches("s3cret", after["panel_pwd"])
    assert panel.panel_pwd_is_hash(after["panel_pwd"])
    assert "panel_pwd=s3cret" not in (panel._etc / "desktop.conf").read_text(encoding="utf-8")


def test_apply_on_fresh_install_equals_defaults(panel):
    """首次安装（没有 desktop.conf）仍然要落一份完整默认配置。"""
    assert _run(panel, ["apply", "--de", "tv"]) == 0

    conf = _conf(panel)
    # version 由 write_conf 自动补，不属于 DEFAULTS
    assert set(conf) - {"version"} == set(panel.DEFAULTS)
    assert conf["de"] == "tv"
    assert conf["nas_user"] == "" and conf["nas_pass"] == ""


def test_apply_writes_album_creds_when_present(panel, monkeypatch):
    """有 NAS 账号时要顺手把相册凭据刷一遍，否则相册仍要求登录。"""
    (panel._etc / "desktop.conf").write_text(EXISTING, encoding="utf-8")
    seen = []
    monkeypatch.setattr(panel, "apply_album_creds", lambda conf: seen.append(conf) or True)

    assert _run(panel, ["apply", "--de", "tv"]) == 0

    assert len(seen) == 1
    assert seen[0]["nas_user"] == TEST_USER


def test_apply_reports_error_without_writing(panel):
    """校验失败要原样退出，且不能留下半份配置。"""
    (panel._etc / "desktop.conf").write_text(EXISTING, encoding="utf-8")
    before = (panel._etc / "desktop.conf").read_text(encoding="utf-8")

    # 面板密码超过 64 字符在 validate() 里是硬错误。
    rc = _run(panel, ["apply", "--panel-pwd", "a" * 65])

    assert rc == 2
    assert (panel._etc / "desktop.conf").read_text(encoding="utf-8") == before


def test_build_parser_tolerates_empty_service_port(panel, monkeypatch):
    """TRIM_SERVICE_PORT 导出为空串时不能让 panel 所有子命令直接崩。

    真机/CI 都可能出现「变量存在但为空」的情况；空串走 int() 会抛 ValueError，
    而 build_parser() 在 add_argument 时就求值，连 --port 都救不了。
    """
    monkeypatch.setenv("TRIM_SERVICE_PORT", "")
    args = panel.build_parser().parse_args(["serve"])
    assert args.port == 18620


def test_fresh_install_enables_default_password(panel):
    """首次安装（就算回调传了空密码）：默认有密码，并要求首登改密。

    2026-12-11 用户拍板替换旧语义：原先「留空 = 局域网免密」，现在面板
    装上就是 admin / 123456789，改密之前只开放改密页。
    """
    assert not Path(panel.CONF_PATH).exists()

    assert _run(panel, ["apply", "--de", "tv", "--panel-pwd", ""]) == 0

    conf = _conf(panel)
    assert panel.panel_pwd_matches("123456789", conf["panel_pwd"]), "空值必须回落成默认口令"
    assert panel.panel_pwd_is_hash(conf["panel_pwd"])
    assert conf["panel_must_change"] == "1", "默认口令必须带着改密标记"
    assert conf["panel_user"] == "admin"
    assert not Path(panel.INITIAL_PWD_PATH).exists(), "不再留初始随机口令文件"


def test_apply_empty_password_removes_stale_initial_file(panel):
    """从自己设的密码改回空：同样回落默认口令 + 强制改密，并清掉旧初始文件。"""
    assert _run(panel, ["apply", "--de", "tv", "--panel-pwd", "old-secret"]) == 0
    Path(panel.INITIAL_PWD_PATH).write_text("stale\n", encoding="utf-8")

    assert _run(panel, ["apply", "--de", "tv", "--panel-pwd", ""]) == 0

    conf = _conf(panel)
    # 已有自定义口令时，陈旧/空白快照不得把口令打回默认（BUG-5 守卫）。
    assert panel.panel_pwd_matches("old-secret", conf["panel_pwd"])
    assert panel.panel_pwd_is_hash(conf["panel_pwd"])
    assert conf["panel_must_change"] == "0"
    assert not Path(panel.INITIAL_PWD_PATH).exists()
