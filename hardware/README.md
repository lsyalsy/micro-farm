# 硬件端说明（ESP32-S3 大板单板综合节点）

本目录存放微农云智项目的 ESP32-S3 MicroPython 固件：

```text
hardware/
├── pins.py                 # 唯一引脚定义来源（传感器/继电器/RGB/ST7789/保留与禁止脚）
├── farm_core.py            # 共享协议逻辑（遥测/心跳/回执报文、继电器电平、指令归一化）
├── onewire.py              # 1-Wire 位驱动（DS18B20 预留）
├── ds18x20.py              # DS18B20 温度驱动
├── sensor/main.py          # 普中大板单板综合固件（DHT + 光敏 + 可选土壤/DS18B20 + 继电器 + RGB + OV2640 直传）
├── camera/main.py          # 原网页 MJPEG 图传固件（独立摄像头板/回退用）
├── camera/upload_main.py   # 独立摄像头定时 JPEG 直传模板
├── camera/*.local.py       # 本机私有配置（已被 .gitignore 忽略）
└── README.md               # 接线、烧录与接口说明
```

> 所有固件统一 `import pins` / `import farm_core`，禁止再硬编码 GPIO。完整引脚/保留/禁止表、strapping 例外与 Wokwi 工程说明见 [`docs/hardware-pinmap.md`](../docs/hardware-pinmap.md) 与 [`wokwi/README.md`](../wokwi/README.md)。
> 烧录时请把 `main.py` 与 `pins.py`、`farm_core.py`（如启用 DS18B20 再带 `onewire.py`、`ds18x20.py`）一并上传到设备根目录。
>
> Wokwi 仿真（无真实硬件时验证同一套引脚与协议）：
> ```bash
> python3 wokwi/sync_shared.py
> # 在 Wokwi 导入 wokwi/esp32s3_sensor/ 全部文件并运行
> ```
> Wokwi 无 OV2640/ST7789/真实射频模块：摄像头用 `simulator/camera_service.py` 本地视频服务验证，ST7789 用同引脚 ILI9341 等价接线，LoRa/ZigBee/RS485 用 `simulator/sim_links.py` 多协议模拟器验证。

| 文件 | 作用 | 运行方式 |
|---|---|---|
| `sensor/main.py` | 单板综合节点：DHT22 温湿度（同时映射空气/土壤两组展示）、光敏、继电器、RGB 状态灯、OV2640 每 5 秒抓拍直传、断网缓存、指令轮询 | Thonny 上传到普中 ESP32-S3 大板运行 |
| `camera/main.py` | 原摄像头节点：OV2640 + ST7789 图传，提供 `/stream` 与 `/capture` | 仅独立摄像头板或回退时使用 |
| `camera/upload_main.py` | 独立摄像头直传：每 5 秒抓拍并 POST JPEG | 仅独立摄像头板或调试时使用 |

> 当前演示使用同一块普中 ESP32-S3 AI 机器视觉大板：`sensor/main.py` 已把摄像头抓拍、遥测上报和继电器指令轮询合并在一个循环中。
> 请勿在同一块板上再同时运行 `camera/main.py`（阻塞式 `cam.stream()`）或 `camera/upload_main.py`，否则会抢占摄像头和网络。

## 1. 大板单板接线（普中 ESP32-S3 AI 机器视觉大板）

| 模块 | 模块引脚 | ESP32-S3 |
|---|---|---|
| DHT22 温湿度 | VCC | 3V3（模块支持 3.3~5V） |
| DHT22 温湿度 | DATA | GPIO4 |
| DHT22 温湿度 | GND | GND |
| 光敏传感器 | VCC | 3V3 |
| 光敏传感器 | AO | GPIO5（ADC1_CH4） |
| 光敏传感器 | GND | GND |
| 继电器/电磁阀 | REL / IN | GPIO8 |
| 继电器/电磁阀 | REL / IN 上拉 | 10kΩ 到 3V3（与 IN 同节点） |
| 继电器/电磁阀 | VCC | 5V |
| 继电器/电磁阀 | GND | GND |
| RGB 彩灯模块 | WS | GPIO16（如实际跳到其他脚，修改 `RGB_PIN`） |
| OV2640 摄像头 | 板载 FPC 排线 | 无需外接杜邦线 |

注意：

