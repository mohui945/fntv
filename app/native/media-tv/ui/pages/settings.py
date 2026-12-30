"""设置页：对齐 Android 飞牛TV 原版（r3-77 / r3-78）。

结构（1280 截图坐标 ×1.5 折算到 1920 设计稿）：
  * 左侧 555 宽深色导航列：「设置」标题 + 「播放偏好 / 外观」两项（整块高亮，聚焦时白底黑字）；
  * 播放偏好：两组「首选字幕语言」「首选音频语言」+ 说明文案 + 3 个选项（右侧 ✓）；
  * 外观：左侧海报样式预览（评分 8.8 / 已观看 / 4K·1080），右侧 3 个开关（评分 / 「已观看」标记 / 分辨率）；
  * 只有这两栏（原版无第三栏）。OK 直接生效，偏好写本地 settings.json。
"""
from __future__ import annotations

import json
import os
import traceback

from PyQt6.QtCore import QRect, QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen

from ui import theme as T
from ui.pages.base import Page
from ui.widgets import draw_text

# ---------------------------------------------------------------- 设计稿尺寸（1920x1080）
LEFT_W = 555
TITLE_X = 63
TITLE_Y = 76
TITLE_F = T.role("heading")

NAV_X = 57
NAV_TOP = 193
NAV_W = 452
NAV_H = 84
NAV_GAP = 15

RIGHT_X = 610
RIGHT_W = 1230
GROUP_TITLE_Y = (80, 584)
GROUP_DESC_Y = (130, 634)
OPT_TOP = (180, 684)
OPT_H = 85
OPT_STEP = 118
OPT_F = T.role("subtitle")
GROUP_TITLE_F = T.role("title")
DESC_F = T.role("body")
OPT_TEXT_X = 56        # 选项文字相对行左边距
CHECK_RIGHT = 60       # ✓ 相对行右边距

PREVIEW_X = 622
PREVIEW_Y = 150
PREVIEW_W = 240
PREVIEW_H = 375

SWITCH_X = 910
SWITCH_W = 930
SWITCH_Y0 = 165
SWITCH_STEP = 124
SWITCH_H = 99
SWITCH_F = T.role("subtitle")

PANEL_BG = QColor("#15171b")
ROW_BG = QColor("#222428")
WHITE = QColor("#fdfdfd")
INK = QColor("#14161a")
TEXT_LIGHT = QColor("#b9bbc0")
DIM = QColor("#9aa0a8")
TRACK_ON = QColor("#4073d1")
TRACK_OFF = QColor("#3a3d45")

LANG_OPTIONS = (("任意语言", "auto"), ("简体中文", "zh-CN"), ("English", "en"))
SWITCH_SPECS = (("score", "评分"), ("watched", "“已观看”标记"), ("resolution", "分辨率"))
NAV_LABELS = ("播放偏好", "外观")


# ---------------------------------------------------------------- 小图标
def _icon_play_circle(p: QPainter, rect: QRect, color: QColor):
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(color)
    pen.setWidthF(max(1.8, rect.width() * 0.085))
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    rf = QRectF(rect).adjusted(rect.width() * 0.05, rect.height() * 0.05,
                               -rect.width() * 0.05, -rect.height() * 0.05)
    p.drawEllipse(rf)
    tri = QPainterPath()
    c = rf.center()
    tri.moveTo(c.x() - rf.width() * 0.13, c.y() - rf.height() * 0.20)
    tri.lineTo(c.x() + rf.width() * 0.22, c.y())
    tri.lineTo(c.x() - rf.width() * 0.13, c.y() + rf.height() * 0.20)
    tri.closeSubpath()
    p.setBrush(color)
    p.setPen(Qt.PenStyle.NoPen)
    p.drawPath(tri)
    p.restore()


