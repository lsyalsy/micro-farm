# 微农云智（micro-farm）

微农园智慧农业管理平台（物联网课程综合项目，v1.2.0 归档版）。基于 **Python 3.10+ / Flask 3 / SQLite / 原生 HTML·CSS·JS·Canvas**，配合 ESP32-S3 传感器节点、ESP32-S3 摄像头节点、电脑端本地模拟器与边缘网关，完成设备上报、环境监测大屏、告警与灌溉控制、视频监控、病虫害识别、用户权限与审计的完整闭环。

> v1.1.0 新增 **双路视频 + LL-HLS**：USB 直播固定 `8200 -> cam/cam1`，模拟器上传/指派画面走 `8210 视频中枢 -> cam/cam2`；大屏默认同时展示 `USB` 与 `指派` 两张 HLS 卡片（可配、单路兼容），推流脚本带 20 秒无新帧/发送队列卡死看门狗。
> v1.1.1 **默认关闭大屏演示补点**（`SCREEN_BACKFILL_ENABLED=0`）：启动/重载/健康检查/大屏 GET 不再写入假读数；仅显式开启演示开关时按 `SCREEN_BACKFILL_MINUTES`（默认 61）补点。历史 793 条补点可用 `scripts/cleanup_screen_backfill.py` 先 dry-run 再清理（见 [docs/screen-backfill-cleanup.md](docs/screen-backfill-cleanup.md)）。
> v1.2.0 **归档版 / 完全合成脱敏样例数据**：新增 `samples/microfarm-sample.db`（不含任何生产数据/真实凭据/上传文件）与可复现生成脚本 `scripts/build_sample_db.py`；启动方式与演示账号见 [samples/README.md](samples/README.md)，归档边界见 [docs/archive-sample-data.md](docs/archive-sample-data.md)。

- 完整文档索引：[docs/README.md](docs/README.md)
- 学校 Ubuntu 服务器一键部署：[deploy/school-server/README.md](deploy/school-server/README.md)
- 开源协议：[MIT License](LICENSE)

## 系统架构

```text
浏览器（环境监测大屏 / 管理控制台）
        │  HTTP :80（nginx 反向代理，同源 /hls/ 预留）
        ▼
gunicorn + Flask（仅监听 127.0.0.1:8000）→ SQLite（单文件，默认 app/microfarm.db）
        ▲
        │ 设备主动出站（统一 HTTP 协议，支持 DEVICE_API_TOKEN 鉴权）
   ┌────┴──────────────────────────────────────────────┐
   │ 传感器节点 / 执行器（ESP32-S3 或 电脑模拟器）          │
   │ 心跳 → POST /api/devices/heartbeat                 │
   │ 遥测 → POST /api/telemetry/batch                   │
   │ 轮询 → GET  /api/devices/<sn>/commands + ack       │
   └────────────────────────────────────────────────────┘
        ▲
        │ 数据：Windows 模拟器 → Ubuntu VM 边缘网关（HTTP 主动推送，SQLite 离线队列）
        │ 视频：Windows USB 直播 8200 → VM FFmpeg → 云端 RTSP cam/cam1 ┐
        │       Windows 视频中枢 8210 → VM FFmpeg → 云端 RTSP cam/cam2 ┴→ MediaMTX LL-HLS(8888)
        │ 备选：ESP32 定时 JPEG 直传 / 普通 MJPEG 同源代理（本机调试）
```

- 设备上报为**设备主动出站**，热点/局域网 NAT 不影响，可直接连接服务器；边缘网关先写 SQLite 队列再主动转发云端；
- 视频当前链路为 **Windows 双路 MJPEG（USB 直播 8200 / 指派画面 8210，分区 8201~8203 保留）→ Ubuntu VM 双 FFmpeg 推流 → 云端 MediaMTX RTSP（cam/cam1、cam/cam2）→ LL-HLS → 大屏双卡片**；另支持 ESP32 定时 JPEG 直传（独立 `CAMERA_TOKEN`）与普通 MJPEG 同源代理；
- **FRP 已废弃**：仓库不再提供 frpc/frps 模板、隧道启动脚本，运行时不依赖任何内网穿透配置；迁移方式见下文「FRP 已废弃与迁移方式」；
- 大屏默认汇总展示所有**公开**农园；管理端按 `farm_id` 隔离，非管理员仅能访问公开或自有园区；
- 电脑端模拟器支持配置驱动、物理模型、故障注入、场景回放与 WiFi/ZigBee/LoRa/RS485 多协议链路仿真。

