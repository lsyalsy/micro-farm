# -*- coding: utf-8 -*-
"""Computer微农园 · 配置驱动模拟器入口（设备/网关双角色 + 控制面板 + 本地视频）

新增能力：
- YAML 配置驱动拓扑/量程/噪声/初始值/采样周期（默认 config.yaml）
- 物理模型：土壤湿度灌溉上升/蒸发下降、温度日周期、光照与时间联动
- 故障注入：节点离线、上报延迟、丢包、重复报文、数值飘点、时钟漂移、网关断网
- 场景脚本：按虚拟时间轴回放（scenarios/*.yaml）
- 可复现：固定随机种子 + 虚拟时钟倍速
- 双角色：device 单节点直连；gateway 聚合多节点 + 本地缓存补传 + 本地规则
- 传输适配器接口：HTTP / MQTT（sim_transport.py）

用法：
    python simulator/computer_simulator.py --url http://127.0.0.1:5001
    python simulator/computer_simulator.py --url http://127.0.0.1:5001 --once
    python simulator/computer_simulator.py --role device --node N-02 --speed 10
    python simulator/computer_simulator.py --scenario moisture_drop_gateway_recovery
"""
from __future__ import annotations

import argparse
import json
import math
import os
import random
import re
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import camera_service
from sim_clock import VirtualClock, TZ
from sim_config import load_config, iter_sensors
from sim_engine import SimState, ts_str
from sim_physics import PhysicsModel
from sim_scenarios import list_scenarios

BASE_DIR = Path(__file__).resolve().parent
USB_VIDEO_PORT = 8200          # USB 直播（外部服务），云端路径 cam/cam1
VIDEO_HUB_PORT = 8210          # 指派/上传画面视频中枢，云端路径 cam/cam2
VIDEO_HUB_HOST = "0.0.0.0"     # 供同一热点内的 VM 拉流
ZONE_PORTS = {"a": 8201, "b": 8202, "c": 8203}  # 保留分区语义（8201~8213 区间）
ZONE_LOCK = threading.Lock()
ZONE_NAMES = {"a": "A区种植区", "b": "B区种植区", "c": "温室育苗区"}
ZONE_FILE = os.path.join(str(BASE_DIR), "zone_videos.json")
PANEL_HTML = BASE_DIR / "simulator_panel.html"
HTTP_TIMEOUT = 8.0
PANEL_MAX_BODY_BYTES = 1 * 1024 * 1024
PANEL_UPLOAD_MAX_BYTES = 500 * 1024 * 1024


class BodyTooLarge(Exception):
    pass


