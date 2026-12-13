#!/usr/bin/env python3
"""把「语音能力声明」登记到电视桌面的应用清单里。

应用安装/升级时在自己的 install_callback 里调这个脚本（幂等，重复调只是覆盖同
一条），桌面那边不用为它改任何代码：

    fnos-tv-voice-register register --name "红果短剧 TV" --file "$APPDEST/voice.json"

    # 也可以直接给 JSON
    fnos-tv-voice-register register --name "红果短剧 TV" \
        --json '{"keywords":["短剧","红果"],"search":{"args":["--search","{q}"]}}'

    fnos-tv-voice-register remove --name "红果短剧 TV"      # 卸载时清掉
    fnos-tv-voice-register list                            # 看现在谁声明了什么

先走面板接口（/api/tv-voice，回环免密，面板正在跑就立即生效）；面板没起来时
（刚装上、还没启动桌面）退回直接改清单文件，电视下次起来照样生效。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import urllib.request
# 端口/接口来自公共契约包（仓库 app/lib，装机 /usr/local/bin）
_REPO_LIB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib")
for _cand in ("/usr/local/bin", "/usr/lib/fntv/python", _REPO_LIB,
              os.path.dirname(os.path.abspath(__file__))):
    if os.path.isdir(os.path.join(_cand, "fntv_contracts")):
        if _cand not in sys.path:
            sys.path.insert(0, _cand)
        break
from fntv_contracts import api as C_API, paths as C_PATHS, ports as C_PORTS



PANEL = os.environ.get("FNOS_TV_PANEL") or C_PORTS.PANEL_URL
CONF_CANDIDATES = ("/var/apps/fnos-desktop/etc/tv_apps.json",
                   "/usr/local/share/fnos-tv/tv_apps.json")
MIRROR = "/usr/local/share/fnos-tv/tv_apps.json"


def _post(path, payload, timeout=6.0):
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    # 回环免密现在还要 X-FNTV-Local 口令（local_auth.py）。
    try:
        import local_auth
        headers.update(local_auth.headers())
    except Exception:                                  # noqa: BLE001
        pass
    req = urllib.request.Request(
        PANEL.rstrip("/") + path,
        data=json.dumps(payload, ensure_ascii=False).encode(),
        headers=headers,
        method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace") or "{}")


def _conf_path():
    for p in CONF_CANDIDATES:
        if os.path.isfile(p):
            return p
    return ""


def _atomic_write(path, data):
    d = os.path.dirname(path) or "."
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tv_apps.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _find_app(apps, name, cmd_sub):
    """按名字找；名字对不上时按启动命令片段找（磁贴名可能被用户改过）。"""
    if name:
        for app in apps:
            if isinstance(app, dict) and str(app.get("name") or "").strip() == name:
                return app
    if cmd_sub:
        for app in apps:
            if not isinstance(app, dict):
                continue
            hay = "%s %s" % (app.get("cmd") or "", app.get("url") or "")
            if cmd_sub in hay:
                return app
    return None


def _direct(action, name, cmd_sub, decl):
    path = _conf_path()
    if not path:
        return {"ok": False, "error": "找不到 tv_apps.json，先把电视桌面装起来"}
    with open(path, encoding="utf-8") as fh:
        conf = json.load(fh)
    apps = conf.get("apps")
    if not isinstance(apps, list):
        return {"ok": False, "error": "清单里没有 apps 数组"}
    hit = _find_app(apps, name, cmd_sub)
    if hit is None:
        return {"ok": False,
                "error": "清单里没有「%s」这块磁贴，先在面板添加这个应用"
                         % (name or cmd_sub)}
    if action == "register":
        hit["voice"] = decl
    else:
        hit.pop("voice", None)
    _atomic_write(path, conf)
    # 启动器读的是 0644 镜像（@appconf 是 700，桌面用户读不到）
    if os.path.abspath(path) != os.path.abspath(MIRROR):
        try:
            _atomic_write(MIRROR, conf)
        except OSError as exc:
            return {"ok": True, "name": hit.get("name"),
                    "note": "已写清单，镜像失败：%r" % (exc,)}
    return {"ok": True, "via": "file", "name": hit.get("name")}


def main():
    ap = argparse.ArgumentParser(description="登记电视桌面的语音能力声明")
    sub = ap.add_subparsers(dest="action", required=True)

    reg = sub.add_parser("register", help="登记/更新一个应用的语音能力")
    reg.add_argument("--name", default="", help="磁贴名字，必须与清单里一致")
    reg.add_argument("--cmd", default="",
                     help="按启动命令找磁贴（如 fn-hongguo-tv-run），磁贴被改过名也不会认错")
    reg.add_argument("--file", default="", help="声明 JSON 文件路径")
    reg.add_argument("--json", default="", help="声明 JSON 字符串")
    reg.add_argument("--direct", action="store_true",
                     help="面板不可用时直接改清单文件（默认也会自动回退）")

    rem = sub.add_parser("remove", help="撤掉一个应用的语音能力")
    rem.add_argument("--name", default="")
    rem.add_argument("--cmd", default="")
    rem.add_argument("--direct", action="store_true")

    lst = sub.add_parser("list", help="看当前已登记的语音能力")
    lst.add_argument("--json", action="store_true", help="直接打印原始条目")

    args = ap.parse_args()

    if args.action == "list":
        try:
            res = _post("/api/tv-voice", {"action": "list"})
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        except Exception as exc:                   # noqa: BLE001
            print("面板不可用：%r" % (exc,), file=sys.stderr)
            return 4

    if args.action == "remove":
        payload = {"action": "unregister", "name": args.name, "cmd": args.cmd}
        decl = None
    else:
        raw = args.json
        if args.file:
            with open(args.file, encoding="utf-8") as fh:
                raw = fh.read()
        if not raw.strip():
            print("要给 --file 或 --json（语音能力声明）", file=sys.stderr)
            return 2
        try:
            decl = json.loads(raw)
        except ValueError as exc:
            print("声明不是合法 JSON：%r" % (exc,), file=sys.stderr)
            return 2
        if not isinstance(decl, dict):
            print("声明必须是 JSON 对象", file=sys.stderr)
            return 2
        payload = {"action": "register", "name": args.name,
                   "cmd": args.cmd, "voice": decl}

    if not (args.name or args.cmd):
        print("--name 或 --cmd 至少给一个（用它找磁贴）", file=sys.stderr)
        return 2

    if not args.direct:
        try:
            res = _post("/api/tv-voice", payload)
            print(json.dumps(res, ensure_ascii=False))
            return 0 if res.get("ok") else 3
        except Exception as exc:                   # noqa: BLE001
            print("面板不可用（%r），退回直接改清单" % (exc,), file=sys.stderr)
    res = _direct("register" if args.action == "register" else "unregister",
                  args.name, args.cmd, decl)
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res.get("ok") else 3


if __name__ == "__main__":
    sys.exit(main())
