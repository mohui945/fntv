#!/usr/bin/env python3
"""原生播放接管：浏览器播不了的视频（H.265/HEVC 等）交给 mpv 播。

背景
----
TV 桌面跑在 QtWebEngine（Chromium 102）里，内置 ffmpeg 没有 HEVC 解码器：
canPlayType('video/mp4; codecs="hvc1"') 返回空串，实际播放报
DEMUXER_ERROR_NO_SUPPORTED_STREAMS。而这台机器的硬件是支持的
（Vega 8 的 VA-API 有 HEVCMain/Main10），mpv 用 --hwdec=auto-safe 能硬解。

链路
----
1. 注入脚本（文档创建阶段就注入，不能等 loadFinished——autoplay 的错误事件
   往往更早）盯住 <video> 的 error：编码不支持且 src 是 http(s) 直链时，
   用自定义协议 fnosnative://play?u=<b64>&t=<秒> 请求接管。
2. 启动器收到请求起 mpv：自己开全屏窗口 + --ontop（不能用 --wid 嵌进启动器
   窗口——Qt 的合成面会盖住 mpv 的子窗口，实测黑屏）。
3. 遥控器按键此时由 mpv 处理（--input-conf 里绑好了）：OK 暂停、左右 ±10s、
   上下 ±60s、返回退出。退出后启动器收回焦点，页面原样保留。
4. 位置记忆用 mpv 自带的 --save-position-on-quit：同一个视频下次接着播。

MSE（blob:）流媒体无法把片段交给外部播放器，这种情况只提示「浏览器解码不了」。
"""

import base64
import ctypes
import ctypes.util
import json
import os
import shutil
import socket
import stat
import subprocess
import tempfile
import time
import urllib.parse

try:
    from vaapi_gpu import select_decoder, present_args
except ImportError:                       # 独立调试时没有同级模块
    def select_decoder():
        return {"hwdec": "auto-safe", "device": "", "env": {}}

    def present_args():
        return ["--x11-present=no", "--opengl-swapinterval=0"]

from PyQt6.QtCore import QBuffer, QByteArray, QIODevice, QObject, QTimer, QUrl
from PyQt6.QtWebEngineCore import (
    QWebEngineUrlRequestInterceptor,
    QWebEngineUrlScheme,
    QWebEngineUrlSchemeHandler,
)

MPV = shutil.which("mpv") or "/usr/bin/mpv"
SCHEME = b"fnosnative"


def _shape_input_pass_through(wid):
    """把窗口的输入区域清空（XShape ShapeInput ← 空矩形集）。

    审计 2026-11-24：这里原来 `from Xlib import ...`，但离线包里没有
    python3-xlib，干净机器上 import 直接失败且被静默吞掉，mpv 覆盖层
    永远压在网页上、视频区域内的控件点不到。改用 ctypes 直接调
    libX11/libXext，与 tv_volume.py 的抓键方案保持一致，不再依赖 Xlib。
    """
    if not wid:
        return False
    libx11 = None
    try:
        libx11 = ctypes.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
        libxext = ctypes.CDLL(ctypes.util.find_library("Xext") or "libXext.so.6")
    except OSError as exc:
        print("[overlay] 加载 X11/Xext 失败：%r" % (exc,), flush=True)
        return False
    try:
        libx11.XOpenDisplay.restype = ctypes.c_void_p
        libx11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        dpy = libx11.XOpenDisplay(None)
        if not dpy:
            print("[overlay] 无法连接 X display", flush=True)
            return False
        try:
            # XShapeCombineRectangles(Display*, Window, kind, x_off, y_off,
            #                         XRectangle*, n_rects, operation, ordering)
            libxext.XShapeCombineRectangles.restype = None
            libxext.XShapeCombineRectangles.argtypes = [
                ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int,
                ctypes.c_int, ctypes.c_int, ctypes.c_void_p,
                ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ]
            # ShapeInput=2, ShapeSet=0, Unsorted=0, 矩形数 0 => 输入区域为空
            libxext.XShapeCombineRectangles(
                dpy, ctypes.c_ulong(int(wid)), 2, 0, 0, None, 0, 0, 0)
            libx11.XSync(dpy, 0)
            return True
        finally:
            libx11.XCloseDisplay(dpy)
    except Exception as exc:      # noqa: BLE001
        print("[overlay] 设置输入穿透失败：%r" % (exc,), flush=True)
        return False


def _private_dir(*candidates):
    """取一个「只属于当前用户」的私有目录，取不到返回空串。

    为什么不再用 /tmp/fnos-tv-mpv-input.conf 这类固定路径：/tmp 全局可写，
    本机任何用户都能先把它做成符号链接。播放器是以桌面用户身份跑的，一旦
    命中别人的链接，写入就变成覆盖任意文件（阻断/提权）。这里改成私有目录
    + 0700，并且拒绝符号链接和他人属主。
    """
    uid = os.geteuid()
    for path in candidates:
        if not path:
            continue
        try:
            os.makedirs(path, mode=0o700, exist_ok=True)
            st = os.lstat(path)
        except OSError:
            continue
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            continue
        if st.st_uid not in (0, uid):
            continue
        try:
            os.chmod(path, 0o700)
        except OSError:
            continue
        return path
    return ""


def _runtime_root():
    xdg = (os.environ.get("XDG_RUNTIME_DIR") or "").strip()
    root = _private_dir(os.path.join(xdg, "fnos-tv-mpv") if xdg else "",
                        "/run/user/%d/fnos-tv-mpv" % os.geteuid())
    if root:
        return root
    try:                       # 最后兜底：mkdtemp 本身就是 0700 且名字不可猜
        return tempfile.mkdtemp(prefix="fnos-tv-mpv-")
    except OSError:
        return ""


def _cache_root():
    home = os.path.expanduser("~")
    if not home or home == "~":
        return ""
    return _private_dir(os.path.join(home, ".cache", "fnos-tv-mpv"))


_RUN_DIR = _runtime_root()
_CACHE_DIR = _cache_root() or _RUN_DIR

SOCK_PATH = (os.path.join(_RUN_DIR, "mpv-%d.sock" % os.getpid())
             if _RUN_DIR else "/tmp/fnos-tv-mpv-%d.sock" % os.getpid())
INPUT_CONF = os.path.join(_RUN_DIR, "input.conf") if _RUN_DIR else \
    "/tmp/fnos-tv-mpv-input.conf"
MPV_LOG = os.path.join(_RUN_DIR, "mpv.log") if _RUN_DIR else "/tmp/fnos-tv-mpv.log"
# 播放位置记忆要跨会话/重启保留，所以放 ~/.cache 而不是 tmpfs
WATCH_LATER = os.path.join(_CACHE_DIR, "watch-later") if _CACHE_DIR else \
    "/var/tmp/fnos-tv-mpv-watch-later"

# 遥控器按键绑定：原生播放期间焦点在 mpv 自己的窗口上，只能由 mpv 处理
# 左右/上下 = 快退快进（按住会连续触发，等效加速）；OK = 暂停；ESC = 退出。
# 返回键（XF86Back）mpv 0.35 不认识，由启动器在 X 层抓（见 _grab_player_back）。
# 每个按键都 poke 一下我们自己的控制条（fnos_osc.lua）：自带 OSC 在电视上
# 只剩一条细线，真机反馈「简陋」，所以换成自绘底栏。
INPUT_CONF_BODY = """ENTER cycle pause ; script-message fnos-osc-poke
KP_ENTER cycle pause ; script-message fnos-osc-poke
SPACE cycle pause ; script-message fnos-osc-poke
ESC quit
LEFT seek -10 ; script-message fnos-osc-poke
RIGHT seek 10 ; script-message fnos-osc-poke
UP seek 60 ; script-message fnos-osc-poke
DOWN seek -60 ; script-message fnos-osc-poke
MENU script-message fnos-osc-poke
"""

# 自绘控制条脚本。跟 native_player.py 一起部署在 /usr/local/bin。
OSC_LUA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fnos_osc.lua")

BASE_ARGS = [
    "--no-config",
    # 自己开全屏窗口：--wid 嵌入会被 Qt 的合成面盖住（实测黑屏）
    "--fullscreen",
    "--ontop",
    "--no-border",
    "--focus-on-open=yes",
    "--input-conf=" + INPUT_CONF,
    "--vo=gpu",
    # 同直播：有 WAYLAND_DISPLAY 时 mpv 会自动选 Wayland 后端，另建独立
    # Wayland 窗口且 xdotool 找不到它的 X 窗口（输入穿透/定位/焦点守护全失效）。
    "--gpu-context=x11egl",
    *present_args(),
    "--hwdec=auto-safe",          # Vega 8: hevc-vaapi 硬解
    # 关掉 mpv 自带 OSC，换 fnos_osc.lua 画的电视底栏（片名/进度/时间/暂停）
    "--osc=no",
    "--osd-bar=no",               # 自带那条细进度条也不要了，全部交给 fnos_osc.lua
    "--script=" + OSC_LUA,
    "--osd-level=1",
    "--osd-font-size=42",
    "--osd-duration=1500",
    "--cache=yes",
    "--demuxer-max-bytes=512MiB",
    "--demuxer-readahead-secs=30",
    "--network-timeout=15",
    "--keep-open=no",
    "--no-input-terminal",
    # 位置记忆：同一个视频下次从上次的位置继续
    "--save-position-on-quit=yes",
    "--watch-later-directory=" + WATCH_LATER,
    "--msg-level=all=warn",
]

