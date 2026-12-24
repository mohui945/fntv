#!/usr/bin/env python3
# coding: utf-8
"""特权分离（TV 面板降权）的回归单测。

对着「真机上会出问题的那一步」写，不测实现细节：
  1. helper 只认枚举动词：未知动词 / 多余参数 / 特殊字符一律 rc=2 且不执行；
  2. 变参只从 /run/fntv 固定投递文件读：非法档位、非法包名必须先被拒；
  3. helper 里没有 shell=True / os.system / eval，提权不再经 sudo；
  4. 面板拒绝以 root 启动；
  5. 面板非 root 时，特权动作走特权服务（socket）而不是自己动手；
  6. 应用不直连应用中心内部数据库；
  7. systemd 单元渲染后不留占位符、面板单元是 User=fnos-desktop。

跑法：
    python3 -m pytest tests/test_privileged_separation.py -q
"""

import pytest

pytest.skip('历史测试：指向 2.7.144 包用户改造前的 privd / systemd / LightDM / 旧安装脚本，相关模块已移除，待按新架构重写', allow_module_level=True)

import importlib.machinery
import importlib.util
import json
import os
import panel_source
import stat
import sys
import tempfile


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HELPER_PATH = os.path.join(ROOT, "app", "privileged", "fntv")
PKG_DIR = os.path.join(ROOT, "app", "packaging")


def load_helper():
    loader = importlib.machinery.SourceFileLoader("fntv_priv_test", HELPER_PATH)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


@pytest.fixture
def helper(tmp_path):
    mod = load_helper()
    mod.CONF_PATH = str(tmp_path / "fntv.conf")
    mod.SPOOL_DIR = str(tmp_path / "spool")
    mod.LOG_PATH = str(tmp_path / "priv.log")
    os.makedirs(mod.SPOOL_DIR, exist_ok=True)
    marker = tmp_path / "panel-called"
    fake_panel = tmp_path / "panel.py"
    fake_panel.write_text(
        "import sys\nopen(%r, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
        % str(marker), encoding="utf-8")
    open(mod.CONF_PATH, "w", encoding="utf-8").write(
        "PANEL=%s\nPYTHON=%s\n" % (fake_panel, sys.executable))
    mod.marker = marker
    return mod


@pytest.fixture
def panel_mod(tmp_path):
    os.environ["TRIM_PKGVAR"] = str(tmp_path / "var")
    os.environ["TRIM_PKGETC"] = str(tmp_path / "etc")
    os.makedirs(os.environ["TRIM_PKGVAR"], exist_ok=True)
    os.makedirs(os.environ["TRIM_PKGETC"], exist_ok=True)
    sys.path.insert(0, os.path.join(ROOT, "app", "server"))
    import panel
    return panel


def _only_root(mod):
    if os.geteuid() != 0:
        pytest.skip("helper 只有 root 才执行动作")


# ---------------------------------------------------------------- 1. 动词白名单

def test_unknown_verb_is_rejected(helper):
    _only_root(helper)
    assert helper.main(["fntv", "shell"]) == 2
    assert helper.main(["fntv", "desktop"]) == 2
    assert helper.main(["fntv"]) == 2
    assert not helper.marker.exists()


def test_extra_args_and_special_chars_rejected(helper):
    _only_root(helper)
    assert helper.main(["fntv", "desktop", "start", "extra"]) == 2
    assert helper.main(["fntv", "desktop", "st;art"]) == 2
    assert helper.main(["fntv", "desktop", "$(id)"]) == 2
    assert not helper.marker.exists()


def test_enum_checked_before_action(helper, monkeypatch):
    _only_root(helper)
    monkeypatch.setattr(helper, "run", lambda *a, **k: (0, b""))
    assert helper.main(["fntv", "desktop", "kill"]) == 2
    assert helper.main(["fntv", "hw", "rm"]) == 2
    assert helper.main(["fntv", "autostart", "maybe"]) == 2


# ---------------------------------------------------------------- 2. 投递文件

