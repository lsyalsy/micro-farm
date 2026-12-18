# 微农云智 ESP32-S3 引脚与 Wokwi 仿真说明

> 适用分支：`feat/simulator-optimization`
> 硬件基线：普中 ESP32-S3 AI 机器视觉大板（ESP32-S3-WROOM-1 N16R8，8MB Octal PSRAM）
> 单一来源：`hardware/pins.py`（固件、Wokwi 工程、测试与本文档均以它为准）
> 共享协议逻辑：`hardware/farm_core.py`

---

## 1. 引脚总表（单一来源：`hardware/pins.py`）

| 功能 | GPIO | 外设/模块 | 方向 | 电平 | 状态 | 备注 |
|---|---:|---|---|---|---|---|
| DHT11/DHT22 温湿度 DATA | 4 | DHT | 双向单总线 | 3.3V | 已用 | 模块自带 10k 上拉；裸传感器需 4.7k~10k 上拉；`DHT_MODEL` 可切 DHT11/DHT22 |
| 光敏模拟量 AO（光照） | 5 | ADC1_CH4 | 输入 | 0~3.3V | 已用 | ADC1，Wi‑Fi 开启时可用；`LIGHT_MAX_LUX=100000` 换算 |
| 土壤湿度模拟量 AO | 6 | ADC1_CH5 | 输入 | 0~3.3V | 预留 | 未接探头时 `S-32` 用 DHT 湿度替代展示；Wokwi 用 10k 电位器等价 |
| DS18B20 单总线 DQ | 7 | 1-Wire | 双向 | 3.3V | 预留 | 需 4.7k 上拉到 3V3；未接时 `S-31` 用 DHT 温度替代展示 |
| 板载 WS2812 RGB DIN | 16 | RMT/NeoPixel | 输出 | 3.3V 数据 | 已用 | WiFi 状态指示；数字脚，不作 ADC |
| 继电器/水泵控制 REL | 8 | GPIO 输出 | 输出 | 3.3V 逻辑 | 已用 | 低电平吸合 `RELAY_ACTIVE_LOW=True`；控制端 REL/IN 外部 10k 上拉到 3V3，GPIO8 复位/上电高阻时由 10k 上拉保持高电平释放；已从 strapping GPIO45 迁出 |
| ST7789 背光 BL | 14 | GPIO 输出 | 输出 | 3.3V | 已用 | 仅 `camera/main.py` 独立摄像头回退固件 |
| ST7789 SPI SCL | 21 | SPI | 输出 | 3.3V | 已用 | 仅独立摄像头回退固件 |
| ST7789 SPI MOSI/SDI | 47 | SPI | 输出 | 3.3V | 已用 | 仅独立摄像头回退固件 |
| ST7789 SPI MISO/SDO | 48 | SPI | 输入 | 3.3V | 已用 | 仅独立摄像头回退固件 |
| ST7789 RS/DC | 41 | GPIO 输出 | 输出 | 3.3V | 已用 | 与 JTAG MTDI 复用；使用 LCD 时关闭 JTAG |
| ST7789 CS | 42 | GPIO 输出 | 输出 | 3.3V | 已用 | 与 JTAG MTMS 复用；使用 LCD 时关闭 JTAG |
| ST7789 触摸 TP_CS | 46 | GPIO 输入 | 输入 | 3.3V | 已用（既有板载 strapping 例外） | 当前固件未驱动触摸 |
| ST7789 触摸 TP_PEN | 2 | GPIO 输入 | 输入 | 3.3V | 已用 | 当前固件未驱动触摸 |
| ST7789 RST | EN | 复位 | — | — | 已用 | 复位脚，不占 GPIO 编号 |
| 板载 WiFi 指示灯 | 3 | GPIO 输出 | 输出 | 3.3V | 已用（既有板载 strapping 例外） | 仅 `camera/main.py` 回退例程使用；单板综合固件改用 WS2812 |
| OV2640 摄像头 | 板载 FPC | sensor（冻结模块） | — | — | 已用 | 板载排线，DVP 引脚由固件 `sensor` 模块内部固定，不占外部杜邦脚；仓库无法静态列出 DVP 引脚，需按实际固件/板卡确认与 GPIO4/5/16 共存 |

