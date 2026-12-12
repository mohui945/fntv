#!/usr/bin/env python3
"""RigPetLayer 的真机验证台：假首页（壁纸+磁贴）+ 宠物子控件，量帧率/CPU/拖影。

    python3 tools/pet_rig_layer_demo.py --seconds 20 --shot /tmp/layer.png

和 pet_rig_demo 的区别：这个用的是真正要装进 launcher 的那个类（子控件、
背景补片、浮点位移、两档节拍），量的数字能直接当验收数。
"""
from __future__ import annotations

import argparse
import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "xcb")

from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer
from PyQt6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPixmap
from PyQt6.QtWidgets import QApplication, QWidget

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app", "server"))

from fnos_tv_pet_rig import RigPetLayer        # noqa: E402

ASSETS = os.path.join(ROOT, "plugins", "assets", "pet_douya")
GPU = "/sys/class/drm/card1/device/gpu_busy_percent"


class FakeHome(QWidget):
    """1024x640 的假首页：渐变壁纸 + 三块磁贴，宠物在磁贴之间走。"""

    def __init__(self):
        super().__init__()
        self.setWindowTitle("RigPetLayer 验证台")
        self.resize(int(os.environ.get("DEMO_W", 1024)), int(os.environ.get("DEMO_H", 640)))
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self._bg = None
        self.t0 = time.time()
        self.stats = []

    def paintEvent(self, ev):
        p = QPainter(self)
        if self._bg is None:
            img = QImage(self.size(), QImage.Format.Format_ARGB32_Premultiplied)
            pp = QPainter(img)
            g = QLinearGradient(0, 0, self.width(), self.height())
            g.setColorAt(0.0, QColor(24, 30, 42))
            g.setColorAt(1.0, QColor(52, 60, 80))
            pp.fillRect(self.rect(), g)
            pp.setPen(Qt.PenStyle.NoPen)
            for x, y, w, h, c in ((40, 40, 220, 130, QColor(70, 82, 108, 255)),
                                  (300, 60, 260, 160, QColor(58, 68, 92, 255)),
                                  (620, 40, 340, 190, QColor(64, 74, 100, 255)),
                                  (60, 300, 300, 150, QColor(48, 56, 76, 255))):
                pp.setBrush(c)
                pp.drawRoundedRect(QRectF(x, y, w, h), 14, 14)
            pp.end()
            self._bg = img
        p.drawImage(0, 0, self._bg)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=20.0)
    ap.add_argument("--shot", default=None)
    ap.add_argument("--size", type=int, default=170)
    ap.add_argument("--px", type=int, default=0)
    ap.add_argument("--w", type=int, default=1024)
    ap.add_argument("--h", type=int, default=640)
    args = ap.parse_args()

    app = QApplication(sys.argv)
    os.environ["DEMO_W"] = str(args.w)
    os.environ["DEMO_H"] = str(args.h)
    home = FakeHome()
    home.show()
    pet = RigPetLayer(ASSETS, home)
    pet.configure(size=args.size, fps=60, speed=300, height_ref=home.height())
    if args.px:
        pet._size_px = args.px
        pet.setFixedSize(args.px, args.px)
        pet._scale = args.px / 768.0
    pet.attach(home)
    pet.place(0.85, 0.92)

    # 走位脚本：0~5s 来回走，5~9s 说话（hold），9~14s 睡觉，14s+ 站桩呼吸
    steps = [(0.0, {"state": "walk", "to": [0.25, 0.90]}),
             (4.0, {"state": "walk", "to": [0.55, 0.88]}),
             (7.0, {"state": "talk"}),
             (11.0, {"state": "sleep"}),
             (15.0, {"state": "idle"})]
    for at, msg in steps:
        QTimer.singleShot(int(at * 1000), lambda m=msg: pet.apply_state(m))
    QTimer.singleShot(7000, lambda: pet.hold(True))
    QTimer.singleShot(10500, lambda: pet.hold(False))

    t0 = time.time()
    cpu0 = time.process_time()
    frames = [0]

    def shot():
        img = home.grab()
        if args.shot:
            img.save(args.shot)
            print("shot ->", args.shot)

    if args.shot:
        QTimer.singleShot(int(args.seconds * 600), shot)

    gpu_peak = [0]

    def sample_gpu():
        try:
            with open(GPU) as f:
                v = int(f.read().strip())
            gpu_peak[0] = max(gpu_peak[0], v)
        except (OSError, ValueError):
            pass

    gt = QTimer()
    gt.timeout.connect(sample_gpu)
    gt.start(400)

    def finish():
        wall = time.time() - t0
        cpu = time.process_time() - cpu0
        gpu = "peak%d%%" % gpu_peak[0]
        print("pet=%dpx tick=%.1f/s paint=%.1f/s cpu=%.1f%% gpu=%s" % (
            pet.size_px, pet.ticks / wall, pet.paints / wall, 100.0 * cpu / wall, gpu))
        app.quit()

    def tick():
        frames[0] += 1

    ft = QTimer()
    ft.timeout.connect(tick)
    ft.start(1000)
    QTimer.singleShot(int(args.seconds * 1000), finish)
    app.exec()
    return 0


if __name__ == "__main__":
    sys.exit(main())
