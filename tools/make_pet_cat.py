#!/usr/bin/env python3
"""生成桌面宠物的帧素材（程序化画猫，不依赖任何美术资源）。

为什么用脚本画而不是塞图片：
  * 帧和帧之间必须严格对齐（同一副骨架换姿态），手绘/AI 生成的序列帧
    总会有几像素的漂移，走起来像抽搐；
  * 单文件插件只有一份 .py，图片得 base64 内联，能省一字节是一字节。
    纯色块 + 调色板量化，256px 一帧只有 3~6KB。

用法:
    /usr/bin/python3 tools/make_pet_cat.py --out /tmp/petframes        # 出 PNG + 预览拼图
    /usr/bin/python3 tools/make_pet_cat.py --emit plugins/examples/pet_cat.py
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import math
import os

from PIL import Image, ImageDraw

# 尺寸：素材按 256 出，宿主按屏幕等比缩放。4K 上宠物也就 200px 上下，
# 256 的源已经比显示尺寸大，再大只是白占内存。
SIZE = 256
SS = 4                      # 超采样倍数（先画 4 倍再缩，边缘才不毛）

FUR = (240, 163, 88, 255)       # 橘猫主色
FUR_DARK = (208, 122, 40, 255)  # 虎斑
CREAM = (255, 245, 232, 255)    # 肚皮/口鼻
EAR_IN = (247, 186, 150, 255)
INK = (58, 40, 28, 255)         # 描边
EYE = (44, 38, 34, 255)
NOSE = (226, 118, 100, 255)
SHADOW = (0, 0, 0, 42)

BODY_W = max(2, int(0.009 * SIZE * SS))     # 描边
OW = max(1, int(0.0045 * SIZE * SS))        # 描边外扩


class Pen(object):
    """把 0..1 的坐标换算成像素，省得每处都乘 S。"""

    def __init__(self, dr, s):
        self.dr = dr
        self.s = s

    def xy(self, *pts):
        return [(x * self.s, y * self.s) for x, y in pts]

    def ellipse(self, box, fill):
        x0, y0, x1, y1 = box
        self.dr.ellipse([x0 * self.s, y0 * self.s, x1 * self.s, y1 * self.s],
                        fill=fill)

    def ring(self, box, fill, ink=INK, w=OW):
        x0, y0, x1, y1 = box
        self.dr.ellipse([x0 * self.s - w, y0 * self.s - w,
                         x1 * self.s + w, y1 * self.s + w], fill=ink)
        self.dr.ellipse([x0 * self.s, y0 * self.s, x1 * self.s, y1 * self.s],
                        fill=fill)

    def poly(self, pts, fill, ink=None, w=0):
        p = self.xy(*pts)
        self.dr.polygon(p, fill=fill)
        if ink is not None:
            self.dr.line(p + [p[0]], fill=ink, width=max(1, w), joint="curve")

    def rrect(self, box, fill, r, ink=INK, w=OW):
        x0, y0, x1, y1 = [v * self.s for v in box]
        rr = max(1, int(r * self.s))
        self.dr.rounded_rectangle([x0 - w, y0 - w, x1 + w, y1 + w], radius=rr + w,
                                  fill=ink)
        self.dr.rounded_rectangle([x0, y0, x1, y1], radius=rr, fill=fill)

    def tail(self, pts, thick, fill, ink=INK):
        """尾巴：沿折线铺一串圆，根粗尾细，先描边再填色。"""
        for pass_ in (0, 1):
            for i in range(len(pts) - 1):
                (x0, y0), (x1, y1) = pts[i], pts[i + 1]
                for k in range(7):
                    t = k / 6.0
                    cx, cy = x0 + (x1 - x0) * t, y0 + (y1 - y0) * t
                    r = thick * (1.0 - 0.32 * (i + t) / (len(pts) - 1)) / 2.0
                    r = r + (OW / self.s if pass_ == 0 else 0)
                    self.dr.ellipse([(cx - r) * self.s, (cy - r) * self.s,
                                     (cx + r) * self.s, (cy + r) * self.s],
                                    fill=ink if pass_ == 0 else fill)

    def stripes(self, cx, base_y, count=3, dx=0.055, h=0.05, w=0.016):
        """背上的虎斑：短弧，开口朝下。"""
        for i in range(count):
            x = cx + (i - (count - 1) / 2.0) * dx
            self.dr.arc([(x - w) * self.s, (base_y - h) * self.s,
                         (x + w) * self.s, (base_y + h) * self.s],
                        205, 335, fill=FUR_DARK, width=int(0.012 * self.s))


def _head(pen, hx, hy, scale=1.0, sleepy=False):
    """头部（先耳后脸）。"""
    s = scale
    pen.poly([(hx - 0.105 * s, hy - 0.045 * s), (hx - 0.072 * s, hy - 0.145 * s),
              (hx - 0.012 * s, hy - 0.055 * s)], FUR, INK, BODY_W)
    pen.poly([(hx - 0.088 * s, hy - 0.062 * s), (hx - 0.070 * s, hy - 0.118 * s),
              (hx - 0.032 * s, hy - 0.062 * s)], EAR_IN)
    pen.poly([(hx + 0.012 * s, hy - 0.055 * s), (hx + 0.070 * s, hy - 0.148 * s),
              (hx + 0.108 * s, hy - 0.040 * s)], FUR, INK, BODY_W)
    pen.poly([(hx + 0.038 * s, hy - 0.062 * s), (hx + 0.070 * s, hy - 0.118 * s),
              (hx + 0.092 * s, hy - 0.052 * s)], EAR_IN)
    pen.ring((hx - 0.108 * s, hy - 0.092 * s, hx + 0.108 * s, hy + 0.078 * s), FUR)
    for dx in (-0.028, 0.014):
        pen.dr.arc([(hx + (dx - 0.014) * s) * pen.s, (hy - 0.088 * s) * pen.s,
                    (hx + (dx + 0.014) * s) * pen.s, (hy - 0.030 * s) * pen.s],
                   250, 290, fill=FUR_DARK, width=int(0.010 * pen.s))
    # 口鼻贴着脸内侧，不许出界
    pen.ellipse((hx + 0.004 * s, hy + 0.004 * s, hx + 0.098 * s, hy + 0.068 * s), CREAM)
    pen.ellipse((hx + 0.074 * s, hy + 0.014 * s, hx + 0.098 * s, hy + 0.032 * s), NOSE)
    ex, ey = hx + 0.044 * s, hy - 0.012 * s
    if sleepy:
        pen.dr.arc([(ex - 0.022 * s) * pen.s, (ey - 0.020 * s) * pen.s,
                    (ex + 0.022 * s) * pen.s, (ey + 0.020 * s) * pen.s],
                   200, 340, fill=EYE, width=int(0.010 * pen.s))
    else:
        pen.ellipse((ex - 0.023 * s, ey - 0.025 * s, ex + 0.023 * s, ey + 0.025 * s), EYE)
        pen.ellipse((ex - 0.004 * s, ey - 0.020 * s, ex + 0.011 * s, ey - 0.004 * s),
                    (255, 255, 255, 225))
    for dy in (0.000, 0.018):
        pen.dr.line([(hx + 0.090 * s) * pen.s, (hy + (0.030 + dy) * s) * pen.s,
                     (hx + 0.150 * s) * pen.s, (hy + (0.016 + dy) * s) * pen.s],
                    fill=(255, 255, 255, 140), width=max(1, int(0.004 * pen.s)))


def _back_stripes(pen, cx, cy, rx, ry, xs, length=0.055, width=0.014):
    """沿椭圆背脊画虎斑：先按椭圆方程求出背线 y，再往下短短一笔，保证全在身体里。"""
    for x in xs:
        k = (x - cx) / rx
        if abs(k) >= 0.98:
            continue
        top = cy - ry * math.sqrt(1.0 - k * k)
        pen.dr.rounded_rectangle(
            [(x - width / 2) * pen.s, (top + 0.012) * pen.s,
             (x + width / 2) * pen.s, (top + 0.012 + length) * pen.s],
            radius=width * pen.s / 2, fill=FUR_DARK)


def _leg(pen, hip_x, hip_y, foot_x, foot_y, w=0.030, sock=False):
    """一条腿：髋部固定、脚掌左右摆。多边形腿身 + 同色脚掌，不再单独描脚边
    （之前给脚掌描了一圈墨色，200px 下看着像两根白棍顶着黑盖子）。"""
    fill = FUR
    paw = CREAM if sock else FUR
    pts = [(hip_x - w, hip_y), (hip_x + w, hip_y),
           (foot_x + w * 0.90, foot_y - 0.012), (foot_x - w * 0.90, foot_y - 0.012)]
    pen.poly(pts, fill, INK, int(0.0055 * pen.s))
    pen.dr.ellipse([(foot_x - w * 1.00) * pen.s, (foot_y - 0.014) * pen.s,
                    (foot_x + w * 1.00) * pen.s, (foot_y + 0.013) * pen.s],
                   fill=paw)
    pen.dr.arc([(foot_x - w * 1.00) * pen.s, (foot_y - 0.016) * pen.s,
                (foot_x + w * 1.00) * pen.s, (foot_y + 0.014) * pen.s],
               10, 170, fill=INK, width=max(1, int(0.0050 * pen.s)))


def draw_cat(pose="idle", phase=0.0):
    """侧身橘猫。0..1 坐标，脚底 0.93，脸朝右（宿主翻转画朝左）。

    pose: idle（坐）/ sit / walk / sleep
    phase: 0..1 动画相位（呼吸、迈腿、尾摆），首尾帧可无缝衔接。
    画序：影子 → 尾巴 → 后腿 → 身体 → 斑纹 → 前腿 → 胸兜 → 头。
    """
    S = SIZE * SS
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    pen = Pen(ImageDraw.Draw(img), S)
    pen.s = S
    sw = math.sin(phase * 2 * math.pi)          # -1..1
    bob = 0.007 * sw

    pen.ellipse((0.17, 0.888, 0.88, 0.945), SHADOW)

    if pose == "sleep":
        b = 0.005 * sw
        pen.tail([(0.33, 0.895), (0.20, 0.905), (0.145, 0.865), (0.20, 0.835)],
                 0.072, FUR)
        pen.rrect((0.185, 0.680 + b, 0.720, 0.905 + b), FUR, 0.120)
        _back_stripes(pen, 0.45, 0.7925 + b, 0.2675, 0.1125,
                      (0.35, 0.44, 0.53), length=0.045, width=0.026)
        pen.ellipse((0.28, 0.800 + b, 0.55, 0.890 + b), CREAM)
        _head(pen, 0.700, 0.740 + b, 0.95, sleepy=True)
        return img.resize((SIZE, SIZE), Image.LANCZOS)

    if pose == "walk":
        # 后腿（先画，被身体压住根部）
        _leg(pen, 0.315, 0.700, 0.315 - sw * 0.050, 0.928, 0.031)
        _leg(pen, 0.395, 0.700, 0.395 + sw * 0.050, 0.928, 0.030)
        # 尾巴
        pen.tail([(0.215, 0.640), (0.140, 0.560 + 0.035 * sw),
                  (0.115, 0.450), (0.170, 0.390 + 0.020 * sw)], 0.068, FUR)
        # 身体
        pen.ring((0.205, 0.500 + bob, 0.775, 0.855 + bob), FUR)
        _back_stripes(pen, 0.49, 0.677 + bob, 0.285, 0.178,
                      (0.36, 0.46, 0.56), length=0.055, width=0.020)
        pen.ellipse((0.285, 0.690 + bob, 0.690, 0.848 + bob), CREAM)
        # 前腿（白袜子）
        _leg(pen, 0.625, 0.720, 0.625 + sw * 0.045, 0.925, 0.026, sock=True)
        _leg(pen, 0.700, 0.720, 0.700 - sw * 0.045, 0.925, 0.025, sock=True)
        _head(pen, 0.730, 0.520 + bob, 1.0)
        return img.resize((SIZE, SIZE), Image.LANCZOS)

    # ---- 坐姿（idle 呼吸 / sit 眨眼）
    pen.tail([(0.300, 0.855), (0.200, 0.830 + 0.010 * sw),
              (0.148, 0.720), (0.212, 0.640 + 0.014 * sw)], 0.076, FUR)
    # 后腿屁股
    pen.rrect((0.245, 0.620 + bob, 0.610, 0.900 + bob), FUR, 0.155)
    _back_stripes(pen, 0.4275, 0.695 + bob, 0.1825, 0.075,
                  (0.36, 0.46), length=0.045, width=0.022)
    # 胸（比屁股高一点，形成坐姿的斜线）
    pen.ring((0.445, 0.575 + bob, 0.675, 0.885 + bob), FUR)
    pen.ellipse((0.430, 0.660 + bob, 0.640, 0.870 + bob), CREAM)
    # 前腿（白袜子）
    _leg(pen, 0.522, 0.740, 0.522, 0.925, 0.024, sock=True)
    _leg(pen, 0.592, 0.740, 0.592, 0.925, 0.024, sock=True)
    hx = 0.700 + (0.010 * sw if pose == "sit" else 0.0)
    _head(pen, hx, 0.510 + bob, 1.0, sleepy=(pose == "sit" and phase > 0.55))
    return img.resize((SIZE, SIZE), Image.LANCZOS)


def build_frames():
    """每个状态一组帧。帧数少是有意的：插件源码要装下所有 base64。"""
    out = {}
    out["idle"] = [draw_cat("idle", i / 2.0) for i in range(2)]
    out["sit"] = [draw_cat("sit", i / 4.0) for i in range(2)]
    out["walk"] = [draw_cat("walk", i / 4.0) for i in range(4)]
    out["sleep"] = [draw_cat("sleep", i / 2.0) for i in range(2)]
    return out


def to_base64(img):
    """PNG8 调色板：平涂素材 128 色足够，体积比真彩小一个数量级。"""
    buf = io.BytesIO()
    q = img.convert("RGBA").quantize(colors=128, method=Image.FASTOCTREE,
                                     dither=Image.NONE)
    q.save(buf, format="PNG", optimize=True)
    return base64.b64encode(buf.getvalue()).decode("ascii")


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
    print("base64 total: %.1f KB" % (total / 1024.0))

    if args.out:
        os.makedirs(args.out, exist_ok=True)
        for state, imgs in frames.items():
            for i, im in enumerate(imgs):
                im.save(os.path.join(args.out, "%s_%d.png" % (state, i)))
        cols = max(len(v) for v in frames.values())
        sheet = Image.new("RGB", (cols * SIZE, len(frames) * SIZE), (28, 30, 34))
        for r, (state, imgs) in enumerate(frames.items()):
            for c, im in enumerate(imgs):
                sheet.paste(im, (c * SIZE, r * SIZE), im)
        path = args.sheet or os.path.join(args.out, "sheet.png")
        sheet.save(path)
        print("sheet ->", path)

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
