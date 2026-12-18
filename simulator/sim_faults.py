# -*- coding: utf-8 -*-
"""故障注入管理：支持持续时间与到期自动恢复，随机行为使用固定种子。"""
from __future__ import annotations

import random
import uuid
import threading

MAX_RECOVERED = 200

FAULT_TYPES = (
    "node_offline",       # 节点离线：该节点停止上报心跳与遥测
    "report_delay",       # 上报延迟：报文延后 delay_sec 秒发送
    "packet_loss",        # 丢包：按 loss_rate 概率丢弃报文
    "duplicate_message",  # 重复报文：按 duplicate_rate 概率重复发送同一报文
    "value_spike",        # 数值飘点：offset 或 factor 修改目标传感器数值
    "clock_drift",        # 时钟漂移：上报时间戳按 drift_per_sec 偏移
    "gateway_offline",    # 网关断网：全部上报失败并进入本地缓存，恢复后补传
)


class FaultManager:
    def __init__(self, rng: random.Random | None = None):
        self.lock = threading.RLock()
        self.rng = rng or random.Random(0)
        self.faults: list[dict] = []
        self._seq = 0
        self.recovered: list[dict] = []

    def inject(self, fault_type: str, *, target: str | None = None,
               params: dict | None = None, duration: float | None = None,
               fault_id: str | None = None, now: float = 0.0) -> dict:
        if fault_type not in FAULT_TYPES:
            raise ValueError(f"未知故障类型：{fault_type}；支持 {', '.join(FAULT_TYPES)}")
        params = dict(params or {})
        duration = None if duration in (None, "", 0, 0.0) else float(duration)
        with self.lock:
            self._seq += 1
            fault = {
                "fault_id": fault_id or f"{fault_type}-{self._seq}",
                "type": fault_type,
                "target": target or None,
                "params": params,
                "started_at": float(now),
                "duration": duration,
                "expires_at": (float(now) + duration) if duration is not None else None,
                "active": True,
            }
            # 同类型+同目标重复注入时替换旧故障
            self.faults = [f for f in self.faults if not (
                f["active"] and f["type"] == fault["type"] and f["target"] == fault["target"])]
            self.faults.append(fault)
            return self._copy(fault)

    @staticmethod
    def _copy(fault: dict) -> dict:
        return {k: (dict(v) if isinstance(v, dict) else v) for k, v in fault.items()}

    def clear(self, *, fault_id: str | None = None, fault_type: str | None = None,
              target: str | None = None, all_faults: bool = False, now: float = 0.0) -> int:
        removed = 0
        with self.lock:
            for fault in self.faults:
                if not fault["active"]:
                    continue
                match = all_faults
                if fault_id is not None and fault["fault_id"] == fault_id:
                    match = True
                if fault_type is not None and fault["type"] == fault_type:
                    if target is None or fault["target"] == target:
                        match = True
                if match:
                    fault["active"] = False
                    fault["ended_at"] = float(now)
                    self.recovered.append(self._copy(fault))
                    removed += 1
            self.faults = [f for f in self.faults if f["active"]]
            if len(self.recovered) > MAX_RECOVERED:
                del self.recovered[:-MAX_RECOVERED]
        return removed

    def tick(self, now: float) -> list[dict]:
        """清理到期故障并返回本 tick 恢复的故障列表。"""
        expired: list[dict] = []
        with self.lock:
            alive = []
            for fault in self.faults:
                if fault["active"] and fault["expires_at"] is not None and now >= fault["expires_at"]:
                    fault["active"] = False
                    fault["ended_at"] = float(now)
                    expired.append(self._copy(fault))
                    self.recovered.append(self._copy(fault))
                elif fault["active"]:
                    alive.append(fault)
            self.faults = alive
            if len(self.recovered) > MAX_RECOVERED:
                del self.recovered[:-MAX_RECOVERED]
        return expired

    def active(self, fault_type: str | None = None, target: str | None = None) -> list[dict]:
        with self.lock:
            result = []
            for fault in self.faults:
                if not fault["active"]:
                    continue
                if fault_type is not None and fault["type"] != fault_type:
                    continue
                if target is not None and fault["target"] not in (None, target):
                    continue
                result.append(self._copy(fault))
            return result

    def snapshot(self, now: float) -> list[dict]:
        with self.lock:
            result = []
            for fault in self.faults:
                item = self._copy(fault)
                if item.get("expires_at") is not None:
                    item["remaining_sec"] = round(max(0.0, item["expires_at"] - now), 1)
                else:
                    item["remaining_sec"] = None
                result.append(item)
            return result

    # ---------------- 各故障判定 ----------------
    def node_offline(self, node_sn: str) -> bool:
        return bool(self.active("node_offline", node_sn))

    def gateway_offline(self) -> bool:
        return bool(self.active("gateway_offline"))

    def report_delay(self, node_sn: str | None = None) -> float:
        delays = []
        for fault in self.active("report_delay", node_sn):
            params = fault["params"]
            delays.append(float(params.get("delay_sec", params.get("delay", 5.0))))
        return max(delays) if delays else 0.0

    def should_drop(self, node_sn: str | None = None) -> bool:
        for fault in self.active("packet_loss", node_sn):
            params = fault["params"]
            rate = min(1.0, max(0.0, float(params.get("loss_rate", params.get("rate", params.get("probability", 0.2))))))
            with self.lock:
                roll = self.rng.random()
            if roll < rate:
                return True
        return False

    def should_duplicate(self, node_sn: str | None = None) -> bool:
        for fault in self.active("duplicate_message", node_sn):
            params = fault["params"]
            rate = min(1.0, max(0.0, float(params.get("duplicate_rate", params.get("rate", 1.0)))))
            with self.lock:
                roll = self.rng.random()
            if roll < rate:
                return True
        return False

    def apply_value_fault(self, node_sn: str, sensor_code: str, value: float) -> float:
        result = float(value)
        for fault in self.active("value_spike"):
            target = fault.get("target")
            if target not in (None, node_sn, sensor_code):
                continue
            params = fault["params"]
            factor = params.get("factor", params.get("multiplier"))
            if factor is not None:
                result *= float(factor)
            offset = params.get("offset", params.get("spike", params.get("delta")))
            if offset is not None:
                result += float(offset)
            elif factor is None:
                result += float(params.get("value", 10.0))
        return round(result, 2)

    def clock_drift_seconds(self, node_sn: str | None, now: float) -> float:
        offset = 0.0
        for fault in self.active("clock_drift", node_sn):
            params = fault["params"]
            elapsed = max(0.0, float(now) - float(fault["started_at"]))
            drift_per_sec = float(params.get("drift_per_sec", params.get("rate", 0.01)))
            offset += float(params.get("offset_sec", 0.0)) + drift_per_sec * elapsed
        return offset
