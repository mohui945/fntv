"""歌词控件：LRC 解析、作词/作曲等元信息、当前行高亮与平滑滚动。

播放页持有本控件，只做三件事：
    view.set_lyrics(doc.content, doc.offset_ms)   # 切歌 / 歌词拉取完成后
    view.set_message("歌词加载中…")                # 加载中 / 失败提示
    view.set_position(pos_sec)                    # 每次 positionChanged

说明：
  * 时间轴解析统一走 ui/lrc.py 的 parse_lrc() / current_index()，本文件不重复实现；
  * LRC 里的「作词 / 作曲 / 编曲 …」署名行（含 [00:00] 打头的）会被抽出来，
    固定在顶部以浅灰小字显示，并从滚动歌词里剔除，避免同一条出现两次；
  * 没有可用歌词时显示「纯音乐，请欣赏」；
  * 当前行白色大字，相邻行灰色，更远的行更淡；换行/滚动全部按 T.S() / T.F() 缩放。
"""
from __future__ import annotations

import re

from PyQt6.QtCore import QEasingCurve, QRect, Qt, QVariantAnimation
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PyQt6.QtWidgets import QWidget

from ui import theme as T
from ui.lrc import current_index, parse_lrc
from ui.widgets import draw_text

# ---------------- 设计稿尺寸（1920x1080，全部经 T.S()/T.F() 缩放） ----------------
CUR_F = 46            # 当前行字号
NORMAL_F = 34         # 其它行字号
CREDIT_F = 26         # 署名行（作词/作曲…）字号
CUR_LINE_H = 96       # 当前行行高
NORMAL_LINE_H = 58    # 普通行行高
CREDIT_LINE_H = 40    # 署名行行高
PAD_X = 4             # 左右内边距
PAD_Y = 26            # 歌词首尾留白
NO_LYRIC_TEXT = "纯音乐，请欣赏"

_TIME_TAG = re.compile(r"\[\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?\]")
_TIME_TAG_ONE = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")
_META_TAG = re.compile(r"^\[(ti|ar|al|by|offset|length|re|ve):(.*)\]$", re.IGNORECASE)
# 常见 LRC 署名行：「作词 : 黄贯中」「作曲：雷颂德」「编曲 : Beyond」
_CREDIT_RE = re.compile(
    r"^\s*(作词|作曲|编曲|编曲采样|采样|原曲|改编|词曲|制作人|制作|监制|混音|母带|录音|出品|发行|"
    r"和声|吉他|贝斯|键盘|弦乐|OP|SP|ISRC|统筹|企划|营销|策划|设计|后期|词|曲)\s*[:：]",
    re.IGNORECASE)


# ---------------- 文本折行 ----------------
def _cut_index(text: str, fm: QFontMetrics, max_w: int) -> int:
    """返回 text 从左侧起能放进 max_w 的最长前缀长度（至少 1 个字符）。"""
    cut = len(text)
    while cut > 1 and fm.horizontalAdvance(text[:cut]) > max_w:
        cut -= 1
    return max(1, cut)


def _wrap_chars(text: str, fm: QFontMetrics, max_w: int) -> list:
    """CJK / 无空格文本：逐字累加折行。"""
    lines = []
    cur = ""
    for ch in text:
        if not cur or fm.horizontalAdvance(cur + ch) <= max_w:
            cur += ch
            continue
        cut = _cut_index(cur, fm, max_w)
        lines.append(cur[:cut])
        cur = cur[cut:] + ch
    if cur:
        lines.append(cur)
    return lines or [text]


def _wrap_words(text: str, fm: QFontMetrics, max_w: int) -> list:
    """带空格（含中英混排）的文本：按词断，单超长词再按字符断。"""
    lines = []
    cur = ""
    for word in text.split(" "):
        if not word:
            continue
        cand = (cur + " " + word) if cur else word
        if fm.horizontalAdvance(cand) <= max_w:
            cur = cand
            continue
        if cur:
            lines.append(cur)
            cur = ""
        while fm.horizontalAdvance(word) > max_w and len(word) > 1:
            cut = _cut_index(word, fm, max_w)
            lines.append(word[:cut])
            word = word[cut:]
        cur = word
    if cur:
        lines.append(cur)
    return lines or [text]


def _wrap_text(text: str, fm: QFontMetrics, max_w: int) -> list:
    """按像素宽度折行：有空格按词断，CJK / 超长词按字符断。"""
    if not text:
        return [""]
    if fm.horizontalAdvance(text) <= max_w:
        return [text]
    if " " in text:
        return _wrap_words(text, fm, max_w)
    return _wrap_chars(text, fm, max_w)


# ---------------- 署名行抽取 ----------------
def _tag_seconds(tag_text: str):
    m = _TIME_TAG_ONE.search(tag_text or "")
    if not m:
        return None
    frac = m.group(3) or "0"
    return int(m.group(1)) * 60 + int(m.group(2)) + int(frac) / (10 ** len(frac))


