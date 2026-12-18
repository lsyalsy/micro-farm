# 微农云智本地全链路 Runbook

> 目标：在本地用 **Windows 模拟器 + USB 摄像头（MJPEG 8200）** 接入 **同局域网/手机热点的 Ubuntu VM**（边缘网关 + RTSP 推流），把数据送到 **云端生产 80 端口**，视频经 MediaMTX 8554 转 **HLS `/hls/cam/cam1/index.m3u8`**，最终在云端大屏 `/screen` 播放。

```text
Windows（模拟器 + USB 摄像头 MJPEG :8200）
        │ 同一局域网 / 手机热点
        ▼
Ubuntu VM
  ├─ gateway.py :8080（SQLite 队列，上游 http://8.210.39.250）
  └─ push_camera.sh（拉 Windows :8200 MJPEG → H.264 → RTSP 推 8.210.39.250:8554/cam/cam1）
        │ 设备主动出站（无需公网 IP / 入站映射；FRP 已废弃）
        ▼
云端生产 ECS（8.210.39.250）
  nginx :80 → Flask :8000，`/hls/` → MediaMTX 127.0.0.1:8888
  MediaMTX :8554 鉴权推流 → HLS 127.0.0.1:8888 → 同源 `/hls/cam/cam1/index.m3u8`
  大屏 `/screen` → HLS 卡片（hls-cam.js）
```

## 0. 前提与端口清单

| 位置 | 端口/路径 | 用途 | 对外要求 |
|---|---|---|---|
| Windows | TCP 8200 | USB 摄像头 MJPEG `/stream`、`/capture`、`/health` | 仅局域网/热点网段入站 |
| Windows | TCP 8300 | 模拟器本地控制面板 | 仅 Windows 本机 |
| Ubuntu VM | TCP 8080 | 边缘网关（模拟器数据入口） | 仅局域网/热点网段入站 |
| Ubuntu VM | 出站 TCP 80/8554 | 访问云端与推流 | 仅出站 |
| 云端 ECS | TCP 80 | 生产 nginx（页面、API、`/hls/`） | 公网已开放 |
| 云端 ECS | TCP 8554 | MediaMTX RTSP（需发布鉴权） | 公网已开放 |
| 云端 ECS | 127.0.0.1:8888 | MediaMTX HLS（仅本机） | 不对公网开放 |
| 云端 ECS | 127.0.0.1:9997 | MediaMTX API（仅本机） | 仅供服务器内排障 |

安全约定：

- 发布凭据只从云端 `/etc/mediamtx/credentials.env` 获取，只填写到 VM 本地 `video/video.env`（`chmod 600`，已被 `.gitignore` 排除）。
- 不要把 `PUBLISH_PASS`、WiFi 密码、Token 写进仓库、README、聊天记录或日志。
- 不改云端 `/etc/mediamtx/mediamtx.yml`、不改 nginx、不改安全组；本 Runbook 只使用已部署好的生产 HLS。

---

## 1. 云端前置检查与停止合成测试流

先登录云端 ECS（或通过管理员 Workbench/SSH）确认服务正常，并停掉之前验收用的合成测试流。

```bash
# 在云端 ECS 上执行
systemctl is-active microfarm nginx mediamtx
ss -lntp | grep -E ':(80|8554|8888|8000)\b'
# 期望看到 127.0.0.1:8888 由 mediamtx 监听
```

**真实 USB 推流前必须停掉服务器合成测试流**（否则会占用 `cam/cam1` 发布路径，或把测试画面推给大屏）：

```bash
# 在云端 ECS 上执行
sudo /opt/microfarm-lab/tools/publisher_ctl.sh stop
# 或仅查看状态
/opt/microfarm-lab/tools/publisher_ctl.sh status
```

确认测试流已退出、发布路径空闲：

```bash
curl -sS http://127.0.0.1:9997/v3/paths/list
# 期望 items 为空（itemCount=0），或至少没有 cam/cam1 的在线发布者
```

若云端还没有启动 HLS，请先完成生产 HLS 配置与 nginx `/hls/` 反代（不在本 Runbook 范围内）；可用下面的只读干跑确认：

