"""随包内置插件：装进注册表，但默认关闭。

用户 2026-12-12 的规格：三个内置插件（天气、仪表盘、豆芽）跟着包一起下来，
面板「首页布局」上方列出装了哪些插件，默认关闭、桌面不显示，点「启用」才上桌面。
所以这里锁三件事：install_source 能装成关闭态、内置三份源码真的能解析成插件、
面板页面里插件列表排在首页布局之前。
"""
import importlib.util
import os
import panel_source
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "app", "server")
sys.path.insert(0, SRC)

_spec = importlib.util.spec_from_file_location(
    "fnos_tv_plugin", os.path.join(SRC, "fnos_tv_plugin.py"))
P = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(P)

EXAMPLES = os.path.join(ROOT, "plugins", "examples")
BUILTIN = ("weather", "sysmon", "pet_douya")


def plugin_home(tmp_path, monkeypatch):
    monkeypatch.setattr(P, "PLUGIN_DATA", str(tmp_path))
    monkeypatch.setattr(P, "PLUGINS_ROOT", str(tmp_path / "plugins"))
    monkeypatch.setattr(P, "REGISTRY", str(tmp_path / "plugins.json"))
    monkeypatch.setattr(P, "LEGACY_ROOT", str(tmp_path / "legacy"))
    monkeypatch.setattr(P, "LEGACY_REGISTRY", str(tmp_path / "legacy.json"))
    return tmp_path


def _read(path):
    if str(path).endswith("panel.py"):
        return panel_source.read_all()
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def test_install_source_default_stays_enabled(tmp_path, monkeypatch):
    """老行为不许被动过：面板上传插件仍然是装完就启用。"""
    plugin_home(tmp_path, monkeypatch)
    src = ('PLUGIN = {"id": "demo", "name": "示例", "version": "0.1.0",\n'
           '          "tile": {"layout": "hero", "size": [1, 1]}}\n')
    got, errs = P.install_source(src)
    assert errs == []
    assert got["entry"]["enabled"] is True


def test_install_source_can_install_disabled(tmp_path, monkeypatch):
    """内置插件的装法：写好文件、进注册表，但 enabled=False。"""
    plugin_home(tmp_path, monkeypatch)
    src = ('PLUGIN = {"id": "demo", "name": "示例", "version": "0.1.0",\n'
           '          "tile": {"layout": "hero", "size": [1, 1]}}\n')
    got, errs = P.install_source(src, enabled=False)
    assert errs == []
    assert got["entry"]["enabled"] is False
    reg = P.load_registry()
    assert reg["plugins"]["demo"]["enabled"] is False
    # 关闭的插件不该被启动器渲染
    assert P.enabled_plugins() == []
    assert os.path.isfile(os.path.join(got["dir"], "main.py"))


def test_three_builtin_sources_parse_and_land_disabled(tmp_path, monkeypatch):
    """三份随包源码都要能静态解析，装完三条全关闭。"""
    plugin_home(tmp_path, monkeypatch)
    for pid in BUILTIN:
        path = os.path.join(EXAMPLES, pid + ".py")
        assert os.path.isfile(path), "缺少内置插件源码：%s" % path
        got, errs = P.install_source(_read(path), enabled=False)
        assert errs == [], "%s 清单不合格：%r" % (pid, errs)
        assert got["manifest"]["id"] == pid
    reg = P.load_registry()
    assert sorted(reg["plugins"].keys()) == sorted(BUILTIN)
    assert all(not e["enabled"] for e in reg["plugins"].values())
    assert P.enabled_plugins() == []
    # 宠物仍然要能按 kind 认出来，否则「启用」以后桌面也不会出现豆芽
    assert P.manifest_kind(reg["plugins"]["pet_douya"]["manifest"]) == "pet"


def test_enabling_after_builtin_install_shows_up(tmp_path, monkeypatch):
    """点「启用」之后的注册表状态——这是桌面上出现磁贴的唯一开关。"""
    plugin_home(tmp_path, monkeypatch)
    for pid in BUILTIN:
        P.install_source(_read(os.path.join(EXAMPLES, pid + ".py")),
                         enabled=False)
    P.set_enabled("weather", True)
    ents = P.enabled_plugins()
    assert [e["id"] for e in ents] == ["weather"]
    # 宠物走 pet_entries，磁贴走 app_records，各认各的
    assert [e["id"] for e in P.pet_entries()] == []


def test_panel_lists_plugins_above_layout():
    """面板：插件列表必须在「首页布局」标题之前（用户要求的排布）。"""
    src = _read(os.path.join(SRC, "panel.py"))
    i_list = src.index('<h3 style="margin:18px 0 2px">已安装插件</h3>')
    i_layout = src.index('<h3 style="margin:18px 0 2px">首页布局</h3>')
    assert i_list < i_layout
    # 网格不能跑到列表前面去，否则「列表在布局上方」名存实亡
    i_grid = src.index('id="lyGrid"')
    assert i_list < i_grid


def test_panel_has_builtin_install_step():
    """安装流程里必须有登记内置插件这一步，否则升级机器永远看不到这三个。"""
    src = _read(os.path.join(SRC, "panel.py"))
    assert "def ensure_builtin_plugins(" in src
    assert "BUILTIN_PLUGIN_IDS = (\"weather\", \"sysmon\", \"pet_douya\")" in src
    assert 'steps.append(("登记内置插件"' in src
    # 内置插件不给卸载按钮：卸了下次升级又补回来
    assert "if(!p.builtin){" in src


def test_build_ships_builtin_plugin_sources():
    """打包脚本必须把源码拷成 app/server/builtin-plugins/<id>.py，
    否则装机后 ensure_builtin_plugins 找不到文件——面板上看不到任何插件。"""
    sh = _read(os.path.join(ROOT, "tools", "build_fpk.sh"))
    assert "app/server/builtin-plugins" in sh
    assert "for pid in weather sysmon pet_douya" in sh


