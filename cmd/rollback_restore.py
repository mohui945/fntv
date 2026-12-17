#!/usr/bin/env python3
# coding: utf-8
"""从 /var/lib/fnos-desktop/rollback/<版本>/ 恢复配置与单元（自包含，root 运行）。

由 ops_snapshot.py 复制到快照根目录；应用升级到旧版/应用目录被替换后仍可使用。
只恢复已验证校验值的白名单文件，不执行任意路径写入。

用法：
  rollback_restore.py --list
  rollback_restore.py --snapshot 2.7.115            # 预演（只看计划）
  rollback_restore.py --snapshot 2.7.115 --apply    # 备份当前文件后恢复
  rollback_restore.py --snapshot 2.7.115 --apply --restore-config
  rollback_restore.py --snapshot 2.7.115 --apply --restore-units
"""
import argparse
import datetime
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time

APP = "fnos-desktop"
DEFAULT_ETC = "/usr/local/apps/@appconf/fnos-desktop"
DEFAULT_ROOT = "/var/lib/fnos-desktop/rollback"


def _env_dir(var, default):
    val = (os.environ.get(var) or "").strip()
    if val and os.path.basename(val.rstrip("/")) == APP:
        return val
    return default


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _safe_join(base, rel):
    if not rel or os.path.isabs(rel):
        raise ValueError("快照内路径必须是相对路径：%r" % rel)
    norm = os.path.normpath(rel)
    if norm.startswith(".." + os.sep) or norm == "..":
        raise ValueError("快照内路径逃逸：%r" % rel)
    full = os.path.join(base, norm)
    if os.path.commonpath([os.path.abspath(base), os.path.abspath(full)]) != os.path.abspath(base):
        raise ValueError("快照内路径逃逸：%r" % rel)
    return full


def _allowed_config(source, etc):
    norm = os.path.normpath(source)
    allowed = {
        os.path.join(etc, "desktop.conf"),
        os.path.join(etc, "tv_apps.json"),
        "/var/apps/%s/etc/tv_apps.json" % APP,
        "/var/lib/fnos-tv/shared/tv_apps.json",
        "/usr/local/share/fnos-tv/tv_apps.json",
    }
    return norm in allowed


def _allowed_unit(source):
    norm = os.path.normpath(source)
    for base in ("/etc/systemd/system", "/etc/systemd/user"):
        if os.path.dirname(norm) == base and os.path.basename(norm):
            return True
    return False


def _atomic_copy(src, dst, mode, uid=None, gid=None):
    """把 src 字节原子写到 dst；dst 是符号链接时写其真实目标（不改链接本身）。"""
    target = dst
    if os.path.islink(dst):
        target = os.path.realpath(dst)
    parent = os.path.dirname(target)
    os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".rollback-", dir=parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            with open(src, "rb") as fh2:
                shutil.copyfileobj(fh2, fh)
            fh.flush()
            os.fchmod(fh.fileno(), int(mode or 0o600))
            if os.geteuid() == 0 and (uid is not None or gid is not None):
                try:
                    os.fchown(fh.fileno(), -1 if uid is None else int(uid),
                              -1 if gid is None else int(gid))
                except OSError:
                    pass
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _load_snapshot(root, ver):
    if not ver or "/" in ver or ver in (".", ".."):
        raise ValueError("非法快照版本名")
    snap_dir = os.path.join(root, ver)
    if not os.path.isdir(snap_dir) or os.path.islink(snap_dir):
        raise ValueError("快照不存在：%s" % ver)
    meta = _safe_join(snap_dir, "snapshot.json")
    with open(meta, encoding="utf-8") as fh:
        doc = json.load(fh)
    if int(doc.get("schema") or 0) != 1:
        raise ValueError("不支持的快照 schema：%r" % doc.get("schema"))
    return snap_dir, doc


def _verify_file(snap_dir, item):
    rel = item.get("stored") or ""
    src = _safe_join(snap_dir, rel)
    if not os.path.isfile(src) or os.path.islink(src):
        raise ValueError("快照文件缺失或为链接：%s" % rel)
    want = item.get("sha256") or ""
    got = _sha256(src)
    if not want or got != want:
        raise ValueError("快照校验失败：%s" % rel)
    return src


