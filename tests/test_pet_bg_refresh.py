"""宠物底盘（舞台底下那张烤好的图）什么时候必须重抓。

真机 2026-12-12：面板点「恢复默认布局」，磁贴从第 3 行回到第 1 行、仪表盘换列，
宠物底盘还是旧的那张，磁贴上方被贴了一块白底，十几秒不消失。根因两条：
1. 布局变了没人告诉宠物，只靠 5 秒一次的定时刷新，抓到之前一直是旧底；
2. 首页重建时 attach 里当场抓底，那时磁贴还没画，抓到的空白被当成底烤进去。
"""
import importlib.util
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtGui import QImage, QColor          # noqa: E402
from PyQt6.QtWidgets import QApplication, QWidget  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "app", "server")
sys.path.insert(0, SRC)

_spec = importlib.util.spec_from_file_location(
    "fnos_tv_pet_rig", os.path.join(SRC, "fnos_tv_pet_rig.py"))
RIG = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(RIG)

_app = QApplication.instance() or QApplication([])


class _Fake:
    """只提供 parentWidget()，够 _sibling_sig 用（它不是 QWidget 子类，
    所以永远不会和真实子控件撞 identity）。"""

    def __init__(self, parent=None):
        self.p = parent

    def parentWidget(self):
        return self.p


def _page():
    page = QWidget()
    page.resize(800, 600)
    page.show()
    return page


def _sig(page):
    return RIG.RigPetLayer._sibling_sig(_Fake(page))


def test_sig_changes_when_tile_moves():
    """磁贴换格（恢复默认布局、拖拽）必须被认出来。"""
    page = _page()
    a = QWidget(page)
    a.setGeometry(0, 0, 100, 100)
    a.show()
    before = _sig(page)
    a.setGeometry(0, 200, 100, 100)
    assert _sig(page) != before


def test_sig_changes_when_tile_rebuilt():
    """重建首页会造新对象：id 变了也算变了，否则旧底一直留着。"""
    page = _page()
    a = QWidget(page)
    a.setGeometry(0, 0, 100, 100)
    a.show()
    before = _sig(page)
    a.deleteLater()
    b = QWidget(page)
    b.setGeometry(0, 0, 100, 100)
    b.show()
    assert _sig(page) != before


def test_sig_stable_when_nothing_moves():
    page = _page()
    a = QWidget(page)
    a.setGeometry(10, 10, 50, 50)
    a.show()
    assert _sig(page) == _sig(page)


def test_sig_skips_hidden_and_bubble():
    """藏起来的磁贴、宠物自己、气泡（_pet_no_bake）都不进指纹。"""
    page = _page()
    a = QWidget(page)
    a.setGeometry(0, 0, 10, 10)          # 不 show
    b = QWidget(page)
    b.setGeometry(0, 0, 10, 10)
    b.show()
    b._pet_no_bake = True
    assert _sig(page) == _sig(page)


def test_bg_looks_empty_detects_blank():
    """还没画出来的底：全透明或死白，都得判成失败，不能烤进去。"""
    for color in (QColor(0, 0, 0, 0), QColor(255, 255, 255)):
        img = QImage(64, 64, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(color)
        assert RIG.RigPetLayer._bg_looks_empty(img) is True


def test_bg_looks_empty_accepts_real_background():
    """真首页是深色壁纸，右下角还压着磁贴，不能被当成空。"""
    img = QImage(64, 64, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(QColor(38, 62, 78))
    assert RIG.RigPetLayer._bg_looks_empty(img) is False
