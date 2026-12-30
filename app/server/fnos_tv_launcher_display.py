"""启动器显示辅助：息屏状态、X 空闲探测、DRM 输出点亮与显示模式。

从 fnos-tv-launcher.py 拆出的显示域模块：只依赖标准库与同目录 tv_display，
不读取启动器全局变量。包含少量进程级缓存（XSS 连接、screen.json mtime、显示模式配置），
但对外只暴露函数接口。
"""

import ctypes
import glob
import json
import os
import re
import subprocess


SCREEN_IDLE_SEC = int(os.environ.get("FNOS_TV_SCREEN_IDLE_SEC") or 600)
# 面板「桌面息屏」存这里（面板也是这份路径）：单独的小 json、0644，桌面用户读得到。
# 不能存 desktop.conf —— 那份是 root 0600，启动器读它会被权限挡回来。
SCREEN_CONF = os.environ.get("FNOS_TV_SCREEN_CONF") or "/usr/local/share/fnos-tv/screen.json"
# 按 mtime 缓存重读：面板改完，下一次 tick（10 秒内）就按新值判，不用重启桌面。
_SCREEN_IDLE_CACHE = {"stamp": None, "sec": SCREEN_IDLE_SEC}


def desktop_conf_screen_idle():
    """当前生效的息屏阈值（秒），0 = 不自动关屏。

    优先级：环境变量 FNOS_TV_SCREEN_IDLE_SEC > screen.json > 默认 600。
    环境变量只给排障用（临时钉住一个值），面板改的是 screen.json。
    """
    if os.environ.get("FNOS_TV_SCREEN_IDLE_SEC"):
        return SCREEN_IDLE_SEC
    try:
        stamp = os.stat(SCREEN_CONF).st_mtime_ns
    except OSError:
        return _SCREEN_IDLE_CACHE["sec"]
    if stamp == _SCREEN_IDLE_CACHE["stamp"]:
        return _SCREEN_IDLE_CACHE["sec"]
    sec = _SCREEN_IDLE_CACHE["sec"]
    try:
        with open(SCREEN_CONF, encoding="utf-8") as fh:
            sec = max(0, min(int(json.load(fh).get("idle_sec")), 7200))
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    _SCREEN_IDLE_CACHE.update(stamp=stamp, sec=sec)
    return sec
# 网页「有没有视频在播」的探测结果最多信这么久。超过就说明 runJavaScript 的
# 回调早停了（页面卡死、视图正在销毁），旧值不能继续当成「在播」——否则屏幕
# 永远不会关。取值远大于 10 秒的 tick 周期，正常探测不会误判。
PAGE_MEDIA_TTL = 60.0


class _XSSInfo(ctypes.Structure):
    """XScreenSaverInfo（X11/extensions/scrnsaver.h）的镜像。

    字段顺序/类型必须与 C 完全一致，错一个就是读到垃圾值：
      Window window; int state; int kind;
      unsigned long til_or_since; unsigned long idle; unsigned long eventMask;
    """

    _fields_ = [("window", ctypes.c_ulong),
                ("state", ctypes.c_int),
                ("kind", ctypes.c_int),
                ("til_or_since", ctypes.c_ulong),
                ("idle", ctypes.c_ulong),
                ("eventMask", ctypes.c_ulong)]


_XSS = {"state": "init", "dpy": None, "root": 0, "x11": None, "xss": None}


