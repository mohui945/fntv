# coding: utf-8
"""panel_voice: panel.py 按职责拆出的部分。

函数的全局名一律经 _P（由 panel.py 注入的本实例模块）解析，
这样单元测试用 importlib 多次加载 panel.py 时，各实例互不串台；
测试对 panel.<name> 的 monkeypatch 也仍然生效。
"""

__all__ = ['voice_conf_path', 'read_voice_config', 'write_voice_config', 'voice_public_config', 'sense_model_dir', 'sense_model_ready', 'vosk_assets_ready', 'ensure_vosk_assets', '_ensure_vosk_links', '_voice_extract_model_zip', '_voice_vosk_job', '_voice_dir_mb', '_voice_manifest', '_vosk_manifest', '_voice_job_pub', '_voice_job_set', '_voice_job_bytes', '_voice_new_job', '_voice_check_stop', '_voice_http', '_voice_fetch_span', '_voice_fetch_file', '_voice_sha_ok', '_voice_extract_wheel', '_voice_install_sense', '_voice_download_job', '_voice_verify_job', 'voice_models_payload', 'voice_migrate_legacy', 'voice_model_delete', 'voice_model_use', 'voice_set_keep_warm', 'voice_patch']

def voice_conf_path():
    """语音配置的权威路径：面板用户可写、桌面用户按属组 0640 可读。

    2.7.119 起从桌面用户家目录（0700/0600，面板以 fnos-desktop 运行后
    读写都 EACCES）迁到 fntv_contracts.paths.SHARED_VOICE；旧家目录和
    /usr/local/share 镜像只作为升级前/迁移失败时的只读回退。
    """
    return _P.C_PATHS.SHARED_VOICE


def _voice_legacy_paths():
    out = []
    try:
        conf = _P.read_conf()
        user = conf.get("user") or _P.detect_user()
        home = _P.user_home(user)
        if home:
            out.append(_P.os.path.join(home, ".config", "fnos-desktop",
                                       "voice.json"))
    except Exception:                 # noqa: BLE001 — 兼容回退不能挡住读取
        pass
    out.append("/usr/local/share/fnos-tv/voice.json")
    return out


def _read_voice_file(path):
    try:
        text = _P.safe_paths.read_file(path, max_bytes=256 * 1024)
    except (OSError, ValueError, _P.safe_paths.UnsafePath):
        return None
    try:
        loaded = _P.json.loads(text)
    except ValueError:
        return None
    return loaded if isinstance(loaded, dict) else None


def read_voice_config():
    data = dict(_P.VOICE_DEFAULTS)
    seen = set()
    for path in [_P.voice_conf_path()] + _voice_legacy_paths():
        if not path or path in seen:
            continue
        seen.add(path)
        loaded = _read_voice_file(path)
        if loaded is None:
            continue
        data.update({k: v for k, v in loaded.items() if k in _P.VOICE_KEYS})
        break
    return data


def _voice_desktop_gid():
    """桌面用户的主组 gid（fnOS 上是 Users），用于 shared 文件 0640。"""
    try:
        conf = _P.read_conf()
        user = conf.get("user") or _P.detect_user()
        home = _P.user_home(user)
        if home:
            return _P.os.stat(home).st_gid
    except Exception:                 # noqa: BLE001
        pass
    return None


def _write_voice_conf_root(clean):
    """root 侧写入权威共享配置：属主面板用户、属组桌面用户、0640。"""
    path = _P.voice_conf_path()
    if not path:
        raise OSError("语音配置路径不可用")
    uid = gid = None
    try:
        uid = _P.pwd.getpwnam(_P.BUNDLE_USER).pw_uid
    except KeyError:
        pass
    gid = _voice_desktop_gid()
    try:
        _P.safe_paths.write_file(
            path, _P.json.dumps(clean, ensure_ascii=False, indent=2) + "\n",
            mode=0o640, uid=uid, gid=gid, dir_mode=0o755, log=_P.log)
    except _P.safe_paths.UnsafePath as exc:
        raise OSError("语音配置目录不安全，已拒绝写入：%s" % exc)
    except OSError as exc:
        raise OSError("语音配置写入失败：%r" % (exc,))


