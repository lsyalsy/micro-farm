# -*- coding: utf-8 -*-
"""初始化并自检演示用 SQLite 数据库（只调用仓库现有代码，不改动业务代码）。

环境变量：
  REPO_DIR   micro-farm 仓库根目录（必须包含 app/app.py）
  DB_PATH    SQLite 文件路径，默认 <demo-kit>/data/microfarm.db

流程：
  1. 用 app.init_db() 建表并写入演示数据（可重复执行）；
  2. 运行 app/tools/setup_groups.py 初始化 Computer微农园 / SMU微农园 分组；
  3. 检查关键表行数，空库或异常时返回非零退出码。
"""
from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path

KIT_DIR = Path(__file__).resolve().parent


def main() -> int:
    repo_dir = Path(os.environ.get("REPO_DIR", "")).expanduser()
    if not repo_dir.is_dir():
        print("[错误] 未设置或找不到 REPO_DIR（micro-farm 仓库根目录）")
        return 2
    repo_dir = repo_dir.resolve()
    app_dir = repo_dir / "app"
    if not (app_dir / "app.py").is_file():
        print(f"[错误] 仓库目录无效，缺少 app/app.py：{repo_dir}")
        return 2

    db_path = Path(os.environ.get("DB_PATH") or (KIT_DIR / "data" / "microfarm.db"))
    db_path = db_path.expanduser().resolve()
    db_path.parent.mkdir(parents=True, exist_ok=True)

    os.environ["DB_BACKEND"] = "sqlite"
    os.environ["DB_PATH"] = str(db_path)

    sys.path.insert(0, str(app_dir))
    sys.path.insert(0, str(app_dir / "tools"))

    import app as app_module  # noqa: E402
    import setup_groups  # noqa: E402

    print(f"[SQLite] 数据库文件：{db_path}")
    config = {"DB_BACKEND": "sqlite", "DB_PATH": str(db_path)}
    camera_url = os.environ.get("CAMERA_STREAM_URL") or "http://192.168.43.10/stream"

    print("[SQLite] 建表并写入基础演示数据 ...")
    app_module.init_db(config, camera_url)

    print("[SQLite] 初始化双微农园分组（幂等）...")
    setup_groups.main()

    con = sqlite3.connect(str(db_path))
    try:
        checks = [
            ("sys_user", "SELECT COUNT(*) FROM sys_user"),
            ("farm", "SELECT COUNT(*) FROM farm"),
            ("sensor_node", "SELECT COUNT(*) FROM sensor_node"),
            ("sensor", "SELECT COUNT(*) FROM sensor"),
            ("reading", "SELECT COUNT(*) FROM reading"),
        ]
        counts = {}
        for name, sql in checks:
            counts[name] = int(con.execute(sql).fetchone()[0])
        farms = [r[0] for r in con.execute("SELECT name FROM farm WHERE status=1 ORDER BY farm_id")]
    finally:
        con.close()

    print("[SQLite] 自检结果：" + "，".join(f"{k}={v}" for k, v in counts.items()))
    print("[SQLite] 公开农园：" + " / ".join(farms))
    if counts["sys_user"] == 0 or counts["farm"] == 0 or counts["sensor_node"] == 0:
        print("[错误] 初始化后关键表仍为空，请检查数据库文件权限或路径")
        return 3
    if counts["reading"] == 0:
        print("[警告] reading 表暂时为空，待模拟器首次上报后会写入数据")
    size_kb = db_path.stat().st_size / 1024.0
    print(f"[OK] SQLite 初始化完成（{size_kb:.0f} KB）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
