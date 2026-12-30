"""搜索页：对齐 Android 飞牛TV 原版（参考 artifacts/shots/r3-52..57-search*.png）。

原版实测（1280x720 截图按 1.5 折算到 1920x1080 设计稿）：
  * 左上胶囊输入框（放大镜 + 占位「首字母 或 关键字」）：x98 y98 519x87，全圆角；
  * 输入框下方一行「清空 / 退格」两个按钮（图标 + 文字，聚焦时白色胶囊底 + 深色字），
    两个按钮正好铺满 519 宽（各 252 + 间距 15）：「清空」中心对齐键盘第 2 列、
    「退格」中心对齐第 5 列；
  * 左侧 6x6 自绘键盘：A-F / G-L / M-R / S-X / Y-Z1-4 / 5-0，单元 81px、间距 6.6px；
    聚焦键 = 白色圆角方块 + 深色字，未聚焦只画字母（原版没有键底色）；
  * 键盘下方「系统键盘」宽胶囊按钮（519x86，底色 #23242b + 灰字）；
  * 右侧结果区：「共 N 个结果」标题（x696 y96）+ 4 列 PosterCard 网格（卡宽 253、
    列距 38、行距 50，卡片区从 y196 起，可纵向滚动）；未输入关键词时右区只居中显示
    一个空态图标（原版就是这样，没有任何文案）；
  * 结果里影片与演职人员（type=Person）混排在同一个 4 列网格里（同原版 r3-55）：
    Person 用头像 + 「共 N 个作品」，因后端 item/<guid> 不支持 Person，OK 时给 toast。

交互：边输边搜（300ms 防抖，无搜索按钮）；方向键选键位 / OK 输入，键盘最右列再向右
或结果网格左侧再向左可互相跳转；返回键退出搜索页。provider.search 支持拼音首字母
（cfq → 长风起、shwj → 生化危机）。
"""
from __future__ import annotations

import traceback

from PyQt6.QtCore import QEasingCurve, QRect, QRectF, Qt, QTimer, QVariantAnimation
from PyQt6.QtGui import QColor, QFontMetrics, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import QWidget

from ui import async_bg, theme as T
from ui.pages.base import Page
from ui.widgets import PosterCard, draw_icon, draw_text


# ---------------------------------------------------------------- 设计稿尺寸（1920x1080）
MARGIN_X = 98              # 左侧内容起点
CAP_TOP = 98               # 胶囊输入框
CAP_W = 519
CAP_H = 87
CAP_ICON = 44              # 放大镜
CAP_ICON_X = 42            # 放大镜相对胶囊左边
CAP_TEXT_X = 122           # 文字相对胶囊左边

CLEAR_TOP = 222            # 清空/退格行
CLEAR_H = 69
CLEAR_W = 252
CLEAR_GAP = 15

KB_TOP = 326               # 6x6 键盘
KEY_SIZE = 81
KEY_GAP = 6.6
KB_W = KEY_SIZE * 6 + KEY_GAP * 5           # 519

SYS_TOP = 897              # 「系统键盘」宽按钮
SYS_H = 86

RES_X = 696                # 右侧结果区
RIGHT_MARGIN = 94
HEADER_Y = 92
HEADER_H = 54
GRID_TOP = 196
GRID_COLUMNS = 4
CARD_W = 253
GRID_GAP_X = 38
GRID_GAP_Y = 50

MAX_KEYWORD = 32

# 只有这些类型能进详情/播放；Person 单独成卡（不可进入）
MEDIA_TYPES = {"Movie", "TV", "Episode", "Season", "Video", "Directory", "LiveChannel"}

# 剧本键盘字符行（与原版 r3-52 完全一致）
KEY_ROWS = (
    ("A", "B", "C", "D", "E", "F"),
    ("G", "H", "I", "J", "K", "L"),
    ("M", "N", "O", "P", "Q", "R"),
    ("S", "T", "U", "V", "W", "X"),
    ("Y", "Z", "1", "2", "3", "4"),
    ("5", "6", "7", "8", "9", "0"),
)

# 原版取色（#23242b 胶囊/按钮底、#14161a 白底深字）
CAP_BG = QColor("#23242b")
TEXT_ON_WHITE = QColor("#14161a")
ICON_GRAY = QColor("#b9bcc4")
DIM_TEXT = QColor("#a4a8b0")
EMPTY_CARD = QColor("#3f4247")
EMPTY_BACK = QColor("#34363c")
EMPTY_INNER = QColor("#2b2d32")
EMPTY_TRI = QColor("#3a3d43")
EMPTY_ARC = QColor(150, 154, 160, 210)
TOAST_BG = QColor(20, 22, 26, 232)

# 字号（设计稿 px）
F_INPUT = 33
F_PLACEHOLDER = 32
F_KEY = 47
F_CLEAR = 29
F_SYS = 30
F_HEADER = 36


