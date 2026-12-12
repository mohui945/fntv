#!/usr/bin/env python3
"""生成桌面角色「豆芽」的帧素材（程序化画人物，不依赖任何美术资源）。

和 make_pet_cat.py 同一套办法，人物比猫难在「帧之间不能漂」：
  * 每个状态只给一组关节坐标，部件一律由关节推导着画——没有任何
    「这帧手动画一点」的特判，那是漂移的来源；
  * 先画 4 倍再缩回，边缘才不毛；
  * 输出自带「50% 叠加图」：19 帧叠在一起，头部中心与脚底基线偏了，肉眼一眼能看出。

造型上只有一个决定值得记：**穿一件过臀的长卫衣**。卫衣下摆把小肚子、胯、
大腿根全盖住，人物只剩「一颗大头 + 一件长卫衣 + 两截粗腿」，220px 下才立得住；
短上衣会露出胯部接缝，怎么调都像木偶。

用法:
    /usr/bin/python3 tools/make_pet_girl.py --out /tmp/petgirl      # PNG + 拼图 + 叠加图
    /usr/bin/python3 tools/make_pet_girl.py --emit plugins/examples/pet_girl.py
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import math
import os

from PIL import Image, ImageDraw

SIZE = 256
SS = 4                      # 超采样倍数

# ---- 色板（base + 同色暗部；量化到 96 色仍不出色带） ----
SKIN = (255, 222, 198, 255)
SKIN_SH = (231, 187, 161, 255)
HAIR = (56, 45, 60, 255)
HAIR_SH = (38, 30, 42, 255)
HAIR_LT = (110, 96, 118, 255)
TOP = (247, 244, 236, 255)          # 卫衣（米白，深色壁纸下的剪影主力）
TOP_SH = (208, 201, 188, 255)
GREEN = (46, 108, 92, 255)          # 短裤 / 袜口 / 瞳
GREEN_SH = (30, 76, 64, 255)
SHOE = (72, 60, 70, 255)
INK = (58, 40, 28, 255)             # 描边（与猫同一支笔）
BLUSH = (240, 156, 134, 255)
EYE_WHITE = (255, 253, 250, 255)
LASH = (34, 26, 29, 255)
MOUTH_IN = (146, 80, 80, 255)
SHADOW = (0, 0, 0, 46)

BODY_W = max(2, int(0.0092 * SIZE * SS))    # 主体描边（缩回 256 后约 2.4px）
LINE_W = max(1, int(0.0042 * SIZE * SS))    # 内部细节线


class Pen(object):
    """把 0..1 坐标换算成像素，并提供「先放大描边、再填色」的画法。"""

    def __init__(self, dr, s):
        self.dr = dr
        self.s = s

    def px(self, *pts):
        return [(x * self.s, y * self.s) for x, y in pts]

    def ellipse(self, box, fill):
        x0, y0, x1, y1 = box
        self.dr.ellipse([x0 * self.s, y0 * self.s, x1 * self.s, y1 * self.s],
                        fill=fill)

    def ring(self, box, fill, ink=INK, w=BODY_W):
        x0, y0, x1, y1 = box
        self.dr.ellipse([x0 * self.s - w, y0 * self.s - w,
                         x1 * self.s + w, y1 * self.s + w], fill=ink)
        self.dr.ellipse([x0 * self.s, y0 * self.s, x1 * self.s, y1 * self.s],
                        fill=fill)

    def poly(self, pts, fill, ink=None, w=BODY_W):
        p = self.px(*pts)
        self.dr.polygon(p, fill=fill)
        if ink is not None:
            self.dr.line(p + [p[0]], fill=ink, width=int(w), joint="curve")

    def blob(self, shapes, fill, ink=INK, w=BODY_W):
        """多个形状合成一个剪影，只在外缘留一圈描边（内部不产生线）。

        每个形状是 ("e", box) / ("r", box, radius) / ("p", pts)。
        先在坐标空间把每个形状外扩 w 整组用墨色画一遍，再原尺寸填色。
        """
        d = w / float(self.s)
        for expanded in (True, False):
            color = ink if expanded else fill
            for sh in shapes:
                kind = sh[0]
                if kind == "e":
                    box = sh[1]
                    e = d if expanded else 0.0
                    self.dr.ellipse([(box[0] - e) * self.s, (box[1] - e) * self.s,
                                     (box[2] + e) * self.s, (box[3] + e) * self.s],
                                    fill=color)
                elif kind == "r":
                    box, rad = sh[1], sh[2]
                    e = d if expanded else 0.0
                    self.dr.rounded_rectangle(
                        [(box[0] - e) * self.s, (box[1] - e) * self.s,
                         (box[2] + e) * self.s, (box[3] + e) * self.s],
                        radius=(rad + e) * self.s, fill=color)
                else:
                    pts = sh[1]
                    if expanded:
                        mx = sum(p[0] for p in pts) / len(pts)
                        my = sum(p[1] for p in pts) / len(pts)
                        grown = []
                        for x, y in pts:
                            dx, dy = x - mx, y - my
                            n = math.hypot(dx, dy) or 1.0
                            grown.append((x + dx / n * d, y + dy / n * d))
                    else:
                        grown = pts
                    self.dr.polygon(self.px(*grown), fill=color)

    def capsule(self, a, b, w, fill, ink=INK):
        """两端圆的粗线：四肢的基本形。"""
        pa, pb = self.px(a, b)
        self.dr.line([pa, pb], fill=ink, width=int(w * self.s + BODY_W * 2))
        for p in (pa, pb):
            r = w * self.s / 2 + BODY_W
            self.dr.ellipse([p[0] - r, p[1] - r, p[0] + r, p[1] + r], fill=ink)
        self.dr.line([pa, pb], fill=fill, width=int(w * self.s))
        for p in (pa, pb):
            r = w * self.s / 2
            self.dr.ellipse([p[0] - r, p[1] - r, p[0] + r, p[1] + r], fill=fill)

    def curve(self, pts, w, fill, ink=INK):
        """粗折线（头发、鞋带这类一笔带过的细节）。"""
        p = self.px(*pts)
        self.dr.line(p, fill=ink, width=int(w * self.s + BODY_W * 2), joint="curve")
        self.dr.line(p, fill=fill, width=int(w * self.s), joint="curve")
        for q in (p[0], p[-1]):
            r = w * self.s / 2 + BODY_W
            self.dr.ellipse([q[0] - r, q[1] - r, q[0] + r, q[1] + r], fill=ink)
        for q in (p[0], p[-1]):
            r = w * self.s / 2
            self.dr.ellipse([q[0] - r, q[1] - r, q[0] + r, q[1] + r], fill=fill)


def _lerp(a, b, t):
    return a + (b - a) * t


def _mid(a, b, t=0.5):
    return (_lerp(a[0], b[0], t), _lerp(a[1], b[1], t))


def _bezier(p0, p1, p2, n=14):
    out = []
    for i in range(n + 1):
        t = i / float(n)
        out.append(((1 - t) ** 2 * p0[0] + 2 * (1 - t) * t * p1[0] + t * t * p2[0],
                    (1 - t) ** 2 * p0[1] + 2 * (1 - t) * t * p1[1] + t * t * p2[1]))
    return out


# ---- 关节：所有状态只改这张表 -------------------------------------------
BASE = {
    "head": (0.522, 0.232),
    "shF": (0.416, 0.452),          # 远侧肩（先画，后面被躯干压住）
    "shN": (0.636, 0.448),
    "elF": (0.402, 0.556),
    "elN": (0.652, 0.552),
    "haF": (0.408, 0.652),
    "haN": (0.650, 0.648),
    "hip": (0.525, 0.646),
    "knF": (0.494, 0.796),
    "knN": (0.560, 0.796),
    "ftF": (0.482, 0.892),
    "ftN": (0.570, 0.892),
    "hem": 0.704,                    # 卫衣下摆（长卫衣，过臀）
    "tilt": 0.0,                     # 头部倾斜（度，正 = 向右歪）
}


def rig(**over):
    r = dict(BASE)
    r.update(over)
    return r


# ---- 部件 ----------------------------------------------------------------

def _shadow(pen, cx, w=0.128, cy=0.926):
    pen.blob([("e", (cx - w, cy - 0.017, cx + w, cy + 0.015))], SHADOW, ink=SHADOW, w=0)


def _leg(pen, hip, knee, foot, far=False):
    """一条腿：短裤只露出下摆底下一点，膝盖以下露皮肤，袜口 + 厚底鞋。"""
    shorts = GREEN_SH if far else GREEN
    skin = SKIN_SH if far else SKIN
    sock = GREEN_SH if far else GREEN
    shoe = (60, 50, 60, 255) if far else SHOE
    w_thigh, w_calf = 0.054, 0.047

    pen.capsule(hip, knee, w_thigh, skin)
    pen.capsule(hip, _mid(hip, knee, 0.55), w_thigh * 1.02, shorts)
    pen.capsule(knee, foot, w_calf, skin)
    pen.capsule(_mid(knee, foot, 0.46), foot, w_calf * 1.02, sock)
    # 鞋：朝右的圆头厚底
    box = (foot[0] - 0.044, foot[1] - 0.012, foot[0] + 0.050, foot[1] + 0.030)
    pen.blob([("r", box, 0.016)], shoe)
    pen.dr.line(pen.px((box[0] + 0.010, box[3] - 0.003), (box[2] - 0.008, box[3] - 0.003)),
                fill=(152, 144, 152, 255) if not far else (112, 102, 112, 255),
                width=int(LINE_W * 1.5))


def _arm(pen, sh, el, ha, far=False):
    """一条手臂：袖子（肩→肘下）＋小臂＋手。"""
    top = TOP_SH if far else TOP
    skin = SKIN_SH if far else SKIN
    w_sleeve, w_fore = 0.046, 0.038
    cuff = _mid(el, ha, 0.20)
    pen.capsule(sh, cuff, w_sleeve, top)
    pen.capsule(el, ha, w_fore, skin)
    # 袖口螺纹
    c0 = _mid(el, cuff, 0.72)
    c1 = _mid(el, cuff, 0.96)
    pen.capsule(c0, c1, w_sleeve * 1.02, TOP_SH if not far else (172, 166, 154, 255))
    # 手
    pen.ring((ha[0] - 0.030, ha[1] - 0.026, ha[0] + 0.030, ha[1] + 0.028), skin,
             INK, LINE_W + 1)


def _neck(pen, r):
    """一小截脖子：不画它，低头/歪头时头会跟身体断开。"""
    cx, cy = r["head"]
    pen.capsule((cx - 0.004, cy + 0.128), (cx - 0.004, r["shN"][1] + 0.020), 0.060,
                SKIN_SH)


def _torso(pen, r):
    """一件长卫衣：肩圆、腰微收、下摆落到大腿中部；帽子挂颈后。"""
    sh_y = r["shN"][1]
    hem = r["hem"]
    l_sh, r_sh = 0.404, 0.648
    l_hem, r_hem = 0.400, 0.654

    # 帽子（先画，压在肩后）
    pen.blob([("e", (0.468, sh_y - 0.062, 0.592, sh_y + 0.026))], TOP_SH)

    left = _bezier((l_sh, sh_y + 0.012), (l_sh + 0.026, hem - 0.070), (l_hem, hem), 16)
    right = _bezier((r_sh, sh_y + 0.016), (r_sh - 0.020, hem - 0.070), (r_hem, hem), 16)
    top = _bezier((l_sh, sh_y + 0.012), (0.524, sh_y - 0.030), (r_sh, sh_y + 0.016), 12)
    bottom = _bezier((l_hem, hem), (0.527, hem + 0.026), (r_hem, hem), 12)
    outline = top + right[1:] + list(reversed(bottom))[1:] + list(reversed(left))[1:]
    pen.blob([("p", outline)], TOP)

    # 下摆螺纹
    rib = _bezier((l_hem + 0.008, hem - 0.012), (0.527, hem + 0.012),
                  (r_hem - 0.008, hem - 0.012), 12)
    pen.curve(rib, 0.012, TOP_SH)
    # 抽绳
    pen.curve([(0.556, sh_y + 0.048), (0.552, sh_y + 0.086), (0.556, sh_y + 0.116)],
              0.0075, TOP_SH)
    pen.curve([(0.598, sh_y + 0.044), (0.602, sh_y + 0.082), (0.598, sh_y + 0.112)],
              0.0075, TOP_SH)
    # 口袋
    pen.curve([(0.470, hem - 0.056), (0.498, hem - 0.086),
               (0.578, hem - 0.086), (0.608, hem - 0.056)], 0.0060, TOP_SH)
    # 领口（帽口翻边）
    pen.dr.arc(pen.px((0.490, sh_y - 0.026), (0.588, sh_y + 0.030)),
               202, 338, fill=TOP_SH, width=int(LINE_W * 2.0))


def _head(pen, r, mood="calm", mouth=0.0, blink=False):
    """3/4 侧面朝右：后发 → 脸 → 刘海 → 五官。"""
    cx, cy = r["head"]
    hw, hh = 0.136, 0.146

    # 后发：比脸大一圈，落到下颌下方
    pen.blob([("e", (cx - hw - 0.012, cy - hh - 0.012, cx + hw + 0.004, cy + hh + 0.012)),
              ("r", (cx - hw - 0.010, cy + 0.020, cx + hw - 0.034, cy + hh + 0.030), 0.032)],
             HAIR)
    # 脸（略偏右，左侧被头发框住）
    pen.blob([("e", (cx - hw + 0.016, cy - hh + 0.006, cx + hw - 0.004, cy + hh - 0.006))],
             SKIN)
    # 下颌暗部
    pen.dr.arc(pen.px((cx - 0.082, cy + 0.064), (cx + 0.102, cy + 0.138)),
               24, 156, fill=SKIN_SH, width=int(LINE_W * 1.5))

    # 刘海：整块盖到额头上沿；发际线永远在眉毛之上，压到眼睛就成「头发糊脸」
    pen.blob([
        ("e", (cx - hw - 0.004, cy - hh - 0.014, cx + hw - 0.002, cy - 0.068)),
        ("p", [(cx - hw - 0.004, cy - 0.078), (cx - hw + 0.008, cy - hh - 0.016),
               (cx + hw - 0.012, cy - hh - 0.012), (cx + hw + 0.002, cy - 0.058),
               (cx + 0.098, cy - 0.044), (cx + 0.038, cy - 0.082),
               (cx - 0.042, cy - 0.076), (cx - hw + 0.012, cy - 0.088)]),
    ], HAIR)
    # 刘海分缕（两笔，别多，多了糊）
    pen.dr.line(pen.px((cx + 0.028, cy - hh + 0.002), (cx + 0.014, cy - 0.062)),
                fill=HAIR_SH, width=int(LINE_W * 1.8))
    pen.dr.line(pen.px((cx + 0.084, cy - hh + 0.014), (cx + 0.078, cy - 0.050)),
                fill=HAIR_SH, width=int(LINE_W * 1.8))
    # 鬓角：脸左侧一撮，收在下颌
    pen.blob([("p", [(cx - hw + 0.008, cy - 0.060), (cx - hw + 0.034, cy - 0.046),
                     (cx - hw + 0.030, cy + 0.082), (cx - hw + 0.006, cy + 0.066)])],
             HAIR)
    # 呆毛：两笔弧线，细一点才像呆毛不像天线
    pen.curve([(cx + 0.002, cy - hh - 0.008), (cx + 0.020, cy - hh - 0.052),
               (cx + 0.058, cy - hh - 0.036)], 0.011, HAIR)
    # 发丝高光
    pen.dr.arc(pen.px((cx - 0.086, cy - 0.112), (cx + 0.026, cy - 0.012)),
               208, 294, fill=HAIR_LT, width=int(LINE_W * 1.5))

    # 眉
    pen.dr.line(pen.px((cx + 0.024, cy - 0.064), (cx + 0.086, cy - 0.056)),
                fill=LASH, width=int(LINE_W * 1.7))
    # 眼（3/4 视角只画一只，靠右）
    ex, ey = cx + 0.052, cy - 0.002
    if mood == "happy":
        pen.dr.arc(pen.px((ex - 0.034, ey - 0.018), (ex + 0.034, ey + 0.026)),
                   200, 340, fill=LASH, width=int(LINE_W * 2.4))
        pen.dr.line(pen.px((ex - 0.036, ey + 0.002), (ex - 0.050, ey - 0.010)),
                    fill=LASH, width=int(LINE_W * 1.7))
    elif blink or mood == "sleep":
        pen.dr.arc(pen.px((ex - 0.034, ey - 0.024), (ex + 0.034, ey + 0.020)),
                   20, 160, fill=LASH, width=int(LINE_W * 2.2))
    else:
        pen.ring((ex - 0.034, ey - 0.040, ex + 0.034, ey + 0.040), EYE_WHITE, INK,
                 LINE_W + 1)
        pen.ellipse((ex - 0.021, ey - 0.029, ex + 0.021, ey + 0.029), GREEN)
        pen.ellipse((ex - 0.012, ey - 0.016, ex + 0.012, ey + 0.016), LASH)
        pen.ellipse((ex - 0.020, ey - 0.027, ex - 0.004, ey - 0.011),
                    (255, 255, 255, 240))
        if mood == "think":
            pen.ellipse((ex - 0.011, ey - 0.028, ex + 0.012, ey + 0.001), GREEN)
            pen.ellipse((ex - 0.004, ey - 0.024, ex + 0.009, ey - 0.001), LASH)
        pen.dr.arc(pen.px((ex - 0.036, ey - 0.044), (ex + 0.036, ey + 0.036)),
                   190, 350, fill=LASH, width=int(LINE_W * 2.0))
        pen.dr.line(pen.px((ex + 0.028, ey - 0.028), (ex + 0.048, ey - 0.042)),
                    fill=LASH, width=int(LINE_W * 1.7))
    # 鼻
    pen.dr.line(pen.px((cx + 0.096, cy + 0.030), (cx + 0.100, cy + 0.042),
                       (cx + 0.086, cy + 0.046)),
                fill=SKIN_SH, width=int(LINE_W * 1.7), joint="curve")
    # 嘴
    mx, my = cx + 0.074, cy + 0.094
    if mouth > 0.45:
        pen.ring((mx - 0.018, my - 0.012, mx + 0.018, my + 0.022), MOUTH_IN, INK,
                 LINE_W)
    elif mouth > 0.12:
        pen.dr.line(pen.px((mx - 0.016, my + 0.004), (mx + 0.016, my + 0.002)),
                    fill=INK, width=int(LINE_W * 2.2))
    else:
        pen.dr.arc(pen.px((mx - 0.018, my - 0.012), (mx + 0.018, my + 0.012)),
                   24, 156, fill=INK, width=int(LINE_W * 1.8))
    # 腮红
    pen.ellipse((cx + 0.010, cy + 0.050, cx + 0.072, cy + 0.082), BLUSH)


# ---- 姿态 ----------------------------------------------------------------

def pose_of(pose, phase):
    """返回 (rig, mood, mouth, blink)。phase 0..1 是一个循环里的相位。"""
    sw = math.sin(phase * 2 * math.pi)
    mood, mouth, blink = "calm", 0.0, False

    if pose == "idle":
        bob = sw * 0.0035
        return rig(head=(0.522, 0.232 + bob), shN=(0.636, 0.448 + bob * 0.6),
                   shF=(0.416, 0.452 + bob * 0.6)), mood, mouth, phase > 0.55

    if pose == "walk":
        f = sw
        r = rig(
            hip=(0.525, 0.646 - 0.004 * abs(f)),
            knN=(0.560 + 0.018 * f, 0.796 - 0.010 * max(0.0, f)),
            ftN=(0.570 + 0.056 * f, 0.892 - 0.030 * max(0.0, f)),
            knF=(0.494 - 0.016 * f, 0.796 - 0.010 * max(0.0, -f)),
            ftF=(0.482 - 0.052 * f, 0.892 - 0.030 * max(0.0, -f)),
            haN=(0.650 - 0.024 * f, 0.648 + 0.010 * f),
            haF=(0.408 + 0.022 * f, 0.652 - 0.008 * f),
            head=(0.522, 0.232 + 0.004 * abs(f)),
        )
        return r, mood, mouth, False

    # 跪坐：整个人矮一截，下摆落在小腿上，脚从摆下露出来
    SIT = dict(
        hip=(0.522, 0.716), knN=(0.600, 0.812), ftN=(0.470, 0.892),
        knF=(0.500, 0.816), ftF=(0.452, 0.892),
        shN=(0.632, 0.506), shF=(0.420, 0.510),
        elN=(0.650, 0.610), haN=(0.606, 0.694),
        elF=(0.404, 0.614), haF=(0.454, 0.696),
        head=(0.522, 0.290), hem=0.762,
    )
    if pose == "sit":
        return rig(**SIT), mood, mouth, phase > 0.55
    if pose == "talk":
        return rig(**SIT), mood, phase, False
    if pose == "sleep":
        r = rig(
            hip=(0.522, 0.760), knN=(0.598, 0.836), ftN=(0.466, 0.892),
            knF=(0.500, 0.840), ftF=(0.450, 0.892),
            shN=(0.630, 0.560), shF=(0.422, 0.564),
            elN=(0.642, 0.664), haN=(0.586, 0.740),
            elF=(0.406, 0.668), haF=(0.468, 0.742),
            head=(0.498, 0.386 + sw * 0.004), hem=0.796, tilt=17.0,
        )
        return r, "sleep", mouth, False

    if pose == "happy":
        return rig(shN=(0.636, 0.448), elN=(0.664, 0.520), haN=(0.678, 0.404),
                   head=(0.522, 0.226), tilt=-5.0), "happy", 0.0, False

    if pose == "think":
        return rig(elN=(0.624, 0.546), haN=(0.592, 0.392), head=(0.518, 0.236),
                   tilt=6.0), "think", 0.0, phase > 0.55

    if pose == "greet":
        return rig(elN=(0.674, 0.512), haN=(0.704 + 0.016 * sw, 0.386 - 0.010 * sw),
                   head=(0.522, 0.230), tilt=-4.0), "happy", 0.0, False

    return rig(), mood, mouth, False


# ---- 合成 ----------------------------------------------------------------

def _head_layer(r, mood, mouth, blink):
    """头单独画一层再旋转：歪头不会把五官拉变形。"""
    S = SIZE * SS
    layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    _head(Pen(ImageDraw.Draw(layer), S), r, mood=mood, mouth=mouth, blink=blink)
    if r.get("tilt"):
        cx, cy = r["head"]
        layer = layer.rotate(-r["tilt"], center=(cx * S, cy * S),
                             resample=Image.BICUBIC)
    return layer


def draw_girl(pose="idle", phase=0.0):
    """画一帧。0..1 坐标；脚底 0.926；朝右（宿主翻转画朝左）。"""
    S = SIZE * SS
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    pen = Pen(ImageDraw.Draw(img), S)
    r, mood, mouth, blink = pose_of(pose, phase)
    hip_f = (r["hip"][0] - 0.018, r["hip"][1])
    hip_n = (r["hip"][0] + 0.018, r["hip"][1])

    _shadow(pen, r["hip"][0], 0.126 if pose != "sleep" else 0.150)
    # 画序：影子 → 两条腿 → 远臂 → 脖子 → 卫衣 → 头 → 近臂
    # 腿全压在卫衣后面：长下摆一盖，胯部接缝根本不用画
    _leg(pen, hip_f, r["knF"], r["ftF"], far=True)
    _leg(pen, hip_n, r["knN"], r["ftN"])
    _arm(pen, r["shF"], r["elF"], r["haF"], far=True)
    _neck(pen, r)
    _torso(pen, r)
    img = Image.alpha_composite(img, _head_layer(r, mood, mouth, blink))
    pen = Pen(ImageDraw.Draw(img), S)
    _arm(pen, r["shN"], r["elN"], r["haN"])
    return img.resize((SIZE, SIZE), Image.LANCZOS)


def build_frames():
    """19 帧 / 8 个状态。帧数少是有意的 —— 插件源码要装下所有 base64。"""
    out = {}
    out["idle"] = [draw_girl("idle", i / 2.0) for i in range(2)]
    out["walk"] = [draw_girl("walk", i / 4.0) for i in range(4)]
    out["sit"] = [draw_girl("sit", i / 2.0) for i in range(2)]
    out["sleep"] = [draw_girl("sleep", i / 2.0) for i in range(2)]
    out["talk"] = [draw_girl("talk", v) for v in (0.0, 0.35, 0.95)]
    out["happy"] = [draw_girl("happy", i / 2.0) for i in range(2)]
    out["think"] = [draw_girl("think", i / 2.0) for i in range(2)]
    out["greet"] = [draw_girl("greet", i / 2.0) for i in range(2)]
    return out


def to_base64(img, colors=96):
    """PNG8 调色板：平涂素材 96 色足够，体积比真彩小一个数量级。"""
    buf = io.BytesIO()
    q = img.convert("RGBA").quantize(colors=colors, method=Image.FASTOCTREE,
                                     dither=Image.NONE)
    q.save(buf, format="PNG", optimize=True)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _halve(im):
    r, g, b, a = im.split()
    return Image.merge("RGBA", (r, g, b, a.point(lambda v: int(v * 0.5))))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="")
    ap.add_argument("--emit", default="")
    ap.add_argument("--sheet", default="")
    args = ap.parse_args()

    frames = build_frames()
    b64 = {k: [to_base64(im) for im in v] for k, v in frames.items()}
    total = sum(len(s) for v in b64.values() for s in v)
    print("frames: " + ", ".join("%s=%d" % (k, len(v)) for k, v in frames.items()))
    print("base64 total: %.1f KB（上限 300KB）" % (total / 1024.0))
    for state, items in b64.items():
        print("  %-6s %s" % (state, " ".join("%.1fK" % (len(s) / 1024.0)
                                             for s in items)))

    if args.out:
        os.makedirs(args.out, exist_ok=True)
        for state, imgs in frames.items():
            for i, im in enumerate(imgs):
                im.save(os.path.join(args.out, "%s_%d.png" % (state, i)))
        cols = max(len(v) for v in frames.values())
        sheet = Image.new("RGB", (cols * SIZE, len(frames) * SIZE), (24, 26, 30))
        for row, (state, imgs) in enumerate(frames.items()):
            for col, im in enumerate(imgs):
                sheet.paste(im, (col * SIZE, row * SIZE), im)
        path = args.sheet or os.path.join(args.out, "sheet.png")
        sheet.save(path)
        print("sheet ->", path)

        # 叠加图：全部帧各 50% 叠在一起，骨架漂了一眼能看出
        over = None
        n = 0
        for imgs in frames.values():
            for im in imgs:
                h = _halve(im)
                over = h if over is None else Image.alpha_composite(over, h)
                n += 1
        canvas = Image.new("RGB", (SIZE, SIZE), (24, 26, 30))
        canvas.paste(over, (0, 0), over)
        opath = os.path.join(args.out, "overlay.png")
        canvas.save(opath)
        print("overlay -> %s（%d 帧各 50%%）" % (opath, n))

    if args.emit:
        block = "FRAMES = " + json.dumps(b64, indent=1)
        marker_a, marker_b = "# ====FRAMES_BEGIN", "# ====FRAMES_END"
        with open(args.emit, encoding="utf-8") as fh:
            src = fh.read()
        if marker_a in src and marker_b in src:
            head = src.split(marker_a)[0]
            tail = src.split(marker_b, 1)[1]
            src = head + marker_a + "\n" + block + "\n" + marker_b + tail
            with open(args.emit, "w", encoding="utf-8") as fh:
                fh.write(src)
            print("emitted into", args.emit, "size=%.1f KB"
                  % (len(src.encode("utf-8")) / 1024.0))
        else:
            print("!! markers not found in", args.emit)


if __name__ == "__main__":
    main()
