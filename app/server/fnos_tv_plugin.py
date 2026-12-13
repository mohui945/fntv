#!/usr/bin/env python3
"""电视桌面插件（plugin）清单 schema 与注册表。

和语音能力注册（fnos_tv_voice_registry.py）同一条思路：桌面不认识任何具体插件，
只认一份声明。插件装上来写进注册表，启动器按声明渲染磁贴、打开页面，代码里不出现
任何插件名。

    plugin.json  ──normalize──▶  manifest（内存里唯一可信的形状）
    plugins.json ──load──────▶  registry{id: entry}

几条硬规矩（都是真机上踩过的）：
  * 零依赖、只用标准库；任何输入都不许抛异常——清单是用户能手改的，写坏一个字
    不能把桌面带崩。
  * 尺寸一律给「格子」不给像素：4K 与 1080 上同一份版面等比放大（音乐 TV 那次
    横竖两套算法的教训）。
  * 权限缺省为空：装了不给能力，要什么逐条声明、安装时逐条确认。
"""
from __future__ import annotations

import ast
import json
import os
import re
import shutil
import tempfile
import time

PLUGIN_API = 1
PLUGIN_API_MAX = 1          # 桌面能跑的契约上限

# 插件是**用户数据**，放 /var/lib（不是 /usr/local/share）：应用中心「卸载再装」
# 会 rm -rf /usr/local/share/fnos-tv（见 cmd/uninstall_callback），升级一次插件
# 就全没了 —— 2.6.0 第一次装机实测踩到。彻底卸载才清这里。
PLUGIN_DATA = os.environ.get("FNOS_TV_PLUGIN_DATA") or "/var/lib/fnos-tv"
PLUGINS_ROOT = os.environ.get("FNOS_TV_PLUGINS") or os.path.join(
    PLUGIN_DATA, "plugins")
REGISTRY = os.environ.get("FNOS_TV_PLUGIN_REGISTRY") or os.path.join(
    PLUGIN_DATA, "plugins.json")
# 2.6.0 之前的旧位置：装一次就搬过去，别让已经装好的插件消失。
LEGACY_ROOT = "/usr/local/share/fnos-tv/plugins"
LEGACY_REGISTRY = "/usr/local/share/fnos-tv/plugins.json"

MAX_SPAN = 2              # 旧字段，兼容 2.6.x 的 span=2（等价于 size [2,1]）
MAX_TILE_W = 5            # 首页 5 列
MAX_TILE_H = 4            # 首页 4 行
MAX_CANVAS = 24
MAX_BLOCKS = 16
MAX_LIST_ROWS = 4
MAX_SPARK = 32
MAX_PACK_BYTES = 20 * 1024 * 1024
MAX_SOURCE_BYTES = 512 * 1024      # 单文件插件：正文上限（含注释）

LAYOUTS = ("custom", "hero", "gauge", "list", "media", "spark")
# 插件两种形态：tile = 首页一格磁贴；pet = 首页上的宠物挂件（不占格、满屏溜达）。
# 宠物没有磁贴，所以 tile 可以缺；但有 pet 段，宿主按它决定尺寸/速度。
KINDS = ("tile", "pet")
# 宠物的「AI 回答说在哪儿」：气泡 / 底部字幕，二选一（桌面强制互斥）
PET_SAY_MODES = ("bubble", "subtitle")
# 宠物声明尺寸的上限，单位是 2160p 基准像素（桌面按屏高再缩）。
# 原来是 480，豆芽在 4K 电视上偏小、用户要求放到 720（= 屏高的三分之一），
# 而 480 这条线会把 720 的清单直接判成不合格、插件装不进注册表——面板上
# 就只剩一句「清单不合格」，看着像豆芽根本不存在。上限的意义是防失控，
# 不是替作者定审美，所以抬到 720。
MAX_PET_SIDE = 720
MAX_PET_FPS = 24          # 帧版宠物：帧率越高体积越大，24 已经够顺
MAX_PET_FPS_RIG = 60      # 骨骼版：贴图只有几张，帧率只影响 CPU，60 是目标
PET_ENGINES = ("frames", "rig")
MAX_PET_SPEED = 900
BLOCKS = ("text", "value", "image", "bar", "ring", "spark", "list", "panel",
          "icon")
# 内置矢量图标（2026-12-10 加）。为什么不给磁贴发 SVG/emoji：
# 磁贴是 Qt 画的，emoji 要系统装彩色字体（这台机器上为了文件管理器早就
# 不依赖 emoji 了）；发 SVG 又得让插件带文件（单文件插件只有一个 .py）。
# 所以图标做成宿主的固定一套，插件只说名字。
ICONS = ("sun", "moon", "partly", "cloudy", "overcast", "fog", "drizzle",
         "rain", "heavy-rain", "snow", "thunder", "wind")
STYLES = ("title", "hero", "body", "caption", "dim", "accent", "warn")
ALIGNS = ("left", "center", "right")
ACTIONS = ("page", "cmd", "event")
PERM_PREFIXES = ("net.", "exec:", "read:", "notify.")

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,31}$")
# 对外名字：面板/CLI 都用它校验插件 id（别各自手搓正则）
PLUGIN_ID_RE = _ID_RE
_VER_RE = re.compile(r"^\d+\.\d+\.\d+([-.+][0-9A-Za-z.]+)?$")
_PORT_MIN, _PORT_MAX = 1024, 65535


