"""页面基类：统一的按键接口 + 导航信号。"""
from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QPainter
from PyQt6.QtWidgets import QWidget

from ui import theme as T


class Page(QWidget):
    # (action, payload)
    navigate = pyqtSignal(str, object)
    # 根页面按返回 -> 退出应用
    request_exit = pyqtSignal()

    def __init__(self, app_ctx, parent=None):
        super().__init__(parent)
        self.ctx = app_ctx
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)

    # 生命周期
    def activate(self, payload=None):
        pass

    def deactivate(self):
        pass

    def on_screen_resized(self):
        pass

    # 按键：up/down/left/right/ok/back/menu/seek_fwd/seek_back/seek_far_fwd/seek_far_back
    def handle_key(self, action: str) -> bool:
        return False

    def paintEvent(self, ev):
        p = QPainter(self)
        p.fillRect(self.rect(), T.BG)
        p.end()
