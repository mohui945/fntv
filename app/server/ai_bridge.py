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
    data = {"base": "", "key": "", "model": "", "prompt": "", "timeout": ""}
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


def save_config(patch):
    """保存配置。密钥留空表示「不改」，避免前端把掩码写回去。"""
    cur = load_config()
    for k in ("base", "key", "model", "prompt", "timeout"):
        if k not in patch:
            continue
        val = str(patch.get(k) or "").strip()
        if k == "key" and not val:
            continue
        cur[k] = val
    body = "".join("%s=%s\n" % (k, cur[k])
                   for k in ("base", "key", "model", "prompt", "timeout"))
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
    return {"available": ok, "configured": ok, "logged_in": ok,
            "account": cfg["model"], "model": cfg["model"],
            "base": cfg["base"], "key": _mask(cfg["key"]),
            "has_key": bool(cfg["key"]), "prompt": cfg["prompt"],
            "timeout": cfg["timeout"], "error": err}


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


def ask(prompt, timeout=None, **_ignored):
    """问一句，返回 (ok, text, meta)。

    ok=False 时 text 是给人看的原因；meta 里只有耗时、字数、模型，面板拿它
    显示「2.3 秒 / 86 字」。
    """
    cfg = load_config()
    base, model = cfg["base"], cfg["model"]
    if not base or not model:
        return False, status()["error"] or "AI 助手还没配置接口地址和模型", {}
    url = _endpoint(base)
    sys_prompt = cfg["prompt"] or DEFAULT_PROMPT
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
    if cfg["key"]:
        headers["Authorization"] = "Bearer " + cfg["key"]
    req = urllib.request.Request(
        url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers, method="POST")
    started = time.time()
    try:
        with urllib.request.urlopen(req, timeout=limit,
                                    context=ssl.create_default_context()) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", "replace")
        except OSError:
            pass
        return False, _friendly_http_error(exc.code, body), {}
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        return False, "连不上接口（%s）。检查地址、DNS、防火墙。" % (reason,), {}
    except TimeoutError:
        return False, "接口 %.0f 秒没回，可能模型太慢或地址不通。" % limit, {}
    except OSError as exc:
        return False, "请求接口失败：%r" % (exc,), {}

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
            "model": model}
    return True, text, meta
