#!/usr/bin/env python3
"""生成「豆芽」的 B 档部件资产：一张 rig + 二十来张带 pivot 的贴图。

为什么是部件不是整帧（A 档那套）：整帧再多也是「预制动画」，动作只能是我们
事先想好的那几个；部件 + 骨骼可以现场算——呼吸、头发摆动、视线跟随、走路时
手脚相位，全是运行时几个三角函数，加动作不用重烘素材，加配饰只是多挂一张图。

产出（默认写到 plugins/assets/pet_douya/）：
    douya.rig.json      骨骼 + 部件 + 表情 + 调色板
    parts/*.png         每张一个部件，已按透明边界裁切，尺寸各不相同
    preview/*.png       拼装预览（idle / walk×4 / sit / sleep / talk / happy / think / greet）

坐标约定：0..1、左上原点、y 向下，脚底落在 0.926；一律朝右画，朝左由渲染器整体翻转。

用法:
    /usr/bin/python3 tools/make_pet_parts.py --out plugins/assets/pet_douya
    /usr/bin/python3 tools/make_pet_parts.py --out /tmp/douya --zoom 2   # 预览放大看
"""
from __future__ import annotations

import argparse
import json
import math
import os

from PIL import Image, ImageDraw

from petdraw import (BLUSH, CORD, EYE_WHITE, GREEN, GREEN_SH, HAIR, HAIR_LT, HAIR_SH,
                     INK, LASH, MOUTH_IN, PALETTE, SHADOW, SHOE, SHOE_SH, SKIN,
                     SKIN_SH, SOLE, TOP, TOP_DK, TOP_SH, Pen, bezier, mid)

SIZE = 768                  # 成品贴图边长
SS = 2                      # 超采样倍数（1536 画布 → 768 输出）
S = SIZE * SS

# ---- 静置骨架（0..1）：所有部件都按这套坐标画，动画只改这些点 -------------
J = {
    "hip":    (0.525, 0.655),
    "hip_f":  (0.507, 0.655),
    "hip_n":  (0.543, 0.655),
    "neck":   (0.525, 0.445),
    "head":   (0.522, 0.240),
    "sh_f":   (0.416, 0.452),
    "el_f":   (0.402, 0.556),
    "ha_f":   (0.408, 0.652),
    "sh_n":   (0.636, 0.448),
    "el_n":   (0.652, 0.552),
    "ha_n":   (0.650, 0.648),
    "kn_f":   (0.494, 0.796),
    "ft_f":   (0.482, 0.892),
    "kn_n":   (0.560, 0.796),
    "ft_n":   (0.570, 0.892),
    "hem":    (0.525, 0.704),
    "shadow": (0.525, 0.923),
}

HW, HH = 0.136, 0.146      # 脸半径
CX, CY = J["head"]


def canvas():
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    return img, Pen(ImageDraw.Draw(img), S)


# ---- 各部件 --------------------------------------------------------------

def d_shadow(pen):
    pen.blob([("e", (J["hip"][0] - 0.132, 0.906, J["hip"][0] + 0.132, 0.940))],
             SHADOW, ink=SHADOW, w=0)


def d_hair_back(pen):
    """后发：齐耳内扣短发 = 上面一颗头形的球 + 下面一圈往外翻的发尾。"""
    pen.blob([
        ("e", (CX - HW - 0.008, CY - HH - 0.012, CX + HW - 0.004, CY + HH * 0.50)),
        ("e", (CX - HW - 0.022, CY - HH * 0.12, CX + HW - 0.040, CY + HH + 0.030)),
        ("e", (CX - HW + 0.012, CY - HH * 0.34, CX + HW - 0.018, CY + HH + 0.004)),
    ], HAIR)


def d_head_base(pen):
    pen.blob([("e", (CX - HW + 0.010, CY - HH + 0.004, CX + HW + 0.006, CY + HH - 0.004))],
             SKIN)
    # 下颌与脸颊的一点暗部：平涂人物全靠这一笔立起来
    pen.dr.arc(pen.px((CX - 0.082, CY + 0.064), (CX + 0.102, CY + 0.138)),
               24, 156, fill=SKIN_SH, width=int(pen.line_w * 1.6))
    pen.dr.arc(pen.px((CX + 0.052, CY - 0.050), (CX + HW - 0.002, CY + 0.060)),
               250, 350, fill=SKIN_SH, width=int(pen.line_w * 1.3))


