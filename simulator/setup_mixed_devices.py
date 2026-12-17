# -*- coding: utf-8 -*-
"""把混合协议示例配置中的节点幂等注册到后端（供真实后端联调使用）。

用法：
    python simulator/setup_mixed_devices.py --url http://127.0.0.1:5001
"""
from __future__ import annotations

import argparse
import http.cookiejar
import json
import urllib.error
import urllib.request

from sim_config import load_config
import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _post_json(opener, url: str, payload: dict):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with opener.open(req, timeout=8) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        try:
            body = json.loads(exc.read().decode("utf-8") or "{}")
        except Exception:
            body = {}
        return exc.code, body


def main() -> None:
    parser = argparse.ArgumentParser(description="注册混合协议示例节点到微农云智后端")
    parser.add_argument("--url", default="http://127.0.0.1:5001")
    parser.add_argument("--config", default=os.path.join(BASE_DIR, "config_mixed.yaml"))
    parser.add_argument("--username", default="admin")
    parser.add_argument("--password", default="admin123")
    parser.add_argument("--gateway-id", type=int, default=1)
    args = parser.parse_args()

    base = args.url.rstrip("/")
    cfg = load_config(args.config)
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    status, body = _post_json(opener, base + "/api/auth/login",
                              {"username": args.username, "password": args.password})
    if status != 200 or body.get("code") != 0:
        raise SystemExit(f"登录失败：HTTP {status} {body}")

    created = 0
    existed = 0
    for node in cfg["nodes"]:
        link_type = (node.get("link") or {}).get("type", "wifi-http")
        payload = {
            "node_sn": node["sn"],
            "node_type": link_type,
            "location": node.get("name", ""),
            "battery": node.get("battery"),
            "rssi": node.get("rssi"),
            "gateway_id": args.gateway_id,
        }
        status, body = _post_json(opener, base + "/api/devices", payload)
        if status == 200 and body.get("code") == 0:
            created += 1
            print(f"[新增] {node['sn']} ({link_type})")
        elif status == 409 or body.get("code") == 40901:
            existed += 1
            print(f"[已存在] {node['sn']} ({link_type})")
        else:
            print(f"[失败] {node['sn']}: HTTP {status} {body.get('message', body)}")
    print(f"完成：新增 {created} 个节点，已存在 {existed} 个节点，共 {len(cfg['nodes'])} 个")


if __name__ == "__main__":
    main()
