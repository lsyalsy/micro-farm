#!/usr/bin/env bash
# 部署后自检：文件、权限、密钥、依赖、数据库、配置模板、HTTP 健康检查与初始化幂等性
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PREFIX="${PREFIX:-$(cd "$SCRIPT_DIR/.." && pwd)}"
ENV_FILE=""
BASE_URL=""

die() { echo "[错误] $*" >&2; exit 1; }

usage() {
  cat <<'EOF'
用法：verify.sh [--prefix DIR] [--env-file FILE] [--base-url URL]

  --prefix DIR       安装目录（默认脚本上级目录）
  --env-file FILE    环境变量文件（默认 <prefix>/.env）
  --base-url URL     直接指定服务地址（默认 http://127.0.0.1:<PORT>）
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --prefix) PREFIX="$2"; shift 2 ;;
    --env-file) ENV_FILE="$2"; shift 2 ;;
    --base-url) BASE_URL="$2"; shift 2 ;;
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
DEMO="${DEMO:-1}"

FAILED=0
pass() { echo "[通过] $*"; }
fail() { echo "[失败] $*"; FAILED=1; }
check_file() {
  if [[ -e "$1" ]]; then pass "文件存在：${1#$PREFIX/}"; else fail "缺少文件：$1"; fi
}

echo "校验安装目录：$PREFIX"

# 1. 文件完整性
for path in \
  "$PREFIX/app/app.py" "$PREFIX/app/db.py" "$PREFIX/app/schema.sql" \
  "$PREFIX/app/templates/screen.html" "$PREFIX/app/static/screen.js" \
  "$PREFIX/app/requirements.lock" "$PREFIX/app/requirements.txt" \
  "$PREFIX/venv/bin/python" "$PREFIX/venv/bin/gunicorn" \
  "$PREFIX/bin/bootstrap_db.py" "$PREFIX/bin/backup.sh" "$PREFIX/bin/restore.sh" \
  "$PREFIX/bin/healthcheck.sh" "$PREFIX/bin/verify.sh" \
  "$PREFIX/config/microfarm.service" "$PREFIX/config/nginx-microfarm.conf" \
  "$PREFIX/data" "$PREFIX/uploads" "$PREFIX/logs"; do
  check_file "$path"
done
for script in "$PREFIX/bin/"*.sh; do
  [[ -x "$script" ]] || fail "脚本缺少可执行权限：$script"
done

# 2. 环境文件与密钥检查（不输出密钥内容）
if [[ -f "$ENV_FILE" ]]; then
  pass "环境文件存在：$ENV_FILE"
  if grep -Eq '__[A-Z_]+__' "$ENV_FILE"; then
    fail "环境文件仍包含未替换占位符"
  else
    pass "环境文件无占位符"
  fi
  PERM="$(stat -c '%a' "$ENV_FILE" 2>/dev/null || echo '')"
  if [[ "$PERM" == "600" || "$PERM" == "400" ]]; then
    pass "环境文件权限为 $PERM"
  else
    fail "环境文件权限应为 600，当前为 ${PERM:-未知}"
  fi
  set -a
  # shellcheck disable=SC1090
  source "$ENV_FILE"
  set +a
  SECRET_KEY="${SECRET_KEY:-}"
  DEVICE_API_TOKEN="${DEVICE_API_TOKEN:-}"
  if [[ "${#SECRET_KEY}" -ge 32 ]]; then pass "SECRET_KEY 已生成（长度 ${#SECRET_KEY}）"; else fail "SECRET_KEY 缺失或过短"; fi
  if [[ "${#DEVICE_API_TOKEN}" -ge 16 ]]; then
    pass "DEVICE_API_TOKEN 已配置（长度 ${#DEVICE_API_TOKEN}）"
  else
    fail "DEVICE_API_TOKEN 缺失或过短"
  fi
  DB_PATH="${DB_PATH:-$PREFIX/data/microfarm.db}"
  UPLOAD_DIR="${UPLOAD_DIR:-$PREFIX/uploads}"
else
  fail "环境文件不存在：$ENV_FILE"
  DB_PATH="$PREFIX/data/microfarm.db"
  UPLOAD_DIR="$PREFIX/uploads"
fi

# 3. 禁止旧硬编码路径 / 演示 IP 出现在部署配置与运维脚本中
OLD_PATH_RE='/opt/micro''farm([^a-zA-Z0-9_-]|$)'
DEMO_IP_RE='8\.210\.39\.''250'
if grep -RInE "${OLD_PATH_RE}|${DEMO_IP_RE}" \
    "$PREFIX/config" "$PREFIX/bin" "$ENV_FILE" >/dev/null 2>&1; then
  fail "部署配置或脚本中仍包含旧硬编码路径或演示 IP"
else
  pass "部署配置与脚本无旧路径/演示 IP 硬编码"
fi

# 4. Python 依赖与语法
PY="$PREFIX/venv/bin/python"
if "$PY" -c 'import flask, gunicorn, yaml, sqlite3' >/dev/null 2>&1; then
  pass "venv 关键依赖可导入（flask/gunicorn/yaml/sqlite3）"
