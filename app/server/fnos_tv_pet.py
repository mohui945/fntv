#!/usr/bin/env python3
"""桌面宠物层：插件说「去哪、什么心情」，这里负责把它画出来、走过去。

为什么单独一层，而不是让插件画：
  * 磁贴插件只会画在自己那张卡里（PluginTile.paintEvent → paint_blocks，
    画布再大也被裁在卡片矩形内）。宠物要满屏溜达，只能由宿主在首页上叠一层。
  * 30fps 的位置插值、东向翻转、帧循环这些是「物理」，放在宿主里只算一次数学；
    插件 1~2 秒说一句「我要去 (0.7, 0.8)」就够了。让插件每帧推坐标，等于每帧
    走一次 unix socket + JSON + 全量重绘，J3455 上必掉帧。
  * 这一层是首页的子控件，不是置顶窗口：随首页显隐（进影视/直播自动消失）、
    不吃合成器（picom 每次合成整屏 ARGB 窗口很贵）、脏区重绘只算挪动的那两块。

协议（插件 → 桌面，见 docs/plugin-api.md）：
    pet.def   {"frames": {"idle": ["<base64 png>", ...], "walk": [...], ...}}
    pet.state {"state": "walk", "to": [0.7, 0.8], "flip": false}
"""
from __future__ import annotations

import base64
import binascii
import os
import random
import time

from PyQt6.QtCore import Qt, QTimer, QRect, QRectF, QPointF
from PyQt6.QtGui import (QColor, QFont, QFontMetrics, QImage, QPainter,
                         QPainterPath, QPen, QPixmap, QPolygonF, QTransform)
from PyQt6.QtWidgets import QWidget

# 硬上限：插件是用户能亲手改的东西，一帧 4K 图或者一百个状态能把桌面拖死。
MAX_STATES = 8
MAX_FRAMES_PER_STATE = 16
MAX_FRAME_BYTES = 160 * 1024        # 单帧解出来的字节（base64 后约 213KB）
MAX_TOTAL_BYTES = 2 * 1024 * 1024
MAX_SIDE = 512                      # 单边像素上限

# 速度/尺寸都以 2160p 为基准声明，换分辨率等比放大（和卡片一套规矩）
REF_HEIGHT = 2160.0


