"""闭眼/笑眼贴片必须落在头上，不能因坐姿头部平移而闪到脖子旁边。"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import Qt                       # noqa: E402
from PyQt6.QtGui import QColor, QImage, QPainter  # noqa: E402
from PyQt6.QtWidgets import QApplication          # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "app", "server")
ASSETS = os.path.join(SRC, "pet-assets", "pet_douya")
sys.path.insert(0, SRC)
from pet_rig import DouyaRig                       # noqa: E402

_app = QApplication.instance() or QApplication([])


def _render(rig, scale, blink):
    img = QImage(720, 720, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    pose = rig.pose(1.0, mood="sit", blink=blink, mouth_open=0.0, drift=0.0)
    rig.draw(p, pose, scale)
    p.end()
    return img


def test_closed_eyes_patch_stays_on_head_in_sit_pose():
    rig = DouyaRig(ASSETS)
    scale = 720 / 768
    open_img = _render(rig, scale, False)
    blink_img = _render(rig, scale, True)
    xs, ys = [], []
    for y in range(720):
        for x in range(720):
            if open_img.pixel(x, y) != blink_img.pixel(x, y):
                xs.append(x)
                ys.append(y)
    assert xs, "闭眼应该画出 eyes_closed 贴片"
    got_cx = (min(xs) + max(xs)) / 2.0
    got_w = max(xs) - min(xs) + 1
    spec = rig._spec("sit")
    joints = rig._pose_joints(spec, scale)
    parts, face, _, _ = rig.rescale(scale)
    head = parts["head"]
    px = head["pivot"].x() * head["size"][0]
    hx = joints["neck"].x() - px
    box = face["eyes"]["closed"]["box"]
    exp_cx = hx + (box[0] + box[2]) / 2.0
    exp_w = box[2] - box[0]
    assert abs(got_cx - exp_cx) <= 4.0, (got_cx, exp_cx)
    assert abs(got_w - exp_w) <= 4.0, (got_w, exp_w)
