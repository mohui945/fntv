"""桌面配置文件的单一事实来源（SSOT）。

以前的毛病（架构第 3 项）：同一份「状态」有多个副本、多个写者，每个进程
read-modify-write 自己的那份，谁也不权威：

  * tv_apps.json   @appconf 原件 + /usr/local/share 镜像，三条读改写路径
  * live_source.json 同上，两份 0644/0600
  * screen.json / display.json / voice.json 面板写、启动器读、语音进程也写

现在规矩是三条，写在这里是为了让代码只能这么写：

  1. 每份状态只有一个 **canonical** 路径，只有声明里的 writer 能写；
  2. 其余位置只能是 **mirror**（由 canonical 派生、只读、可随时重建），
     任何进程读配置都必须按 canonical → mirror 的顺序回退，不能只读 mirror；
  3. 同一路径的读改写必须持 `state_lock(name)`（RLock，进程内串行）。

镜像存在的唯一理由是权限：@appconf 目录在部分机器上带 ACL，桌面用户
读不到；这不是「第二份真相」，镜像写坏了下次 sync 就修回来。
"""

from __future__ import annotations

import json
import os
import threading

APP_DIR = "/var/apps/fnos-desktop"
PKGETC = APP_DIR + "/etc"
SHARED_DIR = "/usr/local/share/fnos-tv"


class ConfigFile:
    """一份配置：一个权威路径 + 若干只读镜像。"""

    __slots__ = ("name", "canonical", "mirrors", "writer", "mode")

    def __init__(self, name, canonical, mirrors=(), writer="panel", mode=0o600):
        self.name = name
        self.canonical = canonical
        self.mirrors = tuple(mirrors)
        self.writer = writer
        self.mode = mode

    def readable(self):
        """按权威性从高到低列出可读位置（canonical 在前）。"""
        return (self.canonical,) + self.mirrors

    def read(self):
        """读第一个存在且可解析的副本；全坏了返回 None（调用方用默认值）。"""
        for path in self.readable():
            try:
                with open(path, encoding="utf-8") as fh:
                    data = json.load(fh)
            except (OSError, ValueError):
                continue
            if isinstance(data, dict):
                return data
        return None

    def __repr__(self):  # pragma: no cover - 调试用
        return "<ConfigFile %s %s>" % (self.name, self.canonical)


TV_APPS = ConfigFile(
    "tv_apps", PKGETC + "/tv_apps.json",
    mirrors=(SHARED_DIR + "/tv_apps.json",), writer="panel", mode=0o600)
LIVE_SOURCE = ConfigFile(
    "live_source", PKGETC + "/live_source.json",
    mirrors=(SHARED_DIR + "/live_source.json",), writer="panel", mode=0o600)
SCREEN = ConfigFile(
    "screen", SHARED_DIR + "/screen.json", writer="panel", mode=0o644)
DISPLAY = ConfigFile(
    "display", SHARED_DIR + "/display.json", writer="panel", mode=0o644)
# voice.json 的权威副本在 /var/lib/fnos-tv/shared：面板用户写、桌面用户
# 通过 Users 组读（0640）；旧 /usr/local/share 位置仅作只读回退镜像。
VOICE = ConfigFile(
    "voice", "/var/lib/fnos-tv/shared/voice.json",
    mirrors=(SHARED_DIR + "/voice.json",), writer="panel", mode=0o640)
# 手动指定的音频输出。面板（root）写，启动器（桌面用户）读，所以必须
# 落在 /usr/local/share 这层 0644 的共享目录，不能放 @appconf（有 ACL）。
# 空 sink = 自动；last_manual 记住「上一次手动选过谁」，恢复自动时用它
# 把「保持上次默认输出」那条规则排除掉，否则手动选过的设备会被一直黏住。
AUDIO = ConfigFile(
    "audio", SHARED_DIR + "/audio.json", writer="panel", mode=0o644)

CONFIGS = {c.name: c for c in (TV_APPS, LIVE_SOURCE, SCREEN, DISPLAY, VOICE, AUDIO)}

_LOCKS = {}
_LOCKS_GUARD = threading.Lock()


def state_lock(name):
    """同一份配置的读改写锁；跨进程写同一路径是禁止的（writer 唯一）。"""
    with _LOCKS_GUARD:
        lock = _LOCKS.get(name)
        if lock is None:
            lock = _LOCKS[name] = threading.RLock()
        return lock


def atomic_write_json(path, data, mode=0o600):
    """原子写 JSON（0600/0644），失败抛 OSError —— 调用方必须当错误处理。"""
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    tmp = path + ".part"
    body = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(body)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def publish_mirrors(name, data):
    """只刷新镜像（canonical 已由别处写好时用）；返回写成功的镜像路径。"""
    conf = CONFIGS[name]
    written = []
    with state_lock(name):
        for mirror in conf.mirrors:
            try:
                atomic_write_json(mirror, data, 0o644)
                written.append(mirror)
            except OSError:
                continue
    return written


def publish(name, data):
    """写 canonical 并刷新镜像；持锁。返回写成功的路径列表。

    镜像写失败不抛（权限/ACL 环境差异），但会出现在返回值里缺失的项，
    由调用方记日志——权威副本已经落盘，镜像下次 sync 会重建。
    """
    conf = CONFIGS[name]
    written = []
    with state_lock(name):
        atomic_write_json(conf.canonical, data, conf.mode)
        written.append(conf.canonical)
        for mirror in conf.mirrors:
            try:
                atomic_write_json(mirror, data, 0o644)
                written.append(mirror)
            except OSError:
                continue
    return written
