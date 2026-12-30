#!/usr/bin/env python3
# coding: utf-8
"""写入一条结构化安装/升级步骤（供面板与运维排查读取）。

升级/安装回调运行在 /var/apps/<app>/cmd 下，而服务端代码在应用中心目录
（TRIM_APPDEST/server 或 /usr/local/apps/@appcenter/<app>/server）。这里按
候选路径解析 panel_ops；万一部署形态变化找不到模块，也直接落盘同格式 JSON，
保证安装步骤记录不会静默丢失。
"""
import datetime
import json
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))


def _find_server_dir():
    appdest = os.environ.get("TRIM_APPDEST") or ""
    cands = []
    if appdest:
        cands.append(os.path.join(appdest, "server"))
    cands.extend([
        os.path.join(os.path.dirname(HERE), "app", "server"),
        "/usr/local/apps/@appcenter/fnos-desktop/server",
    ])
    for path in cands:
        if os.path.isfile(os.path.join(path, "panel_ops.py")):
            return path
    return ""


def _fallback_record(stage, step, ok, detail):
    path = os.environ.get("FNOS_TV_STEPS_FILE") or "/usr/local/share/fnos-tv/install_steps.json"
    try:
        with open(path, encoding="utf-8") as fh:
            steps = json.load(fh)
        if not isinstance(steps, list):
            steps = []
    except (OSError, ValueError):
        steps = []
    steps = [x for x in steps if isinstance(x, dict)]
    steps.append({
        "ts": int(time.time()),
        "time": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "stage": str(stage or ""), "step": str(step or ""),
        "ok": bool(ok), "detail": str(detail or "")[:500],
    })
    steps = steps[-80:]
    directory = os.path.dirname(path)
    os.makedirs(directory, mode=0o755, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".steps-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(steps, fh, ensure_ascii=False, indent=2)
            fh.flush()
            os.fchmod(fh.fileno(), 0o644)
            if os.geteuid() == 0:
                os.fchown(fh.fileno(), 0, 0)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def main(argv):
    if len(argv) < 4:
        return 2
    stage, step, ok_s = argv[1], argv[2], argv[3]
    detail = " ".join(argv[4:])
    ok = str(ok_s).lower() not in ("0", "false", "fail", "failed", "")
    server_dir = _find_server_dir()
    if server_dir:
        if server_dir not in sys.path:
            sys.path.insert(0, server_dir)
        try:
            import panel_ops  # noqa: E402
            panel_ops.record_step(stage, step, ok=ok, detail=detail)
            return 0
        except Exception:                        # noqa: BLE001
            pass
    try:
        _fallback_record(stage, step, ok, detail)
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
