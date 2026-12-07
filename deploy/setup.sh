#!/usr/bin/env bash
#
# 在腾讯轻量服务器（Ubuntu 22.04 / 24.04）上把绘本平台装起来。
#
# 用法：
#   sudo bash deploy/setup.sh
#
# 装完以后：
#   systemctl status huiben      看状态
#   journalctl -u huiben -f      看日志
#
set -euo pipefail

# ---------------------------------------------------------------------------
# 要改的几处
# ---------------------------------------------------------------------------
APP_USER="huiben"
APP_DIR="/opt/huiben"
DATA_DIR="/var/lib/huiben"
REPO_URL=""            # ← 填你的代码仓库地址（git clone 用）
SERVER_NAME=""         # ← 填你的域名，例如 huiben.example.com
DB_URL=""              # ← 填 PostgreSQL 连接串；留空就用 SQLite（只能单进程）

log()  { echo -e "\n\033[1;34m==> $*\033[0m"; }
warn() { echo -e "\033[1;33m[!] $*\033[0m"; }
die()  { echo -e "\033[1;31m[x] $*\033[0m"; exit 1; }

[[ $EUID -eq 0 ]] || die "请用 root 跑（sudo bash deploy/setup.sh）"

# ---------------------------------------------------------------------------
log "装系统依赖"
# ---------------------------------------------------------------------------
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq \
    python3 python3-venv python3-pip \
    nginx \
    fonts-noto-cjk fonts-noto-color-emoji \
    curl ca-certificates git \
    postgresql postgresql-contrib \
    ffmpeg \
    build-essential python3-dev

# build-essential / python3-dev 是为了编译 crcmod ——
# 腾讯云 COS 的 SDK 依赖它，而 crcmod 没有预编译的 wheel，
# 只能从源码编。不装这两个，pip 会在这里失败：
#   error: command 'gcc' failed with exit status 1
log "依赖装好了"

# ---------------------------------------------------------------------------
log "建用户和目录"
# ---------------------------------------------------------------------------
if ! id -u "$APP_USER" >/dev/null 2>&1; then
    useradd --system --home-dir "$APP_DIR" --shell /usr/sbin/nologin "$APP_USER"
fi
mkdir -p "$APP_DIR" "$DATA_DIR" /etc/huiben
chown -R "$APP_USER:$APP_USER" "$APP_DIR" "$DATA_DIR"

# ---------------------------------------------------------------------------
log "放代码"
# ---------------------------------------------------------------------------
if [[ -n "$REPO_URL" ]]; then
    if [[ -d "$APP_DIR/.git" ]]; then
        sudo -u "$APP_USER" git -C "$APP_DIR" pull --ff-only
    else
        sudo -u "$APP_USER" git clone "$REPO_URL" "$APP_DIR"
    fi
else
    warn "REPO_URL 没填，跳过拉代码。请自己把代码放到 $APP_DIR"
fi

# ---------------------------------------------------------------------------
log "装 Python 依赖"
# ---------------------------------------------------------------------------
sudo -u "$APP_USER" python3 -m venv "$APP_DIR/.venv"
"$APP_DIR/.venv/bin/pip" install --upgrade pip -q
"$APP_DIR/.venv/bin/pip" install -r "$APP_DIR/requirements.txt" -q
echo "依赖装好了"

# ---------------------------------------------------------------------------
log "准备配置文件"
# ---------------------------------------------------------------------------
if [[ ! -f /etc/huiben/huiben.env ]]; then
    cp "$APP_DIR/deploy/huiben.env.example" /etc/huiben/huiben.env
    chmod 600 /etc/huiben/huiben.env
    warn "已经生成 /etc/huiben/huiben.env，请编辑它，填上 API 密钥和数据库地址"
else
    echo "配置已存在，跳过"
fi

if [[ -n "$DB_URL" ]]; then
    sed -i "s|^DATABASE_URL=.*|DATABASE_URL=$DB_URL|" /etc/huiben/huiben.env
    log "数据库设为 PostgreSQL"

    # 本机的 PostgreSQL 要真的跑起来，不然连不上。
    if ! systemctl is-active --quiet postgresql; then
        systemctl enable --now postgresql
    fi
else
    warn "DB_URL 没填，用 SQLite。这种情况下 systemd 里只能跑 1 个 worker"
    # SQLite 在多进程下会互相抢锁，worker 只能有一个。
    sed -i 's/--workers 4/--workers 1/' "$APP_DIR/deploy/huiben.service"
    warn "已经把 --workers 改成 1"
fi

# ---------------------------------------------------------------------------
log "检查目录和 systemd 的权限对不对得上"
# ---------------------------------------------------------------------------
# systemd 的 ReadWritePaths 决定了服务能写哪些目录。
# 这里改了 DATA_DIR / WORK_DIR，就必须同步改 huiben.service，
# 否则服务会因为写不了数据库而反复崩溃。
ENV_WORK=$(grep -E '^WORK_DIR=' /etc/huiben/huiben.env 2>/dev/null \
           | head -1 | cut -d= -f2- | tr -d '"' | tr -d "'")
