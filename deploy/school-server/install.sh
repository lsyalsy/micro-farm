#!/usr/bin/env bash
# 微农云智（micro-farm）学校服务器一键安装 / 升级脚本（幂等）
#
# 用法示例：
#   sudo ./install.sh --prefix /opt/micro-farm --port 8000
#   ./install.sh --no-systemd --prefix /tmp/microfarm-test --port 5080
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

PREFIX="/opt/micro-farm"
NO_SYSTEMD=0
PORT="8000"
PORT_EXPLICIT=0
ENV_FILE=""
WITH_DEMO=1
SERVICE_USER="${SUDO_USER:-$(id -un)}"
PYTHON_BIN="${PYTHON_BIN:-python3}"

info() { echo "[信息] $*"; }
warn() { echo "[警告] $*" >&2; }
die() { echo "[错误] $*" >&2; exit 1; }

usage() {
  cat <<'EOF'
微农云智学校服务器安装脚本

选项：
  --prefix DIR       安装目录（默认 /opt/micro-farm）
  --port PORT        gunicorn 监听端口，仅绑定 127.0.0.1（默认 8000）
  --env-file FILE    环境变量文件路径（默认 <prefix>/.env；已存在时复用，不覆盖密钥）
  --no-systemd       不安装 systemd/nginx，仅渲染配置到 <prefix>/config/
  --no-demo          不写入演示数据（仅建表、角色权限、管理员账号与默认园区）
  --user USER        systemd 运行用户（默认 sudo 调用者或当前用户）
  -h, --help         显示本帮助

环境变量：
  WHEELS_DIR         离线 wheel 目录；设置后使用 --no-index 安装，不访问外网
  PYTHON_BIN         Python 解释器（默认 python3）
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --prefix)
      [[ $# -ge 2 ]] || die "--prefix 需要一个目录参数"
      PREFIX="$2"; shift 2 ;;
    --prefix=*)
      PREFIX="${1#*=}"; shift ;;
    --port)
      [[ $# -ge 2 ]] || die "--port 需要一个端口参数"
      PORT="$2"; PORT_EXPLICIT=1; shift 2 ;;
    --port=*)
      PORT="${1#*=}"; PORT_EXPLICIT=1; shift ;;
    --env-file)
      [[ $# -ge 2 ]] || die "--env-file 需要一个文件路径参数"
      ENV_FILE="$2"; shift 2 ;;
    --env-file=*)
      ENV_FILE="${1#*=}"; shift ;;
    --no-systemd)
      NO_SYSTEMD=1; shift ;;
    --no-demo)
      WITH_DEMO=0; shift ;;
    --user)
      [[ $# -ge 2 ]] || die "--user 需要一个用户名参数"
      SERVICE_USER="$2"; shift 2 ;;
    --user=*)
      SERVICE_USER="${1#*=}"; shift ;;
    -h|--help)
      usage; exit 0 ;;
    *)
      die "未知参数：$1（使用 --help 查看用法）" ;;
  esac
done

[[ "$PORT" =~ ^[0-9]+$ ]] && (( PORT >= 1 && PORT <= 65535 )) \
  || die "端口不合法：$PORT（应为 1~65535 的整数）"

# 检查源文件
[[ -f "$REPO_ROOT/app/app.py" ]] || die "未找到 $REPO_ROOT/app/app.py，请在完整源码仓库中运行本脚本"
[[ -f "$SCRIPT_DIR/.env.example" ]] || die "缺少模板文件 $SCRIPT_DIR/.env.example"

# 检查运行用户
id "$SERVICE_USER" >/dev/null 2>&1 || die "运行用户不存在：$SERVICE_USER"
SERVICE_GROUP="$(id -gn "$SERVICE_USER")"
if [[ "$NO_SYSTEMD" -eq 0 ]]; then
  [[ "$EUID" -eq 0 ]] || die "安装 systemd/nginx 需要 root 权限：请使用 sudo 运行，或追加 --no-systemd"
  [[ "$SERVICE_USER" != "root" ]] || die "systemd 服务必须由普通用户运行：请通过 sudo 以普通用户调用，或用 --user 指定普通用户"
fi

# 解析目录（绝对路径）
mkdir -p "$PREFIX" || die "无法创建安装目录 $PREFIX（请检查权限，或使用 --prefix 指定可写目录）"
PREFIX="$(cd "$PREFIX" && pwd)"
if [[ -z "$ENV_FILE" ]]; then
  ENV_FILE="$PREFIX/.env"
else
  ENV_DIR="$(dirname "$ENV_FILE")"
  mkdir -p "$ENV_DIR" || die "无法创建环境文件目录 $ENV_DIR"
  ENV_FILE="$(cd "$ENV_DIR" && pwd)/$(basename "$ENV_FILE")"
