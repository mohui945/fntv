#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tv_tile.py — 增删/查看 fnos TV 桌面磁贴（面板 API，官方写入路径）。

面板是「电视桌面应用」的唯一正确写入方：它同时更新
  TRIM_PKGETC/tv_apps.json（包用户配置目录，典型宿主 /vol1/@appconf/fnos-desktop/tv_apps.json；
  运行时兼容路径 /var/apps/fnos-desktop/etc/tv_apps.json）
  /usr/local/share/fnos-tv/tv_apps.json（0644 镜像，桌面运行时内；宿主在 $TRIM_PKGVAR/runtime/share/fnos-tv/）
所以不要手改文件，用这个脚本走 API。

用法：
  python3 scripts/tv_tile.py --list --password <面板密码>
  python3 scripts/tv_tile.py --name 音乐tv --cmd /usr/local/bin/fn-music-tv-run --icon music.png --password <密码>
  python3 scripts/tv_tile.py --remove --name 音乐tv --password <密码>
  python3 scripts/tv_tile.py --panel http://192.168.5.41:18620 --list --cookie "fdpwd=<已登录会话>"

⚠ 2.7.83 起 /api/tv-apps 的权限类是 session（面板接口权限表），
  没登录态一律 401。脚本有两条登录路径：--password 走 /login 表单换 cookie；
  --cookie 直接复用浏览器里已登录的会话（fdpwd=...）。
  包用户安装回调里通常没有会话，不能把注册失败当成装包失败；安装后由用户/部署脚本带认证补登记。

选项：
  --home/--no-home  是否放进首页 5 格（默认放；新磁贴排第一个，已存在的保持原格位）
  --home-slot N     强制放到首页第 N 格（1 开始），用于纠正历史部署挪动过的位置
  --last            apps 里追加到末尾而不是插到最前（仅对新建磁贴生效）
  --merge-json FILE 写回前先与一份「完整清单」（通常是 /usr/local/share/fnos-tv/
                    tv_apps.json 镜像的本地副本）做并集。

⚠ 为什么需要 --merge-json（面板 GET 会隐藏条目）：
  面板 GET /api/tv-apps 和启动器一样按 url 去重，native 条目没有 url（key 恒为空串），
  所以「同时存在 2 个 native 磁贴」时，GET 只返回第一个，第二个（如「影视原生」）
  被隐藏。若直接拿 GET 结果回写，被隐藏的条目就被真删了。
  加 --merge-json 后，写回 = 远端视图 ∪ 镜像清单 → 隐藏条目原样保留。