```bash
curl -sSL -o /dev/null -w '%{http_code}\n' http://127.0.0.1/hls/cam/cam1/index.m3u8
# 无推流时通常为 404（no stream is available），说明 nginx→8888 链路已通
```

---

## 2. Windows 侧：USB 摄像头 MJPEG + 模拟器

### 2.1 准备环境与代码

1. 确保 Windows 已安装 Python（演示环境为 Conda 的 `microfarm_env`），并安装依赖：

```powershell
# 在项目根目录
python -m pip install -r app\requirements.txt
# 确认 USB 采集需要 OpenCV（requirements 已含 opencv-python-headless；若无法使用 DirectShow 可改装 opencv-python）
python -c "import cv2; print(cv2.__version__)"
```

2. 更新仓库到本次联调分支（与云端一致）：

```powershell
cd D:\path\to\micro-farm
git fetch origin
git checkout feat/simulator-optimization
git pull --ff-only origin feat/simulator-optimization
```

3. USB 摄像头插到 Windows 的 USB 口；关闭可能抢占摄像头的程序（相机、Teams、腾讯会议等）。
   Windows 设置 → 隐私和安全性 → 相机，确认允许桌面应用访问相机。

### 2.2 选择正确的摄像头编号

本仓库模拟器自带的 `camera_service.py --source video` 只播放本地视频文件；要接 **真实 USB 摄像头**，使用本 Runbook 附录 A 的 `usb_mjpeg_8200.py`（保存到 Windows 本地，例如 `D:\micro-farm-local\usb_mjpeg_8200.py`，不要提交仓库）。

先列出可用摄像头编号（0 开始）：

```powershell
python D:\micro-farm-local\usb_mjpeg_8200.py --list
```

输出示例：

```text
[0] 640x480 可用
[1] 打不开
```

- 只有一个外接 USB 摄像头时，通常是 `0`；笔记本自带摄像头可能占用 `0`，USB 外接可能就是 `1`。
- 若编号不确定：拔掉 USB → 运行 `--list` 记录列表 → 插回 → 再运行 `--list`，新增或变化的编号就是 USB 摄像头。
- 选好编号后启动 MJPEG 服务（对应端口 8200）：

```powershell
python D:\micro-farm-local\usb_mjpeg_8200.py --camera 0 --port 8200
```

本地自检（另开一个 PowerShell）：

```powershell
curl.exe http://127.0.0.1:8200/health
# 期望输出 ok
curl.exe -o usb-test.jpg http://127.0.0.1:8200/capture
# 期望生成非空 JPEG，可用看图软件打开
# 浏览器打开 http://127.0.0.1:8200/stream 应看到实时画面
```

### 2.3 Windows 防火墙放行 8200（让 VM 能拉流）

以管理员身份打开 PowerShell：

```powershell
New-NetFirewallRule -DisplayName "microfarm-usb-8200" `
  -Direction Inbound -Protocol TCP -LocalPort 8200 `
  -RemoteAddress LocalSubnet -Action Allow -Profile Private
```

- 规则只允许本地子网（同一热点/局域网）访问 8200。
- 不需要把 8200/8300 映射到公网。
- 如果热点网络被 Windows 识别为“公用网络”，把网络配置为“专用网络”，或临时把 `-Profile Private` 改为 `-Profile Any` 并在验收后收紧。
- 查询本机热点/局域网 IPv4：

```powershell
ipconfig
# 记录热点/局域网网卡的 IPv4，例如 192.168.43.100 或 172.20.10.5
```

### 2.4 启动模拟器并指向 VM 网关

Windows 模拟器只负责心跳与遥测；**必须加 `--no-video`**，避免模拟器自带的本地视频服务占用 8200 端口（8200 由 USB MJPEG 服务占用）。

```powershell
cd D:\path\to\micro-farm\simulator
$env:SERVER_URL = "http://<VM_IP>:8080"     # 替换为 Ubuntu VM 的局域网/热点 IP
python computer_simulator.py --url $env:SERVER_URL --no-video --no-backfill
```

