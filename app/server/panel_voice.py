# coding: utf-8
"""panel_voice: panel.py 按职责拆出的部分。

函数的全局名一律经 _P（由 panel.py 注入的本实例模块）解析，
这样单元测试用 importlib 多次加载 panel.py 时，各实例互不串台；
测试对 panel.<name> 的 monkeypatch 也仍然生效。
"""

__all__ = ['voice_conf_path', 'read_voice_config', 'write_voice_config', 'voice_public_config', 'sense_model_dir', 'sense_model_ready', '_voice_dir_mb', '_voice_manifest', '_voice_job_pub', '_voice_job_set', '_voice_job_bytes', '_voice_new_job', '_voice_check_stop', '_voice_http', '_voice_fetch_span', '_voice_fetch_file', '_voice_sha_ok', '_voice_extract_wheel', '_voice_install_sense', '_voice_download_job', '_voice_verify_job', 'voice_models_payload', 'voice_migrate_legacy', 'voice_model_delete', 'voice_model_use', 'voice_patch']

def voice_conf_path():
    """语音配置给桌面用户自己读：API Key 不能放 @appconf（0600/700）。"""
    conf = _P.read_conf()
    user = conf.get("user") or _P.detect_user()
    home = _P.user_home(user)
    if not home:
        return ""
    return _P.os.path.join(home, ".config", "fnos-desktop", "voice.json")


def read_voice_config():
    path = "/usr/local/share/fnos-tv/voice.json"
    user_path = _P.voice_conf_path()
    if user_path and _P.os.path.isfile(user_path):
        path = user_path
    data = dict(_P.VOICE_DEFAULTS)
    try:
        with open(path, encoding="utf-8") as fh:
            loaded = _P.json.load(fh)
        if isinstance(loaded, dict):
            data.update({k: v for k, v in loaded.items() if k in _P.VOICE_KEYS})
    except (OSError, ValueError):
        pass
    return data


def write_voice_config(data):
    path = _P.voice_conf_path()
    if not path:
        raise OSError("找不到桌面用户的家目录")
    clean = dict(_P.VOICE_DEFAULTS)
    clean.update({k: data[k] for k in _P.VOICE_KEYS if k in data})
    conf = _P.read_conf()
    user = conf.get("user") or _P.detect_user()
    # 审计 2026-12-09（F-07）：旧实现对 ~/.config/fnos-desktop 直接
    # chown/chmod，父目录若是符号链接就把 /etc 交出去了。现在父目录逐级
    # O_NOFOLLOW，属主/权限都作用在 fd 上。
    try:
        pw = _P.pwd.getpwnam(user)
        _P.safe_paths.write_file(path, _P.json.dumps(clean, ensure_ascii=False, indent=2),
                              mode=0o600, uid=pw.pw_uid, gid=pw.pw_gid,
                              dir_mode=0o700, log=_P.log)
    except _P.safe_paths.UnsafePath as exc:
        raise OSError("语音配置目录不安全，已拒绝写入：%s" % exc)
    except (KeyError, OSError) as exc:
        raise OSError("语音配置写入失败：%r" % (exc,))
    return clean


def voice_public_config(data):
    out = {k: data.get(k, _P.VOICE_DEFAULTS[k]) for k in _P.VOICE_KEYS}
    out["api_key_set"] = bool(str(data.get("http_api_key") or ""))
    out["http_api_key"] = ""      # 永远不回传 Key，只告诉页面存没存
    out["sense_ready"] = bool(_P.sense_model_ready())
    out["vosk_ready"] = _P.os.path.isdir(_P.VOICE_VOSK_DIR)
    return out


def sense_model_dir():
    """SenseVoice 目录：面板配置优先，留空用标准目录。"""
    try:
        cfg = _P.read_voice_config()
        d = str(cfg.get("sense_model") or "").strip()
    except Exception:                 # noqa: BLE001 — 读配置失败不该挡住状态查询
        d = ""
    return d or _P.VOICE_SENSE_DIR


