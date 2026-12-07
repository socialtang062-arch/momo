#!/usr/bin/env bash
#
# 把本机的数据传到生产服务器。
#
# 用法：
#   bash deploy/transfer.sh meta      # 小文件（元数据、数据库）
#   bash deploy/transfer.sh media     # 大文件（图片、视频）
#   bash deploy/transfer.sh all       # 全部
#
# 为什么不用 rsync：
#   macOS 自带的是 openrsync（2.6.9），和服务器的 rsync 3.2.7
#   在走 SSH 跳板时协议协商失败（"unexpected end of file"）。
#   tar 走同一个跳板是好的，而且更快（实测 ~0.7 MB/s）。
#
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(dirname "$HERE")"

# 目标服务器。可以用环境变量覆盖：
#   TARGET=hkprod bash deploy/transfer.sh all
TARGET="${TARGET:-hkprod}"
REMOTE_WORK="/var/lib/huiben/workspace"
REMOTE_DATA="/var/lib/huiben/data"

log()  { echo -e "\n\033[1;34m==> $*\033[0m"; }
warn() { echo -e "\033[1;33m[!] $*\033[0m"; }
die()  { echo -e "\033[1;31m[x] $*\033[0m"; exit 1; }

# ---------------------------------------------------------------------------
# 先确认连得上
# ---------------------------------------------------------------------------
log "检查连接"
ssh -o ConnectTimeout=15 "$TARGET" 'echo "连上了：$(hostname)"' || \
    die "连不上 $TARGET。检查 ~/.ssh/config 里的 ProxyJump 设置。"

# 这些目录要 root 建（huiben 用户可能还没有）
ssh "$TARGET" "sudo mkdir -p $REMOTE_WORK $REMOTE_DATA && \
               (id huiben >/dev/null 2>&1 && sudo chown -R huiben:huiben /var/lib/huiben || true)"

# ---------------------------------------------------------------------------
# 元数据（小文件，几秒钟）
# ---------------------------------------------------------------------------
send_meta() {
    log "传元数据（数据库、账号、脚本版本、分享页）"
    cd "$ROOT"
    tar -czf - \
        platform/data/hub.db \
        platform/data/projects.json \
        platform/data/users.json \
        platform/data/saved_prompts.json \
        platform/data/script_versions.json \
        platform/data/generated_meta \
        platform/data/video_meta \
        platform/data/share_pages \
        2>/dev/null \
    | ssh "$TARGET" "tar -xzf - -C /tmp && \
       sudo mkdir -p $REMOTE_DATA && \
       sudo cp -r /tmp/platform/data/. $REMOTE_DATA/ && \
       sudo chown -R huiben:huiben /var/lib/huiben && \
       rm -rf /tmp/platform"
    echo "元数据传完了"
}

# ---------------------------------------------------------------------------
# 大文件（图片、视频）
# ---------------------------------------------------------------------------
send_media() {
    log "传大文件（约 3.2GB，实测 ~0.7MB/s，要 60-90 分钟）"
    warn "建议在后台跑：nohup bash deploy/transfer.sh media > /tmp/transfer.log 2>&1 &"

    cd "$ROOT"
    tar -czf - platform/workspace \
    | ssh "$TARGET" "tar -xzf - -C /var/lib/huiben && \
       sudo chown -R huiben:huiben /var/lib/huiben && \
       echo '解压完了'"
    echo "大文件传完了"
}

# ---------------------------------------------------------------------------
case "${1:-all}" in
    meta)  send_meta ;;
    media) send_media ;;
    all)   send_meta; send_media ;;
    *)     die "用法：bash deploy/transfer.sh [meta|media|all]" ;;
esac

# ---------------------------------------------------------------------------
log "修权限"
ssh "$TARGET" "(id huiben >/dev/null 2>&1 && sudo chown -R huiben:huiben $REMOTE_WORK $REMOTE_DATA || true)"

log "传完了"
echo "接下来在服务器上："
echo "  ssh $TARGET"
echo "  sudo systemctl restart huiben"
echo "  journalctl -u huiben -f"
