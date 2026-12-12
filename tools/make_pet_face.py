#!/usr/bin/env python3
"""豆芽表情层：AI 出表情头 → 对齐 → 只取眼/口那一小片，贴回头部坐标。

为什么要"对齐再取片"而不是直接用 AI 的表情头：
  AI 每次出图的构图、缩放、留白都不一样（整图→头、草图重绘都验过，不可控）。
  但同一个参考头出的表情变体，**五官之外的像素几乎一致**，所以只要对齐好，
  把眼/口那一小块搬回原头，就能得到完全无接缝的表情，而头本身一张都不用重画。

用法：
  python3 tools/make_pet_face.py --var eyes_closed=/tmp/a.png \
      --var eyes_happy=/tmp/b.png --var mouth_open=/tmp/c.png
"""
from __future__ import annotations

import argparse
import json
import os

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

HERE = os.path.dirname(os.path.abspath(__file__))
ASSET = os.path.join(os.path.dirname(HERE), "plugins", "assets", "pet_douya")
HEAD = os.path.join(ASSET, "parts", "head.png")

# 贴片区域（归一化，相对头部贴图）。眼睛两只各一个椭圆，嘴一个小椭圆；
# 椭圆整体落在皮肤上，边界羽化 4px，替换后不留色块。
ELLIPSES = {
    "eyes": [(0.470, 0.608, 0.694, 0.800), (0.678, 0.608, 0.884, 0.800)],
    "mouth": [(0.700, 0.712, 0.860, 0.792)],
}
FEATHER = 0.012          # 羽化半径（占贴图宽）


def load_rgba(path):
    im = Image.open(path).convert("RGBA")
    # AI 有时给白底不透明：按"接近白"判成透明
    a = np.array(im)
    rgb = a[:, :, :3].astype(np.int16)
    near_white = (rgb.min(axis=2) > 236) & (rgb.ptp(axis=2) < 8)
    a[:, :, 3] = np.where(near_white, 0, a[:, :, 3])
    return Image.fromarray(a)


def hair_mask(im):
    """头发/描边的深色掩码，用来对齐：比整体剪影稳，因为它是同一颗头。"""
    a = np.array(im.convert("RGBA")).astype(np.float32)
    lum = a[:, :, :3].mean(axis=2)
    return ((lum < 110) & (a[:, :, 3] > 64)).astype(np.float32)


def _iou_at(m, mw, mh, base_mask, ox, oy):
    h, w = base_mask.shape
    x0, y0 = max(0, ox), max(0, oy)
    x1, y1 = min(mw, ox + w), min(mh, oy + h)
    if x1 - x0 < 30 or y1 - y0 < 30:
        return 0.0
    sub = m[y0:y1, x0:x1]
    ref = base_mask[y0 - oy:y1 - oy, x0 - ox:x1 - ox]
    inter = np.minimum(sub, ref).sum()
    union = np.maximum(sub, ref).sum() + 1e-6
    return float(inter / union)


def align(variant, base, base_mask):
    """按深色头发掩码对齐：先用 bbox 等比归一，再小范围搜 scale/平移。"""
    var_mask = hair_mask(variant)
    ys, xs = np.where(var_mask > 0.5)
    bys, bxs = np.where(base_mask > 0.5)
    vh = ys.max() - ys.min() + 1
    bh = bys.max() - bys.min() + 1
    sc0 = bh / vh
    best = (-1.0, sc0, 0, 0)
    for sc in sc0 * np.array([0.94, 0.97, 1.0, 1.03, 1.06]):
        rw, rh = max(2, int(variant.width * sc)), max(2, int(variant.height * sc))
        m = np.array(Image.fromarray((var_mask * 255).astype(np.uint8))
                     .resize((rw, rh), Image.BILINEAR)).astype(np.float32) / 255
        mys, mxs = np.where(m > 0.5)
        ox0 = int(round(bxs.min() - mxs.min()))
        oy0 = int(round(bys.min() - mys.min()))
        for dy in range(-10, 11, 2):
            for dx in range(-10, 11, 2):
                iou = _iou_at(m, rw, rh, base_mask, ox0 + dx, oy0 + dy)
                if iou > best[0]:
                    best = (iou, sc, ox0 + dx, oy0 + dy)
    iou, sc, ox, oy = best
    rw, rh = int(variant.width * sc), int(variant.height * sc)
    scaled = variant.resize((rw, rh), Image.LANCZOS)
    out = Image.new("RGBA", (base.width, base.height), (0, 0, 0, 0))
    out.alpha_composite(scaled, (ox, oy))
    return out, float(iou)


