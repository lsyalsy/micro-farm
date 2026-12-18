-- ============================================================
-- 微农云智——微农园智慧农业管理平台
-- 数据库建表脚本（Microsoft SQL Server）
-- 说明：脚本可重复执行；应用启动时会自动建库并执行本脚本。
-- ============================================================

-- ------------------------------------------------------------
-- 1. 用户、角色与权限（RBAC）
-- ------------------------------------------------------------
IF OBJECT_ID(N'dbo.sys_role', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.sys_role (
        role_id     INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_sys_role PRIMARY KEY,
        role_code   NVARCHAR(50)  NOT NULL CONSTRAINT UQ_sys_role_code UNIQUE,
        role_name   NVARCHAR(100) NOT NULL,
        description NVARCHAR(500) NULL,
        created_at  DATETIME2(0)  NOT NULL CONSTRAINT DF_sys_role_created DEFAULT (SYSDATETIME())
    );
END;
GO

IF OBJECT_ID(N'dbo.sys_permission', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.sys_permission (
        permission_id INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_sys_permission PRIMARY KEY,
        code          NVARCHAR(50)  NOT NULL CONSTRAINT UQ_sys_permission_code UNIQUE,
        name          NVARCHAR(100) NOT NULL,
        module        NVARCHAR(20)  NOT NULL,
        created_at    DATETIME2(0)  NOT NULL CONSTRAINT DF_sys_permission_created DEFAULT (SYSDATETIME())
    );
END;
GO

IF OBJECT_ID(N'dbo.sys_user', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.sys_user (
        user_id       INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_sys_user PRIMARY KEY,
        username      NVARCHAR(50)  NOT NULL CONSTRAINT UQ_sys_user_username UNIQUE,
        name          NVARCHAR(100) NOT NULL,
        phone         NVARCHAR(20)  NULL,
        email         NVARCHAR(100) NULL,
        password_hash NVARCHAR(255) NOT NULL,
        salt          NVARCHAR(64)  NULL,
        status        INT NOT NULL CONSTRAINT DF_sys_user_status DEFAULT (1)
                      CONSTRAINT CK_sys_user_status CHECK (status IN (0, 1)),
        last_login_at DATETIME2(0) NULL,
        created_at    DATETIME2(0) NOT NULL CONSTRAINT DF_sys_user_created DEFAULT (SYSDATETIME()),
        updated_at    DATETIME2(0) NOT NULL CONSTRAINT DF_sys_user_updated DEFAULT (SYSDATETIME())
    );
END;
GO

IF OBJECT_ID(N'dbo.sys_user_role', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.sys_user_role (
        user_id    INT NOT NULL,
        role_id    INT NOT NULL,
        granted_at DATETIME2(0) NOT NULL CONSTRAINT DF_sys_user_role_granted DEFAULT (SYSDATETIME()),
        granted_by INT NULL,
        CONSTRAINT PK_sys_user_role PRIMARY KEY (user_id, role_id),
        CONSTRAINT FK_sys_user_role_user FOREIGN KEY (user_id)
            REFERENCES dbo.sys_user(user_id) ON DELETE CASCADE,
        CONSTRAINT FK_sys_user_role_role FOREIGN KEY (role_id)
            REFERENCES dbo.sys_role(role_id) ON DELETE CASCADE,
        CONSTRAINT FK_sys_user_role_granted_by FOREIGN KEY (granted_by)
            REFERENCES dbo.sys_user(user_id)
    );
END;
GO

IF OBJECT_ID(N'dbo.sys_role_permission', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.sys_role_permission (
        role_id       INT NOT NULL,
        permission_id INT NOT NULL,
        granted_at    DATETIME2(0) NOT NULL CONSTRAINT DF_sys_role_permission_granted DEFAULT (SYSDATETIME()),
        CONSTRAINT PK_sys_role_permission PRIMARY KEY (role_id, permission_id),
        CONSTRAINT FK_sys_role_permission_role FOREIGN KEY (role_id)
            REFERENCES dbo.sys_role(role_id) ON DELETE CASCADE,
        CONSTRAINT FK_sys_role_permission_perm FOREIGN KEY (permission_id)
            REFERENCES dbo.sys_permission(permission_id) ON DELETE CASCADE
    );
END;
GO

IF OBJECT_ID(N'dbo.audit_log', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.audit_log (
        log_id      INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_audit_log PRIMARY KEY,
        user_id     INT NULL,
        action      NVARCHAR(50)  NOT NULL,
        object_type NVARCHAR(50)  NULL,
        object_id   NVARCHAR(100) NULL,
        ip          NVARCHAR(50)  NULL,
        result      INT NOT NULL CONSTRAINT DF_audit_log_result DEFAULT (1)
                    CONSTRAINT CK_audit_log_result CHECK (result IN (0, 1)),
        detail      NVARCHAR(MAX) NULL,
        created_at  DATETIME2(0) NOT NULL CONSTRAINT DF_audit_log_created DEFAULT (SYSDATETIME()),
        CONSTRAINT FK_audit_log_user FOREIGN KEY (user_id)
            REFERENCES dbo.sys_user(user_id)
    );
END;
GO

-- ------------------------------------------------------------
-- 2. 微农园、网关、节点与传感器
-- ------------------------------------------------------------
IF OBJECT_ID(N'dbo.farm', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.farm (
        farm_id    INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_farm PRIMARY KEY,
        farm_code  NVARCHAR(50)  NOT NULL CONSTRAINT UQ_farm_code UNIQUE,
        name       NVARCHAR(100) NOT NULL,
        longitude  FLOAT NOT NULL CONSTRAINT CK_farm_longitude CHECK (longitude BETWEEN -180 AND 180),
        latitude   FLOAT NOT NULL CONSTRAINT CK_farm_latitude CHECK (latitude BETWEEN -90 AND 90),
        area       FLOAT NULL CONSTRAINT CK_farm_area CHECK (area IS NULL OR area >= 0),
        owner_id   INT NOT NULL,
        address    NVARCHAR(500) NULL,
        intro      NVARCHAR(MAX) NULL,
        is_public  INT NOT NULL CONSTRAINT DF_farm_public DEFAULT (0)
                   CONSTRAINT CK_farm_public CHECK (is_public IN (0, 1)),
        status     INT NOT NULL CONSTRAINT DF_farm_status DEFAULT (1)
                   CONSTRAINT CK_farm_status CHECK (status IN (0, 1)),
        created_at DATETIME2(0) NOT NULL CONSTRAINT DF_farm_created DEFAULT (SYSDATETIME()),
        updated_at DATETIME2(0) NOT NULL CONSTRAINT DF_farm_updated DEFAULT (SYSDATETIME()),
        CONSTRAINT FK_farm_owner FOREIGN KEY (owner_id) REFERENCES dbo.sys_user(user_id),
        CONSTRAINT UQ_farm_owner_name UNIQUE (owner_id, name)
    );
END;
GO

IF OBJECT_ID(N'dbo.gateway', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.gateway (
        gateway_id     INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_gateway PRIMARY KEY,
        gateway_sn     NVARCHAR(50)  NOT NULL CONSTRAINT UQ_gateway_sn UNIQUE,
        model          NVARCHAR(100) NULL,
        firmware       NVARCHAR(100) NULL,
        ip             NVARCHAR(50)  NULL,
        mac            NVARCHAR(50)  NULL,
        status         INT NOT NULL CONSTRAINT DF_gateway_status DEFAULT (0)
                       CONSTRAINT CK_gateway_status CHECK (status IN (0, 1, 2)),
        last_heartbeat DATETIME2(0) NULL,
        farm_id        INT NOT NULL,
        created_at     DATETIME2(0) NOT NULL CONSTRAINT DF_gateway_created DEFAULT (SYSDATETIME()),
        updated_at     DATETIME2(0) NOT NULL CONSTRAINT DF_gateway_updated DEFAULT (SYSDATETIME()),
        CONSTRAINT FK_gateway_farm FOREIGN KEY (farm_id)
            REFERENCES dbo.farm(farm_id) ON DELETE CASCADE
    );
END;
GO

IF OBJECT_ID(N'dbo.sensor_node', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.sensor_node (
        node_id        INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_sensor_node PRIMARY KEY,
        node_sn        NVARCHAR(50)  NOT NULL CONSTRAINT UQ_sensor_node_sn UNIQUE,
        node_type      NVARCHAR(50)  NOT NULL,
        mac            NVARCHAR(50)  NULL,
        location       NVARCHAR(200) NULL,
        status         INT NOT NULL CONSTRAINT DF_sensor_node_status DEFAULT (0)
                       CONSTRAINT CK_sensor_node_status CHECK (status IN (0, 1, 2, 3, 4)),
        battery        INT NULL CONSTRAINT CK_sensor_node_battery CHECK (battery IS NULL OR battery BETWEEN 0 AND 100),
        rssi           INT NULL,
        last_heartbeat DATETIME2(0) NULL,
        gateway_id     INT NOT NULL,
        farm_id        INT NOT NULL,
        created_at     DATETIME2(0) NOT NULL CONSTRAINT DF_sensor_node_created DEFAULT (SYSDATETIME()),
        updated_at     DATETIME2(0) NOT NULL CONSTRAINT DF_sensor_node_updated DEFAULT (SYSDATETIME()),
        CONSTRAINT FK_sensor_node_gateway FOREIGN KEY (gateway_id)
            REFERENCES dbo.gateway(gateway_id) ON DELETE CASCADE,
        CONSTRAINT FK_sensor_node_farm FOREIGN KEY (farm_id)
            REFERENCES dbo.farm(farm_id)
    );
END;
GO

IF OBJECT_ID(N'dbo.sensor', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.sensor (
        sensor_id          INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_sensor PRIMARY KEY,
        sensor_code        NVARCHAR(50) NOT NULL CONSTRAINT UQ_sensor_code UNIQUE,
        measure_type       NVARCHAR(50) NOT NULL,
        unit               NVARCHAR(20) NOT NULL,
        range_min          FLOAT NULL,
        range_max          FLOAT NULL,
        calibration_offset FLOAT NOT NULL CONSTRAINT DF_sensor_offset DEFAULT (0),
        period_min         INT NOT NULL CONSTRAINT DF_sensor_period DEFAULT (5)
                           CONSTRAINT CK_sensor_period CHECK (period_min BETWEEN 1 AND 60),
        status             INT NOT NULL CONSTRAINT DF_sensor_status DEFAULT (1)
                           CONSTRAINT CK_sensor_status CHECK (status IN (0, 1)),
        node_id            INT NOT NULL,
        created_at         DATETIME2(0) NOT NULL CONSTRAINT DF_sensor_created DEFAULT (SYSDATETIME()),
        CONSTRAINT FK_sensor_node FOREIGN KEY (node_id)
            REFERENCES dbo.sensor_node(node_id) ON DELETE CASCADE
    );
END;
GO

-- ------------------------------------------------------------
-- 3. 采集记录、阈值规则与告警
-- ------------------------------------------------------------
IF OBJECT_ID(N'dbo.reading', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.reading (
        reading_id   INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_reading PRIMARY KEY,
        reading_uid  NVARCHAR(100) NOT NULL CONSTRAINT UQ_reading_uid UNIQUE,
        sensor_id    INT NOT NULL,
        node_id      INT NOT NULL,
        farm_id      INT NOT NULL,
        ts           DATETIME2(0) NOT NULL,
        value        FLOAT NOT NULL,
        unit         NVARCHAR(20) NULL,
        quality      INT NOT NULL CONSTRAINT DF_reading_quality DEFAULT (0)
                     CONSTRAINT CK_reading_quality CHECK (quality IN (0, 1, 2)),
        is_simulated INT NOT NULL CONSTRAINT DF_reading_simulated DEFAULT (0)
                     CONSTRAINT CK_reading_simulated CHECK (is_simulated IN (0, 1)),
        seq          INT NULL,
        created_at   DATETIME2(0) NOT NULL CONSTRAINT DF_reading_created DEFAULT (SYSDATETIME()),
        CONSTRAINT FK_reading_sensor FOREIGN KEY (sensor_id)
            REFERENCES dbo.sensor(sensor_id) ON DELETE CASCADE,
        CONSTRAINT FK_reading_node FOREIGN KEY (node_id)
            REFERENCES dbo.sensor_node(node_id),
        CONSTRAINT FK_reading_farm FOREIGN KEY (farm_id)
            REFERENCES dbo.farm(farm_id)
    );
END;
GO

IF OBJECT_ID(N'dbo.threshold_rule', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.threshold_rule (
        rule_id      INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_threshold_rule PRIMARY KEY,
        farm_id      INT NOT NULL,
        metric       NVARCHAR(50) NOT NULL,
        min_value    FLOAT NULL,
        max_value    FLOAT NULL,
        consecutive  INT NOT NULL CONSTRAINT DF_threshold_consecutive DEFAULT (3)
                     CONSTRAINT CK_threshold_consecutive CHECK (consecutive >= 1),
        notify_level INT NOT NULL CONSTRAINT DF_threshold_level DEFAULT (2)
                     CONSTRAINT CK_threshold_level CHECK (notify_level IN (1, 2, 3)),
        enabled      INT NOT NULL CONSTRAINT DF_threshold_enabled DEFAULT (1)
                     CONSTRAINT CK_threshold_enabled CHECK (enabled IN (0, 1)),
        created_at   DATETIME2(0) NOT NULL CONSTRAINT DF_threshold_created DEFAULT (SYSDATETIME()),
        CONSTRAINT UQ_threshold_farm_metric UNIQUE (farm_id, metric),
        CONSTRAINT FK_threshold_farm FOREIGN KEY (farm_id)
            REFERENCES dbo.farm(farm_id) ON DELETE CASCADE
    );
END;
GO

IF OBJECT_ID(N'dbo.alarm', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.alarm (
        alarm_id        INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_alarm PRIMARY KEY,
        farm_id         INT NOT NULL,
        node_id         INT NULL,
        alarm_type      NVARCHAR(50) NOT NULL,
        level           INT NOT NULL CONSTRAINT DF_alarm_level DEFAULT (2)
                        CONSTRAINT CK_alarm_level CHECK (level IN (1, 2, 3)),
        threshold_value FLOAT NULL,
        current_value   FLOAT NULL,
        status          INT NOT NULL CONSTRAINT DF_alarm_status DEFAULT (0)
                        CONSTRAINT CK_alarm_status CHECK (status IN (0, 1, 2)),
        message         NVARCHAR(500) NULL,
        created_at      DATETIME2(0) NOT NULL CONSTRAINT DF_alarm_created DEFAULT (SYSDATETIME()),
        acknowledged_by INT NULL,
        acknowledged_at DATETIME2(0) NULL,
        closed_at       DATETIME2(0) NULL,
        CONSTRAINT FK_alarm_farm FOREIGN KEY (farm_id)
            REFERENCES dbo.farm(farm_id) ON DELETE CASCADE,
        CONSTRAINT FK_alarm_node FOREIGN KEY (node_id)
            REFERENCES dbo.sensor_node(node_id),
        CONSTRAINT FK_alarm_ack_user FOREIGN KEY (acknowledged_by)
            REFERENCES dbo.sys_user(user_id)
    );
END;
GO

-- ------------------------------------------------------------
-- 4. 视频监控与病虫害识别
-- ------------------------------------------------------------
IF OBJECT_ID(N'dbo.camera', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.camera (
        camera_id  INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_camera PRIMARY KEY,
        farm_id    INT NOT NULL,
        name       NVARCHAR(100) NOT NULL,
        ip         NVARCHAR(50)  NULL,
        stream_url NVARCHAR(500) NOT NULL,
        resolution NVARCHAR(50)  NULL,
        status     INT NOT NULL CONSTRAINT DF_camera_status DEFAULT (0)
                   CONSTRAINT CK_camera_status CHECK (status IN (0, 1, 2)),
        source_type NVARCHAR(16) NOT NULL CONSTRAINT DF_camera_source_type DEFAULT N'stream'
                   CONSTRAINT CK_camera_source_type CHECK (source_type IN (N'stream', N'upload')),
        device_token_hash NVARCHAR(64) NULL,
        last_frame_at DATETIME2(0) NULL,
        created_at DATETIME2(0) NOT NULL CONSTRAINT DF_camera_created DEFAULT (SYSDATETIME()),
        CONSTRAINT FK_camera_farm FOREIGN KEY (farm_id)
            REFERENCES dbo.farm(farm_id) ON DELETE CASCADE
    );
END;
GO

IF OBJECT_ID(N'dbo.video_record', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.video_record (
        record_id  INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_video_record PRIMARY KEY,
        camera_id  INT NOT NULL,
        file_path  NVARCHAR(500) NOT NULL,
        start_time DATETIME2(0) NOT NULL,
        end_time   DATETIME2(0) NOT NULL,
        file_size  BIGINT NULL,
        status     INT NOT NULL CONSTRAINT DF_video_record_status DEFAULT (1)
                   CONSTRAINT CK_video_record_status CHECK (status IN (0, 1, 2)),
        created_at DATETIME2(0) NOT NULL CONSTRAINT DF_video_record_created DEFAULT (SYSDATETIME()),
        CONSTRAINT FK_video_record_camera FOREIGN KEY (camera_id)
            REFERENCES dbo.camera(camera_id) ON DELETE CASCADE
    );
END;
GO

IF OBJECT_ID(N'dbo.pest_report', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.pest_report (
        report_id     INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_pest_report PRIMARY KEY,
        farm_id       INT NOT NULL,
        camera_id     INT NULL,
        image_path    NVARCHAR(500) NOT NULL,
        pest_type     NVARCHAR(50)  NOT NULL,
        severity      INT NOT NULL CONSTRAINT DF_pest_severity DEFAULT (1)
                      CONSTRAINT CK_pest_severity CHECK (severity IN (1, 2, 3)),
        confidence    FLOAT NOT NULL CONSTRAINT CK_pest_confidence CHECK (confidence BETWEEN 0 AND 1),
        suggestion    NVARCHAR(MAX) NULL,
        status        INT NOT NULL CONSTRAINT DF_pest_status DEFAULT (0)
                      CONSTRAINT CK_pest_status CHECK (status IN (0, 1, 2)),
        model_version NVARCHAR(50)  NULL,
        reviewed_by   INT NULL,
        reviewed_at   DATETIME2(0) NULL,
        created_at    DATETIME2(0) NOT NULL CONSTRAINT DF_pest_created DEFAULT (SYSDATETIME()),
        CONSTRAINT FK_pest_farm FOREIGN KEY (farm_id)
            REFERENCES dbo.farm(farm_id) ON DELETE CASCADE,
        CONSTRAINT FK_pest_camera FOREIGN KEY (camera_id)
            REFERENCES dbo.camera(camera_id),
        CONSTRAINT FK_pest_reviewed_by FOREIGN KEY (reviewed_by)
            REFERENCES dbo.sys_user(user_id)
    );
END;
GO

-- ------------------------------------------------------------
-- 5. 灌溉任务、配置与系统参数
-- ------------------------------------------------------------
IF OBJECT_ID(N'dbo.irrigation_task', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.irrigation_task (
        task_id      INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_irrigation_task PRIMARY KEY,
        farm_id      INT NOT NULL,
        gateway_id   INT NOT NULL,
        action       NVARCHAR(10) NOT NULL CONSTRAINT CK_irrigation_action CHECK (action IN ('start', 'stop')),
        duration_sec INT NULL CONSTRAINT CK_irrigation_duration CHECK (duration_sec IS NULL OR duration_sec BETWEEN 1 AND 3600),
        operator_id  INT NOT NULL,
        status       INT NOT NULL CONSTRAINT DF_irrigation_status DEFAULT (0)
                     CONSTRAINT CK_irrigation_status CHECK (status IN (0, 1, 2, 3, 4)),
        nonce        NVARCHAR(100) NOT NULL CONSTRAINT UQ_irrigation_nonce UNIQUE,
        started_at   DATETIME2(0) NULL,
        finished_at  DATETIME2(0) NULL,
        result       NVARCHAR(500) NULL,
        created_at   DATETIME2(0) NOT NULL CONSTRAINT DF_irrigation_created DEFAULT (SYSDATETIME()),
        CONSTRAINT FK_irrigation_farm FOREIGN KEY (farm_id)
            REFERENCES dbo.farm(farm_id) ON DELETE CASCADE,
        CONSTRAINT FK_irrigation_gateway FOREIGN KEY (gateway_id)
            REFERENCES dbo.gateway(gateway_id),
        CONSTRAINT FK_irrigation_operator FOREIGN KEY (operator_id)
            REFERENCES dbo.sys_user(user_id)
    );
END;
GO

IF OBJECT_ID(N'dbo.system_config', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.system_config (
        config_key   NVARCHAR(100) NOT NULL CONSTRAINT PK_system_config PRIMARY KEY,
        config_value NVARCHAR(500) NOT NULL,
        description  NVARCHAR(500) NULL,
        updated_at   DATETIME2(0) NOT NULL CONSTRAINT DF_system_config_updated DEFAULT (SYSDATETIME())
    );
END;
GO

-- ------------------------------------------------------------
-- 6. 基础数据（幂等）
-- ------------------------------------------------------------
IF NOT EXISTS (SELECT 1 FROM dbo.sys_role)
BEGIN
    INSERT INTO dbo.sys_role (role_code, role_name, description) VALUES
        (N'ADMIN',   N'系统管理员', N'账号、角色、系统参数与审计日志管理'),
        (N'MANAGER', N'园区负责人', N'所辖园区、设备与采集策略管理'),
        (N'GROWER',  N'种植者',     N'查看数据、接收预警、执行灌溉'),
        (N'VIEWER',  N'普通用户',   N'只读查看公开园区概况');
END;
GO

IF NOT EXISTS (SELECT 1 FROM dbo.sys_permission)
BEGIN
    INSERT INTO dbo.sys_permission (code, name, module) VALUES
        (N'farm:view',         N'查看园区',       N'M1'),
        (N'farm:edit',         N'编辑园区',       N'M1'),
        (N'user:manage',       N'用户与角色管理', N'M2'),
        (N'device:view',       N'查看设备',       N'M3'),
        (N'device:edit',       N'编辑设备',       N'M3'),
        (N'data:view',         N'查看数据',       N'M4'),
        (N'data:export',       N'导出数据',       N'M6'),
        (N'alarm:ack',         N'告警确认与关闭', N'M6'),
        (N'irrigation:control',N'灌溉控制',       N'M6'),
        (N'video:view',        N'查看视频',       N'M7'),
        (N'pest:analyze',      N'病虫害识别',     N'M8'),
        (N'audit:view',        N'查看审计日志',   N'M2');
END;
GO

INSERT INTO dbo.sys_role_permission (role_id, permission_id)
SELECT r.role_id, p.permission_id
FROM dbo.sys_role r CROSS JOIN dbo.sys_permission p
WHERE r.role_code = N'ADMIN'
  AND NOT EXISTS (SELECT 1 FROM dbo.sys_role_permission rp
                  WHERE rp.role_id = r.role_id AND rp.permission_id = p.permission_id);
GO

INSERT INTO dbo.sys_role_permission (role_id, permission_id)
SELECT r.role_id, p.permission_id
FROM dbo.sys_role r CROSS JOIN dbo.sys_permission p
WHERE r.role_code = N'MANAGER'
  AND p.code IN (N'farm:view', N'farm:edit', N'device:view', N'device:edit', N'data:view',
                 N'data:export', N'alarm:ack', N'irrigation:control', N'video:view', N'pest:analyze')
  AND NOT EXISTS (SELECT 1 FROM dbo.sys_role_permission rp
                  WHERE rp.role_id = r.role_id AND rp.permission_id = p.permission_id);
GO

INSERT INTO dbo.sys_role_permission (role_id, permission_id)
SELECT r.role_id, p.permission_id
FROM dbo.sys_role r CROSS JOIN dbo.sys_permission p
WHERE r.role_code = N'GROWER'
  AND p.code IN (N'farm:view', N'device:view', N'data:view', N'alarm:ack', N'irrigation:control',
                 N'video:view', N'pest:analyze')
  AND NOT EXISTS (SELECT 1 FROM dbo.sys_role_permission rp
                  WHERE rp.role_id = r.role_id AND rp.permission_id = p.permission_id);
GO

INSERT INTO dbo.sys_role_permission (role_id, permission_id)
SELECT r.role_id, p.permission_id
FROM dbo.sys_role r CROSS JOIN dbo.sys_permission p
WHERE r.role_code = N'VIEWER'
  AND p.code IN (N'farm:view', N'data:view')
  AND NOT EXISTS (SELECT 1 FROM dbo.sys_role_permission rp
                  WHERE rp.role_id = r.role_id AND rp.permission_id = p.permission_id);
GO

IF NOT EXISTS (SELECT 1 FROM dbo.system_config)
BEGIN
    INSERT INTO dbo.system_config (config_key, config_value, description) VALUES
        (N'heartbeat.timeout_sec',      N'90',   N'节点离线判定秒数'),
        (N'reading.retention_days',     N'90',   N'采集记录在线保留天数'),
        (N'alarm.retention_days',       N'365',  N'告警与识别报告保留天数'),
        (N'video.retention_days',       N'7',    N'录像保留天数'),
        (N'pest.high_confidence',       N'0.80', N'高置信度自动推送阈值'),
        (N'pest.review_confidence',     N'0.60', N'人工复核下限阈值');
END;
GO

-- ------------------------------------------------------------
-- 6. 索引
-- ------------------------------------------------------------
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'idx_reading_sensor_ts' AND object_id = OBJECT_ID(N'dbo.reading'))
    CREATE INDEX idx_reading_sensor_ts ON dbo.reading (sensor_id, ts DESC);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'idx_reading_node_ts' AND object_id = OBJECT_ID(N'dbo.reading'))
    CREATE INDEX idx_reading_node_ts ON dbo.reading (node_id, ts DESC);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'idx_reading_farm_ts' AND object_id = OBJECT_ID(N'dbo.reading'))
    CREATE INDEX idx_reading_farm_ts ON dbo.reading (farm_id, ts DESC);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'idx_alarm_farm_status' AND object_id = OBJECT_ID(N'dbo.alarm'))
    CREATE INDEX idx_alarm_farm_status ON dbo.alarm (farm_id, status, created_at DESC);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'idx_alarm_node' AND object_id = OBJECT_ID(N'dbo.alarm'))
    CREATE INDEX idx_alarm_node ON dbo.alarm (node_id, created_at DESC);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'idx_node_gateway' AND object_id = OBJECT_ID(N'dbo.sensor_node'))
    CREATE INDEX idx_node_gateway ON dbo.sensor_node (gateway_id);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'idx_sensor_node' AND object_id = OBJECT_ID(N'dbo.sensor'))
    CREATE INDEX idx_sensor_node ON dbo.sensor (node_id);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'idx_gateway_farm' AND object_id = OBJECT_ID(N'dbo.gateway'))
    CREATE INDEX idx_gateway_farm ON dbo.gateway (farm_id);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'idx_camera_farm' AND object_id = OBJECT_ID(N'dbo.camera'))
    CREATE INDEX idx_camera_farm ON dbo.camera (farm_id);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'idx_report_farm_time' AND object_id = OBJECT_ID(N'dbo.pest_report'))
    CREATE INDEX idx_report_farm_time ON dbo.pest_report (farm_id, created_at DESC);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'idx_report_type' AND object_id = OBJECT_ID(N'dbo.pest_report'))
    CREATE INDEX idx_report_type ON dbo.pest_report (pest_type, created_at DESC);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'idx_task_farm_time' AND object_id = OBJECT_ID(N'dbo.irrigation_task'))
    CREATE INDEX idx_task_farm_time ON dbo.irrigation_task (farm_id, created_at DESC);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'idx_audit_user_time' AND object_id = OBJECT_ID(N'dbo.audit_log'))
    CREATE INDEX idx_audit_user_time ON dbo.audit_log (user_id, created_at DESC);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'idx_video_camera_time' AND object_id = OBJECT_ID(N'dbo.video_record'))
    CREATE INDEX idx_video_camera_time ON dbo.video_record (camera_id, start_time DESC);
GO
-- 允许 NULL 的唯一列使用筛选索引（SQL Server 的 UNIQUE 约束只允许一个 NULL）
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'UX_sys_user_phone' AND object_id = OBJECT_ID(N'dbo.sys_user'))
    CREATE UNIQUE INDEX UX_sys_user_phone ON dbo.sys_user (phone) WHERE phone IS NOT NULL;
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'UX_sensor_node_mac' AND object_id = OBJECT_ID(N'dbo.sensor_node'))
    CREATE UNIQUE INDEX UX_sensor_node_mac ON dbo.sensor_node (mac) WHERE mac IS NOT NULL;
GO

-- ------------------------------------------------------------
-- 7. 视图
-- ------------------------------------------------------------
CREATE OR ALTER VIEW dbo.v_latest_reading AS
SELECT r.*
FROM dbo.reading r
JOIN (
    SELECT sensor_id, MAX(ts) AS max_ts
    FROM dbo.reading
    WHERE quality <> 2
    GROUP BY sensor_id
) t ON r.sensor_id = t.sensor_id AND r.ts = t.max_ts;
GO

CREATE OR ALTER VIEW dbo.v_farm_dashboard AS
SELECT
    f.farm_id,
    f.name,
    (SELECT COUNT(*) FROM dbo.sensor_node n WHERE n.farm_id = f.farm_id AND n.status = 1) AS online_nodes,
    (SELECT COUNT(*) FROM dbo.sensor_node n WHERE n.farm_id = f.farm_id) AS total_nodes,
    (SELECT COUNT(*) FROM dbo.alarm a WHERE a.farm_id = f.farm_id AND a.status = 0) AS open_alarms,
    (SELECT COUNT(*) FROM dbo.alarm a WHERE a.farm_id = f.farm_id
        AND CAST(a.created_at AS date) = CAST(GETDATE() AS date)) AS today_alarms
FROM dbo.farm f
WHERE f.status = 1;
GO

CREATE OR ALTER VIEW dbo.v_daily_stats AS
SELECT
    farm_id,
    sensor_id,
    CAST(ts AS date) AS stat_date,
    COUNT(*) AS sample_count,
    ROUND(AVG(value), 3) AS avg_value,
    ROUND(MIN(value), 3) AS min_value,
    ROUND(MAX(value), 3) AS max_value
FROM dbo.reading
WHERE quality <> 2
GROUP BY farm_id, sensor_id, CAST(ts AS date);
GO
