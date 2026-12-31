# TiktokDownloadWeb

独立开发的 **TiktokDownloadWeb 控制台**：对接 [JoeanAmier/TikTokDownloader](https://github.com/JoeanAmier/TikTokDownloader) 的 **Web API 模式（Docker 部署）**，把原项目 15 个采集接口包装成可视化操作界面。

> **零侵入设计**：不修改原项目任何文件。原项目更新后本项目无需任何适配（除非其 API 结构变化）。

## 功能

| 模块 | 对接接口 | 说明 |
|---|---|---|
| 🔗 分享链接解析 | `/douyin/share` `/tiktok/share` | 分享口令 → 完整链接 |
| 🎬 单作品详情 | `/douyin/detail` `/tiktok/detail` | 详情卡片 + 下载地址 + JSON |
| 👤 账号作品 | `/douyin/account` `/tiktok/account` | 发布/喜欢页，时间筛选，cursor 翻页 |
| 📁 合集/合辑 | `/douyin/mix` `/tiktok/mix` | mix_id 或 detail_id 二选一 |
| 💬 评论回复 | `/douyin/comment` `/douyin/reply` | 评论列表，可展开子回复 |
| 🔍 数据搜索 | `/douyin/search/{general,video,user,live}` | 四类搜索 + 排序/时间/时长筛选 |
| 📺 直播数据 | `/douyin/live` `/tiktok/live` | FLV/HLS 拉流地址 |
| ⚙️ 全局配置 | `GET/POST /settings` | 登录凭证（Cookie/DeviceID/WebID）+ 表单化编辑，仅提交修改字段 |
| 📋 请求历史 | —（浏览器本地） | 最近 50 条，可展开详情、一键重发 |

- Token 管理：填写后自动携带 `token` 请求头，可一键测试连接
- 结果双视图：卡片 / JSON 随时切换
- 统一在「全局配置」管理 Cookie（抖音/TikTok）、Device ID（TikTok）、Web ID（抖音）；各接口可覆盖代理 / 原始数据（source）参数
- 作品下载：**直接下载到服务器下载目录**（容器 `/app/Downloads`，即宿主机挂载目录），不经浏览器；作品卡片「⬇ 存服务器」单曲保存，账号作品 / 合集列表「⬇ 全部存到服务器」批量保存（带进度与失败统计）
- **下载任务管理**：「任务」页签为每个 up 主 / 合集创建任务——
  - 输入支持 sec_uid、主页链接、分享短链（自动跟随重定向解析）；合集支持合集链接（`mix_id=` 参数 / `/collection/` 路径）、纯 mix_id、合集内作品链接（自动反查所属合集）
  - **添加即全量回填**：立即下载该 up 主全部作品（含同时提取音频 MP3，容器内置 ffmpeg）；**此后每天自动增量更新**，只下载新增作品，直接存到服务器下载目录
  - 流控规避：每天执行时刻随机抖动、多任务间隔 20~60 秒、账号任务每天只拉最新 1 页、失败指数退避（30 分钟→1 小时→2 小时，封顶 24 小时）、连续失败 5 次自动暂停
  - 任务列表实时显示运行状态 / 进度 / 已下载数量 / 下次执行时间，支持立即运行、暂停、启用、音频开关、删除；任务持久化于 `/app/Volume/tasks.json`，重启不丢失
- 拉取范围：账号作品（tab=post）单个请求即返回作者**全部作品**——原项目内部自动翻页直到 has_more 结束；若卡片无「存服务器」按钮，说明 Cookie 无效或触发风控（页面会给出提示）
- 配置持久化补偿：原项目 API 模式保存配置只写内存（重启丢失），本控制台保存时同步写入 settings.json；检测到登录凭证（Cookie）变更时**自动重启原项目进程**，签名参数（msToken/ttwid）立即用新 Cookie 重新生成，无需手动重启容器
- 智能输入校验：合集页签误填账号 sec_uid（`MS4wLjAB` 开头）时直接拦截提示
- 深色/浅色主题：跟随系统 + 手动切换
- 响应式布局，桌面与移动端均可用

## 为什么需要 serve.py？

浏览器有 CORS 限制，而原项目 FastAPI 未开启跨域头，因此直接双击打开 HTML 无法访问 API。
`serve.py`（纯 Python 标准库，零依赖）负责：托管静态页面 + 把 `/api/*` 反向代理到上游 API。

## 使用方式

### 方式一：Docker 镜像（推荐，开箱即用）

镜像 `totootao/tiktokdownloadweb` 基于原版官方镜像 `joeanamier/tiktok-downloader` 构建，内置 Web 控制台，启动即自动进入 Web API 模式并运行控制台。

**配置目录与下载目录已分离**，可分别挂载持久化：

| 目录 | 内容 |
|---|---|
| `/app/Volume` | 配置（settings.json + DouK-Downloader.db 数据库），代码固定不可改 |
| `/app/Downloads` | 下载的作品文件（通过预置 `root` 参数实现分离，可用 `TTDW_DOWNLOAD_DIR` 环境变量自定义路径） |

```bash
docker run -d --name tiktokdownloadweb \
  -p 8080:8080 \
  -v douk-config:/app/Volume \
  -v douk-downloads:/app/Downloads \
  totootao/tiktokdownloadweb:latest
```

启动后访问 `http://127.0.0.1:8080` 即可使用控制台（API 本体仍在 5555 端口，可按需映射）。

> - 首次启动会自动预置配置；旧版本升级（卷中已有 settings.json 且 root 为空）会自动迁移到独立下载目录
> - 下载子目录结构仍遵循 `root/folder_name` 规则（默认 `/app/Downloads/Download`，可在 Web 控制台「全局配置」中调整 folder_name）
> - 原版镜像更新时，重新构建本镜像即可同步更新（GitHub Actions 自动构建）

### 方式二：本地 serve.py（不使用 Docker）

## 目录结构

```
TiktokDownloadWeb/
├── index.html                        # 完整控制台界面（HTML+CSS+JS 单文件）
├── serve.py                          # 零依赖启动器：静态托管 + API 反向代理
├── Dockerfile                        # 基于原版镜像叠加构建
├── entrypoint.sh                     # 容器入口：自动进入 API 模式 + 启动控制台
├── .github/workflows/docker-publish.yml  # CI：自动构建并推送 Docker Hub
└── README.md
```

## License

MIT