- 所有传感器禁止接 5V 信号到 ESP32 引脚，只能接 3.3V 逻辑。
- 光敏 AO 使用 GPIO5（ADC1 通道，Wi‑Fi 开启时仍可用）；GPIO4 作 DHT22 单总线数字脚。
- DHT22 模块一般自带 10k 上拉；若使用裸传感器，需在 DATA 与 3V3 之间接 4.7k~10k 上拉电阻。
- 当前接线已确认 GPIO4/5 可与板载摄像头固件共存；OV2640 的 DVP 引脚由冻结 `sensor` 模块固定，仓库无法静态列出，若更换其他摄像头固件或刷机，需重新核对引脚占用。
- 继电器已从 GPIO45 迁到空闲 GPIO8（非 strapping、非 Flash/PSRAM/USB/UART0/JTAG），代码默认低电平吸合（`RELAY_ACTIVE_LOW = True`）不变。控制端 REL/IN 必须外加 **10kΩ 上拉到 3V3**；GPIO8 复位/上电为高阻，上拉使继电器在固件启动前也保持高电平释放，固件初始化再以高电平配置输出。首次测试仍建议先不接水泵/电磁阀负载确认动作方向；若逻辑相反改为 `False`。
- 选择依据：原空闲清单中优先 GPIO8（仓库内无目标板 GPIO8 板载占用记录）；若实物目标板 GPIO8 已被板载电路占用，则改用同样空闲且非 strapping 的 GPIO9，并同步修改接线、`pins.py` 与文档。GPIO45 原继电器脚不得再接外设或外加外部上拉（它是 strapping/VDD_SPI 配置脚）。
- 土壤温湿度不再接真实土壤探头或 DS18B20：`sensor/main.py` 将 DHT22 的温度/湿度同时写入 `S-31/S-32`（土壤展示通道）和 `S-33/S-34`（空气通道）。`S-31/S-32` 属于 DHT22 替代演示值，不是真实土壤测量。
- 光敏换算按 `LIGHT_MAX_LUX=100000` 线性折算，可按实际模块在代码顶部调整。

## 2. 单板固件配置与烧录

修改 `sensor/main.py` 顶部：

```python
WIFI_SSID = "手机热点名称"        # 仅支持 2.4G
WIFI_PASSWORD = "热点密码"
SERVER_URL = "http://8.210.39.250"     # 云服务器公网地址（走 nginx 80 端口）
NODE_SN = "N-REAL"                   # 真实节点，属于 SMU微农园（farm_id=2）
FARM_ID = 2

# 摄像头定时直传：管理端“视频监控”新建/重置 ESP32 直传摄像头后复制
ENABLE_CAMERA = True
CAMERA_ID = 0                         # 示例：7
CAMERA_TOKEN = "paste-upload-token-here"
```

> 仓库中的 `hardware/sensor/main.py` 顶部只保留占位符；烧录前请在本机填入实际 WiFi、`SERVER_URL`、`CAMERA_ID` 和 `CAMERA_TOKEN`，不要提交真实密码或 Token。

> 真实节点在 `SMU微农园` 下使用独立传感器编号 `S-31~S-35`（土壤温度/土壤湿度/空气温度/空气湿度/光照），由上一级 `SENSOR_CODE` 映射表配置，避免和 Computer微农园（N-01~N-03，S-01~S-14）数据混在一起。
> 其中 `S-31/S-32` 由 DHT22 温度/湿度替代填充，仅用于展示；`S-33/S-34` 为 DHT22 真实空气温湿度。
> 固件上报的测量项**不带 `ts`**，由服务器统一用当前时间入库，避免 ESP32 没有 RTC/NTP 导致时间戳变成 2000 年。

步骤：

1. 平台已完成部署时，确认已在服务器执行过一次分组初始化（`tools/setup_groups.py`），已注册 `Computer微农园` / `SMU微农园` 与 `N-REAL` 节点、`S-31~S-35` 传感器；本地开发时先启动 `app` 平台并执行同一脚本；
2. 用 Thonny 打开 `hardware/sensor/main.py`，在本机填入 `WIFI_SSID` / `WIFI_PASSWORD`、`SERVER_URL`、`CAMERA_ID`、`CAMERA_TOKEN`；不要把真实密码或 Token 提交到 Git；
3. 用 Thonny 将 `sensor/main.py` 保存到设备根目录并命名为 `main.py` 后运行；确认设备上没有同时运行旧 `camera/main.py` 或 `camera/upload_main.py`；
4. 串口应依次出现 WiFi 已连接、`[OK] OV2640 初始化成功（QVGA 320x240）`、`[CAM] 上传成功 ... bytes` 以及 `[上报] seq=... inserted=...`；
5. 管理端切换到 `SMU微农园`，在“设备管理”中确认节点 `N-REAL` 在线；大屏应看到空气/土壤温湿度、光照和平台摄像头画面；
6. 管理端切换到 `SMU微农园`，在“灌溉控制”下发启动指令后，节点在 8 秒内轮询到指令并吸合继电器；首次测试先不接水泵/电磁阀负载。