fi

info "安装目录：$PREFIX"
info "监听地址：127.0.0.1:$PORT"
info "运行用户：$SERVICE_USER:$SERVICE_GROUP"
info "环境文件：$ENV_FILE"

# 1. 创建目录结构
mkdir -p "$PREFIX/app" "$PREFIX/data" "$PREFIX/uploads" "$PREFIX/logs" \
         "$PREFIX/run" "$PREFIX/backups" "$PREFIX/bin" "$PREFIX/config" "$PREFIX/app/uploads"

# 2. 复制应用源码（排除缓存、数据库、上传目录）
info "复制应用源码到 $PREFIX/app ..."
tar -C "$REPO_ROOT/app" \
  --exclude='__pycache__' --exclude='*.pyc' --exclude='*.pyo' \
  --exclude='*.db' --exclude='*.db-shm' --exclude='*.db-wal' \
  --exclude='uploads' --exclude='.pytest_cache' \
  -cf - . | tar -C "$PREFIX/app" -xf -

# 3. 复制运维脚本
for script in bootstrap_db.py backup.sh restore.sh healthcheck.sh verify.sh; do
  [[ -f "$SCRIPT_DIR/$script" ]] || die "缺少部署脚本 $SCRIPT_DIR/$script"
  install -m 755 "$SCRIPT_DIR/$script" "$PREFIX/bin/$script"
done

# 4. 创建独立 venv 并安装依赖（优先 requirements.lock）
PY_BIN="$PREFIX/venv/bin/python"
if [[ ! -x "$PY_BIN" ]]; then
  info "创建独立虚拟环境 $PREFIX/venv ..."
  "$PYTHON_BIN" -m venv "$PREFIX/venv" \
    || die "创建虚拟环境失败：请确认已安装 python3-venv（Ubuntu: sudo apt install python3-venv）"
fi

REQ_FILE="$PREFIX/app/requirements.lock"
if [[ ! -f "$REQ_FILE" ]]; then
  REQ_FILE="$PREFIX/app/requirements.txt"
fi
[[ -f "$REQ_FILE" ]] || die "未找到依赖文件 requirements.lock / requirements.txt"
info "安装 Python 依赖：$REQ_FILE ..."
if [[ -n "${WHEELS_DIR:-}" ]]; then
  [[ -d "$WHEELS_DIR" ]] || die "离线 wheel 目录不存在：$WHEELS_DIR"
  "$PY_BIN" -m pip install --disable-pip-version-check --no-index \
    --find-links "$WHEELS_DIR" -r "$REQ_FILE" \
    || die "离线依赖安装失败：请确认 wheel 目录包含 Python $( "$PY_BIN" -c 'import sys; print(".".join(map(str, sys.version_info[:2])))' ) 对应平台的全部 wheel"
else
  "$PY_BIN" -m pip install --disable-pip-version-check -r "$REQ_FILE" \
    || die "依赖安装失败：请检查网络或 pip 源；离线环境可先运行 scripts/export_wheels.sh 再用 scripts/install_offline.sh"
fi

# 5. 生成 / 复用 .env（随机密钥只在首次生成，不打印到日志）
if [[ ! -f "$ENV_FILE" ]]; then
  info "生成环境文件 $ENV_FILE ..."
  SECRET_KEY="$("$PY_BIN" -c 'import secrets; print(secrets.token_hex(32))')"
  DEVICE_TOKEN="$("$PY_BIN" -c 'import secrets; print("mfd_" + secrets.token_urlsafe(24))')"
  sed -e "s|__PREFIX__|$PREFIX|g" \
      -e "s|__SECRET_KEY__|$SECRET_KEY|g" \
      -e "s|__DEVICE_TOKEN__|$DEVICE_TOKEN|g" \
      -e "s|__PORT__|$PORT|g" \
      "$SCRIPT_DIR/.env.example" > "$ENV_FILE" \
    || die "生成环境文件失败：$ENV_FILE"
  chmod 600 "$ENV_FILE"
  info "已随机生成 SECRET_KEY 与 DEVICE_API_TOKEN（仅写入 $ENV_FILE，权限 600）"
else
  chmod 600 "$ENV_FILE" 2>/dev/null || warn "无法设置 $ENV_FILE 权限为 600，请手动检查"
  if [[ "$PORT_EXPLICIT" -eq 1 ]]; then
    sed -i -E "s|^PORT=.*|PORT=$PORT|" "$ENV_FILE"
  fi
  info "复用已有环境文件 $ENV_FILE（保留已有密钥）"
fi

