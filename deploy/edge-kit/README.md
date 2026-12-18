# micro-farm 演示边缘套件（Windows 模拟器 + 摄像头 → Ubuntu VM 边缘网关 → 香港服务器）

用于演示的可运行实现，**不改动 micro-farm 仓库任何业务代码**，**FRP 已废弃、不使用任何内网穿透隧道**，Ubuntu VM 只做主动出站连接；Windows 与 VM 连同一个手机热点，IP 变化时可快速调整。

- 数据链路：`computer_simulator.py`（Windows，心跳 + 批量遥测）→ VM 边缘网关 `:8080`（先写 SQLite 队列再转发）→ 香港服务器 `http://8.210.39.250`
- 视频链路（v1.1.0 双路）：USB 直播 `:8200/stream` → VM FFmpeg → 云端 `cam/cam1`；模拟器视频中枢 `:8210/stream`（上传/指派画面）→ VM FFmpeg → 云端 `cam/cam2`；两路均为 H.264 640×480 / 约 8 fps / 低码率，推流 RTSP 到香港服务器 MediaMTX `:8554`（账号 `edge-publisher`）→ LL-HLS `:8888` 供大屏/播放器观看；分区 `8201~8203` 保留

> **当前服务器侧前提（已由管理员配置，本套件不再改动服务器配置）**：香港服务器 MediaMTX 已启用鉴权，推流账号 `edge-publisher`，路径规则 `cam/<摄像头名称>`（默认 `cam/cam1`），公网 8554 已通，凭据文件位于服务器 `/etc/mediamtx/credentials.env`。本套件只在 VM 本地 `video/video.env` 填写凭据，不修改服务器 `mediamtx.yml`/systemd，也不收紧安全组。

```text
┌──────────────────────── 同一手机热点（IP 可能变化）────────────────────────┐
│                                                                          │
│  Windows 10/11（运行现有 simulator/computer_simulator.py）                  │
│    ├─ 本地面板       http://127.0.0.1:8300                                │
│    ├─ USB 直播 MJPEG http://0.0.0.0:8200/stream?c=1（外部 USB 服务，不抢占） │
│    ├─ 指派画面 8210  http://0.0.0.0:8210/stream?c=1（--no-video --video-hub）│
│    └─ 节点模拟上报 ──HTTP(局域网)──► VM:8080                               │
│                                                                          │
│  Ubuntu VM（边缘网关，仅主动出站，无需任何公网入站映射）                       │
│    ├─ gateway/gateway.py  :8080  SQLite 外发队列 / 幂等 / 退避 / 按序补传    │
│    │      └─ 出站 HTTP(S) ──► http://8.210.39.250（心跳、遥测、指令透传）     │
│    ├─ video/push_camera.sh  (microfarm-pushcamera.service)  8200 -> cam/cam1 │
│    │      └─ 转 H.264 640x480@8fps ──出站 RTSP/TCP(鉴权)──► 8.210.39.250:8554/cam/cam1 │
│    └─ video/push_camera.sh  (microfarm-pushcamera-hub.service) 8210 -> cam/cam2 │
│           └─ 转 H.264 640x480@8fps ──出站 RTSP/TCP(鉴权)──► 8.210.39.250:8554/cam/cam2 │
│                                                                          │
└──────────────────────────────────────────────────────────────────────────┘
                                   │
                                   ▼
┌──────────────────── 香港服务器 8.210.39.250（Ubuntu，原有业务与服务器配置不动）────────────┐
│  nginx :80 → Flask :8000（现有平台、数据大屏、设备接口 /api/devices/heartbeat、/api/telemetry/batch）│
│  MediaMTX（服务器已部署并启用鉴权；本套件不修改）                                        │
│    ├─ RTSP :8554（推流账号 edge-publisher，路径规则 cam/<摄像头名>，默认 cam/cam1）      │
│    └─ HLS  :8888（http://8.210.39.250:8888/cam/cam1/index.m3u8）                      │
└──────────────────────────────────────────────────────────────────────────────────────┘
```

## 目录结构

```text
edge-kit/
├── README.md                     # 本文件：拓扑、端口、启动顺序、验证、排错
├── gateway/
│   ├── gateway.py                # 最小边缘网关（Python 3.9+ 纯标准库，无必装依赖）
│   ├── config.yaml               # 监听地址/端口、云端地址、退避参数、SQLite 路径
│   ├── run_gateway.sh            # 启动脚本
│   ├── requirements.txt          # 说明：仅标准库；PyYAML 可选
│   └── data/                     # 运行时自动创建（queue.db，SQLite 持久队列）
├── video/
│   ├── push_camera.sh            # FFmpeg 拉 MJPEG → H.264 → 鉴权推 RTSP，断流自动重连
│   ├── video.env.example         # 可配参数模板（含 PUBLISH_USER/PUBLISH_PASS/STREAM_PATH）
│   └── .gitignore                # 忽略本地 video.env（内含凭据，禁止提交）
├── systemd/
│   ├── microfarm-gateway.service      # 边缘网关 systemd 单元模板
│   ├── microfarm-pushcamera.service   # USB 直播推流 8200 -> cam/cam1（EnvironmentFile 读 video.env）
│   ├── microfarm-pushcamera-hub.service # 指派画面推流 8210 -> cam/cam2（PUSH_ROLE=hub）
│   ├── install_services.sh            # 渲染占位符、设置权限、一条命令 enable --now 三个服务
│   └── uninstall_services.sh          # 停用、移除 unit（--purge 可清理数据）
├── server/
│   ├── install_mediamtx.sh       # 全新服务器安装模板（现网已部署并启用鉴权，请勿在现网重跑覆盖配置）
│   ├── mediamtx.yml              # 初始参考配置（现网配置已启用鉴权，以服务器实际配置为准）
│   ├── mediamtx.service          # systemd 服务单元
│   ├── HLS_SCREEN.md             # 防火墙/nginx 说明 + 把 HLS 接入现有大屏的步骤（已同步 cam/cam1 地址）
│   ├── hls-player.html           # 独立 HLS 观看/验证页（默认拉 /cam/cam1/index.m3u8）
│   └── vendor/hls.min.js         # hls.js 1.5.20（本地文件，不依赖外网 CDN）
└── tests/                        # 沙箱/本地自测（非演示运行必需）
    ├── mock_cloud.py             # 模拟云端设备接口 + 故障注入
    ├── fake_mjpeg.py             # 模拟 Windows 8200 MJPEG 摄像头服务
    ├── mediamtx.auth.test.yml    # 本地测试用 MediaMTX 鉴权配置（虚构账号密码，非现网配置）
    ├── e2e_gateway_test.py       # 网关端到端自测（真实 computer_simulator.py 参与）
    └── e2e_video_test.sh         # 视频链路/鉴权端到端自测（本地 MediaMTX 开鉴权 + ffprobe）
```

> 说明：`server/mediamtx.yml`、`server/install_mediamtx.sh` 保留为初始参考模板（未按现网鉴权/`cam/<名称>` 改写，也未改动服务器配置）；现网服务器已由管理员完成鉴权与路径规则配置，请以服务器实际配置与本文档为准，不要在现网重跑安装脚本或覆盖配置。

## 端口清单

