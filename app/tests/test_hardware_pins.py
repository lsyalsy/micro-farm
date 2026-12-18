# -*- coding: utf-8 -*-
"""硬件单一引脚源、固件引用与 Wokwi 工程校验。"""
from __future__ import annotations

import ast
import importlib.util
import json
import py_compile
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
HW = ROOT / "hardware"
WOKWI = ROOT / "wokwi" / "esp32s3_sensor"


def load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_pinmap_has_no_conflicts_and_avoids_forbidden_pins():
    pins = load_module(HW / "pins.py", "microfarm_pins_test")
    assert pins.validate_pinmap() == []
    used = pins.used_pins()
    assert len(used) == len(set(used))
    assert not (set(used) & set(pins.FORBIDDEN_PINS))
    for pin in pins.analog_pins():
        assert 1 <= pin <= 10, "模拟量必须使用 ADC1"
    assert set(pins.STRAPPING_PINS) == {0, 3, 45, 46}
    used_strapping = set(used) & set(pins.STRAPPING_PINS)
    # strapping 引脚只允许已登记的既有板载例外
    assert used_strapping <= set(pins.LEGACY_STRAPPING_EXCEPTIONS)
    # 关键外设引脚固定且互不冲突
    assert pins.DHT_PIN == 4
    assert pins.LIGHT_ADC_PIN == 5
    assert pins.SOIL_MOISTURE_ADC_PIN == 6
    assert pins.DS18B20_PIN == 7
    assert pins.RGB_PIN == 16
    assert pins.RELAY_PIN == 45
    assert pins.LCD_SCL_PIN == 21 and pins.LCD_SDI_PIN == 47
    assert pins.LCD_CS_PIN == 42 and pins.LCD_RS_PIN == 41
    assert pins.LCD_BL_PIN == 14 and pins.LCD_TP_CS_PIN == 46
    assert pins.LCD_SDO_PIN == 48 and pins.LCD_TP_PEN_PIN == 2


def test_firmware_uses_shared_pin_and_protocol_modules():
    sensor_src = (HW / "sensor" / "main.py").read_text(encoding="utf-8")
    camera_src = (HW / "camera" / "main.py").read_text(encoding="utf-8")
    upload_src = (HW / "camera" / "upload_main.py").read_text(encoding="utf-8")
    for src in (sensor_src, camera_src, upload_src):
        assert "import pins" in src
    assert "import farm_core" in sensor_src
    # 业务代码不得再硬编码关键 GPIO 数字
    code_lines = [line.split("#", 1)[0] for line in sensor_src.splitlines()]
    active = "\n".join(code_lines)
    for pattern in ("DHT_PIN = 4", "LIGHT_ADC_PIN = 5", "RELAY_PIN = 45",
                    "RGB_PIN = 16", "Pin(4", "Pin(5", "Pin(45", "Pin(16"):
        assert pattern not in active, pattern
    camera_active = "\n".join(line.split("#", 1)[0] for line in camera_src.splitlines())
    assert "Pin(14" not in camera_active and "Pin(3," not in camera_active
    assert "pins.LCD_BL_PIN" in camera_active and "pins.WIFI_LED_PIN" in camera_active
    upload_active = "\n".join(line.split("#", 1)[0] for line in upload_src.splitlines())
    assert "Pin(14" not in upload_active and "Pin(3," not in upload_active


def test_farm_core_protocol_and_relay_logic():
    core = load_module(HW / "farm_core.py", "microfarm_core_test")
    assert core.SENSOR_CODE["soil_temperature"] == "S-31"
    assert core.SENSOR_CODE["air_temperature"] == "S-33"
    assert core.relay_level(True, True) == 0
    assert core.relay_level(False, True) == 1
    assert core.relay_is_on(0, True) is True
    assert core.relay_is_on(1, True) is False
    assert core.relay_level(True, False) == 1
    payload = core.build_telemetry_payload(
        "N-REAL", 2, 3,
        [core.measurement("S-33", 23.5), core.measurement("S-35", 30000, 0)])
    assert payload["node_sn"] == "N-REAL" and payload["farm_id"] == 2
    assert payload["seq"] == 3
    assert payload["measurements"][0] == {"sensor_code": "S-33", "value": 23.5, "quality": 0}
    assert core.build_heartbeat_payload("N-REAL", 88, -55) == {
        "node_sn": "N-REAL", "battery": 88, "rssi": -55}
    assert core.normalize_command({"task_id": "7", "action": "start"}) == {
        "task_id": 7, "action": "start", "duration_sec": 300}
    assert core.normalize_command({"task_id": 1, "action": "stop", "duration_sec": 0}) == {
        "task_id": 1, "action": "stop", "duration_sec": 0}
    assert core.normalize_command({"task_id": 1, "action": "open"}) is None
    assert core.build_ack_payload("done", "ok") == {"status": "done", "result": "ok"}


