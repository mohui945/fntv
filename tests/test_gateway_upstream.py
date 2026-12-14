"""装完之后统一网关里得真有这条上游，否则手机点开只有一句 Not Found。

真机 laomi 2026-12-08：装完 2.4.4，手机上从飞牛 App 点「飞牛TV桌面」，
页面是一句 9 字节的 "Not Found"，局域网 18620 却完全正常。nginx 访问日志里
是 `GET /app/fnos-desktop/ 404 9`（带 App 的 token），不是我们面板回的
（面板的 404 是 JSON）。trim_http_cgi 自己的日志写得很清楚：

    20:42:57 upstream remove [/app/fnos-desktop] …（应用中心停应用时摘掉）
    21:03:58 upstream register [/app/fnos-desktop] …（sac 推送回来，晚了 19 分钟）

也就是说这段时间网关里根本没有这条路由，谁点都是 404。这里锁住：装完自己
读网关日志核一遍，缺了就重启网关让它按数据库重新读，已注册的机器不动它。
"""
import importlib.util
import os
import panel_source

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PANEL = os.path.join(ROOT, "app", "server", "panel.py")

_spec = importlib.util.spec_from_file_location("panel_gw", PANEL)
panel = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(panel)


def _fake_env(monkeypatch, journal, restart_succeeds=True):
    """journal：按次数返回不同日志文本的列表（模拟重启后重新读）。"""
    calls = []
    state = {"journal": list(journal), "n": 0}

    def fake_run(cmd, **kw):
        calls.append(list(cmd))
        if cmd[:2] == ["journalctl", "-u"]:
            idx = min(state["n"], len(state["journal"]) - 1)
            if state["n"] < len(state["journal"]) - 1:
                state["n"] += 1
            return 0, state["journal"][idx]
        if cmd[:3] == ["systemctl", "restart", panel.GATEWAY_UNIT]:
            state["journal"] = [state["journal"][-1].replace("upstream remove", "upstream register")]
            if not restart_succeeds:
                state["journal"] = [state["journal"][-1].replace("upstream register", "upstream remove")]
            return 0, ""
        return 0, ""

    monkeypatch.setattr(panel, "run", fake_run)
    import tempfile
    stamp = os.path.join(tempfile.gettempdir(), "panel-gwfix-test.ts")
    try:
        os.unlink(stamp)
    except OSError:
        pass
    monkeypatch.setattr(panel, "APP_REKICK_STAMP", stamp)
    logs = []
    monkeypatch.setattr(panel, "log", lambda msg, *a: logs.append(msg))
    monkeypatch.setattr(panel, "time", type("T", (), {
        "sleep": staticmethod(lambda s: None),
        "time": staticmethod(lambda: 0.0)}))
    return calls, logs


REGISTER = ('2026-12-08 21:07:15 trim_http_cgi[340901]: time="2026-12-08 21:07:15" level=info '
            'msg="upstream register [/app/fnos-desktop] fnos-desktop.Application '
            '/usr/local/apps/@appcenter/fnos-desktop/app.sock"')
REMOVE = ('2026-12-08 20:42:57 trim_http_cgi[1789]: time="2026-12-08 20:42:57" level=info '
          'msg="upstream remove [/app/fnos-desktop] fnos-desktop.Application '
          '/usr/local/apps/@appcenter/fnos-desktop/app.sock"')


def test_registered_does_not_touch_gateway(monkeypatch):
    calls, logs = _fake_env(monkeypatch, [REGISTER + "\n" + REMOVE + "\n" + REGISTER])
    assert panel.ensure_gateway_upstream() is True
    assert not any(c[:3] == ["systemctl", "restart", panel.GATEWAY_UNIT] for c in calls)
    assert any("已注册 /app/fnos-desktop" in m for m in logs)


def test_last_line_wins_remove_after_register(monkeypatch):
    calls, logs = _fake_env(monkeypatch, [REGISTER + "\n" + REMOVE])
    assert panel._gateway_upstream_state() == "missing"