def _xss_open():
    """惰性打开一条独立的 X 连接查空闲时间。失败只记一次，之后不再重试。"""
    if _XSS["state"] == "ok":
        return True
    if _XSS["state"] == "bad":
        return False
    try:
        x11 = ctypes.CDLL("libX11.so.6")
        xss = ctypes.CDLL("libXss.so.1")
        x11.XOpenDisplay.restype = ctypes.c_void_p
        x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x11.XDefaultRootWindow.restype = ctypes.c_ulong
        x11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        x11.XQueryExtension.restype = ctypes.c_int
        x11.XQueryExtension.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p,
            ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int)]
        xss.XScreenSaverQueryInfo.restype = ctypes.c_int
        xss.XScreenSaverQueryInfo.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(_XSSInfo)]
        dpy = x11.XOpenDisplay(None)
        if not dpy:
            _XSS["state"] = "bad"
            return False
        _op = ctypes.c_int(); _ev = ctypes.c_int(); _er = ctypes.c_int()
        # cage/Xwayland 的 X server 没有 MIT-SCREEN-SAVER 扩展：直接调用
        # XScreenSaverQueryInfo 只会在每次 tick 打一行 Xlib 警告并返回 0，
        # 导致空闲时间永远读不到、自动息屏永远不触发（2.7.204 真机）。
        # 先探测扩展，没有就退出本次连接，让调用方走启动器的输入活动计时。
        if not x11.XQueryExtension(dpy, b"MIT-SCREEN-SAVER",
                                   ctypes.byref(_op), ctypes.byref(_ev),
                                   ctypes.byref(_er)):
            try:
                x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
                x11.XCloseDisplay(dpy)
            except (OSError, AttributeError):
                pass
            _XSS["state"] = "bad"
            return False
        _XSS.update(state="ok", x11=x11, xss=xss, dpy=dpy,
                    root=x11.XDefaultRootWindow(dpy))
        return True
    except (OSError, AttributeError):
        _XSS["state"] = "bad"
        return False


def x_idle_ms():
    """X 层全局空闲毫秒数；读不到返回 None。

    为什么不用 Qt 自己记的「最后按键时间」：直播是独立进程，它在前台时
    启动器收不到任何按键，按本进程计时会把「正在看直播」当成无人使用。
    XScreenSaverQueryInfo 统计的是整个 X server 的输入事件，谁按都算数。
    """
    if not _xss_open():
        return None
    info = _XSSInfo()
    try:
        if not _XSS["xss"].XScreenSaverQueryInfo(
                _XSS["dpy"], _XSS["root"], ctypes.byref(info)):
            return None
    except Exception:
        return None
    return int(info.idle)


def dpms_state():
    """内核 DRM 侧的 dpms 状态（"On"/"Off"/...），读不到返回 None。

    只看已连接的输出。这是判断「真的关掉了」的唯一可靠依据：xset force off
    之后它是 Off，而全屏黑窗口时仍是 On。
    """
    for path in sorted(glob.glob("/sys/class/drm/card*-*/dpms")):
        try:
            with open(os.path.join(os.path.dirname(path), "status"),
                      encoding="ascii") as fh:
                if fh.read().strip() != "connected":
                    continue
            with open(path, encoding="ascii") as fh:
                return fh.read().strip()
        except OSError:
            continue
    return None


def screen_blanked_now():
    """屏幕现在是不是真的关着——读内核态，不读自己记的账。

    进程重启后内存里的 _screen_blanked 是空的，而屏幕可能本来是关的；
    不同步就会出现「按键唤不醒」或者「明明关着却以为亮着」。
    """
    return (dpms_state() or "").strip().lower() == "off"


def _cage_ctl_power(on):
    """让随包 cage 直接关/开 HDMI 输出（cage 持有 DRM master，包用户即可）。

    Xwayland 没有 DPMS 扩展，xset 在包用户 cage 会话里是空操作；cage 控制
    socket 由 tools/cage-src 的 ctl.c 提供，成功返回 True。
    """
    path = os.environ.get("FNTV_CAGE_CTL") or "/run/fntv/cage-ctl.sock"
    try:
        import socket as _socket
        with _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM) as s:
            s.settimeout(1.0)
            s.connect(path)
            s.sendall(b"on\n" if on else b"off\n")
            resp = s.recv(32)
        if resp.startswith(b"ok"):
            return True
        print("[tv] cage 控制 socket 返回异常：%r" % (resp,), flush=True)
        return False
    except OSError:
        return False


