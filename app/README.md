# 微农云智——微农园智慧农业管理平台（Flask 应用）

本目录是“系统实现、测试和项目收尾”的可运行代码，技术栈为 **Python 3.10+ / Flask 3 / SQLite / 原生 HTML·CSS·JS·Canvas**，数据库使用单文件 SQLite。学校 Ubuntu 服务器部署请使用 [deploy/school-server/README.md](../deploy/school-server/README.md)；历史香港演示实例配置保留在 `app/deploy/`。

## 1. 功能范围

- 环境监测大屏 `/`：统一展示公开农园的实时传感器指标、趋势曲线、告警、设备状态与摄像头，不区分采集终端类型；显式传 `farm_id` 仍可按农园查询
- 登录、会话与 RBAC 权限（ADMIN / MANAGER / GROWER / VIEWER），连续失败锁定
- 微农园列表、创建、编辑、逻辑删除与多园区概况
- 网关、传感器节点、探头台账、心跳与 90 秒离线判定
- 遥测批量上传、`reading_uid` 去重、超量程标记
- 阈值规则配置与连续越界告警、恢复自动关闭
- 园区看板、历史趋势、统计值、CSV 导出
- 全部指标图表：折线、面积、柱状、雷达、仪表盘、风向罗盘，大屏可向下滚动查看
- 告警列表、告警确认、告警 CSV
- 灌溉指令下发、设备轮询执行、执行回执与任务记录
- 摄像头管理、MJPEG 代理与 ESP32 定时 JPEG 直传、Token 鉴权、最新帧保留、抓拍保存、离线占位、抓拍识别
- 病虫害图片上传 / 摄像头抓拍识别与识别报告
- 用户新增、编辑、禁用、删除、角色分配、密码重置，个人密码修改，审计日志与导出
- 环境监测数据大屏 `/screen`（与首页同一页面）

## 2. 安装与运行

数据库为 SQLite，首次启动会自动执行 `schema.sql` 建表并写入演示数据，无需安装任何数据库服务。推荐使用独立虚拟环境（Python 3.10+）：

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r app/requirements.txt   # 或使用锁定版本 app/requirements.lock
cd app
DB_BACKEND=sqlite python app.py
```

Windows 也可双击根目录 `启动演示.bat` 一键启动演示。

> **归档样例库（v1.2.0）**：`samples/microfarm-sample.db` 为完全合成脱敏样例数据（2 示例农场 / 2 节点 / 13 传感器 / 3757 条 24h 读数；唯一演示账号 `demo / Demo@12345`，仅本地演示，上线必须修改）。建议先复制到临时目录再启动：
> `cp samples/microfarm-sample.db /tmp/microfarm-sample.db && cd app && DB_BACKEND=sqlite DB_PATH=/tmp/microfarm-sample.db UPLOAD_DIR=/tmp/microfarm-uploads python app.py`。仓库样例库不包含生产库、审计日志、上传文件或任何凭据，详见 [samples/README.md](../samples/README.md) 与 [docs/archive-sample-data.md](../docs/archive-sample-data.md)。

可用环境变量：

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `DB_BACKEND` | `sqlite` | 数据库后端（本项目使用 SQLite） |
| `DB_PATH` | `app/microfarm.db` | SQLite 数据库文件路径 |
| `PORT` | `5001` | 本地监听端口，也可用命令行参数指定 |
| `UPLOAD_DIR` | `app/uploads` | 摄像头抓拍与病虫害图片目录 |
| `SECRET_KEY` | 未配置时随机生成并持久化到 `instance/secret_key`（权限 600） | 会话签名密钥；生产建议在 `.env` 显式设置 |
| `SESSION_COOKIE_HTTPONLY` / `SESSION_COOKIE_SECURE` / `SESSION_COOKIE_SAMESITE` | `1` / `0` / `Lax` | 会话 Cookie 安全项；HTTPS 下将 `SECURE` 设为 `1` |
| `MAX_CONTENT_LENGTH` | `16777216`（16MB） | 全局请求体上限，需与 nginx `client_max_body_size` 一致 |
| `DEVICE_API_TOKEN` | 空（本地演示不校验） | 设置后设备心跳/遥测/指令接口需携带 `Authorization: Bearer` 或 `X-Device-Token` |
| `CAMERA_STREAM_URL` | `http://192.168.43.10/stream` | 首次建库时的默认摄像头流地址 |
| `CAMERA_FRAME_MAX_BYTES` | `2097152` | 直传 JPEG 大小上限（2MB） |
| `CAMERA_UPLOAD_FRESH_SECONDS` | `45` | 直传帧超过该秒数未更新则离线 |
| `CAMERA_BLOCK_PRIVATE_NETWORKS` | `0` | 设为 `1` 时禁止内网/回环摄像头地址（云元数据地址始终拦截） |
| `DATA_FRESH_SECONDS` | `180` | 大屏实时数据新鲜度阈值 |
| `SCREEN_BACKFILL_ENABLED` | `0`（关闭） | 大屏演示补点开关：仅显式设为 `1` 时，启动初始化才执行 `ensure_screen_data` 写入演示读数；默认/学校部署不设置或设为 `0` |
| `SCREEN_BACKFILL_MINUTES` | `61` | 仅补点开启时生效：补点近 N 分钟（默认 61 = 当前分钟 + 前 60 分钟，13 个传感器共 793 条） |
| `SCREEN_HLS_STREAMS` | `USB=cam/cam1,指派=cam/cam2`（代码默认） | 大屏多路 HLS 完整覆盖（逗号分隔 `标签=路径` 或 `路径`）；只写一路为单卡片模式，空表示不展示卡片 |
| `SCREEN_HLS_USB_PATH` / `SCREEN_HLS_HUB_PATH` | `cam/cam1` / `cam/cam2` | 分别覆盖 USB 直播、指派画面路径；`SCREEN_HLS_HUB_PATH=` 留空关闭第二路 |
| `SCREEN_HLS_PATH` | 未设置 | 旧版单路兼容变量：显式设置（含空值）时只展示该路 |
| `SCREEN_HLS_LLHLS` | `1` | `0` 时 hls.js 回退普通 HLS（`lowLatencyMode=false`、`liveSyncDurationCount=2`） |

