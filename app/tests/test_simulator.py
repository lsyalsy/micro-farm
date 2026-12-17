# -*- coding: utf-8 -*-
"""模拟器新增逻辑测试：配置驱动、物理模型、故障注入、场景、双角色、传输与控制面。"""
from __future__ import annotations

import json
import sys
import threading
import time
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SIM_DIR = ROOT / "simulator"
APP_DIR = ROOT / "app"
for _p in (str(SIM_DIR), str(APP_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from sim_clock import VirtualClock, TZ  # noqa: E402
from sim_config import load_config, normalize_config  # noqa: E402
from sim_engine import SimState  # noqa: E402
from sim_faults import FaultManager  # noqa: E402
from sim_physics import PhysicsModel  # noqa: E402
from sim_transport import (HttpTransport, MqttTransport, TransportAdapter,  # noqa: E402
                           TransportResult, create_transport)


class FakeTransport(TransportAdapter):
    name = "fake"

    def __init__(self):
        self.sent: list[tuple[str, dict]] = []
        self.fail = False
        self.commands: list[dict] = []
        self.gets = 0

    def send(self, path: str, payload: dict) -> TransportResult:
        if self.fail:
            return TransportResult(False, 0, {}, "fake offline")
        snapshot = json.loads(json.dumps(payload, ensure_ascii=False))
        self.sent.append((path, snapshot))
        return TransportResult(True, 200, {"code": 0, "data": {"inserted": 1}})

    def get(self, path: str) -> TransportResult:
        self.gets += 1
        if self.fail:
            return TransportResult(False, 0, {}, "fake offline")
        if path.endswith("/commands"):
            return TransportResult(True, 200, {"code": 0, "data": {"commands": list(self.commands)}})
        return TransportResult(True, 200, {"code": 0, "data": []})


def make_config(*, role="gateway", nodes=None, telemetry=10, heartbeat=30,
                command=5, local_rules=None, seed=123, cache=100):
    if nodes is None:
        nodes = [
            {
                "sn": "N-01", "name": "测试节点 N-01", "battery": 95, "rssi": -50,
                "sensors": [
                    {"code": "S-02", "name": "土壤湿度", "metric": "soil_moisture",
                     "unit": "%", "range": [0, 100],
                     "physics": {"model": "soil_moisture", "initial": 50,
                                 "evaporation_per_hour": 36, "irrigation_per_sec": 0.5,
                                 "noise_std": 0}},
                    {"code": "S-04", "name": "空气温度", "metric": "air_temperature",
                     "unit": "℃", "range": [-10, 50],
                     "physics": {"model": "constant", "value": 20, "noise_std": 0}},
                ],
            }
        ]
    return {
        "version": 1, "role": role,
        "farm": {"id": 1, "name": "测试农园"},
        "gateway": {"id": "GW-T", "command_node": "N-01", "irrigation_node": "N-01",
                    "local_rules": local_rules if local_rules is not None else [],
                    "cache": {"max_messages": cache}},
        "device": {"node_sn": "N-01"},
        "clock": {"seed": seed, "speed": 1.0, "start_time": "2026-12-17 08:00:00"},
        "sampling": {"telemetry_interval": telemetry, "heartbeat_interval": heartbeat,
                     "command_interval": command},
        "nodes": nodes,
    }


def make_engine(*, transport=None, paused=True, **cfg_kwargs):
    clock = VirtualClock(start_time="2026-12-17 08:00:00", speed=1.0, paused=paused)
    tr = transport or FakeTransport()
    st = SimState(config=make_config(**cfg_kwargs), clock=clock, transport=tr)
    return st, tr


def telemetry_payloads(transport: FakeTransport, node_sn: str | None = None):
    result = []
    for path, payload in transport.sent:
        if path == "/api/telemetry/batch" and (node_sn is None or payload.get("node_sn") == node_sn):
            result.append(payload)
    return result


# ---------------------------------------------------------------- 配置驱动
def test_config_driven_custom_yaml(tmp_path):
    """新增设备/传感器只需改 YAML，不改代码。"""
    yaml_text = """
version: 1
role: device
farm: {id: 7, name: 新农园}
gateway: {id: GW-NEW, command_node: X-02, local_rules: []}
device: {node_sn: X-02}
clock: {seed: 9, start_time: "2026-12-17 08:00:00", speed: 1}
sampling: {telemetry_interval: 5, heartbeat_interval: 20, command_interval: 3}
nodes:
  - sn: X-02
    name: 新增节点 X-02
    battery: 77
    rssi: -66
    sensors:
      - code: X-99
        name: 自定义传感器
        metric: custom_metric
        unit: unit
        range: [0, 10]
        physics: {model: sine, base: 5, amplitude: 1, period: 3600, noise_std: 0}
"""
    path = tmp_path / "custom.yaml"
    path.write_text(yaml_text, encoding="utf-8")
    cfg = load_config(path)
    assert cfg["farm_id"] == 7
    assert cfg["role"] == "device"
    st = SimState(config=cfg, clock=VirtualClock("2026-12-17 08:00:00", paused=True),
                  transport=FakeTransport())
    snap = st.snapshot()
    assert snap["farm_id"] == 7
    assert snap["role"] == "device"
    assert [n["sn"] for n in snap["nodes"]] == ["X-02"]
    assert [s["code"] for s in snap["sensors"]] == ["X-99"]
    assert snap["sensors"][0]["range_max"] == 10.0
    st.tick()
    assert "X-99" in snap["sensors"][0]["code"]


# ---------------------------------------------------------------- 物理模型
def test_physics_soil_moisture_evaporation_and_irrigation():
    st, _tr = make_engine()
    st.set_actuator("off")
    st.step(0)
    v0 = st.snapshot()["sensors"][0]["value"]
    st.step(10)  # 蒸发 36%/h -> 10s 下降 0.1
    v1 = st.snapshot()["sensors"][0]["value"]
    assert v1 == pytest.approx(v0 - 0.1, abs=0.02)
    st.set_actuator("on")
    st.step(10)  # 灌溉 0.5%/s -> 10s 上升 5
    v2 = st.snapshot()["sensors"][0]["value"]
    assert v2 == pytest.approx(v1 + 5.0, abs=0.05)
    assert v2 > v1


def test_physics_diurnal_temperature_and_light_time_linked():
    cfg = normalize_config(make_config(nodes=[{
        "sn": "N-01", "name": "气象", "sensors": [
            {"code": "T-1", "name": "气温", "metric": "air_temperature", "unit": "℃",
             "range": [-10, 50],
             "physics": {"model": "diurnal", "mean": 20, "amplitude": 8,
                         "peak_hour": 14, "noise_std": 0}},
            {"code": "L-1", "name": "光照", "metric": "light", "unit": "lux",
             "range": [0, 100000],
             "physics": {"model": "light", "max": 50000, "min": 0,
                         "sunrise": 6, "sunset": 18, "noise_std": 0}},
        ],
    }]))
    physics = PhysicsModel(cfg, __import__("random").Random(1))
    sensors = {s["code"]: s for s in cfg["nodes"][0]["sensors"]}

    def at(hour):
        dt = datetime(2026, 12, 17, hour, 0, 0)
        ts = dt.replace(tzinfo=TZ).timestamp()
        return {code: physics.sample(sensor, dt, ts, noisy=False)
                for code, sensor in sensors.items()}

    v02, v08, v14, v23 = at(2), at(8), at(14), at(23)
    assert v14["T-1"] > v08["T-1"] > v02["T-1"]
    assert abs(v14["T-1"] - 28.0) < 0.1  # mean 20 + amplitude 8 峰值
    assert v23["L-1"] == 0 and v02["L-1"] == 0
    assert v14["L-1"] > v08["L-1"] > 0


def test_fixed_seed_reproducible():
    def run():
        st, tr = make_engine(seed=42)
        st.inject_fault("packet_loss", params={"loss_rate": 0.3}, duration=20)
        st.inject_fault("duplicate_message", params={"duplicate_rate": 0.5}, duration=20)
        for _ in range(6):
            st.step(2)
        return tr.sent

    first, second = run(), run()
    assert first == second
    assert len(first) > 0


def test_virtual_clock_speed_pause_and_advance():
    clock = VirtualClock(start_time="2026-12-17 08:00:00", speed=100.0)
    start = clock.now()
    time.sleep(0.05)
    assert clock.now() - start >= 2.0  # 100 倍速
    clock.pause()
    frozen = clock.now()
    time.sleep(0.05)
    assert clock.now() == frozen
    clock.resume()
    clock.set_speed(1.0)
    clock.advance(30)
    assert clock.now() >= frozen + 30
    assert clock.now_dt().strftime("%Y-%m-%d %H:%M:%S").startswith("2026-12-17")


# ---------------------------------------------------------------- 故障注入
def test_fault_node_offline_duration_and_recovery():
    st, tr = make_engine()
    st.inject_fault("node_offline", target="N-01", duration=5)
    st.force_report_now()
    st.step(1)
    assert telemetry_payloads(tr) == []
    assert st.faults.node_offline("N-01")
    st.step(4)  # 到期自动恢复
    assert not st.faults.node_offline("N-01")
    st.force_report_now()
    st.step(1)
    assert len(telemetry_payloads(tr)) >= 1


def test_fault_report_delay_queues_then_sends():
    st, tr = make_engine()
    st.inject_fault("report_delay", params={"delay_sec": 5}, duration=20)
    st.force_report_now()
    st.step(0)
    snap = st.snapshot()
    assert snap["queue_len"] >= 2
    assert len(tr.sent) == 0
    st.step(4)
    assert len(tr.sent) == 0
    st.step(2)  # 5 秒后到期发送
    assert len(tr.sent) >= 2
    assert st.snapshot()["queue_len"] == 0


def test_fault_packet_loss_and_duplicate():
    st, tr = make_engine()
    st.inject_fault("packet_loss", params={"loss_rate": 1.0}, duration=20)
    st.force_report_now()
    st.step(0)
    assert len(tr.sent) == 0
    assert st.snapshot()["stats"]["dropped"] >= 2

    st2, tr2 = make_engine()
    st2.inject_fault("duplicate_message", params={"duplicate_rate": 1.0}, duration=20)
    st2.force_report_now()
    st2.step(0)
    tel = telemetry_payloads(tr2)
    assert len(tel) == 2
    assert tel[0] == tel[1]  # 同一报文重复发送（后端可去重）
    assert st2.snapshot()["stats"]["duplicated"] >= 1


def test_fault_value_spike_and_clock_drift():
    st, tr = make_engine()
    st.inject_fault("value_spike", target="S-04", params={"offset": 150}, duration=10)
    st.force_report_now()
    st.step(0)
    payload = telemetry_payloads(tr)[-1]
    temp = next(m for m in payload["measurements"] if m["sensor_code"] == "S-04")
    assert temp["value"] == 170.0
    assert any(s["code"] == "S-04" and s["out_of_range"] for s in st.snapshot()["sensors"])
    st.clear_faults(all_faults=True)

    st.inject_fault("clock_drift", params={"drift_per_sec": 1.0}, duration=20)
    st.step(5)
    st.force_report_now()
    st.step(0)
    payload2 = telemetry_payloads(tr)[-1]
    clock_now = st.clock.now()
    ts = datetime.strptime(payload2["measurements"][0]["ts"], "%Y-%m-%d %H:%M:%S")
    expected = VirtualClock.dt_at(clock_now + 5.0)
    assert abs((ts - expected).total_seconds()) <= 1.5
    st.step(16)  # 漂移故障到期恢复
    st.force_report_now()
    st.step(0)
    payload3 = telemetry_payloads(tr)[-1]
    ts3 = datetime.strptime(payload3["measurements"][0]["ts"], "%Y-%m-%d %H:%M:%S")
    expected3 = VirtualClock.dt_at(st.clock.now())
    assert abs((ts3 - expected3).total_seconds()) <= 1.0


def test_fault_gateway_offline_cache_backfill_and_reconnect():
    st, tr = make_engine()
    st.inject_fault("gateway_offline", duration=15)
    st.force_report_now()
    st.step(0)
    assert st.snapshot()["cache_len"] >= 2
    assert len(tr.sent) == 0
    st.step(10)
    snap = st.snapshot()
    cached = snap["cache_len"]
    assert cached >= 3
    assert snap["connected"] is not True
    st.step(5)  # 15 秒到期：重连并补传
    snap2 = st.snapshot()
    assert snap2["cache_len"] == 0
    assert snap2["reconnect_count"] == 1
    assert snap2["stats"]["flushed"] == cached
    assert len(tr.sent) >= cached
    # 补传保留原始时间戳（08:00:00 / 08:00:10），而不是恢复时的 08:00:15
    ts_list = [p["measurements"][0]["ts"] for p in telemetry_payloads(tr)]
    assert any(ts.endswith("08:00:00") for ts in ts_list)
    assert any(ts.endswith("08:00:10") for ts in ts_list)


def test_gateway_local_rule_opens_valve_while_offline_and_scenario_replay():
    local_rules = [{
        "id": "low_moisture", "node_sn": "N-01", "sensor_code": "S-02",
        "operator": "<", "threshold": 35, "duration_sec": 0,
        "action": "start", "irrigation_duration_sec": 30, "cooldown_sec": 60,
    }]
    st, tr = make_engine(telemetry=5, heartbeat=10, local_rules=local_rules)
    ok, _msg, _sc = st.start_scenario("moisture_drop_gateway_recovery", speed=1)
    assert ok
    saw_offline_cache = False
    saw_valve = False
    for _ in range(45):
        st.step(1)
        snap = st.snapshot()
        if snap["cache_len"] > 0 and any(f["type"] == "gateway_offline" for f in snap["faults"]):
            saw_offline_cache = True
        if snap["actuators"][0]["state"] and snap["actuators"][0]["task_source"] == "local":
            saw_valve = True
    snap = st.snapshot()
    assert saw_offline_cache
    assert saw_valve
    assert snap["stats"]["local_rule_fired"] >= 1
    assert snap["stats"]["flushed"] >= 1
    assert snap["cache_len"] == 0
    assert snap["reconnect_count"] >= 1
    moisture = next(s for s in snap["sensors"] if s["code"] == "S-02")
    assert moisture["value"] > 33.0  # 本地规则开阀后湿度回升


def test_device_mode_single_node_direct():
    nodes = [
        {"sn": "N-01", "name": "节点1", "sensors": [
            {"code": "S-01", "name": "温度", "metric": "air_temperature", "unit": "℃",
             "range": [-10, 50], "physics": {"model": "constant", "value": 20}}]},
        {"sn": "N-02", "name": "节点2", "sensors": [
            {"code": "S-04", "name": "气温", "metric": "air_temperature", "unit": "℃",
             "range": [-10, 50], "physics": {"model": "constant", "value": 25}}]},
    ]
    st, tr = make_engine(role="device", nodes=nodes)
    # 指定设备节点 => 通过 config.device / 也可命令行 --node；这里重新构造并传 node_sn
    st2 = SimState(config=make_config(role="device", nodes=nodes),
                   clock=VirtualClock("2026-12-17 08:00:00", paused=True),
                   transport=FakeTransport(), node_sn="N-02")
    assert st2.snapshot()["active_nodes"] == ["N-02"]
    st2.tick()
    sent_nodes = {p["node_sn"] for path, p in st2.transport.sent if path == "/api/telemetry/batch"}
    assert sent_nodes == {"N-02"}
    # device 直连失败不进入本地缓存（缓存是 gateway 职责）
    st2.transport.fail = True
    st2.force_report_now()
    st2.step(1)
    snap = st2.snapshot()
    assert snap["stats"]["failed"] >= 1
    assert snap["cache_len"] == 0


# ---------------------------------------------------------------- 传输适配器
def test_transport_adapters_http_mqtt_and_factory():
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def _reply(self, code, payload):
            raw = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            data = json.loads(self.rfile.read(length) or b"{}")
            if data.get("node_sn") == "BAD":
                self._reply(404, {"code": 40401, "message": "节点未注册"})
            else:
                self._reply(200, {"code": 0, "data": {"ok": True}})

        def do_GET(self):
            self._reply(200, {"code": 0, "data": {"path": self.path}})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        port = server.server_address[1]
        tr = HttpTransport(f"http://127.0.0.1:{port}", timeout=2)
        ok = tr.send("/api/devices/heartbeat", {"node_sn": "N-01"})
        assert ok.ok and ok.body["code"] == 0
        bad = tr.send("/api/devices/heartbeat", {"node_sn": "BAD"})
        assert not bad.ok and bad.status == 404 and "未注册" in bad.error
        got = tr.get("/api/test")
        assert got.ok and got.body["data"]["path"] == "/api/test"
    finally:
        server.shutdown()

    mqtt = create_transport({"transport": {"type": "mqtt", "mqtt": {
        "host": "127.0.0.1", "port": 1883, "topic_prefix": "farm"}}})
    assert isinstance(mqtt, MqttTransport)
    assert mqtt._topic("/api/telemetry/batch") == "farm/api.telemetry.batch"
    assert not mqtt.get("/api/devices/N-01/commands").ok
    http = create_transport({"transport": {"type": "http"}}, base_url="http://127.0.0.1:5001")
    assert isinstance(http, HttpTransport)
    with pytest.raises(ValueError):
        create_transport({"transport": {"type": "unknown"}})


# ---------------------------------------------------------------- 控制面板 API
def _http_json(url, method="GET", payload=None):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8"))


def test_panel_http_control_api(monkeypatch):
    import computer_simulator as cs

    monkeypatch.setattr(cs, "camera_poll_loop", lambda state: None)
    st, _tr = make_engine()
    server = cs.start_panel(st, 0, video_manager=None, videos_dir="/tmp")
    try:
        port = server.server_address[1]
        base = f"http://127.0.0.1:{port}"
        state = _http_json(base + "/api/state")
        assert state["ok"] and state["data"]["role"] == "gateway"

        paused = _http_json(base + "/api/control/pause", "POST", {})
        assert paused["ok"] and paused["data"]["paused"] is True
        resumed = _http_json(base + "/api/control/resume", "POST", {})
        assert resumed["data"]["paused"] is False
        stopped = _http_json(base + "/api/control/stop", "POST", {})
        assert stopped["data"]["running"] is False
        started = _http_json(base + "/api/control/start", "POST", {})
        assert started["data"]["running"] is True

        params = _http_json(base + "/api/params", "POST", {"speed": 7, "interval": 3})
        assert params["ok"] and params["data"]["speed"] == 7.0
        assert params["data"]["interval"] == 3.0

        injected = _http_json(base + "/api/faults/inject", "POST", {
            "type": "report_delay", "duration": 5,
            "params": {"delay_sec": 2}})
        assert injected["ok"] and injected["data"]["type"] == "report_delay"
        faults = _http_json(base + "/api/faults")
        assert len(faults["data"]) == 1
        cleared = _http_json(base + "/api/faults/clear", "POST", {"all": True})
        assert cleared["data"]["removed"] == 1

        scenarios = _http_json(base + "/api/scenarios")
        assert any(s["name"] == "moisture_drop_gateway_recovery" for s in scenarios["data"])
        sc = _http_json(base + "/api/scenario/start", "POST", {
            "name": "moisture_drop_gateway_recovery", "speed": 20})
        assert sc["ok"] and sc["data"]["playing"] is True
        st_stop = _http_json(base + "/api/scenario/stop", "POST", {})
        assert st_stop["data"]["playing"] is False

        sensor = _http_json(base + "/api/sensor", "POST", {
            "code": "S-02", "mode": "fixed", "value": 12.5})
        assert sensor["ok"]
        actuator = _http_json(base + "/api/actuator", "POST", {"mode": "on"})
        assert actuator["ok"]
        assert _http_json(base + "/api/report-now", "POST", {})["ok"]
        html = urllib.request.urlopen(base + "/", timeout=5).read().decode("utf-8")
        assert "faultType" in html and "scenarioSelect" in html
        assert "btnPauseAll" in html and "outputPausedBanner" in html
    finally:
        server.shutdown()


def test_pause_all_outputs_stops_ticks_and_resumes(tmp_path):
    """暂停所有输出：不上报、不轮询指令、不回执队列，恢复后继续。"""
    flag = tmp_path / "outputs_paused"
    st, tr = make_engine(paused=False, telemetry=1, heartbeat=1, command=1)
    st.pause_flag_path = str(flag)
    ok, msg = st.control("start")
    assert ok and not st.paused and not flag.exists()
    st.tick()
    sent_before = len(tr.sent)
    gets_before = tr.gets
    assert sent_before > 0

    ok, msg = st.control("pause")
    assert ok and st.paused and "所有输出" in msg
    assert flag.exists()
    st.clock.advance(30)
    for _ in range(5):
        st.tick()
    assert len(tr.sent) == sent_before
    assert tr.gets == gets_before
    assert st.force_report_now() is False
    st.tick()
    assert len(tr.sent) == sent_before

    ok, msg = st.control("resume")
    assert ok and not st.paused and not flag.exists()
    st.clock.advance(2)
    st.tick()
    assert len(tr.sent) > sent_before


def test_video_timeline_freezes_while_outputs_paused(tmp_path, monkeypatch):
    import camera_service as cs

    fake_time = {"t": 1000.0}
    monkeypatch.setattr(cs.time, "monotonic", lambda: fake_time["t"])
    packets = object.__new__(cs.VideoPackets)
    packets.lock = threading.Lock()
    packets.pause_lock = threading.Lock()
    packets._paused = False
    packets._pause_started = None
    packets._paused_total = 0.0
    packets.ready = True
    packets.frames = [b"f0", b"f1", b"f2", b"f3", b"f4", b"f5"]
    packets.times = []
    packets.duration = 1.0
    packets.effective_fps = 5.0
    packets.ready_at = 1000.0

    fake_time["t"] = 1000.3
    idx1, pos1 = packets.timeline_index()
    packets.set_paused(True)
    fake_time["t"] = 1001.0
    idx2, pos2 = packets.timeline_index()
    assert idx2 == idx1 and pos2 == pos1  # 暂停期间画面与时间轴冻结
    packets.set_paused(False)
    fake_time["t"] = 1001.2
    idx3, _ = packets.timeline_index()
    assert idx3 > idx2  # 恢复后从原位置继续

    monkeypatch.setattr(cs, "PAUSE_FILE", str(tmp_path / "paused.flag"))
    cs.set_output_paused(True)
    assert cs.outputs_paused() is True
    cs.set_output_paused(False)
    assert cs.outputs_paused() is False


# ---------------------------------------------------------------- 后端端到端
class FlaskTransport(TransportAdapter):
    name = "flask-test"

    def __init__(self, client):
        self.client = client
        self.sent: list[tuple[str, dict]] = []

    def send(self, path: str, payload: dict) -> TransportResult:
        resp = self.client.post(path, json=payload)
        body = resp.get_json(silent=True) or {}
        if resp.status_code >= 400 or body.get("code", 0) != 0:
            return TransportResult(False, resp.status_code, body,
                                   body.get("message", f"HTTP {resp.status_code}"))
        self.sent.append((path, json.loads(json.dumps(payload))))
        return TransportResult(True, resp.status_code, body)

    def get(self, path: str) -> TransportResult:
        resp = self.client.get(path)
        body = resp.get_json(silent=True) or {}
        if resp.status_code >= 400 or body.get("code", 0) != 0:
            return TransportResult(False, resp.status_code, body,
                                   body.get("message", f"HTTP {resp.status_code}"))
        return TransportResult(True, resp.status_code, body)


def test_backend_e2e_telemetry_dedupe_alarm_and_irrigation(tmp_path):
    from app import create_app

    app = create_app({
        "TESTING": True,
        "SECRET_KEY": "sim-test",
        "UPLOAD_DIR": str(tmp_path / "uploads"),
        "DB_BACKEND": "sqlite",
        "DB_PATH": str(tmp_path / "microfarm_sim.db"),
    })
    client = app.test_client()
    client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
    transport = FlaskTransport(client)
    cfg = make_config(telemetry=1000, heartbeat=1000, command=1, seed=7)
    st = SimState(config=cfg, clock=VirtualClock("2026-12-17 08:00:00", paused=True),
                  transport=transport, url="http://flask-test")

    # 物理模型状态 S-02=12 并持续蒸发下降，连续 3 个采样点在阈值下限 30 以下 => 触发低湿告警
    st.physics.set_state("S-02", 12)
    for _ in range(3):
        st.force_report_now()
        st.step(1)
    alarms = client.get("/api/alarms?farm_id=1&status=0").get_json()["data"]
    assert any(a["alarm_type"] == "SOIL_MOISTURE_LOW" for a in alarms)

    # 重复报文故障：同一 reading_uid 被后端去重
    before = len(telemetry_payloads(transport))
    st.inject_fault("duplicate_message", params={"duplicate_rate": 1.0}, duration=5)
    st.force_report_now()
    st.step(1)
    assert st.snapshot()["stats"]["duplicated"] >= 1
    assert len(telemetry_payloads(transport)) == before + 2
    st.clear_faults(all_faults=True)

    # 网关在线时下发灌溉指令 -> 模拟器轮询执行 running -> 到时 done
    created = client.post("/api/control/irrigation", json={
        "farm_id": 1, "gateway_id": 1, "action": "start",
        "duration": 2, "nonce": "sim-e2e-flow-1"})
    assert created.status_code == 200
    task_id = created.get_json()["data"]["task_id"]
    st.force_report_now()
    st.step(1)
    tasks = client.get("/api/irrigation/tasks?farm_id=1").get_json()["data"]
    task = next(t for t in tasks if t["task_id"] == task_id)
    assert task["status"] == 2  # running
    st.step(2)  # 任务到期，回执 done
    tasks = client.get("/api/irrigation/tasks?farm_id=1").get_json()["data"]
    task = next(t for t in tasks if t["task_id"] == task_id)
    assert task["status"] == 1  # done


def test_snapshot_exposes_last_report_ok():
    st, tr = make_engine()
    try:
        snap = st.snapshot()
        assert "last_report_ok" in snap
        assert snap["last_report_ok"] is None
        st.tick()
        snap2 = st.snapshot()
        assert snap2["last_report_ok"] is True
        assert snap2["connected"] is True
        tr.fail = True
        st.force_report_now()
        st.step(1)
        snap3 = st.snapshot()
        assert snap3["last_report_ok"] is False
    finally:
        st.close()
