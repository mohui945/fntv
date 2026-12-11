#!/usr/bin/env python3
"""首页 5×4 网格的落位算法（桌面与面板共用一份）。

为什么要单独一个模块：启动器（Qt）和面板（HTTP，root 进程，不装 PyQt）都要
算「谁占哪几格」，两边各写一遍必然漂移——面板拖动预览显示的位置和电视上画的
位置对不上，用户会以为拖拽没生效。这里只有纯数据、不 import 任何 GUI。

规矩（用户 2026-12-10 定的）：
  * 首页等分成 20 格：横 4 排、竖 5 列；
  * 普通应用恒 1×1；插件按自己清单里的 size 声明；
  * 用户拖好的位置（pos）优先，但照样不许出界、不许压别人；
  * 没钉位置的按顺序找第一块完整空矩形，放不下先减行再减列，1×1 都不行
    就这轮不上首页。
"""
from __future__ import annotations

HOME_COLS = 5
HOME_ROWS = 4
MAX_HOME_TILES = HOME_COLS * HOME_ROWS


def _int(v, default=0):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def tile_size_cells(app, cols=HOME_COLS, rows=HOME_ROWS):
    """一条记录占几格：普通应用恒 1×1，插件按清单里的 size（缺省回落 span）。"""
    if str((app or {}).get("type")) != "plugin":
        return 1, 1
    size = (app or {}).get("size")
    if isinstance(size, (list, tuple)) and len(size) == 2:
        w, h = _int(size[0], 1), _int(size[1], 1)
    else:
        w, h = _int((app or {}).get("span") or 1, 1), 1
    return max(1, min(cols, w)), max(1, min(rows, h))


def pos_of(app):
    """用户钉的左上角；没有/不合法返回 None。"""
    pos = (app or {}).get("pos")
    if isinstance(pos, (list, tuple)) and len(pos) == 2:
        return _int(pos[0], -1), _int(pos[1], -1)
    return None


def area_free(occ, x, y, w, h, cols=HOME_COLS, rows=HOME_ROWS):
    if x < 0 or y < 0 or x + w > cols or y + h > rows:
        return False
    for yy in range(y, y + h):
        row = occ[yy]
        for xx in range(x, x + w):
            if row[xx]:
                return False
    return True


def fill(occ, x, y, w, h, value=True):
    for yy in range(y, y + h):
        for xx in range(x, x + w):
            occ[yy][xx] = value


def free_rect(occ, w, h, cols=HOME_COLS, rows=HOME_ROWS):
    """行优先找第一块完整的 w×h 空矩形；返回左上角 (x, y)，没有就 None。"""
    if w > cols or h > rows:
        return None
    for y in range(rows - h + 1):
        for x in range(cols - w + 1):
            if area_free(occ, x, y, w, h, cols, rows):
                return x, y
    return None


def shrink_then_find(occ, w, h, cols=HOME_COLS, rows=HOME_ROWS):
    """原尺寸放不下时的降级：先减行再减列。返回 (x, y, w, h) 或 None。"""
    spot = free_rect(occ, w, h, cols, rows)
    if spot is not None:
        return spot[0], spot[1], w, h
    for cw in range(w, 0, -1):
        for ch in range(h, 0, -1):
            if (cw, ch) == (w, h):
                continue
            spot = free_rect(occ, cw, ch, cols, rows)
            if spot is not None:
                return spot[0], spot[1], cw, ch
    return None


def _index_catalog(catalog):
    """名字 → (下标, 记录)。同名只认第一条（清单里本来就不该重名）。"""
    out = {}
    for i, a in enumerate(catalog or []):
        if not isinstance(a, dict):
            continue
        name = a.get("name")
        if isinstance(name, str) and name and name not in out:
            out[name] = (i, a)
    return out


def plan_home_grid(names, catalog, cols=HOME_COLS, rows=HOME_ROWS):
    """首页落位：返回 (placements, holes)。

    placements: [{"idx", "app", "x", "y", "w", "h", "pinned"}]，按 names 顺序；
    holes: 没被占的格子 [(x, y)]，桌面画成极淡虚线占位。

    两遍：先落实用户拖好的 pos（合法且空着才算数），再按顺序自动补剩下的。
    """
    occ = [[False] * cols for _ in range(rows)]
    by_name = _index_catalog(catalog)
    order = []
    for name in names or []:
        if isinstance(name, str) and name and name not in order:
            order.append(name)

    pinned, used = {}, set()
    for name in order:
        idx, app = by_name.get(name, (-1, None))
        if app is None:
            continue
        pos = pos_of(app)
        if pos is None:
            continue
        w, h = tile_size_cells(app, cols, rows)
        x, y = pos
        if not area_free(occ, x, y, w, h, cols, rows):
            continue                       # 出界或被占：当没钉，退回自动排
        fill(occ, x, y, w, h)
        pinned[name] = (x, y, w, h)
        used.add(name)

    placed = []
    for name in order:
        idx, app = by_name.get(name, (-1, None))
        if app is None:
            continue
        if name in used:
            x, y, w, h = pinned[name]
            placed.append({"idx": idx, "app": app, "x": x, "y": y,
                           "w": w, "h": h, "pinned": True})
            continue
        w, h = tile_size_cells(app, cols, rows)
        got = shrink_then_find(occ, w, h, cols, rows)
        if got is None:
            continue                       # 20 格满了，这轮不上首页
        x, y, w, h = got
        fill(occ, x, y, w, h)
        placed.append({"idx": idx, "app": app, "x": x, "y": y,
                       "w": w, "h": h, "pinned": False})

    holes = [(x, y) for y in range(rows) for x in range(cols) if not occ[y][x]]
    return placed, holes


def can_place(placements, key_of, key, w, h, x, y,
              cols=HOME_COLS, rows=HOME_ROWS):
    """把 key 这条挪到 (x,y) 合不合法：界内、不压别人。"""
    if x < 0 or y < 0 or x + w > cols or y + h > rows:
        return False, "超出 5×4 网格"
    for p in placements:
        if key_of(p) == key:
            continue
        if x < p["x"] + p["w"] and p["x"] < x + w and \
                y < p["y"] + p["h"] and p["y"] < y + h:
            return False, "和「%s」重叠" % ((p.get("app") or {}).get("name") or "")
    return True, ""