| 所在机器 | 端口 | 协议 | 用途 | 访问方向 / 放行要求 |
|---|---|---|---|---|
| Windows | 8300 | TCP | 现有模拟器本地控制面板 | 仅 Windows 本机 `127.0.0.1` |
| Windows | 8200 | TCP | USB 直播摄像头服务 MJPEG `/stream`、`/capture`、`/health`（外部服务，云端 `cam/cam1`） | 允许热点网段访问（VM 拉流）；模拟器 `--video-hub` 不占用/不重启 |
| Windows | 8210 | TCP | 模拟器视频中枢：上传/指派/全景画面 MJPEG（云端 `cam/cam2`，`--no-video --video-hub`） | 允许热点网段访问（VM 拉流） |
| Windows | 8201–8213 | TCP | 模拟器可选分区摄像头服务（现有 `8201~8203` 保留） | 演示只需 8200/8210，可不开 |
| Ubuntu VM | 8080 | TCP | 边缘网关设备入站（与云端同路径） | 允许热点网段（Windows 上报）；**不要对公网开放** |
| Ubuntu VM | 任意临时 | TCP | VM → 香港 80/443（网关转发）、VM → 香港 8554（RTSP 推流） | 仅出站，热点 NAT 无需映射 |
| 香港服务器 | 80 | TCP | 现有 nginx/Flask 平台与大屏 | 已开放 |
| 香港服务器 | 8554 | TCP | MediaMTX RTSP（VM 推流，需 `edge-publisher` 鉴权） | 公网 8554 已通；暂不收紧安全组，保持按端口放行、不要绑定热点 IP |
| 香港服务器 | 8888 | TCP | MediaMTX HLS（观看端/大屏，只读公开） | 对观看端开放；若改用 nginx 80 反代 `/cam/cam1/` 可不开放 8888（见 `server/HLS_SCREEN.md`） |

> **FRP 已废弃**：仓库已删除 frpc/frps 模板与隧道启动脚本，不再占用 7000/8100/8200 等映射端口，也不需要 Windows 暴露公网端口；全部由 VM 主动出站到云端服务器。

## 网关设计要点（`gateway/gateway.py`）

- **与云端一致的设备接口**：监听 `POST /api/devices/heartbeat`、`POST /api/telemetry/batch`，校验 JSON 与 `node_sn`/`measurements` 后写入 SQLite `outbox` 表，立即返回 `{"code":0,...}`；设备（模拟器）不会因云端抖动而报错。
- **SQLite 持久队列**：`gateway/data/queue.db`，WAL + `synchronous=FULL`。网关/VM 重启后未送达消息仍在。
- **转发**：后台单线程严格按 `seq` 从小到大逐条发送；失败时队首阻塞，**不越序**，保证恢复后按序补传。
- **幂等 msg_id**：
  - 入站：客户端可通过请求头 `X-Msg-Id` 或 JSON 字段 `msg_id` 提供幂等键；重复到达返回 `code:0, duplicate:true`，不重复入队。未提供时网关生成 `gw:<uuid>`。
  - 出站：每次转发都带 `X-Msg-Id`（同一条消息重试时保持不变）与 `X-Gateway-Seq`，云端可按 msg_id 去重；遥测本身云端还会按 `reading_uid = node_sn:sensor_code:ts` 去重。
- **重试与退避**：网络错误 / 超时 / HTTP 408、425、429、5xx / 非 JSON 2xx 响应按指数退避重试（默认 1s→2s→4s→…上限 30s，±10% 抖动）；HTTP 4xx（除上述）或云端返回 `code != 0` 视为永久失败（`failed`，记录原因且不阻塞后续消息）。
- **状态观测**：
  - `GET /health`：`online`、`queue.pending/delivered/failed/total/oldest_pending_age_sec/head_pending_seq/head_attempts/next_attempt_in_sec`、`retry.reconnect_count/connect_failures/consecutive_failures`、`inbound.accepted/duplicates/rejected`、`last_success_at`、`last_error`。
  - `GET /`：中文状态页（每 2 秒刷新，显示积压、重连次数、最近 20 条消息）。
  - `GET /api/queue?limit=N`：最近消息 JSON。
  - **重连次数定义**：从离线（`online=0`）恢复到成功送达时 +1；首次启动即在线不计。
- **其他设备接口直通**：`GET /api/cameras`、`GET /api/devices/<sn>/commands`、`POST /api/devices/<sn>/commands/<id>/ack` 等其余 `/api/*` 路径直接透传到云端（不缓存、短超时），保证模拟器面板的摄像头状态与灌溉指令照常可用；云端不可达时返回 502。可用 `cloud.passthrough: false` 关闭。
- **配置**：`gateway/config.yaml` 与 `GATEWAY_*` 环境变量均可；优先级：默认值 < YAML < 环境变量 < 命令行参数（`--host/--port/--cloud-url/--db-path/--config`）。环境变量列表见 `gateway/config.yaml` 末尾。未安装 PyYAML 时使用内置 YAML 子集解析器（两种解析结果已比对一致）。

## 视频链路参数（`video/push_camera.sh`）

默认值（均可用环境变量或 `video/video.env` 覆盖，模板见 `video/video.env.example`）：

| 参数 | 默认 | 说明 |
|---|---|---|
| `WIN_HOST` / `WIN_PORT` | `192.168.43.100` / `8200` | Windows 在热点中的 IP 与摄像头端口；也可直接设 `INPUT_URL` |
| `INPUT_URL` | `http://${WIN_HOST}:8200/stream?c=1` | 与 `simulator/camera_service.py` 的 `/stream` 协议一致 |
| `PUBLISH_USER` | 空（需填 `edge-publisher`） | MediaMTX 推流账号；凭据从服务器 `/etc/mediamtx/credentials.env` 获取，只填 VM 本地 `video.env` |
| `PUBLISH_PASS` | 空（必填） | 推流密码；脚本自动做 URL 编码；请 `chmod 600 video/video.env`，不要提交仓库或写进日志 |
| `STREAM_PATH`（别名 `STREAM_NAME`） | `cam/cam1` | 流路径，规则 `cam/<摄像头名称>`（如 `cam/cam2`） |
| `RTSP_BASE_URL` | `rtsp://8.210.39.250:8554` | 推流服务基地址；脚本自动拼成 `rtsp://<用户>:<编码密码>@<主机>:<端口>/<STREAM_PATH>` |
| `RTSP_URL` | 未设置（可选） | 整体覆盖最终 RTSP 地址；设置后不再拼接/编码、不读取 `PUBLISH_*` 与 `STREAM_PATH`（若含凭据需自行 URL 编码） |
| `WIDTH` × `HEIGHT` | `640` × `480` | 保持比例缩放后黑边补足 640×480 |
| `FPS` | `8` | 输出帧率 |
| `BITRATE` / `MAXRATE` / `BUFSIZE` | `350k` / `450k` / `700k` | H.264 Baseline，热点上行有限时优先保稳，约 0.16 GB/小时 |
| `GOP` | `16` | 8fps 下约 2 秒一个关键帧，利于 HLS 切片与快速起播 |
| `PRESET` | `veryfast` | VM CPU 占用低 |
| `RECONNECT_DELAY` | `3` | FFmpeg 退出后重连等待秒数（首次拉不到流也按此重试） |
| `PUSH_ROLE` | `usb` | 推流角色：`usb` = 8200→`cam/cam1`；`hub` = 8210→`cam/cam2`（hub 单元自动注入） |
| `HUB_WIN_PORT` / `HUB_STREAM_PATH` | `8210` / `cam/cam2` | hub 角色的 Windows 端口与流路径（`PUSH_ROLE=hub` 时不继承 USB 的 `WIN_PORT`/`STREAM_PATH`/`INPUT_URL`/`RTSP_URL`） |
| `HUB_INPUT_URL` / `HUB_RTSP_URL` | 可选 | hub 角色独立整体覆盖输入/推流地址（含凭据时需自行 URL 编码） |
| `WATCHDOG_TIMEOUT` / `WATCHDOG_POLL` | `20` / `1` | 看门狗：超过 20 秒没有新帧或发送队列卡死（`-progress` 帧时间/进度停止）则终止并重启 FFmpeg |