def load_zone_map() -> dict:
    try:
        with open(ZONE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_zone_map(m: dict) -> None:
    try:
        with open(ZONE_FILE, "w", encoding="utf-8") as f:
            json.dump(m, f, ensure_ascii=False, indent=1)
    except Exception:
        pass


def pid_on_port(port: int):
    """找监听指定端口的 PID；Windows 用 PowerShell，Linux/macOS 用 ss/fuser。"""
    try:
        if os.name != "nt":
            out = subprocess.run(
                ["ss", "-ltnp", f"sport = :{int(port)}"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10)
            match = re.search(r"pid=(\d+)", out.stdout or "")
            if match:
                return int(match.group(1))
            out = subprocess.run(
                ["fuser", f"{int(port)}/tcp"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10)
            tokens = (out.stdout or "").strip().split()
            return int(tokens[0]) if tokens and tokens[0].isdigit() else None
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             f"(Get-NetTCPConnection -LocalPort {int(port)} -State Listen -ErrorAction SilentlyContinue "
             f"| Select-Object -First 1).OwningProcess"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20)
        t = (out.stdout or "").strip()
        return int(t) if t.isdigit() else None
    except Exception:
        return None


def kill_zone_processes(port: int) -> int:
    """杀掉所有监听该端口的 camera_service 进程。"""
    try:
        pids = set()
        if os.name != "nt":
            out = subprocess.run(["pgrep", "-f", f"camera_service.*--listen[ =]{int(port)}( |$)"],
                                 capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10)
            pids = {int(token) for token in (out.stdout or "").split() if token.strip().isdigit()}
        else:
            ps = (
                "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
                "Where-Object { $_.CommandLine -match 'camera_service' -and "
                "$_.CommandLine -match '--listen\\s+{p}(\\s|$)' } | "
                "ForEach-Object { $_.ProcessId }"
            ).format(p=int(port))
            out = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                                 capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
            for token in (out.stdout or "").split():
                if token.strip().isdigit():
                    pids.add(int(token))
        for pid in pids:
            if os.name == "nt":
                subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, timeout=15)
            else:
                subprocess.run(["kill", "-9", str(pid)], capture_output=True, timeout=10)
        if pids:
            time.sleep(1.0)
        return len(pids)
    except Exception:
        return 0


def start_zone_service(port: int, video_path: str):
    args = [sys.executable, os.path.join(str(BASE_DIR), "camera_service.py"),
            "--source", "video", "--video", video_path, "--listen", str(port)]
    log_path = os.path.join(str(BASE_DIR), f"_cam_{port}.log")
    # 使用 with 打开日志文件：Popen 会继承句柄，父进程立即关闭避免 Windows 文件锁泄漏
    with open(log_path, "a", encoding="utf-8") as log_handle:
        kw = {"cwd": str(BASE_DIR), "stdout": log_handle, "stderr": subprocess.STDOUT}
        if os.name == "nt":
            kw["creationflags"] = 0x08000000
        return subprocess.Popen(args, **kw)


def wait_port_health(port: int, timeout: float = 12.0) -> bool:
    import urllib.request as _u
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with _u.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as r:
                if r.status == 200:
                    return True
        except Exception:
            time.sleep(0.4)
    return False


def restore_zone_services(videos_dir: str) -> None:
    zones = load_zone_map()
    for zone, port in ZONE_PORTS.items():
        name = zones.get(zone)
        if not name:
            continue
        fp = os.path.join(videos_dir, os.path.basename(name))
        if not os.path.isfile(fp):
            print(f"[视频] {ZONE_NAMES[zone]} 之前指派的视频 {name} 不存在，跳过自动恢复")
            continue
        if pid_on_port(port) is not None:
            continue
        try:
            start_zone_service(port, fp)
            if wait_port_health(port):
                print(f"[视频] {ZONE_NAMES[zone]} 已自动恢复视频 {name}（端口 {port}）")
            else:
                print(f"[警告] {ZONE_NAMES[zone]} 分区视频 {name} 启动超时")
        except Exception as exc:
            print(f"[警告] {ZONE_NAMES[zone]} 分区视频启动失败：{exc}")


# ------------------------------------------------ 旧版常量（从默认 YAML 配置派生，保持兼容）
_DEFAULT_CFG = load_config()
SENSOR_INFO = {
    s["code"]: (s["name"], s["unit"], s["range"][0], s["range"][1])
    for _, s in iter_sensors(_DEFAULT_CFG)
}
NODE_SENSORS = {n["sn"]: [s["code"] for s in n.get("sensors", [])] for n in _DEFAULT_CFG["nodes"]}
NODE_NAMES = {n["sn"]: n["name"] for n in _DEFAULT_CFG["nodes"]}
COMMAND_NODE = _DEFAULT_CFG["gateway"].get("command_node") or "N-01"
FARM_ID = _DEFAULT_CFG["farm_id"]
NODE_META = {n["sn"]: {"battery": n.get("battery", 90), "rssi": n.get("rssi", -55)}
             for n in _DEFAULT_CFG["nodes"]}
PROFILES = {}
for _, _sensor in iter_sensors(_DEFAULT_CFG):
    _p = _sensor.get("physics") or {}
    _base = _p.get("base", _p.get("mean", _p.get("initial", _p.get("max", 0))))
    _amp = _p.get("amplitude", _p.get("amplitude_max", 0))
    PROFILES[_sensor["code"]] = (_base, _amp, _p.get("period", 6 * 3600))

_DEFAULT_PHYSICS = PhysicsModel(_DEFAULT_CFG, random.Random(20261217))


def now_dt() -> datetime:
    return datetime.now(TZ).replace(tzinfo=None)


def auto_value(code: str, moment: datetime) -> float:
    """兼容旧接口：按默认配置物理模型返回指定时刻数值（无噪声）。"""
    for _, sensor in iter_sensors(_DEFAULT_CFG):
        if sensor["code"] == code:
            epoch = moment.replace(tzinfo=TZ).timestamp() if moment.tzinfo is None else moment.timestamp()
            return _DEFAULT_PHYSICS.preview(sensor, moment.replace(tzinfo=None), epoch)
    return 0.0


# ------------------------------------------------ 旧版 HTTP 辅助（保持兼容）
def post_json(state: SimState, path: str, payload: dict):
    result = state.transport.send(path, payload)
    if not result.ok:
        state.last_error = result.error or "上报失败"
        print(f"[HTTP] POST {path} 失败 {state.last_error}")
        return None
    return result.body


def get_json(state: SimState, path: str):
    result = state.transport.get(path)
    if not result.ok:
        print(f"[HTTP] GET {path} 异常: {result.error}")
        return None
    return result.body


def send_heartbeat(state: SimState) -> bool:
    ok = True
    for sn in state.active_node_sns:
        node = state.node_by_sn.get(sn)
        if not node or state.faults.node_offline(sn):
            continue
        payload = {"node_sn": sn, "battery": int(node.get("battery", 0)),
                   "rssi": int(node.get("rssi", 0))}
        if post_json(state, "/api/devices/heartbeat", payload) is None:
            ok = False
    return ok


def send_telemetry_snapshot(state: SimState, moment: datetime, seq: int, report: bool = True) -> bool:
    ok = True
    ts = ts_str(moment)
    now_ts = moment.replace(tzinfo=TZ).timestamp()
    for sn in state.active_node_sns:
        node = state.node_by_sn.get(sn)
        if not node or state.faults.node_offline(sn):
            continue
        measurements = []
        for sensor in node.get("sensors", []):
            value = state._sample_value(node, sensor, now_ts, noisy=True)
            measurements.append({"sensor_code": sensor["code"], "value": value,
                                 "ts": ts, "quality": 0})
        payload = {"node_sn": sn, "farm_id": state.farm_id, "seq": seq,
                   "measurements": measurements}
        if post_json(state, "/api/telemetry/batch", payload) is None:
            ok = False
        else:
            state.record_upload({m["sensor_code"]: m["value"] for m in measurements})
    if report:
        with state.lock:
            state.last_report_ok = ok
            state.last_report_ts = ts_str(state.clock.dt_at(state.clock.now()))
            if ok:
                state.last_error = ""
    return ok


def poll_commands(state: SimState):
    state._poll_commands(state.clock.now())


def refresh_cameras(state: SimState) -> None:
    """从平台 /api/cameras 拉取统一摄像头列表与在线状态（不区分农园）。"""
    state.cameras_fetched_at = time.time()
    payload = None
    try:
        req = urllib.request.Request(state.url.rstrip("/") + "/api/cameras",
                                     headers={"User-Agent": "MicroFarmSim/2.0"})
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            body = resp.read().decode("utf-8", "replace")
            parsed = json.loads(body) if body else {}
            if parsed.get("code", 0) == 0:
                payload = parsed
    except Exception:
        payload = None
    with state.lock:
        if payload is not None:
            state.cameras = payload.get("data") or []
            state.cameras_error = ""
        else:
            state.cameras_error = "获取摄像头状态失败（平台未连通或无响应）"


def camera_poll_loop(state: SimState) -> None:
    while True:
        if state.paused:
            time.sleep(0.5)
            continue
        refresh_cameras(state)
        end = time.time() + 10
        while time.time() < end and not state.paused:
            time.sleep(0.25)


# ------------------------------------------------ 本地控制面板 HTTP 服务


class PanelHandler(BaseHTTPRequestHandler):
    state: SimState = None  # type: ignore
    video_manager: camera_service.VideoManager | None = None
    videos_dir: str = ""
    video_hub_enabled: bool = False
    video_port: int = USB_VIDEO_PORT
    video_hub_port: int = VIDEO_HUB_PORT
    timeout = 60.0

    def log_message(self, fmt, *args):
        return

    def _send(self, status: int, body: bytes, content_type: str = "application/json; charset=utf-8"):
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "SAMEORIGIN")
            self.send_header("Referrer-Policy", "same-origin")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, payload: dict, status: int = 200):
        self._send(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"))

    def _origin_allowed(self) -> bool:
        origin = (self.headers.get("Origin") or "").strip()
        if origin:
            host = (urlparse(origin).hostname or "").lower()
            if host not in ("127.0.0.1", "localhost", "::1"):
                return False
        sec_fetch_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if sec_fetch_site in ("cross-site", "same-site"):
            return False
        return True

    def _read_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ValueError("Content-Length 无效")
        if length < 0:
            raise ValueError("Content-Length 无效")
        if length > PANEL_MAX_BODY_BYTES:
            raise BodyTooLarge()
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise ValueError("请求体不是合法 JSON") from exc
        if not isinstance(data, dict):
            raise ValueError("请求体必须是 JSON 对象")
        return data

    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            try:
                html = PANEL_HTML.read_text(encoding="utf-8")
            except OSError:
                traceback.print_exc()
                self._send(500, "面板页面加载失败，请检查 simulator_panel.html".encode("utf-8"),
                           "text/plain; charset=utf-8")
                return
            self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
            return
        if path == "/api/state":
            self._json({"ok": True, "data": self.state.snapshot()})
            return
        if path == "/api/faults":
            self._json({"ok": True, "data": self.state.faults.snapshot(self.state.clock.now())})
            return
        if path == "/api/scenarios":
            self._json({"ok": True, "data": list_scenarios(self.state.config)})
            return
        if path == "/api/protocols":
            snap = self.state.snapshot()
            self._json({"ok": True, "data": {
                "protocol_metrics": snap.get("protocol_metrics", {}),
                "device_registry": snap.get("device_registry", []),
                "link_scheduled": snap.get("link_scheduled", 0),
            }})
            return
        if path == "/api/registry":
            self._json({"ok": True, "data": self.state.snapshot().get("device_registry", [])})
            return
        if path == "/api/video/state":
            if self.video_manager is None:
                self._json({"ok": True, "data": {"status": "idle", "error": "视频服务未启动"}})
            else:
                self._json({"ok": True, "data": self.video_manager.state()})
            return
        if path == "/api/video/list":
            files = []
            try:
                for f in sorted(os.listdir(self.videos_dir)):
                    if f.startswith("."):
                        continue
                    if os.path.splitext(f)[1].lower() not in camera_service.VIDEO_EXTS:
                        continue
                    fp = os.path.join(self.videos_dir, f)
                    files.append({"name": f, "size": os.path.getsize(fp)})
            except OSError:
                pass
            self._json({"ok": True, "files": files})
            return
        if path == "/api/video/zones":
            self._json({
                "ok": True,
                "zones": load_zone_map(),
                "ports": ZONE_PORTS,
                "names": ZONE_NAMES,
                "usb_port": int(self.video_port),
                "hub_port": int(self.video_hub_port),
                "hub_enabled": bool(self.video_hub_enabled),
                "mode": "hub" if self.video_hub_enabled else "legacy",
            })
            return
        if path == "/api/video/frame":
            jpg = self.video_manager.snapshot() if self.video_manager else None
            if jpg is None:
                self._json({"ok": False, "message": "暂无可用视频帧"}, 404)
                return
            self._send(200, jpg, "image/jpeg")
            return
        self._json({"ok": False, "message": "Not Found"}, 404)

    def _upload_video(self):
        if self.video_manager is None:
            self._json({"ok": False, "message": "视频服务未启动（请加 --video-hub 启用 8210 视频中枢，或去掉 --no-video）"}, 400)
            return
        qs = parse_qs(urlparse(self.path).query)
        raw_name = (qs.get("name") or ["video.mp4"])[0]
        name = os.path.basename(raw_name.replace("\\", "/"))
        name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip() or "video.mp4"
        ext = os.path.splitext(name)[1].lower()
        if ext not in camera_service.VIDEO_EXTS:
            self._json({"ok": False, "message": "仅支持视频文件：" + " / ".join(camera_service.VIDEO_EXTS)}, 400)
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            self._json({"ok": False, "message": "上传内容为空"}, 400)
            return
        if length > PANEL_UPLOAD_MAX_BYTES:
            self._json({"ok": False, "message": "视频文件不能超过 500MB"}, 413)
            return
        os.makedirs(self.videos_dir, exist_ok=True)
        tmp_path = os.path.join(self.videos_dir, f".uploading-{uuid.uuid4().hex[:12]}.tmp")
        remaining = length
        try:
            with open(tmp_path, "wb") as out:
                while remaining > 0:
                    chunk = self.rfile.read(min(1024 * 1024, remaining))
                    if not chunk:
                        break
                    out.write(chunk)
                    remaining -= len(chunk)
            if remaining > 0:
                raise OSError("上传中断")
            target = os.path.join(self.videos_dir, name)
            os.replace(tmp_path, target)
        except OSError:
            traceback.print_exc()
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except OSError:
                pass
            self._json({"ok": False, "message": "上传失败或中断，请重试"}, 400)
            return
        ok, message = self.video_manager.load(target, name, length)
        self._json({"ok": ok, "message": "上传成功，" + message if ok else message,
                    "data": self.video_manager.state()}, 200 if ok else 400)

    def do_POST(self):
        if not self._origin_allowed():
            self._json({"ok": False, "message": "拒绝跨站请求"}, 403)
            return
        try:
            self._do_post()
        except BodyTooLarge:
            self._json({"ok": False, "message": "请求体过大（上限 1MB）"}, 413)
        except ValueError:
            self._json({"ok": False, "message": "请求参数不正确"}, 400)
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception:
            traceback.print_exc()
            self._json({"ok": False, "message": "服务器内部错误"}, 500)

    def _do_post(self):
        path = urlparse(self.path).path
        if path == "/api/video/upload":
            self._upload_video()
            return
        body = self._read_json()
        state = self.state
        if path == "/api/video/load":
            name = os.path.basename(str(body.get("name") or "").replace("\\", "/"))
            fp = os.path.join(self.videos_dir, name)
            if self.video_manager is None:
                self._json({"ok": False, "message": "视频服务未启动（请加 --video-hub 启用 8210 视频中枢）"}, 400)
                return
            if not name or name in (".", "..") or not os.path.exists(fp):
                self._json({"ok": False, "message": "找不到视频文件"}, 404)
                return
            ok, msg = self.video_manager.load(fp, name, os.path.getsize(fp))
            self._json({"ok": ok, "message": msg, "data": self.video_manager.state()},
                       200 if ok else 400)
            return
        if path == "/api/video/assign":
            name = os.path.basename(str(body.get("name") or "").replace("\\", "/"))
            zone = str(body.get("zone") or "main")
            fp = os.path.join(self.videos_dir, name)
            if not name or name in (".", "..") or not os.path.exists(fp):
                self._json({"ok": False, "message": "找不到视频文件"}, 404)
                return
            if zone == "main":
                if self.video_manager is None:
                    self._json({"ok": False, "message": "视频服务未启动（请加 --video-hub 启用 8210 视频中枢）"}, 400)
                    return
                ok, msg = self.video_manager.load(fp, name, os.path.getsize(fp))
                if self.video_hub_enabled:
                    target = f"全景（视频中枢 {self.video_hub_port}）"
                else:
                    target = f"全景（{self.video_port}）"
                self._json({"ok": ok, "message": f"{target}：已载入 {name}" if ok else msg,
                            "data": self.video_manager.state()}, 200 if ok else 400)
                return
            if zone not in ZONE_PORTS:
                self._json({"ok": False, "message": "未知分区"}, 400)
                return
            port = ZONE_PORTS[zone]
            with ZONE_LOCK:
                killed = kill_zone_processes(port)
                for _ in range(3):
                    old = pid_on_port(port)
                    if not old:
                        break
                    if os.name == "nt":
                        subprocess.run(["taskkill", "/F", "/PID", str(old)], capture_output=True, timeout=10)
                    else:
                        subprocess.run(["kill", "-9", str(old)], capture_output=True, timeout=10)
                    time.sleep(0.8)
                if killed:
                    time.sleep(0.5)
                try:
                    start_zone_service(port, fp)
                except Exception:
                    traceback.print_exc()
                    self._json({"ok": False, "message": "启动分区视频服务失败，请查看本地日志"}, 500)
                    return
                ok = wait_port_health(port)
            if ok:
                m = load_zone_map()
                m[zone] = name
                save_zone_map(m)
            self._json({"ok": ok,
                        "message": f"{ZONE_NAMES[zone]}：已切换视频 {name}" if ok else "视频服务启动超时，请查看日志",
                        "zones": load_zone_map()}, 200 if ok else 500)
            return
        if path == "/api/sensor":
            code = str(body.get("code") or "")
            mode = str(body.get("mode") or "auto")
            ok, message = state.set_sensor(code, mode, body.get("value"), body.get("expr") or "")
            self._json({"ok": ok, "message": message}, 200 if ok else 400)
            return
        if path == "/api/actuator":
            ok, message = state.set_actuator(str(body.get("mode") or "auto"))
            self._json({"ok": ok, "message": message}, 200 if ok else 400)
            return
        if path == "/api/script":
            ok, message = state.set_script(str(body.get("source") or ""))
            self._json({"ok": ok, "message": message}, 200 if ok else 400)
            return
        if path == "/api/reset":
            state.reset_all()
            self._json({"ok": True, "message": "已恢复全部为自动模型"})
            return
        if path == "/api/report-now":
            if state.paused or not state.running:
                self._json({"ok": False, "message": "已暂停所有输出，请先点击“恢复所有输出”"}, 409)
                return
            state.force_report_now()
            self._json({"ok": True, "message": "已触发立即上报"})
            return
        # ---------------- 新增控制面 ----------------
        if path in ("/api/control", "/api/control/start", "/api/control/pause",
                    "/api/control/resume", "/api/control/stop"):
            action = path.rsplit("/", 1)[-1] if path != "/api/control" else str(body.get("action") or "")
            ok, message = state.control(action)
            self._json({"ok": ok, "message": message, "data": state.snapshot()},
                       200 if ok else 400)
            return
        if path == "/api/params":
            applied = state.set_params(body)
            self._json({"ok": True, "message": "参数已更新", "data": applied})
            return
        if path == "/api/faults/inject":
            ftype = body.get("type") or body.get("fault_type")
            params = dict(body.get("params") or {})
            for key in ("delay_sec", "loss_rate", "duplicate_rate", "offset", "factor",
                        "value", "drift_per_sec", "rate", "offset_sec"):
                if key in body and key not in params:
                    params[key] = body[key]
            try:
                fault = state.inject_fault(
                    str(ftype), target=body.get("target"),
                    params=params, duration=body.get("duration"))
            except ValueError as exc:
                self._json({"ok": False, "message": str(exc)}, 400)
                return
            self._json({"ok": True, "message": f"已注入故障：{ftype}", "data": fault})
            return
        if path == "/api/faults/clear":
            all_faults = bool(body.get("all")) or not any(
                body.get(k) for k in ("fault_id", "type", "fault_type", "target"))
            removed = state.clear_faults(
                fault_type=body.get("type") or body.get("fault_type"),
                fault_id=body.get("fault_id"), all_faults=all_faults)
            self._json({"ok": True, "message": f"已清除 {removed} 个故障",
                        "data": {"removed": removed}})
            return
        if path == "/api/scenario/start":
            name = str(body.get("name") or "")
            ok, message, _sc = state.start_scenario(name, body.get("speed"))
            self._json({"ok": ok, "message": message,
                        "data": state.scenario.state(state.clock.now())}, 200 if ok else 404)
            return
        if path == "/api/scenario/stop":
            ok, message = state.stop_scenario()
            self._json({"ok": ok, "message": message,
                        "data": state.scenario.state(state.clock.now())})
            return
        self._json({"ok": False, "message": "Not Found"}, 404)


def start_panel(state: SimState, port: int,
                video_manager: camera_service.VideoManager | None = None,
                videos_dir: str = "", *,
                video_hub_enabled: bool = False,
                video_port: int = USB_VIDEO_PORT,
                video_hub_port: int = VIDEO_HUB_PORT) -> ThreadingHTTPServer:
    handler = type("BoundPanelHandler", (PanelHandler,), {
        "state": state, "video_manager": video_manager, "videos_dir": videos_dir,
        "video_hub_enabled": bool(video_hub_enabled),
        "video_port": int(video_port),
        "video_hub_port": int(video_hub_port),
    })
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, name="sim-panel", daemon=True)
    thread.start()
    threading.Thread(target=camera_poll_loop, args=(state,), name="sim-cameras", daemon=True).start()
    return server


