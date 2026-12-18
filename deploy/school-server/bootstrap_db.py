#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""初始化学校服务器 SQLite 数据库（幂等，可重复执行）。

- 默认（--demo）：建表、写入初始角色/权限/配置，并在空库时写入演示数据；
- --no-demo：仅建表与初始角色/权限/配置，并保证存在一个管理员账号与默认园区；
- 重复执行不会重复插入已有数据；
- --reset-admin-password 可重置 admin 密码（配合 --admin-password 或 MICROFARM_ADMIN_PASSWORD）。

用法：
    python bootstrap_db.py --app-dir /path/to/app --env-file /path/to/.env --demo
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path


def load_env_file(path: Path) -> None:
    """读取简单 KEY=VALUE 格式的 .env，不覆盖当前进程已显式设置的环境变量。"""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


def build_config(app_dir: Path) -> dict:
    return {
        "DB_BACKEND": os.environ.get("DB_BACKEND", "sqlite"),
        "DB_PATH": os.environ.get("DB_PATH", str(app_dir / "microfarm.db")),
        "UPLOAD_DIR": os.environ.get("UPLOAD_DIR", str(app_dir / "uploads")),
        "CAMERA_STREAM_URL": os.environ.get("CAMERA_STREAM_URL", "http://192.168.43.10/stream"),
    }


def ensure_admin(app_mod, config: dict, password: str | None, reset: bool) -> str:
    import db as dbx

    con = dbx.connect(config)
    try:
        role = con.execute("SELECT role_id FROM sys_role WHERE role_code='ADMIN'").fetchone()
        if not role:
            raise RuntimeError("schema.sql 未初始化 ADMIN 角色")
        user = con.execute("SELECT user_id FROM sys_user WHERE username='admin'").fetchone()
        if user is None:
            pwd = password or "admin123"
            uid = con.insert(
                "INSERT INTO sys_user (username, name, phone, email, password_hash, salt, status) "
                "VALUES (?,?,?,?,?,?,1)",
                ("admin", "系统管理员", "13800000001", "admin@example.local",
                 app_mod.hash_password(pwd), "local"))
            con.execute("INSERT INTO sys_user_role (user_id, role_id) VALUES (?,?)",
                        (uid, role["role_id"]))
            con.commit()
            return "created"
        if reset:
            if not password:
                raise ValueError("重置 admin 密码需要提供 --admin-password 或 MICROFARM_ADMIN_PASSWORD")
            con.execute("UPDATE sys_user SET password_hash=?, status=1 WHERE user_id=?",
                        (app_mod.hash_password(password), user["user_id"]))
            con.commit()
            return "reset"
        return "exists"
    finally:
        con.close()


def ensure_default_farm(app_mod, config: dict) -> None:
    import db as dbx

    con = dbx.connect(config)
    try:
        if con.execute("SELECT COUNT(*) FROM farm").fetchone()[0] > 0:
            return
        admin = con.execute("SELECT user_id FROM sys_user WHERE username='admin'").fetchone()
        owner_id = admin["user_id"] if admin else 1
        con.execute(
            "INSERT INTO farm (farm_code, name, longitude, latitude, area, owner_id, address, intro, is_public) "
            "VALUES (?,?,?,?,?,?,?,?,1)",
            ("F001", "默认微农园", 104.06, 30.67, 10.0, owner_id, "学校部署实例", "初始化默认园区"))
        con.commit()
    finally:
        con.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="微农园 SQLite 数据库初始化（幂等）")
    parser.add_argument("--app-dir", default=str(Path(__file__).resolve().parents[2] / "app"),
                        help="Flask 应用目录（包含 app.py / db.py / schema.sql）")
    parser.add_argument("--env-file", default="", help="环境变量文件路径（可选）")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--demo", dest="demo", action="store_true", help="写入演示数据（默认）")
    mode.add_argument("--no-demo", dest="demo", action="store_false", help="不写入演示数据")
    parser.set_defaults(demo=True)
    parser.add_argument("--admin-password", default="",
                        help="admin 初始/重置密码；留空时读取 MICROFARM_ADMIN_PASSWORD 或使用 admin123")
    parser.add_argument("--reset-admin-password", action="store_true",
                        help="强制重置已有 admin 账号密码（需配合 --admin-password）")
    args = parser.parse_args()

    app_dir = Path(args.app_dir).resolve()
    if not (app_dir / "app.py").is_file():
        print(f"[错误] 应用目录不正确：{app_dir}（缺少 app.py）", file=sys.stderr)
        return 2
    if args.env_file:
        load_env_file(Path(args.env_file))
    if str(app_dir) not in sys.path:
        sys.path.insert(0, str(app_dir))

    import db as dbx
    import app as app_mod

    config = build_config(app_dir)
    Path(config["UPLOAD_DIR"]).mkdir(parents=True, exist_ok=True)
    password = args.admin_password or os.environ.get("MICROFARM_ADMIN_PASSWORD", "") or None

    if args.demo:
        # init_db 内部会执行 schema.sql（含角色/权限/系统配置）并在空库时写入演示数据
        app_mod.init_db(config, config["CAMERA_STREAM_URL"])
        # 显式提供 --admin-password 时覆盖演示库默认密码；--reset-admin-password 需配合密码
        admin_state = ensure_admin(
            app_mod, config, password, bool(password) or args.reset_admin_password)
    else:
        dbx.ensure_schema(config)
        admin_state = ensure_admin(app_mod, config, password, args.reset_admin_password)
        ensure_default_farm(app_mod, config)

    con = dbx.connect(config)
    try:
        counts = {}
        for table in ("sys_user", "farm", "gateway", "sensor_node", "sensor", "camera",
                      "threshold_rule", "reading", "alarm"):
            try:
                counts[table] = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            except Exception:
                counts[table] = 0
    finally:
        con.close()

    print(f"[完成] 数据库初始化完成：{config['DB_PATH']}")
    print(f"[完成] admin 账号状态：{admin_state}"
          + ("（仍为默认密码 admin123，请尽快修改）" if admin_state != "reset" else ""))
    print("[完成] 当前数据量：" + ", ".join(f"{k}={v}" for k, v in counts.items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
