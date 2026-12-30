#!/usr/bin/env python3
# coding: utf-8
"""老米TV原生相册：Qt 自绘时间线网格 + 大图查看（不使用 WebEngine）。

数据/缩略图/原图都走本机相册后端（纯 Python 代理，默认 127.0.0.1:8766）。
"""

import json
import os
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from PyQt6.QtCore import QPointF, QRectF, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QImage, QKeySequence, QPainter, QPixmap
from PyQt6.QtWidgets import QApplication, QWidget

# 2.7.310：飞鼠/触控板统一鼠标点击分发（/usr/local/bin/tv_pointer_click.py）
try:
    from tv_pointer_click import install_pointer_clicks
except ImportError:
    for _cand in (os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))) + "/server",
                  "/usr/local/bin"):
        if os.path.isfile(os.path.join(_cand, "tv_pointer_click.py")) and _cand not in sys.path:
            sys.path.insert(0, _cand)
    from tv_pointer_click import install_pointer_clicks

PORT = int(os.environ.get("FNOS_TV_ALBUM_PORT") or "8766")
BASE = "http://127.0.0.1:%d" % PORT
COLS = 6
GAP = 18
PAD = 52
HEADER_H = 46


def _http_get(path, timeout=8.0):
    with urllib.request.urlopen(BASE + path, timeout=timeout) as resp:
        return resp.read()


def _load_photos():
    raw = _http_get("/api/photos?limit=600")
    data = json.loads(raw.decode("utf-8", "replace"))
    if not data.get("ok"):
        raise RuntimeError(data.get("error") or "无法读取相册")
    out = []
    for day in data.get("days") or []:
        for it in day.get("items") or []:
            it = dict(it)
            it["day"] = day.get("day") or it.get("day") or ""
            out.append(it)
    return out


