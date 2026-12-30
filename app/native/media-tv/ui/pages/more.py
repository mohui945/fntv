"""更多页：对齐 Android 飞牛TV 原版（r3-76 / r3-79 / r3-80 / r3-81 / r3-82）。

结构（1280 截图坐标 ×1.5 折算到 1920 设计稿）：
  * 左上标题「更多」；第 1 行 4 张功能卡（设置 / 版本更新 / 意见反馈 / 帮助中心），
    第 2 行独立「关于飞牛」卡；卡片 359×351、列距 90；
  * 页脚居中「飞牛TV 版本号 x（服务版本 y）」（接口 sys/version 实时取）；
  * 关于飞牛 / 帮助中心 / 意见反馈是本页内的整屏子视图（页面内自绘，不用 QDialog）。
"""
from __future__ import annotations

import traceback

from PyQt6.QtCore import QPointF, QRect, QRectF, Qt, QTimer
from PyQt6.QtGui import (QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen, QPixmap)
from PyQt6.QtWidgets import QWidget

from ui import async_bg, theme as T
from ui.pages.base import Page
from ui.widgets import Focusable, draw_text

# ---------------------------------------------------------------- 设计稿尺寸（1920x1080）
MARGIN_X = 114
TITLE_Y = 76
TITLE_F = T.role("heading")
CARD_W = 359
CARD_H = 351
CARD_TOP = 176
CARD_GAP = 90
ROW2_TOP = 600
FOOTER_Y = 930
FOOTER_F = 24

CARD_BORDER = QColor("#2b2d33")
ICON_COLOR = QColor("#adafb4")
LABEL_COLOR = QColor("#b9bbc0")
WHITE = QColor("#fdfdfd")
INK = QColor("#14161a")
PANEL_BG = QColor("#222428")
DIM_TEXT = QColor("#a9acb3")

ABOUT_TEXT = ("影视TV 是 飞牛(fnOS) 为影视发烧友精心打造的互联网电视应用，支持智能媒体库、"
              "自动刮削影片信息、下载字幕、查看影片简介和评分等详情信息、蓝光杜比播放、"
              "跨平台跨设备同步，轻松打造私人影院。")
ICP_TEXT = "粤ICP备2023020469号-6A ｜ 视听备【2024】B6218"


# ---------------------------------------------------------------- 图标
def _icon_gear(p: QPainter, rect: QRect, color: QColor):
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    rf = QRectF(rect)
    c = rf.center()
    R = rf.width() * 0.5
    r_out = R * 0.64
    r_in = R * 0.30
    tooth_w = R * 0.20
    tooth_h = R * 0.26
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(color)
    for i in range(8):
        p.save()
        p.translate(c)
        p.rotate(45 * i)
        p.drawRoundedRect(QRectF(-tooth_w / 2, -r_out - tooth_h, tooth_w, tooth_h + R * 0.14),
                          tooth_w * 0.28, tooth_w * 0.28)
        p.restore()
    path = QPainterPath()
    path.setFillRule(Qt.FillRule.OddEvenFill)
    path.addEllipse(c, r_out, r_out)
    path.addEllipse(c, r_in, r_in)
    p.drawPath(path)
    p.restore()