def set_dpms(on):
    """真开 / 真关显示器输出。"""
    # 新架构：cage 直接执行输出 disable/enable（DRM DPMS Off/On）。
    if _cage_ctl_power(on):
        return True
    # 旧 Xorg 会话兼容兜底（无 cage 控制 socket 时）。
    try:
        subprocess.run(["xset", "dpms", "force", "on" if on else "off"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=5)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def reset_x_saver():
    """把 X 的 screen saver 复位（deactivate）。

    为什么唤醒时一定要复位：X 的 saver 层不是独立的，它**会往 DPMS 层写一笔**。
    真机实测（2026-11-20，目标机 192.168.1.20，HDMI-A-1）：
        xset s activate  ->  saver=On，紧接着
                             /sys/class/drm/card1-HDMI-A-1/dpms 从 On 变 Off
    也就是说「关一次屏」在 X 内部是两层联动，只 force dpms on 而不复位 saver，
    会留下一个还处于激活态的 saver：下一次输入、下一次 tick 都可能再触发一遍，
    表现为「明明按了，屏幕又黑回去 / 要多按几下」。
    """
    try:
        subprocess.run(["xset", "s", "reset"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=5)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def disable_x_auto_blank():
    """关掉 X 自带的两套自动黑屏（DPMS 超时 + Screen Saver 超时），
    统一由启动器按「无操作 + 无视频」决定。

    X 的超时只认输入事件：看两小时电影一直不碰遥控器，屏幕照样黑 —— 这正是
    必须接管的原因。但接管必须**接管干净**：

    · `xset dpms 0 0 0` 只把 DPMS 的三个超时设 0（表示不自动触发该状态，
      不是「立刻」）。DPMS 扩展仍然可用，所以 set_dpms() 的 force on/off 照常有效。
    · 但只做这一条是**不够的**：`xset q` 里 Screen Saver 段原本是
      `prefer blanking: yes  timeout: 600  cycle: 600`，闲置 10 分钟照样激活
      saver，而 saver 激活会连带把 DPMS 打成 Off（见 reset_x_saver 的实测）。
      于是关屏变成「saver + DPMS」两层同时生效，恢复却只解一层 —— 这就是
      「唤醒要按好几下」的来源。`xset s off` 把 timeout 清零、state 变成
      Disabled，只留启动器这一层。
    · `xset s off` 不影响 x_idle_ms()：真机实测关掉 saver 之后
      XScreenSaverQueryInfo 的 idle 仍在正常增长（26.9s -> 31.0s），
      所以「最后操作时间」这个判据不受影响。

    返回值只反映 DPMS 那一条是否成功（saver 那一条失败也不致命：最多退化成
    「两层」的旧行为，不会把关屏搞坏）。
    """
    ok = False
    try:
        subprocess.run(["xset", "dpms", "0", "0", "0"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=5)
        ok = True
    except (OSError, subprocess.SubprocessError):
        ok = False
    try:
        subprocess.run(["xset", "s", "off"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=5)
    except (OSError, subprocess.SubprocessError):
        pass
    return ok


# 旧名保留：1.9.66 及以前的测试与排障脚本按这个名字调用。
disable_x_dpms_timer = disable_x_auto_blank


SCREEN_MIN_WIDTH = 320
SCREEN_MIN_HEIGHT = 200


def valid_screen_geometry(geo):
    """Qt 看到的屏幕尺寸是否可用于铺桌面。

    Xorg 在 HDMI 未接入/未点亮时启动，会建一个无 CRTC 的 1024x768 假屏幕；
    等显示器后来接入，Qt 6 的 XCB 插件在 RandR monitor 列表为空时会给出
    geometry=0x0 的假 QScreen。把这个 0x0 直接交给 setGeometry()/resize()，
    X 窗口会缩成 2x2（只剩边框），整屏就成灰底/控制台画面了。
    """
    try:
        return bool(geo is not None
                    and geo.width() >= SCREEN_MIN_WIDTH
                    and geo.height() >= SCREEN_MIN_HEIGHT)
    except (AttributeError, TypeError, RuntimeError):
        return False


def display_output_ready():
    """是否至少有一路 connected 的 DRM 输出处于 enabled。"""
    try:
        for status_path in sorted(glob.glob("/sys/class/drm/card*-*/status")):
            try:
                with open(status_path, encoding="ascii") as fh:
                    if fh.read().strip() != "connected":
                        continue
                enabled_path = os.path.join(
                    os.path.dirname(status_path), "enabled")
                with open(enabled_path, encoding="ascii") as fh:
                    if fh.read().strip() == "enabled":
                        return True
            except OSError:
                continue
    except OSError:
        pass
    return False


def display_status_needs_enable():
    """内核里已有 connected 输出、但没有任何一路 enabled（X 没把 CRTC 点起来）。"""
    connected_any = False
    try:
        for status_path in sorted(glob.glob("/sys/class/drm/card*-*/status")):
            try:
                with open(status_path, encoding="ascii") as fh:
                    if fh.read().strip() != "connected":
                        continue
                connected_any = True
                enabled_path = os.path.join(
                    os.path.dirname(status_path), "enabled")
                with open(enabled_path, encoding="ascii") as fh:
                    if fh.read().strip() == "enabled":
                        return False
            except OSError:
                continue
    except OSError:
        pass
    return connected_any


def parse_xrandr_outputs(text):
    """解析 xrandr --query 输出，返回每个输出的连接/激活状态。"""
    outputs = []
    cur = None
    for line in (text or "").splitlines():
        if line and not line[0].isspace():
            parts = line.split()
            if len(parts) >= 2 and parts[1] in ("connected", "disconnected"):
                cur = {
                    "name": parts[0],
                    "connected": parts[1] == "connected",
                    "active": bool(re.search(
                        r"\b\d+x\d+\+\d+\+\d+\b", line)),
                    "current_mode": False,
                    "preferred": None,
                }
                outputs.append(cur)
            else:
                cur = None
            continue
        if cur is None:
            continue
        s = line.strip()
        if not s or " " not in s:
            continue
        tok = s.split()[0]
        if not re.match(r"^\d+x\d+$", tok):
            continue
        if "*" in s:
            cur["current_mode"] = True
        if "+" in s and cur["preferred"] is None:
            cur["preferred"] = tok
    for out in outputs:
        out["active"] = bool(out["active"] and out["current_mode"])
    return outputs


def ensure_display_outputs(log=print):
    """把 connected 但没激活的输出用 xrandr --auto 点亮。

    Xorg 在显示器没接上时启动：开机后 X 只建了 1024x768 的假 frame buffer，
    之后显示器接入（内核 detected connected）Xorg 不会自动给 CRTC 配模式，
    输出一直停在 enabled=disabled，显示器只能显示控制台。这里按 xrandr 的
    实际状态把这种输出自动点起来（优先 --auto，不行就试 preferred mode）。
    """
    try:
        q = subprocess.run(["xrandr", "--query"], capture_output=True,
                           text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return False
    if q.returncode != 0:
        return False
    outputs = parse_xrandr_outputs(q.stdout)
    if any(o["connected"] and o["active"] for o in outputs):
        return False
    targets = [o for o in outputs
               if o["connected"] and not o["active"]]
    if not targets:
        return False
    recovered = False
    for out in targets:
        name = out["name"]
        cmds = [["xrandr", "--output", name, "--auto"]]
        if out["preferred"]:
            cmds.append(["xrandr", "--output", name,
                         "--mode", out["preferred"]])
        for cmd in cmds:
            try:
                r = subprocess.run(cmd, capture_output=True, text=True,
                                   timeout=8)
            except (OSError, subprocess.SubprocessError):
                continue
            if r.returncode == 0:
                recovered = True
                if callable(log):
                    try:
                        log("输出 %s 已自动启用（%s）" % (name, " ".join(cmd[1:])))
                    except Exception:
                        pass
                break
    return recovered


def set_root_black():
    """把 X 根窗口刷成黑色。

    TV 会话里没有桌面管理器画壁纸，根窗口就是 X 的默认灰色织纹；只要某个瞬间
    没有任何窗口盖住屏幕（切原生应用时先 hide、应用还没建窗；退出时旧窗口已
    销毁、启动器还没 show），用户看到的就是那片灰。灰改成黑之后，同一段空档
    看起来像正常的黑场过渡，而不是"灰屏卡住"。
    """
    try:
        subprocess.run(["xsetroot", "-solid", "#000000"],
                       capture_output=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        pass


# ---------------------------------------------------------------- 显示模式
# 规则与解析都在 tv_display.py（面板也用同一份），这里只负责「读 xrandr、
# 调 xrandr、打日志」。模块没部署上时宁可什么都不做，也不能让桌面起不来。
try:
    import tv_display as _disp
except Exception as _disp_exc:                 # noqa: BLE001 — 缺模块不挡桌面
    _disp = None
    print("[tv] 显示模式模块缺失：%r（本次不调整分辨率）" % (_disp_exc,), flush=True)

PLAYBACK_MODE = getattr(_disp, "PLAYBACK_MODE", "1920x1080")
PLAYBACK_RATE = getattr(_disp, "PLAYBACK_RATE", 60.0)
DISPLAY_CONF = getattr(_disp, "DISPLAY_CONF", "/usr/local/share/fnos-tv/display.json")


def _xrandr_text():
    """`xrandr` 原文（带刷新率与 * / + 标记）；拿不到就空串。"""
    try:
        proc = subprocess.run(["xrandr"], capture_output=True, text=True, timeout=10)
        return proc.stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def desired_display_mode():
    """auto（默认）/ max / WxH@hz / WxH / off —— 面板配置 > 环境变量。"""
    if _disp is None:
        return "auto"
    return _disp.desired_mode(_disp.read_conf(DISPLAY_CONF), os.environ)


def display_status():
    """当前输出/档位/可选档位（面板也自己算一份，这里给日志与调试用）。"""
    if _disp is None:
        return {}
    outs = _disp.parse_xrandr_modes(_xrandr_text())
    name, info = _disp.find_output(outs)
    if not info:
        return {}
    cur = info.get("current") or (None, None)
    return {
        "output": name, "current": cur[0], "rate": cur[1],
        "preferred": info.get("preferred"),
        "modes": [{"res": res, "rates": [r[0] for r in rates]}
                  for res, rates in info.get("modes") or []],
        "want": desired_display_mode(),
    }


def apply_display_mode(quiet=False):
    """按 auto / 手动档位设一次输出模式；已经在目标档位就不动。

    为什么「不动」：多下一次 modeset 会整块屏重配置一次，用户看到的就是
    「屏在晃」。启动、3 秒复查、退出应用三条路都会走到这里。
    """
    if _disp is None:
        return False
    want = desired_display_mode()
    if want.lower() in ("off", "keep", "none", "0"):
        return False
    decision = _disp.decide(_disp.parse_xrandr_modes(_xrandr_text()), want)
    if not decision["res"]:
        if not quiet and decision["why"]:
            print("[tv] 显示模式：%r 没有可用档位，保持现状" % (want,), flush=True)
        return False
    if not decision["switch"]:
        return False
    args = ["xrandr", "--output", decision["output"], "--mode", decision["res"]]
    if decision["hz"]:
        args += ["--rate", "%.2f" % decision["hz"]]
    try:
        subprocess.run(args, capture_output=True, text=True, timeout=15)
        if not quiet:
            cur = decision["current"]
            print("[tv] 显示模式：%s -> %s@%s（%s）"
                  % (("%s@%g" % cur) if cur[0] else "?", decision["res"],
                     ("%g" % decision["hz"]) if decision["hz"] else "?", decision["why"]),
                  flush=True)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def enter_playback_mode():
    """进应用前把输出降到 1080p60 —— 只在当前档位撑不住的时候降。

    旧实现无条件降：4K60 的机器每进一次应用就黑一下、退出再黑回来。现在先看
    当前刷新率，≥50Hz 就不动（桌面和应用同一模式）；只有 4K30 / 1080i 这类
    档位才降到 1080p60 播。返回 True 表示确实切了，退出时要恢复。
    """
    if _disp is None:
        return False
    outs = _disp.parse_xrandr_modes(_xrandr_text())
    target = _disp.playback_fallback(outs)
    if not target:
        return False
    name, _info = _disp.find_output(outs)
    res, hz = target
    try:
        subprocess.run(["xrandr", "--output", name, "--mode", res,
                        "--rate", "%.2f" % hz],
                       capture_output=True, text=True, timeout=10)
        print("[tv] 播放模式：-> %s@%g" % (res, hz), flush=True)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def ensure_widescreen():
    """保留这个名字给老的调用点：现在一律按 tv_display 的自动规则设一次。

    4K60 屏自动 4K60、4K30 屏自动 1080p60、4:3 老屏用 preferred；切不动就
    保持现状，不报错。
    """
    try:
        apply_display_mode()
    except Exception as exc:                   # 任何异常都不该拦着桌面起来
        print("[tv] 设置显示模式失败：%r" % (exc,), flush=True)
