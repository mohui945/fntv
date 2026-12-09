#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""极简 CDP 客户端：只用标准库，直接在目标机跑（127.0.0.1:9333）。

为什么要它：QtWebEngine 的渲染进程带着 --remote-debugging-port=9333，是唯一能
看到「页面到底卡在哪」的通道。但目标机上没有 websocket-client，本机又因为 sshd
禁止 TCP 转发连不进去，所以这里手写最小的 WebSocket 帧实现。

用法：
    python3 cdp.py 'document.title'
    python3 cdp.py --listen 5      # 收 5 秒 console/异常事件
"""
import base64
import json
import os
import socket
import struct
import sys
import time
import urllib.request


def targets(port=9333):
    with urllib.request.urlopen("http://127.0.0.1:%d/json" % port, timeout=5) as fh:
        return json.loads(fh.read().decode("utf-8"))


def _recv_exact(sk, n):
    buf = b""
    while len(buf) < n:
        chunk = sk.recv(n - len(buf))
        if not chunk:
            raise EOFError("socket closed")
        buf += chunk
    return buf


def _send_frame(sk, payload):
    """客户端 → 服务端：必须加掩码。"""
    data = payload.encode("utf-8")
    header = bytearray([0x81])
    n = len(data)
    if n < 126:
        header.append(0x80 | n)
    elif n < 65536:
        header.append(0x80 | 126)
        header += struct.pack(">H", n)
    else:
        header.append(0x80 | 127)
        header += struct.pack(">Q", n)
    mask = os.urandom(4)
    header += mask
    masked = bytearray(b ^ mask[i % 4] for i, b in enumerate(data))
    sk.sendall(bytes(header) + bytes(masked))


def _read_frame(sk):
    b1, b2 = _recv_exact(sk, 2)
    opcode = b1 & 0x0F
    masked = b2 & 0x80
    ln = b2 & 0x7F
    if ln == 126:
        ln = struct.unpack(">H", _recv_exact(sk, 2))[0]
    elif ln == 127:
        ln = struct.unpack(">Q", _recv_exact(sk, 8))[0]
    mask = _recv_exact(sk, 4) if masked else None
    payload = _recv_exact(sk, ln) if ln else b""
    if mask:
        payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    return opcode, payload.decode("utf-8", "replace")


class CDP(object):
    def __init__(self, url):
        path = url.split("9333", 1)[1]
        self.sk = socket.create_connection(("127.0.0.1", 9333), timeout=10)
        key = base64.b64encode(os.urandom(16)).decode()
        req = ("GET %s HTTP/1.1\r\nHost: 127.0.0.1:9333\r\nUpgrade: websocket\r\n"
               "Connection: Upgrade\r\nSec-WebSocket-Key: %s\r\n"
               "Sec-WebSocket-Version: 13\r\n\r\n" % (path, key))
        self.sk.sendall(req.encode())
        # 吃完握手响应头
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sk.recv(4096)
            if not chunk:
                raise EOFError("handshake closed")
            buf += chunk
        self._id = 0

    def call(self, method, params=None, timeout=15):
        self._id += 1
        mid = self._id
        _send_frame(self.sk, json.dumps({"id": mid, "method": method,
                                         "params": params or {}}))
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.sk.settimeout(max(0.5, deadline - time.time()))
            try:
                opcode, payload = _read_frame(self.sk)
            except (socket.timeout, EOFError):
                break
            if opcode != 1:
                continue
            msg = json.loads(payload)
            if msg.get("id") == mid:
                return msg
        return {"error": "timeout"}

    def drain(self, seconds):
        out = []
        end = time.time() + seconds
        while time.time() < end:
            self.sk.settimeout(max(0.2, end - time.time()))
            try:
                opcode, payload = _read_frame(self.sk)
            except (socket.timeout, EOFError):
                break
            if opcode == 1:
                out.append(payload)
        return out


def main():
    args = sys.argv[1:]
    ts = targets()
    page = [t for t in ts if t.get("type") == "page"]
    if not page:
        print("没有 page 目标")
        return 1
    cdp = CDP(page[0]["webSocketDebuggerUrl"])
    if args and args[0] == "--listen":
        cdp.call("Runtime.enable")
        cdp.call("Log.enable")
        for raw in cdp.drain(float(args[1]) if len(args) > 1 else 5.0):
            msg = json.loads(raw)
            meth = msg.get("method", "")
            if meth in ("Runtime.consoleAPICalled", "Runtime.exceptionThrown",
                        "Log.entryAdded"):
                print(meth, json.dumps(msg.get("params"), ensure_ascii=False)[:600])
        return 0
    expr = args[0] if args else "1+1"
    r = cdp.call("Runtime.evaluate", {"expression": expr, "returnByValue": True,
                                      "awaitPromise": True})
    res = r.get("result", {}).get("result", {})
    if "value" in res:
        print(json.dumps(res["value"], ensure_ascii=False, indent=1)
              if not isinstance(res["value"], str) else res["value"])
    else:
        print(json.dumps(r, ensure_ascii=False)[:800])
    return 0


if __name__ == "__main__":
    sys.exit(main())
