# -*- coding: utf-8 -*-
"""夜间自动 Git 检查点：只提交代码目录，拦截疑似敏感信息，绝不强推。

由系统定时任务调用；也可手动执行：
    python app/tools/git_checkpoint.py --dry-run
    python app/tools/git_checkpoint.py --until 2026-12-17T10:00:00+08:00

运行日志和锁文件位于已忽略的 app/data/，不会写入 GitHub。
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = ROOT / "app" / "data"
LOG_PATH = DATA_DIR / "git_checkpoint.log"
LOCK_PATH = DATA_DIR / "git_checkpoint.lock"
PATH_ROOTS = [".gitignore", "README.md", "LICENSE", "app", "hardware", "simulator", "docs"]

DENY_SUFFIXES = {
    ".pyc", ".pyo", ".db", ".sqlite", ".sqlite3", ".db-wal", ".db-shm",
    ".log", ".tmp", ".err", ".zip", ".7z", ".rar", ".mp4", ".mov", ".avi",
    ".exe", ".dll", ".pem", ".key", ".p12", ".pfx", ".token",
}
PLACEHOLDER = re.compile(
    r"(?i)(your|paste|example|placeholder|changeme|change-me|dummy|fake|sample|"
    r"test|xxxx|replace|todo|<[^>]*>|填入|填写|你的|示例|默认|此处)"
)
LITERAL_ASSIGN = re.compile(
    r"""^\s*["']?(?:[A-Za-z_]\w*\.)?(?P<key>[A-Za-z_]\w*)["']?\s*(?:=|:)\s*"""
    r"""(?P<quote>["'])(?P<value>.*?)(?P=quote)\s*,?\s*(?:#.*)?$"""
)
SENSITIVE_KEY = re.compile(r"(?i)(SSID|PASSWORD|PASSWD|SECRET|TOKEN|ACCESS_KEY|PRIVATE_KEY)")
WIFI_CONNECT = re.compile(
    r"\.connect\(\s*(?P<q1>[\"'])(?P<ssid>.*?)(?P=q1)\s*,\s*"
    r"(?P<q2>[\"'])(?P<password>.*?)(?P=q2)",
    re.DOTALL,
)
BEARER_LITERAL = re.compile(r"(?i)\bBearer\s+(?P<q>[\"']?)(?P<token>[A-Za-z0-9._-]{12,})(?P=q)")
SECRET_PATTERNS = [
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bmf-frp-[A-Za-z0-9._-]{8,}\b"),
    re.compile(r"\bLTAI[A-Za-z0-9]{12,}\b"),
    re.compile(r"://[^/\s:@]+:[^/\s@]+@"),
]


def log(message: str) -> None:
    line = f"[{dt.datetime.now().astimezone():%Y-%m-%d %H:%M:%S}] {message}"
    print(line, flush=True)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("a", encoding="utf-8") as fp:
        fp.write(line + "\n")


def git(*args: str, check: bool = True, timeout: int = 180) -> subprocess.CompletedProcess:
    exe = shutil.which("git") or r"C:\Program Files\Git\cmd\git.exe"
    env = os.environ.copy()
    env.update({
        "GIT_TERMINAL_PROMPT": "0",
        "GCM_INTERACTIVE": "never",
        "LC_ALL": "C.UTF-8",
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "core.safecrlf",
        "GIT_CONFIG_VALUE_0": "false",
    })
    result = subprocess.run(
        [exe, *args], cwd=ROOT, env=env, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, timeout=timeout,
    )
    if check and result.returncode != 0:
        output = command_output(result)[-3000:]
        raise RuntimeError(f"git {' '.join(args)} 失败：{output}")
    return result


def decode(data: bytes | None) -> str:
    return (data or b"").decode("utf-8", errors="replace")


def command_output(result: subprocess.CompletedProcess) -> str:
    return decode(result.stdout) + decode(result.stderr)


def git_lines(*args: str) -> list[str]:
    result = git(*args)
    return [line for line in decode(result.stdout).splitlines() if line]


