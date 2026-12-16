# -*- coding: utf-8 -*-
"""进程内摄像头直播帧经纪。

设备/电脑推流连接只更新最新帧并唤醒观看线程；浏览器 MJPEG 从这里取帧，
不会为了每个观众再次连接 ESP32。单 worker gunicorn 下所有线程共享同一实例。
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass


@dataclass
class LiveFrame:
    data: bytes
    sequence: int
    received_at: float


class CameraBroker:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._condition = threading.Condition(self._lock)
        self._frames: dict[int, LiveFrame] = {}
        self._publishers: dict[int, dict] = {}

    def publish(self, camera_id: int, data: bytes) -> LiveFrame:
        with self._condition:
            previous = self._frames.get(camera_id)
            sequence = (previous.sequence + 1) if previous else 1
            frame = LiveFrame(data, sequence, time.time())
            self._frames[camera_id] = frame
            publisher = self._publishers.setdefault(camera_id, {})
            publisher.update({
                "last_frame_at": frame.received_at,
                "disconnected_at": 0,
                "frames": int(publisher.get("frames", 0)) + 1,
                "bytes": int(publisher.get("bytes", 0)) + len(data),
            })
            self._condition.notify_all()
            return frame

    def mark_publisher(self, camera_id: int, remote_addr: str = "") -> None:
        with self._lock:
            self._publishers[camera_id] = {
                **self._publishers.get(camera_id, {}),
                "connected_at": time.time(),
                "remote_addr": remote_addr,
                "last_frame_at": time.time(),
            }

    def clear_publisher(self, camera_id: int) -> None:
        with self._lock:
            publisher = self._publishers.get(camera_id)
            if publisher:
                publisher["disconnected_at"] = time.time()

    def latest(self, camera_id: int) -> LiveFrame | None:
        with self._lock:
            return self._frames.get(camera_id)

    def wait_next(self, camera_id: int, sequence: int, timeout: float = 15.0) -> LiveFrame | None:
        with self._condition:
            self._condition.wait_for(
                lambda: (self._frames.get(camera_id) is not None
                         and self._frames[camera_id].sequence > sequence),
                timeout=timeout,
            )
            frame = self._frames.get(camera_id)
            return frame if frame and frame.sequence > sequence else None

    def reset(self) -> None:
        """仅供测试隔离使用。"""
        with self._condition:
            self._frames.clear()
            self._publishers.clear()
            self._condition.notify_all()

    def publisher_status(self, camera_id: int) -> dict:
        with self._lock:
            return dict(self._publishers.get(camera_id, {}))

    def viewer_count(self, camera_id: int) -> int:
        with self._lock:
            return int(self._publishers.get(camera_id, {}).get("viewers", 0))

    def add_viewer(self, camera_id: int, delta: int) -> int:
        with self._lock:
            publisher = self._publishers.setdefault(camera_id, {})
            count = max(0, int(publisher.get("viewers", 0)) + delta)
            publisher["viewers"] = count
            return count

    def should_persist(self, camera_id: int, interval: float = 5.0) -> bool:
        """限制最新 JPEG 落盘频率，手动抓拍/病虫害识别仍有最近图可用。"""
        with self._lock:
            publisher = self._publishers.setdefault(camera_id, {})
            now = time.time()
            if now - float(publisher.get("last_disk_at", 0)) < interval:
                return False
            publisher["last_disk_at"] = now
            return True


broker = CameraBroker()