def start_video_server(manager: camera_service.VideoManager | None, port: int,
                       host: str = "127.0.0.1", *,
                       label: str = "本地视频服务",
                       port_flag: str = "--video-port",
                       thread_name: str = "sim-video") -> ThreadingHTTPServer | None:
    if manager is None:
        return None
    try:
        handler = camera_service.make_video_handler(manager)
        camera_service.start_pause_watcher(manager)
        server = ThreadingHTTPServer((host, port), handler)
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, name=thread_name, daemon=True)
        thread.start()
        return server
    except OSError as exc:
        print(f"[警告] {label}端口 {port} 启动失败：{exc}")
        print(f"[提示] 可用 {port_flag} 指定其他端口，或先运行 python simulator/preflight.py 检查端口占用")
        return None


def start_video_hub(manager: camera_service.VideoManager | None, port: int = VIDEO_HUB_PORT,
                    host: str = VIDEO_HUB_HOST) -> ThreadingHTTPServer | None:
    """视频中枢（指派/上传画面）：默认 8210，不触碰 USB 直播 8200。"""
    return start_video_server(
        manager, port, host=host,
        label="视频中枢（指派画面）", port_flag="--video-hub-port", thread_name="sim-video-hub")


def backfill(state: SimState, minutes: int) -> None:
    if minutes <= 0:
        return
    print(f"[回填] 生成最近 {minutes} 分钟历史数据（+8 时区，与服务器时间一致）...")
    current = state.clock.now_dt().replace(second=0, microsecond=0)
    for offset in range(minutes, 0, -1):
        moment = current - timedelta(minutes=offset)
        send_telemetry_snapshot(state, moment, seq=offset, report=False)
        if offset % 10 == 0:
            print(f"[回填] 剩余 {offset} 分钟")
    print("[回填] 完成")


