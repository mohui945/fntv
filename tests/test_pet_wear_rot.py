"""挂件自转（rot / poses_rot）：正值＝屏幕逆时针，绕“图内与挂点重合的那一点”转。

2026-12-26 用户要求围巾以脖子（颈关节）为中心逆时针转 15°。实现里要防一个坑：
_wear_list 会把 offset 从“相对挂点”换算成画布绝对坐标，旋转中心若拿换算后的
offset 反推就会飞到画布左上角，围巾整个甩到脸上。
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QPointF, Qt          # noqa: E402
from PyQt6.QtGui import QColor, QImage, QPainter  # noqa: E402
from PyQt6.QtWidgets import QApplication      # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app", "server"))
from pet_rig import DouyaRig                  # noqa: E402

_app = QApplication.instance() or QApplication([])
ASSETS = os.path.join(ROOT, "plugins", "assets", "pet_douya")


def _solid(w=20, h=10):
    im = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
    im.fill(QColor("red"))
    return im


def test_rot_is_counterclockwise_about_anchor_point():
    rig = DouyaRig(ASSETS)
    pm = _solid()
    wear = {"pm": pm, "offset": QPointF(0, 0), "rel": QPointF(0, 0),
            "anchor": "neck", "rot": 90.0, "pivot": None}
    img = QImage(80, 80, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.translate(40, 40)
    rig._draw_wear(p, wear)
    p.end()
    # 原图占 (0..20, 0..10)，绕 (0,0) 逆时针 90°（(x,y)→(y,−x)）后
    # 应落在 (0..10, −20..0)，屏幕上就是 (40..50, 20..40)：原图右半边转到上方。
    assert QColor(img.pixelColor(45, 30)).alpha() > 200      # 上方有像素
    assert QColor(img.pixelColor(50, 45)).alpha() == 0       # 原来的位置空了
    assert QColor(img.pixelColor(55, 45)).alpha() == 0       # 顺时针方向（右下）没有像素


def test_wear_list_scales_offset_and_applies_pose_rot():
    rig = DouyaRig(ASSETS)
    wear = {"pm": _solid(), "offset": QPointF(-51, -45), "rel": QPointF(-51, -45),
            "anchor": "neck", "rot": 15.0, "poses_rot": {"sit": -20.0},
            "layer": "body", "poses": ("stand", "sit"),
            "poses_off": {}, "pose_layer": {}, "pos": None}
    rig.worn = {"scarf"}
    wears = {"scarf": wear}
    joints = {"neck": QPointF(390, 346)}
    st = rig._wear_list(wears, "body", "stand", joints, 1.0)[0]
    si = rig._wear_list(wears, "body", "sit", joints, 1.0)[0]
    assert st["rot"] == 15.0 and si["rot"] == -20.0
    # 旋转中心必须是相对挂点的偏移，而不是换算后的画布坐标
    assert st["rel"].x() == -51 and st["rel"].y() == -45
    assert st["offset"].x() == 390 - 51 and st["offset"].y() == 346 - 45
