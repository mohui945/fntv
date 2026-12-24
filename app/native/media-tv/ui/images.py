"""图片加载：内存 + 磁盘缓存；后台线程只取字节，Qt 解码一律回 GUI 线程。

与音乐TV同源的死锁修复：后台线程直接 `QImage.loadFromData()` 时，第一次遇到
某种格式会走 `QImageReader → QFactoryLoader → QObject::moveToThread`，需要往
GUI 线程投事件并取 GIL；GUI 线程此时也可能正持 GIL 等 Qt 全局插件锁，形成锁序
倒置，整个影视TV进程冻在加载转圈。现在后台线程只做缓存/网络/ffmpeg 转码，把
bytes 顶回 GUI 线程后再创建 QImage/QPixmap。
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


# GUI 线程每秒最多解这么多张，首页一屏封面分摊到多个事件循环周期里。
_DECODE_PER_TICK = 3


class ImageStore(QObject):
    # 载荷 (url, bytes, fetched_from_network)：跨线程只传 bytes，不传 Qt 图片对象。
    _loaded = pyqtSignal(object)
    # 拉不到图（404/超时/解码失败）时发一次，页面据此把占位改成「暂无海报」，
    # 也避免每次重绘都重新发起同一个必然失败的请求
    failed = pyqtSignal(str)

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
        self._decode_q: collections.deque = collections.deque()
        self._pump_scheduled = False
        self._failed_urls: set = set()
        self._loaded.connect(self._on_loaded, Qt.ConnectionType.QueuedConnection)
        self.failed.connect(self._mark_failed, Qt.ConnectionType.QueuedConnection)
        self._warm_plugins()

    def _warm_plugins(self):
        """在 GUI 主线程预载图片格式插件，避免首次解码触发非线程安全的插件加载。"""
        try:
            QImageReader.supportedImageFormats()
        except Exception:
            pass

    # ---- public ----
    def _mark_failed(self, url: str):
        self._failed_urls.add(url)

    def has_failed(self, url: str) -> bool:
        return url in self._failed_urls

    def get(self, url: str, cb=None) -> QPixmap | None:
        """立即返回缓存 pixmap（可能为空），并在就绪时回调 cb(url, pixmap)。"""
        if not url:
            return None
        if url in self._failed_urls:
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
        fetched = False
        try:
            path = self._cache_path(url)
            if os.path.exists(path) and os.path.getsize(path) > 512:
                with open(path, "rb") as fh:
                    data = fh.read()
        except OSError:
            data = b""
        if not data:
            try:
                data = self.api.fetch_binary(url)
                fetched = bool(data)
            except Exception:
                data = b""
        if fetched and data:
            data = _transcode_if_needed(data)
        if not data:
            with self._lock:
                self._pending.discard(url)
                self._callbacks.pop(url, None)
            self.failed.emit(url)
            return
        # 解码交给 GUI 线程：这里只把 bytes 顶回去
        self._loaded.emit((url, data, fetched))

    # ---- GUI 线程 ----
    def _on_loaded(self, payload):
        self._decode_q.append(payload)
        if not self._pump_scheduled:
            self._pump_scheduled = True
            QTimer.singleShot(0, self._pump)

    def _pump(self):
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
                self.failed.emit(url)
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
