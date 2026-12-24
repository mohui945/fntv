# coding: utf-8
"""系统、配置、显示、硬件与桌面生命周期路由。

由 panel.py 注入 _P（面板模块代理）；Handler 在 panel_routes.py 中继承本 mixin。
"""

__all__ = ['SystemRoutesMixin']

class SystemRoutesMixin:
    """系统、配置、显示、硬件与桌面生命周期路由。"""

    def _get_remote_ping(self, path=None, query=None, data=None):
        st = _P.remote_agent_cmd({"t": "state"})
        st["pair_left"] = _P.remote_pair_left()
        self._json(st)
        return

    def _get_display(self, path=None, query=None, data=None):
        self._json(_P.display_state())
        return

    def _get_status(self, path=None, query=None, data=None):
        self._json(_P.collect_status())
        return

    def _get_config(self, path=None, query=None, data=None):
        conf = self.services.config.redact(self.services.config.read())
        conf["screen_idle_sec"] = str(_P.read_screen_idle())
        # 密码一律不回传给页面：面板 HTML 里只要带了明文密码，任何一个
        # 能读到页面的人（或一次误截图）就等于拿到了 NAS 凭据。
        # 页面需要知道的只是「存没存」——够用来显示状态了。
        self._json(conf)
        return

    def _get_installed_apps(self, path=None, query=None, data=None):
        self._json({"ok": True, "apps": _P.discover_installed_apps()})
        return

    def _get_live_source(self, path=None, query=None, data=None):
        data = _P.read_live_source()
        self._json({"ok": True, "m3u": data.get("m3u", ""),
                    "channels": data.get("channels", 0),
                    "updated": data.get("updated", "")})
        return

    def _get_entry_diag(self, path=None, query=None, data=None):
        # 只读诊断：检查应用 socket 与统一网关声明 + 最近几条入口日志。
        logs = []
        try:
            with open(_P.LOG_PATH, encoding="utf-8", errors="replace") as fh:
                logs = [ln.rstrip() for ln in fh if "入口" in ln][-8:]
        except OSError:
            pass
        self._json({"ok": True, "rows": _P.gateway_status(), "log": logs})
        return

    def _get_login_diag(self, path=None, query=None, data=None):
        user = self.services.config.read().get("user", "")
        self._json({"ok": True, "diag": _P.login_diagnostics(user)})
        return

    def _get_hw_drivers(self, path=None, query=None, data=None):
        if _P.hw_driver is None:
            self._json({"ok": False, "available": False,
                        "error": "驱动检测模块未加载（%s）"
                                 % (_P.HW_IMPORT_ERROR or "未知原因")})
            return
        force = (query.get("force", ["0"])[0] == "1")
        try:
            data = _P.hw_driver.detect(force=force)
        except Exception as exc:             # noqa: BLE001
            self._json({"ok": False, "available": True,
                        "error": "检测失败：%r" % (exc,)})
            return
        self._json({"ok": True, "available": True, "hw": data,
                    "action": self.services.tasks.status("hw")})
        return

    def _post_desktop(self, path=None, query=None, data=None):
        action = str(data.get("action", ""))
        if action not in ("start", "stop"):
            self._json({"ok": False, "error": "action 必须是 start 或 stop"}, 400)
            return
        ok, issue = self.services.tasks.submit("desktop", action)
        self._json({"ok": ok, "accepted": ok, "error": issue}, 200 if ok else 409)

    def _post_autostart(self, path=None, query=None, data=None):
        conf = self.services.config.read()
        newv = "0" if conf["autostart"] == "1" else "1"
        conf["autostart"] = newv
        _P.apply_autostart(newv)
        self.services.config.write(conf)
        self._json({"ok": True, "enabled": newv == "1"})

    def _post_config(self, path=None, query=None, data=None):
        current = self.services.config.read()
        merged = dict(current)
        # 审计 FNTV-01：这个接口既能改面板密码、也能写 NAS 账号口令，
        # 局域网免密状态下这就等于「谁都能把主人锁在门外」。所以在
        # 空密码 + 非本机的请求里，只放行不碰这两样的字段。
        strict = not self._secret_ok()
        for key in ("user", "audio", "root_login", "autostart",
                    "stop_deps", "nas_user", "nas_pass",
                    "ops_auto_rollback", "ops_auto_rollback_confirm"):
            if key in data:
                merged[key] = data[key]
        if data.get("ops_webhook_clear"):
            merged["ops_webhook_url"] = ""
        elif "ops_webhook_url" in data:
            hook_val = str(data.get("ops_webhook_url") or "").strip()
            # 空串/掩码表示保持原地址；要清除用单独的 ops_webhook_clear。
            if hook_val and hook_val != "***":
                merged["ops_webhook_url"] = hook_val
        # 相册密码留空 = 保持原来的，避免每次保存配置都把密码清掉
        if not str(data.get("nas_pass") or ""):
            merged["nas_pass"] = current.get("nas_pass", "")
            if not str(data.get("nas_user") or ""):
                merged["nas_user"] = current.get("nas_user", "")
        # 息屏时间不进 desktop.conf（见 SCREEN_CONF 那段注释），单独落盘
        idle_sec = None
        if "screen_idle_sec" in data:
            try:
                idle_sec = int(str(data["screen_idle_sec"]).strip())
            except (TypeError, ValueError):
                self._json({"ok": False,
                            "error": "息屏时间必须是整数秒（0 = 不自动息屏）"}, 400)
                return
            if idle_sec < 0 or idle_sec > _P.SCREEN_IDLE_MAX:
                self._json({"ok": False,
                            "error": "息屏时间要在 0～%d 秒之间（0 = 不自动息屏）"
                                     % _P.SCREEN_IDLE_MAX}, 400)
                return
        if data.get("panel_pwd") not in (None, "", "__KEEP__"):
            # 面板密码修改只允许走专用接口 /api/panel/change-password
            # （必须验证当前密码），通用保存配置不能直接改密。
            self._json({"ok": False,
                        "error": "修改面板密码请使用「修改面板密码」入口（需验证当前密码）"},
                       400)
            return
        if strict and (
                str(merged.get("nas_pass") or "") != str(current.get("nas_pass") or "")):
            self._json({"ok": False, "auth_required": True, "secret": True,
                        "error": "空密码时修改 NAS 账号口令只允许"
                                 "在 NAS 本机操作，请先设置面板访问密码"},
                       403)
            return
        new_conf, err = _P.validate(merged)
        if err:
            self._json({"ok": False, "error": err}, 400)
            return
        changed = False
        self.services.config.write(new_conf)
        if new_conf["panel_pwd"] != current["panel_pwd"]:
            # BUG-4 修复：TOKENS 以密码值为键，改密只是让旧键查不到，
            # 旧条目仍在；改回原密码会让改密前泄露的 token 在 TTL 内复活。
            # 改密即显式吊销旧密码的全部会话。
            self.services.auth.revoke_password(current["panel_pwd"])
        if new_conf.get("nas_user"):
            self.services.nas.apply_credentials(new_conf)
            try:
                # 面板保存 NAS 账号 = 所有内置应用共用账号：同步进影视TV
                # 配置（覆盖账号口令并清旧 token）。以前只写了相册凭据，
                # 影视TV 一直停在首装时生成的空账号配置（2.7.163 momo）。
                self.services.nas.sync_media_credentials()
            except Exception as exc:               # noqa: BLE001
                _P.log("同步影视TV账号失败：%r" % (exc,))
        if new_conf["root_login"] != current["root_login"]:
            _P.ensure_lightdm(new_conf["root_login"])
        _P.apply_autostart(new_conf["autostart"])
        if idle_sec is not None:
            _P.write_screen_idle(idle_sec)
        self._json({"ok": True, "changed": changed})

    def _post_live_source(self, path=None, query=None, data=None):
        m3u = str(data.get("m3u") or "").strip()
        if m3u and not (m3u.startswith("http://") or m3u.startswith("https://")):
            self._json({"ok": False, "error": "只支持 http/https 的 M3U 地址"}, 400)
            return
        channels = 0
        if m3u:
            channels = _P.count_live_channels(m3u)
            if channels < 0:
                self._json({"ok": False,
                            "error": "这个地址拉不到频道（不是 M3U 或网络不通），未保存"}, 400)
                return
        info = _P.write_live_source(m3u, channels)
        self._json({"ok": True, "m3u": info["m3u"],
                    "channels": info["channels"],
                    "updated": info["updated"]})
        return

    def _post_display(self, path=None, query=None, data=None):
        # 面板「显示/分辨率」保存按钮就是 POST 到这里（前端见 loadDisplay
        # 下方 dpSave）。2.7.79 之前只有 GET /api/display，POST 落空返回
        # {"error": "not found"}，于是界面上「保存档位」永远失败——真机
        # 点一次就暴露。这里补上独立分支：档位走 display_apply，非 root
        # 时内部会写 /run/fntv/display.mode 并 sudo 调 helper display-set。
        mode = str(data.get("mode") or "auto")
        try:
            st = _P.display_apply(mode)
        except Exception as exc:                   # noqa: BLE001
            self._json({"ok": False, "error": str(exc)}, 400)
            return
        st = dict(st or {})
        st.setdefault("ok", True)
        self._json(st)
        return

    def _post_hw_drivers(self, path=None, query=None, data=None):
        action = str(data.get("action") or "").strip().lower()
        if action not in ("check", "install", "rollback"):
            self._json({"ok": False,
                        "error": "action 必须是 check / install / rollback"}, 400)
            return
        if action == "rollback" and not data.get("confirm"):
            # 回滚会覆盖 /usr/lib/.../dri 下的驱动文件，前端必须显式确认过
            self._json({"ok": False, "error": "回滚需要二次确认"}, 400)
            return
        ok, issue = self.services.tasks.submit("hw", action)
        self._json({"ok": ok, "accepted": ok, "error": issue},
                   200 if ok else 409)

    def _post_install(self, path=None, query=None, data=None):
        result = self.services.installer.install()
        ok = bool(result.get("ok"))
        self._json(result, 200 if ok else 409)
