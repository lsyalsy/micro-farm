# -*- coding: utf-8 -*-
"""归档样例库（samples/microfarm-sample.db）完整性、脱敏与应用冒烟回归测试。"""
from __future__ import annotations

import hashlib
import re
import shutil
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1]
ROOT = Path(__file__).resolve().parents[2]
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import app as app_mod  # noqa: E402
import db as dbx  # noqa: E402

SAMPLE_DB = ROOT / "samples" / "microfarm-sample.db"


def _all_texts(con: sqlite3.Connection) -> list[str]:
    texts: list[str] = []
    tables = [r[0] for r in con.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()]
    for table in tables:
        for row in con.execute(f'SELECT * FROM "{table}"').fetchall():
            for value in row:
                if isinstance(value, str):
                    texts.append(value)
    return texts


def test_sample_database_integrity_counts_and_redaction():
    assert SAMPLE_DB.is_file(), "缺少 samples/microfarm-sample.db"
    size = SAMPLE_DB.stat().st_size
    assert 0 < size <= 5 * 1024 * 1024, f"样例库超过 5MB：{size}"
    con = sqlite3.connect(SAMPLE_DB.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        tables = {r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()}
        for name in ("farm", "gateway", "sensor_node", "sensor", "reading", "threshold_rule",
                     "alarm", "irrigation_task", "sys_user", "audit_log", "camera",
                     "video_record", "pest_report"):
            assert name in tables
        assert len(tables) >= 20

        def count(table: str) -> int:
            return int(con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])

        assert count("farm") == 2
        assert count("gateway") == 2
        assert count("sensor_node") == 2
        assert count("sensor") == 13
        assert count("reading") == 13 * 289 == 3757
        assert count("threshold_rule") >= 3
        assert count("alarm") >= 3
        assert count("irrigation_task") >= 3
        # 不含审计日志、摄像头凭据、上传图片/录像/识别记录
        assert count("audit_log") == 0
        assert count("camera") == 0
        assert count("video_record") == 0
        assert count("pest_report") == 0

        farms = [r[0] for r in con.execute("SELECT name FROM farm ORDER BY farm_id").fetchall()]
        assert farms == ["示例农场 A", "示例农场 B"]
        users = [r[0] for r in con.execute("SELECT username FROM sys_user").fetchall()]
        assert users == ["demo"], f"样例库只应有演示账号 demo：{users}"

        meta = con.execute(
            "SELECT COUNT(*) AS c, COUNT(DISTINCT sensor_id) AS sensors, COUNT(DISTINCT ts) AS points, "
            "MIN(ts) AS min_ts, MAX(ts) AS max_ts FROM reading").fetchone()
        assert meta[0] == 3757 and meta[1] == 13 and meta[2] == 289
        min_dt = datetime.fromisoformat(meta[3])
        max_dt = datetime.fromisoformat(meta[4])
        assert max_dt - min_dt >= timedelta(hours=24)
        # 289 个时间点等间隔 5 分钟
        assert (max_dt - min_dt).total_seconds() == 288 * 5 * 60

        # 文本脱敏：不含 IP / URL / 上传路径 / 生产环境特征 / 真实用户名
        texts = _all_texts(con)
        joined = "\n".join(texts)
        assert not re.search(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", joined), "样例库包含 IP 样式字符串"
        for forbidden in (
            "8.210.39." + "250",
            "192.168." + "43",
            "西南民族大学",
            "uploads/",
            "http://",
            "https://",
            "cam/cam1",
            "cam/cam2",
            "microfarm.db",
        ):
            assert forbidden not in joined, f"样例库包含禁止特征：{forbidden}"
        assert "合成数据" in joined and "不含任何生产数据" in joined
    finally:
        con.close()


def test_sample_database_app_smoke_login_screen_and_dashboard(tmp_path, monkeypatch):
    assert SAMPLE_DB.is_file()
    monkeypatch.delenv("SCREEN_BACKFILL_ENABLED", raising=False)
    work_db = tmp_path / "microfarm-sample.db"
    shutil.copy2(SAMPLE_DB, work_db)
    before_sha = hashlib.sha256(SAMPLE_DB.read_bytes()).hexdigest()
    # 仅在临时工作副本上把合成读数/心跳平移到当前时间，验证大屏新鲜态；仓库样例库不变
    now_dt = datetime.now().replace(second=0, microsecond=0)
    now_iso = now_dt.isoformat(sep=" ")
    con_shift = sqlite3.connect(str(work_db))
    try:
        max_ts = con_shift.execute("SELECT MAX(ts) FROM reading").fetchone()[0]
        delta = int((now_dt - datetime.fromisoformat(max_ts)).total_seconds())
        con_shift.execute("UPDATE reading SET ts = datetime(ts, ? || ' seconds')",
                          (f"{delta:+d}",))
        con_shift.execute("UPDATE sensor_node SET last_heartbeat=?", (now_iso,))
        con_shift.execute("UPDATE gateway SET last_heartbeat=?", (now_iso,))
        con_shift.commit()
    finally:
        con_shift.close()

    cfg = {
        "TESTING": True,
        "SECRET_KEY": "sample-db-test-key",
        "DB_BACKEND": "sqlite",
        "DB_PATH": str(work_db),
        "UPLOAD_DIR": str(tmp_path / "uploads"),
    }
    app = app_mod.create_app(cfg)
    con = dbx.connect(cfg)
    try:
        # 加载样例库不应触发补点/新增读数
        assert con.execute("SELECT COUNT(*) FROM reading").fetchone()[0] == 3757
    finally:
        con.close()

    client = app.test_client()
    res = client.post("/api/auth/login", json={"username": "demo", "password": "Demo@12345"})
    assert res.status_code == 200, res.get_data(as_text=True)
    login_body = res.get_json()
    assert login_body["code"] == 0
    assert login_body["data"]["user"]["username"] == "demo"
    assert login_body["data"]["user"]["role"] == "ADMIN"

    screen = client.get("/screen")
    assert screen.status_code == 200
    assert "screen.js" in screen.get_data(as_text=True)

    farms = client.get("/api/screen/farms").get_json()
    assert farms["code"] == 0
    assert [f["name"] for f in farms["data"]] == ["示例农场 A", "示例农场 B"]

    dash = client.get("/api/screen/dashboard")
    assert dash.status_code == 200
    data = dash.get_json()
    assert data["code"] == 0
    assert data["fresh"] is True
    assert "latest" in data and "trends" in data
    assert data["latest"]["air_temperature"]["value"] is not None
    assert data["latest"]["soil_moisture"]["value"] is not None
    assert len(data["trends"]["air_temperature"]) > 0
    assert len(data["hls_streams"]) == 2

    # 冒烟只在临时副本上操作，仓库样例库文件保持不变
    assert hashlib.sha256(SAMPLE_DB.read_bytes()).hexdigest() == before_sha
