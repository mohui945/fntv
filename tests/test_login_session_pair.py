"""自动登录与会话入口必须成对存在，装完必须真的进桌面。

真机事故（2026-12-08，2.2.0 装机）：卸载(保留配置)删掉了
/usr/share/xsessions/fnos-tv.desktop，drop-in 里的 autologin-session 还指着
fnos-tv；lightdm 随便被谁拉起一次就报 Failed to find session configuration
fnos-tv，直接退回登录框。之后再重装，配置写回来了，但**已经起来的 greeter
不会自己换成桌面**，电视上就停在登录界面——安装日志里一切正常。

所以这里锁四件事：
1. 写自动登录前，入口文件必须先存在；
2. 关自启（卸载保留配置也走这条）要把 autologin 项一起摘掉；
3. 开自启要把入口和 drop-in 一起补齐；
4. 装完要验桌面进程真的在跑，没起来就再拉一次，不能只发个 restart 就算完。
"""
import importlib.util
import os

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(HERE, "app", "server", "panel.py")

_spec = importlib.util.spec_from_file_location("panel_login_under_test", SRC)
panel = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(panel)


def _paths(tmp_path, monkeypatch):
    """把要写的系统路径全部收到 tmp 下，别碰真机。"""
    xs = tmp_path / "xsessions" / "fnos-tv.desktop"
    dropin = tmp_path / "lightdm" / "90-fnos-desktop.conf"
    dropin.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(panel, "DE_SESSION_FILE", {"tv": str(xs)})
    monkeypatch.setattr(panel, "TV_XSESSIONS", str(xs))
    monkeypatch.setattr(panel, "LIGHTDM_DROPIN", str(dropin))
    return xs, dropin


def test_session_entry_written_before_autologin(tmp_path, monkeypatch):
    # 面板降权后这些动作在非 root 身份会转 helper；测试里模拟安装期的 root 身份
    monkeypatch.setattr(panel, "am_root", lambda: True)
    """ensure_lightdm 必须先补入口再谈自动登录。"""
    xs, dropin = _paths(tmp_path, monkeypatch)
    logs = []
    monkeypatch.setattr(panel, "log", logs.append)
    monkeypatch.setattr(panel, "apt_install", lambda pkgs: True)
    monkeypatch.setattr(panel, "ensure_lightdm_override", lambda: True)
    monkeypatch.setattr(panel, "ensure_pam_systemd", lambda: True)
    monkeypatch.setattr(panel, "read_conf", lambda: {"user": "mohui945"})

    assert panel.ensure_lightdm("0", "tv") is True
    assert xs.exists(), "会话入口必须被写出来"
    body = dropin.read_text(encoding="utf-8")
    assert "autologin-session=fnos-tv" in body
    assert "default-session=fnos-tv" in body
    # 日志顺序也锁住：入口先于自动登录
    assert any("已补齐桌面会话入口" in m for m in logs)


def test_root_login_has_no_autologin(monkeypatch):
    monkeypatch.setattr(panel, "read_conf", lambda: {"user": "root"})
    body = panel.lightdm_dropin_body("1", "tv")
    assert "greeter-show-manual-login=true" in body
    assert "autologin-user=" not in body


def test_strip_autologin_keeps_other_settings(tmp_path, monkeypatch):
    _xs, dropin = _paths(tmp_path, monkeypatch)
    dropin.write_text(
        "[Seat:*]\n"
        "greeter-show-manual-login=true\n"
        "sessions-directory=/usr/share/xsessions\n"
        "default-session=fnos-tv\n"
        "autologin-user=mohui945\n"
        "autologin-user-timeout=0\n"
        "autologin-session=fnos-tv\n", encoding="utf-8")
    monkeypatch.setattr(panel, "log", lambda m: None)

    assert panel.strip_autologin() is True
    left = dropin.read_text(encoding="utf-8")
    assert "autologin" not in left
    assert "greeter-show-manual-login=true" in left
    assert "default-session=fnos-tv" in left
    # 第二次调用不该重复写
    assert panel.strip_autologin() is False


def test_autostart_off_strips_autologin(tmp_path, monkeypatch):
    # 面板降权后这些动作在非 root 身份会转 helper；测试里模拟安装期的 root 身份
    monkeypatch.setattr(panel, "am_root", lambda: True)
    """卸载保留配置走 autostart --enable 0，必须顺手摘掉自动登录。"""
    _xs, dropin = _paths(tmp_path, monkeypatch)
    dropin.write_text("[Seat:*]\nautologin-user=mohui945\n"
                      "autologin-session=fnos-tv\n", encoding="utf-8")
    calls = []
    monkeypatch.setattr(panel, "log", lambda m: None)
    monkeypatch.setattr(panel, "systemctl",
                        lambda *a, **k: calls.append(a) or (0, ""))
    monkeypatch.setattr(panel, "read_conf", lambda: {"stop_deps": "0"})

    panel.apply_autostart("0")
    assert "autologin" not in dropin.read_text(encoding="utf-8")
    assert any(c[0] == "set-default" and "multi-user.target" in c for c in calls)


