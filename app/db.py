# -*- coding: utf-8 -*-
"""微农云智 · 数据访问层（支持 SQL Server / SQLite 双后端）

用配置项 DB_BACKEND 切换后端：
- sqlserver（默认）：pyodbc + ODBC Driver 17 for SQL Server，对应 schema_sqlserver.sql
- sqlite：标准库 sqlite3，数据库文件由 DB_PATH 指定，对应 schema.sql

对上层做一层轻量封装：
- Row 支持 row["列名"]、row[0]、dict(row) 三种访问方式
- SQL Server 后端下 translate_sql 把项目中的 SQLite 写法转换为 T-SQL
- 提供建库、建表、重置测试库、插入并返回自增 ID 等能力
"""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path

try:  # 仅使用 SQLite 的服务器可以不安装 pyodbc
    import pyodbc
except ImportError:  # pragma: no cover
    pyodbc = None

BASE_DIR = Path(__file__).resolve().parent
SCHEMA_PATH = BASE_DIR / "schema_sqlserver.sql"
SQLITE_SCHEMA_PATH = BASE_DIR / "schema.sql"

BACKEND_SQLSERVER = "sqlserver"
BACKEND_SQLITE = "sqlite"

# 让上层用 `except dbx.IntegrityError` 同时兼容两种后端的唯一约束异常
IntegrityError = (
    (sqlite3.IntegrityError, pyodbc.IntegrityError) if pyodbc is not None
    else (sqlite3.IntegrityError,))

_UNIT_MAP = {
    "second": "SECOND",
    "seconds": "SECOND",
    "minute": "MINUTE",
    "minutes": "MINUTE",
    "hour": "HOUR",
    "hours": "HOUR",
    "day": "DAY",
    "days": "DAY",
}

_DATETIME_OFFSET_RE = re.compile(
    r"datetime\(\s*'now'\s*,\s*'localtime'\s*,\s*'([+-])(\d+)\s+(second|minute|hour|day)s?'\s*\)",
    re.IGNORECASE,
)
_DATETIME_NOW_RE = re.compile(
    r"datetime\(\s*'now'\s*,\s*'localtime'\s*\)", re.IGNORECASE)
_SUBSTR_RE = re.compile(
    r"substr\(\s*([A-Za-z_][\w.]*)\s*,\s*1\s*,\s*(\d+)\s*\)", re.IGNORECASE)
_DATE_RE = re.compile(
    r"(?<![\w])date\(\s*([A-Za-z_][\w.]*)\s*\)", re.IGNORECASE)
_LIMIT_RE = re.compile(
    r"(?is)^(\s*SELECT\s+)(.*?)\s+LIMIT\s+(\?|\d+)\s*$")


class Row:
    """让 SQL Server 结果集兼容 SQLite Row 的访问方式。"""

    __slots__ = ("_names", "_values", "_index")

    def __init__(self, names, values):
        self._names = tuple(names)
        self._values = tuple(values)
        self._index = {name.lower(): i for i, name in enumerate(self._names)}

    def __getitem__(self, key):
        if isinstance(key, int):
            return self._values[key]
        return self._values[self._index[key.lower()]]

    def keys(self):
        return list(self._names)

    def values(self):
        return list(self._values)

    def items(self):
        return list(zip(self._names, self._values))

    def __iter__(self):
        return iter(self._values)

    def __len__(self):
        return len(self._values)

    def __repr__(self):
        return f"Row({dict(self.items())})"


def _limit_to_top(sql: str) -> str:
    match = _LIMIT_RE.match(sql)
    if not match:
        return sql
    return f"{match.group(1)}TOP ({match.group(3)}) {match.group(2)}"


def translate_sql(sql: str) -> str:
    """把项目中的 SQLite 方言转换为 SQL Server 语法。"""
    upper = sql.upper()
    if "INSERT OR IGNORE" in upper:
        raise ValueError("检测到未改写的 INSERT OR IGNORE，请改用 WHERE NOT EXISTS")

    def _datetime_offset(match: re.Match) -> str:
        sign = "-" if match.group(1) == "-" else ""
        amount = f"{sign}{match.group(2)}"
        unit = _UNIT_MAP[match.group(3).lower()]
        return f"DATEADD({unit}, {amount}, GETDATE())"

    sql = _DATETIME_OFFSET_RE.sub(_datetime_offset, sql)
    sql = _DATETIME_NOW_RE.sub("GETDATE()", sql)
    sql = _SUBSTR_RE.sub(
        lambda m: f"CONVERT(varchar({m.group(2)}), {m.group(1)}, 120)", sql)
    sql = _DATE_RE.sub(lambda m: f"CAST({m.group(1)} AS date)", sql)
    sql = _limit_to_top(sql)
    return sql


