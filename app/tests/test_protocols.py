# -*- coding: utf-8 -*-
"""多协议链路适配器与网关协议适配层测试。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SIM_DIR = ROOT / "simulator"
APP_DIR = ROOT / "app"
for _p in (str(SIM_DIR), str(APP_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import db as dbx  # noqa: E402
from sim_clock import VirtualClock  # noqa: E402
from sim_config import load_config, normalize_config  # noqa: E402
from sim_engine import SimState  # noqa: E402
from sim_links import (  # noqa: E402
    LORA_MAX_PACKET_BYTES, DeviceRegistry, LinkEvent, LoRaReassembler,
    PtyCarrier, RS485FrameParser, TcpCarrier, UdpCarrier,
    crc16_ccitt, decode_lora_fragment, decode_zigbee_frame, encode_lora_fragments,
    encode_rs485_frame, encode_zigbee_frame,
)
from sim_transport import TransportAdapter, TransportResult  # noqa: E402


class FakeTransport(TransportAdapter):
    name = "fake"

    def __init__(self):
        self.sent: list[tuple[str, dict]] = []
        self.fail = False

    def send(self, path: str, payload: dict) -> TransportResult:
        if self.fail:
            return TransportResult(False, 0, {}, "offline")
        self.sent.append((path, json.loads(json.dumps(payload, ensure_ascii=False))))
        return TransportResult(True, 200, {"code": 0, "data": {"inserted": 1}})

    def get(self, path: str) -> TransportResult:
        if self.fail:
            return TransportResult(False, 0, {}, "offline")
        return TransportResult(True, 200, {"code": 0, "data": {"commands": []}})


def make_config(link: dict | str, *, sensors: int = 1, sampling: float = 1000,
                local_rules=None, seed: int = 42, protocols: dict | None = None):
    sensor_list = []
    base_sensors = [
        ("S-02", "soil_moisture", "土壤湿度", "%", [0, 100],
         {"model": "soil_moisture", "initial": 50, "evaporation_per_hour": 36,
          "irrigation_per_sec": 0.5, "noise_std": 0}),
        ("S-04", "air_temperature", "空气温度", "℃", [-10, 50],
         {"model": "constant", "value": 22, "noise_std": 0}),
        ("S-05", "air_humidity", "空气湿度", "%", [0, 100],
         {"model": "constant", "value": 60, "noise_std": 0}),
        ("S-06", "light", "光照", "lux", [0, 100000],
         {"model": "constant", "value": 30000, "noise_std": 0}),
    ]
    for code, metric, name, unit, rng, physics in base_sensors[:sensors]:
        sensor_list.append({"code": code, "name": name, "metric": metric, "unit": unit,
                            "range": rng, "physics": physics})
    cfg = {
        "version": 1, "role": "gateway",
        "farm": {"id": 1, "name": "协议测试农园"},
        "gateway": {"id": "GW-T", "command_node": "N-01", "irrigation_node": "N-01",
                    "local_rules": local_rules if local_rules is not None else [],
                    "cache": {"max_messages": 1000}},
        "device": {"node_sn": "N-01"},
        "clock": {"seed": seed, "speed": 1.0, "start_time": "2026-12-17 08:00:00"},
        "sampling": {"telemetry_interval": sampling, "heartbeat_interval": 1000,
                     "command_interval": 1000},
        "nodes": [{"sn": "N-01", "name": "协议节点", "battery": 90, "rssi": -60,
                   "link": link, "sensors": sensor_list}],
    }
    if protocols:
        cfg["protocols"] = protocols
    return cfg


def make_engine(link, *, transport=None, sensors=1, sampling=1000, local_rules=None,
                seed=42, protocols=None):
    tr = transport or FakeTransport()
    clock = VirtualClock("2026-12-17 08:00:00", speed=1.0, paused=True)
    st = SimState(config=make_config(link, sensors=sensors, sampling=sampling,
                                     local_rules=local_rules, seed=seed,
                                     protocols=protocols),
                  clock=clock, transport=tr)
    return st, tr


def advance(st, total: float, step: float = 0.05):
    count = max(1, int(round(total / step)))
    for _ in range(count):
        st.step(step)


# ---------------------------------------------------------------- 配置
def test_link_configurable_and_protocol_defaults():
    cfg = load_config()
    assert len(cfg["nodes"]) == 3
    assert all(n["link"]["type"] == "wifi-http" for n in cfg["nodes"])
    lora = cfg["protocols"]["lora"]
    assert lora["max_packet_bytes"] == 51
    assert lora["min_delay_ms"] == 200 and lora["max_delay_ms"] == 2000
    assert 0.05 <= lora["loss_rate"] <= 0.15
    zigbee = cfg["protocols"]["zigbee"]
    assert zigbee["min_delay_ms"] == 50 and zigbee["max_delay_ms"] == 200
    assert zigbee["carrier"] in ("udp", "tcp")

    # 字符串/别名/字典方式均可配置
    cfg2 = normalize_config({
        "nodes": [
            {"sn": "A", "link": "lora", "sensors": []},
            {"sn": "B", "link_type": "serial", "sensors": []},
            {"sn": "C", "link": {"type": "zigbee", "carrier": "tcp"}, "sensors": []},
        ],
    })
    assert [n["link"]["type"] for n in cfg2["nodes"]] == ["lora", "rs485", "zigbee"]
    with pytest.raises(ValueError):
        normalize_config({"nodes": [{"sn": "X", "link": "bluetooth", "sensors": []}]})

    mixed = load_config(SIM_DIR / "config_mixed.yaml")
    counts = {}
    for node in mixed["nodes"]:
        counts[node["link"]["type"]] = counts.get(node["link"]["type"], 0) + 1
    assert counts == {"wifi-http": 2, "zigbee": 2, "lora": 2, "rs485": 2}
    assert mixed["gateway"]["irrigation_node"] == "LORA-01"


# ---------------------------------------------------------------- 载波与帧
@pytest.mark.skipif(sys.platform == "win32", reason="PTY 伪串口仅支持 Unix")
def test_carriers_udp_tcp_pty_roundtrip():
    for carrier_cls in (UdpCarrier, TcpCarrier, PtyCarrier):
        carrier = carrier_cls()
        try:
            carrier.send(b"frame-1")
            carrier.send(b"frame-2")
            chunks = carrier.poll()
            data = b"".join(chunks)
            assert b"frame-1" in data and b"frame-2" in data
            info = carrier.info()
            assert info["type"] in ("udp", "tcp", "pty")
            if carrier_cls is PtyCarrier:
                assert carrier.port.startswith("/dev/pts/")
        finally:
            carrier.close()


# ---------------------------------------------------------------- LoRa
def test_lora_fragment_max51_and_reassembly():
    payload = json.dumps({"node_sn": "LORA-01", "measurements": [
        {"sensor_code": "S-02", "value": 58.12}]}).encode("utf-8")
    fragments = encode_lora_fragments(payload, node_idx=7, msg_id=12345, attempt=0)
    assert len(fragments) > 1
    assert all(len(f) <= LORA_MAX_PACKET_BYTES for f in fragments)
    assert max(len(f) for f in fragments) == LORA_MAX_PACKET_BYTES
    header = decode_lora_fragment(fragments[0])
    assert header["frag_total"] == len(fragments) and header["frag_idx"] == 0

    reassembler = LoRaReassembler()
    for frag in fragments[:-1]:
        key, out = reassembler.add(frag)
        assert out is None
    key, out = reassembler.add(fragments[-1])
    assert out == payload
    assert key == (7, 12345, 0)
    assert reassembler.add(b"bad") == (None, None)


def test_lora_adapter_fragmentation_delay_rssi_snr():
    st, tr = make_engine({
        "type": "lora", "loss_rate": 0.0, "min_delay_ms": 200, "max_delay_ms": 2000,
        "rssi_dbm": -113, "snr_db": 6.5, "max_packet_bytes": 51,
    }, sensors=2)
    try:
        st.tick()
        advance(st, 2.5, 0.1)
        snap = st.snapshot()
        metrics = snap["protocol_metrics"]["lora"]
        assert metrics["messages_delivered"] >= 2
        assert metrics["packets_sent"] > 2  # 长负载被分片
        assert metrics["loss_rate"] == 0.0
        assert metrics["carrier"]["type"] == "udp"
        assert metrics["carrier"]["sent_bytes_max"] <= LORA_MAX_PACKET_BYTES
        reg = snap["device_registry"][0]
        quality = reg["last_link_quality"]
        assert quality["rssi"] == -113 and quality["snr"] == 6.5
        assert 200 <= quality["rtt_ms"] <= 2000
        assert quality["fragments"] > 1 and quality["packet_size_limit"] == 51
        assert len(tr.sent) >= 2
    finally:
        st.close()


def test_lora_loss_retransmission_and_failure_metrics():
    st, tr = make_engine({
        "type": "lora", "loss_rate": 1.0, "min_delay_ms": 20, "max_delay_ms": 30,
        "max_retries": 2, "retry_interval_ms": 50,
    })
    try:
        st.tick()
        advance(st, 0.5, 0.05)
        metrics = st.snapshot()["protocol_metrics"]["lora"]
        assert metrics["messages_sent"] >= 2
        assert metrics["messages_delivered"] == 0
        assert metrics["messages_lost"] >= 2
        assert metrics["packets_lost"] == metrics["packets_sent"] > 0
        assert metrics["retransmissions"] >= 4  # 2 条消息各重传 2 次
        assert len(tr.sent) == 0
    finally:
        st.close()

    st2, tr2 = make_engine({
        "type": "lora", "loss_rate": 0.10, "min_delay_ms": 10, "max_delay_ms": 20,
        "max_retries": 3, "retry_interval_ms": 50,
    }, seed=7)
    try:
        for i in range(8):
            st2.force_report_now()
            advance(st2, 0.2 + i * 0.1, 0.05)
        metrics = st2.snapshot()["protocol_metrics"]["lora"]
        assert metrics["retransmissions"] > 0
        assert metrics["packets_lost"] > 0
        assert 0 < metrics["loss_rate"] < 1
        assert metrics["messages_delivered"] > 0
    finally:
        st2.close()


# ---------------------------------------------------------------- ZigBee
def test_zigbee_multihop_reroute_delay_udp_and_tcp():
    st, tr = make_engine({
        "type": "zigbee", "carrier": "udp", "hops": 3, "route": ["R1", "R2"],
        "min_delay_ms": 50, "max_delay_ms": 200, "reroute_every": 1,
        "reroute_probability": 0.0, "outage_probability": 0.0,
        "rssi_dbm": -73, "snr_db": 9.0,
    })
    try:
        st.tick()
        advance(st, 0.5, 0.05)
        snap = st.snapshot()
        metrics = snap["protocol_metrics"]["zigbee"]
        assert metrics["messages_delivered"] >= 2
        assert metrics["reroutes"] >= 2
        assert metrics["loss_rate"] == 0.0
        assert metrics["carriers"]["udp"]["type"] == "udp"
        quality = snap["device_registry"][0]["last_link_quality"]
        assert quality["hops"] == 3
        assert quality["route"][0] == "N-01" and quality["route"][-1] == "GW-T"
        assert any("-alt" in r for r in quality["route"])
        assert 50 <= quality["rtt_ms"] <= 200
        assert quality["rssi"] == -73 and quality["snr"] == 9.0
        assert len(tr.sent) >= 2
    finally:
        st.close()

    st2, tr2 = make_engine({
        "type": "zigbee", "carrier": "tcp", "hops": 2,
        "min_delay_ms": 50, "max_delay_ms": 120, "reroute_probability": 0.0,
        "outage_probability": 0.0,
    })
    try:
        st2.tick()
        advance(st2, 0.4, 0.05)
        snap2 = st2.snapshot()
        metrics2 = snap2["protocol_metrics"]["zigbee"]
        assert metrics2["messages_delivered"] >= 2
        assert metrics2["carriers"]["tcp"]["type"] == "tcp"
        assert metrics2["carriers"]["tcp"]["sent_frames"] >= 2
        assert len(tr2.sent) >= 2
    finally:
        st2.close()


def test_zigbee_sleep_concentrated_report_and_short_outage():
    st, tr = make_engine({
        "type": "zigbee", "sleep_interval_sec": 10, "min_delay_ms": 50,
        "max_delay_ms": 100, "reroute_probability": 0.0, "outage_probability": 0.0,
    }, sampling=5)
    try:
        st.tick()      # t=0 采样进入休眠缓存
        st.step(5)     # t=5 再次采样仍缓存
        snap = st.snapshot()
        assert snap["protocol_metrics"]["zigbee"]["messages_sent"] == 0
        assert snap["protocol_metrics"]["zigbee"]["sleep_buffered"] >= 2
        buffered = snap["protocol_metrics"]["zigbee"]["sleep_buffered"]
        assert len(tr.sent) == 0
        st.step(5)     # t=10 唤醒，集中上报突发
        advance(st, 0.2, 0.05)
        snap2 = st.snapshot()
        metrics = snap2["protocol_metrics"]["zigbee"]
        assert metrics["bursts"] >= 1
        assert metrics["messages_delivered"] >= buffered
        assert len(tr.sent) >= buffered
        qualities = [r["last_link_quality"] for r in snap2["device_registry"]]
        assert any(q.get("burst") for q in qualities)
    finally:
        st.close()

    st2, tr2 = make_engine({
        "type": "zigbee", "min_delay_ms": 50, "max_delay_ms": 80,
        "outage_probability": 1.0, "outage_min_ms": 100, "outage_max_ms": 120,
    })
    try:
        st2.tick()
        snap = st2.snapshot()
        metrics = snap["protocol_metrics"]["zigbee"]
        assert metrics["outages"] == 1
        assert metrics["messages_lost"] >= 1
        assert len(tr2.sent) == 0
        # 断链结束后恢复（关闭断链概率）
        adapter = st2.links.adapters["zigbee"]
        adapter.node_options["N-01"]["outage_probability"] = 0.0
        advance(st2, 0.2, 0.05)  # 等待 100–120ms 短时断链结束
        st2.force_report_now()
        advance(st2, 0.3, 0.05)
        snap2 = st2.snapshot()
        assert snap2["protocol_metrics"]["zigbee"]["messages_delivered"] >= 1
        assert len(tr2.sent) >= 1
    finally:
        st2.close()


# ---------------------------------------------------------------- RS485
def test_rs485_frame_header_length_crc_and_parser():
    payload = b'{"node_sn":"RS485-01","seq":3}'
    frame = encode_rs485_frame(payload, addr=11, msg_type=1, msg_id=99)
    assert frame[:2] == b"\xAA\x55"
    # 帧头 AA55(2) + addr/type/msg_id/len(5) + payload + CRC(2)
    assert len(frame) == 2 + 5 + len(payload) + 2
    assert frame[2] == 11 and frame[3] == 1
    assert crc16_ccitt(frame[2:-2]) == int.from_bytes(frame[-2:], "big")

    parser = RS485FrameParser()
    # 分片到达 + 粘包
    assert parser.feed(frame[:5]) == []
    frames = parser.feed(frame[5:] + frame)
    assert len(frames) == 2
    assert frames[0]["addr"] == 11 and frames[0]["payload"] == payload
    assert frames[0]["msg_id"] == 99 and frames[0]["crc_ok"] is True
    assert parser.crc_errors == 0 and parser.frames_ok == 2

    bad = bytearray(frame)
    bad[10] ^= 0xFF
    parser2 = RS485FrameParser()
    assert parser2.feed(bytes(bad)) == []
    assert parser2.crc_errors == 1 and parser2.frames_ok == 0


@pytest.mark.skipif(sys.platform == "win32", reason="RS485 PTY 适配器仅支持 Unix")
def test_rs485_pty_adapter_and_crc_error():
    st, tr = make_engine({
        "type": "rs485", "addr": 11, "baud": 9600,
        "min_delay_ms": 5, "max_delay_ms": 30,
    })
    try:
        st.tick()
        advance(st, 0.1, 0.01)
        snap = st.snapshot()
        metrics = snap["protocol_metrics"]["rs485"]
        assert metrics["messages_delivered"] >= 2
        assert metrics["frames_ok"] >= 2 and metrics["crc_errors"] == 0
        assert metrics["port"].startswith("/dev/pts/")
        assert metrics["carrier"]["type"] == "pty"
        quality = snap["device_registry"][0]["last_link_quality"]
        assert quality["addr"] == 11 and quality["crc_ok"] is True
        assert 5 <= quality["rtt_ms"] <= 30
        assert len(tr.sent) >= 2
    finally:
        st.close()

    st2, tr2 = make_engine({
        "type": "rs485", "addr": 12, "min_delay_ms": 5, "max_delay_ms": 10,
        "corrupt_rate": 1.0,
    })
    try:
        st2.tick()
        advance(st2, 0.1, 0.01)
        snap = st2.snapshot()
        metrics = snap["protocol_metrics"]["rs485"]
        assert metrics["crc_errors"] >= 2
        assert metrics["messages_delivered"] == 0
        assert metrics["messages_lost"] >= 2
        assert len(tr2.sent) == 0
    finally:
        st2.close()


# ---------------------------------------------------------------- 网关协议适配层
def test_gateway_unified_events_registry_and_idempotency():
    cfg = make_config({
        "type": "zigbee", "min_delay_ms": 10, "max_delay_ms": 20,
        "hops": 2, "reroute_probability": 0.0, "outage_probability": 0.0,
    })
    # 四协议混合节点
    cfg["nodes"] = [
        {"sn": "W-1", "name": "wifi", "sensors": [cfg["nodes"][0]["sensors"][0]]},
        {"sn": "ZB-1", "name": "zb", "link": {
            "type": "zigbee", "min_delay_ms": 10, "max_delay_ms": 20, "hops": 2,
            "reroute_probability": 0.0, "outage_probability": 0.0},
         "sensors": [{"code": "S-01", "name": "温度", "metric": "air_temperature",
                      "unit": "℃", "range": [-10, 50],
                      "physics": {"model": "constant", "value": 21}}]},
        {"sn": "L-1", "name": "lora", "link": {
            "type": "lora", "loss_rate": 0.0, "min_delay_ms": 20, "max_delay_ms": 30,
            "rssi_dbm": -111, "snr_db": 5.5},
         "sensors": [{"code": "S-04", "name": "气温", "metric": "air_temperature",
                      "unit": "℃", "range": [-10, 50],
                      "physics": {"model": "constant", "value": 23}}]},
        {"sn": "R-1", "name": "rs485", "link": {"type": "rs485", "addr": 21,
                                                "min_delay_ms": 5, "max_delay_ms": 10},
         "sensors": [{"code": "S-05", "name": "湿度", "metric": "air_humidity",
                      "unit": "%", "range": [0, 100],
                      "physics": {"model": "constant", "value": 60}}]},
    ]
    cfg["gateway"]["command_node"] = "W-1"
    cfg["gateway"]["irrigation_node"] = "W-1"
    tr = FakeTransport()
    st = SimState(config=cfg, clock=VirtualClock("2026-12-17 08:00:00", paused=True),
                  transport=tr)
    try:
        st.tick()
        advance(st, 0.3, 0.05)
        snap = st.snapshot()
        assert set(snap["protocol_metrics"]) == {"wifi-http", "zigbee", "lora", "rs485"}
        for name, metrics in snap["protocol_metrics"].items():
            assert metrics["messages_sent"] >= 2
            assert metrics["messages_delivered"] >= 2
            assert "loss_rate" in metrics and "rtt_avg_ms" in metrics
            assert "retransmissions" in metrics
        assert len(snap["device_registry"]) == 4
        reg = {r["node_sn"]: r for r in snap["device_registry"]}
        assert reg["W-1"]["link_type"] == "wifi-http"
        assert reg["ZB-1"]["last_link_quality"]["hops"] == 2
        assert reg["L-1"]["last_link_quality"]["rssi"] == -111
        assert reg["L-1"]["last_link_quality"]["snr"] == 5.5
        assert reg["R-1"]["last_link_quality"]["addr"] == 21
        assert snap["stats"]["link_events_received"] == 8
        nodes = {n["sn"]: n for n in snap["nodes"]}
        assert nodes["L-1"]["link_type"] == "lora"
        assert len(tr.sent) == 8

        # 网关幂等：重复事件 msg_id 只入队一次
        event = LinkEvent(node_sn="W-1", ts="2026-12-17 08:00:01", seq=999,
                          msg_id="dup-event-1", msg_type="telemetry",
                          payload={"node_sn": "W-1", "farm_id": 1, "seq": 999,
                                   "measurements": [{"sensor_code": "S-02", "value": 40,
                                                     "ts": "2026-12-17 08:00:01"}]})
        before = len(tr.sent)
        st._on_link_event(event, st.clock.now())
        st._on_link_event(event, st.clock.now())
        st._deliver_due(st.clock.now())
        assert len(tr.sent) == before + 1
        assert st.snapshot()["stats"]["link_duplicates"] == 1
    finally:
        st.close()


# ---------------------------------------------------------------- 混合场景端到端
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
        self.sent.append((path, json.loads(json.dumps(payload, ensure_ascii=False))))
        return TransportResult(True, resp.status_code, body)

    def get(self, path: str) -> TransportResult:
        resp = self.client.get(path)
        body = resp.get_json(silent=True) or {}
        if resp.status_code >= 400 or body.get("code", 0) != 0:
            return TransportResult(False, resp.status_code, body,
                                   body.get("message", f"HTTP {resp.status_code}"))
        return TransportResult(True, resp.status_code, body)


@pytest.mark.skipif(sys.platform == "win32", reason="混合协议 E2E 的 RS485 PTY 仅支持 Unix")
def test_mixed_protocol_demo_scenario_e2e_backend(tmp_path):
    from app import create_app

    app = create_app({
        "TESTING": True,
        "SECRET_KEY": "proto-test",
        "UPLOAD_DIR": str(tmp_path / "uploads"),
        "DB_BACKEND": "sqlite",
        "DB_PATH": str(tmp_path / "microfarm_protocols.db"),
        # 混合协议示例含 S-07/S-08 等扩展传感器，属演示场景：显式开启补点初始化这些传感器
        "SCREEN_BACKFILL_ENABLED": True,
    })
    client = app.test_client()
    assert client.post("/api/auth/login", json={"username": "admin", "password": "admin123"}).status_code == 200

    cfg = load_config(SIM_DIR / "config_mixed.yaml")
    # 注册混合示例节点（已有节点幂等跳过）
    for node in cfg["nodes"]:
        link_type = node["link"]["type"]
        res = client.post("/api/devices", json={
            "node_sn": node["sn"], "node_type": link_type,
            "location": node["name"], "battery": node.get("battery"),
            "rssi": node.get("rssi"), "gateway_id": 1,
        })
        assert res.status_code in (200, 409)

    tr = FlaskTransport(client)
    st = SimState(config=cfg, clock=VirtualClock("2026-12-17 08:00:00", paused=True),
                  transport=tr, url="http://flask-test")
    try:
        ok, _msg, _sc = st.start_scenario("mixed_protocol_demo", speed=1)
        assert ok
        saw_valve = False
        saw_offline_cache = False
        for _ in range(65):
            st.step(1)
            snap = st.snapshot()
            if snap["actuators"][0]["state"] and snap["actuators"][0]["task_source"] == "local":
                saw_valve = True
            if snap["cache_len"] > 0 and snap["faults"]:
                saw_offline_cache = True
        snap = st.snapshot()
        assert snap["scenario"]["finished"] is True
        assert snap["scenario"]["fired_events"] == snap["scenario"]["total_events"] == 7
        assert saw_valve, "断网/多协议场景下本地灌溉规则仍应触发开阀"
        assert saw_offline_cache
        stats = snap["stats"]
        assert stats["local_rule_fired"] >= 1
        assert stats["cached"] > 0 and stats["flushed"] >= stats["cached"]
        assert stats["reconnects"] >= 1
        assert snap["cache_len"] == 0

        pm = snap["protocol_metrics"]
        assert pm["lora"]["messages_delivered"] > 0
        assert pm["lora"]["packets_lost"] > 0
        assert pm["lora"]["retransmissions"] > 0
        assert pm["lora"]["carrier"]["sent_bytes_max"] <= LORA_MAX_PACKET_BYTES
        assert 0.05 <= pm["lora"]["loss_rate"] <= 0.20
        assert pm["zigbee"]["reroutes"] > 0
        assert pm["zigbee"]["sleep_buffered"] > 0 and pm["zigbee"]["bursts"] >= 1
        assert 50 <= pm["zigbee"]["rtt_avg_ms"] <= 200
        assert pm["rs485"]["frames_ok"] > 0 and pm["rs485"]["crc_errors"] == 0
        assert pm["rs485"]["port"].startswith("/dev/pts/")
        assert pm["wifi-http"]["messages_delivered"] > 0
        for node in ("LORA-01", "LORA-02", "ZB-01", "ZB-02", "RS485-01", "RS485-02"):
            assert any(r["node_sn"] == node and r["received"] > 0
                       for r in snap["device_registry"])

        # 后端真实入库：8 个节点均有读数，且断网缓存按原始时间戳补传
        con = dbx.connect(app.config)
        try:
            rows = con.execute(
                "SELECT n.node_sn, COUNT(*) AS c, MIN(r.ts) AS min_ts "
                "FROM reading r JOIN sensor_node n ON n.node_id=r.node_id "
                "GROUP BY n.node_sn").fetchall()
        finally:
            con.close()
        counts = {r["node_sn"]: r["c"] for r in rows}
        for node in cfg["nodes"]:
            assert counts.get(node["sn"], 0) >= 1, f"节点 {node['sn']} 无后端读数"
        # 离线期间（场景 t=4..24 秒）产生的缓存报文恢复后已按原时间补传入库
        assert any(r["node_sn"] == "RS485-01" and r["min_ts"] <= "2026-12-17 08:00:25"
                   for r in rows)
        assert any(r["node_sn"] == "LORA-01" for r in rows)
    finally:
        st.close()
