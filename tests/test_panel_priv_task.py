"""后台特权任务必须调 panel.py 的 CLI 入口，不能直接执行拆分出来的模块。

历史事故（2026-12-21，momo 2.7.160）：panel.py 拆出 panel_install.py 后，
_spawn_priv_task 仍用 __file__ 拼命令，root/包用户模式执行的是
panel_install.py hw-op install——它只有一堆函数定义、没有 __main__，Python
立刻退出，hw.state 随之变成「后台进程已退出」，驱动检测/安装按钮点了没有任何动作。
"""
import importlib.util
import os
import types

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(HERE, "app", "server", "panel_install.py")


def test_spawn_priv_task_runs_panel_cli(tmp_path):
    spec = importlib.util.spec_from_file_location("panel_install_spawn_test", SRC)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    captured = {}

    class FakePopen:
        def __init__(self, cmd, **kw):
            captured["cmd"] = cmd
            captured["kw"] = kw
            self.pid = 4242

    fake_p = types.SimpleNamespace(
        os=os,
        am_root=lambda: False,
        PACKAGE_MODE=True,
        _python_exe=lambda: "/usr/bin/python3",
        _rotate_if_big=lambda *a, **k: None,
        subprocess=types.SimpleNamespace(Popen=FakePopen,
                                         STDOUT=None, DEVNULL=None),
    )
    mod._P = fake_p
    proc = mod._spawn_priv_task(["hw-op", "install"], ["hw", "install"],
                                str(tmp_path / "raw.log"))
    assert proc.pid == 4242
    cmd = captured["cmd"]
    assert cmd[0] == "/usr/bin/python3"
    assert cmd[1] == os.path.join(HERE, "app", "server", "panel.py"), cmd
    assert cmd[2:] == ["hw-op", "install"]