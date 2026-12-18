# Computer微农园 · 电脑端模拟器

电脑端模拟节点与本地控制面板，使用与 ESP32-S3 固件完全相同的 HTTP 协议向微农云智平台上报数据，用于在没有真实硬件时驱动 `Computer微农园`（Farm 1）的大屏数据、执行器与本地视频摄像头。

## 文件说明

```text
simulator/
├── 1-启动模拟器与本地视频.bat   # 启动面板(8300) + 双路视频：USB 直播 8200 外部 + 指派画面 8210 中枢
├── 3-启动真实摄像头中转.bat     # 启动真实 ESP32 摄像头中转(本机 8100，本机调试/推流源)
├── computer_simulator.py        # 配置驱动模拟器入口 + 本地控制面板 + 本地视频服务
├── preflight.py                 # 本地一键自检（逐项 PASS/FAIL 与失败下一步）
├── config.yaml                  # 拓扑/周期/量程/噪声/物理模型/本地规则配置
├── sim_clock.py                 # 虚拟时钟（暂停/倍速/推进）
├── sim_config.py                # YAML 配置加载与规范化
├── sim_physics.py               # 物理模型（土壤湿度/日周期温度/光照等）
├── sim_faults.py                # 故障注入与到期恢复
├── sim_scenarios.py             # 场景脚本加载与时间轴回放
├── sim_transport.py             # HTTP/MQTT 传输适配器接口
├── sim_links.py                 # 多协议链路适配器、统一事件模型、设备注册表与指标
├── sim_engine.py                # 模拟器核心引擎（双角色/队列/缓存/本地规则）
├── config_mixed.yaml            # 混合协议节点示例（WiFi/ZigBee/LoRa/RS485）
├── setup_mixed_devices.py       # 幂等注册混合示例节点到后端
├── scenarios/                   # 场景脚本 YAML（含 mixed_protocol_demo）
├── camera_service.py            # 统一摄像头协议(/stream、/capture)
├── simulator_panel.html         # 本地控制面板页面（含故障/场景/队列控制面）
```

> `videos/`、`logs/`、`zone_videos.json`、`*_cam_*.log`、`__pycache__/` 等均为本地运行产物，已由 `.gitignore` 排除，不随仓库提交。FRP 已废弃，原 `frp/` 模板目录与 `2-启动frp隧道.bat` 已删除。

## 运行环境

- 项目统一使用 Conda 环境 `microfarm_env`（Python 3.14.6）
- 依赖见 `app/requirements.txt`（含 `PyYAML`、`aiohttp`、`opencv-python-headless`）
- 本地视频解码依赖 `opencv-python-headless`：

```powershell
& "D:\SoftWare\Anaconda\anaconda\envs\microfarm_env\python.exe" -m pip install opencv-python-headless
```

启动脚本优先使用你本机已设置的环境变量 `PY`；未设置时默认使用上面的路径，若该路径不存在则回退到 `python`。换机器时无需改脚本，先执行 `set PY=你的python.exe完整路径` 再双击启动即可。

## 快速启动

0. **先跑一键自检**（推荐；逐项 `PASS/FAIL` 中文输出，失败项会给出下一步）：
   ```powershell
   python simulator/preflight.py
   # 或等价入口
   python simulator/computer_simulator.py --self-test
   ```
   覆盖 Python/依赖、配置加载、面板/视频端口、后端连通、摄像头服务、边缘网关连通，以及 `wifi-http / lora / zigbee / rs485` 四种协议适配器最小收发。常用参数：`--config`、`--url`、`--panel-port`、`--video-port`、`--gateway-url`、`--gateway-token`，也可用 `--skip-backend / --skip-camera / --skip-gateway / --skip-protocols` 跳过未部署项。