def d_hair_front(pen):
    # 刘海：一整块盖住额头，下缘三个尖，尖端一律留在眉毛之上
    lip = [(CX + 0.086, CY - 0.058), (CX + 0.052, CY - 0.044),
           (CX + 0.018, CY - 0.062), (CX - 0.014, CY - 0.046),
           (CX - 0.048, CY - 0.064), (CX - 0.082, CY - 0.048),
           (CX - 0.104, CY - 0.062)]
    pen.blob([("p", [(CX - HW - 0.004, CY - 0.074),
                     (CX - HW + 0.004, CY - 0.110),
                     (CX - HW * 0.62, CY - HH - 0.014),
                     (CX - 0.010, CY - HH - 0.020),
                     (CX + HW * 0.50, CY - HH - 0.014),
                     (CX + HW - 0.004, CY - 0.100),
                     (CX + HW + 0.002, CY - 0.062)] + lip)], HAIR)
    # 两笔分缕，压在发块里，别伸出来
    pen.dr.line(pen.px((CX + 0.004, CY - HH + 0.004), (CX + 0.012, CY - 0.070)),
                fill=HAIR_SH, width=int(pen.line_w * 1.7))
    pen.dr.line(pen.px((CX + 0.062, CY - HH + 0.010), (CX + 0.066, CY - 0.062)),
                fill=HAIR_SH, width=int(pen.line_w * 1.7))
    # 鬓角
    pen.blob([("p", [(CX - HW + 0.008, CY - 0.060), (CX - HW + 0.034, CY - 0.046),
                     (CX - HW + 0.030, CY + 0.082), (CX - HW + 0.006, CY + 0.066)])],
             HAIR)
    # 呆毛
    pen.curve([(CX + 0.002, CY - HH - 0.006), (CX + 0.024, CY - HH - 0.056),
               (CX + 0.064, CY - HH - 0.044)], 0.0085, HAIR)
    # 高光
    pen.dr.arc(pen.px((CX - 0.086, CY - 0.112), (CX + 0.026, CY - 0.012)),
               208, 294, fill=HAIR_LT, width=int(pen.line_w * 1.6))


EX, EY = CX + 0.052, CY - 0.002


def d_eyes_open(pen):
    """半垂眼：虹膜画满，上眼睑压掉上面三成，再用一笔睫毛线封口。"""
    pen.ring((EX - 0.034, EY - 0.040, EX + 0.034, EY + 0.040), EYE_WHITE, INK, pen.line_w + 1)
    pen.ellipse((EX - 0.021, EY - 0.029, EX + 0.021, EY + 0.029), GREEN)
    pen.ellipse((EX - 0.012, EY - 0.016, EX + 0.012, EY + 0.016), LASH)
    pen.ellipse((EX - 0.020, EY - 0.027, EX - 0.004, EY - 0.011), (255, 255, 255, 240))
    # 上眼睑：一块皮肤色的饼切，压住眼球上半
    pen.dr.pieslice([(EX - 0.038) * S, (EY - 0.052) * S,
                     (EX + 0.038) * S, (EY + 0.010) * S], 180, 360, fill=SKIN)
    # 睫毛线（平直，这是"懒"的来源）
    pen.curve([(EX - 0.034, EY - 0.020), (EX + 0.004, EY - 0.024),
               (EX + 0.034, EY - 0.016)], 0.0050, LASH)
    # 外眼角一挑
    pen.curve([(EX + 0.034, EY - 0.020), (EX + 0.050, EY - 0.034)], 0.0050, LASH)


def d_eyes_closed(pen):
    pen.dr.arc(pen.px((EX - 0.036, EY - 0.026), (EX + 0.036, EY + 0.024)),
               20, 160, fill=LASH, width=int(pen.line_w * 2.2))
    pen.curve([(EX + 0.034, EY + 0.002), (EX + 0.048, EY - 0.008)], 0.0046, LASH)