- **默认最终推流地址**：USB 角色 `rtsp://edge-publisher:<PUBLISH_PASS>@8.210.39.250:8554/cam/cam1`；hub 角色 `.../cam/cam2`（由脚本用 `PUBLISH_USER`/`PUBLISH_PASS`/`STREAM_PATH`/`RTSP_BASE_URL` 拼接，密码中的 `@ # & = !` 等字符自动 URL 编码，FFmpeg 会自动解码）。
- **凭据安全**：服务器侧凭据只存在于香港服务器 `/etc/mediamtx/credentials.env` 与 VM 本地 `video/video.env`（已由 `video/.gitignore` 忽略）；脚本日志与 FFmpeg 输出统一脱敏为 `rtsp://***@...`，不会输出明文密码。`PUBLISH_USER` 已设而 `PUBLISH_PASS` 为空时脚本直接报错退出。
- 输入使用 `-f mpjpeg` 解析 MJPEG multipart，`-use_wallclock_as_timestamps 1` 按到达时间打时间戳；输入不可达、断流、推流失败导致 FFmpeg 退出时，脚本循环自动重启；`RECONNECT_DELAY` 秒后再次尝试。`-progress pipe:1` 供看门狗判断帧/进度是否推进；`Ctrl-C`/SIGTERM 会先清理 FFmpeg 子进程。
- Windows 端 `camera_service` 默认解码帧率是 5 fps；要得到真正的 8 fps，启动模拟器时追加 `--video-fps 8`（见启动顺序）。即使源为 5 fps，输出仍按 8 fps 封装（重复帧），大屏和带宽表现一致。

---

## Ubuntu VM systemd 托管（可选，推荐演示时使用）

`systemd/` 提供 `microfarm-gateway.service`、`microfarm-pushcamera.service`（USB 8200→`cam/cam1`）与 `microfarm-pushcamera-hub.service`（指派画面 8210→`cam/cam2`，`PUSH_ROLE=hub`）模板：绝对路径、普通用户运行、`After=network-online.target`、`Restart=on-failure`、`RestartSec=3`，推流服务通过 `EnvironmentFile` 读取同一个 `video/video.env`（hub 使用 `HUB_*` 参数，不覆盖 USB 配置）。

### 安装与启用

```bash
cd ~/edge-kit
# 参数：套件目录（绝对路径，可省略） 运行用户（普通用户，不允许 root）
sudo ./systemd/install_services.sh "$(pwd)" edge
# 可选指定 Python 解释器：
# sudo PYTHON_BIN=/usr/bin/python3 ./systemd/install_services.sh "$(pwd)" edge
```

脚本会自动：

1. 若 `video/video.env` 不存在，从 `video/video.env.example` 复制一份；无论是否新建都执行 `chmod 600 video/video.env`（并归属运行用户）；
2. 将 unit 模板中的 `@KIT_DIR@`、`@RUN_USER@`、`@RUN_GROUP@`、`@PYTHON_BIN@` 替换为绝对路径/用户；
3. 写入 `/etc/systemd/system/`，执行 `systemctl daemon-reload` 与 `systemctl enable --now microfarm-gateway.service microfarm-pushcamera.service microfarm-pushcamera-hub.service`（**一条命令同时安装两个推流服务**）。

> 首次安装后请编辑 `video/video.env` 填入 `WIN_HOST` 与 `PUBLISH_PASS`（来自服务器 `/etc/mediamtx/credentials.env`）；`HUB_WIN_PORT=8210`、`HUB_STREAM_PATH=cam/cam2` 默认即可。随后 `sudo systemctl restart microfarm-pushcamera microfarm-pushcamera-hub`。凭证仍只保存在 VM 本地，文件权限 600。

### 启停、状态与日志

```bash
systemctl status microfarm-gateway microfarm-pushcamera microfarm-pushcamera-hub
sudo systemctl restart microfarm-gateway microfarm-pushcamera microfarm-pushcamera-hub
sudo systemctl stop microfarm-gateway microfarm-pushcamera microfarm-pushcamera-hub
sudo systemctl start microfarm-gateway microfarm-pushcamera microfarm-pushcamera-hub

journalctl -u microfarm-gateway -f -n 100
journalctl -u microfarm-pushcamera -f -n 100
journalctl -u microfarm-pushcamera-hub -f -n 100
journalctl -u microfarm-gateway -u microfarm-pushcamera -u microfarm-pushcamera-hub --since "10 minutes ago"
```

### VM 更新代码后（v1.1.0 双路升级）

```bash
cd ~/edge-kit
# 用新版本 edge-kit 覆盖本目录（保留 video/video.env 凭据文件），然后：
sudo ./systemd/install_services.sh "$(pwd)" edge
sudo systemctl restart microfarm-gateway microfarm-pushcamera microfarm-pushcamera-hub
systemctl status microfarm-gateway microfarm-pushcamera microfarm-pushcamera-hub --no-pager
```

### 手机热点晚就绪 / 网络切换处理

VM 开机时手机热点可能尚未开启，`network-online.target` 可能先完成或携带旧路由。两个 unit 已配置 `StartLimitIntervalSec=0`、`Restart=on-failure`、`RestartSec=3`，网络恢复后服务会自动重试；同时脚本自身也有重连逻辑（网关出站重试、FFmpeg 断流重连）。如热点是后来才连上，建议按下面步骤确认并触发一次重连：

```bash
systemctl is-active network-online.target
ip route get 8.210.39.250            # 确认默认路由已走热点网卡
sudo systemctl restart microfarm-gateway microfarm-pushcamera
```

若使用 NetworkManager 且希望开机严格等待热点连接完成，可执行 `sudo systemctl enable NetworkManager-wait-online.service`；使用 systemd-networkd 时同理启用 `systemd-networkd-wait-online.service`。Windows 侧热点 IP 变化后，记得同步更新 `video/video.env` 的 `WIN_HOST` 并重启 `microfarm-pushcamera`。

### 调试时可继续前台手动跑

调试阶段/排错时不需要卸载 systemd 服务，先停掉托管进程再前台手动运行即可：

```bash
sudo systemctl stop microfarm-gateway microfarm-pushcamera microfarm-pushcamera-hub
~/edge-kit/gateway/run_gateway.sh                 # 前台观察网关日志
~/edge-kit/video/push_camera.sh                   # 前台观察 USB 推流（8200 -> cam/cam1）
PUSH_ROLE=hub ~/edge-kit/video/push_camera.sh     # 前台观察指派画面推流（8210 -> cam/cam2）
# 调试结束后恢复 systemd 托管：
sudo systemctl start microfarm-gateway microfarm-pushcamera microfarm-pushcamera-hub
```