class Cursor:
    def __init__(self, raw, translate=True):
        self._raw = raw
        self._translate = translate

    def execute(self, sql: str, params=()):
        self._raw.execute(translate_sql(sql) if self._translate else sql, params)
        return self

    def _row(self, raw):
        if raw is None:
            return None
        names = [item[0] for item in self._raw.description]
        return Row(names, raw)

    def fetchone(self):
        return self._row(self._raw.fetchone())

    def fetchall(self):
        return [self._row(row) for row in self._raw.fetchall()]

    def __iter__(self):
        while True:
            row = self._raw.fetchone()
            if row is None:
                break
            yield self._row(row)

    @property
    def rowcount(self):
        return self._raw.rowcount

    @property
    def description(self):
        return self._raw.description

    def close(self):
        self._raw.close()


class Connection:
    def __init__(self, raw, backend=BACKEND_SQLSERVER):
        self._raw = raw
        self._backend = backend
        self._translate = backend != BACKEND_SQLITE

    def execute(self, sql: str, params=()) -> Cursor:
        return Cursor(self._raw.cursor(), self._translate).execute(sql, params)

    def cursor(self) -> Cursor:
        return Cursor(self._raw.cursor(), self._translate)

    def insert(self, sql: str, params=()) -> int:
        """执行 INSERT 并返回本次自增主键；无自增列或未插入时返回 0。"""
        raw = self._raw.cursor()
        if self._backend == BACKEND_SQLITE:
            raw.execute(sql, params)
            new_id = raw.lastrowid or 0
            raw.close()
            return int(new_id)
        raw.execute(translate_sql(sql) + "; SELECT CAST(SCOPE_IDENTITY() AS INT) AS new_id", params)
        while raw.description is None:
            if not raw.nextset():
                raw.close()
                return 0
        row = raw.fetchone()
        new_id = int(row[0]) if row and row[0] is not None else 0
        raw.close()
        return new_id

    def executemany(self, sql: str, rows) -> None:
        raw = self._raw.cursor()
        try:
            if self._backend != BACKEND_SQLITE:
                raw.fast_executemany = True
            raw.executemany(translate_sql(sql) if self._translate else sql, rows)
        finally:
            raw.close()

    def commit(self):
        self._raw.commit()

    def rollback(self):
        self._raw.rollback()

    def close(self):
        self._raw.close()


def _backend(config: dict) -> str:
    backend = str(config.get("DB_BACKEND", BACKEND_SQLSERVER)).strip().lower()
    if backend not in (BACKEND_SQLSERVER, BACKEND_SQLITE):
        raise ValueError("DB_BACKEND 只能是 sqlserver 或 sqlite")
    return backend


def _require_pyodbc() -> None:
    if pyodbc is None:
        raise RuntimeError("未安装 pyodbc，无法连接 SQL Server；请安装 pyodbc 或改用 DB_BACKEND=sqlite")


def _sqlite_path(config: dict) -> Path:
    """SQLite 数据库文件路径；相对路径按项目目录解析。"""
    raw = str(config.get("DB_PATH") or (BASE_DIR / "microfarm.db"))
    path = Path(raw)
    if not path.is_absolute():
        path = BASE_DIR / path
    return path


def _sqlite_connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = sqlite3.connect(str(path), timeout=30)
    raw.execute("PRAGMA foreign_keys=ON")
    raw.execute("PRAGMA busy_timeout=30000")
    raw.execute("PRAGMA journal_mode=WAL")
    return raw


def _settings(config: dict) -> dict:
    trusted = str(config.get("DB_TRUSTED_CONNECTION", "yes")).lower()
    return {
        "server": config.get("DB_SERVER", "localhost"),
        "database": config.get("DB_NAME", "MicroFarm"),
        "driver": config.get("DB_DRIVER", "ODBC Driver 17 for SQL Server"),
        "trusted": trusted in ("yes", "true", "1"),
        "user": config.get("DB_USER", ""),
        "password": config.get("DB_PASSWORD", ""),
    }


