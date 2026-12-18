"""AI 助手：走用户自己的 OpenAI 兼容接口。

为什么不带官方 CLI 了
--------------------
1.11 的 AI 助手是让面板起子进程调本机的「豆包 CLI」：登录态挂在 root 家目录、
换台机器要 SSH 进去扫码，而且 CLI 的权限档是 always_allow —— 等于把「能执行
命令」的能力挂在了电视遥控器的语音入口上。精简版不要这套：面板只发一次
HTTP 请求，不装什么、不提权、不碰凭据。

接哪家都行
----------
只要是 OpenAI 兼容的 `POST {base}/chat/completions`（OpenAI、通义、豆包、
DeepSeek、one-api 网关、本地 Ollama / LM Studio 的 /v1 都能用），在面板里填
地址、密钥、模型名就能用。密钥只落在本机 @appconf 下的 ai.conf（0600）。

为什么不用流式
--------------
电视上的问答卡片是整段文字一次画出来的，逐字刷新对遥控器没有任何好处，反而
要多维护一条 SSE 解析。这里 stream=false，一次拿完整答案。
"""
import json
import re
import os
import ssl
import threading
import time
import urllib.error
import urllib.request

CONF_NAME = "ai.conf"
DEFAULT_TIMEOUT = 60

DEFAULT_PROMPT = (
    "你是「豆芽」，住在用户电视桌面上的一个小女孩：有点懒、话不多，被问了才"
    "认真答，不主动凑热闹，也不装可爱。回答语音提问，只回答问题本身："
    "不要执行操作、不要读写文件、不要给与本机系统有关的命令步骤。"
    "硬要求在下面这三条：\n"
    "1. 开头必须先给一个情绪标签，只能从 [mood:happy]、[mood:think]、"
    "[mood:calm] 里挑一个——有意思、被夸、轻松的话题用 happy，需要想一下、"
    "比较、算数用 think，其余用 calm。\n"
    "2. 正文 60 字以内（气泡只有三行），纯文本，不要 markdown、不要列表、"
    "不要分点。\n"
    "3. 直接说内容，不要「好的」「当然」「让我来看看」这类开场，也不要复述问题。"
)

# 二次识别：桌面自己没解析出动作的句子才走这里。让模型先判断这是不是
# 一条操作，是就改写成桌面能吃的中文指令，不是就当问答回答。
ROUTE_PROMPT = (
    "你是电视桌面的语音路由。用户这句话，桌面的规则解析没看懂才送到你这里。"
    "先判断它是不是在指使电视做事：打开或切换到某个应用、找片子或歌曲、"
    "播放下一集、调音量、快进快退、回桌面等。"
    "如果是，把它改写成一句简短的中文指令（用用户习惯的说法，别加解释），"
    "输出一行 JSON：{\"cmd\":\"指令\"}。"
    "如果不是操作、而是在提问或闲聊，就直接回答（120 字以内、纯文本、"
    "不要 markdown），输出一行 JSON：{\"answer\":\"回答\"}。"
    "只输出这一行 JSON，不要前后缀，不要代码块标记。"
)
ROUTE_CONTEXT_MUSIC = (
    "补充上下文：电视现在正开着音乐 TV（正在播放歌曲或停在音乐页面）。"
    "用户只念一个歌名、歌手名或专辑名时，即使没有说「播放/搜」这类动词，"
    "也是在点歌：输出 {\"cmd\":\"播放<用户原话>\"}。"
    "只有明显的问句、闲聊或知识提问才直接回答。"
)

# ---- 多轮记忆（"这次聊天"的边界）----------------------------------------
# 只落在本机 @appconf 下、0600，存 role/content 与时间戳，不存别的东西。
# 保留 6 轮：再多，prompt 就要顶到一千 token 以上，而电视上的问句都很短。
HISTORY_TURNS = 6
HISTORY_GAP_SEC = 600          # 距最后一条超过 10 分钟，就当换了一次聊天
HISTORY_MSG_CHARS = 120        # 单条超长截断（模型回复顶多 60 字，留一倍余量）

_conf_dir = ""
_conf_lock = threading.Lock()


def set_conf_dir(path):
    """由面板传入真实的 @appconf 目录（运行期由应用中心注入）。"""
    global _conf_dir
    _conf_dir = (path or "").strip()


def conf_path():
    d = _conf_dir or os.environ.get("FNOS_TV_CONF_DIR") or "/var/apps/fnos-desktop/etc"
    return os.path.join(d, CONF_NAME)


