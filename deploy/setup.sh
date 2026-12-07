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
    postgresql-client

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
else
    warn "DB_URL 没填，用 SQLite。这种情况下 systemd 里只能跑 1 个 worker"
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
