# -*- coding: utf-8 -*-
"""模拟器 YAML 配置加载与规范化。

配置驱动模拟器的农场/网关/节点/传感器拓扑、采样周期、量程、噪声、初始值、
物理模型、故障注入与本地规则，新增设备只需改 YAML，无需改代码。
"""
from __future__ import annotations

import copy
import os
from pathlib import Path

import yaml

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = BASE_DIR / "config.yaml"

DEFAULT_SAMPLING = {
    "telemetry_interval": 10,
    "heartbeat_interval": 30,
    "command_interval": 5,
}
DEFAULT_CLOCK = {"seed": 20261217, "speed": 1.0, "start_time": None}
DEFAULT_TRANSPORT = {"type": "http", "timeout": 8}
DEFAULT_GATEWAY = {"id": "GW-001", "command_node": "N-01", "irrigation_node": "N-01",
                   "local_rules": [], "cache": {"max_messages": 500}}
DEFAULT_SENSOR_PHYSICS = {"model": "constant", "value": 0.0, "noise_std": 0.0}

LINK_TYPES = ("wifi-http", "zigbee", "lora", "rs485")
_LINK_ALIASES = {
    "wifi-http": "wifi-http", "wifi_http": "wifi-http", "wifi": "wifi-http", "http": "wifi-http",
    "zigbee": "zigbee", "zb": "zigbee",
    "lora": "lora", "lorawan": "lora",
    "rs485": "rs485", "serial": "rs485", "uart": "rs485",
}
DEFAULT_PROTOCOLS = {
    "wifi-http": {"delay_ms": 0, "rssi_dbm": -45, "snr_db": 20.0},
    "zigbee": {
        "carrier": "udp", "min_delay_ms": 50, "max_delay_ms": 200, "hops": 2,
        "route": None, "reroute_probability": 0.08, "reroute_every": 0,
        "outage_probability": 0.02, "outage_min_ms": 150, "outage_max_ms": 600,
        "sleep_interval_sec": 0, "rssi_dbm": -70, "snr_db": 8.0,
    },
    "lora": {
        "carrier": "udp", "max_packet_bytes": 51, "min_delay_ms": 200, "max_delay_ms": 2000,
        "loss_rate": 0.10, "max_retries": 3, "retry_interval_ms": 2500,
        "rssi_dbm": -112, "snr_db": 7.5,
    },
    "rs485": {
        "min_delay_ms": 5, "max_delay_ms": 30, "baud": 9600, "corrupt_rate": 0.0,
    },
}

_PHYSICS_KEYS = {
    "model", "initial", "value", "base", "amplitude", "period", "phase", "noise_std",
    "mean", "peak_hour", "max", "min", "sunrise", "sunset", "evaporation_per_hour",
    "irrigation_per_sec", "step_std", "reversion", "clamp",
}