def d_eyes_happy(pen):
    pen.dr.arc(pen.px((EX - 0.036, EY - 0.020), (EX + 0.036, EY + 0.030)),
               200, 340, fill=LASH, width=int(pen.line_w * 2.4))
    pen.curve([(EX - 0.036, EY + 0.004), (EX - 0.050, EY - 0.008)], 0.0046, LASH)


def d_brow(pen):
    pen.curve([(CX + 0.030, CY - 0.078), (CX + 0.086, CY - 0.076)], 0.0040, LASH)


def d_mouth_closed(pen):
    pen.curve([(CX + 0.062, CY + 0.096), (CX + 0.080, CY + 0.098)],
              0.0048, INK)


def d_mouth_mid(pen):
    pen.ellipse((CX + 0.062, CY + 0.086, CX + 0.084, CY + 0.104), MOUTH_IN)


def d_mouth_open(pen):
    pen.ring((CX + 0.056, CY + 0.082, CX + 0.088, CY + 0.114), MOUTH_IN, INK, pen.line_w)


def d_blush(pen):
    pen.ellipse((CX + 0.010, CY + 0.050, CX + 0.072, CY + 0.082), BLUSH)


def d_torso(pen):
    sh_y = J["sh_n"][1]
    hem_y = J["hem"][1]
    l_sh, r_sh = 0.404, 0.648
    l_hem, r_hem = 0.400, 0.654
    # 脖子（跟躯干一起走，头转它不转）。不描边，靠领口压住，不然像画了个碗
    pen.ellipse((J["neck"][0] - 0.030, J["neck"][1] - 0.010,
                 J["neck"][0] + 0.030, sh_y + 0.028), SKIN_SH)
    # 帽子
    pen.blob([("e", (0.468, sh_y - 0.062, 0.592, sh_y + 0.026))], TOP_SH)
    left = bezier((l_sh, sh_y + 0.012), (l_sh + 0.026, hem_y - 0.070), (l_hem, hem_y), 16)
    right = bezier((r_sh, sh_y + 0.016), (r_sh - 0.020, hem_y - 0.070), (r_hem, hem_y), 16)
    top = bezier((l_sh, sh_y + 0.012), (0.524, sh_y - 0.030), (r_sh, sh_y + 0.016), 12)
    bottom = bezier((l_hem, hem_y), (0.527, hem_y + 0.026), (r_hem, hem_y), 12)
    outline = top + right[1:] + list(reversed(bottom))[1:] + list(reversed(left))[1:]
    pen.blob([("p", outline)], TOP)
    # 下摆螺纹
    rib = bezier((l_hem + 0.008, hem_y - 0.012), (0.527, hem_y + 0.012),
                 (r_hem - 0.008, hem_y - 0.012), 12)
    pen.curve(rib, 0.012, TOP_SH)
    # 抽绳：两笔细线，绳头点一小圆
    for dx in (0.556, 0.596):
        pen.dr.line(pen.px((dx, sh_y + 0.052), (dx + 0.004, sh_y + 0.104)),
                    fill=CORD, width=int(pen.line_w * 1.4))
        pen.ellipse((dx, sh_y + 0.102, dx + 0.012, sh_y + 0.114), CORD)
    # 口袋
    pen.dr.arc(pen.px((0.474, hem_y - 0.086), (0.606, hem_y - 0.024)),
               200, 340, fill=CORD, width=int(pen.line_w * 1.5))
    # 领口
    pen.dr.arc(pen.px((0.490, sh_y - 0.026), (0.588, sh_y + 0.030)),
               202, 338, fill=TOP_SH, width=int(pen.line_w * 2.0))


def d_arm_upper(pen, sh, el, ha, far=False):
    top = TOP_SH if far else TOP
    w = 0.046
    cuff = mid(el, ha, 0.20)
    pen.capsule(sh, cuff, w, top)
    c0, c1 = mid(el, cuff, 0.72), mid(el, cuff, 0.96)
    pen.capsule(c0, c1, w * 1.02, TOP_DK if far else TOP_SH)


