#!/usr/bin/env bash
# 传完之后跑这个：把服务器磁盘上的文件同步到 COS，再重启服务。
#
# 用法（本地终端）：
#     bash deploy/sync_cos.sh
#
# 为什么需要这一步：
#     文件只在服务器磁盘上的时候，图片是 uvicorn 直接返回的，占服务器带宽。
#     进了 COS 之后才会 302 跳到 CDN，服务器才彻底不碰图片流量。
#
# 服务器 → COS 是同地域内网，实测 20 MB/s（1GB 只要 51 秒）。

set -euo pipefail

TARGET="${TARGET:-hkprod}"

echo "==> [1/3] 把服务器磁盘上的文件推到 COS"
ssh "$TARGET" 'cd /opt/huiben && sudo bash -c "
  set -a; . /etc/huiben/huiben.env; set +a;
  /opt/huiben/.venv/bin/python3 -m platform.migrate_to_cos
"'

echo
echo "==> [2/3] 重启服务，让它重新扫目录"
ssh "$TARGET" 'sudo systemctl restart huiben && sleep 5 && systemctl is-active huiben'

echo
echo "==> [3/3] 抽查一个文件是不是走 CDN 了"
ssh "$TARGET" 'curl -s -c /tmp/_sync_c.txt -X POST http://127.0.0.1:8000/api/auth/login \
  -H "Content-Type: application/json" \
  -d "{\"username\":\"admin\",\"password\":\"admin123\"}" > /dev/null
P=$(curl -s -b /tmp/_sync_c.txt "http://127.0.0.1:8000/api/projects" \
  | python3 -c "import json,sys; print(json.load(sys.stdin)[\"projects\"][0][\"id\"])")
echo "抽查绘本: $P"
curl -s -i -b /tmp/_sync_c.txt \
  "http://127.0.0.1:8000/files/pages/$P/page01.png" | head -4'

echo
echo "✅ 完成。看到 302 跳到 cdn.momoenglish.online 就说明 CDN 接管了。"