def _voice_helper_error(out):
    text = (out or "").strip()
    try:
        obj = _P.json.loads(text)
        if isinstance(obj, dict):
            return str(obj.get("error") or obj.get("message") or "").strip()
    except ValueError:
        pass
    return text[:240]


def write_voice_config(data):
    clean = dict(_P.VOICE_DEFAULTS)
    clean.update({k: data[k] for k in _P.VOICE_KEYS if k in data})
    if _P.am_root() or _P.PACKAGE_MODE:
        _write_voice_conf_root(clean)
        return clean
    # 面板以 fnos-desktop 运行，shared 目录与桌面用户家目录都不归它；
    # 固定把配置投递到 /run/fntv/voice.json，由特权 helper 以 root 落到
    # canonical 路径并校正属主/属组（避免 0640 属组继承错导致桌面读不到）。
    try:
        body = _P.json.dumps(clean, ensure_ascii=False)
        if not _P.spool_write("voice.json", body):
            raise OSError("投递文件写入失败")
        rc, out = _P.helper("voice-config", timeout=30)
    except OSError as exc:
        raise OSError("语音配置写入失败：%s" % (exc,))
    if rc != 0:
        err = _voice_helper_error(out)
        raise OSError("语音配置写入失败：%s"
                      % (err or ("特权服务返回 %s" % rc)))
    return clean


def voice_public_config(data):
    out = {k: data.get(k, _P.VOICE_DEFAULTS[k]) for k in _P.VOICE_KEYS}
    out["api_key_set"] = bool(str(data.get("http_api_key") or ""))
    out["http_api_key"] = ""      # 永远不回传 Key，只告诉页面存没存
    out["sense_ready"] = bool(_P.sense_model_ready())
    out["vosk_ready"] = bool(_P.vosk_assets_ready())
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


def _vosk_manifest():
    try:
        with open(_P.VOSK_MANIFEST, encoding="utf-8") as fh:
            data = _P.json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def vosk_assets_ready():
    """Vosk 模型与 libvosk.so 都在 fnos-tv-voice 才算可用。

    仓库里不再放模型和 .so；安装完成后后台下载到 VOICE_STORE，再软链回
    /usr/local/share/fnos-tv 的标准路径。只查目录不够——上次踩过「模型下完、
    libvosk.so 没解压」，按语音键照样 ImportError。
    """
    model = _P.VOICE_VOSK_STORE_DIR
    if not _P.os.path.isfile(_P.os.path.join(model, "am", "final.mdl")):
        return False
    lib = _P.os.path.join(_P.VOICE_STORE, "voice-py", "vosk", "libvosk.so")
    return _P.os.path.isfile(lib)


def _migrate_legacy_vosk():
    """老版本随包的模型/推理库留在 fnos-tv，搬到持久目录，避免升级重下 94MB。"""
    old_model = _P.VOICE_VOSK_DIR
    if (_P.os.path.isdir(_P.VOICE_VOSK_STORE_DIR) is False
            and _P.os.path.isdir(old_model)
            and not _P.os.path.islink(old_model)):
        try:
            _P.shutil.move(old_model, _P.VOICE_VOSK_STORE_DIR)
            _P.log("旧版 Vosk 模型已搬到 %s" % _P.VOICE_VOSK_STORE_DIR)
        except Exception as exc:                # noqa: BLE001
            _P.log("旧版 Vosk 模型搬迁失败：%r" % (exc,))
    old_py = _P.os.path.join(_P.VOICE_ROOT, "voice-py", "vosk")
    dst_py = _P.os.path.join(_P.VOICE_STORE, "voice-py", "vosk")
    if (_P.os.path.isdir(dst_py) is False and _P.os.path.isdir(old_py)
            and not _P.os.path.islink(old_py)):
        try:
            _P.os.makedirs(_P.os.path.dirname(dst_py), exist_ok=True)
            _P.shutil.move(old_py, dst_py)
            _P.log("旧版 libvosk.so 已搬到 %s" % dst_py)
        except Exception as exc:                # noqa: BLE001
            _P.log("旧版 libvosk.so 搬迁失败：%r" % (exc,))


