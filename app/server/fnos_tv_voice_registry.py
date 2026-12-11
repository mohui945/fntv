#!/usr/bin/env python3
"""电视桌面语音能力声明（voice declaration）：一套 schema，三处来源共用。

设计目标：桌面不认识任何具体应用名。谁想被语音搜内容，就按这份 schema 在
tv_apps.json 的条目里挂一个 voice 字段（安装时由应用自己 POST 进来，面板也可
手填/查看），启动器只按声明路由：

    "voice": {
        "kinds":    ["video"],                    # 没点名品类时，「播放X」默认落到谁
        "keywords": ["短剧", "红果"],              # 说这些词 → 本应用
        "detect":   ["fn-hongguo-tv"],            # 命令行片段：判断「它现在开着」
        "search":   {                             # 「搜/播放 某个词」怎么落地
            "run":     "/usr/local/bin/xxx",      # 可选，缺省用磁贴的 cmd
            "args":    ["--search", "{q}"],       # 落地方式一：拼启动参数
            "socket":  "/tmp/xxx-{uid}.sock",     # 落地方式二：应用在跑就往这推一行 JSON
            "payload": {"search": "{q}"},
            "http":    "http://127.0.0.1:18632/api/voice/search",   # 落地方式三：HTTP
            "timeout": 3
        },
        "roam":     {"args": ["--roam"], ...},    # 「随便放点」这类不带词的动作
        "pages":    {"favorites": {"words": ["我的收藏"], "args": ["--page", "favorites"]}}
    }

三种落地方式的优先级：应用已经在跑且有 socket → socket；有 http → http；
否则有 args → 换进程起（run/cmd + args）。都没有就只把应用打开。

这个模块必须零依赖（只用标准库）、任何输入都不抛异常：清单是用户能手改的，
写坏一个字都不能让桌面起不来。
"""
from __future__ import annotations

import json
import re
import shlex
from urllib.parse import urlparse

VOICE_VERSION = 1

# socket/http 目标只允许本机回环：语音是本地能力，声明里写外网地址是错误用法，
# 也免得清单被改成往外部主机发请求（面板改清单是网页接口，考虑被 CSRF）。
_LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")

# 「播放/搜/打开」这类动词，匹配关键词后从查询词里剥掉
_VERBS = (
    "请", "帮我", "给我", "我要", "我想要", "我想", "麻烦",
    "打开", "启动", "进入", "切到", "切换到", "跳到", "去",
    "播放", "放一首", "放个", "放", "看", "听", "来一首", "来首", "来",
    "搜索", "搜一下", "搜", "查找", "查一下", "找一下", "找",
    "里面", "里", "上", "在", "把", "给我放", "给我搜",
)
# 关键词之后还可能挂着「搜/找」这类词（「红果搜赵传」）。这里只剥「检索」动词
# 和连接词——「看/听/来/去/上」这类不能动：歌名、片名常以它们开头
# （「听见下雨的声音」剥掉「听」就毁了）。
_SEARCH_LEAD = ("搜一下", "搜索", "搜", "查找", "查一下", "查",
                "找一下", "找", "里面", "里", "在", "把", "的", "给我搜", "给我找")
_TAILS = ("吧", "啊", "呀", "呢", "一下", "看看", "的", "。", "，", ",", ".", "?", "？", "!", "！")


def _s(v):
    return v.strip() if isinstance(v, str) else ""


def _words(v):
    """字符串数组，去空去重，保持原顺序。"""
    out = []
    for x in (v or []) if isinstance(v, (list, tuple)) else []:
        x = _s(x)
        if x and x not in out:
            out.append(x)
    return out


def _local_url(url):
    try:
        u = urlparse(url)
    except ValueError:
        return False
    if u.scheme not in ("http", "https"):
        return False
    return (u.hostname or "") in _LOCAL_HOSTS


def _norm_op(raw):
    """一个动作声明（search / roam / pages.<name>）的校验与归一。"""
    if not isinstance(raw, dict):
        return None
    op = {}
    run = _s(raw.get("run"))
    if run.startswith("/"):
        op["run"] = run
    args = _words(raw.get("args"))
    if args:
        op["args"] = args
    sock = _s(raw.get("socket"))
    if sock.startswith("/"):
        op["socket"] = sock
    http = _s(raw.get("http"))
    if http and _local_url(http):
        op["http"] = http
        method = _s(raw.get("method")).upper()
        op["method"] = method if method in ("POST", "GET") else "POST"
    payload = raw.get("payload")
    if isinstance(payload, dict):
        op["payload"] = payload
    try:
        t = float(raw.get("timeout") or 0)
    except (TypeError, ValueError):
        t = 0
    if t > 0:
        op["timeout"] = max(0.5, min(t, 60.0))
    words = _words(raw.get("words"))
    if words:
        op["words"] = words
    # 「打开这一页，顺手开播」：只收以 - 起步的参数（会被拼进 shell 命令），
    # payload 照收，合并到页面的 payload 里。
    play = raw.get("play")
    if isinstance(play, dict):
        one = {}
        pargs = [a for a in _words(play.get("args")) if a.startswith("-")]
        if pargs:
            one["args"] = pargs
        if isinstance(play.get("payload"), dict):
            one["payload"] = play["payload"]
        if one:
            op["play"] = one
    if not (run or args or sock or http):
        return None
    return op