def decode_frames(raw):
    """{"idle": ["<b64>", ...]} → ({"idle": [QImage, ...]}, errors)。

    只接 PNG/JPEG/GIF 这种 QImage 认识的东西；坏帧丢掉不抛异常，
    一个插件把 base64 写坏了不该让桌面白屏。
    """
    frames, errs = {}, []
    if not isinstance(raw, dict):
        return frames, ["frames 必须是对象：{状态: [base64, ...]}"]
    total = 0
    for state, items in list(raw.items())[:MAX_STATES]:
        key = str(state)[:16]
        if not isinstance(items, (list, tuple)):
            errs.append("%s 的帧必须是数组" % key)
            continue
        out = []
        for b64 in list(items)[:MAX_FRAMES_PER_STATE]:
            if not isinstance(b64, str) or not b64.strip():
                continue
            # 容忍 data:image/png;base64, 前缀
            if b64.startswith("data:") and "," in b64:
                b64 = b64.split(",", 1)[1]
            try:
                blob = base64.b64decode(b64, validate=False)
            except (binascii.Error, ValueError):
                errs.append("%s 有帧不是合法 base64" % key)
                continue
            if len(blob) > MAX_FRAME_BYTES:
                errs.append("%s 有一帧超过 %dKB" % (key, MAX_FRAME_BYTES // 1024))
                continue
            total += len(blob)
            if total > MAX_TOTAL_BYTES:
                errs.append("帧总量超过 %dMB" % (MAX_TOTAL_BYTES // 1048576))
                return frames, errs
            img = QImage.fromData(blob)
            if img.isNull():
                errs.append("%s 有一帧不是能识别的图片" % key)
                continue
            if max(img.width(), img.height()) > MAX_SIDE:
                img = img.scaled(MAX_SIDE, MAX_SIDE,
                                 Qt.AspectRatioMode.KeepAspectRatio,
                                 Qt.TransformationMode.SmoothTransformation)
            out.append(img)
        if out:
            frames[key] = out
    if not frames:
        errs.append("没有任何可用帧")
    return frames, errs


def first_state(frames, prefer="idle"):
    """挑一个能画的初始状态：优先 idle，没有就用第一个。"""
    if prefer in frames:
        return prefer
    for k in ("sit", "walk", "idle"):
        if k in frames:
            return k
    return next(iter(frames), "")


_DEBUG = bool(os.environ.get("FNOS_TV_PET_DEBUG"))


def _dbg(msg):
    """临时诊断：谁在画、画多大。只有设了 FNOS_TV_PET_DEBUG 才写盘。"""
    if not _DEBUG:
        return
    try:
        with open("/tmp/pet_paint.log", "a", encoding="utf-8") as fh:
            fh.write("%.3f %s\n" % (time.time(), msg))
    except OSError:
        pass


class PetLayer(QWidget):
    """首页上的一只宠物。不可聚焦、不吃鼠标，纯装饰。"""

    # 骨骼宠物拼底盘时会跳过带这个标记的控件（见 fnos_tv_pet_rig._touches_pet），
    # 帧版也要带上：换宠物时残留的旧实例不该被烤成背景。
    _pet_no_bake = True

    # 节拍由插件声明的 fps 定，宿主只夹住上下限：走动 8~24fps，静止是走动的一半、
    # 且不快于 8fps。为什么不再写死 30fps：4K 屏上每次子控件重绘都要让合成器重做
    # 一遍，真机实测 30fps 走动能把 GPU 打到 100%、launcher 单核 27%（原因在合成器
    # 后端，见 panel.py 里 picom 那段）；换成 glx 合成后 24fps 也只要 2% 上下。
    MOVE_MS_MIN = 41            # 走动上限 24fps
    MOVE_MS_MAX = 125           # 走动下限 8fps
    STILL_MIN_MS = 125          # 静止最多 8fps

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, False)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.BlankCursor)

        self._pix = {}              # 状态 → [QPixmap]
        self._state = ""
        self._frame = 0
        self._frame_t = 0.0
        self._fps = 8.0
        self._speed = 240.0         # px/s（已按屏幕缩放）
        self._x = 0.0
        self._y = 0.0
        self._tx = 0.0              # 目标中心点
        self._ty = 0.0
        self._flip = False
        self._walking = False
        # 被「叫住」：AI 说话期间猫停下来看向屏幕，插件的走动指令一律不理。
        # 结束时解除，插件下一拍（1~2 秒）会自己把目标点重新发一遍。
        self._hold = False
        self._paused = True
        # 比例坐标（0..1）：首页建好之前 setFixedSize 是对的、几何却算不出来
        # （那时 home 还是 640x480 的默认尺寸）。记住比例，父控件尺寸一变就按比例
        # 重新落位——换分辨率、重建首页、启动时序全都走这一条。
        self._awake = True
        self._frac = (0.82, 0.86)
        self._tgt_frac = self._frac
        self._parent_size = None

        self._timer = QTimer(self)
        self._timer.setInterval(self.STILL_MIN_MS)
        self._timer.timeout.connect(self._on_tick)

        # 首页里的磁贴会自己重建（插件刷新、清单变动、列表重排），重建出来的控件
        # 一律压在已有子控件上面 —— 宠物是「满屏溜达」的那一层，被压在磁贴下面
        # 就变成「只剩一截身子露在磁贴外」（2026-12-10 真机截图：头和耳朵全被
        # 「影视TV」那块图标盖住）。attach/resize 那两次 raise_() 顶不住这种
        # 后建控件，所以每 3 秒补一次；raise_() 只在 z 序真的变了才产生重绘，
        # 频率压得很低，不影响走动那点开销。
        self._top_timer = QTimer(self)
        self._top_timer.setInterval(3000)
        self._top_timer.timeout.connect(self._keep_on_top)
        self._top_timer.start()

    def _keep_on_top(self):
        if self._awake and self.isVisible():
            self.raise_()
            self._raise_pet_bubbles()

    def _raise_pet_bubbles(self):
        """气泡必须压在宠物上面，别被 3 秒一次的置顶盖住。"""
        parent = self.parentWidget()
        if parent is None:
            return
        try:
            for w in parent.findChildren(
                    QWidget, "",
                    Qt.FindChildOption.FindDirectChildrenOnly):
                if w is not self and w.isVisible() and getattr(w, "_pet_bubble", False):
                    w.raise_()
        except RuntimeError:
            pass

    # ---- 配置（manifests 里的 pet 段）
    def configure(self, size=200, fps=8, speed=240, height_ref=None):
        h = float(height_ref or REF_HEIGHT) or REF_HEIGHT
        self._cfg_size = float(size or 200)
        self._fps = max(2.0, min(24.0, float(fps or 8)))
        self._speed = max(40.0, min(900.0, float(speed or 240))) * (h / REF_HEIGHT)
        px = self._px_for_height(h)
        self._size_px = px
        self.setFixedSize(px, px)

    def _px_for_height(self, h):
        """按父控件高度算宠物像素尺寸（1080p 下就是配置里的 size）。

        尺寸只能跟着**首页真实高度**走：首页建好前是 640x480，照那个高度算出来
        的 px 只有一两百的一半，而 configure 原来只在建对象时跑一次 —— 真机 4K
        上猫缩成指甲盖大小，比壁纸里画的那只还小（2026-12-10 截图）。
        """
        h = float(h or REF_HEIGHT) or REF_HEIGHT
        return max(48, min(420, int(round(self._cfg_size * (h / REF_HEIGHT)))))

    @property
    def size_px(self):
        return getattr(self, "_size_px", 200)

    # ---- 帧
    def set_frames(self, raw):
        frames, errs = decode_frames(raw)
        if frames:
            # 统一转 ARGB32_Premultiplied：素材是 Indexed8 调色板 PNG，直接 blit
            # 到 depth-24 窗口会把调色板索引当颜色写，屏幕上就是一条斜的黑色拖影。
            self._pix = {k: [QPixmap.fromImage(
                im.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied))
                for im in v] for k, v in frames.items()}
            self._state = first_state(self._pix, self._state or "idle")
            self._frame = 0
            self._ensure_running()
        return errs

    def has_frames(self):
        return bool(self._pix)

    def set_awake(self, awake):
        """屏关着（DPMS Off）就别画：没有输出，但每次重绘仍然要走一遍合成。

        电视常年是「关屏不关机」，夜里没人看的时候这几十毫秒一次的重绘纯属白烧。
        """
        self._awake = bool(awake)
        if not self._awake:
            if self._timer.isActive():
                self._timer.stop()
            if self._top_timer.isActive():
                self._top_timer.stop()
        else:
            if not self._top_timer.isActive():
                self._top_timer.start()
            self._ensure_running()

    def _ensure_running(self):
        if not self._pix or not getattr(self, "_awake", True):
            return
        if not self._timer.isActive():
            self._timer.start()

    # ---- 状态
    def apply_state(self, msg):
        """插件说：去某个点、切某个姿势。坐标为首页内的 0..1 比例。"""
        if not isinstance(msg, dict):
            return
        if self._hold:
            # 正被主人叫住说话，别一边答题一边溜达（见 hold()）
            self._ensure_running()
            return
        parent = self.parentWidget()
        if parent is None or not self._pix:
            return
        self._rescale()
        W, H = parent.width(), parent.height()
        state = str(msg.get("state") or "").strip()
        if state and state in self._pix:
            self._set_state(state)
        to = msg.get("to")
        if isinstance(to, (list, tuple)) and len(to) == 2:
            try:
                fx, fy = float(to[0]), float(to[1])
            except (TypeError, ValueError):
                fx = fy = None
            if fx is not None:
                self._tgt_frac = (max(0.0, min(1.0, fx)), max(0.0, min(1.0, fy)))
                self._tx = self._tgt_frac[0] * W
                self._ty = self._tgt_frac[1] * H
                self._walking = True
                self._set_state("walk" if "walk" in self._pix else self._state)
        if "flip" in msg and not self._walking:
            self._flip = bool(msg.get("flip"))
        self._ensure_running()

    def hold(self, face_center=True):
        """把猫叫住：停下走动、坐下、头朝屏幕中间。

        AI 回答时用。素材只有侧面像，「看向屏幕外」只能是「停下 + 朝观众这半边
        侧身」，翻面靠 _flip —— 猫在左半边就朝右、在右半边就朝左，观众读到的是
        「它转过来对着我」。
        """
        self._hold = True
        self._walking = False
        for state in ("sit", "idle"):
            if state in self._pix:
                self._set_state(state)
                break
        if face_center:
            parent = self.parentWidget()
            if parent is not None:
                self._flip = (self._x + self.width() / 2.0) > parent.width() / 2.0
        self.update()
        self._ensure_running()

    def unhold(self):
        """说完话放开：插件下一拍会把目标和姿势重新发过来，不用这里猜。"""
        self._hold = False
        self._flash = ""

    def flash_mood(self, name, ms=2600):
        """临时换个表情再自己回去（AI 回答带 [mood:...] 时用）。

        帧版没有单独的表情层，只能切整帧：有 happy/think 那套帧就切，没有
        就什么都不做（不能因为缺素材把回答搞崩）。
        """
        name = str(name or "").strip().lower()
        if name not in ("happy", "think"):
            return
        if name not in self._pix:
            return
        base = self._state
        self._set_state(name)
        self.update()

        def _back():
            if self._flash == name and self._state == name:
                self._flash = ""
                self._set_state(base if base in self._pix else "idle")
                self.update()

        self._flash = name
        QTimer.singleShot(max(300, int(ms)), _back)

    def _set_state(self, state):
        # 插件说「坐着/睡觉」就是让猫停下：否则画面在换姿势、坐标还在往目标飘。
        if state in ("idle", "sit", "sleep"):
            self._walking = False
        if state and state != self._state and state in self._pix:
            self._state = state
            self._frame = 0
            self._frame_t = 0.0
            self.update()

    def _clamp_to_parent(self):
        parent = self.parentWidget()
        if parent is None:
            return
        w, h = self.width(), self.height()
        W, H = parent.width(), parent.height()
        self._x = max(0.0, min(float(W - w), self._x))
        self._y = max(0.0, min(float(H - h), self._y))

    def place(self, fx=0.5, fy=0.8):
        parent = self.parentWidget()
        if parent is None:
            return
        self._frac = (max(0.0, min(1.0, fx)), max(0.0, min(1.0, fy)))
        self._tgt_frac = self._frac
        self._parent_size = (parent.width(), parent.height())
        w, h = self.width(), self.height()
        self._x = max(0.0, min(1.0, fx)) * parent.width() - w / 2.0
        self._y = max(0.0, min(1.0, fy)) * parent.height() - h / 2.0
        self._clamp_to_parent()
        self._tx, self._ty = self._x + w / 2.0, self._y + h / 2.0
        self.setGeometry(int(round(self._x)), int(round(self._y)), w, h)

    def attach(self, parent):
        """换首页（重建/分辨率切换）时把它们接上，位置按新尺寸重新夹一遍。"""
        if parent is None:
            return
        self.setParent(parent)
        self._parent_size = None
        self._clamp_to_parent()
        self.setGeometry(int(round(self._x)), int(round(self._y)),
                         self.width(), self.height())
        self.show()
        self.raise_()
        self._ensure_running()

    def _rescale(self):
        """父容器尺寸变了（首页刚建好/换分辨率）就按比例重新落位，返回是否动过。"""
        parent = self.parentWidget()
        if parent is None:
            return False
        size = (parent.width(), parent.height())
        if size[0] <= 1 or size[1] <= 1:
            return False
        W, H = size
        # 像素尺寸也按父高度重算：首页从 640x480 变成 3840x2160 时，猫必须跟着
        # 涨到配置的比例，否则永远是按 480 高算出来的那一小只。
        want = self._px_for_height(H)
        sized = False
        if want != self.width():
            self._size_px = want
            self.setFixedSize(want, want)
            sized = True
            print("[tv] 宠物改尺寸：父 %dx%d → %dpx" % (W, H, want), flush=True)
        if size == self._parent_size and not sized:
            return False
        self._parent_size = size
        w, h = self.width(), self.height()
        self._x = self._frac[0] * W - w / 2.0
        self._y = self._frac[1] * H - h / 2.0
        self._clamp_to_parent()
        self._tx = self._tgt_frac[0] * W
        self._ty = self._tgt_frac[1] * H
        self.setGeometry(int(round(self._x)), int(round(self._y)), w, h)
        return True

    # ---- 每帧
    def _on_tick(self):
        # 首页不可见时（进了影视/直播/全部应用之外）isVisible 为 False，
        # 定时器继续跑但一步都不算——子控件的显隐跟着父链走，不用自己维护。
        if not self.isVisible() or not self._pix:
            return
        if self._hold:
            self._walking = False        # 说话期间不许再迈步
        if self._rescale():
            self.raise_()               # 首页重建后要重新压回最上层
        # 走动与静止用两档节拍：动的时候要跟手，站着的时候只在换姿势的帧上画。
        walk_ms = max(self.MOVE_MS_MIN, min(self.MOVE_MS_MAX,
                                           int(round(1000.0 / max(1.0, self._fps)))))
        want = walk_ms if self._walking else max(self.STILL_MIN_MS, walk_ms * 2)
        if self._timer.interval() != want:
            self._timer.setInterval(want)
        dt = self._timer.interval() / 1000.0
        if self._walking:
            w, h = self.width(), self.height()
            cx = self._x + w / 2.0
            cy = self._y + h / 2.0
            dx, dy = self._tx - cx, self._ty - cy
            dist = (dx * dx + dy * dy) ** 0.5
            step = self._speed * dt
            if abs(dx) > 1.0:
                self._flip = dx < 0          # 素材默认朝右
            self._set_state("walk" if "walk" in self._pix else self._state)
            if dist <= max(1.0, step):
                self._x = self._tx - w / 2.0
                self._y = self._ty - h / 2.0
                self._walking = False
                self._clamp_to_parent()
                self._move_to(self._x, self._y)
                self._set_state("idle" if "idle" in self._pix else self._state)
            else:
                self._x += dx / dist * step
                self._y += dy / dist * step
                self._clamp_to_parent()
                self._move_to(self._x, self._y)
        else:
            # 站着也要呼吸：没有 walk 状态时用 idle 自己播
            self._set_state(self._state)

        self._frame_t += dt
        step_ms = 1.0 / max(1.0, self._fps)
        if self._frame_t >= step_ms:
            self._frame_t = 0.0
            seq = self._pix.get(self._state) or []
            if seq:
                self._frame = (self._frame + 1) % len(seq)
                self.update()

    def _move_to(self, x, y):
        """挪到 (x, y)，但只取整像素。慢速走时几个 tick 才挪一像素，不必每次都动几何。

        setGeometry 一次就是一次「子控件移动」，父控件那块要重画、合成器要重做，
        这些省下来才是真的省。
        """
        ix, iy = int(round(x)), int(round(y))
        if (ix, iy) != (self.x(), self.y()):
            self.setGeometry(ix, iy, self.width(), self.height())

    # ---- 画
    def paintEvent(self, ev):
        if _DEBUG:
            r = ev.rect()
            _dbg("paint %dx%d+%d+%d geom %dx%d+%d+%d" % (
                r.width(), r.height(), r.x(), r.y(),
                self.width(), self.height(), self.x(), self.y()))
        seq = self._pix.get(self._state) or []
        if not seq:
            return
        pix = seq[self._frame % len(seq)]
        painter = QPainter(self)
        if self._flip:
            tr = QTransform().translate(self.width(), 0).scale(-1, 1)
            painter.setTransform(tr)
        painter.drawPixmap(QRect(0, 0, self.width(), self.height()), pix)
        painter.end()


class PetBubble(QWidget):
    _pet_no_bake = True          # 骨骼宠物算障碍物时跳过气泡
    _pet_bubble = True           # 宠物置顶后要再把气泡提回最上面

    """宠物头顶的小气泡：AI 回答时猫替它说话，文字一点点冒出来、往上滚。

    为什么是首页的子控件、不加独立置顶窗口：宠物本身就是首页的子控件，气泡得
    贴着它头顶走。做成独立窗口就要跟着猫 raise、还要在进影视/直播时手动藏，
    多两处会忘。子控件跟着首页一起显隐、一起重绘，位置也直接算父坐标。

    这台机器没有合成器（见 ElevatedOsd 注释），全屏 ARGB 窗口会整块发黑；子控
    件的半透明由 QPainter 自己混，圆角外面透的是首页壁纸，不受影响。

    尺寸上刻意做小：固定宽、最多三行，多出来的老行往上滚走。框一大就成了另一
    种字幕，用户要的是「猫在旁边小声说一句」。
    """

    PAD_X = 22
    PAD_Y = 14
    RADIUS = 16
    TAIL = 14
    MAX_LINES = 3            # 只留最近三行，多了往上滚
    FONT_PX = 26
    W_RATIO = 0.34           # 屏宽的 34%
    W_MAX = 520              # 2160p 基准上限
    KEEP_CHARS = 600         # 只为重排留住尾巴，不是全文
    # 行首禁则：中文排版里这些标点不许顶行首，宁可把上一字一起带下来
    NO_LINE_START = "，。、；：！？）》」』%…,.;:!?)]}"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.BlankCursor)
        self._pet = None
        self._buf = ""              # 已经吐出来的文字（留尾巴）
        self._lines = []
        self._font_px = self.FONT_PX
        self._font = QFont("Noto Sans CJK SC")
        self._font.setPixelSize(self._font_px)
        self._tail_down = True      # 尾巴朝下 = 气泡在猫头顶
        self._tail_x = 0            # 尾巴尖的横向位置（相对本控件）
        self.hide()

    # ---- 内部
    def _u(self):
        parent = self.parentWidget()
        h = parent.height() if parent is not None else 1080
        return max(0.5, h / 1080.0)

    def text(self):
        return self._buf

    def _wrap(self, s, width, fm):
        out, cur = [], ""
        for ch in s:
            if cur and fm.horizontalAdvance(cur + ch) > width:
                if ch in self.NO_LINE_START and len(cur) > 1:
                    out.append(cur[:-1])      # 上一字陪着标点一起换行
                    cur = cur[-1] + ch
                else:
                    out.append(cur)
                    cur = ch
            else:
                cur += ch
        if cur:
            out.append(cur)
        return out

    # ---- 对外的三个动作：开流 / 追加一段 / 收掉
    def open(self, pet):
        """开一个流：清空、记住猫在哪。真正显形等第一段字进来。"""
        self._pet = pet
        self._buf = ""
        self._lines = []
        return True

    def feed(self, chunk):
        """追加一段文字。只保留最近 MAX_LINES 行，新的挤上来、老的滚出去。"""
        chunk = str(chunk or "")
        if chunk:
            self._buf += chunk
            if len(self._buf) > self.KEEP_CHARS:
                self._buf = self._buf[-self.KEEP_CHARS:]
        return self._relayout()

    def reposition(self, pet):
        """首页重建 / 猫换位置后重排一次（不动文字）。"""
        self._pet = pet
        return self._relayout()

    def close(self):
        self._pet = None
        self._buf = ""
        self._lines = []
        self.hide()

    def _relayout(self):
        parent = self.parentWidget()
        pet = self._pet
        if parent is None or pet is None:
            return False
        try:
            # 骨骼版宠物是个固定不动的"舞台"，真正的位置要问它自己要
            rect_fn = getattr(pet, "pet_rect", None)
            if callable(rect_fn):
                r = rect_fn()
                px, py, pw, ph = r.x(), r.y(), r.width(), r.height()
            else:
                px, py, pw, ph = pet.x(), pet.y(), pet.width(), pet.height()
        except RuntimeError:             # 猫已经被换掉/销毁
            self._pet = None
            return False

        u = self._u()
        self._font_px = max(12, int(round(self.FONT_PX * u)))
        self._font.setPixelSize(self._font_px)
        self._font.setBold(False)
        fm = QFontMetrics(self._font)
        pad_x = int(round(self.PAD_X * u))
        pad_y = int(round(self.PAD_Y * u))
        tail = int(round(self.TAIL * u))
        # 框宽固定：跟着最长行变宽会左右跳，眼睛会跟着抖
        box_w = int(min(parent.width() * self.W_RATIO, self.W_MAX * u))
        text_w = max(120, box_w - pad_x * 2)

        lines = self._wrap(self._buf, text_w, fm)[-self.MAX_LINES:]
        if not lines:
            return False

        line_h = int(round(self._font_px * 1.35))
        h = line_h * len(lines) + pad_y * 2 + tail
        cx = int(px + pw / 2)
        x = max(8, min(cx - box_w // 2, parent.width() - box_w - 8))
        gap = int(round(6 * u))
        y = int(py) - h - gap
        if y < 8:
            self._tail_down = False         # 猫贴着屏幕顶，气泡改放下面
            y = int(py) + int(ph) + gap
        else:
            self._tail_down = True
        y = max(0, min(y, parent.height() - h))

        # 尾巴永远指着猫头顶：气泡被屏幕边夹住时，尾巴不能跟着跑到远处
        cup = int(round(22 * u))
        self._tail_x = max(cup, min(cx - x, box_w - cup))
        self._lines = lines
        self.setGeometry(x, y, box_w, h)
        if not self.isVisible():
            self.show()
        self.raise_()
        self.update()
        return True

    # ---- 绘制
    def paintEvent(self, ev):
        if not self._lines:
            return
        u = self._u()
        tail = int(round(self.TAIL * u))
        pad_x = int(round(self.PAD_X * u))
        pad_y = int(round(self.PAD_Y * u))
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        body = QRectF(self.rect().adjusted(
            0, 0 if self._tail_down else tail,
            0, -tail if self._tail_down else 0))
        path = QPainterPath()
        path.addRoundedRect(body, self.RADIUS * u, self.RADIUS * u)
        tri = QPolygonF()
        bx = self._tail_x if self._tail_x else body.center().x()
        half = 12 * u
        if self._tail_down:
            base = body.bottom() - 1
            tri << QPointF(bx - half, base) << QPointF(bx + half, base) \
                << QPointF(bx, base + tail)
        else:
            base = body.top() + 1
            tri << QPointF(bx - half, base) << QPointF(bx + half, base) \
                << QPointF(bx, base - tail)
        path.addPolygon(tri)

        p.fillPath(path, QColor(16, 18, 22, 234))
        pen = QPen(QColor(255, 255, 255, 48))
        pen.setWidthF(max(1.0, 1.5 * u))
        p.setPen(pen)
        p.drawPath(path)

        p.setPen(QColor("#f2f5f8"))
        p.setFont(self._font)
        line_h = int(round(self._font_px * 1.35))
        ty = int(body.top()) + pad_y
        tw = int(body.width()) - pad_x * 2
        for line in self._lines:
            p.drawText(QRect(int(body.left()) + pad_x, ty, tw, line_h),
                       int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop),
                       line)
            ty += line_h
        p.end()
