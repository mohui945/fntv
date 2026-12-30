"""统一点击分发器（tv_pointer_click）单测。"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app", "server"))

from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QWidget

from tv_pointer_click import PointerClickFilter, install_pointer_clicks


def _app():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def test_pointer_click_receives_local_position_and_consumes():
    app = _app()
    app._tv_pointer_click_filter = None
    install_pointer_clicks(app)
    hits = []

    class Target(QWidget):
        def pointer_click(self, pos):
            hits.append((pos.x(), pos.y()))
            return True

    w = Target()
    w.resize(200, 120)
    w.show()
    QTest.qWaitForWindowExposed(w)
    QTest.mouseClick(w, Qt.MouseButton.LeftButton, pos=QPoint(40, 30))
    assert hits and abs(hits[-1][0] - 40) <= 1 and abs(hits[-1][1] - 30) <= 1
    w.close()


def test_activatable_widget_is_activated():
    app = _app()
    install_pointer_clicks(app)
    state = {"focused": False, "activated": 0}

    class Card(QWidget):
        def __init__(self):
            super().__init__()
            self._focused = False

        def set_focused(self, v):
            self._focused = bool(v)
            state["focused"] = bool(v)

        def activate(self):
            state["activated"] += 1

    w = Card()
    w.resize(160, 90)
    w.show()
    QTest.qWaitForWindowExposed(w)
    QTest.mouseClick(w, Qt.MouseButton.LeftButton, pos=QPoint(20, 20))
    assert state["activated"] == 1
    w.close()


def test_plain_widget_still_gets_normal_mouse_event():
    app = _app()
    install_pointer_clicks(app)
    got = []

    class Plain(QWidget):
        def mousePressEvent(self, ev):
            got.append(ev.position().toPoint())

    w = Plain()
    w.resize(160, 90)
    w.show()
    QTest.qWaitForWindowExposed(w)
    QTest.mouseClick(w, Qt.MouseButton.LeftButton, pos=QPoint(25, 25))
    assert len(got) == 1
    w.close()


def test_install_is_idempotent():
    app = _app()
    app._tv_pointer_click_filter = None
    f1 = install_pointer_clicks(app)
    f2 = install_pointer_clicks(app)
    assert isinstance(f1, PointerClickFilter)
    assert f1 is f2
