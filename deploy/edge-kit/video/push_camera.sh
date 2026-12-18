#!/usr/bin/env bash
# micro-farm 视频边缘推流（Ubuntu VM）
#   拉取 Windows 摄像头服务的 MJPEG 流 -> 转 H.264 (640x480, ~8fps, 低码率) -> 推 RTSP 到香港 MediaMTX
# 断流 / 推流失败时 FFmpeg 退出，本脚本按 RECONNECT_DELAY 秒自动重启重连。
#
# 推流目标（香港服务器 MediaMTX 已启用鉴权：账号 edge-publisher，路径规则 cam/<摄像头名>）：
#   USB 直播（默认 PUSH_ROLE=usb）：Windows 8200 -> 云端 cam/cam1
#   视频中枢（PUSH_ROLE=hub）    ：Windows 8210 -> 云端 cam/cam2
#   默认最终地址 = rtsp://<PUBLISH_USER>:<PUBLISH_PASS>@8.210.39.250:8554/<STREAM_PATH>
#   - PUBLISH_USER / PUBLISH_PASS：从服务器 /etc/mediamtx/credentials.env 获取，
#     只填写在 VM 本地 video/video.env（建议 chmod 600），不要提交仓库或写进日志。
#   - STREAM_PATH：USB 流路径，默认 cam/cam1（也可用 STREAM_NAME，规则 cam/<摄像头名称>）。
#   - HUB_WIN_PORT / HUB_STREAM_PATH / HUB_INPUT_URL / HUB_RTSP_URL：hub 角色独立覆盖。
#   - RTSP_BASE_URL：默认 rtsp://8.210.39.250:8554，脚本自动拼接账号密码与流路径（密码自动 URL 编码）。
#   - RTSP_URL：USB 角色整体覆盖最终地址（hub 角色用 HUB_RTSP_URL）。
#
# 看门狗：WATCHDOG_TIMEOUT（默认 20 秒）内无新帧或发送队列卡死时终止并重启 FFmpeg。
#
# 用法：
#   ./push_camera.sh                       # 读取同目录 video.env（若存在）
#   VIDEO_ENV=/path/to/video.env ./push_camera.sh
#   WIN_HOST=192.168.43.105 ./push_camera.sh
#   WIN_HOST=192.168.43.105 STREAM_PATH=cam/cam2 ./push_camera.sh
#   PUSH_ROLE=hub ./push_camera.sh         # 视频中枢：8210 -> cam/cam2
#   INPUT_URL=http://192.168.43.105:8200/stream?c=1 RTSP_URL=rtsp://127.0.0.1:8554/cam/cam1 ./push_camera.sh
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
ENV_FILE="${VIDEO_ENV:-$SCRIPT_DIR/video.env}"
if [ -f "$ENV_FILE" ]; then
  # shellcheck disable=SC1090
  . "$ENV_FILE"
fi

PUSH_ROLE="${PUSH_ROLE:-usb}"
FFMPEG="${FFMPEG:-ffmpeg}"
WIN_HOST="${WIN_HOST:-192.168.43.100}"
if [ "$PUSH_ROLE" = "hub" ]; then
  # 双路视频：hub 角色默认拉 8210 指派画面并推 cam/cam2；不继承 USB 的 INPUT_URL/STREAM_PATH/RTSP_URL
  WIN_PORT="${HUB_WIN_PORT:-8210}"
  INPUT_URL="${HUB_INPUT_URL:-http://${WIN_HOST}:${WIN_PORT}/stream?c=1}"
  STREAM_PATH="${HUB_STREAM_PATH:-cam/cam2}"
  RTSP_URL="${HUB_RTSP_URL:-}"
else
  WIN_PORT="${WIN_PORT:-8200}"
  INPUT_URL="${INPUT_URL:-http://${WIN_HOST}:${WIN_PORT}/stream?c=1}"
  STREAM_PATH="${STREAM_PATH:-${STREAM_NAME:-cam/cam1}}"
fi

# 推流目标参数
PUBLISH_USER="${PUBLISH_USER:-}"
PUBLISH_PASS="${PUBLISH_PASS:-}"
RTSP_BASE_URL="${RTSP_BASE_URL:-rtsp://8.210.39.250:8554}"