# ---------------------------------------------------------------- 图标（原版为细线图标）
def draw_trash_icon(p: QPainter, rect: QRect, color: QColor, thickness: float):
    """垃圾桶（清空）：桶身圆角矩形 + 顶盖横线 + 提手 + 桶内两条竖线。"""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(color)
    pen.setWidthF(thickness)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    r = QRectF(rect)
    body = QRectF(r.left() + r.width() * 0.17, r.top() + r.height() * 0.30,
                  r.width() * 0.66, r.height() * 0.60)
    p.drawRoundedRect(body, r.width() * 0.12, r.width() * 0.12)
    p.drawLine(int(r.left() + r.width() * 0.06), int(r.top() + r.height() * 0.26),
               int(r.right() - r.width() * 0.06), int(r.top() + r.height() * 0.26))
    handle = QRectF(r.center().x() - r.width() * 0.19, r.top() + r.height() * 0.09,
                    r.width() * 0.38, r.height() * 0.17)
    p.drawRoundedRect(handle, handle.height() * 0.6, handle.height() * 0.6)
    for fx in (0.42, 0.58):
        p.drawLine(int(r.left() + r.width() * fx), int(r.top() + r.height() * 0.42),
                   int(r.left() + r.width() * fx), int(r.top() + r.height() * 0.76))
    p.restore()


def draw_backspace_icon(p: QPainter, rect: QRect, color: QColor, thickness: float):
    """退格：左尖右方的标签形轮廓 + 中间 ✕。"""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(color)
    pen.setWidthF(thickness)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    r = QRectF(rect)
    tip = r.left() + r.width() * 0.02
    shoulder = r.left() + r.width() * 0.40
    right = r.right() - r.width() * 0.04
    top = r.top() + r.height() * 0.12
    bottom = r.bottom() - r.height() * 0.12
    path = QPainterPath()
    path.moveTo(tip, r.center().y())
    path.lineTo(shoulder, top)
    path.lineTo(right, top)
    path.lineTo(right, bottom)
    path.lineTo(shoulder, bottom)
    path.closeSubpath()
    p.drawPath(path)
    cx = (shoulder + right) / 2
    cy = r.center().y()
    hx = r.width() * 0.13
    hy = r.height() * 0.16
    p.drawLine(int(cx - hx), int(cy - hy), int(cx + hx), int(cy + hy))
    p.drawLine(int(cx - hx), int(cy + hy), int(cx + hx), int(cy - hy))
    p.restore()


def draw_empty_icon(p: QPainter, cx: int, cy: int):
    """右侧空态图标：堆叠的影视卡 + 播放窗 + 右下角高光弧（对齐原版 r3-52）。

    原版实测（1280 截图 x787..894 / y358..448 → 设计约 160x135）：
    前排卡 129x120，后排卡向右下各错开 18/12；播放窗 66x45；右下角一道浅色弧线。
    """
    fw, fh = T.S(129), T.S(120)
    radius = T.S(9)
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setPen(Qt.PenStyle.NoPen)
    # 后排卡（右下偏移，右侧和底部各露出窄条）
    back = QRectF(cx - fw / 2 + T.S(11), cy - fh / 2 + T.S(8), fw, fh)
    p.setBrush(EMPTY_BACK)
    p.drawRoundedRect(back, radius, radius)
    # 前排卡
    front = QRectF(cx - fw / 2 - T.S(4), cy - fh / 2 - T.S(2), fw, fh)
    p.setBrush(EMPTY_CARD)
    p.drawRoundedRect(front, radius, radius)
    # 内层播放窗（略偏右）
    iw, ih = T.S(66), T.S(45)
    inner = QRectF(front.center().x() - iw / 2 + T.S(9), cy - ih / 2, iw, ih)
    p.setBrush(EMPTY_INNER)
    p.drawRoundedRect(inner, T.S(14), T.S(14))
    # 播放三角
    tri = QPainterPath()
    tcx, tcy = inner.center().x(), inner.center().y()
    tri.moveTo(tcx - T.S(6), tcy - T.S(9))
    tri.lineTo(tcx + T.S(10), tcy)
    tri.lineTo(tcx - T.S(6), tcy + T.S(9))
    tri.closeSubpath()
    p.setBrush(EMPTY_TRI)
    p.drawPath(tri)
    # 右下高光弧：从前排卡底部下方扫到后排卡右下角
    pen = QPen(EMPTY_ARC)
    pen.setWidthF(max(1.4, T.raw(2.2)))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    arc = QPainterPath()
    arc.moveTo(front.left() + front.width() * 0.52, front.bottom() + T.S(13))
    arc.quadTo(back.right() - T.S(22), front.bottom() + T.S(14),
               back.right(), front.bottom() - T.S(38))
    p.drawPath(arc)
    p.restore()


