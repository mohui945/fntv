"""全应用统一的音量 OSD 卡片（2.7.202）。

之前启动器、直播、音乐TV、影视TV 各有一套音量提示样式：启动器是纯文字卡片、
直播是顶端小标签、音乐TV 是居中黑底圆角卡片+橙色进度条、影视TV 是顶端蓝条。
这里把「居中的圆角卡片 + 文字 + 橙色进度条」做成唯一实现，供四者共用：

- 纯绘制函数 paint_volume_card()：给已有 QWidget.paintEvent 用（音乐TV）。
- VolumeCard 控件：
  - 传 parent：作为子控件（直播），native=True 时开 WA_NativeWindow 盖在 mpv 上。
  - 不传 parent：独立顶层窗（启动器 / 影视TV），override-redirect，不抢焦点。
尺寸/字号来自公共字号契约（按屏高缩放）：1080p 下卡片 420x150、字号 30（title 角色）；
4K 下 840x300、字号 60，与启动器/直播/影视/音乐使用同一缩放基准。
"""
from PyQt6.QtCore import Qt, QRect, QTimer
from PyQt6.QtGui import QColor, QFont, QPainter
from PyQt6.QtWidgets import QApplication, QWidget

from fntv_contracts import typography as C_TYPO

# 设计稿基准（1080p）：卡片 420x150，字号取公共契约的 title 角色（30px）
BASE_WIDTH = 420.0
BASE_HEIGHT = 150.0
FONT_BASE = float(C_TYPO.role_size("title"))


def scale_for_height(height):
    return C_TYPO.scale_for_height(height)


def paint_volume_card(p, rect, text, pct=None, muted=False, scale=None):
    """在 rect 内绘制统一的音量卡片。scale 为 None 时按 rect 宽度自动推导。"""
    if scale is None:
        scale = float(rect.height()) / BASE_HEIGHT
    s = max(0.1, float(scale))
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    inner = QRect(rect.left() + round(2 * s), rect.top() + round(2 * s),
                  rect.width() - round(4 * s), rect.height() - round(4 * s))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(0, 0, 0, 205))
    p.drawRoundedRect(inner, round(20 * s), round(20 * s))
    p.setPen(QColor("#f2f3f5"))
    f = QFont()
    f.setPixelSize(C_TYPO.role_px("title", s, 1))
    f.setWeight(QFont.Weight.DemiBold)
    p.setFont(f)
    text_rect = QRect(inner.left(), inner.top() + round(14 * s),
                      inner.width(), inner.height() - round(14 * s)
                      - (0 if pct is None else round(52 * s)))
    p.drawText(text_rect, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
               str(text or ""))
    # 进度条：只有真给了百分比才画。纯文字提示画空槽会看成「音量 0%」。
    if pct is not None:
        try:
            pv = max(0, min(100, int(round(float(pct)))))
        except Exception:  # noqa: BLE001
            pv = 0
        bar = QRect(inner.left() + round(30 * s), inner.bottom() - round(44 * s),
                    inner.width() - round(60 * s), round(12 * s))
        r = round(6 * s)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 50))
        p.drawRoundedRect(bar, r, r)
        if pv > 0:
            fill = QRect(bar.left(), bar.top(), max(r, int(bar.width() * pv / 100.0)),
                         bar.height())
            p.setBrush(QColor("#f26a3d") if not muted else QColor("#6d737d"))
            p.drawRoundedRect(fill, r, r)


class VolumeCard(QWidget):
    """统一音量卡片控件（子控件或独立顶层窗）。"""

    def __init__(self, parent=None, native=False, top_level=False):
        self._top_level = top_level or (parent is None)
        if self._top_level:
            super().__init__(None, Qt.WindowType.FramelessWindowHint
                             | Qt.WindowType.WindowStaysOnTopHint
                             | Qt.WindowType.X11BypassWindowManagerHint
                             | Qt.WindowType.WindowTransparentForInput
                             | Qt.WindowType.WindowDoesNotAcceptFocus)
        else:
            super().__init__(parent)
        if native:
            self.setAttribute(Qt.WidgetAttribute.WA_NativeWindow, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._text = ""
        self._pct = None
        self._muted = False
        self._center = True
        self._top_ratio = 0.08
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)
        self._scale = 1.0
        self.hide()

    def _screen_geometry(self):
        parent = self.parentWidget()
        if parent is not None:
            return parent.rect(), parent.mapToGlobal(parent.rect().topLeft())
        scr = self.screen() or QApplication.primaryScreen()
        return (scr.geometry(), scr.geometry().topLeft()) if scr else (QRect(0, 0, 1920, 1080), None)

    def _relayout(self):
        rect, origin = self._screen_geometry()
        s = scale_for_height(rect.height())
        self._scale = s
        w, h = round(BASE_WIDTH * s), round(BASE_HEIGHT * s)
        if self._top_level:
            # 顶层窗坐标是全局坐标
            x = origin.x() + (rect.width() - w) // 2 if origin is not None else (rect.width() - w) // 2
            y = origin.y() + (rect.height() - h) // 2 if origin is not None else (rect.height() - h) // 2
        else:
            x = (rect.width() - w) // 2
            y = (rect.height() - h) // 2 if self._center else round(rect.height() * self._top_ratio)
        self.setGeometry(int(x), int(y), int(w), int(h))

    def flash(self, text, pct=None, muted=False, ms=2000, center=True, top_ratio=0.08):
        self._text = str(text or "")
        self._pct = pct
        self._muted = bool(muted)
        self._center = center
        self._top_ratio = top_ratio
        self._relayout()
        if self._top_level:
            win_id = int(self.winId())
            self.show()
            self.raise_()
            self.update()
            # override-redirect 顶层窗不参与 WM 堆叠，用 xdotool 把它抬到最前
            try:
                import subprocess
                subprocess.run(["xdotool", "windowraise", str(win_id)],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               timeout=0.5, check=False)
            except Exception:  # noqa: BLE001
                pass
        else:
            self.show()
            self.raise_()
            self.update()
        self._timer.start(max(100, int(ms or 1500)))

    def paintEvent(self, _ev):
        p = QPainter(self)
        paint_volume_card(p, self.rect(), self._text, self._pct, self._muted,
                          scale=getattr(self, "_scale", None))
        p.end()
