# -*- coding: utf-8 -*-
"""微农云智节点共享协议逻辑（MicroPython / CPython 通用）。

真实固件 hardware/sensor/main.py 与 Wokwi 工程 wokwi/esp32s3_sensor/main.py
都从这里构造遥测/心跳/回执报文并换算继电器电平，确保两套运行环境共用同一套
引脚（hardware/pins.py）与协议字段，不产生两套实现。
"""

SENSOR_CODE = {
    "soil_temperature": "S-31",   # DS18B20 或 DHT 替代
    "soil_moisture": "S-32",      # 土壤湿度 ADC 或 DHT 替代
    "air_temperature": "S-33",    # DHT
    "air_humidity": "S-34",       # DHT
    "light": "S-35",              # 光敏 ADC
}

WIFI_STATUS = {
    1000: "IDLE", 1001: "CONNECTING", 1002: "WRONG_PASSWORD",
    1003: "NO_AP_FOUND", 1004: "CONNECT_FAIL",
}


def relay_level(on, active_low=True):
    """把“是否吸合”换算为 GPIO 输出电平。"""
    if active_low:
        return 0 if on else 1
    return 1 if on else 0


def relay_is_on(level, active_low=True):
    """根据继电器接线极性判断给定电平是否处于吸合状态。"""
    level = 1 if int(level) else 0
    return (level == 0) if active_low else (level == 1)


def measurement(sensor_code, value, quality=0):
    item = {"sensor_code": sensor_code, "value": value, "quality": int(quality)}
    return item


def build_telemetry_payload(node_sn, farm_id, seq, items, farm_id_field=True):
    payload = {"node_sn": node_sn, "seq": int(seq), "measurements": list(items)}
    if farm_id_field and farm_id is not None:
        payload["farm_id"] = int(farm_id)
    return payload


def build_heartbeat_payload(node_sn, battery=100, rssi=-60):
    return {"node_sn": node_sn, "battery": int(battery), "rssi": int(rssi)}


def build_ack_payload(status, result=""):
    return {"status": status, "result": str(result)[:200]}


def normalize_command(cmd):
    """把平台下发的灌溉指令归一化，非法指令返回 None。"""
    if not isinstance(cmd, dict):
        return None
    try:
        task_id = int(cmd.get("task_id"))
    except (TypeError, ValueError):
        return None
    action = cmd.get("action")
    if action not in ("start", "stop"):
        return None
    try:
        duration = int(cmd.get("duration_sec") or 0)
    except (TypeError, ValueError):
        duration = 0
    if action == "start" and duration <= 0:
        duration = 300
    return {"task_id": task_id, "action": action, "duration_sec": duration}


def iso_time_from_localtime(t):
    return "{:04d}-{:02d}-{:02d} {:02d}:{:02d}:{:02d}".format(
        t[0], t[1], t[2], t[3], t[4], t[5])
