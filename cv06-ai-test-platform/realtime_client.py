from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
import ssl
import struct
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlparse


class RealtimeConnectionError(RuntimeError):
    pass


def build_realtime_url(api_base: str, model: str) -> str:
    parsed = urlparse(api_base.strip())
    if parsed.scheme not in {"http", "https", "ws", "wss"} or not parsed.netloc:
        raise ValueError("API Base must be an absolute OpenAI API URL.")
    scheme = "wss" if parsed.scheme in {"https", "wss"} else "ws"
    path = parsed.path.rstrip("/")
    if path.endswith("/realtime"):
        realtime_path = path
    else:
        realtime_path = path + "/realtime"
    return f"{scheme}://{parsed.netloc}{realtime_path}?model={quote(model, safe='')}"


def _recv_exact(sock: socket.socket, length: int) -> bytes:
    chunks: list[bytes] = []
    remaining = length
    while remaining:
        chunk = sock.recv(remaining)
        if not chunk:
            raise RealtimeConnectionError("Realtime WebSocket connection closed unexpectedly.")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _read_http_headers(sock: socket.socket) -> bytes:
    data = bytearray()
    while b"\r\n\r\n" not in data:
        chunk = sock.recv(4096)
        if not chunk:
            break
        data.extend(chunk)
        if len(data) > 128 * 1024:
            raise RealtimeConnectionError("Realtime handshake headers were too large.")
    return bytes(data)


def _proxy_for(host: str) -> tuple[str, int, str | None] | None:
    no_proxy = os.getenv("NO_PROXY") or os.getenv("no_proxy") or ""
    entries = [entry.strip().lower() for entry in no_proxy.split(",") if entry.strip()]
    lower_host = host.lower()
    if any(lower_host == entry or lower_host.endswith("." + entry.lstrip(".")) for entry in entries):
        return None
    proxy_url = os.getenv("HTTPS_PROXY") or os.getenv("https_proxy")
    if not proxy_url:
        return None
    parsed = urlparse(proxy_url if "://" in proxy_url else "http://" + proxy_url)
    if not parsed.hostname:
        return None
    auth = None
    if parsed.username is not None:
        credentials = f"{unquote(parsed.username)}:{unquote(parsed.password or '')}"
        auth = base64.b64encode(credentials.encode("utf-8")).decode("ascii")
    return parsed.hostname, parsed.port or 8080, auth