### 卸载

```bash
sudo ./systemd/uninstall_services.sh              # 停用并移除两个 unit（保留 video.env/队列数据）
sudo ./systemd/uninstall_services.sh --purge      # 同时清理 video/video.env 与 gateway/data
```

### 沙箱校验说明

本仓库在沙箱中使用 `systemd-analyze verify` 对渲染后的 unit 做静态校验；真实 Ubuntu VM 上首次安装后仍建议执行 `systemctl status` 与 `journalctl -u ... -f` 确认服务实际拉起。

## 三端启动顺序

> 顺序原则：**先服务器（接收端）→ 再 VM 网关（数据转发端）→ 再 Windows 模拟器（数据源 + 摄像头源）→ 最后 VM 视频推流**。
> 若现场先启动了别的组件也能工作：网关会缓存重试、推流脚本会循环重连、Windows 模拟器会持续重连上报，但按此顺序最便于逐步验证。

### 第 0 步（演示前一次性准备）

1. 香港服务器（**已完成，本套件不再改动服务器配置**）：
   - MediaMTX 已部署并启用鉴权：推流账号 `edge-publisher`、路径规则 `cam/<摄像头名称>`（默认 `cam/cam1`）、公网 8554 已通；推流凭据保存在服务器 `/etc/mediamtx/credentials.env`。
   - **不要**在现网重跑 `server/install_mediamtx.sh`（会覆盖 `/etc/mediamtx/mediamtx.yml` 并可能关闭鉴权），也不要修改服务器 `mediamtx.yml`/systemd 或收紧安全组；`server/` 下的安装脚本与 `mediamtx.yml` 仅作为全新机器的参考模板保留。
   - 需要凭据时，由有权限的管理员在服务器读取：
     ```bash
     ssh <管理员>@8.210.39.250 'sudo cat /etc/mediamtx/credentials.env'
     ```
     把账号/密码对应值填到 **VM 本地** `video/video.env`（`PUBLISH_USER=edge-publisher`、`PUBLISH_PASS=<密码>`）。**凭据只填 VM 本地 env，不提交仓库、不写进 README/文档/聊天记录、不放进 `video.env.example`**；`video/video.env` 已被 `video/.gitignore` 忽略，并建议 `chmod 600`。
   - 确认服务（只读检查，不改配置）：
     ```bash
     sudo systemctl is-active mediamtx
     sudo ss -ltnp | grep -E ':(8554|8888)\b'
     ```
2. Ubuntu VM：
   - 与 Windows 连同一个手机热点；安装 `ffmpeg` 与 `python3`（`sudo apt-get update && sudo apt-get install -y ffmpeg python3`）；网关本身无需 pip 依赖。
   - 把 `edge-kit/` 拷贝到 VM（例如 `~/edge-kit`）。
   - VM 需能主动出站访问 `8.210.39.250` 的 TCP 80 与 TCP 8554（手机热点一般允许，公网 8554 已通）。
3. Windows：
   - 已有 `simulator/`（`computer_simulator.py`、`camera_service.py`、`simulator_panel.html`），Python 环境已装 `opencv-python-headless` 并上传过至少一个演示视频（8200 才有画面）。
   - 记录三端 IP：Windows `ipconfig` 查热点网卡 IPv4；VM `hostname -I`；香港服务器固定 `8.210.39.250`。

### 第 1 步 香港服务器：确认 MediaMTX（只读检查，不改服务器配置）

```bash
ssh <管理员>@8.210.39.250
sudo systemctl is-active mediamtx          # 应为 active
sudo ss -ltnp | grep -E ':(8554|8888)\b'   # 应有 mediamtx 监听 8554 与 8888
sudo journalctl -u mediamtx -f             # 保持观察，等会儿 VM 推流成功会出现 "is publishing to path 'cam/cam1'"
```

（此时还没推流，访问 HLS 会是 404，属正常；鉴权失败会在日志里看到 `failed to authenticate` 或 401。）

### 第 2 步 Ubuntu VM：启动边缘网关

```bash
cd ~/edge-kit/gateway
# 默认配置监听 0.0.0.0:8080，云端 http://8.210.39.250；可用 config.yaml 或 GATEWAY_* 或命令行覆盖
./run_gateway.sh
# 演示时建议后台运行并留日志：
# nohup ./run_gateway.sh > gateway.log 2>&1 &
```

确认（VM 本机）：

```bash
curl -s http://127.0.0.1:8080/health
# 期望：{"status":"ok",...,"online":true,"queue":{"pending":0,...},"retry":{"reconnect_count":0,...},...}
```

此时从同一热点的 Windows 访问 `http://<VM_IP>:8080/health` 应也正常（若不通看排错：热点隔离/VM 防火墙放行 8080）。

### 第 3 步 Windows：启动模拟器并指向 VM 网关

在 Windows 项目 `simulator/` 目录，把平台地址指向 **VM 的热点 IP**（不是香港服务器）：

```powershell
cd D:\path\to\micro-farm\simulator
# 方式 A：直接用现有 bat（已默认 --no-video --video-hub 双路视频），把 SERVER_URL 指到 VM 网关
set SERVER_URL=http://<VM_IP>:8080
1-启动模拟器与本地视频.bat --video-fps 8 --no-backfill

# 方式 B：直接运行 Python（等价）
python computer_simulator.py --url http://<VM_IP>:8080 --no-video --video-hub --video-fps 8 --no-backfill
```

- 面板：`http://127.0.0.1:8300`；USB 直播（外部服务）：`http://127.0.0.1:8200/stream`；指派画面视频中枢：`http://127.0.0.1:8210/stream`、`/capture`、`/health`。
- **真实 USB 摄像头占用 8200 时**：保持外部服务运行；模拟器使用 `--no-video --video-hub` 不绑定 8200、不杀外部进程，面板上传/指派/全景均可用并输出到 8210。
- 首次演示前在面板上传/选择一个 mp4 视频，等待解码完成（状态 ready），确认 `http://127.0.0.1:8210/capture` 能返回 JPEG；USB 直播画面由外部 8200 服务提供，确认 `http://127.0.0.1:8200/capture` 正常。
- FRP 隧道脚本已从仓库删除，无需再启动任何隧道；指令轮询/回执和摄像头列表由边缘网关直通到云端。
- 如 Windows 防火墙弹窗，允许 Python 在**专用/热点网络**入站（供 VM 拉 8200、访问 8080 出站）。

观察 Windows 侧：模拟器黑窗口出现 `[上报] seq=...` 说明网关已受理；浏览器打开 `http://<VM_IP>:8080/` 状态页应看到 `delivered` 增长。

### 第 4 步 Ubuntu VM：启动双路摄像头推流

```bash
cd ~/edge-kit/systemd
sudo ./install_services.sh "$(dirname "$PWD")" "$USER"   # 一条命令安装并启动网关 + 两个推流服务
# 首次安装后编辑 ~/edge-kit/video/video.env：
#   WIN_HOST=<Windows 热点 IP（ipconfig 查到的 IPv4）>
#   PUBLISH_USER=edge-publisher
#   PUBLISH_PASS=<从服务器 /etc/mediamtx/credentials.env 获取的密码>
#   默认即可：STREAM_PATH=cam/cam1、HUB_WIN_PORT=8210、HUB_STREAM_PATH=cam/cam2、RTSP_BASE_URL=rtsp://8.210.39.250:8554
sudo systemctl restart microfarm-pushcamera microfarm-pushcamera-hub
```

