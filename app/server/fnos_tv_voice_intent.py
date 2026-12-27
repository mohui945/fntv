"""语音指令解析：只做纯文本 -> 意图，不碰 UI/进程，方便单测。

覆盖电视遥控上真正会被说出口的几类话，判断顺序按「歧义从高到低」：
音量 -> 集/曲 -> 方向键 -> 界面 -> 字幕 -> 跳转 -> 倍速 -> 时间 ->
播放控制 -> 频道/影视/音乐。宁可回 none 让上层提示「没听懂」，
也不猜成别的动作——猜错比听不懂更让人火大。

action 与 query 约定：
  pause / resume                 无 query
  seek      "+30" 相对秒；"-60" 后退；"600" 绝对秒
  volume    up / down / mute / unmute / "50"（0-100）
  key       up / down / left / right / ok / back
  next / prev                    下一集、上一首
  home / exit                    回桌面、退出当前应用
  subtitle  on / off / toggle
  speed     "1.5" / "0.5" / "normal"
  time                           播报时间
  live / video / music           频道、影视、音乐（query 为搜索词）
  none                           没听懂
"""
from __future__ import annotations

import re
import unicodedata

PAUSE_WORDS = ("暂停", "停一下", "暂停播放", "别播了", "停住")
RESUME_WORDS = ("继续", "继续播放", "接着播", "接着放", "恢复播放", "继续看")

CN_NUM = {
    "十一": "11", "十二": "12", "十三": "13", "十四": "14", "十五": "15",
    "十六": "16", "十七": "17", "十八": "18", "十九": "19", "十": "10",
    "一": "1", "二": "2", "三": "3", "四": "4", "五": "5", "六": "6",
    "七": "7", "八": "8", "九": "9",
}

# 频道意图的特征词。放在「播放 X」之前判断：X 里带这些词时不该去搜影视。
LIVE_RE = re.compile(
    r"(电视台|卫视|频道|cctv|央视|中央.{0,3}台|直播|新闻综合|都市|生活频道)")
VIDEO_WORDS = ("视频", "电影", "电视剧", "剧集", "影视", "片子", "影片", "纪录片", "综艺")
MUSIC_WORDS = ("音乐", "歌曲", "歌", "听歌", "专辑", "歌手", "唱")
# 「放首歌」「随便听听」「来首音乐」：没给歌名，用户要的是「进音乐并且放起来」，
# 落地在音乐TV 的「随机漫游」——不能只把应用打开停在那儿。
# 只认「句首 + 明确的放/听动词」：以前是任何位置包含「随便」「随机」就算点歌，
# 结果「随便说点什么」被当成漫游、把音乐TV 打开开始放歌（实测 2026-12-08）。
ROAM_RE = re.compile(
    r"^(?:漫游|随机|随便)(?:漫游|听听|听|放放|放|来一首|来首|来|点点|点|播|首歌|首|个歌|些歌|些)")
ROAM_EXACT = {"漫游", "随机", "随便", "随便听听", "随便听", "随便放", "随便来"}
# 音乐里两个固定入口：收藏、每日推荐。它们不是歌名，拿去搜库永远是空结果，
# 得直接跳到对应页面。
FAV_WORDS = ("我的收藏", "我收藏", "收藏", "我喜欢的", "喜欢的歌", "喜欢的音乐",
             "红心歌单", "我的喜欢")
DAILY_WORDS = ("每日推荐", "今日推荐", "每天推荐", "每天的歌", "推荐歌单",
               "今日歌单", "今天听什么")
ROAMISH = {"", "随便", "随便放", "随便放首", "随便放首吧", "随便来", "随便来首",
           "随便听听", "随便听", "点", "些", "随便点", "随便来一首", "来一首",
           "漫游", "随机", "随机漫游", "一首", "首", "歌", "歌曲", "音乐"}
