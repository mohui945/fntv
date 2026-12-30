#!/usr/bin/env python3
"""B 档桌宠层：部件骨架 + 时间轴驱动，替代 PetLayer 的整帧贴图。

和 PetLayer（`fnos_tv_pet.py`）的区别：
  * 不再"状态 → 帧序列"，只有三张部件贴图 + 表情小片，动作全由时间算出来。
    60fps 和 30fps 下动作速率一致，掉帧只掉流畅度，不掉节奏。
  * 舞台（stage）固定不动，精灵在舞台内部走，控件本身只在走到边缘时**整块挪一次**。
    真机实测（4K、Vega8、Ryzen 3500U）：每帧 setGeometry 会让 Qt 把父控件那块
    4K 背景重绘一次，60fps 下首页 paintEvent 被叫 50 次/秒（实测 17.6%，真实首页
    36%）。改成固定舞台后首页 paintEvent 降到 0.1 次/秒，这笔开销直接归零。
  * 舞台透明（WA_NoSystemBackground）：只画角色本体，不抓父控件底图。
    2.7.293 起宠物是首页最上层控件（磁贴上面），透明像素会透出下面的
    磁贴和壁纸，磁贴照常自己刷新/显示焦点高亮。
  * 位移是浮点的，只在舞台重定位那一下取整：60fps 下也是连续移动，不跳格。
  * 节拍是事件驱动的：走动/说话才按配置 fps 连续出帧；站着、坐着、睡觉时
    定时器停掉，只在眨眼或临时表情到期时各画一帧，静止时不占合成器/GPU。

对外接口与 PetLayer 对齐（configure / set_awake / apply_state / place / attach /
hold / unhold / size_px），另外多一个 pet_rect()：气泡按"角色实际占的框"定位，
而不是按舞台。
"""
from __future__ import annotations

import math
import os
import random
import time

from PyQt6.QtCore import QRect, Qt, QTimer
from PyQt6.QtGui import QPainter
from PyQt6.QtWidgets import QWidget

from pet_rig import DouyaRig, Talker

REF_HEIGHT = 2160.0
ASSET_REL = os.path.join("assets", "pet_douya")
# 舞台相对角色尺寸的倍数。太小 → 走两步就要整块挪一次（每挪一次要重贴一张底）；
# 太大 → 每次重抓底图更贵、盖住的磁贴更多。1.9 时单次可连续走 ~0.9 个身位。
STAGE_F = 1.9
# 底盘刷新：舞台不动，底下的磁贴（系统监控那类）还在变，隔一会儿重抓一张。


def _touches_pet(child):
    """这棵子树是不是"宠物自己"（含残留的旧宠物实例、气泡）。

    只看直接子控件的那一版漏过一种情况：换宠物/首页重建时旧的那只没被销毁，
    它照样挂在首页下面，拼底盘时被当背景烤了进去。
    """
    stack = [child]
    while stack:
        w = stack.pop()
        if getattr(w, "_pet_no_bake", False):
            return True
        try:
            stack.extend(w.findChildren(QWidget, "",
                                        Qt.FindChildOption.FindDirectChildrenOnly))
        except RuntimeError:
            continue
    return False


