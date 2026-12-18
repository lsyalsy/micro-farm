# -*- coding: utf-8 -*-
"""模拟器 YAML 配置加载与规范化。

配置驱动模拟器的农场/网关/节点/传感器拓扑、采样周期、量程、噪声、初始值、
物理模型、故障注入与本地规则，新增设备只需改 YAML，无需改代码。
"""
from __future__ import annotations

import copy
import math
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
                   "local_rules": [], "cache": {"max_messages": 500},
                   "queue": {"max_messages": 5000}}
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


def _finite_float(value, label: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} 必须是数字：{value!r}") from exc
    if not math.isfinite(number):
        raise ValueError(f"{label} 必须是有限数字：{value!r}")
    return number


def _positive_number(value, label: str) -> float:
    number = _finite_float(value, label)
    if number <= 0:
        raise ValueError(f"{label} 必须大于 0：{value!r}")
    return number


def _int_range(value, label: str, lo: int, hi: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} 必须是整数：{value!r}") from exc
    if number < lo or number > hi:
        raise ValueError(f"{label} 需在 {lo}~{hi} 之间：{value!r}")
    return number


def normalize_sensor(sensor: dict) -> dict:
    if not isinstance(sensor, dict):
        raise ValueError("sensors 列表项必须是映射")
    sensor = copy.deepcopy(sensor)
    sensor.setdefault("code", "")
    sensor.setdefault("name", sensor.get("code", ""))
    sensor.setdefault("metric", sensor.get("code", ""))
    sensor.setdefault("unit", "")
    rng = sensor.get("range") or [sensor.get("range_min", 0), sensor.get("range_max", 100)]
    if not isinstance(rng, (list, tuple)) or len(rng) != 2:
        raise ValueError(f"传感器 {sensor['code']} 的 range 必须是 [min, max]")
    rmin = _finite_float(rng[0], f"传感器 {sensor['code']} range_min")
    rmax = _finite_float(rng[1], f"传感器 {sensor['code']} range_max")
    if rmin > rmax:
        raise ValueError(f"传感器 {sensor['code']} 的 range 下限不能大于上限")
    sensor["range"] = [rmin, rmax]
    sensor["range_min"] = sensor["range"][0]
    sensor["range_max"] = sensor["range"][1]
    physics = sensor.get("physics") or {}
    if not isinstance(physics, dict):
        physics = {"model": str(physics)}
    physics = {k: v for k, v in physics.items() if k in _PHYSICS_KEYS or not k.startswith("_")}
    physics.setdefault("model", "sine" if "base" in physics else "constant")
    noise_std = _finite_float(physics.get("noise_std", 0.0),
                              f"传感器 {sensor['code']} noise_std")
    if noise_std < 0:
        raise ValueError(f"传感器 {sensor['code']} noise_std 不能为负数")
    physics["noise_std"] = noise_std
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
    if link_type == "zigbee":
        carrier = str(link.get("carrier", "udp") or "udp").lower()
        if carrier not in ("udp", "tcp"):
            raise ValueError(f"节点 {node_sn} 的 ZigBee carrier 仅支持 udp/tcp：{carrier}")
        link["carrier"] = carrier
        if "hops" in link:
            link["hops"] = _int_range(link["hops"], f"节点 {node_sn} hops", 1, 32)
        if "sleep_interval_sec" in link:
            link["sleep_interval_sec"] = max(
                0.0, _finite_float(link["sleep_interval_sec"], f"节点 {node_sn} sleep_interval_sec"))
    elif link_type == "lora":
        if "max_packet_bytes" in link:
            link["max_packet_bytes"] = _int_range(
                link["max_packet_bytes"], f"节点 {node_sn} max_packet_bytes", 11, 51)
        if "loss_rate" in link:
            rate = _finite_float(link["loss_rate"], f"节点 {node_sn} loss_rate")
            link["loss_rate"] = min(1.0, max(0.0, rate))
    elif link_type == "rs485":
        if "corrupt_rate" in link:
            rate = _finite_float(link["corrupt_rate"], f"节点 {node_sn} corrupt_rate")
            link["corrupt_rate"] = min(1.0, max(0.0, rate))
        if "addr" in link:
            link["addr"] = _int_range(link["addr"], f"节点 {node_sn} addr", 0, 255)
    return link


