-- ============================================================
-- 微农云智——微农园智慧农业管理平台
-- 数据库建表脚本（SQLite 3）
-- 文档编号：MF-2026-001-SDD-01
-- 版本：V1.0    日期：2026-11-18
-- 说明：脚本可重复执行；执行前请确认已备份既有数据库文件。
-- ============================================================

PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;

-- ------------------------------------------------------------
-- 1. 用户、角色与权限（RBAC）
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS sys_role (
    role_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    role_code    TEXT    NOT NULL UNIQUE,
    role_name    TEXT    NOT NULL,
    description  TEXT,
    created_at   TEXT    NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS sys_permission (
    permission_id INTEGER PRIMARY KEY AUTOINCREMENT,
    code          TEXT NOT NULL UNIQUE,
    name          TEXT NOT NULL,
    module        TEXT NOT NULL,
    created_at    TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS sys_user (
    user_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    username       TEXT    NOT NULL UNIQUE,
    name           TEXT    NOT NULL,
    phone          TEXT    UNIQUE,
    email          TEXT,
    password_hash  TEXT    NOT NULL,
    salt           TEXT,
    status         INTEGER NOT NULL DEFAULT 1 CHECK (status IN (0, 1)),
    last_login_at  TEXT,
    created_at     TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
    updated_at     TEXT    NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS sys_user_role (
    user_id     INTEGER NOT NULL,
    role_id     INTEGER NOT NULL,
    granted_at  TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
    granted_by  INTEGER,
    PRIMARY KEY (user_id, role_id),
    FOREIGN KEY (user_id)    REFERENCES sys_user(user_id) ON DELETE CASCADE,
    FOREIGN KEY (role_id)    REFERENCES sys_role(role_id) ON DELETE CASCADE,
    FOREIGN KEY (granted_by) REFERENCES sys_user(user_id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS sys_role_permission (
    role_id       INTEGER NOT NULL,
    permission_id INTEGER NOT NULL,
    granted_at    TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
    PRIMARY KEY (role_id, permission_id),
    FOREIGN KEY (role_id)       REFERENCES sys_role(role_id) ON DELETE CASCADE,
    FOREIGN KEY (permission_id) REFERENCES sys_permission(permission_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS audit_log (
    log_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER,
    action      TEXT    NOT NULL,
    object_type TEXT,
    object_id   TEXT,
    ip          TEXT,
    result      INTEGER NOT NULL DEFAULT 1 CHECK (result IN (0, 1)),
    detail      TEXT,
    created_at  TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY (user_id) REFERENCES sys_user(user_id) ON DELETE SET NULL
);

-- ------------------------------------------------------------
-- 2. 微农园、网关、节点与传感器
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS farm (
    farm_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    farm_code   TEXT    NOT NULL UNIQUE,
    name        TEXT    NOT NULL,
    longitude   REAL    NOT NULL CHECK (longitude BETWEEN -180 AND 180),
    latitude    REAL    NOT NULL CHECK (latitude BETWEEN -90 AND 90),
    area        REAL    CHECK (area IS NULL OR area >= 0),
    owner_id    INTEGER NOT NULL,
    address     TEXT,
    intro       TEXT,
    is_public   INTEGER NOT NULL DEFAULT 0 CHECK (is_public IN (0, 1)),
    status      INTEGER NOT NULL DEFAULT 1 CHECK (status IN (0, 1)),
    created_at  TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
    updated_at  TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY (owner_id) REFERENCES sys_user(user_id) ON DELETE RESTRICT,
    UNIQUE (owner_id, name)
);

CREATE TABLE IF NOT EXISTS gateway (
    gateway_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    gateway_sn     TEXT    NOT NULL UNIQUE,
    model          TEXT,
    firmware       TEXT,
    ip             TEXT,
    mac            TEXT,
    status         INTEGER NOT NULL DEFAULT 0 CHECK (status IN (0, 1, 2)),
    last_heartbeat TEXT,
    farm_id        INTEGER NOT NULL,
    created_at     TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
    updated_at     TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY (farm_id) REFERENCES farm(farm_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS sensor_node (
    node_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    node_sn        TEXT    NOT NULL UNIQUE,
    node_type      TEXT    NOT NULL,
    mac            TEXT    UNIQUE,
    location       TEXT,
    status         INTEGER NOT NULL DEFAULT 0 CHECK (status IN (0, 1, 2, 3, 4)),
    battery        INTEGER CHECK (battery IS NULL OR battery BETWEEN 0 AND 100),
    rssi           INTEGER,
    last_heartbeat TEXT,
    gateway_id     INTEGER NOT NULL,
    farm_id        INTEGER NOT NULL,
    created_at     TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
    updated_at     TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY (gateway_id) REFERENCES gateway(gateway_id) ON DELETE CASCADE,
    FOREIGN KEY (farm_id)    REFERENCES farm(farm_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS sensor (
    sensor_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    sensor_code        TEXT    NOT NULL UNIQUE,
    measure_type       TEXT    NOT NULL,
    unit               TEXT    NOT NULL,
    range_min          REAL,
    range_max          REAL,
    calibration_offset REAL    NOT NULL DEFAULT 0,
    period_min         INTEGER NOT NULL DEFAULT 5 CHECK (period_min BETWEEN 1 AND 60),
    status             INTEGER NOT NULL DEFAULT 1 CHECK (status IN (0, 1)),
    node_id            INTEGER NOT NULL,
    created_at         TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY (node_id) REFERENCES sensor_node(node_id) ON DELETE CASCADE
);

-- ------------------------------------------------------------
-- 3. 采集记录、阈值规则与告警
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS reading (
    reading_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    reading_uid  TEXT    NOT NULL UNIQUE,
    sensor_id    INTEGER NOT NULL,
    node_id      INTEGER NOT NULL,
    farm_id      INTEGER NOT NULL,
    ts           TEXT    NOT NULL,
    value        REAL    NOT NULL,
    unit         TEXT,
    quality      INTEGER NOT NULL DEFAULT 0 CHECK (quality IN (0, 1, 2)),
    is_simulated INTEGER NOT NULL DEFAULT 0 CHECK (is_simulated IN (0, 1)),
    seq          INTEGER,
    created_at   TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY (sensor_id) REFERENCES sensor(sensor_id) ON DELETE CASCADE,
    FOREIGN KEY (node_id)   REFERENCES sensor_node(node_id) ON DELETE CASCADE,
    FOREIGN KEY (farm_id)   REFERENCES farm(farm_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS threshold_rule (
    rule_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    farm_id      INTEGER NOT NULL,
    metric       TEXT    NOT NULL,
    min_value    REAL,
    max_value    REAL,
    consecutive  INTEGER NOT NULL DEFAULT 3 CHECK (consecutive >= 1),
    notify_level INTEGER NOT NULL DEFAULT 2 CHECK (notify_level IN (1, 2, 3)),
    enabled      INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    created_at   TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
    UNIQUE (farm_id, metric),
    FOREIGN KEY (farm_id) REFERENCES farm(farm_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS alarm (
    alarm_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    farm_id         INTEGER NOT NULL,
    node_id         INTEGER,
    alarm_type      TEXT    NOT NULL,
    level           INTEGER NOT NULL DEFAULT 2 CHECK (level IN (1, 2, 3)),
    threshold_value REAL,
    current_value   REAL,
    status          INTEGER NOT NULL DEFAULT 0 CHECK (status IN (0, 1, 2)),
    message         TEXT,
    created_at      TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
    acknowledged_by INTEGER,
    acknowledged_at TEXT,
    closed_at       TEXT,
    FOREIGN KEY (farm_id)         REFERENCES farm(farm_id) ON DELETE CASCADE,
    FOREIGN KEY (node_id)         REFERENCES sensor_node(node_id) ON DELETE SET NULL,
    FOREIGN KEY (acknowledged_by) REFERENCES sys_user(user_id) ON DELETE SET NULL
);

-- ------------------------------------------------------------
-- 4. 视频监控与病虫害识别
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS camera (
    camera_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    farm_id     INTEGER NOT NULL,
    name        TEXT    NOT NULL,
    ip          TEXT,
    stream_url  TEXT    NOT NULL,
    resolution  TEXT,
    status      INTEGER NOT NULL DEFAULT 0 CHECK (status IN (0, 1, 2)),
    source_type TEXT    NOT NULL DEFAULT 'stream' CHECK (source_type IN ('stream', 'upload')),
    device_token_hash TEXT,
    last_frame_at TEXT,
    created_at  TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY (farm_id) REFERENCES farm(farm_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS video_record (
    record_id  INTEGER PRIMARY KEY AUTOINCREMENT,
    camera_id  INTEGER NOT NULL,
    file_path  TEXT    NOT NULL,
    start_time TEXT    NOT NULL,
    end_time   TEXT    NOT NULL,
    file_size  INTEGER,
    status     INTEGER NOT NULL DEFAULT 1 CHECK (status IN (0, 1, 2)),
    created_at TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY (camera_id) REFERENCES camera(camera_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS pest_report (
    report_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    farm_id       INTEGER NOT NULL,
    camera_id     INTEGER,
    image_path    TEXT    NOT NULL,
    pest_type     TEXT    NOT NULL,
    severity      INTEGER NOT NULL DEFAULT 1 CHECK (severity IN (1, 2, 3)),
    confidence    REAL    NOT NULL CHECK (confidence BETWEEN 0 AND 1),
    suggestion    TEXT,
    status        INTEGER NOT NULL DEFAULT 0 CHECK (status IN (0, 1, 2)),
    model_version TEXT,
    reviewed_by   INTEGER,
    reviewed_at   TEXT,
    created_at    TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY (farm_id)     REFERENCES farm(farm_id) ON DELETE CASCADE,
    FOREIGN KEY (camera_id)   REFERENCES camera(camera_id) ON DELETE SET NULL,
    FOREIGN KEY (reviewed_by) REFERENCES sys_user(user_id) ON DELETE SET NULL
);

-- ------------------------------------------------------------
-- 5. 灌溉任务、配置与系统参数
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS irrigation_task (
    task_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    farm_id      INTEGER NOT NULL,
    gateway_id   INTEGER NOT NULL,
    action       TEXT    NOT NULL CHECK (action IN ('start', 'stop')),
    duration_sec INTEGER CHECK (duration_sec IS NULL OR duration_sec BETWEEN 1 AND 3600),
    operator_id  INTEGER NOT NULL,
    status       INTEGER NOT NULL DEFAULT 0 CHECK (status IN (0, 1, 2, 3, 4)),
    nonce        TEXT    NOT NULL UNIQUE,
    started_at   TEXT,
    finished_at  TEXT,
    result       TEXT,
    created_at   TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY (farm_id)     REFERENCES farm(farm_id) ON DELETE CASCADE,
    FOREIGN KEY (gateway_id)  REFERENCES gateway(gateway_id) ON DELETE CASCADE,
    FOREIGN KEY (operator_id) REFERENCES sys_user(user_id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS system_config (
    config_key   TEXT PRIMARY KEY,
    config_value TEXT NOT NULL,
    description  TEXT,
    updated_at   TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

-- ------------------------------------------------------------
-- 6. 索引
-- ------------------------------------------------------------
CREATE INDEX IF NOT EXISTS idx_reading_sensor_ts ON reading (sensor_id, ts DESC);
CREATE INDEX IF NOT EXISTS idx_reading_node_ts   ON reading (node_id, ts DESC);
CREATE INDEX IF NOT EXISTS idx_reading_farm_ts   ON reading (farm_id, ts DESC);
CREATE INDEX IF NOT EXISTS idx_alarm_farm_status ON alarm (farm_id, status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_alarm_node        ON alarm (node_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_node_gateway      ON sensor_node (gateway_id);
CREATE INDEX IF NOT EXISTS idx_sensor_node       ON sensor (node_id);
CREATE INDEX IF NOT EXISTS idx_gateway_farm      ON gateway (farm_id);
CREATE INDEX IF NOT EXISTS idx_camera_farm       ON camera (farm_id);
CREATE INDEX IF NOT EXISTS idx_report_farm_time  ON pest_report (farm_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_report_type       ON pest_report (pest_type, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_task_farm_time    ON irrigation_task (farm_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_user_time   ON audit_log (user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_video_camera_time ON video_record (camera_id, start_time DESC);

-- ------------------------------------------------------------
-- 7. 视图
-- ------------------------------------------------------------
-- 每个传感器的最新一条有效记录
CREATE VIEW IF NOT EXISTS v_latest_reading AS
SELECT r.*
FROM reading r
JOIN (
    SELECT sensor_id, MAX(ts) AS max_ts
    FROM reading
    WHERE quality <> 2
    GROUP BY sensor_id
) t ON r.sensor_id = t.sensor_id AND r.ts = t.max_ts;

-- 园区看板汇总
CREATE VIEW IF NOT EXISTS v_farm_dashboard AS
SELECT
    f.farm_id,
    f.name,
    (SELECT COUNT(*) FROM sensor_node n WHERE n.farm_id = f.farm_id AND n.status = 1) AS online_nodes,
    (SELECT COUNT(*) FROM sensor_node n WHERE n.farm_id = f.farm_id) AS total_nodes,
    (SELECT COUNT(*) FROM alarm a WHERE a.farm_id = f.farm_id AND a.status = 0) AS open_alarms,
    (SELECT COUNT(*) FROM alarm a WHERE a.farm_id = f.farm_id
        AND date(a.created_at) = date('now', 'localtime')) AS today_alarms
FROM farm f
WHERE f.status = 1;

-- 日统计视图（按园区、传感器、日期聚合）
CREATE VIEW IF NOT EXISTS v_daily_stats AS
SELECT
    farm_id,
    sensor_id,
    date(ts) AS stat_date,
    COUNT(*) AS sample_count,
    ROUND(AVG(value), 3) AS avg_value,
    ROUND(MIN(value), 3) AS min_value,
    ROUND(MAX(value), 3) AS max_value
FROM reading
WHERE quality <> 2
GROUP BY farm_id, sensor_id, date(ts);

-- ------------------------------------------------------------
-- 8. 初始化数据（可按需执行）
-- ------------------------------------------------------------
INSERT OR IGNORE INTO sys_role (role_code, role_name, description) VALUES
    ('ADMIN',    '系统管理员', '账号、角色、系统参数与审计日志管理'),
    ('MANAGER',  '园区负责人', '所辖园区、设备与采集策略管理'),
    ('GROWER',   '种植者',     '查看数据、接收预警、执行灌溉'),
    ('VIEWER',   '普通用户',   '只读查看公开园区概况');

INSERT OR IGNORE INTO sys_permission (code, name, module) VALUES
    ('farm:view',        '查看园区',       'M1'),
    ('farm:edit',        '编辑园区',       'M1'),
    ('user:manage',      '用户与角色管理', 'M2'),
    ('device:view',      '查看设备',       'M3'),
    ('device:edit',      '编辑设备',       'M3'),
    ('data:view',        '查看数据',       'M4'),
    ('data:export',      '导出数据',       'M6'),
    ('alarm:ack',        '告警确认与关闭', 'M6'),
    ('irrigation:control','灌溉控制',      'M6'),
    ('video:view',       '查看视频',       'M7'),
    ('pest:analyze',     '病虫害识别',     'M8'),
    ('audit:view',       '查看审计日志',   'M2');

INSERT OR IGNORE INTO sys_role_permission (role_id, permission_id)
SELECT r.role_id, p.permission_id
FROM sys_role r, sys_permission p
WHERE r.role_code = 'ADMIN';

INSERT OR IGNORE INTO sys_role_permission (role_id, permission_id)
SELECT r.role_id, p.permission_id
FROM sys_role r, sys_permission p
WHERE r.role_code = 'MANAGER'
  AND p.code IN ('farm:view','farm:edit','device:view','device:edit','data:view',
                 'data:export','alarm:ack','irrigation:control','video:view','pest:analyze');

INSERT OR IGNORE INTO sys_role_permission (role_id, permission_id)
SELECT r.role_id, p.permission_id
FROM sys_role r, sys_permission p
WHERE r.role_code = 'GROWER'
  AND p.code IN ('farm:view','device:view','data:view','alarm:ack','irrigation:control',
                 'video:view','pest:analyze');

INSERT OR IGNORE INTO sys_role_permission (role_id, permission_id)
SELECT r.role_id, p.permission_id
FROM sys_role r, sys_permission p
WHERE r.role_code = 'VIEWER'
  AND p.code IN ('farm:view','data:view');

INSERT OR IGNORE INTO system_config (config_key, config_value, description) VALUES
    ('heartbeat.timeout_sec', '90',   '节点离线判定秒数'),
    ('reading.retention_days', '90',  '采集记录在线保留天数'),
    ('alarm.retention_days', '365',   '告警与识别报告保留天数'),
    ('video.retention_days', '7',     '录像保留天数'),
    ('pest.high_confidence', '0.80',  '高置信度自动推送阈值'),
    ('pest.review_confidence', '0.60','人工复核下限阈值'),
    ('irrigation.min_water_level', '0', '灌溉启动最低液位（0 表示不启用液位保护）');
