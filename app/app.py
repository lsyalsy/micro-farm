# -*- coding: utf-8 -*-
"""微农云智——微农园智慧农业管理平台（课程原型）

运行：
    pip install -r requirements.txt
    python app.py
浏览器访问 http://127.0.0.1:5001
如需改端口：python app.py 5002  或  set PORT=5002 && python app.py

说明：本原型依据《系统设计说明书》V1.0 实现，使用 Flask + SQL Server，
覆盖登录/RBAC、园区、设备、采集、看板、告警、灌溉控制、病虫害识别和审计。
"""
from __future__ import annotations

import csv
import hashlib
import hmac
import io
import ipaddress
import math
import os
import random
import secrets
import socket
import sqlite3
import tempfile
import json
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
from functools import wraps
from pathlib import Path
from urllib.parse import urlparse, urlunparse

from flask import (Flask, Response, current_app, g, jsonify, redirect, render_template,
                   request, send_file, send_from_directory, session, stream_with_context,
                   url_for)
from flask.json.provider import DefaultJSONProvider
from werkzeug.exceptions import HTTPException
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

import db as dbx
from camera_live import broker as camera_broker

BASE_DIR = Path(__file__).resolve().parent
UPLOAD_DIR = BASE_DIR / "uploads"

# 大屏实时数据新鲜度阈值（秒）：超过该时间没有新遥测，大屏按“暂无数据”展示，而不是继续显示旧值
DATA_FRESH_SECONDS = int(os.environ.get("DATA_FRESH_SECONDS", "180") or 180)


def fresh_cutoff(seconds: int | None = None) -> str:
    return (datetime.now() - timedelta(seconds=seconds or DATA_FRESH_SECONDS)).strftime("%Y-%m-%d %H:%M:%S")


HLS_PATH_CHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")


def _normalize_hls_path(raw) -> str | None:
    text = str(raw or "").strip().strip("/")
    parts = text.split("/") if text else []
    if not parts or any(not part or any(ch not in HLS_PATH_CHARS for ch in part) for part in parts):
        return None
    return "/".join(parts)


def _hls_stream_entry(label, raw_path) -> dict | None:
    path = _normalize_hls_path(raw_path)
    if not path:
        return None
    label = str(label or "").strip()[:24] or "直播"
    return {
        "label": label,
        "path": path,
        "url": f"/hls/{path}/index.m3u8",
        "type": "application/vnd.apple.mpegurl",
    }


def screen_hls_llhls_enabled(config: dict) -> bool:
    raw = (config or {}).get("SCREEN_HLS_LLHLS", True)
    if isinstance(raw, bool):
        return raw
    return str(raw).strip().lower() not in ("0", "false", "no", "off", "")


def screen_hls_streams(config: dict) -> list[dict]:
    """大屏 HLS 多路配置（默认 USB:cam/cam1、指派:cam/cam2）。

    环境变量优先级：
      - SCREEN_HLS_STREAMS：完整覆盖，逗号分隔，元素可写 `标签=路径` 或 `路径`；
        设为空字符串表示不展示 HLS 卡片。
      - 否则使用 USB/指派两路：SCREEN_HLS_USB_PATH（默认 cam/cam1）、
        SCREEN_HLS_HUB_PATH（默认 cam/cam2；设为空可关闭第二路）。
      - 旧变量 SCREEN_HLS_PATH：未同时配置 USB/HUB 时按单路兼容模式只返回这一路。
    """
    cfg = config or {}
    entries: list[dict] = []
    streams_present = "SCREEN_HLS_STREAMS" in cfg and cfg.get("SCREEN_HLS_STREAMS") is not None
    streams_raw = str(cfg.get("SCREEN_HLS_STREAMS") or "").strip()
    if streams_present:
        for part in streams_raw.split(","):
            item = part.strip()
            if not item:
                continue
            if "=" in item:
                label, raw_path = item.split("=", 1)
            else:
                label, raw_path = "直播", item
            entry = _hls_stream_entry(label, raw_path)
            if entry:
                entries.append(entry)
    else:
        usb_raw = cfg.get("SCREEN_HLS_USB_PATH")
        legacy_raw = cfg.get("SCREEN_HLS_PATH")
        hub_present = "SCREEN_HLS_HUB_PATH" in cfg and cfg.get("SCREEN_HLS_HUB_PATH") is not None
        hub_raw = cfg.get("SCREEN_HLS_HUB_PATH")
        usb_explicit = bool(str(usb_raw or "").strip())
        # 显式设置 SCREEN_HLS_PATH（含空字符串）视为旧版单路配置：只展示这一路，
        # 从而保留旧部署“只配一路/禁用卡片”的兼容语义。
        legacy_present = "SCREEN_HLS_PATH" in cfg and legacy_raw is not None
        primary_raw = usb_raw if usb_explicit else (legacy_raw if legacy_present else "cam/cam1")
        single_legacy = legacy_present and not usb_explicit and not hub_present
        secondary_raw = "" if single_legacy else (hub_raw if hub_present else "cam/cam2")
        primary = _hls_stream_entry("USB", primary_raw)
        if primary:
            entries.append(primary)
        secondary = _hls_stream_entry("指派", secondary_raw)
        if secondary:
            entries.append(secondary)
    deduped: list[dict] = []
    seen: set[str] = set()
    for entry in entries:
        if entry["path"] in seen:
            continue
        seen.add(entry["path"])
        deduped.append(entry)
    return deduped


def screen_hls_payload(config: dict) -> dict:
    """兼容旧前端的单路 HLS 配置（取多路中的第一路），URL 始终走同源 /hls/。"""
    streams = screen_hls_streams(config)
    if not streams:
        return {"enabled": False, "path": None, "url": None,
                "type": "application/vnd.apple.mpegurl"}
    first = streams[0]
    return {
        "enabled": True,
        "path": first["path"],
        "url": first["url"],
        "type": first["type"],
    }


class MicroFarmJSONProvider(DefaultJSONProvider):
    """把 SQL Server 返回的 datetime 序列化为前端熟悉的字符串格式。"""

    @staticmethod
    def default(value):
        if isinstance(value, datetime):
            return value.strftime("%Y-%m-%d %H:%M:%S")
        if isinstance(value, date):
            return value.isoformat()
        return DefaultJSONProvider.default(value)


def parse_dt(value) -> datetime:
    """兼容 SQL Server datetime 与旧 SQLite 字符串。"""
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(value)


class CameraStreamLimiter:
    """非阻塞视频流名额，避免多路长连接耗尽 Gunicorn 工作线程。"""

    def __init__(self, max_total: int, max_per_camera: int):
        self.max_total = max(1, max_total)
        self.max_per_camera = max(1, max_per_camera)
        self._lock = threading.Lock()
        self._active = 0
        self._lease_seq = 0
        self._leases: dict[int, int] = {}
        self._by_camera: dict[int, int] = {}

    def acquire(self, camera_id: int) -> int | None:
        with self._lock:
            used = self._by_camera.get(camera_id, 0)
            if self._active >= self.max_total or used >= self.max_per_camera:
                return None
            self._active += 1
            self._lease_seq += 1
            self._leases[self._lease_seq] = camera_id
            self._by_camera[camera_id] = used + 1
            return self._lease_seq

    def release(self, lease: int) -> None:
        with self._lock:
            camera_id = self._leases.pop(lease, None)
            if camera_id is None:
                return
            used = self._by_camera.get(camera_id, 0)
            self._active = max(0, self._active - 1)
            if used <= 1:
                self._by_camera.pop(camera_id, None)
            else:
                self._by_camera[camera_id] = used - 1

    @property
    def active(self) -> int:
        with self._lock:
            return self._active


ROLE_PERMISSIONS = {
    "ADMIN": {"*"},
    "MANAGER": {"farm:view", "farm:edit", "device:view", "device:edit",
                "data:view", "data:export", "alarm:ack", "irrigation:control",
                "video:view", "pest:analyze"},
    "GROWER": {"farm:view", "device:view", "data:view", "alarm:ack",
               "irrigation:control", "video:view", "pest:analyze"},
    "VIEWER": {"farm:view", "data:view"},
}

SCREEN_METRICS = {
    "air_temperature": ("空气温度", "℃"),
    "air_humidity": ("空气湿度", "%"),
    "soil_temperature": ("土壤温度", "℃"),
    "soil_moisture": ("土壤湿度", "%"),
    "light": ("光照强度", "lux"),
    "wind_speed": ("风速", "m/s"),
    "wind_direction": ("风向", "°"),
    "soil_ph": ("土壤 pH", "pH"),
    "soil_ec": ("土壤 EC", "mg/kg"),
    "soil_n": ("土壤氮", "mg/kg"),
    "soil_p": ("土壤磷", "mg/kg"),
    "soil_k": ("土壤钾", "mg/kg"),
    "rainfall": ("降雨量", "mm"),
    "water_level": ("水箱液位", "%"),
}


def now_iso() -> str:
    return datetime.now().replace(microsecond=0).isoformat(sep=" ")


def hash_password(password: str) -> str:
    """口令统一使用 PBKDF2-SHA256 加盐哈希（与答辩/汇报文档口径一致）。"""
    return generate_password_hash(password, method="pbkdf2:sha256")


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return bool(default)
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _screen_backfill_enabled(config: dict | None = None) -> bool:
    """大屏补点开关：默认关闭，仅显式设置 SCREEN_BACKFILL_ENABLED=1 时开启（演示用）。"""
    cfg = config or {}
    if "SCREEN_BACKFILL_ENABLED" in cfg and cfg.get("SCREEN_BACKFILL_ENABLED") is not None:
        raw = cfg.get("SCREEN_BACKFILL_ENABLED")
    else:
        raw = os.environ.get("SCREEN_BACKFILL_ENABLED", "0")
    if isinstance(raw, bool):
        return raw
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def _screen_backfill_minutes(config: dict | None = None) -> int:
    cfg = config or {}
    raw = cfg.get("SCREEN_BACKFILL_MINUTES") if "SCREEN_BACKFILL_MINUTES" in cfg else os.environ.get("SCREEN_BACKFILL_MINUTES", "61")
    try:
        minutes = int(raw if raw not in (None, "") else 61)
    except (TypeError, ValueError):
        minutes = 61
    return max(1, min(minutes, 24 * 60))


