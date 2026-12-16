# -*- coding: utf-8 -*-
"""本地测试用 25fps MJPEG 源，仅监听 127.0.0.1:18181。"""
import io
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PIL import Image, ImageDraw

BOUNDARY = "microfarmtest"


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if not self.path.startswith("/stream"):
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Age", "0")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Type", f"multipart/x-mixed-replace; boundary={BOUNDARY}")
        self.end_headers()
        index = 0
        try:
            while True:
                image = Image.new("RGB", (320, 240), (5, 35, 32))
                draw = ImageDraw.Draw(image)
                draw.rectangle((10, 10, 310, 230), outline=(50, 230, 190), width=2)
                draw.text((24, 90), f"RELAY TEST {index:06d}", fill=(230, 255, 250))
                draw.text((24, 120), time.strftime("%H:%M:%S"), fill=(180, 220, 215))
                buf = io.BytesIO()
                image.save(buf, format="JPEG", quality=80)
                data = buf.getvalue()
                self.wfile.write(f"--{BOUNDARY}\r\nContent-Type: image/jpeg\r\n".encode())
                self.wfile.write(f"Content-Length: {len(data)}\r\n\r\n".encode())
                self.wfile.write(data)
                self.wfile.write(b"\r\n")
                self.wfile.flush()
                index += 1
                time.sleep(0.04)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def log_message(self, fmt, *args):
        pass


if __name__ == "__main__":
    print("TEST_MJPEG_SOURCE http://127.0.0.1:18181/stream", flush=True)
    ThreadingHTTPServer(("127.0.0.1", 18181), Handler).serve_forever()
