"""原生 TV 应用统一鼠标点击分发。

飞鼠 / 触控板把真实 X11 鼠标事件送进原生应用后，由这一份 QApplication
级事件过滤器统一处理：

1. 先找指针下最深的可见控件，逐级向上找实现了 ``pointer_click(QPoint)``
   的控件/页面；返回 True 表示已命中（自绘列表、键盘、设置页用这个）。
2. 否则，对带有 ``_focused`` / ``set_focused`` / ``activate`` 的可激活控件
   （Focusable、Pressable、MusicTabs、PillButton 等）直接调用 ``activate()``。
3. 都没命中就返回 False，让标准 Qt 控件（输入框等）照常收到鼠标事件。

这样各原生应用只需要在 main() 里安装一次，不用各自复制事件分发；
单页自绘页面只需按需提供一个 ``pointer_click`` 命中方法。
"""
from __future__ import annotations

import traceback

from PyQt6.QtCore import QEvent, QObject, Qt
from PyQt6.QtWidgets import QApplication

__all__ = ["PointerClickFilter", "install_pointer_clicks"]


def _is_activatable(widget) -> bool:
    if not hasattr(widget, "_focused"):
        return False
    return (callable(getattr(widget, "activate", None))
            and callable(getattr(widget, "set_focused", None)))


class PointerClickFilter(QObject):
    """把左键按下翻译成控件 activate() / 页面 pointer_click()。"""

    def eventFilter(self, obj, ev):
        try:
            if ev.type() != QEvent.Type.MouseButtonPress:
                return False
            if ev.button() != Qt.MouseButton.LeftButton:
                return False
            pos = ev.globalPosition().toPoint()
            widget = QApplication.widgetAt(pos)
            while widget is not None:
                local = widget.mapFromGlobal(pos)
                handler = getattr(widget, "pointer_click", None)
                if callable(handler):
                    if handler(local):
                        ev.accept()
                        return True
                if _is_activatable(widget):
                    widget.activate()
                    ev.accept()
                    return True
                if widget.isWindow():
                    break
                widget = widget.parentWidget()
        except Exception:
            traceback.print_exc()
        return False


def install_pointer_clicks(app=None):
    """安装一次全局点击过滤器；重复调用返回同一个对象。"""
    app = app or QApplication.instance()
    if app is None:
        return None
    existing = getattr(app, "_tv_pointer_click_filter", None)
    if existing is not None:
        return existing
    flt = PointerClickFilter(app)
    app.installEventFilter(flt)
    app._tv_pointer_click_filter = flt
    return flt