首次启动后，如需注册额外的硬件节点、传感器与摄像头，执行一次（幂等，可重复执行）：

```powershell
$env:DB_BACKEND="sqlite"
& "D:\SoftWare\Anaconda\anaconda\envs\microfarm_env\python.exe" tools\setup_groups.py
```

脚本会幂等注册真实网关 `GW-REAL`、节点 `N-REAL`、传感器 `S-31~S-35` 与 `SMU实景摄像头`，并把 Farm 1 设为 `Computer微农园`、新建 Farm 2 `SMU微农园`。

在本机浏览器访问（以下为本地运行地址，仅在运行平台的本机有效）：

- 环境监测大屏（首页）：`http://127.0.0.1:5001`
- 管理控制台：`http://127.0.0.1:5001/dashboard`（点击大屏右上角“登录”进入）
- 登录页：`http://127.0.0.1:5001/login`

> 默认端口为 5001（避免与本机其他课程项目的 5000 端口冲突）。
> 如需换端口：`python app.py 5002`，或 PowerShell 中先执行 `$env:PORT=5002` 再运行。

## 3. 摄像头接入

项目支持两种摄像头来源：普通摄像头走 `/stream`（MJPEG 实时流）与 `/capture`（单帧 JPEG）；ESP32 直传摄像头使用设备 Token 主动 POST JPEG，前端定时读取最新帧。

### 3.1 真实 ESP32 摄像头（SMU微农园）

**推荐：定时 JPEG 直传，无需电脑中转或端口映射。** 在管理端新建“ESP32 定时直传 JPEG”摄像头，取得 `camera_id` 与一次性 Token，将 `hardware/camera/upload_main.py` 复制为 `*.local.py` 并填写 WiFi、服务器和 Token。设备每 5 秒上传 QVGA JPEG；服务器只覆盖 `uploads/camera_<id>_latest.jpg`，不会逐帧写数据库。超过 45 秒无新帧显示离线并保留最后一帧。接口为：

- 设备上传：`POST /api/device/cameras/<id>/frame`，原始 JPEG 请求体，Header `Authorization: Bearer <token>`；
- 最新画面：`GET /api/cameras/<id>/latest-frame`，响应头 `X-Camera-Online` 表示是否新鲜；
- 手动抓拍/病虫害识别：复用服务器最新帧，不再反向连接设备。

**回退：原网页图传 + 边缘推流（FRP 已废弃）。** 烧录 `hardware/camera/main.py` 后提供：

- 实时流：`http://<ESP32_IP>:81/stream`
- 单帧抓拍：`http://<ESP32_IP>/capture`（80 端口）

云端部署时不再使用 FRP 隧道，当前视频链路为 **Windows 双路 MJPEG（USB 直播 `8200` / 视频中枢 `8210`，分区 `8201~8203` 保留）→ Ubuntu VM 双 FFmpeg（`deploy/edge-kit/video/push_camera.sh`）→ 云端 MediaMTX RTSP（`8554`，`cam/cam1` / `cam/cam2`）→ LL-HLS**；实时视频建议通过大屏双 HLS 卡片或 ESP32 定时直传接入：

