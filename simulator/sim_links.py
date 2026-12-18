# -*- coding: utf-8 -*-
"""多协议节点链路模拟与网关协议适配层。

支持节点通信方式：
- wifi-http：直连网关（默认，零延迟，保持旧行为）
- zigbee：UDP/TCP 模拟多跳、50–200ms 延迟、休眠集中上报、偶发重路由与短时断链
- lora：UDP 承载、单包 ≤51 字节分片重组、200ms–2s 延迟、5%–15% 丢包、可配 RSSI/SNR
- rs485：PTY 伪串口 + 帧头/长度/CRC16 自定义帧

所有链路最终汇聚为统一事件模型 LinkEvent，并进入网关幂等队列/断网补传/本地规则。
"""
from __future__ import annotations

import binascii
import copy
import json
import os
import random
import select
import socket
import struct
import threading
from collections import defaultdict
from dataclasses import dataclass, field

try:  # PTY/termios 仅 Unix 可用；Windows 仍可测试 UDP/TCP/LoRa 等链路。
    import pty
    import tty
except ImportError:  # pragma: no cover - Windows 分支
    pty = None
    tty = None

LORA_MAX_PACKET_BYTES = 51
LORA_HEADER_FMT = "!BBBBBBI"  # magic, version, node_idx, frag_idx, frag_total, attempt, msg_id
LORA_HEADER_SIZE = struct.calcsize(LORA_HEADER_FMT)
LORA_MAGIC = 0x4C

ZB_MAGIC = b"ZB1"
RS485_MAGIC = b"\xAA\x55"
RS485_HEADER_FMT = "!BBBH"  # addr, msg_type, msg_id, length
RS485_HEADER_SIZE = struct.calcsize(RS485_HEADER_FMT)
RS485_MAX_PAYLOAD = 4096
RS485_CRC_INIT = 0xFFFF
RS485_CRC_POLY = 0x1021
RS485_MAX_BUFFER_BYTES = (2 + RS485_HEADER_SIZE + RS485_MAX_PAYLOAD + 2) * 2
TCP_MAX_FRAME_BYTES = 1 * 1024 * 1024
TCP_MAX_BUFFER_BYTES = 2 * 1024 * 1024
LORA_MAX_REASSEMBLY_ENTRIES = 1024
LORA_MAX_REASSEMBLY_BYTES = 512 * 1024
LORA_MAX_PENDING = 2048
ZIGBEE_MAX_PENDING = 2048
RS485_MAX_PENDING = 2048
ZIGBEE_MAX_SLEEP_BUFFER = 500
LINKS_MAX_SCHEDULED = 20000
MAX_NOTICES = 500


# ---------------------------------------------------------------- 统一事件模型
@dataclass
class LinkEvent:
    node_sn: str
    ts: str
    seq: int
    msg_id: str
    msg_type: str
    payload: dict
    link_type: str = "wifi-http"
    link_quality: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "node_sn": self.node_sn,
            "ts": self.ts,
            "seq": self.seq,
            "msg_id": self.msg_id,
            "msg_type": self.msg_type,
            "payload": self.payload,
        }

    @classmethod
    def from_dict(cls, data: dict, link_type: str = "", link_quality: dict | None = None):
        return cls(
            node_sn=data.get("node_sn", ""),
            ts=data.get("ts", ""),
            seq=int(data.get("seq", 0) or 0),
            msg_id=data.get("msg_id", ""),
            msg_type=data.get("msg_type", "telemetry"),
            payload=data.get("payload") or {},
            link_type=link_type or data.get("link_type", ""),
            link_quality=link_quality or {},
        )


def compact_json(data) -> bytes:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


# ---------------------------------------------------------------- 设备注册表
class DeviceRegistry:
    """保存节点通信方式、地址映射、在线状态与最近链路质量。"""

    def __init__(self):
        self.lock = threading.RLock()
        self.nodes: dict[str, dict] = {}
        self._by_index: dict[int, str] = {}
        self._by_addr: dict[int, str] = {}
        self._next_index = 1

    def register(self, node: dict) -> dict:
        sn = node["sn"]
        link = node.get("link") or {"type": "wifi-http"}
        with self.lock:
            if sn in self.nodes:
                return self.nodes[sn]
            index = self._next_index
            self._next_index += 1
            addr = int(link.get("addr") or link.get("address") or node.get("addr") or index)
            entry = {
                "node_sn": sn,
                "name": node.get("name", sn),
                "link_type": link.get("type", "wifi-http"),
                "index": index,
                "address": addr,
                "online": True,
                "last_seen": None,
                "last_seq": None,
                "last_msg_id": None,
                "last_received_at": None,
                "received": 0,
                "duplicates": 0,
                "last_link_quality": {},
                "link_config": dict(link),
            }
            self.nodes[sn] = entry
            self._by_index[index] = sn
            self._by_addr.setdefault(addr, sn)
            return entry

    def get(self, sn: str) -> dict | None:
        with self.lock:
            return self.nodes.get(sn)

    def link_config(self, sn: str) -> dict:
        entry = self.get(sn)
        return dict(entry["link_config"]) if entry else {"type": "wifi-http"}

    def address(self, sn: str) -> int:
        entry = self.get(sn)
        return int(entry["address"]) if entry else 0

    def index_of(self, sn: str) -> int:
        entry = self.get(sn)
        return int(entry["index"]) if entry else 0

    def sn_by_index(self, index: int) -> str | None:
        with self.lock:
            return self._by_index.get(int(index))

    def sn_by_addr(self, addr: int) -> str | None:
        with self.lock:
            return self._by_addr.get(int(addr))

    def update_seen(self, event: LinkEvent, now: float) -> None:
        with self.lock:
            entry = self.nodes.get(event.node_sn)
            if not entry:
                return
            entry["online"] = True
            entry["last_seen"] = event.ts
            entry["last_seq"] = event.seq
            entry["last_msg_id"] = event.msg_id
            entry["last_received_at"] = round(float(now), 3)
            entry["received"] += 1
            entry["last_link_quality"] = dict(event.link_quality)

    def bump_duplicate(self, node_sn: str) -> None:
        with self.lock:
            entry = self.nodes.get(node_sn)
            if entry:
                entry["duplicates"] += 1

    def snapshot(self) -> list[dict]:
        with self.lock:
            return [copy.deepcopy(v) for v in self.nodes.values()]


# ---------------------------------------------------------------- 载波抽象与实现
class BaseCarrier:
    name = "base"

    def send(self, data: bytes) -> None:
        raise NotImplementedError

    def poll(self) -> list[bytes]:
        return []

    def info(self) -> dict:
        return {"type": self.name}

    def close(self) -> None:
        return None


