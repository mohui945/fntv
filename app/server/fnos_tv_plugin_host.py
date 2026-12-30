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

# ---- 协议侧硬约束（审计 FNTV-13 / FNTV-14，2026-12-11）
# 插件是第三方代码，所以每条入向消息都要先过尺寸与
# 归属两道门，不能因为它"看起来像协议"就直接信。
# （进程侧的隔离见下面的 sandbox_argv：2.7.35 起插件跑在 bwrap 里。）
# 2.7.83 起拿不到 bwrap 就**拒绝运行**插件（fail-closed），不再退回直跑。
MAX_LINE_BYTES = 1024 * 1024        # 单行上限：libc 读不出这么长的行一定是坏的
MAX_INBOX = 256                     # 等待认领的响应上限（正常只有一个在途请求）
MAX_PAYLOAD_BYTES = 256 * 1024      # 一次磁贴数据的上限，超过整条丢弃
PAYLOAD_MIN_INTERVAL = 1.0          # push 合并窗口：窗口内只留最新的一份
CACHE_MIN_INTERVAL = 1.0            # 落盘合并窗口：高频 push 不许 1:1 打到磁盘


def _now():
    return time.monotonic()


def _dumps(obj):
    try:
        return json.dumps(obj, ensure_ascii=False)
    except (TypeError, ValueError):
        return "{}"


# ---- 插件沙箱（审计 FNTV-16，2026-12-11）
# 插件是第三方代码，跑起来就是桌面用户的身份。同 uid 能读 WebEngine 的
# profile（里面存着面板登录 cookie，而面板以 root 跑）、~/.ssh、
# ~/.git-credentials，还能免密打回环 /api。bwrap 把它关进一个只读系统目录：
# 家目录、数据卷、/var、/run 全部换成空 tmpfs，/proc 自己一套（既看不到桌面
# 进程，也就读不到它的 environ），只留插件代码（只读）和自己那份数据目录
# （可写）。2.7.83 起拿不到 bwrap 就拒绝运行插件，见下面的 SANDBOX_UNAVAILABLE_MSG。
SANDBOX_BIN = "/usr/bin/bwrap"


def _sandbox_bin():
    vendor = os.environ.get("FNOS_TV_VENDOR")
    if vendor:
        cand = os.path.join(vendor, "bin", "bwrap")
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return SANDBOX_BIN
SANDBOX_EMPTY = ("/home", "/root", "/tmp", "/run", "/var",
                 "/vol1", "/vol2", "/vol3", "/vol4", "/media", "/mnt",
                 "/opt", "/srv", "/boot")
_SANDBOX_OK = None

# 2.7.83 起：拿不到沙箱就**不跑**插件（原来退回直跑，等于把 ~/.ssh、
# WebEngine profile 里的面板 cookie 交给第三方代码）。面板同样按此判断，
# 在插件页写明原因并拒绝启用。
SANDBOX_UNAVAILABLE_MSG = ("这台机器不支持插件隔离（bwrap 不可用），"
                           "插件已拒绝运行")


def sandbox_supported():
    """这台机器能不能起 bwrap（非特权 userns + 动态链接器齐全）。结果缓存。"""
    global _SANDBOX_OK
    if _SANDBOX_OK is not None:
        return _SANDBOX_OK
    ok = False
    bin_path = _sandbox_bin()
    if os.path.isfile(bin_path) and os.access(bin_path, os.X_OK):
        argv = [bin_path, "--ro-bind", "/usr", "/usr",
                "--ro-bind-try", "/lib", "/lib",
                "--ro-bind-try", "/lib64", "/lib64",
                "--ro-bind-try", "/bin", "/bin"]
        true_bin = "/usr/bin/true" if os.path.isfile("/usr/bin/true") else "/bin/true"
        try:
            r = subprocess.run(argv + [true_bin], stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=5)
            ok = r.returncode == 0
        except (OSError, subprocess.SubprocessError):
            ok = False
    _SANDBOX_OK = ok
    return ok


