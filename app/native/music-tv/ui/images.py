"""图片加载：内存 + 磁盘缓存；后台线程只碰网络和文件，Qt 解码一律回 GUI 线程。

为什么解码必须留在 GUI 线程（1.1.20 修的死锁，现场是 py-spy 抓到的）：
后台线程里 `QImage.load()/loadFromData()` 第一次遇到某种图片格式时，Qt 会走
`QImageReader::read → QFactoryLoader::instance → QObject::moveToThread` 去加载
图片格式插件——这一步要拿 Qt 的全局插件锁，还要往 GUI 线程投事件（投事件时
顺手取 GIL）。与此同时 GUI 线程正在 `processExposeEvent` 里重绘、调 Python
槽函数返回时要拿同一个锁。两边一个「持锁等 GIL」、一个「持 GIL 等锁」，锁序
倒置，整个进程冻死：mpv 一直 idle、窗口一帧不刷新、连控制口 accept 都进不去
（12-13 早上「播放漂洋过海来看你 / 成都」两句语音就是这么卡住的）。
现在后台线程只负责取字节（缓存文件 / HTTP / ffmpeg 转码），信号把 bytes 顶回
GUI 线程，`QImage`/`QPixmap` 全部在主线程造，Qt 的插件加载只在主线程发生。
"""
from __future__ import annotations

import collections
import hashlib
import os
import threading
from concurrent.futures import ThreadPoolExecutor

from PyQt6.QtCore import QObject, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QImage, QImageReader, QPixmap

from core import config as cfg


# GUI 线程每秒最多解这么多张，首页一屏十几张封面时把解码摊到多个事件循环
# 周期里，免得一张接一张把首帧顶住（4K 下每张 20ms 也会被看成「卡了一下」）。
_DECODE_PER_TICK = 3


class ImageStore(QObject):
    # 载荷是 (url, bytes)：跨线程只传 bytes，绝不传 QImage/QPixmap。
    _loaded = pyqtSignal(object)

    def __init__(self, api, parent=None):
        super().__init__(parent)
        self.api = api
        self._pixmaps: dict = {}
        self._callbacks: dict = {}
        self._pending: set = set()
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="img")
        cache_root = os.path.join(cfg.config_dir(), "imgcache")
        os.makedirs(cache_root, exist_ok=True)
        self._cache_dir = cache_root
        # 待解码队列：只由 GUI 线程读写
        self._decode_q: collections.deque = collections.deque()
        self._pump_scheduled = False
        self._loaded.connect(self._on_loaded, Qt.ConnectionType.QueuedConnection)
        self._warm_plugins()

    def _warm_plugins(self):
        """在主线程把图片格式插件预载一遍。

        第一次 `QImageReader` 用某种格式会去 QFactoryLoader 里加载插件；预载之后
        后面所有解码都只命中缓存，不再触发插件加载（也就不会再碰那把全局锁）。
        """
        try:
            QImageReader.supportedImageFormats()
        except Exception:
            pass

    # ---- public ----
    def get(self, url: str, cb=None) -> QPixmap | None:
        """立即返回缓存 pixmap（可能为空），并在就绪时回调 cb(url, pixmap)。"""
        if not url:
            return None
        pm = self._pixmaps.get(url)
        if pm is not None:
            return pm
        with self._lock:
            if cb:
                self._callbacks.setdefault(url, []).append(cb)
            fresh = url not in self._pending
            if fresh:
                self._pending.add(url)
        if fresh:
            self._pool.submit(self._fetch, url)
        return None

    def peek(self, url: str):
        return self._pixmaps.get(url)

    def clear_memory(self):
        self._pixmaps.clear()

    # ---- worker（只有磁盘/网络，永远不碰 Qt 图片类）----
    def _cache_path(self, url: str) -> str:
        h = hashlib.sha1(url.encode("utf-8")).hexdigest()
        return os.path.join(self._cache_dir, h + ".png")

    def _fetch(self, url: str):
        data = b""
        # 1) 本机缓存（已转码成 PNG，读字节即可）
        try:
            path = self._cache_path(url)
            if os.path.exists(path) and os.path.getsize(path) > 512:
                with open(path, "rb") as fh:
                    data = fh.read()
        except OSError:
            data = b""
        # 2) 网络拉取
        fetched = False
        if not data:
            try:
                data = self.api.fetch_binary(url)
                fetched = bool(data)
            except Exception:
                data = b""
        if not data:
            with self._lock:
                self._pending.discard(url)
                self._callbacks.pop(url, None)
            return
        if fetched:
            data = _transcode_if_needed(data)
        if not data:
            with self._lock:
                self._pending.discard(url)
                self._callbacks.pop(url, None)
            return
        # 解码交给 GUI 线程：这里只把字节顶回去
        self._loaded.emit((url, data, fetched))

    # ---- GUI 线程 ----
    def _on_loaded(self, payload):
        self._decode_q.append(payload)
        if not self._pump_scheduled:
            self._pump_scheduled = True
            QTimer.singleShot(0, self._pump)

    def _pump(self):
        """一次事件循环解几张，剩下的让出，别把首帧/重绘顶在后面。"""
        done = 0
        while self._decode_q and done < _DECODE_PER_TICK:
            url, data, fetched = self._decode_q.popleft()
            done += 1
            image = QImage()
            try:
                image.loadFromData(data)
            except Exception:
                image = QImage()
            if image.isNull():
                with self._lock:
                    self._pending.discard(url)
                    self._callbacks.pop(url, None)
                continue
            if fetched:
                try:
                    image.save(self._cache_path(url), "PNG")
                except Exception:
                    pass
            with self._lock:
                self._pending.discard(url)
                cbs = self._callbacks.pop(url, [])
            pm = QPixmap.fromImage(image)
            self._pixmaps[url] = pm
            for cb in cbs:
                try:
                    cb(url, pm)
                except Exception:
                    pass
        if self._decode_q:
            QTimer.singleShot(0, self._pump)
        else:
            self._pump_scheduled = False


def _transcode_if_needed(data: bytes) -> bytes:
    """Qt 自带插件不含 webp，用 ffmpeg 转 PNG 兜底（纯字节层，不碰 Qt）。"""
    if not (len(data) > 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"):
        return data
    try:
        import subprocess
        proc = subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", "pipe:0",
             "-frames:v", "1", "-f", "image2pipe", "-c:v", "png", "pipe:1"],
            input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=20)
        if proc.returncode == 0 and proc.stdout:
            return proc.stdout
    except Exception:
        pass
    return data


def rounded_pixmap(pm: QPixmap, w: int, h: int, radius: int, mode=None) -> QPixmap:
    """按覆盖方式缩放并裁圆角。"""
    from PyQt6.QtGui import QPainter, QPainterPath
    if pm is None or pm.isNull() or w <= 0 or h <= 0:
        return QPixmap()
    scaled = pm.scaled(QSize(w, h), Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                       Qt.TransformationMode.SmoothTransformation)
    out = QPixmap(w, h)
    out.fill(Qt.GlobalColor.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    path = QPainterPath()
    path.addRoundedRect(0, 0, w, h, radius, radius)
    p.setClipPath(path)
    x = (w - scaled.width()) // 2
    y = (h - scaled.height()) // 2
    p.drawPixmap(x, y, scaled)
    p.end()
    return out