def test_refresh_builtin_upgrades_manifest_and_keeps_switch(tmp_path):
    """随包升级：包内版本更新就换清单，用户的开关和位置不能被动。"""
    import fnos_tv_plugin as P

    reg = str(tmp_path / "plugins.json")
    src_v1 = '''
PLUGIN = {
    "id": "pet_douya", "name": "桌面豆芽", "version": "1.0.4", "kind": "pet",
    "pet": {"engine": "rig", "assets": "pet_douya", "size": 360},
}
def run(api): pass
'''
    src_v2 = src_v1.replace("1.0.4", "1.0.5").replace("360", "720")
    got, err = P.install_source(src_v1, path=reg, enabled=True)
    assert err == []
    P.set_pos("pet_douya", [2, 2], path=reg)
    # 同版本再刷一次：什么都不动
    assert P.refresh_builtin(src_v1, path=reg) is None
    # 包内升到 1.0.5：清单换成 720，开关还是"开"，位置还是 [2,2]
    out = P.refresh_builtin(src_v2, path=reg)
    assert out is not None
    ent = P.load_registry(reg)["plugins"]["pet_douya"]
    assert ent["manifest"]["pet"]["size"] == 720
    assert ent["manifest"]["version"] == "1.0.5"
    assert ent["enabled"] is True
    assert ent["pos"] == [2, 2]
    # 换完还能把开关关掉（enabled=None 只用于升级，不粘住用户后来的选择）
    P.set_enabled("pet_douya", False, path=reg)
    assert P.load_registry(reg)["plugins"]["pet_douya"]["enabled"] is False


def test_refresh_builtin_ignores_unknown_and_older(tmp_path):
    import fnos_tv_plugin as P

    reg = str(tmp_path / "plugins.json")
    src = '''
PLUGIN = {"id": "weather", "name": "天气", "version": "1.3.5"}
def run(api): pass
'''
    assert P.refresh_builtin(src, path=reg) is None       # 没装过就不管
    P.install_source(src, path=reg, enabled=False)
    older = src.replace("1.3.5", "1.3.4")
    assert P.refresh_builtin(older, path=reg) is None     # 包内更旧也不回退


def test_version_gt_basic():
    import fnos_tv_plugin as P

    assert P.version_gt("1.0.10", "1.0.9")
    assert P.version_gt("2.0", "1.9.9")
    assert not P.version_gt("1.0.4", "1.0.4")
    assert not P.version_gt("1.0.3", "1.0.4")
    assert not P.version_gt("", "0.0.1")


def test_serve_bootstrap_registers_builtin_plugins(tmp_path, monkeypatch):
    """serve 启动自愈：包用户升级没跑旧安装步骤，也要把随包插件补进注册表。"""
    import importlib
    os.environ["FNOS_TV_PLUGIN_DATA"] = str(tmp_path / "plugin-data")
    monkeypatch.setattr(P, "PLUGIN_DATA", str(tmp_path / "plugin-data"))
    monkeypatch.setattr(P, "PLUGINS_ROOT", str(tmp_path / "plugin-data" / "plugins"))
    monkeypatch.setattr(P, "REGISTRY", str(tmp_path / "plugin-data" / "plugins.json"))
    monkeypatch.setattr(P, "LEGACY_ROOT", str(tmp_path / "legacy"))
    monkeypatch.setattr(P, "LEGACY_REGISTRY", str(tmp_path / "legacy.json"))

    import panel
    monkeypatch.setattr(panel, "tv_plugin", P)
    monkeypatch.setattr(panel, "builtin_plugins_dir", lambda: EXAMPLES)
    monkeypatch.setattr(panel, "log", lambda *a, **k: None)
    conf = tmp_path / "tv_apps.json"
    conf.write_text('{"schema":2,"slim_migrated":true,"home":[],"apps":[]}',
                    encoding="utf-8")
    monkeypatch.setattr(panel, "TV_APPS_CONF", str(conf))
    monkeypatch.setattr(panel, "sync_tv_conf_mirror", lambda *a, **k: None)

    panel.bootstrap_serve_state()
    reg = P.load_registry()
    assert sorted(reg["plugins"].keys()) == sorted(BUILTIN)
    assert all(not e["enabled"] for e in reg["plugins"].values())

    # 再启动一次必须幂等，不重置用户的启用开关
    P.set_enabled("weather", True)
    panel.bootstrap_serve_state()
    reg2 = P.load_registry()
    assert reg2["plugins"]["weather"]["enabled"] is True
    assert sorted(reg2["plugins"].keys()) == sorted(BUILTIN)


def test_serve_bootstrap_repairs_lost_default_positions(tmp_path, monkeypatch):
    import panel
    monkeypatch.setattr(panel, "log", lambda *a, **k: None)
    monkeypatch.setattr(panel, "sync_tv_conf_mirror", lambda *a, **k: None)
    conf = tmp_path / "tv_apps.json"
    apps = panel.default_tv_app_entries()
    for a in apps:
        a.pop("pos", None)               # 历史 bug 保存后丢失的清单
    conf.write_text(__import__("json").dumps(
        {"schema": 2, "slim_migrated": True, "home":
         ["影视TV", "直播", "相册", "音乐TV"], "apps": apps},
        ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(panel, "TV_APPS_CONF", str(conf))
    panel.bootstrap_serve_state()
    after = __import__("json").loads(conf.read_text(encoding="utf-8"))
    pos = {a["name"]: a.get("pos") for a in after["apps"]}
    for name in panel.DEFAULT_TV_APP_POS:
        assert pos[name] == panel.DEFAULT_TV_APP_POS[name]
