"""账号管理页：对齐 Android 飞牛TV 原版（r3-83 / r3-85）。

  * 标题「账号管理」+ 右上「切换服务器」胶囊（聚焦=白底黑字）；
  * 服务器行：服务器名 + 地址；
  * 两张账号卡：左「＋ 添加用户」/ 右当前账号（头像 + 用户名 + 当前账号 + 退出登录胶囊）；
  * OK「切换服务器」→ 打开「选择影视服务器」覆盖层（背景模糊快照 + 暗化），
    左卡「＋ 添加服务器」（默认焦点）/ 右卡已发现服务器「NAS / host:port」，OK 选中即切换；
  * 退出登录仍是页面内确认层；确认后清空 token 并退出进程回电视桌面。
"""
from __future__ import annotations

import traceback

from PyQt6.QtCore import QRect, QRectF, Qt, QTimer
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import QWidget

from core.api import FsApi, FsApiError
from core.config import validate_server
from ui import async_bg, theme as T
from ui.pages.base import Page
from ui.widgets import Focusable, draw_icon, draw_text

# ---------------------------------------------------------------- 设计稿尺寸（1920x1080）
MARGIN_X = 96
TITLE_Y = 88
TITLE_F = T.role("heading")

PILL_TOP = 87
PILL_H = 84
PILL_F = 32

SERVER_ROW_Y = 232
SERVER_NAME_F = 32
SERVER_HOST_F = 26

CARD_TOP = 352
CARD_W = 340
CARD_H = 480
CARD_GAP = 52

PANEL_BG = QColor("#15171b")
ROW_BG = QColor("#222428")
WHITE = QColor("#fdfdfd")
INK = QColor("#14161a")
DIM = QColor("#9aa0a8")
TEXT_LIGHT = QColor("#b9bbc0")


class AccountCard(Focusable):
    W = CARD_W
    H = CARD_H

    def __init__(self, kind: str, data=None, parent=None):
        super().__init__(data, parent)
        self.kind = kind
        self.setFixedSize(T.S(self.W), T.S(self.H))
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)

    def ring_radius(self) -> int:
        return T.S(14)

    def paint_content(self, p: QPainter):
        w, h = T.S(self.W), T.S(self.H)
        p.setBrush(ROW_BG)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(0, 0, w, h), T.S(14), T.S(14))
        if self.kind == "add":
            self._paint_add(p, w, h)
        else:
            self._paint_current(p, w, h)

    def _paint_add(self, p: QPainter, w: int, h: int):
        d = T.S(126)
        cx, cy = w / 2, T.S(170)
        p.setBrush(QColor("#33353b"))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QRectF(cx - d / 2, cy - d / 2, d, d))
        pen = QPen(WHITE)
        pen.setWidthF(max(2.4, T.raw(3.4)))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        arm = d * 0.24
        p.drawLine(int(cx - arm), int(cy), int(cx + arm), int(cy))
        p.drawLine(int(cx), int(cy - arm), int(cx), int(cy + arm))
        draw_text(p, QRect(0, int(cy + d / 2 + T.S(34)), w, T.S(48)), "添加用户",
                  T.F_medium(34), WHITE, Qt.AlignmentFlag.AlignHCenter)

    def _paint_current(self, p: QPainter, w: int, h: int):
        data = self.data if isinstance(self.data, dict) else {}
        username = data.get("username") or "用户"
        d = T.S(126)
        cx, cy = w / 2, T.S(150)
        p.setBrush(QColor("#4a4d55"))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QRectF(cx - d / 2, cy - d / 2, d, d))
        icon = d * 0.52
        draw_icon(p, "person", QRect(int(cx - icon / 2), int(cy - icon / 2), int(icon), int(icon)),
                  WHITE, max(2.0, T.raw(3.0)))
        draw_text(p, QRect(T.S(14), int(cy + d / 2 + T.S(30)), w - T.S(28), T.S(50)), username,
                  T.F_medium(34), WHITE, Qt.AlignmentFlag.AlignHCenter)
        draw_text(p, QRect(T.S(14), int(cy + d / 2 + T.S(84)), w - T.S(28), T.S(36)), "当前账号",
                  T.F_normal(24), DIM, Qt.AlignmentFlag.AlignHCenter)
        # 退出登录胶囊
        pw, ph = T.S(250), T.S(74)
        pr = QRectF((w - pw) / 2, h - ph - T.S(44), pw, ph)
        p.setBrush(QColor(255, 255, 255, 26))
        p.setPen(QPen(QColor(255, 255, 255, 120), max(1.2, T.raw(1.6))))
        p.drawRoundedRect(pr, ph / 2, ph / 2)
        draw_text(p, QRect(int(pr.left()), int(pr.top()), int(pr.width()), int(pr.height())),
                  "退出登录", T.F_medium(26), WHITE, Qt.AlignmentFlag.AlignCenter)


