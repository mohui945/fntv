# coding: utf-8
"""影视TV、音乐TV、遥控与音频输出路由。

由 panel.py 注入 _P（面板模块代理）；Handler 在 panel_routes.py 中继承本 mixin。
"""

__all__ = ['MediaRoutesMixin']

import json as _json
import os as _os
import secrets as _secrets
import tempfile as _tempfile
import time as _time

import fnos_files_api as _files_api

_REMOTE_CONTROL_FILE = _os.environ.get(
    "FNOS_TV_REMOTE_CONTROL_FILE", "/usr/local/share/fnos-tv/remote-control.json")


def _normalize_media_server(value):
    """只填 IP/主机时补全 http://<IP>:5666；去掉 /v 和尾斜杠。"""
    s = str(value or "").strip()
    if not s:
        return ""
    if "://" in s:
        scheme, rest = s.split("://", 1)
    else:
        scheme, rest = "http", s
    hostport, sep, path = rest.partition("/")
    if hostport and scheme.lower() == "http":
        has_port = ("]:" in hostport) if hostport.startswith("[") else (":" in hostport)
        if not has_port:
            if hostport.count(":") > 1 and not hostport.startswith("["):
                hostport = "[" + hostport + "]"
            hostport += ":5666"
    s = "%s://%s%s%s" % (scheme, hostport, sep, path)
    s = s.rstrip("/")
    if s.endswith("/v"):
        s = s[:-2].rstrip("/")
    return s


def _rc_default_schedule():
    return {"enabled": False, "days": [1, 2, 3, 4, 5, 6, 7],
            "start": "08:00", "end": "22:00"}


def _rc_hm(val):
    try:
        h, m = str(val or "").strip().split(":", 1)
        h, m = int(h), int(m)
        if 0 <= h < 24 and 0 <= m < 60:
            return h * 60 + m
    except (TypeError, ValueError):
        pass
    return None


def _rc_sched(raw):
    base = _rc_default_schedule()
    if not isinstance(raw, dict):
        return base
    base["enabled"] = bool(raw.get("enabled"))
    days = raw.get("days")
    if isinstance(days, (list, tuple)):
        good = sorted({int(d) for d in days
                       if str(d).strip().isdigit() and 1 <= int(d) <= 7})
        base["days"] = good or [1, 2, 3, 4, 5, 6, 7]
    for k in ("start", "end"):
        if _rc_hm(raw.get(k)) is not None:
            h, m = str(raw.get(k)).split(":", 1)
            base[k] = "%02d:%02d" % (int(h), int(m))
    return base


def _rc_read():
    cfg = {"next_id": 1, "groups": [], "devices": [], "removed_ips": []}
    try:
        with open(_REMOTE_CONTROL_FILE, encoding="utf-8") as fh:
            data = _json.load(fh)
    except (OSError, ValueError):
        return cfg
    if not isinstance(data, dict):
        return cfg
    cfg["groups"] = [g for g in (data.get("groups") or []) if isinstance(g, dict)]
    cfg["devices"] = [d for d in (data.get("devices") or []) if isinstance(d, dict)]
    cfg["removed_ips"] = [str(x) for x in (data.get("removed_ips") or [])]
    try:
        cfg["next_id"] = int(data.get("next_id") or 1)
    except (TypeError, ValueError):
        cfg["next_id"] = 1
    return cfg


def _rc_write(cfg):
    d = _os.path.dirname(_REMOTE_CONTROL_FILE) or "."
    try:
        _os.makedirs(d, mode=0o755, exist_ok=True)
        st = _os.stat(d)
        fd, tmp = _tempfile.mkstemp(prefix=".remote-control.", dir=d)
        try:
            with _os.fdopen(fd, "w", encoding="utf-8") as fh:
                _json.dump(cfg, fh, ensure_ascii=False, indent=1)
                _os.fchmod(fh.fileno(), 0o600)
                try:
                    _os.fchown(fh.fileno(), st.st_uid, st.st_gid)
                except OSError:
                    pass
            _os.replace(tmp, _REMOTE_CONTROL_FILE)
        except BaseException:
            try:
                _os.unlink(tmp)
            except OSError:
                pass
            raise
    except OSError as exc:
        return str(exc)
    return ""


