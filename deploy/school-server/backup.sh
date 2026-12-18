#!/usr/bin/env bash
# 备份 SQLite 数据库与上传目录（在线安全备份，不停止服务）
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PREFIX="${PREFIX:-$(cd "$SCRIPT_DIR/.." && pwd)}"
ENV_FILE=""
OUTPUT_DIR=""

die() { echo "[错误] $*" >&2; exit 1; }
info() { echo "[信息] $*"; }

usage() {
  cat <<'EOF'
用法：backup.sh [--prefix DIR] [--env-file FILE] [--output DIR]

  --prefix DIR       安装目录（默认脚本上级目录）
  --env-file FILE    环境变量文件（默认 <prefix>/.env）
  --output DIR       备份输出目录（默认 <prefix>/backups）
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --prefix) PREFIX="$2"; shift 2 ;;
    --env-file) ENV_FILE="$2"; shift 2 ;;
    --output) OUTPUT_DIR="$2"; shift 2 ;;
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
[[ -f "$ENV_FILE" ]] || die "环境文件不存在：$ENV_FILE"
set -a
# shellcheck disable=SC1090
source "$ENV_FILE"
set +a

DB_PATH="${DB_PATH:-$PREFIX/data/microfarm.db}"
UPLOAD_DIR="${UPLOAD_DIR:-$PREFIX/uploads}"
OUTPUT_DIR="${OUTPUT_DIR:-$PREFIX/backups}"
PY="$PREFIX/venv/bin/python"
[[ -x "$PY" ]] || PY="$(command -v python3 || true)"
[[ -n "$PY" ]] || die "未找到 python3，无法执行备份"

[[ -f "$DB_PATH" ]] || die "数据库文件不存在：$DB_PATH"
mkdir -p "$OUTPUT_DIR"
STAMP="$(date +%Y%m%d-%H%M%S)"
DEST="$OUTPUT_DIR/backup-$STAMP"
mkdir -p "$DEST"

info "备份 SQLite：$DB_PATH -> $DEST/microfarm.db"
"$PY" - "$DB_PATH" "$DEST/microfarm.db" <<'PY'
import sqlite3, sys
src = sqlite3.connect(sys.argv[1], timeout=30)
dst = sqlite3.connect(sys.argv[2])
try:
    src.backup(dst)
finally:
    dst.close()
    src.close()
PY

mkdir -p "$UPLOAD_DIR"
info "打包上传目录：$UPLOAD_DIR -> $DEST/uploads.tar.gz"
tar -czf "$DEST/uploads.tar.gz" -C "$UPLOAD_DIR" .

(
  cd "$DEST"
  sha256sum microfarm.db uploads.tar.gz > manifest.sha256
  {
    echo "created_at=$(date '+%Y-%m-%d %H:%M:%S %z')"
    echo "db_path=$DB_PATH"
    echo "upload_dir=$UPLOAD_DIR"
    echo "upload_files=$(find "$UPLOAD_DIR" -type f | wc -l | tr -d ' ')"
  } > manifest.txt
)

DB_SIZE="$(du -h "$DEST/microfarm.db" | cut -f1)"
UP_SIZE="$(du -h "$DEST/uploads.tar.gz" | cut -f1)"
info "备份完成：$DEST（数据库 $DB_SIZE，上传目录 $UP_SIZE）"
echo "$DEST"