class PillButton(QWidget):
    """右上角胶囊按钮（切换服务器）：聚焦时白底黑字。"""

    def __init__(self, text: str, parent=None):
        super().__init__(parent)
        self.text = text
        self._focused = False
        fm = QFontMetrics(T.F_medium(PILL_F))
        self.setFixedSize(fm.horizontalAdvance(text) + T.S(96), T.S(PILL_H))
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)

    def set_focused(self, v: bool):
        if self._focused != bool(v):
            self._focused = bool(v)
            self.update()

    def is_focused(self) -> bool:
        return self._focused

    def paintEvent(self, ev):
        try:
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            r = QRectF(self.rect())
            p.setBrush(WHITE if self._focused else ROW_BG)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
            draw_text(p, self.rect(), self.text, T.F_medium(PILL_F),
                      INK if self._focused else TEXT_LIGHT, Qt.AlignmentFlag.AlignCenter)
            p.end()
        except Exception:
            traceback.print_exc()


class LogoutConfirm(QWidget):
    """退出登录页面内确认层。index: 0 取消 / 1 退出登录。"""

    def __init__(self, page, parent=None):
        super().__init__(parent or page)
        self.page = page
        self.index = 0
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.hide()

    def _button_rect(self, i: int) -> QRect:
        w, h = T.S(240), T.S(80)
        gap = T.S(44)
        total = w * 2 + gap
        x = (self.width() - total) // 2 + i * (w + gap)
        y = (self.height() + T.S(420)) // 2 - h - T.S(56)
        return QRect(int(x), int(y), int(w), int(h))

    def pointer_click(self, pos) -> bool:
        for i in (0, 1):
            if self._button_rect(i).contains(pos):
                self.index = i
                if i == 1:
                    self.page._do_logout()
                else:
                    self.hide()
                    self.update()
                return True
        return True

    def paintEvent(self, ev):
        try:
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.fillRect(self.rect(), QColor(0, 0, 0, 185))
            pw, ph = T.S(780), T.S(420)
            x = (self.width() - pw) // 2
            y = (self.height() - ph) // 2
            p.setBrush(QColor("#222428"))
            p.setPen(QPen(QColor(255, 255, 255, 40), T.raw(1.5)))
            p.drawRoundedRect(QRectF(x, y, pw, ph), T.S(18), T.S(18))
            draw_text(p, QRect(x, y + T.S(58), pw, T.S(50)), "退出登录",
                      T.F(38, QFont.Weight.DemiBold), T.TEXT, Qt.AlignmentFlag.AlignCenter)
            draw_text(p, QRect(x + T.S(40), y + T.S(140), pw - T.S(80), T.S(40)),
                      "退出后将清除本地登录状态，返回电视桌面。", T.F_normal(24), DIM,
                      Qt.AlignmentFlag.AlignCenter)
            for i, label in enumerate(("取消", "退出登录")):
                r = self._button_rect(i)
                focused = i == self.index
                p.setBrush(WHITE if focused else QColor(255, 255, 255, 26))
                p.setPen(Qt.PenStyle.NoPen if focused else
                         QPen(QColor(255, 255, 255, 90), max(1.2, T.raw(1.5))))
                p.drawRoundedRect(QRectF(r), r.height() / 2, r.height() / 2)
                draw_text(p, r, label, T.F_medium(26), INK if focused else T.TEXT,
                          Qt.AlignmentFlag.AlignCenter)
            p.end()
        except Exception:
            traceback.print_exc()


