# -*- coding: utf-8 -*-
"""传输层适配器：统一 send/get 接口，内置 HTTP 与 MQTT 两种实现。"""
from __future__ import annotations

import json
import os
import socket
import struct
import urllib.error
import urllib.request
from dataclasses import dataclass, field


@dataclass
class TransportResult:
    ok: bool
    status: int = 0
    body: dict = field(default_factory=dict)
    error: str = ""


class TransportAdapter:
    """传输层抽象接口。自定义适配器继承本类并注册到 TRANSPORTS 即可。"""
    name = "base"

    def send(self, path: str, payload: dict) -> TransportResult:
        raise NotImplementedError

    def get(self, path: str) -> TransportResult:
        raise NotImplementedError

    def close(self) -> None:
        return None


MAX_HTTP_RESPONSE_BYTES = 5 * 1024 * 1024


class HttpTransport(TransportAdapter):
    name = "http"

    def __init__(self, base_url: str, timeout: float = 8.0, token: str = ""):
        self.base_url = base_url.rstrip("/")
        self.timeout = max(0.1, float(timeout))
        self.token = str(token or os.environ.get("DEVICE_API_TOKEN", "") or "").strip()

    def _headers(self, extra: dict | None = None) -> dict:
        headers = {"User-Agent": "MicroFarmSim/2.0"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if extra:
            headers.update(extra)
        return headers

    @staticmethod
    def _parse_response(raw: bytes):
        text = raw.decode("utf-8", "replace")
        try:
            parsed = json.loads(text) if text else {}
        except ValueError:
            parsed = {}
        return parsed if isinstance(parsed, dict) else {}

    def send(self, path: str, payload: dict) -> TransportResult:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            self.base_url + path, data=data, method="POST",
            headers=self._headers({"Content-Type": "application/json"}))
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read(MAX_HTTP_RESPONSE_BYTES + 1)
                if len(raw) > MAX_HTTP_RESPONSE_BYTES:
                    return TransportResult(False, resp.status, {}, "平台响应过大")
                parsed = self._parse_response(raw)
                if parsed.get("code", 0) != 0:
                    return TransportResult(False, resp.status, parsed, parsed.get("message", "业务错误"))
                return TransportResult(True, resp.status, parsed)
        except urllib.error.HTTPError as exc:
            try:
                parsed = self._parse_response(exc.read(MAX_HTTP_RESPONSE_BYTES))
            except Exception:
                parsed = {}
            return TransportResult(False, exc.code, parsed,
                                   f"HTTP {exc.code}: {parsed.get('message', '')}".strip())
        except Exception as exc:
            return TransportResult(False, 0, {}, f"连接平台失败（{exc.__class__.__name__}）")

    def get(self, path: str) -> TransportResult:
        req = urllib.request.Request(self.base_url + path, headers=self._headers())
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read(MAX_HTTP_RESPONSE_BYTES + 1)
                if len(raw) > MAX_HTTP_RESPONSE_BYTES:
                    return TransportResult(False, resp.status, {}, "平台响应过大")
                parsed = self._parse_response(raw)
                if parsed.get("code", 0) != 0:
                    return TransportResult(False, resp.status, parsed, parsed.get("message", "业务错误"))
                return TransportResult(True, resp.status, parsed)
        except urllib.error.HTTPError as exc:
            try:
                parsed = self._parse_response(exc.read(MAX_HTTP_RESPONSE_BYTES))
            except Exception:
                parsed = {}
            return TransportResult(False, exc.code, parsed,
                                   f"HTTP {exc.code}: {parsed.get('message', '')}".strip())
        except Exception as exc:
            return TransportResult(False, 0, {}, f"连接平台失败（{exc.__class__.__name__}）")


def _mqtt_remaining_length(length: int) -> bytes:
    out = bytearray()
    while True:
        byte = length % 128
        length //= 128
        if length > 0:
            byte |= 0x80
        out.append(byte)
        if length == 0:
            break
    return bytes(out)