def _s(v):
    return v.strip() if isinstance(v, str) else ""


def _int(v, default=0):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _num(v, default=0.0):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    if f != f or f in (float("inf"), float("-inf")):
        return default
    return f


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def _safe_rel(path, base=""):
    """包内相对路径：不许绝对路径、不许 .. 越界。"""
    p = _s(path).replace("\\", "/")
    if not p or p.startswith("/") or p.startswith("~"):
        return ""
    parts = [x for x in p.split("/") if x not in ("", ".")]
    if any(x == ".." for x in parts):
        return ""
    # 只允许这些后缀，避免把可执行文件当图片塞进来
    if base and not any(p.lower().endswith(ext) for ext in
                        (".png", ".jpg", ".jpeg", ".webp", ".svg", ".gif",
                         ".json", ".ttf", ".otf", ".wav", ".mp3")):
        return ""
    return "/".join(parts)


# ---------------------------------------------------------------- 清单校验

def _normalize_tile(raw):
    if not isinstance(raw, dict):
        return None, ["缺少 tile（磁贴声明）"]
    errs = []
    layout = _s(raw.get("layout")).lower() or "hero"
    if layout not in LAYOUTS:
        errs.append("tile.layout 不支持：%s（可选 %s）" % (layout, "/".join(LAYOUTS)))
        layout = "hero"
    span = _int(raw.get("span"), 1)
    if span not in (1, 2):
        errs.append("tile.span 只能是 1 或 2")
        span = 1
    # 占几格由插件自己定（首页 5 列 × 4 行）。老插件只有 span，按 [span,1] 折算。
    tw, th = span, 1
    size = raw.get("size")
    if isinstance(size, (list, tuple)) and len(size) == 2:
        tw = _clamp(_int(size[0], span), 1, MAX_TILE_W)
        th = _clamp(_int(size[1], 1), 1, MAX_TILE_H)
    elif isinstance(size, str) and "x" in size.lower():
        a, b = size.lower().split("x", 1)
        tw = _clamp(_int(a, span), 1, MAX_TILE_W)
        th = _clamp(_int(b, 1), 1, MAX_TILE_H)
    elif size is not None:
        errs.append("tile.size 要写成 [列, 行]（1–%d × 1–%d）"
                    % (MAX_TILE_W, MAX_TILE_H))
    refresh = _int(raw.get("refresh"), 600)
    if not (30 <= refresh <= 3600):
        refresh = _clamp(refresh or 600, 30, 3600)
    canvas = raw.get("canvas")
    cw, ch = 10, 10
    if isinstance(canvas, (list, tuple)) and len(canvas) == 2:
        cw = _clamp(_int(canvas[0], 10), 2, MAX_CANVAS)
        ch = _clamp(_int(canvas[1], 10), 2, MAX_CANVAS)
    tile = {"layout": layout, "span": span, "size": [tw, th],
            "refresh": refresh, "canvas": [cw, ch]}
    if _s(raw.get("fallback_text")):
        tile["fallback_text"] = _s(raw["fallback_text"])[:24]
    return tile, errs


def _normalize_pet(raw):
    """宠物声明：多大、多快、几帧。缺省值要能用，别逼作者算数。"""
    errs = []
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        return None, ["pet 必须是对象"]
    size = _int(raw.get("size"), 200)
    if not (48 <= size <= MAX_PET_SIDE):
        errs.append("pet.size 必须在 48–%d 之间（2160p 基准像素）" % MAX_PET_SIDE)
        size = _clamp(size or 200, 48, MAX_PET_SIDE)
    # 引擎：frames = 外面喂 base64 整帧（老橘猫），rig = 桌面按骨架实时算。
    # 两种引擎的 fps 上限不一样：帧版每多一帧都是白白多一份体积，
    # 骨骼版多几帧只多一点 CPU，所以能到 60。
    engine = _s(raw.get("engine")).lower() or "frames"
    if engine not in PET_ENGINES:
        errs.append('pet.engine 只能是 "frames" 或 "rig"')
        engine = "frames"
    fps_max = MAX_PET_FPS_RIG if engine == "rig" else MAX_PET_FPS
    fps = _int(raw.get("fps"), 8)
    if not (2 <= fps <= fps_max):
        errs.append("pet.fps 必须在 2–%d 之间（engine=%s）" % (fps_max, engine))
        fps = _clamp(fps or 8, 2, fps_max)
    speed = _int(raw.get("speed"), 240)
    if not (40 <= speed <= MAX_PET_SPEED):
        errs.append("pet.speed 必须在 40–%d 之间（2160p 基准 px/s）" % MAX_PET_SPEED)
        speed = _clamp(speed or 240, 40, MAX_PET_SPEED)
    # AI 回答放在哪儿说：bubble = 宠物头顶的气泡，桌面不再画底部字幕；
    # subtitle = 桌面底部那排逐段字幕，宠物不参与。两处只能挑一处，
    # 由桌面按这一项定死——插件不能两边都要（2026-12-11 用户规格）。
    say = _s(raw.get("say")).lower() or "subtitle"
    if say not in PET_SAY_MODES:
        errs.append('pet.say 只能是 "bubble" 或 "subtitle"')
        say = "subtitle"
    out = {"size": size, "fps": fps, "speed": speed, "say": say}
    if engine == "rig":
        # 贴图目录名：只能是 assets 目录下的一个名字，不许带路径
        assets = _s(raw.get("assets")).strip()[:32]
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", assets or ""):
            errs.append('pet.assets 只能写贴图目录名（字母数字下划线横杠）')
            assets = ""
        out["engine"] = "rig"
        out["assets"] = assets or "pet_douya"
    return out, errs