### 1.1 启动 strapping 脚

ESP32-S3 strapping 脚为 **GPIO0 / GPIO3 / GPIO45 / GPIO46**（复位默认：GPIO0 弱上拉=1、GPIO3 浮空、GPIO45 弱下拉=0、GPIO46 弱下拉=0）。新分配一律避开；继电器已明确迁出 GPIO45，不再占用任何 strapping 脚。本板保留 2 处既有板载走线例外，登记在 `pins.py` 的 `LEGACY_STRAPPING_EXCEPTIONS`：

- GPIO45：**已停用**（原继电器脚迁到 GPIO8）。它是 strapping 脚且决定 VDD_SPI 电压（N16R8 的 3.3V Flash 要求复位时为低），不得再接外设或外加外部上拉。
- GPIO46：ST7789 触摸 TP_CS（当前固件未驱动触摸，仅保留原厂接线；复位默认弱下拉=0）。
- GPIO3：原厂独立摄像头回退例程的 WiFi 指示灯；单板综合固件不使用。

**继电器引脚选择依据（GPIO8）**：GPIO8 非 strapping、非 SPI Flash（26~32）、非 Octal PSRAM（33~37）、非 USB（19/20）、非 UART0（43/44）、非 JTAG 保留脚（39/40），在 `pins.py` 原空闲清单内（ADC1_CH7，可作数字输出）；仓库内未发现目标板 GPIO8 的板载占用记录，因此优先选 GPIO8。若实物板卡确认 GPIO8 已被板载电路占用，则改用同样满足条件的空闲 GPIO9（同步修改接线、`pins.py` 与文档）。

**复位/上电防误吸合**：GPIO8 复位与上电期间为高阻输入；控制端 `REL/IN` 通过 **10kΩ 上拉到 3V3**（`RELAY_INPUT_PULLUP_OHM=10000`），使 GPIO8 高阻时控制脚稳定为高电平。`RELAY_ACTIVE_LOW=True` 保持不变（吸合=低 0，释放=高 1），因此复位/启动早期到固件初始化输出前继电器始终保持释放。

`pins.validate_pinmap()` 会拒绝未登记例外的 strapping 引脚分配，并显式校验继电器不在 strapping/禁止脚且上电默认电平为释放。

### 1.2 禁止占用 / 保留引脚

| GPIO | 用途 | 处理 |
|---|---|---|
| 19 / 20 | USB Serial/JTAG D- / D+ | **禁止占用** |
| 26~32 | SPI Flash | **禁止占用** |
| 33~37 | Octal PSRAM（N16R8） | **禁止占用** |
| 43 / 44 | UART0 TX/RX 调试串口 | 保留，不作传感器 |
| 39 / 40 | JTAG MTCK / MTDO | 保留调试；GPIO41/42 已给 ST7789，使用 LCD 时板载 JTAG 不可用 |
| 11~20 | ADC2 范围（GPIO19/20 同时为 USB） | **禁止作为模拟输入**（Wi‑Fi 开启时冲突）；GPIO16 仅作数字 WS2812 输出 |
| 1, 9, 10, 12, 13, 15, 17, 18, 38 | 空闲 | 可作新数字/ADC1 扩展；GPIO8 已分配给继电器；GPIO9 作为 GPIO8 被占用时的首选备选 |

### 1.3 冲突检查结论

