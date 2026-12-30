# coding: utf-8
"""fnos_tv_diag: 面板、守护进程与命令执行共用的诊断事件日志。

目标：任何一次操作都留下可直接排障的一行记录 —— 做了什么、调用了什么命令/接口、
成功还是失败、失败原因是什么、耗时多少、输出了什么关键片段。日志统一落在
runtime/logs/diag.log，面板「诊断 → 诊断日志」直接展示最近记录并可一键复制。

安全约束：写入前对密码、口令、token、Cookie、API Key 做脱敏；只保留排障所需的
非敏感参数和失败输出尾部。任何写日志失败都静默忽略，绝不影响主流程。
"""
from __future__ import annotations

import datetime
import json
import os
import re
import shlex
import time

__all__ = ['diag_path', 'event', 'command', 'api', 'tail', 'text',
           'redact', 'summarize_payload', 'summarize_reply', 'safe_value',
           'skip_ok_command', 'finish_command', 'finish_helper']

_LOG_NAME = "diag.log"
_MAX_BYTES = 4 * 1024 * 1024
_MAX_LINE = 3600

_SECRET_WORDS = ("password", "passwd", "pwd", "pass", "token", "secret",
                 "cookie", "authorization", "api_key", "apikey", "key",
                 "credential", "session")

_RE_KV = re.compile(
    r"(?i)((?:--)?(?:password|passwd|pwd|token|secret|cookie|authorization|"
    r"api[_-]?key|access[_-]?key|key)\s*[=:]\s*)"
    r"(\"[^\"]*\"|'[^']*'|[^\s,;&|]+)")
_RE_JSON = re.compile(
    r'(?i)("(?:password|passwd|pwd|token|secret|cookie|authorization|'
    r'api[_-]?key|key)"\s*:\s*")([^"]*)(")')
_RE_URL_USER = re.compile(r"(https?://[^/\s:@]+):([^@\s/]+)@")
_RE_COOKIE = re.compile(r"(?i)(cookie\s*[:=]\s*)[^\r\n]+")
_RE_CLI_FLAG = re.compile(
    r"(?i)(--(?:password|passwd|pwd|token|secret|cookie|api-key|api_key)"
    r"\s+)([^\s]+)")


def diag_path():
    """诊断日志路径：可用 FNOS_TV_DIAG_LOG 覆盖，否则跟随 TRIM_PKGVAR。"""
    override = (os.environ.get("FNOS_TV_DIAG_LOG") or "").strip()
    if override:
        return override
    pkgvar = (os.environ.get("TRIM_PKGVAR") or
              "/var/apps/fnos-desktop/var").strip()
    return os.path.join(pkgvar, "runtime", "logs", _LOG_NAME)


def _one_line(value):
    text = str(value or "")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return re.sub(r"\n+", " ⏎ ", text).strip()


def redact(text):
    """把常见凭据形式替换成 ***，避免日志粘贴出去泄露密码/Token。"""
    out = str(text or "")
    out = _RE_JSON.sub(r"\1***\3", out)
    out = _RE_KV.sub(r"\1***", out)
    out = _RE_CLI_FLAG.sub(r"\1***", out)
    out = _RE_COOKIE.sub(r"\1***", out)
    out = _RE_URL_USER.sub(r"\1:***@", out)
    return out


def _clip(text, limit):
    s = _one_line(text)
    if len(s) > limit:
        return "…" + s[-limit:]
    return s


