# -*- coding: utf-8 -*-
"""大屏补点默认关闭、显式开启演示补点与安全清理脚本回归测试。"""
from __future__ import annotations

import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

APP_DIR = Path(__file__).resolve().parents[1]
ROOT = Path(__file__).resolve().parents[2]
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import db as dbx  # noqa: E402
import app as app_mod  # noqa: E402

CLEANUP = ROOT / "scripts" / "cleanup_screen_backfill.py"


def _cfg(tmp_path: Path, **extra) -> dict:
    cfg = {
        "TESTING": True,
        "SECRET_KEY": "backfill-test-key",
        "DB_BACKEND": "sqlite",
        "DB_PATH": str(tmp_path / "backfill.db"),
        "UPLOAD_DIR": str(tmp_path / "uploads"),
    }
    cfg.update(extra)
    return cfg


def _count(cfg: dict, where: str = "", args=()) -> int:
    con = dbx.connect(cfg)
    try:
        return con.execute(f"SELECT COUNT(*) FROM reading {where}", args).fetchone()[0]
    finally:
        con.close()


def test_default_startup_does_not_backfill_or_write_on_reload_health_dashboard(tmp_path, monkeypatch):
    monkeypatch.delenv("SCREEN_BACKFILL_ENABLED", raising=False)
    cfg = _cfg(tmp_path)
    app_mod.create_app(cfg)
    # 仅空库初始演示种子（25 小时 × 6 个基础传感器 = 150 条），无 screen 补点
    assert _count(cfg) == 150
    con = dbx.connect(cfg)
    try:
        assert con.execute(
            "SELECT COUNT(*) FROM reading r JOIN sensor s ON s.sensor_id=r.sensor_id "
            "WHERE s.sensor_code IN ('S-07','S-08','S-09','S-10','S-11','S-12','S-13')"
        ).fetchone()[0] == 0
        assert con.execute(
            "SELECT COUNT(*) FROM sensor WHERE sensor_code='S-07'").fetchone()[0] == 0
    finally:
        con.close()

    # 再次创建（等价重启/HUP 重载）不增加任何 reading
    app_mod.create_app(cfg)
    assert _count(cfg) == 150

    # 生产场景：数据库已有农园/设备，但 reading 为空或全部过期
    con = dbx.connect(cfg)
    try:
        con.execute("DELETE FROM reading")
        con.execute("UPDATE sensor_node SET last_heartbeat='2000-01-01 00:00:00'")
        con.execute("UPDATE gateway SET last_heartbeat='2000-01-01 00:00:00'")
        con.commit()
    finally:
        con.close()

    client = app_mod.create_app(cfg).test_client()
    res = client.get("/healthz")
    assert res.status_code in (200, 503)
    body = client.get("/api/screen/dashboard?farm_id=1").get_json()
    assert body["fresh"] is False
    assert body["latest"]["air_temperature"]["value"] is None
    assert body["trends"]["air_temperature"] == []
    assert _count(cfg) == 0, "/healthz 或大屏 GET 不应写入补点读数"

    # 过期数据也不会在下次启动/GET 时被补点
    con = dbx.connect(cfg)
    try:
        sensor = con.execute(
            "SELECT sensor_id, node_id, unit FROM sensor WHERE sensor_code='S-04'").fetchone()
        con.execute(
            "INSERT INTO reading (reading_uid, sensor_id, node_id, farm_id, ts, value, unit, quality) "
            "VALUES ('stale-real-reading', ?, ?, 1, '2000-01-01 00:00:00', 20.0, ?, 0)",
            (sensor["sensor_id"], sensor["node_id"], sensor["unit"]))
        con.commit()
    finally:
        con.close()
    client2 = app_mod.create_app(cfg).test_client()
    body2 = client2.get("/api/screen/dashboard?farm_id=1").get_json()
    assert body2["fresh"] is False
    assert _count(cfg) == 1