class MediaRoutesMixin:
    """影视TV、音乐TV、遥控与音频输出路由。"""

    def _get_mediatv(self, path=None, query=None, data=None):
        self._json(_P.media_tv_state())
        return

    # ---------------- 文件管理器连接（NAS 文件服务登录） ----------------
    def _get_files(self, path=None, query=None, data=None):
        try:
            self._json(_files_api.public_state())
        except Exception as exc:                       # noqa: BLE001
            self._json({"ok": False, "error": str(exc)}, 500)
        return

    def _post_files_login(self, path=None, query=None, data=None):
        if not isinstance(data, dict):
            self._json({"ok": False, "error": "bad_json"}, 400)
            return
        server = str(data.get("server") or "").strip()
        username = str(data.get("username") or "").strip()
        password = str(data.get("password") or "")
        try:
            state = _files_api.login(server, username, password)
        except _files_api.FileSessionError as exc:
            self._json({"ok": False, "error": str(exc)}, 400)
            return
        except Exception as exc:                       # noqa: BLE001
            self._json({"ok": False, "error": "登录失败：%s" % exc}, 502)
            return
        self._json(dict(state, logged_in=True))
        return

    def _post_files_logout(self, path=None, query=None, data=None):
        try:
            state = _files_api.logout()
        except Exception as exc:                       # noqa: BLE001
            self._json({"ok": False, "error": "退出登录失败：%s" % exc}, 500)
            return
        self._json(dict(state, logged_out=True))
        return

    def _get_music_state(self, path=None, query=None, data=None):
        code, payload = _P.music_web_invoke("state")
        self._json(payload, code)
        return

    def _post_remote_pair(self, path=None, query=None, data=None):
        # 审计 F-05：遥控配对只在"窗口期"内发 token。窗口由面板按钮开，
        # 时长默认 120 秒，同时生成 4 位配对码写入窗口文件，手机输入配对码
        # 后 /pair 才算配对成功。
        secs = 120
        if isinstance(data, dict):
            try:
                secs = int(data.get("seconds") or 120)
            except (TypeError, ValueError):
                secs = 120
        try:
            secs, code = _P.remote_pair_open(secs)
        except (_P.safe_paths.UnsafePath, OSError) as exc:
            self._json({"ok": False, "error": "写配对窗口失败：%s" % exc}, 500)
            return
        self._json({"ok": True, "seconds": secs, "pair_left": secs,
                    "pair_code": code})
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
        self._json(_P.remote_agent_voice(raw, device_token=(self.headers.get("X-Tv-Token") or "").strip()))
        return

    def _post_remote_cmd(self, path=None, query=None, data=None):
        if not isinstance(data, dict):
            self._json({"ok": False, "error": "bad_json"}, 400)
            return
        self._json(_P.remote_agent_cmd(data, device_token=(self.headers.get("X-Tv-Token") or "").strip()))
        return

    def _get_remote_devices(self, path=None, query=None, data=None):
        cfg = _rc_read()
        now = _time.time()
        devices = []
        for d in sorted(cfg["devices"], key=lambda x: int(x.get("num") or 0)):
            sched = _rc_sched(d.get("schedule"))
            last = float(d.get("last_seen") or 0)
            devices.append({
                "id": str(d.get("id") or ""), "num": int(d.get("num") or 0),
                "alias": str(d.get("alias") or ""), "ip": str(d.get("ip") or ""),
                "at": float(d.get("at") or 0), "last_seen": last,
                "online": bool(last and now - last < 90),
                "show_status": bool(d.get("show_status", True)),
                "blocked_groups": [str(x) for x in (d.get("blocked_groups") or [])],
                "blocked_apps": [str(x) for x in (d.get("blocked_apps") or [])],
                "schedule": sched,
            })
        groups = []
        for g in cfg["groups"]:
            groups.append({"id": str(g.get("id") or ""),
                           "name": str(g.get("name") or ""),
                           "apps": [str(a) for a in (g.get("apps") or []) if str(a)]})
        self._json({"ok": True, "devices": devices, "groups": groups})
        return

    def _post_remote_devices(self, path=None, query=None, data=None):
        if not isinstance(data, dict):
            self._json({"ok": False, "error": "bad_json"}, 400)
            return
        cfg = _rc_read()
        action = str(data.get("action") or "")
        if action == "save_group":
            gid = str(data.get("id") or "").strip()
            name = str(data.get("name") or "").strip()[:40]
            if not name:
                self._json({"ok": False, "error": "分组名称不能为空"}, 400)
                return
            apps = [str(a).strip() for a in (data.get("apps") or []) if str(a).strip()]
            if not gid:
                gid = "g" + _secrets.token_hex(3)
                cfg["groups"].append({"id": gid, "name": name, "apps": apps})
            else:
                hit = next((g for g in cfg["groups"] if g.get("id") == gid), None)
                if hit is None:
                    cfg["groups"].append({"id": gid, "name": name, "apps": apps})
                else:
                    hit["name"] = name
                    hit["apps"] = apps
        elif action == "delete_group":
            gid = str(data.get("id") or "")
            cfg["groups"] = [g for g in cfg["groups"] if g.get("id") != gid]
            for d in cfg["devices"]:
                d["blocked_groups"] = [x for x in (d.get("blocked_groups") or []) if x != gid]
        elif action == "update_device":
            did = str(data.get("id") or "")
            dev = next((d for d in cfg["devices"] if d.get("id") == did), None)
            if dev is None:
                self._json({"ok": False, "error": "设备不存在"}, 404)
                return
            if "alias" in data:
                dev["alias"] = str(data.get("alias") or "").strip()[:60]
            if "show_status" in data:
                dev["show_status"] = bool(data.get("show_status"))
            if "blocked_groups" in data:
                valid = {g.get("id") for g in cfg["groups"]}
                dev["blocked_groups"] = [str(x) for x in (data.get("blocked_groups") or [])
                                         if str(x) in valid]
            if "blocked_apps" in data:
                apps = list(data.get("blocked_apps") or [])
                if not isinstance(apps, (list, tuple)):
                    apps = []
                dev["blocked_apps"] = [str(a).strip() for a in apps if str(a).strip()]
            if "schedule" in data:
                dev["schedule"] = _rc_sched(data.get("schedule"))
        elif action == "delete_device":
            did = str(data.get("id") or "")
            dev = next((d for d in cfg["devices"] if d.get("id") == did), None)
            if dev is not None:
                ip = str(dev.get("ip") or "")
                cfg["devices"] = [d for d in cfg["devices"] if d.get("id") != did]
                if ip and ip not in cfg["removed_ips"]:
                    cfg["removed_ips"].append(ip)
        else:
            self._json({"ok": False, "error": "unknown_action"}, 400)
            return
        err = _rc_write(cfg)
        if err:
            self._json({"ok": False, "error": "保存失败：" + err}, 500)
            return
        self._json({"ok": True})
        return

    def _post_mediatv_save(self, path=None, query=None, data=None):
        if not isinstance(data, dict):
            self._json({"ok": False, "error": "bad_json"}, 400)
            return
        patch = {}
        has_server = "server" in data
        has_username = "username" in data
        server = _normalize_media_server(data.get("server")) if has_server else ""
        username = str(data.get("username") or "").strip() if has_username else ""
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
        if has_server:
            patch["server"] = server
        if has_username:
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
            if ((has_server and server != (cur.get("server") or "")) or
                    (has_username and username != (cur.get("username") or ""))):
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
