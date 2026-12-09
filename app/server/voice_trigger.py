#!/usr/bin/env python3
"""把一个「开始语音」请求发给常驻的电视启动器。

原生应用（直播/影视）抢到焦点时启动器是 hide() 的，收不到 F8；它们只调用
这个几行的小客户端，经本地 socket 让启动器显示语音浮层并执行指令。socket
放在 /tmp、0600，只允许同一桌面用户触发。
"""
import os
import socket
import sys


def main():
    path = "/tmp/fnos-tv-voice-%d" % os.getuid()
    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(2.0)
        sock.connect(path)
        sock.sendall(b"start")
        sock.close()
    except OSError as exc:
        print("fnos-tv-voice-trigger: %s" % exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
