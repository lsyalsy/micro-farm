# -*- coding: utf-8 -*-
"""微农云智原型接口与功能测试（pytest + Flask test client + 临时 SQLite）。"""
import io
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import db as dbx  # noqa: E402
from app import create_app  # noqa: E402

@pytest.fixture()
def app(tmp_path):
    # 测试统一使用临时 SQLite，每个用例独立建库；绝不连接或重置 SQL Server。
    db_config = {
        "DB_BACKEND": "sqlite",
        "DB_PATH": str(tmp_path / "microfarm_test.db"),
    }
    app = create_app({
        "TESTING": True,
        "SECRET_KEY": "test-key",
        "UPLOAD_DIR": str(tmp_path / "uploads"),
        **db_config,
    })
    yield app


@pytest.fixture()
def client(app):
    return app.test_client()


def login(client, username="admin", password="admin123"):
    return client.post("/api/auth/login", json={"username": username, "password": password})


def test_login_success(client):
    res = login(client)
    body = res.get_json()
    assert res.status_code == 200
    assert body["code"] == 0
    assert body["data"]["user"]["role"] == "ADMIN"


def test_login_wrong_password(client):
    res = login(client, "admin", "bad-password")
    assert res.status_code == 401
    assert res.get_json()["code"] == 40101


def test_api_requires_login(client):
    res = client.get("/api/farms")
    assert res.status_code == 401
    assert res.get_json()["code"] == 40101


def test_grower_can_view_public_farm(client):
    login(client, "grower", "grower123")
    res = client.get("/api/farms")
    body = res.get_json()
    assert res.status_code == 200
    assert body["code"] == 0
    assert len(body["data"]) >= 1


def test_grower_cannot_create_farm(client):
    login(client, "grower", "grower123")
    res = client.post("/api/farms", json={"name": "越权园区", "longitude": 104, "latitude": 30})
    assert res.status_code == 403
    assert res.get_json()["code"] == 40301


def test_manager_create_farm_and_duplicate(client):
    login(client, "manager", "manager123")
    payload = {"name": "测试农园A", "longitude": 104.1, "latitude": 30.6, "area": 8}
    res = client.post("/api/farms", json=payload)
    assert res.status_code == 200
    assert res.get_json()["data"]["farm_id"] > 0
    res2 = client.post("/api/farms", json=payload)
    assert res2.status_code == 409
    assert res2.get_json()["code"] == 40901


def test_invalid_coordinates(client):
    login(client, "manager", "manager123")
    res = client.post("/api/farms", json={"name": "坐标错误", "longitude": 104, "latitude": 100})
    assert res.status_code == 422
    assert res.get_json()["code"] == 42201


def test_devices_list(client):
    login(client)
    res = client.get("/api/devices?farm_id=1")
    body = res.get_json()
    assert res.status_code == 200
    assert len(body["data"]) >= 3


def test_heartbeat(client):
    res = client.post("/api/devices/heartbeat", json={"node_sn": "N-01", "battery": 77, "rssi": -45})
    assert res.status_code == 200
    assert res.get_json()["code"] == 0


def test_telemetry_insert_and_dedupe(client):
    payload = {
        "node_sn": "N-01",
        "seq": 10,
        "measurements": [
            {"sensor_code": "S-01", "value": 26.5, "ts": "2026-11-19 23:58:00"},
            {"sensor_code": "S-02", "value": 41.2, "ts": "2026-11-19 23:58:00"},
        ],
    }
    res = client.post("/api/telemetry/batch", json=payload)
    assert res.get_json()["data"]["inserted"] == 2
    res2 = client.post("/api/telemetry/batch", json=payload)
    assert res2.get_json()["data"]["inserted"] == 0
    assert res2.get_json()["data"]["skipped"] == 2


def test_dashboard(client):
    login(client)
    res = client.get("/api/farms/1/dashboard")
    body = res.get_json()
    assert res.status_code == 200
    assert body["data"]["total_nodes"] == 3
    assert len(body["data"]["latest"]) >= 6


def test_screen_hides_stale_data(app, client):
    """长时间没有新遥测时，大屏与看板应展示为空/离线，而不是继续显示旧数据。"""
    con = dbx.connect(app.config)
    try:
        con.execute("UPDATE reading SET ts='2000-01-01 00:00:00'")
        con.execute("UPDATE sensor_node SET last_heartbeat='2000-01-01 00:00:00'")
        con.execute("UPDATE gateway SET last_heartbeat='2000-01-01 00:00:00'")
        con.commit()
    finally:
        con.close()
    body = client.get("/api/screen/dashboard?farm_id=1").get_json()
    assert body["fresh"] is False
    assert body["latest"]["air_temperature"]["value"] is None
    assert body["summary"]["avg_temperature"] is None
    assert body["summary"]["rain_today"] is None
    assert all(len(points) == 0 for points in body["trends"].values())
    assert body["rain"] == []
    login(client)
    data = client.get("/api/farms/1/dashboard").get_json()["data"]
    assert data["latest"] == []
    assert data["online"] == 0


def test_screen_unified_view_across_farms(app, client):
    """默认大屏汇总所有启用农园；显式 farm_id 仍保持原有隔离。"""
    con = dbx.connect(app.config)
    try:
        owner_id = con.execute("SELECT user_id FROM sys_user WHERE username='admin'").fetchone()[0]
        farm_id = con.insert(
            "INSERT INTO farm (farm_code, name, longitude, latitude, owner_id, is_public, status) "
            "VALUES ('F-UNIFIED', '统一视图测试农园', 104.0, 30.0, ?, 1, 1)", (owner_id,))
        gateway_id = con.insert(
            "INSERT INTO gateway (gateway_sn, model, status, farm_id) VALUES ('GW-UNIFIED', 'TEST', 0, ?)",
            (farm_id,))
        node_id = con.insert(
            "INSERT INTO sensor_node (node_sn, node_type, location, status, gateway_id, farm_id) "
            "VALUES ('N-UNIFIED', 'test', '统一视图测试位置', 0, ?, ?)", (gateway_id, farm_id))
        con.execute(
            "INSERT INTO sensor (sensor_code, measure_type, unit, range_min, range_max, "
            "period_min, status, node_id) VALUES ('S-UNIFIED', 'air_temperature', '℃', -10, 50, 5, 1, ?)",
            (node_id,))
        con.execute(
            "INSERT INTO camera (farm_id, name, stream_url, resolution, status) "
            "VALUES (?, '统一视图测试摄像头', '', 'TEST', 0)", (farm_id,))
        con.execute("UPDATE reading SET ts='2000-01-01 00:00:00'")
        con.execute("UPDATE sensor_node SET last_heartbeat='2000-01-01 00:00:00'")
        con.commit()
    finally:
        con.close()

    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    res = client.post("/api/telemetry/batch", json={
        "node_sn": "N-UNIFIED",
        "measurements": [{"sensor_code": "S-UNIFIED", "value": 31.25, "ts": ts, "quality": 0}],
    })
    assert res.status_code == 200
    assert res.get_json()["data"]["inserted"] == 1

    unified = client.get("/api/screen/dashboard").get_json()
    assert unified["fresh"] is True
    assert unified["latest"]["air_temperature"]["value"] == 31.25
    assert unified["device"]["device_id"] == "N-UNIFIED"
    assert unified["summary"]["online_devices"] == 1

    farm1 = client.get("/api/screen/dashboard?farm_id=1").get_json()
    assert farm1["fresh"] is False
    assert farm1["latest"]["air_temperature"]["value"] is None

    cameras = client.get("/api/cameras").get_json()["data"]
    assert any(cam["name"] == "统一视图测试摄像头" for cam in cameras)
    cameras_farm1 = client.get("/api/cameras?farm_id=1").get_json()["data"]
    assert all(cam["farm_id"] == 1 for cam in cameras_farm1)

    con = dbx.connect(app.config)
    try:
        con.execute("UPDATE farm SET is_public=0 WHERE farm_id=?", (farm_id,))
        con.commit()
    finally:
        con.close()
    private = client.get("/api/screen/dashboard").get_json()
    assert private["fresh"] is False
    assert private["latest"]["air_temperature"]["value"] is None
    assert all(cam["farm_id"] != farm_id for cam in client.get("/api/cameras").get_json()["data"])

    page = client.get("/").get_data(as_text=True)
    assert 'id="farmSelect"' not in page
    assert 'id="farmHeading"' not in page


