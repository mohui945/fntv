"""启动器进程监督：用户单元查询、原生应用收尸与进程工具。

从 fnos-tv-launcher.py 拆出的显式模块边界：不读取启动器全局状态，
只接收参数并返回结果；side_unit_name 的后端表由调用方显式注入。
仅依赖标准库，便于独立测试与复用。
"""

import json
import os
import re
import shutil
import signal
import socket
import subprocess
import time


def _user_systemctl(*args, timeout=15):
    """在桌面会话里调 `systemctl --user`（会话内的服务都是用户单元）。

    会话里 XDG_RUNTIME_DIR 一般已由 PAM 设好；从面板、遥控代理、手机链路
    进来时可能没有，这里按 uid 兜一下，免得 systemctl 找不到 user manager
    直接报 "Failed to connect to bus"。返回 (rc, 输出)。
    """
    env = dict(os.environ)
    env.setdefault("XDG_RUNTIME_DIR", "/run/user/%d" % os.getuid())
    try:
        proc = subprocess.run(["systemctl", "--user"] + [str(a) for a in args],
                              env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, timeout=timeout)
        return proc.returncode, (proc.stdout or b"").decode("utf-8", "replace").strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return 127, repr(exc)


def side_unit_name(port, local_backends):
    """端口 → 用户单元名。目录名去掉 fnos-tv- 前缀就是单元实例名。

    local_backends 由调用方显式传入（port -> (目录, 入口文件)），
    模块本身不读取启动器的任何全局变量。
    """
    spec = (local_backends or {}).get(int(port or 0))
    if not spec:
        return ""
    name = spec[0].rstrip("/").rsplit("/", 1)[-1]
    return "fntv-side@%s.service" % name.replace("fnos-tv-", "")


def _unit_active(unit):
    rc, _ = _user_systemctl("is-active", "--quiet", unit)
    return rc == 0


def backend_pids_on(port):
    """（保留）反查正在监听 127.0.0.1:port 的进程 pid。

    2.7.83 后端的生命周期归 systemd，回收只发 stop，不再需要反查 pid；
    这个函数留着给诊断脚本用（面板「环境状态」查端口被谁占着时仍有用），
    业务路径上不要再调它。

    为什么不用 `ss -ltnp`：电视桌面以会话用户身份运行，`-p` 只显示自己名下
    的进程，可一旦后端是 root 或别的用户起的就看不出 pid。所以直接读
    /proc/net/tcp{,6} 拿 socket inode，再扫 /proc/<pid>/fd 找 socket:[inode]
    ——只需要「能读自己的 /proc」，不依赖任何权限提升。读不到（进程属于
    别人）就返回空列表，调用方按「没找到」处理。
    """
    inodes = set()
    for name in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            with open(name, encoding="ascii", errors="replace") as fh:
                next(fh, None)                     # 跳过表头
                for line in fh:
                    f = line.split()
                    # f[1]=local_address(hexip:hexport) f[3]=st f[9]=inode
                    if len(f) < 10 or f[3] != "0A":    # 0A = TCP_LISTEN
                        continue
                    try:
                        if int(f[1].rsplit(":", 1)[1], 16) != int(port):
                            continue
                    except (IndexError, ValueError):
                        continue
                    if f[9] not in ("", "0"):
                        inodes.add(f[9])
        except OSError:
            continue
    if not inodes:
        return []
    want = {"socket:[%s]" % i for i in inodes}
    pids = []
    try:
        entries = os.listdir("/proc")
    except OSError:
        return []
    for ent in entries:
        if not ent.isdigit():
            continue
        fddir = "/proc/%s/fd" % ent
        try:
            for fd in os.listdir(fddir):
                try:
                    if os.readlink(os.path.join(fddir, fd)) in want:
                        pids.append(int(ent))
                        break
                except OSError:
                    continue
        except OSError:
            continue
    return pids




# ------------------------------------------------------------ 原生应用收尸
#
# 一次只允许一个原生应用活着（type: native 的入口会 hide() 启动器、独占屏幕）。
# 但有两种情况会留下「孤儿窗口」：① 启动器自己重启（升级、看门狗拉起）时，正在
# 跑的应用不会跟着退，新主页就盖在它上面；② 应用崩溃/被 SIGKILL 留下半死状态。
#
# 孤儿窗口的后果是双份的，而且都很显眼：
#   - 它还在后台放声音。红果TV 实测：退出后仍在自动下一集，声音从黑着的屏幕里出来；
#   - 启动器每次 hide()（进别的原生应用）或某个应用窗口销毁时，这张旧窗口会被露
#     出来。用户看到的就是「进/退任何应用都闪一下红果TV 首页」——从一帧到一秒。
#
# 所以启动器必须自己收尸：启动时、进新应用前、应用退出后各收一次。

