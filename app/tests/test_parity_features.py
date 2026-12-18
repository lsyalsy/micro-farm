# -*- coding: utf-8 -*-
"""PPT 规划功能补齐回归：模拟采集、RBAC、审计过滤、系统配置/备份、阈值、告警关闭、灌溉保护。"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

import pytest

APP_DIR = Path(__file__).resolve().parents[1]
ROOT = Path(__file__).resolve().parents[2]
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import db as dbx  # noqa: E402
from app import create_app  # noqa: E402


@pytest.fixture()
def app(tmp_path):
    return create_app({
        "TESTING": True,
        "SECRET_KEY": "parity-test-key",
        "DB_BACKEND": "sqlite",
        "DB_PATH": str(tmp_path / "parity.db"),
        "UPLOAD_DIR": str(tmp_path / "uploads"),
    })


@pytest.fixture()
def client(app):
    return app.test_client()


def login(client, username="admin", password="admin123"):
    return client.post("/api/auth/login", json={"username": username, "password": password})


def test_simulate_collect_inserts_and_updates_dashboard(app, client):
    login(client)
    con = dbx.connect(app.config)
    before = con.execute("SELECT COUNT(*) FROM reading WHERE farm_id=1").fetchone()[0]
    con.close()
    res = client.post("/api/simulate", json={"farm_id": 1})
    assert res.status_code == 200
    data = res.get_json()["data"]
    assert data["inserted"] >= 6
    assert data["skipped"] == 0
    con = dbx.connect(app.config)
    after = con.execute("SELECT COUNT(*) FROM reading WHERE farm_id=1").fetchone()[0]
    con.close()
    assert after == before + data["inserted"]
    dashboard = client.get("/api/farms/1/dashboard").get_json()["data"]
    assert len(dashboard["nodes"]) == 3
    assert dashboard["online"] >= 3
    assert len(dashboard["latest"]) >= 6
    # 再次模拟采集产生新时间戳，不因唯一键冲突全部跳过
    res2 = client.post("/api/simulate", json={"farm_id": 1})
    assert res2.get_json()["data"]["inserted"] >= 6


def test_simulate_forbidden_for_viewer(client):
    login(client, "viewer", "viewer123")
    res = client.post("/api/simulate", json={"farm_id": 1})
    assert res.status_code == 403
    assert res.get_json()["code"] == 40301


def test_alarm_ack_rbac_close_and_viewer_readonly(app, client):
    con = dbx.connect(app.config)
    alarm_id = con.insert(
        "INSERT INTO alarm (farm_id, node_id, alarm_type, level, threshold_value, current_value, status, message) "
        "VALUES (1, 1, 'PARITY_ALARM', 2, 30, 20, 0, 'RBAC 告警测试')")
    con.commit()
    con.close()

    login(client, "viewer", "viewer123")
    denied = client.post(f"/api/alarms/{alarm_id}/ack")
    assert denied.status_code == 403
    assert denied.get_json()["code"] == 40301
    assert client.post(f"/api/alarms/{alarm_id}/close").status_code == 403
    client.post("/api/auth/logout")

    login(client, "grower", "grower123")
    ack = client.post(f"/api/alarms/{alarm_id}/ack")
    assert ack.status_code == 200
    assert ack.get_json()["data"]["status"] == 1
    repeat = client.post(f"/api/alarms/{alarm_id}/ack")
    assert repeat.status_code == 409
    closed = client.post(f"/api/alarms/{alarm_id}/close")
    assert closed.status_code == 200
    assert closed.get_json()["data"]["status"] == 2
    con = dbx.connect(app.config)
    row = con.execute("SELECT status, acknowledged_by, closed_at FROM alarm WHERE alarm_id=?",
                      (alarm_id,)).fetchone()
    con.close()
    assert row["status"] == 2 and row["acknowledged_by"] is not None and row["closed_at"]


def test_audit_logs_filter_and_csv_export(client):
    login(client)
    client.post("/api/users", json={
        "username": "audituser", "name": "审计测试", "password": "test123", "role_code": "VIEWER"})
    all_rows = client.get("/api/audit-logs").get_json()["data"]
    assert any(r["action"] == "LOGIN_SUCCESS" for r in all_rows)
    assert any(r["action"] == "USER_CREATE" for r in all_rows)

    only_login = client.get("/api/audit-logs?action=LOGIN_SUCCESS").get_json()["data"]
    assert only_login and all(r["action"] == "LOGIN_SUCCESS" for r in only_login)

    keyword = client.get("/api/audit-logs?keyword=audituser").get_json()["data"]
    assert any(r["action"] == "USER_CREATE" for r in keyword)

    future = "2099-01-01 00:00:00"
    empty = client.get(f"/api/audit-logs?start={future}").get_json()["data"]
    assert empty == []
    past = "2000-01-01"
    assert len(client.get(f"/api/audit-logs?start={past}&end=2099-12-31").get_json()["data"]) >= 1

    csv_res = client.get("/api/export/audit.csv?action=LOGIN_SUCCESS")
    assert csv_res.status_code == 200
    text = csv_res.get_data(as_text=True)
    assert "LOGIN_SUCCESS" in text and "USER_CREATE" not in text
    assert "详情" in text


def test_system_config_and_sqlite_backup(app, client):
    login(client)
    configs = client.get("/api/system-config").get_json()["data"]
    keys = {c["config_key"]: c["config_value"] for c in configs}
    assert keys["heartbeat.timeout_sec"] == "90"
    assert "irrigation.min_water_level" in keys

    updated = client.put("/api/system-config/irrigation.min_water_level", json={"value": "25"})
    assert updated.status_code == 200
    assert updated.get_json()["data"]["config_value"] == "25"
    bad = client.put("/api/system-config/..bad", json={"value": "1"})
    assert bad.status_code == 422

    backup = client.get("/api/system/backup")
    assert backup.status_code == 200
    assert backup.data.startswith(b"SQLite format 3")
    assert "attachment" in backup.headers.get("Content-Disposition", "")

    client.post("/api/auth/logout")
    login(client, "grower", "grower123")
    assert client.get("/api/system-config").status_code == 403
    assert client.get("/api/system/backup").status_code == 403
    assert client.put("/api/system-config/irrigation.min_water_level",
                      json={"value": "0"}).status_code == 403


def test_threshold_crud(client):
    login(client)
    created = client.post("/api/thresholds", json={
        "farm_id": 1, "metric": "air_humidity", "min_value": 20, "max_value": 90,
        "consecutive": 2, "notify_level": 3})
    assert created.status_code == 200
    rule_id = created.get_json()["data"]["rule_id"]
    dup = client.post("/api/thresholds", json={
        "farm_id": 1, "metric": "air_humidity", "min_value": 20, "max_value": 90})
    assert dup.status_code == 409
    bad_metric = client.post("/api/thresholds", json={"farm_id": 1, "metric": "nope"})
    assert bad_metric.status_code == 422
    bad_range = client.post("/api/thresholds", json={
        "farm_id": 1, "metric": "water_level", "min_value": 80, "max_value": 10})
    assert bad_range.status_code == 422
    deleted = client.delete(f"/api/thresholds/{rule_id}")
    assert deleted.status_code == 200
    assert client.delete(f"/api/thresholds/{rule_id}").status_code == 404


def test_irrigation_confirm_and_optional_water_level_guard(app, client):
    login(client)
    # 默认液位保护关闭：保持既有演示行为，返回 confirmed 字段
    ok = client.post("/api/control/irrigation", json={
        "gateway_id": 1, "action": "start", "duration": 60,
        "nonce": "parity-confirm-1", "confirmed": True})
    assert ok.status_code == 200
    assert ok.get_json()["data"]["confirmed"] is True

    con = dbx.connect(app.config)
    con.execute("UPDATE system_config SET config_value='25' WHERE config_key='irrigation.min_water_level'")
    sensor_id = con.insert(
        "INSERT INTO sensor (sensor_code, measure_type, unit, range_min, range_max, period_min, status, node_id) "
        "VALUES ('S-WL', 'water_level', '%', 0, 100, 5, 1, 1)")
    con.execute(
        "INSERT INTO reading (reading_uid, sensor_id, node_id, farm_id, ts, value, unit, quality) "
        "VALUES ('wl-low', ?, 1, 1, ?, 12.0, '%', 0)",
        (sensor_id, datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
    con.commit()
    con.close()

    low = client.post("/api/control/irrigation", json={
        "gateway_id": 1, "action": "start", "duration": 60, "nonce": "parity-level-low"})
    assert low.status_code == 409
    assert low.get_json()["code"] == 40902
    assert "液位" in low.get_json()["message"]

    # 停止指令不受液位保护阻塞
    stop = client.post("/api/control/irrigation", json={
        "gateway_id": 1, "action": "stop", "nonce": "parity-level-stop"})
    assert stop.status_code == 200

    con = dbx.connect(app.config)
    con.execute(
        "INSERT INTO reading (reading_uid, sensor_id, node_id, farm_id, ts, value, unit, quality) "
        "VALUES ('wl-ok', ?, 1, 1, ?, 80.0, '%', 0)",
        (sensor_id, datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:23]))
    con.commit()
    con.close()
    high = client.post("/api/control/irrigation", json={
        "gateway_id": 1, "action": "start", "duration": 60, "nonce": "parity-level-ok"})
    assert high.status_code == 200


def test_dashboard_ui_entries_for_parity(client):
    login(client)
    html = client.get("/dashboard").get_data(as_text=True)
    for token in ('id="simulateBtn"', 'id="irrigationGateway"', 'id="auditStart"',
                  'id="auditEnd"', 'id="auditKeyword"', 'id="thresholdForm"',
                  'id="configTable"', 'id="backupBtn"'):
        assert token in html, token
    assert 'id="farmSelect"' not in html and 'id="farmForm"' not in html
    app_js = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
    for token in ("/api/simulate", "/api/alarms/${id}/close", "/api/system-config",
                  "/api/system/backup", "auditQuery", "二次确认"):
        assert token in app_js, token


def test_password_hash_is_pbkdf2_and_gateway_crud(app, client):
    con = dbx.connect(app.config)
    row = con.execute("SELECT password_hash FROM sys_user WHERE username='admin'").fetchone()
    con.close()
    assert row["password_hash"].startswith("pbkdf2:sha256:")
    login(client)
    created = client.post("/api/gateways", json={
        "gateway_sn": "GW-PARITY", "farm_id": 1, "model": "ESP32-S3", "ip": "10.0.0.9"})
    assert created.status_code == 200
    gid = created.get_json()["data"]["gateway_id"]
    assert client.post("/api/gateways", json={"gateway_sn": "GW-PARITY", "farm_id": 1}).status_code == 409
    updated = client.put(f"/api/gateways/{gid}", json={"firmware": "v2.0", "status": 1})
    assert updated.status_code == 200
    assert client.post("/api/devices", json={
        "node_sn": "N-GW-PARITY", "node_type": "soil", "gateway_id": gid}).status_code == 200
    assert client.delete(f"/api/gateways/{gid}").status_code == 409
    con = dbx.connect(app.config)
    con.execute("DELETE FROM sensor_node WHERE node_sn='N-GW-PARITY'")
    con.commit()
    con.close()
    assert client.delete(f"/api/gateways/{gid}").status_code == 200


def test_ppt_demo_scenario_loads():
    sys.path.insert(0, str(ROOT / "simulator"))
    import sim_scenarios  # noqa: E402
    path = ROOT / "simulator" / "scenarios" / "ppt_alarm_irrigation_demo.yaml"
    scenario = sim_scenarios.load_scenario_file(path)
    assert scenario["name"] == "ppt_alarm_irrigation_demo"
    assert len(scenario["events"]) >= 6
    names = {s["name"] for s in sim_scenarios.list_scenarios({"scenarios": {"dir": str(path.parent)}})}
    assert "ppt_alarm_irrigation_demo" in names