class MemoryCarrier(BaseCarrier):
    name = "memory"

    def __init__(self):
        self.packets: list[bytes] = []
        self.sent_datagrams = 0
        self.sent_bytes_max = 0
        self.recv_datagrams = 0

    def send(self, data: bytes) -> None:
        data = bytes(data)
        self.packets.append(data)
        self.sent_datagrams += 1
        self.sent_bytes_max = max(self.sent_bytes_max, len(data))

    def poll(self) -> list[bytes]:
        packets, self.packets = self.packets, []
        self.recv_datagrams += len(packets)
        return packets

    def info(self) -> dict:
        return {"type": self.name, "sent_datagrams": self.sent_datagrams,
                "sent_bytes_max": self.sent_bytes_max, "recv_datagrams": self.recv_datagrams}


class UdpCarrier(BaseCarrier):
    """本机 UDP 环回载波：每个 datagram 对应一个链路帧，保留真实 UDP 边界。"""

    name = "udp"

    def __init__(self, host: str = "127.0.0.1", port: int = 0):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind((host, int(port)))
        self.address = self.sock.getsockname()
        self.sock.setblocking(False)
        self.sent_datagrams = 0
        self.sent_bytes_max = 0
        self.recv_datagrams = 0

    def send(self, data: bytes) -> None:
        data = bytes(data)
        self.sock.sendto(data, self.address)
        self.sent_datagrams += 1
        self.sent_bytes_max = max(self.sent_bytes_max, len(data))

    def poll(self) -> list[bytes]:
        result = []
        while True:
            try:
                data, _addr = self.sock.recvfrom(65535)
            except (BlockingIOError, OSError):
                break
            result.append(data)
            self.recv_datagrams += 1
        return result

    def info(self) -> dict:
        return {"type": self.name, "host": self.address[0], "port": self.address[1],
                "sent_datagrams": self.sent_datagrams, "sent_bytes_max": self.sent_bytes_max,
                "recv_datagrams": self.recv_datagrams}

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


class TcpCarrier(BaseCarrier):
    """本机 TCP 环回载波：4 字节长度前缀分帧，模拟 TCP 流式链路。"""

    name = "tcp"

    def __init__(self, host: str = "127.0.0.1", port: int = 0):
        self.host = host
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind((host, int(port)))
        self.server.listen(1)
        self.port = self.server.getsockname()[1]
        self.client = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.client.settimeout(2.0)
        self.client.connect((host, self.port))
        self.conn = None
        self.buf = bytearray()
        self.sent_frames = 0
        self.sent_bytes_max = 0
        self.recv_frames = 0
        self.invalid_frames = 0

    def _ensure_conn(self) -> None:
        if self.conn is not None:
            return
        self.server.settimeout(2.0)
        self.conn, _addr = self.server.accept()
        self.conn.setblocking(False)

    def send(self, data: bytes) -> None:
        self._ensure_conn()
        data = bytes(data)
        self.client.sendall(struct.pack("!I", len(data)) + data)
        self.sent_frames += 1
        self.sent_bytes_max = max(self.sent_bytes_max, len(data))

    def poll(self) -> list[bytes]:
        try:
            self._ensure_conn()
        except (OSError, socket.timeout):
            return []
        chunks = []
        while True:
            try:
                chunk = self.conn.recv(65535)
            except (BlockingIOError, OSError):
                break
            if not chunk:
                if self.conn is not None:
                    try:
                        self.conn.close()
                    except OSError:
                        pass
                    self.conn = None
                break
            chunks.append(chunk)
        if chunks:
            self.buf.extend(b"".join(chunks))
        if len(self.buf) > TCP_MAX_BUFFER_BYTES:
            self.invalid_frames += 1
            self.buf.clear()
            return []
        frames = []
        while len(self.buf) >= 4:
            length = struct.unpack("!I", self.buf[:4])[0]
            if length > TCP_MAX_FRAME_BYTES:
                # 长度前缀非法/超限：丢弃缓冲并断开当前连接，避免内存被畸形帧拖垮
                self.invalid_frames += 1
                self.buf.clear()
                if self.conn is not None:
                    try:
                        self.conn.close()
                    except OSError:
                        pass
                    self.conn = None
                break
            if len(self.buf) < 4 + length:
                break
            frame = bytes(self.buf[4:4 + length])
            del self.buf[:4 + length]
            frames.append(frame)
            self.recv_frames += 1
        return frames

    def info(self) -> dict:
        return {"type": self.name, "host": self.host, "port": self.port,
                "sent_frames": self.sent_frames, "sent_bytes_max": self.sent_bytes_max,
                "recv_frames": self.recv_frames, "invalid_frames": self.invalid_frames}

    def close(self) -> None:
        for sock in (self.conn, self.client, self.server):
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass


class PtyCarrier(BaseCarrier):
    """PTY 伪串口载波：节点写入从端，网关从主端读取原始字节流。"""

    name = "pty"

    def __init__(self):
        if pty is None or tty is None:
            raise OSError("PTY/RS485 载波仅支持 Linux/macOS；Windows 请使用 UDP/TCP 链路")
        self.master_fd, self.slave_fd = pty.openpty()
        try:
            tty.setraw(self.master_fd)
            tty.setraw(self.slave_fd)
        except Exception:
            pass
        os.set_blocking(self.master_fd, False)
        self.port = os.ttyname(self.slave_fd)
        self.sent_bytes = 0
        self.recv_bytes = 0
        self.sent_chunks = 0
        self.recv_chunks = 0

    def send(self, data: bytes) -> None:
        data = bytes(data)
        os.write(self.slave_fd, data)
        self.sent_bytes += len(data)
        self.sent_chunks += 1

    def poll(self) -> list[bytes]:
        chunks = []
        while True:
            try:
                ready, _, _ = select.select([self.master_fd], [], [], 0)
            except (OSError, ValueError):
                break
            if not ready:
                break
            try:
                chunk = os.read(self.master_fd, 4096)
            except (BlockingIOError, OSError):
                break
            if not chunk:
                break
            chunks.append(chunk)
            self.recv_bytes += len(chunk)
            self.recv_chunks += 1
        return chunks

    def info(self) -> dict:
        return {"type": self.name, "port": self.port, "sent_chunks": self.sent_chunks,
                "sent_bytes": self.sent_bytes, "recv_chunks": self.recv_chunks,
                "recv_bytes": self.recv_bytes}

    def close(self) -> None:
        for fd in (self.master_fd, self.slave_fd):
            try:
                os.close(fd)
            except OSError:
                pass