def _is_credit(text: str) -> bool:
    # 署名行常带一长串人名/公司（如「编曲 : A@B/C@D」），上限放到 80 字符，
    # 但仍要求以「作词/作曲/编曲…」开头，避免把正常歌词误判成署名。
    return bool(text) and len(text) <= 80 and _CREDIT_RE.search(text) is not None


def _extract_credits(content: str) -> list:
    """抽取署名行：未打时间戳的，以及开头 20 秒内的（服务器 LRC 常这么写）。"""
    out = []
    seen = set()
    for raw in (content or "").splitlines():
        s = raw.strip()
        if not s or _META_TAG.match(s):
            continue
        text = _TIME_TAG.sub("", s).strip()
        if not _is_credit(text):
            continue
        sec = _tag_seconds(s)
        if sec is not None and sec > 20.0:
            continue
        key = text.replace("：", ":")
        if key in seen:
            continue
        seen.add(key)
        out.append(text)
        if len(out) >= 3:
            break
    return out


def _fade(color: QColor, alpha: int) -> QColor:
    c = QColor(color)
    c.setAlpha(alpha)
    return c


class LyricView(QWidget):
    """歌词显示控件（无焦点、不处理按键，绘制与滚动全自管理）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        # 本控件每帧都会用播放页底色铺满自己这块（见 paintEvent 第 0 步），
        # 所以对 Qt 声明「这块像素我自己全包了」：父页面不必再为歌词区重画一遍
        # 4K 背景，滚动时省掉整块背景的重复绘制。
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setAutoFillBackground(False)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self._lines = []            # [(秒, 文本)]
        self._credits = []          # 固定的署名行文本
        self._message = ""          # 无歌词时的提示
        self._offset = 0.0          # LRC offset（秒）
        self._pos = 0.0
        self._cur = -1
        self._rows = []             # [[文本, 是否当前行, 行高, 对应歌词下标]]
        self._row_of_line = []      # 歌词下标 -> 首行 row 下标
        self._content_h = 0
        self._area_top = 0
        self._area_h = 0
        self._max_scroll = 0.0
        self._scroll = 0.0
        self._target = 0.0

        self._f_cur = T.F(CUR_F, QFont.Weight.DemiBold)
        self._f_norm = T.F(NORMAL_F, QFont.Weight.Normal)
        self._f_credit = T.F(CREDIT_F, QFont.Weight.Normal)
        self._fm_cur = QFontMetrics(self._f_cur)
        self._fm_norm = QFontMetrics(self._f_norm)

        # 底色来源：播放页把自己的「模糊封面 + 压暗」背景按本控件区域的切片交进来。
        # 本控件只画文字、不铺底，必须每帧用同一张底图铺满自己这块像素，
        # 否则滚动动画每帧都叠在上一帧的字上（同一行出现两次、看着一直闪）。
        self._backdrop = None       # 可调用对象 -> QPixmap（尺寸 = 本控件大小）

        self._anim = QVariantAnimation(self)
        self._anim.setDuration(320)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_scroll_anim)

    def set_backdrop(self, provider):
        """接入底色提供者：provider() 返回一张与本控件同尺寸的 QPixmap（无可用底图返回 None）。"""
        self._backdrop = provider
        self.update()

    # ---------------- 对外接口 ----------------
    def set_lyrics(self, content: str, offset_ms: int = 0):
        """喂入一首歌的 LRC 全文（空字符串=无歌词）。"""
        content = content or ""
        self._offset = float(offset_ms or 0) / 1000.0
        self._credits = _extract_credits(content)
        lines = parse_lrc(content)
        if self._credits:
            lines = [ln for ln in lines if not (ln[0] <= 20.0 and _is_credit(ln[1]))]
        self._lines = lines
        self._message = "" if lines else NO_LYRIC_TEXT
        self._cur = -1
        self._pos = 0.0
        self._scroll = 0.0
        self._target = 0.0
        self._anim.stop()
        self._rebuild()
        self.update()

    def set_message(self, text: str):
        """无歌词/加载中/失败提示（清空歌词内容）。"""
        self._lines = []
        self._credits = []
        self._message = text or ""
        self._cur = -1
        self._scroll = 0.0
        self._target = 0.0
        self._anim.stop()
        self._rebuild()
        self.update()

    def clear(self):
        self.set_message("")

    def set_position(self, position: float):
        """播放进度推进（秒）：跨行时高亮 + 平滑滚动。"""
        self._pos = max(0.0, float(position or 0.0))
        if not self._lines:
            return
        idx = current_index(self._lines, self._pos + self._offset)
        if idx == self._cur:
            return
        self._cur = idx
        # 当前行字号不同（行高变化），需要重排后再滚动
        self._rebuild()

    def has_lyrics(self) -> bool:
        return bool(self._lines)

    def on_screen_resized(self):
        """屏幕尺寸/缩放变化时重排（字体由 T.F 重新计算）。"""
        self._rebuild()

    # ---------------- 布局 ----------------
    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._rebuild()

    def _rebuild(self):
        width = self.width()
        if width <= 0:
            return
        self._f_cur = T.F(CUR_F, QFont.Weight.DemiBold)
        self._f_norm = T.F(NORMAL_F, QFont.Weight.Normal)
        self._f_credit = T.F(CREDIT_F, QFont.Weight.Normal)
        self._fm_cur = QFontMetrics(self._f_cur)
        self._fm_norm = QFontMetrics(self._f_norm)
        pad_x = T.S(PAD_X)
        pad_y = T.S(PAD_Y)

        # 顶部固定署名行占位
        credit_h = 0
        if self._credits:
            credit_h = len(self._credits) * T.S(CREDIT_LINE_H) + T.S(16)
        self._area_top = credit_h
        self._area_h = max(0, self.height() - credit_h)

        max_w = max(T.S(40), width - pad_x * 2)
        rows = []
        row_of_line = []
        for i, _sec in enumerate(self._lines):
            text = self._lines[i][1]
            is_cur = (i == self._cur)
            fm = self._fm_cur if is_cur else self._fm_norm
            h_row = T.S(CUR_LINE_H if is_cur else NORMAL_LINE_H)
            row_of_line.append(len(rows))
            for seg in _wrap_text(text, fm, max_w):
                rows.append([seg, is_cur, h_row, i])
        self._rows = rows
        self._row_of_line = row_of_line
        self._content_h = sum(r[2] for r in rows) + pad_y * 2
        self._max_scroll = max(0.0, float(self._content_h - self._area_h))
        self._update_target(animate=self._cur >= 0 and self.isVisible())
        self.update()

    def _target_for_current(self) -> float:
        if self._cur < 0 or not self._rows or self._cur >= len(self._row_of_line):
            return 0.0
        first = self._row_of_line[self._cur]
        block = 0.0
        j = first
        while j < len(self._rows) and self._rows[j][1]:
            block += self._rows[j][2]
            j += 1
        y = T.S(PAD_Y) + sum(r[2] for r in self._rows[:first])
        target = y + block / 2.0 - self._area_h / 2.0
        return max(0.0, min(self._max_scroll, target))

    def _update_target(self, animate: bool):
        target = self._target_for_current()
        if not animate or abs(target - self._scroll) < 0.5:
            self._anim.stop()
            self._target = self._scroll = target
            return
        self._target = target
        self._anim.stop()
        self._anim.setStartValue(float(self._scroll))
        self._anim.setEndValue(float(target))
        self._anim.start()

    def _on_scroll_anim(self, value):
        self._scroll = float(value)
        self.update()

    # ---------------- 绘制 ----------------
    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        # 0) 先把自己这块像素铺成播放页的底色：控件设了 WA_NoSystemBackground，
        #    不铺底就等于「画在本帧之前的老像素上」，滚动/换行时旧字会留在原地。
        pm = self._backdrop() if self._backdrop is not None else None
        if pm is not None and not pm.isNull():
            p.drawPixmap(0, 0, pm)
        else:
            p.fillRect(self.rect(), T.BG)

        width = self.width()
        pad_x = T.S(PAD_X)

        # 1) 顶部固定署名行（作词/作曲/编曲…）
        if self._credits:
            y = T.S(4)
            for text in self._credits:
                draw_text(p, QRect(pad_x, y, width - pad_x * 2, T.S(CREDIT_LINE_H)),
                          text, self._f_credit, _fade(T.TEXT_FAINT, 235))
                y += T.S(CREDIT_LINE_H)

        area = QRect(0, int(self._area_top), width, int(self._area_h))
        if self._area_h <= 0:
            p.end()
            return

        if not self._lines:
            # 2) 无歌词：居中提示
            if self._message:
                msg_rect = QRect(pad_x, area.top(), width - pad_x * 2, area.height())
                draw_text(p, msg_rect, self._message, T.F(44, QFont.Weight.Medium),
                          T.TEXT, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            p.end()
            return

        # 3) 滚动歌词
        p.setClipRect(area)
        y = float(area.top() + T.S(PAD_Y)) - self._scroll
        edge = T.S(56)
        for text, is_cur, h_row, line_idx in self._rows:
            row_bottom = y + h_row
            if row_bottom < area.top() - T.S(8):
                y += h_row
                continue
            if y > area.bottom() + T.S(8):
                break
            if is_cur:
                color = T.TEXT
                font = self._f_cur
            else:
                dist = abs(line_idx - self._cur) if self._cur >= 0 else 99
                if dist == 1:
                    color = _fade(T.TEXT_DIM, 245)
                elif dist <= 3:
                    color = _fade(T.TEXT_DIM, 190)
                else:
                    color = _fade(T.TEXT_FAINT, 170)
                font = self._f_norm
            # 上下边缘渐隐，避免歌词硬切（当前行不做渐隐，保证高亮行完整）
            fade = 1.0
            if not is_cur:
                if area.top() > 0:
                    fade = min(fade, (y - area.top()) / float(edge) if edge else 1.0)
                if area.height() > edge:
                    fade = min(fade, (area.bottom() - row_bottom) / float(edge))
            p.setOpacity(max(0.12, min(1.0, fade)))
            draw_text(p, QRect(pad_x, int(y), width - pad_x * 2, int(h_row)),
                      text, font, color, elide=False)
            y += h_row
        p.setOpacity(1.0)
        p.setClipping(False)
        p.end()