def d_arm_lower(pen, sh, el, ha, far=False):
    skin = SKIN_SH if far else SKIN
    pen.capsule(el, ha, 0.038, skin)
    pen.ring((ha[0] - 0.026, ha[1] - 0.022, ha[0] + 0.026, ha[1] + 0.026), skin,
             INK, pen.line_w + 1)


def d_thigh(pen, hip, kn, far=False):
    skin = SKIN_SH if far else SKIN
    shorts = GREEN_SH if far else GREEN
    pen.capsule(hip, kn, 0.054, skin)
    pen.capsule(hip, mid(hip, kn, 0.46), 0.055, shorts)


def d_shin(pen, kn, ft, far=False):
    skin = SKIN_SH if far else SKIN
    sock = GREEN_SH if far else GREEN
    pen.capsule(kn, ft, 0.047, skin)
    pen.capsule(mid(kn, ft, 0.56), ft, 0.048, sock)


def d_shoe(pen, ft, far=False):
    shoe = SHOE_SH if far else SHOE
    box = (ft[0] - 0.044, ft[1] - 0.012, ft[0] + 0.050, ft[1] + 0.030)
    pen.blob([("r", box, 0.016)], shoe)
    pen.dr.line(pen.px((box[0] + 0.010, box[3] - 0.004), (box[2] - 0.008, box[3] - 0.004)),
                fill=(120, 112, 120, 255) if far else SOLE, width=int(pen.line_w * 1.5))


# ---- 部件表 --------------------------------------------------------------
# (id, 骨骼, 锚点关节, 绘制函数, z)。锚点＝该骨骼的旋转原点，渲染器靠它摆放。
PARTS = [
    ("shadow",       None,        "shadow", d_shadow,  5),
    ("thigh_far",    "thigh_f",   "hip_f", lambda p: d_thigh(p, J["hip_f"], J["kn_f"], True), 10),
    ("shin_far",     "shin_f",    "kn_f",  lambda p: d_shin(p, J["kn_f"], J["ft_f"], True), 11),
    ("shoe_far",     "shin_f",    "ft_f",  lambda p: d_shoe(p, J["ft_f"], True), 12),
    ("thigh_near",   "thigh_n",   "hip_n", lambda p: d_thigh(p, J["hip_n"], J["kn_n"], False), 14),
    ("shin_near",    "shin_n",    "kn_n",  lambda p: d_shin(p, J["kn_n"], J["ft_n"], False), 15),
    ("shoe_near",    "shin_n",    "ft_n",  lambda p: d_shoe(p, J["ft_n"], False), 16),
    ("torso",        "torso",     "hip",   d_torso, 30),
    ("arm_far_upper",  "upperarm_f", "sh_f", lambda p: d_arm_upper(p, J["sh_f"], J["el_f"], J["ha_f"], True), 34),
    ("arm_far_lower",  "lowerarm_f", "el_f", lambda p: d_arm_lower(p, J["sh_f"], J["el_f"], J["ha_f"], True), 35),
    ("hair_back",    "head",      "neck",  d_hair_back, 40),
    ("head_base",    "head",      "neck",  d_head_base, 42),
    ("blush",        "head",      "neck",  d_blush, 43),
    ("eyes_open",    "head",      "neck",  d_eyes_open, 44),
    ("eyes_closed",  "head",      "neck",  d_eyes_closed, 44),
    ("eyes_happy",   "head",      "neck",  d_eyes_happy, 44),
    ("mouth_closed", "head",      "neck",  d_mouth_closed, 44),
    ("mouth_mid",    "head",      "neck",  d_mouth_mid, 44),
    ("mouth_open",   "head",      "neck",  d_mouth_open, 44),
    ("brow",         "head",      "neck",  d_brow, 45),
    ("hair_front",   "head",      "neck",  d_hair_front, 46),
    ("arm_near_upper", "upperarm_n", "sh_n", lambda p: d_arm_upper(p, J["sh_n"], J["el_n"], J["ha_n"], False), 50),
    ("arm_near_lower", "lowerarm_n", "el_n", lambda p: d_arm_lower(p, J["sh_n"], J["el_n"], J["ha_n"], False), 51),
]

