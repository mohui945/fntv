#!/usr/bin/env python3
"""豆芽姿态资产：AI 姿态图 → 坐/睡两套贴图，并补进 douya.rig.json 的 poses。

为什么按「头宽」对齐而不是按「身高」：
  坐姿、睡姿本身矮，按身高缩放进画布会把人放大成另一个人。头是这套画里最稳的
  尺子——立绘、坐、睡三张的头宽对齐，看起来才是同一个豆芽。
  
为什么坐姿仍要切头：
  坐着也会眨眼、也会说话，头必须是可动的那一件。睡姿例外：闭着眼画在整张图里，
  头不动反而对（睡着的人不会点头）。

产出：
  parts/body_sit.png    坐姿身体（头顶以下）
  parts/body_sleep.png  睡姿整体（含头，闭眼）
  douya.rig.json        追加 poses.sit / poses.sleep
"""
from __future__ import annotations

import argparse
import json
import os

import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
ASSET = os.path.join(ROOT, "plugins", "assets", "pet_douya")
CANVAS = 768
GROUND = 0.926              # 脚底/地面在画布里的位置
CENTER_X = 0.52
NECK_OVERLAP = 14


def ink_box(im, thresh=200):
    """墨迹外框。阈值取 200 而不是 32：AI 给的图常带一层柔和阴影，
    按 32 算会把半透明的边角也算进来，缩放尺子就跟着跑。"""
    a = np.array(im.convert("RGBA"))[:, :, 3]
    ys, xs = np.where(a > thresh)
    return xs.min(), ys.min(), xs.max() + 1, ys.max() + 1


def head_width(im, box):
    """头顶往下 15%~45% 这段里最宽的一行 = 头宽（含头发）。"""
    a = np.array(im.convert("RGBA"))[:, :, 3]
    h = box[3] - box[1]
    top, bot = box[1] + int(h * 0.15), box[1] + int(h * 0.45)
    best = 0
    for y in range(top, bot):
        row = np.where(a[y, :] > 32)[0]
        if row.size:
            best = max(best, row.max() - row.min())
    return best


def place(im, box, scale, bottom_frac=GROUND):
    """按给定缩放放进画布：横向居中到 CENTER_X，墨迹底边贴 bottom_frac。"""
    new = im.resize((max(1, round(im.width * scale)),
                     max(1, round(im.height * scale))), Image.LANCZOS)
    out = Image.new("RGBA", (CANVAS, CANVAS), (0, 0, 0, 0))
    x = round(CANVAS * CENTER_X - (box[0] + box[2]) / 2 * scale)
    y = round(bottom_frac * CANVAS - box[3] * scale)
    out.alpha_composite(new, (x, y))
    return out


def row_width(img):
    a = np.array(img)[:, :, 3]
    out = []
    for y in range(CANVAS):
        xs = np.where(a[y, :] > 32)[0]
        out.append(0 if not xs.size else int(xs.max() - xs.min() + 1))
    return out


def cut_mask(img, keep_lower_from=None, keep_upper_to=None):
    arr = np.array(img)
    if keep_lower_from is not None:
        arr[:keep_lower_from, :, 3] = 0
    if keep_upper_to is not None:
        arr[keep_upper_to:, :, 3] = 0
    return Image.fromarray(arr)


def crop_part(im):
    a = np.array(im)[:, :, 3]
    ys, xs = np.where(a > 8)
    x0, y0, x1, y1 = xs.min(), ys.min(), xs.max() + 1, ys.max() + 1
    return im.crop((x0, y0, x1, y1)), (int(x0), int(y0))