def _mqtt_string(text: str) -> bytes:
    raw = text.encode("utf-8")
    return struct.pack("!H", len(raw)) + raw


class MqttTransport(TransportAdapter):
    """最小 MQTT 3.1.1 QoS0 发布适配器（纯标准库，便于离线测试）。

    - ``send(path, payload)`` 发布 JSON 到 ``<topic_prefix>/<path>``；
    - ``get`` 无同步语义（MQTT 指令应通过订阅回调接收），返回明确错误。
    真实项目可替换为 paho-mqtt 或 aiomqtt 实现，只需保持同一接口。
    """
    name = "mqtt"

    def __init__(self, host: str = "127.0.0.1", port: int = 1883,
                 topic_prefix: str = "microfarm", timeout: float = 5.0,
                 client_id: str = "microfarm-sim"):
        self.host = host
        self.port = int(port)
        self.topic_prefix = topic_prefix.strip("/")
        self.timeout = float(timeout)
        self.client_id = client_id

    def _topic(self, path: str) -> str:
        clean = str(path or "").strip("/").replace("/", ".")
        return f"{self.topic_prefix}/{clean}" if self.topic_prefix else clean

    def send(self, path: str, payload: dict) -> TransportResult:
        topic = self._topic(path)
        body = json.dumps({"path": path, "payload": payload}, ensure_ascii=False).encode("utf-8")
        try:
            with socket.create_connection((self.host, self.port), timeout=self.timeout) as sock:
                sock.settimeout(self.timeout)
                client = _mqtt_string(f"{self.client_id}-{id(payload) % 100000}")
                connect_var = _mqtt_string("MQTT") + bytes([4, 0x02]) + struct.pack("!H", 60)
                connect_body = connect_var + client
                sock.sendall(bytes([0x10]) + _mqtt_remaining_length(len(connect_body)) + connect_body)
                connack = b""
                while len(connack) < 4:
                    piece = sock.recv(4 - len(connack))
                    if not piece:
                        break
                    connack += piece
                if len(connack) < 4 or connack[0] != 0x20 or connack[3] != 0:
                    return TransportResult(False, 0, {}, "MQTT CONNACK 失败")
                if len(topic.encode("utf-8")) > 65535:
                    return TransportResult(False, 0, {}, "MQTT topic 过长")
                pub_body = _mqtt_string(topic) + body
                sock.sendall(bytes([0x30]) + _mqtt_remaining_length(len(pub_body)) + pub_body)
                sock.sendall(bytes([0xE0, 0x00]))
            return TransportResult(True, 0, {"topic": topic, "bytes": len(body)})
        except Exception as exc:
            return TransportResult(False, 0, {}, f"MQTT 发送失败：{exc}")

    def get(self, path: str) -> TransportResult:
        return TransportResult(False, 0, {}, "MQTT 适配器不支持同步 GET，指令应通过订阅下发")


TRANSPORTS = {
    "http": HttpTransport,
    "mqtt": MqttTransport,
}


def create_transport(config: dict, base_url: str | None = None) -> TransportAdapter:
    tcfg = dict(config.get("transport") or {})
    kind = str(tcfg.get("type", "http")).lower()
    timeout = float(tcfg.get("timeout", 8))
    cls = TRANSPORTS.get(kind)
    if cls is None:
        raise ValueError(f"不支持的传输类型：{kind}；可选 {', '.join(TRANSPORTS)}")
    if kind == "http":
        return HttpTransport(base_url or f"http://127.0.0.1:5001", timeout,
                             token=str(tcfg.get("token") or ""))
    if kind == "mqtt":
        mcfg = tcfg.get("mqtt") or {}
        return MqttTransport(
            host=mcfg.get("host", "127.0.0.1"),
            port=mcfg.get("port", 1883),
            topic_prefix=mcfg.get("topic_prefix", "microfarm"),
            timeout=timeout,
            client_id=mcfg.get("client_id", "microfarm-sim"),
        )
    return cls()