HOOK_JS = r"""
(function(){
  if (window.__fnosNativeHook) return;
  window.__fnosNativeHook = true;

  function handoff(url, t) {
    try {
      var b = btoa(unescape(encodeURIComponent(url)));
      var f = document.createElement('iframe');
      f.style.cssText = 'display:none;width:0;height:0;border:0';
      f.src = 'fnosnative://play?u=' + encodeURIComponent(b) + '&t=' + Math.floor(t || 0);
      (document.body || document.documentElement).appendChild(f);
      setTimeout(function(){ try { f.remove(); } catch(e){} }, 2000);
    } catch (e) {}
  }

  function unsupported(v) {
    var s = (v.currentSrc || v.src || '');
    if (!/^https?:/i.test(s)) return false;
    if (v.error && (v.error.code === 4 || v.error.code === 3)) return true;
    var msg = (v.error && v.error.message) || '';
    return /no supported streams|DEMUXER_ERROR|MEDIA_ERR_SRC_NOT_SUPPORTED/i.test(msg);
  }

  // ---- 媒体地址嗅探 + MSE 卡死看门狗 ----
  // MSE 播放器（hls.js 等）出错时 <video>.error 一直是 null，只有 blob: 源卡住，
  // 拿不到任何可以交给 mpv 的地址。这里把页面请求过的 m3u8/直链记下来，卡住
  // 超过 10 秒就把最近的那个流地址交给原生播放器（mpv 自己能播 HLS）。
  window.__fnosMedia = window.__fnosMedia || [];
  function noteMedia(u) {
    try {
      if (!u || typeof u !== 'string') return;
      // 相对地址要解析成绝对地址（hls.js 常见传相对路径，直接判断 ^https?: 会漏）
      try { u = new URL(u, location.href).href; } catch (e) { return; }
      if (!/^https?:/i.test(u)) return;
      if (!/\.(m3u8|mpd|mp4|mkv|webm|ts|flv|mov)(\?|#|$)/i.test(u)) return;
      var arr = window.__fnosMedia;
      if (arr[arr.length - 1] === u) return;
      arr.push(u);
      if (arr.length > 8) arr.shift();
    } catch (e) {}
  }
  try {
    var _f = window.fetch;
    if (_f) {
      window.fetch = function(input) {
        try { noteMedia(typeof input === 'string' ? input : (input && input.url)); } catch (e) {}
        return _f.apply(this, arguments);
      };
    }
  } catch (e) {}
  try {
    var _xo = XMLHttpRequest.prototype.open;
    XMLHttpRequest.prototype.open = function(m, u) {
      try { noteMedia(u); } catch (e) {}
      return _xo.apply(this, arguments);
    };
  } catch (e) {}

  function bestMediaUrl() {
    var arr = window.__fnosMedia || [];
    for (var i = arr.length - 1; i >= 0; i--) {
      if (/\.(m3u8|mpd)(\?|#|$)/i.test(arr[i])) return arr[i];
    }
    // 兜底：从 Resource Timing 里翻（有些播放器用 <script>/worker 拉流，
    // 抓不到 fetch/XHR）
    try {
      var rs = performance.getEntriesByType('resource') || [];
      for (var j = rs.length - 1; j >= 0; j--) {
        if (/\.(m3u8|mpd)(\?|#|$)/i.test(rs[j].name)) return rs[j].name;
      }
    } catch (e) {}
    return arr.length ? arr[arr.length - 1] : '';
  }

  var _stallSince = 0, _handedUrl = '';
  setInterval(function() {
    try {
      if (window.__fnosShim && window.__fnosShim.active) return;  // 叠层已在播
      var vs = document.querySelectorAll('video');
      for (var i = 0; i < vs.length; i++) {
        var v = vs[i];
        var s = v.currentSrc || v.src || '';
        if (!/^blob:/i.test(s)) continue;          // 直链由 error 事件处理
        // 情况一：MSE「有声音没画面」——音频轨解得了、视频轨（HEVC）解不了，
        // 表现为 currentTime 在走、videoWidth 一直是 0。比卡死更常见，先抓这个。
        if (!v.paused && (v.currentTime || 0) > 1.2 && (v.videoWidth || 0) === 0) {
          var starved = bestMediaUrl();
          if (starved && starved !== _handedUrl) {
            _handedUrl = starved;
            if (window.__fnosShimTake &&
                window.__fnosShimTake(v, starved, v.currentTime || 0)) {
              return;
            }
          } else if (!starved && window.__fnosShimTake &&
                     window.__fnosShimTake(v, 'auto', v.currentTime || 0)) {
            _handedUrl = 'auto';      // 地址交给启动器的网络嗅探兜底
            return;
          }
        }
        // 情况二：卡死（未暂停但 readyState 上不去）
        if (!v.paused && v.readyState < 2) {
          if (!_stallSince) _stallSince = Date.now();
          else if (Date.now() - _stallSince > 2500) {
            var url = bestMediaUrl();
            if (url && url !== _handedUrl) {
              _handedUrl = url;
              // B 级：不再抢全屏，改成叠在元素上，页面 UI 继续可用
              if (window.__fnosShimTake && window.__fnosShimTake(v, url, v.currentTime || 0)) {
                return;
              }
              try { v.pause(); } catch (e) {}
              handoff(url, v.currentTime || 0);
            }
          }
        } else {
          _stallSince = 0;
        }
      }
    } catch (e) {}
  }, 2000);

  // 直链视频的 error 事件交给 A 级 shim（SHIM_JS）处理：它会把 mpv 叠在
  // 元素矩形上、保留页面 UI 与按键。这里只保留 MSE 的兜底逻辑。


  // HEVC 黑屏兜底：QtWebEngine 有时解不了 H.265 却不报错（error=0、readyState>=2、
  // 时间在走），只是 videoWidth=0、画面全黑。这里每 2 秒检查一次，命中就交给 mpv。
  var _blackHanded = '';
  setInterval(function() {
    try {
      if (window.__fnosShim && window.__fnosShim.active) return;  // 叠层已在播
      var vs = document.querySelectorAll('video');
      for (var i = 0; i < vs.length; i++) {
        var v = vs[i];
        var src = v.currentSrc || v.src || '';
        if (!/^https?:/i.test(src)) continue;
        if (v.paused || v.readyState < 2) continue;
        if ((v.videoWidth || 0) !== 0) continue;
        if ((v.currentTime || 0) < 1.5) continue;
        if (src === _blackHanded) continue;
        _blackHanded = src;
        // B 级：叠层接管（页面 UI 保留）；拿不到 shim 才退回全屏
        if (window.__fnosShimTake && window.__fnosShimTake(v, src, v.currentTime || 0)) {
          return;
        }
        try { v.pause(); } catch (e) {}
        handoff(src, v.currentTime || 0);
        return;
      }
    } catch (e) {}
  }, 1000);

  // MSE（blob:）流媒体：内核解不了、也没法把片段交给外部播放器，只提示。
  if (window.MediaSource && MediaSource.prototype.addSourceBuffer) {
    var orig = MediaSource.prototype.addSourceBuffer;
    MediaSource.prototype.addSourceBuffer = function(mime) {
      try {
        return orig.apply(this, arguments);
      } catch (e) {
        try {
          var b = btoa(unescape(encodeURIComponent('mse:' + (mime || ''))));
          var f = document.createElement('iframe');
          f.style.cssText = 'display:none;width:0;height:0;border:0';
          f.src = 'fnosnative://unsupported?m=' + encodeURIComponent(b);
          (document.body || document.documentElement).appendChild(f);
          setTimeout(function(){ try { f.remove(); } catch(e){} }, 2000);
        } catch (e2) {}
        throw e;
      }
    };
  }
})();
"""


