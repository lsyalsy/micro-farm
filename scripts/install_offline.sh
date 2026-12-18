#!/usr/bin/env bash
# 离线安装：使用本地 wheel 目录调用 deploy/school-server/install.sh
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
WHEELS_DIR=""
INSTALL_ARGS=()

die() { echo "[错误] $*" >&2; exit 1; }

usage() {
  cat <<'EOF'
用法：install_offline.sh --wheels DIR [install.sh 的其他参数]

  --wheels DIR    wheel 缓存目录（由 scripts/export_wheels.sh 生成）
  其余参数原样传给 deploy/school-server/install.sh（--prefix / --port / --no-systemd / --env-file / --no-demo / --user）
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --wheels)
      [[ $# -ge 2 ]] || die "--wheels 需要目录参数"
      WHEELS_DIR="$2"; shift 2 ;;
    --wheels=*)
      WHEELS_DIR="${1#*=}"; shift ;;
    -h|--help)
      usage; exit 0 ;;
    *)
      INSTALL_ARGS+=("$1"); shift ;;
  esac
done

[[ -n "$WHEELS_DIR" ]] || { usage; die "缺少 --wheels 参数"; }
[[ -d "$WHEELS_DIR" ]] || die "wheel 目录不存在：$WHEELS_DIR"
if ! find "$WHEELS_DIR" -maxdepth 1 -name '*.whl' | grep -q .; then
  die "wheel 目录为空：$WHEELS_DIR（请先在联网机器执行 scripts/export_wheels.sh）"
fi

WHEELS_DIR="$(cd "$WHEELS_DIR" && pwd)"
echo "[信息] 使用离线 wheel 目录：$WHEELS_DIR"
export WHEELS_DIR
exec "$REPO_ROOT/deploy/school-server/install.sh" "${INSTALL_ARGS[@]}"
