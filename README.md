# 微农云智（micro-farm）

微农园智慧农业管理平台，物联网学期实训综合项目。基于 **Python 3.10+ / Flask 3 / SQL Server 2019+（可选 SQLite）/ 原生 HTML·CSS·JS·Canvas**，配合 ESP32-S3 传感器节点、ESP32-S3 摄像头节点和电脑端模拟器，完成从设备上报、环境监测大屏、告警与灌溉控制到病虫害识别、用户权限与审计的完整闭环。

## 功能概览

- **环境监测大屏** `/`：实时传感器指标、4 路视频、趋势曲线、告警与设备状态，支持多微农园切换
- **登录与权限**：会话登录、RBAC（ADMIN / MANAGER / GROWER / VIEWER）、连续失败锁定
- **微农园管理**：园区档案列表、创建、编辑、逻辑删除与多园区概况
- **设备接入**：网关、传感器节点、探头台账、心跳与 90 秒离线判定
- **数据采集**：遥测批量上传、`reading_uid` 去重、超量程标记
- **阈值与告警**：阈值规则配置、连续越界告警、恢复自动关闭、告警确认与 CSV 导出
- **看板与历史**：历史趋势、统计值、全部指标图表（折线、面积、柱状、雷达、仪表盘、风向罗盘）、CSV 导出
- **灌溉控制**：指令下发、nonce 防重放、ESP32 轮询执行、执行回执与任务记录
- **视频监控**：摄像头管理、ESP32-S3 MJPEG 实时图传代理、抓拍保存与抓拍识别
- **病虫害识别**：图片上传/摄像头抓拍识别与识别报告
- **系统管理**：用户管理、个人密码修改、审计日志与导出

## 目录结构

```text
micro-farm/
├── README.md                 # 本文件
├── .gitignore
├── app/                      # 实验10 系统实现（Flask 应用）
│   ├── app.py                # 应用入口、API、RBAC、摄像头代理
│   ├── db.py                 # SQL Server / SQLite 双后端数据访问层
│   ├── schema_sqlserver.sql  # SQL Server 建表脚本
│   ├── schema.sql            # SQLite 建表脚本
│   ├── migrate_sqlite_to_sqlserver.py
│   ├── requirements.txt
│   ├── templates/            # login.html / dashboard.html / screen.html
│   ├── static/               # 前端样式、脚本与静态资源
│   ├── tests/                # pytest 用例
│   ├── tools/                # 电脑端模拟器、摄像头中转、frp 配置模板
│   └── deploy/               # systemd 与 nginx 部署配置模板
├── hardware/                 # ESP32-S3 硬件固件
│   ├── sensor/main.py        # 传感器节点（DHT11、土壤湿度、光照、继电器）
│   ├── camera/main.py        # 摄像头节点（OV2640 + ST7789 图传）
│   └── README.md             # 接线、烧录与接口说明
├── simulator/                # 电脑端本地模拟软件（模拟器 + 本地视频服务 + 启动脚本）
└── docs/                     # 项目答辩、测试与总结汇报文档
```

## 快速开始

### 1. 安装依赖

```bash
cd app
python -m pip install -r requirements.txt
```

### 2. 启动系统

默认使用本机 SQL Server（Windows 身份验证，首次启动自动建库并写入演示数据）：

```bash
python app.py
```

没有 SQL Server 时，可切换为 SQLite 后端，无需安装数据库服务与 `pyodbc`：

```powershell
# PowerShell
$env:DB_BACKEND="sqlite"
python app.py
```

```bash
# Linux / macOS
DB_BACKEND=sqlite python app.py
```

首次启动后，如需启用真实硬件 / 电脑模拟器的双微农园分组（大屏顶部可切换 `Computer微农园` 与 `SMU微农园`），在 `app` 目录执行一次初始化脚本（幂等，可重复执行）：

```bash
python tools/setup_groups.py
```