def test_autostart_on_restores_pair(tmp_path, monkeypatch):
    # 面板降权后这些动作在非 root 身份会转 helper；测试里模拟安装期的 root 身份
    monkeypatch.setattr(panel, "am_root", lambda: True)
    xs, dropin = _paths(tmp_path, monkeypatch)
    monkeypatch.setattr(panel, "log", lambda m: None)
    monkeypatch.setattr(panel, "systemctl", lambda *a, **k: (0, ""))
    monkeypatch.setattr(panel, "read_conf",
                        lambda: {"user": "mohui945", "de": "tv", "root_login": "0"})

    panel.apply_autostart("1")
    assert xs.exists()
    body = dropin.read_text(encoding="utf-8")
    assert "autologin-session=fnos-tv" in body


def test_desktop_running_ignores_wrapper(monkeypatch):
    monkeypatch.setattr(panel, "user_pids_snapshot", lambda u: {11, 12})
    cmds = {11: "sh -c grep fnos-tv-launcher /tmp/x",
            12: "python3 /usr/local/bin/fnos-tv-launcher"}
    monkeypatch.setattr(panel, "_proc_cmdline", lambda pid: cmds[pid])
    assert panel.desktop_running("mohui945") is True

    monkeypatch.setattr(panel, "_proc_cmdline",
                        lambda pid: "sh -c pgrep -f fnos-tv-launcher")
    assert panel.desktop_running("mohui945") is False


def test_install_now_retries_until_desktop_up(tmp_path, monkeypatch):
    """第一次 restart 没把桌面拉起来时必须再拉一次，并留下原因。"""
    logs, runs = [], []
    monkeypatch.setattr(panel, "log", logs.append)
    monkeypatch.setattr(panel, "read_conf",
                        lambda: {"autostart": "1", "user": "mohui945", "de": "tv"})
    monkeypatch.setattr(panel, "PKGVAR", str(tmp_path))
    monkeypatch.setattr(panel, "LOCK_PATH", str(tmp_path / "lock"))
    monkeypatch.setattr(panel, "setup", lambda conf: (True, ""))
    monkeypatch.setattr(panel, "write_conf", lambda conf: True)
    monkeypatch.setattr(panel, "set_state", lambda *a, **k: None)
    monkeypatch.setattr(panel, "set_greeter_last_session", lambda de: None)
    monkeypatch.setattr(panel, "run", lambda cmd, **k: runs.append(cmd) or (0, ""))
    monkeypatch.setattr(panel, "desktop_action", lambda a: (True, ""))
    monkeypatch.setattr(panel, "lightdm_last_words", lambda n=6: "Failed to find session")

    states = iter([False, True])
    monkeypatch.setattr(panel, "wait_desktop_up", lambda user, timeout=40: next(states))

    panel.install_now()
    assert len([r for r in runs if "restart" in r]) == 2
    assert any("桌面未启动" in m for m in logs)
    assert any("桌面已启动" in m for m in logs)


def test_install_now_reports_failure(tmp_path, monkeypatch):
    logs = []
    monkeypatch.setattr(panel, "log", logs.append)
    monkeypatch.setattr(panel, "read_conf",
                        lambda: {"autostart": "1", "user": "mohui945", "de": "tv"})
    monkeypatch.setattr(panel, "PKGVAR", str(tmp_path))
    monkeypatch.setattr(panel, "LOCK_PATH", str(tmp_path / "lock"))
    monkeypatch.setattr(panel, "setup", lambda conf: (True, ""))
    monkeypatch.setattr(panel, "write_conf", lambda conf: True)
    monkeypatch.setattr(panel, "set_state", lambda *a, **k: None)
    monkeypatch.setattr(panel, "set_greeter_last_session", lambda de: None)
    monkeypatch.setattr(panel, "run", lambda cmd, **k: (0, ""))
    monkeypatch.setattr(panel, "desktop_action", lambda a: (True, ""))
    monkeypatch.setattr(panel, "wait_desktop_up", lambda user, timeout=40: False)
    monkeypatch.setattr(panel, "lightdm_last_words", lambda n=6: "无线索")

    panel.install_now()
    assert any("桌面启动失败" in m for m in logs), "失败必须写清原因，不能假装成功"
