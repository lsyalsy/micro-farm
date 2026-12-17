# -*- coding: utf-8 -*-
"""微农云智 · 统一摄像头服务（同一套 HTTP 协议，两种画面来源）

对外始终提供与 ESP32 摄像头固件相同的接口：
    GET /stream   MJPEG 实时流（multipart/x-mixed-replace）
    GET /capture  单帧 JPEG 抓拍
    GET /health   健康检查

1) 真实 ESP32 摄像头中转（SMU微农园）：
    python simulator/camera_service.py --source esp32 --host 192.168.43.10 --listen 8100
2) 本地视频源（Computer微农园）：
    把视频解码成按时间轴排列的 JPEG 数据包（VideoPackets），再按视频时间轴实时输出：
    python simulator/camera_service.py --source video --video "D:\\videos\\farm.mp4" --listen 8200
    （本地模拟器 computer_simulator.py 会复用这里的 VideoManager / make_video_handler，
      在控制面板里拖拽上传视频后自动解码并按时间轴供平台拉流。）
"""
from __future__ import annotations

import argparse
import glob
import math
import os
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

BOUNDARY = "microfarmframe"
VIDEO_EXTS = (".mp4", ".avi", ".mov", ".mkv", ".webm", ".m4v", ".flv")
# 与 computer_simulator 同目录；存在该文件时所有本地视频源（含分区独立进程）冻结画面
PAUSE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".outputs_paused")


def set_output_paused(paused: bool) -> None:
    try:
        if paused:
            with open(PAUSE_FILE, "w", encoding="utf-8") as handle:
                handle.write(str(os.getpid()))
        else:
            try:
                os.remove(PAUSE_FILE)
            except FileNotFoundError:
                pass
    except OSError:
        pass


def outputs_paused() -> bool:
    return os.path.exists(PAUSE_FILE)


def start_pause_watcher(manager: "VideoManager") -> threading.Thread:
    """后台跟随暂停标志：即使暂时没有拉流/抓拍请求，暂停恢复也能立即生效。"""
    def loop():
        while True:
            try:
                manager.sync_pause()
            except Exception:
                pass
            time.sleep(0.25)

    thread = threading.Thread(target=loop, name="video-pause-watch", daemon=True)
    thread.start()
    return thread


# ---------------------------------------------------------------- 视频解码数据包