else
  fail "venv 依赖缺失或损坏"
fi
if "$PY" -m compileall -q "$PREFIX/app/app.py" "$PREFIX/app/db.py" >/dev/null 2>&1; then
  pass "应用核心 Python 文件编译通过"
else
  fail "应用 Python 编译失败"
fi

# 5. SQLite 完整性、表结构与管理账号
if [[ -f "$DB_PATH" ]] && "$PY" - "$DB_PATH" <<'PY' >/dev/null 2>&1
import sqlite3, sys
con = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
try:
    assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    required = {"sys_user", "sys_role", "sys_permission", "farm", "gateway", "sensor_node",
                "sensor", "reading", "alarm", "camera", "threshold_rule", "audit_log", "irrigation_task"}
    assert required <= tables, sorted(required - tables)
    assert con.execute("SELECT COUNT(*) FROM sys_user WHERE username='admin'").fetchone()[0] == 1
    assert con.execute("SELECT COUNT(*) FROM sys_role WHERE role_code='ADMIN'").fetchone()[0] == 1
finally:
    con.close()
PY
then
  pass "SQLite 完整性与核心表校验通过"
else
  fail "SQLite 数据库校验失败：$DB_PATH"
fi

# 6. 渲染后的 systemd / nginx 配置关键项
SERVICE_FILE="$PREFIX/config/microfarm.service"
NGINX_FILE="$PREFIX/config/nginx-microfarm.conf"
if grep -q "^User=" "$SERVICE_FILE" && grep -q "WorkingDirectory=$PREFIX/app" "$SERVICE_FILE" \
   && grep -q "EnvironmentFile=$ENV_FILE" "$SERVICE_FILE" \
   && grep -q "Restart=on-failure" "$SERVICE_FILE" \
   && grep -q "After=network-online.target" "$SERVICE_FILE" \
   && grep -q -- "--bind 127.0.0.1:$PORT" "$SERVICE_FILE"; then
  pass "systemd 单元关键项正确（普通用户/工作目录/环境文件/重启策略/监听地址）"
else
  fail "systemd 单元关键项不完整：$SERVICE_FILE"
fi
if grep -q "server_name _;" "$NGINX_FILE" && grep -q "proxy_pass http://127.0.0.1:$PORT;" "$NGINX_FILE" \
   && grep -q "client_max_body_size 16m;" "$NGINX_FILE" && grep -q "location /hls/" "$NGINX_FILE"; then
  pass "nginx 站点关键项正确（server_name _ / 反代 / 上传限制 / HLS 占位）"
else
  fail "nginx 站点关键项不完整：$NGINX_FILE"
fi

# 7. 初始化脚本幂等性（再次执行不改变数据量）
COUNTS_BEFORE="$("$PY" - "$DB_PATH" <<'PY'
import sqlite3, sys
con = sqlite3.connect(sys.argv[1])
try:
    tables = ["sys_user", "farm", "gateway", "sensor_node", "sensor", "reading", "alarm", "camera", "threshold_rule"]
    print(",".join(str(con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]) for t in tables))
finally:
    con.close()
PY
)"
BOOT_MODE="--demo"
[[ "$DEMO" == "0" ]] && BOOT_MODE="--no-demo"
if "$PY" "$PREFIX/bin/bootstrap_db.py" --app-dir "$PREFIX/app" --env-file "$ENV_FILE" "$BOOT_MODE" >/dev/null 2>&1; then
  COUNTS_AFTER="$("$PY" - "$DB_PATH" <<'PY'
import sqlite3, sys
con = sqlite3.connect(sys.argv[1])
try:
    tables = ["sys_user", "farm", "gateway", "sensor_node", "sensor", "reading", "alarm", "camera", "threshold_rule"]
    print(",".join(str(con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]) for t in tables))
finally:
    con.close()
PY
)"
  if [[ "$COUNTS_BEFORE" == "$COUNTS_AFTER" ]]; then
    pass "bootstrap_db.py 重复执行幂等（数据量未变化）"
  else
    fail "bootstrap_db.py 重复执行改变了数据量：$COUNTS_BEFORE -> $COUNTS_AFTER"
  fi
else
  fail "bootstrap_db.py 重复执行失败"
fi

# 8. HTTP 健康检查
if [[ -z "$BASE_URL" ]]; then
  BASE_URL="http://127.0.0.1:$PORT"
fi
if "$PREFIX/bin/healthcheck.sh" --prefix "$PREFIX" --env-file "$ENV_FILE" --base-url "$BASE_URL"; then
  pass "HTTP 健康检查通过（$BASE_URL）"
else
  fail "HTTP 健康检查失败（$BASE_URL）：请确认服务已启动并监听 127.0.0.1:$PORT"
fi

if [[ "$FAILED" -ne 0 ]]; then
  echo "部署自检存在失败项，请根据上方提示修复。" >&2
  exit 1
fi
echo "部署自检全部通过"
