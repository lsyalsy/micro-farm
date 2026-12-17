#!/usr/bin/env bash
# 微农云智 · 演示宿主机启动脚本（Linux / macOS）
# 功能：定位仓库 -> 建虚拟环境 -> 装依赖 -> 初始化 SQLite -> 启动 Flask(0.0.0.0) -> 启动电脑端模拟器面板/本地视频服务
# 用法：
#   ./host-start.sh [/path/to/micro-farm]
#   REPO_DIR=/path/to/micro-farm ./host-start.sh
# 可选环境变量：
#   PORT=5001            后端监听端口（固定监听 0.0.0.0）
#   DB_PATH=...          SQLite 文件路径，默认 <demo-kit>/data/microfarm.db
#   VENV_DIR=...         虚拟环境目录，默认 <demo-kit>/.venv
#   SKIP_INSTALL=1       跳过 pip 安装（已装好依赖或离线时）
#   SIM_ARGS="--no-video --no-backfill"  追加给 computer_simulator.py 的参数
#   CAM_IP=192.168.43.10 可选：同时启动真实 ESP32 摄像头中转（本机 127.0.0.1:8100）

set -euo pipefail

KIT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DATA_DIR="$KIT_DIR/data"
LOG_DIR="$KIT_DIR/logs"
RUN_DIR="$KIT_DIR/run"

PORT="${PORT:-5001}"
DB_PATH="${DB_PATH:-$DATA_DIR/microfarm.db}"
VENV_DIR="${VENV_DIR:-$KIT_DIR/.venv}"
PYTHON_BIN="${PYTHON_BIN:-python3}"

log() { printf '%s\n' "$*"; }
die() { printf '[错误] %s\n' "$*" >&2; exit 1; }

# ---------- 1. 定位 micro-farm 仓库 ----------
REPO_DIR="${1:-${REPO_DIR:-}}"
if [ -n "$REPO_DIR" ]; then
  REPO_DIR="$(cd "$REPO_DIR" 2>/dev/null && pwd)" || die "指定的仓库目录不存在：${1:-$REPO_DIR}"
else
  for cand in \
    "$KIT_DIR/../micro-farm" \
    "$KIT_DIR/../micro-farm-hntc0sh5" \
    "$KIT_DIR/micro-farm" \
    "$KIT_DIR/.." \
    "$PWD"; do
    if [ -f "$cand/app/app.py" ] && [ -f "$cand/simulator/computer_simulator.py" ]; then
      REPO_DIR="$(cd "$cand" && pwd)"
      break
    fi
  done
fi
if [ -z "$REPO_DIR" ] || [ ! -f "$REPO_DIR/app/app.py" ] || [ ! -f "$REPO_DIR/simulator/computer_simulator.py" ]; then
  log "未自动找到 micro-farm 仓库（需要同时包含 app/app.py 与 simulator/computer_simulator.py）。"
  log "请把 demo-kit 与 micro-farm 仓库放在同一目录，或显式指定："
  log "  ./host-start.sh /path/to/micro-farm"
  log "  REPO_DIR=/path/to/micro-farm ./host-start.sh"
  exit 1
fi

# 只保留仓库根目录（如果误传了 app 子目录则向上修正）
if [ ! -d "$REPO_DIR/simulator" ] && [ -d "$REPO_DIR/../simulator" ] && [ -f "$REPO_DIR/../app/app.py" ]; then
  REPO_DIR="$(cd "$REPO_DIR/.." && pwd)"
fi

log "============================================================"
log " 微农云智 · 本地演示宿主机启动"
log " 套件目录 : $KIT_DIR"
log " 仓库目录 : $REPO_DIR"
log " 后端端口 : $PORT（监听 0.0.0.0，供 VM / 局域网访问）"
log " 数据库   : $DB_PATH"
log "============================================================"

mkdir -p "$DATA_DIR" "$LOG_DIR" "$RUN_DIR"

# ---------- 2. 检查 Python 并创建虚拟环境 ----------
command -v "$PYTHON_BIN" >/dev/null 2>&1 || die "未找到 $PYTHON_BIN，请先安装 Python 3.10+（Ubuntu 可执行 sudo apt install python3 python3-venv python3-pip）"

