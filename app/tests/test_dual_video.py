# -*- coding: utf-8 -*-
"""双路视频（USB 8200 外部 + 指派画面 8210 中枢）与推流看门狗回归测试。"""
from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SIM_DIR = ROOT / "simulator"
PUSH_SCRIPT = ROOT / "deploy" / "edge-kit" / "video" / "push_camera.sh"


def _free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _json_request(url: str, method: str = "GET", payload: dict | None = None):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=8) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def _wait_http(url: str, timeout: float = 15.0):
    deadline = time.time() + timeout
    last_err = None
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as resp:
                return resp.status, resp.read()
        except Exception as exc:
            last_err = exc
            time.sleep(0.25)
    raise AssertionError(f"等待 {url} 超时：{last_err}")


def _make_test_video(path: Path) -> Path:
    cv2 = pytest.importorskip("cv2")
    import numpy as np

    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 5.0, (64, 48))
    assert writer.isOpened(), "无法创建测试视频"
    for i in range(8):
        frame = np.zeros((48, 64, 3), dtype=np.uint8)
        frame[:, :] = (i * 20 % 255, 80, 160)
        writer.write(frame)
    writer.release()
    assert path.is_file() and path.stat().st_size > 100
    return path


class _FakeUsbHandler(BaseHTTPRequestHandler):
    requests: list[str] = []

    def log_message(self, fmt, *args):
        return

    def do_GET(self):
        type(self).requests.append(self.path)
        if self.path.startswith("/health"):
            body = b"usb-ok"
            ctype = "text/plain"
        elif self.path.startswith("/stream"):
            body = b"--usb-live"
            ctype = "text/plain"
        else:
            body = b"not-found"
            ctype = "text/plain"
        self.send_response(200 if body != b"not-found" else 404)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class _MockBackendHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def _reply(self):
        if self.command == "POST":
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            payload = {"code": 0, "message": "ok", "data": {"inserted": 0}}
        elif self.path.startswith("/api/cameras"):
            payload = {"code": 0, "message": "ok", "data": []}
        else:
            payload = {"code": 0, "message": "ok", "data": {"commands": []}}
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self._reply()

    def do_POST(self):
        self._reply()


