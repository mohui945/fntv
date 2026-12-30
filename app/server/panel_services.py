# coding: utf-8
"""面板显式服务接口与默认实现。

`panel.py` 是唯一的 composition root：它把配置存储、认证、后台任务、安装状态机和
NAS 凭据/会话能力分别注入具体实现，再放进 `PanelServices` 交给 HTTP server。
路由与 Handler 只依赖这里的接口，不再直接访问 `_P` 的模块全局变量。

默认适配器在构造时接收函数依赖（通常是指向 `panel.py` / `panel_install.py` 的
lambda），因此既有测试对 `panel.<name>` 的 monkeypatch 仍然生效；新测试可以直接
注入 fake 服务。
"""
from __future__ import annotations

import json
import secrets
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, Mapping, MutableMapping, Protocol, Tuple, runtime_checkable


@runtime_checkable
class ConfigStore(Protocol):
    """面板配置（desktop.conf）的读写与对外脱敏。"""

    def read(self) -> Dict[str, str]:
        ...

    def write(self, values: Dict[str, str]) -> None:
        ...

    def redact(self, conf: Dict[str, str]) -> Dict[str, str]:
        ...


@runtime_checkable
class AuthService(Protocol):
    """面板认证：口令域、登录校验、会话 token 与吊销。"""

    def default_user(self) -> str:
        ...

    def password_domain(self) -> str:
        ...

    def panel_user(self) -> str:
        ...

    def must_change_password(self) -> bool:
        ...

    def password_matches(self, supplied: str, stored: str) -> bool:
        ...

    def hash_password(self, password: str) -> str:
        ...

    def authenticate_credentials(self, username: str, password: str,
                                 password_domain: str | None = None) -> bool:
        ...

    def authenticate_cookie(self, password_domain: str, cookie: str) -> bool:
        ...

    def issue_token(self, password_domain: str) -> str:
        ...

    def revoke_password(self, password_domain: str) -> None:
        ...

    def revoke_all(self) -> None:
        ...

    def token_ttl_seconds(self) -> int:
        ...


@runtime_checkable
class TaskManager(Protocol):
    """按名字登记的后台任务（安装、桌面启停、驱动操作等）入口。

    `submit` 只负责校验并提交任务，返回 `(accepted, error)`；任务的进度由对应
    的 `status` 查询，和现有安装/启停状态文件保持一致。
    """

    def submit(self, name: str, *args: Any, **kwargs: Any) -> Tuple[bool, str]:
        ...

    def status(self, name: str) -> Dict[str, Any]:
        ...

    def cancel(self, name: str) -> bool:
        ...


@runtime_checkable
class Installer(Protocol):
    """FPK 安装 / 升级状态机。"""

    def install(self, package_path: str = "",
                options: Dict[str, Any] | None = None) -> Dict[str, Any]:
        ...

    def rollback(self, operation_id: str) -> Dict[str, Any]:
        ...

    def state(self) -> Dict[str, Any]:
        ...


@runtime_checkable
class NasClient(Protocol):
    """NAS 账号、凭据以及与 NAS 会话相关的媒体登录。"""

    def current_user(self) -> str:
        ...

    def has_credentials(self) -> bool:
        ...

    def apply_credentials(self, conf: Dict[str, str]) -> bool:
        ...

    def login_media(self, server: str, username: str,
                    password: str) -> Tuple[str, str]:
        ...

    def login_media_via_helper(self, server: str, username: str,
                               password: str) -> Dict[str, Any]:
        ...


class PanelConfigStore:
    """默认 ConfigStore：把现有纯函数适配成显式接口。"""

    def __init__(self, read_fn: Callable[[], Dict[str, str]],
                 write_fn: Callable[[Dict[str, str]], None],
                 redact_fn: Callable[[Dict[str, str]], Dict[str, str]]):
        self._read = read_fn
        self._write = write_fn
        self._redact = redact_fn

    def read(self) -> Dict[str, str]:
        return self._read()

    def write(self, values: Dict[str, str]) -> None:
        self._write(values)

    def redact(self, conf: Dict[str, str]) -> Dict[str, str]:
        return self._redact(conf)