class AlbumWindow(QWidget):
    closed = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.setWindowTitle("相册")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setStyleSheet("background:#101418;")
        self._pool = ThreadPoolExecutor(max_workers=4)
        self._items = []
        self._future = None
        self._viewer_future = None
        self._pix = {}
        self._pending_thumbs = {}
        self._viewer_pix = None
        self._viewer_pending = False
        self._focus = 0
        self._viewer_idx = -1
        self._scroll_y = 0
        self._state = "loading"
        self._message = "正在读取相册…"
        self._timer = QTimer(self)
        self._timer.setInterval(80)
        self._timer.timeout.connect(self._poll)
        self._timer.start()
        self._start_load()

    def _start_load(self):
        self._state = "loading"
        self._message = "正在读取相册…"
        self._future = self._pool.submit(_load_photos)
        self.update()

    def _poll(self):
        if self._future is not None and self._future.done():
            fut, self._future = self._future, None
            try:
                self._items = fut.result()
                self._state = "ready" if self._items else "empty"
                self._message = "" if self._items else "相册里还没有照片"
                self._focus = 0
                self._ensure_focus_visible()
            except Exception as exc:
                self._state = "error"
                self._message = "无法读取相册：%s" % (str(exc)[:80],)
                # 触发后端纯 Python 重登一次，3 秒后自动重试
                self._pool.submit(lambda: _safe_auto_login())
                QTimer.singleShot(3000, self._retry_load)
            self.update()
        if self._viewer_future is not None and self._viewer_future.done():
            fut, self._viewer_future = self._viewer_future, None
            self._viewer_pending = False
            try:
                blob = fut.result()
                img = QImage.fromData(blob)
                if not img.isNull():
                    self._viewer_pix = QPixmap.fromImage(img)
            except Exception:
                self._viewer_pix = None
            self.update()
        if self._state == "error":
            return
        # 回收缩略图线程结果（QImage 必须在 GUI 线程构造）
        if not self._pending_thumbs:
            return
        done = [pid for pid, fut in list(self._pending_thumbs.items())
                if fut.done()]
        changed = False
        for pid in done:
            fut = self._pending_thumbs.pop(pid, None)
            try:
                blob = fut.result()
                img = QImage.fromData(blob)
                if not img.isNull():
                    self._pix[pid] = QPixmap.fromImage(img)
                    changed = True
            except Exception:
                pass
        if changed:
            self.update()

    def _retry_load(self):
        if self._state == "error":
            self._start_load()

    def _thumb_for(self, item):
        pid = item.get("id")
        if pid is None or pid in self._pix:
            return self._pix.get(pid)
        if pid not in self._pending_thumbs:
            fut = self._pool.submit(_safe_get, "/thumb?id=%s&s=s" % pid)
            self._pending_thumbs[pid] = fut
        return None

    def _scale(self):
        # 4K 电视按 1080p 逻辑坐标绘制，再整体放大到物理像素；
        # 不做这一步在 3840x2160 屏上 UI 只占左上角四分之一。
        return max(1.0, min(4.0, self.height() / 1080.0))

    def _w(self):
        return self.width() / self._scale()

    def _h(self):
        return self.height() / self._scale()

    def _cols(self):
        w = max(640, self._w() - PAD * 2)
        return max(2, min(8, int((w + GAP) // (258 + GAP))))

    def _rows(self):
        cols = self._cols()
        rows = []
        i = 0
        while i < len(self._items):
            rows.append(list(range(i, min(i + cols, len(self._items)))))
            i += cols
        return rows

    def _row_of(self, idx):
        cols = self._cols()
        return idx // cols

    def _max_scroll(self):
        rows = self._rows()
        if not rows:
            return 0
        th = self._tile_h()
        total = 60 + len(rows) * (th + GAP) + PAD
        return max(0, total - self._h())

    def _tile_h(self):
        cols = self._cols()
        w = max(640, self._w() - PAD * 2)
        tw = (w - GAP * (cols - 1)) / float(cols)
        return int(tw * 0.72)

    def _ensure_focus_visible(self):
        rows = self._rows()
        if not rows:
            return
        r = self._row_of(self._focus)
        th = self._tile_h() + GAP
        top = 60 + r * th
        bottom = top + th
        if top - self._scroll_y < 96:
            self._scroll_y = max(0, top - 96)
        elif bottom - self._scroll_y > self._h() - 40:
            self._scroll_y = min(self._max_scroll(), bottom - self._h() + 40)

    def _open_viewer(self, idx=None):
        idx = self._focus if idx is None else idx
        if not (0 <= idx < len(self._items)):
            return
        self._viewer_idx = idx
        self._viewer_pix = None
        self._viewer_pending = True
        pid = self._items[idx].get("id")
        self._viewer_future = self._pool.submit(_safe_get, "/orig?id=%s" % pid)
        self.update()

    def _load_viewer_idx(self, idx):
        if not (0 <= idx < len(self._items)):
            return
        self._viewer_idx = idx
        self._viewer_pix = None
        self._viewer_pending = True
        pid = self._items[idx].get("id")
        self._viewer_future = self._pool.submit(_safe_get, "/orig?id=%s" % pid)
        self.update()

    def keyPressEvent(self, ev):
        key = ev.key()
        if key in (Qt.Key.Key_Escape, Qt.Key.Key_Back):
            if self._viewer_idx >= 0:
                self._viewer_idx = -1
                self._viewer_pix = None
                self.update()
            else:
                self.close()
            return
        if self._viewer_idx >= 0:
            if key == Qt.Key.Key_Left:
                self._load_viewer_idx(max(0, self._viewer_idx - 1))
            elif key == Qt.Key.Key_Right:
                self._load_viewer_idx(min(len(self._items) - 1, self._viewer_idx + 1))
            return
        if self._state != "ready":
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._start_load()
            return
        n = len(self._items)
        cols = self._cols()
        if key == Qt.Key.Key_Left:
            self._focus = max(0, self._focus - 1)
        elif key == Qt.Key.Key_Right:
            self._focus = min(n - 1, self._focus + 1)
        elif key == Qt.Key.Key_Up:
            self._focus = max(0, self._focus - cols)
        elif key == Qt.Key.Key_Down:
            self._focus = min(n - 1, self._focus + cols)
        elif key == Qt.Key.Key_PageUp:
            self._focus = max(0, self._focus - cols * 3)
        elif key == Qt.Key.Key_PageDown:
            self._focus = min(n - 1, self._focus + cols * 3)
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self._open_viewer()
        elif key == Qt.Key.Key_F11:
            self.showNormal() if self.isFullScreen() else self.showFullScreen()
        else:
            super().keyPressEvent(ev)
            return
        self._ensure_focus_visible()
        self.update()

    def pointer_click(self, pos) -> bool:
        """统一鼠标点击：网格点缩略图直接打开，大图模式点左右两侧翻页。"""
        k = self._scale()
        lx, ly = pos.x() / k, pos.y() / k
        if self._viewer_idx >= 0:
            if not self._items:
                return False
            if lx < self._w() * 0.34:
                self._load_viewer_idx(max(0, self._viewer_idx - 1))
            elif lx > self._w() * 0.66:
                self._load_viewer_idx(min(len(self._items) - 1, self._viewer_idx + 1))
            return True
        if self._state == "error":
            self._start_load()
            return True
        if self._state != "ready" or not self._items:
            return False
        cols = self._cols()
        tile_h = self._tile_h()
        w = max(640, self._w() - PAD * 2)
        tile_w = (w - GAP * (cols - 1)) / float(cols)
        y_grid = ly + self._scroll_y
        if y_grid < 60:
            return False
        row = int((y_grid - 60) // (tile_h + GAP))
        col = int((lx - PAD) // (tile_w + GAP))
        if col < 0 or col >= cols or row < 0:
            return False
        idx = row * cols + col
        if idx >= len(self._items):
            return False
        tx = PAD + col * (tile_w + GAP)
        ty = 60 + row * (tile_h + GAP)
        if not (tx <= lx <= tx + tile_w and ty <= y_grid <= ty + tile_h):
            return False
        self._focus = idx
        self._open_viewer(idx)
        self.update()
        return True

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor("#101418"))
        k = self._scale()
        if k > 1.0:
            p.scale(k, k)
        if self._viewer_idx >= 0:
            self._paint_viewer(p)
            return
        if self._state in ("loading", "error", "empty"):
            p.setPen(QColor("#d6e0ea"))
            p.setFont(QFont("sans-serif", 22))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self._message)
            return
        w = self._w()
        cols = self._cols()
        tile_w = (max(640, w - PAD * 2) - GAP * (cols - 1)) / float(cols)
        tile_h = self._tile_h()
        rows = self._rows()
        p.setClipRect(self.rect())
        p.translate(0, -self._scroll_y)
        last_day = ""
        for r, row in enumerate(rows):
            y = 60 + r * (tile_h + GAP)
            first = self._items[row[0]]
            day = str(first.get("day") or "")
            if r == 0 or day != last_day:
                # 日期头只在段首附近画；同一天跨行不重复占位（简化为轻微间距）
                p.setPen(QColor("#8fa0b2"))
                p.setFont(QFont("sans-serif", 12))
                p.drawText(int(PAD), int(y - 28), day)
                last_day = day
            if y + tile_h < self._scroll_y - 80:
                continue
            if y > self._scroll_y + self._h() + 80:
                break
            for c, idx in enumerate(row):
                x = PAD + c * (tile_w + GAP)
                rect = QRectF(x, y, tile_w, tile_h)
                it = self._items[idx]
                pix = self._thumb_for(it)
                p.fillRect(rect, QColor("#1b232b"))
                if pix is not None and not pix.isNull():
                    kw = max(1, int(round(tile_w * k)))
                    kh = max(1, int(round(tile_h * k)))
                    scaled = pix.scaled(kw, kh,
                                        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                        Qt.TransformationMode.SmoothTransformation)
                    sx = max(0, (scaled.width() - kw) // 2)
                    sy = max(0, (scaled.height() - kh) // 2)
                    p.drawPixmap(QRectF(x, y, tile_w, tile_h), scaled,
                                 QRectF(sx, sy, kw, kh))
                if str(it.get("category") or "") == "video":
                    p.setPen(QColor("#ffffff"))
                    p.setFont(QFont("sans-serif", 14))
                    p.drawText(QRectF(x + 10, y + 8, tile_w - 20, 28),
                               Qt.AlignmentFlag.AlignRight, "▶")
                if idx == self._focus:
                    pen = p.pen()
                    pen.setColor(QColor("#4ea1ff"))
                    pen.setWidth(5)
                    p.setPen(pen)
                    p.drawRoundedRect(rect.adjusted(2, 2, -2, -2), 10, 10)
        p.end()

    def _paint_viewer(self, p):
        it = self._items[self._viewer_idx] if self._items else {}
        p.fillRect(self.rect(), QColor("#05070a"))
        if self._viewer_pix is not None and not self._viewer_pix.isNull():
            k = self._scale()
            area_h = self._h() - 64
            scaled = self._viewer_pix.scaled(
                max(1, int(round(self.width()))),
                max(1, int(round(area_h * k))),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation)
            dw = scaled.width() / k
            dh = scaled.height() / k
            x = (self._w() - dw) / 2
            y = (area_h - dh) / 2
            p.drawPixmap(QRectF(x, y, dw, dh), scaled, QRectF(scaled.rect()))
        else:
            p.setPen(QColor("#b8c6d4"))
            p.setFont(QFont("sans-serif", 20))
            p.drawText(self.rect().adjusted(0, 0, 0, -64),
                       Qt.AlignmentFlag.AlignCenter,
                       "正在加载…" if self._viewer_pending else "图片加载失败")
        p.setPen(QColor("#dce6f2"))
        p.setFont(QFont("sans-serif", 13))
        info = "%s  %s  (%d/%d)" % (
            str(it.get("time") or "")[:19], str(it.get("name") or ""),
            self._viewer_idx + 1, len(self._items))
        vh, vw = int(self._h()), int(self._w())
        p.fillRect(0, vh - 52, vw, 52, QColor(0, 0, 0, 170))
        p.drawText(QRectF(36, vh - 52, vw - 72, 52),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, info)

    def closeEvent(self, ev):
        self._timer.stop()
        try:
            self._pool.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass
        self.closed.emit()
        super().closeEvent(ev)


def _safe_get(path):
    return _http_get(path)


def _safe_auto_login():
    try:
        _http_get("/api/auto-login?back=/", timeout=12.0)
    except Exception:
        pass


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("fnos-tv-album-native")
    install_pointer_clicks(app)
    win = AlbumWindow()
    win.showFullScreen()
    rc = app.exec()
    return int(rc)


if __name__ == "__main__":
    sys.exit(main())