def test_simulator_video_hub_when_8200_occupied_by_external_service(tmp_path):
    """假服务占住 8200 时，--no-video --video-hub 仍可上传/指派并在 8210 取流，且不碰 8200。"""
    # 1) 外部 USB 摄像头服务占住 8200
    _FakeUsbHandler.requests = []
    try:
        usb_server = ThreadingHTTPServer(("127.0.0.1", 8200), _FakeUsbHandler)
    except OSError as exc:
        pytest.skip(f"本机 8200 已被占用，无法启动假 USB 服务：{exc}")
    usb_thread = threading.Thread(target=usb_server.serve_forever, kwargs={"poll_interval": 0.05},
                                  daemon=True)
    usb_thread.start()

    backend = ThreadingHTTPServer(("127.0.0.1", 0), _MockBackendHandler)
    backend_thread = threading.Thread(target=backend.serve_forever, kwargs={"poll_interval": 0.05},
                                      daemon=True)
    backend_thread.start()
    backend_url = f"http://127.0.0.1:{backend.server_address[1]}"

    panel_port = _free_port()
    log_path = tmp_path / "simulator.log"
    log_file = open(log_path, "w", encoding="utf-8")
    proc = None
    try:
        with urllib.request.urlopen("http://127.0.0.1:8200/health", timeout=3) as resp:
            assert resp.read().strip() == b"usb-ok"
        requests_before = list(_FakeUsbHandler.requests)

        proc = subprocess.Popen(
            [sys.executable, str(SIM_DIR / "computer_simulator.py"),
             "--config", str(SIM_DIR / "config.yaml"),
             "--url", backend_url, "--no-video", "--video-hub",
             "--video-hub-port", "8210", "--panel-port", str(panel_port),
             "--videos-dir", str(tmp_path / "videos"), "--no-backfill"],
            cwd=str(ROOT), stdout=log_file, stderr=subprocess.STDOUT)
        _wait_http(f"http://127.0.0.1:{panel_port}/api/state", timeout=20)
        status, body = _wait_http("http://127.0.0.1:8210/health", timeout=20)
        assert status == 200 and body.strip() == b"ok"

        # 2) 面板 API 在 --no-video --video-hub 下仍可用：上传 + 指派到全景（8210）
        video_path = _make_test_video(tmp_path / "demo.avi")
        raw = video_path.read_bytes()
        req = urllib.request.Request(
            f"http://127.0.0.1:{panel_port}/api/video/upload?name=demo.avi",
            data=raw, method="POST",
            headers={"Content-Type": "application/octet-stream",
                     "Content-Length": str(len(raw))})
        with urllib.request.urlopen(req, timeout=20) as resp:
            uploaded = json.loads(resp.read().decode("utf-8"))
        assert uploaded["ok"] is True, uploaded

        deadline = time.time() + 20
        state = {}
        while time.time() < deadline:
            _, state = _json_request(f"http://127.0.0.1:{panel_port}/api/video/state")
            data = state.get("data") or {}
            if data.get("status") == "ready" and data.get("file_name") == "demo.avi":
                break
            time.sleep(0.2)
        assert (state.get("data") or {}).get("status") == "ready", state

        _, assigned = _json_request(
            f"http://127.0.0.1:{panel_port}/api/video/assign", "POST",
            {"name": "demo.avi", "zone": "main"})
        assert assigned["ok"] is True and "8210" in assigned["message"], assigned

        _, zones = _json_request(f"http://127.0.0.1:{panel_port}/api/video/zones")
        assert zones["hub_enabled"] is True
        assert zones["hub_port"] == 8210 and zones["usb_port"] == 8200
        assert zones["mode"] == "hub"
        assert "main" in zones["zones"] or not zones["zones"]

        # 3) 8210 可抓拍与取 MJPEG 流
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                with urllib.request.urlopen("http://127.0.0.1:8210/capture", timeout=3) as resp:
                    assert resp.headers["Content-Type"] == "image/jpeg"
                    jpg = resp.read()
                    assert jpg[:2] == b"\xff\xd8"
                    break
            except urllib.error.HTTPError as exc:
                if exc.code == 503:  # 第二次 load 后仍在解码
                    time.sleep(0.2)
                    continue
                raise
        else:
            pytest.fail("8210 /capture 长时间不可用")

        with urllib.request.urlopen("http://127.0.0.1:8210/stream?c=1", timeout=8) as resp:
            assert "multipart/x-mixed-replace" in resp.headers["Content-Type"]
            buf = b""
            while len(buf) < 262144:
                chunk = resp.read(4096)
                if not chunk:
                    break
                buf += chunk
                if b"--microfarmframe" in buf and b"\xff\xd8" in buf:
                    break
            assert b"--microfarmframe" in buf and b"\xff\xd8" in buf

        # 4) 外部 8200 服务未被触碰/杀死，模拟器也没有尝试绑定 8200
        with urllib.request.urlopen("http://127.0.0.1:8200/health", timeout=3) as resp:
            assert resp.read().strip() == b"usb-ok"
        requests_after = _FakeUsbHandler.requests[len(requests_before):]
        assert requests_after == ["/health"]
        assert "8200 启动失败" not in log_path.read_text(encoding="utf-8")
        assert proc.poll() is None
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
        log_file.close()
        usb_server.shutdown()
        usb_server.server_close()
        usb_thread.join(timeout=3)
        backend.shutdown()
        backend.server_close()
        backend_thread.join(timeout=3)


def _write_fake_ffmpeg(path: Path, body: str) -> Path:
    path.write_text("#!/usr/bin/env bash\nset -u\n" + body, encoding="utf-8")
    path.chmod(0o755)
    return path