def test_display_mode_must_be_legal(helper):
    _only_root(helper)
    open(os.path.join(helper.SPOOL_DIR, "display.mode"), "w").write("../etc")
    assert helper.main(["fntv", "display-set", "saved"]) == 2
    assert not helper.marker.exists()


def test_app_pkg_must_be_legal(helper):
    _only_root(helper)
    open(os.path.join(helper.SPOOL_DIR, "app.pkg"), "w").write("../../etc")
    assert helper.main(["fntv", "app-start", "saved"]) == 2
    assert not helper.marker.exists()


def test_display_mode_spool_executes_once(helper):
    _only_root(helper)
    open(os.path.join(helper.SPOOL_DIR, "display.mode"), "w").write("1920x1080@60")
    assert helper.main(["fntv", "display-set", "saved"]) == 0
    assert "display-apply 1920x1080@60" in helper.marker.read_text()


# ---------------------------------------------------------------- 3. 静态约束

def test_helper_has_no_shell_sink():
    src = open(HELPER_PATH, encoding="utf-8").read()
    for bad in ("shell=True", "os.system", "eval(", "os.exec", "popen("):
        assert bad not in src, "helper 出现危险调用：%s" % bad
    # 设计约束第 3 条：动作一律「固定单元 or 固定参数子命令」，不拼命令串。
    # 2.7.94 收编 act_rekick 前，这里是全文件唯一一处拼 shell 串；内容是
    # 常量、无用户输入，但规矩是自己定的，静态断言把它钉住。注释与 docstring
    # 里回顾历史的字样不算——只看真正会被执行的代码（tokenize 掉 STRING/COMMENT）。
    import io
    import tokenize
    code = ""
    for tok in tokenize.tokenize(io.BytesIO(src.encode("utf-8")).readline):
        if tok.type in (tokenize.COMMENT, tokenize.STRING):
            continue
        code += tok.string
    assert "/bin/sh" not in code, "helper 出现 shell 执行通道"
    assert '"-c"' not in code, "helper 出现 -c 拼串参数"



def test_panel_user_gets_dri_groups_and_traversable_parent():
    """面板用户必须进 render/video 组，且能穿越到自己的 HOME。"""
    setup = open(os.path.join(ROOT, "cmd", "privileged_setup.sh"),
                 encoding="utf-8").read()
    assert "audio OfficialAppUsers video render" in setup
    assert "install -d -m 0751 -o root -g root /var/lib/fnos-desktop" in setup


def test_no_sudoers_whitelist_remains():
    """2.7.83：提权只走 fntv-privd 守护进程，仓库里不再有 sudoers 白名单。

    旧版把面板用户能调的 root 动作逐条写进 /etc/sudoers.d/fnos-desktop。那份
    名单本身就是「点状提权」：面板进程被攻破，等于拿到名单上的全部 root 动作。
    现在安装器只保留一个动作——把旧文件删掉。
    """
    assert not os.path.exists(os.path.join(PKG_DIR, "fnos-desktop.sudoers"))
    setup = open(os.path.join(ROOT, "cmd", "privileged_setup.sh"),
                 encoding="utf-8").read()
    assert "rm -f /etc/sudoers.d/fnos-desktop" in setup
    # 安装器不该再往 sudoers 里写任何授权行
    assert "ALL=(root) NOPASSWD" not in setup


# ---------------------------------------------------------------- 4. 单元文件

def _render(text):
    repl = {"@@PY@@": "/usr/bin/python3",
            "@@PANEL_USER@@": "fnos-desktop",
            "@@PANEL_GROUP@@": "fnos-desktop",
            "@@PANEL@@": "/var/apps/fnos-desktop/target/server/panel.py",
            "@@HOME@@": "/var/lib/fnos-desktop/home",
            "@@USERTOKDIR@@": "/home/u/.config/fnos-tv",
            "@@ETC@@": "/usr/local/apps/@appconf/fnos-desktop",
            "@@VAR@@": "/usr/local/apps/@appdata/fnos-desktop",
            "@@DEST@@": "/var/apps/fnos-desktop/target"}
    for k, v in repl.items():
        text = text.replace(k, v)
    return text


