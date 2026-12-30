# coding: utf-8
"""本地主动探活与本地告警（P0 灰度/回滚/监控/告警基础）。

旧 root 架构的本地探活模块（2.7.144 包用户模式安装流程不再启用对应的 fnos-tv-monitor.timer）：

- 旧入口：fnos-tv-monitor.timer 每 30 秒以 root 调 `panel.py ops-monitor --once`；
- 检查面板 HTTP、systemd、会话/launcher 进程、控制口、硬依赖、安装失败；
- 状态路径按历史 root 目录 /var/lib/fnos-desktop/monitor/ 设计；
- 同一故障按阈值防抖、只发一次告警/一次恢复；维护窗口内抑制预期重启告警。

保留该模块仅供历史测试与迁移参考；新代码不要再依赖 systemd/lightdm 字段。
"""
import datetime
import hashlib
import http.client
import json
import os
import pwd
import socket
import stat
import subprocess
import sys
import time
import urllib.request

MONITOR_DIR = os.environ.get("FNOS_TV_MONITOR_DIR") or "/var/lib/fnos-desktop/monitor"
STATUS_NAME = "status.json"
ALERTS_NAME = "alerts.jsonl"
STATE_NAME = "monitor_state.json"
MAINT_NAME = "maintenance.json"
MAINT_PLAIN = "maintenance"
ALERT_ROTATE_BYTES = 2 * 1024 * 1024
HISTORY_NAME = "status.jsonl"
HISTORY_ROTATE_BYTES = 20 * 1024 * 1024
PUBLIC_NAME = "ops_public.json"
PUBLIC_PATH = os.environ.get("FNOS_TV_OPS_PUBLIC") or "/usr/local/share/fnos-tv/ops_public.json"
STEPS_PATH = os.environ.get("FNOS_TV_STEPS_FILE") or "/usr/local/share/fnos-tv/install_steps.json"
METRICS_NAME = "metrics.prom"
RECENT_ALERTS_LIMIT = 20
HISTORY_TAIL_LIMIT = 30

COUNTER_NAMES = (
    "alerts_total", "recoveries_total", "launcher_restarts_total",
    "voice_failures_total", "install_failed_total", "session_lost_total",
    "auto_rollbacks_total",
)

RULES = {
    "panel_http": {
        "severity": "P0", "threshold": 2, "maintenance_visible": False,
        "title": "面板 HTTP 不可达",
        "advice": "查看 fnos-desktop-panel.service 与 install.log，必要时重启面板服务",
    },
    "panel_status": {
        "severity": "P1", "threshold": 2, "maintenance_visible": False,
        "title": "面板状态采集失败",
        "advice": "查看 install.log / panel.log 与 fnos-desktop-panel.service 日志",
    },
    "systemd": {
        "severity": "P1", "threshold": 2, "maintenance_visible": False,
        "title": "systemd 管理接口无响应",
        "advice": "在 NAS 本机确认 systemctl 可用，必要时重启 systemd 或 NAS",
    },
    "launcher": {
        "severity": "P0", "threshold": 2, "maintenance_visible": False,
        "title": "fnos-tv-launcher 未运行",
        "advice": "查看 ~/.xsession-errors / journal 与 fntv-session 会话，必要时重开桌面或回滚",
    },
    "ctl_socket": {
        "severity": "P1", "threshold": 2, "maintenance_visible": False,
        "title": "启动器控制口无响应",
        "advice": "确认 /tmp/fnos-tv-ctl-<桌面用户 uid> 存在且 launcher 已进入首页",
    },
    "deps_hard": {
        "severity": "P1", "threshold": 1, "maintenance_visible": True,
        "title": "缺少硬依赖",
        "advice": "运行 python3 panel.py deps 查看缺失包并补齐",
    },
    "install_failed": {
        "severity": "P1", "threshold": 1, "maintenance_visible": True,
        "title": "安装任务失败",
        "advice": "查看 install.log / install.stdout，修复后重新触发安装",
    },
    "session_lost": {
        "severity": "P0", "threshold": 2, "maintenance_visible": False,
        "title": "桌面会话丢失",
        "advice": "确认开机自启开启且 /run/fnos-desktop/desktop-stopped 不存在；查看 journal/lightdm 日志，必要时重启桌面",
    },
}

__all__ = ["ops_monitor_once", "cmd_ops_monitor", "MONITOR_DIR",
           "maintenance_active", "set_maintenance", "clear_maintenance",
           "start_monitor_timer", "probe_http", "probe_ctl",
           "launcher_processes", "read_public_snapshot",
           "read_install_steps", "record_step", "PUBLIC_PATH", "STEPS_PATH"]


