# 微农云智（micro-farm）

微农园智慧农业管理平台，物联网学期实训综合项目。基于 **Python 3.10+ / Flask 3 / SQLite / 原生 HTML·CSS·JS·Canvas**，配合 ESP32-S3 传感器节点、ESP32-S3 摄像头节点和电脑端本地模拟器，完成设备上报、环境监测大屏、告警与灌溉控制、视频监控、病虫害识别、用户权限与审计的完整闭环。

线上演示地址：`http://8.210.39.250`（香港云服务器，Ubuntu + gunicorn + nginx）。

## 系统架构

```text
浏览器（数据大屏 / 管理控制台）
        │  HTTP :80
        ▼
nginx（香港 ECS）→ gunicorn + Flask（127.0.0.1:8000）→ SQLite（/opt/microfarm/data/microfarm.db）
        ▲
        │ 设备主动出站（同一套 HTTP 协议）
   ┌────┴───────────────────────────────────────┐
   │ 传感器节点 / 执行器（ESP32 或 电脑模拟器）      │
   │ 心跳 → /api/devices/heartbeat               │
   │ 遥测 → /api/telemetry/batch                 │
   │ 轮询 → /api/devices/<sn>/commands + ack     │
   └────────────────────────────────────────────┘
        ▲
        │ 摄像头（服务器主动拉流 /stream + /capture）
   电脑端统一摄像头服务（127.0.0.1:8200 本地视频 / 127.0.0.1:8100 真实 ESP32 中转）
        ▲
        │ frpc 隧道（本机 → 香港 ECS frps，远程端口仅绑定 ECS 127.0.0.1）
```

- 设备上报是**设备主动出站**，热点/局域网 NAT 不影响，可直接连香港服务器；
- 摄像头是 **Flask 主动拉流**，云端通过 frp 隧道访问电脑端统一摄像头服务，再同源代理给浏览器；HLS 播放地址按 `cam/cam1` 路径核对（`http://8.210.39.250:8888/cam/cam1/index.m3u8`，详见 `deploy/edge-kit/server/HLS_SCREEN.md`）；
- 网页端只有一套代码；管理端按 `farm_id` 管理，大屏默认汇总展示所有公开农园，不标注采集终端类型。

## 双微农园数据源

| 数据源 | 归属 | 节点与传感器 | 视频来源 |
|---|---|---|---|
| `Computer微农园`（Farm 1） | 电脑端模拟器 | 网关 `GW-001`，节点 `N-01 / N-02 / N-03`，传感器 `S-01~S-14` | 电脑本地视频（上传后自动解码为时间轴数据包） |
| `SMU微农园`（Farm 2） | 真实 ESP32-S3 硬件 | 网关 `GW-REAL`，节点 `N-REAL`，传感器 `S-31~S-35`（土壤温度/土壤湿度/空气温度/空气湿度/光照，其中土壤温湿度当前由 DHT22 替代演示） | ESP32 OV2640 定时 JPEG 直传，并保留电脑中转/直播通道 |

大屏不显示农园切换器，默认使用统一数据视图；管理端的指标、设备、告警和摄像头仍可按 `farm_id` 隔离管理。

## 功能概览

- **环境监测大屏** `/`：统一展示实时指标、趋势曲线、告警、设备状态、全部指标图表与摄像头
- **登录与权限**：会话登录、RBAC（ADMIN / MANAGER / GROWER / VIEWER）、连续失败锁定
- **微农园管理**：园区档案列表、创建、编辑、逻辑删除与多园区切换
- **设备接入**：网关、传感器节点、探头台账、心跳与 90 秒离线判定
- **数据采集**：遥测批量上传、`reading_uid` 去重、超量程标记
- **阈值与告警**：阈值规则配置、连续越界告警、恢复自动关闭、告警确认与 CSV 导出
- **看板与历史**：历史趋势、统计值、CSV 导出
- **灌溉控制**：指令下发、nonce 防重放、节点轮询执行、执行回执与任务记录
- **视频监控**：摄像头管理、MJPEG 实时流代理、抓拍保存、离线占位样式、抓拍识别
- **病虫害识别**：图片上传 / 摄像头抓拍识别与识别报告
- **系统管理**：用户新增 / 编辑 / 禁用 / 删除、角色分配、密码重置、审计日志与导出
- **电脑端模拟器**：本地面板支持传感器固定值/函数表达式/默认变化函数编辑、执行器手动控制、演示场景（正常/干旱/暴雨/高温）、大屏视图，以及本地视频上传解码与 8200~8203 分区指派

