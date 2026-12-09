"""icon 字段校验：不存在的文件名不能留着（否则电视永远是占位方块）。"""
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "app" / "server"))


# 图标落地会做魔数校验（image_file_ok），b"PNG" 三个字节不是合法图片，
# 夹具必须给一个像样的 PNG 头，否则测的是「拒绝坏文件」而不是被测逻辑。
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 56


def panelmod():
    import panel
    return panel


def test_existing_icon_kept(tmp_path, monkeypatch):
    mod = panelmod()
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "hongguo.png").write_bytes(PNG)
    monkeypatch.setattr(mod, "TV_ASSETS_DIR", str(assets))
    entry = {"name": "红果TV", "type": "native", "icon": "hongguo.png"}
    mod.resolve_icon_field(entry)
    assert entry["icon"] == "hongguo.png"


def test_missing_icon_with_pkg_fallback(tmp_path, monkeypatch):
    mod = panelmod()
    assets = tmp_path / "assets"
    assets.mkdir()
    pkg = tmp_path / "pkgs"
    (pkg / "hongguotv").mkdir(parents=True)
    (pkg / "hongguotv" / "ICON_256.PNG").write_bytes(PNG)
    monkeypatch.setattr(mod, "TV_ASSETS_DIR", str(assets))
    monkeypatch.setattr(mod, "APP_PKG_ROOT", str(pkg))
    entry = {"name": "红果TV", "type": "native",
             "cmd": "/vol1/@appcenter/hongguotv/bin/run",
             "icon": "nope.png"}
    mod.resolve_icon_field(entry)
    assert entry["icon"].startswith("app_")
    assert (assets / entry["icon"]).is_file()


def test_missing_icon_without_source_removed(tmp_path, monkeypatch):
    mod = panelmod()
    assets = tmp_path / "assets"
    assets.mkdir()
    monkeypatch.setattr(mod, "TV_ASSETS_DIR", str(assets))
    monkeypatch.setattr(mod, "APP_PKG_ROOT", str(tmp_path / "empty"))
    entry = {"name": "X", "type": "native", "cmd": "/usr/local/bin/x",
             "icon": "ghost.png"}
    mod.resolve_icon_field(entry)
    assert "icon" not in entry
