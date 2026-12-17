"""每日推荐：本地抽卡（100 首/天），不再依赖服务端是否下发 isDaily 歌单。

规则（用户 2026-12-06 明确）：
  * 每首歌初始权重 1；
  * 被抽中一次 -> 权重降为 0.1；
  * 每经过一轮（每天一轮）没被抽中 -> 权重 +0.1，最多回到 1；
  * 被收藏的歌权重固定 1，抽中也不衰减。
抽 100 首 = 按权重加权、无放回抽样；当天结果落盘，同一天刷新页面不变。

本模块只跟 dto 打交道（不 import provider，避免循环依赖），由 provider 映射成
领域对象。
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import random
import threading

DAILY_SIZE = 100
PAGE_SIZE = 500


def _to_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class DailyPicker:
    def __init__(self, api, store_dir: str):
        self.api = api
        self.dir = store_dir
        try:
            os.makedirs(self.dir, exist_ok=True)
        except OSError:
            pass
        self.state_path = os.path.join(self.dir, "daily.json")
        self.library_path = os.path.join(self.dir, "library.json")
        self._lock = threading.Lock()
        self._prewarm_thread = None
        self._prewarm_done = False

    # ---------------------------------------------------------------- 存取
    @staticmethod
    def _load(path, default):
        try:
            with open(path, encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return default

    @staticmethod
    def _save(path, obj):
        tmp = path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(obj, fh, ensure_ascii=False, separators=(",", ":"))
            os.replace(tmp, path)
        except OSError as exc:
            print("[daily] save failed: %s" % exc, flush=True)

    def state(self):
        data = self._load(self.state_path, {})
        return data if isinstance(data, dict) else {}

    # ---------------------------------------------------------------- 服务端
    def _paged(self, path: str):
        out = []
        page = 1
        while page <= 80:
            data = self.api.get(path, {"page": page, "size": PAGE_SIZE}) or {}
            if not isinstance(data, dict):
                break
            chunk = data.get("list") or []
            out.extend(chunk)
            total = _to_int(data.get("total"), 0)
            if not chunk or len(chunk) < PAGE_SIZE:
                break
            if total and len(out) >= total:
                break
            page += 1
        return out

    def library(self, force: bool = False):
        """全量曲库（按天缓存）。"""
        today = _dt.date.today().isoformat()
        cached = self._load(self.library_path, {})
        if (not force) and cached.get("date") == today and cached.get("list"):
            return cached["list"]
        tracks = self._paged("track/list")
        self._save(self.library_path, {"date": today, "list": tracks})
        return tracks

    def favorites(self):
        return self._paged("favorite-track/list")

    # ---------------------------------------------------------------- 抽卡
    def today(self, force: bool = False):
        with self._lock:
            """返回今日 100 首 dto（按抽中顺序）。"""
            st = self.state()
            today = _dt.date.today().isoformat()
            if (not force) and st.get("date") == today and st.get("picked"):
                lib = self.library()
                by_guid = {}
                for dto in lib:
                    g = str(dto.get("guid") or "")
                    if g:
                        by_guid[g] = dto
                return [by_guid[g] for g in st["picked"] if g in by_guid]

            lib = self.library(force=True)
            fav_guids = set()
            for dto in self.favorites():
                g = str(dto.get("guid") or "")
                if g:
                    fav_guids.add(g)

            weights = {}
            for key, value in (st.get("weights") or {}).items():
                try:
                    weights[str(key)] = float(value)
                except (TypeError, ValueError):
                    pass

            pool = []
            for dto in lib:
                g = str(dto.get("guid") or "")
                if not g:
                    continue
                if g in fav_guids:
                    w = 1.0
                else:
                    w = weights.get(g, 1.0)
                    w = max(0.0, min(1.0, w))
                pool.append([dto, w])

            picked = []
            for _ in range(min(DAILY_SIZE, len(pool))):
                total = sum(item[1] for item in pool)
                if total <= 0:
                    idx = random.randrange(len(pool))
                else:
                    r = random.random() * total
                    acc, idx = 0.0, len(pool) - 1
                    for i, item in enumerate(pool):
                        acc += item[1]
                        if r <= acc:
                            idx = i
                            break
                picked.append(pool.pop(idx)[0])

            picked_guids = {str(d.get("guid")) for d in picked}
            all_guids = [str(d.get("guid")) for d in lib if d.get("guid")]
            next_weights = {}
            for g in all_guids:
                if g in picked_guids:
                    next_weights[g] = 1.0 if g in fav_guids else 0.1
                else:
                    if g in fav_guids:
                        next_weights[g] = 1.0
                    else:
                        next_weights[g] = min(1.0, weights.get(g, 1.0) + 0.1)

            covers = []
            for d in lib:
                cid = str(d.get("coverId") or "")
                if cid and cid not in covers:
                    covers.append(cid)
                if len(covers) >= 6:
                    break

            self._save(self.state_path, {
                "date": today,
                "picked": [str(d.get("guid")) for d in picked],
                "weights": next_weights,
                "covers": covers,
            })
            print("[daily] %s 抽卡完成：%d 首（库存 %d，收藏 %d）"
                  % (today, len(picked), len(lib), len(fav_guids)), flush=True)
            return picked


    # ---------------------------------------------------------------- 预热
    def prewarm(self):
        """应用启动后后台生成今日推荐，避免首屏/首次进列表空白。"""
        if self._prewarm_thread is not None or self.cached_info().get("count"):
            return
        def work():
            try:
                self.today()
            except Exception as exc:
                print("[daily] prewarm failed: %s" % exc, flush=True)
            finally:
                self._prewarm_done = True
        t = threading.Thread(target=work, daemon=True, name="daily-prewarm")
        self._prewarm_thread = t
        t.start()

    def prewarm_done(self):
        return bool(self._prewarm_done)

    def cached_info(self):
        """只读上次结果，不触发网络：首页卡片用。"""
        st = self.state()
        return {
            "date": st.get("date") or "",
            "count": len(st.get("picked") or []),
            "covers": list(st.get("covers") or []),
        }