节点行为：

- 每 5 秒抓拍一帧并直传摄像头通道（失败后 10 秒重试，断网不积压图片）；
- 每 30 秒心跳，每 60 秒采集并上报（DHT22 + 光照，共 5 项）；
- 断网时最多缓存 120 批遥测数据，恢复后按顺序补传；
- 灌溉到时自动关闭继电器并回执 `done`；
- 板载 RGB：WiFi 连接中蓝色慢闪，连上绿色闪一下，WiFi 失败红色。
- 未填写 `CAMERA_ID/CAMERA_TOKEN` 时仍可运行传感器采集与继电器控制，只是跳过摄像头抓拍。

## 3. 摄像头说明（合并直传与独立摄像头回退）

当前单板综合固件 `sensor/main.py` 已直接使用板载 OV2640 做定时 JPEG 直传，无需在这个固件之外再做接线，也没有打开 TFTLCD 显示。下面的 TFTLCD 接线表仅用于独立摄像头图传程序 `camera/main.py`（回退方案）：

| TFTLCD（仅 `camera/main.py` 回退时） | ESP32-S3 |
|---|---|
| GND | GND |
| VCC | 3V3 |
| SCL | GPIO21 |
| SDI | GPIO47 |
| RST | EN |
| RS | GPIO41 |
| BL | GPIO14 |
| SDO | GPIO48 |
| CS | GPIO42 |
| TP_CS | GPIO46 |
| TP_PEN | GPIO2 |

使用 `camera/main.py` 回退时，先确认开发板已烧录带 `sensor`、`lcd` 模块的摄像头固件，接线与普中课程示例一致。以下为独立摄像头节点或回退方案；单板综合固件已内置方式 A 的直传逻辑，无需运行 `camera/upload_main.py`：

### 方式 A：ESP32 主动直传 JPEG（独立摄像头板 / 调试）

1. 平台管理端切换到 `SMU微农园` →“视频监控”→ 新建摄像头，接入模式选择“ESP32 定时直传 JPEG”；保存后复制 `CAMERA_ID` 和只显示一次的 `CAMERA_TOKEN`；
2. 复制 `camera/upload_main.py` 为 `camera/upload_main.local.py`，填写 `WIFI_SSID`、`WIFI_PASSWORD`、`SERVER_BASE`、`CAMERA_ID`、`CAMERA_TOKEN`。`*.local.py` 已被 Git 忽略，不要把真实 Token 写回公共模板；
3. 用 Thonny 打开私有副本并运行，先不要急于设为开机自启。串口应依次出现 WiFi 已连接、`[API]` 方法清单、`[UPLOAD] OK`；
4. 平台“视频监控”和 SMU 大屏约 5 秒刷新一帧。手动“抓拍保存/病虫害识别”会使用服务器收到的最新帧，不会再连接摄像头；
5. 连续成功后，再把私有副本内容保存到设备根目录的 `main.py`。保存前先在电脑备份原网页图传 `main.py`。

默认 QVGA 320×240、5 秒一帧，服务器限制 2MB/帧；超过 45 秒没有新帧即显示离线，最后一帧保留并压暗。断网时不积压照片，恢复后下一轮继续上传。若 `CAPTURE_MODE="auto"` 无法拍照，按串口 `[API]` 方法清单调整为 `snapshot` 或 `capture`，并保留完整错误信息。

### 方式 B：原网页图传 + 本机中转/边缘推流（保留作回退；FRP 已废弃）