## 目录结构

```text
micro-farm/
├── README.md                 # 本文件
├── .gitignore
├── app/                      # Flask 应用（部署到 /opt/microfarm）
│   ├── app.py                # 应用入口、API、RBAC、大屏按农场聚合、摄像头代理
│   ├── db.py                 # SQLite 数据访问层与建表管理
│   ├── schema.sql            # SQLite 建表脚本（18 张业务表、视图、索引与初始角色）
│   ├── requirements.txt
│   ├── templates/            # login.html / dashboard.html / screen.html
│   ├── static/               # 样式、脚本、favicon、离线封面与视频占位图
│   ├── tests/                # pytest 用例（96 条，含模拟器、多协议链路、UI/部署与安全校验）
│   ├── tools/                # 分组初始化、frp 服务端模板（模拟器统一在 simulator/）
│   └── deploy/               # systemd 与 nginx 部署配置模板
├── hardware/                 # ESP32-S3 MicroPython 固件
│   ├── sensor/main.py        # 普中大板单板综合节点：DHT22（GPIO4，含土壤替代展示）、光敏（GPIO5）、继电器（GPIO8，10k 上拉到 3V3）、RGB（GPIO16）、OV2640 定时直传
│   ├── camera/main.py        # 独立摄像头回退（OV2640 + ST7789 网页图传）
│   └── README.md             # 接线、烧录、协议与排错说明
├── simulator/                # 电脑端本地模拟软件（独立文件夹，可直接运行或打包分发）
│   ├── 1-启动模拟器与本地视频.bat
│   ├── 2-启动frp隧道.bat
│   ├── 3-启动真实摄像头中转.bat
│   ├── computer_simulator.py # 配置驱动模拟器入口 + 本地控制面板 + 本地视频/分区视频服务
│   ├── config.yaml           # 农场/网关/节点/传感器拓扑、采样周期、量程、噪声、本地规则
│   ├── sim_*.py              # 虚拟时钟、物理模型、故障注入、场景回放、传输/协议适配器、引擎
│   ├── config_mixed.yaml     # 混合协议示例（WiFi/ZigBee/LoRa/RS485 各 2 节点）
│   ├── scenarios/            # 场景脚本（按时间轴编排，可一键回放）
│   ├── camera_service.py     # 统一摄像头协议（本地视频 / ESP32 中转共用）
│   ├── simulator_panel.html  # 本地控制面板页面（含故障注入/场景/队列缓存控制面）
│   ├── README.md             # 模拟器使用说明（功能、快捷键、frp 与排错）
│   └── frp/                  # frpc 配置模板（frpc.exe 与真实配置不入库）
└── docs/                     # 答辩 PPT、测试报告、总结报告等文档
```

## 快速开始

### 0. 一键本地演示（最简单，推荐展示用）

双击项目根目录的 **`启动演示.bat`** 即可，无需手动开多个窗口：

1. 自动初始化 SQLite 演示库（`data/microfarm.db`，不存在时自动建表并写入演示数据）；
2. 启动 Flask 后端（`http://127.0.0.1:5001`）与电脑端模拟器（面板 `http://127.0.0.1:8300`，4 路本地视频 `8200~8203`）；
3. 等待数据与 4 路视频就绪后自动打开浏览器（环境监测大屏 + 模拟器面板）；
4. 演示结束关闭黑窗口，或双击 **`停止演示.bat`**（`Ctrl+C` 也可一键停止全部服务）。

演示要点：

- 模拟器面板顶部 **「⏸ 暂停所有输出」**（或按 `P`）可一键冻结全部遥测、心跳、指令轮询回执与本地视频画面，再点 **「▶ 恢复所有输出」** 继续；暂停期间“立即上报”也会被阻止，避免演示穿帮。
- 默认账号：`admin / admin123`（管理控制台：`http://127.0.0.1:5001/dashboard`）。

