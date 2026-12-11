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
import os
import ssl
import threading
import time
import urllib.error
import urllib.request

CONF_NAME = "ai.conf"
DEFAULT_TIMEOUT = 60

DEFAULT_PROMPT = (
    "你在给一台电视上的用户回答语音提问。只回答问题本身："
    "不要执行操作、不要读写文件、不要给与本机系统有关的命令步骤。"
    "回答控制在 120 字以内，用纯文本，不要 markdown 标记，适合一屏看完。"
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
            "search": "1", "search_engine": "auto", "search_key": "",
            "search_base": "", "weather_city": "",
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
    for k in ("base", "key", "model", "prompt", "timeout",
              "search", "search_engine", "search_key", "search_base",
              "weather_city"):
        if k not in patch:
            continue
        val = str(patch.get(k) or "").strip()
        if k in ("key", "search_key") and not val:
            continue                # 密钥留空=不改，别把掩码写回去
        cur[k] = val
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
                             "search", "search_engine", "search_key",
                             "search_base", "weather_city",
                             "key_host", "search_host"))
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
    ok = bool(cfg["base"] and cfg["model"])
    err = ""
    if not cfg["base"]:
        err = "还没填接口地址（面板「AI 助手」里填 OpenAI 兼容的 /v1 地址）"
    elif not cfg["model"]:
        err = "还没填模型名"
    elif cfg["key"] and not key_for(cfg, cfg["base"]):
        err = "接口地址换过主机，已存的密钥不再跟着走，请重新填一次密钥"
    return {"available": ok, "configured": ok, "logged_in": ok,
            "account": cfg["model"], "model": cfg["model"],
            "base": cfg["base"], "key": _mask(cfg["key"]),
            "has_key": bool(cfg["key"]), "prompt": cfg["prompt"],
            "key_orphaned": bool(cfg["key"]) and not key_for(cfg, cfg["base"]),
            "timeout": cfg["timeout"], "error": err,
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


def ask(prompt, timeout=None, sys_prompt=None, **_ignored):
    """问一句，返回 (ok, text, meta)。

    ok=False 时 text 是给人看的原因；meta 里只有耗时、字数、模型，面板拿它
    显示「2.3 秒 / 86 字」。
    """
    cfg = load_config()
    base, model = cfg["base"], cfg["model"]
    if not base or not model:
        return False, status()["error"] or "AI 助手还没配置接口地址和模型", {}
    url = _endpoint(base)
    sys_prompt = sys_prompt or cfg["prompt"] or DEFAULT_PROMPT
    smeta = {}
    if search_on(cfg):
        ctx, smeta = _search_context(cfg, prompt)
        if ctx:
            sys_prompt = sys_prompt + "\n\n" + ctx
    try:
        limit = float(cfg["timeout"] or 0) or float(timeout or DEFAULT_TIMEOUT)
    except (TypeError, ValueError):
        limit = float(timeout or DEFAULT_TIMEOUT)

    payload = {
        "model": model,
        "stream": False,
        "messages": [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": prompt},
        ],
    }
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
    body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    # 免费模型排队会偶发几十秒不回（实测同一句 9 秒 / 84 秒 / 超时三种都遇到过），
    # 超时或 429 就再打一次：新连接基本能挤进去，比让用户听一句「没回答」强。
    started = time.time()
    raw = None
    attempts = 2
    for attempt in range(attempts):
        req = urllib.request.Request(url, data=body_bytes,
                                     headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=limit,
                                        context=ssl.create_default_context()) as resp:
                raw = resp.read()
            break
        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8", "replace")
            except OSError:
                pass
            if exc.code == 429 and attempt + 1 < attempts:
                time.sleep(1.5)
                continue
            return False, _friendly_http_error(exc.code, err_body), {}
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, TimeoutError) and attempt + 1 < attempts:
                continue
            return False, "连不上接口（%s）。检查地址、DNS、防火墙。" % (reason,), {}
        except TimeoutError:
            if attempt + 1 < attempts:
                continue
            return False, "接口 %.0f 秒没回，可能模型太慢或地址不通。" % limit, {}
        except OSError as exc:
            return False, "请求接口失败：%r" % (exc,), {}
    if raw is None:
        return False, "接口没有响应", {}

    seconds = round(time.time() - started, 1)
    try:
        data = json.loads(raw.decode("utf-8", "replace") or "{}")
    except ValueError:
        return False, "接口返回的不是 JSON（地址可能指向了网页而不是 API）。", {}
    choices = data.get("choices") or []
    text = ""
    if choices:
        text = _text_of((choices[0].get("message") or {}).get("content"))
        if not text:
            text = _text_of(choices[0].get("text"))
    if not text:
        err = data.get("error")
        if isinstance(err, dict):
            err = err.get("message") or json.dumps(err, ensure_ascii=False)
        return False, "接口没有返回内容：%s" % (str(err or "空的 choices")[:200]), \
            {"seconds": seconds}
    meta = {"seconds": seconds, "chars": len(text), "stopped": "http",
            "model": model, "search": smeta}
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


def route(prompt, timeout=None):
    """桌面没解析出动作的句子交给模型：要么给一条能执行的指令，要么直接回答。

    返回 (ok, payload, meta)。payload["kind"] 是 command / answer / error。
    """
    ok, text, meta = ask(prompt, timeout=timeout, sys_prompt=ROUTE_PROMPT)
    if not ok:
        return False, {"kind": "error", "text": text}, meta
    payload = _parse_route(text)
    if payload is None:
        payload = {"kind": "answer", "text": text}
    meta = dict(meta or {})
    meta.pop("chars", None)
    return True, payload, meta