## 功能概览

- **环境监测大屏** `/`：实时指标、趋势曲线、告警、设备状态、全部指标图表、摄像头与 HLS 卡片
- **登录与权限**：会话登录、RBAC（ADMIN / MANAGER / GROWER / VIEWER）、连续失败锁定
- **微农园管理**：园区档案列表、创建、编辑、逻辑删除；公开/私有与所有者隔离
- **设备接入**：网关、传感器节点、探头台账、心跳与 90 秒离线判定
- **数据采集**：遥测批量上传、`reading_uid` 去重、超量程标记、设备接口可选 Token 鉴权
- **阈值与告警**：阈值规则配置、连续越界告警、恢复自动关闭、告警确认/关闭与 CSV 导出
- **看板与历史**：历史趋势、统计值、全部指标序列与 CSV 导出
- **灌溉控制**：指令下发、nonce 防重放、节点轮询执行、执行回执、任务取消与可选液位保护
- **视频监控**：摄像头管理、MJPEG 实时流代理、直传最新帧、抓拍保存、离线占位、抓拍识别；大屏支持 USB/指派两张独立 HLS 卡片（LL-HLS 可开关、断流占位、自动重连）
- **病虫害识别**：图片上传 / 摄像头抓拍识别与识别报告（演示环境按文件名规则模拟置信度）
- **系统管理**：用户新增/编辑/禁用/删除、角色分配、密码重置、审计日志与导出、SQLite 在线备份
- **电脑端模拟器**：配置驱动、传感器固定值/函数表达式、执行器手动控制、演示场景、故障注入、多协议链路、本地视频服务与一键暂停
- **边缘网关**：VM 边缘网关（SQLite 离线队列、断点续传、鉴权、透传），支持 systemd 托管
- **部署与运维**：`deploy/school-server/` 一键安装/升级、systemd + nginx、备份/恢复、健康检查、离线 wheel 安装

## 目录结构

```text
micro-farm/
├── README.md
├── LICENSE                     # MIT License
├── .gitignore
├── .github/workflows/tests.yml # CI：Python 3.10 / 3.12 全量 pytest
├── start_demo.py               # Windows 一键本地演示启动器（配合 启动演示.bat）
├── 启动演示.bat / 停止演示.bat
├── app/                        # Flask 应用
│   ├── app.py                  # 应用入口、API、RBAC、大屏聚合、摄像头代理、安全校验
│   ├── db.py                   # SQLite 数据访问层与建表管理（兼容 SQL Server 方言转换）
│   ├── schema.sql              # SQLite 建表脚本（业务表、视图、索引与初始角色/权限）
│   ├── requirements.txt        # 直接依赖
│   ├── requirements.lock       # 锁定依赖（pip freeze，兼容 Python 3.10/3.12）
│   ├── templates/              # screen.html / login.html / dashboard.html / ops.html
│   ├── static/                 # 样式、脚本、本地 Bootstrap 5、HLS 播放器、离线占位图
│   ├── tests/                  # pytest 用例（170 条，临时 SQLite，不依赖外部服务）
│   ├── tools/                  # 分组初始化、夜间检查点等辅助工具
│   └── deploy/                 # 历史演示环境 systemd / nginx 模板
├── deploy/
│   ├── school-server/          # 学校 Ubuntu 服务器一键部署套件（推荐部署入口）
│   ├── edge-kit/               # VM 边缘网关、推流、MediaMTX / HLS 配置与测试
│   └── demo-kit/               # 本地宿主机 + Ubuntu VM 演示启动套件
├── samples/
│   ├── microfarm-sample.db     # 完全合成脱敏样例库（2 示例农场/2 节点/13 传感器/3757 读数；不含生产数据）
│   └── README.md               # 样例库用途、启动方式、演示账号 demo / Demo@12345、重置方法
├── scripts/
│   ├── export_wheels.sh        # 导出离线 wheel 缓存
│   ├── install_offline.sh      # 离线 wheel 安装（调用 school-server/install.sh）
│   ├── cleanup_screen_backfill.py # 安全清理历史大屏演示补点（默认 dry-run）
│   ├── build_sample_db.py      # 从临时空库生成完全合成脱敏样例库（固定随机种子）
│   └── build_release.sh        # 从干净克隆构建源码发布 zip 并校验（含 samples/）
├── hardware/                   # ESP32-S3 MicroPython 固件（sensor / camera / relay）
├── wokwi/                      # Wokwi ESP32-S3 仿真工程与共享模块同步脚本
├── simulator/                  # 电脑端本地模拟器（配置驱动、故障注入、多协议链路、摄像头服务）
└── docs/                       # 文档索引、引脚图、Runbook、测试报告、答辩材料与截图
```