- 控制面板：`http://127.0.0.1:8300`
- 期望日志：`Computer微农园 配置驱动模拟器 -> http://<VM_IP>:8080`，随后持续出现 `[上报] seq=...`
- FRP 已废弃，不要用旧方式启动 frp；本链路不需要 frp。
- 若只想验证一轮上报，加 `--once`；正式演示保持前台运行即可。
- 确认 Windows 能访问 VM 网关：

```powershell
curl.exe http://<VM_IP>:8080/health
```

---

## 3. Ubuntu VM 侧：边缘网关 + 摄像头推流

VM 网络建议使用 **桥接模式** 或与 Windows 连接同一个手机热点（同一网段）；VM 需能出站访问 `8.210.39.250` 的 TCP 80 与 8554。

### 3.1 基础检查

```bash
ip -4 addr show
ip route get 8.210.39.250
ping -c 2 <WIN_HOST>              # Windows 热点 IPv4
curl -sS -m 5 -o /dev/null -w 'cloud=%{http_code}\n' http://8.210.39.250/healthz
timeout 3 bash -c '</dev/tcp/8.210.39.250/8554' && echo 8554-OK || echo 8554-FAIL
```

### 3.2 获取 edge-kit

```bash
git clone --branch feat/simulator-optimization --single-branch \
  https://github.com/lsyalsy/micro-farm.git ~/micro-farm
cd ~/micro-farm/deploy/edge-kit
# 可选：复制为独立目录 ~/edge-kit；也可直接使用仓库内路径
```

安装依赖（网关本身仅标准库；推流需要 ffmpeg 与 python3）：

```bash
sudo apt-get update
sudo apt-get install -y ffmpeg python3
```

### 3.3 配置并启动边缘网关（8080）

编辑 `~/micro-farm/deploy/edge-kit/gateway/config.yaml`（或直接使用 systemd 环境变量覆盖）：

```yaml
listen:
  host: 0.0.0.0          # 让同一热点/局域网的 Windows 访问
  port: 8080

cloud:
  base_url: http://8.210.39.250
  timeout_sec: 5
  send_interval_sec: 0.02
  passthrough: true
  passthrough_timeout_sec: 4

retry:
  base_sec: 1
  max_sec: 30
  jitter: 0.1

storage:
  db_path: data/queue.db
```

前台试跑（可选）：

```bash
cd ~/micro-farm/deploy/edge-kit/gateway
./run_gateway.sh
# 另开终端
curl -sS http://127.0.0.1:8080/health
```

用 systemd 托管（推荐，`<vm_user>` 为普通用户，不能是 root）：

```bash
cd ~/micro-farm/deploy/edge-kit
sudo ./systemd/install_services.sh "$(pwd)" "$USER"
```

该脚本会：

- 写入 `/etc/systemd/system/microfarm-gateway.service` 与 `microfarm-pushcamera.service`
- 若 `video/video.env` 不存在则从 `video.env.example` 生成并 `chmod 600`
- 启动并设置开机自启：
  - `microfarm-gateway.service`：监听 `0.0.0.0:8080`，工作目录 `deploy/edge-kit/gateway`
  - `microfarm-pushcamera.service`：读取 `video/video.env`，运行 `video/push_camera.sh`

网关状态检查：

```bash
systemctl status microfarm-gateway --no-pager
journalctl -u microfarm-gateway -n 50 --no-pager
curl -sS http://127.0.0.1:8080/health
```

期望 `/health` 字段：

```json
{
  "status": "ok",
  "online": true,
  "queue": {"pending": 0, "delivered": 0, "failed": 0, "total": 0},
  "retry": {"reconnect_count": 0, "connect_failures": 0, "consecutive_failures": 0},
  "inbound": {"accepted": 0, "duplicates": 0, "rejected": 0},
  "last_error": null
}
```

Windows 模拟器启动后，`inbound.accepted` 与 `queue.delivered` 应持续增长，`pending` 保持 0 或短暂 1~3；云端大屏 `/api/screen/dashboard` 应变为 `fresh: true`。

VM 防火墙（若启用 ufw）：只对局域网/热点放行 8080：

