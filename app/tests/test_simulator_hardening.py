# -*- coding: utf-8 -*-
"""模拟器与边缘网关健壮性/安全回归测试（Windows 兼容、内存上限、暴露面、配置与自检）。"""
from __future__ import annotations

import http.client
import importlib.util
import json
import math
import random
import socket
import sqlite3
import struct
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
APP_DIR = ROOT / "app"
GATEWAY_PATH = ROOT / "deploy" / "edge-kit" / "gateway" / "gateway.py"
for _p in (str(SIM_DIR), str(APP_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from sim_clock import VirtualClock  # noqa: E402
from sim_config import load_config, normalize_config  # noqa: E402
from sim_engine import SimState  # noqa: E402
from sim_faults import FaultManager  # noqa: E402
from sim_links import (  # noqa: E402
    LORA_MAX_PACKET_BYTES, RS485_MAX_BUFFER_BYTES, RS485_MAX_PAYLOAD,
    TCP_MAX_FRAME_BYTES, DeviceRegistry, LinkEvent, LoRaReassembler,
    RS485FrameParser, TcpCarrier, crc16_ccitt, decode_lora_fragment,
    encode_lora_fragments, encode_rs485_frame,
)
from sim_scenarios import ScenarioPlayer, load_scenario, validate_scenario  # noqa: E402
from sim_transport import TransportAdapter, TransportResult  # noqa: E402


def _load_gateway():
    spec = importlib.util.spec_from_file_location("edge_gateway_hardening_test", GATEWAY_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


GW = _load_gateway()


class FakeTransport(TransportAdapter):
    name = "fake"

    def __init__(self):
        self.sent: list[tuple[str, dict]] = []
        self.commands: list[dict] = []

    def send(self, path: str, payload: dict) -> TransportResult:
        self.sent.append((path, json.loads(json.dumps(payload, ensure_ascii=False))))
        return TransportResult(True, 200, {"code": 0, "data": {"inserted": 1}})

    def get(self, path: str) -> TransportResult:
        if path.endswith("/commands"):
            return TransportResult(True, 200, {"code": 0,
                                               "data": {"commands": list(self.commands)}})
        return TransportResult(True, 200, {"code": 0, "data": []})


def make_config(*, telemetry=1000, heartbeat=1000, command=1000, cache=100, queue=100,
                link=None, protocols=None):
    node = {
        "sn": "N-01", "name": "测试节点", "battery": 95, "rssi": -50,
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
    if link is not None:
        node["link"] = link
    cfg = {
        "version": 1, "role": "gateway",
        "farm": {"id": 1, "name": "测试农园"},
        "gateway": {"id": "GW-T", "command_node": "N-01", "irrigation_node": "N-01",
                    "local_rules": [],
                    "cache": {"max_messages": cache},
                    "queue": {"max_messages": queue}},
        "device": {"node_sn": "N-01"},
        "clock": {"seed": 123, "speed": 1.0, "start_time": "2026-12-17 08:00:00"},
        "sampling": {"telemetry_interval": telemetry, "heartbeat_interval": heartbeat,
                     "command_interval": command},
        "nodes": [node],
    }
    if protocols is not None:
        cfg["protocols"] = protocols
    return cfg


def make_engine(*, transport=None, paused=True, **cfg_kwargs):
    clock = VirtualClock(start_time="2026-12-17 08:00:00", speed=1.0, paused=paused)
    tr = transport or FakeTransport()
    st = SimState(config=make_config(**cfg_kwargs), clock=clock, transport=tr)
    return st, tr


# ---------------------------------------------------------------- 配置解析
def test_config_load_errors_are_clear(tmp_path):
    with pytest.raises(ValueError, match="配置文件不存在"):
        load_config(tmp_path / "absent.yaml")

    malformed = tmp_path / "bad.yaml"
    malformed.write_text("nodes: [", encoding="utf-8")
    with pytest.raises(ValueError, match="YAML"):
        load_config(malformed)

    non_map = tmp_path / "list.yaml"
    non_map.write_text("- a\n- b\n", encoding="utf-8")
    with pytest.raises(ValueError, match="映射"):
        load_config(non_map)

    cfg = load_config(SIM_DIR / "config.yaml")
    assert len(cfg["nodes"]) == 3
    assert cfg["gateway"]["queue"]["max_messages"] == 5000


def test_config_normalization_rejects_bad_values():
    bad_cases = [
        {"gateway": "bad"},
        {"gateway": {"cache": "bad"}},
        {"gateway": {"queue": {"max_messages": 0}}},
        {"clock": {"speed": float("inf")}},
        {"sampling": {"telemetry_interval": 0}},
        {"sampling": {"heartbeat_interval": float("nan")}},
        {"transport": {"type": "udp"}},
        {"transport": {"timeout": -1}},
        {"protocols": {"lora": "bad"}},
        {"protocols": {"lora": {"max_packet_bytes": 5}}},
        {"protocols": {"zigbee": {"carrier": "bluetooth"}}},
        {"nodes": [{"sn": "", "sensors": []}]},
        {"nodes": "not-a-list"},
        {"nodes": [{"sn": "X", "link": {"type": "zigbee", "carrier": "bluetooth"},
                    "sensors": []}]},
        {"nodes": [{"sn": "X", "link": {"type": "lora", "max_packet_bytes": 10},
                    "sensors": []}]},
        {"nodes": [{"sn": "X", "link": {"type": "rs485", "addr": 300}, "sensors": []}]},
        {"nodes": [{"sn": "X", "sensors": [{"code": "S", "range": [10, 1]}]}]},
        {"nodes": [{"sn": "X", "sensors": [{"code": "S", "physics": {"noise_std": -1}}]}]},
    ]
    for bad in bad_cases:
        with pytest.raises(ValueError):
            normalize_config(bad)

    clamped = normalize_config({
        "protocols": {"lora": {"loss_rate": 5}},
        "nodes": [{"sn": "X", "link": {"type": "lora", "loss_rate": -2,
                                       "max_packet_bytes": 20}, "sensors": []}],
    })
    assert clamped["protocols"]["lora"]["loss_rate"] == 1.0
    assert clamped["nodes"][0]["link"]["loss_rate"] == 0.0
    assert clamped["nodes"][0]["link"]["max_packet_bytes"] == 20


def test_scenario_validation_and_path_traversal(tmp_path):
    (tmp_path / "ok.yaml").write_text(
        "name: ok\nevents:\n  - at: 1\n    type: report_now\n", encoding="utf-8")
    cfg = {"scenarios": {"dir": str(tmp_path)}}
    assert load_scenario(cfg, "ok")["name"] == "ok"
    for bad in ("../ok", "..\\ok", "/etc/passwd", "", ".", "..", "sub/ok"):
        assert load_scenario(cfg, bad) is None
    with pytest.raises(ValueError):
        validate_scenario({"events": "bad"})
    with pytest.raises(ValueError):
        validate_scenario({"events": [{"type": "unknown"}]})
    with pytest.raises(ValueError):
        validate_scenario({"events": [{"type": "note", "at": "abc"}]})


# ---------------------------------------------------------------- 多协议适配器
def test_lora_fragment_and_reassembly_limits():
    with pytest.raises(ValueError):
        encode_lora_fragments(b"x" * 100, node_idx=1, msg_id=1, max_packet_bytes=5)
    with pytest.raises(ValueError):
        encode_lora_fragments(b"x" * 20000, node_idx=1, msg_id=1)
    with pytest.raises(ValueError):
        encode_lora_fragments(b"x" * 20, node_idx=300, msg_id=1)
    assert decode_lora_fragment(b"\x4c" + b"\x00" * LORA_MAX_PACKET_BYTES) is None

    reassembler = LoRaReassembler(max_entries=4, max_bytes=1024)
    for i in range(20):
        frag = encode_lora_fragments(b"a" * 100, node_idx=1, msg_id=100 + i)[0]
        reassembler.add(frag, now=float(i))
    assert len(reassembler) <= 4
    assert reassembler.buffered_bytes <= 1024
    before = len(reassembler)
    assert reassembler.purge(1000.0, older_than=60.0) == before
    assert len(reassembler) == 0 and reassembler.buffered_bytes == 0


def test_rs485_parser_malformed_length_and_buffer_bound():
    parser = RS485FrameParser()
    bad_header = b"\xAA\x55" + struct.pack("!BBBH", 1, 1, 1, RS485_MAX_PAYLOAD + 1)
    assert parser.feed(bad_header + b"junk") == []
    assert parser.invalid_frames >= 1
    frame = encode_rs485_frame(b"hello", addr=2, msg_type=1, msg_id=7)
    frames = parser.feed(frame)
    assert len(frames) == 1 and frames[0]["payload"] == b"hello"
    assert frames[0]["crc_ok"] is True

    parser2 = RS485FrameParser()
    parser2.feed(b"\xAA\x55" + struct.pack("!BBBH", 1, 1, 1, RS485_MAX_PAYLOAD)
                 + b"\x00" * (RS485_MAX_BUFFER_BYTES + 500))
    assert len(parser2.buffer) <= RS485_MAX_BUFFER_BYTES


def test_tcp_carrier_rejects_oversized_length_prefix():
    carrier = TcpCarrier()
    try:
        carrier.client.sendall(struct.pack("!I", TCP_MAX_FRAME_BYTES + 1) + b"x" * 16)
        for _ in range(50):
            carrier.poll()
            if carrier.invalid_frames:
                break
            time.sleep(0.01)
        assert carrier.invalid_frames >= 1
        assert carrier.buf == bytearray()
    finally:
        carrier.close()


def test_windows_pty_fallback_to_memory_carrier(monkeypatch):
    import sim_links as sl
    monkeypatch.setattr(sl, "pty", None)
    monkeypatch.setattr(sl, "tty", None)
    with pytest.raises(OSError):
        sl.PtyCarrier()

    node = {"sn": "R1", "link": {"type": "rs485", "addr": 5,
                                 "min_delay_ms": 1, "max_delay_ms": 2}}
    registry = DeviceRegistry()
    registry.register(node)
    adapter = sl.RS485Adapter(registry, random.Random(1),
                              {"min_delay_ms": 1, "max_delay_ms": 2})
    try:
        adapter.add_node(node)
        event = LinkEvent(node_sn="R1", ts="2026-12-18 08:00:00", seq=1,
                          msg_id="m1", msg_type="telemetry", payload={"v": 1})
        items = adapter.send_event(node, event, 0.0)
        adapter.transmit(items[0])
        got = adapter.poll(1.0)
        assert len(got) == 1 and got[0].msg_id == "m1"
        snap = adapter.snapshot()
        assert snap["carrier"]["type"] == "memory"
        assert "PTY" in snap["fallback"]
        assert snap["port"] is None
    finally:
        adapter.close()


def test_zigbee_and_lora_pending_caps(monkeypatch):
    import sim_links as sl

    monkeypatch.setattr(sl, "LORA_MAX_PENDING", 2)
    lora_node = {"sn": "L1", "link": {"type": "lora", "loss_rate": 0.0,
                                      "min_delay_ms": 1, "max_delay_ms": 2,
                                      "max_retries": 0}}
    reg = DeviceRegistry()
    reg.register(lora_node)
    lora = sl.LoRaAdapter(reg, random.Random(1),
                          {"loss_rate": 0.0, "min_delay_ms": 1, "max_delay_ms": 2,
                           "max_retries": 0})
    try:
        lora.add_node(lora_node)
        for i in range(5):
            event = LinkEvent(node_sn="L1", ts="t", seq=i, msg_id=f"lm{i}",
                              msg_type="telemetry", payload={"i": i})
            lora.send_event(lora_node, event, float(i))
        assert len(lora.pending) <= 2
        assert lora.stats["pending_dropped"] >= 3
    finally:
        lora.close()

    monkeypatch.setattr(sl, "ZIGBEE_MAX_SLEEP_BUFFER", 3)
    zb_node = {"sn": "Z1", "link": {"type": "zigbee", "sleep_interval_sec": 1000,
                                    "min_delay_ms": 1, "max_delay_ms": 2,
                                    "reroute_probability": 0.0, "outage_probability": 0.0}}
    reg2 = DeviceRegistry()
    reg2.register(zb_node)
    zb = sl.ZigBeeAdapter(reg2, random.Random(1),
                          {"sleep_interval_sec": 1000, "min_delay_ms": 1, "max_delay_ms": 2,
                           "reroute_probability": 0.0, "outage_probability": 0.0})
    try:
        zb.add_node(zb_node)
        for i in range(5):
            event = LinkEvent(node_sn="Z1", ts="t", seq=i, msg_id=f"zm{i}",
                              msg_type="telemetry", payload={"i": i})
            zb.send_event(zb_node, event, 0.0)
        assert len(zb.state["Z1"]["buffers"]) == 3
        assert zb.stats["sleep_dropped"] == 2
    finally:
        zb.close()

    monkeypatch.setattr(sl, "RS485_MAX_PENDING", 2)
    rs_node = {"sn": "R1", "link": {"type": "rs485", "addr": 11,
                                    "min_delay_ms": 1, "max_delay_ms": 2}}
    reg3 = DeviceRegistry()
    reg3.register(rs_node)
    rs = sl.RS485Adapter(reg3, random.Random(1),
                         {"min_delay_ms": 1, "max_delay_ms": 2})
    try:
        rs.add_node(rs_node)
        for i in range(5):
            event = LinkEvent(node_sn="R1", ts="t", seq=i, msg_id=f"rm{i}",
                              msg_type="telemetry", payload={"i": i})
            rs.send_event(rs_node, event, 0.0)
        assert len(rs.pending) <= 2
        assert rs.stats["pending_dropped"] >= 3
        rs.tick(1000.0)
        assert len(rs.pending) == 0
        assert rs.stats["pending_expired"] >= 2
    finally:
        rs.close()


def test_link_manager_scheduled_and_notice_caps(monkeypatch):
    import sim_links as sl
    monkeypatch.setattr(sl, "LINKS_MAX_SCHEDULED", 2)
    cfg = normalize_config(make_config(link={"type": "wifi-http"}))
    registry = DeviceRegistry()
    manager = sl.LinkManager(cfg, registry, random.Random(1))
    node = cfg["nodes"][0]
    try:
        for i in range(4):
            event = LinkEvent(node_sn="N-01", ts="t", seq=i, msg_id=f"m{i}",
                              msg_type="telemetry", payload={"i": i})
            manager.send_event(node, event, 0.0)
        snap = manager.snapshot()
        assert snap["scheduled"] <= 2
        assert snap["dropped_scheduled"] >= 2

        monkeypatch.setattr(sl, "MAX_NOTICES", 3)
        adapter = manager.adapters["wifi-http"]
        for i in range(10):
            adapter.add_notice(f"n{i}")
        assert adapter.drain_notices() == ["n7", "n8", "n9"]
    finally:
        manager.close()


def test_engine_links_snapshot_concurrency_no_deadlock():
    st, _tr = make_engine(
        telemetry=1000, heartbeat=1000, command=1000,
        link={"type": "zigbee", "min_delay_ms": 1, "max_delay_ms": 2,
              "reroute_probability": 0.0, "outage_probability": 0.0})
    errors: list[Exception] = []

    def ticker():
        try:
            for _ in range(60):
                st.step(0.01)
        except Exception as exc:  # pragma: no cover - 失败时暴露错误类型
            errors.append(exc)

    def snapshotter():
        try:
            for _ in range(60):
                st.snapshot()
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    try:
        t1 = threading.Thread(target=ticker)
        t2 = threading.Thread(target=snapshotter)
        t1.start()
        t2.start()
        t1.join(timeout=10)
        t2.join(timeout=10)
        assert not t1.is_alive() and not t2.is_alive()
        assert not errors
    finally:
        st.close()


# ---------------------------------------------------------------- 引擎健壮性
def test_engine_params_validation_queue_and_cache_caps():
    st, _tr = make_engine(queue=2, cache=1)
    try:
        for bad in ({"speed": -1}, {"speed": float("nan")},
                    {"actuator_mode": "bad"}, {"interval": 0},
                    {"heartbeat_interval": 1e9}, {"seed": "abc"}):
            with pytest.raises(ValueError):
                st.set_params(bad)
        applied = st.set_params({"speed": 5, "interval": 2, "actuator_mode": "on",
                                 "sensor_params": {"S-02": {"evaporation_per_hour": 18}}})
        assert applied["speed"] == 5.0 and st.actuator_mode == "on"
        assert st.interval == 2.0

        for i in range(5):
            st._enqueue("telemetry", "N-01", "/api/telemetry/batch",
                        {"node_sn": "N-01", "measurements": [{"i": i}]}, 0.0)
        assert len(st.outbox) == 2
        assert st.stats["queue_dropped"] == 3

        for i in range(3):
            st._cache_message({"id": i, "kind": "telemetry", "node_sn": "N-01",
                               "path": "/api/telemetry/batch", "payload": {}}, 0.0)
        assert len(st.cache) == 1
        assert st.stats["cache_dropped"] == 2
    finally:
        st.close()


class BrokenTransport(TransportAdapter):
    name = "broken"

    def __init__(self, mode="raise"):
        self.mode = mode
        self.send_calls = 0
        self.get_calls = 0

    def send(self, path: str, payload: dict) -> TransportResult:
        self.send_calls += 1
        raise RuntimeError("socket exploded")

    def get(self, path: str) -> TransportResult:
        self.get_calls += 1
        if self.mode == "raise":
            raise RuntimeError("get exploded")
        if self.mode == "malformed":
            return TransportResult(True, 200, {"code": 0, "data": {"commands": "bad"}})
        return TransportResult(True, 200, {"code": 0, "data": {"commands": [
            None, "x", {},
            {"action": "start", "task_id": "", "duration_sec": 1},
            {"action": "start", "task_id": "T1", "duration_sec": float("nan")},
            {"action": "stop", "task_id": "T2"},
        ]}})


def test_engine_handles_transport_exceptions_and_malformed_commands():
    tr = BrokenTransport("raise")
    st = SimState(config=make_config(command=0.1), clock=VirtualClock(
        "2026-12-17 08:00:00", paused=True), transport=tr)
    try:
        st._poll_commands(st.clock.now())
        assert tr.get_calls == 1
        st._enqueue("telemetry", "N-01", "/api/telemetry/batch",
                    {"node_sn": "N-01", "measurements": []}, 0.0)
        st._deliver_due(0.0, force_all=True)
        assert tr.send_calls == 1
        assert st.stats["failed"] >= 1
        assert len(st.cache) == 1
        assert "异常" in st.last_error
    finally:
        st.close()

    tr2 = BrokenTransport("malformed")
    st2 = SimState(config=make_config(command=0.1), clock=VirtualClock(
        "2026-12-17 08:00:00", paused=True), transport=tr2)
    try:
        st2._poll_commands(st2.clock.now())
        assert st2.active_task is None
    finally:
        st2.close()

    tr3 = BrokenTransport("weird")
    st3 = SimState(config=make_config(command=0.1), clock=VirtualClock(
        "2026-12-17 08:00:00", paused=True), transport=tr3)
    try:
        st3._poll_commands(st3.clock.now())
        assert st3.active_task is not None
        assert st3.active_task["task_id"] == "T1"
        assert st3.active_task["duration"] == 300.0
    finally:
        st3.close()


def test_fault_manager_caps_recovered_and_clamps_rates():
    fm = FaultManager(random.Random(1))
    for i in range(250):
        fm.inject("node_offline", target=f"N{i}", duration=1, now=0)
        fm.tick(2.0)
    assert len(fm.recovered) <= 200
    fm.inject("packet_loss", params={"loss_rate": 5}, now=0)
    assert fm.should_drop("N-01") is True
    fm.clear(all_faults=True)
    fm.inject("packet_loss", params={"loss_rate": -3}, now=0)
    assert fm.should_drop("N-01") is False


def test_http_transport_error_messages_are_sanitized(monkeypatch):
    from sim_transport import HttpTransport
    tr = HttpTransport("http://127.0.0.1:1", timeout=0.2)
    res = tr.send("/api/telemetry/batch", {"node_sn": "N-01"})
    assert not res.ok
    assert "连接平台失败" in res.error
    assert "127.0.0.1" not in res.error
    res_get = tr.get("/api/devices/N-01/commands")
    assert not res_get.ok and "连接平台失败" in res_get.error

    class BigHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def do_POST(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            body = json.dumps({"code": 0, "data": {"pad": "x" * 200}}).encode()
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), BigHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        import sim_transport as st_mod
        monkeypatch.setattr(st_mod, "MAX_HTTP_RESPONSE_BYTES", 32)
        small = HttpTransport(f"http://127.0.0.1:{server.server_address[1]}", timeout=2)
        res_big = small.send("/api/telemetry/batch", {"node_sn": "N-01"})
        assert not res_big.ok and "响应过大" in res_big.error
    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------- 面板暴露面
def test_panel_post_hardening_and_error_sanitization(monkeypatch, tmp_path):
    import computer_simulator as cs
    monkeypatch.setattr(cs, "camera_poll_loop", lambda state: None)
    st, _tr = make_engine()
    server = cs.start_panel(st, 0, video_manager=None, videos_dir=str(tmp_path))
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def post(path, payload, headers=None):
        data = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
        req_headers = {"Content-Type": "application/json"}
        req_headers.update(headers or {})
        req = urllib.request.Request(base + path, data=data, method="POST",
                                     headers=req_headers)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    try:
        with urllib.request.urlopen(base + "/api/state", timeout=5) as resp:
            assert resp.headers["X-Content-Type-Options"] == "nosniff"
            assert resp.headers["X-Frame-Options"] == "SAMEORIGIN"
            assert resp.headers["Referrer-Policy"] == "same-origin"

        status, body = post("/api/control/pause", {}, {"Origin": "http://evil.example"})
        assert status == 403 and "拒绝跨站" in body["message"]
        status, _ = post("/api/control/pause", {}, {"Sec-Fetch-Site": "cross-site"})
        assert status == 403
        status, _ = post("/api/control/pause", {}, {"Sec-Fetch-Site": "same-site"})
        assert status == 403

        status, body = post("/api/params", b"not-json")
        assert status == 400 and body["message"] == "请求参数不正确"
        status, body = post("/api/params", [1, 2, 3])
        assert status == 400 and body["message"] == "请求参数不正确"
        status, body = post("/api/params", {"speed": -5})
        assert status == 400 and body["message"] == "请求参数不正确"
        assert st.clock.speed() == 1.0

        status, body = post("/api/params", {"speed": 5})
        assert status == 200 and body["ok"] and st.clock.speed() == 5.0

        req_big = urllib.request.Request(
            base + "/api/params", data=b"{}", method="POST",
            headers={"Content-Type": "application/json",
                     "Content-Length": str(cs.PANEL_MAX_BODY_BYTES + 1)})
        commit_status, commit_body = 200, {}
        try:
            urllib.request.urlopen(req_big, timeout=5)
        except urllib.error.HTTPError as exc:
            commit_status = exc.code
            commit_body = json.loads(exc.read().decode("utf-8"))
        status, body = commit_status, commit_body
        assert status == 413 and "请求体过大" in body["message"]

        status, body = post("/api/video/load", {"name": "../secret.mp4"})
        assert status in (400, 404)
        assert "secret" not in body["message"]
    finally:
        st.close()
        server.shutdown()
        server.server_close()


def test_panel_html_escapes_dynamic_fields():
    html = (SIM_DIR / "simulator_panel.html").read_text(encoding="utf-8")
    assert "esc(MODE_TEXT[a.mode]" in html
    assert 'data-cam-preview="${esc(id)}"' in html
    assert 'data-cam-box="${esc(id)}"' in html
    assert 'data-cam="${esc(c.camera_id)}"' in html


# ---------------------------------------------------------------- 边缘网关
def test_gateway_config_validation(monkeypatch):
    for key in GW.ENV_MAP:
        monkeypatch.delenv(key, raising=False)
    cfg = GW.merge_config({})
    assert cfg["cloud"]["passthrough_prefixes"] == ["/api/devices/", "/api/cameras"]
    assert cfg["storage"]["max_rows"] == 5000
    assert cfg["storage"]["max_pending"] == 2000
    assert cfg["auth"]["token"] == ""

    cfg2 = GW.merge_config({
        "cloud": {"passthrough_prefixes": "/api/cameras, /api/devices/"},
        "auth": {"token": "  tok  "},
        "storage": {"max_pending": 999999, "max_rows": 100},
    })
    assert cfg2["cloud"]["passthrough_prefixes"] == ["/api/cameras", "/api/devices/"]
    assert cfg2["auth"]["token"] == "tok"
    assert cfg2["storage"]["max_pending"] <= cfg2["storage"]["max_rows"]

    assert GW.merge_config({"auth": {"token": None}})["auth"]["token"] == ""
    for bad in ({"listen": "x"}, {"listen": {"port": 0}},
                {"cloud": {"timeout_sec": 0}},
                {"cloud": {"base_url": "ftp://example"}},
                {"storage": {"max_rows": "bad"}},
                {"auth": "bad"}):
        with pytest.raises(SystemExit):
            GW.merge_config(bad)


def test_gateway_store_queue_full_idempotency_and_pruning(tmp_path):
    db = tmp_path / "q.db"
    store = GW.Store(str(db), max_rows=10, max_pending=2, retention_sec=60)
    try:
        queued, seq1, pending = store.enqueue(
            "m1", "/api/devices/heartbeat", "{}", "N-1", "heartbeat", True)
        assert queued is True and seq1 == 1 and pending == 1
        queued, seq2, pending = store.enqueue(
            "m2", "/api/devices/heartbeat", "{}", "N-2", "heartbeat", True)
        assert queued is True and pending == 2

        # 队列满时重复 msg_id 仍幂等返回，不报错
        queued, seq, pending = store.enqueue(
            "m1", "/api/devices/heartbeat", "{}", "N-1", "heartbeat", True)
        assert queued is False and seq == 1 and pending == 2
        with pytest.raises(GW.QueueFullError):
            store.enqueue("m3", "/api/devices/heartbeat", "{}", "N-3", "heartbeat", True)

        store.mark_delivered(seq1, "m1", 200, {})
        queued, seq3, pending = store.enqueue(
            "m3", "/api/devices/heartbeat", "{}", "N-3", "heartbeat", True)
        assert queued is True and pending == 2
        store.mark_delivered(seq2, "m2", 200, {})
        store.mark_delivered(seq3, "m3", 200, {})

        with sqlite3.connect(db) as conn:
            conn.execute("UPDATE outbox SET updated_at=? WHERE msg_id='m1'",
                         (time.time() - 3600,))
        assert store.prune() >= 1

        for i in range(12):
            queued, seq_i, _pending = store.enqueue(
                f"loop-{i}", "/api/devices/heartbeat", "{}", "N-9", "heartbeat", True)
            assert queued
            store.mark_delivered(seq_i, f"loop-{i}", 200, {})
        assert store.stats()["total"] <= 10
    finally:
        store.close()


def _start_gateway(cfg, db_path):
    store = GW.Store(str(db_path),
                     max_rows=cfg["storage"]["max_rows"],
                     max_pending=cfg["storage"]["max_pending"],
                     retention_sec=cfg["storage"]["retention_sec"])
    server = GW.GatewayHTTPServer(("127.0.0.1", 0), GW.GatewayHandler, cfg, store,
                                  threading.Event(), time.time())
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05},
                              daemon=True)
    thread.start()
    return server, store, thread


def _stop_gateway(server, store, thread):
    server.shutdown()
    server.server_close()
    thread.join(timeout=3)
    store.close()


def _http_json(url, method="GET", payload=None, headers=None):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    hdrs = {"Content-Type": "application/json"} if data is not None else {}
    hdrs.update(headers or {})
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


class MockCloudHandler(BaseHTTPRequestHandler):
    paths: list[tuple[str, str]] = []
    status_code = 200
    body = {"code": 0, "message": "ok", "data": []}

    def log_message(self, fmt, *args):
        return

    def _reply(self):
        type(self).paths.append((self.command, self.path))
        raw = json.dumps(self.body, ensure_ascii=False).encode("utf-8")
        self.send_response(self.status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self._reply()

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        self._reply()


def _start_mock_cloud():
    MockCloudHandler.paths = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), MockCloudHandler)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05},
                              daemon=True)
    thread.start()
    return server, thread