def _start_push(env_extra: dict, log_path: Path):
    env = os.environ.copy()
    env.update(env_extra)
    env["VIDEO_ENV"] = str(log_path.parent / "no-such-video.env")
    log_file = open(log_path, "w", encoding="utf-8")
    proc = subprocess.Popen(["bash", str(PUSH_SCRIPT)], cwd=str(ROOT), env=env,
                            stdout=log_file, stderr=subprocess.STDOUT,
                            start_new_session=True)
    return proc, log_file


def _stop_push(proc, log_file):
    if proc.poll() is None:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except Exception:
            proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except Exception:
                proc.kill()
            proc.wait(timeout=3)
    log_file.close()


def test_push_camera_watchdog_kills_hung_ffmpeg_and_restarts(tmp_path):
    bash = shutil.which("bash")
    if not bash:
        pytest.skip("当前系统没有 bash")
    count_file = tmp_path / "ffmpeg_count.log"
    fake = _write_fake_ffmpeg(tmp_path / "fake_ffmpeg.sh", "\n".join([
        'echo start >> "$FAKE_FFMPEG_COUNT"',
        'echo "rtsp://publisher:supersecret@127.0.0.1:9/cam/cam1" >&2',
        "printf 'frame=1\\nout_time_us=1000000\\nprogress=continue\\n'",
        "exec sleep 60",
    ]) + "\n")
    log_path = tmp_path / "push.log"
    proc, log_file = _start_push({
        "FFMPEG": str(fake),
        "FAKE_FFMPEG_COUNT": str(count_file),
        "WIN_HOST": "127.0.0.1",
        "WIN_PORT": "8200",
        "PUBLISH_USER": "publisher",
        "PUBLISH_PASS": "supersecret",
        "RTSP_BASE_URL": "rtsp://127.0.0.1:8554",
        "STREAM_PATH": "cam/cam1",
        "RECONNECT_DELAY": "0.2",
        "WATCHDOG_TIMEOUT": "1",
        "WATCHDOG_POLL": "0.2",
        "LOGLEVEL": "warning",
    }, log_path)
    try:
        deadline = time.time() + 12
        while time.time() < deadline:
            if count_file.exists() and len(count_file.read_text(encoding="utf-8").splitlines()) >= 2:
                break
            time.sleep(0.2)
        starts = count_file.read_text(encoding="utf-8").splitlines() if count_file.exists() else []
        assert len(starts) >= 2, f"看门狗未触发重启，count={len(starts)}"
    finally:
        _stop_push(proc, log_file)
    log = log_path.read_text(encoding="utf-8")
    assert "看门狗触发" in log
    assert "FFmpeg 已被看门狗终止" in log
    assert "supersecret" not in log, "日志泄露了推流密码"
    assert "rtsp://***@" in log


def test_panel_ui_and_bat_distinguish_usb_and_hub():
    panel = (SIM_DIR / "simulator_panel.html").read_text(encoding="utf-8")
    assert "USB 直播 8200（外部）" in panel
    assert "指派画面 8210" in panel
    assert "全景 / 指派画面（8210）" in panel
    bat = (SIM_DIR / "1-启动模拟器与本地视频.bat").read_bytes().decode("utf-8")
    assert "--no-video" in bat and "--video-hub" in bat
    assert "USB 直播 8200" in bat and "8210" in bat


def test_llhls_template_and_watchdog_defaults():
    mediamtx = (ROOT / "deploy" / "edge-kit" / "server" / "mediamtx.yml").read_text(encoding="utf-8")
    assert "hlsVariant: lowLatency" in mediamtx
    assert "hlsPartDuration: 200ms" in mediamtx
    push = PUSH_SCRIPT.read_text(encoding="utf-8")
    assert 'WATCHDOG_TIMEOUT="${WATCHDOG_TIMEOUT:-20}"' in push
    assert 'PUSH_ROLE="${PUSH_ROLE:-usb}"' in push
    assert 'STREAM_PATH="${HUB_STREAM_PATH:-cam/cam2}"' in push
    assert "sanitize_text" in push and "看门狗触发" in push


