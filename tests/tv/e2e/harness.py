#!/usr/bin/env python3
"""fnos TV 启动器测试夹具。

设计原则：
- 真按键：用 xdotool 注入真实 X 按键，走 X → Qt 的完整链路。直接调
  keyPressEvent() 只能测到一半，测不到 QShortcut / Chromium 抢键这些
  真机上出现过的竞争（1.5.31 的递归、1.5.40 的 NameError 都是这样漏掉的）。
- 真状态：启动器在 FNOS_TV_TEST=1 时开 127.0.0.1:9334/state，返回页面、
  焦点、键盘可见性、按键处理计数。截图只能证明"画面变了"，证明不了
  "键盘还开着但已经回到主页"这类不可用状态。
- 隔离：独立 Xvfb 显示 + 临时 HOME + 临时 tv_apps.json，绝不碰 :0 上的
  真实桌面会话，也不改 /var/apps 下的真实配置。
"""

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from PIL import Image, ImageChops, ImageStat

REPO = Path(__file__).resolve().parents[3]
LAUNCHER = REPO / "app" / "server" / "fnos-tv-launcher.py"
PAGE_DIR = Path(__file__).resolve().parent / "page"

# 慢设备（低功耗 NAS、Xvfb 软件渲染）上 Qt/Chromium 的事件往返比开发机慢
# 数倍，固定超时会假失败。FNOS_E2E_TIME_SCALE 把所有「等待」超时按倍率
# 放大；默认 1，开发机行为不变。
TIME_SCALE = max(1.0, float(os.environ.get("FNOS_E2E_TIME_SCALE", "1") or 1))

FOCUS_BLUE = (74, 163, 255)      # 主页/列表页焦点描边 #4aa3ff
KBD_FOCUS_YELLOW = (255, 221, 0)  # 键盘高亮 #ffdd00


def _free_display(preferred=":97"):
    """挑一个没被占用的 X 显示号。"""
    base = int(preferred.lstrip(":"))
    for n in range(base, base + 20):
        if not os.path.exists("/tmp/.X%d-lock" % n):
            return ":%d" % n
    raise RuntimeError("没有空闲的 X 显示号")


def _free_tcp_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _wait_port(port, timeout=5.0):
    deadline = time.time() + timeout * TIME_SCALE
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return True
        except OSError:
            time.sleep(0.05)
    return False


