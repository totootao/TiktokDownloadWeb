#!/bin/sh
# TiktokDownloadWeb 容器入口
# 1. 预置/迁移配置：下载目录(/app/Downloads)与配置目录(/app/Volume)分离
# 2. 后台守护循环启动原项目：管道注入 (语言选择 -> 免责声明确认 -> 菜单选项 7 Web API 模式)
#    无效输入会被主菜单循环忽略，因此首启/重启两种状态均可靠
#    循环的意义：serve.py 检测到登录凭证变更时 kill 主进程，自动拉起以刷新签名参数
# 3. 前台启动 Web 控制台：反向代理 /api -> 127.0.0.1:5555，页面监听 8080

DOWNLOAD_DIR="${TTDW_DOWNLOAD_DIR:-/app/Downloads}"

mkdir -p /app/Volume "$DOWNLOAD_DIR"

# settings.json 处理：
#   不存在  -> 预置最小配置（Settings.read() 会自动补全其余默认项）
#   存在且 root 为空 -> 迁移为独立下载目录（配置库始终留在 /app/Volume）
python - "$DOWNLOAD_DIR" <<'EOF'
import json, sys, pathlib
path = pathlib.Path("/app/Volume/settings.json")
root = sys.argv[1]
if path.exists():
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not data.get("root"):
        data["root"] = root
        path.write_text(json.dumps(data, ensure_ascii=False, indent=4), encoding="utf-8")
        print(f"[TiktokDownloadWeb] 已将下载目录(root)设置为 {root}")
else:
    path.write_text(json.dumps({"root": root}), encoding="utf-8")
    print(f"[TiktokDownloadWeb] 已创建预置配置: 下载目录={root}")
EOF

# 原项目守护循环：serve.py 通过 /tmp/main.pid 重启凭证变更后的进程
while true; do
    # 注入序列按数据库中的免责声明状态自适应：
    #   已接受(Disclaimer=1) -> 仅注入 7 进入 Web API 模式，避免误触菜单 1 的 Cookie 提问
    #   未接受(首次启动)     -> 注入 1(简体中文) -> YES(免责声明) -> 7(Web API 模式)
    if python - <<'EOF' 2>/dev/null
import sqlite3, pathlib
db = pathlib.Path("/app/Volume/DouK-Downloader.db")
if not db.exists():
    raise SystemExit(1)
con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
row = con.execute("SELECT VALUE FROM config_data WHERE NAME='Disclaimer'").fetchone()
con.close()
raise SystemExit(0 if row and row[0] else 1)
EOF
    then
        echo "[TiktokDownloadWeb] 启动原项目（免责声明已接受，直接进入 Web API 模式）"
        printf '7\n' | python main.py &
    else
        echo "[TiktokDownloadWeb] 首次启动：自动选择语言并接受免责声明"
        printf '1\nYES\n7\n' | python main.py &
    fi
    MAIN_PID=$!
    echo "$MAIN_PID" > /tmp/main.pid
    wait "$MAIN_PID"
    echo "[TiktokDownloadWeb] 原项目进程退出，2 秒后自动重启（登录凭证变更热生效）"
    sleep 2
done &

# 等待原项目 API 服务就绪（最长 60 秒），期间 Web 控制台对 /api 的请求会得到 502 提示
i=0
while [ "$i" -lt 60 ]; do
    python -c "import socket;socket.create_connection(('127.0.0.1',5555),1).close()" 2>/dev/null && break
    i=$((i + 1))
    sleep 1
done

echo "[TiktokDownloadWeb] Web 控制台启动: http://127.0.0.1:8080"
echo "[TiktokDownloadWeb] 配置目录: /app/Volume | 下载目录: $DOWNLOAD_DIR"
export TTDW_DOWNLOAD_DIR="$DOWNLOAD_DIR"
exec python /app/web/serve.py http://127.0.0.1:5555 8080