def _icon_appearance(p: QPainter, rect: QRect, color: QColor):
    """外观：图片/画面图标（圆角框 + 太阳 + 山线）。"""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(color)
    pen.setWidthF(max(1.8, rect.width() * 0.082))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    rf = QRectF(rect).adjusted(rect.width() * 0.08, rect.height() * 0.12,
                               -rect.width() * 0.08, -rect.height() * 0.12)
    p.drawRoundedRect(rf, rect.width() * 0.14, rect.width() * 0.14)
    # 太阳
    d = rf.width() * 0.16
    p.drawEllipse(QRectF(rf.left() + rf.width() * 0.20, rf.top() + rf.height() * 0.20, d, d))
    # 山线
    path = QPainterPath()
    path.moveTo(rf.left() + rf.width() * 0.08, rf.bottom() - rf.height() * 0.14)
    path.lineTo(rf.left() + rf.width() * 0.36, rf.top() + rf.height() * 0.52)
    path.lineTo(rf.left() + rf.width() * 0.56, rf.bottom() - rf.height() * 0.30)
    path.lineTo(rf.left() + rf.width() * 0.74, rf.top() + rf.height() * 0.58)
    path.lineTo(rf.right() - rf.width() * 0.06, rf.bottom() - rf.height() * 0.14)
    p.drawPath(path)
    p.restore()


NAV_ICONS = (_icon_play_circle, _icon_appearance)