# ---------------------------------------------------------------- A 级 shim
# 目标：直链视频（<video src=mp4/mkv…>）交给 mpv 渲在元素矩形上，**页面 UI、
# 按键、焦点、切集/轮播全部保留**。mpv 窗口被设成输入穿透（XShape），焦点始终
# 留在启动器/网页上，所以按键照旧走页面自己的播放器逻辑。
SHIM_JS = r"""
(function(){
  if (window.__fnosShim) return;
  var S = window.__fnosShim = {
    active: false, el: null, url: '', duration: 0, pos: 0, paused: true,
    ended: false, rect: null
  };

  function post(path, params) {
    try {
      var q = [];
      for (var k in params) {
        if (params.hasOwnProperty(k)) q.push(k + '=' + encodeURIComponent(params[k]));
      }
      var f = document.createElement('iframe');
      f.style.cssText = 'display:none;width:0;height:0;border:0';
      f.src = 'fnosnative://' + path + '?' + q.join('&');
      (document.body || document.documentElement).appendChild(f);
      setTimeout(function(){ try { f.remove(); } catch (e) {} }, 1500);
    } catch (e) {}
  }

  function b64(s) { return btoa(unescape(encodeURIComponent(s))); }

  function rectOf(el) {
    var r = el.getBoundingClientRect();
    var dpr = window.devicePixelRatio || 1;
    return {
      x: Math.round((r.left + (window.scrollX || 0)) * dpr),
      y: Math.round((r.top + (window.scrollY || 0)) * dpr),
      w: Math.round(r.width * dpr),
      h: Math.round(r.height * dpr)
    };
  }

  // 页面 → mpv 的控制通道
  function cmd(op, val) {
    if (!S.active) return;
    post('ovcmd', { op: op, v: val === undefined ? '' : String(val) });
  }

  // 原始方法：接管时用它停掉浏览器自己的加载，避免触发我们自己的 pause 通道
  var NATIVE_PLAY = HTMLMediaElement.prototype.play;
  var NATIVE_PAUSE = HTMLMediaElement.prototype.pause;

  function instShim(v) {
    if (v.__fnosShimmed) return;
    v.__fnosShimmed = true;
    S.el = v;
    // 伪造媒体属性，让页面播放器以为在正常播放
    try {
      Object.defineProperty(v, 'duration', { get: function(){ return S.duration || 0; }, configurable: true });
      Object.defineProperty(v, 'currentTime', {
        get: function(){ return S.pos || 0; },
        set: function(t){ S.pos = t; cmd('seek', t); },
        configurable: true
      });
      Object.defineProperty(v, 'paused', { get: function(){ return S.paused; }, configurable: true });
      Object.defineProperty(v, 'ended', { get: function(){ return S.ended; }, configurable: true });
      Object.defineProperty(v, 'readyState', { get: function(){ return S.active ? 4 : 0; }, configurable: true });
      Object.defineProperty(v, 'videoWidth', { get: function(){ return S.vw || 0; }, configurable: true });
      Object.defineProperty(v, 'videoHeight', { get: function(){ return S.vh || 0; }, configurable: true });
    } catch (e) {}
    var p = v.play, pa = v.pause;
    v.play = function(){ if (S.active) { S.paused = false; cmd('play'); try { v.dispatchEvent(new Event('play')); } catch(e){} return Promise.resolve(); } return p.apply(v, arguments); };
    v.pause = function(){ if (S.active) { S.paused = true; cmd('pause'); try { v.dispatchEvent(new Event('pause')); } catch(e){} return; } return pa.apply(v, arguments); };
    // 元素尺寸/位置变化 → 同步 mpv 窗口
    try {
      if (window.ResizeObserver) {
        new ResizeObserver(function(){ if (S.active) cmd('rect', JSON.stringify(rectOf(v))); }).observe(v);
      }
      window.addEventListener('resize', function(){ if (S.active) cmd('rect', JSON.stringify(rectOf(v))); });
      window.addEventListener('scroll', function(){ if (S.active) cmd('rect', JSON.stringify(rectOf(v))); }, true);
    } catch (e) {}
  }

  function takeOver(v, src, t) {
    if (S.active) {
      if (src === S.url) return;
      try { window.__fnosShimStop(); } catch (e) {}     // 切集：先收掉旧 mpv
      S.active = false;
    }
    S.active = true;
    S.url = src; S.pos = t || 0; S.paused = false; S.ended = false;
    instShim(v);
    S.rect = rectOf(v);
    try { NATIVE_PAUSE.call(v); } catch (e) {}   // 停掉浏览器自己的（注定失败的）加载
    post('overlay', { u: b64(src), t: Math.floor(t || 0), r: JSON.stringify(S.rect) });
    try { S._ovlBase = bigOverlays(); } catch (e) { S._ovlBase = []; }
    try { v.dispatchEvent(new Event('loadedmetadata')); v.dispatchEvent(new Event('playing')); } catch (e) {}
  }

  // 0) 站点契约声明「视频统一走原生」（sites[].nativeVideo，随
  //    window.__FNTV_PORTS 下发）：直链视频一开播就交给 mpv 硬解，页面 UI、
  //    焦点、切集都保留。这样飞牛影视/相册/文件不再分「网页软解」和
  //    「出错才转 mpv」两条渲染路径。表缺失（老包/单测）时退回原来的
  //    「出错才接管」，行为不变。
  function nativeFirstSite() {
    try {
      var ports = window.__FNTV_PORTS || {};
      var sites = ports.sites || [];
      if (!sites.length) return false;
      var hp = (location.host || '').toLowerCase();
      var h = hp.split(':')[0] || '', p = hp.split(':')[1] || '';
      var path = location.pathname || '';
      for (var i = 0; i < sites.length; i++) {
        var st = sites[i] || {};
        if (!st.nativeVideo) continue;
        if (st.hosts && st.hosts.length && st.hosts.indexOf(h) < 0) continue;
        if (st.ports && st.ports.length) {
          if (!p || st.ports.indexOf(parseInt(p, 10)) < 0) continue;
        }
        if (st.paths && st.paths.length) {
          var hit = false;
          for (var j = 0; j < st.paths.length; j++) {
            if (path.indexOf(st.paths[j]) === 0) { hit = true; break; }
          }
          if (!hit) continue;
        }
        return true;
      }
    } catch (e) {}
    return false;
  }

  document.addEventListener('play', function(ev){
    try {
      var v = ev.target;
      if (!v || v.tagName !== 'VIDEO') return;
      if (S.active && S.el === v) return;
      var src = v.currentSrc || v.src || '';
      if (!/^https?:/i.test(src)) return;            // blob: 交给 MSE 嗅探
      if (!nativeFirstSite()) return;
      var r = v.getBoundingClientRect();
      var vw = window.innerWidth, vh = window.innerHeight;
      // 只接管「真在播画面」的元素：缩略图/预览小窗放过
      if (r.width < vw * 0.2 || r.height < vh * 0.12) return;
      takeOver(v, src, v.currentTime || 0);
    } catch (e) {}
  }, true);

  // 1) 浏览器解不了 → 接管（元素保持原位，mpv 盖在上面）
  document.addEventListener('error', function(ev){
    var v = ev.target;
    if (!v || v.tagName !== 'VIDEO') return;
    var src = v.currentSrc || v.src || '';
    if (!/^https?:/i.test(src)) return;
    if (!(v.error && (v.error.code === 4 || v.error.code === 3))) return;
    takeOver(v, src, v.currentTime || 0);
    // 页面自己的 error handler 往往在这之后又把「不支持/转码」弹出来，
    // 即使 mpv 已经在叠层里播放了；这里直接截断，交给 shim 的伪造状态。
    try { ev.stopImmediatePropagation(); ev.preventDefault(); } catch (e) {}
  }, true);

  // 2) 启动器回填播放状态（timeupdate / ended 由页面自己的逻辑消费）
  window.__fnosShimUpdate = function(st) {
    try {
      if (!S.active || !S.el) return;
      if (st.duration) S.duration = st.duration;
      if (st.vw) { S.vw = st.vw; S.vh = st.vh; }
      if (typeof st.pos === 'number') S.pos = st.pos;
      if (typeof st.paused === 'boolean') S.paused = st.paused;
      var v = S.el;
      if (S.duration && !S._metaSent) {
        S._metaSent = true;
        v.dispatchEvent(new Event('durationchange'));
        v.dispatchEvent(new Event('loadedmetadata'));
      }
      v.dispatchEvent(new Event('timeupdate'));
      if (st.eof && !S.ended) {
        S.ended = true; S.paused = true;
        v.dispatchEvent(new Event('ended'));      // 页面自己的「下一集」逻辑会接上
      }
    } catch (e) {}
  };

  // 2.4) MSE 播放器「在缓冲/卡顿」事件：HEVC 解不了时 frequently 触发，
  // 提前一点接管，避免用户先看到十几秒黑屏（真机反馈「有时候不跳」）。
  try {
    document.addEventListener('stalled', function(ev){
      var v = ev.target;
      if (!v || v.tagName !== 'VIDEO') return;
      var s = v.currentSrc || v.src || '';
      if (!/^blob:/i.test(s)) return;
      if (S.active || (v.currentTime || 0) < 1) return;
      if ((v.videoWidth || 0) !== 0) return;
      var url = (window.__fnosMedia && window.__fnosMedia.length) ? '' : '';
      window.__fnosShimTake(v, 'auto', v.currentTime || 0);   // 地址交给网络嗅探
    }, true);
  } catch (e) {}

  // 2.5) MSE/hls.js 卡死：由 HOOK_JS 嗅探到流地址后调用这里接管。
  // 元素可能已经是 blob: 源，所以这里显式传真正的流地址（mpv 能播 HLS）。
  window.__fnosShimTake = function(v, url, t) {
    try {
      if (!v || !url) return false;
      if (S.active && url === S.url) return true;
      takeOver(v, url, t || 0);
      return true;
    } catch (e) { return false; }
  };

  // 2.6) 页面 UI 可见性联动
  // 问题：mpv 是独立窗口，永远盖在网页上面，页面画在视频上的控制层/菜单看不见。
  // 之前是「一按遥控器就藏 5 秒」——结果不弹菜单的按键也会让画面黑 5 秒，
  // 用户反馈「唤出菜单黑屏、退出才恢复」。
  // 改成**检测页面是否真的有浮层**：找到覆盖大半个视口、有背景、opacity>0.3
  // 的 fixed/absolute 元素，才把 mpv 藏起来；浮层消失立刻恢复。
  // 找出「覆盖大半个视口 + 有背景 + 可见」的浮层元素
  function bigOverlays() {
    var out = [];
    try {
      var vw = window.innerWidth, vh = window.innerHeight;
      var els = document.querySelectorAll('div,section,aside,ul,ol,form,nav');
      // 页面可以显式标记：<div data-fnos-ui> 一律算浮层；或 html[data-fnos-ui=1]
      if (document.documentElement &&
          document.documentElement.getAttribute('data-fnos-ui') === '1') {
        out.push(document.documentElement);
        return out;
      }
      for (var i = 0; i < els.length; i++) {
        var e = els[i];
        if (!e || e.tagName === 'VIDEO') continue;
        if (S.el && e.contains(S.el)) continue;
        var st = getComputedStyle(e);
        if (st.position !== 'fixed' && st.position !== 'absolute') continue;
        if (st.display === 'none' || st.visibility === 'hidden') continue;
        if (parseFloat(st.opacity || '1') < 0.3) continue;
        var bgImage = st.backgroundImage || 'none';
        var bgColor = st.backgroundColor || '';
        var hasBg = (bgImage && bgImage !== 'none')
                    || (bgColor && bgColor !== 'rgba(0, 0, 0, 0)'
                        && bgColor !== 'transparent');
        if (!hasBg) continue;
        var r = e.getBoundingClientRect();
        // 放宽阈值：频道列表/设置面板这类侧栏只有 30% 宽，旧阈值 40% 会漏判，
        // 结果 mpv 盖在菜单上面，用户看到的就是「按键菜单被遮住」。
        var marked = e.hasAttribute && e.hasAttribute('data-fnos-ui');
        if (!marked && (r.width < vw * 0.2 || r.height < vh * 0.15)) continue;
        // 真机 2026-11-30：直播页里有两个长期成立却被误判成「浮层」的元素，
        // 结果 mpv 被一直缩成中间一小块、四周全黑：
        //   1) #gtv-backdrop-fade —— 常驻整屏渐变蒙层，没有任何文字/控件；
        //   2) 左右两个侧栏用 transform 挪到屏幕外（x=-420 / x=vw），
        //      display 仍是 block，computed 一切正常。
        // 追加两条判据：必须有可见部分落在屏幕内；未标记的元素得带文字或控件。
        var visW = Math.min(r.right, vw) - Math.max(r.left, 0);
        var visH = Math.min(r.bottom, vh) - Math.max(r.top, 0);
        if (visW < vw * 0.1 || visH < vh * 0.1) continue;
        if (!marked) {
          var txt = (e.innerText || '').replace(/\s+/g, '');
          var hasCtl = e.querySelector('button,a,input,select,li,[tabindex]');
          if (!txt && !hasCtl) continue;
        }
        out.push(e);
      }
    } catch (e) {}
    return out;
  }

  // 只认「接管之后**新出现**的浮层」：接管时就在的（常驻标题栏、字幕层等）
  // 记进基线，避免误判导致 mpv 一直被藏着。
  function overlayVisible() {
    var now = bigOverlays();
    for (var i = 0; i < now.length; i++) {
      if ((S._ovlBase || []).indexOf(now[i]) < 0) return true;
    }
    return false;
  }

  // 冻结帧：让开 mpv 之后，页面原本的 <video> 是黑的（HEVC 解不了），
  // 把 mpv 最后一帧贴成整页背景，菜单就浮在画面上，而不是黑屏。
  window.__fnosFreeze = function(u) {
    try {
      var d = document.getElementById('__fnosFreeze');
      if (!d) {
        d = document.createElement('div');
        d.id = '__fnosFreeze';
        d.style.cssText = 'position:fixed;left:0;top:0;width:100%;height:100%;'
          + 'z-index:95;background-size:cover;background-position:center;'
          + 'background-repeat:no-repeat;background-color:#000;pointer-events:none;';
        (document.body || document.documentElement).appendChild(d);
      }
      d.style.backgroundImage = 'url(' + u + ')';
      d.style.display = 'block';
      // 侧栏会自带一层压暗遮罩（.sidebar-overlay），它盖在冻结帧上会把
      // 画面压成近黑；冻结期间把遮罩透明化，侧栏本身仍在最上层。
      document.documentElement.classList.add('fnos-frozen');
    } catch (e) {}
  };
  window.__fnosUnfreeze = function() {
    try {
      var d = document.getElementById('__fnosFreeze');
      if (d) { d.style.display = 'none'; d.style.backgroundImage = 'none'; }
      document.documentElement.classList.remove('fnos-frozen');
    } catch (e) {}
  };

  S._ovl = false;
  S._ovlAt = 0;
  var _ovlTimer = setInterval(function(){
    if (!S.active) { S._ovl = false; return; }
    var vis = overlayVisible();
    if (vis !== S._ovl) {
      S._ovl = vis;
      S._ovlAt = Date.now();
      post('ovcmd', { op: vis ? 'ui_show' : 'ui_hide' });
      return;
    }
    // 浮层持续开着：定期心跳，避免服务端 20 秒兜底把 mpv 重新抬上来盖住菜单
    if (vis && Date.now() - S._ovlAt > 4000) {
      S._ovlAt = Date.now();
      post('ovcmd', { op: 'ui_show' });
    }
  }, 400);

  // 3) 页面主动停止（切集 / 换源）→ 通知启动器收掉 mpv
  window.__fnosShimStop = function() {
    if (!S.active) return;
    S.active = false; S.ended = false;
    post('ovstop', {});
  };
})();
"""