class VideoPackets:
    """把一个视频文件解码为按时间轴排列的 JPEG 数据包列表。

    解码线程在后台运行：逐帧读取源视频，按目标帧率步进抽样，缩放到指定宽度、
    叠加上方标签后编码成 JPEG，数据包时间为源视频帧时间（秒）。
    """

    def __init__(self, path: str, label: str = "Computer Farm - Local Video",
                 fps: float = 5.0, width: int = 640):
        import cv2
        self._cv2 = cv2
        self.path = path
        self.label = label
        self.target_fps = max(1.0, min(float(fps), 15.0))
        self.width = width
        self.lock = threading.Lock()
        self.pause_lock = threading.Lock()
        self._paused = False
        self._pause_started: float | None = None
        self._paused_total = 0.0
        self.frames: list[bytes] = []
        self.times: list[float] = []
        self.decoded = 0
        self.total_expected = 0
        self.ready = False
        self.error = ""
        self.ready_at: float | None = None
        self.duration = 0.0
        self.effective_fps = self.target_fps
        self.src_fps = 25.0
        self.src_frames = 0

        cap = cv2.VideoCapture(path)
        if not cap.isOpened():
            raise RuntimeError(f"无法打开视频文件: {path}")
        self.src_fps = float(cap.get(cv2.CAP_PROP_FPS) or 25.0)
        self.src_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        self.step = max(1, int(round(self.src_fps / self.target_fps)))
        self.effective_fps = self.src_fps / self.step
        self.duration = (self.src_frames / self.src_fps) if self.src_frames else 0.0
        self.total_expected = max(1, math.ceil(self.src_frames / self.step)) if self.src_frames else 0
        self.thread = threading.Thread(target=self._decode, args=(cap,), daemon=True)
        self.thread.start()

    def set_paused(self, paused: bool) -> None:
        """冻结/恢复视频时间轴：暂停期间始终返回同一帧，恢复后从原位置继续。"""
        with self.pause_lock:
            if paused and not self._paused:
                self._paused = True
                self._pause_started = time.monotonic()
            elif not paused and self._paused:
                if self._pause_started is not None:
                    self._paused_total += max(0.0, time.monotonic() - self._pause_started)
                self._pause_started = None
                self._paused = False

    def _process(self, frame, idx: int):
        cv2 = self._cv2
        h, w = frame.shape[:2]
        if w > self.width:
            scale = self.width / float(w)
            frame = cv2.resize(frame, (self.width, int(h * scale)), interpolation=cv2.INTER_AREA)
        cv2.rectangle(frame, (0, 0), (frame.shape[1], 22), (0, 30, 24), -1)
        cv2.putText(frame, self.label, (8, 16), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (60, 235, 220), 1, cv2.LINE_AA)
        ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
        return buf.tobytes() if ok else None

    def _decode(self, cap):
        try:
            idx = 0
            while True:
                ok, frame = cap.read()
                if not ok or frame is None:
                    break
                if idx % self.step == 0:
                    jpg = self._process(frame, idx)
                    if jpg:
                        with self.lock:
                            self.frames.append(jpg)
                            self.times.append(idx / self.src_fps)
                            self.decoded += 1
                idx += 1
            with self.lock:
                if self.times:
                    self.duration = max(self.times[-1] + 1.0 / self.effective_fps, 0.1)
                elif self.duration <= 0:
                    self.duration = 0.1
            if not self.frames:
                self.error = "视频未解码出任何画面"
            else:
                self.ready = True
                self.ready_at = time.monotonic()
        except Exception as exc:
            self.error = f"视频解码失败: {exc}"
        finally:
            try:
                cap.release()
            except Exception:
                pass

    def progress(self) -> float:
        if self.ready:
            return 1.0
        total = self.total_expected or self.decoded or 1
        return min(0.99, self.decoded / max(total, 1))

    def timeline_index(self) -> tuple[int | None, float]:
        """返回当前全局时间轴对应的包下标与时间轴秒数（暂停时冻结）。"""
        now = time.monotonic()
        with self.lock:
            if not self.ready or not self.frames or self.ready_at is None:
                return None, 0.0
            duration = max(self.duration, 0.1)
            with self.pause_lock:
                if self._paused:
                    reference = self._pause_started if self._pause_started is not None else now
                    elapsed = reference - self.ready_at - self._paused_total
                else:
                    elapsed = now - self.ready_at - self._paused_total
            pos = max(0.0, elapsed) % duration
            idx = min(len(self.frames) - 1, max(0, int(pos * self.effective_fps)))
            return idx, pos

    def snapshot(self) -> bytes | None:
        idx, _ = self.timeline_index()
        if idx is None:
            return None
        with self.lock:
            return self.frames[idx] if idx < len(self.frames) else None