def _load_or_create_secret_key(app: Flask) -> str:
    """SECRET_KEY 未配置时持久化到实例目录，保证重启后会话不失效。"""
    override = app.config.get("SECRET_KEY_FILE")
    key_path = Path(override) if override else Path(app.instance_path) / "secret_key"
    key_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if key_path.is_file():
            existing = key_path.read_text(encoding="utf-8").strip()
            if existing:
                try:
                    os.chmod(key_path, 0o600)
                except OSError:
                    pass
                return existing
    except OSError:
        pass
    key = secrets.token_hex(32)
    try:
        fd = os.open(str(key_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        try:
            existing = key_path.read_text(encoding="utf-8").strip()
            if existing:
                return existing
        except OSError:
            pass
        fd = os.open(str(key_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(key)
    try:
        os.chmod(key_path, 0o600)
    except OSError:
        pass
    return key


HTTP_ERROR_MESSAGES = {
    400: (40001, "请求参数错误"),
    401: (40101, "未登录或登录已过期"),
    403: (40301, "无权限访问"),
    404: (40401, "请求的资源不存在"),
    405: (40501, "请求方法不允许"),
    409: (40901, "请求冲突"),
    413: (41301, "请求体超过大小限制"),
    415: (41501, "不支持的媒体类型"),
    429: (42901, "请求过于频繁"),
}


def create_app(config: dict | None = None) -> Flask:
    app = Flask(__name__)
    app.config.from_mapping(
        SECRET_KEY=os.environ.get("SECRET_KEY") or None,
        DB_SERVER=os.environ.get("DB_SERVER", "localhost"),
        DB_NAME=os.environ.get("DB_NAME", "MicroFarm"),
        DB_DRIVER=os.environ.get("DB_DRIVER", "ODBC Driver 17 for SQL Server"),
        DB_TRUSTED_CONNECTION=os.environ.get("DB_TRUSTED_CONNECTION", "yes"),
        DB_USER=os.environ.get("DB_USER", ""),
        DB_PASSWORD=os.environ.get("DB_PASSWORD", ""),
        DB_BACKEND=os.environ.get("DB_BACKEND", "sqlite"),
        DB_PATH=os.environ.get("DB_PATH", str(BASE_DIR / "microfarm.db")),
        UPLOAD_DIR=str(UPLOAD_DIR),
        JSON_AS_ASCII=False,
        MAX_CONTENT_LENGTH=int(os.environ.get("MAX_CONTENT_LENGTH", str(16 * 1024 * 1024))),
        SESSION_COOKIE_NAME=os.environ.get("SESSION_COOKIE_NAME", "microfarm_session"),
        SESSION_COOKIE_HTTPONLY=_env_bool("SESSION_COOKIE_HTTPONLY", True),
        SESSION_COOKIE_SECURE=_env_bool("SESSION_COOKIE_SECURE", False),
        SESSION_COOKIE_SAMESITE=os.environ.get("SESSION_COOKIE_SAMESITE", "Lax"),
        CAMERA_STREAM_URL=os.environ.get("CAMERA_STREAM_URL", "http://192.168.43.10/stream"),
        CAMERA_PROBE_TIMEOUT=0.8,
        CAMERA_FRAME_MAX_BYTES=int(os.environ.get("CAMERA_FRAME_MAX_BYTES", str(2 * 1024 * 1024))),
        CAMERA_UPLOAD_FRESH_SECONDS=int(os.environ.get("CAMERA_UPLOAD_FRESH_SECONDS", "45")),
        CAMERA_PROBE_CACHE_SECONDS=float(os.environ.get("CAMERA_PROBE_CACHE_SECONDS", "5")),
        CAMERA_PROBE_COOLDOWN_SECONDS=float(os.environ.get("CAMERA_PROBE_COOLDOWN_SECONDS", "15")),
        CAMERA_STREAM_MAX_TOTAL=int(os.environ.get("CAMERA_STREAM_MAX_TOTAL", "16")),
        CAMERA_STREAM_MAX_PER_CAMERA=int(os.environ.get("CAMERA_STREAM_MAX_PER_CAMERA", "4")),
        CAMERA_SNAPSHOT_MAX_FAILURES=int(os.environ.get("CAMERA_SNAPSHOT_MAX_FAILURES", "1")),
        CAMERA_BLOCK_PRIVATE_NETWORKS=_env_bool("CAMERA_BLOCK_PRIVATE_NETWORKS", False),
        SCREEN_HLS_PATH=os.environ.get("SCREEN_HLS_PATH"),
        SCREEN_HLS_USB_PATH=os.environ.get("SCREEN_HLS_USB_PATH", ""),
        SCREEN_HLS_HUB_PATH=os.environ.get("SCREEN_HLS_HUB_PATH"),
        SCREEN_HLS_STREAMS=os.environ.get("SCREEN_HLS_STREAMS"),
        SCREEN_HLS_LLHLS=os.environ.get("SCREEN_HLS_LLHLS", "1"),
        SCREEN_BACKFILL_ENABLED=_env_bool("SCREEN_BACKFILL_ENABLED", False),
        SCREEN_BACKFILL_MINUTES=int(os.environ.get("SCREEN_BACKFILL_MINUTES", "61") or 61),
        DEVICE_API_TOKEN=os.environ.get("DEVICE_API_TOKEN", ""),
        PERMANENT_SESSION_LIFETIME=timedelta(hours=2),
    )
    if config:
        app.config.update(config)
    if not app.config.get("SECRET_KEY"):
        app.config["SECRET_KEY"] = _load_or_create_secret_key(app)
    app.json = MicroFarmJSONProvider(app)
    app.camera_stream_limiter = CameraStreamLimiter(
        app.config["CAMERA_STREAM_MAX_TOTAL"],
        app.config["CAMERA_STREAM_MAX_PER_CAMERA"],
    )

    def static_url(filename: str) -> str:
        """静态资源 URL 附带文件修改时间，避免浏览器缓存旧版 JS/CSS。"""
        path = Path(app.static_folder) / filename
        try:
            version = int(path.stat().st_mtime)
        except OSError:
            version = 0
        return url_for("static", filename=filename, v=version)

    app.jinja_env.globals["static_url"] = static_url

    @app.after_request
    def set_response_headers(resp):
        if request.path.startswith("/api/"):
            resp.headers.setdefault("Cache-Control", "no-store")
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        return resp

    @app.errorhandler(HTTPException)
    def handle_http_error(exc):
        status = int(exc.code or 500)
        code, message = HTTP_ERROR_MESSAGES.get(status, (50001, "服务器内部错误" if status >= 500 else "请求失败"))
        return fail(code, message, status)

    @app.errorhandler(Exception)
    def handle_unexpected_error(exc):
        if isinstance(exc, HTTPException):
            return handle_http_error(exc)
        app.logger.exception("Unhandled exception on %s %s", request.method, request.path)
        return fail(50001, "服务器内部错误", 500)

    Path(app.config["UPLOAD_DIR"]).mkdir(parents=True, exist_ok=True)
    init_db(app.config, app.config["CAMERA_STREAM_URL"])
    register_routes(app)
    _start_snapshot_thread(app)
    return app


# ------------------------------------------------------------------ 数据库
def get_db() -> dbx.Connection:
    if "db" not in g:
        cfg = getattr(getattr(g, "app", None), "config", None) or current_app.config
        g.db = dbx.connect(cfg)
    return g.db


def query(sql: str, args=()) -> list[dbx.Row]:
    return get_db().execute(sql, args).fetchall()


def query_one(sql: str, args=()) -> dbx.Row | None:
    return get_db().execute(sql, args).fetchone()


def execute(sql: str, args=()) -> int:
    db = get_db()
    if sql.lstrip().upper().startswith("INSERT"):
        new_id = db.insert(sql, args)
    else:
        db.execute(sql, args)
        new_id = 0
    db.commit()
    return new_id


def ensure_screen_data(con: dbx.Connection, minutes: int = 61) -> None:
    """演示用大屏补点（仅显式开启 SCREEN_BACKFILL_ENABLED=1 时调用）。

    minutes 默认 61（当前分钟 + 前 60 个整分钟），每个时间点 13 个传感器，共 793 条读数。
    """
    extra_sensors = [
        ("S-07", "wind_speed", "m/s", 0, 20, 0, 5, 2),
        ("S-08", "wind_direction", "°", 0, 360, 0, 5, 2),
        ("S-09", "soil_ec", "mg/kg", 0, 200, 0, 10, 1),
        ("S-10", "soil_n", "mg/kg", 0, 60, 0, 10, 1),
        ("S-11", "soil_p", "mg/kg", 0, 220, 0, 10, 1),
        ("S-12", "soil_k", "mg/kg", 0, 6, 0, 10, 1),
        ("S-13", "rainfall", "mm", 0, 80, 0, 5, 2),
        ("S-14", "rainfall_hourly", "mm", 0, 80, 0, 60, 2),
    ]
    for code, mtype, unit, rmin, rmax, offset, period, node_id in extra_sensors:
        con.execute(
            "INSERT INTO sensor (sensor_code, measure_type, unit, range_min, range_max, "
            "calibration_offset, period_min, node_id) "
            "SELECT ?,?,?,?,?,?,?,? WHERE NOT EXISTS (SELECT 1 FROM sensor WHERE sensor_code=?)",
            (code, mtype, unit, rmin, rmax, offset, period, node_id, code),
        )
    sensors = {row["sensor_code"]: row for row in con.execute(
        "SELECT sensor_id, sensor_code, node_id, unit FROM sensor").fetchall()}

    def recent_minutes() -> int:
        row = con.execute(
            "SELECT COUNT(*) FROM reading r JOIN sensor s ON s.sensor_id=r.sensor_id "
            "WHERE s.sensor_code='S-07' "
            "AND r.ts >= datetime('now','localtime','-10 minutes')").fetchone()
        return row[0]

    if recent_minutes() == 0:
        ranges = {
            "S-01": (19.0, 22.5), "S-02": (42.0, 50.0), "S-03": (5.1, 5.6),
            "S-04": (18.0, 23.0), "S-05": (58.0, 72.0), "S-06": (28000, 42000),
            "S-07": (3.2, 5.6), "S-08": (120, 180), "S-09": (90, 120),
            "S-10": (22, 30), "S-11": (130, 160), "S-12": (1.4, 2.2),
            "S-13": (10, 28),
        }
        base = datetime.now().replace(second=0, microsecond=0)
        span = max(1, int(minutes))
        for i in range(span - 1, -1, -1):
            ts = (base - timedelta(minutes=i)).isoformat(sep=" ")
            phase = (span - 1 - i) / float(max(1, span - 1))
            for code, (low, high) in ranges.items():
                sensor = sensors.get(code)
                if not sensor:
                    continue
                mid = (low + high) / 2
                amp = (high - low) / 2
                if code in ("S-10", "S-11", "S-12"):
                    value = mid + math.sin(phase * math.pi * 2) * amp * 0.25 + random.uniform(-0.2, 0.2)
                elif code == "S-08":
                    value = mid + math.sin(phase * math.pi * 1.5) * amp * 0.5 + random.uniform(-3, 3)
                else:
                    value = mid + math.sin(phase * math.pi * 1.2) * amp * 0.65 + random.uniform(-amp * 0.08, amp * 0.08)
                uid = f"N-01:{code}:{ts}"
                con.execute(
                    "INSERT INTO reading (reading_uid, sensor_id, node_id, farm_id, ts, value, unit, quality) "
                    "SELECT ?,?,?,?,?,?,?,0 WHERE NOT EXISTS (SELECT 1 FROM reading WHERE reading_uid=?)",
                    (uid, sensor["sensor_id"], sensor["node_id"], 1, ts,
                     round(value, 2), sensor["unit"], uid),
                )

    rain_row = con.execute(
        "SELECT COUNT(*) FROM reading r JOIN sensor s ON s.sensor_id=r.sensor_id "
        "WHERE s.measure_type='rainfall_hourly'").fetchone()
    if rain_row[0] == 0:
        sensor = sensors.get("S-14")
        rain = [3.2, 4.8, 6.1, 8.4, 12.6, 18.2, 24.5, 31.6, 28.4, 22.7, 18.5, 15.2,
                12.8, 10.4, 9.1, 7.6, 6.2, 5.4, 4.8, 4.1, 3.6, 3.1, 2.8, 2.2]
        scale = 267.4 / sum(rain)
        base = datetime.now().replace(minute=0, second=0, microsecond=0)
        for i, v in enumerate(rain):
            ts = (base - timedelta(hours=23 - i)).isoformat(sep=" ")
            uid = f"N-01:S-14:{ts}"
            con.execute(
                "INSERT INTO reading (reading_uid, sensor_id, node_id, farm_id, ts, value, unit, quality) "
                "SELECT ?,?,?,?,?,?,?,0 WHERE NOT EXISTS (SELECT 1 FROM reading WHERE reading_uid=?)",
                (uid, sensor["sensor_id"], sensor["node_id"], 1, ts,
                 round(v * scale, 2), sensor["unit"], uid),
            )

    # 扩展传感器（风速/风向/EC/NPK/降雨）补齐 24 小时小时级历史，保证所有图表都有趋势
    extra_codes = ("S-07", "S-08", "S-09", "S-10", "S-11", "S-12", "S-13")
    placeholders = ",".join("?" * len(extra_codes))
    covered_hours = con.execute(
        f"SELECT COUNT(DISTINCT substr(r.ts,1,13)) FROM reading r "
        f"JOIN sensor s ON s.sensor_id=r.sensor_id "
        f"WHERE s.sensor_code IN ({placeholders}) "
        f"AND r.ts >= datetime('now','localtime','-24 hours')",
        extra_codes).fetchone()[0]
    if covered_hours < 20:
        hist_ranges = {
            "S-07": (3.2, 5.6), "S-08": (120, 180), "S-09": (90, 120),
            "S-10": (22, 30), "S-11": (130, 160), "S-12": (1.4, 2.2), "S-13": (10, 28),
        }
        hist_base = datetime.now().replace(minute=0, second=0, microsecond=0)
        for i in range(23, -1, -1):
            ts = (hist_base - timedelta(hours=i)).isoformat(sep=" ")
            phase = (23 - i) / 23.0
            for code, (low, high) in hist_ranges.items():
                sensor = sensors.get(code)
                if not sensor:
                    continue
                mid, amp = (low + high) / 2, (high - low) / 2
                if code in ("S-10", "S-11", "S-12"):
                    value = mid + math.sin(phase * math.pi * 2) * amp * 0.25 + random.uniform(-0.2, 0.2)
                elif code == "S-08":
                    value = mid + math.sin(phase * math.pi * 1.5) * amp * 0.5 + random.uniform(-3, 3)
                else:
                    value = mid + math.sin(phase * math.pi * 1.2) * amp * 0.55 + random.uniform(-amp * 0.08, amp * 0.08)
                uid = f"N-01:{code}:{ts}"
                con.execute(
                    "INSERT INTO reading (reading_uid, sensor_id, node_id, farm_id, ts, value, unit, quality) "
                    "SELECT ?,?,?,?,?,?,?,0 WHERE NOT EXISTS (SELECT 1 FROM reading WHERE reading_uid=?)",
                    (uid, sensor["sensor_id"], sensor["node_id"], 1, ts,
                     round(value, 2), sensor["unit"], uid),
                )


def ensure_camera_data(con: dbx.Connection, default_stream_url: str) -> None:
    """初始化 4 路摄像头。第一路为真实 ESP32-S3 图传，其余为预留位。"""
    if con.execute("SELECT COUNT(*) FROM camera").fetchone()[0] > 0:
        return
    ip = urlparse(default_stream_url).hostname or ""
    cameras = [
        (1, "微农园全景", ip, default_stream_url, "QVGA 320×240", 0),
        (1, "A区种植区", "", "", "未接入", 2),
        (1, "B区种植区", "", "", "未接入", 2),
        (1, "温室育苗区", "", "", "未接入", 2),
    ]
    for farm_id, name, cam_ip, url, resolution, status in cameras:
        con.execute(
            "INSERT INTO camera (farm_id, name, ip, stream_url, resolution, status) VALUES (?,?,?,?,?,?)",
            (farm_id, name, cam_ip, url, resolution, status),
        )


def normalize_camera_urls(con: dbx.Connection) -> None:
    """把历史遗留的裸 IP 地址补全为 http://IP:81/stream。"""
    rows = con.execute(
        "SELECT camera_id, stream_url FROM camera "
        "WHERE stream_url IS NOT NULL AND stream_url <> ''").fetchall()
    for row in rows:
        try:
            normalized = normalize_stream_url(row["stream_url"])
        except ValueError:
            continue
        if normalized != row["stream_url"]:
            con.execute("UPDATE camera SET stream_url=?, ip=? WHERE camera_id=?",
                        (normalized, urlparse(normalized).hostname or "", row["camera_id"]))


CAMERA_METADATA_HOSTNAMES = {
    "metadata", "metadata.google.internal", "metadata.azure.com",
    "instance-data", "instance-data.ec2.internal",
}
CAMERA_METADATA_IPS = {
    ipaddress.ip_address("100.100.100.200"),  # 阿里云元数据
    ipaddress.ip_address("fd00:ec2::254"),     # AWS IPv6 元数据
    ipaddress.ip_address("fe80::a9fe:a9fe"),   # AWS IPv6 元数据备用
}


def _camera_block_private_networks(explicit: bool | None = None) -> bool:
    if explicit is not None:
        return bool(explicit)
    try:
        return bool(current_app.config.get("CAMERA_BLOCK_PRIVATE_NETWORKS", False))
    except RuntimeError:
        return _env_bool("CAMERA_BLOCK_PRIVATE_NETWORKS", False)


def _normalize_ip(ip):
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def _is_metadata_ip(ip) -> bool:
    ip = _normalize_ip(ip)
    return bool(ip.is_link_local or ip in CAMERA_METADATA_IPS)


def _is_blocked_private_ip(ip) -> bool:
    ip = _normalize_ip(ip)
    return bool(ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved or ip.is_multicast or ip.is_unspecified)


def validate_camera_host(host: str, *, block_private: bool | None = None) -> str:
    """校验摄像头主机：始终拦截云元数据地址；内网限制可选、默认允许局域网。"""
    host_clean = (host or "").strip().strip("[]").rstrip(".").lower()
    if not host_clean:
        raise ValueError("视频流地址格式不正确")
    if host_clean in CAMERA_METADATA_HOSTNAMES or host_clean.startswith("metadata."):
        raise ValueError("不允许访问云元数据地址")
    ips = []
    try:
        ips = [ipaddress.ip_address(host_clean)]
    except ValueError:
        try:
            infos = socket.getaddrinfo(host_clean, None)
            ips = list({ipaddress.ip_address(str(info[4][0]).split("%")[0])
                        for info in infos})
        except (OSError, ValueError):
            ips = []
    block_private_enabled = _camera_block_private_networks(block_private)
    for ip in ips:
        if _is_metadata_ip(ip):
            raise ValueError("不允许访问云元数据地址")
        if block_private_enabled and _is_blocked_private_ip(ip):
            raise ValueError("不允许访问内网/保留地址")
    return host_clean


def normalize_stream_url(raw: str, *, block_private: bool | None = None) -> str:
    """把用户输入的 IP / URL 规范成该固件的 MJPEG 地址。

    课程使用的 ESP32-S2 WEB CAM 固件：
    - 实时流在 81 端口：http://IP:81/stream
    - 抓拍在 80 端口：http://IP/capture
    允许只填 IP，也允许填完整地址；显式指定端口时尊重用户设置。
    """
    value = (raw or "").strip()
    if not value:
        return ""
    if "://" not in value:
        value = "http://" + value
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("视频流地址格式不正确")
    validate_camera_host(parsed.hostname, block_private=block_private)
    path = parsed.path or "/"
    if path in ("", "/") or path.rstrip("/") == "/capture":
        path = "/stream"
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("视频流地址端口不正确") from exc
    if port is None and path.startswith("/stream"):
        port = 81
    netloc = parsed.hostname
    if port:
        netloc = f"{netloc}:{port}"
    return urlunparse((parsed.scheme, netloc, path, "", parsed.query, ""))


def camera_capture_url(stream_url: str, *, block_private: bool | None = None) -> str:
    """该固件的抓拍在 80 端口 /capture，流地址在 81 端口 /stream。"""
    parsed = urlparse(stream_url or "")
    if not parsed.hostname:
        raise ValueError("摄像头地址未配置")
    validate_camera_host(parsed.hostname, block_private=block_private)
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("摄像头地址端口不正确") from exc
    if port == 81:
        port = None
    netloc = parsed.hostname if not port else f"{parsed.hostname}:{port}"
    return urlunparse((parsed.scheme or "http", netloc, "/capture", "", "", ""))


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """摄像头请求禁止跟随重定向，避免合法地址 302 跳转到云元数据或内网。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_CAMERA_OPENER = urllib.request.build_opener(_NoRedirectHandler)


def open_camera_url(req: urllib.request.Request, timeout: float):
    """统一打开摄像头地址：每次请求重新校验主机，并禁止重定向。"""
    url = req.full_url if isinstance(req, urllib.request.Request) else str(req)
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("视频流地址格式不正确")
    validate_camera_host(parsed.hostname)
    return _CAMERA_OPENER.open(req, timeout=timeout)


def probe_camera(stream_url: str, timeout: float = 0.8) -> bool:
    """只探测抓拍端口（通常 80），避免占用单客户端的 MJPEG 流端口。"""
    try:
        capture_url = camera_capture_url(stream_url)
    except ValueError:
        return False
    parsed = urlparse(capture_url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        with socket.create_connection((parsed.hostname, port), timeout=timeout):
            return True
    except OSError:
        return False


def ensure_camera_upload_columns(con: dbx.Connection, backend: str) -> None:
    """为已有 camera 表追加直传模式字段；新库已由 schema 建好。"""
    definitions = {
        "source_type": "TEXT NOT NULL DEFAULT 'stream'",
        "device_token_hash": "TEXT",
        "last_frame_at": "TEXT",
    }
    if backend == dbx.BACKEND_SQLITE:
        existing = {row[1] for row in con.execute("PRAGMA table_info(camera)").fetchall()}
    else:
        rows = con.execute(
            "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS "
            "WHERE TABLE_SCHEMA='dbo' AND TABLE_NAME='camera'").fetchall()
        existing = {row[0] for row in rows}
        definitions = {
            "source_type": "NVARCHAR(16) NOT NULL CONSTRAINT DF_camera_source_type DEFAULT N'stream'",
            "device_token_hash": "NVARCHAR(64) NULL",
            "last_frame_at": "DATETIME2(0) NULL",
        }
    for name, declaration in definitions.items():
        if name not in existing:
            con.execute(f"ALTER TABLE camera ADD {name} {declaration}")


def init_db(config: dict, camera_url: str | None = None) -> None:
    """建库建表；空库时写入演示数据。迁移后已有数据则跳过种子。"""
    dbx.ensure_schema(config)
    con = dbx.connect(config)
    try:
        ensure_camera_upload_columns(
            con, str(config.get("DB_BACKEND", dbx.BACKEND_SQLITE)).lower())
        # 用户
        if con.execute("SELECT COUNT(*) FROM sys_user").fetchone()[0] == 0:
            users = [
                ("admin", "系统管理员", "13800000001", "admin123", "ADMIN"),
                ("manager", "园区负责人", "13800000002", "manager123", "MANAGER"),
                ("grower", "种植者", "13800000003", "grower123", "GROWER"),
                ("viewer", "普通用户", "13800000004", "viewer123", "VIEWER"),
            ]
            for username, name, phone, password, role_code in users:
                user_id = con.insert(
                    "INSERT INTO sys_user (username, name, phone, password_hash, salt) VALUES (?,?,?,?,?)",
                    (username, name, phone, hash_password(password), "demo"),
                )
                role = con.execute("SELECT role_id FROM sys_role WHERE role_code=?", (role_code,)).fetchone()
                if role:
                    con.execute("INSERT INTO sys_user_role (user_id, role_id) VALUES (?,?)",
                                (user_id, role["role_id"]))
        # 园区与设备
        if con.execute("SELECT COUNT(*) FROM farm").fetchone()[0] == 0:
            con.execute(
                "INSERT INTO farm (farm_code, name, longitude, latitude, area, owner_id, address, intro, is_public) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                ("F001", "微农园1号", 104.06, 30.67, 12.5, 2, "西南民族大学实验基地", "课程演示园区", 1),
            )
            con.execute(
                "INSERT INTO gateway (gateway_sn, model, firmware, ip, mac, status, last_heartbeat, farm_id) "
                "VALUES (?,?,?,?,?,?,?,?)",
                ("GW-001", "ESP32-S3", "v1.0", "192.168.43.50", "AA:BB:CC:DD:EE:01", 1, now_iso(), 1),
            )
            nodes = [
                ("N-01", "soil", "AA:BB:CC:DD:EE:11", "A区1号垄", 1, 86, -52, 1, 1),
                ("N-02", "air", "AA:BB:CC:DD:EE:12", "A区气象架", 1, 92, -48, 1, 1),
                ("N-03", "light", "AA:BB:CC:DD:EE:13", "A区中央", 1, 78, -60, 1, 1),
            ]
            for sn, typ, mac, loc, status, battery, rssi, gateway_id, farm_id in nodes:
                con.execute(
                    "INSERT INTO sensor_node (node_sn, node_type, mac, location, status, battery, rssi, "
                    "last_heartbeat, gateway_id, farm_id) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (sn, typ, mac, loc, status, battery, rssi, now_iso(), gateway_id, farm_id),
                )
            sensors = [
                ("S-01", "soil_temperature", "℃", 5, 40, 0, 5, 1),
                ("S-02", "soil_moisture", "%", 0, 100, 0, 5, 1),
                ("S-03", "soil_ph", "pH", 3, 10, 0, 10, 1),
                ("S-04", "air_temperature", "℃", -10, 50, 0, 5, 2),
                ("S-05", "air_humidity", "%", 0, 100, 0, 5, 2),
                ("S-06", "light", "lux", 0, 100000, 0, 5, 3),
            ]
            for code, mtype, unit, rmin, rmax, offset, period, node_id in sensors:
                con.execute(
                    "INSERT INTO sensor (sensor_code, measure_type, unit, range_min, range_max, "
                    "calibration_offset, period_min, node_id) VALUES (?,?,?,?,?,?,?,?)",
                    (code, mtype, unit, rmin, rmax, offset, period, node_id),
                )
            for metric, low, high in [("soil_moisture", 30, 70), ("soil_temperature", 10, 35),
                                      ("air_temperature", 5, 40), ("light", 3000, 80000)]:
                con.execute(
                    "INSERT INTO threshold_rule (farm_id, metric, min_value, max_value, consecutive, notify_level) "
                    "VALUES (?,?,?,?,?,?)", (1, metric, low, high, 3, 2),
                )
            # 初始化 24 小时历史数据
            values = {"S-01": (19.0, 22.5), "S-02": (42.0, 50.0), "S-03": (5.1, 5.6),
                      "S-04": (18.0, 23.0), "S-05": (58.0, 72.0), "S-06": (28000, 42000)}
            base = datetime.now().replace(second=0, microsecond=0)
            for i in range(24, -1, -1):
                ts = (base - timedelta(hours=i)).isoformat(sep=" ")
                for sid, (lo, hi) in values.items():
                    val = round(random.uniform(lo, hi), 2)
                    uid = f"N-01:{sid}:{ts}"
                    con.execute(
                        "INSERT INTO reading (reading_uid, sensor_id, node_id, farm_id, ts, value, unit, quality) "
                        "SELECT ?,?,?,?,?,?,?,? WHERE NOT EXISTS (SELECT 1 FROM reading WHERE reading_uid=?)",
                        (uid, int(sid.split("-")[1]),
                         1 if sid in ("S-01", "S-02", "S-03") else (2 if sid in ("S-04", "S-05") else 3),
                         1, ts, val,
                         "%" if sid in ("S-02", "S-05") else ("℃" if sid in ("S-01", "S-04") else ""),
                         0, uid),
                    )
            con.execute(
                "INSERT INTO alarm (farm_id, node_id, alarm_type, level, threshold_value, current_value, status, message) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (1, 1, "SOIL_MOISTURE_LOW", 2, 30, 28.4, 2, "A区1号垄土壤湿度低于下限 30%"),
            )
        if _screen_backfill_enabled(config):
            ensure_screen_data(con, _screen_backfill_minutes(config))
        ensure_camera_data(con, camera_url or os.environ.get("CAMERA_STREAM_URL", "http://192.168.43.10/stream"))
        normalize_camera_urls(con)
        ensure_feature_tables(con)
        con.commit()
    finally:
        con.close()



FEATURE_SCHEMA = [
    """CREATE TABLE IF NOT EXISTS crop_batch (
        batch_id INTEGER PRIMARY KEY AUTOINCREMENT,
        farm_id INTEGER NOT NULL DEFAULT 1,
        name TEXT NOT NULL,
        variety TEXT,
        plot TEXT,
        area REAL,
        planted_on TEXT,
        expected_harvest TEXT,
        status TEXT NOT NULL DEFAULT 'growing',
        created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
    )""",
    """CREATE TABLE IF NOT EXISTS farm_record (
        record_id INTEGER PRIMARY KEY AUTOINCREMENT,
        farm_id INTEGER NOT NULL DEFAULT 1,
        batch_id INTEGER,
        record_type TEXT NOT NULL,
        detail TEXT,
        operator_id INTEGER,
        recorded_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
    )""",
    """CREATE TABLE IF NOT EXISTS auto_rule (
        rule_id INTEGER PRIMARY KEY AUTOINCREMENT,
        farm_id INTEGER NOT NULL DEFAULT 1,
        name TEXT NOT NULL,
        sensor_code TEXT NOT NULL,
        op TEXT NOT NULL DEFAULT '<',
        threshold REAL NOT NULL,
        duration_sec INTEGER NOT NULL DEFAULT 300,
        cooldown_sec INTEGER NOT NULL DEFAULT 1800,
        enabled INTEGER NOT NULL DEFAULT 1,
        last_fired_at TEXT,
        created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
    )""",
    """CREATE TABLE IF NOT EXISTS notification (
        notice_id INTEGER PRIMARY KEY AUTOINCREMENT,
        farm_id INTEGER NOT NULL DEFAULT 1,
        title TEXT NOT NULL,
        body TEXT,
        level TEXT DEFAULT 'info',
        read_at TEXT,
        created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
    )""",
]

_WEATHER_CACHE: dict = {}


def ensure_feature_tables(con) -> None:
    for stmt in FEATURE_SCHEMA:
        try:
            con.execute(stmt)
        except Exception:
            pass  # 表已存在时忽略


def trigger_auto_rules(farm_id: int, sensor_code: str, value: float) -> None:
    """遥测入库后检查自动规则：命中且未冷却 → 自动下发灌溉指令 + 通知。"""
    try:
        rules = query("SELECT * FROM auto_rule WHERE farm_id=? AND sensor_code=? AND enabled=1",
                      (farm_id, sensor_code))
    except Exception:
        return
    for r in rules:
        try:
            hit = value < float(r["threshold"]) if r["op"] == "<" else value > float(r["threshold"])
        except Exception:
            continue
        if not hit:
            continue
        if r["last_fired_at"]:
            try:
                if datetime.now() - parse_dt(r["last_fired_at"]) < timedelta(seconds=int(r["cooldown_sec"])):
                    continue
            except Exception:
                pass
        gw = query_one("SELECT * FROM gateway WHERE farm_id=? AND status=1 ORDER BY gateway_id LIMIT 1",
                       (farm_id,))
        if not gw:
            continue
        if gw["last_heartbeat"] and parse_dt(gw["last_heartbeat"]) < datetime.now() - timedelta(seconds=90):
            continue
        farm = query_one("SELECT owner_id FROM farm WHERE farm_id=?", (farm_id,))
        operator = farm["owner_id"] if (farm and farm["owner_id"]) else 1
        nonce = f"auto-{r['rule_id']}-{int(time.time() * 1000)}"
        try:
            execute(
                "INSERT INTO irrigation_task (farm_id, gateway_id, action, duration_sec, operator_id, "
                "status, nonce, started_at) VALUES (?,?,?,?,?,?,?,?)",
                (farm_id, gw["gateway_id"], "start", int(r["duration_sec"]), operator, 0, nonce, None))
        except Exception:
            continue
        execute("UPDATE auto_rule SET last_fired_at=? WHERE rule_id=?", (now_iso(), r["rule_id"]))
        execute("INSERT INTO notification (farm_id, title, body, level) VALUES (?,?,?,?)",
                (farm_id, "自动规则触发",
                 f"规则「{r['name']}」命中：{sensor_code} = {round(value, 2)}（{r['op']} {r['threshold']}），"
                 f"已自动下发灌溉 {r['duration_sec']} 秒", "warn"))
        audit("AUTO_RULE_FIRE", "auto_rule", str(r["rule_id"]), detail=f"{sensor_code}={value}")


def get_weather(lat: float, lon: float, farm_id: int | None = None) -> dict:
    key = (round(lat, 2), round(lon, 2), farm_id)
    hit = _WEATHER_CACHE.get(key)
    if hit and time.time() - hit[0] < (hit[2] if len(hit) > 2 else 600):
        return hit[1]
    url = ("https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
           "&current=temperature_2m,relative_humidity_2m,wind_speed_10m,precipitation,weather_code"
           "&daily=temperature_2m_max,temperature_2m_min,precipitation_probability_max"
           "&timezone=auto&forecast_days=3").format(lat=lat, lon=lon)
    last_exc = None
    payload = None
    for _attempt in range(2):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "MicroFarm/1.0"})
            with urllib.request.urlopen(req, timeout=6) as r:
                raw = json.loads(r.read().decode("utf-8"))
            payload = {"ok": True, "source": "open-meteo", "lat": lat, "lon": lon,
                       "current": raw.get("current", {}), "daily": raw.get("daily", {})}
            break
        except Exception as exc:
            last_exc = exc
            time.sleep(0.6)
    if payload is None:
        local = {}
        try:
            for code, key in (("S-04", "temperature_2m"), ("S-05", "relative_humidity_2m"),
                              ("S-13", "precipitation")):
                sql = ("SELECT r.value FROM reading r JOIN sensor s ON s.sensor_id=r.sensor_id "
                       "WHERE s.sensor_code=?")
                args = [code]
                if farm_id is not None:
                    sql += " AND r.farm_id=?"
                    args.append(farm_id)
                row = query_one(sql + " ORDER BY r.ts DESC LIMIT 1", tuple(args))
                if row and row["value"] is not None:
                    local[key] = round(float(row["value"]), 1)
        except Exception:
            pass
        payload = {"ok": False, "error": f"天气服务暂不可用：{last_exc}",
                   "fallback": "local-sensors", "local": local}
    # 成功缓存 10 分钟，失败只缓存 1 分钟（便于下次重试）
    _WEATHER_CACHE[key] = (time.time(), payload, 600 if payload.get("ok") else 60)
    return payload


def build_daily_report(farm_id: int | None, day: str) -> dict:
    try:
        d = date.fromisoformat(day)
    except ValueError:
        d = date.today()
        day = d.isoformat()
    start = f"{day} 00:00:00"
    end = f"{(d + timedelta(days=1)).isoformat()} 00:00:00"
    farm_sql = " AND r.farm_id=?" if farm_id is not None else ""
    farm_args = (farm_id,) if farm_id is not None else ()
    rows = query(
        "SELECT s.sensor_code, s.measure_type, s.unit, COUNT(*) AS c, AVG(r.value) AS avg_v, "
        "MIN(r.value) AS min_v, MAX(r.value) AS max_v FROM reading r "
        "JOIN sensor s ON s.sensor_id=r.sensor_id "
        "WHERE r.ts>=? AND r.ts<? AND r.quality<>2" + farm_sql + " GROUP BY s.sensor_code",
        (start, end, *farm_args))
    sensors = []
    for r in rows:
        name = SCREEN_METRICS.get(r["measure_type"], (r["sensor_code"], r["unit"]))[0]
        sensors.append({
            "code": r["sensor_code"], "name": name, "unit": r["unit"] or "",
            "count": int(r["c"]),
            "avg": round(float(r["avg_v"] or 0), 2), "min": round(float(r["min_v"] or 0), 2),
            "max": round(float(r["max_v"] or 0), 2),
        })

    def one(sql, args):
        row = query_one(sql, args)
        return int(row["c"]) if row and row["c"] is not None else 0

    flat_sql = " AND farm_id=?" if farm_id is not None else ""
    total_read = one("SELECT COUNT(*) AS c FROM reading WHERE ts>=? AND ts<?" + flat_sql,
                     (start, end, *farm_args))
    alarm_new = one("SELECT COUNT(*) AS c FROM alarm WHERE created_at>=? AND created_at<?" + flat_sql,
                    (start, end, *farm_args))
    alarm_open = one("SELECT COUNT(*) AS c FROM alarm WHERE status=0" + flat_sql, farm_args)
    irr = query_one("SELECT COUNT(*) AS c, COALESCE(SUM(duration_sec),0) AS d FROM irrigation_task "
                    "WHERE created_at>=? AND created_at<?" + flat_sql, (start, end, *farm_args))
    rec = one("SELECT COUNT(*) AS c FROM farm_record WHERE recorded_at>=? AND recorded_at<?" + flat_sql,
              (start, end, *farm_args))
    rules = one("SELECT COUNT(*) AS c FROM auto_rule WHERE enabled=1" + flat_sql, farm_args)
    online = one("SELECT COUNT(*) AS c FROM sensor_node WHERE status=1" + flat_sql, farm_args)
    return {
        "date": day,
        "summary": {
            "读数条数": total_read,
            "当日新增告警": alarm_new,
            "未处理告警": alarm_open,
            "灌溉任务数": int(irr["c"] or 0) if irr else 0,
            "灌溉总时长(秒)": int(irr["d"] or 0) if irr else 0,
            "农事记录数": rec,
            "启用自动规则": rules,
            "在线节点": online,
        },
        "sensors": sensors,
    }


def snapshot_all_cameras(app) -> int:
    """给所有已配置摄像头各抓一帧，写入视频记录。返回成功张数。"""
    rows = query("SELECT * FROM camera WHERE (stream_url IS NOT NULL AND stream_url <> '') "
                 "OR source_type='upload'")
    n = 0
    for cam in rows:
        try:
            data, ctype = fetch_camera_image(cam)
        except Exception:
            continue
        ext = ".png" if "png" in ctype else ".jpg"
        filename = random_upload_name(f"auto_{cam['camera_id']}_", ext)
        (Path(app.config["UPLOAD_DIR"]) / filename).write_bytes(data)
        ts = now_iso()
        execute("INSERT INTO video_record (camera_id, file_path, start_time, end_time, file_size, status) "
                "VALUES (?,?,?,?,?,1)", (cam["camera_id"], filename, ts, ts, len(data)))
        execute("UPDATE camera SET status=1 WHERE camera_id=?", (cam["camera_id"],))
        n += 1
    # 自动抓拍只保留最近 200 条记录与文件，避免长期运行占用磁盘
    try:
        old_rows = query("SELECT record_id, file_path FROM video_record WHERE file_path LIKE 'auto_%' "
                         "ORDER BY record_id DESC")
        for old in old_rows[200:]:
            execute("DELETE FROM video_record WHERE record_id=?", (old["record_id"],))
            try:
                (Path(app.config["UPLOAD_DIR"]) / old["file_path"]).unlink(missing_ok=True)
            except OSError:
                pass
    except Exception:
        pass
    return n


_SNAPSHOT_STARTED = False


def _start_snapshot_thread(app) -> None:
    global _SNAPSHOT_STARTED
    if _SNAPSHOT_STARTED or app.config.get("TESTING"):
        return
    try:
        interval = int(os.environ.get("SNAPSHOT_INTERVAL", "300") or 0)
    except ValueError:
        interval = 300
    if interval <= 0:
        return
    _SNAPSHOT_STARTED = True

    def loop():
        time.sleep(20)
        while True:
            status = {"last_run": datetime.now().isoformat(timespec="seconds"), "count": 0, "error": ""}
            try:
                with app.app_context():
                    status["count"] = snapshot_all_cameras(app)
            except Exception as exc:
                status["error"] = repr(exc)
            try:
                with open(BASE_DIR / "_snapshot_status.json", "w", encoding="utf-8") as f:
                    json.dump(status, f, ensure_ascii=False)
            except Exception:
                pass
            time.sleep(interval)

    threading.Thread(target=loop, name="farm-snapshot", daemon=True).start()


# ------------------------------------------------------------------ 鉴权
def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get("user_id"):
            return jsonify({"code": 40101, "message": "未登录或登录已过期", "data": None}), 401
        return fn(*args, **kwargs)
    return wrapper


def current_user() -> dbx.Row | None:
    uid = session.get("user_id")
    return query_one("SELECT * FROM sys_user WHERE user_id=?", (uid,)) if uid else None


def permissions_of(user_id: int) -> set[str]:
    rows = query(
        "SELECT p.code FROM sys_user_role ur "
        "JOIN sys_role_permission rp ON rp.role_id=ur.role_id "
        "JOIN sys_permission p ON p.permission_id=rp.permission_id "
        "WHERE ur.user_id=?", (user_id,))
    codes = {r["code"] for r in rows}
    for r in query("SELECT r.role_code FROM sys_user_role ur JOIN sys_role r ON r.role_id=ur.role_id "
                   "WHERE ur.user_id=?", (user_id,)):
        codes |= ROLE_PERMISSIONS.get(r["role_code"], set())
    return codes


def has_permission(code: str) -> bool:
    perms = permissions_of(session["user_id"])
    return "*" in perms or code in perms


def is_admin_user() -> bool:
    uid = session.get("user_id")
    if not uid:
        return False
    cached = getattr(g, "_is_admin", None)
    if cached is not None:
        return cached
    row = query_one(
        "SELECT 1 FROM sys_user_role ur "
        "JOIN sys_role r ON r.role_id=ur.role_id "
        "LEFT JOIN sys_role_permission rp ON rp.role_id=r.role_id "
        "LEFT JOIN sys_permission p ON p.permission_id=rp.permission_id "
        "WHERE ur.user_id=? AND (r.role_code='ADMIN' OR p.code='user:manage') LIMIT 1", (uid,))
    g._is_admin = bool(row)
    return g._is_admin


def can_read_farm(farm: dbx.Row) -> bool:
    """管理员、园区所有者或公开园区可读。"""
    if is_admin_user():
        return True
    uid = session.get("user_id")
    if uid and farm["owner_id"] == uid:
        return True
    return bool(farm["is_public"])


def can_manage_farm(farm: dbx.Row) -> bool:
    if is_admin_user():
        return True
    uid = session.get("user_id")
    return bool(uid and farm["owner_id"] == uid)


def require_farm_read(farm_id: int):
    farm = query_one("SELECT * FROM farm WHERE farm_id=? AND status=1", (farm_id,))
    if not farm:
        return None, fail(40401, "园区不存在", 404)
    if not can_read_farm(farm):
        return None, fail(40301, "无权访问该园区", 403)
    return farm, None


def require_farm_manage(farm_id: int):
    farm, err = require_farm_read(farm_id)
    if err:
        return None, err
    if not can_manage_farm(farm):
        return None, fail(40301, "无权操作该园区", 403)
    return farm, None


def accessible_farm_ids() -> list[int] | None:
    """管理员返回 None 表示不限园区；其他用户返回可读园区 ID 列表。"""
    if is_admin_user():
        return None
    rows = query("SELECT farm_id FROM farm WHERE status=1 AND (owner_id=? OR is_public=1)",
                 (session.get("user_id"),))
    return [r["farm_id"] for r in rows]


def readable_farm_clause(column: str) -> tuple[str, tuple]:
    ids = accessible_farm_ids()
    if ids is None:
        return "", ()
    if not ids:
        return " AND 1=0", ()
    placeholders = ",".join("?" for _ in ids)
    return f" AND {column} IN ({placeholders})", tuple(ids)


def scoped_farm_clause(column: str, farm_id: int | None):
    """列表/导出接口的园区过滤：显式 farm_id 时校验可读，未指定时按可读范围过滤。"""
    if farm_id is not None:
        _, err = require_farm_read(farm_id)
        if err:
            return "", (), err
        return f" AND {column}=?", (farm_id,), None
    sql, args = readable_farm_clause(column)
    return sql, args, None


def device_auth_failed():
    """配置 DEVICE_API_TOKEN 后，设备接口必须携带 Bearer 或 X-Device-Token。"""
    expected = str(current_app.config.get("DEVICE_API_TOKEN") or "").strip()
    if not expected:
        return None
    auth = request.headers.get("Authorization", "")
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else \
        request.headers.get("X-Device-Token", "").strip()
    if not token or not hmac.compare_digest(token, expected):
        return fail(40103, "设备 Token 无效", 401)
    return None


def require_permission(code: str):
    def deco(fn):
        @wraps(fn)
        @login_required
        def wrapper(*args, **kwargs):
            if not has_permission(code):
                return jsonify({"code": 40301, "message": "无权限执行该操作", "data": None}), 403
            return fn(*args, **kwargs)
        return wrapper
    return deco


def audit(action: str, object_type: str = "", object_id: str = "", result: int = 1, detail: str = ""):
    uid = session.get("user_id")
    execute(
        "INSERT INTO audit_log (user_id, action, object_type, object_id, ip, result, detail) "
        "VALUES (?,?,?,?,?,?,?)",
        (uid, action, object_type, object_id, request.remote_addr or "", result, detail),
    )


def ok(data=None, **extra):
    body = {"code": 0, "message": "ok", "data": data}
    body.update(extra)
    return jsonify(body)


def fail(code: int, message: str, status: int = 400):
    return jsonify({"code": code, "message": message, "data": None}), status


IMAGE_MAGIC_SIGNATURES = (
    (b"\xff\xd8\xff", ".jpg"),
    (b"\x89PNG\r\n\x1a\n", ".png"),
)


def detect_image_extension(data: bytes) -> str | None:
    """按文件魔数识别图片真实类型，不信任客户端扩展名。"""
    for magic, ext in IMAGE_MAGIC_SIGNATURES:
        if data.startswith(magic):
            return ext
    return None


def random_upload_name(prefix: str, ext: str) -> str:
    return f"{prefix}{uuid.uuid4().hex}{ext}"


# ------------------------------------------------------------------ 通用能力
LOGIN_FAILURES: dict[str, dict] = {}
LOGIN_FAIL_LIMIT = 5
LOGIN_LOCK_MINUTES = 15


def login_lock_seconds(username: str) -> int:
    item = LOGIN_FAILURES.get(username)
    if not item or not item.get("until"):
        return 0
    left = (item["until"] - datetime.now()).total_seconds()
    if left <= 0:
        LOGIN_FAILURES.pop(username, None)
        return 0
    return int(left)


def record_login_failure(username: str) -> None:
    item = LOGIN_FAILURES.setdefault(username, {"count": 0, "until": None})
    item["count"] += 1
    if item["count"] >= LOGIN_FAIL_LIMIT:
        item["until"] = datetime.now() + timedelta(minutes=LOGIN_LOCK_MINUTES)


def clear_login_failures(username: str) -> None:
    LOGIN_FAILURES.pop(username, None)


def camera_source_type(camera: dbx.Row) -> str:
    try:
        return "upload" if camera["source_type"] == "upload" else "stream"
    except (KeyError, IndexError):
        return "stream"


def camera_token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_camera_token() -> str:
    return "mfc_" + secrets.token_urlsafe(24)


def latest_camera_frame_path(camera_id: int) -> Path:
    return Path(current_app.config["UPLOAD_DIR"]) / f"camera_{camera_id}_latest.jpg"


def save_latest_camera_frame(camera_id: int, data: bytes) -> None:
    path = latest_camera_frame_path(camera_id)
    tmp_path = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp_path.write_bytes(data)
        os.replace(tmp_path, path)
    finally:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass


def camera_frame_age(camera: dbx.Row) -> float | None:
    raw = camera["last_frame_at"]
    if not raw:
        return None
    try:
        return (datetime.now() - parse_dt(raw)).total_seconds()
    except (TypeError, ValueError):
        return None


def camera_frame_fresh(camera: dbx.Row) -> bool:
    if camera_live_active(camera["camera_id"]):
        return True
    age = camera_frame_age(camera)
    if age is None:
        return False
    # 服务器接收时写入时间；容忍最多 5 分钟的时钟回拨异常。
    return -300 <= age <= float(current_app.config["CAMERA_UPLOAD_FRESH_SECONDS"])


_async_status_cache: dict[str, object] = {"at": 0.0, "data": {}}


def async_live_statuses() -> dict[int, dict]:
    """读取独立直播状态；短暂缓存并容忍一次查询抖动，避免大屏误断视频。"""
    if os.environ.get("ENABLE_ASYNC_LIVE_STATUS", "1") == "0":
        return {}
    now = time.time()
    cached_at = float(_async_status_cache.get("at") or 0)
    cached = _async_status_cache.get("data") or {}
    if now - cached_at < 2.0:
        return cached
    try:
        with urllib.request.urlopen("http://127.0.0.1:8101/status", timeout=1.0) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        result = {int(item["camera_id"]): item for item in payload.get("data", [])}
        _async_status_cache["at"] = now
        _async_status_cache["data"] = result
        return result
    except Exception:
        # 查询失败时保留 10 秒内的最近状态，不让页面因为一次抖动移除 <img>。
        if now - cached_at <= 10.0:
            return cached
        return {}


def camera_live_active(camera_id: int, async_status: dict | None = None) -> bool:
    if async_status is not None:
        return bool(async_status.get("live"))
    status = camera_broker.publisher_status(camera_id)
    last = status.get("last_frame_at")
    if not last or time.time() - float(last) > 8:
        return False
    disconnected = float(status.get("disconnected_at") or 0)
    return disconnected < float(last)


def _camera_probe_state() -> dict:
    state = current_app.extensions.get("camera_probe_cache")
    if state is None:
        state = {"lock": threading.Lock(), "entries": {}}
        current_app.extensions["camera_probe_cache"] = state
    return state


def _camera_probe_ttls() -> tuple[float, float]:
    cache_seconds = float(current_app.config.get("CAMERA_PROBE_CACHE_SECONDS", 5.0))
    cooldown_seconds = float(current_app.config.get("CAMERA_PROBE_COOLDOWN_SECONDS", 15.0))
    return max(0.0, cache_seconds), max(cache_seconds, cooldown_seconds)


def camera_status_map(cameras: list, async_statuses: dict | None = None) -> dict[int, int]:
    """批量计算摄像头在线状态（只读、不写库）。

    - 直传摄像头：按帧新鲜度/直播状态计算；
    - 普通流摄像头：命中缓存直接复用，未命中时并发探测，失败进入冷却期避免频繁打离线设备。
    """
    now = time.time()
    results: dict[int, int] = {}
    pending: list[tuple[int, str]] = []
    state = _camera_probe_state()
    lock = state["lock"]
    entries = state["entries"]
    async_statuses = async_statuses or {}
    for camera in cameras:
        camera_id = camera["camera_id"]
        source_type = camera_source_type(camera)
        if source_type == "upload":
            async_status = async_statuses.get(camera_id)
            live = camera_live_active(camera_id, async_status)
            status = 1 if (live or camera_frame_fresh(camera)) else 0
            results[camera_id] = status
            continue
        url = camera["stream_url"]
        if not url:
            results[camera_id] = 2
            continue
        with lock:
            entry = entries.get(camera_id)
        if entry and entry.get("url") == url and now < float(entry.get("until", 0)):
            results[camera_id] = int(entry["status"])
            continue
        pending.append((camera_id, url))
    if pending:
        cache_seconds, cooldown_seconds = _camera_probe_ttls()
        workers = min(8, len(pending))
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="camprobe") as pool:
            futures = {pool.submit(probe_camera, url): (camera_id, url) for camera_id, url in pending}
            for future in as_completed(futures):
                camera_id, url = futures[future]
                try:
                    online = bool(future.result())
                except Exception:
                    online = False
                status = 1 if online else 0
                results[camera_id] = status
                ttl = cache_seconds if online else cooldown_seconds
                with lock:
                    entries[camera_id] = {
                        "url": url, "status": status, "probed_at": now,
                        "until": now + ttl,
                    }
    return results


def refresh_camera_status(camera: dbx.Row) -> int:
    """兼容旧调用：返回摄像头状态（只读，不写库）。"""
    return camera_status_map([camera]).get(camera["camera_id"], 0)


def camera_payload(camera: dbx.Row, include_url: bool = False,
                   async_status: dict | None = None,
                   status: int | None = None) -> dict:
    source_type = camera_source_type(camera)
    is_upload = source_type == "upload"
    camera_id = camera["camera_id"]
    if status is None:
        status_map = camera_status_map(
            [camera], {camera_id: async_status} if async_status is not None else None)
        status = status_map.get(camera_id, 0)
    live = is_upload and camera_live_active(camera_id, async_status)
    configured = bool(camera["device_token_hash"]) if is_upload else bool(camera["stream_url"])
    last_frame_at = camera["last_frame_at"] if is_upload else None
    if isinstance(last_frame_at, datetime):
        last_frame_at = last_frame_at.strftime("%Y-%m-%d %H:%M:%S")
    frame_fresh = camera_frame_fresh(camera) if is_upload else status == 1
    data = {
        "camera_id": camera["camera_id"],
        "farm_id": camera["farm_id"],
        "name": camera["name"],
        "resolution": camera["resolution"],
        "status": status,
        "online": status == 1,
        "configured": configured,
        "source_type": source_type,
        "live": live,
        "frame_fresh": bool(frame_fresh),
        "stream": (f"/live/stream/{camera['camera_id']}" if is_upload
                    else f"/api/cameras/{camera['camera_id']}/stream")
        if ((camera["stream_url"] and not is_upload) or live) else None,
        "frame_url": f"/api/cameras/{camera['camera_id']}/latest-frame" if is_upload else None,
        "last_frame_at": last_frame_at,
        "publisher": {
            key: camera_broker.publisher_status(camera["camera_id"]).get(key)
            for key in ("frames", "bytes", "viewers", "connected_at")
        } if live else None,
        "snapshot": f"/api/cameras/{camera['camera_id']}/snapshot",
    }
    if include_url:
        data["stream_url"] = camera["stream_url"] if not is_upload else ""
        data["ip"] = camera["ip"]
        data["upload_path"] = f"/api/device/cameras/{camera['camera_id']}/frame" if is_upload else None
    return data


def fetch_camera_image(camera: dbx.Row, timeout: float = 6) -> tuple[bytes, str]:
    """普通摄像头从 /capture 拉取；直传摄像头读取最近一帧。"""
    if camera_source_type(camera) == "upload":
        if not camera_frame_fresh(camera):
            raise ValueError("摄像头最近未上传新画面")
        path = latest_camera_frame_path(camera["camera_id"])
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise ValueError("服务器还没有收到摄像头画面") from exc
        return data, "image/jpeg"
    if not camera["stream_url"]:
        raise ValueError("摄像头未配置")
    url = camera_capture_url(camera["stream_url"])
    req = urllib.request.Request(url, headers={"User-Agent": "MicroFarm/1.0"})
    with open_camera_url(req, timeout=timeout) as resp:
        data = resp.read()
        ctype = resp.headers.get_content_type() or "image/jpeg"
    if not data:
        raise ValueError("摄像头返回空图像")
    if len(data) > 10 * 1024 * 1024:
        raise ValueError("图像超过 10MB")
    return data, ctype


def snapshot_mjpeg_frames(camera: dbx.Row, interval: float = 1.0, max_failures: int = 1,
                          initial_data: bytes | None = None):
    """80 端口抓拍保底；连续失败即结束，禁止离线摄像头无限占用线程。"""
    boundary = "microfarmframe"
    failures = 0
    data = initial_data
    while failures < max(1, max_failures):
        if data is None:
            try:
                data, _ = fetch_camera_image(camera, timeout=4)
                failures = 0
            except Exception:
                failures += 1
                if failures >= max(1, max_failures):
                    break
                time.sleep(1)
                continue
        yield (f"--{boundary}\r\nContent-Type: image/jpeg\r\n"
               f"Content-Length: {len(data)}\r\n\r\n").encode() + data + b"\r\n"
        data = None
        time.sleep(interval)


def mark_stale_devices_offline() -> None:
    execute("UPDATE sensor_node SET status=2 WHERE status=1 AND "
            "(last_heartbeat IS NULL OR last_heartbeat < datetime('now','localtime','-90 seconds'))")
    execute("UPDATE gateway SET status=0 WHERE status=1 AND "
            "(last_heartbeat IS NULL OR last_heartbeat < datetime('now','localtime','-90 seconds'))")


def evaluate_threshold(farm_id: int, sensor: dbx.Row, node_id: int, value: float, ts: str) -> None:
    """按 threshold_rule 判断连续越界，生成/关闭告警（FR-32）。"""
    rule = query_one("SELECT * FROM threshold_rule WHERE farm_id=? AND metric=? AND enabled=1",
                     (farm_id, sensor["measure_type"]))
    if not rule:
        return
    low, high = rule["min_value"], rule["max_value"]
    if low is None and high is None:
        return
    is_low = low is not None and value < low
    is_high = high is not None and value > high
    base_type = sensor["measure_type"].upper()
    alarm_type = f"{base_type}_{'LOW' if is_low else 'HIGH'}"
    if not (is_low or is_high):
        execute("UPDATE alarm SET status=2, closed_at=? WHERE farm_id=? AND node_id=? "
                "AND alarm_type IN (?,?) AND status=0",
                (ts, farm_id, node_id, f"{base_type}_LOW", f"{base_type}_HIGH"))
        return
    rows = query("SELECT value FROM reading WHERE sensor_id=? AND ts<=? "
                 "ORDER BY ts DESC, reading_id DESC",
                 (sensor["sensor_id"], ts))[:rule["consecutive"]]
    if len(rows) < rule["consecutive"]:
        return
    if not all((r["value"] < low) if is_low else (r["value"] > high) for r in rows):
        return
    if query_one("SELECT 1 FROM alarm WHERE farm_id=? AND node_id=? AND alarm_type=? AND status=0",
                 (farm_id, node_id, alarm_type)):
        return
    name = SCREEN_METRICS.get(sensor["measure_type"], (sensor["measure_type"], ""))[0]
    limit = low if is_low else high
    message = f"{name}{'低于下限' if is_low else '高于上限'} {limit}，当前 {round(value, 2)}{sensor['unit']}"
    execute("INSERT INTO alarm (farm_id, node_id, alarm_type, level, threshold_value, current_value, status, message, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (farm_id, node_id, alarm_type, rule["notify_level"], limit, value, 0, message, ts))


# ------------------------------------------------------------------ 路由
def register_routes(app: Flask):
    @app.before_request
    def bind_db():
        g.app = app

    def optional_farm_id() -> int | None:
        raw = request.args.get("farm_id")
        if raw in (None, ""):
            return None
        try:
            fid = int(raw)
        except (TypeError, ValueError):
            return None
        return fid if fid > 0 else None

    @app.teardown_appcontext
    def close_db(exc):
        db = g.pop("db", None)
        if db is not None:
            db.close()

    @app.get("/")
    def root():
        # 首页直接进入数据大屏，登录入口在大屏右上角
        return render_template("screen.html")

    @app.get("/login")
    def login_page():
        return render_template("login.html")

    @app.get("/dashboard")
    def dashboard_page():
        if not session.get("user_id"):
            return redirect(url_for("login_page"))
        return render_template("dashboard.html")

    @app.get("/screen")
    def screen_page():
        return render_template("screen.html")

    @app.get("/api/session")
    def api_session():
        uid = session.get("user_id")
        if not uid:
            return ok({"logged_in": False})
        user = query_one("SELECT * FROM sys_user WHERE user_id=?", (uid,))
        if not user or user["status"] != 1:
            session.clear()
            return ok({"logged_in": False})
        role = query_one("SELECT r.role_code, r.role_name FROM sys_user_role ur JOIN sys_role r "
                         "ON r.role_id=ur.role_id WHERE ur.user_id=?", (uid,))
        return ok({"logged_in": True,
                   "user": {"id": user["user_id"], "username": user["username"], "name": user["name"],
                            "role": role["role_code"] if role else ""},
                   "permissions": sorted(permissions_of(uid))})

    # ---------------- 认证
    @app.post("/api/auth/login")
    def api_login():
        body = request.get_json(silent=True) or request.form
        username = (body.get("username") or "").strip()
        password = body.get("password") or ""
        locked = login_lock_seconds(username)
        if locked:
            return fail(42901, f"连续登录失败，账号已锁定，请 {max(1, locked // 60 + 1)} 分钟后再试", 423)
        user = query_one("SELECT * FROM sys_user WHERE username=?", (username,))
        if user is None or not check_password_hash(user["password_hash"], password):
            record_login_failure(username)
            if user:
                execute("INSERT INTO audit_log (user_id, action, ip, result, detail) VALUES (?,?,?,?,?)",
                        (user["user_id"], "LOGIN_FAIL", request.remote_addr or "", 0, "密码错误"))
            left = LOGIN_FAIL_LIMIT - LOGIN_FAILURES.get(username, {}).get("count", 0)
            if left <= 0:
                if user:
                    execute("INSERT INTO audit_log (user_id, action, ip, result, detail) VALUES (?,?,?,?,?)",
                            (user["user_id"], "LOGIN_LOCKED", request.remote_addr or "", 0, "连续失败锁定 15 分钟"))
                return fail(42901, f"连续登录失败 {LOGIN_FAIL_LIMIT} 次，账号已锁定 {LOGIN_LOCK_MINUTES} 分钟", 423)
            return fail(40101, f"账号或密码错误，还可尝试 {left} 次", 401)
        if user["status"] != 1:
            return fail(40301, "账号已被禁用", 403)
        clear_login_failures(username)
        session.permanent = True
        session["user_id"] = user["user_id"]
        execute("UPDATE sys_user SET last_login_at=? WHERE user_id=?", (now_iso(), user["user_id"]))
        audit("LOGIN_SUCCESS", "sys_user", str(user["user_id"]))
        return ok({"user": {"id": user["user_id"], "username": user["username"], "name": user["name"],
                            "role": query_one("SELECT r.role_code FROM sys_user_role ur JOIN sys_role r "
                                              "ON r.role_id=ur.role_id WHERE ur.user_id=?",
                                              (user["user_id"],))["role_code"]},
                   "permissions": sorted(permissions_of(user["user_id"]))})

    @app.post("/api/auth/logout")
    @login_required
    def api_logout():
        audit("LOGOUT")
        session.clear()
        return ok()

    @app.get("/api/me")
    @login_required
    def api_me():
        user = current_user()
        role = query_one("SELECT r.role_code, r.role_name FROM sys_user_role ur JOIN sys_role r "
                         "ON r.role_id=ur.role_id WHERE ur.user_id=?", (user["user_id"],))
        return ok({"id": user["user_id"], "username": user["username"], "name": user["name"],
                   "role": role["role_code"] if role else "", "permissions": sorted(permissions_of(user["user_id"]))})

    @app.post("/api/me/password")
    @login_required
    def api_change_password():
        body = request.get_json(silent=True) or {}
        old_password = body.get("old_password") or ""
        new_password = body.get("new_password") or ""
        user = current_user()
        if not check_password_hash(user["password_hash"], old_password):
            return fail(40102, "原密码不正确", 401)
        if len(new_password) < 8 or not any(c.isalpha() for c in new_password) \
                or not any(c.isdigit() for c in new_password):
            return fail(42201, "新密码至少 8 位，且同时包含字母和数字", 422)
        execute("UPDATE sys_user SET password_hash=?, updated_at=? WHERE user_id=?",
                (hash_password(new_password), now_iso(), user["user_id"]))
        audit("PASSWORD_CHANGE", "sys_user", str(user["user_id"]))
        return ok({"user_id": user["user_id"]})

    @app.get("/api/roles")
    @login_required
    def api_roles():
        rows = query("SELECT role_id, role_code, role_name, description FROM sys_role ORDER BY role_id")
        return ok([dict(r) for r in rows])

    @app.get("/api/users")
    @require_permission("user:manage")
    def api_users():
        rows = query(
            "SELECT u.user_id, u.username, u.name, u.phone, u.email, u.status, u.last_login_at, u.created_at "
            "FROM sys_user u ORDER BY u.user_id")
        role_rows = query(
            "SELECT ur.user_id, r.role_code FROM sys_user_role ur "
            "JOIN sys_role r ON r.role_id=ur.role_id ORDER BY r.role_id")
        role_map: dict[int, list[str]] = {}
        for rr in role_rows:
            role_map.setdefault(rr["user_id"], []).append(rr["role_code"])
        users = [{**dict(r), "roles": ",".join(role_map.get(r["user_id"], []))} for r in rows]
        return ok(users)

    @app.post("/api/users")
    @require_permission("user:manage")
    def api_create_user():
        body = request.get_json(silent=True) or {}
        username = (body.get("username") or "").strip()
        name = (body.get("name") or "").strip()
        password = body.get("password") or ""
        role_code = (body.get("role_code") or "VIEWER").upper()
        if not username or not name:
            return fail(42201, "账号和姓名必填", 422)
        if len(password) < 6:
            return fail(42201, "初始密码至少 6 位", 422)
        role = query_one("SELECT * FROM sys_role WHERE role_code=?", (role_code,))
        if not role:
            return fail(42201, "角色不存在", 422)
        if query_one("SELECT 1 FROM sys_user WHERE username=?", (username,)):
            return fail(40901, "账号已存在", 409)
        try:
            user_id = execute(
                "INSERT INTO sys_user (username, name, phone, email, password_hash, salt, status) "
                "VALUES (?,?,?,?,?,?,1)",
                (username, name, body.get("phone") or None, body.get("email") or None,
                 hash_password(password), "demo"))
        except dbx.IntegrityError:
            return fail(40901, "手机号已存在", 409)
        execute("INSERT INTO sys_user_role (user_id, role_id) VALUES (?,?)", (user_id, role["role_id"]))
        audit("USER_CREATE", "sys_user", str(user_id), detail=username)
        return ok({"user_id": user_id})

    @app.put("/api/users/<int:user_id>")
    @require_permission("user:manage")
    def api_update_user(user_id):
        user = query_one("SELECT * FROM sys_user WHERE user_id=?", (user_id,))
        if not user:
            return fail(40401, "用户不存在", 404)
        body = request.get_json(silent=True) or {}
        status = int(body.get("status", user["status"]))
        if user_id == session.get("user_id") and status != 1:
            return fail(42201, "不能禁用当前登录账号", 422)
        role_code = (body.get("role_code") or "").upper()
        role = None
        if role_code:
            role = query_one("SELECT * FROM sys_role WHERE role_code=?", (role_code,))
            if not role:
                return fail(42201, "角色不存在", 422)
        try:
            execute("UPDATE sys_user SET name=?, phone=?, email=?, status=?, updated_at=? WHERE user_id=?",
                    (body.get("name", user["name"]), body.get("phone", user["phone"]),
                     body.get("email", user["email"]), status, now_iso(), user_id))
        except dbx.IntegrityError:
            return fail(40901, "手机号已存在", 409)
        password = body.get("password")
        if password:
            if len(password) < 6:
                return fail(42201, "密码至少 6 位", 422)
            execute("UPDATE sys_user SET password_hash=? WHERE user_id=?",
                    (hash_password(password), user_id))
        if role:
            execute("DELETE FROM sys_user_role WHERE user_id=?", (user_id,))
            execute("INSERT INTO sys_user_role (user_id, role_id) VALUES (?,?)", (user_id, role["role_id"]))
        audit("USER_UPDATE", "sys_user", str(user_id))
        return ok({"user_id": user_id})

    @app.delete("/api/users/<int:user_id>")
    @require_permission("user:manage")
    def api_delete_user(user_id):
        user = query_one("SELECT * FROM sys_user WHERE user_id=?", (user_id,))
        if not user:
            return fail(40401, "用户不存在", 404)
        if user_id == session.get("user_id"):
            return fail(42201, "不能删除当前登录账号", 422)
        is_admin = query_one(
            "SELECT 1 FROM sys_user_role ur JOIN sys_role r ON r.role_id=ur.role_id "
            "WHERE ur.user_id=? AND r.role_code='ADMIN'", (user_id,))
        if is_admin and user["status"] == 1:
            others = query_one(
                "SELECT COUNT(*) AS c FROM sys_user u JOIN sys_user_role ur ON ur.user_id=u.user_id "
                "JOIN sys_role r ON r.role_id=ur.role_id "
                "WHERE r.role_code='ADMIN' AND u.status=1 AND u.user_id<>?", (user_id,))["c"]
            if others == 0:
                return fail(42201, "至少需要保留一个启用的管理员账号", 422)
        owned = query_one("SELECT COUNT(*) AS c FROM farm WHERE owner_id=?", (user_id,))["c"]
        if owned:
            return fail(40901, "该用户名下还有微农园，请先转移或删除微农园，或将账号改为禁用", 409)
        tasks = query_one("SELECT COUNT(*) AS c FROM irrigation_task WHERE operator_id=?", (user_id,))["c"]
        if tasks:
            return fail(40901, "该用户存在灌溉任务记录，为保证审计完整不能删除，请改为禁用", 409)
        try:
            execute("DELETE FROM sys_user_role WHERE user_id=?", (user_id,))
            execute("DELETE FROM sys_user WHERE user_id=?", (user_id,))
        except dbx.IntegrityError:
            return fail(40901, "该用户仍被其他业务数据引用，无法删除，请改为禁用", 409)
        audit("USER_DELETE", "sys_user", str(user_id), detail=user["username"])
        return ok({"user_id": user_id})

    # ---------------- 园区
    @app.get("/api/farms")
    @login_required
    def api_farms():
        user = current_user()
        if has_permission("user:manage"):
            rows = query("SELECT * FROM farm WHERE status=1 ORDER BY farm_id")
        else:
            rows = query("SELECT * FROM farm WHERE status=1 AND (owner_id=? OR is_public=1) ORDER BY farm_id",
                         (user["user_id"],))
        return ok([dict(r) for r in rows])

    @app.post("/api/farms")
    @require_permission("farm:edit")
    def api_create_farm():
        body = request.get_json(silent=True) or {}
        name = (body.get("name") or "").strip()
        try:
            lon = float(body.get("longitude"))
            lat = float(body.get("latitude"))
            area = float(body.get("area") or 0)
        except (TypeError, ValueError):
            return fail(42201, "经纬度或面积格式不正确", 422)
        if not name or not (-180 <= lon <= 180) or not (-90 <= lat <= 90):
            return fail(42201, "园区名称或经纬度不合法", 422)
        owner_id = session["user_id"] if not is_admin_user() else int(body.get("owner_id") or session["user_id"])
        if query_one("SELECT 1 FROM farm WHERE owner_id=? AND name=?", (owner_id, name)):
            return fail(40901, "同一所有者下园区名称重复", 409)
        farm_id = execute(
            "INSERT INTO farm (farm_code, name, longitude, latitude, area, owner_id, address, intro) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (body.get("farm_code") or f"F{uuid.uuid4().hex[:6].upper()}", name, lon, lat, area,
             owner_id, body.get("address") or "", body.get("intro") or ""),
        )
        audit("FARM_CREATE", "farm", str(farm_id))
        return ok({"farm_id": farm_id, "name": name})

    @app.put("/api/farms/<int:farm_id>")
    @require_permission("farm:edit")
    def api_update_farm(farm_id):
        farm = query_one("SELECT * FROM farm WHERE farm_id=? AND status=1", (farm_id,))
        if not farm:
            return fail(40401, "园区不存在", 404)
        if not has_permission("user:manage") and farm["owner_id"] != session["user_id"]:
            return fail(40301, "无权修改该园区", 403)
        body = request.get_json(silent=True) or {}
        name = (body.get("name") or farm["name"]).strip()
        try:
            lon = float(body.get("longitude", farm["longitude"]))
            lat = float(body.get("latitude", farm["latitude"]))
            area = float(body.get("area", farm["area"] or 0))
        except (TypeError, ValueError):
            return fail(42201, "经纬度或面积格式不正确", 422)
        if not name or not (-180 <= lon <= 180) or not (-90 <= lat <= 90):
            return fail(42201, "园区名称或经纬度不合法", 422)
        execute("UPDATE farm SET name=?, longitude=?, latitude=?, area=?, address=?, intro=?, updated_at=? "
                "WHERE farm_id=?",
                (name, lon, lat, area, body.get("address", farm["address"]),
                 body.get("intro", farm["intro"]), now_iso(), farm_id))
        audit("FARM_UPDATE", "farm", str(farm_id))
        return ok({"farm_id": farm_id})

    @app.delete("/api/farms/<int:farm_id>")
    @require_permission("farm:edit")
    def api_delete_farm(farm_id):
        farm = query_one("SELECT * FROM farm WHERE farm_id=? AND status=1", (farm_id,))
        if not farm:
            return fail(40401, "园区不存在", 404)
        if not has_permission("user:manage") and farm["owner_id"] != session["user_id"]:
            return fail(40301, "无权删除该园区", 403)
        online = query_one("SELECT COUNT(*) AS c FROM sensor_node WHERE farm_id=? AND status=1", (farm_id,))["c"]
        execute("UPDATE farm SET status=0, updated_at=? WHERE farm_id=?", (now_iso(), farm_id))
        audit("FARM_DELETE", "farm", str(farm_id), detail=f"online_nodes={online}")
        return ok({"farm_id": farm_id, "online_nodes": online})

    @app.get("/api/farms/compare")
    @login_required
    def api_compare_farms():
        ids = [int(x) for x in (request.args.get("ids") or "1").split(",") if x.strip().isdigit()][:4]
        result = []
        for farm_id in ids:
            farm = query_one("SELECT * FROM farm WHERE farm_id=? AND status=1", (farm_id,))
            if not farm:
                continue
            row = query_one(
                "SELECT ROUND(AVG(CASE WHEN s.measure_type='air_temperature' THEN r.value END),1) AS temp, "
                "ROUND(AVG(CASE WHEN s.measure_type='air_humidity' THEN r.value END),1) AS humi, "
                "ROUND(AVG(CASE WHEN s.measure_type='soil_moisture' THEN r.value END),1) AS moisture "
                "FROM reading r JOIN sensor s ON s.sensor_id=r.sensor_id "
                "WHERE r.farm_id=? AND r.ts >= datetime('now','localtime','-24 hours') AND r.quality<>2",
                (farm_id,))
            alarms = query_one("SELECT COUNT(*) AS c FROM alarm WHERE farm_id=? AND status=0", (farm_id,))["c"]
            result.append({"farm_id": farm_id, "name": farm["name"], "temperature": row["temp"],
                           "humidity": row["humi"], "soil_moisture": row["moisture"], "open_alarms": alarms})
        return ok(result)

    @app.get("/api/farms/<int:farm_id>/dashboard")
    @login_required
    def api_dashboard(farm_id):
        farm = None
        if farm_id > 0:
            farm, err = require_farm_read(farm_id)
            if err:
                return err
            latest_sql, latest_args = " AND r.farm_id=?", (farm_id,)
            node_sql, node_args = " AND farm_id=?", (farm_id,)
            alarm_sql, alarm_args = " AND a.farm_id=?", (farm_id,)
            open_sql, open_args = " AND farm_id=?", (farm_id,)
        else:
            latest_sql, latest_args = readable_farm_clause("r.farm_id")
            node_sql, node_args = readable_farm_clause("farm_id")
            alarm_sql, alarm_args = readable_farm_clause("a.farm_id")
            open_sql, open_args = readable_farm_clause("farm_id")
        cutoff = fresh_cutoff()
        latest = query(
            "SELECT s.measure_type, r.value, r.unit, r.ts FROM reading r "
            "JOIN sensor s ON s.sensor_id=r.sensor_id "
            "WHERE r.quality<>2 AND r.ts>=?" + latest_sql + " AND r.ts=(SELECT MAX(ts) FROM reading r2 "
            "WHERE r2.sensor_id=r.sensor_id) ORDER BY s.sensor_id", (cutoff, *latest_args))
        nodes = query(
            "SELECT node_id, node_sn, node_type, location, status, battery, rssi, "
            "last_heartbeat, gateway_id, farm_id FROM sensor_node WHERE 1=1" + node_sql +
            " ORDER BY node_id", node_args)
        stale_before = datetime.now() - timedelta(seconds=90)
        node_map: dict[int, int] = {}
        node_list = []
        for node in nodes:
            is_online = node["status"] == 1 and bool(node["last_heartbeat"])
            if is_online:
                try:
                    is_online = parse_dt(node["last_heartbeat"]) >= stale_before
                except (TypeError, ValueError):
                    is_online = False
            effective_status = 1 if is_online else (2 if node["status"] == 1 else node["status"])
            node_map[effective_status] = node_map.get(effective_status, 0) + 1
            item = dict(node)
            item["status"] = effective_status
            item["online"] = bool(is_online)
            node_list.append(item)
        alarms = query("SELECT a.*, n.node_sn FROM alarm a LEFT JOIN sensor_node n ON n.node_id=a.node_id "
                       "WHERE 1=1" + alarm_sql + " ORDER BY a.created_at DESC LIMIT 8", alarm_args)
        return ok({"farm": dict(farm) if farm else {"farm_id": 0, "name": "微农园"},
                   "latest": [dict(r) for r in latest],
                   "online": node_map.get(1, 0), "offline": node_map.get(2, 0),
                   "total_nodes": sum(node_map.values()),
                   "open_alarms": query_one("SELECT COUNT(*) AS c FROM alarm WHERE status=0" + open_sql,
                                            open_args)["c"],
                   "nodes": node_list,
                   "alarms": [dict(r) for r in alarms]})

    @app.get("/api/farms/<int:farm_id>/history")
    @login_required
    def api_history(farm_id):
        metric = request.args.get("metric", "soil_moisture")
        try:
            hours = min(max(int(request.args.get("hours", 24)), 1), 720)
        except ValueError:
            hours = 24
        since = (datetime.now() - timedelta(hours=hours)).isoformat(sep=" ")
        if hours <= 6:
            bucket = "substr(r.ts, 1, 16)"
        elif hours <= 48:
            bucket = "substr(r.ts, 1, 13)"
        else:
            bucket = "substr(r.ts, 1, 10)"
        if farm_id > 0:
            if not is_admin_user():
                _, err = require_farm_read(farm_id)
                if err:
                    return err
            farm_sql, farm_args = " AND r.farm_id=?", [farm_id]
        else:
            farm_sql, farm_args = readable_farm_clause("r.farm_id")
            farm_args = list(farm_args)
        rows = query(
            f"SELECT MIN(r.ts) AS ts, ROUND(AVG(r.value),2) AS value FROM reading r JOIN sensor s ON s.sensor_id=r.sensor_id "
            f"WHERE s.measure_type=? AND r.ts>=? AND r.quality<>2{farm_sql} "
            f"GROUP BY {bucket} ORDER BY MIN(r.ts)", tuple([metric, since] + farm_args))
        stats = query_one(
            "SELECT ROUND(MIN(r.value),2) AS min_value, ROUND(MAX(r.value),2) AS max_value, "
            "ROUND(AVG(r.value),2) AS avg_value, COUNT(*) AS count FROM reading r "
            "JOIN sensor s ON s.sensor_id=r.sensor_id "
            f"WHERE s.measure_type=? AND r.ts>=? AND r.quality<>2{farm_sql}",
            tuple([metric, since] + farm_args))
        return ok({"metric": metric, "hours": hours, "points": [dict(r) for r in rows],
                   "stats": dict(stats) if stats else {}})

    @app.get("/api/farms/<int:farm_id>/history/all")
    @login_required
    def api_history_all(farm_id):
        try:
            hours = min(max(int(request.args.get("hours", 24)), 1), 720)
        except ValueError:
            hours = 24
        since = (datetime.now() - timedelta(hours=hours)).isoformat(sep=" ")
        if hours <= 6:
            bucket = "substr(r.ts, 1, 16)"
        elif hours <= 48:
            bucket = "substr(r.ts, 1, 13)"
        else:
            bucket = "substr(r.ts, 1, 10)"
        metrics = dict(SCREEN_METRICS)
        metrics["rainfall_hourly"] = ("小时降雨", "mm")
        metric_names = list(metrics.keys())
        placeholders = ",".join("?" for _ in metric_names)
        if farm_id > 0:
            if not is_admin_user():
                _, err = require_farm_read(farm_id)
                if err:
                    return err
            farm_sql, farm_args = " AND r.farm_id=?", [farm_id]
        else:
            farm_sql, farm_args = readable_farm_clause("r.farm_id")
            farm_args = list(farm_args)
        # 1 条聚合查询取全部指标序列，1 条窗口查询取全部指标最新值（合并原 13/14×2 次 N+1）
        agg_rows = query(
            f"SELECT s.measure_type AS metric, MIN(r.ts) AS ts, ROUND(AVG(r.value),2) AS value "
            f"FROM reading r JOIN sensor s ON s.sensor_id=r.sensor_id "
            f"WHERE s.measure_type IN ({placeholders}) AND r.ts>=? AND r.quality<>2{farm_sql} "
            f"GROUP BY s.measure_type, {bucket} ORDER BY s.measure_type, MIN(r.ts)",
            tuple(metric_names + [since] + farm_args))
        points_by_metric = {metric: [] for metric in metric_names}
        for row in agg_rows:
            points_by_metric[row["metric"]].append({"ts": row["ts"], "value": row["value"]})
        series = {
            metric: {"name": metrics[metric][0], "unit": metrics[metric][1],
                     "points": points_by_metric[metric]}
            for metric in metric_names
        }
        latest_rows = query(
            f"SELECT m_metric, m_value, m_ts, m_unit FROM ("
            f"SELECT s.measure_type AS m_metric, r.value AS m_value, r.ts AS m_ts, s.unit AS m_unit, "
            f"ROW_NUMBER() OVER (PARTITION BY s.measure_type ORDER BY r.ts DESC, r.reading_id DESC) AS rn "
            f"FROM reading r JOIN sensor s ON s.sensor_id=r.sensor_id "
            f"WHERE s.measure_type IN ({placeholders}) AND r.quality<>2{farm_sql}"
            f") latest_metrics WHERE rn=1",
            tuple(metric_names + farm_args))
        latest_by_metric = {row["m_metric"]: row for row in latest_rows}
        latest = {}
        for metric, (name, unit) in metrics.items():
            last = latest_by_metric.get(metric)
            latest[metric] = {"name": name, "unit": last["m_unit"] if last else unit,
                              "value": round(last["m_value"], 2) if last else None,
                              "ts": last["m_ts"] if last else None}
        return ok({"farm_id": farm_id, "hours": hours, "series": series, "latest": latest})

    def csv_response(filename: str, header: list, rows: list):
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(header)
        writer.writerows(rows)
        resp = Response("\ufeff" + buf.getvalue(), content_type="text/csv; charset=utf-8")
        resp.headers["Content-Disposition"] = f"attachment; filename={filename}"
        return resp

    @app.get("/api/export/history.csv")
    @require_permission("data:export")
    def export_history_csv():
        farm_id = optional_farm_id()
        metric = request.args.get("metric", "soil_moisture")
        hours = min(max(request.args.get("hours", 24, type=int), 1), 720)
        since = (datetime.now() - timedelta(hours=hours)).isoformat(sep=" ")
        farm_sql, farm_args, err = scoped_farm_clause("r.farm_id", farm_id)
        if err:
            return err
        farm_args = list(farm_args)
        rows = query(
            "SELECT MIN(r.ts), ROUND(AVG(r.value),2), s.unit FROM reading r "
            "JOIN sensor s ON s.sensor_id=r.sensor_id "
            f"WHERE s.measure_type=? AND r.ts>=? AND r.quality<>2{farm_sql} "
            "GROUP BY substr(r.ts, 1, 13), s.unit ORDER BY MIN(r.ts)",
            tuple([metric, since] + farm_args))
        return csv_response(f"history_{metric}_{hours}h.csv", ["时间", "数值", "单位"],
                            [[r[0], r[1], r[2]] for r in rows])

    @app.get("/api/export/alarms.csv")
    @require_permission("data:export")
    def export_alarms_csv():
        farm_id = optional_farm_id()
        farm_sql, farm_args, err = scoped_farm_clause("a.farm_id", farm_id)
        if err:
            return err
        rows = query("SELECT a.created_at, a.alarm_type, a.level, a.current_value, a.status, a.message, n.node_sn "
                     "FROM alarm a LEFT JOIN sensor_node n ON n.node_id=a.node_id "
                     f"WHERE 1=1{farm_sql} ORDER BY a.created_at DESC LIMIT 1000", farm_args)
        return csv_response("alarms.csv", ["时间", "类型", "等级", "当前值", "状态", "内容", "节点"],
                            [[r[0], r[1], r[2], r[3], "待处理" if r[4] == 0 else ("已确认" if r[4] == 1 else "已关闭"),
                              r[5], r[6]] for r in rows])

    def audit_filters():
        """解析审计查询条件，API 与 CSV 导出共用，保持同一筛选口径。"""
        clauses = []
        args = []
        action = (request.args.get("action") or "").strip()
        if action:
            clauses.append("a.action=?")
            args.append(action)
        keyword = (request.args.get("keyword") or request.args.get("q") or "").strip()
        if keyword:
            like = f"%{keyword}%"
            clauses.append("(a.action LIKE ? OR a.object_type LIKE ? OR a.object_id LIKE ? "
                           "OR a.detail LIKE ? OR u.username LIKE ? OR a.ip LIKE ?)")
            args.extend([like] * 6)
        result = (request.args.get("result") or "").strip()
        if result in ("0", "1"):
            clauses.append("a.result=?")
            args.append(int(result))
        start = (request.args.get("start") or request.args.get("start_time") or "").strip().replace("T", " ")
        if start:
            if len(start) == 10:
                start += " 00:00:00"
            clauses.append("a.created_at>=?")
            args.append(start)
        end = (request.args.get("end") or request.args.get("end_time") or "").strip().replace("T", " ")
        if end:
            if len(end) == 10:
                end += " 23:59:59"
            clauses.append("a.created_at<=?")
            args.append(end)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        return where, args

    @app.get("/api/export/audit.csv")
    @require_permission("audit:view")
    def export_audit_csv():
        where, args = audit_filters()
        rows = query("SELECT a.created_at, u.username, a.action, a.object_type, a.object_id, a.result, a.ip, a.detail "
                     "FROM audit_log a LEFT JOIN sys_user u ON u.user_id=a.user_id"
                     + where + " ORDER BY a.log_id DESC LIMIT 5000", tuple(args))
        return csv_response("audit_logs.csv",
                            ["时间", "用户", "动作", "对象类型", "对象", "结果", "IP", "详情"],
                            [[r[0], r[1] or "", r[2], r[3], r[4], "成功" if r[5] else "失败", r[6], r[7] or ""]
                             for r in rows])

    # ---------------- 健康检查
    @app.get("/healthz")
    def healthz():
        checks = {}
        db_ok = False
        backend = current_app.config.get("DB_BACKEND", "sqlite")
        try:
            row = query_one("SELECT 1 AS ok")
            db_ok = bool(row and int(row["ok"]) == 1)
        except Exception as exc:
            app.logger.warning("healthz 数据库检查失败: %s", exc)
        checks["database"] = {"status": "ok" if db_ok else "error", "backend": backend}
        upload_ok = False
        try:
            upload_dir = Path(current_app.config["UPLOAD_DIR"])
            upload_ok = upload_dir.is_dir() and os.access(upload_dir, os.W_OK)
        except OSError:
            upload_ok = False
        checks["upload_dir"] = {"status": "ok" if upload_ok else "error"}
        try:
            broker_ok = camera_broker is not None
        except Exception:
            broker_ok = False
        checks["camera_broker"] = {"status": "ok" if broker_ok else "error"}
        healthy = db_ok and upload_ok and broker_ok
        return jsonify({
            "status": "ok" if healthy else "degraded",
            "database": checks["database"]["status"],
            "upload_dir": checks["upload_dir"]["status"],
            "camera_broker": checks["camera_broker"]["status"],
            "checks": checks,
            "server_time": now_iso(),
        }), 200 if healthy else 503

    # ---------------- 数据大屏
    @app.get("/api/screen/farms")
    def api_screen_farms():
        """大屏数据源列表：仅返回公开的微农园，未登录也可切换查看。"""
        rows = query("SELECT farm_id, name FROM farm WHERE status=1 AND is_public=1 ORDER BY farm_id")
        return ok([dict(r) for r in rows])

    def screen_camera_rows():
        """大屏统一视频：公开农园的 Computer 摄像头与全部上传摄像头（单次查询）。"""
        return query(
            "SELECT * FROM camera WHERE (farm_id=1 OR source_type='upload') "
            "AND farm_id IN (SELECT farm_id FROM farm WHERE status=1 AND is_public=1) "
            "ORDER BY CASE WHEN farm_id=1 THEN 0 ELSE 1 END, camera_id")

    def camera_readable(camera: dbx.Row) -> bool:
        farm = query_one("SELECT * FROM farm WHERE farm_id=? AND status=1", (camera["farm_id"],))
        if not farm:
            return False
        if farm["is_public"]:
            return True
        return bool(session.get("user_id")) and can_read_farm(farm)

    @app.get("/api/screen/dashboard")
    def api_screen_dashboard():
        # 大屏默认合并所有公开农园：传感器农园（Farm 2）的新鲜数据优先，缺失指标回退 Computer 农园（Farm 1）。
        raw_farm_id = request.args.get("farm_id")
        farm_id = request.args.get("farm_id", type=int)
        if raw_farm_id is not None and farm_id is None:
            return fail(42201, "farm_id 必须为整数", 422)
        # 只读：不在 GET 中 UPDATE 设备状态，按心跳阈值在内存中计算有效在线状态
        now_dt = datetime.now()
        node_online_before = now_dt - timedelta(seconds=90)
        cutoff = fresh_cutoff()
        trend_cutoff = max(cutoff, (now_dt - timedelta(minutes=65)).strftime("%Y-%m-%d %H:%M:%S"))
        public_farms = "SELECT farm_id FROM farm WHERE status=1 AND is_public=1"
        farm = None
        if farm_id is not None:
            farm = query_one("SELECT farm_id, name, owner_id, is_public FROM farm WHERE farm_id=? AND status=1",
                             (farm_id,))
            if not farm:
                return fail(40401, "微农园不存在", 404)
            if not farm["is_public"] and not (session.get("user_id") and can_read_farm(farm)):
                return fail(40301, "无权查看该微农园", 403)
            farm_scope = " AND farm_id=?"
            farm_args = (farm_id,)
            preferred_id = None
        else:
            farm_scope = " AND farm_id IN (" + public_farms + ")"
            farm_args = ()
            pref = query_one(
                "SELECT farm_id FROM farm WHERE status=1 AND is_public=1 AND farm_id<>1 ORDER BY farm_id LIMIT 1")
            preferred_id = pref["farm_id"] if pref else None

        def effective_online(node) -> bool:
            if node["status"] != 1 or not node["last_heartbeat"]:
                return False
            try:
                return parse_dt(node["last_heartbeat"]) >= node_online_before
            except (TypeError, ValueError):
                return False

        # 1 条查询取节点列表：同时用于设备在线数、设备卡片与逐指标在线判定（替代原 mark_stale 写库 + 3 次查询）
        node_rows = query(
            "SELECT node_id, node_sn, location, status, last_heartbeat, farm_id "
            "FROM sensor_node WHERE 1=1" + farm_scope, farm_args)
        node_online = {row["node_id"]: effective_online(row) for row in node_rows}
        online = sum(1 for is_online in node_online.values() if is_online)
        last_row = query_one(
            "SELECT MAX(ts) AS ts FROM reading WHERE 1=1" + farm_scope, farm_args)
        last_data_at = last_row["ts"] if last_row else None

        # 1 条查询取所有候选指标读数：合并原“逐指标来源判断 + 最新值 + 趋势”共 13×3 次 N+1 查询
        all_metrics = list(SCREEN_METRICS.keys()) + ["rainfall_hourly"]
        if farm_id is not None:
            candidate_farms = [farm_id]
        else:
            candidate_farms = sorted({1, preferred_id} - {None})
        metric_placeholders = ",".join("?" for _ in all_metrics)
        farm_placeholders = ",".join("?" for _ in candidate_farms)
        metric_rows = query(
            f"SELECT s.measure_type AS metric, r.farm_id, r.node_id, r.ts, r.value, r.unit, r.quality, "
            f"r.reading_id FROM reading r JOIN sensor s ON s.sensor_id=r.sensor_id "
            f"WHERE r.ts>=? AND r.farm_id IN ({farm_placeholders}) "
            f"AND s.measure_type IN ({metric_placeholders}) ORDER BY r.ts, r.reading_id",
            tuple([cutoff] + candidate_farms + all_metrics))
        grouped: dict[tuple[str, int], list[dict]] = {}
        for row in metric_rows:
            grouped.setdefault((row["metric"], row["farm_id"]), []).append({
                "ts": row["ts"], "value": row["value"], "unit": row["unit"],
                "quality": row["quality"], "reading_id": row["reading_id"],
                "online": node_online.get(row["node_id"], False),
            })
        fresh = any(item["quality"] != 2 and item["online"]
                    for rows in grouped.values() for item in rows)

        def metric_source(metric: str, require_online: bool = True) -> int:
            """统一视图：传感器农园有该指标新鲜数据时采用，否则回退 Computer 农园。"""
            if farm_id is not None:
                return farm_id
            if preferred_id is not None:
                pref_rows = grouped.get((metric, preferred_id), [])
                valid = [r for r in pref_rows if r["quality"] != 2]
                if require_online:
                    valid = [r for r in valid if r["online"]]
                if valid:
                    return preferred_id
            return 1

        latest = {}
        trends = {}
        for metric, (name, default_unit) in SCREEN_METRICS.items():
            src = metric_source(metric, require_online=fresh)
            source_rows = grouped.get((metric, src), [])
            row = None
            trend_rows = []
            if source_rows:
                row = max(source_rows, key=lambda r: (
                    1 if r["online"] else 0, r["ts"], r["reading_id"]))
                trend_rows = sorted(
                    (r for r in source_rows if r["ts"] >= trend_cutoff),
                    key=lambda r: (r["ts"], r["reading_id"]))
            stale = bool(row and not row["online"])
            latest[metric] = {
                "name": name,
                "value": round(row["value"], 2) if row else None,
                "unit": row["unit"] if row else default_unit,
                "ts": row["ts"] if row else None,
                "stale": stale,
                "degraded": stale,
            }
            trends[metric] = [{"ts": r["ts"], "value": round(r["value"], 2)} for r in trend_rows]
        rain_src = metric_source("rainfall_hourly", require_online=fresh) if fresh else None
        rain = []
        rain_rows = []
        if fresh:
            rain_rows = query(
                "SELECT substr(r.ts,1,13) AS hour, ROUND(AVG(r.value),2) AS value "
                "FROM reading r JOIN sensor s ON s.sensor_id=r.sensor_id "
                "WHERE r.farm_id=? AND s.measure_type='rainfall_hourly' "
                "AND r.ts >= datetime('now','localtime','-24 hours') "
                "GROUP BY substr(r.ts,1,13) ORDER BY hour", (rain_src,))
            rain = [{"ts": f"{r['hour']}:00:00", "value": r["value"]} for r in rain_rows]
        today = now_dt.strftime("%Y-%m-%d")
        avg_temp = None
        avg_humi = None
        rain_total = None
        if fresh:
            t_src = metric_source("air_temperature")
            h_src = metric_source("air_humidity")
            src_farms = sorted({t_src, h_src})
            avg_placeholders = ",".join("?" for _ in src_farms)
            avg_rows = query(
                "SELECT s.measure_type AS metric, r.farm_id, ROUND(AVG(r.value),1) AS v "
                "FROM reading r JOIN sensor s ON s.sensor_id=r.sensor_id "
                "WHERE s.measure_type IN ('air_temperature','air_humidity') "
                "AND r.ts >= datetime('now','localtime','-60 minutes') "
                f"AND r.farm_id IN ({avg_placeholders}) GROUP BY s.measure_type, r.farm_id",
                tuple(src_farms))
            avg_map = {(r["metric"], r["farm_id"]): r["v"] for r in avg_rows}
            avg_temp = avg_map.get(("air_temperature", t_src))
            avg_humi = avg_map.get(("air_humidity", h_src))
            rain_total = round(sum(float(r["value"] or 0) for r in rain_rows), 1) if rain_rows else 0
        alarms_today = query_one(
            "SELECT COUNT(*) AS c FROM alarm WHERE status=0 AND date(created_at)=?" + farm_scope,
            (today, *farm_args))["c"]
        # 设备卡片排序：在线优先 -> 当前农园（显式 farm_id 或默认 Farm1）优先 -> 最近活跃优先
        current_farm_id = farm_id if farm_id is not None else 1
        device = None
        if node_rows:
            def device_sort_key(node):
                heartbeat = node["last_heartbeat"]
                try:
                    heartbeat_ts = parse_dt(heartbeat).timestamp() if heartbeat else 0.0
                except (TypeError, ValueError):
                    heartbeat_ts = 0.0
                return (
                    0 if node_online.get(node["node_id"]) else 1,
                    0 if node["farm_id"] == current_farm_id else 1,
                    1 if not heartbeat else 0,
                    -heartbeat_ts,
                    node["node_id"],
                )

            best = min(node_rows, key=device_sort_key)
            device = {
                "device_id": best["node_sn"],
                "name": best["node_sn"],
                "location": best["location"],
                "status": "online" if node_online.get(best["node_id"]) else "offline",
                "last_seen": best["last_heartbeat"],
            }
        alert_rows = query(
            "SELECT alarm_id, level, message, created_at, status FROM alarm "
            "WHERE status=0" + farm_scope + " ORDER BY created_at DESC LIMIT 5", farm_args)
        alerts = [{"id": a["alarm_id"], "level": "info" if a["level"] == 1 else "warning",
                   "message": a["message"], "created_at": a["created_at"], "resolved": a["status"] != 0}
                  for a in alert_rows]
        if farm_id is None:
            cam_rows = screen_camera_rows()
        else:
            cam_rows = query("SELECT * FROM camera WHERE farm_id=? ORDER BY camera_id", (farm_id,))
        cam_total = len(cam_rows)
        cam_statuses = camera_status_map(cam_rows)
        cam_online = sum(1 for c in cam_rows if cam_statuses.get(c["camera_id"]) == 1)
        return jsonify({
            "code": 0,
            "fresh": fresh,
            "last_data_at": last_data_at,
            "farm": {"farm_id": farm_id or 0, "name": farm["name"] if farm else "微农园"},
            "summary": {"avg_temperature": avg_temp, "avg_humidity": avg_humi,
                        "online_devices": online, "rain_today": rain_total, "alarms_today": alarms_today},
            "latest": latest,
            "trends": trends,
            "rain": rain,
            "nutrients": {"n": latest["soil_n"]["value"], "p": latest["soil_p"]["value"],
                          "k": latest["soil_k"]["value"]},
            "device": device,
            "alerts": alerts,
            "cameras": {"total": cam_total, "online": cam_online},
            "hls": screen_hls_payload(app.config),
            "hls_streams": screen_hls_streams(app.config),
            "hls_llhls": screen_hls_llhls_enabled(app.config),
            "system": {
                "stack": "采集终端通过统一 HTTP 协议接入；服务端 Flask + SQLite + gunicorn + nginx；前端原生 JS + Canvas",
                "link": "采集终端 → 边缘网关 HTTP 主动推送 → Flask 入库；执行器轮询指令并 ACK；视频经 Windows MJPEG → VM FFmpeg → RTSP/HLS 或定时图片上传接入",
                "period": "遥测与心跳按终端配置周期上报，指令定时轮询；大屏 3 秒刷新，图片画面约 5 秒更新",
                "video": f"{cam_total} 路视频配置，当前在线 {cam_online} 路；支持 MJPEG 与定时图片画面",
                "deploy": "gunicorn 127.0.0.1:8000 · systemd 守护 · nginx 80 端口 · 边缘网关主动出站；SQLite 数据文件与 uploads 持久化",
            },
            "server_time": now_iso(),
        })

    # ---------------- 摄像头与视频
    @app.get("/uploads/<path:filename>")
    @login_required
    def uploaded_file(filename):
        resp = send_from_directory(app.config["UPLOAD_DIR"], filename)
        resp.headers["Cache-Control"] = "private, max-age=0, no-store"
        return resp

    @app.get("/api/cameras")
    def api_cameras():
        if request.args.get("view") == "screen":
            rows = screen_camera_rows()
            include_url = bool(session.get("user_id")) and has_permission("video:view")
            live_statuses = async_live_statuses()
            status_map = camera_status_map(rows, live_statuses)
            return ok([camera_payload(c, include_url, live_statuses.get(c["camera_id"]),
                                      status=status_map.get(c["camera_id"], 0)) for c in rows])
        raw_farm_id = request.args.get("farm_id")
        farm_id = request.args.get("farm_id", type=int)
        if raw_farm_id is not None and farm_id is None:
            return fail(42201, "farm_id 必须为整数", 422)
        if raw_farm_id in (None, "") or (farm_id or 0) <= 0:
            rows = query(
                "SELECT * FROM camera WHERE farm_id IN "
                "(SELECT farm_id FROM farm WHERE status=1 AND is_public=1) ORDER BY camera_id")
        else:
            _, err = require_farm_read(farm_id)
            if err:
                return err
            rows = query("SELECT * FROM camera WHERE farm_id=? ORDER BY camera_id", (farm_id,))
        include_url = bool(session.get("user_id")) and has_permission("video:view")
        live_statuses = async_live_statuses()
        status_map = camera_status_map(rows, live_statuses)
        return ok([camera_payload(c, include_url, live_statuses.get(c["camera_id"]),
                                  status=status_map.get(c["camera_id"], 0)) for c in rows])

    @app.get("/api/cameras/<int:camera_id>")
    def api_camera_detail(camera_id):
        camera = query_one("SELECT * FROM camera WHERE camera_id=?", (camera_id,))
        if not camera:
            return fail(40401, "摄像头不存在", 404)
        if not camera_readable(camera):
            return fail(40301, "无权访问该摄像头", 403)
        include_url = bool(session.get("user_id")) and has_permission("video:view")
        statuses = async_live_statuses()
        status_map = camera_status_map([camera], statuses)
        return ok(camera_payload(camera, include_url, statuses.get(camera_id),
                                 status=status_map.get(camera_id, 0)))

    @app.get("/api/cameras/<int:camera_id>/latest-frame")
    def api_camera_latest_frame(camera_id):
        camera = query_one("SELECT * FROM camera WHERE camera_id=?", (camera_id,))
        if not camera or camera_source_type(camera) != "upload":
            return fail(40401, "直传摄像头不存在", 404)
        if not camera_readable(camera):
            return fail(40301, "无权访问该摄像头", 403)
        try:
            data = latest_camera_frame_path(camera_id).read_bytes()
        except OSError:
            return fail(40404, "尚未收到摄像头画面", 404)
        resp = Response(data, content_type="image/jpeg")
        resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
        resp.headers["Content-Length"] = str(len(data))
        resp.headers["X-Camera-Online"] = "1" if camera_frame_fresh(camera) else "0"
        resp.headers["X-Frame-At"] = str(camera["last_frame_at"] or "")
        return resp

    @app.post("/api/device/cameras/<int:camera_id>/frame")
    def api_device_camera_frame(camera_id):
        camera = query_one("SELECT * FROM camera WHERE camera_id=?", (camera_id,))
        if not camera or camera_source_type(camera) != "upload" or not camera["device_token_hash"]:
            return fail(40401, "直传摄像头不存在或未启用", 404)
        auth = request.headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            token = auth[7:].strip()
        else:
            token = request.headers.get("X-Camera-Token", "").strip()
        expected = camera["device_token_hash"] or ""
        if not token or not hmac.compare_digest(
                camera_token_hash(token), expected):
            return fail(40103, "摄像头 Token 无效", 401)
        max_bytes = int(current_app.config["CAMERA_FRAME_MAX_BYTES"])
        if request.content_length is not None and request.content_length > max_bytes:
            return fail(41301, f"图像超过 {max_bytes} 字节", 413)
        data = request.get_data(cache=False)
        if not data:
            return fail(42201, "请求体为空，请直接发送 JPEG 原始字节", 422)
        if len(data) > max_bytes:
            return fail(41301, f"图像超过 {max_bytes} 字节", 413)
        if not data.startswith(b"\xff\xd8\xff"):
            return fail(42201, "仅支持 JPEG 图像（文件头应为 FFD8FF）", 422)

        live_mode = request.args.get("live") == "1"
        if live_mode:
            frame = camera_broker.publish(camera_id, data)
            camera_broker.mark_publisher(camera_id, request.remote_addr or "")
            if camera_broker.should_persist(camera_id, 5.0):
                try:
                    save_latest_camera_frame(camera_id, data)
                except Exception as exc:
                    app.logger.warning("保存直播摄像头最新帧失败 camera_id=%s: %s", camera_id, exc)
            # 心跳由 /api/cameras 读取时按内存帧判断，无需每帧写 SQLite。
            return ok({"camera_id": camera_id, "bytes": len(data),
                       "sequence": frame.sequence, "live": True})
        try:
            save_latest_camera_frame(camera_id, data)
        except OSError as exc:
            app.logger.warning("保存上传摄像头帧失败 camera_id=%s: %s", camera_id, exc)
            return fail(50001, "保存图像失败", 500)
        ts = now_iso()
        execute("UPDATE camera SET last_frame_at=?, status=1 WHERE camera_id=?", (ts, camera_id))
        return ok({"camera_id": camera_id, "bytes": len(data), "received_at": ts})

    def authenticate_camera_device(camera: dbx.Row) -> bool:
        auth = request.headers.get("Authorization", "")
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else \
            request.headers.get("X-Camera-Token", "").strip()
        expected = camera["device_token_hash"] or ""
        return bool(token and expected and hmac.compare_digest(
            camera_token_hash(token), expected))

    @app.post("/api/device/cameras/<int:camera_id>/batch")
    def api_device_camera_batch(camera_id):
        """电脑中继批量上传：请求体为连续的 [4 字节长度][JPEG]。

        每批建议 <= 25 帧；服务器逐帧广播，不把整批写磁盘或数据库。
        """
        camera = query_one("SELECT * FROM camera WHERE camera_id=?", (camera_id,))
        if not camera or camera_source_type(camera) != "upload" or not camera["device_token_hash"]:
            return fail(40401, "直传摄像头不存在或未启用", 404)
        if not authenticate_camera_device(camera):
            return fail(40103, "摄像头 Token 无效", 401)
        max_bytes = int(current_app.config["CAMERA_FRAME_MAX_BYTES"])
        max_batch = int(current_app.config.get("CAMERA_BATCH_MAX_BYTES", 8 * 1024 * 1024))
        if request.content_length is not None and request.content_length > max_batch:
            return fail(41301, "批量帧超过 8MB", 413)
        data = request.get_data(cache=False)
        if not data or len(data) > max_batch:
            return fail(41301 if data else 42201, "批量帧为空或超过 8MB", 413 if data else 422)

        count = 0
        offset = 0
        latest = None
        while offset + 4 <= len(data):
            length = int.from_bytes(data[offset:offset + 4], "big")
            offset += 4
            if length < 16 or length > max_bytes or offset + length > len(data):
                return fail(42201, f"第 {count + 1} 帧长度或边界无效", 422)
            frame_data = data[offset:offset + length]
            offset += length
            if not frame_data.startswith(b"\xff\xd8\xff"):
                return fail(42201, f"第 {count + 1} 帧不是 JPEG", 422)
            latest = camera_broker.publish(camera_id, frame_data)
            count += 1
        if offset != len(data) or count == 0:
            return fail(42201, "批量数据存在不完整帧", 422)

        camera_broker.mark_publisher(camera_id, request.remote_addr or "")
        if latest is not None and camera_broker.should_persist(camera_id, 5.0):
            try:
                save_latest_camera_frame(camera_id, latest.data)
            except Exception:
                pass
        return ok({"camera_id": camera_id, "frames": count,
                   "sequence": latest.sequence if latest else 0})

    @app.post("/api/device/cameras/<int:camera_id>/live")
    def api_device_camera_live(camera_id):
        camera = query_one("SELECT * FROM camera WHERE camera_id=?", (camera_id,))
        if not camera or camera_source_type(camera) != "upload" or not camera["device_token_hash"]:
            return fail(40401, "直传摄像头不存在或未启用", 404)
        if not authenticate_camera_device(camera):
            return fail(40103, "摄像头 Token 无效", 401)

        max_bytes = int(current_app.config["CAMERA_FRAME_MAX_BYTES"])
        camera_broker.mark_publisher(camera_id, request.remote_addr or "")

        def frames():
            stream = request.environ["wsgi.input"]
            received = 0

            def read_exact(length: int) -> bytes:
                chunks = []
                remaining = length
                while remaining > 0:
                    chunk = stream.read(remaining)
                    if not chunk:
                        break
                    chunks.append(chunk)
                    remaining -= len(chunk)
                return b"".join(chunks)

            try:
                # 先发送响应头，避免 gunicorn/nginx 等到第 100 帧才开始响应。
                yield b'{"code":0,"status":"connected"}\n'
                while True:
                    header = read_exact(4)
                    if not header:
                        break
                    if len(header) != 4:
                        break
                    length = int.from_bytes(header, "big")
                    if length < 16 or length > max_bytes:
                        current_app.logger.warning("bad live frame length camera=%s length=%s",
                                                   camera_id, length)
                        break
                    data = read_exact(length)
                    if len(data) != length:
                        break
                    if not data.startswith(b"\xff\xd8\xff") or not data.endswith(b"\xff\xd9"):
                        current_app.logger.warning("invalid jpeg camera=%s bytes=%s",
                                                   camera_id, len(data))
                        break
                    frame = camera_broker.publish(camera_id, data)
                    received += 1
                    if camera_broker.should_persist(camera_id, 1.0):
                        try:
                            save_latest_camera_frame(camera_id, data)
                            ts = now_iso()
                            execute(
                                "UPDATE camera SET last_frame_at=?, status=1 WHERE camera_id=?",
                                (ts, camera_id))
                        except Exception:
                            pass
                    if received == 1:
                        execute("UPDATE camera SET status=1 WHERE camera_id=?", (camera_id,))
                    # 每 300 帧更新一次数据库心跳，避免高帧率下频繁写 SQLite。
                    elif received % 300 == 0:
                        execute("UPDATE camera SET last_frame_at=?, status=1 WHERE camera_id=?",
                                (now_iso(), camera_id))
                    if received % 100 == 0:
                        yield b'{"code":0,"received":' + str(received).encode() + b'}\n'
                    else:
                        yield b""
            except (OSError, ValueError) as exc:
                current_app.logger.info("camera live ended id=%s received=%s err=%r",
                                         camera_id, received, exc)
            finally:
                camera_broker.clear_publisher(camera_id)

        return Response(stream_with_context(frames()), content_type="application/x-ndjson",
                        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @app.get("/api/cameras/<int:camera_id>/stream")
    def api_camera_stream(camera_id):
        camera = query_one("SELECT * FROM camera WHERE camera_id=?", (camera_id,))
        if not camera:
            return fail(40401, "摄像头不存在", 404)
        if not camera_readable(camera):
            return fail(40301, "无权访问该摄像头", 403)
        if camera_source_type(camera) == "upload":
            if not camera_live_active(camera_id):
                return fail(40401, "推流未连接；请使用最新帧接口", 404)

            def live_frames():
                boundary = "microfarmlive"
                camera_broker.add_viewer(camera_id, 1)
                sequence = 0
                try:
                    while True:
                        frame = camera_broker.wait_next(camera_id, sequence, timeout=15)
                        if frame is None:
                            # 15 秒无新帧时结束，由前端自动重连，避免永久挂占线程。
                            break
                        sequence = frame.sequence
                        # 单次 yield/单次 socket 写入，避免头部与帧体拆包触发延迟 ACK。
                        yield ((f"--{boundary}\r\nContent-Type: image/jpeg\r\n"
                                f"Content-Length: {len(frame.data)}\r\n\r\n").encode()
                               + frame.data + b"\r\n")
                finally:
                    camera_broker.add_viewer(camera_id, -1)

            resp = Response(stream_with_context(live_frames()),
                            content_type="multipart/x-mixed-replace; boundary=microfarmlive")
            resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
            resp.headers["X-Accel-Buffering"] = "no"
            resp.headers["X-Stream-Mode"] = "broker"
            return resp
        if not camera["stream_url"]:
            return fail(40401, "摄像头未配置视频流", 404)
        parsed_stream = urlparse(camera["stream_url"])
        if parsed_stream.scheme not in ("http", "https"):
            return fail(42201, "视频流地址格式不正确", 422)
        try:
            validate_camera_host(parsed_stream.hostname)
        except ValueError as exc:
            return fail(42201, str(exc), 422)

        limiter = current_app.camera_stream_limiter
        lease = limiter.acquire(camera_id)
        if lease is None:
            return fail(50302, "当前观看人数较多，请稍后重试", 503)

        req = urllib.request.Request(camera["stream_url"], headers={"User-Agent": "MicroFarm/1.0"})
        try:
            upstream = open_camera_url(req, timeout=4)
        except (urllib.error.URLError, OSError, ValueError):
            # 先确认抓拍仍可用；离线时立即结束，不能无限重试并占住工作线程。
            try:
                initial_data, _ = fetch_camera_image(camera, timeout=4)
            except Exception:
                limiter.release(lease)
                execute("UPDATE camera SET status=0 WHERE camera_id=?", (camera_id,))
                return fail(50301, "摄像头当前不可用，请检查设备或视频推流链路", 503)

            def generate_snapshot():
                try:
                    yield from snapshot_mjpeg_frames(
                        camera,
                        max_failures=current_app.config["CAMERA_SNAPSHOT_MAX_FAILURES"],
                        initial_data=initial_data,
                    )
                finally:
                    limiter.release(lease)

            resp = Response(stream_with_context(generate_snapshot()),
                            content_type="multipart/x-mixed-replace; boundary=microfarmframe")
            resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
            resp.headers["X-Accel-Buffering"] = "no"
            resp.headers["X-Stream-Mode"] = "snapshot"
            resp.call_on_close(lambda: limiter.release(lease))
            return resp

        execute("UPDATE camera SET status=1 WHERE camera_id=?", (camera_id,))
        content_type = upstream.headers.get("Content-Type") or \
            "multipart/x-mixed-replace; boundary=1221"

        def generate():
            try:
                while True:
                    chunk = upstream.read(4096)
                    if not chunk:
                        break
                    yield chunk
            except (OSError, ValueError):
                pass
            finally:
                try:
                    upstream.close()
                except Exception:
                    pass
                limiter.release(lease)

        resp = Response(stream_with_context(generate()), content_type=content_type)
        resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
        resp.headers["X-Accel-Buffering"] = "no"
        resp.call_on_close(lambda: limiter.release(lease))
        return resp

    @app.post("/api/cameras/<int:camera_id>/snapshot")
    @require_permission("video:view")
    def api_camera_snapshot(camera_id):
        camera = query_one("SELECT * FROM camera WHERE camera_id=?", (camera_id,))
        if not camera:
            return fail(40401, "摄像头不存在", 404)
        try:
            data, ctype = fetch_camera_image(camera)
        except Exception as exc:
            app.logger.warning("摄像头抓拍失败 camera_id=%s: %s", camera_id, exc)
            execute("UPDATE camera SET status=0 WHERE camera_id=?", (camera_id,))
            return fail(50301, "抓拍失败，摄像头暂不可用", 503)
        ext = detect_image_extension(data)
        if not ext:
            return fail(42201, "摄像头返回的不是有效 JPG/PNG 图像", 422)
        filename = random_upload_name(f"camera_{camera_id}_", ext)
        (Path(app.config["UPLOAD_DIR"]) / filename).write_bytes(data)
        ts = now_iso()
        record_id = execute(
            "INSERT INTO video_record (camera_id, file_path, start_time, end_time, file_size, status) "
            "VALUES (?,?,?,?,?,1)", (camera_id, filename, ts, ts, len(data)))
        execute("UPDATE camera SET status=1 WHERE camera_id=?", (camera_id,))
        audit("CAMERA_SNAPSHOT", "camera", str(camera_id), detail=filename)
        return ok({"record_id": record_id, "image_url": f"/uploads/{filename}",
                   "file_size": len(data), "created_at": ts})

    @app.get("/api/video-records")
    @require_permission("video:view")
    def api_video_records():
        camera_id = request.args.get("camera_id", type=int)
        sql = ("SELECT v.*, c.name AS camera_name FROM video_record v "
               "JOIN camera c ON c.camera_id=v.camera_id")
        args = []
        if camera_id:
            sql += " WHERE v.camera_id=?"
            args.append(camera_id)
        sql += " ORDER BY v.record_id DESC LIMIT 100"
        rows = query(sql, args)
        return ok([{**dict(r), "image_url": f"/uploads/{r['file_path']}"} for r in rows])

    @app.post("/api/cameras")
    @require_permission("device:edit")
    def api_create_camera():
        body = request.get_json(silent=True) or {}
        name = (body.get("name") or "").strip()
        source_type = (body.get("source_type") or "stream").strip().lower()
        raw_url = (body.get("stream_url") or "").strip()
        if not name:
            return fail(42201, "摄像头名称必填", 422)
        if source_type not in ("stream", "upload"):
            return fail(42201, "接入模式只能是 stream 或 upload", 422)
        token = None
        if source_type == "upload":
            stream_url = ""
            ip = ""
            token = new_camera_token()
            token_hash = camera_token_hash(token)
            resolution = body.get("resolution") or "ESP32 定时 JPEG"
            status = 0
        else:
            token_hash = None
            if raw_url:
                try:
                    stream_url = normalize_stream_url(raw_url)
                except ValueError as exc:
                    return fail(42201, str(exc), 422)
                dup = query_one("SELECT camera_id, name FROM camera WHERE stream_url=?", (stream_url,))
                if dup:
                    return fail(40901, f"该地址已被“{dup['name']}”使用", 409)
            else:
                stream_url = ""
            ip = urlparse(stream_url).hostname or ""
            resolution = body.get("resolution") or ("QVGA 320×240" if stream_url else "未接入")
            status = 0 if stream_url else 2
        try:
            farm_id = int(body.get("farm_id") or 1)
        except (TypeError, ValueError):
            return fail(42201, "farm_id 必须是整数", 422)
        _, err = require_farm_manage(farm_id)
        if err:
            return err
        camera_id = execute(
            "INSERT INTO camera (farm_id, name, ip, stream_url, resolution, status, source_type, "
            "device_token_hash) VALUES (?,?,?,?,?,?,?,?)",
            (farm_id, name, ip, stream_url, resolution, status, source_type, token_hash))
        audit("CAMERA_CREATE", "camera", str(camera_id), detail=f"source={source_type}")
        result = {"camera_id": camera_id, "source_type": source_type}
        if token:
            result.update({
                "upload_token": token,
                "upload_path": f"/api/device/cameras/{camera_id}/frame",
            })
        return ok(result)

    @app.put("/api/cameras/<int:camera_id>")
    @require_permission("device:edit")
    def api_update_camera(camera_id):
        camera = query_one("SELECT * FROM camera WHERE camera_id=?", (camera_id,))
        if not camera:
            return fail(40401, "摄像头不存在", 404)
        _, err = require_farm_manage(camera["farm_id"])
        if err:
            return err
        body = request.get_json(silent=True) or {}
        name = (body.get("name") or camera["name"]).strip()
        previous_type = camera_source_type(camera)
        source_type = (body.get("source_type") or previous_type).strip().lower()
        raw_url = (body.get("stream_url") if "stream_url" in body else camera["stream_url"]) or ""
        raw_url = str(raw_url).strip()
        if not name:
            return fail(42201, "摄像头名称必填", 422)
        if source_type not in ("stream", "upload"):
            return fail(42201, "接入模式只能是 stream 或 upload", 422)

        token = None
        if source_type == "upload":
            stream_url = ""
            ip = ""
            token_hash = camera["device_token_hash"]
            if previous_type != "upload" or not token_hash or body.get("rotate_token") is True:
                token = new_camera_token()
                token_hash = camera_token_hash(token)
            status = camera["status"] if previous_type == "upload" else 0
            resolution = body.get("resolution") or camera["resolution"] or "ESP32 定时 JPEG"
            execute(
                "UPDATE camera SET name=?, stream_url=?, ip=?, resolution=?, status=?, "
                "source_type=?, device_token_hash=? WHERE camera_id=?",
                (name, stream_url, ip, resolution, status, source_type, token_hash, camera_id))
        else:
            if raw_url:
                try:
                    stream_url = normalize_stream_url(raw_url)
                except ValueError as exc:
                    return fail(42201, str(exc), 422)
                dup = query_one("SELECT camera_id, name FROM camera WHERE stream_url=? AND camera_id<>?",
                                (stream_url, camera_id))
                if dup:
                    return fail(40901, f"该地址已被“{dup['name']}”使用", 409)
            else:
                stream_url = ""
            status = 2 if not stream_url else (
                0 if previous_type != "stream" or stream_url != camera["stream_url"] else camera["status"])
            resolution = body.get("resolution") or camera["resolution"]
            execute(
                "UPDATE camera SET name=?, stream_url=?, ip=?, resolution=?, status=?, "
                "source_type='stream', device_token_hash=NULL, last_frame_at=NULL WHERE camera_id=?",
                (name, stream_url, urlparse(stream_url).hostname or "", resolution, status, camera_id))
        audit("CAMERA_UPDATE", "camera", str(camera_id), detail=f"source={source_type}")
        result = {"camera_id": camera_id, "source_type": source_type}
        if token:
            result.update({
                "upload_token": token,
                "upload_path": f"/api/device/cameras/{camera_id}/frame",
            })
        return ok(result)

    @app.post("/api/cameras/<int:camera_id>/rotate-token")
    @require_permission("device:edit")
    def api_rotate_camera_token(camera_id):
        camera = query_one("SELECT * FROM camera WHERE camera_id=?", (camera_id,))
        if not camera:
            return fail(40401, "摄像头不存在", 404)
        _, err = require_farm_manage(camera["farm_id"])
        if err:
            return err
        if camera_source_type(camera) != "upload":
            return fail(42201, "只有 ESP32 直传摄像头需要 Token", 422)
        token = new_camera_token()
        execute("UPDATE camera SET device_token_hash=? WHERE camera_id=?",
                (camera_token_hash(token), camera_id))
        audit("CAMERA_TOKEN_ROTATE", "camera", str(camera_id))
        return ok({"camera_id": camera_id, "upload_token": token,
                   "upload_path": f"/api/device/cameras/{camera_id}/frame"})

    @app.delete("/api/cameras/<int:camera_id>")
    @require_permission("device:edit")
    def api_delete_camera(camera_id):
        camera = query_one("SELECT * FROM camera WHERE camera_id=?", (camera_id,))
        if not camera:
            return fail(40401, "摄像头不存在", 404)
        _, err = require_farm_manage(camera["farm_id"])
        if err:
            return err
        execute("DELETE FROM camera WHERE camera_id=?", (camera_id,))
        if camera_source_type(camera) == "upload":
            try:
                latest_camera_frame_path(camera_id).unlink(missing_ok=True)
            except OSError:
                pass
        audit("CAMERA_DELETE", "camera", str(camera_id))
        return ok({"camera_id": camera_id})

    # ---------------- 设备与采集
    @app.get("/api/devices")
    @login_required
    def api_devices():
        mark_stale_devices_offline()
        farm_id = optional_farm_id()
        farm_sql, farm_args, err = scoped_farm_clause("n.farm_id", farm_id)
        if err:
            return err
        rows = query("SELECT n.*, g.gateway_sn, g.status AS gateway_status FROM sensor_node n "
                     "JOIN gateway g ON g.gateway_id=n.gateway_id "
                     "WHERE 1=1" + farm_sql + " ORDER BY n.node_id", farm_args)
        return ok([dict(r) for r in rows])

    @app.get("/api/gateways")
    @login_required
    def api_gateways():
        mark_stale_devices_offline()
        farm_id = optional_farm_id()
        farm_sql, farm_args, err = scoped_farm_clause("farm_id", farm_id)
        if err:
            return err
        rows = query("SELECT * FROM gateway WHERE 1=1" + farm_sql + " ORDER BY gateway_id", farm_args)
        return ok([dict(r) for r in rows])

    @app.post("/api/gateways")
    @require_permission("device:edit")
    def api_create_gateway():
        body = request.get_json(silent=True) or {}
        sn = (body.get("gateway_sn") or "").strip()
        if not sn:
            return fail(42201, "网关编号必填", 422)
        try:
            farm_id = int(body.get("farm_id") or 1)
        except (TypeError, ValueError):
            return fail(42201, "farm_id 必须是整数", 422)
        _, err = require_farm_manage(farm_id)
        if err:
            return err
        if query_one("SELECT 1 FROM gateway WHERE gateway_sn=?", (sn,)):
            return fail(40901, "网关编号已存在", 409)
        gateway_id = execute(
            "INSERT INTO gateway (gateway_sn, model, firmware, ip, mac, status, last_heartbeat, farm_id) "
            "VALUES (?,?,?,?,?,0,?,?)",
            (sn, body.get("model") or "ESP32-S3", body.get("firmware") or "",
             body.get("ip") or "", body.get("mac") or None, now_iso(), farm_id))
        audit("GATEWAY_CREATE", "gateway", str(gateway_id), detail=sn)
        return ok({"gateway_id": gateway_id, "gateway_sn": sn})

    @app.put("/api/gateways/<int:gateway_id>")
    @require_permission("device:edit")
    def api_update_gateway(gateway_id):
        gateway = query_one("SELECT * FROM gateway WHERE gateway_id=?", (gateway_id,))
        if not gateway:
            return fail(40401, "网关不存在", 404)
        _, err = require_farm_manage(gateway["farm_id"])
        if err:
            return err
        body = request.get_json(silent=True) or {}
        status = int(body.get("status", gateway["status"]))
        if status not in (0, 1, 2):
            return fail(42201, "网关状态不合法", 422)
        execute("UPDATE gateway SET model=?, firmware=?, ip=?, mac=?, status=?, updated_at=? "
                "WHERE gateway_id=?",
                (body.get("model", gateway["model"]), body.get("firmware", gateway["firmware"]),
                 body.get("ip", gateway["ip"]), body.get("mac", gateway["mac"]),
                 status, now_iso(), gateway_id))
        audit("GATEWAY_UPDATE", "gateway", str(gateway_id))
        return ok({"gateway_id": gateway_id})

    @app.delete("/api/gateways/<int:gateway_id>")
    @require_permission("device:edit")
    def api_delete_gateway(gateway_id):
        gateway = query_one("SELECT * FROM gateway WHERE gateway_id=?", (gateway_id,))
        if not gateway:
            return fail(40401, "网关不存在", 404)
        _, err = require_farm_manage(gateway["farm_id"])
        if err:
            return err
        nodes = query_one("SELECT COUNT(*) AS c FROM sensor_node WHERE gateway_id=?", (gateway_id,))["c"]
        if nodes:
            return fail(40901, "网关下仍有节点，无法删除", 409)
        execute("DELETE FROM gateway WHERE gateway_id=?", (gateway_id,))
        audit("GATEWAY_DELETE", "gateway", str(gateway_id), detail=gateway["gateway_sn"])
        return ok({"gateway_id": gateway_id})

    @app.post("/api/devices")
    @require_permission("device:edit")
    def api_create_device():
        body = request.get_json(silent=True) or {}
        sn = (body.get("node_sn") or "").strip()
        node_type = (body.get("node_type") or "").strip()
        if not sn or not node_type:
            return fail(42201, "节点编号和类型必填", 422)
        try:
            gateway_id = int(body.get("gateway_id") or 1)
        except (TypeError, ValueError):
            return fail(42201, "gateway_id 必须是整数", 422)
        gateway = query_one("SELECT * FROM gateway WHERE gateway_id=?", (gateway_id,))
        if not gateway:
            return fail(40401, "网关不存在", 404)
        _, err = require_farm_manage(gateway["farm_id"])
        if err:
            return err
        if query_one("SELECT 1 FROM sensor_node WHERE node_sn=?", (sn,)):
            return fail(40901, "节点编号已存在", 409)
        node_id = execute(
            "INSERT INTO sensor_node (node_sn, node_type, mac, location, status, battery, rssi, "
            "last_heartbeat, gateway_id, farm_id) VALUES (?,?,?,?,0,?,?,?,?,?)",
            (sn, node_type, body.get("mac") or None, body.get("location") or "",
             body.get("battery"), body.get("rssi"), None, gateway["gateway_id"], gateway["farm_id"]))
        audit("DEVICE_CREATE", "sensor_node", str(node_id))
        return ok({"node_id": node_id, "node_sn": sn})

    @app.put("/api/devices/<int:node_id>")
    @require_permission("device:edit")
    def api_update_device(node_id):
        node = query_one("SELECT * FROM sensor_node WHERE node_id=?", (node_id,))
        if not node:
            return fail(40401, "节点不存在", 404)
        _, err = require_farm_manage(node["farm_id"])
        if err:
            return err
        body = request.get_json(silent=True) or {}
        execute("UPDATE sensor_node SET location=?, battery=?, rssi=?, status=?, updated_at=? WHERE node_id=?",
                (body.get("location", node["location"]), body.get("battery", node["battery"]),
                 body.get("rssi", node["rssi"]), int(body.get("status", node["status"])),
                 now_iso(), node_id))
        audit("DEVICE_UPDATE", "sensor_node", str(node_id))
        return ok({"node_id": node_id})

    @app.delete("/api/devices/<int:node_id>")
    @require_permission("device:edit")
    def api_delete_device(node_id):
        node = query_one("SELECT * FROM sensor_node WHERE node_id=?", (node_id,))
        if not node:
            return fail(40401, "节点不存在", 404)
        _, err = require_farm_manage(node["farm_id"])
        if err:
            return err
        execute("DELETE FROM sensor_node WHERE node_id=?", (node_id,))
        audit("DEVICE_DELETE", "sensor_node", str(node_id))
        return ok({"node_id": node_id})

    @app.get("/api/sensors")
    @login_required
    def api_sensors():
        farm_id = optional_farm_id()
        farm_sql, farm_args, err = scoped_farm_clause("n.farm_id", farm_id)
        if err:
            return err
        rows = query("SELECT s.*, n.node_sn, n.location FROM sensor s "
                     "JOIN sensor_node n ON n.node_id=s.node_id WHERE 1=1" + farm_sql +
                     " ORDER BY s.sensor_id", farm_args)
        return ok([dict(r) for r in rows])

    @app.put("/api/sensors/<int:sensor_id>")
    @require_permission("device:edit")
    def api_update_sensor(sensor_id):
        sensor = query_one("SELECT * FROM sensor WHERE sensor_id=?", (sensor_id,))
        if not sensor:
            return fail(40401, "传感器不存在", 404)
        node = query_one("SELECT * FROM sensor_node WHERE node_id=?", (sensor["node_id"],))
        if not node:
            return fail(40401, "节点不存在", 404)
        _, err = require_farm_manage(node["farm_id"])
        if err:
            return err
        body = request.get_json(silent=True) or {}
        period = int(body.get("period_min", sensor["period_min"]))
        if not 1 <= period <= 60:
            return fail(42201, "采集周期必须在 1～60 分钟", 422)
        execute("UPDATE sensor SET period_min=?, calibration_offset=?, status=? WHERE sensor_id=?",
                (period, float(body.get("calibration_offset", sensor["calibration_offset"])),
                 int(body.get("status", sensor["status"])), sensor_id))
        audit("SENSOR_UPDATE", "sensor", str(sensor_id))
        return ok({"sensor_id": sensor_id})

    @app.get("/api/devices/<sn>/commands")
    def api_device_commands(sn):
        auth_err = device_auth_failed()
        if auth_err:
            return auth_err
        node = query_one("SELECT * FROM sensor_node WHERE node_sn=?", (sn,))
        if not node:
            return fail(40401, "节点未注册", 404)
        tasks = query(
            "SELECT task_id, action, duration_sec, status, created_at FROM irrigation_task "
            "WHERE gateway_id=? AND status=0 ORDER BY task_id LIMIT 5", (node["gateway_id"],))
        return ok({"node_sn": sn, "server_time": now_iso(),
                   "commands": [dict(r) for r in tasks]})

    @app.post("/api/devices/<sn>/commands/<int:task_id>/ack")
    def api_device_ack_command(sn, task_id):
        auth_err = device_auth_failed()
        if auth_err:
            return auth_err
        node = query_one("SELECT * FROM sensor_node WHERE node_sn=?", (sn,))
        if not node:
            return fail(40401, "节点未注册", 404)
        task = query_one("SELECT * FROM irrigation_task WHERE task_id=? AND gateway_id=?",
                         (task_id, node["gateway_id"]))
        if not task:
            return fail(40401, "指令不存在", 404)
        body = request.get_json(silent=True) or {}
        state = body.get("status")
        ts = now_iso()
        result = (body.get("result") or "")[:200]
        if state == "running":
            execute("UPDATE irrigation_task SET status=2, started_at=?, result=? WHERE task_id=?",
                    (ts, result, task_id))
        elif state == "done":
            execute("UPDATE irrigation_task SET status=1, finished_at=?, result=? WHERE task_id=?",
                    (ts, result or "设备执行完成", task_id))
        elif state == "failed":
            execute("UPDATE irrigation_task SET status=3, finished_at=?, result=? WHERE task_id=?",
                    (ts, result or "设备执行失败", task_id))
        else:
            return fail(42201, "status 只能为 running / done / failed", 422)
        execute("INSERT INTO audit_log (user_id, action, object_type, object_id, ip, result, detail) "
                "VALUES (NULL,?,?,?,?,1,?)",
                ("DEVICE_COMMAND_ACK", "irrigation_task", str(task_id), request.remote_addr or "", state))
        return ok({"task_id": task_id, "state": state})

    @app.post("/api/devices/heartbeat")
    def api_heartbeat():
        auth_err = device_auth_failed()
        if auth_err:
            return auth_err
        body = request.get_json(silent=True) or {}
        sn = body.get("node_sn") or body.get("sn")
        node = query_one("SELECT * FROM sensor_node WHERE node_sn=?", (sn,))
        if not node:
            return fail(40401, "节点未注册", 404)
        ts = now_iso()
        execute("UPDATE sensor_node SET status=1, battery=?, rssi=?, last_heartbeat=? WHERE node_id=?",
                (int(body.get("battery", node["battery"] or 0)), int(body.get("rssi", node["rssi"] or 0)),
                 ts, node["node_id"]))
        execute("UPDATE gateway SET status=1, last_heartbeat=? WHERE gateway_id=?",
                (ts, node["gateway_id"]))
        return ok({"node_sn": sn, "server_time": ts})

    @app.post("/api/telemetry/batch")
    def api_telemetry():
        auth_err = device_auth_failed()
        if auth_err:
            return auth_err
        body = request.get_json(silent=True) or {}
        node_sn = body.get("node_sn")
        node = query_one("SELECT * FROM sensor_node WHERE node_sn=?", (node_sn,))
        if not node:
            return fail(40401, "节点未注册", 404)
        measurements = body.get("measurements", [])
        if not isinstance(measurements, list):
            return fail(42201, "measurements 必须是数组", 422)
        inserted = 0
        skipped = 0
        for item in measurements:
            if not isinstance(item, dict):
                skipped += 1
                continue
            sensor = query_one("SELECT * FROM sensor WHERE sensor_code=?", (item.get("sensor_code"),))
            if not sensor:
                skipped += 1
                continue
            try:
                value = float(item.get("value", 0))
            except (TypeError, ValueError):
                skipped += 1
                continue
            quality = int(item.get("quality", 0))
            if quality != 2 and sensor["range_min"] is not None and sensor["range_max"] is not None:
                if not (sensor["range_min"] <= value <= sensor["range_max"]):
                    quality = 2  # 超量程标记为可疑，不计入统计
            ts = item.get("ts") or now_iso()
            uid = f"{node_sn}:{sensor['sensor_code']}:{ts}"
            cur = get_db().execute(
                "INSERT INTO reading (reading_uid, sensor_id, node_id, farm_id, ts, value, unit, quality) "
                "SELECT ?,?,?,?,?,?,?,? WHERE NOT EXISTS (SELECT 1 FROM reading WHERE reading_uid=?)",
                (uid, sensor["sensor_id"], node["node_id"], node["farm_id"], ts,
                 value, sensor["unit"], quality, uid))
            inserted += 1 if cur.rowcount else 0
            skipped += 0 if cur.rowcount else 1
            if cur.rowcount and quality != 2:
                evaluate_threshold(node["farm_id"], sensor, node["node_id"], value, ts)
                trigger_auto_rules(node["farm_id"], sensor["sensor_code"], value)
        execute("UPDATE sensor_node SET status=1, battery=COALESCE(?, battery), rssi=COALESCE(?, rssi), "
                "last_heartbeat=? WHERE node_id=?",
                (body.get("battery"), body.get("rssi"), now_iso(), node["node_id"]))
        execute("UPDATE gateway SET status=1, last_heartbeat=? WHERE gateway_id=?",
                (now_iso(), node["gateway_id"]))
        get_db().commit()
        return ok({"inserted": inserted, "skipped": skipped, "seq": body.get("seq")})

    # ---------------- 控制
    def config_value(key: str, default: str = "") -> str:
        row = query_one("SELECT config_value FROM system_config WHERE config_key=?", (key,))
        return str(row["config_value"]) if row and row["config_value"] is not None else default

    def irrigation_level_guard(farm_id: int) -> str | None:
        """可选液位保护：仅当 system_config 配置了 irrigation.min_water_level > 0 时生效。"""
        try:
            minimum = float(config_value("irrigation.min_water_level", "0") or 0)
        except (TypeError, ValueError):
            minimum = 0.0
        if minimum <= 0:
            return None
        row = query_one(
            "SELECT r.value, r.ts FROM reading r JOIN sensor s ON s.sensor_id=r.sensor_id "
            "WHERE r.farm_id=? AND s.measure_type='water_level' AND r.quality<>2 "
            "ORDER BY r.ts DESC, r.reading_id DESC LIMIT 1", (farm_id,))
        if not row:
            return f"未获取到液位读数，已拒绝启动灌溉（要求不低于 {minimum}）"
        if float(row["value"]) < minimum:
            return f"当前液位 {round(float(row['value']), 2)} 低于安全下限 {minimum}，已拒绝启动灌溉"
        return None

    @app.post("/api/control/irrigation")
    @require_permission("irrigation:control")
    def api_irrigation():
        body = request.get_json(silent=True) or {}
        nonce = (body.get("nonce") or "").strip()
        action = body.get("action", "start")
        if not nonce:
            return fail(42201, "缺少 nonce，无法防止重复指令", 422)
        if action not in ("start", "stop"):
            return fail(42201, "action 只能为 start 或 stop", 422)
        try:
            gateway_id = int(body.get("gateway_id", 1))
        except (TypeError, ValueError):
            return fail(42201, "gateway_id 必须是整数", 422)
        gateway = query_one("SELECT * FROM gateway WHERE gateway_id=?", (gateway_id,))
        if not gateway:
            return fail(40401, "网关不存在", 404)
        _, err = require_farm_read(gateway["farm_id"])
        if err:
            return err
        if gateway["status"] != 1 or (gateway["last_heartbeat"] and
                                      parse_dt(gateway["last_heartbeat"]) < datetime.now() - timedelta(seconds=90)):
            return fail(50301, "网关离线，无法下发指令", 503)
        if query_one("SELECT 1 FROM irrigation_task WHERE nonce=?", (nonce,)):
            return fail(40901, "重复指令（nonce 已使用）", 409)
        if action == "start":
            guard = irrigation_level_guard(gateway["farm_id"])
            if guard:
                audit("IRRIGATION_REJECTED", "gateway", str(gateway["gateway_id"]),
                      result=0, detail=f"liquid_level: {guard}")
                return fail(40902, guard, 409)
        raw_duration = body.get("duration", 300)
        duration = int(raw_duration) if action == "start" and raw_duration is not None else None
        if action == "start" and (duration is None or not 1 <= duration <= 3600):
            return fail(42201, "start 时长必须在 1~3600 秒之间", 422)
        confirmed = bool(body.get("confirmed", True))
        task_id = execute(
            "INSERT INTO irrigation_task (farm_id, gateway_id, action, duration_sec, operator_id, status, nonce, started_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (gateway["farm_id"], gateway["gateway_id"], action, duration,
             session["user_id"], 0, nonce, None))
        audit("IRRIGATION_CONTROL", "gateway", str(gateway["gateway_id"]),
              detail=f"{action} {nonce} confirmed={confirmed}")
        return ok({"task_id": task_id, "status": "待设备执行", "confirmed": confirmed})

    @app.get("/api/irrigation/tasks")
    @login_required
    def api_irrigation_tasks():
        farm_id = optional_farm_id()
        farm_sql, farm_args, err = scoped_farm_clause("t.farm_id", farm_id)
        if err:
            return err
        rows = query(
            "SELECT t.*, u.name AS operator_name, g.gateway_sn FROM irrigation_task t "
            "LEFT JOIN sys_user u ON u.user_id=t.operator_id "
            "JOIN gateway g ON g.gateway_id=t.gateway_id "
            "WHERE 1=1" + farm_sql + " ORDER BY t.task_id DESC LIMIT 50", farm_args)
        return ok([dict(r) for r in rows])

    @app.post("/api/irrigation/tasks/<int:task_id>/cancel")
    @require_permission("irrigation:control")
    def api_cancel_irrigation(task_id):
        task = query_one("SELECT * FROM irrigation_task WHERE task_id=?", (task_id,))
        if not task:
            return fail(40401, "灌溉任务不存在", 404)
        _, err = require_farm_read(task["farm_id"])
        if err:
            return err
        if task["status"] not in (0, 2):
            return fail(40901, "当前任务状态不可取消", 409)
        execute("UPDATE irrigation_task SET status=4, finished_at=?, result='人工取消' WHERE task_id=?",
                (now_iso(), task_id))
        audit("IRRIGATION_CANCEL", "irrigation_task", str(task_id))
        return ok({"task_id": task_id, "status": 4})

    # ---------------- 阈值规则
    @app.get("/api/thresholds")
    @login_required
    def api_thresholds():
        farm_id = optional_farm_id()
        farm_sql, farm_args, err = scoped_farm_clause("farm_id", farm_id)
        if err:
            return err
        rows = query("SELECT * FROM threshold_rule WHERE 1=1" + farm_sql + " ORDER BY rule_id", farm_args)
        data = []
        for r in rows:
            item = dict(r)
            item["name"] = SCREEN_METRICS.get(r["metric"], (r["metric"], ""))[0]
            item["unit"] = SCREEN_METRICS.get(r["metric"], ("", ""))[1]
            data.append(item)
        return ok(data)

    @app.put("/api/thresholds/<int:rule_id>")
    @require_permission("farm:edit")
    def api_update_threshold(rule_id):
        rule = query_one("SELECT * FROM threshold_rule WHERE rule_id=?", (rule_id,))
        if not rule:
            return fail(40401, "阈值规则不存在", 404)
        _, err = require_farm_manage(rule["farm_id"])
        if err:
            return err
        body = request.get_json(silent=True) or {}
        try:
            min_value = body.get("min_value", rule["min_value"])
            max_value = body.get("max_value", rule["max_value"])
            min_value = None if min_value in (None, "") else float(min_value)
            max_value = None if max_value in (None, "") else float(max_value)
            consecutive = int(body.get("consecutive", rule["consecutive"]))
            notify_level = int(body.get("notify_level", rule["notify_level"]))
        except (TypeError, ValueError):
            return fail(42201, "阈值参数格式不正确", 422)
        if min_value is not None and max_value is not None and min_value >= max_value:
            return fail(42201, "下限必须小于上限", 422)
        if not 1 <= consecutive <= 10 or notify_level not in (1, 2, 3):
            return fail(42201, "连续次数或告警等级不合法", 422)
        execute("UPDATE threshold_rule SET min_value=?, max_value=?, consecutive=?, notify_level=?, enabled=? "
                "WHERE rule_id=?",
                (min_value, max_value, consecutive, notify_level,
                 int(body.get("enabled", rule["enabled"])), rule_id))
        audit("THRESHOLD_UPDATE", "threshold_rule", str(rule_id))
        return ok({"rule_id": rule_id})

    @app.post("/api/thresholds")
    @require_permission("farm:edit")
    def api_create_threshold():
        body = request.get_json(silent=True) or {}
        try:
            farm_id = int(body.get("farm_id") or 1)
        except (TypeError, ValueError):
            return fail(42201, "farm_id 必须是整数", 422)
        metric = (body.get("metric") or "").strip()
        if metric not in SCREEN_METRICS:
            return fail(42201, "指标类型不存在", 422)
        _, err = require_farm_manage(farm_id)
        if err:
            return err
        try:
            min_value = body.get("min_value")
            max_value = body.get("max_value")
            min_value = None if min_value in (None, "") else float(min_value)
            max_value = None if max_value in (None, "") else float(max_value)
            consecutive = int(body.get("consecutive", 3))
            notify_level = int(body.get("notify_level", 2))
        except (TypeError, ValueError):
            return fail(42201, "阈值参数格式不正确", 422)
        if min_value is None and max_value is None:
            return fail(42201, "至少填写下限或上限", 422)
        if min_value is not None and max_value is not None and min_value >= max_value:
            return fail(42201, "下限必须小于上限", 422)
        if not 1 <= consecutive <= 10 or notify_level not in (1, 2, 3):
            return fail(42201, "连续次数或告警等级不合法", 422)
        if query_one("SELECT 1 FROM threshold_rule WHERE farm_id=? AND metric=?", (farm_id, metric)):
            return fail(40901, "该园区此指标阈值规则已存在", 409)
        rule_id = execute(
            "INSERT INTO threshold_rule (farm_id, metric, min_value, max_value, consecutive, notify_level, enabled) "
            "VALUES (?,?,?,?,?,?,?)",
            (farm_id, metric, min_value, max_value, consecutive, notify_level,
             int(body.get("enabled", 1))))
        audit("THRESHOLD_CREATE", "threshold_rule", str(rule_id), detail=metric)
        return ok({"rule_id": rule_id})

    @app.delete("/api/thresholds/<int:rule_id>")
    @require_permission("farm:edit")
    def api_delete_threshold(rule_id):
        rule = query_one("SELECT * FROM threshold_rule WHERE rule_id=?", (rule_id,))
        if not rule:
            return fail(40401, "阈值规则不存在", 404)
        _, err = require_farm_manage(rule["farm_id"])
        if err:
            return err
        execute("DELETE FROM threshold_rule WHERE rule_id=?", (rule_id,))
        audit("THRESHOLD_DELETE", "threshold_rule", str(rule_id), detail=rule["metric"])
        return ok({"rule_id": rule_id})

    # ---------------- 告警
    @app.get("/api/alarms")
    @login_required
    def api_alarms():
        farm_id = optional_farm_id()
        status = request.args.get("status")
        farm_sql, farm_args, err = scoped_farm_clause("a.farm_id", farm_id)
        if err:
            return err
        sql = ("SELECT a.*, n.node_sn FROM alarm a LEFT JOIN sensor_node n ON n.node_id=a.node_id "
               "WHERE 1=1" + farm_sql)
        args = list(farm_args)
        if status is not None:
            sql += " AND a.status=?"
            args.append(int(status))
        sql += " ORDER BY a.created_at DESC LIMIT 50"
        return ok([dict(r) for r in query(sql, args)])

    def alarm_action_permission(fn):
        @wraps(fn)
        @require_permission("alarm:ack")
        def wrapper(*args, **kwargs):
            return fn(*args, **kwargs)
        return wrapper

    @app.post("/api/alarms/<int:alarm_id>/ack")
    @alarm_action_permission
    def api_ack_alarm(alarm_id):
        alarm = query_one("SELECT * FROM alarm WHERE alarm_id=?", (alarm_id,))
        if not alarm:
            return fail(40401, "告警不存在", 404)
        _, err = require_farm_read(alarm["farm_id"])
        if err:
            return err
        if alarm["status"] != 0:
            return fail(40901, "告警已确认或已关闭", 409)
        execute("UPDATE alarm SET status=1, acknowledged_by=?, acknowledged_at=? WHERE alarm_id=?",
                (session["user_id"], now_iso(), alarm_id))
        audit("ALARM_ACK", "alarm", str(alarm_id))
        return ok({"alarm_id": alarm_id, "status": 1})

    @app.post("/api/alarms/<int:alarm_id>/close")
    @alarm_action_permission
    def api_close_alarm(alarm_id):
        alarm = query_one("SELECT * FROM alarm WHERE alarm_id=?", (alarm_id,))
        if not alarm:
            return fail(40401, "告警不存在", 404)
        _, err = require_farm_read(alarm["farm_id"])
        if err:
            return err
        if alarm["status"] == 0:
            execute("UPDATE alarm SET acknowledged_by=COALESCE(acknowledged_by, ?), "
                    "acknowledged_at=COALESCE(acknowledged_at, ?), status=2, closed_at=? WHERE alarm_id=?",
                    (session["user_id"], now_iso(), now_iso(), alarm_id))
        else:
            execute("UPDATE alarm SET status=2, closed_at=COALESCE(closed_at, ?) WHERE alarm_id=?",
                    (now_iso(), alarm_id))
        audit("ALARM_CLOSE", "alarm", str(alarm_id))
        return ok({"alarm_id": alarm_id, "status": 2})

    # ---------------- 病虫害识别
    @app.post("/api/pest/analyze")
    @require_permission("pest:analyze")
    def api_pest():
        file = request.files.get("image")
        camera_id = request.form.get("camera_id", type=int)
        farm_id = request.form.get("farm_id", 1, type=int)
        if file and file.filename:
            data = file.read()
            if not data:
                return fail(42201, "图片为空或超过 10MB", 422)
            ext = detect_image_extension(data)
            if not ext:
                return fail(42201, "仅支持有效的 JPG/PNG 图片", 422)
            name = file.filename.lower()
            filename = random_upload_name("", ext)
        elif camera_id:
            camera = query_one("SELECT * FROM camera WHERE camera_id=?", (camera_id,))
            if not camera:
                return fail(40401, "摄像头不存在", 404)
            farm_id = camera["farm_id"]
            _, err = require_farm_read(farm_id)
            if err:
                return err
            try:
                data, ctype = fetch_camera_image(camera)
            except Exception as exc:
                app.logger.warning("病虫害识别抓拍失败 camera_id=%s: %s", camera_id, exc)
                return fail(50301, "摄像头抓拍失败，请稍后重试", 503)
            ext = ".png" if "png" in ctype else ".jpg"
            name = f"camera_{camera_id}{ext}".lower()
            filename = random_upload_name(f"pest_{camera_id}_", ext)
        else:
            return fail(42201, "请上传 JPG/PNG 图片，或选择摄像头抓拍", 422)
        if not camera_id:
            _, err = require_farm_read(farm_id)
            if err:
                return err
        if not data or len(data) > 10 * 1024 * 1024:
            return fail(42201, "图片为空或超过 10MB", 422)
        (Path(app.config["UPLOAD_DIR"]) / filename).write_bytes(data)
        if "early" in name or "blight" in name:
            pest_type, severity, confidence = "早疫病", 3, 0.91
        elif "leaf" in name or "spot" in name:
            pest_type, severity, confidence = "叶斑病", 2, 0.72
        else:
            pest_type, severity, confidence = "健康", 1, 0.55
        report_id = execute(
            "INSERT INTO pest_report (farm_id, camera_id, image_path, pest_type, severity, confidence, "
            "suggestion, status, model_version) VALUES (?,?,?,?,?,?,?,?,?)",
            (farm_id, camera_id, filename, pest_type, severity, confidence,
             "建议清除病叶并隔离观察", 0, "v1.0-demo"))
        if confidence >= 0.80:
            execute("INSERT INTO alarm (farm_id, node_id, alarm_type, level, threshold_value, current_value, status, message) "
                    "VALUES (?,?,?,?,?,?,?,?)",
                    (farm_id, None, "PEST_HIGH", 3, 0.8, confidence, 0,
                     f"识别到{pest_type}，置信度 {confidence}，报告 #{report_id}"))
        audit("PEST_ANALYZE", "pest_report", str(report_id))
        return ok({"report_id": report_id, "pest_type": pest_type, "severity": severity,
                   "confidence": confidence, "status": 0,
                   "image_url": f"/uploads/{filename}", "camera_id": camera_id})

    @app.get("/api/pest/reports")
    @login_required
    def api_pest_reports():
        farm_id = optional_farm_id()
        farm_sql, farm_args, err = scoped_farm_clause("p.farm_id", farm_id)
        if err:
            return err
        rows = query("SELECT p.*, c.name AS camera_name FROM pest_report p "
                     "LEFT JOIN camera c ON c.camera_id=p.camera_id "
                     "WHERE 1=1" + farm_sql + " ORDER BY p.report_id DESC LIMIT 100", farm_args)
        return ok([{**dict(r), "image_url": f"/uploads/{r['image_path']}"} for r in rows])


    # ---------------- 农事扩展：批次 / 记录 / 自动规则 / 通知 / 天气 / 日报 / 抓拍
    @app.get("/ops")
    def ops_page():
        if not session.get("user_id"):
            return redirect("/login")
        return render_template("ops.html")

    @app.get("/api/crops")
    @login_required
    def api_crops():
        farm_id = optional_farm_id()
        farm_sql, farm_args, err = scoped_farm_clause("farm_id", farm_id)
        if err:
            return err
        rows = query("SELECT * FROM crop_batch WHERE 1=1" + farm_sql + " ORDER BY batch_id DESC", farm_args)
        return ok([dict(r) for r in rows])

    @app.post("/api/crops")
    @require_permission("farm:edit")
    def api_create_crop():
        body = request.get_json(silent=True) or {}
        name = (body.get("name") or "").strip()
        if not name:
            return fail(42201, "批次名称必填", 422)
        try:
            area = float(body.get("area")) if body.get("area") not in (None, "") else None
        except (TypeError, ValueError):
            return fail(42201, "面积格式不正确", 422)
        try:
            farm_id = int(body.get("farm_id", 1))
        except (TypeError, ValueError):
            return fail(42201, "farm_id 必须是整数", 422)
        _, err = require_farm_manage(farm_id)
        if err:
            return err
        bid = execute(
            "INSERT INTO crop_batch (farm_id, name, variety, plot, area, planted_on, expected_harvest, status) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (farm_id, name, (body.get("variety") or "").strip(),
             (body.get("plot") or "").strip(), area,
             (body.get("planted_on") or "").strip() or None,
             (body.get("expected_harvest") or "").strip() or None,
             (body.get("status") or "growing").strip()))
        audit("CROP_CREATE", "crop_batch", str(bid))
        return ok({"batch_id": bid})

    @app.delete("/api/crops/<int:batch_id>")
    @require_permission("farm:edit")
    def api_delete_crop(batch_id):
        crop = query_one("SELECT * FROM crop_batch WHERE batch_id=?", (batch_id,))
        if not crop:
            return fail(40401, "批次不存在", 404)
        _, err = require_farm_manage(crop["farm_id"])
        if err:
            return err
        execute("DELETE FROM crop_batch WHERE batch_id=?", (batch_id,))
        audit("CROP_DELETE", "crop_batch", str(batch_id))
        return ok({"batch_id": batch_id})

    @app.get("/api/records")
    @login_required
    def api_records():
        farm_id = optional_farm_id()
        farm_sql, farm_args, err = scoped_farm_clause("r.farm_id", farm_id)
        if err:
            return err
        rows = query("SELECT r.*, u.name AS operator_name, c.name AS batch_name FROM farm_record r "
                     "LEFT JOIN sys_user u ON u.user_id=r.operator_id "
                     "LEFT JOIN crop_batch c ON c.batch_id=r.batch_id "
                     "WHERE 1=1" + farm_sql + " ORDER BY r.record_id DESC LIMIT 100", farm_args)
        return ok([dict(r) for r in rows])

    @app.post("/api/records")
    @require_permission("farm:edit")
    def api_create_record():
        body = request.get_json(silent=True) or {}
        rtype = (body.get("record_type") or "其他").strip()
        detail = (body.get("detail") or "").strip()
        if not detail:
            return fail(42201, "记录内容必填", 422)
        try:
            farm_id = int(body.get("farm_id", 1))
        except (TypeError, ValueError):
            return fail(42201, "farm_id 必须是整数", 422)
        _, err = require_farm_manage(farm_id)
        if err:
            return err
        rid = execute(
            "INSERT INTO farm_record (farm_id, batch_id, record_type, detail, operator_id) VALUES (?,?,?,?,?)",
            (farm_id, body.get("batch_id") or None, rtype, detail, session["user_id"]))
        audit("FARM_RECORD_CREATE", "farm_record", str(rid))
        return ok({"record_id": rid})

    @app.get("/api/rules")
    @login_required
    def api_rules():
        farm_id = optional_farm_id()
        farm_sql, farm_args, err = scoped_farm_clause("farm_id", farm_id)
        if err:
            return err
        rows = query("SELECT * FROM auto_rule WHERE 1=1" + farm_sql + " ORDER BY rule_id DESC", farm_args)
        return ok([dict(r) for r in rows])

    @app.post("/api/rules")
    @require_permission("farm:edit")
    def api_create_rule():
        body = request.get_json(silent=True) or {}
        name = (body.get("name") or "").strip()
        sensor_code = (body.get("sensor_code") or "").strip()
        op = body.get("op") or "<"
        try:
            threshold = float(body.get("threshold"))
            duration = int(body.get("duration_sec") or 300)
            cooldown = int(body.get("cooldown_sec") or 1800)
        except (TypeError, ValueError):
            return fail(42201, "阈值/时长格式不正确", 422)
        if not name or not sensor_code or op not in ("<", ">"):
            return fail(42201, "名称、传感器、比较符必填", 422)
        sensor = query_one("SELECT s.*, n.farm_id FROM sensor s JOIN sensor_node n ON n.node_id=s.node_id "
                           "WHERE s.sensor_code=?", (sensor_code,))
        if not sensor:
            return fail(42201, "传感器编号不存在", 422)
        try:
            farm_id = int(body.get("farm_id", 1))
        except (TypeError, ValueError):
            return fail(42201, "farm_id 必须是整数", 422)
        if sensor["farm_id"] != farm_id:
            return fail(42201, "传感器不属于该园区", 422)
        _, err = require_farm_manage(farm_id)
        if err:
            return err
        if not 1 <= duration <= 3600 or cooldown < 30:
            return fail(42201, "灌溉时长 1~3600 秒，冷却时间至少 30 秒", 422)
        rid = execute(
            "INSERT INTO auto_rule (farm_id, name, sensor_code, op, threshold, duration_sec, cooldown_sec) "
            "VALUES (?,?,?,?,?,?,?)",
            (farm_id, name, sensor_code, op, threshold, duration, cooldown))
        audit("AUTO_RULE_CREATE", "auto_rule", str(rid))
        return ok({"rule_id": rid})

    @app.put("/api/rules/<int:rule_id>")
    @require_permission("farm:edit")
    def api_update_rule(rule_id):
        rule = query_one("SELECT * FROM auto_rule WHERE rule_id=?", (rule_id,))
        if not rule:
            return fail(40401, "规则不存在", 404)
        _, err = require_farm_manage(rule["farm_id"])
        if err:
            return err
        body = request.get_json(silent=True) or {}
        enabled = int(body.get("enabled", rule["enabled"]))
        execute("UPDATE auto_rule SET enabled=? WHERE rule_id=?", (enabled, rule_id))
        audit("AUTO_RULE_UPDATE", "auto_rule", str(rule_id), detail=f"enabled={enabled}")
        return ok({"rule_id": rule_id, "enabled": enabled})

    @app.delete("/api/rules/<int:rule_id>")
    @require_permission("farm:edit")
    def api_delete_rule(rule_id):
        rule = query_one("SELECT * FROM auto_rule WHERE rule_id=?", (rule_id,))
        if not rule:
            return fail(40401, "规则不存在", 404)
        _, err = require_farm_manage(rule["farm_id"])
        if err:
            return err
        execute("DELETE FROM auto_rule WHERE rule_id=?", (rule_id,))
        audit("AUTO_RULE_DELETE", "auto_rule", str(rule_id))
        return ok({"rule_id": rule_id})

    @app.get("/api/notifications")
    @login_required
    def api_notifications():
        farm_id = optional_farm_id()
        farm_sql, farm_args, err = scoped_farm_clause("farm_id", farm_id)
        if err:
            return err
        rows = query("SELECT * FROM notification WHERE 1=1" + farm_sql + " ORDER BY notice_id DESC LIMIT 50",
                     farm_args)
        return ok([dict(r) for r in rows])

    @app.post("/api/notifications/<int:notice_id>/read")
    @login_required
    def api_read_notification(notice_id):
        notice = query_one("SELECT * FROM notification WHERE notice_id=?", (notice_id,))
        if not notice:
            return fail(40401, "通知不存在", 404)
        _, err = require_farm_read(notice["farm_id"])
        if err:
            return err
        execute("UPDATE notification SET read_at=? WHERE notice_id=?", (now_iso(), notice_id))
        return ok({"notice_id": notice_id})

    @app.get("/api/weather")
    @login_required
    def api_weather():
        farm_id = optional_farm_id() or 1
        farm, err = require_farm_read(farm_id)
        if err:
            return err
        lat = farm["latitude"] if farm["latitude"] is not None else 30.67
        lon = farm["longitude"] if farm["longitude"] is not None else 104.06
        return ok(get_weather(float(lat), float(lon), farm_id))

    @app.get("/api/report/daily")
    @login_required
    def api_report_daily():
        farm_id = optional_farm_id()
        if farm_id is not None:
            _, err = require_farm_read(farm_id)
            if err:
                return err
        elif accessible_farm_ids() is not None:
            return fail(42201, "请指定可访问的园区 farm_id", 422)
        day = (request.args.get("date") or date.today().isoformat()).strip()
        return ok(build_daily_report(farm_id, day))

    @app.get("/api/report/daily.csv")
    @login_required
    def api_report_daily_csv():
        farm_id = optional_farm_id()
        if farm_id is not None:
            _, err = require_farm_read(farm_id)
            if err:
                return err
        elif accessible_farm_ids() is not None:
            return fail(42201, "请指定可访问的园区 farm_id", 422)
        day = (request.args.get("date") or date.today().isoformat()).strip()
        rep = build_daily_report(farm_id, day)
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["统计日期", day])
        w.writerow(["指标", "数值"])
        for k, v in rep.get("summary", {}).items():
            w.writerow([k, v])
        w.writerow([])
        w.writerow(["传感器", "单位", "条数", "平均", "最小", "最大"])
        for item in rep.get("sensors", []):
            w.writerow([item["name"], item["unit"], item["count"], item["avg"], item["min"], item["max"]])
        out = buf.getvalue().encode("utf-8-sig")
        return Response(out, mimetype="text/csv",
                        headers={"Content-Disposition": f"attachment; filename=farm_report_{day}.csv"})

    @app.post("/api/snapshots/now")
    @require_permission("video:view")
    def api_snapshots_now():
        return ok({"count": snapshot_all_cameras(app)})

    # ---------------- 模拟采集（演示与回归）
    SIMULATE_RANGES = {
        "S-01": (19.0, 22.5), "S-02": (42.0, 50.0), "S-03": (5.1, 5.6),
        "S-04": (18.0, 23.0), "S-05": (58.0, 72.0), "S-06": (28000, 42000),
        "S-07": (3.2, 5.6), "S-08": (120, 180), "S-09": (90, 120),
        "S-10": (22, 30), "S-11": (130, 160), "S-12": (1.4, 2.2),
        "S-13": (10, 28),
    }

    @app.post("/api/simulate")
    @login_required
    def api_simulate():
        if not (has_permission("farm:edit") or has_permission("irrigation:control")):
            return fail(40301, "无权限触发模拟采集", 403)
        body = request.get_json(silent=True) or {}
        try:
            farm_id = int(body.get("farm_id") or optional_farm_id() or 1)
        except (TypeError, ValueError):
            return fail(42201, "farm_id 必须是整数", 422)
        farm, err = require_farm_read(farm_id)
        if err:
            return err
        rows = query(
            "SELECT s.*, n.node_sn, n.node_id, n.farm_id FROM sensor s "
            "JOIN sensor_node n ON n.node_id=s.node_id "
            "WHERE n.farm_id=? AND s.status=1 ORDER BY s.sensor_id", (farm_id,))
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:23]
        inserted = skipped = 0
        for sensor in rows:
            if sensor["sensor_code"] not in SIMULATE_RANGES or sensor["measure_type"] == "rainfall_hourly":
                continue
            low, high = SIMULATE_RANGES[sensor["sensor_code"]]
            value = round(random.uniform(low, high), 2)
            uid = f"{sensor['node_sn']}:{sensor['sensor_code']}:{ts}"
            cur = get_db().execute(
                "INSERT INTO reading (reading_uid, sensor_id, node_id, farm_id, ts, value, unit, quality) "
                "SELECT ?,?,?,?,?,?,?,0 WHERE NOT EXISTS (SELECT 1 FROM reading WHERE reading_uid=?)",
                (uid, sensor["sensor_id"], sensor["node_id"], sensor["farm_id"], ts,
                 value, sensor["unit"], uid))
            if cur.rowcount:
                inserted += 1
                evaluate_threshold(farm_id, sensor, sensor["node_id"], value, ts)
                trigger_auto_rules(farm_id, sensor["sensor_code"], value)
            else:
                skipped += 1
        ts_iso = now_iso()
        execute("UPDATE sensor_node SET status=1, last_heartbeat=? WHERE farm_id=?", (ts_iso, farm_id))
        execute("UPDATE gateway SET status=1, last_heartbeat=? WHERE farm_id=?", (ts_iso, farm_id))
        get_db().commit()
        audit("SIMULATE_COLLECT", "farm", str(farm_id), detail=f"inserted={inserted} skipped={skipped}")
        return ok({"farm_id": farm_id, "inserted": inserted, "skipped": skipped, "ts": ts})

    # ---------------- 系统配置与备份
    @app.get("/api/system-config")
    @require_permission("user:manage")
    def api_system_config():
        rows = query("SELECT * FROM system_config ORDER BY config_key")
        return ok([dict(r) for r in rows])

    @app.put("/api/system-config/<path:config_key>")
    @require_permission("user:manage")
    def api_update_system_config(config_key):
        key = (config_key or "").strip()
        parts = key.split(".")
        allowed = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
        if (not key or len(key) > 80 or any(not part or any(c not in allowed for c in part)
                                           for part in parts)):
            return fail(42201, "配置项名称不合法", 422)
        body = request.get_json(silent=True) or {}
        if "value" not in body and "config_value" not in body:
            return fail(42201, "缺少配置值", 422)
        value = body.get("value", body.get("config_value"))
        value = "" if value is None else str(value).strip()
        if len(value) > 500:
            return fail(42201, "配置值过长", 422)
        existing = query_one("SELECT * FROM system_config WHERE config_key=?", (key,))
        if existing:
            execute("UPDATE system_config SET config_value=?, updated_at=? WHERE config_key=?",
                    (value, now_iso(), key))
        else:
            execute("INSERT INTO system_config (config_key, config_value, description, updated_at) "
                    "VALUES (?,?,?,?)", (key, value, str(body.get("description") or ""), now_iso()))
        audit("SYSTEM_CONFIG_UPDATE", "system_config", key, detail=f"value={value}")
        return ok({"config_key": key, "config_value": value})

    @app.get("/api/system/backup")
    @require_permission("user:manage")
    def api_system_backup():
        backend = str(current_app.config.get("DB_BACKEND", "sqlite")).lower()
        if backend != "sqlite":
            return fail(42201, "当前数据库后端不支持在线文件备份，请使用数据库自带备份工具", 422)
        source_path = Path(str(current_app.config.get("DB_PATH") or (BASE_DIR / "microfarm.db")))
        if not source_path.is_absolute():
            source_path = BASE_DIR / source_path
        if not source_path.is_file():
            return fail(40401, "数据库文件不存在", 404)
        tmp = tempfile.NamedTemporaryFile(prefix="microfarm_backup_", suffix=".db", delete=False)
        tmp.close()
        try:
            src = sqlite3.connect(str(source_path))
            dst = sqlite3.connect(tmp.name)
            try:
                src.backup(dst)
            finally:
                dst.close()
                src.close()
            audit("SYSTEM_BACKUP", "database", "sqlite", detail=source_path.name)
            return send_file(tmp.name, as_attachment=True,
                             download_name=f"microfarm_backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db",
                             mimetype="application/octet-stream")
        except Exception:
            try:
                os.unlink(tmp.name)
            except OSError:
                pass
            raise

    # ---------------- 审计
    @app.get("/api/audit-logs")
    @require_permission("audit:view")
    def api_audit():
        where, args = audit_filters()
        limit = min(max(request.args.get("limit", 100, type=int) or 100, 1), 1000)
        rows = query("SELECT a.*, u.username FROM audit_log a LEFT JOIN sys_user u ON u.user_id=a.user_id"
                     + where + " ORDER BY a.log_id DESC LIMIT ?", tuple(args + [limit]))
        return ok([dict(r) for r in rows])


if __name__ == "__main__":
    app = create_app()
    # 默认 5001，避免与本机其他课程项目（常占用 5000）冲突；
    # 可用环境变量 PORT 或命令行参数覆盖，例如 python app.py 5002
    port = int(os.environ.get("PORT") or (sys.argv[1] if len(sys.argv) > 1 else 5001))
    print("=" * 56)
    print(f" 微农云智原型已启动：http://127.0.0.1:{port}")
    print(f" 环境监测大屏：http://127.0.0.1:{port}/screen")
    print("=" * 56)
    app.run(host="0.0.0.0", port=port, debug=False, threaded=True)
