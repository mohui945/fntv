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
import asyncio
import gzip
import json
import re
import os
import shutil
import ssl
import sys
import threading
import time
import urllib.error
import urllib.request

CONF_NAME = "ai.conf"
DEFAULT_TIMEOUT = 60

# 默认接口：Kilo 网关（免密钥的 OpenAI 兼容网关，/v1 在 base 后面自动拼）。
# 免费模型会轮换/限流，所以后台每 2 小时测速挑一个当前稳定且能关闭思考的模型。
DEFAULT_GATEWAY_BASE = "https://api.kilo.ai/api/gateway"
DEFAULT_TEST_INTERVAL = 2 * 3600
DEFAULT_PROBE_TIMEOUT = 15
API_MODES = ("default", "custom")
# 自动路由模型每次落到哪个后端不确定，不适合作为「稳定的固定模型」。
GATEWAY_EXCLUDE = ("kilo-auto/free", "openrouter/free")
# 网关 /v1/models 拉不到时的兜底候选（都是实测免密钥可用的免费模型）。
FALLBACK_GATEWAY_MODELS = (
    "upstage/solar-mini-4-5-free",
    "nvidia/nemotron-3.5-super-vl:free",
    "nvidia/nemotron-3.5-lightning:free",
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
)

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

# ---- 多轮记忆（32K 上下文 + 超限摘要压缩）--------------------------------
# 只落在本机 @appconf 下、0600，存 role/content、时间戳和一份较早对话摘要。
# 上下文预算按 32K token 保守估算；超过后让当前模型把较早对话压成摘要，
# 只保留最近一段原文，避免越聊越贵、最后把接口上下文撑爆。
CONTEXT_MAX_TOKENS = 32 * 1024
CONTEXT_RECENT_TOKENS = 16 * 1024       # 压缩后保留的最近原文预算
CONTEXT_SUMMARY_CHARS = 2000            # 摘要最长字符数（提示词要求 300–500 字）
HISTORY_MSG_CHARS = 4000                # 单条上限：与面板提问上限一致

_conf_dir = ""
_conf_lock = threading.Lock()
_history_lock = threading.Lock()


def set_conf_dir(path):
    """由面板传入真实的 @appconf 目录（运行期由应用中心注入）。"""
    global _conf_dir
    _conf_dir = (path or "").strip()


def conf_path():
    d = _conf_dir or os.environ.get("FNOS_TV_CONF_DIR") or "/var/apps/fnos-desktop/etc"
    return os.path.join(d, CONF_NAME)


