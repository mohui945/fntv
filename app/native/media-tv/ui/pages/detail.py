"""详情页：对齐 Android 飞牛TV 原版（artifacts/shots/r3-47/48/50/51）。

原版结构（左侧信息列，整页垂直滚动，背景全屏剧照 + 左侧压暗渐变）：
  * 标题 = 图片 Logo（item.logos），缺省回退文字
  * 元信息行：分级 / 年份 / 国家 · 国家 / 类型 · 类型
  * 属性胶囊：[1080][SDR][立体声] … / 媒体库图标 + 库名
  * 简介：3 行截断（多出时第 4 行单独显示 "..."）
  * 续播：细进度条 + 「剩余 58 分钟 2 秒」
  * 按钮行：播放白胶囊（焦点态白底黑字） + 收藏圆钮 + 已观看圆钮
  * 电影：字幕 / 音频 两列下拉 → 演职人员圆形头像行 → 文件信息 → 播放信息
  * 剧集：第 N 集按钮 → 共 N 季 + 季海报卡行 → 选集 → 演职人员

尺寸一律走 T.S()/T.F()（1920x1080 设计稿，4K 自动 ×2）。
"""
from __future__ import annotations

import time
import traceback

from PyQt6.QtCore import (QEasingCurve, QPoint, QRect, QRectF, Qt, QTimer,
                          QVariantAnimation, pyqtSignal)
from PyQt6.QtGui import (QBrush, QColor, QFont, QFontMetrics, QLinearGradient, QPainter,
                         QPainterPath, QPen, QPixmap)
from PyQt6.QtWidgets import QWidget

from ui import async_bg, theme as T
from ui.images import rounded_pixmap
from ui.pages.base import Page
from ui.widgets import Row, Spinner, draw_text


# ---------------------------------------------------------------- 字段映射
COUNTRIES = {
    "CN": "中国大陆", "HK": "中国香港", "TW": "中国台湾", "MO": "中国澳门",
    "US": "美国", "GB": "英国", "FR": "法国", "DE": "德国", "IT": "意大利", "ES": "西班牙",
    "PT": "葡萄牙", "NL": "荷兰", "BE": "比利时", "CH": "瑞士", "AT": "奥地利",
    "SE": "瑞典", "NO": "挪威", "DK": "丹麦", "FI": "芬兰", "IS": "冰岛", "IE": "爱尔兰",
    "PL": "波兰", "CZ": "捷克", "HU": "匈牙利", "RO": "罗马尼亚", "GR": "希腊",
    "RU": "俄罗斯", "UA": "乌克兰", "TR": "土耳其", "IL": "以色列", "IR": "伊朗",
    "IN": "印度", "JP": "日本", "KR": "韩国", "TH": "泰国", "VN": "越南",
    "SG": "新加坡", "MY": "马来西亚", "ID": "印度尼西亚", "PH": "菲律宾",
    "AU": "澳大利亚", "NZ": "新西兰", "CA": "加拿大", "MX": "墨西哥", "BR": "巴西",
    "AR": "阿根廷", "CL": "智利", "CO": "哥伦比亚", "PE": "秘鲁", "ZA": "南非",
    "EG": "埃及", "AE": "阿联酋", "SA": "沙特阿拉伯", "NG": "尼日利亚",
}

LANGS = {
    "zh": "中文", "zho": "中文", "chi": "中文", "cmn": "中文",
    "en": "英语", "eng": "英语", "ja": "日语", "jpn": "日语", "ko": "韩语", "kor": "韩语",
    "fr": "法语", "fre": "法语", "fra": "法语", "de": "德语", "ger": "德语", "deu": "德语",
    "es": "西班牙语", "spa": "西班牙语", "it": "意大利语", "ita": "意大利语",
    "ru": "俄语", "rus": "俄语", "pt": "葡萄牙语", "por": "葡萄牙语",
    "th": "泰语", "tha": "泰语", "hi": "印地语", "hin": "印地语",
    "ar": "阿拉伯语", "ara": "阿拉伯语", "sv": "瑞典语", "swe": "瑞典语",
    "nl": "荷兰语", "nld": "荷兰语", "pl": "波兰语", "pol": "波兰语",
    "da": "丹麦语", "dan": "丹麦语", "fi": "芬兰语", "fin": "芬兰语",
    "no": "挪威语", "nor": "挪威语", "cs": "捷克语", "ces": "捷克语",
    "tr": "土耳其语", "tur": "土耳其语", "und": "未知", "": "",
}

AUDIO_TYPES = {
    "Stereo": "立体声", "Mono": "单声道", "DolbyAtmos": "杜比全景声",
    "DolbyDigital": "杜比数字", "DolbyDigitalPlus": "杜比数字+", "DolbyTrueHD": "杜比TrueHD",
    "DTS": "DTS", "DTSHD": "DTS-HD", "DTSX": "DTS:X", "TrueHD": "杜比TrueHD",
    "AAC": "AAC", "AC3": "AC3", "EAC3": "EAC3", "FLAC": "FLAC", "MP3": "MP3",
    "Opus": "Opus", "PCM": "PCM", "LPCM": "LPCM",
}

COLOR_TYPES = {
    "SDR": "SDR", "HDR": "HDR", "HDR10": "HDR10", "HDR10Plus": "HDR10+",
    "DolbyVision": "杜比视界", "HLG": "HLG",
}

RES_LABELS = {"4k": "4K", "2160p": "4K", "1080p": "1080", "1080i": "1080", "720p": "720",
              "576p": "576", "480p": "480"}


def _res_label(value) -> str:
    v = str(value or "").strip()
    return RES_LABELS.get(v.lower(), v.upper())


def _country_name(code) -> str:
    c = str(code or "").strip().upper()
    return COUNTRIES.get(c, c)


def _lang_name(code) -> str:
    c = str(code or "").strip().lower()
    return LANGS.get(c, c.upper() if c else "")


def _audio_label(kind) -> str:
    v = str(kind or "").strip()
    return AUDIO_TYPES.get(v, v)


def _color_label(kind) -> str:
    v = str(kind or "").strip()
    return COLOR_TYPES.get(v, v)


def _fmt_size(num) -> str:
    try:
        n = float(num or 0)
    except (TypeError, ValueError):
        return ""
    if n <= 0:
        return ""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return ("%.2f %s" if unit not in ("B", "KB") else "%.0f %s") % (n, unit)
        n /= 1024.0
    return ""


def _fmt_time(ms) -> str:
    try:
        v = float(ms or 0)
    except (TypeError, ValueError):
        return ""
    if v <= 0:
        return ""
    if v > 1e14:            # 微秒 -> 秒
        v /= 1000000.0
    elif v > 1e11:          # 毫秒 -> 秒
        v /= 1000.0
    import datetime
    try:
        dt = datetime.datetime.fromtimestamp(v)
    except (OverflowError, OSError, ValueError):
        return ""
    return dt.strftime("%Y/%m/%d %H:%M")