class TV:
    """一个隔离的 TV 会话实例。"""

    def __init__(self, keep_shots=None):
        self.display = _free_display()
        self.tmp = Path(tempfile.mkdtemp(prefix="tvtest-"))
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.shots = Path(keep_shots) if keep_shots else self.tmp / "shots"
        self.shots.mkdir(parents=True, exist_ok=True)
        self.bridge_port = _free_tcp_port()
        self.http_port = 0
        self.log = self.tmp / "launcher.log"
        self._xvfb = None
        self._wm = None
        self._http = None
        self._proc = None
        self.shot_seq = 0

    # ---- 生命周期
    def start(self, apps=None, extra_conf=None, timeout=20):
        # 1) 独立的 X 显示
        self._xvfb = subprocess.Popen(
            ["Xvfb", self.display, "-screen", "0", "1920x1080x24", "-nolisten", "tcp"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        if not self._wait_x(timeout=8 * TIME_SCALE):
            raise RuntimeError("Xvfb 没起来：%s" % self.display)

        # 真机会话链是 openbox + 启动器。Xvfb 里没有窗口管理器时，Qt 的
        # showFullScreen() 只发 _NET_WM_STATE_FULLSCREEN 给 WM，没人处理就
        # 停在 sizeHint（302x315），跟真机形态完全不同。所以测试也起一个
        # openbox，保证"全屏 + 焦点"这两个前提和真机一致。
        self._wm = subprocess.Popen(["openbox"], env=dict(os.environ, DISPLAY=self.display),
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    start_new_session=True)
        time.sleep(0.8)

        # 2) 本地测试页（不依赖真实 NAS，断言才稳定）
        self.http_port = _free_tcp_port()
        srv = subprocess.Popen(
            [sys.executable, "-m", "http.server", str(self.http_port), "--bind", "127.0.0.1",
             "--directory", str(PAGE_DIR)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        self._http = srv
        if not _wait_port(self.http_port, timeout=5):
            raise RuntimeError("测试页 http 服务没起来")
        url = "http://127.0.0.1:%d/index.html" % self.http_port

        base = "http://127.0.0.1:%d" % self.http_port
        if apps is None:      # 注意：[] 是合法输入（空清单用例），不能用 or
            apps = [{"name": "测试页", "url": base + "/index.html", "icon": ""}]
        # 允许用例用 PAGE 占位符指向测试页（端口在运行期才确定）
        apps = [dict(a, url=str(a.get("url", "")).replace("PAGE", base)) for a in apps]
        conf = {"nas_url": "", "hwaccel": True, "apps": apps}
        if extra_conf:
            conf.update(extra_conf)
        conf_path = self.tmp / "tv_apps.json"
        conf_path.write_text(json.dumps(conf, ensure_ascii=False), encoding="utf-8")

        # 3) 启动器
        env = dict(os.environ)
        env.update({
            "DISPLAY": self.display,
            "HOME": str(self.home),
            "FNOS_TV_CONF": str(conf_path),
            "FNOS_TV_TEST": "1",
            "FNOS_TV_TEST_PORT": str(self.bridge_port),
            "FNOS_TV_ASSETS": str(REPO / "app" / "server" / "tv-assets"),
            "QTWEBENGINE_DISABLE_SANDBOX": "1",
            "QT_QPA_PLATFORM": "xcb",
            "XDG_RUNTIME_DIR": str(self.tmp / "run"),
            "LANG": "C.UTF-8",
        })
        (self.tmp / "run").mkdir(exist_ok=True)
        os.chmod(str(self.tmp / "run"), 0o700)
        fh = open(self.log, "wb")
        self._proc = subprocess.Popen(
            [sys.executable, str(LAUNCHER)], env=env, cwd=str(self.tmp),
            stdout=fh, stderr=subprocess.STDOUT, start_new_session=True)
        self._logfh = fh

        # 4) 等状态口就绪（=窗口已渲染、probe 已监听）。
        #    必须核对 pid：端口是随机分配的，但要防止串到别的会话上。
        if not _wait_port(self.bridge_port, timeout=timeout * TIME_SCALE):
            raise RuntimeError("状态口没起来，日志：\n%s" % self.tail_log())
        deadline = time.time() + timeout * TIME_SCALE
        while time.time() < deadline:
            if self.state().get("pid") == self._proc.pid:
                break
            time.sleep(0.1)
        else:
            raise RuntimeError("状态口 pid 不匹配（可能串到别的会话），日志：\n%s" % self.tail_log())
        # 无窗口管理器：把指针放进窗口，X 才会把按键发给它
        self.xdotool(["mousemove", "960", "540"])
        time.sleep(0.6)
        return self

    def _wait_x(self, timeout=8):
        deadline = time.time() + timeout * TIME_SCALE
        while time.time() < deadline:
            r = subprocess.run(["xdpyinfo", "-display", self.display],
                               capture_output=True)
            if r.returncode == 0:
                return True
            time.sleep(0.1)
        return False

    def stop(self):
        if self._proc and self._proc.poll() is None:
            try:
                os.killpg(os.getpgid(self._proc.pid), signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass
            try:
                self._proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(os.getpgid(self._proc.pid), signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
        for p in (self._wm, self._http, self._xvfb):
            if p and p.poll() is None:
                try:
                    os.killpg(os.getpgid(p.pid), signal.SIGTERM)
                except (ProcessLookupError, PermissionError):
                    pass
        try:
            self._logfh.close()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.stop()

    # ---- 输入
    def xdotool(self, args, timeout=10):
        return subprocess.run(["xdotool"] + args, capture_output=True, text=True,
                              timeout=timeout * TIME_SCALE, env=dict(os.environ, DISPLAY=self.display))

    def key(self, name, repeat=1, delay=60, settle=0.25):
        for _ in range(repeat):
            self.xdotool(["key", "--clearmodifiers", name])
            time.sleep(delay / 1000.0)
        time.sleep(settle)

    def keys(self, names, delay=0.3):
        for n in names:
            self.key(n)
            time.sleep(delay)

    def go_home(self, tries=10):
        """回到主页且键盘收起——所有用例的统一起点。"""
        for _ in range(tries):
            st = self.state()
            if st.get("page") == "home" and not st.get("kbd"):
                return st
            self.key("Escape", settle=0.12)
        raise AssertionError("回不到主页，最后状态：%s" % json.dumps(self.state(), ensure_ascii=False))

    def focus_first(self):
        """主页焦点固定到第一张卡片（左键 clamp 到底）。"""
        self.go_home()
        self.key("Left", repeat=8, settle=0.12)
        return self.state()

    def open_first_app(self):
        self.focus_first()
        self.key("Return")
        return self.wait_state(lambda s: s.get("page") == "web", what="打开应用")

    # ---- 观测
    def state(self):
        try:
            with urllib.request.urlopen(
                    "http://127.0.0.1:%d/state" % self.bridge_port, timeout=2 * TIME_SCALE) as r:
                return json.loads(r.read().decode("utf-8"))
        except (urllib.error.URLError, OSError, ValueError):
            return {}

    def wait_state(self, pred, timeout=5.0, what="条件"):
        deadline = time.time() + timeout * TIME_SCALE
        last = {}
        while time.time() < deadline:
            last = self.state()
            if last and pred(last):
                return last
            time.sleep(0.1)
        raise AssertionError("等待「%s」超时，最后状态：%s" % (what, json.dumps(last, ensure_ascii=False)))

    def rss_mb(self):
        """主进程 RSS（MB）。子进程内存另算，这里只看启动器自身有没有漏。"""
        try:
            txt = Path("/proc/%d/status" % self._proc.pid).read_text()
            for line in txt.splitlines():
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024.0
        except (OSError, AttributeError):
            pass
        return 0.0

    def alive(self):
        return self._proc is not None and self._proc.poll() is None

    def exit_code(self):
        return None if self._proc is None else self._proc.poll()

    def tail_log(self, n=60):
        try:
            return self.log.read_text(encoding="utf-8", errors="replace")[-8000:]
        except OSError:
            return ""

    def tracebacks(self):
        txt = self.tail_log(0)
        return [ln for ln in txt.splitlines()
                if "Traceback" in ln or "RecursionError" in ln or "Fatal Python" in ln]

    # ---- 截图与像素判据
    def shot(self, name="shot"):
        self.shot_seq += 1
        path = self.shots / ("%02d-%s.png" % (self.shot_seq, name))
        subprocess.run(["import", "-display", self.display, "-window", "root",
                        str(path)], capture_output=True, timeout=15 * TIME_SCALE)
        return path

    @staticmethod
    def brightness(path):
        img = Image.open(path).convert("L")
        return ImageStat.Stat(img).mean[0]

    @staticmethod
    def color_pixels(path, rgb, tol=26):
        """数出接近指定颜色的像素个数（焦点描边判据）。"""
        img = Image.open(path).convert("RGB")
        px = img.load()
        w, h = img.size
        n = 0
        step = 2   # 隔点采样，够用且快
        for y in range(0, h, step):
            for x in range(0, w, step):
                r, g, b = px[x, y]
                if abs(r - rgb[0]) <= tol and abs(g - rgb[1]) <= tol and abs(b - rgb[2]) <= tol:
                    n += 1
        return n

    @staticmethod
    def diff(a, b):
        ia = Image.open(a).convert("RGB")
        ib = Image.open(b).convert("RGB")
        if ia.size != ib.size:
            ib = ib.resize(ia.size)
        stat = ImageStat.Stat(ImageChops.difference(ia, ib))
        return sum(stat.rms) / 3.0

    def assert_alive(self):
        assert self.alive(), ("启动器已退出（exit=%s），日志：\n%s"
                              % (self.exit_code(), self.tail_log()))

    def assert_no_traceback(self):
        tb = self.tracebacks()
        assert not tb, "启动器日志出现异常：\n%s\n%s" % ("\n".join(tb[:5]), self.tail_log())

    def assert_not_black(self, shot, min_mean=12):
        m = self.brightness(shot)
        assert m > min_mean, "画面疑似黑屏（平均亮度 %.1f）: %s" % (m, shot)

    def assert_focus_visible(self, shot, min_pixels=40):
        n = self.color_pixels(shot, FOCUS_BLUE)
        assert n >= min_pixels, "看不到焦点描边（#4aa3ff 像素 %d）: %s" % (n, shot)
