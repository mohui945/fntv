"""站点适配表：**一处**回答「这个地址是什么站点、要不要注入遥控脚本」。

以前这套判断散在三处，各自一套写法：
  * 启动器里按端口/路径 if-else（注入、光鸭自动登录、红果特判……）
  * tv_inject.js 里再写一遍 pathname.indexOf("/v/") …
  * 面板「打开某个应用」时又按 app id 猜一次

站点改版 / 新增站点要改三遍，改漏一处就出现「页面能开、遥控器不能用」。
现在只留这张表：Python 侧 `choose(url)`，JS 侧拿启动器注入的
`window.__FNTV_NAV`（同一个表序列化出去），两边不再各写一套。

表里只放「事实」（哪个 host/端口/路径属于谁、要不要注入、要不要接管按键、
要不要自绘播放条），站点具体怎么处理仍在适配脚本里。
"""

from __future__ import annotations

import re

from . import ports as P


class Site:
    """一个站点/页面类型。匹配顺序 = 声明顺序，先具体后笼统。"""

    __slots__ = ("id", "label", "ports", "paths", "hosts",
                 "inject", "own_remote", "autologin", "native_video")

    def __init__(self, id, label, ports=(), paths=(), hosts=(),
                 inject=False, own_remote=False, autologin=False,
                 native_video=False):
        self.id = id
        self.label = label
        self.ports = tuple(ports)
        self.paths = tuple(paths)
        self.hosts = tuple(h.lower() for h in hosts)
        self.inject = inject
        self.own_remote = own_remote
        self.autologin = autologin
        # True = 本站视频统一交给原生播放器（mpv 叠层硬解），WebEngine 只画页面。
        # 见 report 第 5 项第三步：能拿到直链的片源不再走浏览器软解。
        self.native_video = native_video

    def match(self, url):
        """返回 True/False：只看 scheme 之后的 host[:port] 与 path。"""
        m = re.match(r"^[a-zA-Z]+://([^/?#]+)([^?#]*)", url or "")
        if not m:
            return False
        hostport, path = m.group(1).lower(), m.group(2) or "/"
        host, _, port = hostport.partition(":")
        path = path if path.startswith("/") else "/" + path
        if self.hosts and host not in self.hosts:
            return False
        if self.ports and port and int(port) not in self.ports:
            return False
        if self.ports and not port:
            # 没写端口：只有 host 命中且站点声明了 host 才算（避免把公网 443 混进来）
            if host not in self.hosts:
                return False
        if self.paths:
            return any(path.startswith(p) for p in self.paths)
        return bool(self.ports or self.hosts)

    def to_json(self):
        return {"id": self.id, "label": self.label,
                "ports": list(self.ports), "paths": list(self.paths),
                "hosts": list(self.hosts), "inject": self.inject,
                "ownRemote": self.own_remote, "autologin": self.autologin,
                "nativeVideo": self.native_video}

    def __repr__(self):  # pragma: no cover
        return "<Site %s>" % self.id


# —— 本机服务（飞牛自己的页面）——
PANEL = Site("panel", "面板", ports=(P.PANEL,), inject=False)
FILES = Site("files", "文件", ports=(P.FILES,), inject=False,
             native_video=True)
# 直播：2.7.85 起没有网页版了（原生窗口 live_native，mpv --wid 自绘菜单），
# 8765 只剩 /api/channels 频道表后端。所以这里不再登记站点——没有任何页面
# 需要注入遥控脚本。端口本身仍由 ports.py 提供（后端与原生版都要用）。
ALBUM_LOCAL = Site("album-local", "相册", ports=(P.ALBUM,), inject=False,
                   native_video=True)
GUANGYA_LOCAL = Site("guangya-local", "光鸭", ports=(P.GUANGYA,),
                     inject=False, own_remote=True, autologin=True)

# —— 飞牛影视/音乐/相册（同一个 Web 服务，按路径区分）——
# 必须连端口一起比（5666 明文 / 5667 HTTPS）：只比路径会让任意站点的 /v/
# 被当成飞牛影视注入（外部站点的 /v/x 曾被打进方向键拦截）。
FNOS_WEB_PORTS = (5666, 5667)
FNOS_VIDEO = Site("fnos-video", "飞牛影视", ports=FNOS_WEB_PORTS,
                  paths=("/v/",), inject=True, own_remote=False,
                  native_video=True)
FNOS_MUSIC = Site("fnos-music", "飞牛音乐", ports=FNOS_WEB_PORTS,
                  paths=("/music/",), inject=True)
FNOS_ALBUM = Site("fnos-album", "飞牛相册", ports=FNOS_WEB_PORTS,
                  paths=("/p/",), inject=True, native_video=True)

# —— 第三方站点（只按 host 认，不看端口）——
GUANGYA = Site("guangya", "光鸭云盘", hosts=("guangya.com", "www.guangya.com",
                                            "cdn.guangya.com"),
               inject=False, own_remote=True, autologin=True)
HONGGUO = Site("hongguo", "红果短剧", hosts=("hongguo.com", "www.hongguo.com"),
               inject=False, own_remote=True)
QUARK = Site("quark", "夸克", hosts=("quark.cn", "pan.quark.cn"),
             inject=False, own_remote=True)

SITES = (PANEL, FILES, ALBUM_LOCAL, GUANGYA_LOCAL,
         FNOS_VIDEO, FNOS_MUSIC, FNOS_ALBUM,
         GUANGYA, HONGGUO, QUARK)


def choose(url):
    """返回命中的 Site；没命中返回 None（= 不注入、不接管按键）。"""
    for site in SITES:
        if site.match(url):
            return site
    return None


def should_inject(url):
    site = choose(url)
    return bool(site and site.inject)


def wants_autologin(url):
    site = choose(url)
    return bool(site and site.autologin)


def payload():
    """给 JS 的表（启动器拼进 window.__FNTV_NAV）。端口不写死，全来自 ports。"""
    return {"sites": [s.to_json() for s in SITES],
            "live": P.LIVE}
