# 大屏演示补点说明与历史数据清理

## 1. 默认行为（v1.1.1+）

- `app/app.py` 中的 `ensure_screen_data()` 仅在**显式开启演示开关**时才会执行：

  ```bash
  SCREEN_BACKFILL_ENABLED=1        # 默认 0/未设置：不补点
  SCREEN_BACKFILL_MINUTES=61       # 补点近 N 分钟，默认 61（当前分钟 + 前 60 分钟）
  ```

- 默认（`SCREEN_BACKFILL_ENABLED` 未设置或 `0`）启动时：
  - `create_app()`、gunicorn 启动、HUP 重载都不会写入屏幕补点读数；
  - `/healthz`、大屏 GET `/api/screen/dashboard` 只读查询，不会写补点；
  - 已有库为空或读数过期时，大屏显示空/过期状态，不会自动造数。
- **学校/生产部署不要开启 `SCREEN_BACKFILL_ENABLED`**（`deploy/school-server/.env.example` 已默认 `0`）；只有本地演示需要大屏趋势填充时临时设为 `1`。

## 2. 历史 793 条补点的可识别特征

旧版本 `ensure_screen_data()` 在 `recent_minutes() == 0` 时会写入 61 个整分钟 × 13 个传感器 = **793 条**读数，实际写入字段：

- `reading_uid`：`N-01:<sensor_code>:<ts>`，其中 `sensor_code` ∈ `S-01..S-13`
- `ts`：整分钟时间（秒位 `00`），连续 61 个分钟点
- `node_id = sensor.node_id`，`farm_id = 1`，`quality = 0`
- `created_at`：该次补点事务写入时的本地时间（同一批 793 条通常为同一秒，例如 `2026-12-19 03:01:16`）
- 当前 `reading` 表 **没有 `source` 字段**；清理脚本不会臆造该字段，而是按上述代码写入特征 + `created_at` 精确匹配。若未来/其他库存在 `source` 列，也支持 `--source` 精确匹配。

> 注意：空库首次初始化时 `init_db()` 仍会写入基础演示种子（与 `created_at` 区分）；正式库中已有真实设备/模拟器数据时，使用 `--created-at` 精确限定可避免误删其他时间/来源的读数。

## 3. 清理脚本 `scripts/cleanup_screen_backfill.py`

默认 **dry-run**（只统计不删除），只有 `--apply` 才在事务中删除匹配行。

```bash
# 1) dry-run：只打印将删除行数、时间范围、reading_uid 范围
python3 scripts/cleanup_screen_backfill.py \
  --db /opt/micro-farm/data/microfarm.db \
  --created-at "2026-12-19 03:01:16"

# 2) 确认输出为 793 行且范围无误后执行删除
python3 scripts/cleanup_screen_backfill.py \
  --db /opt/micro-farm/data/microfarm.db \
  --created-at "2026-12-19 03:01:16" --apply
```

- `--db` 省略时默认读取环境变量 `DB_PATH`（否则为仓库 `app/microfarm.db`）；生产请显式传入实际 SQLite 路径。
- `--created-at`：按 `reading.created_at` 精确匹配。
- `--source`：按 `reading.source` 精确匹配（仅当表存在 `source` 字段时可用；无该字段时会明确报错，请改用 `--created-at`）。
- 两个过滤条件可单独或同时使用；`--apply` 至少需要一个精确选择条件，避免误删。
- 删除前打印：将删除行数、`ts` 时间范围、`reading_uid` 范围；删除只作用于同时满足代码补点特征与精确条件的行，其他时间/来源/`quality` 的读数保留。

## 4. 生产开关

- 生产服务器保持默认即可：**不要设置 `SCREEN_BACKFILL_ENABLED`**（或显式 `SCREEN_BACKFILL_ENABLED=0`）。
- `SCREEN_BACKFILL_MINUTES` 默认为 `61`，仅在显式开启演示补点时生效。
- 本次改动不触碰生产服务器；清理脚本由管理员在合适窗口先 dry-run 再执行。