def test_missing_restarts_and_registers(monkeypatch):
    calls, logs = _fake_env(monkeypatch, [REMOVE])
    panel.ensure_gateway_upstream()
    assert any(c[:3] == ["systemctl", "restart", panel.GATEWAY_UNIT] for c in calls)
    assert any("重启网关让它重新注册" in m for m in logs)
    assert any("已重新注册" in m for m in logs)


def test_restart_does_not_help_says_so(monkeypatch):
    calls, logs = _fake_env(monkeypatch, [REMOVE], restart_succeeds=False)
    panel.ensure_gateway_upstream()
    assert any("仍未注册" in m and "18620" in m for m in logs)


def test_unknown_journal_skips(monkeypatch):
    calls, logs = _fake_env(monkeypatch, [""])
    monkeypatch.setattr(panel, "run", lambda cmd, **kw: (1, "") if cmd[0] == "journalctl" else (0, ""))
    logs.clear()
    assert panel.ensure_gateway_upstream() is True
    assert any("读不到" in m for m in logs)


def test_other_prefix_lines_ignored(monkeypatch):
    other = REGISTER.replace("/app/fnos-desktop", "/app/Harness")
    calls, logs = _fake_env(monkeypatch, [other])
    assert panel._gateway_upstream_state() == "unknown"


def test_late_remove_after_register_still_restarts(monkeypatch):
    """装完那一刻读到 registered，但十秒后又来一条 remove —— 沉降窗口要接住。

    真机 kankan 2026-12-09 20:04：20:04:32 upstream register（新版装好）、
    20:04:42 upstream remove（卸载那一侧的队列晚到），于是 20:05:36 核对时
    网关里其实已经没了，手机 App 点开就是 Not Found。
    """
    calls, logs = _fake_env(monkeypatch, [REGISTER, REMOVE])
    panel.ensure_gateway_upstream()
    assert any(c[:3] == ["systemctl", "restart", panel.GATEWAY_UNIT] for c in calls)
    assert any("已重新注册" in m for m in logs)


def test_panel_imports_socket_for_peercred():
    """panel 一旦漏 import socket，app.sock 就把不起来，网关那一跳必然 Not Found。

    真机日志：`应用网关 socket 启动失败：name 'socket' is not defined`，
    每 3 秒重试一次，手机 App 里一直是那句 Not Found，而 18620 完全正常。
    """
    assert panel.socket is not None


def test_restart_fail_schedules_app_rekick(monkeypatch):
    """重启网关不管用时，改为安排一次 stop/start 本应用。

    kankan 实测：重启 trim_http_cgi 不产生 register；只 start 一个 running 的
    应用是 no-op；只有 stop + start 会重新注册（20:33:18 的 register 就是它）。
    """
    calls, logs = _fake_env(monkeypatch, [REMOVE], restart_succeeds=False)
    panel.ensure_gateway_upstream()
    # 2.7.94：不再 systemd-run /bin/sh -c 拼串，只 start 随包固定单元。
    unit_call = [c for c in calls if "fntv-gwfix.service" in " ".join(c)]
    assert unit_call, calls
    assert unit_call[0][:2] == ["systemctl", "start"], unit_call
    assert not any("-c" in c for c in calls), "不该出现拼 shell 串：%r" % calls
    assert any("已安排" in m for m in logs)


def test_rekick_respects_cooldown(monkeypatch):
    """冷却期内不重复安排重拉，免得每次开机都把自己的桌面掐一次。"""
    calls, logs = _fake_env(monkeypatch, [REMOVE], restart_succeeds=False)
    panel.ensure_gateway_upstream()
    panel.ensure_gateway_upstream()
    assert len([c for c in calls if "fntv-gwfix.service" in " ".join(c)]) == 1
    assert any("先等 sac 自己补" in m for m in logs)
