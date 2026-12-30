"""播放页：mpv 嵌入 + 自绘 OSD（遥控器友好，布局对齐原版 Android 飞牛TV）。

原版布局（artifacts/shots/r3-*.png 逐张核对）：
  * OSD 只有**底部一条**：左下大号片名（剧集在片名上方多一行「第 N 集 · 集名」小字），
    片名下全宽进度条（蓝色已播 + 灰色轨道 + 圆形滑块），进度条下方左侧「当前 / 总长」，
    再下面一行文本按钮；
  * 按钮行：电影 = 原画 / 字幕 / 音频 / 倍速 / 设置；
    剧集 = 选集 / 原画 / 字幕 / 音频 / 倍速 / 设置（**没有**上一集/下一集按钮）；
    按钮无背景，只有焦点项是白色胶囊底 + 深色文字；面板打开时当前按钮胶囊常亮；
  * 「原画」面板：左侧竖排「常规 / 高级」，右侧清晰度列表（自动 / ✓原始画质 / 720P / 540P…），
    焦点可在两栏之间左右移动；
  * 「设置」面板：左侧竖排（连播/片头片尾、画面比例、播放信息、解码方式、高级），右侧对应内容；
  * 「选集」面板：底部横向剧集卡片（缩略图 + 集数标题 + 时长）；
  * 暂停态：画面中央圆形深色底 + 白色播放三角；暂停时 OSD 常驻不自动隐藏。
  * 盒子（Xorg + openbox）没有合成器：OSD 仍是不透明浮条（不做全屏半透明），
    中央暂停圆盘用 setMask 裁成圆形窗口，圆外视频照常可见。

保留能力：5s 无操作自动隐藏、直连（Range）优先 + 转码回退、掉线重连、失败重试、
进度回写（15s）、上下键唤出 OSD、左右 seek ±10s、二次返回退出、直连模式 mpv aid/sid 秒切轨。

约定：所有回调 try/except（PyQt6 槽异常会 kill 进程）；尺寸一律 T.S()/T.F()（4K 自动 ×2）。
"""
from __future__ import annotations

import math
import os
import re
import subprocess
import time

from PyQt6.QtCore import QPoint, QPointF, QRect, QRectF, Qt, QTimer
from PyQt6.QtGui import (QColor, QFontMetrics, QLinearGradient, QPainter, QPainterPath,
                         QPen, QPixmap, QRegion)
from PyQt6.QtWidgets import QWidget

from ui import async_bg, theme as T
from ui.widgets import draw_icon, draw_text
from player.mpv import MpvPlayer, MpvError
from ui.pages.base import Page

OSD_HIDE_MS = 5000
# 源码透传（bitstream）交给功放解码的格式：mpv 的 --audio-spdif 白名单。
# 只列真正有消费级码流的：AC3 / EAC3(DD+) / DTS / DTS-HD / TrueHD。
# AAC、FLAC、Vorbis 这些不存在「原码送功放」这条路（功放不认），开了也照常解码。
SPDIF_FORMATS = "ac3,eac3,dts,dts-hd,truehd"


def pulse_default_sink():
    """当前 PulseAudio 默认输出的 sink 名；拿不到返回空串。"""
    try:
        out = subprocess.run(["pactl", "info"], capture_output=True, text=True, timeout=2)
    except Exception:
        return ""
    for line in (out.stdout or "").splitlines():
        line = line.strip()
        if line.startswith("Default Sink:"):
            return line.split(":", 1)[1].strip()
    return ""


def spdif_formats_in_sinks_text(sink, text):
    """从 `pactl list sinks` 的输出判断这个 sink 到底能不能送 IEC61937 原码。

    不能只看名字里有没有 hdmi —— 真正决定能不能直通的是**对端在 EDID/ELD 里
    声明了什么**。PulseAudio 把 sink 认得的编码写在 `Formats:` 段里：显示器
    只声明 LPCM 2ch 时那里只有 `pcm`，这时送原码的后果不是「声音差点」，而是
    mpv 的 pulse AO 直接起不来：真机 laomi + T270LG 屏实测日志
    `requested format: 192000 Hz, stereo channels, spdif-eac3` →
    `[ao/pulse] Stream failed` → `Failed to initialize audio driver 'pulse'`，
    之后 14 秒一条 sink-input 都没有，整片静音。
    """
    if not sink:
        return False
    blocks = [c for c in (str(text or "")).split("Sink #") if ("Name: " + sink) in c]
    if not blocks:
        return False
    low = "\n".join(blocks).lower()
    key = "formats:"
    if key in low:
        # Formats 段存在就以它为准：逐个编码行收集，遇到下一个不缩进行的字段停
        tail = low.split(key, 1)[1].splitlines()
        enc = []
        for line in tail:
            if line.strip() and not line.startswith((" ", "\t")):
                break
            enc.append(line.strip())
        joined = " ".join(enc)
        return "iec61937" in joined or "iec958" in joined
    # 老 PulseAudio 没有 Formats 段，只能按名字猜（hdmi 出去通常能直通）
    return "hdmi" in sink.lower()


def sink_supports_spdif(sink):
    """这个输出口能不能送 IEC61937（Dolby/DTS 原码）。"""
    if not sink:
        return False
    try:
        out = subprocess.run(["pactl", "list", "sinks"], capture_output=True, text=True, timeout=2)
    except Exception:
        return False
    return spdif_formats_in_sinks_text(sink, out.stdout)
# ---------------------------------------------------------------- 设计稿尺寸（1920x1080）
# 全部取自原版截图 1280x720 * 1.5 的测量值，实际绘制统一经 T.S() 缩放。
MARGIN = 80                   # 左右内容边距（原版 54@720）
TITLE_F = 60                  # 片名（原版约 39@720）
SUB_F = 27                    # 「第 N 集 · 集名」（原版约 18@720）
TIME_F = 24                   # 当前 / 总长（原版约 17@720）
BTN_F = 30                    # 底部按钮（原版 20@720）
BTN_PITCH = 244               # 按钮中心间距（原版 162.6@720）
BTN_X0 = 126                  # 第一个按钮中心 x（原版 84@720）
CAP_W = 195                   # 焦点胶囊宽（原版 130@720）
CAP_H = 63                    # 焦点胶囊高（原版 42@720）
BAR_H = 12                    # 进度条高度（原版 8@720）
THUMB_D = 24                  # 进度滑块直径（原版未聚焦 17@720、聚焦 26@720）
STRIP_H = 326                 # 普通态底部浮条高度
PANEL_STRIP_H = 540           # 面板态浮条高度（按钮行 + 面板）
PANEL_TOP_OFF = 420           # 面板顶 = 屏高 - 420（原版 y=440@720）
BTN_CY_OFF = 92               # 普通态按钮行中心距底（原版 658@720）
PANEL_BTN_CY_OFF = 492        # 面板态按钮行中心距底（原版 392@720）
TIME_CY_OFF = 163             # 时间行中心距底（原版 611@720）
BAR_CY_OFF = 208              # 进度条中心距底（原版 581@720）
TITLE_CY_OFF = 273            # 片名中心距底（原版 538@720）
SUB_CY_OFF = 340              # 剧集行中心距底（原版 493@720）
TAB_X = 80                    # 面板左 tab 列 x（原版 53@720）
TAB_W = 401                   # 左 tab 列宽（原版 267@720）
TAB_H = 81                    # tab 行高（原版 54@720）
TAB_GAP = 7
TAB_PAD = 16                  # 面板顶部内边距（原版 451@720 起）
ROW_H = 81                    # 右侧列表行高（原版 54@720）
ROW_GAP = 7
HEADER_H = 52                 # 右侧分组标题行高
Q_X = 519                     # 清晰度面板右列 x（原版 346@720）
Q_W = 700                     # 清晰度面板右列宽（原版 467@720）
S_X = 520                     # 设置/字幕面板右列 x（原版 347@720）
S_W = 1320                    # 设置/字幕面板右列宽（原版 880@720）
PANEL_LIST_W = 1158           # 音频/倍速面板：居中列表宽（原版 772@720）
ADV_X_OFF = 680               # 高级 tab：右侧选项列相对内容区 x 的偏移
EP_CARD_W = 304               # 选集卡片宽（原版 203@720）
EP_CARD_H = 170               # 选集缩略图高（16:9，原版 113@720）
EP_CARD_GAP = 40              # 卡片间距（原版 pitch 229、卡宽 203）
EP_X0 = 36                    # 选集卡片左边距（原版 24@720）
PAUSE_D = 180                 # 暂停圆盘直径（原版 120@720）



BTN_MOVIE = [("quality", "原画"), ("subtitle", "字幕"), ("audio", "音频"),
             ("speed", "倍速"), ("settings", "设置")]
BTN_EPISODE = [("episodes", "选集")] + BTN_MOVIE
SPEED_OPTIONS = [(0.5, "0.5x"), (0.75, "0.75x"), (1.0, "1.0x"),
                 (1.25, "1.25x"), (1.5, "1.5x"), (2.0, "2.0x")]
ASPECT_OPTIONS = [("default", "默认"), ("4:3", "4:3"), ("16:9", "16:9"), ("21:9", "21:9")]
ASPECT_RATIOS = {"default": -1.0, "4:3": 4.0 / 3.0, "16:9": 16.0 / 9.0, "21:9": 21.0 / 9.0}
QUALITY_TABS = [("normal", "常规", "monitor"), ("advanced", "高级", "gear")]
SUBTITLE_TABS = [("select", "选择字幕", "list"), ("adjust", "调整字幕", "gear")]
SETTINGS_TABS = [("play", "连播/片头片尾", "play"), ("aspect", "画面比例", "monitor"),
                 ("info", "播放信息", "list"), ("decode", "解码方式", "film"),
                 ("advanced", "高级", "gear")]
ADV_TABS = [("image", "图像显示", "film"), ("channel", "声道", "list"),
            ("passthru", "音频直通", "monitor")]
PANEL_TITLES = {"speed": "倍速", "subtitle": "字幕", "audio": "音频", "episodes": "选集"}

# ISO 639-1/2 -> 中文名（只收录常见语言，其它直接显示原始代码）
LANG_NAMES = {
    "zh": "中文", "chi": "中文", "zho": "中文", "cmn": "中文", "zh-cn": "中文", "zh-tw": "中文",
    "en": "英语", "eng": "英语",
    "ja": "日语", "jpn": "日语",
    "ko": "韩语", "kor": "韩语",
    "es": "西班牙语", "spa": "西班牙语",
    "fr": "法语", "fra": "法语", "fre": "法语",
    "de": "德语", "deu": "德语", "ger": "德语",
    "ru": "俄语", "rus": "俄语",
    "it": "意大利语", "ita": "意大利语",
    "pt": "葡萄牙语", "por": "葡萄牙语",
    "th": "泰语", "tha": "泰语",
    "hi": "印地语", "hin": "印地语",
    "ar": "阿拉伯语", "ara": "阿拉伯语",
    "und": "未知", "": "",
}
RES_LABELS = {"4k": "4K", "2160": "4K", "1080": "1080P", "720": "720P",
              "540": "540P", "480": "480P", "360": "360P", "240": "240P"}


# ---------------------------------------------------------------- 小工具
def fmt_time(sec: float) -> str:
    sec = max(0, int(sec or 0))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h:
        return "%02d:%02d:%02d" % (h, m, s)
    return "%02d:%02d" % (m, s)


def fmt_time_meta(sec: float) -> str:
    """剧集卡片用的时长文案：46 分钟 19 秒。"""
    sec = max(0, int(sec or 0))
    m, s = divmod(sec, 60)
    if m:
        return "%d 分钟 %d 秒" % (m, s)
    return "%d 秒" % s


def lang_name(code) -> str:
    c = str(code or "").strip().lower()
    if c in LANG_NAMES:
        return LANG_NAMES[c]
    head = c.split("-")[0]
    return LANG_NAMES.get(head, c.upper() if c else "")


def _res_num(res) -> int:
    s = str(res or "").strip().lower()
    if "x" in s:
        s = s.split("x")[-1]
    if s in ("4k", "uhd"):
        return 2160
    digits = "".join(ch for ch in s if ch.isdigit())
    try:
        return int(digits) if digits else 0
    except ValueError:
        return 0


def res_label(res) -> str:
    r = str(res or "").strip().lower()
    if r in RES_LABELS:
        return RES_LABELS[r]
    n = _res_num(res)
    if n and str(n) in RES_LABELS:
        return RES_LABELS[str(n)]
    return r.upper() if r else "自动"


def fmt_bitrate(bps) -> str:
    try:
        bps = int(bps or 0)
    except (TypeError, ValueError):
        bps = 0
    if bps >= 1000000:
        return "%.1fMbps" % (bps / 1000000.0)
    if bps > 0:
        return "%dkbps" % max(1, int(bps / 1000))
    return "未知码率"


def channels_label(stream: dict) -> str:
    layout = str(stream.get("channel_layout") or "")
    if layout:
        return layout.split("(")[0].strip()
    try:
        n = int(stream.get("channels") or 0)
    except (TypeError, ValueError):
        n = 0
    return {1: "1.0", 2: "2.0", 6: "5.1", 8: "7.1"}.get(n, ("%dch" % n) if n else "")


def audio_label(stream: dict) -> str:
    lang = lang_name(stream.get("language"))
    codec = str(stream.get("codec_name") or "").upper()
    ch = channels_label(stream)
    parts = [p for p in (lang, codec, ch) if p]
    if not parts:
        parts = ["音轨 %d" % (int(stream.get("index") or 0) + 1)]
    return " · ".join(parts)


def subtitle_label(stream: dict) -> str:
    lang = lang_name(stream.get("language"))
    fmt = str(stream.get("codec_name") or stream.get("format") or "").upper()
    flags = []
    if int(stream.get("is_external") or 0) == 1:
        flags.append("外挂")
    if int(stream.get("forced") or 0) == 1:
        flags.append("强制")
    parts = [p for p in (lang, fmt) if p]
    if not parts:
        parts = ["字幕 %d" % (int(stream.get("index") or 0) + 1)]
    label = " · ".join(parts)
    if flags:
        label += "（%s）" % "/".join(flags)
    return label