def test_gateway_auth_queue_full_passthrough_and_body_limit(tmp_path, monkeypatch):
    for key in GW.ENV_MAP:
        monkeypatch.delenv(key, raising=False)
    cloud, cloud_thread = _start_mock_cloud()
    cloud_url = f"http://127.0.0.1:{cloud.server_address[1]}"
    cfg = GW.merge_config({
        "cloud": {"base_url": cloud_url, "passthrough": True,
                  "passthrough_prefixes": ["/api/devices/", "/api/cameras"]},
        "storage": {"db_path": str(tmp_path / "gw.db"), "max_rows": 10,
                    "max_pending": 1, "retention_sec": 60},
        "auth": {"token": "sekret"},
    })
    server, store, thread = _start_gateway(cfg, tmp_path / "gw.db")
    port = server.server_address[1]
    base = f"http://127.0.0.1:{port}"
    try:
        status, body = _http_json(base + "/health")
        assert status == 401 and body["code"] == 40101
        status, _ = _http_json(base + "/health", headers={"X-Gateway-Token": "wrong"})
        assert status == 401
        status, body = _http_json(base + "/health", headers={"X-Gateway-Token": "sekret"})
        assert status == 200 and body["service"] == "micro-farm-edge-gateway"
        status, _ = _http_json(base + "/health",
                               headers={"Authorization": "Bearer sekret"})
        assert status == 200

        hb = {"node_sn": "N-1", "battery": 90}
        status, body = _http_json(base + "/api/devices/heartbeat", "POST", hb,
                                  {"X-Gateway-Token": "sekret", "X-Msg-Id": "dup-1"})
        assert status == 200 and body["data"]["duplicate"] is False
        # 同 msg_id 幂等（即使待发送已满）
        status, body = _http_json(base + "/api/devices/heartbeat", "POST", hb,
                                  {"X-Gateway-Token": "sekret", "X-Msg-Id": "dup-1"})
        assert status == 200 and body["data"]["duplicate"] is True

        # 不同 msg_id 在队列已满时被拒绝
        status, body = _http_json(base + "/api/devices/heartbeat", "POST", hb,
                                  {"X-Gateway-Token": "sekret", "X-Msg-Id": "dup-2"})
        assert status == 503 and body["code"] == 50301

        # 超长请求体：服务端不读取请求体直接返回 413
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.putrequest("POST", "/api/telemetry/batch")
        conn.putheader("Content-Type", "application/json")
        conn.putheader("Content-Length", str(GW.MAX_BODY_BYTES + 1))
        conn.putheader("X-Gateway-Token", "sekret")
        conn.endheaders()
        resp = conn.getresponse()
        assert resp.status == 413
        conn.close()

        # 白名单直通
        status, body = _http_json(base + "/api/cameras",
                                  headers={"X-Gateway-Token": "sekret"})
        assert status == 200 and body["code"] == 0
        status, body = _http_json(base + "/api/devices/N-01/commands/T1/ack", "POST",
                                  {"status": "done"},
                                  {"X-Gateway-Token": "sekret"})
        assert status == 200 and body["code"] == 0

        # 非白名单与编码路径穿越均拒绝，且不会请求云端
        before = list(MockCloudHandler.paths)
        status, body = _http_json(base + "/api/secret",
                                  headers={"X-Gateway-Token": "sekret"})
        assert status == 403 and body["code"] == 40301
        status, body = _http_json(base + "/api/cameras/%2e%2e/secret",
                                  headers={"X-Gateway-Token": "sekret"})
        assert status == 403 and body["code"] == 40301
        assert MockCloudHandler.paths == before
    finally:
        _stop_gateway(server, store, thread)
        cloud.shutdown()
        cloud.server_close()
        cloud_thread.join(timeout=3)