class VideoManager:
    """管理本地视频源：接收上传/启动自动加载，后台解码，按时间轴对外供帧。"""

    def __init__(self, fps: float = 5.0, width: int = 640):
        self.fps = fps
        self.width = width
        self.lock = threading.RLock()
        self.current: VideoPackets | None = None
        self.decoding: VideoPackets | None = None
        self.status = "idle"          # idle / decoding / ready / error
        self.file_name = ""
        self.file_size = 0
        self.error = ""
        self._paused = False

    def load(self, path: str, display_name: str = "", size: int = 0) -> tuple[bool, str]:
        try:
            packets = VideoPackets(path, fps=self.fps, width=self.width)
        except Exception as exc:
            with self.lock:
                self.status = "error"
                self.error = str(exc)
            return False, str(exc)
        with self.lock:
            self.decoding = packets
            self.status = "decoding"
            self.error = ""
            self.file_name = display_name or os.path.basename(path)
            self.file_size = size or (os.path.getsize(path) if os.path.exists(path) else 0)
            self.sync_pause()
        return True, "已开始解码"

    def update(self) -> None:
        with self.lock:
            if self.status != "decoding" or self.decoding is None:
                return
            packets = self.decoding
            if packets.error:
                self.status = "error"
                self.error = packets.error
                self.decoding = None
            elif packets.ready:
                self.current = packets
                self.status = "ready"
                self.decoding = None

    def sync_pause(self, paused: bool | None = None) -> bool:
        """把“暂停所有输出”标志同步到当前视频时间轴。"""
        paused = outputs_paused() if paused is None else bool(paused)
        with self.lock:
            self._paused = paused
            targets = [p for p in (self.current, self.decoding) if p is not None]
        for packets in targets:
            packets.set_paused(paused)
        return paused

    def current_and_index(self) -> tuple[VideoPackets | None, int | None, float]:
        self.update()
        self.sync_pause()
        with self.lock:
            packets = self.current
        if packets is None:
            return None, None, 0.0
        idx, pos = packets.timeline_index()
        return packets, idx, pos

    def snapshot(self) -> bytes | None:
        self.update()
        self.sync_pause()
        with self.lock:
            packets = self.current
        return packets.snapshot() if packets else None

    def state(self) -> dict:
        self.update()
        self.sync_pause()
        with self.lock:
            decoding = self.decoding
            current = self.current
            status = self.status
            error = self.error or (decoding.error if decoding else "")
            file_name = self.file_name
            file_size = self.file_size
        _, pos = current.timeline_index() if current else (None, 0.0)
        duration = current.duration if current else 0.0
        if status == "decoding" and decoding:
            progress = round(decoding.progress(), 3)
            decoded = decoding.decoded
            total = decoding.total_expected
            duration = decoding.duration
        else:
            progress = 1.0 if status == "ready" else 0.0
            decoded = len(current.frames) if current else 0
            total = decoded
        return {
            "status": status,
            "file_name": file_name,
            "file_size": file_size,
            "progress": progress,
            "decoded": decoded,
            "total": total,
            "duration": round(duration, 1),
            "timeline_pos": round(pos, 1),
            "timeline_percent": round(min(100.0, pos / duration * 100.0), 1) if duration else 0.0,
            "effective_fps": round(current.effective_fps if current else (decoding.effective_fps if decoding else 0), 1),
            "width": self.width,
            "error": error,
            "target_fps": self.fps,
            "paused": bool(self._paused),
        }


# ---------------------------------------------------------------- HTTP 处理


def _query_channel(path: str) -> int:
    try:
        qs = parse_qs(urlparse(path).query)
        return max(1, int((qs.get("c") or ["1"])[0]))
    except (TypeError, ValueError):
        return 1


class BaseCameraHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        return

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/health":
            body = b"ok"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/capture":
            self.handle_capture(_query_channel(self.path))
            return
        if path in ("/stream", "/"):
            self.handle_stream(_query_channel(self.path))
            return
        self.send_error(404, "Not Found")

    def handle_capture(self, channel: int):
        raise NotImplementedError

    def handle_stream(self, channel: int):
        raise NotImplementedError


def make_video_handler(manager: VideoManager):
    """基于 VideoManager 构造与 ESP32 同协议的 MJPEG 处理器。"""

    class VideoHandler(BaseCameraHandler):
        def handle_capture(self, channel: int):
            jpg = manager.snapshot()
            if jpg is None:
                st = manager.state()
                msg = st.get("error") or ("视频正在解码" if st["status"] == "decoding" else "未上传视频")
                # HTTP reason 必须为 latin-1，中文说明放到 explain（正文按 UTF-8 输出）
                self.send_error(503, "Frame Not Ready", explain=msg)
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(jpg)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(jpg)

        def handle_stream(self, channel: int):
            try:
                self.send_response(200)
                self.send_header("Content-Type", f"multipart/x-mixed-replace; boundary={BOUNDARY}")
                self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
                self.send_header("Connection", "close")
                self.end_headers()
            except (BrokenPipeError, ConnectionResetError):
                return
            last_idx = -1
            last_packets = None
            try:
                while True:
                    packets, idx, _ = manager.current_and_index()
                    if packets is None or idx is None:
                        time.sleep(0.2)
                        continue
                    if idx != last_idx or packets is not last_packets:
                        with packets.lock:
                            jpg = packets.frames[idx]
                        header = (f"--{BOUNDARY}\r\nContent-Type: image/jpeg\r\n"
                                  f"Content-Length: {len(jpg)}\r\n\r\n").encode()
                        self.wfile.write(header + jpg + b"\r\n")
                        self.wfile.flush()
                        last_idx = idx
                        last_packets = packets
                    time.sleep(0.02)
            except (BrokenPipeError, ConnectionResetError, OSError):
                return

    return VideoHandler


