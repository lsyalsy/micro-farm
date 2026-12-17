# -*- coding: utf-8 -*-
"""局域网 ESP32 MJPEG -> 微农云智服务器的多路主动推流中继。

部署位置：与摄像头同一局域网的 Windows / Ubuntu / 树莓派 / Ubuntu 虚拟机。
网络要求：
  - 能访问每路摄像头的 MJPEG 地址（通常 http://<ESP32_IP>:81/stream）；
  - 能主动访问服务器 80 端口，不需要公网 IP、frp 或端口映射。

配置：复制 cameras.example.json 为 cameras.local.json，填写 camera_id/token/source。
运行：python camera_relay.py --config cameras.local.json
"""
from __future__ import annotations

import argparse
import http.client
import json
import queue
import signal
import socket
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

BOUNDARY_MARKS = (b"\xff\xd8\xff",)
JPEG_END = b"\xff\xd9"


@dataclass
class RelayConfig:
    name: str
    camera_id: int
    token: str
    source_url: str
    fps_limit: float = 0.0          # 0 = 不限制；25 表示最多约 25 帧/秒
    jpeg_quality: int = 0           # 保留字段：当前透传 JPEG，不重新编码
    batch_frames: int = 1           # 低帧率源建议 1；25fps 源可设 10~20
    upload_workers: int = 3         # 批量模式的并行 HTTP 连接数
    push_mode: str = "batch"        # batch=批量请求响应；stream=单连接有序分块
    enabled: bool = True


