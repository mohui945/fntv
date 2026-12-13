"""initramfs 重建不许再挡安装队列。

真机 2026-12-11：2.7.22 首次装主题，update-initramfs -u -k all 跑了 3 分
18 秒，整段时间算在「步骤 16 安装启动画面」里。后台安装队列一直占着，
用户紧接着发的 2.7.23 升级被「已有安装任务在运行」直接拒掉，那次还正好
把 lightdm 的 autologin 摘了 —— 屏幕停在登录框。

splash 只在下次开机生效，当场不等它没有任何副作用。这里锁住四件事：
重建走后台、安装路径不带 -R、后台任务自己持锁、主题内容变了才重建。
"""
import importlib.util
import os
import panel_source
import shutil

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PANEL = os.path.join(ROOT, "app", "server", "panel.py")

_spec = importlib.util.spec_from_file_location("panel_plymouth_async", PANEL)
panel = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(panel)


def _capture_run(monkeypatch, results=None):
    calls = []

    def fake_run(cmd, timeout=600, check=False, env=None):
        calls.append((cmd, timeout))
        if results is not None:
            return results(cmd)
        return 0, ""

    monkeypatch.setattr(panel, "run", fake_run)
    return calls


def test_spawn_prefers_systemd_run(monkeypatch):
    calls = _capture_run(monkeypatch)
    assert panel._spawn_plymouth_rebuild("测试") is True
    cmd = calls[0][0]
    assert cmd[0] == "systemd-run"
    assert "--unit=" + panel.PLYMOUTH_REBUILD_UNIT in cmd
    assert "--no-block" in cmd
    script = cmd[-1]
    assert "update-initramfs -u -k all" in script
    # 后台任务必须自己拿同一把锁，否则会和卸载脚本并发写 initrd
    assert "flock -w 1200 9" in script
    assert panel.PLYMOUTH_LOCK in script


def test_spawn_falls_back_to_background_process(monkeypatch):
    _capture_run(monkeypatch, results=lambda cmd: (1, "no systemd"))
    popened = []

    class FakeProc:
        pass

    def fake_popen(argv, **kw):
        popened.append((argv, kw))
        return FakeProc()

    monkeypatch.setattr(panel.subprocess, "Popen", fake_popen)
    assert panel._spawn_plymouth_rebuild() is True
    assert popened, "没有 systemd 时也要用后台进程，不能退回同步"
    assert popened[0][1].get("start_new_session") is True


def test_spawn_skips_when_unit_already_running(monkeypatch):
    """unit 名固定：上一次还在跑时 systemd 会拒掉第二次，别再叠一份进程。"""
    def fake_run(cmd, timeout=600, check=False, env=None):
        if cmd[0] == "systemd-run":
            return 1, ("Failed to start transient service unit: "
                       "Unit fnos-tv-plymouth-rebuild.service already exists.")
        return 0, ""

    monkeypatch.setattr(panel, "run", fake_run)
    popened = []
    monkeypatch.setattr(panel.subprocess, "Popen",
                        lambda *a, **k: popened.append(a))
    assert panel._spawn_plymouth_rebuild() is True
    assert not popened, "已经在重建了，不能再起一份排队"


def test_install_path_never_waits_for_rebuild(monkeypatch):
    """安装路径：只改配置，命令里不许出现 -R。"""
    calls = _capture_run(monkeypatch)
    assert panel._plymouth_set_theme("fnos-tv", rebuild=True,
                                     background=True) is True
    theme_cmd = calls[0][0]
    assert theme_cmd[:2] == ["plymouth-set-default-theme", "fnos-tv"]
    assert "-R" not in theme_cmd
    assert calls[1][0][0] == "systemd-run", "重建要交给后台"


def test_uninstall_path_still_rebuilds_sync(monkeypatch):
    """卸载要立刻把主题还回去，这里保留同步 -R。"""
    calls = _capture_run(monkeypatch)
    panel._plymouth_set_theme("original", rebuild=True)
    assert calls[0][0][:3] == ["plymouth-set-default-theme", "original", "-R"]