def _iso(ts=None):
    return datetime.datetime.fromtimestamp(ts or time.time()).astimezone().isoformat(
        timespec="seconds")


def _dir(state_dir=None):
    return state_dir or MONITOR_DIR


def _ensure_dir(path):
    if os.path.islink(path):
        raise RuntimeError("监控目录不能是符号链接：%s" % path)
    os.makedirs(path, mode=0o700, exist_ok=True)
    st = os.lstat(path)
    if not stat.S_ISDIR(st.st_mode):
        raise RuntimeError("监控路径不是目录：%s" % path)
    if os.geteuid() == 0:
        try:
            os.chown(path, 0, 0)
            os.chmod(path, 0o700)
        except OSError:
            pass


def _atomic_write(path, text, mode=0o600):
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd, tmp = tempfile_mkstemp(os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            try:
                os.fchmod(fh.fileno(), mode)
            except OSError:
                pass
            if os.geteuid() == 0:
                try:
                    os.fchown(fh.fileno(), 0, 0)
                except OSError:
                    pass
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def tempfile_mkstemp(directory):
    import tempfile
    return tempfile.mkstemp(prefix=".monitor-", dir=directory)


def _read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, (dict, list)) else default
    except (OSError, ValueError):
        return default


def maintenance_active(state_dir=None):
    """返回 (active, info)：支持 JSON 截止时间与手工 marker 文件。"""
    d = _dir(state_dir)
    p = os.path.join(d, MAINT_NAME)
    doc = _read_json(p, None)
    now = time.time()
    if isinstance(doc, dict):
        until = float(doc.get("until") or 0)
        if until > now:
            return True, {"reason": doc.get("reason") or "maintenance",
                          "until": until, "remaining_sec": int(until - now)}
        return False, {}
    if os.path.exists(os.path.join(d, MAINT_PLAIN)):
        return True, {"reason": "maintenance", "until": 0, "remaining_sec": -1}
    return False, {}


def set_maintenance(seconds, reason="manual", state_dir=None):
    d = _dir(state_dir)
    _ensure_dir(d)
    doc = {"until": time.time() + float(seconds),
           "reason": reason or "manual"}
    _atomic_write(os.path.join(d, MAINT_NAME),
                  json.dumps(doc, ensure_ascii=False), 0o600)
    return doc


def clear_maintenance(state_dir=None):
    d = _dir(state_dir)
    removed = []
    for name in (MAINT_NAME, MAINT_PLAIN):
        p = os.path.join(d, name)
        try:
            os.unlink(p)
            removed.append(name)
        except OSError:
            pass
    return removed


def probe_http(port, timeout=3.0):
    """本机 HTTP 探活：能拿到 <500 的 HTTP 响应即认为面板进程可服务。"""
    t0 = time.time()
    conn = http.client.HTTPConnection("127.0.0.1", int(port), timeout=timeout)
    try:
        conn.request("GET", "/", headers={"Host": "127.0.0.1:%d" % int(port)})
        resp = conn.getresponse()
        status = int(resp.status)
        # 只读少量 body，避免登录页很大时拖慢；主要是为了让服务端写完响应。
        try:
            resp.read(2048)
        except Exception:                        # noqa: BLE001
            pass
        ms = int((time.time() - t0) * 1000)
        ok = 200 <= status < 500
        return {"ok": ok, "status": status, "latency_ms": ms,
                "error": "" if ok else "http_status_%d" % status}
    except Exception as exc:                     # noqa: BLE001
        ms = int((time.time() - t0) * 1000)
        return {"ok": False, "status": 0, "latency_ms": ms,
                "error": repr(exc)[:160]}
    finally:
        try:
            conn.close()
        except Exception:                        # noqa: BLE001
            pass


def launcher_processes(proc_root="/proc"):
    """扫描 /proc 里正在运行的 fnos-tv-launcher 数量。"""
    pids = []
    try:
        names = os.listdir(proc_root)
    except OSError:
        return pids
    me = os.getpid()
    for name in names:
        if not name.isdigit() or int(name) == me:
            continue
        try:
            with open(os.path.join(proc_root, name, "cmdline"), "rb") as fh:
                raw = fh.read(4096)
        except OSError:
            continue
        if not raw:
            continue
        args = raw.split(b"\0")
        if any(b"fnos-tv-launcher" in a for a in args):
            pids.append(int(name))
    return pids


