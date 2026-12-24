#!/usr/bin/env python3
"""把 app/server/tv_inject.js 同步进启动器的内嵌回退副本。

## 为什么要有这个工具

`fnos-tv-launcher.py` 里有一份 `TV_INJECT_JS = r\"\"\"...\"\"\"` 的内嵌副本，
它只在**老安装包缺 tv_inject.js 文件**时生效（正常运行永远是磁盘文件优先）。
两份内容必须逐字一致，否则会出现最难查的一类 bug：仓库里改好了、真机上还在
跑旧逻辑，而且只在特定安装状态下复现。

这件事本来就靠人工「改完磁盘版再手抄一遍内嵌版」，实际上抄漏过多次（曾经
`127.0.0.1` 的端口判定就只在其中一份修过，另一份继续把任意本地端口当直播页）。

所以：**磁盘版是唯一事实来源，内嵌版是生成物**。改完 tv_inject.js 跑一次这个
脚本，别手抄。`tests/tv/l0/check_static.sh` 会逐字比对两份，不一致直接判失败。

## 用法

    python3 tools/sync_tv_inject.py          # 同步（幂等）
    python3 tools/sync_tv_inject.py --check  # 只检查，不一致时退出码 1
"""
import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = ROOT / "app" / "server" / "fnos-tv-launcher.py"
INJECT = ROOT / "app" / "server" / "tv_inject.js"

HEAD = 'TV_INJECT_JS = r"""'
TAIL = '"""'

# 用 r""" 包住 JS：JS 里不能出现三连双引号，否则字面量会提前结束。
# 真出现了就说明有人往注入脚本里塞了含 """ 的字符串，必须换写法而不是硬塞。
FORBIDDEN = '"""'


def _split(src):
    """返回 (内嵌副本起始下标, 结束下标, 当前内容)。"""
    start = src.index(HEAD) + len(HEAD)
    end = src.index(TAIL, start)
    return start, end, src[start:end]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true",
                    help="只比对，不写入；不一致时退出码 1")
    args = ap.parse_args()

    disk = INJECT.read_text(encoding="utf-8")
    if FORBIDDEN in disk:
        print("tv_inject.js 里出现了 %r：内嵌副本用 r\"\"\" 包裹，会提前截断。"
              "请改写那段字符串（例如拼接）后再同步。" % FORBIDDEN,
              file=sys.stderr)
        return 2

    src = LAUNCHER.read_text(encoding="utf-8")
    start, end, embedded = _split(src)

    if embedded == disk:
        print("内嵌副本已与 app/server/tv_inject.js 一致（%d 字节）" % len(disk))
        return 0
    if args.check:
        print("内嵌副本与磁盘版不一致：内嵌 %d 字节 / 磁盘 %d 字节。"
              "跑 `python3 tools/sync_tv_inject.py` 同步。"
              % (len(embedded), len(disk)), file=sys.stderr)
        return 1

    # 整块替换，不尝试逐行 patch：内嵌副本是生成物，没有手工维护的价值
    LAUNCHER.write_text(src[:start] + disk + src[end:], encoding="utf-8")
    print("已同步内嵌副本：%d → %d 字节" % (len(embedded), len(disk)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