# ---------------------------------------------------------------- 编码/分帧工具
def encode_lora_fragments(payload: bytes, node_idx: int, msg_id: int,
                          max_packet_bytes: int = LORA_MAX_PACKET_BYTES,
                          attempt: int = 0) -> list[bytes]:
    """按 ≤51 字节单包限制分片；头部 10 字节 + 数据块。"""
    try:
        max_packet_bytes = int(max_packet_bytes)
        node_idx = int(node_idx)
        msg_id = int(msg_id)
        attempt = int(attempt)
    except (TypeError, ValueError) as exc:
        raise ValueError("LoRa 分片参数必须是整数") from exc
    if max_packet_bytes > LORA_MAX_PACKET_BYTES and LORA_MAX_PACKET_BYTES > 0:
        # 默认硬限制为 51 字节，保证真实 LoRa 单包特征
        max_packet_bytes = LORA_MAX_PACKET_BYTES
    chunk_size = max_packet_bytes - LORA_HEADER_SIZE
    if chunk_size <= 0:
        raise ValueError("LoRa 单包上限必须大于头部长度")
    if not (0 <= node_idx <= 255):
        raise ValueError("LoRa node_idx 需在 0~255 之间")
    if not (0 <= attempt <= 255):
        raise ValueError("LoRa attempt 需在 0~255 之间")
    payload = bytes(payload)
    chunks = [payload[i:i + chunk_size] for i in range(0, len(payload), chunk_size)] or [b""]
    total = len(chunks)
    if total > 255:
        raise ValueError("LoRa 分片数量过多")
    fragments = []
    for idx, chunk in enumerate(chunks):
        header = struct.pack(LORA_HEADER_FMT, LORA_MAGIC, 1, node_idx,
                             idx, total, attempt, msg_id & 0xFFFFFFFF)
        frame = header + chunk
        if len(frame) > LORA_MAX_PACKET_BYTES:
            raise ValueError("LoRa 分片超过单包上限")
        fragments.append(frame)
    return fragments


def decode_lora_fragment(data: bytes) -> dict | None:
    if len(data) < LORA_HEADER_SIZE or len(data) > LORA_MAX_PACKET_BYTES:
        return None
    try:
        magic, version, node_idx, frag_idx, frag_total, attempt, msg_id = struct.unpack(
            LORA_HEADER_FMT, data[:LORA_HEADER_SIZE])
    except struct.error:
        return None
    if magic != LORA_MAGIC or version != 1 or frag_total == 0 or frag_idx >= frag_total:
        return None
    return {
        "node_idx": node_idx, "frag_idx": frag_idx, "frag_total": frag_total,
        "attempt": attempt, "msg_id": msg_id, "chunk": data[LORA_HEADER_SIZE:],
        "size": len(data),
    }


class LoRaReassembler:
    def __init__(self, max_entries: int = LORA_MAX_REASSEMBLY_ENTRIES,
                 max_bytes: int = LORA_MAX_REASSEMBLY_BYTES):
        self.entries: dict[tuple, dict] = {}
        self.max_entries = max(1, int(max_entries))
        self.max_bytes = max(1024, int(max_bytes))
        self._bytes = 0

    def _drop(self, key: tuple) -> None:
        entry = self.entries.pop(key, None)
        if entry:
            self._bytes -= int(entry.get("bytes", 0))

    def add(self, data: bytes, now: float | None = None) -> tuple[tuple | None, bytes | None]:
        frag = decode_lora_fragment(data)
        if not frag:
            return None, None
        key = (frag["node_idx"], frag["msg_id"], frag["attempt"])
        entry = self.entries.get(key)
        if entry is not None and entry["frag_total"] != frag["frag_total"]:
            return None, None
        if entry is None:
            if len(self.entries) >= self.max_entries:
                # 优先清理最旧条目，仍无法腾出空间则拒绝新分片
                oldest = min(self.entries, key=lambda k: self.entries[k].get("updated_at") or 0.0)
                self._drop(oldest)
            if len(self.entries) >= self.max_entries:
                return None, None
            entry = {"frag_total": frag["frag_total"], "parts": {}, "bytes": 0,
                     "first_at": now, "updated_at": now}
            self.entries[key] = entry
        parts = entry["parts"]
        idx = frag["frag_idx"]
        if idx not in parts:
            added = len(frag["chunk"])
            if self._bytes + added > self.max_bytes:
                # 内存上限保护：淘汰最旧半成品后仍超限则丢弃该分片
                oldest = min(self.entries, key=lambda k: self.entries[k].get("updated_at") or 0.0)
                if oldest != key:
                    self._drop(oldest)
                if self._bytes + added > self.max_bytes:
                    return None, None
            parts[idx] = frag["chunk"]
            entry["bytes"] += added
            self._bytes += added
        if now is not None:
            entry["updated_at"] = now
        total = entry["frag_total"]
        if len(parts) >= total and all(i in parts for i in range(total)):
            payload = b"".join(parts[i] for i in range(total))
            self._drop(key)
            return key, payload
        return None, None

    def purge(self, now: float, older_than: float = 60.0) -> int:
        stale = [k for k, v in self.entries.items()
                 if v.get("updated_at") is not None and now - v["updated_at"] > older_than]
        for key in stale:
            self._drop(key)
        return len(stale)

    def __len__(self):
        return len(self.entries)

    @property
    def buffered_bytes(self) -> int:
        return self._bytes


def encode_zigbee_frame(envelope: dict) -> bytes:
    return ZB_MAGIC + compact_json(envelope)


def decode_zigbee_frame(data: bytes) -> dict | None:
    if len(data) > 65535 or not data.startswith(ZB_MAGIC):
        return None
    try:
        parsed = json.loads(data[len(ZB_MAGIC):].decode("utf-8"))
    except Exception:
        return None
    if not isinstance(parsed, dict) or "node_sn" not in parsed or "msg_id" not in parsed:
        return None
    return parsed


def crc16_ccitt(data: bytes, init: int = RS485_CRC_INIT) -> int:
    crc = init
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ RS485_CRC_POLY) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc & 0xFFFF


def encode_rs485_frame(payload: bytes, addr: int = 1, msg_type: int = 1,
                       msg_id: int = 0) -> bytes:
    """RS485 自定义帧：帧头 AA55 + addr + type + msg_id + 长度 + payload + CRC16。"""
    payload = bytes(payload)
    if len(payload) > RS485_MAX_PAYLOAD:
        raise ValueError("RS485 帧负载过长")
    body = struct.pack(RS485_HEADER_FMT, int(addr) & 0xFF, int(msg_type) & 0xFF,
                       int(msg_id) & 0xFFFFFFFF, len(payload)) + payload
    crc = crc16_ccitt(body)
    return RS485_MAGIC + body + struct.pack("!H", crc)