# 「像电视桌面里的原生应用」的判据：入口一定落在应用中心目录，或 /usr/local/bin
# 下的启动壳。两个前缀都要写：
#   /usr/local/bin/fn-      第三方/老式壳（fn-hongguo-tv-run、fn-music-tv-run）
#   /usr/local/bin/fnos-tv- 随本包分发的原生应用（fnos-tv-media[-run]、
#                           fnos-tv-live-native.py）
# 只写 fn- 会漏掉 fnos-tv-*（"fnos" 不是 "fn-"），只写 fnos-tv- 会漏掉第三方壳。
# 这样既不会误伤系统进程，也不会误伤 mpv（在 /usr/bin/mpv）。
NATIVE_APP_MARKERS = ("/@appcenter/", "/usr/local/bin/fn-", "/usr/local/bin/fnos-tv-")
NATIVE_APP_NOT = ("fnos-tv-launcher", "fnos-tv-session",
                  "/usr/bin/mpv", "/vendor/bin/mpv")


def _tool(name):
    """优先用随包 vendor 里的命令，避免依赖目标机 apt 装过的工具。"""
    vendor = os.environ.get("FNOS_TV_VENDOR") or ""
    if vendor:
        cand = os.path.join(vendor, "bin", name)
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    found = shutil.which(name)
    return found or ("/usr/bin/" + name)

# 桌面自己会拉起的那几个原生应用的可执行文件名。用来抓「窗口已经没了、进程
# 还在跑」的残留——它们扫不到窗口，但占着单实例锁，下次进同一个应用会直接
# 退出，表现为「点了没反应」。
# 不能用 NATIVE_APP_MARKERS 去扫 /proc：`/@appcenter/` 会把 quarkdrive、
# handnas 这些常驻服务全算进来，一收就是事故。
NATIVE_APP_CMDS = ("fnos-tv-media-run", "fnos-tv-live-native",
                   "fn-hongguo-tv-run", "fn-music-tv-run",
                   "fnos-tv-files-native")


def native_app_cmds(apps=()):
    """已知原生应用的 basename 集合：内置几个 + catalog 里 type=native 的 cmd。"""
    names = set(NATIVE_APP_CMDS)
    for app in apps or ():
        try:
            if str(app.get("type") or "") != "native":
                continue
            cmd = str(app.get("cmd") or "").strip()
            if cmd:
                names.add(os.path.basename(cmd.split()[0]))
        except (AttributeError, TypeError, IndexError):
            continue
    return names


def _proc_cmdline(pid):
    """读 /proc/<pid>/cmdline（空格连接）；读不到返回空串（已退出或无权限）。"""
    try:
        with open("/proc/%d/cmdline" % int(pid), "rb") as fh:
            return fh.read().replace(b"\0", b" ").decode("utf-8", "replace").strip()
    except (OSError, TypeError, ValueError):
        return ""