def sandbox_argv(argv, plugin_root, data_dir, sdk_dir=""):
    """把插件启动命令包进 bwrap。用不了沙箱（或参数不成立）返回 None。"""
    if not argv or not sandbox_supported():
        return None
    try:
        os.makedirs(data_dir, exist_ok=True)
    except OSError:
        return None
    args = [_sandbox_bin(), "--die-with-parent", "--new-session",
            "--unshare-pid", "--unshare-ipc", "--unshare-uts",
            "--unshare-cgroup", "--proc", "/proc", "--dev", "/dev",
            "--ro-bind", "/usr", "/usr",
            "--ro-bind-try", "/lib", "/lib",
            "--ro-bind-try", "/lib64", "/lib64",
            "--ro-bind-try", "/bin", "/bin",
            "--ro-bind-try", "/sbin", "/sbin",
            "--ro-bind", "/etc", "/etc",
            "--ro-bind-try", "/sys", "/sys"]
    for d in SANDBOX_EMPTY:
        if os.path.isdir(d):
            args += ["--tmpfs", d]
    # /etc/resolv.conf 在 fnOS 上是指向 /run/resolvconf 的符号链接，
    # /run 被清空后它就成了悬空链接，DNS 直接失败（实测 gaierror -3）。
    for d in ("/run/resolvconf", "/run/systemd/resolve"):
        if os.path.isdir(d):
            args += ["--ro-bind", d, d]
    if plugin_root and os.path.isdir(plugin_root):
        args += ["--ro-bind", plugin_root, plugin_root]
    # SDK 目录（fntv_plugin.py）跟着桌面部署。装好的应用在 /usr 下，已被上面
    # 整块挂进来；开发态跑 /vol2 里的源码时得单独挂，否则插件 import 不到。
    if sdk_dir and os.path.isdir(sdk_dir) and not sdk_dir.startswith("/usr"):
        args += ["--ro-bind", sdk_dir, sdk_dir]
    args += ["--bind", data_dir, data_dir]
    args += ["--"] + list(argv)
    return args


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
        self._pending = set()        # 已经发出去、正在等回复的 id（FNTV-13）
        self._inbox_cv = threading.Condition()
        self._dropped = 0            # 丢掉多少条不合规的入向消息（只用于日志）
        self._last_payload_at = 0.0  # 上一次真正推给 UI 的时刻（FNTV-14）
        self._pending_payload = None
        self._latest_cache = {}      # 最近一份该落盘的 payload
        self._last_cache_at = 0.0
        self._cache_dirty = False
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

    def _save_cache(self, payload, force=False):
        """把 payload 落到磁盘缓存。

        审计 FNTV-14：以前每次 tile.update 都同步写一遍盘，插件在 every(1)
        里 push 就是 1 秒一次全量 JSON 落盘。现在给写盘加合并窗口：窗口内
        只记"欠一次"，由 worker 循环补写（退出前 force 一次，不丢最后状态）。
        """
        p = self._cache_path()
        if not p:
            return
        now = _now()
        with self.lock:
            self._latest_cache = payload
            if not force and now - self._last_cache_at < CACHE_MIN_INTERVAL:
                self._cache_dirty = True
                return
            self._last_cache_at = now
            self._cache_dirty = False
        self._write_cache(p, payload)

    def _write_cache(self, p, payload):
        try:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            tmp = p + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False)
            os.replace(tmp, p)
        except OSError:
            pass

    def _flush_cache(self):
        """把合并窗口里欠下的那次落盘补上（worker 循环每轮问一次）。"""
        with self.lock:
            if not self._cache_dirty:
                return
            if _now() - self._last_cache_at < CACHE_MIN_INTERVAL:
                return
            payload = self._latest_cache
            self._cache_dirty = False
            self._last_cache_at = _now()
        p = self._cache_path()
        if p:
            self._write_cache(p, payload)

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
        # 没有沙箱就不跑（fail-closed）。插件是第三方代码，直跑等于把桌面用户
        # 的家目录、WebEngine profile 和面板登录态交出去。
        if not sandbox_supported():
            self._set_status("error", SANDBOX_UNAVAILABLE_MSG)
            self._log_line("refuse: sandbox unavailable")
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
        run_argv = argv
        boxed = sandbox_argv(argv, getattr(P, "PLUGINS_ROOT", ""),
                             self.cache_dir or "",
                             os.path.dirname(os.path.abspath(__file__)))
        if not boxed:
            # supported 刚探过是真的，这里为空只可能是参数/目录不成立，
            # 同样按「无法隔离」处理，不退化成直跑。
            self._set_status("error", SANDBOX_UNAVAILABLE_MSG)
            self._log_line("refuse: sandbox_argv returned empty")
            return False
        run_argv = boxed
        try:
            self._proc = subprocess.Popen(
                run_argv, cwd=os.path.dirname(argv[-1]), env=env,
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
        self._log_line("start argv=%s sandbox=%s"
                       % (" ".join(argv[-2:]), "bwrap" if boxed else "off"))
        return True

    def _read_loop(self, proc):
        """只做 readline，解析与逻辑都在 worker 线程。

        审计 FNTV-13（2026-12-11）：这里以前是"带 id 就存进 _inbox"，而 _inbox
        没有任何回收路径——插件在 stdout 上自增 id 发 20 万条，字典就长到 20 万
        项，直到宿主重启。协议上 id 只属于"宿主发出去、正在等回复"的请求，所以
        现在只认 _pending 里的 id；剩下一律当通知处理或丢弃。顺带把单行限长，
        免得一条 50MB 的"响应"先把内存吃光再谈解析。
        """
        stream = proc.stdout
        try:
            import io
            # bufsize=0 拿到的是裸文件对象，逐字节 readline 又慢又没法限长；
            # 包一层 BufferedReader 才有 peek，readline(n) 能一次读满。
            if not isinstance(stream, io.BufferedReader):
                stream = io.BufferedReader(stream, 64 * 1024)
        except (ImportError, ValueError):
            stream = proc.stdout
        try:
            while True:
                raw = stream.readline(MAX_LINE_BYTES + 1)
                if not raw:
                    break
                if not raw.endswith(b"\n") and len(raw) > MAX_LINE_BYTES:
                    # 超长行：把这一行剩下的部分抽干，否则半截 JSON 会跟下一行
                    # 粘在一起，之后每条都被判成坏 JSON。
                    while True:
                        rest = stream.readline(MAX_LINE_BYTES)
                        if not rest or rest.endswith(b"\n"):
                            break
                    self._drop("超长消息行 > %dKB" % (MAX_LINE_BYTES // 1024))
                    continue
                try:
                    msg = json.loads(raw.decode("utf-8", "replace"))
                except ValueError:
                    self._log_line("bad json: %r" % raw[:200])
                    continue
                if not isinstance(msg, dict):
                    continue
                mid = msg.get("id")
                with self._inbox_cv:
                    if msg.get("method") is not None:
                        # 通知（tile.update / log / toast…）。有些插件会顺手带上
                        # 一个 id，那也是通知，不能当响应存起来。
                        self._notify(msg)
                    elif mid is not None and str(mid) in self._pending:
                        if len(self._inbox) >= MAX_INBOX:
                            self._drop("inbox 已满 %d" % MAX_INBOX)
                        else:
                            self._inbox[str(mid)] = msg
                    else:
                        # 没有对应在途请求的 id：过期响应的迟到件，或者插件自己
                        # 编的编号。丢掉并计数，不留在内存里。
                        self._drop("无法认领的 id=%r" % (mid,))
                    self._inbox_cv.notify_all()
        except (OSError, ValueError):
            pass
        with self._inbox_cv:
            self._inbox["__eof__"] = True
            self._inbox_cv.notify_all()

    def _drop(self, why):
        """记一次"入向消息被丢弃"。只打前几条和每 200 条，免得日志本身刷爆。"""
        self._dropped += 1
        if self._dropped <= 5 or self._dropped % 200 == 0:
            self._log_line("丢弃 %s（累计 %d 条）" % (why, self._dropped))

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
        # 先登记再写：插件可能在 flush 之后立刻回包，反过来的话 reader 会
        # 把这条真响应判成"无法认领"。
        with self._inbox_cv:
            self._pending.add(mid)
        try:
            proc.stdin.write(line.encode("utf-8") + b"\n")
            proc.stdin.flush()
        except (OSError, ValueError):
            with self._inbox_cv:
                self._pending.discard(mid)
            return None
        return mid

    def _wait(self, mid, timeout):
        deadline = _now() + timeout
        try:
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
        finally:
            # 不管拿到没拿到，这个 id 都不再等在途；迟到的响应当场清掉，
            # 否则超时的那些会一直躺在 _inbox 里（FNTV-13 的另一半）。
            with self._inbox_cv:
                self._pending.discard(mid)
                self._inbox.pop(mid, None)

    def _call(self, method, params=None, timeout=RENDER_TIMEOUT):
        mid = self._send(method, params)
        if mid is None:
            return None
        return self._wait(mid, timeout)

    def _set_status(self, status, error=""):
        with self.lock:
            self.status = status
            self.error = error

    def _set_payload(self, payload, force=False):
        """换磁贴数据。插件推的和宿主 render 拿到的都走这里。

        审计 FNTV-14：payload 之前不看大小、不看频率，push 一次就写一次盘。
        现在先量体积（超过 MAX_PAYLOAD_BYTES 整条丢），再按 PAYLOAD_MIN_INTERVAL
        合并——窗口内只留最新的一份，由 worker 循环补推。
        """
        if not isinstance(payload, dict):
            return
        try:
            size = len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        except (TypeError, ValueError):
            # 序列化不了的东西后面写盘/传输都会炸，这里就拦掉
            self._drop("payload 无法序列化成 JSON")
            return
        if size > MAX_PAYLOAD_BYTES:
            self._drop("payload %dKB 超过上限 %dKB"
                       % (size // 1024, MAX_PAYLOAD_BYTES // 1024))
            return
        payload = dict(payload)
        payload["_ts"] = time.time()
        now = _now()
        with self.lock:
            self._pending_payload = payload
            if not force and now - self._last_payload_at < PAYLOAD_MIN_INTERVAL:
                return              # 交给 _flush_payload 合并成一次
            self._pending_payload = None
            self._last_payload_at = now
            self.payload = payload
            self.updated = payload["_ts"]
            self.version += 1
        self._save_cache(payload)
        self._emit(payload)

    def _flush_payload(self):
        with self.lock:
            payload = self._pending_payload
            if payload is None:
                return
            if _now() - self._last_payload_at < PAYLOAD_MIN_INTERVAL:
                return
            self._pending_payload = None
            self._last_payload_at = _now()
            self.payload = payload
            self.updated = payload["_ts"]
            self.version += 1
        self._save_cache(payload)
        self._emit(payload)

    def _emit(self, payload):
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
                # 合并窗口到期就把欠下的那份 payload / 落盘补上（FNTV-14）。
                self._flush_payload()
                self._flush_cache()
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
                if suspended:
                    # 通知插件恢复定时采样。宿主只清自己的标志位不够：
                    # 插件端 suspend 已经停了 every() 定时器，不 resume 会
                    # 一直不推新数据，磁贴看起来就像冻住了（天气/仪表盘）。
                    self._call("resume", {}, ACTION_TIMEOUT)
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
        # 进程要走了：合并窗口里欠的那份数据先落盘，否则重启后首帧回到旧值
        # （FNTV-14：写盘合并不能把最后一份状态也合没了）。
        try:
            self._flush_payload()
            self._flush_cache()
            with self.lock:
                last = self._latest_cache
            if last:
                self._save_cache(last, force=True)
        except Exception:      # noqa: BLE001 - 收尾不许再抛
            pass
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
