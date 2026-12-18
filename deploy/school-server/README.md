# 学校 Ubuntu 服务器一键部署套件（deploy/school-server）

面向 Ubuntu 22.04 / 24.04 的可复现部署方案：普通用户运行 gunicorn（仅监听 `127.0.0.1:8000`），nginx 80 端口反向代理，SQLite 单文件数据库与上传目录持久化，提供备份/恢复、健康检查、部署自检与离线 wheel 安装。

> 本套件与原有香港演示服务器配置（`app/deploy/`、`simulator/` 中的演示地址）相互独立，不包含任何真实 IP、域名或凭据；所有路径、端口、用户、密钥均在安装时渲染/生成。

## 1. 前置包（Ubuntu 22.04 / 24.04）

```bash
sudo apt-get update
sudo apt-get install -y \
  python3 python3-venv python3-pip \
  build-essential libgl1 libglib2.0-0 \
  ffmpeg nginx sqlite3 curl tar unzip
```

说明：
- `python3-venv` 用于创建独立虚拟环境；`build-essential`、`libgl1`、`libglib2.0-0` 用于 `opencv-python-headless` 等依赖；
- `ffmpeg` 用于可选的边缘推流 / HLS 场景（不安装也不影响 Web 服务启动）；
- `nginx`、`sqlite3`、`curl` 用于反向代理、数据库排查与健康检查；
- 应用运行期不依赖外部网络服务；`/api/weather` 会尝试访问 open-meteo，不可用时自动回退到本站传感器最新读数。

## 2. 安装

在仓库根目录或任意目录执行（脚本会自动定位仓库根目录）：

```bash
cd deploy/school-server
sudo ./install.sh --prefix /opt/micro-farm --port 8000
```

常用参数：

| 参数 | 说明 |
|---|---|
| `--prefix DIR` | 安装目录（默认 `/opt/micro-farm`） |
| `--port PORT` | gunicorn 监听端口，仅绑定 `127.0.0.1`（默认 `8000`） |
| `--env-file FILE` | 环境变量文件路径（默认 `<prefix>/.env`；已存在时复用，不覆盖密钥） |
| `--no-systemd` | 不安装 systemd/nginx，仅渲染配置到 `<prefix>/config/`（普通用户/临时目录验证用） |
| `--no-demo` | 不写入演示数据（仅建表、角色权限、管理员账号与默认园区） |
| `--user USER` | systemd 运行用户（默认 sudo 调用者或当前用户） |

安装脚本（幂等，可重复执行）会：
1. 复制 `app/` 到 `<prefix>/app/`，安装运维脚本到 `<prefix>/bin/`；
2. 创建独立 venv `<prefix>/venv/`，优先按 `app/requirements.lock` 安装依赖；
3. 首次生成 `<prefix>/.env`（权限 600），随机生成 `SECRET_KEY` 与 `DEVICE_API_TOKEN`（不打印到日志）；
4. 执行 `bootstrap_db.py` 初始化 SQLite（建表、初始角色/权限/配置；默认写入演示数据）；
5. 渲染 `microfarm.service` 与 `nginx-microfarm.conf` 到 `<prefix>/config/`；
6. 使用 root 时安装并启动 systemd 服务、配置 nginx 站点（`sites-available/microfarm` → `sites-enabled/microfarm`）。

安装完成后默认地址：
- 大屏首页：`http://<服务器IP>/`
- 管理控制台：`http://<服务器IP>/dashboard`
- 健康检查：`http://<服务器IP>/healthz`

### 2.1 无 systemd / 临时目录验证

```bash
./install.sh --no-systemd --prefix /tmp/microfarm-test --port 5080
cd /tmp/microfarm-test/app
set -a && . /tmp/microfarm-test/.env && set +a
exec /tmp/microfarm-test/venv/bin/gunicorn --workers 1 --threads 16 --timeout 120 \
  --bind 127.0.0.1:5080 "app:create_app()"
# 另开终端：
/tmp/microfarm-test/bin/verify.sh --prefix /tmp/microfarm-test
```

### 2.2 离线安装（可选）

仓库不提交 wheel 二进制；在有网络的机器上导出 wheel 缓存，再拷贝到学校服务器：

```bash
# 联网机器（需与学校服务器相同 Ubuntu 版本 / Python 主次版本 / CPU 架构）
./scripts/export_wheels.sh /path/to/wheelhouse

# 学校服务器（离线）
./scripts/install_offline.sh --wheels /path/to/wheelhouse \
  --prefix /opt/micro-farm --port 8000
```

`install_offline.sh` 等价于设置 `WHEELS_DIR` 后调用 `install.sh`，pip 使用 `--no-index --find-links` 完全离线安装。

## 3. 升级与回滚

### 3.1 升级

1. 先备份：`/opt/micro-farm/bin/backup.sh`
2. 拉取/解压新版本源码（保持 `app/`、`deploy/school-server/` 结构完整）
3. 再次执行安装脚本（幂等，保留 `.env`、数据库与上传目录）：

```bash
sudo ./deploy/school-server/install.sh --prefix /opt/micro-farm --port 8000
```

4. 验证：`/opt/micro-farm/bin/verify.sh`

升级前建议记录当前源码版本（`git rev-parse HEAD` 或保留上一版源码目录），回滚代码时重新用旧版目录执行 `install.sh`。

### 3.2 数据回滚（恢复备份）

```bash
/opt/micro-farm/bin/restore.sh /opt/micro-farm/backups/backup-YYYYmmdd-HHMMSS --force
```

恢复脚本会：
- 校验 `manifest.sha256`、SQLite `integrity_check` 与核心业务表、上传包路径安全；
- 自动把当前数据库与上传目录另存到 `backups/pre-restore-YYYYmmdd-HHMMSS/`；
- root 下自动停止/重启 `microfarm.service`；非 root 请手动 `sudo systemctl restart microfarm.service`。

