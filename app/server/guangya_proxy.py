#!/usr/bin/env python3
"""光鸭云盘 TV —— 本地反代：把 /app/guangyapan-tv/* 转发到应用自己的 Unix Socket。

为什么需要它：光鸭云盘的入口是飞牛统一网关（/app/guangyapan-tv/ + app.sock），
网关会校验 entry token，TV 启动器直接访问会被回 200 + "invalid token"。
在 NAS 本机，我们可以直接连它的 socket（权限 666），绕开网关做一层同源反代，
这样 TV 只访问 http://127.0.0.1:8767/app/guangyapan-tv/ 就行。
"""

import glob
import http.client
import json
import os
import socket
import sys
import time
import traceback
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
# 端口/接口来自公共契约包（仓库 app/lib，装机 /usr/local/bin）
_REPO_LIB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib")
for _cand in ("/usr/local/bin", "/usr/lib/fntv/python", _REPO_LIB,
              os.path.dirname(os.path.abspath(__file__))):
    if os.path.isdir(os.path.join(_cand, "fntv_contracts")):
        if _cand not in sys.path:
            sys.path.insert(0, _cand)
        break
from fntv_contracts import api as C_API, paths as C_PATHS, ports as C_PORTS



PORT = C_PORTS.GUANGYA
HOST = "127.0.0.1"

# 光鸭云盘装在哪个存储卷由用户决定（/vol1、/vol2、/vol3…），**不能写死**。
# 真机教训：这里原来是 "/vol3/@appcenter/guangyapan-tv/app.sock"，而实际装在
# /vol1 —— 反代照样起在 8767，但每个请求都连不上 socket，电视上打开光鸭就是
# 一片空白（或 503），日志里只有一行启动提示，根本联想不到「卷号写死了」。
#
# 找 socket 的顺序：
#   1. /var/apps/<pkg>/target/app.sock —— 稳定软链，指向真实安装卷（首选）
#   2. /vol*/@appcenter/<pkg>/app.sock —— 软链缺失时兜底（多卷环境取第一个存在的）
#   3. FNOS_GUANGYA_SOCK 环境变量 —— 排查时手工指定
APP_PKG = "guangyapan-tv"
SOCK_NAME = "app.sock"
STABLE_SOCK = "/var/apps/%s/target/%s" % (APP_PKG, SOCK_NAME)
VOL_GLOB = "/vol*/@appcenter/%s/%s" % (APP_PKG, SOCK_NAME)

_sock_cache = None


def resolve_socket_path():
    """返回当前可用的 app.sock 绝对路径；找不到返回 ""。

    每次现算（带「缓存还有效就直接用」的短路）：应用可能被重装到别的卷、
    也可能先停后起，socket 会消失再出现。
    """
    global _sock_cache
    if _sock_cache and os.path.exists(_sock_cache):
        return _sock_cache
    _sock_cache = None
    env = (os.environ.get("FNOS_GUANGYA_SOCK") or "").strip()
    for cand in (env, STABLE_SOCK):
        if cand and os.path.exists(cand):
            _sock_cache = cand
            return cand
    for cand in sorted(glob.glob(VOL_GLOB)):
        if os.path.exists(cand):
            _sock_cache = cand
            return cand
    return ""


# 光鸭云盘本体由应用中心托管，可能是 stopped 状态。电视上只有遥控器，没人会
# 去网页点「启动」——真机反馈就是「这个光鸭我也启动不了它」。这里让面板
# （root 权限）代启：面板有同等权限，启动后 socket 几秒内就出来。
PANEL_START_URL = C_PORTS.PANEL_URL + C_API.P_APP_START
_start_guard = {"t": 0.0}


def request_panel_start(pkg=None):
    """请面板把上游应用启动起来；30 秒内只试一次，别把面板当按钮连点。"""
    now = time.time()
    if now - _start_guard["t"] < 30:
        return
    _start_guard["t"] = now
    data = json.dumps({"pkg": pkg or APP_PKG}).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    # 回环免密现在还要 X-FNTV-Local 口令（local_auth.py）。
    try:
        import local_auth
        headers.update(local_auth.headers())
    except Exception:                                  # noqa: BLE001
        pass
    req = urllib.request.Request(PANEL_START_URL, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            resp.read()
        print("[guangya] 上游没在跑，已请面板启动 %s" % (pkg or APP_PKG), flush=True)
    except Exception as exc:
        print("[guangya] 请面板启动失败：%r" % (exc,), flush=True)


def wait_socket(seconds=25):
    """等到 app.sock 出现；返回路径，超时返回空串。"""
    deadline = time.time() + seconds
    while time.time() < deadline:
        path = resolve_socket_path()
        if path:
            return path
        time.sleep(0.5)
    return ""


HOP_HEADERS = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade", "host",
}


