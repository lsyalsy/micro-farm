# 答辩 PPT / 期末汇报功能规划对照表

- 对照分支：`feat/simulator-optimization`（基线 HEAD `5745f68`）
- 解析来源：`docs/实验10-项目答辩.pptx`（14 张幻灯片，PDF 同页序）、`docs/实验10-答辩执行计划.docx`、`docs/期末汇报文档.docx`、`docs/实验10-系统测试报告.docx/.pdf`、`docs/实验10-系统实现测试和总结实验报告.docx/.pdf`、`docs/edge-kit功能与全链路测试报告_20261217.md`
- 解析方式：解压 OOXML 提取逐页幻灯片/段落/表格；PDF 用 `pdftotext -layout` 交叉核对
- 状态口径：`已完成` / `部分完成` / `缺失` / `Wokwi/模拟器可验证`（硬件、射频、摄像头、云端凭据等不再标为“仅外部依赖”，统一提供同协议模拟路径并标注等价关系）
- 引脚与 Wokwi 细节见 [`hardware-pinmap.md`](hardware-pinmap.md)

> **FRP 已废弃（2026-12-19 更新）**：按最新 PPT 规划，原 FRP 内网穿透方案不再使用，仓库已删除 `simulator/frp/`、`simulator/2-启动frp隧道.bat`、`app/tools/frp/` 等模板/脚本。当前替代链路：数据走 **Windows 模拟器/设备 → Ubuntu VM 边缘网关（HTTP 主动推送，SQLite 离线队列）→ 云端 Flask**；视频走 **Windows MJPEG（8200~8203）→ VM FFmpeg 推流 → 云端 MediaMTX RTSP（8554）→ HLS**；备选为 ESP32 定时 JPEG 直传。迁移步骤见根 [README.md](../README.md) 的「FRP 已废弃与迁移方式」。

## 1. 功能与页面规划对照

