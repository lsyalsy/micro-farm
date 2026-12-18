#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""micro-farm 边缘网关（最小实现，仅依赖 Python 3.9+ 标准库）。

职责：
  1. 监听与云端一致的设备接口：
       POST /api/devices/heartbeat
       POST /api/telemetry/batch
  2. 收到后先落本地 SQLite 队列（WAL + synchronous=FULL），立即向设备返回 code=0；
  3. 后台线程按 seq 严格顺序转发到云端，失败指数退避重试，恢复后按序补传；
  4. msg_id 幂等：客户端可通过 X-Msg-Id 请求头或 JSON 内 msg_id 字段提供，
     未提供时由网关生成；转发时通过 X-Msg-Id / X-Gateway-Seq 请求头带给云端；
  5. GET /health 返回队列积压、重连次数等；GET / 提供可视状态页；GET /api/queue 最近消息；
  6. 其余 /api/ 路径（指令轮询、回执、/api/cameras 等）为可选直通代理，不进入队列。

配置来源（后者覆盖前者）：内置默认值 < config.yaml < 环境变量 < 命令行参数。
"""
from __future__ import annotations

import argparse
import hmac
import json
import os
import posixpath
import random
import signal
import sqlite3
import sys
import threading
import time
import uuid
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

BASE_DIR = Path(__file__).resolve().parent
TZ = timezone(timedelta(hours=8))

# 需要落库排队转发的设备接口（与云端路径完全一致）
QUEUE_PATHS = ("/api/devices/heartbeat", "/api/telemetry/batch")
MAX_BODY_BYTES = 1 * 1024 * 1024  # 单条设备报文上限 1 MiB

DEFAULT_CONFIG = {
    "listen": {"host": "0.0.0.0", "port": 8080},
    "cloud": {
        "base_url": "http://8.210.39.250",
        "timeout_sec": 5.0,
        "send_interval_sec": 0.02,
        "passthrough": True,
        "passthrough_timeout_sec": 4.0,
        "passthrough_prefixes": ["/api/devices/", "/api/cameras"],
        "device_token": "",
    },
    "retry": {"base_sec": 1.0, "max_sec": 30.0, "jitter": 0.1},
    "storage": {
        "db_path": "data/queue.db",
        "max_rows": 5000,
        "max_pending": 2000,
        "retention_sec": 7 * 86400,
    },
    "status": {"recent_limit": 20},
    "auth": {"token": ""},
}

ENV_MAP = {
    "GATEWAY_LISTEN_HOST": ("listen", "host", str),
    "GATEWAY_LISTEN_PORT": ("listen", "port", int),
    "GATEWAY_CLOUD_URL": ("cloud", "base_url", str),
    "GATEWAY_CLOUD_TIMEOUT": ("cloud", "timeout_sec", float),
    "GATEWAY_DEVICE_TOKEN": ("cloud", "device_token", str),
    "GATEWAY_SEND_INTERVAL": ("cloud", "send_interval_sec", float),
    "GATEWAY_PASSTHROUGH": ("cloud", "passthrough", bool),
    "GATEWAY_DB_PATH": ("storage", "db_path", str),
    "GATEWAY_MAX_ROWS": ("storage", "max_rows", int),
    "GATEWAY_MAX_PENDING": ("storage", "max_pending", int),
    "GATEWAY_RETENTION_SEC": ("storage", "retention_sec", float),
    "GATEWAY_RETRY_BASE": ("retry", "base_sec", float),
    "GATEWAY_RETRY_MAX": ("retry", "max_sec", float),
    "GATEWAY_RETRY_JITTER": ("retry", "jitter", float),
    "GATEWAY_API_TOKEN": ("auth", "token", str),
}


class QueueFullError(RuntimeError):
    """待发送队列达到上限，拒绝新报文。"""


def now_iso() -> str:
    return datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")


def log(message: str) -> None:
    print(f"[{now_iso()}] {message}", flush=True)


# ----------------------------------------------------------------- 配置加载


def _strip_yaml_comment(line: str) -> str:
    quote = ""
    for idx, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = ""
        elif ch in ("'", '"'):
            quote = ch
        elif ch == "#" and (idx == 0 or line[idx - 1] in " \t"):
            return line[:idx]
    return line


def _parse_yaml_scalar(raw: str):
    text = raw.strip()
    if not text:
        return ""
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        return text[1:-1]
    low = text.lower()
    if low in ("true", "yes", "on"):
        return True
    if low in ("false", "no", "off"):
        return False
    if low in ("null", "~"):
        return None
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        pass
    return text


def load_yaml_text(text: str) -> dict:
    """优先用 PyYAML；未安装时用内置的 YAML 子集解析器（仅支持嵌套 map 与标量）。"""
    try:
        import yaml  # type: ignore
    except ImportError:
        yaml = None
    if yaml is not None:
        data = yaml.safe_load(text)
        if data is None:
            return {}
        if not isinstance(data, dict):
            raise ValueError("配置文件顶层必须是映射（key: value）")
        return data

    root: dict = {}
    stack: list[tuple[int, dict]] = [(-1, root)]
    for lineno, raw_line in enumerate(text.splitlines(), 1):
        line = _strip_yaml_comment(raw_line.rstrip("\r\n"))
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        content = line.strip()
        if ":" not in content or content.startswith("- "):
            raise ValueError(f"配置第 {lineno} 行无法解析（仅支持 key: value）: {raw_line!r}")
        key, _, value = content.partition(":")
        key = key.strip()
        value = value.strip()
        while stack and indent <= stack[-1][0]:
            stack.pop()
        parent = stack[-1][1]
        if value == "":
            child: dict = {}
            parent[key] = child
            stack.append((indent, child))
        else:
            parent[key] = _parse_yaml_scalar(value)
    return root


def load_config_file(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        return load_yaml_text(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise SystemExit(f"读取配置文件失败 {path}: {exc}")


def _to_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _set_cfg(cfg: dict, section: str, key: str, value, cast) -> None:
    try:
        cfg.setdefault(section, {})[key] = cast(value)
    except (TypeError, ValueError) as exc:
        raise SystemExit(f"配置项 {section}.{key} 值无效: {value!r} ({exc})")


def _positive(value, label: str, minimum: float = 0.05) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise SystemExit(f"配置项 {label} 值无效: {value!r} ({exc})")
    if number <= 0 or number != number or number in (float("inf"), float("-inf")):
        raise SystemExit(f"配置项 {label} 必须为正数: {value!r}")
    return max(minimum, number)


def merge_config(file_cfg: dict) -> dict:
    if file_cfg is not None and not isinstance(file_cfg, dict):
        raise SystemExit("配置文件顶层必须是映射（key: value）")
    cfg = {section: dict(values) for section, values in DEFAULT_CONFIG.items()}
    for section, values in (file_cfg or {}).items():
        if section in cfg:
            if not isinstance(values, dict):
                raise SystemExit(f"配置节 {section} 必须是映射（key: value）")
            cfg[section].update(values)
        else:
            cfg[section] = values if isinstance(values, dict) else {}

    for env_name, (section, key, cast) in ENV_MAP.items():
        raw = os.environ.get(env_name)
        if raw is not None and raw != "":
            _set_cfg(cfg, section, key, raw, _to_bool if cast is bool else cast)

    # 类型收口，避免 YAML 写错类型
    _set_cfg(cfg, "listen", "host", cfg["listen"].get("host", "0.0.0.0"), str)
    host = cfg["listen"]["host"].strip()
    if not host:
        raise SystemExit("listen.host 不能为空")
    cfg["listen"]["host"] = host
    _set_cfg(cfg, "listen", "port", cfg["listen"].get("port", 8080), int)
    if not (1 <= cfg["listen"]["port"] <= 65535):
        raise SystemExit(f"listen.port 需在 1~65535 之间: {cfg['listen']['port']!r}")
    _set_cfg(cfg, "cloud", "base_url", cfg["cloud"].get("base_url", ""), str)
    _set_cfg(cfg, "cloud", "device_token", cfg["cloud"].get("device_token") or "", str)
    cfg["cloud"]["device_token"] = cfg["cloud"]["device_token"].strip()
    _set_cfg(cfg, "cloud", "timeout_sec", cfg["cloud"].get("timeout_sec", 5.0), float)
    cfg["cloud"]["timeout_sec"] = _positive(cfg["cloud"]["timeout_sec"], "cloud.timeout_sec")
    _set_cfg(cfg, "cloud", "send_interval_sec", cfg["cloud"].get("send_interval_sec", 0.02), float)
    cfg["cloud"]["send_interval_sec"] = max(0.0, cfg["cloud"]["send_interval_sec"])
    _set_cfg(cfg, "cloud", "passthrough", cfg["cloud"].get("passthrough", True), _to_bool)
    _set_cfg(cfg, "cloud", "passthrough_timeout_sec", cfg["cloud"].get("passthrough_timeout_sec", 4.0), float)
    cfg["cloud"]["passthrough_timeout_sec"] = _positive(
        cfg["cloud"]["passthrough_timeout_sec"], "cloud.passthrough_timeout_sec")
    prefixes = cfg["cloud"].get("passthrough_prefixes", DEFAULT_CONFIG["cloud"]["passthrough_prefixes"])
    if isinstance(prefixes, str):
        prefixes = [p.strip() for p in prefixes.split(",") if p.strip()]
    if not isinstance(prefixes, list) or not all(isinstance(p, str) for p in prefixes):
        raise SystemExit("cloud.passthrough_prefixes 必须是字符串列表或逗号分隔字符串")
    cfg["cloud"]["passthrough_prefixes"] = [p.strip() for p in prefixes if p.strip()]
    _set_cfg(cfg, "retry", "base_sec", cfg["retry"].get("base_sec", 1.0), float)
    _set_cfg(cfg, "retry", "max_sec", cfg["retry"].get("max_sec", 30.0), float)
    _set_cfg(cfg, "retry", "jitter", cfg["retry"].get("jitter", 0.1), float)
    cfg["retry"]["base_sec"] = max(0.05, cfg["retry"]["base_sec"])
    cfg["retry"]["max_sec"] = max(cfg["retry"]["base_sec"], cfg["retry"]["max_sec"])
    cfg["retry"]["jitter"] = min(max(0.0, cfg["retry"]["jitter"]), 0.9)
    _set_cfg(cfg, "storage", "db_path", cfg["storage"].get("db_path", "data/queue.db"), str)
    if not str(cfg["storage"]["db_path"]).strip():
        raise SystemExit("storage.db_path 不能为空")
    _set_cfg(cfg, "storage", "max_rows", cfg["storage"].get("max_rows", 5000), int)
    _set_cfg(cfg, "storage", "max_pending", cfg["storage"].get("max_pending", 2000), int)
    _set_cfg(cfg, "storage", "retention_sec", cfg["storage"].get("retention_sec", 7 * 86400), float)
    cfg["storage"]["max_rows"] = max(10, min(1000000, cfg["storage"]["max_rows"]))
    cfg["storage"]["max_pending"] = max(1, min(cfg["storage"]["max_rows"], cfg["storage"]["max_pending"]))
    cfg["storage"]["retention_sec"] = max(60.0, cfg["storage"]["retention_sec"])
    _set_cfg(cfg, "status", "recent_limit", cfg["status"].get("recent_limit", 20), int)
    cfg["status"]["recent_limit"] = max(1, min(200, cfg["status"]["recent_limit"]))
    _set_cfg(cfg, "auth", "token", cfg["auth"].get("token") or "", str)
    cfg["auth"]["token"] = cfg["auth"]["token"].strip()
    cfg["cloud"]["base_url"] = cfg["cloud"]["base_url"].rstrip("/")
    if not cfg["cloud"]["base_url"].startswith(("http://", "https://")):
        raise SystemExit(f"cloud.base_url 必须以 http:// 或 https:// 开头: {cfg['cloud']['base_url']!r}")
    return cfg


# ----------------------------------------------------------------- SQLite 队列


class Store:
    """SQLite 外发队列。单连接 + 互斥锁，入队与状态变更为短事务。"""

    SCHEMA = """
    CREATE TABLE IF NOT EXISTS outbox (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        msg_id TEXT NOT NULL UNIQUE,
        path TEXT NOT NULL,
        body TEXT NOT NULL,
        node_sn TEXT,
        kind TEXT,
        client_supplied INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'pending',   -- pending / delivered / failed
        attempts INTEGER NOT NULL DEFAULT 0,
        next_attempt_at REAL NOT NULL DEFAULT 0,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        delivered_at REAL,
        last_status_code INTEGER,
        last_error TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_outbox_status_seq ON outbox(status, seq);
    CREATE TABLE IF NOT EXISTS meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    """

    META_DEFAULTS = {
        "online": "1",
        "reconnect_count": "0",
        "connect_failures": "0",
        "consecutive_failures": "0",
        "inbound_accepted": "0",
        "inbound_duplicates": "0",
        "inbound_rejected": "0",
        "last_success_at": "",
        "last_error": "",
    }

    def __init__(self, db_path: str, *, max_rows: int = 5000, max_pending: int = 2000,
                 retention_sec: float = 7 * 86400):
        path = Path(db_path)
        if not path.is_absolute():
            path = BASE_DIR / path
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = str(path)
        self.max_rows = max(10, int(max_rows))
        self.max_pending = max(1, min(self.max_rows, int(max_pending)))
        self.retention_sec = max(60.0, float(retention_sec))
        self.lock = threading.Lock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False, timeout=10.0)
        self.conn.row_factory = sqlite3.Row
        with self.lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=FULL")
            self.conn.execute("PRAGMA busy_timeout=5000")
            self.conn.executescript(self.SCHEMA)
            for key, value in self.META_DEFAULTS.items():
                self.conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES(?, ?)", (key, value))
            self._prune_locked(time.time())
            self.conn.commit()

    def _prune_locked(self, now: float | None = None) -> int:
        """清理过期/超量的已送达、失败记录，避免 SQLite 磁盘无限增长。"""
        now = time.time() if now is None else float(now)
        removed = self.conn.execute(
            "DELETE FROM outbox WHERE status<>'pending' AND updated_at < ?",
            (now - self.retention_sec,)).rowcount or 0
        total = int(self.conn.execute("SELECT COUNT(*) AS c FROM outbox").fetchone()["c"])
        excess = total - self.max_rows
        if excess > 0:
            rows = self.conn.execute(
                "SELECT seq FROM outbox WHERE status<>'pending' ORDER BY seq LIMIT ?",
                (excess,)).fetchall()
            if rows:
                seqs = [int(row["seq"]) for row in rows]
                placeholders = ",".join("?" for _ in seqs)
                cur = self.conn.execute(
                    f"DELETE FROM outbox WHERE seq IN ({placeholders})", tuple(seqs))
                removed += cur.rowcount or 0
        return removed

    # ---- meta ----
    def _meta_get(self, key: str, default: str = "") -> str:
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def _meta_set(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)),
        )

    def _meta_incr(self, key: str, delta: int = 1) -> int:
        current = int(self._meta_get(key, "0") or 0)
        new_value = current + delta
        self._meta_set(key, str(new_value))
        return new_value

    def meta_all(self) -> dict:
        with self.lock:
            rows = self.conn.execute("SELECT key, value FROM meta").fetchall()
            data = {k: v for k, v in self.META_DEFAULTS.items()}
            data.update({row["key"]: row["value"] for row in rows})
            return data

    # ---- 入队 ----
    def enqueue(self, msg_id: str, path: str, body: str, node_sn: str, kind: str,
                client_supplied: bool) -> tuple[bool, int | None, int]:
        """返回 (是否新入队, 队列序号, 当前待发送条数)。msg_id 已存在视为幂等重复。"""
        now = time.time()
        with self.lock:
            existing = self.conn.execute("SELECT seq FROM outbox WHERE msg_id=?", (msg_id,)).fetchone()
            if existing is not None:
                self._meta_incr("inbound_duplicates")
                pending = self.conn.execute(
                    "SELECT COUNT(*) AS c FROM outbox WHERE status='pending'").fetchone()["c"]
                self.conn.commit()
                return False, int(existing["seq"]), int(pending)
            pending = int(self.conn.execute(
                "SELECT COUNT(*) AS c FROM outbox WHERE status='pending'").fetchone()["c"])
            if pending >= self.max_pending:
                raise QueueFullError(f"待发送队列已满（{self.max_pending} 条），请稍后重试")
            cur = self.conn.execute(
                "INSERT INTO outbox(msg_id, path, body, node_sn, kind, client_supplied, status,"
                " attempts, next_attempt_at, created_at, updated_at)"
                " VALUES(?,?,?,?,?,?, 'pending', 0, 0, ?, ?)",
                (msg_id, path, body, node_sn, kind, 1 if client_supplied else 0, now, now),
            )
            self._meta_incr("inbound_accepted")
            pending = int(self.conn.execute(
                "SELECT COUNT(*) AS c FROM outbox WHERE status='pending'").fetchone()["c"])
            self._prune_locked(now)
            self.conn.commit()
            return True, int(cur.lastrowid), pending

    def record_rejected(self) -> None:
        with self.lock:
            self._meta_incr("inbound_rejected")
            self.conn.commit()

    def prune(self, now: float | None = None) -> int:
        with self.lock:
            removed = self._prune_locked(now)
            if removed:
                self.conn.commit()
            return removed

    # ---- 出队/更新 ----
    def next_pending(self) -> dict | None:
        with self.lock:
            row = self.conn.execute(
                "SELECT * FROM outbox WHERE status='pending' ORDER BY seq LIMIT 1").fetchone()
            return dict(row) if row else None

    def mark_delivered(self, seq: int, msg_id: str, status_code: int, payload: dict) -> None:
        now = time.time()
        with self.lock:
            self.conn.execute(
                "UPDATE outbox SET status='delivered', delivered_at=?, updated_at=?,"
                " last_status_code=?, last_error='' WHERE seq=?",
                (now, now, status_code, seq),
            )
            self._meta_set("last_success_at", now_iso())
            self._meta_set("last_error", "")
            self._meta_set("consecutive_failures", "0")
            if self._meta_get("online", "1") == "0":
                # 从离线恢复为在线：累计一次重连
                count = self._meta_incr("reconnect_count")
                log(f"[reconnect] 云端连接恢复，累计重连次数={count}")
            self._meta_set("online", "1")
            self.conn.commit()

    def mark_retry(self, seq: int, attempts: int, next_attempt_at: float,
                   status_code: int | None, error: str) -> None:
        with self.lock:
            self.conn.execute(
                "UPDATE outbox SET attempts=?, next_attempt_at=?, updated_at=?,"
                " last_status_code=?, last_error=? WHERE seq=?",
                (attempts, next_attempt_at, time.time(), status_code, error[:300], seq),
            )
            self._meta_incr("connect_failures")
            self._meta_incr("consecutive_failures")
            self._meta_set("online", "0")
            self._meta_set("last_error", error[:300])
            self.conn.commit()

    def mark_failed(self, seq: int, attempts: int, status_code: int | None, error: str) -> None:
        with self.lock:
            self.conn.execute(
                "UPDATE outbox SET status='failed', attempts=?, updated_at=?,"
                " last_status_code=?, last_error=? WHERE seq=?",
                (attempts, time.time(), status_code, error[:300], seq),
            )
            self._meta_set("last_error", error[:300])
            self.conn.commit()

    # ---- 查询 ----
    def stats(self) -> dict:
        with self.lock:
            counts = {"pending": 0, "delivered": 0, "failed": 0}
            for row in self.conn.execute("SELECT status, COUNT(*) AS c FROM outbox GROUP BY status"):
                counts[row["status"]] = int(row["c"])
            head = self.conn.execute(
                "SELECT seq, created_at, attempts, next_attempt_at FROM outbox"
                " WHERE status='pending' ORDER BY seq LIMIT 1").fetchone()
            total = self.conn.execute("SELECT COUNT(*) AS c FROM outbox").fetchone()["c"]
            return {
                "pending": counts["pending"],
                "delivered": counts["delivered"],
                "failed": counts["failed"],
                "total": int(total),
                "head": dict(head) if head else None,
            }

    def recent(self, limit: int) -> list[dict]:
        with self.lock:
            rows = self.conn.execute(
                "SELECT seq, msg_id, path, node_sn, kind, client_supplied, status, attempts,"
                " next_attempt_at, created_at, updated_at, delivered_at, last_status_code,"
                " last_error, body FROM outbox ORDER BY seq DESC LIMIT ?",
                (limit,),
            ).fetchall()
            items = []
            for row in rows:
                item = dict(row)
                body = item.pop("body", "") or ""
                item["body_preview"] = body if len(body) <= 160 else body[:157] + "..."
                items.append(item)
            return items

    def close(self) -> None:
        with self.lock:
            try:
                self.conn.commit()
                self.conn.close()
            except sqlite3.Error:
                pass


# ----------------------------------------------------------------- 转发线程


class Forwarder(threading.Thread):
    def __init__(self, store: Store, cfg: dict, wake_event: threading.Event):
        super().__init__(name="gateway-forwarder", daemon=True)
        self.store = store
        self.cfg = cfg
        self.wake_event = wake_event
        self.stop_event = threading.Event()
        self.cloud_base = cfg["cloud"]["base_url"]
        self.timeout = float(cfg["cloud"]["timeout_sec"])
        self.send_interval = max(0.0, float(cfg["cloud"]["send_interval_sec"]))
        self.base_sec = float(cfg["retry"]["base_sec"])
        self.max_sec = float(cfg["retry"]["max_sec"])
        self.jitter = float(cfg["retry"]["jitter"])

    def stop(self) -> None:
        self.stop_event.set()
        self.wake_event.set()

    # 返回 (结果, 状态码, 错误信息)，结果为 ok / retry / fail
    def _send(self, item: dict) -> tuple[str, int | None, str]:
        url = self.cloud_base + item["path"]
        data = item["body"].encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "User-Agent": "MicroFarmEdgeGateway/1.0",
            "X-Msg-Id": item["msg_id"],
            "X-Gateway-Seq": str(item["seq"]),
        }
        if self.cfg["cloud"].get("device_token"):
            headers["Authorization"] = "Bearer " + self.cfg["cloud"]["device_token"]
        req = urllib.request.Request(url, data=data, method="POST", headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                status = resp.status
                raw = resp.read(65536).decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            status = exc.code
            detail = f"HTTP {status}"
            if status in (408, 425, 429) or status >= 500:
                return "retry", status, detail
            return "fail", status, detail
        except Exception as exc:  # 连接拒绝 / 超时 / DNS / 网络不可达
            log(f"[forward-error] {item['path']} {exc.__class__.__name__}")
            return "retry", None, "network error"

        parsed = None
        if raw.strip():
            try:
                parsed = json.loads(raw)
            except ValueError:
                parsed = None
        if 200 <= status < 300:
            if isinstance(parsed, dict) and parsed.get("code", 0) == 0:
                return "ok", status, ""
            if isinstance(parsed, dict) and "code" in parsed:
                return "fail", status, f"cloud rejected code={parsed.get('code')}"
            return "retry", status, f"invalid cloud response (HTTP {status})"
        return "retry", status, f"HTTP {status}"

    def _backoff(self, attempts: int) -> float:
        delay = min(self.max_sec, self.base_sec * (2 ** min(max(attempts - 1, 0), 20)))
        if self.jitter > 0:
            delay *= 1.0 + random.uniform(-self.jitter, self.jitter)
        return max(0.05, delay)

    def run(self) -> None:
        log(f"[forwarder] 启动：云端={self.cloud_base} 超时={self.timeout}s "
            f"退避={self.base_sec}s~{self.max_sec}s")
        while not self.stop_event.is_set():
            item = self.store.next_pending()
            if item is None:
                self.wake_event.wait(0.3)
                self.wake_event.clear()
                continue

            now = time.time()
            wait = float(item["next_attempt_at"]) - now
            if wait > 0:
                self.stop_event.wait(min(wait, 1.0))
                continue

            seq = int(item["seq"])
            attempts_before = int(item["attempts"])
            result, status_code, error = self._send(item)

            if result == "ok":
                self.store.mark_delivered(seq, item["msg_id"], status_code or 200, {})
                if attempts_before + 1 == 1:
                    self.store.prune()
                log(f"[forward] seq={seq} {item['path']} node={item['node_sn']} -> {status_code} 已送达 "
                    f"msg_id={item['msg_id']} attempts={attempts_before + 1}")
                if self.send_interval > 0:
                    self.stop_event.wait(self.send_interval)
            elif result == "retry":
                attempts = attempts_before + 1
                delay = self._backoff(attempts)
                next_at = time.time() + delay
                self.store.mark_retry(seq, attempts, next_at, status_code, error)
                if attempts == 1 or attempts % 10 == 0 or attempts <= 3:
                    log(f"[retry] seq={seq} {item['path']} 第 {attempts} 次失败：{error}；"
                        f"{delay:.2f}s 后重试")
            else:
                attempts = attempts_before + 1
                self.store.mark_failed(seq, attempts, status_code, error)
                log(f"[failed] seq={seq} {item['path']} 永久失败（不再重试）：{error}")


# ----------------------------------------------------------------- HTTP 服务


STATUS_PAGE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>micro-farm 边缘网关状态</title>
<style>
  :root { color-scheme: light; }
  * { box-sizing: border-box; }
  body { margin: 0; padding: 20px; background: #f3f6f4; color: #1c2b24;
         font: 14px/1.5 -apple-system, "Segoe UI", "Microsoft YaHei", sans-serif; }
  h1 { font-size: 20px; margin: 0 0 4px; }
  .sub { color: #5c6f65; margin-bottom: 16px; }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 12px; margin-bottom: 16px; }
  .card { background: #fff; border: 1px solid #dbe5df; border-radius: 10px; padding: 14px; }
  .card .label { color: #5c6f65; font-size: 12px; }
  .card .value { font-size: 24px; font-weight: 700; margin-top: 4px; font-variant-numeric: tabular-nums; }
  .card .hint { color: #7a8c82; font-size: 12px; margin-top: 2px; word-break: break-all; }
  .ok { color: #0a7d4b; } .bad { color: #c0392b; } .warn { color: #b26a00; }
  table { width: 100%; border-collapse: collapse; background: #fff; border: 1px solid #dbe5df; border-radius: 10px; overflow: hidden; }
  th, td { padding: 8px 10px; border-bottom: 1px solid #edf2ef; text-align: left; font-size: 12px; vertical-align: top; }
  th { background: #eef4f0; color: #41564b; font-weight: 600; }
  tr:last-child td { border-bottom: none; }
  .mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
  .st-pending { color: #b26a00; font-weight: 600; }
  .st-delivered { color: #0a7d4b; font-weight: 600; }
  .st-failed { color: #c0392b; font-weight: 600; }
  .err { color: #c0392b; word-break: break-all; }
  .panel { background: #fff; border: 1px solid #dbe5df; border-radius: 10px; padding: 12px 14px; margin-bottom: 16px; }
  .panel b { font-variant-numeric: tabular-nums; }
</style>
</head>
<body>
  <h1>micro-farm 边缘网关</h1>
  <div class="sub">自动每 2 秒刷新 · <span id="clock">--</span> · <a href="/health" target="_blank">/health JSON</a> · <a href="/api/queue" target="_blank">/api/queue</a></div>
  <div class="grid">
    <div class="card"><div class="label">云端连接</div><div class="value" id="online">--</div><div class="hint" id="cloud"></div></div>
    <div class="card"><div class="label">待发送积压（pending）</div><div class="value" id="pending">--</div><div class="hint" id="oldest"></div></div>
    <div class="card"><div class="label">已送达（delivered）</div><div class="value ok" id="delivered">--</div><div class="hint" id="lastSuccess">最近成功：--</div></div>
    <div class="card"><div class="label">永久失败（failed）</div><div class="value" id="failed">--</div><div class="hint">4xx / 云端业务拒绝不重试</div></div>
    <div class="card"><div class="label">重连次数</div><div class="value" id="reconnects">--</div><div class="hint" id="failures"></div></div>
    <div class="card"><div class="label">最近失败原因</div><div class="value" style="font-size:13px" id="lastErrorWrap"><span class="err" id="lastError">无</span></div><div class="hint" id="headInfo"></div></div>
  </div>
  <div class="panel">监听：<b id="listen"></b> · 运行时长：<b id="uptime"></b> · 入站接收：<b id="accepted"></b> · 幂等去重：<b id="duplicates"></b> · 入站拒绝：<b id="rejected"></b></div>
  <table>
    <thead><tr><th>seq</th><th>状态</th><th>接口</th><th>节点</th><th>msg_id</th><th>尝试</th><th>创建时间</th><th>最近错误 / 报文预览</th></tr></thead>
    <tbody id="rows"><tr><td colspan="8">加载中…</td></tr></tbody>
  </table>
<script>
function fmtTime(ts) {
  if (!ts) return "--";
  const d = new Date(ts * 1000);
  const p = (n) => String(n).padStart(2, "0");
  return `${p(d.getMonth()+1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}
async function refresh() {
  try {
    const h = await (await fetch("/health", {cache: "no-store"})).json();
    document.getElementById("clock").textContent = h.time || "";
    const online = document.getElementById("online");
    online.textContent = h.online ? "在线" : "离线 / 重试中";
    online.className = "value " + (h.online ? "ok" : "bad");
    document.getElementById("cloud").textContent = h.cloud_url;
    document.getElementById("listen").textContent = h.listen;
    document.getElementById("pending").textContent = h.queue.pending;
    document.getElementById("pending").className = "value " + (h.queue.pending > 0 ? "warn" : "");
    document.getElementById("delivered").textContent = h.queue.delivered;
    document.getElementById("failed").textContent = h.queue.failed;
    document.getElementById("failed").className = "value " + (h.queue.failed > 0 ? "bad" : "");
    document.getElementById("oldest").textContent = h.queue.pending > 0
      ? `最早待发已等待 ${h.queue.oldest_pending_age_sec}s · 队首 seq=${h.queue.head_pending_seq}`
      : "队列为空";
    document.getElementById("lastSuccess").textContent = "最近成功：" + (h.last_success_at || "--");
    document.getElementById("reconnects").textContent = h.retry.reconnect_count;
    document.getElementById("failures").textContent = `累计失败尝试 ${h.retry.connect_failures} · 连续失败 ${h.retry.consecutive_failures}`;
    document.getElementById("lastError").textContent = h.last_error || "无";
    document.getElementById("lastErrorWrap").className = "value " + (h.last_error ? "err" : "ok");
    document.getElementById("accepted").textContent = h.inbound.accepted;
    document.getElementById("duplicates").textContent = h.inbound.duplicates;
    document.getElementById("rejected").textContent = h.inbound.rejected;
    const up = h.uptime_sec || 0;
    document.getElementById("uptime").textContent = `${Math.floor(up/3600)}h ${Math.floor(up%3600/60)}m ${Math.floor(up%60)}s`;
    document.getElementById("headInfo").textContent = h.queue.head_pending_seq
      ? `队首 seq=${h.queue.head_pending_seq} attempts=${h.queue.head_attempts}，${h.queue.next_attempt_in_sec}s 后重试`
      : "";
  } catch (e) {
    document.getElementById("online").textContent = "状态获取失败";
    document.getElementById("online").className = "value bad";
  }
  try {
    const q = await (await fetch("/api/queue", {cache: "no-store"})).json();
    const rows = q.data || [];
    const tbody = document.getElementById("rows");
    if (!rows.length) {
      tbody.innerHTML = '<tr><td colspan="8">队列中还没有消息</td></tr>';
    } else {
      tbody.innerHTML = rows.map(r => `<tr>
        <td class="mono">${escapeHtml(r.seq)}</td>
        <td class="st-${escapeHtml(r.status)}">${escapeHtml(r.status)}</td>
        <td class="mono">${escapeHtml(r.path)}</td>
        <td>${escapeHtml(r.node_sn || "-")}</td>
        <td class="mono" style="max-width:180px;word-break:break-all">${escapeHtml(r.msg_id)}</td>
        <td>${escapeHtml(r.attempts)}</td>
        <td class="mono">${escapeHtml(fmtTime(r.created_at))}</td>
        <td>${r.last_error ? `<span class="err">${escapeHtml(r.last_error)}</span>` : `<span class="mono">${escapeHtml(r.body_preview || "")}</span>`}</td>
      </tr>`).join("");
    }
  } catch (e) {}
}
function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
}
refresh();
setInterval(refresh, 2000);
</script>
</body>
</html>
"""


class GatewayHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 64

    def __init__(self, server_address, handler_cls, cfg: dict, store: Store,
                 wake_event: threading.Event, started_at: float):
        self.cfg = cfg
        self.store = store
        self.wake_event = wake_event
        self.started_at = started_at
        super().__init__(server_address, handler_cls)

    def health_payload(self) -> dict:
        now = time.time()
        stats = self.store.stats()
        meta = self.store.meta_all()
        online = meta.get("online", "1") == "1"
        head = stats["head"]
        pending = stats["pending"]
        status = "ok"
        if not online or stats["failed"] > 0:
            status = "degraded"
        elif pending > 0 and not online:
            status = "degraded"
        return {
            "status": status,
            "service": "micro-farm-edge-gateway",
            "time": now_iso(),
            "uptime_sec": round(now - self.started_at, 1),
            "listen": f"{self.cfg['listen']['host']}:{self.cfg['listen']['port']}",
            "cloud_url": self.cfg["cloud"]["base_url"],
            "online": online,
            "queue": {
                "pending": pending,
                "delivered": stats["delivered"],
                "failed": stats["failed"],
                "total": stats["total"],
                "oldest_pending_age_sec": round(now - float(head["created_at"]), 1) if head else 0,
                "head_pending_seq": int(head["seq"]) if head else None,
                "head_attempts": int(head["attempts"]) if head else None,
                "next_attempt_in_sec": max(0.0, round(float(head["next_attempt_at"]) - now, 2)) if head else None,
            },
            "retry": {
                "reconnect_count": int(meta.get("reconnect_count", "0") or 0),
                "connect_failures": int(meta.get("connect_failures", "0") or 0),
                "consecutive_failures": int(meta.get("consecutive_failures", "0") or 0),
            },
            "inbound": {
                "accepted": int(meta.get("inbound_accepted", "0") or 0),
                "duplicates": int(meta.get("inbound_duplicates", "0") or 0),
                "rejected": int(meta.get("inbound_rejected", "0") or 0),
            },
            "last_success_at": meta.get("last_success_at") or None,
            "last_error": meta.get("last_error") or None,
        }


class GatewayHandler(BaseHTTPRequestHandler):
    server: GatewayHTTPServer  # type: ignore[assignment]

    server_version = "MicroFarmEdgeGateway/1.0"
    protocol_version = "HTTP/1.0"  # 每请求短连接，避免未读请求体污染复用的长连接
    timeout = 15.0

    def log_message(self, fmt, *args):  # 关闭逐请求访问日志，避免设备轮询刷屏
        return

    def _authorized(self) -> bool:
        token = str(self.server.cfg.get("auth", {}).get("token", "") or "")
        if not token:
            return True
        supplied = (self.headers.get("X-Gateway-Token") or "").strip()
        if not supplied:
            auth_header = (self.headers.get("Authorization") or "").strip()
            if auth_header.lower().startswith("bearer "):
                supplied = auth_header[7:].strip()
        return bool(supplied) and hmac.compare_digest(
            supplied.encode("utf-8"), token.encode("utf-8"))

    def _require_auth(self) -> bool:
        if self._authorized():
            return True
        self._send_json(401, {"code": 40101, "message": "未授权访问", "data": None})
        return False

    # ---- 响应工具 ----
    def _send_bytes(self, status: int, body: bytes, content_type: str) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "SAMEORIGIN")
            self.send_header("Referrer-Policy", "same-origin")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, body, "application/json; charset=utf-8")

    def _read_body(self) -> bytes | None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length < 0:
            length = 0
        if length > MAX_BODY_BYTES:
            # 丢弃超限请求体，避免污染长连接
            self.close_connection = True
            return None
        return self.rfile.read(length) if length else b""

    # ---- GET ----
    def do_GET(self):
        if not self._require_auth():
            return
        path = urlparse(self.path).path
        if path == "/health":
            self._send_json(200, self.server.health_payload())
            return
        if path in ("/", "/index.html"):
            self._send_bytes(200, STATUS_PAGE.encode("utf-8"), "text/html; charset=utf-8")
            return
        if path == "/api/queue":
            limit = self.server.cfg["status"]["recent_limit"]
            from urllib.parse import parse_qs
            qs = parse_qs(urlparse(self.path).query)
            try:
                limit = max(1, min(200, int((qs.get("limit") or [limit])[0])))
            except (TypeError, ValueError):
                pass
            self._send_json(200, {
                "code": 0,
                "message": "ok",
                "data": self.server.store.recent(limit),
                "health": self.server.health_payload(),
            })
            return
        if path.startswith("/api/") and self.server.cfg["cloud"]["passthrough"]:
            self._passthrough("GET")
            return
        self._send_json(404, {"code": 404, "message": "Not Found", "data": None})

    # ---- POST ----
    def do_POST(self):
        if not self._require_auth():
            return
        path = urlparse(self.path).path
        if path in QUEUE_PATHS:
            self._handle_ingest(path)
            return
        if path.startswith("/api/") and self.server.cfg["cloud"]["passthrough"]:
            self._passthrough("POST")
            return
        self._send_json(404, {"code": 404, "message": "Not Found", "data": None})

    # ---- 入站：落库排队 ----
    def _handle_ingest(self, path: str) -> None:
        raw = self._read_body()
        if raw is None:
            self.server.store.record_rejected()
            self._send_json(413, {"code": 41301, "message": f"报文超过 {MAX_BODY_BYTES} 字节上限", "data": None})
            return
        try:
            body = json.loads(raw.decode("utf-8")) if raw else None
        except (UnicodeDecodeError, ValueError):
            body = None
        if not isinstance(body, dict):
            self.server.store.record_rejected()
            self._send_json(400, {"code": 40001, "message": "请求体必须是 JSON 对象", "data": None})
            return

        node_sn = body.get("node_sn") or body.get("sn")
        if not isinstance(node_sn, str) or not node_sn.strip():
            self.server.store.record_rejected()
            self._send_json(400, {"code": 40002, "message": "缺少 node_sn", "data": None})
            return
        node_sn = node_sn.strip()
        if path == "/api/telemetry/batch" and not isinstance(body.get("measurements"), list):
            self.server.store.record_rejected()
            self._send_json(400, {"code": 40003, "message": "缺少 measurements 数组", "data": None})
            return

        client_msg_id = (self.headers.get("X-Msg-Id") or "").strip()
        if not client_msg_id:
            body_msg_id = body.get("msg_id")
            if isinstance(body_msg_id, (str, int)) and str(body_msg_id).strip():
                client_msg_id = str(body_msg_id).strip()
        client_msg_id = client_msg_id[:128]
        if client_msg_id:
            msg_id = f"client:{client_msg_id}"
        else:
            msg_id = f"gw:{uuid.uuid4().hex}"

        canonical = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
        kind = "heartbeat" if path.endswith("/heartbeat") else "telemetry"
        try:
            queued, seq, pending = self.server.store.enqueue(
                msg_id=msg_id, path=path, body=canonical, node_sn=node_sn, kind=kind,
                client_supplied=bool(client_msg_id),
            )
        except QueueFullError:
            self.server.store.record_rejected()
            self._send_json(503, {"code": 50301, "message": "网关队列已满，请稍后重试", "data": None})
            return
        if queued:
            self.server.wake_event.set()
            if pending == 1 or pending % 50 == 0:
                log(f"[enqueue] {path} node={node_sn} seq={seq} 待发送={pending} msg_id={msg_id}")
        else:
            log(f"[duplicate] 幂等去重 {path} node={node_sn} 已存在 seq={seq} msg_id={msg_id}")
        self._send_json(200, {
            "code": 0,
            "message": "queued" if queued else "duplicate",
            "data": {
                "msg_id": msg_id,
                "queue_seq": seq,
                "duplicate": not queued,
                "pending": pending,
            },
        })

    # ---- 可选直通：仅允许白名单前缀（指令轮询 / 回执 / 摄像头列表等），不缓存 ----
    def _passthrough_target(self) -> str | None:
        parsed = urlparse(self.path)
        raw_path = parsed.path or "/"
        decoded_path = unquote(raw_path)
        if "\x00" in decoded_path or "\\" in decoded_path:
            return None
        parts = decoded_path.split("/")
        if any(part in ("..", ".") for part in parts):
            return None
        norm = posixpath.normpath(decoded_path)
        if not norm.startswith("/"):
            norm = "/" + norm
        prefixes = self.server.cfg["cloud"].get("passthrough_prefixes") or []
        allowed = False
        for prefix in prefixes:
            p = str(prefix).strip()
            if not p:
                continue
            if p.endswith("/"):
                if norm.startswith(p) or norm == p.rstrip("/"):
                    allowed = True
                    break
            elif norm == p or norm.startswith(p + "/"):
                allowed = True
                break
        if not allowed:
            return None
        target_path = quote(norm, safe="/:@!$&'()*+,;=-._~")
        return target_path + ("?" + parsed.query if parsed.query else "")

    def _passthrough(self, method: str) -> None:
        cfg = self.server.cfg
        target = self._passthrough_target()
        if target is None:
            self._send_json(403, {"code": 40301, "message": "直通路径不在白名单内", "data": None})
            return
        url = cfg["cloud"]["base_url"] + target
        body = self._read_body() if method == "POST" else None
        if method == "POST" and body is None:
            self._send_json(413, {"code": 41301, "message": "报文过大", "data": None})
            return
        headers = {
            "User-Agent": "MicroFarmEdgeGateway/1.0 (passthrough)",
            "Accept": self.headers.get("Accept") or "application/json",
            "X-Edge-Passthrough": "1",
        }
        if method == "POST":
            headers["Content-Type"] = self.headers.get("Content-Type") or "application/json"
        if cfg["cloud"].get("device_token"):
            headers["Authorization"] = "Bearer " + cfg["cloud"]["device_token"]
        req = urllib.request.Request(url, data=body, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=float(cfg["cloud"]["passthrough_timeout_sec"])) as resp:
                status = resp.status
                resp_body = resp.read(1024 * 1024)
                ctype = resp.headers.get("Content-Type") or "application/json; charset=utf-8"
        except urllib.error.HTTPError as exc:
            status = exc.code
            try:
                resp_body = exc.read(1024 * 1024)
            except Exception:
                resp_body = b""
            ctype = exc.headers.get("Content-Type") if exc.headers else None
            ctype = ctype or "application/json; charset=utf-8"
        except Exception as exc:
            log(f"[passthrough-error] {method} {target} {exc.__class__.__name__}")
            self._send_json(502, {"code": 50201, "message": "云端不可达，请稍后重试", "data": None})
            return
        self._send_bytes(status, resp_body, ctype)


