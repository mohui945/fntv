"""L1 单元测试夹具：把启动器当模块导入（文件名带连字符，走 importlib）。"""
import importlib.util
import os
import sys
from pathlib import Path

import pytest

# Qt 必须在无显示环境下也能跑（CI 用），且要在导入 PyQt6 之前设置
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_LOGGING_RULES", "qt.qpa.*=false")

REPO = Path(__file__).resolve().parents[3]
LAUNCHER = REPO / "app" / "server" / "fnos-tv-launcher.py"
# 启动器会 import native_player（同目录），单独跑某个测试文件时也要能导入
sys.path.insert(0, str(REPO / "app" / "server"))


def _load():
    spec = importlib.util.spec_from_file_location("tv_launcher", LAUNCHER)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["tv_launcher"] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="session")
def tvmod():
    return _load()


@pytest.fixture(scope="session")
def qapp(tvmod):
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture()
def kbd(qapp, tvmod):
    from PyQt6.QtWidgets import QWidget
    host = QWidget()
    host.resize(1280, 600)
    host.show()
    k = tvmod.VirtualKeyboard(host)
    k.resize(1280, 330)
    k.show()
    yield k
    k.deleteLater()
    host.deleteLater()
