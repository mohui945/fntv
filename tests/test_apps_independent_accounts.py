"""影视TV / 相册 / 音乐TV 各自登录，相册账号不串写其他应用（2.7.270）。"""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _read(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


def test_tab_uses_three_app_name_and_no_shared_warning():
    html = _read("app/server/panel_static.py")
    assert '<button class="tab" data-tab="media">影视 / 相册 / 音乐TV</button>' in html
    assert "所有应用共用" not in html
    assert "这些应用需要在面板里填 NAS 账号才能打开" not in html
    assert "tvWarn" not in html
    music_login = _read("app/native/music-tv/ui/pages/login.py")
    assert "影视 / 相册 / 音乐TV" in music_login
    assert "影视 / 音乐TV" not in music_login


def test_panel_save_does_not_sync_album_account_to_media_or_music():
    sys_src = _read("app/server/panel_routes_system.py")
    assert "sync_media_credentials" not in sys_src
    install_src = _read("app/server/panel_install.py")
    body = install_src[install_src.index("def _write_media_tv_user_config"):
                       install_src.index("def ensure_music_tv")]
    assert "nas_user" not in body and "nas_pass" not in body
    panel_src = _read("app/server/panel.py")
    assert "_write_media_tv_user_config(force=True)" not in panel_src
    assert "sync_media_config" not in panel_src


def test_no_cross_app_token_or_nas_cookie_injection_from_album_creds():
    for rel in ("app/server/fnos-tv-launcher.py",
                "app/www/album/server.py",
                "app/server/fnos_login.py"):
        assert "app_cookies" not in _read(rel), rel
    launcher = _read("app/server/fnos-tv-launcher.py")
    for name in ("_ensure_app_cookies", "_ensure_nas_cookie", "_check_invalid_token"):
        assert name not in launcher, name
    tv_routes = _read("app/server/panel_routes_tv.py")
    assert "has_credentials" not in tv_routes
