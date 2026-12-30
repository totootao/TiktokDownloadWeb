# 基于原版 DouK-Downloader 官方镜像构建，内置 TiktokDownloadWeb 控制台
# 原镜像更新时（joeanamier/tiktok-downloader:latest），重新构建本镜像即可同步更新
FROM joeanamier/tiktok-downloader:latest

LABEL name="TiktokDownloadWeb" \
      description="JoeanAmier/TikTokDownloader Docker API 模式 + 独立 Web 控制台" \
      repository="https://github.com/totootao/TiktokDownloadWeb"

# 复制 Web 控制台（纯标准库，无需额外安装依赖）
COPY index.html /app/web/index.html
COPY serve.py /app/web/serve.py
COPY entrypoint.sh /app/entrypoint.sh

RUN chmod +x /app/entrypoint.sh

# 5555: 原项目 Web API  8080: Web 控制台
EXPOSE 5555 8080

# 配置目录（settings.json + 配置数据库）与下载目录分离，可分别挂载
VOLUME /app/Volume
VOLUME /app/Downloads

ENTRYPOINT ["/app/entrypoint.sh"]