class RS485FrameParser:
    def __init__(self):
        self.buffer = bytearray()
        self.crc_errors = 0
        self.invalid_frames = 0
        self.frames_ok = 0
        self._magic = RS485_MAGIC

    def feed(self, data: bytes) -> list[dict]:
        self.buffer.extend(data)
        frames = []
        while True:
            idx = self.buffer.find(self._magic)
            if idx < 0:
                # 保留最后一个可能是帧头首字节的数据
                if self.buffer[-1:] == self._magic[:1]:
                    del self.buffer[:-1]
                else:
                    self.buffer.clear()
                break
            if idx > 0:
                del self.buffer[:idx]
            if len(self.buffer) < 2 + RS485_HEADER_SIZE + 2:
                break
            try:
                addr, msg_type, msg_id, length = struct.unpack(
                    RS485_HEADER_FMT, bytes(self.buffer[2:2 + RS485_HEADER_SIZE]))
            except struct.error:
                break
            if length > RS485_MAX_PAYLOAD:
                self.invalid_frames += 1
                del self.buffer[:1]
                continue
            total = 2 + RS485_HEADER_SIZE + length + 2
            if len(self.buffer) < total:
                break
            raw = bytes(self.buffer[:total])
            body = raw[2:-2]
            crc_rx = struct.unpack("!H", raw[-2:])[0]
            if crc16_ccitt(body) != crc_rx:
                self.crc_errors += 1
                del self.buffer[:total]
                continue
            payload = raw[2 + RS485_HEADER_SIZE:2 + RS485_HEADER_SIZE + length]
            frames.append({
                "addr": addr, "msg_type": msg_type, "msg_id": msg_id,
                "payload": payload, "raw_len": total, "crc_ok": True,
            })
            self.frames_ok += 1
            del self.buffer[:total]
        if len(self.buffer) > RS485_MAX_BUFFER_BYTES:
            self.invalid_frames += 1
            del self.buffer[:-RS485_MAX_BUFFER_BYTES]
        return frames


# ---------------------------------------------------------------- 协议适配器
_COMMON_STATS = (
    "messages_sent", "messages_delivered", "messages_lost", "packets_sent",
    "packets_lost", "packets_received", "retransmissions", "rtt_count",
    "rtt_sum_ms", "rtt_last_ms", "rtt_max_ms", "duplicates", "invalid_packets",
)


def _new_stats() -> defaultdict:
    return defaultdict(int, {k: 0 for k in _COMMON_STATS})


def _finalize_stats(raw: dict) -> dict:
    out = dict(raw)
    packets_sent = int(raw.get("packets_sent", 0))
    packets_lost = int(raw.get("packets_lost", 0))
    messages_sent = int(raw.get("messages_sent", 0))
    messages_lost = int(raw.get("messages_lost", 0))
    rtt_count = int(raw.get("rtt_count", 0))
    rtt_sum = float(raw.get("rtt_sum_ms", 0))
    out["loss_rate"] = round(packets_lost / packets_sent, 4) if packets_sent else 0.0
    out["message_loss_rate"] = round(messages_lost / messages_sent, 4) if messages_sent else 0.0
    out["rtt_avg_ms"] = round(rtt_sum / rtt_count, 1) if rtt_count else 0.0
    out["rtt_last_ms"] = round(float(raw.get("rtt_last_ms", 0)), 1)
    out["rtt_max_ms"] = round(float(raw.get("rtt_max_ms", 0)), 1)
    return out


class ProtocolAdapter:
    name = "base"

    def __init__(self, registry: DeviceRegistry, rng: random.Random,
                 defaults: dict | None, gateway_sn: str = "GW-001"):
        self.registry = registry
        self.rng = rng
        self.defaults = dict(defaults or {})
        self.gateway_sn = gateway_sn
        self.node_options: dict[str, dict] = {}
        self.stats = _new_stats()
        self.node_stats: dict[str, defaultdict] = {}
        self.notices: list[str] = []

    def add_node(self, node: dict) -> None:
        sn = node["sn"]
        opts = copy.deepcopy(self.defaults)
        opts.update(copy.deepcopy(node.get("link") or {}))
        opts["type"] = self.name
        self.node_options[sn] = opts
        self.node_stats.setdefault(sn, _new_stats())

    def opts(self, node_sn: str) -> dict:
        return self.node_options.setdefault(node_sn, dict(self.defaults))

    def bump(self, key: str, node_sn: str | None = None, n: int = 1) -> None:
        self.stats[key] += n
        if node_sn and node_sn in self.node_stats:
            self.node_stats[node_sn][key] += n

    def add_rtt(self, rtt_ms: float, node_sn: str | None = None) -> None:
        self.bump("rtt_count", node_sn)
        self.stats["rtt_sum_ms"] += rtt_ms
        self.stats["rtt_last_ms"] = rtt_ms
        self.stats["rtt_max_ms"] = max(self.stats["rtt_max_ms"], rtt_ms)
        if node_sn and node_sn in self.node_stats:
            ns = self.node_stats[node_sn]
            ns["rtt_count"] += 1
            ns["rtt_sum_ms"] += rtt_ms
            ns["rtt_last_ms"] = rtt_ms
            ns["rtt_max_ms"] = max(ns["rtt_max_ms"], rtt_ms)

    def finalize_event(self, event: LinkEvent, node_sn: str, sent_at: float, now: float,
                       extra_quality: dict | None = None,
                       rtt_ms_override: float | None = None) -> LinkEvent:
        opts = self.opts(node_sn)
        if rtt_ms_override is not None:
            rtt_ms = max(0.0, float(rtt_ms_override))
        else:
            rtt_ms = max(0.0, (now - sent_at) * 1000.0)
        quality = {
            "protocol": self.name,
            "rssi": opts.get("rssi_dbm"),
            "snr": opts.get("snr_db"),
            "rssi_dbm": opts.get("rssi_dbm"),
            "snr_db": opts.get("snr_db"),
            "rtt_ms": round(rtt_ms, 1),
        }
        quality.update(extra_quality or {})
        event.link_type = self.name
        event.link_quality = quality
        self.bump("messages_delivered", node_sn)
        self.add_rtt(rtt_ms, node_sn)
        return event

    def send_event(self, node: dict, event: LinkEvent, now: float) -> list[dict]:
        raise NotImplementedError

    def tick(self, now: float) -> list[dict]:
        return []

    def transmit(self, item: dict) -> None:
        raise NotImplementedError

    def poll(self, now: float) -> list[LinkEvent]:
        return []

    def add_notice(self, text: str) -> None:
        self.notices.append(str(text))
        if len(self.notices) > MAX_NOTICES:
            del self.notices[:-MAX_NOTICES]

    def drain_notices(self) -> list[str]:
        notices, self.notices = self.notices, []
        return notices

    def close(self) -> None:
        return None

    def _base_snapshot(self) -> dict:
        out = _finalize_stats(self.stats)
        out["nodes"] = {sn: _finalize_stats(ns) for sn, ns in self.node_stats.items()}
        return out

    def snapshot(self) -> dict:
        return self._base_snapshot()


