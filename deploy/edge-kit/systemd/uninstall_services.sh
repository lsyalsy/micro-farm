#!/usr/bin/env bash
# 停用并卸载 micro-farm 边缘 systemd 服务
# 用法：sudo ./uninstall_services.sh [--purge] [KIT_DIR]
#   --purge 同时清理 video/video.env 与 gateway/data 运行数据（默认只卸载 unit）
set -euo pipefail

PURGE=0
KIT_DIR_ARG=""
for arg in "$@"; do
  case "$arg" in
    --purge) PURGE=1 ;;
    *) KIT_DIR_ARG="$arg" ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd -P)"
KIT_DIR="$(cd "${KIT_DIR_ARG:-$SCRIPT_DIR/..}" && pwd -P 2>/dev/null || true)"

if [ "$(id -u)" -ne 0 ]; then
  echo "[错误] 需要 root 权限卸载 systemd 单元，请使用：sudo $0 [--purge]" >&2
  exit 1
fi

UNITS="microfarm-gateway.service microfarm-pushcamera.service microfarm-pushcamera-hub.service"
for unit in $UNITS; do
  systemctl disable --now "$unit" >/dev/null 2>&1 || true
  if [ -f "/etc/systemd/system/$unit" ]; then
    rm -f "/etc/systemd/system/$unit"
    echo "[移除] /etc/systemd/system/$unit"
  fi
done
systemctl daemon-reload
systemctl reset-failed >/dev/null 2>&1 || true
echo "[完成] 服务已停用并卸载 unit 文件。"

if [ "$PURGE" -eq 1 ]; then
  if [ -n "$KIT_DIR" ]; then
    rm -f "$KIT_DIR/video/video.env"
    rm -rf "$KIT_DIR/gateway/data"
    echo "[清理] 已删除 $KIT_DIR/video/video.env 与 $KIT_DIR/gateway/data"
  else
    echo "[警告] 未找到套件目录，跳过 --purge 数据清理"
  fi
fi