def test_screen_backfill_enabled_keeps_demo_capability(tmp_path, monkeypatch):
    monkeypatch.setenv("SCREEN_BACKFILL_ENABLED", "1")
    monkeypatch.delenv("SCREEN_BACKFILL_MINUTES", raising=False)
    cfg = _cfg(tmp_path)
    app_mod.create_app(cfg)
    con = dbx.connect(cfg)
    try:
        base = datetime.now().replace(second=0, microsecond=0)
        since = (base - timedelta(minutes=60)).strftime("%Y-%m-%d %H:%M:%S")
        recent_s07 = con.execute(
            "SELECT COUNT(*) FROM reading r JOIN sensor s ON s.sensor_id=r.sensor_id "
            "WHERE s.sensor_code='S-07' AND r.ts >= ?", (since,)).fetchone()[0]
        assert recent_s07 == 61
        assert _count(cfg) > 150 + 61 * 13 - 20
        sensors = {r[0] for r in con.execute("SELECT sensor_code FROM sensor").fetchall()}
        assert {"S-07", "S-08", "S-09", "S-10", "S-11", "S-12", "S-13", "S-14"} <= sensors
    finally:
        con.close()

    # 自定义分钟数仍受 SCREEN_BACKFILL_MINUTES 控制（10 分钟）
    monkeypatch.setenv("SCREEN_BACKFILL_MINUTES", "10")
    cfg2 = _cfg(tmp_path, DB_PATH=str(tmp_path / "backfill10.db"))
    app_mod.create_app(cfg2)
    con2 = dbx.connect(cfg2)
    try:
        base2 = datetime.now().replace(second=0, microsecond=0)
        since2 = (base2 - timedelta(minutes=9)).strftime("%Y-%m-%d %H:%M:%S")
        recent_s07 = con2.execute(
            "SELECT COUNT(*) FROM reading r JOIN sensor s ON s.sensor_id=r.sensor_id "
            "WHERE s.sensor_code='S-07' AND r.ts >= ?", (since2,)).fetchone()[0]
        assert recent_s07 == 10
    finally:
        con2.close()


def _prepare_cleanup_db(tmp_path: Path):
    cfg = _cfg(tmp_path, DB_PATH=str(tmp_path / "cleanup.db"))
    app_mod.create_app(cfg)
    con = dbx.connect(cfg)
    try:
        # 补充 S-07..S-13 传感器（模拟开启过补点后的库）
        for idx, code in enumerate(("S-07", "S-08", "S-09", "S-10", "S-11", "S-12", "S-13"), start=1):
            con.insert(
                "INSERT INTO sensor (sensor_code, measure_type, unit, range_min, range_max, "
                "calibration_offset, period_min, node_id) VALUES (?,?,?,?,?,?,?,?)",
                (code, f"m{idx}", "u", 0, 100, 0, 5, 2 if code in ("S-07", "S-08", "S-13") else 1))
        sensors = {r["sensor_code"]: r for r in con.execute(
            "SELECT sensor_id, sensor_code, node_id, unit FROM sensor").fetchall()}
        base = datetime(2026, 12, 17, 10, 0, 0) - timedelta(minutes=60)
        created_at = "2026-12-19 03:01:16"
        inserted = 0
        for i in range(61):
            ts = (base + timedelta(minutes=i)).strftime("%Y-%m-%d %H:%M:00")
            for code in ("S-01", "S-02", "S-03", "S-04", "S-05", "S-06", "S-07",
                         "S-08", "S-09", "S-10", "S-11", "S-12", "S-13"):
                s = sensors[code]
                con.execute(
                    "INSERT INTO reading (reading_uid, sensor_id, node_id, farm_id, ts, value, unit, "
                    "quality, created_at) VALUES (?,?,?,?,?,?,?,0,?)",
                    (f"N-01:{code}:{ts}", s["sensor_id"], s["node_id"], 1, ts, 20.0, s["unit"], created_at))
                inserted += 1
        assert inserted == 793
        # 真实读数 1：相同 reading_uid 形状但更早 created_at（如初始种子/其他时间）
        s1 = sensors["S-01"]
        con.execute(
            "INSERT INTO reading (reading_uid, sensor_id, node_id, farm_id, ts, value, unit, quality, created_at) "
            "VALUES ('N-01:S-01:2026-12-18 00:00:00', ?, ?, 1, '2026-12-18 00:00:00', 21.0, ?, 0, "
            "'2026-12-18 00:00:00')", (s1["sensor_id"], s1["node_id"], s1["unit"]))
        # 真实读数 2：同 created_at 但非补点 reading_uid
        s2 = sensors["S-02"]
        con.execute(
            "INSERT INTO reading (reading_uid, sensor_id, node_id, farm_id, ts, value, unit, quality, created_at) "
            "VALUES ('device:S-02:2026-12-19 03:01:00', ?, ?, 1, '2026-12-19 03:01:00', 48.0, ?, 0, "
            "'2026-12-19 03:01:16')", (s2["sensor_id"], s2["node_id"], s2["unit"]))
        # 真实读数 3：同 created_at 但 quality=1，不是补点
        con.execute(
            "INSERT INTO reading (reading_uid, sensor_id, node_id, farm_id, ts, value, unit, quality, created_at) "
            "VALUES ('N-01:S-02:2026-12-19 03:01:00', ?, ?, 1, '2026-12-19 03:01:00', 49.0, ?, 1, "
            "'2026-12-19 03:01:16')", (s2["sensor_id"], s2["node_id"], s2["unit"]))
        con.commit()
        return cfg["DB_PATH"], len(con.execute("SELECT reading_id FROM reading").fetchall()) - inserted, inserted
    finally:
        con.close()


