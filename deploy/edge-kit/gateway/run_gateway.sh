#!/usr/bin/env bash
# 启动 micro-farm 边缘网关（仅依赖 Python 3.9+ 标准库，无需安装依赖）
# 用法：./run_gateway.sh [--config config.yaml] [--port 8080] [--cloud-url http://8.210.39.250]
set -euo pipefail
cd "$(dirname "$0")"

PY="${PY:-python3}"
if ! command -v "$PY" >/dev/null 2>&1; then
  echo "[错误] 找不到 $PY，请安装 Python 3.9+ 或设置 PY 环境变量" >&2
  exit 1
fi

exec "$PY" gateway.py "$@"