@pytest.mark.parametrize("unit", os.listdir(PKG_DIR))
def test_units_render_without_placeholder(unit):
    if not unit.endswith(".service"):
        return
    text = _render(open(os.path.join(PKG_DIR, unit), encoding="utf-8").read())
    assert "@@" not in text, "%s 有未替换占位符" % unit
    assert "ExecStart=" in text, "%s 缺失 ExecStart" % unit


def test_panel_unit_is_unprivileged():
    text = open(os.path.join(PKG_DIR, "fnos-desktop-panel.service"),
                encoding="utf-8").read()
    assert "User=fnos-desktop" in text and "Group=fnos-desktop" in text
    # 只看真配置行：注释里写着「为什么不能开」，那不叫开了
    body = "\n".join(ln for ln in text.splitlines()
                     if not ln.lstrip().startswith("#"))
    # 这三项都会隐式置 NoNewPrivileges 或收掉换 uid 的能力，面板要经特权服务
    # 干活，一条都不能开（见单元文件里的逐条说明）
    assert "NoNewPrivileges=yes" not in body
    assert "RestrictSUIDSGID=yes" not in body
    assert "ProtectKernelTunables=yes" not in body
    assert "CapabilityBoundingSet=" not in body


# ---------------------------------------------------------------- 5. 面板行为

def test_panel_refuses_root(panel_mod):
    if os.geteuid() != 0:
        pytest.skip("只在 root 下有意义")

    class A:
        port = 18200

    assert panel_mod.cmd_serve(A()) == 2


def test_autostart_goes_through_helper(panel_mod, monkeypatch):
    calls = []
    monkeypatch.setattr(panel_mod, "am_root", lambda: False)
    monkeypatch.setattr(panel_mod, "helper",
                        lambda *a, **k: (calls.append(a), (0, ""))[1])
    assert panel_mod.apply_autostart("1") is True
    assert calls and calls[0][0] == "autostart" and calls[0][1] == "on"


def test_install_goes_through_helper(panel_mod, monkeypatch):
    seen = {}

    class P:
        pid = 4321

    def fake_spawn(root_args, helper_args, log_path):
        seen["root"] = root_args
        seen["helper"] = helper_args
        return P()

    monkeypatch.setattr(panel_mod, "am_root", lambda: False)
    monkeypatch.setattr(panel_mod, "_spawn_priv_task", fake_spawn)
    monkeypatch.setattr(panel_mod, "set_state", lambda *a, **k: None)
    ok, err = panel_mod.start_install_async()
    assert ok, err
    assert seen["helper"] == ["install"]
    assert seen["root"] == ["install-now"]


def test_display_write_uses_spool(panel_mod, monkeypatch):
    seen = {}
    monkeypatch.setattr(panel_mod, "am_root", lambda: False)
    monkeypatch.setattr(panel_mod, "spool_write",
                        lambda name, val, mode=0o600: seen.setdefault("name", name) or "/run/fntv/x")
    monkeypatch.setattr(panel_mod, "helper",
                        lambda *a, **k: (0, json.dumps({"ok": True})))
    got = panel_mod.display_apply("1920x1080@50")
    assert seen["name"] == "display.mode" and got.get("ok")


# ---------------------------------------------------------------- 6. 合规（无内部数据库）

def test_no_internal_database_access(panel_mod):
    for name in ("DB_PASS_FILE", "DB_ROLE", "_psql", "_entry_rows",
                 "_apply_gateway_entry", "_gateway_selfheal"):
        assert not hasattr(panel_mod, name), name



def test_spool_file_is_0600(panel_mod, tmp_path):
    panel_mod.SPOOL_DIR = str(tmp_path / "spool")
    path = panel_mod.spool_write("app.pkg", "fnos-desktop")
    assert path and stat.S_IMODE(os.stat(path).st_mode) == 0o600


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
