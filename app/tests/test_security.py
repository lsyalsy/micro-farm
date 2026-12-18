# -*- coding: utf-8 -*-
"""安全与配置增强测试：上传魔数、MAX_CONTENT_LENGTH、密钥持久化、会话安全项、健康检查、统一错误、摄像头地址校验。"""
from __future__ import annotations

import io
import json
import os
import sys
from pathlib import Path

import pytest

APP_DIR = Path(__file__).resolve().parents[1]
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import app as app_mod  # noqa: E402


def make_config(tmp_path, **extra):
    cfg = {
        "TESTING": True,
        "SECRET_KEY": "security-test-key",
        "DB_BACKEND": "sqlite",
        "DB_PATH": str(tmp_path / "security.db"),
        "UPLOAD_DIR": str(tmp_path / "uploads"),
    }
    cfg.update(extra)
    return cfg


@pytest.fixture
def app(tmp_path):
    return app_mod.create_app(make_config(tmp_path))


@pytest.fixture
def client(app):
    return app.test_client()


def login(client, username="admin", password="admin123"):
    return client.post("/api/auth/login", json={"username": username, "password": password})


def test_pest_upload_magic_validation_and_randomized_filename(app, client):
    login(client)
    jpeg = b"\xff\xd8\xff\xe0" + b"jpeg-body" * 4
    res = client.post("/api/pest/analyze", data={
        "image": (io.BytesIO(jpeg), "../../evil name.jpg"),
    }, content_type="multipart/form-data")
    assert res.status_code == 200
    body = res.get_json()["data"]
    url = body["image_url"]
    assert url.startswith("/uploads/")
    filename = url.rsplit("/", 1)[-1]
    assert filename.endswith(".jpg") and len(filename) == 32 + 4
    assert "evil" not in filename and " " not in filename
    assert (Path(app.config["UPLOAD_DIR"]) / filename).is_file()

    png = b"\x89PNG\r\n\x1a\n" + b"png-body"
    res_png = client.post("/api/pest/analyze", data={
        "image": (io.BytesIO(png), "claim_is_jpg.jpg"),
    }, content_type="multipart/form-data")
    assert res_png.status_code == 200
    png_file = res_png.get_json()["data"]["image_url"].rsplit("/", 1)[-1]
    assert png_file.endswith(".png")

    fake = client.post("/api/pest/analyze", data={
        "image": (io.BytesIO(b"not-a-real-image"), "fake.jpg"),
    }, content_type="multipart/form-data")
    assert fake.status_code == 422
    assert fake.get_json()["code"] == 42201
    assert fake.get_json()["data"] is None


def test_global_max_content_length_returns_json_413(app, client):
    assert app.config["MAX_CONTENT_LENGTH"] == 16 * 1024 * 1024
    login(client)
    app.config["MAX_CONTENT_LENGTH"] = 256
    big = b"\xff\xd8\xff\xe0" + b"x" * 2000
    res = client.post("/api/pest/analyze", data={
        "image": (io.BytesIO(big), "big.jpg"),
    }, content_type="multipart/form-data")
    assert res.status_code == 413
    assert res.is_json
    body = res.get_json()
    assert body["code"] == 41301 and body["data"] is None
    assert "Traceback" not in body["message"]


def test_secret_key_persists_instance_file_and_session_survives_restart(tmp_path, monkeypatch):
    monkeypatch.delenv("SECRET_KEY", raising=False)
    monkeypatch.delenv("SECRET_KEY_FILE", raising=False)
    key_file = tmp_path / "instance" / "secret_key"
    cfg = make_config(tmp_path, SECRET_KEY=None, SECRET_KEY_FILE=str(key_file))
    app1 = app_mod.create_app(cfg)
    assert key_file.is_file()
    assert key_file.read_text(encoding="utf-8").strip() == app1.config["SECRET_KEY"]
    # Windows NTFS 不保留 POSIX 0o600 权限位，仅在类 Unix 平台断言
    if os.name != "nt":
        assert (key_file.stat().st_mode & 0o777) == 0o600

    app2 = app_mod.create_app(cfg)
    assert app2.config["SECRET_KEY"] == app1.config["SECRET_KEY"]

    client1 = app1.test_client()
    assert login(client1).status_code == 200
    cookie_name = app1.config["SESSION_COOKIE_NAME"]
    cookie = client1.get_cookie(cookie_name)
    assert cookie is not None
    client2 = app2.test_client()
    client2.set_cookie(cookie_name, cookie.value)
    session_res = client2.get("/api/session")
    assert session_res.status_code == 200
    assert session_res.get_json()["data"]["logged_in"] is True
    # 会话 cookie 默认安全项
    assert app1.config["SESSION_COOKIE_HTTPONLY"] is True
    assert app1.config["SESSION_COOKIE_SAMESITE"] == "Lax"