def sense_model_ready():
    """模型文件与推理库都在才算「可用」。

    只查 model.int8.onnx 是不够的：上次真机踩过「模型下载完了、sherpa 的
    .so 没解压出来」，按语音键照样报错。两个条件一起判，缺哪个都能给出
    明确提示。
    """
    d = _P.sense_model_dir()
    if not _P.os.path.isfile(_P.os.path.join(d, "model.int8.onnx")):
        return False
    if not _P.os.path.isfile(_P.os.path.join(d, "tokens.txt")):
        return False
    pkg = _P.os.path.join(_P.VOICE_RUNTIME_DIR, "sherpa_onnx")
    if not _P.os.path.isfile(_P.os.path.join(pkg, "__init__.py")):
        return False
    return bool(_P.glob.glob(_P.os.path.join(pkg, "lib", "_sherpa_onnx*.so")))


def _voice_dir_mb(path):
    total = 0
    for root, _dirs, files in _P.os.walk(path):
        for name in files:
            try:
                total += _P.os.path.getsize(_P.os.path.join(root, name))
            except OSError:
                pass
    return total / 1024.0 / 1024.0


def _voice_manifest():
    try:
        with open(_P.os.path.join(_P.sense_model_dir(), "model.json"),
                  encoding="utf-8") as fh:
            data = _P.json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _voice_job_pub():
    with _P._VOICE_JOB_LOCK:
        out = dict(_P._VOICE_JOB)
    out["running"] = out["state"] in ("downloading", "verifying", "installing")
    return out


def _voice_job_set(**kw):
    with _P._VOICE_JOB_LOCK:
        _P._VOICE_JOB.update(kw)
        _P._VOICE_JOB["ts"] = _P.time.time()
        total = _P._VOICE_JOB.get("total") or 0
        if total:
            pct = int(100.0 * _P._VOICE_JOB.get("done", 0) / total)
            _P._VOICE_JOB["pct"] = max(0, min(99, pct))
    return _P._voice_job_pub()


def _voice_job_bytes(n):
    """下载/校验线程的字节进度。速度按最近约 1 秒的窗口算，不做累计平均。"""
    now = _P.time.monotonic()
    with _P._VOICE_JOB_LOCK:
        _P._VOICE_JOB["done"] = _P._VOICE_JOB.get("done", 0) + n
        total = _P._VOICE_JOB.get("total") or 0
        if total:
            _P._VOICE_JOB["pct"] = max(0, min(99,
                int(100.0 * _P._VOICE_JOB["done"] / total)))
        if now - _P._VOICE_SPEED["ts"] >= 1.0:
            if _P._VOICE_SPEED["ts"]:
                _P._VOICE_JOB["speed"] = _P._VOICE_SPEED["bytes"] / (now - _P._VOICE_SPEED["ts"])
            _P._VOICE_SPEED["ts"] = now
            _P._VOICE_SPEED["bytes"] = 0
        _P._VOICE_SPEED["bytes"] += n


def _voice_new_job(action, step, total):
    _P._VOICE_JOB_STOP.clear()
    with _P._VOICE_JOB_LOCK:
        _P._VOICE_JOB.update({
            "state": action, "action": action, "step": step, "file": "",
            "done": 0, "total": total, "pct": 0, "speed": 0, "error": "",
            "ts": _P.time.time(), "started": _P.time.time(),
        })
    _P._VOICE_SPEED["ts"] = 0.0
    _P._VOICE_SPEED["bytes"] = 0


def _voice_check_stop():
    if _P._VOICE_JOB_STOP.is_set():
        raise _P._VoiceCancel()


def _voice_http(url, start, end):
    req = _P.urllib.request.Request(url, headers={
        "Range": "bytes=%d-%d" % (start, end),
        "User-Agent": "fnos-tv-panel/2.4.11",
        "Accept-Encoding": "identity",
    })
    return _P.urllib.request.urlopen(req, timeout=30)