def normalize_protocol_opts(name: str, opts) -> dict:
    """校验顶层 protocols.<name> 默认参数。"""
    if not isinstance(opts, dict):
        raise ValueError(f"protocols.{name} 必须是映射")
    opts = copy.deepcopy(opts)
    if name == "lora":
        if "max_packet_bytes" in opts:
            opts["max_packet_bytes"] = _int_range(
                opts["max_packet_bytes"], "protocols.lora.max_packet_bytes", 11, 51)
        if "loss_rate" in opts:
            rate = _finite_float(opts["loss_rate"], "protocols.lora.loss_rate")
            opts["loss_rate"] = min(1.0, max(0.0, rate))
        if "max_retries" in opts:
            opts["max_retries"] = _int_range(
                opts["max_retries"], "protocols.lora.max_retries", 0, 20)
        for key in ("min_delay_ms", "max_delay_ms", "retry_interval_ms"):
            if key in opts:
                opts[key] = max(0.0, _finite_float(opts[key], f"protocols.lora.{key}"))
    elif name == "zigbee":
        if "carrier" in opts:
            carrier = str(opts["carrier"] or "udp").lower()
            if carrier not in ("udp", "tcp"):
                raise ValueError(f"protocols.zigbee.carrier 仅支持 udp/tcp：{carrier}")
            opts["carrier"] = carrier
        if "hops" in opts:
            opts["hops"] = _int_range(opts["hops"], "protocols.zigbee.hops", 1, 32)
        if "sleep_interval_sec" in opts:
            opts["sleep_interval_sec"] = max(
                0.0, _finite_float(opts["sleep_interval_sec"], "protocols.zigbee.sleep_interval_sec"))
        for key in ("reroute_probability", "outage_probability"):
            if key in opts:
                rate = _finite_float(opts[key], f"protocols.zigbee.{key}")
                opts[key] = min(1.0, max(0.0, rate))
    elif name == "rs485":
        if "corrupt_rate" in opts:
            rate = _finite_float(opts["corrupt_rate"], "protocols.rs485.corrupt_rate")
            opts["corrupt_rate"] = min(1.0, max(0.0, rate))
        if "baud" in opts:
            opts["baud"] = _int_range(opts["baud"], "protocols.rs485.baud", 1, 4000000)
    return opts


def normalize_node(node: dict) -> dict:
    if not isinstance(node, dict):
        raise ValueError("nodes 列表项必须是映射")
    node = copy.deepcopy(node)
    node.setdefault("sn", "")
    if not str(node["sn"]).strip():
        raise ValueError("节点 sn 不能为空")
    node["sn"] = str(node["sn"]).strip()
    node.setdefault("name", node["sn"])
    node.setdefault("battery", 90)
    node.setdefault("rssi", -55)
    node.setdefault("sensors", [])
    if not isinstance(node["sensors"], list):
        raise ValueError(f"节点 {node['sn']} 的 sensors 必须是列表")
    raw_link = node.get("link", node.get("link_type", node.get("protocol")))
    node["link"] = normalize_link(raw_link, node["sn"])
    node["sensors"] = [normalize_sensor(s) for s in node["sensors"]]
    return node


