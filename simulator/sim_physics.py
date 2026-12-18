# -*- coding: utf-8 -*-
"""传感器物理模型。

支持：
- soil_moisture：灌溉上升、蒸发下降（连续积分），适合验证趋势与阈值告警
- diurnal：日周期曲线（土壤/空气温度）
- light：与时间联动的日照曲线（日出到日落 sine，夜间为 0）
- sine：周期波动
- random_walk：带均值回归的随机游走
- constant：固定值

所有随机噪声来自注入的 random.Random(seed)，保证固定种子可复现。
"""
from __future__ import annotations

import math
import random
import threading
from datetime import datetime


class PhysicsModel:
    def __init__(self, config: dict, rng: random.Random):
        self.config = config
        self.rng = rng
        self.lock = threading.RLock()
        self._state: dict[str, float] = {}
        self._last_tick: dict[str, float] = {}
        self._last_sample: dict[str, float] = {}
        self._sensor_params: dict[str, dict] = {}
        for node in config.get("nodes", []):
            for sensor in node.get("sensors", []):
                code = sensor["code"]
                physics = sensor.get("physics") or {}
                self._sensor_params[code] = physics
                self._state[code] = float(physics.get("initial", physics.get("value", 0.0)))
        self._last_step_ts: float | None = None

    # ---------------- 状态操作 ----------------
    def set_state(self, code: str, value: float) -> bool:
        with self.lock:
            if code not in self._state:
                return False
            self._state[code] = float(value)
            self._last_tick[code] = self._last_step_ts or 0.0
            return True

    def get_state(self, code: str) -> float | None:
        with self.lock:
            return self._state.get(code)

    def update_params(self, code: str, params: dict) -> bool:
        with self.lock:
            if code not in self._sensor_params:
                return False
            for key, value in (params or {}).items():
                if key in ("noise_std", "base", "amplitude", "period", "phase", "mean",
                           "peak_hour", "max", "min", "sunrise", "sunset",
                           "evaporation_per_hour", "irrigation_per_sec",
                           "step_std", "reversion", "initial"):
                    self._sensor_params[code][key] = value
            return True

    # ---------------- 物理积分/采样 ----------------
    def _clamp(self, sensor: dict, value: float) -> float:
        physics = sensor.get("physics") or {}
        clamp = physics.get("clamp", True)
        if not clamp:
            return value
        lo, hi = sensor.get("range", [physics.get("min", -1e12), physics.get("max", 1e12)])
        lo = float(min(lo, physics.get("min", lo)))
        hi = float(max(hi, physics.get("max", hi)))
        return max(lo, min(hi, value))

    def tick(self, now_ts: float, irrigating_nodes: set[str]) -> None:
        """按虚拟时间推进需要积分的状态（目前为土壤湿度）。"""
        with self.lock:
            dt = 0.0 if self._last_step_ts is None else max(0.0, now_ts - self._last_step_ts)
            self._last_step_ts = now_ts
            if dt <= 0:
                return
            for node in self.config.get("nodes", []):
                irrigating = node.get("sn") in irrigating_nodes
                for sensor in node.get("sensors", []):
                    code = sensor["code"]
                    physics = sensor.get("physics") or {}
                    model = physics.get("model", "constant")
                    if model == "soil_moisture":
                        cur = self._state.get(code, float(physics.get("initial", 0.0)))
                        if irrigating:
                            rate = float(physics.get("irrigation_per_sec", 0.3))
                        else:
                            rate = -float(physics.get("evaporation_per_hour", 10.0)) / 3600.0
                        cur = cur + rate * dt
                        self._state[code] = self._clamp(sensor, cur)
                    elif model == "random_walk":
                        cur = self._state.get(code, float(physics.get("initial", 0.0)))
                        step = self.rng.gauss(0.0, float(physics.get("step_std", 0.05)))
                        mean = float(physics.get("mean", physics.get("initial", cur)))
                        k = float(physics.get("reversion", 0.0))
                        cur = cur + step + k * (mean - cur) * min(1.0, dt)
                        self._state[code] = self._clamp(sensor, cur)

    @staticmethod
    def _hour_fraction(dt: datetime) -> float:
        return dt.hour + dt.minute / 60.0 + dt.second / 3600.0

    def _base_value(self, sensor: dict, now_dt: datetime, now_ts: float) -> float:
        physics = sensor.get("physics") or {}
        model = physics.get("model", "constant")
        code = sensor["code"]
        if model == "soil_moisture":
            return self._state.get(code, float(physics.get("initial", 0.0)))
        if model == "diurnal":
            mean = float(physics.get("mean", 22.0))
            amp = float(physics.get("amplitude", 4.0))
            peak = float(physics.get("peak_hour", 14.0))
            hour = self._hour_fraction(now_dt)
            return mean + amp * math.sin(2 * math.pi * (hour - (peak - 6.0)) / 24.0)
        if model == "light":
            hour = self._hour_fraction(now_dt)
            sunrise = float(physics.get("sunrise", 6.0))
            sunset = float(physics.get("sunset", 18.0))
            vmax = float(physics.get("max", 50000.0))
            vmin = float(physics.get("min", 0.0))
            if hour <= sunrise or hour >= sunset:
                return vmin
            frac = (hour - sunrise) / (sunset - sunrise)
            return vmin + (vmax - vmin) * max(0.0, math.sin(math.pi * frac))
        if model == "sine":
            base = float(physics.get("base", 0.0))
            amp = float(physics.get("amplitude", 1.0))
            period = max(1e-6, float(physics.get("period", 3600.0)))
            phase = math.radians(float(physics.get("phase", 0.0)))
            return base + amp * math.sin(2 * math.pi * now_ts / period + phase)
        if model == "random_walk":
            return self._state.get(code, float(physics.get("initial", 0.0)))
        return float(physics.get("value", physics.get("initial", 0.0)))

    def sample(self, sensor: dict, now_dt: datetime, now_ts: float, *,
               noisy: bool = True) -> float:
        with self.lock:
            value = self._base_value(sensor, now_dt, now_ts)
            physics = sensor.get("physics") or {}
            noise_std = float(physics.get("noise_std", 0.0))
            if noisy and noise_std > 0:
                value += self.rng.gauss(0.0, noise_std)
            value = self._clamp(sensor, value)
            self._last_sample[sensor["code"]] = value
            return round(float(value), 2)

    def preview(self, sensor: dict, now_dt: datetime, now_ts: float) -> float:
        """无噪声预览值（用于本地规则判断，不消耗随机数）。"""
        with self.lock:
            return round(float(self._clamp(sensor, self._base_value(sensor, now_dt, now_ts))), 2)
