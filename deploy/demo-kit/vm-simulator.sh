#!/usr/bin/env bash
# 微农云智 · Ubuntu VM 模拟器节点启动脚本
# 作用：在 Ubuntu 虚拟机中运行现有的 simulator/computer_simulator.py，向宿主机 Flask 后端上报心跳与遥测。
# 说明：模拟器脚本只依赖 Python 3 标准库（视频解码的 opencv 仅在 VM 面板上传视频时才需要，可不装）。
#
# 用法：
#   ./vm-simulator.sh                              # 使用下方默认宿主机 IP
#   ./vm-simulator.sh http://192.168.1.20:5001     # 位置参数指定后端地址
#   ./vm-simulator.sh --url http://192.168.1.20:5001 --once --no-backfill
#   SERVER_URL=http://192.168.1.20:5001 ./vm-simulator.sh
#   HOST_IP=192.168.1.20 PORT=5001 ./vm-simulator.sh
#
# 环境变量：
#   SERVER_URL      完整后端地址，优先级最高
#   HOST_IP         宿主机局域网 IP（默认见 DEFAULT_HOST_IP）
#   PORT            后端端口（默认 5001）
#   REPO_DIR        仓库根目录（含 simulator/computer_simulator.py）
#   SIM_DIR         直接指定 simulator 目录
#   PYTHON_BIN      Python 解释器（默认 python3）
#   SKIP_PREFLIGHT=1 跳过启动前的后端连通性检查
# 其余未识别参数会原样传给 computer_simulator.py（如 --once / --no-panel / --no-video / --interval 5 / --no-backfill）。

set -euo pipefail

KIT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# ★ 默认宿主机局域网 IP：请按实际桥接网段修改，或用参数 / SERVER_URL / HOST_IP 覆盖
DEFAULT_HOST_IP="192.168.1.100"
DEFAULT_PORT="5001"

DEFAULT_URL="http://${HOST_IP:-$DEFAULT_HOST_IP}:${PORT:-$DEFAULT_PORT}"
URL="${SERVER_URL:-$DEFAULT_URL}"

usage() {
  sed -n '2,25p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

EXTRA=()
while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help)
      usage
      exit 0
      ;;
    --url)
      [ $# -ge 2 ] || { echo "[错误] --url 需要参数，例如 --url http://192.168.1.20:5001" >&2; exit 2; }
      URL="$2"
      shift 2
      ;;
    --url=*)
      URL="${1#--url=}"
      shift
      ;;
    http://*|https://*)
      URL="$1"
      shift
      ;;
    *)
      EXTRA+=("$1")
      shift
      ;;
  esac
done
URL="${URL%/}"

# ---------- 定位 simulator 目录 ----------
SIM_DIR="${SIM_DIR:-}"
if [ -z "$SIM_DIR" ]; then
  for cand in \
    "${REPO_DIR:+$REPO_DIR/simulator}" \
    "$KIT_DIR/../micro-farm/simulator" \
    "$KIT_DIR/../micro-farm-hntc0sh5/simulator" \
    "$KIT_DIR/micro-farm/simulator" \
    "$PWD/simulator" \
    "$PWD"; do
    if [ -n "$cand" ] && [ -f "$cand/computer_simulator.py" ]; then
      SIM_DIR="$(cd "$cand" && pwd)"
      break
    fi
  done
fi
if [ -z "$SIM_DIR" ] || [ ! -f "$SIM_DIR/computer_simulator.py" ]; then
  echo "[错误] 找不到 simulator/computer_simulator.py。" >&2
  echo "请把仓库的 simulator 目录复制到 VM（例如 ~/micro-farm/simulator），或用以下方式指定：" >&2
  echo "  REPO_DIR=~/micro-farm ./vm-simulator.sh $URL" >&2
  echo "  SIM_DIR=~/micro-farm/simulator ./vm-simulator.sh $URL" >&2
  exit 1
fi

PY_BIN="${PYTHON_BIN:-python3}"
if ! command -v "$PY_BIN" >/dev/null 2>&1; then
  echo "[错误] 未找到 $PY_BIN，请先安装：sudo apt install -y python3" >&2
  exit 1
fi

echo "============================================================"
echo " 微农云智 · Ubuntu VM 模拟器节点"
echo " 后端地址 : $URL"
echo " 模拟器   : $SIM_DIR/computer_simulator.py"
echo " 节点     : N-01 / N-02 / N-03（Computer微农园）"
echo " VM 本地面板: http://127.0.0.1:8300（启动后可用，浏览器在 VM 内打开）"
echo "============================================================"

# ---------- 启动前后端连通性预检 ----------
if [ "${SKIP_PREFLIGHT:-0}" != "1" ]; then
  echo "[预检] 检查 VM 能否访问后端 $URL/api/screen/farms ..."
  if ! "$PY_BIN" - "$URL" <<'PY'
import json
import sys
import time
import urllib.request

url = sys.argv[1].rstrip("/") + "/api/screen/farms"
last = ""
for _ in range(5):
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=3) as resp:
            body = resp.read().decode("utf-8", "replace")
            data = json.loads(body)
            if resp.status == 200 and data.get("code") == 0:
                print("[预检] 后端可达，公开农园：" + ", ".join(
                    str(x.get("name")) for x in (data.get("data") or [])))
                sys.exit(0)
            last = f"HTTP {resp.status}: {body[:120]}"
    except Exception as exc:  # noqa: BLE001
        last = str(exc)
    time.sleep(1)
print("[预检] 访问失败：" + last, file=sys.stderr)
sys.exit(1)
PY
  then
    cat >&2 <<EOF
[错误] VM 访问不到宿主机后端：$URL
排查建议：
  1) 确认宿主机 host-start 已启动，且后端监听 0.0.0.0:${PORT:-$DEFAULT_PORT}（不是 127.0.0.1）；
  2) 在 VM 内先 ping 宿主机 IP，确认桥接/host-only 网卡在同一网段；
  3) 在宿主机本机执行 curl $URL/api/screen/farms 是否正常；
  4) Windows 防火墙需放行 TCP ${PORT:-$DEFAULT_PORT}（管理员 PowerShell/CMD 添加规则，见 README）；
  5) 地址或端口填错：用 ./vm-simulator.sh http://宿主机IP:端口 覆盖；
  6) 临时跳过预检：SKIP_PREFLIGHT=1 ./vm-simulator.sh
EOF
    exit 1
  fi
fi

cd "$SIM_DIR"
if [ ${#EXTRA[@]} -gt 0 ]; then
  exec "$PY_BIN" computer_simulator.py --url "$URL" "${EXTRA[@]}"
else
  exec "$PY_BIN" computer_simulator.py --url "$URL"
fi