1. **Windows 双路视频启动顺序（真实 USB 摄像头占用 8200）**：
   - 先启动真实 USB 摄像头服务（固定 `8200`，云端路径 `cam/cam1`；模拟器不会占用或结束该进程）；
   - 双击 **`1-启动模拟器与本地视频.bat`**（已默认 `--no-video --video-hub`）：
     - 控制面板：<http://127.0.0.1:8300>
     - USB 直播（外部）：`http://127.0.0.1:8200/stream?c=1`（云端 `cam/cam1`）
     - 指派画面（模拟器视频中枢）：`http://127.0.0.1:8210/stream?c=1`（云端 `cam/cam2`）
   - 等价命令行（在 `simulator/` 目录；如需连接本地后端先 `set SERVER_URL=http://127.0.0.1:5001`）：
     ```powershell
     python computer_simulator.py --url http://8.210.39.250 --no-video --video-hub
     # 旧版单视频模式（不使用外部 USB、模拟器自己占 8200）：
     python computer_simulator.py --url http://8.210.39.250 --video-port 8200
     # 只上报数据、不启动任何视频服务：
     python computer_simulator.py --url http://8.210.39.250 --no-video
     ```
   - 默认上报平台：`http://8.210.39.250`，可用环境变量 `SERVER_URL` 覆盖。
   - 若服务端启用了设备接口鉴权（`DEVICE_API_TOKEN`，学校服务器部署默认启用），启动前设置同名环境变量 `DEVICE_API_TOKEN`，模拟器会自动附带 `Authorization: Bearer` 请求头；也可写入 `config.yaml` 的 `transport.token`。
   - `--no-video --video-hub` 下不绑定 `8200`；若 `8200` 已被外部服务占用，模拟器不会报错退出，也不会尝试杀掉外部进程。`--video-hub-host` 默认 `0.0.0.0`，供同一热点内的 VM 拉取 `8210`。
2. 需要云端大屏同时显示 USB 直播与指派画面时，在 Ubuntu VM 上按 `deploy/edge-kit/video/video.env.example` 配置 `video.env`，运行 `sudo ./systemd/install_services.sh "$(pwd)" edge` 一条命令安装两个推流服务：`microfarm-pushcamera.service`（`8200 -> cam/cam1`）与 `microfarm-pushcamera-hub.service`（`8210 -> cam/cam2`）；推流脚本带 20 秒无新帧/发送队列卡死看门狗（详见 `deploy/edge-kit/README.md`）。
3. 接入真实 ESP32-S3 摄像头时，双击 **`3-启动真实摄像头中转.bat`**，输入摄像头 IP（默认 `192.168.43.10`），本机启动 `127.0.0.1:8100` 中转服务（仅本机调试或作为推流源，云端访问请走 edge-kit 主动推流/ESP32 定时直传）。

## 配置驱动与双角色

模拟器唯一实现在 `simulator/`，拓扑与物理参数全部来自 `config.yaml`，新增农场/网关/节点/传感器只需改 YAML，无需改代码：

- **拓扑**：`farm`、`gateway`（含 `local_rules` 本地规则）、`nodes[].sensors[]`、量程 `range`、`physics` 模型与 `noise_std`
- **采样周期**：`sampling.telemetry_interval / heartbeat_interval / command_interval`
- **可复现**：`clock.seed` 固定随机种子，`clock.speed` 虚拟时钟倍速，`clock.start_time` 可固定起始时间
- **物理模型**：`soil_moisture`（灌溉上升、蒸发下降）、`diurnal`（日周期温度）、`light`（与时间联动的光照）、`sine`、`random_walk`、`constant`
- **故障注入**：`node_offline`、`report_delay`、`packet_loss`、`duplicate_message`、`value_spike`、`clock_drift`、`gateway_offline`，均支持 `duration` 到期自动恢复
- **场景脚本**：`scenarios/*.yaml` 按虚拟时间轴编排事件，例：`moisture_drop_gateway_recovery`（湿度下降 → 断网 → 本地规则开阀 → 恢复补传）
- **双角色**：`role: gateway` 聚合多节点、断网本地缓存并补传、运行本地规则；`role: device`（`--node N-02`）单节点直连后端
- **传输层**：`sim_transport.py` 提供 `TransportAdapter` 接口与 `HTTP` / `MQTT` 适配器

示例：

```powershell
# gateway 模式，10 倍虚拟时钟，自动回放场景
python computer_simulator.py --url http://127.0.0.1:5001 --speed 10 --scenario moisture_drop_gateway_recovery
# device 模式，单节点直连
python computer_simulator.py --url http://127.0.0.1:5001 --role device --node N-02
# 单轮联调
python computer_simulator.py --url http://127.0.0.1:5001 --once
```

