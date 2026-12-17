# -*- coding: utf-8 -*-
"""Computer微农园 · 电脑端模拟节点 + 本地控制面板

特点：
- 与 ESP32 固件完全相同的 HTTP 协议：主动心跳、批量遥测、轮询灌溉指令并回执
- 内置本地操作页面（默认 http://127.0.0.1:8300），可实时：
  * 展示全部传感器（当前已上报值 + 实时预览）、执行器（灌溉继电器）与摄像头（平台真实状态）
  * 点击任意传感器数值，改为固定值或自定义函数表达式（变量 t = 开始后的秒数）
  * 导入/粘贴一份默认变化函数脚本（def value(t, code)），对未单独设置的传感器兜底
  * 执行器可切换 自动（跟随平台灌溉指令）/ 手动开 / 手动关
  * 一键立即上报、全部恢复自动模型
- 启动时可用 --backfill 回填最近 N 分钟历史

用法（电脑上运行，建议用项目 Python 环境）：
    python tools/computer_simulator.py --url http://127.0.0.1:5001
    python tools/computer_simulator.py --url http://127.0.0.1:5099 --once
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
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import camera_service

BASE_DIR = Path(__file__).resolve().parent
ZONE_PORTS = {"a": 8201, "b": 8202, "c": 8203}
ZONE_LOCK = threading.Lock()
ZONE_NAMES = {"a": "A区种植区", "b": "B区种植区", "c": "温室育苗区"}
ZONE_FILE = os.path.join(str(BASE_DIR), "zone_videos.json")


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
                capture_output=True, text=True, timeout=10)
            match = re.search(r"pid=(\d+)", out.stdout or "")
            if match:
                return int(match.group(1))
            out = subprocess.run(
                ["fuser", f"{int(port)}/tcp"],
                capture_output=True, text=True, timeout=10)
            tokens = (out.stdout or "").strip().split()
            return int(tokens[0]) if tokens and tokens[0].isdigit() else None
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             f"(Get-NetTCPConnection -LocalPort {int(port)} -State Listen -ErrorAction SilentlyContinue "
             f"| Select-Object -First 1).OwningProcess"],
            capture_output=True, text=True, timeout=20)
        t = (out.stdout or "").strip()
        return int(t) if t.isdigit() else None
    except Exception:
        return None


def kill_zone_processes(port: int) -> int:
    """杀掉所有监听该端口的 camera_service 进程。

    Windows 的 SO_REUSEADDR 允许多个进程同时绑定同一端口，
    只杀 Get-NetTCPConnection 返回的那一个 PID 会留下孤儿进程，
    导致"指派不生效"。这里按命令行匹配把所有旧实例都清掉。
    """
    try:
        pids = set()
        if os.name != "nt":
            out = subprocess.run(["pgrep", "-f", f"camera_service.*--listen[ =]{int(port)}( |$)"],
                                 capture_output=True, text=True, timeout=10)
            pids = {int(token) for token in (out.stdout or "").split() if token.strip().isdigit()}
        else:
            ps = (
                "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
                "Where-Object { $_.CommandLine -match 'camera_service' -and "
                "$_.CommandLine -match '--listen\\s+{p}(\\s|$)' } | "
                "ForEach-Object { $_.ProcessId }"
            ).format(p=int(port))
            out = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                                 capture_output=True, text=True, timeout=30)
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
    kw = {"cwd": str(BASE_DIR), "stdout": open(os.path.join(str(BASE_DIR), f"_cam_{port}.log"),
                                               "a", encoding="utf-8"), "stderr": subprocess.STDOUT}
    if os.name == "nt":
        kw["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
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
    """启动时按 zone_videos.json 自动恢复 A/B/温室 分区视频服务，避免重启后分区摄像头离线。"""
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
PANEL_HTML = BASE_DIR / "simulator_panel.html"

# ------------------------------------------------ 节点与传感器映射（对应 Farm 1 初始化数据）
FARM_ID = 1
NODE_SENSORS = {
    "N-01": ["S-01", "S-02", "S-03", "S-09", "S-10", "S-11", "S-12"],
    "N-02": ["S-04", "S-05", "S-07", "S-08", "S-13", "S-14"],
    "N-03": ["S-06"],
}
NODE_NAMES = {"N-01": "土壤监测节点 N-01", "N-02": "气象监测节点 N-02", "N-03": "光照监测节点 N-03"}
COMMAND_NODE = "N-01"

# 传感器静态信息：名称、单位、量程（与数据库一致）
SENSOR_INFO = {
    "S-01": ("土壤温度", "℃", 5.0, 40.0),
    "S-02": ("土壤湿度", "%", 0.0, 100.0),
    "S-03": ("土壤 pH", "pH", 3.0, 10.0),
    "S-04": ("空气温度", "℃", -10.0, 50.0),
    "S-05": ("空气湿度", "%", 0.0, 100.0),
    "S-06": ("光照强度", "lux", 0.0, 100000.0),
    "S-07": ("风速", "m/s", 0.0, 20.0),
    "S-08": ("风向", "°", 0.0, 360.0),
    "S-09": ("土壤 EC", "mg/kg", 0.0, 200.0),
    "S-10": ("土壤氮", "mg/kg", 0.0, 60.0),
    "S-11": ("土壤磷", "mg/kg", 0.0, 220.0),
    "S-12": ("土壤钾", "mg/kg", 0.0, 6.0),
    "S-13": ("降雨量", "mm", 0.0, 80.0),
    "S-14": ("小时降雨", "mm", 0.0, 80.0),
}
# 自动模型的数值曲线参数：基准值、摆幅、周期(秒)
PROFILES = {
    "S-01": (22.0, 2.2, 6 * 3600),
    "S-02": (56.0, 9.0, 5 * 3600),
    "S-03": (6.6, 0.35, 8 * 3600),
    "S-04": (23.5, 3.0, 6 * 3600),
    "S-05": (62.0, 10.0, 5 * 3600),
    "S-06": (33000.0, 9000.0, 4 * 3600),
    "S-07": (4.4, 1.3, 2 * 3600),
    "S-08": (150.0, 55.0, 3 * 3600),
    "S-09": (108.0, 14.0, 7 * 3600),
    "S-10": (26.0, 3.2, 7 * 3600),
    "S-11": (146.0, 14.0, 7 * 3600),
    "S-12": (1.9, 0.35, 7 * 3600),
    "S-13": (18.0, 9.0, 3 * 3600),
    "S-14": (12.0, 8.0, 4 * 3600),
}
NODE_META = {
    "N-01": {"battery": 96, "rssi": -52},
    "N-02": {"battery": 92, "rssi": -48},
    "N-03": {"battery": 88, "rssi": -60},
}
TZ = timezone(timedelta(hours=8))
HTTP_TIMEOUT = 8.0

# 函数表达式可用的数学函数（供 eval 使用）
EXPR_GLOBALS = {
    "sin": math.sin, "cos": math.cos, "tan": math.tan,
    "asin": math.asin, "acos": math.acos, "atan": math.atan,
    "sqrt": math.sqrt, "exp": math.exp, "log": math.log,
    "floor": math.floor, "ceil": math.ceil, "abs": abs,
    "min": min, "max": max, "round": round, "pow": pow,
    "pi": math.pi, "e": math.e, "random": random.random,
    "uniform": random.uniform,
}


def ts_str(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def now_dt() -> datetime:
    return datetime.now(TZ).replace(tzinfo=None)


def auto_value(code: str, moment: datetime) -> float:
    base, amp, period = PROFILES[code]
    _, _, lo, hi = SENSOR_INFO[code]
    t = moment.replace(tzinfo=TZ).timestamp()
    phase = (sum(ord(ch) for ch in code) % 360) * math.pi / 180.0
    wave = (math.sin(2 * math.pi * t / period + phase)
            + 0.35 * math.sin(4 * math.pi * t / period + phase * 1.7))
    jitter = random.uniform(-amp * 0.05, amp * 0.05)
    value = base + amp * 0.62 * wave + jitter
    margin = (hi - lo) * 0.03
    value = max(lo + margin, min(hi - margin, value))
    return round(value, 2)


# ---------------------------------------------------------------- 模拟状态


class SimState:
    """全局模拟状态：保存手动覆盖、函数脚本、最近上报结果，供 HTTP 循环与本地面板共享。"""

    def __init__(self, url: str, interval: int, heartbeat: int, command_interval: int):
        self.lock = threading.RLock()
        self.url = url
        self.interval = interval
        self.heartbeat_interval = heartbeat
        self.command_interval = command_interval
        self.started_at = time.time()
        self.overrides: dict[str, dict] = {}   # code -> {"mode": "fixed"|"formula", ...}
        self.script_source = ""
        self.script_func = None
        self.script_error = ""
        self.last_report_ts = ""
        self.last_report_ok: bool | None = None
        self.last_error = ""
        self.seq = 0
        self.report_event = threading.Event()
        self.force_heartbeat = threading.Event()
        # 每个传感器最近一次成功上报到服务器的数值（面板主数字）
        self.last_uploaded: dict[str, float] = {}
        # 执行器：auto=跟随平台灌溉指令，on/off=手动强制
        self.actuator_mode = "auto"
        self.active_task: dict | None = None
        # 摄像头：平台 /api/cameras 返回的真实状态
        self.cameras: list[dict] = []
        self.cameras_error = ""
        self.cameras_fetched_at = 0.0

    def elapsed(self) -> float:
        return max(0.0, time.time() - self.started_at)

    def record_upload(self, values: dict[str, float]) -> None:
        with self.lock:
            self.last_uploaded.update(values)

    def set_actuator(self, mode: str) -> tuple[bool, str]:
        if mode not in ("auto", "on", "off"):
            return False, "未知执行器模式"
        with self.lock:
            self.actuator_mode = mode
        return True, {"auto": "执行器已恢复自动（跟随平台灌溉指令）",
                      "on": "执行器已手动吸合（开）",
                      "off": "执行器已手动断开（关）"}[mode]

    def relay_on(self) -> bool:
        """当前继电器状态：手动模式优先，自动模式跟随平台灌溉任务。"""
        with self.lock:
            mode = self.actuator_mode
            task = self.active_task
        if mode == "on":
            return True
        if mode == "off":
            return False
        return bool(task and time.time() < task["until"])

    # ---------- 数值计算 ----------
    def compute(self, code: str, moment: datetime) -> tuple[float, str, str]:
        """返回 (数值, 来源: auto/fixed/formula/script, 错误信息)。"""
        with self.lock:
            override = dict(self.overrides[code]) if code in self.overrides else None
            script_func = self.script_func
            script_error = self.script_error
        error = ""
        value = None
        source = "auto"
        if override:
            if override["mode"] == "fixed":
                value, source = override["value"], "fixed"
            elif override["mode"] == "formula":
                try:
                    compiled = override.get("_compiled")
                    if compiled is None:
                        compiled = compile(override["expr"], "<公式>", "eval")
                        with self.lock:
                            if code in self.overrides:
                                self.overrides[code]["_compiled"] = compiled
                    env = dict(EXPR_GLOBALS)
                    env["t"] = self.elapsed()
                    result = eval(compiled, {"__builtins__": {}}, env)  # noqa: S307 本地工具，表达式由用户输入
                    value = float(result)
                    source = "formula"
                except Exception as exc:
                    error = f"公式计算失败：{exc}"
                    value = None
        if value is None and script_func is not None:
            try:
                result = script_func(self.elapsed(), code)
                if result is not None:
                    value = float(result)
                    source = "script"
                elif script_error:
                    error = error or script_error
            except Exception as exc:
                error = f"函数脚本执行失败：{exc}"
        if value is None:
            value = auto_value(code, moment)
            source = "auto"
        return round(float(value), 2), source, error

    # ---------- 面板配置操作 ----------
    def set_sensor(self, code: str, mode: str, value=None, expr: str = "") -> tuple[bool, str]:
        if code not in SENSOR_INFO:
            return False, "未知传感器编号"
        if mode == "auto":
            with self.lock:
                self.overrides.pop(code, None)
            return True, "已恢复自动模型"
        if mode == "fixed":
            try:
                number = float(value)
            except (TypeError, ValueError):
                return False, "固定值必须是数字"
            if not math.isfinite(number):
                return False, "固定值必须是有限数字"
            with self.lock:
                self.overrides[code] = {"mode": "fixed", "value": number}
            return True, "已设为固定值"
        if mode == "formula":
            expr = (expr or "").strip()
            if not expr:
                return False, "函数表达式不能为空"
            try:
                compiled = compile(expr, "<公式>", "eval")
                env = dict(EXPR_GLOBALS)
                env["t"] = 0.0
                sample = eval(compiled, {"__builtins__": {}}, env)  # noqa: S307
                float(sample)
            except Exception as exc:
                return False, f"表达式无效：{exc}"
            with self.lock:
                self.overrides[code] = {"mode": "formula", "expr": expr, "_compiled": compiled}
            return True, "已设为函数表达式"
        return False, "未知模式"

    def set_script(self, source: str) -> tuple[bool, str]:
        source = (source or "").strip()
        if not source:
            with self.lock:
                self.script_source = ""
                self.script_func = None
                self.script_error = ""
            return True, "已清除自定义函数脚本"
        namespace: dict = {"math": math, "random": random}
        try:
            exec(compile(source, "<自定义函数>", "exec"), namespace)  # noqa: S102 用户本地脚本
        except Exception as exc:
            return False, f"脚本语法错误：{exc}"
        func = namespace.get("value")
        if not callable(func):
            return False, "脚本必须定义函数 value(t, code)"
        try:
            func(0.0, "S-04")
        except Exception as exc:
            return False, f"函数示例调用失败：{exc}"
        with self.lock:
            self.script_source = source
            self.script_func = func
            self.script_error = ""
        return True, "自定义函数已生效"

    def reset_all(self) -> None:
        with self.lock:
            self.overrides.clear()
            self.script_source = ""
            self.script_func = None
            self.script_error = ""
            self.actuator_mode = "auto"

    def snapshot(self) -> dict:
        moment = now_dt()
        with self.lock:
            script_active = self.script_func is not None
            script_source = self.script_source
            script_error = self.script_error
            overrides = {k: dict(v) for k, v in self.overrides.items()}
            last_ts = self.last_report_ts
            last_ok = self.last_report_ok
            last_error = self.last_error
            seq = self.seq
            last_uploaded = dict(self.last_uploaded)
            actuator_mode = self.actuator_mode
            active_task = dict(self.active_task) if self.active_task else None
            cameras = [dict(c) for c in self.cameras]
            cameras_error = self.cameras_error
        sensors = []
        for node_sn, codes in NODE_SENSORS.items():
            for code in codes:
                name, unit, rmin, rmax = SENSOR_INFO[code]
                value, source, error = self.compute(code, moment)
                override = overrides.get(code) or {}
                sensors.append({
                    "code": code, "name": name, "unit": unit,
                    "range_min": rmin, "range_max": rmax, "node": node_sn,
                    "value": value, "source": source, "error": error,
                    "last_value": last_uploaded.get(code),
                    "mode": override.get("mode", "auto"),
                    "fixed_value": override.get("value") if override.get("mode") == "fixed" else None,
                    "expr": override.get("expr") if override.get("mode") == "formula" else "",
                    "out_of_range": not (rmin <= value <= rmax),
                    "script_active": script_active,
                })
        remaining = 0
        if active_task and time.time() < active_task["until"]:
            remaining = round(active_task["until"] - time.time(), 1)
        relay_on = actuator_mode == "on" or (actuator_mode == "auto" and bool(active_task and remaining > 0))
        actuators = [{
            "code": "RELAY", "name": "灌溉继电器 / 电磁阀", "node": COMMAND_NODE, "pin": "GPIO6",
            "state": relay_on, "mode": actuator_mode,
            "task_id": active_task["task_id"] if active_task else None,
            "remaining_sec": remaining,
            "active": bool(active_task and remaining > 0),
        }]
        camera_items = []
        for cam in cameras:
            stream = cam.get("stream")
            frame_url = cam.get("frame_url")
            camera_items.append({
                **cam,
                "full_stream": self.url.rstrip("/") + stream if stream else None,
                "full_frame": self.url.rstrip("/") + frame_url if frame_url else None,
                "full_snapshot": self.url.rstrip("/") + cam["snapshot"] if cam.get("snapshot") else None,
            })
        return {
            "url": self.url,
            "farm_id": FARM_ID,
            "nodes": [{"sn": n, "name": NODE_NAMES[n], "codes": c} for n, c in NODE_SENSORS.items()],
            "sensors": sensors,
            "actuators": actuators,
            "cameras": camera_items,
            "cameras_error": cameras_error,
            "interval": self.interval,
            "heartbeat_interval": self.heartbeat_interval,
            "command_interval": self.command_interval,
            "elapsed_sec": round(self.elapsed(), 1),
            "connected": last_ok,
            "last_report_ts": last_ts,
            "last_error": last_error,
            "seq": seq,
            "script_active": script_active,
            "script_source": script_source,
            "script_error": script_error,
        }


# ---------------------------------------------------------------- HTTP 上报（与 ESP32 固件同一套协议）


def post_json(state: SimState, path: str, payload: dict):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(state.url.rstrip("/") + path, data=data, method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "MicroFarmSim/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            body = resp.read().decode("utf-8", "replace")
            parsed = json.loads(body) if body else {}
            return parsed if parsed.get("code", 0) == 0 else None
    except urllib.error.HTTPError as exc:
        msg = f"HTTP {exc.code}: {exc.read().decode('utf-8', 'replace')[:160]}"
        print(f"[HTTP] POST {path} 失败 {msg}")
    except Exception as exc:
        msg = str(exc)
        print(f"[HTTP] POST {path} 异常: {exc}")
    state.last_error = msg
    return None


def get_json(state: SimState, path: str):
    req = urllib.request.Request(state.url.rstrip("/") + path, headers={"User-Agent": "MicroFarmSim/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            body = resp.read().decode("utf-8", "replace")
            parsed = json.loads(body) if body else {}
            return parsed if parsed.get("code", 0) == 0 else None
    except Exception as exc:
        print(f"[HTTP] GET {path} 异常: {exc}")
    return None


def send_heartbeat(state: SimState) -> bool:
    ok = True
    for node_sn, meta in NODE_META.items():
        payload = {"node_sn": node_sn, "battery": meta["battery"], "rssi": meta["rssi"]}
        if post_json(state, "/api/devices/heartbeat", payload) is None:
            ok = False
    return ok


def send_telemetry_snapshot(state: SimState, moment: datetime, seq: int, report: bool = True) -> bool:
    ok = True
    ts = ts_str(moment)
    for node_sn, codes in NODE_SENSORS.items():
        measurements = []
        for code in codes:
            value, _, _ = state.compute(code, moment)
            measurements.append({"sensor_code": code, "value": value, "ts": ts, "quality": 0})
        payload = {"node_sn": node_sn, "farm_id": FARM_ID, "seq": seq, "measurements": measurements}
        if post_json(state, "/api/telemetry/batch", payload) is None:
            ok = False
        else:
            # 只有真正上报成功才更新面板上的“当前上传值”
            state.record_upload({m["sensor_code"]: m["value"] for m in measurements})
    if report:
        with state.lock:
            state.last_report_ok = ok
            state.last_report_ts = ts_str(now_dt())
            if ok:
                state.last_error = ""
    return ok


def poll_commands(state: SimState):
    """与固件相同：轮询待执行灌溉指令，回执 running / done；任务状态写入 state.active_task。"""
    with state.lock:
        task = dict(state.active_task) if state.active_task else None
    if task and time.time() >= task["until"]:
        act = task["task_id"]
        if post_json(state, f"/api/devices/{COMMAND_NODE}/commands/{act}/ack",
                     {"status": "done", "result": "电脑端模拟执行完成"}) is not None:
            print(f"[灌溉] task={act} 到时关闭继电器（done）")
        with state.lock:
            state.active_task = None
        return
    if task is not None:
        return
    data = get_json(state, f"/api/devices/{COMMAND_NODE}/commands")
    if not data:
        return
    for cmd in (data.get("data") or {}).get("commands", []):
        action = cmd.get("action")
        task_id = cmd.get("task_id")
        if action == "start":
            duration = int(cmd.get("duration_sec") or 300)
            if post_json(state, f"/api/devices/{COMMAND_NODE}/commands/{task_id}/ack",
                         {"status": "running", "result": "电脑端模拟吸合继电器"}) is not None:
                print(f"[灌溉] task={task_id} 启动 {duration} 秒（running）")
            with state.lock:
                state.active_task = {"task_id": task_id, "until": time.time() + duration, "duration": duration}
            return
        if action == "stop":
            if post_json(state, f"/api/devices/{COMMAND_NODE}/commands/{task_id}/ack",
                         {"status": "done", "result": "电脑端模拟关闭继电器"}) is not None:
                print(f"[灌溉] task={task_id} 停止（done）")
            with state.lock:
                state.active_task = None
            return


def refresh_cameras(state: SimState) -> None:
    """从平台 /api/cameras 拉取统一摄像头列表与在线状态（不区分农园）。"""
    state.cameras_fetched_at = time.time()
    payload = get_json(state, "/api/cameras")
    with state.lock:
        if payload is not None:
            state.cameras = payload.get("data") or []
            state.cameras_error = ""
        else:
            state.cameras_error = "获取摄像头状态失败（平台未连通或无响应）"


def camera_poll_loop(state: SimState) -> None:
    while True:
        refresh_cameras(state)
        time.sleep(10)


def backfill(state: SimState, minutes: int) -> None:
    if minutes <= 0:
        return
    print(f"[回填] 生成最近 {minutes} 分钟历史数据（+8 时区，与服务器时间一致）...")
    current = now_dt().replace(second=0, microsecond=0)
    for offset in range(minutes, 0, -1):
        moment = current - timedelta(minutes=offset)
        send_telemetry_snapshot(state, moment, seq=offset, report=False)
        if offset % 10 == 0:
            print(f"[回填] 剩余 {offset} 分钟")
    print("[回填] 完成")


# ---------------------------------------------------------------- 本地控制面板 HTTP 服务


class PanelHandler(BaseHTTPRequestHandler):
    state: SimState = None  # type: ignore
    video_manager: camera_service.VideoManager | None = None
    videos_dir: str = ""

    def log_message(self, fmt, *args):
        return

    def _send(self, status: int, body: bytes, content_type: str = "application/json; charset=utf-8"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, payload: dict, status: int = 200):
        self._send(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"))

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return {}

    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            try:
                html = PANEL_HTML.read_text(encoding="utf-8")
            except OSError as exc:
                self._send(500, f"缺少面板文件 {PANEL_HTML.name}: {exc}".encode("utf-8"),
                           "text/plain; charset=utf-8")
                return
            self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
            return
        if path == "/api/state":
            self._json({"ok": True, "data": self.state.snapshot()})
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
            self._json({"ok": True, "zones": load_zone_map(), "ports": ZONE_PORTS,
                        "names": ZONE_NAMES})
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
        """接收原始视频字节并保存到 videos 目录，随后自动开始后台解码。"""
        if self.video_manager is None:
            self._json({"ok": False, "message": "视频服务未启动（请勿使用 --no-video）"}, 400)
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
        if length > 500 * 1024 * 1024:
            self._json({"ok": False, "message": "视频文件不能超过 500MB"}, 413)
            return
        os.makedirs(self.videos_dir, exist_ok=True)
        tmp_path = os.path.join(self.videos_dir, ".uploading.tmp")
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
                self._json({"ok": False, "message": "上传中断，请重试"}, 400)
                return
            target = os.path.join(self.videos_dir, name)
            os.replace(tmp_path, target)
        except OSError as exc:
            self._json({"ok": False, "message": f"保存视频失败：{exc}"}, 500)
            return
        ok, message = self.video_manager.load(target, name, length)
        self._json({"ok": ok, "message": "上传成功，" + message if ok else message,
                    "data": self.video_manager.state()}, 200 if ok else 400)

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/api/video/upload":
            self._upload_video()
            return
        body = self._read_json()
        state = self.state
        if path == "/api/video/load":
            name = os.path.basename(str(body.get("name") or ""))
            fp = os.path.join(self.videos_dir, name)
            if self.video_manager is None:
                self._json({"ok": False, "message": "视频服务未启动"}, 400)
                return
            if not name or not os.path.exists(fp):
                self._json({"ok": False, "message": "找不到视频文件"}, 404)
                return
            ok, msg = self.video_manager.load(fp, name, os.path.getsize(fp))
            self._json({"ok": ok, "message": msg, "data": self.video_manager.state()},
                       200 if ok else 400)
            return
        if path == "/api/video/assign":
            name = os.path.basename(str(body.get("name") or ""))
            zone = str(body.get("zone") or "main")
            fp = os.path.join(self.videos_dir, name)
            if not name or not os.path.exists(fp):
                self._json({"ok": False, "message": "找不到视频文件"}, 404)
                return
            if zone == "main":
                if self.video_manager is None:
                    self._json({"ok": False, "message": "视频服务未启动"}, 400)
                    return
                ok, msg = self.video_manager.load(fp, name, os.path.getsize(fp))
                self._json({"ok": ok, "message": "全景：已载入" if ok else msg,
                            "data": self.video_manager.state()}, 200 if ok else 400)
                return
            if zone not in ZONE_PORTS:
                self._json({"ok": False, "message": "未知分区"}, 400)
                return
            port = ZONE_PORTS[zone]
            with ZONE_LOCK:  # 防止双击/并发指派各起一个实例
                killed = kill_zone_processes(port)
                # 兜底：如果还有任何监听该端口的进程（比如不是 camera_service），也清掉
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
                except Exception as exc:
                    self._json({"ok": False, "message": f"启动分区视频服务失败：{exc}"}, 500)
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
            state.report_event.set()
            state.force_heartbeat.set()
            self._json({"ok": True, "message": "已触发立即上报"})
            return
        self._json({"ok": False, "message": "Not Found"}, 404)


def start_panel(state: SimState, port: int,
                video_manager: camera_service.VideoManager | None = None,
                videos_dir: str = "") -> ThreadingHTTPServer:
    handler = type("BoundPanelHandler", (PanelHandler,), {
        "state": state, "video_manager": video_manager, "videos_dir": videos_dir,
    })
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, name="sim-panel", daemon=True)
    thread.start()
    threading.Thread(target=camera_poll_loop, args=(state,), name="sim-cameras", daemon=True).start()
    return server


def start_video_server(manager: camera_service.VideoManager | None, port: int) -> ThreadingHTTPServer | None:
    """启动本地视频摄像头 HTTP 服务（与 ESP32 相同的 /stream 与 /capture 协议）。"""
    if manager is None:
        return None
    try:
        handler = camera_service.make_video_handler(manager)
        server = ThreadingHTTPServer(("127.0.0.1", port), handler)
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, name="sim-video", daemon=True)
        thread.start()
        return server
    except OSError as exc:
        print(f"[警告] 本地视频服务端口 {port} 启动失败：{exc}")
        return None


# ---------------------------------------------------------------- 主流程


def run(args) -> None:
    url = args.url.rstrip("/")
    state = SimState(url, args.interval, args.heartbeat, args.command_interval)
    print("=" * 60)
    print(f"Computer微农园 电脑模拟节点 -> {url}")
    print(f"节点: {', '.join(NODE_SENSORS)}；执行器轮询节点: {COMMAND_NODE}")
    print("=" * 60)
    panel_server = None
    video_server = None
    video_manager = None
    if not args.once and not args.no_video:
        video_manager = camera_service.VideoManager(fps=args.video_fps, width=args.video_width)
        video_server = start_video_server(video_manager, args.video_port)
        if video_server:
            print(f"[视频] 本地视频摄像头服务：http://127.0.0.1:{args.video_port}/stream（供 frp 映射到云端）")
        latest = camera_service.find_latest_video(args.videos_dir)
        if latest:
            ok, msg = video_manager.load(latest, os.path.basename(latest), os.path.getsize(latest))
            print(f"[视频] 启动自动解码 {os.path.basename(latest)}：{msg}")
        else:
            print(f"[视频] 尚未上传视频（{args.videos_dir} 为空），请在面板中拖拽上传视频")
        restore_zone_services(args.videos_dir)
    if not args.once and not args.no_panel:
        try:
            panel_server = start_panel(state, args.panel_port, video_manager, args.videos_dir)
            print(f"[面板] 本地操作页面：http://127.0.0.1:{args.panel_port}")
        except OSError as exc:
            print(f"[警告] 面板端口 {args.panel_port} 启动失败：{exc}")

    if not send_heartbeat(state):
        print("[警告] 首次心跳失败，请检查服务器地址/网络；后续会继续重试")
    backfill(state, 0 if args.no_backfill else args.backfill)
    send_telemetry_snapshot(state, now_dt(), seq=0)
    if args.once:
        print("[完成] --once 单轮上报结束")
        if panel_server:
            panel_server.shutdown()
        return

    seq = 1
    last_heartbeat = 0.0
    last_telemetry = 0.0
    last_command = 0.0
    print("[运行中] 保持本窗口开启，Ctrl-C 停止")
    try:
        while True:
            now = time.time()
            if state.report_event.is_set() or now - last_telemetry >= state.interval:
                state.report_event.clear()
                ok = send_telemetry_snapshot(state, now_dt(), seq)
                if ok:
                    seq += 1
                    state.seq = seq - 1
                    print(f"[上报] seq={seq - 1} 时间={ts_str(now_dt())}")
                last_telemetry = now
            if state.force_heartbeat.is_set() or now - last_heartbeat >= state.heartbeat_interval:
                state.force_heartbeat.clear()
                send_heartbeat(state)
                last_heartbeat = now
            if now - last_command >= state.command_interval:
                poll_commands(state)
                last_command = now
            time.sleep(0.2)
    except KeyboardInterrupt:
        print("\n[停止] 模拟器已退出")
    finally:
        if panel_server:
            panel_server.shutdown()
        if video_server:
            video_server.shutdown()


def main() -> None:
    parser = argparse.ArgumentParser(description="Computer微农园 电脑端模拟节点（带本地控制面板）")
    parser.add_argument("--url", default="http://127.0.0.1:5001", help="平台地址")
    parser.add_argument("--interval", type=int, default=10, help="遥测上报周期（秒）")
    parser.add_argument("--heartbeat", type=int, default=30, help="心跳周期（秒）")
    parser.add_argument("--command-interval", type=int, default=5, help="指令轮询周期（秒）")
    parser.add_argument("--backfill", type=int, default=65, help="启动时回填历史分钟数，0 关闭")
    parser.add_argument("--no-backfill", action="store_true", help="不回填历史")
    parser.add_argument("--once", action="store_true", help="只发一轮心跳+遥测后退出（联调用）")
    parser.add_argument("--panel-port", type=int, default=8300, help="本地控制面板端口")
    parser.add_argument("--no-panel", action="store_true", help="不启动本地控制面板")
    parser.add_argument("--video-port", type=int, default=8200, help="本地视频摄像头服务端口")
    parser.add_argument("--video-fps", type=float, default=5.0, help="视频解码输出帧率")
    parser.add_argument("--video-width", type=int, default=640, help="视频处理宽度")
    parser.add_argument("--videos-dir", default=str(BASE_DIR / "videos"), help="本地视频目录（拖拽上传保存位置）")
    parser.add_argument("--no-video", action="store_true", help="不启动本地视频摄像头服务")
    args = parser.parse_args()
    run(args)


if __name__ == "__main__":
    main()