| # | 规划项 | 来源（文件 + 幻灯片/章节/表） | 现有实现（代码/API/页面/测试） | 状态 | 本次补齐/说明 |
|---|---|---|---|---|---|
| 1 | 登录、会话、PBKDF2 加盐哈希、连续失败锁定 | 答辩 PPT 幻灯片 8「RBAC 鉴权」；期末汇报 §2.1、§7.6；测试报告 表2-3、TC-AUTH-01/02/03/04 | `POST /api/auth/login` `/logout`、`GET /api/session` `/api/me`、`POST /api/me/password`；`app/app.py` 登录锁定；`test_app.py` | 已完成 | 口令生成统一显式 `pbkdf2:sha256`（`hash_password()`），旧哈希兼容 |
| 2 | 四角色分层 RBAC，服务端接口校验、越权 403 | PPT 幻灯片 3/8；期末汇报 表2-1、§7.6；测试报告 TC-RBAC-01/02、TC-AUDIT-02 | `ROLE_PERMISSIONS`、`require_permission`、`sys_role*` 表；`test_app.py` | 已完成 | 新增 `alarm:ack` 权限：VIEWER 只读，不再能确认/关闭告警；前端隐藏对应按钮 |
| 3 | 用户管理、角色授权、密码策略、禁用/删除保护 | 期末汇报 FR-02；测试报告 TC 用户与审计 4 条 | `/api/users` CRUD、`/api/roles`；`test_users_admin_crud_and_forbidden`、`test_users_delete_rules`、`test_change_password_policy` | 已完成 | — |
| 4 | 园区档案 CRUD、多园区隔离/切换 | 期末汇报 FR-01、表2-2、附录C 步骤2；答辩 PPT 幻灯片 3/6 | `/api/farms` CRUD、`?farm_id=` 隔离、`/api/farms/compare`；`test_manager_create_farm_and_duplicate` 等 | 部分完成 | API 与数据隔离完整；**现网大屏/管理端按既有测试契约统一视图、不再提供切换器**（`test_management_unified_view` 明确断言），保留现网行为，不与旧文档页面口径冲突 |
| 5 | 网关/节点/传感器台账、心跳、90 秒离线 | 期末汇报 FR-03、§7.1；测试报告 TC-DEV-01/02 | `/api/gateways`、`/api/devices`、`/api/sensors`、`/api/devices/heartbeat`、`mark_stale_devices_offline` | 已完成 | 补齐网关创建/更新/删除 API（`POST/PUT/DELETE /api/gateways`，删除前校验节点占用） |
| 6 | 遥测批量上报、`reading_uid` 幂等、超量程quality=2 | PPT 幻灯片 8「遥测幂等」；期末汇报 §7.1；测试报告 TC-DATA-01 | `POST /api/telemetry/batch`；`test_telemetry_insert_and_dedupe` | 已完成 | — |
| 7 | 模拟采集（演示第 3 步，生成一组数据看板刷新） | PPT 幻灯片 13「03 模拟采集」；答辩执行计划 §三 0:55 左右未列但幻灯片明确；测试报告 TC-SIM-01 | 原代码缺少 `/api/simulate` 与控制台按钮 | 缺失 → 已完成 | 新增 `POST /api/simulate`（新增模拟读数并触发阈值/自动规则、刷新节点心跳），控制台顶部新增「模拟采集」按钮；`test_simulate_collect_inserts_and_updates_dashboard` |
| 8 | 环境监测大屏：6+ 指标、趋势、告警、设备、视频、系统信息、过期隐藏 | PPT 幻灯片 2/7/13；期末汇报 §7.2/7.7、表2-2 FR-05；测试报告 表5-2 | `/`、`/screen`、`GET /api/screen/dashboard`、`/api/screen/farms`、`screen.js`/`screen.css`、HLS 卡片；`test_screen_*` | 已完成 | 大屏指标新增 `water_level` 展示位（无数据时显示 `--`）；离线/过期降级与只读查询回归保持通过 |
| 9 | 看板聚合返回节点明细、在线数、未处理告警 | 期末汇报 §7.2；测试报告 TC-DATA-02 | `GET /api/farms/<id>/dashboard`；`test_dashboard` | 部分完成 → 已完成 | 接口返回 `nodes` 节点明细（含有效在线状态），前端优先使用，旧 fallback 保留 |
| 10 | 历史趋势/统计值/CSV 导出/全部指标图表 | 期末汇报 FR-05、§7.2、附录C 步骤3；测试报告 TC-DATA-03；PPT 幻灯片 7 | `/api/farms/<id>/history`、`/history/all`、`/api/export/history.csv`、Canvas 折线/面积/柱状/雷达/仪表盘/罗盘 | 已完成 | `SCREEN_METRICS` 增加 `water_level`，历史/全指标图表自动纳入 |
| 11 | 阈值规则配置、连续 N 次越限生成告警、恢复自动关闭 | 期末汇报 FR-06、§7.3；测试报告 TC-ALARM-01、阈值相关 3 条 | `GET/PUT /api/thresholds`、`evaluate_threshold()`、`test_threshold_alarm_generated_and_closed` | 部分完成 → 已完成 | 补齐 `POST/DELETE /api/thresholds`（新增/删除规则，含范围/重复校验）与设置页新增表单 |
| 12 | 告警确认、关闭、处理人记录、告警 CSV | 答辩 PPT 幻灯片 13「04 告警」；期末汇报 §7.3、表2-2 FR-06；测试报告 TC-ALARM-01 | `GET /api/alarms`、`POST /api/alarms/<id>/ack`、`/api/export/alarms.csv` | 部分完成 → 已完成 | 新增 `POST /api/alarms/<id>/close`；确认/关闭要求 `alarm:ack`；列表展示已确认/已关闭与关闭按钮 |
| 13 | 灌溉指令下发、nonce 防重放、网关离线拒绝、设备轮询回执、取消 | PPT 幻灯片 8「灌溉防重放」、13「05 灌溉」；期末汇报 FR-07、§7.4；测试报告 灌溉 4 条 | `POST /api/control/irrigation`、`GET /api/devices/<sn>/commands`、`POST .../ack`、`/api/irrigation/tasks`、`cancel`；`test_irrigation_*` | 已完成 | 前端改为按网关下拉选择（不再硬编码 gateway_id=1），提交前二次确认；接口返回 `confirmed` 字段 |
| 14 | 灌溉前液位保护（PPT「权限 + 液位 + 二次确认」） | 答辩 PPT 幻灯片 8「RBAC 鉴权/灌溉防重放」明细栏 | 原代码仅权限/网关在线/nonce | 缺失 → 已完成 | 新增可选液位保护：`system_config.irrigation.min_water_level`（默认 0 关闭，保持演示兼容）；配置 >0 时读取 `water_level` 最新读数，低于下限返回 409/40902，停止指令不受限；`test_irrigation_confirm_and_optional_water_level_guard` |
| 15 | 摄像头地址规范化、单客户端保护、MJPEG 代理、81→80 抓拍降级、重复地址 409 | 期末汇报 FR-08、§6.6、§7.5、表6-5；测试报告 相机 5 条 | `normalize_stream_url`、`camera_capture_url`、`probe_camera`、`/api/cameras/<id>/stream`、`snapshot_mjpeg_frames`、`/api/cameras` CRUD | 已完成 | — |
| 16 | ESP32 定时 JPEG 直传、Token 鉴权/轮换、最新帧、离线保留最后一帧、大小限制、短视频中继 | 期末汇报 §7.5；测试报告「ESP32 上传/直播与保护」覆盖表；`edge-kit` 报告 §4.5 | `/api/device/cameras/<id>/frame` `/batch` `/live`、`/latest-frame`、`rotate-token`、`camera_live.py` | 已完成（模拟器可验证） | `test_esp32_upload_camera_*`、`test_camera_live_broker_stream_and_auth`；真实 ESP32/USB 摄像头联调条件见 §3 |
| 17 | HLS 直播卡片、断流占位、自动重连、同源 `/hls/` 可配置 | 期末汇报 §7.5；`edge-kit` 报告 §4.5、§6.1；`app/README.md` §3.3 | `screen_hls_payload()`、`SCREEN_HLS_PATH`、`hls-cam.js`、`hls.min.js`、`screen.html`；`test_hls.py` | 已完成（模拟器/配置可验证） | HLS 源服务（mediamtx）属部署配置；本地可用 `deploy/edge-kit/server/mediamtx.yml` 与测试验证前端断流重连 |
| 18 | RTSP 录像回放 | 答辩 PPT 幻灯片 12「不足：RTSP 录像回放未接入」；测试报告 §6.2(4) | 未实现 | 缺失（文档明示不足项） | 不伪造已实现；现有等价路径为抓拍记录 `/api/video-records` + HLS 直播 + 本地视频模拟器；文档标注为后续项 |
| 19 | 病虫害识别：上传 JPG/PNG、魔数校验、摄像头抓拍识别、类型/严重度/置信度、PEST_HIGH 告警、报告列表 | 期末汇报 FR-09、§7.5； PPT 幻灯片 13「06 识别」；测试报告 TC-PEST-01/02 | `POST /api/pest/analyze`、`GET /api/pest/reports`、前端识别页；`test_pest_*` | 已完成（规则模拟） | 识别规则为文件名规则模拟（文档已明示）；真实模型接入点为 `api_pest` 内识别分支，可替换为本地推理 HTTP 服务 |
| 20 | 审计日志：操作人/动作/对象/IP/结果，按时间与关键字查询并导出 | 期末汇报 §7.6、FR-10；测试报告 TC-AUDIT-01/02 | `audit()`、写入点、`GET /api/audit-logs`、`/api/export/audit.csv`；`test_audit_logs_*` | 部分完成 → 已完成 | 新增 `start/end/action/keyword/result/limit` 筛选，CSV 同筛选口径并含详情列；控制台审计页新增筛选栏与详情列 |
| 21 | 系统参数管理（阈值/保留策略/灌溉液位等） | 期末汇报 FR-10、表2-1「配阈值」、表6-1 `system_config` | 原代码仅 schema 有 `system_config`，无接口/页面 | 缺失 → 已完成 | 新增 `GET /api/system-config`、`PUT /api/system-config/<key>`（仅 `user:manage`，键名严格校验），设置页可查看/编辑并记录审计 |
| 22 | 数据迁移与备份 | 期末汇报 FR-10、§6.4；实验报告 §4.2.2 | `app/migrate_sqlite_to_sqlserver.py` 已存在；无在线备份入口 | 部分完成 → 已完成 | 新增 `GET /api/system/backup`（SQLite 在线热备份下载，仅管理员），设置页提供下载按钮；`test_system_config_and_sqlite_backup` |
| 23 | 边缘网关断网缓存、幂等、指数退避、恢复补传、持久队列 | `edge-kit` 测试报告 §3.2、§4.2；README 系统架构 | `deploy/edge-kit/gateway/gateway.py`；`e2e_gateway_test.py`；`test_simulator_hardening.py` | 已完成（模拟器可验证） | 真实 E2E 48/48 见既有报告；本轮回归保留；无硬件也可用网关 + 模拟器验证 |
| 24 | 多协议节点：WiFi-http / ZigBee 多跳休眠 / LoRa 51B 分片丢包重传 / RS485 PTY CRC | 答辩 PPT 幻灯片 3「MQTT 5 主题」；`edge-kit` 报告 §3.1；simulator README | `simulator/sim_links.py`、`sim_config.py`、`config_mixed.yaml`、`setup_mixed_devices.py`、`test_protocols.py` | 已完成（模拟器可验证） | 协议帧/路由/丢包/重传/指标均由适配器仿真并单测；真实射频模块条件见 §3 |
| 25 | 传输层 HTTP / MQTT 适配器与主题映射 | PPT 幻灯片 3「REST + MQTT 5 主题」、12「不足：MQTT 以 HTTP 模拟」；期末汇报 §3.4(3) | `simulator/sim_transport.py`（`HttpTransport`、`MqttTransport`，topic `farm/api.telemetry.batch`）、`test_transport_adapters_http_mqtt_and_factory` | 已完成（模拟器可验证） | 真实 Mosquitto broker 未在本轮部署；协议报文与主题映射可由适配器单测/本地 broker 验证；文档标注部署条件 |
| 26 | 模拟器控制面板：传感器固定值/函数、执行器手动/自动、故障注入、场景、双角色、视频分区 | README 模拟器章节；`edge-kit` 报告 §4.3 | `simulator/computer_simulator.py`、`simulator_panel.html`、`sim_engine.py`、`sim_faults.py`、`camera_service.py`、`test_simulator*.py` | 已完成（模拟器可验证） | 新增答辩主链路场景 `scenarios/ppt_alarm_irrigation_demo.yaml`（湿度越限→告警→断网缓存→恢复补传→自动灌溉），`test_ppt_demo_scenario_loads` |
| 27 | 环境监测大屏/图表库演示（30 张图、指标卡、趋势、预警、节点） | PPT 幻灯片 7/13；答辩执行计划 §三 0:20–1:25 | 大屏 Canvas 图表 + 控制台历史全部指标图表；`static/screen.js`、`app.js` | 已完成 | 指标扩展到 `water_level`；无数据时保持 `--`/暂无数据占位 |
| 28 | 病虫害识别、天气、农事批次/记录/自动规则/日报（扩展模块） | 期末汇报 §7.2/§7.3；`ops.html` | `/ops`、`/api/crops`、`/api/records`、`/api/rules`、`/api/notifications`、`/api/weather`、`/api/report/daily(.csv)`、`/api/snapshots/now` | 已完成 | 天气外部服务不可用时回退本站传感器读数（`get_weather`）；本地演示不依赖外网 |
| 29 | 数据表/视图/索引/约束（18 表、3 视图、索引、CHECK/唯一键） | 答辩 PPT 幻灯片 3/6；期末汇报 §6 | `app/schema.sql`（18 表、3 视图、索引、CHECK、seed）、`schema_sqlserver.sql` | 已完成 | 新增 `alarm:ack` 权限种子与 `irrigation.min_water_level` 默认配置；SQLite/SQL Server 脚本同步 |
| 30 | 统一响应 `{code,message,data}`、统一异常、安全响应头、健康检查 | PPT 幻灯片 4；`app/README.md`；`test_security.py` | `ok/fail`、HTTP/Exception handler、`after_request`、`/healthz` | 已完成 | — |
| 31 | 性能与规模（关键接口平均 <200ms / P95 <6ms，数据量 3600/万级） | 期末汇报 §8.3 表8-3、§10.3；答辩 PPT 幻灯片 10 | 大屏只读批量查询、历史合并 2 查询、索引；`test_screen_dashboard_readonly_batched_queries...`、`test_history_all_merged_into_two_queries` | 已完成（小数据量） | 10 万级并发/长时间压测未在本轮执行，沿用测试报告遗留说明；不伪造结果 |
| 32 | 硬件引脚接线（DHT11/土壤湿度/光照/DS18B20/继电器/OV2640/ST7789）无冲突 | 期末汇报 §3.1/表3-1；`hardware/README.md` | `hardware/pins.py` 单一来源；固件改为引用；`hardware/farm_core.py` 共享协议 | 已完成 | 完整表见 `docs/hardware-pinmap.md`；`test_hardware_pins.py` 校验无重复、避开禁止脚/ADC2、strapping 例外显式登记 |
| 33 | 真实 ESP32-S3 传感器/继电器/摄像头联调 | 期末汇报 表2-4、附录C；`hardware/README.md` | `hardware/sensor/main.py`、`hardware/camera/*`、`simulator/camera_service.py` | Wokwi/模拟器可验证 | 无硬件时用 `wokwi/esp32s3_sensor/`（DHT22 代 DHT11、电位器代土壤湿度、继电器 pnp 低电平、ILI9341 同 ST7789 引脚）+ 本地视频网关 + 多协议模拟器验证同一引脚/协议；真实烧录需按引脚表接线并串口确认，未声称已实测 |
| 34 | 演示流程 6 步（登录→总览→模拟采集→告警→灌溉→识别） | 答辩 PPT 幻灯片 13；答辩执行计划 §三 六步操作卡 | 控制台各页 + 本轮 `/api/simulate`、二次确认、网关选择、告警关闭 | 已完成 | 冒烟验证覆盖页面入口与 API；无需临时加功能 |
| 35 | 演示红线：离线演示、无外网 CDN、不声称真实传感器 | 答辩 PPT 幻灯片 12；答辩执行计划 §三 3.1/红线 | 本地 Bootstrap/hls.min.js/Canvas、SQLite 种子、模拟器；`test_ui_mobile.py`、`test_hls.py` | 已完成 | — |