# ------------------------------------------------ 主流程


def run(args) -> None:
    url = (args.url or "http://127.0.0.1:5001").rstrip("/")
    if args.role:
        args.role = str(args.role).lower()
    state = SimState(
        url=url, interval=args.interval, heartbeat=args.heartbeat,
        command_interval=args.command_interval,
        config=load_config(args.config),
        role=args.role, node_sn=args.node,
        seed=args.seed, speed=args.speed,
    )
    state.url = url
    # 同步暂停标志：本进程与 8201~8203 分区视频子进程共用同一标志文件
    state.pause_flag_path = camera_service.PAUSE_FILE
    camera_service.set_output_paused(False)
    print("=" * 60)
    print(f"Computer微农园 配置驱动模拟器 -> {url}")
    print(f"角色: {state.role}；节点: {', '.join(state.active_node_sns)}；"
          f"执行器节点: {state.command_node}")
    print(f"种子: {state.seed}；虚拟时钟倍速: {state.clock.speed()}x；"
          f"上报周期: {state.interval}s；传输: {state.transport.name}")
    print("=" * 60)
    panel_server = None
    video_server = None
    video_manager = None
    hub_mode = bool(getattr(args, "video_hub", False))
    hub_port = int(getattr(args, "video_hub_port", VIDEO_HUB_PORT) or VIDEO_HUB_PORT)
    hub_host = str(getattr(args, "video_hub_host", VIDEO_HUB_HOST) or VIDEO_HUB_HOST)
    need_video_manager = (not args.once) and (hub_mode or not args.no_video)
    if need_video_manager:
        video_manager = camera_service.VideoManager(fps=args.video_fps, width=args.video_width)
        if hub_mode:
            # 双路视频：USB 直播固定由外部服务占 8200（不绑定、不探测、不杀进程），
            # 模拟器只在 8210 启动视频中枢，用于上传/载入/指派画面。
            video_server = start_video_hub(video_manager, hub_port, host=hub_host)
            if video_server:
                print(f"[视频] 视频中枢（指派画面）：http://{hub_host}:{hub_port}/stream?c=1"
                      f"（USB 直播 8200 由外部服务提供，模拟器不占用）")
        else:
            video_server = start_video_server(video_manager, args.video_port)
            if video_server:
                print(f"[视频] 本地视频摄像头服务：http://127.0.0.1:{args.video_port}/stream"
                      f"（供本机调试或 VM 边缘推流拉取）")
        latest = camera_service.find_latest_video(args.videos_dir)
        if latest:
            ok, msg = video_manager.load(latest, os.path.basename(latest), os.path.getsize(latest))
            print(f"[视频] 启动自动解码 {os.path.basename(latest)}：{msg}")
        else:
            print(f"[视频] 尚未上传视频（{args.videos_dir} 为空），请在面板中拖拽上传视频")
        restore_zone_services(args.videos_dir)
    if not args.once and not args.no_panel:
        try:
            panel_server = start_panel(
                state, args.panel_port, video_manager, args.videos_dir,
                video_hub_enabled=hub_mode, video_port=args.video_port,
                video_hub_port=hub_port)
            print(f"[面板] 本地操作页面：http://127.0.0.1:{args.panel_port}")
            if hub_mode:
                print(f"[面板] 视频中枢模式：USB 直播 {args.video_port}（外部） / "
                      f"指派画面 {hub_port}（模拟器视频中枢）")
        except OSError as exc:
            print(f"[警告] 面板端口 {args.panel_port} 启动失败：{exc}")
            print(f"[提示] 可改用其他端口启动，例如 --panel-port {args.panel_port + 1}；"
                  f"或先运行 python simulator/preflight.py 检查端口占用")

    if args.no_backfill:
        args.backfill = 0
    backfill(state, args.backfill)
    if args.scenario:
        ok, msg, _sc = state.start_scenario(args.scenario)
        print(f"[场景] {msg}")
    if args.once:
        ok = state.run_once()
        print(f"[完成] --once 单轮上报结束：{'成功' if ok else '失败'}")
        if panel_server:
            panel_server.shutdown()
        if video_server:
            video_server.shutdown()
        return

    state.tick()
    print("[运行中] 保持本窗口开启，Ctrl-C 停止")
    try:
        while True:
            state.tick()
            time.sleep(0.1)
    except KeyboardInterrupt:
        print("\n[停止] 模拟器已退出")
    finally:
        if panel_server:
            panel_server.shutdown()
        if video_server:
            video_server.shutdown()
        camera_service.set_output_paused(False)
        state.close()


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")  # Windows 旧控制台编码兜底
        except Exception:
            pass
    parser = argparse.ArgumentParser(description="Computer微农园 配置驱动模拟器（带本地控制面板）")
    parser.add_argument("--config", default=None, help="YAML 配置文件路径（默认 simulator/config.yaml）")
    parser.add_argument("--url", default="http://127.0.0.1:5001", help="平台地址")
    parser.add_argument("--role", choices=["device", "gateway"], default=None, help="运行角色")
    parser.add_argument("--node", default=None, help="device 模式模拟的节点编号")
    parser.add_argument("--interval", type=float, default=None, help="遥测上报周期（秒，覆盖配置）")
    parser.add_argument("--heartbeat", type=float, default=None, help="心跳周期（秒）")
    parser.add_argument("--command-interval", type=float, default=None, help="指令轮询周期（秒）")
    parser.add_argument("--speed", type=float, default=None, help="虚拟时钟倍速")
    parser.add_argument("--seed", type=int, default=None, help="随机种子（固定可复现）")
    parser.add_argument("--scenario", default=None, help="启动后自动回放的场景名")
    parser.add_argument("--backfill", type=int, default=0, help="启动时回填历史分钟数，0 关闭")
    parser.add_argument("--no-backfill", action="store_true", help="不回填历史")
    parser.add_argument("--once", action="store_true", help="只发一轮心跳+遥测后退出（联调用）")
    parser.add_argument("--panel-port", type=int, default=8300, help="本地控制面板端口")
    parser.add_argument("--no-panel", action="store_true", help="不启动本地控制面板")
    parser.add_argument("--video-port", type=int, default=USB_VIDEO_PORT,
                        help="USB 直播/旧版本地视频服务端口（默认 8200，云端 cam/cam1）")
    parser.add_argument("--video-hub", action="store_true",
                        help="启用 8210 视频中枢（上传/指派画面，云端 cam/cam2）；不占用 8200，可配合 --no-video")
    parser.add_argument("--video-hub-port", type=int, default=VIDEO_HUB_PORT,
                        help="视频中枢端口（默认 8210）")
    parser.add_argument("--video-hub-host", default=VIDEO_HUB_HOST,
                        help="视频中枢监听地址（默认 0.0.0.0，供同一热点 VM 拉流）")
    parser.add_argument("--video-fps", type=float, default=5.0, help="视频解码输出帧率")
    parser.add_argument("--video-width", type=int, default=640, help="视频处理宽度")
    parser.add_argument("--videos-dir", default=str(BASE_DIR / "videos"), help="本地视频目录（拖拽上传保存位置）")
    parser.add_argument("--no-video", action="store_true",
                        help="不启动 8200 视频服务；与 --video-hub 同用时仍启用 8210 指派画面中枢")
    parser.add_argument("--self-test", action="store_true",
                        help="运行本地一键自检（等价于 python simulator/preflight.py）")
    args = parser.parse_args()
    if args.self_test:
        import preflight
        sys.exit(preflight.run_cli(["--config", args.config or str(BASE_DIR / "config.yaml"),
                                    "--url", args.url,
                                    "--panel-port", str(args.panel_port),
                                    "--video-port", str(args.video_port)]))
    try:
        run(args)
    except KeyboardInterrupt:
        raise
    except Exception as exc:
        print(f"\n[启动失败] {exc.__class__.__name__}: {exc}")
        print("[提示] 请检查配置文件路径/格式、端口占用与依赖；"
              "可运行 python simulator/preflight.py 逐项检查。")
        sys.exit(2)


if __name__ == "__main__":
    main()
