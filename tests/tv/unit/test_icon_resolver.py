"""图标解析：必须优先用应用自带的 ICON.PNG，而不是应用中心生成的 256 占位图。"""
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "app" / "server"))


def panelmod():
    import panel
    return panel


def test_builtin_pkg_mapping():
    mod = panelmod()
    assert mod.app_pkg_for_entry({"name": "影视", "url": "{nas}/v/"}) == "trim.media"
    assert mod.app_pkg_for_entry({"name": "相册", "url": "{nas}/p/"}) == "trim.photos"


def test_thirdparty_pkg_from_url():
    mod = panelmod()
    entry = {"name": "节点小宝远程助手", "url": "{nas}/cgi/ThirdParty/owjdxb/index.cgi"}
    assert mod.app_pkg_for_entry(entry) == "owjdxb"


def test_native_pkg_from_cmd():
    mod = panelmod()
    entry = {"name": "红果TV", "type": "native",
             "cmd": "/vol1/@appcenter/hongguotv/bin/fn-hongguo-tv-run"}
    assert mod.app_pkg_for_entry(entry) == "hongguotv"


def test_icon_prefers_icon_png_over_256(tmp_path, monkeypatch):
    mod = panelmod()
    base = tmp_path / "trim.media"
    base.mkdir()
    (base / "ICON.PNG").write_bytes(b"REAL")
    (base / "ICON_256.PNG").write_bytes(b"PLACEHOLDER")
    monkeypatch.setattr(mod, "APP_PKG_ROOT", str(tmp_path))
    assert mod.app_pkg_icon("trim.media").endswith("ICON.PNG")


def test_refresh_uses_override_asset(tmp_path, monkeypatch):
    mod = panelmod()
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "hongguo.png").write_bytes(b"PNG")
    monkeypatch.setattr(mod, "TV_ASSETS_DIR", str(assets))
    entry = {"name": "红果TV", "type": "native",
             "cmd": "/vol1/@appcenter/hongguotv/bin/run", "icon": "app_x.png"}
    assert mod.refresh_entry_icon(entry) is True
    assert entry["icon"] == "hongguo.png"