def normalize_config(config: dict | None = None, *,
                     defaults: bool = True) -> dict:
    """补齐默认字段；传入自定义 nodes 时不混入默认节点与默认本地规则。"""
    if config is not None and not isinstance(config, dict):
        raise ValueError("配置顶层必须是映射（key: value）")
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
    for _section in ("farm", "gateway", "clock", "sampling", "transport", "protocols"):
        _value = cfg.get(_section)
        if _value is not None and not isinstance(_value, dict):
            raise ValueError(f"{_section} 必须是映射（key: value）")
    farm = cfg.get("farm") if isinstance(cfg.get("farm"), dict) else {}
    farm.setdefault("id", cfg.get("farm_id", 1))
    farm.setdefault("name", "微农园")
    cfg["farm"] = farm
    try:
        cfg["farm_id"] = int(farm["id"])
    except (TypeError, ValueError) as exc:
        raise ValueError(f"farm.id 必须是整数：{farm['id']!r}") from exc

    gateway = deep_merge(DEFAULT_GATEWAY, cfg.get("gateway") or {})
    gateway.setdefault("local_rules", [])
    if not isinstance(gateway["local_rules"], list):
        raise ValueError("gateway.local_rules 必须是列表")
    for _key in ("cache", "queue"):
        if not isinstance(gateway.get(_key), dict):
            raise ValueError(f"gateway.{_key} 必须是映射（key: value）")
    gateway.setdefault("cache", {"max_messages": 500})
    gateway["cache"].setdefault("max_messages", 500)
    gateway["cache"]["max_messages"] = _int_range(
        gateway["cache"]["max_messages"], "gateway.cache.max_messages", 1, 100000)
    gateway.setdefault("queue", {"max_messages": 5000})
    gateway["queue"].setdefault("max_messages", 5000)
    gateway["queue"]["max_messages"] = _int_range(
        gateway["queue"]["max_messages"], "gateway.queue.max_messages", 1, 200000)
    cfg["gateway"] = gateway

    cfg["clock"] = deep_merge(DEFAULT_CLOCK, cfg.get("clock") or {})
    cfg["clock"]["speed"] = max(0.0, _finite_float(cfg["clock"].get("speed", 1.0), "clock.speed"))
    try:
        cfg["clock"]["seed"] = int(cfg["clock"].get("seed", 0))
    except (TypeError, ValueError) as exc:
        raise ValueError("clock.seed 必须是整数") from exc
    cfg["sampling"] = deep_merge(DEFAULT_SAMPLING, cfg.get("sampling") or {})
    for _key in ("telemetry_interval", "heartbeat_interval", "command_interval"):
        cfg["sampling"][_key] = _positive_number(
            cfg["sampling"].get(_key), f"sampling.{_key}")
    cfg["transport"] = deep_merge(DEFAULT_TRANSPORT, cfg.get("transport") or {})
    if str(cfg["transport"].get("type", "http")).lower() not in ("http", "mqtt"):
        raise ValueError(f"transport.type 仅支持 http/mqtt：{cfg['transport'].get('type')!r}")
    cfg["transport"]["timeout"] = _positive_number(
        cfg["transport"].get("timeout", 8), "transport.timeout")
    if isinstance(cfg["transport"].get("mqtt"), dict) and "port" in cfg["transport"]["mqtt"]:
        cfg["transport"]["mqtt"]["port"] = _int_range(
            cfg["transport"]["mqtt"]["port"], "transport.mqtt.port", 1, 65535)
    protocols = copy.deepcopy(DEFAULT_PROTOCOLS)
    for name, opts in (cfg.get("protocols") or {}).items():
        if name in protocols:
            if not isinstance(opts, dict):
                raise ValueError(f"protocols.{name} 必须是映射")
            protocols[name] = normalize_protocol_opts(
                name, deep_merge(protocols[name], opts))
    cfg["protocols"] = protocols
    cfg.setdefault("device", {"node_sn": None})
    if not isinstance(cfg["device"], dict):
        cfg["device"] = {"node_sn": cfg["device"]}
    cfg.setdefault("scenarios", {})
    if not isinstance(cfg["scenarios"], dict):
        cfg["scenarios"] = {"dir": cfg["scenarios"]}

    nodes = cfg.get("nodes")
    if nodes is not None and not isinstance(nodes, list):
        raise ValueError("nodes 必须是列表")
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
    p = Path(path) if path else (DEFAULT_CONFIG_PATH if DEFAULT_CONFIG_PATH.is_file() else None)
    if p is not None:
        try:
            with open(p, encoding="utf-8") as f:
                cfg = yaml.safe_load(f) or {}
        except FileNotFoundError as exc:
            raise ValueError(f"配置文件不存在：{p}") from exc
        except yaml.YAMLError as exc:
            raise ValueError(f"配置文件 YAML 解析失败 {p}：{exc}") from exc
        except OSError as exc:
            raise ValueError(f"配置文件读取失败 {p}：{exc}") from exc
    if not isinstance(cfg, dict):
        raise ValueError(f"配置文件顶层必须是映射（key: value）：{p}")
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