def denied_path(path: str) -> str:
    normalized = path.replace("\\", "/")
    name = normalized.rsplit("/", 1)[-1].lower()
    lowered = normalized.lower()
    is_example = "example" in name or name.endswith(".template")
    if name == ".env" or (name.startswith(".env.") and not is_example):
        return "真实环境变量文件"
    if name in {"frpc.toml", "frps.toml"} and not is_example:
        return "真实 frp 配置"
    if ".local." in name and not is_example:
        return "本机私有配置"
    if name.startswith("id_") or name in {"credentials", ".netrc"}:
        return "密钥或凭据文件"
    if "/device_backup_" in lowered or lowered.startswith("device_backup_"):
        return "设备备份"
    suffix = Path(name).suffix.lower()
    if suffix in DENY_SUFFIXES or name.endswith((".db-wal", ".db-shm")):
        return f"不提交的扩展名 {suffix}"
    return ""


def added_text(path: str, untracked: bool) -> str:
    file_path = ROOT / path
    if not file_path.is_file():
        return ""
    try:
        data = file_path.read_bytes()
    except OSError:
        return ""
    if b"\0" in data[:8192] or len(data) > 5 * 1024 * 1024:
        return "__BINARY_OR_TOO_LARGE__"
    if untracked:
        return data.decode("utf-8", errors="ignore")
    result = git("diff", "--no-color", "--unified=0", "HEAD", "--", path, check=False)
    lines = []
    for line in decode(result.stdout).splitlines():
        if line.startswith("+") and not line.startswith("+++"):
            lines.append(line[1:])
    return "\n".join(lines)


def sensitivity_reason(text: str) -> str:
    if text == "__BINARY_OR_TOO_LARGE__":
        return "二进制或超过 5MB"
    for pattern in SECRET_PATTERNS:
        if pattern.search(text):
            return "疑似 Token、私钥或带密码的 URL"
    wifi = WIFI_CONNECT.search(text)
    if wifi and not PLACEHOLDER.search(wifi.group("password")):
        return "WiFi connect() 疑似填写了真实密码"
    bearer = BEARER_LITERAL.search(text)
    if bearer and not PLACEHOLDER.search(bearer.group("token")):
        return "Bearer 后疑似填写了真实 Token"
    for line in text.splitlines():
        match = LITERAL_ASSIGN.match(line)
        if not match:
            continue
        key = match.group("key")
        value = match.group("value").strip()
        if re.search(r"(?i)(_HASH|_AT|_TIME|_TTL|_TYPE|_URL|_PATH|_COLUMN)$", key):
            continue
        if SENSITIVE_KEY.search(key) and value and not PLACEHOLDER.search(value):
            return f"{key} 疑似填写了真实值"
    return ""


