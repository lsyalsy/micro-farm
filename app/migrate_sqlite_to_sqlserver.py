# -*- coding: utf-8 -*-
"""把 SQLite 版 farm.db 的现有数据迁移到 SQL Server。

用法（默认 localhost / MicroFarm）：
    python migrate_sqlite_to_sqlserver.py
    python migrate_sqlite_to_sqlserver.py --database MicroFarm --server localhost
    python migrate_sqlite_to_sqlserver.py --sqlite farm.db --password ...

说明：
- 目标库不存在会自动创建，表结构由 schema_sqlserver.sql 建立；
- 迁移前会清空目标库中的业务数据（不会删库）；
- 保留原自增 ID，复制完成后重置 IDENTITY 种子；
- 项目代码随后直接连接 SQL Server，不再读写 farm.db。
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

import db as dbx

BASE_DIR = Path(__file__).resolve().parent

# 依赖顺序：父表在前，子表在后
TABLE_ORDER = [
    "sys_role", "sys_permission", "sys_user", "sys_user_role", "sys_role_permission",
    "audit_log", "farm", "gateway", "sensor_node", "sensor", "reading",
    "threshold_rule", "alarm", "camera", "video_record", "pest_report",
    "irrigation_task", "system_config",
]

IDENTITY_COLUMNS = {
    "sys_role": "role_id",
    "sys_permission": "permission_id",
    "sys_user": "user_id",
    "audit_log": "log_id",
    "farm": "farm_id",
    "gateway": "gateway_id",
    "sensor_node": "node_id",
    "sensor": "sensor_id",
    "reading": "reading_id",
    "threshold_rule": "rule_id",
    "alarm": "alarm_id",
    "camera": "camera_id",
    "video_record": "record_id",
    "pest_report": "report_id",
    "irrigation_task": "task_id",
}


def sqlite_columns(con: sqlite3.Connection, table: str) -> list[str]:
    return [row[1] for row in con.execute(f'PRAGMA table_info("{table}")')]


def clear_target(con) -> None:
    for table in reversed(TABLE_ORDER):
        con.execute(f"DELETE FROM [{table}]")


def copy_table(sqlite_con: sqlite3.Connection, target, table: str) -> int:
    columns = sqlite_columns(sqlite_con, table)
    rows = [tuple(row) for row in sqlite_con.execute(
        f'SELECT {", ".join(columns)} FROM "{table}"').fetchall()]
    if not rows:
        return 0
    identity = IDENTITY_COLUMNS.get(table)
    placeholders = ",".join("?" for _ in columns)
    sql = f"INSERT INTO [{table}] ([{'], ['.join(columns)}]) VALUES ({placeholders})"
    if identity:
        target.execute(f"SET IDENTITY_INSERT [{table}] ON")
    target.executemany(sql, rows)
    if identity:
        target.execute(f"SET IDENTITY_INSERT [{table}] OFF")
    return len(rows)


def reseed_identity(target, table: str) -> None:
    column = IDENTITY_COLUMNS.get(table)
    if not column:
        return
    row = target.execute(f"SELECT ISNULL(MAX([{column}]), 0) FROM [{table}]").fetchone()
    max_id = int(row[0]) if row else 0
    target.execute(f"DBCC CHECKIDENT ('[{table}]', RESEED, {max_id})")


def main() -> int:
    parser = argparse.ArgumentParser(description="SQLite -> SQL Server 数据迁移")
    parser.add_argument("--sqlite", default=str(BASE_DIR / "farm.db"), help="源 SQLite 文件")
    parser.add_argument("--server", default="localhost", help="SQL Server 实例")
    parser.add_argument("--database", default="MicroFarm", help="目标数据库名")
    parser.add_argument("--driver", default="ODBC Driver 17 for SQL Server")
    parser.add_argument("--user", default="", help="SQL 登录名；留空使用 Windows 身份")
    parser.add_argument("--password", default="", help="SQL 登录密码")
    args = parser.parse_args()

    source = Path(args.sqlite)
    if not source.exists():
        print(f"找不到 SQLite 文件：{source}")
        return 1

    config = {
        "DB_SERVER": args.server,
        "DB_NAME": args.database,
        "DB_DRIVER": args.driver,
        "DB_TRUSTED_CONNECTION": "no" if args.user else "yes",
        "DB_USER": args.user,
        "DB_PASSWORD": args.password,
    }

    print(f"源 SQLite：{source}")
    print(f"目标 SQL Server：{args.server} / {args.database}")
    dbx.ensure_schema(config)

    sqlite_con = sqlite3.connect(str(source))
    sqlite_con.row_factory = sqlite3.Row
    target = dbx.connect(config)
    try:
        clear_target(target)
        print("已清空目标库业务数据")

        total = 0
        for table in TABLE_ORDER:
            count = copy_table(sqlite_con, target, table)
            total += count
            print(f"  {table:<20} {count:>6} 行")
        target.commit()

        for table in TABLE_ORDER:
            reseed_identity(target, table)
        target.commit()

        print("\n行数核对：")
        ok = True
        for table in TABLE_ORDER:
            src = sqlite_con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
            dst_row = target.execute(f"SELECT COUNT(*) FROM [{table}]").fetchone()
            dst = dst_row[0]
            flag = "OK" if src == dst else "MISMATCH"
            if src != dst:
                ok = False
            print(f"  {table:<20} SQLite={src:<6} SQL Server={dst:<6} {flag}")
        print(f"\n共迁移 {total} 行")
        return 0 if ok else 2
    finally:
        sqlite_con.close()
        target.close()


if __name__ == "__main__":
    sys.exit(main())
