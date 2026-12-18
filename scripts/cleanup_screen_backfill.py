#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""安全清理 ensure_screen_data 写入的大屏演示补点读数。

默认只统计（dry-run），不会删除任何数据；只有显式传 `--apply` 才删除。

可识别特征（与 app/app.py 中 ensure_screen_data 的实际写入一致）：
  - reading_uid = 'N-01:<sensor_code>:<ts>'，sensor_code ∈ S-01..S-13
  - ts 为整分钟（秒位 00），node_id 与 sensor.node_id 一致
  - farm_id = 1，quality = 0
  - created_at 为该批补点写入时的本地时间（同一批通常相同）
说明：reading 表当前没有 source 字段，本脚本不会臆造该过滤条件；若未来/其他库
存在 source 字段，可用 `--source` 精确匹配。无 source 字段时请用 `--created-at`
精确匹配补点写入时间，避免误删初始演示种子或其他时间的真实读数。

用法（默认 dry-run）：
    python3 scripts/cleanup_screen_backfill.py --db /path/to/microfarm.db \
        --created-at "2026-12-19 03:01:16"
    # 确认输出行数/时间范围/reading_uid 范围无误后再执行删除：
    python3 scripts/cleanup_screen_backfill.py --db /path/to/microfarm.db \
        --created-at "2026-12-19 03:01:16" --apply
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = Path(os.environ.get("DB_PATH") or (ROOT / "app" / "microfarm.db"))
BACKFILL_SENSORS = (
    "S-01", "S-02", "S-03", "S-04", "S-05", "S-06", "S-07",
    "S-08", "S-09", "S-10", "S-11", "S-12", "S-13",
)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="清理大屏演示补点读数（默认 dry-run；--apply 才删除）")
    parser.add_argument("--db", default=str(DEFAULT_DB),
                        help=f"SQLite 数据库路径（默认环境变量 DB_PATH 或 {DEFAULT_DB}）")
    parser.add_argument("--created-at", default=None,
                        help='按 reading.created_at 精确匹配，例如 "2026-12-19 03:01:16"')
    parser.add_argument("--source", default=None,
                        help="按 reading.source 精确匹配（仅当 reading 表存在 source 字段时可用）")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="执行删除（默认不做任何删除）")
    mode.add_argument("--dry-run", action="store_true", help="仅统计，不删除（默认行为）")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    db_path = Path(args.db)
    if not db_path.is_file():
        print(f"[错误] 数据库文件不存在：{db_path}", file=sys.stderr)
        return 2

    if args.apply:
        conn = sqlite3.connect(str(db_path), timeout=10, isolation_level=None)
    else:
        conn = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='reading'").fetchone()
        if not exists:
            print("[错误] 数据库中没有 reading 表", file=sys.stderr)
            return 2
        columns = {row[1] for row in conn.execute("PRAGMA table_info(reading)").fetchall()}
        has_source = "source" in columns
        if args.source is not None and not has_source:
            print("[错误] reading 表没有 source 字段，不能按 --source 过滤；"
                  "请使用 --created-at 精确匹配补点写入时间（不要臆造 source）。", file=sys.stderr)
            return 2

        if args.apply and not args.created_at and args.source is None:
            print("[错误] --apply 必须同时提供 --created-at 和/或 --source 精确选择条件，"
                  "避免误删其他时间/来源的读数。", file=sys.stderr)
            return 2

        placeholders = ",".join("?" for _ in BACKFILL_SENSORS)
        where = [
            f"s.sensor_code IN ({placeholders})",
            "r.farm_id = 1",
            "r.quality = 0",
            "r.node_id = s.node_id",
            "r.reading_uid = 'N-01:' || s.sensor_code || ':' || r.ts",
            "length(r.ts) = 19",
            "substr(r.ts, 18, 2) = '00'",
        ]
        params: list = list(BACKFILL_SENSORS)
        filters: list[str] = []
        if args.created_at:
            where.append("r.created_at = ?")
            params.append(args.created_at)
            filters.append(f"created_at={args.created_at!r}")
        if args.source is not None:
            where.append("r.source = ?")
            params.append(args.source)
            filters.append(f"source={args.source!r}")

        join_sql = " FROM reading r JOIN sensor s ON s.sensor_id = r.sensor_id"
        where_sql = " WHERE " + " AND ".join(where)
        stats = conn.execute(
            "SELECT COUNT(*), MIN(r.ts), MAX(r.ts), MIN(r.reading_uid), MAX(r.reading_uid)"
            + join_sql + where_sql, params).fetchone()
        count = int(stats[0] or 0)
        min_ts, max_ts, min_uid, max_uid = stats[1], stats[2], stats[3], stats[4]

        print(f"[信息] 数据库：{db_path}")
        if has_source:
            print("[信息] reading 表含 source 字段，可按 --source 精确匹配")
        else:
            print("[信息] reading 表无 source 字段：按代码写入特征（N-01:S-xx:<ts>、整分钟、farm_id=1、quality=0）"
                  " + created_at 精确匹配")
        print("[信息] 精确过滤条件：" + ("；".join(filters) if filters else "未指定（仅按代码特征统计）"))
        print(f"[信息] 将删除行数：{count}")
        print(f"[信息] 时间范围（ts）：{min_ts or '-'} ~ {max_ts or '-'}")
        print(f"[信息] reading_uid 范围：{min_uid or '-'} ~ {max_uid or '-'}")

        if count == 0:
            print("[完成] 没有匹配的补点读数，无需处理")
            return 0
        if not args.apply:
            print("[dry-run] 未删除任何数据；确认行数/时间范围/reading_uid 范围无误后，追加 --apply 执行删除")
            return 0

        delete_sql = (
            "DELETE FROM reading WHERE reading_id IN ("
            "SELECT r.reading_id" + join_sql + where_sql + ")"
        )
        conn.execute("BEGIN IMMEDIATE")
        try:
            cur = conn.execute(delete_sql, params)
            deleted = int(cur.rowcount or 0)
            if deleted != count:
                raise RuntimeError(f"删除行数 {deleted} 与统计行数 {count} 不一致，已回滚")
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        print(f"[apply] 已删除 {deleted} 行补点读数（仅匹配行，事务已提交）")
        return 0
    except sqlite3.Error as exc:
        print(f"[错误] 数据库操作失败：{exc}", file=sys.stderr)
        return 1
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