def _voice_fetch_span(urls, start, end, path, on_bytes):
    """取 [start,end] 这一段写到 path；已有内容的长度就是续传起点。

    服务端忽略 Range 直接回 200 时只能从头写：否则会把整段响应追加到旧
    .part 后面，拼出来是一个哈希永远对不上的文件。
    """
    want = end - start + 1
    have = _P.os.path.getsize(path) if _P.os.path.exists(path) else 0
    have = min(have, want)
    if have >= want:
        return
    last = None
    for _round in range(2):           # 一轮正常取，失败再换源/重试一次
        for url in urls:
            _P._voice_check_stop()
            try:
                with _P._voice_http(url, start + have, end) as resp:
                    mode = "ab"
                    if have and getattr(resp, "status", 200) == 200:
                        have = 0
                        mode = "wb"
                    with open(path, mode) as fh:
                        while True:
                            _P._voice_check_stop()
                            chunk = resp.read(65536)
                            if not chunk:
                                break
                            fh.write(chunk)
                            have += len(chunk)
                            on_bytes(len(chunk))
                if have >= want:
                    return
                last = "只取到 %d/%d 字节" % (have, want)
            except _P._VoiceCancel:
                raise
            except Exception as exc:  # noqa: BLE001 — 换下一个源继续
                last = repr(exc)
    raise RuntimeError("下载中断：%s" % (last or "未知原因"))


def _voice_fetch_file(item):
    """一个文件：小于 8MB 单连接，大文件切 4 段并行。

    分段文件各自续传，拼完才校验；校验不过就整份删掉，绝不留「半个文件」
    让下一次以为已经下好。
    """
    dest = _P.os.path.join(_P.VOICE_MODEL_CACHE, item["name"])
    if _P.os.path.isfile(dest):
        if _P._voice_sha_ok(dest, item, count=True):
            return
        try:
            _P.os.unlink(dest)
        except OSError:
            pass
    size = item["size"]
    if size <= 8 * 1024 * 1024:
        _P._voice_fetch_span(item["urls"], 0, size - 1, dest, _P._voice_job_bytes)
    else:
        parts = 4
        span = (size + parts - 1) // parts
        part_paths = [dest + ".part%d" % i for i in range(parts)]
        import concurrent.futures as _futures
        with _futures.ThreadPoolExecutor(max_workers=parts) as pool:
            jobs = []
            for i, path in enumerate(part_paths):
                lo = i * span
                hi = min(size - 1, lo + span - 1)
                jobs.append(pool.submit(_P._voice_fetch_span, item["urls"],
                                        lo, hi, path, _P._voice_job_bytes))
            for job in jobs:
                job.result()
        if _P.os.path.exists(dest):
            _P.os.unlink(dest)
        with open(dest, "wb") as out:
            for path in part_paths:
                with open(path, "rb") as fh:
                    _P.shutil.copyfileobj(fh, out, 1024 * 1024)
        for path in part_paths:
            try:
                _P.os.unlink(path)
            except OSError:
                pass
    got = _P.os.path.getsize(dest) if _P.os.path.isfile(dest) else 0
    if got != size:
        raise RuntimeError("%s 大小不对：%d != %d" % (item["name"], got, size))


def _voice_sha_ok(path, item, count=False):
    """算 sha256 并比对。count=True 时把读到的字节计进进度（重新校验用）。"""
    h = _P.hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            _P._voice_check_stop()
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
            if count:
                _P._voice_job_bytes(len(chunk))
    return h.hexdigest() == item["sha256"]


