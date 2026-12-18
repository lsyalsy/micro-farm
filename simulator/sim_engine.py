# -*- coding: utf-8 -*-
"""模拟器核心引擎：双角色、物理模型、故障注入、本地缓存补传、本地规则与场景回放。"""
from __future__ import annotations

import json
import math
import os
import random
import threading
import time
from collections import deque
from datetime import datetime

from sim_clock import VirtualClock, TZ
from sim_config import (load_config, normalize_config, node_sensor_codes,
                        sensor_map, node_map, iter_sensors)
from sim_faults import FaultManager, FAULT_TYPES
from sim_links import DeviceRegistry, LinkEvent, LinkManager
from sim_physics import PhysicsModel
from sim_scenarios import ScenarioPlayer, list_scenarios, load_scenario
from sim_transport import create_transport, TransportResult

EXPR_GLOBALS = {
    "sin": math.sin, "cos": math.cos, "tan": math.tan,
    "asin": math.asin, "acos": math.acos, "atan": math.atan,
    "sqrt": math.sqrt, "exp": math.exp, "log": math.log,
    "floor": math.floor, "ceil": math.ceil, "abs": abs,
    "min": min, "max": max, "round": round, "pow": pow,
    "pi": math.pi, "e": math.e,
}


def ts_str(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


class SimState:
    """模拟器状态与执行引擎。

    兼容旧版构造方式 ``SimState(url, interval, heartbeat, command_interval)``，
    同时支持传入 YAML 配置路径/dict 与自定义虚拟时钟、传输适配器。
    """

    def __init__(self, url: str | None = None, interval: int | None = None,
                 heartbeat: int | None = None, command_interval: int | None = None,
                 *, config: dict | None = None, config_path: str | None = None,
                 role: str | None = None, node_sn: str | None = None,
                 clock: VirtualClock | None = None, transport=None,
                 seed: int | None = None, speed: float | None = None,
                 start_time=None, base_url: str | None = None):
        if config is not None:
            cfg = normalize_config(config)
        else:
            cfg = load_config(config_path)
        if role:
            cfg["role"] = str(role).lower()
        if interval is not None:
            cfg["sampling"]["telemetry_interval"] = interval
        if heartbeat is not None:
            cfg["sampling"]["heartbeat_interval"] = heartbeat
        if command_interval is not None:
            cfg["sampling"]["command_interval"] = command_interval
        if seed is not None:
            cfg["clock"]["seed"] = seed
        if speed is not None:
            cfg["clock"]["speed"] = speed
        if start_time is not None:
            cfg["clock"]["start_time"] = start_time
        self.config = cfg
        self.role = cfg["role"]
        self.farm_id = int(cfg["farm_id"])
        self.url = (url or base_url or getattr(transport, "base_url", None)
                    or "http://127.0.0.1:5001").rstrip("/")

        self.seed = int(cfg["clock"].get("seed", 0))
        self.rng = random.Random(self.seed)
        self.clock = clock or VirtualClock(
            start_time=cfg["clock"].get("start_time"),
            speed=float(cfg["clock"].get("speed", 1.0)),
            paused=False,
        )
        self.transport = transport or create_transport(cfg, self.url)

        self.lock = threading.RLock()
        self.started_at = self.clock.now()
        self.running = True
        self.paused = False
        # 服务进程内设置该路径后，“暂停所有输出”会同步暂停独立视频子进程
        self.pause_flag_path: str | None = None

        self.nodes = cfg.get("nodes", [])
        self.node_by_sn = node_map(cfg)
        self.sensor_by_code = sensor_map(cfg)
        self.command_node = cfg["gateway"].get("command_node") or (
            self.nodes[0]["sn"] if self.nodes else "N-01")
        self.irrigation_node = cfg["gateway"].get("irrigation_node") or self.command_node
        if self.role == "device":
            chosen = node_sn or cfg.get("device", {}).get("node_sn") or (
                self.nodes[0]["sn"] if self.nodes else None)
            self.active_node_sns = [chosen] if chosen in self.node_by_sn else [
                self.nodes[0]["sn"] if self.nodes else ""]
            if self.active_node_sns:
                self.command_node = self.active_node_sns[0]
                self.irrigation_node = self.active_node_sns[0]
        else:
            self.active_node_sns = [n["sn"] for n in self.nodes]

        self.interval = float(cfg["sampling"]["telemetry_interval"])
        self.heartbeat_interval = float(cfg["sampling"]["heartbeat_interval"])
        self.command_interval = float(cfg["sampling"]["command_interval"])
        self.max_cache = max(1, min(100000, int(cfg["gateway"].get("cache", {}).get("max_messages", 500))))
        self.max_queue = max(1, min(200000, int(
            cfg["gateway"].get("queue", {}).get("max_messages", 5000))))

        self.physics = PhysicsModel(cfg, self.rng)
        self.faults = FaultManager(self.rng)
        self.scenario = ScenarioPlayer()
        # 网关协议适配层（device 模式单节点直连后端，不经过节点链路）
        self.links: LinkManager | None = None
        if self.role == "gateway":
            self.registry = DeviceRegistry()
            self.links = LinkManager(
                cfg, self.registry, self.rng,
                gateway_sn=cfg["gateway"].get("id", "GW-001"))

        # 旧面板兼容状态
        self.overrides: dict[str, dict] = {}
        self.script_source = ""
        self.script_func = None
        self.script_error = ""
        self.last_report_ts = ""
        self.last_report_ok: bool | None = None
        self.last_error = ""
        self.seq = 0
        self._seq_by_node: dict[str, int] = {sn: 0 for sn in self.active_node_sns}
        self._heartbeat_seq: dict[str, int] = {sn: 0 for sn in self.active_node_sns}
        self._seen_event_ids: deque = deque(maxlen=2000)
        self._seen_event_id_set: set[str] = set()
        self.last_uploaded: dict[str, float] = {}
        self.actuator_mode = "auto"
        self.active_task: dict | None = None
        self.cameras: list[dict] = []
        self.cameras_error = ""
        self.cameras_fetched_at = 0.0

        # 队列 / 缓存 / 统计
        self._msg_seq = 0
        self.outbox: list[dict] = []
        self.cache: list[dict] = []
        self.recent_messages: deque = deque(maxlen=50)
        self.events: deque = deque(maxlen=300)
        self.stats = {
            "sent": 0, "failed": 0, "dropped": 0, "duplicated": 0,
            "cached": 0, "flushed": 0, "reconnects": 0,
            "telemetry_sent": 0, "heartbeats_sent": 0, "acks_sent": 0,
            "local_rule_fired": 0, "cache_dropped": 0, "queue_dropped": 0,
            "link_events_received": 0, "link_duplicates": 0,
        }
        self._link_down = False
        self._was_gateway_offline = False
        self._offline_nodes: set[str] = set()
        self._rule_state: dict[str, dict] = {}

        now = self.clock.now()
        self.next_telemetry_at = {sn: now for sn in self.active_node_sns}
        self.next_heartbeat_at = {sn: now for sn in self.active_node_sns}
        self.next_command_at = now
        self.report_event = threading.Event()
        self.force_heartbeat = threading.Event()
        self.log_event(f"模拟器启动：角色={self.role}，节点={','.join(self.active_node_sns)}，"
                       f"种子={self.seed}，倍速={self.clock.speed()}x")

    # ------------------------------------------------------------ 兼容基础方法
    def elapsed(self) -> float:
        return max(0.0, self.clock.now() - self.started_at)

    def log_event(self, text: str, cls: str = "") -> None:
        with self.lock:
            self.events.appendleft({
                "t": ts_str(self.clock.now_dt())[11:],
                "ts": ts_str(self.clock.now_dt()),
                "text": text, "cls": cls,
            })

    def record_upload(self, values: dict[str, float]) -> None:
        with self.lock:
            self.last_uploaded.update(values)

    def set_actuator(self, mode: str) -> tuple[bool, str]:
        if mode not in ("auto", "on", "off"):
            return False, "未知执行器模式"
        with self.lock:
            self.actuator_mode = mode
        msg = {"auto": "执行器已恢复自动（跟随平台灌溉指令）",
               "on": "执行器已手动吸合（开）",
               "off": "执行器已手动断开（关）"}[mode]
        self.log_event(msg)
        return True, msg

    def relay_on(self) -> bool:
        with self.lock:
            mode = self.actuator_mode
            task = self.active_task
        if mode == "on":
            return True
        if mode == "off":
            return False
        return bool(task and self.clock.now() < task["until"])

    # ------------------------------------------------------------ 数值计算与覆盖
    def _override_value(self, code: str, now: float):
        with self.lock:
            override = dict(self.overrides[code]) if code in self.overrides else None
            script_func = self.script_func
            script_error = self.script_error
        source, error, value = "auto", "", None
        if override:
            if override["mode"] == "fixed":
                value, source = override["value"], "fixed"
            elif override["mode"] == "formula":
                try:
                    compiled = override.get("_compiled")
                    if compiled is None:
                        compiled = compile(override["expr"], "<公式>", "eval")
                        with self.lock:
                            if code in self.overrides:
                                self.overrides[code]["_compiled"] = compiled
                    env = dict(EXPR_GLOBALS)
                    env["t"] = self.elapsed()
                    value = float(eval(compiled, {"__builtins__": {}}, env))  # noqa: S307
                    source = "formula"
                except Exception as exc:
                    error = f"公式计算失败：{exc}"
                    value = None
        if value is None and script_func is not None:
            try:
                res = script_func(self.elapsed(), code)
                if res is not None:
                    value = float(res)
                    source = "script"
            except Exception as exc:
                error = f"函数脚本执行失败：{exc}"
        return value, source, error

    def _sample_value(self, node: dict, sensor: dict, now: float, *,
                      noisy: bool = True) -> float:
        code = sensor["code"]
        value, source, _ = self._override_value(code, now)
        if value is None:
            now_dt = self.clock.dt_at(now)
            value = self.physics.sample(sensor, now_dt, now, noisy=noisy)
            source = "auto"
        value = self.faults.apply_value_fault(node["sn"], code, float(value))
        return round(float(value), 2)

    def _preview_value(self, node: dict, sensor: dict, now: float) -> tuple[float, str, str]:
        code = sensor["code"]
        value, source, error = self._override_value(code, now)
        if value is None:
            now_dt = self.clock.dt_at(now)
            value = self.physics.preview(sensor, now_dt, now)
            source = "auto"
        value = self.faults.apply_value_fault(node["sn"], code, float(value))
        return round(float(value), 2), source, error

    def compute(self, code: str, moment: datetime | None = None) -> tuple[float, str, str]:
        """兼容旧接口：返回 (数值, 来源, 错误信息)。"""
        sensor = self.sensor_by_code.get(code)
        if not sensor:
            return 0.0, "auto", "未知传感器编号"
        owner = None
        for node in self.nodes:
            if any(s["code"] == code for s in node.get("sensors", [])):
                owner = node
                break
        now = self.clock.now() if moment is None else moment.replace(tzinfo=TZ).timestamp()
        value, source, error = self._override_value(code, now)
        if value is None:
            value = self.physics.sample(sensor, self.clock.dt_at(now), now, noisy=True)
            source = "auto"
        if owner:
            value = self.faults.apply_value_fault(owner["sn"], code, float(value))
        return round(float(value), 2), source, error

    # ------------------------------------------------------------ 面板覆盖配置
    def set_sensor(self, code: str, mode: str, value=None, expr: str = "") -> tuple[bool, str]:
        if code not in self.sensor_by_code:
            return False, "未知传感器编号"
        if mode == "auto":
            with self.lock:
                self.overrides.pop(code, None)
            return True, "已恢复自动模型"
        if mode == "fixed":
            try:
                number = float(value)
            except (TypeError, ValueError):
                return False, "固定值必须是数字"
            if not math.isfinite(number):
                return False, "固定值必须是有限数字"
            with self.lock:
                self.overrides[code] = {"mode": "fixed", "value": number}
            return True, "已设为固定值"
        if mode == "formula":
            expr = (expr or "").strip()
            if not expr:
                return False, "函数表达式不能为空"
            try:
                compiled = compile(expr, "<公式>", "eval")
                env = dict(EXPR_GLOBALS)
                env["t"] = 0.0
                float(eval(compiled, {"__builtins__": {}}, env))  # noqa: S307
            except Exception as exc:
                return False, f"表达式无效：{exc}"
            with self.lock:
                self.overrides[code] = {"mode": "formula", "expr": expr, "_compiled": compiled}
            return True, "已设为函数表达式"
        return False, "未知模式"

    def set_script(self, source: str) -> tuple[bool, str]:
        source = (source or "").strip()
        if not source:
            with self.lock:
                self.script_source = ""
                self.script_func = None
                self.script_error = ""
            return True, "已清除自定义函数脚本"
        namespace: dict = {"math": math, "random": self.rng}
        try:
            exec(compile(source, "<自定义函数>", "exec"), namespace)  # noqa: S102
        except Exception as exc:
            return False, f"脚本语法错误：{exc}"
        func = namespace.get("value")
        if not callable(func):
            return False, "脚本必须定义函数 value(t, code)"
        try:
            func(0.0, self.sensor_by_code and next(iter(self.sensor_by_code), "S-04"))
        except Exception as exc:
            return False, f"函数示例调用失败：{exc}"
        with self.lock:
            self.script_source = source
            self.script_func = func
            self.script_error = ""
        return True, "自定义函数已生效"

    def reset_all(self) -> None:
        with self.lock:
            self.overrides.clear()
            self.script_source = ""
            self.script_func = None
            self.script_error = ""
            self.actuator_mode = "auto"
        self.log_event("已恢复全部传感器/脚本为自动模型")

    # ------------------------------------------------------------ 控制与调参
    def set_params(self, params: dict) -> dict:
        if not isinstance(params, dict):
            raise ValueError("参数必须是 JSON 对象")
        applied = {}
        with self.lock:
            if "speed" in params and params["speed"] is not None:
                speed = float(params["speed"])
                if not math.isfinite(speed) or speed < 0 or speed > 1000:
                    raise ValueError("speed 需在 0~1000 之间")
                self.clock.set_speed(speed)
                applied["speed"] = self.clock.speed()
            if "seed" in params and params["seed"] is not None:
                try:
                    seed = int(params["seed"])
                except (TypeError, ValueError) as exc:
                    raise ValueError("seed 必须是整数") from exc
                self.seed = seed
                self.rng.seed(self.seed)
                self.config["clock"]["seed"] = self.seed
                applied["seed"] = self.seed
            for key, attr in (("interval", "interval"),
                              ("telemetry_interval", "interval"),
                              ("heartbeat_interval", "heartbeat_interval"),
                              ("command_interval", "command_interval")):
                if key in params and params[key] is not None:
                    val = float(params[key])
                    if not math.isfinite(val) or val <= 0 or val > 86400:
                        raise ValueError(f"{key} 需为 0~86400 之间的有限数字")
                    setattr(self, attr, val)
                    cfg_key = "telemetry_interval" if key == "interval" else key
                    self.config["sampling"][cfg_key] = val
                    applied[key] = val
            if "sensor_params" in params and isinstance(params["sensor_params"], dict):
                done = []
                for code, values in params["sensor_params"].items():
                    if not isinstance(values, dict):
                        continue
                    clean = {}
                    for k, v in values.items():
                        try:
                            clean[k] = float(v)
                        except (TypeError, ValueError):
                            continue
                    if self.physics.update_params(code, clean):
                        done.append(code)
                applied["sensor_params"] = done
            if "link_params" in params and isinstance(params["link_params"], dict) and self.links:
                updated = []
                for sn, values in params["link_params"].items():
                    node = self.node_by_sn.get(sn)
                    if not node or not isinstance(values, dict):
                        continue
                    node["link"].update(values)
                    adapter = self.links.adapters.get(node["link"]["type"])
                    if adapter and sn in adapter.node_options:
                        adapter.node_options[sn].update(values)
                    updated.append(sn)
                applied["link_params"] = updated
            if "actuator_mode" in params:
                mode = str(params["actuator_mode"])
                if mode not in ("auto", "on", "off"):
                    raise ValueError("actuator_mode 仅支持 auto/on/off")
                self.actuator_mode = mode
                applied["actuator_mode"] = self.actuator_mode
        self.log_event(f"调参：{json.dumps(applied, ensure_ascii=False)}")
        return applied

    def _set_output_pause_flag(self, paused: bool) -> None:
        path = self.pause_flag_path
        if not path:
            return
        try:
            if paused:
                with open(path, "w", encoding="utf-8") as handle:
                    handle.write(str(os.getpid()))
            else:
                try:
                    os.remove(path)
                except FileNotFoundError:
                    pass
        except OSError:
            pass

    def control(self, action: str) -> tuple[bool, str]:
        action = str(action or "").lower()
        if action == "start":
            self.running = True
            self.paused = False
            self.clock.resume()
            self._set_output_pause_flag(False)
            self.log_event("模拟器已启动")
            return True, "模拟器已启动"
        if action == "pause":
            self.paused = True
            self.clock.pause()
            self._set_output_pause_flag(True)
            self.log_event("已暂停所有输出（遥测 / 心跳 / 指令 / 视频）")
            return True, "已暂停所有输出"
        if action == "resume":
            self.running = True
            self.paused = False
            self.clock.resume()
            self._set_output_pause_flag(False)
            self.log_event("已恢复所有输出")
            return True, "已恢复所有输出"
        if action == "stop":
            self.running = False
            self.paused = True
            self.clock.pause()
            self._set_output_pause_flag(True)
            self.log_event("模拟器已停止（所有输出已暂停）")
            return True, "模拟器已停止（所有输出已暂停）"
        return False, "未知控制动作"

    def step(self, seconds: float) -> None:
        """手动推进虚拟时间并执行一个 tick（测试用）。"""
        self.clock.advance(seconds)
        self.tick()

    # ------------------------------------------------------------ 故障与场景
    def inject_fault(self, fault_type: str, *, target: str | None = None,
                     params: dict | None = None, duration: float | None = None) -> dict:
        now = self.clock.now()
        fault = self.faults.inject(fault_type, target=target, params=params,
                                   duration=duration, now=now)
        desc = fault_type + (f" @{target}" if target else "")
        if duration is not None:
            desc += f"（持续 {duration}s）"
        self.log_event(f"注入故障：{desc}", "warn")
        if fault_type == "gateway_offline":
            self._link_down = True
            self._was_gateway_offline = True
        return fault

    def _handle_recovered_faults(self, recovered: list[dict]) -> None:
        for fault in recovered:
            desc = fault["type"] + (f" @{fault['target']}" if fault.get("target") else "")
            self.log_event(f"故障自动恢复：{desc}", "ok")
            if fault["type"] == "gateway_offline":
                self._link_down = False
                self._was_gateway_offline = False
                self.stats["reconnects"] += 1
                self.log_event("网关重新连接成功，准备补传本地缓存", "ok")
            elif fault["type"] == "node_offline" and fault.get("target") in self._offline_nodes:
                self._offline_nodes.discard(fault["target"])

    def clear_faults(self, *, fault_type: str | None = None,
                     fault_id: str | None = None, all_faults: bool = False) -> int:
        now = self.clock.now()
        had_offline = self.faults.gateway_offline()
        removed = self.faults.clear(fault_id=fault_id, fault_type=fault_type,
                                    all_faults=all_faults, now=now)
        if removed:
            self.log_event(f"手动清除故障 {removed} 个", "ok")
            if had_offline and not self.faults.gateway_offline():
                self._link_down = False
                self._was_gateway_offline = False
                self.stats["reconnects"] += 1
                self.log_event("网关恢复在线，准备补传本地缓存", "ok")
        return removed

    def force_report_now(self) -> bool:
        with self.lock:
            if not self.running or self.paused:
                return False
            now = self.clock.now()
            for sn in self.active_node_sns:
                self.next_telemetry_at[sn] = now
                self.next_heartbeat_at[sn] = now
            self.next_command_at = min(self.next_command_at, now)
        self.report_event.set()
        self.force_heartbeat.set()
        return True

    def start_scenario(self, name: str, speed: float | None = None) -> tuple[bool, str, dict | None]:
        sc = load_scenario(self.config, name)
        if not sc:
            return False, f"未找到场景：{name}", None
        now = self.clock.now()
        if speed is None:
            speed = sc.get("speed")
        if speed is not None:
            self.clock.set_speed(float(speed))
        self.scenario.stop()
        self.scenario.start(sc, now)
        self.log_event(f"开始回放场景：{sc.get('name')}", "ok")
        return True, f"开始回放场景：{sc.get('name')}", sc

    def stop_scenario(self) -> tuple[bool, str]:
        self.scenario.stop()
        self.log_event("场景回放已停止")
        return True, "场景回放已停止"

    def apply_scenario_event(self, event: dict, due_ts: float | None = None) -> None:
        etype = event.get("type")
        if etype == "set_model_state":
            code = event.get("sensor_code")
            value = event.get("value")
            ok = self.physics.set_state(code, float(value))
            self.log_event(f"场景事件：{code} 状态设为 {value}" + ("" if ok else "（失败）"))
        elif etype == "fault_inject":
            params = dict(event.get("params") or {})
            for key in ("delay_sec", "loss_rate", "duplicate_rate", "offset", "factor",
                        "value", "drift_per_sec", "rate", "offset_sec"):
                if key in event:
                    params[key] = event[key]
            ftype = event.get("fault_type") or event.get("fault")
            self.inject_fault(ftype, target=event.get("target"), params=params,
                              duration=event.get("duration"))
        elif etype == "fault_clear":
            self.clear_faults(fault_type=event.get("fault_type") or event.get("fault"),
                              fault_id=event.get("fault_id"),
                              all_faults=bool(event.get("all")))
        elif etype == "set_actuator":
            self.set_actuator(str(event.get("mode") or "auto"))
        elif etype == "report_now":
            self.log_event("场景事件：触发立即上报")
            self.force_report_now()
        elif etype == "note":
            self.log_event(f"场景：{event.get('message') or event.get('note') or ''}")

    # ------------------------------------------------------------ 本地规则
    def _compare(self, value: float, operator: str, threshold: float) -> bool:
        if operator in ("<", "lt"):
            return value < threshold
        if operator in ("<=", "le"):
            return value <= threshold
        if operator in (">", "gt"):
            return value > threshold
        if operator in (">=", "ge"):
            return value >= threshold
        if operator in ("==", "eq"):
            return abs(value - threshold) < 1e-9
        return False

    def _evaluate_local_rules(self, now: float) -> None:
        if self.role != "gateway":
            return
        rules = self.config["gateway"].get("local_rules") or []
        for rule in rules:
            rid = str(rule.get("id") or rule.get("sensor_code") or "rule")
            sensor_code = rule.get("sensor_code")
            owner = None
            for node in self.nodes:
                if any(s["code"] == sensor_code for s in node.get("sensors", [])):
                    owner = node
                    break
            if not owner:
                continue
            sensor = self.sensor_by_code[sensor_code]
            value, _, _ = self._preview_value(owner, sensor, now)
            threshold = float(rule.get("threshold", 0))
            operator = str(rule.get("operator", "<"))
            duration = float(rule.get("duration_sec", 0) or 0)
            cooldown = float(rule.get("cooldown_sec", 0) or 0)
            st = self._rule_state.setdefault(rid, {"since": None, "last_fired": None,
                                                   "condition": False, "value": value,
                                                   "fired_at": None})
            cond = self._compare(value, operator, threshold)
            st["condition"] = cond
            st["value"] = value
            if not cond:
                st["since"] = None
                continue
            if st["since"] is None:
                st["since"] = now
            if now - st["since"] < duration:
                continue
            if st["last_fired"] is not None and cooldown > 0 and now - st["last_fired"] < cooldown:
                continue
            action = str(rule.get("action", "start"))
            if action in ("start", "stop") and self.active_task is not None:
                # 已有平台/本地任务在执行时，不重复开阀
                if action == "start":
                    continue
            st["last_fired"] = now
            st["fired_at"] = now
            self.stats["local_rule_fired"] += 1
            if action == "start":
                dur = float(rule.get("irrigation_duration_sec", 30))
                task_node = rule.get("node_sn") or self.command_node
                self.active_task = {
                    "task_id": f"local-{rid}", "until": now + dur, "duration": dur,
                    "node_sn": task_node, "source": "local", "rule_id": rid,
                }
                self.log_event(f"本地规则触发：{rid}（{sensor_code}={value} {operator} {threshold}），"
                               f"打开灌溉阀 {dur:g}s（断网时亦生效）", "ok")
            elif action == "stop":
                self.active_task = None
                self.log_event(f"本地规则触发：{rid}，关闭灌溉阀", "ok")
            elif action == "notify":
                self.log_event(f"本地规则通知：{rid}（{sensor_code}={value}）", "warn")

    # ------------------------------------------------------------ 报文生成与投递
    def _next_seq(self, node_sn: str) -> int:
        with self.lock:
            seq = self._seq_by_node.get(node_sn, 0)
            self._seq_by_node[node_sn] = seq + 1
            self.seq = max(self.seq, seq) if seq else max(self.seq, 0)
            return seq

    def _enqueue(self, kind: str, node_sn: str, path: str, payload: dict,
                 now: float, *, delay: bool = True) -> dict:
        with self.lock:
            if len(self.outbox) >= self.max_queue:
                self.outbox.pop(0)
                self.stats["queue_dropped"] += 1
            self._msg_seq += 1
            delay_sec = self.faults.report_delay(node_sn) if delay else 0.0
            msg = {
                "id": self._msg_seq, "kind": kind, "node_sn": node_sn, "path": path,
                "payload": payload, "created_at": now,
                "due_at": now + delay_sec, "attempts": 0, "status": "pending",
            }
            self.outbox.append(msg)
        return msg

    def _record_message(self, msg: dict, status: str, now: float, detail: str = "") -> None:
        payload = msg.get("payload") or {}
        if msg["kind"] == "telemetry":
            count = len(payload.get("measurements") or [])
            summary = f"seq={payload.get('seq')} measurements={count}"
        else:
            summary = json.dumps(payload, ensure_ascii=False)[:120]
        with self.lock:
            self.recent_messages.appendleft({
                "ts": ts_str(self.clock.dt_at(now)),
                "id": msg["id"],
                "kind": msg["kind"],
                "node_sn": msg["node_sn"],
                "path": msg["path"],
                "status": status,
                "seq": payload.get("seq"),
                "detail": detail or summary,
            })

    def _make_event(self, node: dict, msg_type: str, seq: int, payload: dict,
                    now: float) -> LinkEvent:
        effective_now = now + self.faults.clock_drift_seconds(node["sn"], now)
        ts = ts_str(self.clock.dt_at(effective_now))
        return LinkEvent(
            node_sn=node["sn"], ts=ts, seq=seq,
            msg_id=f"{node['sn']}-{msg_type}-{seq}",
            msg_type=msg_type, payload=payload,
        )

    def _emit_telemetry(self, node: dict, now: float):
        if node["sn"] not in self.active_node_sns:
            return None
        if self.faults.node_offline(node["sn"]):
            return None
        effective_now = now + self.faults.clock_drift_seconds(node["sn"], now)
        ts = ts_str(self.clock.dt_at(effective_now))
        measurements = []
        for sensor in node.get("sensors", []):
            value = self._sample_value(node, sensor, now, noisy=True)
            measurements.append({
                "sensor_code": sensor["code"], "value": value,
                "ts": ts, "quality": 0,
            })
        seq = self._next_seq(node["sn"])
        payload = {"node_sn": node["sn"], "farm_id": self.farm_id,
                   "seq": seq, "measurements": measurements}
        if self.links is not None:
            event = self._make_event(node, "telemetry", seq, payload, now)
            self.links.send_event(node, event, now)
            return event
        return self._enqueue("telemetry", node["sn"], "/api/telemetry/batch", payload, now)

    def _emit_heartbeat(self, node: dict, now: float):
        if node["sn"] not in self.active_node_sns:
            return None
        if self.faults.node_offline(node["sn"]):
            return None
        sn = node["sn"]
        seq = self._heartbeat_seq.get(sn, 0)
        self._heartbeat_seq[sn] = seq + 1
        payload = {"node_sn": sn, "battery": int(node.get("battery", 0)),
                   "rssi": int(node.get("rssi", 0))}
        if self.links is not None:
            event = self._make_event(node, "heartbeat", seq, payload, now)
            self.links.send_event(node, event, now)
            return event
        return self._enqueue("heartbeat", sn, "/api/devices/heartbeat", payload, now)

    def _on_link_event(self, event: LinkEvent, now: float) -> None:
        """网关协议适配层回调：统一事件 → 幂等队列（复用缓存/补传/本地规则）。"""
        with self.lock:
            if event.msg_id in self._seen_event_id_set:
                self.stats["link_duplicates"] += 1
                duplicate = True
            else:
                duplicate = False
                self._seen_event_ids.append(event.msg_id)
                self._seen_event_id_set.add(event.msg_id)
                while len(self._seen_event_ids) > 2000:
                    old = self._seen_event_ids.popleft()
                    self._seen_event_id_set.discard(old)
            if not duplicate:
                self.stats["link_events_received"] += 1
        if duplicate:
            if self.links is not None:
                self.registry.bump_duplicate(event.node_sn)
            return
        if event.msg_type == "telemetry":
            kind, path = "telemetry", "/api/telemetry/batch"
        elif event.msg_type == "heartbeat":
            kind, path = "heartbeat", "/api/devices/heartbeat"
        else:
            return
        msg = self._enqueue(kind, event.node_sn, path, event.payload, now)
        if isinstance(msg, dict):
            msg["event_id"] = event.msg_id
            msg["link_type"] = event.link_type
            msg["link_quality"] = dict(event.link_quality)

    def _cache_message(self, msg: dict, now: float) -> None:
        with self.lock:
            if len(self.cache) >= self.max_cache:
                self.cache.pop(0)
                self.stats["cache_dropped"] += 1
            msg = dict(msg)
            msg["cached_at"] = now
            self.cache.append(msg)
            self.stats["cached"] += 1

    def _mark_sent(self, msg: dict, now: float) -> None:
        self.stats["sent"] += 1
        payload = msg.get("payload") or {}
        kind = msg["kind"]
        if kind == "telemetry":
            self.stats["telemetry_sent"] += 1
            values = {m["sensor_code"]: m["value"] for m in payload.get("measurements", [])}
            self.record_upload(values)
            self.last_report_ts = ts_str(self.clock.dt_at(now))
            self.last_report_ok = True
            self.last_error = ""
        elif kind == "heartbeat":
            self.stats["heartbeats_sent"] += 1
            self.last_report_ok = True
            self.last_error = ""
        elif kind == "ack":
            self.stats["acks_sent"] += 1

    def _deliver_message(self, msg: dict, now: float, *, from_cache: bool = False) -> bool:
        if self.faults.gateway_offline():
            if self.role == "gateway" and not from_cache:
                self._cache_message(msg, now)
                self._record_message(msg, "cached", now, "网关断网，写入本地缓存")
            else:
                self.stats["failed"] += 1
                if msg["kind"] == "telemetry":
                    self.last_report_ok = False
                self._record_message(msg, "failed", now, "网络故障：网关断网")
            return False

        if not from_cache and self.faults.should_drop(msg["node_sn"]):
            self.stats["dropped"] += 1
            self._record_message(msg, "dropped", now, "丢包故障命中")
            return False

        msg["attempts"] = msg.get("attempts", 0) + 1
        try:
            result: TransportResult = self.transport.send(msg["path"], msg["payload"])
        except Exception as exc:
            result = TransportResult(False, 0, {}, f"发送异常：{exc.__class__.__name__}")
        if result.ok:
            if self._link_down:
                self._link_down = False
                self.stats["reconnects"] += 1
                self.log_event("上报链路恢复，重连成功", "ok")
            self._mark_sent(msg, now)
            self._record_message(msg, "sent", now)
            if self.faults.should_duplicate(msg["node_sn"]):
                try:
                    dup = self.transport.send(msg["path"], msg["payload"])
                except Exception:
                    dup = TransportResult(False, 0, {}, "重复发送异常")
                if dup.ok:
                    self.stats["sent"] += 1
                    self.stats["duplicated"] += 1
                    self._record_message(msg, "duplicate", now, "重复报文故障注入")
            return True

        self.stats["failed"] += 1
        self.last_error = result.error or "上报失败"
        if msg["kind"] == "telemetry":
            self.last_report_ok = False
        self._link_down = True
        if self.role == "gateway" and not from_cache:
            self._cache_message(msg, now)
            self._record_message(msg, "cached", now, f"发送失败，进入缓存：{self.last_error}")
        else:
            self._record_message(msg, "failed", now, self.last_error)
        return False

    def _flush_cache(self, now: float) -> None:
        if self.role != "gateway" or self.faults.gateway_offline():
            return
        while True:
            with self.lock:
                if not self.cache:
                    return
                msg = self.cache[0]
            ok = self._deliver_message(msg, now, from_cache=True)
            if not ok:
                return
            with self.lock:
                if self.cache and self.cache[0].get("id") == msg.get("id"):
                    self.cache.pop(0)
            self.stats["flushed"] += 1

    def _deliver_due(self, now: float, *, force_all: bool = False) -> None:
        with self.lock:
            due = [m for m in self.outbox if force_all or m["due_at"] <= now]
            if due:
                due_ids = {m["id"] for m in due}
                self.outbox = [m for m in self.outbox if m["id"] not in due_ids]
        for msg in sorted(due, key=lambda m: m["id"]):
            self._deliver_message(msg, now)

    # ------------------------------------------------------------ 指令轮询
    def _poll_commands(self, now: float) -> None:
        if self.role == "gateway" and self.faults.gateway_offline():
            return
        task = self.active_task
        if task and now >= task["until"]:
            if task.get("source") == "backend":
                task_id = task["task_id"]
                payload = {"status": "done", "result": "模拟器执行完成"}
                self._enqueue("ack", self.command_node,
                              f"/api/devices/{self.command_node}/commands/{task_id}/ack",
                              payload, now)
                self.log_event(f"灌溉任务 #{task_id} 到时关闭继电器（done）")
            elif task.get("source") == "local":
                self.log_event(f"本地规则任务 {task['task_id']} 到时关闭继电器")
            self.active_task = None
            return
        if task is not None:
            return
        if now < self.next_command_at:
            return
        self.next_command_at = now + self.command_interval
        try:
            result = self.transport.get(f"/api/devices/{self.command_node}/commands")
        except Exception:
            return
        if not result.ok or not isinstance(result.body, dict):
            return
        data = result.body.get("data")
        commands = data.get("commands") if isinstance(data, dict) else []
        if not isinstance(commands, list):
            return
        for cmd in commands:
            if not isinstance(cmd, dict):
                continue
            action = cmd.get("action")
            task_id = cmd.get("task_id")
            if task_id is None or str(task_id).strip() == "":
                continue
            task_id = str(task_id).strip()[:128]
            if action == "start":
                try:
                    duration = float(cmd.get("duration_sec") or 300)
                except (TypeError, ValueError):
                    duration = 300.0
                if not math.isfinite(duration) or duration <= 0:
                    duration = 300.0
                duration = min(duration, 86400.0)
                self._enqueue(
                    "ack", self.command_node,
                    f"/api/devices/{self.command_node}/commands/{task_id}/ack",
                    {"status": "running", "result": "模拟器吸合继电器"}, now)
                self.active_task = {
                    "task_id": task_id, "until": now + duration, "duration": duration,
                    "node_sn": self.irrigation_node, "source": "backend",
                }
                self.log_event(f"收到灌溉任务 #{task_id}，启动 {duration:g}s（running）", "ok")
                return
            if action == "stop":
                self._enqueue(
                    "ack", self.command_node,
                    f"/api/devices/{self.command_node}/commands/{task_id}/ack",
                    {"status": "done", "result": "模拟器关闭继电器"}, now)
                self.log_event(f"收到停止任务 #{task_id}（done）")
                self.active_task = None
                return

    # ------------------------------------------------------------ 主 tick
    def tick(self, now: float | None = None) -> None:
        now = self.clock.now() if now is None else float(now)
        with self.lock:
            # 暂停所有输出：不积分、不上报、不轮询指令、不回执、不补传队列
            if not self.running or self.paused:
                return
        # 1) 故障到期恢复
        expired = self.faults.tick(now)
        if expired:
            self._handle_recovered_faults(expired)
        # 2) 场景事件
        if self.scenario.playing:
            self.scenario.tick(now, self.apply_scenario_event)
        # 3) 任务到期检查（在积分前更新继电器状态）
        if self.active_task and now >= self.active_task["until"]:
            self._poll_commands(now)
        # 4) 物理积分
        irrigating = {self.irrigation_node} if self.relay_on() else set()
        self.physics.tick(now, irrigating)
        # 5) 本地规则（断网时仍独立运行）
        self._evaluate_local_rules(now)
        # 6) 遥测/心跳采样
        for sn in list(self.active_node_sns):
            node = self.node_by_sn.get(sn)
            if not node:
                continue
            if now >= self.next_telemetry_at.get(sn, now):
                self._emit_telemetry(node, now)
                node_interval = node.get("interval") or self.interval
                self.next_telemetry_at[sn] = now + float(node_interval)
            if now >= self.next_heartbeat_at.get(sn, now):
                self._emit_heartbeat(node, now)
                self.next_heartbeat_at[sn] = now + self.heartbeat_interval
        # 6b) 网关协议适配层：按链路延迟/分片/多跳/AWG 等汇聚为统一事件
        if self.links is not None:
            self.links.tick(now, self._on_link_event)
            for notice in self.links.drain_notices():
                self.log_event(notice, "warn")
        # 7) 指令轮询
        self._poll_commands(now)
        # 8) 缓存补传优先，再发送到期队列
        self._flush_cache(now)
        self._deliver_due(now)

    def run_once(self) -> bool:
        """--once 联调：立即发送一轮心跳+遥测并等待投递。"""
        self.force_report_now()
        now = self.clock.now()
        for sn in self.active_node_sns:
            node = self.node_by_sn.get(sn)
            if not node:
                continue
            self._emit_heartbeat(node, now)
            self._emit_telemetry(node, now)
        if self.links is not None:
            self.links.tick(now, self._on_link_event)
        self._deliver_due(now, force_all=True)
        return bool(self.last_report_ok)

    def close(self) -> None:
        if self.links is not None:
            self.links.close()
        try:
            self.transport.close()
        except Exception:
            pass

    # ------------------------------------------------------------ 快照（面板/API）
    def _local_rule_statuses(self, now: float) -> list[dict]:
        result = []
        for rule in self.config["gateway"].get("local_rules") or []:
            rid = str(rule.get("id") or rule.get("sensor_code") or "rule")
            st = self._rule_state.get(rid, {})
            result.append({
                "id": rid,
                "sensor_code": rule.get("sensor_code"),
                "operator": rule.get("operator", "<"),
                "threshold": rule.get("threshold"),
                "duration_sec": rule.get("duration_sec", 0),
                "action": rule.get("action", "start"),
                "condition": st.get("condition"),
                "value": st.get("value"),
                "fired_at": st.get("fired_at"),
                "active": bool(self.active_task and self.active_task.get("rule_id") == rid),
            })
        return result

    def snapshot(self) -> dict:
        now = self.clock.now()
        moment = self.clock.dt_at(now)
        with self.lock:
            script_active = self.script_func is not None
            script_source = self.script_source
            script_error = self.script_error
            overrides = {k: dict(v) for k, v in self.overrides.items()}
            last_ts = self.last_report_ts
            last_ok = self.last_report_ok
            last_error = self.last_error
            seq = self.seq
            last_uploaded = dict(self.last_uploaded)
            actuator_mode = self.actuator_mode
            active_task = dict(self.active_task) if self.active_task else None
            cameras = [dict(c) for c in self.cameras]
            cameras_error = self.cameras_error
            outbox_len = len(self.outbox)
            cache_len = len(self.cache)
            stats = dict(self.stats)
            queue_preview = [
                {"id": m["id"], "kind": m["kind"], "node_sn": m["node_sn"],
                 "status": m["status"], "due_in": round(max(0.0, m["due_at"] - now), 1)}
                for m in self.outbox[-20:]
            ]
            cache_preview = [
                {"id": m["id"], "kind": m["kind"], "node_sn": m["node_sn"],
                 "created_at": ts_str(self.clock.dt_at(m["created_at"]))}
                for m in self.cache[-20:]
            ]
            recent = list(self.recent_messages)
            faults = self.faults.snapshot(now)
            link_snapshot = self.links.snapshot() if self.links is not None else {
                "protocols": {}, "registry": [], "scheduled": 0, "gateway_sn": None}
            registry_by_sn = {e["node_sn"]: e for e in link_snapshot.get("registry", [])}

        sensors = []
        for node in self.nodes:
            for sensor in node.get("sensors", []):
                code = sensor["code"]
                value, source, error = self._preview_value(node, sensor, now)
                rmin, rmax = sensor["range"]
                override = overrides.get(code) or {}
                sensors.append({
                    "code": code, "name": sensor["name"], "unit": sensor["unit"],
                    "range_min": rmin, "range_max": rmax, "node": node["sn"],
                    "metric": sensor.get("metric"),
                    "value": value, "source": source, "error": error,
                    "last_value": last_uploaded.get(code),
                    "mode": override.get("mode", "auto"),
                    "fixed_value": override.get("value") if override.get("mode") == "fixed" else None,
                    "expr": override.get("expr") if override.get("mode") == "formula" else "",
                    "out_of_range": not (rmin <= value <= rmax),
                    "script_active": script_active,
                })

        remaining = 0.0
        if active_task and now < active_task["until"]:
            remaining = round(active_task["until"] - now, 1)
        relay_on = actuator_mode == "on" or (
            actuator_mode == "auto" and bool(active_task and remaining > 0))
        command_pin = (self.node_by_sn.get(self.command_node) or {}).get("relay_pin", "GPIO6")
        actuators = [{
            "code": "RELAY", "name": "灌溉继电器 / 电磁阀", "node": self.command_node,
            "pin": command_pin, "state": relay_on, "mode": actuator_mode,
            "task_id": active_task["task_id"] if active_task else None,
            "task_source": active_task.get("source") if active_task else None,
            "remaining_sec": remaining,
            "active": bool(active_task and remaining > 0),
        }]

        camera_items = []
        for cam in cameras:
            stream = cam.get("stream")
            frame_url = cam.get("frame_url")
            camera_items.append({
                **cam,
                "full_stream": self.url.rstrip("/") + stream if stream else None,
                "full_frame": self.url.rstrip("/") + frame_url if frame_url else None,
                "full_snapshot": self.url.rstrip("/") + cam["snapshot"] if cam.get("snapshot") else None,
            })

        nodes = []
        for node in self.nodes:
            reg = registry_by_sn.get(node["sn"]) or {}
            nodes.append({
                "sn": node["sn"], "name": node["name"],
                "codes": node_sensor_codes(node),
                "online": not self.faults.node_offline(node["sn"]),
                "battery": node.get("battery"), "rssi": node.get("rssi"),
                "interval": node.get("interval") or self.interval,
                "link_type": (node.get("link") or {}).get("type", "wifi-http"),
                "link_quality": reg.get("last_link_quality") or {},
            })

        return {
            "url": self.url,
            "farm_id": self.farm_id,
            "role": self.role,
            "gateway": self.config["gateway"].get("id"),
            "active_nodes": list(self.active_node_sns),
            "running": self.running,
            "paused": self.paused,
            "nodes": nodes,
            "sensors": sensors,
            "actuators": actuators,
            "cameras": camera_items,
            "cameras_error": cameras_error,
            "interval": self.interval,
            "heartbeat_interval": self.heartbeat_interval,
            "command_interval": self.command_interval,
            "elapsed_sec": round(self.elapsed(), 1),
            "virtual_now": ts_str(moment),
            "clock_speed": self.clock.speed(),
            "clock_paused": self.clock.paused(),
            "seed": self.seed,
            "connected": last_ok,
            "last_report_ok": last_ok,
            "network_online": not self.faults.gateway_offline() and not self._link_down,
            "last_report_ts": last_ts,
            "last_error": last_error,
            "seq": seq,
            "script_active": script_active,
            "script_source": script_source,
            "script_error": script_error,
            "queue_len": outbox_len,
            "cache_len": cache_len,
            "reconnect_count": stats.get("reconnects", 0),
            "queue": queue_preview,
            "cache": cache_preview,
            "stats": stats,
            "faults": faults,
            "fault_types": list(FAULT_TYPES),
            "recent_messages": recent,
            "events": list(self.events)[:80],
            "scenario": self.scenario.state(now),
            "scenarios": list_scenarios(self.config),
            "local_rules": self._local_rule_statuses(now),
            "protocol_metrics": link_snapshot.get("protocols", {}),
            "device_registry": link_snapshot.get("registry", []),
            "link_scheduled": link_snapshot.get("scheduled", 0),
        }