def _normalize_pages(raw):
    out, errs = [], []
    if raw is None:
        return out, errs
    if not isinstance(raw, list):
        return out, ["pages 必须是数组"]
    for i, item in enumerate(raw[:4]):
        if not isinstance(item, dict):
            errs.append("pages[%d] 不是对象" % i)
            continue
        pid = _s(item.get("id")) or "p%d" % i
        if not re.match(r"^[a-z0-9][a-z0-9_-]{0,23}$", pid):
            errs.append("pages[%d].id 不合法：%s" % (i, pid))
            continue
        kind = _s(item.get("kind")).lower() or "web"
        if kind == "web":
            port = _int(item.get("port"), 0)
            if not (_PORT_MIN <= port <= _PORT_MAX):
                errs.append("pages[%s].port 必须是 %d–%d"
                            % (pid, _PORT_MIN, _PORT_MAX))
                continue
            path = _s(item.get("path")) or "/"
            if not path.startswith("/"):
                path = "/" + path
            out.append({"id": pid, "title": _s(item.get("title"))[:24],
                        "kind": "web", "port": port, "path": path[:120]})
        elif kind == "native":
            cmd = _safe_rel(item.get("cmd"))
            if not cmd:
                errs.append("pages[%s].cmd 必须是包内相对路径" % pid)
                continue
            args = [str(a)[:64] for a in (item.get("args") or [])][:8] \
                if isinstance(item.get("args"), list) else []
            out.append({"id": pid, "title": _s(item.get("title"))[:24],
                        "kind": "native", "cmd": cmd, "args": args})
        else:
            errs.append("pages[%s].kind 只支持 web / native" % pid)
    return out, errs


def _normalize_on_ok(raw):
    if raw is None:
        return None, []
    if not isinstance(raw, dict):
        return None, ["on_ok 必须是对象"]
    typ = _s(raw.get("type")).lower()
    if typ not in ACTIONS:
        return None, ["on_ok.type 只支持 %s" % "/".join(ACTIONS)]
    ent = {"type": typ}
    if typ == "page":
        pid = _s(raw.get("page"))
        if not pid:
            return None, ["on_ok.type=page 时必须给 page"]
        ent["page"] = pid
    elif typ == "cmd":
        cmd = _safe_rel(raw.get("cmd"))
        if not cmd:
            return None, ["on_ok.type=cmd 时 cmd 必须是包内相对路径"]
        ent["cmd"] = cmd
        ent["args"] = [str(a)[:64] for a in (raw.get("args") or [])][:8] \
            if isinstance(raw.get("args"), list) else []
    else:
        ent["name"] = _s(raw.get("name"))[:24] or "ok"
    return ent, []


def _normalize_config(raw):
    out, errs = [], []
    if raw is None:
        return out, errs
    if not isinstance(raw, list):
        return out, ["config 必须是数组"]
    for i, item in enumerate(raw[:12]):
        if not isinstance(item, dict):
            errs.append("config[%d] 不是对象" % i)
            continue
        key = _s(item.get("key"))
        if not re.match(r"^[a-zA-Z0-9_.-]{1,24}$", key):
            errs.append("config[%d].key 不合法" % i)
            continue
        typ = _s(item.get("type")).lower() or "text"
        if typ not in ("text", "number", "select", "bool"):
            typ = "text"
        ent = {"key": key, "label": _s(item.get("label"))[:24] or key,
               "type": typ}
        if typ == "select":
            opts = [str(o)[:24] for o in (item.get("options") or [])][:12] \
                if isinstance(item.get("options"), list) else []
            if not opts:
                errs.append("config[%s] 是 select 但没给 options" % key)
                continue
            ent["options"] = opts
        if "default" in item:
            ent["default"] = item["default"]
        if typ == "number":
            ent["min"] = _num(item.get("min"), 0)
            ent["max"] = _num(item.get("max"), 0)
        out.append(ent)
    return out, errs


def _normalize_perms(raw):
    out, errs = [], []
    if raw is None:
        return out, errs
    if not isinstance(raw, list):
        return out, ["permissions 必须是数组"]
    for x in raw[:12]:
        p = _s(x)
        if not p:
            continue
        if not p.startswith(PERM_PREFIXES):
            errs.append("permissions 里有不认识的能力：%s" % p[:32])
            continue
        if p not in out:
            out.append(p[:96])
    return out, errs


