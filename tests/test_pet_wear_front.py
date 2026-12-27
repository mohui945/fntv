"""围巾前半圈压在脖子/头之上（front_clip）。

围巾整个画在头后面时，头一挡住环就没了，只剩露出来的脖子。
front_clip 让贴图下半段在头之后再画一次：后半圈在头后、前半圈在脖子前。
"""
import json
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import Qt                         # noqa: E402
from PyQt6.QtGui import QColor, QImage, QPainter    # noqa: E402
from PyQt6.QtWidgets import QApplication            # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app", "server"))
from pet_rig import DouyaRig                        # noqa: E402

_app = QApplication.instance() or QApplication([])


def _img(path, w, h, btn, box=None):
    im = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
    im.fill(Qt.GlobalColor.transparent)
    if box:
        p = QPainter(im)
        p.fillRect(*box, QColor(*btn))
        p.end()
    assert im.save(str(path))


def _rig(tmp_path, front_clip):
    d = tmp_path
    _img(d / "shadow.png", 8, 8, (0, 0, 0, 0))
    _img(d / "body.png", 64, 64, (40, 80, 160, 255), (18, 44, 24, 18))
    _img(d / "head.png", 64, 64, (240, 220, 190, 255), (18, 14, 28, 32))
    # 围巾贴图：上半红、下半绿
    sc = QImage(20, 20, QImage.Format.Format_ARGB32_Premultiplied)
    sc.fill(Qt.GlobalColor.transparent)
    p = QPainter(sc)
    p.fillRect(0, 0, 20, 10, QColor(220, 30, 30, 255))
    p.fillRect(0, 10, 20, 10, QColor(30, 180, 60, 255))
    p.end()
    assert sc.save(str(d / "scarf.png"))
    scarf = {"img": "scarf.png", "anchor": "neck", "layer": "body",
             "offset": [-10, -10], "poses": ["stand"]}
    if front_clip is not None:
        scarf["front_clip"] = front_clip
    rig = {
        "canvas": 64,
        "parts": {
            "shadow": {"img": "shadow.png", "offset": [0, 0], "pivot": [0, 0], "size": [8, 8]},
            "body": {"img": "body.png", "offset": [0, 0], "pivot": [0, 0], "size": [64, 64]},
            "head": {"img": "head.png", "offset": [0, 0], "pivot": [0.5, 0.5], "size": [64, 64]},
        },
        "joints": {"neck": [0.5, 0.5], "feet": [0.5, 0.9]},
        "wears": {"scarf": scarf},
        "face": {"eyes": {}, "mouth": {}},
    }
    (d / "douya.rig.json").write_text(json.dumps(rig), encoding="utf-8")
    return DouyaRig(str(d))


def _render(rig):
    img = QImage(64, 64, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    rig.draw(p, rig.pose(0.0, mood="idle", blink=False, mouth_open=0.0, drift=0.0), 1.0)
    p.end()
    return img


def test_without_front_clip_head_hides_scarf(tmp_path):
    im = _render(_rig(tmp_path, None))
    c = QColor(im.pixelColor(32, 38))
    # 下半圈也被头挡住，只看到头的米色
    assert c.red() > 200 and c.green() > 180 and c.blue() > 150


def test_front_clip_draws_lower_half_over_head(tmp_path):
    im = _render(_rig(tmp_path, 0.5))
    low = QColor(im.pixelColor(32, 38))
    high = QColor(im.pixelColor(32, 26))
    # 下半圈（绿）压在头/脖子之上可见；上半圈（红）仍在头后面，只露头的米色
    assert low.green() > 140 and low.red() < 90
    assert high.red() > 200 and high.green() > 180 and high.blue() > 150