class WifiHttpAdapter(ProtocolAdapter):
    name = "wifi-http"

    def __init__(self, registry, rng, defaults=None, gateway_sn="GW-001"):
        super().__init__(registry, rng, defaults, gateway_sn)
        self.carrier = None

    def send_event(self, node: dict, event: LinkEvent, now: float) -> list[dict]:
        sn = node["sn"]
        opts = self.opts(sn)
        delay_ms = float(opts.get("delay_ms", 0) or 0)
        self.bump("messages_sent", sn)
        self.bump("packets_sent", sn)
        return [{
            "due_at": now + delay_ms / 1000.0,
            "direct_event": event,
            "sent_at": now,
            "node_sn": sn,
            "msg_id": event.msg_id,
            "adapter": self,
        }]

    def record_direct(self, item: dict, now: float) -> LinkEvent:
        event: LinkEvent = item["direct_event"]
        self.bump("packets_received", event.node_sn)
        planned_ms = max(0.0, (float(item.get("due_at", now)) - float(item.get("sent_at", now))) * 1000.0)
        return self.finalize_event(event, event.node_sn, item.get("sent_at", now), now, {
            "loss_rate": 0.0,
            "link": "direct",
        }, rtt_ms_override=planned_ms)


class LoRaAdapter(ProtocolAdapter):
    name = "lora"

    def __init__(self, registry, rng, defaults=None, gateway_sn="GW-001"):
        super().__init__(registry, rng, defaults, gateway_sn)
        host = self.defaults.get("host", "127.0.0.1")
        port = int(self.defaults.get("port", 0) or 0)
        self.carrier = UdpCarrier(host=host, port=port)
        self.reassembler = LoRaReassembler()
        self.pending: dict[tuple, dict] = {}
        self._msg_seq = 0

    def _next_msg_id(self) -> int:
        self._msg_seq = (self._msg_seq + 1) & 0xFFFFFFFF
        return self._msg_seq

    def send_event(self, node: dict, event: LinkEvent, now: float) -> list[dict]:
        sn = node["sn"]
        opts = self.opts(sn)
        node_idx = self.registry.index_of(sn)
        msg_int = self._next_msg_id()
        loss_rate = max(0.0, min(1.0, float(opts.get("loss_rate", 0.10))))
        min_delay = float(opts.get("min_delay_ms", 200))
        max_delay = max(min_delay, float(opts.get("max_delay_ms", 2000)))
        max_packet = int(opts.get("max_packet_bytes", LORA_MAX_PACKET_BYTES))
        max_retries = max(0, int(opts.get("max_retries", 3)))
        retry_interval = float(opts.get("retry_interval_ms", 2500)) / 1000.0
        payload_bytes = compact_json(event.to_dict())
        self.bump("messages_sent", sn)
        scheduled = []
        success_attempt = None
        for attempt in range(max_retries + 1):
            fragments = encode_lora_fragments(payload_bytes, node_idx, msg_int,
                                              max_packet, attempt=attempt)
            lost_flags = [self.rng.random() < loss_rate for _ in fragments]
            lost = sum(1 for flag in lost_flags if flag)
            self.bump("packets_sent", sn, len(fragments))
            self.bump("packets_lost", sn, lost)
            self.bump("fragments_sent", sn, len(fragments))
            attempt_start = now + attempt * retry_interval
            attempt_max_delay = 0.0
            for idx, frag in enumerate(fragments):
                if lost_flags[idx]:
                    continue
                delay = self.rng.uniform(min_delay, max_delay) / 1000.0
                attempt_max_delay = max(attempt_max_delay, delay)
                scheduled.append({
                    "due_at": attempt_start + delay,
                    "bytes": frag,
                    "adapter": self,
                    "node_sn": sn,
                    "msg_id": event.msg_id,
                })
            if lost == 0:
                success_attempt = attempt
                if len(self.pending) >= LORA_MAX_PENDING:
                    oldest = min(self.pending, key=lambda k: self.pending[k].get("sent_at", 0.0))
                    self.pending.pop(oldest, None)
                    self.bump("pending_dropped")
                self.pending[(node_idx, msg_int, attempt)] = {
                    "event": event,
                    "sent_at": now,
                    "fragments": len(fragments),
                    "attempt": attempt,
                    "payload_bytes": len(payload_bytes),
                    "planned_rtt_ms": max(0.0, attempt_max_delay * 1000.0),
                    "retry_wait_ms": attempt * retry_interval * 1000.0,
                }
                break
        if success_attempt is None:
            self.bump("messages_lost", sn)
            self.bump("retransmissions", sn, max_retries)
            self.add_notice(
                f"LoRa 节点 {sn} 消息 {event.msg_id} 重传 {max_retries} 次后仍丢失")
        elif success_attempt > 0:
            self.bump("retransmissions", sn, success_attempt)
            self.add_notice(
                f"LoRa 节点 {sn} 消息 {event.msg_id} 分片丢失，重传 {success_attempt} 次后成功")
        return scheduled

    def transmit(self, item: dict) -> None:
        self.carrier.send(item["bytes"])

    def poll(self, now: float) -> list[LinkEvent]:
        events = []
        for data in self.carrier.poll():
            self.bump("packets_received")
            key, payload = self.reassembler.add(data, now)
            if payload is None:
                if decode_lora_fragment(data) is None:
                    self.bump("invalid_packets")
                continue
            # reassembler key = (node_idx, msg_id, attempt)
            meta = self.pending.pop(key, None) if key else None
            if not meta:
                continue
            try:
                envelope = json.loads(payload.decode("utf-8"))
            except Exception:
                self.bump("invalid_packets")
                continue
            event = meta["event"]
            sn = event.node_sn
            extra = {
                "fragments": meta["fragments"],
                "retries": meta["attempt"],
                "retry_wait_ms": round(meta.get("retry_wait_ms", 0.0), 1),
                "packet_size_limit": LORA_MAX_PACKET_BYTES,
                "payload_bytes": meta["payload_bytes"],
                "reassembled": True,
            }
            self.bump("reassembled", sn)
            self.finalize_event(event, sn, meta["sent_at"], now, extra,
                                rtt_ms_override=meta.get("planned_rtt_ms"))
            events.append(event)
        return events

    def tick(self, now: float) -> list[dict]:
        stale = self.reassembler.purge(now, older_than=30.0)
        if stale:
            self.bump("reassembly_expired", None, stale)
        expired_pending = [k for k, meta in self.pending.items() if now - meta.get("sent_at", now) > 30.0]
        for key in expired_pending:
            self.pending.pop(key, None)
        if expired_pending:
            self.bump("pending_expired", None, len(expired_pending))
        return []

    def snapshot(self) -> dict:
        out = self._base_snapshot()
        out.update({
            "carrier": self.carrier.info(),
            "pending_reassembly": len(self.reassembler),
            "pending_bytes": self.reassembler.buffered_bytes,
            "pending_messages": len(self.pending),
            "max_packet_bytes": LORA_MAX_PACKET_BYTES,
            "defaults": copy.deepcopy(self.defaults),
        })
        return out

    def close(self) -> None:
        self.carrier.close()