def make_hook_script():
    """把 hook 注入到每个文档的「文档创建」阶段（早于页面自己的脚本）。"""
    from PyQt6.QtWebEngineCore import QWebEngineScript
    script = QWebEngineScript()
    script.setName("fnos-native-hook")
    script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
    script.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
    script.setRunsOnSubFrames(True)
    script.setSourceCode(HOOK_JS)
    return script


def make_shim_script():
    """A 级 shim：直链视频交给 mpv 叠层渲染，页面 UI/按键保持不变。"""
    from PyQt6.QtWebEngineCore import QWebEngineScript
    script = QWebEngineScript()
    script.setName("fnos-native-shim")
    script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
    script.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
    script.setRunsOnSubFrames(True)
    script.setSourceCode(SHIM_JS)
    return script


def register_scheme():
    """必须在 QApplication 之前调用，否则注册无效。"""
    scheme = QWebEngineUrlScheme(SCHEME)
    scheme.setSyntax(QWebEngineUrlScheme.Syntax.Host)
    scheme.setFlags(
        QWebEngineUrlScheme.Flag.SecureScheme
        | QWebEngineUrlScheme.Flag.LocalAccessAllowed
        | QWebEngineUrlScheme.Flag.ContentSecurityPolicyIgnored
        | QWebEngineUrlScheme.Flag.CorsEnabled
    )
    QWebEngineUrlScheme.registerScheme(scheme)


class SchemeHandler(QWebEngineUrlSchemeHandler):
    """把 fnosnative:// 的请求转成 Qt 主线程回调（不影响页面本身）。"""

    def __init__(self, player):
        super().__init__(player)
        self._player = player
        # job -> QBuffer。每个请求必须独占一份缓冲区，并在该 job 销毁时
        # 才释放：以前用单个 self._buf，第二个请求一到就把第一个请求
        # reply() 正在读的 QBuffer 引用丢掉 → C++ 对象被回收 → reply 读到
        # 悬垂指针（use-after-free，表现为随机崩溃/白屏）。页面连发多个
        # fnosnative:// 请求就会撞上。
        self._buffers = {}

    # 允许发起 fnosnative:// 的来源主机。飞牛自带的影视/音乐/相册页都在
    # NAS 域下，自建页面（直播/相册/文件）在 127.0.0.1，除此之外一律拒绝。
    # 审计 v2 F-19C：原来 requestStarted 完全不看 initiator，浏览器里只要
    # 有个页面能发 fnosnative://play，就能把电视切到一个任意 URL 的原生播放
    # （顺带带上当前会话 cookie 与 referer）。
    LOCAL_ORIGINS = ("127.0.0.1", "localhost")

    def _origin_allowed(self, host):
        host = (host or "").lower()
        if host in self.LOCAL_ORIGINS:
            return True
        try:
            nas = (getattr(getattr(self._player, "win", None), "nas_host", "") or "").lower()
        except Exception:
            nas = ""
        return bool(nas) and host == nas

    def requestStarted(self, job):
        try:
            url = job.requestUrl().toString()
        except RuntimeError:
            return
        try:
            initiator = job.initiator()
            src_host = initiator.host() if initiator is not None else ""
        except (AttributeError, RuntimeError, TypeError):
            src_host = ""
        if not self._origin_allowed(src_host):
            print("[native] 拒绝来自 %r 的 fnosnative 请求：%s"
                  % (src_host or "(空)", url[:80]), flush=True)
            # 回一个空响应而不是直接 drop：drop 会让页面里的 <img>/<audio>
            # 一直挂在 pending 上，看着像播放卡住。
            try:
                buf = QBuffer()
                buf.setData(QByteArray(b""))
                buf.open(QIODevice.OpenModeFlag.ReadOnly)
                self._buffers[id(job)] = buf
                job.destroyed.connect(
                    lambda *_a, k=id(job): self._buffers.pop(k, None))
                job.reply(b"text/plain", buf)
            except (RuntimeError, TypeError, AttributeError):
                pass
            return
        buf = QBuffer()
        buf.setData(QByteArray(b"ok"))
        buf.open(QIODevice.OpenModeFlag.ReadOnly)
        key = id(job)
        self._buffers[key] = buf
        try:
            job.destroyed.connect(
                lambda *_a, k=key: self._buffers.pop(k, None))
        except (AttributeError, TypeError, RuntimeError):
            pass
        try:
            job.reply(b"text/plain", buf)
        except (RuntimeError, TypeError):
            self._buffers.pop(key, None)
            return
        QTimer.singleShot(0, lambda u=url: self._player.on_request(u))


