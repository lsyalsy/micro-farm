#!/usr/bin/env bash
# 视频链路 + 推流鉴权自测（沙箱/本地可跑）：
#   本地 MediaMTX 使用 tests/mediamtx.auth.test.yml（开启鉴权，测试账号 edge-publisher，
#   密码含 @#&=! 特殊字符，路径规则限制为 cam/<名称>；均为虚构测试值）
#   fake_mjpeg.py（模拟 Windows 8200 MJPEG）-> video/push_camera.sh（FFmpeg 转码）-> 本地 MediaMTX -> RTSP/HLS 校验
#
# 验证点：
#   1) 鉴权生效：无凭据 / 错密码 / 正确凭据但越权路径 均被 401 拒绝
#   2) push_camera.sh 能用 PUBLISH_USER/PUBLISH_PASS/STREAM_PATH/RTSP_BASE_URL 自动拼接并 URL 编码密码，
#      日志脱敏不泄露明文密码
#   3) 摄像头源未启动时脚本自动重试，源启动后推流到 cam/cam1 成功
#   4) RTSP 流为 H.264 640x480，约 8fps，码率受限
#   5) HLS /cam/cam1/index.m3u8（8888）可访问并产出切片
#   6) 杀掉 MJPEG 源再恢复，脚本自动重连恢复推流
#   7) 整体设置 RTSP_URL 可覆盖拼接结果（推流到另一路径 cam/cam2）
#
# 用法：
#   MEDIAMTX_BIN=/path/to/mediamtx bash tests/e2e_video_test.sh
set -uo pipefail

KIT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
MEDIAMTX_BIN="${MEDIAMTX_BIN:-mediamtx}"
FFMPEG_BIN="${FFMPEG_BIN:-ffmpeg}"
FFPROBE_BIN="${FFPROBE_BIN:-ffprobe}"
PY="${PY:-python3}"
SRC_PORT="${SRC_PORT:-18200}"
TEST_USER="edge-publisher"
TEST_PASS='Test-Pass@#&=!2026'
STREAM_PATH="cam/cam1"
RTSP_BASE_URL="rtsp://127.0.0.1:8554"
RTSP_READ_URL="${RTSP_BASE_URL}/${STREAM_PATH}"
HLS_URL="http://127.0.0.1:8888/${STREAM_PATH}/index.m3u8"
AUTH_CONF="$KIT_DIR/tests/mediamtx.auth.test.yml"

if ! command -v "$MEDIAMTX_BIN" >/dev/null 2>&1 && [ ! -x "$MEDIAMTX_BIN" ]; then
  echo "SKIP: 找不到 MediaMTX（MEDIAMTX_BIN=$MEDIAMTX_BIN）" >&2
  exit 2
fi
for bin in "$FFMPEG_BIN" "$FFPROBE_BIN" "$PY"; do
  command -v "$bin" >/dev/null 2>&1 || { echo "SKIP: 找不到 $bin" >&2; exit 2; }
done

WORK="$(mktemp -d /tmp/edgekit-video-test.XXXXXX)"
PIDS=()
cleanup() {
  for pid in "${PIDS[@]:-}"; do
    kill "$pid" 2>/dev/null || true
  done
  sleep 0.3
  for pid in "${PIDS[@]:-}"; do
    kill -9 "$pid" 2>/dev/null || true
  done
  rm -rf "$WORK"
}
trap cleanup EXIT

FAILS=0
pass() { echo "  [PASS] $*"; }
fail() { echo "  [FAIL] $*"; FAILS=$((FAILS + 1)); }

wait_rtsp() { # wait_rtsp <超时秒> [rtsp_url]
  local timeout="$1"
  local url="${2:-$RTSP_READ_URL}"
  local deadline=$(( $(date +%s) + timeout ))
  while [ "$(date +%s)" -lt "$deadline" ]; do
    if "$FFPROBE_BIN" -v error -rtsp_transport tcp -select_streams v:0 \
         -show_entries stream=codec_name -of csv=p=0 "$url" 2>/dev/null | grep -q h264; then
      return 0
    fi
    sleep 1
  done
  return 1
}