ENV_DATA=$(grep -E '^DATA_DIR=' /etc/huiben/huiben.env 2>/dev/null \
           | head -1 | cut -d= -f2- | tr -d '"' | tr -d "'")
SVC_RW=$(grep -E '^ReadWritePaths=' "$APP_DIR/deploy/huiben.service" \
         | head -1 | cut -d= -f2-)

for dir in "$ENV_WORK" "$ENV_DATA"; do
    if [[ -n "$dir" && "$SVC_RW" != *"$dir"* ]]; then
        warn "$dir 不在 systemd 的 ReadWritePaths 里，服务会写不了东西"
        warn "  请在 deploy/huiben.service 的 ReadWritePaths 加上：$dir"
    fi
done
if [[ -n "$ENV_WORK" ]]; then
    mkdir -p "$ENV_WORK"
    chown -R "$APP_USER:$APP_USER" "$ENV_WORK"
fi
if [[ -n "$ENV_DATA" ]]; then
    mkdir -p "$ENV_DATA"
    chown -R "$APP_USER:$APP_USER" "$ENV_DATA"
fi

# ---------------------------------------------------------------------------
log "搬旧数据（可选）"
# ---------------------------------------------------------------------------
# 旧的 JSON 文件搬进数据库，这样多进程才不会互相覆盖
if [[ -f "$APP_DIR/platform/data/projects.json" ]]; then
    sudo -u "$APP_USER" bash -c \
      "cd '$APP_DIR' && .venv/bin/python3 -m platform.migrate_to_db" \
      && echo "数据搬好了" || warn "搬数据失败，可以手动再跑一次"
fi

# ---------------------------------------------------------------------------
log "装 systemd 服务"
# ---------------------------------------------------------------------------
cp "$APP_DIR/deploy/huiben.service" /etc/systemd/system/huiben.service
systemctl daemon-reload
systemctl enable huiben
systemctl restart huiben
sleep 3
systemctl --no-pager status huiben | head -20

# ---------------------------------------------------------------------------
log "配 Nginx"
# ---------------------------------------------------------------------------
if [[ -n "$SERVER_NAME" ]]; then
    mkdir -p /etc/nginx/snippets
    cp "$APP_DIR/deploy/nginx-locations.conf" /etc/nginx/snippets/huiben-locations.conf
    cp "$APP_DIR/deploy/nginx-proxy.conf"     /etc/nginx/snippets/huiben-proxy.conf
    sed "s|huiben.example.com|$SERVER_NAME|g" "$APP_DIR/deploy/nginx.conf" \
        > /etc/nginx/conf.d/huiben.conf
    # WebSocket 需要的 map，放在 http 块里
    if ! grep -q connection_upgrade /etc/nginx/nginx.conf; then
        sed -i '/http {/a \    map $http_upgrade $connection_upgrade {\n        default upgrade;\n        '"'"''"'"' close;\n    }\n' /etc/nginx/nginx.conf
    fi
    nginx -t && systemctl reload nginx
    echo "Nginx 配好了"
else
    warn "SERVER_NAME 没填，跳过 Nginx 配置"
fi

# ---------------------------------------------------------------------------
log "检查 CDN 配置"
# ---------------------------------------------------------------------------
# 配了 CDN 的话，图片和视频直接从边缘节点下来，服务器不占流量。
# 这里只是检查一下配置对不对，真正的 CDN 域名/证书用
#   python3 -m platform.setup_cdn --domain cdn.你的域名
# 来配（那是一次性的，在本地跑就行）。
CDN_BASE=$(grep -E '^CDN_BASE_URL=' /etc/huiben/huiben.env 2>/dev/null \
           | head -1 | cut -d= -f2- | tr -d '"' | tr -d "'")
CDN_KEY=$(grep -E '^CDN_AUTH_KEY=' /etc/huiben/huiben.env 2>/dev/null \
          | head -1 | cut -d= -f2- | tr -d '"' | tr -d "'")
if [[ -n "$CDN_BASE" && -n "$CDN_KEY" ]]; then
    echo "CDN 已配置：$CDN_BASE"
    echo "  图片和视频会从 CDN 下载，服务器不占流量。"
elif [[ -n "$CDN_BASE" || -n "$CDN_KEY" ]]; then
    warn "CDN_BASE_URL 和 CDN_AUTH_KEY 要一起填，现在只填了一个"
    warn "只填一个的话还是由服务器自己发文件"
else
    echo "没配 CDN，图片和视频由服务器自己发（锐驰型不限流量，也是免费的）"
fi

# ---------------------------------------------------------------------------
log "完成"
# ---------------------------------------------------------------------------
cat <<EOF

下一步：
  1. 编辑配置：  nano /etc/huiben/huiben.env
     填上 APIMART_KEY、DEEPSEEK_KEY、DATABASE_URL
  2. 重启服务：  systemctl restart huiben
  3. 看日志：    journalctl -u huiben -f
  4. 开放端口：  firewall-cmd --permanent --add-service=http --add-service=https
                  ufw allow 80/tcp && ufw allow 443/tcp   （用哪个取决于你的系统）

默认账号是 admin / admin123，登录后请马上改密码。

EOF
