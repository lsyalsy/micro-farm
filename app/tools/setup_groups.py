# -*- coding: utf-8 -*-
"""初始化两个数据源分组（幂等，可重复执行）：

- Farm 1 -> Computer微农园：电脑端模拟器按真实协议上报，摄像头走本地视频源
- Farm 2 -> SMU微农园：真实 ESP32 传感器/执行器/摄像头

运行（本地，默认使用 SQLite）：
    cd app
    python tools/setup_groups.py

运行（服务器，指定 SQLite 数据文件）：
    cd /opt/microfarm
    DB_BACKEND=sqlite DB_PATH=/opt/microfarm/data/microfarm.db \
        .venv/bin/python tools/setup_groups.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE_DIR))

import db as dbx  # noqa: E402


def load_config() -> dict:
    return {
        "DB_BACKEND": os.environ.get("DB_BACKEND", dbx.BACKEND_SQLITE),
        "DB_PATH": os.environ.get("DB_PATH", str(BASE_DIR / "microfarm.db")),
        "DB_SERVER": os.environ.get("DB_SERVER", "localhost"),
        "DB_NAME": os.environ.get("DB_NAME", "MicroFarm"),
        "DB_DRIVER": os.environ.get("DB_DRIVER", "ODBC Driver 17 for SQL Server"),
        "DB_TRUSTED_CONNECTION": os.environ.get("DB_TRUSTED_CONNECTION", "yes"),
        "DB_USER": os.environ.get("DB_USER", ""),
        "DB_PASSWORD": os.environ.get("DB_PASSWORD", ""),
    }


COMPUTER_FARM = 1
SMU_FARM_CODE = "F002"
SMU_FARM_NAME = "SMU微农园"
REAL_GATEWAY_SN = "GW-REAL"
REAL_NODE_SN = "N-REAL"
REAL_SENSORS = [
    # sensor_code, measure_type, unit, range_min, range_max, period_min
    ("S-31", "soil_temperature", "℃", 5, 40, 5),
    ("S-32", "soil_moisture", "%", 0, 100, 5),
    ("S-33", "air_temperature", "℃", -10, 50, 5),
    ("S-34", "air_humidity", "%", 0, 100, 5),
    ("S-35", "light", "lux", 0, 100000, 5),
]
COMPUTER_CAMERA_URLS = [
    "http://127.0.0.1:8200/stream",   # 微农园全景（主视频服务）
    "http://127.0.0.1:8201/stream",   # A区种植区（面板分区指派）
    "http://127.0.0.1:8202/stream",   # B区种植区
    "http://127.0.0.1:8203/stream",   # 温室育苗区
]
REAL_CAMERA_LEGACY_URL = "http://127.0.0.1:8100/stream"  # 旧版本机中转地址，仅用于迁移
REAL_CAMERA_RESOLUTION = "ESP32 定时 JPEG"


def ensure_farm2(con: dbx.Connection) -> int:
    row = con.execute("SELECT farm_id FROM farm WHERE farm_code=?", (SMU_FARM_CODE,)).fetchone()
    if row:
        farm_id = row["farm_id"]
        con.execute(
            "UPDATE farm SET name=?, address=?, intro=?, is_public=1, status=1, updated_at=datetime('now','localtime') "
            "WHERE farm_id=?",
            (SMU_FARM_NAME, "西南民族大学实验基地", "SMU 真实传感器 / 执行器 / 摄像头接入", farm_id))
        return farm_id
    owner = con.execute("SELECT user_id FROM sys_user WHERE username='manager'").fetchone()
    owner_id = owner["user_id"] if owner else 1
    farm_id = con.insert(
        "INSERT INTO farm (farm_code, name, longitude, latitude, area, owner_id, address, intro, is_public, status) "
        "VALUES (?,?,?,?,?,?,?,?,1,1)",
        (SMU_FARM_CODE, SMU_FARM_NAME, 104.06, 30.67, 8.0, owner_id,
         "西南民族大学实验基地", "SMU 真实传感器 / 执行器 / 摄像头接入"))
    return farm_id


def ensure_real_gateway_and_node(con: dbx.Connection, farm_id: int) -> int:
    gw = con.execute("SELECT gateway_id FROM gateway WHERE gateway_sn=?", (REAL_GATEWAY_SN,)).fetchone()
    if gw:
        gateway_id = gw["gateway_id"]
        con.execute("UPDATE gateway SET farm_id=? WHERE gateway_id=?", (farm_id, gateway_id))
    else:
        gateway_id = con.insert(
            "INSERT INTO gateway (gateway_sn, model, firmware, ip, mac, status, last_heartbeat, farm_id) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (REAL_GATEWAY_SN, "ESP32-S3", "v1.0", "-", "AA:BB:CC:DD:EF:01", 0, None, farm_id))
    node = con.execute("SELECT node_id FROM sensor_node WHERE node_sn=?", (REAL_NODE_SN,)).fetchone()
    if node:
        node_id = node["node_id"]
        con.execute("UPDATE sensor_node SET gateway_id=?, farm_id=? WHERE node_id=?",
                    (gateway_id, farm_id, node_id))
    else:
        node_id = con.insert(
            "INSERT INTO sensor_node (node_sn, node_type, mac, location, status, battery, rssi, "
            "last_heartbeat, gateway_id, farm_id) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (REAL_NODE_SN, "soil", "AA:BB:CC:DD:EF:11", "SMU实训基地1号垄", 0, 100, -55, None,
             gateway_id, farm_id))
    for code, mtype, unit, rmin, rmax, period in REAL_SENSORS:
        sensor = con.execute("SELECT sensor_id FROM sensor WHERE sensor_code=?", (code,)).fetchone()
        if sensor:
            con.execute(
                "UPDATE sensor SET measure_type=?, unit=?, range_min=?, range_max=?, period_min=?, "
                "node_id=?, status=1 WHERE sensor_code=?",
                (mtype, unit, rmin, rmax, period, node_id, code))
        else:
            con.execute(
                "INSERT INTO sensor (sensor_code, measure_type, unit, range_min, range_max, "
                "calibration_offset, period_min, status, node_id) VALUES (?,?,?,?,?,?,?,1,?)",
                (code, mtype, unit, rmin, rmax, 0, period, node_id))
    return node_id


def copy_threshold_rules(con: dbx.Connection, src_farm: int, dst_farm: int) -> int:
    rules = con.execute(
        "SELECT metric, min_value, max_value, consecutive, notify_level, enabled "
        "FROM threshold_rule WHERE farm_id=?", (src_farm,)).fetchall()
    copied = 0
    for r in rules:
        exists = con.execute(
            "SELECT 1 FROM threshold_rule WHERE farm_id=? AND metric=?", (dst_farm, r["metric"])).fetchone()
        if exists:
            continue
        con.execute(
            "INSERT INTO threshold_rule (farm_id, metric, min_value, max_value, consecutive, notify_level, enabled) "
            "VALUES (?,?,?,?,?,?,?)",
            (dst_farm, r["metric"], r["min_value"], r["max_value"], r["consecutive"],
             r["notify_level"], r["enabled"]))
        copied += 1
    return copied


def ensure_computer_cameras(con: dbx.Connection, farm_id: int) -> None:
    rows = con.execute(
        "SELECT camera_id FROM camera WHERE farm_id=? ORDER BY camera_id LIMIT 4", (farm_id,)).fetchall()
    names = ["微农园全景", "A区种植区", "B区种植区", "温室育苗区"]
    for index, url in enumerate(COMPUTER_CAMERA_URLS):
        if index < len(rows):
            con.execute(
                "UPDATE camera SET ip=?, stream_url=?, resolution=?, status=0 WHERE camera_id=?",
                ("127.0.0.1", url, "本地视频 640×360", rows[index]["camera_id"]))
        else:
            con.execute(
                "INSERT INTO camera (farm_id, name, ip, stream_url, resolution, status) VALUES (?,?,?,?,?,?)",
                (farm_id, names[index % len(names)], "127.0.0.1", url, "本地视频 640×360", 0))


def ensure_real_camera(con: dbx.Connection, farm_id: int) -> None:
    row = con.execute(
        "SELECT camera_id, stream_url FROM camera WHERE farm_id=? AND name='SMU实景摄像头'",
        (farm_id,)).fetchone()
    if row:
        # 仅迁移仍指向旧本机 8100 中转地址的记录，不覆盖已有直传 Token
        if (row["stream_url"] or "").strip() == REAL_CAMERA_LEGACY_URL:
            con.execute(
                "UPDATE camera SET ip='', stream_url='', resolution=?, status=0, source_type='upload' "
                "WHERE camera_id=?", (REAL_CAMERA_RESOLUTION, row["camera_id"]))
    else:
        con.execute(
            "INSERT INTO camera (farm_id, name, ip, stream_url, resolution, status, source_type) "
            "VALUES (?,?,?,?,?,?,?)",
            (farm_id, "SMU实景摄像头", "", "", REAL_CAMERA_RESOLUTION, 0, "upload"))


def main() -> None:
    config = load_config()
    dbx.ensure_schema(config)
    con = dbx.connect(config)
    try:
        # 1) 现有 Farm 1 改名为 Computer微农园
        farm1 = con.execute("SELECT farm_id FROM farm WHERE farm_id=?", (COMPUTER_FARM,)).fetchone()
        if not farm1:
            raise RuntimeError("Farm 1 不存在，请先启动一次应用完成初始化")
        con.execute(
            "UPDATE farm SET name=?, address=?, intro=?, is_public=1, updated_at=datetime('now','localtime') "
            "WHERE farm_id=?",
            ("Computer微农园", "电脑端模拟节点（同一套协议客户端）",
             "Computer 组：电脑端模拟器按真实硬件协议上报，摄像头为本地视频源", COMPUTER_FARM))
        # 2) 新建 Farm 2 = SMU微农园（真实硬件）
        farm2 = ensure_farm2(con)
        ensure_real_gateway_and_node(con, farm2)
        copied = copy_threshold_rules(con, COMPUTER_FARM, farm2)
        # 3) 摄像头：Computer 组 4 路指向本地视频服务，SMU 组 1 路使用 ESP32 定时直传
        ensure_computer_cameras(con, COMPUTER_FARM)
        ensure_real_camera(con, farm2)
        con.commit()
        print(f"[OK] Farm1 -> Computer微农园；Farm2 -> SMU微农园(farm_id={farm2})")
        print(f"[OK] 复制阈值规则 {copied} 条；真实节点 {REAL_NODE_SN} / 传感器 S-31~S-35 已就绪")
        print("[OK] Computer 摄像头 -> http://127.0.0.1:8200~8203/stream（全景 + A/B/温室分区）")
        print("[OK] SMU 摄像头 -> ESP32 定时直传模式（请在管理端重置 Token；实时视频走 VM FFmpeg → RTSP/HLS）")
    finally:
        con.close()


if __name__ == "__main__":
    main()