def restore_brows(patched, base, box):
    """眉是原头的一部分，表情变体里常常被抹掉。把原头的眉毛贴回去，眨眼才不"变脸"。"""
    be = base.crop(tuple(box))
    sub = patched
    x0, y0, x1, y1 = box
    a = np.array(be).astype(np.float32)
    lum = a[:, :, :3].mean(axis=2)
    band = np.zeros(lum.shape, bool)
    band[: int(a.shape[0] * 0.34), :] = True          # 只在上部找眉，不碰眼睑
    dark = ((lum < 118) & (a[:, :, 3] > 128) & band).astype(np.uint8) * 255
    m = np.array(Image.fromarray(dark).filter(ImageFilter.MaxFilter(3))
                 .filter(ImageFilter.GaussianBlur(0.8))).astype(np.float32) / 255
    a[:, :, 3] = (a[:, :, 3] * m).astype(np.uint8)
    out = sub.copy()
    out.alpha_composite(Image.fromarray(a.astype(np.uint8)), (0, 0))
    return out


def patch(aligned, base, name, kind):
    """按椭圆整片取变体的眼/口，羽化边缘，其余像素仍归原头。"""
    w, h = aligned.size
    mask = Image.new("L", (w, h), 0)
    d = ImageDraw.Draw(mask)
    for e in ELLIPSES[kind]:
        d.ellipse((e[0] * w, e[1] * h, e[2] * w, e[3] * h), fill=255)
    mask = mask.filter(ImageFilter.GaussianBlur(max(2, int(0.012 * w))))

    # 调色：AI 每次出的肤色有零点几个色阶的偏差，直接贴会看到一块稍亮的椭圆。
    # 用两只眼之间的纯皮肤当样本，把变体整体拉回原头的色。
    a = np.array(aligned).astype(np.float32)
    b = np.array(base).astype(np.float32)
    mm = np.array(mask).astype(np.float32) / 255.0
    inner = (mm < 0.02)
    sk_a = (a[:, :, 0] > 200) & (a[:, :, 1] > 170) & (a[:, :, 2] > 150) & (a[:, :, 3] > 200)
    sk_b = (b[:, :, 0] > 200) & (b[:, :, 1] > 170) & (b[:, :, 2] > 150) & (b[:, :, 3] > 200)
    ring = inner & sk_a & sk_b
    if ring.sum() > 200:
        delta = (b[ring][:, :3].mean(axis=0) - a[ring][:, :3].mean(axis=0))
        a[:, :, :3] = np.clip(a[:, :, :3] + delta * 0.85, 0, 255)
    out_img = Image.fromarray(a.astype(np.uint8))
    alpha = Image.fromarray(
        (np.array(out_img.getchannel("A")).astype(np.float32) *
         (np.array(mask).astype(np.float32) / 255)).astype(np.uint8))
    out_img.putalpha(alpha)
    xs = [e[0] for e in ELLIPSES[kind]] + [e[2] for e in ELLIPSES[kind]]
    ys = [e[1] for e in ELLIPSES[kind]] + [e[3] for e in ELLIPSES[kind]]
    box = [int(min(xs) * w), int(min(ys) * h), int(max(xs) * w), int(max(ys) * h)]
    out_img = out_img.crop(tuple(box))
    if kind == "eyes":
        out_img = restore_brows(out_img, base, box)
    out = os.path.join(ASSET, "parts", name + ".png")
    out_img.save(out, optimize=True)
    return {"img": "parts/%s.png" % name, "box": box, "size": list(out_img.size)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--var", action="append", default=[],
                    help="name=path，例：eyes_closed=/tmp/c.png")
    ap.add_argument("--rig", default=os.path.join(ASSET, "douya.rig.json"))
    args = ap.parse_args()

    base = Image.open(HEAD).convert("RGBA")
    bmask = hair_mask(base)
    rig = json.load(open(args.rig))
    face = rig.get("face", {})
    eyes, mouth = face.get("eyes", {}), face.get("mouth", {})

    for item in args.var:
        name, path = item.split("=", 1)
        v = load_rgba(path)
        aligned, iou = align(v, base, bmask)
        kind = "eyes" if name.startswith("eyes") else "mouth"
        info = patch(aligned, base, name, kind)
        info["iou"] = round(iou, 3)
        print("%-12s iou=%.3f box=%s" % (name, iou, info["size"]))
        (eyes if kind == "eyes" else mouth)[name.split("_", 1)[1]] = info

    rig["face"] = {"eyes": eyes, "mouth": mouth, "default": {"eyes": "open", "mouth": "closed"}}
    json.dump(rig, open(args.rig, "w"), ensure_ascii=False, indent=1)
    print("rig.face ->", {k: list(v) for k, v in rig["face"].items() if k != "default"})


if __name__ == "__main__":
    main()