class ServerSwitch(QWidget):
    """「选择影视服务器」覆盖层：背景是当前页模糊快照 + 暗化。"""

    def __init__(self, page, parent=None):
        super().__init__(parent or page)
        self.page = page
        self.index = 0                     # 0 添加服务器 / 1 已发现服务器
        self._bg = None
        self._toast = ""
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self._clear_toast)
        self._angle = 0
        self._spin_timer = QTimer(self)
        self._spin_timer.setInterval(80)
        self._spin_timer.timeout.connect(self._spin)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.hide()

    # ---- 打开/关闭 ----
    def open(self):
        try:
            pm = self.page.grab()
            if not pm.isNull():
                small = pm.scaled(max(1, pm.width() // 14), max(1, pm.height() // 14),
                                  Qt.AspectRatioMode.KeepAspectRatio,
                                  Qt.TransformationMode.SmoothTransformation)
                self._bg = small.scaled(pm.size(), Qt.AspectRatioMode.IgnoreAspectRatio,
                                        Qt.TransformationMode.SmoothTransformation)
            else:
                self._bg = None
        except Exception:
            self._bg = None
            traceback.print_exc()
        self.index = 0
        self._toast = ""
        self.setGeometry(0, 0, self.page.width(), self.page.height())
        self.show()
        self.raise_()
        self._spin_timer.start()
        self.update()

    def close(self):
        self._spin_timer.stop()
        self.hide()

    def _spin(self):
        try:
            self._angle = (self._angle + 30) % 360
            if self.isVisible():
                self.update(T.S(400), T.S(180), T.S(120), T.S(80))
        except Exception:
            traceback.print_exc()

    def toast(self, text: str, ms: int = 1800):
        self._toast = text
        self._toast_timer.start(ms)
        self.update()

    def _clear_toast(self):
        self._toast = ""
        self.update()

    def pointer_click(self, pos) -> bool:
        for i in (0, 1):
            if self._card_rect(i).contains(pos):
                self.index = i
                self.update()
                return self.handle_key("ok")
        return True

    # ---- 按键 ----
    def handle_key(self, action: str) -> bool:
        try:
            if action == "left":
                self.index = 0
                self.update()
            elif action == "right":
                self.index = 1
                self.update()
            elif action == "ok":
                if self.index == 0:
                    self.close()
                    self.page._start_add_server()
                else:
                    self.page._on_server_selected()
            return True
        except Exception:
            traceback.print_exc()
            return True

    # ---- 几何 ----
    def _card_rect(self, i: int) -> QRect:
        if i == 0:
            return QRect(T.S(93), T.S(285), T.S(326), T.S(480))
        return QRect(T.S(463), T.S(300), T.S(318), T.S(465))

    # ---- 绘制 ----
    def paintEvent(self, ev):
        try:
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            if self._bg is not None and not self._bg.isNull():
                p.drawPixmap(0, 0, self._bg)
            p.fillRect(self.rect(), QColor(8, 8, 11, 205))
            # 品牌
            ls = T.S(90)
            lx, ly = T.S(96), T.S(58)
            p.setBrush(T.ACCENT)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(QRectF(lx, ly, ls, ls), T.S(24), T.S(24))
            tri = QPainterPath()
            cx, cy = lx + ls / 2, ly + ls / 2
            tri.moveTo(cx - ls * 0.13, cy - ls * 0.19)
            tri.lineTo(cx + ls * 0.20, cy)
            tri.lineTo(cx - ls * 0.13, cy + ls * 0.19)
            tri.closeSubpath()
            p.setBrush(QColor("#ffffff"))
            p.drawPath(tri)
            draw_text(p, QRect(lx + ls + T.S(18), ly - T.S(6), T.S(560), ls + T.S(12)), "影视TV",
                      T.F(58, QFont.Weight.DemiBold), T.TEXT)
            # 标题 + 加载圈
            title_font = T.F_medium(46)
            draw_text(p, QRect(T.S(99), T.S(198), T.S(600), T.S(60)), "选择影视服务器",
                      title_font, T.TEXT)
            fm = QFontMetrics(title_font)
            sx = T.S(99) + fm.horizontalAdvance("选择影视服务器") + T.S(18)
            self._paint_spinner(p, QRectF(sx, T.S(212), T.S(42), T.S(42)))
            # 两张卡
            self._paint_add_card(p, self._card_rect(0))
            self._paint_server_card(p, self._card_rect(1))
            if self._toast:
                f = T.F_medium(26)
                fm2 = QFontMetrics(f)
                tw = fm2.horizontalAdvance(self._toast) + T.S(90)
                th = T.S(66)
                tr = QRect(int((self.width() - tw) / 2), int(self.height() - T.S(180)),
                           int(tw), int(th))
                p.setBrush(QColor(0, 0, 0, 205))
                p.setPen(QPen(QColor(255, 255, 255, 55), T.raw(1.2)))
                p.drawRoundedRect(QRectF(tr), T.S(12), T.S(12))
                draw_text(p, tr, self._toast, f, T.TEXT, Qt.AlignmentFlag.AlignCenter)
            p.end()
        except Exception:
            traceback.print_exc()

    def _paint_spinner(self, p: QPainter, rect: QRectF):
        pen = QPen(QColor(255, 255, 255, 70))
        pen.setWidthF(max(2.0, T.raw(3.0)))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(rect.adjusted(T.raw(3), T.raw(3), -T.raw(3), -T.raw(3)))
        pen.setColor(T.TEXT)
        p.setPen(pen)
        p.drawArc(rect.adjusted(T.raw(3), T.raw(3), -T.raw(3), -T.raw(3)),
                  int(-self._angle * 16), int(100 * 16))

    def _paint_card_bg(self, p: QPainter, r: QRect, focused: bool):
        p.setBrush(QColor("#2c2c33"))
        p.setPen(QPen(WHITE, max(2.0, T.raw(2.8))) if focused
                 else QPen(QColor(255, 255, 255, 22), max(1.0, T.raw(1.2))))
        p.drawRoundedRect(QRectF(r), T.S(12), T.S(12))

    def _paint_add_card(self, p: QPainter, r: QRect):
        self._paint_card_bg(p, r, self.index == 0)
        d = T.S(120)
        cx = r.center().x()
        cy = r.top() + T.S(175)
        p.setBrush(QColor("#3a3a41"))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QRectF(cx - d / 2, cy - d / 2, d, d))
        pen = QPen(WHITE)
        pen.setWidthF(max(2.2, T.raw(3.2)))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        arm = d * 0.24
        p.drawLine(int(cx - arm), int(cy), int(cx + arm), int(cy))
        p.drawLine(int(cx), int(cy - arm), int(cx), int(cy + arm))
        draw_text(p, QRect(r.x(), r.top() + T.S(300), r.width(), T.S(50)), "添加服务器",
                  T.F_medium(34), WHITE, Qt.AlignmentFlag.AlignHCenter)

    def _paint_server_card(self, p: QPainter, r: QRect):
        self._paint_card_bg(p, r, self.index == 1)
        # 服务器堆叠图标（蓝色三层）
        iw, ih = T.S(140), T.S(132)
        ix = r.center().x() - iw / 2
        iy = r.top() + T.S(54)
        for i in range(3):
            unit = QRectF(ix + i * T.S(6), iy + i * (ih / 3), iw - i * T.S(12), ih / 3 - T.S(6))
            p.setBrush(QColor("#5b8ee0") if i % 2 == 0 else QColor("#4a7ac9"))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(unit, T.S(6), T.S(6))
            p.setBrush(QColor(255, 255, 255, 190))
            for j in range(2):
                dd = T.S(7)
                p.drawEllipse(QRectF(unit.right() - T.S(22) - j * T.S(18),
                                     unit.center().y() - dd / 2, dd, dd))
        name = self.page._server_label()
        draw_text(p, QRect(r.x(), r.top() + T.S(268), r.width(), T.S(44)), name,
                  T.F_medium(30), WHITE, Qt.AlignmentFlag.AlignHCenter)
        draw_text(p, QRect(r.x(), r.top() + T.S(316), r.width(), T.S(40)),
                  self.page._host_label(), T.F_normal(24), DIM, Qt.AlignmentFlag.AlignHCenter)