def probe_ctl(uid, timeout=2.0):
    """通过控制口取启动器 state；返回 (result, reply)。"""
    path = "/tmp/fnos-tv-ctl-%d" % int(uid)
    t0 = time.time()
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(timeout)
        sock.connect(path)
        sock.sendall(b'{"t":"state"}\n')
        sock.shutdown(socket.SHUT_WR)
        chunks = []
        total = 0
        while total < 65536:
            try:
                data = sock.recv(4096)
            except socket.timeout:
                break
            if not data:
                break
            chunks.append(data)
            total += len(data)
        raw = b"".join(chunks).decode("utf-8", "replace").strip()
        reply = json.loads(raw) if raw else {}
        if not isinstance(reply, dict):
            reply = {}
        ok = bool(reply.get("ok"))
        return {"ok": ok, "latency_ms": int((time.time() - t0) * 1000),
                "error": "" if ok else str(reply.get("error") or "bad_reply")[:120],
                "page": reply.get("page"), "native": reply.get("native"),
                "busy_voice": reply.get("busy_voice"),
                "wake": reply.get("wake"), "asr": reply.get("asr")}, reply
    except Exception as exc:                     # noqa: BLE001
        return {"ok": False, "latency_ms": int((time.time() - t0) * 1000),
                "error": repr(exc)[:160]}, {}
    finally:
        try:
            sock.close()
        except Exception:                        # noqa: BLE001
            pass


def _public_path(state_dir):
    return PUBLIC_PATH if state_dir == MONITOR_DIR else os.path.join(state_dir, PUBLIC_NAME)


def _metrics_path(state_dir):
    return os.path.join(os.path.dirname(_public_path(state_dir)), METRICS_NAME) \
        if state_dir != MONITOR_DIR else os.path.join(os.path.dirname(PUBLIC_PATH), METRICS_NAME)


def read_public_snapshot(path=None):
    """面板（非 root）读取监控公开摘要；不存在/坏文件返回空 dict。"""
    p = path or PUBLIC_PATH
    doc = _read_json(p, {})
    return doc if isinstance(doc, dict) else {}


def read_install_steps(path=None, limit=40):
    """读取结构化的安装/升级步骤（世界可读，面板能展示）。"""
    p = path or STEPS_PATH
    doc = _read_json(p, [])
    if not isinstance(doc, list):
        return []
    return [x for x in doc if isinstance(x, dict)][-int(limit):]


def record_step(stage, step, ok=True, detail="", path=None):
    """写入一条结构化安装/升级步骤，供面板和外部排查读取。"""
    p = path or STEPS_PATH
    try:
        steps = read_install_steps(p, limit=80)
        steps.append({"ts": int(time.time()), "time": _iso(),
                      "stage": str(stage or ""), "step": str(step or ""),
                      "ok": bool(ok), "detail": str(detail or "")[:500]})
        steps = steps[-80:]
        os.makedirs(os.path.dirname(p), mode=0o755, exist_ok=True)
        _atomic_write(p, json.dumps(steps, ensure_ascii=False, indent=2), 0o644)
        return True
    except OSError:
        return False


def _tail_lines(path, limit):
    out = []
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            lines = fh.readlines()
        for line in lines[-int(limit):]:
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if isinstance(item, dict):
                out.append(item)
    except OSError:
        pass
    return out


def _disk_free_pct(path="/"):
    try:
        st = os.statvfs(path)
        total = st.f_blocks * st.f_frsize
        free = st.f_bavail * st.f_frsize
        if total <= 0:
            return None
        return round(free * 100.0 / total, 1)
    except OSError:
        return None


def _append_history(state_dir, entry):
    path = os.path.join(state_dir, HISTORY_NAME)
    try:
        if os.path.exists(path) and os.path.getsize(path) > HISTORY_ROTATE_BYTES:
            old = path + ".1"
            if os.path.exists(old):
                os.unlink(old)
            os.replace(path, old)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        if os.geteuid() == 0:
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
    except OSError:
        pass


def _voice_unhealthy(cp):
    for key in ("wake", "asr"):
        val = cp.get(key)
        if isinstance(val, dict):
            if val.get("running") is False:
                return True
            state = str(val.get("state") or "").lower()
            if state in ("failed", "inactive", "error"):
                return True
    return False