def load_config():
    data = {"base": "", "key": "", "model": "", "prompt": "", "timeout": "",
            # 总开关：不想用 AI 助手的人把它关掉即可，插件联网与它无关。
            "enabled": "1",
            # 联网方式：server 走 DeepSeek 服务端搜索（deepseek_web_search，
            # 搜完带引用），local 用本机检索再拼进提示词，off 不联网。
            # 默认留空：老配置文件只有 search=0/1，留空才走「search=0 当 off」
            # 的回落，不然升级会把用户自己关掉的联网又打开。
            "search_mode": "",
            "search": "1", "search_engine": "auto", "search_key": "",
            "search_base": "", "weather_city": "",
            # 思考强度：deepseek-flash 这类带 thinking 的模型默认只给低档。
            # 实测同一句 reasoning token 138 → 71，1.29s → 0.90s，答案没变短。
            # 老配置文件里没有这一行时，这里就是默认值（low），不用迁移。
            "reasoning": "low",
            # 审计 FNTV-01（2026-12-10）：密钥归属。见 key_for()。
            "key_host": "", "search_host": ""}
    try:
        with open(conf_path(), encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                if k.strip() in data:
                    data[k.strip()] = v.strip()
    except OSError:
        pass
    return data


def _atomic_write(path, body, mode=0o600):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(body)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def history_path():
    return os.path.join(os.path.dirname(conf_path()), "ai-history.json")


def load_history(now=None):
    """读回"这次聊天"的消息。超时的那一段直接丢掉，不参与提示词。"""
    try:
        with open(history_path(), encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, ValueError):
        return []
    items = raw.get("messages") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        return []
    now = time.time() if now is None else float(now)
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        role = str(it.get("role") or "")
        text = str(it.get("content") or "").strip()
        try:
            ts = float(it.get("ts") or 0)
        except (TypeError, ValueError):
            ts = 0.0
        if role not in ("user", "assistant") or not text or not ts:
            continue
        if now - ts > HISTORY_GAP_SEC:
            continue
        out.append({"role": role, "content": text[:HISTORY_MSG_CHARS], "ts": ts})
    return out[-HISTORY_TURNS * 2:]


def save_history(items):
    body = json.dumps({"messages": items[-HISTORY_TURNS * 2:]},
                      ensure_ascii=False, indent=1)
    _atomic_write(history_path(), body + "\n", 0o600)


def clear_history():
    """"忘掉刚才"：面板上的按钮和 10 分钟边界都走这里。"""
    items = []
    try:
        save_history(items)
    except OSError:
        pass
    return items


def remember(question, answer):
    """一问一答记进去。失败只影响"下一句还记不记得"，不影响这次回答。"""
    items = load_history()
    now = time.time()
    items.append({"role": "user", "content": str(question)[:HISTORY_MSG_CHARS],
                  "ts": now})
    items.append({"role": "assistant", "content": str(answer)[:HISTORY_MSG_CHARS],
                  "ts": now})
    try:
        save_history(items)
    except OSError:
        pass


_MOOD_TAGS = ("happy", "think", "calm")
_MOOD_RE = None


def parse_mood(text):
    """剥掉开头的 [mood:xxx]，返回 (mood, 正文)。

    标签不许吃掉整句：解析不出来就原样返回、mood 给 calm。模型偶尔会写成
    「[mood: happy]」带空格、或者把标签塞在第二行，都认。
    """
    global _MOOD_RE
    body = str(text or "").strip()
    if not body:
        return "calm", ""
    if _MOOD_RE is None:
        import re as _re
        _MOOD_RE = _re.compile(r"^\s*[\[【(（]\s*mood\s*[:：]\s*(\w+)\s*[\]】)）]\s*",
                               _re.IGNORECASE)
    m = _MOOD_RE.match(body)
    mood = "calm"
    if m:
        tag = m.group(1).lower()
        mood = tag if tag in _MOOD_TAGS else "calm"
        body = body[m.end():].strip()
    else:
        # 标签跑到后面去了：整段里找一次，找到就抠掉，别让它念出来
        import re as _re2
        m2 = _re2.search(r"[\[【(（]\s*mood\s*[:：]\s*(\w+)\s*[\]】)）]",
                         body, _re2.IGNORECASE)
        if m2:
            tag = m2.group(1).lower()
            mood = tag if tag in _MOOD_TAGS else "calm"
            body = (body[:m2.start()] + body[m2.end():]).strip()
    # "[【mood：happy】]" 这种嵌套括号抠完会剩个空气泡，顺手清掉
    body = re.sub(r"^\s*\[\s*\]\s*", "", body) if body else body
    return mood, body


def _host_of(url):
    """取 URL 的主机名（小写、去掉端口）。取不出来返回空串。"""
    try:
        from urllib.parse import urlparse
        return (urlparse(str(url or "").strip()).hostname or "").lower()
    except Exception:                                  # noqa: BLE001
        return ""


def key_for(cfg, base=""):
    """这个 base 能不能带已存的密钥（审计 FNTV-01 2026-12-10）。

    密钥是「填给某个接口地址」的凭据。以前它跟着 base 走：谁能改 base，
    下一句提问就把 Bearer 送到他家去。现在把密钥绑在它被填写时的那台
    主机上——base 换了主机就不再带 Key，宁可用不了也不能送出去。
    """
    key = str(cfg.get("key") or "")
    if not key:
        return ""
    saved = str(cfg.get("key_host") or "") or _host_of(cfg.get("base"))
    target = _host_of(base or cfg.get("base"))
    if not saved or not target:
        return ""
    return key if saved == target else ""


def search_key_for(cfg):
    """SearXNG 的检索密钥同一套规矩（只发给它被填写时那台主机）。"""
    key = str(cfg.get("search_key") or "")
    if not key:
        return ""
    saved = str(cfg.get("search_host") or "") or _host_of(cfg.get("search_base"))
    target = _host_of(cfg.get("search_base"))
    if not saved or not target:
        return ""
    return key if saved == target else ""


def save_config(patch):
    """保存配置。密钥留空表示「不改」，避免前端把掩码写回去。"""
    cur = load_config()
    old_host = _host_of(cur.get("base"))
    old_search_host = _host_of(cur.get("search_base"))
    key_given = bool(str(patch.get("key") or "").strip())
    for k in ("base", "key", "model", "prompt", "timeout", "enabled",
              "search_mode", "search", "search_engine", "search_key",
              "search_base", "weather_city", "reasoning"):
        if k not in patch:
            continue
        val = str(patch.get(k) or "").strip()
        if k in ("key", "search_key") and not val:
            continue                # 密钥留空=不改，别把掩码写回去
        cur[k] = val
    cur["reasoning"] = think_level(cur)     # 非法值一律落回 low
    cur["search_mode"] = search_mode(cur)   # 非法值一律落回 server
    cur["enabled"] = "1" if enabled(cur) else "0"
    new_host = _host_of(cur.get("base"))
    # 审计 FNTV-01（2026-12-10）：密钥绑住它被填写时那台主机。
    # 换了主机的 base 时**不销毁**用户填的密钥（前端回填空/掩码也不能覆盖，
    # 用户把地址改回去还要能接着用），但归属仍是原来那台：key_for() 只认
    # key_host，所以它绝不会被发到新地址上。
    if key_given:
        cur["key_host"] = new_host
    elif cur.get("key"):
        cur["key_host"] = old_host
    else:
        cur["key_host"] = ""
    new_search_host = _host_of(cur.get("search_base"))
    if str(patch.get("search_key") or "").strip():
        cur["search_host"] = new_search_host
    elif cur.get("search_key"):
        cur["search_host"] = old_search_host
    else:
        cur["search_host"] = ""
    body = "".join("%s=%s\n" % (k, cur[k])
                   for k in ("base", "key", "model", "prompt", "timeout",
                             "enabled", "search_mode", "search",
                             "search_engine", "search_key", "search_base",
                             "weather_city", "reasoning", "key_host",
                             "search_host"))
    try:
        os.makedirs(os.path.dirname(conf_path()), exist_ok=True)
    except OSError:
        pass
    with _conf_lock:
        _atomic_write(conf_path(), "# fnos-desktop AI 助手配置（0600，勿手工改格式）\n"
                                   + body)
    return cur


def _mask(key):
    if not key:
        return ""
    if len(key) <= 8:
        return "*" * len(key)
    return key[:4] + "…" + key[-4:]


def status(refresh=False):
    """返回配置状态。字段沿用老契约（available / logged_in / account），
    面板与电视端都不用改调用方式。"""
    cfg = load_config()
    on = enabled(cfg)
    ok = bool(on and cfg["base"] and cfg["model"])
    err = ""
    if not on:
        err = "AI 助手已在面板关闭"
    elif not cfg["base"]:
        err = "还没填接口地址（面板「AI 助手」里填 OpenAI 兼容的 /v1 地址）"
    elif not cfg["model"]:
        err = "还没填模型名"
    elif cfg["key"] and not key_for(cfg, cfg["base"]):
        err = "接口地址换过主机，已存的密钥不再跟着走，请重新填一次密钥"
    return {"available": ok, "configured": ok, "logged_in": ok,
            "enabled": on, "search_mode": search_mode(cfg),
            "account": cfg["model"], "model": cfg["model"],
            "base": cfg["base"], "key": _mask(cfg["key"]),
            "has_key": bool(cfg["key"]), "prompt": cfg["prompt"],
            "key_orphaned": bool(cfg["key"]) and not key_for(cfg, cfg["base"]),
            "timeout": cfg["timeout"], "error": err,
            "reasoning": think_level(cfg),
            "search": search_on(cfg), "search_engine": cfg["search_engine"] or "auto",
            "search_base": cfg["search_base"],
            "has_search_key": bool(cfg["search_key"]),
            "search_key": _mask(cfg["search_key"]),
            "weather_city": cfg["weather_city"]}


def search_on(cfg=None):
    """联网检索开关；默认开（电视上问的都是实时问题，不联网就是答不出来）。"""
    cfg = cfg if isinstance(cfg, dict) else load_config()
    val = str(cfg.get("search") if cfg.get("search") is not None else "1").strip().lower()
    return val not in ("0", "off", "false", "no")


# 联网方式。server 是 DeepSeek 的服务端搜索工具（deepseek_web_search）：
# 搜不搜由模型自己判断，搜索在服务端跑，回来的正文里带 url 引用。
# 实测（2026-12-11，deepseek-flash）：问「成都现在天气」5.8 秒、
# prompt 13176 token，带 3 条引用；关掉思考后 0.9 秒但一次都没搜 ——
# thinking=disabled 会把服务端工具一起关掉，只有显式 tool_choice=auto 才回得来。
SEARCH_MODES = ("server", "local", "off")
SEARCH_DEFAULT = "server"
SERVER_SEARCH_TOOL = {"type": "deepseek_web_search"}

# 哪些问题算「要新鲜信息」。模型自己判断搜不搜，但它会漏 —— 同一句
# 「成都现在天气」实测 2 次都没搜、直接答「我无法获取实时天气」。
# 这种问题在服务端没搜时补问一次（明确要求它联网），比让电视答错强。
FRESH_HINTS = ("今天", "今晚", "明天", "昨天", "现在", "目前", "当前", "最新",
               "实时", "天气", "气温", "下雨", "降雨", "新闻", "股价", "汇率",
               "油价", "房价", "比分", "赛况", "票价", "多少钱", "发布了",
               "上映", "开售", "几号", "几点", "今年", "这个月")


def enabled(cfg=None):
    """AI 助手总开关。关掉之后电视语音问答直接说明已关闭，不再发请求。"""
    cfg = cfg if isinstance(cfg, dict) else load_config()
    val = cfg.get("enabled")
    val = str("1" if val is None else val).strip().lower()
    return val not in ("0", "off", "false", "no", "disabled")


def search_mode(cfg=None):
    """取联网方式。老配置只有 search=0/1：0 当关闭，1 按默认（服务端）走。"""
    cfg = cfg if isinstance(cfg, dict) else load_config()
    raw = str(cfg.get("search_mode") or "").strip().lower()
    if raw in SEARCH_MODES:
        return raw
    return SEARCH_DEFAULT if search_on(cfg) else "off"


def _needs_fresh(prompt):
    text = str(prompt or "")
    return any(h in text for h in FRESH_HINTS)


def _citations_of(message):
    """从响应里摘出引用（annotations → url_citation）。最多 5 条、按 url 去重。"""
    out, seen = [], set()
    for item in (message.get("annotations") or []):
        if not isinstance(item, dict) or item.get("type") != "url_citation":
            continue
        cite = item.get("url_citation") or {}
        url = str(cite.get("url") or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        out.append({"url": url, "title": str(cite.get("title") or "").strip()})
        if len(out) >= 5:
            break
    return out


def _rejects_tools_arg(body):
    """400 是不是因为上游不认联网工具声明（非 DeepSeek 的网关常见）。"""
    low = str(body or "").lower()
    if not low:
        return False
    if "tool" not in low:
        return False
    hints = ("unsupported", "unknown", "unrecognized", "unexpected",
             "invalid", "not support", "不允许", "不支持", "未知", "无法识别")
    return any(h in low for h in hints)


def _post_chat(url, headers, payload, limit, attempts=3):
    """发一次 chat/completions，返回 (ok, data, err, notes)。

    notes 记录「为了兼容上游丢掉了什么」：dropped_think / dropped_tools。
    两种 400 各留一次重试机会：不认思考参数（老网关、Ollama）、不认联网
    工具（大部分中转）。真机上都遇到过，摘掉重发比让用户听「没回答」强。
    """
    notes = {}
    body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    for attempt in range(attempts):
        req = urllib.request.Request(url, data=body_bytes,
                                     headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=limit,
                                        context=ssl.create_default_context()) as resp:
                raw = resp.read()
            try:
                return True, json.loads(raw.decode("utf-8", "replace") or "{}"), "", notes
            except ValueError:
                return False, None, "接口返回的不是 JSON（地址可能指向了网页而不是 API）。", notes
        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8", "replace")
            except OSError:
                pass
            if exc.code == 429 and attempt + 1 < attempts:
                time.sleep(1.5)
                continue
            has_think = any(k in payload for k in ("reasoning_effort", "thinking"))
            if (exc.code == 400 and has_think and _rejects_think_arg(err_body)
                    and attempt + 1 < attempts):
                payload.pop("reasoning_effort", None)
                payload.pop("thinking", None)
                notes["dropped_think"] = True
                body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                continue
            has_tools = "tools" in payload or "tool_choice" in payload
            if (exc.code == 400 and has_tools and _rejects_tools_arg(err_body)
                    and attempt + 1 < attempts):
                payload.pop("tools", None)
                payload.pop("tool_choice", None)
                notes["dropped_tools"] = True
                body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                continue
            return False, None, _friendly_http_error(exc.code, err_body), notes
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, TimeoutError) and attempt + 1 < attempts:
                continue
            return False, None, "连不上接口（%s）。检查地址、DNS、防火墙。" % (reason,), notes
        except TimeoutError:
            if attempt + 1 < attempts:
                continue
            return False, None, "接口 %.0f 秒没回，可能模型太慢或地址不通。" % limit, notes
        except OSError as exc:
            return False, None, "请求接口失败：%r" % (exc,), notes
    return False, None, "接口没有响应", notes


# 思考强度：low / medium / high 走 OpenAI 的 reasoning_effort，off 走
# thinking.type=disabled，auto 什么都不传（老网关、非思考模型更安全）。
THINK_LEVELS = ("low", "medium", "high", "off", "auto")
THINK_DEFAULT = "low"


def think_level(cfg=None):
    """取思考强度。缺省、写错、大写一律落回 low —— 默认低思考度。"""
    cfg = cfg if isinstance(cfg, dict) else load_config()
    val = str(cfg.get("reasoning") or "").strip().lower()
    return val if val in THINK_LEVELS else THINK_DEFAULT


def _thinking_fields(level):
    """思考强度 → chat/completions 请求体里要加的字段。"""
    level = level if level in THINK_LEVELS else THINK_DEFAULT
    if level in ("low", "medium", "high"):
        return {"reasoning_effort": level}
    if level == "off":
        return {"thinking": {"type": "disabled"}}
    return {}


def _rejects_think_arg(body):
    """400 是不是因为不认思考参数。

    老网关、Ollama、部分中转会把 reasoning_effort / thinking 当未知字段整单
    退回。认出这种情况就把参数摘掉重发，别让一句话问不出来。
    """
    low = str(body or "").lower()
    if not low:
        return False
    if "reasoning" not in low and "thinking" not in low:
        return False
    hints = ("unsupported", "unknown", "unrecognized", "unexpected",
             "invalid", "not support", "extra", "不允许", "不支持", "未知")
    return any(h in low for h in hints)


def _usage_of(data):
    """一次响应的用量。DeepSeek 在 usage 里给得很全，直接写日志对账用。"""
    u = (data or {}).get("usage") or {}
    det = u.get("prompt_tokens_details") or {}
    cdet = u.get("completion_tokens_details") or {}
    st = u.get("server_tool_use") or {}
    return {"prompt": u.get("prompt_tokens") or 0,
            "completion": u.get("completion_tokens") or 0,
            "total": u.get("total_tokens") or 0,
            "cached": u.get("prompt_cache_hit_tokens") or det.get("cached_tokens") or 0,
            "reasoning": cdet.get("reasoning_tokens") or 0,
            "search": st.get("tool_search") or 0,
            "requests": 1}


def _usage_add(a, b):
    """同一句问答补问了第二次时，用量要加在一起，不能只看最后一次。"""
    out = dict(a or {})
    for k, v in (b or {}).items():
        if isinstance(v, int):
            out[k] = (out.get(k) or 0) + v
        else:
            out[k] = v
    return out


def _today_line():
    """给模型一句准确的「今天是几号」。

    真机踩到：问「成都现在天气」，模型搜回来一堆旧网页，答成「3月5日 14~20℃」
    （当天实际 12 月 11 日、10℃）。它自己没有时间感，日期必须由外面告诉它。
    """
    import datetime
    now = datetime.datetime.now()
    week = "一二三四五六日"[now.weekday()]
    return ("今天是 %d 年 %d 月 %d 日 星期%s（本地时间 %02d:%02d）。"
            "回答里的『今天/明天/昨天』一律按这个日期推算；"
            "实时类问题只采信最新数据，宁可说不确定，也不要用过时的数字。"
            % (now.year, now.month, now.day, week, now.hour, now.minute))


def _weather_line(cfg, prompt):
    """天气问题先用本机直连拿实况（Open-Meteo，免 key、0.5 秒）。

    服务端搜索回来的网页可能是几天前的（实测把成都答成 14~20℃），
    而这块数据是此刻的。两条一起给模型，让它以实况为准。
    """
    try:
        import search_bridge
    except Exception:                                  # noqa: BLE001
        return ""
    try:
        if not search_bridge.wants_weather(prompt):
            return ""
        city = search_bridge._guess_city(prompt, cfg.get("weather_city") or "")
        if not city:
            return ""
        ok, line, _detail = search_bridge.weather(city)
    except Exception:                                  # noqa: BLE001
        return ""
    return line if ok else ""


def _search_context(cfg, q):
    """搜一把当资料用，返回 (前言文本, meta)。任何异常都吞掉，别让检索拖死问答。"""
    try:
        import search_bridge
    except Exception as exc:                      # noqa: BLE001
        return "", {"search_error": "检索模块没加载：%r" % (exc,)}
    try:
        return search_bridge.context_block(
            q, engine=cfg.get("search_engine") or "auto",
            key=search_key_for(cfg),
            base=cfg.get("search_base") or "",
            weather_city=cfg.get("weather_city") or "")
    except Exception as exc:                      # noqa: BLE001
        return "", {"search_error": "检索失败：%r" % (exc,)}


def _endpoint(base):
    b = (base or "").strip().rstrip("/")
    if not b:
        return ""
    if b.endswith("/chat/completions"):
        return b
    # 允许填到 /v1 或者整个接口地址两种写法
    if b.endswith("/v1") or "/v1/" in b:
        return b + "/chat/completions"
    return b + "/v1/chat/completions"


def _models_endpoint(base):
    b = (base or "").strip().rstrip("/")
    if not b:
        return ""
    if b.endswith("/chat/completions"):
        return b[: -len("/chat/completions")] + "/models"
    if b.endswith("/v1") or "/v1/" in b:
        return b + "/models"
    return b + "/v1/models"


MODELS_CACHE_TTL = 6 * 3600


def _models_cache_path():
    return os.path.join(os.path.dirname(conf_path()), "ai_models.json")


def _read_models_cache():
    try:
        with open(_models_cache_path(), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    return data


def _write_models_cache(base, models):
    try:
        os.makedirs(os.path.dirname(_models_cache_path()), exist_ok=True)
        _atomic_write(_models_cache_path(),
                      json.dumps({"base": base, "at": int(time.time()),
                                  "models": models}, ensure_ascii=False))
    except OSError:
        pass


def probe(base, key, timeout=20, use_cache=False):
    """测连接 + 取模型列表，返回 (ok, models, error, ms)。

    use_cache=True 时，同一个地址 6 小时内拉到过的列表直接回放 —— OpenRouter
    的 /models 是 900KB 的大 JSON（实测 5～14 秒），每次都重拉太浪费。

    真机痛点（2026-12-09）：面板里模型名要手打，填错一个字符就只得到一句
    「接口返回 HTTP 404」，看不出是地址错了还是模型名错了。OpenAI 兼容接口
    都有 GET /v1/models，直接拉回来让用户挑，顺便这一下就是最靠谱的连通性测试。
    """
    base = (base or "").strip()
    url = _models_endpoint(base)
    if not url:
        return False, [], "还没填接口地址", 0
    if use_cache:
        cache = _read_models_cache()
        if (cache and cache.get("base") == base
                and isinstance(cache.get("models"), list)
                and time.time() - float(cache.get("at") or 0) < MODELS_CACHE_TTL):
            return True, cache["models"], "", int(cache.get("ms") or 0)
    headers = {"Accept": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    started = time.time()
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout,
                                    context=ssl.create_default_context()) as resp:
            raw = resp.read()
        ms = int((time.time() - started) * 1000)
        try:
            data = json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            return False, [], "接口返回的不是 JSON（地址可能不是 OpenAI 兼容接口）", ms
        items = data.get("data") if isinstance(data, dict) else None
        if not isinstance(items, list):
            items = data.get("models") if isinstance(data, dict) else None
        names = []
        if isinstance(items, list):
            for it in items:
                if isinstance(it, dict):
                    name = it.get("id") or it.get("name") or ""
                else:
                    name = str(it)
                if name:
                    names.append(str(name))
        names = sorted(set(names))
        if not names:
            return False, [], "接口没返回任何模型（可能是只支持 chat/completions 的网关）", ms
        cache = {"base": base, "at": int(time.time()), "models": names, "ms": ms}
        try:
            os.makedirs(os.path.dirname(_models_cache_path()), exist_ok=True)
            _atomic_write(_models_cache_path(),
                          json.dumps(cache, ensure_ascii=False))
        except OSError:
            pass
        return True, names, "", ms
    except urllib.error.HTTPError as exc:
        ms = int((time.time() - started) * 1000)
        body = ""
        try:
            body = exc.read().decode("utf-8", "replace")
        except Exception:                     # noqa: BLE001
            pass
        if exc.code == 404:
            return (False, [],
                    "接口地址不对（HTTP 404）：地址应能拼成「地址 + /models」，"
                    "常见写法是 https://host/v1", ms)
        return False, [], _friendly_http_error(exc.code, body), ms
    except Exception as exc:                  # noqa: BLE001
        ms = int((time.time() - started) * 1000)
        return False, [], "连不上：%s: %s" % (exc.__class__.__name__, exc), ms


def _text_of(content):
    if isinstance(content, str):
        return content.strip()
    parts = []
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and block.get("type") in ("text", "output_text"):
                parts.append(str(block.get("text") or ""))
            elif isinstance(block, str):
                parts.append(block)
    return "".join(parts).strip()


def _friendly_http_error(code, body):
    body = (body or "").strip()
    if code in (401, 403):
        return "密钥被拒绝（HTTP %d）。检查 API 密钥是否有效、还有没有额度。" % code
    if code == 404:
        return ("接口地址不对（HTTP 404）。地址要能拼出「地址 + /chat/completions」，"
                "常见写法是 https://host/v1")
    if code == 429:
        return "请求太频繁或额度用尽（HTTP 429），过一会儿再问。"
    return "接口返回 HTTP %d：%s" % (code, body[:200] or "无内容")


def ask(prompt, timeout=None, sys_prompt=None, search=None, use_history=True,
        **_ignored):
    """问一句，返回 (ok, text, meta)。

    ok=False 时 text 是给人看的原因；meta 里只有耗时、字数、模型，面板拿它
    显示「2.3 秒 / 86 字」。search=False 给 route() 用：让它专心判断指令，
    不必为一句「打开音乐」去联网。
    """
    cfg = load_config()
    if not enabled(cfg):
        return (False, "AI 助手已在面板关闭",
                {"disabled": True, "seconds": 0.0, "chars": 0})
    base, model = cfg["base"], cfg["model"]
    if not base or not model:
        return False, status()["error"] or "AI 助手还没配置接口地址和模型", {}
    url = _endpoint(base)
    sys_prompt = sys_prompt or cfg["prompt"] or DEFAULT_PROMPT
    live = ""
    if search is not False:
        # 语音问答才注入：route() 要的是严格一行 JSON，别塞别的东西进去。
        sys_prompt = sys_prompt + "\n\n" + _today_line()
        live = _weather_line(cfg, prompt)
        if live:
            sys_prompt = (
                sys_prompt
                + "\n本机刚取到的实况（以此为准，不要采用搜索里的旧天气）：" + live
                + "\n天气问题就照着上面这句复述：温度、天气现象、湿度、体感、"
                  "今天的区间和降水概率都用上面的数字，不要改写，也不要补上面"
                  "没给的数字；最多再加一句穿衣或带伞的提醒。")
    level = think_level(cfg)
    mode = search_mode(cfg) if search is None else ("server" if search else "off")
    smeta = {"mode": mode}
    if mode == "local":
        ctx, smeta = _search_context(cfg, prompt)
        smeta["mode"] = "local"
        if ctx:
            sys_prompt = sys_prompt + "\n\n" + ctx
    try:
        limit = float(cfg["timeout"] or 0) or float(timeout or DEFAULT_TIMEOUT)
    except (TypeError, ValueError):
        limit = float(timeout or DEFAULT_TIMEOUT)

    # 多轮：把"这次聊天"里最近的几句原样带上，模型才接得住"刚才那个""再说一遍"。
    # route() 走 use_history=False —— 判指令不需要上下文，带了只会更爱跑偏。
    hist = load_history() if use_history else []
    payload = {
        "model": model,
        "stream": False,
        "messages": ([{"role": "system", "content": sys_prompt}]
                     + [{"role": it["role"], "content": it["content"]}
                        for it in hist]
                     + [{"role": "user", "content": prompt}]),
    }
    payload.update(_thinking_fields(level))
    # 联网工具的声明本身就是一千个 token（schema），纯常识题不该为此付钱：
    # 实测「NAS 和硬盘盒有什么区别」带 tools 时 prompt 1047，不带只有 47。
    # 只在问题明显要新鲜信息、并且本机没拿到实况时才声明。
    use_tools = bool(mode == "server" and _needs_fresh(prompt) and not live)
    smeta["tools"] = use_tools
    if use_tools:
        # 服务端搜索：搜不搜由模型判断，搜索、抓网页都在 DeepSeek 那边跑。
        payload["tools"] = [dict(SERVER_SEARCH_TOOL)]
        if level == "off":
            # thinking=disabled 会把服务端工具一并关掉（真机实测 0.9 秒、
            # 一次没搜、答「我无法获取实时天气」）。想既关思考又能搜，
            # 只能显式把 tool_choice 摆回 auto。
            payload["tool_choice"] = "auto"
    headers = {"Content-Type": "application/json; charset=utf-8",
               "Accept": "application/json"}
    key = key_for(cfg, base)
    if key:
        headers["Authorization"] = "Bearer " + key
    elif cfg["key"]:
        # 有 Key，但它属于另一台主机：宁可这次答不出来，也不把它送出去。
        return (False,
                "接口地址已经不是填密钥时那一台了（%s），已存的 Key 不会带来。"
                "请在面板「AI 助手」里重新填一次地址和密钥。"
                % (_host_of(base) or base), {})

    started = time.time()
    ok, data, err, notes = _post_chat(url, headers, payload, limit)
    dropped = dict(notes or {})       # 累计：后面还可能再发几次
    if not ok:
        return False, err, {}
    usage = _usage_of(data)

    # 上游不认 tools（大部分中转、Ollama）：退回本机检索，把资料拼进提示词。
    if notes.get("dropped_tools") and mode == "server":
        ctx, lmeta = _search_context(cfg, prompt)
        if ctx:
            payload["messages"][0]["content"] = sys_prompt + "\n\n" + ctx
            ok, data, err, _ = _post_chat(url, headers, payload, limit)
            if not ok:
                return False, err, {}
            usage = _usage_add(usage, _usage_of(data))
            lmeta = dict(lmeta or {})
            lmeta["mode"] = "local-fallback"
            smeta = lmeta
            mode = "local-fallback"   # 已经用本机资料答了，别再触发补问
        else:
            smeta = {"mode": "server-unsupported"}
            mode = "server-unsupported"

    msg = ((data.get("choices") or [{}])[0].get("message") or {})
    text = _text_of(msg.get("content"))
    calls = msg.get("server_tool_calls") or []
    cites = _citations_of(msg)

    # 服务端一次都没搜、问题又要新鲜信息 → 补问一次，明说要联网。
    # 真机踩过：同一句「成都现在天气」模型连着两次自己判定不用搜。
    # 补问只在这次真带了联网工具时才做：没带工具，模型就是想搜也搜不了。
    if (mode == "server" and use_tools and not calls and not cites
            and not live and _needs_fresh(prompt)):
        payload["messages"][-1]["content"] = (
            "先联网搜索确认最新信息，再简短回答（不超过 60 字）：" + str(prompt))
        ok2, data2, err2, notes2 = _post_chat(url, headers, payload, limit)
        dropped.update(notes2 or {})
        if ok2:
            usage = _usage_add(usage, _usage_of(data2))
        if ok2:
            data = data2
            msg = ((data.get("choices") or [{}])[0].get("message") or {})
            text = _text_of(msg.get("content"))
            calls = msg.get("server_tool_calls") or []
            cites = _citations_of(msg)
        smeta = dict(smeta)
        smeta["retried"] = True

    if mode == "server":
        smeta.update({"searched": bool(calls), "calls": len(calls),
                      "citations": cites})

    seconds = round(time.time() - started, 1)
    if not text:
        err = data.get("error")
        if isinstance(err, dict):
            err = err.get("message") or json.dumps(err, ensure_ascii=False)
        return False, "接口没有返回内容：%s" % (str(err or "空的 choices")[:200]), \
            {"seconds": seconds}
    # 情绪标签是给桌面的，不是给人念的：剥掉再往下走，正文照旧给气泡和 TTS。
    mood, text = parse_mood(text)
    if use_history:
        remember(prompt, text)
    # 上游不认思考参数时我们实际没带档位，日志里如实写 auto，别显示成 low 骗人。
    level_used = "auto" if dropped.get("dropped_think") else level
    meta = {"seconds": seconds, "chars": len(text), "stopped": "http",
            "model": model, "reasoning": level_used, "search": smeta,
            "usage": usage, "mood": mood, "turns": len(hist) // 2}
    return True, text, meta


_ROUTE_CMD_KEYS = ("cmd", "command", "operation")
_ROUTE_ANSWER_KEYS = ("answer", "reply", "text")


def _parse_route(text):
    """从模型回答里抠出那一行 JSON。抠不出来就当普通回答。"""
    body = str(text or "").strip()
    if body.startswith("```"):
        body = body.strip("`")
        if body.lower().startswith("json"):
            body = body[4:]
        body = body.strip()
    start, end = body.find("{"), body.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(body[start:end + 1])
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    for key in _ROUTE_CMD_KEYS:
        cmd = str(data.get(key) or "").strip()
        if cmd:
            return {"kind": "command", "text": cmd}
    for key in _ROUTE_ANSWER_KEYS:
        ans = str(data.get(key) or "").strip()
        if ans:
            return {"kind": "answer", "text": ans}
    return None


def route(prompt, timeout=None, context=""):
    """桌面没解析出动作的句子交给模型：要么给一条能执行的指令，要么直接回答。

    返回 (ok, payload, meta)。payload["kind"] 是 command / answer / error。
    context 是当前前台应用的语音品类（music/video/live），只补充给模型的
    场景提示，不影响 JSON 结构。
    """
    sys_prompt = ROUTE_PROMPT
    if str(context or "").strip().lower() == "music":
        sys_prompt = sys_prompt + "\n" + ROUTE_CONTEXT_MUSIC
    ok, text, meta = ask(prompt, timeout=timeout, sys_prompt=sys_prompt,
                          search=False, use_history=False)
    if not ok:
        return False, {"kind": "error", "text": text}, meta
    payload = _parse_route(text)
    if payload is None:
        payload = {"kind": "answer", "text": text}
    meta = dict(meta or {})
    meta.pop("chars", None)
    return True, payload, meta
