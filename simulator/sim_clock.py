# -*- coding: utf-8 -*-
"""可复现的虚拟时钟：支持暂停、恢复、倍速与手动推进。"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone

TZ = timezone(timedelta(hours=8))


def parse_start_time(value) -> float | None:
    """把配置里的 start_time 解析为 epoch 秒；支持字符串/数字/None。"""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        dt = datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    return dt.timestamp()


class VirtualClock:
    """虚拟时钟。

    - ``now()`` 返回虚拟 epoch 秒（float）。
    - 默认以 ``speed`` 倍速随真实时间推进。
    - ``paused`` 时只通过 ``advance()`` 手动推进（便于单元测试与场景步进）。
    """

    def __init__(self, start_time=None, speed: float = 1.0, paused: bool = False):
        start = parse_start_time(start_time)
        self._now = float(start if start is not None else time.time())
        self._speed = max(0.0, float(speed))
        self._paused = bool(paused)
        self._last_real = time.monotonic()
        self._lock = threading.RLock()

    def now(self) -> float:
        with self._lock:
            self._sync_locked()
            return self._now

    def _sync_locked(self) -> None:
        real = time.monotonic()
        elapsed = real - self._last_real
        self._last_real = real
        if not self._paused and self._speed > 0:
            self._now += elapsed * self._speed

    def now_dt(self) -> datetime:
        return self.dt_at(self.now())

    @staticmethod
    def dt_at(epoch_seconds: float) -> datetime:
        """返回 +08:00 本地 naive datetime（与后端时间格式一致）。"""
        dt = datetime.fromtimestamp(epoch_seconds, TZ)
        return dt.replace(tzinfo=None)

    def speed(self) -> float:
        with self._lock:
            return self._speed

    def paused(self) -> bool:
        with self._lock:
            return self._paused

    def set_speed(self, speed: float) -> float:
        speed = max(0.0, float(speed))
        with self._lock:
            self._sync_locked()
            self._speed = speed
            return self._speed

    def pause(self) -> None:
        with self._lock:
            self._sync_locked()
            self._paused = True

    def resume(self) -> None:
        with self._lock:
            self._sync_locked()
            self._paused = False

    def advance(self, seconds: float) -> float:
        """手动推进虚拟时间（无论是否暂停都生效）。"""
        with self._lock:
            self._sync_locked()
            self._now += float(seconds)
            return self._now

    def set_now(self, epoch_seconds: float) -> float:
        with self._lock:
            self._sync_locked()
            self._now = float(epoch_seconds)
            return self._now