- DHT（4）、光敏（5）、土壤湿度（6）、DS18B20（7）、继电器（8）、WS2812（16）、ST7789（14/21/41/42/46/47/48/2 + EN）**互不重复**；
- 继电器 GPIO8 非 strapping、非禁止脚；控制端外部 10k 上拉到 3V3，GPIO8 复位高阻时保持高电平释放，`RELAY_ACTIVE_LOW=True` 逻辑不变；
- 模拟量仅使用 ADC1（GPIO5/6），未落入 ADC2；
- 未占用 USB、Flash、Octal PSRAM、UART0、JTAG 保留脚；GPIO45 已释放但属于 strapping/VDD_SPI 配置脚，不再用于外设；
- OV2640 走板载 FPC，外部引脚不重复；其 DVP 引脚由冻结 `sensor` 模块固定，仍需实物/固件确认；
- 自动化校验见 `app/tests/test_hardware_pins.py`（含注入冲突/禁止脚/strapping/ADC2 与继电器 strapping/上电释放电平校验）。

---

## 2. 固件单一引脚来源改造

- `hardware/pins.py`：唯一引脚/占用/metadata 定义，并提供 `validate_pinmap()`。
- `hardware/farm_core.py`：共享协议逻辑（`SENSOR_CODE`、遥测/心跳/回执报文、继电器电平等）。
- `hardware/sensor/main.py`、`hardware/camera/main.py`、`hardware/camera/upload_main.py` 均改为 `import pins` / `import farm_core`，不再硬编码 GPIO；上报字段与指令协议保持不变。
- `hardware/sensor/main.py` 新增可选的土壤湿度 ADC（GPIO6，`ENABLE_SOIL_MOISTURE`）与 DS18B20（GPIO7，`ENABLE_DS18B20`）读取：未接真实探头时 `S-31/S-32` 继续由 DHT 替代，保持原有演示行为。
- 烧录到设备时，将 `main.py` 与 `pins.py`、`farm_core.py`（以及可选的 `onewire.py`、`ds18x20.py`）一起上传到设备根目录。
- `wokwi/sync_shared.py` 将上述共享文件同步到 Wokwi 工程；测试逐字节校验副本与 `hardware/` 源文件一致，禁止两套接线。

---

## 3. Wokwi 支持情况调研（2026-12-18）

来源：
- Wokwi 支持硬件列表：<https://docs.wokwi.com/getting-started/supported-hardware>
- ESP32 仿真指南（含 ESP32-S3、MicroPython、WiFi）：<https://docs.wokwi.com/guides/esp32>、<https://docs.wokwi.com/guides/esp32-wifi/>
- 元件参考：<https://docs.wokwi.com/parts/wokwi-dht22>、<https://docs.wokwi.com/parts/wokwi-ds18b20>、<https://docs.wokwi.com/parts/wokwi-photoresistor-sensor>、<https://docs.wokwi.com/parts/wokwi-potentiometer>、<https://docs.wokwi.com/parts/wokwi-relay-module>、<https://docs.wokwi.com/parts/wokwi-ili9341>、<https://docs.wokwi.com/parts/wokwi-neopixel>

