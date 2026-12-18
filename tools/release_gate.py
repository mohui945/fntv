#!/usr/bin/env python3
# coding: utf-8
"""发布门禁记录（R1 kankan 回归清单 + R2 观察期）。

用法：
  python3 tools/release_gate.py init <version>
  python3 tools/release_gate.py show <version>
  python3 tools/release_gate.py mark <version> <item> ok|fail [note]
  python3 tools/release_gate.py observe <version> <hours> ok|fail [note]
  python3 tools/release_gate.py status <version>     # 全绿返回 0，否则 1

记录文件：release-gates/<version>.json（可用 FNT_V_GATE_DIR 覆盖）。
"""
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GATE_DIR = os.environ.get("FNT_V_GATE_DIR") or os.path.join(ROOT, "release-gates")

R1_ITEMS = [
    ("kankan_install", "kankan Web UI 应用中心手动安装 fpk 成功"),
    ("version_match", "安装后 /api/status 版本号与 manifest 一致"),
    ("launcher_ok", "/api/status 正常，fnos-tv-launcher 与 panel.py 进程存在"),
    ("home_tiles", "电视首页磁贴/默认应用/插件显示正常（含音乐TV）"),
    ("remote", "遥控器方向/OK/返回/语音键回归通过"),
    ("voice_audio", "语音唤醒/识别/回答与音频输出切换回归通过"),
    ("playback", "影视TV/直播/音乐TV 播放与返回回归通过"),
    ("monitor", "fnos-tv-monitor.timer active，status.json 无异常告警"),
    ("logs_clean", "install.log / panel.log 无新增错误"),
]


def _path(version):
    return os.path.join(GATE_DIR, "%s.json" % version)


def _load(version):
    with open(_path(version), encoding="utf-8") as fh:
        doc = json.load(fh)
    if not isinstance(doc, dict):
        raise ValueError("门禁记录格式错误")
    return doc


def _save(version, doc):
    os.makedirs(GATE_DIR, exist_ok=True)
    tmp = _path(version) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, _path(version))


def cmd_init(version):
    p = _path(version)
    if os.path.isfile(p):
        doc = _load(version)
    else:
        doc = {"version": version, "created": time.strftime("%Y-%m-%d %H:%M:%S %z"),
               "r1": {k: {"ok": None, "note": ""} for k, _ in R1_ITEMS},
               "r2": {"hours_required": 24, "hours_observed": 0, "ok": None, "note": ""}}
        _save(version, doc)
    print(p)
    return 0


def cmd_mark(version, item, result, note=""):
    doc = _load(version)
    if item not in doc.get("r1", {}):
        print("未知检查项：%s" % item, file=sys.stderr)
        return 2
    doc["r1"][item] = {"ok": result == "ok", "note": note,
                       "updated": time.strftime("%Y-%m-%d %H:%M:%S %z")}
    _save(version, doc)
    return 0


def cmd_observe(version, hours, result, note=""):
    doc = _load(version)
    try:
        h = float(hours)
    except ValueError:
        print("观察小时数必须是数字", file=sys.stderr)
        return 2
    doc["r2"] = {"hours_required": 24, "hours_observed": h,
                 "ok": result == "ok", "note": note,
                 "updated": time.strftime("%Y-%m-%d %H:%M:%S %z")}
    _save(version, doc)
    return 0


def _green(doc):
    r1 = doc.get("r1") or {}
    r1_ok = bool(r1) and all(isinstance(v, dict) and v.get("ok") is True
                             for v in r1.values())
    r2 = doc.get("r2") or {}
    r2_ok = (r2.get("ok") is True
             and float(r2.get("hours_observed") or 0) >= float(r2.get("hours_required") or 24))
    return r1_ok, r2_ok


def cmd_show(version):
    doc = _load(version)
    r1_ok, r2_ok = _green(doc)
    print("version=%s R1=%s R2=%s" % (
        version, "PASS" if r1_ok else "PENDING", "PASS" if r2_ok else "PENDING"))
    for key, desc in R1_ITEMS:
        v = (doc.get("r1") or {}).get(key) or {}
        mark = "OK" if v.get("ok") is True else ("FAIL" if v.get("ok") is False else "TODO")
        print("  [%-4s] %-16s %s%s" % (mark, key, desc,
                                      (" — " + v["note"]) if v.get("note") else ""))
    r2 = doc.get("r2") or {}
    print("  R2 观察：%.1f/%.1f 小时，结果=%s%s" % (
        float(r2.get("hours_observed") or 0), float(r2.get("hours_required") or 24),
        r2.get("ok"), (" — " + r2["note"]) if r2.get("note") else ""))
    return 0


def main(argv):
    if len(argv) < 3:
        print(__doc__)
        return 2
    cmd, version = argv[1], argv[2]
    if cmd == "init":
        return cmd_init(version)
    if cmd == "show":
        return cmd_show(version)
    if cmd == "mark" and len(argv) >= 5:
        return cmd_mark(version, argv[3], argv[4], " ".join(argv[5:]))
    if cmd == "observe" and len(argv) >= 5:
        return cmd_observe(version, argv[3], argv[4], " ".join(argv[5:]))
    if cmd == "status":
        doc = _load(version)
        r1_ok, r2_ok = _green(doc)
        print("R1=%s R2=%s" % ("PASS" if r1_ok else "PENDING",
                               "PASS" if r2_ok else "PENDING"))
        return 0 if (r1_ok and r2_ok) else 1
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
