# -*- coding: utf-8 -*-
"""场景脚本：按虚拟时间轴编排事件，支持一键回放。"""
from __future__ import annotations

import os
import threading
from pathlib import Path

import yaml

BASE_DIR = Path(__file__).resolve().parent
EVENT_TYPES = (
    "set_model_state",  # 直接设置物理模型状态（如土壤湿度）
    "fault_inject",     # 注入故障
    "fault_clear",      # 清除故障
    "set_actuator",     # 切换执行器 auto/on/off
    "report_now",       # 立即触发一轮上报
    "note",             # 仅记录事件日志
)


def validate_scenario(data: dict) -> dict:
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ValueError("场景文件顶层必须是映射")
    data = dict(data)
    raw_events = data.get("events") or []
    if not isinstance(raw_events, list):
        raise ValueError("场景 events 必须是列表")
    events = []
    for item in raw_events:
        if not isinstance(item, dict):
            raise ValueError("场景事件必须是映射")
        item = dict(item)
        item.setdefault("at", 0)
        try:
            item["at"] = max(0.0, float(item["at"]))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"场景事件 at 必须是数字：{item.get('at')!r}") from exc
        if item.get("type") not in EVENT_TYPES:
            raise ValueError(f"未知场景事件类型：{item.get('type')}")
        events.append(item)
    events.sort(key=lambda e: float(e.get("at", 0)))
    data["events"] = events
    data.setdefault("name", "unnamed")
    data.setdefault("description", "")
    return data


def load_scenario_file(path: str | os.PathLike) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    except yaml.YAMLError as exc:
        raise ValueError("场景 YAML 解析失败") from exc
    return validate_scenario(data)


def scenario_dir(config: dict) -> Path:
    raw = (config.get("scenarios") or {}).get("dir", "scenarios")
    p = Path(raw)
    if not p.is_absolute():
        p = BASE_DIR / p
    return p


def list_scenarios(config: dict) -> list[dict]:
    result = []
    d = scenario_dir(config)
    if not d.is_dir():
        return result
    for path in sorted(d.glob("*.y*ml")):
        try:
            sc = load_scenario_file(path)
            result.append({
                "name": sc.get("name") or path.stem,
                "description": sc.get("description", ""),
                "events": len(sc.get("events", [])),
                "duration": sc.get("duration"),
                "speed": sc.get("speed"),
                "file": path.name,
            })
        except Exception:
            result.append({"name": path.stem, "description": "加载失败（请检查场景 YAML）",
                           "events": 0, "file": path.name})
    return result


def load_scenario(config: dict, name: str) -> dict | None:
    d = scenario_dir(config)
    if not d.is_dir():
        return None
    raw_name = str(name or "").strip()
    if not raw_name or raw_name in (".", "..") or "/" in raw_name or "\\" in raw_name:
        return None
    if Path(raw_name).name != raw_name:
        return None
    candidates = [d / raw_name, d / f"{raw_name}.yaml", d / f"{raw_name}.yml"]
    for path in candidates:
        if path.is_file():
            sc = load_scenario_file(path)
            sc.setdefault("name", name)
            return sc
    for path in sorted(d.glob("*.y*ml")):
        try:
            sc = load_scenario_file(path)
        except Exception:
            continue
        if sc.get("name") == raw_name or path.stem == raw_name:
            return sc
    return None


class ScenarioPlayer:
    """按时间轴触发场景事件。事件执行由回调完成（通常为 SimulationEngine.apply_event）。"""

    def __init__(self):
        self.lock = threading.RLock()
        self.scenario: dict | None = None
        self.name = ""
        self.started_at: float | None = None
        self.playing = False
        self.finished = False
        self.next_index = 0
        self.fired: list[int] = []

    def start(self, scenario: dict, now: float) -> None:
        validated = validate_scenario(scenario)
        with self.lock:
            self.scenario = validated
            self.name = self.scenario.get("name", "unnamed")
            self.started_at = float(now)
            self.playing = True
            self.finished = False
            self.next_index = 0
            self.fired = []

    def stop(self) -> None:
        with self.lock:
            self.playing = False
            self.finished = False

    def tick(self, now: float, callback) -> list[dict]:
        due_items: list[tuple[dict, float]] = []
        with self.lock:
            if not self.playing or self.scenario is None or self.started_at is None:
                return []
            events = self.scenario.get("events", [])
            while self.next_index < len(events):
                event = events[self.next_index]
                due = self.started_at + float(event.get("at", 0))
                if now < due:
                    break
                self.next_index += 1
                self.fired.append(self.next_index - 1)
                due_items.append((event, due))
            if self.next_index >= len(events):
                # 所有事件已触发，场景标记完成；故障仍按自身持续时间在引擎中生效
                self.playing = False
                self.finished = True
        # 回调在锁外执行，避免与 SimState.snapshot 形成锁顺序反转
        fired = []
        for event, due in due_items:
            callback(event, due)
            fired.append(event)
        return fired

    def state(self, now: float) -> dict:
        with self.lock:
            sc = self.scenario or {}
            elapsed = 0.0 if self.started_at is None else max(0.0, now - self.started_at)
            return {
                "name": self.name,
                "description": sc.get("description", ""),
                "playing": self.playing,
                "finished": self.finished,
                "started_at": self.started_at,
                "elapsed_sec": round(elapsed, 1),
                "duration": sc.get("duration"),
                "total_events": len(sc.get("events", [])),
                "fired_events": len(self.fired),
                "next_event_at": (
                    float(sc["events"][self.next_index].get("at", 0))
                    if self.scenario and self.next_index < len(sc.get("events", [])) else None
                ),
            }