# 视频参数：640x480、8fps、H.264 Baseline、约 350kbps（热点上行有限时优先保稳）
FPS="${FPS:-8}"
WIDTH="${WIDTH:-640}"
HEIGHT="${HEIGHT:-480}"
BITRATE="${BITRATE:-350k}"
MAXRATE="${MAXRATE:-450k}"
BUFSIZE="${BUFSIZE:-700k}"
GOP="${GOP:-16}"            # 关键帧间隔：8fps 下 16 帧 = 2 秒，利于 HLS 切片与快速起播
PRESET="${PRESET:-veryfast}"
RECONNECT_DELAY="${RECONNECT_DELAY:-3}"
LOGLEVEL="${LOGLEVEL:-warning}"
WATCHDOG_TIMEOUT="${WATCHDOG_TIMEOUT:-20}"
WATCHDOG_POLL="${WATCHDOG_POLL:-1}"

log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] [video] $*"; }

# 日志脱敏：把任意位置 URL 中的 user:pass@ 或 user@ 替换为 ***@，避免密码进入终端日志/文件
sanitize_text() {
  sed -E 's#([a-zA-Z][a-zA-Z0-9+.-]*://)[^/@[:space:]]+@#\1***@#g'
}

mask_url() {
  printf '%s' "$1" | sanitize_text
}

# 由 RTSP_BASE_URL + STREAM_PATH + PUBLISH_USER/PUBLISH_PASS 拼接最终推流地址。
# 用户名/密码中的 @ # & = ! 等字符做百分号编码（FFmpeg 会自动解码）。
build_rtsp_url() {
  if ! command -v python3 >/dev/null 2>&1; then
    echo "[错误] 拼接/编码 RTSP 地址需要 python3（VM 运行网关也需要它）；也可直接设置完整 RTSP_URL" >&2
    exit 1
  fi
  python3 - "$RTSP_BASE_URL" "$STREAM_PATH" "$PUBLISH_USER" "$PUBLISH_PASS" <<'PY'
import sys
from urllib.parse import quote, urlsplit, urlunsplit

base, stream, user, password = sys.argv[1:5]
stream = stream.strip("/")
if not stream:
    raise SystemExit("STREAM_PATH 不能为空（默认 cam/cam1）")
parts = urlsplit(base)
if parts.scheme not in ("rtsp", "rtsps") or not parts.hostname:
    raise SystemExit(f"RTSP_BASE_URL 无效: {base!r}（应形如 rtsp://8.210.39.250:8554）")
host = parts.hostname
if ":" in host and not host.startswith("["):
    host = f"[{host}]"
netloc = host + (f":{parts.port}" if parts.port else "")
if user:
    netloc = f"{quote(user, safe='')}:{quote(password, safe='')}@{netloc}"
path = parts.path.rstrip("/") + "/" + stream
print(urlunsplit((parts.scheme, netloc, path or "/", parts.query, "")))
PY
}

if [ -n "${RTSP_URL:-}" ]; then
  # 整体覆盖：不再拼接、不再编码
  RTSP_EFFECTIVE="$RTSP_URL"
else
  if [ -n "$PUBLISH_USER" ] && [ -z "$PUBLISH_PASS" ]; then
    echo "[错误] 已设置 PUBLISH_USER=$PUBLISH_USER 但 PUBLISH_PASS 为空。" >&2
    echo "       请从香港服务器 /etc/mediamtx/credentials.env 获取凭据，只填入 VM 本地 video/video.env（不要提交仓库）。" >&2
    exit 1
  fi
  RTSP_EFFECTIVE="$(build_rtsp_url)"
fi

if ! command -v "$FFMPEG" >/dev/null 2>&1; then
  echo "[错误] 找不到 ffmpeg，请先安装：sudo apt-get update && sudo apt-get install -y ffmpeg" >&2
  exit 1
fi

RUNNING=1
CHILD_PID=""
WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/microfarm-push.XXXXXX")"
RUN_SEQ=0

cleanup() {
  RUNNING=0
  if [ -n "$CHILD_PID" ] && kill -0 "$CHILD_PID" 2>/dev/null; then
    kill -INT "$CHILD_PID" 2>/dev/null || true
    for _ in 1 2 3 4 5 6 7 8 9 10; do
      kill -0 "$CHILD_PID" 2>/dev/null || break
      sleep 0.2
    done
    kill -KILL "$CHILD_PID" 2>/dev/null || true
  fi
  if [ -n "${WORK_DIR:-}" ] && [ -d "$WORK_DIR" ]; then
    rm -rf "$WORK_DIR"
  fi
}
trap cleanup EXIT INT TERM

# 输出 FFmpeg 新增日志（统一脱敏，绝不输出凭据）
flush_ffmpeg_log() {
  local log_file="$1" offset="$2" size
  [ -s "$log_file" ] || { printf '%s' "$offset"; return; }
  size="$(wc -c < "$log_file" | tr -d ' ')"
  if [ "$size" -gt "$offset" ]; then
    tail -c +$((offset + 1)) "$log_file" | sanitize_text >&2
  fi
  printf '%s' "$size"
}