class PanelAuthService:
    """默认 AuthService，所有行为依赖都由构造参数显式注入。"""

    def __init__(self, config: ConfigStore, *, password_matches: Callable[[str, str], bool],
                 stored_is_default: Callable[[str], bool],
                 hash_password: Callable[[str], str],
                 norm_bool: Callable[[Any, str], bool],
                 default_user: str, default_pwd_hash: str,
                 token_store: MutableMapping[str, Tuple[str, float]],
                 token_ttl: int, clock: Callable[[], float],
                 token_factory: Callable[[], str],
                 const_eq: Callable[[Any, Any], bool]):
        self._config = config
        self._password_matches = password_matches
        self._stored_is_default = stored_is_default
        self._hash_password = hash_password
        self._norm_bool = norm_bool
        self._default_user = default_user
        self._default_pwd_hash = default_pwd_hash
        self._tokens = token_store
        self._token_ttl = int(token_ttl)
        self._clock = clock
        self._token_factory = token_factory
        self._const_eq = const_eq

    def default_user(self) -> str:
        return self._default_user

    def password_domain(self) -> str:
        return self._config.read().get("panel_pwd") or self._default_pwd_hash

    def panel_user(self) -> str:
        raw = self._config.read().get("panel_user") or self._default_user
        return str(raw).strip() or self._default_user

    def must_change_password(self) -> bool:
        conf = self._config.read()
        if self._norm_bool(conf.get("panel_must_change"), "0") == "1":
            return True
        return bool(self._stored_is_default(conf.get("panel_pwd")))

    def password_matches(self, supplied: str, stored: str) -> bool:
        return bool(self._password_matches(supplied, stored))

    def hash_password(self, password: str) -> str:
        return self._hash_password(password)

    def authenticate_credentials(self, username: str, password: str,
                                 password_domain: str | None = None) -> bool:
        if not password:
            return False
        want = password_domain or self.password_domain()
        if not self._password_matches(password, want):
            return False
        return bool(self._const_eq(str(username or ""), self.panel_user()))

    def authenticate_cookie(self, password_domain: str, cookie: str) -> bool:
        if not cookie:
            return False
        entry = self._tokens.get(password_domain)
        if not entry:
            return False
        token, issued = entry
        if self._clock() - float(issued) > self._token_ttl:
            self._tokens.pop(password_domain, None)
            return False
        return bool(self._const_eq(cookie, token))

    def issue_token(self, password_domain: str) -> str:
        entry = self._tokens.get(password_domain)
        now = self._clock()
        if entry and now - float(entry[1]) <= self._token_ttl:
            return entry[0]
        token = self._token_factory()
        self._tokens[password_domain] = (token, now)
        return token

    def revoke_password(self, password_domain: str) -> None:
        self._tokens.pop(password_domain, None)

    def revoke_all(self) -> None:
        self._tokens.clear()

    def token_ttl_seconds(self) -> int:
        return self._token_ttl


class PanelTaskManager:
    """默认 TaskManager：把启动器/状态查询函数按业务名显式登记。

    这里不自己起线程：安装、桌面启停、驱动操作都必须交给特权 helper/systemd
    单元脱离面板进程运行，启动与状态查询本来就是现成函数；把它们集中到这一层，
    路由只需要说清要提交哪个业务任务即可。
    """

    def __init__(self, *,
                 starters: Mapping[str, Callable[..., Tuple[bool, str]]],
                 statuses: Mapping[str, Callable[[], Dict[str, Any]]],
                 cancellers: Mapping[str, Callable[[], bool]] | None = None):
        self._starters = dict(starters)
        self._statuses = dict(statuses)
        self._cancellers = dict(cancellers or {})

    def names(self) -> Tuple[str, ...]:
        return tuple(self._starters)

    def submit(self, name: str, *args: Any, **kwargs: Any) -> Tuple[bool, str]:
        starter = self._starters.get(name)
        if starter is None:
            return False, "未知后台任务：%s" % name
        try:
            result = starter(*args, **kwargs)
        except Exception as exc:                       # noqa: BLE001
            return False, "提交任务失败：%r" % (exc,)
        if isinstance(result, tuple) and len(result) == 2:
            return bool(result[0]), str(result[1] or "")
        return bool(result), ""

    def status(self, name: str) -> Dict[str, Any]:
        getter = self._statuses.get(name)
        if getter is None:
            return {"state": "unknown", "error": "未知后台任务：%s" % name}
        try:
            value = getter()
        except Exception as exc:                       # noqa: BLE001
            return {"state": "error", "error": repr(exc)}
        return value if isinstance(value, dict) else dict(value or {})

    def cancel(self, name: str) -> bool:
        canceller = self._cancellers.get(name)
        if canceller is None:
            return False
        try:
            return bool(canceller())
        except Exception:                              # noqa: BLE001
            return False


