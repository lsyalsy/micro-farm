#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成完全合成的脱敏样例数据库 samples/microfarm-sample.db。

特点：
  - 不使用、不读取、不导出任何生产数据库/审计日志/上传文件/凭据；
  - 2 个示例农场、2 个示例节点、13 个传感器、24 小时 5 分钟间隔读数（3757 行）；
  - 少量合成阈值规则、告警、灌溉任务/回执；
  - 唯一登录账号为演示账号 demo / Demo@12345（仅本地演示，上线必须修改/删除）；
  - 不写入审计日志、上传文件、摄像头凭据。

用法：
    python3 scripts/build_sample_db.py
    python3 scripts/build_sample_db.py --output samples/microfarm-sample.db
"""
from __future__ import annotations

import argparse
import math
import random
import re
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import db as dbx  # noqa: E402
import app as app_mod  # noqa: E402

DEMO_USERNAME = "demo"
DEMO_PASSWORD = "Demo@12345"
SAMPLE_MARKER = "本数据库为完全合成脱敏样例数据，不含任何生产数据"

# (sensor_code, measure_type, unit, range_min, range_max, base, amplitude, node_index)
SENSOR_SPECS = [
    ("S-01", "soil_temperature", "℃", 5, 40, 21.5, 2.6, 0),
    ("S-02", "soil_moisture", "%", 0, 100, 52.0, 8.0, 0),
    ("S-03", "soil_ph", "pH", 3, 10, 6.35, 0.25, 0),
    ("S-04", "air_temperature", "℃", -10, 50, 23.0, 3.0, 0),
    ("S-05", "air_humidity", "%", 0, 100, 65.0, 7.0, 0),
    ("S-06", "light", "lux", 0, 100000, 35000.0, 9000.0, 0),
    ("S-07", "wind_speed", "m/s", 0, 30, 3.6, 1.1, 0),
    ("S-08", "wind_direction", "°", 0, 360, 180.0, 35.0, 1),
    ("S-09", "soil_ec", "mg/kg", 0, 500, 105.0, 12.0, 1),
    ("S-10", "soil_n", "mg/kg", 0, 300, 140.0, 18.0, 1),
    ("S-11", "soil_p", "mg/kg", 0, 200, 65.0, 10.0, 1),
    ("S-12", "soil_k", "mg/kg", 0, 300, 155.0, 20.0, 1),
    ("S-13", "rainfall_hourly", "mm/h", 0, 30, 2.1, 1.2, 1),
]

FARMS = [
    ("SAMPLE-A", "示例农场 A", 100.0, 20.0, 8.5, "示例地址 A（合成数据，仅演示）",
     "完全合成的脱敏样例农场 A，仅用于本地演示/归档"),
    ("SAMPLE-B", "示例农场 B", 101.0, 21.0, 6.0, "示例地址 B（合成数据，仅演示）",
     "完全合成的脱敏样例农场 B，仅用于本地演示/归档"),
]
GATEWAYS = [
    ("GW-SAMPLE-A", "SIM-S3-A", "sample-1.2.0", "02:00:00:00:00:0A"),
    ("GW-SAMPLE-B", "SIM-S3-B", "sample-1.2.0", "02:00:00:00:00:0B"),
]
NODES = [
    ("NODE-SAMPLE-01", "sensor", "02:00:00:00:01:01", "示例地块 1（合成）", 91, -52),
    ("NODE-SAMPLE-02", "sensor", "02:00:00:00:01:02", "示例地块 2（合成）", 86, -58),
]


def _round2(value: float) -> float:
    return round(float(value), 2)


def build_database(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    cfg = {
        "DB_BACKEND": "sqlite",
        "DB_PATH": str(db_path),
        "UPLOAD_DIR": str(db_path.parent / "_sample_uploads_unused"),
    }
    dbx.ensure_schema(cfg)
    con = dbx.connect(cfg)
    try:
        app_mod.ensure_feature_tables(con)
        rng = random.Random(20261219)
        end_time = datetime.now().replace(second=0, microsecond=0)
        end_iso = end_time.isoformat(sep=" ")

        # 1) 唯一演示账号：demo / Demo@12345
        user_id = con.insert(
            "INSERT INTO sys_user (username, name, phone, email, password_hash, salt, status, created_at) "
            "VALUES (?,?,?,?,?,?,1,?)",
            (DEMO_USERNAME, "演示账号（仅本地演示）", None, "demo@example.invalid",
             app_mod.hash_password(DEMO_PASSWORD), "sample-demo", end_iso))
        admin_role = con.execute(
            "SELECT role_id FROM sys_role WHERE role_code='ADMIN'").fetchone()
        con.execute("INSERT INTO sys_user_role (user_id, role_id, granted_at) VALUES (?,?,?)",
                    (user_id, admin_role["role_id"], end_iso))

        # 2) 两个示例农场 / 网关 / 节点
        farm_ids = []
        for idx, (code, name, lon, lat, area, address, intro) in enumerate(FARMS, start=1):
            farm_id = con.insert(
                "INSERT INTO farm (farm_code, name, longitude, latitude, area, owner_id, address, intro, "
                "is_public, status, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,1,1,?,?)",
                (code, name, lon, lat, area, user_id, address, intro, end_iso, end_iso))
            farm_ids.append(farm_id)
        gateway_ids = []
        for idx, (sn, model, firmware, mac) in enumerate(GATEWAYS):
            gid = con.insert(
                "INSERT INTO gateway (gateway_sn, model, firmware, ip, mac, status, last_heartbeat, "
                "farm_id, created_at, updated_at) VALUES (?,?,?,NULL,?,1,?,?,?,?)",
                (sn, model, firmware, mac, end_iso, farm_ids[idx], end_iso, end_iso))
            gateway_ids.append(gid)
        node_ids = []
        for idx, (sn, typ, mac, loc, battery, rssi) in enumerate(NODES):
            nid = con.insert(
                "INSERT INTO sensor_node (node_sn, node_type, mac, location, status, battery, rssi, "
                "last_heartbeat, gateway_id, farm_id, created_at, updated_at) "
                "VALUES (?,?,?,?,1,?,?,?,?,?,?,?)",
                (sn, typ, mac, loc, battery, rssi, end_iso, gateway_ids[idx], farm_ids[idx],
                 end_iso, end_iso))
            node_ids.append(nid)

        # 3) 13 个传感器（示例节点 1：S-01..S-07，示例节点 2：S-08..S-13）
        sensor_ids: dict[str, int] = {}
        for code, mtype, unit, rmin, rmax, _base, _amp, node_idx in SENSOR_SPECS:
            sid = con.insert(
                "INSERT INTO sensor (sensor_code, measure_type, unit, range_min, range_max, "
                "calibration_offset, period_min, status, node_id, created_at) VALUES (?,?,?,?,?,0,5,1,?,?)",
                (code, mtype, unit, rmin, rmax, node_ids[node_idx], end_iso))
            sensor_ids[code] = sid

        # 4) 24 小时 5 分钟间隔读数：289 个时间点 × 13 个传感器 = 3757 行
        rows = []
        for i in range(288, -1, -1):
            ts = (end_time - timedelta(minutes=5 * i)).isoformat(sep=" ")
            phase = (288 - i) / 288.0
            for code, _mtype, unit, rmin, rmax, base, amp, node_idx in SENSOR_SPECS:
                cycles = 2.0 if code in ("S-04", "S-05", "S-06") else 1.0
                code_num = int(code.split("-")[1])
                value = base + amp * math.sin(phase * math.pi * 2 * cycles + code_num % 7) \
                    + rng.uniform(-amp * 0.06, amp * 0.06)
                value = min(rmax, max(rmin, value))
                farm_id = farm_ids[node_idx]
                rows.append((
                    f"SAMPLE:{farm_id}:{NODES[node_idx][0]}:{code}:{ts}",
                    sensor_ids[code], node_ids[node_idx], farm_id, ts, _round2(value), unit, 0, 1, end_iso))
        con.executemany(
            "INSERT INTO reading (reading_uid, sensor_id, node_id, farm_id, ts, value, unit, quality, "
            "is_simulated, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)", rows)

        # 5) 合成阈值规则
        threshold_rows = [
            (farm_ids[0], "soil_moisture", 30.0, 70.0, 3, 2),
            (farm_ids[0], "soil_temperature", 10.0, 35.0, 3, 2),
            (farm_ids[0], "air_temperature", 5.0, 40.0, 3, 2),
            (farm_ids[0], "light", 3000.0, 80000.0, 3, 2),
            (farm_ids[0], "soil_ph", 5.5, 7.5, 3, 2),
            (farm_ids[1], "soil_moisture", 35.0, 65.0, 3, 2),
            (farm_ids[1], "soil_ec", 50.0, 200.0, 3, 2),
        ]
        con.executemany(
            "INSERT INTO threshold_rule (farm_id, metric, min_value, max_value, consecutive, "
            "notify_level, enabled, created_at) VALUES (?,?,?,?,?,?,1,?)",
            [(*r, end_iso) for r in threshold_rows])

        # 6) 少量合成告警（含已确认/已关闭状态）
        alarms = [
            (farm_ids[0], node_ids[0], "SOIL_MOISTURE_LOW", 2, 30.0, 28.4, 0,
             "示例合成告警：土壤湿度低于下限（仅演示）",
             (end_time - timedelta(minutes=40)).isoformat(sep=" "), None, None, None),
            (farm_ids[1], node_ids[1], "AIR_TEMPERATURE_HIGH", 3, 38.0, 39.2, 1,
             "示例合成告警：空气温度高于上限（仅演示）",
             (end_time - timedelta(hours=3)).isoformat(sep=" "), user_id,
             (end_time - timedelta(hours=2, minutes=50)).isoformat(sep=" "), None),
            (farm_ids[1], node_ids[1], "SOIL_EC_HIGH", 2, 180.0, 195.0, 2,
             "示例合成告警：土壤 EC 偏高（仅演示）",
             (end_time - timedelta(hours=6)).isoformat(sep=" "), user_id,
             (end_time - timedelta(hours=5, minutes=50)).isoformat(sep=" "),
             (end_time - timedelta(hours=5, minutes=40)).isoformat(sep=" ")),
            (farm_ids[0], node_ids[0], "LIGHT_LOW", 1, 3000.0, 2100.0, 0,
             "示例合成告警：光照偏低（仅演示）",
             (end_time - timedelta(minutes=20)).isoformat(sep=" "), None, None, None),
        ]
        con.executemany(
            "INSERT INTO alarm (farm_id, node_id, alarm_type, level, threshold_value, current_value, "
            "status, message, created_at, acknowledged_by, acknowledged_at, closed_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", alarms)

        # 7) 合成灌溉任务与回执（irrigation_task 同时记录任务状态与设备回执 result）
        tasks = [
            (farm_ids[0], gateway_ids[0], "start", 120, user_id, 1, "sample-nonce-001",
             (end_time - timedelta(hours=5)).isoformat(sep=" "),
             (end_time - timedelta(hours=4, minutes=58)).isoformat(sep=" "),
             "示例回执：灌溉完成（合成数据）",
             (end_time - timedelta(hours=5)).isoformat(sep=" ")),
            (farm_ids[1], gateway_ids[1], "start", 90, user_id, 1, "sample-nonce-002",
             (end_time - timedelta(hours=2)).isoformat(sep=" "),
             (end_time - timedelta(hours=1, minutes=58)).isoformat(sep=" "),
             "示例回执：灌溉完成（合成数据）",
             (end_time - timedelta(hours=2)).isoformat(sep=" ")),
            (farm_ids[0], gateway_ids[0], "stop", 30, user_id, 4, "sample-nonce-003",
             (end_time - timedelta(hours=1)).isoformat(sep=" "),
             (end_time - timedelta(hours=1)).isoformat(sep=" "),
             "示例回执：人工取消（合成数据）",
             (end_time - timedelta(hours=1)).isoformat(sep=" ")),
            (farm_ids[1], gateway_ids[1], "start", 180, user_id, 2, "sample-nonce-004",
             (end_time - timedelta(minutes=10)).isoformat(sep=" "), None,
             "示例回执：设备已启动（合成数据）",
             (end_time - timedelta(minutes=10)).isoformat(sep=" ")),
        ]
        con.executemany(
            "INSERT INTO irrigation_task (farm_id, gateway_id, action, duration_sec, operator_id, "
            "status, nonce, started_at, finished_at, result, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)", tasks)

        # 8) 明确标记样例库（不包含任何真实凭据/生产信息）
        con.execute(
            "INSERT OR REPLACE INTO system_config (config_key, config_value, description, updated_at) "
            "VALUES ('sample.notice', ?, ?, ?)",
            ("synthetic-demo-v1.2.0", SAMPLE_MARKER, end_iso))
        con.commit()
    finally:
        con.close()

    # 清理 WAL/shm，切回单文件 DELETE 日志模式并压缩体积
    raw = sqlite3.connect(str(db_path))
    try:
        raw.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        raw.execute("PRAGMA journal_mode=DELETE")
        raw.execute("VACUUM")
        raw.commit()
    finally:
        raw.close()
    for suffix in ("-wal", "-shm"):
        sidecar = Path(str(db_path) + suffix)
        if sidecar.exists():
            sidecar.unlink()


def _scan_text_values(db_path: Path) -> list[str]:
    values: list[str] = []
    con = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        tables = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()]
        for table in tables:
            for row in con.execute(f'SELECT * FROM "{table}"').fetchall():
                for value in row:
                    if isinstance(value, str):
                        values.append(value)
    finally:
        con.close()
    return values


def validate_database(db_path: Path) -> dict:
    con = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise RuntimeError(f"PRAGMA integrity_check 失败：{integrity}")
        tables = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
            "ORDER BY name").fetchall()]
        counts = {}
        for table in tables:
            counts[table] = int(con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])
        assert counts["farm"] == 2, counts
        assert counts["sensor_node"] == 2, counts
        assert counts["sensor"] == 13, counts
        assert counts["reading"] == 13 * 289, counts
        assert counts["alarm"] >= 3 and counts["threshold_rule"] >= 3 and counts["irrigation_task"] >= 3
        assert counts.get("audit_log", 0) == 0, "样例库不应包含审计日志记录"
        assert counts.get("camera", 0) == 0 and counts.get("video_record", 0) == 0
        assert counts.get("pest_report", 0) == 0, "样例库不应包含上传图片/识别记录"
        users = [r[0] for r in con.execute("SELECT username FROM sys_user").fetchall()]
        assert users == [DEMO_USERNAME], f"样例库只允许演示账号 demo，实际：{users}"
        meta = con.execute(
            "SELECT COUNT(*) AS c, MIN(ts) AS min_ts, MAX(ts) AS max_ts, "
            "COUNT(DISTINCT sensor_id) AS sensors FROM reading").fetchone()
        if meta[0] != 13 * 289 or meta[3] != 13:
            raise RuntimeError(f"读数统计异常：{meta}")
        min_dt = datetime.fromisoformat(meta[1])
        max_dt = datetime.fromisoformat(meta[2])
        if max_dt - min_dt < timedelta(hours=24):
            raise RuntimeError(f"读数时间范围不足 24 小时：{meta[1]} ~ {meta[2]}")
        # 检查所有文本值：不含任何 IP、URL、上传路径、生产域名/真实园区/真实账号
        texts = _scan_text_values(db_path)
        joined = "\n".join(texts)
        if re.search(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", joined):
            raise RuntimeError("样例库文本中发现 IP 样式字符串")
        for forbidden in ("http://", "https://", "uploads/", "upload/", "西南民族大学", "真实"):
            if forbidden in joined:
                raise RuntimeError(f"样例库文本中发现禁止特征：{forbidden}")
        for row in con.execute("SELECT * FROM farm").fetchall():
            if row[2] not in ("示例农场 A", "示例农场 B"):
                raise RuntimeError(f"农场名称不是示例名称：{row[2]}")
        size = db_path.stat().st_size
        if size > 5 * 1024 * 1024:
            raise RuntimeError(f"样例库超过 5 MB：{size} 字节")
        return {
            "size": size,
            "table_count": len(tables),
            "tables": tables,
            "counts": counts,
            "readings": {
                "rows": meta[0], "sensors": meta[3], "min_ts": meta[1], "max_ts": meta[2],
                "hours": round((max_dt - min_dt).total_seconds() / 3600.0, 2),
            },
        }
    finally:
        con.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="生成完全合成的脱敏样例数据库")
    parser.add_argument("--output", default=str(ROOT / "samples" / "microfarm-sample.db"),
                        help="输出路径（默认 samples/microfarm-sample.db）")
    args = parser.parse_args()
    output = Path(args.output)
    tmpdir = Path(tempfile.mkdtemp(prefix="microfarm-sample-"))
    try:
        tmp_db = tmpdir / "microfarm-sample.db"
        build_database(tmp_db)
        info = validate_database(tmp_db)
        output.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(tmp_db, output)
        print(f"[完成] 合成样例库已生成：{output}")
        print(f"[完成] 大小：{info['size']} 字节（{info['size'] / 1024:.1f} KiB）")
        print(f"[完成] 表数量：{info['table_count']}")
        print(f"[完成] 读数：{info['readings']['rows']} 行 / {info['readings']['sensors']} 个传感器 / "
              f"{info['readings']['min_ts']} ~ {info['readings']['max_ts']}（{info['readings']['hours']} 小时）")
        key_counts = {k: info["counts"].get(k, 0) for k in
                      ("sys_user", "farm", "gateway", "sensor_node", "sensor", "reading",
                       "threshold_rule", "alarm", "irrigation_task", "audit_log", "camera")}
        print("[完成] 关键表行数：" + ", ".join(f"{k}={v}" for k, v in key_counts.items()))
        return 0
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
        shutil.rmtree(tmpdir / "_sample_uploads_unused", ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
