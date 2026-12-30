"""连接/登录页：服务器地址 + 账号 + 密码，自绘虚拟键盘（遥控器可用）。

正常情况下不用在这里输入：先在老米TV桌面面板「影视 / 相册 / 音乐TV」页签配好，
应用启动时直接是已登录状态。这一页只作兜底（面板还没配或临时换服务器）。
登录成功：保存 token/账号到配置，navigate("home")。
"""
from __future__ import annotations

from PyQt6.QtCore import QRect, Qt
from PyQt6.QtGui import QColor, QFont, QPainter

from core.api import MusicApiError
from core.config import normalize_server
from ui import theme as T
from ui.async_bg import run_bg
from ui.pages.base import Page

FIELDS = [
    ("server", "服务器地址", "填 IP，自动补全"),
    ("username", "用户名", ""),
    ("password", "密码", ""),
]

KEY_ROWS = [
    list("1234567890"),
    list("qwertyuiop"),
    list("asdfghjkl."),
    list("zxcvbnm@:-_"),
]
SPECIAL = ["删除", "清空", "完成"]


class LoginPage(Page):
    def __init__(self, app_ctx, parent=None):
        super().__init__(app_ctx, parent)
        self.row = 0
        self.editing = None          # None | 字段下标
        self.key_row = 0
        self.key_col = 0
        self.busy = False
        self.message = ""

    # ---------- 生命周期 ----------
    def activate(self, payload=None):
        cfg = self.ctx.config
        self.values = {
            "server": cfg.server or "",
            "username": cfg.get("username") or "",
            "password": cfg.get("password") or "",
        }
        self.row = 3 if self.values["username"] and self.values["password"] else 0
        self.editing = None
        self.message = ""
        self.update()

    # ---------- 按键 ----------
    def handle_key(self, action: str) -> bool:
        if self.editing is not None:
            return self._key_keyboard(action)
        if action == "back":
            self.navigate.emit("back", None)
            return True
        if action == "up":
            self.row = (self.row - 1) % 4
            self.update()
            return True
        if action == "down":
            self.row = (self.row + 1) % 4
            self.update()
            return True
        if action == "ok":
            if self.row < 3:
                self.editing = self.row
                self.key_row, self.key_col = 0, 0
                self.update()
            else:
                self._login()
            return True
        return False

    def _key_keyboard(self, action: str) -> bool:
        if action == "back":
            self.editing = None
            self.update()
            return True
        if action == "up":
            self.key_row = (self.key_row - 1) % (len(KEY_ROWS) + 1)
            self.key_col = min(self.key_col, len(self._row_keys(self.key_row)) - 1)
            self.update()
            return True
        if action == "down":
            self.key_row = (self.key_row + 1) % (len(KEY_ROWS) + 1)
            self.key_col = min(self.key_col, len(self._row_keys(self.key_row)) - 1)
            self.update()
            return True
        if action == "left":
            n = len(self._row_keys(self.key_row))
            self.key_col = (self.key_col - 1) % n
            self.update()
            return True
        if action == "right":
            n = len(self._row_keys(self.key_row))
            self.key_col = (self.key_col + 1) % n
            self.update()
            return True
        if action == "ok":
            keys = self._row_keys(self.key_row)
            key = keys[self.key_col] if self.key_col < len(keys) else ""
            self._press(key)
            return True
        return False

    def _row_keys(self, idx):
        if idx < len(KEY_ROWS):
            return KEY_ROWS[idx]
        return SPECIAL

    def _press(self, key):
        field = FIELDS[self.editing][0]
        if key == "删除":
            self.values[field] = self.values[field][:-1]
        elif key == "清空":
            self.values[field] = ""
        elif key == "完成":
            self.editing = None
        elif key:
            self.values[field] += key
        self.update()

    # ---------- 登录 ----------
    def _login(self):
        if self.busy:
            return
        server = (self.values.get("server") or "").strip()
        user = (self.values.get("username") or "").strip()
        pwd = self.values.get("password") or ""
        if not server or not user or not pwd:
            self.message = "请填写服务器地址、用户名和密码"
            self.update()
            return
        server = normalize_server(server)
        self.busy = True
        self.message = "正在连接…"
        self.update()
        cfg = self.ctx.config
        cfg.set("server", server)
        self.ctx.api.base = server

        def work():
            info = self.ctx.provider.server_info()
            token, u = self.ctx.provider.login(user, pwd, cfg.device_id)
            return {"server": info, "token": token, "user": u}

        def ok(data):
            self.busy = False
            if not data.get("token"):
                self.message = "登录失败：服务器未返回 token"
                self.update()
                return
            self.ctx.api.token = data["token"]
            cfg.set("token", data["token"])
            cfg.set("username", user)
            cfg.set("password", pwd)
            self.ctx.user = data.get("user")
            self.ctx.server = data.get("server")
            self.message = "连接成功"
            self.update()
            self.navigate.emit("home", None)

        def err(e):
            self.busy = False
            if isinstance(e, MusicApiError):
                if e.auth_failed:
                    self.message = "用户名或密码错误"
                else:
                    self.message = "连接失败：%s" % (e.msg or e)
            else:
                self.message = "网络异常：%s" % e
            self.update()

        run_bg(work, ok, err)

    def pointer_click(self, pos) -> bool:
        """统一鼠标点击：字段、登录按钮与自绘键盘。"""
        w, h = self.width(), self.height()
        card_w = min(int(w * 0.62), T.S(1100))
        x = (w - card_w) // 2
        y = T.S(90) + T.S(140)
        for i in range(len(FIELDS)):
            if QRect(x, y, card_w, T.S(86)).contains(pos):
                self.row = i
                self.editing = i
                self.key_row, self.key_col = 0, 0
                self.update()
                return True
            y += T.S(104)
        btn = QRect(x, y + T.S(8), card_w, T.S(84))
        if btn.contains(pos):
            self.row = 3
            if not self.busy:
                self._login()
            self.update()
            return True
        if self.editing is not None:
            kb_h = int(h * 0.42)
            top = h - kb_h
            if pos.y() < top:
                return False
            rows = list(KEY_ROWS) + [SPECIAL]
            key_h = int(kb_h * 0.13)
            gap = int(kb_h * 0.02)
            ky = top + T.S(44)
            for ri, keys in enumerate(rows):
                widths = [T.S(96) if len(k) == 1 else T.S(150) for k in keys]
                total = sum(widths) + gap * (len(keys) - 1)
                kx = (w - total) // 2
                for ci, key in enumerate(keys):
                    rect = QRect(kx, ky, widths[ci], key_h)
                    if rect.contains(pos):
                        self.key_row, self.key_col = ri, ci
                        self._press(key)
                        return True
                    kx += widths[ci] + gap
                ky += key_h + gap
        return False

    # ---------- 绘制 ----------
    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.fillRect(self.rect(), T.BG)
        w, h = self.width(), self.height()
        card_w = min(int(w * 0.62), T.S(1100))
        x = (w - card_w) // 2
        y = T.S(90)

        p.setPen(QColor("#f26a3d"))
        p.setFont(T.F(22, QFont.Weight.DemiBold))
        p.drawText(QRect(x, y, card_w, T.S(30)), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, "音乐tv · fnOS TV 原生客户端")
        p.setPen(T.TEXT)
        p.setFont(T.F(46, QFont.Weight.DemiBold))
        p.drawText(QRect(x, y + T.S(34), card_w, T.S(60)), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, "连接音乐服务器")
        y += T.S(140)

        for i, (field, label, placeholder) in enumerate(FIELDS):
            focused = self.row == i
            rect = QRect(x, y, card_w, T.S(86))
            p.setBrush(QColor("#1b1e24") if focused else QColor("#15171c"))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(rect, T.S(16), T.S(16))
            if focused:
                pen = p.pen()
                pen.setColor(QColor("#f26a3d"))
                pen.setWidth(max(2, T.S(2)))
                p.setPen(pen)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRoundedRect(rect, T.S(16), T.S(16))
            p.setPen(QColor("#9aa0a8"))
            p.setFont(T.F(18))
            p.drawText(rect.adjusted(T.S(26), T.S(10), 0, 0), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop, label)
            value = self.values.get(field, "")
            if field == "password":
                value = "•" * len(value)
            if not value:
                value = placeholder
                p.setPen(QColor("#5b6069"))
            else:
                p.setPen(QColor("#f2f3f5"))
            p.setFont(T.F(24, QFont.Weight.Medium))
            shown = value
            if self.editing == i:
                shown = shown + "▌"
            p.drawText(rect.adjusted(T.S(26), T.S(26), -T.S(20), 0),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, shown)
            y += T.S(104)

        # 登录按钮
        btn = QRect(x, y + T.S(8), card_w, T.S(84))
        focused = self.row == 3
        p.setBrush(QColor("#f26a3d") if focused else QColor("#3a2a24"))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(btn, T.S(42), T.S(42))
        p.setPen(QColor("#ffffff") if focused else QColor("#f0a184"))
        p.setFont(T.F(26, QFont.Weight.DemiBold))
        p.drawText(btn, Qt.AlignmentFlag.AlignCenter, "登录" if not self.busy else "连接中…")

        if self.message:
            p.setPen(QColor("#f26a3d") if "成功" not in self.message else QColor("#5ad18a"))
            p.setFont(T.F(20))
            p.drawText(QRect(x, y + T.S(104), card_w, T.S(36)),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self.message)

        if self.editing is not None:
            self._paint_keyboard(p, w, h)
        else:
            p.setPen(QColor("#6d737d"))
            p.setFont(T.F(17))
            p.drawText(QRect(x, h - T.S(72), card_w, T.S(26)),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                       "↑ ↓ 选择   OK 编辑/登录   返回 上一级")
            p.setPen(QColor("#f26a3d"))
            p.drawText(QRect(x, h - T.S(44), card_w, T.S(26)),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                       "不想用遥控器输入？请在老米TV桌面面板「影视 / 相册 / 音乐TV」配置")
        p.end()

    def _paint_keyboard(self, p: QPainter, w: int, h: int):
        kb_h = int(h * 0.42)
        top = h - kb_h
        p.setBrush(QColor(12, 13, 16, 245))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRect(QRect(0, top, w, kb_h))
        p.setPen(QColor("#6d737d"))
        p.setFont(T.F(17))
        p.drawText(QRect(T.S(70), top + T.S(10), w - T.S(140), T.S(28)),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   "编辑「%s」：方向键选键，OK 输入，返回 收起键盘" % FIELDS[self.editing][1])

        rows = list(KEY_ROWS) + [SPECIAL]
        key_h = int(kb_h * 0.13)
        gap = int(kb_h * 0.02)
        y = top + T.S(44)
        for ri, keys in enumerate(rows):
            total_w = 0
            widths = []
            for key in keys:
                kw = T.S(96) if len(key) == 1 else T.S(150)
                widths.append(kw)
                total_w += kw
            total_w += gap * (len(keys) - 1)
            x = (w - total_w) // 2
            for ci, key in enumerate(keys):
                kw = widths[ci]
                rect = QRect(x, y, kw, key_h)
                focused = ri == self.key_row and ci == self.key_col
                p.setBrush(QColor("#f26a3d") if focused else QColor("#22252c"))
                p.setPen(Qt.PenStyle.NoPen)
                p.drawRoundedRect(rect, T.S(10), T.S(10))
                p.setPen(QColor("#ffffff") if focused else QColor("#d6d9de"))
                p.setFont(T.F(24 if len(key) == 1 else 19, QFont.Weight.DemiBold))
                p.drawText(rect, Qt.AlignmentFlag.AlignCenter, key)
                x += kw + gap
            y += key_h + gap