class PanelInstaller:
    """默认 Installer：把现有 install_now 状态机适配成显式接口。"""

    def __init__(self, *,
                 start_fn: Callable[[], Tuple[bool, str]],
                 state_fn: Callable[[], Dict[str, Any]],
                 rollback_fn: Callable[[str], Any] | None = None):
        self._start = start_fn
        self._state = state_fn
        self._rollback = rollback_fn

    def install(self, package_path: str = "",
                options: Dict[str, Any] | None = None) -> Dict[str, Any]:
        # 当前 FPK 的安装由应用中心回调触发，面板只负责启动「包用户运行时部署」
        # 状态机，因此这里不接受任意包路径，避免暴露一个实际不会执行的参数。
        if package_path:
            return {"ok": False, "error": "当前安装方式不接受外部包路径"}
        ok, err = self._start()
        return {"ok": bool(ok), "error": str(err or "")}

    def rollback(self, operation_id: str) -> Dict[str, Any]:
        if self._rollback is None:
            return {"ok": False, "error": "当前安装方式不支持安装回滚"}
        try:
            result = self._rollback(operation_id)
        except Exception as exc:                       # noqa: BLE001
            return {"ok": False, "error": repr(exc)}
        if isinstance(result, dict):
            return result
        if isinstance(result, tuple) and len(result) == 2:
            return {"ok": bool(result[0]), "error": str(result[1] or "")}
        return {"ok": bool(result), "error": ""}

    def state(self) -> Dict[str, Any]:
        value = self._state()
        return value if isinstance(value, dict) else dict(value or {})


class PanelNasClient:
    """默认 NasClient：显式注入配置存储、相册凭据写入和影视TV 登录实现。"""

    def __init__(self, config: ConfigStore, *,
                 apply_album_creds: Callable[[Dict[str, str]], bool],
                 login_media: Callable[[str, str, str], Tuple[str, str]],
                 login_media_via_helper: Callable[[str, str, str], Dict[str, Any]]):
        self._config = config
        self._apply_album_creds = apply_album_creds
        self._login_media = login_media
        self._login_media_via_helper = login_media_via_helper

    def current_user(self) -> str:
        return str(self._config.read().get("nas_user") or "").strip()

    def has_credentials(self) -> bool:
        conf = self._config.read()
        return bool(str(conf.get("nas_user") or "").strip()
                    and conf.get("nas_pass"))

    def apply_credentials(self, conf: Dict[str, str]) -> bool:
        if not str(conf.get("nas_user") or "").strip():
            return True
        return bool(self._apply_album_creds(conf))

    def login_media(self, server: str, username: str,
                    password: str) -> Tuple[str, str]:
        return self._login_media(server, username, password)

    def login_media_via_helper(self, server: str, username: str,
                               password: str) -> Dict[str, Any]:
        return self._login_media_via_helper(server, username, password)


@dataclass(frozen=True)
class PanelServices:
    config: ConfigStore
    auth: AuthService
    tasks: TaskManager
    installer: Installer
    nas: NasClient

# ---- 手机遥控局域网配对窗口（4 位配对码） ----
# 纯函数 + 注入写文件回调，供面板组合根薄封装；不直接访问面板全局或 _P。

def read_remote_pair(path):
    """读配对窗口文件（新版 JSON，兼容旧版纯到期时间戳）。返回 (until, code)。"""
    try:
        with open(path, encoding="utf-8") as fh:
            raw = (fh.read() or "").strip()
    except OSError:
        return 0.0, ""
    if not raw:
        return 0.0, ""
    try:
        obj = json.loads(raw)
    except ValueError:
        try:
            return float(raw), ""
        except ValueError:
            return 0.0, ""
    if isinstance(obj, dict):
        try:
            until = float(obj.get("until") or 0)
        except (TypeError, ValueError):
            until = 0.0
        code = str(obj.get("code") or "").strip()
        return until, code if len(code) == 4 and code.isdigit() else ""
    try:
        return float(obj), ""
    except (TypeError, ValueError):
        return 0.0, ""