## 快速开始

### 方式 A：Windows 一键本地演示

双击项目根目录的 **`启动演示.bat`**（脚本调用 `start_demo.py`）：

1. 自动初始化 SQLite 演示库（`data/microfarm.db`，不存在时自动建表并写入演示数据）；
2. 启动 Flask 后端（`http://127.0.0.1:5001`）与电脑端模拟器（面板 `http://127.0.0.1:8300`，本地演示 4 路视频 `8200~8203`）；
3. 等待数据与 4 路视频就绪后自动打开浏览器（大屏 + 模拟器面板）；
4. 结束时可关闭窗口或双击 **`停止演示.bat`**。

> **真实 USB 摄像头 + 上传/指派双路演示**：双击 `simulator/1-启动模拟器与本地视频.bat`（已默认 `--no-video --video-hub`）。真实 USB 摄像头服务继续占用 `8200`（模拟器不占用、不重启），模拟器在 `8210` 启动视频中枢提供上传/载入/指派画面；面板 `http://127.0.0.1:8300` 中“USB 直播 8200（外部）”与“指派画面 8210”分开展示。详见 [双路视频快速上手](#双路视频与-ll-hls)。

### 方式 B：Linux / macOS / Windows 手动启动

```bash
python3 -m venv .venv
. .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r app/requirements.txt

cd app
DB_BACKEND=sqlite python app.py
# 浏览器访问 http://127.0.0.1:5001
```

首次启动会自动建表并写入演示数据（SQLite 文件默认 `app/microfarm.db`，可用 `DB_PATH` 修改）。如需启用双微农园分组（`Computer微农园` / `SMU微农园`），首次启动后执行一次（幂等）：

```bash
cd app
DB_BACKEND=sqlite python tools/setup_groups.py
```

默认端口 `5001`，可用命令行参数 `python app.py 5002` 或环境变量 `PORT` 修改。

### 方式 C：学校 Ubuntu 服务器部署

```bash
cd deploy/school-server
sudo ./install.sh --prefix /opt/micro-farm --port 8000
/opt/micro-farm/bin/verify.sh
```

脚本会创建独立 venv、优先按 `app/requirements.lock` 安装依赖、初始化 SQLite、随机生成 `.env` 密钥（权限 600）、渲染并安装 systemd 与 nginx 配置。详见 [deploy/school-server/README.md](deploy/school-server/README.md)；离线环境可先用 `scripts/export_wheels.sh` 导出 wheel，再用 `scripts/install_offline.sh` 安装。

## 项目归档与样例数据

仓库为课程项目归档版（`v1.2.0`），提供一份**完全合成、脱敏的样例数据库** `samples/microfarm-sample.db`（约 1.2 MB）：

- 内容：2 个示例农场（`示例农场 A/B`）、2 个示例节点/网关、13 个传感器、24 小时 5 分钟间隔读数 **3757 行**、7 条阈值规则、4 条合成告警、4 条合成灌溉任务/回执；`audit_log`、`camera`、`video_record`、`pest_report` 为空表；
- 唯一账号：`demo` / `Demo@12345`（角色 ADMIN，仅本地演示；上线前必须修改/删除）；
- **生产数据不在仓库中**：生产/学校部署数据库、真实 `audit_log` 审计日志、上传文件/抓拍图片/录像、真实用户名/手机号、真实 IP/域名、摄像头/设备/推流凭据均未包含在仓库或样例库中；
- 本地启动（建议先复制样例库到临时目录，避免应用写入 WAL/审计日志影响仓库文件）：

  ```bash
  cp samples/microfarm-sample.db /tmp/microfarm-sample.db
  mkdir -p /tmp/microfarm-uploads
  cd app
  DB_BACKEND=sqlite DB_PATH=/tmp/microfarm-sample.db UPLOAD_DIR=/tmp/microfarm-uploads \
  SCREEN_BACKFILL_ENABLED=0 python app.py
  # 打开 http://127.0.0.1:5001/screen ，演示账号 demo / Demo@12345
  ```

- 重置/重新生成：`python3 scripts/build_sample_db.py` 或 `git checkout -- samples/microfarm-sample.db`；
- 详见 [samples/README.md](samples/README.md) 与 [docs/archive-sample-data.md](docs/archive-sample-data.md)。

## 默认账号与修改方式

首次初始化（演示数据）会创建以下账号：

| 账号 | 默认密码 | 角色 |
|---|---|---|
| `admin` | `admin123` | ADMIN（系统管理员） |
| `manager` | `manager123` | MANAGER（园区负责人） |
| `grower` | `grower123` | GROWER（种植者） |
| `viewer` | `viewer123` | VIEWER（普通用户） |

修改方式（任选其一）：

1. 登录后访问 `/dashboard` → 用户菜单 → 修改密码（至少 8 位且同时包含字母和数字）；
2. 管理员在“用户管理”中重置任意用户密码；
3. 服务器部署可在初始化时设置 `MICROFARM_ADMIN_PASSWORD`，或执行：

```bash
<prefix>/venv/bin/python <prefix>/bin/bootstrap_db.py \
  --app-dir <prefix>/app --env-file <prefix>/.env \
  --demo --reset-admin-password --admin-password '新密码至少8位含字母数字'
```

> 默认账号仅用于课程演示；公网或学校服务器部署后请立即改密，并按需设置 `SESSION_COOKIE_SECURE=1`（HTTPS）。

## 测试

```bash
cd app
TEST_DB_BACKEND=sqlite pytest -q
```

- 测试统一使用临时 SQLite 数据库，不连接外部服务；当前共 **170 条**用例，Linux 下全部通过（约 2 分钟；含双路视频 8200 占用/8210 取流、多 HLS 卡片与 LL-HLS 开关、推流看门狗假 ffmpeg 杀进程重启、大屏补点默认关闭/演示开启/清理脚本 dry-run 与 --apply 精确删除，以及样例库完整性/脱敏/登录大屏冒烟等回归）；
- 覆盖登录锁定、会话与 Cookie 安全项、RBAC、跨农园越权隔离、设备接口 Token 鉴权、上传魔数/大小限制、摄像头 SSRF（元数据/重定向）防护、XSS 转义、园区/设备/遥测/阈值告警、看板/历史/CSV、灌溉防重放与设备回执、直传摄像头 Token/最新帧/断线保留、用户管理与删除规则、病虫害识别、审计与 SQL 注入；
- 另含模拟器配置/物理模型/故障注入/场景回放、LoRa/ZigBee/RS485/WiFi 多协议链路、边缘网关队列与鉴权、systemd 单元与 Wokwi 引脚一致性测试，以及运行时/默认启动脚本不再引用 FRP 的回归测试；
- 部分 Unix PTY / systemd 相关用例在 Windows 上会自动跳过；
- CI 配置见 [.github/workflows/tests.yml](.github/workflows/tests.yml)（Python 3.10 与 3.12）。

## 硬件与本地模拟

- **ESP32-S3 单板综合节点**：`hardware/sensor/main.py`，节点 `N-REAL`（`SMU微农园`，Farm 2），上报 `S-31~S-35`；DHT22 接 GPIO4、光敏 AO 接 GPIO5、继电器 REL/IN 接 GPIO8（10kΩ 上拉到 3V3）、RGB 接 GPIO16，OV2640 定时抓拍直传。烧录前填写 WiFi、`SERVER_URL`、`CAMERA_ID`、`CAMERA_TOKEN`，启用设备鉴权时填写 `DEVICE_TOKEN`（仓库只保留占位符）。
- **独立摄像头回退**：`hardware/camera/main.py`（OV2640 + ST7789），提供 `http://<IP>:81/stream` 与 `http://<IP>/capture`。
- **接线、烧录与协议**：见 [hardware/README.md](hardware/README.md) 与 [docs/hardware-pinmap.md](docs/hardware-pinmap.md)。
- **Wokwi 仿真**：见 [wokwi/README.md](wokwi/README.md)。
- **电脑端模拟器**：见 [simulator/README.md](simulator/README.md)；支持配置驱动、故障注入、场景回放、多协议链路与本地视频服务；启动前可设置 `DEVICE_API_TOKEN` 以匹配服务端设备鉴权。
- **FRP 已废弃**：`simulator/frp/`、`simulator/2-启动frp隧道.bat`、`app/tools/frp/` 已删除；当前数据与视频均通过边缘网关/FFmpeg 主动出站，详见下一节。

## 双路视频与 LL-HLS

### Windows 启动顺序（真实 USB 摄像头占用 8200）

1. 先启动真实 USB 摄像头服务（保持 `8200`、云端路径 `cam/cam1` 不变；模拟器不会抢占或结束该进程）；
2. 双击 `simulator/1-启动模拟器与本地视频.bat`，等价命令：
   ```powershell
   cd simulator
   python computer_simulator.py --url http://8.210.39.250 --no-video --video-hub
   # 可选：--video-hub-port 8210（默认）、--video-hub-host 0.0.0.0（默认，供 VM 拉流）
   ```
3. 打开面板 `http://127.0.0.1:8300`：拖拽上传视频 → 指派到“全景 / 指派画面（8210）”或分区 `8201~8203`；
4. 校验本机：
   - USB 直播：`http://127.0.0.1:8200/health`、`http://127.0.0.1:8200/stream?c=1`
   - 指派画面：`http://127.0.0.1:8210/health`、`http://127.0.0.1:8210/stream?c=1`
   - 面板状态：`http://127.0.0.1:8300/api/video/zones`（`mode=hub`、`hub_port=8210`、`usb_port=8200`）

> 旧版不带 `--video-hub` 时仍保持原单视频模式（模拟器绑定 `--video-port`，默认 8200）；若 8200 被外部服务占用只打印警告并继续运行，不会退出或杀外部进程，但不会有指派画面流。双路场景请使用 `--no-video --video-hub`。

### 云端大屏双卡片与 LL-HLS

- 大屏 `/api/screen/dashboard` 默认返回两路 HLS：`USB:cam/cam1`、`指派:cam/cam2`（`hls_streams`，同时保留旧 `hls` 首路兼容）。
- 前端页面预置两张独立卡片（`#hlsCard`、`#hlsCard2`），各自 hls.js 实例、断流占位与重连定时器，页面销毁时统一清理；支持原生 HLS 回退。
- 环境变量：
  - `SCREEN_HLS_STREAMS`：逗号分隔完整覆盖，如 `USB=cam/cam1,指派=cam/cam2`；只写一路即单卡片模式；
  - `SCREEN_HLS_USB_PATH` / `SCREEN_HLS_HUB_PATH`：分别配置 USB/指派路径（`SCREEN_HLS_HUB_PATH=` 留空可关闭第二路）；
  - 旧 `SCREEN_HLS_PATH` 仍按单路兼容模式生效；
  - `SCREEN_HLS_LLHLS=0`：关闭 LL-HLS（hls.js 回退 `lowLatencyMode=false`、`liveSyncDurationCount=2`）。
- 仓库 `deploy/edge-kit/server/mediamtx.yml` 模板已设 `hlsVariant: lowLatency`（LL-HLS，需 `hlsSegmentCount >= 7`），hls.js 默认 `lowLatencyMode: true`、`liveSyncDurationCount: 1`，目标延迟 1~3 秒；若现场网络/浏览器不稳定，可将服务端改回 `hlsVariant: mpegts` 并设置 `SCREEN_HLS_LLHLS=0`（普通 HLS 仍可播放，延迟约 4~8 秒）。
- 本地沙箱实测（MediaMTX v1.22.1 `lowLatency` + Chrome 157 无头 + 640×480@8fps/2s GOP，loopback）端到端延迟约 **2.22~2.32 秒（中位 2.27 秒）**；生产服务器需管理员启用 LL-HLS 后以现场网络实测为准。
- **本次未修改现网服务器/MediaMTX/nginx**；现网 MediaMTX 是否启用 LL-HLS 由管理员按仓库模板单独变更，前端对两种模式均兼容。

### Ubuntu VM 更新与验证（一条命令安装两个推流服务）

```bash
cd ~/edge-kit
# 更新代码后，编辑 video/video.env：保留 PUBLISH_USER/PUBLISH_PASS/RTSP_BASE_URL，
# 按需设置 WIN_HOST、HUB_WIN_PORT=8210、HUB_STREAM_PATH=cam/cam2（默认已含）
sudo ./systemd/install_services.sh "$(pwd)" edge
sudo systemctl restart microfarm-gateway microfarm-pushcamera microfarm-pushcamera-hub
systemctl status microfarm-gateway microfarm-pushcamera microfarm-pushcamera-hub --no-pager
journalctl -u microfarm-pushcamera -u microfarm-pushcamera-hub -f -n 50
```

- 双路：`microfarm-pushcamera.service`（`8200 -> cam/cam1`）与 `microfarm-pushcamera-hub.service`（`8210 -> cam/cam2`），共享 `video.env` 凭据，hub 角色使用 `HUB_*` 参数。
- `push_camera.sh` 内置 20 秒看门狗：`WATCHDOG_TIMEOUT` 内没有新帧或进度停滞会终止并重启 FFmpeg；日志中的 URL 凭据统一脱敏为 `rtsp://***@...`。
- 云端验证 URL：
  - USB：`http://8.210.39.250:8888/cam/cam1/index.m3u8`
  - 指派：`http://8.210.39.250:8888/cam/cam2/index.m3u8`
  - 大屏：`http://8.210.39.250/`（应同时出现 USB 与指派两张 HLS 卡片）

> 详细排错、`HUB_*` 参数与 LL-HLS 回退见 [deploy/edge-kit/README.md](deploy/edge-kit/README.md)、[simulator/README.md](simulator/README.md) 与 [app/README.md](app/README.md)。

## FRP 已废弃与迁移方式

按最新 PPT 规划，**FRP 内网穿透方案已废弃**；仓库不再包含 frpc/frps 模板、服务单元或隧道启动脚本，运行时与默认启动脚本也不调用 frpc/frps。

当前替代链路：

- **数据链路**：Windows 模拟器（或设备）→ Ubuntu VM 边缘网关（`deploy/edge-kit/gateway`，先写 SQLite 离线队列）→ 云端 Flask HTTP 主动推送；
- **视频链路**：Windows USB 直播 `8200`（`cam/cam1`）与指派画面 `8210`（`cam/cam2`）→ Ubuntu VM 双 FFmpeg（`deploy/edge-kit/video/push_camera.sh`，`PUSH_ROLE=hub`）→ 云端 MediaMTX RTSP（`8554`，鉴权）→ LL-HLS（`8888` 或 nginx 同源 `/hls/` 反代）；分区 `8201~8203` 保留；
- **备选链路**：ESP32 定时 JPEG 直传（`hardware/camera/upload_main.py` 或单板综合固件，独立 `CAMERA_TOKEN`）；本机调试可直接使用 MJPEG 同源代理。

迁移步骤：

1. 不再复制或启动 frpc/frps 配置与隧道脚本；旧 `simulator/2-启动frp隧道.bat`、`simulator/frp/`、`app/tools/frp/` 已从仓库移除；
2. 数据侧：在 VM 部署 `deploy/edge-kit/gateway` 并启动 `run_gateway.sh` 或 systemd 服务，将模拟器/设备的 `SERVER_URL` 指向 VM 网关（默认 `:8080`），由网关统一主动转发云端；
3. 视频侧：按 `deploy/edge-kit/video/video.env.example` 配置 `video.env`，运行 `deploy/edge-kit/video/push_camera.sh` 将 Windows MJPEG 拉流转 H.264 推送到云端 MediaMTX，按 `deploy/edge-kit/server/HLS_SCREEN.md` 接入大屏 HLS；
4. 如仍使用 `SMU实景摄像头` 旧记录，重新执行 `python tools/setup_groups.py` 可把旧的 `127.0.0.1:8100` 本机中转地址迁移为 ESP32 直传模式（保留已有 Token）；
5. 生产 ECS 上原 `frps` 服务属于历史运维状态，本次仅清理仓库代码与文档、未操作服务器；如需下线请由运维按变更流程单独处理。

## 环境变量（常用）

| 变量 | 默认值 | 说明 |
|---|---|---|
| `DB_BACKEND` | `sqlite` | 数据库后端；本项目默认 SQLite |
| `DB_PATH` | `app/microfarm.db` | SQLite 数据文件路径 |
| `UPLOAD_DIR` | `app/uploads` | 摄像头抓拍与病虫害图片目录 |
| `SECRET_KEY` | 首次启动随机生成并持久化到 `instance/secret_key`（权限 600） | 会话签名密钥；生产建议在 `.env` 显式设置 |
| `SESSION_COOKIE_HTTPONLY` | `1` | 会话 Cookie HttpOnly |
| `SESSION_COOKIE_SECURE` | `0` | HTTPS 部署时设为 `1` |
| `SESSION_COOKIE_SAMESITE` | `Lax` | 会话 Cookie SameSite |
| `MAX_CONTENT_LENGTH` | `16777216`（16MB） | 全局请求体上限，需与 nginx `client_max_body_size` 一致 |
| `DEVICE_API_TOKEN` | 空（本地演示不校验） | 设置后设备心跳/遥测/指令接口必须携带 Bearer 或 `X-Device-Token`；学校部署默认随机生成 |
| `SCREEN_HLS_STREAMS` | `USB=cam/cam1,指派=cam/cam2`（代码默认） | 大屏多路 HLS 完整覆盖（逗号分隔 `标签=路径` 或 `路径`）；只写一路即单卡片 |
| `SCREEN_HLS_USB_PATH` / `SCREEN_HLS_HUB_PATH` | `cam/cam1` / `cam/cam2` | 分别覆盖 USB/指派路径；`SCREEN_HLS_HUB_PATH=` 留空关闭第二路 |
| `SCREEN_HLS_PATH` | 未设置 | 旧版单路兼容变量：显式设置（含空值）时只展示这一路 |
| `SCREEN_HLS_LLHLS` | `1` | `0` 时前端回退普通 HLS（`lowLatencyMode=false`、`liveSyncDurationCount=2`） |
| `SCREEN_BACKFILL_ENABLED` | `0`（关闭） | 大屏演示补点开关；仅显式设为 `1` 时启动才调用 `ensure_screen_data` 补演示读数；生产/学校部署不要开启 |
| `SCREEN_BACKFILL_MINUTES` | `61` | 仅补点开启时生效：补点近 N 分钟（默认 61 = 当前分钟 + 前 60 分钟，13 个传感器共 793 条） |
| `CAMERA_BLOCK_PRIVATE_NETWORKS` | `0` | 设为 `1` 时禁止配置内网/回环摄像头地址（云元数据地址始终拦截） |
| `DATA_FRESH_SECONDS` | `180` | 大屏实时数据新鲜度阈值 |
| `PORT` | `5001`（直接运行 `app.py`） | 本地监听端口；systemd 部署由 `--port` 渲染为 `127.0.0.1:<port>` |

## 安全说明

- 仓库不包含真实 Token、WiFi 密码、SSH 私钥、`.env`、数据库、上传文件或 wheel；相关位置只提供 `.example` 模板与占位符；
- 未配置 `SECRET_KEY` 时自动生成随机密钥并持久化（权限 600），不会使用固定默认密钥；
- 设备接口（心跳、遥测、指令轮询/回执）支持 `DEVICE_API_TOKEN` 常量时间校验；学校部署默认启用；
- 摄像头直传接口使用独立 `CAMERA_TOKEN`（仅存 SHA-256 哈希）与大小/JPEG 魔数校验；
- 摄像头地址校验始终拦截云元数据地址与元数据域名，禁止 HTTP 重定向，并可通过 `CAMERA_BLOCK_PRIVATE_NETWORKS=1` 进一步限制内网访问；
- 上传文件按魔数识别 JPG/PNG 并随机命名；`/uploads/` 需要登录；病虫害图片与抓拍受登录保护；
- 园区数据按管理员/所有者/公开范围隔离，跨农园读写越权返回 403；前端动态字段统一转义，统一 JSON 错误不泄露堆栈；
- 登录密码使用 PBKDF2-SHA256 加盐哈希，连续失败 5 次锁定 15 分钟。

## 已知限制

- 病虫害识别为课程演示实现（按文件名规则模拟置信度），未接入真实 AI 模型；
- SQLite 为单文件数据库，适合课程/小规模部署；gunicorn 默认 `1 worker × 16 threads`，不支持多实例共享同一 SQLite 文件写入；
- 设备接口在未配置 `DEVICE_API_TOKEN` 时保持开放以兼容本地一键演示；学校/公网部署请使用 `deploy/school-server/install.sh` 自动启用；
- 摄像头默认允许局域网地址（便于 ESP32/本地视频源演示），对不可信网络请设置 `CAMERA_BLOCK_PRIVATE_NETWORKS=1`；
- 大屏演示补点默认关闭：空库/过期数据只显示空或过期状态，不会自动造数；本地演示如需补点请显式设置 `SCREEN_BACKFILL_ENABLED=1`（可配 `SCREEN_BACKFILL_MINUTES`，默认 61）；学校/生产部署不要开启，已有历史补点可用 `python3 scripts/cleanup_screen_backfill.py --db <DB> --created-at "<写入时间>"` 先 dry-run 再 `--apply` 清理，详见 [docs/screen-backfill-cleanup.md](docs/screen-backfill-cleanup.md)；
- `/api/weather` 依赖外部 open-meteo，离线时自动回退到本站传感器最新读数；
- HLS 直播需自行接入 MediaMTX 等流媒体服务，nginx 配置仅保留 `/hls/` 反代占位（继续用 `/hls/` 同源代理时需同时反代 `cam/cam1` 与 `cam/cam2`）；
- LL-HLS 需要 MediaMTX `hlsVariant: lowLatency` 与支持 LL-HLS 的 hls.js/Safari；模板已配置但生产 MediaMTX 需管理员单独更新。若网络抖动/浏览器兼容性不佳，用 `SCREEN_HLS_LLHLS=0` 与服务端 `hlsVariant: mpegts` 回退普通 HLS（延迟约 4~8 秒）；
- FRP 已废弃，但生产 ECS 上历史 `frps` 服务是否仍运行取决于运维现状；仓库代码与部署链路均不再依赖该服务；
- 会话为 Flask 签名 Cookie，禁用/降权用户不会立即踢出已登录会话（默认会话有效期 2 小时，可通过重新登录或缩短有效期控制）；
- 默认演示账号密码为公开约定值，部署后必须立即修改。

## License

本项目采用 [MIT License](LICENSE) 开源协议，Copyright (c) 2026 lsyalsy。