def normalize_voice(raw, app_name=""):
    """把任意来源的声明归一成可信结构；没有可用内容返回 None。

    app_name 只用于日志语义（本函数不落盘、不打日志）。
    """
    if not isinstance(raw, dict):
        return None
    out = {"v": VOICE_VERSION}
    for key in ("kinds", "keywords", "detect"):
        words = _words(raw.get(key))
        if words:
            out[key] = words
    for key in ("search", "roam"):
        spec = _norm_op(raw.get(key))
        if spec:
            out[key] = spec
    pages = raw.get("pages")
    if isinstance(pages, dict):
        clean = {}
        for name, spec in pages.items():
            name = _s(name)
            one = _norm_op(spec)
            if name and one and one.get("words"):
                clean[name] = one
        if clean:
            out["pages"] = clean
    if len(out) == 1:                      # 只有版本号 = 什么也没声明
        return None
    return out


def op_spec(app, op):
    """取某个应用某个动作的声明。op: search / roam / page:<name>。"""
    decl = (app or {}).get("voice")
    if not isinstance(decl, dict):
        return None
    op = str(op or "search")
    if op.startswith("page:"):
        pages = decl.get("pages")
        if isinstance(pages, dict):
            spec = pages.get(op[5:])
            return spec if isinstance(spec, dict) else None
        return None
    spec = decl.get(op)
    return spec if isinstance(spec, dict) else None


def kind_app(catalog, kind):
    """哪个应用声明了这个品类（video/music/live/...）。按清单顺序取第一个。"""
    kind = str(kind or "").strip().lower()
    if not kind:
        return None
    for app in catalog or []:
        decl = app.get("voice") if isinstance(app, dict) else None
        if not isinstance(decl, dict):
            continue
        if kind in [str(k).lower() for k in decl.get("kinds") or []]:
            return app
    return None


def app_for_cmdline(catalog, cmdline):
    """现在跑着的这个命令行属于哪个应用（看 detect 片段，其次比 cmd 文件名）。"""
    low = str(cmdline or "")
    if not low:
        return None
    for app in catalog or []:
        decl = app.get("voice") if isinstance(app, dict) else None
        if not isinstance(decl, dict):
            continue
        for frag in decl.get("detect") or []:
            if frag and str(frag).lower() in low.lower():
                return app
    for app in catalog or []:
        if not isinstance(app, dict):
            continue
        cmd = str(app.get("cmd") or "").strip()
        if cmd and " " not in cmd:
            base = cmd.rsplit("/", 1)[-1]
            if base and base in low:
                return app
    return None


def context_kind(catalog, cmdline):
    """当前前台应用声明的第一个品类；没声明返回 ""。"""
    app = app_for_cmdline(catalog, cmdline)
    if not app:
        return ""
    kinds = (app.get("voice") or {}).get("kinds") or []
    return str(kinds[0]).lower() if kinds else ""


def build_argv(spec, app, query="", uid=0):
    """把动作声明拼成一条可执行命令（字符串，启动器用 /bin/sh -c 起）。

    {q} 单独占一个 token 且查询词为空时整个 token 丢掉——否则会拼出
    `--search ""` 这种把空串当关键词传进去的参数。
    """
    spec = spec or {}
    app = app or {}
    run = str(spec.get("run") or app.get("cmd") or "").strip()
    if not run:
        return ""
    tokens = [run]
    for tok in spec.get("args") or []:
        if not isinstance(tok, str):
            continue
        if "{" in tok:
            filled = fill(tok, query, uid, app.get("name") or "")
            if tok.strip() == "{q}" and not query:
                continue
            tokens.append(filled)
        else:
            tokens.append(tok)
    return " ".join(shlex.quote(t) for t in tokens)


def fill(value, query="", uid=0, app_name=""):
    """模板替换：{q} {uid} {app}。非字符串原样返回。"""
    if not isinstance(value, str):
        return value
    return (value.replace("{q}", str(query))
                 .replace("{uid}", str(int(uid or 0)))
                 .replace("{app}", str(app_name or "")))


