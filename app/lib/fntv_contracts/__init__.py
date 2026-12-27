# coding: utf-8
"""老米TV桌面 公共契约包：只放数据与常量，不放业务逻辑。

同一份定义被 7 个进程引用：面板、启动器、直播/相册/光鸭/文件四个本地后端、
手机遥控、语音登记 CLI。包用户模式部署到运行时 /usr/local/bin/fntv_contracts/（与各入口脚本同目录），
不再写入宿主 /usr/lib/fntv/python/。
"""

from . import api, apps, deps, nav, paths, ports, state, typography   # noqa: F401

__all__ = ["api", "apps", "deps", "nav", "paths", "ports", "state", "typography"]