GENERIC = {"", "视频", "电影", "电视剧", "剧", "音乐", "歌曲", "歌", "节目", "直播",
           "某个", "一个", "随便", "飞牛tv", "飞牛音乐tv", "音乐tv", "影视tv"}

# ── 音量 ────────────────────────────────────────────────────────────
# 先判「取消静音」再判「静音」：前者里含后者。
VOL_UNMUTE = ("取消静音", "取消静音状态", "打开声音", "打开音量", "恢复声音",
              "别静音", "不静音了", "把声音打开", "解除静音")
VOL_MUTE = ("静音", "别出声", "关掉声音", "把声音关掉", "不要声音", "关声音")
VOL_SET_RE = re.compile(
    r"(?:音量|声音)(?:调到|调成|设为|设成|变成|提到|开到|到)(\d+|[零〇一二两三四五六七八九十百]+)")
# 「百分之五十」「50%」这类百分比说法：「百分之」后面的数字就是百分比，
# 不能再被 VOL_SET_RE 里那个「百」字当成 100（之前「音量调到百分之五十」
# 解析成 100，就是被 百 吃掉的）。
VOL_PCT_RE = re.compile(
    r"百分之(\d+|[零〇一二两三四五六七八九十百]+)|(\d+)\s*(?:%|％)")
VOL_UP = ("大声", "大点声", "声音大", "音量大", "音量加", "音量调大", "调大音量",
          "声音加", "太小声", "听不见", "声音不够")
VOL_DOWN = ("小声", "小点声", "声音小", "音量小", "音量减", "音量调小", "调小音量",
            "声音减", "太大声", "太吵", "声音太大", "太响了")

# ── 集/曲切换 ───────────────────────────────────────────────────────
NEXT_WORDS = ("下一集", "下集", "下一个", "下一首", "下一期", "换一集",
              "跳下一集", "下一曲", "下个")
PREV_WORDS = ("上一集", "上集", "上一个", "上一首", "上一期", "前一集",
              "上一曲", "上回那个", "倒退一集")

# ── 方向键：只认整句等值，不做包含，否则「上一个」会被吃成 up ─────────
KEY_EXACT = {
    "上": "up", "往上": "up", "向上": "up", "上移": "up",
    "下": "down", "往下": "down", "向下": "down", "下移": "down",
    "左": "left", "往左": "left", "向左": "left", "左移": "left",
    "右": "right", "往右": "right", "向右": "right", "右移": "right",
    "确定": "ok", "确认": "ok", "ok": "ok", "选中": "ok", "回车": "ok", "点进去": "ok",
    "返回": "back", "后退": "back", "返回上一级": "back", "回上一级": "back",
    "退出这一级": "back", "退一级": "back",
}

# ── 界面 ────────────────────────────────────────────────────────────
HOME_WORDS = ("回桌面", "回到桌面", "回首页", "回到首页", "回主界面", "回到主界面",
              "回主页", "回到主页", "退出到桌面", "返回桌面")
EXIT_WORDS = ("退出", "退出应用", "退出播放", "关闭应用", "关掉这个", "退了", "退出去")

# ── 字幕 ────────────────────────────────────────────────────────────
SUB_ON = ("开字幕", "打开字幕", "显示字幕", "打开中文字幕", "字幕打开", "要字幕")
SUB_OFF = ("关字幕", "关闭字幕", "去掉字幕", "不要字幕", "字幕关掉", "藏起字幕")
SUB_TOGGLE = ("字幕", "中文字幕")

# ── 跳转 ────────────────────────────────────────────────────────────
FWD_WORDS = ("快进", "前进", "往后跳", "往后", "向后", "往前跳")
BACK_WORDS = ("快退", "后退", "往回跳", "往回", "倒退", "倒回", "退后")
TO_WORDS = ("跳转到", "跳到第", "跳到", "定位到", "拖到", "直接到", "到第")

