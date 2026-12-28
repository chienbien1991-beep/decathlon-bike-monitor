#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if [ ! -d ".venv" ]; then
  echo "正在初始化 Python 虚拟环境并安装依赖..."
  if command -v uv >/dev/null 2>&1; then
    uv venv .venv
    uv pip install --python .venv/bin/python -e .
  else
    python3 -m venv .venv
    .venv/bin/pip install -e .
  fi
fi

PORT="${BIKE_MONITOR_PORT:-8000}"
URL="http://127.0.0.1:${PORT}"

echo "🚲 启动迪卡侬公路车跨平台比价监控看板：${URL}"
(sleep 2 && open "${URL}" 2>/dev/null || true) &

exec .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port "${PORT}"
