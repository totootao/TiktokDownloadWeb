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
| ⚙️ 全局配置 | `GET/POST /settings` | 表单化编辑，仅提交修改字段 |
| 📋 请求历史 | —（浏览器本地） | 最近 50 条，可展开详情、一键重发 |

- Token 管理：填写后自动携带 `token` 请求头，可一键测试连接
- 结果双视图：卡片 / JSON 随时切换
- 每个接口均可覆盖 Cookie / 代理 / 原始数据（source）参数
- 深色/浅色主题：跟随系统 + 手动切换
- 响应式布局，桌面与移动端均可用

## 为什么需要 serve.py？

浏览器有 CORS 限制，而原项目 FastAPI 未开启跨域头，因此直接双击打开 HTML 无法访问 API。
`serve.py`（纯 Python 标准库，零依赖）负责：托管静态页面 + 把 `/api/*` 反向代理到上游 API。

## 使用步骤

### 1. 启动原项目 API 模式（Docker）

按原项目文档启动 Docker 并进入 Web API 模式（监听 `5555` 端口），参考：
https://github.com/JoeanAmier/TikTokDownloader/blob/master/docs/Docker%E9%83%A8%E7%BD%B2%E6%95%99%E7%A8%8B.md

### 2. 启动本控制台

```bash
python serve.py                        # 默认上游 http://127.0.0.1:5555，页面端口 8080
python serve.py http://127.0.0.1:5555 9000   # 自定义上游与端口
```

### 3. 打开页面

浏览器访问 `http://127.0.0.1:8080`，点击「测试连接」确认 API 正常后即可使用。

## 目录结构

```
TiktokDownloadWeb/
├── index.html   # 完整控制台界面（HTML+CSS+JS 单文件）
├── serve.py     # 零依赖启动器：静态托管 + API 反向代理
└── README.md
```

## License

MIT