仅手工前台试跑时：

```bash
cd ~/edge-kit/video
cp video.env.example video.env && chmod 600 video.env
nano video.env
./push_camera.sh                                # USB 直播 8200 -> cam/cam1
PUSH_ROLE=hub ./push_camera.sh                  # 指派画面 8210 -> cam/cam2
```

（只有在交互式 shell 临时试跑时才用环境变量传密码，例如 `PUBLISH_USER=edge-publisher PUBLISH_PASS='...' ./push_camera.sh`；不要把真实密码写进命令行历史、脚本、仓库或文档。）

期望日志（密码已自动脱敏为 `***`）：

```text
[video] 启动（角色=usb）：输入=http://192.168.43.105:8200/stream?c=1
[video] 输出=rtsp://***@8.210.39.250:8554/cam/cam1 640x480 8fps 350k H.264/veryfast，断流 3s 后重连，看门狗 20s
[video] 启动（角色=hub）：输入=http://192.168.43.105:8210/stream?c=1
[video] 输出=rtsp://***@8.210.39.250:8554/cam/cam2 640x480 8fps 350k H.264/veryfast，断流 3s 后重连，看门狗 20s
```

- 若日志出现 `Connection refused`（拉不到 Windows 8200/8210），脚本会每 3 秒自动重试；核对 `WIN_HOST` 与 Windows 对应端口是否就绪后会自动接上。
- 看门狗：20 秒没有新帧或 `-progress` 进度停滞时记录“看门狗触发”，杀掉并重启 FFmpeg（`WATCHDOG_TIMEOUT` 可调）。
- 若日志出现 `method ANNOUNCE failed: 401 Unauthorized`，说明推流凭据或路径不对：核对 `PUBLISH_PASS` 是否与服务器 `/etc/mediamtx/credentials.env` 一致、`STREAM_PATH`/`HUB_STREAM_PATH` 是否符合 `cam/<摄像头名称>`（默认 `cam/cam1`、`cam/cam2`），详见排错 B3。

### 第 5 步 验证三端与大屏/HLS

见下一节逐项验证；确认数据大屏出现数据、HLS 能播放后即可开始演示。

---

## 逐步验证方法

### 1) 香港服务器 MediaMTX

```bash
# 服务器上
sudo systemctl is-active mediamtx                # active
sudo ss -ltnp | grep -E ':(8554|8888)\b'         # mediamtx 监听
# VM 推流成功后，服务器日志应出现：
#   INF [path cam/cam1] stream is available and online, 1 track (H264)
#   INF [RTSP] [session ...] is publishing to path 'cam/cam1'
sudo journalctl -u mediamtx -n 30 --no-pager
```

### 2) VM → 香港 RTSP 推流与编码规格

可在 VM 或服务器上执行（`ffprobe` 随 ffmpeg 安装）。推流鉴权已生效；读取 RTSP 若服务器也要求认证，请在地址中带凭据（或直接看第 3 步 HLS，观看端无需推流凭据）：

```bash
# 若 RTSP 读取匿名可读（常见）：
ffprobe -v error -rtsp_transport tcp -select_streams v:0 \
  -show_entries stream=codec_name,profile,width,height,avg_frame_rate \
  -of default=nw=1 rtsp://8.210.39.250:8554/cam/cam1
# 若返回 401：在 VM 上用 env 里的凭据读取（密码需 URL 编码，可用 python3 生成，勿写进文档/仓库）：
#   ENC=$(python3 -c 'import os,urllib.parse; print(urllib.parse.quote(os.environ["PUBLISH_PASS"], safe=""))')
#   ffprobe ... "rtsp://edge-publisher:${ENC}@8.210.39.250:8554/cam/cam1"
# 期望：
#   codec_name=h264
#   profile=Constrained Baseline
#   width=640
#   height=480
#   avg_frame_rate=8/1
```

> 如果服务器尚未看到推流，先看 VM 的 push 日志（`401` 是凭据/路径问题，`Connection refused` 是拉不到 Windows 8200），再核对：`curl -s http://<Windows_IP>:8200/health` 应返回 `ok`，`curl -s -o /tmp/f.jpg http://<Windows_IP>:8200/capture` 应得到 JPEG。

### 3) HLS（8888）

```bash
# HLS 观看只读公开（无需推流凭据）；双路默认 cam/cam1（USB）与 cam/cam2（指派画面）
# 注意 MediaMTX v1.22 首次请求会 302 到 ?cookieCheck=1（防爬检查），curl 必须加 -L
curl -sSL -m 8 http://8.210.39.250:8888/cam/cam1/index.m3u8 | head -12
curl -sSL -m 8 http://8.210.39.250:8888/cam/cam2/index.m3u8 | head -12
# 期望看到 #EXTM3U、#EXT-X-STREAM-INF ... RESOLUTION=640x480,FRAME-RATE=8.000、main_stream.m3u8?session=...

# 用 ffprobe 验证 HLS 可解：
ffprobe -v error -show_entries stream=codec_name,width,height -of default=nw=1 \
  http://8.210.39.250:8888/cam/cam1/index.m3u8
ffprobe -v error -show_entries stream=codec_name,width,height -of default=nw=1 \
  http://8.210.39.250:8888/cam/cam2/index.m3u8

# LL-HLS（服务端 hlsVariant: lowLatency 时）播放列表会包含 #EXT-X-PART / #EXT-X-PRELOAD-HINT
curl -sSL -m 8 http://8.210.39.250:8888/cam/cam1/index.m3u8 | grep -E 'EXT-X-PART|PRELOAD|STREAM-INF' | head
```

- **LL-HLS 说明**：仓库 `server/mediamtx.yml` 模板已改 `hlsVariant: lowLatency`（LL-HLS，要求 `hlsSegmentCount >= 7`），大屏 hls.js 默认 `lowLatencyMode: true`、`liveSyncDurationCount: 1`，目标 1~3 秒；本地沙箱（MediaMTX v1.22.1 lowLatency + Chrome 157 无头 + 640×480@8fps，loopback）实测端到端延迟约 2.22~2.32 秒（中位 2.27 秒）。**本次未修改现网服务器 MediaMTX/nginx**，需管理员自行按模板启用；若现场网络/浏览器不稳定，可将服务端回退 `hlsVariant: mpegts` 并设置云端环境变量 `SCREEN_HLS_LLHLS=0`（前端回退普通 HLS，延迟约 4~8 秒）。

播放验证：
- 浏览器打开 `http://8.210.39.250:8888/cam/cam1/`（MediaMTX 自带播放器）；或
- 把 `server/hls-player.html` 与 `server/vendor/hls.min.js` 一起放到任意静态目录并打开（默认即拉 `http://8.210.39.250:8888/cam/cam1/index.m3u8`，也可带 `?src=` 覆盖），看到「播放中 · 640×480」；或
- 大屏 `/` 已内置 USB/指派两张 HLS 卡片（默认 `USB:cam/cam1`、`指派:cam/cam2`，各卡片独立断流占位/重连；单路配置保持单卡片兼容），实现细节与 nginx 同源反代见 [`server/HLS_SCREEN.md`](server/HLS_SCREEN.md)。