def _icon_rocket(p: QPainter, rect: QRect, color: QColor):
    """火箭：竖直画好后整体旋转 -45°。"""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(color)
    rf = QRectF(rect)
    p.translate(rf.center())
    p.rotate(-42)
    w = rf.width() * 0.62     # 机身宽
    h = rf.height() * 0.92
    # 尾翼
    fin = QPainterPath()
    fin.moveTo(-w * 0.50, h * 0.14)
    fin.lineTo(-w * 1.05, h * 0.40)
    fin.lineTo(-w * 0.50, h * 0.36)
    fin.closeSubpath()
    p.drawPath(fin)
    fin2 = QPainterPath()
    fin2.moveTo(w * 0.50, h * 0.14)
    fin2.lineTo(w * 1.05, h * 0.40)
    fin2.lineTo(w * 0.50, h * 0.36)
    fin2.closeSubpath()
    p.drawPath(fin2)
    # 尾焰
    flame = QPainterPath()
    flame.moveTo(-w * 0.28, h * 0.36)
    flame.cubicTo(-w * 0.20, h * 0.56, -w * 0.06, h * 0.60, 0, h * 0.72)
    flame.cubicTo(w * 0.06, h * 0.60, w * 0.20, h * 0.56, w * 0.28, h * 0.36)
    flame.closeSubpath()
    p.drawPath(flame)
    # 机身（尖头 + 圆肩）
    body = QPainterPath()
    body.moveTo(0, -h * 0.50)
    body.cubicTo(w * 0.52, -h * 0.28, w * 0.50, h * 0.06, w * 0.34, h * 0.38)
    body.lineTo(-w * 0.34, h * 0.38)
    body.cubicTo(-w * 0.50, h * 0.06, -w * 0.52, -h * 0.28, 0, -h * 0.50)
    body.closeSubpath()
    p.drawPath(body)
    # 舷窗（挖背景色）
    p.setBrush(QColor("#15171b"))
    win = w * 0.40
    p.drawEllipse(QRectF(-win / 2, -h * 0.16, win, win))
    p.restore()


def _icon_feedback(p: QPainter, rect: QRect, color: QColor):
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    rf = QRectF(rect)
    w, h = rf.width(), rf.height()
    doc = QRectF(rf.left() + w * 0.16, rf.top() + h * 0.10, w * 0.56, h * 0.78)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(color)
    p.drawRoundedRect(doc, w * 0.06, w * 0.06)
    punch = QColor("#15171b")
    p.setBrush(punch)
    for i in range(3):
        y = doc.top() + doc.height() * (0.26 + 0.20 * i)
        p.drawRoundedRect(QRectF(doc.left() + doc.width() * 0.16, y,
                                 doc.width() * (0.68 - 0.12 * i), max(2.0, h * 0.045)),
                          h * 0.02, h * 0.02)
    p.setBrush(color)
    pen_path = QPainterPath()
    pen_path.moveTo(rf.left() + w * 0.54, rf.top() + h * 0.82)
    pen_path.lineTo(rf.left() + w * 0.86, rf.top() + h * 0.40)
    pen_path.lineTo(rf.left() + w * 0.78, rf.top() + h * 0.30)
    pen_path.lineTo(rf.left() + w * 0.46, rf.top() + h * 0.72)
    pen_path.closeSubpath()
    p.drawPath(pen_path)
    p.restore()


def _icon_help(p: QPainter, rect: QRect, color: QColor):
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    rf = QRectF(rect).adjusted(rect.width() * 0.05, rect.height() * 0.05,
                               -rect.width() * 0.05, -rect.height() * 0.05)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(color)
    p.drawEllipse(rf)
    p.setPen(QColor("#15171b"))
    p.setFont(T.F(46, QFont.Weight.DemiBold))
    p.drawText(rf, int(Qt.AlignmentFlag.AlignCenter), "?")
    p.restore()