class ZigBeeAdapter(ProtocolAdapter):
    name = "zigbee"

    def __init__(self, registry, rng, defaults=None, gateway_sn="GW-001"):
        super().__init__(registry, rng, defaults, gateway_sn)
        self.carriers: dict[str, BaseCarrier] = {}
        self.state: dict[str, dict] = {}
        self.pending: dict[str, dict] = {}
        self._msg_seq = 0

    def _carrier(self, kind: str) -> BaseCarrier:
        kind = str(kind or "udp").lower()
        if kind not in self.carriers:
            if kind == "tcp":
                self.carriers[kind] = TcpCarrier()
            else:
                self.carriers[kind] = UdpCarrier()
        return self.carriers[kind]

    def _new_route(self, sn: str) -> tuple[list[str], bool]:
        st = self.state[sn]
        base = st["base_routers"]
        if st["generation"] == 0:
            return st["route"], False
        routers = [f"{r}-alt{st['generation']}" for r in base]
        return [sn] + routers + [self.gateway_sn], True

    def _schedule_radio(self, node: dict, event: LinkEvent, now: float, *,
                        burst: bool = False, buffer_delay_ms: float = 0.0) -> dict | None:
        sn = node["sn"]
        opts = self.opts(sn)
        st = self.state.setdefault(sn, {
            "base_routers": [], "generation": 0, "route": [sn, self.gateway_sn],
            "send_count": 0, "outage_until": 0.0, "next_wake": None, "buffers": [],
        })
        self.bump("messages_sent", sn)
        # 短时断链
        if now < st["outage_until"]:
            self.bump("packets_sent", sn)
            self.bump("packets_lost", sn)
            self.bump("messages_lost", sn)
            return None
        outage_prob = float(opts.get("outage_probability", 0.0) or 0.0)
        if outage_prob > 0 and self.rng.random() < outage_prob:
            outage_ms = self.rng.uniform(float(opts.get("outage_min_ms", 150)),
                                         float(opts.get("outage_max_ms", 600)))
            st["outage_until"] = now + outage_ms / 1000.0
            self.bump("outages", sn)
            self.bump("packets_sent", sn)
            self.bump("packets_lost", sn)
            self.bump("messages_lost", sn)
            self.add_notice(f"ZigBee 节点 {sn} 短时断链 {outage_ms:.0f}ms")
            return None
        # 偶发重路由
        st["send_count"] += 1
        reroute_every = int(opts.get("reroute_every", 0) or 0)
        reroute_prob = float(opts.get("reroute_probability", 0.0) or 0.0)
        should_reroute = (reroute_every > 0 and st["send_count"] % reroute_every == 0) or (
            reroute_prob > 0 and self.rng.random() < reroute_prob)
        rerouted = False
        if should_reroute:
            st["generation"] += 1
            route, _ = self._new_route(sn)
            st["route"] = route
            rerouted = True
            self.bump("reroutes", sn)
            self.add_notice(f"ZigBee 节点 {sn} 重路由 -> {'/'.join(route)}")
        else:
            route = st["route"]
        hops = max(1, len(route) - 1)
        min_delay = float(opts.get("min_delay_ms", 50))
        max_delay = max(min_delay, float(opts.get("max_delay_ms", 200)))
        total_delay = self.rng.uniform(min_delay, max_delay)
        hop_delays = []
        remaining = total_delay
        for i in range(hops):
            if i == hops - 1:
                seg = remaining
            else:
                seg = self.rng.uniform(0, remaining)
                remaining -= seg
            hop_delays.append(round(seg, 1))
        due = now + total_delay / 1000.0
        envelope = event.to_dict()
        frame = encode_zigbee_frame(envelope)
        if len(self.pending) >= ZIGBEE_MAX_PENDING:
            oldest = min(self.pending, key=lambda k: self.pending[k].get("sent_at", 0.0))
            self.pending.pop(oldest, None)
            self.bump("pending_dropped")
        self.pending[event.msg_id] = {
            "event": event,
            "sent_at": now,
            "route": list(route),
            "hops": hops,
            "rerouted": rerouted,
            "burst": burst,
            "buffer_delay_ms": round(buffer_delay_ms, 1),
            "hop_delays_ms": hop_delays,
            "planned_rtt_ms": total_delay,
        }
        self.bump("packets_sent", sn)
        return {
            "due_at": due,
            "bytes": frame,
            "adapter": self,
            "carrier": str(opts.get("carrier", "udp")).lower(),
            "node_sn": sn,
            "msg_id": event.msg_id,
        }

    def _flush_sleep(self, sn: str, now: float) -> list[dict]:
        st = self.state.get(sn)
        node = self._node_for.get(sn) if hasattr(self, "_node_for") else None
        if not st or not st["buffers"] or node is None:
            return []
        buffered = st["buffers"]
        st["buffers"] = []
        self.bump("bursts", sn)
        self.bump("burst_events", sn, len(buffered))
        scheduled = []
        for event, orig_now in buffered:
            item = self._schedule_radio(node, event, now, burst=True,
                                        buffer_delay_ms=(now - orig_now) * 1000.0)
            if item:
                scheduled.append(item)
        return scheduled

    def add_node(self, node: dict) -> None:  # noqa: F811 - 补充节点引用用于休眠唤醒
        super().add_node(node)
        sn = node["sn"]
        if not hasattr(self, "_node_for"):
            self._node_for: dict[str, dict] = {}
        self._node_for[sn] = node
        opts = self.opts(sn)
        self._carrier(opts.get("carrier", "udp"))
        hops = max(1, int(opts.get("hops", 2) or 2))
        route_cfg = opts.get("route")
        if isinstance(route_cfg, list) and route_cfg:
            base_routers = [str(r) for r in route_cfg]
        else:
            base_routers = [f"R{i + 1}" for i in range(max(0, hops - 1))]
        self.state[sn] = {
            "base_routers": base_routers,
            "generation": 0,
            "route": [sn] + base_routers + [self.gateway_sn],
            "send_count": 0,
            "outage_until": 0.0,
            "next_wake": None,
            "buffers": [],
        }

    def send_event(self, node: dict, event: LinkEvent, now: float) -> list[dict]:
        sn = node["sn"]
        opts = self.opts(sn)
        sleep_interval = float(opts.get("sleep_interval_sec", 0) or 0)
        st = self.state[sn]
        if sleep_interval > 0:
            if st["next_wake"] is None:
                st["next_wake"] = now + sleep_interval
            if len(st["buffers"]) >= ZIGBEE_MAX_SLEEP_BUFFER:
                st["buffers"].pop(0)
                self.bump("sleep_dropped", sn)
            st["buffers"].append((event, now))
            self.bump("sleep_buffered", sn)
            if now >= st["next_wake"]:
                scheduled = self._flush_sleep(sn, now)
                st["next_wake"] = now + sleep_interval
                return scheduled
            return []
        item = self._schedule_radio(node, event, now)
        return [item] if item else []

    def tick(self, now: float) -> list[dict]:
        scheduled = []
        for sn, st in self.state.items():
            if st["buffers"] and st["next_wake"] is not None and now >= st["next_wake"]:
                scheduled.extend(self._flush_sleep(sn, now))
                opts = self.opts(sn)
                interval = float(opts.get("sleep_interval_sec", 0) or 0)
                st["next_wake"] = now + interval if interval > 0 else None
        expired = [k for k, meta in self.pending.items() if now - meta.get("sent_at", now) > 60.0]
        for key in expired:
            self.pending.pop(key, None)
        if expired:
            self.bump("pending_expired", None, len(expired))
        return scheduled

    def transmit(self, item: dict) -> None:
        kind = item.get("carrier") or "udp"
        self._carrier(kind).send(item["bytes"])

    def poll(self, now: float) -> list[LinkEvent]:
        events = []
        for kind, carrier in self.carriers.items():
            for frame in carrier.poll():
                envelope = decode_zigbee_frame(frame)
                if not envelope:
                    self.bump("invalid_packets")
                    continue
                msg_id = envelope.get("msg_id")
                meta = self.pending.pop(msg_id, None)
                if not meta:
                    self.bump("duplicates")
                    continue
                event: LinkEvent = meta["event"]
                sn = event.node_sn
                self.bump("packets_received", sn)
                extra = {
                    "hops": meta["hops"],
                    "route": meta["route"],
                    "rerouted": meta["rerouted"],
                    "burst": meta["burst"],
                    "buffer_delay_ms": meta["buffer_delay_ms"],
                    "hop_delays_ms": meta["hop_delays_ms"],
                    "carrier": kind,
                }
                self.finalize_event(event, sn, meta["sent_at"], now, extra,
                                    rtt_ms_override=meta.get("planned_rtt_ms"))
                events.append(event)
        return events

    def snapshot(self) -> dict:
        out = self._base_snapshot()
        out.update({
            "carriers": {k: c.info() for k, c in self.carriers.items()},
            "routes": {sn: st["route"] for sn, st in self.state.items()},
            "defaults": copy.deepcopy(self.defaults),
        })
        return out

    def close(self) -> None:
        for carrier in self.carriers.values():
            carrier.close()