### 4) 边缘网关（数据链路）

```bash
# VM 上（或 Windows 访问 http://<VM_IP>:8080/health）
curl -s http://127.0.0.1:8080/health | python3 -m json.tool
# 关注字段：
#   online: true/false
#   queue.pending / delivered / failed / oldest_pending_age_sec
#   retry.reconnect_count / connect_failures / consecutive_failures
#   last_success_at / last_error

# 浏览器打开状态页（VM 或 Windows 均可）：
#   http://<VM_IP>:8080/
```

- **正常转发**：Windows 模拟器启动后，状态页 `delivered` 随上报周期（默认 10s × 3 节点）增长，`pending` 保持 0 或短暂 1~3；香港平台大屏数值更新、设备在线。
- **识别幂等去重**：同一消息带相同 `X-Msg-Id` 再发一次：
  ```bash
  curl -s -X POST http://127.0.0.1:8080/api/telemetry/batch \
    -H 'Content-Type: application/json' -H 'X-Msg-Id: demo-idem-1' \
    -d '{"node_sn":"N-01","farm_id":1,"seq":9999,"measurements":[{"sensor_code":"S-01","value":22.5,"ts":"2026-12-17 20:00:00","quality":0}]}'
  # 再执行一次同一条命令：第二次返回 "duplicate": true，/health 的 inbound.duplicates +1，云端只多 1 条
  ```
- **断网缓存与按序补传**（演示前可在 VM 临时演练，或直接跑自动化测试）：
  ```bash
  # 临时丢弃 VM 到云端 80 端口的流量（模拟云端不可达），用完记得删除规则
  sudo iptables -I OUTPUT -d 8.210.39.250 -p tcp --dport 80 -j REJECT
  # 等 10~30 秒：状态页 online=false、pending 增长、last_error 显示 network error、connect_failures 增长
  sudo iptables -D OUTPUT -d 8.210.39.250 -p tcp --dport 80 -j REJECT
  # 恢复后：pending 在数秒内按 seq 从小到大清零，reconnect_count +1
  ```
  > 该 iptables 演练只影响本次到 8.210.39.250:80 的新连接；如不熟悉请改用下面的自动化测试（本地模拟云端，不触碰真实服务器）。
- **自动化自测**：
  ```bash
  cd edge-kit
  python3 tests/e2e_gateway_test.py          # 网关：真实模拟器上报、断网缓存、退避、按序补传、幂等、重启持久化
  MEDIAMTX_BIN=/path/to/mediamtx bash tests/e2e_video_test.sh   # 视频：本地 MediaMTX 开鉴权 + 模拟 MJPEG 源 + ffprobe 校验
  ```

---

## 沙箱验证记录（已验证 / 未验证）

本次交付在沙箱（Python 3.13.5、FFmpeg 7.1.5、MediaMTX v1.22.1、Chrome 157）中实际执行并全部通过：

| 验证项 | 方法 | 结果 |
|---|---|---|
| 真实 `computer_simulator.py --once` 经网关上云 | 启动网关 + 本地模拟云端，指向真实模拟器脚本 | ✅ 云端收到 3 心跳 + 3 批量遥测，节点/measurements/X-Msg-Id/X-Gateway-Seq 完整 |
| 入站 `X-Msg-Id` 幂等 | 同 msg_id 上报两次 | ✅ 第二次 `duplicate=true`，队列不新增，云端只收到 1 条 |
| 断网缓存 + 指数退避 + 按序补传 | 云端返回 503 / 停止云端进程（连接拒绝） | ✅ 本地 SQLite 积压，队首阻塞不越序；间隔约 0.2→0.4→0.8s；恢复后 9001→9002→9003→9004 顺序送达，`reconnect_count +1` |
| 响应丢失重试幂等 | 云端“已处理但回 500”，验证重试复用 msg_id | ✅ 2 次尝试 msg_id 相同，云端按 msg_id 去重仅 1 条有效记录 |
| 网关重启持久化 | 有积压时终止并重启网关，再恢复云端 | ✅ 重启后 pending 仍为 2，按序补传；统计保留 |
| 配置解析 | 无 PyYAML 内置解析器 vs PyYAML 6.0.3 | ✅ 两种解析结果完全一致 |
| 推流鉴权 + 地址拼接/脱敏 + 路径规则 | 本地 MediaMTX 加载 `tests/mediamtx.auth.test.yml`（测试账号 `edge-publisher` + 虚构含特殊字符密码 `Test-Pass@#&=!2026`，路径规则 `cam/<名称>`）；`push_camera.sh` 仅用 `PUBLISH_USER/PUBLISH_PASS/STREAM_PATH/RTSP_BASE_URL` | ✅ 脚本自动拼成 `rtsp://...@127.0.0.1:8554/cam/cam1` 并把 `@#&=!` 正确 URL 编码，成功推流；日志脱敏为 `rtsp://***@...` 且不含明文密码；无凭据/错密码/越权路径 `other/cam1` 均被 401 拒绝；整体覆盖 `RTSP_URL` 成功推流到 `cam/cam2` |
| 视频转码 + 推流 + HLS + 断流重连 | 本地 MediaMTX（`tests/mediamtx.auth.test.yml`）+ `tests/fake_mjpeg.py`（640×360@5fps，协议同 camera_service）+ `video/push_camera.sh` | ✅ 源未启动时自动重试；RTSP 输出 H.264 Constrained Baseline 640×480 8/1fps，4 秒 30 帧 ≈209kbps；LL-HLS `lowLatency` `/cam/cam1/index.m3u8` 主/子播放列表含 `#EXT-X-PART` / fMP4 切片且带 CORS；杀掉源再恢复后自动重连成功；推流看门狗假 ffmpeg 卡死 1s 内杀掉重启且日志脱敏；无头 Chrome 实测 LL-HLS 端到端约 2.22~2.32 秒 |
| 浏览器 HLS 播放 | Chrome 157 无头 + `server/hls-player.html` + 本地 hls.js 拉本地 MediaMTX | ✅ 持续播放约 18 秒，分辨率 640×480，状态「播放中」（页面经 302 cookieCheck 与 session 流程正常播放） |
| MediaMTX 配置合法性 | `mediamtx --validate-conf` 校验 `server/mediamtx.yml`（初始模板，未改动）与 `tests/mediamtx.auth.test.yml`（测试鉴权配置） | ✅ 两者均有效；仅监听 8554/8888（关闭 RTMP/WebRTC/SRT/MoQ/API 等） |

**未能在沙箱验证、需现场确认的部分（明确标注）**：

