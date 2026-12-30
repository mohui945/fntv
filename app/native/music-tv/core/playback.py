"""播放控制：mpv 音频后端 + 队列 + 播放模式 + 漫游。

UI 只和这里交互（play/pause/next/seek/queue），不直接碰 mpv。
"""
from __future__ import annotations

import random
import time

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from core.api import MusicApiError
from core import audiofx
from core.models import Track, TrackSource
from player.mpv import MpvAudio, MpvError
from ui.async_bg import run_bg

MODES = ["list_loop", "shuffle", "single", "sequential"]
MODE_LABELS = {
    "list_loop": "列表循环",
    "shuffle": "随机播放",
    "single": "单曲循环",
    "sequential": "顺序播放",
}


class PlaybackController(QObject):
    trackChanged = pyqtSignal(object)          # Track | None
    stateChanged = pyqtSignal(str)             # playing | paused | stopped
    positionChanged = pyqtSignal(float, float)  # pos, duration
    queueChanged = pyqtSignal()
    error = pyqtSignal(str)
    roamChanged = pyqtSignal(object)           # {"previous":..., "current":..., "next":...}

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.mpv = MpvAudio()
        self.queue: list[Track] = []
        self.index = -1
        self.source: TrackSource | None = None
        self.mode = (ctx.config.get("play_mode") or "list_loop")
        self.state = "stopped"
        self._pos = 0.0
        self._dur = 0.0
        self._generation = 0
        self._roam = None
        self._roam_pending = False   # 单曲队列正在切换到随机漫游（防重复请求）
        self._eof_handled = False
        self._load_ts = 0.0          # 最近一次 loadfile 的时间（用于过滤旧文件的 end-file）
        self._loading_since = 0.0    # 进入 loading 的时刻（起播看门狗用，0 表示不在 loading）
        self._stall_retried = False  # 本次载入是否已经自动重试过
        self._consecutive_errors = 0  # 连续加载失败次数（防止坏流无限跳歌）
        self._timer = QTimer(self)
        self._timer.setInterval(400)
        self._timer.timeout.connect(self._poll)
        self._timer.start()
        # mpv 进程延迟到第一次真正播放前再启动：启动音乐TV 时不需要先把音频
        # 后端拉起来等 IPC 就绪，窗口能更快显示；等待播放期间同样能省一个 mpv
        # 进程的内存。鉴权头先记在 MpvAudio 里，_ensure_mpv() 启动后套用。
        self._pending_af = None
        self._mpv_started = False
        try:
            self.mpv.set_headers(ctx.api.stream_headers())
        except Exception as e:
            print("[playback] 鉴权头初始化失败:", e, flush=True)
        # 音效是 mpv 的全局 af 属性：启动时按上次选择套上，之后换歌也不会丢
        self.eq_preset = audiofx.DEFAULT_KEY
        try:
            self.set_equalizer(ctx.config.get("eq_preset") or audiofx.DEFAULT_KEY, save=False)
        except Exception as e:
            print("[playback] 音效初始化失败:", e, flush=True)

    def _mpv_running(self) -> bool:
        try:
            return (self._mpv_started and self.mpv is not None
                    and self.mpv.proc is not None
                    and self.mpv.proc.poll() is None
                    and self.mpv._sock is not None)
        except Exception:
            return False

    def _ensure_mpv(self):
        """首次播放前才启动 mpv，并补套启动时暂存的音效链。"""
        if self._mpv_running():
            return
        self.mpv.start()
        self._mpv_started = True
        if self._pending_af is not None:
            if not self.mpv.set_audio_filter(self._pending_af):
                raise MpvError("音效初始化失败")

    def _apply_audio_filter(self, value) -> bool:
        if not self._mpv_running():
            self._pending_af = value
            return True
        try:
            return bool(self.mpv.set_audio_filter(value))
        except Exception as e:
            print("[playback] 设置音效失败:", e, flush=True)
            return False

    # ---------- 音效 ----------
    def custom_gains(self) -> tuple:
        """当前保存的自定义曲线（10 段 dB）。"""
        return audiofx.clamp_gains(self.ctx.config.get("eq_custom") or audiofx.DEFAULT_CUSTOM)

    def set_equalizer(self, key: str, save: bool = True) -> bool:
        """切换均衡器档位；「关闭」会清空 mpv 的 af 链，custom 用已保存的自定义曲线。"""
        if key == audiofx.CUSTOM_KEY:
            return self.set_equalizer_custom(self.custom_gains(), save=save)
        preset = audiofx.preset(key)
        value = audiofx.filter_value(preset["key"])
        ok = self._apply_audio_filter(value)
        self.eq_preset = preset["key"]
        if save:
            self.ctx.config.set("eq_preset", preset["key"])
        if not ok:
            self.error.emit("音效切换失败")
        return ok

    def set_equalizer_custom(self, gains, save: bool = True) -> bool:
        """下发自定义曲线并切到「自定义」档（全 0 等价于原声）。"""
        gains = audiofx.clamp_gains(gains)
        value = audiofx.filter_from_gains(gains)
        ok = self._apply_audio_filter(value)
        self.eq_preset = audiofx.CUSTOM_KEY
        if save:
            self.ctx.config.set("eq_custom", list(gains))
            self.ctx.config.set("eq_preset", audiofx.CUSTOM_KEY)
        if not ok:
            self.error.emit("音效切换失败")
        return ok


    # ---------- 查询 ----------
    def current(self) -> Track | None:
        if 0 <= self.index < len(self.queue):
            return self.queue[self.index]
        return None

    def position(self):
        return self._pos, self._dur

    def mode_label(self) -> str:
        return MODE_LABELS.get(self.mode, self.mode)

    # ---------- 队列 ----------
    def set_queue(self, tracks, index=0, source: TrackSource | None = None, autoplay=True):
        self.queue = list(tracks or [])
        self.index = max(0, min(index, len(self.queue) - 1)) if self.queue else -1
        self.source = source
        self._roam = None
        self.queueChanged.emit()
        if autoplay and self.queue:
            self._load(self.index)

    def play_track(self, track: Track, queue=None, index=0, source=None):
        if queue is not None:
            self.queue = list(queue)
            self.index = max(0, min(index, len(self.queue) - 1))
            self.source = source
            self.queueChanged.emit()
        else:
            if track not in self.queue:
                self.queue.append(track)
                self.queueChanged.emit()
            self.index = self.queue.index(track)
        self._load(self.index)

    def enqueue(self, tracks):
        self.queue.extend(tracks)
        self.queueChanged.emit()

    def remove_at(self, idx):
        if 0 <= idx < len(self.queue):
            self.queue.pop(idx)
            if idx < self.index:
                self.index -= 1
            elif idx == self.index:
                self.index = min(self.index, len(self.queue) - 1)
            self.queueChanged.emit()

    # ---------- 载入 ----------
    # 起播看门狗：prepare 走的是 HTTP + QThreadPool，真机上遇到过「队列已经有了、
    # 页面也画出来了，但 ok/err 一个都没回来」的窗口——封面转圈、歌词一直
    # 「歌词加载中…」、进度条停在 0:00。这种时候界面没有任何自愈能力，只能等人
    # 退出去重进。所以给 loading 加两段计时：8 秒没动静自动重试一次载入，
    # 再等 20 秒仍是 loading 就判失败、把浮层上的转圈换成一句能看懂的错。
    LOAD_STALL_RETRY = 8.0
    LOAD_STALL_GIVEUP = 20.0

    def _load(self, idx, start: float | None = None, _retry: bool = False):
        if not (0 <= idx < len(self.queue)):
            return
        self.index = idx
        track = self.queue[idx]
        self._generation += 1
        gen = self._generation
        self._load_ts = time.time()
        self.state = "loading"
        if not _retry:
            self._stall_retried = False
        self._loading_since = time.time()
        self._pos, self._dur = 0.0, max(0.0, (track.duration_ms or 0) / 1000.0)
        self.trackChanged.emit(track)
        self.positionChanged.emit(self._pos, self._dur)

        def work():
            return self.ctx.provider.prepare(track)

        def ok(playable):
            if gen != self._generation:
                return
            try:
                # 用元数据刷新过的那份曲目（带最新 isFavorite / accessStatus）替换队列项，
                # 让播放页的收藏红心、其他页面的心形状态都是准的。
                try:
                    if 0 <= idx < len(self.queue):
                        old_t = self.queue[idx]
                        new_t = playable.track
                        changed = (bool(getattr(old_t, "is_favorite", False))
                                   != bool(getattr(new_t, "is_favorite", False))
                                   or getattr(old_t, "cover_id", None) != getattr(new_t, "cover_id", None))
                        self.queue[idx] = new_t
                        if changed:
                            self.trackChanged.emit(new_t)
                except Exception:
                    pass
                if not self._mpv_running():
                    self._ensure_mpv()
                if not self.mpv.set_headers(playable.headers):
                    raise MpvError("mpv header update failed")
                if not self.mpv.loadfile(playable.stream_url, start=start):
                    raise MpvError("loadfile failed")
                self.mpv.set_volume(int(self.ctx.config.get("volume") or 100))
                self.mpv.play()
                self.state = "playing"
                self._loading_since = 0.0
                self._dur = max(self._dur, (playable.track.duration_ms or 0) / 1000.0)
                self.stateChanged.emit(self.state)
            except Exception as e:
                print("[playback] 载入失败:", e, flush=True)
                self.state = "paused"
                self.stateChanged.emit(self.state)
                self.error.emit("播放失败：%s" % e)

        def err(e):
            if gen != self._generation:
                return
            print("[playback] prepare 失败:", e, flush=True)
            self.state = "paused"
            self._loading_since = 0.0
            self.stateChanged.emit(self.state)
            msg = "该曲目暂不可播放" if isinstance(e, MusicApiError) else ("网络异常" if "urlopen" in str(e) else str(e))
            self.error.emit(msg)

        run_bg(work, ok, err)

    # ---------- 传输 ----------
    def toggle_pause(self):
        if self.current() is None or not self._mpv_running():
            return
        try:
            self.mpv.toggle_pause()
            self.state = "paused" if self.mpv.is_paused() else "playing"
        except Exception:
            pass
        self.stateChanged.emit(self.state)

    def pause(self):
        if self.state == "playing":
            self.toggle_pause()

    def play(self):
        if self.state == "paused":
            self.toggle_pause()

    def seek_to(self, seconds: float):
        if not self._mpv_running():
            return
        dur = self._dur or 0
        seconds = max(0.0, min(float(seconds), dur if dur > 0 else float(seconds)))
        try:
            self.mpv.seek_absolute(seconds)
            self._pos = seconds
            self.positionChanged.emit(self._pos, self._dur)
        except Exception:
            pass

    def seek_rel(self, delta: float):
        self.seek_to(self._pos + delta)

    def set_mode(self, mode: str):
        if mode not in MODES:
            return
        self.mode = mode
        self.ctx.config.set("play_mode", mode)
        self.queueChanged.emit()

    def cycle_mode(self):
        self.set_mode(MODES[(MODES.index(self.mode) + 1) % len(MODES)] if self.mode in MODES else "list_loop")

    def stop(self):
        if self._mpv_running():
            try:
                self.mpv.command("stop")
            except Exception:
                pass
        self.state = "stopped"
        self._pos = 0.0
        self.stateChanged.emit(self.state)

    # ---------- 下一首/上一首 ----------
    def next(self, user=True):
        if not self.queue:
            return
        if self.source is not None and self.source.kind == "roam":
            self._roam_step(1)
            return
        if self.mode == "single" and not user:
            self._load(self.index)
            return
        # 队列里只有这一首（典型场景：语音/搜索点播单曲）：播完或手动切歌时不再重复
        # 自己，改成接一首随机漫游，像电台一样一直放下去。
        # 不再看播放模式：语音点播时用户选的是「顺序播放」也会在这里停住，现场就是
        # 「搜一首歌播完就没声了」；顺序播放的语义只对多首队列生效（播完最后一首即停），
        # 单曲循环仍由上面的 single 分支保持重复。
        if (len(self.queue) == 1 and self.mode != "single"
                and not (self.source is not None and self.source.kind == "roam")):
            self._roam_after_single()
            return
        if self.mode == "shuffle":
            if len(self.queue) > 1:
                nxt = self.index
                while nxt == self.index:
                    nxt = random.randrange(len(self.queue))
                self._load(nxt)
            else:
                self._load(self.index)
            return
        nxt = self.index + 1
        if nxt >= len(self.queue):
            if self.mode in ("list_loop", "shuffle"):
                nxt = 0
            else:
                self.stop()
                return
        self._load(nxt)

    def prev(self):
        if not self.queue:
            return
        if self.source is not None and self.source.kind == "roam":
            self._roam_step(-1)
            return
        if self._pos > 4.0:
            self.seek_to(0)
            return
        prv = self.index - 1
        if prv < 0:
            prv = len(self.queue) - 1 if self.mode == "list_loop" else 0
        self._load(prv)

    # ---------- 漫游 ----------
    def start_roam(self):
        def work():
            return self.ctx.provider.roam_start()

        def ok(nodes):
            if not nodes or not nodes.get("current"):
                self.error.emit("漫游启动失败")
                return
            self._roam = nodes
            self.source = TrackSource(kind="roam", title="随机漫游")
            cur = nodes["current"]["track"]
            self.queue = [cur]
            self.index = 0
            self.queueChanged.emit()
            self.roamChanged.emit(nodes)
            self._load(0)

        def err(e):
            self.error.emit("漫游启动失败：%s" % e)

        run_bg(work, ok, err)

    def _roam_step(self, direction):
        if not self._roam or not self._roam.get("current"):
            return
        roam_id = self._roam["current"]["roam_id"]
        if direction > 0:
            def work():
                return self.ctx.provider.roam_next(roam_id)
        else:
            def work():
                return self.ctx.provider.roam_previous(roam_id)

        def ok(nodes):
            if not nodes or not nodes.get("current"):
                self.error.emit("漫游取歌失败")
                return
            self._roam = nodes
            cur = nodes["current"]["track"]
            self.queue.append(cur)
            self.index = len(self.queue) - 1
            self.queueChanged.emit()
            self.roamChanged.emit(nodes)
            self._load(self.index)

        def err(e):
            self.error.emit("漫游取歌失败：%s" % e)

        run_bg(work, ok, err)

    def _roam_after_single(self):
        """单曲队列播完后接随机漫游，避免「队列只有一首就一直重复这一首」。

        把漫游电台的第一首接在队列末尾继续播，刚播完的那首留在队列里当历史；
        之后 next/prev 都走漫游接口续歌。漫游首曲若又抽回刚播完的这首，再要一首。
        """
        if self._roam_pending:
            return
        self._roam_pending = True
        gen = self._generation
        just_played = self.current()

        def work():
            nodes = self.ctx.provider.roam_start()
            tries = 0
            while (isinstance(nodes, dict) and nodes.get("current") and just_played is not None
                   and nodes["current"]["track"].guid == just_played.guid and tries < 2):
                roam_id = nodes["current"].get("roam_id")
                if not roam_id:
                    break
                nxt = self.ctx.provider.roam_next(roam_id)
                if not nxt or not nxt.get("current"):
                    break
                nodes = nxt
                tries += 1
            return nodes

        def ok(nodes):
            self._roam_pending = False
            if gen != self._generation:
                return   # 期间用户换了别的队列，丢弃这次漫游结果
            if not nodes or not nodes.get("current"):
                self.error.emit("随机漫游启动失败，继续播放当前曲目")
                self._load(self.index)
                return
            self._roam = nodes
            self.source = TrackSource(kind="roam", title="随机漫游")
            self.queue.append(nodes["current"]["track"])
            self.index = len(self.queue) - 1
            print("[playback] 单曲队列不再重复，已接随机漫游：%s" % (self.queue[-1].title,), flush=True)
            self.queueChanged.emit()
            self.roamChanged.emit(nodes)
            self._load(self.index)

        def err(e):
            self._roam_pending = False
            if gen != self._generation:
                return
            self.error.emit("随机漫游启动失败：%s" % e)
            self._load(self.index)

        run_bg(work, ok, err)

    # ---------- 轮询 ----------
    def _poll(self):
        if self.mpv is None:
            return
        # 注意：不管当前 state 是什么都要把事件抽干，否则 loadfile("replace") 给旧文件
        # 产生的 end-file(reason=stop) 会积压在队列里，等下一首开始后被误判成「播完了」，
        # 于是疯狂自动下一首（一秒切十几首）。
        if self._mpv_running():
            try:
                for ev in self.mpv.drain_events():
                    name = ev.get("event")
                    if name == "end-file":
                        self._on_end_file(ev)
                    elif name == "file-loaded":
                        self._on_file_loaded()
            except Exception:
                pass
        try:
            if self.state == "loading" and self._loading_since:
                waited = time.time() - self._loading_since
                if waited >= self.LOAD_STALL_GIVEUP:
                    self._loading_since = 0.0
                    print("[playback] 起播 %.0f 秒没有任何进展，判定失败" % waited, flush=True)
                    self.state = "paused"
                    self.stateChanged.emit(self.state)
                    self.error.emit("播放没能开始（音乐服务或网络没响应），按返回退出重试")
                elif waited >= self.LOAD_STALL_RETRY and not self._stall_retried:
                    self._stall_retried = True
                    print("[playback] 起播 %.0f 秒没动静，重试一次" % waited, flush=True)
                    self._load(self.index, _retry=True)
        except Exception:
            pass
        try:
            if self.state == "playing" and self._mpv_running():
                pos = self.mpv.time_pos()
                dur = self.mpv.duration()
                track = self.current()
                # mpv 报的是真实流时长（在线源可能是 30s 试听片段），优先用它；
                # 流还没就绪时退回曲库 DTO 的时长，避免进度条是 0。
                known = (track.duration_ms or 0) / 1000.0 if track is not None else 0.0
                if dur > 0:
                    self._dur = dur
                elif known > 0:
                    self._dur = known
                self._pos = max(0.0, pos)
                self.positionChanged.emit(self._pos, self._dur)
        except Exception:
            pass

    def _on_file_loaded(self):
        """mpv 真正开始播放一个文件时触发：确认状态并把失败计数清零。"""
        self._consecutive_errors = 0
        self._loading_since = 0.0
        if self.state == "loading":
            self.state = "playing"
            self.stateChanged.emit(self.state)

    def _on_end_file(self, ev):
        """只在 reason=eof（自然播完）时自动下一首。

        reason=stop/redirect/quit 是 loadfile 换源、退出等引起的，不能当播完；
        reason=error 是加载失败（比如在线曲目没有本地缓存返回 404），提示后跳下一首，
        但连续失败 3 次就停下来，避免坏流把整个队列刷完。
        """
        reason = str(ev.get("reason") or "")
        try:
            self.mpv._log("end-file reason=%s error=%s" % (reason, ev.get("file_error")))
        except Exception:
            pass
        if reason == "error":
            self._loading_since = 0.0
            self._consecutive_errors += 1
            if self._consecutive_errors >= 3:
                self.state = "paused"
                self.stateChanged.emit(self.state)
                self.error.emit("连续多首无法播放，已暂停")
                return
            if time.time() - self._load_ts < 1.5:
                # 刚发出 loadfile 就报 error：不是「这首不能放」，多半是本机这一层的
                # 问题（音频输出初始化失败、流地址当场断开）。跳下一首只会把整队刷完，
                # 还会让界面停在 0:00 却装作在播。直接判失败，让人能看见。
                self.state = "paused"
                self.stateChanged.emit(self.state)
                self.error.emit("播放没能开始（音频输出失败），按返回退出重试")
                return
            self.error.emit("这首无法播放，已跳到下一首")
            self._schedule_next()
            return
        if reason != "eof":
            return
        self._schedule_next()

    def _schedule_next(self):
        """防抖：刚 loadfile 不到 1 秒就来的 end-file 一定是旧文件事件，忽略。"""
        if time.time() - self._load_ts < 1.0:
            return
        if self._eof_handled:
            return
        self._eof_handled = True
        QTimer.singleShot(0, self._after_eof)

    def _after_eof(self):
        self._eof_handled = False
        if not self.queue:
            return
        if self.mode == "single":
            self._load(self.index)
        else:
            self.next(user=False)

    def cleanup(self):
        try:
            self._timer.stop()
        except Exception:
            pass
        if self._mpv_running():
            try:
                self.mpv.stop()
            except Exception:
                pass