class RS485Adapter(ProtocolAdapter):
    name = "rs485"

    def __init__(self, registry, rng, defaults=None, gateway_sn="GW-001"):
        super().__init__(registry, rng, defaults, gateway_sn)
        self.fallback_reason = ""
        try:
            self.carrier = PtyCarrier()
            self.port = self.carrier.port
        except Exception as exc:
            self.carrier = MemoryCarrier()
            self.port = None
            self.fallback_reason = f"PTY 不可用，已回退内存串口：{exc.__class__.__name__}"
            self.add_notice(f"RS485 {self.fallback_reason}（Windows 属正常降级）")
        self.parser = RS485FrameParser()
        self.pending: dict[tuple, dict] = {}
        self._msg_seq = 0
        self._seen_crc_errors = 0

    def _next_msg_id(self) -> int:
        self._msg_seq = (self._msg_seq + 1) & 0xFFFFFFFF
        return self._msg_seq

    def send_event(self, node: dict, event: LinkEvent, now: float) -> list[dict]:
        sn = node["sn"]
        opts = self.opts(sn)
        addr = self.registry.address(sn)
        msg_int = self._next_msg_id()
        msg_type = 1 if event.msg_type == "telemetry" else 2
        payload = compact_json(event.to_dict())
        frame = encode_rs485_frame(payload, addr=addr, msg_type=msg_type, msg_id=msg_int)
        self.bump("messages_sent", sn)
        self.bump("packets_sent", sn)
        corrupt_rate = float(opts.get("corrupt_rate", 0.0) or 0.0)
        corrupted = corrupt_rate > 0 and self.rng.random() < corrupt_rate
        min_delay = float(opts.get("min_delay_ms", 5))
        max_delay = max(min_delay, float(opts.get("max_delay_ms", 30)))
        delay_ms = self.rng.uniform(min_delay, max_delay)
        due = now + delay_ms / 1000.0
        if corrupted and len(frame) > 12:
            b = bytearray(frame)
            b[10] ^= 0xFF
            frame = bytes(b)
            self.bump("packets_lost", sn)
            self.bump("messages_lost", sn)
            self.add_notice(f"RS485 节点 {sn} 帧损坏（CRC 校验失败）")
        else:
            if len(self.pending) >= RS485_MAX_PENDING:
                oldest = min(self.pending, key=lambda k: self.pending[k].get("sent_at", 0.0))
                self.pending.pop(oldest, None)
                self.bump("pending_dropped")
            self.pending[(addr, msg_int)] = {
                "event": event,
                "sent_at": now,
                "frame_bytes": len(frame),
                "planned_rtt_ms": delay_ms,
            }
        return [{
            "due_at": due,
            "bytes": frame,
            "adapter": self,
            "node_sn": sn,
            "msg_id": event.msg_id,
            "addr": addr,
        }]

    def transmit(self, item: dict) -> None:
        self.carrier.send(item["bytes"])

    def tick(self, now: float) -> list[dict]:
        expired = [k for k, meta in self.pending.items() if now - meta.get("sent_at", now) > 60.0]
        for key in expired:
            self.pending.pop(key, None)
        if expired:
            self.bump("pending_expired", None, len(expired))
        return []

    def poll(self, now: float) -> list[LinkEvent]:
        events = []
        for chunk in self.carrier.poll():
            frames = self.parser.feed(chunk)
            delta_crc = self.parser.crc_errors - self._seen_crc_errors
            if delta_crc > 0:
                self._seen_crc_errors = self.parser.crc_errors
                self.stats["crc_errors"] += delta_crc
            for frame in frames:
                self.bump("frames_ok")
                self.bump("packets_received")
                meta = self.pending.pop((frame["addr"], frame["msg_id"]), None)
                if not meta:
                    self.bump("duplicates")
                    continue
                event: LinkEvent = meta["event"]
                sn = event.node_sn
                extra = {
                    "addr": frame["addr"],
                    "frame_bytes": frame["raw_len"],
                    "crc_ok": True,
                    "baud": int(self.opts(sn).get("baud", 9600)),
                    "port": self.port,
                }
                self.finalize_event(event, sn, meta["sent_at"], now, extra,
                                    rtt_ms_override=meta.get("planned_rtt_ms"))
                events.append(event)
        return events

    def snapshot(self) -> dict:
        out = self._base_snapshot()
        out.update({
            "carrier": self.carrier.info(),
            "port": self.port,
            "fallback": self.fallback_reason,
            "crc_errors": self.parser.crc_errors,
            "frames_ok": self.parser.frames_ok,
            "pending_messages": len(self.pending),
            "defaults": copy.deepcopy(self.defaults),
        })
        return out

    def close(self) -> None:
        self.carrier.close()