def draw_paragraph(p: QPainter, rect: QRect, text: str, font, color: QColor,
                   align=Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop):
    """多行自动换行段落（面板说明文字用）。"""
    if not text:
        return
    p.save()
    p.setFont(font)
    p.setPen(color)
    p.drawText(rect, int(align | Qt.TextFlag.TextWordWrap), text)
    p.restore()


def draw_ui_icon(p: QPainter, kind: str, rect: QRect, color: QColor, thick: float = 2.0):
    """页面内需要的少量图标（widgets.draw_icon 只覆盖 play/back/menu，这里补齐 tab 图标）。"""
    try:
        if kind in ("play", "pause", "back", "menu", "search", "person", "refresh"):
            draw_icon(p, kind, rect, color, thick)
            return
        r = QRectF(rect)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pen = QPen(color)
        pen.setWidthF(thick)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        if kind == "monitor":
            p.drawRoundedRect(QRectF(r.left() + r.width() * 0.06, r.top() + r.height() * 0.17,
                                     r.width() * 0.88, r.height() * 0.55),
                              r.width() * 0.1, r.width() * 0.1)
            p.drawLine(QPointF(r.center().x(), r.top() + r.height() * 0.72),
                       QPointF(r.center().x(), r.bottom() - r.height() * 0.14))
            p.drawLine(QPointF(r.left() + r.width() * 0.3, r.bottom() - r.height() * 0.14),
                       QPointF(r.right() - r.width() * 0.3, r.bottom() - r.height() * 0.14))
        elif kind == "list":
            for i in range(3):
                y = r.top() + r.height() * (0.26 + 0.24 * i)
                p.drawLine(QPointF(r.left() + r.width() * 0.34, y),
                           QPointF(r.right() - r.width() * 0.06, y))
                p.setBrush(color)
                p.drawEllipse(QRectF(r.left() + r.width() * 0.1, y - r.width() * 0.045,
                                     r.width() * 0.09, r.width() * 0.09))
                p.setBrush(Qt.BrushStyle.NoBrush)
        elif kind == "film":
            body = QRectF(r.left() + r.width() * 0.05, r.top() + r.height() * 0.2,
                          r.width() * 0.9, r.height() * 0.6)
            p.drawRoundedRect(body, r.width() * 0.1, r.width() * 0.1)
            p.setBrush(color)
            p.setPen(Qt.PenStyle.NoPen)
            for i in range(3):
                x = body.left() + body.width() * (0.2 + 0.3 * i)
                d = body.width() * 0.1
                p.drawEllipse(QRectF(x - d / 2, body.top() + body.height() * 0.12, d, d))
                p.drawEllipse(QRectF(x - d / 2, body.bottom() - body.height() * 0.12 - d, d, d))
        elif kind == "gear":
            d = r.width() * 0.6
            p.drawEllipse(QRectF(r.center().x() - d / 2, r.center().y() - d / 2, d, d))
            for i in range(8):
                ang = i * math.pi / 4.0
                x1 = r.center().x() + math.cos(ang) * r.width() * 0.3
                y1 = r.center().y() + math.sin(ang) * r.width() * 0.3
                x2 = r.center().x() + math.cos(ang) * r.width() * 0.39
                y2 = r.center().y() + math.sin(ang) * r.width() * 0.39
                p.drawLine(QPointF(x1, y1), QPointF(x2, y2))
            d2 = r.width() * 0.2
            p.drawEllipse(QRectF(r.center().x() - d2 / 2, r.center().y() - d2 / 2, d2, d2))
        elif kind == "volume":
            p.setBrush(color)
            p.setPen(Qt.PenStyle.NoPen)
            path = p
            pts = [QPointF(r.left() + r.width() * 0.12, r.center().y() - r.height() * 0.13),
                   QPointF(r.left() + r.width() * 0.3, r.center().y() - r.height() * 0.13),
                   QPointF(r.left() + r.width() * 0.5, r.center().y() - r.height() * 0.32),
                   QPointF(r.left() + r.width() * 0.5, r.center().y() + r.height() * 0.32),
                   QPointF(r.left() + r.width() * 0.3, r.center().y() + r.height() * 0.13),
                   QPointF(r.left() + r.width() * 0.12, r.center().y() + r.height() * 0.13)]
            p.drawPolygon(*pts)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(pen)
            p.drawArc(QRectF(r.left() + r.width() * 0.4, r.center().y() - r.height() * 0.22,
                             r.width() * 0.5, r.height() * 0.44), -50 * 16, 100 * 16)
        p.restore()
    except Exception:
        pass