def load_config():
    data = {"base": "", "key": "", "model": "", "prompt": "", "timeout": "",
            # 接口来源：default=内置 Kilo 网关；custom=用户自己填的 OpenAI 兼容接口。
            # 老配置文件没有这一行：填过地址或模型就按自定义，否则走默认。
            "api_mode": "",
            # 总开关：不想用 AI 助手的人把它关掉即可，插件联网与它无关。
            "enabled": "1",
            # 联网方式：server 走 DeepSeek 服务端搜索（deepseek_web_search，
            # 搜完带引用），local 用本机检索再拼进提示词，off 不联网。
            # 默认留空：老配置文件只有 search=0/1，留空才走「search=0 当 off」
            # 的回落，不然升级会把用户自己关掉的联网又打开。
            "search_mode": "",
            "search": "1", "search_engine": "auto", "search_key": "",
            "search_base": "", "weather_city": "",
            # 思考强度：默认关闭，省时间也省 token；需要时可在面板调高。
            "reasoning": "off",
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
    if data.get("api_mode") not in API_MODES:
        data["api_mode"] = "custom" if (data.get("base") or data.get("model")) else "default"
    return data


def _atomic_write(path, body, mode=0o600):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(body)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


# ---------------------------------------------------------------- 默认网关（Kilo）
# 状态单独放 ai_gateway.json：用户改自定义接口/开关时不会把这些测速记录冲掉；
# 它们只属于默认接口，切到自定义或关闭后后台不再发起任何默认接口请求。

_gw_state_lock = threading.Lock()
_gw_run_lock = threading.Lock()
_gw_thread = None
_gw_thread_lock = threading.Lock()
_gw_wake = threading.Event()
_gw_testing = False
_monitor_enabled = False


def gateway_state_path():
    return os.path.join(os.path.dirname(conf_path()), "ai_gateway.json")


def load_gateway_state():
    try:
        with open(gateway_state_path(), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_gateway_state(state):
    try:
        os.makedirs(os.path.dirname(gateway_state_path()), exist_ok=True)
        _atomic_write(gateway_state_path(),
                      json.dumps(state, ensure_ascii=False, indent=1) + "\n")
    except OSError:
        pass


def api_mode(cfg=None):
    """接口来源：default=内置 Kilo 网关；custom=用户自定义 OpenAI 兼容接口。"""
    cfg = cfg if isinstance(cfg, dict) else load_config()
    return "default" if cfg.get("api_mode") == "default" else "custom"


def default_active(cfg=None):
    """默认接口的一切后台活动（测速等）只在「开启 + 默认接口」时允许。"""
    cfg = cfg if isinstance(cfg, dict) else load_config()
    return bool(enabled(cfg) and api_mode(cfg) == "default")


def default_testing():
    return bool(_gw_testing)


def _gateway_model_ids(data):
    """从 /v1/models 里筛出免费、可对话、非自动路由的候选模型。"""
    out = []
    items = data.get("data") if isinstance(data, dict) else None
    for it in items or []:
        if not isinstance(it, dict):
            continue
        mid = str(it.get("id") or "").strip()
        if not mid or mid in GATEWAY_EXCLUDE:
            continue
        if it.get("isFree") is not True:
            continue
        arch = it.get("architecture") or {}
        outs = arch.get("output_modalities") or it.get("output_modalities")
        if isinstance(outs, list) and outs and "text" not in outs:
            continue
        low = mid.lower()
        if any(x in low for x in ("lyria", "embed", "whisper", "tts", "image", "video")):
            continue
        if "toolcall" in low:          # 只支持工具调用，不会直接回话
            continue
        out.append(mid)
    return sorted(set(out))


def _default_candidates():
    """优先按网关当前免费列表挑候选，拉不到清单就用兜底列表。"""
    url = _models_endpoint(DEFAULT_GATEWAY_BASE)
    try:
        req = urllib.request.Request(
            url, headers={"Accept": "application/json",
                          "Accept-Encoding": "gzip"},
            method="GET")
        with urllib.request.urlopen(req, timeout=20,
                                    context=ssl.create_default_context()) as resp:
            raw = resp.read()
            enc = (resp.headers.get("Content-Encoding") or "").lower()
        if enc == "gzip" or raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        data = json.loads(raw.decode("utf-8", "replace"))
        ids = _gateway_model_ids(data)
        if ids:
            return ids
    except Exception:                       # noqa: BLE001 — 清单失败用兜底
        pass
    return list(FALLBACK_GATEWAY_MODELS)


def _probe_gateway_model(model, timeout=DEFAULT_PROBE_TIMEOUT):
    """测一次免费模型：必须快速返回正文，且思考真的被关掉。"""
    payload = {
        "model": model,
        "stream": False,
        "messages": [{"role": "user", "content": "只回复：你好"}],
        "max_tokens": 64,
        "temperature": 0,
        "reasoning": {"enabled": False},
    }
    req = urllib.request.Request(
        _endpoint(DEFAULT_GATEWAY_BASE),
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8",
                 "Accept": "application/json"},
        method="POST")
    started = time.time()
    ms = 0
    try:
        with urllib.request.urlopen(req, timeout=timeout,
                                    context=ssl.create_default_context()) as resp:
            raw = resp.read()
            enc = (resp.headers.get("Content-Encoding") or "").lower()
        if enc == "gzip" or raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        ms = int((time.time() - started) * 1000)
        data = json.loads(raw.decode("utf-8", "replace") or "{}")
    except urllib.error.HTTPError as exc:
        ms = int((time.time() - started) * 1000)
        body = ""
        try:
            body = exc.read().decode("utf-8", "replace")
        except Exception:                   # noqa: BLE001
            pass
        if "reasoning is mandatory" in body.lower():
            return {"model": model, "ok": False, "ms": ms, "error": "模型强制思考"}
        return {"model": model, "ok": False, "ms": ms,
                "error": _friendly_http_error(exc.code, body)}
    except Exception as exc:                # noqa: BLE001
        ms = int((time.time() - started) * 1000)
        return {"model": model, "ok": False, "ms": ms,
                "error": "连不上接口（%s）" % (getattr(exc, "reason", None) or exc)}
    msg = ((data.get("choices") or [{}])[0].get("message") or {})
    content = _text_of(msg.get("content"))
    usage = data.get("usage") or {}
    rt = ((usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0)
    if rt or msg.get("reasoning") or msg.get("reasoning_details"):
        return {"model": model, "ok": False, "ms": ms, "error": "模型强制思考"}
    if not content:
        err = data.get("error")
        if isinstance(err, dict):
            err = err.get("message") or json.dumps(err, ensure_ascii=False)
        return {"model": model, "ok": False, "ms": ms,
                "error": "没有返回正文：%s" % str(err or "空回复")[:120]}
    return {"model": model, "ok": True, "ms": ms, "error": "",
            "preview": content[:20]}


def run_default_speedtest():
    """并发测一遍免费模型，挑一个稳定且能关闭思考的；不活动时直接停。"""
    global _gw_testing
    if not default_active():
        return None
    with _gw_run_lock:
        if not default_active():
            return None
        _gw_testing = True
        try:
            candidates = _default_candidates()
            if not default_active():
                return None
            results = []
            from concurrent.futures import ThreadPoolExecutor, as_completed
            ex = ThreadPoolExecutor(max_workers=4, thread_name_prefix="ai-gw-probe")
            futs = {}
            try:
                for mid in candidates:
                    if not default_active():
                        break
                    futs[ex.submit(_probe_gateway_model, mid)] = mid
                for fut in as_completed(futs):
                    try:
                        results.append(fut.result())
                    except Exception as exc:   # noqa: BLE001
                        results.append({"model": futs[fut], "ok": False,
                                        "ms": 0, "error": repr(exc)})
            finally:
                ex.shutdown(wait=False)
            # 测速途中被关闭或切到自定义：整轮结果作废，不写盘、不继续。
            if not default_active():
                return None
            now = int(time.time())
            ok = [r for r in results if r.get("ok")]
            prev = load_gateway_state()
            prev_model = str(prev.get("model") or "")
            if ok:
                ok.sort(key=lambda r: int(r.get("ms") or 0))
                best = ok[0]
                chosen = best
                # 稳定优先：上次选中的这次也通过、且没有明显慢，就继续用它，避免来回换。
                for r in ok:
                    if (r["model"] == prev_model
                            and int(r["ms"]) <= max(int(best["ms"]) * 1.5,
                                                    int(best["ms"]) + 800)):
                        chosen = r
                        break
                state = {
                    "base": DEFAULT_GATEWAY_BASE,
                    "model": chosen["model"],
                    "ms": int(chosen.get("ms") or 0),
                    "tested_at": now,
                    "next_at": now + DEFAULT_TEST_INTERVAL,
                    "results": results,
                    "error": "",
                }
            else:
                errs = [r.get("error") for r in results if r.get("error")]
                state = dict(prev)
                state.update({
                    "base": DEFAULT_GATEWAY_BASE,
                    "tested_at": now,
                    "next_at": now + DEFAULT_TEST_INTERVAL,
                    "results": results,
                    "error": "默认接口测速失败：" + (errs[0] if errs else "没有可用模型"),
                })
                state.setdefault("model", "")
            with _gw_state_lock:
                _save_gateway_state(state)
            return state
        finally:
            _gw_testing = False


def _default_monitor_loop():
    while True:
        try:
            cfg = load_config()
            if not default_active(cfg):
                # 关闭或切到自定义：不测速、不请求，等人再改配置唤醒。
                _gw_wake.wait()
                _gw_wake.clear()
                continue
            st = load_gateway_state()
            now = time.time()
            tested = float(st.get("tested_at") or 0)
            if tested and now < tested + DEFAULT_TEST_INTERVAL:
                _gw_wake.wait(tested + DEFAULT_TEST_INTERVAL - now)
                _gw_wake.clear()
                continue
            _gw_wake.clear()
            run_default_speedtest()
        except Exception:                   # noqa: BLE001 — 守护线程不能死
            time.sleep(30)


def start_default_monitor():
    """面板服务启动时调用；线程只在「开启 + 默认接口」时做测速，其余时间休眠。"""
    global _monitor_enabled, _gw_thread
    _monitor_enabled = True
    with _gw_thread_lock:
        if _gw_thread is not None and _gw_thread.is_alive():
            _gw_wake.set()
            return
        _gw_wake.clear()
        _gw_thread = threading.Thread(target=_default_monitor_loop,
                                      name="ai-default-gateway", daemon=True)
        _gw_thread.start()


def _notify_config_saved():
    if _monitor_enabled:
        _gw_wake.set()


def history_path():
    return os.path.join(os.path.dirname(conf_path()), "ai-history.json")


def _clean_history_items(items):
    out = []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        role = str(it.get("role") or "")
        text = str(it.get("content") or "").strip()
        try:
            ts = float(it.get("ts") or 0)
        except (TypeError, ValueError):
            ts = 0.0
        if role not in ("user", "assistant") or not text:
            continue
        out.append({"role": role, "content": text[:HISTORY_MSG_CHARS], "ts": ts})
    return out


def _load_history_state():
    """读回对话记忆：messages 是原文，summary 是超限后压出来的较早摘要。"""
    try:
        with open(history_path(), encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, ValueError):
        return {"summary": "", "messages": []}
    if not isinstance(raw, dict):
        return {"summary": "", "messages": []}
    summary = raw.get("summary")
    summary = summary.strip()[:CONTEXT_SUMMARY_CHARS] if isinstance(summary, str) else ""
    return {"summary": summary,
            "messages": _clean_history_items(raw.get("messages"))}


def _save_history_state(state):
    messages = _clean_history_items((state or {}).get("messages"))
    summary = str((state or {}).get("summary") or "").strip()[:CONTEXT_SUMMARY_CHARS]
    body = json.dumps({"summary": summary, "messages": messages},
                      ensure_ascii=False, indent=1)
    _atomic_write(history_path(), body + "\n", 0o600)


def load_history(now=None):
    """兼容旧调用：只返回消息原文；摘要由 _load_history_state() 提供。"""
    return _load_history_state()["messages"]


def save_history(items):
    _save_history_state({"summary": "", "messages": items})


def clear_history():
    """"忘掉刚才"：面板按钮走这里，一次清掉引擎记忆/状态和旧摘要原文。"""
    host = _ENGINE_HOST
    if host is not None:
        try:
            host.clear_sync(_engine_storage_dir())
        except Exception:                              # noqa: BLE001
            pass
    else:
        try:
            shutil.rmtree(_engine_storage_dir(), ignore_errors=True)
        except Exception:                              # noqa: BLE001
            pass
    try:
        _save_history_state({"summary": "", "messages": []})
    except OSError:
        pass
    return []


def remember(question, answer):
    """一问一答记进去。失败只影响"下一句还记不记得"，不影响这次回答。"""
    now = time.time()
    with _history_lock:
        state = _load_history_state()
        msgs = state["messages"]
        msgs.append({"role": "user", "content": str(question)[:HISTORY_MSG_CHARS],
                     "ts": now})
        msgs.append({"role": "assistant",
                     "content": str(answer)[:HISTORY_MSG_CHARS], "ts": now})
        state["messages"] = _clean_history_items(msgs)
        try:
            _save_history_state(state)
        except OSError:
            pass


def estimate_tokens(text):
    """保守估算 token：非 ASCII 按 1 字 1 token，ASCII 按 3 字符 1 token。"""
    s = str(text or "")
    wide = sum(1 for ch in s if ord(ch) >= 0x2E80)
    return wide + (len(s) - wide + 2) // 3


def _history_tokens(state, sys_prompt, prompt):
    total = estimate_tokens(sys_prompt) + estimate_tokens(prompt) + 8
    summary = str(state.get("summary") or "")
    if summary:
        total += estimate_tokens(summary) + 16
    for it in state.get("messages") or []:
        total += estimate_tokens(it.get("content")) + 4
    return total


def _tail_by_tokens(text, budget):
    if estimate_tokens(text) <= budget:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi) // 2
        if estimate_tokens(text[mid:]) <= budget:
            hi = mid
        else:
            lo = mid + 1
    return text[lo:]


def _render_history(items):
    lines = []
    for it in items:
        who = "用户" if it.get("role") == "user" else "助手"
        lines.append("%s：%s" % (who, it.get("content") or ""))
    return "\n".join(lines)


CONTEXT_COMPRESS_PROMPT = (
    "你在压缩较早的对话记忆。请合并已有摘要和新增对话，保留用户身份与偏好、"
    "关键事实、正在做的事、已达成的结论和未完成事项；不要编造。"
    "用简洁中文输出一段纯文本摘要，300–500 字，不要 markdown、标题或列表。"
    "只输出摘要正文。"
)


def _summarize_history(model, gateway, url, headers, limit, old_summary, older):
    body = ""
    if old_summary:
        body += "已有摘要：\n%s\n\n" % old_summary
    body += "新增的较早对话：\n" + _render_history(older)
    budget = max(4096, CONTEXT_MAX_TOKENS - estimate_tokens(CONTEXT_COMPRESS_PROMPT) - 1024)
    body = _tail_by_tokens(body, budget)
    payload = {
        "model": model,
        "stream": False,
        "temperature": 0.2,
        "max_tokens": 1000,
        "messages": [
            {"role": "system", "content": CONTEXT_COMPRESS_PROMPT},
            {"role": "user", "content": body},
        ],
    }
    payload.update(_thinking_fields("off", gateway=gateway))
    ok, data, err, _notes = _post_chat(url, headers, payload, limit)
    if not ok:
        return "", err
    msg = ((data.get("choices") or [{}])[0].get("message") or {})
    text = _text_of(msg.get("content")).strip()
    if not text:
        return "", "摘要为空"
    return text[:CONTEXT_SUMMARY_CHARS], ""


def _compress_history(model, gateway, url, headers, limit, state,
                      sys_prompt, prompt):
    """把较早对话压成摘要，最近原文保留在预算内；返回新状态和日志信息。"""
    msgs = list(state.get("messages") or [])
    recent = []
    used = 0
    for it in reversed(msgs):
        cost = estimate_tokens(it.get("content")) + 4
        if recent and used + cost > CONTEXT_RECENT_TOKENS:
            break
        recent.insert(0, it)
        used += cost
    idx = len(msgs) - len(recent)
    while idx > 0 and msgs[idx].get("role") != "user":
        idx -= 1
        recent = msgs[idx:]
    older = msgs[:idx]
    info = {"compressed": True, "before": len(msgs), "summarized": 0}
    summary = str(state.get("summary") or "")
    if older:
        new_summary, err = _summarize_history(
            model, gateway, url, headers, limit, summary, older)
        if new_summary:
            summary = new_summary
            info["summarized"] = len(older)
        else:
            info["fallback"] = True
            info["error"] = str(err or "摘要失败")[:120]
    new_state = {"summary": summary, "messages": recent}
    while (new_state["messages"]
           and _history_tokens(new_state, sys_prompt, prompt) > CONTEXT_MAX_TOKENS):
        new_state["messages"].pop(0)
    if (_history_tokens(new_state, sys_prompt, prompt) > CONTEXT_MAX_TOKENS
            and new_state["summary"]):
        new_state["summary"] = ""
    info["after"] = len(new_state["messages"])
    info["summary"] = bool(new_state["summary"])
    try:
        _save_history_state(new_state)
    except OSError:
        pass
    return new_state, info


def _fit_history_context(model, gateway, url, headers, limit,
                         sys_prompt, prompt):
    """读取历史并在超过 32K 预算时压缩；历史读写加锁防止并发覆盖。"""
    with _history_lock:
        state = _load_history_state()
        if _history_tokens(state, sys_prompt, prompt) <= CONTEXT_MAX_TOKENS:
            return state, {"compressed": False}
        return _compress_history(model, gateway, url, headers, limit, state,
                                 sys_prompt, prompt)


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
    # 老调用方只传 base/key/model：按自定义接口处理，保持兼容。
    if "api_mode" in patch:
        mode = str(patch.get("api_mode") or "").strip().lower()
        if mode in API_MODES:
            cur["api_mode"] = mode
    elif any(k in patch for k in ("base", "key", "model")):
        cur["api_mode"] = "custom"
    for k in ("base", "key", "model", "prompt", "timeout", "enabled",
              "search_mode", "search", "search_engine", "search_key",
              "search_base", "weather_city", "reasoning"):
        if k not in patch:
            continue
        val = str(patch.get(k) or "").strip()
        if k in ("key", "search_key") and not val:
            continue                # 密钥留空=不改，别把掩码写回去
        cur[k] = val
    cur["reasoning"] = think_level(cur)     # 非法值一律落回 off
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
                   for k in ("api_mode", "base", "key", "model", "prompt",
                             "timeout", "enabled", "search_mode", "search",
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
    _notify_config_saved()
    try:
        _notify_engine_config_changed()
    except Exception:                                  # noqa: BLE001
        pass
    return cur


def _mask(key):
    if not key:
        return ""
    if len(key) <= 8:
        return "*" * len(key)
    return key[:4] + "…" + key[-4:]


def _effective_search_mode(cfg):
    """默认网关没有 DeepSeek 服务端搜索工具：server 自动降级为本机检索。"""
    mode = search_mode(cfg)
    if api_mode(cfg) == "default" and mode == "server":
        return "local" if search_on(cfg) else "off"
    return mode


def status(refresh=False):
    """返回配置状态。字段沿用老契约（available / logged_in / account），
    面板与电视端都不用改调用方式。"""
    cfg = load_config()
    on = enabled(cfg)
    mode = api_mode(cfg)
    gst = load_gateway_state()
    gw_model = str(gst.get("model") or "")
    if mode == "default":
        base, model = DEFAULT_GATEWAY_BASE, gw_model
        ok = bool(on and model)
        if not on:
            err = "AI 助手已在面板关闭"
        elif not model:
            err = str(gst.get("error") or "默认接口正在测速选模型")
        else:
            err = ""
        key_orphaned = False
    else:
        base, model = cfg["base"], cfg["model"]
        ok = bool(on and base and model)
        if not on:
            err = "AI 助手已在面板关闭"
        elif not base:
            err = "还没填接口地址（面板「AI 助手」里填 OpenAI 兼容的 /v1 地址）"
        elif not model:
            err = "还没填模型名"
        elif cfg["key"] and not key_for(cfg, cfg["base"]):
            err = "接口地址换过主机，已存的密钥不再跟着走，请重新填一次密钥"
        else:
            err = ""
        key_orphaned = bool(cfg["key"]) and not key_for(cfg, cfg["base"])
    return {"available": ok, "configured": ok, "logged_in": ok,
            "enabled": on, "api_mode": mode,
            "search_mode": _effective_search_mode(cfg),
            "account": model, "model": model, "base": base,
            "custom_base": cfg["base"], "custom_model": cfg["model"],
            "key": _mask(cfg["key"]),
            "has_key": bool(cfg["key"]), "prompt": cfg["prompt"],
            "key_orphaned": key_orphaned,
            "timeout": cfg["timeout"], "error": err,
            "reasoning": think_level(cfg),
            "search": search_on(cfg), "search_engine": cfg["search_engine"] or "auto",
            "search_base": cfg["search_base"],
            "has_search_key": bool(cfg["search_key"]),
            "search_key": _mask(cfg["search_key"]),
            "weather_city": cfg["weather_city"],
            "default_model": gw_model,
            "default_ms": int(gst.get("ms") or 0),
            "default_tested_at": int(gst.get("tested_at") or 0),
            "default_next_at": int(gst.get("next_at") or 0),
            "default_testing": default_testing(),
            "default_error": str(gst.get("error") or "")}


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
            has_think = any(k in payload for k in ("reasoning_effort", "thinking", "reasoning"))
            if (exc.code == 400 and has_think and _rejects_think_arg(err_body)
                    and attempt + 1 < attempts):
                payload.pop("reasoning_effort", None)
                payload.pop("thinking", None)
                payload.pop("reasoning", None)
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
THINK_DEFAULT = "off"


def think_level(cfg=None):
    """取思考强度。缺省、写错一律落回 off —— 默认关闭思考。"""
    cfg = cfg if isinstance(cfg, dict) else load_config()
    val = str(cfg.get("reasoning") or "").strip().lower()
    return val if val in THINK_LEVELS else THINK_DEFAULT


def _thinking_fields(level, gateway=False):
    """思考强度 → chat/completions 请求体里要加的字段。

    Kilo 网关（OpenRouter 兼容）用 reasoning.enabled=false 关思考；DeepSeek 等
    自定义接口沿用 thinking.type=disabled。
    """
    level = level if level in THINK_LEVELS else THINK_DEFAULT
    if level in ("low", "medium", "high"):
        return {"reasoning_effort": level}
    if level == "off":
        if gateway:
            return {"reasoning": {"enabled": False}}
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


def _wait_default_model(timeout=15.0):
    """默认接口还没选好模型时等后台测速一轮；非面板进程则同步测一轮。"""
    st = load_gateway_state()
    if st.get("model"):
        return str(st["model"])
    if not default_active():
        return ""
    if not _monitor_enabled:
        run_default_speedtest()
        return str(load_gateway_state().get("model") or "")
    _gw_wake.set()
    deadline = time.time() + timeout
    while time.time() < deadline and default_active():
        st = load_gateway_state()
        if st.get("model"):
            return str(st["model"])
        if (int(st.get("tested_at") or 0) and not default_testing()):
            break
        time.sleep(0.2)
    return str(load_gateway_state().get("model") or "")


def _ask_direct(prompt, timeout=None, sys_prompt=None, search=None, use_history=True,
                **_ignored):
    """直接单次调用接口（语音路由与无历史探测用）。

    ok=False 时 text 是给人看的原因；meta 里只有耗时、字数、模型，面板拿它
    显示「2.3 秒 / 86 字」。search=False 给 route() 用：让它专心判断指令，
    不必为一句「打开音乐」去联网。
    """
    cfg = load_config()
    if not enabled(cfg):
        return (False, "AI 助手已在面板关闭",
                {"disabled": True, "seconds": 0.0, "chars": 0})
    kind = api_mode(cfg)
    if kind == "default":
        base = DEFAULT_GATEWAY_BASE
        model = _wait_default_model()
        if not model:
            return False, status()["error"] or "默认接口正在测速选模型，请稍后再试", {}
    else:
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
    if search is None:
        mode = search_mode(cfg)
        # 默认网关没有 DeepSeek 服务端搜索：只在确实要新鲜信息时走本机检索，
        # 普通闲聊不联网，避免每次提问都等检索拖慢回答。
        if kind == "default" and mode == "server":
            mode = ("local" if (search_on(cfg) and _needs_fresh(prompt) and not live)
                    else "off")
    else:
        mode = "server" if search else "off"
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
    headers = {"Content-Type": "application/json; charset=utf-8",
               "Accept": "application/json"}
    key = "" if kind == "default" else key_for(cfg, base)
    if key:
        headers["Authorization"] = "Bearer " + key
    elif kind != "default" and cfg["key"]:
        # 有 Key，但它属于另一台主机：宁可这次答不出来，也不把它送出去。
        return (False,
                "接口地址已经不是填密钥时那一台了（%s），已存的 Key 不会带来。"
                "请在面板「AI 助手」里重新填一次地址和密钥。"
                % (_host_of(base) or base), {})
    started = time.time()

    # 多轮：保留到 32K 上下文预算；超限时让当前模型压缩较早对话为摘要。
    # route() 走 use_history=False —— 判指令不需要上下文，带了只会更爱跑偏。
    hist_state = {"summary": "", "messages": []}
    ctx_info = {"limit": CONTEXT_MAX_TOKENS}
    if use_history:
        hist_state, cinfo = _fit_history_context(
            model, kind == "default", url, headers, limit, sys_prompt, prompt)
        ctx_info.update(cinfo)
    hist = hist_state["messages"]
    ctx_info["tokens"] = _history_tokens(hist_state, sys_prompt, prompt)
    system_content = sys_prompt
    if hist_state.get("summary"):
        system_content = (sys_prompt
                          + "\n\n更早对话摘要（供延续上下文，不要复述）：\n"
                          + hist_state["summary"])
    payload = {
        "model": model,
        "stream": False,
        "messages": ([{"role": "system", "content": system_content}]
                     + [{"role": it["role"], "content": it["content"]}
                        for it in hist]
                     + [{"role": "user", "content": prompt}]),
    }
    payload.update(_thinking_fields(level, gateway=(kind == "default")))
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
    ok, data, err, notes = _post_chat(url, headers, payload, limit)
    dropped = dict(notes or {})       # 累计：后面还可能再发几次
    if not ok:
        return False, err, {}
    usage = _usage_of(data)

    # 上游不认 tools（大部分中转、Ollama）：退回本机检索，把资料拼进提示词。
    if notes.get("dropped_tools") and mode == "server":
        ctx, lmeta = _search_context(cfg, prompt)
        if ctx:
            payload["messages"][0]["content"] = system_content + "\n\n" + ctx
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
            "usage": usage, "mood": mood,
            "turns": sum(1 for it in hist if it.get("role") == "user"),
            "context": ctx_info}
    return True, text, meta


# ---- AI Character Engine 适配层 ------------------------------------------
# 角色、记忆、情绪和状态持久化交给开源项目 ai-character-engine；
# 本模块继续负责面板/语音入口、Kilo 默认网关、自定义 API、联网与思考开关。
ENGINE_DIR_NAME = "ai-character-engine"
ENGINE_ID = "ai-character-engine"
ENGINE_VERSION = "1.6.0"
ENGINE_BACKGROUND_WORKERS = ("emotion", "mood", "memory", "summary")
_ENGINE_ROOT = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "native", ENGINE_DIR_NAME)
_ENGINE_IMPORT_ERROR = None
_ENGINE_SYMBOLS = None
_ENGINE_HOST = None
_ENGINE_HOST_LOCK = threading.Lock()