1. 修改 `camera/main.py` 顶部 `SSID` / `PASSWORD`，保存为设备上的 `main.py` 并运行；
2. LCD 和串口显示 IP，例如 `192.168.43.10`；浏览器打开 `http://192.168.43.10:81/stream` 可验证图传；
3. 云端部署时不再使用 FRP 隧道：电脑可运行 `simulator/3-启动真实摄像头中转.bat` 启动本机 `127.0.0.1:8100` 中转（本机调试或推流源）；云端观看由 Ubuntu VM 运行 `deploy/edge-kit/video/push_camera.sh` 拉取 MJPEG 并推送到云端 MediaMTX RTSP，再经 HLS 接入大屏（详见 `deploy/edge-kit/README.md`）；也可直接使用方式 A 的 ESP32 定时 JPEG 直传；
4. 本地开发可直接把摄像头地址填为 `http://<摄像头IP>:81/stream`（只填 IP 会自动补全 81 端口和 80 端口抓拍地址）；如保留旧 `SMU实景摄像头` 记录，执行 `app/tools/setup_groups.py` 可将其迁移为 ESP32 直传模式。

> 原 ESP32 MJPEG 图传通常只稳定支持一个客户端。大屏和管理端同时打开时，如果画面卡住，先关闭其中一个页面再刷新。直传方式由设备主动上传，不受这个单客户端拉流限制。

### 方式 C：电脑/虚拟机中继与异步直播（多人观看推荐）

`hardware/relay/camera_relay.py` 可把局域网 ESP32 MJPEG 或电脑 USB 摄像头推送到服务器：

- ESP32：`source_url=http://<ESP32_IP>:81/stream`，低帧率源建议 `batch_frames=1`、`upload_workers=3`；
- USB：`source_url=camera:0`，需要 `opencv-python-headless`，建议 `fps_limit=25`、`batch_frames=5`、`upload_workers=8`；
- 每路独立线程和最新帧队列，发送积压时丢旧帧；新增摄像头时复制一个配置项并使用独立 `camera_id/token`；
- 服务器 `microfarm-live.service`（127.0.0.1:8101）负责异步 ingest/broadcast，浏览器观看 `/live/stream/<id>`，不占用 gunicorn 视频线程；
- 私有配置 `cameras.local.json`、`webcam.local.json` 含 Token，已被 `.gitignore` 忽略；公共模板只放 `cameras.example.json`。

Windows 下可运行 `simulator/3-启动真实摄像头中转.bat` 启动本机中继；`start_relay.ps1` 只启动尚未运行的中继实例并避免重复进程。虚拟机中的硬件 `microfarm-relay.service` 已停止并禁用（2026-12-17 起演示改用模拟器/边缘推流）。**FRP 已废弃**，原隧道模板与启动脚本已从仓库删除。

### 方式 D：Ubuntu VM 边缘网关与视频推流（替代旧 VM 模拟器 + FRP）

- 数据：VM 运行 `deploy/edge-kit/gateway`（`run_gateway.sh` 或 `deploy/edge-kit/systemd/microfarm-gateway.service`），模拟器/设备指向 VM 网关，由网关写 SQLite 队列后主动 HTTP 转发云端；Windows 与 VM 不要同时运行模拟器，避免重复上报（按 `node_sn + sensor_code + ts` 去重）。
- 视频：Windows 本地 MJPEG（`8200~8203`）→ VM `deploy/edge-kit/video/push_camera.sh`（FFmpeg 转 H.264）→ 云端 MediaMTX RTSP（`8554`）→ HLS；可用 `deploy/edge-kit/systemd/microfarm-pushcamera.service` 托管，凭据只填 VM 本地 `video/video.env`。
- 常用命令见 `deploy/edge-kit/README.md` 与 `deploy/edge-kit/systemd/install_services.sh`。
- **FRP 已废弃**：遥测、心跳、指令与视频均由 VM 主动出站到云端，不再需要 7000/8100/8200 端口映射或任何隧道服务；VM 已运行时直接打开云端大屏即可。

2026-12-17 实测：课程 MicroPython 的 `cam.stream()` 约 5fps，`snapshot()` QVGA 约 2.6fps、QQVGA 约 4.4fps；USB 摄像头固定曝光 `-6`、480×270/JPEG60 后，云端观看约 30fps。ESP32 若要达到传感器标称的更高帧率，仍需匹配板级引脚的 ESP-IDF/Arduino 原生驱动，当前尚未替换 MicroPython 固件。

## 4. 平台接口

> 服务端配置 `DEVICE_API_TOKEN` 后，以下设备接口需在请求头携带 `Authorization: Bearer <DEVICE_API_TOKEN>`；固件 `hardware/sensor/main.py` 顶部 `DEVICE_TOKEN` 填入同一值即可（本地演示未配置时可留空）。