## 2. 本轮实际补齐清单（对应上表）

1. `POST /api/simulate` + 控制台「模拟采集」按钮，补齐 PPT 演示第 3 步与 TC-SIM-01。
2. `alarm:ack` 权限 + VIEWER 只读约束；新增 `POST /api/alarms/<id>/close`；列表状态展示/按钮完善。
3. 审计日志与 CSV 导出支持时间范围、动作、关键字、结果筛选；控制台审计页筛选栏 + 详情列。
4. 系统参数 `GET/PUT /api/system-config` 与 SQLite 在线备份 `GET /api/system/backup`，设置页可操作。
5. 阈值规则新增/删除 `POST/DELETE /api/thresholds` 与设置页表单。
6. 灌溉网关下拉选择、二次确认，可选液位保护（`irrigation.min_water_level`）与 40902 回执。
7. 看板 `/api/farms/<id>/dashboard` 返回 `nodes` 明细；`water_level` 纳入指标定义/历史/大屏。
8. 网关台账 `POST/PUT/DELETE /api/gateways`。
9. 口令哈希显式 PBKDF2-SHA256；新增模拟场景 `ppt_alarm_irrigation_demo.yaml`。
10. 硬件单一引脚源 `hardware/pins.py` + 共享协议 `hardware/farm_core.py` + 固件改造 + `wokwi/esp32s3_sensor` 工程与 `docs/hardware-pinmap.md`。

