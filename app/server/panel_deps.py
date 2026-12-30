# coding: utf-8
"""panel_deps: 运行时依赖自检（panel.py CLI `deps` 与 /api/status 的 deps 摘要）。

数据来自 fntv_contracts.deps（依赖台账，只放声明）；这里只做探测：
- python：宿主解释器版本
- vendor：随包 app/vendor 下的文件（可要求可执行；一组内要求全部存在）
- bundle：随包 app 资源（APPDEST 源路径或装机后的部署副本任一存在）
- sys-py：宿主可选 Python 模块（importlib.util.find_spec，不真正 import）
- system：宿主文件（只记录）

当前为包用户架构（2.7.144+）：应用不跑 apt，运行依赖随包。
"""
import importlib.util
import json
import os
import sys

__all__ = ["deps_report", "deps_summary", "cmd_deps"]

_KINDS = {"python", "vendor", "bundle", "sys-py", "system"}


def _probe_bin(cands, which=None, exists=None, access=None):
    """旧版普通命令探测；保留给单测/兼容调用，不再被当前台账条目使用。"""
    import shutil
    which = which or shutil.which
    exists = exists or os.path.exists
    access = access or os.access
    for c in cands or ():
        if "/" in c:
            if exists(c) and access(c, os.X_OK):
                return c
        else:
            got = which(c)
            if got:
                return got
    return None


def _probe_py(module):
    try:
        return bool(importlib.util.find_spec(module))
    except Exception:
        return False


def _probe_bundle(path, deploy=""):
    appdest = getattr(_P, "APPDEST", "") or ""
    if appdest and path and os.path.exists(os.path.join(appdest, path)):
        return os.path.join(appdest, path)
    if deploy and os.path.exists(deploy):
        return deploy
    return None


def _vendor_roots():
    roots = []
    env_vendor = (os.environ.get("FNOS_TV_VENDOR") or "").strip()
    if env_vendor:
        roots.append(env_vendor)
    appdest = (getattr(_P, "APPDEST", "") or
               os.environ.get("TRIM_APPDEST") or "").strip()
    if appdest:
        cand = os.path.join(appdest, "vendor")
        if cand not in roots:
            roots.append(cand)
    return roots


def _vendor_rel(rel):
    rel = str(rel or "").lstrip("/")
    if rel == "vendor":
        return ""
    if rel.startswith("vendor/"):
        return rel[len("vendor/"):]
    return rel


def _probe_vendor(paths, executable=False, exists=None, access=None):
    exists = exists or os.path.exists
    access = access or os.access
    rels = list(paths or ())
    if not rels:
        return None
    for root in _vendor_roots():
        found = []
        ok = True
        for rel in rels:
            full = os.path.join(root, _vendor_rel(rel))
            if not exists(full) or (executable and not access(full, os.X_OK)):
                ok = False
                break
            found.append(full)
        if ok:
            return found[0] if len(found) == 1 else root
    return None


def _probe_system(path):
    if path and os.path.exists(path):
        try:
            return os.path.realpath(path)
        except Exception:
            return path
    return None