def _engine_storage_dir():
    return os.path.join(os.path.dirname(conf_path()), "ai_character")


def _load_engine_symbols():
    """按需加载随包内置的 ai_character_engine，避免拖慢面板冷启动。"""
    global _ENGINE_SYMBOLS, _ENGINE_IMPORT_ERROR
    if _ENGINE_SYMBOLS is not None:
        return _ENGINE_SYMBOLS
    if _ENGINE_IMPORT_ERROR is not None:
        raise RuntimeError(_ENGINE_IMPORT_ERROR)
    try:
        if _ENGINE_ROOT not in sys.path:
            sys.path.insert(0, _ENGINE_ROOT)
        from ai_character_engine.character.profile import CharacterProfile
        from ai_character_engine.companion import (
            CharacterCompanion, CompanionSettings,
        )
        from ai_character_engine.context.builder import ContextBuilder
        from ai_character_engine.context.budget import ContextBudget
        from ai_character_engine.llm.models import LLMResponse
    except Exception as exc:                           # noqa: BLE001
        _ENGINE_IMPORT_ERROR = "AI Character Engine 没加载：%r" % (exc,)
        raise RuntimeError(_ENGINE_IMPORT_ERROR) from exc
    _ENGINE_SYMBOLS = {
        "CharacterProfile": CharacterProfile,
        "CharacterCompanion": CharacterCompanion,
        "CompanionSettings": CompanionSettings,
        "ContextBuilder": ContextBuilder,
        "ContextBudget": ContextBudget,
        "LLMResponse": LLMResponse,
    }
    return _ENGINE_SYMBOLS


