#!/bin/sh
# TiktokDownloadWeb 容器入口
# 1. 后台启动原项目：管道注入 (语言选择 -> 免责声明确认 -> 菜单选项 7 Web API 模式)
#    无效输入会被主菜单循环忽略，因此首启/重启两种状态均可靠
# 2. 前台启动 Web 控制台：反向代理 /api -> 127.0.0.1:5555，页面监听 8080

printf '1\nYES\n7\n' | python main.py &

# 等待原项目 API 服务就绪（最长 60 秒），期间 Web 控制台对 /api 的请求会得到 502 提示
i=0
while [ "$i" -lt 60 ]; do
    python -c "import socket;socket.create_connection(('127.0.0.1',5555),1).close()" 2>/dev/null && break
    i=$((i + 1))
    sleep 1
done

echo "[TiktokDownloadWeb] Web 控制台启动: http://127.0.0.1:8080"
exec python /app/web/serve.py http://127.0.0.1:5555 8080
