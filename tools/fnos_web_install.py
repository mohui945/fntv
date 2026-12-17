#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fnOS 面板：自动登录 + 应用中心装/升级本地 fpk（一条命令，不用人在 Web UI 上点）

用法:
    python3 tools/fnos_web_install.py \
        --fpk /vol1/1000/fnos-desktop-1.11.45.fpk \
        --app fnos-desktop --version 1.11.45

    # 换机器/换号：口令只走环境变量，不要写命令行（argv 会进 ps / /proc/<pid>/cmdline）
    FNOS_WEB_HOST=<your-fnid>.fnos.net FNOS_WEB_USER=<user> \
    FNOS_WEB_PASSWORD=<password> \
    python3 tools/fnos_web_install.py --fpk ... --app fnos-desktop --version ...

## 为什么这么走

浏览器能装，命令行不能：`fnos-cli app install-fpk` 对已装应用报 10236，
`app update --package-type path` 报 10030，卸载又被 wizard 参数卡住。反过来，
面板前端自己用的三个接口（download/task → update/task → update/status）是通的，
只差一个登录态。所以这里借 Chrome 的 DevTools 协议（CDP）复用浏览器会话：
登录过一次，profile 里就留着 entry-token，以后每次都是「已登录」。

## 前置

- Chrome 带 `--remote-debugging-port=9222` 在跑（豆包云主机默认如此；
  普通桌面机可 `chrome --remote-debugging-port=9222 --user-data-dir=/tmp/fnos-web`）。
- 装了 `websocket-client`（`pip install websocket-client`）。
- fpk 已经在这台 fnOS 机器上（脚本按**面板视角的绝对路径**传，不是本机路径）。

## 登录