```bash
sudo ufw allow from 192.168.0.0/16 to any port 8080 proto tcp   # 按实际热点网段调整，如 172.20.10.0/24
```

### 3.4 停止云端合成流并配置真实推流

1. 再次确认已停止云端合成测试流：

```bash
# 云端 ECS 上执行
sudo /opt/microfarm-lab/tools/publisher_ctl.sh stop
```

2. 从云端 `/etc/mediamtx/credentials.env` 获取发布凭据（仅管理员在云端终端查看；**不要复制到聊天/仓库/文档**）。其中包含 `PUBLISH_USER`、`PUBLISH_PASS` 等；只把对应值填入 VM 本地 `video/video.env`。

3. 在 VM 上准备 `video/video.env`（`chmod 600`）：

```bash
cd ~/micro-farm/deploy/edge-kit/video
cp video.env.example video.env
chmod 600 video.env
nano video.env
```

关键配置项（凭据只写占位说明，按云端凭据填入本机）：

```ini
# Windows USB MJPEG 服务（同一热点/局域网）
WIN_HOST=<Windows 热点/局域网 IPv4，例如 192.168.43.100>
WIN_PORT=8200
# 也可整体覆盖输入地址：
# INPUT_URL=http://<WIN_HOST>:8200/stream?c=1

# 发布凭据：从云端 /etc/mediamtx/credentials.env 获取后填入，不要提交或打印
PUBLISH_USER=<credentials.env 中的 PUBLISH_USER，通常 edge-publisher>
PUBLISH_PASS=<credentials.env 中的 PUBLISH_PASS>

# 流路径与推流地址
STREAM_PATH=cam/cam1
RTSP_BASE_URL=rtsp://8.210.39.250:8554

# 编码参数（640x480 / 8fps / H.264 Baseline / 约 350kbps）
FPS=8
WIDTH=640
HEIGHT=480
BITRATE=350k
MAXRATE=450k
BUFSIZE=700k
GOP=16
PRESET=veryfast
RECONNECT_DELAY=3
LOGLEVEL=warning
```

说明：
- `push_camera.sh` 会把 `PUBLISH_USER/PUBLISH_PASS` 与 `RTSP_BASE_URL/STREAM_PATH` 拼成 RTSP 地址，并自动对密码做 URL 编码；日志会脱敏为 `rtsp://***@...`。
- 不要手工拼未 URL 编码的 `rtsp://user:pass@...`；如用 `RTSP_URL` 整体覆盖，需自行编码且会忽略 `PUBLISH_*`。
- 凭据只留在 VM 本机 `video/video.env`，不要写进 `video.env.example`、README、群聊或日志。

4. 前台试跑推流（便于观察日志）：

```bash
cd ~/micro-farm/deploy/edge-kit/video
./push_camera.sh
```

期望日志：

```text
[video] 启动：输入=http://<WIN_HOST>:8200/stream?c=1
[video] 输出=rtsp://***@8.210.39.250:8554/cam/cam1 640x480 8fps 350k H.264/veryfast，断流 3s 后重连
```

确认无误后交由 systemd 托管（若刚才前台运行请先 Ctrl+C 停止，避免双发布者冲突）：

```bash
sudo systemctl restart microfarm-pushcamera
systemctl status microfarm-pushcamera --no-pager
journalctl -u microfarm-pushcamera -n 50 --no-pager
```

---

## 4. 云端与公网验收

以下 `curl` 可直接在本地电脑/任何公网侧执行（`/screen`、`/` 为浏览器页面）。

### 4.1 基础健康与页面

```bash
curl -sS -w '\nHTTP %{http_code}\n' http://8.210.39.250/healthz
# 期望 HTTP 200，JSON 含 "status":"ok"、"database":"ok"

curl -sS -o /dev/null -w '/ -> %{http_code}\n' http://8.210.39.250/
curl -sS -o /dev/null -w '/screen -> %{http_code}\n' http://8.210.39.250/screen
curl -sS -o /dev/null -w '/login -> %{http_code}\n' http://8.210.39.250/login
curl -sS -o /dev/null -w '/static/hls-cam.js -> %{http_code}\n' http://8.210.39.250/static/hls-cam.js
```