class RigPetLayer(QWidget):
    MOVE_MS = 16                 # 动/说话默认上限：60fps
    # 标记这是宠物叠加层：首页清障碍物、提气泡层级时会跳过它。
    _pet_no_bake = True

    def __init__(self, asset_dir=None, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        # 透明叠加层：只画角色，不擦除底下的磁贴/壁纸（见文件头说明）
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, False)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.BlankCursor)

        self.asset_dir = asset_dir
        self.rig = None
        if asset_dir:
            self._load_rig(asset_dir)

        self._state = "idle"
        self._mood = "idle"
        self._flash = ""            # 临时情绪（AI 回答时闪一下 happy/think）
        self._flash_until = 0.0
        self._flip = False
        self._speed = 210.0
        self._size_px = 220
        self._stage = 418
        self._scale = 220.0 / 768.0
        self._fps = 60
        self._step_ms = self.MOVE_MS
        # 精灵锚点＝角色框的底边中点，父控件坐标系、浮点
        self._ax = 0.0
        self._ay = 0.0
        self._tx = 0.0
        self._ty = 0.0
        self._walking = False
        self._hold = False
        self._awake = True
        self._frac = (0.80, 0.84)          # 右下角空地：磁贴铺不到那儿
        self._tgt_frac = self._frac
        self._dirty = QRect()       # 上一帧画过的角色框，用来合并脏矩形
        self._last_bbox = QRect()    # 上一帧角色在舞台坐标里的外框（小区域重绘）
        self._need_full = True       # 下一次重绘要刷新整块舞台（换底/换尺寸/挪窝）
        self.paints = 0
        self._t_frame = -1.0
        self.ticks = 0

        self._rng = random.Random()
        self._blink_at = time.time() + self._rng.uniform(1.5, 3.5)
        self._blink_until = 0.0
        self._blink_closed = False
        self.talk = Talker()
        self._anim_t = 0.0           # 只随真正出帧的动画推进；静止时冻结姿态时间
        self._last = time.time()
        self.drift_phase = 0.0

        # 走动/说话用的连续节拍：不走动、不说话就停掉。
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(self._step_ms)
        self._timer.timeout.connect(self._on_tick)

        # 静止时唯一的唤醒源：眨眼开始/结束、临时表情到期。单次触发，不常驻。
        self._wake_timer = QTimer(self)
        self._wake_timer.setSingleShot(True)
        self._wake_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._wake_timer.timeout.connect(self._on_wake)

        # 置顶守护：首页重建/新磁贴/插件刷新都可能把新控件压到宠物上面，
        # 定时补一次 raise_()；已经在最上面时 raise_() 是空操作。
        self._top_timer = QTimer(self)
        self._top_timer.setInterval(1000)
        self._top_timer.timeout.connect(self._keep_on_top)
        self._top_timer.start()

    # ---- 资产
    def _load_rig(self, asset_dir):
        self.rig = DouyaRig(asset_dir)
        if not self.rig.ready:
            self.rig = None

    def configure(self, size=220, fps=60, speed=210, height_ref=None):
        h = float(height_ref or REF_HEIGHT) or REF_HEIGHT
        self._cfg_size = float(size or 220)
        try:
            self._fps = max(8, min(60, int(round(float(fps or 60)))))
        except (TypeError, ValueError):
            self._fps = 60
        self._step_ms = max(self.MOVE_MS, int(1000.0 / self._fps))
        if self._timer.isActive():
            self._timer.setInterval(self._step_ms)
        self._ref_h = int(round(h)) if h > 480 else 0
        self._speed = max(60.0, min(900.0, float(speed or 210))) * (h / REF_HEIGHT)
        self._size_px = max(120, min(900, int(round(self._cfg_size * (h / REF_HEIGHT)))))
        self._scale = self._size_px / 768.0
        self._stage = int(round(self._size_px * STAGE_F))
        self.setFixedSize(self._stage, self._stage)
        self._dirty = QRect()
        self._need_full = True
        self._last_bbox = QRect()
        self._place_widget(recenter=True)
        self._kick()
        self._raise_to_top()

    @property
    def size_px(self):
        return self._size_px

    def pet_rect(self):
        """角色实际占的框（父控件坐标），气泡用它定位。"""
        return QRect(int(round(self._ax - self._size_px / 2.0)),
                     int(round(self._ay - self._size_px)),
                     self._size_px, self._size_px)

    def set_obstacles(self, rects):
        """首页把磁贴的实际矩形报过来（父控件坐标的四元组）。

        首页的布局真相只有启动器知道（格子、边距、占位符都在它手里），
        宠物自己去翻控件树不可靠——以前就是翻不到才一屁股坐在天气卡上。
        """
        out = []
        for r in rects or ():
            try:
                out.append(QRect(int(r[0]), int(r[1]), int(r[2]), int(r[3])))
            except (TypeError, ValueError, IndexError):
                continue
        self._obstacles = tuple(out)
        self._shoo_t = 0.0              # 立刻做一次“该不该让开”的判断
        if self.isVisible():
            self._maybe_shoo(time.time())
            self._kick()

    def _occupied_rects(self):
        """磁贴/图标占的矩形（父控件坐标）：宠物不进这些地方。

        以前豆芽是"满屏随便走"，走到天气卡里就压在数字上，字被挡掉一半。
        更糟的是她的舞台整块不透明、会把磁贴像素烤进底盘，磁贴一刷新就留下
        旧帧残影（真机 2026-12-12：天气卡上"天气 加载中…"和新数字叠在一起、
        湿度那行的标签也没了）。与其反复补底盘，不如让她只走空白处——
        磁贴区从根上不进她的画面，底盘里也就没有会过期的像素。

        只认"钉死尺寸"的控件：首页里磁贴、空格占位符都是 setFixedSize 的，
        布局容器和 web 视图不是。这样不用管它们挂几层，也不会把满屏的
        容器当成一块障碍物把整只宠物堵在原地。
        """
        got = getattr(self, "_obstacles", None)
        if got:
            return got
        p = self.parentWidget()
        if p is None:
            return ()
        out = []
        try:
            for child in p.findChildren(QWidget):
                if child is self or not child.isVisible():
                    continue
                if child.width() <= 0 or child.height() <= 0:
                    continue
                if child.minimumWidth() != child.maximumWidth():
                    continue            # 会随布局拉伸的容器，不是磁贴
                if _touches_pet(child):
                    continue
                out.append(QRect(child.geometry()))
        except RuntimeError:                  # 首页正在重建
            return ()
        return tuple(out)

    def _rect_free(self, r):
        pad = max(6, int(self._size_px * 0.04))
        g = r.adjusted(-pad, -pad, pad, pad)
        return not any(g.intersects(t) for t in self._occupied_rects())

    def _free_spot(self, fx, fy):
        """插件给的目标点会压到磁贴时，挪到最近的空白处；都占满就别动。

        返回归一化坐标，或 None（这一拍先站着）。
        """
        p = self.parentWidget()
        if p is None:
            return (fx, fy)
        w, h = max(1, p.width()), max(1, p.height())
        s = float(self._size_px)

        def box(cx, cy):
            return QRect(int(round(cx - s / 2.0)), int(round(cy - s)),
                         int(s), int(s))

        cx, cy = float(fx) * w, float(fy) * h
        if not getattr(self, "_obstacles", None):
            # 启动器还没把磁贴矩形报过来：退到右下角这块一定空着的地方。
            # 真机 1080p 实测磁贴最多铺到 59% 宽、47% 高，留足余量取 62%/55%。
            # 宁可让她在一块小地方溜达，也不要再压到卡片上。
            return (min(0.95, max(0.62, float(fx))),
                    min(0.92, max(0.55, float(fy))))
        if self._rect_free(box(cx, cy)):
            return (float(fx), float(fy))
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1),
                       (1, 1), (-1, 1), (1, -1), (-1, -1),
                       (2, 0), (-2, 0), (0, 2), (0, -2)):
            nx = max(s / 2.0, min(w - s / 2.0, cx + dx * s))
            ny = max(s, min(h - s * 0.15, cy + dy * s))
            if self._rect_free(box(nx, ny)):
                return (nx / w, ny / h)
        return None

    # ---- 状态
    def set_awake(self, awake):
        self._awake = bool(awake)
        if not self._awake:
            self._timer.stop()
            self._wake_timer.stop()
            self._top_timer.stop()
        else:
            self._top_timer.start()
            self._raise_to_top()
            self._kick(full=True)

    def _busy(self):
        """要不要连续出帧：只有走动和说话需要，静止/坐/睡都停表。"""
        return bool(self._walking or self._hold)

    def _ensure_running(self):
        """对齐定时器：忙时开连续节拍，闲时只留一个到下一事件的单次唤醒。"""
        self._schedule_timer(time.time())

    def _advance_flash(self, now):
        if self._flash and now >= self._flash_until:
            self._flash = ""
            return True
        return False

    def _advance_blink(self, now):
        """按墙钟推进眨眼状态：只返回开/闭，不产生任何重绘。

        原来 Blinker 依赖每帧 update(dt)，停表后时间会停；这里改成墙钟截止时间，
        静止时只有眨眼开始、眨眼结束两个时刻需要画一帧。
        """
        closed = bool(self._blink_until and now < self._blink_until)
        if self._blink_until and not closed:
            self._blink_until = 0.0
        if (not self._blink_until) and now >= self._blink_at:
            dur = self._rng.uniform(0.09, 0.14)
            if self._rng.random() < 0.18:
                dur += self._rng.uniform(0.07, 0.10)
            self._blink_until = now + dur
            self._blink_at = now + self._rng.uniform(2.4, 6.5)
            closed = True
        self._blink_closed = closed
        return closed

    def _idle_delay(self, now):
        """静止时下一次需要出帧还有多久；None 表示这期间不用醒（例如睡着不眨眼）。"""
        ds = []
        if self._flash and now < self._flash_until:
            ds.append(self._flash_until - now)
        mood = self._flash or self._mood
        if mood != "sleep" or self._blink_until:
            if self._blink_until:
                ds.append(self._blink_until - now)
            else:
                ds.append(self._blink_at - now)
        if not ds:
            return None
        return max(0.02, min(ds))

    def _schedule_timer(self, now=None):
        if not (self.rig and self._awake and self.isVisible()):
            self._timer.stop()
            self._wake_timer.stop()
            return
        now = time.time() if now is None else now
        if self._busy():
            self._wake_timer.stop()
            if not self._timer.isActive():
                self._last = now
                self._timer.setInterval(self._step_ms)
                self._timer.start(self._step_ms)
            return
        self._timer.stop()
        delay = self._idle_delay(now)
        if delay is None:
            self._wake_timer.stop()
            return
        self._wake_timer.start(max(20, int(round(delay * 1000.0))))

    def _kick(self, full=False, redraw=True):
        """状态/摆位变了：马上补一帧并重新排下一拍。"""
        if full:
            self._need_full = True
        now = time.time()
        self._advance_flash(now)
        self._advance_blink(now)
        if redraw and self.rig and self._awake and self.isVisible():
            self.update(self._dirty_now())
        self._schedule_timer(now)

    def _keep_on_top(self):
        """每拍把宠物提到首页子控件最上层，防止重建/新增的磁贴压住她。"""
        if self._awake and self.isVisible():
            self._raise_to_top()

    def _raise_to_top(self):
        """提到所有磁贴/占位上面；气泡再压在宠物上面。

        2.7.293 起舞台是透明叠加层，浮到磁贴上面也不会用不透明方块盖住
        磁贴内容（只有角色身体挡住的像素会被挡住），所以直接 raise_ 即可，
        不再需要 2.7.65~2.7.292 那套“沉到磁贴下面 + 烤父控件底盘”。
        """
        try:
            self.raise_()
            parent = self.parentWidget()
            if parent is None:
                return
            for w in parent.findChildren(
                    QWidget, "",
                    Qt.FindChildOption.FindDirectChildrenOnly):
                if w is self or not w.isVisible():
                    continue
                if getattr(w, "_pet_bubble", False):
                    w.raise_()
        except RuntimeError:
            pass

    def set_frames(self, frames):
        """和帧版 PetLayer 对齐的空实现：骨骼宠物不需要外面喂帧。"""
        return

    def has_frames(self):
        return bool(self.rig)

    def apply_state(self, msg):
        """插件发来的 {"state","to","flip","mood"}。"""
        if not isinstance(msg, dict):
            return
        if getattr(self, "_frozen", False) and not msg.get("_force"):
            return                     # 自检钉住姿态时不接受插件打扰
        state = str(msg.get("state") or "").strip()[:16]
        if state in ("idle", "sit", "sleep", "talk", "happy", "think", "greet"):
            self._state = state
            if state == "sit":
                self._mood = "sit"
            elif state == "sleep":
                self._mood = "sleep"
            elif state == "happy":
                self._mood = "happy"
            elif state == "think":
                self._mood = "think"
            else:
                self._mood = "idle"
        if state == "walk":
            self._state = "walk"
            # 站起来走：之前只改 _state 不改 _mood，坐着/睡着之后再来 walk
            # 会被下面的“坐着不挪窝”逻辑拦住，豆芽就永远不走了。
            self._mood = "idle"
        if self._mood == "sleep":
            # 睡着时眼睛本来就是闭的：不要为眨眼反复重绘；等醒来重新排。
            self._walking = False
            self._blink_until = 0.0
            self._blink_closed = False
            self._blink_at = time.time() + self._rng.uniform(1.5, 3.5)
        elif self._mood == "sit":
            self._walking = False
        to = msg.get("to")
        if isinstance(to, (list, tuple)) and len(to) == 2:
            try:
                spot = self._free_spot(float(to[0]), float(to[1]))
                if spot is None:            # 整屏都被磁贴占着：这一拍站着
                    raise ValueError("no free spot")
                self._tgt_frac = spot
                p = self.parentWidget()
                if p:
                    self._tx = self._tgt_frac[0] * p.width()
                    self._ty = self._tgt_frac[1] * p.height()
                # 坐着/躺着的时候不再挪窝：以前 mood=sit 但每 1~2 秒照样接一个
                # 走动目标，于是"坐着走"——舞台每帧换几何，父控件整窗重绘，
                # 单核实测 37%。姿态本身就意味着停住，目标先记着，站起来再走。
                self._walking = self._mood not in ("sit", "sleep")
            except (TypeError, ValueError):
                pass
        if msg.get("flip") is not None:
            self._flip = bool(msg.get("flip"))
        self._kick()

    def hold(self, on=True):
        """被叫住说话：停下、开嘴、转向屏幕中间。

        素材是侧 3/4 面朝右，靠 _flip 让豆芽"转过来对着人"：站在右半边就翻成
        朝左，站在左半边保持朝右。
        """
        self._hold = bool(on)
        self.talk.set_active(self._hold)
        if self._hold:
            self._walking = False
            self._state = "talk"
            p = self.parentWidget()
            if p is not None:
                self._flip = (self._ax > p.width() / 2.0)
        self._kick()

    def flash_mood(self, name, ms=2600):
        """临时换个表情再自己回去（回答带 [mood:...] 时用）。

        单独走一条字段而不是改 _mood：插件下一拍还会发状态，改 _mood 会被
        立刻覆盖，表情就闪不出来。
        """
        name = str(name or "").strip().lower()
        if name not in ("happy", "think", "sleep"):
            return
        self._flash = name
        self._flash_until = time.time() + max(0.3, float(ms) / 1000.0)
        self._kick()

    def unhold(self):
        self.hold(False)

    # ---- 摆位
    def attach(self, parent):
        self.setParent(parent)
        self._dirty = QRect()
        self.place(*self._frac)
        self.show()
        self._raise_to_top()
        # 等首页布局完成后再定位/露脸：attach 是在 _build_home 里调的，那时
        # 磁贴刚 addWidget、父控件可能还是 0x0，当场算出来的位置会落在左上角。
        self.hide()
        self._timer.stop()
        self._wake_timer.stop()
        QTimer.singleShot(160, self._restore_safe)

    def _restore_safe(self):
        """延迟回来：布局跑完后按真实父尺寸重新定位并置顶。"""
        try:
            self.show()
            self.place(*self._frac)
            self._raise_to_top()
        except RuntimeError:                      # 这期间首页重建/换了宠物
            return
        self._kick(full=True)

    def place(self, fx=0.5, fy=0.8):
        spot = self._free_spot(float(fx), float(fy))
        if spot is not None:
            fx, fy = spot
        self._frac = (float(fx), float(fy))
        p = self.parentWidget()
        if p:
            self._ax = self._frac[0] * p.width()
            self._ay = self._frac[1] * p.height()
        self._tx, self._ty = self._ax, self._ay
        self._place_widget(recenter=True)
        self._need_full = True
        self._kick(full=True)

    def _place_widget(self, recenter=False):
        """舞台跟着锚点走：只在角色要走出舞台内区时才整块挪一次。"""
        p = self.parentWidget()
        if p is None or not self._stage:
            return False
        pw, ph = p.width(), p.height()
        sw = self._stage
        lx = self._ax - self.x()          # 角色框底边中点在舞台内的位置
        ly = self._ay - self.y()
        # 角色的 s×s 外框（再带 pad 留白）必须完整落在舞台内。
        # 2.7.293 改成透明叠加层后，舞台超出角色的部分不再有底色可透；
        # 之前纵向允许 ly 低到 0.22sw（≈0.42s），角色往上走时头顶会被舞台
        # 顶边直接裁掉，真机上只剩下半截。横向同理，不能只看锚点不看外框。
        s = float(self._size_px)
        pad = max(8, int(round(s * 0.06)))
        half = s / 2.0
        if (not recenter
                and half + pad <= lx <= sw - half - pad
                and s + pad <= ly <= sw - pad):
            return False
        if not recenter and time.time() - getattr(self, "_moved_t", 0.0) < 1.5:
            return False
        # 横向锚点在舞台居中；纵向还要往上留出整只身高 s，所以锚点放在
        # 安全内区 [s+pad, sw-pad] 的中点 (s+sw)/2，而不是 0.52sw
        # （0.52sw≈0.99s，连开机居中都会顶到舞台顶边）。
        ox = int(round(self._ax - sw * 0.5))
        oy = int(round(self._ay - (s + sw) * 0.5))
        ox = max(0, min(ox, max(0, pw - sw)))
        oy = max(0, min(oy, max(0, ph - sw)))
        moved = (ox, oy) != (self.x(), self.y())
        if moved:
            # 舞台挪位时显式刷新旧几何：透明子控件移走后，旧位置必须让首页
            # 重新画底下的壁纸/磁贴，否则旧帧可能残留（每 1.5 秒最多一次）。
            old = self.geometry()
            self.setGeometry(ox, oy, sw, sw)
            try:
                p.update(old)
            except RuntimeError:
                pass
            self._moved_t = time.time()
        if moved:
            # 新舞台位置整块都要重画，避免残留旧位置的像素。
            self._need_full = True
            self._last_bbox = QRect()
        return True

    def _rescale_to(self, height_ref):
        """按首页真实高度重算尺寸；舞台、脏矩形、底盘一起跟着重置。"""
        h = float(height_ref) or REF_HEIGHT
        self._ref_h = height_ref
        size = max(120, min(900, int(round(self._cfg_size * (h / REF_HEIGHT)))))
        if size == self._size_px and self._stage:
            return
        self._size_px = size
        self._scale = size / 768.0
        self._stage = int(round(size * STAGE_F))
        self.setFixedSize(self._stage, self._stage)
        p = self.parentWidget()
        if p:
            self._ax = min(max(self._ax, size * 0.5), p.width() - size * 0.5)
            self._ay = min(max(self._ay, size), p.height())
        self._dirty = QRect()
        self._last_bbox = QRect()
        self._need_full = True
        self._place_widget(recenter=True)

    def setFlip(self, flip):
        self._flip = bool(flip)

    # ---- 节拍
    def _on_tick(self):
        """连续节拍：只在走动/说话时开，无事可动就停表。"""
        if not self.rig or not self.isVisible() or not self._awake:
            self._schedule_timer()
            return
        if not self._busy():
            self._schedule_timer()
            return
        _t0 = time.perf_counter()
        try:
            self._run_frame(active=True)
        finally:
            if os.environ.get("FNOS_TV_PET_DEBUG"):
                self._tick_ms = getattr(self, "_tick_ms", 0.0) + (time.perf_counter() - _t0)
                self._tick_n = getattr(self, "_tick_n", 0) + 1
                if self._tick_n % 150 == 0:
                    print("[pet-tick] 每拍 %.2f ms（tick 回调本身，不含排队绘制）"
                          % (self._tick_ms * 1000 / 150), flush=True)
                    self._tick_ms = 0.0

    def _on_wake(self):
        """静止时的单次唤醒：眨眼开始/结束、临时表情到期。只画这一帧。"""
        if not self.rig or not self.isVisible() or not self._awake:
            return
        if self._busy():
            self._on_tick()
            return
        self._run_frame(active=False)

    def _maybe_shoo(self, now):
        """压在磁贴上了就自己让开；走动中不动目标，免得跟插件路径打架。"""
        if (self._walking or self._hold
                or now - getattr(self, "_shoo_t", 0.0) <= 2.0
                or self._rect_free(self.pet_rect())):
            return False
        spot = self._free_spot(self._frac[0], self._frac[1])
        par = self.parentWidget()
        if spot is None or par is None:
            return False
        self._shoo_t = now
        self._tgt_frac = spot
        self._tx = spot[0] * par.width()
        self._ty = spot[1] * par.height()
        self._state = "walk"
        self._walking = True
        return True

    def _run_frame(self, active=True):
        now = time.time()
        dt = min(0.05, max(0.001, now - self._last)) if active else 0.0
        self._last = now

        # 首页布局（或分辨率）变了就重新算尺寸：attach 那一刻首页常常还是
        # 640x480，按它算出来的宠物只有百来像素（真机 4K 上比壁纸里的猫还小）。
        p = self.parentWidget()
        ph = p.height() if p else 0
        if ph > 480 and abs(ph - getattr(self, "_ref_h", 0)) > 4:
            self._rescale_to(ph)
            self._need_full = True
            self._last_bbox = QRect()

        if active:
            # 真正的帧率闸：Qt 的定时器会提前一点触发，不管就会跑到 78fps 白烧 CPU
            if now - self._t_frame < self._step_ms / 1000.0 * 0.9:
                return
            self._t_frame = now
            self.ticks += 1
            if os.environ.get("FNOS_TV_PET_DEBUG") and self.ticks % 150 == 0:
                print("[pet-dbg] ticks=%d paints=%d stage=%d size=%.0f mood=%s"
                      % (self.ticks, self.paints,
                         self._stage, self._size_px, self._mood), flush=True)
            self._anim_t += dt
            self._advance_flash(now)
            self._advance_blink(now)

            if self._mood in ("sit", "sleep"):
                self._walking = False
            if self._walking and not self._hold:
                dx, dy = self._tx - self._ax, self._ty - self._ay
                dist = (dx * dx + dy * dy) ** 0.5
                step = self._speed * dt
                if abs(dx) > 1.0:
                    self._flip = dx < 0
                if dist <= max(1.0, step):
                    self._ax, self._ay = self._tx, self._ty
                    self._walking = False
                else:
                    self._ax += dx / dist * step
                    self._ay += dy / dist * step
                self._place_widget()
            self._maybe_shoo(now)

            self.talk.update(dt)
            self.drift_phase += dt * 0.9
            self.update(self._dirty_now())
            # 走完/说完这一拍立刻切回单次唤醒；还在忙就保持连续节拍。
            self._schedule_timer(now)
            return

        # ---- 静止态单次唤醒：只处理到期的眨眼/表情，不推进呼吸/位移/口型
        self._advance_flash(now)
        self._advance_blink(now)
        self.update(self._dirty_now())
        self._schedule_timer(now)

    def _sprite_rect(self):
        """角色在舞台坐标里的外框（带余量，盖住阴影/围巾/漂移/小角度旋转）。"""
        s = float(self._size_px)
        lx = self._ax - self.x()
        ly = self._ay - self.y()
        pad = max(8, int(round(s * 0.06)))
        r = QRect(int(math.floor(lx - s / 2.0)) - pad,
                  int(math.floor(ly - s)) - pad,
                  int(math.ceil(s)) + pad * 2,
                  int(math.ceil(s)) + pad * 2)
        return r.intersected(QRect(0, 0, self._stage, self._stage))

    def _dirty_now(self):
        """只重画角色上一帧到这一帧的外框并集。

        舞台是透明叠加层，像素其实只有角色占的那一块在变。原来每帧重画整块
        1368² 舞台，4K 合成器要处理 4 倍多的像素；现在走路时也只刷新角色框
        （约 800²），眨眼/表情各一帧更省。舞台挪位、换尺寸时才整块刷新
        （_need_full）。
        """
        if self._need_full:
            self._need_full = False
            self._last_bbox = QRect()
            return QRect(0, 0, self._stage, self._stage)
        now = self._sprite_rect()
        old = self._last_bbox
        self._last_bbox = QRect(now)
        if old.isNull() or not now.isValid():
            return now
        return now.united(old)

    def paintEvent(self, ev):
        if not self.rig:
            return
        self.paints += 1
        if os.environ.get("FNOS_TV_PET_NOPAINT"):
            return
        _t_paint = time.perf_counter()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        # 透明叠加层：不填底、不盖磁贴，只画角色本体；透明区域由 Qt 合成时
        # 透出下面的壁纸和磁贴，磁贴焦点高亮/数字刷新不受影响。
        t = self._anim_t
        mood = self._flash or self._mood
        drift = 2.2 * (0.5 + 0.5 * math.sin(self.drift_phase))
        pose = self.rig.pose(t, mood=mood, blink=bool(self._blink_closed),
                             mouth_open=self.talk.value, drift=drift / self._scale)
        lx = self._ax - self.x()
        ly = self._ay - self.y()
        painter.translate(lx - self._size_px / 2.0, ly - self._size_px)
        if self._flip:
            painter.translate(self._size_px, 0)
            painter.scale(-1, 1)
        self.rig.draw(painter, pose, self._scale)
        painter.end()
        if os.environ.get("FNOS_TV_PET_DEBUG"):
            self._paint_ms = getattr(self, "_paint_ms", 0.0) + (time.perf_counter() - _t_paint)
            if self.paints % 150 == 0:
                print("[pet-paint] 每帧绘制 %.2f ms（最近 150 帧均值）"
                      % (self._paint_ms * 1000 / 150), flush=True)
                self._paint_ms = 0.0
        self._dirty = QRect(0, 0, self._stage, self._stage)

    def invalidate_bg(self):
        """旧接口兼容：不再烤父控件底图；挂件/换肤后整块重画一帧并保持置顶。"""
        self._need_full = True
        self._raise_to_top()
        self._kick(full=True)
