#!/usr/bin/env python3
"""桌面角色的画具：调色板 + 笔。

`make_pet_girl.py`（整帧拼图，A 档）和 `make_pet_parts.py`（部件贴图，B 档）
共用这一份，改配色只改这里，两边一起变。

坐标一律 0..1（左上角原点、y 向下），像素换算由 Pen 做；描边用「先在坐标空间外扩
再填色」的办法，所以形状之间重叠的地方不会出现内部线。
"""
from __future__ import annotations

import math

# ---- 色板（base + 同色暗部；量化到 96 色仍不出色带） ----
SKIN = (255, 222, 198, 255)
SKIN_SH = (231, 187, 161, 255)
SKIN_LT = (255, 236, 220, 255)
HAIR = (56, 45, 60, 255)
HAIR_SH = (38, 30, 42, 255)
HAIR_LT = (110, 96, 118, 255)
TOP = (247, 244, 236, 255)          # 卫衣
TOP_SH = (208, 201, 188, 255)
CORD = (168, 160, 146, 255)        # 抽绳、口袋线这些浅色细节
TOP_DK = (185, 177, 164, 255)
GREEN = (46, 108, 92, 255)          # 短裤 / 袜口 / 瞳
GREEN_SH = (30, 76, 64, 255)
SHOE = (72, 60, 70, 255)
SHOE_SH = (54, 45, 54, 255)
SOLE = (152, 144, 152, 255)
INK = (58, 40, 28, 255)             # 描边（与橘猫同一支笔）
BLUSH = (240, 156, 134, 255)
EYE_WHITE = (255, 253, 250, 255)
LASH = (34, 26, 29, 255)
MOUTH_IN = (146, 80, 80, 255)
SHADOW = (0, 0, 0, 46)

PALETTE = {
    "skin": "#FFDEC6", "skin_sh": "#E7BBA1", "hair": "#382D3C",
    "hair_sh": "#261E2A", "top": "#F7F4EC", "top_sh": "#D0C9BC",
    "green": "#2E6C5C", "green_sh": "#1E4C40", "shoe": "#483C46",
    "ink": "#3A281C", "blush": "#F09C86",
}


def stroke(size_px, ratio=0.0092):
    """描边像素宽：跟着画布尺寸走，256 和 768 看起来一样粗。"""
    return max(2, int(ratio * size_px))


class Pen(object):
    def __init__(self, dr, s, body_w=None, line_w=None):
        self.dr = dr
        self.s = s
        self.body_w = body_w if body_w is not None else stroke(s)
        self.line_w = line_w if line_w is not None else max(1, int(0.0042 * s))

    def px(self, *pts):
        return [(x * self.s, y * self.s) for x, y in pts]

    def ellipse(self, box, fill):
        x0, y0, x1, y1 = box
        self.dr.ellipse([x0 * self.s, y0 * self.s, x1 * self.s, y1 * self.s],
                        fill=fill)

    def ring(self, box, fill, ink=INK, w=None):
        w = self.body_w if w is None else w
        x0, y0, x1, y1 = box
        self.dr.ellipse([x0 * self.s - w, y0 * self.s - w,
                         x1 * self.s + w, y1 * self.s + w], fill=ink)
        self.dr.ellipse([x0 * self.s, y0 * self.s, x1 * self.s, y1 * self.s],
                        fill=fill)

    def poly(self, pts, fill, ink=None, w=None):
        w = self.body_w if w is None else w
        p = self.px(*pts)
        self.dr.polygon(p, fill=fill)
        if ink is not None:
            self.dr.line(p + [p[0]], fill=ink, width=int(w), joint="curve")

    def blob(self, shapes, fill, ink=INK, w=None):
        """多个形状合成一个剪影，只在外缘留描边。见模块注释。"""
        w = self.body_w if w is None else w
        d = w / float(self.s)
        for expanded in (True, False):
            color = ink if expanded else fill
            for sh in shapes:
                kind = sh[0]
                if kind == "e":
                    x0, y0, x1, y1 = sh[1]
                    e = d if expanded else 0.0
                    self.dr.ellipse([(x0 - e) * self.s, (y0 - e) * self.s,
                                     (x1 + e) * self.s, (y1 + e) * self.s], fill=color)
                elif kind == "r":
                    x0, y0, x1, y1 = sh[1]
                    e = d if expanded else 0.0
                    self.dr.rounded_rectangle(
                        [(x0 - e) * self.s, (y0 - e) * self.s,
                         (x1 + e) * self.s, (y1 + e) * self.s],
                        radius=(sh[2] + e) * self.s, fill=color)
                else:
                    pts = sh[1]
                    if expanded:
                        mx = sum(q[0] for q in pts) / len(pts)
                        my = sum(q[1] for q in pts) / len(pts)
                        grown = []
                        for x, y in pts:
                            dx, dy = x - mx, y - my
                            n = math.hypot(dx, dy) or 1.0
                            grown.append((x + dx / n * d, y + dy / n * d))
                    else:
                        grown = pts
                    self.dr.polygon(self.px(*grown), fill=color)

    def capsule(self, a, b, w, fill, ink=INK):
        pa, pb = self.px(a, b)
        self.dr.line([pa, pb], fill=ink, width=int(w * self.s + self.body_w * 2))
        for p in (pa, pb):
            r = w * self.s / 2 + self.body_w
            self.dr.ellipse([p[0] - r, p[1] - r, p[0] + r, p[1] + r], fill=ink)
        self.dr.line([pa, pb], fill=fill, width=int(w * self.s))
        for p in (pa, pb):
            r = w * self.s / 2
            self.dr.ellipse([p[0] - r, p[1] - r, p[0] + r, p[1] + r], fill=fill)

    def curve(self, pts, w, fill, ink=INK):
        p = self.px(*pts)
        self.dr.line(p, fill=ink, width=int(w * self.s + self.body_w * 2), joint="curve")
        self.dr.line(p, fill=fill, width=int(w * self.s), joint="curve")
        for q in (p[0], p[-1]):
            r = w * self.s / 2 + self.body_w
            self.dr.ellipse([q[0] - r, q[1] - r, q[0] + r, q[1] + r], fill=ink)
        for q in (p[0], p[-1]):
            r = w * self.s / 2
            self.dr.ellipse([q[0] - r, q[1] - r, q[0] + r, q[1] + r], fill=fill)


def lerp(a, b, t):
    return a + (b - a) * t


def mid(a, b, t=0.5):
    return (lerp(a[0], b[0], t), lerp(a[1], b[1], t))


def bezier(p0, p1, p2, n=14):
    out = []
    for i in range(n + 1):
        t = i / float(n)
        out.append(((1 - t) ** 2 * p0[0] + 2 * (1 - t) * t * p1[0] + t * t * p2[0],
                    (1 - t) ** 2 * p0[1] + 2 * (1 - t) * t * p1[1] + t * t * p2[1]))
    return out
