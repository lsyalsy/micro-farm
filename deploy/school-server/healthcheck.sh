#!/usr/bin/env bash
# 健康检查：/healthz、/、/screen、/login、/api/screen/dashboard
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PREFIX="${PREFIX:-$(cd "$SCRIPT_DIR/.." && pwd)}"
ENV_FILE=""
BASE_URL=""
TIMEOUT="5"

die() { echo "[错误] $*" >&2; exit 1; }

usage() {
  cat <<'EOF'
用法：healthcheck.sh [--prefix DIR] [--env-file FILE] [--base-url URL] [--timeout SEC]

  --prefix DIR       安装目录（默认脚本上级目录）
  --env-file FILE    环境变量文件（默认 <prefix>/.env）
  --base-url URL     直接指定服务地址（默认 http://127.0.0.1:<PORT>）
  --timeout SEC      单次请求超时秒数（默认 5）
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --prefix) PREFIX="$2"; shift 2 ;;
    --env-file) ENV_FILE="$2"; shift 2 ;;
    --base-url) BASE_URL="$2"; shift 2 ;;
    --timeout) TIMEOUT="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) die "未知参数：$1" ;;
  esac
done

PREFIX="$(cd "$PREFIX" && pwd)"
META="$PREFIX/config/install.meta"
if [[ -f "$META" ]]; then
  # shellcheck disable=SC1090
  source "$META"
fi
ENV_FILE="${ENV_FILE:-${ENV_FILE:-$PREFIX/.env}}"
PORT="${PORT:-8000}"
if [[ -f "$ENV_FILE" ]]; then
  # shellcheck disable=SC1090
  source "$ENV_FILE"
fi
BASE_URL="${BASE_URL:-http://127.0.0.1:$PORT}"
BASE_URL="${BASE_URL%/}"

PY="$PREFIX/venv/bin/python"
[[ -x "$PY" ]] || PY="$(command -v python3 || true)"
[[ -n "$PY" ]] || die "未找到 python3"

BODY_FILE="$(mktemp)"
trap 'rm -f "$BODY_FILE"' EXIT

fetch() {
  local path="$1" code=""
  : > "$BODY_FILE"
  if command -v curl >/dev/null 2>&1; then
    code="$(curl -sS -m "$TIMEOUT" -o "$BODY_FILE" -w '%{http_code}' "$BASE_URL$path" 2>/dev/null || true)"
  else
    code="$("$PY" - "$BASE_URL$path" "$BODY_FILE" "$TIMEOUT" <<'PY' 2>/dev/null || true
import sys, urllib.request, urllib.error
url, out, timeout = sys.argv[1], sys.argv[2], float(sys.argv[3])
try:
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        data = resp.read()
        open(out, "wb").write(data)
        print(resp.status)
except urllib.error.HTTPError as exc:
    data = exc.read()
    open(out, "wb").write(data)
    print(exc.code)
except Exception:
    print("000")
PY
)"
  fi
  [[ -n "$code" ]] || code="000"
  printf '%s' "$code"
}

FAILED=0
check() {
  local path="$1" expect="$2" desc="$3"
  local code
  code="$(fetch "$path" | tr -d '\r\n')"
  if [[ "$code" == "$expect" ]]; then
    echo "[通过] $path -> HTTP $code（$desc）"
  else
    echo "[失败] $path -> HTTP $code（期望 $expect，$desc）"
    FAILED=1
  fi
}

echo "健康检查目标：$BASE_URL"
check "/healthz" "200" "健康检查"
if "$PY" - "$BODY_FILE" <<'PY'
import json, sys
try:
    data = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:
    raise SystemExit(1)
raise SystemExit(0 if data.get("status") == "ok" else 1)
PY
then
  echo "[通过] /healthz 返回 status=ok"
else
  echo "[失败] /healthz 未返回 status=ok"
  FAILED=1
fi

check "/" "200" "大屏首页"
check "/screen" "200" "大屏页面"
check "/login" "200" "登录页"
check "/api/screen/dashboard" "200" "大屏数据接口"
if "$PY" - "$BODY_FILE" <<'PY'
import json, sys
try:
    data = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:
    raise SystemExit(1)
raise SystemExit(0 if data.get("code") == 0 else 1)
PY
then
  echo "[通过] /api/screen/dashboard 返回 code=0"
else
  echo "[失败] /api/screen/dashboard 未返回 code=0"
  FAILED=1
fi

if [[ "$FAILED" -ne 0 ]]; then
  echo "健康检查失败：请检查服务日志（systemd: journalctl -u microfarm -n 50）" >&2
  exit 1
fi
echo "健康检查全部通过"
