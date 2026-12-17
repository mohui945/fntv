# coding: utf-8
"""TV 应用清单、插件、首页布局与语音能力登记路由。

由 panel.py 注入 _P（面板模块代理）；Handler 在 panel_routes.py 中继承本 mixin。
"""

__all__ = ['TVRoutesMixin']

class TVRoutesMixin:
    """TV 应用清单、插件、首页布局与语音能力登记路由。"""

    def _get_tv_apps(self, path=None, query=None, data=None):
        # GET 必须只读：早先这里顺带调 sync_new_apps_into_conf() 改
        # tv_apps.json，于是任意网页一个 <img src=".../api/tv-apps"> 就能
        # 触发一次配置写入（GET 没有 Origin/Content-Type 可卡，拦不住）。
        # 同步改由启动时 + 后台 60 秒循环 + POST 保存时负责，最坏延迟 60 秒。
        # BUG-3 修复：读与补图标持锁拿一致快照；补图标只改内存里的响应数据，
        # 持久化统一由 sync 循环负责（GET 绝不写盘）。
        with _P._TV_APPS_LOCK:
            try:
                with open(_P.TV_APPS_CONF, encoding="utf-8") as fh:
                    data = _P.json.load(fh)
            except (OSError, ValueError):
                data = {"apps": []}
            # 缺图标的条目在这里补齐（应用中心里装的第三方应用）
            fixed_icons = 0
            try:
                fixed_icons = _P.backfill_app_icons(data.get("apps") or [])
            except Exception:
                fixed_icons = 0
        apps = []
        _seen_url = set()
        for a in (data.get("apps") or []):
            if not isinstance(a, dict):
                continue
            key = _P.tv_app_key(a)
            if not key or key in _seen_url:
                continue
            _seen_url.add(key)
            # 不可用的记录照样返回（打 available=false）：面板要能让用户看见
            # 并删掉它。以前这里直接过滤，用户卸了应用，记录在面板里消失了
            # 却还留在文件里，成了既看不见也删不掉的幽灵条目。
            item = dict(a)
            item["available"] = bool(_P.tv_entry_available(a))
            apps.append(item)
        names = {a.get("name") for a in apps}
        # 首页就是用户自己排的那几个，**不按清单顺序补齐**（第 7 项：固定 5 格，
        # 空着的格子由桌面画占位；面板前端自己补空选项）。
        home = [n for n in (data.get("home") or [])
                if isinstance(n, str) and n in names]
        # BUG-3 修复：GET 不再写盘。fixed_icons>0 只说明响应里补了图标，
        # 落盘由 sync 循环（持同一把锁）完成，最坏延迟 60 秒。
        warn = {"needs_nas_login": False, "apps": []}
        try:
            conf_now = _P.read_conf()
            have_cred = bool(str(conf_now.get("nas_user") or "").strip()
                             and conf_now.get("nas_pass"))
            if not have_cred:
                gw = _P.gateway_thirdparty_names()
                hit = [a.get("name") for a in apps
                       if a.get("name") in gw]
                if hit:
                    warn = {"needs_nas_login": True, "apps": hit}
        except Exception:
            pass
        self._json({"ok": True, "apps": apps, "home": home,
                    "warning": warn, "conf_path": _P.TV_APPS_CONF})
        return

    def _get_tv_plugins(self, path=None, query=None, data=None):
        self._json(_P._plugins_state())
        return

    def _get_tv_layout(self, path=None, query=None, data=None):
        # 算不出来也必须回 JSON：前端拿不到 JSON 就永远停在「读取中…」
        # （catch 里以前是空的，真机上就是一直转圈、看不到任何原因）。
        try:
            self._json(_P._layout_state())
        except Exception as exc:                 # noqa: BLE001
            _P.log("布局读取失败：%r" % (exc,))
            self._json({"ok": False, "items": [], "holes": [],
                        "error": "布局读取失败：%s" % (exc,)})
        return

    def _post_tv_plugins_upload(self, path=None, query=None, data=None):
        # 同样必须放在 _body() 之前：插件包是 zip，先按 JSON 解会把
        # 请求体整个吞掉（现象就是「没收到文件」）。
        if _P.tv_plugin is None:
            self._json({"ok": False, "error": "插件模块未加载"}, 503)
            return
        sandbox = _P.plugin_sandbox_status()
        if not sandbox["ok"]:
            # 装完默认是启用状态，而宿主不会直跑，等于装了个永远不会出现的
            # 磁贴。直接拒绝，并把原因说清楚。
            self._json({"ok": False, "sandbox": False,
                        "error": "这台机器不支持插件隔离，插件无法安装：%s"
                                 % sandbox["reason"]}, 409)
            return
        raw = self._raw_body(_P.PLUGIN_UPLOAD_MAX)
        if not raw:
            self._json({"ok": False, "error": "没收到文件或超过 16MB"}, 400)
            return
        # 一个插件就是一个 .py 文件（用户 2026-12-10 定的）：正文里
        # PLUGIN = {...} 当清单，面板静态解析后落成 main.py。老 zip 包
        # 仍然认（开头是 PK\x03\x04 就走打包安装那条路），别把已经发出去
        # 的 .fntvp 作废。
        is_zip = raw[:4] == b"PK\x03\x04"
        if not is_zip and _P.tv_plugin is not None:
            got, errs = _P.tv_plugin.install_source(raw)
            _P.log("插件上传安装（单文件）：%d 字节 %s" % (
                len(raw), "ok" if got else ("失败：" + "；".join(errs or []))))
            if got is None:
                self._json({"ok": False,
                            "error": "；".join(errs or ["安装失败"])}, 400)
                return
            try:
                with _P._TV_APPS_LOCK:
                    _P.sync_new_apps_into_conf()
            except Exception as exc:            # noqa: BLE001
                _P.log("插件安装后同步清单失败：" + repr(exc))
            self._json({"ok": True,
                        "output": "%s %s 已装" % (got["manifest"]["name"],
                                                  got["manifest"]["version"]),
                        "state": _P._plugins_state()})
            return
        tmp = ""
        rc = 1
        out = ""
        try:
            fd, tmp = _P.tempfile.mkstemp(prefix="fntvp-", suffix=".fntvp")
            with _P.os.fdopen(fd, "wb") as fh:
                fh.write(raw)
            rc, out = _P._plugin_cli("install", tmp, timeout=180)
        finally:
            if tmp and _P.os.path.exists(tmp):
                try:
                    _P.os.unlink(tmp)
                except OSError:
                    pass
        _P.log("插件上传安装：%d 字节 rc=%s %s" % (len(raw), rc, out[-200:]))
        if rc != 0:
            self._json({"ok": False,
                        "error": (out or "安装失败")[-400:]}, 400)
            return
        try:
            with _P._TV_APPS_LOCK:
                _P.sync_new_apps_into_conf()
        except Exception as exc:                # noqa: BLE001
            _P.log("插件安装后同步清单失败：" + repr(exc))
        self._json({"ok": True, "output": out[-400:],
                    "state": _P._plugins_state()})
        return

    def _post_app_start(self, path=None, query=None, data=None):
        # 本机反代（光鸭云盘 8767）专用：磁贴点开时上游应用没在跑，由面板
        # （root）代它去应用中心启动。只允许本机回环 + 已安装包名。
        pkg = str(data.get("pkg") or "").strip()
        # 审计 FNTV-07：以前只禁 "/"，而 pkg=".." 能过
        # isdir("/var/apps/..")（真机 /var 是目录）。包名按应用中心的
        # 规则收紧，再核一次 realpath 是不是真在 /var/apps 下。
        app_root = "/var/apps"
        target = _P.os.path.join(app_root, pkg) if pkg else ""
        if (not pkg or not _P.APP_PKG_RE.match(pkg) or ".." in pkg
                or not _P.os.path.isdir(target)
                or _P.os.path.realpath(target) != target):
            self._json({"ok": False, "error": "应用未安装：%s" % (pkg or "空")}, 404)
            return
        res = _P.app_start_pkg(pkg)
        _P.log("按电视端请求启动应用 %s：rc=%s，状态=%s"
            % (pkg, res.get("rc"), res.get("state")))
        self._json({"ok": bool(res.get("ok")), "pkg": pkg,
                    "state": res.get("state") or "",
                    "error": "" if res.get("ok") else res.get("error") or ""})
        return

    def _post_tv_apps(self, path=None, query=None, data=None):
        apps = data.get("apps")
        if not isinstance(apps, list):
            self._json({"ok": False, "error": "apps 必须是数组"}, 400)
            return
        prev_apps = []
        try:
            with open(_P.TV_APPS_CONF, encoding="utf-8") as fh:
                prev_apps = _P.json.load(fh).get("apps") or []
        except (OSError, ValueError, AttributeError):
            prev_apps = []
        clean = _P.normalize_tv_app_entries(apps, prev_apps)
        if not clean:
            self._json({"ok": False, "error": "至少保留一个应用"}, 400)
            return
        # 首页固定 5 格：只认名字，且必须在清单里
        names = {a["name"] for a in clean}
        home = data.get("home")
        if not isinstance(home, list):
            home = []
        home_clean = []
        for name in home:
            if isinstance(name, str) and name in names and name not in home_clean:
                home_clean.append(name)
            if len(home_clean) >= _P.MAX_HOME_SLOTS:
                break
        try:
            # 必须原子写 + 与 sync 循环互斥（BUG-3）。走 _tv_apps_write 而不是
            # 这里手搓 payload：它会把 slim_migrated 原样带回去。以前这里单独
            # 写一份没有该标记的 JSON，于是用户加完应用、下一次启动又被当成
            # 「老清单没收敛」整份清回三个默认项（第 9 项踩的坑）。
            with _P._TV_APPS_LOCK:
                ok = _P._tv_apps_write(home_clean, clean)
            if not ok:
                raise OSError("写入 %s 失败" % _P.TV_APPS_CONF)
        except OSError as exc:
            self._json({"ok": False, "error": "写入失败：%s" % exc}, 500)
            return
        # 配置立即生效：TV 会话里的启动器每次打开应用都重新读文件？不——
        # 启动器只在启动时读一次，改完需重启 TV 会话（面板提示用户）。
        self._json({"ok": True, "count": len(clean),
                    "note": "已保存，电视桌面会自动刷新（约 3 秒内）"})

    def _post_tv_plugins(self, path=None, query=None, data=None):
        # 插件开关 / 卸载。安装走 /api/tv-plugins/upload（收二进制），
        # 两个接口都只调 CLI，面板自己不碰插件目录。
        if _P.tv_plugin is None:
            self._json({"ok": False, "error": "插件模块未加载：%s"
                        % (_P.PLUGIN_IMPORT_ERROR or "未知")}, 503)
            return
        action = str(data.get("action") or "").strip().lower()
        pid = str(data.get("id") or "").strip()
        if action not in ("enable", "disable", "uninstall", "reload"):
            self._json({"ok": False, "error": "未知操作：%s" % action}, 400)
            return
        if action != "reload" and not _P.tv_plugin.PLUGIN_ID_RE.match(pid):
            self._json({"ok": False, "error": "插件 id 不合法"}, 400)
            return
        if action == "reload":
            # 启动器 3 秒轮询 tv_apps.json，这里只需把插件重新并进清单
            try:
                with _P._TV_APPS_LOCK:
                    _P.sync_new_apps_into_conf()
            except Exception as exc:            # noqa: BLE001
                _P.log("插件重载同步失败：" + repr(exc))
            self._json({"ok": True, "state": _P._plugins_state()})
            return
        if action == "uninstall" and pid in _P.BUILTIN_PLUGIN_IDS:
            # 源码在包里，卸载下次升级就被补回来。前端已不显示按钮，
            # 这里再挡一道，免得写脚本的人自己撞上「删不掉」的怪现象。
            self._json({"ok": False, "error": "%s 是内置插件，只能停用，不能卸载" % pid}, 400)
            return
        if action == "enable":
            # 2.7.83：没有沙箱就不许启用。启用了也起不来（宿主拒绝直跑），
            # 只会在电视上留一个「已启用但永远不出现」的磁贴。
            sandbox = _P.plugin_sandbox_status()
            if not sandbox["ok"]:
                self._json({"ok": False, "sandbox": False,
                            "error": "这台机器不支持插件隔离，插件无法启用：%s"
                                     % sandbox["reason"]}, 409)
                return
        rc, out = _P._plugin_cli(action, pid)
        _P.log("插件 %s %s：rc=%s %s" % (action, pid, rc, out[-200:]))
        if rc != 0:
            self._json({"ok": False, "error": (out or "操作失败")[-300:]}, 500)
            return
        # 装卸完立刻对齐清单，不用等 60 秒的同步循环
        try:
            with _P._TV_APPS_LOCK:
                _P._drop_plugin_from_conf(pid)
                _P.sync_new_apps_into_conf()
        except Exception as exc:                # noqa: BLE001
            _P.log("插件变更后同步清单失败：" + repr(exc))
        self._json({"ok": True, "state": _P._plugins_state()})

    def _post_tv_layout(self, path=None, query=None, data=None):
        # 拖动落位：只收一个 key + [列, 行]，服务端统一校验出界/重叠。
        # 前端自己也挡一道，但真相以这里为准——面板是唯一写盘的人。
        # reset=true：一次清掉所有钉位，回到默认排法。
        if data.get("reset"):
            ok, why, n = _P._layout_reset()
            if not ok:
                self._json({"ok": False, "error": why,
                            "state": _P._layout_state()}, 400)
                return
            self._json({"ok": True, "cleared": n,
                        "state": _P._layout_state()})
            return
        ok, why = _P._layout_move(data.get("key"), data.get("pos"))
        if not ok:
            self._json({"ok": False, "error": why,
                        "state": _P._layout_state()}, 400)
            return
        self._json({"ok": True, "state": _P._layout_state()})
        # 这里必须 return：没有它，请求会继续掉进下面那段「手动选档」残留代码，
        # 用同一个 body 再回一次响应（data 里没有 mode，白白报一次错）。
        # 选档本身走 /api/display（见上方独立分支），这段是历史遗留、已删。
        return

    def _post_tv_voice(self, path=None, query=None, data=None):
        # 应用安装/升级时登记自己的语音能力（fnos-tv-voice-register 调这里）。
        # 只认「清单里已有的磁贴」：没加进桌面的应用登记了也不会被用到，
        # 直接报清楚，省得应用作者以为登记成功了。
        if _P.voice_registry is None:
            self._json({"ok": False, "error": "语音声明模块未加载：%s"
                        % (_P.VOICE_REG_IMPORT_ERROR or "未知原因")}, 503)
            return
        action = str(data.get("action") or "").strip().lower()
        with _P._TV_APPS_LOCK:
            try:
                with open(_P.TV_APPS_CONF, encoding="utf-8") as fh:
                    conf_now = _P.json.load(fh)
            except (OSError, ValueError):
                conf_now = {"apps": [], "home": []}
        apps_now = conf_now.get("apps") or []
        if action == "list":
            items = []
            for app in apps_now:
                if not isinstance(app, dict):
                    continue
                decl = app.get("voice")
                items.append({"name": app.get("name"),
                              "voice": decl if isinstance(decl, dict) else None,
                              "summary": _P.voice_registry.describe(app)})
            self._json({"ok": True, "apps": items})
            return
        if action not in ("register", "unregister"):
            self._json({"ok": False,
                        "error": "action 只能是 register / unregister / list"}, 400)
            return
        name = str(data.get("name") or "").strip()
        cmd_sub = str(data.get("cmd") or "").strip()
        if not (name or cmd_sub):
            self._json({"ok": False, "error": "name 或 cmd 至少给一个"}, 400)
            return
        hit = None
        if name:
            for app in apps_now:
                if isinstance(app, dict) and str(app.get("name") or "").strip() == name:
                    hit = app
                    break
        if hit is None and cmd_sub:
            # 磁贴名可能被用户改过（「红果TV」→「红果短剧 TV」），按启动命令
            # 再找一遍：应用作者只需要知道自己装的是什么命令。
            for app in apps_now:
                if not isinstance(app, dict):
                    continue
                hay = "%s %s" % (app.get("cmd") or "", app.get("url") or "")
                if cmd_sub in hay:
                    hit = app
                    break
        if hit is None:
            self._json({"ok": False,
                        "error": "清单里没有「%s」这块磁贴，先在面板里添加这个应用"
                                 % (name or cmd_sub)}, 404)
            return
        name = str(hit.get("name") or "")
        decl = None
        if action == "register":
            decl = _P.voice_registry.normalize_voice(data.get("voice"), name)
            if not decl:
                self._json({"ok": False, "error":
                            "声明里没有可用的内容：至少要 keywords/kinds，"
                            "以及 search 的 args/socket/http 之一"}, 400)
                return
            hit["voice"] = decl
        else:
            hit.pop("voice", None)
        try:
            with _P._TV_APPS_LOCK:
                ok = _P._tv_apps_write(conf_now.get("home") or [], apps_now)
            if not ok:
                raise OSError("写入失败")
        except OSError as exc:
            self._json({"ok": False, "error": "写入失败：%s" % exc}, 500)
            return
        _P.log("语音能力%s：%s%s" % ("登记" if decl else "撤销", name,
                                  ("（%s）" % _P.voice_registry.describe(hit)) if decl else ""))
        self._json({"ok": True, "name": name, "voice": decl,
                    "summary": _P.voice_registry.describe(hit) if decl else "",
                    "note": "电视桌面 3 秒内按新声明生效"})
