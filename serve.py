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
import os
import signal
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_UPSTREAM = "http://127.0.0.1:5555"
DEFAULT_PORT = 8080
# settings.json 路径（容器内为 /app/Volume/settings.json；本地模式可用环境变量覆盖）
SETTINGS_PATH = Path(os.environ.get("TTDW_SETTINGS_PATH", "/app/Volume/settings.json"))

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

    def handle(self):
        # 手机浏览器刷新/切换页面会中途断开连接，属正常现象，静默处理避免刷屏
        try:
            super().handle()
        except (ConnectionResetError, BrokenPipeError, TimeoutError):
            pass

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

    # ---------- 配置持久化 ----------

    @staticmethod
    def cookie_to_dict(value):
        """把 Cookie 字符串解析为字典（与原项目 save_cookie 的存储格式一致）"""
        if isinstance(value, dict):
            return value
        result = {}
        for pair in str(value).split(";"):
            pair = pair.strip()
            if not pair or "=" not in pair:
                continue
            key, _, v = pair.partition("=")
            if key.strip():
                result[key.strip()] = v.strip()
        return result

    @staticmethod
    def _norm_cred(value):
        """规范化凭证用于变更对比：字典按 key 排序后取键值对"""
        if isinstance(value, dict):
            return sorted(value.items())
        return str(value or "").strip()

    _restart_pending = False

    @classmethod
    def _restart_upstream(cls):
        """kill 原项目主进程，entrypoint 守护循环会在 2 秒后自动拉起。

        背景：API 模式保存 Cookie 后签名参数（msToken/ttwid）仍是旧值，
        最长要等 15 分钟才自动刷新；重启进程可立即用新 Cookie 重新生成。
        """
        try:
            pid = int(Path("/tmp/main.pid").read_text().strip())
            os.kill(pid, signal.SIGTERM)
        except (OSError, ValueError):
            pass

    @classmethod
    def _schedule_restart(cls):
        if cls._restart_pending:
            return
        cls._restart_pending = True

        def do_restart():
            try:
                cls._restart_upstream()
            finally:
                threading.Timer(5, setattr, args=(cls, "_restart_pending", False)).start()

        threading.Timer(1.5, do_restart).start()

    def persist_settings(self):
        """把配置写入 settings.json 持久化。

        背景：原项目 API 模式的 POST /settings 只更新内存，不写 settings.json
        （终端模式才会持久化），重启后 Cookie 等配置全部丢失。
        本端点作为补充：前端保存成功后调用，把全量配置落盘。
        """
        length = int(self.headers.get("Content-Length", 0) or 0)
        try:
            data = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            self.reply(400, {"message": "请求体不是合法 JSON"})
            return
        if not isinstance(data, dict):
            self.reply(400, {"message": "请求体必须是配置对象"})
            return
        # cookie 类字段统一存为字典格式（与原项目终端模式的存储格式一致）
        for key in ("cookie", "cookie_tiktok"):
            if key in data:
                data[key] = self.cookie_to_dict(data[key]) if data[key] else ""
        # 记录落盘前的登录凭证，用于判断是否需要重启刷新签名参数
        old_creds = {}
        try:
            if SETTINGS_PATH.exists():
                current = json.loads(SETTINGS_PATH.read_text(encoding="utf-8-sig"))
                if isinstance(current, dict):
                    old_creds = {k: self._norm_cred(current.get(k)) for k in ("cookie", "cookie_tiktok")}
        except (OSError, json.JSONDecodeError):
            current = None
        else:
            if not isinstance(current, dict):
                current = None
        try:
            if SETTINGS_PATH.exists():
                current = json.loads(SETTINGS_PATH.read_text(encoding="utf-8-sig"))
                if isinstance(current, dict):
                    # 仅补充 settings.json 中前端未返回的键，提交值始终优先
                    data = {**current, **data}
                    # GET /settings 不返回 browser_info（为 null），
                    # 空值时保留磁盘上的浏览器指纹配置，避免被 {} 覆盖
                    for key in ("browser_info", "browser_info_tiktok"):
                        if not data.get(key):
                            data[key] = current.get(key, {})
            SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
            SETTINGS_PATH.write_text(
                json.dumps(data, ensure_ascii=False, indent=4), encoding="utf-8"
            )
        except OSError as e:
            self.reply(500, {"message": f"写入 settings.json 失败: {e}"})
            return
        # 登录凭证发生变更 -> 重启原项目进程，立即用新 Cookie 生成签名参数
        if old_creds:
            restarting = any(
                self._norm_cred(data.get(k)) != old for k, old in old_creds.items()
            )
        else:
            # 首次落盘（磁盘上没有旧凭证）：提交了非空凭证即视为变更
            restarting = bool(data.get("cookie") or data.get("cookie_tiktok"))
        if restarting:
            self._schedule_restart()
        self.reply(200, {
            "message": "配置已持久化到 settings.json"
            + ("，检测到登录凭证变更，服务正在自动重启（约 5 秒后生效）" if restarting else ""),
            "restarting": restarting,
        })

    # ---------- 媒体代理下载 ----------

    CDN_HOST_PATTERNS = (
        "douyin", "douyinvod", "iesdouyin", "zjcdn", "bytecdn", "bytedance",
        "tiktok", "byteoversea", "ibyteimg", "akamaized",
    )

    def download_media(self):
        """下载作品。

        save=1：服务端后台下载到下载目录（/app/Downloads），返回 JSON 结果，
                不经过浏览器——适合把作者全部作品批量存到服务器磁盘。
        默认  ：代理转流给浏览器（保留兼容）。

        浏览器直连 CDN 会被 Referer/CORS 限制拦截，因此由 serve.py
        附加 Referer/UA 头请求 CDN。仅允许项目 CDN 域名的直链（防 SSRF）。
        """
        from urllib.parse import parse_qs, unquote, urlparse
        qs = parse_qs(urlparse(self.path).query)
        url = unquote(qs.get("u", [""])[0])
        name = unquote(qs.get("name", [""])[0]).strip() or "download.mp4"
        save = qs.get("save", [""])[0] in ("1", "true")
        if not url.startswith(("http://", "https://")):
            self.reply(400, {"message": "缺少或非法的下载地址参数 u"})
            return
        host = urlparse(url).hostname or ""
        if not any(p in host for p in self.CDN_HOST_PATTERNS):
            self.reply(403, {"message": f"仅允许项目 CDN 域名下载，当前域名: {host}"})
            return
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            "Referer": "https://www.douyin.com/" if "douyin" in host or "zjcdn" in host else "https://www.tiktok.com/",
        })
        try:
            resp = urllib.request.urlopen(req, timeout=600)
        except urllib.error.HTTPError as e:
            if save:
                self.reply(e.code, {"message": f"CDN 返回错误: {e.code}"})
            else:
                self.reply(e.code, {"message": f"CDN 返回错误: {e.code}"})
            return
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            self.reply(502, {"message": f"连接 CDN 失败: {e}"})
            return

        if save:
            try:
                path = self.save_to_download_dir(resp, name)
            except OSError as e:
                self.reply(500, {"message": f"写入下载目录失败: {e}"})
                return
            finally:
                resp.close()
            self.reply(200, {"message": f"已保存到下载目录: {path.name}", "path": str(path)})
            return

        # 文件名：Content-Disposition 同时提供 ASCII 回退与 UTF-8 编码名
        ascii_name = name.encode("ascii", "ignore").decode() or "download.mp4"
        utf8_name = name.replace('"', "")
        self.send_response(resp.status)
        for key in ("Content-Type", "Content-Length"):
            if value := resp.headers.get(key):
                self.send_header(key, value)
        self.send_header(
            "Content-Disposition",
            f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{urllib.parse.quote(utf8_name)}',
        )
        self.end_headers()
        try:
            while chunk := resp.read(65536):
                self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass  # 客户端取消
        finally:
            resp.close()

    @staticmethod
    def save_to_download_dir(resp, name: str) -> Path:
        """把 CDN 响应流写入下载目录，重名自动追加序号，返回实际保存路径"""
        # 文件名清洗：去掉路径分隔符与非法字符，防止目录穿越
        safe = "".join(c for c in name if c not in '/\\:*?"<>|').strip().lstrip(".") or "download.mp4"
        target_dir = Path(os.environ.get("TTDW_DOWNLOAD_DIR", "/app/Downloads"))
        target_dir.mkdir(parents=True, exist_ok=True)
        stem, ext = Path(safe).stem or "download", Path(safe).suffix or ".mp4"
        path = target_dir / f"{stem}{ext}"
        n = 1
        while path.exists():
            path = target_dir / f"{stem}({n}){ext}"
            n += 1
        tmp = path.with_suffix(path.suffix + ".part")
        with open(tmp, "wb") as f:
            while chunk := resp.read(1 << 20):
                f.write(chunk)
        if tmp.stat().st_size == 0:
            tmp.unlink()
            raise OSError("CDN 返回了空文件")
        tmp.replace(path)
        return path

    # ---------- 分发 ----------

    def dispatch(self):
        if self.path.startswith("/api/web/"):
            # serve.py 自有端点也接受 /api/web/ 前缀（前端 api() 统一加 /api 前缀），
            # 剥掉前缀后交给本地路由，避免被代理到上游导致 404
            self.path = self.path[len("/api"):]
        if self.path.startswith("/web/persist-settings") and self.command == "POST":
            self.persist_settings()
        elif self.path.startswith("/web/download") and self.command == "GET":
            self.download_media()
        elif self.path.startswith("/api/"):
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
