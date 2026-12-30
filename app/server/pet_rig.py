#!/usr/bin/env python3
"""豆芽的骨架与动作引擎（与渲染方式无关）。

设计要点：
  * 只认三件贴图 + 表情小贴片（见 plugins/assets/pet_douya/douya.rig.json），
    每帧给出一组"画什么、在哪儿、转多少度"，不碰 QWidget/QOpenGL。
    这样以后想换渲染后端（QWidget → QOpenGLWidget）不用重写动作。
  * 所有运动都由 **时间** 推导（sin、指数衰减、随机间隔），不用"第 N 帧"。
    60fps 和 30fps 下动作速率一致，掉帧只掉流畅度，不掉节奏。
  * 位移一律浮点，交给渲染层去取整/亚像素；这里不 round。
"""
from __future__ import annotations

import json
import math
import os
import random

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QImage

CANVAS = 768                      # rig 声明的画布边长


class DouyaRig:
    def __init__(self, asset_dir):
        self.dir = asset_dir
        with open(os.path.join(asset_dir, "douya.rig.json")) as f:
            self.rig = json.load(f)
        self.canvas = float(self.rig.get("canvas", CANVAS))
        self.parts = {}
        for pid, p in self.rig["parts"].items():
            pm = QImage(os.path.join(asset_dir, p["img"]))
            self.parts[pid] = {
                "pm": pm,
                "offset": QPointF(*p["offset"]),
                "pivot": QPointF(*p["pivot"]),
                "size": (float(p["size"][0]), float(p["size"][1])),
                "z": p.get("z", 0),
                "bone": p.get("bone"),
            }
        for p in self.parts.values():
            p["pm"] = p["pm"].convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
        self.face = {"eyes": {}, "mouth": {}}
        for kind in ("eyes", "mouth"):
            for name, info in self.rig.get("face", {}).get(kind, {}).items():
                self.face[kind][name] = {
                    "pm": QImage(os.path.join(asset_dir, info["img"])),
                    "box": info["box"],
                }
        for items in self.face.values():
            for info in items.values():
                info["pm"] = info["pm"].convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
        self.joints = {k: QPointF(v[0] * self.canvas, v[1] * self.canvas)
                       for k, v in self.rig["joints"].items()}
        self.slots = {k: QPointF(v[0], v[1]) for k, v in self.rig.get("slots", {}).items()}
        # 挂件（围巾/耳机/杯子…）：每件都是独立 PNG，按挂点贴。
        # anchor 决定"跟着谁动"：neck/head 用关节，slot:* 用 slots 里的归一化点。
        # layer 决定画在哪一层：body = 身体之后、头之前；head = 头之后。
        self.wears = {}
        for wid, w in (self.rig.get("wears") or {}).items():
            img = w.get("img") or (wid + ".png")
            pm = QImage(os.path.join(asset_dir, img))
            if pm.isNull():
                continue
            self.wears[wid] = {
                "pm": pm.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied),
                "offset": QPointF(*w.get("offset", [0, 0])),
                "anchor": str(w.get("anchor") or "neck"),
                "layer": str(w.get("layer") or "body"),
                "poses": tuple(w.get("poses") or ("stand", "sit", "sleep")),
                # 姿态微调：{姿态: [dx, dy]}，和 offset 一样是画布单位
                "poses_off": dict(w.get("poses_off") or {}),
                # 按姿态换层：围巾趴睡时被身子压住，要画到身体下面只露边缘
                "pose_layer": dict(w.get("pose_layer") or {}),
                # 绝对定位（画布坐标左上角）：垫在身下的枕头这类"不属于骨骼"的东西用它
                "pos": list(w["pos"]) if w.get("pos") else None,
                # 绕挂点自转：正值=屏幕上的逆时针（Qt 正角是顺时针，画的时候取负）
                "rot": float(w.get("rot") or 0.0),
                # 姿态微调：{姿态: 角度}，和 rot 同单位
                "poses_rot": dict(w.get("poses_rot") or {}),
                # 旋转中心（图内归一化坐标）：不给就绕"图内与挂点重合的那一点"转；
                # 绝对定位的挂件没有挂点，默认绕图中心。
                "pivot": list(w["pivot"]) if w.get("pivot") else None,
                # 挂件前半段压在头/脖子之上（0~1，按贴图高度取下半段）：
                # 围巾这类套在脖子上的东西，后半圈在头后面、前半圈要在脖子前面，
                # 否则头一挡住整圈就没了，只剩露出来的脖子。
                "front_clip": float(w["front_clip"]) if w.get("front_clip") is not None else None,
            }
        # 姿态表：stand / sit / sleep 各用哪张身体、头要不要画、关节在哪儿。
        # 没写 pose 的旧 rig 一律按 stand 走，老资产不会因此废掉。
        self.poses = self.rig.get("poses") or {}
        self.poses.setdefault("stand", {
            "body": "body", "head": "head",
            "joints": {"neck": self.rig["joints"]["neck"],
                       "feet": self.rig["joints"]["feet"]},
        })
        # 默认把资产里配的挂件全戴上；插件/自检可以按需摘。
        self.worn = set(self.wears.keys())
        self.ready = bool(self.parts.get("head") and self.parts.get("body")
                          and not self.parts["head"]["pm"].isNull())

    def rescale(self, scale):
        """预缩放到显示尺寸，缓存一份。

        768 的贴图每帧现缩一次是最大的开销（实测 420px 显示时 3.3ms/帧里有 2ms 以上
        花在平滑缩放上）。缩好之后画的时候就是 1:1 贴图，只剩旋转。
        """
        key = round(float(scale), 4)
        if getattr(self, "_scaled_key", None) == key:
            return self._scaled
        out = {}
        for pid, p in self.parts.items():
            pm = p["pm"]
            if abs(scale - 1.0) < 1e-6:
                spm = pm
            else:
                spm = pm.scaled(max(1, int(pm.width() * scale)),
                                max(1, int(pm.height() * scale)),
                                Qt.AspectRatioMode.IgnoreAspectRatio,
                                Qt.TransformationMode.SmoothTransformation)
            out[pid] = dict(p, pm=spm,
                            offset=QPointF(p["offset"].x() * scale, p["offset"].y() * scale),
                            size=(p["size"][0] * scale, p["size"][1] * scale))
        face = {"eyes": {}, "mouth": {}}
        for kind, items in self.face.items():
            for name, info in items.items():
                pm = info["pm"]
                spm = pm if abs(scale - 1.0) < 1e-6 else pm.scaled(
                    max(1, int(pm.width() * scale)), max(1, int(pm.height() * scale)),
                    Qt.AspectRatioMode.IgnoreAspectRatio,
                    Qt.TransformationMode.SmoothTransformation)
                face[kind][name] = {"pm": spm,
                                    "box": [v * scale for v in info["box"]]}
        wears = {}
        for wid, w in self.wears.items():
            pm = w["pm"]
            spm = pm if abs(scale - 1.0) < 1e-6 else pm.scaled(
                max(1, int(pm.width() * scale)), max(1, int(pm.height() * scale)),
                Qt.AspectRatioMode.IgnoreAspectRatio,
                Qt.TransformationMode.SmoothTransformation)
            wears[wid] = dict(w, pm=spm,
                              offset=QPointF(w["offset"].x() * scale, w["offset"].y() * scale),
                              poses_off={k: [v[0] * scale, v[1] * scale]
                                         for k, v in (w.get("poses_off") or {}).items()},
                              pos=[w["pos"][0] * scale, w["pos"][1] * scale]
                                  if w.get("pos") else None)
        joints = {k: QPointF(v.x() * scale, v.y() * scale) for k, v in self.joints.items()}
        self._scaled = (out, face, joints, wears)
        self._scaled_key = key
        return self._scaled

    # ---- 动作 -----------------------------------------------------------
    def _spec(self, pose_id):
        return (self.poses.get(pose_id) or self.poses.get("stand")
                or {"body": "body", "head": "head"})

    def _pose_joints(self, spec, scale):
        """这个姿态的颈、脚在缩放后画布里的位置。"""
        j = spec.get("joints") or {}
        out = {}
        for name in ("neck", "feet"):
            v = j.get(name) or self.rig["joints"][name]
            out[name] = QPointF(float(v[0]) * self.canvas * scale,
                                float(v[1]) * self.canvas * scale)
        return out

    def pose(self, t, mood="idle", blink=False, mouth_open=0.0, drift=0.0):
        """t 秒 → 一份可画的姿态。drift 是身体左右飘的像素（画布坐标，浮点）。"""
        # 呼吸：1.1Hz 的慢波，只压纵向 1.2%，脚不动（锚在脚下）
        breath = math.sin(t * 2 * math.pi * 0.28)
        body_scale = 1.0 + 0.012 * breath
        # 头：比身体慢半拍的点头 + 更慢的歪头，幅度都小，大了像癫痫
        head_dy = 1.6 * math.sin(t * 2 * math.pi * 0.28 - 0.9)
        head_tilt = 1.1 * math.sin(t * 2 * math.pi * 0.11 - 0.4)
        body_tilt = 0.5 * math.sin(t * 2 * math.pi * 0.11)
        eyes = "open"
        if mood == "happy":
            eyes = "happy"
        elif mood == "sleep":
            eyes = "closed"
            head_tilt = -5.5 + 0.8 * math.sin(t * 0.7)
            body_scale = 1.0 + 0.008 * breath
        elif mood == "think":
            head_tilt = 3.0 + 0.6 * math.sin(t * 0.9)
        pose_id = "stand"
        if mood == "sleep":
            pose_id = "sleep"
        elif mood == "sit":
            pose_id = "sit"
        if pose_id not in self.poses:
            pose_id = "stand"
        if pose_id == "sit":
            # 坐着时腿不承重，呼吸只落在上半身：幅度再小一半，否则像在原地颠
            body_scale = 1.0 + 0.007 * breath
            head_dy = 1.1 * math.sin(t * 2 * math.pi * 0.28 - 0.9)
        elif pose_id == "sleep":
            body_scale = 1.0 + 0.010 * math.sin(t * 2 * math.pi * 0.16)
            head_dy = 0.0
            head_tilt = 0.0
        return {
            "t": t,
            "pose": pose_id,
            "drift": drift,
            "body_scale": body_scale,
            "body_tilt": body_tilt,
            "head_dy": head_dy,
            "head_tilt": head_tilt,
            "eyes": "closed" if blink else eyes,
            "mouth": mouth_open,
        }

    def draw(self, painter, pose, scale=1.0):
        """按 z 序把影子、身体、头（含表情层）画进 painter。坐标系＝缩放后的画布。"""
        parts, face, _, wears = self.rescale(scale)
        pose_id = pose.get("pose") or "stand"
        spec = self._spec(pose_id)
        joints = self._pose_joints(spec, scale)
        drift = pose["drift"] * scale
        feet_y = joints["feet"].y()

        # 影子：跟身体反向缩一点点，呼吸时才不像贴纸
        sh = parts["shadow"]
        sp = spec.get("shadow") or {}          # 睡着时整个人横着占了半个画布，影子要摊开
        sx = float(sp.get("scale_x", 1.0))
        painter.save()
        painter.translate(sh["offset"].x() + drift * 0.6 + float(sp.get("dx", 0.0)) * scale,
                          sh["offset"].y() + float(sp.get("dy", 0.0)) * scale)
        if sx != 1.0:
            painter.translate(sh["size"][0] * 0.5, 0)
            painter.scale(sx, 1.0)
            painter.translate(-sh["size"][0] * 0.5, 0)
        painter.drawImage(0, 0, sh["pm"])
        painter.restore()

        # 垫在身下的东西（枕头）：不属于骨骼，按绝对坐标贴在身体下面
        for w in self._wear_list(wears, "under", pose_id, joints, scale):
            painter.save()
            painter.translate(w["offset"].x() + drift, w["offset"].y())
            self._draw_wear(painter, w)
            painter.restore()

        # 身体：以脚底为锚纵向缩放 + 极小的侧倾（哪个姿态用哪张图由 poses 决定）
        b = parts.get(spec.get("body")) or parts["body"]
        painter.save()
        painter.translate(b["offset"].x() + drift, b["offset"].y())
        painter.translate(0, feet_y - b["offset"].y())
        painter.scale(1.0, pose["body_scale"])
        painter.rotate(pose["body_tilt"])
        painter.translate(0, -(feet_y - b["offset"].y()))
        painter.drawImage(0, 0, b["pm"])
        # 身体层的挂件（围巾、手里那只杯子）：同一个变换栈，跟着呼吸一起起伏
        for w in self._wear_list(wears, "body", pose_id, joints, scale):
            painter.save()
            painter.translate(w["offset"].x() - b["offset"].x(),
                              w["offset"].y() - b["offset"].y())
            self._draw_wear(painter, w)
            painter.restore()
        painter.restore()

        # 头：不管什么姿态，都让"脖子这个关节"落在头的 pivot 上。
        # 站姿算出来与原来的 offset 完全一致（差 < 1px），坐姿共用同一颗头。
        head_id = spec.get("head")
        h = parts.get(head_id) if head_id else None
        if h is None:
            return
        neck = joints["neck"]
        px, py = h["pivot"].x() * h["size"][0], h["pivot"].y() * h["size"][1]
        hx = neck.x() - px
        hy = neck.y() - py + pose["head_dy"] * scale
        painter.save()
        painter.translate(hx + drift, hy)
        painter.translate(px, py)
        painter.rotate(pose["head_tilt"])
        painter.translate(-px, -py)
        painter.drawImage(0, 0, h["pm"])
        for w in self._wear_list(wears, "head", pose_id, joints, scale):
            painter.save()
            painter.translate(w["offset"].x(), w["offset"].y())
            self._draw_wear(painter, w)
            painter.restore()
        # 表情贴片（闭眼/笑眼/张嘴）的 box 本身就是头部贴图局部坐标，
        # 直接在当前头部变换栈里画即可。之前又按 hx - h.offset 平移了一次：
        # 站姿下 hx == h.offset 看不出问题，坐姿 hx 右移约 59px，眨眼时
        # 闭眼贴片会被画到脖子右侧闪一下。
        painter.save()
        self._draw_face(painter, pose, face)
        painter.restore()
        painter.restore()

        # 挂件前半段压在头/脖子之上：仍用身体层的变换栈（跟着呼吸一起动），
        # 只画贴图 front_clip 以下的前半圈。围巾的后半圈已经在头后面画过，
        # 这里补前半圈，头挡住多少都还能看到环套在脖子上。
        for w in self._wear_list(wears, "body", pose_id, joints, scale):
            if w.get("front_clip") is None:
                continue
            painter.save()
            painter.translate(b["offset"].x() + drift, b["offset"].y())
            painter.translate(0, feet_y - b["offset"].y())
            painter.scale(1.0, pose["body_scale"])
            painter.rotate(pose["body_tilt"])
            painter.translate(0, -(feet_y - b["offset"].y()))
            painter.translate(w["offset"].x() - b["offset"].x(),
                              w["offset"].y() - b["offset"].y())
            pm = w["pm"]
            cut = float(w["front_clip"]) * pm.height()
            painter.setClipRect(QRectF(0, cut, pm.width(), pm.height() - cut + 1))
            self._draw_wear(painter, w)
            painter.restore()

    def _wear_list(self, wears, layer, pose_id, joints, scale=1.0):
        """这一层、这个姿态下该画哪些挂件（顺序按 rig.json 里写的来）。

        挂件的 offset 是"相对挂点"的：脖子挂件相对颈关节，耳机相对头的 pivot，
        手里那只相对 hand_near 槽位——所以坐姿换身体也不用另配一套坐标。
        """
        out = []
        for wid, w in wears.items():
            if wid not in self.worn:
                continue
            eff_layer = (w.get("pose_layer") or {}).get(pose_id) or w["layer"]
            if eff_layer != layer or pose_id not in w["poses"]:
                continue
            v = dict(w)
            # 姿态微调：同一件挂件在不同姿态下，骨骼尺寸/朝向都变了，
            # 一套 offset 不可能都对，所以允许 poses_off 按姿态补差。
            off = w["offset"]
            po = (w.get("poses_off") or {}).get(pose_id)
            if po:
                off = QPointF(off.x() + po[0], off.y() + po[1])
            v["offset"] = off
            v["rel"] = off          # 相对挂点的偏移（下面会被换算成绝对坐标，旋转中心要用它）
            # 姿态旋转：和 poses_off 一样按姿态覆盖，没写就沿用 rot
            rot = float(w.get("rot") or 0.0)
            pr = (w.get("poses_rot") or {}).get(pose_id)
            if pr is not None:
                rot = float(pr)
            v["rot"] = rot
            anchor = w["anchor"]
            if anchor == "pos" or (w.get("pos") and anchor == "abs"):
                if not w.get("pos"):
                    continue
                v["offset"] = QPointF(w["pos"][0], w["pos"][1])
            elif anchor == "head":
                # 由 draw 里的头变换负责定位，这里直接用相对 pivot 的偏移
                pass
            elif anchor in joints:
                j = joints[anchor]
                v["offset"] = QPointF(j.x() + off.x(), j.y() + off.y())
            elif anchor in self.joints:
                j = self.joints[anchor]
                v["offset"] = QPointF((j.x() + off.x() / max(scale, 1e-6)) * scale,
                                      (j.y() + off.y() / max(scale, 1e-6)) * scale)
            elif anchor.startswith("slot:"):
                sl = self.slots.get(anchor[5:])
                if sl is None:
                    continue
                v["offset"] = QPointF(sl.x() * self.canvas * scale + off.x(),
                                      sl.y() * self.canvas * scale + off.y())
            out.append(v)
        return out

    def _draw_wear(self, painter, w):
        """画一件挂件：绕旋转中心转 rot 度（正值=屏幕逆时针）。"""
        rot = float(w.get("rot") or 0.0)
        if abs(rot) < 1e-6:
            painter.drawImage(0, 0, w["pm"])
            return
        pm = w["pm"]
        pv = w.get("pivot")
        if pv:
            cx, cy = float(pv[0]) * pm.width(), float(pv[1]) * pm.height()
        elif w.get("anchor") == "pos" or (w.get("pos") and w.get("anchor") == "abs"):
            cx, cy = pm.width() * 0.5, pm.height() * 0.5
        else:
            # 图内与挂点重合的那一点：画的时候图左上角放在 anchor+offset，
            # 所以 anchor 落在图内的 (-offset.x, -offset.y)。
            # 注意用相对挂点的 rel，不能拿换算后的绝对坐标——那是画布坐标，不是图内坐标。
            off = w.get("rel") or w["offset"]
            cx, cy = -off.x(), -off.y()
        painter.translate(cx, cy)
        painter.rotate(-rot)
        painter.translate(-cx, -cy)
        painter.drawImage(0, 0, pm)

    def _draw_face(self, painter, pose, face):
        eyes = face["eyes"].get(pose["eyes"])
        if eyes and pose["eyes"] != "open":
            painter.drawImage(int(eyes["box"][0]), int(eyes["box"][1]), eyes["pm"])
        m = pose.get("mouth", 0.0)
        if m > 0.05:
            patch = face["mouth"].get("open")
            if patch:
                painter.save()
                # 半开的过渡：把整张口纵向压扁、往下收，比突然蹦出一张大嘴自然
                bx, by = patch["box"][0], patch["box"][1]
                h = patch["pm"].height()
                painter.setOpacity(min(1.0, 0.45 + 0.65 * m))
                painter.translate(0, by + h)
                painter.scale(1.0, 0.55 + 0.45 * m)
                painter.translate(0, -(by + h))
                painter.drawImage(int(bx), int(by), patch["pm"])
                painter.restore()