def _post_webhook(url, payload, timeout=5.0):
    """有限时长的 JSON POST；失败不抛出，返回 (ok, error)。"""
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, method="POST",
        headers={"Content-Type": "application/json; charset=utf-8",
                 "User-Agent": "fnos-tv-monitor/1"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            code = getattr(resp, "status", 0) or resp.getcode() or 0
            try:
                resp.read(2048)
            except Exception:                    # noqa: BLE001
                pass
        return (200 <= int(code) < 300), ("" if 200 <= int(code) < 300 else "http_%s" % code)
    except Exception as exc:                     # noqa: BLE001
        msg = repr(exc)
        if url:
            msg = msg.replace(url, "<webhook>")
        return False, msg[:160]


def _update_counters(state, checks, events, cs, ctl_ok, now):
    c = state.get("counters")
    if not isinstance(c, dict):
        c = {}
    for name in COUNTER_NAMES:
        c[name] = int(c.get(name) or 0)
    for ev in events:
        if ev.get("kind") == "alert":
            c["alerts_total"] += 1
            if ev.get("rule") == "install_failed":
                c["install_failed_total"] += 1
            if ev.get("rule") == "session_lost":
                c["session_lost_total"] += 1
        elif ev.get("kind") == "recovery":
            c["recoveries_total"] += 1
    pids = [int(x) for x in (checks.get("launcher", {}).get("pids") or [])]
    if cs.get("ok") and cs.get("lightdm_active") and not checks.get("launcher", {}).get("skipped"):
        last = state.get("launcher_pids")
        if isinstance(last, list) and last and pids and not (set(last) & set(pids)):
            c["launcher_restarts_total"] += 1
        state["launcher_pids"] = pids
    voice_bad = _voice_unhealthy(checks.get("ctl_socket", {}) or {})
    if ctl_ok and voice_bad and not state.get("voice_unhealthy"):
        c["voice_failures_total"] += 1
    if ctl_ok:
        state["voice_unhealthy"] = voice_bad
    state["counters"] = c
    return c


def _prom_escape(val):
    return str(val).replace("\\", "\\\\").replace("\n", " ").replace('"', '\\"')


def _write_metrics(state_dir, state, state_doc, counters, cs):
    lines = [
        "# HELP fntv_monitor_up 1 if the local monitor wrote this snapshot",
        "# TYPE fntv_monitor_up gauge",
        "fntv_monitor_up 1",
        "# HELP fntv_version_info Installed version label",
        "# TYPE fntv_version_info gauge",
        'fntv_version_info{version="%s"} 1' % _prom_escape(state_doc.get("version") or ""),
    ]
    for name, val in sorted(counters.items()):
        lines.append("# TYPE fntv_%s counter" % name)
        lines.append("fntv_%s %d" % (name, int(val or 0)))
    for rule, c in sorted((state.get("checks") or {}).items()):
        if isinstance(c, dict):
            lines.append('fntv_alert_active{rule="%s"} %d' % (
                _prom_escape(rule), 1 if c.get("active") else 0))
            lines.append('fntv_rule_fail_count{rule="%s"} %d' % (
                _prom_escape(rule), int(c.get("fails") or 0)))
    for key in ("systemd_ok", "lightdm_active", "tv_launcher_ready",
                "audio_ready", "deps_ok"):
        if key in ("systemd_ok", "lightdm_active", "tv_launcher_ready", "audio_ready", "deps_ok"):
            val = bool(cs.get(key)) if cs.get("ok") else False
            lines.append("fntv_status_%s %d" % (key, 1 if val else 0))
    disk = _disk_free_pct()
    if disk is not None:
        lines.append("# TYPE fntv_disk_free_pct gauge")
        lines.append("fntv_disk_free_pct %s" % disk)
    content = "\n".join(lines) + "\n"
    try:
        _atomic_write(_metrics_path(state_dir), content, 0o644)
    except OSError as exc:
        print("[ops-monitor] 写指标失败：%r" % (exc,), file=sys.stderr)


def _desktop_uid(conf):
    user = str((conf or {}).get("user") or "").strip()
    if not user:
        return 0, ""
    try:
        pw = pwd.getpwnam(user)
        return int(pw.pw_uid), user
    except KeyError:
        return 0, user


def _collect_summary(collect_fn, conf):
    out = {"ok": False, "error": "", "raw": {}}
    try:
        st = collect_fn() or {}
    except Exception as exc:                     # noqa: BLE001
        out["error"] = repr(exc)[:200]
        return out
    out["ok"] = True
    out["raw"] = st
    install = st.get("install") if isinstance(st.get("install"), dict) else {}
    deps = st.get("deps") if isinstance(st.get("deps"), dict) else {}
    out.update({
        "version": st.get("version"),
        "systemd_ok": st.get("systemd_ok"),
        "lightdm_active": bool(st.get("lightdm_active")),
        "lightdm_enabled": bool(st.get("lightdm_enabled")),
        "lightdm_state": st.get("lightdm_state"),
        "sessions_count": len(st.get("sessions") or []),
        "running_de": st.get("running_de"),
        "de_ready": st.get("de_ready"),
        "tv_launcher_ready": st.get("tv_launcher_ready"),
        "audio_ready": bool(st.get("audio_ready")),
        "audio_sinks_count": len(st.get("audio_sinks") or []),
        "stop_issue": st.get("stop_issue") or "",
        "deps_ok": bool(deps.get("ok")),
        "deps_missing": list(deps.get("missing") or []),
        "install_state": install.get("state") or "idle",
        "install_step": install.get("step") or "",
        "install_error": install.get("error") or "",
    })
    return out


def _deps_probe():
    try:
        fn = getattr(_P, "deps_report", None)
        if fn is None:
            return {"ok": False, "missing": ["deps_report 不可用"], "error": "unavailable"}
        rep = fn(deep=False) or {}
        missing = [it.get("name") or it.get("id") or "?"
                   for it in (rep.get("missing_hard") or [])]
        return {"ok": bool(rep.get("ok")), "missing": missing, "error": ""}
    except Exception as exc:                     # noqa: BLE001
        return {"ok": False, "missing": ["依赖自检异常"], "error": repr(exc)[:160]}


def _append_alert(state_dir, event):
    path = os.path.join(state_dir, ALERTS_NAME)
    try:
        if os.path.exists(path) and os.path.getsize(path) > ALERT_ROTATE_BYTES:
            old = path + ".1"
            if os.path.exists(old):
                os.unlink(old)
            os.replace(path, old)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(event, ensure_ascii=False) + "\n")
        if os.geteuid() == 0:
            try:
                os.chown(path, 0, 0)
                os.chmod(path, 0o600)
            except OSError:
                pass
        try:
            import syslog
            level = syslog.LOG_ERR if event.get("kind") == "alert" else syslog.LOG_INFO
            syslog.syslog(level, "[fnos-tv-monitor] %s %s: %s" % (
                event.get("severity", ""), event.get("title", ""),
                event.get("message", "")))
        except Exception:                        # noqa: BLE001
            pass
    except OSError:
        pass


