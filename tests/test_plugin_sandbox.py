"""插件进程沙箱（审计 FNTV-16，2026-12-11）。

插件是第三方 Python 代码，起子进程时是桌面用户的身份。同 uid 能读 WebEngine
的 profile（面板登录 cookie）、~/.ssh、~/.git-credentials。bwrap 把这些目录
换成空 tmpfs，只留系统目录、插件代码和自己那份数据目录。

这里只测「参数拼得对」和「起进程时确实包上了」。真机上能不能跑由
sandbox_supported() 在运行时探一次，探不到就退回直跑并写日志。
"""
import importlib.util
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "app", "server")
sys.path.insert(0, SRC)


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(
        name, os.path.join(SRC, filename))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


H = _load("fnos_tv_plugin_host", "fnos_tv_plugin_host.py")


def _tmproot(tmp_path):
    root = tmp_path / "plugins"
    main = root / "probe" / "1.0.0" / "main.py"
    main.parent.mkdir(parents=True)
    main.write_text("print('hi')\n", encoding="utf-8")
    return root, str(main)


def test_sandbox_argv_hides_home_and_credentials(tmp_path, monkeypatch):
    monkeypatch.setattr(H, "sandbox_supported", lambda: True)
    root, main = _tmproot(tmp_path)
    data = str(tmp_path / "data")
    argv = H.sandbox_argv(["/usr/bin/python3", "-u", main], str(root), data)
    assert argv, "支持沙箱时应该给出包装后的命令"
    assert argv[0] == H.SANDBOX_BIN
    # /proc 自成一个（看不到桌面进程，也就不存在 /proc/<pid>/root 绕过）
    assert "--unshare-pid" in argv
    assert argv[argv.index("--proc") + 1] == "/proc"
    # 家目录与数据卷一律空 tmpfs
    for d in ("/home", "/root", "/var", "/vol1", "/vol2"):
        assert d in argv, "应该清空 %s" % d
        assert argv[argv.index(d) - 1] in ("--tmpfs", "--ro-bind",
                                           "--ro-bind-try"), d
    # 插件代码只读、自己的数据目录可写
    i = argv.index(str(root))
    assert argv[i - 1] in ("--ro-bind", "--ro-bind-try")
    j = argv.index(data)
    assert argv[j - 1] == "--bind"
    # 原命令原封不动接在 -- 后面
    assert argv[-4:] == ["--", "/usr/bin/python3", "-u", main]


def test_sandbox_mounts_empty_dirs_before_plugin_code(tmp_path, monkeypatch):
    """先清空再挂载：顺序反了 /var/lib/fnos-tv/plugins 会被 tmpfs 盖掉。"""
    monkeypatch.setattr(H, "sandbox_supported", lambda: True)
    root, main = _tmproot(tmp_path)
    argv = H.sandbox_argv(["/usr/bin/python3", "-u", main], str(root),
                          str(tmp_path / "data"))
    assert argv.index("/var") < argv.index(str(root))


def test_sandbox_keeps_dns_alive(tmp_path, monkeypatch):
    """/etc/resolv.conf 是符号链接，/run 清空后必须把目标挂回来。"""
    monkeypatch.setattr(H, "sandbox_supported", lambda: True)
    root, main = _tmproot(tmp_path)
    argv = H.sandbox_argv(["/usr/bin/python3", "-u", main], str(root),
                          str(tmp_path / "data"))
    if os.path.isdir("/run/resolvconf") or os.path.isdir("/run/systemd/resolve"):
        assert "/run/resolvconf" in argv or "/run/systemd/resolve" in argv


def test_sandbox_off_without_bwrap(tmp_path, monkeypatch):
    monkeypatch.setattr(H, "sandbox_supported", lambda: False)
    root, main = _tmproot(tmp_path)
    assert H.sandbox_argv(["/usr/bin/python3", "-u", main], str(root),
                          str(tmp_path / "data")) is None


def test_sandbox_creates_data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(H, "sandbox_supported", lambda: True)
    root, main = _tmproot(tmp_path)
    data = str(tmp_path / "deep" / "data")
    assert H.sandbox_argv(["/usr/bin/python3", "-u", main], str(root), data)
    assert os.path.isdir(data)


def test_sandbox_probe_is_cached(monkeypatch):
    calls = {"n": 0}

    class R(object):
        returncode = 0

    def fake_run(*a, **k):
        calls["n"] += 1
        return R()

    monkeypatch.setattr(H, "_SANDBOX_OK", None)
    # 换成真实存在的可执行文件，别去 monkeypatch os.path（那是全局的）
    monkeypatch.setattr(H, "SANDBOX_BIN", "/bin/true")
    monkeypatch.setattr(H.subprocess, "run", fake_run)
    assert H.sandbox_supported() is True
    assert H.sandbox_supported() is True
    assert calls["n"] == 1, "探测只该跑一次"
    monkeypatch.setattr(H, "_SANDBOX_OK", None)


def test_spawn_wraps_command(tmp_path, monkeypatch):
    """起插件时 Popen 的第一项必须是 bwrap，而不是 python。"""
    monkeypatch.setattr(H, "sandbox_supported", lambda: True)
    root, main = _tmproot(tmp_path)
    monkeypatch.setattr(H.P, "PLUGINS_ROOT", str(root))
    seen = {}

    def fake_popen(argv, **kw):
        seen["argv"] = list(argv)
        raise OSError("test-stop")

    monkeypatch.setattr(H.subprocess, "Popen", fake_popen)
    w = H.PluginWorker({"id": "probe", "version": "1.0.0",
                        "dir": str(root / "probe" / "1.0.0"),
                        "manifest": {"name": "probe", "tile": {}}},
                       cache_dir=str(tmp_path / "data"))
    assert w._spawn() is False            # 故意让 Popen 抛错，只看参数
    assert seen["argv"][0] == H.SANDBOX_BIN
    assert seen["argv"][-1] == main
    assert w.status == "error"


def test_spawn_refuses_without_sandbox(tmp_path, monkeypatch):
    """2.7.83 起：没有 bwrap 就拒绝运行，不退回直跑。"""
    monkeypatch.setattr(H, "sandbox_supported", lambda: False)
    root, main = _tmproot(tmp_path)
    monkeypatch.setattr(H.P, "PLUGINS_ROOT", str(root))
    called = {"n": 0}

    def fake_popen(argv, **kw):
        called["n"] += 1
        raise OSError("must not be called")

    monkeypatch.setattr(H.subprocess, "Popen", fake_popen)
    w = H.PluginWorker({"id": "probe", "version": "1.0.0",
                        "dir": str(root / "probe" / "1.0.0"),
                        "manifest": {"name": "probe", "tile": {}}},
                       cache_dir=str(tmp_path / "data"))
    assert w._spawn() is False
    assert called["n"] == 0, "没有沙箱时不该起进程"
    assert w.status == "error"
    assert "bwrap" in (w.error or "")