### 4.2 大屏数据接口（JSON 字段）

```bash
curl -sS http://8.210.39.250/api/screen/dashboard | python3 -m json.tool | head -60
```

检查字段：

- `code` = `0`
- `fresh` = `true`
- `last_data_at` 为最近时间
- `summary.online_devices` > 0（模拟器上报 3 节点时为 3）
- `latest` 下 13 项指标均有非空 `value`，`ts` 为最新，`stale` 为 `false`
- `hls.enabled` = `true`，`hls.path` = `cam/cam1`，`hls.url` = `/hls/cam/cam1/index.m3u8`

### 4.3 网关与推流状态（VM 上检查）

```bash
# VM
curl -sS http://127.0.0.1:8080/health
# 关注 online=true、queue.pending=0、queue.delivered>0、inbound.accepted>0、last_error=null

journalctl -u microfarm-pushcamera -n 30 --no-pager
# 应看到推流启动、无 401/404/Connection refused
```

### 4.4 云端 MediaMTX 与 HLS

在云端 ECS 上（只读）：

```bash
systemctl is-active mediamtx
curl -sS http://127.0.0.1:9997/v3/paths/list
# 期望 itemCount>=1，items 中含：
#   "name": "cam/cam1", "online": true, "ready": true, "tracks": ["H264"]
ss -lntp | grep ':8888'
# 期望 127.0.0.1:8888 由 mediamtx 监听，而不是 0.0.0.0
```

公网侧拉 HLS（MediaMTX v1.22 首次会 302 到 `?cookieCheck=1`，必须加 `-L`）：

```bash
curl -sSL -D - -o - http://8.210.39.250/hls/cam/cam1/index.m3u8 | head -30
# 期望：
# HTTP/1.1 302 Found → HTTP/1.1 200 OK
# Content-Type: application/vnd.apple.mpegurl
# #EXTM3U
# #EXT-X-STREAM-INF:...RESOLUTION=640x480,FRAME-RATE=8.000
```

获取子播放列表与 TS 切片（或浏览器 F12 Network 观察）：

```bash
# 可直接用 ffprobe 验证 HLS 可解与编码参数
ffprobe -v error -select_streams v:0 \
  -show_entries stream=codec_name,profile,width,height,pix_fmt,avg_frame_rate \
  -of default=nw=1 \
  http://8.210.39.250/hls/cam/cam1/index.m3u8
```

期望：

```text
codec_name=h264
profile=Constrained Baseline
width=640
height=480
pix_fmt=yuv420p
avg_frame_rate=8/1
```

浏览器验收：

1. 打开 `http://8.210.39.250/screen`；
2. HLS 卡片（农园直播 · cam/cam1）应从“加载中…”变为“直播中”，右上 tag 为“直播中”；
3. F12 Network 应看到 `/hls/cam/cam1/index.m3u8`（302→200）、`main_stream.m3u8?session=...`（200）、`*_main_seg*.ts`（200）；
4. 断流时卡片显示“信号中断 / 直播已断开，正在自动重连…”，恢复后 3 秒左右自动重连回到“直播中”。

### 4.5 日志与数据库检查（云端 ECS）

```bash
# 当前 nginx access.log 不应出现 5xx（statistics 以实际为准）
awk '$9 ~ /^5[0-9][0-9]$/ {n++} END{print "5xx=" n+0}' /var/log/nginx/access.log

journalctl -u microfarm --since "10 minutes ago" -p warning..err --no-pager
journalctl -u nginx --since "10 minutes ago" --no-pager -p warning..err
systemctl --failed --no-pager

# 只读检查 SQLite 完整性（不改数据库）
python3 - <<'PY'
import sqlite3
c = sqlite3.connect('file:/opt/microfarm/data/microfarm.db?mode=ro', uri=True)
print('integrity_check:', c.execute('PRAGMA integrity_check').fetchone()[0])
print('tables:', len(c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()))
print('reading_rows:', c.execute('SELECT COUNT(*) FROM reading').fetchone()[0])
print('max_ts:', c.execute('SELECT MAX(ts) FROM reading').fetchone()[0])
c.close()
PY
# 期望 integrity_check: ok，表数量不变，reading 行数随模拟器上报增加
```