def _fmt_remain(seconds) -> str:
    try:
        sec = int(seconds)
    except (TypeError, ValueError):
        return ""
    if sec <= 0:
        return ""
    if sec >= 3600:
        return "剩余 %d 小时 %d 分钟" % (sec // 3600, (sec % 3600) // 60)
    if sec >= 60:
        return "剩余 %d 分钟 %d 秒" % (sec // 60, sec % 60)
    return "剩余 %d 秒" % sec


def _wrap_lines(text: str, font: QFont, max_w: int):
    """按像素宽度折行（中文逐字、英文尽量整词），返回 (lines, 是否还有剩余内容)。"""
    text = (text or "").replace("\r", "").strip()
    if not text:
        return [], False
    fm = QFontMetrics(font)
    lines = []
    cur = ""
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\n":
            lines.append(cur)
            cur = ""
            i += 1
            continue
        cand = cur + ch
        if fm.horizontalAdvance(cand) <= max_w:
            cur = cand
            i += 1
            continue
        # 行满：英文单词尽量不拆开
        if ch.isascii() and ch.isalnum() and cur and (cur[-1].isascii() and cur[-1].isalnum()):
            cut = cur.rfind(" ")
            if cut > 0 and fm.horizontalAdvance(cur[:cut]) > max_w * 0.5:
                lines.append(cur[:cut])
                cur = cur[cut + 1:] + ch
                i += 1
                continue
        lines.append(cur)
        cur = ch
        i += 1
    if cur:
        lines.append(cur)
    return lines, False


# ---------------------------------------------------------------- 图标绘制
def _draw_heart(p: QPainter, rect: QRectF, color: QColor, filled: bool, thickness: float):
    w, h = rect.width(), rect.height()
    cx = rect.center().x()
    path = QPainterPath()
    path.moveTo(cx, rect.top() + h * 0.36)
    path.cubicTo(cx - w * 0.10, rect.top() + h * 0.02, rect.left() + w * 0.02, rect.top() + h * 0.10,
                 rect.left() + w * 0.05, rect.top() + h * 0.34)
    path.cubicTo(rect.left() + w * 0.04, rect.top() + h * 0.58, cx - w * 0.14, rect.top() + h * 0.66,
                 cx, rect.bottom() - h * 0.02)
    path.cubicTo(cx + w * 0.14, rect.top() + h * 0.66, rect.right() - w * 0.04, rect.top() + h * 0.58,
                 rect.right() - w * 0.05, rect.top() + h * 0.34)
    path.cubicTo(rect.right() - w * 0.02, rect.top() + h * 0.10, cx + w * 0.10, rect.top() + h * 0.02,
                 cx, rect.top() + h * 0.36)
    p.setBrush(QBrush(color) if filled else Qt.BrushStyle.NoBrush)
    pen = QPen(color)
    pen.setWidthF(thickness)
    p.setPen(pen)
    p.drawPath(path)


def _draw_watch(p: QPainter, rect: QRectF, color: QColor, thickness: float, watched: bool):
    """原版「已观看」图标：外圈眼形弧 + 内圈环 + 中心点。"""
    w, h = rect.width(), rect.height()
    c = rect.center()
    p.setBrush(Qt.BrushStyle.NoBrush)
    pen = QPen(color)
    pen.setWidthF(thickness)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(pen)
    outer = QRectF(c.x() - w * 0.46, c.y() - h * 0.30, w * 0.92, h * 0.60)
    p.drawArc(outer, 40 * 16, 292 * 16)
    inner = QRectF(c.x() - w * 0.19, c.y() - h * 0.19, w * 0.38, h * 0.38)
    p.drawEllipse(inner)
    p.setBrush(color)
    p.setPen(Qt.PenStyle.NoPen)
    dot = w * (0.11 if watched else 0.08)
    p.drawEllipse(QRectF(c.x() - dot / 2, c.y() - dot / 2, dot, dot))


def _draw_chevron(p: QPainter, rect: QRectF, color: QColor, thickness: float):
    pen = QPen(color)
    pen.setWidthF(thickness)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    path = QPainterPath()
    path.moveTo(rect.left(), rect.center().y() - rect.height() * 0.18)
    path.lineTo(rect.center().x(), rect.center().y() + rect.height() * 0.22)
    path.lineTo(rect.right(), rect.center().y() - rect.height() * 0.18)
    p.drawPath(path)


def _draw_library(p: QPainter, rect: QRectF, color: QColor, thickness: float):
    """媒体库图标：圆环 + 四角星。"""
    p.setBrush(Qt.BrushStyle.NoBrush)
    pen = QPen(color)
    pen.setWidthF(thickness)
    p.setPen(pen)
    p.drawEllipse(rect.adjusted(1, 1, -1, -1))
    c = rect.center()
    sx = rect.width() * 0.30
    sy = rect.height() * 0.32
    path = QPainterPath()
    path.moveTo(c.x(), c.y() - sy)
    path.quadTo(c.x() + sx * 0.22, c.y() - sy * 0.22, c.x() + sx, c.y())
    path.quadTo(c.x() + sx * 0.22, c.y() + sy * 0.22, c.x(), c.y() + sy)
    path.quadTo(c.x() - sx * 0.22, c.y() + sy * 0.22, c.x() - sx, c.y())
    path.quadTo(c.x() - sx * 0.22, c.y() - sy * 0.22, c.x(), c.y() - sy)
    p.setBrush(color)
    p.setPen(Qt.PenStyle.NoPen)
    p.drawPath(path)


def _draw_play(p: QPainter, rect: QRectF, color: QColor):
    path = QPainterPath()
    path.moveTo(rect.left() + rect.width() * 0.16, rect.top())
    path.lineTo(rect.left() + rect.width() * 0.16, rect.bottom())
    path.lineTo(rect.right(), rect.center().y())
    path.closeSubpath()
    p.setBrush(color)
    p.setPen(Qt.PenStyle.NoPen)
    p.drawPath(path)


def _draw_section_icon(p: QPainter, kind: int, rect: QRectF, color: QColor):
    """播放信息卡的三个小图标：0 视频 / 1 音频 / 2 字幕。"""
    pen = QPen(color)
    pen.setWidthF(max(1.4, rect.width() * 0.085))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(pen)
    if kind == 0:
        p.drawRoundedRect(rect.adjusted(rect.width() * 0.05, rect.height() * 0.18,
                                        -rect.width() * 0.05, -rect.height() * 0.18),
                          rect.width() * 0.10, rect.width() * 0.10)
        tri = QPainterPath()
        cx, cy = rect.center().x(), rect.center().y()
        tri.moveTo(cx - rect.width() * 0.10, cy - rect.height() * 0.14)
        tri.lineTo(cx + rect.width() * 0.16, cy)
        tri.lineTo(cx - rect.width() * 0.10, cy + rect.height() * 0.14)
        tri.closeSubpath()
        p.setBrush(color)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawPath(tri)
    elif kind == 1:
        body = QRectF(rect.left() + rect.width() * 0.10, rect.top() + rect.height() * 0.34,
                      rect.width() * 0.30, rect.height() * 0.32)
        p.drawRoundedRect(body, rect.width() * 0.05, rect.width() * 0.05)
        cone = QPainterPath()
        cone.moveTo(body.right(), body.top())
        cone.lineTo(rect.left() + rect.width() * 0.72, rect.top() + rect.height() * 0.16)
        cone.lineTo(rect.left() + rect.width() * 0.72, rect.bottom() - rect.height() * 0.16)
        cone.lineTo(body.right(), body.bottom())
        cone.closeSubpath()
        p.drawPath(cone)
        p.drawArc(QRectF(rect.left() + rect.width() * 0.56, rect.top() + rect.height() * 0.26,
                         rect.width() * 0.40, rect.height() * 0.48),
                  -70 * 16, 140 * 16)
    else:
        p.drawRoundedRect(rect.adjusted(rect.width() * 0.06, rect.height() * 0.20,
                                        -rect.width() * 0.06, -rect.height() * 0.20),
                          rect.width() * 0.16, rect.width() * 0.16)
        p.drawLine(QPoint(int(rect.left() + rect.width() * 0.26), int(rect.top() + rect.height() * 0.44)),
                   QPoint(int(rect.right() - rect.width() * 0.26), int(rect.top() + rect.height() * 0.44)))
        p.drawLine(QPoint(int(rect.left() + rect.width() * 0.26), int(rect.top() + rect.height() * 0.62)),
                   QPoint(int(rect.left() + rect.width() * 0.58), int(rect.top() + rect.height() * 0.62)))


# ---------------------------------------------------------------- 基础控件
class Pressable(QWidget):
    """可聚焦自绘控件基类：白描边/白底由子类画，异常兜底。"""
    activated = pyqtSignal(object)
    focus_changed = pyqtSignal(object, bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._focused = False
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)

    def set_focused(self, v):
        v = bool(v)
        if self._focused != v:
            self._focused = v
            self.focus_changed.emit(self, self._focused)
            self.update()

    def is_focused(self) -> bool:
        return self._focused

    def activate(self):
        self.activated.emit(self)

    def paintEvent(self, ev):
        try:
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            self.paint_content(p)
            p.end()
        except Exception:
            traceback.print_exc()


class PlayButton(Pressable):
    """播放白胶囊：焦点态白底黑字（原版 r3-47/r3-50），非焦点态半透明。"""
    H = 80
    PAD = 56
    ICON = 30
    GAP = 20

    def __init__(self, text="播放", parent=None):
        super().__init__(parent)
        self.text = text
        self.setFixedHeight(T.S(self.H))
        self._recalc()

    def _recalc(self):
        fm = QFontMetrics(T.F_medium(38))
        w = T.S(self.PAD * 2 + self.ICON + self.GAP + 16) + fm.horizontalAdvance(self.text)
        self.setFixedWidth(max(T.S(212), w))

    def set_text(self, text):
        if text != self.text:
            self.text = text
            self._recalc()
            self.update()

    def paint_content(self, p: QPainter):
        r = QRectF(self.rect())
        focused = self.is_focused()
        if focused:
            p.setBrush(QColor("#ffffff"))
            p.setPen(Qt.PenStyle.NoPen)
        else:
            p.setBrush(QColor(255, 255, 255, 38))
            p.setPen(QPen(QColor(255, 255, 255, 70), T.raw(1.4)))
        p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
        fg = QColor("#14161a") if focused else QColor("#f2f3f5")
        icon = QRectF(T.S(self.PAD), r.center().y() - T.S(self.ICON) / 2,
                      T.S(self.ICON), T.S(self.ICON))
        _draw_play(p, icon, fg)
        tx = icon.right() + T.S(self.GAP)
        draw_text(p, QRect(int(tx), 0, int(self.width() - tx - T.S(self.PAD)), int(r.height())),
                  self.text, T.F_medium(38), fg)


class RoundButton(Pressable):
    """收藏 / 已观看 圆形按钮（原版 80x80）。"""
    D = 80
    ICON = 50

    def __init__(self, kind="heart", parent=None):
        super().__init__(parent)
        self.kind = kind            # heart | watch
        self.on = False
        self.setFixedSize(T.S(self.D), T.S(self.D))

    def set_on(self, on):
        if self.on != bool(on):
            self.on = bool(on)
            self.update()

    def paint_content(self, p: QPainter):
        r = QRectF(self.rect()).adjusted(0, 0, 0, 0)
        focused = self.is_focused()
        p.setBrush(QColor(255, 255, 255, 62 if focused else 40))
        p.setPen(QPen(QColor(255, 255, 255, 110), T.raw(1.4)) if focused else Qt.PenStyle.NoPen)
        p.drawEllipse(r)
        icon = QRectF(r.center().x() - T.S(self.ICON) / 2, r.center().y() - T.S(self.ICON) / 2,
                      T.S(self.ICON), T.S(self.ICON))
        if self.kind == "heart":
            _draw_heart(p, icon, QColor("#ffffff"), self.on, max(2.0, T.raw(2.6)))
        else:
            _draw_watch(p, icon, QColor("#ffffff"), max(2.0, T.raw(2.6)), self.on)
        if focused:
            pen = QPen(QColor(255, 255, 255, 235))
            pen.setWidthF(max(2.0, T.raw(3.0)))
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(r.adjusted(T.raw(2), T.raw(2), -T.raw(2), -T.raw(2)))


class DropButton(Pressable):
    """字幕 / 音频 下拉（原版 293x56，深灰圆角，右侧展开箭头）。"""
    W = 293
    H = 56
    PAD = 22

    def __init__(self, label="关闭字幕", chevron=True, parent=None):
        super().__init__(parent)
        self.label = label
        self.chevron = chevron
        self.enabled = True
        self.setFixedSize(T.S(self.W), T.S(self.H))

    def set_label(self, label, chevron=None, enabled=None):
        changed = False
        if label is not None and label != self.label:
            self.label = label
            changed = True
        if chevron is not None and chevron != self.chevron:
            self.chevron = bool(chevron)
            changed = True
        if enabled is not None and enabled != self.enabled:
            self.enabled = bool(enabled)
            changed = True
        if changed:
            self.update()

    def paint_content(self, p: QPainter):
        r = QRectF(self.rect())
        p.setBrush(QColor(255, 255, 255, 34))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(r, T.S(10), T.S(10))
        fg = QColor("#e8e9ec") if self.enabled else QColor("#8c9199")
        if self.chevron:
            cr = QRectF(r.right() - T.S(42), r.center().y() - T.S(7), T.S(16), T.S(14))
            _draw_chevron(p, cr, QColor("#c9ced6") if self.enabled else QColor("#7c818a"),
                          max(1.8, T.raw(2.2)))
        draw_text(p, QRect(int(T.S(self.PAD)), 0, int(r.width() - T.S(self.PAD * 2 + 26)),
                           int(r.height())), self.label, T.F_normal(28), fg)
        if self.is_focused():
            pen = QPen(QColor("#ffffff"))
            pen.setWidthF(max(2.0, T.raw(3.0)))
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(r.adjusted(T.raw(2), T.raw(2), -T.raw(2), -T.raw(2)),
                              T.S(9), T.S(9))


class CastCard(Pressable):
    """演职人员头像卡：圆形头像 200 + 姓名 + 角色。"""
    W = 200
    AVATAR = 200
    H = 276

    def __init__(self, person, image_store, parent=None):
        super().__init__(parent)
        self.data = person or {}
        self.image_store = image_store
        self._pm = None
        self.setFixedSize(T.S(self.W), T.S(self.H))
        path = self.data.get("profile") or ""
        url = image_store.api.image_url(path, 300) if path else ""
        self._url = url
        if url:
            self._pm = image_store.get(url, self._on_pm)

    def _on_pm(self, url, pm):
        try:
            self._pm = pm
            self.update()
        except Exception:
            traceback.print_exc()

    def paint_content(self, p: QPainter):
        d = T.S(self.AVATAR)
        x = (self.width() - d) // 2
        circle = QRectF(x, 0, d, d)
        p.save()
        clip = QPainterPath()
        clip.addEllipse(circle)
        p.setClipPath(clip)
        if self._pm is not None and not self._pm.isNull():
            p.drawPixmap(circle.toRect(), self._pm)
        else:
            p.fillRect(circle, QColor(255, 255, 255, 26))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 255, 255, 60))
            hd = d * 0.30
            p.drawEllipse(QRectF(circle.center().x() - hd / 2, circle.top() + d * 0.20, hd, hd))
            body = QRectF(circle.left() + d * 0.18, circle.top() + d * 0.58, d * 0.64, d * 0.52)
            path = QPainterPath()
            path.addEllipse(body)
            p.drawPath(path)
        p.restore()
        name = self.data.get("name") or ""
        draw_text(p, QRect(0, d + T.S(10), self.width(), T.S(34)), name, T.F_normal(26),
                  QColor("#f2f3f5"), Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)
        role = self.data.get("role_text") or ""
        if role:
            draw_text(p, QRect(0, d + T.S(44), self.width(), T.S(30)), role, T.F_normal(22),
                      QColor("#9096a0"),
                      Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)
        if self.is_focused():
            pen = QPen(QColor("#ffffff"))
            pen.setWidthF(max(2.0, T.raw(3.0)))
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(circle.adjusted(T.raw(2), T.raw(2), -T.raw(2), -T.raw(2)))