1. 电脑与摄像头连接同一热点，可用 `simulator/3-启动真实摄像头中转.bat` 启动本机 `127.0.0.1:8100` 中转服务（仅本机调试或作为推流源使用）；
2. 在 Ubuntu VM 上按 `deploy/edge-kit/video/video.env.example` 配置 `video.env`，运行 `deploy/edge-kit/video/push_camera.sh`（或 `sudo ./systemd/install_services.sh "$(pwd)" edge` 安装两个 systemd 推流服务），由 FFmpeg 分别把 `8200 -> cam/cam1`、`8210 -> cam/cam2` 推送到云端 MediaMTX；
3. 大屏默认展示两张 HLS 卡片：`USB:cam/cam1`、`指派:cam/cam2`（可用 `SCREEN_HLS_STREAMS` 等环境变量覆盖/关闭第二路）；如只需定时画面，优先使用上文的 ESP32 定时 JPEG 直传；
4. “抓拍保存”调用 `/capture` 保存 JPEG 到 `uploads/`，“抓拍识别”直接进入病虫害识别。

本地开发时也可以把摄像头地址填为局域网完整地址 `http://<IP>:81/stream`，平台会自动补全抓拍地址。

> 同一路摄像头只能配置一条记录；重复地址会被拒绝（409），避免多路页面同时抢占单客户端图传。
> 平台在线探测只检查 80 端口抓拍服务，不会占用 81 端口的 MJPEG 流。
> 81 端口流不可用时，平台会自动降级为 80 端口抓拍流（约 1 帧/秒）。
> ESP32 图传通常只稳定支持一个客户端；大屏和管理端同时打开时如画面卡住，先关闭其中一个页面再刷新。

### 3.2 电脑端本地视频源（双路：USB 实时 8200 + 指派画面 8210）

1. **真实 USB 摄像头场景**：先启动外部 USB 摄像头服务占用 `8200`（云端路径 `cam/cam1`，模拟器不占用、不重启）；再双击 `simulator/1-启动模拟器与本地视频.bat`（默认 `--no-video --video-hub`）启动模拟器面板 `8300` 与视频中枢 `8210`；
2. 在模拟器面板（`http://127.0.0.1:8300`）“本地视频源”区域拖拽上传视频，上传后自动解码为按时间轴排列的 JPEG 数据包并循环输出；指派到“全景 / 指派画面（8210）”或分区 `8201~8203`；
3. 本机链路：USB 直播 `http://127.0.0.1:8200/stream?c=1`；指派画面 `http://127.0.0.1:8210/stream?c=1`（`/health`、`/capture` 同协议）；
4. 平台 `Computer微农园` 下 4 路摄像头地址仍为 `http://127.0.0.1:8200/stream?c=1..4`（USB 直播）；云端观看请由 VM 运行双推流服务，分别推送 `cam/cam1` 与 `cam/cam2`，不再使用 FRP 映射。

### 3.3 HLS 播放地址与 LL-HLS（香港服务器）

大屏默认同时展示两张 HLS 卡片（`/api/screen/dashboard` 的 `hls_streams`）：

- USB 直播：`http://8.210.39.250:8888/cam/cam1/index.m3u8`（或 nginx 同源 `http://8.210.39.250/hls/cam/cam1/index.m3u8`）
- 指派画面：`http://8.210.39.250:8888/cam/cam2/index.m3u8`（或同源 `/hls/cam/cam2/index.m3u8`）
- 页面预览：`http://8.210.39.250:8888/cam/cam1/`、`http://8.210.39.250:8888/cam/cam2/`

- 只配一路时保持单卡片兼容（如 `SCREEN_HLS_STREAMS=cam/cam1` 或旧变量 `SCREEN_HLS_PATH=cam/cam1`）。
- 每张卡片独立加载、断流占位、自动重连与销毁定时器；支持 hls.js 与原生 HLS 回退。
- LL-HLS：MediaMTX 模板 `hlsVariant: lowLatency`，hls.js 默认 `lowLatencyMode: true`、`liveSyncDurationCount: 1`，目标 1~3 秒；若现场不稳定，设 `SCREEN_HLS_LLHLS=0` 并将服务端回退 `hlsVariant: mpegts`（延迟约 4~8 秒）。本次不修改现网 MediaMTX/nginx，现网是否启用 LL-HLS 由管理员单独更新，前端两种模式均兼容。