def _ensure_vosk_links():
    """把持久目录软链回三个语音进程认的标准路径（幂等）。"""
    if not _P.os.path.isdir(_P.VOICE_VOSK_STORE_DIR):
        return False
    _P.os.makedirs(_P.VOICE_ROOT, mode=0o755, exist_ok=True)
    dst = _P.VOICE_VOSK_DIR
    src = _P.VOICE_VOSK_STORE_DIR
    try:
        if _P.os.path.islink(dst):
            if _P.os.path.realpath(dst) != _P.os.path.realpath(src):
                _P.os.unlink(dst)
                _P.os.symlink(src, dst)
        else:
            if _P.os.path.isdir(dst):
                _P.shutil.rmtree(dst, ignore_errors=True)
            _P.os.symlink(src, dst)
    except OSError as exc:
        _P.log("Vosk 模型软链失败：%r" % (exc,))
        return False
    py_dir = _P.os.path.join(_P.VOICE_ROOT, "voice-py")
    _P.os.makedirs(py_dir, mode=0o755, exist_ok=True)
    dst_py = _P.os.path.join(py_dir, "vosk")
    src_py = _P.os.path.join(_P.VOICE_STORE, "voice-py", "vosk")
    try:
        if _P.os.path.islink(dst_py):
            if _P.os.path.realpath(dst_py) == _P.os.path.realpath(src_py):
                return True
            _P.os.unlink(dst_py)
        elif _P.os.path.isdir(dst_py):
            _P.shutil.rmtree(dst_py, ignore_errors=True)
        _P.os.symlink(src_py, dst_py)
    except OSError as exc:
        _P.log("libvosk 软链失败：%r" % (exc,))
        return False
    return True


def _voice_extract_model_zip(path, dest):
    """解压 Vosk 模型 zip；只认固定顶层目录，挡掉 ../ 与绝对路径。"""
    prefix = "vosk-model-small-cn-0.22/"
    tmp = dest + ".tmp"
    _P.shutil.rmtree(tmp, ignore_errors=True)
    _P.os.makedirs(tmp, mode=0o755, exist_ok=True)
    with _P.zipfile.ZipFile(path) as zf:
        for info in zf.infolist():
            name = info.filename
            if not name.startswith(prefix):
                continue
            rel = name[len(prefix):]
            if not rel or rel.startswith("/") or ".." in rel.split("/"):
                continue
            if rel.endswith(".DS_Store"):
                continue
            target = _P.os.path.join(tmp, rel)
            _P.os.makedirs(_P.os.path.dirname(target), exist_ok=True)
            if info.is_dir():
                continue
            with zf.open(info) as src, open(target, "wb") as out:
                _P.shutil.copyfileobj(src, out, 1024 * 1024)
    if not _P.os.path.isfile(_P.os.path.join(tmp, "am", "final.mdl")):
        _P.shutil.rmtree(tmp, ignore_errors=True)
        raise RuntimeError("Vosk 模型 zip 解压后缺少 am/final.mdl")
    for root, _dirs, files in _P.os.walk(tmp):
        _P.os.chmod(root, 0o755)
        for name in files:
            _P.os.chmod(_P.os.path.join(root, name), 0o644)
    _P.shutil.rmtree(dest, ignore_errors=True)
    _P.os.replace(tmp, dest)