class SeasonCard(Pressable):
    """季海报卡：海报 2:3 + 评分角标 + 分辨率角标 + 第 N 季 / 共 N 集 · 年份。"""
    W = 282
    IMG_H = 470
    H = 470 + 78

    def __init__(self, info, image_store, parent=None):
        super().__init__(parent)
        self.data = info or {}
        self.image_store = image_store
        self._pm = None
        self.setFixedSize(T.S(self.W), T.S(self.H))
        path = self.data.get("poster") or ""
        url = image_store.api.image_url(path, 500) if path else ""
        if url:
            self._pm = image_store.get(url, self._on_pm)

    def _on_pm(self, url, pm):
        try:
            self._pm = pm
            self.update()
        except Exception:
            traceback.print_exc()

    def paint_content(self, p: QPainter):
        w = T.S(self.W)
        h = T.S(self.IMG_H)
        radius = T.S(12)
        if self._pm is not None and not self._pm.isNull():
            p.drawPixmap(0, 0, rounded_pixmap(self._pm, w, h, radius))
        else:
            p.setBrush(T.CARD_BG)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(QRectF(0, 0, w, h), radius, radius)
        score = self.data.get("score") or ""
        if score:
            fm = QFontMetrics(T.F_medium(20))
            bw = fm.horizontalAdvance(str(score)) + T.S(20)
            badge = QRectF(T.S(10), T.S(10), bw, T.S(32))
            p.setBrush(QColor(232, 232, 236, 235))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(badge, T.S(6), T.S(6))
            draw_text(p, badge.toRect(), str(score), T.F_medium(20), QColor("#14161a"),
                      Qt.AlignmentFlag.AlignCenter)
        res = self.data.get("res") or ""
        if res:
            fm = QFontMetrics(T.F_medium(18))
            bw = fm.horizontalAdvance(res) + T.S(18)
            chip = QRectF(w - T.S(10) - bw, h - T.S(42), bw, T.S(32))
            p.setBrush(QColor(0, 0, 0, 185))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(chip, T.S(5), T.S(5))
            draw_text(p, chip.toRect(), res, T.F_medium(18), QColor("#e8e8ec"),
                      Qt.AlignmentFlag.AlignCenter)
        draw_text(p, QRect(0, h + T.S(8), w, T.S(34)), self.data.get("title") or "",
                  T.F_medium(26), QColor("#f2f3f5"),
                  Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)
        meta = self.data.get("meta") or ""
        if meta:
            draw_text(p, QRect(0, h + T.S(42), w, T.S(30)), meta, T.F_normal(20),
                      QColor("#9096a0"),
                      Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)
        ring = QRectF(0, 0, w, h)
        if self.is_focused():
            pen = QPen(QColor("#ffffff"))
            pen.setWidthF(max(2.0, T.raw(3.0)))
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(ring.adjusted(T.raw(2), T.raw(2), -T.raw(2), -T.raw(2)),
                              radius - T.raw(1), radius - T.raw(1))


