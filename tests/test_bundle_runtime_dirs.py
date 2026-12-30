"""包用户运行目录：全新安装也必须建出 /run/user/<uid>。

历史事故（2026-12-21，momo 全新安装 2.7.160）：ensure_runtime_dirs 只建了
runtime/run/user 目录，而 package_env 把 XDG_RUNTIME_DIR 设为
/run/user/<uid>、bwrap 再把 runtime/run/user 绑到 /run/user；新机没有旧版
残留的 <uid> 子目录，cage 执行 wl_display_add_socket_auto 时直接失败：
  Unable to open Wayland socket: Invalid argument
桌面起不来，面板也随之报“没检测到已接显示器的输出”。
"""
import importlib.util
import os
import stat

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(HERE, "app", "server", "fnos_tv_bundle.py")

_spec = importlib.util.spec_from_file_location("fnos_tv_bundle_under_test", SRC)
bundle = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bundle)


def test_ensure_runtime_dirs_creates_package_uid_runtime_dir(tmp_path):
    rt = str(tmp_path / "runtime")
    bundle.ensure_runtime_dirs(rt)
    uid_dir = os.path.join(rt, "run", "user", str(os.getuid()))
    assert os.path.isdir(uid_dir)
    assert stat.S_IMODE(os.stat(uid_dir).st_mode) == 0o700
    # package_env 给出的 XDG_RUNTIME_DIR 经 bwrap 绑定后正好落到这个目录
    env = bundle.package_env(
        str(tmp_path / "app"), str(tmp_path / "var"), str(tmp_path / "etc"),
        uid=os.getuid(), user=bundle.package_user().pw_name)
    assert env["XDG_RUNTIME_DIR"] == "/run/user/%d" % os.getuid()

def test_bwrap_binds_vendor_alsa_mixer_regardless_of_host_dir(tmp_path):
    """全新 fnOS 宿主没有 /usr/share/pulseaudio，也必须挂随包 profile-sets。

    包用户无权在宿主 /usr/share 下 mkdir，所以不能直接 --ro-bind 到新路径；
    用 tmpfs 盖住已存在的 /usr/share，再在 tmpfs 里建目录并挂 vendor。
    """
    app = tmp_path / "app"
    (app / "vendor" / "pulse" / "share" / "alsa-mixer" / "profile-sets").mkdir(parents=True)
    var = tmp_path / "var"
    argv = bundle.build_bwrap_argv(str(app), str(var))
    pairs = list(zip(argv, argv[1:], argv[2:]))
    assert ("--ro-bind", str(app / "vendor" / "pulse" / "share" / "alsa-mixer"),
            "/usr/share/pulseaudio/alsa-mixer") in pairs
    assert "--tmpfs" in argv and "/usr/share" in argv
    # 宿主 /usr/share 先保留到只读视图，其余子项用 symlink 还原
    assert ("--ro-bind", "/usr/share", "/usr/local/share/host-usr-share") in pairs
    symlinks = [(argv[i + 1], argv[i + 2])
                for i, a in enumerate(argv) if a == "--symlink"]
    assert any(dst == "/usr/share/alsa" and
               src.startswith("/usr/local/share/host-usr-share/")
               for src, dst in symlinks)
    assert not any(dst == "/usr/share/pulseaudio" for _src, dst in symlinks)


def test_package_env_allows_software_renderer_without_forcing_pixman(tmp_path):
    """虚拟机/无 GPU 主机上 EGL 报软件渲染时不能卡死；真机仍优先 GLES2。"""
    env = bundle.package_env(
        str(tmp_path / "app"), str(tmp_path / "var"), str(tmp_path / "etc"),
        uid=os.getuid(), user=bundle.package_user().pw_name)
    assert env["WLR_RENDERER"] == "gles2"
    assert env["WLR_RENDERER_ALLOW_SOFTWARE"] == "1"


def test_desktop_running_requires_session_ready_when_marked(tmp_path):
    rt = str(tmp_path / "runtime")
    os.makedirs(bundle.control_dir(rt), exist_ok=True)
    state_file = bundle.desktop_state_file(rt)
    import json
    with open(state_file, "w", encoding="utf-8") as fh:
        json.dump({"running": False, "pid": os.getpid(),
                   "error": "cage 渲染器初始化失败"}, fh)
    assert bundle.desktop_running(rt) is False
    with open(state_file, "w", encoding="utf-8") as fh:
        json.dump({"running": True, "pid": os.getpid(),
                   "session_ready": False}, fh)
    assert bundle.desktop_running(rt) is False
    with open(state_file, "w", encoding="utf-8") as fh:
        json.dump({"running": True, "pid": os.getpid(),
                   "session_ready": True}, fh)
    assert bundle.desktop_running(rt) is True