def _eval_rules(checks, state_dir, state, maintenance, now,
                collect_fn, http_port, conf):
    """根据检查结果更新防抖状态；返回本次新产生的事件列表。"""
    events = []
    ctl = state.setdefault("checks", {})
    m_active = bool(maintenance.get("active"))
    for rule_id, rule in RULES.items():
        chk = checks.get(rule_id) or {}
        c = ctl.setdefault(rule_id, {"fails": 0, "active": False,
                                     "last_alert_ts": 0})
        skipped = bool(chk.get("skipped")) or (m_active and not rule.get("maintenance_visible"))
        ok = True if skipped else bool(chk.get("ok"))
        if ok:
            c["fails"] = 0
            if c.get("active"):
                c["active"] = False
                if not m_active:
                    ev = {
                        "ts": now, "time": _iso(now), "kind": "recovery",
                        "rule": rule_id, "severity": rule["severity"],
                        "title": rule["title"],
                        "message": "%s 已恢复" % rule["title"],
                        "version": checks.get("panel_status", {}).get("version") or "",
                        "values": chk,
                    }
                    events.append(ev)
        else:
            c["fails"] = int(c.get("fails") or 0) + 1
            threshold = int(rule.get("threshold") or 1)
            if c["fails"] >= threshold and not c.get("active"):
                c["active"] = True
                if not m_active or rule.get("maintenance_visible"):
                    ev = {
                        "ts": now, "time": _iso(now), "kind": "alert",
                        "rule": rule_id, "severity": rule["severity"],
                        "title": rule["title"],
                        "message": chk.get("detail") or rule["title"],
                        "version": checks.get("panel_status", {}).get("version") or "",
                        "values": chk,
                        "advice": rule.get("advice") or "",
                    }
                    events.append(ev)
                    c["last_alert_ts"] = now
    return events


