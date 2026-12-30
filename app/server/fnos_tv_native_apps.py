# coding: utf-8
"""原生应用目录合并：第二页只保留原生应用，已安装原生应用自动补入。

纯函数模块：不读取面板全局、不碰磁盘，扫描函数与图标解析由调用方注入。
"""
from __future__ import annotations

__all__ = ['merge_native_catalog']


def merge_native_catalog(existing_apps, discover=None, *, discovered=None,
                         auto_origin="auto", resolve_icon=None, log=None):
    """合并已有原生条目与自动发现的已安装原生应用，返回新列表。

    - 只保留 type=native 且有 name/cmd 的条目；
    - 老清单里的网页条目若匹配到已安装的同名原生客户端（如相册、光鸭云盘），
      就地升级为原生条目并保留首页钉位/图标/来源，不能静默丢掉；
    - added_by=auto 的条目在扫描结果里消失后自动回收（应用已卸载）；
    - 自动发现只接收 type=native 的候选，按名字/命令去重后追加；
    - 原有条目顺序、图标、钉位、语音声明保持不变。
    """
    if discovered is None:
        discovered = []
        if callable(discover):
            try:
                discovered = discover()
            except Exception as exc:                # noqa: BLE001
                if callable(log):
                    log("扫描已安装原生应用失败：%r" % (exc,))
    existing = [a for a in (existing_apps or []) if isinstance(a, dict)]
    disc = {}
    for item in discovered or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("type") or "").strip().lower() != "native":
            continue
        name = str(item.get("name") or "").strip()
        cmd = str(item.get("cmd") or "").strip()
        if name and cmd and name not in disc:
            disc[name] = item
    out, names, cmds = [], set(), set()
    for app in existing:
        typ = str(app.get("type") or "").strip().lower()
        name = str(app.get("name") or "").strip()
        cmd = str(app.get("cmd") or "").strip()
        if typ == "native":
            if not name or not cmd:
                continue
            if app.get("added_by") == auto_origin and name not in disc:
                continue
            out.append(dict(app))
            names.add(name)
            cmds.add(cmd)
            continue
        # 旧网页条目：同名已安装原生客户端存在时就地迁移，保留 pos/icon 等
        # 用户可见字段与条目顺序，首页槽位不会因为升级被换成别的应用。
        item = disc.get(name)
        if not item:
            continue
        cmd = str(item.get("cmd") or "").strip()
        if not cmd or name in names or cmd in cmds:
            continue
        entry = {k: v for k, v in app.items() if k not in ("url", "type")}
        entry["name"] = name
        entry["type"] = "native"
        entry["cmd"] = cmd
        if not entry.get("icon") and item.get("icon"):
            entry["icon"] = item["icon"]
        if not entry.get("voice") and item.get("voice"):
            entry["voice"] = item["voice"]
        if not entry.get("added_by"):
            entry["added_by"] = item.get("added_by") or auto_origin
        if callable(resolve_icon) and not entry.get("icon"):
            entry = resolve_icon(entry)
        out.append(entry)
        names.add(name)
        cmds.add(cmd)
    for name, item in disc.items():
        cmd = str(item.get("cmd") or "").strip()
        if name in names or cmd in cmds:
            continue
        entry = {"name": name, "type": "native", "cmd": cmd,
                 "added_by": auto_origin}
        if item.get("icon"):
            entry["icon"] = item["icon"]
        if callable(resolve_icon):
            entry = resolve_icon(entry)
        out.append(entry)
        names.add(name)
        cmds.add(cmd)
    return out