### 1. 环境与依赖

项目统一使用 Conda 环境 `microfarm_env`（Python 3.14.6）：

```powershell
cd app
& "D:\SoftWare\Anaconda\anaconda\envs\microfarm_env\python.exe" -m pip install -r requirements.txt
```

电脑端模拟器做本地视频解码还需要 `opencv-python-headless`（已在 `microfarm_env` 中安装）：

```powershell
& "D:\SoftWare\Anaconda\anaconda\envs\microfarm_env\python.exe" -m pip install opencv-python-headless
```

### 2. 启动应用（SQLite）

数据库为单文件 SQLite（默认 `app/microfarm.db`），无需安装任何数据库服务：

```powershell
cd app
$env:DB_BACKEND="sqlite"
& "D:\SoftWare\Anaconda\anaconda\envs\microfarm_env\python.exe" app.py
```

Linux / macOS：

```bash
cd app
DB_BACKEND=sqlite python app.py
```

首次启动自动建表并写入演示数据。如需启用双微农园分组（`Computer微农园` / `SMU微农园`），首次启动后执行一次（幂等，可重复执行）：

```powershell
$env:DB_BACKEND="sqlite"
& "D:\SoftWare\Anaconda\anaconda\envs\microfarm_env\python.exe" tools\setup_groups.py
```

脚本会注册真实网关 `GW-REAL`、节点 `N-REAL`、传感器 `S-31~S-35`、`SMU实景摄像头`，并把 Farm 1 命名为 `Computer微农园`、新建 Farm 2 `SMU微农园`。

本机访问（仅运行平台的本机有效）：

- 环境监测大屏（首页）：`http://127.0.0.1:5001`
- 管理控制台：`http://127.0.0.1:5001/dashboard`
- 登录页：`http://127.0.0.1:5001/login`

默认端口 `5001`，可用命令行参数 `python app.py 5002` 或环境变量 `PORT` 修改。

### 3. 运行测试

测试使用临时 SQLite 数据库，每个用例独立建库，不会影响正式数据：

```powershell
cd app
& "D:\SoftWare\Anaconda\anaconda\envs\microfarm_env\python.exe" -m pytest -q tests
```

当前 98 条用例（Windows 上 94 通过、4 个环境 skipped：3 个 Unix PTY 与 1 个 systemd-analyze 检查），覆盖登录锁定、会话、RBAC、园区、设备心跳、遥测去重与阈值告警、看板、历史与 CSV、灌溉防重放与设备回执、告警确认、摄像头 CRUD 与地址规范化、用户删除规则、病虫害识别与审计，以及大屏离线摄像头清帧与设备/指标口径一致性、大屏只读与 N+1 查询合并/摄像头并发缓存冷却/历史查询合并性能回归、前端本地 Bootstrap 5/移动端适配、边缘网关 systemd 单元校验、模拟器配置驱动、物理模型、故障注入、场景回放、双角色、传输适配器、控制面 API、一键暂停所有输出（遥测/心跳/指令/视频冻结）和多协议链路（WiFi/ZigBee/LoRa/RS485）等场景。

## 硬件与本地模拟