def test_session_cookie_security_options_configurable(tmp_path):
    app = app_mod.create_app(make_config(tmp_path, **{
        "SESSION_COOKIE_SECURE": True,
        "SESSION_COOKIE_HTTPONLY": True,
        "SESSION_COOKIE_SAMESITE": "Strict",
        "SESSION_COOKIE_NAME": "custom_session",
    }))
    client = app.test_client()
    res = login(client)
    assert res.status_code == 200
    set_cookie = res.headers.get("Set-Cookie", "")
    assert "custom_session=" in set_cookie
    assert "Secure" in set_cookie
    assert "HttpOnly" in set_cookie
    assert "SameSite=Strict" in set_cookie


def test_healthz_ok_and_degraded(monkeypatch, client):
    res = client.get("/healthz")
    assert res.status_code == 200
    body = res.get_json()
    assert body["status"] == "ok"
    assert body["database"] == "ok"
    assert body["upload_dir"] == "ok"
    assert body["camera_broker"] == "ok"
    assert body["checks"]["database"]["status"] == "ok"
    assert body["checks"]["database"]["backend"] == "sqlite"

    def broken_query(*args, **kwargs):
        raise RuntimeError("db password=super-secret internal detail")

    monkeypatch.setattr(app_mod, "query_one", broken_query)
    res2 = client.get("/healthz")
    assert res2.status_code == 503
    body2 = res2.get_json()
    assert body2["status"] == "degraded"
    assert body2["checks"]["database"]["status"] == "error"
    raw = res2.get_data(as_text=True)
    assert "super-secret" not in raw and "Traceback" not in raw


def test_unified_json_errors_without_internal_details(monkeypatch, client):
    not_found = client.get("/api/does-not-exist")
    assert not_found.status_code == 404 and not_found.is_json
    assert not_found.get_json()["code"] == 40401
    assert not_found.get_json()["data"] is None

    method = client.delete("/api/session")
    assert method.status_code == 405 and method.is_json
    assert method.get_json()["code"] == 40501

    def broken_query(*args, **kwargs):
        raise RuntimeError("internal secret stack detail")

    monkeypatch.setattr(app_mod, "query", broken_query)
    err = client.get("/api/screen/farms")
    assert err.status_code == 500 and err.is_json
    body = err.get_json()
    assert body["code"] == 50001
    assert body["message"] == "服务器内部错误"
    raw = err.get_data(as_text=True)
    assert "internal secret" not in raw and "Traceback" not in raw


def test_camera_url_blocks_metadata_and_private_config(app, client, monkeypatch):
    login(client)
    bad_urls = [
        "http://169.254.169.254/latest/meta-data/",
        "http://100.100.100.200/latest/meta-data/",
        "http://169.254.170.2/v2/credentials",
        "http://metadata.google.internal/computeMetadata/v1/",
        "http://[fd00:ec2::254]/latest/meta-data/",
    ]
    for idx, url in enumerate(bad_urls):
        res = client.post("/api/cameras", json={"name": f"元数据拦截{idx}", "stream_url": url})
        assert res.status_code == 422, (url, res.status_code, res.get_data(as_text=True))
        assert res.get_json()["code"] == 42201
        assert "不允许" in res.get_json()["message"]

    # 默认允许局域网/本机演示摄像头
    lan = client.post("/api/cameras", json={
        "name": "默认允许局域网", "stream_url": "http://192.168.43.50:81/stream"})
    assert lan.status_code == 200
    lan_id = lan.get_json()["data"]["camera_id"]
    assert client.delete(f"/api/cameras/{lan_id}").status_code == 200

    # 私网限制可配置：开启后拦截私网/回环，公网仍可配置，元数据始终拦截
    app.config["CAMERA_BLOCK_PRIVATE_NETWORKS"] = True
    for url in ("http://192.168.43.50/stream", "http://127.0.0.1:81/stream", "http://10.0.0.8/stream"):
        res = client.post("/api/cameras", json={"name": "私网拦截", "stream_url": url})
        assert res.status_code == 422
        assert res.get_json()["code"] == 42201
    public = client.post("/api/cameras", json={
        "name": "公网摄像头", "stream_url": "http://8.8.8.8/stream"})
    assert public.status_code == 200
    client.delete(f"/api/cameras/{public.get_json()['data']['camera_id']}")
    meta = client.post("/api/cameras", json={
        "name": "元数据仍拦截", "stream_url": "http://169.254.169.254/stream"})
    assert meta.status_code == 422
    app.config["CAMERA_BLOCK_PRIVATE_NETWORKS"] = False

    # 即使绕过创建校验，直连流接口也拒绝元数据地址
    bad_id = db_insert_camera(app, "http://169.254.169.254/latest/meta-data/")
    stream_res = client.get(f"/api/cameras/{bad_id}/stream")
    assert stream_res.status_code == 422
    assert stream_res.get_json()["code"] == 42201


