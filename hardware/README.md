# 硬件端说明（ESP32-S3）

本目录存放微农云智项目的 ESP32-S3 MicroPython 固件：

```text
hardware/
├── sensor/main.py     # 传感器节点固件
├── camera/main.py     # 摄像头节点固件
└── README.md          # 接线、烧录与接口说明
```

| 文件 | 作用 | 运行方式 |
|---|---|---|
| `sensor/main.py` | 传感器节点：DHT11、土壤湿度、光照、继电器、断网缓存、指令轮询 | Thonny 上传到传感器板运行 |
| `camera/main.py` | 摄像头节点：OV2640 + ST7789 图传，提供 `/stream` 与 `/capture` | Thonny 上传到摄像头板运行 |

> 摄像头代码里的 `cam.stream()` 是阻塞式 HTTP 图传服务，不能和传感器采集循环跑在同一块板子上。
> 推荐用两块 ESP32-S3：一块接传感器，一块接摄像头；只有一块板时，二选一烧录。

## 1. 传感器节点接线

| 模块 | 模块引脚 | ESP32-S3 |
|---|---|---|
| DHT11 温湿度 | VCC | 3V3 |
| DHT11 温湿度 | DATA | GPIO13 |
| DHT11 温湿度 | GND | GND |
| 土壤湿度 | VCC | 3V3 |
| 土壤湿度 | AO | GPIO4（ADC） |
| 土壤湿度 | GND | GND |
| 光照模块 | VCC | 3V3 |
| 光照模块 | AO | GPIO5（ADC） |
| 光照模块 | GND | GND |
| 继电器/电磁阀 | IN | GPIO6 |
| 继电器/电磁阀 | VCC | 5V |
| 继电器/电磁阀 | GND | GND |
| 板载 WS2812 | — | GPIO48（板载，无需接线） |
| DS18B20（可选） | DQ | GPIO15（需 4.7k 上拉到 3V3） |

注意：

- 所有传感器禁止接 5V 信号到 ESP32 引脚，只能接 3.3V 逻辑。
- 继电器为低电平触发，代码中 `RELAY_ACTIVE_LOW = True`；如果模块是高电平触发，改为 `False`。
- 土壤湿度是模拟量，必须按实际探头修改 `SOIL_DRY_RAW` 与 `SOIL_WET_RAW`：
  - 探头放在空气中读一次 ADC，填入 `SOIL_DRY_RAW`；
  - 探头浸在水中读一次 ADC，填入 `SOIL_WET_RAW`。

## 2. 传感器节点配置与烧录

修改 `sensor/main.py` 顶部：

```python
WIFI_SSID = "手机热点名称"        # 仅支持 2.4G
WIFI_PASSWORD = "热点密码"
SERVER_URL = "http://YOUR_SERVER_IP"   # 云服务器公网地址（走 nginx 80 端口）
NODE_SN = "N-REAL"                   # 真实节点，属于 SMU微农园（farm_id=2）
FARM_ID = 2
```

> 真实节点在 `SMU微农园` 下使用独立传感器编号 `S-31~S-35`（土壤温度/土壤湿度/空气温度/空气湿度/光照），由上一级 `SENSOR_CODE` 映射表配置，避免和 Computer微农园（N-01~N-03，S-01~S-14）数据混在一起。
> 固件上报的测量项**不带 `ts`**，由服务器统一用当前时间入库，避免 ESP32 没有 RTC/NTP 导致时间戳变成 2000 年。

步骤：

1. 平台已完成部署时，确认已在服务器执行过一次分组初始化（`tools/setup_groups.py`），已注册 `Computer微农园` / `SMU微农园` 与 `N-REAL` 节点、`S-31~S-35` 传感器；本地开发时先启动 `app` 平台并执行同一脚本；
2. 用 Thonny 打开 `hardware/sensor/main.py`，把顶部 `WIFI_SSID` / `WIFI_PASSWORD` 改为实际热点，`SERVER_URL` 填平台地址（如 `http://8.210.39.250`），保存到 ESP32-S3 根目录并运行；
3. 串口看到 `[WiFi] 已连接` 和 `[上报] seq=... inserted=...` 即成功；
4. 管理端切换到 `SMU微农园`，在“设备管理”中确认节点 `N-REAL` 在线；大屏顶部切换到 `SMU微农园` 即可查看真实节点数据（`Computer微农园` 为电脑模拟器数据源，两者按 `farm_id` 隔离）；
5. 管理端切换到 `SMU微农园`，在“灌溉控制”下发启动指令后，节点在 8 秒内轮询到指令并吸合继电器。

