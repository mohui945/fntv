#!/usr/bin/env python3
"""tvinstall-test 最小服务：进程活着、端口能通就说明装完能正常起。"""
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 19999

PAGE = ("<!doctype html><meta charset='utf-8'><title>安装联调测试</title>"
        "<body style='font:16px/1.8 sans-serif;padding:40px'>"
        "<h1>安装联调测试</h1><p>这个最小应用已经装好并成功启动。</p></body>")


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path == "/health":
            body = b'{"ok": true, "app": "tvinstall-test", "version": "1.0.0"}'
            ctype = "application/json"
        else:
            body = PAGE.encode("utf-8")
            ctype = "text/html; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


HTTPServer(("0.0.0.0", PORT), H).serve_forever()