def test_desktop_session_ready_uses_x11_socket(tmp_path):
    rt = str(tmp_path / "runtime")
    assert bundle.desktop_session_ready(rt) is False
    xdir = os.path.join(rt, "tmp", ".X11-unix")
    os.makedirs(xdir, exist_ok=True)
    open(os.path.join(xdir, "X0"), "w").close()
    assert bundle.desktop_session_ready(rt) is True


def test_stop_desktop_kills_bundled_pulseaudio_and_cleans_pulse_runtime(tmp_path):
    """随包 PulseAudio daemonize 后脱离 cage 进程组，关闭桌面必须一并停掉。

    修复前它 PPID=1 存活，面板的音频监听还会继续守着已关闭的桌面。
    """
    import signal
    import subprocess
    import sys
    rt = tmp_path / "runtime"
    (rt / "services").mkdir(parents=True)
    pulse_dir = rt / "run" / "user" / str(os.getuid()) / "pulse"
    pulse_dir.mkdir(parents=True)
    fake_app = tmp_path / "app"
    fake_bin = fake_app / "vendor" / "libexec" / "pulseaudio"
    fake_bin.parent.mkdir(parents=True)
    fake_bin.symlink_to("/bin/sleep")
    proc = subprocess.Popen(
        [str(fake_bin), "30"],
        start_new_session=True)
    try:
        (pulse_dir / "pid").write_text(str(proc.pid) + "\n", encoding="utf-8")
        (pulse_dir / "native").write_text("", encoding="utf-8")
        sup = bundle.Supervisor.__new__(bundle.Supervisor)
        sup.rt = str(rt)
        sup.uid = os.getuid()
        sup.appdest = "/vol1/@appcenter/fnos-desktop"
        sup.desktop_proc = None
        sup.desktop_ready_state = False
        sup.desktop_renderer = "gles2"
        sup.log = lambda _m: None
        sup._stop_desktop()
        assert proc.wait(timeout=3) == -signal.SIGTERM
        assert not (pulse_dir / "pid").exists()
        assert not (pulse_dir / "native").exists()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=3)


def test_desktop_ready_timeout_tolerates_cold_boot():
    """冷启动面板/宿主可能要三十多秒才起来，25 秒超时太短。"""
    assert bundle._DESKTOP_READY_TIMEOUT >= 60.0


def test_desktop_cold_boot_timeout_keeps_retry_possible(tmp_path):
    rt = tmp_path / "runtime"
    (rt / "logs").mkdir(parents=True)
    (rt / "logs" / "desktop.log").write_text("", encoding="utf-8")
    sup = bundle.Supervisor.__new__(bundle.Supervisor)
    sup.rt = str(rt)
    sup.desktop_log_off = 0
    import time
    sup.desktop_started_at = time.time()
    assert sup._desktop_startup_failure() == ""
    sup.desktop_started_at = time.time() - bundle._DESKTOP_READY_TIMEOUT - 1
    assert sup._desktop_startup_failure() == "等待 Xwayland 就绪超时"


def test_desktop_startup_failure_detects_drm_master_permission(tmp_path):
    """旧 cage 未退出会抢着 DRM master；失败应快速识别而不是等满超时。"""
    rt = tmp_path / "runtime"
    (rt / "logs").mkdir(parents=True)
    (rt / "logs" / "desktop.log").write_text(
        "00:00:00.000 [ERROR] [libseat] Could not make device fd drm master: Permission denied\n",
        encoding="utf-8")
    sup = bundle.Supervisor.__new__(bundle.Supervisor)
    sup.rt = str(rt)
    sup.desktop_log_off = 0
    sup.desktop_started_at = 1.0
    reason = sup._desktop_startup_failure()
    assert "drm master" in reason


def test_stop_desktop_waits_for_entire_process_group(tmp_path):
    import subprocess
    rt = tmp_path / "runtime"
    (rt / "logs").mkdir(parents=True)
    proc = subprocess.Popen(["sh", "-c", "sleep 30 & wait"], start_new_session=True)
    try:
        sup = bundle.Supervisor.__new__(bundle.Supervisor)
        sup.rt = str(rt)
        sup.uid = os.getuid()
        sup.appdest = "/vol1/@appcenter/fnos-desktop"
        sup.desktop_proc = proc
        sup.desktop_ready_state = True
        sup.desktop_renderer = "gles2"
        sup.log = lambda _m: None
        sup._stop_desktop("test")
        assert proc.poll() is not None
        assert bundle._process_group_alive(proc.pid) is False
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=3)