def test_gateway_passthrough_and_forwarder_errors_are_sanitized(tmp_path, monkeypatch):
    for key in GW.ENV_MAP:
        monkeypatch.delenv(key, raising=False)
    cfg = GW.merge_config({
        "cloud": {"base_url": "http://127.0.0.1:1", "passthrough": True,
                  "passthrough_timeout_sec": 0.3},
        "storage": {"db_path": str(tmp_path / "gw2.db")},
    })
    server, store, thread = _start_gateway(cfg, tmp_path / "gw2.db")
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        status, body = _http_json(base + "/api/cameras")
        assert status == 502 and body["code"] == 50201
        assert "云端不可达" in body["message"]
        assert "Errno" not in body["message"] and "127.0.0.1" not in body["message"]

        forwarder = GW.Forwarder(store, cfg, threading.Event())
        item = {"seq": 1, "path": "/api/devices/heartbeat", "body": "{}",
                "msg_id": "m1"}
        result, code, error = forwarder._send(item)
        assert result == "retry" and code is None
        assert error == "network error"
    finally:
        _stop_gateway(server, store, thread)


def test_gateway_status_page_escapes_fields():
    page = GW.STATUS_PAGE
    assert "function escapeHtml" in page
    assert "${escapeHtml(r.seq)}" in page
    assert "${escapeHtml(r.path)}" in page
    assert "${escapeHtml(r.msg_id)}" in page
    assert "${escapeHtml(r.last_error)}" in page


