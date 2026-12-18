#!/usr/bin/env bash
# 安装并启用 micro-farm 边缘网关 / 摄像头推流 systemd 服务
# 用法：sudo ./install_services.sh [KIT_DIR] [RUN_USER]
#   KIT_DIR  套件目录（默认为本脚本所在目录的上一级 deploy/edge-kit，会自动转绝对路径）
#   RUN_USER 运行服务的普通用户（默认取 sudo 调用者 SUDO_USER；不允许 root）
# 可选环境变量：PYTHON_BIN=/usr/bin/python3
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd -P)"
KIT_DIR_ARG="${1:-$SCRIPT_DIR/..}"
RUN_USER_ARG="${2:-${SUDO_USER:-}}"

if [ "$(id -u)" -ne 0 ]; then
  echo "[错误] 需要 root 权限安装 systemd 单元，请使用：sudo $0 [KIT_DIR] [RUN_USER]" >&2
  exit 1
fi

KIT_DIR="$(cd "$KIT_DIR_ARG" && pwd -P)"
if [ ! -d "$KIT_DIR/gateway" ] || [ ! -d "$KIT_DIR/video" ]; then
  echo "[错误] 套件目录不完整：$KIT_DIR（应包含 gateway/ 与 video/）" >&2
  exit 1
fi

if [ -z "$RUN_USER_ARG" ] || [ "$RUN_USER_ARG" = "root" ]; then
  echo "[错误] 请传入普通运行用户（非 root）：sudo $0 \"$KIT_DIR\" <run_user>" >&2
  exit 1
fi
if ! id -u "$RUN_USER_ARG" >/dev/null 2>&1; then
  echo "[错误] 用户不存在：$RUN_USER_ARG" >&2
  exit 1
fi
RUN_USER="$RUN_USER_ARG"
RUN_GROUP="$(id -gn "$RUN_USER")"

PYTHON_BIN="${PYTHON_BIN:-$(command -v python3 || true)}"
if [ -z "$PYTHON_BIN" ] || [ ! -x "$PYTHON_BIN" ]; then
  echo "[错误] 找不到 python3；可设置 PYTHON_BIN=/usr/bin/python3" >&2
  exit 1
fi
PYTHON_BIN="$(command -v "$PYTHON_BIN" || echo "$PYTHON_BIN")"

INSTALL_DIR="/etc/systemd/system"
VIDEO_ENV="$KIT_DIR/video/video.env"
if [ ! -f "$VIDEO_ENV" ]; then
  if [ -f "$KIT_DIR/video/video.env.example" ]; then
    cp "$KIT_DIR/video/video.env.example" "$VIDEO_ENV"
    echo "[提示] 已从 video.env.example 生成 $VIDEO_ENV，请按现场情况填写 WIN_HOST / PUBLISH_PASS 后重启服务"
  else
    echo "[错误] 缺少 $VIDEO_ENV 与 video.env.example" >&2
    exit 1
  fi
fi
chmod 600 "$VIDEO_ENV"
# 凭证文件建议由运行用户可读（root 安装时文件属主仍为调用者/配置用户）
chown "$RUN_USER:$RUN_GROUP" "$VIDEO_ENV"
chmod +x "$KIT_DIR/gateway/run_gateway.sh" "$KIT_DIR/video/push_camera.sh"

escape_sed() { printf '%s' "$1" | sed -e 's/[\\&|]/\\&/g'; }
KIT_ESC="$(escape_sed "$KIT_DIR")"
USER_ESC="$(escape_sed "$RUN_USER")"
GROUP_ESC="$(escape_sed "$RUN_GROUP")"
PYTHON_ESC="$(escape_sed "$PYTHON_BIN")"

render_unit() {
  local name="$1"
  local src="$SCRIPT_DIR/$name"
  local dst="$INSTALL_DIR/$name"
  [ -f "$src" ] || { echo "[错误] 找不到模板 $src" >&2; exit 1; }
  sed \
    -e "s|@KIT_DIR@|$KIT_ESC|g" \
    -e "s|@RUN_USER@|$USER_ESC|g" \
    -e "s|@RUN_GROUP@|$GROUP_ESC|g" \
    -e "s|@PYTHON_BIN@|$PYTHON_ESC|g" \
    "$src" > "$dst"
  chmod 0644 "$dst"
  echo "[安装] $dst"
}

render_unit microfarm-gateway.service
render_unit microfarm-pushcamera.service
render_unit microfarm-pushcamera-hub.service

systemctl daemon-reload
systemctl enable --now microfarm-gateway.service microfarm-pushcamera.service microfarm-pushcamera-hub.service

echo "[完成] 已启用并启动："
echo "  systemctl status microfarm-gateway.service microfarm-pushcamera.service microfarm-pushcamera-hub.service"
echo "  journalctl -u microfarm-gateway -f"
echo "  journalctl -u microfarm-pushcamera -f"
echo "  journalctl -u microfarm-pushcamera-hub -f"
echo "[提示] 调试时可以先停止服务再前台手动运行："
echo "  sudo systemctl stop microfarm-gateway microfarm-pushcamera microfarm-pushcamera-hub"
echo "  $KIT_DIR/gateway/run_gateway.sh"
echo "  $KIT_DIR/video/push_camera.sh"
echo "  PUSH_ROLE=hub $KIT_DIR/video/push_camera.sh"