try_push() { # try_push <rtsp_url> [out_log]；返回 ffmpeg 退出码
  local url="$1"
  local out="${2:-$WORK/try.log}"
  timeout 12 "$FFMPEG_BIN" -hide_banner -loglevel error -nostdin -re \
    -f lavfi -i "testsrc2=size=160x120:rate=4" -t 1 \
    -c:v libx264 -preset ultrafast -pix_fmt yuv420p \
    -f rtsp -rtsp_transport tcp "$url" > "$out" 2>&1
  echo $?
}

ENC_PASS="$("$PY" -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' "$TEST_PASS")"

echo "== 1. 启动本地 MediaMTX（tests/mediamtx.auth.test.yml：开启鉴权，RTSP 8554 / HLS 8888）"
"$MEDIAMTX_BIN" "$AUTH_CONF" > "$WORK/mediamtx.log" 2>&1 &
PIDS+=($!)
sleep 1.5
if ss -ltn 2>/dev/null | grep -q ':8554 '; then pass "MediaMTX 监听 8554"; else fail "MediaMTX 未监听 8554"; cat "$WORK/mediamtx.log"; fi

echo "== 1b. 鉴权负向验证（本地测试账号，非真实凭据）"
RC="$(try_push "rtsp://127.0.0.1:8554/${STREAM_PATH}")"
if [ "$RC" != "0" ] && grep -q '401' "$WORK/try.log"; then pass "无凭据推流被 401 拒绝"; else fail "无凭据推流未被拒绝（rc=$RC）"; fi
RC="$(try_push "rtsp://${TEST_USER}:wrong-password@127.0.0.1:8554/${STREAM_PATH}")"
if [ "$RC" != "0" ] && grep -q '401' "$WORK/try.log"; then pass "错误密码推流被 401 拒绝"; else fail "错误密码推流未被拒绝（rc=$RC）"; fi
RC="$(try_push "rtsp://${TEST_USER}:${ENC_PASS}@127.0.0.1:8554/other/cam1")"
if [ "$RC" != "0" ] && grep -q '401' "$WORK/try.log"; then pass "正确凭据但路径不在 cam/<名称> 规则内被 401 拒绝"; else fail "越权路径未被拒绝（rc=$RC）"; fi

echo "== 2. 先启动推流脚本（摄像头源尚未启动），验证失败自动重试 + 凭据拼接/脱敏"
INPUT_URL="http://127.0.0.1:${SRC_PORT}/stream?c=1" \
RTSP_BASE_URL="$RTSP_BASE_URL" STREAM_PATH="$STREAM_PATH" \
PUBLISH_USER="$TEST_USER" PUBLISH_PASS="$TEST_PASS" \
RECONNECT_DELAY=1 LOGLEVEL=warning \
  bash "$KIT_DIR/video/push_camera.sh" > "$WORK/push.log" 2>&1 &
PUSH_PID=$!
PIDS+=("$PUSH_PID")
sleep 3.5
if grep -q "FFmpeg 已退出" "$WORK/push.log"; then
  pass "摄像头未就绪时脚本自动重试"
else
  fail "未观察到摄像头不可用时的重试日志"
fi
if grep -q '输出=rtsp://\*\*\*@127.0.0.1:8554/cam/cam1' "$WORK/push.log"; then
  pass "URL 自动拼接到 cam/cam1，且日志对凭据脱敏（rtsp://***@...）"
else
  fail "推流日志中的地址/脱敏不符合预期"; head -3 "$WORK/push.log"
fi
if grep -qF "$TEST_PASS" "$WORK/push.log"; then
  fail "推流日志泄露了明文密码"
else
  pass "推流日志中不含明文密码"
fi

echo "== 3. 启动模拟 MJPEG 摄像头源（640x360@5fps，模拟 Windows 8200）"
"$PY" "$KIT_DIR/tests/fake_mjpeg.py" --listen "$SRC_PORT" --fps 5 --width 640 --height 360 > "$WORK/mjpeg.log" 2>&1 &
SRC_PID=$!
PIDS+=("$SRC_PID")
if wait_rtsp 25; then pass "凭据鉴权推流成功（cam/cam1）并可匿名拉流"; else fail "25 秒内未在 RTSP 上看到 cam/cam1 的 H.264 流"; fi