- ❌ **真实 `edge-publisher` 凭据与现网 MediaMTX 鉴权配置（静态验证部分）**：沙箱没有服务器 `/etc/mediamtx/credentials.env` 中的真实账号/密码，且按要求未触碰服务器/未收紧安全组。仅通过本地 MediaMTX 开启同规则鉴权（测试账号 `edge-publisher` + 虚构密码，路径 `~^cam/[A-Za-z0-9_-]+$`）验证了脚本拼接、URL 编码、日志脱敏、401 拒绝与推流到 `cam/cam1`；现网真实密码内容、服务器实际的权限/路径规则细节、HLS 匿名读取是否开启，需现场用真实凭据做一次推流确认（`journalctl -u mediamtx -f` 看到 `is publishing to path 'cam/cam1'`）。
- ❌ **Windows 实机**：真实 `computer_simulator.py` + `camera_service.py`（OpenCV 解码上传视频）在 8200 的实际画面、Windows 防火墙放行、`--video-fps 8` 效果——沙箱用同协议 `fake_mjpeg.py` 替代了摄像头源，用 `--once` 模式运行了真实模拟器脚本。
- ❌ **香港服务器实机变更**：现网 MediaMTX 已启用鉴权并由管理员维护，本套件未修改也未重装；`server/install_mediamtx.sh` 等仅作全新部署参考，未在真实 Ubuntu + systemd 上以 root 执行过。
- ❌ **真实手机热点**：Windows↔VM 局域网互通、IP 变化后的手动改配置流程、热点隔离/丢包与真实上行带宽下的画面流畅度。
- ❌ **现有大屏的 HLS 改造**：按要求未改动仓库业务代码，`server/HLS_SCREEN.md` 的接入片段仅经独立页面（`hls-player.html`）验证，未写入 `app/templates/screen.html`。
- ⚠️ 沙箱 FFmpeg 为 7.1.5；脚本使用的滤镜/参数在 FFmpeg 4.x 上一般可用，但未在 Ubuntu 22.04 自带 FFmpeg 4.4 上实测，现场若报参数不支持请升级 ffmpeg（或反馈调整）。

---

## 常见故障排查

### A. VM 拉不到 Windows 摄像头（push 日志 `Connection refused` / 超时 / 503 / 无画面）

1. **8200 服务没起来或没视频**：在 Windows 上执行
   ```powershell
   curl.exe http://127.0.0.1:8200/health          # 期望 ok
   curl.exe -o frame.jpg http://127.0.0.1:8200/capture  # 期望得到 JPEG
   ```
   若 503：面板里还没上传视频或仍在解码（`camera_service` 解码完成前 `/capture` 返回 503）；若连接拒绝：模拟器没启动或加了 `--no-video`；检查面板 8300 是否正常。
2. **Windows IP 变了 / 写错**：Windows `ipconfig` 查热点网卡 IPv4；修改 VM 上 `video/video.env` 的 `WIN_HOST`（或 `INPUT_URL`），重启 `push_camera.sh`。可在 VM 上先测：`curl -s http://<WIN_IP>:8200/health`。
3. **Windows 防火墙拦住热点网段**：在 Windows 以管理员执行
   ```powershell
   netsh advfirewall firewall add rule name="microfarm-cam-8200" dir=in action=allow protocol=TCP localport=8200
   ```
   或首次弹窗时勾选“专用网络”。
4. **热点 AP 隔离 / 客户端互访被禁**：手机热点个别机型默认禁止客户端互访，表现为 VM `ping <Windows_IP>` 不通。换一台手机热点，或改用 USB 网络共享/随身 WiFi；确认 Windows 与 VM 的 IP 在同一网段（如都是 `192.168.43.x`）。
5. **FFmpeg 不认参数 / 版本旧**：`ffmpeg -version` 确认 ≥ 4.4（建议 5.x/6.x/7.x）；确认 `ffmpeg -demuxers | grep mpjpeg` 存在。
6. **VM CPU 吃紧 / 画面卡**：把 `video.env` 的 `PRESET` 改为 `ultrafast`、`FPS` 降到 `6`、`BITRATE=250k`、`MAXRATE=320k`、`BUFSIZE=500k`，重启脚本。

### B. 推不到香港服务器（push 日志 RTSP `Connection refused` / `timeout` / `401` / HLS 404）

1. **MediaMTX 未运行或服务器侧异常**：只读检查 `sudo systemctl is-active mediamtx`、`sudo journalctl -u mediamtx -n 50`。**不要**为排错在现网重跑 `server/install_mediamtx.sh`（会覆盖已启用鉴权的 `/etc/mediamtx/mediamtx.yml`）；服务器配置由管理员维护，本套件不改服务器配置。
2. **端口未通**：公网 8554 已通（按要求暂不收紧安全组，保持现状即可）；若仍不通，从 VM 测连通性并联系服务器管理员核对安全组/主机防火墙（不要绑定热点 IP）：
   ```bash
   timeout 3 bash -c '</dev/tcp/8.210.39.250/8554' && echo 8554-OK || echo 8554-FAIL
   timeout 3 bash -c '</dev/tcp/8.210.39.250/8888' && echo 8888-OK || echo 8888-FAIL
   ```
3. **401 Unauthorized（鉴权失败 / 路径越权）**：
   - 服务器已启用鉴权，推流账号为 `edge-publisher`，路径规则 `cam/<摄像头名称>`。核对 VM 本地 `video/video.env`：`PUBLISH_USER=edge-publisher`、`PUBLISH_PASS` 与服务器 `/etc/mediamtx/credentials.env` 一致、`STREAM_PATH=cam/cam1`（必须是 `cam/` 下的名称）。
   - 只用 `PUBLISH_USER`/`PUBLISH_PASS` 传凭据时脚本会自动 URL 编码（`@ # & = !` 等均可）；**不要手工拼未编码的 `rtsp://user:含@密码@host/...`**。若使用 `STREAM_PATH` 以外的路径被拒，也可能是服务器路径规则只允许 `cam/<名称>`。
   - 若用整体覆盖 `RTSP_URL`（含凭据），必须自行 URL 编码密码：`python3 -c 'import urllib.parse,sys; print(urllib.parse.quote(sys.argv[1], safe=""))' "$PUBLISH_PASS"`；并且脚本会忽略 `PUBLISH_*`/`STREAM_PATH`。
   - 凭据只应放在 VM 本地 `video/video.env`（`chmod 600`），不要提交仓库、贴群或写进文档；需要重新获取时在服务器执行 `sudo cat /etc/mediamtx/credentials.env`。
   - 注意 MediaMTX 凭据只支持有限字符集（字母数字与 `!$()*+.;<=>[]^_-" ,@#&` 等，不含 `:` `/` `%`）；若从 `credentials.env` 读到的值含不支持字符，需要联系服务器管理员重新生成（本套件不改服务器配置）。
4. **热点上行带宽不足**：默认推流约 350 kbps（约 44 KB/s）+ 遥测流量，一般足够；如同时有大量回填/上传导致拥塞，降低 `BITRATE/MAXRATE` 或关闭模拟器 `--backfill`；确认热点不是限速热点。
5. **推流地址/路径不匹配**：默认推流地址为 `rtsp://edge-publisher:<密码>@8.210.39.250:8554/cam/cam1`（脚本自动拼接），对应 HLS 为 `http://8.210.39.250:8888/cam/cam1/index.m3u8`；若 `STREAM_PATH` 改为 `cam/cam2`，HLS 也要用 `/cam/cam2/index.m3u8`。路径大小写敏感。
6. **HLS 打开空白或 404**：
   - 先 `sudo journalctl -u mediamtx -n 30` 看是否有 `is publishing to path 'cam/cam1'`，没有则是推流未成功（回到 B1/B2/B3，或看日志中的 401/`failed to authenticate`）；
   - `curl` 不加 `-L` 只看到空 302 是 MediaMTX 的 cookie 检查，请用 `curl -sSL`；浏览器/hls.js 会自动跟随；
   - 8888 未放行/网络安全组未开，或观看端路径与 `STREAM_PATH` 不一致（默认应为 `/cam/cam1/`）；也可改用 `server/HLS_SCREEN.md` 的 nginx 80 反代方案。