# ---------------------------------------------------------------- 本地一键自检
def test_preflight_skip_services_failure_hint_and_pass(capsys):
    import preflight
    busy = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    busy.bind(("127.0.0.1", 0))
    busy_port = busy.getsockname()[1]
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    free_port = probe.getsockname()[1]
    probe.close()
    try:
        rc = preflight.run_cli([
            "--config", str(SIM_DIR / "config.yaml"),
            "--skip-backend", "--skip-camera", "--skip-gateway",
            "--panel-port", str(busy_port), "--video-port", str(free_port),
        ])
        out = capsys.readouterr().out
        assert rc == 1
        assert "[FAIL] 面板端口" in out and "下一步" in out
        assert "[PASS] 协议适配器 [lora]" in out
        assert "[PASS] 协议适配器 [zigbee]" in out
        assert "[PASS] 协议适配器 [rs485]" in out
        assert "[PASS] 协议适配器 [wifi-http]" in out
    finally:
        busy.close()

    rc2 = preflight.run_cli([
        "--config", str(SIM_DIR / "config.yaml"),
        "--skip-backend", "--skip-camera", "--skip-gateway",
        "--panel-port", str(free_port), "--video-port", str(free_port),
    ])
    out2 = capsys.readouterr().out
    assert rc2 == 0 and "[FAIL]" not in out2
    assert "[PASS] 配置加载" in out2

    rc3 = preflight.run_cli([
        "--config", str(Path("/no/such/config.yaml")),
        "--skip-backend", "--skip-camera", "--skip-gateway", "--skip-protocols",
        "--panel-port", str(free_port), "--video-port", str(free_port),
    ])
    out3 = capsys.readouterr().out
    assert rc3 == 1
    assert "[FAIL] 配置加载" in out3 and "下一步" in out3