MEDIA_RE = (r"\.(m3u8|mpd)(\?|#|$)", r"\.(mp4|mkv|webm|ts|flv|mov)(\?|#|$)")


class MediaSniffer(QObject):
    """在网络层记录媒体地址（m3u8/mpd/mp4…）。

    为什么还要它：JS 侧 hook fetch/XHR 只能看到页面脚本主动请求的地址，播放器
    可能从接口响应里直接拿 URL、或在 worker 里拉流，JS 抓不到。QWebEngine 的
    URL 请求拦截器能看到**全部**请求，作为兜底更可靠。
    """

    LIMIT = 12

    def __init__(self, parent=None):
        super().__init__(parent)
        self.urls = []

    def note(self, url):
        u = str(url or "")
        if not u.lower().startswith(("http://", "https://")):
            return
        low = u.lower()
        if not (".m3u8" in low or ".mpd" in low or low.split("?")[0].endswith(
                (".mp4", ".mkv", ".webm", ".ts", ".flv", ".mov"))):
            return
        if self.urls and self.urls[-1] == u:
            return
        self.urls.append(u)
        if len(self.urls) > self.LIMIT:
            self.urls.pop(0)

    def best(self):
        for u in reversed(self.urls):
            if ".m3u8" in u.lower() or ".mpd" in u.lower():
                return u
        return self.urls[-1] if self.urls else ""


class _MediaInterceptor(QWebEngineUrlRequestInterceptor):
    def __init__(self, sniffer, parent=None):
        super().__init__(parent)
        self._sniffer = sniffer

    def interceptRequest(self, info):      # noqa: N802 (Qt 命名)
        try:
            self._sniffer.note(info.requestUrl().toString())
        except (RuntimeError, AttributeError):
            pass


def make_interceptor(sniffer, parent=None):
    return _MediaInterceptor(sniffer, parent)