> 脚本会注册真实网关 `GW-REAL`、节点 `N-REAL`、传感器 `S-31~S-35` 与 `SMU实景摄像头`；使用 SQLite 时请保持相同的 `DB_BACKEND` / `DB_PATH` 环境变量。

启动后在本机浏览器访问（以下为本地运行地址，仅在运行平台的本机有效）：

- 环境监测大屏（首页）：`http://127.0.0.1:5001`
- 管理控制台：`http://127.0.0.1:5001/dashboard`
- 登录页：`http://127.0.0.1:5001/login`

默认端口为 `5001`，可通过 `python app.py 5002` 或环境变量 `PORT` 修改。

### 3. 演示账号

| 账号 | 密码 | 角色 |
|---|---|---|
| admin | admin123 | 系统管理员 |
| manager | manager123 | 园区负责人 |
| grower | grower123 | 种植者 |
| viewer | viewer123 | 普通用户 |

> 公网部署前请务必修改默认密码，并通过环境变量 `SECRET_KEY` 设置固定的会话密钥。

### 4. 运行测试

```bash
cd app
python -m pytest -q
```

测试默认使用 SQL Server 的 `MicroFarmTest` 数据库（可用 `TEST_DB_NAME` 指定其他测试库），不会影响正式库。

## 硬件与本地模拟

- **ESP32 传感器节点**：`hardware/sensor/main.py`（节点 `N-REAL`，归属 `SMU微农园`，上报 `S-31~S-35`；大屏顶部切换到 `SMU微农园` 查看真实数据）
- **ESP32 摄像头节点**：`hardware/camera/main.py`（OV2640 + ST7789，平台按 `http://<IP>:81/stream` 取流、`http://<IP>/capture` 抓拍，管理端只填 IP 即可自动补全）
- **接线与烧录说明**：`hardware/README.md`，烧录前先修改文件顶部的 WiFi 账号密码与 `SERVER_URL`；首次接入前先执行一次 `python tools/setup_groups.py`
- **电脑端模拟器**：`simulator/` 目录下的启动脚本可同时启动模拟器面板（`http://127.0.0.1:8300`）与本地视频摄像头服务（`http://127.0.0.1:8200`）；通过环境变量 `SERVER_URL` 指定平台地址，默认 `http://8.210.39.250`；运行环境统一使用 Conda 的 `microfarm_env`（视频解码依赖 `opencv-python-headless`），启动脚本已内置该环境路径
- **frp 内网穿透**：仓库只提供 `*.toml.example` 模板，使用前复制为 `frpc.toml` / `frps.toml` 并填写自己的服务器地址与 token

## 云端部署

`app/deploy/` 提供部署配置模板：

- `microfarm.service`：systemd + gunicorn，默认使用 SQLite 后端与 `/opt/microfarm` 目录
- `nginx-microfarm.conf`：80 端口反向代理到 `127.0.0.1:8000`，关闭缓冲以支持 MJPEG 流

部署前请按实际服务器路径、域名和密钥调整配置。

## 项目文档

- [实验10 项目答辩 PPT](docs/实验10-项目答辩.pptx) / [PDF](docs/实验10-项目答辩.pdf)
- [实验10 系统实现测试和总结实验报告](docs/实验10-系统实现测试和总结实验报告.pdf)
- [实验10 系统测试报告](docs/实验10-系统测试报告.pdf)
- [期末汇报文档](docs/期末汇报文档.docx)

## 安全说明

- 仓库不包含任何真实服务器地址、frp token、WiFi 账号密码、数据库密码或 SSH 私钥，相关位置均已替换为占位符或 `.example` 模板
- 病虫害识别在演示环境中使用文件名规则模拟置信度，真实部署时可替换为本地 AI 推理服务
- 遥测接口按 `reading_uid = node_sn:sensor_code:ts` 去重，模拟网关断点续传
- 灌溉指令使用 `nonce` 唯一约束防重放，网关离线或心跳超过 90 秒时拒绝下发