"""
import argparse
import http.cookiejar
import json
import sys
import urllib.error
import urllib.request
from urllib.parse import urlencode

# 面板登录 cookie（panel.py 的 TOKEN_COOKIE）。2.7.83 起 /api/tv-apps 的权限类
# 是 session：没登录态一律 401，磁贴脚本必须自己带上会话。
COOKIE_NAME = "fdpwd"

_JAR = http.cookiejar.CookieJar()
_OPENER = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(_JAR))
_COOKIE_HDR = ""        # 用户直接从浏览器粘过来的 Cookie 头


class AuthError(Exception):
    """面板回了 401：没登录或会话过期。"""


def _auth_headers(extra=None):
    out = dict(extra or {})
    if _COOKIE_HDR:
        out["Cookie"] = _COOKIE_HDR
    return out


def login(panel, user, password, timeout=15):
    """表单登录面板，成功后 cookie 落在 _JAR。返回是否拿到会话。"""
    body = urlencode({"u": user, "p": password}).encode("utf-8")
    req = urllib.request.Request(
        panel.rstrip("/") + "/login", data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST")
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            resp.read()
    except urllib.error.HTTPError:
        pass                     # 密码错是 200 + 错误页，网络/限流才会走这里
    return any(c.name == COOKIE_NAME for c in _JAR)


def api(panel, path, payload=None, timeout=15):
    url = panel.rstrip("/") + path
    if payload is None:
        req = urllib.request.Request(url, headers=_auth_headers())
    else:
        req = urllib.request.Request(
            url, data=json.dumps(payload).encode("utf-8"),
            headers=_auth_headers({"Content-Type": "application/json"}),
            method="POST")
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            raise AuthError("面板要求登录")
        raise


def load_json(path):
    """读本地 json；失败返回 None（--merge-json 是可选增强，不能因此写失败）。"""
    if not path:
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def merge_full(remote_apps, remote_home, full):
    """把完整清单（镜像）与远端视图做并集：顺序跟镜像，条目内容以远端为准。

    这样被面板 GET 去重隐藏的 native 条目能保留原位置，回写后不会丢。
    """
    if not isinstance(full, dict):
        return list(remote_apps), list(remote_home)
    merged = []
    pos = {}
    for a in (full.get("apps") or []):
        if isinstance(a, dict) and isinstance(a.get("name"), str) and a["name"]:
            pos[a["name"]] = len(merged)
            merged.append(a)
    for a in remote_apps:
        if not isinstance(a, dict) or not a.get("name"):
            continue
        name = a["name"]
        if name in pos:
            merged[pos[name]] = a          # 远端（面板最新）覆盖镜像内容
        else:
            pos[name] = len(merged)
            merged.append(a)
    home = []
    for n in (full.get("home") or []):
        if isinstance(n, str) and n.strip() and n.strip() not in home:
            home.append(n.strip())
    for n in remote_home:
        if isinstance(n, str) and n.strip() and n.strip() not in home:
            home.append(n.strip())
    return merged, home


def visible_home(home, apps):
    """把 home 整理成「桌面上真正可见的 5 格」。

    传 apps=[] 时只做去重和截断，不按 native 去重规则剔条目。

    启动器/面板都按 url 去重，native 条目 url 恒空 → 只有 apps 里第一个 native
    条目能在桌面上显示，其余 native 被隐藏。隐藏的 native 不该白占首页格位，
    所以从 home 里剔除；保持原有顺序，最后截到 5 个。
    """
    natives = [a.get("name") for a in apps
               if isinstance(a, dict) and a.get("type") == "native" and a.get("name")]
    visible_native = natives[0] if natives else None
    hidden = {n for n in natives[1:]}
    out = []
    for n in home:
        if not isinstance(n, str) or not n.strip():
            continue
        n = n.strip()
        if n in hidden or n in out:
            continue
        out.append(n)
    del visible_native  # 可见 native 由调用方决定是否放进 home（--home/--no-home）
    return out[:5]


def main():
    global _COOKIE_HDR
    ap = argparse.ArgumentParser()
    ap.add_argument("--panel", default="http://127.0.0.1:18620")
    ap.add_argument("--user", default="admin", help="面板账号（默认 admin）")
    ap.add_argument("--password", default="", help="面板密码：脚本走 /login 换会话")
    ap.add_argument("--cookie", default="",
                    help="已登录的 Cookie 头（浏览器 F12 复制，如 fdpwd=xxx）")
    ap.add_argument("--name")
    ap.add_argument("--cmd")
    ap.add_argument("--icon", default="")
    ap.add_argument("--remove", action="store_true")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--home", dest="home", action="store_true", default=True)
    ap.add_argument("--no-home", dest="home", action="store_false")
    ap.add_argument("--last", action="store_true")
    ap.add_argument("--home-slot", type=int, default=None,
                    help="强制放到首页第 N 格（1 开始）；不填则保持原位置")
    ap.add_argument("--merge-json", default="")
    args = ap.parse_args()

    if args.cookie:
        _COOKIE_HDR = args.cookie.strip()
    if args.password:
        if not login(args.panel, args.user, args.password):
            print("面板登录失败：账号或密码不对（%s）" % args.panel, file=sys.stderr)
            return 6

    try:
        cur = api(args.panel, "/api/tv-apps")
    except AuthError:
        print("面板要求登录（2.7.83 起 /api/tv-apps 的权限类是 session）。\n"
              "请加 --password <面板密码> 让脚本走 /login，或加 --cookie "
              "从已登录浏览器复制 %s=<token>。" % COOKIE_NAME, file=sys.stderr)
        return 7
    except Exception as exc:
        print("面板不可达（%s）：%s" % (args.panel, exc), file=sys.stderr)
        return 3
    full = load_json(args.merge_json)
    apps, home = merge_full(list(cur.get("apps") or []), list(cur.get("home") or []), full)

    if args.list:
        print("conf_path: %s%s" % (cur.get("conf_path", "?"),
                                  "（已合并镜像清单）" if full else ""))
        for i, a in enumerate(apps):
            if a.get("type") == "native":
                mark = "首页" if a["name"] in home else "    "
                print("%s %2d. %-16s native  cmd=%s" % (mark, i + 1, a["name"], a.get("cmd")))
            else:
                mark = "首页" if a["name"] in home else "    "
                print("%s %2d. %-16s web     %s" % (mark, i + 1, a["name"], a.get("url")))
        print("home: %s" % ", ".join(home))
        return 0

    if not args.name:
        print("需要 --name（或用 --list）", file=sys.stderr)
        return 2

    # 先记住旧位置：更新已有磁贴时保持原位，别每次部署都把它顶到第一
    prev_app = next((i for i, a in enumerate(apps) if a.get("name") == args.name), None)
    prev_home = home.index(args.name) if args.name in home else None

    # 同名先删，保证幂等
    apps = [a for a in apps if a.get("name") != args.name]
    home = [n for n in home if n != args.name]

    if args.remove:
        pass
    else:
        if not args.cmd:
            print("新增 native 磁贴需要 --cmd", file=sys.stderr)
            return 2
        item = {"name": args.name, "type": "native", "cmd": args.cmd}
        if args.icon:
            item["icon"] = args.icon
        if prev_app is not None:
            apps.insert(min(prev_app, len(apps)), item)   # 更新：原位替换
        elif args.last:
            apps.append(item)
        else:
            apps.insert(0, item)                          # 新建：默认插最前
        if args.home:
            if args.home_slot is not None:
                home.insert(max(0, min(args.home_slot - 1, len(home))), args.name)
            elif prev_home is not None:
                home.insert(min(prev_home, len(home)), args.name)   # 更新：保持原格位
            else:
                home.insert(0, args.name)                 # 新建：先进第一格

    # 只去重 + 截到 5 格，不剔除 native：这台机器上多个 native 磁贴能同时显示，
    # 一旦在这里剔掉，面板又会按 apps 顺序把它们补到末尾，首页顺序就被挪乱了。
    home = visible_home(home, [])
    try:
        res = api(args.panel, "/api/tv-apps", {"apps": apps, "home": home})
    except AuthError:
        print("写入被拒：会话已失效，重新用 --password/--cookie 跑一次", file=sys.stderr)
        return 7
    except Exception as exc:
        print("写入失败：%s" % exc, file=sys.stderr)
        return 4
    if not res.get("ok"):
        print("面板返回失败：%s" % res, file=sys.stderr)
        return 5
    print("已保存：apps=%d home=%s（%s）" % (
        res.get("count", len(apps)), ",".join(home), res.get("note", "")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
