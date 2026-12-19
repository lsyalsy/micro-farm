# 项目归档与样例数据

## 1. 归档范围

本仓库为课程项目的归档版本（`v1.2.0` 起包含完全合成的脱敏样例数据）。仓库包含：

- 应用源码、模拟器、硬件参考、边缘网关/视频套件、部署脚本与文档；
- 完全合成的脱敏样例库：`samples/microfarm-sample.db` 及说明 `samples/README.md`；
- 生成样例库的可复现脚本：`scripts/build_sample_db.py`（使用临时目录新建空库并注入合成数据）。

**以下内容明确不在仓库中：**

- 生产数据库/学校部署数据库（含任何真实读数、真实园区名、真实节点/网关信息）；
- 真实 `audit_log` 审计日志记录；
- 上传文件、抓拍图片、录像、病虫害识别图片等运行产物（`uploads/`、`data/`、`logs/` 等）；
- 真实用户名/手机号/邮箱、真实 IP/域名、推流/设备 Token、AccessKey、密码等任何凭据（仓库仅保留 `.env.example` 模板）。

## 2. 样例库内容与边界

`samples/microfarm-sample.db` 由 `scripts/build_sample_db.py` 生成：

- 2 个示例农场（“示例农场 A / B”）、2 个示例网关、2 个示例节点；
- 13 个传感器（`S-01..S-13`），覆盖土壤/空气/光照/风速风向/EC/氮磷钾/降雨等指标；
- 24 小时、5 分钟间隔读数：289 × 13 = 3757 行；
- 少量合成阈值规则（7 条）、合成告警（4 条）、合成灌溉任务/回执（4 条）；
- 唯一演示账号：`demo` / `Demo@12345`（角色 ADMIN；仅本地演示，上线必须修改或删除）；
- `audit_log`、`camera`、`video_record`、`pest_report` 等均为空表，不包含审计日志、摄像头凭据或上传/图片路径。

样例库中所有文本值均经过校验：不包含 IP 地址、URL、上传路径、真实园区/学校名称，且 `sys_user` 仅包含 `demo` 一个演示账号。

## 3. 校验方式

已执行/可复现的校验：

```bash
# 生成并校验（PRAGMA integrity_check、表数量、行数、时间范围、文本脱敏）
python3 scripts/build_sample_db.py

# 只读检查（示例）
sqlite3 samples/microfarm-sample.db "PRAGMA integrity_check;"
sqlite3 samples/microfarm-sample.db \
  "SELECT COUNT(*) AS farms FROM farm; SELECT COUNT(*) AS sensors FROM sensor; SELECT COUNT(*) AS readings FROM reading;"

# 应用冒烟（复制到临时目录，避免修改样例文件；登录 demo / Demo@12345，访问 /screen 与 /api/screen/dashboard）
python3 -m pytest -q app/tests/test_sample_database.py
```

## 4. 本地启动样例库

详见 [samples/README.md](../samples/README.md)。核心步骤：

```bash
cp samples/microfarm-sample.db /tmp/microfarm-sample.db
mkdir -p /tmp/microfarm-uploads
cd app
DB_BACKEND=sqlite DB_PATH=/tmp/microfarm-sample.db UPLOAD_DIR=/tmp/microfarm-uploads \
SCREEN_BACKFILL_ENABLED=0 python app.py
```

- 演示账号：`demo` / `Demo@12345`（仅本地演示，上线必须改）；
- 样例库仅用于演示/归档，不得当作生产数据使用。

## 5. 与生产数据清理的关系

- 默认 `SCREEN_BACKFILL_ENABLED=0`，启动/重载/健康检查/大屏 GET 不会写入演示补点；
- 历史生产补点清理见 [screen-backfill-cleanup.md](screen-backfill-cleanup.md)；样例库生成器不读取任何生产数据库。