def safe_value(key, value):
    """判断/压缩单个字段，敏感键一律不落盘。"""
    k = str(key or "").lower()
    if any(word in k for word in _SECRET_WORDS):
        return None
    if value is None:
        return None
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, (list, tuple, dict, set)):
        try:
            raw = json.dumps(list(value) if isinstance(value, set) else value,
                             ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            raw = repr(value)
        return _clip(redact(raw), 220)
    text = _clip(redact(str(value)), 220)
    if "\n" in str(value):
        return text
    return text


def summarize_payload(payload, limit=280):
    """把请求参数压成脱敏的单行摘要；只用于日志请求上下文。"""
    if not isinstance(payload, dict):
        return ""
    parts = []
    for key in ("action", "op", "mode", "name", "id", "server", "username",
                "user", "m3u", "engine", "voice", "which", "pkg", "path"):
        if key in payload:
            val = safe_value(key, payload.get(key))
            if val not in (None, ""):
                parts.append("%s=%s" % (key, val))
    private = {"message", "text", "prompt", "content", "system", "messages",
               "model_messages", "history"}
    for key, val in payload.items():
        if key in ("action", "op", "mode", "name", "id", "server",
                   "username", "user", "m3u", "engine", "voice", "which",
                   "pkg", "path") or key.lower() in private:
            continue
        # 仅记录布尔/简单短值，隐藏口令、token、key 与长文本
        if isinstance(val, (bool, int, float)) or (
                isinstance(val, str) and len(val) <= 60):
            shown = safe_value(key, val)
            if shown is not None and shown != "":
                parts.append("%s=%s" % (key, shown))
    text = " ".join(parts)
    return _clip(text, limit)


def summarize_reply(obj, limit=320):
    """提取响应里最有助于定位的信息，忽略 token/密码/大数组。"""
    if not isinstance(obj, dict):
        return ""
    keys = ("ok", "error", "msg", "state", "status", "desktop_running",
            "session_ready", "rc", "code", "mode", "current", "rate", "fps",
            "channels", "updated", "enabled", "changed", "accepted",
            "logged_in", "has_token", "count", "missing", "reason")
    parts = []
    for key in keys:
        if key in obj:
            shown = safe_value(key, obj.get(key))
            if shown not in (None, ""):
                parts.append("%s=%s" % (key, shown))
    text = " ".join(parts)
    return _clip(redact(text), limit)


def _write(line):
    try:
        path = diag_path()
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        try:
            if os.path.getsize(path) >= _MAX_BYTES:
                os.replace(path, path + ".1")
        except OSError:
            pass
        data = (line.rstrip("\n") + "\n").encode("utf-8", "replace")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, data)
        finally:
            os.close(fd)
    except OSError:
        pass


