#!/usr/bin/env bash
# 从 backup.sh 生成的备份目录恢复 SQLite 与上传目录（恢复前校验，失败即中止）
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PREFIX="${PREFIX:-$(cd "$SCRIPT_DIR/.." && pwd)}"
ENV_FILE=""
FORCE=0
BACKUP_DIR=""

die() { echo "[错误] $*" >&2; exit 1; }
info() { echo "[信息] $*"; }
warn() { echo "[警告] $*" >&2; }

usage() {
  cat <<'EOF'
用法：restore.sh <备份目录> [--prefix DIR] [--env-file FILE] [--force]

  <备份目录>           backup.sh 生成的 backup-YYYYmmdd-HHMMSS 目录
  --prefix DIR         安装目录（默认脚本上级目录）
  --env-file FILE      环境变量文件（默认 <prefix>/.env）
  --force              跳过交互确认（非交互环境使用）
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --prefix) PREFIX="$2"; shift 2 ;;
    --env-file) ENV_FILE="$2"; shift 2 ;;
    --force) FORCE=1; shift ;;
    -h|--help) usage; exit 0 ;;
    -*) die "未知参数：$1" ;;
    *) BACKUP_DIR="$1"; shift ;;
  esac
done
[[ -n "$BACKUP_DIR" ]] || { usage; die "缺少备份目录参数"; }
[[ -d "$BACKUP_DIR" ]] || die "备份目录不存在：$BACKUP_DIR"
BACKUP_DIR="$(cd "$BACKUP_DIR" && pwd)"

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
PY="$PREFIX/venv/bin/python"
[[ -x "$PY" ]] || PY="$(command -v python3 || true)"
[[ -n "$PY" ]] || die "未找到 python3"

# 1. 备份文件完整性校验
for f in microfarm.db uploads.tar.gz manifest.sha256; do
  [[ -f "$BACKUP_DIR/$f" ]] || die "备份不完整，缺少文件：$BACKUP_DIR/$f"
done
info "校验备份文件 SHA256 ..."
(cd "$BACKUP_DIR" && sha256sum -c manifest.sha256 >/dev/null) \
  || die "备份文件 SHA256 校验失败，已中止恢复"

# 2. SQLite 完整性校验
info "校验 SQLite 数据库完整性 ..."
"$PY" - "$BACKUP_DIR/microfarm.db" <<'PY' || die "备份数据库校验失败"
import sqlite3, sys
con = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
try:
    result = con.execute("PRAGMA integrity_check").fetchone()[0]
    if result != "ok":
        raise SystemExit(f"integrity_check={result}")
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    required = {"sys_user", "farm", "sensor_node", "reading", "alarm", "camera", "audit_log"}
    missing = sorted(required - tables)
    if missing:
        raise SystemExit("缺少业务表: " + ",".join(missing))
finally:
    con.close()
PY

# 3. 上传包路径安全检查
info "校验上传目录压缩包 ..."
TAR_LIST="$(tar -tzf "$BACKUP_DIR/uploads.tar.gz")" || die "uploads.tar.gz 无法读取"
if echo "$TAR_LIST" | grep -Eq '(^/|(^|/)\.\.(/|$))'; then
  die "uploads.tar.gz 包含绝对路径或路径穿越条目，已中止恢复"
fi

if [[ "$FORCE" -ne 1 ]]; then
  echo "即将恢复："
  echo "  备份目录：$BACKUP_DIR"
  echo "  数据库：  $DB_PATH"
  echo "  上传目录：$UPLOAD_DIR"
  read -r -p "确认继续？[y/N] " answer
  [[ "$answer" =~ ^[Yy]$ ]] || die "已取消恢复"
fi

# 4. 停止 systemd 服务（若由 root 运行且服务处于 active）
SERVICE_STOPPED=0
if [[ "$EUID" -eq 0 ]] && command -v systemctl >/dev/null 2>&1; then
  if systemctl is-active --quiet microfarm.service 2>/dev/null; then
    info "停止 microfarm 服务 ..."
    systemctl stop microfarm.service
    SERVICE_STOPPED=1
  fi
fi

# 5. 恢复前自动保留当前数据（便于回滚）
STAMP="$(date +%Y%m%d-%H%M%S)"
PRE_DIR="$PREFIX/backups/pre-restore-$STAMP"
mkdir -p "$PRE_DIR"
if [[ -f "$DB_PATH" ]]; then
  cp -a "$DB_PATH" "$PRE_DIR/microfarm.db"
fi
if [[ -d "$UPLOAD_DIR" ]]; then
  tar -czf "$PRE_DIR/uploads.tar.gz" -C "$UPLOAD_DIR" .
fi
info "已保留恢复前快照：$PRE_DIR"

# 6. 恢复数据库（同目录临时文件 + 原子替换）
mkdir -p "$(dirname "$DB_PATH")"
TMP_DB="$(dirname "$DB_PATH")/.restore.$$.db"
cp "$BACKUP_DIR/microfarm.db" "$TMP_DB"
mv -f "$TMP_DB" "$DB_PATH"
# 清理可能残留的 WAL/SHM，避免旧日志覆盖恢复后的数据
rm -f "${DB_PATH}-wal" "${DB_PATH}-shm"

# 7. 恢复上传目录
TMP_UP="$PREFIX/uploads.restore.$$"
rm -rf "$TMP_UP"
mkdir -p "$TMP_UP"
tar -xzf "$BACKUP_DIR/uploads.tar.gz" -C "$TMP_UP"
if [[ -d "$UPLOAD_DIR" ]]; then
  mv "$UPLOAD_DIR" "$UPLOAD_DIR.pre-restore-$STAMP"
fi
mv "$TMP_UP" "$UPLOAD_DIR"

if [[ "$SERVICE_STOPPED" -eq 1 ]]; then
  info "重启 microfarm 服务 ..."
  systemctl start microfarm.service
elif command -v systemctl >/dev/null 2>&1; then
  warn "如服务正在运行，请手动重启：sudo systemctl restart microfarm.service"
fi

info "恢复完成。恢复前数据已保存在 $PRE_DIR"
info "回滚方式：再次执行 restore.sh 指定 $PRE_DIR（或手动复制回原路径）"