## 多协议节点接入与网关协议适配层

节点通信方式通过 `link.type` 配置，默认 `wifi-http`，保持旧配置兼容：

| 链路 | 实现特征 | 关键配置 |
|---|---|---|
| `wifi-http` | 直连网关，零延迟 | `delay_ms`、`rssi_dbm`、`snr_db` |
| `zigbee` | UDP/TCP 多跳、50–200ms 延迟、休眠集中上报、偶发重路由与短时断链 | `carrier`、`hops`、`route`、`reroute_probability/every`、`outage_*`、`sleep_interval_sec` |
| `lora` | UDP 承载、单包 ≤51 字节分片重组、200ms–2s 延迟、5%–15% 丢包、可配 RSSI/SNR | `loss_rate`、`max_retries`、`min/max_delay_ms`、`rssi_dbm`、`snr_db` |
| `rs485` | PTY 伪串口 + `AA55 + addr/type/msg_id/长度 + payload + CRC16` 自定义帧 | `addr`、`baud`、`corrupt_rate` |

- 每种链路对应一个协议 adapter，统一输出事件模型 `LinkEvent(node_sn, ts, seq, msg_id, msg_type, payload, link_type, link_quality)`。
- 网关协议适配层维护设备注册表、协议/节点级指标：`messages_sent/delivered/lost`、`packets_sent/lost`、`loss_rate`、`rtt_avg_ms`、`retransmissions`、`reroutes`、`outages`、`sleep_buffered`、`crc_errors` 等。
- 统一事件进入现有网关幂等队列（按 `msg_id` 去重）、断网本地缓存补传与本地规则；`GET /api/state` 返回 `protocol_metrics`、`device_registry`，另有 `GET /api/protocols`、`GET /api/registry`。
- 混合节点示例见 `config_mixed.yaml`（WiFi/ZigBee/LoRa/RS485 各 2 个节点），演示场景 `scenarios/mixed_protocol_demo.yaml`；首次联调可执行 `python setup_mixed_devices.py --url http://127.0.0.1:5001` 幂等注册新增节点。

```powershell
python computer_simulator.py --config config_mixed.yaml --scenario mixed_protocol_demo --speed 10
```

## 控制面 HTTP API（默认 8300）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/state` | 完整状态：传感器/执行器/虚拟时钟/队列/缓存/重连次数/故障/本地规则/最近报文/场景/协议指标/设备注册表 |
| GET | `/api/protocols`、`/api/registry` | 多协议链路指标与网关设备注册表 |
| POST | `/api/control/{start,pause,resume,stop}` | 启停模拟器 |
| POST | `/api/params` | 调参：`speed`、`interval`、`heartbeat_interval`、`command_interval`、`seed`、`sensor_params` |
| POST | `/api/faults/inject` | 注入故障：`{type, target, duration, params}` |
| POST | `/api/faults/clear` | 清除故障（`all: true` 或按 `type`/`fault_id`） |
| GET / POST | `/api/faults`、`/api/scenarios`、`/api/scenario/start`、`/api/scenario/stop` | 查询故障/场景与一键回放 |
| POST | `/api/sensor` / `/api/actuator` / `/api/report-now` / `/api/reset` | 兼容旧面板的控制接口 |

## 控制面板功能

- **顶部操作**：立即上报、默认变化函数、全部恢复自动、大屏视图、深色/浅色切换
- **自检与状态栏**：服务器连接状态、最近上报时间、报文序号、模拟时长、上报周期
- **演示场景**：正常 / 干旱告警 / 暴雨 / 高温；快捷键 `1~4` 切换场景、`空格` 暂停刷新、`R` 重置演示、`F` 全屏、`V` 大屏视图
- **本地视频源（双路）**：
  - 面板明确区分 **USB 直播 8200（外部）** 与 **指派画面 8210（模拟器视频中枢）**；`--no-video --video-hub` 时上传/载入/指派 API 仍可用，业务画面走 8210，不碰外部 8200
  - 拖拽或选择视频文件上传，后台自动解码为时间轴 JPEG 数据包并循环播放，支持 `mp4 / avi / mov / mkv / webm / m4v / flv`
  - 已上传视频列表，可指派到：全景 / 指派画面（`8210`）、A区种植区 `8201`、B区种植区 `8202`、温室育苗区 `8203`（分区保留 `8201~8213` 语义）
  - 分区指派会保存到本地 `zone_videos.json`，模拟器重启后自动恢复对应分区视频服务；`/api/video/zones` 返回 `hub_port=8210`、`hub_enabled`、`usb_port=8200`、`mode=hub|legacy`