def test_ensure_theme_uses_background(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(panel, "ensure_plymouth_pkg", lambda: True)
    monkeypatch.setattr(panel, "plymouth_present", lambda: True)
    monkeypatch.setattr(panel, "_plymouth_busy", lambda: False)
    monkeypatch.setattr(panel, "deploy_plymouth_theme_files",
                        lambda: (True, True))
    monkeypatch.setattr(panel, "ensure_kernel_splash", lambda: True)
    monkeypatch.setattr(panel, "PLYMOUTH_QUIT_DROPIN",
                        str(tmp_path / "fnos-tv.conf"))
    monkeypatch.setattr(panel, "run", lambda *a, **kw: (0, ""))

    def fake_set(name, rebuild=None, background=False):
        seen["args"] = (name, rebuild, background)
        return True

    monkeypatch.setattr(panel, "_plymouth_set_theme", fake_set)
    assert panel.ensure_plymouth_theme() is True
    assert seen["args"] == ("fnos-tv", True, True)


def test_ensure_theme_does_not_wait_while_rebuild_running(monkeypatch):
    """2.7.26 真机：后台重建占着锁，同步 plymouth_lock 又把步骤 16 拖了 6 分钟。
    2.7.28 真机：干脆跳过把主题丢了（主题目录被卸载侧还原器删掉）。
    正确做法是当场只排一个后台补部署任务。"""
    called = []
    monkeypatch.setattr(panel, "ensure_plymouth_pkg", lambda: True)
    monkeypatch.setattr(panel, "plymouth_present", lambda: True)
    monkeypatch.setattr(panel, "_plymouth_busy", lambda: True)
    monkeypatch.setattr(panel, "deploy_plymouth_theme_files",
                        lambda: called.append("deploy") or (True, True))
    monkeypatch.setattr(panel, "_plymouth_set_theme",
                        lambda *a, **kw: called.append("set") or True)
    monkeypatch.setattr(panel, "_spawn_plymouth_apply",
                        lambda *a, **kw: called.append("apply") or True)
    monkeypatch.setattr(panel, "ensure_kernel_splash", lambda: True)
    assert panel.ensure_plymouth_theme() is True
    assert called == ["apply"], "锁被占时要排后台补部署，不能就地改也不能不管"


def test_plymouth_apply_command_restores_theme(monkeypatch):
    """后台补部署：持锁 → 部署主题 → 切主题并同步重建。"""
    order = []
    class _Lock:
        def close(self):
            order.append("unlock")
    monkeypatch.setattr(panel, "plymouth_lock",
                        lambda timeout=120: order.append("lock") or _Lock())
    monkeypatch.setattr(panel, "deploy_plymouth_theme_files",
                        lambda: order.append("deploy") or (True, True))
    monkeypatch.setattr(panel, "_plymouth_set_theme",
                        lambda name, rebuild=None, background=False:
                        order.append("set:%s" % rebuild) or True)
    monkeypatch.setattr(panel, "ensure_kernel_splash", lambda: True)
    assert panel.cmd_plymouth_apply() == 0
    assert order[:3] == ["lock", "deploy", "set:True"]
    assert order[-1] == "unlock"


def test_theme_stamp_detects_content_change(tmp_path):
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.mkdir()
    b.mkdir()
    (a / "logo.png").write_bytes(b"x" * 10)
    (b / "logo.png").write_bytes(b"x" * 10)
    os.utime(a / "logo.png", ns=(1, 1))
    os.utime(b / "logo.png", ns=(1, 1))
    assert panel._theme_stamp(str(a)) == panel._theme_stamp(str(b))

    (b / "logo.png").write_bytes(b"y" * 20)
    os.utime(b / "logo.png", ns=(1, 1))
    assert panel._theme_stamp(str(a)) != panel._theme_stamp(str(b)), \
        "换了图但文件名没变，也必须算变化"


def test_deploy_reports_changed_by_content(monkeypatch, tmp_path):
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    for d in (src, dst):
        d.mkdir()
        (d / "plymouthd.conf").write_text("x", encoding="utf-8")
        os.utime(d / "plymouthd.conf", ns=(5, 5))

    monkeypatch.setattr(panel, "APPDEST", str(tmp_path))
    monkeypatch.setattr(panel, "PLYMOUTH_THEME_DIR", str(dst))
    monkeypatch.setattr(panel, "PLYMOUTH_BAK", str(tmp_path / "bak"))
    # 包内资源放在 <APPDEST>/server/tv-assets/plymouth
    assets = tmp_path / "server" / "tv-assets" / "plymouth"
    shutil.copytree(src, assets)

    ok, changed = panel.deploy_plymouth_theme_files()
    assert ok is True
    assert changed is False, "内容一致就别重建 initramfs"

    (assets / "plymouthd.conf").write_text("yy", encoding="utf-8")
    os.utime(assets / "plymouthd.conf", ns=(9, 9))
    ok, changed = panel.deploy_plymouth_theme_files()
    assert ok is True
    assert changed is True