class Toast(QWidget):
    """轻提示条：覆盖在结果卡之上（页面 paintEvent 会被子控件盖住，所以单独做成子控件）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.text = ""
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.hide()

    def show_text(self, text: str):
        try:
            self.text = text or ""
            if not self.text:
                self.hide()
                return
            fm = QFontMetrics(T.F_normal(24))
            w = fm.horizontalAdvance(self.text) + T.S(64)
            h = T.S(66)
            self.setFixedSize(int(w), int(h))
            self.reposition()
            self.show()
            self.raise_()
            self.update()
        except Exception:
            traceback.print_exc()

    def reposition(self):
        try:
            parent = self.parentWidget()
            if parent is None:
                return
            self.move(int((parent.width() - self.width()) / 2),
                      int(parent.height() - T.S(150)))
        except Exception:
            traceback.print_exc()

    def paintEvent(self, ev):
        try:
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            p.setBrush(TOAST_BG)
            p.setPen(QPen(QColor(255, 255, 255, 36), max(1.0, T.raw(1.4))))
            p.drawRoundedRect(r, r.height() / 2.0, r.height() / 2.0)
            draw_text(p, self.rect(), self.text, T.F_normal(24), T.TEXT,
                      Qt.AlignmentFlag.AlignCenter, elide=False)
            p.end()
        except Exception:
            traceback.print_exc()


class ResultCard(PosterCard):
    """搜索结果卡：沿用 PosterCard 的绘制，但 4 列网格里不做聚焦放大（标题会被裁掉）。"""

    def set_focused(self, v: bool):
        if self._focused == bool(v):
            return
        self._focused = bool(v)
        self.focus_changed.emit(self, self._focused)
        self.update()


class PersonCard(ResultCard):
    """演职人员卡：头像占海报位，下方名字 + 「共 N 个作品」（对齐原版 r3-55/56）。

    没有头像的演员在原版里也是「深灰卡底 + 人像剪影」的占位样式，这里照样画。
    """

    def _meta(self) -> str:
        raw = getattr(self.data, "raw", {}) or {}
        try:
            n = int(raw.get("number_of_item") or 0)
        except (TypeError, ValueError):
            n = 0
        return ("共 %d 个作品" % n) if n else "演职人员"

    def _resolutions(self) -> list:
        return []

    def paint_content(self, p: QPainter):
        try:
            if self._pm is not None and not self._pm.isNull():
                super().paint_content(p)
                return
            w = T.S(self.W)
            h = T.S(self._img_h)
            p.setBrush(QColor("#24222a"))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(QRectF(0, 0, w, h), T.S(8), T.S(8))
            side = T.S(104)
            draw_icon(p, "person",
                      QRect(int(w / 2 - side / 2), int(h * 0.5 - side / 2), side, side),
                      QColor("#3a3940"), max(1.4, T.raw(1.6)))
            draw_text(p, QRect(T.S(2), h + T.S(10), w - T.S(4), T.S(36)),
                      getattr(self.data, "title", ""), T.F_normal(24), T.TEXT,
                      Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)
            meta = self._meta()
            if meta:
                draw_text(p, QRect(T.S(2), h + T.S(44), w - T.S(4), T.S(28)),
                          meta, T.F_normal(20), T.TEXT_DIM,
                          Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)
        except Exception:
            traceback.print_exc()


class SearchPage(Page):
    def __init__(self, app_ctx, parent=None):
        super().__init__(app_ctx, parent)
        # ---- 输入 / 搜索状态 ----
        self.keyword = ""
        self._seq = 0
        self._searching = False
        self._search_error = ""
        self._caret_on = True
        # ---- 提示 toast ----
        self._toast = ""
        self._external_autoplay = False   # 语音命令：搜到第一个媒体后直接播
        self._external_episode = 0        # 语音命令：「播放第 N 集」的集数
        self._external_season = 0         # 语音命令：「第二季」的季数
        self._external_base = ""          # 原始搜索词（季拼进词后失败要退回它）
        self._external_retried = False
        self._external_season_in_title = False
        # ---- 焦点：keyboard 行 0=清空/退格，1..6=字母行，7=系统键盘 ----
        self.focus_area = "keyboard"
        self.kb_row = 1
        self.kb_col = 0
        self._last_letter_col = 0
        # ---- 结果：entries = [("media"|"person", Item)]，卡按该顺序混排 ----
        self.entries = []
        self.cards = []
        self.grid_index = 0
        self.scroll = 0.0
        self.cols = GRID_COLUMNS
        self.col_width = T.S(CARD_W) + T.S(GRID_GAP_X)
        self.row_height = T.S(int(CARD_W * 1.5) + 78) + T.S(GRID_GAP_Y)
        self.content_height = 0
        self.viewport_h = 0

        # 轻提示（系统键盘/演职人员）
        self.toast = Toast(self)
        # 结果卡容器：裁剪滚动出界的卡片（避免下一行在屏幕底被切一半）
        self.grid_host = QWidget(self)
        self.grid_host.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.grid_host.show()

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(300)
        self._debounce.timeout.connect(self._on_debounce)

        self._caret_timer = QTimer(self)
        self._caret_timer.setInterval(520)
        self._caret_timer.timeout.connect(self._on_caret)

        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self._on_toast_timeout)

        self._scroll_anim = QVariantAnimation(self)
        self._scroll_anim.setDuration(180)
        self._scroll_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._scroll_anim.valueChanged.connect(self._on_scroll_anim)

    # ---------------- 生命周期 ----------------
    def start_external_search(self, keyword, autoplay=False, episode=0, season=0):
        """语音/外部入口：不经过虚拟键盘，直接把 query 灌进搜索框。

        不走 _set_keyword 之外的另一套搜索逻辑，避免「语音搜到的」和「手输
        搜到的」结果口径不一致。episode>0 是「直接播第 N 集」，season>0 是
        「第 N 季」。

        季的处理和直觉不同：这套影视库把每一季当成各自一个片条目（标题是
        「庆余年 第二季」），不是同一部里的 season 2。所以季要拼进搜索词，
        搜不到再退回原词、按片内分季去找。
        """
        from core.textnum import cn_num
        self._external_autoplay = bool(autoplay)
        self._external_episode = int(episode or 0)
        self._external_season = int(season or 0)
        self._external_base = str(keyword or "")
        self._external_retried = False
        self._external_season_in_title = False
        sea = int(season or 0)
        if sea > 1 and keyword:
            self._external_season_in_title = True
            keyword = "%s 第%s季" % (keyword, cn_num(sea))
        if keyword and keyword == self.keyword:
            # 词跟上一轮一模一样：_set_keyword 会直接短路返回，语音就成了
            # 「说了没反应」，这里自己再跑一次搜索
            self._external_autoplay = True
            self._run_search()
            return
        self._set_keyword(keyword)

    def activate(self, payload=None):
        try:
            self._caret_on = True
            self._caret_timer.start()
            self._layout_children()
            self.update()
        except Exception:
            traceback.print_exc()

    def deactivate(self):
        try:
            self._caret_timer.stop()
            self._toast_timer.stop()
        except Exception:
            pass

    def on_screen_resized(self):
        self._layout_children()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._layout_children()

    # ---------------- 布局 ----------------
    def _layout_children(self):
        try:
            w, h = self.width(), self.height()
            top = T.S(GRID_TOP)
            host_w = max(T.S(120), w - T.S(RES_X) - T.S(RIGHT_MARGIN))
            host_h = max(T.S(80), h - top - T.S(8))
            self.grid_host.setGeometry(T.S(RES_X), top, host_w, host_h)
            self.viewport_h = host_h
            self._layout_cards()
            if self.toast.isVisible():
                self.toast.reposition()
        except Exception:
            traceback.print_exc()

    def _layout_cards(self):
        try:
            rows = (len(self.cards) + self.cols - 1) // self.cols if self.cards else 0
            self.content_height = rows * self.row_height
            for i, c in enumerate(self.cards):
                r, col = divmod(i, self.cols)
                base = r * self.row_height
                c.setProperty("base_y", base)
                c.move(col * self.col_width, int(base - self.scroll))
        except Exception:
            traceback.print_exc()

    def _on_scroll_anim(self, v):
        try:
            self.scroll = float(v)
            for c in self.cards:
                by = c.property("base_y")
                if by is not None:
                    c.move(c.x(), int(by - self.scroll))
        except Exception:
            traceback.print_exc()

    def _ensure_visible(self):
        try:
            if not self.cards:
                return
            self.grid_index = max(0, min(self.grid_index, len(self.cards) - 1))
            row = self.grid_index // self.cols
            top = row * self.row_height
            bottom = top + T.S(int(CARD_W * 1.5) + 78)
            pad = T.S(10)
            target = self.scroll
            if top - pad < target:
                target = max(0, top - pad)
            elif bottom + pad > target + self.viewport_h:
                target = bottom + pad - self.viewport_h
            target = max(0, min(target, max(0, self.content_height - self.viewport_h)))
            if abs(target - self.scroll) > 1:
                self._scroll_anim.stop()
                self._scroll_anim.setStartValue(float(self.scroll))
                self._scroll_anim.setEndValue(float(target))
                self._scroll_anim.start()
        except Exception:
            traceback.print_exc()

    def pointer_click(self, pos) -> bool:
        """统一鼠标点击：虚拟键盘与右侧结果卡（卡片走通用激活）。"""
        try:
            for i, r in enumerate(self._clear_rects()):
                if r.contains(pos):
                    self.focus_area = "keyboard"
                    self.kb_row, self.kb_col = 0, i
                    self._press_current()
                    return True
            for row in range(1, 7):
                cols = self._row_cols(row)
                for ci in range(cols):
                    if self._key_rect(row, ci).contains(pos):
                        self.focus_area = "keyboard"
                        self.kb_row, self.kb_col = row, ci
                        self._remember_col()
                        self._press_current()
                        return True
            sys_rect = QRect(T.S(MARGIN_X), T.S(SYS_TOP), T.S(KB_W), T.S(SYS_H))
            if sys_rect.contains(pos):
                self.focus_area = "keyboard"
                self.kb_row, self.kb_col = 7, 0
                self._press_current()
                return True
            if self._right_area().contains(pos):
                self.focus_area = "grid"
                self.update()
                return False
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
            if action == "play_pause":
                action = "ok"
            if self.focus_area == "grid":
                return self._handle_grid_key(action)
            return self._handle_keyboard_key(action)
        except Exception:
            traceback.print_exc()
            return True

    def _row_cols(self, row: int) -> int:
        if row == 0:
            return 2
        if row == 7:
            return 1
        return 6

    def _handle_keyboard_key(self, action: str) -> bool:
        if action == "left":
            if self.kb_col > 0:
                self.kb_col -= 1
                self._remember_col()
                self.update()
            return True
        if action == "right":
            if self.kb_col < self._row_cols(self.kb_row) - 1:
                self.kb_col += 1
                self._remember_col()
                self.update()
            elif self.kb_row != 7 and self.cards:
                self._enter_grid_from_keyboard()
            return True
        if action == "up":
            if self.kb_row == 0:
                return True
            if self.kb_row == 1:
                # 字母行 -> 清空/退格行（清空对齐第 2 列，退格对齐第 5 列）
                self.kb_col = 0 if self.kb_col <= 2 else 1
            elif self.kb_row == 7:
                self.kb_col = self._last_letter_col
            self.kb_row -= 1
            self.update()
            return True
        if action == "down":
            if self.kb_row >= 7:
                return True
            old = self.kb_row
            self.kb_row += 1
            if old == 0:
                self.kb_col = 1 if self.kb_col == 0 else 4
            elif self.kb_row == 7:
                self.kb_col = 0
            else:
                self.kb_col = min(self.kb_col, 5)
                self._remember_col()
            self.update()
            return True
        if action == "ok":
            self._press_current()
            return True
        return True

    def _remember_col(self):
        if 1 <= self.kb_row <= 6:
            self._last_letter_col = self.kb_col

    def _enter_grid_from_keyboard(self):
        if not self.cards:
            return
        row = self.kb_row - 1 if 1 <= self.kb_row <= 6 else 0
        col = min(self.kb_col, self.cols - 1) if 1 <= self.kb_row <= 6 else 0
        idx = max(0, min(len(self.cards) - 1, row * self.cols + col))
        self.focus_area = "grid"
        self.grid_index = idx
        self._apply_grid_focus()
        self._ensure_visible()

    def _handle_grid_key(self, action: str) -> bool:
        cols = self.cols
        if action == "left":
            if self.grid_index % cols > 0:
                self.grid_index -= 1
                self._apply_grid_focus()
                self._ensure_visible()
            else:
                self._leave_grid()
            return True
        if action == "right":
            if self.grid_index % cols < cols - 1 and self.grid_index + 1 < len(self.cards):
                self.grid_index += 1
                self._apply_grid_focus()
                self._ensure_visible()
            return True
        if action == "up":
            if self.grid_index - cols >= 0:
                self.grid_index -= cols
                self._apply_grid_focus()
                self._ensure_visible()
            else:
                self._leave_grid()
            return True
        if action == "down":
            if self.grid_index + cols < len(self.cards):
                self.grid_index += cols
                self._apply_grid_focus()
                self._ensure_visible()
            return True
        if action == "ok":
            self._activate_card()
            return True
        return True

    def _apply_grid_focus(self):
        for i, c in enumerate(self.cards):
            c.set_focused(i == self.grid_index)
        self.update()

    def _leave_grid(self):
        self.focus_area = "keyboard"
        row = self.grid_index // self.cols
        self.kb_row = max(1, min(6, row + 1))
        self.kb_col = 5
        self._last_letter_col = 5
        for c in self.cards:
            c.set_focused(False)
        self.update()

    def _activate_card(self):
        if not (0 <= self.grid_index < len(self.entries)):
            return
        kind, item = self.entries[self.grid_index]
        if kind == "person":
            self._show_toast("演职人员详情暂未接入，请搜索影片或剧集")
            return
        if getattr(item, "type", "") == "Episode":
            self.navigate.emit("play", item)
        else:
            self.navigate.emit("detail", item)

    def _on_card_activated(self, card):
        try:
            self.grid_index = self.cards.index(card)
            self._activate_card()
        except (ValueError, AttributeError):
            pass
        except Exception:
            traceback.print_exc()

    def _press_current(self):
        if self.kb_row == 0:
            if self.kb_col == 0:
                self._set_keyword("")
            else:
                self._set_keyword(self.keyword[:-1])
            return
        if self.kb_row == 7:
            self._show_toast("当前环境没有系统输入法，请用屏幕键盘输入")
            return
        try:
            ch = KEY_ROWS[self.kb_row - 1][self.kb_col]
        except IndexError:
            return
        self._set_keyword(self.keyword + ch)

    # ---------------- toast ----------------
    def _show_toast(self, text: str):
        try:
            self._toast = text or ""
            self.toast.show_text(self._toast)
            if self._toast:
                self._toast_timer.start(2600)
        except Exception:
            traceback.print_exc()

    def _on_toast_timeout(self):
        try:
            self._toast = ""
            self.toast.hide()
        except Exception:
            traceback.print_exc()

    # ---------------- 输入 ----------------
    def _set_keyword(self, kw: str):
        try:
            kw = (kw or "").upper()[:MAX_KEYWORD]
            if kw == self.keyword:
                return
            self.keyword = kw
            self._caret_on = True
            self._debounce.stop()
            self._seq += 1
            self._searching = bool(kw)
            self._search_error = ""
            self.entries = []
            self.grid_index = 0
            self.scroll = 0.0
            if self.focus_area != "keyboard":
                self.focus_area = "keyboard"
            self._rebuild_grid()
            self._layout_children()
            self.update()
            if kw:
                self._debounce.start()
        except Exception:
            traceback.print_exc()

    def _on_debounce(self):
        try:
            self._run_search()
        except Exception:
            traceback.print_exc()

    def _on_caret(self):
        try:
            if self.focus_area == "keyboard" and self.keyword:
                self._caret_on = not self._caret_on
                self.update()
        except Exception:
            traceback.print_exc()

    # ---------------- 搜索 ----------------
    def _fetch_items(self, kw: str):
        """后台线程：provider.search(keyword)。

        结果里混有影片/剧集与 type=Person（演职人员）。两者都按服务端顺序进网格
        （原版 r3-55 就是混排）；Person 的 item/<guid> 接口不支持，进入时只给 toast。
        """
        page = self.ctx.provider.search(kw)
        raw = list(getattr(page, "items", []) or [])
        entries = []
        seen = set()
        for it in raw:
            typ = getattr(it, "type", "")
            if typ == "Person":
                kind = "person"
            elif typ in MEDIA_TYPES:
                kind = "media"
            else:
                continue
            guid = getattr(it, "guid", "") or ""
            if guid and guid in seen:
                continue
            seen.add(guid)
            entries.append((kind, it))
        return entries

    def _run_search(self):
        kw = self.keyword
        if not kw:
            return
        self._seq += 1
        seq = self._seq
        self._searching = True
        self._search_error = ""
        self.update()
        async_bg.run_bg(lambda: self._fetch_items(kw),
                        lambda entries: self._on_results(seq, kw, entries),
                        lambda err: self._on_search_err(seq, kw, err))

    def _on_results(self, seq, kw, entries):
        try:
            if seq != self._seq or kw != self.keyword:
                return
            self._searching = False
            self.entries = list(entries or [])
            media_count = sum(1 for k, _ in self.entries if k == "media")
            self.grid_index = 0
            self.scroll = 0.0
            if self.focus_area == "grid" and not media_count:
                self.focus_area = "keyboard"
                self.kb_row, self.kb_col = 1, 0
            self._rebuild_grid()
            self._layout_children()
            self.update()
            # 季拼进搜索词后一个影视结果都没有（比如片名里根本没写「第二季」）：
            # 退回原词再搜一次，交给片内分季去挑。
            if (self._external_autoplay and media_count == 0
                    and getattr(self, "_external_season_in_title", False)
                    and not getattr(self, "_external_retried", False)):
                self._external_retried = True
                self._external_season_in_title = False
                print("[search] 带季的搜索词没结果，退回「%s」按片内分季找"
                      % self._external_base, flush=True)
                self._set_keyword(self._external_base)
                return
            if self._external_autoplay:
                self._external_autoplay = False
                for idx, (kind, item) in enumerate(self.entries):
                    if kind != "media":
                        continue
                    self.grid_index = idx
                    self._apply_grid_focus()
                    guid = getattr(item, "guid", "")
                    typ = getattr(item, "type", "")
                    if typ == "Episode":
                        self.navigate.emit("play", item)
                    else:
                        self.ctx.autoplay_guid = guid
                        print("[search] 语音开播条目：%s（关键词「%s」）"
                               % (getattr(item, "title", ""), self.keyword), flush=True)
                        self.ctx.play_episode = int(getattr(self, "_external_episode", 0) or 0)
                        # 季已经体现在搜到的条目上时，片内不再挑季
                        self.ctx.play_season = (
                            0 if getattr(self, "_external_season_in_title", False)
                            else int(getattr(self, "_external_season", 0) or 0))
                        self.navigate.emit("detail", item)
                    break
                else:
                    self._show_toast("没有搜到可播放的影视")
        except Exception:
            traceback.print_exc()

    def _on_search_err(self, seq, kw, err):
        try:
            print("[search] failed:", err, flush=True)
            if seq != self._seq or kw != self.keyword:
                return
            self._searching = False
            self._search_error = str(err)
            self.entries = []
            self._rebuild_grid()
            self._layout_children()
            self.update()
        except Exception:
            traceback.print_exc()

    # ---------------- 结果网格 ----------------
    def _clear_cards(self):
        for c in self.cards:
            try:
                c.hide()
                c.deleteLater()
            except Exception:
                pass
        self.cards = []

    def _rebuild_grid(self):
        try:
            self._clear_cards()
            for kind, item in self.entries:
                try:
                    cls = PersonCard if kind == "person" else ResultCard
                    c = cls(item, self.ctx.images, width=CARD_W, parent=self.grid_host)
                    c.activated.connect(lambda *_, c=c: self._on_card_activated(c))
                    c.show()
                    self.cards.append(c)
                except Exception:
                    traceback.print_exc()
            self._layout_cards()
            for i, c in enumerate(self.cards):
                c.set_focused(self.focus_area == "grid" and i == self.grid_index)
            self.update()
        except Exception:
            traceback.print_exc()

    # ---------------- 绘制 ----------------
    def paintEvent(self, ev):
        try:
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.fillRect(self.rect(), T.BG)
            self._paint_input(p)
            self._paint_clear_row(p)
            self._paint_keyboard(p)
            self._paint_syskey(p)
            self._paint_right_panel(p)
            p.end()
        except Exception:
            traceback.print_exc()

    def _input_rect(self) -> QRect:
        return QRect(T.S(MARGIN_X), T.S(CAP_TOP), T.S(CAP_W), T.S(CAP_H))

    def _paint_input(self, p: QPainter):
        r = self._input_rect()
        p.setBrush(CAP_BG)
        p.setPen(Qt.PenStyle.NoPen)
        rad = T.S(CAP_H) / 2.0
        p.drawRoundedRect(QRectF(r), rad, rad)
        icon = QRect(r.x() + T.S(CAP_ICON_X), r.center().y() - T.S(CAP_ICON) // 2,
                     T.S(CAP_ICON), T.S(CAP_ICON))
        draw_icon(p, "search", icon, ICON_GRAY, max(2.0, T.raw(3.2)))
        text_x = r.x() + T.S(CAP_TEXT_X)
        text_w = max(T.S(60), r.right() - text_x - T.S(24))
        text_rect = QRect(text_x, r.y(), text_w, r.height())
        if self.keyword:
            draw_text(p, text_rect, self.keyword, T.F_medium(F_INPUT), T.TEXT,
                      Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, elide=False)
            if self._caret_on and self.focus_area == "keyboard":
                fm = QFontMetrics(T.F_medium(F_INPUT))
                caret_x = text_x + fm.horizontalAdvance(self.keyword) + T.S(4)
                caret_h = T.S(38)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(T.TEXT)
                p.drawRect(QRectF(caret_x, r.center().y() - caret_h / 2.0,
                                  max(2, T.S(3)), caret_h))
        else:
            draw_text(p, text_rect, "首字母 或 关键字", T.F_normal(F_PLACEHOLDER), T.TEXT_FAINT)

    def _clear_rects(self):
        out = []
        for i in range(2):
            out.append(QRect(T.S(MARGIN_X) + i * (T.S(CLEAR_W) + T.S(CLEAR_GAP)),
                             T.S(CLEAR_TOP), T.S(CLEAR_W), T.S(CLEAR_H)))
        return out

    def _paint_clear_row(self, p: QPainter):
        entries = (("清空", "clear"), ("退格", "backspace"))
        icon_w = T.S(32)
        gap = T.S(18)
        fm = QFontMetrics(T.F_medium(F_CLEAR))
        rects = self._clear_rects()
        for i, (label, kind) in enumerate(entries):
            r = rects[i]
            focused = self.focus_area == "keyboard" and self.kb_row == 0 and self.kb_col == i
            if focused:
                pill = QRectF(r).adjusted(-T.S(8), 0, T.S(8), 0)
                p.setBrush(QColor("#ffffff"))
                p.setPen(Qt.PenStyle.NoPen)
                p.drawRoundedRect(pill, pill.height() / 2.0, pill.height() / 2.0)
                color = TEXT_ON_WHITE
            else:
                color = DIM_TEXT
            tw = fm.horizontalAdvance(label)
            total = icon_w + gap + tw
            x = r.center().x() - total // 2
            icon_rect = QRect(x, r.center().y() - icon_w // 2, icon_w, icon_w)
            thickness = max(1.8, T.raw(2.6))
            if kind == "clear":
                draw_trash_icon(p, icon_rect, color, thickness)
            else:
                draw_backspace_icon(p, icon_rect, color, thickness)
            draw_text(p, QRect(x + icon_w + gap, r.y(), tw + 2, r.height()), label,
                      T.F_medium(F_CLEAR), color,
                      Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, elide=False)

    def _key_rect(self, row: int, col: int) -> QRect:
        k = T.S(KEY_SIZE)
        g = T.S(KEY_GAP)
        return QRect(T.S(MARGIN_X) + col * (k + g), T.S(KB_TOP) + (row - 1) * (k + g), k, k)

    def _paint_keyboard(self, p: QPainter):
        for ri, letters in enumerate(KEY_ROWS):
            row = ri + 1
            for ci, ch in enumerate(letters):
                r = self._key_rect(row, ci)
                focused = (self.focus_area == "keyboard" and self.kb_row == row
                           and self.kb_col == ci)
                if focused:
                    p.setBrush(QColor("#ffffff"))
                    p.setPen(Qt.PenStyle.NoPen)
                    p.drawRoundedRect(QRectF(r), T.S(15), T.S(15))
                    color = TEXT_ON_WHITE
                else:
                    color = T.TEXT
                draw_text(p, r.adjusted(0, T.S(3), 0, T.S(3)), ch, T.F_medium(F_KEY), color,
                          Qt.AlignmentFlag.AlignCenter, elide=False)

    def _paint_syskey(self, p: QPainter):
        r = QRect(T.S(MARGIN_X), T.S(SYS_TOP), T.S(KB_W), T.S(SYS_H))
        focused = self.focus_area == "keyboard" and self.kb_row == 7
        p.setBrush(CAP_BG)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(r), T.S(14), T.S(14))
        color = T.TEXT if focused else DIM_TEXT
        if focused:
            pen = QPen(QColor("#ffffff"))
            pen.setWidthF(max(2.0, T.raw(2.8)))
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(QRectF(r).adjusted(T.raw(2.0), T.raw(2.0), -T.raw(2.0), -T.raw(2.0)),
                              T.S(12), T.S(12))
        draw_text(p, r, "系统键盘", T.F_medium(F_SYS), color,
                  Qt.AlignmentFlag.AlignCenter, elide=False)

    # ---- 右侧结果区 ----
    def _right_area(self) -> QRect:
        w = self.width()
        x = T.S(RES_X)
        return QRect(x, 0, max(T.S(120), w - x - T.S(RIGHT_MARGIN)), self.height())

    def _paint_right_panel(self, p: QPainter):
        area = self._right_area()
        if not self.keyword:
            draw_empty_icon(p, area.center().x() - T.S(7), T.S(599))
            return
        # 标题：「共 N 个结果」
        if self._searching and not self.entries:
            header = "搜索中…"
        elif self._search_error:
            header = "搜索失败"
        else:
            header = "共 %d 个结果" % len(self.entries)
        draw_text(p, QRect(area.x(), T.S(HEADER_Y), area.width(), T.S(HEADER_H)),
                  header, T.F_medium(F_HEADER), T.TEXT,
                  Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, elide=False)

        # 来源说明（一行小字，钉在标题下面）
        src_line, src_hint = self._source_line()
        if src_hint:
            draw_text(p, QRect(area.x(), T.S(HEADER_Y) + T.S(52), area.width(), T.S(30)),
                      src_hint, T.F_normal(20), T.TEXT_FAINT,
                      Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if src_line:
            draw_text(p, QRect(area.x(), T.S(HEADER_Y) + T.S(52),
                               area.width() - T.S(220), T.S(30)),
                      src_line, T.F_normal(21), T.TEXT_FAINT,
                      Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, elide=True)

        if self._search_error:
            body = QRect(area.x(), T.S(GRID_TOP), area.width(), T.S(320))
            draw_text(p, QRect(body.x(), body.y() + T.S(110), body.width(), T.S(40)),
                      "搜索失败：%s" % self._search_error, T.F_normal(24), T.TEXT_DIM,
                      Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            draw_text(p, QRect(body.x(), body.y() + T.S(154), body.width(), T.S(40)),
                      "请检查网络后重试（返回键回上一页）", T.F_normal(22), T.TEXT_FAINT,
                      Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        elif not self.entries and not self._searching:
            # 空结果：同原版空态图标（缩小居中）+ 两行提示
            draw_empty_icon(p, area.center().x() - T.S(7), T.S(500))
            draw_text(p, QRect(area.x(), T.S(628), area.width(), T.S(44)),
                      "没有找到「%s」相关的内容" % self.keyword, T.F_normal(28), T.TEXT_DIM,
                      Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)
            draw_text(p, QRect(area.x(), T.S(678), area.width(), T.S(38)),
                      "试试拼音首字母，如 cfq → 长风起 / shwj → 生化危机",
                      T.F_normal(22), T.TEXT_FAINT,
                      Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)

    def _source_line(self) -> tuple:
        """右上角那一行来源说明：只查本机影视，没有可切的来源。"""
        line = "本地视频" if not self.entries else "本地视频 · 共 %d 条" % len(self.entries)
        return line, ""
