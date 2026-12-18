#!/usr/bin/env python3
# coding: utf-8
"""升级前回滚快照（独立脚本，不依赖被升级的旧版 panel.py）。

为什么独立：应用中心升级时 `cmd/upgrade_init` 由新包执行，但磁盘上仍是旧版
应用代码。旧版未必有 snapshot 子命令，所以快照必须随新包的 cmd/ 一起进来，
用标准库 + psql 自己完成采集。

产物放在 /var/lib/fnos-desktop/rollback/<旧版本>/（root 0700），保留最近 2 份：
  snapshot.json     版本、时间、文件清单与校验值
  manifest.txt      被升级版本的 manifest
  config/*           desktop.conf / tv_apps.json 等配置副本（0600）
  units/{system,user}/*  systemd 单元副本
  binaries.json     /usr/local/bin/fnos-* 的关键文件哈希
  entry_rows.json   应用中心两个入口表的只读快照
并复制一份自包含的 rollback_restore.py 到 rollback 根目录，旧包装回后仍可恢复。
"""
import argparse
import datetime
import glob
import hashlib
import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time

APP = "fnos-desktop"
DEFAULT_ETC = "/usr/local/apps/@appconf/fnos-desktop"
DEFAULT_VAR = "/usr/local/apps/@appdata/fnos-desktop"
DEFAULT_DEST = "/usr/local/apps/@appcenter/fnos-desktop"
DEFAULT_ROOT = "/var/lib/fnos-desktop/rollback"
MONITOR_MAINT = "/var/lib/fnos-desktop/monitor/maintenance.json"
DB_PASS_FILE = "/var/lib/fnos-tv/db.pass"
KEEP_SNAPSHOTS = 2


def _env_dir(var, default):
    val = (os.environ.get(var) or "").strip()
    if val and os.path.basename(val.rstrip("/")) == APP:
        return val
    return default


