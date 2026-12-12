#!/usr/bin/env python3
"""豆芽（桌宠）B 档资产管理器：AI 立绘 → 头/身两件套 + 表情层。

为什么是两件而不是 23 件：
  程序化手画的 23 件套（make_pet_parts.py）骨架是对的，但画风到不了"精细"，
  而 AI 单独出单件时朝向/比例会跑偏（实测：整图→只出头，头直接转成正面）。
  于是改成：一张 AI 立绘定死画风与比例，只沿"脖子"切一刀，得到头、身两件；
  精细度与立绘一致，接缝只有一个，还正好被卫衣领口盖住。
  豆芽的设定是"有点懒、话不多"，本来也不需要迈大步——头可以点、可以歪，
  身体呼吸、轻摆、飘着挪，比硬做双腿交替更像她，也彻底避开关节接缝。

产出：
  plugins/assets/pet_douya/parts/head.png      头（含头发、五官、呆毛）
  plugins/assets/pet_douya/parts/body.png      身体（含卫衣、短裤、腿、鞋）
  plugins/assets/pet_douya/parts/shadow.png    脚下软影
  plugins/assets/pet_douya/douya.rig.json      骨骼与锚点
"""
from __future__ import annotations

import json
import os
import sys

import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
ASSET = os.path.join(ROOT, "plugins", "assets", "pet_douya")
SRC = os.path.join(ASSET, "source", "douya_base.png")

CANVAS = 768                 # 画布边长（贴图坐标系）
BODY_TOP = 0.086             # 角色头顶在画布里的位置
BODY_BOT = 0.926             # 脚底
NECK = 0.435                 # 脖子切线（占立绘高度比例，实测领口上方一点）
NECK_OVERLAP = 14            # 头和身的重叠像素（立绘坐标系），藏接缝用


def load_base():
    im = Image.open(SRC).convert("RGBA")
    a = np.array(im)[:, :, 3]
    ys, xs = np.where(a > 32)
    box = (xs.min(), ys.min(), xs.max() + 1, ys.max() + 1)
    return im, box


def to_canvas(im, box):
    """把角色等比缩到画布里的固定高度，脚底贴 BODY_BOT。"""
    ch = box[3] - box[1]
    scale = (BODY_BOT - BODY_TOP) * CANVAS / ch
    new = im.resize((round(im.width * scale), round(im.height * scale)), Image.LANCZOS)
    out = Image.new("RGBA", (CANVAS, CANVAS), (0, 0, 0, 0))
    x = round(CANVAS * 0.5 - (box[0] + box[2]) / 2 * scale)
    y = round(BODY_BOT * CANVAS - box[3] * scale)
    out.alpha_composite(new, (x, y))
    return out, scale, (x, y)


def cut(im, top_keep_below=None, bottom_keep_above=None):
    arr = np.array(im)
    if top_keep_below is not None:      # 只保留下半部分（上半透明）
        arr[:top_keep_below, :, 3] = 0
    if bottom_keep_above is not None:   # 只保留上半部分（下半透明）
        arr[bottom_keep_above:, :, 3] = 0
    return Image.fromarray(arr)


def crop_part(im):
    """裁到内容外框，返回 (贴图, offset)，offset 是 (x,y) 在画布里的像素位置。"""
    a = np.array(im)[:, :, 3]
    ys, xs = np.where(a > 8)
    x0, y0, x1, y1 = xs.min(), ys.min(), xs.max() + 1, ys.max() + 1
    return im.crop((x0, y0, x1, y1)), (int(x0), int(y0))


def main():
    out_dir = os.path.join(ASSET, "parts")
    os.makedirs(out_dir, exist_ok=True)

    base, box = load_base()
    canvas_img, scale, origin = to_canvas(base, box)

    neck_y = round((box[1] + (box[3] - box[1]) * NECK) * scale + origin[1])
    overlap = max(6, round(NECK_OVERLAP * scale))

    head_full = cut(canvas_img, bottom_keep_above=neck_y + overlap)
    body_full = cut(canvas_img, top_keep_below=neck_y - overlap)

    joints = {
        "neck": (0.508, neck_y / CANVAS),
        "chest": (0.500, 0.560),
        "hip": (0.505, 0.742),
        "feet": (0.540, BODY_BOT),
        "shadow": (0.520, 0.932),
    }

    parts = {}
    for pid, img, z, bone, joint in (
        ("head", head_full, 30, "head", "neck"),
        ("body", body_full, 20, "body", "hip"),
    ):
        tex, off = crop_part(img)
        tex.save(os.path.join(out_dir, pid + ".png"), optimize=True)
        jx, jy = joints[joint][0] * CANVAS, joints[joint][1] * CANVAS
        parts[pid] = {
            "img": "parts/%s.png" % pid,
            "bone": bone,
            "z": z,
            "offset": [off[0], off[1]],
            "size": [tex.width, tex.height],
            # 锚点：骨骼原点在这张贴图里的归一化位置（可落在 [0,1] 之外）
            "pivot": [(jx - off[0]) / tex.width, (jy - off[1]) / tex.height],
        }

    # 脚下软影：程序画一个椭圆，别让 AI 给（AI 画的影子会带地面）
    sh = Image.new("RGBA", (int(CANVAS * 0.29), int(CANVAS * 0.046)), (0, 0, 0, 0))
    from PIL import ImageDraw
    d = ImageDraw.Draw(sh)
    d.ellipse((0, 0, sh.width - 1, sh.height - 1), fill=(20, 16, 14, 58))
    sh.save(os.path.join(out_dir, "shadow.png"), optimize=True)
    parts["shadow"] = {
        "img": "parts/shadow.png",
        "bone": "shadow",
        "z": 5,
        "offset": [round(joints["shadow"][0] * CANVAS - sh.width / 2),
                   round(joints["shadow"][1] * CANVAS - sh.height / 2)],
        "size": [sh.width, sh.height],
        "pivot": [0.5, 0.5],
    }

    rig = {
        "version": 2,
        "name": "douya",
        "source": "source/douya_base.png",
        "canvas": CANVAS,
        "ref_height": [BODY_TOP, BODY_BOT],
        "bones": {
            "body": {"parent": None, "origin": list(joints["hip"])},
            "head": {"parent": "body", "origin": [joints["neck"][0], joints["neck"][1]]},
            "shadow": {"parent": None, "origin": [joints["shadow"][0], joints["shadow"][1]]},
        },
        "joints": {k: list(v) for k, v in joints.items()},
        "parts": parts,
        "face": {},          # 表情层待补：眼、口、眉
        "slots": {           # 以后加元素挂这里：围巾、耳机、手里的小东西
            "head_top": [0.500, 0.120],
            "neck": [0.500, 0.470],
            "hand_near": [0.600, 0.700],
            "hand_far": [0.400, 0.700],
        },
        "pose": {
            "idle": {"head": 0.0, "body": 0.0},
            "nod": {"head": 4.0, "body": 1.0},
            "tilt": {"head": -5.0, "body": -1.5},
        },
    }
    with open(os.path.join(ASSET, "douya.rig.json"), "w") as f:
        json.dump(rig, f, ensure_ascii=False, indent=1)
    print("canvas scale=%.3f origin=%s neck_y=%d" % (scale, origin, neck_y))
    for k, v in parts.items():
        print("  %-7s %dx%d pivot=(%.2f,%.2f)" % (k, v["size"][0], v["size"][1],
                                                 v["pivot"][0], v["pivot"][1]))


if __name__ == "__main__":
    main()