def test_wokwi_shared_files_are_byte_identical():
    for name in ("pins.py", "farm_core.py", "onewire.py", "ds18x20.py"):
        assert (WOKWI / name).read_bytes() == (HW / name).read_bytes(), f"{name} 未同步"


def test_wokwi_diagram_json_valid_and_matches_pinmap():
    pins = load_module(HW / "pins.py", "microfarm_pins_diagram_test")
    diagram = json.loads((WOKWI / "diagram.json").read_text(encoding="utf-8"))
    assert diagram["version"] == 1
    assert diagram["editor"] == "wokwi"
    parts = {p["id"]: p for p in diagram["parts"]}
    assert len(parts) == len(diagram["parts"]), "part id 重复"
    assert parts["esp"]["type"] == "board-esp32-s3-devkitc-1"
    assert "micropython" in parts["esp"]["attrs"]["env"]
    assert parts["relay1"]["attrs"].get("transistor") == "pnp"
    assert pins.RELAY_ACTIVE_LOW is True

    valid_pin_counts = {
        "board-esp32-s3-devkitc-1": None,
        "wokwi-dht22": {"VCC", "SDA", "NC", "GND"},
        "wokwi-photoresistor-sensor": {"PWR", "LED", "VCC", "GND", "DO", "AO"},
        "wokwi-potentiometer": {"VCC", "GND", "SIG"},
        "wokwi-ds18b20": {"VCC", "DQ", "GND"},
        "wokwi-neopixel": {"VDD", "VSS", "DIN", "DOUT"},
        "wokwi-relay-module": {"VCC", "GND", "IN", "NC", "COM", "NO"},
        "wokwi-ili9341": {"VCC", "GND", "CS", "RST", "D/C", "MOSI", "SCK", "LED", "MISO"},
        "wokwi-resistor": {"1", "2"},
    }
    for conn in diagram["connections"]:
        assert isinstance(conn, list) and len(conn) >= 2
        for endpoint in conn[:2]:
            if endpoint.startswith("$serialMonitor"):
                continue
            part_id, pin_name = endpoint.split(":", 1)
            assert part_id in parts, endpoint
            accepted = valid_pin_counts[parts[part_id]["type"]]
            if accepted is not None:
                assert pin_name in accepted, endpoint

    signal_map = {}
    for conn in diagram["connections"]:
        left, right = conn[0], conn[1]
        if left.startswith("esp:"):
            esp_pin, other = left.split(":", 1)[1], right
        elif right.startswith("esp:"):
            esp_pin, other = right.split(":", 1)[1], left
        else:
            continue
        if esp_pin in ("3V3.1", "GND.1", "TX", "RX"):
            continue
        signal_map.setdefault(esp_pin, []).append(other)

    expected = {
        "4": "dht1:SDA", "5": "ldr1:AO", "6": "soil1:SIG", "7": "ds1:DQ",
        "16": "rgb1:DIN", "45": "relay1:IN",
        "21": "lcd1:SCK", "47": "lcd1:MOSI", "48": "lcd1:MISO",
        "42": "lcd1:CS", "41": "lcd1:D/C", "14": "lcd1:LED",
    }
    for pin_str, endpoint in expected.items():
        assert endpoint in signal_map.get(pin_str, []), f"GPIO{pin_str} 应连接 {endpoint}"
    assert "esp:EN" in [conn[1] if conn[0] == "lcd1:RST" else conn[0]
                        for conn in diagram["connections"] if "lcd1:RST" in conn[:2]]
    # 关键引脚一一对应，无重复占用
    for pin_str in ("4", "5", "6", "7", "16", "45", "21", "47", "48", "42", "41", "14"):
        devices = [x for x in signal_map[pin_str] if not x.startswith("r1:")]
        assert len(devices) == 1, f"GPIO{pin_str} 连接冲突: {devices}"


def test_hardware_and_wokwi_python_sources_compile():
    for path in list(HW.glob("*.py")) + list((HW / "sensor").glob("*.py")) + \
            list((HW / "camera").glob("*.py")) + list(WOKWI.glob("*.py")):
        py_compile.compile(str(path), doraise=True)
        ast.parse(path.read_text(encoding="utf-8"))
    wokwi_main = (WOKWI / "main.py").read_text(encoding="utf-8")
    assert "import pins" in wokwi_main and "import farm_core" in wokwi_main
    assert 'transistor": "pnp' in (WOKWI / "diagram.json").read_text(encoding="utf-8")