class OverlayPlayer(QObject):
    """A 级 shim 的播放器侧：mpv 只当渲染层。

    - mpv 是**小窗口**，位置/尺寸 = 页面 <video> 元素的屏幕矩形
    - 窗口 input shape 清空 → 按键/点击穿透，焦点始终留在网页上
    - 页面通过 fnosnative://ovcmd 控制（play/pause/seek/rect）
    - 播放进度由这里轮询 mpv 后回填给页面（timeupdate / ended）
    """

    POLL_MS = 300

    def __init__(self, window):
        super().__init__(window)
        self.win = window
        self.proc = None
        self.active = False
        self._sock = "/tmp/fnos-tv-ov-%d.sock" % os.getpid()
        self._rect = (0, 0, 0, 0)
        self._started = 0.0
        self._ended_sent = False
        self._last_pos = 0.0
        self._last_dur = 0.0
        self._poll = QTimer(self)
        self._poll.setInterval(self.POLL_MS)
        self._poll.timeout.connect(self._tick)
        self._ui_hidden = False
        # 叠加顺序守护：mpv 被压下去时（常见于启动器重绘/焦点变化）画面消失
        # 但声音还在，表现为「黑屏有声」。
        self._top_guard = QTimer(self)
        self._top_guard.setInterval(2000)
        self._top_guard.timeout.connect(self._ensure_on_top)

    # ---------------- 生命周期 ----------------
    def start(self, url, rect, start=0.0):
        self.stop(quiet=True)
        if not MPV or not os.path.exists(MPV):
            print("[overlay] 没有 mpv，无法接管", flush=True)
            return
        x, y, w, h = (max(0, int(v)) for v in rect)
        if w < 16 or h < 16:
            x, y, w, h = 0, 0, 1920, 1080
        self._rect = (x, y, w, h)
        try:
            os.unlink(self._sock)
        except OSError:
            pass
        write_input_conf()
        args = [MPV, "--no-config", "--no-border", "--ontop",
                "--focus-on-open=no", "--no-osc", "--no-input-terminal",
                # 万一焦点被抢到 mpv 上（窗口管理器/raise 引起），也要能响应
                # 遥控器：Enter=暂停、Esc=退出、左右上下=快进快退。
                "--input-conf=" + INPUT_CONF,
                "--input-default-bindings=no",
                "--geometry=%dx%d+%d+%d" % (w, h, x, y),
                "--vo=gpu", "--gpu-context=x11egl", "--hwdec=auto-safe",
                *present_args(),
                "--cache=yes", "--demuxer-max-bytes=512MiB",
                "--demuxer-readahead-secs=30", "--network-timeout=15",
                "--keep-open=no",
                "--save-position-on-quit=yes",
                "--watch-later-directory=" + WATCH_LATER,
                "--input-ipc-server=" + self._sock,
                "--msg-level=all=warn"]
        # 这台机器的 HDMI 接在 Intel HD500 上。AMD Oland 没有 HEVC 解码器；
        # Intel 直解在 X11 下 iHD 没有 VA display，会静默回退软解。
        # 唯一稳定的硬解是 Intel vaapi-copy（核显解码 + 拷回内存）。
        dec = select_decoder()
        args.append("--hwdec=" + dec["hwdec"])
        args.append("--vaapi-device=" + dec["device"])
        if start and start > 1.0:
            args.append("--start=%.1f" % start)
        args.append(url)
        try:
            logf = _open_log()
        except OSError:
            logf = subprocess.DEVNULL
        try:
            self.proc = subprocess.Popen(args, stdout=logf, stderr=logf,
                                         stdin=subprocess.DEVNULL, env=self._env())
        except OSError as exc:
            print("[overlay] 启动 mpv 失败：%r" % (exc,), flush=True)
            return
        self.active = True
        self._started = time.time()
        self._ended_sent = False
        self._ct_tries = 0
        # 叠层播放（直播/网页视频）也要能按返回退出：mpv 0.35 不认 XF86Back，
        # 而叠层窗口是输入穿透的、焦点在网页上，按键要么被页面吃掉要么没人接。
        # 交给启动器在 X root 上抓（和文件播放同一条链路）。
        try:
            self.win._grab_player_back(True)
        except (AttributeError, RuntimeError):
            pass
        QTimer.singleShot(350, self._make_click_through)
        QTimer.singleShot(350, self._apply_rect)
        for delay in (200, 600, 1200, 2000, 3200):
            QTimer.singleShot(delay, self._focus_guard)
        self._poll.start()
        self._top_guard.start()
        self._ui_hidden = False
        QTimer.singleShot(1200, self._ensure_on_top)
        QTimer.singleShot(2600, self._ensure_on_top)
        try:
            self.win._native_hint.setText("正在启动原生播放…")
            self.win._native_hint.show()
            self.win._native_hint.raise_()
            self.win._native_hint_timer.start(4000)
            self._hint_shown = True
        except (AttributeError, RuntimeError):
            self._hint_shown = False
        print("[overlay] mpv 叠层播放：%s rect=%s" % (url[:90], self._rect), flush=True)

    def _env(self):
        env = dict(os.environ)
        env.setdefault("XDG_RUNTIME_DIR", "/run/user/%d" % os.getuid())
        env.update(select_decoder().get("env") or {})
        return env

    def _find_window(self):
        """找 mpv 的 X 窗口（按进程树找更准，退化为按 class）。"""
        try:
            pid = self.proc.pid if self.proc else 0
            if pid:
                out = subprocess.run(["xdotool", "search", "--pid", str(pid)],
                                     capture_output=True, text=True, timeout=2).stdout.split()
                if out:
                    return int(out[-1])
            out = subprocess.run(["xdotool", "search", "--class", "mpv"],
                                 capture_output=True, text=True, timeout=2).stdout.split()
            return int(out[-1]) if out else 0
        except (OSError, subprocess.SubprocessError, ValueError):
            return 0

    def _make_click_through(self):
        """把 mpv 窗口的输入区域清空：按键/点击全部落到下面的网页上。

        审计 2026-11-24：改用 ctypes（_shape_input_pass_through），不再依赖
        python3-xlib；找不到窗口时最多重试 20 次（约 6 秒），且 mpv 已退出
        就停止重试，避免留下永不结束的定时器链。
        """
        if not getattr(self, "active", False):
            return
        wid = self._find_window()
        if not wid:
            tries = getattr(self, "_ct_tries", 0) + 1
            self._ct_tries = tries
            if tries <= 20:
                QTimer.singleShot(300, self._make_click_through)
            else:
                print("[overlay] 找不到 mpv 窗口，放弃设置输入穿透", flush=True)
            return
        if _shape_input_pass_through(wid):
            self._refocus_launcher()
            print("[overlay] mpv 窗口已设为输入穿透（win=%d）" % wid, flush=True)
        else:
            # 不做致命处理：播放本身不受影响，只是视频区域内的网页控件
            # 可能点不到；真机排障时看这一行就知道是不是缺 libXext。
            print("[overlay] 输入穿透不可用（网页控件可能点不到）", flush=True)

    # ---------- 底层窗口操作（这台机器的 xdotool 没有 windowlower/windowstate） ----------
    def _xlib(self):
        if getattr(self, "_dpy", None) is None:
            from Xlib import display as _xd
            self._dpy = _xd.Display()
        return self._dpy

    def _wm_state(self, wid, add, atom_name):
        """通过 EWMH ClientMessage 增删 _NET_WM_STATE 标志（ABOVE 等）。"""
        try:
            from Xlib import X, protocol
            d = self._xlib()
            root = d.screen().root
            a_state = d.intern_atom("_NET_WM_STATE")
            a_flag = d.intern_atom(atom_name)
            data = (32, [1 if add else 0, a_flag, 0, 1, 0])
            ev = protocol.event.ClientMessage(window=d.create_resource_object("window", wid),
                                              client_type=a_state, data=data)
            root.send_event(ev, event_mask=(X.SubstructureRedirectMask
                                            | X.SubstructureNotifyMask))
            d.flush()
        except Exception as exc:
            print("[overlay] 设置窗口状态失败：%r" % (exc,), flush=True)

    def _stack(self, wid, mode):
        try:
            from Xlib import X
            d = self._xlib()
            win = d.create_resource_object("window", wid)
            win.configure(stack_mode=mode)
            d.flush()
        except Exception as exc:
            print("[overlay] 调整堆叠失败：%r" % (exc,), flush=True)

    def hide_for_ui(self, ms=5000):
        """页面出浮层时，把 mpv 缩到画面中间（不 unmap、不改堆叠）。

        为什么不压窗口/贴冻结帧：这台机器没有合成器，mpv 是独立 X 窗口，
        压到下面页面就是全黑（HEVC 只能 mpv 解），贴冻结帧又会被页面的压暗
        遮罩盖住。缩成中间一块是唯一「视频还在、左右侧栏都能看见」的做法，
        而且只依赖 xdotool（Xlib 本机没装，之前整条让开逻辑就是这么静默失效的）。
        """
        wid = self._find_window()
        if not wid:
            return
        if self._ui_hidden:
            # 已经让开了：页面的心跳每 4 秒还会来一条 ui_show，这里要把 20 秒
            # 兜底定时器重新计时，否则侧栏还开着、mpv 却自己涨回去把它盖住
            # （真机 2026-11-30：侧栏用着用着视频把它遮了）。
            if ms <= 0:
                try:
                    self._ui_timer.start(20000)
                except (AttributeError, RuntimeError):
                    pass
            return
        self._ui_hidden = True
        try:
            x, y, w, h = self._rect
            sw = int(w * 0.62 / 2) * 2
            sh = int(sw * 9 / 16) if h >= w else int(h * 0.62)
            if h >= w:
                sw = int(sh * 16 / 9)
            nx = x + (w - sw) // 2
            ny = y + (h - sh) // 2
            subprocess.run(["xdotool", "windowsize", str(wid), str(sw), str(sh)],
                           capture_output=True, timeout=2)
            subprocess.run(["xdotool", "windowmove", str(wid), str(nx), str(ny)],
                           capture_output=True, timeout=2)
            print("[overlay] 侧栏出现，mpv 缩到 %dx%d 居中" % (sw, sh), flush=True)
        except (OSError, subprocess.SubprocessError):
            pass
        if not hasattr(self, "_ui_timer"):
            self._ui_timer = QTimer(self)
            self._ui_timer.setSingleShot(True)
            self._ui_timer.timeout.connect(self.show_after_ui)
        self._ui_timer.start(ms if ms > 0 else 20000)

    def show_after_ui(self):
        if not self.active:
            return
        if not self._ui_hidden:
            return
        self._ui_hidden = False
        try:
            self._ui_timer.stop()
        except (AttributeError, RuntimeError):
            pass
        wid = self._find_window()
        if wid:
            try:
                x, y, w, h = self._rect
                subprocess.run(["xdotool", "windowsize", str(wid),
                                str(w), str(h)], capture_output=True, timeout=2)
                subprocess.run(["xdotool", "windowmove", str(wid),
                                str(x), str(y)], capture_output=True, timeout=2)
            except (OSError, subprocess.SubprocessError, ValueError):
                pass
        self._ensure_on_top(force=True)
        self._refocus_launcher()
        nudge = getattr(self.win, "_nudge_web_repaint", None)
        if nudge is not None:
            try:
                nudge()
            except (RuntimeError, AttributeError):
                pass

    def _ensure_on_top(self, force=False):
        """保证 mpv 叠层在窗口栈最上面。

        真机反馈过「有声音但黑屏」：mpv 被别的窗口压下去了，声音照旧。
        这里周期性核对一次，必要时重新 raise（不 unmap，避免 GL 上下文失效）。
        """
        if not self.active:
            return
        if getattr(self, "_ui_hidden", False) and not force:
            return
        wid = self._find_window()
        if not wid:
            return
        try:
            out = subprocess.run(["xprop", "-id", str(wid), "_NET_WM_STATE"],
                                 capture_output=True, text=True, timeout=2).stdout
            if "_NET_WM_STATE_ABOVE" not in out:
                subprocess.run(["xdotool", "windowraise", str(wid)],
                               capture_output=True, timeout=2)
                print("[overlay] mpv 叠层被压下去了，重新置顶", flush=True)
            # 无论是否重新置顶，都确认焦点还在启动器上（按键必须走网页）
            self._refocus_launcher()
        except (OSError, subprocess.SubprocessError):
            pass

    def _refocus_launcher(self):
        """把焦点还给启动器：mpv 只当渲染层，按键必须继续走网页。"""
        try:
            wid = int(self.win.winId())
        except (TypeError, RuntimeError):
            return
        try:
            subprocess.run(["xdotool", "windowfocus", str(wid)],
                           capture_output=True, timeout=2)
        except (OSError, subprocess.SubprocessError):
            pass
        try:                       # Qt 内部焦点也要给网页，否则按键停在顶层控件上
            self.win.web.setFocus()
        except (AttributeError, RuntimeError):
            pass
        # mpv 是 --ontop 窗口：重新把叠层提到最前，避免启动器抢焦点时被压下去
        try:
            mwid = self._find_window()
            if mwid:
                subprocess.run(["xdotool", "windowraise", str(mwid)],
                               capture_output=True, timeout=2)
        except (OSError, subprocess.SubprocessError):
            pass

    def _focus_guard(self):
        """mpv 窗口映射后会再次抢焦点，启动后几秒内反复把焦点抢回来。"""
        if not self.active:
            return
        self._refocus_launcher()

    def _apply_rect(self):
        x, y, w, h = self._rect
        wid = self._find_window()
        if not wid:
            return
        try:
            subprocess.run(["xdotool", "windowmove", str(wid), str(x), str(y)],
                           capture_output=True, timeout=2)
            subprocess.run(["xdotool", "windowsize", str(wid), str(w), str(h)],
                           capture_output=True, timeout=2)
        except (OSError, subprocess.SubprocessError):
            pass

    # ---------------- 页面 → mpv ----------------
    def cmd(self, op, val):
        if not self.active:
            print("[overlay] cmd 忽略（未激活）：%s" % op, flush=True)
            return
        print("[overlay] cmd %s %s" % (op, str(val)[:40]), flush=True)
        try:
            if op == "play":
                self.command(["set_property", "pause", False])
            elif op == "pause":
                self.command(["set_property", "pause", True])
            elif op == "seek":
                self.command(["seek", float(val or 0), "absolute"])
            elif op == "ui_show":
                # 页面有浮层（菜单/控制条）→ 把 mpv 让开，直到浮层消失
                self.hide_for_ui(0)
            elif op == "ui_hide":
                # 浮层消失 → 立刻恢复画面
                self.show_after_ui()
            elif op == "ui":
                # 兼容旧协议：临时让开 5 秒
                self.hide_for_ui(5000)
            elif op == "rect":
                import json as _json
                try:
                    r = _json.loads(val)
                    self._rect = (max(0, int(r.get("x", 0))), max(0, int(r.get("y", 0))),
                                  max(16, int(r.get("w", 0))), max(16, int(r.get("h", 0))))
                    self._apply_rect()
                except (ValueError, TypeError):
                    pass
        except (OSError, ValueError):
            pass

    # ---------------- 状态回填 ----------------
    def _tick(self):
        if not self.active or self.proc is None:
            return
        if self.proc.poll() is not None:
            code = self.proc.returncode
            print("[overlay] mpv 退出（code=%s）" % code, flush=True)
            # 正常播完（code=0）要把 ended 事件补给页面：页面自己的「下一集/
            # 自动连播」逻辑靠它触发。否则播完就静静停在那里。
            if code == 0:
                try:
                    import json as _json
                    self.win.web.page().runJavaScript(
                        "window.__fnosShimUpdate && window.__fnosShimUpdate(%s)"
                        % _json.dumps({"pos": self._last_pos, "duration": self._last_dur,
                                       "paused": True, "eof": True}))
                except (RuntimeError, AttributeError):
                    pass
            self._stop_internal()
            return
        pos = self.query("time-pos")
        dur = self.query("duration")
        paused = self.query("pause")
        eof = self.query("eof-reached")
        vw = self.query("width")
        vh = self.query("height")
        if pos:
            self._last_pos = pos
        if dur:
            self._last_dur = dur
        # 视频尺寸也要回填：页面播放器常用 videoWidth 判断「有没有画面」，
        # 一直是 0 会被当成黑屏/无视频轨。
        st = {"pos": pos or 0, "duration": dur or 0,
              "paused": bool(paused), "eof": bool(eof),
              "vw": int(vw or 0), "vh": int(vh or 0)}
        if vw and getattr(self, "_hint_shown", False):
            self._hint_shown = False
            try:                      # 已经有画面了，收起「正在启动」提示
                self.win._native_hint.hide()
            except (AttributeError, RuntimeError):
                pass
        if eof and not self._ended_sent:
            self._ended_sent = True
        try:
            import json as _json
            self.win.web.page().runJavaScript(
                "window.__fnosShimUpdate && window.__fnosShimUpdate(%s)"
                % _json.dumps(st))
        except (RuntimeError, AttributeError):
            pass

    def query(self, prop):
        return _mpv_query(self._sock, prop)

    def command(self, argv):
        return _mpv_command(self._sock, argv)

    def stop(self, quiet=False):
        if self.proc is None:
            return
        self.command(["quit"])
        _reap(self.proc)
        self._stop_internal()
        if not quiet:
            print("[overlay] 停止 mpv 叠层", flush=True)

    def _stop_internal(self):
        try:
            self.win._grab_player_back(False)
        except (AttributeError, RuntimeError):
            pass
        self.active = False
        self._ui_hidden = False
        try:
            self._top_guard.stop()
        except (AttributeError, RuntimeError):
            pass
        self._poll.stop()
        self.proc = None
        try:
            os.unlink(self._sock)
        except OSError:
            pass