class TextEntry(QWidget):
    """电视端文本输入层：遥控器方向键选字符，不依赖系统软键盘。

    支持三套键盘：小写 / 大写 / 数字符号（地址要用的 ``. : / - _ @`` 都在
    符号页），底部固定「切换 / 退格 / 清空 / 取消 / 完成」。
    """

    PAGE_LOWER = (
        "abcdef", "ghijkl", "mnopqr", "stuvwx", "yz1234",
    )
    PAGE_UPPER = (
        "ABCDEF", "GHIJKL", "MNOPQR", "STUVWX", "YZ1234",
    )
    PAGE_SYMBOL = (
        "123456", "7890.:", "/-_@+=", "~!#$%&", "*()[]}",
    )
    ACTIONS = ("切换", "退格", "清空", "取消", "完成")

    def __init__(self, page, parent=None):
        super().__init__(parent or page)
        self.page = page
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.hide()
        self.title = ""
        self.hint = ""
        self.value = ""
        self.secret = False
        self.max_len = 120
        self.on_done = None
        self.page_index = 0       # 0 小写 / 1 大写 / 2 符号
        self.row = 0
        self.col = 0
        self.action_index = 0
        self.in_actions = False

    # ---------------- 打开 / 关闭 ----------------
    def open(self, title: str, value: str, secret: bool, hint: str, on_done, max_len: int = 120):
        self.title = title
        self.value = value or ""
        self.secret = bool(secret)
        self.hint = hint
        self.on_done = on_done
        self.max_len = max_len
        self.page_index = 0
        self.row = 0
        self.col = 0
        self.action_index = 0
        self.in_actions = False
        self.setGeometry(0, 0, self.page.width(), self.page.height())
        self.show()
        self.raise_()
        self.update()

    def close(self):
        self.hide()

    # ---------------- 布局 ----------------
    def _panel(self) -> QRect:
        pw, ph = T.S(1180), T.S(900)
        return QRect(max(0, (self.width() - pw) // 2),
                     max(0, (self.height() - ph) // 2), pw, ph)

    def _field_rect(self) -> QRect:
        pr = self._panel()
        return QRect(pr.x() + T.S(90), pr.y() + T.S(190), pr.width() - T.S(180), T.S(96))

    def _keys_top(self) -> int:
        return self._panel().y() + T.S(330)

    def _key_size(self) -> int:
        return T.S(80)

    def _key_gap(self) -> int:
        return T.S(9)

    def _key_rect(self, row: int, col: int) -> QRect:
        k, g = self._key_size(), self._key_gap()
        total = 6 * k + 5 * g
        x = self._panel().center().x() - total // 2 + col * (k + g)
        y = self._keys_top() + row * (k + g)
        return QRect(x, y, k, k)

    def _action_rects(self):
        aw, ah, gap = T.S(190), T.S(72), T.S(18)
        total = len(self.ACTIONS) * aw + (len(self.ACTIONS) - 1) * gap
        y = self._panel().bottom() - T.S(128)
        x0 = self._panel().center().x() - total // 2
        return [QRect(x0 + i * (aw + gap), y, aw, ah) for i in range(len(self.ACTIONS))]

    # ---------------- 键盘 ----------------
    def _rows(self):
        if self.page_index == 0:
            return self.PAGE_LOWER
        if self.page_index == 1:
            return self.PAGE_UPPER
        return self.PAGE_SYMBOL

    def _selected_char(self) -> str:
        rows = self._rows()
        if 0 <= self.row < len(rows) and 0 <= self.col < len(rows[self.row]):
            return rows[self.row][self.col]
        return ""

    def _append(self, ch: str):
        if not ch or len(self.value) >= self.max_len:
            return
        self.value += ch
        self.update(self._field_rect())

    def _backspace(self):
        self.value = self.value[:-1]
        self.update(self._field_rect())

    def _activate(self):
        if self.in_actions:
            action = self.ACTIONS[self.action_index]
            if action == "切换":
                self.page_index = (self.page_index + 1) % 3
                self.row = self.col = 0
            elif action == "退格":
                self._backspace()
            elif action == "清空":
                self.value = ""
            elif action == "取消":
                self.close()
                return
            else:  # 完成
                value = self.value
                cb = self.on_done
                self.close()
                if cb:
                    cb(value)
                return
        else:
            self._append(self._selected_char())
        self.update()

    def pointer_click(self, pos) -> bool:
        """统一鼠标点击：点字符键输入，点底部动作键执行。"""
        for i, r in enumerate(self._action_rects()):
            if r.contains(pos):
                self.in_actions = True
                self.action_index = i
                self._activate()
                return True
        rows = self._rows()
        for ri in range(len(rows)):
            for ci in range(len(rows[ri])):
                if self._key_rect(ri, ci).contains(pos):
                    self.in_actions = False
                    self.row, self.col = ri, ci
                    self._activate()
                    return True
        return True

    # ---------------- 按键 ----------------
    def handle_key(self, action: str) -> bool:
        try:
            if action == "back":
                self.close()
                return True
            if action == "ok":
                self._activate()
                return True
            if action in ("left", "right", "up", "down"):
                self._move(action)
                self.update()
            return True
        except Exception:
            traceback.print_exc()
            return True

    def _move(self, action: str):
        rows = self._rows()
        if self.in_actions:
            if action == "left":
                self.action_index = max(0, self.action_index - 1)
            elif action == "right":
                self.action_index = min(len(self.ACTIONS) - 1, self.action_index + 1)
            elif action == "up":
                self.in_actions = False
                self.row = len(rows) - 1
                self.col = min(self.col, len(rows[-1]) - 1)
            return
        if action == "left":
            self.col = max(0, self.col - 1)
        elif action == "right":
            self.col = min(len(rows[self.row]) - 1, self.col + 1)
        elif action == "up":
            if self.row == 0:
                return
            self.row -= 1
            self.col = min(self.col, len(rows[self.row]) - 1)
        elif action == "down":
            if self.row < len(rows) - 1:
                self.row += 1
                self.col = min(self.col, len(rows[self.row]) - 1)
            else:
                self.in_actions = True
                self.action_index = len(self.ACTIONS) - 1

    # ---------------- 绘制 ----------------
    def paintEvent(self, ev):
        try:
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.fillRect(self.rect(), QColor(4, 5, 8, 220))
            pr = self._panel()
            p.setBrush(QColor("#17191e"))
            p.setPen(QPen(QColor(255, 255, 255, 45), T.raw(1.2)))
            p.drawRoundedRect(QRectF(pr), T.S(20), T.S(20))

            draw_text(p, QRect(pr.x() + T.S(90), pr.y() + T.S(52), pr.width() - T.S(180), T.S(64)),
                      self.title, T.F(40, QFont.Weight.DemiBold), T.TEXT)
            if self.hint:
                draw_text(p, QRect(pr.x() + T.S(90), pr.y() + T.S(118), pr.width() - T.S(180), T.S(40)),
                          self.hint, T.F_normal(23), DIM)

            fr = self._field_rect()
            p.setBrush(QColor("#0f1115"))
            p.setPen(QPen(QColor(255, 255, 255, 110), T.raw(1.6)))
            p.drawRoundedRect(QRectF(fr), T.S(12), T.S(12))
            if self.value:
                shown = "•" * len(self.value) if self.secret else self.value
                color = T.TEXT
            else:
                shown = "点按遥控器方向键输入"
                color = DIM
            draw_text(p, fr.adjusted(T.S(26), 0, -T.S(26), 0), shown, T.F_normal(32), color,
                      Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)

            rows = self._rows()
            for ri, row in enumerate(rows):
                for ci, ch in enumerate(row):
                    r = self._key_rect(ri, ci)
                    focused = (not self.in_actions) and self.row == ri and self.col == ci
                    p.setBrush(WHITE if focused else QColor("#262932"))
                    p.setPen(Qt.PenStyle.NoPen if focused else QPen(QColor(255, 255, 255, 35), T.raw(1.1)))
                    p.drawRoundedRect(QRectF(r), T.S(10), T.S(10))
                    draw_text(p, r, ch, T.F_medium(34), INK if focused else T.TEXT,
                              Qt.AlignmentFlag.AlignCenter)

            for i, label in enumerate(self.ACTIONS):
                r = self._action_rects()[i]
                focused = self.in_actions and self.action_index == i
                primary = label == "完成"
                p.setBrush(WHITE if focused else (T.ACCENT if primary else QColor("#2a2d35")))
                p.setPen(Qt.PenStyle.NoPen)
                p.drawRoundedRect(QRectF(r), r.height() / 2, r.height() / 2)
                draw_text(p, r, label, T.F_medium(25),
                          INK if focused else (WHITE if primary else TEXT_LIGHT),
                          Qt.AlignmentFlag.AlignCenter)
            p.end()
        except Exception:
            traceback.print_exc()


class AccountPage(Page):
    def __init__(self, app_ctx, parent=None):
        super().__init__(app_ctx, parent)
        self.area = "cards"       # cards | switch
        self.card_index = 1       # 默认焦点：当前账号卡
        self._server_name = ""
        self._server_loading = False
        self._toast = ""
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self._clear_toast)

        self.add_card = AccountCard("add", {}, self)
        self.current_card = AccountCard("current", {"username": ""}, self)
        for c in (self.add_card, self.current_card):
            c.activated.connect(self._on_card)
            c.show()
        self.switch_btn = PillButton("切换服务器", self)
        self.switch_btn.show()
        self.confirm = LogoutConfirm(self, self)
        self.confirm.hide()
        self.server_switch = ServerSwitch(self, self)
        self.server_switch.hide()
        self.entry = TextEntry(self, self)
        self.entry.hide()

    # ---------------- 生命周期 ----------------
    def activate(self, payload=None):
        self.area = "cards"
        self.card_index = 1
        self.confirm.hide()
        self.server_switch.close()
        self.entry.close()
        self._toast = ""
        self.current_card.data = {"username": self.ctx.config.get("username") or ""}
        self._apply_focus()
        self._ensure_server_info()
        self._layout_children()
        self.update()

    def deactivate(self):
        self.confirm.hide()
        self.server_switch.close()
        self.entry.close()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._layout_children()

    def _layout_children(self):
        try:
            w, h = self.width(), self.height()
            self.add_card.move(T.S(MARGIN_X), T.S(CARD_TOP))
            self.current_card.move(T.S(MARGIN_X + CARD_W + CARD_GAP), T.S(CARD_TOP))
            self.switch_btn.move(w - T.S(MARGIN_X) - self.switch_btn.width(), T.S(PILL_TOP))
            self.confirm.setGeometry(0, 0, w, h)
            self.server_switch.setGeometry(0, 0, w, h)
            self.entry.setGeometry(0, 0, w, h)
        except Exception:
            traceback.print_exc()

    # ---------------- 数据 ----------------
    def _ensure_server_info(self):
        if self._server_loading or self._server_name:
            return
        self._server_loading = True
        async_bg.run_bg(self.ctx.api.server_info, self._on_server, self._on_server_err)

    def _on_server(self, data):
        self._server_loading = False
        try:
            if isinstance(data, dict):
                self._server_name = str(data.get("name") or "")
        except Exception:
            traceback.print_exc()
        self.update()

    def _on_server_err(self, err):
        self._server_loading = False
        print("[account] server_info failed:", err)

    def _server_label(self) -> str:
        return self._server_name or self.ctx.provider.server_name or "飞牛影视服务器"

    def _host_label(self) -> str:
        s = (self.ctx.config.server or "").strip()
        if "://" in s:
            s = s.split("://", 1)[1]
        return s.rstrip("/")

    # ---------------- 焦点 ----------------
    def _apply_focus(self):
        self.add_card.set_focused(self.area == "cards" and self.card_index == 0)
        self.current_card.set_focused(self.area == "cards" and self.card_index == 1)
        self.switch_btn.set_focused(self.area == "switch")

    def pointer_click(self, pos) -> bool:
        """统一鼠标点击：账号卡片由通用激活处理，这里处理右上「切换服务器」。"""
        if self.entry.isVisible() or self.server_switch.isVisible() or self.confirm.isVisible():
            return False
        if self.switch_btn.geometry().contains(pos):
            self.area = "switch"
            self._apply_focus()
            self._open_server_switch()
            return True
        return False

    # ---------------- 按键 ----------------
    def handle_key(self, action: str) -> bool:
        try:
            if self.entry.isVisible():
                return self.entry.handle_key(action)
            if self.server_switch.isVisible():
                if action == "back":
                    self.server_switch.close()
                    self._apply_focus()
                    self.update()
                    return True
                return self.server_switch.handle_key(action)
            if self.confirm.isVisible():
                if action == "back":
                    self.confirm.hide()
                    self.confirm.update()
                elif action == "left":
                    self.confirm.index = 0
                    self.confirm.update()
                elif action == "right":
                    self.confirm.index = 1
                    self.confirm.update()
                elif action == "ok":
                    if self.confirm.index == 1:
                        self._do_logout()
                    else:
                        self.confirm.hide()
                        self.confirm.update()
                return True
            if action == "back":
                self.navigate.emit("back", None)
                return True
            if self.area == "switch":
                if action == "down":
                    self.area = "cards"
                    self._apply_focus()
                elif action == "ok":
                    self._open_server_switch()
                return True
            # 账号卡
            if action == "left":
                self.card_index = max(0, self.card_index - 1)
                self._apply_focus()
            elif action == "right":
                self.card_index = min(1, self.card_index + 1)
                self._apply_focus()
            elif action == "up":
                self.area = "switch"
                self._apply_focus()
            elif action == "ok":
                self._on_card(None)
            return True
        except Exception:
            traceback.print_exc()
            return True

    # ---------------- 交互 ----------------
    def _on_card(self, data):
        if self.area == "cards" and self.card_index == 0:
            self._start_add_user()
            return
        self.confirm.index = 0
        self.confirm.setGeometry(0, 0, self.width(), self.height())
        self.confirm.show()
        self.confirm.raise_()
        self.confirm.update()

    # ---------------- 添加账号 / 服务器 ----------------
    def _start_add_user(self):
        current = self.ctx.config.get("username") or ""
        self.entry.open(
            "添加用户", current, False,
            "输入飞牛影视的账号（NAS 用户名）", self._ask_password,
            max_len=48)

    def _ask_password(self, username: str):
        user = (username or "").strip()
        if not user:
            self._show_toast("账号不能为空")
            return
        self.entry.open(
            "输入密码", "", True,
            "输入 %s 的影视密码（与 NAS 密码相同）" % user, 
            lambda pwd: self._apply_account(user, pwd),
            max_len=128)

    def _apply_account(self, username: str, password: str):
        if not password:
            self._show_toast("密码不能为空")
            return
        if not self.ctx.config.server:
            self._show_toast("请先添加影视服务器")
            self._start_add_server()
            return
        self._show_toast("正在登录 %s…" % username)

        def work():
            api = self.ctx.api
            api.base = self.ctx.config.server
            api.token = ""
            token = api.login(username, password)
            return token

        def ok(token):
            self.ctx.config.set("username", username)
            self.ctx.config.set("password", password)
            self.ctx.config.set("token", token)
            self.ctx.config.save()
            self.ctx.login_error = ""
            self.current_card.data = {"username": username}
            self._show_toast("已登录 %s" % username, 1200)
            QTimer.singleShot(500, lambda: self.navigate.emit("home", None))

        def fail(err):
            self.ctx.config.set("token", "")
            self.ctx.config.save()
            msg = str(err)
            if "Password Incorrect" in msg or "Invalid Params" in msg:
                msg = "账号或密码不对，或影视服务还没初始化"
            self._show_toast("登录失败：%s" % msg, 3200)

        async_bg.run_bg(work, ok, fail)

    def _start_add_server(self):
        current = self.ctx.config.server or ""
        self.entry.open(
            "添加服务器", current, False,
            "填 IP，自动补全", self._apply_server,
            max_len=160)

    def _apply_server(self, raw: str):
        try:
            server = validate_server(raw)
        except ValueError as e:
            self._show_toast(str(e), 2400)
            return
        self._show_toast("正在连接 %s…" % server, 1600)

        def work():
            # 只验证“这个地址确实是一台影视服务”；初始化/登录失败由后面的
            # 账号流程给出更准确的提示，不在这里一刀切拒绝。
            api = FsApi(server, timeout=6)
            try:
                api.get("/v/api/v1/sys/version")
                return True
            except FsApiError as e:
                msg = (e.msg or "").lower()
                if e.status is None and any(k in msg for k in
                                            ("timed out", "refused", "name or service",
                                             "no route", "network is unreachable")):
                    raise
                return True

        def ok(_):
            self.ctx.config.set("server", server)
            self.ctx.config.set("token", "")
            self.ctx.config.save()
            self.ctx.api.base = server
            self.ctx.api.token = ""
            try:
                self.ctx.provider._cache.clear()
                self.ctx.provider.server_name = ""
            except Exception:
                pass
            self._server_name = ""
            self._server_loading = False
            self._toast = ""
            self.update()
            user = self.ctx.config.get("username") or ""
            pwd = self.ctx.config.get("password") or ""
            if user and pwd:
                self._apply_account(user, pwd)
            else:
                self._start_add_user()

        def fail(err):
            self._show_toast("连不上：%s" % err, 3200)

        async_bg.run_bg(work, ok, fail)

    def _open_server_switch(self):
        self.server_switch.open()

    def _on_server_selected(self):
        name = self._server_label()
        host = self._host_label()
        self.server_switch.close()
        self._apply_focus()
        self._show_toast("已切换到 %s（%s）" % (name, host))

    def _do_logout(self):
        try:
            self.ctx.config.set("token", "")
            self.ctx.config.save()
        except Exception:
            traceback.print_exc()
        try:
            self.ctx.api.token = ""
        except Exception:
            traceback.print_exc()
        try:
            self.confirm.hide()
        except Exception:
            traceback.print_exc()
        self.request_exit.emit()

    def _show_toast(self, text: str, ms: int = 1900):
        self._toast = text
        self._toast_timer.start(ms)
        self.update()

    def _clear_toast(self):
        self._toast = ""
        self.update()

    # ---------------- 绘制 ----------------
    def paintEvent(self, ev):
        try:
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.fillRect(self.rect(), T.BG)
            w, h = self.width(), self.height()
            draw_text(p, QRect(T.S(MARGIN_X), T.S(TITLE_Y), T.S(760), T.S(70)), "账号管理",
                      T.F(TITLE_F, QFont.Weight.DemiBold), T.TEXT)
            self._paint_server_row(p)
            if self._toast:
                f = T.F_medium(26)
                fm = QFontMetrics(f)
                tw = fm.horizontalAdvance(self._toast) + T.S(90)
                th = T.S(66)
                tr = QRect(int((w - tw) / 2), int(h - T.S(190)), int(tw), int(th))
                p.setBrush(QColor(0, 0, 0, 205))
                p.setPen(QPen(QColor(255, 255, 255, 55), T.raw(1.2)))
                p.drawRoundedRect(QRectF(tr), T.S(12), T.S(12))
                draw_text(p, tr, self._toast, f, T.TEXT, Qt.AlignmentFlag.AlignCenter)
            p.end()
        except Exception:
            traceback.print_exc()

    def _paint_server_row(self, p: QPainter):
        y = T.S(SERVER_ROW_Y)
        name = self._server_label()
        name_font = T.F_medium(SERVER_NAME_F)
        draw_text(p, QRect(T.S(MARGIN_X), y, T.S(420), T.S(48)), name, name_font, T.TEXT)
        fm = QFontMetrics(name_font)
        host_x = T.S(MARGIN_X) + min(T.S(420), fm.horizontalAdvance(name)) + T.S(32)
        draw_text(p, QRect(host_x, y, T.S(560), T.S(48)), self._host_label(),
                  T.F_normal(SERVER_HOST_F), DIM)
