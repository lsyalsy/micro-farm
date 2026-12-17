# -*- coding: utf-8 -*-
"""MicroFarm 独立异步直播数据面。

端口仅绑定 127.0.0.1:8101，由 nginx 转发：
  POST /ingest/<camera_id>?token=...   电脑/虚拟机批量推送 [4字节长度+JPEG]
  GET  /stream/<camera_id>            浏览器 MJPEG，多订阅者独立队列
  GET  /status                         Flask 查询各路上行帧率/最近帧时间

与 Flask 分离，避免 MJPEG 长连接和慢客户端占用 gunicorn 工作线程。
Token 校验复用 SQLite 中 camera.device_token_hash 的 SHA-256。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sqlite3
import time
from pathlib import Path

from aiohttp import web

DB_PATH = os.environ.get("DB_PATH", "/opt/microfarm/data/microfarm.db")
UPLOAD_DIR = Path(os.environ.get("UPLOAD_DIR", "/opt/microfarm/uploads"))
MAX_FRAME = int(os.environ.get("CAMERA_FRAME_MAX_BYTES", str(2 * 1024 * 1024)))
MAX_BATCH = 8 * 1024 * 1024
STREAM_FPS = max(1.0, min(30.0, float(os.environ.get("LIVE_STREAM_FPS", "25"))))
STREAM_INTERVAL = 1.0 / STREAM_FPS
# 保留约 0.5 秒突发缓冲；网络持续变慢时丢旧帧，避免延迟越积越大。
STREAM_QUEUE_SIZE = max(8, int(os.environ.get("LIVE_QUEUE_SIZE", "16")))
STREAM_MAX_BACKLOG = max(4, STREAM_QUEUE_SIZE // 2)


class CameraState:
    def __init__(self, camera_id: int):
        self.camera_id = camera_id
        self.sequence = 0
        self.last_frame_at = 0.0
        self.frames = 0
        self.bytes = 0
        self.subscribers: set[asyncio.Queue] = set()
        self.last_disk_at = 0.0
        self.last_jpeg = b""
        self.started_at = time.time()

    async def publish(self, data: bytes) -> None:
        self.sequence += 1
        self.frames += 1
        self.bytes += len(data)
        self.last_frame_at = time.time()
        self.last_jpeg = data
        for queue in list(self.subscribers):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait((self.sequence, data))
            except asyncio.QueueFull:
                pass

    def status(self) -> dict:
        age = time.time() - self.last_frame_at if self.last_frame_at else None
        return {
            "camera_id": self.camera_id,
            "live": bool(age is not None and age <= 8),
            "last_frame_at": self.last_frame_at,
            "frames": self.frames,
            "bytes": self.bytes,
            "viewers": len(self.subscribers),
            "sequence": self.sequence,
        }


states: dict[int, CameraState] = {}


def state_for(camera_id: int) -> CameraState:
    if camera_id not in states:
        states[camera_id] = CameraState(camera_id)
    return states[camera_id]


def camera_token_hash(camera_id: int) -> str | None:
    try:
        con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=2)
        try:
            row = con.execute(
                "SELECT device_token_hash FROM camera WHERE camera_id=? AND source_type='upload'",
                (camera_id,)).fetchone()
            return row[0] if row else None
        finally:
            con.close()
    except sqlite3.Error:
        return None


def authorized(request: web.Request, camera_id: int) -> bool:
    expected = camera_token_hash(camera_id)
    if not expected:
        return False
    auth = request.headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        token = auth[7:].strip()
    else:
        token = request.query.get("token", "")
    if not token:
        return False
    actual = hashlib.sha256(token.encode("utf-8")).hexdigest()
    import hmac
    return hmac.compare_digest(actual, expected)


async def ingest(request: web.Request) -> web.Response:
    camera_id = int(request.match_info["camera_id"])
    if not authorized(request, camera_id):
        return web.json_response({"code": 40103, "message": "Token 无效"}, status=401)
    if request.content_length and request.content_length > MAX_BATCH:
        return web.json_response({"code": 41301, "message": "批量过大"}, status=413)
    data = await request.read()
    if not data or len(data) > MAX_BATCH:
        return web.json_response({"code": 42201, "message": "空请求或批量过大"}, status=422)

    state = state_for(camera_id)
    offset = 0
    count = 0
    latest = b""
    while offset + 4 <= len(data):
        length = int.from_bytes(data[offset:offset + 4], "big")
        offset += 4
        if length < 16 or length > MAX_FRAME or offset + length > len(data):
            return web.json_response({"code": 42201, "message": "帧边界无效"}, status=422)
        frame = data[offset:offset + length]
        offset += length
        if not frame.startswith(b"\xff\xd8\xff"):
            return web.json_response({"code": 42201, "message": "不是 JPEG"}, status=422)
        await state.publish(frame)
        latest = frame
        count += 1
    if offset != len(data) or count == 0:
        return web.json_response({"code": 42201, "message": "存在不完整帧"}, status=422)

    now = time.time()
    if now - state.last_disk_at >= 5 and latest:
        state.last_disk_at = now
        try:
            UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
            path = UPLOAD_DIR / f"camera_{camera_id}_latest.jpg"
            tmp = path.with_suffix(f".{os.getpid()}.tmp")
            await asyncio.to_thread(tmp.write_bytes, latest)
            await asyncio.to_thread(os.replace, tmp, path)
        except OSError:
            pass
    return web.json_response({"code": 0, "frames": count, "sequence": state.sequence})


async def push_stream(request: web.Request) -> web.StreamResponse:
    """单连接有序推流：请求体是连续的 [4字节长度+JPEG]，无需逐批等响应。"""
    camera_id = int(request.match_info["camera_id"])
    if not authorized(request, camera_id):
        return web.json_response({"code": 40103, "message": "Token 无效"}, status=401)
    state = state_for(camera_id)
    reader = request.content
    count = 0
    latest = b""
    try:
        while True:
            try:
                header = await reader.readexactly(4)
            except asyncio.IncompleteReadError:
                break
            length = int.from_bytes(header, "big")
            if length < 16 or length > MAX_FRAME:
                return web.json_response({"code": 42201, "message": "帧长度无效"}, status=422)
            try:
                frame = await reader.readexactly(length)
            except asyncio.IncompleteReadError:
                break
            if not frame.startswith(b"\xff\xd8\xff"):
                return web.json_response({"code": 42201, "message": "不是 JPEG"}, status=422)
            await state.publish(frame)
            count += 1
            latest = frame
            now = time.time()
            if now - state.last_disk_at >= 5:
                state.last_disk_at = now
                try:
                    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
                    path = UPLOAD_DIR / f"camera_{camera_id}_latest.jpg"
                    tmp = path.with_suffix(f".{os.getpid()}.tmp")
                    await asyncio.to_thread(tmp.write_bytes, frame)
                    await asyncio.to_thread(os.replace, tmp, path)
                except OSError:
                    pass
    except (ConnectionResetError, BrokenPipeError, asyncio.CancelledError):
        pass
    return web.json_response({"code": 0, "frames": count, "sequence": state.sequence})


BOUNDARY = "microfarmlive"


async def stream(request: web.Request) -> web.StreamResponse:
    camera_id = int(request.match_info["camera_id"])
    state = state_for(camera_id)
    response = web.StreamResponse(headers={
        "Content-Type": f"multipart/x-mixed-replace; boundary={BOUNDARY}",
        "Cache-Control": "no-store, no-cache, must-revalidate",
        "X-Accel-Buffering": "no",
        "X-Stream-Mode": "async-broker",
    })
    await response.prepare(request)
    queue: asyncio.Queue = asyncio.Queue(maxsize=STREAM_QUEUE_SIZE)
    state.subscribers.add(queue)
    sequence = 0
    next_slot = time.monotonic()
    try:
        while True:
            try:
                seq, data = await asyncio.wait_for(queue.get(), timeout=15)
            except asyncio.TimeoutError:
                break
            if seq <= sequence:
                continue
            # 批量 ingest 会一次到达多帧。按固定节拍写出，避免浏览器突发解码；
            # 落后超过约 0.3 秒时跳到最新帧，优先实时性而不是补齐旧画面。
            now = time.monotonic()
            if queue.qsize() > STREAM_MAX_BACKLOG:
                dropped = queue.qsize() - 1
                for _ in range(dropped):
                    try:
                        seq, data = queue.get_nowait()
                    except asyncio.QueueEmpty:
                        break
                next_slot = now
            wait = next_slot - now
            if wait > 0:
                await asyncio.sleep(wait)
                now = time.monotonic()
            elif now - next_slot > STREAM_INTERVAL * STREAM_MAX_BACKLOG:
                next_slot = now
            next_slot = max(next_slot + STREAM_INTERVAL, now)
            sequence = seq
            header = (f"--{BOUNDARY}\r\nContent-Type: image/jpeg\r\n"
                      f"Content-Length: {len(data)}\r\n\r\n").encode()
            await response.write(header + data + b"\r\n")
    except (ConnectionResetError, BrokenPipeError, asyncio.CancelledError):
        pass
    finally:
        state.subscribers.discard(queue)
    return response


async def status(request: web.Request) -> web.Response:
    return web.json_response({"code": 0, "data": [s.status() for s in states.values()]})


async def latest(request: web.Request) -> web.Response:
    camera_id = int(request.match_info["camera_id"])
    state = states.get(camera_id)
    if not state or not state.last_jpeg:
        return web.Response(status=404, text="no frame")
    return web.Response(body=state.last_jpeg, content_type="image/jpeg",
                        headers={"X-Camera-Online": "1" if state.status()["live"] else "0",
                                 "Cache-Control": "no-store"})


def main() -> None:
    app = web.Application(client_max_size=MAX_BATCH + 1024)
    app.router.add_post("/ingest/{camera_id}", ingest)
    app.router.add_post("/push/{camera_id}", push_stream)
    app.router.add_get("/stream/{camera_id}", stream)
    app.router.add_get("/latest/{camera_id}", latest)
    app.router.add_get("/status", status)
    web.run_app(app, host="127.0.0.1", port=8101, access_log=None, print=None)


if __name__ == "__main__":
    main()