def test_management_unified_view(app, client):
    """登录后的管理接口默认汇总全部农园，页面不再出现农园切换与园区档案。"""
    login(client)
    con = dbx.connect(app.config)
    try:
        owner_id = con.execute("SELECT user_id FROM sys_user WHERE username='admin'").fetchone()[0]
        farm_id = con.insert(
            "INSERT INTO farm (farm_code, name, longitude, latitude, owner_id, is_public, status) "
            "VALUES ('F-MGMT', '管理测试农园', 104.0, 30.0, ?, 1, 1)", (owner_id,))
        gateway_id = con.insert(
            "INSERT INTO gateway (gateway_sn, model, status, farm_id) VALUES ('GW-MGMT', 'TEST', 0, ?)",
            (farm_id,))
        con.insert(
            "INSERT INTO sensor_node (node_sn, node_type, location, status, gateway_id, farm_id) "
            "VALUES ('N-MGMT', 'test', '管理测试位置', 0, ?, ?)", (gateway_id, farm_id))
        con.insert(
            "INSERT INTO camera (farm_id, name, stream_url, resolution, status) "
            "VALUES (?, '管理测试摄像头', '', 'TEST', 0)", (farm_id,))
        con.commit()
    finally:
        con.close()

    devices = client.get("/api/devices").get_json()["data"]
    assert any(d["node_sn"] == "N-MGMT" for d in devices)
    assert any(d["node_sn"] == "N-01" for d in devices)
    devices_farm1 = client.get("/api/devices?farm_id=1").get_json()["data"]
    assert all(d["node_sn"] != "N-MGMT" for d in devices_farm1)

    cams = client.get("/api/cameras").get_json()["data"]
    assert any(c["name"] == "管理测试摄像头" for c in cams)
    assert len(client.get("/api/cameras?farm_id=0").get_json()["data"]) == len(cams)

    overview = client.get("/api/farms/0/dashboard").get_json()["data"]
    assert overview["total_nodes"] >= 4
    assert overview["online"] >= 3

    page = client.get("/dashboard").get_data(as_text=True)
    assert 'id="farmSelect"' not in page
    assert 'id="farmForm"' not in page
    ops = client.get("/ops").get_data(as_text=True)
    assert 'id="farmSel"' not in ops


def test_screen_merges_farms_with_sensor_priority(app, client):
    """大屏合并两个农园：传感器农园的新鲜数据优先，缺失指标回退电脑农园；视频为电脑 4 路 + 开发板 1 路。"""
    con = dbx.connect(app.config)
    try:
        owner_id = con.execute("SELECT user_id FROM sys_user WHERE username='admin'").fetchone()[0]
        farm_id = con.insert(
            "INSERT INTO farm (farm_code, name, longitude, latitude, owner_id, is_public, status) "
            "VALUES ('F-SENSOR', '传感器测试农园', 104.0, 30.0, ?, 1, 1)", (owner_id,))
        gateway_id = con.insert(
            "INSERT INTO gateway (gateway_sn, model, status, farm_id) VALUES ('GW-SENSOR', 'TEST', 0, ?)",
            (farm_id,))
        node_id = con.insert(
            "INSERT INTO sensor_node (node_sn, node_type, location, status, gateway_id, farm_id) "
            "VALUES ('N-SENSOR', 'test', '传感器测试位置', 0, ?, ?)", (gateway_id, farm_id))
        sensor_id = con.insert(
            "INSERT INTO sensor (sensor_code, measure_type, unit, range_min, range_max, "
            "period_min, status, node_id) VALUES ('S-SENSOR-T', 'air_temperature', '℃', -10, 50, 5, 1, ?)",
            (node_id,))
        con.execute(
            "INSERT INTO camera (farm_id, name, stream_url, resolution, status, source_type) "
            "VALUES (?, '合并测试上传摄像头', '', 'TEST', 0, 'upload')", (farm_id,))
        con.execute(
            "INSERT INTO camera (farm_id, name, stream_url, resolution, status, source_type) "
            "VALUES (?, '合并测试电脑摄像头', '', 'TEST', 0, 'upload')", (farm_id,))
        con.execute(
            "INSERT INTO camera (farm_id, name, stream_url, resolution, status) "
            "VALUES (?, '合并测试流摄像头', 'http://127.0.0.1:9/stream', 'TEST', 0)", (farm_id,))
        # 电脑农园（Farm 1）新鲜数据
        ph = con.execute(
            "SELECT s.sensor_id, s.node_id, n.farm_id FROM sensor s JOIN sensor_node n ON n.node_id=s.node_id "
            "WHERE s.measure_type='soil_ph' LIMIT 1").fetchone()
        air1 = con.execute(
            "SELECT s.sensor_id, s.node_id, n.farm_id FROM sensor s JOIN sensor_node n ON n.node_id=s.node_id "
            "WHERE s.measure_type='air_temperature' LIMIT 1").fetchone()
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        con.execute(
            "INSERT INTO reading (reading_uid, sensor_id, node_id, farm_id, ts, value, unit, quality) "
            "VALUES ('merge-ph', ?, ?, ?, ?, 6.50, 'pH', 0)",
            (ph["sensor_id"], ph["node_id"], ph["farm_id"], ts))
        con.execute(
            "INSERT INTO reading (reading_uid, sensor_id, node_id, farm_id, ts, value, unit, quality) "
            "VALUES ('merge-air1', ?, ?, ?, ?, 20.00, '℃', 0)",
            (air1["sensor_id"], air1["node_id"], air1["farm_id"], ts))
        # 传感器农园（Farm 2）同时存在 air_temperature，应优先被大屏采用
        con.execute(
            "INSERT INTO reading (reading_uid, sensor_id, node_id, farm_id, ts, value, unit, quality) "
            "VALUES ('merge-air2', ?, ?, ?, ?, 30.05, '℃', 0)",
            (sensor_id, node_id, farm_id, ts))
        con.execute(
            "UPDATE sensor_node SET status=1, last_heartbeat=? WHERE node_id=? OR node_sn LIKE 'N-0%'",
            (ts, node_id))
        con.commit()
    finally:
        con.close()

    unified = client.get("/api/screen/dashboard").get_json()
    assert unified["fresh"] is True
    assert unified["latest"]["air_temperature"]["value"] == 30.05
    assert unified["latest"]["soil_ph"]["value"] == 6.5
    air_points = unified["trends"]["air_temperature"]
    assert any(p["value"] == 30.05 for p in air_points)
    assert all(p["value"] != 20.0 for p in air_points)

    screen_cams = client.get("/api/cameras?view=screen").get_json()["data"]
    names = [c["name"] for c in screen_cams]
    assert "合并测试上传摄像头" in names
    assert "合并测试电脑摄像头" in names
    assert "合并测试流摄像头" not in names
    all_cams = client.get("/api/cameras").get_json()["data"]
    assert any(c["name"] == "合并测试流摄像头" for c in all_cams)

    page = client.get("/").get_data(as_text=True)
    assert 'id="farmSelect"' not in page