ADAPTERS = {
    "wifi-http": WifiHttpAdapter,
    "zigbee": ZigBeeAdapter,
    "lora": LoRaAdapter,
    "rs485": RS485Adapter,
}


# ---------------------------------------------------------------- 网关协议适配层管理
class LinkManager:
    """网关协议适配层：节点事件 → 对应协议 adapter → 统一事件 → 网关处理回调。"""

    def __init__(self, config: dict, registry: DeviceRegistry, rng: random.Random,
                 gateway_sn: str = "GW-001"):
        self.config = config
        self.registry = registry
        self.rng = rng
        self.gateway_sn = gateway_sn
        self.protocols_cfg = config.get("protocols") or {}
        self.lock = threading.RLock()
        self.adapters: dict[str, ProtocolAdapter] = {}
        self.scheduled: list[dict] = []
        self._seq = 0
        self.notices: list[str] = []
        self.dropped_scheduled = 0
        for node in config.get("nodes", []):
            self.registry.register(node)
            link_type = (node.get("link") or {}).get("type", "wifi-http")
            adapter = self.adapters.get(link_type)
            if adapter is None:
                cls = ADAPTERS.get(link_type)
                if cls is None:
                    raise ValueError(f"未知链路适配器：{link_type}")
                adapter = cls(registry, rng, self.protocols_cfg.get(link_type, {}), gateway_sn)
                self.adapters[link_type] = adapter
            adapter.add_node(node)

    def _add_notice(self, text: str) -> None:
        self.notices.append(str(text))
        if len(self.notices) > MAX_NOTICES:
            del self.notices[:-MAX_NOTICES]

    def _extend(self, items: list[dict]) -> None:
        for item in items or []:
            self._seq += 1
            item.setdefault("_seq", self._seq)
            item.setdefault("adapter", None)
            self.scheduled.append(item)
        if len(self.scheduled) > LINKS_MAX_SCHEDULED:
            overflow = len(self.scheduled) - LINKS_MAX_SCHEDULED
            del self.scheduled[:overflow]
            self.dropped_scheduled += overflow

    def send_event(self, node: dict, event: LinkEvent, now: float) -> None:
        link_type = (node.get("link") or {}).get("type", "wifi-http")
        adapter = self.adapters.get(link_type)
        if adapter is None:
            return
        with self.lock:
            self._extend(adapter.send_event(node, event, now))

    def tick(self, now: float, on_event) -> list[LinkEvent]:
        produced: list[LinkEvent] = []
        with self.lock:
            for adapter in self.adapters.values():
                self._extend(adapter.tick(now))
            due = []
            rest = []
            for item in self.scheduled:
                if float(item.get("due_at", 0.0)) <= now:
                    due.append(item)
                else:
                    rest.append(item)
            self.scheduled = rest
            due.sort(key=lambda item: (float(item.get("due_at", 0.0)), item.get("_seq", 0)))
            for item in due:
                adapter = item.get("adapter")
                if adapter is None:
                    continue
                if "direct_event" in item:
                    event = adapter.record_direct(item, now)
                    produced.append(event)
                else:
                    try:
                        adapter.transmit(item)
                    except Exception as exc:
                        adapter.bump("errors")
                        adapter.add_notice(f"{adapter.name} 发送异常：{exc.__class__.__name__}")
            for adapter in self.adapters.values():
                try:
                    produced.extend(adapter.poll(now))
                except Exception as exc:
                    adapter.bump("errors")
                    adapter.add_notice(f"{adapter.name} 接收异常：{exc.__class__.__name__}")
                for notice in adapter.drain_notices():
                    self._add_notice(notice)
        # 回调放在锁外，避免与 SimState.snapshot 形成锁顺序反转
        for event in produced:
            self.registry.update_seen(event, now)
            on_event(event, now)
        return produced

    def drain_notices(self) -> list[str]:
        with self.lock:
            notices, self.notices = self.notices, []
            return notices

    def snapshot(self) -> dict:
        with self.lock:
            return {
                "protocols": {name: adapter.snapshot() for name, adapter in self.adapters.items()},
                "registry": self.registry.snapshot(),
                "scheduled": len(self.scheduled),
                "dropped_scheduled": self.dropped_scheduled,
                "gateway_sn": self.gateway_sn,
            }

    def close(self) -> None:
        for adapter in self.adapters.values():
            adapter.close()