VPY="$VENV_DIR/bin/python"
if [ ! -x "$VPY" ]; then
  log "[1/5] 创建虚拟环境：$VENV_DIR"
  "$PYTHON_BIN" -m venv "$VENV_DIR" || die "创建虚拟环境失败；Ubuntu 请确认已安装 python3-venv"
else
  log "[1/5] 复用已有虚拟环境：$VENV_DIR"
fi

# ---------- 3. 安装依赖 ----------
if [ "${SKIP_INSTALL:-0}" = "1" ]; then
  log "[2/5] SKIP_INSTALL=1，跳过依赖安装"
else
  log "[2/5] 安装后端依赖（app/requirements.txt）..."
  "$VPY" -m pip install --disable-pip-version-check -q -r "$REPO_DIR/app/requirements.txt" \
    || die "依赖安装失败，请检查网络或 pip 源"
  log "      安装本地视频解码依赖（opencv-python-headless，失败不影响数据上报）..."
  if ! "$VPY" -m pip install --disable-pip-version-check -q opencv-python-headless; then
    log "      [警告] opencv-python-headless 安装失败，面板上传/解码本地视频将不可用，其余功能正常"
  fi
fi

# ---------- 4. 初始化 SQLite ----------
log "[3/5] 初始化 SQLite（建表 + 演示数据 + 双微农园分组）..."
REPO_DIR="$REPO_DIR" DB_PATH="$DB_PATH" DB_BACKEND=sqlite \
  "$VPY" "$KIT_DIR/bootstrap_sqlite.py" || die "SQLite 初始化失败"

export DB_BACKEND=sqlite
export DB_PATH
export PORT

# 端口占用预检（若已有微农云智实例在运行则直接提示）
if curl -fsS -m 2 "http://127.0.0.1:$PORT/api/screen/farms" >/dev/null 2>&1; then
  die "端口 $PORT 上已有微农云智服务在运行。请先停止旧实例（kill \$(cat \"$RUN_DIR/backend.pid\")）或改用 PORT=5002 ./host-start.sh"
fi

wait_http() {  # $1=url $2=超时秒 $3=可选 pid 文件
  local url="$1" timeout="$2" pidfile="${3:-}" steps i=0
  steps=$((timeout * 2))
  while [ "$i" -lt "$steps" ]; do
    if curl -fsS -m 2 "$url" >/dev/null 2>&1; then
      return 0
    fi
    if [ -n "$pidfile" ] && [ -f "$pidfile" ]; then
      if ! kill -0 "$(cat "$pidfile" 2>/dev/null || echo 0)" 2>/dev/null; then
        return 2
      fi
    fi
    sleep 0.5
    i=$((i + 1))
  done
  return 1
}

# 后台启动并把真实进程 PID 写入 pidfile（setsid 脱离当前会话，关闭终端后服务仍保留）
start_bg() {  # $1=pidfile $2=logfile 其余=命令
  local pidfile="$1" logfile="$2" i=0
  shift 2
  rm -f "$pidfile"
  if command -v setsid >/dev/null 2>&1; then
    setsid bash -c 'echo $$ > "$1"; shift; exec "$@"' _ "$pidfile" "$@" \
      > "$logfile" 2>&1 < /dev/null &
  else
    nohup bash -c 'echo $$ > "$1"; shift; exec "$@"' _ "$pidfile" "$@" \
      > "$logfile" 2>&1 < /dev/null &
  fi
  while [ ! -s "$pidfile" ] && [ "$i" -lt 50 ]; do
    sleep 0.1
    i=$((i + 1))
  done
}

# ---------- 5. 启动 Flask 后端（app.py 内固定 host=0.0.0.0） ----------
log "[4/5] 启动 Flask 后端：http://0.0.0.0:$PORT（日志 logs/backend.log）..."
(
  cd "$REPO_DIR/app"
  start_bg "$RUN_DIR/backend.pid" "$LOG_DIR/backend.log" \
    env PYTHONUNBUFFERED=1 DB_BACKEND=sqlite DB_PATH="$DB_PATH" PORT="$PORT" \
    "$VPY" app.py "$PORT"
)
BACKEND_PID="$(cat "$RUN_DIR/backend.pid")"

