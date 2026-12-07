# 部署到腾讯轻量服务器

面向 Ubuntu 22.04 / 24.04 的腾讯轻量应用服务器。

## 一、买什么

| 用途 | 建议 | 说明 |
|---|---|---|
| 应用服务器 | 2核4G，系统盘 60G SSD | 跑 Python + Nginx，够用 |
| 对象存储 COS | 按量付费 | 存图片和视频（几百 MB/本） |
| 数据库 | 轻量服务器上自建 PostgreSQL，或买云数据库 | **多 worker 必须有**，见下 |

> **数据库能不能省？**
> 能，但要**只跑 1 个 worker**。用 SQLite 时 `--workers 1`。
> 要跑 4 个 worker（推荐，视频生成并发更稳），就得用 PostgreSQL。
> 轻量服务器上装 PostgreSQL 不额外收费，但要注意内存：2G 内存跑 4 个 worker + PostgreSQL 会有点紧，
> 建议 4G。

## 二、装

```bash
git clone <你的仓库> /opt/huiben
cd /opt/huiben

# 改一下这几个地方再跑
nano deploy/setup.sh
#   REPO_URL   你的仓库地址
#   SERVER_NAME  你的域名
#   DB_URL      postgresql://huiben:密码@127.0.0.1:5432/huiben
#               （不填就用 SQLite，只能单 worker）

sudo bash deploy/setup.sh
```

脚本会做这些事：装依赖、创建用户和目录、装 systemd 服务、配 Nginx、搬旧数据。

## 三、填密钥

```bash
nano /etc/huiben/huiben.env
```

必填：

```ini
API_KEY=你的_APIMart_key
DEEPSEEK_API_KEY=你的_DeepSeek_key
DATABASE_URL=postgresql://huiben:密码@127.0.0.1:5432/huiben
```

```bash
sudo systemctl restart huiben
sudo journalctl -u huiben -f
```

默认账号 `admin` / `admin123`，**登录后马上改密码**。

## 四、代理（重要）

`api.apimart.ai` 在国内直连不通，图片和视频生成都会失败。
`api.deepseek.com` 国内直连没问题。

两种做法：

**A. 服务器上装代理客户端**（推荐，透明）
在服务器上跑 clash/sing-box 等，绑定 `127.0.0.1:7890`，然后在
`/etc/huiben/huiben.env` 里加：

```ini
HTTP_PROXY=http://127.0.0.1:7890
HTTPS_PROXY=http://127.0.0.1:7890
```

**B. 用境外的轻量服务器**
把程序部署在香港或新加坡的服务器上，国内的服务器只做静态站。

## 五、中文字体

PDF 导出要中文字体，缺了会变成方块：

```bash
sudo apt-get install -y fonts-noto-cjk
```

`deploy/setup.sh` 已经带上了这一句。

## 六、大文件走 COS

图片和视频加起来一个项目就几百 MB，系统盘会满。
在 `.env` 里填上 COS，然后**把已有的文件搬上去**：

```ini
COS_SECRET_ID=xxx
COS_SECRET_KEY=xxx
COS_REGION=ap-guangzhou
COS_BUCKET=你的桶-1250000000
```

```bash
cd /opt/huiben
sudo -u huiben .venv/bin/python3 -m platform.migrate_to_cos --check   # 先看要搬多少
sudo -u huiben .venv/bin/python3 -m platform.migrate_to_cos           # 搬上去
sudo -u huiben .venv/bin/python3 -m platform.migrate_to_cos --delete   # 顺便清本地
```

搬完之后，本地磁盘只留索引。

不想用 COS 的话，把 `WORK_DIR` 指向一块更大的数据盘也行：

```ini
WORK_DIR=/data/huiben/workspace
DATA_DIR=/data/huiben/data
```

## 七、常用命令

```bash
systemctl status huiben           # 状态
systemctl restart huiben          # 重启
journalctl -u huiben -f           # 实时日志
journalctl -u huiben --since "1 hour ago"   # 看一小时前的日志
```

## 八、备份

要备份的就两样：

```bash
# 数据库
pg_dump huiben > huiben-$(date +%F).sql

# 还没搬去 COS 的文件
tar czf workspace-$(date +%F).tar.gz /opt/huiben/platform/workspace
```

## 九、常见问题

**图片生成报网络错误**
代理没配好，见第四节。

**PDF 里的中文是方块**
字体没装，见第五节。

**保存的时候报「这本绘本在别处被改过了」**
两个页面同时在编辑同一本绘本。刷新一下就好。

**日志里有 database is locked**
还在用 SQLite 又跑了多个 worker。改成 PostgreSQL，或者把 `--workers` 改成 1。

**视频一直不出来**
视频生成要好几分钟，`journalctl -u huiben -f` 看进度。