| 真实器件 | Wokwi 支持 | 仿真方案 | 等价关系 |
|---|---|---|---|
| ESP32-S3 DevKitC-1 | 支持（MicroPython 固件 `micropython-20260406-v1.28.0`） | `board-esp32-s3-devkitc-1`，`flashSize=16`、`psramSize=8`、`psramType=octal` | 同芯片架构；GPIO 编号一致；N16R8 内存配置一致 |
| DHT11 / DHT22 | 无 DHT11，支持 DHT22 | `wokwi-dht22` 接 GPIO4 | DHT22 与 DHT11 共用单总线引脚/驱动（`DHT_MODEL` 可切） |
| 光敏传感器 | 支持模块版（AO/DO） | `wokwi-photoresistor-sensor` AO 接 GPIO5 | 同一模拟量接线 |
| 土壤湿度传感器 | **不支持** | `wokwi-potentiometer` SIG 接 GPIO6 | 电位器 0~1023 模拟湿度 0~100%，同一 ADC1 引脚 |
| DS18B20 | 支持（可调温度） | `wokwi-ds18b20` DQ 接 GPIO7 + 4.7k 上拉 | 同一 1-Wire 协议/引脚 |
| 继电器模块 | 支持（`transistor: pnp` = 低电平吸合） | `wokwi-relay-module` IN 接 GPIO8、VCC 接 5V；10kΩ 上拉（r2）接 IN 到 3V3 | 与 `RELAY_ACTIVE_LOW=True`、外部 10k 上拉及实物 5V 供电一致；Wokwi 为逻辑仿真，5V 模块与 3.3V GPIO 电平裕量需实物确认 |
| WS2812 RGB | 支持 | `wokwi-neopixel` DIN 接 GPIO16 | 同一 WS2812 数据脚 |
| ST7789 TFTLCD | **无 ST7789**，支持 ILI9341 | `wokwi-ili9341` 使用 GPIO21/47/48/42/41 + 14，RST 接开发板 `RST`（对应实物 `EN`） | SPI 引脚与 ST7789 一致，仅控制器指令集不同；Wokwi 板卡引脚名为 `RST`，没有 `EN` |
| OV2640 摄像头 | **不支持** | 使用本地模拟器 `simulator/camera_service.py` + `hardware/camera/upload_main.py` 直传路径 / `deploy/edge-kit` | 摄像头协议（JPEG 直传 `/api/device/cameras/<id>/frame`、`/stream`、`/capture`）在本地模拟器可验证 |
| LoRa / ZigBee / RS485 射频模块 | 不支持 | `simulator/sim_links.py` 多协议适配器（分片/丢包/重传/多跳/PTY） | 协议帧、路由、指标与真实固件共用同一后端协议 |
| 真实 WiFi/云端 | 支持虚拟 WiFi `Wokwi-GUEST`（公有网关可出网，私有网关可访问本机） | 默认离线打印 JSON；设置 `ENABLE_NETWORK=True` 可接本机/公网后端 | 上报路径与字段完全一致 |

> 结论：摄像头/ST7789 控制器/射频芯片无法在 Wokwi 中原样仿真，已用**兼容元件（ILI9341、DHT22、电位器）+ 本地模拟器（camera_service/sim_links）**替代，并在上表写明等价关系；所有 Wokwi 工程与真实固件共用 `hardware/pins.py` 与 `hardware/farm_core.py`，没有第二套接线。

---

## 4. Wokwi 工程与运行方法

工程目录：`wokwi/esp32s3_sensor/`

```text
wokwi/
├── README.md
├── sync_shared.py              # 从 hardware/ 同步 pins.py / farm_core.py / onewire.py / ds18x20.py
└── esp32s3_sensor/
    ├── diagram.json            # ESP32-S3 DevKitC-1 + DHT22 + 光敏 + 电位器 + DS18B20 + WS2812 + 继电器 + ILI9341
    ├── main.py                 # Wokwi MicroPython 固件（与真实固件共用引脚/协议模块）
    ├── pins.py                 # 由 hardware/pins.py 同步（逐字节一致，测试校验）
    ├── farm_core.py            # 由 hardware/farm_core.py 同步
    ├── onewire.py              # 由 hardware/onewire.py 同步
    └── ds18x20.py              # 由 hardware/ds18x20.py 同步
```

### 运行步骤

1. 同步共享文件（修改 `hardware/pins.py` 或 `hardware/farm_core.py` 后必须执行）：
   ```bash
   python3 wokwi/sync_shared.py
   ```
