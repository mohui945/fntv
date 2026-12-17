"""语音点歌用的本地曲名索引。

后端没有搜索接口（/api/v1 只有 track/list 分页），所以「播放 X」以前每来一句就
分页扫全库：真机 7540 首、151 页 HTTP、12 线程并发也要 5~20 秒。这段时间里
控制口的 accept 线程被扫库占着，下一句点歌、桌面每 20 秒一次的巡检 ping 全在
backlog 里排队，用户看到的就是「说了没反应」「发不进去：timed out」。

现在把全库曲名在后台索引一次落盘，之后点歌只查内存（毫秒级），索引过期或曲库
总数变了由后台线程静默刷新——刷新期间照样能立刻回答问题，请求路径上永远不扫库。

索引里只存点歌要用的字段（guid 起播、标题/歌手/专辑显示、封面、时长），
不存收藏状态与播放地址：那些每次 prepare 都从服务端拿最新的。
"""
from __future__ import annotations

import json
import os
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor

INDEX_VERSION = 1
PAGE_SIZE = 50
MAX_PAGES = 400
# 索引超过这个时间就派后台线程去核一遍（只发 1 个请求比总数，数变了才扫全库）
REFRESH_AFTER = 600

# 落盘字段（顺序无所谓，读的时候按 key 取）
_FIELDS = ("guid", "title", "artist_name", "album_name", "cover_id",
           "duration_ms", "is_cue", "audio_format")


def norm(text) -> str:
    """大小写/全角/标点归一：比较曲名时这些都不该影响匹配。"""
    s = unicodedata.normalize("NFKC", str(text or "")).lower()
    out = []
    for ch in s:
        if ch.isspace() or unicodedata.category(ch).startswith("P") or ch in "·—_-+&":
            continue
        out.append(ch)
    return "".join(out)


def score(title: str, artist: str, album: str, q: str) -> int:
    """命中打分（q/title/artist/album 都是 norm 过的）。-1 表示不命中。"""
    if not q:
        return -1
    if title == q:
        return 240
    if q in title:
        return 190
    if artist == q:
        return 170
    if q in artist:
        return 140
    if q in album:
        return 100
    return -1


