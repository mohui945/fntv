#!/usr/bin/env python3
"""语音问答的执行端：被启动器用 QProcess 拉起来，跑完输出一行 JSON。

为什么绕一趟面板而不是在启动器里直接发请求
------------------------------------------
AI 的接口地址和密钥存在面板的配置目录里（root 才读得到），TV 启动器跑在
mohui945。与其为它写一条 sudoers 提权，不如让启动器问已经在跑的面板——面板
本来就暴露了 /api/ai/chat，回环直连免密。

单独一个进程而不是在启动器里同步请求：一次问答要好几秒，压在 Qt 主线程上
桌面就卡住了。

用法：voice_ai.py "<问题>"
输出：{"ok": true, "text": "...", "meta": {...}}
"""
import json
import os
import sys
import urllib.error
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



MANIFESTS = ("/var/apps/fnos-desktop/manifest",
             "/var/apps/fnos-desktop/target/manifest",
             "/usr/local/apps/@appconf/fnos-desktop/manifest")
DEFAULT_PORT = C_PORTS.PANEL


def panel_port():
    for path in MANIFESTS:
        try:
            with open(path, encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    if line.strip().startswith("service_port"):
                        val = line.split("=", 1)[-1].strip()
                        if val.isdigit():
                            return int(val)
        except OSError:
            continue
    try:
        return int(os.environ.get("FNOS_TV_PANEL_PORT") or DEFAULT_PORT)
    except ValueError:
        return DEFAULT_PORT


def emit(ok, text, meta=None):
    print(json.dumps({"ok": bool(ok), "text": text or "", "meta": meta or {}},
                     ensure_ascii=False), flush=True)


def main():
    args = sys.argv[1:]
    route = False
    context = ""
    if args[:1] == ["--route"]:
        # 二次识别：桌面没解析出动作的句子，交给模型判断「给指令」还是「回答」
        route = True
        args = args[1:]
        if args[:1] == ["--context"] and len(args) >= 2:
            context = args[1].strip()[:24]
            args = args[2:]
    prompt = " ".join(args).strip()
    if not prompt:
        emit(False, "问题是空的")
        return 0
    url = "http://127.0.0.1:%d/api/ai/chat" % panel_port()
    payload = {"q": prompt}
    if route:
        payload["route"] = 1
        if context:
            payload["context"] = context
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json; charset=utf-8"}
    # 本机回环不再是「只认 IP」：面板还要 X-FNTV-Local 口令，见 local_auth.py。
    try:
        import local_auth
        headers.update(local_auth.headers())
    except Exception:                                  # noqa: BLE001
        pass
    req = urllib.request.Request(url, data=body, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            data = json.loads((resp.read() or b"{}").decode("utf-8", "ignore"))
    except urllib.error.HTTPError as exc:
        # 401 说明面板设了访问密码、且回环放行没生效（老版本面板）
        if exc.code == 401:
            emit(False, "面板开了访问密码，这个版本还不支持本机免密问答，请升级桌面应用。")
        else:
            emit(False, "面板返回 %s" % exc.code)
        return 0
    except urllib.error.URLError as exc:
        emit(False, "连不上桌面面板（%s），面板服务可能没在跑。" % (exc.reason,))
        return 0
    except (OSError, ValueError) as exc:
        emit(False, "调用面板失败：%r" % (exc,))
        return 0
    if data.get("route"):
        payload = data.get("route") or {}
        print(json.dumps({"ok": bool(data.get("ok")),
                          "text": payload.get("text") or "",
                          "route": payload,
                          "meta": data.get("meta") or {}},
                         ensure_ascii=False), flush=True)
        return 0
    if data.get("ok") and data.get("answer"):
        emit(True, str(data["answer"]), data.get("meta") or {})
    else:
        emit(False, str(data.get("error") or data.get("answer") or "没有回答"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
