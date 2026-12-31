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

# ffmpeg：任务系统提取作品音频 MP3 用
# 换用清华镜像源（构建环境访问 deb.debian.org 不稳定时仍可构建）
RUN chmod +x /app/entrypoint.sh \
    && (sed -i 's|deb.debian.org|mirrors.tuna.tsinghua.edu.cn|g' /etc/apt/sources.list.d/debian.sources 2>/dev/null \
        || sed -i 's|deb.debian.org|mirrors.tuna.tsinghua.edu.cn|g' /etc/apt/sources.list || true) \
    && apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

# 5555: 原项目 Web API  8080: Web 控制台
EXPOSE 5555 8080

# 配置目录（settings.json + 配置数据库）与下载目录分离，可分别挂载
VOLUME /app/Volume
VOLUME /app/Downloads

ENTRYPOINT ["/app/entrypoint.sh"]
