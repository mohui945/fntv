# coding: utf-8
"""panel_musicweb: 音乐TV 设置并入面板（原独立 webconfig :18631）。

webconfig.py（随包在 /usr/local/bin/fnos-tv-music）的逻辑层函数本来就是
「与 HTTP 解耦、便于单测」写的：settings_payload / save_settings / probe /
save_and_login / collect_state / cache_stats / clear_cache / restart_app 全部
只吃一个 cfg 对象。这里按文件路径把 webconfig 装进来直接复用这些函数——
改音乐 TV 的设置规则只动 webconfig.py 一处，面板这边不用跟。

两条执行路径（与 write_media_tv_config 的双路完全同构）：
- 面板以 root 跑（开发机）时在面板进程内直接加载执行；
- 面板以包用户 fnos-desktop 跑（真机）时走既有特权通道：把 {op, payload}
  投递到 /run/fntv/musicweb.json，helper 白名单动词 music-web → root 侧
  `panel.py music-web`，root 在该子进程里 setuid 到桌面用户（配置/缓存的
  属主都是桌面用户的，root 直接写会把文件属主改成 root、应用下次就写不动
  了，所以必须降权执行），再加载 webconfig 逻辑层完成动作。

为什么 importlib 按路径加载而不 sys.path import：webconfig 自身的 import 是
`from core import ...`（相对它所在目录），而影视TV 也有一份 core/ 包
（/usr/local/bin/fnos-tv-media/core），sys.path 全局插入会撞包名。按路径
加载让 webconfig 自己把它的目录插到 sys.path[0]，core 归它，加载完再摘掉，
不留全局污染。

设置 UI 是面板单页（panel_static.py）里的原生卡片，和影视TV 设置卡同一套
样式，数据全走 /api/music/*（契约表 session 权限，跨站/JSON 守卫沿用面板
既有两道闸；webconfig 的 CSRF cookie 不再需要——那是它独立 18631 时代
自己当源站才要的）。面板不托管 webconfig 自带的 webui/index.html：那套
页面和面板两副面孔，用户点名不要「跳转 + 两页面硬拼」。

对外统一走 music_web_invoke(op, payload)：返回 (HTTP码, dict)，ValueError/
MusicApiError 在这里折成 400/502，路由层不再认识音乐TV 的异常类型。
"""
from __future__ import annotations

import importlib.util
import threading

__all__ = ['music_web_available', 'music_web_invoke',
           'music_web_reset', 'music_web_root_execute']


def _music_dir():
    return getattr(_P, "MUSIC_TV_DIR", "/usr/local/bin/fnos-tv-music")


_lock = threading.Lock()
_mod = None            # root 路径下缓存的 webconfig 模块
_cfg = None            # root 路径下缓存的 Config（root 自己的 HOME）


def _webconfig_path():
    return _P.os.path.join(_music_dir(), "webconfig.py")


def _drop_new_top_packages(before_modules):
    """摘掉本次加载 webconfig 新引入的顶层 core/ui/player 包。

    webconfig 自己把音乐TV 目录插到 sys.path[0] 后 `from core import ...`；
    影视TV 也有一份顶层 core。只摘 sys.path 不够——sys.modules 里的 core 会
    留给后续任何按路径加载 media-tv 的代码，导致导入到错误的包。
    """
    for name in list(_P.sys.modules):
        if name in before_modules:
            continue
        if name in ("core", "ui", "player") or name.startswith(
                ("core.", "ui.", "player.")):
            _P.sys.modules.pop(name, None)


def music_web_available():
    """部署在位（webconfig.py + 设置页都在）才有设置页可言。"""
    d = _music_dir()
    return _P.os.path.isfile(_P.os.path.join(d, "webconfig.py"))


def music_web_reset():
    """清掉 root 路径下已加载的 webconfig 缓存（单测换部署目录用）。"""
    global _mod, _cfg
    with _lock:
        _mod = None
        _cfg = None


def _load_root():
    """root 路径：按路径装 webconfig 模块并缓存（root 自己的 HOME）。"""
    global _mod, _cfg
    if _mod is not None:
        return _mod
    path = _webconfig_path()
    if not _P.os.path.isfile(path):
        return None
    with _lock:
        if _mod is None:
            before_modules = set(_P.sys.modules)
            spec = importlib.util.spec_from_file_location("fnmt_webconfig", path)
            mod = importlib.util.module_from_spec(spec)
            try:
                spec.loader.exec_module(mod)   # 内部会把 MUSIC_DIR 插到 sys.path[0]
                _mod = mod
                _cfg = mod.config_mod.Config(None)
            finally:
                # 摘掉 webconfig 插的路径与它引入的顶层 core/ui 包，别让
                # panel 之后 import 的 `core`（影视TV 也有一份）撞到音乐TV 的包。
                try:
                    while _music_dir() in _P.sys.path:
                        _P.sys.path.remove(_music_dir())
                except Exception:
                    pass
                _drop_new_top_packages(before_modules)
    return _mod