def acquire_lock() -> bool:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if LOCK_PATH.exists():
        age = time.time() - LOCK_PATH.stat().st_mtime
        if age < 20 * 60:
            log(f"另一个检查点仍在运行（锁龄 {int(age)} 秒），本次跳过")
            return False
        LOCK_PATH.unlink(missing_ok=True)
    try:
        fd = os.open(LOCK_PATH, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        with os.fdopen(fd, "w", encoding="utf-8") as fp:
            fp.write(str(os.getpid()))
        return True
    except FileExistsError:
        log("检查点锁刚被创建，本次跳过")
        return False


def release_lock() -> None:
    try:
        LOCK_PATH.unlink(missing_ok=True)
    except OSError:
        pass


def main() -> int:
    parser = argparse.ArgumentParser(description="安全的 Git 夜间自动检查点")
    parser.add_argument("--until", help="本次自动提交窗口截止时间，ISO 8601 格式")
    parser.add_argument("--grace-minutes", type=int, default=10, help="截止后允许迟到执行的分钟数")
    parser.add_argument("--dry-run", action="store_true", help="只检查，不 add/commit/push")
    args = parser.parse_args()

    now = dt.datetime.now().astimezone()
    if args.until:
        deadline = dt.datetime.fromisoformat(args.until)
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=now.tzinfo)
        if now > deadline + dt.timedelta(minutes=args.grace_minutes):
            log("已超过本次自动提交窗口，跳过；之后不会再提交")
            return 0

    if not acquire_lock():
        return 0

    committed = False
    try:
        branch = git_lines("rev-parse", "--abbrev-ref", "HEAD")[0]
        if branch != "main":
            log(f"当前分支是 {branch}，不是 main；为避免误提交，本次停止")
            return 1

        # 已有暂存内容也必须通过同样的安全检查，不能盲目提交。
        staged = set(git_lines("diff", "--cached", "--name-only", "--diff-filter=ACMR"))
        tracked = set(git_lines("diff", "HEAD", "--name-only", "--", *PATH_ROOTS))
        untracked = set(git_lines("ls-files", "--others", "--exclude-standard", "--", *PATH_ROOTS))
        candidates = sorted(tracked | untracked | staged)
        if not candidates:
            log("没有需要提交的代码改动")
            return 0

        safe: list[str] = []
        blocked: list[tuple[str, str]] = []
        untracked_set = untracked - tracked
        for path in candidates:
            reason = denied_path(path)
            if not reason:
                try:
                    reason = sensitivity_reason(added_text(path, path in untracked_set))
                except Exception as exc:
                    reason = f"无法扫描：{type(exc).__name__}"
            if reason:
                blocked.append((path, reason))
            else:
                safe.append(path)

        for path, reason in blocked:
            log(f"跳过 {path}：{reason}")
        if not safe:
            log("没有可安全提交的文件；保留工作区原样")
            return 0

        if args.dry_run:
            for path in safe:
                log(f"可提交：{path}")
            log(f"只读检查完成：{len(safe)} 个安全文件，{len(blocked)} 个排除文件")
            return 0

        git("add", "-A", "--", *safe)

        # add 后按 HEAD 的完整差异再扫一次，避免只看新增行时漏掉上下文。
        for path in safe:
            reason = denied_path(path) or sensitivity_reason(added_text(path, False))
            if reason:
                log(f"提交前复检未通过 {path}：{reason}；已停止，未提交")
                return 1

        # 只比较和提交本轮安全路径；其他会话已暂存的文件保持原暂存状态。
        staged_check = git("diff", "--cached", "--quiet", "--", *safe, check=False)
        if staged_check.returncode == 0:
            log("安全文件与 HEAD 无差异，无需提交")
        elif staged_check.returncode == 1:
            message = f"chore(checkpoint): 夜间自动保存 {now:%Y-%m-%d %H:%M}"
            git("commit", "-m", message, "--", *safe)
            committed = True
            log(f"本地提交完成：{message}")
        else:
            raise RuntimeError("无法比较暂存区")

        fetch = git("fetch", "origin", "main", check=False, timeout=120)
        if fetch.returncode != 0:
            log("fetch 失败，稍后仍会尝试 push；下一次会重试")

        ahead = git("rev-list", "--count", "origin/main..HEAD", check=False)
        ahead_count = int(decode(ahead.stdout).strip() or "0") if ahead.returncode == 0 else 1
        if not committed and ahead_count == 0:
            log("远程没有待推送的本地提交")
            return 0

        push = git("push", "origin", "HEAD:main", check=False, timeout=240)
        if push.returncode == 0:
            log("已推送到 GitHub origin/main")
            return 0

        output = decode(push.stdout)[-2000:]
        if "non-fast-forward" in output or "fetch first" in output or "rejected" in output:
            log("远程 main 有新提交，普通推送被拒绝；未强推、未自动变基，保留本地提交，等待下一次或人工处理")
        else:
            log(f"推送失败，本地提交已保留：{output}")
        return 1
    except Exception as exc:
        log(f"检查点异常：{str(exc)[:2000]}")
        return 1
    finally:
        release_lock()


if __name__ == "__main__":
    sys.exit(main())