def _engine_profile(CharacterProfile, custom_prompt):
    custom = str(custom_prompt or "").strip()
    if custom:
        return CharacterProfile(id="douya", name="豆芽", description=custom)
    return CharacterProfile(
        id="douya",
        name="豆芽",
        description=(
            "住在用户电视桌面上的一个小女孩：有点懒、话不多，被问了才认真答，"
            "不主动凑热闹，也不装可爱。回答语音提问，只回答问题本身：不要执行操作、"
            "不要读写文件、不要给与本机系统有关的命令步骤。"
        ),
        personality=["有点懒", "话不多", "被问了才认真答", "不主动凑热闹", "不装可爱"],
        speaking_style=[
            "正文 60 字以内（气泡只有三行），纯文本，不要 markdown、不要列表、不要分点",
            "直接说内容，不要「好的」「当然」「让我来看看」这类开场，也不要复述问题",
        ],
        rules=[
            "开头必须先给一个情绪标签，只能从 [mood:happy]、[mood:think]、"
            "[mood:calm] 里挑一个——有意思、被夸、轻松的话题用 happy，"
            "需要想一下、比较、算数用 think，其余用 calm。"
        ],
    )


def _engine_mood_to_tv(emotion):
    e = str(emotion or "").strip().lower()
    if e in ("happy", "joyful", "excited", "glad", "pleased"):
        return "happy"
    if e in ("sad", "angry", "worried", "embarrassed", "surprised",
             "anxious", "upset", "lonely"):
        return "think"
    return "calm"