def remote_pair_left(path):
    return max(0, int(read_remote_pair(path)[0] - time.time()))


def remote_pair_code(path):
    until, code = read_remote_pair(path)
    return code if until > time.time() else ""


def open_remote_pair(path, seconds, write_file, log=None):
    """打开配对窗口并生成 4 位配对码，返回 (剩余秒数, 配对码)。"""
    try:
        seconds = max(30, min(3600, int(seconds)))
    except (TypeError, ValueError):
        seconds = 120
    code = "%04d" % secrets.randbelow(10000)
    until = time.time() + seconds
    write_file(path, json.dumps({"until": int(until), "code": code}),
               mode=0o644, log=log)
    if log:
        log("手机遥控配对窗口已打开：%d 秒" % seconds)
    return seconds, code


def migrate_native_entries(*, default_entries, conf_path, write_fn, on_saved, log_fn,
                           discover=None):
    """纯原生模式：把旧清单里的网页入口迁成原生命令，并丢弃其他网页条目。

    返回变更条数（含丢弃）。保留用户拖好的 pos/icon/added_by 与插件/语音条目。
    非内置应用（如光鸭云盘）若匹配到已安装的同名原生客户端也就地迁移，
    避免升级时把用户的首页钉位和应用条目一起丢掉。
    依赖由调用方显式注入，避免模块反向读取面板全局。
    """
    try:
        with open(conf_path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return 0
    if not isinstance(data, dict) or not isinstance(data.get("apps"), list):
        return 0
    builtin = {e["name"]: e for e in default_entries}
    native_cmds = {}
    if callable(discover):
        try:
            for item in discover() or []:
                if not isinstance(item, dict):
                    continue
                if str(item.get("type") or "").strip().lower() != "native":
                    continue
                name = str(item.get("name") or "").strip()
                cmd = str(item.get("cmd") or "").strip()
                if name and cmd and name not in native_cmds:
                    native_cmds[name] = cmd
        except Exception:                           # noqa: BLE001
            pass
    out = []
    changed = 0
    for app in data["apps"]:
        if not isinstance(app, dict):
            changed += 1
            continue
        name = str(app.get("name") or "")
        typ = str(app.get("type") or "").strip().lower()
        if typ in ("plugin", "voice"):
            out.append(app)
            continue
        bi = builtin.get(name)
        if bi is not None:
            target_cmd = str(bi.get("cmd") or "")
        elif typ != "native":
            target_cmd = native_cmds.get(name, "")
        else:
            target_cmd = ""
        if target_cmd and (typ != "native" or app.get("cmd") != target_cmd):
            migrated = dict(app)
            migrated["type"] = "native"
            migrated["cmd"] = target_cmd
            migrated.pop("url", None)
            if not migrated.get("icon") and bi is not None and bi.get("icon"):
                migrated["icon"] = bi["icon"]
            if "voice" not in migrated and bi is not None and bi.get("voice"):
                migrated["voice"] = bi["voice"]
            if not migrated.get("added_by"):
                migrated["added_by"] = "default" if bi is not None else "user"
            out.append(migrated)
            changed += 1
            continue
        if bi is not None:
            out.append(app)
            continue
        # 非内置且没有原生 cmd 的网页/坏条目：纯原生桌面不再支持
        if typ == "native" and str(app.get("cmd") or "").strip():
            out.append(app)
        elif app.get("url") or typ in ("web", ""):
            changed += 1
            continue
        else:
            out.append(app)
    if changed:
        data["apps"] = out
        try:
            write_fn(conf_path, json.dumps(data, ensure_ascii=False, indent=2),
                     mode=0o644)
            on_saved()
            log_fn("纯原生清单迁移：更新/移除 %d 条网页入口" % changed)
        except OSError as exc:
            log_fn("纯原生清单迁移写盘失败：%r" % (exc,))
            return 0
    return changed
