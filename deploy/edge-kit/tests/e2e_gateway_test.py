#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""边缘网关端到端自测（仅依赖标准库）。

覆盖：
  A. 真实 computer_simulator.py（--once）经网关转发到本地模拟云端
  B. 入站 X-Msg-Id 幂等去重
  C. 云端 503 时断网缓存（SQLite）+ 指数退避 + 恢复后按序补传 + 重连计数
  D. 云端“已处理但响应丢失”时同 msg_id 重试，云端按 msg_id 去重
  E. 进程被终止后队列持久化，云端恢复后补传
  F. 非队列接口（/api/cameras）直通、非法请求拒绝、/health 字段

用法：
  python3 tests/e2e_gateway_test.py
  SIMULATOR_PATH=/path/to/computer_simulator.py python3 tests/e2e_gateway_test.py
"""
from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

KIT_DIR = Path(__file__).resolve().parent.parent
GATEWAY_PY = KIT_DIR / "gateway" / "gateway.py"
MOCK_CLOUD_PY = KIT_DIR / "tests" / "mock_cloud.py"

DEFAULT_SIM_CANDIDATES = [
    os.environ.get("SIMULATOR_PATH", ""),
    str(KIT_DIR.parents[1] / "simulator" / "computer_simulator.py"),
    str(KIT_DIR.parent / "micro-farm-fvix8ued" / "simulator" / "computer_simulator.py"),
    "/workspace/micro-farm-fvix8ued/simulator/computer_simulator.py",
]

RESULTS: list[tuple[bool, str]] = []


def check(cond: bool, desc: str, detail: str = "") -> None:
    RESULTS.append((bool(cond), desc))
    mark = "PASS" if cond else "FAIL"
    print(f"  [{mark}] {desc}" + (f"  ({detail})" if detail and not cond else ""))


def step(title: str) -> None:
    print(f"\n== {title}")


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def http_json(url: str, method: str = "GET", payload=None, headers: dict | None = None,
              timeout: float = 5.0) -> tuple[int, dict | None]:
    data = None
    hdrs = {"Accept": "application/json"}
    if headers:
        hdrs.update(headers)
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            try:
                return resp.status, json.loads(raw)
            except ValueError:
                return resp.status, {"_raw": raw}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, {"_raw": raw}


def wait_until(predicate, timeout: float = 10.0, interval: float = 0.1, desc: str = ""):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            last = predicate()
            if last:
                return last
        except Exception as exc:  # 服务尚未就绪
            last = exc
        time.sleep(interval)
    return last if isinstance(last, dict) else None


def wait_http(url: str, timeout: float = 8.0) -> None:
    def probe():
        try:
            with urllib.request.urlopen(url, timeout=1) as resp:
                return resp.status == 200
        except Exception:
            return False
    if not wait_until(probe, timeout=timeout, interval=0.15, desc=url):
        raise RuntimeError(f"服务未就绪: {url}")


def start_proc(args: list[str], log_path: Path, cwd: Path | None = None) -> subprocess.Popen:
    log_file = open(log_path, "wb")
    proc = subprocess.Popen(args, cwd=str(cwd) if cwd else None, stdout=log_file,
                            stderr=subprocess.STDOUT, start_new_session=True)
    proc._log_file = log_file  # type: ignore[attr-defined]
    return proc


def stop_proc(proc: subprocess.Popen | None) -> None:
    if proc is None:
        return
    if proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=4)
        except Exception:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except Exception:
                proc.kill()
            try:
                proc.wait(timeout=2)
            except Exception:
                pass
    try:
        proc._log_file.close()  # type: ignore[attr-defined]
    except Exception:
        pass


def find_simulator() -> str | None:
    for cand in DEFAULT_SIM_CANDIDATES:
        if cand and os.path.isfile(cand):
            return cand
    return None


def main() -> int:
    work = Path(tempfile.mkdtemp(prefix="edgekit-gw-test-"))
    cloud_port = free_port()
    gateway_port = free_port()
    cloud_url = f"http://127.0.0.1:{cloud_port}"
    gateway_url = f"http://127.0.0.1:{gateway_port}"
    db_path = work / "queue.db"

    cloud_proc: subprocess.Popen | None = None
    gateway_proc: subprocess.Popen | None = None

    def start_cloud() -> subprocess.Popen:
        proc = start_proc([sys.executable, str(MOCK_CLOUD_PY), "--listen", str(cloud_port)],
                          work / "mock_cloud.log")
        wait_http(f"{cloud_url}/__admin/state")
        return proc

    def start_gateway() -> subprocess.Popen:
        env = dict(os.environ)
        env.update({
            "GATEWAY_LISTEN_HOST": "127.0.0.1",
            "GATEWAY_LISTEN_PORT": str(gateway_port),
            "GATEWAY_CLOUD_URL": cloud_url,
            "GATEWAY_DB_PATH": str(db_path),
            "GATEWAY_RETRY_BASE": "0.2",
            "GATEWAY_RETRY_MAX": "1.0",
            "GATEWAY_RETRY_JITTER": "0",
            "GATEWAY_CLOUD_TIMEOUT": "2",
            "GATEWAY_SEND_INTERVAL": "0.01",
        })
        log_file = open(work / "gateway.log", "ab")
        proc = subprocess.Popen([sys.executable, str(GATEWAY_PY), "--config",
                                 str(KIT_DIR / "gateway" / "config.yaml")],
                                cwd=str(KIT_DIR / "gateway"), stdout=log_file, stderr=subprocess.STDOUT,
                                env=env, start_new_session=True)
        proc._log_file = log_file  # type: ignore[attr-defined]
        wait_http(f"{gateway_url}/health")
        return proc

    def health() -> dict:
        status, data = http_json(f"{gateway_url}/health")
        assert status == 200 and data is not None
        return data

    def cloud_state() -> dict:
        status, data = http_json(f"{cloud_url}/__admin/state")
        assert status == 200 and data is not None
        return data

    def cloud_fail(mode: str, code: int | None = None, count: int | None = None) -> None:
        query = [f"mode={mode}"]
        if code is not None:
            query.append(f"code={code}")
        if count is not None:
            query.append(f"count={count}")
        status, _ = http_json(f"{cloud_url}/__admin/fail?" + "&".join(query), method="POST")
        assert status == 200

    def post_device(path: str, payload: dict, msg_id: str | None = None) -> tuple[int, dict | None]:
        headers = {"X-Msg-Id": msg_id} if msg_id else None
        return http_json(gateway_url + path, method="POST", payload=payload, headers=headers)

    def telemetry_payload(node: str, seq: int, value: float = 20.0, ts: str | None = None) -> dict:
        return {
            "node_sn": node, "farm_id": 1, "seq": seq,
            "measurements": [{
                "sensor_code": "S-01", "value": value,
                "ts": ts or time.strftime("%Y-%m-%d %H:%M:%S"), "quality": 0,
            }],
        }

    try:
        # ------------------------------------------------------------ A. 真实模拟器上报
        step("A. 真实 computer_simulator.py --once 经网关转发到模拟云端")
        cloud_proc = start_cloud()
        gateway_proc = start_gateway()
        h = health()
        check(h["online"] is True and h["queue"]["pending"] == 0, "网关初始在线、队列为空")
        check(h["retry"]["reconnect_count"] == 0, "初始重连次数为 0")

        simulator = find_simulator()
        if simulator:
            sim_proc = subprocess.run(
                [sys.executable, simulator, "--url", gateway_url, "--once", "--no-video", "--no-backfill"],
                cwd=str(Path(simulator).parent), capture_output=True, text=True, timeout=30,
                env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            )
            check(sim_proc.returncode == 0, "computer_simulator.py --once 正常退出",
                  detail=(sim_proc.stderr or sim_proc.stdout)[-300:])
            check("单轮上报结束" in (sim_proc.stdout or ""), "模拟器输出 --once 完成标记")
            drained = wait_until(
                lambda: (lambda st: st["received_count"] == 6 and health()["queue"]["pending"] == 0)(cloud_state()),
                timeout=8, interval=0.1)
            state = cloud_state()
            check(bool(drained), f"云端收到 6 条消息（实际 {state['received_count']}）",
                  detail=json.dumps(state["received"][:2], ensure_ascii=False)[:300])
            paths = [m["path"] for m in state["received"]]
            check(paths.count("/api/devices/heartbeat") == 3 and paths.count("/api/telemetry/batch") == 3,
                  "收到 3 条心跳 + 3 条批量遥测", detail=str(paths))
            nodes = sorted({m["node_sn"] for m in state["received"]})
            check(nodes == ["N-01", "N-02", "N-03"], "节点 N-01/N-02/N-03 全部到达", detail=str(nodes))
            tele = [m for m in state["received"] if m["path"] == "/api/telemetry/batch"]
            check(all(len(m.get("measurements") or []) > 0 for m in tele), "遥测 measurements 完整转发")
            check(all(m["msg_id"].startswith("gw:") for m in state["received"]), "网关自动生成 msg_id 并随 X-Msg-Id 送出")
            check(all(m["gateway_seq"] for m in state["received"]), "X-Gateway-Seq 随转发送出")
            h = health()
            check(h["queue"]["delivered"] == 6 and h["inbound"]["accepted"] == 6,
                  "网关 /health 统计一致（delivered=6 accepted=6）", detail=json.dumps(h))
        else:
            print("  [SKIP] 未找到 computer_simulator.py，跳过真实模拟器场景")

        # 直通与非法请求
        status, data = http_json(f"{gateway_url}/api/cameras")
        check(status == 200 and data and data.get("code") == 0, "非队列接口 /api/cameras 直通云端")
        status, data = http_json(f"{gateway_url}/api/telemetry/batch", method="POST",
                                 payload={"oops": 1})
        check(status == 400 and data and data.get("code") == 40002, "缺少 node_sn 返回 400")
        h = health()
        check(h["inbound"]["rejected"] >= 1, "非法请求计入 rejected")

        # ------------------------------------------------------------ B. 入站幂等
        step("B. 入站 X-Msg-Id 幂等去重")
        before = cloud_state()["received_count"]
        p = telemetry_payload("N-01", 700, 31.5, "2026-12-17 20:00:00")
        s1, d1 = post_device("/api/telemetry/batch", p, msg_id="dup-001")
        s2, d2 = post_device("/api/telemetry/batch", p, msg_id="dup-001")
        check(s1 == 200 and d1 and d1["code"] == 0 and d1["data"]["duplicate"] is False,
              "首次入队 duplicate=false")
        check(s2 == 200 and d2 and d2["code"] == 0 and d2["data"]["duplicate"] is True,
              "相同 X-Msg-Id 再次上报返回 duplicate=true")
        check(d1["data"]["queue_seq"] == d2["data"]["queue_seq"], "重复消息不新增队列条目")
        wait_until(lambda: health()["queue"]["pending"] == 0, timeout=5)
        after = cloud_state()["received_count"]
        check(after == before + 1, "云端只收到 1 条（未被重复入队）",
              detail=f"before={before} after={after}")
        h = health()
        check(h["inbound"]["duplicates"] == 1 and h["queue"]["delivered"] == h["inbound"]["accepted"],
              "幂等去重计数与送达一致", detail=json.dumps(h["inbound"]))

        # ------------------------------------------------------------ C. 断网缓存 + 退避 + 按序补传
        step("C. 云端 503：缓存、指数退避、恢复后按序补传、重连计数")
        cloud_fail("status", code=503)
        reconnect_before = health()["retry"]["reconnect_count"]
        seqs = [9001, 9002, 9003, 9004]
        for sq in seqs:
            status, data = post_device("/api/telemetry/batch",
                                       telemetry_payload("N-01", sq, 20 + sq % 10, f"2026-12-17 20:10:0{sq % 10}"))
            assert status == 200 and data and data["code"] == 0
        time.sleep(0.3)
        h = health()
        check(h["online"] is False and h["queue"]["pending"] == 4,
              "云端 503 时本地积压 4 条", detail=json.dumps(h["queue"]))
        check(h["queue"]["oldest_pending_age_sec"] >= 0 and h["queue"]["head_pending_seq"] is not None,
              "状态暴露积压时长与队首 seq")
        check("503" in (h["last_error"] or ""), "last_error 记录 HTTP 503", detail=str(h["last_error"]))

        # 等待队首至少尝试 4 次，检查退避间隔 ~0.2, 0.4, 0.8
        def head_attempts() -> int:
            st = cloud_state()
            return sum(1 for a in st["attempts"]
                       if a["path"] == "/api/telemetry/batch" and a.get("seq") == 9001
                       and a.get("node_sn") == "N-01")
        wait_until(lambda: head_attempts() >= 4, timeout=8, interval=0.05)
        attempts = [a for a in cloud_state()["attempts"]
                    if a["path"] == "/api/telemetry/batch" and a.get("seq") == 9001
                    and a.get("node_sn") == "N-01"]
        gaps = [round(attempts[i + 1]["time"] - attempts[i]["time"], 2) for i in range(min(3, len(attempts) - 1))]
        check(len(attempts) >= 4, f"队首消息持续重试（已尝试 {len(attempts)} 次）", detail=str(gaps))
        backoff_ok = len(gaps) == 3 and 0.12 <= gaps[0] <= 0.35 and 0.28 <= gaps[1] <= 0.6 and gaps[2] > gaps[1] * 1.4
        check(backoff_ok, "重试间隔按指数退避增长（约 0.2/0.4/0.8 秒）", detail=str(gaps))
        h = health()
        check(h["retry"]["connect_failures"] >= 3 and h["retry"]["consecutive_failures"] >= 3,
              "累计失败尝试与连续失败计数增长", detail=json.dumps(h["retry"]))
        # 队首阻塞：后续 9002~9004 尚不应被发送
        later_sent = [a for a in cloud_state()["attempts"]
                      if a["path"] == "/api/telemetry/batch" and a.get("seq") in (9002, 9003, 9004)
                      and a.get("node_sn") == "N-01"]
        check(not later_sent, "断网期间严格队首阻塞，不越序发送后续消息")

        cloud_fail("ok")
        drained = wait_until(lambda: health()["queue"]["pending"] == 0, timeout=10, interval=0.1)
        check(bool(drained), "云端恢复后积压清零")
        received = [m for m in cloud_state()["received"]
                    if m["path"] == "/api/telemetry/batch" and m.get("seq") in seqs and m.get("node_sn") == "N-01"]
        check([m["seq"] for m in received] == seqs,
              "恢复后按 seq 顺序补传（9001→9002→9003→9004）",
              detail=str([m["seq"] for m in received]))
        gw_seqs = [int(m["gateway_seq"]) for m in received]
        check(gw_seqs == sorted(gw_seqs), "网关队列序号递增", detail=str(gw_seqs))
        h = health()
        check(h["online"] is True and h["retry"]["reconnect_count"] == reconnect_before + 1,
              "恢复后在线且重连次数 +1", detail=json.dumps(h["retry"]))
        check(h["retry"]["consecutive_failures"] == 0 and h["last_error"] is None,
              "恢复后连续失败清零、last_error 清空")

        # ------------------------------------------------------------ D. 响应丢失重试幂等
        step("D. 云端已处理但响应丢失：同 msg_id 重试 + 云端按 msg_id 去重")
        reconnect_before = health()["retry"]["reconnect_count"]
        cloud_fail("drop_ack", count=1)
        p = telemetry_payload("N-02", 800, 44.4, "2026-12-17 20:20:00")
        s, d = post_device("/api/telemetry/batch", p, msg_id="idem-retry-1")
        check(s == 200 and d and d["data"]["msg_id"] == "client:idem-retry-1", "客户端 msg_id 被网关沿用并加前缀")
        wait_until(lambda: health()["queue"]["pending"] == 0, timeout=8, interval=0.05)
        st = cloud_state()
        attempts = [a for a in st["attempts"] if a["msg_id"] == "client:idem-retry-1"]
        check(len(attempts) >= 2, f"失败后使用同一 msg_id 重试（共 {len(attempts)} 次尝试）")
        check(len({a["msg_id"] for a in attempts}) == 1, "多次尝试 msg_id 不变")
        records = [m for m in st["received"] if m["msg_id"] == "client:idem-retry-1"]
        check(len(records) == 1, f"云端按 msg_id 去重后仅 1 条有效记录（实际 {len(records)}）")
        check(st["duplicates"] >= 1 and records and records[0]["acked"] is True,
              "模拟云端识别重复 msg_id 并补发成功确认")
        h = health()
        check(h["retry"]["reconnect_count"] == reconnect_before + 1,
              "响应丢失重试成功后重连次数 +1")

        # ------------------------------------------------------------ E. 进程重启持久化 + 真断网
        step("E. 云端进程停止（连接拒绝）+ 网关重启后 SQLite 持久化补传")
        stop_proc(cloud_proc)
        cloud_proc = None
        time.sleep(0.3)
        for sq in (9101, 9102):
            status, data = post_device("/api/telemetry/batch",
                                       telemetry_payload("N-03", sq, 66.0, f"2026-12-17 20:30:0{sq % 10}"))
            assert status == 200 and data and data["code"] == 0
        def offline_failure():
            current = health()
            if (current["online"] is False and current["queue"]["pending"] == 2
                    and current["queue"]["head_attempts"] >= 1):
                return current
            return None

        # 云端 HTTP 超时为 2 秒；Windows 进程停止后不能只等待固定 1 秒。
        h = wait_until(offline_failure, timeout=8, interval=0.1) or health()
        check(h["online"] is False and h["queue"]["pending"] == 2,
              "云端进程停止时本地缓存 2 条", detail=json.dumps(h["queue"]))
        check("network error" in (h["last_error"] or ""), "last_error 记录网络错误", detail=str(h["last_error"]))
        check(h["queue"]["head_attempts"] >= 1, "已尝试连接但失败")

        # 停掉网关（模拟 VM 断电/重启），队列应保留在 SQLite
        stop_proc(gateway_proc)
        gateway_proc = start_gateway()

        def persisted_offline():
            current = health()
            if current["queue"]["pending"] == 2 and current["online"] is False:
                return current
            return None

        h2 = wait_until(persisted_offline, timeout=8, interval=0.1) or health()
        check(h2["queue"]["pending"] == 2 and h2["online"] is False,
              "网关重启后未送达队列仍在（pending=2）", detail=json.dumps(h2["queue"]))
        check(h2["retry"]["connect_failures"] >= h["retry"]["connect_failures"],
              "失败/重连统计持久化")

        cloud_proc = start_cloud()
        drained = wait_until(lambda: health()["queue"]["pending"] == 0, timeout=10, interval=0.1)
        check(bool(drained), "云端恢复后网关重启实例完成补传")
        st = cloud_state()
        received = [m for m in st["received"]
                    if m["path"] == "/api/telemetry/batch" and m.get("seq") in (9101, 9102)
                    and m.get("node_sn") == "N-03"]
        check([m["seq"] for m in received] == [9101, 9102], "重启后按序补传 9101→9102",
              detail=str([m["seq"] for m in received]))
        h3 = health()
        check(h3["online"] is True and h3["retry"]["reconnect_count"] >= 2,
              "重连计数保留并继续累计", detail=json.dumps(h3["retry"]))
        check(h3["status"] == "ok", "全部送达后 /health status=ok")

        # 状态页与 /api/queue
        with urllib.request.urlopen(f"{gateway_url}/", timeout=3) as resp:
            page_status = resp.status
            html = resp.read().decode("utf-8", "replace")
        check(page_status == 200 and "micro-farm 边缘网关" in html and "/health" in html,
              "状态页 / 可访问并包含关键元素")
        status, q = http_json(f"{gateway_url}/api/queue?limit=5")
        check(status == 200 and q and len(q.get("data") or []) == 5 and "health" in q,
              "/api/queue 返回最近消息与汇总")

    finally:
        stop_proc(gateway_proc)
        stop_proc(cloud_proc)

    failed = [desc for ok, desc in RESULTS if not ok]
    print("\n" + "=" * 60)
    print(f"GATEWAY E2E: {len(RESULTS) - len(failed)}/{len(RESULTS)} PASS")
    if failed:
        print("FAILED:")
        for item in failed:
            print("  -", item)
        print(f"日志与临时文件保留在：{work}")
        return 1
    print(f"临时目录：{work}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