def test_preflight_reports_pass_against_local_services():
    import preflight

    class CameraHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def do_GET(self):
            if self.path == "/health":
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")
            else:
                self.send_response(404)
                self.end_headers()

    class ApiHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def do_GET(self):
            if self.path == "/healthz":
                payload = {"status": "ok"}
            elif self.path == "/health":
                payload = {"status": "ok", "service": "micro-farm-edge-gateway",
                           "queue": {"pending": 0}}
            else:
                payload = {"code": 404}
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(200 if self.path in ("/healthz", "/health") else 404)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    def start(handler):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05},
                              daemon=True)
        th.start()
        return srv, th

    camera, camera_th = start(CameraHandler)
    api, api_th = start(ApiHandler)
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    panel_free = probe.getsockname()[1]
    probe.close()
    try:
        camera_url = f"http://127.0.0.1:{camera.server_address[1]}"
        api_url = f"http://127.0.0.1:{api.server_address[1]}"
        rc = preflight.run_cli([
            "--config", str(SIM_DIR / "config.yaml"),
            "--url", api_url,
            "--camera-url", camera_url,
            "--video-port", str(camera.server_address[1]),
            "--gateway-url", api_url,
            "--panel-port", str(panel_free),
        ])
        assert rc == 0
    finally:
        camera.shutdown()
        camera.server_close()
        camera_th.join(timeout=3)
        api.shutdown()
        api.server_close()
        api_th.join(timeout=3)
