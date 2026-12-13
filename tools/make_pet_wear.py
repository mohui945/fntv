#!/usr/bin/env python3
"""把 AI 出的挂件单品图整理成骨骼宠物能直接贴的部件。

为什么要这一步：生成图是 1536 见方、四周留一大圈透明；直接按原图摆，offset
只能靠试。这里统一按"不透明像素的外框"裁紧，再等比缩到指定宽度，于是
rig.json 里的 offset 就是"贴着谁画"的实际尺寸。

用法：
  /usr/bin/python3 tools/make_pet_wear.py --src /tmp/raw_scarf.png \
      --out plugins/assets/pet_douya/parts/scarf.png --width 320
"""
from __future__ import annotations

import argparse

from PIL import Image


def ink_box(im: Image.Image, thresh: int = 32):
    """不透明像素的外框。阈值取 32：AI 图边缘常有一圈 alpha≈8 的脏点。"""
    a = im.split()[3].point(lambda v: 255 if v > thresh else 0)
    return a.getbbox()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--width", type=int, required=True)
    ap.add_argument("--thresh", type=int, default=32)
    a = ap.parse_args()

    im = Image.open(a.src).convert("RGBA")
    bb = ink_box(im, a.thresh)
    if not bb:
        raise SystemExit("这张图没有不透明像素")
    im = im.crop(bb)
    w, h = im.size
    nh = max(1, int(round(a.width * h / w)))
    im = im.resize((a.width, nh), Image.LANCZOS)
    im.save(a.out)
    print("%s  %dx%d（原框 %dx%d）" % (a.out, a.width, nh, bb[2] - bb[0], bb[3] - bb[1]))


if __name__ == "__main__":
    main()
