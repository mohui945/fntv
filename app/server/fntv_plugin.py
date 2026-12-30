#!/usr/bin/env python3
"""飞牛 TV 桌面插件 SDK（单文件，只用标准库）。

插件作者只需要写这么多：

    from fntv_plugin import Plugin

    p = Plugin()

    @p.tile
    def tile(ctx):
        return {"blocks": [
            {"type": "text",  "text": "客厅", "pos": [0, 0, 10, 2], "style": "caption"},
            {"type": "value", "value": "24", "unit": "°C", "pos": [0, 2, 10, 5]},
        ]}

    p.run()

协议是「一行一条 JSON」：桌面往 stdin 写请求（带 id），插件往 stdout 回结果；
插件也可以随时发通知（tile.update / toast / speak / log），不带 id。

不想用 SDK 也能写：只要能读 stdin、写 stdout，按 docs/plugin-api.md 的格式收发即可。
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
import traceback

__all__ = ["Plugin", "Ctx", "main"]

_lock = threading.Lock()

# 与宿主 fnos_tv_plugin_host.MAX_PAYLOAD_BYTES 对齐（审计 FNTV-14）。
# 宿主那边超限是整条丢弃——磁贴会一直停在旧数据上，插件侧却毫无反馈。
# 所以 SDK 先自己拦一次，把"哪条消息、多大"写进 stderr（日志里有）。
MAX_MESSAGE_BYTES = 256 * 1024


def _write(obj):
    line = json.dumps(obj, ensure_ascii=False)
    data = line.encode("utf-8")
    if len(data) > MAX_MESSAGE_BYTES:
        what = obj.get("method") or "响应 #%s" % obj.get("id")
        sys.stderr.write("[sdk] %s 有 %dKB，超过上限 %dKB，已丢弃\n"
                         % (what, len(data) // 1024,
                            MAX_MESSAGE_BYTES // 1024))
        sys.stderr.flush()
        if "id" not in obj:
            return
        # 是响应就必须回一条，否则宿主只能等到超时（render 超时还会退避重试）
        obj = {"id": obj.get("id"),
               "error": {"code": "payload_too_large",
                         "message": "数据超过 %dKB" % (MAX_MESSAGE_BYTES // 1024)}}
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    with _lock:
        try:
            sys.stdout.write(data.decode("utf-8") + "\n")
            sys.stdout.flush()
        except (OSError, ValueError):
            pass


class Ctx(object):
    """桌面告诉插件的那点上下文：屏幕尺寸、主题、配置、可写目录。"""

    def __init__(self):
        self.screen = {}
        self.tile = {}
        self.theme = {}
        self.locale = "zh-CN"
        self.data_dir = ""
        self.config = {}
        self.host = ""

    def update(self, params):
        if not isinstance(params, dict):
            return
        self.screen = params.get("screen") or self.screen
        self.tile = params.get("tile") or self.tile
        self.theme = params.get("theme") or self.theme
        self.locale = params.get("locale") or self.locale
        self.data_dir = params.get("data_dir") or self.data_dir
        self.host = params.get("host") or self.host
        cfg = params.get("config")
        if isinstance(cfg, dict):
            self.config = cfg

    def get(self, key, default=None):
        return (self.config or {}).get(key, default)

    @property
    def unit(self):
        try:
            return float((self.screen or {}).get("unit") or 0)
        except (TypeError, ValueError):
            return 0.0

    def path(self, *parts):
        """插件私有目录里的文件路径（HOME 也指在这里）。"""
        base = self.data_dir or os.path.expanduser("~")
        return os.path.join(base, *parts)


class Plugin(object):
    def __init__(self, name="", api=1):
        self.name = name or os.path.basename(os.getcwd())
        self.api = api
        self.ctx = Ctx()
        self._tile = None
        self._actions = {}
        self._timers = []
        self._threads = []
        self._stop = threading.Event()
        # 首页切走超过 60 秒宿主会发 suspend，回来再发 resume。
        # 必须用独立的暂停事件：之前直接 set(_stop) 会让 every() 线程永久退出，
        # resume 清掉事件也救不回来，磁贴从此停在旧数据上。
        self._suspended = threading.Event()
        self._last = {}

    # ---- 注册
    def tile(self, fn):
        """磁贴渲染函数：fn(ctx) -> payload（dict）。"""
        self._tile = fn
        return fn

    def on(self, action):
        """某个按键动作（ok/menu/left/right/up/down）单独处理。"""
        def deco(fn):
            self._actions[str(action)] = fn
            return fn
        return deco

    def every(self, seconds, fn):
        """定时任务：fn(ctx) 返回 payload 就推给桌面，返回 None 就只做自己的事。"""
        self._timers.append((max(1.0, float(seconds)), fn))
        return fn

    # ---- 主动通知
    def push(self, payload):
        """把最新的磁贴数据推给桌面。

        桌面侧做了合并：1 秒内的多次 push 只留最后一份，所以 every(1) 里
        每秒 push 是安全的；但别推超大对象（上限 256KB，超了整条丢）。
        """
        if not isinstance(payload, dict):
            return
        self._last = payload
        _write({"method": "tile.update", "params": {"payload": payload}})

    # ---- 宠物（kind=pet 的插件才用得上）
    def pet_def(self, frames):
        """把每个姿势的帧一次性交给桌面：{"idle": ["<base64 png>", ...]}。

        只发一次，桌面缓存在内存里（不落盘，也不进 plugins.json）。桌面按
        姿势名播帧、按时长插值，插件不用管插值。
        """
        if isinstance(frames, dict):
            _write({"method": "pet.def", "params": {"frames": frames}})

    def pet_state(self, state, to=None, flip=None):
        """我现在要干嘛：state = idle/sit/walk/sleep（姿势名由你的帧决定）。

        to=[x, y] 是首页内的 0..1 比例（宠物中心点），给了就会走过去；
        到了自动切回 idle。flip=True 朝左画（素材默认朝右）。
        """
        params = {"state": str(state)}
        if isinstance(to, (list, tuple)) and len(to) == 2:
            params["to"] = [float(to[0]), float(to[1])]
        if flip is not None:
            params["flip"] = bool(flip)
        _write({"method": "pet.state", "params": params})

    def toast(self, text, ms=1600):
        _write({"method": "toast", "params": {"text": str(text)[:60], "ms": int(ms)}})

    def speak(self, text):
        _write({"method": "speak", "params": {"text": str(text)[:200]}})

    def open(self, page):
        _write({"method": "open", "params": {"page": str(page)}})

    def log(self, msg, level="info"):
        _write({"method": "log", "params": {"level": level, "msg": str(msg)[:400]}})

    # ---- 运行时
    def _render(self):
        if self._tile is None:
            return self._last or {}
        try:
            payload = self._tile(self.ctx)
        except Exception as exc:                    # noqa: BLE001
            self.log("tile handler failed: %r" % (exc,), "error")
            traceback.print_exc(file=sys.stderr)
            return {"blocks": [{"type": "text", "text": "插件出错",
                                "pos": [0, 0, 10, 4], "style": "warn"}]}
        if isinstance(payload, dict):
            self._last = payload
            return payload
        return self._last or {}

    def _start_timers(self):
        for seconds, fn in self._timers:
            def loop(fn=fn, seconds=seconds):
                while not self._stop.is_set():
                    if self._stop.wait(seconds):
                        break
                    # 暂停期间到点了也不采样；恢复后从下一拍继续。
                    if self._suspended.is_set():
                        continue
                    try:
                        out = fn(self.ctx)
                    except Exception as exc:        # noqa: BLE001
                        self.log("timer failed: %r" % (exc,), "error")
                        continue
                    if isinstance(out, dict):
                        self.push(out)
            th = threading.Thread(target=loop, daemon=True)
            th.start()
            self._threads.append(th)

    def suspend(self):
        """暂停定时采样（首页切走时不跑定时器，但保留线程/进程）。"""
        self._suspended.set()

    def resume(self):
        """恢复定时采样。"""
        self._suspended.clear()

    def run(self):
        self._start_timers()
        for raw in iter(sys.stdin.readline, ""):
            raw = raw.strip()
            if not raw:
                continue
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue
            mid = msg.get("id")
            method = str(msg.get("method") or "")
            params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
            if method == "hello":
                self.ctx.update(params)
                _write({"id": mid, "result": {"ok": True, "name": self.name,
                                              "api": self.api}})
            elif method == "tile.render":
                _write({"id": mid, "result": self._render()})
            elif method == "tile.action":
                action = str(params.get("action") or "ok")
                fn = self._actions.get(action)
                if fn is not None:
                    try:
                        out = fn(self.ctx)
                    except Exception as exc:        # noqa: BLE001
                        self.log("action %s failed: %r" % (action, exc), "error")
                        out = None
                    if isinstance(out, dict):
                        self.push(out)
                _write({"id": mid, "result": {"ok": True}})
            elif method == "config.set":
                cfg = params.get("config")
                if isinstance(cfg, dict):
                    self.ctx.config = cfg
                _write({"id": mid, "result": {"ok": True}})
            elif method == "suspend":
                self.suspend()
                _write({"id": mid, "result": {"ok": True}})
            elif method == "resume":
                self.resume()
                _write({"id": mid, "result": {"ok": True}})
            elif method == "shutdown":
                _write({"id": mid, "result": {"ok": True}})
                break
            else:
                _write({"id": mid, "error": {"code": "unknown_method",
                                             "message": method}})
        self._stop.set()
        return 0


def main(plugin=None):
    (plugin or Plugin()).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
