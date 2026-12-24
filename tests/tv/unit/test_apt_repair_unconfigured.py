"""装包链路：解包未配置的包必须先用 dpkg --configure 收尾，apt 不能顺手升级。

真机事故（laomi 2026-12-06）：apt-get install pulseaudio 被解析成「顺带升级
ffmpeg」，ffmpeg 想覆盖 fnOS trim 包自带的 /usr/bin/ffmpeg，dpkg 拒绝，整条
事务中止，pulseaudio 停在 iU（已解包未配置）→ 没有 /etc/pulse/default.pa →
服务拒启 → HDMI 无声，而面板一直显示「PulseAudio 已就绪」。
"""
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "app" / "server"))


def panelmod():
    import panel
    return panel


def test_pkg_unconfigured_states(monkeypatch):
    mod = panelmod()
    for abbrev, expect in {"iU": True, "iF": True, "iH": True, "it": True,
                           "ii": False, "un": False, "rc": False, "": False}.items():
        monkeypatch.setattr(mod, "dpkg_status_abbrev", lambda pkg, _s=abbrev: _s)
        assert mod.pkg_unconfigured("x") is expect, repr(abbrev)


def test_apt_install_configures_half_package_first(monkeypatch):
    mod = panelmod()
    calls = []
    monkeypatch.setattr(mod, "run", lambda cmd, timeout=600, check=False, env=None:
                        (calls.append(list(cmd)) or (0, "ok")))
    monkeypatch.setattr(mod, "_PKG_INTACT_CACHE", {})
    monkeypatch.setattr(mod, "LOG_PATH", "/dev/null")

    ready = {"pulseaudio": False}
    monkeypatch.setattr(mod, "pkg_installed", lambda pkg: ready["pulseaudio"])
    monkeypatch.setattr(mod, "pkg_unconfigured", lambda pkg: not ready["pulseaudio"])
    monkeypatch.setattr(mod, "dpkg_state_installed", lambda pkg: False)

    def fake_run(cmd, timeout=600, check=False, env=None):
        calls.append(list(cmd))
        if cmd[0] == "dpkg" and cmd[1] == "--configure":
            ready["pulseaudio"] = True      # configure 成功后包就绪
        return 0, "ok"

    monkeypatch.setattr(mod, "run", fake_run)
    assert mod.apt_install(["pulseaudio"]) is True

    # 第一条命令必须是 dpkg --configure，且没有惊动 apt
    assert calls[0][:2] == ["dpkg", "--configure"], calls
    assert not any(c[0] == "apt-get" for c in calls), calls


def test_apt_install_never_upgrades(monkeypatch):
    mod = panelmod()
    calls = []
    monkeypatch.setattr(mod, "_PKG_INTACT_CACHE", {})
    monkeypatch.setattr(mod, "LOG_PATH", "/dev/null")
    monkeypatch.setattr(mod, "pkg_unconfigured", lambda pkg: False)
    monkeypatch.setattr(mod, "dpkg_state_installed", lambda pkg: False)
    monkeypatch.setattr(mod, "pkg_installed", lambda pkg: False)
    monkeypatch.setattr(mod, "run", lambda cmd, timeout=600, check=False, env=None:
                        (calls.append(list(cmd)) or (0, "ok")))
    assert mod.apt_install(["alsa-utils"]) is True
    apt = [c for c in calls if c[0] == "apt-get"]
    assert apt, calls
    assert "--no-upgrade" in apt[0], apt[0]


def test_audio_ready_requires_default_pa(monkeypatch):
    mod = panelmod()
    monkeypatch.setattr(mod, "pkg_installed", lambda pkg: True)
    monkeypatch.setattr(mod, "pkg_unconfigured", lambda pkg: False)
    monkeypatch.setattr(mod.os.path, "exists", lambda p: False)
    assert mod.audio_ready() is False

    monkeypatch.setattr(mod.os.path, "exists", lambda p: True)
    assert mod.audio_ready() is True

    # 包停在 iU 时也算未就绪，不能绿着「已就绪」
    monkeypatch.setattr(mod, "pkg_unconfigured", lambda pkg: pkg == "pulseaudio")
    assert mod.audio_ready() is False


def test_find_file_conflicts_detects_trim_owned_ffmpeg(monkeypatch):
    mod = panelmod()
    monkeypatch.setattr(mod, "dpkg_state_installed", lambda pkg: True)
    monkeypatch.setattr(mod, "_path_owner",
                        lambda p: "trim" if p == "/usr/bin/ffmpeg"
                        else p.rsplit("/", 1)[-1])
    hits = mod.find_file_conflicts(["ffmpeg", "pulseaudio", "alsa-utils"])
    assert hits == [("ffmpeg", "trim")], hits


def test_hold_conflicts_marks_package(monkeypatch, tmp_path):
    mod = panelmod()
    calls = []
    monkeypatch.setattr(mod, "CONFLICT_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(mod, "CONFLICT_HOLD_LIST", str(tmp_path / "apt-held.txt"))
    monkeypatch.setattr(mod, "dpkg_state_installed", lambda pkg: True)
    monkeypatch.setattr(mod, "_path_owner",
                        lambda p: "trim" if p == "/usr/bin/ffmpeg"
                        else p.rsplit("/", 1)[-1])
    monkeypatch.setattr(mod, "run", lambda cmd, timeout=600, check=False, env=None:
                        (calls.append(list(cmd)) or (0, "")))
    monkeypatch.setattr(mod, "log", lambda msg: None)
    held = mod.hold_conflicts(["ffmpeg"])
    assert held == ["ffmpeg"], held
    assert ["apt-mark", "hold", "ffmpeg"] in calls
    assert (tmp_path / "apt-held.txt").read_text().strip() == "ffmpeg"


def test_release_stale_holds_releases_when_conflict_gone(monkeypatch, tmp_path):
    mod = panelmod()
    (tmp_path / "apt-held.txt").write_text("ffmpeg\n")
    monkeypatch.setattr(mod, "CONFLICT_HOLD_LIST", str(tmp_path / "apt-held.txt"))
    calls = []
    monkeypatch.setattr(mod, "run", lambda cmd, timeout=600, check=False, env=None:
                        (calls.append(list(cmd)) or (0, "")))
    monkeypatch.setattr(mod, "find_file_conflicts", lambda pkgs: [])
    monkeypatch.setattr(mod, "log", lambda msg: None)
    assert mod.release_stale_holds() == ["ffmpeg"]
    assert ["apt-mark", "unhold", "ffmpeg"] in calls
    assert (tmp_path / "apt-held.txt").read_text().strip() == ""
