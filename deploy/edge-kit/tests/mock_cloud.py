#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本地模拟云端（与 micro-farm app.py 设备接口同形状），用于验证边缘网关。

实现的接口：
  POST /api/devices/heartbeat   -> {"code":0,"message":"ok","data":{"node_sn":...}}
  POST /api/telemetry/batch     -> {"code":0,"message":"ok","data":{"inserted":n,"skipped":0,"seq":...}}
  GET  /api/cameras             -> {"code":0,"message":"ok","data":[]}   (验证直通)
管理接口（仅测试用）：
  GET  /__admin/state               查看收到的消息、去重统计
  POST /__admin/reset               清空状态
  POST /__admin/fail?mode=status&code=503   让设备接口返回指定 HTTP 状态码
  POST /__admin/fail?mode=ok        恢复正常
  POST /__admin/fail?mode=drop_ack&count=1  前 N 次“已处理但返回 500”，用于验证 msg_id 幂等
  POST /__admin/fail?mode=biz&code=40401    返回 HTTP 200 但 code != 0（云端业务拒绝）
"""
from __future__ import annotations

import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

LOCK = threading.Lock()
STATE = {
    "received": [],          # 已成功处理的消息
    "attempts": [],          # 所有设备接口请求尝试（含失败）
    "duplicates": 0,         # 同一 X-Msg-Id 重复到达并去重
    "fail_mode": "ok",       # ok / status / drop_ack / biz
    "fail_code": 500,
    "drop_ack_left": 0,
    "biz_code": 40401,
    "seen_msg_ids": [],
}


def _next_fail_mode() -> tuple[int, dict | None]:
    """返回本次设备接口应返回的 (http_status, body_override)。"""
    mode = STATE["fail_mode"]
    if mode == "status":
        return int(STATE["fail_code"]), {"code": 50000, "message": "mock cloud failure"}
    if mode == "biz":
        return 200, {"code": int(STATE["biz_code"]), "message": "node not registered"}
    return 200, None


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        return

    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            parsed = json.loads(raw.decode("utf-8"))
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}

    # ---- 设备接口 ----
    def do_POST(self):
        parsed_url = urlparse(self.path)
        path = parsed_url.path
        qs = parse_qs(parsed_url.query)

        if path == "/__admin/reset":
            with LOCK:
                STATE.update({"received": [], "attempts": [], "duplicates": 0,
                              "fail_mode": "ok", "fail_code": 500, "drop_ack_left": 0,
                              "seen_msg_ids": []})
            self._json(200, {"ok": True})
            return
        if path == "/__admin/fail":
            mode = (qs.get("mode") or ["ok"])[0]
            with LOCK:
                STATE["fail_mode"] = mode
                if "code" in qs:
                    STATE["fail_code"] = int(qs["code"][0])
                if "count" in qs:
                    STATE["drop_ack_left"] = int(qs["count"][0])
            self._json(200, {"ok": True, "fail_mode": STATE["fail_mode"]})
            return

        if path not in ("/api/devices/heartbeat", "/api/telemetry/batch"):
            self._json(404, {"code": 404, "message": "Not Found"})
            return

        body = self._read_json()
        msg_id = self.headers.get("X-Msg-Id") or ""
        gw_seq = self.headers.get("X-Gateway-Seq")
        now = time.time()

        with LOCK:
            STATE["attempts"].append({
                "time": now, "path": path, "msg_id": msg_id, "gateway_seq": gw_seq,
                "node_sn": body.get("node_sn"), "seq": body.get("seq"),
            })

            # 业务拒绝模式：不记录，返回 HTTP 200 + 非 0 code
            if STATE["fail_mode"] == "biz":
                self._json(200, {"code": int(STATE["biz_code"]), "message": "node not registered", "data": None})
                return

            # 状态码失败模式
            if STATE["fail_mode"] == "status":
                self._json(int(STATE["fail_code"]), {"code": 50000, "message": "mock cloud failure"})
                return

            # drop_ack：已处理但响应丢失（返回 500），由网关同 msg_id 重试验证幂等
            if STATE["fail_mode"] == "drop_ack" and STATE["drop_ack_left"] > 0:
                STATE["drop_ack_left"] -= 1
                already = msg_id and msg_id in STATE["seen_msg_ids"]
                if not already:
                    if msg_id:
                        STATE["seen_msg_ids"].append(msg_id)
                    STATE["received"].append({
                        "time": now, "path": path, "msg_id": msg_id, "gateway_seq": gw_seq,
                        "node_sn": body.get("node_sn"), "seq": body.get("seq"),
                        "measurements": body.get("measurements"), "acked": False,
                    })
                self._json(500, {"code": 50000, "message": "processed but ack lost"})
                return

            # 正常幂等处理：X-Msg-Id 重复则不再入库，直接返回成功
            if msg_id and msg_id in STATE["seen_msg_ids"]:
                STATE["duplicates"] += 1
                for rec in STATE["received"]:
                    if rec["msg_id"] == msg_id and not rec["acked"]:
                        rec["acked"] = True
                        rec["acked_at"] = now
            else:
                if msg_id:
                    STATE["seen_msg_ids"].append(msg_id)
                STATE["received"].append({
                    "time": now, "path": path, "msg_id": msg_id, "gateway_seq": gw_seq,
                    "node_sn": body.get("node_sn"), "seq": body.get("seq"),
                    "measurements": body.get("measurements"), "acked": True,
                })

        if path == "/api/devices/heartbeat":
            self._json(200, {"code": 0, "message": "ok",
                             "data": {"node_sn": body.get("node_sn"), "server_time": "mock"}})
        else:
            count = len(body.get("measurements") or [])
            self._json(200, {"code": 0, "message": "ok",
                             "data": {"inserted": count, "skipped": 0, "seq": body.get("seq")}})

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/api/cameras":
            self._json(200, {"code": 0, "message": "ok",
                             "data": [{"camera_id": 1, "name": "mock-cam"}]})
            return
        if path == "/__admin/state":
            with LOCK:
                snapshot = {
                    "received_count": len(STATE["received"]),
                    "duplicates": STATE["duplicates"],
                    "received": list(STATE["received"]),
                    "attempts": list(STATE["attempts"]),
                    "fail_mode": STATE["fail_mode"],
                }
            self._json(200, snapshot)
            return
        self._json(404, {"code": 404, "message": "Not Found"})


def main() -> None:
    parser = argparse.ArgumentParser(description="Mock micro-farm cloud for gateway tests")
    parser.add_argument("--listen", type=int, default=5001)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()
    ThreadingHTTPServer.allow_reuse_address = True
    server = ThreadingHTTPServer((args.host, args.listen), Handler)
    server.daemon_threads = True
    print(f"[mock_cloud] http://{args.host}:{args.listen}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
