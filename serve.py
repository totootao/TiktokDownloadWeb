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
import random
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_UPSTREAM = "http://127.0.0.1:5555"
DEFAULT_PORT = 8080
# settings.json 路径（容器内为 /app/Volume/settings.json；本地模式可用环境变量覆盖）
SETTINGS_PATH = Path(os.environ.get("TTDW_SETTINGS_PATH", "/app/Volume/settings.json"))
# 下载任务持久化路径
TASKS_PATH = Path(os.environ.get("TTDW_TASKS_PATH", "/app/Volume/tasks.json"))
# 上游 API 地址（main() 中按启动参数覆盖）
UPSTREAM_URL = DEFAULT_UPSTREAM
# 下载目录
DOWNLOAD_DIR = Path(os.environ.get("TTDW_DOWNLOAD_DIR", "/app/Downloads"))

CDN_HOST_PATTERNS = (
    "douyin", "douyinvod", "iesdouyin", "zjcdn", "bytecdn", "bytedance",
    "tiktok", "byteoversea", "ibyteimg", "akamaized",
)
# sec_user_id 特征：MS4wLjAB 开头的 Base62 串
SEC_UID_RE = re.compile(r"MS4wLjAB[A-Za-z0-9_-]{20,}")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".json": "application/json; charset=utf-8",
}


# ============================ 下载任务管理 ============================
# 每个 up 主 / 合集一个任务：持久化在 tasks.json，由内置调度线程每天自动
# 增量拉取最新作品并直接下载到下载目录（不经浏览器，可同时提取音频 MP3）。
#
# 流控规避设计：
#   1. 增量拉取：账号任务回填后每天只请求 1 页最新作品；合集任务单次上游
#      调用内部翻页，按已下载集合去重只下载新增
#   2. 随机化：每天执行时刻叠加 0~60 分钟随机抖动；多任务顺序执行且任务
#      间随机间隔 20~60 秒，避免整点集中请求
#   3. 失败退避：连续失败按 30 分钟 -> 1 小时 -> 2 小时指数退避（封顶 24
#      小时），连续失败 5 次自动暂停任务，防止无意义重试加重风控
#   4. 真实请求特征：数据请求全部走原项目自带签名（msToken/ttwid 由其
#      15 分钟线程维护）；CDN 下载附加浏览器 UA 与 Referer

_tasks_lock = threading.RLock()
_running = {}  # task_id -> True（正在运行，调度线程与手动运行共用防并发）

MIX_ID_RE = re.compile(r"""mix_id[=:"'\s]+(\d{10,25})""")
COLLECTION_RE = re.compile(r"/collection/(\d{10,25})")
VIDEO_ID_RE = re.compile(r"/video/(\d{15,25})")
PURE_ID_RE = re.compile(r"^\d{15,25}$")


def load_tasks():
    with _tasks_lock:
        try:
            data = json.loads(TASKS_PATH.read_text(encoding="utf-8-sig"))
            return data if isinstance(data, list) else []
        except (OSError, json.JSONDecodeError):
            return []


def save_tasks(tasks):
    with _tasks_lock:
        TASKS_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = TASKS_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(tasks, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(TASKS_PATH)


def task_list_view():
    tasks = load_tasks()
    for t in tasks:
        t["known_count"] = len(t.get("known_ids") or [])
        t["running"] = bool(_running.get(t["id"]))
        t["next_run"] = (datetime.fromtimestamp(t["next_run_ts"]).strftime("%m-%d %H:%M")
                         if t.get("next_run_ts") else "")
        t.pop("known_ids", None)  # 已下载 ID 集合不回传前端（体积大）
    tasks.sort(key=lambda t: t.get("created_at", ""), reverse=True)
    return tasks


def _follow_url(url: str):
    """跟随重定向获取最终地址与落地页 HTML 头部（分享短链解析用）"""
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=15) as resp:
        final_url = resp.geturl()
        html = resp.read(200_000).decode("utf-8", "ignore")
    return final_url, html


def resolve_sec_uid(text: str):
    """从输入解析 up 主 sec_user_id：纯 ID / 主页链接 / 分享短链均可"""
    text = (text or "").strip()
    if not text:
        return None, "请输入 sec_uid、主页链接或分享链接"
    if m := SEC_UID_RE.search(text):
        return m.group(0), None
    m = re.search(r"""https?://[^\s"'<>]+""", text)
    if not m:
        return None, "无法识别：既不是 sec_uid（MS4wLjAB 开头）也不是链接"
    try:
        final_url, html = _follow_url(m.group(0))
    except (urllib.error.URLError, OSError, ValueError) as e:
        return None, f"分享链接解析失败: {e}"
    for candidate in (final_url, html):
        if m := SEC_UID_RE.search(candidate):
            return m.group(0), None
    return None, "链接中未找到 sec_user_id，请确认是 up 主主页/分享链接"


