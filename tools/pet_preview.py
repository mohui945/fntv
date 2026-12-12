#!/usr/bin/env python3
"""按 rig 拼装「豆芽」：验证部件、pivot、层序对不对，也当预览图用。

这份拼装器和以后 QOpenGLWidget 里的渲染器算的是同一套东西——
    q = joint + R(angle_now - angle_rest) · (p - pivot)
所以只要这里拼得对，GL 那边只是把同一串变换交给 GPU。

用法:
    /usr/bin/python3 tools/pet_preview.py                       # 出拼图和单帧
    /usr/bin/python3 tools/pet_preview.py --asset plugins/assets/pet_douya --out /tmp/douya_prev
"""
from __future__ import annotations

import argparse
import json
import math
import os

from PIL import Image

FRAME = 768          # 拼装坐标系（与贴图同尺寸）
OUT = 384            # 预览单格像素


def load(asset_dir):
    rig = json.load(open(os.path.join(asset_dir, "douya.rig.json"), encoding="utf-8"))
    parts = {}
    for p in rig["parts"]:
        img = Image.open(os.path.join(asset_dir, p["file"])).convert("RGBA")
        parts[p["id"]] = img
    rest = {}
    for bid, b in rig["bones"].items():
        rest[bid] = (tuple(b["from"]), tuple(b["to"]))
    return rig, parts, rest


def _rest_joints(rig):
    b = rig["bones"]
    return {
        "hip": tuple(b["torso"]["from"]), "neck": tuple(b["torso"]["to"]),
        "head": tuple(b["head"]["to"]),
        "sh_f": tuple(b["upperarm_f"]["from"]), "el_f": tuple(b["upperarm_f"]["to"]),
        "ha_f": tuple(b["lowerarm_f"]["to"]),
        "sh_n": tuple(b["upperarm_n"]["from"]), "el_n": tuple(b["upperarm_n"]["to"]),
        "ha_n": tuple(b["lowerarm_n"]["to"]),
        "hip_f": tuple(b["thigh_f"]["from"]), "kn_f": tuple(b["thigh_f"]["to"]),
        "ft_f": tuple(b["shin_f"]["to"]),
        "hip_n": tuple(b["thigh_n"]["from"]), "kn_n": tuple(b["thigh_n"]["to"]),
        "ft_n": tuple(b["shin_n"]["to"]),
    }


def _bones_of(j):
    """关节位置 → 每根骨骼的两个端点。"""
    return {
        "torso": (j["hip"], j["neck"]),
        "head": (j["neck"], j["head"]),
        "upperarm_f": (j["sh_f"], j["el_f"]),
        "lowerarm_f": (j["el_f"], j["ha_f"]),
        "upperarm_n": (j["sh_n"], j["el_n"]),
        "lowerarm_n": (j["el_n"], j["ha_n"]),
        "thigh_f": (j["hip_f"], j["kn_f"]),
        "shin_f": (j["kn_f"], j["ft_f"]),
        "thigh_n": (j["hip_n"], j["kn_n"]),
        "shin_n": (j["kn_n"], j["ft_n"]),
    }


def _ang(p0, p1):
    return math.atan2(p1[1] - p0[1], p1[0] - p0[0])


def _mv(p, dx, dy):
    return (p[0] + dx, p[1] + dy)