def test_simulator_legacy_mode_survives_external_8200(tmp_path):
    """旧单视频模式遇到外部占用 8200 时不报错退出、不杀外部进程。"""
    _FakeUsbHandler.requests = []
    try:
        usb_server = ThreadingHTTPServer(("127.0.0.1", 8200), _FakeUsbHandler)
    except OSError as exc:
        pytest.skip(f"本机 8200 已被占用：{exc}")
    usb_thread = threading.Thread(target=usb_server.serve_forever, kwargs={"poll_interval": 0.05},
                                  daemon=True)
    usb_thread.start()
    backend = ThreadingHTTPServer(("127.0.0.1", 0), _MockBackendHandler)
    backend_thread = threading.Thread(target=backend.serve_forever, kwargs={"poll_interval": 0.05},
                                      daemon=True)
    backend_thread.start()
    panel_port = _free_port()
    log_path = tmp_path / "legacy.log"
    log_file = open(log_path, "w", encoding="utf-8")
    proc = None
    try:
        proc = subprocess.Popen(
            [sys.executable, str(SIM_DIR / "computer_simulator.py"),
             "--config", str(SIM_DIR / "config.yaml"),
             "--url", f"http://127.0.0.1:{backend.server_address[1]}",
             "--video-port", "8200", "--panel-port", str(panel_port),
             "--videos-dir", str(tmp_path / "videos"), "--no-backfill"],
            cwd=str(ROOT), stdout=log_file, stderr=subprocess.STDOUT)
        _wait_http(f"http://127.0.0.1:{panel_port}/api/faults", timeout=15)
        assert proc.poll() is None
        with urllib.request.urlopen("http://127.0.0.1:8200/health", timeout=3) as resp:
            assert resp.read().strip() == b"usb-ok"
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=6)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
        log_file.close()
        usb_server.shutdown()
        usb_server.server_close()
        usb_thread.join(timeout=3)
        backend.shutdown()
        backend.server_close()
        backend_thread.join(timeout=3)


def test_push_camera_hub_profile_targets_8210_and_cam2(tmp_path):
    bash = shutil.which("bash")
    if not bash:
        pytest.skip("当前系统没有 bash")
    args_file = tmp_path / "ffmpeg_args.txt"
    fake = _write_fake_ffmpeg(tmp_path / "fake_ffmpeg_hub.sh", "\n".join([
        'printf "%s\\n" "$@" >> "$FAKE_ARGS_FILE"',
        "printf 'frame=1\\nout_time_us=1\\nprogress=continue\\n'",
        "sleep 0.05",
        "exit 1",
    ]) + "\n")
    log_path = tmp_path / "push_hub.log"
    proc, log_file = _start_push({
        "PUSH_ROLE": "hub",
        "FFMPEG": str(fake),
        "FAKE_ARGS_FILE": str(args_file),
        "WIN_HOST": "192.168.43.105",
        "PUBLISH_USER": "publisher",
        "PUBLISH_PASS": "supersecret",
        "RTSP_BASE_URL": "rtsp://127.0.0.1:8554",
        "RECONNECT_DELAY": "0.2",
        "WATCHDOG_TIMEOUT": "20",
        "LOGLEVEL": "warning",
    }, log_path)
    try:
        deadline = time.time() + 8
        while time.time() < deadline:
            if args_file.exists() and args_file.stat().st_size > 0:
                break
            time.sleep(0.15)
        assert args_file.exists() and args_file.stat().st_size > 0
    finally:
        _stop_push(proc, log_file)
    args = args_file.read_text(encoding="utf-8")
    assert "http://192.168.43.105:8210/stream?c=1" in args
    assert "/cam/cam2" in args
    assert "/cam/cam1" not in args
    log = log_path.read_text(encoding="utf-8")
    assert "角色=hub" in log
    assert "输入=http://192.168.43.105:8210/stream?c=1" in log
    assert "输出=rtsp://***@127.0.0.1:8554/cam/cam2" in log
    assert "supersecret" not in log