# ── 倍速 ────────────────────────────────────────────────────────────
SPEED_RE = re.compile(r"(\d+(?:\.\d+)?)倍速")
SPEED_NORMAL = ("正常速度", "原速", "恢复速度", "正常播放", "一倍速")

# ── 时间 ────────────────────────────────────────────────────────────
TIME_WORDS = ("几点", "现在时间", "什么时间", "现在几点", "报个时")

_CN_DIGIT = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
             "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_CN_UNIT = {"十": 10, "百": 100, "千": 1000}
_SEC_UNIT = {"个小时": 3600, "个钟头": 3600, "小时": 3600, "钟头": 3600,
             "分钟": 60, "分": 60, "秒钟": 1, "秒": 1}


def normalize(text: str) -> str:
    """全角/大小写/标点统一；中文数字只在「中央一台」这类频道上下文里换。"""
    s = unicodedata.normalize("NFKC", str(text or "")).lower()
    s = re.sub(r"[\s，。！？、,.!?：:；;“”‘’\"'（）()《》<>·—_-]+", "", s)
    return s


def _cn_numbers(s: str) -> str:
    # 长的先替换，避免「十一」被「一」拆成 1 再剩 1
    for word in sorted(CN_NUM, key=len, reverse=True):
        s = s.replace(word, CN_NUM[word])
    return s


def cn2int(t: str):
    """「五十」->50、「一百二十」->120、「十二」->12；阿拉伯数字原样转。

    认不出返回 None：调用方据此决定要不要按默认值走，不要瞎凑一个数。
    """
    t = str(t or "").strip()
    if not t:
        return None
    if re.fullmatch(r"\d+", t):
        return int(t)
    if not all((c in _CN_DIGIT) or (c in _CN_UNIT) for c in t):
        return None
    total, num = 0, 0
    for ch in t:
        if ch in _CN_DIGIT:
            num = _CN_DIGIT[ch]
        else:
            total += (num or 1) * _CN_UNIT[ch]
            num = 0
    return total + num


def _duration_seconds(seg: str):
    """「三十秒」「5分钟」「1分30秒」「两分钟」-> 秒数；认不出返回 None。"""
    if not seg:
        return None
    total, hit = 0, False
    for m in re.finditer(r"(\d+|[零〇一二两三四五六七八九十百千]+)(个?小时|个?钟头|分钟|分|秒钟|秒)", seg):
        n = cn2int(m.group(1))
        if n is None:
            return None
        total += n * _SEC_UNIT.get(m.group(2), 1)
        hit = True
    return total if hit else None


def _strip_fillers(s: str) -> str:
    s = normalize(s)
    s = re.sub(r"^(请|帮我|给我|我要|我想|我想看|想|来|麻烦|小飞小飞)", "", s)
    s = re.sub(r"^(播放|打开|放|看|听|来一首|来首|放一首)", "", s)
    s = re.sub(r"(吧|啊|呀|呢|一下|播放|视频|电影|电视剧|剧集|影视|音乐|歌曲)$", "", s)
    s = re.sub(r"的?歌$", "", s)
    s = re.sub(r"^(一首|首|个|部|某个|一个)", "", s)
    return s


# ── 各类型意图 ──────────────────────────────────────────────────────

def _volume_intent(raw, s):
    if any(w in s for w in VOL_UNMUTE):
        return {"action": "volume", "query": "unmute", "raw": raw}
    if any(w in s for w in VOL_MUTE):
        return {"action": "volume", "query": "mute", "raw": raw}
    m = VOL_PCT_RE.search(s)
    if m:
        n = cn2int(m.group(1) or m.group(2))
        if n is not None:
            return {"action": "volume", "query": str(max(0, min(100, n))), "raw": raw}
    m = VOL_SET_RE.search(s)
    if m:
        n = cn2int(m.group(1))
        if n is not None:
            return {"action": "volume", "query": str(max(0, min(100, n))), "raw": raw}
    if any(w in s for w in VOL_UP):
        return {"action": "volume", "query": "up", "raw": raw}
    if any(w in s for w in VOL_DOWN):
        return {"action": "volume", "query": "down", "raw": raw}
    return None


