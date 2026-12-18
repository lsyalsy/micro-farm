# -*- coding: utf-8 -*-
"""微农园模拟器 · 本地一键自检。

只读检查本机运行环境与服务状态，不修改任何配置、不发送模拟数据：
  1. Python 版本与依赖
  2. 模拟器配置加载
  3. 面板/视频端口占用
  4. 后端平台连通（/healthz）
  5. 本地摄像头服务连通（/health）
  6. 边缘网关连通（/health）
  7. 各协议适配器（wifi-http / lora / zigbee / rs485）最小收发

用法：
    python simulator/preflight.py
    python simulator/preflight.py --config simulator/config_mixed.yaml --url http://127.0.0.1:5001
    python simulator/computer_simulator.py --self-test
"""
from __future__ import annotations

import argparse
import importlib
import json
import os
import random
import socket
import sys
import urllib.error
import urllib.request
from pathlib import Path

SIM_DIR = Path(__file__).resolve().parent
if str(SIM_DIR) not in sys.path:
    sys.path.insert(0, str(SIM_DIR))

DEFAULT_CONFIG = SIM_DIR / "config.yaml"


def _ensure_stdout_utf8() -> None:
    """Windows 控制台编码不一致时避免中文/符号抛 UnicodeEncodeError。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass


def _http_get(url: str, timeout: float = 3.0, headers: dict | None = None) -> tuple[int, bytes]:
    req = urllib.request.Request(
        url, headers={"User-Agent": "MicroFarmPreflight/1.0", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return int(resp.status), resp.read(65536)


def _port_free(port: int) -> tuple[bool, str]:
    if not (1 <= int(port) <= 65535):
        return False, f"端口 {port} 不在 1~65535 范围内"
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", int(port)))
        return True, "空闲"
    except OSError as exc:
        return False, f"端口 {port} 已被占用或无法绑定（{exc}）"
    finally:
        try:
            sock.close()
        except OSError:
            pass


def _port_status(port: int, kind: str) -> tuple[bool, str]:
    """端口空闲视为 PASS；若被本模拟器面板/本地摄像头占用也视为正常。"""
    ok, detail = _port_free(port)
    if ok:
        return True, "空闲"
    try:
        if kind == "panel":
            status, body = _http_get(f"http://127.0.0.1:{int(port)}/api/faults", timeout=1.5)
            payload = json.loads(body.decode("utf-8", errors="replace"))
            if status == 200 and payload.get("ok") is True and isinstance(payload.get("data"), list):
                return True, "已被运行中的模拟器面板占用（正常）"
        elif kind == "video":
            status, body = _http_get(f"http://127.0.0.1:{int(port)}/health", timeout=1.5)
            if status == 200 and body.strip().lower().startswith(b"ok"):
                return True, "已被本地摄像头服务占用（正常）"
    except Exception:
        pass
    return False, f"端口 {port} 已被其他程序占用或无法绑定（{detail}）"


def _check_dependency(module_name: str) -> tuple[bool, str]:
    try:
        importlib.import_module(module_name)
    except Exception as exc:
        return False, f"缺少依赖 {module_name}（{exc.__class__.__name__}）"
    version = ""
    try:
        from importlib import metadata
        for dist in (module_name, "PyYAML" if module_name == "yaml" else "",
                     "opencv-python-headless" if module_name == "cv2" else ""):
            if not dist:
                continue
            try:
                version = metadata.version(dist)
                break
            except metadata.PackageNotFoundError:
                continue
    except Exception:
        version = ""
    return True, (f"{module_name} {version}" if version else module_name)


def _protocol_probe(link_type: str) -> tuple[bool, str]:
    """构造最小节点并完成一次「发送 -> 传输 -> 接收重组」闭环。"""
    from sim_links import (
        DeviceRegistry,
        LinkEvent,
        LoRaAdapter,
        LORA_MAX_PACKET_BYTES,
        RS485Adapter,
        WifiHttpAdapter,
        ZigBeeAdapter,
    )

    now = 0.0
    rng = random.Random(20261218)
    registry = DeviceRegistry()
    adapter = None
    try:
        if link_type == "wifi-http":
            node = {"sn": "PF-WIFI", "link": {"type": "wifi-http", "delay_ms": 0}}
            registry.register(node)
            adapter = WifiHttpAdapter(registry, rng, {"delay_ms": 0})
            adapter.add_node(node)
            event = LinkEvent(node_sn=node["sn"], ts="2026-12-18 08:00:00", seq=1,
                              msg_id="preflight-wifi-1", msg_type="telemetry",
                              payload={"measurements": [{"sensor_code": "S-01", "value": 23.5}]})
            items = adapter.send_event(node, event, now)
            if not items:
                return False, "未生成调度项"
            got = adapter.record_direct(items[0], float(items[0].get("due_at", now)))
            ok = got is not None and got.msg_id == event.msg_id
            return ok, ("直连事件送达" if ok else "直连事件未送达")

        if link_type == "lora":
            node = {"sn": "PF-LORA", "link": {"type": "lora", "loss_rate": 0.0,
                                              "min_delay_ms": 1, "max_delay_ms": 5,
                                              "max_packet_bytes": LORA_MAX_PACKET_BYTES,
                                              "max_retries": 0}}
            registry.register(node)
            adapter = LoRaAdapter(registry, rng, {
                "loss_rate": 0.0, "min_delay_ms": 1, "max_delay_ms": 5,
                "max_packet_bytes": LORA_MAX_PACKET_BYTES, "max_retries": 0,
            })
            adapter.add_node(node)
            event = LinkEvent(node_sn=node["sn"], ts="2026-12-18 08:00:00", seq=1,
                              msg_id="preflight-lora-1", msg_type="telemetry",
                              payload={"measurements": [
                                  {"sensor_code": "S-02", "value": 58.12},
                                  {"sensor_code": "S-03", "value": 6.61}]})
            items = adapter.send_event(node, event, now)
            if not items:
                return False, "未生成 LoRa 分片"
            max_len = max(len(item["bytes"]) for item in items)
            if max_len > LORA_MAX_PACKET_BYTES:
                return False, f"分片超过 {LORA_MAX_PACKET_BYTES} 字节上限（实际 {max_len}）"
            for item in items:
                adapter.transmit(item)
            got = adapter.poll(now + 1.0)
            ok = len(got) == 1 and got[0].msg_id == event.msg_id
            return ok, (f"{len(items)} 个分片重组送达（最大 {max_len} 字节）"
                        if ok else "UDP 分片未重组送达")

        if link_type == "zigbee":
            node = {"sn": "PF-ZB", "link": {"type": "zigbee", "carrier": "udp", "hops": 2,
                                            "min_delay_ms": 1, "max_delay_ms": 5,
                                            "reroute_probability": 0.0, "outage_probability": 0.0}}
            registry.register(node)
            adapter = ZigBeeAdapter(registry, rng, {
                "carrier": "udp", "hops": 2, "min_delay_ms": 1, "max_delay_ms": 5,
                "reroute_probability": 0.0, "outage_probability": 0.0,
            })
            adapter.add_node(node)
            event = LinkEvent(node_sn=node["sn"], ts="2026-12-18 08:00:00", seq=1,
                              msg_id="preflight-zb-1", msg_type="telemetry",
                              payload={"measurements": [{"sensor_code": "S-01", "value": 22.0}]})
            items = adapter.send_event(node, event, now)
            if not items:
                return False, "未生成 ZigBee 调度项"
            for item in items:
                adapter.transmit(item)
            got = adapter.poll(now + 1.0)
            ok = len(got) == 1 and got[0].msg_id == event.msg_id
            return ok, ("UDP 多跳帧送达" if ok else "UDP 多跳帧未送达")

        if link_type == "rs485":
            node = {"sn": "PF-RS485", "link": {"type": "rs485", "addr": 11, "baud": 9600,
                                               "min_delay_ms": 1, "max_delay_ms": 5,
                                               "corrupt_rate": 0.0}}
            registry.register(node)
            adapter = RS485Adapter(registry, rng, {
                "addr": 11, "baud": 9600, "min_delay_ms": 1, "max_delay_ms": 5,
                "corrupt_rate": 0.0,
            })
            adapter.add_node(node)
            event = LinkEvent(node_sn=node["sn"], ts="2026-12-18 08:00:00", seq=1,
                              msg_id="preflight-rs485-1", msg_type="telemetry",
                              payload={"measurements": [{"sensor_code": "S-03", "value": 6.6}]})
            items = adapter.send_event(node, event, now)
            if not items:
                return False, "未生成 RS485 帧"
            for item in items:
                adapter.transmit(item)
            got = adapter.poll(now + 1.0)
            ok = len(got) == 1 and got[0].msg_id == event.msg_id
            carrier = "PTY" if not adapter.fallback_reason else "内存串口降级"
            return ok, (f"CRC16 帧送达（载波：{carrier}）" if ok else "RS485 帧未送达")
    finally:
        if adapter is not None:
            try:
                adapter.close()
            except Exception:
                pass
    return False, f"未知协议：{link_type}"


def run_checks(args) -> tuple[int, int]:
    """执行全部检查，返回 (通过数, 失败数)。"""
    results: list[bool] = []

    def record(name: str, ok: bool, detail: str = "", hint: str = "") -> None:
        results.append(bool(ok))
        tag = "PASS" if ok else "FAIL"
        print(f"[{tag}] {name}" + (f"：{detail}" if detail else ""))
        if not ok and hint:
            print(f"       下一步：{hint}")

    def skip(name: str, reason: str) -> None:
        print(f"[SKIP] {name}：{reason}")

    print("=" * 60)
    print("微农园模拟器 · 本地一键自检")
    print("=" * 60)

    # 1. Python 与依赖
    py_version = ".".join(str(v) for v in sys.version_info[:3])
    py_ok = sys.version_info >= (3, 9)
    record("Python 版本", py_ok, py_version,
           "请使用 Python 3.9 及以上版本（推荐项目 Conda 环境 microfarm_env）")

    for module_name, label, hint in (
        ("yaml", "依赖 PyYAML", "执行 python -m pip install -r app/requirements.txt"),
        ("cv2", "依赖 OpenCV（本地视频解码）",
         "执行 python -m pip install opencv-python-headless"),
        ("flask", "依赖 Flask（本地后端）", "执行 python -m pip install -r app/requirements.txt"),
        ("aiohttp", "依赖 aiohttp（本地后端）", "执行 python -m pip install -r app/requirements.txt"),
    ):
        ok, detail = _check_dependency(module_name)
        record(label, ok, detail, hint)

    # 2. 配置加载
    config_path = Path(args.config) if args.config else DEFAULT_CONFIG
    if not config_path.is_absolute() and not config_path.exists():
        alt = SIM_DIR / config_path
        if alt.exists():
            config_path = alt
    config_ok = False
    config = None
    try:
        from sim_config import load_config
        config = load_config(config_path)
        node_count = len(config.get("nodes", []))
        sensor_count = sum(len(n.get("sensors", [])) for n in config.get("nodes", []))
        if node_count <= 0:
            raise ValueError("配置中没有任何节点（nodes 为空）")
        config_ok = True
        record("配置加载", True,
               f"{config_path}（角色 {config.get('role')}，{node_count} 个节点 / {sensor_count} 个传感器）")
    except Exception as exc:
        record("配置加载", False, str(exc),
               f"检查配置文件是否存在且 YAML 格式正确：{config_path}；"
               "可对比 simulator/config.yaml 或使用 --config 指定路径")
    _ = config_ok

    # 3. 端口占用
    for label, port, flag, kind in (
        ("面板端口", args.panel_port, "--panel-port", "panel"),
        ("视频端口", args.video_port, "--video-port", "video"),
    ):
        ok, detail = _port_status(port, kind)
        record(f"{label} {port}", ok, detail,
               f"先关闭占用 {port} 端口的其他程序（Windows 可用 netstat -ano | findstr :{port}，"
               f"Linux/macOS 可用 lsof -i :{port}），或启动时改用 {flag} 指定其他端口")

    # 4. 后端连通
    if args.skip_backend:
        skip("后端连通", "已指定 --skip-backend")
    else:
        base = (args.url or "http://127.0.0.1:5001").rstrip("/")
        try:
            status, body = _http_get(f"{base}/healthz", timeout=args.timeout)
            payload = {}
            try:
                payload = json.loads(body.decode("utf-8", errors="replace"))
            except Exception:
                payload = {}
            if status == 200 and payload.get("status") == "ok":
                record("后端连通", True, f"{base}/healthz 正常")
            else:
                record("后端连通", False,
                       f"{base}/healthz 返回 HTTP {status}（{payload.get('status', '未知')}）",
                       "确认后端数据库、上传目录与摄像头 broker 状态正常，或查看后端日志后重试")
        except urllib.error.HTTPError as exc:
            detail = f"{base}/healthz 返回 HTTP {exc.code}"
            try:
                data = json.loads(exc.read(65536).decode("utf-8", errors="replace"))
                if data.get("status"):
                    detail += f"（{data.get('status')}，database={data.get('database')}，"
                    detail += f"upload_dir={data.get('upload_dir')}，camera_broker={data.get('camera_broker')}）"
            except Exception:
                pass
            record("后端连通", False, detail,
                   "后端进程已启动但健康检查未通过，请查看后端日志并确认数据库/上传目录可写后重试")
        except Exception as exc:
            record("后端连通", False, f"无法连接 {base}/healthz（{exc.__class__.__name__}）",
                   f"先启动后端（例如 python app/app.py，默认端口 5001），"
                   f"或用 --url 指定实际后端地址；当前为 {base}")

    # 5. 摄像头服务连通
    if args.skip_camera:
        skip("摄像头服务", "已指定 --skip-camera")
    else:
        camera_url = (args.camera_url or f"http://127.0.0.1:{args.video_port}").rstrip("/")
        try:
            status, body = _http_get(f"{camera_url}/health", timeout=args.timeout)
            if status == 200 and body.strip().lower().startswith(b"ok"):
                record("摄像头服务", True, f"{camera_url}/health 正常")
            else:
                record("摄像头服务", False, f"{camera_url}/health 返回 HTTP {status}",
                       "检查本地视频服务日志或端口参数是否与启动时一致")
        except Exception as exc:
            record("摄像头服务", False,
                   f"无法连接 {camera_url}/health（{exc.__class__.__name__}）",
                   "先启动模拟器/本地视频服务（双击 simulator/1-启动模拟器与本地视频.bat，"
                   "或运行 python simulator/computer_simulator.py）；"
                   f"若视频服务在其他端口，请用 --video-port 或 --camera-url 指定")

    # 6. 网关连通
    if args.skip_gateway:
        skip("网关连通", "已指定 --skip-gateway")
    else:
        gw_url = (args.gateway_url or "http://127.0.0.1:8080").rstrip("/")
        headers = {}
        token = args.gateway_token or os.environ.get("GATEWAY_API_TOKEN") or ""
        if token:
            headers["X-Gateway-Token"] = token
        try:
            status, body = _http_get(f"{gw_url}/health", timeout=args.timeout, headers=headers)
            payload = json.loads(body.decode("utf-8", errors="replace"))
            if status == 200 and payload.get("service") == "micro-farm-edge-gateway":
                state = payload.get("status", "ok")
                pending = (payload.get("queue") or {}).get("pending")
                detail = f"{gw_url}/health 正常（status={state}"
                detail += f"，pending={pending}）" if pending is not None else "）"
                record("网关连通", True, detail)
            else:
                record("网关连通", False,
                       f"{gw_url}/health 返回异常（HTTP {status}）",
                       "确认该地址是 micro-farm 边缘网关，或用 --gateway-url 指定正确地址")
        except urllib.error.HTTPError as exc:
            if exc.code == 401:
                record("网关连通", False, f"{gw_url}/health 返回 HTTP 401（网关已开启鉴权）",
                       "使用与网关一致的 GATEWAY_API_TOKEN 环境变量或 --gateway-token 参数后重试")
            else:
                record("网关连通", False, f"{gw_url}/health 返回 HTTP {exc.code}",
                       "查看网关日志并确认服务状态正常后重试")
        except Exception as exc:
            record("网关连通", False,
                   f"无法连接 {gw_url}/health（{exc.__class__.__name__}）",
                   "先启动边缘网关（deploy/edge-kit 网关安装脚本或 "
                   "python deploy/edge-kit/gateway/gateway.py）；"
                   "若端口不同请用 --gateway-url 指定；不使用网关可加 --skip-gateway")

    # 7. 各协议适配器最小收发
    if args.skip_protocols:
        skip("协议适配器", "已指定 --skip-protocols")
    else:
        for link_type in ("wifi-http", "lora", "zigbee", "rs485"):
            try:
                ok, detail = _protocol_probe(link_type)
                record(f"协议适配器 [{link_type}]", ok, detail,
                       "检查 simulator/sim_links.py 与本地端口/PTY 权限；"
                       "Windows 上 RS485 会自动回退内存串口，如仍失败请提交自检输出")
            except Exception as exc:
                record(f"协议适配器 [{link_type}]", False,
                       f"{exc.__class__.__name__}: {exc}",
                       "检查 simulator/sim_links.py 依赖与系统权限（如 PTY/UDP 端口）")

    passed = sum(1 for ok in results if ok)
    failed = len(results) - passed
    print("-" * 60)
    print(f"自检结果：通过 {passed} 项，失败 {failed} 项")
    if failed:
        print("请按上方每个 [FAIL] 的“下一步”处理后，重新运行：python simulator/preflight.py")
    else:
        print("全部检查通过，可以直接启动模拟器：python simulator/computer_simulator.py")
    print("=" * 60)
    return passed, failed


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="微农园模拟器本地一键自检")
    parser.add_argument("--config", default=None,
                        help=f"YAML 配置文件路径（默认 {DEFAULT_CONFIG}）")
    parser.add_argument("--url", default="http://127.0.0.1:5001", help="后端平台地址")
    parser.add_argument("--panel-port", type=int, default=8300, help="模拟器面板端口")
    parser.add_argument("--video-port", type=int, default=8200, help="本地视频摄像头服务端口")
    parser.add_argument("--camera-url", default=None,
                        help="摄像头服务地址（默认 http://127.0.0.1:<video-port>）")
    parser.add_argument("--gateway-url", default="http://127.0.0.1:8080", help="边缘网关地址")
    parser.add_argument("--gateway-token", default=None,
                        help="网关开启鉴权时的访问令牌（也可用环境变量 GATEWAY_API_TOKEN）")
    parser.add_argument("--timeout", type=float, default=3.0, help="HTTP 探测超时秒数")
    parser.add_argument("--skip-backend", action="store_true", help="跳过后端连通检查")
    parser.add_argument("--skip-camera", action="store_true", help="跳过摄像头服务检查")
    parser.add_argument("--skip-gateway", action="store_true", help="跳过网关连通检查")
    parser.add_argument("--skip-protocols", action="store_true", help="跳过协议适配器检查")
    return parser


def run_cli(argv: list[str] | None = None) -> int:
    _ensure_stdout_utf8()
    args = build_arg_parser().parse_args(argv)
    _passed, failed = run_checks(args)
    return 1 if failed else 0


def main() -> None:
    sys.exit(run_cli())


if __name__ == "__main__":
    main()