def _icon_bull(p: QPainter, rect: QRect, color: QColor):
    """飞牛（fnOS）牛头图标占位：外扩双角 + 圆脸 + 眼睛。"""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    rf = QRectF(rect)
    w, h = rf.width(), rf.height()
    pen = QPen(color)
    pen.setWidthF(max(2.4, w * 0.065))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    # 左角：从头侧向外上方甩出，末端上翘
    left = QPainterPath()
    left.moveTo(rf.left() + w * 0.36, rf.top() + h * 0.40)
    left.cubicTo(rf.left() + w * 0.16, rf.top() + h * 0.30,
                 rf.left() + w * 0.07, rf.top() + h * 0.14,
                 rf.left() + w * 0.16, rf.top() + h * 0.09)
    p.drawPath(left)
    right = QPainterPath()
    right.moveTo(rf.left() + w * 0.64, rf.top() + h * 0.40)
    right.cubicTo(rf.left() + w * 0.84, rf.top() + h * 0.30,
                  rf.left() + w * 0.93, rf.top() + h * 0.14,
                  rf.left() + w * 0.84, rf.top() + h * 0.09)
    p.drawPath(right)
    # 脸
    face = QRectF(rf.left() + w * 0.26, rf.top() + h * 0.36, w * 0.48, h * 0.46)
    p.drawEllipse(face)
    # 眼睛
    p.setBrush(color)
    p.setPen(Qt.PenStyle.NoPen)
    eye = w * 0.070
    for fx in (0.40, 0.60):
        p.drawEllipse(QRectF(rf.left() + w * fx - eye / 2, face.center().y() - eye * 0.2,
                             eye, eye))
    p.restore()


ICON_PAINTERS = {
    "gear": _icon_gear,
    "rocket": _icon_rocket,
    "feedback": _icon_feedback,
    "help": _icon_help,
    "bull": _icon_bull,
}


class MoreCard(Focusable):
    """功能卡：原版无填充底色，只有一圈淡描边；聚焦时白色描边 + 内容变白。"""

    def __init__(self, key, title, subtitle="", icon="gear", parent=None):
        super().__init__((key, title, subtitle), parent)
        self.key = key
        self.title = title
        self.subtitle = subtitle
        self.icon = icon
        self.setFixedSize(T.S(CARD_W), T.S(CARD_H))
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)

    def ring_radius(self) -> int:
        return T.S(12)

    def paint_content(self, p: QPainter):
        w, h = T.S(CARD_W), T.S(CARD_H)
        p.setBrush(QColor(255, 255, 255, 10) if self.is_focused() else QColor(0, 0, 0, 0))
        p.setPen(QPen(WHITE, max(2.0, T.raw(2.6))) if self.is_focused()
                 else QPen(CARD_BORDER, max(1.0, T.raw(1.2))))
        p.drawRoundedRect(QRectF(1, 1, w - 2, h - 2), T.S(12), T.S(12))
        icon_size = T.S(96)
        color = WHITE if self.is_focused() else ICON_COLOR
        painter = ICON_PAINTERS.get(self.icon, _icon_gear)
        painter(p, QRect(int(w / 2 - icon_size / 2), T.S(100), icon_size, icon_size), color)
        label_color = WHITE if self.is_focused() else LABEL_COLOR
        draw_text(p, QRect(T.S(10), T.S(227), w - T.S(20), T.S(54)), self.title,
                  T.F_medium(34), label_color,
                  Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)
        if self.subtitle:
            draw_text(p, QRect(T.S(10), T.S(281), w - T.S(20), T.S(34)), self.subtitle,
                      T.F_normal(23), DIM_TEXT,
                      Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)