class Esp32Handler(BaseCameraHandler):
    host = ""
    stream_port = 81
    capture_port = 80

    def handle_capture(self, channel: int):
        url = f"http://{self.host}:{self.capture_port}/capture"
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "MicroFarmBridge/1.0"}),
                                        timeout=6) as upstream:
                data = upstream.read()
                ctype = upstream.headers.get_content_type() or "image/jpeg"
        except Exception as exc:
            self.send_error(503, f"ESP32 capture failed: {exc}")
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def handle_stream(self, channel: int):
        url = f"http://{self.host}:{self.stream_port}/stream"
        try:
            upstream = urllib.request.urlopen(
                urllib.request.Request(url, headers={"User-Agent": "MicroFarmBridge/1.0"}), timeout=6)
        except Exception as exc:
            self.send_error(503, f"ESP32 stream failed: {exc}")
            return
        try:
            self.send_response(200)
            self.send_header("Content-Type", upstream.headers.get("Content-Type")
                             or f"multipart/x-mixed-replace; boundary={BOUNDARY}")
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.send_header("Connection", "close")
            self.end_headers()
            while True:
                chunk = upstream.read(4096)
                if not chunk:
                    break
                self.wfile.write(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError, ValueError):
            pass
        finally:
            try:
                upstream.close()
            except Exception:
                pass


def find_latest_video(directory: str) -> str | None:
    """在目录中找最新的视频文件（按修改时间倒序）。"""
    if not directory or not os.path.isdir(directory):
        return None
    files = []
    for ext in VIDEO_EXTS:
        files.extend(glob.glob(os.path.join(directory, f"*{ext}")))
        files.extend(glob.glob(os.path.join(directory, f"*{ext.upper()}")))
    files = [f for f in set(files) if os.path.isfile(f)]
    if not files:
        return None
    files.sort(key=os.path.getmtime, reverse=True)
    return files[0]


def main() -> None:
    parser = argparse.ArgumentParser(description="微农云智统一摄像头服务")
    parser.add_argument("--source", choices=["esp32", "video"], required=True, help="画面来源")
    parser.add_argument("--listen", type=int, default=0, help="本地监听端口")
    parser.add_argument("--host", default="192.168.43.10", help="ESP32 摄像头 IP（source=esp32）")
    parser.add_argument("--stream-port", type=int, default=81, help="ESP32 MJPEG 端口")
    parser.add_argument("--capture-port", type=int, default=80, help="ESP32 抓拍端口")
    parser.add_argument("--video", default="", help="本地视频文件（source=video）")
    parser.add_argument("--videos-dir", default="", help="本地视频目录，自动取最新视频")
    parser.add_argument("--fps", type=float, default=5.0, help="本地视频输出帧率")
    parser.add_argument("--width", type=int, default=640, help="本地视频处理宽度")
    args = parser.parse_args()

    if args.source == "video":
        path = args.video or find_latest_video(args.videos_dir)
        if not path or not os.path.isfile(path):
            print("[错误] 没有找到本地视频文件。请用 --video 指定视频或 --videos-dir 指定目录。")
            sys.exit(2)
        manager = VideoManager(fps=args.fps, width=args.width)
        ok, msg = manager.load(path, os.path.basename(path), os.path.getsize(path))
        if not ok:
            print(f"[错误] {msg}")
            sys.exit(2)
        start_pause_watcher(manager)
        port = args.listen or 8200
        handler = make_video_handler(manager)
        print(f"[OK] 本地视频源: {path}，正在后台解码，监听 0.0.0.0:{port}（{args.fps} fps）")
        print(f"[OK] 测试地址: http://127.0.0.1:{port}/stream?c=1  http://127.0.0.1:{port}/capture")
    else:
        Esp32Handler.host = args.host
        Esp32Handler.stream_port = args.stream_port
        Esp32Handler.capture_port = args.capture_port
        port = args.listen or 8100
        handler = Esp32Handler
        print(f"[OK] ESP32 摄像头中转 {args.host}:{args.stream_port}/{args.capture_port} -> 监听 0.0.0.0:{port}")
        print(f"[OK] 测试地址: http://127.0.0.1:{port}/stream  http://127.0.0.1:{port}/capture")

    server = ThreadingHTTPServer(("0.0.0.0", port), handler)
    server.daemon_threads = True
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[停止] 摄像头服务已退出")


if __name__ == "__main__":
    main()
