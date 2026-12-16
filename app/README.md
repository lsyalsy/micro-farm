# 微农云智——微农园智慧农业管理平台（课程原型）

本目录是实验10“系统实现、测试和项目收尾”的可运行代码，依据《系统设计说明书》V1.0 实现，技术栈为 **Python 3.10+ / Flask 3 / SQL Server 2019+ / 原生 HTML·CSS·JS·Canvas**。

## 1. 功能范围

- 环境监测大屏 `/`：实时传感器、4 路视频、趋势曲线、告警和设备状态
- 登录、会话与 RBAC 权限（ADMIN / MANAGER / GROWER / VIEWER），连续失败锁定
- 微农园列表、创建、编辑、逻辑删除与多园区概况
- 网关、传感器节点、探头台账、心跳与 90 秒离线判定
- 遥测批量上传、`reading_uid` 去重、超量程标记
- 阈值规则配置与连续越界告警、恢复自动关闭
- 园区看板、历史趋势、统计值、CSV 导出
- 全部指标图表：折线、面积、柱状、雷达、仪表盘、风向罗盘，大屏可向下滚动查看
- 告警列表、告警确认、告警 CSV、病虫害高置信度告警
- 灌溉指令下发、ESP32 轮询执行、执行回执与任务记录
- 摄像头管理、ESP32-S3 MJPEG 实时图传、抓拍保存、抓拍识别
- 病虫害图片上传/摄像头抓拍识别与识别报告
- 用户管理、个人密码修改、审计日志与导出
- 环境监测数据大屏 `/screen`（与首页同一页面）

## 2. 安装与运行

前置条件：本机已安装 SQL Server（默认实例即可）和 ODBC Driver 17 for SQL Server。

```bash
cd app
python -m pip install -r requirements.txt
python app.py
```

数据库连接默认使用 **Windows 身份验证**：

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `DB_SERVER` | `localhost` | SQL Server 实例 |
| `DB_NAME` | `MicroFarm` | 数据库名（首次启动自动创建） |
| `DB_DRIVER` | `ODBC Driver 17 for SQL Server` | ODBC 驱动 |
| `DB_TRUSTED_CONNECTION` | `yes` | 使用 Windows 身份 |
| `DB_USER` / `DB_PASSWORD` | 空 | 改用 SQL 登录时填写 |
| `DB_BACKEND` | `sqlserver` | 数据库后端，可选 `sqlserver` 或 `sqlite` |
| `DB_PATH` | 项目目录下 `microfarm.db` | `DB_BACKEND=sqlite` 时的数据库文件路径 |

可用环境变量覆盖，例如 `set DB_NAME=MicroFarm2 && python app.py`；
改成 SQLite 运行：`set DB_BACKEND=sqlite && python app.py`（首次启动自动用 `schema.sql` 建表并写入演示数据，无需安装 SQL Server 与 pyodbc）。

云端 Linux 部署配置见 `deploy/`：`microfarm.service`（systemd + gunicorn）与 `nginx-microfarm.conf`（80 端口反向代理）。

首次启动会自动建库、执行 `schema_sqlserver.sql`，并在空库时写入演示数据。
如需启用真实硬件 / 电脑模拟器的双微农园分组（大屏顶部可切换 `Computer微农园` 与 `SMU微农园`），首次启动后执行一次：

```bash
python tools/setup_groups.py
```

脚本会幂等注册真实网关 `GW-REAL`、节点 `N-REAL`、传感器 `S-31~S-35` 与 `SMU实景摄像头`。

如果已有旧版 `farm.db` 数据，先执行一次迁移：

```bash
python migrate_sqlite_to_sqlserver.py
```

`farm.db` 仅作为历史数据源保留，应用已不再读写它。

在本机浏览器访问（以下为本地运行地址，仅在运行平台的本机有效）：
- 环境监测大屏（首页）：`http://127.0.0.1:5001`
- 管理控制台：`http://127.0.0.1:5001/dashboard`（点击大屏右上角“登录”进入）
- 登录页：`http://127.0.0.1:5001/login`

> 默认端口为 5001（避免与本机其他课程项目的 5000 端口冲突）。
> 如需换端口：`python app.py 5002`，或 PowerShell 中先执行 `$env:PORT=5002` 再 `python app.py`。

演示账号：

| 账号 | 密码 | 角色 |
|---|---|---|
| admin | admin123 | 系统管理员 |
| manager | manager123 | 园区负责人 |
| grower | grower123 | 种植者 |
| viewer | viewer123 | 普通用户 |

## 3. 摄像头接入（ESP32-S3）

摄像头固件使用课程实验的 OV2640 图传代码，烧录后提供：

- 实时流：`http://<ESP32_IP>:81/stream`（MJPEG，课程固件）
- 单帧抓拍：`http://<ESP32_IP>/capture`（80 端口）

平台接入步骤：

1. 给摄像头板烧录仓库根目录 `hardware/camera/main.py`（先改 WiFi 名称和密码）；
2. 从 LCD 或串口记下 IP，例如 `10.201.252.185`；
3. 登录平台 → 视频监控 → 在“选择已有摄像头”里选原来的摄像头（或新建）；
4. 地址栏只填 IP 即可，平台会自动补全为 `http://IP:81/stream`；也可以直接填完整地址；
5. 保存后状态变为在线，大屏和工作台出现实时画面；
6. “抓拍保存”保存 JPEG 到 `uploads/`，“抓拍识别”直接进入病虫害识别。