---

## 5. 失败排查

| 现象 | 优先检查 | 处理 |
|---|---|---|
| Windows `/capture` 503 或黑屏 | `usb_mjpeg_8200.py` 终端日志；摄像头是否被其他程序占用；相机隐私权限 | 关闭占用程序；`--list` 换摄像头编号；重新启动 8200 服务 |
| VM 拉 Windows 8200 超时 | `ipconfig` 的 Windows IP；VM `ping <WIN_HOST>`；Windows 防火墙 | 放行 TCP 8200（LocalSubnet）；确认在同一热点/局域网；更新 `WIN_HOST` |
| VM `push_camera.sh` 报 401 | `video/video.env` 的 `PUBLISH_USER/PUBLISH_PASS` 是否与云端一致；`STREAM_PATH` 是否 `cam/cam1` | 重新从云端 `/etc/mediamtx/credentials.env` 获取并填本地 env；不要打印密码 |
| 推流报 `Connection refused/timeout` | VM 到 8.210.39.250 的 80/8554 连通性；云端 `mediamtx` 是否 active | 检查 VM 出站网络/热点；`timeout 3 bash -c '</dev/tcp/8.210.39.250/8554'`；云端 `systemctl status mediamtx` |
| 推流日志出现 `Connection refused` 拉 Windows 失败 | VM 到 Windows 8200 是否可达 | `curl -sS http://<WIN_HOST>:8200/health`，核对 Windows 防火墙与 IP |
| 云端 `/v3/paths/list` 无 `cam/cam1` | 推流是否真的连上；是否仍有合成流/旧推流占用；云端 mediamtx 日志 | `journalctl -u mediamtx -n 50 --no-pager`；确认 `/opt/microfarm-lab/tools/publisher_ctl.sh stop` 已执行；检查 `push_camera` 日志 |
| HLS `index.m3u8` 404 | 推流未成功，或 `STREAM_PATH` 不是 `cam/cam1` | 先修推流；`curl -sSL` 看 `no stream is available`；核对大屏默认路径/`SCREEN_HLS_PATH` |
| HLS 401 / `authentication error` | MediaMTX 对 localhost 读取授权被改坏 | 云端确认 `/etc/mediamtx/mediamtx.yml` 中 localhost `user: any` 有 `read`/`playback`（历史已配置，不要随意改）；看 `journalctl -u mediamtx` |
| HLS 502/504 | nginx `/hls/` 反代或 8888 未监听 | 云端 `ss -lntp | grep 8888`；`curl -v http://127.0.0.1:8888/cam/cam1/index.m3u8`；`nginx -t`；看 nginx error.log |
| 大屏 HLS 卡片停在“加载中/重连中” | 浏览器 F12 Network 的 m3u8/TS 状态；云端 HLS 是否可 `curl -L`；是否跨域/同源 | 用 `curl -sSL http://8.210.39.250/hls/cam/cam1/index.m3u8` 验证；刷新页面；看 `journalctl -u mediamtx -n 30`；注意首次 302 必须跟随 |
| 网关 `online=false`、`pending` 增长 | VM 到 `http://8.210.39.250` 是否可访问；`last_error` | 修复网络后网关自动补传；`curl http://127.0.0.1:8080/health` 观察 `pending` 归零、`reconnect_count +1` |
| 大屏 `fresh=false` | 网关队列是否积压；模拟器是否指向 VM 网关并持续上报；云端 80 是否可达 | 看 Windows 模拟器日志与网关 `/health`；`--once` 测试；必要时重启模拟器 |
| 云端出现 5xx | nginx error.log、`journalctl -u microfarm`、`systemctl --failed` | 收集日志；如为本次改动引入，按云端备份回滚（见现有备份目录 `/opt/microfarm-backups/...`） |

---

## 6. 手机热点 / 桥接 IP 变化处理

### 6.1 Windows IP 变化（热点重连、DHCP 续租失败）

1. Windows 重新查 IP：

```powershell
ipconfig
# 找到热点/局域网网卡 IPv4，例如 192.168.43.105
```