def pose(name, phase, rest):
    """返回 (关节表, 眼睛变体, 嘴变体)。phase 0..1 是一个循环的相位。"""
    sw = math.sin(phase * 2 * math.pi)
    j = {k: tuple(v) for k, v in rest.items()}
    eyes, mouth = "calm", "closed"

    if name == "idle":
        bob = sw * 0.0035
        for k in ("neck", "head", "sh_f", "sh_n"):
            j[k] = _mv(j[k], 0, bob)
        eyes = "closed" if phase > 0.55 else "calm"

    elif name == "walk":
        f = sw
        for k in ("hip", "hip_f", "hip_n"):
            j[k] = _mv(j[k], 0, -0.004 * abs(f))
        j["kn_n"] = _mv(j["kn_n"], 0.020 * f, -0.012 * max(0.0, f))
        j["ft_n"] = _mv(j["ft_n"], 0.058 * f, -0.030 * max(0.0, f))
        j["kn_f"] = _mv(j["kn_f"], -0.018 * f, -0.012 * max(0.0, -f))
        j["ft_f"] = _mv(j["ft_f"], -0.054 * f, -0.030 * max(0.0, -f))
        j["ha_n"] = _mv(j["ha_n"], -0.026 * f, 0.010 * f)
        j["ha_f"] = _mv(j["ha_f"], 0.024 * f, -0.008 * f)

    elif name in ("sit", "talk", "sleep"):
        # 整体矮一截：髋落在 0.716（睡再低一点），脚收到身前
        dy = 0.076 if name != "sleep" else 0.110
        for k in ("hip", "hip_f", "hip_n", "neck", "head", "sh_f", "sh_n",
                  "el_f", "el_n", "ha_f", "ha_n"):
            j[k] = _mv(j[k], 0, dy)
        j["kn_n"] = (0.600, 0.812)
        j["ft_n"] = (0.470, 0.892)
        j["kn_f"] = (0.500, 0.816)
        j["ft_f"] = (0.452, 0.892)
        j["ha_n"] = (0.606, 0.694 + (dy - 0.076))
        j["ha_f"] = (0.454, 0.696 + (dy - 0.076))
        if name == "talk":
            mouth = "mid" if phase < 0.5 else "open"
        elif name == "sleep":
            eyes = "sleep"
            j["head"] = _mv(j["head"], -0.026, 0.150)
            j["neck"] = _mv(j["neck"], 0, 0.010)
            j["ha_n"] = (0.586, 0.742 + 0.03)
            j["ha_f"] = (0.468, 0.744 + 0.03)
        else:
            eyes = "closed" if phase > 0.55 else "calm"

    elif name == "happy":
        j["el_n"] = (0.668, 0.516)
        j["ha_n"] = (0.686, 0.396)
        eyes = "happy"
        mouth = "open"

    elif name == "think":
        j["el_n"] = (0.620, 0.548)
        j["ha_n"] = (0.590, 0.392)
        eyes = "closed" if phase > 0.55 else "calm"

    elif name == "greet":
        j["el_n"] = (0.678, 0.508)
        j["ha_n"] = (0.706 + 0.016 * sw, 0.386 - 0.010 * sw)
        eyes = "happy"

    return j, eyes, mouth


def compose(rig, parts, rest, joints, eyes="calm", mouth="closed"):
    bones_now = _bones_of(joints)
    face = rig["face"]
    use = {
        "eyes": face["eyes"][eyes],
        "mouth": face["mouth"][mouth],
    }
    out = Image.new("RGBA", (FRAME, FRAME), (0, 0, 0, 0))
    for p in sorted(rig["parts"], key=lambda m: m["z"]):
        pid = p["id"]
        if pid.startswith("eyes_") and pid != use["eyes"]:
            continue
        if pid.startswith("mouth_") and pid != use["mouth"]:
            continue
        img = parts[pid]
        w, h = img.size
        px, py = p["pivot"][0] * w, p["pivot"][1] * h
        bone = p["bone"]
        if bone:
            cur = bones_now[bone]
            delta = _ang(*cur) - _ang(*rest[bone])
            jx, jy = cur[0][0] * FRAME, cur[0][1] * FRAME
        else:
            delta = 0.0
            ax, ay = rig["shadow"]["anchor"]
            jx, jy = ax * FRAME, ay * FRAME
        c, s = math.cos(delta), math.sin(delta)
        # 正变换 q = R(p - pivot) + joint，PIL 的 AFFINE 要的是逆变换
        a, b = c, s
        c0 = px - c * jx - s * jy
        d, e = -s, c
        f0 = py + s * jx - c * jy
        layer = img.transform((FRAME, FRAME), Image.AFFINE, (a, b, c0, d, e, f0),
                              resample=Image.BICUBIC)
        out = Image.alpha_composite(out, layer)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--asset", default="plugins/assets/pet_douya")
    ap.add_argument("--out", default="/tmp/douya_prev")
    args = ap.parse_args()

    rig, parts, rest = load(args.asset)
    rest_j = _rest_joints(rig)
    os.makedirs(args.out, exist_ok=True)

    shots = [
        ("idle", 0.0), ("idle", 0.6),
        ("walk", 0.0), ("walk", 0.25), ("walk", 0.5), ("walk", 0.75),
        ("sit", 0.0), ("sleep", 0.0),
        ("talk", 0.2), ("talk", 0.8),
        ("happy", 0.0), ("think", 0.0), ("greet", 0.0), ("greet", 0.5),
    ]
    tiles = []
    for name, ph in shots:
        j, eyes, mouth = pose(name, ph, rest_j)
        im = compose(rig, parts, rest, j, eyes, mouth)
        im.save(os.path.join(args.out, "%s_%02d.png" % (name, int(ph * 100))))
        tiles.append(im.resize((OUT, OUT), Image.LANCZOS))

    cols, rows = 7, 2
    sheet = Image.new("RGB", (cols * OUT, rows * OUT), (24, 26, 30))
    for i, t in enumerate(tiles):
        sheet.paste(t, ((i % cols) * OUT, (i // cols) * OUT), t)
    path = os.path.join(args.out, "sheet.png")
    sheet.save(path)
    print("preview ->", path, "（%d 格）" % len(tiles))


if __name__ == "__main__":
    main()
