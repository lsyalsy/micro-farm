# 项目文档索引

微农云智（micro-farm）文档统一入口。按“架构与总览 → API 与测试 → 部署 → 硬件与仿真 → 边缘网关/HLS → 验收报告”组织。

## 1. 总览与架构

| 文档 | 内容 |
|---|---|
| [README.md](../README.md) | 项目简介、系统架构图、目录结构、快速启动、默认账号、测试命令、已知限制 |
| [app/README.md](../app/README.md) | Flask 应用说明、环境变量、摄像头接入、主要 API 一览、安全说明 |
| [deploy/school-server/README.md](../deploy/school-server/README.md) | 学校 Ubuntu 22.04/24.04 一键部署、升级/回滚、备份恢复、健康检查、离线 wheel 安装 |
| [docs/screen-backfill-cleanup.md](screen-backfill-cleanup.md) | 大屏演示补点默认关闭说明、历史 793 条补点特征与 `cleanup_screen_backfill.py` 清理步骤 |
| [samples/README.md](../samples/README.md) / [docs/archive-sample-data.md](archive-sample-data.md) | 项目归档边界、完全合成脱敏样例库 `samples/microfarm-sample.db` 用途/启动/演示账号/重置方法（生产库与上传文件不在仓库中） |
| [.github/workflows/tests.yml](../.github/workflows/tests.yml) | GitHub Actions：Python 3.10 / 3.12 自动运行 SQLite 全量测试 |

## 2. 测试与测试报告

| 文档 / 文件 | 内容 |
|---|---|
| [app/tests/](../app/tests) | pytest 全量测试源码（临时 SQLite，不依赖外部服务） |
| [docs/实验10-系统测试报告.pdf](实验10-系统测试报告.pdf) | 系统测试报告（PDF） |
| [docs/实验10-系统实现测试和总结实验报告.pdf](实验10-系统实现测试和总结实验报告.pdf) | 系统实现、测试与总结实验报告（PDF） |
| [docs/远程代码功能测试报告_20261217.md](远程代码功能测试报告_20261217.md) | 远程代码与接口功能测试记录 |
| [docs/edge-kit功能与全链路测试报告_20261217.md](edge-kit功能与全链路测试报告_20261217.md) | 边缘网关、视频推流与全链路测试记录 |
| [docs/fullchain-local-runbook.md](fullchain-local-runbook.md) | 本地全链路验收 Runbook（USB 摄像头 / 网关 / 推流 / HLS） |

运行测试：

```bash
cd app
TEST_DB_BACKEND=sqlite pytest -q
```

## 3. 部署与运维

| 文档 / 目录 | 内容 |
|---|---|
| [deploy/school-server/](../deploy/school-server) | 学校服务器一键部署套件：`install.sh`、systemd、nginx、`.env.example`、`bootstrap_db.py`、`backup.sh`、`restore.sh`、`healthcheck.sh`、`verify.sh` |
| [scripts/](../scripts) | 离线 wheel 导出/安装、源码包构建、样例库生成与历史大屏补点清理脚本（`export_wheels.sh`、`install_offline.sh`、`build_release.sh`、`build_sample_db.py`、`cleanup_screen_backfill.py`） |
| [samples/](../samples) | 完全合成脱敏样例库 `microfarm-sample.db` 与说明（不含生产数据/真实凭据/上传文件） |
| [app/deploy/](../app/deploy) | 历史演示环境 systemd / nginx 配置模板（香港演示实例） |
| [deploy/demo-kit/README.md](../deploy/demo-kit/README.md) | 本地宿主机 + Ubuntu VM 演示启动套件 |
| [deploy/edge-kit/README.md](../deploy/edge-kit/README.md) | VM 边缘网关、systemd 托管、推流与 HLS 部署说明（FRP 已废弃，当前替代链路：边缘网关 HTTP 主动推送 + Windows MJPEG → VM FFmpeg → 云端 RTSP/HLS） |

## 4. 硬件、引脚与 Wokwi 仿真

| 文档 / 目录 | 内容 |
|---|---|
| [hardware/README.md](../hardware/README.md) | ESP32-S3 固件烧录、接线、引脚、HTTP 协议与排错 |
| [docs/hardware-pinmap.md](hardware-pinmap.md) | 单一引脚源（`hardware/pins.py`）与引脚分配表 |
| [wokwi/README.md](../wokwi/README.md) | Wokwi ESP32-S3 仿真工程说明与共享模块同步方式 |
| [simulator/README.md](../simulator/README.md) | 电脑端模拟器：配置驱动、故障注入、场景回放、多协议链路、本地视频服务 |
| [docs/ppt-feature-parity.md](ppt-feature-parity.md) | 答辩 PPT 功能对齐与验收清单 |

## 5. 边缘网关、视频推流与 HLS

| 文档 | 内容 |
|---|---|
| [deploy/edge-kit/gateway/README 段落](../deploy/edge-kit/README.md) | 网关鉴权、离线队列、断点续传、`/api/devices/*` 与 `/api/cameras` 透传 |
| [deploy/edge-kit/server/HLS_SCREEN.md](../deploy/edge-kit/server/HLS_SCREEN.md) | MediaMTX / HLS 路径 `cam/cam1`、nginx 同源反代与大屏播放配置 |
| [deploy/edge-kit/server/mediamtx.yml](../deploy/edge-kit/server/mediamtx.yml) | MediaMTX 配置模板 |
| [deploy/edge-kit/video/video.env.example](../deploy/edge-kit/video/video.env.example) | 推流环境变量模板（仅占位符，不含真实凭据） |

## 6. 演示与答辩材料

| 文档 | 内容 |
|---|---|
| [docs/实验10-项目答辩.pptx](实验10-项目答辩.pptx) / [PDF](实验10-项目答辩.pdf) | 项目答辩演示文稿 |
| [docs/实验10-答辩执行计划.docx](实验10-答辩执行计划.docx) | 答辩流程与演示脚本 |
| [docs/期末汇报文档.docx](期末汇报文档.docx) | 期末汇报文档 |
| [docs/ui-check/](ui-check) | 大屏 / 登录 / 管理端多分辨率渲染截图与指标 JSON |

## 7. 文档维护约定

- 部署相关的新脚本统一放在 `deploy/school-server/` 或 `scripts/`，并在本索引登记；
- 测试数量、默认账号、环境变量等变更需同步更新根 [README.md](../README.md) 与 [app/README.md](../app/README.md)；
- 文档、脚本、配置模板中不写入真实服务器 IP、Token、密码、私钥；只使用占位符与 `.example` 模板。