def _run_cleanup(*args):
    return subprocess.run([sys.executable, str(CLEANUP), *args],
                          cwd=str(ROOT), capture_output=True, text=True, timeout=30)


def test_cleanup_script_dry_run_apply_and_source_behavior(tmp_path):
    db_path, real_count, backfill_count = _prepare_cleanup_db(tmp_path)
    total_before = _count({"DB_BACKEND": "sqlite", "DB_PATH": db_path})
    assert backfill_count == 793 and total_before == real_count + 793

    # 无 source 字段时 --source 必须明确报错，不删任何行
    res_source = _run_cleanup("--db", db_path, "--source", "screen_backfill", "--apply")
    assert res_source.returncode == 2
    assert "source" in res_source.stderr
    assert _count({"DB_BACKEND": "sqlite", "DB_PATH": db_path}) == total_before

    # --apply 未给精确选择条件应拒绝
    res_no_filter = _run_cleanup("--db", db_path, "--apply")
    assert res_no_filter.returncode == 2
    assert _count({"DB_BACKEND": "sqlite", "DB_PATH": db_path}) == total_before

    # dry-run：打印 793、时间范围、reading_uid 范围，不删除
    res_dry = _run_cleanup("--db", db_path, "--created-at", "2026-12-19 03:01:16")
    assert res_dry.returncode == 0, res_dry.stderr
    out = res_dry.stdout
    assert "将删除行数：793" in out
    assert "2026-12-17 09:00:00 ~ 2026-12-17 10:00:00" in out
    assert "N-01:S-01:2026-12-17 09:00:00 ~ N-01:S-13:2026-12-17 10:00:00" in out
    assert "dry-run" in out
    assert _count({"DB_BACKEND": "sqlite", "DB_PATH": db_path}) == total_before

    # apply：只删 793 条补点，真实读数全部保留
    res_apply = _run_cleanup("--db", db_path, "--created-at", "2026-12-19 03:01:16", "--apply")
    assert res_apply.returncode == 0, res_apply.stderr
    assert "已删除 793 行" in res_apply.stdout
    assert _count({"DB_BACKEND": "sqlite", "DB_PATH": db_path}) == real_count
    con = dbx.connect({"DB_BACKEND": "sqlite", "DB_PATH": db_path})
    try:
        uids = {r[0] for r in con.execute("SELECT reading_uid FROM reading").fetchall()}
        assert "N-01:S-01:2026-12-18 00:00:00" in uids
        assert "device:S-02:2026-12-19 03:01:00" in uids
        assert "N-01:S-02:2026-12-19 03:01:00" in uids  # quality=1 保留
        assert not any(uid.startswith("N-01:S-13:") for uid in uids)
    finally:
        con.close()


def test_cleanup_script_source_filter_when_column_exists(tmp_path):
    db_path, real_count, backfill_count = _prepare_cleanup_db(tmp_path)
    con = dbx.connect({"DB_BACKEND": "sqlite", "DB_PATH": db_path})
    try:
        con.execute("ALTER TABLE reading ADD COLUMN source TEXT")
        con.execute(
            "UPDATE reading SET source='screen_backfill' "
            "WHERE created_at='2026-12-19 03:01:16' AND reading_uid LIKE 'N-01:S-%' AND quality=0")
        con.execute("UPDATE reading SET source='device' WHERE source IS NULL")
        con.commit()
    finally:
        con.close()
    total_before = _count({"DB_BACKEND": "sqlite", "DB_PATH": db_path})
    assert total_before == real_count + backfill_count
    res_dry = _run_cleanup("--db", db_path, "--source", "screen_backfill")
    assert res_dry.returncode == 0, res_dry.stderr
    assert "将删除行数：793" in res_dry.stdout
    assert _count({"DB_BACKEND": "sqlite", "DB_PATH": db_path}) == total_before
    res_apply = _run_cleanup("--db", db_path, "--source", "screen_backfill", "--apply")
    assert res_apply.returncode == 0, res_apply.stderr
    assert _count({"DB_BACKEND": "sqlite", "DB_PATH": db_path}) == real_count
