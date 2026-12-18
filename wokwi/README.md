# Wokwi 仿真工程

本目录用于在没有真实 ESP32-S3 硬件时验证微农园节点接线与上报协议。

- 工程：`esp32s3_sensor/`（`diagram.json` + MicroPython `main.py` + 共享模块副本）
- 单一来源：`pins.py`、`farm_core.py`、`onewire.py`、`ds18x20.py` 均由 `sync_shared.py` 从 `hardware/` 同步；测试校验逐字节一致。
- 完整引脚表、Wokwi 支持调研、等价关系与运行步骤见 [docs/hardware-pinmap.md](../docs/hardware-pinmap.md)。

快速使用：

```bash
python3 wokwi/sync_shared.py
```

然后在 Wokwi 新建 ESP32-S3 项目，导入 `wokwi/esp32s3_sensor/` 全部文件并运行。
Wokwi 不支持 OV2640 摄像头与真实射频模块：摄像头用 `simulator/camera_service.py` 本地视频服务替代，LoRa/ZigBee/RS485 用 `simulator/sim_links.py` 协议模拟器替代，等价关系见引脚文档。