`/app/login` 对未认证请求一律回 `{"msg":"invalid token"}`，`/app/ticket` 只收
`{"ticket": "<一次性的 44 字符 base64>"}`——账号密码那条 POST 在浏览器里抓不到
（不是 fetch/XHR 发出的，window 钩子记录为空，CDP 也只看到 /app/ticket）。
所以干脆不猜接口：直接驱动页面填表点登录，让前端自己去发它该发的请求。
"""
import argparse
import json
import os
import sys
import time
import urllib.parse
import urllib.request

CDP = os.environ.get("FNOS_WEB_CDP") or "http://127.0.0.1:9222"
# 面板协议：老机器只开 http（5666 没有 TLS），新机器默认跳 https。
# 以前这里写死 https://，在只有 http 的机器上必然「登录失败」，所以改成可按环境覆盖。
SCHEME = os.environ.get("FNOS_WEB_SCHEME") or ""


def _base(host):
    """把 host 归一成带协议、不带尾斜杠的基地址。"""
    host = (host or "").strip().rstrip("/")
    if host.startswith("http://") or host.startswith("https://"):
        return host
    return "%s://%s" % (SCHEME or "https", host)


def http_json(url, method="GET"):
    """Chrome 111+ 起 /json/new 只收 PUT，GET 回 405（实测 Chrome/152）。"""
    req = urllib.request.Request(url, method=method)
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.load(r)


class CDPClient:
    def __init__(self, ws):
        self.ws = ws
        self.mid = 0

    def send(self, method, params=None, timeout=20):
        self.mid += 1
        mid = self.mid
        self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        t0 = time.time()
        while time.time() - t0 < timeout:
            try:
                msg = json.loads(self.ws.recv())
            except Exception:
                return None
            if msg.get("id") == mid:
                return msg
        return None

    def eval(self, expr, timeout=20):
        r = self.send("Runtime.evaluate",
                      {"expression": expr, "returnByValue": True, "awaitPromise": True},
                      timeout=timeout)
        try:
            return r["result"]["result"].get("value")
        except Exception:
            return None


def pick_target(host):
    pages = [t for t in http_json(CDP + "/json") if t["type"] == "page"]
    for t in pages:
        if host in (t.get("url") or ""):
            return t
    u = _base(host) + "/"
    t = http_json(CDP + "/json/new?" + urllib.parse.quote(u, safe=":/?=&"),
                  method="PUT")
    time.sleep(2)
    return t


def is_logged_in(c, host=None):
    """两条路任一成立就算已登录。

    只看 entry-token cookie 不够：新面板把会话放 localStorage / 前端内存里
    （实测 Chrome/152 进桌面后 document.cookie 只有 language），cookie 判据
    会把「明明已经登录」当成未登录，然后去 /login 填表——可 /login 看见有效
    会话会直接跳桌面，页面上根本没有输入框，登录流程必然失败。所以再加一条
    「打一发已鉴权的只读接口」：未登录时网关回 {"msg":"invalid token"}，
    登录后回 {"code":0,...}。
    """
    v = c.eval("""(function(){
        var m=(document.cookie||'').split('; ');
        for(var i=0;i<m.length;i++){ if(m[i].indexOf('entry-token=')===0) return m[i].length>20; }
        return false;
    })()""")
    if v:
        return True
    if not host:
        return False
    probe = api(c, _base(host) + "/app-center/v1/update/status",
                {"taskId": "auth-probe"})
    return probe.get("code") == 0


def do_login(c, host, user, pwd):
    """在登录页填表点登录。React 受控输入要用原生 setter 才会更新 state。"""
    c.send("Page.navigate", {"url": _base(host) + "/login"})
    time.sleep(4)
    js = """(function(){
      function setv(el,v){
        var s=Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype,'value').set;
        s.call(el,v);
        el.dispatchEvent(new Event('input',{bubbles:true}));
        el.dispatchEvent(new Event('change',{bubbles:true}));
      }
      var ins=document.querySelectorAll('input');
      if(ins.length<2) return 'noinputs:'+ins.length;
      setv(ins[0], %s);
      setv(ins[1], %s);
      var bs=[].slice.call(document.querySelectorAll('button'));
      for(var i=0;i<bs.length;i++){
        if(bs[i].innerText.replace(/\\s/g,'').indexOf('登录')>=0){ bs[i].click(); return 'clicked'; }
      }
      return 'nobtn';
    })()""" % (json.dumps(user), json.dumps(pwd))
    print("login ->", c.eval(js))
    for _ in range(20):
        time.sleep(0.6)
        if is_logged_in(c, host):
            return True
    return is_logged_in(c, host)


POST_HELPER = """function __post(url, body){
  var x = new XMLHttpRequest();
  x.open('POST', url, false);
  x.setRequestHeader('Content-Type','application/json');
  x.send(JSON.stringify(body));
  return x.responseText;
}"""


def api(c, url, body):
    expr = "(function(){ %s return __post(%s, %s); })()" % (
        POST_HELPER, json.dumps(url), json.dumps(body))
    out = c.eval(expr)
    try:
        return json.loads(out)
    except Exception:
        return {"raw": out}


def get_json(c, url):
    """同步 GET（XHR 同步是为了让 CDP 一次 eval 里拿到结果）。"""
    expr = ("(function(){var x=new XMLHttpRequest();x.open('GET',%s,false);"
            "x.send(null);return x.responseText;})()" % json.dumps(url))
    out = c.eval(expr)
    try:
        return json.loads(out)
    except Exception:
        return {"raw": out}


def main():
    ap = argparse.ArgumentParser()
    # 审计 F-15（2026-12-09）：这三项原来写死真机域名/账号/口令，仓库里等于明文
    # 发凭据。现在默认值一律走环境变量，命令行参数留空就直接报错，不做兜底。
    ap.add_argument("--host", default=os.environ.get("FNOS_WEB_HOST", ""),
                    help="面板域名（FN Connect 或局域网 IP:端口），默认读 FNOS_WEB_HOST")
    ap.add_argument("--user", default=os.environ.get("FNOS_WEB_USER", ""),
                    help="默认读 FNOS_WEB_USER")
    ap.add_argument("--password", default=os.environ.get("FNOS_WEB_PASSWORD", ""),
                    help="不要写在命令行（会进 ps/proc），默认读 FNOS_WEB_PASSWORD")
    ap.add_argument("--fpk", required=True, help="fpk 在 fnOS 机器上的绝对路径")
    ap.add_argument("--app", required=True, help="应用名，如 fnos-desktop")
    ap.add_argument("--version", required=True, help="包里 manifest 的版本号")
    ap.add_argument("--wizard-de", default="tv", help="安装向导选桌面环境")
    a = ap.parse_args()

    missing = [n for n, v in (("host", a.host), ("user", a.user),
                              ("password", a.password)) if not v]
    if missing:
        print("缺少 %s：用环境变量 FNOS_WEB_HOST / FNOS_WEB_USER / "
              "FNOS_WEB_PASSWORD 提供（别放到命令行参数里）" % "、".join(missing),
              file=sys.stderr)
        return 2

    import websocket
    tgt = pick_target(a.host)
    ws = websocket.create_connection(tgt["webSocketDebuggerUrl"], timeout=20,
                                     suppress_origin=True)
    c = CDPClient(ws)
    c.send("Page.enable")
    c.send("Runtime.enable")

    if is_logged_in(c, a.host):
        print("已登录（复用浏览器会话）")
    else:
        print("没有登录态，自动登录…")
        if not do_login(c, a.host, a.user, a.password):
            print("登录失败：检查账号密码 / 面板是否可达", file=sys.stderr)
            return 2
        print("登录成功")

    base = _base(a.host)

    r1 = api(c, base + "/app-center/v1/download/task",
             {"packageSourceType": "file", "path": a.fpk})
    print("download/task ->", r1)
    if r1.get("code") != 0:
        return 3
    dt = (r1.get("data") or {}).get("downloadTaskId") or ""
    # 等包解析完，否则后端会按「包里还没解析出东西」直接失败（实测 status 3）
    for _ in range(30):
        time.sleep(2)
        st = get_json(c, base + "/app-center/v1/download/status?downloadTaskId=%s"
                      % urllib.parse.quote(dt))
        d = (st or {}).get("data") or {}
        if d.get("status") == 2:
            break
        if d.get("status") not in (0, 1, None):
            print("解析安装包失败：", st, file=sys.stderr)
            return 3

    # update/info 里有 install/update 真正要的两样东西：
    #   packageVerification.fingerprint —— 未签名包必须在 systemParameters 里
    #     带 signatureConfirmation=<指纹>，否则后端在预检阶段就判失败
    #     （info.log 里只留一行 "upgrade app"，用户视角就是「点了没反应」）；
    #   wizardInfo.installedVolumeID —— 升级要装回原来那个卷。
    info = get_json(c, base + "/app-center/v1/update/info?appName=%s&updateVersion=%s"
                    "&packageType=path" % (urllib.parse.quote(a.app),
                                           urllib.parse.quote(a.version)))
    idata = (info or {}).get("data") or {}
    if (info or {}).get("code") != 0 or not idata:
        print("update/info 失败：", info, file=sys.stderr)
        return 4
    ver = idata.get("packageVerification") or {}
    wiz = idata.get("wizardInfo") or {}
    sysp = {
        "agreedToProtocol": True,
        "installVolumeID": int(wiz.get("installedVolumeID") or 0),
        "dataVolumeId": int(wiz.get("installedVolumeID") or 1),
        "immediateStart": True,
        "apiScope": {},
    }
    if ver.get("fingerprint"):
        print("签名状态=%s 指纹=%s" % (ver.get("status"), ver.get("fingerprint")))
        sysp["signatureConfirmation"] = ver["fingerprint"]

    wizard = [
        {"key": "wizard_de", "value": a.wizard_de},
        {"key": "wizard_ime", "value": "true"},
        {"key": "wizard_audio", "value": "true"},
        {"key": "wizard_autostart", "value": "true"},
        {"key": "wizard_stop_deps", "value": "true"},
        {"key": "wizard_user", "value": ""},
        {"key": "wizard_root_login", "value": "false"},
        {"key": "wizard_panel_pwd", "value": ""},
    ]
    r2 = api(c, base + "/app-center/v1/update/task",
             {"appName": a.app,
              "packageType": "path",
              "updateVersion": a.version,
              "path": a.fpk,
              "systemParameters": sysp,
              "customParameters": wizard if wiz.get("hasWizard") else []})
    print("update/task ->", r2)
    if r2.get("code") != 0:
        return 4
    tid = r2["data"]["taskId"]

    # status: 0/1 = 跑, 2 = 成功, 5 = 任务过期清理, 其他 = 失败
    last = None
    for i in range(60):
        time.sleep(3)
        st = api(c, base + "/app-center/v1/update/status", {"taskId": tid}) or {}
        d = st.get("data") or {}
        cur = (d.get("progress"), d.get("status"))
        if cur != last:
            print("  [%3ds] progress=%s status=%s" % ((i + 1) * 3, cur[0], cur[1]))
            last = cur
        if d.get("status") == 2:
            print("安装完成：%s %s" % (a.app, a.version))
            return 0
        if d.get("status") not in (0, 1, None):
            print("异常状态：", st, file=sys.stderr)
            return 5
    print("超时未完成", file=sys.stderr)
    return 6


if __name__ == "__main__":
    sys.exit(main())