def _seek_intent(raw, s):
    # 先「跳到第 X 分钟」，因为里面不含「快进/快退」
    if any(w in s for w in TO_WORDS):
        seg = re.sub(r"^(请|帮我|给我|麻烦)", "", s)
        seg = re.sub(r"(跳转到|跳到第|跳到|定位到|拖到|直接到|到第)", "", seg, count=1)
        seg = re.sub(r"^(第|个|一)", "", seg).strip()
        sec = _duration_seconds(seg)
        if sec:
            return {"action": "seek", "query": str(sec), "raw": raw}
        return None

    fwd = any(w in s for w in FWD_WORDS)
    back = any(w in s for w in BACK_WORDS)
    if not fwd and not back:
        return None
    seg = re.sub(r"^(请|帮我|给我|麻烦|我要|我想)", "", s)
    for w in sorted(FWD_WORDS + BACK_WORDS, key=len, reverse=True):
        if w in seg:
            seg = seg.replace(w, "", 1)
            break
    small = bool(re.match(r"^(一点|一些|一下|点儿|个)", seg))
    seg = re.sub(r"^(一点|一些|一下|点儿|个)", "", seg).strip()
    sec = _duration_seconds(seg)
    if sec is None:
        # 「快进一点」是微调，按 10 秒；光说「快进」按 30 秒
        sec = 10 if small else 30
    if not sec:
        return None
    return {"action": "seek", "query": ("-" if back else "+") + str(sec), "raw": raw}


def _subtitle_intent(raw, s):
    if any(w in s for w in SUB_OFF):
        return {"action": "subtitle", "query": "off", "raw": raw}
    if any(w in s for w in SUB_ON):
        return {"action": "subtitle", "query": "on", "raw": raw}
    if any(w in s for w in SUB_TOGGLE):
        return {"action": "subtitle", "query": "toggle", "raw": raw}
    return None


