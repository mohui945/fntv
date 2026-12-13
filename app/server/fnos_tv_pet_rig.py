#!/usr/bin/env python3
"""B 档桌宠层：部件骨架 + 时间轴驱动，替代 PetLayer 的整帧贴图。

和 PetLayer（`fnos_tv_pet.py`）的区别：
  * 不再"状态 → 帧序列"，只有三张部件贴图 + 表情小片，动作全由时间算出来。
    60fps 和 30fps 下动作速率一致，掉帧只掉流畅度，不掉节奏。
  * 舞台（stage）固定不动，精灵在舞台内部走，控件本身只在走到边缘时**整块挪一次**。
    真机实测（4K、Vega8、Ryzen 3500U）：每帧 setGeometry 会让 Qt 把父控件那块
    4K 背景重绘一次，60fps 下首页 paintEvent 被叫 50 次/秒（实测 17.6%，真实首页
    36%）。改成固定舞台后首页 paintEvent 降到 0.1 次/秒，这笔开销直接归零。
  * 舞台是不透明控件（WA_OpaquePaintEvent）：底盘从父控件抓一张缓存、只按脏矩形
    重贴，父控件再也不必为宠物重绘。
  * 位移是浮点的，只在舞台重定位那一下取整：60fps 下也是连续移动，不跳格。
  * 节拍分两档：动/说话 60fps，站着呼吸 30fps。

对外接口与 PetLayer 对齐（configure / set_awake / apply_state / place / attach /
hold / unhold / size_px），另外多一个 pet_rect()：气泡按"角色实际占的框"定位，
而不是按舞台。
"""
from __future__ import annotations

import math
import os
import time

from PyQt6.QtCore import QPoint, QRect, QRectF, Qt, QTimer
from PyQt6.QtGui import QColor, QImage, QPainter, QRegion
from PyQt6.QtWidgets import QWidget

from pet_rig import Blinker, DouyaRig, Talker