def _default_config() -> dict:
    if DEFAULT_CONFIG_PATH.is_file():
        with open(DEFAULT_CONFIG_PATH, encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    return {}


def deep_merge(base: dict, override: dict) -> dict:
    """递归合并字典（列表整体替换）。"""
    result = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def normalize_sensor(sensor: dict) -> dict:
    sensor = copy.deepcopy(sensor or {})
    sensor.setdefault("code", "")
    sensor.setdefault("name", sensor.get("code", ""))
    sensor.setdefault("metric", sensor.get("code", ""))
    sensor.setdefault("unit", "")
    rng = sensor.get("range") or [sensor.get("range_min", 0), sensor.get("range_max", 100)]
    sensor["range"] = [float(rng[0]), float(rng[1])]
    sensor["range_min"] = sensor["range"][0]
    sensor["range_max"] = sensor["range"][1]
    physics = sensor.get("physics") or {}
    if not isinstance(physics, dict):
        physics = {"model": str(physics)}
    physics = {k: v for k, v in physics.items() if k in _PHYSICS_KEYS or not k.startswith("_")}
    physics.setdefault("model", "sine" if "base" in physics else "constant")
    physics.setdefault("noise_std", 0.0)
    sensor["physics"] = physics
    sensor.setdefault("period_min", 5)
    return sensor


def normalize_link(link, node_sn: str = "") -> dict:
    """规范化节点通信方式：支持字符串或字典，兼容 link/link_type/protocol 字段。"""
    if link is None or link == "":
        link = {"type": "wifi-http"}
    elif isinstance(link, str):
        link = {"type": link}
    elif not isinstance(link, dict):
        raise ValueError(f"节点 {node_sn} 的 link 配置格式不正确")
    link = copy.deepcopy(link)
    raw_type = str(link.get("type") or link.get("protocol") or "wifi-http").strip().lower()
    link_type = _LINK_ALIASES.get(raw_type)
    if not link_type:
        raise ValueError(f"节点 {node_sn} 通信方式不支持：{raw_type}；可选 {', '.join(LINK_TYPES)}")
    link["type"] = link_type
    return link


def normalize_node(node: dict) -> dict:
    node = copy.deepcopy(node or {})
    node.setdefault("sn", "")
    node.setdefault("name", node["sn"])
    node.setdefault("battery", 90)
    node.setdefault("rssi", -55)
    node.setdefault("sensors", [])
    raw_link = node.get("link", node.get("link_type", node.get("protocol")))
    node["link"] = normalize_link(raw_link, node["sn"])
    node["sensors"] = [normalize_sensor(s) for s in node["sensors"]]
    return node


def normalize_config(config: dict | None = None, *,
                     defaults: bool = True) -> dict:
    """补齐默认字段；传入自定义 nodes 时不混入默认节点与默认本地规则。"""
    user_cfg = copy.deepcopy(config or {})
    base = _default_config() if defaults else {}
    if user_cfg.get("nodes"):
        base = copy.deepcopy(base)
        base_gw = base.get("gateway")
        user_gw = user_cfg.get("gateway")
        user_gw = user_gw if isinstance(user_gw, dict) else {}
        if isinstance(base_gw, dict) and "local_rules" not in user_gw:
            base_gw["local_rules"] = []
    cfg = deep_merge(base, user_cfg)
    cfg.setdefault("version", 1)
    cfg.setdefault("role", "gateway")
    if str(cfg.get("role", "")).lower() not in ("device", "gateway"):
        raise ValueError("role 只能是 device 或 gateway")
    cfg["role"] = str(cfg["role"]).lower()

    farm = cfg.get("farm") or {}
    if not isinstance(farm, dict):
        farm = {"id": farm}
    farm.setdefault("id", cfg.get("farm_id", 1))
    farm.setdefault("name", "微农园")
    cfg["farm"] = farm
    cfg["farm_id"] = int(farm["id"])

    gateway = deep_merge(DEFAULT_GATEWAY, cfg.get("gateway") or {})
    gateway.setdefault("local_rules", [])
    gateway.setdefault("cache", {"max_messages": 500})
    gateway["cache"].setdefault("max_messages", 500)
    cfg["gateway"] = gateway

    cfg["clock"] = deep_merge(DEFAULT_CLOCK, cfg.get("clock") or {})
    cfg["sampling"] = deep_merge(DEFAULT_SAMPLING, cfg.get("sampling") or {})
    cfg["transport"] = deep_merge(DEFAULT_TRANSPORT, cfg.get("transport") or {})
    protocols = copy.deepcopy(DEFAULT_PROTOCOLS)
    for name, opts in (cfg.get("protocols") or {}).items():
        if isinstance(opts, dict) and name in protocols:
            protocols[name] = deep_merge(protocols[name], opts)
    cfg["protocols"] = protocols
    cfg.setdefault("device", {"node_sn": None})
    if not isinstance(cfg["device"], dict):
        cfg["device"] = {"node_sn": cfg["device"]}
    cfg.setdefault("scenarios", {})
    if not isinstance(cfg["scenarios"], dict):
        cfg["scenarios"] = {"dir": cfg["scenarios"]}

    nodes = cfg.get("nodes")
    if not nodes:
        if defaults:
            # 默认配置正常包含节点；空配置时回退到内置最小节点，避免崩溃
            nodes = [{"sn": "N-01", "name": "节点 N-01", "sensors": [
                {"code": "S-01", "name": "空气温度", "metric": "air_temperature",
                 "unit": "℃", "range": [-10, 50],
                 "physics": {"model": "diurnal", "mean": 23, "amplitude": 4, "noise_std": 0.1}},
            ]}]
        else:
            nodes = []
    cfg["nodes"] = [normalize_node(n) for n in nodes]

    # 校验编号唯一
    codes = [s["code"] for n in cfg["nodes"] for s in n["sensors"]]
    if len(codes) != len(set(codes)):
        dup = sorted({c for c in codes if codes.count(c) > 1})
        raise ValueError(f"传感器编号重复：{dup}")
    sns = [n["sn"] for n in cfg["nodes"]]
    if len(sns) != len(set(sns)):
        raise ValueError("节点编号重复")
    return cfg


def load_config(path: str | os.PathLike | None = None, overrides: dict | None = None) -> dict:
    """读取 YAML 配置并规范化；path 为空时读取默认 config.yaml。"""
    cfg = {}
    if path:
        p = Path(path)
        with open(p, encoding="utf-8") as f:
            cfg = yaml.safe_load(f) or {}
    elif DEFAULT_CONFIG_PATH.is_file():
        with open(DEFAULT_CONFIG_PATH, encoding="utf-8") as f:
            cfg = yaml.safe_load(f) or {}
    if overrides:
        cfg = deep_merge(cfg, overrides)
    return normalize_config(cfg)


def iter_sensors(config: dict):
    for node in config.get("nodes", []):
        for sensor in node.get("sensors", []):
            yield node, sensor


def sensor_map(config: dict) -> dict[str, dict]:
    return {s["code"]: s for _, s in iter_sensors(config)}


def node_map(config: dict) -> dict[str, dict]:
    return {n["sn"]: n for n in config.get("nodes", [])}


def get_sensor(config: dict, code: str) -> dict | None:
    for _, sensor in iter_sensors(config):
        if sensor["code"] == code:
            return sensor
    return None


def node_sensor_codes(node: dict) -> list[str]:
    return [s["code"] for s in node.get("sensors", [])]
