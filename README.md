# 绘本 AI 创作平台

把 PDF 绘本拆成图片，再用 AI 生成角色设定图、分镜脚本、分镜图和视频的本地流水线。

支持**多绘本管理**和**账号权限**：管理员在后台走完整的 1–6 步创作流程，
可以把做好的分镜表「发给」指定账号，对方在**前台页面**看到九宫格布局并直接编辑文字。

## 快速开始

```bash
pip3 install -r requirements.txt
cp .env.example .env      # 填上 API_KEY 等密钥
./start_platform.sh
```

浏览器打开 <http://127.0.0.1:8777>

**默认账号**：`admin` / `admin123`（第一次启动自动创建，登录后请在左侧改掉密码）。

| 地址 | 用途 |
|---|---|
| `/` | 后台（管理员）：完整的 1–6 步创作流水线 |
| `/client` | 前台：分享给你的九宫格分镜表，可编辑 |
| `/login` | 登录页 |

## 六个步骤

| 步骤 | 做什么 |
|---|---|
| 1 PDF 转图 | 上传 PDF 渲染成 PNG；每一页都能**自定义裁剪**（框选保留的部分）或**切分**成 2/3 份 |
| 2 角色设定图 | 用参考图 + 提示词生成角色设定 |
| 3 分镜脚本 | 视觉模型读 PDF 的文字和插图，逐镜写出分镜脚本 |
| 4 分镜图 | 按脚本生成每一镜的画面 |
| 5 分镜表 | 把画面和脚本排成九宫格，导出 PDF / PNG |
| 6 视频生成 | 把每一镜变成一段视频 |

第 1 步里，每页图片上的两个按钮：

- **裁剪** — 在图上拖动框选，只保留框里的部分（自定义裁剪）
- **切分** — 把一页平均切成 2 份或 3 份，每份变成一张新页面

## 目录结构

```
platform/
  app.py              FastAPI 后端，所有接口
  pdf_service.py      PDF → PNG 渲染
  image_service.py    图片生成和文本/视觉模型调用
  shotboard_service.py 分镜表排版
  storyboard_service.py 分镜脚本生成
  montage_service.py  图片拼接
  storage_service.py  腾讯云 COS 对象存储
  db.py               元数据存储（PostgreSQL / SQLite / 文件）
  config.py           配置读取
  static/             前端（原生 HTML/CSS/JS）
  data/               运行数据：账号、绘本元数据、对话记录（不入库）
  workspace/          运行生成的大文件：页面图、生成图、视频（不入库）
deploy/               生产部署：systemd 服务、nginx 配置、环境变量示例
```

## 部署

生产环境（Ubuntu）用 `deploy/` 里的现成配置：

```bash
sudo ./deploy/setup.sh
```

要点：

- 生产用 **PostgreSQL**（SQLite 多进程会互相抢锁）；SQLite 只适合本地单机。
- 环境变量放在 `/etc/huiben/huiben.env`，权限设成 `600`。
- 大文件建议走**腾讯云 COS**，本地磁盘只留索引。
- systemd 服务开了 `--workers 4`，并配了 `--timeout 600`（生成视频可能要好几分钟）。

## 安全说明

- `.env` 里是 API 密钥，**已被 `.gitignore` 忽略**，不会进代码库。
- `platform/data/` 里有账号的密码哈希和登录签名密钥，**不入库**。
- 分享页可以做成离线 HTML 文件（图片直接嵌进去），发给谁都能看。

## 依赖

Python 3.9+。核心依赖：

- `fastapi` + `uvicorn` — Web 服务
- `PyMuPDF` — 读 PDF、渲染页面、导出分镜表
- `pillow` — 裁剪、拼接、九宫格排版
- `psycopg2-binary` — 生产用的 PostgreSQL 驱动（可选）
- `cos-python-sdk-v5` — 腾讯云 COS（可选，不填就存本地磁盘）

更详细的功能说明见 [`platform/README.md`](platform/README.md)。
