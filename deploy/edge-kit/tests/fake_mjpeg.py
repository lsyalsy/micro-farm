#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""模拟 Windows 端 camera_service 的 MJPEG HTTP 服务（/health、/capture、/stream）。

仅用于沙箱自测，不依赖 opencv：用 ffmpeg 生成一张测试 JPEG（或读取 --jpeg 指定图片），
按 --fps 循环以 multipart/x-mixed-replace 输出，协议与 simulator/camera_service.py 一致。

用法：
  python3 tests/fake_mjpeg.py --listen 8200 --fps 5
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

BOUNDARY = "microfarmframe"


def make_test_jpeg(width: int, height: int, out_path: str) -> None:
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc2=size={width}x{height}:rate=5",
        "-frames:v", "1", "-q:v", "5", out_path,
    ]
    subprocess.run(cmd, check=True)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    jpeg: bytes = b""
    fps: float = 5.0
    frames_sent = 0
    lock = threading.Lock()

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
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(self.jpeg)))
            self.end_headers()
            self.wfile.write(self.jpeg)
            return
        if path in ("/stream", "/"):
            try:
                self.send_response(200)
                self.send_header("Content-Type", f"multipart/x-mixed-replace; boundary={BOUNDARY}")
                self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
                self.send_header("Connection", "close")
                self.end_headers()
            except (BrokenPipeError, ConnectionResetError):
                return
            interval = 1.0 / max(1.0, self.fps)
            try:
                while True:
                    header = (f"--{BOUNDARY}\r\nContent-Type: image/jpeg\r\n"
                              f"Content-Length: {len(self.jpeg)}\r\n\r\n").encode()
                    self.wfile.write(header + self.jpeg + b"\r\n")
                    self.wfile.flush()
                    with Handler.lock:
                        Handler.frames_sent += 1
                    time.sleep(interval)
            except (BrokenPipeError, ConnectionResetError, OSError):
                return
            return
        self.send_error(404, "Not Found")


def main() -> None:
    parser = argparse.ArgumentParser(description="Fake Windows camera_service MJPEG server")
    parser.add_argument("--listen", type=int, default=8200)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--fps", type=float, default=5.0)
    parser.add_argument("--width", type=int, default=640)
    parser.add_argument("--height", type=int, default=360)
    parser.add_argument("--jpeg", default="", help="自定义 JPEG 文件（默认用 ffmpeg testsrc2 生成）")
    args = parser.parse_args()

    if args.jpeg:
        Handler.jpeg = Path(args.jpeg).read_bytes()
    else:
        tmp = tempfile.NamedTemporaryFile(suffix=".jpg", delete=False)
        tmp.close()
        make_test_jpeg(args.width, args.height, tmp.name)
        Handler.jpeg = Path(tmp.name).read_bytes()
    Handler.fps = args.fps

    ThreadingHTTPServer.allow_reuse_address = True
    server = ThreadingHTTPServer((args.host, args.listen), Handler)
    server.daemon_threads = True
    print(f"[fake_mjpeg] http://{args.host}:{args.listen}/stream fps={args.fps} "
          f"jpeg_bytes={len(Handler.jpeg)}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