def _run_op(mod, cfg, op, payload):
    """执行一个设置动作。抛 ValueError / mod.MusicApiError / 其他异常，
    由调用方折成 HTTP 码。"""
    if op == "state":
        st = mod.collect_state(cfg)
        st["ok"] = True
        return 200, st
    if op == "test":
        server = mod.normalize_server(payload.get("server"))
        user = (payload.get("username") or "").strip()
        pwd = payload.get("password") or cfg.get("password") or ""
        if not server or not user:
            raise ValueError("请填写服务器地址和用户名")
        if not pwd:
            raise ValueError("请填写密码")
        info, account, _token = mod.probe(server, user, pwd,
                                          cfg.device_id, timeout=8)
        return 200, {"ok": True,
                     "server_name": info.name or "",
                     "server_version": info.version or "",
                     "media_version": info.media_version or "",
                     "user_name": account.name or user}
    if op == "save":
        result = mod.save_and_login(cfg, payload.get("server"),
                                    payload.get("username"),
                                    payload.get("password"))
        return 200, {"ok": True, "result": result,
                     "state": mod.collect_state(cfg)}
    if op == "settings":
        return 200, {"ok": True, "settings": mod.save_settings(cfg, payload),
                     "app_running": mod.app_running()}
    if op == "cache-clear":
        return 200, {"ok": True, "cache": mod.clear_cache(cfg)}
    if op == "restart":
        running = mod.app_running()
        if running:
            mod.restart_app()
        return 200, {"ok": True, "was_running": running,
                     "app_running": mod.app_running()}
    return 404, {"ok": False, "error": "unknown op"}


def _invoke_root(op, payload):
    """root 路径：面板进程内直接执行。"""
    mod = _load_root()
    if mod is None:
        return 503, {"ok": False,
                     "error": "音乐TV 未部署（/usr/local/bin/fnos-tv-music 缺失）"}
    return _run_op(mod, _cfg, op, payload)


def _invoke_via_helper(op, payload):
    """真机路径：投递 + helper → root 子进程降权到桌面用户执行。

    root 侧把结果 JSON 打在 stdout，"_code" 是 HTTP 语义的状态码；
    其他字段原样透传。
    """
    import json as _json
    body = _json.dumps({"op": op, "payload": payload}, ensure_ascii=False)
    if not _P.spool_write("musicweb.json", body):
        return 500, {"ok": False, "error": "写音乐TV 设置投递文件失败"}
    rc, out = _P.helper("music-web", timeout=120)
    text = (out or "").strip()
    try:
        result = _json.loads(text)
    except ValueError:
        return 500, {"ok": False,
                     "error": "音乐TV 设置动作无结果：%s" % (text[-160:] or "helper 无输出")}
    if not isinstance(result, dict):
        return 500, {"ok": False, "error": "音乐TV 设置动作返回了非对象结果"}
    code = result.pop("_code", 500 if rc != 0 else 200)
    return (code if rc == 0 else 500), result


def music_web_root_execute(op, payload, config_path):
    """root 子命令（panel.py music-web）用：已降权到桌面用户、以给定配置
    路径执行动作。每次全新加载 webconfig（一次性进程，不缓存）。"""
    path = _webconfig_path()
    if not _P.os.path.isfile(path):
        return 503, {"ok": False,
                     "error": "音乐TV 未部署（/usr/local/bin/fnos-tv-music 缺失）"}
    before_modules = set(_P.sys.modules)
    spec = importlib.util.spec_from_file_location("fnmt_webconfig_root", path)
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
        cfg = mod.config_mod.Config(config_path)
        return _run_op(mod, cfg, op, payload)
    except mod.MusicApiError as e:
        return 502, {"ok": False, "error": mod.describe_error(e)}
    except ValueError as e:
        return 400, {"ok": False, "error": str(e)}
    except Exception as e:  # noqa: BLE001 — 与 webconfig 同策略：500 带原因
        return 500, {"ok": False, "error": "内部错误：%s" % e}
    finally:
        try:
            while _music_dir() in _P.sys.path:
                _P.sys.path.remove(_music_dir())
        except Exception:
            pass
        _drop_new_top_packages(before_modules)


def music_web_invoke(op, payload=None):
    """op ∈ state/test/save/settings/cache-clear/restart → (HTTP码, dict)。"""
    payload = payload if isinstance(payload, dict) else {}
    try:
        if _P.am_root() or _P.PACKAGE_MODE:
            code, result = _invoke_root(op, payload)
        else:
            code, result = _invoke_via_helper(op, payload)
        return code, result
    except ValueError as e:
        return 400, {"ok": False, "error": str(e)}
    except Exception as e:  # noqa: BLE001 — 任何一层炸了都不能拖垮面板
        return 500, {"ok": False, "error": "内部错误：%s" % e}
