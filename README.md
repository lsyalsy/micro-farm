微农云智（micro-farm）
微农园智慧农业管理平台，物联网学期实训综合项目。基于 Python 3.10+ / Flask 3 / SQLite / 原生 HTML·CSS·JS·Canvas，配合 ESP32-S3 传感器节点、ESP32-S3 摄像头节点和电脑端本地模拟器，完成设备上报、环境监测大屏、告警与灌溉控制、视频监控、病虫害识别、用户权限与审计的完整闭环。

线上演示地址：http://8.210.39.250（香港云服务器，Ubuntu + gunicorn + nginx）。

系统架构
TEXT
复制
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
设备上报是设备主动出站，热点/局域网 NAT 不影响，可直接连香港服务器；
摄像头是 Flask 主动拉流，云端通过 frp 隧道访问电脑端统一摄像头服务，再同源代理给浏览器；
网页端只有一套代码，按 farm_id 切换数据源，不在前端区分真实硬件与电脑模拟器。
双微农园数据源
数据源	归属	节点与传感器	视频来源
Computer微农园（Farm 1）	电脑端模拟器	网关 GW-001，节点 N-01 / N-02 / N-03，传感器 S-01~S-14	电脑本地视频（上传后自动解码为时间轴数据包）
SMU微农园（Farm 2）	真实 ESP32-S3 硬件	网关 GW-REAL，节点 N-REAL，传感器 S-31~S-35（土壤温度/土壤湿度/空气温度/空气湿度/光照）	ESP32 摄像头经电脑中转上报
大屏顶部下拉框可直接切换两个微农园，指标、趋势、告警、在线设备与摄像头都按 farm_id 隔离。

功能概览
环境监测大屏 /：实时指标、趋势曲线、告警、设备状态、全部指标图表；顶部可切换微农园
登录与权限：会话登录、RBAC（ADMIN / MANAGER / GROWER / VIEWER）、连续失败锁定
微农园管理：园区档案列表、创建、编辑、逻辑删除与多园区切换
设备接入：网关、传感器节点、探头台账、心跳与 90 秒离线判定
数据采集：遥测批量上传、reading_uid 去重、超量程标记
阈值与告警：阈值规则配置、连续越界告警、恢复自动关闭、告警确认与 CSV 导出
看板与历史：历史趋势、统计值、CSV 导出
灌溉控制：指令下发、nonce 防重放、节点轮询执行、执行回执与任务记录
视频监控：摄像头管理、MJPEG 实时流代理、抓拍保存、离线占位样式、抓拍识别
病虫害识别：图片上传 / 摄像头抓拍识别与识别报告
系统管理：用户新增 / 编辑 / 禁用 / 删除、角色分配、密码重置、审计日志与导出
电脑端模拟器：本地面板可点击修改任意传感器数值、使用函数表达式或导入自定义函数脚本实时驱动云端数据，可一键触发上报与手动模拟执行器开关
目录结构
TEXT
复制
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
│   ├── tests/                # pytest 用例（35 条）
│   ├── tools/                # 模拟器、统一摄像头服务、分组初始化、frp 服务端模板
│   └── deploy/               # systemd 与 nginx 部署配置模板
├── hardware/                 # ESP32-S3 MicroPython 固件
│   ├── sensor/main.py        # 传感器节点（DHT11、土壤湿度、光照、DS18B20、继电器）
│   ├── camera/main.py        # 摄像头节点（OV2640 + ST7789 网页图传）
│   └── README.md             # 接线、烧录、协议与排错说明
├── simulator/                # 电脑端本地模拟软件（独立文件夹，可直接运行或打包分发）
│   ├── 1-启动模拟器与本地视频.bat
│   ├── 2-启动frp隧道.bat
│   ├── 3-启动真实摄像头中转.bat
│   ├── computer_simulator.py # 模拟节点 + 本地控制面板 + 本地视频服务
│   ├── camera_service.py     # 统一摄像头协议（本地视频 / ESP32 中转共用）
│   ├── simulator_panel.html  # 本地控制面板页面
│   ├── frp/                  # frpc 程序与配置模板
│   └── videos/               # 上传的视频（默认包含演示视频）
└── docs/                     # 答辩 PPT、测试报告、总结报告等文档
快速开始
1. 环境与依赖
项目统一使用 Conda 环境 microfarm_env（Python 3.14.6）：

POWERSHELL
复制
cd app
& "D:\SoftWare\Anaconda\anaconda\envs\microfarm_env\python.exe" -m pip install -r requirements.txt
电脑端模拟器做本地视频解码还需要 opencv-python-headless（已在 microfarm_env 中安装）：

POWERSHELL
复制
& "D:\SoftWare\Anaconda\anaconda\envs\microfarm_env\python.exe" -m pip install opencv-python-headless
2. 启动应用（SQLite）
数据库为单文件 SQLite（默认 app/microfarm.db），无需安装任何数据库服务：

POWERSHELL
复制
cd app
$env:DB_BACKEND="sqlite"
& "D:\SoftWare\Anaconda\anaconda\envs\microfarm_env\python.exe" app.py
Linux / macOS：

BASH
复制
cd app
DB_BACKEND=sqlite python app.py
首次启动自动建表并写入演示数据。如需启用双微农园分组（Computer微农园 / SMU微农园），首次启动后执行一次（幂等，可重复执行）：

