# -*- coding: utf-8 -*-
"""视觉回归：全屏视频窗口在前台时，音量 OSD 必须真的能看见。

真机形态（复现的就是现场）：
- 影视TV / 直播这类原生应用是 openbox 管的 fullscreen 窗口，视频是它里面的
  一个 X 子窗口；
- 进原生应用时启动器 hide()，提示层是启动器自己的独立小窗；
- 用户按音量键，音量能调、屏幕上一句提示都没有。

判据和真机同一只眼睛：截图里数 OSD 的白字像素。没加
X11BypassWindowManagerHint 时这里是 0（实测），加完约 1100。
"""
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from PIL import Image

REPO = Path(__file__).resolve().parents[3]
LAUNCHER = REPO / "app" / "server" / "fnos-tv-launcher.py"

CHILD = r'''
import importlib.util, sys, time
sys.path.insert(0, "@SERVER_DIR@")
from PyQt6.QtCore import Qt, QCoreApplication
QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts, True)
spec = importlib.util.spec_from_file_location("tv_launcher", "@LAUNCHER@")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

from PyQt6.QtGui import QColor, QPainter
from PyQt6.QtWidgets import QApplication, QWidget

app = QApplication([])


class VideoWin(QWidget):
    """代替影视TV 的 fullscreen 主窗口 + 视频层。"""

    def __init__(self):
        super().__init__(None, Qt.WindowType.FramelessWindowHint)

    def paintEvent(self, ev):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#121212"))
        p.end()


video = VideoWin()
video.showFullScreen()
video.raise_()


def pump(n=8):
    for _ in range(n):
        app.processEvents()
        time.sleep(0.03)


pump()
# 启动器 kiosk 窗口（普通无边框窗口），进原生应用时它会被 hide()
host = QWidget(None, Qt.WindowType.FramelessWindowHint)
host.setStyleSheet("background:#0d0f13;")
host.setGeometry(QApplication.primaryScreen().geometry())
host.show()
host.raise_()
pump()
host.hide()
pump()

osd = mod.ElevatedOsd(host, font_px=36)
osd.flash("音量: 50%", 0)
pump(20)
print("READY", flush=True)
time.sleep(8)
'''


def _free_display(preferred: str = ":98") -> str:
    base = int(preferred.lstrip(":"))
    for n in range(base, base + 20):
        if not os.path.exists("/tmp/.X%d-lock" % n):
            return ":%d" % n
    raise RuntimeError("没有空闲 X 显示号")


def _wait_x(display, timeout=8.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if subprocess.run(["xdpyinfo", "-display", display],
                          capture_output=True).returncode == 0:
            return True
        time.sleep(0.1)
    return False


@pytest.fixture()
def xsession():
    display = _free_display()
    xvfb = subprocess.Popen(["Xvfb", display, "-screen", "0", "1920x1080x24",
                             "-nolisten", "tcp"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            start_new_session=True)
    assert _wait_x(display), "Xvfb 没起来"
    openbox = subprocess.Popen(["openbox"], env=dict(os.environ, DISPLAY=display),
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               start_new_session=True)
    time.sleep(0.8)
    try:
        yield display
    finally:
        for p in (openbox, xvfb):
            if p.poll() is None:
                try:
                    os.killpg(os.getpgid(p.pid), 15)
                except (ProcessLookupError, PermissionError):
                    pass


def _white_px(path, box):
    img = Image.open(path).convert("RGB").crop(box)
    n = 0
    for r, g, b in img.getdata():
        if r > 190 and g > 190 and b > 190:
            n += 1
    return n


def test_volume_osd_visible_over_fullscreen_video(xsession, tmp_path):
    display = xsession
    script = tmp_path / "osd_child.py"
    script.write_text(CHILD.replace("@SERVER_DIR@", str(LAUNCHER.parent))
                      .replace("@LAUNCHER@", str(LAUNCHER)), encoding="utf-8")
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    os.chmod(run_dir, 0o700)
    env = dict(os.environ)
    env.update({
        "DISPLAY": display,
        "QT_QPA_PLATFORM": "xcb",
        "XDG_RUNTIME_DIR": str(run_dir),
        "HOME": str(tmp_path),
        "QTWEBENGINE_DISABLE_SANDBOX": "1",
        "LANG": "C.UTF-8",
    })
    proc = subprocess.Popen([sys.executable, str(script)], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, start_new_session=True)
    try:
        deadline = time.time() + 20
        while time.time() < deadline:
            line = proc.stdout.readline()
            if not line:
                break
            if "READY" in line:
                break
        else:
            raise AssertionError("OSD 子进程没有就绪")
        time.sleep(0.4)          # 让 X 把 override-redirect 窗口映射完
        shot = tmp_path / "osd.png"
        subprocess.run(["import", "-display", display, "-window", "root", str(shot)],
                       check=True, timeout=15)
        white = _white_px(shot, (600, 440, 1320, 640))
        assert white > 200, (
            "全屏视频上看不到音量 OSD（白字像素 %d）——提示被视频盖住了：%s"
            % (white, shot))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