def event(action, status="成功", component="panel", target="", command="",
          rc=None, duration_ms=None, error="", detail="", request="",
          extra=None):
    """写入一条结构化诊断事件。字段顺序固定，便于肉眼和 grep 定位。"""
    if status is None:
        status = "失败" if (error or (rc is not None and rc != 0)) else "成功"
    fields = []
    fields.append("操作=%s" % _clip(redact(action), 180))
    fields.append("结果=%s" % _clip(redact(status), 40))
    if target:
        fields.append("对象=%s" % _clip(redact(target), 220))
    if command:
        fields.append("执行=%s" % _clip(redact(command), 500))
    if rc is not None:
        fields.append("退出码=%s" % rc)
    if duration_ms is not None:
        try:
            fields.append("耗时=%.0fms" % float(duration_ms))
        except (TypeError, ValueError):
            fields.append("耗时=%s" % duration_ms)
    if request:
        fields.append("请求=%s" % _clip(redact(request), 300))
    if error:
        fields.append("原因=%s" % _clip(redact(error), 800))
    if detail:
        limit = 1100 if status == "失败" else 420
        fields.append("说明=%s" % _clip(redact(detail), limit))
    if isinstance(extra, dict):
        for key, val in extra.items():
            shown = safe_value(key, val)
            if shown not in (None, ""):
                fields.append("%s=%s" % (key, shown))
    now = datetime.datetime.now()
    stamp = now.strftime("%Y-%m-%d %H:%M:%S.") + ("%03d" % (now.microsecond // 1000))
    line = "[%s] [%s] %s" % (stamp, _clip(component, 32), " | ".join(fields))
    _write(line[:_MAX_LINE])


def _fmt_cmd(argv):
    if isinstance(argv, (list, tuple)):
        try:
            return shlex.join([str(x) for x in argv])
        except Exception:
            return " ".join(str(x) for x in argv)
    return str(argv or "")


def command(argv, rc, duration_ms=None, component="command", action="执行命令",
            target="", output="", error="", timeout=False):
    """记录一次外部命令执行（argv、退出码、耗时、失败输出尾部）。"""
    cmd = _fmt_cmd(argv)
    status = "成功" if rc == 0 and not timeout and not error else "失败"
    reason = error
    if not reason and timeout:
        reason = "命令执行超时"
    elif not reason and rc != 0:
        reason = "命令返回非零退出码 %s" % rc
    detail = output or ""
    if status == "成功" and detail:
        detail = _clip(detail, 280)
    event(action, status=status, component=component, target=target,
          command=cmd, rc=rc, duration_ms=duration_ms, error=reason,
          detail=detail)


def skip_ok_command(argv):
    """高频只读探测命令成功时不落诊断日志，失败仍记录。"""
    text = " ".join(str(x) for x in argv) if isinstance(argv, (list, tuple)) else str(argv)
    probes = (
        "pactl list", "pactl get-default-sink", "pactl get-sink-",
        "pactl get-default-source", "pactl get-source-",
        "pgrep ", "pidof ", "dpkg-query ", "dpkg -S ", "dpkg -L ",
        "dpkg-deb -f ", "dpkg --compare-versions ", "apt-get install -s ",
        "apt-cache rdepends ", "systemctl is-active ", "systemctl show ",
        "systemctl get-default", "loginctl show-user ", "loginctl list-sessions",
        "locale -a", "ip -4 route get", "hostname -I", "id -u ", "ps -eo ",
    )
    if "amixer" in text:
        return " cset " not in text and " sset " not in text
    padded = " " + text + " "
    return any((" " + probe) in padded for probe in probes)


def finish_command(argv, rc, started, output="", timeout=False):
    """面板 run() 收尾：成功探测静默，失败保留原因和输出尾部。"""
    elapsed = max(0.0, (time.monotonic() - started) * 1000)
    err = ""
    if rc == 127 and str(output or "").startswith("[命令不存在]"):
        err = "命令不存在"
    if rc != 0 or timeout or err:
        command(argv, rc, duration_ms=elapsed, action="执行命令",
                output=output, error=err, timeout=timeout)
    elif not skip_ok_command(argv):
        command(argv, rc, duration_ms=elapsed, action="执行命令", output=output)


def finish_helper(args, rc, out, started, error=""):
    """记录一次特权 helper 调用；失败保留输出尾部。"""
    elapsed = max(0.0, (time.monotonic() - started) * 1000)
    action = str(args[0] if args else "")
    detail = out or ""
    if rc != 0 or error:
        event("特权动作", status="失败", component="helper", target=action,
              command="privd_call %s" % action, rc=rc,
              duration_ms=elapsed, error=error or ("退出码 %s" % rc),
              detail=detail)
    else:
        event("特权动作", status="成功", component="helper", target=action,
              command="privd_call %s" % action, rc=rc,
              duration_ms=elapsed, detail=detail)


def api(action, method, path, status_code, ok, duration_ms=None, request="",
        error="", detail="", target=""):
    """记录一次面板接口调用。"""
    status = "成功" if ok else "失败"
    if not error and not ok:
        error = "HTTP %s" % status_code
    event(action, status=status, component="api", target=target,
          command="%s %s" % (method, path), rc=int(status_code) if status_code else None,
          duration_ms=duration_ms, error=error, detail=detail, request=request)


def tail(lines=200, path=None):
    """返回最近 N 行诊断日志（顺序保持从旧到新）。"""
    try:
        n = max(1, min(int(lines), 1000))
    except (TypeError, ValueError):
        n = 200
    target = path or diag_path()
    try:
        with open(target, "rb") as fh:
            # 文件可能较大，从尾部按块读，避免整份读入内存。
            fh.seek(0, os.SEEK_END)
            end = fh.tell()
            block = 65536
            data = b""
            pos = end
            while pos > 0 and data.count(b"\n") <= n:
                step = min(block, pos)
                pos -= step
                fh.seek(pos)
                data = fh.read(step) + data
            text_all = data.decode("utf-8", "replace")
            rows = text_all.splitlines()
            return rows[-n:]
    except OSError:
        return []


def text(lines=200):
    return "\n".join(tail(lines))