class SettingsPage(Page):
    def __init__(self, app_ctx, parent=None):
        super().__init__(app_ctx, parent)
        self.nav_index = 0            # 0 播放偏好 / 1 外观
        self.area = "nav"             # nav | content
        self.content_index = 0
        self.content_memory = {0: 0, 1: 0}
        self.sub_lang = "zh-CN"
        self.audio_lang = "zh-CN"
        self.switches = {"score": True, "watched": True, "resolution": True}
        self._load()

    # ---------------- 持久化 ----------------
    def _settings_path(self) -> str:
        return os.path.join(os.path.dirname(self.ctx.config.path), "settings.json")

    def _load(self):
        data = {}
        try:
            with open(self._settings_path(), "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        try:
            self.sub_lang = (data.get("subtitle_language")
                             or self.ctx.config.get("subtitle_language") or "zh-CN")
            self.audio_lang = (data.get("audio_language")
                               or self.ctx.config.get("audio_language") or "zh-CN")
            app = data.get("appearance")
            if isinstance(app, dict):
                for key, _label in SWITCH_SPECS:
                    if key in app:
                        self.switches[key] = bool(app[key])
        except Exception:
            traceback.print_exc()

    def _save(self):
        data = {
            "subtitle_language": self.sub_lang,
            "audio_language": self.audio_lang,
            "appearance": dict(self.switches),
        }
        try:
            path = self._settings_path()
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        except OSError:
            traceback.print_exc()

    # ---------------- 生命周期 ----------------
    def activate(self, payload=None):
        # 原版：每次进入设置页默认焦点 = 左栏「播放偏好」
        self.nav_index = 0
        self.area = "nav"
        self.content_index = self.content_memory.get(self.nav_index, 0)
        self.update()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self.update()

    # ---------------- 布局辅助 ----------------
    def _nav_rect(self, i: int) -> QRect:
        return QRect(T.S(NAV_X), T.S(NAV_TOP + i * (NAV_H + NAV_GAP)),
                     T.S(NAV_W), T.S(NAV_H))

    def _content_count(self) -> int:
        return 6 if self.nav_index == 0 else len(SWITCH_SPECS)

    def _play_opt_rect(self, group: int, idx: int) -> QRect:
        return QRect(T.S(RIGHT_X), T.S(OPT_TOP[group] + idx * OPT_STEP),
                     T.S(RIGHT_W), T.S(OPT_H))

    def _switch_rect(self, idx: int) -> QRect:
        return QRect(T.S(SWITCH_X), T.S(SWITCH_Y0 + idx * SWITCH_STEP),
                     T.S(SWITCH_W), T.S(SWITCH_H))

    def pointer_click(self, pos) -> bool:
        """统一鼠标点击：左侧导航切换页签，右侧选项/开关直接生效。"""
        try:
            for i in range(len(NAV_LABELS)):
                if self._nav_rect(i).contains(pos):
                    self.nav_index = i
                    self.area = "nav"
                    self.content_index = self.content_memory.get(i, 0)
                    self.update()
                    return True
            if self.nav_index == 0:
                for idx in range(6):
                    group, opt = divmod(idx, 3)
                    if self._play_opt_rect(group, opt).contains(pos):
                        self.area = "content"
                        self.content_index = idx
                        self._activate_content()
                        return True
            else:
                for idx in range(len(SWITCH_SPECS)):
                    if self._switch_rect(idx).contains(pos):
                        self.area = "content"
                        self.content_index = idx
                        self._activate_content()
                        return True
            return True
        except Exception:
            traceback.print_exc()
            return True

    # ---------------- 按键 ----------------
    def handle_key(self, action: str) -> bool:
        try:
            if action == "back":
                self.navigate.emit("back", None)
                return True
            if self.area == "nav":
                if action == "up":
                    self.nav_index = max(0, self.nav_index - 1)
                    self.content_index = self.content_memory.get(self.nav_index, 0)
                    self.update()
                elif action == "down":
                    self.nav_index = min(len(NAV_LABELS) - 1, self.nav_index + 1)
                    self.content_index = self.content_memory.get(self.nav_index, 0)
                    self.update()
                elif action in ("right", "ok"):
                    self.area = "content"
                    self.content_index = self.content_memory.get(self.nav_index, 0)
                    self.content_index = max(0, min(self._content_count() - 1, self.content_index))
                    self.update()
                return True
            # 右栏
            if action == "left":
                self.content_memory[self.nav_index] = self.content_index
                self.area = "nav"
                self.update()
            elif action == "up":
                self.content_index = max(0, self.content_index - 1)
                self.content_memory[self.nav_index] = self.content_index
                self.update()
            elif action == "down":
                self.content_index = min(self._content_count() - 1, self.content_index + 1)
                self.content_memory[self.nav_index] = self.content_index
                self.update()
            elif action == "ok":
                self._activate_content()
            return True
        except Exception:
            traceback.print_exc()
            return True

    def _activate_content(self):
        idx = self.content_index
        if self.nav_index == 0:
            group, opt = divmod(idx, 3)
            value = LANG_OPTIONS[opt][1]
            if group == 0:
                self.sub_lang = value
            else:
                self.audio_lang = value
            self._save()
            self.update()
            return
        if 0 <= idx < len(SWITCH_SPECS):
            key = SWITCH_SPECS[idx][0]
            self.switches[key] = not self.switches.get(key, True)
            self._save()
            self.update()

    # ---------------- 绘制 ----------------
    def paintEvent(self, ev):
        try:
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.fillRect(self.rect(), T.BG)
            # 左侧导航列底色
            p.fillRect(QRect(0, 0, T.S(LEFT_W), self.height()), PANEL_BG)
            draw_text(p, QRect(T.S(TITLE_X), T.S(TITLE_Y), T.S(420), T.S(70)), "设置",
                      T.F(TITLE_F, QFont.Weight.DemiBold), T.TEXT)
            self._paint_nav(p)
            if self.nav_index == 0:
                self._paint_play(p)
            else:
                self._paint_appearance(p)
            p.end()
        except Exception:
            traceback.print_exc()

    def _paint_nav(self, p: QPainter):
        for i, label in enumerate(NAV_LABELS):
            r = self._nav_rect(i)
            focused = self.area == "nav" and i == self.nav_index
            current = i == self.nav_index
            p.setBrush(WHITE if focused else ROW_BG)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(QRectF(r), T.S(10), T.S(10))
            if focused:
                color = INK
            elif current:
                color = T.ACCENT
            else:
                color = DIM
            icon = T.S(34)
            NAV_ICONS[i](p, QRect(r.x() + T.S(40), r.center().y() - icon // 2, icon, icon), color)
            draw_text(p, QRect(r.x() + T.S(104), r.y(), r.width() - T.S(130), r.height()),
                      label, T.F_medium(32), color)

    def _paint_group_title(self, p: QPainter, y: int, title: str, desc: str):
        draw_text(p, QRect(T.S(RIGHT_X), T.S(y), T.S(RIGHT_W), T.S(44)), title,
                  T.F_medium(GROUP_TITLE_F), T.TEXT)
        draw_text(p, QRect(T.S(RIGHT_X), T.S(y + 50), T.S(RIGHT_W), T.S(34)), desc,
                  T.F_normal(DESC_F), DIM)

    def _paint_row_bg(self, p: QPainter, r: QRect, focused: bool):
        p.setBrush(WHITE if focused else ROW_BG)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(r), T.S(9), T.S(9))

    def _paint_play(self, p: QPainter):
        groups = (("首选字幕语言", "优先下载及使用首选语言的字幕，播放时可切换至其他语言。", self.sub_lang),
                  ("首选音频语言", "优先使用首选语言的音频，播放时可切换至其他语言。", self.audio_lang))
        for g, (title, desc, current) in enumerate(groups):
            self._paint_group_title(p, GROUP_TITLE_Y[g], title, desc)
            for i, (label, value) in enumerate(LANG_OPTIONS):
                r = self._play_opt_rect(g, i)
                item_index = g * 3 + i
                focused = self.area == "content" and item_index == self.content_index
                selected = value == current
                self._paint_row_bg(p, r, focused)
                if focused:
                    text_color = INK
                elif selected:
                    text_color = WHITE
                else:
                    text_color = TEXT_LIGHT
                draw_text(p, QRect(r.x() + T.S(OPT_TEXT_X), r.y(), r.width() - T.S(160), r.height()),
                          label, T.F_medium(OPT_F) if selected else T.F_normal(OPT_F), text_color)
                if selected:
                    self._draw_check(p, r.right() - T.S(CHECK_RIGHT), r.center().y(),
                                     INK if focused else WHITE)

    @staticmethod
    def _draw_check(p: QPainter, cx: float, cy: float, color: QColor):
        pen = QPen(color)
        pen.setWidthF(max(2.0, T.raw(3.2)))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        path = QPainterPath()
        path.moveTo(cx - T.raw(12), cy)
        path.lineTo(cx - T.raw(3), cy + T.raw(9))
        path.lineTo(cx + T.raw(14), cy - T.raw(10))
        p.drawPath(path)

    # ---- 外观 ----
    def _paint_appearance(self, p: QPainter):
        draw_text(p, QRect(T.S(RIGHT_X), T.S(GROUP_TITLE_Y[0]), T.S(RIGHT_W), T.S(44)),
                  "卡片样式", T.F_medium(GROUP_TITLE_F), T.TEXT)
        self._paint_preview(p)
        for i, (key, label) in enumerate(SWITCH_SPECS):
            self._paint_switch(p, self._switch_rect(i), label,
                               bool(self.switches.get(key, True)),
                               self.area == "content" and i == self.content_index)

    def _paint_preview(self, p: QPainter):
        r = QRectF(T.S(PREVIEW_X), T.S(PREVIEW_Y), T.S(PREVIEW_W), T.S(PREVIEW_H))
        p.save()
        path = QPainterPath()
        path.addRoundedRect(r, T.S(10), T.S(10))
        p.setClipPath(path)
        # 天空 / 山影（原版预览是《TRIM》海报）
        sky = QLinearGradient(r.left(), r.top(), r.left(), r.bottom())
        sky.setColorAt(0.0, QColor("#9cc4e0"))
        sky.setColorAt(0.45, QColor("#5d7f9d"))
        sky.setColorAt(1.0, QColor("#1b2430"))
        p.fillRect(r, sky)
        mountain = QPainterPath()
        mountain.moveTo(r.left(), r.top() + r.height() * 0.72)
        mountain.lineTo(r.left() + r.width() * 0.30, r.top() + r.height() * 0.52)
        mountain.lineTo(r.left() + r.width() * 0.58, r.top() + r.height() * 0.74)
        mountain.lineTo(r.left() + r.width() * 0.78, r.top() + r.height() * 0.58)
        mountain.lineTo(r.right(), r.top() + r.height() * 0.76)
        mountain.lineTo(r.right(), r.bottom())
        mountain.lineTo(r.left(), r.bottom())
        mountain.closeSubpath()
        p.setBrush(QColor("#1d2a36"))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawPath(mountain)
        # 片名 + 副标题
        draw_text(p, QRect(int(r.left()), int(r.top() + r.height() * 0.30),
                           int(r.width()), T.S(64)), "TRIM", T.F(44, QFont.Weight.DemiBold),
                  QColor("#ffffff"), Qt.AlignmentFlag.AlignCenter)
        draw_text(p, QRect(int(r.left()), int(r.top() + r.height() * 0.44),
                           int(r.width()), T.S(30)), "Making it simple by design.",
                  T.F_normal(15), QColor(255, 255, 255, 200), Qt.AlignmentFlag.AlignCenter)
        # 评分角标
        if self.switches.get("score", True):
            badge = QRectF(r.left() + T.S(12), r.top() + T.S(12), T.S(62), T.S(34))
            p.setBrush(QColor(20, 22, 26, 200))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(badge, T.S(6), T.S(6))
            draw_text(p, QRect(int(badge.left()), int(badge.top()), int(badge.width()),
                               int(badge.height())), "8.8", T.F_medium(19), T.SCORE,
                      Qt.AlignmentFlag.AlignCenter)
        # 已观看标记
        if self.switches.get("watched", True):
            d = T.S(28)
            cx = r.left() + T.S(26)
            cy = r.bottom() - T.S(30)
            p.setBrush(QColor(20, 22, 26, 200))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QRectF(cx - d / 2, cy - d / 2, d, d))
            self._draw_check(p, cx, cy, WHITE)
        # 分辨率角标（右下）：1080 白底黑字，4K 深底白字
        if self.switches.get("resolution", True):
            for i, label in enumerate(("1080", "4K")):
                cw = T.S(54)
                chip = QRectF(r.right() - T.S(10) - (cw + T.S(8)) * (i + 1) + T.S(8),
                              r.bottom() - T.S(44), cw, T.S(30))
                light = i == 0
                p.setBrush(QColor("#ffffff") if light else QColor(20, 22, 26, 190))
                p.setPen(Qt.PenStyle.NoPen)
                p.drawRoundedRect(chip, T.S(5), T.S(5))
                draw_text(p, QRect(int(chip.left()), int(chip.top()), int(chip.width()),
                                   int(chip.height())), label, T.F_medium(15),
                          INK if light else WHITE, Qt.AlignmentFlag.AlignCenter)
        p.restore()
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, 40), max(1.0, T.raw(1.2))))
        p.drawRoundedRect(r, T.S(10), T.S(10))

    def _paint_switch(self, p: QPainter, r: QRect, label: str, on: bool, focused: bool):
        self._paint_row_bg(p, r, focused)
        draw_text(p, QRect(r.x() + T.S(40), r.y(), r.width() - T.S(300), r.height()), label,
                  T.F_normal(SWITCH_F), INK if focused else QColor("#e7e9ee"))
        pw, ph = T.S(96), T.S(48)
        pill = QRectF(r.right() - T.S(36) - pw, r.center().y() - ph / 2, pw, ph)
        p.setBrush(TRACK_ON if on else TRACK_OFF)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(pill, ph / 2, ph / 2)
        knob = T.S(38)
        kx = pill.right() - T.S(5) - knob if on else pill.left() + T.S(5)
        p.setBrush(WHITE if not focused else QColor("#ffffff"))
        p.drawEllipse(QRectF(kx, pill.center().y() - knob / 2, knob, knob))
