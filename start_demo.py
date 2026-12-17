# -*- coding: utf-8 -*-
"""微农云智 · 一键本地演示启动器。

双击根目录的「启动演示.bat」即可：
1. 自动初始化 SQLite 演示库（data/microfarm.db）；
2. 启动 Flask 后端（http://127.0.0.1:5001）；
3. 启动电脑端模拟器控制面板（http://127.0.0.1:8300）与 4 路本地视频源（8200~8203）；
4. 等待就绪后自动打开大屏与模拟器面板。

停止方式：在本窗口按 Ctrl+C，或双击根目录的「停止演示.bat」。
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PYTHON = sys.executable
APP_PORT = 5001
PANEL_PORT = 8300
VIDEO_PORTS = [8200, 8201, 8202, 8203]
BASE = f"http://127.0.0.1:{APP_PORT}"
PANEL = f"http://127.0.0.1:{PANEL_PORT}"
DB_PATH = ROOT / "data" / "microfarm.db"
UPLOAD_DIR = ROOT / "data" / "uploads"
LOG_DIR = ROOT / "logs"
PAUSE_FLAG = ROOT / "simulator" / ".outputs_paused"


def http_json(url: str, timeout: float = 2.0):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except Exception:  # noqa: BLE001
        return None, None


def wait_until(predicate, timeout: float, desc: str, interval: float = 0.4) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            if predicate():
                return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(interval)
    print(f"[警告] 等待 {desc} 超时（{timeout:.0f}s），继续启动；可查看 logs/ 排查", flush=True)
    return False


def port_busy(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.4):
            return True
    except OSError:
        return False


def _ps_quote(text: str) -> str:
    return "'" + str(text).replace("'", "''") + "'"


def find_demo_processes() -> list[tuple[int, str]]:
    """仅查找本项目目录下由演示启动器拉起的 python 进程（返回 (pid, 命令行)）。"""
    if os.name != "nt":
        return []
    ps = (
        "$root = %s\n"
        "Get-CimInstance Win32_Process | Where-Object {\n"
        "  $_.ProcessId -ne %d -and $_.CommandLine -and $_.CommandLine.Contains($root) -and\n"
        "  ($_.CommandLine -match 'start_demo\\.py|app\\.py|computer_simulator\\.py|camera_service\\.py')\n"
        "} | ForEach-Object { \"{0}|{1}\" -f $_.ProcessId, ($_.CommandLine -replace \"[\\r\\n]\", ' ') }\n"
    ) % (_ps_quote(str(ROOT)), os.getpid())
    try:
        res = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                             capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=30)
    except Exception:  # noqa: BLE001
        return []
    found: list[tuple[int, str]] = []
    for line in (res.stdout or "").splitlines():
        if "|" in line:
            pid_text, _, cmdline = line.partition("|")
            if pid_text.strip().isdigit():
                found.append((int(pid_text.strip()), cmdline))
    return found


def _remove_pause_flag() -> None:
    try:
        PAUSE_FLAG.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        pass


def stop_demo_processes() -> int:
    """结束本项目遗留的后端、模拟器与视频服务进程。"""
    found = find_demo_processes()
    pids = [pid for pid, _ in found]
    if not pids:
        _remove_pause_flag()
        return 0
    # 优先结束启动器父进程（连同子进程树），避免它把主动停止误报为意外退出
    ordered = sorted(found, key=lambda item: 0 if "start_demo.py" in item[1] else 1)
    for pid, _ in ordered:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True)
        else:
            try:
                os.kill(pid, 15)
            except OSError:
                pass
    time.sleep(0.8)
    for pid, _ in find_demo_processes():
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)
    _remove_pause_flag()
    return len(pids)


def _port_owner(port: int) -> str:
    if os.name != "nt":
        return "?"
    ps = (
        f"(Get-NetTCPConnection -LocalPort {int(port)} -State Listen -ErrorAction SilentlyContinue "
        "| Select-Object -First 1).OwningProcess"
    )
    try:
        res = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                             capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=15)
        pid = (res.stdout or "").strip()
        return pid or "?"
    except Exception:  # noqa: BLE001
        return "?"


def ensure_zone_videos() -> int:
    sim_dir = ROOT / "simulator"
    videos_dir = sim_dir / "videos"
    exts = (".mp4", ".avi", ".mov", ".mkv", ".webm", ".m4v", ".flv")
    videos = [p for p in sorted(videos_dir.glob("*")) if p.suffix.lower() in exts] if videos_dir.is_dir() else []
    if not videos:
        return 0
    zone = sim_dir / "zone_videos.json"
    if not zone.is_file():
        names = [p.name for p in videos]
        zone.write_text(json.dumps({"a": names[0], "b": names[0], "c": names[-1]},
                                   ensure_ascii=False, indent=1), encoding="utf-8")
    return len(videos)


def init_database(reset: bool = False) -> bool:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    if reset:
        for suffix in ("", "-shm", "-wal"):
            try:
                Path(str(DB_PATH) + suffix).unlink()
            except FileNotFoundError:
                pass
    env = os.environ.copy()
    env.update({
        "REPO_DIR": str(ROOT),
        "DB_PATH": str(DB_PATH),
        "DB_BACKEND": "sqlite",
        "CAMERA_STREAM_URL": "http://127.0.0.1:8200/stream",
        "PYTHONIOENCODING": "utf-8",
    })
    script = ROOT / "deploy" / "demo-kit" / "bootstrap_sqlite.py"
    res = subprocess.run([PYTHON, str(script)], cwd=str(ROOT), env=env,
                         capture_output=True, text=True, encoding="utf-8",
                         errors="replace", timeout=120)
    for line in (res.stdout or "").strip().splitlines():
        print("  " + line, flush=True)
    if res.returncode != 0:
        print((res.stderr or "").strip()[-1200:], flush=True)
        return False
    return True


def _camera_jpeg_ready(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/capture", timeout=1.5) as resp:
            return resp.status == 200 and resp.read(3) == b"\xff\xd8\xff"
    except Exception:  # noqa: BLE001
        return False


def _tail(path: Path, lines: int = 15) -> str:
    try:
        content = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(content[-lines:])
    except OSError:
        return ""


def main() -> int:
    parser = argparse.ArgumentParser(description="微农云智一键本地演示启动器")
    parser.add_argument("--stop", action="store_true", help="停止正在运行的演示环境")
    parser.add_argument("--no-open", action="store_true", help="启动后不自动打开浏览器")
    parser.add_argument("--reset", action="store_true", help="启动前重置演示 SQLite 数据库")
    args = parser.parse_args()

    if args.stop:
        count = stop_demo_processes()
        print(f"[停止] 已清理演示进程 {count} 个，端口 5001 / 8300 / 8200~8203 已释放")
        return 0

    print("=" * 62)
    print(" 微农云智 · 一键演示启动")
    print("=" * 62)

    cleaned = stop_demo_processes()
    if cleaned:
        print(f"[清理] 已结束上次残留的演示进程 {cleaned} 个", flush=True)

    busy = [p for p in [APP_PORT, PANEL_PORT, *VIDEO_PORTS] if port_busy(p)]
    if busy:
        detail = ", ".join(f"{p}(PID {_port_owner(p)})" for p in busy)
        print(f"[错误] 端口被其他程序占用：{detail}")
        print("       请先关闭占用程序，或双击「停止演示.bat」后再试。")
        return 1

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    video_count = ensure_zone_videos()
    print(f"[1/4] 初始化 SQLite 演示数据（{DB_PATH.relative_to(ROOT)}）...", flush=True)
    if not init_database(reset=args.reset):
        print("[错误] SQLite 初始化失败，请检查 Python 环境与日志。")
        return 1
    if video_count:
        print(f"      检测到本地演示视频 {video_count} 个，4 路摄像头将自动出画面。", flush=True)
    else:
        print("      未找到 simulator/videos 视频文件，摄像头将显示未连接占位。", flush=True)

    print(f"[2/4] 启动 Flask 后端（SQLite）：{BASE}", flush=True)
    backend_log = open(LOG_DIR / "backend.log", "w", encoding="utf-8")
    app_env = os.environ.copy()
    app_env.update({
        "DB_BACKEND": "sqlite",
        "DB_PATH": str(DB_PATH),
        "UPLOAD_DIR": str(UPLOAD_DIR),
        "SECRET_KEY": "microfarm-local-demo-secret",
        "ENABLE_ASYNC_LIVE_STATUS": "0",
        "PYTHONUNBUFFERED": "1",
        "PYTHONIOENCODING": "utf-8",
        "PORT": str(APP_PORT),
    })
    backend = subprocess.Popen(
        [PYTHON, "-u", str(ROOT / "app" / "app.py"), str(APP_PORT)],
        cwd=str(ROOT / "app"), env=app_env, stdout=backend_log, stderr=subprocess.STDOUT)

    print(f"[3/4] 启动模拟器面板与本地视频：{PANEL}", flush=True)
    sim_log = open(LOG_DIR / "simulator.log", "w", encoding="utf-8")
    sim_env = os.environ.copy()
    sim_env["PYTHONIOENCODING"] = "utf-8"
    simulator = subprocess.Popen(
        [PYTHON, "-u", str(ROOT / "simulator" / "computer_simulator.py"),
         "--url", BASE, "--panel-port", str(PANEL_PORT), "--video-port", "8200",
         "--videos-dir", str(ROOT / "simulator" / "videos"),
         "--interval", "2", "--heartbeat", "2", "--command-interval", "1",
         "--seed", "20261217", "--no-backfill", "--video-fps", "5", "--video-width", "640"],
        cwd=str(ROOT / "simulator"), env=sim_env, stdout=sim_log, stderr=subprocess.STDOUT)

    ok = True
    try:
        print("[4/4] 等待服务就绪 ...", flush=True)
        ok_health = wait_until(lambda: http_json(BASE + "/healthz")[0] == 200, 25, "后端")
        ok_panel = wait_until(
            lambda: (http_json(PANEL + "/api/state")[1] or {}).get("ok") is True, 20, "模拟器面板")
        ok_fresh = wait_until(
            lambda: (http_json(BASE + "/api/screen/dashboard")[1] or {}).get("fresh") is True,
            25, "模拟器首次上报")
        if video_count:
            ok_cam = wait_until(
                lambda: all(_camera_jpeg_ready(p) for p in VIDEO_PORTS), 25, "4 路视频出帧")
        else:
            ok_cam = True
        ok = ok_health and ok_panel and ok_fresh
        if ok:
            print("      后端 / 模拟器 / 大屏数据" + (" / 4 路视频" if ok_cam else "") + " 已就绪。", flush=True)

        print()
        print("=" * 62)
        print(" 微农云智演示环境已启动")
        print(f" 环境监测大屏 : {BASE}/")
        print(f" 管理控制台   : {BASE}/dashboard   （账号 admin / admin123）")
        print(f" 模拟器面板   : {PANEL}/")
        print(" 一键暂停输出 : 模拟器面板顶部「暂停所有输出」按钮，或按 P")
        print(" 演示数据库   : data/microfarm.db（SQLite）")
        print(" 运行日志     : logs/backend.log · logs/simulator.log")
        print(" 停止服务     : 本窗口按 Ctrl+C，或双击根目录「停止演示.bat」")
        print("=" * 62)
        print(flush=True)

        if ok and not args.no_open:
            try:
                webbrowser.open(BASE + "/")
                webbrowser.open_new_tab(PANEL + "/")
            except Exception:  # noqa: BLE001
                pass

        while True:
            if backend.poll() is not None:
                print("[错误] 后端已意外退出，日志末尾：")
                print(_tail(LOG_DIR / "backend.log"))
                ok = False
                break
            if simulator.poll() is not None:
                print("[错误] 模拟器已意外退出，日志末尾：")
                print(_tail(LOG_DIR / "simulator.log"))
                ok = False
                break
            time.sleep(0.4)
    except KeyboardInterrupt:
        print("\n[停止] 收到 Ctrl+C，正在停止演示环境 ...", flush=True)
    finally:
        for proc in (simulator, backend):
            if proc.poll() is None:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
                else:
                    proc.terminate()
        _remove_pause_flag()
        for handle in (sim_log, backend_log):
            try:
                handle.close()
            except Exception:  # noqa: BLE001
                pass
        print("[完成] 演示环境已停止。", flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