REF_HEIGHT = 2160.0
ASSET_REL = os.path.join("assets", "pet_douya")
# 舞台相对角色尺寸的倍数。太小 → 走两步就要整块挪一次（每挪一次要重贴一张底）；
# 太大 → 每次重抓底图更贵、盖住的磁贴更多。1.9 时单次可连续走 ~0.9 个身位。
STAGE_F = 1.9
# 底盘刷新：舞台不动，底下的磁贴（系统监控那类）还在变，隔一会儿重抓一张。
BG_REFRESH = 5.0
BG_MIN_GAP = 0.35            # 两次抓底的最小间隔，防止插件刷屏把 CPU 抽干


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
    MOVE_MS = 16                 # 动/说话：60fps
    IDLE_MS = 33                 # 站着呼吸：30fps
    # 拼底盘时，任何一只宠物都不能被烤进背景里（见 _grab_bg）。以前只跳
    # "child is self"，首页重建时留下的另一只旧宠物会被当背景烤一遍——它停在
    # 旧帧上、尺寸还是按错误的父高算的，于是屏幕上多出一只放大好几倍、被洗成
    # 灰白的人形，而且越看越像"宠物旁边挂了一块白"。类属性是给残留实例兜底的。
    _pet_no_bake = True

    def __init__(self, asset_dir=None, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        # 不透明是关键：Qt 因此不会在宠物底下重画父控件（见文件头说明）
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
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
        self._bg = None
        self._bg_dirty = True
        self._bg_t = 0.0
        self._dirty = QRect()        # 上一帧画过的角色框，用来合并脏矩形
        self.paints = 0
        self._t_frame = -1.0
        self.ticks = 0

        self.blink = Blinker()
        self.talk = Talker()
        self._t0 = time.time()
        self._last = time.time()
        self.drift_phase = 0.0

        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(self.IDLE_MS)
        self._timer.timeout.connect(self._on_tick)

        self._top_timer = QTimer(self)
        self._top_timer.setInterval(3000)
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
        self._ref_h = int(round(h)) if h > 480 else 0
        self._speed = max(60.0, min(900.0, float(speed or 210))) * (h / REF_HEIGHT)
        self._size_px = max(120, min(900, int(round(self._cfg_size * (h / REF_HEIGHT)))))
        self._scale = self._size_px / 768.0
        self._stage = int(round(self._size_px * STAGE_F))
        self.setFixedSize(self._stage, self._stage)
        self._bg_dirty = True
        self._dirty = QRect()
        # 舞台尺寸变了就得重新按锚点摆一次
        self._place_widget(recenter=True)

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
        self._bg_dirty = True
        self._shoo_t = 0.0              # 立刻做一次“该不该让开”的判断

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
            self._top_timer.stop()
        else:
            self._top_timer.start()
            self._ensure_running()

    def _ensure_running(self):
        if self.rig and self._awake and not self._timer.isActive():
            self._last = time.time()
            self._timer.start()

    def _keep_on_top(self):
        """沉到最底，不是浮到最上。

        这名字是历史叫法。真机 2026-12-12：豆芽一直坐在天气卡正中，「10」和
        「湿度」被挡掉一半，仪表盘干脆整块退成「加载中…」——因为她舞台是
        一块不透明的方块，浮在磁贴上面时，磁贴那几行像素就被她的底盘顶掉了，
        而底盘是几秒前抓的旧帧，于是文字错位、数字消失。
        换成永远待在磁贴下面：磁贴自己画自己的，谁都不会被盖；她走到磁贴
        后面就自然躲进去，停在空白处还是看得见。从根上不用再管底盘和磁贴对齐。
        """
        if self._awake and self.isVisible():
            self._sink_below_tiles()

    def _sink_below_tiles(self):
        """压到磁贴下面，但**不沉到背景下面**。

        2.7.65/2.7.66 真机：直接 self.lower() 会一路沉到首页的背景层底下，
        整只豆芽就彻底看不见了（连抓三张都不在画面上）。这里先 raise 回顶层，
        再把所有磁贴类兄弟重新提上来——顺序就变成 背景 < 宠物 < 磁贴，
        她走到磁贴后面被实心卡片自然挡住，站在空白处照样看得见。
        """
        try:
            self.raise_()
            parent = self.parentWidget()
            if parent is None:
                return
            for w in parent.findChildren(QWidget):
                if type(w).__name__ in ("PluginTile", "AppTile", "TileButton"):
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
        self._ensure_running()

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
        self._ensure_running()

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
        self._ensure_running()

    def unhold(self):
        self.hold(False)

    # ---- 摆位
    def attach(self, parent):
        self.setParent(parent)
        self._bg_dirty = True
        self._dirty = QRect()
        self.place(*self._frac)
        self.show()
        self._sink_below_tiles()    # 磁贴下面、背景上面（见 _sink_below_tiles）
        # 首帧之前得有底盘：不透明控件里画"透明"就是一片花。
        # 但**不能当场抓**——attach 是在首页 _build_home 里调的，磁贴刚 addWidget、
        # 还没走完布局和首帧绘制，这时候抓到的是空白，烤进底盘就等于把磁贴盖白
        # （真机 2026-12-12 点「恢复默认布局」后磁贴上方那条白块就是这个）。
        # 等两拍再抓；这段时间宠物本身还没显示，不会闪。
        self.hide()
        QTimer.singleShot(160, self._restore_safe)
        self._ensure_running()

    def _restore_safe(self):
        """延迟回来：先露脸，再按已经画好的磁贴抓底盘。

        顺序不能反。2.7.65~2.7.67 真机三版都「装了看不见」，就是这里先抓底盘再
        show()：_grab_safe() 一旦抛出 RuntimeError 之外的异常（换了不透明绘制之后
        抓图路径就不一样了），show() 永远执行不到，宠物一直停在 attach 里的 hide
        状态——面板上开关是开的、贴图也部署了，屏幕上就是没人。现在先 show，
        抓底盘单独包一层，抓不到只是底盘空白，不影响她出场。
        """
        try:
            self.show()
            # attach() 是在 _build_home 里调的，那时首页刚 addWidget、父控件还是
            # 0x0，place() 算出来的位置是 (0,0)——真机 2026-12-12 上她一直卡在
            # 左上角被仪表盘磁贴压着，日志里 geometry 永远是 QRect(0,0,684,684)。
            # 等这一拍布局已经跑完，用真实尺寸再定一次位，她才会落到右下空地。
            self.place(*self._frac)
            self._sink_below_tiles()
        except RuntimeError:                      # 这期间首页重建/换了宠物
            return
        try:
            self._grab_safe()
        except Exception:
            pass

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

    def _place_widget(self, recenter=False):
        """舞台跟着锚点走：只在角色要走出舞台内区时才整块挪一次。"""
        p = self.parentWidget()
        if p is None or not self._stage:
            return False
        pw, ph = p.width(), p.height()
        sw = self._stage
        lx = self._ax - self.x()          # 角色框底边中点在舞台内的位置
        ly = self._ay - self.y()
        # 内区：横向中间 ±30%，纵向 32%~72%
        # 内区放宽到 ±42%、纵向 22%~80%：真机上插件每 1~2 秒换一个目标点，
        # 内区太窄时角色在舞台里走两步就顶到边，舞台跟着整块挪——每挪一次
        # 父控件就要重画整窗，单核实测 35%。挪一次最少隔 1.5 秒，别来回抖。
        margin_x = sw * 0.42
        if (not recenter
                and sw * 0.5 - margin_x <= lx <= sw * 0.5 + margin_x
                and sw * 0.22 <= ly <= sw * 0.80):
            return False
        if not recenter and time.time() - getattr(self, "_moved_t", 0.0) < 1.5:
            return False
        ox = int(round(self._ax - sw * 0.5))
        oy = int(round(self._ay - sw * 0.52))
        ox = max(0, min(ox, max(0, pw - sw)))
        oy = max(0, min(oy, max(0, ph - sw)))
        moved = (ox, oy) != (self.x(), self.y())
        if moved:
            # 舞台是不透明方块：它挪位之后，原位置那块像素得由父控件负责重新画。
            # 只 setGeometry 的话，Qt 会请求父控件重绘旧区域，但这条路径在
            # "父控件也是 WA_OpaquePaintEvent + 有合成器" 的组合下会被吞掉两次
            # （真机 2026-12-12：豆芽明明已经走到左下角，屏幕上却还挂着天气卡上
            # 一块白方框加一个豆芽的旧影，只有 xrefresh 才擦掉）。所以这里显式
            # 把旧几何交给父控件刷新一次——每次挪位只多一次小区域重绘。
            old = self.geometry()
            self.setGeometry(ox, oy, sw, sw)
            try:
                p.update(old)
            except RuntimeError:
                pass
            self._moved_t = time.time()
        self._bg_dirty = True             # 换地方了，底盘要重抓
        if moved and self.isVisible():
            self._grab_bg()               # 立刻补一张，否则这一帧会闪一下旧底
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
        self._bg = None
        self._place_widget(recenter=True)

    def setFlip(self, flip):
        self._flip = bool(flip)

    # ---- 节拍
    def _on_tick(self):
        if not self.rig or not self.isVisible():
            return
        _t0 = time.perf_counter()
        try:
            self._on_tick_body()
        finally:
            if os.environ.get("FNOS_TV_PET_DEBUG"):
                self._tick_ms = getattr(self, "_tick_ms", 0.0) + (time.perf_counter() - _t0)
                self._tick_n = getattr(self, "_tick_n", 0) + 1
                if self._tick_n % 150 == 0:
                    print("[pet-tick] 每拍 %.2f ms（tick 回调本身，不含排队绘制）"
                          % (self._tick_ms * 1000 / 150), flush=True)
                    self._tick_ms = 0.0

    def _on_tick_body(self):
        now = time.time()
        dt = min(0.05, max(0.001, now - self._last))
        self._last = now
        t = now - self._t0

        # 首页布局（或分辨率）变了就重新算尺寸：attach 那一刻首页常常还是
        # 640x480，按它算出来的宠物只有百来像素（真机 4K 上比壁纸里的猫还小）。
        p = self.parentWidget()
        ph = p.height() if p else 0
        if ph > 480 and abs(ph - getattr(self, "_ref_h", 0)) > 4:
            self._rescale_to(ph)

        busy = self._walking or self._hold
        want = self.MOVE_MS if busy else self.IDLE_MS
        if self._timer.interval() != want:
            self._timer.setInterval(want)
        # 真正的帧率闸：Qt 的定时器会提前一点触发，不管就会跑到 78fps 白烧 CPU
        if t - self._t_frame < want / 1000.0 * 0.9:
            return
        self._t_frame = t
        self.ticks += 1
        if os.environ.get("FNOS_TV_PET_DEBUG") and self.ticks % 150 == 0:
            print("[pet-dbg] ticks=%d paints=%d bg=%s stage=%d size=%.0f mood=%s"
                  % (self.ticks, self.paints, "ok" if self._bg is not None else "none",
                     self._stage, self._size_px, self._mood), flush=True)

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

        # 底盘：舞台不动，底下的磁贴却会变（系统监控的数字），隔一会儿重抓一张。
        # 真机实测：抓一次只 2ms，但会连累整窗重绘，**频率一高就爆**——1.2 秒一次
        # 是 40% 单核，5 秒一次是 0%。所以只在站定时刷新，走动时不刷。
        # 磁贴被重建/换位了：烤好的底图已经过期，别等 5 秒那一趟，当场重抓。
        # 压在磁贴上就自己让开：布局换过一次、磁贴临时显示出来时都可能是这情况。
        # 只在站定时做，走动中挪目标会跟插件给的路径打架。
        if (not self._walking and now - getattr(self, "_shoo_t", 0.0) > 2.0
                and not self._rect_free(self.pet_rect())):
            spot = self._free_spot(self._frac[0], self._frac[1])
            par = self.parentWidget()
            if spot is not None and par is not None:
                self._shoo_t = now
                self._tgt_frac = spot
                self._tx = spot[0] * par.width()
                self._ty = spot[1] * par.height()
                self._state = "walk"
                self._walking = True
        if (not self._bg_dirty
                and self._sibling_sig() != getattr(self, "_bg_sig", None)):
            self._bg_dirty = True
        if (not self._bg_dirty and not self._walking
                and (now - self._bg_t) > BG_REFRESH):
            self._bg_dirty = True
        if self._bg_dirty and self.isVisible() and (now - self._bg_t) >= BG_MIN_GAP:
            self._grab_bg()

        self.blink.update(dt)
        if self._flash and time.time() > self._flash_until:
            self._flash = ""
        self.talk.update(dt)
        self.drift_phase += dt * (0.9 if busy else 0.45)
        self.update(self._dirty_now())

    def _dirty_now(self):
        """整块舞台一起重画。

        真机（Ryzen 3500U / 1440p / Qt6.4）实测：只重画角色那一小块时，**只要这块
        矩形每帧在动**，launcher 就吃 22% 单核；改成固定整块舞台（面积还大 3 倍）
        直接掉到 0%。Qt 的 backing store 遇上"移动中的脏区"要走慢路径，跟面积
        关系不大。所以这里宁可多贴一张底，也别让脏矩形跟着角色跑。
        """
        return QRect(0, 0, self._stage, self._stage)

    # ---- 画
    def paintEvent(self, ev):
        if not self.rig:
            return
        self.paints += 1
        if os.environ.get("FNOS_TV_PET_NOPAINT"):
            return
        _t_paint = time.perf_counter()
        rect = ev.rect()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        # 补底：只补脏的那一块，底盘是缓存的（paintEvent 里绝不能 grab，会递归重绘）
        if self._bg is not None:
            # 底盘按**物理像素**存（st×dpr），逻辑坐标到像素的换算在这里显式做。
            # 不靠 QImage.devicePixelRatio 是因为 drawImage(rect, img, rect) 的源矩形
            # 按图像像素解释：底盘放大到 dpr 倍却还按逻辑矩形取源，只会画出左上角
            # 一块被放大 1.5 倍的旧画面——那就是"屏幕上多出一层放大磁贴"的来源。
            d = float(getattr(self, "_bg_dpr", 1.0) or 1.0)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
            painter.drawImage(
                QRectF(rect), self._bg,
                QRectF(rect.x() * d, rect.y() * d, rect.width() * d, rect.height() * d))
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        else:
            # 还没有底板（首页刚开始布局）：填页面底色，别让不透明控件露出
            # 一块没画过的白——那是"白块"最丑的一种形态。
            painter.fillRect(rect, QColor("#141518"))

        t = time.time() - self._t0
        mood = self._flash or self._mood
        drift = 2.2 * (0.5 + 0.5 * math.sin(self.drift_phase))
        pose = self.rig.pose(t, mood=mood, blink=bool(self.blink.queue),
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

    def _sibling_sig(self):
        """底盘里有哪些兄弟、各自在哪——任何一条变了，烤好的底图就过期。

        真机 2026-12-12：面板点「恢复默认布局」后磁贴整体换位（相册从第 3 行
        回到第 1 行、仪表盘换列），宠物底盘还是旧的那张，上面烤着原来那块空
        背景，于是磁贴上方被贴了一块白底、十几秒不消失。磁贴对象是重建的、
        几何也全变了，把这些都算进指纹里就能当场发现，不用等 5 秒的定时刷新。
        """
        p = self.parentWidget()
        if p is None:
            return ()
        out = []
        try:
            for child in p.findChildren(
                    QWidget, "",
                    Qt.FindChildOption.FindDirectChildrenOnly):
                if child is self or not child.isVisible():
                    continue
                if _touches_pet(child):
                    continue
                g = child.geometry()
                out.append((id(child), g.x(), g.y(), g.width(), g.height()))
        except RuntimeError:                      # 首页正在重建，这一拍跳过
            return ()
        return tuple(out)

    @staticmethod
    def _bg_looks_empty(img):
        """抓到的到底是"还没画"还是真背景：整块透明、或一片死白都算失败。

        采样 64 点就够判断——真首页是深色壁纸 + 深色磁贴，不可能 90% 是白的。
        """
        st = img.width()
        if st <= 0:
            return True
        step = max(1, st // 8)
        white = total = 0
        for y in range(step // 2, st, step):
            for x in range(step // 2, st, step):
                c = img.pixelColor(x, y)
                total += 1
                if (c.alpha() == 0
                        or (c.red() > 246 and c.green() > 246 and c.blue() > 246)):
                    white += 1
        return total > 0 and white >= total * 0.9

    def _bg_stat(self, img):
        """给"底盘被判空白"配一句人话：白/黑占比、跟旧底比的跳变点数。

        没有这行日志时只能看到"抓成空白（第 N 次）"，分不清是"磁贴正在重绘"
        还是"父控件根本没画背景"——后者是代码问题，前者等一拍就好。
        """
        try:
            st = img.width()
            step = max(1, st // 48)
            white = black = total = jumped = 0
            old = getattr(self, "_bg", None)
            same_old = old is not None and old.width() == st
            for y in range(0, st, step):
                for x in range(0, st, step):
                    c = img.pixelColor(x, y)
                    total += 1
                    w = c.red() > 236 and c.green() > 236 and c.blue() > 236
                    if w:
                        white += 1
                    elif c.red() < 12 and c.green() < 12 and c.blue() < 12:
                        black += 1
                    if w and same_old:
                        o = old.pixelColor(x, y)
                        if not (o.red() > 236 and o.green() > 236 and o.blue() > 236):
                            jumped += 1
            if not total:
                return ""
            return "（白 %d%% 黑 %d%% 跳变 %d/%d 点）" % (
                white * 100 // total, black * 100 // total, jumped, total)
        except Exception:
            return ""

    def _grab_safe(self):
        """延迟抓底用：控件在这期间可能已经被销毁（首页重建/换宠物）。"""
        try:
            if self.isVisible():
                self._grab_bg()
        except RuntimeError:
            pass

    def _bg_suspect(self, img):
        """这张底可不可信：整块空白，或者"本来有东西的地方这次变白了"。

        首页的磁贴是子控件，各自按自己的节奏重绘（系统监控 2 秒一次、天气 30 秒
        一次）。正好在它重绘的那一瞬去 render，拿回来是一块纯白——拼进舞台就是
        豆芽旁边一条白条，而且会跟着舞台一起挪，要 5 秒后才消失。真机上见过。
        """
        st = img.width()
        step = max(1, st // 48)
        white = black = total = 0
        jumped = 0
        old = getattr(self, "_bg", None)
        same_old = old is not None and old.width() == st
        for y in range(0, st, step):
            for x in range(0, st, step):
                c = img.pixelColor(x, y)
                total += 1
                w = c.red() > 236 and c.green() > 236 and c.blue() > 236
                if w:
                    white += 1
                elif c.red() < 12 and c.green() < 12 and c.blue() < 12:
                    black += 1
                if w and same_old:
                    o = old.pixelColor(x, y)
                    if not (o.red() > 236 and o.green() > 236 and o.blue() > 236):
                        jumped += 1        # 旧底这里不是白的，新的白了 → 可疑
        if total == 0:
            return False
        if (white + black) >= total * 0.9:
            return True
        return jumped > total * 0.02

    def _grab_bg(self):
        """抓一张舞台底下的父控件背景。舞台不动，所以抓到就能一直用。"""
        p = self.parentWidget()
        if not p or self._stage <= 0:
            return
        st = self._stage
        try:
            # 底盘＝"首页那一整块，但不含宠物自己"。三条路都试过：
            #   * p.grab()：同步重绘整张 4K 底图，每帧一次 48% CPU；
            #   * render 不带子控件：首页磁贴全是子控件，会被抠成黑洞；
            #   * 藏起自己再 render（隐→渲染→显）：Qt 会连带重排整个窗口，
            #     实测每次抓底要几百毫秒（37% CPU）。
            # 所以自己拼：先画父控件那一层底，再把兄弟控件逐个贴上去，跳过自己。
            gx, gy = self.x(), self.y()
            # 4K 上 Qt 的 devicePixelRatio 是 1.5（Xft.dpi=144）。底盘必须按物理像素
            # 建图再让画笔缩放，否则 1x 的图被 dpr 拉大：字糊、卡片边缘发虚，
            # 而且只要有人拿逻辑矩形当源矩形取，就会画成"放大版旧画面"。
            dpr = float(self.devicePixelRatioF() or 1.0)
            img = QImage(int(round(st * dpr)), int(round(st * dpr)),
                         QImage.Format.Format_ARGB32_Premultiplied)
            img.fill(0)
            pa = QPainter(img)
            pa.scale(dpr, dpr)          # 之后一律按逻辑坐标画，和控件坐标系一致
            pa.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            # 背景那一层绝不能问 p.render 要：舞台是不透明方块，压住磁贴时 Qt 认为
            # 被遮住的那块不用画，父控件拷回来的就是一片白（真机 2026-12-12 实物：
            # 天气卡上半个"10°C"被一块白方框盖住，豆芽站在白里）。
            # 首页的背景是我们自己画的（见 launcher 的 apply_tv_background：
            # 底色 #141518 + bg.jpg 按宽度铺满 16:9、垂直居中），这里照着同一套
            # 规矩重画一遍，跟 backing store 里有什么毫无关系。
            pa.fillRect(QRect(0, 0, st, st), QColor("#141518"))
            bgpm = getattr(p, "_bg", None)
            pw, ph = p.width(), p.height()
            if bgpm is not None and not bgpm.isNull() and pw > 0 and ph > 0:
                dw = pw
                dh = int(dw * 9 / 16)
                oy = (ph - dh) // 2
                cache = getattr(p, "_bg_cache", None)
                if cache is None or getattr(p, "_bg_cache_size", None) != (dw, dh):
                    cache = bgpm.scaled(dw, dh,
                                        Qt.AspectRatioMode.IgnoreAspectRatio,
                                        Qt.TransformationMode.SmoothTransformation)
                    p._bg_cache = cache
                    p._bg_cache_size = (dw, dh)
                if cache is not None and not cache.isNull():
                    pa.drawPixmap(QRect(0, 0, st, st), cache,
                                  QRect(gx, gy - oy, st, st))
            else:
                # 万一拿不到首页的背景图（别的页面），退回老办法：只画它自己的
                # paint。**绝不能带 DrawWindowBackground** —— 那会先拿控件的调色板
                # 背景（白 241,241,241）铺满整块，于是底盘 90% 是白的，被 _bg_suspect
                # 一路判"空白"：真机 2026-12-12 整场 42556 次、一次都没成功过，
                # 宠物永远顶着最早那一帧，磁贴一换位就露馅（屏幕上一层层叠画面）。
                p.render(pa, QPoint(0, 0), QRegion(QRect(gx, gy, st, st)),
                         QWidget.RenderFlag(0))
            for child in p.findChildren(
                    QWidget, "",
                    Qt.FindChildOption.FindDirectChildrenOnly):
                if child is self or not child.isVisible():
                    continue
                if _touches_pet(child):   # 气泡/别的宠物实例：别把它们烤进底
                    continue
                r = child.geometry()
                if not r.intersects(QRect(gx, gy, st, st)):
                    continue
                # 磁贴（天气、仪表盘）是半透明卡片：背景那一层已经是自己画的，
                # 这里只能画"控件自身"，绝对不能带 DrawWindowBackground ——
                # 带上它，Qt 会先拿控件的窗口背景（palette 的白）铺一遍，
                # 半透明卡片就变成了 241,241,241 的白底，整块舞台白成一片
                # （真机 2026-12-12 抓到：底盘中心 rgba=241,241,241,255）。
                # 也不能用 child.grab()：grab 同样会连背景一起画成不透明白。
                pa.save()
                pa.setClipRect(r.translated(-gx, -gy))
                child.render(pa, r.topLeft() - QPoint(gx, gy), QRegion(),
                             QWidget.RenderFlag.DrawChildren)
                pa.restore()
            pa.end()
            # 抓到的底不能盲信：首页那几个磁贴是子控件，render 它们的时候如果
            # 正好在重绘（系统监控每 2 秒刷数字、天气每 30 秒刷），拿到的是一块
            # 纯白——贴上去就是豆芽背后挂一条白条，一直到 5 秒后才换。真机见过。
            if self._bg_suspect(img):
                self._blank_n = getattr(self, "_blank_n", 0) + 1
                n = self._blank_n
                # 只在第 1 次和第 200 的整数倍打：这个分支以前每 0.35 秒刷一行，
                # 4 小时写了两万多行日志，把真正有用的行全挤掉了。
                if n == 1 or n % 200 == 0:
                    print("[tv] 宠物底盘抓成空白（第 %d 次），这次不用%s"
                          % (n, self._bg_stat(img)), flush=True)
                # 以前"连续三次就认命接受"，结果是把一块白永久贴在她身后。
                # 宁可这一趟不更新（旧底继续顶着），也绝不把空白当背景。
                self._bg_dirty = True
                return
            else:
                if getattr(self, "_blank_n", 0):
                    print("[tv] 宠物底盘恢复正常（此前连续空白 %d 次）"
                          % self._blank_n, flush=True)
                self._blank_n = 0
            self._bg = img
            self._bg_dpr = dpr
            self._bg_dirty = False
            self._bg_t = time.time()
            self._bg_sig = self._sibling_sig()
            # 抓了个空（磁贴还在画/刚好被藏起来）：别把它当底，隔 0.35 秒再来，
            # 最多连续三次，防止在某种布局下死循环重抓。
            if getattr(self, "_bg_bad", 0) < 3 and self._bg_looks_empty(img):
                self._bg_bad = getattr(self, "_bg_bad", 0) + 1
                self._bg = None
                self._bg_dirty = True
            else:
                self._bg_bad = 0
        except Exception as exc:
            print("[tv] 宠物底盘抓取失败：%r" % (exc,), flush=True)
            self._bg = None

    def invalidate_bg(self):
        """底下磁贴内容变了（插件推了新数据）时叫一下。"""
        self._bg_dirty = True