def _voice_extract_wheel(path, dest):
    """解压 wheel 到 voice-py。只收相对路径，挡掉 ../ 与绝对路径。"""
    _P.os.makedirs(dest, exist_ok=True)
    with _P.zipfile.ZipFile(path) as zf:
        for info in zf.infolist():
            name = info.filename
            if name.startswith("/") or ".." in name.split("/"):
                continue
            target = _P.os.path.join(dest, name)
            if info.is_dir():
                _P.os.makedirs(target, exist_ok=True)
                continue
            _P.os.makedirs(_P.os.path.dirname(target), exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as out:
                _P.shutil.copyfileobj(src, out, 1024 * 1024)
            mode = 0o755 if (".so" in name or name.endswith(".so")) else 0o644
            try:
                _P.os.chmod(target, mode)
            except OSError:
                pass


def _voice_install_sense():
    _P.os.makedirs(_P.VOICE_SENSE_DIR, mode=0o755, exist_ok=True)
    for item in _P.VOICE_SENSE_FILES:
        src = _P.os.path.join(_P.VOICE_MODEL_CACHE, item["name"])
        if item["kind"] == "model":
            _P.os.replace(src, _P.os.path.join(_P.VOICE_SENSE_DIR, item["name"]))
        else:
            _P._voice_extract_wheel(src, _P.VOICE_RUNTIME_DIR)
            try:
                _P.os.unlink(src)
            except OSError:
                pass
    for root, _dirs, files in _P.os.walk(_P.VOICE_SENSE_DIR):
        _P.os.chmod(root, 0o755)
        for name in files:
            _P.os.chmod(_P.os.path.join(root, name), 0o644)
    for root, _dirs, files in _P.os.walk(_P.os.path.join(_P.VOICE_RUNTIME_DIR, "sherpa_onnx")):
        for name in files:
            path = _P.os.path.join(root, name)
            try:
                _P.os.chmod(path, 0o755 if ".so" in name else 0o644)
            except OSError:
                pass
    manifest = {
        "model": "sensevoice",
        "dir": _P.VOICE_SENSE_DIR,
        "files": {f["name"]: f["sha256"] for f in _P.VOICE_SENSE_FILES
                  if f["kind"] == "model"},
        "runtime": {f["name"]: f["sha256"] for f in _P.VOICE_SENSE_FILES
                    if f["kind"] == "wheel"},
        "installed_at": _P.time.strftime("%Y-%m-%d %H:%M:%S"),
        "verified_at": _P.time.strftime("%Y-%m-%d %H:%M:%S"),
        "source": "hf-mirror.com / pypi.org",
    }
    _P.atomic_write(_P.os.path.join(_P.VOICE_SENSE_DIR, "model.json"),
                 _P.json.dumps(manifest, ensure_ascii=False, indent=2), mode=0o644)


def _voice_download_job():
    try:
        _P.os.makedirs(_P.VOICE_MODEL_CACHE, mode=0o755, exist_ok=True)
        _P._voice_new_job("downloading", "准备下载", _P.VOICE_SENSE_TOTAL)
        # 续传的字节也要算进已下载，否则面板重启接着下时进度条从 0% 起跳，
        # 用户会以为前半小时白下了。
        seeded = 0
        for item in _P.VOICE_SENSE_FILES:
            for suffix in ("", ".part0", ".part1", ".part2", ".part3"):
                path = _P.os.path.join(_P.VOICE_MODEL_CACHE, item["name"] + suffix)
                if _P.os.path.isfile(path):
                    seeded += _P.os.path.getsize(path)
        if seeded:
            with _P._VOICE_JOB_LOCK:
                _P._VOICE_JOB["done"] = min(seeded, _P.VOICE_SENSE_TOTAL)
        if _P.sys.version_info[:2] != (3, 11):
            raise RuntimeError("面板 Python 是 %d.%d，SenseVoice 推理库只带 3.11 版"
                               % _P.sys.version_info[:2])
        for item in _P.VOICE_SENSE_FILES:
            _P._voice_check_stop()
            _P._voice_job_set(file=item["name"],
                           step="正在下载 %s（%.0fMB）"
                                % (item["label"], item["size"] / 1048576.0))
            _P._voice_fetch_file(item)
            if not _P._voice_sha_ok(_P.os.path.join(_P.VOICE_MODEL_CACHE,
                                              item["name"]), item):
                for suffix in ("", ".part0", ".part1", ".part2", ".part3"):
                    try:
                        _P.os.unlink(_P.os.path.join(_P.VOICE_MODEL_CACHE,
                                               item["name"] + suffix))
                    except OSError:
                        pass
                raise RuntimeError("%s 校验失败（sha256 不符），已删除重下"
                                   % item["label"])
        _P._voice_check_stop()
        _P._voice_job_set(state="installing", step="正在安装模型文件", pct=99)
        _P._voice_install_sense()
        with _P._VOICE_JOB_LOCK:
            _P._VOICE_JOB.update({"state": "done", "step": "下载完成，校验通过",
                               "pct": 100, "speed": 0, "file": ""})
        _P.log("SenseVoice 模型已下载并通过校验：%s" % _P.VOICE_SENSE_DIR)
    except _P._VoiceCancel:
        _P._voice_job_set(state="cancelled", step="已取消", speed=0)
        _P.log("SenseVoice 下载已取消")
    except Exception as exc:           # noqa: BLE001 — 状态要回给页面
        _P._voice_job_set(state="error", error=str(exc), step="下载失败", speed=0)
        _P.log("SenseVoice 下载失败：%r" % (exc,))


def _voice_verify_job():
    try:
        items = [f for f in _P.VOICE_SENSE_FILES if f["kind"] == "model"]
        total = sum(f["size"] for f in items)
        _P._voice_new_job("verifying", "正在校验已安装模型", total)
        if not _P.sense_model_ready():
            raise RuntimeError("SenseVoice 还没装全，先下载")
        for item in items:
            _P._voice_job_set(file=item["name"],
                           step="正在校验 %s" % item["label"])
            path = _P.os.path.join(_P.sense_model_dir(), item["name"])
            if not _P.os.path.isfile(path):
                raise RuntimeError("%s 不存在" % item["name"])
            if not _P._voice_sha_ok(path, item, count=True):
                man = _P._voice_manifest()
                man["verify_error"] = "%s sha256 不符" % item["name"]
                _P.atomic_write(_P.os.path.join(_P.sense_model_dir(), "model.json"),
                             _P.json.dumps(man, ensure_ascii=False, indent=2),
                             mode=0o644)
                raise RuntimeError("%s 校验失败：文件已损坏，删掉重新下载"
                                   % item["label"])
        man = _P._voice_manifest()
        man["verified_at"] = _P.time.strftime("%Y-%m-%d %H:%M:%S")
        man.pop("verify_error", None)
        _P.atomic_write(_P.os.path.join(_P.sense_model_dir(), "model.json"),
                     _P.json.dumps(man, ensure_ascii=False, indent=2), mode=0o644)
        with _P._VOICE_JOB_LOCK:
            _P._VOICE_JOB.update({"state": "done", "step": "校验通过", "pct": 100,
                               "speed": 0, "file": ""})
    except _P._VoiceCancel:
        _P._voice_job_set(state="cancelled", step="校验已取消", speed=0)
    except Exception as exc:           # noqa: BLE001
        _P._voice_job_set(state="error", error=str(exc), step="校验失败", speed=0)
        _P.log("SenseVoice 校验失败：%r" % (exc,))


def voice_models_payload():
    cfg = _P.read_voice_config()
    man = _P._voice_manifest()
    sense_size = _P._voice_dir_mb(_P.VOICE_SENSE_DIR) if _P.os.path.isdir(_P.VOICE_SENSE_DIR) else 0
    runtime_size = 0
    for name in ("sherpa_onnx", "sherpa_onnx.libs"):
        path = _P.os.path.join(_P.VOICE_RUNTIME_DIR, name)
        if _P.os.path.isdir(path):
            runtime_size += _P._voice_dir_mb(path)
    free_mb = 0
    try:
        free_mb = _P.shutil.disk_usage(_P.os.path.dirname(_P.VOICE_STORE)).free / 1024.0 / 1024.0
    except OSError:
        pass
    items = [
        {"id": "vosk", "engine": "vosk", "name": "Vosk 中文小模型",
         "desc": "随包内置，装完即用；准确率一般、不带标点，作为兜底",
         "size_mb": round(_P._voice_dir_mb(_P.VOICE_VOSK_DIR), 0)
         if _P.os.path.isdir(_P.VOICE_VOSK_DIR) else 0,
         "bundled": True, "installed": _P.os.path.isdir(_P.VOICE_VOSK_DIR),
         "verified": True, "verified_at": "", "path": _P.VOICE_VOSK_DIR,
         "download_mb": 0},
        {"id": "sensevoice", "engine": "sensevoice",
         "name": "SenseVoice 多语种（中英日韩粤）",
         "desc": "更准、带标点与数字规范化；模型 239MB + 推理库 14MB，下载后优先使用",
         "size_mb": round(sense_size + runtime_size, 0),
         "download_mb": round(_P.VOICE_SENSE_TOTAL / 1048576.0, 0),
         "bundled": False, "installed": bool(sense_size and _P.sense_model_ready()),
         "verified": bool(_P.sense_model_ready() and man.get("verified_at")),
         "verified_at": man.get("verified_at") or "",
         "verify_error": man.get("verify_error") or "",
         "path": _P.sense_model_dir(), "runtime": _P.os.path.isdir(
             _P.os.path.join(_P.VOICE_RUNTIME_DIR, "sherpa_onnx"))},
    ]
    engine = str(cfg.get("engine") or "auto")
    if engine == "auto":
        if str(cfg.get("http_url") or "").strip():
            effective = "http"
        elif _P.sense_model_ready():
            effective = "sensevoice"
        else:
            effective = "vosk"
    else:
        effective = engine
    return {"ok": True, "items": items, "job": _P._voice_job_pub(),
            "engine": engine, "effective": effective,
            "free_mb": round(free_mb, 0), "root": _P.VOICE_STORE,
            "threads": int(cfg.get("sense_threads") or 3)}


def voice_migrate_legacy():
    """把 1.11 随包带的 SenseVoice 模型搬到新目录，别让老用户重下 239MB。

    1.11 把模型放在 /usr/local/share/fnos-tv/sense-voice（随包），2.4.11 起
    改到 fnos-tv-voice/sense-voice（升级不重铺）。目录搬过去之后，面板会显示
    「已安装 · 待校验」，点一下重新校验就有 sha256 结论；搬不动就留在原地，
    只是需要重新下载。推理库不搬：ASR 服务的 sys.path 两个目录都认。
    """
    old = _P.os.path.join(_P.VOICE_ROOT, "sense-voice")
    if not _P.os.path.isdir(old) or _P.os.path.isdir(_P.VOICE_SENSE_DIR):
        return ""
    if not _P.os.path.isfile(_P.os.path.join(old, "model.int8.onnx")):
        return ""
    try:
        _P.os.makedirs(_P.VOICE_STORE, mode=0o755, exist_ok=True)
        _P.shutil.move(old, _P.VOICE_SENSE_DIR)
        for root, _dirs, files in _P.os.walk(_P.VOICE_SENSE_DIR):
            _P.os.chmod(root, 0o755)
            for name in files:
                _P.os.chmod(_P.os.path.join(root, name), 0o644)
        man = {"model": "sensevoice", "dir": _P.VOICE_SENSE_DIR,
               "migrated_from": old,
               "migrated_at": _P.time.strftime("%Y-%m-%d %H:%M:%S")}
        _P.atomic_write(_P.os.path.join(_P.VOICE_SENSE_DIR, "model.json"),
                     _P.json.dumps(man, ensure_ascii=False, indent=2), mode=0o644)
        _P.log("旧版 SenseVoice 模型已搬到 %s，不用重新下载" % _P.VOICE_SENSE_DIR)
        return _P.VOICE_SENSE_DIR
    except Exception as exc:          # noqa: BLE001 — 搬不动就让用户重下
        _P.log("旧版 SenseVoice 模型搬迁失败（%r），保留在原目录" % (exc,))
        return ""


def voice_model_delete():
    freed = 0.0
    for path in (_P.VOICE_SENSE_DIR, _P.VOICE_MODEL_CACHE,
                 _P.os.path.join(_P.VOICE_RUNTIME_DIR, "sherpa_onnx"),
                 _P.os.path.join(_P.VOICE_RUNTIME_DIR, "sherpa_onnx.libs")):
        if _P.os.path.isdir(path):
            freed += _P._voice_dir_mb(path)
            _P.shutil.rmtree(path, ignore_errors=True)
    for path in _P.glob.glob(_P.os.path.join(_P.VOICE_RUNTIME_DIR,
                                       "sherpa_onnx-*.dist-info")):
        _P.shutil.rmtree(path, ignore_errors=True)
    _P.log("已删除 SenseVoice 模型与推理库（释放 %.0fMB）" % freed)
    return round(freed, 0)


def voice_model_use(engine):
    """把引擎切到目标模型；SenseVoice 未装时明确拒绝，而不是静默回落。"""
    cfg = _P.read_voice_config()
    datas = {"engine": engine}
    if engine == "sensevoice":
        if not _P.sense_model_ready():
            raise ValueError("SenseVoice 还没下载完，先在「语音模型」里点下载")
        datas["sense_model"] = _P.sense_model_dir()
    if engine == "vosk" and not str(cfg.get("vosk_model") or "").strip():
        datas["vosk_model"] = _P.VOICE_VOSK_DIR
    merged = dict(cfg)
    merged.update(datas)
    _P.write_voice_config(merged)
    return engine


def voice_patch(current, data):
    try:
        _P.boost_mic_capture_gain()
    except Exception:
        pass
    patch = {}
    for key in ("engine", "http_url", "http_model", "http_language",
                "response_path", "command", "vosk_model", "sense_model",
                "mock_text", "device", "wake_word", "wake_reply"):
        if key in data:
            patch[key] = str(data[key]).strip()
    for key in ("enabled", "wake_enabled", "aec"):
        if key in data:
            patch[key] = bool(data[key])
    word = str(patch.get("wake_word", current.get("wake_word")) or "").strip()
    if len(word) < 2 or len(word) > 12:
        raise ValueError("唤醒词要 2~12 个字")
    reply = str(patch.get("wake_reply", current.get("wake_reply")) or "").strip()
    if len(reply) > 24:
        raise ValueError("唤醒回应语最多 24 个字")
    engine = str(patch.get("engine", current.get("engine")) or "auto")
    if engine not in ("auto", "http", "command", "vosk", "sensevoice", "mock"):
        raise ValueError("引擎必须是 auto/http/command/vosk/sensevoice/mock")
    url = str(patch.get("http_url", current.get("http_url")) or "").strip()
    if url and not (url.startswith("http://") or url.startswith("https://")):
        raise ValueError("识别服务地址只支持 http/https")
    if engine == "http" and not url:
        raise ValueError("选了 HTTP 引擎，必须填 /v1/audio/transcriptions 地址")
    if engine == "command" and not str(patch.get("command", current.get("command")) or "").strip():
        raise ValueError("选了命令引擎，必须填命令模板（用 {wav} 占位）")
    # Vosk 是兜底：目录留空就直接指向随包内置那份。以前这里非让人手填，
    # 而输入框的 placeholder 还是旧路径，照着填必然加载失败。
    vosk_dir = str(patch.get("vosk_model", current.get("vosk_model")) or "").strip()
    if engine == "vosk" and not vosk_dir:
        if _P.os.path.isdir(_P.VOICE_VOSK_DIR):
            patch["vosk_model"] = _P.VOICE_VOSK_DIR
        else:
            raise ValueError("随包 Vosk 模型缺失，请重新安装本应用")
    if engine == "sensevoice" and not _P.sense_model_ready():
        raise ValueError("SenseVoice 还没下载完：请先到「语音模型」里点下载，"
                         "或者把引擎选回 Vosk")
    nums = {
        "http_timeout": (5, 120), "threshold_db": (-80, 0), "silence_ms": (300, 5000),
        "min_speech_ms": (200, 5000), "max_seconds": (3, 60),
        "no_speech_timeout": (2, 30), "sense_threads": (1, 8),
    }
    for key, (lo, hi) in nums.items():
        if key in data:
            try:
                val = int(float(data[key]))
            except (TypeError, ValueError):
                raise ValueError("%s 必须是数字" % key)
            if not lo <= val <= hi:
                raise ValueError("%s 超出范围 %s..%s" % (key, lo, hi))
            patch[key] = val
    if "http_api_key" in data:
        key_val = str(data["http_api_key"] or "")
        if key_val == "__CLEAR__":
            patch["http_api_key"] = ""
        elif key_val and key_val != "__KEEP__":
            patch["http_api_key"] = key_val
    merged = dict(current)
    merged.update(patch)
    return merged