## 3. 仍需真实硬件/外部条件才能完成的验证项（非“仅外部依赖”，均有仿真路径）

| 项目 | 接入点 | 缺失条件 | 当前替代验证 |
|---|---|---|---|
| 真实 ESP32-S3 烧录（DHT11/土壤湿度/DS18B20/继电器/OV2640/ST7789） | `hardware/sensor/main.py`、`hardware/camera/main.py` | 实体开发板、对应传感器、3.3V/5V 供电与正确接线 | `wokwi/esp32s3_sensor`（同引脚/同协议；DHT22 代 DHT11、电位器代土壤湿度、ILI9341 代 ST7789）+ `test_hardware_pins.py`；摄像头用 `simulator/camera_service.py` |
| 真实 OV2640 / USB 摄像头 MJPEG/HLS 推流 | `/api/cameras`、`/api/device/cameras/<id>/frame`、`deploy/edge-kit/video` | 摄像头设备、USB 设备、MediaMTX RTSP/HLS 实际网络（FRP 已废弃） | `simulator/camera_service.py`、`/api/cameras/<id>/stream`、`test_app.py` 直传/代理测试、`test_hls.py`；HLS 服务启用条件见 `deploy/edge-kit/server/HLS_SCREEN.md` |
| LoRa / ZigBee / RS485 真实射频 | `simulator/sim_links.py` → `deploy/edge-kit/gateway` | 射频模块/串口硬件 | 协议适配器仿真（分片/丢包/重传/多跳/休眠/CRC）+ `test_protocols.py` + 网关 E2E（既有报告 48/48） |
| 真实 Mosquitto MQTT broker | `simulator/sim_transport.py` `MqttTransport` | 外部 broker 进程/地址 | 适配器单测（CONNECT/主题映射/失败返回）；可用本地 broker 复测 |
| 真实 AI 病虫害模型 | `POST /api/pest/analyze` 内识别分支 | 本地推理服务/模型文件 | 现有规则模拟 + 报告/告警/报告列表回归；接入点明确，不伪造准确率 |
| 外部天气 API | `get_weather()` `api.open-meteo.com` | 外网可达 | 失败自动回退本站传感器本地读数；`ops.html` 有降级展示 |
| 10 万级数据并发与长稳压测 | 看板/历史接口 | 大数据集与压测环境 | 小数据量性能回归（SQL 批量/合并查询测试）；未声称已完成 |

## 4. FRP 废弃后的链路迁移说明

1. **数据**：不再使用 frpc/frps 或端口映射；Windows 模拟器/设备把 `SERVER_URL` 指向 Ubuntu VM 边缘网关（`deploy/edge-kit/gateway`，默认 `:8080`），网关写 SQLite 队列后主动 HTTP 转发云端。
2. **视频**：Windows 本地 MJPEG（`8200~8203`）→ VM `deploy/edge-kit/video/push_camera.sh`（FFmpeg 转 H.264）→ 云端 MediaMTX RTSP `8554` → HLS（`8888` 或 nginx 同源 `/hls/`）。`deploy/edge-kit/server/HLS_SCREEN.md` 给出大屏接入步骤。
3. **备选**：ESP32 定时 JPEG 直传（独立 `CAMERA_TOKEN`）或本机 MJPEG 同源代理，不依赖任何隧道。
4. **服务器现状**：生产 ECS 上历史 `frps` 服务可能仍在运行，本次仅清理仓库代码与文档、未操作服务器；如需下线由运维按变更流程处理。
