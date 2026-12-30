#!/usr/bin/env python3
# coding: utf-8
"""老米TV原生文件管理器：Qt 自绘网格 + 图片/音频/视频/fpk 安装。

所有文件操作都走本机文件管理后端（纯 Python，默认 127.0.0.1:8768），
不依赖 WebEngine/Chromium。目录、图片走 HTTP 异步加载，音视频交给 mpv。
"""

import json
import os
import shutil
import signal
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from PyQt6.QtCore import QPointF, QProcess, QRectF, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QImage, QPainter, QPainterPath, QPen, QPixmap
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

PORT = int(os.environ.get("FNOS_TV_FILES_PORT") or "8768")
BASE = "http://127.0.0.1:%d" % PORT
PAD = 52
GAP = 16
HEADER_H = 104
TABS_H = 54
FOOTER_H = 34
TILE_MIN = 292
TILE_RATIO = 0.66
ROW_STRIDE_PAD = 16

BACK_KEYS = {Qt.Key.Key_Escape, Qt.Key.Key_Backspace}
_back_key = getattr(Qt.Key, "Key_Back", None)
if _back_key is not None:
    BACK_KEYS.add(_back_key)
OK_KEYS = {Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space}


def _format_size(n):
    try:
        v = float(n or 0)
    except (TypeError, ValueError):
        return ""
    if v < 0:
        return ""
    units = ["B", "KB", "MB", "GB", "TB", "PB"]
    i = 0
    while v >= 1024 and i < len(units) - 1:
        v /= 1024.0
        i += 1
    if i == 0:
        return "%d B" % int(v)
    return ("%.1f %s" if v < 100 else "%d %s") % (v, units[i])


def _format_mtime(ts):
    try:
        ts = float(ts or 0)
    except (TypeError, ValueError):
        return ""
    if ts <= 0:
        return ""
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))


def _http_json(path, body=None, timeout=20.0):
    url = BASE + path
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read()
            parsed = json.loads(raw.decode("utf-8", "replace"))
            msg = parsed.get("error") or parsed.get("errmsg")
        except Exception:
            msg = ""
        raise RuntimeError(msg or ("HTTP %d" % exc.code))
    except urllib.error.URLError as exc:
        raise RuntimeError("连接文件服务失败：%s" % (str(exc.reason)[:60],))
    try:
        return json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        raise RuntimeError("文件服务返回了无效数据")


def _api_partitions():
    data = _http_json("/api/partitions")
    if not data.get("ok"):
        raise RuntimeError(data.get("error") or "无法读取分区")
    return data.get("partitions") or []


def _api_list(path, part):
    q = {"part": part or "personal"}
    if path:
        q["path"] = path
    data = _http_json("/api/list?" + urllib.parse.urlencode(q))
    if not data.get("ok"):
        raise RuntimeError(data.get("error") or "无法读取目录")
    return data


def _raw_bytes(path, timeout=35.0):
    url = BASE + "/raw?" + urllib.parse.urlencode({"path": path})
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return resp.read()


def _media_url(path):
    """mpv 播放地址：本机路径直连，NAS 远程文件走 8768 的 /raw 流。"""
    path = str(path or "")
    if path.startswith("fnfile:"):
        return BASE + "/raw?" + urllib.parse.urlencode({"path": path})
    return path


def _api_install(path):
    data = _http_json("/api/install", body={"path": path}, timeout=90.0)
    if not data.get("ok"):
        raise RuntimeError(data.get("error") or "提交安装失败")
    return data


def _api_install_status(task_id):
    data = _http_json(
        "/api/install/status?" + urllib.parse.urlencode({"taskId": task_id}),
        timeout=15.0)
    if not data.get("ok"):
        raise RuntimeError(data.get("error") or "查询安装进度失败")
    return data


def _is_done_state(state):
    s = str(state or "").lower()
    return s in ("success", "succ", "done", "finish", "finished", "3")


def _is_fail_state(state):
    s = str(state or "").lower()
    return s in ("fail", "failed", "error", "4")


def _pause_process(proc, paused):
    if proc is None:
        return False
    try:
        pid = int(proc.processId())
        if pid <= 0:
            return False
        os.kill(pid, signal.SIGSTOP if paused else signal.SIGCONT)
        return True
    except Exception:
        return False


class VideoSurface(QWidget):
    """mpv 嵌入目标；拿到按键后交回主窗口统一处理。"""

    key_pressed = pyqtSignal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#000000"))
        p.end()

    def keyPressEvent(self, ev):
        self.key_pressed.emit(int(ev.key()))
        ev.accept()