def ops_monitor_once(state_dir=None, collect_fn=None, http_probe_fn=None,
                     launcher_fn=None, ctl_fn=None, deps_fn=None,
                     conf_fn=None, now=None):
    """执行一次探活；返回状态文档（同时写 status.json / alerts.jsonl）。"""
    state_dir = _dir(state_dir)
    _ensure_dir(state_dir)
    now = float(now or time.time())
    maintenance = {"active": False, "info": {}}
    active, info = maintenance_active(state_dir)
    maintenance = {"active": active, "info": info}
    conf = {}
    try:
        conf = (conf_fn or _P.read_conf)() or {}
    except Exception:                            # noqa: BLE001
        conf = {}
    collect_fn = collect_fn or _P.collect_status
    http_probe_fn = http_probe_fn or probe_http
    launcher_fn = launcher_fn or launcher_processes
    ctl_fn = ctl_fn or probe_ctl
    deps_fn = deps_fn or _deps_probe
    port = getattr(getattr(_P, "C_PORTS", None), "PANEL", 0)
    checks = {}

    http = http_probe_fn(port)
    checks["panel_http"] = {
        "ok": bool(http.get("ok")), "skipped": False,
        "detail": "HTTP %s，%sms%s" % (
            http.get("status"), http.get("latency_ms"),
            ("，" + http.get("error")) if http.get("error") else ""),
        "status": http.get("status"), "latency_ms": http.get("latency_ms"),
        "error": http.get("error") or "",
    }

    cs = _collect_summary(collect_fn, conf)
    raw = cs.get("raw") or {}
    checks["panel_status"] = {
        "ok": cs.get("ok"), "skipped": False,
        "detail": cs.get("error") or "版本 %s，桌面 %s" % (
            cs.get("version"), cs.get("lightdm_state")),
        "version": cs.get("version"), "lightdm_active": cs.get("lightdm_active"),
        "sessions_count": cs.get("sessions_count"),
        "deps_missing": cs.get("deps_missing") or [],
        "install_state": cs.get("install_state"),
    }
    systemd_ok = cs.get("systemd_ok") if cs.get("ok") else False
    checks["systemd"] = {
        "ok": bool(systemd_ok), "skipped": False,
        "detail": "systemd_ok=%s" % bool(systemd_ok),
    }

    lightdm_active = bool(cs.get("lightdm_active")) if cs.get("ok") else False
    if not cs.get("ok") or not lightdm_active:
        checks["launcher"] = {"ok": True, "skipped": True,
                              "detail": "桌面未运行或状态不可用，跳过 launcher 检查"}
        checks["ctl_socket"] = {"ok": True, "skipped": True,
                                "detail": "桌面未运行或状态不可用，跳过控制口检查"}
    else:
        pids = launcher_fn() or []
        checks["launcher"] = {
            "ok": bool(pids), "skipped": False,
            "detail": "launcher pid=%s" % (",".join(str(x) for x in pids) or "无"),
            "pids": list(pids),
        }
        uid, uname = _desktop_uid(conf)
        if not uid:
            checks["ctl_socket"] = {
                "ok": False, "skipped": False,
                "detail": "桌面用户无效或不存在：%r" % (uname or conf.get("user")),
            }
        else:
            cp = ctl_fn(uid)
            if isinstance(cp, tuple) and len(cp) == 2:
                cp = cp[0]
            checks["ctl_socket"] = {
                "ok": bool(cp.get("ok")), "skipped": False,
                "detail": ("控制口 %s，%sms%s" % (
                    cp.get("page") or "-", cp.get("latency_ms"),
                    ("，" + cp["error"]) if cp.get("error") else "")),
                "page": cp.get("page"), "native": cp.get("native"),
                "busy_voice": cp.get("busy_voice"),
                "wake": cp.get("wake"), "asr": cp.get("asr"),
                "latency_ms": cp.get("latency_ms"),
                "error": cp.get("error") or "",
            }

    dp = deps_fn()
    checks["deps_hard"] = {
        "ok": bool(dp.get("ok")), "skipped": False,
        "detail": ("硬依赖齐全" if dp.get("ok")
                   else "缺少：" + "、".join(dp.get("missing") or [])),
        "missing": list(dp.get("missing") or []),
        "error": dp.get("error") or "",
    }

    install_ok = cs.get("install_state") != "failed"
    checks["install_failed"] = {
        "ok": install_ok, "skipped": False,
        "detail": ("安装状态 %s" % cs.get("install_state")) if install_ok
                  else ("安装失败：%s %s" % (cs.get("install_step"),
                                             cs.get("install_error"))).strip(),
        "state": cs.get("install_state"),
        "step": cs.get("install_step"), "error": cs.get("install_error") or "",
    }

    # 桌面会话丢失：只在配置了开机自启、非用户主动停止（无停止标记）、
    # systemd/状态采集都正常时判定；中断或维护窗口交给维护逻辑/其他规则处理。
    marker_path = os.environ.get("FNOS_TV_STOP_MARKER") or "/run/fnos-desktop/desktop-stopped"
    autostart_on = str(conf.get("autostart", "1")) != "0"
    stopped_by_user = os.path.exists(marker_path)
    if not cs.get("ok") or not systemd_ok:
        checks["session_lost"] = {"ok": True, "skipped": True,
                                  "detail": "状态采集或 systemd 不可用，跳过会话检查"}
    else:
        session_ok = (not autostart_on) or stopped_by_user or (
            lightdm_active and int(cs.get("sessions_count") or 0) > 0)
        detail = ("开机自启关闭" if not autostart_on else
                  ("用户主动停止桌面" if stopped_by_user else
                   ("桌面会话正常（%d 个）" % int(cs.get("sessions_count") or 0)
                    if session_ok else
                    "lightdm=%s，会话数=%d" % (lightdm_active, int(cs.get("sessions_count") or 0)))))
        checks["session_lost"] = {"ok": bool(session_ok), "skipped": False,
                                  "detail": detail}

    state = _read_json(os.path.join(state_dir, STATE_NAME), {}) or {}
    events = _eval_rules(checks, state_dir, state, maintenance, now,
                         collect_fn, port, conf)
    for ev in events:
        _append_alert(state_dir, ev)

    ctl_ok = bool(checks.get("ctl_socket", {}).get("ok"))
    counters = _update_counters(state, checks, events, cs, ctl_ok, now)

    # 可选 Webhook：只发本次新产生的事件；失败绝不影响监控主流程。
    webhook_url = str(conf.get("ops_webhook_url") or "").strip()
    if webhook_url and events:
        payload = {"source": "fnos-tv-monitor", "version": cs.get("version") or "",
                   "time": _iso(now), "events": events}
        ok, err = _post_webhook(webhook_url, payload)
        if not ok:
            ok, err = _post_webhook(webhook_url, payload)
        state["webhook"] = {"last_ts": now, "last_ok": ok,
                            "last_error": "" if ok else err,
                            "events_sent": len(events) if ok else 0}
    elif webhook_url and not events:
        prev = state.get("webhook") if isinstance(state.get("webhook"), dict) else {}
        prev["configured"] = True
        state["webhook"] = prev

    # P2 自动回滚（默认关闭，且必须二次确认）：探活判定 P0 且本地有可用快照
    # 时，只自动恢复最近一份升级前配置快照，并记录需要人工在应用中心重装旧包。
    # 绝不绕过 fnOS 应用中心安装/降级 fpk。
    auto_enabled = str(conf.get("ops_auto_rollback") or "0") == "1"
    auto_confirmed = str(conf.get("ops_auto_rollback_confirm") or "0") == "1"
    p0_active = [rid for rid, c in (state.get("checks") or {}).items()
                 if isinstance(c, dict) and c.get("active")
                 and str((RULES.get(rid) or {}).get("severity")) == "P0"]
    auto_doc = state.get("auto_rollback") if isinstance(state.get("auto_rollback"), dict) else {}
    auto_note = {"enabled": auto_enabled, "confirmed": auto_confirmed,
                 "last": auto_doc}
    if auto_enabled and auto_confirmed and p0_active:
        version = cs.get("version") or ""
        if auto_doc.get("version") != version:
            rb_root = os.environ.get("FNOS_TV_ROLLBACK_ROOT") or "/var/lib/fnos-desktop/rollback"
            restore = os.path.join(rb_root, "rollback_restore.py")
            snaps = []
            try:
                for name in sorted(os.listdir(rb_root)):
                    if os.path.isfile(os.path.join(rb_root, name, "snapshot.json")):
                        snaps.append(name)
            except OSError:
                snaps = []
            res = {"ts": now, "time": _iso(now), "version": version,
                   "trigger": p0_active[0], "ok": False,
                   "snapshot": "", "detail": ""}
            if snaps and os.path.isfile(restore):
                res["snapshot"] = snaps[-1]
                try:
                    rc = subprocess.run(
                        [sys.executable, restore, "--root", rb_root,
                         "--snapshot", snaps[-1], "--apply",
                         "--restore-config", "--no-daemon-reload"],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        timeout=60).returncode
                    res["ok"] = (rc == 0)
                    res["detail"] = ("已自动恢复配置快照；请通过应用中心重装旧版 fpk"
                                     if rc == 0 else "恢复器返回 %d，请人工执行回滚手册" % rc)
                except Exception as exc:         # noqa: BLE001
                    res["detail"] = ("自动恢复异常：%r" % (exc,))[:160]
            else:
                res["detail"] = "未找到可用快照或恢复器，请人工执行回滚手册"
            res["package_rollback"] = "manual_app_center"
            if res["ok"]:
                counters["auto_rollbacks_total"] = int(counters.get("auto_rollbacks_total") or 0) + 1
            state["auto_rollback"] = res
            auto_doc = res
            auto_note["last"] = res
            rb_event = {"ts": now, "time": _iso(now), "kind": "rollback",
                        "rule": "auto_rollback", "severity": "P0",
                        "title": "自动回滚（配置快照）",
                        "message": res["detail"], "version": version,
                        "values": {"snapshot": res["snapshot"], "ok": res["ok"],
                                   "package_rollback": "manual_app_center"}}
            events.append(rb_event)
            _append_alert(state_dir, rb_event)

    state_doc = {
        "ts": now, "time": _iso(now),
        "version": cs.get("version") or "",
        "maintenance": maintenance,
        "checks": checks,
        "failed": [k for k, v in checks.items()
                   if not v.get("ok") and not v.get("skipped")],
        "alerts_active": [k for k, v in (state.get("checks") or {}).items()
                          if isinstance(v, dict) and v.get("active")],
        "events": events,
        "counters": counters,
        "webhook": {"configured": bool(webhook_url),
                    "last": state.get("webhook") or {}},
        "auto_rollback": auto_note,
    }
    state["last_ts"] = now
    state["last_status"] = {
        "version": state_doc["version"], "failed": state_doc["failed"],
        "alerts_active": state_doc["alerts_active"],
    }
    # 状态历史：每轮一行摘要，便于趋势与外部 JSONL 汇聚。
    history_entry = {
        "ts": int(now), "time": _iso(now), "version": state_doc["version"],
        "systemd_ok": bool(cs.get("systemd_ok")),
        "lightdm_active": bool(cs.get("lightdm_active")),
        "lightdm_state": cs.get("lightdm_state") or "",
        "sessions_count": int(cs.get("sessions_count") or 0),
        "launcher_ready": bool(cs.get("tv_launcher_ready")),
        "de_ready": bool(cs.get("de_ready")),
        "audio_ready": bool(cs.get("audio_ready")),
        "deps_hard_missing": list(cs.get("deps_missing") or []),
        "install_state": cs.get("install_state") or "",
        "install_error": cs.get("install_error") or "",
        "ctl_page": checks.get("ctl_socket", {}).get("page"),
        "ctl_native": checks.get("ctl_socket", {}).get("native"),
        "busy_voice": checks.get("ctl_socket", {}).get("busy_voice"),
        "disk_free_pct": _disk_free_pct(),
        "maint": bool(maintenance.get("active")),
        "failed": state_doc["failed"],
        "alerts_active": state_doc["alerts_active"],
    }
    _append_history(state_dir, history_entry)
    recent_alerts = _tail_lines(os.path.join(state_dir, ALERTS_NAME), RECENT_ALERTS_LIMIT)
    history_tail = _tail_lines(os.path.join(state_dir, HISTORY_NAME), HISTORY_TAIL_LIMIT)
    _atomic_write(os.path.join(state_dir, STATE_NAME),
                  json.dumps(state, ensure_ascii=False, indent=2), 0o600)
    _atomic_write(os.path.join(state_dir, STATUS_NAME),
                  json.dumps(state_doc, ensure_ascii=False, indent=2), 0o600)
    public_doc = {
        "ts": now, "time": _iso(now), "version": state_doc["version"],
        "failed": state_doc["failed"],
        "alerts_active": state_doc["alerts_active"],
        "checks": checks,
        "counters": counters,
        "events": events,
        "recent_alerts": recent_alerts,
        "history": history_tail,
        "maintenance": maintenance,
        "webhook": state_doc["webhook"],
        "auto_rollback": auto_note,
        "install_steps": read_install_steps(limit=20),
    }
    try:
        os.makedirs(os.path.dirname(_public_path(state_dir)), mode=0o755, exist_ok=True)
        _atomic_write(_public_path(state_dir),
                      json.dumps(public_doc, ensure_ascii=False, indent=2), 0o644)
    except OSError as exc:
        print("[ops-monitor] 写公开摘要失败：%r" % (exc,), file=sys.stderr)
    _write_metrics(state_dir, state, state_doc, counters, cs)
    return state_doc


