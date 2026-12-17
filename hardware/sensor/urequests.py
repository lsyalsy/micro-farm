"""Minimal HTTP client for MicroPython firmware without urequests.

Supports the subset used by hardware/sensor/main.py:
  requests.request(method, url, data=..., headers=..., timeout=...)
  requests.get/post(url, data=..., headers=..., timeout=...)
Response exposes status_code, text, content, json(), close().
"""
import socket

try:
    import ujson as json
except ImportError:
    import json


def _parse_url(url):
    if url.startswith("http://"):
        proto = "http"
        rest = url[7:]
    elif url.startswith("https://"):
        proto = "https"
        rest = url[8:]
    else:
        raise ValueError("unsupported url")
    pos = rest.find("/")
    if pos < 0:
        hostport = rest
        path = "/"
    else:
        hostport = rest[:pos]
        path = rest[pos:]
    default_port = 443 if proto == "https" else 80
    colon = hostport.rfind(":")
    if colon >= 0:
        host = hostport[:colon]
        port = int(hostport[colon + 1:])
    else:
        host = hostport
        port = default_port
    return proto, host, port, path


def _to_bytes(data):
    if isinstance(data, bytes):
        return data
    if isinstance(data, bytearray):
        return bytes(data)
    if isinstance(data, str):
        return data.encode("utf-8")
    return str(data).encode("utf-8")


def _send_all(sock, data):
    total = 0
    size = len(data)
    while total < size:
        sent = sock.send(data[total:total + 1024])
        if not sent:
            raise OSError("send failed")
        total += sent


def _read_all(sock, limit=262144):
    chunks = []
    total = 0
    while True:
        chunk = sock.recv(1024)
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
        if total >= limit:
            break
    return b"".join(chunks)


def _decode_chunked(body):
    out = bytearray()
    pos = 0
    while True:
        end = body.find(b"\r\n", pos)
        if end < 0:
            break
        line = body[pos:end].split(b";")[0].strip()
        try:
            size = int(line, 16)
        except Exception:
            break
        pos = end + 2
        if size == 0:
            break
        out.extend(body[pos:pos + size])
        pos += size + 2
    return bytes(out)


class Response:
    def __init__(self, status_code, headers, content):
        self.status_code = status_code
        self.headers = headers
        self.content = content
        try:
            self.text = content.decode("utf-8")
        except Exception:
            self.text = ""

    def json(self):
        return json.loads(self.text)

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


def request(method, url, data=None, headers=None, timeout=None):
    proto, host, port, path = _parse_url(url)
    if headers is None:
        headers = {}
    body = _to_bytes(data) if data is not None else None
    lines = [
        "%s %s HTTP/1.0" % (method.upper(), path),
        "Host: %s" % host,
        "Connection: close",
    ]
    has_length = False
    for key in headers:
        if str(key).lower() == "content-length":
            has_length = True
        lines.append("%s: %s" % (key, headers[key]))
    if body is not None and not has_length:
        lines.append("Content-Length: %d" % len(body))
    raw = ("\r\n".join(lines) + "\r\n\r\n").encode("utf-8")
    if body is not None:
        raw = raw + body

    addr = socket.getaddrinfo(host, port)[0][-1]
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if timeout is not None:
        sock.settimeout(timeout)
    try:
        sock.connect(addr)
        _send_all(sock, raw)
        resp = _read_all(sock)
    finally:
        try:
            sock.close()
        except Exception:
            pass

    split = resp.find(b"\r\n\r\n")
    if split < 0:
        raise OSError("bad response")
    head = resp[:split].split(b"\r\n")
    payload = resp[split + 4:]
    status = 0
    parts = head[0].split(b" ")
    if len(parts) >= 2:
        try:
            status = int(parts[1])
        except Exception:
            status = 0
    resp_headers = {}
    for line in head[1:]:
        idx = line.find(b":")
        if idx > 0:
            key = line[:idx].strip().lower().decode()
            val = line[idx + 1:].strip().decode()
            resp_headers[key] = val
    if "chunked" in resp_headers.get("transfer-encoding", "").lower():
        payload = _decode_chunked(payload)
    return Response(status, resp_headers, payload)


def get(url, headers=None, timeout=None):
    return request("GET", url, headers=headers, timeout=timeout)


def post(url, data=None, headers=None, timeout=None):
    return request("POST", url, data=data, headers=headers, timeout=timeout)


def put(url, data=None, headers=None, timeout=None):
    return request("PUT", url, data=data, headers=headers, timeout=timeout)


def delete(url, headers=None, timeout=None):
    return request("DELETE", url, headers=headers, timeout=timeout)