def payload_for(spec, query="", uid=0, app_name=""):
    """把 payload 模板按当前查询词填好（递归，字符串整值替换）。"""
    def walk(v):
        if isinstance(v, str):
            return fill(v, query, uid, app_name)
        if isinstance(v, dict):
            return {k: walk(x) for k, x in v.items()}
        if isinstance(v, list):
            return [walk(x) for x in v]
        return v
    payload = (spec or {}).get("payload")
    return walk(payload) if isinstance(payload, dict) else {}


def _strip_tail(s):
    changed = True
    while changed:
        changed = False
        for t in _TAILS:
            if s.endswith(t) and len(s) > len(t):
                s = s[:-len(t)].rstrip()
                changed = True
    return s


def _strip_head(s, table):
    changed = True
    while changed:
        changed = False
        for v in table:
            if s.startswith(v) and len(s) > len(v):
                s = s[len(v):].lstrip("的个首支部集 ")
                changed = True
    return s


def clean_head(text):
    """整句去掉句首动词与句尾语气词。

    关键词定位要在这一步之后做：「播放歌曲后来」先剥掉「播放」，剩下的
    「歌曲后来」里关键词才在最前面，余下的查询词才是干净的「后来」。
    """
    s = re.sub(r"\s{2,}", " ", str(text or "")).strip()
    return _strip_tail(_strip_head(s, _VERBS)).strip()


def clean_query(text):
    """从关键词之后的剩余里取出真正的查询词。"""
    s = re.sub(r"\s{2,}", " ", str(text or "")).strip()
    s = _strip_head(s, _SEARCH_LEAD)
    return _strip_tail(s).strip(" ，,、：:。.？?！!")


def match(text, catalog):
    """按声明认领一句话。命中返回意图，否则 None（交给通用意图模块）。

    {"action": "app", "app": 名字, "op": "search|roam|page:x|open", "query": "..."}

    词表优先级只看「命中词有多长」：应用把常说的一整句写进 roam/pages 的
    words，就不会被单字关键词切成半截查询词。
    """
    s = clean_head(text)
    if not s:
        return None
    best = None                            # (词长, 应用, op, 词)
    for app in catalog or []:
        decl = app.get("voice") if isinstance(app, dict) else None
        if not isinstance(decl, dict):
            continue
        for pname, spec in (decl.get("pages") or {}).items():
            for w in spec.get("words") or []:
                if w and w in s and (best is None or len(w) > best[0]):
                    best = (len(w), app, "page:" + pname, w)
        roam = decl.get("roam")
        if isinstance(roam, dict):
            for w in roam.get("words") or []:
                if w and w in s and (best is None or len(w) > best[0]):
                    best = (len(w), app, "roam", w)
        for w in decl.get("keywords") or []:
            if w and w in s and (best is None or len(w) > best[0]):
                best = (len(w), app, "search", w)
    if not best:
        return None
    _, app, op, word = best
    q = clean_query(s.replace(word, " "))
    if op in ("roam",) or op.startswith("page:"):
        q = ""                             # 固定动作不吃查询词
    elif not q:
        # 只说了品类、没给具体名字（「播放音乐」「听点歌」）：这个应用声明了
        # roam 就直接进漫游。以前这里一律退化成 open，用户说「播放音乐」看到
        # 的只是应用被打开、然后停在那儿 —— 真机 2026-12-10 报的就是这个。
        roam = app.get("voice", {}).get("roam") if isinstance(app, dict) else None
        op = "roam" if isinstance(roam, dict) else "open"
    return {"action": "app", "app": str(app.get("name") or ""),
            "op": op, "query": q}


def describe(app):
    """给面板/日志看的一行摘要（不含内部结构）。"""
    decl = (app or {}).get("voice")
    if not isinstance(decl, dict):
        return ""
    bits = []
    if decl.get("kinds"):
        bits.append("品类 " + "/".join(decl["kinds"]))
    if decl.get("keywords"):
        bits.append("关键词 " + "/".join(decl["keywords"]))
    for name in ("search", "roam"):
        spec = decl.get(name)
        if isinstance(spec, dict):
            ch = [k for k in ("args", "socket", "http") if spec.get(k)]
            bits.append("%s→%s" % (name, "+".join(ch)))
    for name, spec in (decl.get("pages") or {}).items():
        bits.append("页 %s(%s)" % (name, "/".join(spec.get("words") or [])))
    return "；".join(bits)


def dumps(decl):
    return json.dumps(decl, ensure_ascii=False, sort_keys=True)