def db_insert_camera(app, stream_url: str) -> int:
    import db as dbx
    con = dbx.connect(app.config)
    try:
        cam_id = con.insert(
            "INSERT INTO camera (farm_id, name, stream_url, resolution, status) "
            "VALUES (1, '绕过校验测试', ?, 'TEST', 0)", (stream_url,))
        con.commit()
        return cam_id
    finally:
        con.close()


def test_device_api_token_auth_when_configured(app, client):
    app.config["DEVICE_API_TOKEN"] = "device-secret-token"
    hb = {"node_sn": "N-01", "battery": 80, "rssi": -50}
    assert client.post("/api/devices/heartbeat", json=hb).status_code == 401
    wrong = client.post("/api/devices/heartbeat", json=hb,
                        headers={"Authorization": "Bearer wrong"})
    assert wrong.status_code == 401 and wrong.get_json()["code"] == 40103
    ok_bearer = client.post("/api/devices/heartbeat", json=hb,
                            headers={"Authorization": "Bearer device-secret-token"})
    assert ok_bearer.status_code == 200
    ok_header = client.post("/api/devices/heartbeat", json=hb,
                            headers={"X-Device-Token": "device-secret-token"})
    assert ok_header.status_code == 200

    payload = {"node_sn": "N-01", "measurements": [{"sensor_code": "S-01", "value": 21.5}]}
    assert client.post("/api/telemetry/batch", json=payload).status_code == 401
    assert client.post("/api/telemetry/batch", json=payload,
                       headers={"X-Device-Token": "device-secret-token"}).status_code == 200
    assert client.get("/api/devices/N-01/commands").status_code == 401
    assert client.get("/api/devices/N-01/commands",
                      headers={"Authorization": "Bearer device-secret-token"}).status_code == 200
    ack = client.post("/api/devices/N-01/commands/999/ack", json={"status": "done"})
    assert ack.status_code == 401