BONES = {
    "torso":     {"parent": None,       "from": J["hip"],  "to": J["neck"]},
    "head":      {"parent": "torso",    "from": J["neck"], "to": J["head"]},
    "upperarm_f": {"parent": "torso",   "from": J["sh_f"], "to": J["el_f"]},
    "lowerarm_f": {"parent": "upperarm_f", "from": J["el_f"], "to": J["ha_f"]},
    "upperarm_n": {"parent": "torso",   "from": J["sh_n"], "to": J["el_n"]},
    "lowerarm_n": {"parent": "upperarm_n", "from": J["el_n"], "to": J["ha_n"]},
    "thigh_f":   {"parent": "torso",    "from": J["hip_f"], "to": J["kn_f"]},
    "shin_f":    {"parent": "thigh_f",  "from": J["kn_f"],  "to": J["ft_f"]},
    "thigh_n":   {"parent": "torso",    "from": J["hip_n"], "to": J["kn_n"]},
    "shin_n":    {"parent": "thigh_n",  "from": J["kn_n"],  "to": J["ft_n"]},
}


def build(out_dir):
    parts_dir = os.path.join(out_dir, "parts")
    os.makedirs(parts_dir, exist_ok=True)
    meta = []
    total = 0
    for pid, bone, anchor, fn, z in PARTS:
        img, pen = canvas()
        fn(pen)
        bbox = img.getbbox()
        if not bbox:
            raise SystemExit("部件 %s 画出来是空的" % pid)
        pad = 4
        x0, y0, x1, y1 = bbox
        x0, y0 = max(0, x0 - pad), max(0, y0 - pad)
        x1, y1 = min(S, x1 + pad), min(S, y1 + pad)
        cut = img.crop((x0, y0, x1, y1)).resize(
            ((x1 - x0) // SS, (y1 - y0) // SS), Image.LANCZOS)
        name = "%s.png" % pid
        cut.save(os.path.join(parts_dir, name), optimize=True)
        total += os.path.getsize(os.path.join(parts_dir, name))
        ax, ay = J[anchor]
        meta.append({
            "id": pid,
            "file": "parts/%s" % name,
            "bone": bone,
            "z": z,
            "size": [cut.width, cut.height],
            # 锚点在贴图里的归一化位置：渲染器把这里对准骨骼原点
            "pivot": [round((ax * S - x0) / (x1 - x0), 4),
                      round((ay * S - y0) / (y1 - y0), 4)],
        })

    rig = {
        "version": 1,
        "name": "douya",
        "canvas": SIZE,
        "ref_height": 2160,
        "note": "0..1 归一化坐标，左上原点、y 向下，脚底 0.926；素材朝右，朝左由渲染器整体翻转",
        "palette": PALETTE,
        "bones": BONES,
        "parts": sorted(meta, key=lambda m: (m["z"], m["id"])),
        "face": {
            "eyes": {"calm": "eyes_open", "closed": "eyes_closed", "happy": "eyes_happy",
                     "sleep": "eyes_closed", "think": "eyes_open"},
            "mouth": {"closed": "mouth_closed", "mid": "mouth_mid", "open": "mouth_open"},
            "optional": ["brow", "blush"],
        },
        "shadow": {"part": "shadow", "anchor": [J["hip"][0], 0.923]},
    }
    rig_path = os.path.join(out_dir, "douya.rig.json")
    with open(rig_path, "w", encoding="utf-8") as fh:
        json.dump(rig, fh, ensure_ascii=False, indent=2)
    print("parts: %d 张，合计 %.0f KB" % (len(meta), total / 1024.0))
    for m in rig["parts"]:
        print("  %-16s %4dx%-4d pivot=(%.2f, %.2f)  bone=%s"
              % (m["id"], m["size"][0], m["size"][1], m["pivot"][0], m["pivot"][1],
                 m["bone"] or "-"))
    print("rig ->", rig_path)
    return rig_path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="plugins/assets/pet_douya")
    args = ap.parse_args()
    build(args.out)


if __name__ == "__main__":
    main()