def _is_regular(path):
    try:
        return stat.S_ISREG(os.stat(path).st_mode)
    except OSError:
        return False


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _iso_now():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def detect_version(appdest, etc):
    """与 panel._detect_version 相同的候选路径，读当前已安装版本的 manifest。"""
    cands = []
    for base in (etc, appdest):
        if base:
            d = os.path.dirname(base)
            cands.append(os.path.join(d, "manifest"))
            cands.append(os.path.join(d, "..", "manifest"))
    cands.append("/var/apps/%s/manifest" % APP)
    cands.append(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              "..", "manifest"))
    seen = set()
    for path in cands:
        path = os.path.normpath(path)
        if path in seen:
            continue
        seen.add(path)
        try:
            with open(path, encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if line.startswith("version"):
                        parts = line.split("=", 1)
                        if len(parts) == 2:
                            val = parts[1].strip().strip('"').strip("'")
                            if val:
                                return val
        except OSError:
            continue
    return "unknown"


def _read_manifest(appdest, etc):
    cands = []
    for base in (etc, appdest):
        if base:
            d = os.path.dirname(base)
            cands.extend([os.path.join(d, "manifest"),
                          os.path.join(d, "..", "manifest")])
    cands.append("/var/apps/%s/manifest" % APP)
    for path in cands:
        path = os.path.normpath(path)
        if _is_regular(path):
            try:
                with open(path, encoding="utf-8", errors="replace") as fh:
                    return path, fh.read()
            except OSError:
                continue
    return "", ""


def config_candidates(etc, appdest):
    out = [
        (os.path.join(etc, "desktop.conf"), "desktop.conf"),
        (os.path.join(etc, "tv_apps.json"), "tv_apps.json"),
        ("/var/apps/%s/etc/tv_apps.json" % APP, "tv_apps.json"),
        ("/var/lib/fnos-tv/shared/tv_apps.json", "tv_apps.json"),
        ("/usr/local/share/fnos-tv/tv_apps.json", "tv_apps.json"),
    ]
    return out


def _copy_file(src, dst, mode=0o600):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copyfile(src, dst)
    os.chmod(dst, mode)


def capture_config(etc, appdest, work):
    files = []
    seen_real = set()
    for src, label in config_candidates(etc, appdest):
        if not os.path.isfile(src):
            continue
        try:
            real = os.path.realpath(src)
            if real in seen_real:
                continue
            seen_real.add(real)
            idx = len(files) + 1
            rel = os.path.join("config", "%02d_%s" % (idx, label))
            dst = os.path.join(work, rel)
            _copy_file(real, dst, 0o600)
            st = os.stat(real)
            files.append({
                "label": label,
                "source": os.path.normpath(src),
                "stored": rel,
                "sha256": _sha256(dst),
                "size": os.path.getsize(dst),
                "mode": stat.S_IMODE(st.st_mode),
                "uid": st.st_uid,
                "gid": st.st_gid,
            })
        except OSError as exc:
            files.append({"label": label, "source": src, "error": repr(exc)[:200]})
    return files


def capture_units(work):
    roots = (
        ("system", "/etc/systemd/system",
         ("fnos-desktop*.service", "fntv-*.service", "fntv-*.target")),
        ("user", "/etc/systemd/user",
         ("fnos-desktop*.service", "fntv-*.service", "fntv-*.target")),
    )
    units = []
    for kind, base, patterns in roots:
        names = set()
        for pat in patterns:
            names.update(glob.glob(os.path.join(base, pat)))
        for src in sorted(names):
            if not _is_regular(src):
                continue
            name = os.path.basename(src)
            rel = os.path.join("units", kind, name)
            dst = os.path.join(work, rel)
            try:
                _copy_file(src, dst, 0o600)
                st = os.stat(src)
                units.append({
                    "kind": kind, "name": name,
                    "source": os.path.normpath(src), "stored": rel,
                    "sha256": _sha256(dst), "size": os.path.getsize(dst),
                    "mode": stat.S_IMODE(st.st_mode),
                    "uid": st.st_uid,
                    "gid": st.st_gid,
                })
            except OSError as exc:
                units.append({"kind": kind, "name": name,
                              "source": src, "error": repr(exc)[:200]})
    return units


def capture_binaries():
    bins = []
    patterns = ("/usr/local/bin/fnos-tv-*", "/usr/local/bin/fnos-desktop*")
    paths = set()
    for pat in patterns:
        paths.update(glob.glob(pat))
    for path in sorted(paths):
        item = {"path": path}
        try:
            lst = os.lstat(path)
            if stat.S_ISLNK(lst.st_mode):
                target = os.path.realpath(path)
                item.update({"symlink": os.readlink(path), "target": target})
                if _is_regular(target):
                    item.update({"sha256": _sha256(target),
                                 "size": os.path.getsize(target)})
                else:
                    item["missing_target"] = True
            elif stat.S_ISREG(lst.st_mode):
                item.update({"sha256": _sha256(path),
                             "size": os.path.getsize(path)})
            else:
                item["other"] = True
        except OSError as exc:
            item["error"] = repr(exc)[:200]
        bins.append(item)
    return bins


def capture_entry_rows():
    """只读抓取应用中心两个库的入口行；失败只记录错误，不阻断快照。"""
    sqls = (
        ("appcenter",
         "SELECT coalesce(url,'(null)')||' | gw='||coalesce(gateway_socket,'(null)')"
         "||' | pfx='||coalesce(gateway_prefix,'(null)')"
         " FROM app_service WHERE service_name='fnos-desktop.Application';"),
        ("trim_sac",
         "SELECT coalesce(state,'(null)')||' | '||coalesce(url,'(null)')"
         "||' | gw='||coalesce(gateway_socket,'(null)')"
         "||' | pfx='||coalesce(gateway_prefix,'(null)')"
         " FROM entry WHERE service_name='fnos-desktop.Application';"),
    )
    out = {}
    if not shutil.which("psql"):
        return {"error": "psql 不存在"}
    pwd = ""
    try:
        with open(DB_PASS_FILE, encoding="utf-8") as fh:
            pwd = fh.read(200).strip()
    except OSError:
        pass
    for db, sql in sqls:
        try:
            if pwd:
                env = dict(os.environ, PGPASSWORD=pwd)
                r = subprocess.run(
                    ["psql", "-X", "-q", "-U", "fntv_gw", "-d", db, "-Atc", sql],
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, timeout=20, env=env)
            elif os.geteuid() == 0:
                cmd = "psql -d %s -X -q -Atc %s" % (db, shlex.quote(sql))
                r = subprocess.run(
                    ["su", "-", "postgres", "-c", cmd],
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, timeout=20)
            else:
                out[db] = {"rc": 1, "text": "无数据库口令且非 root"}
                continue
            out[db] = {"rc": r.returncode,
                       "text": (r.stdout or "").strip()[:2000]}
        except Exception as exc:                 # noqa: BLE001
            out[db] = {"rc": 1, "text": repr(exc)[:200]}
    return out


def _safe_version(ver):
    s = "".join(c if (c.isalnum() or c in "._-") else "_" for c in str(ver or ""))
    s = s.strip(".") or "unknown"
    if s in (".", "..") or "/" in s:
        s = "unknown"
    return s[:80]


def ensure_root(root):
    if os.path.islink(root):
        raise RuntimeError("快照根目录不能是符号链接：%s" % root)
    os.makedirs(root, mode=0o700, exist_ok=True)
    st = os.lstat(root)
    if not stat.S_ISDIR(st.st_mode):
        raise RuntimeError("快照根路径不是目录：%s" % root)
    if os.geteuid() == 0:
        try:
            os.chown(root, 0, 0)
            os.chmod(root, 0o700)
        except OSError:
            pass


def _mark_maintenance(seconds, reason):
    path = MONITOR_MAINT
    try:
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        if os.geteuid() == 0:
            try:
                os.chown(os.path.dirname(path), 0, 0)
                os.chmod(os.path.dirname(path), 0o700)
            except OSError:
                pass
        doc = {"until": time.time() + float(seconds), "reason": reason or "upgrade"}
        host = MONITOR_MAINT + ".tmp"
        with open(host, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, ensure_ascii=False)
        os.chmod(host, 0o600)
        if os.geteuid() == 0:
            try:
                os.chown(host, 0, 0)
            except OSError:
                pass
        os.replace(host, path)
        return True
    except OSError:
        return False


def prune(root, keep=KEEP_SNAPSHOTS):
    entries = []
    try:
        names = os.listdir(root)
    except OSError:
        return []
    for name in names:
        if name.startswith("."):
            continue
        p = os.path.join(root, name)
        if not os.path.isdir(p) or os.path.islink(p):
            continue
        meta = os.path.join(p, "snapshot.json")
        try:
            with open(meta, encoding="utf-8") as fh:
                doc = json.load(fh)
            created = float(doc.get("created_epoch") or 0)
        except Exception:                        # noqa: BLE001
            continue
        entries.append((created, p))
    entries.sort(key=lambda x: x[0], reverse=True)
    removed = []
    for _, p in entries[keep:]:
        try:
            shutil.rmtree(p)
            removed.append(os.path.basename(p))
        except OSError:
            pass
    return removed


def take_snapshot(root, trigger="manual", version_override=""):
    etc = _env_dir("TRIM_PKGETC", DEFAULT_ETC)
    var = _env_dir("TRIM_PKGVAR", DEFAULT_VAR)
    appdest = _env_dir("TRIM_APPDEST", DEFAULT_DEST)
    if not os.path.isdir(os.path.join(appdest, "server")):
        alt = os.path.join(appdest, "target")
        if os.path.isdir(os.path.join(alt, "server")):
            appdest = alt
    version = version_override or detect_version(appdest, etc)
    safe_ver = _safe_version(version)
    ensure_root(root)
    parent = os.path.dirname(root) or "/var/lib/fnos-desktop"
    work = tempfile.mkdtemp(prefix=".snapshot-%s-" % safe_ver, dir=root)
    try:
        os.chmod(work, 0o700)
        manifest_path, manifest_text = _read_manifest(appdest, etc)
        if manifest_text:
            with open(os.path.join(work, "manifest.txt"), "w", encoding="utf-8") as fh:
                fh.write(manifest_text)
            os.chmod(os.path.join(work, "manifest.txt"), 0o600)
        configs = capture_config(etc, appdest, work)
        units = capture_units(work)
        binaries = capture_binaries()
        entry_rows = capture_entry_rows()
        with open(os.path.join(work, "entry_rows.json"), "w", encoding="utf-8") as fh:
            json.dump(entry_rows, fh, ensure_ascii=False, indent=2)
        os.chmod(os.path.join(work, "entry_rows.json"), 0o600)
        with open(os.path.join(work, "binaries.json"), "w", encoding="utf-8") as fh:
            json.dump(binaries, fh, ensure_ascii=False, indent=2)
        os.chmod(os.path.join(work, "binaries.json"), 0o600)
        now = time.time()
        snapshot = {
            "schema": 1,
            "created_at": _iso_now(),
            "created_epoch": now,
            "trigger": trigger,
            "version": version,
            "manifest_path": manifest_path,
            "paths": {"etc": etc, "var": var, "appdest": appdest},
            "configs": configs,
            "units": units,
            "binaries_file": "binaries.json",
            "entry_rows_file": "entry_rows.json",
            "contains_fpk": False,
        }
        with open(os.path.join(work, "snapshot.json"), "w", encoding="utf-8") as fh:
            json.dump(snapshot, fh, ensure_ascii=False, indent=2)
        os.chmod(os.path.join(work, "snapshot.json"), 0o600)
        # 把恢复器复制到快照根目录，旧包装回、应用目录被替换后仍可用。
        here = os.path.dirname(os.path.abspath(__file__))
        restorer = os.path.join(here, "rollback_restore.py")
        if os.path.isfile(restorer):
            dst = os.path.join(root, "rollback_restore.py")
            _copy_file(restorer, dst, 0o700)
        else:
            snapshot["restore_helper_missing"] = True
        dst = os.path.join(root, safe_ver)
        if os.path.islink(dst):
            raise RuntimeError("目标快照路径是符号链接：%s" % dst)
        if os.path.exists(dst):
            shutil.rmtree(dst)
        os.replace(work, dst)
        if os.geteuid() == 0:
            for dirpath, dirnames, filenames in os.walk(dst):
                os.chown(dirpath, 0, 0)
                os.chmod(dirpath, 0o700)
                for fn in filenames:
                    fp = os.path.join(dirpath, fn)
                    os.chown(fp, 0, 0)
        removed = prune(root)
        return {
            "ok": True, "version": version, "safe_version": safe_ver,
            "snapshot": dst, "configs": len(configs), "units": len(units),
            "binaries": len(binaries), "removed": removed,
        }
    except Exception:
        shutil.rmtree(work, ignore_errors=True)
        raise


def main(argv=None):
    ap = argparse.ArgumentParser(description="fnos-desktop 升级前回滚快照")
    ap.add_argument("--root", default=os.environ.get("FNOS_TV_ROLLBACK_ROOT")
                    or DEFAULT_ROOT)
    ap.add_argument("--trigger", default="manual")
    ap.add_argument("--version", default="")
    ap.add_argument("--mark-maintenance", type=int, default=0,
                    metavar="SEC", help="同时打开探活维护窗口")
    args = ap.parse_args(argv)
    try:
        if args.mark_maintenance > 0:
            _mark_maintenance(args.mark_maintenance, args.trigger)
        res = take_snapshot(args.root, trigger=args.trigger,
                            version_override=args.version)
        print(json.dumps(res, ensure_ascii=False))
        return 0
    except Exception as exc:                     # noqa: BLE001
        print(json.dumps({"ok": False, "error": "%s" % exc}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())