2. 打开 Wokwi（<https://wokwi.com/projects/new/esp32-s3>），把 `wokwi/esp32s3_sensor/` 下所有文件导入工程，或使用 Wokwi CLI/VS Code 插件打开该目录；
3. 确认 `diagram.json` 中 ESP32-S3 的 Firmware 为 MicroPython（`env: micropython-20260406-v1.28.0`）；
4. 点击 Run，观察 Serial Monitor；
5. 交互验证：
   - 拖动 DHT22 温度/湿度滑块、光照 lux 滑块、电位器（土壤湿度）、DS18B20 温度滑块；
   - 观察继电器模块每 10 轮触发一次吸合/释放（IN 低电平吸合）；
   - 期望串口输出（节选）：
     ```text
     MicroFarm Wokwi ESP32-S3 节点: N-SIM farm 1
     GPIO: DHT=4 光敏=5 土壤=6 DS18B20=7 RGB=16 继电器=8 LCD=21/47/42/41
     [UPLOAD] /api/telemetry/batch {"node_sn": "N-SIM", "seq": 1, "farm_id": 1, "measurements": [
       {"sensor_code": "S-31", "value": 21.5, "quality": 0},
       {"sensor_code": "S-32", "value": 62.0, "quality": 0},
       {"sensor_code": "S-33", "value": 24.0, "quality": 0},
       {"sensor_code": "S-34", "value": 55.0, "quality": 0},
       {"sensor_code": "S-35", "value": 32000.0, "quality": 0}]}
     [HEARTBEAT] {"node_sn": "N-SIM", "battery": 100, "rssi": -48}
     [CMD] start task=1 relay=8 {"status": "running", "result": "relay on"}
     [CMD] stop relay=8 {"status": "done", "result": "duration finished"}
     ```
6. 如要接本地后端：在 `wokwi/esp32s3_sensor/main.py` 将 `ENABLE_NETWORK=True`，使用 Wokwi 私有网关（本机地址 `http://host.wokwi.internal:5001`）或在 Wokwi 中配置可访问的 `SERVER_URL`，并先在平台注册 `N-SIM` 节点与 `S-31~S-35` 传感器（可用 `POST /api/devices` 与 `/api/sensors` 或脚本注册）。联网模式下会按真实固件相同的路径轮询 `GET /api/devices/N-SIM/commands` 并 `POST .../commands/<task_id>/ack`；离线模式使用本地演示指令，但复用同一 `farm_core` 字段构造。

### 摄像头 / 多协议替代运行

- 摄像头：启动本地模拟器视频服务（`simulator/camera_service.py` 或 `1-启动模拟器与本地视频.bat`），或运行 `simulator/computer_simulator.py --url http://127.0.0.1:5001`；平台通过 `/api/cameras`、`/api/cameras/<id>/stream`、`/api/device/cameras/<id>/frame` 验证 MJPEG/JPEG 直传。
- LoRa/ZigBee/RS485：`python simulator/computer_simulator.py --config simulator/config_mixed.yaml --scenario mixed_protocol_demo --speed 10`，控制面板 `http://127.0.0.1:8300` 查看 `protocol_metrics`；后端与协议单测覆盖 `app/tests/test_protocols.py`。
- 答辩主链路场景：`python simulator/computer_simulator.py --url http://127.0.0.1:5001 --scenario ppt_alarm_irrigation_demo --speed 10`。

---

## 5. 自动校验

```bash
cd app
python -m pytest -q tests/test_hardware_pins.py
python -m pytest -q tests/test_parity_features.py
```

覆盖：`pins.validate_pinmap()` 及注入重复/禁止脚/strapping/ADC2/未登记常量的冲突回归校验、继电器不在 strapping 脚且上电默认电平为释放电平的校验、固件禁止硬编码引脚、继电器初始化安全电平、`farm_core` 协议与继电器逻辑、`diagram.json` 语法/元件引脚/Wokwi 板卡有效引脚/接线与 `pins.py` 一致（含 GPIO8 继电器与 10kΩ 上拉）、Wokwi 副本与 `hardware/` 逐字节一致、所有硬件与 Wokwi Python 文件编译/语法通过。