def _mix_id_from_detail(detail_id: str):
    """通过合集内作品 ID 反查所属合集 mix_id"""
    try:
        data = upstream_post("/douyin/detail", {"detail_id": detail_id}, timeout=60).get("data")
        if isinstance(data, dict) and data.get("mix_id"):
            return str(data["mix_id"])
    except Exception:
        pass
    return None


def resolve_mix_id(text: str):
    """从输入解析合集 mix_id：合集链接 / mix_id / 合集内作品链接均可"""
    text = (text or "").strip()
    if not text:
        return None, "请输入合集链接、mix_id 或合集内作品链接"
    if m := MIX_ID_RE.search(text):
        return m.group(1), None
    if m := COLLECTION_RE.search(text):
        return m.group(1), None
    if PURE_ID_RE.fullmatch(text):
        # 纯数字：优先按「合集内作品 ID」反查合集；反查不到就当作 mix_id 直接试
        if mid := _mix_id_from_detail(text):
            return mid, None
        return text, None
    m = re.search(r"""https?://[^\s"'<>]+""", text)
    if not m:
        return None, "无法识别的合集输入"
    try:
        final_url, html = _follow_url(m.group(0))
    except (urllib.error.URLError, OSError, ValueError) as e:
        return None, f"分享链接解析失败: {e}"
    for candidate in (final_url, html):
        if m := MIX_ID_RE.search(candidate) or COLLECTION_RE.search(candidate):
            return m.group(1), None
    if m := VIDEO_ID_RE.search(final_url or ""):
        if mid := _mix_id_from_detail(m.group(1)):
            return mid, None
    return None, "链接中未找到合集信息，请使用合集页链接或合集内作品链接"


def upstream_post(path: str, body: dict, timeout: int = 180):
    req = urllib.request.Request(
        UPSTREAM_URL.rstrip("/") + path,
        data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def fetch_nickname(sec_uid: str):
    """向上游请求 1 页作品，顺便取 up 主昵称（失败不阻塞添加任务）"""
    try:
        data = upstream_post("/douyin/account",
                             {"sec_user_id": sec_uid, "tab": "post", "pages": 1, "count": 1},
                             timeout=60).get("data")
        if isinstance(data, list) and data:
            return str(data[0].get("nickname") or "") or None
    except Exception:
        pass
    return None


def add_task(text: str, ttype: str, interval_days: int, pages: int, audio: bool):
    """添加任务并立即触发全量回填下载（后台线程）"""
    ttype = "mix" if ttype == "mix" else "account"
    if ttype == "account":
        target, err = resolve_sec_uid(text)
    else:
        target, err = resolve_mix_id(text)
    if err:
        return err, None
    tasks = load_tasks()
    if any(t.get("type") == ttype and t.get("target_id") == target for t in tasks):
        return "该任务已在任务列表中", None
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    # 首次例行更新时间：明天起 + 随机抖动（添加时会立即全量回填）
    first_run = time.time() + 86400 * max(1, interval_days) + random.uniform(0, 3600)
    task = {
        "id": f"t{int(time.time() * 1000)}{random.randint(100, 999)}",
        "type": ttype, "input": text, "target_id": target,
        "title": target[:24] + "…" if ttype == "account" else f"合集 {target}",
        "enabled": True, "interval_days": max(1, interval_days),
        "pages": max(1, pages), "audio": bool(audio),
        "known_ids": [], "total_downloaded": 0, "fail_count": 0,
        "created_at": now, "last_run": "", "last_status": "",
        "last_message": "已添加，正在后台全量回填下载…", "next_run_ts": first_run,
    }
    tasks.append(task)
    save_tasks(tasks)
    threading.Thread(target=run_task, args=(dict(task),), daemon=True).start()
    return None, {k: v for k, v in task.items() if k != "known_ids"}


def update_task(tid: str, body: dict):
    tasks = load_tasks()
    for t in tasks:
        if t["id"] == tid:
            if "enabled" in body:
                t["enabled"] = bool(body["enabled"])
                if t["enabled"]:
                    t["fail_count"] = 0
                    t["next_run_ts"] = time.time() + random.uniform(60, 600)
            if "interval_days" in body:
                t["interval_days"] = max(1, int(body["interval_days"] or 1))
            if "pages" in body:
                t["pages"] = max(1, int(body["pages"] or 1))
            if "audio" in body:
                t["audio"] = bool(body["audio"])
            save_tasks(tasks)
            return True, "任务已更新"
    return False, "任务不存在"


def delete_task(tid: str):
    tasks = load_tasks()
    rest = [t for t in tasks if t["id"] != tid]
    if len(rest) == len(tasks):
        return False, "任务不存在"
    save_tasks(rest)
    return True, "任务已删除"


def _download_direct(url: str, name: str) -> Path:
    """服务端直接下载 CDN 直链到下载目录（调度线程用，不经浏览器）"""
    host = urllib.parse.urlparse(url).hostname or ""
    if not any(p in host for p in CDN_HOST_PATTERNS):
        raise ValueError(f"非 CDN 域名: {host}")
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Referer": "https://www.douyin.com/" if "douyin" in host or "zjcdn" in host
        else "https://www.tiktok.com/",
    })
    with urllib.request.urlopen(req, timeout=600) as resp:
        return Handler.save_to_download_dir(resp, name)