## 4. 端口与防火墙

- gunicorn 仅监听 `127.0.0.1:8000`（或 `--port` 指定端口），不直接暴露公网；
- nginx 监听 TCP 80；若学校启用 UFW：

```bash
sudo ufw allow 80/tcp
sudo ufw allow 22/tcp
```

- 如需 HTTPS，可在 nginx 配置 443 并将 `.env` 中 `SESSION_COOKIE_SECURE=1`；
- 如需摄像头直传/大屏 HLS：设备/电脑主动出站访问服务器 80 端口；HLS 需在 nginx 配置中取消 `/hls/` 占位注释并接入 MediaMTX 等上游（默认 `127.0.0.1:8888`）。

## 5. 默认账号与改密

默认演示账号（仅 `--demo` 模式初始化）：

| 账号 | 密码 | 角色 |
|---|---|---|
| `admin` | `admin123` | ADMIN |
| `manager` | `manager123` | MANAGER |
| `grower` | `grower123` | GROWER |
| `viewer` | `viewer123` | VIEWER |

**部署后请立即修改默认密码**，任选一种方式：

1. 登录网页 → 右上角用户菜单 → 修改密码（至少 8 位且包含字母和数字）；
2. 管理员在“用户管理”中重置；
3. 命令行重置 admin：

```bash
/opt/micro-farm/venv/bin/python /opt/micro-farm/bin/bootstrap_db.py \
  --app-dir /opt/micro-farm/app --env-file /opt/micro-farm/.env \
  --demo --reset-admin-password --admin-password '新密码至少8位含字母数字'
```

> 初始化时也可通过环境变量 `MICROFARM_ADMIN_PASSWORD` 指定 admin 初始密码。

## 6. 设备接口鉴权与 Token 同步

`install.sh` 会在 `.env` 中生成随机 `DEVICE_API_TOKEN`，启用后以下接口必须携带
`Authorization: Bearer <token>` 或 `X-Device-Token: <token>`：

- `POST /api/devices/heartbeat`
- `POST /api/telemetry/batch`
- `GET /api/devices/<sn>/commands`
- `POST /api/devices/<sn>/commands/<task_id>/ack`

同步方式：

- 电脑模拟器：启动前 `export DEVICE_API_TOKEN=<token>`（或写入 `simulator/config.yaml` 的 `transport.token`）；
- 边缘网关：`GATEWAY_DEVICE_TOKEN=<token>` 或 `deploy/edge-kit/gateway/config.yaml` 的 `cloud.device_token`；
- 真实固件：`hardware/sensor/main.py` 顶部 `DEVICE_TOKEN = "<token>"`；
- 直传摄像头使用各自独立的 `CAMERA_TOKEN`（管理端创建摄像头时生成，与 `DEVICE_API_TOKEN` 无关）。

## 7. 运维脚本

| 脚本 | 用途 |
|---|---|
| `bin/backup.sh` | 在线备份 SQLite（sqlite3 backup API）与上传目录到 `<prefix>/backups/backup-时间戳/`，生成 SHA256 清单 |
| `bin/restore.sh <备份目录>` | 校验后恢复数据库与上传目录，恢复前自动保留当前快照 |
| `bin/healthcheck.sh` | 检查 `/healthz`、`/`、`/screen`、`/login`、`/api/screen/dashboard` |
| `bin/verify.sh` | 部署自检：文件/权限/密钥/依赖/数据库/配置/幂等性/HTTP 健康检查 |
| `bin/bootstrap_db.py` | 幂等初始化数据库（`--demo` 写入演示数据，`--no-demo` 仅基础数据） |

常用命令：

```bash
/opt/micro-farm/bin/healthcheck.sh
/opt/micro-farm/bin/verify.sh
/opt/micro-farm/bin/backup.sh
sudo systemctl status microfarm
sudo journalctl -u microfarm -n 100 --no-pager
sudo nginx -t && sudo systemctl reload nginx
```

## 8. 常见错误

| 现象 | 排查与处理 |
|---|---|
| `创建虚拟环境失败` | 未安装 `python3-venv`：`sudo apt-get install -y python3-venv` |
| `依赖安装失败` | 检查网络/pip 源；离线环境用 `scripts/export_wheels.sh` 导出后走 `scripts/install_offline.sh` |
| `Address already in use` / 服务起不来 | `ss -ltnp \| grep <port>` 查看占用；换 `--port` 或停止占用进程；`journalctl -u microfarm -n 50` 看日志 |
| 访问 80 出现 nginx 欢迎页 | 默认站点仍启用：`sudo rm -f /etc/nginx/sites-enabled/default && sudo systemctl reload nginx` |
| 502 Bad Gateway | gunicorn 未启动或端口不一致：`systemctl status microfarm`、检查 `.env` 与单元中的 `--bind` |
| 登录后立刻掉线 / 无法保持会话 | 纯 HTTP 下不要设 `SESSION_COOKIE_SECURE=1`；HTTPS 下才设为 1 |
| 上传大图片返回 413 | 同时检查 `.env` 的 `MAX_CONTENT_LENGTH` 与 nginx `client_max_body_size`（默认均为 16MB） |
| 设备上报返回 401 | `.env` 的 `DEVICE_API_TOKEN` 已启用，检查模拟器/网关/固件是否携带相同 Bearer Token |
| 权限不足（Permission denied） | 确认 `<prefix>` 属主为运行用户，或使用 `sudo` 执行安装脚本以修正属主 |
| SQLite 数据库锁定/损坏 | 停服务后用 `backup.sh`/`restore.sh` 恢复最近备份；避免多个进程同时写同一 DB 文件 |