def parse_command(text: str, context: str = "") -> dict:
    """把一句话解析成动作。

    context 是「当前正开着哪个应用」（music / video / live，空=桌面）。
    只影响最没把握的那一类：句子既没提品类词、也不是明确动作，只说
    「播放某某」——这时候用户显然是在手上这个应用里找东西。已经在放音乐
    的人说「播放后来」，是要换歌；跳去影视TV 搜一部叫《后来》的片子不是
    他的意思。显式说了电影/电视剧/音乐/歌，或者说了应用名，前面几步就
    已经分走了，不受这里影响。
    """
    raw = str(text or "").strip()
    s = normalize(raw)
    if not s:
        return {"action": "none", "query": "", "raw": raw}

    # 1. 音量最先判：「声音大一点」里没有影视词，但「太吵了」很容易被当闲聊
    got = _volume_intent(raw, s)
    if got:
        return got

    # 2. 上一集/下一集要在方向键之前，「上一集」不能变成 up
    if any(w in s for w in PREV_WORDS):
        return {"action": "prev", "query": "", "raw": raw}
    if any(w in s for w in NEXT_WORDS):
        return {"action": "next", "query": "", "raw": raw}

    # 3. 方向键只认整句，不做包含匹配
    if s in KEY_EXACT:
        return {"action": "key", "query": KEY_EXACT[s], "raw": raw}

    # 4. 界面
    if any(w in s for w in HOME_WORDS):
        return {"action": "home", "query": "", "raw": raw}
    if any(w in s for w in EXIT_WORDS):
        return {"action": "exit", "query": "", "raw": raw}

    # 5. 字幕
    got = _subtitle_intent(raw, s)
    if got:
        return got

    # 6. 跳转
    got = _seek_intent(raw, s)
    if got:
        return got

    # 7. 倍速。注意 normalize 把「.」当标点删了（1.5倍速 -> 15倍速），
    # 所以这里用只做全角转换、不动小数点的串再匹配一次。
    sp = unicodedata.normalize("NFKC", raw).lower().replace(" ", "")
    m = re.search(r"(\d+(?:\.\d+)?|[零〇一二两三四五六七八九十]+)倍速", sp)
    if m:
        g = m.group(1)
        n = cn2int(g)
        return {"action": "speed", "query": str(n) if n else g, "raw": raw}
    if any(w in s for w in SPEED_NORMAL):
        return {"action": "speed", "query": "normal", "raw": raw}

    # 8. 时间
    if any(w in s for w in TIME_WORDS):
        return {"action": "time", "query": "", "raw": raw}

    # 9. 播放控制
    if any(w in s for w in PAUSE_WORDS):
        return {"action": "pause", "query": "", "raw": raw}
    if any(w in s for w in RESUME_WORDS):
        return {"action": "resume", "query": "", "raw": raw}

    # 10. 品类分流
    # 明确说「打开/播放 音乐/歌」-> 音乐；明确说影视词 -> 影视。
    # 先判音乐，因为「播放音乐」里也有「播放」，不能被默认影视吃掉。
    # 收藏 / 每日推荐先分走：它们含「歌」「推荐」等词，晚一步就会被当成歌名。
    if any(w in s for w in DAILY_WORDS):
        return {"action": "musicdaily", "query": "", "raw": raw}
    if any(w in s for w in FAV_WORDS):
        return {"action": "musicfavorites", "query": "", "raw": raw}
    music_hit = (any(w in s for w in MUSIC_WORDS)
                 or bool(ROAM_RE.match(s)) or s in ROAM_EXACT)
    video_hit = any(w in s for w in VIDEO_WORDS)
    live_hit = bool(LIVE_RE.search(_cn_numbers(s)))

    if live_hit and not video_hit:
        q = _strip_fillers(raw)
        q = re.sub(r"^(电视台|直播|频道)", "", q)
        q = re.sub(r"(频道|节目)$", "", q)
        return {"action": "live", "query": "" if q in GENERIC else q, "raw": raw}
    if music_hit and not video_hit:
        q = _strip_fillers(raw)
        q = re.sub(r"^(音乐|歌曲|歌|听歌|专辑|歌手)", "", q)
        q = re.sub(r"^飞牛?音乐?tv$", "", q)
        # 「放首歌」洗完只剩「歌」、「随便放首歌」剩「随便放首」：这些都不是歌名，
        # 当搜索词去扫库纯属浪费一次请求，直接按「没给歌名」处理。
        return {"action": "music", "query": "" if q in GENERIC or q in ROAMISH else q,
                "raw": raw}
    if video_hit:
        q = _strip_fillers(raw)
        q = re.sub(r"^(视频|电影|电视剧|影视|剧集)", "", q)
        q = re.sub(r"^飞牛?影视?tv$", "", q)
        return {"action": "video", "query": "" if q in GENERIC else q, "raw": raw}

    # 11. 没有品类词：只有「播放/打开/看」开头时按当前应用搜；没有上下文
    # 才默认影视。否则算闲聊/听写。
    if re.match(r"^(播放|打开|放|看|听|来一首|来首|放一首)", s):
        q = _strip_fillers(raw)
        fallback = context if context in ("music", "video", "live") else "video"
        if q and q not in GENERIC:
            return {"action": fallback, "query": q, "raw": raw}
        if s in ("播放", "继续"):
            return {"action": "resume", "query": "", "raw": raw}
        return {"action": fallback, "query": "", "raw": raw}
    return {"action": "none", "query": "", "raw": raw}


_APP_OPEN_PREFIX_RE = re.compile(
    r"^(?:请|帮我|给我|我要|我想要|我想|打开|启动|进入|切到|去看)+")