class LatestFrameQueue:
    """只保留最新一帧；网络发送慢时丢旧帧，避免延迟累积。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._event = threading.Event()
        self._frame: bytes | None = None
        self.sequence = 0
        self.dropped = 0

    def put(self, data: bytes) -> None:
        with self._lock:
            if self._frame is not None:
                self.dropped += 1
            self._frame = data
            self.sequence += 1
        self._event.set()

    def get(self, timeout: float = 2.0) -> bytes | None:
        if not self._event.wait(timeout):
            return None
        with self._lock:
            data = self._frame
            self._frame = None
            self._event.clear()
        return data


class OrderedFrameQueue:
    """stream 模式使用：按序保留最近若干帧，避免一次读到多帧时互相覆盖。"""

    def __init__(self, maxsize: int = 32) -> None:
        self._queue: queue.Queue = queue.Queue(maxsize=maxsize)
        self._lock = threading.Lock()
        self.sequence = 0
        self.dropped = 0

    def put(self, data: bytes) -> None:
        with self._lock:
            self.sequence += 1
            try:
                self._queue.put_nowait(data)
            except queue.Full:
                try:
                    self._queue.get_nowait()
                    self.dropped += 1
                except queue.Empty:
                    pass
                try:
                    self._queue.put_nowait(data)
                except queue.Full:
                    self.dropped += 1

    def get(self, timeout: float = 2.0) -> bytes | None:
        try:
            return self._queue.get(timeout=timeout)
        except queue.Empty:
            return None


def iter_mjpeg_jpegs(stream, initial: bytes = b""):
    """从 multipart/x-mixed-replace 或未知 boundary 的 MJPEG 流中提取 JPEG。"""
    buffer = initial
    max_buffer = 2 * 1024 * 1024 + 65536
    while True:
        chunk = stream.read(8192)
        if not chunk:
            break
        buffer += chunk
        while True:
            start = -1
            for marker in BOUNDARY_MARKS:
                index = buffer.find(marker)
                if index >= 0 and (start < 0 or index < start):
                    start = index
            if start < 0:
                if len(buffer) > 65536:
                    buffer = buffer[-65536:]
                break
            if start > 0:
                buffer = buffer[start:]
            end = buffer.find(JPEG_END, 3)
            if end < 0:
                if len(buffer) > max_buffer:
                    raise ValueError("JPEG 帧超过 2MB 或 MJPEG 分隔异常")
                break
            frame = buffer[:end + 2]
            buffer = buffer[end + 2:]
            yield frame


class CameraRelay(threading.Thread):
    def __init__(self, server_base: str, config: RelayConfig, stop_event: threading.Event):
        super().__init__(name=f"relay-{config.camera_id}", daemon=True)
        self.server_base = server_base.rstrip("/")
        self.config = config
        self.stop_event = stop_event
        # stream 模式只有一个发送线程，用有界有序队列保留突发帧。
        if config.push_mode.lower() == "stream":
            self.worker_queues = [OrderedFrameQueue()]
        else:
            self.worker_queues = [LatestFrameQueue() for _ in range(max(1, config.upload_workers))]
        self._rr = 0
        self.frames_in = 0
        self.frames_sent = 0
        self.bytes_sent = 0
        self.last_error = ""
        self.last_frame_at = 0.0
        self.connected = False
        self._sender_started = False
        self.session_bytes = 512 * 1024 * 1024
        self.session_sent = 0

    def log(self, message: str) -> None:
        print(f"[{time.strftime('%H:%M:%S')}] [{self.config.name}] {message}", flush=True)

    def publish_frame(self, data: bytes) -> None:
        queue = self.worker_queues[self._rr % len(self.worker_queues)]
        self._rr += 1
        queue.put(data)

    @property
    def dropped_frames(self) -> int:
        return sum(queue.dropped for queue in self.worker_queues)

    def capture_loop(self) -> None:
        if self.config.source_url.lower().startswith("camera:"):
            self.capture_usb_camera()
            return
        headers = {"User-Agent": "MicroFarm-Relay/2.0", "Connection": "close"}
        while not self.stop_event.is_set():
            try:
                req = urllib.request.Request(self.config.source_url, headers=headers)
                with urllib.request.urlopen(req, timeout=8) as upstream:
                    self.log(f"已连接源视频：{self.config.source_url}")
                    self.last_error = ""
                    for frame in iter_mjpeg_jpegs(upstream):
                        if self.stop_event.is_set():
                            return
                        self.frames_in += 1
                        self.last_frame_at = time.time()
                        self.publish_frame(frame)
                        if self.frames_in % 100 == 0:
                            self.log(f"采集 {self.frames_in} 帧，丢弃 {self.dropped_frames}")
            except Exception as exc:
                self.last_error = repr(exc)
                self.log(f"源视频断开：{exc}；3 秒后重连")
                self.stop_event.wait(3)

    def capture_usb_camera(self) -> None:
        try:
            import cv2
        except ImportError:
            self.last_error = "缺少 opencv-python-headless，无法使用 camera:N 视频源"
            self.log(self.last_error)
            return
        index = int(self.config.source_url.split(":", 1)[1] or 0)
        while not self.stop_event.is_set():
            cap = None
            try:
                cap = cv2.VideoCapture(index, cv2.CAP_DSHOW)
                cap.set(cv2.CAP_PROP_FRAME_WIDTH, 480)
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 270)
                cap.set(cv2.CAP_PROP_FPS, 30)
                # 暗光自动曝光会把 UVC 摄像头降到 15fps；演示时固定约 1/60s。
                if str(self.config.__dict__.get("manual_exposure", -6)) not in ("", "auto"):
                    exposure = float(self.config.__dict__.get("manual_exposure", -6))
                    cap.set(cv2.CAP_PROP_AUTO_EXPOSURE, 0.25)
                    cap.set(cv2.CAP_PROP_EXPOSURE, exposure)
                if not cap.isOpened():
                    raise RuntimeError(f"USB 摄像头 {index} 无法打开")
                self.log(f"USB 摄像头 {index} 已打开，开始采集")
                while not self.stop_event.is_set():
                    ok, frame = cap.read()
                    if not ok or frame is None:
                        raise RuntimeError("读取摄像头帧失败")
                    ok, encoded = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 60])
                    if not ok:
                        continue
                    self.frames_in += 1
                    self.last_frame_at = time.time()
                    self.publish_frame(encoded.tobytes())
            except Exception as exc:
                self.last_error = repr(exc)
                self.log(f"USB 摄像头异常：{exc}；3 秒后重试")
                self.stop_event.wait(3)
            finally:
                if cap is not None:
                    cap.release()

    def send_loop(self, worker_index: int = 0) -> None:
        parsed = urlsplit(self.server_base)
        if parsed.scheme != "http":
            raise ValueError("当前中继仅支持 http 服务器地址")
        host = parsed.hostname or ""
        port = parsed.port or 80
        path = f"/live/ingest/{self.config.camera_id}"
        conn = None
        queue = self.worker_queues[worker_index]
        batch: list[bytes] = []
        batch_bytes = 0
        batch_started = 0.0
        batch_max_frames = max(1, min(10, int(self.config.batch_frames or 1)))
        batch_max_wait = 0.0 if batch_max_frames <= 1 else 0.12
        min_interval = 1.0 / self.config.fps_limit if self.config.fps_limit > 0 else 0
        last_sent = 0.0

        def flush_batch():
            nonlocal conn, batch, batch_bytes, batch_started, last_sent
            if not batch:
                return
            payload = b"".join(len(frame).to_bytes(4, "big") + frame for frame in batch)
            count = len(batch)
            try:
                if conn is None:
                    conn = http.client.HTTPConnection(host, port, timeout=15)
                    conn.connect()
                    try:
                        conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    except OSError:
                        pass
                conn.request("POST", path, body=payload, headers={
                    "Authorization": f"Bearer {self.config.token}",
                    "Content-Type": "application/octet-stream",
                    "Connection": "keep-alive",
                })
                response = conn.getresponse()
                body = response.read(512)
                if response.status != 200:
                    raise RuntimeError(f"HTTP {response.status}: {body[:160]!r}")
                if not self.connected:
                    self.log(f"服务器已接受批量直播：{count} 帧")
                self.connected = True
                self.frames_sent += count
                self.bytes_sent += batch_bytes
                last_sent = time.time()
                if self.frames_sent == count:
                    self.log(f"首批发送成功：{count} 帧 / {batch_bytes} 字节")
                elif self.frames_sent % 300 < batch_max_frames:
                    self.log(f"已发送 {self.frames_sent} 帧，{self.bytes_sent / 1024 / 1024:.1f} MB")
            except Exception as exc:
                self.connected = False
                self.last_error = repr(exc)
                self.log(f"批量推流失败：{exc}；1 秒后重连")
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
                    conn = None
                self.stop_event.wait(1)
            finally:
                batch = []
                batch_bytes = 0
                batch_started = 0.0

        while not self.stop_event.is_set():
            frame = queue.get(timeout=0.2)
            now = time.time()
            if frame is not None:
                if min_interval:
                    wait = min_interval - (now - last_sent)
                    if wait > 0:
                        time.sleep(wait)
                if not batch:
                    batch_started = time.time()
                batch.append(frame)
                batch_bytes += len(frame)
            if batch and (len(batch) >= batch_max_frames or time.time() - batch_started >= batch_max_wait):
                flush_batch()

    def send_ordered_stream(self) -> None:
        """一条 TCP 连接按采集顺序连续写帧，不等待每批响应，避免跨境 RTT 造成卡顿。"""
        parsed = urlsplit(self.server_base)
        host = parsed.hostname or ""
        port = parsed.port or 80
        path = f"/live/push/{self.config.camera_id}"
        queue = self.worker_queues[0]
        min_interval = 1.0 / self.config.fps_limit if self.config.fps_limit > 0 else 0
        last_sent = 0.0
        conn = None
        while not self.stop_event.is_set():
            try:
                if conn is None:
                    # 发送阻塞最多 6 秒后重连，避免热点抖动时永久卡住。
                    conn = http.client.HTTPConnection(host, port, timeout=6)
                    conn.connect()
                    try:
                        conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    except OSError:
                        pass
                    conn.putrequest("POST", path)
                    conn.putheader("Authorization", f"Bearer {self.config.token}")
                    conn.putheader("Content-Type", "application/octet-stream")
                    conn.putheader("Transfer-Encoding", "chunked")
                    conn.putheader("Connection", "keep-alive")
                    conn.endheaders()
                    self.connected = True
                    self.last_error = ""
                    self.log("有序直播连接已建立")
                frame = queue.get(timeout=0.2)
                if frame is None:
                    continue
                if min_interval:
                    wait = min_interval - (time.time() - last_sent)
                    if wait > 0:
                        time.sleep(wait)
                payload = len(frame).to_bytes(4, "big") + frame
                # HTTP chunk 只是传输封装；内部仍是 4 字节长度 + JPEG。
                conn.send(f"{len(payload):x}\r\n".encode("ascii") + payload + b"\r\n")
                self.frames_sent += 1
                self.bytes_sent += len(frame)
                last_sent = time.time()
                if self.frames_sent == 1:
                    self.log(f"首帧已发送：{len(frame)} 字节")
                elif self.frames_sent % 500 == 0:
                    self.log(f"已有序发送 {self.frames_sent} 帧，丢弃 {self.dropped_frames} 帧")
            except Exception as exc:
                self.connected = False
                self.last_error = repr(exc)
                self.log(f"有序推流断开：{exc}；1 秒后重连")
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
                    conn = None
                self.stop_event.wait(1)

    def run(self) -> None:
        if self.config.push_mode.lower() == "stream":
            sender = threading.Thread(
                target=self.send_ordered_stream,
                name=f"ordered-{self.config.camera_id}", daemon=True)
            sender.start()
        else:
            for index in range(self.config.upload_workers):
                sender = threading.Thread(
                    target=self.send_loop, args=(index,),
                    name=f"send-{self.config.camera_id}-{index + 1}", daemon=True)
                sender.start()
        self.capture_loop()


def load_config(path: Path) -> tuple[str, list[RelayConfig]]:
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    server = raw.get("server_base", "http://8.210.39.250")
    cameras = []
    for item in raw.get("cameras", []):
        cfg = RelayConfig(
            name=item.get("name") or f"CAM-{item.get('camera_id')}",
            camera_id=int(item["camera_id"]),
            token=item["token"],
            source_url=item["source_url"],
            fps_limit=float(item.get("fps_limit", 0) or 0),
            jpeg_quality=int(item.get("jpeg_quality", 0) or 0),
            batch_frames=int(item.get("batch_frames", 1) or 1),
            upload_workers=max(1, int(item.get("upload_workers", 3) or 3)),
            push_mode=str(item.get("push_mode", "batch") or "batch"),
            enabled=bool(item.get("enabled", True)),
        )
        if cfg.enabled:
            cameras.append(cfg)
    return server, cameras


def main() -> int:
    parser = argparse.ArgumentParser(description="ESP32 局域网视频主动推流到微农云智")
    parser.add_argument("--config", default="cameras.local.json", help="JSON 配置路径")
    args = parser.parse_args()
    config_path = Path(args.config).resolve()
    server, cameras = load_config(config_path)
    if not cameras:
        print("配置中没有启用的摄像头")
        return 1

    stop_event = threading.Event()

    def stop(signum, frame):
        print("\n收到退出信号，正在停止所有转发线程...")
        stop_event.set()

    signal.signal(signal.SIGINT, stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, stop)

    relays = [CameraRelay(server, cfg, stop_event) for cfg in cameras]
    for relay in relays:
        relay.start()
    print(f"已启动 {len(relays)} 路转发，服务器={server}")
    print("每路独立重连；发送积压时丢弃旧帧。按 Ctrl+C 停止。")
    try:
        while not stop_event.wait(10):
            for relay in relays:
                print(f"[STATUS] {relay.config.name} in={relay.frames_in} sent={relay.frames_sent} "
                      f"dropped={relay.dropped_frames} connected={relay.connected} "
                      f"error={relay.last_error[:100]}", flush=True)
    except KeyboardInterrupt:
        stop_event.set()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