class WebSocketClient:
    def __init__(self, url: str, headers: dict[str, str], timeout: float = 180.0):
        self.url = url
        self.headers = headers
        self.timeout = timeout
        self.sock: socket.socket | None = None

    def connect(self) -> None:
        parsed = urlparse(self.url)
        if parsed.scheme not in {"ws", "wss"} or not parsed.hostname:
            raise RealtimeConnectionError("Invalid Realtime WebSocket URL.")
        port = parsed.port or (443 if parsed.scheme == "wss" else 80)
        proxy = _proxy_for(parsed.hostname) if parsed.scheme == "wss" else None
        if proxy:
            proxy_host, proxy_port, proxy_auth = proxy
            raw_sock = socket.create_connection((proxy_host, proxy_port), timeout=self.timeout)
            connect_headers = [
                f"CONNECT {parsed.hostname}:{port} HTTP/1.1",
                f"Host: {parsed.hostname}:{port}",
            ]
            if proxy_auth:
                connect_headers.append(f"Proxy-Authorization: Basic {proxy_auth}")
            raw_sock.sendall(("\r\n".join(connect_headers) + "\r\n\r\n").encode("ascii"))
            proxy_response = _read_http_headers(raw_sock).decode("iso-8859-1", errors="replace")
            if not proxy_response.startswith("HTTP/1.1 200") and not proxy_response.startswith("HTTP/1.0 200"):
                raw_sock.close()
                raise RealtimeConnectionError(f"HTTPS proxy CONNECT failed: {proxy_response.splitlines()[0]}")
        else:
            raw_sock = socket.create_connection((parsed.hostname, port), timeout=self.timeout)

        if parsed.scheme == "wss":
            context = ssl.create_default_context()
            sock = context.wrap_socket(raw_sock, server_hostname=parsed.hostname)
        else:
            sock = raw_sock
        sock.settimeout(self.timeout)

        websocket_key = base64.b64encode(os.urandom(16)).decode("ascii")
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        host_header = parsed.hostname if port in {80, 443} else f"{parsed.hostname}:{port}"
        request_headers = [
            f"GET {path} HTTP/1.1",
            f"Host: {host_header}",
            "Upgrade: websocket",
            "Connection: Upgrade",
            f"Sec-WebSocket-Key: {websocket_key}",
            "Sec-WebSocket-Version: 13",
        ]
        request_headers.extend(f"{name}: {value}" for name, value in self.headers.items())
        sock.sendall(("\r\n".join(request_headers) + "\r\n\r\n").encode("utf-8"))
        response = _read_http_headers(sock).decode("iso-8859-1", errors="replace")
        status_line = response.splitlines()[0] if response else "No response"
        if " 101 " not in status_line:
            sock.close()
            raise RealtimeConnectionError(f"Realtime WebSocket handshake failed: {status_line}")
        expected_accept = base64.b64encode(
            hashlib.sha1((websocket_key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
        ).decode("ascii")
        header_map: dict[str, str] = {}
        for line in response.split("\r\n")[1:]:
            if ":" in line:
                name, value = line.split(":", 1)
                header_map[name.strip().lower()] = value.strip()
        if header_map.get("sec-websocket-accept") != expected_accept:
            sock.close()
            raise RealtimeConnectionError("Realtime WebSocket handshake validation failed.")
        self.sock = sock

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        if self.sock is None:
            raise RealtimeConnectionError("Realtime WebSocket is not connected.")
        first = 0x80 | opcode
        length = len(payload)
        if length < 126:
            header = bytes([first, 0x80 | length])
        elif length <= 0xFFFF:
            header = bytes([first, 0x80 | 126]) + struct.pack("!H", length)
        else:
            header = bytes([first, 0x80 | 127]) + struct.pack("!Q", length)
        mask = os.urandom(4)
        masked = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
        self.sock.sendall(header + mask + masked)

    def send_json(self, event: dict[str, Any]) -> None:
        self._send_frame(0x1, json.dumps(event, ensure_ascii=False).encode("utf-8"))

    def receive_text(self) -> str:
        if self.sock is None:
            raise RealtimeConnectionError("Realtime WebSocket is not connected.")
        fragments = bytearray()
        message_opcode: int | None = None
        while True:
            first, second = _recv_exact(self.sock, 2)
            final = bool(first & 0x80)
            opcode = first & 0x0F
            masked = bool(second & 0x80)
            length = second & 0x7F
            if length == 126:
                length = struct.unpack("!H", _recv_exact(self.sock, 2))[0]
            elif length == 127:
                length = struct.unpack("!Q", _recv_exact(self.sock, 8))[0]
            mask = _recv_exact(self.sock, 4) if masked else b""
            payload = _recv_exact(self.sock, length) if length else b""
            if masked:
                payload = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
            if opcode == 0x8:
                code = struct.unpack("!H", payload[:2])[0] if len(payload) >= 2 else None
                reason = payload[2:].decode("utf-8", errors="replace") if len(payload) > 2 else ""
                raise RealtimeConnectionError(f"Realtime WebSocket closed (code={code}, reason={reason}).")
            if opcode == 0x9:
                self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:
                continue
            if opcode in {0x1, 0x2}:
                message_opcode = opcode
                fragments.extend(payload)
            elif opcode == 0x0:
                if message_opcode is None:
                    raise RealtimeConnectionError("Unexpected WebSocket continuation frame.")
                fragments.extend(payload)
            else:
                continue
            if final:
                if message_opcode != 0x1:
                    fragments.clear()
                    message_opcode = None
                    continue
                return fragments.decode("utf-8")

    def receive_json(self) -> dict[str, Any]:
        try:
            return json.loads(self.receive_text())
        except json.JSONDecodeError as exc:
            raise RealtimeConnectionError("Realtime server returned invalid JSON.") from exc

    def close(self) -> None:
        if self.sock is None:
            return
        try:
            self._send_frame(0x8, struct.pack("!H", 1000))
        except Exception:
            pass
        try:
            self.sock.close()
        finally:
            self.sock = None

    def __enter__(self) -> "WebSocketClient":
        self.connect()
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self.close()


def connect_realtime(api_base: str, api_key: str, model: str, timeout: float = 180.0) -> WebSocketClient:
    return WebSocketClient(
        build_realtime_url(api_base, model),
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=timeout,
    )
