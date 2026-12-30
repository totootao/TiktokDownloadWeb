#!/usr/bin/env python3
"""TiktokDownloadWeb 启动器（完全独立，零依赖）

静态托管本目录下的 index.html，并把 /api/* 请求反向代理到
JoeanAmier/TikTokDownloader 的 Web API 服务（Docker API 模式，默认 127.0.0.1:5555）。

原项目更新后本文件无需任何改动；仅在原项目 API 结构变化时才可能需要调整。

用法:
    python serve.py                        # 上游 http://127.0.0.1:5555，监听 8080
    python serve.py http://127.0.0.1:5555  # 指定上游
    python serve.py http://127.0.0.1:5555 9000  # 指定上游与监听端口
"""

import json
import sys
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_UPSTREAM = "http://127.0.0.1:5555"
DEFAULT_PORT = 8080

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".json": "application/json; charset=utf-8",
}


class Handler(BaseHTTPRequestHandler):
    upstream = DEFAULT_UPSTREAM
    protocol_version = "HTTP/1.1"

    # ---------- 静态文件 ----------

    def serve_static(self):
        path = self.path.split("?", 1)[0].split("#", 1)[0]
        if path in ("/", "/index.html"):
            file = BASE_DIR / "index.html"
        else:
            file = (BASE_DIR / path.lstrip("/")).resolve()
            if not str(file).startswith(str(BASE_DIR)) or not file.is_file():
                self.reply(404, {"message": "Not Found"})
                return
        suffix = file.suffix.lower()
        try:
            body = file.read_bytes()
        except OSError:
            self.reply(500, {"message": "Read Error"})
            return
        self.send_response(200)
        self.send_header("Content-Type", CONTENT_TYPES.get(suffix, "application/octet-stream"))
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # ---------- 反向代理 ----------

    def proxy(self):
        length = int(self.headers.get("Content-Length", 0) or 0)
        body = self.rfile.read(length) if length else None

        # /api/xxx -> 上游 /xxx
        upstream_path = self.path[len("/api"):] or "/"
        url = self.upstream.rstrip("/") + upstream_path

        req = urllib.request.Request(url, data=body, method=self.command)
        for key in ("token", "Content-Type", "Accept"):
            if value := self.headers.get(key):
                req.add_header(key, value)

        try:
            with urllib.request.urlopen(req, timeout=600) as resp:
                status, payload, ctype = resp.status, resp.read(), resp.headers.get("Content-Type", "application/json")
        except urllib.error.HTTPError as e:
            status, payload = e.code, e.read()
            ctype = e.headers.get("Content-Type", "application/json") if e.headers else "application/json"
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            self.reply(502, {"message": f"无法连接上游 API 服务: {e}"})
            return

        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    # ---------- 分发 ----------

    def dispatch(self):
        if self.path.startswith("/api/"):
            self.proxy()
        elif self.command == "GET":
            self.serve_static()
        else:
            self.reply(404, {"message": "Not Found"})

    do_GET = do_POST = do_PUT = do_DELETE = dispatch

    def reply(self, code: int, obj: dict):
        payload = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, fmt, *args):  # 精简日志
        print(f"[TiktokDownloadWeb] {self.address_string()} {fmt % args}")


def main():
    upstream, port = DEFAULT_UPSTREAM, DEFAULT_PORT
    args = sys.argv[1:]
    if len(args) >= 1:
        upstream = args[0].rstrip("/")
    if len(args) >= 2:
        port = int(args[1])

    Handler.upstream = upstream
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print(f"[TiktokDownloadWeb] 页面地址:   http://127.0.0.1:{port}")
    print(f"[TiktokDownloadWeb] 上游 API:   {upstream}")
    print("[TiktokDownloadWeb] Ctrl+C 退出")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[TiktokDownloadWeb] 已退出")


if __name__ == "__main__":
    main()