def ensure_vosk_assets(force=False):
    """下载并安装 Vosk 模型 + libvosk.so（root）。已就绪时只补软链。

    返回 True=可用，False=已有任务在跑。下载与解压任何一步失败都抛异常，
    调用方（安装后的后台任务 / 面板线程）把错误写进日志，不影响桌面启动。
    """
    _migrate_legacy_vosk()
    if vosk_assets_ready() and not force:
        _ensure_vosk_links()
        return True
    if (not _P.am_root()) and (not _P.PACKAGE_MODE):
        raise RuntimeError("Vosk 模型要写到 /usr/local/share，必须由 root 安装任务执行")
    _P.os.makedirs(_P.VOICE_MODEL_CACHE, mode=0o755, exist_ok=True)
    import fcntl
    lock_path = _P.os.path.join(_P.VOICE_STORE, ".vosk.lock")
    _P.os.makedirs(_P.VOICE_STORE, mode=0o755, exist_ok=True)
    with open(lock_path, "w") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        if vosk_assets_ready() and not force:
            _ensure_vosk_links()
            return True
        _P._voice_new_job("vosk", "准备下载 Vosk 模型", _P.VOICE_VOSK_TOTAL)
        try:
            for item in _P.VOICE_VOSK_FILES:
                _P._voice_check_stop()
                _P._voice_job_set(
                    file=item["name"],
                    step="正在下载 %s（%.0fMB）"
                         % (item["label"], item["size"] / 1048576.0))
                _P._voice_fetch_file(item)
                path = _P.os.path.join(_P.VOICE_MODEL_CACHE, item["name"])
                if not _P._voice_sha_ok(path, item):
                    for suffix in ("", ".part0", ".part1", ".part2", ".part3"):
                        try:
                            _P.os.unlink(path + suffix)
                        except OSError:
                            pass
                    raise RuntimeError("%s 校验失败（sha256 不符），已删除重下"
                                       % item["label"])
            _P._voice_check_stop()
            _P._voice_job_set(state="installing", step="正在解压 Vosk 模型", pct=99)
            model_zip = _P.os.path.join(_P.VOICE_MODEL_CACHE, _P.VOICE_VOSK_FILES[0]["name"])
            wheel = _P.os.path.join(_P.VOICE_MODEL_CACHE, _P.VOICE_VOSK_FILES[1]["name"])
            _P.os.makedirs(_P.VOICE_STORE, mode=0o755, exist_ok=True)
            _voice_extract_model_zip(model_zip, _P.VOICE_VOSK_STORE_DIR)
            _P._voice_extract_wheel(wheel, _P.VOICE_RUNTIME_DIR)
            for name in ("libvosk.so",):
                p = _P.os.path.join(_P.VOICE_STORE, "voice-py", "vosk", name)
                if _P.os.path.isfile(p):
                    _P.os.chmod(p, 0o755)
            if not vosk_assets_ready():
                raise RuntimeError("解压完成但 libvosk.so 不存在")
            _ensure_vosk_links()
            manifest = {
                "model": "vosk",
                "dir": _P.VOICE_VOSK_STORE_DIR,
                "files": {i["name"]: i["sha256"] for i in _P.VOICE_VOSK_FILES},
                "installed_at": _P.time.strftime("%Y-%m-%d %H:%M:%S"),
                "verified_at": _P.time.strftime("%Y-%m-%d %H:%M:%S"),
                "source": "hf-mirror.com / pypi.org",
            }
            _P.atomic_write(_P.VOSK_MANIFEST,
                            _P.json.dumps(manifest, ensure_ascii=False, indent=2),
                            mode=0o644)
            for item in _P.VOICE_VOSK_FILES:
                try:
                    _P.os.unlink(_P.os.path.join(_P.VOICE_MODEL_CACHE, item["name"]))
                except OSError:
                    pass
            with _P._VOICE_JOB_LOCK:
                _P._VOICE_JOB.update({"state": "done", "step": "Vosk 下载完成，校验通过",
                                   "pct": 100, "speed": 0, "file": ""})
            _P.log("Vosk 模型已下载并通过校验：%s" % _P.VOICE_VOSK_STORE_DIR)
            return True
        except _P._VoiceCancel:
            _P._voice_job_set(state="cancelled", step="已取消", speed=0)
            raise
        except Exception as exc:                # noqa: BLE001
            _P._voice_job_set(state="error", error=str(exc), step="下载失败", speed=0)
            raise


