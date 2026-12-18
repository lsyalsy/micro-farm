#!/usr/bin/env bash
# 导出离线安装所需 wheel 缓存（不提交到 Git，默认输出到 dist/wheels）
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
OUT_DIR="${1:-$REPO_ROOT/dist/wheels}"
PYTHON_BIN="${PYTHON_BIN:-python3}"

die() { echo "[错误] $*" >&2; exit 1; }
info() { echo "[信息] $*"; }

command -v "$PYTHON_BIN" >/dev/null 2>&1 || die "未找到 $PYTHON_BIN"
REQ="$REPO_ROOT/app/requirements.lock"
[[ -f "$REQ" ]] || REQ="$REPO_ROOT/app/requirements.txt"
[[ -f "$REQ" ]] || die "未找到 app/requirements.lock 或 app/requirements.txt"

mkdir -p "$OUT_DIR"
info "导出 wheel 到：$OUT_DIR"
info "依赖文件：$REQ"
info "目标平台：$(uname -srm)；Python $("$PYTHON_BIN" -c 'import sys; print(".".join(map(str, sys.version_info[:3])))')"
info "提示：wheel 与操作系统/CPU 架构/Python 版本相关，请在与学校服务器相同的环境导出"

"$PYTHON_BIN" -m pip download --disable-pip-version-check --dest "$OUT_DIR" -r "$REQ" \
  || die "导出 wheel 失败：请检查网络或 pip 源"

COUNT="$(find "$OUT_DIR" -maxdepth 1 -name '*.whl' | wc -l | tr -d ' ')"
SIZE="$(du -sh "$OUT_DIR" | cut -f1)"
info "导出完成：$COUNT 个 wheel，共 $SIZE"
info "拷贝整个目录到离线服务器后执行：./scripts/install_offline.sh --wheels <目录> --prefix /opt/micro-farm"