> 同一路摄像头只能配置一条记录；重复地址会被拒绝（409），避免多路页面同时抢占单客户端图传。
> 平台在线探测只检查 80 端口抓拍服务，不会占用 81 端口的 MJPEG 流。
> 81 端口流不可用时，平台会自动降级为 80 端口抓拍流（约 1 帧/秒），大屏仍能看到画面；摄像头断电重启后会自动恢复 60fps。
> ESP32 图传通常只稳定支持一个客户端；大屏和管理端同时打开时如画面卡住，先关闭其中一个页面再刷新。
> 摄像头根地址 `http://IP/` 只是它的设置页，不是平台监控页；平台监控请访问 `http://127.0.0.1:5001/`。

## 4. 目录结构

```text
app/
├── app.py                      # Flask 应用、API、RBAC、演示数据、摄像头代理
├── db.py                       # SQL Server 数据访问层（Row / SQL 方言转换）
├── schema_sqlserver.sql        # SQL Server 建表脚本：18 张业务表、3 个视图、索引
├── migrate_sqlite_to_sqlserver.py  # 旧 farm.db → SQL Server 一次性迁移
├── schema.sql                  # 旧 SQLite 建表脚本（历史保留，应用不再使用）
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
│   ├── camera-offline.jpg
│   └── video1.svg ~ video4.svg
├── tests/
│   └── test_app.py      # 35 个 pytest 用例（使用 MicroFarmTest 测试库）
├── uploads/             # 病虫害图片与摄像头抓拍
└── README.md

仓库根目录 hardware/ 存放 ESP32-S3 传感器节点与摄像头节点固件，见 hardware/README.md。
```

## 5. 运行测试

```bash
cd app
python -m pytest -q
```

测试连接 SQL Server 的 `MicroFarmTest` 数据库，每个用例开始前自动清空并重建表结构，不会影响 `MicroFarm` 正式库。当前共 35 条用例，覆盖登录锁定、会话、RBAC、园区 CRUD、设备心跳、遥测去重与阈值告警、看板、历史与 CSV、灌溉防重放与设备回执、告警确认、摄像头 CRUD 与地址规范化、病虫害识别、用户管理、审计和 SQL 注入等场景。可用 `TEST_DB_NAME` 指定其他测试库。

## 6. 主要接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/`、`/screen` | 环境监测大屏（公开） |
| GET | `/login`、`/dashboard` | 登录页、管理控制台 |
| GET | `/api/session` | 当前登录状态 |
| POST | `/api/auth/login` / `logout` | 登录 / 退出 |
| GET/POST/PUT/DELETE | `/api/farms`、`/api/farms/<id>` | 园区档案 |
| GET | `/api/farms/<id>/dashboard` | 园区看板 |
| GET | `/api/farms/<id>/history` | 单指标历史趋势与统计 |
| GET | `/api/farms/<id>/history/all` | 全部指标历史序列与最新值 |
| GET | `/api/export/history.csv` | 历史 CSV |
| GET/POST | `/api/devices` | 节点列表 / 新增 |
| GET | `/api/gateways`、`/api/sensors` | 网关、传感器台账 |
| POST | `/api/devices/heartbeat` | 节点心跳（同时刷新网关） |
| POST | `/api/telemetry/batch` | 网关批量上传 |
| GET | `/api/devices/<sn>/commands` | ESP32 轮询灌溉指令 |
| POST | `/api/devices/<sn>/commands/<id>/ack` | 设备回执 running/done/failed |
| POST | `/api/control/irrigation` | 灌溉控制（nonce 防重放） |
| GET | `/api/irrigation/tasks` | 灌溉任务记录 |
| GET/POST/PUT/DELETE | `/api/cameras` | 摄像头管理与状态 |
| GET | `/api/cameras/<id>/stream` | MJPEG 代理流 |
| POST | `/api/cameras/<id>/snapshot` | 抓拍并保存 |
| GET | `/api/video-records` | 抓拍记录 |
| GET/PUT | `/api/thresholds` | 阈值规则 |
| GET/POST/PUT | `/api/users` | 用户管理 |
| POST | `/api/me/password` | 修改个人密码 |
| POST | `/api/pest/analyze` | 上传或摄像头抓拍识别 |
| GET | `/api/pest/reports` | 识别报告 |
| GET | `/api/alarms`、`/api/alarms/<id>/ack` | 告警与确认 |
| GET | `/api/export/alarms.csv` | 告警 CSV |
| GET | `/api/audit-logs`、`/api/export/audit.csv` | 审计与导出 |

## 7. 说明

- 病虫害识别在演示环境使用文件名规则模拟置信度，真实部署时可替换为本地 AI 推理服务。
- 遥测接口按 `reading_uid = node_sn:sensor_code:ts` 去重，模拟网关断点续传。
- 灌溉指令使用 `nonce` 唯一约束防重放；网关离线或心跳超过 90 秒时拒绝下发。
- 摄像头流由 Flask 同源代理，前端不直接跨域访问 ESP32，便于统一处理在线状态和未连接封面。
- 演示库闲置超过 10 分钟后会自动补齐最近 1 小时演示数据；真实硬件心跳在线时不会覆盖。
- ESP32-S3 硬件代码在仓库根目录 `hardware/`，需用 Thonny 单独烧录；传感器节点与摄像头节点建议分两块板。
