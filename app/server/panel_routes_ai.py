# coding: utf-8
"""AI 助手、TTS 与语音配置/模型管理路由。

由 panel.py 注入 _P（面板模块代理）；Handler 在 panel_routes.py 中继承本 mixin。
"""

__all__ = ['AiVoiceRoutesMixin']

class AiVoiceRoutesMixin:
    """AI 助手、TTS 与语音配置/模型管理路由。"""

    def _get_ai_status(self, path=None, query=None, data=None):
        bridge = _P.ai_bridge
        if bridge is None:
            self._json({"ok": False, "available": False,
                        "error": "AI 模块未加载：%s" % _P.AI_IMPORT_ERROR})
            return
        st = bridge.status()
        st["ok"] = bool(st.get("available"))
        self._json(st)
        return

    def _get_tts_status(self, path=None, query=None, data=None):
        self._json(_P.tts_status_payload())
        return

    def _get_voice(self, path=None, query=None, data=None):
        data = _P.read_voice_config()
        out = _P.voice_public_config(data)
        # 面板「麦克风设备」下拉框的候选：直接来自 PulseAudio 当前真实输入源，
        # 不再让用户手填机器名。
        try:
            st = _P.audio_state(_P.read_conf().get("user") or _P.detect_user())
            out["mics"] = st.get("mic_detail") or [
                {"name": n, "desc": n} for n in (st.get("mics") or [])]
        except Exception:                       # noqa: BLE001
            out["mics"] = []
        out["ok"] = True
        self._json(out)
        return

    def _get_voice_models(self, path=None, query=None, data=None):
        self._json(_P.voice_models_payload())
        return

    def _get_voice_models_progress(self, path=None, query=None, data=None):
        # 下载时页面 1 秒轮询一次这个接口，只回内存里的任务状态，不扫盘。
        self._json({"ok": True, "job": _P._voice_job_pub()})
        return

    def _post_ai_probe(self, path=None, query=None, data=None):
        # 测连接 + 拉模型列表。地址/密钥没传就用已保存的那份：
        # 「测试连接」不该逼用户先把表单存一遍。
        bridge = _P.ai_bridge
        if bridge is None:
            self._json({"ok": False, "error": "AI 模块未加载：%s" % _P.AI_IMPORT_ERROR}, 500)
            return
        cfg = bridge.load_config()
        base = str(data.get("base") or "").strip() or cfg.get("base", "")
        # 显式填的 key 就用填的；否则只带「属于这台主机」的那份
        # （FNTV-01：别让一次「测试连接」把 Key 送到用户填的任意地址）。
        key = (str(data.get("key") or "").strip()
               or bridge.key_for(cfg, base))
        try:
            ok, models, err, ms = bridge.probe(
                base, key, use_cache=bool(data.get("cache")))
        except Exception as exc:                 # noqa: BLE001
            self._json({"ok": False, "error": "探测失败：%r" % (exc,)}, 500)
            return
        _P.log("AI 测试连接：base=%s 结果=%s 模型=%d 耗时=%dms"
            % (base or "(空)", "成功" if ok else err, len(models), ms))
        self._json({"ok": ok, "models": models, "error": err, "ms": ms,
                    "base": base})
        return

    def _post_tts_config(self, path=None, query=None, data=None):
        voice = str(data.get("voice") or "").strip()
        if not voice:
            self._json({"ok": False, "error": "音色不能为空"}, 400)
            return
        if not _P.re.match(r"^[A-Za-z]{2,3}-[A-Za-z]{2,4}(-[A-Za-z]+)?-[A-Za-z]+Neural$",
                        voice):
            self._json({"ok": False, "error": "音色名不合法：%s" % voice}, 400)
            return
        conf = _P.read_conf()
        conf["tts_voice"] = voice
        try:
            _P.write_conf(conf)
        except (OSError, ValueError) as exc:
            self._json({"ok": False, "error": "保存失败：%r" % (exc,)}, 500)
            return
        # desktop.conf 是 0600 root 的，电视那边（普通用户）读不到，
        # 另写一份 0644 的 voice.txt 给运行时，否则面板改了不生效。
        runtime_ok = False
        if _P.tts_engine is not None:
            runtime_ok = _P.tts_engine.set_runtime_voice(voice)
        _P.log("回答语音音色已改为：%s（运行时%s）"
            % (voice, "已同步" if runtime_ok else "没写进 voice.txt"))
        self._json({"ok": True, "status": _P.tts_status_payload()})
        return

    def _post_tts_test(self, path=None, query=None, data=None):
        text = str(data.get("text") or "").strip()
        if not text:
            text = "这就是电视上的播报声音，现在用的是%s。" % _P.tts_voice_current()
        data2, err = _P.ctl_speak(text[:120])
        if data2 is None:
            self._json({"ok": False, "error": err}, 502)
            return
        _P.log("回答语音试听：%s" % text[:40])
        self._json({"ok": True, "text": text[:120]})
        return

    def _post_ai_config(self, path=None, query=None, data=None):
        bridge = _P.ai_bridge
        if bridge is None:
            self._json({"ok": False, "error": "AI 模块未加载：%s" % _P.AI_IMPORT_ERROR}, 500)
            return
        base = str(data.get("base") or "").strip()
        if base and not base.lower().startswith(("http://", "https://")):
            self._json({"ok": False,
                        "error": "接口地址要以 http:// 或 https:// 开头"}, 400)
            return
        for k in ("search_base",):
            val = str(data.get(k) or "").strip()
            if val and not val.lower().startswith(("http://", "https://")):
                self._json({"ok": False,
                            "error": "SearXNG 地址要以 http:// 或 https:// 开头"}, 400)
                return
        keys = ("api_mode", "base", "key", "model", "prompt", "enabled",
                "search_mode", "search", "search_engine", "search_key",
                "search_base", "weather_city", "reasoning")
        # 只提交来的字段才动，缺的不清空（别的客户端可能只传一部分）
        patch = {k: data[k] for k in keys if k in data}
        try:
            bridge.save_config(patch)
        except OSError as exc:
            self._json({"ok": False, "error": "保存失败：%r" % (exc,)}, 500)
            return
        st = bridge.status(refresh=True)
        st["ok"] = True
        _P.log("AI 助手配置已更新：mode=%s base=%s model=%s"
            % (st.get("api_mode") or "custom", st.get("base") or "(空)",
               st.get("model") or "(空)"))
        self._json({"ok": True, "status": st})
        return

    def _post_ai_chat(self, path=None, query=None, data=None):
        bridge = _P.ai_bridge
        if bridge is None:
            self._json({"ok": False, "error": "AI 模块未加载：%s" % _P.AI_IMPORT_ERROR}, 500)
            return
        q = str(data.get("q") or "").strip()
        if not q:
            self._json({"ok": False, "error": "问题不能为空"}, 400)
            return
        if len(q) > 4000:
            self._json({"ok": False, "error": "问题太长（上限 4000 字）"}, 400)
            return
        # 多轮上下文统一由 ai_bridge 在服务端维护（32K 预算、超限摘要压缩），
        # 不再把前端传来的旧 history 重复拼进问题里。
        _P.log("AI 提问 %d 字" % len(q))
        quota_ok, quota_why = _P.ai_quota_take()
        if not quota_ok:
            _P.log("AI 拒绝 %s" % quota_why)
            self._json({"ok": False, "error": quota_why, "quota": True}, 429)
            return
        if data.get("route"):
            # 二次识别：桌面规则没看懂的句子，让模型决定是「给指令」还是
            # 「直接回答」。回包仍是 answer 字段，命令放 route 里。
            # context 是桌面当前前台品类（music/video/live），只用于给模型
            # 补充场景（例如音乐播放中只念歌名应按点歌处理）。
            ctx = str(data.get("context") or "").strip().lower()[:24]
            ok, payload, meta = bridge.route(q, timeout=120, context=ctx)
            _P.log("AI 路由 %s %s 用时 %ss 思考=%s"
                % ("成功" if ok else "失败", payload.get("kind"),
                   meta.get("seconds"), meta.get("reasoning") or "-"))
            self._json({"ok": ok,
                        "answer": payload.get("text") or "",
                        "route": payload, "meta": meta})
            return
        ok, text, meta = bridge.ask(q, timeout=120)
        sm = meta.get("search") or {}
        us = meta.get("usage") or {}
        cx = meta.get("context") or {}
        _P.log("AI 回答 %s 用时 %ss %s 思考=%s 情绪=%s 轮=%s 上下文=%s/%s%s 联网=%s 搜索=%s 引用=%s "
            "token=%s/%s 缓存=%s 搜索次数=%s"
            % ("成功" if ok else "失败", meta.get("seconds"),
               meta.get("stopped"), meta.get("reasoning") or "-",
               meta.get("mood") or "-", meta.get("turns") or 0,
               cx.get("tokens") or 0, cx.get("limit") or 0,
               (" 已压缩" if cx.get("compressed") else ""),
               sm.get("mode") or "-",
               ("是" if sm.get("searched") else "否") if sm.get("mode") == "server" else "-",
               len(sm.get("citations") or []) or "-",
               us.get("prompt") or 0, us.get("completion") or 0,
               us.get("cached") or 0, us.get("search") or 0))
        self._json({"ok": ok, "answer": text,
                    "error": None if ok else text, "meta": meta})

    def _post_ai_clear(self, path=None, query=None, data=None):
        bridge = _P.ai_bridge
        if bridge is None:
            self._json({"ok": False, "error": "AI 模块未加载：%s" % _P.AI_IMPORT_ERROR}, 500)
            return
        bridge.clear_history()
        _P.log("AI 对话上下文已清空")
        self._json({"ok": True})
        return

    def _post_voice(self, path=None, query=None, data=None):
        try:
            merged = _P.voice_patch(_P.read_voice_config(), data)
            saved = _P.write_voice_config(merged)
        except (OSError, ValueError) as exc:
            self._json({"ok": False, "error": str(exc)}, 400)
            return
        # FNTV-10：保存语音配置就让电视按新配置重启唤醒/识别两个子服务，
        # 顺带清掉熔断计数 —— 这是「起了崩、崩了起」停住之后唯一的
        # 正常恢复入口（用户改一次配置即可）。
        restarted = False
        if any(k in data for k in ("wake_word", "wake_reply", "wake_enabled",
                                   "engine", "vosk_model", "sense_model",
                                   "device", "aec")):
            ok, _err = _P.ctl_cmd({"t": "voice_service", "which": "all"})
            restarted = bool(ok)
        out = _P.voice_public_config(saved)
        out["ok"] = True
        out["service_restarted"] = restarted
        self._json(out)
        return

    def _post_voice_models_download(self, path=None, query=None, data=None):
        try:
            action = "vosk" if str(data.get("id") or "") == "vosk" else "download"
            _P._voice_start(action)
        except ValueError as exc:
            self._json({"ok": False, "error": str(exc)}, 409)
            return
        self._json({"ok": True, "job": _P._voice_job_pub()})

    def _post_voice_models_verify(self, path=None, query=None, data=None):
        try:
            _P._voice_start("verify")
        except ValueError as exc:
            self._json({"ok": False, "error": str(exc)}, 409)
            return
        self._json({"ok": True, "job": _P._voice_job_pub()})

    def _post_voice_models_cancel(self, path=None, query=None, data=None):
        _P._VOICE_JOB_STOP.set()
        self._json({"ok": True, "job": _P._voice_job_pub()})

    def _post_voice_models_delete(self, path=None, query=None, data=None):
        if _P._voice_job_pub()["running"]:
            self._json({"ok": False, "error": "先取消当前任务再删除"}, 409)
            return
        freed = _P.voice_model_delete()
        self._json({"ok": True, "freed_mb": freed})

    def _post_voice_models_use(self, path=None, query=None, data=None):
        engine = str(data.get("engine") or "").strip()
        if engine not in ("vosk", "sensevoice"):
            self._json({"ok": False, "error": "只能切到 vosk 或 sensevoice"}, 400)
            return
        try:
            _P.voice_model_use(engine)
        except (OSError, ValueError) as exc:
            self._json({"ok": False, "error": str(exc)}, 400)
            return
        out = _P.voice_public_config(_P.read_voice_config())
        out["ok"] = True
        self._json(out)
        return

    def _post_voice_models_keep_warm(self, path=None, query=None, data=None):
        keep = bool(data.get("keep_warm", True))
        try:
            _P.voice_set_keep_warm(keep)
        except OSError as exc:
            self._json({"ok": False, "error": str(exc)}, 400)
            return
        self._json({"ok": True, "keep_warm": keep})