- **传感器**：按节点（N-01 / N-02 / N-03）分页、搜索；点击传感器可设为自动模型、固定值或自定义函数表达式（变量 `t` 为开始后的秒数）
- **默认变化函数**：`def value(t, code)` 对所有未单独设置的传感器兜底，支持在面板中编辑/导入
- **执行器**：自动（跟随平台“灌溉控制”下发的指令）/ 手动开 / 手动关
- **摄像头**：每 10 秒从平台 `/api/cameras` 同步列表与在线状态
- **事件时间线**：最近操作、越界与恢复记录

## 视频推流与云端观看（FRP 已废弃）

- **FRP 已废弃**：仓库不再提供 frpc/frps 模板与隧道启动脚本，默认启动脚本不再调用 `frpc`/`frps`。
- 当前视频链路（双路）：Windows USB 直播 `8200`（外部，`cam/cam1`）与指派画面视频中枢 `8210`（本机，`cam/cam2`）→ Ubuntu VM 双 `deploy/edge-kit/video/push_camera.sh`（FFmpeg 转 H.264，20s 看门狗）→ 云端 MediaMTX RTSP（`8554`）→ LL-HLS（`8888` 或 nginx 同源 `/hls/`）；分区 `8201~8203` 保留。
- LL-HLS：MediaMTX 模板 `hlsVariant: lowLatency`，大屏 hls.js 默认 `lowLatencyMode: true`、`liveSyncDurationCount: 1`；如本地/现场不稳定，云端可设 `SCREEN_HLS_LLHLS=0` 回退普通 HLS（延迟约 4~8 秒）。
- 数据链路：模拟器/设备 → Ubuntu VM 边缘网关（`deploy/edge-kit/gateway`，HTTP 主动推送 + SQLite 离线队列）→ 云端。
- 若仅需定时画面，可使用 ESP32 定时 JPEG 直传（`hardware/camera/upload_main.py`），不依赖本机中转或任何隧道。

## 常见问题

- **启动/联调异常**：先运行 `python simulator/preflight.py`，按失败项的“下一步”处理；Windows 上 RS485 会自动从 PTY 回退到内存串口，属正常降级
- **面板打不开**：确认 `1-启动模拟器与本地视频.bat` 的黑窗口仍在运行；检查 8300 端口是否被占用
- **视频解码失败**：确认已安装 `opencv-python-headless`，且上传的是支持的视频格式
- **云端看不到画面**：分别确认本机 `http://127.0.0.1:8200/health`（USB 直播）与 `http://127.0.0.1:8210/health`（指派画面）正常；再检查 VM 上两个 systemd 推流服务 `microfarm-pushcamera`（`cam/cam1`）与 `microfarm-pushcamera-hub`（`cam/cam2`）是否都在推流（MediaMTX 日志出现对应路径 `is publishing to path 'cam/cam1'/'cam/cam2'`），以及大屏 HLS 路径是否一致
- **8200 被外部 USB 服务占用**：模拟器请用 `--no-video --video-hub` 启动，不要用旧单视频模式；模拟器不会抢占或重启外部 8200 服务，上传/指派画面在 8210 视频中枢
- **推流源未启动/卡死**：`push_camera.sh` 会按 `RECONNECT_DELAY` 自动重连；20 秒无新帧或发送队列卡死会被看门狗终止并重启 FFmpeg（`WATCHDOG_TIMEOUT` 可调）；确认 `video.env` 中 `WIN_HOST` 及 `8200`/`HUB_WIN_PORT=8210` 指向当前 Windows 热点 IP
- **传感器数值不更新**：检查面板状态栏是否显示“已暂停刷新”，按空格恢复
