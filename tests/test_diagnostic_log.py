# coding: utf-8
"""fnos_tv_diag 隔离单测：字段、脱敏、尾部读取与命令收尾。"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app" / "server"))
import fnos_tv_diag as D  # noqa: E402


def _setup(tmp_path, monkeypatch):
    log = tmp_path / "runtime" / "logs" / "diag.log"
    monkeypatch.setenv("FNOS_TV_DIAG_LOG", str(log))
    return log


def test_diag_path_uses_env_and_default(tmp_path, monkeypatch):
    log = _setup(tmp_path, monkeypatch)
    assert D.diag_path() == str(log)
    monkeypatch.delenv("FNOS_TV_DIAG_LOG", raising=False)
    monkeypatch.setenv("TRIM_PKGVAR", str(tmp_path / "pkgvar"))
    assert D.diag_path().endswith("runtime/logs/diag.log")
    assert str(tmp_path / "pkgvar") in D.diag_path()


def test_event_fields_are_single_line_and_redacted(tmp_path, monkeypatch):
    log = _setup(tmp_path, monkeypatch)
    D.event("保存配置", "失败", component="api", target="127.0.0.1",
            command="POST /api/config password=secret123",
            rc=401, duration_ms=12.6,
            request="username=mohui password=hunter2 token=abc123",
            error="密码错误\n第二行", detail="Cookie: sid=zzz\nAuthorization: Bearer tok")
    text = log.read_text(encoding="utf-8")
    lines = text.splitlines()
    assert len(lines) == 1
    line = lines[0]
    for key in ("操作=保存配置", "结果=失败", "对象=127.0.0.1",
                "执行=POST /api/config", "退出码=401", "耗时=13ms",
                "请求=", "原因=", "说明="):
        assert key in line, key
    assert "hunter2" not in line
    assert "abc123" not in line
    assert "sid=zzz" not in line
    assert "Bearer tok" not in line
    assert "\\n" not in line


def test_redact_common_credential_forms():
    raw = ('password="p@ss" token: t0k https://user:pass@example.com/x '
           '--api-key kk cookie=aa=1; bb=2 --password pw')
    out = D.redact(raw)
    for secret in ("p@ss", "t0k", "user:pass", "kk", "aa=1", "pw"):
        assert secret not in out
    assert "https://user:***@example.com/x" in out


def test_summarize_payload_hides_secrets_and_long_text(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    summary = D.summarize_payload({
        "action": "save", "username": "mohui945", "password": "secret",
        "token": "tok", "prompt": "very long prompt should be ignored " * 5,
        "count": 3, "comment": "y" * 100,
    })
    assert "action=save" in summary
    assert "username=mohui945" in summary
    assert "count=3" in summary
    assert "secret" not in summary
    assert "tok" not in summary
    assert "very long" not in summary
    assert "y" * 100 not in summary


def test_summarize_reply_extracts_key_fields():
    summary = D.summarize_reply({
        "ok": False, "error": "连接失败：密码错误", "accepted": False,
        "secret": "hidden", "rows": list(range(100)),
    })
    assert "ok=0" in summary
    assert "accepted=0" in summary
    assert "连接失败：密码错误" in summary
    assert "hidden" not in summary


def test_command_failure_keeps_output_tail(tmp_path, monkeypatch):
    log = _setup(tmp_path, monkeypatch)
    D.command(["systemctl", "start", "fntv-side@album"], 1,
              duration_ms=5.2, output="line1\nError: port in use\n",
              error="".strip())
    line = log.read_text(encoding="utf-8").strip()
    assert "结果=失败" in line
    assert "退出码=1" in line
    assert "原因=命令返回非零退出码 1" in line
    assert "Error: port in use" in line


def test_command_timeout_and_explicit_error(tmp_path, monkeypatch):
    log = _setup(tmp_path, monkeypatch)
    D.command(["pactl", "list"], 124, timeout=True)
    D.command(["foo"], 127, error="命令不存在")
    lines = log.read_text(encoding="utf-8").splitlines()
    assert "原因=命令执行超时" in lines[0]
    assert "原因=命令不存在" in lines[1]


def test_finish_command_skips_successful_probes_but_logs_failures(tmp_path, monkeypatch):
    log = _setup(tmp_path, monkeypatch)
    D.finish_command(["pactl", "get-default-sink"], 0, time.monotonic(), "sink")
    assert not log.exists() or not log.read_text(encoding="utf-8").strip()
    D.finish_command(["pactl", "list"], 1, time.monotonic(), "Connection failure")
    line = log.read_text(encoding="utf-8")
    assert "操作=执行命令" in line
    assert "结果=失败" in line
    assert "Connection failure" in line
    D.finish_command(["echo", "ok"], 0, time.monotonic(), "ok")
    assert "echo ok" in log.read_text(encoding="utf-8")


def test_finish_helper_logs_success_and_failure(tmp_path, monkeypatch):
    log = _setup(tmp_path, monkeypatch)
    D.finish_helper(("install", "x"), 0, "done", time.monotonic())
    D.finish_helper(("chown", "x"), 2, "Permission denied", time.monotonic(),
                    error="拒绝访问")
    lines = log.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert "结果=成功" in lines[0] and "privd_call install" in lines[0]
    assert "结果=失败" in lines[1] and "Permission denied" in lines[1]
    assert "拒绝访问" in lines[1]


def test_api_records_method_path_and_status(tmp_path, monkeypatch):
    log = _setup(tmp_path, monkeypatch)
    D.api("保存配置", "POST", "/api/config", 500, False, duration_ms=20,
          request="username=mohui", detail="ok=0 error=boom", target="192.168.1.9")
    line = log.read_text(encoding="utf-8")
    assert "[api]" in line
    assert "执行=POST /api/config" in line
    assert "退出码=500" in line
    assert "原因=HTTP 500" in line
    assert "请求=username=mohui" in line
    assert "192.168.1.9" in line


def test_tail_returns_last_n_lines(tmp_path, monkeypatch):
    log = _setup(tmp_path, monkeypatch)
    for i in range(20):
        D.event("操作%d" % i, "成功")
    rows = D.tail(5)
    assert len(rows) == 5
    assert "操作19" in rows[-1]
    assert "操作15" in rows[0]
    assert len(D.text(3).splitlines()) == 3
    assert D.tail(2, path=str(tmp_path / "missing.log")) == []


def test_event_never_raises_when_log_unwritable(tmp_path, monkeypatch):
    # 路径指向目录，append 打开失败也必须静默
    bad = tmp_path / "dir"
    bad.mkdir()
    monkeypatch.setenv("FNOS_TV_DIAG_LOG", str(bad))
    D.event("测试", "成功")
    assert D.tail(10) == []


def test_panel_diag_script_keeps_newline_escapes():
    """回归：诊断页 JS 字符串中的换行必须保留为转义符，不能变成真实换行。"""
    import panel_static as ps
    page = ps.PAGE
    assert "lines.join('\\n')" in page
    assert "text+='\\n\\n── 当前环境诊断 ──\\n'" in page
    assert "full+='\\n\\n── 安装 / 面板原始日志 ──\\n'" in page


def test_skip_ok_command_ignores_high_frequency_probes():
    assert D.skip_ok_command(["env", "pactl", "get-default-source"])
    assert D.skip_ok_command(["pactl", "list", "short", "sinks"])
    assert not D.skip_ok_command(["pactl", "set-default-sink", "x"])
    assert D.skip_ok_command(["amixer", "-c", "0", "sget", "Master"])
    assert not D.skip_ok_command(["amixer", "-c", "0", "cset", "numid=1", "on"])