def plan(snap_dir, doc, etc, do_config=True, do_units=True):
    items = []
    if do_config:
        for it in doc.get("configs") or []:
            if it.get("error"):
                continue
            src = _verify_file(snap_dir, it)
            target = os.path.normpath(it.get("source") or "")
            if not target or not _allowed_config(target, etc):
                raise ValueError("配置恢复目标不在白名单：%r" % target)
            items.append({
                "kind": "config", "label": it.get("label") or "",
                "src": src, "target": target,
                "mode": it.get("mode") or (0o644 if "/shared/" in target else 0o600),
                "uid": it.get("uid"), "gid": it.get("gid"),
            })
    if do_units:
        for it in doc.get("units") or []:
            if it.get("error"):
                continue
            src = _verify_file(snap_dir, it)
            target = os.path.normpath(it.get("source") or "")
            if not _allowed_unit(target):
                raise ValueError("单元恢复目标不在白名单：%r" % target)
            items.append({
                "kind": "unit", "label": it.get("name") or "",
                "src": src, "target": target,
                "mode": it.get("mode") or 0o644,
                "uid": it.get("uid"), "gid": it.get("gid"),
            })
    return items


def _backup_current(root, items):
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    bdir = os.path.join(root, "pre-restore-%s" % stamp)
    os.makedirs(bdir, mode=0o700, exist_ok=True)
    idx = 0
    saved = []
    for it in items:
        target = it["target"]
        if not os.path.exists(target):
            continue
        idx += 1
        name = "%02d_%s" % (idx, os.path.basename(target))
        dst = os.path.join(bdir, name)
        shutil.copyfile(os.path.realpath(target) if os.path.islink(target) else target, dst)
        os.chmod(dst, 0o600)
        saved.append({"path": target, "backup": dst})
    with open(os.path.join(bdir, "manifest.json"), "w", encoding="utf-8") as fh:
        json.dump({"created_at": time.time(), "files": saved}, fh,
                  ensure_ascii=False, indent=2)
    return bdir


def list_snapshots(root):
    out = []
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return out
    for name in names:
        if name.startswith(".") or name.startswith("pre-restore-"):
            continue
        p = os.path.join(root, name)
        try:
            with open(os.path.join(p, "snapshot.json"), encoding="utf-8") as fh:
                doc = json.load(fh)
            out.append({
                "snapshot": name, "version": doc.get("version"),
                "created_at": doc.get("created_at"),
                "trigger": doc.get("trigger"),
                "configs": len(doc.get("configs") or []),
                "units": len(doc.get("units") or []),
            })
        except Exception:                        # noqa: BLE001
            continue
    out.sort(key=lambda x: str(x.get("created_at") or ""), reverse=True)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="fnos-desktop 回滚快照恢复")
    ap.add_argument("--root", default=os.environ.get("FNOS_TV_ROLLBACK_ROOT")
                    or DEFAULT_ROOT)
    ap.add_argument("--etc-dir", default=_env_dir("TRIM_PKGETC", DEFAULT_ETC))
    ap.add_argument("--snapshot", default="")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--restore-config", action="store_true")
    ap.add_argument("--restore-units", action="store_true")
    ap.add_argument("--no-daemon-reload", action="store_true")
    args = ap.parse_args(argv)
    if args.list or not args.snapshot:
        print(json.dumps({"ok": True, "snapshots": list_snapshots(args.root)},
                         ensure_ascii=False, indent=2))
        return 0
    try:
        snap_dir, doc = _load_snapshot(args.root, args.snapshot)
        do_config = args.restore_config or not (args.restore_config or args.restore_units)
        do_units = args.restore_units or not (args.restore_config or args.restore_units)
        items = plan(snap_dir, doc, args.etc_dir,
                     do_config=do_config, do_units=do_units)
        result = {
            "ok": True, "snapshot": args.snapshot,
            "version": doc.get("version"),
            "apply": bool(args.apply), "items": [
                {"kind": i["kind"], "label": i["label"], "target": i["target"]}
                for i in items
            ],
        }
        if not args.apply:
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if os.geteuid() != 0:
            raise RuntimeError("恢复需要 root 运行")
        backup = _backup_current(args.root, items)
        result["backup"] = backup
        for it in items:
            _atomic_copy(it["src"], it["target"], it["mode"], it["uid"], it["gid"])
        result["restored"] = len(items)
        if not args.no_daemon_reload and shutil.which("systemctl"):
            rc = subprocess.run(["systemctl", "daemon-reload"],
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=30).returncode
            result["daemon_reload_rc"] = rc
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:                     # noqa: BLE001
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())