def _extract_reply_mood(raw_text, emotion):
    """兼容豆芽的 [mood:xxx] 前缀；没写标签时用引擎当前情绪兜底。"""
    raw = str(raw_text or "").strip()
    if raw and re.search(r"[\[【(（]\s*mood\s*[:：]", raw, re.I):
        mood, body = parse_mood(raw)
        return mood, body or raw
    return _engine_mood_to_tv(emotion), raw


def _strip_reply_mood(raw_text):
    body = parse_mood(raw_text)[1]
    return body or str(raw_text or "").strip()


class _EngineLLM:
    """把引擎的 LLMClient.generate() 接到现有 Kilo / 自定义 OpenAI 兼容接口。

    复用 _post_chat() 的兼容降级（不认思考参数/联网工具时摘掉重发），
    不引入 openai / python-dotenv 依赖。
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._cfg = {}
        self._url = ""
        self._headers = {}
        self._model = ""
        self._gateway = False
        self._level = "off"
        self._limit = float(DEFAULT_TIMEOUT)
        self._mode = "off"
        self._use_tools = False
        self._has_live = False
        self._prompt = ""
        self._fg = {}

    def configure_turn(self, cfg, *, url, headers, model, gateway, limit,
                       mode, use_tools, has_live, prompt):
        with self._lock:
            self._cfg = dict(cfg or {})
            self._url = url
            self._headers = dict(headers or {})
            self._model = model
            self._gateway = bool(gateway)
            self._level = think_level(cfg)
            try:
                self._limit = float(limit or DEFAULT_TIMEOUT)
            except (TypeError, ValueError):
                self._limit = float(DEFAULT_TIMEOUT)
            self._mode = mode or "off"
            self._use_tools = bool(use_tools)
            self._has_live = bool(has_live)
            self._prompt = str(prompt or "")
            self._fg = {
                "usage": {}, "dropped_think": False, "search_mode": self._mode,
                "retried": False, "searched": False, "calls": 0,
                "citations": [], "error": "",
            }

    def foreground_meta(self):
        with self._lock:
            return dict(self._fg or {})

    def _snapshot(self):
        with self._lock:
            return (dict(self._cfg), self._url, dict(self._headers),
                    self._model, self._gateway, self._level, self._limit,
                    self._mode, self._use_tools, self._has_live,
                    self._prompt)

    @staticmethod
    def _is_foreground(messages):
        if not messages:
            return False
        first = messages[0]
        if getattr(first, "role", "") != "system":
            return False
        content = str(getattr(first, "content", "") or "")
        return content.startswith("You are ") and "Character description:" in content

    @staticmethod
    def _to_openai(messages):
        """转换成 OpenAI chat 消息；引擎的私有状态注记并入 system 消息。

        一些 OpenAI 兼容服务不接受额外 system 或 event 角色，合并后更稳；
        豆芽的 system 提示里仍保留「Character context」原文供模型参考。
        """
        system_parts = []
        out = []
        for m in messages:
            role = str(getattr(m, "role", "user") or "user")
            content = str(getattr(m, "content", "") or "")
            if role == "system":
                system_parts.append(content)
                continue
            if role == "user" and content.startswith("Character context for this turn."):
                # 引擎按 transcript 布局把私有状态注记插在最新消息前；并入
                # 唯一 system 消息，兼容要求单 system 的接口和旧调试契约。
                system_parts.append(content)
                continue
            if role == "event":
                out.append({"role": "user", "content": "[环境事件] " + content})
            elif role == "tool":
                tr = getattr(m, "tool_result", None)
                text = str(getattr(tr, "output", "") or content)
                out.append({"role": "user", "content": "[工具结果] " + text})
            elif role == "assistant":
                out.append({"role": "assistant", "content": content})
            else:
                out.append({"role": "user", "content": content})
        system_text = "\n\n".join(x for x in system_parts if x.strip())
        return [{"role": "system", "content": system_text}] + out

    @staticmethod
    def _payload(messages, model, level, gateway, tools=False):
        payload = {
            "model": model,
            "stream": False,
            "messages": messages,
        }
        payload.update(_thinking_fields(level, gateway=gateway))
        if tools:
            payload["tools"] = [dict(SERVER_SEARCH_TOOL)]
            if level == "off":
                # thinking=disabled 会把服务端工具一并关掉，显式摆回 auto。
                payload["tool_choice"] = "auto"
        return payload

    def _generate_sync(self, messages, tools=None):
        (cfg, url, headers, model, gateway, level, limit, mode,
         use_tools, has_live, prompt) = self._snapshot()
        foreground = self._is_foreground(messages)
        openai_msgs = self._to_openai(messages)
        # 只有前台回复才带联网工具；后台记忆/情绪提取保持纯 JSON 任务。
        tools_on = bool(foreground and use_tools)
        payload = self._payload(openai_msgs, model, level, gateway, tools=tools_on)
        ok, data, err, notes = _post_chat(url, headers, payload, limit)
        dropped_think = bool((notes or {}).get("dropped_think"))
        dropped_tools = bool((notes or {}).get("dropped_tools"))
        usage = {}
        search_mode = mode
        searched = False
        calls = 0
        cites = []
        retried = False

        if dropped_tools and foreground and mode == "server":
            # 上游不认 tools（多数中转、Ollama）：退回本机检索补进系统提示。
            ctx, lmeta = ("", {})
            try:
                ctx, lmeta = _search_context(cfg, prompt)
            except Exception:                          # noqa: BLE001
                ctx, lmeta = "", {}
            if ctx:
                msgs2 = [dict(m) for m in openai_msgs]
                msgs2[0]["content"] = msgs2[0].get("content", "") + "\n\n" + ctx
                payload2 = self._payload(msgs2, model, level, gateway, tools=False)
                ok2, data2, err2, notes2 = _post_chat(
                    url, headers, payload2, limit)
                dropped_think = dropped_think or bool(
                    (notes2 or {}).get("dropped_think"))
                if ok2:
                    ok, data, err = ok2, data2, err2
                    usage = _usage_add(usage, _usage_of(data))
                    search_mode = "local-fallback"
                    lmeta = dict(lmeta or {})
                else:
                    ok, err = False, err2
            else:
                search_mode = "server-unsupported"
            # 已经走过本机检索回退，不再触发下方「先联网」补问。
            tools_on = False

        if not ok:
            if foreground:
                with self._lock:
                    self._fg["error"] = str(err or "接口请求失败")
                    self._fg["search_mode"] = search_mode
                    self._fg["dropped_think"] = dropped_think
            raise RuntimeError(str(err or "接口请求失败"))

        usage = _usage_add(usage, _usage_of(data))
        msg = ((data.get("choices") or [{}])[0].get("message") or {})
        text = _text_of(msg.get("content"))
        server_calls = msg.get("server_tool_calls") or []
        cites = _citations_of(msg)
        calls = len(server_calls)
        searched = bool(server_calls)

        # 服务端一次都没搜、问题又要新鲜信息 → 补问一次，明说要联网。
        if (foreground and tools_on and mode == "server" and not calls
                and not cites and not has_live
                and _needs_fresh(prompt)):
            msgs2 = [dict(m) for m in openai_msgs]
            for m in reversed(msgs2):
                if m.get("role") == "user":
                    m["content"] = (
                        "先联网搜索确认最新信息，再简短回答（不超过 60 字）："
                        + str(m.get("content") or ""))
                    break
            payload2 = self._payload(msgs2, model, level, gateway, tools=True)
            ok2, data2, err2, notes2 = _post_chat(
                url, headers, payload2, limit)
            dropped_think = dropped_think or bool(
                (notes2 or {}).get("dropped_think"))
            retried = True
            if ok2:
                usage = _usage_add(usage, _usage_of(data2))
                data = data2
                msg = ((data.get("choices") or [{}])[0].get("message") or {})
                text = _text_of(msg.get("content"))
                server_calls = msg.get("server_tool_calls") or []
                cites = _citations_of(msg)
                calls = len(server_calls)
                searched = bool(server_calls)

        if foreground:
            with self._lock:
                self._fg["usage"] = _usage_add(self._fg.get("usage") or {}, usage)
                self._fg["dropped_think"] = (
                    bool(self._fg.get("dropped_think")) or dropped_think)
                self._fg["search_mode"] = search_mode
                self._fg["retried"] = bool(self._fg.get("retried")) or retried
                self._fg["searched"] = searched
                self._fg["calls"] = calls
                self._fg["citations"] = cites

        if not text:
            err_obj = data.get("error") if isinstance(data, dict) else None
            if isinstance(err_obj, dict):
                err_obj = err_obj.get("message") or json.dumps(
                    err_obj, ensure_ascii=False)
            err = "接口没有返回内容：%s" % (str(err_obj or "空的 choices")[:200])
            if foreground:
                with self._lock:
                    self._fg["error"] = err
            raise RuntimeError(err)

        LLMResponse = _ENGINE_SYMBOLS["LLMResponse"]
        return LLMResponse(
            text=text,
            model=model,
            input_tokens=int(usage.get("prompt") or 0),
            output_tokens=int(usage.get("completion") or 0),
            metadata={
                "foreground": foreground,
                "search_mode": search_mode,
                "searched": searched,
                "calls": calls,
                "citations": cites,
                "retried": retried,
                "dropped_think": dropped_think,
                "usage": usage,
            },
        )

    async def generate(self, messages, *, tools=None):
        return await asyncio.to_thread(self._generate_sync, messages, tools)


class _CharacterEngineHost:
    """常驻后台事件循环，串行驱动 CharacterCompanion 并持久化状态。"""

    def __init__(self):
        self._loop = None
        self._thread = None
        self._loop_ready = threading.Event()
        self._loop_lock = threading.Lock()
        self._companion = None
        self._adapter = None
        self._builder = None
        self._key = None
        self._op_lock = None
        self._close_done = threading.Event()

    def _ensure_loop(self):
        with self._loop_lock:
            if self._loop is not None and self._loop.is_running():
                return self._loop
            self._loop_ready.clear()

            def run():
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                self._loop = loop
                self._loop_ready.set()
                loop.run_forever()

            self._thread = threading.Thread(
                target=run, name="ai-character-engine", daemon=True)
            self._thread.start()
            if not self._loop_ready.wait(5.0) or self._loop is None:
                raise RuntimeError("AI Character Engine 后台循环没启动")
            return self._loop

    def _make_context_builder(self, eng):
        Base = eng["ContextBuilder"]
        Budget = eng["ContextBudget"]

        class _TVContextBuilder(Base):
            def __init__(self):
                super().__init__(budget=Budget(
                    context_window_tokens=CONTEXT_MAX_TOKENS,
                    reserved_output_tokens=2048,
                    recent_history_target_tokens=CONTEXT_RECENT_TOKENS,
                    max_memory_tokens=4096,
                    max_belief_tokens=1024,
                    max_goal_tokens=1024,
                ))
                self.host_note = ""

            def build_system_prompt(self, character, state=None):
                base = super().build_system_prompt(character, state)
                if self.host_note:
                    return base + "\n\n" + self.host_note
                return base

        return _TVContextBuilder()

    async def _close_current(self):
        comp = self._companion
        self._companion = None
        self._adapter = None
        self._builder = None
        self._key = None
        if comp is not None:
            try:
                comp.retire()
                await comp.close()
            except Exception:                          # noqa: BLE001
                pass

    async def _ensure_companion(self, cfg, limit):
        eng = _load_engine_symbols()
        storage = _engine_storage_dir()
        prompt = str(cfg.get("prompt") or "")
        key = (storage, prompt)
        if self._companion is not None and self._key == key:
            return
        await self._close_current()
        os.makedirs(storage, exist_ok=True)
        adapter = _EngineLLM()
        builder = self._make_context_builder(eng)
        profile = _engine_profile(eng["CharacterProfile"], prompt)
        Settings = eng["CompanionSettings"]
        settings = Settings(
            emotion_every=1,
            reply_check_every=0,
            mood_every=2,
            memory_every=2,
            memory_conflicts=False,
            goal_every=0,
            reflection_every=0,
            summary_every=6,
            self_memory_every=0,
            user_state_every=0,
            diary_every_hours=0,
            character_development=False,
            call_timeout_seconds=150.0,
            foreground_patience_seconds=30.0,
            max_history_messages=40,
            memories_recalled=40,
            conversations_kept=4,
            language="中文",
        )
        # 只开启记忆/情绪所需的后台认知，避免免费网关每轮被大量额外请求淹没。
        background = {name: adapter for name in ENGINE_BACKGROUND_WORKERS}
        comp = eng["CharacterCompanion"](
            character=profile,
            llm=adapter,
            background_llm=background,
            storage_dir=storage,
            settings=settings,
            context_builder=builder,
        )
        self._companion = comp
        self._adapter = adapter
        self._builder = builder
        self._key = key

    async def _ask_async(self, cfg, prompt, host_note, mode, use_tools,
                         has_live, base, model, kind, url, headers, limit):
        if self._op_lock is None:
            self._op_lock = asyncio.Lock()
        async with self._op_lock:
            await self._ensure_companion(cfg, limit)
            comp = self._companion
            adapter = self._adapter
            builder = self._builder
            adapter.configure_turn(
                cfg, url=url, headers=headers, model=model,
                gateway=(kind == "default"), limit=limit, mode=mode,
                use_tools=use_tools, has_live=has_live, prompt=prompt,
            )

            def set_note():
                builder.host_note = host_note

            set_note()
            try:
                result = await comp.reply(
                    prompt,
                    conversation_id="tv",
                    remember_as=_strip_reply_mood,
                    before_turn=set_note,
                )
            except Exception as exc:                   # noqa: BLE001
                fg = adapter.foreground_meta()
                err = fg.get("error") or ("AI 助手出错：%s" % str(exc)[:200])
                return {"ok": False, "error": err, "meta": {}}

            snap = comp.snapshot()
            raw = str(result.text or "")
            mood, text = _extract_reply_mood(raw, snap.emotion)
            trace = result.context_trace
            dropped_hist = int(getattr(trace, "dropped_history_messages", 0) or 0)
            dropped_mem = int(getattr(trace, "dropped_memories", 0) or 0)
            included_hist = int(getattr(trace, "included_history_messages", 0) or 0)
            recalls = result.retrieved_memories or ()
            has_summary = any(
                getattr(getattr(rm, "record", None), "kind", "")
                == "conversation_summary" for rm in recalls
            )
            context_info = {
                "limit": CONTEXT_MAX_TOKENS,
                "tokens": int(getattr(trace, "estimated_total_tokens", 0) or 0),
                "compressed": dropped_hist > 0 or dropped_mem > 0,
                "summarized": dropped_hist,
                "summary": has_summary,
                "included_history_messages": included_hist,
                "included_memories": int(getattr(trace, "included_memories", 0) or 0),
            }
            fg = adapter.foreground_meta()
            fg["emotion"] = snap.emotion
            fg["context"] = context_info
            fg["turns"] = max(0, included_hist // 3)
            return {"ok": True, "text": text, "mood": mood, "meta": fg}

    def ask_sync(self, cfg, prompt, host_note, mode, use_tools, has_live,
                 base, model, kind, url, headers, limit, wait_timeout):
        start = time.time()
        try:
            loop = self._ensure_loop()
        except Exception as exc:                       # noqa: BLE001
            return False, str(exc), {}
        fut = asyncio.run_coroutine_threadsafe(
            self._ask_async(cfg, prompt, host_note, mode, use_tools,
                            has_live, base, model, kind, url, headers, limit),
            loop)
        try:
            res = fut.result(timeout=wait_timeout)
        except Exception as exc:                       # noqa: BLE001
            try:
                if not fut.done():
                    fut.cancel()
            except Exception:                          # noqa: BLE001
                pass
            if exc.__class__.__name__ in (
                    "TimeoutError", "concurrent.futures.TimeoutError"):
                msg = "回答超时（%.0f 秒），模型可能太慢或网络不通。" % wait_timeout
            else:
                msg = "AI 助手出错：%s" % str(exc)[:200]
            return False, msg, {"seconds": round(time.time() - start, 1)}

        if not res.get("ok"):
            meta = {"seconds": round(time.time() - start, 1)}
            meta.update(res.get("meta") or {})
            return False, res.get("error") or "AI 助手出错", meta

        fg = res.get("meta") or {}
        smeta = {"mode": fg.get("search_mode") or mode,
                 "tools": bool(use_tools)}
        if fg.get("retried"):
            smeta["retried"] = True
        if smeta["mode"] == "server":
            smeta.update({
                "searched": bool(fg.get("searched")),
                "calls": int(fg.get("calls") or 0),
                "citations": list(fg.get("citations") or []),
            })
        elif smeta["mode"] == "local-fallback":
            smeta["searched"] = True
        level = think_level(cfg)
        level_used = "auto" if fg.get("dropped_think") else level
        usage = dict(fg.get("usage") or {})
        meta = {
            "seconds": round(time.time() - start, 1),
            "chars": len(res.get("text") or ""),
            "stopped": "http",
            "model": model,
            "reasoning": level_used,
            "search": smeta,
            "usage": usage,
            "mood": res.get("mood") or "calm",
            "turns": int(fg.get("turns") or 0),
            "context": fg.get("context") or {"limit": CONTEXT_MAX_TOKENS},
            "engine": ENGINE_ID,
        }
        return True, res.get("text") or "", meta

    async def _retire_async(self):
        if self._op_lock is None:
            self._op_lock = asyncio.Lock()
        async with self._op_lock:
            await self._close_current()

    def request_retire(self):
        """配置变更/关闭时取消在跑的后台认知任务；下次提问再懒加载新配置。"""
        loop = self._loop
        if loop is None or not loop.is_running():
            return
        try:
            asyncio.run_coroutine_threadsafe(self._retire_async(), loop)
        except Exception:                              # noqa: BLE001
            pass

    async def _clear_async(self, storage):
        if self._op_lock is None:
            self._op_lock = asyncio.Lock()
        async with self._op_lock:
            await self._close_current()
            shutil.rmtree(storage, ignore_errors=True)

    def clear_sync(self, storage):
        loop = self._loop
        if loop is not None and loop.is_running():
            try:
                fut = asyncio.run_coroutine_threadsafe(
                    self._clear_async(storage), loop)
                fut.result(timeout=15.0)
                return
            except Exception:                          # noqa: BLE001
                pass
        shutil.rmtree(storage, ignore_errors=True)

    async def _close_async(self):
        try:
            if self._op_lock is None:
                self._op_lock = asyncio.Lock()
            async with self._op_lock:
                await self._close_current()
        finally:
            self._close_done.set()
            asyncio.get_running_loop().stop()

    def close_sync(self):
        loop = self._loop
        if loop is not None and loop.is_running():
            self._close_done.clear()
            try:
                asyncio.run_coroutine_threadsafe(self._close_async(), loop)
                self._close_done.wait(5.0)
                if self._thread is not None:
                    self._thread.join(timeout=1.0)
            except Exception:                          # noqa: BLE001
                pass


def _get_engine_host():
    global _ENGINE_HOST
    with _ENGINE_HOST_LOCK:
        if _ENGINE_HOST is None:
            _ENGINE_HOST = _CharacterEngineHost()
        return _ENGINE_HOST


def _notify_engine_config_changed():
    host = _ENGINE_HOST
    if host is not None:
        host.request_retire()


def shutdown_engine():
    """测试/进程收尾用：关闭后台事件循环与角色引擎。"""
    global _ENGINE_HOST
    with _ENGINE_HOST_LOCK:
        host = _ENGINE_HOST
        _ENGINE_HOST = None
    if host is not None:
        host.close_sync()


def ask(prompt, timeout=None, sys_prompt=None, search=None, use_history=True,
        **_ignored):
    """AI 助手问答：多轮角色/记忆/状态走 AI Character Engine。

    返回 (ok, text, meta)，保持面板/语音既有契约；route() 与无历史探测
    仍走 _ask_direct() 单次直连，避免把指令判定写进角色记忆。
    """
    if sys_prompt or not use_history:
        return _ask_direct(prompt, timeout=timeout, sys_prompt=sys_prompt,
                           search=search, use_history=use_history, **_ignored)
    try:
        cfg = load_config()
        if not enabled(cfg):
            return (False, "AI 助手已在面板关闭",
                    {"disabled": True, "seconds": 0.0, "chars": 0})
        kind = api_mode(cfg)
        if kind == "default":
            base = DEFAULT_GATEWAY_BASE
            model = _wait_default_model()
            if not model:
                return (False, status()["error"] or "默认接口正在测速选模型，请稍后再试", {})
        else:
            base, model = cfg["base"], cfg["model"]
            if not base or not model:
                return (False, status()["error"] or "AI 助手还没配置接口地址和模型", {})
        url = _endpoint(base)
        headers = {"Content-Type": "application/json; charset=utf-8",
                   "Accept": "application/json"}
        key = "" if kind == "default" else key_for(cfg, base)
        if key:
            headers["Authorization"] = "Bearer " + key
        elif kind != "default" and cfg["key"]:
            return (False,
                    "接口地址已经不是填密钥时那一台了（%s），已存的 Key 不会带来。"
                    "请在面板「AI 助手」里重新填一次地址和密钥。"
                    % (_host_of(base) or base), {})
        live = ""
        today = ""
        if search is not False:
            today = _today_line()
            live = _weather_line(cfg, prompt)
        level = think_level(cfg)
        if search is None:
            mode = search_mode(cfg)
            if kind == "default" and mode == "server":
                mode = ("local" if (search_on(cfg) and _needs_fresh(prompt) and not live)
                        else "off")
        else:
            mode = "server" if search else "off"
        host_note = today
        if live:
            host_note = (host_note + "\n本机刚取到的实况（以此为准，不要采用搜索里的旧天气）："
                         + live
                         + "\n天气问题就照着上面这句复述：温度、天气现象、湿度、体感、"
                           "今天的区间和降水概率都用上面的数字，不要改写，也不要补上面"
                           "没给的数字；最多再加一句穿衣或带伞的提醒。")
            host_note = host_note.strip()
        elif mode == "local":
            ctx, _lmeta = _search_context(cfg, prompt)
            if ctx:
                host_note = (host_note + "\n\n" + ctx).strip()
        try:
            limit = float(cfg["timeout"] or 0) or float(timeout or DEFAULT_TIMEOUT)
        except (TypeError, ValueError):
            limit = float(timeout or DEFAULT_TIMEOUT)
        use_tools = bool(mode == "server" and _needs_fresh(prompt) and not live)
        host = _get_engine_host()
        wait_timeout = max(5.0, limit + 15.0)
        return host.ask_sync(
            cfg, prompt, host_note, mode, use_tools, bool(live),
            base, model, kind, url, headers, limit, wait_timeout)
    except Exception as exc:                           # noqa: BLE001
        return False, "AI 助手出错：%s" % str(exc)[:200], {}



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
    ok, text, meta = ask(prompt, timeout=timeout,
                         sys_prompt=sys_prompt, search=False,
                         use_history=False)
    if not ok:
        return False, {"kind": "error", "text": text}, meta
    payload = _parse_route(text)
    if payload is None:
        payload = {"kind": "answer", "text": text}
    meta = dict(meta or {})
    meta.pop("chars", None)
    return True, payload, meta