echo "== 4. 校验编码/分辨率/帧率/码率"
STREAM_JSON="$("$FFPROBE_BIN" -v error -rtsp_transport tcp -select_streams v:0 \
  -show_entries stream=codec_name,profile,width,height,avg_frame_rate,pix_fmt -of json "$RTSP_READ_URL" 2>/dev/null || true)"
echo "$STREAM_JSON" | sed 's/^/    /'
echo "$STREAM_JSON" | grep -q '"codec_name": "h264"' && pass "编码 H.264" || fail "编码不是 H.264"
echo "$STREAM_JSON" | grep -q '"width": 640' && pass "宽度 640" || fail "宽度不是 640"
echo "$STREAM_JSON" | grep -q '"height": 480' && pass "高度 480" || fail "高度不是 480"

# 录制 4 秒统计实际帧数与码率
"$FFMPEG_BIN" -hide_banner -loglevel info -rtsp_transport tcp -i "$RTSP_READ_URL" \
  -t 4 -map 0:v:0 -c copy -f mpegts "$WORK/capture.ts" > "$WORK/record.log" 2>&1 || true
FRAMES="$(grep -oE 'frame=[ ]*[0-9]+' "$WORK/record.log" | tail -1 | grep -oE '[0-9]+' || echo 0)"
SIZE="$(stat -c %s "$WORK/capture.ts" 2>/dev/null || echo 0)"
KBPS=$(( SIZE * 8 / 4 / 1000 ))
echo "    4 秒录制：frames=$FRAMES size=${SIZE}B 实际码率≈${KBPS}kbps"
if [ "$FRAMES" -ge 24 ] && [ "$FRAMES" -le 40 ]; then pass "帧率约 8fps（4 秒 ${FRAMES} 帧）"; else fail "帧率偏离 8fps（4 秒 ${FRAMES} 帧）"; fi
if [ "$KBPS" -ge 150 ] && [ "$KBPS" -le 700 ]; then pass "码率受限（≈${KBPS}kbps，上限 450k + 封装开销）"; else fail "码率异常（≈${KBPS}kbps）"; fi

echo "== 5. 校验 HLS（8888，路径 /cam/cam1/）"
# 注意：MediaMTX v1.22 首次访问 index.m3u8 会 302 到 ?cookieCheck=1，需跟随跳转（-L）
HLS_BODY="$(curl -sS -L -m 8 -H 'Origin: http://8.210.39.250' -D "$WORK/hls_headers.txt" "$HLS_URL" 2>/dev/null || true)"
echo "$HLS_BODY" | head -12 | sed 's/^/    /'
if echo "$HLS_BODY" | grep -q '#EXTM3U'; then pass "HLS 主播放列表可访问（cam/cam1，跟随 302 cookieCheck 跳转）"; else fail "HLS 播放列表不可用"; fi
if grep -qi '^access-control-allow-origin:' "$WORK/hls_headers.txt"; then pass "HLS 响应带 CORS 头（支持大屏跨端口拉流）"; else fail "HLS 响应缺少 Access-Control-Allow-Origin"; fi
LEVEL2="$(echo "$HLS_BODY" | grep -v '^#' | grep -m1 . | tr -d '\r' || true)"
HLS_BASE="$(dirname "$HLS_URL")"
if [ -n "$LEVEL2" ]; then
  MEDIA_BODY="$(curl -sS -m 8 "${HLS_BASE%/}/${LEVEL2}" 2>/dev/null || true)"
  echo "$MEDIA_BODY" | head -14 | sed 's/^/    /'
  if echo "$MEDIA_BODY" | grep -qE '\.(ts|mp4)'; then pass "媒体播放列表包含切片（LL-HLS fMP4 / TS）"; else fail "媒体播放列表无切片"; fi
  if echo "$MEDIA_BODY" | grep -qE '^#EXT-X-(PART|PRELOAD-HINT)'; then pass "媒体播放列表包含 LL-HLS PART/PRELOAD-HINT"; else fail "媒体播放列表缺少 LL-HLS PART 标记"; fi
  SEG="$(echo "$MEDIA_BODY" | grep -v '^#' | grep -m1 -E '\.(ts|mp4)' | tr -d '\r' || true)"
  if [ -n "$SEG" ]; then
    SEG_CODE="$(curl -sS -m 8 -o "$WORK/seg.bin" -w '%{http_code}' "${HLS_BASE%/}/${SEG}" 2>/dev/null || echo 000)"
    SEG_SIZE="$(stat -c %s "$WORK/seg.bin" 2>/dev/null || echo 0)"
    if [ "$SEG_CODE" = "200" ] && [ "$SEG_SIZE" -gt 1000 ]; then pass "HLS 切片可下载（${SEG_SIZE}B）"; else fail "HLS 切片下载异常（HTTP $SEG_CODE, ${SEG_SIZE}B）"; fi
  else
    fail "媒体播放列表未解析出切片地址"
  fi
