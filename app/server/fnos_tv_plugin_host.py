#!/usr/bin/env python3
"""插件进程宿主：一个插件一个子进程，stdio 一行一条 JSON 说话。

为什么不用端口/HTTP：电视桌面上起一个 HTTP 服务就要管鉴权、管端口冲突、管
CSRF；而 stdio 天生只属于启动它的那个桌面进程，插件挂了也不会留下半开端口。

线程模型（Qt 主线程绝不阻塞）：
    UI 线程   ── 只读 snapshot()/version()，只投递 action/config
    worker    ── 每个插件一条，负责 hello/render/退避/suspend/回收
    reader    ── 每个插件一条，只做 readline → inbox

真机纪律（J3455，4K）：
    * 首帧不等插件：启动即返回，payload 到了 UI 自己发现 version 变了再重绘。
    * hello 2s、render 800ms 超时；连续 3 次超时退避 5/15/60 秒。
    * 首页不可见 60s 发 suspend、10 分钟杀进程；回来再起，先画磁盘缓存。
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
import time

import fnos_tv_plugin as P

HELLO_TIMEOUT = 2.0
RENDER_TIMEOUT = 0.8
ACTION_TIMEOUT = 0.4
SUSPEND_AFTER = 60.0
KILL_AFTER = 600.0
BACKOFF = (5.0, 15.0, 60.0)
FAIL_LIMIT = 3


def _now():
    return time.monotonic()


def _dumps(obj):
    try:
        return json.dumps(obj, ensure_ascii=False)
    except (TypeError, ValueError):
        return "{}"


class PluginWorker(object):
    """一个插件的进程 + 两条线程。任何异常都收敛成 status/error，不往外抛。"""

    def __init__(self, entry, cache_dir="", log_dir="", python="",
                 on_update=None):
        self.entry = entry or {}
        self.manifest = self.entry.get("manifest") or {}
        self.pid = str(self.entry.get("id") or "")
        # 注册表里的版本号：宿主用它判断「同一 id 换了版本」要不要重起进程
        self.plugin_version = str(self.entry.get("version")
                                  or self.manifest.get("version") or "")
        self.cache_dir = cache_dir
        self.log_dir = log_dir
        self.python = python
        self.on_update = on_update        # 线程安全：只被 worker 调，UI 侧自己加锁
        self.lock = threading.Lock()
        self.payload = self._load_cache()
        self.status = "idle"              # idle/starting/ready/error/asleep
        self.error = ""
        self.updated = float(self.payload.get("_ts") or 0) if isinstance(
            self.payload, dict) else 0.0
        self.version = 1 if self.payload else 0
        self._visible = True
        self._started = 0.0
        self._last_visible = _now()
        self._cmd = queue.Queue()
        self._inbox = {}
        self._inbox_cv = threading.Condition()
        self._stop = threading.Event()
        self._proc = None
        self._seq = 0
        self._fails = 0
        self._next_try = 0.0
        self._thread = None
        self._reader = None
        self._log = None

    # ---- 缓存：开机首帧直接画上次的数据，不让用户看空卡
    def _cache_path(self):
        if not self.cache_dir:
            return ""
        return os.path.join(self.cache_dir, "%s.json" % self.pid)

    def _load_cache(self):
        p = self._cache_path()
        if not p:
            return {}
        try:
            with open(p, encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_cache(self, payload):
        p = self._cache_path()
        if not p:
            return
        try:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            tmp = p + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False)
            os.replace(tmp, p)
        except OSError:
            pass

    # ---- 对外（UI 线程调用，全部无阻塞）
    def snapshot(self):
        with self.lock:
            return {"id": self.pid, "status": self.status, "error": self.error,
                    "payload": self.payload, "updated": self.updated,
                    "version": self.version, "name": self.manifest.get("name")}

    def set_visible(self, visible):
        self._visible = bool(visible)
        if visible:
            self._last_visible = _now()

    def action(self, name):
        self._cmd.put(("action", {"action": name}))

    def set_config(self, cfg):
        self._cmd.put(("config", {"config": cfg}))

    def refresh(self):
        self._cmd.put(("render", {}))

    # ---- 生命周期
    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="plugin-%s" % self.pid, daemon=True)
        self._thread.start()

    def stop(self, timeout=3.0):
        self._stop.set()
        self._cmd.put(("stop", {}))
        th = self._thread
        if th and th.is_alive():
            th.join(timeout)

    # ---- 以下只在 worker 线程里跑
    def _log_line(self, text):
        if not self.log_dir:
            return
        try:
            os.makedirs(self.log_dir, exist_ok=True)
            path = os.path.join(self.log_dir, "%s.log" % self.pid)
            if os.path.exists(path) and os.path.getsize(path) > 512 * 1024:
                os.replace(path, path + ".1")
            with open(path, "a", encoding="utf-8") as fh:
                fh.write("%s %s\n" % (time.strftime("%m-%d %H:%M:%S"), text))
        except OSError:
            pass

    def _spawn(self):
        argv = P.entry_command(self.entry, self.python)
        if not argv:
            self._set_status("error", "插件目录里没有 main.py")
            return False
        env = dict(os.environ)
        # 不把桌面/面板的凭据递给插件：HOME 指到它自己的私有目录
        env["HOME"] = self.cache_dir or env.get("HOME", "/tmp")
        env["FNTV_PLUGIN"] = self.pid
        # 插件直接 `import fntv_plugin`：SDK 跟桌面一起部署在启动器同目录，
        # 随桌面升级而升级，第三方包不用自带一份（自带了也会优先加载它自己的）。
        sdk = os.path.dirname(os.path.abspath(__file__))
        env["PYTHONPATH"] = sdk + (os.pathsep + env["PYTHONPATH"]
                                   if env.get("PYTHONPATH") else "")
        env.pop("FNOS_TV_TOKEN", None)
        for k in list(env):
            if k.startswith("FNOS_TV_PANEL_"):
                env.pop(k, None)
        try:
            self._proc = subprocess.Popen(
                argv, cwd=os.path.dirname(argv[-1]), env=env,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, bufsize=0,
                start_new_session=True)
        except OSError as exc:
            self._set_status("error", "启动失败：%r" % (exc,))
            return False
        self._started = _now()
        self._reader = threading.Thread(
            target=self._read_loop, args=(self._proc,),
            name="plugin-%s-io" % self.pid, daemon=True)
        self._reader.start()
        self._log_line("start argv=%s" % " ".join(argv[-2:]))
        return True

    def _read_loop(self, proc):
        """只做 readline，解析与逻辑都在 worker 线程。"""
        try:
            for raw in iter(proc.stdout.readline, b""):
                if not raw:
                    break
                try:
                    msg = json.loads(raw.decode("utf-8", "replace"))
                except ValueError:
                    self._log_line("bad json: %r" % raw[:200])
                    continue
                if not isinstance(msg, dict):
                    continue
                mid = msg.get("id")
                with self._inbox_cv:
                    if mid is not None:
                        self._inbox[str(mid)] = msg
                    else:
                        self._notify(msg)
                    self._inbox_cv.notify_all()
        except (OSError, ValueError):
            pass
        with self._inbox_cv:
            self._inbox["__eof__"] = True
            self._inbox_cv.notify_all()

    def _notify(self, msg):
        method = str(msg.get("method") or "")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        if method == "tile.update":
            self._set_payload(params.get("payload"))
        elif method == "log":
            self._log_line("[%s] %s" % (params.get("level") or "info",
                                        str(params.get("msg"))[:400]))
        elif self.on_update is not None:
            try:
                self.on_update(self.pid, method, params)
            except Exception:          # noqa: BLE001 - 回调不许带崩插件线程
                pass

    def _send(self, method, params=None):
        proc = self._proc
        if proc is None or proc.poll() is not None:
            return None
        self._seq += 1
        mid = str(self._seq)
        line = _dumps({"id": int(mid), "method": method, "params": params or {}})
        try:
            proc.stdin.write(line.encode("utf-8") + b"\n")
            proc.stdin.flush()
        except (OSError, ValueError):
            return None
        return mid

    def _wait(self, mid, timeout):
        deadline = _now() + timeout
        with self._inbox_cv:
            while True:
                if mid in self._inbox:
                    return self._inbox.pop(mid)
                if self._inbox.pop("__eof__", False):
                    return None
                left = deadline - _now()
                if left <= 0:
                    return None
                self._inbox_cv.wait(min(left, 0.1))

    def _call(self, method, params=None, timeout=RENDER_TIMEOUT):
        mid = self._send(method, params)
        if mid is None:
            return None
        return self._wait(mid, timeout)

    def _set_status(self, status, error=""):
        with self.lock:
            self.status = status
            self.error = error

    def _set_payload(self, payload):
        if not isinstance(payload, dict):
            return
        payload = dict(payload)
        payload["_ts"] = time.time()
        with self.lock:
            self.payload = payload
            self.updated = payload["_ts"]
            self.version += 1
        self._save_cache(payload)
        if self.on_update is not None:
            try:
                self.on_update(self.pid, "payload", payload)
            except Exception:      # noqa: BLE001
                pass

    def _render(self, reason="timer"):
        resp = self._call("tile.render", {"reason": reason}, RENDER_TIMEOUT)
        if resp is None:
            self._fails += 1
            self._next_try = _now() + BACKOFF[min(self._fails - 1,
                                                  len(BACKOFF) - 1)]
            if self._fails >= FAIL_LIMIT:
                self._set_status("error", "插件无响应（%d 次）" % self._fails)
            return
        self._fails = 0
        self._next_try = 0.0
        result = resp.get("result")
        if isinstance(result, dict):
            self._set_payload(result)
            self._set_status("ready", "")
        else:
            err = resp.get("error") or {}
            self._set_status("error", str(err.get("message") or "插件报错")[:120])

    def _hello(self):
        g = self.entry.get("manifest") or {}
        params = {
            "api": P.PLUGIN_API,
            "host": os.environ.get("FNOS_TV_VERSION") or "2.6.0",
            "locale": "zh-CN",
            "data_dir": self.cache_dir,
            "config": self.entry.get("config") or {},
            "tile": {"span": (g.get("tile") or {}).get("span", 1)},
            "theme": {"fg": "#ffffff", "dim": "#9aa4ad",
                      "panel": "rgba(255,255,255,0.10)", "accent": "#4aa3ff"},
        }
        resp = self._call("hello", params, HELLO_TIMEOUT)
        if resp is None:
            self._set_status("error", "插件没有响应 hello")
            return False
        return True

    def _run(self):
        while not self._stop.is_set():
            if _now() < self._next_try:
                if self._stop.wait(min(1.0, self._next_try - _now())):
                    break
                if not self._visible:
                    self._last_visible = min(self._last_visible, _now() - 1)
                continue
            self._set_status("starting")
            if not self._spawn():
                break
            if not self._hello():
                self._kill()
                break
            self._set_status("ready")
            self._render("first")
            refresh = float((self.manifest.get("tile") or {}).get("refresh") or 600)
            next_render = _now() + refresh
            suspended = False
            while not self._stop.is_set():
                proc = self._proc
                if proc is None or proc.poll() is not None:
                    code = proc.returncode if proc else None
                    self._log_line("exited code=%r" % (code,))
                    self._set_status("error", "插件退出了（%r）" % (code,))
                    break
                try:
                    cmd, params = self._cmd.get(timeout=0.25)
                except queue.Empty:
                    cmd, params = "", {}
                if cmd == "stop":
                    self._shutdown()
                    return
                if cmd == "action":
                    self._call("tile.action", params, ACTION_TIMEOUT)
                    continue
                if cmd == "config":
                    self._call("config.set", params, ACTION_TIMEOUT)
                    self._render("config")
                    continue
                if cmd == "render":
                    self._render("manual")
                    next_render = _now() + refresh
                    continue

                if not self._visible:
                    idle = _now() - self._last_visible
                    if idle > SUSPEND_AFTER and not suspended:
                        self._call("suspend", {}, ACTION_TIMEOUT)
                        suspended = True
                    if idle > KILL_AFTER:
                        self._log_line("idle %.0fs, retiring" % idle)
                        self._shutdown()
                        self._set_status("asleep")
                        return
                    continue
                suspended = False
                self._last_visible = _now()
                if _now() >= next_render and not self._fails:
                    self._render("timer")
                    next_render = _now() + refresh
            # 进程没了：等一会儿再拉起，不空转
            if self._stop.is_set():
                break
            if self._stop.wait(BACKOFF[0]):
                break
        self._kill()

    def _shutdown(self):
        try:
            self._call("shutdown", {}, 0.3)
        except Exception:      # noqa: BLE001
            pass
        self._kill()

    def _kill(self):
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
        except OSError:
            pass
        for fh in (proc.stdin, proc.stdout, proc.stderr):
            try:
                if fh:
                    fh.close()
            except OSError:
                pass


class PluginHost(object):
    """所有插件的总入口。启动器只跟这个对象打交道。"""

    def __init__(self, entries=None, cache_dir="", log_dir="", python="",
                 on_event=None):
        self.cache_dir = cache_dir
        self.log_dir = log_dir
        self.python = python
        self.on_event = on_event
        self.workers = {}
        self._visible = True
        self._lock = threading.Lock()
        for ent in entries or []:
            self.add(ent)

    def add(self, entry):
        pid = str((entry or {}).get("id") or "")
        if not pid:
            return None
        with self._lock:
            if pid in self.workers:
                return self.workers[pid]
            w = PluginWorker(entry, cache_dir=self.cache_dir,
                             log_dir=self.log_dir, python=self.python,
                             on_update=self._on_worker_event)
            self.workers[pid] = w
        w.set_visible(self._visible)
        if self._visible:
            w.start()           # 桌面本来就在前台：新装的插件立即起
        return w

    def _on_worker_event(self, pid, kind, params):
        if self.on_event is not None:
            try:
                self.on_event(pid, kind, params)
            except Exception:      # noqa: BLE001
                pass

    def start(self, only_visible=None):
        """只拉起需要渲染的插件：一只都没有就什么都不做（不多开线程）。"""
        for pid, w in list(self.workers.items()):
            if only_visible is not None and pid not in only_visible:
                continue
            w.start()

    def stop(self):
        for w in list(self.workers.values()):
            w.stop()

    def sync(self, entries):
        """按注册表对齐：新增的加上、删掉的停干净。

        面板装/卸插件只改 plugins.json，启动器 3 秒内读到这里就能对齐，
        不需要重启桌面，也不会留下孤儿进程。
        """
        want = {}
        for ent in entries or []:
            pid = str((ent or {}).get("id") or "")
            if pid:
                want[pid] = ent
        for pid in list(self.workers):
            if pid not in want:
                w = self.workers.pop(pid)
                w.stop()
        for pid, ent in want.items():
            cur = self.workers.get(pid)
            # 面板升级插件只换目录（1.1.1 → 1.2.0），不换 id。只按 id 判断的话
            # 桌面会一直跑旧进程，磁贴停在旧数据上（2.6.3 真机踩到）。
            if cur is not None:
                want_ver = str((ent or {}).get("version") or "")
                if want_ver and str(getattr(cur, "plugin_version", want_ver)) == want_ver:
                    continue
                w = self.workers.pop(pid)
                w.stop()
            w = self.add(ent)
            if w is not None and self._visible:
                w.start()

    def set_visible(self, visible):
        visible = bool(visible)
        if visible == self._visible:
            return          # 每秒都会调一次，状态没变就别惊动子进程
        self._visible = visible
        for w in list(self.workers.values()):
            w.set_visible(visible)
        if visible:
            self.start()

    def snapshot(self, pid):
        w = self.workers.get(pid)
        return w.snapshot() if w else {"status": "missing"}

    def payload(self, pid):
        w = self.workers.get(pid)
        if not w:
            return {}
        with w.lock:
            return w.payload

    def version(self, pid):
        w = self.workers.get(pid)
        return w.version if w else 0

    def action(self, pid, name="ok"):
        w = self.workers.get(pid)
        if w:
            w.action(name)

    def set_config(self, pid, cfg):
        w = self.workers.get(pid)
        if w:
            w.set_config(cfg)

    def refresh(self, pid=""):
        targets = [self.workers.get(pid)] if pid else list(self.workers.values())
        for w in targets:
            if w:
                w.refresh()