def normalize_manifest(data):
    """把 plugin.json 规整成唯一可信的形状。

    返回 (manifest, errors)。errors 非空时 manifest 只用于展示，不许安装。
    **绝不抛异常。**
    """
    errs = []
    if not isinstance(data, dict):
        return None, ["plugin.json 不是 JSON 对象"]
    api = _int(data.get("api"), 0)
    if api != PLUGIN_API:
        if api > PLUGIN_API_MAX:
            errs.append("插件契约版本 %d 比桌面支持的 %d 新，请升级桌面"
                        % (api, PLUGIN_API_MAX))
        else:
            errs.append("plugin.json 的 api 必须是 %d" % PLUGIN_API)
    pid = _s(data.get("id"))
    if not _ID_RE.match(pid):
        errs.append("id 只能是 2–32 位小写字母/数字/下划线/短横线")
    name = _s(data.get("name"))
    if not name:
        errs.append("缺少 name")
    elif len(name) > 16:
        errs.append("name 最长 16 个字")
    ver = _s(data.get("version"))
    if not _VER_RE.match(ver):
        errs.append("version 必须是 x.y.z")

    kind = _s(data.get("kind")).lower() or "tile"
    if kind not in KINDS:
        errs.append("kind 只支持 %s" % " / ".join(KINDS))
        kind = "tile"
    pet = None
    if kind == "pet":
        # 宠物不占首页格子：不要求 tile，也不许偷偷带一个（免得又变成磁贴）
        tile = None
        if data.get("tile"):
            errs.append("kind=pet 的插件不能声明 tile（宠物不占格子）")
        pet, petr = _normalize_pet(data.get("pet"))
        errs += petr
    else:
        tile, terr = _normalize_tile(data.get("tile"))
        errs += terr
    pages, perr = _normalize_pages(data.get("pages"))
    errs += perr
    on_ok, oerr = _normalize_on_ok(data.get("on_ok"))
    errs += oerr
    config, cerr = _normalize_config(data.get("config"))
    errs += cerr
    perms, merr = _normalize_perms(data.get("permissions"))
    errs += merr

    if on_ok and on_ok.get("type") == "page":
        if on_ok["page"] not in {p["id"] for p in pages}:
            errs.append("on_ok.page=%s 在 pages 里不存在" % on_ok["page"])

    icon = _safe_rel(data.get("icon")) if data.get("icon") else ""

    man = {
        "api": PLUGIN_API,
        "kind": kind,
        "id": pid,
        "name": name,
        "version": ver,
        "author": _s(data.get("author"))[:32],
        "desc": _s(data.get("desc"))[:120],
        # 宠物没有磁贴，但仍然给一份「1×1 的默认磁贴」：宿主/面板里读
        # man["tile"]["size"] 的地方不少，少这个键就是 KeyError。
        "tile": tile or {"layout": "hero", "span": 1, "size": [1, 1],
                         "refresh": 600, "canvas": [10, 10]},
        "pet": pet,
        "pages": pages,
        "on_ok": on_ok,
        "config": config,
        "permissions": perms,
        "icon": icon,
        "voice": data.get("voice") if isinstance(data.get("voice"), dict) else None,
    }
    return man, errs


# ---------------------------------------------------------------- 单文件插件
"""
插件就是一个 .py 文件：顶层一个 PLUGIN = {...} 字典，剩下的就是 SDK 代码。

    PLUGIN = {"id": "weather", "name": "天气", "version": "1.0.0", "tile": {...}}
    from fntv_plugin import Plugin
    p = Plugin(PLUGIN)
    ...

面板只做静态解析（ast.literal_eval），**不执行**上传的代码——面板是 root 跑的，
上传的字节不能顺手 import 一遍。装好后文件落成 <plugins>/<id>/<ver>/main.py，
插件进程照旧 `python3 -u main.py` 启动，跟老 zip 包一个入口。
"""