## 4. 目录结构

```text
app/
├── app.py                      # Flask 应用、API、RBAC、演示数据、大屏农场聚合、摄像头代理
├── db.py                       # SQLite 数据访问层（行对象适配、建表与连接管理）
├── schema.sql                  # SQLite 建表脚本：18 张业务表、视图、索引与初始角色
├── requirements.txt
├── templates/
│   ├── login.html
│   ├── dashboard.html   # 深色管理控制台
│   └── screen.html      # 环境监测大屏（首页）
├── static/
│   ├── style.css        # 登录 + 控制台
│   ├── app.js           # 控制台逻辑
│   ├── screen.css
│   ├── screen.js
│   ├── favicon.svg
│   ├── camera-offline.jpg
│   └── video1.svg ~ video4.svg
├── tests/                # 170 条 pytest 用例（临时 SQLite，不依赖外部服务）
│   ├── test_app.py       # 后端接口与功能（含跨农园隔离、摄像头直传、性能回归）
│   ├── test_security.py  # 安全项：上传、Cookie、SSRF、设备鉴权、越权、XSS
│   ├── test_cleanup.py   # FRP 清理与 Windows .bat 编码/换行回归检查
│   ├── test_simulator.py / test_simulator_hardening.py / test_protocols.py
│   ├── test_hardware_pins.py / test_hls.py / test_ui_mobile.py / test_edge_systemd.py
│   ├── test_dual_video.py # 8200 外部占用 + 8210 视频中枢、多 HLS 双卡片、推流看门狗/双路配置
│   ├── test_screen_backfill.py # 补点默认关闭、演示开启与清理脚本 dry-run/apply
│   ├── test_sample_database.py # 归档样例库完整性/脱敏/登录与大屏冒烟
│   └── test_parity_features.py
├── tools/
│   ├── setup_groups.py         # 双微农园分组初始化脚本
│   └── git_checkpoint.py       # 夜间 Git 检查点与敏感信息拦截
├── deploy/
│   ├── microfarm.service       # systemd + gunicorn
│   └── nginx-microfarm.conf    # nginx 80 端口反向代理
├── uploads/             # 病虫害图片与摄像头抓拍
└── README.md
```

仓库根目录 `hardware/` 存放 ESP32-S3 传感器节点与摄像头节点固件；模拟器唯一实现在 `simulator/`（配置 `config.yaml`、场景 `scenarios/*.yaml`、控制面板与统一摄像头服务），详见对应目录的 README。原先 `app/tools/` 下的模拟器重复文件已删除。

## 5. 运行测试

```bash
cd app
TEST_DB_BACKEND=sqlite pytest -q
```

测试统一在临时目录创建独立 SQLite 数据库，不会连接或重置 SQL Server，也不会影响正式数据。当前共 **170 条**用例，Linux 下全部通过（约 2 分钟；部分 Unix PTY / systemd 用例在 Windows 上跳过），覆盖登录锁定、会话与 Cookie 安全项、RBAC、跨农园越权隔离、设备接口 Token 鉴权、上传魔数/大小限制、摄像头 SSRF 防护、XSS 转义、园区 CRUD、设备心跳、遥测去重与阈值告警、看板、历史与 CSV、灌溉防重放与设备回执、告警确认、摄像头 CRUD、地址规范化、直传 Token/鉴权/大小限制/最新帧/断线保留/Token 轮换、用户管理与删除规则、病虫害识别、审计和 SQL 注入、FRP 清理与 Windows .bat 回归、双路视频（8200 外部占用不冲突 + 8210 视频中枢上传/指派/取流）、大屏多 HLS 路径/双卡片/LL-HLS 开关、推流看门狗（假 ffmpeg 卡死杀进程重启与日志脱敏）、三个 systemd 单元渲染，大屏补点默认关闭/演示开启/清理脚本精确删除，以及模拟器配置驱动、物理模型、故障注入、场景回放、双角色、传输适配器、控制面 API、LoRa 分片/丢包重传、ZigBee 多跳重路由/断链/休眠集中上报、RS485 帧与 PTY、网关协议适配层混合场景端到端等。