class Blinker:
    """随机眨眼：2.4~6.5 秒一次，偶尔连眨两下，单次 90~140ms。"""

    def __init__(self, rng=None):
        self.rng = rng or random.Random()
        self.next_at = self.rng.uniform(1.5, 3.5)
        self.t = 0.0
        self.queue = []

    def update(self, dt):
        self.t += dt
        if not self.queue and self.t >= self.next_at:
            self.queue.append(self.rng.uniform(0.09, 0.14))
            if self.rng.random() < 0.18:
                self.queue.append(self.rng.uniform(0.07, 0.10))
            self.next_at = self.t + self.rng.uniform(2.4, 6.5)
        if self.queue:
            self.queue[0] -= dt
            if self.queue[0] <= 0:
                self.queue.pop(0)
            return True
        return False


class Talker:
    """说话口型：不看音量，按 11Hz 的伪随机包络开合，像在说话而不是打点。"""

    def __init__(self, rng=None):
        self.rng = rng or random.Random(7)
        self.active = False
        self.phase = 0.0
        self.value = 0.0

    def set_active(self, on):
        self.active = bool(on)
        if not self.active:
            self.value = 0.0

    def update(self, dt):
        if not self.active:
            self.value += (0.0 - self.value) * min(1.0, dt * 14)
            return self.value
        self.phase += dt * 11.0
        target = 0.45 + 0.55 * abs(math.sin(self.phase)) * (0.6 + 0.4 * self.rng.random())
        self.value += (target - self.value) * min(1.0, dt * 26)
        return self.value