set +e
wait_http "http://127.0.0.1:$PORT/api/screen/farms" 45 "$RUN_DIR/backend.pid"
rc=$?
set -e
if [ "$rc" -eq 2 ]; then
  log "[错误] 后端进程已退出，日志末尾如下："
  tail -n 30 "$LOG_DIR/backend.log" || true
  exit 1
elif [ "$rc" -ne 0 ]; then
  log "[错误] 后端 45 秒内未就绪，日志末尾如下："
  tail -n 30 "$LOG_DIR/backend.log" || true
  exit 1
fi
log "      后端已就绪（PID $BACKEND_PID）"

# ---------- 6. 启动电脑端模拟器（含面板 8300 + 本地视频服务 8200） ----------
log "[5/5] 启动电脑端模拟器（面板 http://127.0.0.1:8300，本地视频 http://127.0.0.1:8200）..."
(
  cd "$REPO_DIR/simulator"
  # shellcheck disable=SC2086
  start_bg "$RUN_DIR/simulator.pid" "$LOG_DIR/simulator.log" \
    env PYTHONUNBUFFERED=1 "$VPY" computer_simulator.py \
    --url "http://127.0.0.1:$PORT" ${SIM_ARGS:-}
)
SIM_PID="$(cat "$RUN_DIR/simulator.pid")"

set +e
wait_http "http://127.0.0.1:8300/" 30 "$RUN_DIR/simulator.pid"
rc=$?
set -e
if [ "$rc" -eq 2 ]; then
  log "[错误] 模拟器进程已退出，日志末尾如下："
  tail -n 30 "$LOG_DIR/simulator.log" || true
  exit 1
elif [ "$rc" -ne 0 ]; then
  log "[警告] 模拟器面板 8300 尚未就绪（可能端口被占用），请查看 logs/simulator.log"
fi

# ---------- 7. 可选：真实 ESP32 摄像头中转（本机 8100） ----------
CAM_PID=""
if [ -n "${CAM_IP:-}" ]; then
  log "[可选] 启动真实 ESP32 摄像头中转：$CAM_IP -> 127.0.0.1:8100"
  (
    cd "$REPO_DIR/simulator"
    start_bg "$RUN_DIR/camera.pid" "$LOG_DIR/camera.log" \
      env PYTHONUNBUFFERED=1 "$VPY" camera_service.py \
      --source esp32 --host "$CAM_IP" --listen 8100
  )
  CAM_PID="$(cat "$RUN_DIR/camera.pid")"
fi

# 有图形桌面时自动打开浏览器（无桌面环境自动跳过）
if [ -n "${DISPLAY:-}" ] && command -v xdg-open >/dev/null 2>&1; then
  (xdg-open "http://127.0.0.1:$PORT" >/dev/null 2>&1 || true) &
  (xdg-open "http://127.0.0.1:8300" >/dev/null 2>&1 || true) &
elif command -v open >/dev/null 2>&1 && [ "$(uname -s)" = "Darwin" ]; then
  (open "http://127.0.0.1:$PORT" >/dev/null 2>&1 || true) &
  (open "http://127.0.0.1:8300" >/dev/null 2>&1 || true) &
fi

HOST_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
if [ -z "$HOST_IP" ]; then
  HOST_IP="127.0.0.1"
fi

log ""
log "==================== 启动完成 ===================="
log " 大屏首页     : http://127.0.0.1:$PORT/"
log " 管理控制台   : http://127.0.0.1:$PORT/dashboard"
log " 模拟器面板   : http://127.0.0.1:8300/"
log " 本地视频服务 : http://127.0.0.1:8200/health"
log " VM 访问后端  : http://$HOST_IP:$PORT  （若为 NAT/多网卡，请以桥接网卡 IP 为准）"
log " 后端日志     : $LOG_DIR/backend.log"
log " 模拟器日志   : $LOG_DIR/simulator.log"
log " 停止服务     : kill \$(cat \"$RUN_DIR/backend.pid\") \$(cat \"$RUN_DIR/simulator.pid\")"
if [ -n "$CAM_PID" ]; then
  log " 摄像头中转   : PID $CAM_PID（日志 logs/camera.log）"
fi
log " 下一步       : 在 Ubuntu VM 运行 ./vm-simulator.sh http://$HOST_IP:$PORT"
log "=================================================="