def write_input_conf():
    """写 mpv 按键配置。

    用 O_NOFOLLOW + 0600：路径已在私有目录里，但仍然不接受符号链接——
    写成 open(path, "w") 时，若该路径是别人放好的软链接，写入就落到
    链接目标上（覆盖任意文件）。内容也不该给同机其它用户读。
    """
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    for attempt in range(2):
        try:
            fd = os.open(INPUT_CONF, flags, 0o600)
            try:
                os.fchmod(fd, 0o600)
                os.write(fd, INPUT_CONF_BODY.encode("utf-8"))
            finally:
                os.close(fd)
            return
        except OSError as exc:
            if attempt == 0:
                try:
                    os.unlink(INPUT_CONF)
                except OSError:
                    pass
                continue
            print("[native] 写按键配置失败：%r" % (exc,), flush=True)


def _open_log():
    """打开 mpv 日志（追加写）。O_NOFOLLOW 防止路径被换成符号链接后
    把日志追加到任意文件；失败就丢到 DEVNULL，不能让播放失败。"""
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(MPV_LOG, flags, 0o600)
    except OSError:
        return subprocess.DEVNULL
    try:
        return os.fdopen(fd, "ab", buffering=0)
    except OSError:
        try:
            os.close(fd)
        except OSError:
            pass
        return subprocess.DEVNULL


def _reap(proc, timeout=1.5):
    """等子进程退出；超时先 kill 再 wait 一次。

    只 kill 不 wait 会留下僵尸进程（kiosk 是常驻进程，一天能攒上百个，
    最终撞到 RLIMIT_NPROC / 进程表满）。kill 之后必须再 wait 一次回收。
    """
    if proc is None:
        return
    try:
        proc.wait(timeout=timeout)
        return
    except Exception:
        pass
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.wait(timeout=2.0)
    except Exception:
        pass


def _mpv_command(sock, argv, wait=1.2):
    """发一条 mpv 命令，并等到它自己回话。

    必须读回响应再关连接：mpv 的 ipc 是先收命令、回到主循环里排队执行的，
    连接一断它写不回结果（日志里那一堆 `[ipc_N] Write error (Broken pipe)`
    就是这些年攒下来的），而 seek / set speed 这种要动解码器的重命令在忙的
    时候更容易被直接丢掉。之前只 send 不 recv，语音「快进三十秒」就出现了
    命令发出去、画面不动的情况——返回 True 才代表 mpv 明确执行了。
    """
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(wait)
        s.connect(sock)
        s.sendall((json.dumps({"command": argv, "request_id": 1}) + "\n").encode())
        buf = b""
        while True:
            while b"\n" not in buf:
                chunk = s.recv(4096)
                if not chunk:
                    s.close()
                    return False
                buf += chunk
            line, buf = buf.split(b"\n", 1)
            try:
                data = json.loads(line.decode("utf-8", "replace"))
            except ValueError:
                continue
            # 播放过程中会插进来 event 行（seek 完了还会补一条），
            # 只认带 request_id 的那条才算命令结果。
            if data.get("request_id") == 1:
                s.close()
                return data.get("error") == "success"
    except OSError:
        return False


def _mpv_query(sock, prop):
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(0.4)
        s.connect(sock)
        s.sendall((json.dumps({"command": ["get_property", prop],
                               "request_id": 1}) + "\n").encode())
        buf = b""
        while b"\n" not in buf:
            chunk = s.recv(4096)
            if not chunk:
                break
            buf += chunk
        s.close()
        line = buf.split(b"\n", 1)[0].decode("utf-8", "replace")
        data = json.loads(line)
        if data.get("error") == "success":
            return data.get("data")
    except (OSError, ValueError):
        pass
    return None