class UnixConnection(http.client.HTTPConnection):
    """连到应用的 Unix Socket（connect() 可单独调用，便于重试）。"""

    def __init__(self, sock_path):
        super().__init__("localhost")
        self.sock_path = sock_path

    def connect(self):
        if self.sock is not None:      # 已经连上就别重复连
            return
        sk = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sk.settimeout(120)
        sk.connect(self.sock_path)
        self.sock = sk


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    request_queue_size = 64
    # 入向 socket 超时（FNTV-09 2026-12-10）。这是个转发反代，要给大文件
    # 流式下载留余地，所以比别的后端宽一档（120 秒只在"完全不动"时触发）。
    timeout = 120
    # 请求体上限：这个反代只转发页面/接口请求，不该出现大上传
    MAX_BODY = 64 * 1024 * 1024

    def log_message(self, fmt, *args):
        pass

    def _read_body(self):
        """按 Content-Length 读请求体，返回 (body, 错误信息)。

        以前直接 int(self.headers.get("Content-Length") or 0)：头部不是数字
        时 int() 抛 ValueError，整个 handler 崩掉（连接被掐断、日志里只有
        traceback）；头部给个负数或天文数字又能把内存打满。两种都按 400 拒。
        """
        raw = (self.headers.get("Content-Length") or "").strip()
        if not raw:
            return None, ""
        try:
            length = int(raw)
        except ValueError:
            return None, "Content-Length 不是合法整数"
        if length < 0:
            return None, "Content-Length 不能为负"
        if length > self.MAX_BODY:
            return None, "请求体过大（%d 字节）" % length
        if length == 0:
            return None, ""
        try:
            body = self.rfile.read(length)
        except OSError:
            return None, "读取请求体失败"
        if body is None or len(body) != length:
            # 客户端声明 length 却少发 → 转发上去上游会一直等，必须自己拒
            return None, "请求体不完整"
        return body, ""

    def _open_upstream(self):
        """连上游 socket，重试 6 次（应用重启时 socket 会短暂消失）。"""
        conn = None
        last_err = None
        sock_path = ""
        for _attempt in range(6):
            sock_path = resolve_socket_path()
            if not sock_path:
                last_err = FileNotFoundError(SOCK_NAME)
                time.sleep(0.25)
                continue
            conn = UnixConnection(sock_path)
            try:
                conn.connect()
                return conn, sock_path, None
            except (FileNotFoundError, ConnectionRefusedError) as exc:
                last_err = exc
                conn = None
                time.sleep(0.25)
        return None, sock_path, last_err

    def _proxy(self):
        body, err = self._read_body()
        if err:
            self._fail(400, err)
            return
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP_HEADERS}
        # 应用重启时 socket 会短暂消失：连不上就重试几次，别直接给用户 503。
        # 路径每次都重算（resolve_socket_path 有缓存短路），这样应用被换到别的
        # 存储卷、或先停后起，都不用重启反代。
        conn, sock_path, last_err = self._open_upstream()
        if conn is None:
            # 上游 stopped（应用中心停过/没开机自启）：先请面板启动，再等 socket。
            # 只在确实连不上时才动手，正常路径一点开销都没有。
            request_panel_start()
            if wait_socket(25):
                conn, sock_path, last_err = self._open_upstream()
        if conn is None:
            # 这里一定要给出「卡在哪一步」：以前只回 app socket missing，
            # 用户（和排查的人）都不知道是路径不对还是应用没起。
            self._fail(503, "光鸭云盘没在运行：连不上 app.sock（%s）。"
                            "请先在应用中心启动「光鸭云盘」；已启动仍报这个，"
                            "检查 %s 是否存在。最后错误：%r"
                       % (sock_path or "未找到", STABLE_SOCK, last_err))
            return
        try:
            conn.request(self.command, self.path, body=body, headers=headers)
            resp = conn.getresponse()
            data_len = resp.getheader("Content-Length")
            self.send_response(resp.status)
            for key, value in resp.getheaders():
                if key.lower() in HOP_HEADERS:
                    continue
                self.send_header(key, value)
            if data_len is None:
                # 上游没给长度（chunked / 流式）：自己用 chunked 回，支持大文件和视频
                self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            chunked = data_len is None
            while True:
                buf = resp.read(65536)
                if not buf:
                    break
                if chunked:
                    self.wfile.write(b"%x\r\n" % len(buf))
                    self.wfile.write(buf)
                    self.wfile.write(b"\r\n")
                else:
                    self.wfile.write(buf)
            if chunked:
                self.wfile.write(b"0\r\n\r\n")
        except (BrokenPipeError, ConnectionResetError):
            pass
        except FileNotFoundError:
            self._fail(503, "光鸭云盘的 app.sock 在请求过程中消失了（应用可能刚被停掉）")
        except Exception:
            traceback.print_exc()
            self._fail(502, "proxy error")
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def _fail(self, code, msg):
        try:
            payload = msg.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        self._proxy()

    def do_HEAD(self):
        self._proxy()

    def do_POST(self):
        self._proxy()

    def do_PUT(self):
        self._proxy()

    def do_DELETE(self):
        self._proxy()

    def do_OPTIONS(self):
        self._proxy()


class Server(ThreadingHTTPServer):
    request_queue_size = 64


def main():
    path = resolve_socket_path()
    if not path:
        # 桌面刚起来时应用中心可能还没把光鸭拉起来：先请一次，别等用户点开才发现。
        request_panel_start()
        path = wait_socket(10)
    if not path:
        # 找不到就**说清楚找过哪些地方**：只报「不存在」的话，下一个排查的人
        # 还得自己去猜是哪个卷、哪条软链。
        print("[guangya] 找不到 app.sock，已尝试：%s / %s"
              % (STABLE_SOCK, VOL_GLOB), flush=True)
    else:
        print("[guangya] app.sock -> %s" % path, flush=True)
    httpd = Server((HOST, PORT), Handler)
    print("fnos TV guangya proxy on http://%s:%d -> %s"
          % (HOST, PORT, path or "（未找到，请求时每次重试）"), flush=True)
    httpd.serve_forever()


if __name__ == "__main__":
    main()