def _extract_audio(video_path: Path):
    """从已下载的视频提取音频 MP3（需要容器内安装 ffmpeg）"""
    if not shutil.which("ffmpeg"):
        return False
    mp3 = video_path.with_suffix(".mp3")
    if mp3.exists():
        return True
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(video_path),
         "-vn", "-acodec", "libmp3lame", "-q:a", "3", str(mp3)],
        timeout=600, check=False,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    return mp3.exists()


def run_task(task: dict):
    """执行任务：拉取作品 -> 增量下载到下载目录（可提取音频）-> 更新状态

    账号任务：首次全量回填（不限页数），此后只拉最新 1 页增量。
    合集任务：上游接口内部翻页拉取全量，按已下载集合去重增量下载。
    """
    tid = task["id"]
    _running[tid] = True
    try:
        saved = next((t for t in load_tasks() if t["id"] == tid), task)
        ttype, target = saved["type"], saved["target_id"]
        known = set(saved.get("known_ids") or [])
        body = ({"mix_id": target} if ttype == "mix"
                else {"sec_user_id": target, "tab": "post"})
        if ttype == "account" and known:
            body["pages"] = int(saved.get("pages") or 1)  # 已回填过：只拉最新一页
        endpoint = "/douyin/mix" if ttype == "mix" else "/douyin/account"
        data = upstream_post(endpoint, body) or {}
        works = data.get("data") if isinstance(data.get("data"), list) else []
        if not works:
            raise RuntimeError(data.get("message") or "未获取到作品数据（Cookie 无效或风控）")

        new_works = [w for w in works if str(w.get("id")) not in known]
        ok_n = audio_n = no_link_n = 0
        for w in new_works:
            dl = w.get("downloads")
            url = (dl[0] if isinstance(dl, list) and dl else
                   dl if isinstance(dl, str) and dl else "")
            if not url:
                # 无下载直链：通常是 Cookie 风控，不记入已下载（下次重试）
                no_link_n += 1
                continue
            desc = str(w.get("desc") or w.get("id") or "video")
            path = _download_direct(url, desc[:40] + ".mp4")
            ok_n += 1
            known.add(str(w.get("id")))
            if saved.get("audio") and _extract_audio(path):
                audio_n += 1
            # 全量回填耗时较长：每 10 个作品刷新一次进度提示
            if ok_n % 10 == 0:
                _update_progress(tid, ok_n, len(new_works), audio_n)

        tasks = load_tasks()
        for t in tasks:
            if t["id"] != tid:
                continue
            # 已下载作品 ID 集合只保留最近 500 个，防止无限膨胀
            t["known_ids"] = list(known)[-500:]
            t["total_downloaded"] = t.get("total_downloaded", 0) + ok_n
            t["fail_count"] = 0
            t["last_run"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            if w0_title := (works[0].get("nickname") if ttype == "account"
                            else works[0].get("mix_title")):
                t["title"] = str(w0_title)
            if ok_n:
                t["last_status"] = "ok"
                t["last_message"] = (f"下载 {ok_n} 个作品"
                                     + (f"，提取音频 {audio_n} 个" if saved.get("audio") else "")
                                     + (f"，跳过 {no_link_n} 个无直链" if no_link_n else ""))
            elif new_works and no_link_n == len(new_works):
                t["last_status"] = "warn"
                t["last_message"] = f"{no_link_n} 个新作品没有下载直链，疑似 Cookie 失效/风控，下次重试"
            else:
                t["last_status"] = "ok"
                t["last_message"] = f"无新增作品（本次检查 {len(works)} 条）"
            # 流控规避：每天一次 + 0~60 分钟随机抖动
            t["next_run_ts"] = time.time() + t.get("interval_days", 1) * 86400 + random.uniform(0, 3600)
        save_tasks(tasks)
        print(f"[TiktokDownloadWeb] 任务 {tid} 完成: {ok_n} 新增 / {audio_n} 音频")
    except Exception as e:
        tasks = load_tasks()
        for t in tasks:
            if t["id"] != tid:
                continue
            t["fail_count"] = t.get("fail_count", 0) + 1
            t["last_run"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            t["last_status"] = "fail"
            t["last_message"] = f"失败({t['fail_count']}): {e}"
            # 指数退避：30 分钟 -> 1 小时 -> 2 小时，封顶 24 小时
            backoff = min(1800 * 2 ** (t["fail_count"] - 1), 86400)
            t["next_run_ts"] = time.time() + backoff
            if t["fail_count"] >= 5:
                t["enabled"] = False
                t["last_message"] += "；连续失败 5 次，已自动暂停"
        save_tasks(tasks)
        print(f"[TiktokDownloadWeb] 任务 {tid} 失败: {e}")
    finally:
        _running.pop(tid, None)


def _update_progress(tid: str, done: int, total: int, audio_n: int):
    """全量回填过程中刷新任务进度提示"""
    tasks = load_tasks()
    for t in tasks:
        if t["id"] == tid:
            t["last_message"] = f"回填中 {done}/{total}（音频 {audio_n}）"
            t["last_status"] = "run"
            t["total_downloaded"] = t.get("total_downloaded", 0) + 10
    save_tasks(tasks)


def start_manual_run(tid: str) -> int:
    """手动触发立即执行：tid 为任务 ID 或 "all"（全部启用的任务）"""
    tasks = [t for t in load_tasks()
             if t.get("enabled") and not _running.get(t["id"])
             and (tid == "all" or t["id"] == tid)]
    for t in tasks:
        threading.Thread(target=run_task, args=(dict(t),), daemon=True).start()
        if len(tasks) > 1:
            time.sleep(random.uniform(20, 60))  # 多任务错开执行，降低流控风险
    return len(tasks)


def scheduler_loop():
    """每日调度线程：每分钟检查一次到期任务，顺序执行且任务间随机间隔"""
    print("[TiktokDownloadWeb] 任务调度线程已启动（每天自动增量更新）")
    while True:
        try:
            now = time.time()
            due = [t for t in load_tasks()
                   if t.get("enabled") and t.get("next_run_ts", 0) <= now
                   and not _running.get(t["id"])]
            for t in due:
                if _running.get(t["id"]):
                    continue
                run_task(dict(t))
                time.sleep(random.uniform(20, 60))  # 任务间随机间隔 20~60 秒
        except Exception as e:
            print(f"[TiktokDownloadWeb] 调度异常: {e}")
        time.sleep(60)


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

    CDN_HOST_PATTERNS = CDN_HOST_PATTERNS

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
            "User-Agent": UA,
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

    # ---------- 任务管理 ----------

    def tasks_api(self):
        """任务管理 REST 端点：/web/tasks[...]"""
        from urllib.parse import parse_qs, urlparse
        route = urlparse(self.path).path
        qs = parse_qs(urlparse(self.path).query)
        length = int(self.headers.get("Content-Length", 0) or 0)
        try:
            body = json.loads(self.rfile.read(length) or b"{}") if length else {}
        except json.JSONDecodeError:
            self.reply(400, {"message": "请求体不是合法 JSON"})
            return

        if route == "/web/tasks" and self.command == "GET":
            self.reply(200, {"tasks": task_list_view()})
        elif route == "/web/tasks" and self.command == "POST":
            err, task = add_task(str(body.get("input", "")).strip(),
                                 str(body.get("type") or "account"),
                                 int(body.get("interval_days") or 1),
                                 int(body.get("pages") or 1),
                                 bool(body.get("audio", True)))
            self.reply(400 if err else 200,
                       {"message": err or f"任务已添加: {task['title']}，正在后台全量回填下载", "task": task})
        elif route == "/web/tasks" and self.command == "PUT":
            ok, msg = update_task(str(body.get("id", "")), body)
            self.reply(200 if ok else 404, {"message": msg})
        elif route == "/web/tasks" and self.command == "DELETE":
            ok, msg = delete_task(str(body.get("id", "")))
            self.reply(200 if ok else 404, {"message": msg})
        elif route == "/web/tasks/run" and self.command == "POST":
            tid = str(body.get("id", "") or "all")
            n = start_manual_run(tid)
            self.reply(200 if n else 400,
                       {"message": f"已触发 {n} 个任务立即执行（后台运行，可刷新查看进度）" if n
                        else "没有可执行的任务（任务不存在或正在运行）"})
        else:
            self.reply(404, {"message": "Not Found"})

    # ---------- 分发 ----------

    def dispatch(self):
        if self.path.startswith("/api/web/"):
            # serve.py 自有端点也接受 /api/web/ 前缀（前端 api() 统一加 /api 前缀），
            # 剥掉前缀后交给本地路由，避免被代理到上游导致 404
            self.path = self.path[len("/api"):]
        if self.path.startswith("/web/tasks"):
            self.tasks_api()
        elif self.path.startswith("/web/persist-settings") and self.command == "POST":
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
    globals()["UPSTREAM_URL"] = upstream  # 任务调度模块使用的上游地址
    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    threading.Thread(target=scheduler_loop, daemon=True).start()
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
