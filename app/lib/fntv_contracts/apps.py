# coding: utf-8
"""内置应用清单：唯一的一份。

以前启动器（DEFAULT_APPS）和面板（BUILTIN_TV_APPS）各抄一份，图标名、
位置、命令路径都要手工对齐，审计 #7/#18 就是这件事。现在两边都从这里
取，谁要加一个内置应用只改这一个文件。
"""

from . import ports

# 可执行入口（安装时铺到 /usr/local/bin）
CMD = {
    "media": "/usr/local/bin/fnos-tv-media-run",
    "live": "/usr/local/bin/fnos-tv-live-native",
    "panel": "/usr/local/bin/fnos-tv-panel",   # 面板不走这条，保留名字用
}

MEDIA_TV_RUN = CMD["media"]
LIVE_NATIVE_RUN = CMD["live"]

# kind: native 用 cmd 起进程，web 用 url 打开网页。
# url 里的 {nas} 换成 NAS 地址，{live}/{album}/{guangya}/{files}/{panel} 换成
# 本地后端端口——端口一律来自 ports，不在这里写字面量。
BUILTIN_APPS = (
    {"name": "影视TV", "kind": "native", "cmd": "media",
     "icon": "media.png", "pos": [0, 2], "source": "自建"},
    {"name": "直播", "kind": "native", "cmd": "live",
     "icon": "live.png", "pos": [2, 2], "source": "自建"},
    {"name": "音乐", "kind": "web", "url": "{nas}/music/",
     "icon": "music.png", "source": "内置"},
    {"name": "相册", "kind": "web", "url": "http://127.0.0.1:{album}/",
     "icon": "photos.png", "pos": [1, 2], "source": "自建"},
    {"name": "光鸭云盘", "kind": "web",
     "url": "http://127.0.0.1:{guangya}/app/guangyapan-tv/",
     "icon": "guangya.png", "source": "自建"},
    {"name": "文件管理", "kind": "web", "url": "http://127.0.0.1:{files}/",
     "icon": "files.png", "source": "自建"},
    {"name": "桌面面板", "kind": "web", "url": "http://127.0.0.1:{panel}/",
     "icon": "panel.png", "source": "自建"},
)

# NAS 页面路径 -> fnOS 应用包名：磁贴指向的应用到底装没装
PATH_PKGS = (("/v/", "trim.media"), ("/music/", "trim.music"),
             ("/p/", "trim.photos"))
# 本机代理端口 -> 上游应用包（相册 8766 自带后端，不登记依赖）
LOCAL_PORT_PKGS = {ports.GUANGYA: "guangyapan-tv"}
# 扫描时跳过的包：这些入口已由自建应用接管
SKIP_PKGS = {"guangyapan-tv", "trim.media"}

# 网页版「影视」退役，换成原生「影视TV」
RETIRED_MEDIA_APP = "影视"
RETIRED_MEDIA_REPLACEMENT = "影视TV"


def _ports_map():
    return {"live": ports.LIVE, "album": ports.ALBUM,
            "guangya": ports.GUANGYA, "files": ports.FILES,
            "panel": ports.PANEL}


def builtin_apps(nas_url="", with_source=True):
    """渲染成可直接进清单/进注册表的字典列表。

    nas_url 为空时 {nas} 保留原样（面板在写配置前会自己填），不会拼出
    「://music/」这种半截地址。
    """
    values = _ports_map()
    values["nas"] = nas_url or "{nas}"
    out = []
    for item in BUILTIN_APPS:
        app = {"name": item["name"], "icon": item["icon"]}
        if item["kind"] == "native":
            app["type"] = "native"
            app["cmd"] = CMD[item["cmd"]]
        else:
            app["url"] = item["url"].format(**values)
        if item.get("pos"):
            app["pos"] = list(item["pos"])
        if with_source:
            app["source"] = item["source"]
        out.append(app)
    return out


def builtin_by_name(nas_url="", with_source=True):
    return {a["name"]: a for a in builtin_apps(nas_url, with_source)}