# ---------------------------------------------------------------- 页面内子视图
class _SubView(QWidget):
    """关于飞牛 / 帮助中心 / 意见反馈：整屏子视图（含二维码占位与页内 toast）。"""

    TITLE_F = T.role("heading")

    def __init__(self, page, parent=None):
        super().__init__(parent or page)
        self.page = page
        self.kind = ""            # about | help | feedback
        self.button_index = 0     # about 页两个按钮
        self._toast = ""
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self._clear_toast)
        self._qr_cache = {}
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.hide()

    # ---- 通用 ----
    def open(self, kind: str):
        self.kind = kind
        self.button_index = 0
        self._toast = ""
        self.setGeometry(0, 0, self.parent().width(), self.parent().height())
        self.show()
        self.raise_()
        self.update()

    def close(self):
        self.hide()

    def toast(self, text: str, ms: int = 1800):
        self._toast = text
        self._toast_timer.start(ms)
        self.update()

    def _clear_toast(self):
        self._toast = ""
        self.update()

    def handle_key(self, action: str) -> bool:
        try:
            if self.kind == "about":
                if action == "left":
                    self.button_index = 0
                    self.update()
                elif action == "right":
                    self.button_index = 1
                    self.update()
                elif action == "ok":
                    name = "隐私协议" if self.button_index == 0 else "服务条款"
                    self.toast("%s页面开发中" % name)
            return True
        except Exception:
            traceback.print_exc()
            return True

    def pointer_click(self, pos) -> bool:
        if self.kind == "about":
            for i, w in ((0, 321), (1, 306)):
                if self._about_button_rect(i, w).contains(pos):
                    self.button_index = i
                    self.handle_key("ok")
                    return True
        return True

    # ---- 绘制 ----
    def paintEvent(self, ev):
        try:
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            p.fillRect(self.rect(), T.BG)
            if self.kind == "about":
                self._paint_about(p)
            elif self.kind == "help":
                self._paint_help(p)
            elif self.kind == "feedback":
                self._paint_feedback(p)
            draw_text(p, QRect(T.S(MARGIN_X), T.S(TITLE_Y), T.S(900), T.S(70)),
                      {"about": "关于飞牛", "help": "帮助中心",
                       "feedback": "意见反馈"}.get(self.kind, ""),
                      T.F(self.TITLE_F, QFont.Weight.DemiBold), T.TEXT)
            if self._toast:
                f = T.F_medium(26)
                fm = QFontMetrics(f)
                tw = fm.horizontalAdvance(self._toast) + T.S(90)
                th = T.S(66)
                tr = QRect(int((self.width() - tw) / 2), int(self.height() - T.S(200)),
                           int(tw), int(th))
                p.setBrush(QColor(0, 0, 0, 205))
                p.setPen(QPen(QColor(255, 255, 255, 55), T.raw(1.2)))
                p.drawRoundedRect(QRectF(tr), T.S(12), T.S(12))
                draw_text(p, tr, self._toast, f, T.TEXT, Qt.AlignmentFlag.AlignCenter)
            p.end()
        except Exception:
            traceback.print_exc()

    def _paint_about(self, p: QPainter):
        ls = T.S(96)
        lx = T.S(MARGIN_X)
        ly = T.S(222)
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
        draw_text(p, QRect(lx + ls + T.S(18), ly - T.S(4), T.S(600), ls + T.S(8)), "影视TV",
                  T.F(60, QFont.Weight.DemiBold), T.TEXT)
        body_font = T.F_normal(32)
        # 原版文案区宽度 995（1280）→ 1492；按这个宽度折行得到 3 行
        lines = self._wrap(ABOUT_TEXT, body_font, T.S(1492))
        y = T.S(365)
        for line in lines:
            draw_text(p, QRect(T.S(MARGIN_X), y, self.width() - T.S(MARGIN_X) * 2, T.S(50)),
                      line, body_font, QColor("#d6d8dd"))
            y += T.S(84)
        for i, (name, w) in enumerate((("隐私协议", 321), ("服务条款", 306))):
            r = self._about_button_rect(i, w)
            focused = i == self.button_index
            p.setBrush(WHITE if focused else PANEL_BG)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(QRectF(r), T.S(10), T.S(10))
            draw_text(p, r, name, T.F_medium(30), INK if focused else DIM_TEXT,
                      Qt.AlignmentFlag.AlignCenter)
        draw_text(p, QRect(0, T.S(925), self.width(), T.S(40)), ICP_TEXT, T.F_normal(24),
                  T.TEXT_FAINT, Qt.AlignmentFlag.AlignCenter)

    def _about_button_rect(self, i: int, w: int) -> QRect:
        x = T.S(MARGIN_X) if i == 0 else T.S(MARGIN_X) + T.S(321) + T.S(72)
        return QRect(x, T.S(682), T.S(w), T.S(78))

    def _paint_help(self, p: QPainter):
        card = QRect(int((self.width() - T.S(519)) / 2), T.S(275), T.S(519), T.S(519))
        p.setBrush(WHITE)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(card), T.S(24), T.S(24))
        inner = card.adjusted(T.S(29), T.S(29), -T.S(29), -T.S(29))
        self._draw_qr(p, inner, seed=2023020469, logo=True)
        self._paint_caption(p, T.S(825), "手机扫码打开帮助中心", self.width() // 2, scan=True)

    def _paint_feedback(self, p: QPainter):
        items = ((575, "加入微信群，反馈意见"), (1340, "关注飞牛fnOS，了解最新消息"))
        for center_x, caption in items:
            cw = T.S(522)
            x = int(center_x * T.scale() - cw / 2)
            card = QRect(x, T.S(272), cw, T.S(524))
            p.setBrush(WHITE)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(QRectF(card), T.S(24), T.S(24))
            inner = card.adjusted(T.S(29), T.S(29), -T.S(29), -T.S(29))
            self._draw_qr(p, inner, seed=7919 + center_x, logo=True)
            self._paint_caption(p, T.S(826), caption, int(center_x * T.scale()), scan=False)

    def _paint_caption(self, p: QPainter, y: int, text: str, center_x: int, scan: bool):
        font = T.F_normal(30)
        fm = QFontMetrics(font)
        icon = T.S(34)
        gap = T.S(14)
        total = icon + gap + fm.horizontalAdvance(text)
        x = int(center_x - total / 2)
        rect = QRect(x, y, icon, icon)
        pen = QPen(T.TEXT_DIM)
        pen.setWidthF(max(1.6, T.raw(2.2)))
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        if scan:
            arm = icon * 0.34
            for dx, dy in ((0, 0), (1, 0), (0, 1), (1, 1)):
                bx = rect.left() + (rect.width() - arm) * dx
                by = rect.top() + (rect.height() - arm) * dy
                ax = arm if dx == 0 else -arm
                ay = arm if dy == 0 else -arm
                p.drawLine(QPointF(bx, by), QPointF(bx, by + ay))
                p.drawLine(QPointF(bx, by), QPointF(bx + ax, by))
        else:
            p.drawEllipse(QRectF(rect.left(), rect.top() + icon * 0.10, icon * 0.66, icon * 0.62))
            p.drawEllipse(QRectF(rect.left() + icon * 0.32, rect.top() + icon * 0.36,
                                 icon * 0.60, icon * 0.56))
        draw_text(p, QRect(x + icon + gap, y - T.S(2), self.width(), icon + T.S(4)), text,
                  font, QColor("#b9bbc0"))

    # ---- 二维码占位（棋盘格 + 三个定位角 + 中间 logo）----
    def _draw_qr(self, p: QPainter, rect: QRect, seed: int, logo: bool = True):
        key = (rect.width(), rect.height(), seed)
        pm = self._qr_cache.get(key)
        if pm is None:
            pm = self._make_qr(rect.width(), rect.height(), seed, logo)
            self._qr_cache[key] = pm
        p.drawPixmap(rect.topLeft(), pm)

    def _make_qr(self, w: int, h: int, seed: int, logo: bool) -> QPixmap:
        pm = QPixmap(max(1, w), max(1, h))
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        modules = 33
        cell = min(w, h) / float(modules)
        dark = QColor("#101014")
        state = seed & 0x7FFFFFFF

        def nxt():
            nonlocal state
            state = (state * 1103515245 + 12345) & 0x7FFFFFFF
            return state / float(0x7FFFFFFF)

        def in_finder(r, c):
            return ((r < 8 and c < 8) or (r < 8 and c >= modules - 8)
                    or (r >= modules - 8 and c < 8))

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(dark)
        for r in range(modules):
            for c in range(modules):
                if in_finder(r, c):
                    continue
                if nxt() < 0.45:
                    p.drawRect(QRectF(c * cell, r * cell, cell + 0.4, cell + 0.4))
        for r0, c0 in ((0, 0), (0, modules - 7), (modules - 7, 0)):
            p.setBrush(dark)
            p.drawRect(QRectF(c0 * cell, r0 * cell, cell * 7, cell * 7))
            p.setBrush(WHITE)
            p.drawRect(QRectF((c0 + 1) * cell, (r0 + 1) * cell, cell * 5, cell * 5))
            p.setBrush(dark)
            p.drawRect(QRectF((c0 + 2) * cell, (r0 + 2) * cell, cell * 3, cell * 3))
        if logo:
            side = min(w, h) * 0.22
            lx = (w - side) / 2
            ly = (h - side) / 2
            p.setBrush(WHITE)
            p.drawRoundedRect(QRectF(lx - side * 0.10, ly - side * 0.10,
                                     side * 1.20, side * 1.20), side * 0.22, side * 0.22)
            p.setBrush(T.ACCENT)
            p.drawRoundedRect(QRectF(lx, ly, side, side), side * 0.24, side * 0.24)
            tri = QPainterPath()
            cx, cy = lx + side / 2, ly + side / 2
            tri.moveTo(cx - side * 0.13, cy - side * 0.19)
            tri.lineTo(cx + side * 0.20, cy)
            tri.lineTo(cx - side * 0.13, cy + side * 0.19)
            tri.closeSubpath()
            p.setBrush(QColor("#ffffff"))
            p.drawPath(tri)
        p.end()
        return pm

    @staticmethod
    def _wrap(text: str, font: QFont, max_w: int) -> list:
        fm = QFontMetrics(font)
        lines, cur = [], ""
        for ch in text:
            if cur and fm.horizontalAdvance(cur + ch) > max_w:
                lines.append(cur)
                cur = ch
            else:
                cur += ch
        if cur:
            lines.append(cur)
        return lines


# ---------------------------------------------------------------- 页面
class MorePage(Page):
    CARD_SPECS = (
        ("settings", "设置", "", "gear"),
        ("update", "版本更新", "已是最新版本 V1.5.1", "rocket"),
        ("feedback", "意见反馈", "", "feedback"),
        ("help", "帮助中心", "", "help"),
    )

    def __init__(self, app_ctx, parent=None):
        super().__init__(app_ctx, parent)
        self.area = "row1"           # row1 | row2
        self.card_index = 0
        self._version = {"version": "", "mediasrvVersion": ""}
        self._version_loading = False
        self._toast = ""
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self._clear_toast)

        self.cards = []
        for key, title, subtitle, icon in self.CARD_SPECS:
            c = MoreCard(key, title, subtitle, icon, self)
            c.activated.connect(self._on_card)
            c.show()
            self.cards.append(c)
        self.about_card = MoreCard("about", "关于飞牛", "", "bull", self)
        self.about_card.activated.connect(self._on_card)
        self.about_card.show()
        self.subview = _SubView(self, self)
        self.subview.hide()

    # ---------------- 生命周期 ----------------
    def activate(self, payload=None):
        self.subview.close()
        self._toast = ""
        # 原版：每次进入更多页默认焦点都是第 1 张卡「设置」
        self.area = "row1"
        self.card_index = 0
        self._apply_focus()
        self._ensure_version()
        self._layout_children()
        self.update()

    def deactivate(self):
        self.subview.close()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._layout_children()

    def _layout_children(self):
        try:
            x = T.S(MARGIN_X)
            y = T.S(CARD_TOP)
            for c in self.cards:
                c.move(x, y)
                x += c.width() + T.S(CARD_GAP)
            self.about_card.move(T.S(MARGIN_X), T.S(ROW2_TOP))
            self.subview.setGeometry(0, 0, self.width(), self.height())
        except Exception:
            traceback.print_exc()

    # ---------------- 版本 ----------------
    def _ensure_version(self):
        if self._version_loading or self._version.get("version"):
            return
        self._version_loading = True
        async_bg.run_bg(self.ctx.api.sys_version, self._on_version, self._on_version_err)

    def _on_version(self, data):
        self._version_loading = False
        try:
            if isinstance(data, dict):
                self._version["version"] = str(data.get("version") or "")
                self._version["mediasrvVersion"] = str(data.get("mediasrvVersion") or "")
        except Exception:
            traceback.print_exc()
        self.update()

    def _on_version_err(self, err):
        self._version_loading = False
        print("[more] sys_version failed:", err)

    def version_text(self) -> str:
        v = self._version.get("version") or ""
        sv = self._version.get("mediasrvVersion") or ""
        if v and sv:
            return "版本号 %s（服务版本 %s）" % (v, sv)
        if v:
            return "版本号 %s" % v
        return "版本号 --（服务版本 --）"

    # ---------------- 焦点 ----------------
    def _apply_focus(self):
        for i, c in enumerate(self.cards):
            c.set_focused(self.area == "row1" and i == self.card_index)
        self.about_card.set_focused(self.area == "row2")

    def _current_card(self):
        if self.area == "row2":
            return self.about_card
        if 0 <= self.card_index < len(self.cards):
            return self.cards[self.card_index]
        return None

    def handle_key(self, action: str) -> bool:
        try:
            if self.subview.isVisible():
                if action == "back":
                    self.subview.close()
                    self._apply_focus()
                    self.update()
                    return True
                return self.subview.handle_key(action)
            if action == "back":
                self.navigate.emit("back", None)
                return True
            if self.area == "row1":
                if action == "left":
                    self.card_index = max(0, self.card_index - 1)
                    self._apply_focus()
                elif action == "right":
                    self.card_index = min(len(self.cards) - 1, self.card_index + 1)
                    self._apply_focus()
                elif action == "up":
                    return True
                elif action == "down":
                    self.area = "row2"
                    self._apply_focus()
                elif action == "ok":
                    card = self._current_card()
                    if card:
                        self._on_card(card.key)
                return True
            if action == "up":
                self.area = "row1"
                self._apply_focus()
            elif action == "ok":
                self._open_subview("about")
            return True
        except Exception:
            traceback.print_exc()
            return True

    # ---------------- 交互 ----------------
    def _on_card(self, key):
        if key == "settings":
            self.navigate.emit("settings", None)
        elif key == "update":
            self._show_toast("已是最新版本 V1.5.1")
        elif key == "feedback":
            self._open_subview("feedback")
        elif key == "help":
            self._open_subview("help")
        elif key == "about":
            self._open_subview("about")

    def _open_subview(self, kind: str):
        self._toast = ""
        self.subview.open(kind)

    def _show_toast(self, text: str, ms: int = 1800):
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
            w = self.width()
            draw_text(p, QRect(T.S(MARGIN_X), T.S(TITLE_Y), T.S(900), T.S(70)), "更多",
                      T.F(TITLE_F, QFont.Weight.DemiBold), T.TEXT)
            draw_text(p, QRect(0, T.S(FOOTER_Y), w, T.S(40)),
                      "影视TV 版本号 %s（服务版本 %s）" % (
                          self._version.get("version") or "--",
                          self._version.get("mediasrvVersion") or "--"),
                      T.F_normal(FOOTER_F), T.TEXT_FAINT, Qt.AlignmentFlag.AlignCenter)
            if self._toast:
                f = T.F_medium(26)
                fm = QFontMetrics(f)
                tw = fm.horizontalAdvance(self._toast) + T.S(90)
                th = T.S(66)
                tr = QRect(int((w - tw) / 2), int(self.height() - T.S(210)), int(tw), int(th))
                p.setBrush(QColor(0, 0, 0, 205))
                p.setPen(QPen(QColor(255, 255, 255, 55), T.raw(1.2)))
                p.drawRoundedRect(QRectF(tr), T.S(12), T.S(12))
                draw_text(p, tr, self._toast, f, T.TEXT, Qt.AlignmentFlag.AlignCenter)
            p.end()
        except Exception:
            traceback.print_exc()