def test_history(client):
    login(client)
    res = client.get("/api/farms/1/history?metric=soil_moisture&hours=24")
    body = res.get_json()
    assert res.status_code == 200
    assert len(body["data"]["points"]) >= 1


def test_irrigation_success(client):
    login(client)
    res = client.post("/api/control/irrigation", json={
        "farm_id": 1, "gateway_id": 1, "action": "start", "duration": 60, "nonce": "test-nonce-001"
    })
    body = res.get_json()
    assert res.status_code == 200
    assert body["data"]["task_id"] > 0


def test_irrigation_stop_allows_null_duration(client):
    login(client)
    res = client.post("/api/control/irrigation", json={
        "farm_id": 1, "gateway_id": 1, "action": "stop", "duration": 0,
        "nonce": "test-stop-nonce-001"
    })
    assert res.status_code == 200
    task_id = res.get_json()["data"]["task_id"]
    row = dbx.connect(client.application.config).execute(
        "SELECT action, duration_sec FROM irrigation_task WHERE task_id=?", (task_id,)).fetchone()
    assert row["action"] == "stop" and row["duration_sec"] is None


def test_irrigation_rejects_invalid_start_duration(client):
    login(client)
    res = client.post("/api/control/irrigation", json={
        "farm_id": 1, "gateway_id": 1, "action": "start", "duration": 0,
        "nonce": "test-bad-duration-001"
    })
    assert res.status_code == 422


def test_irrigation_duplicate_nonce(client):
    login(client)
    payload = {"farm_id": 1, "gateway_id": 1, "action": "start", "duration": 60, "nonce": "same-nonce"}
    assert client.post("/api/control/irrigation", json=payload).status_code == 200
    res = client.post("/api/control/irrigation", json=payload)
    assert res.status_code == 409
    assert res.get_json()["code"] == 40901


def test_irrigation_offline_gateway(app, client):
    con = dbx.connect(app.config)
    con.execute("UPDATE gateway SET status=0, last_heartbeat='2020-01-01 00:00:00' WHERE gateway_id=1")
    con.commit()
    con.close()
    login(client)
    res = client.post("/api/control/irrigation", json={
        "farm_id": 1, "gateway_id": 1, "action": "start", "duration": 60, "nonce": "offline-nonce"
    })
    assert res.status_code == 503
    assert res.get_json()["code"] == 50301


def test_alarms_and_ack(app, client):
    con = dbx.connect(app.config)
    alarm_id = con.insert(
        "INSERT INTO alarm (farm_id, node_id, alarm_type, level, threshold_value, current_value, status, message) "
        "VALUES (1, 1, 'TEST_ALARM', 2, 30, 28.4, 0, '测试告警')")
    con.commit()
    con.close()
    login(client)
    res = client.get("/api/alarms?farm_id=1&status=0")
    alarms = res.get_json()["data"]
    assert len(alarms) >= 1
    ack = client.post(f"/api/alarms/{alarm_id}/ack")
    assert ack.status_code == 200
    assert ack.get_json()["data"]["status"] == 1


def test_pest_high_confidence(client):
    login(client, "grower", "grower123")
    data = {"image": (io.BytesIO(b"\xff\xd8\xff\xe0fake-jpeg-bytes"), "early_blight.jpg")}
    res = client.post("/api/pest/analyze", data=data, content_type="multipart/form-data")
    body = res.get_json()
    assert res.status_code == 200
    assert body["data"]["confidence"] >= 0.8
    alarms = client.get("/api/alarms?farm_id=1").get_json()["data"]
    assert any(a["alarm_type"] == "PEST_HIGH" for a in alarms)


def test_pest_rejects_txt(client):
    login(client, "grower", "grower123")
    data = {"image": (io.BytesIO(b"not-an-image"), "note.txt")}
    res = client.post("/api/pest/analyze", data=data, content_type="multipart/form-data")
    assert res.status_code == 422
    assert res.get_json()["code"] == 42201


def test_audit_logs_admin(client):
    login(client)
    res = client.get("/api/audit-logs")
    body = res.get_json()
    assert res.status_code == 200
    assert any(row["action"] == "LOGIN_SUCCESS" for row in body["data"])


def test_audit_logs_forbidden_for_grower(client):
    login(client, "grower", "grower123")
    res = client.get("/api/audit-logs")
    assert res.status_code == 403


def test_sql_injection_login(client):
    res = login(client, "' OR 1=1 --", "anything")
    assert res.status_code == 401


def test_session_public(client):
    res = client.get("/api/session")
    assert res.status_code == 200
    assert res.get_json()["data"]["logged_in"] is False
    login(client)
    body = client.get("/api/session").get_json()["data"]
    assert body["logged_in"] is True
    assert body["user"]["username"] == "admin"


def test_cameras_public_and_seeded(client):
    res = client.get("/api/cameras")
    body = res.get_json()
    assert res.status_code == 200
    assert len(body["data"]) == 4
    assert body["data"][0]["configured"] is True
    assert "stream_url" not in body["data"][0]


