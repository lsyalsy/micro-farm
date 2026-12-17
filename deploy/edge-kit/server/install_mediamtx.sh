#!/usr/bin/env bash
# micro-farm 香港服务器：一键安装并启动 MediaMTX（RTSP 8554 + HLS 8888）
#
# 用法（在服务器上以 root 执行）：
#   sudo bash install_mediamtx.sh
#   sudo bash install_mediamtx.sh --open-firewall     # 若本机 ufw 已启用，自动放行 8554/8888
#   sudo MEDIAMTX_VERSION=v1.22.1 bash install_mediamtx.sh
#   sudo MEDIAMTX_TARBALL=/path/mediamtx_v1.22.1_linux_amd64.tar.gz bash install_mediamtx.sh  # 离线包
#
# 说明：
#   - 脚本幂等，可重复执行；每次会把本目录的 mediamtx.yml / mediamtx.service 覆盖安装到系统
#     （旧配置备份为 /etc/mediamtx/mediamtx.yml.bak.<时间戳>）。
#   - 只安装并启动本机服务，不修改 nginx / 不重启现有 microfarm 业务服务。
set -euo pipefail

VERSION="${MEDIAMTX_VERSION:-v1.22.1}"
INSTALL_BIN="/usr/local/bin/mediamtx"
CONF_DIR="/etc/mediamtx"
CONF_FILE="$CONF_DIR/mediamtx.yml"
SERVICE_FILE="/etc/systemd/system/mediamtx.service"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
OPEN_FIREWALL=0

usage() {
  sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'
}

for arg in "$@"; do
  case "$arg" in
    --open-firewall) OPEN_FIREWALL=1 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "[错误] 未知参数：$arg（可用：--open-firewall, --help）" >&2; exit 2 ;;
  esac
done

if [ "$(id -u)" -ne 0 ]; then
  echo "[错误] 请用 root 执行：sudo bash $0" >&2
  exit 1
fi

for need in curl tar systemctl ss; do
  if ! command -v "$need" >/dev/null 2>&1; then
    echo "[错误] 缺少命令：$need（请先安装：sudo apt-get update && sudo apt-get install -y curl tar systemd）" >&2
    exit 1
  fi
done

case "$(uname -m)" in
  x86_64|amd64) ARCH="amd64" ;;
  aarch64|arm64) ARCH="arm64" ;;
  armv7l|armv7) ARCH="armv7" ;;
  *) echo "[错误] 不支持的 CPU 架构：$(uname -m)" >&2; exit 1 ;;
esac

echo "==> [1/6] 检查/安装 MediaMTX ${VERSION} (linux_${ARCH})"
if [ -x "$INSTALL_BIN" ] && "$INSTALL_BIN" --version 2>/dev/null | grep -q "${VERSION#v}"; then
  echo "    $INSTALL_BIN 已是 ${VERSION}，跳过下载"
else
  TARBALL="${MEDIAMTX_TARBALL:-}"
  TMP_DIR="$(mktemp -d)"
  trap 'rm -rf "$TMP_DIR"' EXIT
  if [ -z "$TARBALL" ]; then
    TARBALL="$TMP_DIR/mediamtx.tar.gz"
    URL="https://github.com/bluenviron/mediamtx/releases/download/${VERSION}/mediamtx_${VERSION}_linux_${ARCH}.tar.gz"
    echo "    下载：$URL"
    if ! curl -fL --retry 3 --connect-timeout 15 -o "$TARBALL" "$URL"; then
      echo "[错误] 下载失败。可在能联网的机器下载后用 MEDIAMTX_TARBALL=本地包路径 重跑本脚本。" >&2
      exit 1
    fi
  elif [ ! -f "$TARBALL" ]; then
    echo "[错误] MEDIAMTX_TARBALL 指定的文件不存在：$TARBALL" >&2
    exit 1
  fi
  tar -xzf "$TARBALL" -C "$TMP_DIR" mediamtx
  install -m 0755 "$TMP_DIR/mediamtx" "$INSTALL_BIN"
  echo "    已安装 $INSTALL_BIN ($("$INSTALL_BIN" --version 2>/dev/null || echo unknown))"
fi

echo "==> [2/6] 创建运行用户 mediamtx"
if ! id -u mediamtx >/dev/null 2>&1; then
  useradd --system --no-create-home --shell /usr/sbin/nologin mediamtx
  echo "    已创建系统用户 mediamtx"
else
  echo "    用户 mediamtx 已存在"
fi

echo "==> [3/6] 安装配置 $CONF_FILE"
mkdir -p "$CONF_DIR"
if [ -f "$CONF_FILE" ]; then
  BACKUP="$CONF_FILE.bak.$(date +%Y%m%d%H%M%S)"
  cp -a "$CONF_FILE" "$BACKUP"
  echo "    已备份旧配置：$BACKUP"
fi
install -m 0644 "$SCRIPT_DIR/mediamtx.yml" "$CONF_FILE"
"$INSTALL_BIN" --validate-conf "$CONF_FILE" >/dev/null

echo "==> [4/6] 安装 systemd 服务 $SERVICE_FILE"
install -m 0644 "$SCRIPT_DIR/mediamtx.service" "$SERVICE_FILE"
systemctl daemon-reload
systemctl enable mediamtx >/dev/null
systemctl restart mediamtx

echo "==> [5/6] 等待服务就绪并自检"
READY=0
for _ in $(seq 1 15); do
  if systemctl is-active --quiet mediamtx && ss -ltn 2>/dev/null | grep -q ':8554 '; then
    READY=1
    break
  fi
  sleep 0.5
done
if [ "$READY" -ne 1 ]; then
  echo "[错误] mediamtx 未在预期时间内监听 8554，最近日志：" >&2
  journalctl -u mediamtx -n 30 --no-pager >&2 || true
  exit 1
fi
systemctl --no-pager --full status mediamtx | head -n 12 || true
echo
ss -ltnp 2>/dev/null | grep -E ':(8554|8888)\b' || true

echo "==> [6/6] 防火墙提示"
if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q "Status: active"; then
  if [ "$OPEN_FIREWALL" -eq 1 ]; then
    ufw allow 8554/tcp >/dev/null
    ufw allow 8888/tcp >/dev/null
    echo "    已执行 ufw allow 8554/tcp 与 ufw allow 8888/tcp"
  else
    echo "    检测到 ufw 已启用，未自动放行。请执行（或重跑脚本加 --open-firewall）："
    echo "      sudo ufw allow 8554/tcp"
    echo "      sudo ufw allow 8888/tcp"
  fi
else
  echo "    未检测到已启用的 ufw（如使用 iptables/firewalld，请自行放行 8554/tcp、8888/tcp）。"
fi
echo "    ! 云服务器控制台安全组同样需要放行入方向 TCP 8554（仅推流用）与 8888（HLS 观看）；"
echo "      若改为用 nginx 80 端口反代 /cam/cam1/，可只放行 8554，不对公网开放 8888（见 HLS_SCREEN.md）。"

cat <<EOF

[完成] MediaMTX 已启动。
  查看状态：sudo systemctl status mediamtx
  实时日志：sudo journalctl -u mediamtx -f
  推流地址：rtsp://8.210.39.250:8554/cam/cam1（在 Ubuntu VM 上由 video/push_camera.sh 主动推出）
  HLS 地址：http://8.210.39.250:8888/cam/cam1/index.m3u8
  就绪检查：curl -L http://127.0.0.1:8888/cam/cam1/index.m3u8
EOF