## 6. 主要接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/`、`/screen` | 环境监测大屏（公开） |
| GET | `/login`、`/dashboard` | 登录页、管理控制台 |
| GET | `/api/session` | 当前登录状态 |
| POST | `/api/auth/login` / `logout` | 登录 / 退出 |
| GET | `/api/screen/farms` | 大屏可用微农园列表（公开） |
| GET | `/api/screen/dashboard?farm_id=` | 大屏数据（按微农园聚合） |
| GET/POST/PUT/DELETE | `/api/farms`、`/api/farms/<id>` | 园区档案 |
| GET | `/api/farms/<id>/dashboard` | 园区看板 |
| GET | `/api/farms/<id>/history` | 单指标历史趋势与统计 |
| GET | `/api/farms/<id>/history/all` | 全部指标历史序列与最新值 |
| GET | `/api/export/history.csv` | 历史 CSV |
| GET/POST | `/api/devices` | 节点列表 / 新增 |
| GET | `/api/gateways`、`/api/sensors` | 网关、传感器台账 |
| POST | `/api/devices/heartbeat` | 节点心跳（同时刷新网关；配置 `DEVICE_API_TOKEN` 后需 Bearer/X-Device-Token） |
| POST | `/api/telemetry/batch` | 节点批量上传遥测（同上鉴权） |
| GET | `/api/devices/<sn>/commands` | 设备轮询灌溉指令（同上鉴权） |
| POST | `/api/devices/<sn>/commands/<id>/ack` | 设备回执 running/done/failed（同上鉴权） |
| POST | `/api/control/irrigation` | 灌溉控制（nonce 防重放） |
| GET | `/api/irrigation/tasks` | 灌溉任务记录 |
| GET/POST/PUT/DELETE | `/api/cameras` | 摄像头管理与状态 |
| GET | `/api/cameras/<id>/stream` | 普通摄像头 MJPEG 代理流 |
| POST | `/api/device/cameras/<id>/frame` | ESP32 直传 JPEG（Bearer Token） |
| GET | `/api/cameras/<id>/latest-frame` | 直传摄像头最新 JPEG |
| POST | `/api/cameras/<id>/rotate-token` | 重置直传 Token |
| POST | `/api/cameras/<id>/snapshot` | 抓拍并保存（直传模式使用最新帧） |
| GET | `/api/video-records` | 抓拍记录 |
| GET/PUT | `/api/thresholds` | 阈值规则 |
| GET/POST/PUT/DELETE | `/api/users`、`/api/users/<id>` | 用户管理（含删除与保护规则） |
| POST | `/api/me/password` | 修改个人密码 |
| POST | `/api/pest/analyze` | 上传或摄像头抓拍识别 |
| GET | `/api/pest/reports` | 识别报告 |
| GET | `/api/alarms`、`/api/alarms/<id>/ack` | 告警与确认 |
| GET | `/api/export/alarms.csv` | 告警 CSV |
| GET | `/api/audit-logs`、`/api/export/audit.csv` | 审计与导出 |

## 7. 说明

- 病虫害识别在演示环境使用文件名规则模拟置信度，真实部署时可替换为本地 AI 推理服务。
- 遥测接口按 `reading_uid = node_sn:sensor_code:ts` 去重，模拟节点断点续传；真实固件不携带时间戳，由服务器统一写入当前时间。
- 灌溉指令使用 `nonce` 唯一约束防重放；网关离线或心跳超过 90 秒时拒绝下发。
- 普通摄像头流由 Flask 同源代理；直传摄像头由设备主动 HTTP POST，前端定时读取同源最新帧，便于统一处理在线状态、最后一帧和未连接封面。
- 系统默认不会自动补齐遥测/大屏假数据：`create_app()`/gunicorn 启动/HUP 重载/`/healthz`/大屏 GET 均不写补点读数；默认库为空或数据过期时大屏显示空/过期，超时显示等待数据并将设备标记为离线。
- 仅本地演示需要填充大屏趋势时，显式设置 `SCREEN_BACKFILL_ENABLED=1` 才会在启动初始化时执行 `ensure_screen_data`（按 `SCREEN_BACKFILL_MINUTES`，默认 61 分钟补点）；**学校/生产部署不要开启**。
- 历史已写入的 793 条演示补点可用 `scripts/cleanup_screen_backfill.py` 清理：默认 dry-run 只统计行数/时间范围/`reading_uid` 范围，确认后加 `--apply` 事务删除；支持 `--created-at "YYYY-MM-DD HH:MM:SS"` 和/或 `--source` 精确匹配（当前 `reading` 表无 `source` 字段时不臆造，按代码写入特征 + `created_at` 精确匹配），不会删除其他时间或其他来源的真实读数。详见 [docs/screen-backfill-cleanup.md](../docs/screen-backfill-cleanup.md)。
- ESP32-S3 硬件代码在仓库根目录 `hardware/`，需用 Thonny 单独烧录；传感器节点与摄像头节点建议分两块板。