2. 在 VM 修改 `video/video.env` 的 `WIN_HOST`（或 `INPUT_URL`），然后重启推流：

```bash
cd ~/micro-farm/deploy/edge-kit/video
nano video.env        # 更新 WIN_HOST
sudo systemctl restart microfarm-pushcamera
journalctl -u microfarm-pushcamera -n 20 --no-pager
```

3. 验证：

```bash
curl -sS http://<新 Windows IP>:8200/health
```

网关（8080）不需要改；Windows 模拟器上报目标是 VM IP，也不受影响。

### 6.2 VM IP 变化（VM 重启/切换桥接或热点）

1. VM 查新地址：

```bash
hostname -I
```

2. 在 Windows 重新启动模拟器并指向新 VM IP：

```powershell
cd D:\path\to\micro-farm\simulator
python computer_simulator.py --url http://<新 VM IP>:8080 --no-video --no-backfill
```

3. 防火墙规则按新网段核对；`video/video.env` 的 `WIN_HOST` 不需要改（推流是 VM 主动访问 Windows）。
4. 若热点隔离/禁止客户端互访，VM 与 Windows 无法互通：关闭热点“AP 隔离”，或使用手机 USB 共享网络/随身 WiFi/桥接到同一路由器。

### 6.3 热点恢复后的自愈检查

- VM 网关与推流脚本都有自动重试（网关指数退避，推流断流 3 秒重连）。
- 检查路由：

```bash
ip route get 8.210.39.250
curl -sS http://127.0.0.1:8080/health
systemctl status microfarm-gateway microfarm-pushcamera --no-pager
```

- 如需立即恢复，可重启两个 systemd 服务：

```bash
sudo systemctl restart microfarm-gateway microfarm-pushcamera
```

- 建议：给 Windows 和 VM 在热点/路由器上做 DHCP 地址保留，减少 IP 变化；热点名称/密码变更后重新连接并核对网段。

---

## 7. 停止顺序

1. 停止真实推流（VM）：`sudo systemctl stop microfarm-pushcamera`
2. 停止网关（VM）：`sudo systemctl stop microfarm-gateway`
3. 停止 Windows 模拟器与 USB MJPEG 服务（Ctrl+C）
4. 如需停止云端 HLS（非必须，HLS 无推流时返回 404）：无需停服务；不要在验收中修改 `/etc/mediamtx`。

---

## 附录 A：Windows USB 摄像头 → MJPEG 8200 脚本（`usb_mjpeg_8200.py`）

保存到 Windows 本地（例如 `D:\micro-farm-local\usb_mjpeg_8200.py`），不要提交仓库。依赖 OpenCV：