def test_camera_crud(client):
    login(client)
    created = client.post("/api/cameras", json={
        "name": "测试摄像头", "stream_url": "http://127.0.0.1:9/stream", "farm_id": 1})
    assert created.status_code == 200
    camera_id = created.get_json()["data"]["camera_id"]
    updated = client.put(f"/api/cameras/{camera_id}", json={"name": "测试摄像头2"})
    assert updated.status_code == 200
    rows = client.get("/api/cameras").get_json()["data"]
    assert any(c["camera_id"] == camera_id and c["name"] == "测试摄像头2" for c in rows)
    assert client.delete(f"/api/cameras/{camera_id}").status_code == 200


def test_threshold_list_and_update(client):
    login(client)
    rows = client.get("/api/thresholds?farm_id=1").get_json()["data"]
    assert len(rows) >= 4
    rule_id = rows[0]["rule_id"]
    res = client.put(f"/api/thresholds/{rule_id}", json={
        "min_value": 10, "max_value": 90, "consecutive": 2, "notify_level": 3, "enabled": 1})
    assert res.status_code == 200
    bad = client.put(f"/api/thresholds/{rule_id}", json={"min_value": 90, "max_value": 10})
    assert bad.status_code == 422


def test_threshold_alarm_generated_and_closed(app, client):
    login(client)
    con = dbx.connect(app.config)
    con.execute("UPDATE threshold_rule SET min_value=30, max_value=70, consecutive=1 "
                "WHERE metric='soil_moisture'")
    con.commit()
    con.close()
    low = {
        "node_sn": "N-01", "seq": 1,
        "measurements": [{"sensor_code": "S-02", "value": 12.0, "ts": "2026-12-02 09:03:00"}],
    }
    assert client.post("/api/telemetry/batch", json=low).status_code == 200
    alarms = client.get("/api/alarms?farm_id=1&status=0").get_json()["data"]
    assert any(a["alarm_type"] == "SOIL_MOISTURE_LOW" for a in alarms)
    normal = {
        "node_sn": "N-01", "seq": 2,
        "measurements": [{"sensor_code": "S-02", "value": 55.0, "ts": "2026-12-02 09:08:00"}],
    }
    assert client.post("/api/telemetry/batch", json=normal).status_code == 200
    alarms = client.get("/api/alarms?farm_id=1&status=0").get_json()["data"]
    assert not any(a["alarm_type"] == "SOIL_MOISTURE_LOW" for a in alarms)


def test_irrigation_device_command_flow(client):
    login(client)
    created = client.post("/api/control/irrigation", json={
        "farm_id": 1, "gateway_id": 1, "action": "start", "duration": 30, "nonce": "cmd-flow-1"})
    task_id = created.get_json()["data"]["task_id"]
    commands = client.get("/api/devices/N-01/commands").get_json()["data"]["commands"]
    assert any(c["task_id"] == task_id and c["action"] == "start" for c in commands)
    assert client.post(f"/api/devices/N-01/commands/{task_id}/ack",
                       json={"status": "running"}).status_code == 200
    assert client.post(f"/api/devices/N-01/commands/{task_id}/ack",
                       json={"status": "done", "result": "ok"}).status_code == 200
    tasks = client.get("/api/irrigation/tasks?farm_id=1").get_json()["data"]
    task = next(t for t in tasks if t["task_id"] == task_id)
    assert task["status"] == 1


def test_users_admin_crud_and_forbidden(client):
    login(client)
    created = client.post("/api/users", json={
        "username": "tester", "name": "测试用户", "phone": "13900000001",
        "password": "test123", "role_code": "VIEWER"})
    assert created.status_code == 200
    user_id = created.get_json()["data"]["user_id"]
    assert client.get("/api/users").status_code == 200
    assert client.put(f"/api/users/{user_id}", json={"status": 0}).status_code == 200
    disabled = client.post("/api/auth/login", json={"username": "tester", "password": "test123"})
    assert disabled.status_code == 403
    client.put(f"/api/users/{user_id}", json={"status": 1})
    assert client.post("/api/auth/login", json={"username": "tester", "password": "test123"}).status_code == 200
    client.post("/api/auth/logout")
    login(client, "grower", "grower123")
    assert client.get("/api/users").status_code == 403


def test_users_delete_rules(client):
    login(client)
    created = client.post("/api/users", json={
        "username": "tester2", "name": "待删除用户", "phone": "13900000002",
        "password": "test123", "role_code": "VIEWER"})
    assert created.status_code == 200
    uid = created.get_json()["data"]["user_id"]
    assert client.delete(f"/api/users/{uid}").status_code == 200
    assert all(u["user_id"] != uid for u in client.get("/api/users").get_json()["data"])
    assert client.post("/api/auth/login", json={"username": "tester2", "password": "test123"}).status_code == 401
    # 不能删除当前登录账号
    assert client.delete("/api/users/1").status_code == 422
    # 名下有微农园/灌溉记录的用户不能物理删除，应提示改为禁用
    assert client.delete("/api/users/2").status_code == 409


def test_change_password_policy(client):
    login(client, "grower", "grower123")
    weak = client.post("/api/me/password", json={"old_password": "grower123", "new_password": "12345678"})
    assert weak.status_code == 422
    ok = client.post("/api/me/password",
                     json={"old_password": "grower123", "new_password": "newpass123"})
    assert ok.status_code == 200
    client.post("/api/auth/logout")
    assert login(client, "grower", "newpass123").status_code == 200


def test_history_stats_and_csv_export(client):
    login(client)
    body = client.get("/api/farms/1/history?metric=soil_moisture&hours=1").get_json()["data"]
    assert "stats" in body and body["stats"]["count"] >= 1
    all_body = client.get("/api/farms/1/history/all?hours=24").get_json()["data"]
    assert "air_temperature" in all_body["series"]
    assert "rainfall_hourly" in all_body["series"]
    assert len(all_body["series"]["soil_moisture"]["points"]) >= 1
    assert all_body["latest"]["air_temperature"]["value"] is not None
    csv_res = client.get("/api/export/history.csv?farm_id=1&metric=soil_moisture&hours=24")
    assert csv_res.status_code == 200
    assert "text/csv" in csv_res.headers["Content-Type"]
    assert "时间" in csv_res.get_data(as_text=True)
    alarms_csv = client.get("/api/export/alarms.csv?farm_id=1")
    assert alarms_csv.status_code == 200
    assert "alarms.csv" in alarms_csv.headers["Content-Disposition"]


def test_pest_reports_list(client):
    login(client)
    data = {"image": (io.BytesIO(b"\xff\xd8\xff\xe0fake-jpeg-bytes"), "early_blight.jpg")}
    assert client.post("/api/pest/analyze", data=data, content_type="multipart/form-data").status_code == 200
    reports = client.get("/api/pest/reports?farm_id=1").get_json()["data"]
    assert len(reports) >= 1
    assert reports[0]["image_url"].startswith("/uploads/")


