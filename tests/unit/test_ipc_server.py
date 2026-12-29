"""Integration-style unit tests for LoopbackIpcServer over localhost sockets."""

from __future__ import annotations

import base64
import os
import socket
import struct
import threading

from scribe.ipc.protocol import IpcEnvelope, IpcMessageType
from scribe.ipc.server import LoopbackIpcServer, build_agent_ack_json


def _send_masked_text(sock: socket.socket, text: str) -> None:
    payload = text.encode("utf-8")
    mask_key = os.urandom(4)
    length = len(payload)
    if length < 126:
        header = bytes([0x81, 0x80 | length])
    elif length < 65536:
        header = struct.pack("!BBH", 0x81, 0x80 | 126, length)
    else:
        header = struct.pack("!BBQ", 0x81, 0x80 | 127, length)
    masked = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
    sock.sendall(header + mask_key + masked)


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("Unexpected EOF from loopback IPC server.")
        buf.extend(chunk)
    return bytes(buf)


def _read_server_text(sock: socket.socket) -> str:
    hdr = _recv_exact(sock, 2)
    length = hdr[1] & 0x7F
    if length == 126:
        length = struct.unpack("!H", _recv_exact(sock, 2))[0]
    elif length == 127:
        length = struct.unpack("!Q", _recv_exact(sock, 8))[0]
    return _recv_exact(sock, length).decode("utf-8")


def _connect_ws(port: int, *, token: str | None = None) -> socket.socket:
    sock = socket.create_connection(("127.0.0.1", port), timeout=3.0)
    ws_key = base64.b64encode(os.urandom(16)).decode("ascii")
    headers = [
        "GET / HTTP/1.1",
        f"Host: 127.0.0.1:{port}",
        "Upgrade: websocket",
        "Connection: Upgrade",
        f"Sec-WebSocket-Key: {ws_key}",
        "Sec-WebSocket-Version: 13",
    ]
    if token is not None:
        headers.append(f"Authorization: Bearer {token}")
    sock.sendall(("\r\n".join(headers) + "\r\n\r\n").encode("ascii"))

    resp = bytearray()
    while not resp.endswith(b"\r\n\r\n"):
        chunk = sock.recv(1)
        if not chunk:
            raise ConnectionError("Closed before HTTP upgrade completed.")
        resp.extend(chunk)
    assert resp.startswith(b"HTTP/1.1 101 ")
    return sock


def test_ipc_server_authenticates_broadcasts_status_and_receives_ack() -> None:
    server = LoopbackIpcServer(host="127.0.0.1", port=0, enabled_capabilities=("status",))
    server.start()
    try:
        sock = _connect_ws(server.bound_port, token=server.auth_token)
        try:
            hello = IpcEnvelope.from_json(_read_server_text(sock))
            assert hello.type is IpcMessageType.HELLO
            assert hello.payload["authenticated"] is True
            assert server.has_connected_agent() is True

            server.broadcast_status("listening", "mic active")
            status_env = IpcEnvelope.from_json(_read_server_text(sock))
            assert status_env.type is IpcMessageType.STATUS
            assert status_env.payload["state"] == "listening"

            received: list[IpcEnvelope] = []

            def _responder() -> None:
                env = IpcEnvelope.from_json(_read_server_text(sock))
                received.append(env)
                assert env.session_id is not None
                _send_masked_text(sock, build_agent_ack_json(env.session_id))

            t = threading.Thread(target=_responder, daemon=True)
            t.start()
            acked = server.send_transcript("sess-42", "run pytest", timeout_s=2.0)
            t.join(timeout=2.0)

            assert acked is True
            assert len(received) == 1
            assert received[0].type is IpcMessageType.TRANSCRIPT
            assert received[0].payload["text"] == "run pytest"
        finally:
            sock.close()
    finally:
        server.stop()


def test_ipc_server_rejects_unauthenticated_client_and_times_out_without_ack() -> None:
    server = LoopbackIpcServer(host="127.0.0.1", port=0)
    server.start()
    try:
        unauth = _connect_ws(server.bound_port, token=None)
        try:
            hello = IpcEnvelope.from_json(_read_server_text(unauth))
            assert hello.payload["authenticated"] is False
            assert server.has_connected_agent() is False

            bad_hello = IpcEnvelope.create(IpcMessageType.HELLO, {"token": "wrong"})
            _send_masked_text(unauth, bad_hello.to_json())
            err = IpcEnvelope.from_json(_read_server_text(unauth))
            assert err.type is IpcMessageType.ERROR
            assert err.payload["reason"] == "unauthorized"
            assert server.has_connected_agent() is False
        finally:
            unauth.close()

        silent = _connect_ws(server.bound_port, token=server.auth_token)
        try:
            _read_server_text(silent)
            assert server.send_transcript("sess-timeout", "hello", timeout_s=0.15) is False
        finally:
            silent.close()
    finally:
        server.stop()
