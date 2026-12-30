#!/usr/bin/env python3
"""离屏渲染一块插件磁贴：装到电视之前先看一眼长什么样。

用的是宿主同一个渲染器（app/server/fnos_tv_tile.py 的 paint_blocks）和同一套几何，
所以出的图跟真机基本一致；改排版时靠它迭代，不用反复装插件、重启桌面。

    QT_QPA_PLATFORM=offscreen /usr/bin/python3 preview_tile.py <plugin.py> \
        --size 1x2 --out /tmp/tile.png

    # 也可以直接渲染一份 payload JSON（写死数据试排版）
    ... preview_tile.py payload.json --size 2x2 --canvas 10x10 --out /tmp/t.png

参数：
    --size    卡片占几格，如 1x2（默认取插件 PLUGIN 里的 tile.size）
    --canvas  临时覆盖画布，如 5x15（默认取插件返回的 canvas）
    --screen  屏幕逻辑尺寸，默认 2560x1440（4K 屏在 Xft.dpi=144 下 Qt 的逻辑尺寸）；
              1080 屏用 1280x720。单元格/间距/圆角按启动器 home_metrics() 同一套公式算
    --cell    手动覆盖单元格像素（如 687x458 按 4K 物理像素看），默认按 --screen 算
    --gap     手动覆盖单元格间距，默认按 --screen 算
    --scale   输出缩放倍数，默认 1，2 相当于 200% 放大看细节
    --src     仓库根目录，默认从脚本位置自动推导（也可用 FNOS_TV_SRC）
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
import types


# 与 app/server/fnos-tv-launcher.py::home_metrics() 同一套比例（首页 5 列 × 4 排）
HOME_COLS, HOME_ROWS = 5, 4
HOME_GRID_MX, HOME_GRID_MY, HOME_CELL_GAP = 0.018, 0.030, 0.018
HOME_UNIT_K = 0.78


def home_metrics(w, h):
    w = float(max(320, int(round(w))))
    h = float(max(240, int(round(h))))
    mx, my = w * HOME_GRID_MX, h * HOME_GRID_MY
    usable_w = max(1.0, w - 2 * mx)
    usable_h = max(1.0, h - 2 * my)
    gap = usable_w * HOME_CELL_GAP
    cell_w = max(1.0, (usable_w - (HOME_COLS - 1) * gap) / HOME_COLS)
    cell_h = max(1.0, (usable_h - (HOME_ROWS - 1) * gap) / HOME_ROWS)
    side = min(cell_w, cell_h)
    return {"cell_w": cell_w, "cell_h": cell_h, "gap": gap,
            "radius": cell_w / 9.0, "unit": side * HOME_UNIT_K,
            "w": w, "h": h}


def _parse_pair(text, default):
    if not text:
        return default
    part = str(text).lower().replace("*", "x").replace(",", "x").split("x")
    if len(part) != 2:
        raise SystemExit("尺寸写成 1x2 这种形式：%r" % text)
    return float(part[0]), float(part[1])


def _load_src(src):
    server = os.path.join(src, "app", "server")
    if not os.path.isdir(server):
        raise SystemExit("找不到仓库（%s）：用 --src 指到 fnos-tv-desktop 根目录" % src)
    sys.path.insert(0, server)
    spec = importlib.util.spec_from_file_location(
        "fnos_tv_plugin", os.path.join(server, "fnos_tv_plugin.py"))
    plugin_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(plugin_mod)
    spec2 = importlib.util.spec_from_file_location(
        "fnos_tv_tile", os.path.join(server, "fnos_tv_tile.py"))
    tile_mod = importlib.util.module_from_spec(spec2)
    spec2.loader.exec_module(tile_mod)
    return plugin_mod, tile_mod


class _Ctx(object):
    """够插件 tile() 用的最小上下文，和宿主注入的字段同名。"""

    def __init__(self, unit, data_dir, config=None, screen=None):
        self.unit = unit
        self.data_dir = data_dir
        self.config = config or {}
        self.screen = screen or {"unit": unit, "width": 2560, "height": 1440}
        self.tile = {}
        self.theme = {}
        self.locale = "zh-CN"
        self.host = "preview"

    def get(self, key, default=None):
        return (self.config or {}).get(key, default)

    def path(self, *parts):
        return os.path.join(self.data_dir, *parts)


def _run_plugin(path, unit, screen=None, size=None, canvas=None):
    """执行插件文件，拿到它 @p.tile 注册的那个函数（stub 掉 p.run()，否则会卡住）。"""
    stub = types.ModuleType("fntv_plugin")
    grabbed = {}
    instances = []

    class _Plugin(object):
        def __init__(self, *a, **k):
            # 真 SDK 在构造时就建好 ctx；这里先给个空壳，等算出 unit 再换真的
            self.ctx = _Ctx(0.0, "/tmp", screen=screen)
            instances.append(self)

        def tile(self, fn):
            grabbed["tile"] = fn
            return fn

        def on(self, action):
            def deco(fn):
                return fn
            return deco

        def every(self, seconds, fn):
            return fn

        def push(self, payload):
            return None

        def toast(self, *a, **k):
            return None

        def speak(self, *a, **k):
            return None

        def open(self, *a, **k):
            return None

        def log(self, *a, **k):
            return None

        def pet_def(self, *a, **k):
            return None

        def pet_state(self, *a, **k):
            return None

        def run(self):
            return None

    stub.Plugin = _Plugin
    saved = sys.modules.get("fntv_plugin")
    sys.modules["fntv_plugin"] = stub
    try:
        spec = importlib.util.spec_from_file_location("preview_plugin", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        if saved is None:
            sys.modules.pop("fntv_plugin", None)
        else:
            sys.modules["fntv_plugin"] = saved
    fn = grabbed.get("tile")
    if fn is None:
        raise SystemExit("%s 里没有 @p.tile 装饰的渲染函数" % path)
    manifest = getattr(mod, "PLUGIN", {}) or {}
    data_dir = "/tmp/preview-data-%s" % (manifest.get("id") or "plugin")
    os.makedirs(data_dir, exist_ok=True)
    ctx = _Ctx(unit, data_dir, {}, screen=screen)
    ctx.tile = {"size": list(size or [1, 1]), "canvas": list(canvas or [10, 10])}
    for inst in instances:              # 插件的 tile() 里常用 p.ctx.get() 取配置
        inst.ctx = ctx
    payload = fn(ctx)
    if not isinstance(payload, dict):
        raise SystemExit("tile() 没返回 dict，拿到的是 %r" % type(payload).__name__)
    return manifest, payload


def main():
    ap = argparse.ArgumentParser(description="离屏渲染插件磁贴")
    ap.add_argument("target", help="插件 .py，或一份 payload .json")
    ap.add_argument("--size", help="卡片占几格，如 1x2（默认取清单里的 tile.size）")
    ap.add_argument("--canvas", help="覆盖画布，如 5x15")
    ap.add_argument("--screen", default="2560x1440",
                    help="屏幕逻辑尺寸，默认 2560x1440（4K 屏 dpr=1.5）；1080 屏 1280x720")
    ap.add_argument("--cell", help="手动覆盖单元格像素，默认按 --screen 的 home_metrics 算")
    ap.add_argument("--gap", type=float, default=None,
                    help="手动覆盖单元格间距，默认按 --screen 的 home_metrics 算")
    ap.add_argument("--scale", type=float, default=1.0)
    default_src = os.environ.get("FNOS_TV_SRC") or os.path.abspath(
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
    ap.add_argument("--src", default=default_src)
    ap.add_argument("--out", default="/tmp/tile_preview.png")
    args = ap.parse_args()

    sw, sh = _parse_pair(args.screen, (2560.0, 1440.0))
    gm = home_metrics(sw, sh)
    cell_w, cell_h = _parse_pair(args.cell, (gm["cell_w"], gm["cell_h"]))
    gap = gm["gap"] if args.gap is None else float(args.gap)
    is_json = str(args.target).lower().endswith(".json")

    P, T = _load_src(args.src)
    manifest = {}
    if not is_json:
        # 先静态读清单拿 size（不执行代码），算出几何再跑一次 tile()——
        # 字号是相对 unit 的，unit 不对，预览里的字号就不对。
        with open(args.target, encoding="utf-8") as fh:
            manifest, errs = P.manifest_from_source(fh.read())
        if errs:
            raise SystemExit("清单不合格：%s" % "；".join(errs))

    size = args.size or "x".join(
        str(int(v)) for v in ((manifest.get("tile") or {}).get("size") or [1, 1]))
    cols, rows = (int(round(v)) for v in _parse_pair(size, (1.0, 1.0)))
    w = cols * cell_w + (cols - 1) * gap
    h = rows * cell_h + (rows - 1) * gap
    side = min(w, h)
    unit = side * HOME_UNIT_K
    radius = cell_w / 9.0                     # 真机 radius = cell_w/9（不是 unit/9）
    pad = max(2.0, unit * 0.10)               # 同 fnos_tv_tile.card_rect_pad
    screen = {"unit": unit, "width": int(round(sw)), "height": int(round(sh))}

    if is_json:
        with open(args.target, encoding="utf-8") as fh:
            payload = json.load(fh)
    else:
        manifest, payload = _run_plugin(
            args.target, unit, screen=screen, size=[cols, rows],
            canvas=_parse_pair(args.canvas, (10.0, 10.0)) if args.canvas else None)

    canvas = payload.get("canvas")
    if args.canvas:
        canvas = [int(round(v)) for v in _parse_pair(args.canvas, (10.0, 10.0))]
        payload = dict(payload, canvas=canvas)
    layout = ((manifest.get("tile") or {}).get("layout")) or "custom"
    cw, ch, blocks = P.tile_blocks(payload, layout) if layout != "custom" \
        else P.payload_blocks(payload)

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    from PyQt6.QtGui import QImage, QPainter, QColor
    from PyQt6.QtCore import QRectF, Qt

    app = QApplication([])                                        # noqa: F841
    scale = max(0.2, float(args.scale))
    img = QImage(int(w * scale), int(h * scale), QImage.Format.Format_ARGB32)
    img.fill(QColor("#2e4450"))                                   # 近似壁纸色
    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
    card = QRectF(0, 0, img.width(), img.height())
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(255, 255, 255, 26))                    # 卡片底
    painter.drawRoundedRect(card, radius * scale, radius * scale)
    inner = card.adjusted(pad * scale, pad * scale, -pad * scale, -pad * scale)
    T.paint_blocks(painter, inner, blocks, (cw, ch), unit * scale,
                   base_dir="", radius=radius * scale)
    painter.end()
    img.save(args.out)

    print("屏幕 %.0f×%.0f（逻辑）  单元格 %.1f×%.1f  间距 %.1f  圆角 %.1f"
          % (sw, sh, cell_w, cell_h, gap, radius))
    print("卡片 %.1f×%.1f（%d×%d 格）  unit=%.0f  画布 %d×%d  块 %d 个"
          % (w, h, cols, rows, unit, cw, ch, len(blocks)))
    for b in blocks:
        print("  %-6s pos=%-16s %s" % (b["type"], b["pos"],
                                       {k: v for k, v in b.items()
                                        if k not in ("type", "pos")}))
    print("→", args.out)


if __name__ == "__main__":
    main()