def test_private_farm_cross_tenant_access_denied(app, client):
    import db as dbx
    con = dbx.connect(app.config)
    try:
        manager_id = con.execute("SELECT user_id FROM sys_user WHERE username='manager'").fetchone()[0]
        farm_id = con.insert(
            "INSERT INTO farm (farm_code, name, longitude, latitude, owner_id, is_public, status) "
            "VALUES ('F-PRIVATE', '私有农园', 104.0, 30.0, ?, 0, 1)", (manager_id,))
        gw = con.insert("INSERT INTO gateway (gateway_sn, model, status, farm_id) "
                        "VALUES ('GW-PRIVATE', 'TEST', 1, ?)", (farm_id,))
        node = con.insert("INSERT INTO sensor_node (node_sn, node_type, location, status, gateway_id, farm_id) "
                          "VALUES ('N-PRIVATE', 'test', '私有区', 1, ?, ?)", (gw, farm_id))
        sensor = con.insert("INSERT INTO sensor (sensor_code, measure_type, unit, range_min, range_max, "
                            "period_min, status, node_id) VALUES ('S-PRIVATE', 'air_temperature', '℃', "
                            "-10, 50, 5, 1, ?)", (node,))
        ts = app_mod.now_iso()
        con.execute("INSERT INTO reading (reading_uid, sensor_id, node_id, farm_id, ts, value, unit, quality) "
                    "VALUES ('priv-reading', ?, ?, ?, ?, 25.0, '℃', 0)", (sensor, node, farm_id, ts))
        con.insert("INSERT INTO alarm (farm_id, node_id, alarm_type, level, current_value, status, message) "
                   "VALUES (?, ?, 'PRIVATE_ALARM', 2, 25, 0, '私有告警')", (farm_id, node))
        cam_id = con.insert("INSERT INTO camera (farm_id, name, stream_url, resolution, status) "
                            "VALUES (?, '私有摄像头', 'http://192.168.43.99/stream', 'TEST', 0)", (farm_id,))
        con.commit()
    finally:
        con.close()

    anon = app.test_client()
    assert anon.get(f"/api/screen/dashboard?farm_id={farm_id}").status_code == 403
    assert anon.get(f"/api/cameras/{cam_id}").status_code == 403
    assert anon.get(f"/api/cameras?farm_id={farm_id}").status_code == 403

    grower = app.test_client()
    login(grower, "grower", "grower123")
    assert grower.get(f"/api/farms/{farm_id}/dashboard").status_code == 403
    assert grower.get(f"/api/farms/{farm_id}/history").status_code == 403
    assert grower.get(f"/api/farms/{farm_id}/history/all").status_code == 403
    assert grower.get(f"/api/export/history.csv?farm_id={farm_id}").status_code == 403
    assert grower.get(f"/api/export/alarms.csv?farm_id={farm_id}").status_code == 403
    assert grower.get(f"/api/alarms?farm_id={farm_id}").status_code == 403
    assert grower.get(f"/api/cameras?farm_id={farm_id}").status_code == 403
    assert grower.get(f"/api/devices?farm_id={farm_id}").status_code == 403
    assert grower.get(f"/api/gateways?farm_id={farm_id}").status_code == 403
    # 未指定 farm_id 的列表只能看到公开/自有园区，不含私有农园
    nodes = grower.get("/api/devices").get_json()["data"]
    assert all(n["node_sn"] != "N-PRIVATE" for n in nodes)
    alarms = grower.get("/api/alarms").get_json()["data"]
    assert all(a["alarm_type"] != "PRIVATE_ALARM" for a in alarms)
    cams = grower.get("/api/cameras").get_json()["data"]
    assert all(c["camera_id"] != cam_id for c in cams)

    # 所有者 manager 可读，但另一名有 device:edit 的用户不能改其私有摄像头
    manager = app.test_client()
    login(manager, "manager", "manager123")
    assert manager.get(f"/api/farms/{farm_id}/dashboard").status_code == 200
    assert manager.get(f"/api/farms/{farm_id}/history").status_code == 200

    admin = app.test_client()
    login(admin)
    admin_farm = admin.post("/api/farms", json={"name": "管理员私有园", "longitude": 104,
                                                 "latitude": 30}).get_json()["data"]["farm_id"]
    con = dbx.connect(app.config)
    try:
        con.execute("UPDATE farm SET is_public=0 WHERE farm_id=?", (admin_farm,))
        admin_cam = con.insert(
            "INSERT INTO camera (farm_id, name, stream_url, resolution, status) "
            "VALUES (?, '管理员私有摄像头', 'http://192.168.43.98/stream', 'TEST', 0)", (admin_farm,))
        con.commit()
    finally:
        con.close()
    assert manager.put(f"/api/cameras/{admin_cam}", json={"name": "越权改名"}).status_code == 403
    assert manager.post("/api/cameras", json={"farm_id": admin_farm, "name": "越权新增",
                                              "stream_url": "192.168.43.97"}).status_code == 403
    assert manager.delete(f"/api/cameras/{admin_cam}").status_code == 403
    assert manager.get(f"/api/screen/dashboard?farm_id={admin_farm}").status_code == 403
    assert admin.get(f"/api/screen/dashboard?farm_id={admin_farm}").status_code == 200


def test_uploads_require_login(app, client):
    upload_dir = Path(app.config["UPLOAD_DIR"])
    upload_dir.mkdir(parents=True, exist_ok=True)
    (upload_dir / "sample.jpg").write_bytes(b"\xff\xd8\xff\xe0demo")
    anon = app.test_client()
    assert anon.get("/uploads/sample.jpg").status_code == 401
    login(client)
    res = client.get("/uploads/sample.jpg")
    assert res.status_code == 200 and res.data == b"\xff\xd8\xff\xe0demo"


def test_camera_ssrf_redirect_is_blocked(app, client, monkeypatch):
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import threading

    hits = []

    class RedirectHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def do_GET(self):
            hits.append(self.path)
            self.send_response(302)
            self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
            self.end_headers()

    server = HTTPServer(("127.0.0.1", 0), RedirectHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/stream"
        import db as dbx
        con = dbx.connect(app.config)
        try:
            camera = con.execute("SELECT * FROM camera WHERE camera_id=1").fetchone()
        finally:
            con.close()
        camera = dict(camera)
        camera["stream_url"] = url
        with pytest.raises(Exception):
            app_mod.fetch_camera_image(camera, timeout=2)
        assert len(hits) == 1
    finally:
        server.shutdown()
        server.server_close()


def test_frontend_escapes_dynamic_fields():
    root = Path(__file__).resolve().parents[2]
    screen_js = (root / "app" / "static" / "screen.js").read_text(encoding="utf-8")
    assert "esc(a.message" in screen_js
    assert "${a.message}" not in screen_js
    assert "${cam.name}" not in screen_js
    assert "esc(cam.name" in screen_js
    ops_html = (root / "app" / "templates" / "ops.html").read_text(encoding="utf-8")
    assert "esc(r.detail" in ops_html and "esc(n.title)" in ops_html