class EpisodeChip(Pressable):
    """选集小卡：第 N 集 + 集名 + 进度条。"""
    W = 232
    H = 128

    def __init__(self, item, parent=None):
        super().__init__(parent)
        self.data = item
        self.setFixedSize(T.S(self.W), T.S(self.H))

    def paint_content(self, p: QPainter):
        r = QRectF(self.rect())
        p.setBrush(T.CARD_BG_FOCUS if self.is_focused() else T.CARD_BG)
        p.setPen(QPen(QColor(255, 255, 255, 60), T.raw(1.2)) if not self.is_focused()
                 else Qt.PenStyle.NoPen)
        p.drawRoundedRect(r, T.S(10), T.S(10))
        num = int(getattr(self.data, "episode_number", 0) or 0)
        label = "第 %d 集" % num if num else (getattr(self.data, "title", "") or "")
        dim = bool(getattr(self.data, "watched", 0))
        draw_text(p, QRect(T.S(14), T.S(12), self.width() - T.S(28), T.S(38)), label,
                  T.F_medium(24), T.TEXT_DIM if dim else T.TEXT)
        if dim:
            draw_text(p, QRect(self.width() - T.S(74), T.S(16), T.S(60), T.S(28)), "已看",
                      T.F_normal(18), T.TEXT_FAINT,
                      Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        draw_text(p, QRect(T.S(14), T.S(52), self.width() - T.S(28), T.S(34)),
                  getattr(self.data, "title", "") if num else "", T.F_normal(18), T.TEXT_DIM)
        ratio = float(getattr(self.data, "progress_ratio", 0.0) or 0.0)
        if 0.005 < ratio < 0.995:
            bar_h = max(2, T.S(4))
            by = int(r.bottom() - bar_h - T.S(10))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(T.PROGRESS_TRACK)
            p.drawRoundedRect(QRectF(T.S(14), by, r.width() - T.S(28), bar_h), bar_h / 2, bar_h / 2)
            p.setBrush(T.PROGRESS_FILL)
            p.drawRoundedRect(QRectF(T.S(14), by, (r.width() - T.S(28)) * ratio, bar_h),
                              bar_h / 2, bar_h / 2)
        if self.is_focused():
            pen = QPen(T.FOCUS)
            pen.setWidthF(max(2.0, T.raw(3.0)))
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(r.adjusted(T.raw(2), T.raw(2), -T.raw(2), -T.raw(2)),
                              T.S(8), T.S(8))


class DropMenu(QWidget):
    """字幕 / 音频 下拉菜单（浮层）。"""
    selected = pyqtSignal(object)
    closed = pyqtSignal()

    ROW_H = 62
    PAD = 12

    def __init__(self, parent=None):
        super().__init__(parent)
        self.items = []          # [(label, value)]
        self.index = 0
        self.current = None
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.hide()

    def set_items(self, items, current=None, index=0):
        self.items = list(items or [])
        self.current = current
        self.index = max(0, min(int(index), max(0, len(self.items) - 1)))
        fm = QFontMetrics(T.F_normal(26))
        width = max([fm.horizontalAdvance(x[0]) for x in self.items] + [T.S(220)]) + T.S(94)
        self.setFixedSize(width, T.S(self.PAD * 2 + self.ROW_H * max(1, len(self.items))))
        self.update()

    def move_index(self, delta):
        if not self.items:
            return
        self.index = max(0, min(len(self.items) - 1, self.index + delta))
        self.update()

    def take(self):
        if self.items and 0 <= self.index < len(self.items):
            return self.items[self.index][1]
        return None

    def pointer_click(self, pos) -> bool:
        row = int((pos.y() - T.S(self.PAD)) // max(1, T.S(self.ROW_H)))
        if 0 <= row < len(self.items):
            self.index = row
            self.selected.emit(self.take())
        return True

    def paintEvent(self, ev):
        try:
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            p.setBrush(QColor(24, 27, 33, 248))
            p.setPen(QPen(QColor(255, 255, 255, 46), T.raw(1.4)))
            p.drawRoundedRect(r, T.S(12), T.S(12))
            for i, (label, value) in enumerate(self.items):
                row = QRectF(r.left() + T.S(6), r.top() + T.S(self.PAD) + T.S(self.ROW_H) * i,
                             r.width() - T.S(12), T.S(self.ROW_H))
                if i == self.index:
                    p.setBrush(QColor(255, 255, 255, 34))
                    p.setPen(Qt.PenStyle.NoPen)
                    p.drawRoundedRect(row, T.S(8), T.S(8))
                is_cur = (value == self.current)
                draw_text(p, QRect(int(row.left() + T.S(18)), int(row.top()),
                                   int(row.width() - T.S(70)), int(row.height())),
                          label, T.F_normal(26),
                          QColor("#ffffff") if i == self.index else QColor("#c6cad2"))
                if is_cur:
                    draw_text(p, QRect(int(row.right() - T.S(52)), int(row.top()), T.S(38),
                                       int(row.height())), "✓", T.F_medium(24), T.ACCENT,
                              Qt.AlignmentFlag.AlignCenter)
            p.end()
        except Exception:
            traceback.print_exc()


# ---------------------------------------------------------------- 页面
def _norm_title(title):
    """把「【在线】庆余年 第二季 ·全36集」压成「庆余年 第二季」再比。"""
    t = str(title or "")
    for mark in ("【", "["):
        if mark in t:
            t = t.split("】")[-1] if "】" in t else t
            break
    t = t.split("·")[0]
    return "".join(str(t).split()).strip()


class DetailPage(Page):
    MX = 80                 # 左外边距（1920 设计稿）
    COL_W = 984             # 信息列宽
    LOGO_TOP = 82
    LOGO_BOX_H = 166
    LOGO_MAX_W = 560
    META_Y = 290
    META_H = 38
    TAG_Y = 350
    TAG_H = 40
    OV_Y = 411
    OV_LINE = 39
    OV_LINES = 3
    BAR_W = 405
    BAR_H = 9
    BTN_H = 80
    PILL_H = 32
    DROP_COL = 381
    SEC_TITLE_H = 40
    CAST_GAP = 50
    BOTTOM_PAD = 64

    PERSON_ENDPOINT = "/v/api/v1/person/list/"

    def __init__(self, app_ctx, parent=None):
        super().__init__(app_ctx, parent)
        self.item = None
        self.detail = None
        self.episodes = []
        self.seasons = []
        self.season_index = 0
        self.cast_people = []
        self._stream = {}
        self._stream_guid = ""
        self._track_loaded = False
        self.sub_tracks = []
        self.audio_tracks = []
        self.sub_index = -1          # -1 = 关闭字幕
        self.audio_index = 0
        self._menu_kind = ""

        self._backdrop = None
        self._backdrop_url = ""
        self._logo = None
        self._logo_url = ""
        self._poster = None

        self._favorite = False
        self._watched = False
        self._fav_busy = False
        self._watch_busy = False
        self._toast_text = ""

        self._req_id = 0
        self._genre_map = None
        self._genres_loading = False
        self._cast_loaded_for = ""
        self._resume = None
        self._episodes_loaded = False
        self._autoplay_done = False
        self._pending_season = 0
        self._tv_resume = None
        self._tv_resume_at = 0.0

        # 焦点 / 滚动
        self._rows = []
        self._placed = []
        self._g = {}
        self._content_h = 0
        self.fr = 0
        self.fc = 0
        self._col_mem = {}
        self._scroll = 0
        self._scroll_anim = QVariantAnimation(self)
        self._scroll_anim.setDuration(170)
        self._scroll_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._scroll_anim.valueChanged.connect(self._on_scroll_anim)

        self.btn_play = PlayButton("播放", self)
        self.btn_play.activated.connect(lambda *_: self._on_play())
        self.btn_heart = RoundButton("heart", self)
        self.btn_heart.activated.connect(lambda *_: self._toggle_favorite())
        self.btn_watch = RoundButton("watch", self)
        self.btn_watch.activated.connect(lambda *_: self._toggle_watched())
        self.drop_sub = DropButton("关闭字幕", True, self)
        self.drop_sub.activated.connect(lambda *_: self._open_menu("sub"))
        self.drop_audio = DropButton("未知音频", False, self)
        self.drop_audio.activated.connect(lambda *_: self._open_menu("audio"))
        for w in (self.btn_play, self.btn_heart, self.btn_watch, self.drop_sub, self.drop_audio):
            w.show()
        self.drop_sub.hide()
        self.drop_audio.hide()

        self.menu = DropMenu(self)
        self.menu.selected.connect(self._on_menu_selected)
        self.menu.hide()

        self.season_row = None
        self.episode_row = None
        self.cast_row = None

        self.spinner = Spinner(self, 56)
        self.spinner.hide()

    # ------------------------------------------------------------ 数据加载
    def activate(self, payload=None):
        try:
            if payload is not None and hasattr(payload, "guid"):
                guid = getattr(payload, "guid", "")
                same = bool(guid and self.item is not None
                            and guid == getattr(self.item, "guid", "")
                            and self.detail is not None)
                self.item = payload
                if not same:
                    self._reset_state()
                    self._build_play_button()
                    self._layout_children()
                    self._update_focus()
                    self._load()
                    self.update()
                else:
                    # 从播放器返回同一部片：刷新续播进度
                    self._load_resume(self._req_id, guid, self.item)
                    self._load_watched_state()
                    self._layout_children()
                    self._update_focus()
                    self.update()
            else:
                self._layout_children()
                self._update_focus()
                self.update()
        except Exception:
            traceback.print_exc()

    def _reset_state(self):
        self.detail = None
        self.episodes = []
        self.seasons = []
        self.season_index = 0
        self.cast_people = []
        self._stream = {}
        self._stream_guid = ""
        self.sub_tracks = []
        self.audio_tracks = []
        self.sub_index = -1
        self.audio_index = 0
        self._episodes_loaded = False
        # 语音搜另一部片会复用同一个详情页，这一位不清就会「只自动播第一回」
        self._autoplay_done = False
        self._pending_season = 0
        self._tv_resume = None
        self._tv_resume_at = 0.0
        self._resume = None
        self._backdrop = None
        self._logo = None
        self._poster = None
        self._backdrop_url = ""
        self._logo_url = ""
        self._favorite = False
        self._watched = False
        self._cast_loaded_for = ""
        self._scroll = 0
        self.fr = 0
        self.fc = 0
        self._col_mem = {}
        self.menu.hide()
        self._clear_rows()

    def _clear_rows(self):
        for name in ("season_row", "episode_row", "cast_row"):
            row = getattr(self, name)
            if row is not None:
                try:
                    row.hide()
                    row.deleteLater()
                except Exception:
                    pass
                setattr(self, name, None)

    def _load(self):
        item = self.item
        if item is None:
            return
        if getattr(item, "type", "") == "Episode" and getattr(item, "parent_guid", ""):
            rid = self._req_id
            async_bg.run_bg(lambda: self._resolve_container(item),
                            lambda it: self._on_container(rid, it),
                            lambda e: self._on_err(rid, e))
            return
        self._load_for(item)

    def _resolve_container(self, item):
        cur = item
        try:
            for _ in range(2):
                pg = getattr(cur, "parent_guid", "")
                if not pg:
                    break
                nxt = self.ctx.provider.detail(pg)
                if getattr(nxt, "guid", "") and getattr(nxt, "type", "") in ("Season", "TV"):
                    cur = nxt
                    if getattr(nxt, "type", "") == "TV":
                        break
                else:
                    break
        except Exception:
            traceback.print_exc()
        return cur

    def _on_container(self, rid, item):
        try:
            if rid != self._req_id:
                return
            if (item is None or not getattr(item, "guid", "")
                    or getattr(item, "guid", "") == getattr(self.item, "guid", "")):
                self._load_for(self.item)
                return
            self.item = item
            self.detail = None
            self.episodes = []
            self.seasons = []
            self._episodes_loaded = False
            self._resume = None
            self.cast_people = []
            self._cast_loaded_for = ""
            self._clear_rows()
            self.fr = 0
            self.fc = 0
            self._build_play_button()
            self._load_for(self.item)
            self.update()
        except Exception:
            traceback.print_exc()

    def _load_for(self, item):
        guid = getattr(item, "guid", "")
        if not guid:
            return
        rid = self._req_id
        self.spinner.show()
        async_bg.run_bg(lambda: self.ctx.provider.detail(guid),
                        lambda d: self._on_detail(rid, d), lambda e: self._on_err(rid, e))
        if getattr(item, "type", "") == "TV":
            async_bg.run_bg(lambda: self.ctx.provider.episodes(guid),
                            lambda eps: self._on_episodes(rid, eps), lambda e: self._on_err(rid, e))
            self._episodes_loaded = True
        self._load_resume(rid, guid, item)
        self._load_genres()
        if getattr(item, "type", "") not in ("TV", "Season"):
            self._load_cast(rid, guid)
        self._load_stream(rid, guid)
        self._load_images()

    def _load_watched_state(self):
        obj = self.detail or self.item
        try:
            self._watched = bool(int(getattr(obj, "watched", 0) or 0))
        except (TypeError, ValueError):
            self._watched = False
        self.btn_watch.set_on(self._watched)

    def _load_resume(self, rid, guid, item):
        """拉服务器「继续观看」记录。

        剧集以前直接 return，只靠 episodes 里的 progress_ratio，而飞牛那边集
        数列表里根本没有进度，所以「说个季」只能从第 1 集起。现在剧集也查
        play_list，按 parent_guid 找到这部剧最近看的那一集。
        """
        if getattr(item, "type", "") in ("TV", "Season"):
            def done_tv(data):
                try:
                    if rid != self._req_id:
                        return
                    # 记录里的 parent_guid 常常是另一个季容器 id，对不上片条目，
                    # 所以再按剧名比一次；列表本身按最近观看排序，取第一条。
                    rec = self._match_resume(data, guid)
                    self._tv_resume = rec
                    self._tv_resume_at = time.time()
                    if rec:
                        print("[resume] 服务器续播记录：第%s集 ts=%s/%s"
                              % (rec.get("episode_number"),
                                 rec.get("ts"), rec.get("duration")), flush=True)
                        self._build_play_button()
                        self._layout_children()
                        self._update_focus()
                        self.update()
                except Exception:
                    traceback.print_exc()

            async_bg.run_bg(self.ctx.api.play_list, done_tv, lambda e: None)
            return

        def done(data):
            try:
                if rid != self._req_id:
                    return
                for x in data or []:
                    if isinstance(x, dict) and x.get("guid") == guid:
                        self._resume = x
                        self._merge_resume()
                        self._layout_children()
                        self._update_focus()
                        self.update()
                        return
            except Exception:
                traceback.print_exc()

        async_bg.run_bg(self.ctx.api.play_list, done, lambda e: None)

    def _merge_resume(self):
        if not self._resume:
            return
        try:
            ts = int(self._resume.get("ts") or 0)
            dur = int(self._resume.get("duration") or 0)
        except (TypeError, ValueError):
            return
        for obj in (self.item, self.detail):
            if obj is None:
                continue
            if dur:
                obj.duration = dur
            if ts:
                obj.ts = ts

    def _load_genres(self):
        if self._genre_map is not None or self._genres_loading:
            return
        self._genres_loading = True

        def done(data):
            try:
                mapping = {}
                for row in data or []:
                    if isinstance(row, dict):
                        try:
                            mapping[int(row.get("id"))] = row.get("value") or ""
                        except (TypeError, ValueError):
                            pass
                self._genre_map = mapping
                self._layout_children()
                self.update()
            except Exception:
                traceback.print_exc()
            finally:
                self._genres_loading = False

        def fail(err):
            self._genres_loading = False

        async_bg.run_bg(lambda: self.ctx.api.get("/v/api/v1/tag/genres", {"lan": "zh-CN"}),
                        done, fail)

    def _load_cast(self, rid, guid):
        if not guid or self._cast_loaded_for == guid:
            return
        self._cast_loaded_for = guid

        def done(data):
            try:
                if rid != self._req_id:
                    return
                rows = (data or {}).get("list") if isinstance(data, dict) else None
                directors, actors = [], []
                for row in rows or []:
                    if not isinstance(row, dict):
                        continue
                    name = row.get("name") or ""
                    if not name:
                        continue
                    job = row.get("job") or ""
                    try:
                        order = int(row.get("order") or 999)
                    except (TypeError, ValueError):
                        order = 999
                    person = {
                        "name": name,
                        "job": job,
                        "role": row.get("role") or "",
                        "profile": row.get("profile_path") or "",
                    }
                    if job == "Director":
                        directors.append((order, person))
                    elif job == "Actor":
                        actors.append((order, person))
                directors.sort(key=lambda x: x[0])
                actors.sort(key=lambda x: x[0])
                seen = set()
                people = []
                for _, person in directors:
                    if person["name"] in seen:
                        continue
                    seen.add(person["name"])
                    person["role_text"] = "导演"
                    people.append(person)
                for _, person in actors:
                    if person["name"] in seen:
                        continue
                    seen.add(person["name"])
                    role = person.get("role") or ""
                    person["role_text"] = ("饰 %s" % role) if role else "演员"
                    people.append(person)
                self.cast_people = people
                self._build_cast_row()
                self._layout_children()
                self._update_focus()
                self.update()
            except Exception:
                traceback.print_exc()

        async_bg.run_bg(lambda: self.ctx.api.post(self.PERSON_ENDPOINT + guid, {}),
                        done, lambda e: None)

    def _load_stream(self, rid, guid):
        self._stream_guid = guid

        def done(data):
            try:
                if rid != self._req_id:
                    return
                self._stream = data if isinstance(data, dict) else {}
                self._apply_stream_tracks()
                self._layout_children()
                self.update()
            except Exception:
                traceback.print_exc()

        async_bg.run_bg(lambda: self.ctx.api.stream_list(guid), done, lambda e: None)

    def _apply_stream_tracks(self):
        self.sub_tracks = list(self._stream.get("subtitle_streams") or [])
        self.audio_tracks = list(self._stream.get("audio_streams") or [])
        self.sub_index = -1
        self.audio_index = 0
        for idx, track in enumerate(self.audio_tracks):
            if track.get("is_default"):
                self.audio_index = idx
                break
        self._refresh_drop_labels()

    def _track_name(self, track, index, kind):
        label = self._track_base(track, index, kind)
        if kind == "sub" and self.sub_tracks and index >= 0:
            same = [t for i, t in enumerate(self.sub_tracks)
                    if i != index and self._track_base(t, i, kind) == label]
            if same:
                label = "%s %d" % (label, index + 1)
        return label

    def _track_base(self, track, index, kind):
        title = (track.get("title") or "").strip()
        if title.isdigit():
            title = ""
        lang = _lang_name(track.get("language"))
        if kind == "sub":
            label = title or lang or ("字幕 %d" % (index + 1))
            if track.get("forced"):
                label += "（强制）"
            return label
        bits = [x for x in (title, lang) if x]
        atype = _audio_label(track.get("audio_type"))
        if atype and atype not in bits:
            bits.append(atype)
        return " · ".join(bits) or "未知音频"

    def _refresh_drop_labels(self):
        if self.sub_index is None or self.sub_index < 0:
            self.drop_sub.set_label("关闭字幕", chevron=bool(self.sub_tracks), enabled=True)
        else:
            idx = min(self.sub_index, len(self.sub_tracks) - 1)
            self.drop_sub.set_label(self._track_name(self.sub_tracks[idx], idx, "sub"),
                                    chevron=True, enabled=True)
        if self.audio_tracks:
            idx = max(0, min(self.audio_index, len(self.audio_tracks) - 1))
            self.drop_audio.set_label(self._track_name(self.audio_tracks[idx], idx, "audio"),
                                      chevron=True, enabled=True)
        else:
            self.drop_audio.set_label("未知音频", chevron=False, enabled=False)

    def _on_detail(self, rid, d):
        try:
            if rid != self._req_id:
                return
            self.spinner.hide()
            self.detail = d
            if d is None:
                self.update()
                return
            if self.item is None:
                self.item = d
            for attr in ("poster", "backdrops", "logos", "overview", "release_date",
                         "is_favorite", "watched"):
                val = getattr(d, attr, None)
                if val not in (None, "", 0) and not getattr(self.item, attr, None):
                    try:
                        setattr(self.item, attr, val)
                    except Exception:
                        pass
            if not getattr(self.item, "title", ""):
                self.item.title = getattr(d, "title", "")
            if not getattr(self.item, "type", ""):
                self.item.type = getattr(d, "type", "")
            if getattr(d, "type", "") == "TV":
                self.item.type = "TV"
            if (getattr(self.item, "type", "") == "TV" and not self._episodes_loaded
                    and getattr(self.item, "guid", "")):
                self._episodes_loaded = True
                guid = self.item.guid
                async_bg.run_bg(lambda: self.ctx.provider.episodes(guid),
                                lambda eps: self._on_episodes(rid, eps),
                                lambda e: self._on_err(rid, e))
            if getattr(self.item, "type", "") not in ("TV", "Season") and not self._stream:
                self._load_stream(rid, getattr(self.item, "guid", ""))
            self._load_images()
            self._build_play_button()
            self._sync_fav_watch()
            self._build_season_row()
            self._build_episode_row()
            self._layout_children()
            self._update_focus()
            self.update()
            self._maybe_autoplay()
        except Exception:
            traceback.print_exc()

    def _on_episodes(self, rid, eps):
        try:
            if rid != self._req_id:
                return
            self._episodes_loaded = True
            items = list(eps or [])
            items.sort(key=lambda e: (int(getattr(e, "season_number", 0) or 0),
                                      int(getattr(e, "episode_number", 0) or 0)))
            self.episodes = items
            groups = []
            for e in items:
                sn = int(getattr(e, "season_number", 0) or 0)
                if not groups or groups[-1]["number"] != sn:
                    groups.append({"number": sn,
                                   "title": getattr(e, "parent_title", "")
                                            or ("第 %d 季" % sn if sn else "剧集"),
                                   "episodes": []})
                groups[-1]["episodes"].append(e)
            self.seasons = groups
            if self.season_index >= len(groups):
                self.season_index = 0
            self._build_season_row()
            self._build_episode_row()
            self._build_play_button()
            if not self.cast_people and items:
                self._load_cast(self._req_id, getattr(items[0], "guid", ""))
            self._layout_children()
            self._update_focus()
            self.update()
            self._maybe_autoplay()
            self._consume_pending_season()
        except Exception:
            traceback.print_exc()

    def _on_err(self, rid, err):
        try:
            if rid != self._req_id:
                return
            self.spinner.hide()
            self._toast("加载失败，请稍后重试")
            self.update()
        except Exception:
            traceback.print_exc()

    # ------------------------------------------------------------ 取数辅助
    def _raw(self):
        obj = self.detail or self.item
        raw = getattr(obj, "raw", None) if obj is not None else None
        return raw if isinstance(raw, dict) else {}

    def _genre_names(self):
        obj = self.detail or self.item
        ids = list(getattr(obj, "genres", None) or [])
        names = []
        mapping = self._genre_map or {}
        for gid in ids:
            try:
                key = int(gid)
            except (TypeError, ValueError):
                continue
            name = mapping.get(key)
            if name and name not in names:
                names.append(name)
        return names

    def _meta_segments(self):
        """[(text, is_sep)]：分级 / 年份 / 国家 · 国家 / 类型 · 类型。"""
        raw = self._raw()
        groups = []
        rating = str(raw.get("content_ratings") or "").strip()
        if rating:
            groups.append([rating])
        release = getattr(self.detail or self.item, "release_date", "") or ""
        if not release:
            release = str(getattr(self.detail or self.item, "year", "") or "")
        if release:
            groups.append([str(release)[:4]])
        countries = [_country_name(c) for c in (raw.get("production_countries") or []) if c]
        if countries:
            groups.append(countries[:3])
        genres = self._genre_names()
        if genres:
            groups.append(genres[:3])
        segments = []
        for gi, group in enumerate(groups):
            if gi > 0:
                segments.append((" / ", True))
            for vi, name in enumerate(group):
                if vi > 0:
                    segments.append((" · ", True))
                segments.append((str(name), False))
        return segments

    def _attr_pills(self):
        item = self.detail or self.item
        ms = getattr(item, "media_stream", {}) or {}
        pills = []
        for res in (ms.get("resolutions") or [])[:2]:
            label = _res_label(res)
            if label:
                pills.append(label)
        for kind in (ms.get("color_range_type") or [])[:1]:
            label = _color_label(kind)
            if label:
                pills.append(label)
        for kind in (ms.get("audio_type") or [])[:1]:
            label = _audio_label(kind)
            if label:
                pills.append(label)
        return pills

    def _library_name(self):
        item = self.detail or self.item
        name = str(getattr(item, "ancestor_name", "") or "").strip()
        return name

    def _overview_lines(self):
        item = self.detail or self.item
        text = (getattr(item, "overview", "") or "").strip()
        if not text:
            return [], False
        lines, _ = _wrap_lines(text, T.F_normal(28), T.S(self.COL_W))
        if len(lines) > self.OV_LINES:
            return lines[:self.OV_LINES], True
        return lines, False

    def _progress_info(self):
        """返回 (ratio, 剩余文案, 当前集号) 或 None。"""
        item = self.item
        if item is None:
            return None
        if getattr(item, "type", "") in ("TV", "Season"):
            ep = self._resume_episode()
            if ep is None:
                return None
            ts = int(getattr(ep, "ts", 0) or 0)
            dur = int(getattr(ep, "duration", 0) or 0)
            num = int(getattr(ep, "episode_number", 0) or 0)
        else:
            ts = int(getattr(item, "ts", 0) or 0)
            dur = int(getattr(item, "duration", 0) or 0)
            num = 0
        if dur <= 0:
            try:
                dur = int(getattr(item, "runtime", 0) or 0) * 60
            except (TypeError, ValueError):
                dur = 0
        if dur <= 0 or ts <= 0:
            return None
        ratio = max(0.0, min(1.0, ts / float(dur)))
        if ratio <= 0.005 or ratio >= 0.995:
            return None
        return ratio, _fmt_remain(dur - ts), num

    def _resume_episode(self, ensure=False):
        ep = self._server_resume_episode(0, ensure=ensure)
        if ep is not None:
            return ep
        eps = self._all_episodes()
        if not eps:
            return None
        best, best_ratio = None, 0.0
        for e in eps:
            r = float(getattr(e, "progress_ratio", 0.0) or 0.0)
            if 0.005 < r < 0.98 and r > best_ratio:
                best, best_ratio = e, r
        if best is not None:
            return best
        for e in eps:
            if not getattr(e, "watched", 0):
                return e
        return eps[0]

    def _match_resume(self, data, guid=""):
        """从 play_list 里挑出本剧最近看的那一集。

        记录里的 parent_guid 每集都不一样（服务器没回片条目的 guid），所以主
        要靠剧名比；列表本身按最近观看排序，取第一条命中即可。
        """
        want = _norm_title(getattr(self.item, "title", ""))
        hits = []
        for x in data or []:
            if not isinstance(x, dict) or x.get("type") != "Episode":
                continue
            same_parent = bool(guid) and str(x.get("parent_guid") or "") == str(guid)
            same_title = bool(want) and _norm_title(x.get("tv_title") or "") == want
            if same_parent or same_title:
                hits.append(x)
        # 刚起播会出现一条 ts=0 的记录（开局登记），别让它盖住真正看到一半的那集
        for x in hits:
            try:
                if int(x.get("ts") or 0) > 5:
                    return x
            except (TypeError, ValueError):
                continue
        return hits[0] if hits else None

    def _ensure_tv_resume(self):
        """同步拿一次服务器续播记录（3 秒内复用，防止连续请求）。"""
        now = time.time()
        if self._tv_resume_at and (now - self._tv_resume_at) < 3.0:
            return
        self._tv_resume_at = now
        try:
            data = self.ctx.api.play_list()
        except Exception:
            traceback.print_exc()
            return
        self._tv_resume = self._match_resume(data)

    def _server_resume_episode(self, season=0, ensure=True):
        """按服务器「继续观看」记录挑这一季的续播集（快看完了就跳下一集）。"""
        if ensure:
            self._ensure_tv_resume()
        rec = self._tv_resume
        if not isinstance(rec, dict):
            return None
        try:
            num = int(rec.get("episode_number") or 0)
            ts = int(rec.get("ts") or 0)
            dur = int(rec.get("duration") or 0)
        except (TypeError, ValueError):
            return None
        if num <= 0:
            return None
        pool = (self._episodes_of_season(season) if int(season or 0) > 0
                else self._all_episodes())
        if not pool:
            return None
        target = num
        if dur > 0 and ts / float(dur) >= 0.97:
            target = num + 1
        for e in pool:
            if int(getattr(e, "episode_number", 0) or 0) == target:
                return e
        for e in pool:
            if int(getattr(e, "episode_number", 0) or 0) == num:
                return e
        return None

    def _resume_episode_in(self, season):
        ep = self._server_resume_episode(season)
        if ep is not None:
            return ep
        eps = self._episodes_of_season(season)
        if not eps:
            return None
        for e in eps:
            r = float(getattr(e, "progress_ratio", 0.0) or 0.0)
            if 0.005 < r < 0.98:
                return e
        for e in eps:
            if not getattr(e, "watched", 0):
                return e
        return eps[0]

    def _all_episodes(self):
        out = []
        for s in self.seasons:
            out.extend(s.get("episodes") or [])
        return out or self.episodes

    def _current_season(self):
        if not self.seasons:
            return None
        idx = max(0, min(self.season_index, len(self.seasons) - 1))
        return self.seasons[idx]

    def _play_label(self):
        item = self.item
        if item is None:
            return "播放"
        if getattr(item, "type", "") in ("TV", "Season"):
            ep = self._resume_episode()
            num = int(getattr(ep, "episode_number", 0) or 0) if ep is not None else 0
            return ("第 %d 集" % num) if num else "播放"
        return "播放"

    def _season_index_of(self, season):
        season = int(season or 0)
        for i, g in enumerate(self.seasons):
            if int(g.get("number") or 0) == season:
                return i
        # 剧集没有分季信息（整部只有一个 season_number=0 的分组）：说「第一季」
        # 就是这一组，别判成「没有这一季」。
        if len(self.seasons) == 1 and season in (0, 1):
            return 0
        return -1

    def _episodes_of_season(self, season):
        idx = self._season_index_of(season)
        if idx < 0:
            return []
        return list(self.seasons[idx].get("episodes") or [])

    def _episode_by_number(self, num, season=0):
        num, season = int(num or 0), int(season or 0)
        if num <= 0:
            return None
        pool = self._episodes_of_season(season) if season > 0 else self._all_episodes()
        for e in pool:
            if int(getattr(e, "episode_number", 0) or 0) == num:
                return e
        return None

    def _select_season(self, season):
        """把详情页的季切过去，选集行才跟着变（不然播的是别季的同号集）。"""
        idx = self._season_index_of(season)
        if idx < 0:
            return False
        if idx != self.season_index:
            self.season_index = idx
            self._build_episode_row()
            self._build_play_button()
            self._layout_children()
            self._update_focus()
            self.update()
        return True

    def episodes_ready(self):
        return bool(self._episodes_loaded)

    def queue_season(self, season):
        """集数还没回来时先记下要哪一季，加载完直接接上，不再重搜一遍。

        只在「同一部片已经在打开中」时用：返回 True 表示已经记下，调用方就
        当成功，别再去搜——搜一次要多等五秒，人眼就是卡顿。
        """
        if self._episodes_loaded:
            return False
        self._pending_season = int(season or 0)
        if self._pending_season > 0:
            print("[play] 第 %d 季记下待续播，集数到位就开播" % self._pending_season,
                  flush=True)
            return True
        return False

    def _consume_pending_season(self):
        try:
            sea = int(getattr(self, "_pending_season", 0) or 0)
            if sea <= 0:
                return
            self._pending_season = 0
            if self._autoplay_done:
                return
            if self.play_season_number(sea):
                self._autoplay_done = True
        except Exception:
            traceback.print_exc()

    def play_episode_number(self, num, season=0):
        """按季/集直接播（语音「亮剑第二季第十集」）。

        返回 False 表示季或这一集还没加载出来、或者剧里没这一集——调用方要
        如实回一句「没找到」，别默默停在详情页让人以为语音没反应。
        """
        if int(season or 0) > 0 and not self._select_season(season):
            return False
        ep = self._episode_by_number(num, season)
        if ep is None:
            return False
        print("[play] 语音指定第 %d 季第 %d 集：%s"
              % (int(season or 0), int(num or 0),
                 getattr(ep, "title", "") or getattr(ep, "guid", "")), flush=True)
        self.navigate.emit("play", ep)
        return True

    def play_season_number(self, season):
        """只说「第二季」：切过去，播这一季接着上次看到的地方（没有就第一集）。"""
        if not self._select_season(season):
            return False
        eps = self._episodes_of_season(season)
        if not eps:
            return False
        best, best_ratio = None, 0.0
        for e in eps:
            r = float(getattr(e, "progress_ratio", 0.0) or 0.0)
            if 0.005 < r < 0.98 and r > best_ratio:
                best, best_ratio = e, r
        if best is None:
            for e in eps:
                if not getattr(e, "watched", 0):
                    best = e
                    break
        if best is None:
            best = eps[0]
        print("[play] 语音指定第 %d 季：%s"
              % (int(season or 0),
                 getattr(best, "title", "") or getattr(best, "guid", "")), flush=True)
        self.navigate.emit("play", best)
        return True

    def _play_target(self):
        item = self.item
        if item is not None and getattr(item, "type", "") in ("TV", "Season"):
            # 语音指定了季/集就按季集来，其次才是「接着上次看」
            want = int(getattr(self.ctx, "play_episode", 0) or 0)
            want_season = int(getattr(self.ctx, "play_season", 0) or 0)
            if want > 0 or want_season > 0:
                self.ctx.play_episode = 0
                self.ctx.play_season = 0
                if want_season > 0:
                    self._select_season(want_season)
                if want > 0:
                    ep = self._episode_by_number(want, want_season)
                    if ep is not None:
                        print("[play] 语音指定第 %d 季第 %d 集：%s"
                              % (want_season, want,
                                 getattr(ep, "title", "") or getattr(ep, "guid", "")),
                              flush=True)
                        return ep
                    print("[play] 语音指定第 %d 季第 %d 集没找到，退回接着上次看"
                          % (want_season, want), flush=True)
                elif want_season > 0:
                    eps = self._episodes_of_season(want_season)
                    if eps:
                        print("[play] 语音指定第 %d 季（%d 集可选），从该季接着看"
                              % (want_season, len(eps)), flush=True)
                        ep = self._resume_episode_in(want_season)
                        if ep is not None:
                            return ep
            ep = self._resume_episode(ensure=True)
            if ep is not None:
                print("[play] 接着上次看：%s（服务器续播记录）"
                      % (getattr(ep, "title", "") or getattr(ep, "guid", "")),
                      flush=True)
                return ep
        return self.item or self.detail

    # ------------------------------------------------------------ 收藏 / 已观看
    def _sync_fav_watch(self):
        obj = self.detail or self.item
        try:
            self._favorite = bool(int(getattr(obj, "is_favorite", 0) or 0))
        except (TypeError, ValueError):
            self._favorite = False
        raw = self._raw()
        try:
            self._watched = bool(int(raw.get("is_watched")
                                     if raw.get("is_watched") is not None
                                     else getattr(obj, "watched", 0) or 0))
        except (TypeError, ValueError):
            self._watched = False
        self.btn_heart.set_on(self._favorite)
        self.btn_watch.set_on(self._watched)

    def _toggle_favorite(self):
        if self._fav_busy:
            return
        item = self.detail or self.item
        if item is None:
            return
        guid = getattr(item, "guid", "") or getattr(self.item, "guid", "")
        if not guid:
            return
        want = not self._favorite
        self._fav_busy = True
        rid = self._req_id
        async_bg.run_bg(lambda: self.ctx.api.set_item_favorite(guid, want),
                        lambda r: self._on_fav_ok(rid, want),
                        lambda e: self._on_fav_err(rid, e))

    def _on_fav_ok(self, rid, want):
        try:
            if rid != self._req_id:
                return
            self._fav_busy = False
            self._favorite = bool(want)
            for obj in (self.detail, self.item):
                if obj is not None:
                    try:
                        obj.is_favorite = 1 if want else 0
                    except Exception:
                        pass
            self.btn_heart.set_on(self._favorite)
            self._toast("已收藏" if want else "已取消收藏")
            self.update()
        except Exception:
            traceback.print_exc()

    def _on_fav_err(self, rid, err):
        try:
            if rid != self._req_id:
                return
            self._fav_busy = False
            self._toast("收藏失败，请重试")
            self.update()
        except Exception:
            traceback.print_exc()

    def _toggle_watched(self):
        if self._watch_busy:
            return
        item = self.detail or self.item
        if item is None:
            return
        guid = getattr(item, "guid", "") or getattr(self.item, "guid", "")
        if not guid:
            return
        want = not self._watched
        self._watch_busy = True
        rid = self._req_id
        async_bg.run_bg(lambda: self.ctx.api.set_watched(guid, want),
                        lambda r: self._on_watch_ok(rid, want),
                        lambda e: self._on_watch_err(rid, e))

    def _on_watch_ok(self, rid, want):
        try:
            if rid != self._req_id:
                return
            self._watch_busy = False
            self._watched = bool(want)
            for obj in (self.detail, self.item):
                if obj is not None:
                    try:
                        obj.watched = 1 if want else 0
                    except Exception:
                        pass
            self.btn_watch.set_on(self._watched)
            self._toast("已标记为已看" if want else "已取消已看")
            self.update()
        except Exception:
            traceback.print_exc()

    def _on_watch_err(self, rid, err):
        try:
            if rid != self._req_id:
                return
            self._watch_busy = False
            self._toast("操作失败，请重试")
            self.update()
        except Exception:
            traceback.print_exc()

    def _toast(self, text):
        try:
            self._toast_text = text
            self.update()
            QTimer.singleShot(2000, self._clear_toast)
        except Exception:
            traceback.print_exc()

    def _clear_toast(self):
        try:
            self._toast_text = ""
            self.update()
        except Exception:
            pass

    # ------------------------------------------------------------ 图片
    def _load_images(self):
        item = self.detail or self.item
        if item is None:
            return
        try:
            logo_path = getattr(item, "logos", "") or getattr(item, "logo", "")
            url = self.ctx.api.image_url(logo_path, 800) if logo_path else ""
            if url and url != self._logo_url:
                self._logo_url = url
                self._logo = self.ctx.images.get(url, self._on_logo)
                if self._logo is None:
                    self._logo = self.ctx.images.peek(url)
            bd = self.ctx.api.image_url(getattr(item, "backdrops", "") or getattr(item, "poster", ""), 1600)
            if bd and bd != self._backdrop_url:
                self._backdrop_url = bd
                self._backdrop = self.ctx.images.get(bd, self._on_backdrop)
                if self._backdrop is None:
                    self._backdrop = self.ctx.images.peek(bd)
            poster = getattr(item, "poster", "") or ""
            if poster:
                purl = self.ctx.api.image_url(poster, 600)
                self._poster = self.ctx.images.peek(purl)
        except Exception:
            traceback.print_exc()

    def _on_logo(self, url, pm):
        try:
            self._logo = pm
            self.update()
        except Exception:
            traceback.print_exc()

    def _on_backdrop(self, url, pm):
        try:
            self._backdrop = pm
            self.update()
        except Exception:
            traceback.print_exc()

    # ------------------------------------------------------------ 子控件
    def _build_play_button(self):
        try:
            self.btn_play.set_text(self._play_label())
        except Exception:
            traceback.print_exc()

    def _build_season_row(self):
        try:
            if self.season_row is not None:
                self.season_row.hide()
                self.season_row.deleteLater()
                self.season_row = None
            if not self.seasons:
                return
            item = self.detail or self.item
            poster = getattr(item, "poster", "") or ""
            score = ""
            try:
                v = float(getattr(item, "vote_average", "") or 0)
                score = "%.1f" % v if v > 0 else ""
            except (TypeError, ValueError):
                score = ""
            res = ""
            ms = getattr(item, "media_stream", {}) or {}
            resolutions = ms.get("resolutions") or []
            if resolutions:
                res = _res_label(resolutions[0])
            year = (getattr(item, "release_date", "") or "")[:4]
            cards = []
            for idx, group in enumerate(self.seasons):
                eps = group.get("episodes") or []
                title = group.get("title") or ("第 %d 季" % (group.get("number") or idx + 1))
                if "季" not in title:
                    title = "第 %d 季" % (group.get("number") or idx + 1)
                count = len(eps)
                meta = "共 %d 集" % count if count else ""
                if year:
                    meta = (meta + " · " + year) if meta else year
                cards.append(SeasonCard({"title": title, "meta": meta, "poster": poster,
                                         "score": score, "res": res},
                                        self.ctx.images, self))
            self.season_row = Row(cards, gap=30, parent=self)
            self.season_row.item_activated.connect(self._on_season_activated)
            self.season_row.relayout()
            for c in self.season_row.cards:
                c.show()
            self.season_row.show()
        except Exception:
            traceback.print_exc()

    def _build_episode_row(self):
        try:
            if self.episode_row is not None:
                self.episode_row.hide()
                self.episode_row.deleteLater()
                self.episode_row = None
            group = self._current_season()
            if not group or not group.get("episodes"):
                return
            chips = [EpisodeChip(e) for e in group["episodes"]]
            self.episode_row = Row(chips, gap=20, parent=self)
            self.episode_row.item_activated.connect(self._on_episode_activated)
            self.episode_row.relayout()
            for c in self.episode_row.cards:
                c.show()
            self.episode_row.show()
        except Exception:
            traceback.print_exc()

    def _build_cast_row(self):
        try:
            if self.cast_row is not None:
                self.cast_row.hide()
                self.cast_row.deleteLater()
                self.cast_row = None
            if not self.cast_people:
                return
            cards = [CastCard(p, self.ctx.images) for p in self.cast_people]
            self.cast_row = Row(cards, gap=self.CAST_GAP, parent=self)
            self.cast_row.relayout()
            for c in self.cast_row.cards:
                c.show()
            self.cast_row.show()
        except Exception:
            traceback.print_exc()

    def _on_season_activated(self, payload):
        try:
            card = payload
            idx = 0
            if self.season_row is not None:
                try:
                    idx = self.season_row.cards.index(card)
                except ValueError:
                    idx = 0
            self._select_season_index(idx)
        except Exception:
            traceback.print_exc()

    def _on_episode_activated(self, payload):
        try:
            card = payload
            item = getattr(card, "data", None)
            if item is not None:
                self.navigate.emit("play", item)
        except Exception:
            traceback.print_exc()

    def _select_season_index(self, idx):
        """按分组下标切季（左右键 / 遥控切季用）。

        注意别叫 _select_season：那个是按「第几季」的季号切，两个同名会让后
        定义的把前一个整个盖掉，语音说「第 N 季」就永远跳不动。
        """
        try:
            if not self.seasons:
                return
            idx = max(0, min(len(self.seasons) - 1, int(idx)))
            if idx == self.season_index and self.episode_row is not None:
                return
            self.season_index = idx
            self._build_episode_row()
            self._build_play_button()
            self._layout_children()
            self._update_focus()
            self.update()
        except Exception:
            traceback.print_exc()

    # ------------------------------------------------------------ 布局
    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._layout_children()

    def _visible_movie_drops(self):
        item = self.item
        if item is None:
            return False
        return getattr(item, "type", "") not in ("TV", "Season")

    def _layout_children(self):
        try:
            w, h = self.width(), self.height()
            if w <= 0 or h <= 0:
                return
            mx = T.S(self.MX)
            self._placed = []
            g = {}
            # ---- 纵向流式布局 ----
            logo = QRect(mx, T.S(self.LOGO_TOP), T.S(self.LOGO_MAX_W), T.S(self.LOGO_BOX_H))
            g["logo"] = logo
            y = logo.bottom()
            y = T.S(self.META_Y)
            g["meta"] = QRect(mx, y, T.S(self.COL_W), T.S(self.META_H))
            y = T.S(self.TAG_Y)
            g["tags"] = QRect(mx, y, T.S(self.COL_W), T.S(self.TAG_H))
            y = T.S(self.OV_Y)
            ov_lines, ov_more = self._overview_lines()
            n_lines = len(ov_lines) + (1 if ov_more else 0)
            g["ov"] = QRect(mx, y, T.S(self.COL_W), T.S(self.OV_LINE) * max(1, n_lines))
            g["ov_lines"] = ov_lines
            g["ov_more"] = ov_more
            y += T.S(self.OV_LINE) * max(1, n_lines) + T.S(44)

            prog = self._progress_info()
            g["prog"] = prog
            if prog is not None:
                ratio, remain, ep_num = prog
                g["bar"] = QRect(mx, y, T.S(self.BAR_W), T.S(self.BAR_H))
                g["remain"] = QRect(mx + T.S(self.BAR_W) + T.S(22), y - T.S(10),
                                    T.S(460), T.S(self.BAR_H) + T.S(20))
                y += T.S(self.BAR_H) + T.S(25)
            g["btn_y"] = y
            bx = mx
            self.btn_play.move(bx, y)
            self._placed.append((self.btn_play, bx, y))
            bx += self.btn_play.width() + T.S(20)
            self.btn_heart.move(bx, y)
            self._placed.append((self.btn_heart, bx, y))
            bx += self.btn_heart.width() + T.S(28)
            self.btn_watch.move(bx, y)
            self._placed.append((self.btn_watch, bx, y))
            y += T.S(self.BTN_H)

            rows = []
            rows.append({"items": [self.btn_play, self.btn_heart, self.btn_watch],
                         "top": g["btn_y"], "h": T.S(self.BTN_H), "row": None})

            is_movie = self._visible_movie_drops()
            # ---- 电影：字幕 / 音频 ----
            if is_movie:
                y += T.S(47)
                g["label_y"] = y
                g["drop_y"] = y + T.S(38) + T.S(19)
                self.drop_sub.move(mx, g["drop_y"])
                self.drop_audio.move(mx + T.S(self.DROP_COL), g["drop_y"])
                self._placed.append((self.drop_sub, mx, g["drop_y"]))
                self._placed.append((self.drop_audio, mx + T.S(self.DROP_COL), g["drop_y"]))
                self.drop_sub.show()
                self.drop_audio.show()
                rows.append({"items": [self.drop_sub, self.drop_audio], "top": g["drop_y"],
                             "h": T.S(DropButton.H), "row": None})
                g["drops"] = True
                y = g["drop_y"] + T.S(DropButton.H) + T.S(73)
            else:
                self.drop_sub.hide()
                self.drop_audio.hide()
                g["drops"] = False
                # ---- 剧集：共 N 季 + 季卡 ----
                y += T.S(33)
                g["season_title_y"] = y
                y += T.S(self.SEC_TITLE_H) + T.S(8)
                if self.season_row is not None:
                    sh = self.season_row.height()
                    g["season_row_y"] = y
                    sw = min(w - mx - T.S(40), self.season_row.content_width)
                    self.season_row.setGeometry(mx, y, max(T.S(200), sw), sh)
                    self.season_row.relayout()
                    if self.season_row.cards:
                        self.season_row.focus_index(self.season_index, animate=False,
                                                    viewport_width=self.season_row.width())
                    self._placed.append((self.season_row, mx, y))
                    rows.append({"items": [], "top": y, "h": sh,
                                 "row": self.season_row, "content": self.season_row.content_width})
                    y += sh + T.S(58)
                # 选集
                group = self._current_season()
                if self.episode_row is not None and group:
                    g["ep_title_y"] = y
                    y += T.S(36) + T.S(12)
                    eh = self.episode_row.height()
                    ew = w - mx * 2
                    self.episode_row.setGeometry(mx, y, ew, eh)
                    self.episode_row.relayout()
                    self._placed.append((self.episode_row, mx, y))
                    rows.append({"items": [], "top": y, "h": eh,
                                 "row": self.episode_row,
                                 "content": self.episode_row.content_width})
                    y += eh + T.S(50)

            # ---- 演职人员 ----
            if self.cast_row is not None:
                g["cast_title_y"] = y
                y += T.S(self.SEC_TITLE_H) + T.S(26)
                ch = self.cast_row.height()
                cw = w - mx - T.S(40)
                self.cast_row.setGeometry(mx, y, cw, ch)
                self.cast_row.relayout()
                self._placed.append((self.cast_row, mx, y))
                rows.append({"items": [], "top": y, "h": ch,
                             "row": self.cast_row,
                             "content": self.cast_row.content_width})
                y += ch + T.S(58)

            # ---- 文件信息 / 播放信息（电影） ----
            g["file_title_y"] = None
            if is_movie and self._file_info_lines():
                g["file_title_y"] = y
                y += T.S(self.SEC_TITLE_H) + T.S(10)
                lines = self._file_info_lines()
                g["file_lines"] = lines
                y += T.S(34) * max(1, len(lines))
                y += T.S(34)
                g["playinfo_title_y"] = y
                y += T.S(self.SEC_TITLE_H) + T.S(12)
                g["playinfo_y"] = y
                y += T.S(150)
            y += T.S(self.BOTTOM_PAD)
            self._content_h = y
            g["content_h"] = y
            self._g = g

            # ---- 滚动钳制 + 子控件定位 ----
            self._scroll = max(0, min(int(self._scroll), self._max_scroll()))
            self._apply_scroll()
            self._rows = rows
            # 焦点越界修正
            if self._rows:
                self.fr = max(0, min(self.fr, len(self._rows) - 1))
                self.fc = max(0, min(self.fc, len(self._rows[self.fr]["items"]) - 1))
                if self._rows[self.fr]["row"] is not None:
                    self.fc = max(0, min(self.fc, len(self._rows[self.fr]["row"].cards) - 1))
            self.spinner.setGeometry(int(w / 2 - T.S(28)), int(h / 2 - T.S(28)), T.S(56), T.S(56))
            self.menu.setGeometry(self.menu.x(), self.menu.y(), self.menu.width(), self.menu.height())
        except Exception:
            traceback.print_exc()

    def _max_scroll(self):
        try:
            return max(0, int(self._content_h - self.height() + T.S(20)))
        except Exception:
            return 0

    def _on_scroll_anim(self, value):
        try:
            self._scroll = int(value)
            self._apply_scroll()
        except Exception:
            traceback.print_exc()

    def _apply_scroll(self):
        try:
            for widget, x, y in self._placed:
                widget.move(int(x), int(y - self._scroll))
            self.update()
        except Exception:
            traceback.print_exc()

    def _scroll_to(self, target, animate=True):
        target = max(0, min(int(target), self._max_scroll()))
        if abs(target - self._scroll) < 2:
            return
        self._scroll_anim.stop()
        if not animate:
            self._scroll = target
            self._apply_scroll()
            return
        # 同 home：起点 float / 终点 float，避免 QVariantAnimation 不插值
        self._scroll_anim.setStartValue(float(self._scroll))
        self._scroll_anim.setEndValue(float(target))
        self._scroll_anim.start()

    def _ensure_visible(self, row):
        try:
            h = self.height()
            top = row["top"] - self._scroll
            bottom = top + row["h"]
            pad_top = T.S(50)
            pad_bottom = T.S(70)
            target = self._scroll
            if bottom > h - pad_bottom:
                target = row["top"] + row["h"] - (h - pad_bottom)
            if top < pad_top:
                target = row["top"] - pad_top
            target = max(0, min(target, self._max_scroll()))
            if abs(target - self._scroll) > 2:
                self._scroll_to(target)
        except Exception:
            traceback.print_exc()

    # ------------------------------------------------------------ 焦点
    def _update_focus(self):
        try:
            for ri, row in enumerate(self._rows):
                active = (ri == self.fr)
                if row.get("row") is not None:
                    r = row["row"]
                    if active:
                        r.focus_index(self.fc, animate=False, viewport_width=r.width())
                    else:
                        for c in r.cards:
                            c.set_focused(False)
                else:
                    for i, widget in enumerate(row["items"]):
                        widget.set_focused(active and i == self.fc)
            if self._rows:
                self._ensure_visible(self._rows[self.fr])
        except Exception:
            traceback.print_exc()

    def _row_len(self, row):
        if row.get("row") is not None:
            return len(row["row"].cards)
        return len(row["items"])

    def _move_horizontal(self, action):
        if not self._rows:
            return
        row = self._rows[self.fr]
        n = self._row_len(row)
        if n <= 0:
            return
        if action == "left":
            self.fc = max(0, self.fc - 1)
        else:
            self.fc = min(n - 1, self.fc + 1)
        self._col_mem[self.fr] = self.fc
        self._update_focus()

    def _move_vertical(self, action):
        if not self._rows:
            return
        if action == "down":
            if self.fr < len(self._rows) - 1:
                self._col_mem[self.fr] = self.fc
                self.fr += 1
                n = self._row_len(self._rows[self.fr])
                self.fc = min(self._col_mem.get(self.fr, 0), max(0, n - 1))
                self._update_focus()
            else:
                # 已到最后一排：继续下移页面（原版是整页上滚）
                self._scroll_to(self._scroll + T.S(220))
        else:
            if self.fr > 0:
                self._col_mem[self.fr] = self.fc
                self.fr -= 1
                n = self._row_len(self._rows[self.fr])
                self.fc = min(self._col_mem.get(self.fr, 0), max(0, n - 1))
                self._update_focus()
            else:
                self._scroll_to(self._scroll - T.S(220))

    def _maybe_autoplay(self):
        """语音搜索进来时自动把第一个结果播了；剧集等 episodes 到位再播。"""
        try:
            guid = str(getattr(self.ctx, "autoplay_guid", "") or "")
            if not guid or self._autoplay_done or self.item is None:
                return
            if str(getattr(self.item, "guid", "")) != guid:
                return
            typ = getattr(self.item, "type", "")
            if typ in ("TV", "Season") and not self.episodes:
                return
            self._autoplay_done = True
            self.ctx.autoplay_guid = ""
            QTimer.singleShot(180, self._on_play)
        except Exception:
            traceback.print_exc()

    def _on_play(self):
        try:
            target = self._play_target()
            if target is not None:
                self.navigate.emit("play", target)
        except Exception:
            traceback.print_exc()

    def _ok_current(self):
        try:
            if not self._rows:
                return
            row = self._rows[self.fr]
            if row.get("row") is not None:
                card = row["row"].current()
                if card is not None:
                    card.activate()
                return
            items = row["items"]
            if 0 <= self.fc < len(items):
                items[self.fc].activate()
        except Exception:
            traceback.print_exc()

    # ------------------------------------------------------------ 下拉菜单
    def _open_menu(self, kind):
        try:
            if kind == "sub":
                items = [("关闭字幕", -1)]
                for i, track in enumerate(self.sub_tracks):
                    items.append((self._track_name(track, i, "sub"), i))
                current = self.sub_index
                if len(items) <= 1:
                    self._toast("没有可用字幕")
                    return
                anchor = self.drop_sub
            else:
                if not self.audio_tracks:
                    self._toast("没有可用音频")
                    return
                items = [(self._track_name(t, i, "audio"), i)
                         for i, t in enumerate(self.audio_tracks)]
                current = self.audio_index
                anchor = self.drop_audio
            start = 0
            for i, (_, value) in enumerate(items):
                if value == current:
                    start = i
                    break
            self._menu_kind = kind
            self.menu.set_items(items, current, start)
            ax = int(anchor.x())
            ay = int(anchor.y() + anchor.height() + T.S(8))
            if ay + self.menu.height() > self.height() - T.S(16):
                ay = int(anchor.y() - self.menu.height() - T.S(8))
            ay = max(T.S(12), ay)
            self.menu.move(ax, ay)
            self.menu.show()
            self.menu.raise_()
            self.update()
        except Exception:
            traceback.print_exc()

    def _on_menu_selected(self, value):
        try:
            if self._menu_kind == "sub":
                try:
                    self.sub_index = int(value)
                except (TypeError, ValueError):
                    self.sub_index = -1
            else:
                try:
                    self.audio_index = max(0, int(value))
                except (TypeError, ValueError):
                    self.audio_index = 0
            self._refresh_drop_labels()
            self.menu.hide()
            self.update()
        except Exception:
            traceback.print_exc()

    def _menu_key(self, action):
        try:
            if action in ("up", "down"):
                self.menu.move_index(-1 if action == "up" else 1)
                return True
            if action in ("ok", "back", "menu"):
                if action == "ok":
                    self.menu.selected.emit(self.menu.take())
                else:
                    self.menu.hide()
                return True
            return True
        except Exception:
            traceback.print_exc()
            return True

    # ------------------------------------------------------------ 按键
    def handle_key(self, action: str) -> bool:
        try:
            if self.menu.isVisible():
                return self._menu_key(action)
            if action == "back":
                self.navigate.emit("back", None)
                return True
            if action in ("left", "right"):
                self._move_horizontal(action)
                return True
            if action in ("up", "down"):
                self._move_vertical(action)
                return True
            if action in ("ok", "menu"):
                self._ok_current()
                return True
            return False
        except Exception:
            traceback.print_exc()
            return True

    # ------------------------------------------------------------ 绘制
    def paintEvent(self, ev):
        try:
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            self._paint_bg(p)
            if self._g:
                self._paint_logo(p)
                self._paint_meta(p)
                self._paint_tags(p)
                self._paint_overview(p)
                self._paint_progress(p)
                if self._g.get("drops"):
                    self._paint_drop_labels(p)
                if self._g.get("season_title_y") is not None:
                    self._paint_season_title(p)
                if self._g.get("ep_title_y") is not None:
                    self._paint_episode_title(p)
                if self._g.get("cast_title_y") is not None:
                    self._paint_section_title(p, self._g["cast_title_y"], "演职人员")
                if self._g.get("file_title_y") is not None:
                    self._paint_file_section(p)
                if self._g.get("playinfo_title_y") is not None:
                    self._paint_playinfo(p)
            self._paint_toast(p)
            p.end()
        except Exception:
            traceback.print_exc()

    def _sy(self, y):
        return int(y - self._scroll)

    def _paint_bg(self, p: QPainter):
        w, h = self.width(), self.height()
        p.fillRect(self.rect(), T.BG)
        if self._backdrop is not None and not self._backdrop.isNull():
            scaled = self._backdrop.scaled(w, h, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                           Qt.TransformationMode.SmoothTransformation)
            p.drawPixmap(int((w - scaled.width()) / 2), int((h - scaled.height()) / 2), scaled)
        # 左侧压暗渐变（保证信息列可读，右侧保留剧照）
        grad = QLinearGradient(0, 0, w, 0)
        grad.setColorAt(0.0, QColor(13, 15, 19, 250))
        grad.setColorAt(0.30, QColor(13, 15, 19, 242))
        grad.setColorAt(0.45, QColor(13, 15, 19, 224))
        grad.setColorAt(0.60, QColor(13, 15, 19, 176))
        grad.setColorAt(0.78, QColor(13, 15, 19, 118))
        grad.setColorAt(1.0, QColor(13, 15, 19, 142))
        p.fillRect(self.rect(), QBrush(grad))
        vert = QLinearGradient(0, 0, 0, h)
        vert.setColorAt(0.0, QColor(13, 15, 19, 120))
        vert.setColorAt(0.28, QColor(13, 15, 19, 20))
        vert.setColorAt(0.75, QColor(13, 15, 19, 90))
        vert.setColorAt(1.0, QColor(13, 15, 19, 210))
        p.fillRect(self.rect(), QBrush(vert))

    def _paint_logo(self, p: QPainter):
        box = self._g.get("logo")
        if box is None:
            return
        pm = self._logo
        y = self._sy(box.top())
        if pm is not None and not pm.isNull():
            max_w, max_h = box.width(), box.height()
            scaled = pm.scaled(max_w, max_h, Qt.AspectRatioMode.KeepAspectRatio,
                               Qt.TransformationMode.SmoothTransformation)
            p.drawPixmap(box.left(), y + box.height() - scaled.height(), scaled)
            return
        item = self.detail or self.item
        title = getattr(item, "title", "") or ""
        if not title:
            return
        f = T.F(60, QFont.Weight.DemiBold)
        fm = QFontMetrics(f)
        draw_text(p, QRect(box.left(), y + box.height() - fm.height(),
                           min(box.width() * 2, self.width() - box.left() - T.S(80)),
                           fm.height()), title, f, QColor("#f2f3f5"))

    def _paint_meta(self, p: QPainter):
        box = self._g.get("meta")
        if box is None:
            return
        segments = self._meta_segments()
        if not segments:
            return
        font = T.F_normal(28)
        fm = QFontMetrics(font)
        x = box.left()
        y = self._sy(box.top())
        p.setFont(font)
        n = len(segments)
        for idx, (text, is_sep) in enumerate(segments):
            if is_sep:
                color = QColor("#6f747d")
            else:
                color = QColor("#d9dbe0")
            p.setPen(color)
            adv = fm.horizontalAdvance(text)
            p.drawText(QRect(int(x), y, int(adv) + 4, box.height()),
                       int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), text)
            x += adv
            if x > self.width() - T.S(120):
                break

    def _paint_tags(self, p: QPainter):
        box = self._g.get("tags")
        if box is None:
            return
        pills = self._attr_pills()
        y = self._sy(box.top())
        h = T.S(self.PILL_H)
        pill_font = T.F_normal(22)
        fm = QFontMetrics(pill_font)
        x = box.left()
        for label in pills:
            w = fm.horizontalAdvance(label) + T.S(22)
            r = QRectF(x, y + (box.height() - h) / 2, w, h)
            p.setBrush(QColor(255, 255, 255, 20))
            p.setPen(QPen(QColor(255, 255, 255, 62), max(1.0, T.raw(1.2))))
            p.drawRoundedRect(r, T.S(6), T.S(6))
            draw_text(p, r.toRect(), label, pill_font, QColor("#d7d9de"),
                      Qt.AlignmentFlag.AlignCenter)
            x += w + T.S(14)
        # 分隔 + 媒体库
        cy = y + box.height() / 2
        if pills:
            slash_font = T.F_normal(26)
            draw_text(p, QRect(int(x), y, T.S(24), box.height()), "/", slash_font,
                      QColor("#6f747d"), Qt.AlignmentFlag.AlignCenter)
            x += T.S(28)
        icon = QRectF(x, cy - T.S(15), T.S(30), T.S(30))
        _draw_library(p, icon, QColor("#b9bdc5"), max(1.4, T.raw(2.0)))
        x = icon.right() + T.S(14)
        name = self._library_name()
        if name:
            draw_text(p, QRect(int(x), y, T.S(240), box.height()), name, T.F_normal(26),
                      QColor("#d7d9de"))

    def _paint_overview(self, p: QPainter):
        box = self._g.get("ov")
        if box is None:
            return
        lines = self._g.get("ov_lines") or []
        more = self._g.get("ov_more")
        font = T.F_normal(28)
        p.setFont(font)
        p.setPen(QColor("#cfd2d8"))
        y = self._sy(box.top())
        line_h = T.S(self.OV_LINE)
        for i, line in enumerate(lines):
            p.drawText(QRect(box.left(), y + line_h * i, box.width(), line_h),
                       int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), line)
        if more:
            p.drawText(QRect(box.left(), y + line_h * len(lines), box.width(), line_h),
                       int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), "...")

    def _paint_progress(self, p: QPainter):
        info = self._g.get("prog")
        if not info:
            return
        ratio, remain, ep_num = info
        bar = self._g.get("bar")
        if bar is None:
            return
        y = self._sy(bar.top())
        r = QRectF(bar.left(), y, bar.width(), bar.height())
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 92))
        p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
        p.setBrush(QColor("#3a5fd0"))
        p.drawRoundedRect(QRectF(r.left(), r.top(), max(r.height(), r.width() * ratio), r.height()),
                          r.height() / 2, r.height() / 2)
        rr = self._g.get("remain")
        draw_text(p, QRect(rr.left(), y - T.S(10), rr.width(), bar.height() + T.S(20)),
                  remain, T.F_normal(28), QColor("#d7d9de"))

    def _paint_drop_labels(self, p: QPainter):
        y = self._g.get("label_y")
        if y is None:
            return
        sy = self._sy(y)
        draw_text(p, QRect(T.S(self.MX), sy, T.S(200), T.S(38)), "字幕", T.F_normal(28),
                  QColor("#c9cdd4"))
        draw_text(p, QRect(T.S(self.MX + self.DROP_COL), sy, T.S(200), T.S(38)), "音频",
                  T.F_normal(28), QColor("#c9cdd4"))

    def _paint_section_title(self, p: QPainter, y, text):
        draw_text(p, QRect(T.S(self.MX), self._sy(y), T.S(400), T.S(self.SEC_TITLE_H)), text,
                  T.F_medium(30), QColor("#e8e9ec"))

    def _paint_season_title(self, p: QPainter):
        y = self._g.get("season_title_y")
        if y is None:
            return
        n = max(1, len(self.seasons))
        self._paint_section_title(p, y, "共 %d 季" % n)

    def _paint_episode_title(self, p: QPainter):
        y = self._g.get("ep_title_y")
        group = self._current_season() or {}
        if y is None:
            return
        count = len(group.get("episodes") or [])
        title = group.get("title") or "剧集"
        if len(self.seasons) > 1:
            text = "选集 · %s · 共 %d 集" % (title, count)
        else:
            text = "选集 · 共 %d 集" % count
        draw_text(p, QRect(T.S(self.MX), self._sy(y), T.S(700), T.S(36)), text,
                  T.F_medium(26), QColor("#c9cdd4"))

    def _file_info_lines(self):
        if not self._stream:
            return []
        files = self._stream.get("files") or []
        if not files:
            return []
        f = files[0]
        path = str(f.get("path") or f.get("file_name") or "")
        if not path:
            return []
        size = _fmt_size(f.get("size"))
        created = _fmt_time(f.get("create_time"))
        added = _fmt_time(f.get("timestamp") or f.get("update_time"))
        bits = []
        if size:
            bits.append(("文件大小：", size))
        if created:
            bits.append(("文件创建日期：", created))
        if added:
            bits.append(("添加日期：", added))
        return [path, bits]

    def _paint_file_section(self, p: QPainter):
        y = self._g.get("file_title_y")
        if y is None:
            return
        self._paint_section_title(p, y, "文件信息")
        lines = self._g.get("file_lines") or []
        if not lines:
            return
        font_l = T.F_normal(22)
        font_v = T.F_normal(22)
        fm_l = QFontMetrics(font_l)
        base = self._sy(y) + T.S(self.SEC_TITLE_H) + T.S(10)
        x = T.S(self.MX)
        path = lines[0]
        label = "文件位置："
        draw_text(p, QRect(x, base, T.S(150), T.S(34)), label, font_l, QColor("#8f959e"))
        vx = x + fm_l.horizontalAdvance(label)
        avail = self.width() - vx - T.S(self.MX)
        draw_text(p, QRect(vx, base, avail, T.S(34)), path, font_v, QColor("#a9aeb7"))
        if len(lines) > 1:
            x2 = x
            y2 = base + T.S(38)
            for label, value in lines[1]:
                draw_text(p, QRect(x2, y2, T.S(200), T.S(32)), label, font_l, QColor("#8f959e"))
                x2 += fm_l.horizontalAdvance(label)
                draw_text(p, QRect(x2, y2, T.S(320), T.S(32)), value, font_v, QColor("#a9aeb7"))
                x2 += fm_l.horizontalAdvance(value) + T.S(46)

    def _paint_playinfo(self, p: QPainter):
        y = self._g.get("playinfo_title_y")
        if y is None:
            return
        self._paint_section_title(p, y, "播放信息")
        card = self._g.get("playinfo_y")
        if card is None:
            return
        x = T.S(64)
        w = self.width() - T.S(128)
        top = self._sy(card)
        h = T.S(150)
        p.setBrush(QColor(255, 255, 255, 15))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(x, top, w, h), T.S(14), T.S(14))
        cols = [("视频", self._video_info_text()), ("音频", self._audio_info_text()),
                ("字幕", self.drop_sub.label)]
        col_w = w / 3.0
        for i, (label, value) in enumerate(cols):
            cx = x + T.S(46) + col_w * i
            icon_color = QColor("#b6bbc3")
            _draw_section_icon(p, i, QRectF(cx, top + T.S(26), T.S(26), T.S(26)), icon_color)
            draw_text(p, QRect(int(cx + T.S(38)), top + T.S(24), int(col_w - T.S(70)), T.S(30)),
                      label, T.F_normal(22), QColor("#9aa0a9"))
            draw_text(p, QRect(int(cx), top + T.S(66), int(col_w - T.S(50)), T.S(60)), value,
                      T.F_normal(22), QColor("#c2c7cf"))
        draw_text(p, QRect(int(x + w - T.S(230)), top + T.S(46), T.S(180), T.S(34)), "→",
                  T.F_normal(26), QColor("#8b919a"),
                  Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        draw_text(p, QRect(int(x + w - T.S(230)), top + T.S(88), T.S(180), T.S(40)), "查看全部",
                  T.F_normal(22), QColor("#8b919a"),
                  Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

    def _video_info_text(self):
        vs = self._stream.get("video_streams") or []
        if not vs:
            return "—"
        v = vs[0]
        bits = []
        res = _res_label(v.get("resolution_type"))
        if res:
            bits.append(res)
        codec = str(v.get("codec_name") or "").upper()
        if codec:
            bits.append(codec)
        try:
            bps = float(v.get("bps") or 0) / 1000000.0
            if bps > 0:
                bits.append("%.2f Mbps" % bps)
        except (TypeError, ValueError):
            pass
        try:
            depth = int(v.get("bit_depth") or 0)
            if depth:
                bits.append("%d bit" % depth)
        except (TypeError, ValueError):
            pass
        return " ".join(bits) or "—"

    def _audio_info_text(self):
        auds = self.audio_tracks
        if not auds:
            return "未知音频"
        a = auds[max(0, min(self.audio_index, len(auds) - 1))]
        bits = []
        atype = _audio_label(a.get("audio_type"))
        if atype:
            bits.append(atype)
        codec = str(a.get("codec_name") or "").upper()
        if codec:
            bits.append(codec)
        layout = str(a.get("channel_layout") or "")
        if layout:
            bits.append(layout.upper())
        rate = str(a.get("sample_rate") or "")
        if rate:
            try:
                bits.append("%d Hz" % int(rate))
            except ValueError:
                pass
        return " · ".join(bits) or "未知音频"

    def _paint_toast(self, p: QPainter):
        if not self._toast_text:
            return
        fm = QFontMetrics(T.F_medium(24))
        tw = fm.horizontalAdvance(self._toast_text) + T.S(60)
        th = T.S(56)
        x = int((self.width() - tw) / 2)
        y = T.S(40)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, 200))
        p.drawRoundedRect(QRectF(x, y, tw, th), th / 2, th / 2)
        draw_text(p, QRect(x, y, tw, th), self._toast_text, T.F_medium(24), T.TEXT,
                  Qt.AlignmentFlag.AlignCenter)
