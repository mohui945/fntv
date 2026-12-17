# coding: utf-8
"""panel_deps: 运行时依赖自检（panel.py CLI `deps` 与 /api/status 的 deps 摘要）。

数据来自 fntv_contracts.deps（依赖台账，只放声明）；这里只做探测：
- 命令：绝对路径看可执行位，裸名走 shutil.which
- Python 模块：importlib.util.find_spec（不真正 import，避免触发 Qt/WebEngine 初始化）
- 随包文件：APPDEST 下的源路径或装机后的部署路径任一存在即可
- 版本：只有命令行深查（deep=True）才调一次 dpkg-query，/api/status 每 2 秒轮询，
  绝不能在那里起子进程
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys

__all__ = ["deps_report", "deps_summary", "cmd_deps"]


def _probe_bin(cands, which=None, exists=None, access=None):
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


def _probe_system(path):
    if path and os.path.exists(path):
        try:
            return os.path.realpath(path)
        except Exception:
            return path
    return None


def _apt_versions(pkgs):
    """一次 dpkg-query 拿全部 apt 包版本；没装/查询失败返回空 dict。"""
    pkgs = sorted({p for p in pkgs if p})
    if not pkgs:
        return {}
    try:
        out = subprocess.run(
            ["dpkg-query", "-W", "-f=${Package}\t${Version}\t${Status}\n"] + pkgs,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, timeout=5,
        ).stdout or ""
    except Exception:
        return {}
    res = {}
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) == 3 and parts[2].endswith(" installed"):
            res[parts[0]] = parts[1]
    return res


def deps_report(deep=False, which=None, exists=None, access=None):
    """按台账逐项探测，返回结构化报告。纯只读，不改任何东西。"""
    from fntv_contracts import deps as C_DEPS

    pkgs = [d.get("pkg") for d in C_DEPS.DEPS]
    pkgs += list((getattr(C_DEPS, "BASELINE_PKGS", {}) or {}).keys())
    versions = _apt_versions(pkgs) if deep else {}
    items = []
    for d in C_DEPS.DEPS:
        kind = d.get("kind")
        found = None
        if kind == "python":
            ok = tuple(sys.version_info[:2]) >= tuple(d.get("min", (3, 11)))
            found = "%d.%d" % sys.version_info[:2]
        elif kind == "bin":
            found = _probe_bin(d.get("bins"), which=which, exists=exists, access=access)
            ok = bool(found)
        elif kind == "py":
            ok = _probe_py(d.get("module"))
            found = d.get("module") if ok else None
        elif kind == "bundle":
            found = _probe_bundle(d.get("path"), d.get("deploy", ""))
            ok = bool(found)
        elif kind == "system":
            found = _probe_system(d.get("path"))
            ok = bool(found)
        else:
            ok = False
        items.append({
            "id": d["id"], "name": d["name"], "hard": bool(d.get("hard")),
            "kind": kind, "ok": ok, "found": found,
            "pkg": d.get("pkg") or "", "module": d.get("module") or "",
            "baseline": d.get("baseline") or "",
            "installed": versions.get(d.get("pkg") or "", ""),
            "what": d.get("what") or "",
            "missing": d.get("missing") or "",
            "note": d.get("note") or "",
        })
    missing_hard = [it for it in items if it["hard"] and not it["ok"]]
    missing_soft = [it for it in items if not it["hard"] and not it["ok"] and it["kind"] != "system"]
    baseline_items = []
    if deep:
        for pkg, expected in sorted((getattr(C_DEPS, "BASELINE_PKGS", {}) or {}).items()):
            inst = versions.get(pkg, "")
            baseline_items.append({
                "pkg": pkg, "expected": expected, "installed": inst,
                "ok": bool(inst) and inst == expected,
            })
    baseline_drift = [x for x in baseline_items if not x["ok"]]
    return {
        "ok": not missing_hard,
        "baseline_at": C_DEPS.VERIFIED_AT,
        "verified_on": C_DEPS.VERIFIED_ON,
        "verified_date": C_DEPS.VERIFIED_DATE,
        "items": items,
        "missing_hard": missing_hard,
        "missing_soft": missing_soft,
        "baseline_versions": {
            "checked": bool(deep),
            "total": len(baseline_items),
            "ok_count": sum(1 for x in baseline_items if x["ok"]),
            "drift": baseline_drift,
            "items": baseline_items,
        },
    }


def deps_summary():
    """给 /api/status 用的轻量摘要：只做 which/exists/find_spec，不起子进程。"""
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
    if it["installed"]:
        parts.append("（已装 %s；基线 %s）" % (it["installed"], it["baseline"]))
    elif it["baseline"]:
        parts.append("（基线 %s）" % it["baseline"])
    line = "  ".join(parts)
    if not it["ok"]:
        line += "\n      后果：%s" % (it["missing"] or "未知")
        if it["pkg"]:
            line += "\n      修复：apt-get install -y %s" % it["pkg"]
    return "  " + line


def cmd_deps(args):
    rep = deps_report(deep=True)
    if getattr(args, "json", False):
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        hard = [it for it in rep["items"] if it["hard"]]
        soft = [it for it in rep["items"] if not it["hard"] and it["kind"] != "system"]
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
        bv = rep.get("baseline_versions") or {}
        if bv.get("checked"):
            drift = bv.get("drift") or []
            if drift:
                print("\n[版本基线] %d/%d 与基线一致，以下 %d 项不同（只提示，不判失败）："
                      % (bv.get("ok_count", 0), bv.get("total", 0), len(drift)))
                for d in drift:
                    print("  ! %s  已装 %s；基线 %s" % (
                        d["pkg"], d["installed"] or "未装", d["expected"]))
            else:
                print("\n[版本基线] %d 个系统包与 laomi 基线一致" % bv.get("total", 0))
        if rep["missing_hard"]:
            print("\n结论：缺少 %d 个硬依赖 → %s" % (
                len(rep["missing_hard"]), "、".join(i["name"] for i in rep["missing_hard"])))
        else:
            print("\n结论：硬依赖齐全" + (
                "；软依赖缺 %d 项（有降级路径）" % len(rep["missing_soft"]) if rep["missing_soft"] else ""))
    if getattr(args, "strict", False) and not rep["ok"]:
        return 1
    return 0