def _connection_string(settings: dict, database: str | None = None) -> str:
    if settings["trusted"]:
        auth = "Trusted_Connection=yes"
    else:
        auth = f"UID={settings['user']};PWD={settings['password']}"
    return (
        f"DRIVER={{{settings['driver']}}};SERVER={settings['server']};"
        f"DATABASE={database or settings['database']};{auth};"
        "Encrypt=no;TrustServerCertificate=yes;"
    )


def connect(config: dict) -> Connection:
    if _backend(config) == BACKEND_SQLITE:
        return Connection(_sqlite_connect(_sqlite_path(config)), BACKEND_SQLITE)
    _require_pyodbc()
    settings = _settings(config)
    return Connection(pyodbc.connect(_connection_string(settings), autocommit=False))


def ensure_database(config: dict) -> None:
    if _backend(config) == BACKEND_SQLITE:
        _sqlite_path(config).parent.mkdir(parents=True, exist_ok=True)
        return
    _require_pyodbc()
    settings = _settings(config)
    name = settings["database"]
    if not re.fullmatch(r"[A-Za-z0-9_]+", name):
        raise ValueError("数据库名只能包含字母、数字和下划线")
    raw = pyodbc.connect(_connection_string(settings, "master"), autocommit=True)
    try:
        cur = raw.cursor()
        cur.execute(f"IF DB_ID(N'{name}') IS NULL CREATE DATABASE [{name}]")
        cur.close()
    finally:
        raw.close()


def ensure_schema(config: dict) -> None:
    """建库并执行建表脚本（可重复执行）。"""
    ensure_database(config)
    if _backend(config) == BACKEND_SQLITE:
        script = SQLITE_SCHEMA_PATH.read_text(encoding="utf-8")
        raw = _sqlite_connect(_sqlite_path(config))
        try:
            raw.executescript(script)
            raw.commit()
        finally:
            raw.close()
        return
    _require_pyodbc()
    settings = _settings(config)
    script = SCHEMA_PATH.read_text(encoding="utf-8")
    batches = re.split(r"^\s*GO\s*$", script, flags=re.IGNORECASE | re.MULTILINE)
    raw = pyodbc.connect(_connection_string(settings), autocommit=True)
    try:
        cur = raw.cursor()
        for batch in batches:
            if batch.strip():
                cur.execute(batch)
        cur.close()
    finally:
        raw.close()


def reset_database(config: dict) -> None:
    """清空数据库中的全部视图、触发器和表，供 pytest 每个用例重建。"""
    ensure_database(config)
    if _backend(config) == BACKEND_SQLITE:
        raw = _sqlite_connect(_sqlite_path(config))
        try:
            raw.execute("PRAGMA foreign_keys=OFF")
            objects = raw.execute(
                "SELECT type, name FROM sqlite_master "
                "WHERE type IN ('view','trigger','table') AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
            for typ in ("view", "trigger", "table"):
                for obj_type, name in objects:
                    if obj_type == typ:
                        raw.execute(f'DROP {typ.upper()} IF EXISTS "{name}"')
            raw.commit()
        finally:
            raw.close()
        return
    _require_pyodbc()
    settings = _settings(config)
    raw = pyodbc.connect(_connection_string(settings), autocommit=True)
    try:
        cur = raw.cursor()
        cur.execute("""
            DECLARE @sql NVARCHAR(MAX) = N'';
            SELECT @sql += N'ALTER TABLE ' + QUOTENAME(OBJECT_SCHEMA_NAME(parent_object_id))
                + N'.' + QUOTENAME(OBJECT_NAME(parent_object_id))
                + N' DROP CONSTRAINT ' + QUOTENAME(name) + N';'
            FROM sys.foreign_keys;
            IF @sql <> N'' EXEC sp_executesql @sql;
        """)
        cur.execute("""
            DECLARE @sql NVARCHAR(MAX) = N'';
            SELECT @sql += N'DROP VIEW ' + QUOTENAME(OBJECT_SCHEMA_NAME(object_id))
                + N'.' + QUOTENAME(name) + N';'
            FROM sys.views;
            IF @sql <> N'' EXEC sp_executesql @sql;
        """)
        cur.execute("""
            DECLARE @sql NVARCHAR(MAX) = N'';
            SELECT @sql += N'DROP TABLE ' + QUOTENAME(OBJECT_SCHEMA_NAME(object_id))
                + N'.' + QUOTENAME(name) + N';'
            FROM sys.tables;
            IF @sql <> N'' EXEC sp_executesql @sql;
        """)
        cur.close()
    finally:
        raw.close()
