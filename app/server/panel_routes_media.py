# coding: utf-8
"""影视TV、音乐TV、遥控与音频输出路由。

由 panel.py 注入 _P（面板模块代理）；Handler 在 panel_routes.py 中继承本 mixin。
"""

__all__ = ['MediaRoutesMixin']

class MediaRoutesMixin:
    """影视TV、音乐TV、遥控与音频输出路由。"""

    def _get_mediatv(self, path=None, query=None, data=None):
        self._json(_P.media_tv_state())
        return

    def _get_music_state(self, path=None, query=None, data=None):
        code, payload = _P.music_web_invoke("state")
        self._json(payload, code)
        return

    def _post_remote_pair(self, path=None, query=None, data=None):
        # 审计 F-05：遥控配对只在"窗口期"内发 token。窗口由面板按钮开，
        # 时长默认 120 秒，到期自动失效（文件里存的是到期时间戳）。
        secs = 120
        if isinstance(data, dict):
            try:
                secs = int(data.get("seconds") or 120)
            except (TypeError, ValueError):
                secs = 120
        try:
            secs = _P.remote_pair_open(secs)
        except (_P.safe_paths.UnsafePath, OSError) as exc:
            self._json({"ok": False, "error": "写配对窗口失败：%s" % exc}, 500)
            return
        self._json({"ok": True, "seconds": secs, "pair_left": secs})
        return

    def _post_remote_voice(self, path=None, query=None, data=None):
        # 放在 _body() 之前：语音是二进制，先按 JSON 读会把请求体吞掉
        raw = self._raw_body(_P.MAX_VOICE_BODY)
        if raw is None:
            self._json({"ok": False, "error": "bad_voice_body"}, 400)
            return
        if len(raw) < 45 or raw[:4] != b"RIFF" or raw[8:12] != b"WAVE":
            self._json({"ok": False, "error": "not_wav"}, 400)
            return
        self._json(_P.remote_agent_voice(raw))
        return

    def _post_remote_cmd(self, path=None, query=None, data=None):
        if not isinstance(data, dict):
            self._json({"ok": False, "error": "bad_json"}, 400)
            return
        self._json(_P.remote_agent_cmd(data))
        return

    def _post_mediatv_save(self, path=None, query=None, data=None):
        if not isinstance(data, dict):
            self._json({"ok": False, "error": "bad_json"}, 400)
            return
        patch = {}
        server = str(data.get("server") or "").strip()
        username = str(data.get("username") or "").strip()
        password = str(data.get("password") or "")
        decode = str(data.get("decode_mode") or "auto").strip().lower()
        quality = str(data.get("quality") or "auto").strip().lower()
        if decode not in _P.MEDIA_TV_DECODES:
            decode = "auto"
        if quality not in _P.MEDIA_TV_QUALITIES:
            quality = "auto"
        aspect = str(data.get("aspect") or "default").strip()
        channel = str(data.get("audio_channels") or "auto").strip().lower()
        image = str(data.get("image_mode") or "auto").strip().lower()
        if aspect not in _P.MEDIA_TV_ASPECTS:
            aspect = "default"
        if channel not in _P.MEDIA_TV_CHANNELS:
            channel = "auto"
        if image not in _P.MEDIA_TV_IMAGES:
            image = "auto"

        def _flag(key, default):
            raw = str(data.get(key, default)).strip().lower()
            return 1 if raw in ("1", "true", "on", "yes") else 0
        if len(server) > 200 or len(username) > 64:
            self._json({"ok": False, "error": "服务器地址或账号过长"}, 400)
            return
        patch["server"] = server
        patch["username"] = username
        patch["decode_mode"] = decode
        patch["quality"] = quality
        patch["aspect"] = aspect
        patch["audio_channels"] = channel
        patch["image_mode"] = image
        patch["auto_next"] = _flag("auto_next", "1")
        patch["show_play_info"] = _flag("show_play_info", "0")
        patch["audio_spdif"] = _flag("audio_spdif", "0")
        sub_lang = str(data.get("subtitle_language") or "").strip()[:16]
        aud_lang = str(data.get("audio_language") or "").strip()[:16]
        if sub_lang:
            patch["subtitle_language"] = sub_lang
        if aud_lang:
            patch["audio_language"] = aud_lang
        if password:
            # 密码只在真改了的时候覆盖；留空表示「不修改」
            patch["password"] = password
        try:
            cur = _P.media_tv_state()
            # 服务器或账号变了，旧 token 一定失效，先清掉，逼电视重新登录
            if (server and server != (cur.get("server") or "")) or \
               (username and username != (cur.get("username") or "")):
                patch["token"] = ""
            _P.write_media_tv_config(patch)
        except Exception as exc:                       # noqa: BLE001
            self._json({"ok": False, "error": "保存失败：%s" % exc}, 500)
            return
        self._json(dict(_P.media_tv_state(), saved=True))
        return

    def _post_mediatv_logout(self, path=None, query=None, data=None):
        try:
            _P.write_media_tv_config({"token": ""})
        except Exception as exc:                       # noqa: BLE001
            self._json({"ok": False, "error": "退出登录失败：%s" % exc}, 500)
            return
        self._json(dict(_P.media_tv_state(), logged_out=True))
        return

    def _post_mediatv_login(self, path=None, query=None, data=None):
        if not isinstance(data, dict):
            self._json({"ok": False, "error": "bad_json"}, 400)
            return
        server = str(data.get("server") or "").strip()
        username = str(data.get("username") or "").strip()
        password = str(data.get("password") or "")
        try:
            if _P.am_root() or _P.PACKAGE_MODE:
                cur, _user, _p = _P.read_media_tv_config()
                server = server or (cur.get("server") or "")
                username = username or (cur.get("username") or "")
                password = password or (cur.get("password") or "")
                if not username or not password:
                    self._json({"ok": False,
                                "error": "要填账号和密码（密码留空只能用已保存的那份）"}, 400)
                    return
                token, base = self.services.nas.login_media(server, username, password)
                _P.write_media_tv_config({"server": base, "username": username,
                                       "password": password, "token": token})
                got = _P.media_tv_public()
            else:
                got = self.services.nas.login_media_via_helper(
                    server, username, password)
        except Exception as exc:                       # noqa: BLE001
            self._json({"ok": False, "error": str(exc)}, 502)
            return
        self._json(dict(got, logged_in=True))
        return

    def _post_music(self, path=None, query=None, data=None):
        op = path.rsplit("/", 1)[1]
        code, payload = _P.music_web_invoke(
            "cache-clear" if op == "cache-clear" else op, data)
        self._json(payload, code)
        return

    def _post_audio_sink(self, path=None, query=None, data=None):
        # 面板「音频输出」手动切换：sink 为空 = 恢复自动。
        # 手动值优先于启动器的自动规则（3.5mm/HDMI 优先级），
        # 设备被拔掉或点回自动时才回到自动决策。
        sink = str(data.get("sink") or "").strip()
        if len(sink) > 200:
            self._json({"ok": False, "error": "设备名过长"}, 400)
            return
        ok, err = _P.set_audio_sink(sink)
        if not ok:
            self._json({"ok": False, "error": err,
                        "manual": _P.audio_manual_sink()}, 400)
            return
        self._json({"ok": True, "manual": _P.audio_manual_sink(),
                    "sink": sink})
