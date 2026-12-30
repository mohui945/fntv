import importlib.util
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_uninstall_module():
    path = os.path.join(ROOT, "app", "server", "fnos_tv_uninstall.py")
    spec = importlib.util.spec_from_file_location("fnos_tv_uninstall_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_process_matcher_targets_our_children_but_not_hongguo():
    mod = _load_uninstall_module()
    appdest = "/vol1/@appcenter/fnos-desktop"
    home = "/vol1/@apphome/fnos-desktop"
    assert mod._is_our_command("/vol1/@appcenter/fnos-desktop/vendor/libexec/pulseaudio --daemonize=yes", appdest, home)
    assert mod._is_our_command("/usr/local/bin/fnos-tv-launcher", appdest, home)
    assert mod._is_our_command("python3 /usr/local/bin/fnos-tv-wake-word.py", appdest, home)
    assert mod._is_our_command("pactl subscribe", appdest, home)
    assert mod._is_our_command("/usr/bin/udevadm monitor --kernel --subsystem-match=drm --subsystem-match=sound", appdest, home)
    assert mod._is_our_command("head -c 4 /dev/dri/renderD128", appdest, home)
    assert not mod._is_our_command("python3 /vol1/@appcenter/hongguotv/app/webconfig.py --port 18632", appdest, home)
    assert not mod._is_our_command("node /vol1/@appcenter/hongguotv/bridge/index.mjs", appdest, home)
    assert not mod._is_our_command("/usr/bin/other-service", appdest, home)


def test_uninstall_callback_cleans_app_data_and_preserves_hongguo(tmp_path):
    home = tmp_path / "home" / "fnos-desktop"
    var = tmp_path / "appdata" / "fnos-desktop"
    (home / ".config" / "fn-media-tv").mkdir(parents=True)
    (home / ".config" / "fn-media-tv" / "config.json").write_text("{}", encoding="utf-8")
    (home / ".config" / "fn-music-tv").mkdir(parents=True)
    (home / ".config" / "fn-music-tv" / "library.json").write_text("{}", encoding="utf-8")
    (home / ".config" / "fn-hongguo-tv").mkdir(parents=True)
    hk1 = home / ".config" / "fn-hongguo-tv" / "favorites.json"
    hk1.write_text('{"keep": true}', encoding="utf-8")
    (home / ".local" / "share" / "fnos-tv").mkdir(parents=True)
    (home / ".local" / "share" / "fnos-tv" / "profile").write_text("x", encoding="utf-8")
    (home / ".local" / "state" / "fnos-tv").mkdir(parents=True)
    (home / ".local" / "state" / "fnos-tv" / "token").write_text("x", encoding="utf-8")
    (home / ".local" / "share" / "fn-hongguo-tv").mkdir(parents=True)
    hk2 = home / ".local" / "share" / "fn-hongguo-tv" / "history.json"
    hk2.write_text('{"keep": true}', encoding="utf-8")
    (home / ".cache" / "mesa").mkdir(parents=True)
    (home / ".cache" / "mesa" / "cache").write_text("x", encoding="utf-8")
    (home / "tv-v257.png").write_text("x", encoding="utf-8")
    (var / "runtime" / "logs").mkdir(parents=True)
    (var / "runtime" / "logs" / "desktop.log").write_text("x", encoding="utf-8")
    (var / "panel.log").write_text("x", encoding="utf-8")
    conf = tmp_path / "appconf" / "fnos-desktop"
    (conf / "nested").mkdir(parents=True)
    (conf / "desktop.conf").write_text("autostart=1\n", encoding="utf-8")
    (conf / "live_source.json").write_text("{}", encoding="utf-8")
    (conf / "ai_gateway.json").write_text("{}", encoding="utf-8")
    (conf / "nested" / "x").write_text("x", encoding="utf-8")
    conf_link = tmp_path / "etc_link"
    conf_link.symlink_to(conf, target_is_directory=True)
    env = dict(os.environ)
    env["FNTV_UNINSTALL_HOME"] = str(home)
    env["FNTV_UNINSTALL_VAR"] = str(var)
    env["FNTV_UNINSTALL_CONF"] = str(conf_link)
    env["wizard_action"] = "clean"
    r = subprocess.run(["bash", os.path.join(ROOT, "cmd", "uninstall_callback")],
                       env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert list(var.iterdir()) == []
    assert conf.is_dir() and list(conf.iterdir()) == []
    assert hk1.read_text(encoding="utf-8") == '{"keep": true}'
    assert hk2.read_text(encoding="utf-8") == '{"keep": true}'
    assert not (home / ".config" / "fn-media-tv").exists()
    assert not (home / ".config" / "fn-music-tv").exists()
    assert not (home / ".local" / "share" / "fnos-tv").exists()
    assert not (home / ".local" / "state").exists()
    assert not (home / ".cache").exists()
    assert not (home / "tv-v257.png").exists()

def test_uninstall_callback_preserves_data_without_explicit_clean(tmp_path):
    """升级/覆盖安装不会展示卸载向导，wizard_action 为空时必须保留配置。"""
    home = tmp_path / "home" / "fnos-desktop"
    var = tmp_path / "appdata" / "fnos-desktop"
    conf = tmp_path / "appconf" / "fnos-desktop"
    files = {
        home / ".config" / "fn-media-tv" / "config.json": '{"server":"x"}',
        home / ".config" / "fn-music-tv" / "config.json": '{"token":"x"}',
        home / ".cache" / "fnos-tv-album" / "credentials.json": '{"password":"x"}',
        home / ".local" / "state" / "fnos-tv" / "remote-token": "x",
        var / "runtime" / "logs" / "desktop.log": "x",
        conf / "desktop.conf": "autostart=1\n",
    }
    for p, body in files.items():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
    for mode in (None, "keep"):
        env = dict(os.environ)
        env["FNTV_UNINSTALL_HOME"] = str(home)
        env["FNTV_UNINSTALL_VAR"] = str(var)
        env["FNTV_UNINSTALL_CONF"] = str(conf)
        env.pop("wizard_action", None)
        if mode is not None:
            env["wizard_action"] = mode
        r = subprocess.run(["bash", os.path.join(ROOT, "cmd", "uninstall_callback")],
                           env=env, capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        for p, body in files.items():
            assert p.read_text(encoding="utf-8") == body, p