class FilesWindow(QWidget):
    closed = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.setWindowTitle("文件管理器")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setStyleSheet("background:#101418;")
        self._pool = ThreadPoolExecutor(max_workers=3)
        self._timer = QTimer(self)
        self._timer.setInterval(80)
        self._timer.timeout.connect(self._poll)
        self._timer.start()

        self._partitions = []
        self._part = "personal"
        self._parts_future = None
        self._state = "loading"
        self._message = "正在读取文件…"
        self._entries = []
        self._path = ""
        self._parent = ""
        self._root = ""
        self._label = ""
        self._mount_root = ""
        self._mount_name = ""
        self._focus = 0
        self._focus_section = "grid"
        self._scroll = 0
        self._list_seq = 0
        self._list_future = None
        self._retry_count = 0

        self._overlay = None
        self._toast_msg = ""
        self._toast_until = 0.0

        # 图片查看
        self._img_items = []
        self._img_idx = 0
        self._img_pix = None
        self._img_pending = False
        self._img_seq = 0
        self._img_future = None

        # 音频播放
        self._audio_items = []
        self._audio_idx = 0
        self._audio_proc = None
        self._audio_paused = False

        # 视频播放
        self._video_surface = None
        self._video_proc = None
        self._video_paused = False

        # fpk 安装
        self._confirm_path = ""
        self._confirm_name = ""
        self._confirm_btn = 0
        self._install_seq = 0
        self._install_future = None
        self._install_task = ""
        self._install_status_future = None
        self._install_next_poll = 0.0
        self._install_msg = ""
        self._install_ok = False
        self._install_done = False

        self._start_partitions()
        self._load_dir("", "personal")

    # ------------------------------------------------------------ 数据加载
    def _start_partitions(self):
        self._parts_future = self._pool.submit(_api_partitions)

    def _load_dir(self, path, part=None, focus_name=None):
        part = part or self._part or "personal"
        self._list_seq += 1
        seq = self._list_seq
        self._part = part
        self._state = "loading"
        self._message = "正在读取文件…"
        self._entries = []
        self._focus = 0
        self._scroll = 0
        self._restore_name = focus_name
        self._list_future = (seq, part, self._pool.submit(_api_list, path, part))
        self.update()

    def _poll(self):
        if self._parts_future is not None and self._parts_future.done():
            fut, self._parts_future = self._parts_future, None
            try:
                parts = fut.result()
                if parts:
                    self._partitions = parts
                    names = [p.get("key") for p in parts]
                    if self._part not in names:
                        self._part = names[0]
                        self._load_dir("", self._part)
                    self.update()
            except Exception:
                pass

        if self._list_future is not None:
            seq, part, fut = self._list_future
            if fut.done():
                self._list_future = None
                if seq == self._list_seq:
                    try:
                        data = fut.result()
                        self._apply_list(data, part)
                        self._retry_count = 0
                    except Exception as exc:
                        self._state = "error"
                        self._entries = []
                        self._message = str(exc)[:100] or "无法读取目录"
                        if self._retry_count < 2:
                            self._retry_count += 1
                            QTimer.singleShot(1200, lambda p=self._path, pt=part: self._load_dir(p, pt))
                        self.update()

        if self._img_future is not None:
            seq, fut = self._img_future
            if fut.done():
                self._img_future = None
                if seq == self._img_seq:
                    self._img_pending = False
                    try:
                        img = QImage.fromData(fut.result())
                        self._img_pix = None if img.isNull() else QPixmap.fromImage(img)
                    except Exception:
                        self._img_pix = None
                    self.update()

        if self._install_future is not None:
            seq, fut = self._install_future
            if fut.done():
                self._install_future = None
                if seq == self._install_seq and self._overlay == "installing":
                    try:
                        res = fut.result()
                        task_id = str(res.get("taskId") or "")
                        if not task_id:
                            raise RuntimeError("应用中心未返回安装任务")
                        self._install_task = task_id
                        self._install_msg = "安装任务已提交，正在等待结果…"
                        self._install_next_poll = time.monotonic() + 1.2
                    except Exception as exc:
                        self._install_done = True
                        self._install_ok = False
                        self._install_msg = str(exc)[:120] or "提交安装失败"
                    self.update()

        if (self._overlay == "installing" and self._install_task
                and not self._install_done and self._install_future is None
                and self._install_status_future is None
                and time.monotonic() >= self._install_next_poll):
            seq = self._install_seq
            self._install_status_future = (
                seq, self._pool.submit(_api_install_status, self._install_task))

        if self._install_status_future is not None:
            seq, fut = self._install_status_future
            if fut.done():
                self._install_status_future = None
                if seq == self._install_seq and self._overlay == "installing":
                    self._install_next_poll = time.monotonic() + 1.5
                    try:
                        res = fut.result()
                        state = res.get("state")
                        msg = str(res.get("message") or "")
                        if _is_done_state(state):
                            self._install_done = True
                            self._install_ok = True
                            self._install_msg = msg or "安装完成"
                        elif _is_fail_state(state):
                            self._install_done = True
                            self._install_ok = False
                            self._install_msg = msg or "安装失败"
                        else:
                            self._install_msg = msg or "正在安装…"
                    except Exception as exc:
                        self._install_next_poll = time.monotonic() + 2.0
                        self._install_msg = "查询进度失败，重试中：%s" % str(exc)[:50]
                    self.update()

        if self._toast_msg and time.monotonic() >= self._toast_until:
            self._toast_msg = ""
            self.update()

    def _apply_list(self, data, part):
        self._path = data.get("path") or ""
        self._parent = data.get("parent") or ""
        self._root = data.get("root") or ""
        self._label = data.get("label") or ""
        self._mount_root = data.get("mountRoot") or ""
        self._mount_name = data.get("mountName") or ""
        self._part = data.get("part") or part
        self._entries = list(data.get("entries") or [])
        self._state = "ready"
        self._message = ""
        # 空目录/空分区（例如拔掉 U 盘后的外接存储）没有可聚焦的磁贴，
        # 保持焦点在顶部分区标签上；否则焦点会掉进看不见的空网格里，
        # 左右键和上下键都像失效了一样（真机反馈）。
        self._focus_section = "grid" if self._entries else "parts"
        self._focus = 0
        wanted = getattr(self, "_restore_name", None)
        self._restore_name = None
        if wanted:
            for i, e in enumerate(self._entries):
                if e.get("name") == wanted:
                    self._focus = i
                    break
        self._ensure_focus_visible()
        self.update()

    # ------------------------------------------------------------ 导航
    def _scale(self):
        """4K 屏按 1080p 逻辑坐标绘制；1080p 及以下保持 1.0。"""
        try:
            h = float(self.height())
        except Exception:
            h = 0.0
        if h <= 0:
            return 1.0
        return max(1.0, min(4.0, h / 1080.0))

    def _w(self):
        return self.width() / self._scale()

    def _h(self):
        return self.height() / self._scale()

    def _cols(self):
        avail = max(1, self._w() - 2 * PAD)
        cols = int((avail + GAP) // (TILE_MIN + GAP))
        return max(2, min(6, cols))

    def _tile_metrics(self):
        cols = self._cols()
        avail = max(1, self._w() - 2 * PAD)
        tw = (avail - (cols - 1) * GAP) / float(cols)
        th = tw * TILE_RATIO
        return cols, tw, th

    def _grid_top(self):
        return HEADER_H + TABS_H

    def _grid_bottom(self):
        return self._h() - FOOTER_H

    def _ensure_focus_visible(self):
        if not self._entries:
            return
        cols, _tw, th = self._tile_metrics()
        row = self._focus // cols
        stride = th + ROW_STRIDE_PAD
        top = row * stride
        bottom = top + th
        view_h = max(1.0, self._grid_bottom() - self._grid_top())
        if top < self._scroll:
            self._scroll = top
        elif bottom > self._scroll + view_h:
            self._scroll = max(0.0, bottom - view_h)
        max_scroll = max(0.0, (len(self._entries) + cols - 1) // cols * stride - view_h)
        self._scroll = max(0.0, min(self._scroll, max_scroll))

    def _toast(self, msg):
        self._toast_msg = msg
        self._toast_until = time.monotonic() + 2.4
        self.update()

    def _active_part_idx(self):
        for i, p in enumerate(self._partitions):
            if p.get("key") == self._part:
                return i
        return 0

    def _switch_part(self, idx):
        if not self._partitions:
            return
        idx = max(0, min(len(self._partitions) - 1, idx))
        part = self._partitions[idx]
        key = str(part.get("key") or "")
        if not key or key == self._part:
            return
        self._load_dir("", key)
        self._focus_section = "parts"

    def _go_back(self):
        if self._overlay:
            self._close_overlay()
            return
        if self._state == "error":
            self._retry_count = 0
            if self._parent:
                self._load_dir(self._parent, self._part)
                return
            if self._path and self._path not in (self._root, self._mount_root):
                self._load_dir("", self._part)
                return
            self.close()
            return
        if not self._path:
            self.close()
            return
        if self._parent:
            self._load_dir(self._parent, self._part)
            return
        if self._path == self._root or (self._mount_root and self._path == self._mount_root):
            self.close()
            return
        self._load_dir("", self._part)

    def _close_overlay(self):
        if self._overlay == "audio":
            self._stop_audio()
            return
        if self._overlay == "video":
            self._stop_video()
            return
        if self._overlay == "installing":
            self._install_seq += 1
            self._install_future = None
            self._install_status_future = None
            self._install_task = ""
            self._install_done = False
            self._overlay = None
            if self._install_ok:
                self._load_dir(self._path, self._part)
            self.update()
            return
        if self._overlay == "image":
            self._img_seq += 1
            self._img_future = None
            self._img_pix = None
        self._overlay = None
        self.setFocus()
        self.update()

    # ------------------------------------------------------------ 打开条目
    def _open_entry(self, idx):
        if idx < 0 or idx >= len(self._entries):
            return
        e = self._entries[idx]
        path = str(e.get("path") or "")
        kind = str(e.get("kind") or "")
        if e.get("dir"):
            self._load_dir(path, self._part)
            return
        if kind == "image":
            self._open_image(idx)
            return
        if kind == "audio":
            self._open_audio(idx)
            return
        if kind == "video":
            self._open_video(idx)
            return
        if kind == "fpk":
            self._confirm_path = path
            self._confirm_name = str(e.get("name") or os.path.basename(path))
            self._confirm_btn = 0
            self._overlay = "confirm"
            self.update()
            return
        self._toast("暂不支持在电视上打开这种文件")

    # ---- 图片
    def _open_image(self, idx):
        e = self._entries[idx]
        self._img_items = [
            x for x in self._entries
            if not x.get("dir") and (x.get("kind") == "image"
                                     or str(x.get("ext") or "").lower() in
                                     ("jpg", "jpeg", "png", "gif", "bmp", "webp", "tif", "tiff"))
        ]
        self._img_idx = next((i for i, x in enumerate(self._img_items)
                              if x.get("path") == e.get("path")), 0)
        self._overlay = "image"
        self._load_current_image()

    def _load_current_image(self):
        self._img_seq += 1
        seq = self._img_seq
        self._img_pix = None
        if not self._img_items:
            self._img_pending = False
            return
        it = self._img_items[self._img_idx]
        self._img_pending = True
        self._img_future = (seq, self._pool.submit(_raw_bytes, str(it.get("path") or "")))
        self.update()

    def _image_move(self, delta):
        if not self._img_items:
            return
        n = len(self._img_items)
        self._img_idx = (self._img_idx + delta) % n
        self._load_current_image()

    # ---- 音频
    def _open_audio(self, idx):
        e = self._entries[idx]
        self._audio_items = [
            x for x in self._entries
            if not x.get("dir") and (x.get("kind") == "audio"
                                     or str(x.get("ext") or "").lower() in
                                     ("mp3", "flac", "wav", "aac", "m4a", "ogg", "opus", "wma", "ape"))
        ]
        self._audio_idx = next((i for i, x in enumerate(self._audio_items)
                                if x.get("path") == e.get("path")), 0)
        self._overlay = "audio"
        self._play_audio_current()

    def _kill_proc(self, proc):
        if proc is None:
            return
        try:
            proc.blockSignals(True)
            if proc.state() != QProcess.ProcessState.NotRunning:
                proc.kill()
                proc.waitForFinished(300)
        except Exception:
            pass
        try:
            proc.deleteLater()
        except Exception:
            pass

    def _play_audio_current(self):
        self._kill_proc(self._audio_proc)
        self._audio_proc = None
        self._audio_paused = False
        if not shutil.which("mpv"):
            self._overlay = None
            self._toast("系统缺少 mpv，无法播放音频")
            return
        if not self._audio_items:
            self._close_overlay()
            return
        it = self._audio_items[self._audio_idx]
        path = str(it.get("path") or "")
        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        proc.finished.connect(lambda *_, p=proc: self._audio_finished(p))
        proc.errorOccurred.connect(lambda *_, p=proc: self._audio_failed(p))
        self._audio_proc = proc
        args = [
            "--no-config", "--no-video", "--no-osc", "--no-terminal",
            "--no-input-default-bindings", "--keep-open=no",
            "--msg-level=all=warn", _media_url(path),
        ]
        proc.start("mpv", args)
        self.update()

    def _audio_finished(self, proc):
        if proc is not self._audio_proc or self._overlay != "audio":
            return
        self._audio_proc = None
        self._audio_paused = False
        if self._audio_idx + 1 < len(self._audio_items):
            self._audio_idx += 1
            self._play_audio_current()
        else:
            self._overlay = None
            self.setFocus()
            self.update()

    def _audio_failed(self, proc):
        if proc is not self._audio_proc:
            return
        if proc.error() == QProcess.ProcessError.FailedToStart:
            self._overlay = None
            self._toast("无法启动 mpv 播放音频")
            self.update()

    def _stop_audio(self):
        self._kill_proc(self._audio_proc)
        self._audio_proc = None
        self._audio_paused = False
        self._overlay = None
        self.setFocus()
        self.update()

    def _audio_move(self, delta):
        if not self._audio_items:
            return
        n = len(self._audio_items)
        self._audio_idx = (self._audio_idx + delta) % n
        self._play_audio_current()

    def _toggle_audio_pause(self):
        if self._audio_proc is None:
            return
        want = not self._audio_paused
        if _pause_process(self._audio_proc, want):
            self._audio_paused = want
            self.update()

    # ---- 视频
    def _open_video(self, idx):
        e = self._entries[idx]
        if not shutil.which("mpv"):
            self._toast("系统缺少 mpv，无法播放视频")
            return
        if self._video_surface is None:
            self._video_surface = VideoSurface(self)
            self._video_surface.key_pressed.connect(self._on_video_key)
        self._overlay = "video"
        self._video_paused = False
        self._video_surface.setGeometry(0, 0, int(self.width()), int(self.height()))
        self._video_surface.show()
        self._video_surface.raise_()
        self._video_surface.setFocus()
        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        proc.finished.connect(lambda *_, p=proc: self._video_finished(p))
        proc.errorOccurred.connect(lambda *_, p=proc: self._video_failed(p))
        self._video_proc = proc
        args = [
            "--no-config", "--no-osc", "--no-terminal",
            "--no-input-default-bindings", "--no-input-cursor",
            "--input-vo-keyboard=no", "--msg-level=all=warn",
            "--keep-open=no", "--hwdec=auto-safe", "--force-window=no",
            "--wid=%d" % int(self._video_surface.winId()),
            _media_url(e.get("path") or ""),
        ]
        proc.start("mpv", args)
        self.update()

    def _video_finished(self, proc):
        if proc is not self._video_proc:
            return
        self._video_proc = None
        self._video_paused = False
        self._overlay = None
        if self._video_surface is not None:
            self._video_surface.hide()
        self.setFocus()
        self.update()

    def _video_failed(self, proc):
        if proc is not self._video_proc:
            return
        if proc.error() == QProcess.ProcessError.FailedToStart:
            self._video_finished(proc)
            self._toast("无法启动 mpv 播放视频")

    def _stop_video(self):
        self._kill_proc(self._video_proc)
        self._video_proc = None
        self._video_paused = False
        if self._video_surface is not None:
            self._video_surface.hide()
        self._overlay = None
        self.setFocus()
        self.update()

    def _toggle_video_pause(self):
        if self._video_proc is None:
            return
        want = not self._video_paused
        if _pause_process(self._video_proc, want):
            self._video_paused = want

    def _on_video_key(self, key):
        key = Qt.Key(key) if not isinstance(key, Qt.Key) else key
        if key in BACK_KEYS:
            self._stop_video()
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self._toggle_video_pause()

    # ---- fpk 安装
    def _start_install(self):
        self._overlay = "installing"
        self._install_seq += 1
        seq = self._install_seq
        self._install_task = ""
        self._install_done = False
        self._install_ok = False
        self._install_future = (seq, self._pool.submit(_api_install, self._confirm_path))
        self._install_status_future = None
        self._install_msg = "正在解析安装包…"
        self.update()

    # ------------------------------------------------------------ 按键
    def keyPressEvent(self, ev):
        key = ev.key()
        if self._overlay == "video":
            self._on_video_key(key)
            ev.accept()
            return
        if self._overlay == "image":
            if key in BACK_KEYS or key in OK_KEYS:
                self._close_overlay()
            elif key in (Qt.Key.Key_Left, Qt.Key.Key_Up):
                self._image_move(-1)
            elif key in (Qt.Key.Key_Right, Qt.Key.Key_Down):
                self._image_move(1)
            ev.accept()
            return
        if self._overlay == "audio":
            if key in BACK_KEYS:
                self._stop_audio()
            elif key in (Qt.Key.Key_Left, Qt.Key.Key_Up):
                self._audio_move(-1)
            elif key in (Qt.Key.Key_Right, Qt.Key.Key_Down):
                self._audio_move(1)
            elif key in OK_KEYS:
                self._toggle_audio_pause()
            ev.accept()
            return
        if self._overlay == "confirm":
            if key in BACK_KEYS:
                self._overlay = None
                self.update()
            elif key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
                self._confirm_btn = 1 - self._confirm_btn
                self.update()
            elif key in OK_KEYS:
                if self._confirm_btn == 0:
                    self._start_install()
                else:
                    self._overlay = None
                    self.update()
            ev.accept()
            return
        if self._overlay == "installing":
            if key in BACK_KEYS:
                self._close_overlay()
            ev.accept()
            return

        if key in BACK_KEYS:
            self._go_back()
            ev.accept()
            return
        if self._state != "ready":
            if key in OK_KEYS and self._state == "error":
                self._retry_count = 0
                self._load_dir(self._path, self._part)
            ev.accept()
            return

        if self._focus_section == "parts":
            if key == Qt.Key.Key_Left:
                self._switch_part(self._active_part_idx() - 1)
            elif key == Qt.Key.Key_Right:
                self._switch_part(self._active_part_idx() + 1)
            elif key in (Qt.Key.Key_Down, Qt.Key.Key_Up) or key in OK_KEYS:
                # 没有任何条目时不能把焦点移进空网格，否则焦点会消失。
                if self._entries:
                    self._focus_section = "grid"
                self.update()
            ev.accept()
            return

        n = len(self._entries)
        cols, _tw, _th = self._tile_metrics()
        if key == Qt.Key.Key_Left:
            if n and self._focus > 0:
                self._focus -= 1
        elif key == Qt.Key.Key_Right:
            if n and self._focus < n - 1:
                self._focus += 1
        elif key == Qt.Key.Key_Up:
            if self._focus < cols:
                self._focus_section = "parts"
            elif n:
                self._focus = max(0, self._focus - cols)
        elif key == Qt.Key.Key_Down:
            if n and self._focus + cols < n:
                self._focus += cols
        elif key in OK_KEYS:
            self._open_entry(self._focus)
        self._ensure_focus_visible()
        self.update()
        ev.accept()

    def pointer_click(self, pos) -> bool:
        """统一鼠标点击：分区标签、文件网格与安装确认弹窗。"""
        k = self._scale()
        lx, ly = pos.x() / k, pos.y() / k
        if self._overlay == "confirm":
            w = min(760, self._w() - 160)
            h = 340
            rx = (self._w() - w) / 2
            ry = (self._h() - h) / 2
            bw, bh, gap = 170, 54, 28
            by = ry + h - 96
            bx = (self._w() - (bw * 2 + gap)) / 2
            for i in (0, 1):
                if bx + i * (bw + gap) <= lx <= bx + i * (bw + gap) + bw and by <= ly <= by + bh:
                    self._confirm_btn = i
                    if i == 0:
                        self._start_install()
                    else:
                        self._overlay = None
                    self.update()
                    return True
            return True
        if self._overlay in ("image", "audio", "installing"):
            # 媒体浮层点右下角/空白不误触，仅消费点击
            return True
        # 分区标签（与 _paint_tabs 同几何）
        if self._partitions:
            from PyQt6.QtGui import QFontMetrics, QFont
            fm = QFontMetrics(QFont("sans-serif", 13))
            x = PAD
            y = HEADER_H + 4
            for i, part in enumerate(self._partitions):
                label = str(part.get("label") or part.get("key") or "")
                tw = max(112, fm.horizontalAdvance(label) + 48)
                if x <= lx <= x + tw and y <= ly <= y + 40:
                    self._focus_section = "parts"
                    self._switch_part(i)
                    self.update()
                    return True
                x += tw + 12
        if self._state == "error":
            self._retry_count = 0
            self._load_dir(self._path, self._part)
            return True
        if self._state != "ready" or not self._entries:
            return False
        if not (self._grid_top() <= ly <= self._grid_bottom()):
            return False
        cols, tw, th = self._tile_metrics()
        stride = th + ROW_STRIDE_PAD
        col = int((lx - PAD) // (tw + GAP))
        y_scroll = ly - self._grid_top() + self._scroll
        row = int(y_scroll // stride)
        if col < 0 or col >= cols or row < 0:
            return False
        idx = row * cols + col
        if idx >= len(self._entries):
            return False
        tx = PAD + col * (tw + GAP)
        ty = self._grid_top() + row * stride - self._scroll
        if not (tx <= lx <= tx + tw and ty <= ly <= ty + th):
            return False
        self._focus_section = "grid"
        self._focus = idx
        self._open_entry(idx)
        self._ensure_focus_visible()
        self.update()
        return True

    # ------------------------------------------------------------ 绘制
    def resizeEvent(self, ev):
        if self._video_surface is not None:
            self._video_surface.setGeometry(0, 0, int(self.width()), int(self.height()))
        self._ensure_focus_visible()
        super().resizeEvent(ev)

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.fillRect(self.rect(), QColor("#101418"))
        k = self._scale()
        if k > 1.0:
            p.scale(k, k)
        if self._overlay == "image":
            self._paint_image(p)
            p.end()
            return
        if self._overlay == "audio":
            self._paint_audio(p)
            p.end()
            return
        if self._overlay == "confirm":
            self._paint_header(p)
            self._paint_grid(p) if self._state == "ready" else self._paint_status(p)
            self._paint_footer(p)
            self._paint_confirm(p)
            p.end()
            return
        if self._overlay == "installing":
            self._paint_header(p)
            self._paint_grid(p) if self._state == "ready" else self._paint_status(p)
            self._paint_footer(p)
            self._paint_installing(p)
            p.end()
            return
        self._paint_header(p)
        if self._state == "ready":
            self._paint_grid(p)
        else:
            self._paint_status(p)
        self._paint_footer(p)
        if self._toast_msg:
            self._paint_toast(p)
        p.end()

    def _paint_header(self, p):
        w = self._w()
        p.setPen(QColor("#eef4fb"))
        p.setFont(QFont("sans-serif", 22, QFont.Weight.Bold))
        p.drawText(QRectF(PAD, 22, w - 2 * PAD, 44),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                   "文件管理器")
        # 面包屑：根节点用当前分区名称（我的文件 / 外接存储 / 远程挂载）
        crumb = "我的文件"
        for part in self._partitions:
            if str(part.get("key") or "") == self._part:
                crumb = str(part.get("label") or part.get("key") or crumb)
                break
        if self._mount_name:
            crumb += "   /   " + self._mount_name
        if self._path and self._root and self._path.startswith(self._root) and self._path != self._root:
            rel = self._path[len(self._root):].strip(os.sep)
            if rel:
                crumb += "   /   " + rel.replace(os.sep, "  /  ")
        elif self._path and self._mount_root and self._mount_name:
            rel = self._path[len(self._mount_root):].strip(os.sep) if self._path.startswith(self._mount_root) else ""
            if rel:
                crumb += "   /   " + rel.replace(os.sep, "  /  ")
        p.setPen(QColor("#9fb0c1"))
        p.setFont(QFont("sans-serif", 13))
        ell = p.fontMetrics().elidedText(crumb, Qt.TextElideMode.ElideMiddle,
                                         int(w - 2 * PAD - 140))
        p.drawText(QRectF(PAD, 64, w - 2 * PAD - 140, 34),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, ell)
        if self._state == "ready":
            p.setPen(QColor("#71869a"))
            p.drawText(QRectF(PAD, 64, w - 2 * PAD, 34),
                       Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                       "%d 项" % len(self._entries))
        self._paint_tabs(p)

    def _paint_tabs(self, p):
        if not self._partitions:
            return
        x = PAD
        y = HEADER_H + 4
        h = 40
        p.setFont(QFont("sans-serif", 13))
        for i, part in enumerate(self._partitions):
            label = str(part.get("label") or part.get("key") or "")
            tw = max(112, p.fontMetrics().horizontalAdvance(label) + 48)
            rect = QRectF(x, y, tw, h)
            active = str(part.get("key") or "") == self._part
            if active:
                p.setBrush(QColor("#244a78"))
                p.setPen(QPen(QColor("#4ea1ff"), 2 if self._focus_section == "parts" else 0))
            else:
                p.setBrush(QColor("#1a222c"))
                p.setPen(QPen(QColor("#4ea1ff"), 3) if self._focus_section == "parts"
                           and i == self._active_part_idx() else QPen(Qt.PenStyle.NoPen))
            p.drawRoundedRect(rect, 10, 10)
            p.setPen(QColor("#eef4fb") if active else QColor("#b8c6d4"))
            p.drawText(rect, Qt.AlignmentFlag.AlignCenter, label)
            x += tw + 12

    def _paint_icon(self, p, kind, cx, cy, size):
        r = QRectF(cx - size / 2, cy - size / 2, size, size)
        p.save()
        if kind in ("dir", "disk", "remote"):
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#e6b450"))
            tab = QPainterPath()
            tab.moveTo(r.left() + size * .06, r.top() + size * .18)
            tab.lineTo(r.left() + size * .42, r.top() + size * .18)
            tab.lineTo(r.left() + size * .52, r.top() + size * .30)
            tab.lineTo(r.right() - size * .06, r.top() + size * .30)
            tab.lineTo(r.right() - size * .06, r.bottom() - size * .12)
            tab.lineTo(r.left() + size * .06, r.bottom() - size * .12)
            tab.closeSubpath()
            p.drawPath(tab)
            p.setBrush(QColor("#f2c96b"))
            p.drawRoundedRect(QRectF(r.left() + size * .04, r.top() + size * .34,
                                     size * .92, size * .54), 6, 6)
        elif kind == "image":
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#2c6fa8"))
            p.drawRoundedRect(r.adjusted(size * .04, size * .10, -size * .04, -size * .10), 8, 8)
            p.setBrush(QColor("#f2c96b"))
            p.drawEllipse(QPointF(r.left() + size * .70, r.top() + size * .32),
                          size * .09, size * .09)
            p.setBrush(QColor("#7dc4a2"))
            path = QPainterPath()
            path.moveTo(r.left() + size * .18, r.bottom() - size * .22)
            path.lineTo(r.left() + size * .42, r.top() + size * .48)
            path.lineTo(r.left() + size * .60, r.bottom() - size * .34)
            path.lineTo(r.left() + size * .72, r.bottom() - size * .44)
            path.lineTo(r.right() - size * .14, r.bottom() - size * .22)
            path.closeSubpath()
            p.drawPath(path)
        elif kind == "video":
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#7b4fb5"))
            p.drawRoundedRect(r.adjusted(size * .04, size * .12, -size * .04, -size * .12), 10, 10)
            p.setBrush(QColor("#ffffff"))
            tri = QPainterPath()
            tri.moveTo(r.center().x() - size * .13, r.center().y() - size * .20)
            tri.lineTo(r.center().x() + size * .20, r.center().y())
            tri.lineTo(r.center().x() - size * .13, r.center().y() + size * .20)
            tri.closeSubpath()
            p.drawPath(tri)
        elif kind == "audio":
            p.setPen(QPen(QColor("#7dc4a2"), max(3, int(size * .07))))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QPointF(r.center().x() - size * .14, r.bottom() - size * .22),
                          size * .12, size * .09)
            p.drawLine(QPointF(r.center().x() - size * .02, r.bottom() - size * .24),
                       QPointF(r.center().x() - size * .02, r.top() + size * .20))
            p.drawLine(QPointF(r.center().x() - size * .02, r.top() + size * .20),
                       QPointF(r.center().x() + size * .24, r.top() + size * .12))
            p.drawLine(QPointF(r.center().x() + size * .24, r.top() + size * .12),
                       QPointF(r.center().x() + size * .24, r.bottom() - size * .32))
        elif kind == "fpk":
            p.setPen(QPen(QColor("#4ea1ff"), max(2, int(size * .05))))
            p.setBrush(QColor("#1f3550"))
            p.drawRoundedRect(r.adjusted(size * .12, size * .08, -size * .12, -size * .08), 8, 8)
            p.drawLine(QPointF(r.center().x(), r.top() + size * .08),
                       QPointF(r.center().x(), r.bottom() - size * .08))
            p.drawLine(QPointF(r.left() + size * .12, r.center().y()),
                       QPointF(r.right() - size * .12, r.center().y()))
        else:
            p.setPen(QPen(QColor("#9fb0c1"), max(2, int(size * .05))))
            p.setBrush(QColor("#1d2630"))
            path = QPainterPath()
            path.moveTo(r.left() + size * .20, r.top() + size * .08)
            path.lineTo(r.left() + size * .60, r.top() + size * .08)
            path.lineTo(r.right() - size * .20, r.top() + size * .28)
            path.lineTo(r.right() - size * .20, r.bottom() - size * .08)
            path.lineTo(r.left() + size * .20, r.bottom() - size * .08)
            path.closeSubpath()
            p.drawPath(path)
            p.drawLine(QPointF(r.left() + size * .18, r.center().y() - size * .06),
                       QPointF(r.right() - size * .16, r.center().y() - size * .06))
            p.drawLine(QPointF(r.left() + size * .18, r.center().y() + size * .10),
                       QPointF(r.right() - size * .16, r.center().y() + size * .10))
        p.restore()

    def _paint_grid(self, p):
        if not self._entries:
            p.setPen(QColor("#8fa2b5"))
            p.setFont(QFont("sans-serif", 18))
            p.drawText(QRectF(0, self._grid_top(), self._w(),
                              self._grid_bottom() - self._grid_top()),
                       Qt.AlignmentFlag.AlignCenter, "这个文件夹是空的")
            return
        cols, tw, th = self._tile_metrics()
        top = self._grid_top()
        bottom = self._grid_bottom()
        p.save()
        p.setClipRect(QRectF(0, top, self._w(), max(0, bottom - top)))
        stride = th + ROW_STRIDE_PAD
        for i, e in enumerate(self._entries):
            row = i // cols
            col = i % cols
            y = top + row * stride - self._scroll
            if y + th < top - 4 or y > bottom + 4:
                continue
            x = PAD + col * (tw + GAP)
            rect = QRectF(x, y, tw, th)
            focused = (i == self._focus and self._focus_section == "grid")
            p.setBrush(QColor("#223247") if focused else QColor("#1a222c"))
            p.setPen(QPen(QColor("#4ea1ff"), 4) if focused else QPen(QColor("#26313d"), 1))
            p.drawRoundedRect(rect, 14, 14)
            kind = str(e.get("kind") or ("dir" if e.get("dir") else "other"))
            self._paint_icon(p, kind, rect.center().x(), y + th * 0.34, min(72.0, th * 0.44))
            name = str(e.get("name") or "")
            p.setPen(QColor("#f4f8fc") if focused else QColor("#dce6f2"))
            p.setFont(QFont("sans-serif", 13, QFont.Weight.Medium if focused else QFont.Weight.Normal))
            ell = p.fontMetrics().elidedText(name, Qt.TextElideMode.ElideMiddle,
                                             int(tw - 28))
            p.drawText(QRectF(x + 14, y + th * 0.65, tw - 28, 30),
                       Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignHCenter, ell)
            if e.get("dir"):
                sub = _format_mtime(e.get("mtime"))
            else:
                parts = [s for s in (_format_size(e.get("size")),
                                     _format_mtime(e.get("mtime"))) if s]
                sub = " · ".join(parts)
            p.setPen(QColor("#8fa2b5"))
            p.setFont(QFont("sans-serif", 10))
            sub_ell = p.fontMetrics().elidedText(sub, Qt.TextElideMode.ElideRight,
                                                 int(tw - 24))
            p.drawText(QRectF(x + 12, y + th * 0.79, tw - 24, 26),
                       Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignHCenter,
                       sub_ell)
        p.restore()

    def _paint_status(self, p):
        area = QRectF(0, self._grid_top(), self._w(),
                      max(50, self._grid_bottom() - self._grid_top()))
        p.setPen(QColor("#dce6f2") if self._state == "loading" else QColor("#ff9c9c"))
        p.setFont(QFont("sans-serif", 18))
        msg = self._message or ("正在读取文件…" if self._state == "loading" else "加载失败")
        p.drawText(area, Qt.AlignmentFlag.AlignCenter, msg)
        if self._state == "error":
            p.setPen(QColor("#8fa2b5"))
            p.setFont(QFont("sans-serif", 12))
            p.drawText(QRectF(0, area.center().y() + 34, self._w(), 30),
                       Qt.AlignmentFlag.AlignCenter, "按 OK 重试 · 按返回 上一级")

    def _paint_footer(self, p):
        p.setPen(QColor("#71869a"))
        p.setFont(QFont("sans-serif", 10))
        hint = ("左右 切换分区 · 按 OK/下 进入文件 · 返回 上一级"
                if self._focus_section == "parts" else
                "方向键 移动 · OK 打开 · 返回 上一级")
        p.drawText(QRectF(PAD, self._h() - FOOTER_H, self._w() - 2 * PAD, FOOTER_H),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, hint)

    def _paint_toast(self, p):
        p.setFont(QFont("sans-serif", 12))
        fm = p.fontMetrics()
        tw = min(self._w() - 80, fm.horizontalAdvance(self._toast_msg) + 56)
        rect = QRectF((self._w() - tw) / 2, self._h() - FOOTER_H - 62, tw, 44)
        p.setPen(QPen(QColor("#3a4a5c"), 1))
        p.setBrush(QColor(18, 26, 34, 235))
        p.drawRoundedRect(rect, 12, 12)
        p.setPen(QColor("#eef4fb"))
        p.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._toast_msg)

    def _paint_image(self, p):
        p.fillRect(self.rect(), QColor("#05070a"))
        it = self._img_items[self._img_idx] if self._img_items else {}
        area = QRectF(0, 50, self._w(), max(1, self._h() - 108))
        if self._img_pix is not None and not self._img_pix.isNull():
            scaled = self._img_pix.scaled(area.size().toSize(),
                                          Qt.AspectRatioMode.KeepAspectRatio,
                                          Qt.TransformationMode.SmoothTransformation)
            x = (self._w() - scaled.width()) / 2
            y = area.top() + (area.height() - scaled.height()) / 2
            p.drawPixmap(QPointF(x, y), scaled)
        else:
            p.setPen(QColor("#b8c6d4"))
            p.setFont(QFont("sans-serif", 18))
            p.drawText(area, Qt.AlignmentFlag.AlignCenter,
                       "正在加载…" if self._img_pending else "图片加载失败")
        # 顶栏与底栏
        p.fillRect(0, 0, self._w(), 50, QColor(0, 0, 0, 175))
        p.setPen(QColor("#eef4fb"))
        p.setFont(QFont("sans-serif", 13))
        name = str(it.get("name") or "")
        ell = p.fontMetrics().elidedText(name, Qt.TextElideMode.ElideMiddle,
                                         int(self._w() - 80))
        p.drawText(QRectF(36, 0, self._w() - 72, 50),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, ell)
        p.fillRect(0, self._h() - 58, self._w(), 58, QColor(0, 0, 0, 175))
        p.setPen(QColor("#b8c6d4"))
        p.setFont(QFont("sans-serif", 11))
        info = "%s  (%d/%d)   ← → 切换 · 返回 关闭" % (
            _format_size(it.get("size")), self._img_idx + 1, len(self._img_items))
        p.drawText(QRectF(36, self._h() - 58, self._w() - 72, 58),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, info)

    def _paint_audio(self, p):
        p.fillRect(self.rect(), QColor("#0d1218"))
        it = self._audio_items[self._audio_idx] if self._audio_items else {}
        cx = self._w() / 2
        cy = self._h() / 2
        # 大圆唱片
        p.setPen(QPen(QColor("#2c4058"), 3))
        p.setBrush(QColor("#162230"))
        p.drawEllipse(QPointF(cx, cy - 80), 104, 104)
        self._paint_icon(p, "audio", cx, cy - 80, 92)
        p.setPen(QColor("#eef4fb"))
        p.setFont(QFont("sans-serif", 22, QFont.Weight.Bold))
        name = str(it.get("name") or "")
        ell = p.fontMetrics().elidedText(name, Qt.TextElideMode.ElideMiddle,
                                         int(self._w() - 200))
        p.drawText(QRectF(100, cy + 50, self._w() - 200, 48),
                   Qt.AlignmentFlag.AlignCenter, ell)
        p.setPen(QColor("#8fa2b5"))
        p.setFont(QFont("sans-serif", 14))
        state = "已暂停" if self._audio_paused else "正在播放"
        p.drawText(QRectF(100, cy + 98, self._w() - 200, 32),
                   Qt.AlignmentFlag.AlignCenter,
                   "%s  ·  %s  (%d/%d)" % (state, _format_size(it.get("size")),
                                           self._audio_idx + 1, len(self._audio_items)))
        p.setPen(QColor("#71869a"))
        p.setFont(QFont("sans-serif", 11))
        p.drawText(QRectF(0, self._h() - 70, self._w(), 40),
                   Qt.AlignmentFlag.AlignCenter,
                   "← → 切换 · OK 暂停/继续 · 返回 关闭")

    def _paint_confirm(self, p):
        p.fillRect(self.rect(), QColor(0, 0, 0, 150))
        w = min(760, self._w() - 160)
        h = 340
        rect = QRectF((self._w() - w) / 2, (self._h() - h) / 2, w, h)
        p.setPen(QPen(QColor("#33475c"), 1))
        p.setBrush(QColor("#1a222c"))
        p.drawRoundedRect(rect, 16, 16)
        p.setPen(QColor("#eef4fb"))
        p.setFont(QFont("sans-serif", 18, QFont.Weight.Bold))
        p.drawText(QRectF(rect.left() + 36, rect.top() + 28, w - 72, 42),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                   "安装应用包")
        p.setPen(QColor("#b8c6d4"))
        p.setFont(QFont("sans-serif", 13))
        name_ell = p.fontMetrics().elidedText(
            self._confirm_name, Qt.TextElideMode.ElideMiddle, int(w - 72))
        p.drawText(QRectF(rect.left() + 36, rect.top() + 88, w - 72, 36),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, name_ell)
        p.setPen(QColor("#8fa2b5"))
        p.drawText(QRectF(rect.left() + 36, rect.top() + 130, w - 72, 34),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                   "确定把这个应用包安装到 NAS 吗？")
        bw = 170
        bh = 54
        gap = 28
        by = rect.bottom() - 96
        total = bw * 2 + gap
        bx = (self._w() - total) / 2
        for i, label in enumerate(("安装", "取消")):
            br = QRectF(bx + i * (bw + gap), by, bw, bh)
            focused = i == self._confirm_btn
            p.setBrush(QColor("#2563a8") if focused else QColor("#232e3a"))
            p.setPen(QPen(QColor("#7cc0ff"), 3) if focused else QPen(QColor("#3a4a5c"), 1))
            p.drawRoundedRect(br, 12, 12)
            p.setPen(QColor("#ffffff") if focused else QColor("#c6d3e0"))
            p.setFont(QFont("sans-serif", 14))
            p.drawText(br, Qt.AlignmentFlag.AlignCenter, label)

    def _paint_installing(self, p):
        p.fillRect(self.rect(), QColor(0, 0, 0, 150))
        w = min(820, self._w() - 160)
        h = 300
        rect = QRectF((self._w() - w) / 2, (self._h() - h) / 2, w, h)
        p.setPen(QPen(QColor("#33475c"), 1))
        p.setBrush(QColor("#1a222c"))
        p.drawRoundedRect(rect, 16, 16)
        p.setPen(QColor("#eef4fb"))
        p.setFont(QFont("sans-serif", 19, QFont.Weight.Bold))
        p.drawText(QRectF(rect.left() + 36, rect.top() + 30, w - 72, 44),
                   Qt.AlignmentFlag.AlignCenter, "安装应用包")
        p.setPen(QColor("#ffb4b4") if self._install_done and not self._install_ok
                 else QColor("#dce6f2"))
        p.setFont(QFont("sans-serif", 14))
        msg = self._install_msg or "正在安装…"
        p.drawText(QRectF(rect.left() + 40, rect.top() + 100, w - 80, 80),
                   Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, msg)
        p.setPen(QColor("#71869a"))
        p.setFont(QFont("sans-serif", 11))
        if self._install_done:
            hint = "安装完成，按返回 关闭" if self._install_ok else "安装失败，按返回 关闭"
        else:
            hint = "安装进行中，按返回 可关闭窗口（后台继续）"
        p.drawText(QRectF(rect.left() + 36, rect.bottom() - 62, w - 72, 36),
                   Qt.AlignmentFlag.AlignCenter, hint)

    # ------------------------------------------------------------ 退出收尾
    def closeEvent(self, ev):
        self._timer.stop()
        self._kill_proc(self._audio_proc)
        self._kill_proc(self._video_proc)
        self._audio_proc = None
        self._video_proc = None
        try:
            self._pool.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass
        self.closed.emit()
        super().closeEvent(ev)


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("fnos-tv-files-native")
    install_pointer_clicks(app)
    win = FilesWindow()
    win.showFullScreen()
    rc = app.exec()
    return int(rc)


if __name__ == "__main__":
    sys.exit(main())