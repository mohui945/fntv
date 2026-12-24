"""端到端夹具：一个 Xvfb + openbox + 启动器的完整会话。

为什么不是纯单元测试：真机上出现的崩溃（1.5.31 递归、1.5.40 NameError、
QShortcut 抢 Esc）都发生在 Qt 事件分发链路里，只调 keyPressEvent() 复现不了。
"""
import socket
import sys
import urllib.request
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from harness import TV  # noqa: E402

APPS = [
    {"name": "测试页", "url": "PAGE/index.html", "icon": ""},
    {"name": "第二页", "url": "PAGE/index.html#2", "icon": ""},
    {"name": "第三页", "url": "PAGE/index.html#3", "icon": ""},
    {"name": "第四页", "url": "PAGE/index.html#4", "icon": ""},
    {"name": "第五页", "url": "PAGE/index.html#5", "icon": ""},
    {"name": "第六页", "url": "PAGE/index.html#6", "icon": ""},
]


@pytest.fixture(scope="session", autouse=True)
def cdp_port_must_be_free():
    """9333 必须空着，否则整轮 e2e 的失败全是假象。

    两个硬编码撞在一起：启动器把 Chromium 的 CDP 固定在
    `--remote-debugging-port=9333`（QTWEBENGINE_CHROMIUM_FLAGS，2.5.4 起
    默认**不开**了，跑 e2e 必须先 `export FNOS_TV_DEBUG_CDP=1` 再起启动器），
    `tests/tv/cdp_rpc.py` 也把 `one_rpc()` 的地址写死成这个端口。

    本地只要有别的东西先占着它——最常见的是排查真机时留下的一条
    `ssh -N -L 9333:127.0.0.1:9333 <target>`——启动器的 CDP 就绑不上，
    `one_rpc()` 会连到那个占位者。远端 sshd 关了 TCP 转发时表现是
    `ConnectionResetError: [Errno 104]`，于是：

        5 failed, 49 passed, 3 errors      ← 隧道在的时候
        57 passed                          ← 杀掉隧道之后

    而且红的是首页渲染、Esc 返回、长按 seek 这些**毫无关联**的用例，单跑又
    全绿——极容易被当成代码回归，白查一轮。所以在这里直接拦住，把
    「端口被谁占了」写在报错里。
    """
    who = None
    s = socket.socket()
    try:
        s.settimeout(0.3)
        if s.connect_ex(("127.0.0.1", 9333)) == 0:
            who = "unknown"
    finally:
        s.close()

    if who is None:
        yield
        return

    # 连上了：区分「上一轮没退干净的启动器」和「外部占位者」
    try:
        with urllib.request.urlopen("http://127.0.0.1:9333/json/version",
                                    timeout=1) as r:
            import json
            browser = json.load(r).get("Browser", "")
        hint = ("残留的 fnos-tv-launcher 还在跑，先收掉：\n"
                "    pkill -f '^python3 .*fnos-tv-launcher'"
                if "fnos-tv-launcher" in browser else
                "不是本项目的启动器（可能是排查真机留下的 ssh 隧道）：\n"
                "    ss -lntp | grep 9333")
    except Exception:
        hint = ("连得上，但拿不到 /json/version —— 占着它的不是 Chromium。\n"
                "  常见两种：ssh -L 9333 隧道（转发被远端拒绝，表现为 reset），\n"
                "  或某个正好用了 9333 的本地服务。查：\n"
                "    ss -lntp | grep 9333")

    pytest.exit("127.0.0.1:9333 被占用，e2e 会全部错乱。\n" + hint,
                returncode=2)


@pytest.fixture(scope="session")
def tv():
    t = TV()
    t.start(apps=APPS)
    t.wait_state(lambda s: s.get("page") == "home", what="主页就绪")
    yield t
    t.stop()