log "启动（角色=${PUSH_ROLE}）：输入=$(mask_url "$INPUT_URL")"
log "输出=$(mask_url "$RTSP_EFFECTIVE") ${WIDTH}x${HEIGHT} ${FPS}fps ${BITRATE} H.264/${PRESET}，断流 ${RECONNECT_DELAY}s 后重连，看门狗 ${WATCHDOG_TIMEOUT}s"
if [ -z "${RTSP_URL:-}" ] && [ -z "$PUBLISH_USER" ]; then
  log "警告：未设置 PUBLISH_USER/PUBLISH_PASS；若服务器启用鉴权将收到 401（凭据见服务器 /etc/mediamtx/credentials.env）"
fi

while [ "$RUNNING" -eq 1 ]; do
  RUN_SEQ=$((RUN_SEQ + 1))
  PROGRESS_FILE="$WORK_DIR/progress.$RUN_SEQ"
  FF_LOG="$WORK_DIR/ffmpeg.$RUN_SEQ.log"
  : > "$PROGRESS_FILE"
  : > "$FF_LOG"

  "$FFMPEG" -hide_banner -loglevel "$LOGLEVEL" -nostdin -nostats \
    -progress pipe:1 \
    -rw_timeout 15000000 \
    -reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 3 \
    -fflags +genpts -use_wallclock_as_timestamps 1 \
    -f mpjpeg -i "$INPUT_URL" \
    -an -sn -dn \
    -vf "fps=${FPS},scale=${WIDTH}:${HEIGHT}:force_original_aspect_ratio=decrease,scale=trunc(iw/2)*2:trunc(ih/2)*2,setsar=1,pad=${WIDTH}:${HEIGHT}:(ow-iw)/2:(oh-ih)/2:color=black,format=yuv420p" \
    -c:v libx264 -preset "$PRESET" -tune zerolatency \
    -profile:v baseline -level 3.1 -pix_fmt yuv420p \
    -b:v "$BITRATE" -maxrate "$MAXRATE" -bufsize "$BUFSIZE" \
    -g "$GOP" -keyint_min "$GOP" -sc_threshold 0 \
    -f rtsp -rtsp_transport tcp "$RTSP_EFFECTIVE" \
    1>"$PROGRESS_FILE" 2>"$FF_LOG" &
  CHILD_PID=$!

  LOG_OFFSET=0
  LAST_SIG=""
  LAST_CHANGE="$(date +%s)"
  WATCHDOG_TRIGGERED=0
  while kill -0 "$CHILD_PID" 2>/dev/null; do
    sleep "$WATCHDOG_POLL" &
    wait $! 2>/dev/null || true
    LOG_OFFSET="$(flush_ffmpeg_log "$FF_LOG" "$LOG_OFFSET")"
    kill -0 "$CHILD_PID" 2>/dev/null || break
    SIG="$(tail -c 4096 "$PROGRESS_FILE" 2>/dev/null \
      | grep -E '^(frame|out_time_us|out_time_ms|total_size|progress)=' \
      | tail -n 6 | tr '\n' ' ')"
    NOW="$(date +%s)"
    if [ -n "$SIG" ] && [ "$SIG" != "$LAST_SIG" ]; then
      LAST_SIG="$SIG"
      LAST_CHANGE="$NOW"
    fi
    if [ $((NOW - LAST_CHANGE)) -ge "$WATCHDOG_TIMEOUT" ]; then
      log "看门狗触发：${WATCHDOG_TIMEOUT}s 内无新帧或发送队列卡死，终止 FFmpeg 并重启"
      WATCHDOG_TRIGGERED=1
      kill -TERM "$CHILD_PID" 2>/dev/null || true
      for _ in 1 2 3 4 5 6 7 8 9 10; do
        kill -0 "$CHILD_PID" 2>/dev/null || break
        sleep 0.2
      done
      kill -KILL "$CHILD_PID" 2>/dev/null || true
      break
    fi
  done
  LOG_OFFSET="$(flush_ffmpeg_log "$FF_LOG" "$LOG_OFFSET")"

  set +e
  wait "$CHILD_PID" 2>/dev/null
  RC=$?
  set -e
  CHILD_PID=""

  [ "$RUNNING" -eq 1 ] || break
  if [ "$WATCHDOG_TRIGGERED" -eq 1 ]; then
    log "FFmpeg 已被看门狗终止（rc=$RC），${RECONNECT_DELAY}s 后重启…"
  else
    log "FFmpeg 已退出（rc=$RC），${RECONNECT_DELAY}s 后重连…"
  fi
  sleep "$RECONNECT_DELAY" &
  wait $! 2>/dev/null || true
done

log "已停止"
