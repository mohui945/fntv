"""图片加载：内存 + 磁盘缓存，后台线程拉取，主线程回调。"""
from __future__ import annotations

import hashlib
import os
import threading
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from PyQt6.QtCore import QObject, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QImage, QPixmap

from core import config as cfg


class ImageStore(QObject):
    _loaded = pyqtSignal(str)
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
        self._loaded.connect(self._on_loaded, Qt.ConnectionType.QueuedConnection)
        self._failed_urls: set = set()
        self.failed.connect(self._mark_failed, Qt.ConnectionType.QueuedConnection)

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
        if cb:
            with self._lock:
                self._callbacks.setdefault(url, []).append(cb)
        if url not in self._pending:
            self._pending.add(url)
            self._pool.submit(self._fetch, url)
        return None

    def peek(self, url: str):
        return self._pixmaps.get(url)

    def clear_memory(self):
        self._pixmaps.clear()

    # ---- worker ----
    def _cache_path(self, url: str) -> str:
        h = hashlib.sha1(url.encode("utf-8")).hexdigest()
        return os.path.join(self._cache_dir, h + ".png")

    def _fetch(self, url: str):
        path = self._cache_path(url)
        image = QImage()
        # 1) 本机缓存（已转码格式）
        try:
            if os.path.exists(path) and os.path.getsize(path) > 512:
                image.load(path)
        except OSError:
            pass
        # 2) 网络拉取
        if image.isNull():
            data = b""
            try:
                data = self.api.fetch_binary(url)
            except Exception:
                data = b""
            if data:
                image = self._decode(data)
                if not image.isNull():
                    try:
                        image.save(path, "PNG")
                    except Exception:
                        pass
        self._pending.discard(url)
        if image.isNull():
            with self._lock:
                self._callbacks.pop(url, None)
            self.failed.emit(url)
            return
        self._loaded.emit(self._encode_key(url, image))

    @staticmethod
    def _decode(data: bytes) -> QImage:
        """Qt 自带插件不含 webp，用 ffmpeg 转 PNG 兜底。"""
        image = QImage()
        image.loadFromData(data)
        if not image.isNull():
            return image
        if not (data[:4] == b"RIFF" and data[8:12] == b"WEBP"):
            return image
        try:
            import subprocess
            proc = subprocess.run(
                ["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", "pipe:0",
                 "-frames:v", "1", "-f", "image2pipe", "-c:v", "png", "pipe:1"],
                input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=20)
            if proc.returncode == 0 and proc.stdout:
                image.loadFromData(proc.stdout)
        except Exception:
            pass
        return image

    def _encode_key(self, url, image) -> str:
        # 用一次信号携带 key；图片本体放暂存区，避免跨线程传 QImage 的隐晦问题
        with self._lock:
            self._ready_images = getattr(self, "_ready_images", {})
            self._ready_images[url] = image
        return url

    def _on_loaded(self, url: str):
        with self._lock:
            image = getattr(self, "_ready_images", {}).pop(url, None)
            cbs = self._callbacks.pop(url, [])
        if image is None or image.isNull():
            return
        pm = QPixmap.fromImage(image)
        self._pixmaps[url] = pm
        for cb in cbs:
            try:
                cb(url, pm)
            except Exception:
                pass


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
