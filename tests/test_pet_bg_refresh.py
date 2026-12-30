"""桌宠透明置顶（2.7.293）：豆芽必须在首页磁贴上面，且不能盖住磁贴。

旧实现为了让不透明舞台不露旧壁纸，把宠物沉到磁贴下面并烤父控件底盘；
用户要求宠物永远在应用磁贴最上方，所以改成透明叠加层：
1. 宠物是 WA_NoSystemBackground 的非不透明子控件，只画角色本体；
2. 舞台透明区域透出下面的磁贴/壁纸，不覆盖磁贴；
3. 置顶守护把宠物 raise 到所有磁贴之上，气泡仍压在宠物之上。
"""
import importlib.util
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import Qt                       # noqa: E402
from PyQt6.QtGui import QColor, QPainter          # noqa: E402
from PyQt6.QtWidgets import QApplication, QToolButton, QWidget  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "app", "server")
ASSETS = os.path.join(SRC, "pet-assets", "pet_douya")
sys.path.insert(0, SRC)

_spec = importlib.util.spec_from_file_location(
    "fnos_tv_pet_rig", os.path.join(SRC, "fnos_tv_pet_rig.py"))
RIG = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(RIG)

_app = QApplication.instance() or QApplication([])


def _order(page):
    return [w for w in page.children() if isinstance(w, QWidget)]


def _page():
    page = QWidget()
    page.resize(800, 600)
    page.show()
    return page


def test_pet_is_transparent_overlay_not_opaque_stage():
    page = _page()
    pet = RIG.RigPetLayer(None, page)
    assert pet.testAttribute(Qt.WidgetAttribute.WA_NoSystemBackground) is True
    assert pet.testAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent) is False
    assert pet.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents) is True


def test_keep_on_top_raises_pet_above_qpushbutton_tile():
    """普通应用磁贴（QToolButton）在上面时，置顶守护要把宠物提回最上层。"""
    page = _page()
    pet = RIG.RigPetLayer(None, page)
    pet.setGeometry(0, 0, 200, 200)
    pet.show()
    tile = QToolButton(page)
    tile.setGeometry(0, 0, 120, 120)
    tile.show()
    tile.raise_()
    assert _order(page).index(tile) > _order(page).index(pet)
    pet._keep_on_top()
    assert _order(page).index(pet) > _order(page).index(tile)


def test_keep_on_top_keeps_pet_bubble_above_pet():
    """气泡标记了 _pet_bubble，宠物置顶后气泡还要再压在宠物上面。"""
    page = _page()
    pet = RIG.RigPetLayer(None, page)
    pet.show()
    bubble = QWidget(page)
    bubble._pet_bubble = True
    bubble.setGeometry(0, 0, 100, 60)
    bubble.show()
    pet._keep_on_top()
    order = _order(page)
    assert order.index(bubble) > order.index(pet)


def test_transparent_stage_shows_tile_underneath():
    """宠物舞台压到磁贴上时，舞台里的透明区域必须透出磁贴（不能盖成底色）。"""
    page = QWidget()
    page.resize(800, 600)
    page.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)

    def _paint(_ev, w=page):
        p = QPainter(w)
        p.fillRect(w.rect(), QColor(20, 30, 40))
        p.end()

    page.paintEvent = _paint
    tile = QToolButton(page)
    tile.setGeometry(0, 0, 400, 400)
    tile.setStyleSheet("background: rgb(255, 0, 0); border: none;")
    tile.show()
    page.show()
    _app.processEvents()

    pet = RIG.RigPetLayer(ASSETS, page)
    pet.configure(size=120, fps=30, speed=260, height_ref=600)
    pet.attach(page)
    pet._restore_safe()
    pet.place(0.20, 0.50)
    pet._raise_to_top()
    _app.processEvents()
    assert tile.geometry().intersects(pet.geometry())

    img = page.grab().toImage()
    corner = pet.geometry().topLeft()
    c = img.pixelColor(corner.x() + 8, corner.y() + 8)
    assert c.red() > 230 and c.green() < 30 and c.blue() < 30


def test_invalidate_bg_keeps_pet_on_top():
    page = _page()
    pet = RIG.RigPetLayer(None, page)
    pet.setGeometry(0, 0, 200, 200)
    pet.show()
    tile = QToolButton(page)
    tile.setGeometry(0, 0, 120, 120)
    tile.show()
    tile.raise_()
    pet.invalidate_bg()
    assert _order(page).index(pet) > _order(page).index(tile)

def test_stage_recenters_so_sprite_never_clipped_when_anchor_moves_up():
    """锚点在舞台内区往上走时，舞台必须重新居中，不能把角色头顶裁成半截。"""
    import time
    page = QWidget()
    page.resize(3840, 2160)
    page.show()
    pet = RIG.RigPetLayer(ASSETS, page)
    pet.configure(size=720, fps=60, speed=260, height_ref=2160)
    pet.attach(page)
    pet._restore_safe()

    # 上一个落点在磁贴上方（_free_spot 的 dy=-1 位置），停留超过 1.5s。
    pet._ax, pet._ay = 2800.0, 1092.0
    pet._tx, pet._ty = pet._ax, pet._ay
    pet._place_widget(recenter=True)
    pet._moved_t = time.time() - 5.0
    stage_before = pet.geometry()

    # 新目标跳到屏幕顶部（dy=-2，ay=720）：只隔着一只宠物的距离，
    # 旧内区会认为还在舞台里，结果角色头顶被舞台顶边切掉（真机只剩半截）。
    pet._ax, pet._ay = 2800.0, 720.0
    pet._tx, pet._ty = pet._ax, pet._ay
    pet._place_widget()

    s = pet._size_px
    assert pet.geometry() != stage_before
    assert pet.y() <= round(pet._ay - s)          # 720px 全身框在舞台内
    assert pet.x() <= round(pet._ax - s / 2)
    assert pet.x() + pet._stage >= round(pet._ax + s / 2)
    assert pet._sprite_rect().top() >= 0 or pet.y() == 0