else
  fail "主播放列表未解析出子播放列表地址"
fi

echo "== 6. 断流自动重连：杀掉 MJPEG 源，再恢复"
kill "$SRC_PID" 2>/dev/null || true
sleep 4
START_LINES_BEFORE="$(grep -c 'FFmpeg 已退出' "$WORK/push.log" || true)"
"$PY" "$KIT_DIR/tests/fake_mjpeg.py" --listen "$SRC_PORT" --fps 5 --width 640 --height 360 >> "$WORK/mjpeg.log" 2>&1 &
SRC_PID=$!
PIDS+=("$SRC_PID")
if wait_rtsp 25; then pass "摄像头源恢复后 cam/cam1 推流自动恢复"; else fail "摄像头源恢复后 25 秒内未恢复推流"; fi
if [ "$(grep -c 'FFmpeg 已退出' "$WORK/push.log" || true)" -gt "$START_LINES_BEFORE" ]; then
  pass "断流后 FFmpeg 退出并由脚本自动重启"
else
  fail "未观察到断流后的脚本重启日志"
fi

echo "== 7. 整体覆盖 RTSP_URL（推流到 cam/cam2，不再读取 PUBLISH_* 拼接）"
kill "$PUSH_PID" 2>/dev/null || true
sleep 1
INPUT_URL="http://127.0.0.1:${SRC_PORT}/stream?c=1" \
RTSP_URL="rtsp://${TEST_USER}:${ENC_PASS}@127.0.0.1:8554/cam/cam2" \
STREAM_PATH="cam/should-not-be-used" PUBLISH_USER="wrong-user" PUBLISH_PASS="" \
RECONNECT_DELAY=1 LOGLEVEL=warning \
  bash "$KIT_DIR/video/push_camera.sh" > "$WORK/push_override.log" 2>&1 &
PUSH2_PID=$!
PIDS+=("$PUSH2_PID")
if wait_rtsp 20 "rtsp://127.0.0.1:8554/cam/cam2"; then pass "RTSP_URL 整体覆盖生效（推流到 cam/cam2）"; else fail "RTSP_URL 整体覆盖未生效"; fi
if grep -q '输出=rtsp://\*\*\*@127.0.0.1:8554/cam/cam2' "$WORK/push_override.log" && ! grep -qF "$TEST_PASS" "$WORK/push_override.log"; then
  pass "覆盖模式日志同样脱敏且不泄露密码"
else
  fail "覆盖模式日志脱敏异常"; head -3 "$WORK/push_override.log"
fi

echo
echo "---- push.log 摘要（前 4 行，已脱敏） ----"
head -4 "$WORK/push.log" | sed 's/^/    /'
echo "---- mediamtx.log 摘要 ----"
grep -E 'publishing|failed to authenticate|closed|destroyed|ERR' "$WORK/mediamtx.log" | tail -12 | sed 's/^/    /' || true
echo
if [ "$FAILS" -eq 0 ]; then
  echo "VIDEO E2E (auth): ALL PASS"
  exit 0
else
  echo "VIDEO E2E (auth): $FAILS FAILURE(S)"
  exit 1
fi
