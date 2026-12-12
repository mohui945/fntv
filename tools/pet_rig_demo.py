#!/usr/bin/env python3
"""桌宠渲染验证台：把 pet_rig 的姿态在真机 X 上跑起来，量帧率、CPU、GPU。

不是最终形态 —— 只是把"动作引擎 + QWidget 画家"这条路先量清楚：
    python3 tools/pet_rig_demo.py --seconds 20 --shot /tmp/pet_demo.png
"""
from __future__ import annotations

import argparse
import math
import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "xcb")

from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer
from PyQt6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPixmap
from PyQt6.QtWidgets import QApplication, QWidget

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app", "server"))

from pet_rig import Blinker, DouyaRig, Talker          # noqa: E402

ASSETS = os.path.join(ROOT, "plugins", "assets", "pet_douya")
GPU_BUSY = "/sys/class/drm/card0/device/gpu_busy_percent"


class Stage(QWidget):
    """一块假桌面（渐变+磁贴），用来验"重绘会不会留拖影"。"""

    def __init__(self, rig, size_px=420):
        super().__init__()
        self.rig = rig
        self.scale = size_px / rig.canvas
        self.setFixedSize(size_px, int(size_px * 1.45))
        self.setWindowTitle("豆芽 · 渲染验证台")
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.t0 = time.time()
        self.blink = Blinker()
        self.talk = Talker()
        self.mood = "idle"
        self.frames = 0
        self.paints = 0
        self.cpu0 = time.process_time()
        self.wall0 = time.time()
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self._tick)
        self.last = time.time()
        self.drift_phase = 0.0
        self._bg = None
        self.paint_ms = 0.0
        self._ms_bg = 0.0
        self._ms_rig = 0.0
        self._t_bg = 0.0
        self._shot = None
        self._shot_at = 0.0

    def start(self, seconds, shot=None):
        self.seconds = seconds
        self._shot = shot
        self._shot_at = seconds * 0.72
        self.timer.start(int(round(1000.0 / getattr(self, "fps", 60))))
        QTimer.singleShot(int(seconds * 1000), self._finish)

    def _tick(self):
        now = time.time()
        dt = min(0.05, now - self.last)
        self.last = now
        t = now - self.t0
        # 每 6 秒换个心情，8 秒开始说话
        phase = int(t // 6) % 4
        self.mood = ("idle", "happy", "sleep", "think")[phase]
        self.talk.set_active(8.0 <= t <= 15.0 or (t % 20) > 16)
        self.blink.update(dt)
        self.talk.update(dt)
        self.drift_phase += dt * 0.35
        self.update()
        self.frames += 1
        if self._shot and t >= self._shot_at and not getattr(self, "_shot_done", False):
            self._shot_done = True
            self.grab().save(self._shot)
            print("shot ->", self._shot)

    def paintEvent(self, ev):
        _t0 = time.perf_counter()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        # 假桌面缓存成一张图：不然每帧都在量渐变填充的 CPU，不是桌宠的
        if self._bg is None or self._bg.size() != self.size():
            self._bg = self._make_bg()
        self._t_bg = time.perf_counter()
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        painter.drawImage(0, 0, self._bg)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        self._ms_bg += (time.perf_counter() - self._t_bg) * 1000

        # 角色：画布坐标 768 → 控件像素，位移浮点不取整
        t = time.time() - self.t0
        drift = 3.0 * (0.5 + 0.5 * math.sin(self.drift_phase))
        pose = self.rig.pose(t, mood=self.mood, blink=bool(self.blink.queue),
                             mouth_open=self.talk.value, drift=drift)
        painter.translate(0, self.height() - self.rig.canvas * self.scale - 6)
        self.rig.draw(painter, pose, self.scale)
        self.paints += 1
        self.paint_ms += (time.perf_counter() - _t0) * 1000.0
        self._ms_rig += (time.perf_counter() - _t0) * 1000.0 - (time.perf_counter()-self._t_bg)*0

    def _make_bg(self):
        pm = QImage(self.size(), QImage.Format.Format_ARGB32_Premultiplied)
        pm.fill(QColor(18, 22, 30))
        p = QPainter(pm)
        g = QLinearGradient(0, 0, self.width(), self.height())
        g.setColorAt(0.0, QColor(18, 22, 30))
        g.setColorAt(1.0, QColor(34, 40, 54))
        p.fillRect(self.rect(), g)
        p.setPen(Qt.PenStyle.NoPen)
        for x, y, w, h, c in ((24, 28, 150, 92, QColor(56, 64, 84, 220)),
                              (196, 40, 190, 120, QColor(48, 58, 78, 220)),
                              (40, 150, 340, 130, QColor(44, 52, 70, 180)),
                              (24, self.height() - 86, 120, 48, QColor(120, 132, 160, 90))):
            p.setBrush(c)
            p.drawRoundedRect(QRectF(x, y, w, h), 10, 10)
        p.end()
        return pm

    def _finish(self):
        self.timer.stop()
        wall = time.time() - self.wall0
        cpu = time.process_time() - self.cpu0
        gpu = "n/a"
        try:
            with open(GPU_BUSY) as f:
                gpu = f.read().strip() + "%"
        except OSError:
            pass
        print("frames=%d paints=%d fps=%.1f cpu=%.1f%% paint=%.2fms/frame gpu=%s size=%dx%d" % (
            self.frames, self.paints, self.frames / wall, 100.0 * cpu / wall,
            self.paint_ms / max(1, self.paints), gpu, self.width(), self.height()))
        print("  bg=%.2fms rest=%.2fms" % (self._ms_bg / max(1, self.paints),
                                           (self.paint_ms - self._ms_bg) / max(1, self.paints)))
        QApplication.quit()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=18.0)
    ap.add_argument("--shot", default=None)
    ap.add_argument("--size", type=int, default=420)
    ap.add_argument("--fps", type=int, default=60)
    args = ap.parse_args()

    app = QApplication(sys.argv)
    rig = DouyaRig(ASSETS)
    if not rig.ready:
        print("rig 没加载成功，检查 assets 目录")
        return 2
    stage = Stage(rig, args.size)
    stage.move(1400, 700)
    stage.show()
    stage.fps = args.fps
    stage.start(args.seconds, args.shot)
    app.exec()
    return 0


if __name__ == "__main__":
    sys.exit(main())