# ---------------------------------------------------------------- 子窗口
class VideoWidget(QWidget):
    """承载 mpv 的原生窗口。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_NativeWindow, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(True)
        self.setStyleSheet("background: #000000;")
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)


def _init_player_overlay_window(widget):
    """把播放器浮层设为独立顶层 override-redirect 窗口。

    不能作为 PlayerPage 的 X 原生子窗口：mpv 以 --wid 嵌入后会在 VideoWidget
    里创建 GL 子窗口，cage/Xwayland 下 mpv 提交视频帧会覆盖同一顶层窗口缓冲里
    的兄弟子窗口（真机实测 2.7.299：播放中 OSD 约 1/3 采样画面里整条消失，暂停
    则稳定；--vo=x11 不建 GL 子窗口时也稳定）。独立顶层窗口是单独的 Wayland
    surface，压在播放器窗口上方，视频帧更新不会再擦掉浮层。

    X11BypassWindowManagerHint（override-redirect）绕开 cage 的 WM 分层，
    WindowDoesNotAcceptFocus + WA_ShowWithoutActivating 保证弹出时不抢走
    播放器主窗口的键盘焦点（遥控器按键仍由主窗口接收）。
    """
    widget.setWindowFlags(Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                          | Qt.WindowType.WindowStaysOnTopHint
                          | Qt.WindowType.X11BypassWindowManagerHint
                          | Qt.WindowType.WindowDoesNotAcceptFocus)
    widget.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
    widget.setAttribute(Qt.WidgetAttribute.WA_NativeWindow, True)


class ToastBox(QWidget):
    """屏幕中部的提示条（独立顶层浮窗，OSD 隐藏时提示也能看见）。

    整窗不透明并用圆角 mask 裁边：cage/Xwayland 没有合成器，半透明/未初始化
    的圆角像素会透出下层视频，播放中看起来像提示在闪。
    """

    def __init__(self, page):
        super().__init__(None)
        self.page = page
        _init_player_overlay_window(self)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setAutoFillBackground(False)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.hide()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        try:
            path = QPainterPath()
            path.addRoundedRect(QRectF(0, 0, max(1, self.width()), max(1, self.height())),
                                T.S(8), T.S(8))
            self.setMask(QRegion(path.toFillPolygon().toPolygon()))
        except Exception:
            pass

    def paintEvent(self, ev):
        try:
            p = QPainter(self)
            p.fillRect(self.rect(), QColor(78, 84, 92))
            draw_text(p, self.rect(), self.page.toast_text, T.F_normal(26), T.TEXT,
                      Qt.AlignmentFlag.AlignCenter)
            p.end()
        except Exception:
            pass


class PauseOverlay(QWidget):
    """暂停态：画面中央圆形深色底 + 白色播放三角（圆形用窗口 mask 裁出，盒子无合成器也能显示）。"""

    def __init__(self, page):
        super().__init__(None)
        self.page = page
        _init_player_overlay_window(self)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.hide()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        try:
            self.setMask(QRegion(0, 0, max(1, self.width()), max(1, self.height()),
                                 QRegion.RegionType.Ellipse))
        except Exception:
            pass

    def pointer_click(self, pos) -> bool:
        self.page._toggle_pause()
        self.page.show_osd(True)
        return True

    def paintEvent(self, ev):
        try:
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            w, h = self.width(), self.height()
            # 原版是 ~60% 黑半透明圆盘；无合成器 → 用近黑不透明圆盘近似（圆外被 mask 裁掉，视频可见）
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(18, 20, 24))
            p.drawEllipse(QRectF(0, 0, w, h))
            tw = int(w * 0.44)
            tri = QRect(int(w / 2 - tw / 2 + w * 0.04), int(h / 2 - tw / 2), tw, tw)
            draw_icon(p, "play", tri, QColor(238, 240, 243), T.raw(2.4))
            p.end()
        except Exception:
            pass


class InfoOverlay(QWidget):
    """「播放信息」浮层（设置 → 播放信息 → 开启时显示在右上角）。"""

    def __init__(self, page):
        super().__init__(None)
        self.page = page
        _init_player_overlay_window(self)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.hide()

    def paintEvent(self, ev):
        try:
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            w, h = self.width(), self.height()
            p.setBrush(QColor(16, 18, 22))
            p.setPen(QPen(QColor(255, 255, 255, 34), T.raw(1.2)))
            p.drawRoundedRect(QRectF(0.5, 0.5, w - 1, h - 1), T.S(10), T.S(10))
            lines = self.page.info_lines()
            y = T.S(18)
            lh = T.S(40)
            for key, val in lines:
                draw_text(p, QRect(T.S(24), y, T.S(170), lh), key, T.F_normal(23), T.TEXT_DIM)
                draw_text(p, QRect(T.S(198), y, w - T.S(222), lh), val, T.F_normal(23), T.TEXT)
                y += lh
            p.end()
        except Exception:
            pass


class OSDStrip(QWidget):
    """底部不透明 OSD 浮条（普通态：片名/进度/时间/按钮；面板态：按钮行 + 面板）。

    独立顶层浮窗（见 _init_player_overlay_window）并声明 WA_OpaquePaintEvent：
    cage/Xwayland 没有合成器，浮窗必须整窗不透明、用 mask/自绘裁边；
    _page_top 是浮条顶边在播放器页面坐标系里的 y（面板态比普通态更高），
    绘制时把页面坐标平移到浮窗本地坐标，不能依赖顶层窗口的 self.y()。
    """

    def __init__(self, page):
        super().__init__(None)
        self.page = page
        self._page_top = 0
        _init_player_overlay_window(self)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setAutoFillBackground(False)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def pointer_click(self, pos) -> bool:
        from PyQt6.QtCore import QPoint
        return self.page.pointer_click(QPoint(pos.x(), pos.y() + int(self._page_top)))

    def paintEvent(self, ev):
        try:
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            top = int(self._page_top)
            p.translate(0, -top)      # 统一用页面绝对坐标绘制
            self.page.paint_osd(p, self.width(), self.page.height(), top)
            p.end()
        except Exception:
            pass


class PlayerPage(Page):
    def __init__(self, app_ctx, parent=None):
        super().__init__(app_ctx, parent)
        self.item = None
        self.session = None
        self.mpv = None
        self.episodes = []
        self.episode_index = -1
        self.duration = 0.0
        self.position = 0.0
        self.title = ""
        self.episode_title = ""
        self.loading = False
        self.failed = False
        self.error_text = ""
        self.paused = False
        self.play_url = ""
        self.media_guid = ""
        self.streams = {}
        self.direct = False              # True=Range 直连原画；False=HLS 转码
        self._force_transcode = False    # 直连失败/选转码档位后强制走转码
        self.quality_list = []
        self.speed = 1.0
        # 用户选择（跨集尽量保留清晰度档位；音轨/字幕 guid 每集不同，换片时重置）
        self.sel_quality_index = None    # None = 原画（直连优先）；int = play/quality 档位
        self.sel_audio = ""
        self.sel_subtitle = ""           # "" = 关闭字幕
        # OSD 状态
        self.toast_text = ""
        self.osd_visible = False
        self.osd_index = 0
        self.panel = None                # None|quality|subtitle|audio|speed|settings|episodes
        self.zone = "seek"               # seek（进度条）|buttons（底部 tab 行）|tabs|content
        self.last_tab = 0                # 上次停留的底部 tab（原版「记住上次停留的 tab」）
        self.tab_index = 0
        self.content_index = 0
        self.content_scroll = 0
        self.adv_tab = 0                 # 设置→高级：左侧子栏
        self.adv_zone = "rail"           # 高级：rail|opts
        self.adv_index = [0, 0, 0]
        self.ep_focus = 0                # 选集面板焦点
        self.ep_scroll = 0
        # 播放设置（来自 config，可持久化）
        self.auto_next = self._cfg_bool("auto_next", True)
        self.show_info = self._cfg_bool("show_play_info", False)
        self.decode_mode = str(self.ctx.config.get("decode_mode", "auto") or "auto")
        self.hwdec = self.decode_mode != "sw"
        # hwdec 是「请求」，hw_decoder 是 mpv 运行时回的真实值（''=还没探测到）。
        # 两者必须分开存：驱动不匹配时 mpv 会静默软解，只看请求值就是在自欺。
        self.hw_decoder = ""
        self._hw_probed = False
        self._intel_tried = False
        self.aspect = str(self.ctx.config.get("aspect", "default") or "default")
        self.audio_channels = str(self.ctx.config.get("audio_channels", "auto") or "auto")
        self.audio_spdif = self._cfg_bool("audio_spdif", False)
        self.image_mode = str(self.ctx.config.get("image_mode", "auto") or "auto")
        # 运行态
        self._resume_pos = None
        self._switching = False
        self._was_paused = False
        self._switch_label = ""
        self._retried = False
        self._idle_since = 0.0
        self._recoveries = 0
        self._started_playing = False
        self._recover_denied = False
        self._prep_retries = 0
        self._exit_armed = False
        self._auth_refreshing = False
        self._auth_retry_count = 0
        # 定时器
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self._clear_toast)
        self._exit_timer = QTimer(self)
        self._exit_timer.setSingleShot(True)
        self._exit_timer.timeout.connect(self._disarm_exit)
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.setInterval(OSD_HIDE_MS)
        self._hide_timer.timeout.connect(self._auto_hide_osd)
        self._progress_timer = QTimer(self)
        self._progress_timer.setInterval(500)
        self._progress_timer.timeout.connect(self._tick)
        self._report_timer = QTimer(self)
        self._report_timer.setInterval(15000)
        self._report_timer.timeout.connect(self._report_progress)
        # 子窗口
        self.video = VideoWidget(self)
        self.toast_box = ToastBox(self)
        self.pause_box = PauseOverlay(self)
        self.info_box = InfoOverlay(self)
        self.osd = OSDStrip(self)
        self.osd.hide()
        self._refresh_buttons()

    # ---------------- 小工具 ----------------
    def _cfg_bool(self, key, default):
        try:
            v = self.ctx.config.get(key, 1 if default else 0)
            if isinstance(v, str):
                return v.strip().lower() not in ("0", "false", "no", "off", "")
            return bool(v)
        except Exception:
            return default

    def _cfg_set(self, key, value):
        try:
            self.ctx.config.set(key, value)
        except Exception:
            pass

    # ---------------- 生命周期 ----------------
    def activate(self, payload=None):
        if payload is not None:
            self.open(payload)

    def open(self, item):
        if item is None:
            return
        same = self.item is not None and getattr(self.item, "guid", "") == getattr(item, "guid", "")
        if same and self.loading:
            return
        self.cleanup()
        self.item = item
        self.error_text = ""
        self.failed = False
        self.paused = False
        self.session = None
        self.streams = {}
        self.quality_list = []
        self.direct = False
        self._force_transcode = False
        if not same:
            # 音轨/字幕 guid 属于具体媒体文件，换片（含切集）必须重置
            self.sel_audio = ""
            self.sel_subtitle = ""
            self.episode_index = -1
        self.title = getattr(item, "tv_title", "") or getattr(item, "title", "")
        self.episode_title = getattr(item, "title", "") if getattr(item, "type", "") == "Episode" else ""
        self.duration = float(getattr(item, "duration", 0) or 0)
        self.position = float(getattr(item, "ts", 0) or 0)
        self._started_playing = False
        self._recover_denied = False
        self._recoveries = 0
        self._prep_retries = 0
        self._auth_refreshing = False
        self._auth_retry_count = 0
        self._idle_since = 0.0
        self._retried = False
        self._switching = False
        self.update()
        self._load_episodes()
        self._start_play(resume=None)
        self.panel = None
        self.zone = "seek"
        self.last_tab = 0
        self.osd_index = 0
        self.show_osd(True)

    def deactivate(self):
        self._report_progress()
        self.cleanup()

    def cleanup(self):
        self._progress_timer.stop()
        self._report_timer.stop()
        self._hide_timer.stop()
        if self.mpv is not None:
            try:
                self.mpv.stop()
            except Exception:
                pass
            self.mpv = None
        self.osd_visible = False
        self.panel = None
        self.zone = "buttons"
        try:
            self.osd.hide()
            self.pause_box.hide()
            self.info_box.hide()
            self.toast_box.hide()
        except Exception:
            pass

    # ---------------- 播放（provider 负责取流） ----------------
    def _start_play(self, resume=None):
        """整片（重新）起播。resume=None 表示按服务端记录的进度续播。"""
        if not self.item:
            return
        self._resume_pos = resume
        self.loading = True
        self.failed = False
        self.error_text = ""
        self._refresh_buttons()
        self.update()
        guid = self.item.guid
        qi = self.sel_quality_index
        ag = self.sel_audio or None
        sg = self.sel_subtitle
        async_bg.run_bg(lambda: self._fetch_session(guid, qi, ag, sg),
                        self._on_play_ok, self._on_play_err)

    def _pref_height(self):
        """面板「清晰度偏好」：auto=原画直连，1080/720/480=按高度转码。"""
        try:
            pref = str(self.ctx.config.get("quality", "auto") or "auto").strip().lower()
        except Exception:
            return None
        return {"1080": 1080, "720": 720, "480": 480}.get(pref)

    def _fetch_session(self, guid, qi, ag, sg):
        """取播放流：**直连（Range 原画）优先**，失败或用户选了转码档位时回退 play/play。"""
        want_h = self._pref_height() if (qi is None and not self._force_transcode) else None
        if not self._force_transcode and self.sel_quality_index is None and want_h is None:
            try:
                sess = self.ctx.provider.prepare_direct(guid)
                if sess is not None and getattr(sess, "url", ""):
                    return sess
            except Exception:
                pass
            self._force_transcode = True
        if want_h:
            # 选了具体档位就别再指望直连，直接走转码
            self._force_transcode = True
        return self.ctx.provider.prepare_play(guid, quality_index=qi,
                                             prefer_height=want_h,
                                             audio_guid=ag, subtitle_guid=sg)

    def _on_play_ok(self, session):
        try:
            self.loading = False
            self._retried = False
            self._recoveries = 0
            self._auth_retry_count = 0
            self._auth_refreshing = False
            if not session or not session.url:
                self._on_play_err("播放地址为空")
                return
            self.session = session
            self.streams = getattr(session, "streams", None) or {}
            self.play_url = session.url
            self.media_guid = session.media_guid
            self.direct = bool(getattr(session, "direct", False))
            if self.direct:
                if not self.sel_audio:
                    self.sel_audio = self._default_audio_guid()
                if self.sel_subtitle and not self._subtitle_guid_ok(self.sel_subtitle):
                    self.sel_subtitle = ""
            else:
                self.sel_audio = session.audio_guid or self.sel_audio
            self.failed = False
            self.error_text = ""
            if not self.duration:
                try:
                    self.duration = float((session.info_item or {}).get("duration") or 0)
                except (TypeError, ValueError):
                    pass
            pos = self._resume_pos
            self._resume_pos = None
            if pos is None:
                pos = float(getattr(session, "start_ts", 0) or 0)
            self.position = max(0.0, float(pos or 0))
            self.start_mpv()
        except Exception as e:  # 槽函数异常会 kill 进程，必须兜住
            self._fail("播放初始化失败：%s" % e)

    def _on_play_err(self, err):
        msg = str(err) or "未知错误"
        low = msg.lower()
        if "1001" in msg or "system busy" in low:
            msg = "服务器转码通道忙（或流信息不完整），请按「重试」"
            self._recover_denied = True
        elif "timed out" in low or "timeout" in low:
            msg = "服务器转码超时，请按「重试」"
        elif "not found" in low:
            msg = "服务器没有找到播放地址（片源可能不可播）"
        self._fail("无法播放：%s" % msg)

    def _fail(self, msg):
        try:
            print("[play] 失败：%s" % msg, flush=True)
        except Exception:
            pass
        self.loading = False
        self.failed = True
        self._switching = False
        self.error_text = msg
        self.osd_index = 0
        self.panel = None
        self.zone = "buttons"
        self._refresh_buttons()
        self.update()
        self.show_osd(True)

    def start_mpv(self):
        if os.environ.get("QT_QPA_PLATFORM") in ("offscreen", "minimal") or not os.environ.get("DISPLAY"):
            self.error_text = "无 DISPLAY，跳过 mpv（离屏渲染模式）"
            self.update()
            return
        if not self.play_url:
            self._fail("没有播放地址")
            return
        try:
            if self.mpv is not None:
                try:
                    self.mpv.stop()
                except Exception:
                    pass
                self.mpv = None
            hw = self._hw_enabled()
            self.hwdec = hw
            # 每次起新 mpv 都要重新探测：上一次的 hwdec-current 属于旧进程。
            self.hw_decoder = ""
            self._hw_probed = False
            self._intel_tried = False
            # 音频直通必须在这里落到命令行上。以前只在「播放设置 → 音频直通」
            # 里 set_prop：换个片、重开应用就丢，面板里开的「源码透传」看着
            # 设了却没效果（2026-12-11 用户报的就是这个）。顺便重读一次配置，
            # 面板改完不用退出应用，下一次起播就按新值走。
            try:
                self.ctx.config.load()
            except Exception:
                pass
            self.audio_spdif = self._cfg_bool("audio_spdif", False)
            extra = []
            if self.audio_spdif:
                sink = pulse_default_sink()
                if sink_supports_spdif(sink):
                    extra = ["--audio-spdif=" + SPDIF_FORMATS]
                else:
                    # 输出口送不了 IEC61937（显示器/功放没声明 AC3/DTS 解码能力，
                    # 或干脆是 3.5mm 模拟口）：真送原码只会静音。按 PCM 走，并说
                    # 清楚原因，别让用户对着一片安静的画面猜。
                    self.audio_spdif = False
                    self.toast("当前输出不支持源码直通（显示器/功放没声明 AC3/DTS），已按 PCM 输出", 3200)
            # 起播进度必须交给 mpv 启动参数：刚连上 IPC 时 mpv 还没加载
            # 文件，这时再发 seek 会被 mpv 以 "error running command" 拒绝，
            # 于是「继续播放」每次都从 0 开始。--start= 在加载前就生效。
            start = self.position if self.position > 1.0 else None
            # mpv 固定在底层 video 宿主的子窗口里；加载/OSD/暂停/提示浮层
            # 只在从隐藏变显示时 raise 一次，避免视频帧更新把浮层盖住或
            # 反复重排兄弟叠层导致闪烁（与直播的 video_host 分层保持一致）。
            self.video.show()
            self.video.lower()
            headers = None
            try:
                if hasattr(self.ctx, "stream_headers"):
                    headers = self.ctx.stream_headers()
            except Exception:
                headers = None
            self.mpv = MpvPlayer(int(self.video.winId()), self.play_url,
                                 self.ctx.api.token, hwdec="vaapi" if hw else "no",
                                 extra_args=extra or None, start=start,
                                 headers=headers)
            self.mpv.start()
            try:
                self.mpv.set_speed(self.speed)
            except MpvError:
                pass
            self._apply_aspect()
            self._apply_image_mode()
            self._started_playing = False
            self._progress_timer.start()
            self._report_timer.start()
            self.failed = False
            self.error_text = ""
            self.show_osd(True)
            if self.direct:
                QTimer.singleShot(1800, self._apply_direct_tracks)
        except (MpvError, OSError) as e:
            if self.direct:
                self.direct = False
                self._force_transcode = True
                self.toast("直连播放失败，改用服务器转码…", 2600)
                self._start_play(resume=max(0.0, self.position))
                return
            self._fail("mpv 启动失败：%s" % e)

    def _restart_mpv(self):
        """不重新取流，仅重启 mpv 进程（切换解码方式/画面比例等需要重开的场景）。"""
        if self.mpv is None:
            return
        try:
            self.mpv.stop()
        except Exception:
            pass
        self.mpv = None
        self.start_mpv()

    def _set_mpv_prop(self, name, value):
        if self.mpv is None:
            return
        try:
            self.mpv.set_prop(name, value)
        except Exception:
            pass

    def _default_audio_guid(self):
        auds = (self.streams or {}).get("audio_streams") or []
        for a in auds:
            if int(a.get("is_default") or 0) == 1 and a.get("guid"):
                return a["guid"]
        return (auds[0].get("guid") if auds else "") or ""

    def _subtitle_guid_ok(self, guid):
        if not guid:
            return True
        for s in ((self.streams or {}).get("subtitle_streams") or []):
            if s.get("guid") == guid:
                return True
        return False

    def _apply_direct_tracks(self, audio=True, subtitle=True):
        """直连模式：用 mpv 的 aid/sid 切轨（不重新取流，秒切）。"""
        if self.mpv is None or not self.direct:
            return
        try:
            if audio:
                auds = (self.streams or {}).get("audio_streams") or []
                idx = 0
                for i, a in enumerate(auds):
                    if a.get("guid") == self.sel_audio:
                        idx = i
                        break
                self.mpv.set_audio_track(idx)
            if subtitle:
                subs = (self.streams or {}).get("subtitle_streams") or []
                idx = -1
                for i, s in enumerate(subs):
                    if s.get("guid") == self.sel_subtitle:
                        idx = i
                        break
                self.mpv.set_subtitle_track(idx)
        except Exception:
            pass

    def _recover_play(self):
        """转码会话过期/被踢：释放旧 mpv，重新取流并从当前位置续播（最多 2 次）。"""
        self._progress_timer.stop()
        resume = max(0.0, self.position)
        self.toast("重新连接播放…", 3000)
        if self.mpv is not None:
            try:
                self.mpv.stop()
            except Exception:
                pass
            self.mpv = None
        self._start_play(resume=resume)

    # ---------------- 切换清晰度/音轨/字幕 ----------------
    def _switch(self, label):
        """用当前选择重新 play/play 取新流，seek 回原进度续播。"""
        if not self.item:
            return
        if self.mpv is None or self.failed or not self.session:
            self._start_play(resume=max(0.0, self.position))
            return
        resume = max(0.0, self.position)
        self._switching = True
        self._switch_label = label
        self._was_paused = self.paused
        self._hide_timer.stop()
        self.toast("正在切换%s…" % label, 9000)
        try:
            self.mpv.pause()
        except Exception:
            pass
        guid = self.item.guid
        qi = self.sel_quality_index
        ag = self.sel_audio or None
        sg = self.sel_subtitle
        async_bg.run_bg(
            lambda: self.ctx.provider.prepare_play(guid, quality_index=qi,
                                                   audio_guid=ag, subtitle_guid=sg),
            lambda s: self._on_switch_ok(s, resume, label), self._on_switch_err)

    def _on_switch_ok(self, session, resume, label):
        try:
            if not session or not session.url:
                raise RuntimeError("播放地址为空")
            self.session = session
            self.streams = getattr(session, "streams", None) or {}
            self.play_url = session.url
            self.media_guid = session.media_guid
            self.direct = False
            self.sel_audio = session.audio_guid or ""
            self.position = resume
            self.loading = False
            self.failed = False
            self.error_text = ""
            ok = False
            if self.mpv is not None:
                try:
                    ok = bool(self.mpv.loadfile(session.url, start=resume))
                except Exception:
                    ok = False
            if ok:
                try:
                    if resume > 1:
                        self.mpv.seek_absolute(resume)
                    if not self._was_paused:
                        self.mpv.play()
                    self.mpv.set_speed(self.speed)
                except Exception:
                    pass
                self._progress_timer.start()
                self._report_timer.start()
            else:
                self.start_mpv()
            self._switching = False
            self._started_playing = True
            self.toast("%s已切换" % label, 1600)
            self.show_osd(True)
        except Exception as e:
            self._switching = False
            self.toast("%s切换失败：%s" % (label, e), 2400)
            try:
                if self.mpv is not None and not self._was_paused:
                    self.mpv.play()
            except Exception:
                pass
            if self.osd_visible:
                self.osd.update()

    def _on_switch_err(self, err):
        self._switching = False
        msg = str(err) or "未知错误"
        if "1001" in msg or "system busy" in msg.lower():
            msg = "服务器转码通道忙"
        self.toast("%s切换失败：%s" % (self._switch_label or "播放", msg), 2600)
        try:
            if self.mpv is not None and not self._was_paused:
                self.mpv.play()
        except Exception:
            pass
        if self.osd_visible:
            self.osd.update()

    # ---------------- 选集 ----------------
    def _load_episodes(self):
        item = self.item
        if getattr(item, "type", "") != "Episode":
            self.episodes = []
            return
        parent = getattr(item, "parent_guid", "")
        if not parent:
            self.episodes = []
            return
        async_bg.run_bg(lambda: self.ctx.provider.episodes(parent), self._on_episodes)

    def _on_episodes(self, eps):
        try:
            self.episodes = eps or []
            self.episode_index = -1
            for i, e in enumerate(self.episodes):
                if e.guid == getattr(self.item, "guid", ""):
                    self.episode_index = i
                    break
            if self.panel == "episodes":
                self.osd.update()
        except Exception:
            pass

    def next_episode(self):
        if self.episodes and 0 <= self.episode_index < len(self.episodes) - 1:
            return self.episodes[self.episode_index + 1]
        return None

    def prev_episode(self):
        if self.episodes and self.episode_index > 0:
            return self.episodes[self.episode_index - 1]
        return None

    # ---------------- 定时 ----------------
    @staticmethod
    def _is_auth_error_text(text) -> bool:
        t = str(text or "").lower()
        return "401" in t or "unauthorized" in t

    def _check_mpv_auth_error(self) -> bool:
        """MPV 起播/播放途中遇到 401：触发重登并热更新请求头。"""
        if self.mpv is None or self._auth_refreshing:
            return False
        events = []
        try:
            events = self.mpv.drain_events() or []
        except Exception:
            events = []
        auth = False
        for ev in events:
            if not isinstance(ev, dict):
                continue
            if ev.get("event") != "end-file" or ev.get("reason") != "error":
                continue
            err = str(ev.get("error") or ev.get("file_error") or "")
            if self._is_auth_error_text(err):
                auth = True
                break
            if not err:
                try:
                    if self._is_auth_error_text(self.mpv.log_tail()):
                        auth = True
                        break
                except Exception:
                    pass
        if not auth:
            try:
                if self._is_auth_error_text(self.mpv.read_new_log()):
                    auth = True
            except Exception:
                pass
        if auth:
            self._trigger_stream_auth_refresh()
            return True
        return False

    def _trigger_stream_auth_refresh(self):
        if self._auth_refreshing:
            return
        if self._auth_retry_count >= 2:
            self._fail("播放授权已过期，自动重新登录失败，请按重试")
            return
        if not hasattr(self.ctx, "refresh_stream_auth"):
            return
        self._auth_refreshing = True
        self._idle_since = 0.0
        resume = max(0.0, self.position)
        self.toast("播放授权已过期，正在重新登录…", 2400)
        async_bg.run_bg(self.ctx.refresh_stream_auth,
                        lambda h: self._on_stream_auth_ok(h, resume),
                        self._on_stream_auth_err)

    def _on_stream_auth_ok(self, headers, resume=0.0):
        try:
            self._auth_refreshing = False
            self._auth_retry_count += 1
            mpv = self.mpv
            if mpv is None:
                return
            ok = False
            try:
                ok = bool(mpv.set_headers(headers))
            except Exception:
                ok = False
            if ok:
                try:
                    ok = bool(mpv.loadfile(
                        self.play_url,
                        start=resume if float(resume or 0) > 1.0 else None))
                except Exception:
                    ok = False
            self._idle_since = 0.0
            if ok:
                self.toast("播放授权已刷新，继续播放", 1800)
            else:
                # IPC 热更新或换源失败：退回重启 mpv（新进程用新 headers）
                self.start_mpv()
        except Exception as e:  # noqa: BLE001
            self._auth_refreshing = False
            self._fail("播放授权刷新失败：%s" % e)

    def _on_stream_auth_err(self, err):
        self._auth_refreshing = False
        self._fail("播放授权已过期，重新登录失败：%s" % err)

    def _tick(self):
        if self.mpv is None or self._switching:
            return
        if self._check_mpv_auth_error():
            return
        now = time.time()
        prev_pos = self.position
        prev_dur = self.duration
        try:
            idle = self.mpv.idle_active()
            if idle and not self.loading and not self._started_playing and not self._switching:
                # 在线聚合线路经常先回一段 1 秒的「占位片」：mpv 立刻播完回到 idle，
                # 进度永远不超过 1 秒，_started_playing 一直是 False，下面那条
                # “播过 1 秒才允许自动重连”的保护会把画面晾死在「正在准备播放」。
                # 这里单独兜住：idle 超过 3 秒就重新取流，最多 8 次（约 24 秒）。
                if self._idle_since == 0.0:
                    self._idle_since = now
                elif now - self._idle_since > 3.0:
                    self._idle_since = 0.0
                    if self._prep_retries < 8:
                        self._prep_retries += 1
                        self.toast("线路还在准备，正在重试（%d/8）…" % self._prep_retries, 2500)
                        self._recover_play()
                    elif not self.failed:
                        self._fail("在线线路迟迟没有就绪，请按 OK 重试，或换一条线路")
                return
            if idle and not self.loading and self._started_playing:
                if self._idle_since == 0.0:
                    self._idle_since = now
                elif (now - self._idle_since > 4.0 and self._recoveries >= 2
                      and not self.failed):
                    # 重连次数用尽还回到 idle：在线源常常只给一小段就断，
                    # 不给提示的话用户看到的就是一块纯黑（loading 已清、failed 未置）。
                    self._idle_since = 0.0
                    self._fail("在线流中断了（片源只给了很短一段），请按 OK 重试或换一条线路")
                elif now - self._idle_since > 4.0 and self._recoveries < 2 and not self._recover_denied:
                    self._idle_since = 0.0
                    self._recoveries += 1
                    if self.direct and not self._started_playing:
                        self.direct = False
                        self._force_transcode = True
                    self._recover_play()
                return
            if not idle:
                self._idle_since = 0.0
            pos = self.mpv.time_pos()
            if pos is not None:
                self.position = pos
            if self.position > 1.0:
                self._started_playing = True
                self._prep_retries = 0
                # 播到 1 秒说明解码链已经定型，此时查一次真实解码方式。
                if not self._hw_probed:
                    self._hw_probed = True
                    self._probe_hwdec()
            d = self.mpv.duration()
            if d > 0:
                self.duration = d
            paused = self.mpv.is_paused()
        except Exception:
            return
        paused_changed = paused != self.paused
        if paused_changed:
            self.paused = paused
            self._refresh_buttons()
            self._sync_pause_overlay()
            self._reset_hide_timer()
        elif self.osd_visible and not self._hide_timer.isActive():
            self._reset_hide_timer()
        if self.osd_visible:
            if paused_changed:
                self.osd.update()
            else:
                self._update_osd_views(prev_pos, prev_dur)
        if self.duration and self.position >= self.duration - 1.0 and not self._switching:
            self._on_finished()

    def _report_progress(self):
        if not self.item or not self.mpv:
            return
        pos = int(self.position)
        dur = int(self.duration or 0)
        if pos > 5 and dur > 0:
            guid = self.item.guid
            media = self.session.media_guid if self.session else self.media_guid
            async_bg.run_bg(lambda: self.ctx.provider.report_progress(guid, pos, dur, media))

    def _on_finished(self):
        self._progress_timer.stop()
        self._report_timer.stop()
        self._report_progress()
        nxt = self.next_episode()
        if nxt is not None and self.auto_next:
            self.open(nxt)
        else:
            self.show_osd(True)

    # ---------------- 播放设置（设置面板用） ----------------
    def _apply_aspect(self):
        ratio = ASPECT_RATIOS.get(self.aspect, -1.0)
        self._set_mpv_prop("video-aspect-override", ratio)

    def _apply_image_mode(self):
        mode = {"auto": "auto", "sdr": "clip", "hdr": "spline"}.get(self.image_mode, "auto")
        self._set_mpv_prop("tone-mapping", mode)

    # ---------------- 解码方式（运行时真值） ----------------
    def _probe_hwdec(self):
        """问 mpv 一次：现在到底是不是在硬解。

        `--hwdec=vaapi` 只是「请求」。驱动与 libva 版本对不上时，mpv 会**静默**
        回退软解（本机 J3455 实测：系统 iHD 驱动只导出 `__vaDriverInit_1_20`，
        而 mpv 链的 libva 是 1.17，连 H.264 都在软解，UI 却一直显示「硬件解码」）。
        所以解码链定型后必须查一次 hwdec-current，把真值记进日志和 UI。
        """
        try:
            cur = self.mpv.hwdec_current() if self.mpv is not None else ""
        except Exception:
            return
        if not cur:
            return
        self.hw_decoder = cur
        active = cur.lower() != "no"
        try:
            if active:
                print("[play] 解码方式：硬件解码（%s）" % cur, flush=True)
            elif self._hw_enabled() and not self._intel_tried:
                # 请求硬解却拿到 no：典型是显示器 GPU 没有当前编码的解码器。
                # 历史上 1.9.77 会切 Intel 核显 vaapi-copy；现在产品规则是
                # 不跨卡，switch_to_intel_copy() 保留兼容但直接返回 False，
                # 解不了就明确落软解。
                self._intel_tried = True
                if self.mpv is not None and self.mpv.switch_to_intel_copy():
                    print("[play] 显示 GPU 不支持，已切 Intel 核显硬解", flush=True)
                    self.toast("已切换 Intel 核显解码", 2200)
                    self._hw_probed = False
                    QTimer.singleShot(1600, self._probe_hwdec)
                    return
                print("[play] 解码方式：软件解码（显示 GPU 不支持当前编码或 "
                      "VAAPI 驱动异常）", flush=True)
                self.toast("硬件解码不可用，已用软解", 2600)
            else:
                print("[play] 解码方式：软件解码（设置里指定）", flush=True)
        except Exception:
            pass

    def _decode_label(self):
        """播放信息浮层里的解码方式文案：优先用运行时真值。"""
        cur = (self.hw_decoder or "").lower()
        if cur and cur != "no":
            return "硬件解码（%s）" % cur.upper()
        if cur == "no":
            return "软件解码"
        # 还没探测到：按配置推测，但标明未确认，避免把推测当事实。
        return "硬件解码 VAAPI（未确认）" if self.hwdec else "软件解码"

    def _hw_enabled(self):
        return self.decode_mode != "sw"

    def _apply_hwdec(self, enabled):
        self._apply_decode_mode("hw" if enabled else "sw")

    def _apply_decode_mode(self, mode):
        old = self._hw_enabled()
        self.decode_mode = mode if mode in ("auto", "hw", "sw") else "auto"
        self._cfg_set("decode_mode", self.decode_mode)
        self._cfg_set("hwaccel", self._hw_enabled())
        self.hwdec = self._hw_enabled()
        if self._hw_enabled() != old and self.mpv is not None:
            self.toast("正在切换解码方式…", 2000)
            self._restart_mpv()

    def _apply_audio_channels(self, key):
        self.audio_channels = key
        self._cfg_set("audio_channels", key)
        if key == "stereo":
            self._set_mpv_prop("audio-channels", "stereo")
        elif key == "5.1":
            self._set_mpv_prop("audio-channels", "5.1")
        else:
            self._set_mpv_prop("audio-channels", "auto")

    def _apply_audio_spdif(self, enabled):
        """播放中切换直通（OSD 手动）。和面板共用 audio_spdif 这一个键。"""
        self.audio_spdif = bool(enabled)
        self._cfg_set("audio_spdif", enabled)
        self._set_mpv_prop("audio-spdif", SPDIF_FORMATS if enabled else "")
        if self.audio_spdif and not sink_supports_spdif(pulse_default_sink()):
            # 允许用户设（可能正打算接功放），但先把后果说明白：
            # 输出口（或接在它上面的设备）不认 EAC3/DTS 原码时是没声音的，
            # 不是播放器坏了。
            self.toast("当前输出不支持源码直通（显示器/功放没声明 AC3/DTS），开了会没声音", 3200)

    # ---------------- OSD 显隐 / 布局 ----------------
    def title_text(self):
        return self.title or ""

    def episode_line(self):
        """剧集 OSD 片名上方的小字：第 N 集 · 集名。"""
        if not self.episode_title:
            return ""
        try:
            num = int(getattr(self.item, "episode_number", 0) or 0)
        except (TypeError, ValueError):
            num = 0
        if num <= 0 and self.episode_index >= 0:
            num = self.episode_index + 1
        if num > 0:
            return "第 %d 集 · %s" % (num, self.episode_title)
        return self.episode_title

    def info_lines(self):
        """播放信息浮层内容。"""
        lines = [("片名", self.title or "未知")]
        if self.episode_title:
            lines.append(("剧集", self.episode_title))
        q = ""
        if self.sel_quality_index is not None:
            try:
                qi = self.quality_list[self.sel_quality_index]
                q = "%s · %s" % (res_label(qi.get("resolution")), fmt_bitrate(qi.get("bitrate")))
            except (IndexError, KeyError, TypeError):
                q = "自定义"
        else:
            q = "原画"
        lines.append(("清晰度", q + ("（直连）" if self.direct else "（转码）")))
        try:
            res = getattr(self.item, "resolution_label", "") or ""
        except Exception:
            res = ""
        if res:
            lines.append(("原始分辨率", res))
        lines.append(("解码方式", self._decode_label()))
        lines.append(("音轨", audio_label(self._current_audio_stream()) or "默认"))
        lines.append(("字幕", subtitle_label(self._current_subtitle_stream()) if self.sel_subtitle else "关闭"))
        lines.append(("倍速", "%.2fx" % self.speed))
        lines.append(("进度", "%s / %s" % (fmt_time(self.position), fmt_time(self.duration))))
        return lines

    def _current_audio_stream(self):
        for a in ((self.streams or {}).get("audio_streams") or []):
            if a.get("guid") == self.sel_audio:
                return a
        auds = (self.streams or {}).get("audio_streams") or []
        return auds[0] if auds else {}

    def _current_subtitle_stream(self):
        for s in ((self.streams or {}).get("subtitle_streams") or []):
            if s.get("guid") == self.sel_subtitle:
                return s
        return {}

    def _strip_h(self):
        return T.S(PANEL_STRIP_H if self.panel else STRIP_H)

    def _panel_top(self):
        return self.height() - T.S(PANEL_TOP_OFF)

    def _btn_cy(self):
        return self.height() - T.S(PANEL_BTN_CY_OFF if self.panel else BTN_CY_OFF)

    def _place_player_overlay(self, box, x, y, w, h):
        """把顶层浮窗摆到播放器页面坐标 (x, y, w, h) 对应的屏幕位置。"""
        pt = self.mapToGlobal(QPoint(int(x), int(y)))
        box.setGeometry(pt.x(), pt.y(), max(1, int(w)), max(1, int(h)))

    def _layout_osd(self):
        w, h = self.width(), self.height()
        strip_top = h - self._strip_h()
        self.osd._page_top = strip_top
        self._place_player_overlay(self.osd, 0, strip_top, w, self._strip_h())
        d = T.S(PAUSE_D)
        self._place_player_overlay(self.pause_box, int((w - d) / 2), int((h - d) / 2), d, d)
        lines = max(1, len(self.info_lines()))
        iw = T.S(560)
        ih = T.S(36) + T.S(40) * lines
        self._place_player_overlay(self.info_box, w - iw - T.S(60), T.S(140), iw, ih)
        try:
            fm = QFontMetrics(T.F_medium(26))
            tw = min(w - T.S(120), fm.horizontalAdvance(self.toast_text or "") + T.S(110))
            th = T.S(68)
            self._place_player_overlay(self.toast_box, int((w - tw) / 2), int(h / 2 - T.S(38)),
                                       int(tw), int(th))
        except Exception:
            pass

    def show_osd(self, visible=True):
        try:
            self.osd_visible = bool(visible)
            if visible:
                self._refresh_buttons()
                self._layout_osd()
                if not self.osd.isVisible():
                    self.video.lower()
                    self.osd.show()
                    self.osd.raise_()
                self.osd.update()
                self._sync_pause_overlay()
                self._sync_info_overlay()
                self._reset_hide_timer()
            else:
                self.panel = None
                self.zone = "seek"
                self._hide_timer.stop()
                self.osd.hide()
                self._sync_info_overlay()
                self._sync_pause_overlay()
        except Exception:
            pass

    def _sync_pause_overlay(self):
        try:
            show = bool(self.paused) and not self.failed and not self.loading
            if show:
                self._layout_osd()
                if not self.pause_box.isVisible():
                    self.video.lower()
                    self.pause_box.show()
                    self.pause_box.raise_()
                self.pause_box.update()
            else:
                self.pause_box.hide()
        except Exception:
            pass

    def _sync_info_overlay(self):
        try:
            show = bool(self.show_info) and self.osd_visible and not self.failed and not self.loading
            if show:
                self._layout_osd()
                if not self.info_box.isVisible():
                    self.video.lower()
                    self.info_box.show()
                    self.info_box.raise_()
                self.info_box.update()
            else:
                self.info_box.hide()
        except Exception:
            pass

    def _progress_dirty_rects(self, old_pos, new_pos, dur):
        """500ms 进度刷新只重绘进度条变化段 + 时间文字。

        cage/Xwayland 没有合成器，OSD 是原生 X 子窗口；每次整条重绘会在
        XPutImage/合成时短暂露出旧画面，表现为进度条闪烁。这里只提交变化区域。
        """
        rects = []
        try:
            w, h = self.width(), self.height()
            top = int(getattr(self.osd, "_page_top", 0))
            bx = T.S(MARGIN)
            bw = max(1, w - 2 * bx)
            dur = max(1.0, float(dur or 0))
            old_r = max(0.0, min(1.0, float(old_pos or 0) / dur))
            new_r = max(0.0, min(1.0, float(new_pos or 0) / dur))
            by = h - T.S(BAR_CY_OFF) - top
            d = T.S(THUMB_D) + (T.S(15) if self.zone == "seek" else 0)
            pad = T.S(4)
            x1 = bx + bw * min(old_r, new_r) - d / 2 - pad
            x2 = bx + bw * max(old_r, new_r) + d / 2 + pad
            bounds = QRect(0, 0, w, self.osd.height())
            rects.append(QRect(int(x1), int(by - d / 2 - pad),
                               max(1, int(x2 - x1)), int(d + 2 * pad)).intersected(bounds))
            ty = h - T.S(TIME_CY_OFF) - top
            rects.append(QRect(T.S(MARGIN) - T.S(4), int(ty - T.S(26)),
                               T.S(360), T.S(52)).intersected(bounds))
        except Exception:
            return [self.osd.rect()]
        return [r for r in rects if not r.isEmpty()]

    def _update_osd_views(self, prev_pos=None, prev_dur=None):
        if self.osd_visible and not self.panel:
            if prev_pos is None or prev_dur is None or prev_dur != self.duration:
                self.osd.update()
            else:
                for rect in self._progress_dirty_rects(prev_pos, self.position, self.duration):
                    self.osd.update(rect)
        elif not self.panel:
            self.osd.update()
        if self.show_info:
            self.info_box.update()

    def _reset_hide_timer(self):
        """5s 无操作自动隐藏；失败 / 加载中 / 面板打开时不隐藏（暂停也会隐藏，原版实测）。"""
        self._hide_timer.stop()
        if not self.osd_visible:
            return
        if self.failed or self.loading or self.panel:
            return
        self._hide_timer.start()

    def _auto_hide_osd(self):
        if not self.osd_visible:
            return
        if self.failed or self.loading or self.panel:
            return
        self.show_osd(False)

    def toast(self, text, ms=1600):
        try:
            self.toast_text = text
            if self.osd_visible:
                self.osd.update()
            self._layout_osd()
            # 只在从隐藏变为显示时调整一次兄弟叠层；已经可见时重复 show/raise
            # 在 cage/Xwayland 下会触发整窗重合成，表现为提示文字一直闪。
            if not self.toast_box.isVisible():
                self.video.lower()
                self.toast_box.show()
                self.toast_box.raise_()
            self.toast_box.update()
        except Exception:
            pass
        self._toast_timer.start(ms)

    def _clear_toast(self):
        self.toast_text = ""
        if self.osd_visible:
            self.osd.update()
        try:
            self.toast_box.hide()
        except Exception:
            pass

    def _disarm_exit(self):
        self._exit_armed = False

    # ---------------- 按钮模型 ----------------
    def _button_list(self):
        if self.failed:
            return [("retry", "重试"), ("back", "返回")]
        if getattr(self.item, "type", "") == "Episode":
            return BTN_EPISODE
        return BTN_MOVIE

    def _refresh_buttons(self):
        labels = self._button_list()
        self.osd_index = max(0, min(self.osd_index, max(0, len(labels) - 1)))

    def _active_button_key(self):
        return {"quality": "quality", "subtitle": "subtitle", "audio": "audio",
                "speed": "speed", "settings": "settings",
                "episodes": "episodes"}.get(self.panel or "", "")

    def _cap_rect(self, i):
        return QRect(T.S(BTN_X0) + i * T.S(BTN_PITCH) - T.S(CAP_W) // 2,
                     self._btn_cy() - T.S(CAP_H) // 2, T.S(CAP_W), T.S(CAP_H))

    # ---------------- 面板模型 ----------------
    def _panel_tabs(self):
        if self.panel == "quality":
            return QUALITY_TABS
        if self.panel == "settings":
            return SETTINGS_TABS
        if self.panel == "subtitle":
            return SUBTITLE_TABS
        return []

    def _settings_tab_key(self):
        try:
            return SETTINGS_TABS[self.tab_index][0]
        except IndexError:
            return "play"

    def _quality_sel_key(self):
        if self.sel_quality_index is None:
            return "orig" if (self.direct and not self._force_transcode) else "auto"
        return "q:%d" % self.sel_quality_index

    def _quality_res_rows(self):
        best = {}
        for i, q in enumerate(self.quality_list or []):
            try:
                n = _res_num(q.get("resolution"))
                bps = int(q.get("bitrate") or 0)
            except (TypeError, ValueError):
                continue
            if n <= 0:
                continue
            if n not in best or bps > best[n][0]:
                best[n] = (bps, i)
        rows = []
        for n in sorted(best.keys(), reverse=True)[:12]:
            bps, i = best[n]
            rows.append({"kind": "option", "text": res_label(str(n)),
                         "checked": self.sel_quality_index == i,
                         "key": "q:%d" % i})
        return rows

    def _panel_rows(self):
        """当前面板右列的行（header 不可选；option/entry 可选）。"""
        p = self.panel
        if p == "quality":
            if self.tab_index == 1:
                return [
                    {"kind": "header", "text": "视频解码"},
                    {"kind": "option", "text": "自动", "checked": self.decode_mode == "auto",
                     "key": "dec:auto"},
                    {"kind": "option", "text": "硬件解码（VAAPI）",
                     "checked": self.decode_mode == "hw", "key": "dec:hw"},
                    {"kind": "option", "text": "软件解码", "checked": self.decode_mode == "sw",
                     "key": "dec:sw"},
                    {"kind": "header", "text": "图像模式"},
                    {"kind": "option", "text": "自动", "checked": self.image_mode == "auto",
                     "key": "img:auto"},
                    {"kind": "option", "text": "SDR", "checked": self.image_mode == "sdr",
                     "key": "img:sdr"},
                    {"kind": "option", "text": "HDR", "checked": self.image_mode == "hdr",
                     "key": "img:hdr"},
                ]
            rows = [
                {"kind": "option", "text": "自动", "checked": self._quality_sel_key() == "auto",
                 "key": "auto"},
                {"kind": "option", "text": "原始画质", "checked": self._quality_sel_key() == "orig",
                 "key": "orig"},
            ]
            rows += self._quality_res_rows()
            return rows
        if p == "settings":
            tab = self._settings_tab_key()
            if tab == "play":
                return [
                    {"kind": "header", "text": "自动连播"},
                    {"kind": "option", "text": "开启", "checked": self.auto_next, "key": "play:auto:1"},
                    {"kind": "option", "text": "关闭", "checked": not self.auto_next, "key": "play:auto:0"},
                    {"kind": "header", "text": "跳过片头片尾"},
                    {"kind": "entry", "text": "片头时长", "value": "未设置", "key": "play:intro"},
                    {"kind": "entry", "text": "片尾时长", "value": "未设置", "key": "play:outro"},
                    {"kind": "entry", "text": "播放 / 暂停",
                     "value": "暂停中" if self.paused else "播放中", "key": "play:toggle"},
                ]
            if tab == "aspect":
                return [{"kind": "option", "text": label,
                         "checked": self.aspect == key, "key": "aspect:%s" % key}
                        for key, label in ASPECT_OPTIONS]
            if tab == "info":
                return [
                    {"kind": "header", "text": "在屏幕上显示播放信息"},
                    {"kind": "option", "text": "开启", "checked": self.show_info, "key": "info:1"},
                    {"kind": "option", "text": "关闭", "checked": not self.show_info, "key": "info:0"},
                ] + [{"kind": "info", "text": "%s：%s" % (k, v)} for k, v in self.info_lines()]
            if tab == "decode":
                hw = self._hw_enabled()
                return [
                    {"kind": "option", "text": "硬解", "desc": "效率高，功耗低，推荐选择",
                     "checked": hw, "key": "dec:1"},
                    {"kind": "option", "text": "软解", "desc": "兼容更多视频格式",
                     "checked": not hw, "key": "dec:0"},
                ]
            return []
        if p == "speed":
            rows = []
            for v, label in SPEED_OPTIONS:
                rows.append({"kind": "option", "text": label,
                             "checked": abs(self.speed - v) < 0.01, "key": "speed:%s" % v})
            return rows
        if p == "subtitle":
            if self.tab_index == 1:
                return [
                    {"kind": "info", "text": "当前字幕不支持调整位置 / 偏移 / 字号 / 格式。"},
                    {"kind": "entry", "text": "字幕位置", "value": "默认", "key": "subpos"},
                    {"kind": "entry", "text": "字幕大小", "value": "默认", "key": "subsize"},
                    {"kind": "entry", "text": "字幕偏移", "value": "0.0s", "key": "suboffset"},
                    {"kind": "entry", "text": "重置字幕设置", "value": "", "key": "subreset"},
                ]
            rows = [{"kind": "entry", "text": "添加字幕", "value": "", "key": "subadd"},
                    {"kind": "option", "text": "关闭", "checked": not self.sel_subtitle,
                     "key": "sub:off"}]
            for s in ((self.streams or {}).get("subtitle_streams") or []):
                lang = lang_name(s.get("language")) or "字幕 %d" % (int(s.get("index") or 0) + 1)
                if int(s.get("is_default") or 0) == 1:
                    lang += "（默认）"
                desc = str(s.get("codec_name") or s.get("format") or "").upper()
                if int(s.get("is_external") or 0) == 1:
                    desc = (desc + " 外挂").strip()
                rows.append({"kind": "option", "text": lang, "desc": desc,
                             "checked": self.sel_subtitle == (s.get("guid") or ""),
                             "key": "sub:%s" % (s.get("guid") or "")})
            return rows
        if p == "audio":
            rows = []
            for a in ((self.streams or {}).get("audio_streams") or []):
                lang = lang_name(a.get("language")) or "音轨 %d" % (int(a.get("index") or 0) + 1)
                if int(a.get("is_default") or 0) == 1:
                    lang += "（默认）"
                codec = str(a.get("codec_name") or "").lower()
                ch = channels_label(a)
                layout = str(a.get("channel_layout") or "")
                if "(" in layout:
                    ch += "(" + layout.split("(", 1)[1]
                desc = ("%s %s" % (codec, ch)).strip()
                rows.append({"kind": "option", "text": lang, "desc": desc,
                             "current": self.sel_audio == (a.get("guid") or ""),
                             "checked": False,
                             "key": "aud:%s" % (a.get("guid") or "")})
            if not rows:
                rows.append({"kind": "info", "text": "没有可用的音轨信息"})
            return rows
        return []

    def _adv_rows(self):
        sub = ADV_TABS[self.adv_tab][0]
        if sub == "image":
            return [
                {"kind": "info", "text": "图像模式需解码器和显示设备同时支持。卡顿或色彩异常时，"
                                         "建议切换为较低规格。"},
                {"kind": "option", "text": "自动", "checked": self.image_mode == "auto", "key": "img:auto"},
                {"kind": "option", "text": "SDR", "checked": self.image_mode == "sdr", "key": "img:sdr"},
                {"kind": "option", "text": "HDR", "checked": self.image_mode == "hdr", "key": "img:hdr"},
            ]
        if sub == "channel":
            return [{"kind": "option", "text": "自动", "checked": self.audio_channels == "auto",
                     "key": "chan:auto"},
                    {"kind": "option", "text": "立体声", "checked": self.audio_channels == "stereo",
                     "key": "chan:stereo"},
                    {"kind": "option", "text": "5.1 声道", "checked": self.audio_channels == "5.1",
                     "key": "chan:5.1"}]
        return [{"kind": "option", "text": "关闭", "checked": not self.audio_spdif, "key": "spdif:0"},
                {"kind": "option", "text": "开启", "checked": self.audio_spdif, "key": "spdif:1"},
                {"kind": "entry", "text": "线路", "value": "自动（直连优先）", "key": "line:auto"}]

    def _selectable_indices(self, rows):
        return [i for i, r in enumerate(rows) if r.get("kind") in ("option", "entry")]

    # ---------------- 打开 / 关闭面板 ----------------
    def _open_panel_for(self, key):
        if key not in ("quality", "subtitle", "audio", "speed", "settings", "episodes"):
            return
        self.panel = key
        self.zone = "buttons"
        self.last_tab = self.osd_index
        self.tab_index = 0
        self.content_index = 0
        self.content_scroll = 0
        self.adv_tab = 0
        self.adv_zone = "rail"
        self.adv_index = [0, 0, 0]
        # 焦点留在被按下的按钮上（与原版一致：按钮白色胶囊常亮）
        for i, (k, _lbl) in enumerate(self._button_list()):
            if k == key:
                self.osd_index = i
                break
        if key == "quality" and not self.quality_list:
            self._load_quality_list()
        if key == "subtitle" and not ((self.streams or {}).get("subtitle_streams")):
            self.toast("该片没有字幕轨", 1800)
        if key == "audio" and not ((self.streams or {}).get("audio_streams")):
            self.toast("没有音频轨道信息", 1800)
        if key == "episodes":
            if not self.episodes:
                self._load_episodes()
            self.ep_focus = max(0, self.episode_index)
            self.ep_scroll = 0
        self._layout_osd()
        self.osd.show()
        self.osd.raise_()
        self.osd.update()
        self._reset_hide_timer()

    def _close_panel(self):
        self.panel = None
        self.zone = "buttons"
        self._layout_osd()
        self.osd.update()
        self._reset_hide_timer()

    def _load_quality_list(self):
        guid = getattr(self.item, "guid", "") if self.item else ""
        if not guid:
            return
        self.toast("正在获取清晰度…", 1500)
        async_bg.run_bg(lambda: self.ctx.provider.play_quality(guid), self._on_quality_list)

    def _on_quality_list(self, qs):
        try:
            self.quality_list = qs or []
            if not self.quality_list:
                self.toast("服务器没有返回可选清晰度")
                return
            if self.panel == "quality":
                self.osd.update()
        except Exception:
            pass

    # ---------------- 按钮动作 ----------------
    def _activate_button(self, key):
        if key in ("quality", "subtitle", "audio", "speed", "settings", "episodes"):
            self._open_panel_for(key)
        elif key == "retry":
            self.retry()
        elif key == "back":
            self.navigate.emit("back", None)

    def retry(self):
        """失败后手动重试（OSD「重试」按钮）。"""
        if not self.item:
            return
        self.failed = False
        self.error_text = ""
        self.osd_index = 0
        self._refresh_buttons()
        self.update()
        self._start_play(resume=max(0.0, self.position))

    def _toggle_pause(self):
        if self.mpv is None:
            return
        try:
            self.mpv.toggle_pause()
            self.paused = bool(self.mpv.is_paused())
            self._refresh_buttons()
            self.toast("暂停" if self.paused else "播放", 900)
            if self.paused and not self.osd_visible:
                self.show_osd(True)     # 暂停时把 OSD 唤出来（与 Android TV 一致）
            self._sync_pause_overlay()
            self._reset_hide_timer()
            if self.osd_visible:
                self.osd.update()
        except Exception:
            pass

    def _seek(self, delta):
        if self.mpv is None:
            return
        try:
            self.mpv.seek(delta)
            pos = self.mpv.time_pos()
            if pos is not None:
                self.position = pos
            if not self.osd_visible:
                self.show_osd(True)
                self.toast("%s %ds" % ("快进" if delta > 0 else "快退", abs(delta)), 800)
            else:
                self._reset_hide_timer()
                self.osd.update()
        except Exception:
            pass

    def _jump_episode(self, delta):
        if getattr(self.item, "type", "") == "Episode" and not self.episodes:
            self.toast("正在加载剧集列表…", 1500)
            self._load_episodes()
            return
        target = self.next_episode() if delta > 0 else self.prev_episode()
        if target is None:
            if not self.episodes:
                self.toast("当前不是剧集，没有%s集" % ("下一" if delta > 0 else "上一"))
            else:
                self.toast("已经是%s了" % ("最后一集" if delta > 0 else "第一集"))
            return
        self.open(target)

    # ---------------- 面板选项应用 ----------------
    def _apply_panel_row(self, row):
        key = str(row.get("key") or "")
        kind = row.get("kind")
        if kind == "entry":
            if key == "play:toggle":
                self._toggle_pause()
                self.osd.update()
            elif key in ("play:intro", "play:outro"):
                self.toast("片头片尾时长需在服务端「影视设置」里配置", 2400)
            return
        if key in ("auto", "orig") or key.startswith("q:"):
            self._apply_quality(key)
            return
        if key in ("dec:auto", "dec:hw", "dec:sw", "dec:1", "dec:0"):
            mode = {"dec:auto": "auto", "dec:hw": "hw", "dec:sw": "sw",
                    "dec:1": "hw", "dec:0": "sw"}.get(key, "auto")
            self._apply_decode_mode(mode)
            self.toast("解码方式：%s" % {"auto": "自动", "hw": "硬件解码", "sw": "软件解码"}.get(
                mode, mode), 1600)
            self.osd.update()
            return
        if key.startswith("img:"):
            self.image_mode = key.split(":", 1)[1]
            self._cfg_set("image_mode", self.image_mode)
            self._apply_image_mode()
            self.toast("图像模式：%s" % {"auto": "自动", "sdr": "SDR", "hdr": "HDR"}.get(
                self.image_mode, self.image_mode), 1500)
            self.osd.update()
            return
        if key in ("play:auto:1", "play:auto:0"):
            self.auto_next = key.endswith(":1")
            self._cfg_set("auto_next", self.auto_next)
            self.toast("自动连播已%s" % ("开启" if self.auto_next else "关闭"), 1500)
            self.osd.update()
            return
        if key.startswith("aspect:"):
            self.aspect = key.split(":", 1)[1]
            self._cfg_set("aspect", self.aspect)
            self._apply_aspect()
            self.toast("画面比例：%s" % self.aspect, 1500)
            self.osd.update()
            return
        if key in ("info:1", "info:0"):
            self.show_info = key.endswith(":1")
            self._cfg_set("show_play_info", self.show_info)
            self._sync_info_overlay()
            self.osd.update()
            return
        if key.startswith("speed:"):
            try:
                self.speed = float(key.split(":", 1)[1])
            except (TypeError, ValueError):
                self.speed = 1.0
            if self.mpv is not None:
                try:
                    self.mpv.set_speed(self.speed)
                except Exception:
                    pass
            self.toast("倍速 %.2fx" % self.speed, 1200)
            self._close_panel()
            return
        if key == "sub:off":
            self.sel_subtitle = ""
            self._apply_subtitle_choice()
            return
        if key.startswith("sub:"):
            self.sel_subtitle = key.split(":", 1)[1]
            self._apply_subtitle_choice()
            return
        if key.startswith("aud:"):
            self.sel_audio = key.split(":", 1)[1]
            self._apply_audio_choice()
            return
        if key.startswith("chan:"):
            self._apply_audio_channels(key.split(":", 1)[1])
            self.toast("声道：%s" % {"auto": "自动", "stereo": "立体声", "5.1": "5.1"}.get(
                self.audio_channels, self.audio_channels), 1400)
            self.osd.update()
            return
        if key in ("spdif:0", "spdif:1"):
            self._apply_audio_spdif(key.endswith(":1"))
            self.toast("音频直通已%s" % ("开启" if self.audio_spdif else "关闭"), 1400)
            self.osd.update()
            return
        if key == "line:auto":
            self.toast("线路自动：直连优先，失败自动转码", 2000)
            self.osd.update()
            return

    def _apply_quality(self, key):
        self._close_panel()
        if key == "orig":
            self.sel_quality_index = None
            self._force_transcode = False
            if self.direct and self.mpv is not None:
                self.toast("当前已是直连原画", 1400)
                return
            self._start_play(resume=max(0.0, self.position))
            return
        if key == "auto":
            self.sel_quality_index = None
            self._force_transcode = True
            self._start_play(resume=max(0.0, self.position))
            return
        try:
            idx = int(key.split(":", 1)[1])
        except (IndexError, ValueError):
            idx = 0
        self.sel_quality_index = idx
        self._force_transcode = True
        if self.direct or self.mpv is None:
            self._start_play(resume=max(0.0, self.position))
        else:
            self._switch("清晰度")

    def _apply_audio_choice(self):
        self._close_panel()
        if self.direct:
            self._apply_direct_tracks(audio=True, subtitle=False)
            self.toast("音轨已切换", 1400)
            self.show_osd(True)
            return
        self._switch("音轨")

    def _apply_subtitle_choice(self):
        self._close_panel()
        if self.direct:
            self._apply_direct_tracks(audio=False, subtitle=True)
            self.toast("字幕已切换" if self.sel_subtitle else "字幕已关闭", 1400)
            self.show_osd(True)
            return
        self._switch("字幕")

    # ---------------- 按键 ----------------
    def handle_key(self, action: str) -> bool:
        try:
            if self.osd_visible:
                self._reset_hide_timer()
            if self.panel:
                return self._handle_panel_key(action)
            if self.osd_visible:
                return self._handle_osd_key(action)
            return self._handle_hidden_key(action)
        except Exception:
            import traceback
            traceback.print_exc()
            return True

    def _handle_osd_key(self, action):
        labels = self._button_list()
        # 焦点在进度条：←/→ seek 10s，↓ 进底部 tab 行（原版行为）
        if self.zone == "seek":
            if action == "left":
                self._seek(-10)
                return True
            if action == "right":
                self._seek(10)
                return True
            if action == "down":
                self.osd_index = max(0, min(self.last_tab, max(0, len(labels) - 1)))
                self.zone = "buttons"
                self.osd.update()
                return True
            if action == "up":
                return True
            if action == "ok":
                # 原版在进度条上按 OK 完全没有变化，遥控器上很容易以为「按了没反应」。
                # 这里改成直接落到上次停留的那个按钮上（等于 ↓ 一次）。
                self.osd_index = max(0, min(self.last_tab, max(0, len(labels) - 1)))
                self.zone = "buttons"
                self.osd.update()
                return True
            if action == "back":
                self.show_osd(False)
                self._disarm_exit()
                return True
            if action == "play_pause":
                self._toggle_pause()
                return True
            if action == "next":
                self._jump_episode(+1)
                return True
            if action == "prev":
                self._jump_episode(-1)
                return True
            return True
        # 焦点在底部 tab 行
        if action == "left":
            self.osd_index = max(0, self.osd_index - 1)
            self.osd.update()
            return True
        if action == "right":
            self.osd_index = min(max(0, len(labels) - 1), self.osd_index + 1)
            self.osd.update()
            return True
        if action == "up":
            self.last_tab = self.osd_index
            self.zone = "seek"
            self.osd.update()
            return True
        if action == "down":
            return True
        if action == "ok":
            idx = max(0, min(self.osd_index, len(labels) - 1))
            if labels:
                self._activate_button(labels[idx][0])
            return True
        if action == "back":
            self.show_osd(False)
            self._disarm_exit()
            return True
        if action == "play_pause":
            self._toggle_pause()
            return True
        if action == "next":
            self._jump_episode(+1)
            return True
        if action == "prev":
            self._jump_episode(-1)
            return True
        return True

    def _handle_hidden_key(self, action):
        if action == "back":
            if self._exit_armed:
                self.navigate.emit("back", None)
            else:
                self._exit_armed = True
                self._exit_timer.start(2000)      # 原版：2 秒内再按一次才退出
                self.toast("再按一次退出播放器")
            return True
        if action in ("down", "menu"):
            labels = self._button_list()
            self.show_osd(True)
            self.zone = "seek"
            self.osd_index = max(0, min(self.last_tab, len(labels) - 1))
            self.osd.update()
            return True
        if action == "up":
            return True                            # 原版：↑ 在隐藏态无变化
        if action == "ok":
            self._toggle_pause()                   # 原版：OK（OSD 隐藏）= 播放/暂停
            return True
        if action == "left":
            self._seek(-10)
            return True
        if action == "right":
            self._seek(10)
            return True
        if action == "play_pause":
            self._toggle_pause()
            return True
        if action == "next":
            self._jump_episode(+1)
            return True
        if action == "prev":
            self._jump_episode(-1)
            return True
        return False

    def _handle_panel_key(self, action):
        if action == "back":
            self.panel = None
            self.show_osd(False)
            return True
        if action == "play_pause":
            self._toggle_pause()
            return True
        if action == "next":
            self._jump_episode(+1)
            return True
        if action == "prev":
            self._jump_episode(-1)
            return True
        if self.zone == "buttons":
            return self._handle_panel_buttons_key(action)
        if self.panel == "episodes":
            return self._handle_episodes_key(action)
        if self.zone == "tabs":
            return self._handle_tabs_key(action)
        if self.panel == "settings" and self._settings_tab_key() == "advanced":
            return self._handle_advanced_key(action)
        return self._handle_content_key(action)

    def _handle_panel_buttons_key(self, action):
        labels = self._button_list()
        if action == "left":
            self.osd_index = max(0, self.osd_index - 1)
            self.osd.update()
            return True
        if action == "right":
            self.osd_index = min(max(0, len(labels) - 1), self.osd_index + 1)
            self.osd.update()
            return True
        if action == "down":
            self.zone = "tabs" if self._panel_tabs() else "content"
            self.osd.update()
            return True
        if action == "up":
            return True
        if action == "ok":
            if not labels:
                return True
            key = labels[max(0, min(self.osd_index, len(labels) - 1))][0]
            if key == self._active_button_key():
                self.zone = "tabs" if self._panel_tabs() else "content"
                self.osd.update()
            else:
                self._open_panel_for(key)
            return True
        return True

    def _handle_tabs_key(self, action):
        tabs = self._panel_tabs()
        if not tabs:
            self.zone = "content"
            return True
        if action == "up":
            if self.tab_index <= 0:
                self.zone = "buttons"
            else:
                self.tab_index -= 1
                self._on_tab_changed()
            self.osd.update()
            return True
        if action == "down":
            self.tab_index = min(len(tabs) - 1, self.tab_index + 1)
            self._on_tab_changed()
            self.osd.update()
            return True
        if action == "right":
            self.zone = "content"
            self.adv_zone = "rail"
            self.osd.update()
            return True
        if action == "left":
            self.zone = "buttons"
            self.osd.update()
            return True
        if action == "ok":
            self.zone = "content"
            self.adv_zone = "rail"
            self.osd.update()
            return True
        return True

    def _on_tab_changed(self):
        self.content_index = 0
        self.content_scroll = 0

    def _move_content(self, delta):
        rows = self._panel_rows()
        sel = self._selectable_indices(rows)
        if not sel:
            return
        if delta < 0:
            self.content_index = max(0, self.content_index - 1)
        else:
            self.content_index = min(len(sel) - 1, self.content_index + 1)

    def _handle_content_key(self, action):
        rows = self._panel_rows()
        sel = self._selectable_indices(rows)
        if action in ("up", "down"):
            self._move_content(-1 if action == "up" else 1)
            self.osd.update()
            return True
        if action == "left":
            if self._panel_tabs():
                self.zone = "tabs"
            else:
                self.zone = "buttons"
            self.osd.update()
            return True
        if action == "right":
            return True
        if action == "ok":
            if sel:
                idx = sel[max(0, min(self.content_index, len(sel) - 1))]
                self._apply_panel_row(rows[idx])
            return True
        return True

    # ---------------- 高级（设置→高级）：左子栏 + 右侧选项 ----------------
    def _handle_advanced_key(self, action):
        if action == "right":
            self.adv_zone = "opts"
            self.osd.update()
            return True
        if action == "left":
            if self.adv_zone == "opts":
                self.adv_zone = "rail"
            else:
                self.zone = "tabs"
            self.osd.update()
            return True
        if action in ("up", "down"):
            if self.adv_zone == "rail":
                if action == "up" and self.adv_tab <= 0:
                    self.zone = "tabs"
                elif action == "up":
                    self.adv_tab -= 1
                else:
                    self.adv_tab = min(len(ADV_TABS) - 1, self.adv_tab + 1)
            else:
                rows = self._adv_rows()
                sel = self._selectable_indices(rows)
                if sel:
                    cur = self.adv_index[self.adv_tab]
                    if action == "up":
                        cur = max(0, cur - 1)
                    else:
                        cur = min(len(sel) - 1, cur + 1)
                    self.adv_index[self.adv_tab] = cur
            self.osd.update()
            return True
        if action == "ok":
            if self.adv_zone == "rail":
                self.adv_zone = "opts"
            else:
                rows = self._adv_rows()
                sel = self._selectable_indices(rows)
                if sel:
                    idx = sel[max(0, min(self.adv_index[self.adv_tab], len(sel) - 1))]
                    self._apply_panel_row(rows[idx])
            self.osd.update()
            return True
        return True

    # ---------------- 选集面板 ----------------
    def _ep_visible_count(self):
        """一行可见卡片数（原版一行 6 张，首尾可半张溢出）。"""
        step = T.S(EP_CARD_W) + T.S(EP_CARD_GAP)
        return max(1, 1 + (self.width() - T.S(EP_X0)) // max(1, step))

    def _handle_episodes_key(self, action):
        n = len(self.episodes)
        if action == "left":
            if self.ep_focus <= 0:
                if self.zone == "content":
                    self.zone = "buttons"
                    self.osd.update()
                    return True
                return True
            self.ep_focus -= 1
            self._scroll_episodes()
            self.osd.update()
            return True
        if action == "right":
            if n <= 0:
                return True
            self.ep_focus = min(n - 1, self.ep_focus + 1)
            self._scroll_episodes()
            self.osd.update()
            return True
        if action in ("up", "down"):
            if action == "up":
                self.zone = "buttons"
            self.osd.update()
            return True
        if action == "ok":
            if 0 <= self.ep_focus < n:
                self._close_panel()
                self.open(self.episodes[self.ep_focus])
            return True
        return True

    def _scroll_episodes(self):
        visible = self._ep_visible_count()
        if self.ep_focus < self.ep_scroll:
            self.ep_scroll = self.ep_focus
        elif self.ep_focus >= self.ep_scroll + visible:
            self.ep_scroll = self.ep_focus - visible + 1

    # ---------------- 绘制：OSD ----------------
    def paint_osd(self, p: QPainter, w, h, top):
        try:
            # 不透明浮条（顶部有一条很淡的分隔线，模拟原版的渐变过渡）
            grad = QLinearGradient(0, top, 0, h)
            grad.setColorAt(0.0, QColor(17, 19, 23))
            grad.setColorAt(1.0, QColor(9, 10, 13))
            p.fillRect(QRect(0, top, w, h - top), grad)
            p.fillRect(QRect(0, top, w, max(1, T.S(1))), QColor(255, 255, 255, 20))
            self._draw_buttons(p, w)
            if self.panel:
                self._draw_panel(p, w, h, top)
            else:
                self._draw_timeline(p, w, top)
        except Exception:
            pass

    def _draw_timeline(self, p, w, top):
        y_title = self.height() - T.S(TITLE_CY_OFF)
        y_sub = self.height() - T.S(SUB_CY_OFF)
        line = self.episode_line()
        if line:
            draw_text(p, QRect(T.S(MARGIN), y_sub - T.S(22), w - 2 * T.S(MARGIN), T.S(44)),
                      line, T.F_normal(SUB_F), QColor("#c6cad0"))
        draw_text(p, QRect(T.S(MARGIN), y_title - T.S(44), w - 2 * T.S(MARGIN), T.S(88)),
                  self.title_text(), T.F_bold(TITLE_F), T.TEXT)
        # 进度条（原版：已播紫色 #6C5CE7，未播深灰 #595959，全宽）
        bx = T.S(MARGIN)
        bw = w - 2 * T.S(MARGIN)
        by = self.height() - T.S(BAR_CY_OFF)
        bh = T.S(BAR_H)
        dur = max(1.0, self.duration or 1.0)
        pos = max(0.0, min(self.position, dur))
        ratio = pos / dur
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(89, 89, 89))
        p.drawRoundedRect(QRectF(bx, by - bh / 2, bw, bh), bh / 2, bh / 2)
        p.setBrush(QColor("#6C5CE7"))
        fill_w = max(float(bh), bw * ratio)
        p.drawRoundedRect(QRectF(bx, by - bh / 2, fill_w, bh), bh / 2, bh / 2)
        d = T.S(THUMB_D) + (T.S(15) if self.zone == "seek" else 0)
        cx = bx + bw * ratio
        p.setBrush(QColor(214, 218, 224))
        p.setPen(QPen(QColor(255, 255, 255, 230 if self.zone == "seek" else 0), T.raw(2.0)))
        p.drawEllipse(QRectF(cx - d / 2, by - d / 2, d, d))
        p.setPen(Qt.PenStyle.NoPen)
        # 时间「当前 / 总长」：原版灰色 ~17px@720
        ty = self.height() - T.S(TIME_CY_OFF)
        f = T.F_normal(TIME_F)
        fm = QFontMetrics(f)
        p.setFont(f)
        p.setPen(QColor("#d4d6da"))
        cur = fmt_time(pos)
        rect = QRect(T.S(MARGIN), ty - T.S(22), w - 2 * T.S(MARGIN), T.S(44))
        p.drawText(rect, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), cur)
        p.setPen(QColor("#a8adb4"))
        rest = " / " + fmt_time(dur)
        rect2 = QRect(T.S(MARGIN) + fm.horizontalAdvance(cur), ty - T.S(22), w, T.S(44))
        p.drawText(rect2, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), rest)

    def _draw_buttons(self, p, w):
        labels = self._button_list()
        active = self._active_button_key()
        focus_on_buttons = (self.zone == "buttons")
        for i, (key, label) in enumerate(labels):
            r = self._cap_rect(i)
            is_focused = focus_on_buttons and i == self.osd_index
            is_active = (key == active) and bool(self.panel)
            if is_focused and (is_active or not self.panel):
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(255, 255, 255, 244))
                p.drawRoundedRect(QRectF(r), r.height() / 2, r.height() / 2)
                fg = QColor(20, 22, 26)
            elif is_active:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(255, 255, 255, 36))
                p.drawRoundedRect(QRectF(r), r.height() / 2, r.height() / 2)
                fg = T.TEXT
            elif is_focused:
                p.setPen(QPen(QColor(255, 255, 255), T.raw(2.6)))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRoundedRect(QRectF(r).adjusted(1, 1, -1, -1), r.height() / 2, r.height() / 2)
                fg = T.TEXT
            else:
                fg = T.TEXT
            draw_text(p, r, label, T.F_medium(BTN_F), fg, Qt.AlignmentFlag.AlignCenter)

    # ---------------- 绘制：面板 ----------------
    def _draw_panel(self, p, w, h, top):
        panel_top = self._panel_top()
        tabs = self._panel_tabs()
        if tabs:
            self._draw_tabs(p, tabs)
        if self.panel == "episodes":
            self._draw_episodes_panel(p, w, panel_top)
            return
        if self.panel in ("settings", "quality"):
            if self.panel == "settings" and self._settings_tab_key() == "advanced":
                self._draw_advanced(p, w, panel_top)
                return
        self._draw_content(p, w, panel_top)

    def _draw_tabs(self, p, tabs):
        focused = self.zone == "tabs"
        for i, (_key, label, icon) in enumerate(tabs):
            r = QRect(T.S(TAB_X), self._panel_top() + T.S(TAB_PAD) + i * (T.S(TAB_H) + T.S(TAB_GAP)),
                      T.S(TAB_W), T.S(TAB_H))
            selected = (i == self.tab_index)
            if focused and selected:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(246, 247, 249))
                p.drawRoundedRect(QRectF(r), T.S(10), T.S(10))
                fg = QColor(20, 22, 26)
                icon_color = QColor(20, 22, 26)
            else:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(25, 27, 32))
                p.drawRoundedRect(QRectF(r), T.S(10), T.S(10))
                fg = QColor(T.ACCENT) if selected else T.TEXT_DIM
                icon_color = QColor(T.ACCENT) if selected else T.TEXT_DIM
            icon_rect = QRect(r.left() + T.S(24), r.center().y() - T.S(20), T.S(40), T.S(40))
            draw_ui_icon(p, icon, icon_rect, icon_color, T.raw(2.2))
            draw_text(p, QRect(icon_rect.right() + T.S(16), r.top(), r.width() - T.S(90), r.height()),
                      label, T.F_medium(28), fg)

    def _content_geom(self):
        if self.panel == "quality":
            return T.S(Q_X), T.S(Q_W), T.S(15), T.S(ROW_H), T.S(ROW_GAP)
        if self.panel in ("settings", "subtitle"):
            return T.S(S_X), T.S(S_W), T.S(TAB_PAD), T.S(ROW_H), T.S(8)
        # 音频 / 倍速：居中面板（原版无左栏，行 x=302@720）
        x = int((self.width() - T.S(PANEL_LIST_W)) / 2)
        return x, T.S(PANEL_LIST_W), T.S(10), T.S(ROW_H), T.S(8)

    def _layout_rows(self, x, wt, top, header_h, row_h, gap):
        """返回 [(row, QRect)] —— 自动滚动使焦点行可见；最后一行可以贴屏幕底被裁掉（与原版一致）。"""
        rows = self._panel_rows()
        bottom = self.height()
        sel = self._selectable_indices(rows)
        focus_row = -1
        if sel:
            focus_row = sel[max(0, min(self.content_index, len(sel) - 1))]
        scroll = max(0, min(self.content_scroll, max(0, len(rows) - 1)))
        if focus_row >= 0 and scroll > focus_row:
            scroll = focus_row
        for _ in range(len(rows) + 2):
            y = top
            visible = {}
            for i in range(scroll, len(rows)):
                rh = header_h if rows[i].get("kind") in ("header", "info") else row_h
                if y >= bottom - T.S(24):
                    break
                visible[i] = QRect(x, y, wt, rh)
                y += rh + gap
            if focus_row < 0 or focus_row in visible or scroll >= focus_row:
                break
            scroll += 1
        self.content_scroll = scroll
        out = []
        y = top
        for i in range(scroll, len(rows)):
            rh = header_h if rows[i].get("kind") in ("header", "info") else row_h
            if y >= bottom:
                break
            out.append((rows[i], QRect(x, y, wt, rh)))
            y += rh + gap
        return out

    def _draw_content(self, p, w, panel_top):
        x, wt, top_off, row_h, gap = self._content_geom()
        rows = self._layout_rows(x, wt, panel_top + top_off, T.S(HEADER_H), row_h, gap)
        focused = self.zone == "content"
        all_rows = self._panel_rows()
        if self.panel in ("audio", "speed") and rows:
            # 居中列表：先画一块圆角深色面板（原版是叠在视频上的半透明面板）
            pad = T.S(8)
            top_r = rows[0][1].top() - pad
            bottom_r = min(self.height(), rows[-1][1].bottom() + pad)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(20, 22, 26))
            p.drawRoundedRect(QRectF(x - pad, top_r, wt + 2 * pad, max(T.S(20), bottom_r - top_r)),
                              T.S(16), T.S(16))
        if self.panel == "quality":
            text_off, check_off = T.S(94), T.S(45)    # 文字 glyph x=409@720，行框 x=346
        elif self.panel == "audio":
            text_off, check_off = T.S(45), T.S(36)
        elif self.panel == "speed":
            text_off, check_off = T.S(90), T.S(49)
        elif self.panel == "subtitle":
            text_off, check_off = T.S(90), T.S(48)
        else:
            text_off, check_off = T.S(90), T.S(51)
        base = self.content_scroll
        for idx in range(len(rows)):
            row, r = rows[idx]
            kind = row.get("kind")
            if kind in ("header", "info"):
                draw_text(p, QRect(r.left() + T.S(6), r.top(), r.width(), r.height()),
                          row.get("text", ""), T.F_normal(26),
                          T.TEXT_DIM if kind == "header" else T.TEXT_FAINT)
                continue
            this_sel = sum(1 for rr in all_rows[:base + idx]
                           if rr.get("kind") in ("option", "entry"))
            is_focused = focused and this_sel == self.content_index
            self._draw_option_row(p, row, r, is_focused, text_off, check_off)

    def _draw_option_row(self, p, row, r, focused, text_off=None, check_off=None):
        if focused:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(246, 247, 249))
            p.drawRoundedRect(QRectF(r), T.S(10), T.S(10))
            fg = QColor(20, 22, 26)
            fg_dim = QColor(90, 95, 104)
        else:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(38, 42, 49) if row.get("current") else QColor(25, 27, 32))
            p.drawRoundedRect(QRectF(r), T.S(10), T.S(10))
            fg = T.TEXT
            fg_dim = T.TEXT_FAINT
        tx = r.left() + (text_off if text_off is not None else T.S(84))
        co = check_off if check_off is not None else T.S(36)
        if row.get("checked"):
            draw_text(p, QRect(r.left() + co - T.S(14), r.top(), T.S(34), r.height()), "✓",
                      T.F_medium(28), fg)
        draw_text(p, QRect(tx, r.top(), r.width() - T.S(360), r.height()),
                  row.get("text", ""), T.F_medium(28), fg)
        if row.get("desc"):
            draw_text(p, QRect(r.right() - T.S(360), r.top(), T.S(336), r.height()),
                      row["desc"], T.F_normal(23), fg_dim, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if row.get("kind") == "entry":
            if row.get("value"):
                draw_text(p, QRect(r.right() - T.S(300), r.top(), T.S(230), r.height()),
                          row["value"], T.F_normal(23), fg_dim,
                          Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            draw_text(p, QRect(r.right() - T.S(56), r.top(), T.S(36), r.height()), "›",
                      T.F_normal(28), fg_dim, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

    def _draw_advanced(self, p, w, panel_top):
        # 左侧子栏：图像显示 / 声道 / 音频直通
        rail_x = T.S(S_X)
        rail_w = T.S(TAB_W)
        for i, (_k, label, icon) in enumerate(ADV_TABS):
            r = QRect(rail_x, panel_top + T.S(TAB_PAD) + i * (T.S(TAB_H) + T.S(TAB_GAP)),
                      rail_w, T.S(TAB_H))
            selected = (i == self.adv_tab)
            focused = (self.zone == "content") and (self.adv_zone == "rail") and selected
            if focused:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(246, 247, 249))
                fg = QColor(20, 22, 26)
                icon_color = fg
            else:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(25, 27, 32))
                fg = QColor(T.ACCENT) if selected else T.TEXT_DIM
                icon_color = fg
            p.drawRoundedRect(QRectF(r), T.S(10), T.S(10))
            icon_rect = QRect(r.left() + T.S(24), r.center().y() - T.S(20), T.S(40), T.S(40))
            draw_ui_icon(p, icon, icon_rect, icon_color, T.raw(2.2))
            draw_text(p, QRect(icon_rect.right() + T.S(16), r.top(), r.width() - T.S(90), r.height()),
                      label, T.F_medium(28), fg)
        # 右侧：说明文字 + 选项列表
        ox = T.S(S_X + ADV_X_OFF)
        ow = T.S(S_W - ADV_X_OFF)
        rows = self._adv_rows()
        desc = [r for r in rows if r.get("kind") == "info"]
        if desc:
            draw_paragraph(p, QRect(ox, panel_top + T.S(TAB_PAD), ow, T.S(140)),
                           desc[0].get("text", ""), T.F_normal(24), T.TEXT_DIM)
        opts_top = panel_top + T.S(154) if desc else panel_top + T.S(TAB_PAD)
        sel_rows = [r for r in rows if r.get("kind") in ("option", "entry")]
        focused = (self.zone == "content") and (self.adv_zone == "opts")
        for i, row in enumerate(sel_rows):
            r = QRect(ox, opts_top + i * (T.S(ROW_H) + T.S(ROW_GAP)), ow, T.S(ROW_H))
            if r.bottom() > self.height() - T.S(10):
                break
            self._draw_option_row(p, row, r, focused and i == self.adv_index[self.adv_tab],
                                  T.S(68), T.S(48))

    def _draw_episodes_panel(self, p, w, panel_top):
        # 「共 N」+ 右上角视图切换图标（原版 (27,455) 与 (1185,451)-(1251,484)@720）
        draw_text(p, QRect(T.S(40), panel_top + T.S(20), T.S(500), T.S(40)),
                  "共 %d" % len(self.episodes), T.F_normal(28), T.TEXT_DIM)
        iy = panel_top + T.S(16)
        isz = T.S(48)
        draw_ui_icon(p, "monitor", QRect(w - T.S(143), iy, isz, isz), T.TEXT, T.raw(2.2))
        draw_ui_icon(p, "list", QRect(w - T.S(92), iy, isz, isz), T.TEXT_DIM, T.raw(2.2))
        if not self.episodes:
            draw_text(p, QRect(T.S(40), panel_top + T.S(120), w - T.S(80), T.S(60)),
                      "正在加载剧集…", T.F_normal(26), T.TEXT_DIM)
            return
        visible = self._ep_visible_count()
        cw = T.S(EP_CARD_W)
        ch = T.S(EP_CARD_H)
        step = cw + T.S(EP_CARD_GAP)
        x0 = T.S(EP_X0)
        y0 = panel_top + T.S(98)
        focused = (self.zone == "content")
        for j in range(visible):
            idx = self.ep_scroll + j
            if idx >= len(self.episodes):
                break
            ep = self.episodes[idx]
            r = QRect(x0 + j * step, y0, cw, ch)
            is_focused = focused and idx == self.ep_focus
            self._draw_episode_card(p, ep, r, is_focused, idx + 1)
            cap_color = QColor(T.ACCENT) if idx == self.episode_index else T.TEXT
            draw_text(p, QRect(r.left(), r.bottom() + T.S(20), cw + T.S(40), T.S(40)),
                      "%d.%s" % (idx + 1, getattr(ep, "title", "") or ("第 %d 集" % (idx + 1))),
                      T.F_medium(28), cap_color)
            dur = int(getattr(ep, "duration", 0) or 0)
            if dur:
                cur_ep = (idx == self.episode_index)
                draw_text(p, QRect(r.left(), r.bottom() + T.S(56), cw + T.S(40), T.S(36)),
                          fmt_time_meta(dur), T.F_normal(24),
                          QColor("#8fa4ff") if cur_ep else T.TEXT_FAINT)

    # ---- 在线选集：数字方块 ----
    def _draw_episode_card(self, p, ep, r, focused, num):
        p.save()
        try:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(30, 33, 39))
            p.drawRoundedRect(QRectF(r), T.S(8), T.S(8))
            pm = self._episode_thumb(ep)
            if pm is not None and not pm.isNull():
                scaled = pm.scaled(r.width(), r.height(), Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                   Qt.TransformationMode.SmoothTransformation)
                sx = max(0, (scaled.width() - r.width()) // 2)
                sy = max(0, (scaled.height() - r.height()) // 2)
                p.setClipRect(r)
                p.drawPixmap(r, scaled, QRect(sx, sy, r.width(), r.height()))
                p.setClipping(False)
            else:
                draw_text(p, r, "第 %d 集" % num, T.F_medium(28), T.TEXT_DIM,
                          Qt.AlignmentFlag.AlignCenter)
            # 右下角音量图标（原版缩略图右下角）
            ic = T.S(38)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 150))
            p.drawEllipse(QRectF(r.right() - ic - T.S(10), r.bottom() - ic - T.S(10), ic, ic))
            draw_ui_icon(p, "volume", QRect(r.right() - ic - T.S(10) + T.S(8),
                                            r.bottom() - ic - T.S(10) + T.S(8),
                                            ic - T.S(16), ic - T.S(16)), QColor(235, 237, 240),
                         T.raw(1.8))
            # 当前播放集：缩略图底部紫色进度条
            try:
                is_current = (self.episode_index == num - 1 and self.episode_index >= 0)
                if is_current and self.episode_index >= 0:
                    ratio = 0.0
                    if self.duration > 0:
                        ratio = max(0.0, min(1.0, self.position / self.duration))
                    elif int(getattr(ep, "duration", 0) or 0) > 0:
                        ratio = max(0.0, min(1.0, float(int(getattr(ep, "ts", 0) or 0)) /
                                                float(int(getattr(ep, "duration") or 1))))
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(QColor(30, 30, 34))
                    p.drawRect(QRectF(r.left(), r.bottom() - T.S(6), r.width(), T.S(6)))
                    p.setBrush(QColor("#6C5CE7"))
                    p.drawRect(QRectF(r.left(), r.bottom() - T.S(6), r.width() * ratio, T.S(6)))
            except Exception:
                pass
            if focused:
                p.setPen(QPen(QColor(255, 255, 255), T.raw(3.0)))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRoundedRect(QRectF(r).adjusted(1, 1, -1, -1), T.S(8), T.S(8))
        except Exception:
            pass
        p.restore()

    def _episode_thumb(self, ep):
        try:
            if getattr(ep, "poster", "") or getattr(ep, "poster_list", None):
                url = self.ctx.provider.poster_url(ep, 400)
            elif getattr(ep, "backdrops", ""):
                url = self.ctx.provider.backdrop_url(ep, 400)
            else:
                return None
            return self.ctx.images.get(url, self._on_thumb_loaded)
        except Exception:
            return None

    def _on_thumb_loaded(self, url, pm):
        try:
            if self.panel == "episodes" and self.osd_visible:
                self.osd.update()
        except Exception:
            pass

    def pointer_click(self, pos) -> bool:
        """统一鼠标点击：OSD 按钮、进度条与视频中央暂停。"""
        if self.panel:
            return True
        if self.osd_visible:
            labels = self._button_list()
            for i, (key, _label) in enumerate(labels):
                if self._cap_rect(i).contains(pos):
                    self.zone = "buttons"
                    self.osd_index = i
                    self._activate_button(key)
                    self.osd.update()
                    return True
            by = self.height() - T.S(BAR_CY_OFF)
            if abs(pos.y() - by) <= T.S(42) and self.duration > 0:
                bx = T.S(MARGIN)
                bw = max(1, self.width() - 2 * T.S(MARGIN))
                ratio = max(0.0, min(1.0, (pos.x() - bx) / float(bw)))
                delta = ratio * float(self.duration) - float(self.position or 0.0)
                if abs(delta) > 0.5:
                    self._seek(delta)
                return True
        self._toggle_pause()
        self.show_osd(True)
        return True

    # ---------------- 页面绘制 ----------------
    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self.video.setGeometry(self.rect())
        self._layout_osd()
        for box in (self.pause_box, self.toast_box, self.info_box):
            try:
                box.update()
            except Exception:
                pass

    def paintEvent(self, ev):
        p = QPainter(self)
        try:
            p.fillRect(self.rect(), QColor("#000000"))
            w, h = self.width(), self.height()
            if self.loading:
                hint = "正在准备播放（正在等在线线路就绪，可能要十几秒）…"
                draw_text(p, QRect(0, int(h / 2) - T.S(40), w, T.S(60)),
                          hint, T.F_medium(28), T.TEXT,
                          Qt.AlignmentFlag.AlignCenter)
            elif self.error_text:
                draw_text(p, QRect(0, int(h / 2) - T.S(70), w, T.S(70)), self.error_text,
                          T.F_medium(26), T.TEXT, Qt.AlignmentFlag.AlignCenter)
                if self.failed and self.osd_visible:
                    draw_text(p, QRect(0, int(h / 2) + T.S(10), w, T.S(46)),
                              "按 OK 重试 · 左右选择 · 返回 关闭", T.F_normal(21), T.TEXT_DIM,
                              Qt.AlignmentFlag.AlignCenter)
            elif self._switching:
                draw_text(p, QRect(0, int(h / 2) - T.S(40), w, T.S(60)),
                          "正在切换%s…" % (self._switch_label or "播放"), T.F_medium(26), T.TEXT,
                          Qt.AlignmentFlag.AlignCenter)
        except Exception:
            pass
        p.end()
