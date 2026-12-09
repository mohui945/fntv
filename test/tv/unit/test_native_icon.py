"""原生入口图标：要从 /var/apps/<pkg>/ICON*.PNG 反查并补上。"""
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


def _make_pkg(root, pkg, icon_name="ICON_256.PNG"):
    base = root / pkg
    base.mkdir(parents=True)
    (base / icon_name).write_bytes(PNG)
    return base


def test_native_icon_source_found(tmp_path, monkeypatch):
    mod = panelmod()
    _make_pkg(tmp_path, "hongguotv")
    monkeypatch.setattr(mod, "APP_PKG_ROOT", str(tmp_path))
    entry = {"name": "红果TV", "type": "native",
             "cmd": "/vol1/@appcenter/hongguotv/bin/fn-hongguo-tv-run"}
    src = mod.native_app_icon_source(entry)
    assert src.endswith("ICON_256.PNG")


def test_native_icon_source_missing(tmp_path, monkeypatch):
    mod = panelmod()
    monkeypatch.setattr(mod, "APP_PKG_ROOT", str(tmp_path))
    entry = {"name": "X", "type": "native", "cmd": "/usr/local/bin/x"}
    assert mod.native_app_icon_source(entry) == ""


def test_backfill_covers_native_entries(tmp_path, monkeypatch):
    mod = panelmod()
    _make_pkg(tmp_path, "hongguotv")
    monkeypatch.setattr(mod, "APP_PKG_ROOT", str(tmp_path))
    monkeypatch.setattr(mod, "TV_ASSETS_DIR", str(tmp_path / "assets"))
    (tmp_path / "assets").mkdir()
    apps = [{"name": "红果TV", "type": "native",
             "cmd": "/vol1/@appcenter/hongguotv/bin/run",
             "icon": "hongguo.png"}]
    fixed = mod.backfill_app_icons(apps)
    assert fixed >= 1
    assert apps[0]["icon"].startswith("app_")
    assert (tmp_path / "assets" / apps[0]["icon"]).is_file()
