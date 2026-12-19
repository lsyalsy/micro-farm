#!/usr/bin/env bash
# 从干净克隆构建源码发布包（排除 .git / venv / 数据库 / 上传 / 缓存 / 日志 / zip）
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
VERSION="v1.2.0"
REF=""
OUTPUT_DIR="$REPO_ROOT/dist"

die() { echo "[错误] $*" >&2; exit 1; }
info() { echo "[信息] $*"; }

usage() {
  cat <<'EOF'
用法：build_release.sh [--version v1.2.0] [--ref <git-ref>] [--output DIR]

  --version VER   版本号，决定输出文件名 micro-farm-<VER>-source.zip（默认 v1.2.0）
  --ref REF       构建所用 git ref（默认优先使用 tag/分支 <version>，不存在则用 HEAD）
  --output DIR    输出目录（默认仓库根目录 dist/）
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --version) VERSION="$2"; shift 2 ;;
    --version=*) VERSION="${1#*=}"; shift ;;
    --ref) REF="$2"; shift 2 ;;
    --ref=*) REF="${1#*=}"; shift ;;
    --output) OUTPUT_DIR="$2"; shift 2 ;;
    --output=*) OUTPUT_DIR="${1#*=}"; shift ;;
    -h|--help) usage; exit 0 ;;
    *) die "未知参数：$1" ;;
  esac
done

command -v git >/dev/null 2>&1 || die "未找到 git"
command -v zip >/dev/null 2>&1 || die "未找到 zip，请安装：sudo apt-get install -y zip"
command -v unzip >/dev/null 2>&1 || die "未找到 unzip，请安装：sudo apt-get install -y unzip"

if [[ -z "$REF" ]]; then
  if git -C "$REPO_ROOT" rev-parse -q --verify "refs/tags/$VERSION" >/dev/null 2>&1; then
    REF="$VERSION"
  elif git -C "$REPO_ROOT" rev-parse -q --verify "$VERSION" >/dev/null 2>&1; then
    REF="$VERSION"
  else
    REF="HEAD"
  fi
fi
COMMIT="$(git -C "$REPO_ROOT" rev-parse --verify "$REF^{commit}" 2>/dev/null)" \
  || die "无效的 git ref：$REF"

WORK_DIR="$(mktemp -d)"
trap 'rm -rf "$WORK_DIR"' EXIT
SRC_DIR="$WORK_DIR/micro-farm"

info "从本地仓库干净克隆（ref=$REF commit=${COMMIT:0:12}）..."
git clone --quiet --no-hardlinks "$REPO_ROOT" "$SRC_DIR" \
  || die "干净克隆失败"
git -C "$SRC_DIR" checkout --quiet --detach "$COMMIT" \
  || die "检出 $COMMIT 失败"

# 清理克隆中可能存在的非版本控制产物（正常干净克隆不会有）
find "$SRC_DIR" -path "$SRC_DIR/.git" -prune -o \
  \( -name '__pycache__' -o -name '.pytest_cache' -o -name '.mypy_cache' -o -name '.ruff_cache' \
     -o -name 'venv' -o -name '.venv' -o -name 'node_modules' \) -type d -print0 \
  | xargs -0 rm -rf
find "$SRC_DIR" -path "$SRC_DIR/.git" -prune -o \
  \( -name '*.pyc' -o -name '*.pyo' \
     -o \( -name '*.db' ! -path "$SRC_DIR/samples/microfarm-sample.db" \) \
     -o -name '*.db-shm' -o -name '*.db-wal' \
     -o -name '*.log' -o -name '*.err' -o -name '*.zip' -o -name '*.whl' \) -type f -print0 \
  | xargs -0 rm -f
rm -rf "$SRC_DIR/.git" "$SRC_DIR/app/uploads" "$SRC_DIR/data" "$SRC_DIR/logs" "$SRC_DIR/dist"

# 校验：关键文件存在
for required in README.md LICENSE app/app.py app/requirements.txt app/requirements.lock \
                app/tests/test_app.py deploy/school-server/install.sh \
                deploy/school-server/README.md scripts/build_release.sh \
                scripts/build_sample_db.py samples/microfarm-sample.db samples/README.md \
                docs/archive-sample-data.md .github/workflows/tests.yml; do
  [[ -e "$SRC_DIR/$required" ]] || die "发布包缺少必要文件：$required"
done

# 校验：禁止残留敏感/运行产物
if find "$SRC_DIR" \( -name '.env' -o -name '*.sqlite' -o -name '*.pem' \
     -o -name '*.key' -o -name '*.zip' \
     -o \( -name '*.db' ! -path "$SRC_DIR/samples/microfarm-sample.db" \) \
     -o -name '*.db-shm' -o -name '*.db-wal' \) -print | grep -q .; then
  die "发布包中发现不应包含的文件（.env/数据库/私钥/zip 等，样例库除外）"