class TrackIndex:
    """全库曲名索引：内存查，磁盘存，后台刷。"""

    def __init__(self, provider, path: str | None = None):
        self.provider = provider
        self.path = path or _default_path()
        self._lock = threading.Lock()
        self._rows: list = []          # 原始 dict 列表（落盘/回填 Track 用）
        self._keys: list = []          # 与 _rows 对齐的 (title, artist, album) 归一值
        self._total = 0
        self._built = 0.0
        self._refreshing = False
        self._load()

    # ---------------------------------------------------------------- 存取
    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return
        if not isinstance(data, dict) or data.get("v") != INDEX_VERSION:
            return
        rows = [r for r in (data.get("tracks") or []) if isinstance(r, dict) and r.get("guid")]
        with self._lock:
            self._rows = rows
            self._keys = [(norm(r.get("title")), norm(r.get("artist_name")),
                           norm(r.get("album_name"))) for r in rows]
            self._total = int(data.get("total") or len(rows))
            self._built = float(data.get("built") or 0.0)

    def _save(self, rows, total):
        payload = {"v": INDEX_VERSION, "built": time.time(), "total": total,
                   "tracks": rows}
        tmp = self.path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, separators=(",", ":"))
            os.replace(tmp, self.path)
        except OSError as exc:
            print("[index] 写索引失败: %s" % exc, flush=True)

    # ---------------------------------------------------------------- 查询
    def size(self) -> int:
        with self._lock:
            return len(self._rows)

    def ready(self) -> bool:
        return self.size() > 0

    def search(self, query: str):
        """内存里找最像的一首，返回 (Track | None, 参与比较的曲目数)。"""
        q = norm(query)
        if not q:
            return None, 0
        with self._lock:
            rows, keys = self._rows, self._keys
        best_i, best_score = -1, 0
        for i, (tn, an, aln) in enumerate(keys):
            s = score(tn, an, aln, q)
            if s > best_score:
                best_i, best_score = i, s
                if s >= 240:            # 完全同名，没有更高分了
                    break
        if best_i < 0:
            return None, len(rows)
        return _to_track(rows[best_i]), len(rows)

    # ---------------------------------------------------------------- 构建
    def ensure_refreshed(self, max_age: float = REFRESH_AFTER):
        """索引缺失/过期/可能长歌了，就派后台线程去刷；本调用立刻返回。

        注意这里一次网络请求都不发：调用点在控制口和 GUI 线程上，任何同步 HTTP
        都会把界面顶住。过期判断用本地时间，跟服务端对不对得上由后台线程拿
        `total` 核一遍（一次请求），总数变了才真正扫全库。
        """
        with self._lock:
            if self._refreshing:
                return False
            if self._rows and (time.time() - self._built <= max_age):
                return False
            self._refreshing = True
        threading.Thread(target=self._refresh, daemon=True, name="trackindex").start()
        return True

    def _server_total(self) -> int:
        try:
            page = self.provider.all_tracks(1, 1)
            return int(getattr(page, "total", 0) or 0)
        except Exception:
            return 0

    def _refresh(self):
        t0 = time.time()
        try:
            total = self._server_total()
            with self._lock:
                have = len(self._rows)
            if have and total and total == self._total:
                # 数目对得上：只是时间到了，不动内存里的索引
                self._built = time.time()
                self._save(self._rows, self._total)
                print("[index] 曲库仍是 %d 首，索引不用重建" % total, flush=True)
                return
            rows, total = _scan_all(self.provider)
            if rows:
                keys = [(norm(r.get("title")), norm(r.get("artist_name")),
                         norm(r.get("album_name"))) for r in rows]
                with self._lock:
                    self._rows, self._keys = rows, keys
                    self._total = total or len(rows)
                    self._built = time.time()
                self._save(rows, self._total)
                print("[index] 曲库索引就绪：%d 首，用时 %.1fs"
                      % (len(rows), time.time() - t0), flush=True)
            else:
                print("[index] 曲库索引为空（服务端没返回曲目）", flush=True)
        except Exception as exc:  # noqa: BLE001
            print("[index] 建索引失败: %r" % (exc,), flush=True)
        finally:
            with self._lock:
                self._refreshing = False


def _scan_all(provider):
    """分页把全库拉一遍（12 线程并发），返回 (rows, total)。"""
    first = provider.all_tracks(1, PAGE_SIZE)
    items = list(getattr(first, "items", []) or [])
    total = int(getattr(first, "total", 0) or len(items))
    rows = [_to_row(t) for t in items]
    pages = max(1, min(MAX_PAGES, -(-total // PAGE_SIZE)))

    def fetch(page):
        try:
            got = provider.all_tracks(page, PAGE_SIZE)
            return list(getattr(got, "items", []) or [])
        except Exception:  # noqa: BLE001 — 单页失败不该毁掉整次索引
            return []

    if pages > 1:
        with ThreadPoolExecutor(max_workers=12) as pool:
            for chunk in pool.map(fetch, range(2, pages + 1)):
                rows.extend(_to_row(t) for t in chunk)
    return rows, total


def _to_row(track) -> dict:
    row = {}
    for name in _FIELDS:
        value = getattr(track, name, None)
        if isinstance(value, (str, int, float, bool)) or value is None:
            row[name] = value
        else:
            row[name] = str(value)
    return row


def _to_track(row: dict):
    from core.models import Track
    kwargs = {name: row.get(name) for name in _FIELDS if name in row}
    kwargs["duration_ms"] = int(kwargs.get("duration_ms") or 0) or 0
    return Track(**kwargs)


def _default_path() -> str:
    from core import config as cfg
    return os.path.join(cfg.config_dir(), "voice_index.json")
