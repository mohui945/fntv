"""音效自定义页：10 段均衡器逐段调增益。

交互：↑↓ 选频段，←→ 调 ±1dB，改动立刻生效（合并连续按键后统一下发，避免爆音），
OK 返回设置页。曲线存在配置里（eq_custom），下次进来自动套上。
"""
from __future__ import annotations

from PyQt6.QtCore import QRect, Qt, QTimer
from PyQt6.QtGui import QColor, QFont, QPainter

from core import audiofx
from ui import theme as T
from ui.pages.base import Page


class EqPage(Page):
    def __init__(self, app_ctx, parent=None):
        super().__init__(app_ctx, parent)
        self.band = 0
        self.gains = list(audiofx.DEFAULT_CUSTOM)
        self._msg = ""
        self._apply_timer = QTimer(self)
        self._apply_timer.setSingleShot(True)
        self._apply_timer.setInterval(120)
        self._apply_timer.timeout.connect(self._apply)

    # ---------- 生命周期 ----------
    def activate(self, payload=None):
        pb = self.ctx.playback
        try:
            self.gains = list(pb.custom_gains())
        except Exception:
            self.gains = list(audiofx.clamp_gains(self.ctx.config.get("eq_custom")))
        self.band = 0
        self._apply()
        self._msg = "已套用自定义曲线，改一下就能听出差别"
        self.update()

    def deactivate(self):
        # 离开前把最后一次改动落下去
        self._apply_timer.stop()
        self._apply()

    def _apply(self) -> None:
        try:
            ok = self.ctx.playback.set_equalizer_custom(self.gains)
        except Exception as e:  # 不影响 UI
            print("[eq] 下发自定义曲线失败:", e, flush=True)
            ok = False
        if not ok and self.gains != list(audiofx.DEFAULT_CUSTOM):
            self._msg = "音效下发失败"
        self.update()

    def _schedule_apply(self):
        self._apply_timer.start()

    # ---------- 按键 ----------
    def handle_key(self, action: str) -> bool:
        if action == "back":
            self.navigate.emit("settings", {"section": 2, "row": 1})
            return True
        if action == "ok":
            self._apply_timer.stop()
            self._apply()
            self.navigate.emit("settings", {"section": 2, "row": 1})
            return True
        if action == "up":
            self.band = (self.band - 1) % len(audiofx.BANDS)
            self.update()
            return True
        if action == "down":
            self.band = (self.band + 1) % len(audiofx.BANDS)
            self.update()
            return True
        if action in ("left", "right"):
            delta = 1.0 if action == "right" else -1.0
            g = self.gains[self.band] + delta
            g = max(-audiofx.GAIN_LIMIT, min(audiofx.GAIN_LIMIT, round(g, 1)))
            self.gains[self.band] = g
            self._msg = "%s Hz：%+.0f dB" % (audiofx.BAND_LABELS[self.band], g)
            self._schedule_apply()
            return True
        return False

    def pointer_click(self, pos) -> bool:
        """统一鼠标点击：点频段选中，点上半区 +1dB、下半区 -1dB。"""
        w, h = self.width(), self.height()
        left, right = T.S(150), w - T.S(150)
        top, bottom = T.S(230), h - T.S(230)
        if not (0 <= pos.y() <= h):
            return False
        slot = (right - left) / float(len(audiofx.BANDS))
        idx = int((pos.x() - left) // max(1.0, slot))
        if idx < 0 or idx >= len(audiofx.BANDS):
            return False
        self.band = idx
        center = (top + bottom) / 2.0
        if pos.y() < center:
            g = min(audiofx.GAIN_LIMIT, round(self.gains[idx] + 1.0, 1))
        else:
            g = max(-audiofx.GAIN_LIMIT, round(self.gains[idx] - 1.0, 1))
        self.gains[idx] = g
        self._msg = "%s Hz：%+.0f dB" % (audiofx.BAND_LABELS[idx], g)
        self._schedule_apply()
        self.update()
        return True

    # ---------- 绘制 ----------
    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.fillRect(self.rect(), T.BG)
        w, h = self.width(), self.height()

        p.setPen(T.TEXT)
        p.setFont(T.F(40, QFont.Weight.DemiBold))
        p.drawText(QRect(T.S(70), T.S(48), w - T.S(140), T.S(60)),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, "设置 · 音效自定义")

        p.setPen(QColor("#6d737d"))
        p.setFont(T.F(18))
        p.drawText(QRect(T.S(70), T.S(108), w - T.S(140), T.S(30)),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   "← → 调整当前频段 ±1dB    ↑ ↓ 换频段    OK 完成返回")

        left, right = T.S(150), w - T.S(150)
        top, bottom = T.S(230), h - T.S(230)
        center = (top + bottom) / 2.0
        slot = (right - left) / float(len(audiofx.BANDS))
        bar_w = min(T.S(64), slot * 0.62)
        px_per_db = (bottom - top) / 2.0 / audiofx.GAIN_LIMIT

        # 0dB 基准线
        p.setPen(QColor(255, 255, 255, 34))
        p.drawLine(int(left), int(center), int(right), int(center))

        for i, (freq, lab) in enumerate(zip(audiofx.BANDS, audiofx.BAND_LABELS)):
            cx = left + slot * i + slot / 2.0
            focused = i == self.band
            gain = self.gains[i]
            track = QRect(int(cx - bar_w / 2), int(top), int(bar_w), int(bottom - top))
            # 轨道
            p.setBrush(QColor("#171a20") if not focused else QColor("#1e222a"))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(track, T.S(12), T.S(12))

            # 增益条：从 0dB 线往上下长
            gy = center - gain * px_per_db
            y0, y1 = (center, gy) if gain >= 0 else (gy, center)
            if abs(gain) >= 0.5:
                fill = QRect(int(cx - bar_w / 2), int(min(y0, y1)), int(bar_w), int(max(T.S(4), abs(y1 - y0))))
                p.setBrush(QColor("#f26a3d") if focused else QColor("#3E8BFF"))
                p.drawRoundedRect(fill, T.S(10), T.S(10))

            # 焦点框
            if focused:
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QColor("#f26a3d"))
                p.drawRoundedRect(track.adjusted(-T.S(6), -T.S(6), T.S(6), T.S(6)), T.S(16), T.S(16))

            # 数值
            p.setPen(QColor("#f2f3f5") if focused else QColor("#c8ccd2"))
            p.setFont(T.F(22, QFont.Weight.DemiBold if focused else QFont.Weight.Normal))
            txt_y = gy - T.S(34) if gain >= 0 else gy + T.S(8)
            txt_y = max(top + T.S(32), min(bottom - T.S(6), txt_y))
            p.drawText(QRect(int(cx - slot / 2), int(txt_y) - T.S(28), int(slot), T.S(28)),
                       Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                       "%+.0f dB" % gain)

            # 频率
            p.setPen(QColor("#f26a3d") if focused else QColor("#9aa0a8"))
            p.setFont(T.F(22, QFont.Weight.DemiBold if focused else QFont.Weight.Normal))
            p.drawText(QRect(int(cx - slot / 2), int(bottom + T.S(28)), int(slot), T.S(32)),
                       Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter, lab)

        p.setPen(QColor("#6d737d"))
        p.setFont(T.F(16))
        p.drawText(QRect(T.S(150), int(bottom + T.S(80)), w - T.S(300), T.S(26)),
                   Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                   "单位 Hz（1k/2k/4k/8k/16k 为 kHz）　范围 ±%d dB　全 0 即为原声" % int(audiofx.GAIN_LIMIT))

        if self._msg:
            p.setPen(QColor("#f26a3d"))
            p.setFont(T.F(20))
            p.drawText(QRect(T.S(150), h - T.S(88), w - T.S(300), T.S(34)),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self._msg)
        p.end()