fi
if [[ -d "$SRC_DIR/app/uploads" ]]; then
  die "发布包不应包含 app/uploads 运行目录"
fi

# 校验：可执行位与换行
info "校验脚本可执行位与文本换行 ..."
while IFS= read -r -d '' sh; do
  [[ -x "$sh" ]] || die "脚本缺少可执行权限：${sh#$SRC_DIR/}（请 chmod +x 后提交）"
  if grep -q $'\r' "$sh"; then
    die "脚本包含 CRLF 换行：${sh#$SRC_DIR/}（请转换为 LF）"
  fi
done < <(find "$SRC_DIR" -name '*.sh' -type f -print0)

while IFS= read -r -d '' f; do
  if grep -Iq . "$f" 2>/dev/null && grep -q $'\r' "$f" 2>/dev/null; then
    die "文本文件包含 CRLF 换行：${f#$SRC_DIR/}"
  fi
done < <(find "$SRC_DIR" -type f \( -name '*.py' -o -name '*.yml' -o -name '*.yaml' \
  -o -name '*.service' -o -name '*.conf' -o -name '*.toml*' -o -name '*.example' \
  -o -name '*.json' -o -name '*.md' \) -print0)

# 校验：部署配置不得包含旧硬编码路径/演示 IP
OLD_PATH_RE='/opt/micro''farm([^a-zA-Z0-9_-]|$)'
DEMO_IP_RE='8\.210\.39\.''250'
if grep -RInE "${OLD_PATH_RE}|${DEMO_IP_RE}" \
    "$SRC_DIR/deploy/school-server" "$SRC_DIR/scripts" >/dev/null 2>&1; then
  die "deploy/school-server 或 scripts 中仍包含旧硬编码路径或演示 IP"
fi

mkdir -p "$OUTPUT_DIR"
OUTPUT_DIR="$(cd "$OUTPUT_DIR" && pwd)"
ZIP_NAME="micro-farm-${VERSION}-source.zip"
ZIP_PATH="$OUTPUT_DIR/$ZIP_NAME"
rm -f "$ZIP_PATH"

info "打包 $ZIP_PATH ..."
(
  cd "$WORK_DIR"
  zip -r -q -9 "$ZIP_PATH" micro-farm \
    -x 'micro-farm/.git/*' \
       '*/__pycache__/*' '*.pyc' '*.pyo' \
       '*/venv/*' '*/.venv/*' \
       '*.db-shm' '*.db-wal' '*.sqlite' \
       '*/data/*.db' '*/logs/*.db' '*/uploads/*.db' \
       '*.log' '*.err' '*.zip' '*.whl' \
       '*/uploads/*' '*/data/*' '*/logs/*' \
       '*/node_modules/*'
) || die "zip 打包失败"

# 校验压缩包内容
info "校验压缩包内容 ..."
LIST="$WORK_DIR/zip-list.txt"
unzip -Z1 "$ZIP_PATH" > "$LIST"
for entry in "micro-farm/README.md" "micro-farm/LICENSE" "micro-farm/app/app.py" \
             "micro-farm/app/tests/test_app.py" "micro-farm/docs/" \
             "micro-farm/hardware/" "micro-farm/simulator/" "micro-farm/deploy/school-server/install.sh" \
             "micro-farm/.github/workflows/tests.yml" "micro-farm/app/requirements.lock" \
             "micro-farm/samples/" "micro-farm/samples/README.md" \
             "micro-farm/samples/microfarm-sample.db" "micro-farm/docs/archive-sample-data.md"; do
  if ! grep -q "^${entry}" "$LIST"; then
    die "压缩包缺少条目：$entry"
  fi
done
BAD_ENTRIES="$(grep -E '^(micro-farm/\.git/|micro-farm/.*/__pycache__/|micro-farm/.*\.(pyc|log|zip)$|micro-farm/.*\.db(-shm|-wal)?$|micro-farm/.*/uploads/)' "$LIST" \
  | grep -v '^micro-farm/samples/microfarm-sample\.db$' || true)"
if [ -n "$BAD_ENTRIES" ]; then
  die "压缩包包含禁止条目（.git/缓存/数据库/日志/zip/上传；仅 samples/microfarm-sample.db 例外）"
fi

# 计算大小与 SHA256
SIZE_BYTES="$(stat -c '%s' "$ZIP_PATH")"
SHA256="$(sha256sum "$ZIP_PATH" | awk '{print $1}')"
echo "$SHA256  $ZIP_NAME" > "$ZIP_PATH.sha256"

cat <<EOF
[完成] 源码包构建完成
  文件：$ZIP_PATH
  大小：$SIZE_BYTES 字节（$(du -h "$ZIP_PATH" | cut -f1)）
  SHA256：$SHA256
  校验文件：$ZIP_PATH.sha256
  版本：$VERSION（commit ${COMMIT:0:12}）
EOF
