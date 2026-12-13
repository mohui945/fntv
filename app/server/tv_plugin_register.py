#!/usr/bin/env python3
"""fnos-tv-plugin —— 电视桌面插件的装卸与查看。

    fnos-tv-plugin list
    fnos-tv-plugin validate /tmp/weather.py
    fnos-tv-plugin install /tmp/weather.py      # 单文件插件（一个 .py）
    fnos-tv-plugin install /tmp/weather.fntvp   # 旧 zip 包，仍兼容
    fnos-tv-plugin enable weather
    fnos-tv-plugin disable weather
    fnos-tv-plugin uninstall weather [--purge-data]
    fnos-tv-plugin logs weather [-n 60]

为什么单独一个 CLI：面板（root）要能从网页上传装包，第三方 fpk 的
install_callback 也要能装；两边走同一份实现，就不会出现「面板装得上、
命令行装不上」这种漂移。

插件就是一个 .py 文件：顶层 PLUGIN = {...} 是清单，其余是 SDK 代码，装完落成
<plugins>/<id>/<ver>/main.py。老的多文件 zip（.fntvp）继续能装，不用改。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import time
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fnos_tv_plugin as P                      # noqa: E402


def _out(obj):
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def _fail(msg, code=3):
    _out({"ok": False, "error": msg})
    return code


def _read_manifest(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except OSError as exc:
        return {"__error__": "读不到 plugin.json：%r" % (exc,)}
    except ValueError as exc:
        return {"__error__": "plugin.json 不是合法 JSON：%r" % (exc,)}


def _safe_extract(zf, dest):
    """解压前逐条挡 zip slip：不许绝对路径、不许 ..、不许软链。"""
    total = 0
    for info in zf.infolist():
        name = info.filename.replace("\\", "/")
        if name.startswith("/") or ".." in name.split("/"):
            raise ValueError("压缩包里有越界路径：%s" % info.filename[:80])
        mode = (info.external_attr >> 16) & 0o170000
        if mode == 0o120000:
            raise ValueError("压缩包里不允许软链接：%s" % info.filename[:80])
        total += max(0, info.file_size)
    if total > P.MAX_PACK_BYTES:
        raise ValueError("解压后 %.1fMB，超过上限 %.0fMB"
                         % (total / 1048576.0, P.MAX_PACK_BYTES / 1048576.0))
    zf.extractall(dest)


def _read_source(path):
    """读单文件插件的源码；不是 .py 返回 None。"""
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except OSError:
        return None


def _is_source_file(path):
    return os.path.isfile(path) and not zipfile.is_zipfile(path)


def cmd_validate(args):
    src = args.path
    tmp = ""
    try:
        if _is_source_file(src):
            man, errs = P.manifest_from_source(_read_source(src))
            _out({"ok": not errs, "manifest": man, "errors": errs,
                  "form": "single-file"})
            return 0 if not errs else 3
        if os.path.isdir(src):
            root = src
        elif zipfile.is_zipfile(src):
            tmp = tempfile.mkdtemp(prefix="fntvp-check-")
            with zipfile.ZipFile(src) as zf:
                _safe_extract(zf, tmp)
            root = _find_root(tmp)
        else:
            return _fail("不是目录也不是 zip：%s" % src, 2)
        man, errs = P.normalize_manifest(_read_manifest(os.path.join(root, "plugin.json")))
        main_py = os.path.join(root, "main.py")
        if not os.path.isfile(main_py):
            errs = errs + ["包根目录缺少 main.py"]
        if man:
            for p in man["pages"]:
                if p["kind"] == "native" and not os.path.isfile(
                        os.path.join(root, p["cmd"])):
                    errs.append("pages[%s].cmd 指向的文件不存在：%s" % (p["id"], p["cmd"]))
            if man.get("on_ok", {}).get("type") == "cmd" and not os.path.isfile(
                    os.path.join(root, man["on_ok"]["cmd"])):
                errs.append("on_ok.cmd 指向的文件不存在")
            if man.get("icon") and not os.path.isfile(os.path.join(root, man["icon"])):
                errs.append("icon 指向的文件不存在：%s" % man["icon"])
        _out({"ok": not errs, "manifest": man, "errors": errs})
        return 0 if not errs else 3
    except (ValueError, OSError, zipfile.BadZipFile) as exc:
        return _fail("校验失败：%r" % (exc,))
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)


def _find_root(base):
    """zip 里可能多套一层目录（weather/plugin.json），认出来。"""
    if os.path.isfile(os.path.join(base, "plugin.json")):
        return base
    for name in sorted(os.listdir(base)):
        cand = os.path.join(base, name)
        if os.path.isdir(cand) and os.path.isfile(os.path.join(cand, "plugin.json")):
            return cand
    return base


def cmd_install(args):
    src = args.path
    tmp = ""
    try:
        if _is_source_file(src):
            got, errs = P.install_source(_read_source(src))
            if got is None:
                return _fail("清单不合格：%s" % "；".join(errs or []), 3)
            man = got["manifest"]
            _out({"ok": True, "id": man["id"], "version": man["version"],
                  "dir": got["dir"], "form": "single-file",
                  "permissions": man.get("permissions") or [],
                  "tile": man["tile"],
                  "entry": (got["entry"] or {}).get("updated")})
            return 0
        if os.path.isdir(src):
            root = _find_root(src)
        elif zipfile.is_zipfile(src):
            tmp = tempfile.mkdtemp(prefix="fntvp-")
            with zipfile.ZipFile(src) as zf:
                _safe_extract(zf, tmp)
            root = _find_root(tmp)
        else:
            return _fail("不是目录也不是 zip：%s" % src, 2)
        man, errs = P.normalize_manifest(_read_manifest(os.path.join(root, "plugin.json")))
        if not man or errs:
            return _fail("清单不合格：%s" % "；".join(errs), 3)
        if not os.path.isfile(os.path.join(root, "main.py")):
            return _fail("包根目录缺少 main.py", 3)

        dest_root = os.path.join(P.PLUGINS_ROOT, man["id"])
        dest = os.path.join(dest_root, man["version"])
        os.makedirs(dest_root, exist_ok=True)
        if os.path.isdir(dest):
            shutil.rmtree(dest)
        staging = dest + ".tmp"
        if os.path.isdir(staging):
            shutil.rmtree(staging)
        shutil.copytree(root, staging)
        for dirpath, _dirs, files in os.walk(staging):
            os.chmod(dirpath, 0o755)
            for f in files:
                fp = os.path.join(dirpath, f)
                os.chmod(fp, 0o644)
        os.replace(staging, dest)

        link = os.path.join(dest_root, "current")
        try:
            if os.path.islink(link) or os.path.exists(link):
                os.unlink(link)
        except OSError:
            pass
        os.symlink(man["version"], link)

        # 注册表记具体版本目录，不记 current 软链：升级只切软链时，宿主进程
        # 用的仍是「装这一版时确定的那份」，不会跑到一半被换掉。
        entry = P.upsert(man, dest, enabled=True)
        _out({"ok": True, "id": man["id"], "version": man["version"],
              "dir": dest, "permissions": man.get("permissions") or [],
              "tile": man["tile"], "entry": entry.get("updated")})
        return 0
    except (ValueError, OSError, zipfile.BadZipFile) as exc:
        return _fail("安装失败：%r" % (exc,))
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)


def cmd_list(_args):
    reg = P.load_registry()
    rows = []
    for pid, ent in sorted(reg["plugins"].items()):
        man = ent.get("manifest") or {}
        rows.append({"id": pid, "name": man.get("name"),
                     "version": man.get("version"),
                     "enabled": bool(ent.get("enabled")),
                     "dir": ent.get("dir"),
                     "span": (man.get("tile") or {}).get("span", 1),
                     "permissions": man.get("permissions") or []})
    _out({"ok": True, "count": len(rows), "plugins": rows})
    return 0


def cmd_toggle(args, enabled):
    ent = P.set_enabled(args.id, enabled)
    if ent is None:
        return _fail("没有这个插件：%s" % args.id, 4)
    _out({"ok": True, "id": args.id, "enabled": bool(enabled)})
    return 0


def cmd_uninstall(args):
    ent = P.remove(args.id)
    if ent is None:
        return _fail("没有这个插件：%s" % args.id, 4)
    root = os.path.join(P.PLUGINS_ROOT, args.id)
    shutil.rmtree(root, ignore_errors=True)
    if args.purge_data:
        home = os.path.expanduser("~")
        for cand in (os.path.join(home, ".local/share/fnos-tv/plugins", args.id),
                     os.path.join(home, ".cache/fnos-tv/plugins")):
            shutil.rmtree(cand, ignore_errors=True)
    _out({"ok": True, "id": args.id, "removed": root,
          "purged_data": bool(args.purge_data)})
    return 0


def cmd_logs(args):
    path = ""
    for base in ("/var/lib/fnos-tv/plugin-logs",
                 os.path.expanduser("~/.cache/fnos-tv/plugins/logs"),
                 "/tmp/fnos-tv-plugin-logs"):
        cand = os.path.join(base, "%s.log" % args.id)
        if os.path.isfile(cand):
            path = cand
            break
    if not path:
        return _fail("没有日志：%s（插件启动过才会有）" % args.id, 4)
    n = max(1, args.n)
    with open(path, encoding="utf-8", errors="replace") as fh:
        lines = fh.readlines()[-n:]
    sys.stdout.write("".join(lines))
    return 0


def cmd_info(args):
    reg = P.load_registry()
    ent = reg["plugins"].get(args.id)
    if not ent:
        return _fail("没有这个插件：%s" % args.id, 4)
    _out({"ok": True, "entry": ent})
    return 0


def main():
    ap = argparse.ArgumentParser(prog="fnos-tv-plugin",
                                 description="飞牛 TV 桌面插件管理")
    sub = ap.add_subparsers(dest="action", required=True)

    p = sub.add_parser("list", help="列出已装插件")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("validate", help="只校验，不安装")
    p.add_argument("path")
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("install", help="安装 / 升级（.fntvp 或目录）")
    p.add_argument("path")
    p.set_defaults(func=cmd_install)

    for name, fn, en in (("enable", cmd_toggle, True), ("disable", cmd_toggle, False)):
        p = sub.add_parser(name, help="%s一个插件" % ("启用" if en else "停用"))
        p.add_argument("id")
        p.set_defaults(func=(lambda a, _en=en: fn(a, _en)))

    p = sub.add_parser("uninstall", help="卸载（默认保留插件数据）")
    p.add_argument("id")
    p.add_argument("--purge-data", action="store_true")
    p.set_defaults(func=cmd_uninstall)

    p = sub.add_parser("logs", help="看插件的最近日志")
    p.add_argument("id")
    p.add_argument("-n", type=int, default=60)
    p.set_defaults(func=cmd_logs)

    p = sub.add_parser("info", help="看一个插件的注册信息")
    p.add_argument("id")
    p.set_defaults(func=cmd_info)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
