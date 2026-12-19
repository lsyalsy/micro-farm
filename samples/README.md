# 样例数据库（`samples/microfarm-sample.db`）

> **合成数据，不含生产数据。** 本目录数据库由 `scripts/build_sample_db.py` 使用仓库内的建表逻辑在临时目录全新生成，未使用、未复制、未导出任何生产数据库、审计日志、上传文件、真实用户名、真实 IP、真实域名或凭据。

## 1. 用途

- 用于本地体验/归档验收：无需真实传感器或生产数据即可打开登录页、数据大屏和主要查询接口；
- 用于自动化测试（`app/tests/test_sample_database.py` 会复制到临时目录加载验证，不修改本文件）；
- 不包含真实摄像头地址/上传文件/病虫害图片，也不包含真实设备上报历史。

## 2. 数据概况

- **文件**：`samples/microfarm-sample.db`（约 1.2 MB，小于 5 MB）
- **示例农场**：2 个（`示例农场 A`、`示例农场 B`，均为合成名称/合成地址/占位坐标）
- **示例节点/网关**：2 个示例节点（`NODE-SAMPLE-01` / `NODE-SAMPLE-02`）与 2 个示例网关
- **传感器**：13 个（`S-01..S-13`，覆盖土壤温湿度/pH/EC/氮磷钾、空气温湿度、光照、风速风向、降雨）
- **读数**：24 小时、5 分钟间隔，289 个时间点 × 13 个传感器 = **3757 行**
- **合成业务数据**：7 条阈值规则、4 条合成告警（含已确认/已关闭）、4 条合成灌溉任务/回执
- **空表**：`audit_log`（0 条审计日志）、`camera` / `video_record` / `pest_report`（无摄像头凭据、无上传文件/图片）
- **唯一账号**：`demo` / `Demo@12345`（角色 ADMIN，名称“演示账号（仅本地演示）”）

> 生成时间：2026-12-19；读数范围：2026-12-18 08:22 ~ 2026-12-19 08:22（本地时间）。重新生成后时间范围会随生成时刻变化。

## 3. 启动方式（仅本地演示）

为避免应用启动/登录写入 WAL 或审计日志影响仓库中的样例文件，建议先复制到临时位置再启动：

```bash
# 1) 复制一份工作副本（不要直接改仓库里的样例库）
cp samples/microfarm-sample.db /tmp/microfarm-sample.db
mkdir -p /tmp/microfarm-uploads

# 2) 启动后端（示例：监听 127.0.0.1:5001；默认保持 SCREEN_BACKFILL_ENABLED 关闭）
cd app
DB_BACKEND=sqlite \
DB_PATH=/tmp/microfarm-sample.db \
UPLOAD_DIR=/tmp/microfarm-uploads \
SCREEN_BACKFILL_ENABLED=0 \
python app.py
```

Windows PowerShell 示例：

```powershell
Copy-Item samples\microfarm-sample.db $env:TEMP\microfarm-sample.db -Force
cd app
$env:DB_BACKEND="sqlite"
$env:DB_PATH="$env:TEMP\microfarm-sample.db"
$env:UPLOAD_DIR="$env:TEMP\microfarm-uploads"
$env:SCREEN_BACKFILL_ENABLED="0"
python app.py
```

启动后访问：

- 登录页：<http://127.0.0.1:5001/login>
- 数据大屏：<http://127.0.0.1:5001/screen>
- 演示账号：`demo` / `Demo@12345`

> 说明：样例读数生成于样例库构建时刻；若打开时已超过 `DATA_FRESH_SECONDS`（默认 180 秒），大屏会按设计显示“过期/等待数据”，可重新运行生成脚本获得新的时间范围。应用启动时若 `camera` 为空可能自动补充默认演示摄像头配置，仅作用于临时工作副本，不影响仓库样例库。

## 4. 演示账号与安全提示

- 演示账号：**`demo` / `Demo@12345`**（仅本地演示；上线/对外部署前必须修改密码或删除该账号）。
- 本样例库不包含任何生产凭据、AccessKey、Token、真实用户名或真实摄像头/上传路径。
- **不要把样例库用于生产部署**，也不要把演示账号用于公网环境。

## 5. 重置方法

任选其一：

```bash
# 方式 A：重新生成样例库（需要仓库 Python 依赖；固定随机种子）
python3 scripts/build_sample_db.py

# 方式 B：从 git 恢复被修改的样例库
git checkout -- samples/microfarm-sample.db

# 方式 C：删除临时工作副本后重新复制
rm -f /tmp/microfarm-sample.db /tmp/microfarm-sample.db-wal /tmp/microfarm-sample.db-shm
cp samples/microfarm-sample.db /tmp/microfarm-sample.db
```

## 6. 归档说明

- 仓库仅保存 `samples/microfarm-sample.db` 这一份**完全合成**的样例库及本说明；
- **生产数据库、`audit_log` 真实记录、上传文件/抓拍图片、真实账号与凭据不在仓库中**；
- 更多归档边界与校验方法见 [docs/archive-sample-data.md](../docs/archive-sample-data.md)。
