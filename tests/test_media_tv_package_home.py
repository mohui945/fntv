import pathlib, sys
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app" / "server"))
import panel


def _fake_package_user(monkeypatch, home):
    monkeypatch.setattr(panel, "read_conf", lambda: {"user": panel.BUNDLE_USER})
    monkeypatch.setattr(panel, "user_home",
                        lambda u: str(home) if u == panel.BUNDLE_USER else "/home/" + u)


def test_media_tv_config_uses_package_apphome(tmp_path, monkeypatch):
    home = tmp_path / "apphome"
    cfg_dir = home / ".config" / "fn-media-tv"
    cfg_dir.mkdir(parents=True)
    cfg = cfg_dir / "config.json"
    cfg.write_text('{"server":"http://nas:5666","username":"u"}', encoding="utf-8")
    _fake_package_user(monkeypatch, home)
    path, user = panel.media_tv_config_path()
    assert user == panel.BUNDLE_USER
    assert path == str(cfg)
    info = panel.media_tv_public()
    assert info["server"] == "http://nas:5666"
    assert info["path"] == str(cfg)


def test_media_tv_config_creates_in_package_apphome(tmp_path, monkeypatch):
    home = tmp_path / "apphome"
    home.mkdir()
    _fake_package_user(monkeypatch, home)
    path, user = panel.media_tv_config_path(create=True)
    assert user == panel.BUNDLE_USER
    assert path == str(home / ".config" / "fn-media-tv" / "config.json")


def test_music_tv_config_info_uses_package_apphome(tmp_path, monkeypatch):
    home = tmp_path / "apphome"
    music_dir = home / ".config" / "fn-music-tv"
    music_dir.mkdir(parents=True)
    cfg = music_dir / "config.json"
    cfg.write_text("{}", encoding="utf-8")
    _fake_package_user(monkeypatch, home)
    user, got_home, path = panel.music_tv_config_info()
    assert (user, got_home, path) == (panel.BUNDLE_USER, str(home), str(cfg))
