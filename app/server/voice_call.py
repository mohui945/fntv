#!/usr/bin/env python3
"""语音落地调用器：把一条请求推给应用自己的 socket / HTTP 接口，回一行 JSON。

为什么单独一个进程：应用（音乐、影视）的一条搜索要几秒到二十几秒，桌面主线程
等不起（遥控器会卡住）。启动器用 QProcess 异步起这个脚本，只读最后一行的
`{"ok":..,"title":..,"reason":..}`，和 music_voice.py 的用法一致。

用法：
    fnos-tv-voice-call --socket /tmp/x-1000.sock --payload '{"search":"赵传"}'
    fnos-tv-voice-call --http http://127.0.0.1:18632/api/voice/search \
        --payload '{"q":"赵传"}' --timeout 4

退出码：0 成功；3 失败（连不上 / 没回包 / 应用回了 ok=false）。
"""
from __future__ import annotations

import argparse
import json
import socket
import sys
import urllib.request


def _emit(ok, title="", reason=""):
    print(json.dumps({"ok": bool(ok), "title": title, "reason": reason},
                     ensure_ascii=False), flush=True)


def call_socket(path, payload, timeout):
    body = (json.dumps(payload, ensure_ascii=False) + "\n").encode()
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(timeout)
        s.connect(path)
    except OSError as exc:
        return False, "", "连不上 %s：%r" % (path, exc)
    try:
        s.sendall(body)
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(4096)
            if not chunk:
                break
            buf += chunk
    except OSError as exc:
        return False, "", "发不进去：%r" % (exc,)
    finally:
        try:
            s.close()
        except OSError:
            pass
    if not buf.strip():
        return False, "", "应用没回包"
    try:
        res = json.loads(buf.decode("utf-8", "replace").strip().splitlines()[-1])
    except (ValueError, IndexError):
        return False, "", "应用回了个看不懂的结果"
    if not isinstance(res, dict):
        return False, "", "应用回了个看不懂的结果"
    return bool(res.get("ok")), str(res.get("title") or ""), str(res.get("reason") or "")


def call_http(url, payload, timeout, method="POST"):
    data = None
    headers = {"Accept": "application/json"}
    if method == "GET":
        from urllib.parse import urlencode
        sep = "&" if "?" in url else "?"
        url = url + (sep + urlencode(payload) if payload else "")
    else:
        data = json.dumps(payload, ensure_ascii=False).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except Exception as exc:                       # noqa: BLE001 - 什么错都只报一句
        return False, "", "请求失败：%r" % (exc,)
    try:
        res = json.loads(raw.decode("utf-8", "replace") or "{}")
    except ValueError:
        return False, "", "应用回了个看不懂的结果"
    if not isinstance(res, dict):
        return False, "", "应用回了个看不懂的结果"
    return bool(res.get("ok")), str(res.get("title") or ""), str(res.get("reason") or "")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--socket", default="")
    ap.add_argument("--http", default="")
    ap.add_argument("--method", default="POST")
    ap.add_argument("--payload", default="{}")
    ap.add_argument("--timeout", type=float, default=3.0)
    args = ap.parse_args()
    try:
        payload = json.loads(args.payload or "{}")
    except ValueError:
        _emit(False, reason="payload 不是合法 JSON")
        return 3
    if not isinstance(payload, dict):
        _emit(False, reason="payload 必须是对象")
        return 3
    if args.socket:
        ok, title, reason = call_socket(args.socket, payload, args.timeout)
    elif args.http:
        ok, title, reason = call_http(args.http, payload, args.timeout, args.method)
    else:
        _emit(False, reason="没有可用的落地方式")
        return 3
    _emit(ok, title, reason)
    return 0 if ok else 3


if __name__ == "__main__":
    sys.exit(main())