| 方法 | 路径 | 用途 |
|---|---|---|
| POST | `/api/devices/heartbeat` | 心跳，body：`node_sn`、`battery`、`rssi`（受 `DEVICE_API_TOKEN` 保护） |
| POST | `/api/telemetry/batch` | 批量遥测，按 `node_sn + sensor_code + ts` 去重（受 `DEVICE_API_TOKEN` 保护） |
| GET | `/api/devices/<node_sn>/commands` | 设备轮询待执行灌溉指令（受 `DEVICE_API_TOKEN` 保护） |
| POST | `/api/devices/<node_sn>/commands/<task_id>/ack` | 回执：`running` / `done` / `failed`（受 `DEVICE_API_TOKEN` 保护） |
| POST | `/api/device/cameras/<camera_id>/frame` | 直传 JPEG 原始字节；Header：`Authorization: Bearer <CAMERA_TOKEN>` |
| GET | `/api/cameras/<camera_id>/latest-frame` | 读取直传摄像头最新 JPEG；`X-Camera-Online` 表示帧是否新鲜 |
| GET | `http://<摄像头IP>:81/stream` | MJPEG 实时流 |
| GET | `http://<摄像头IP>/capture` | 单帧 JPEG（80 端口） |

遥测示例（对应 `hardware/sensor/main.py` 的实际上报格式，无 `ts` 时由服务器写入当前时间）：

```json
{
  "node_sn": "N-REAL",
  "farm_id": 2,
  "seq": 12,
  "measurements": [
    {"sensor_code": "S-31", "value": 23.5, "quality": 0},
    {"sensor_code": "S-32", "value": 61.0, "quality": 0},
    {"sensor_code": "S-33", "value": 23.5, "quality": 0},
    {"sensor_code": "S-34", "value": 61.0, "quality": 0},
    {"sensor_code": "S-35", "value": 32000, "quality": 0}
  ]
}
```

> 服务器按 `node_sn` 在台账中登记的 `farm_id` 入库（`N-REAL` 属于 `SMU微农园`，`farm_id=2`），响应中的 `inserted` / `skipped` 可直接用于串口调试。

## 5. 常见问题

- **WiFi 连不上**：ESP32 不支持 5G；校园网常开 AP 隔离，优先用手机热点。
- **平台连不上**：确认 ESP32 已连上热点且能访问外网；`SERVER_URL` 填服务器地址（云端 `http://8.210.39.250`，本地开发填运行平台电脑的局域网 IP 加端口 5001，不要填 `127.0.0.1`）；同时确认安全组/防火墙已放行对应端口。
- **直传返回 401**：`CAMERA_ID` 与 Token 不匹配，或重置过 Token；到管理端重新复制/重置。
- **直传返回 422**：请求体不是 JPEG 或为空；检查 `[CAPTURE]` 日志，不要把 PNG/JSON 当 JPEG 上传。
- **直传返回 413**：单帧超过 2MB；保持 QVGA，不要使用 UXGA 等大尺寸。
- **直传连不上服务器**：确认热点可访问外网、`SERVER_BASE` 不带末尾路径，云端安全组已放行 80；不要填 `127.0.0.1`。
- **原摄像头画面打不开**：先用浏览器直接访问 `http://<IP>:81/stream` 与 `http://<IP>/capture`；能看说明平台地址填错，不能看说明摄像头固件/接线问题。
- **大屏看不到硬件数据**：确认已执行 `python tools/setup_groups.py`，节点 `N-REAL` 的 IP/热点能访问 `SERVER_URL`，并检查最近上报时间；统一大屏无需切换农园。
- **土壤温湿度看起来和空气温湿度一样**：这是当前单板的替代展示设计，`S-31/S-32` 使用 DHT22 数据，不是真实土壤测量。
- **DHT22 读取失败**：确认 DATA→GPIO4、VCC/GND 及上拉电阻；DHT22 两次采集需间隔至少 2 秒。
- **灌溉没有动作**：确认平台“灌溉控制”里任务状态为待执行，节点在线，继电器 REL/IN→GPIO8 与 10kΩ 上拉到 3V3 接线、`RELAY_ACTIVE_LOW` 配置正确；首次测试先脱开负载判断继电器是否吸合。