def manifest_from_source(source):
    """单文件插件的源码 → (manifest, errors)。只静态解析，不执行。"""
    if isinstance(source, bytes):
        try:
            source = source.decode("utf-8")
        except UnicodeDecodeError:
            return None, ["不是 UTF-8 文本（单文件插件必须是 Python 源码）"]
    if not isinstance(source, str) or not source.strip():
        return None, ["文件是空的"]
    if len(source.encode("utf-8", "ignore")) > MAX_SOURCE_BYTES:
        return None, ["源码超过 %dKB" % (MAX_SOURCE_BYTES // 1024)]
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return None, ["不是合法的 Python：第 %s 行 %s" % (exc.lineno, exc.msg)]

    node = None
    for st in tree.body:
        if isinstance(st, ast.Assign):
            for tgt in st.targets:
                if isinstance(tgt, ast.Name) and tgt.id == "PLUGIN":
                    node = st.value
        elif isinstance(st, ast.AnnAssign):
            tgt = st.target
            if isinstance(tgt, ast.Name) and tgt.id == "PLUGIN":
                node = st.value
    if node is None:
        return None, ["顶层没有 PLUGIN = {...}（单文件插件靠它声明自己）"]
    try:
        raw = ast.literal_eval(node)
    except (ValueError, SyntaxError, TypeError):
        return None, ["PLUGIN 只能是字面量：字符串/数字/列表/字典，不能引用变量或调用函数"]
    if not isinstance(raw, dict):
        return None, ["PLUGIN 必须是字典"]
    # 单文件插件不用手写 api：写死当前契约版本，省一行样板
    raw = dict(raw)
    raw.setdefault("api", PLUGIN_API)
    man, errs = normalize_manifest(raw)
    if man and not man.get("name"):
        man["name"] = man.get("id") or ""
    return man, errs


def install_source(source, path=None, enabled=True):
    """把单文件源码装成 <plugins>/<id>/<version>/main.py，并写注册表。

    enabled=False 用于随包自带的内置插件：装进注册表但默认不启，用户在面板里
    点「启用」才上桌面（用户 2026-12-12 的规格）。
    """
    man, errs = manifest_from_source(source)
    if man is None or errs:
        return None, (errs or ["清单不合格"])
    if isinstance(source, str):
        data = source.encode("utf-8")
    else:
        data = bytes(source)
    pid, ver = man["id"], man["version"]
    root = os.path.join(PLUGINS_ROOT, pid)
    dest = os.path.join(root, ver)
    try:
        os.makedirs(root, exist_ok=True)
        os.chmod(root, 0o755)
        staging = dest + ".tmp"
        shutil.rmtree(staging, ignore_errors=True)
        os.makedirs(staging, exist_ok=True)
        with open(os.path.join(staging, "main.py"), "wb") as fh:
            fh.write(data)
        os.chmod(os.path.join(staging, "main.py"), 0o644)
        os.chmod(staging, 0o755)
        if os.path.isdir(dest):
            shutil.rmtree(dest)
        os.replace(staging, dest)
        link = os.path.join(root, "current")
        try:
            if os.path.islink(link) or os.path.exists(link):
                os.unlink(link)
        except OSError:
            pass
        os.symlink(ver, link)
    except OSError as exc:
        return None, ["写文件失败：%r" % (exc,)]
    entry = upsert(man, dest, enabled=enabled, path=path)
    return {"manifest": man, "entry": entry, "dir": dest}, []


def refresh_builtin(source, path=None):
    """随包内置插件升级：包内版本比注册表新就换掉，用户的开关和位置照旧保留。

    以前安装步骤只补"注册表里没有的 id"，于是包里改了默认参数（比如豆芽
    尺寸 360→720）在升级后完全不生效——用户看到的还是老样子。这里补上这条
    路径：只换清单和 main.py，enabled / pos 一律沿用。
    """
    man, errs = manifest_from_source(source)
    if man is None or errs:
        return None
    old = (load_registry(path).get("plugins") or {}).get(man["id"])
    if not old:
        return None
    old_ver = str((old.get("manifest") or {}).get("version") or "")
    if not version_gt(man.get("version"), old_ver):
        return None
    got, _err = install_source(source, path=path, enabled=None)
    return got


def read_layout():
    """返回 {插件 id: [x, y]}——面板拖好的位置（没有就不在里面）。"""
    reg = load_registry()
    out = {}
    for pid, ent in (reg.get("plugins") or {}).items():
        pos = ent.get("pos")
        if isinstance(pos, (list, tuple)) and len(pos) == 2:
            try:
                out[pid] = [int(pos[0]), int(pos[1])]
            except (TypeError, ValueError):
                pass
    return out


def set_pos(pid, pos, path=None):
    """记插件磁贴的左上角格子。pos=None 表示清掉（退回自动排）。"""
    reg = load_registry(path)
    ent = reg["plugins"].get(pid)
    if ent is None:
        return None
    if pos is None:
        ent.pop("pos", None)
    else:
        ent["pos"] = [int(pos[0]), int(pos[1])]
    save_registry(reg, path)
    return ent


# ---------------------------------------------------------------- 注册表


def ensure_data_root():
    """建好插件数据目录，并把旧位置（/usr/local/share）的插件搬过来。

    只在安装/面板启动时调用一次，幂等。
    """
    try:
        os.makedirs(PLUGIN_DATA, exist_ok=True)
        os.chmod(PLUGIN_DATA, 0o755)
        os.makedirs(PLUGINS_ROOT, exist_ok=True)
        os.chmod(PLUGINS_ROOT, 0o755)
    except OSError:
        return False
    if os.path.isdir(LEGACY_ROOT) and not os.listdir(PLUGINS_ROOT):
        try:
            for name in os.listdir(LEGACY_ROOT):
                shutil.move(os.path.join(LEGACY_ROOT, name),
                            os.path.join(PLUGINS_ROOT, name))
            shutil.rmtree(LEGACY_ROOT, ignore_errors=True)
        except (OSError, shutil.Error):
            pass
    if os.path.isfile(LEGACY_REGISTRY) and not os.path.exists(REGISTRY):
        try:
            shutil.copyfile(LEGACY_REGISTRY, REGISTRY)
            os.chmod(REGISTRY, 0o644)
            os.unlink(LEGACY_REGISTRY)
        except OSError:
            pass
    return True



def load_registry(path=None):
    """读 plugins.json。坏文件按空表处理，绝不带崩桌面。"""
    p = path or REGISTRY
    try:
        with open(p, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {"v": 1, "plugins": {}}
    if not isinstance(data, dict):
        return {"v": 1, "plugins": {}}
    plugins = data.get("plugins")
    if not isinstance(plugins, dict):
        plugins = {}
    out = {}
    for pid, ent in plugins.items():
        if not isinstance(ent, dict):
            continue
        man = ent.get("manifest")
        if not isinstance(man, dict):
            continue
        if _s(man.get("id")) != pid:
            continue
        item = dict(ent)
        item["id"] = pid
        item["enabled"] = bool(ent.get("enabled", True))
        item["dir"] = _s(ent.get("dir"))
        out[pid] = item
    return {"v": 1, "plugins": out}


def save_registry(reg, path=None):
    p = path or REGISTRY
    d = os.path.dirname(p) or "."
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".plugins.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(reg, fh, ensure_ascii=False, indent=2)
        os.chmod(tmp, 0o644)
        os.replace(tmp, p)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass
    return reg


def _ver_tuple(v):
    out = []
    for part in str(v or "0").replace("-", ".").split("."):
        try:
            out.append(int(part))
        except ValueError:
            out.append(0)
    return tuple(out)


def version_gt(a, b):
    """a 比 b 新？只比数字段，够用了（1.3.10 > 1.3.9）。"""
    ta, tb = _ver_tuple(a), _ver_tuple(b)
    n = max(len(ta), len(tb))
    return ta + (0,) * (n - len(ta)) > tb + (0,) * (n - len(tb))


def upsert(manifest, directory, enabled=True, path=None):
    reg = load_registry(path)
    old = reg["plugins"].get(manifest["id"]) or {}
    if enabled is None:                  # 保持用户的选择，只刷新清单和文件
        enabled = old.get("enabled", False)
    reg["plugins"][manifest["id"]] = {
        "id": manifest["id"],
        "dir": directory,
        "enabled": bool(enabled),
        "installed": old.get("installed") or time.strftime("%Y-%m-%dT%H:%M:%S"),
        "updated": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "permissions": list(manifest.get("permissions") or []),
        "manifest": manifest,
    }
    # 升级别把用户拖好的位置丢掉（面板 5×4 网格里摆的格子）
    if isinstance(old.get("pos"), (list, tuple)) and len(old["pos"]) == 2:
        reg["plugins"][manifest["id"]]["pos"] = [int(old["pos"][0]),
                                                 int(old["pos"][1])]
    save_registry(reg, path)
    return reg["plugins"][manifest["id"]]


def remove(pid, path=None):
    reg = load_registry(path)
    hit = reg["plugins"].pop(pid, None)
    save_registry(reg, path)
    return hit


def set_enabled(pid, enabled, path=None):
    reg = load_registry(path)
    ent = reg["plugins"].get(pid)
    if ent is None:
        return None
    ent["enabled"] = bool(enabled)
    save_registry(reg, path)
    return ent


def enabled_plugins(path=None):
    """启动器真正要渲染的那批：按 id 排序，保证每次顺序一致。"""
    reg = load_registry(path)
    out = [e for e in reg["plugins"].values() if e.get("enabled")]
    out.sort(key=lambda e: str(e.get("id")))
    return out


def app_record(manifest, directory="", pos=None):
    """插件在 tv_apps.json 里的样子：和网页/原生应用同一种记录，只是 type=plugin。

    span/layout/dir 一起带出来：启动器渲染磁贴时不用再回头查注册表，
    「装完 3 秒内出现」也就只是清单热更新这一条路。
    """
    man = manifest or {}
    tile = man.get("tile") or {}
    size = tile.get("size")
    if not (isinstance(size, (list, tuple)) and len(size) == 2):
        size = [_clamp(_int(tile.get("span"), 1), 1, MAX_SPAN), 1]
    rec = {"name": _s(man.get("name")) or _s(man.get("id")),
           "type": "plugin", "plugin": _s(man.get("id")),
           "span": _clamp(_int(size[0]), 1, MAX_TILE_W),
           "size": [_clamp(_int(size[0]), 1, MAX_TILE_W),
                    _clamp(_int(size[1]), 1, MAX_TILE_H)],
           "layout": _s(tile.get("layout")) or "hero",
           "refresh": _clamp(_int(tile.get("refresh"), 600), 30, 3600)}
    if directory:
        rec["dir"] = directory
    if isinstance(pos, (list, tuple)) and len(pos) == 2:
        try:
            rec["pos"] = [int(pos[0]), int(pos[1])]
        except (TypeError, ValueError):
            pass
    if man.get("icon"):
        rec["icon"] = man["icon"]
    if isinstance(man.get("voice"), dict):
        rec["voice"] = man["voice"]
    return rec


def manifest_kind(manifest):
    """tile / pet。老插件没有 kind 字段，一律按磁贴算。"""
    k = _s((manifest or {}).get("kind")).lower()
    return k if k in KINDS else "tile"


def app_records(entries=None, registry_path=None):
    """已启用插件 → tv_apps.json 同构的记录列表（按 id 排序，顺序稳定）。

    宠物（kind=pet）不在里面：它不是应用、没有磁贴，塞进 apps 会变成一个
    点开没反应的卡片。宠物由启动器直接问 pet_entries()。
    """
    ents = entries if entries is not None else enabled_plugins(registry_path)
    out = []
    for ent in ents:
        man = ent.get("manifest") or {}
        if not man.get("id"):
            continue
        if manifest_kind(man) == "pet":
            continue
        out.append(app_record(man, ent.get("dir") or "", ent.get("pos")))
    return out


def pet_entries(registry_path=None):
    """已启用的宠物插件（同一时刻桌面只放一只，其余留给面板选择）。"""
    return [e for e in enabled_plugins(registry_path)
            if manifest_kind(e.get("manifest")) == "pet"]


def entry_command(entry, python=""):
    """插件进程的启动命令。目录不存在（被手工删了）返回空列表。"""
    d = _s((entry or {}).get("dir"))
    main = os.path.join(d, "main.py")
    if not d or not os.path.isfile(main):
        return []
    exe = python or os.environ.get("FNOS_TV_PYTHON") or ""
    if not exe:
        for cand in ("/usr/bin/python3", "/usr/local/bin/python3"):
            if os.path.isfile(cand):
                exe = cand
                break
    exe = exe or "python3"
    return [exe, "-u", main]


def base_url(page):
    """插件网页入口：只允许回环。"""
    if not isinstance(page, dict) or page.get("kind") != "web":
        return ""
    port = _int(page.get("port"), 0)
    if not (_PORT_MIN <= port <= _PORT_MAX):
        return ""
    path = _s(page.get("path")) or "/"
    return "http://127.0.0.1:%d%s" % (port, path)


def payload_blocks(payload):
    """把 payload 里合法的 block 挑出来（渲染器只认这个形状）。

    返回 (canvas_w, canvas_h, blocks)。任何一项不合法就丢掉那一块，不整体失败。
    """
    if not isinstance(payload, dict):
        return 10, 10, []
    canvas = payload.get("canvas")
    cw, ch = 10, 10
    if isinstance(canvas, (list, tuple)) and len(canvas) == 2:
        cw = _clamp(_int(canvas[0], 10), 2, MAX_CANVAS)
        ch = _clamp(_int(canvas[1], 10), 2, MAX_CANVAS)
    out = []
    for raw in (payload.get("blocks") or [])[:MAX_BLOCKS]:
        if not isinstance(raw, dict):
            continue
        typ = _s(raw.get("type")).lower()
        if typ not in BLOCKS:
            continue
        pos = raw.get("pos")
        if not (isinstance(pos, (list, tuple)) and len(pos) == 4):
            continue
        x, y, w, h = (_clamp(_int(v, 0), 0, MAX_CANVAS) for v in pos)
        if w <= 0 or h <= 0:
            continue
        # 裁到画布里：作者把宽度写成 99 时不至于让这一块压住整张卡，
        # 也不会画出卡片边界（4K 上溢出的部分会被父控件裁掉，看着像残影）。
        if x >= cw or y >= ch:
            continue
        w = min(w, cw - x)
        h = min(h, ch - y)
        blk = {"type": typ, "pos": [x, y, w, h]}
        style = _s(raw.get("style")).lower()
        if style in STYLES:
            blk["style"] = style
        align = _s(raw.get("align")).lower()
        if align in ALIGNS:
            blk["align"] = align
        if typ == "text":
            txt = raw.get("text")
            if isinstance(txt, list):
                txt = "\n".join(str(t) for t in txt[:MAX_LIST_ROWS])
            blk["text"] = str(txt or "")[:200]
        elif typ == "value":
            blk["value"] = str(raw.get("value") or "")[:16]
            blk["unit"] = str(raw.get("unit") or "")[:8]
            blk["prefix"] = str(raw.get("prefix") or "")[:8]
        elif typ == "image":
            src = _safe_rel(raw.get("src"), base="img")
            if not src:
                continue
            blk["src"] = src
            blk["fit"] = "contain" if _s(raw.get("fit")) == "contain" else "cover"
        elif typ == "bar":
            blk["value"] = _clamp(_num(raw.get("value"), 0.0), 0.0, 1.0)
            blk["label"] = str(raw.get("label") or "")[:24]
            blk["text"] = str(raw.get("text") or "")[:16]
        elif typ == "ring":
            blk["value"] = _clamp(_num(raw.get("value"), 0.0), 0.0, 1.0)
            blk["value_text"] = str(raw.get("value_text") or "")[:12]
        elif typ == "spark":
            pts = raw.get("points") or raw.get("spark") or []
            vals = []
            for v in (pts[:MAX_SPARK] if isinstance(pts, list) else []):
                vals.append(_num(v, 0.0))
            if len(vals) < 2:
                continue
            blk["points"] = vals
        elif typ == "list":
            rows = []
            for r in (raw.get("items") or [])[:MAX_LIST_ROWS]:
                if isinstance(r, dict):
                    rows.append({"label": str(r.get("label") or "")[:24],
                                 "value": str(r.get("value") or "")[:24]})
                elif isinstance(r, (list, tuple)) and len(r) >= 2:
                    rows.append({"label": str(r[0])[:24], "value": str(r[1])[:24]})
            if not rows:
                continue
            blk["items"] = rows
        elif typ == "panel":
            blk["alpha"] = _clamp(_num(raw.get("alpha"), 0.12), 0.0, 1.0)
        elif typ == "icon":
            name = _s(raw.get("name")).lower()
            if name not in ICONS:
                continue
            blk["name"] = name
        out.append(blk)
    return cw, ch, out


def preset_blocks(payload):
    """预设版式 → blocks。宿主只有一套渲染器，预设只是内置模板。

    返回 (canvas_w, canvas_h, blocks)，和 payload_blocks 完全同构。
    """
    p = payload if isinstance(payload, dict) else {}
    title = str(p.get("title") or "")[:40]
    subtitle = str(p.get("subtitle") or "")[:48]
    big = str(p.get("big") or "")[:12]
    unit = str(p.get("unit") or "")[:8]
    badge = str(p.get("badge") or "")[:20]
    footer = str(p.get("footer") or "")[:64]
    layout = str(p.get("layout") or p.get("_layout") or "hero").lower()
    blocks = []

    def add(blk):
        blocks.append(blk)

    if layout == "gauge":
        add({"type": "ring", "pos": [1, 1, 6, 6], "value": _clamp(
            _num(p.get("progress"), 0.0), 0.0, 1.0),
            "value_text": big + unit, "style": "hero"})
        if title:
            add({"type": "text", "text": title, "pos": [7, 1, 3, 2],
                 "style": "body", "align": "right"})
        items = p.get("items") or []
        for i, it in enumerate((items if isinstance(items, list) else [])[:2]):
            if not isinstance(it, dict):
                continue
            add({"type": "text", "text": "%s %s" % (_s(it.get("label")),
                                                   _s(it.get("value"))),
                 "pos": [7, 3 + i, 3, 1], "style": "dim", "align": "right"})
        if footer:
            add({"type": "text", "text": footer, "pos": [0, 7, 10, 2],
                 "style": "caption"})
    elif layout == "list":
        if title:
            add({"type": "text", "text": title, "pos": [0, 0, 8, 2], "style": "title"})
        if badge:
            add({"type": "text", "text": badge, "pos": [8, 0, 2, 2],
                 "style": "accent", "align": "right"})
        items = p.get("items") or []
        for i, it in enumerate((items if isinstance(items, list) else [])[:4]):
            if not isinstance(it, dict):
                continue
            add({"type": "text", "text": _s(it.get("label")),
                 "pos": [0, 2 + i, 6, 2], "style": "body"})
            add({"type": "text", "text": _s(it.get("value")),
                 "pos": [6, 2 + i, 4, 2], "style": "body", "align": "right"})
        if footer:
            add({"type": "text", "text": footer, "pos": [0, 9, 10, 1],
                 "style": "caption"})
    elif layout == "media":
        if p.get("image"):
            add({"type": "image", "src": str(p.get("image"))[:64],
                 "pos": [0, 0, 10, 6]})
        if title:
            add({"type": "text", "text": title, "pos": [0, 6, 10, 2],
                 "style": "body"})
        if subtitle:
            add({"type": "text", "text": subtitle, "pos": [0, 8, 10, 2],
                 "style": "caption"})
    elif layout == "spark":
        if big:
            add({"type": "value", "value": big, "unit": unit,
                 "pos": [0, 0, 6, 3], "style": "hero"})
        if title:
            add({"type": "text", "text": title, "pos": [6, 0, 4, 3],
                 "style": "dim", "align": "right"})
        pts = p.get("spark") or p.get("points") or []
        if isinstance(pts, list) and len(pts) >= 2:
            add({"type": "spark", "points": pts[:MAX_SPARK], "pos": [0, 3, 10, 5]})
        if footer:
            add({"type": "text", "text": footer, "pos": [0, 8, 10, 2],
                 "style": "caption"})
    else:   # hero
        if title:
            add({"type": "text", "text": title, "pos": [0, 0, 7, 2], "style": "body"})
        if badge:
            add({"type": "text", "text": badge, "pos": [7, 0, 3, 2],
                 "style": "accent", "align": "right"})
        if big:
            add({"type": "value", "value": big, "unit": unit, "pos": [0, 2, 7, 5],
                 "style": "hero"})
        if p.get("image"):
            add({"type": "image", "src": str(p.get("image"))[:64],
                 "pos": [7, 2, 3, 4]})
        elif subtitle:
            add({"type": "text", "text": subtitle, "pos": [7, 2, 3, 4],
                 "style": "dim", "align": "right"})
        if subtitle and p.get("image"):
            add({"type": "text", "text": subtitle, "pos": [0, 7, 10, 2],
                 "style": "caption"})
        elif footer:
            add({"type": "text", "text": footer, "pos": [0, 7, 10, 2],
                 "style": "caption"})
        if footer and p.get("image"):
            add({"type": "text", "text": footer, "pos": [0, 8, 10, 2],
                 "style": "caption"})
    return 10, 10, blocks


def tile_blocks(payload, layout="custom"):
    """payload → (canvas_w, canvas_h, blocks)。custom 直接吃 blocks，预设走模板。"""
    if isinstance(payload, dict) and payload.get("blocks") is not None:
        return payload_blocks(payload)
    if layout and layout != "custom":
        if isinstance(payload, dict) and "_layout" not in payload:
            payload = dict(payload)
            payload["_layout"] = layout
        return preset_blocks(payload)
    return payload_blocks(payload)