# 6. 初始化 SQLite 数据库（幂等）
info "初始化 SQLite 数据库 ..."
BOOT_ARGS=(--app-dir "$PREFIX/app" --env-file "$ENV_FILE")
if [[ "$WITH_DEMO" -eq 1 ]]; then
  BOOT_ARGS+=(--demo)
else
  BOOT_ARGS+=(--no-demo)
fi
"$PY_BIN" "$PREFIX/bin/bootstrap_db.py" "${BOOT_ARGS[@]}" \
  || die "数据库初始化失败：请检查 $ENV_FILE 中 DB_PATH / UPLOAD_DIR 是否可写"

# 7. 渲染 systemd 与 nginx 配置
info "渲染 systemd / nginx 配置 ..."
render_template() {
  sed -e "s|__PREFIX__|$PREFIX|g" \
      -e "s|__USER__|$SERVICE_USER|g" \
      -e "s|__GROUP__|$SERVICE_GROUP|g" \
      -e "s|__ENV_FILE__|$ENV_FILE|g" \
      -e "s|__PORT__|$PORT|g" \
      "$1"
}
render_template "$SCRIPT_DIR/microfarm.service" > "$PREFIX/config/microfarm.service"
render_template "$SCRIPT_DIR/nginx-microfarm.conf" > "$PREFIX/config/nginx-microfarm.conf"
chmod 644 "$PREFIX/config/microfarm.service" "$PREFIX/config/nginx-microfarm.conf"

{
  printf 'PREFIX=%q\n' "$PREFIX"
  printf 'PORT=%q\n' "$PORT"
  printf 'ENV_FILE=%q\n' "$ENV_FILE"
  printf 'SERVICE_USER=%q\n' "$SERVICE_USER"
  printf 'DEMO=%q\n' "$WITH_DEMO"
} > "$PREFIX/config/install.meta"
chmod 644 "$PREFIX/config/install.meta"

# 8. 权限与 systemd / nginx 安装
if [[ "$EUID" -eq 0 && "$SERVICE_USER" != "root" ]]; then
  chown -R "$SERVICE_USER:$SERVICE_GROUP" "$PREFIX"
fi

if [[ "$NO_SYSTEMD" -eq 1 ]]; then
  info "已跳过 systemd / nginx 安装（--no-systemd），配置已渲染到 $PREFIX/config/"
else
  info "安装 systemd 服务 ..."
  install -m 644 "$PREFIX/config/microfarm.service" /etc/systemd/system/microfarm.service
  systemctl daemon-reload
  systemctl enable microfarm.service >/dev/null
  systemctl restart microfarm.service \
    || die "启动 microfarm 服务失败，请执行 journalctl -u microfarm -n 50 --no-pager 查看日志"

  if command -v nginx >/dev/null 2>&1; then
    info "安装 nginx 站点配置 ..."
    install -m 644 "$PREFIX/config/nginx-microfarm.conf" /etc/nginx/sites-available/microfarm
    ln -sfn /etc/nginx/sites-available/microfarm /etc/nginx/sites-enabled/microfarm
    if [[ -L /etc/nginx/sites-enabled/default ]]; then
      warn "检测到 nginx 默认站点仍启用；如访问出现默认欢迎页，可执行：sudo rm -f /etc/nginx/sites-enabled/default"
    fi
    nginx -t || die "nginx 配置校验失败，请检查 $PREFIX/config/nginx-microfarm.conf"
    systemctl reload nginx || systemctl restart nginx || warn "nginx 重载失败，请手动检查 nginx 服务"
  else
    warn "未检测到 nginx：已仅安装 systemd 服务；请安装 nginx 后复制 $PREFIX/config/nginx-microfarm.conf"
  fi
fi

cat <<EOF

[完成] 微农云智安装完成
  安装目录：$PREFIX
  环境文件：$ENV_FILE（权限 600，含随机密钥，请勿提交到仓库）
  运维脚本：$PREFIX/bin/{backup.sh,restore.sh,healthcheck.sh,verify.sh}
  配置文件：$PREFIX/config/{microfarm.service,nginx-microfarm.conf}

后续操作：
  1) 校验部署：$PREFIX/bin/verify.sh
  2) 健康检查：$PREFIX/bin/healthcheck.sh
  3) 默认账号：admin / admin123（请登录后立即在“修改密码”或用户管理中改密）
  4) 备份数据库与上传目录：$PREFIX/bin/backup.sh
EOF

if [[ "$NO_SYSTEMD" -eq 1 ]]; then
  cat <<EOF
  5) 未安装 systemd，手动启动示例：
     cd $PREFIX/app && set -a && . "$ENV_FILE" && set +a && \\
       exec $PREFIX/venv/bin/gunicorn --workers 1 --threads 16 --timeout 120 \\
       --bind 127.0.0.1:$PORT "app:create_app()"
EOF
fi