def cmd_ops_monitor(args):
    state_dir = getattr(args, "state_dir", "") or None
    if getattr(args, "clear_maintenance", False):
        removed = clear_maintenance(state_dir)
        print(json.dumps({"ok": True, "removed": removed}, ensure_ascii=False))
        return 0
    sec = float(getattr(args, "maintenance", 0) or 0)
    if sec > 0:
        doc = set_maintenance(sec, getattr(args, "reason", "") or "manual",
                              state_dir=state_dir)
        print(json.dumps({"ok": True, "maintenance": doc}, ensure_ascii=False))
        return 0
    doc = ops_monitor_once(state_dir=state_dir)
    if getattr(args, "json", False):
        print(json.dumps(doc, ensure_ascii=False, indent=2))
    elif doc["failed"] or doc["events"]:
        print("[ops-monitor] version=%s failed=%s active=%s events=%d" % (
            doc["version"], ",".join(doc["failed"]) or "-",
            ",".join(doc["alerts_active"]) or "-", len(doc["events"])))
    return 0 if not doc["failed"] else 0

def start_monitor_timer():
    """安装/升级收尾：启动探活定时器，并清除维护窗口。"""
    unit = "/etc/systemd/system/fnos-tv-monitor.timer"
    if not os.path.exists(unit):
        return False
    try:
        rc = subprocess.run(
            ["systemctl", "enable", "--now", "fnos-tv-monitor.timer"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=30).returncode
    except Exception:                            # noqa: BLE001
        return False
    if rc == 0:
        try:
            clear_maintenance()
        except Exception:                        # noqa: BLE001
            pass
    return rc == 0
