#!/usr/bin/python3
# -*- coding: utf-8 -*-
"""桌面会话内的常驻服务：统一入口（2.7.83）。

这些服务原来由启动器 Popen 拉起、自己数进程、自己看门狗重启；会话脚本里
还另有一套 `while :; do ... done` 的重启循环。2.7.83 起改由 systemd 用户单元
托管（fntv-side@<name> / fntv-voice@<name> / fntv-remote），单元只执行本报
告，启动方式、工作目录、参数集中在这里，启动器只负责 `systemctl --user
start/stop`。

约定：
  * 本脚本用 os.execv 换成真正的服务进程，保证 systemd 看到的 MainPID 就是
    服务本身（信号、退出码、Restart 策略才有意义）。
  * 只认固定名字，不接受路径/命令串（名字非法直接退出码 2）。
"""

import os
import sys
# 端口/接口来自公共契约包（仓库 app/lib，装机 /usr/local/bin）
_REPO_LIB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib")
for _cand in ("/usr/local/bin", "/usr/lib/fntv/python", _REPO_LIB,
              os.path.dirname(os.path.abspath(__file__))):
    if os.path.isdir(os.path.join(_cand, "fntv_contracts")):
        if _cand not in sys.path:
            sys.path.insert(0, _cand)
        break
from fntv_contracts import api as C_API, paths as C_PATHS, ports as C_PORTS



APP_SERVER_DIRS = (
    "/usr/local/apps/@appcenter/fnos-desktop/server",
    "/usr/local/bin",
)

SIDES = {
    "live": "/usr/local/bin/fnos-tv-live",
    "album": "/usr/local/bin/fnos-tv-album",
    "files": "/usr/local/bin/fnos-tv-files",
    "guangya": "/usr/local/bin/fnos-tv-guangya",
}

WAKE_SCRIPT = "/usr/local/bin/fnos-tv-wake-word.py"
ASR_SCRIPT = "/usr/local/bin/fnos-tv-asr-server.py"
PYTHON = sys.executable or "/usr/bin/python3"


def _die(msg):
    sys.stderr.write("[fntv-svc] %s\n" % msg)
    raise SystemExit(2)


def _find(name):
    for d in APP_SERVER_DIRS:
        path = os.path.join(d, name)
        if os.path.isfile(path):
            return path
    return ""


def run_side(name):
    d = SIDES.get(name)
    if not d:
        _die("未知服务：%r" % (name,))
    entry = os.path.join(d, "server.py")
    if not os.path.isfile(entry):
        _die("入口缺失：%s" % entry)
    os.chdir(d)
    os.execv(PYTHON, [PYTHON, entry])


def run_voice(which):
    if which == "wake":
        if not os.path.isfile(WAKE_SCRIPT):
            _die("唤醒词模块未安装：%s" % WAKE_SCRIPT)
        os.execv(PYTHON, [PYTHON, WAKE_SCRIPT])
    if which == "asr":
        if not os.path.isfile(ASR_SCRIPT):
            _die("识别服务未安装：%s" % ASR_SCRIPT)
        sock = "/tmp/fnos-tv-asr-%d.sock" % os.getuid()
        # --parent 0：生命周期交给单元，不再跟着某个父进程退出
        os.execv(PYTHON, [PYTHON, ASR_SCRIPT,
                          "--socket", sock, "--parent", "0"])
    _die("未知语音服务：%r" % (which,))


def run_remote():
    script = _find("tv_remote_agent.py")
    if not script:
        _die("遥控代理未安装")
    os.execv(PYTHON, [PYTHON, script, "--port", str(C_PORTS.REMOTE)])


def main(argv):
    if len(argv) < 2:
        _die("用法：fnos-tv-svc side <live|album|files|guangya> | "
             "voice <wake|asr> | remote")
    group = argv[1]
    args = argv[2:]
    if group == "side":
        if len(args) != 1:
            _die("side 需要恰好一个服务名")
        run_side(args[0])
    if group == "voice":
        if len(args) != 1:
            _die("voice 需要恰好 wake 或 asr")
        run_voice(args[0])
    if group == "remote":
        if args:
            _die("remote 不接受参数")
        run_remote()
    _die("未知分组：%r" % (group,))


if __name__ == "__main__":
    main(sys.argv)
