"""设置页：账号 / 播放 / 外观 / 缓存 / 关于。

交互：左侧分区导航（上下键），右侧条目（上下键移动、左右键改值、OK 切换/执行）。
"""
from __future__ import annotations

import os
import shutil

from PyQt6.QtCore import QRect, Qt
from PyQt6.QtGui import QColor, QFont, QPainter

from core import audiofx
from core import config as config_mod
from ui import theme as T
from ui.async_bg import run_bg
from ui.pages.base import Page

SECTIONS = ["账号", "播放", "音效", "外观", "缓存", "关于"]


class SettingsPage(Page):
    def __init__(self, app_ctx, parent=None):
        super().__init__(app_ctx, parent)
        self.section = 0
        self.row = 0
        self.info = None          # 服务器/用户信息
        self._msg = ""
        self._msg_ticks = 0

    # ---------- 生命周期 ----------
    def activate(self, payload=None):
        # payload 可以指定回到哪个分区/条目（例如从「音效自定义」返回）
        if isinstance(payload, dict):
            try:
                self.section = max(0, min(len(SECTIONS) - 1, int(payload.get("section", 0))))
                self.row = max(0, int(payload.get("row", 0)))
            except (TypeError, ValueError):
                self.section, self.row = 0, 0
        else:
            self.section = 0
            self.row = 0
        self._load_info()
        self.update()

    def _load_info(self):
        def work():
            server = self.ctx.provider.server_info()
            try:
                user = self.ctx.provider.user()
            except Exception:
                user = None
            return {"server": server, "user": user}

        def ok(data):
            self.info = data
            self.update()

        def err(e):
            self._msg = "服务器信息读取失败：%s" % e
            self.update()

        run_bg(work, ok, err)

    # ---------- 条目 ----------
    def _rows(self):
        """返回当前分区的条目列表：[(标题, 值文本, 类型)]，类型=info/toggle/choice/action"""
        cfg = self.ctx.config
        if self.section == 0:  # 账号
            server = (self.info or {}).get("server")
            user = (self.info or {}).get("user")
            return [
                ("服务器", (server.name if server else "-") + ("  " + self.ctx.config.server.replace("http://", "").split("/")[0] if self.ctx.config.server else ""), "info"),
                ("当前账号", (user.name if user else "-"), "info"),
                ("账号角色", ({"admin": "管理员", "user": "普通用户"}.get(getattr(user, "role", ""), getattr(user, "role", "-") or "-")), "info"),
                ("服务器版本", (server.version if server else "-"), "info"),
                ("媒体服务版本", (server.media_version if server else "-"), "info"),
                ("切换账号 / 重新登录", "按 OK 打开登录页", "action"),
                ("退出登录", "清除本机 token", "action"),
                ("退出应用", "按 OK 回到电视桌面", "action"),
            ]
        if self.section == 1:  # 播放
            mode_label = {
                "list_loop": "列表循环", "shuffle": "随机播放",
                "single": "单曲循环", "sequential": "顺序播放",
            }.get(cfg.get("play_mode"), "列表循环")
            return [
                ("播放模式", mode_label, "choice"),
                ("音量", "%d%%" % int(cfg.get("volume") or 100), "choice"),
                ("漫游", "首页「随机漫游」启动", "info"),
            ]
        if self.section == 2:  # 音效
            current = getattr(self.ctx.playback, "eq_preset", None) or cfg.get("eq_preset") or audiofx.DEFAULT_KEY
            rows = []
            for p in audiofx.PRESETS:
                rows.append((p["label"], "使用中" if p["key"] == current else "按 OK 使用", "choice", p["key"]))
                if p["key"] == "off":
                    # 自定义曲线放在「关闭」后面，按 OK 进逐段调节页
                    rows.append((audiofx.CUSTOM_LABEL,
                                 "使用中" if current == audiofx.CUSTOM_KEY else "按 OK 逐段调节",
                                 "eqcustom"))
            return rows
        if self.section == 3:  # 外观
            style = "CD 封面" if cfg.get("player_style") == "cover" else "大海报"
            return [
                ("播放页样式", style, "choice"),
                ("显示歌词", "开启" if cfg.get("show_lyrics") else "关闭", "toggle"),
                ("界面缩放", "%.2fx（跟随屏幕）" % T.scale(), "info"),
            ]
        if self.section == 4:  # 缓存
            size = self._cache_size()
            return [
                ("封面缓存", size, "info"),
                ("清理封面缓存", "按 OK 清理", "action"),
            ]
        # 关于
        return [
            ("应用", "老米音乐 TV 原生客户端", "info"),
            ("版本", "1.0.0", "info"),
            ("运行环境", "fnOS TV 电视桌面 · PyQt6 · mpv", "info"),
            ("接口", "音乐 JSON API（/music/api/v1）", "info"),
        ]

    def _cache_size(self) -> str:
        root = os.path.join(config_mod.config_dir(), "imgcache")
        total = 0
        try:
            for name in os.listdir(root):
                try:
                    total += os.path.getsize(os.path.join(root, name))
                except OSError:
                    pass
        except OSError:
            pass
        if total <= 0:
            return "0 MB"
        return "%.1f MB" % (total / (1024.0 * 1024.0))

    # ---------- 按键 ----------
    def handle_key(self, action: str) -> bool:
        rows = self._rows()
        if action == "back":
            self.navigate.emit("back", None)
            return True
        if action == "left":
            self.section = (self.section - 1) % len(SECTIONS)
            self.row = 0
            self.update()
            return True
        if action == "right":
            self.section = (self.section + 1) % len(SECTIONS)
            self.row = 0
            self.update()
            return True
        if action == "up":
            self.row = (self.row - 1) % max(1, len(rows))
            self.update()
            return True
        if action == "down":
            self.row = (self.row + 1) % max(1, len(rows))
            self.update()
            return True
        if action == "ok":
            if 0 <= self.row < len(rows):
                self._activate_row(rows[self.row])
            return True
        return False

    def _activate_row(self, row):
        title, value, kind = row[0], row[1], row[2]
        cfg = self.ctx.config
        if kind == "action":
            if title.startswith("切换账号"):
                self.navigate.emit("login", None)
            elif title.startswith("退出应用"):
                self.request_exit.emit()
            elif title.startswith("退出登录"):
                self.ctx.api.token = ""
                cfg.set("token", "")
                self._msg = "已退出登录"
                self.navigate.emit("login", None)
            elif title.startswith("清理封面"):
                self._clear_cache()
            return
        if kind == "eqcustom":
            # 进入自定义调节页（该页会立即套用已保存的自定义曲线）
            self.navigate.emit("eq", None)
            return
        if kind == "toggle":
            if title == "显示歌词":
                cfg.set("show_lyrics", not cfg.get("show_lyrics"))
                self.update()
            return
        if kind == "choice":
            if title == "播放模式":
                self.ctx.playback.cycle_mode()
                self.update()
            elif title == "音量":
                v = int(cfg.get("volume") or 100)
                v = 50 if v >= 150 else v + 25
                cfg.set("volume", v)
                self.ctx.playback.mpv.set_volume(v)
                self.update()
            elif title == "播放页样式":
                cfg.set("player_style", "poster" if cfg.get("player_style") == "cover" else "cover")
                self.update()
            elif len(row) > 3:  # 音效预设：row[3] 是预设 key
                ok = self.ctx.playback.set_equalizer(row[3])
                self._msg = ("音效已切换：%s" % title) if ok else "音效切换失败"
                self.update()
            return

    def _clear_cache(self):
        root = os.path.join(config_mod.config_dir(), "imgcache")
        try:
            shutil.rmtree(root, ignore_errors=True)
            os.makedirs(root, exist_ok=True)
            self.ctx.images.clear_memory()
            self._msg = "封面缓存已清理"
        except OSError as e:
            self._msg = "清理失败：%s" % e
        self.update()

    def pointer_click(self, pos) -> bool:
        """统一鼠标点击：左侧分区与右侧设置条目。"""
        w = self.width()
        left_w = int(w * 0.24)
        y = T.S(140)
        for i in range(len(SECTIONS)):
            if QRect(T.S(70), y, left_w, T.S(64)).contains(pos):
                self.section = i
                self.row = 0
                self.update()
                return True
            y += T.S(78)
        rows = self._rows()
        x = T.S(70) + left_w + T.S(60)
        cw = w - x - T.S(90)
        y = T.S(150)
        for i in range(len(rows)):
            if QRect(x, y, cw, T.S(84)).contains(pos):
                self.row = i
                self._activate_row(rows[i])
                self.update()
                return True
            y += T.S(96)
        return False

    # ---------- 绘制 ----------
    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.fillRect(self.rect(), T.BG)
        w, h = self.width(), self.height()
        left_w = int(w * 0.24)

        p.setPen(T.TEXT)
        p.setFont(T.F_role("heading", QFont.Weight.DemiBold))
        p.drawText(QRect(T.S(70), T.S(48), w - T.S(140), T.S(60)),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, "设置")

        # 左侧分区
        y = T.S(140)
        for i, name in enumerate(SECTIONS):
            focused = i == self.section
            rect = QRect(T.S(70), y, left_w, T.S(64))
            if focused:
                p.setBrush(QColor("#1f2229"))
                p.setPen(Qt.PenStyle.NoPen)
                p.drawRoundedRect(rect, T.S(14), T.S(14))
                p.setBrush(QColor("#f26a3d"))
                p.drawRoundedRect(QRect(T.S(70), y + T.S(14), T.S(6), T.S(36)), T.S(3), T.S(3))
            p.setPen(QColor("#f2f3f5") if focused else QColor("#9aa0a8"))
            p.setFont(T.F_role("body", QFont.Weight.DemiBold if focused else QFont.Weight.Normal))
            p.drawText(rect.adjusted(T.S(28), 0, 0, 0), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, name)
            y += T.S(78)

        # 右侧条目
        rows = self._rows()
        x = T.S(70) + left_w + T.S(60)
        cw = w - x - T.S(90)
        y = T.S(150)
        p.setPen(QColor("#6d737d"))
        p.setFont(T.F_role("label"))
        p.drawText(QRect(x, T.S(100), cw, T.S(30)), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   "← → 切换分区    ↑ ↓ 选择    OK 修改")
        for i, row in enumerate(rows):
            title, value, kind = row[0], row[1], row[2]
            focused = i == self.row
            rect = QRect(x, y, cw, T.S(84))
            if focused:
                p.setBrush(QColor("#1b1e24"))
                p.setPen(Qt.PenStyle.NoPen)
                p.drawRoundedRect(rect, T.S(14), T.S(14))
            p.setPen(QColor("#f2f3f5") if focused else QColor("#c8ccd2"))
            p.setFont(T.F_role("body", QFont.Weight.DemiBold if focused else QFont.Weight.Normal))
            p.drawText(rect.adjusted(T.S(28), 0, 0, 0), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, title)
            p.setPen(QColor("#f26a3d") if (focused and kind in ("choice", "toggle", "action")) else QColor("#9aa0a8"))
            p.setFont(T.F_role("body"))
            p.drawText(rect.adjusted(0, 0, -T.S(28), 0), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, value)
            y += T.S(96)

        if self._msg:
            p.setPen(QColor("#f26a3d"))
            p.setFont(T.F_role("label"))
            p.drawText(QRect(x, h - T.S(90), cw, T.S(36)), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self._msg)
        p.end()