# ----------------------------------------------------------------- 入口


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="micro-farm 边缘网关：SQLite 排队 + 幂等 + 退避重传")
    parser.add_argument("--config", default=str(BASE_DIR / "config.yaml"),
                        help="YAML 配置文件路径（默认 gateway/config.yaml）")
    parser.add_argument("--host", default=None, help="覆盖 listen.host")
    parser.add_argument("--port", type=int, default=None, help="覆盖 listen.port")
    parser.add_argument("--cloud-url", default=None, help="覆盖 cloud.base_url")
    parser.add_argument("--db-path", default=None, help="覆盖 storage.db_path")
    return parser


def main() -> int:
    args = build_arg_parser().parse_args()
    config_path = Path(args.config)
    cfg = merge_config(load_config_file(config_path))
    if args.host is not None:
        cfg["listen"]["host"] = args.host
    if args.port is not None:
        cfg["listen"]["port"] = int(args.port)
    if args.cloud_url is not None:
        cfg["cloud"]["base_url"] = args.cloud_url.rstrip("/")
    if args.db_path is not None:
        cfg["storage"]["db_path"] = args.db_path
    if not cfg["cloud"]["base_url"].startswith(("http://", "https://")):
        raise SystemExit(f"cloud.base_url 无效: {cfg['cloud']['base_url']!r}")

    store = Store(cfg["storage"]["db_path"],
                  max_rows=cfg["storage"]["max_rows"],
                  max_pending=cfg["storage"]["max_pending"],
                  retention_sec=cfg["storage"]["retention_sec"])
    wake_event = threading.Event()
    forwarder = Forwarder(store, cfg, wake_event)
    started_at = time.time()

    host, port = cfg["listen"]["host"], int(cfg["listen"]["port"])
    try:
        server = GatewayHTTPServer((host, port), GatewayHandler, cfg, store, wake_event, started_at)
    except OSError as exc:
        store.close()
        raise SystemExit(f"无法监听 {host}:{port}: {exc}")

    stop_flag = threading.Event()

    def _shutdown(signum, _frame):
        if not stop_flag.is_set():
            stop_flag.set()
            log(f"收到信号 {signum}，正在停止…")
            forwarder.stop()
            threading.Thread(target=server.shutdown, daemon=True).start()

    try:
        signal.signal(signal.SIGINT, _shutdown)
        if hasattr(signal, "SIGTERM"):
            signal.signal(signal.SIGTERM, _shutdown)
    except (ValueError, OSError):
        # 非主线程或受限 Windows 环境无法注册信号处理器时仍可正常运行
        pass

    log(f"micro-farm 边缘网关启动：监听 http://{host}:{port} -> 云端 {cfg['cloud']['base_url']}")
    log(f"SQLite 队列={store.path}；设备接口 {', '.join(QUEUE_PATHS)}；"
        f"直通代理={'开启' if cfg['cloud']['passthrough'] else '关闭'}；"
        f"鉴权={'开启' if cfg['auth']['token'] else '关闭（局域网演示默认）'}")
    log(f"状态页 http://127.0.0.1:{port}/  健康检查 http://127.0.0.1:{port}/health")
    forwarder.start()
    try:
        server.serve_forever(poll_interval=0.3)
    finally:
        forwarder.stop()
        forwarder.join(timeout=3.0)
        server.server_close()
        store.close()
        log("边缘网关已停止")
    return 0


if __name__ == "__main__":
    sys.exit(main())