def deps_report(deep=False, which=None, exists=None, access=None):
    """按台账逐项探测，返回结构化报告。纯只读，不改任何东西。

    `deep` 为兼容旧调用保留；当前不再查询 dpkg 版本基线（包用户模式不依赖 apt）。
    """
    from fntv_contracts import deps as C_DEPS

    items = []
    for d in C_DEPS.DEPS:
        kind = d.get("kind")
        found = None
        if kind == "python":
            ok = tuple(sys.version_info[:2]) >= tuple(d.get("min", (3, 11)))
            found = "%d.%d" % sys.version_info[:2]
        elif kind == "vendor":
            found = _probe_vendor(d.get("paths"), bool(d.get("executable")),
                                  exists=exists, access=access)
            ok = bool(found)
        elif kind == "bundle":
            found = _probe_bundle(d.get("path"), d.get("deploy"))
            ok = bool(found)
        elif kind == "sys-py":
            ok = _probe_py(d.get("module"))
            found = d.get("module") if ok else None
        elif kind == "system":
            found = _probe_system(d.get("path"))
            ok = bool(found)
        elif kind == "bin":
            found = _probe_bin(d.get("bins"), which=which, exists=exists,
                               access=access)
            ok = bool(found)
        elif kind == "py":
            ok = _probe_py(d.get("module"))
            found = d.get("module") if ok else None
        else:
            ok = False
        items.append({
            "id": d["id"], "name": d["name"], "hard": bool(d.get("hard")),
            "kind": kind, "ok": ok, "found": found,
            "pkg": d.get("pkg") or "", "module": d.get("module") or "",
            "paths": list(d.get("paths") or ()),
            "baseline": d.get("baseline") or "",
            "installed": "",
            "what": d.get("what") or "",
            "missing": d.get("missing") or "",
            "note": d.get("note") or "",
        })
    missing_hard = [it for it in items if it["hard"] and not it["ok"]]
    missing_soft = [it for it in items
                    if not it["hard"] and not it["ok"] and it["kind"] != "system"]
    return {
        "ok": not missing_hard,
        "baseline_at": C_DEPS.VERIFIED_AT,
        "verified_on": C_DEPS.VERIFIED_ON,
        "verified_date": C_DEPS.VERIFIED_DATE,
        "items": items,
        "missing_hard": missing_hard,
        "missing_soft": missing_soft,
    }


def deps_summary():
    """给 /api/status 用的轻量摘要：只做版本/存在性/find_spec，不起子进程。"""
    try:
        rep = deps_report(deep=False)
    except Exception as exc:  # 自检本身不能把状态接口带崩
        return {"ok": True, "missing": [], "soft": [], "error": str(exc)[:120]}
    return {
        "ok": rep["ok"],
        "missing": [it["name"] for it in rep["missing_hard"]],
        "soft": [it["name"] for it in rep["missing_soft"]],
    }


def _line(it):
    mark = "✓" if it["ok"] else ("✗" if it["hard"] else "·")
    parts = ["%s %s" % (mark, it["name"])]
    if it["found"]:
        parts.append("→ %s" % it["found"])
    elif it["ok"]:
        parts.append("→ 就绪")
    if it["baseline"]:
        parts.append("（基线 %s）" % it["baseline"])
    line = "  ".join(parts)
    if not it["ok"]:
        line += "\n      后果：%s" % (it["missing"] or "未知")
        kind = it.get("kind")
        if kind in ("vendor", "bundle", "vendor"):
            line += "\n      修复：随包文件缺失，请重新安装当前应用包"
        elif kind == "python":
            line += "\n      修复：确认宿主 /usr/bin/python3 可用且版本达标"
        elif kind in ("sys-py", "py"):
            line += "\n      说明：宿主可选模块，缺失时按降级路径运行"
        else:
            line += "\n      说明：只记录宿主状态，不由本应用安装或修复"
    return "  " + line


def cmd_deps(args):
    rep = deps_report(deep=False)
    if getattr(args, "json", False):
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        hard = [it for it in rep["items"] if it["hard"]]
        soft = [it for it in rep["items"]
                if not it["hard"] and it["kind"] != "system"]
        sysd = [it for it in rep["items"] if it["kind"] == "system"]
        print("依赖自检（台账基线 %s，实测于 %s %s）" % (
            rep["baseline_at"], rep["verified_on"], rep["verified_date"]))
        print("\n[硬依赖] %d/%d 就绪" % (sum(1 for i in hard if i["ok"]), len(hard)))
        for it in hard:
            print(_line(it))
        print("\n[软依赖·有降级] %d/%d 就绪" % (sum(1 for i in soft if i["ok"]), len(soft)))
        for it in soft:
            print(_line(it))
        if sysd:
            print("\n[系统占用·只记录不修复]")
            for it in sysd:
                print(_line(it))
                if it["note"]:
                    print("      注：%s" % it["note"])
        if rep["missing_hard"]:
            print("\n结论：缺少 %d 个硬依赖 → %s" % (
                len(rep["missing_hard"]), "、".join(i["name"] for i in rep["missing_hard"])))
        else:
            print("\n结论：硬依赖齐全" + (
                "；软依赖缺 %d 项（有降级路径）" % len(rep["missing_soft"]) if rep["missing_soft"] else ""))
    if getattr(args, "strict", False) and not rep["ok"]:
        return 1
    return 0
