"""启动器 import 的插件模块，必须都在面板的部署表里。

2.7.20 真机坑：`fnos_tv_pet.py` 没进 `voice_files`，而启动器那条 import 是
四连（plugin / plugin_host / tile / pet）——少一个，整组四个全置 None，
表现是天气、仪表盘磁贴一起从首页消失，日志里只有一行「插件模块未加载」。
单看代码谁都不会怀疑到「宠物模块没部署」。

这里把「启动器要什么」和「面板发什么」对上，缺一个就红。
"""
import os
import panel_source
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LAUNCHER = os.path.join(ROOT, "app", "server", "fnos-tv-launcher.py")
PANEL = os.path.join(ROOT, "app", "server", "panel.py")


def _read(path):
    if str(path).endswith("panel.py"):
        return panel_source.read_all()
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def launcher_plugin_imports():
    """启动器插件那一段 try 里 import 的模块名（不含 as）。"""
    src = _read(LAUNCHER)
    head = "import fnos_tv_plugin as plugin_registry"
    assert head in src, "启动器的插件 import 段被改了，测试要跟着改"
    block = src.split(head, 1)[1].split("except Exception", 1)[0]
    return {"fnos_tv_plugin"} | set(re.findall(r"import (fnos_tv_\w+)", block))


def shipped_modules():
    """面板 voice_files 表里部署到 /usr/local/bin 的 .py 名。"""
    src = _read(PANEL)
    table = src.split("voice_files = (", 1)[1].split("\n    )", 1)[0]
    return set(re.findall(r'\("([\w.]+\.py)"', table))


def ship_paths():
    """面板 SHIP_PATHS（卸载按它删）里的路径。"""
    src = _read(PANEL)
    block = src.split("SHIP_PATHS = [", 1)[1].split("\n]", 1)[0]
    return set(re.findall(r'"(/usr/local/bin/[\w.]+)"', block))


def test_every_plugin_import_gets_deployed():
    need = launcher_plugin_imports()
    have = shipped_modules()
    missing = sorted(n + ".py" for n in need if n + ".py" not in have)
    assert not missing, (
        "启动器 import 了但部署表里没有：%s —— 缺一个，插件磁贴整组不显示"
        % "、".join(missing))


def test_every_deployed_module_is_removable():
    """部署了却不在 SHIP_PATHS，卸载后就在 /usr/local/bin 留一份残骸。"""
    paths = ship_paths()
    for name in launcher_plugin_imports():
        assert "/usr/local/bin/%s.py" % name in paths, \
            "%s 部署了但卸载清单里没有" % name