节点行为：

- 每 30 秒心跳，每 60 秒采集并上报；
- 断网时最多缓存 120 批数据，恢复后按顺序补传；
- 灌溉到时自动关闭继电器并回执 `done`；
- 板载 RGB：连接中蓝色慢闪，连上绿色闪一下，WiFi 失败红色。

## 3. 摄像头节点接线

与课程“摄像头网页图传”实验一致：

| TFTLCD / 摄像头 | ESP32-S3 |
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

烧录步骤：

1. 确认开发板已烧录带 `sensor`、`lcd` 模块的摄像头固件；
2. 修改 `camera/main.py` 顶部 `SSID` / `PASSWORD`；
3. 用 Thonny 保存为设备上的 `main.py` 并运行；
4. LCD 和串口会显示 IP，例如 `192.168.43.10`；
5. 浏览器打开 `http://192.168.43.10:81/stream` 能看到实时画面即成功。

平台接入（云端部署，ESP32 与电脑连接同一热点）：

1. 电脑端运行 `simulator/3-启动真实摄像头中转.bat`，输入摄像头 IP（如 `192.168.43.10`），把固件 81/80 端口统一中转为本机 `127.0.0.1:8100` 的 `/stream` 与 `/capture`；
2. 电脑端再运行 `simulator/2-启动frp隧道.bat`，把本机 `8100` 映射到云服务器 `127.0.0.1:8100`；
3. 登录平台并切换到 `SMU微农园`，进入“视频监控”确认 `SMU实景摄像头` 状态在线（地址已预置为 `http://127.0.0.1:8100/stream`）；
4. 大屏和工作台会自动出现实时画面；“抓拍保存”调用 `/capture` 保存 JPEG，“抓拍识别”会抓拍后送入病虫害识别流程。

> 若平台与摄像头在同一局域网做本地开发，也可以不经过 frp，直接在管理端摄像头地址填 `http://<摄像头IP>:81/stream`（只填 IP 也可），平台会自动补全 81 端口流地址与 80 端口抓拍地址。

> ESP32 图传通常只稳定支持一个客户端。大屏和管理端同时打开时，如果画面卡住，先关闭其中一个页面再刷新。

## 4. 平台接口

| 方法 | 路径 | 用途 |
|---|---|---|
| POST | `/api/devices/heartbeat` | 心跳，body：`node_sn`、`battery`、`rssi` |
| POST | `/api/telemetry/batch` | 批量遥测，按 `node_sn + sensor_code + ts` 去重 |
| GET | `/api/devices/<node_sn>/commands` | 设备轮询待执行灌溉指令 |
| POST | `/api/devices/<node_sn>/commands/<task_id>/ack` | 回执：`running` / `done` / `failed` |
| GET | `http://<摄像头IP>:81/stream` | MJPEG 实时流 |
| GET | `http://<摄像头IP>/capture` | 单帧 JPEG（80 端口） |

遥测示例（对应 `hardware/sensor/main.py` 的实际上报格式，无 `ts` 时由服务器写入当前时间）：

```json
{
  "node_sn": "N-REAL",
  "farm_id": 2,
  "seq": 12,
  "measurements": [
    {"sensor_code": "S-32", "value": 55.2, "quality": 0},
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
- **摄像头画面打不开**：先用浏览器直接访问 `http://<IP>:81/stream` 与 `http://<IP>/capture`；能看说明平台地址填错，不能看说明摄像头固件/接线问题。
- **大屏看不到真实硬件数据**：确认已执行 `python tools/setup_groups.py`，并在大屏顶部切换到 `SMU微农园`；确认节点 `N-REAL` 的 IP/热点能访问 `SERVER_URL`。
- **土壤湿度一直是 0 或 100**：重新标定 `SOIL_DRY_RAW` / `SOIL_WET_RAW`。
- **灌溉没有动作**：确认平台“灌溉控制”里任务状态为待执行，节点在线，继电器接线与高低电平配置正确。