- **ESP32 大板单板综合节点**：`hardware/sensor/main.py`，普中 ESP32-S3 AI 机器视觉大板，节点 `N-REAL`（`SMU微农园`，Farm 2），上报 `S-31~S-35`；DHT22 接 GPIO4（S-31/S-32 为替代演示，S-33/S-34 为空气温湿度），光敏 AO 接 GPIO5，继电器 REL/IN 接 GPIO8 并经 10kΩ 上拉到 3V3，RGB WS 接 GPIO16，OV2640 每 5 秒抓拍 JPEG 直传；烧录前在顶部填入本机 WiFi、`SERVER_URL`、`CAMERA_ID`、`CAMERA_TOKEN`（仓库只保留占位符）
- **独立摄像头回退**：`hardware/camera/main.py`（OV2640 + ST7789），提供 `http://<IP>:81/stream` 与 `http://<IP>/capture`；单板综合固件运行时不要再同时运行该脚本
- **接线、烧录与接口协议**：见 `hardware/README.md`
- **电脑端模拟器（`simulator/` 文件夹，详见 [simulator/README.md](simulator/README.md)）**：
  - 双击 `1-启动模拟器与本地视频.bat`：启动模拟器面板（`http://127.0.0.1:8300`）与本地视频摄像头服务（`http://127.0.0.1:8200`）
  - 面板支持传感器固定值/函数表达式/默认变化函数、执行器自动/手动、演示场景（正常/干旱/暴雨/高温，快捷键 `1~4`）、大屏视图、拖拽上传视频并解码
  - 面板顶部「暂停所有输出」（快捷键 `P`）可一键冻结遥测、心跳、指令轮询/回执和 4 路视频画面，再点「恢复所有输出」继续演示
  - 视频可指派到全景 `8200`、A区 `8201`、B区 `8202`、温室 `8203`，重启后自动恢复分区视频
  - 双击 `2-启动frp隧道.bat`：把本机 `8100`（真实摄像头中转）与 `8200~8203`（全景/分区视频）映射到云服务器 `127.0.0.1`，模板已配置 `transport.poolCount = 32`
  - 双击 `3-启动真实摄像头中转.bat`：输入 ESP32 摄像头 IP，启动真实摄像头中转服务
  - 默认平台地址为 `http://8.210.39.250`，可在启动前设置环境变量 `SERVER_URL` 覆盖
  - 运行环境统一为 `microfarm_env`，启动脚本优先使用环境变量 `PY`，默认内置解释器路径，找不到时回退 `python`
- **frp 内网穿透**：仓库仅保留 `*.toml.example` 模板与 `frps.service`；本地 `frpc.toml`、`frpc.exe`、视频与日志已忽略，使用前按模板填写服务器地址与 token

## 云端部署

当前线上部署在香港 ECS（Ubuntu 22.04，`/opt/microfarm`）：

- **应用**：systemd 服务 `microfarm`，gunicorn `1 worker × 8 threads` 监听 `127.0.0.1:8000`，环境变量 `DB_BACKEND=sqlite`、`DB_PATH=/opt/microfarm/data/microfarm.db`、`UPLOAD_DIR=/opt/microfarm/uploads`，配置见 `app/deploy/microfarm.service`
- **反向代理**：nginx 监听 80 端口，关闭代理缓冲与长超时以支持 MJPEG 流，配置见 `app/deploy/nginx-microfarm.conf`
- **frp 服务端**：systemd 服务 `frps`，配置 `/opt/frp/frps.toml`（模板见 `app/tools/frp/frps.toml.example`），映射端口 `8100` / `8200` 仅绑定 ECS 的 `127.0.0.1`
- **安全组**：入方向放行 TCP 80（网页）与 7000（frp 隧道）

部署前请按实际服务器路径、域名和密钥调整配置。

## 项目文档

- [实验10 项目答辩 PPT](docs/实验10-项目答辩.pptx) / [PDF](docs/实验10-项目答辩.pdf)
- [实验10 系统实现测试和总结实验报告](docs/实验10-系统实现测试和总结实验报告.pdf)
- [实验10 系统测试报告](docs/实验10-系统测试报告.pdf)
- [期末汇报文档](docs/期末汇报文档.docx)

## 安全说明

- 仓库不包含 frp token、WiFi 密码、SSH 私钥等敏感信息；本地 `frpc.toml`、日志、上传视频与可执行文件均被 `.gitignore` 排除，相关位置只提供 `.example` 模板与占位符
- 默认服务器地址为课程演示实例地址，复用到自己的服务器时请修改 `simulator/`、固件中的 `SERVER_URL` 及 `frpc/frps` 配置
- 病虫害识别在演示环境中使用文件名规则模拟置信度，真实部署时可替换为本地 AI 推理服务
- 遥测接口按 `reading_uid = node_sn:sensor_code:ts` 去重，模拟网关断点续传；固件不再携带本地时间戳，由服务器统一写入当前时间
- 灌溉指令使用 `nonce` 唯一约束防重放，网关离线或心跳超过 90 秒时拒绝下发
- 摄像头服务仅监听本机，云端通过 frp 隧道本机回环访问，不直接在公网暴露摄像头端口

## License

本项目采用 [MIT License](LICENSE) 开源协议，Copyright (c) 2026 lsyalsy。