def _voice_vosk_job():
    try:
        ensure_vosk_assets()
    except _P._VoiceCancel:
        _P.log("Vosk 下载已取消")
    except Exception as exc:                    # noqa: BLE001 — 状态要回给页面
        _P.log("Vosk 下载失败：%r" % (exc,))


def _voice_proc_rss_mb(marker):
    """按 cmdline 找本机常驻语音进程，返回 (是否存在, 进程总 RSS MB)。"""
    import os
    total = 0
    found = False
    try:
        pids = os.listdir("/proc")
        page = os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError):
        return False, 0
    for name in pids:
        if not name.isdigit():
            continue
        try:
            with open("/proc/%s/cmdline" % name, "rb") as fh:
                cmd = fh.read().decode("utf-8", "ignore")
            if marker not in cmd:
                continue
            found = True
            with open("/proc/%s/statm" % name, encoding="ascii") as fh:
                rss = int(fh.read().split()[1])
            total += rss * page
        except (OSError, ValueError, IndexError):
            continue
    return found, int(round(total / 1048576.0))


def _voice_asr_control(req, timeout=0.6):
    """给常驻识别服务发控制命令（unload/warm），失败静默，不影响面板。"""
    import json
    import os
    import socket
    import tempfile
    path = os.path.join(tempfile.gettempdir(),
                        "fnos-tv-asr-%d.sock" % os.getuid())
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(path)
            s.sendall((json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8"))
            line = s.makefile("rb").readline()
        reply = json.loads(line.decode("utf-8", "ignore") or "{}")
        return bool(isinstance(reply, dict) and reply.get("ok"))
    except Exception:               # noqa: BLE001 — 服务没起时面板照常显示
        return False


def _voice_runtime_state():
    """探测常驻识别服务当前在内存里加载了哪些模型，以及唤醒词进程占用。"""
    import json
    import os
    import socket
    import tempfile
    state = {"asr_running": False, "asr_loaded": [],
             "asr_rss_mb": 0, "wake_running": False, "wake_rss_mb": 0}
    sock_path = os.path.join(tempfile.gettempdir(),
                             "fnos-tv-asr-%d.sock" % os.getuid())
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(0.3)
        try:
            s.connect(sock_path)
            s.sendall(b'{"t":"ping"}\n')
            line = s.makefile("rb").readline()
        finally:
            s.close()
        data = json.loads(line.decode("utf-8", "ignore"))
        if isinstance(data, dict) and data.get("ok"):
            state["asr_running"] = True
            loaded = []
            for m in data.get("models") or []:
                if isinstance(m, (list, tuple)) and m:
                    loaded.append(str(m[0]))
            state["asr_loaded"] = sorted(set(loaded))
    except Exception:               # noqa: BLE001 — 服务没起时面板照常显示
        pass
    found, rss = _voice_proc_rss_mb("fnos-tv-asr-server.py")
    if found:
        state["asr_running"] = True
        state["asr_rss_mb"] = rss
    found, rss = _voice_proc_rss_mb("fnos-tv-wake-word.py")
    state["wake_running"] = found
    state["wake_rss_mb"] = rss
    return state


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
    vosk_ready = bool(_P.vosk_assets_ready())
    vosk_size = _P._voice_dir_mb(_P.VOICE_VOSK_STORE_DIR) if _P.os.path.isdir(
        _P.VOICE_VOSK_STORE_DIR) else 0
    vman = _P._vosk_manifest()
    items = [
        {"id": "vosk", "engine": "vosk", "name": "Vosk 中文模型",
         "desc": "只用于唤醒词监听（约 52MB，安装后自动下载）；"
                 "也可显式切到它做排障，但 J3455 上单句约 7 秒，"
                 "不再作为语音指令兜底",
         "size_mb": round(vosk_size, 0),
         "download_mb": round(_P.VOICE_VOSK_TOTAL / 1048576.0, 0),
         "bundled": False, "installed": vosk_ready,
         "verified": bool(vosk_ready and vman.get("verified_at")),
         "verified_at": vman.get("verified_at") or "",
         "path": _P.VOICE_VOSK_STORE_DIR},
        {"id": "sensevoice", "engine": "sensevoice",
         "name": "SenseVoice 多语种",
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
        elif str(cfg.get("command") or "").strip():
            effective = "command"
        elif str(cfg.get("mock_text") or "").strip():
            effective = "mock"
        else:
            effective = "none"
    else:
        effective = engine
    rt = _voice_runtime_state()
    loaded_asr = set(rt["asr_loaded"])
    wake_on = bool(rt["wake_running"] and cfg.get("wake_enabled", True))
    vosk_in_asr = "vosk" in loaded_asr
    sense_in_asr = "sensevoice" in loaded_asr
    # 没有可用麦克风时唤醒进程只等设备、不加载 Vosk（RSS 约 12MB）；
    # 不能只凭 wake 进程在运行就标成常驻，按实际模型占用判断是否已加载。
    wake_vosk = bool(wake_on and vosk_ready and rt["wake_rss_mb"] >= 80)
    vosk_resident = bool(vosk_in_asr or wake_vosk)
    vosk_mb = (rt["asr_rss_mb"] if vosk_in_asr else 0) + (
        rt["wake_rss_mb"] if wake_vosk else 0)
    items[0].update({
        "in_use": effective == "vosk",
        "resident": vosk_resident,
        "resident_mb": int(vosk_mb) if vosk_resident else 0,
        "resident_by": "wake" if wake_vosk else (
            "asr" if vosk_in_asr else ""),
    })
    items[1].update({
        "in_use": effective == "sensevoice",
        "resident": sense_in_asr,
        "resident_mb": int(rt["asr_rss_mb"]) if sense_in_asr else 0,
        "resident_by": "asr" if sense_in_asr else "",
    })
    return {"ok": True, "items": items, "job": _P._voice_job_pub(),
            "engine": engine, "effective": effective,
            "runtime": rt,
            "keep_warm": bool(cfg.get("asr_keep_warm", False)),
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
    if engine == "vosk":
        if not _P.vosk_assets_ready():
            raise ValueError("Vosk 还没下载完，等安装后自动下载完成再切；"
                             "语音指令建议用 SenseVoice")
        # 固定写持久目录，避免 fnos-tv 随包目录重建后软链丢失导致唤醒/识别找不到模型
        datas["vosk_model"] = _P.VOICE_VOSK_STORE_DIR
    merged = dict(cfg)
    merged.update(datas)
    _P.write_voice_config(merged)
    # 切引擎时让识别服务立刻丢掉旧模型；常驻模式再后台预热新引擎。
    _voice_asr_control({"t": "unload"})
    if bool(merged.get("asr_keep_warm", False)):
        _voice_asr_control({"t": "warm"}, timeout=20)
    return engine


def voice_set_keep_warm(keep):
    """切换识别模型内存模式：True=常驻内存，False=按需加载（录音前预热、空闲释放）。"""
    keep = bool(keep)
    cfg = _P.read_voice_config()
    cfg["asr_keep_warm"] = keep
    _P.write_voice_config(cfg)
    if keep:
        _voice_asr_control({"t": "warm"}, timeout=20)
    else:
        _voice_asr_control({"t": "unload"})
    return keep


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
    # Vosk 只给唤醒词/显式排障：目录留空就指向自动下载后的标准路径。
    # 不再说「随包内置」——2.7.90 起模型不随包，这个错误提示会误导。
    vosk_dir = str(patch.get("vosk_model", current.get("vosk_model")) or "").strip()
    if engine == "vosk" and (not vosk_dir or not _P.os.path.isdir(vosk_dir)):
        if _P.vosk_assets_ready():
            patch["vosk_model"] = _P.VOICE_VOSK_STORE_DIR
        else:
            raise ValueError("Vosk 模型还没下载完：等安装后的后台下载完成，"
                             "或改用 SenseVoice")
    if engine == "sensevoice" and not _P.sense_model_ready():
        raise ValueError("SenseVoice 还没下载完：请先到「语音模型」里点下载")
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