def test_camera_stream_url_normalized(client):
    login(client)
    res = client.put("/api/cameras/1", json={"stream_url": "10.201.252.185"})
    assert res.status_code == 200
    cams = client.get("/api/cameras").get_json()["data"]
    cam = next(c for c in cams if c["camera_id"] == 1)
    assert cam["stream_url"] == "http://10.201.252.185:81/stream"


def test_camera_create_bare_ip_normalized(client):
    login(client)
    created = client.post("/api/cameras", json={"name": "裸 IP 摄像头", "stream_url": "10.201.252.186"})
    assert created.status_code == 200
    camera_id = created.get_json()["data"]["camera_id"]
    cams = client.get("/api/cameras").get_json()["data"]
    cam = next(c for c in cams if c["camera_id"] == camera_id)
    assert cam["stream_url"] == "http://10.201.252.186:81/stream"
    assert client.delete(f"/api/cameras/{camera_id}").status_code == 200


def test_camera_capture_url_uses_port_80():
    from app import camera_capture_url
    assert camera_capture_url("http://10.201.252.185:81/stream") == "http://10.201.252.185/capture"


JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"MicroFarmTestFrame" + b"\xff\xd9"


def create_upload_camera(client, name="ESP32 直传测试"):
    created = client.post("/api/cameras", json={
        "name": name, "farm_id": 1, "source_type": "upload",
    })
    assert created.status_code == 200
    return created.get_json()["data"]


def test_esp32_upload_camera_auth_and_latest_frame(client):
    login(client)
    created = create_upload_camera(client)
    camera_id = created["camera_id"]
    token = created["upload_token"]
    upload_url = f"/api/device/cameras/{camera_id}/frame"

    bad = client.post(upload_url, data=JPEG_BYTES, content_type="image/jpeg",
                      headers={"Authorization": "Bearer wrong-token"})
    assert bad.status_code == 401

    empty = client.post(upload_url, data=b"", content_type="image/jpeg",
                        headers={"X-Camera-Token": token})
    assert empty.status_code == 422

    not_jpeg = client.post(upload_url, data=b"not-a-jpeg", content_type="image/jpeg",
                           headers={"X-Camera-Token": token})
    assert not_jpeg.status_code == 422

    uploaded = client.post(upload_url, data=JPEG_BYTES, content_type="image/jpeg",
                           headers={"Authorization": f"Bearer {token}"})
    assert uploaded.status_code == 200
    assert uploaded.get_json()["data"]["bytes"] == len(JPEG_BYTES)

    # 大屏无需登录即可读取最新帧，但管理配置不会泄露 Token 哈希。
    frame = client.get(f"/api/cameras/{camera_id}/latest-frame")
    assert frame.status_code == 200
    assert frame.data == JPEG_BYTES
    assert frame.headers["X-Camera-Online"] == "1"
    cameras = client.get("/api/cameras?farm_id=1").get_json()["data"]
    cam = next(c for c in cameras if c["camera_id"] == camera_id)
    assert cam["source_type"] == "upload"
    assert cam["online"] is True
    assert cam["stream"] is None
    assert cam["frame_url"] == f"/api/cameras/{camera_id}/latest-frame"
    assert "device_token_hash" not in cam

    # 手动抓拍使用当前最新帧，不主动连接 ESP32。
    snapshot = client.post(f"/api/cameras/{camera_id}/snapshot")
    assert snapshot.status_code == 200
    assert snapshot.get_json()["data"]["file_size"] == len(JPEG_BYTES)


def test_esp32_upload_camera_offline_keeps_last_frame(app, client):
    login(client)
    created = create_upload_camera(client, name="断线保留画面")
    camera_id = created["camera_id"]
    token = created["upload_token"]
    upload_url = f"/api/device/cameras/{camera_id}/frame"
    headers = {"X-Camera-Token": token}
    assert client.post(upload_url, data=JPEG_BYTES, content_type="image/jpeg",
                       headers=headers).status_code == 200

    con = dbx.connect(app.config)
    try:
        con.execute("UPDATE camera SET last_frame_at='2000-01-01 00:00:00', status=1 "
                    "WHERE camera_id=?", (camera_id,))
        con.commit()
    finally:
        con.close()

    frame = client.get(f"/api/cameras/{camera_id}/latest-frame")
    assert frame.status_code == 200
    assert frame.data == JPEG_BYTES
    assert frame.headers["X-Camera-Online"] == "0"
    cameras = client.get("/api/cameras?farm_id=1").get_json()["data"]
    cam = next(c for c in cameras if c["camera_id"] == camera_id)
    assert cam["online"] is False
    assert cam["status"] == 0