_APP_TRAIL_RE = re.compile(r"(?:吧|啊|呀|一下|看看)$")
_APP_NEG_RE = re.compile(r"(?:关闭|关掉|退出|别开|不要开|退掉)")


def _app_index(names):
    out, seen = [], set()
    for raw in names or []:
        name = str(raw or "").strip()
        key = normalize(name)
        if name and key and key not in seen:
            seen.add(key)
            out.append((name, key))
    return out


def _match_app_key(candidate, apps):
    for name, key in apps:
        if candidate == key:
            return name
    best, best_len = "", 0
    for name, key in apps:
        hit = (key in candidate) or (len(candidate) >= 3 and candidate in key)
        if hit and len(key) > best_len:
            best, best_len = name, len(key)
    return best


def match_app_command(text, names):
    """明确「打开/启动/进入 + 应用名」或整句就是应用名。

    ASR 结果常带句号（「打开相册。」）、空格或全角符号，必须先用
    normalize 归一化再比，不能拿原始字符串裸相等。部分应用名只在句首
    有明确打开动词时才允许包含匹配，避免「播放相册」被当成打开相册。
    """
    full = normalize(text)
    if not full or _APP_NEG_RE.search(full):
        return ""
    candidate = _APP_OPEN_PREFIX_RE.sub("", full)
    candidate = _APP_TRAIL_RE.sub("", candidate)
    if not candidate:
        return ""
    apps = _app_index(names)
    for name, key in apps:
        if candidate == key:
            return name
    if candidate == full:
        return ""
    return _match_app_key(candidate, apps)


def match_app(text, names):
    """非明确打开句的兜底应用名匹配（失败/否定一律返回空）。"""
    full = normalize(text)
    if not full or _APP_NEG_RE.search(full):
        return ""
    candidate = _APP_OPEN_PREFIX_RE.sub("", full)
    candidate = _APP_TRAIL_RE.sub("", candidate)
    if not candidate:
        return ""
    return _match_app_key(candidate, _app_index(names))


def _channel_alias(query: str) -> str:
    q = _cn_numbers(normalize(query))
    m = re.search(r"(?:cctv|央视|中央)[-\s]?(\d{1,2}\+?)(?:台|套|频道)?", q)
    if m:
        return "cctv" + m.group(1)
    m = re.fullmatch(r"(?:cctv)?(\d{1,2}\+?)", q)
    if m:
        return "cctv" + m.group(1)
    return ""


def channel_score(name: str, query: str) -> int:
    """0 以下=不匹配；越大越接近。给直播频道名做「中央一台 -> CCTV1综合」。"""
    q = normalize(query)
    if not q:
        return 0
    n = normalize(name)
    if not n:
        return -1
    alias = _channel_alias(q)
    if alias:
        if n == alias:
            return 120
        if n.startswith(alias):
            nxt = n[len(alias):len(alias) + 1]
            # CCTV1 不能吃掉 CCTV11 / CCTV10：别名后紧跟数字说明不是同一台
            return 105 if not nxt.isdigit() else 20
    if n == q:
        return 110
    if q in n:
        return 95
    if n in q:
        return 80
    # 去掉「台/频道/电视台」再比一次，兼容「湖南卫视台」
    q2 = re.sub(r"(台|频道|电视台)$", "", q)
    n2 = re.sub(r"(台|频道|电视台)$", "", n)
    if q2 and (q2 == n2 or q2 in n2):
        return 75
    return -1


def resolve_channel(channels, query: str):
    """返回 (index, name)；找不到返回 (-1, "")。channels 每项至少含 name。"""
    best_i, best_s, best_name = -1, 0, ""
    for i, ch in enumerate(channels or []):
        name = str((ch or {}).get("name") or "")
        score = channel_score(name, query)
        if score > best_s:
            best_i, best_s, best_name = i, score, name
    return (best_i, best_name) if best_s >= 60 else (-1, "")