class NativePlayer(QObject):
    """mpv 播放器管理：启动、按键（由 mpv 自己处理）、退出收回焦点。"""

    def __init__(self, window):
        super().__init__(window)
        self.win = window
        self.proc = None
        self.active = False
        self._sock = SOCK_PATH
        self._cur_url = ""
        self._started_at = 0.0
        self._poll = QTimer(self)
        self._poll.setInterval(400)
        self._poll.timeout.connect(self._check_exit)
        self._vaapi = None
        self._overlay = OverlayPlayer(window)      # A 级 shim：叠层播放
        # 播放位置目录只要「本人可写」：以前 chmod 0777，等于让同机任何用户
        # 往 mpv 的 watch-later 里塞文件（mpv 启动时会按配置项解析）。
        try:
            os.makedirs(WATCH_LATER, mode=0o700, exist_ok=True)
            st = os.lstat(WATCH_LATER)
            if not stat.S_ISLNK(st.st_mode) and st.st_uid in (0, os.geteuid()):
                os.chmod(WATCH_LATER, 0o700)
        except OSError:
            pass

    # ---------------- 请求入口 ----------------
    def on_request(self, url):
        try:
            q = QUrl(url)
            kind = q.host().lower()
            params = urllib.parse.parse_qs(q.query())
            if kind == "exit":
                # 页面主动退出到桌面（例：直播列表页再按一次返回）。
                # 走协议而不是 runJavaScript 回桥：回桥失效时按键就全哑了。
                QTimer.singleShot(0, self.win._exit_app_to_home)
                return
            if kind == "unsupported":
                mime = self._b64(params.get("m", [""])[0])
                self._toast("这个视频浏览器解码不了（%s）\n这类流式播放无法交给原生播放器"
                            % (mime or "未知编码")[:50])
                return
            # ---- A 级 shim：mpv 叠在网页 <video> 区域上，页面 UI/按键保留 ----
            if kind == "overlay":
                target = self._b64(params.get("u", [""])[0])
                # 页面抓不到流地址时（播放器从接口/worker 里拉流）由网络层兜底
                if target in ("", "auto") and getattr(self, "sniffer", None):
                    target = self.sniffer.best()
                    if target:
                        print("[overlay] 用网络嗅探到的地址接管：%s" % target[:90], flush=True)
                start = float(params.get("t", ["0"])[0] or 0)
                try:
                    rect = json.loads(params.get("r", ["{}"])[0])
                except (ValueError, TypeError):
                    rect = {}
                if target.lower().startswith(("http://", "https://")):
                    self._overlay.start(target,
                                        (rect.get("x", 0), rect.get("y", 0),
                                         rect.get("w", 0), rect.get("h", 0)), start)
                return
            if kind == "ovcmd":
                self._overlay.cmd(params.get("op", [""])[0], params.get("v", [""])[0])
                return
            if kind == "ovstop":
                self._overlay.stop(quiet=True)
                return
            if kind != "play":
                return
            target = self._b64(params.get("u", [""])[0])
            start = float(params.get("t", ["0"])[0] or 0)
        except Exception as exc:
            print("[native] 解析接管请求失败：%r" % (exc,), flush=True)
            return
        if not target.lower().startswith(("http://", "https://")):
            print("[native] 拒绝非 http(s) 地址：%s" % target[:80], flush=True)
            return
        self.play(target, start)

    @staticmethod
    def _b64(txt):
        try:
            return base64.b64decode(urllib.parse.unquote(txt)).decode("utf-8", "replace")
        except Exception:
            return ""

    # ---------------- 播放 ----------------
    def play(self, url, start=0.0):
        # 叠层正在播时不要起全屏播放器（两路会互相打架）
        try:
            if self._overlay.active:
                self._overlay.stop(quiet=True)
        except (AttributeError, RuntimeError):
            pass
        if not MPV or not os.path.exists(MPV):
            self._toast("系统里没有 mpv，无法原生播放")
            return
        now = time.time()
        if self.active:
            if url == self._cur_url and now - self._started_at < 8:
                return                      # 错误事件可能连发，同一视频不重复起
            self.stop(quiet=True)
        self._pause_page_videos()
        self._write_input_conf()
        try:
            os.unlink(self._sock)
        except OSError:
            pass

        args = [MPV] + list(BASE_ARGS)
        dec = select_decoder()
        args.append("--hwdec=" + dec["hwdec"])
        args.append("--vaapi-device=" + dec["device"])
        args.append("--input-ipc-server=%s" % self._sock)
        cookie = self._cookie_header(url)
        if cookie:
            args.append("--http-header-fields=Cookie: " + cookie.replace(",", "%2C"))
        referer = self._page_url()
        if referer:
            args.append("--referrer=" + referer)
        args.append(url)

        try:
            logf = _open_log()
        except OSError:
            logf = subprocess.DEVNULL
        try:
            self.proc = subprocess.Popen(
                args, stdout=logf, stderr=logf,
                stdin=subprocess.DEVNULL, env=self._env(),
            )
        except OSError as exc:
            print("[native] 启动 mpv 失败：%r（MPV=%r）" % (exc, MPV), flush=True)
            self._toast("原生播放器启动失败")
            return

        self.active = True
        self._cur_url = url
        self._started_at = time.time()
        # 播放期间返回键交给启动器全局抓（mpv 不认识 XF86Back，见 _grab_player_back）
        try:
            self.win._grab_player_back(True)
        except (AttributeError, RuntimeError):
            pass
        try:
            self.win.web.hide()
        except RuntimeError:
            pass
        self._poll.start()
        # mpv 自己开全屏窗口并拿焦点（--focus-on-open=yes）：openbox 会把
        # 获得焦点的窗口抬到最上面，所以 mpv 一定可见，启动器自然留在下面。
        # 退出播放后 _restore() 抢回焦点即可。
        # 音量键不再在这里处理。以前这段启动了一个「在 X 层抓 XF86Audio* 再转成
        # mpv IPC」的泵 —— 而它**从来没生效过**：真机没装 python-xlib，
        # `from Xlib import ...` 每次都在 except 里被静静吞掉。也就是说注释里
        # 承诺的「播放时由启动器抓取」是空的，播放中按音量要么落到 handle_key
        # （那里用的是不存在的 Key_AudioVolume*，一按 AttributeError），要么没人管。
        # 现在音量键由启动器在会话级独占（tv_volume.Hotkeys），前台是 mpv 也一样。
        hw = "硬件解码" if self._has_vaapi() else "软件解码"
        print("[native] mpv 播放：%s（%s）" % (url[:90], hw), flush=True)
        self._osd("原生播放 · %s\nOK 暂停 · 左右快进/快退 · 返回退出" % hw, 3500)

    def _env(self):
        env = dict(os.environ)
        env.setdefault("XDG_RUNTIME_DIR", "/run/user/%d" % os.getuid())
        env.update(select_decoder().get("env") or {})
        return env

    def _write_input_conf(self):
        """写 mpv 的按键配置（配置写不进去等于遥控器失灵）。"""
        write_input_conf()

    def _has_vaapi(self):
        if self._vaapi is None:
            try:
                self._vaapi = bool(shutil.which("vainfo")) and subprocess.run(
                    ["vainfo"], capture_output=True, timeout=5).returncode == 0
            except Exception:
                self._vaapi = False
        return self._vaapi

    def _page_url(self):
        try:
            return self.win.web.url().toString() if self.win.web else ""
        except (RuntimeError, AttributeError):
            return ""

    def _cookie_header(self, url):
        """把浏览器里同站点的 cookie 交给 mpv（NAS 影视等需要登录态）。"""
        try:
            host = QUrl(url).host()
        except Exception:
            return ""
        if not host:
            return ""
        try:
            import sys
            sys.path.insert(0, "/usr/local/bin/fnos-tv-album")
            import cdp_cookies
            return cdp_cookies.read_cookies(host, timeout=2.0) or ""
        except Exception:
            return ""

    def _pause_page_videos(self):
        try:
            self.win.web.page().runJavaScript(
                "(function(){try{document.querySelectorAll('video').forEach("
                "function(v){try{v.pause()}catch(e){}})}catch(e){}})()")
        except (RuntimeError, AttributeError):
            pass

    def _osd(self, text, ms=3000):
        """播放期间的提示走 mpv 自己的 OSD（它的窗口盖住 Qt 覆盖层）。"""
        self.command(["show-text", text, ms])

    def _toast(self, text, ms=3000):
        try:
            self.win._show_native_hint(text, ms)
        except Exception:
            print("[native] %s" % text.replace("\n", " "), flush=True)

    # ---------------- 按键（Qt 侧兜底；正常焦点在 mpv 窗口上） ----------------
    def handle_key(self, key):
        from PyQt6.QtCore import Qt
        K = Qt.Key
        if key in (K.Key_Escape, K.Key_Backspace, K.Key_Back):
            self.stop()
        elif key in (K.Key_Return, K.Key_Enter, K.Key_Space):
            self.command(["cycle", "pause"])
        elif key == K.Key_Left:
            self.command(["seek", -10, "relative"])
        elif key == K.Key_Right:
            self.command(["seek", 10, "relative"])
        elif key == K.Key_Up:
            self.command(["seek", 60, "relative"])
        elif key == K.Key_Down:
            self.command(["seek", -60, "relative"])
        # 音量键。
        #
        # 坑：这里以前写的是 Key_AudioVolumeUp/Down/Mute —— 这三个名字在 PyQt6
        # 6.4.2 里**根本不存在**（dir(Qt.Key) 里只有 Key_VolumeUp/Down/Mute）。
        # 后果不是「音量键失灵」而是更糟：走到这个 elif 就 AttributeError，而
        # 异常是从 eventFilter 里抛出去的，PyQt 对虚函数里的未捕获异常会调
        # qFatal —— 按一下任意没被前面命中的键，整个启动器直接没了。
        #
        # 正常路径上音量键到不了这里：启动器已经在 X root 上会话级抓走
        # （tv_volume.Hotkeys），Qt 侧根本看不见。这条分支只在「启动器没抓到」
        # 时兜底，且兜底也走**系统混音**（与全局那条同一条链路、同一个数字），
        # 不去改 mpv 自己的 volume —— 否则会出现「系统 40%、mpv 100%」两套数，
        # 退出播放后按音量会突然跳变。
        if key == K.Key_VolumeUp:
            self._fallback_volume(+1)
        elif key == K.Key_VolumeDown:
            self._fallback_volume(-1)
        elif key == K.Key_VolumeMute:
            win = getattr(self, "win", None)
            getattr(win, "_volume_mute_toggle", lambda: None)()
        else:
            return False
        return True

    def _fallback_volume(self, direction):
        """启动器没抓到音量键时的回退：交给启动器的系统混音实现。"""
        win = getattr(self, "win", None)
        if direction > 0:
            getattr(win, "_volume_up", lambda: None)()
        else:
            getattr(win, "_volume_down", lambda: None)()

    def command(self, argv):
        """通过 mpv 的 JSON IPC 发一条命令（每次新建连接，简单可靠）。"""
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(0.4)
            s.connect(self._sock)
            s.sendall((json.dumps({"command": argv}) + "\n").encode())
            s.close()
        except OSError:
            pass

    def query(self, prop):
        """读 mpv 的一个属性（同步，约 1ms）。读不到返回 None。"""
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(0.5)
            s.connect(self._sock)
            s.sendall((json.dumps({"command": ["get_property", prop],
                                   "request_id": 1}) + "\n").encode())
            buf = b""
            while b"\n" not in buf:
                chunk = s.recv(4096)
                if not chunk:
                    break
                buf += chunk
            s.close()
            line = buf.split(b"\n", 1)[0].decode("utf-8", "replace")
            data = json.loads(line)
            if data.get("error") == "success":
                return data.get("data")
        except (OSError, ValueError):
            pass
        return None

    # ---------------- 音量键 ----------------
    # 会话级抓取在启动器里（app/server/tv_volume.py 的 Hotkeys）。这里只留
    # handle_key 的兜底：万一启动器没抓到键（别的程序占了），播放中按音量还能走
    # 系统混音，而不是一点反应都没有。

    # ---------------- 收尾 ----------------
    def _check_exit(self):
        if self.proc is None or self.proc.poll() is None:
            return
        print("[native] mpv 退出（code=%s），回到网页" % self.proc.returncode, flush=True)
        self._cleanup()

    def stop(self, quiet=False):
        if self.proc is None:
            self._restore()
            return
        self.command(["quit"])
        _reap(self.proc)
        self._cleanup()
        if not quiet:
            print("[native] 用户退出原生播放", flush=True)

    def _cleanup(self):
        self.active = False
        self._poll.stop()
        self.proc = None
        try:
            os.unlink(self._sock)
        except OSError:
            pass
        try:
            self.win._grab_player_back(False)
        except (AttributeError, RuntimeError):
            pass
        self._restore()

    def _restore(self):
        """mpv 退出后把焦点和画面交回启动器。"""
        try:
            if self.win.web is not None:
                self.win.showFullScreen()
            self.win.activateWindow()
            self.win.raise_()
            if self.win.web is not None:
                self.win.web.show()
                self.win.web.setFocus()
        except RuntimeError:
            pass