7. **`Connection refused` / `timeout` 但服务器正常**：核对 `RTSP_BASE_URL` 是否为 `rtsp://8.210.39.250:8554`、端口是否 8554、热点是否限制出站；`401` 与 `Connection refused` 是两类问题（前者凭据/路径，后者网络/服务）。

### C. 手机热点 IP 变化（Windows 或 VM 的 IP 变了）

热点下 IP 由 DHCP 分配，断开重连后可能变化。**香港服务器侧不需要改任何东西**：VM 是主动出站，网关与推流重连后会从新源 IP 建立连接；安全组/防火墙只按端口放行、不要绑定热点 IP 白名单。

1. **Windows IP 变了**：VM 上 `push_camera.sh` 会持续 `Connection refused/timeout` 重试。Windows 执行 `ipconfig` 找到新 IPv4 → 改 VM 的 `video/video.env` `WIN_HOST` → `Ctrl-C` 停掉旧 `push_camera.sh` 再启动（或 `pkill -f push_camera.sh` 后重启；后台方式用 `nohup`）。几秒内自动恢复推流，无需动 MediaMTX。
2. **VM IP 变了**：Windows 模拟器会持续上报失败（黑窗口打印 `[HTTP] POST ... 异常`）。VM 上 `hostname -I` 查新 IP → 在 Windows 重新启动模拟器并指向新地址：
   ```powershell
   python computer_simulator.py --url http://<VM新IP>:8080 --video-fps 8 --no-backfill
   ```
   若 Windows 面板里显示连不上，刷新面板即可。期间 Windows 本地产生的数据不会自动补发（模拟器无本地缓存）；VM 网关的 SQLite 队列负责的是 **VM→香港** 这一段断网的缓存。
3. **现场快速定位 IP**：VM 查 Windows：`ip neigh`（或 ping 广播/查看热点已连设备）；Windows 查 VM：模拟器启动参数、`arp -a`。建议演示前把两端 IP 记在 `video.env` 注释里，并在演示前 5 分钟重连一次热点后复核。
4. **减少 IP 变化的做法**：演示期间不要让任一设备休眠/断 WiFi；关闭手机热点自动休眠（部分手机“热点自动关闭”）；不要在被热点 DHCP 回收后直接重启服务而不检查 IP。若条件允许，固定使用同一块手机热点并记住常见网段（Android 常为 `192.168.43.x`，iPhone 常为 `172.20.10.x`）。

### D. 网关队列积压不下降 / 数据未上大屏

1. 打开 `http://<VM_IP>:8080/` 或 `/health`：
   - `online=false` + `last_error` 为 `network error`/`HTTP 5xx`：VM 到香港服务器网络中断或被拒，检查 VM `curl -I http://8.210.39.250/`；恢复后自动补传并 `reconnect_count +1`。
   - 若为 `cloud rejected code=40401` 等（`failed` 增长）：云端业务拒绝（通常是 `node_sn` 未在平台注册/写错），消息已标为 failed 不再重试；核对节点编号后让模拟器重新上报即可。
   - `pending` 大但 `online=true`：可能正在补传大量回填数据（模拟器默认 `--backfill 65` 会启动即产生约 195 条遥测），看 `head_attempts/next_attempt_in_sec` 是否在推进；演示时建议加 `--no-backfill`。
2. **`/health` 在 VM 正常但 Windows 打不开**：VM 防火墙放行 8080（`sudo ufw allow from 192.168.0.0/16 to any port 8080 proto tcp`，按热点网段调整，或演示时临时允许热点网段）；确认监听是 `0.0.0.0:8080`（`config.yaml` 默认）而非 `127.0.0.1`。
3. **重复数据/大屏不更新**：遥测在云端按 `node_sn:sensor_code:ts` 去重；`ts` 重复或节点未注册会被 skip；`quality` 超量程会被标记可疑不计入统计。核对模拟器时间（+8 时区）与传感器量程。
4. **想清空本地队列重来**：停止网关（`Ctrl-C`），备份并移走 `gateway/data/queue.db*`，再启动；**不要**在网关运行时直接删库文件。
5. **想查看某条失败报文**：`curl -s 'http://127.0.0.1:8080/api/queue?limit=50'`，查看 `status/last_error/body_preview`。

### E. 其他

- **后台运行/日志**（演示建议）：
  ```bash
  cd ~/edge-kit/gateway && nohup ./run_gateway.sh > gateway.log 2>&1 &
  cd ~/edge-kit/video   && nohup ./push_camera.sh  > push.log   2>&1 &
  tail -f gateway.log push.log
  ```
- **停止**：`pkill -f gateway.py`、`pkill -f push_camera.sh`（会一并清理 FFmpeg 子进程）；服务器侧由管理员操作，本套件不修改服务器配置。
- **安全提示（当前现场配置）**：
  - 服务器 MediaMTX **已启用鉴权**：推流需 `edge-publisher` 凭据且路径限制为 `cam/<名称>`；HLS 8888 为公开只读（供大屏/播放器观看）。按要求**暂不收紧服务器安全组、不改服务器配置**。
  - 推流凭据只保存在香港服务器 `/etc/mediamtx/credentials.env` 与 VM 本地 `video/video.env`（`chmod 600`，已被 `video/.gitignore` 忽略）；不要提交仓库、不要写入 `video.env.example`/README/聊天记录；脚本日志已对 URL 凭据脱敏。
  - 网关 8080 只应暴露在热点局域网内，不要映射到公网；模拟器面板 8300 仅监听 Windows 本机。
- **验证自动化脚本依赖**：`e2e_gateway_test.py` 仅需 Python 标准库；`e2e_video_test.sh` 需要 `ffmpeg/ffprobe` 与 `mediamtx` 可执行文件（`MEDIAMTX_BIN=/path/to/mediamtx`），使用 `tests/mediamtx.auth.test.yml` 的虚构测试凭据，不读取真实 `video.env`。

## 关键参数速查

- 网关云端地址：`GATEWAY_CLOUD_URL` / `config.yaml` 的 `cloud.base_url`（默认 `http://8.210.39.250`）
- 网关监听：`GATEWAY_LISTEN_HOST` / `GATEWAY_LISTEN_PORT`（默认 `0.0.0.0:8080`）
- 重试退避：`GATEWAY_RETRY_BASE`（1s）、`GATEWAY_RETRY_MAX`（30s）、`GATEWAY_RETRY_JITTER`（0.1）
- 视频输入：`video/video.env` 的 `WIN_HOST`/`WIN_PORT` 或 `INPUT_URL`
- 视频推流鉴权：`PUBLISH_USER=edge-publisher`、`PUBLISH_PASS=<来自服务器 /etc/mediamtx/credentials.env，仅填 VM 本地 video.env>`、`STREAM_PATH=cam/cam1`、`RTSP_BASE_URL=rtsp://8.210.39.250:8554`；或整体覆盖 `RTSP_URL`
- 视频编码参数：`FPS=8`、`WIDTH=640`、`HEIGHT=480`、`BITRATE=350k`
- HLS 观看（只读公开，无需推流凭据）：`http://8.210.39.250:8888/cam/cam1/index.m3u8`
