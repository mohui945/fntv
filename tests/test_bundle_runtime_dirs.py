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