def test_esp32_upload_camera_size_limit(client, app):
    app.config["CAMERA_FRAME_MAX_BYTES"] = 32
    login(client)
    created = create_upload_camera(client, name="超大帧测试")
    camera_id = created["camera_id"]
    token = created["upload_token"]
    res = client.post(
        f"/api/device/cameras/{camera_id}/frame",
        data=JPEG_BYTES + b"x" * 100,
        content_type="image/jpeg",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert res.status_code == 413


def test_camera_live_broker_stream_and_auth(app, client):
    from camera_live import broker
    broker.reset()
    try:
        login(client)
        created = create_upload_camera(client, name="中继直播测试")
        camera_id = created["camera_id"]
        token = created["upload_token"]
        url = f"/api/device/cameras/{camera_id}/live"
        frame1 = JPEG_BYTES
        frame2 = JPEG_BYTES.replace(b"MicroFarmTestFrame", b"LiveFrame0000000002")
        payload = (len(frame1).to_bytes(4, "big") + frame1 +
                   len(frame2).to_bytes(4, "big") + frame2)

        bad = client.post(url, data=payload, content_type="application/octet-stream",
                          headers={"Authorization": "Bearer wrong"})
        assert bad.status_code == 401

        # 测试客户端会缓冲完整请求；真实 relay 使用 chunked 长连接。
        response = client.post(
            url, data=payload, content_type="application/octet-stream",
            headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 200
        assert b'"status":"connected"' in response.data
        assert broker.latest(camera_id).data == frame2

        cameras = client.get("/api/cameras?farm_id=1").get_json()["data"]
        cam = next(c for c in cameras if c["camera_id"] == camera_id)
        # 推流请求结束后应立即显示非直播，但最后一帧仍可用于抓拍。
        assert cam["live"] is False
        snapshot = client.post(f"/api/cameras/{camera_id}/snapshot")
        assert snapshot.status_code == 200

        broker.publish(camera_id, frame2)
        assert app.camera_stream_limiter is not None
        stream = client.get(f"/api/cameras/{camera_id}/stream", buffered=False)
        assert stream.status_code == 200
        assert stream.headers["X-Stream-Mode"] == "broker"
        first_chunk = next(stream.response)
        assert b"--microfarmlive" in first_chunk
        stream.close()
    finally:
        broker.reset()


def test_camera_token_rotate_and_mode_switch(client):
    login(client)
    created = create_upload_camera(client, name="轮换 Token 测试")
    camera_id = created["camera_id"]
    old_token = created["upload_token"]
    rotated = client.post(f"/api/cameras/{camera_id}/rotate-token")
    assert rotated.status_code == 200
    new_token = rotated.get_json()["data"]["upload_token"]
    assert new_token != old_token

    url = f"/api/device/cameras/{camera_id}/frame"
    assert client.post(url, data=JPEG_BYTES, content_type="image/jpeg",
                       headers={"X-Camera-Token": old_token}).status_code == 401
    assert client.post(url, data=JPEG_BYTES, content_type="image/jpeg",
                       headers={"X-Camera-Token": new_token}).status_code == 200

    # 不显式传 source_type 的旧客户端编辑名称时，应保持直传模式。
    renamed = client.put(f"/api/cameras/{camera_id}", json={"name": "只改名称"})
    assert renamed.status_code == 200
    assert "upload_token" not in renamed.get_json()["data"]
    assert client.post(url, data=JPEG_BYTES, content_type="image/jpeg",
                       headers={"X-Camera-Token": new_token}).status_code == 200

    switched = client.put(f"/api/cameras/{camera_id}", json={
        "name": "切回旧图传", "source_type": "stream",
        "stream_url": "http://127.0.0.1:9/stream",
    })
    assert switched.status_code == 200
    assert client.post(url, data=JPEG_BYTES, content_type="image/jpeg",
                       headers={"X-Camera-Token": new_token}).status_code == 404


def test_offline_stream_fails_fast_and_releases_slot(app, client, monkeypatch):
    """离线摄像头不能进入无限抓拍重试，结束后必须释放并发名额。"""
    def unavailable(*args, **kwargs):
        raise OSError("camera offline")

    monkeypatch.setattr("app.urllib.request.urlopen", unavailable)
    monkeypatch.setattr("app.open_camera_url", unavailable)
    monkeypatch.setattr("app.fetch_camera_image", unavailable)

    res = client.get("/api/cameras/1/stream")
    assert res.status_code == 503
    assert res.get_json()["code"] == 50301
    assert app.camera_stream_limiter.active == 0


def test_stream_limit_rejects_immediately_without_queue(app, client):
    """名额用尽时直接 503，不能让请求排队拖垮普通 API。"""
    limiter = app.camera_stream_limiter
    limiter.max_total = 1
    limiter.max_per_camera = 1
    lease = limiter.acquire(1)
    assert lease is not None
    try:
        res = client.get("/api/cameras/1/stream")
        assert res.status_code == 503
        assert res.get_json()["code"] == 50302
        assert limiter.active == 1
    finally:
        limiter.release(lease)
    assert limiter.active == 0
    limiter.release(lease)  # 重复释放必须是安全的空操作
    assert limiter.active == 0


def test_snapshot_stream_stops_after_failures(monkeypatch):
    """保底抓拍连续失败后生成器必须结束，不能永久占用线程。"""
    import app as app_module

    calls = {"count": 0}

    def unavailable(*args, **kwargs):
        calls["count"] += 1
        raise OSError("capture offline")

    monkeypatch.setattr(app_module, "fetch_camera_image", unavailable)
    monkeypatch.setattr(app_module.time, "sleep", lambda _seconds: None)
    frames = list(app_module.snapshot_mjpeg_frames({}, max_failures=2))
    assert frames == []
    assert calls["count"] == 2



def test_screen_dashboard_same_timestamp_prefers_latest_reading(app, client):
    """同一指标同一时间戳存在多条读数时，最新写入（reading_id 最大）应胜出。"""
    con = dbx.connect(app.config)
    try:
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        sensor = con.execute(
            "SELECT s.sensor_id, s.node_id, n.farm_id FROM sensor s "
            "JOIN sensor_node n ON n.node_id=s.node_id "
            "WHERE s.measure_type='soil_ph' AND n.farm_id=1 LIMIT 1").fetchone()
        con.execute("UPDATE sensor_node SET status=1, last_heartbeat=? WHERE node_id=?",
                    (ts, sensor["node_id"]))
        for uid, value in (("same-ts-old", 6.1), ("same-ts-new", 7.2)):
            con.execute(
                "INSERT INTO reading (reading_uid, sensor_id, node_id, farm_id, ts, value, unit, quality) "
                "VALUES (?,?,?,?,?,?, 'pH', 0)",
                (uid, sensor["sensor_id"], sensor["node_id"], sensor["farm_id"], ts, value))
        con.commit()
    finally:
        con.close()
    body = client.get("/api/screen/dashboard?farm_id=1").get_json()
    assert body["latest"]["soil_ph"]["value"] == 7.2
    points = body["trends"]["soil_ph"]
    assert points and points[-1]["value"] == 7.2


def test_screen_offline_device_metrics_marked_stale_and_not_fresh(app, client):
    """读数仍在新鲜期内但设备离线：顶部状态等待、在线数 0，指标降级标记过期。"""
    con = dbx.connect(app.config)
    try:
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        sensor = con.execute(
            "SELECT s.sensor_id, s.node_id, n.farm_id FROM sensor s "
            "JOIN sensor_node n ON n.node_id=s.node_id "
            "WHERE s.measure_type='air_temperature' AND n.farm_id=1 LIMIT 1").fetchone()
        con.execute(
            "INSERT INTO reading (reading_uid, sensor_id, node_id, farm_id, ts, value, unit, quality) "
            "VALUES ('offline-fresh-reading', ?, ?, ?, ?, 23.45, '℃', 0)",
            (sensor["sensor_id"], sensor["node_id"], sensor["farm_id"], ts))
        con.execute("UPDATE sensor_node SET status=1, last_heartbeat='2000-01-01 00:00:00'")
        con.execute("UPDATE gateway SET status=1, last_heartbeat='2000-01-01 00:00:00'")
        con.commit()
    finally:
        con.close()
    body = client.get("/api/screen/dashboard?farm_id=1").get_json()
    assert body["fresh"] is False
    assert body["summary"]["online_devices"] == 0
    assert body["device"]["status"] == "offline"
    temp = body["latest"]["air_temperature"]
    assert temp["value"] == 23.45
    assert temp["stale"] is True
    assert temp["degraded"] is True


def test_screen_fresh_tracks_online_device_and_per_metric_stale(app, client):
    """在线节点的新鲜读数才实时；同一视图内离线节点的指标单独标记过期。"""
    con = dbx.connect(app.config)
    try:
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        rows = {}
        for code in ("S-02", "S-04"):
            row = con.execute(
                "SELECT s.sensor_id, s.node_id, s.unit, n.farm_id, n.node_sn FROM sensor s "
                "JOIN sensor_node n ON n.node_id=s.node_id WHERE s.sensor_code=?", (code,)).fetchone()
            rows[code] = row
        # N-01 离线但土壤湿度读数在新鲜期内；N-02 在线且空气温度新鲜
        con.execute("UPDATE sensor_node SET status=1, last_heartbeat='2000-01-01 00:00:00'")
        con.execute("UPDATE sensor_node SET status=1, last_heartbeat=? WHERE node_sn='N-02'", (ts,))
        con.execute("UPDATE gateway SET status=1, last_heartbeat=?", (ts,))
        con.execute(
            "INSERT INTO reading (reading_uid, sensor_id, node_id, farm_id, ts, value, unit, quality) "
            "VALUES ('stale-moisture', ?, ?, ?, ?, 41.2, '%', 0)",
            (rows["S-02"]["sensor_id"], rows["S-02"]["node_id"], rows["S-02"]["farm_id"], ts))
        con.execute(
            "INSERT INTO reading (reading_uid, sensor_id, node_id, farm_id, ts, value, unit, quality) "
            "VALUES ('live-air', ?, ?, ?, ?, 25.6, '℃', 0)",
            (rows["S-04"]["sensor_id"], rows["S-04"]["node_id"], rows["S-04"]["farm_id"], ts))
        con.commit()
    finally:
        con.close()
    body = client.get("/api/screen/dashboard?farm_id=1").get_json()
    assert body["fresh"] is True
    assert body["summary"]["online_devices"] == 1
    assert body["device"]["device_id"] == "N-02"
    assert body["device"]["status"] == "online"
    assert body["latest"]["air_temperature"]["value"] == 25.6
    assert body["latest"]["air_temperature"]["stale"] is False
    assert body["latest"]["soil_moisture"]["value"] == 41.2
    assert body["latest"]["soil_moisture"]["stale"] is True
    assert body["latest"]["soil_moisture"]["degraded"] is True


def test_screen_device_card_prefers_current_farm_when_all_offline(app, client):
    """全部节点离线时设备卡片优先当前 Farm1 最近活跃节点，而非 Farm2 N-REAL。"""
    con = dbx.connect(app.config)
    try:
        owner_id = con.execute("SELECT user_id FROM sys_user WHERE username='admin'").fetchone()[0]
        farm_id = con.insert(
            "INSERT INTO farm (farm_code, name, longitude, latitude, owner_id, is_public, status) "
            "VALUES ('F-OFFLINE', '离线测试农园', 104.0, 30.0, ?, 1, 1)", (owner_id,))
        gateway_id = con.insert(
            "INSERT INTO gateway (gateway_sn, model, status, farm_id, last_heartbeat) "
            "VALUES ('GW-OFFLINE', 'TEST', 1, ?, '2020-01-01 00:00:00')", (farm_id,))
        con.insert(
            "INSERT INTO sensor_node (node_sn, node_type, location, status, gateway_id, farm_id, last_heartbeat) "
            "VALUES ('N-REAL', 'air', 'Farm2 气象节点', 1, ?, ?, '2020-01-01 00:00:00')",
            (gateway_id, farm_id))
        con.execute("UPDATE sensor_node SET status=1, last_heartbeat='2000-01-01 00:00:00' "
                    "WHERE farm_id=1")
        con.commit()
    finally:
        con.close()
    unified = client.get("/api/screen/dashboard").get_json()
    assert unified["summary"]["online_devices"] == 0
    assert unified["fresh"] is False
    assert unified["device"]["device_id"] == "N-01"
    assert unified["device"]["status"] == "offline"

    con = dbx.connect(app.config)
    try:
        con.execute("UPDATE sensor_node SET last_heartbeat='2000-01-03 00:00:00' WHERE node_sn='N-02'")
        con.commit()
    finally:
        con.close()
    unified2 = client.get("/api/screen/dashboard").get_json()
    assert unified2["device"]["device_id"] == "N-02"


def test_screen_camera_offline_clears_stale_frame_contract(client):
    """离线 / 超过时限无新帧的直传摄像头标记 frame_fresh=False，大屏代码清空旧帧。"""
    login(client)
    created = client.post("/api/cameras", json={
        "name": "离线清帧测试", "farm_id": 1, "source_type": "upload"})
    assert created.status_code == 200
    data = created.get_json()["data"]
    camera_id, token = data["camera_id"], data["upload_token"]
    upload_url = f"/api/device/cameras/{camera_id}/frame"
    assert client.post(upload_url, data=JPEG_BYTES, content_type="image/jpeg",
                       headers={"X-Camera-Token": token}).status_code == 200
    cameras = client.get("/api/cameras?view=screen").get_json()["data"]
    cam = next(c for c in cameras if c["camera_id"] == camera_id)
    assert cam["online"] is True and cam["frame_fresh"] is True

    from pathlib import Path as _Path
    con = dbx.connect(client.application.config)
    try:
        con.execute("UPDATE camera SET last_frame_at='2000-01-01 00:00:00' WHERE camera_id=?",
                    (camera_id,))
        con.commit()
    finally:
        con.close()
    cameras = client.get("/api/cameras?view=screen").get_json()["data"]
    cam = next(c for c in cameras if c["camera_id"] == camera_id)
    assert cam["online"] is False and cam["frame_fresh"] is False
    # 直传接口保留历史帧用于管理端抓拍，但离线响应头必须为 0，大屏前端不加载旧帧
    frame = client.get(f"/api/cameras/{camera_id}/latest-frame")
    assert frame.status_code == 200
    assert frame.headers["X-Camera-Online"] == "0"
    root = _Path(__file__).resolve().parents[2]
    screen_js = (root / "app" / "static" / "screen.js").read_text(encoding="utf-8")
    admin_js = (root / "app" / "static" / "app.js").read_text(encoding="utf-8")
    assert 'if (!cam.online || !cam.frame_url)' in screen_js
    assert 'classList.remove("online", "has-last-frame")' in screen_js
    assert 'if (!cam.online || !cam.frame_url)' in admin_js
    assert 'classList.remove("online", "has-last-frame")' in admin_js
    assert client.delete(f"/api/cameras/{camera_id}").status_code == 200


def test_gitignore_allows_deploy_directory(tmp_path):
    import shutil
    import subprocess
    root = Path(__file__).resolve().parents[2]
    gitignore = (root / ".gitignore").read_text(encoding="utf-8")
    assert "!/deploy/" in gitignore
    git = shutil.which("git")
    assert git, "未找到 git，无法校验 .gitignore"
    # codeload 源码包目录不含 .git；此时在临时 git 仓库中按同一份 .gitignore 验证
    probe = subprocess.run([git, "rev-parse", "--is-inside-work-tree"], cwd=str(root),
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
    if probe.returncode == 0 and probe.stdout.strip() == "true":
        check_root = root
    else:
        check_root = tmp_path
        (check_root / ".gitignore").write_text(gitignore, encoding="utf-8")
        (check_root / "deploy").mkdir()
        (check_root / "deploy" / "new-service.conf").write_text("ok", encoding="utf-8")
        init = subprocess.run([git, "init", "-q"], cwd=str(check_root),
                              capture_output=True, text=True, encoding="utf-8", errors="replace")
        assert init.returncode == 0, init.stderr
    result = subprocess.run([git, "check-ignore", "-q", "deploy/new-service.conf"],
                            cwd=str(check_root), capture_output=True, text=True,
                            encoding="utf-8", errors="replace")
    assert result.returncode == 1  # 1 表示未被忽略


def test_screen_dashboard_readonly_batched_queries_and_stale_db_untouched(app, client, monkeypatch):
    """大屏 GET 不写库（不改设备状态）且 SQL 查询合并为常量级。"""
    import app as app_mod
    monkeypatch.setattr(app_mod, "probe_camera", lambda url, timeout=0.8: False)
    con = dbx.connect(app.config)
    try:
        con.execute("UPDATE sensor_node SET status=1, last_heartbeat='2000-01-01 00:00:00' "
                    "WHERE farm_id=1")
        con.commit()
    finally:
        con.close()
    counts = {"sql": 0, "writes": 0}
    orig_execute = dbx.Connection.execute
    orig_insert = dbx.Connection.insert

    def counting_execute(self, sql, params=()):
        counts["sql"] += 1
        if sql.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE", "REPLACE")):
            counts["writes"] += 1
        return orig_execute(self, sql, params)

    def counting_insert(self, sql, params=()):
        counts["sql"] += 1
        counts["writes"] += 1
        return orig_insert(self, sql, params)

    monkeypatch.setattr(dbx.Connection, "execute", counting_execute)
    monkeypatch.setattr(dbx.Connection, "insert", counting_insert)
    body = client.get("/api/screen/dashboard?farm_id=1").get_json()
    assert body["fresh"] is False
    assert body["summary"]["online_devices"] == 0
    assert body["device"]["status"] == "offline"
    assert counts["writes"] == 0
    assert counts["sql"] <= 12  # 优化前 40 条 SQL + 2 次 UPDATE
    con = dbx.connect(app.config)
    try:
        status = con.execute("SELECT status FROM sensor_node WHERE node_sn='N-01'").fetchone()["status"]
        assert status == 1  # GET 保持只读，不把数据库状态改掉
    finally:
        con.close()

    counts["sql"] = counts["writes"] = 0
    unified = client.get("/api/screen/dashboard").get_json()
    assert unified["summary"]["online_devices"] == 0
    assert counts["writes"] == 0
    assert counts["sql"] <= 12


def test_history_all_merged_into_two_queries(client, monkeypatch):
    """history/all 由每指标 2 次查询合并为 1 次聚合 + 1 次窗口最新值查询。"""
    login(client)
    counts = {"sql": 0}
    orig_execute = dbx.Connection.execute

    def counting_execute(self, sql, params=()):
        counts["sql"] += 1
        return orig_execute(self, sql, params)

    monkeypatch.setattr(dbx.Connection, "execute", counting_execute)
    res = client.get("/api/farms/1/history/all?hours=24")
    assert res.status_code == 200
    data = res.get_json()["data"]
    assert counts["sql"] <= 3  # 2 条业务聚合查询 + 1 条管理员权限校验（优化前 14×2=28 条）
    expected_metrics = set(app_mod_screen_metrics()) | {"rainfall_hourly"}
    assert set(data["series"]) == expected_metrics
    assert set(data["latest"]) == expected_metrics
    assert all("points" in item for item in data["series"].values())


def app_mod_screen_metrics():
    import app as app_mod
    return list(app_mod.SCREEN_METRICS.keys())


def test_camera_status_map_concurrent_cached_and_failure_cooldown(app, client, monkeypatch):
    """摄像头探测并发执行、结果缓存命中不再探测、失败进入冷却期，且 GET 不写库。"""
    import threading
    import time
    import app as app_mod

    con = dbx.connect(app.config)
    try:
        for i in range(6):
            con.execute(
                "INSERT INTO camera (farm_id, name, stream_url, resolution, status) "
                "VALUES (1, ?, ?, 'TEST', 0)",
                (f'并发探测测试{i}', f'http://10.60.0.{i + 1}:81/stream'))
        con.execute(
            "INSERT INTO camera (farm_id, name, stream_url, resolution, status) "
            "VALUES (1, '失败冷却测试', 'http://fail-camera.local/stream', 'TEST', 0)")
        con.commit()
    finally:
        con.close()
    calls = []
    lock = threading.Lock()

    def fake_probe(url, timeout=0.8):
        with lock:
            calls.append(url)
        time.sleep(0.05)
        return "fail-camera" not in url

    monkeypatch.setattr(app_mod, "probe_camera", fake_probe)
    # 隔离 127.0.0.1:8101 直播状态探测：本机未启动该服务且端口丢包时会额外阻塞 1 秒，
    # 与摄像头并发探测耗时无关。
    monkeypatch.setattr(app_mod, "async_live_statuses", lambda: {})
    counts = {"writes": 0}
    orig_execute = dbx.Connection.execute

    def counting_execute(self, sql, params=()):
        if sql.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE", "REPLACE")):
            counts["writes"] += 1
        return orig_execute(self, sql, params)

    monkeypatch.setattr(dbx.Connection, "execute", counting_execute)

    t0 = time.perf_counter()
    first = client.get("/api/cameras?farm_id=1")
    elapsed = time.perf_counter() - t0
    assert first.status_code == 200
    rows = first.get_json()["data"]
    assert any(c["name"] == "并发探测测试0" and c["online"] is True for c in rows)
    assert any(c["name"] == "失败冷却测试" and c["online"] is False for c in rows)
    assert counts["writes"] == 0
    probed_once = len(calls)
    assert probed_once >= 7
    # 并发探测：8 路并行，2 个批次约 100ms；串行至少 probed_once*50ms
    assert elapsed < probed_once * 0.05 * 0.75

    calls.clear()
    second = client.get("/api/cameras?farm_id=1")
    assert second.status_code == 200
    assert calls == []  # 命中缓存/失败冷却，立即返回且不再探测

    # 失败摄像头冷却期长于普通缓存 TTL：把普通缓存设为 0 后再次请求，失败设备仍不重复探测
    app.config["CAMERA_PROBE_CACHE_SECONDS"] = 0.0
    app.config["CAMERA_PROBE_COOLDOWN_SECONDS"] = 60.0
    # 清掉普通成功摄像头缓存，仅保留失败摄像头冷却记录
    cache = app.extensions["camera_probe_cache"]["entries"]
    for cid in list(cache):
        if cache[cid]["status"] == 1:
            cache.pop(cid, None)
    calls.clear()
    third = client.get("/api/cameras?farm_id=1")
    assert third.status_code == 200
    assert not any("fail-camera" in url for url in calls)  # 失败摄像头处于冷却期
    assert any("10.60.0." in url for url in calls)  # 成功探测缓存过期后重新探测
