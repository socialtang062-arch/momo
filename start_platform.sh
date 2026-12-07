#!/bin/bash
# 启动绘本 AI 创作平台
set -euo pipefail
cd "$(dirname "$0")"

PORT="${PORT:-8777}"
HOST="${HOST:-127.0.0.1}"

PY="${PYTHON:-python3}"

echo "启动绘本 AI 创作平台 → http://${HOST}:${PORT}"
exec "$PY" -m uvicorn platform.app:app --host "$HOST" --port "$PORT" "$@"