def part_entry(tex, off, pivot_xy, z, bone):
    return {
        "img": None,          # 调用方补路径
        "bone": bone,
        "z": z,
        "offset": [off[0], off[1]],
        "size": [tex.width, tex.height],
        "pivot": [(pivot_xy[0] - off[0]) / tex.width,
                  (pivot_xy[1] - off[1]) / tex.height],
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pose", required=True, choices=("sit", "sleep"))
    ap.add_argument("--src", required=True)
    ap.add_argument("--scale-mul", type=float, default=1.0,
                    help="在头宽对齐的基础上再乘一个系数（睡姿的头是横着的，"
                         "按头宽量不准，手工校一次）")
    ap.add_argument("--neck-dx", type=float, default=0.0,
                    help="颈关节横向微调（画布像素），坐姿的头常比身体中轴偏一点")
    ap.add_argument("--neck-frac", type=float, default=0.42,
                    help="坐姿脖子切线：占角色墨迹高度的比例（0.42 落在下巴下方、"
                         "卫衣领口上方）")
    args = ap.parse_args()

    rig_path = os.path.join(ASSET, "douya.rig.json")
    rig = json.load(open(rig_path, encoding="utf-8"))
    parts_dir = os.path.join(ASSET, "parts")

    # 立绘（站姿）头宽，作为缩放尺子
    base = Image.open(os.path.join(ASSET, "source", "douya_base.png")).convert("RGBA")
    bbox = ink_box(base)
    base_scale = (GROUND - 0.086) * CANVAS / (bbox[3] - bbox[1])
    ref_head = head_width(base, bbox) * base_scale

    src = Image.open(args.src).convert("RGBA")
    sb = ink_box(src)
    scale = ref_head / head_width(src, sb) * args.scale_mul
    canvas_img = place(src, sb, scale)

    poses = rig.setdefault("poses", {})
    poses.setdefault("stand", {
        "body": "body", "head": "head",
        "joints": {"neck": rig["joints"]["neck"], "feet": rig["joints"]["feet"]},
    })

    if args.pose == "sit":
        a = np.array(canvas_img)[:, :, 3]
        ys = np.where(a.max(axis=1) > 32)[0]
        neck_y = int(ys.min() + (ys.max() - ys.min()) * args.neck_frac)
        overlap = max(6, round(NECK_OVERLAP * scale))
        body_full = cut_mask(canvas_img, keep_lower_from=neck_y - overlap)
        tex, off = crop_part(body_full)
        tex.save(os.path.join(parts_dir, "body_sit.png"), optimize=True)
        feet_y = GROUND * CANVAS
        neck_x = float(np.mean(np.where(np.array(canvas_img)[neck_y, :, 3] > 32)[0])) + args.neck_dx
        entry = part_entry(tex, off, (neck_x, neck_y), 20, "body")
        entry["img"] = "parts/body_sit.png"
        rig["parts"]["body_sit"] = entry
        poses["sit"] = {
            "body": "body_sit",
            "head": "head",
            "joints": {"neck": [round(neck_x / CANVAS, 4), round(neck_y / CANVAS, 4)],
                       "feet": [rig["joints"]["feet"][0], GROUND]},
        }
        print("sit: neck_y=%d neck_x=%.1f 贴图 %dx%d offset=%s"
              % (neck_y, neck_x, tex.width, tex.height, off))

    else:
        tex, off = crop_part(canvas_img)
        tex.save(os.path.join(parts_dir, "body_sleep.png"), optimize=True)
        entry = part_entry(tex, off, (CANVAS * CENTER_X, GROUND * CANVAS), 20, "body")
        entry["img"] = "parts/body_sleep.png"
        rig["parts"]["body_sleep"] = entry
        poses["sleep"] = {
            "body": "body_sleep",
            "head": None,          # 闭眼已经画在图里，睡着的人不点头
            "joints": {"neck": rig["joints"]["neck"],
                       "feet": [rig["joints"]["feet"][0], GROUND]},
        }
        print("sleep: 贴图 %dx%d offset=%s" % (tex.width, tex.height, off))

    with open(rig_path, "w", encoding="utf-8") as f:
        json.dump(rig, f, ensure_ascii=False, indent=1)
    print("已写入 %s" % rig_path)


if __name__ == "__main__":
    main()