def is_native_app_pid(pid, own_pid=None):
    """这个 pid 是不是「本桌面里的一个原生应用」。

    启动器自己、mpv 都排除掉：前者是自家的，
    mpv 属于应用（应用退出时自己收，收不掉时由 reap 按 --wid 补刀）。
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0 or (own_pid is not None and pid == int(own_pid)):
        return False
    cmd = _proc_cmdline(pid)
    if not cmd:
        return False
    low = cmd.lower()
    for bad in NATIVE_APP_NOT:
        if bad in low:
            return False
    return any(m in cmd for m in NATIVE_APP_MARKERS)


def pid_alive(pid):
    """进程还活着吗。僵尸算死：等着被 init 收尸的进程已经不再占屏幕/占音频了，
    把它算成「还活着」只会让收尸逻辑白白升级到 SIGKILL 并报一次假失败。"""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:                   # kill(0)/kill(-1) 会打到整个进程组，绝不能这么问
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:
        with open("/proc/%d/stat" % pid, "rb") as fh:
            raw = fh.read().decode("utf-8", "replace")
        # 格式：pid (comm) state ...；comm 里可能有空格/括号，取最后一个 ')' 之后
        return raw[raw.rindex(")") + 2:][:1] != "Z"
    except (OSError, ValueError, IndexError):
        return True


def x_visible_windows():
    """当前可见（已 map）的顶层窗口 id 列表；xdotool 不可用就返回空。"""
    try:
        out = subprocess.run(["xdotool", "search", "--onlyvisible", "--name", "."],
                             capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return []
    return [w.strip() for w in (out.stdout or "").split() if w.strip().isdigit()]


def x_window_pid(win):
    """窗口的 _NET_WM_PID；没有这个属性（或已销毁）返回 0。"""
    try:
        out = subprocess.run(["xprop", "-id", str(win), "_NET_WM_PID"],
                             capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return 0
    m = re.search(r"=\s*(\d+)", out.stdout or "")
    return int(m.group(1)) if m else 0


def stale_native_windows(own_pid, keep_pids=()):
    """还留在屏幕上、但不属于当前应用的原生窗口：[(winid, pid)]。"""
    keep = {int(p) for p in keep_pids if p}
    out = []
    for win in x_visible_windows():
        pid = x_window_pid(win)
        if not pid or pid == int(own_pid) or pid in keep:
            continue
        if not is_native_app_pid(pid, own_pid):
            continue
        out.append((win, pid))
    return out


def _pids_with_arg(needle):
    """扫 /proc 找命令行里含 needle 的进程（用来补刀应用的 mpv 子进程）。"""
    found = []
    try:
        entries = os.listdir("/proc")
    except OSError:
        return found
    for ent in entries:
        if not ent.isdigit():
            continue
        if needle in _proc_cmdline(ent):
            found.append(int(ent))
    return found


def _mpv_window_id(cmd):
    """`mpv --wid=123` 里的窗口 id；不是嵌在窗口里的 mpv 返回 0。"""
    m = re.search(r"--wid=(\d+)", cmd or "")
    return int(m.group(1)) if m else 0


def mpv_ipc_props(sock_path, names, timeout=0.8):
    """一次连接向 mpv JSON IPC 查询多个属性；失败返回 {}。"""
    path = str(sock_path or "")
    if not path or not os.path.exists(path):
        return {}
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    out = {}
    try:
        s.connect(path)
        for i, name in enumerate(names, 1):
            s.sendall((json.dumps({"command": ["get_property", name],
                                   "request_id": i}) + "\n").encode())
        want = set(range(1, len(names) + 1))
        buf = b""
        deadline = time.monotonic() + timeout
        while want:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            s.settimeout(min(0.25, left))
            try:
                chunk = s.recv(4096)
            except socket.timeout:
                continue
            if not chunk:
                break
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                try:
                    msg = json.loads(line.decode("utf-8", "replace"))
                except ValueError:
                    continue
                rid = msg.get("request_id") if isinstance(msg, dict) else None
                if rid in want:
                    want.discard(rid)
                    if msg.get("error") in (None, "success"):
                        out[names[rid - 1]] = msg.get("data")
        return out
    except OSError:
        return {}
    finally:
        try:
            s.close()
        except OSError:
            pass


def mpv_playing_sock(sock_path, timeout=0.8):
    """mpv 此刻是否真的在播放媒体；问不到返回 None（不据此关屏）。

    「进程还在」≠「正在播」：空闲(没载入文件)、暂停、播完、核心卡在缓冲
    都不是在播。这些状态只能问 mpv 自己运行的属性，不能看播放器对象/应用
    进程是否活着。
    """
    vals = mpv_ipc_props(sock_path, ("idle-active", "pause", "eof-reached",
                                     "core-idle"), timeout=timeout)
    if "idle-active" not in vals or "pause" not in vals:
        return None
    if vals.get("idle-active") or vals.get("pause"):
        return False
    if vals.get("eof-reached") or vals.get("core-idle"):
        return False
    return True


def _mpv_ipc_arg(cmd):
    for tok in str(cmd or "").split():
        if tok.startswith("--input-ipc-server="):
            return tok.split("=", 1)[1]
    return ""


def native_proc_playing(pid):
    """当前原生应用是否真的在播放音视频：True / False / None（问不到）。

    沿进程树找该应用起的 mpv，按命令行里的 --input-ipc-server 找到真正的
    播放进程再问状态。音乐TV、影视TV、直播、红果TV 以及后续新增的原生应用
    都走同一条判据，不写死某家 socket 名，也不把「应用进程还活着」当成在播。
    """
    try:
        root = int(pid or 0)
    except (TypeError, ValueError):
        root = 0
    if root <= 0 or not pid_alive(root):
        return False
    kids = _proc_children_map()
    failed = False
    for p in tree_pids(root, kids):
        if p == root:
            continue
        cmd = _proc_cmdline(p)
        if not cmd:
            continue
        exe = os.path.basename(cmd.split()[0])
        if exe not in ("mpv", "mpv.bin") and not exe.startswith("mpv-"):
            continue
        sock = _mpv_ipc_arg(cmd)
        if not sock:
            continue
        state = mpv_playing_sock(sock)
        if state is True:
            return True
        if state is None:
            failed = True
    return None if failed else False


def mpv_idle_active(pid):
    """问音乐TV 的 mpv IPC：现在是不是 idle。

    返回 True=没有文件在播（idle），False=正在播，None=问不到。
    音乐TV 把 IPC 开在 /tmp/fn-music-tv-mpv-<应用pid>.sock，所以这里只要
    应用自己的 pid。2.7.218 启动器拆分时这个函数被误删，导致语音点歌 20 秒
    看门狗一触发就 NameError 把整个桌面拉崩，这里按原实现补回显式模块。
    """
    try:
        pid = int(pid or 0)
    except (TypeError, ValueError):
        pid = 0
    if pid <= 0:
        return None
    path = "/tmp/fn-music-tv-mpv-%d.sock" % pid
    if not os.path.exists(path):
        return None
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(1.5)
    try:
        s.connect(path)
        s.sendall(json.dumps({"command": ["get_property", "idle-active"],
                              "request_id": 1}).encode() + b"\n")
        buf = b""
        while len(buf) < 8192:
            chunk = s.recv(4096)
            if not chunk:
                break
            buf += chunk
            if b"\n" in buf:
                break
        for line in buf.decode("utf-8", "replace").splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict) and "data" in obj:
                return bool(obj.get("data"))
        return None
    except OSError:
        return None
    finally:
        try:
            s.close()
        except OSError:
            pass


def orphan_mpv_pids():
    """扫描本桌面应用留下的 mpv（直播 / 影视 TV / 红果这类第三方壳）。

    不能用「可见窗口」判断：应用窗口已经销毁、mpv 的 --wid 子窗口还在时，
    xdotool 找不到它，原来的收尸逻辑就漏掉了，结果退出应用后声音/画面还在。
    这里按命令行里独有的 IPC socket 标记精确识别，只收自家应用，不误伤系统 mpv。

    `--wid=` 是第三条判据（真机 2026-12-03）：mpv 嵌在应用窗口里，桌面已经
    在前台、那个宿主窗口却不在可见列表里，就说明宿主已经退了，mpv 是孤儿。
    这比 socket 名字可靠——第三方壳（红果TV）的 socket 叫
    `fn-hongguo-tv-mpv-<pid>`，不在任何一家内置应用的命名规则里，只认名字
    永远漏；而 `--wid` 是应用把自己的窗口 id 交给 mpv 这个动作本身留下的痕迹。
    宿主窗口还在可见列表里时绝不动它（正在播）。
    """
    found = []
    try:
        entries = os.listdir("/proc")
    except OSError:
        return found
    # 可见窗口只问一次：每个带 --wid 的 mpv 都要对一遍，逐个跑 xdotool
    # 会在退出那一下多花几百毫秒，用户感知就是「按了返回，桌面卡了一下」。
    try:
        visible = {int(w) for w in x_visible_windows() if str(w).isdigit()}
    except (TypeError, ValueError):
        visible = set()
    for ent in entries:
        if not ent.isdigit():
            continue
        cmd = _proc_cmdline(ent)
        if not cmd:
            continue
        if not (cmd.startswith("/usr/bin/mpv ") or cmd.startswith("mpv ")
                or "/vendor/bin/mpv " in cmd):
            continue
        # 三个来源：
        #   native-live-*        —— 直播原生窗口自己起的 mpv
        #   fn-media-tv-mpv-*    —— 影视TV 原生播放
        #   fnos-tv-ov-*.sock    —— 叠层播放器（OverlayPlayer）的 IPC socket
        # 最后这个原来漏了：真机 2026-11-30，启动器崩一次（F8 语音浮层
        # NameError）后，叠层 mpv 变成孤儿一直压在桌面上，还挡着按键。
        if ("native-live-" in cmd or "fn-media-tv-mpv-" in cmd
                or "fnos-tv-ov-" in cmd):
            found.append(int(ent))
            continue
        # 宿主窗口已经不在可见列表里 → 嵌着它的应用早退了，mpv 还在放。
        wid = _mpv_window_id(cmd)
        if wid and wid not in visible:
            found.append(int(ent))
    return found


def terminate_pids(pids, grace=1.2, step=0.15):
    """SIGTERM → 等 grace 秒 → 还活着就 SIGKILL。返回最终仍活着的 pid。"""
    pids = [int(p) for p in pids if p]
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    waited = 0.0
    alive = [p for p in pids if pid_alive(p)]
    while alive and waited < grace:
        time.sleep(step)
        waited += step
        alive = [p for p in alive if pid_alive(p)]
    for pid in alive:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    time.sleep(min(step, 0.1))
    return [p for p in pids if pid_alive(p)]


def orphan_native_app_pids(own_pid, keep_pids=(), cmd_names=()):
    """命令行长成自家原生应用、但已经没有窗口的残留进程。

    被 hide() 掉窗口、崩在窗口销毁之前、或者是从终端手动起的那一份，都还在
    跑、还握着单实例锁，但 x_visible_windows 里一个字都看不到，老收尸逻辑
    就漏了。这里按命令行里的可执行文件全路径精确认，只认桌面的这几个应用，
    不碰系统服务。
    """
    names = set(cmd_names or ()) or set(NATIVE_APP_CMDS)
    keep = set()
    for p in keep_pids:
        try:
            keep.add(int(p))
        except (TypeError, ValueError):
            continue
    out = []
    try:
        entries = os.listdir("/proc")
    except OSError:
        return out
    for ent in entries:
        if not ent.isdigit():
            continue
        pid = int(ent)
        if pid == own_pid or pid in keep:
            continue
        cmd = _proc_cmdline(pid)
        if not cmd:
            continue
        hit = False
        for tok in cmd.split():
            # 不要求绝对路径（真机 2026-12-03）：红果TV 的壳是脚本里
            # `cd /var/apps/hongguotv/target && ./bin/fn-hongguo-tv-run` 起的，
            # 命令行里是相对路径，只认 `/` 开头的 token 就一个都匹配不上，
            # 于是「退出应用后整条链路还在后台跑」永远收不掉。按 basename
            # 精确比，名字来自 catalog 与内置清单，不会碰到系统进程。
            if os.path.basename(tok) in names:
                hit = True
                break
        if not hit:
            continue
        if not pid_alive(pid):
            continue
        out.append(pid)
    return out


def _proc_children_map():
    """{ppid: [pid...]}，一次扫完 /proc/*/stat。

    专门扫一遍而不是对每个候选 pid 读 /proc/<pid>/task/<pid>/children：
    后者只能看到「还是它儿子」的进程，壳被 SIGTERM 之后孙辈会被 init 收养，
    到时候再顺着 children 找就断了。先拿全量父子表，一次算清楚整棵树。
    """
    kids = {}
    try:
        entries = os.listdir("/proc")
    except OSError:
        return kids
    for ent in entries:
        if not ent.isdigit():
            continue
        try:
            with open("/proc/%s/stat" % ent, "rb") as fh:
                raw = fh.read().decode("utf-8", "replace")
        except OSError:
            continue
        # comm 里可能有空格和括号，取最后一个 ')' 之后才是 state/ppid
        try:
            rest = raw[raw.rindex(")") + 2:].split()
            ppid = int(rest[1])
        except (ValueError, IndexError):
            continue
        kids.setdefault(ppid, []).append(int(ent))
    return kids


def tree_pids(pid, kids=None):
    """pid 及其全部后代（含被 init 收养前那一层的快照）。"""
    kids = kids if kids is not None else _proc_children_map()
    out, stack = [], [int(pid)]
    seen = set()
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        out.append(cur)
        stack.extend(kids.get(cur, ()))
    return out


_UNCLUTTER = {"proc": None}


def _unclutter_pids_same_uid():
    """当前用户会话里所有 unclutter 的 pid。

    真机上系统与随包曾同时拉起多个 unclutter（不同父进程、不同路径），
    只记住自己 Popen 的那一个根本停不干净；按当前 uid 扫 /proc 才能把
    残留的一并收掉，又不碰 root 或其他显示会话里的实例。
    """
    out = []
    uid = os.getuid()
    try:
        entries = os.listdir("/proc")
    except OSError:
        return out
    for ent in entries:
        if not ent.isdigit():
            continue
        pid = int(ent)
        if pid == os.getpid():
            continue
        try:
            if os.stat("/proc/%d" % pid).st_uid != uid:
                continue
            with open("/proc/%d/comm" % pid, encoding="utf-8", errors="replace") as fh:
                comm = fh.read().strip()
            if comm == "unclutter":
                out.append(pid)
                continue
            with open("/proc/%d/cmdline" % pid, "rb") as fh:
                first = fh.read().split(b"\0", 1)[0].decode("utf-8", "replace")
            if os.path.basename(first) == "unclutter":
                out.append(pid)
        except OSError:
            continue
    return out


def _stop_unclutter_pids(pids, keep_pid=None):
    """SIGTERM 指定 unclutter；关不掉的再补 SIGKILL。keep_pid 保留。"""
    targets = [int(p) for p in pids if int(p) != keep_pid]
    for pid in targets:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    if not targets:
        return
    deadline = time.monotonic() + 0.6
    while time.monotonic() < deadline:
        alive = []
        for pid in targets:
            try:
                os.kill(pid, 0)
                alive.append(pid)
            except OSError:
                pass
        if not alive:
            return
        time.sleep(0.03)
    for pid in targets:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def set_unclutter(enabled):
    """开/关「2 秒不动就藏光标」，并保证当前会话只有一个实例。

    触控板/飞鼠模式必须关：手停下来看屏幕时 unclutter 两秒就收走系统光标；
    本项目自绘箭头虽不受它影响，但系统光标必须先收干净，避免出现双箭头。
    退出指针会话时重新拉起且只保留一个实例。
    """
    proc = _UNCLUTTER.get("proc")
    pids = _unclutter_pids_same_uid()
    if not enabled:
        if proc is not None:
            try:
                proc.terminate()
            except Exception:
                pass
        _stop_unclutter_pids(pids)
        if proc is not None:
            try:
                proc.wait(0.6)
            except Exception:
                pass
        _UNCLUTTER["proc"] = None
        return False
    # 已经有一个活着的（优先自己管的）就只留它，收掉其余残留。
    keep = proc.pid if (proc is not None and proc.poll() is None) else (pids[0] if pids else None)
    if keep is not None:
        _stop_unclutter_pids(pids, keep_pid=keep)
        return True
    unclutter_bin = _tool("unclutter")
    if not os.path.exists(unclutter_bin):
        return False
    try:
        _UNCLUTTER["proc"] = subprocess.Popen(
            [unclutter_bin, "-idle", "2", "-root"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True)
        return True
    except Exception:
        return False


def reap_stale_native_apps(own_pid, keep_pids=(), log=None, cmd_names=()):
    """收掉残留在屏幕上的其它原生应用（含它起的 mpv）。返回被杀掉的 pid 列表。"""
    wins = stale_native_windows(own_pid, keep_pids)
    orphans = orphan_native_app_pids(own_pid, keep_pids, cmd_names)
    if not wins and not orphans:
        return []
    if orphans and log:
        log("收尸：无窗口残留进程 %s" % (orphans,))
    pids = sorted({p for _w, p in wins} | set(orphans))
    extra = []
    for win, _pid in wins:
        # 应用多半自己会停 mpv，但崩溃/被 KILL 时不会。按 --wid 精确定位，
        # 不要用 pkill mpv 这种宽匹配（会把正在播的那个也带走）。
        for mpv_pid in _pids_with_arg("--wid=%s" % win):
            if mpv_pid not in pids:
                extra.append(mpv_pid)
    # 杀掉的不只是一个可执行文件：第三方壳（红果TV）是一层 sh 套一层 node
    # 再套一层 python main.py，壳死了孙辈会被 init 收养继续跑，还握着单实例
    # 锁和 mpv。所以先把每个命中点的整棵子树摊开，一次全收。
    try:
        kids = _proc_children_map()
        tree = []
        for p in pids:
            tree.extend(tree_pids(p, kids))
        pids = sorted({p for p in pids + tree if p})
    except Exception:                                   # 收尸不能反过来把退出搞崩
        pass
    if log:
        log("收尸：窗口 %s → 进程 %s" % ([w for w, _ in wins], pids + extra))
    left = terminate_pids(pids + extra)
    if left and log:
        log("收尸后仍存活：%s" % (left,))
    return pids + extra