```python
# -*- coding: utf-8 -*-
"""Windows USB 摄像头 -> MJPEG HTTP 服务（8200），兼容 push_camera.sh。
用法：
  python usb_mjpeg_8200.py --list
  python usb_mjpeg_8200.py --camera 0 --host 0.0.0.0 --port 8200
接口：GET /health、/capture、/stream（multipart/x-mixed-replace）。
"""
import argparse
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cv2

BOUNDARY = "microfarmframe"


class UsbCamera:
    def __init__(self, index: int):
        self.index = index
        self.cap = None
        self.frame = None
        self.lock = threading.Lock()
        self.running = True
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def _open(self):
        backend = cv2.CAP_DSHOW if os.name == "nt" else 0
        cap = cv2.VideoCapture(self.index, backend) if backend else cv2.VideoCapture(self.index)
        if not cap.isOpened():
            cap.release()
            raise RuntimeError(f"USB 摄像头 {self.index} 无法打开")
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
        cap.set(cv2.CAP_PROP_FPS, 15)
        return cap

    def _loop(self):
        while self.running:
            if self.cap is None or not self.cap.isOpened():
                try:
                    self.cap = self._open()
                    print(f"[usb] 摄像头 {self.index} 已打开", flush=True)
                except Exception as exc:
                    print(f"[usb] 打开失败：{exc}；2 秒后重试", flush=True)
                    time.sleep(2)
                    continue
            ok, frame = self.cap.read()
            if not ok or frame is None:
                print("[usb] 读取帧失败，重新打开摄像头", flush=True)
                try:
                    self.cap.release()
                except Exception:
                    pass
                self.cap = None
                time.sleep(1)
                continue
            ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 75])
            if ok:
                with self.lock:
                    self.frame = buf.tobytes()
            time.sleep(0.03)

    def jpeg(self):
        with self.lock:
            return self.frame


class Handler(BaseHTTPRequestHandler):
    camera = None

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/health":
            ok = self.camera.jpeg() is not None
            self.send_response(200 if ok else 503)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"ok" if ok else b"no frame")
            return
        if path == "/capture":
            data = self.camera.jpeg()
            if not data:
                self.send_error(503, "no frame")
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            return
        if path in ("/", "/stream"):
            self.send_response(200)
            self.send_header("Content-Type",
                             f"multipart/x-mixed-replace; boundary={BOUNDARY}")
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                while True:
                    data = self.camera.jpeg()
                    if data:
                        self.wfile.write(
                            f"--{BOUNDARY}\r\nContent-Type: image/jpeg\r\n"
                            f"Content-Length: {len(data)}\r\n\r\n".encode())
                        self.wfile.write(data)
                        self.wfile.write(b"\r\n")
                        self.wfile.flush()
                    time.sleep(1 / 15)
            except (BrokenPipeError, ConnectionResetError, OSError):
                return
            return
        self.send_error(404)

    def log_message(self, fmt, *args):
        pass


def list_cameras(max_index: int = 10):
    backend = cv2.CAP_DSHOW if os.name == "nt" else 0
    for idx in range(max_index):
        cap = cv2.VideoCapture(idx, backend) if backend else cv2.VideoCapture(idx)
        ok = cap.isOpened()
        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        cap.release()
        print(f"[{idx}] {'可用' if ok else '打不开'} {w}x{h}" if ok else f"[{idx}] 打不开")


def main():
    parser = argparse.ArgumentParser(description="Windows USB 摄像头 MJPEG 8200 服务")
    parser.add_argument("--camera", type=int, default=0, help="摄像头编号（默认 0）")
    parser.add_argument("--host", default="0.0.0.0", help="监听地址（默认 0.0.0.0）")
    parser.add_argument("--port", type=int, default=8200, help="监听端口（默认 8200）")
    parser.add_argument("--list", action="store_true", help="列出可用摄像头编号")
    args = parser.parse_args()

    if args.list:
        list_cameras()
        return

    camera = UsbCamera(args.camera)
    Handler.camera = camera
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    server.daemon_threads = True
    print(f"[usb] USB 摄像头 {args.camera} -> http://{args.host}:{args.port}/stream", flush=True)
    print(f"[usb] 自检：http://127.0.0.1:{args.port}/health /capture", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[usb] 已停止", flush=True)


if __name__ == "__main__":
    main()
```

> 若已有现成的本地视频文件而非 USB 摄像头，可临时用仓库自带服务替代 8200 源：
> `python simulator\camera_service.py --source video --video D:\videos\farm.mp4 --listen 8200`
> 同时 Windows 模拟器仍需 `--no-video` 避免端口冲突。

## 附录 B：一键/速查命令

```text
# 云端 ECS：停止合成测试流
sudo /opt/microfarm-lab/tools/publisher_ctl.sh stop

# 云端 ECS：检查发布路径
curl -sS http://127.0.0.1:9997/v3/paths/list

# Windows：USB MJPEG
python usb_mjpeg_8200.py --list
python usb_mjpeg_8200.py --camera 0 --port 8200

# Windows：模拟器指向 VM
python computer_simulator.py --url http://<VM_IP>:8080 --no-video --no-backfill

# VM：网关与推流
sudo systemctl restart microfarm-gateway microfarm-pushcamera
curl -sS http://127.0.0.1:8080/health
journalctl -u microfarm-pushcamera -f

# 公网：HLS 与页面
curl -sSL http://8.210.39.250/hls/cam/cam1/index.m3u8
curl -sS  http://8.210.39.250/api/screen/dashboard
# 浏览器打开 http://8.210.39.250/screen
```
