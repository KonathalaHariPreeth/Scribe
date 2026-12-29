"""Thread-safe loopback WebSocket IPC server implementing AgentBridge."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import socket
import struct
import threading
from dataclasses import dataclass

from scribe.ipc.protocol import (
    IpcEnvelope,
    IpcMessageType,
    IpcProtocolError,
    assert_loopback_host,
    generate_session_token,
    verify_bearer_token,
)

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
OP_TEXT = 0x1
OP_CLOSE = 0x8
OP_PING = 0x9
OP_PONG = 0xA


@dataclass
class _ClientConn:
    conn: socket.socket
    lock: threading.Lock
    authenticated: bool = False


class LoopbackIpcServer:
    """Minimal loopback-only WebSocket server for local agent routing and status events."""

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 8765,
        auth_token: str | None = None,
        enabled_capabilities: tuple[str, ...] = ("status",),
    ) -> None:
        self._host = assert_loopback_host(host)
        self._port = int(port)
        self._auth_token = auth_token or generate_session_token()
        self._enabled_capabilities = tuple(enabled_capabilities)

        self._sock: socket.socket | None = None
        self._accept_thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._clients_lock = threading.Lock()
        self._clients: list[_ClientConn] = []

        self._ack_lock = threading.Lock()
        self._pending_acks: dict[str, threading.Event] = {}
        self._acked_sessions: set[str] = set()

    @property
    def bound_port(self) -> int:
        if self._sock is None:
            return self._port
        addr = self._sock.getsockname()
        return int(addr[1])

    @property
    def auth_token(self) -> str:
        return self._auth_token

    def start(self) -> None:
        if self._sock is not None:
            return
        self._stop_event.clear()
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((self._host, self._port))
        srv.listen(8)
        srv.settimeout(0.25)
        self._sock = srv

        self._accept_thread = threading.Thread(
            target=self._accept_loop,
            name="scribe-ipc-accept",
            daemon=True,
        )
        self._accept_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        srv = self._sock
        self._sock = None
        if srv is not None:
            with contextlib.suppress(OSError):
                srv.close()

        if self._accept_thread is not None and self._accept_thread.is_alive():
            self._accept_thread.join(timeout=2.0)
        self._accept_thread = None

        with self._clients_lock:
            clients = list(self._clients)
            self._clients.clear()
        for client in clients:
            with contextlib.suppress(OSError):
                client.conn.close()

    def has_connected_agent(self) -> bool:
        with self._clients_lock:
            return any(c.authenticated for c in self._clients)

    def broadcast_status(self, state: str, detail: str = "") -> None:
        if "status" not in self._enabled_capabilities:
            return
        env = IpcEnvelope.create(
            IpcMessageType.STATUS,
            {"state": state, "detail": detail},
        )
        self._broadcast_json(env.to_json())

    def send_transcript(self, session_id: str, text: str, *, timeout_s: float = 2.0) -> bool:
        event = threading.Event()
        with self._ack_lock:
            self._acked_sessions.discard(session_id)
            self._pending_acks[session_id] = event

        env = IpcEnvelope.create(
            IpcMessageType.TRANSCRIPT,
            {"text": text},
            session_id=session_id,
        )
        sent_any = self._broadcast_json(env.to_json())
        if not sent_any:
            with self._ack_lock:
                self._pending_acks.pop(session_id, None)
            return False

        acked = event.wait(timeout=max(0.05, timeout_s))
        with self._ack_lock:
            self._pending_acks.pop(session_id, None)
            if acked:
                self._acked_sessions.discard(session_id)
        return acked

    def _broadcast_json(self, payload: str) -> bool:
        frame = _encode_ws_text_frame(payload)
        sent_any = False
        dead: list[_ClientConn] = []
        with self._clients_lock:
            targets = [c for c in self._clients if c.authenticated]
        for client in targets:
            try:
                with client.lock:
                    client.conn.sendall(frame)
                sent_any = True
            except OSError:
                dead.append(client)
        if dead:
            self._remove_clients(dead)
        return sent_any

    def _remove_clients(self, dead: list[_ClientConn]) -> None:
        dead_ids = {id(c) for c in dead}
        with self._clients_lock:
            self._clients = [c for c in self._clients if id(c) not in dead_ids]
        for client in dead:
            with contextlib.suppress(OSError):
                client.conn.close()

    def _accept_loop(self) -> None:
        srv = self._sock
        if srv is None:
            return
        while not self._stop_event.is_set():
            try:
                conn, _addr = srv.accept()
            except TimeoutError:
                continue
            except OSError:
                break

            t = threading.Thread(
                target=self._client_loop,
                args=(conn,),
                name="scribe-ipc-client",
                daemon=True,
            )
            t.start()

    def _client_loop(self, conn: socket.socket) -> None:
        client = _ClientConn(conn=conn, lock=threading.Lock(), authenticated=False)
        try:
            conn.settimeout(5.0)
            headers, header_authed = _perform_ws_handshake(conn, self._auth_token)
            del headers
            client.authenticated = header_authed

            with self._clients_lock:
                self._clients.append(client)

            hello = IpcEnvelope.create(
                IpcMessageType.HELLO,
                {
                    "authenticated": client.authenticated,
                    "capabilities": list(self._enabled_capabilities),
                },
            )
            with client.lock:
                conn.sendall(_encode_ws_text_frame(hello.to_json()))

            conn.settimeout(0.5)
            while not self._stop_event.is_set():
                try:
                    opcode, data = _read_ws_frame(conn)
                except TimeoutError:
                    continue
                if opcode is None or opcode == OP_CLOSE:
                    break
                if opcode == OP_PING:
                    with client.lock:
                        conn.sendall(_encode_ws_control_frame(OP_PONG, data))
                    continue
                if opcode == OP_TEXT:
                    self._handle_client_text(client, data.decode("utf-8", errors="replace"))
        except Exception:
            pass
        finally:
            self._remove_clients([client])

    def _handle_client_text(self, client: _ClientConn, raw: str) -> None:
        try:
            env = IpcEnvelope.from_json(raw)
        except IpcProtocolError:
            err = IpcEnvelope.create(IpcMessageType.ERROR, {"reason": "invalid_frame"})
            try:
                with client.lock:
                    client.conn.sendall(_encode_ws_text_frame(err.to_json()))
            except OSError:
                pass
            return

        if env.type is IpcMessageType.HELLO:
            token = env.payload.get("token")
            if isinstance(token, str) and verify_bearer_token(token, self._auth_token):
                client.authenticated = True
                reply = IpcEnvelope.create(
                    IpcMessageType.HELLO,
                    {"authenticated": True, "capabilities": list(self._enabled_capabilities)},
                )
            else:
                reply = IpcEnvelope.create(IpcMessageType.ERROR, {"reason": "unauthorized"})
            try:
                with client.lock:
                    client.conn.sendall(_encode_ws_text_frame(reply.to_json()))
            except OSError:
                pass
            return

        if not client.authenticated:
            return

        if env.type is IpcMessageType.ACK and env.session_id:
            with self._ack_lock:
                ev = self._pending_acks.get(env.session_id)
                if ev is not None:
                    ev.set()


def _recv_exact(conn: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = conn.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("EOF while reading socket.")
        buf.extend(chunk)
    return bytes(buf)


def _perform_ws_handshake(conn: socket.socket, expected_token: str) -> tuple[dict[str, str], bool]:
    raw = bytearray()
    while b"\r\n\r\n" not in raw:
        chunk = conn.recv(1024)
        if not chunk:
            raise ConnectionError("Closed before HTTP upgrade completed.")
        raw.extend(chunk)
        if len(raw) > 16384:
            raise ValueError("HTTP handshake headers too large.")

    header_block, _, _ = raw.partition(b"\r\n\r\n")
    lines = header_block.decode("iso-8859-1").split("\r\n")
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()

    ws_key = headers.get("sec-websocket-key")
    if not ws_key:
        conn.sendall(b"HTTP/1.1 400 Bad Request\r\n\r\n")
        raise ValueError("Missing Sec-WebSocket-Key.")

    accept_raw = hashlib.sha1((ws_key + WS_GUID).encode("ascii")).digest()
    accept_b64 = base64.b64encode(accept_raw).decode("ascii")
    response = (
        "HTTP/1.1 101 Switching Protocols\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        f"Sec-WebSocket-Accept: {accept_b64}\r\n\r\n"
    ).encode("ascii")
    conn.sendall(response)

    auth_header = headers.get("authorization")
    authed = verify_bearer_token(auth_header, expected_token)
    return headers, authed


def _read_ws_frame(conn: socket.socket) -> tuple[int | None, bytes]:
    hdr = _recv_exact(conn, 2)
    b0, b1 = hdr[0], hdr[1]
    opcode = b0 & 0x0F
    masked = bool(b1 & 0x80)
    length = b1 & 0x7F

    if length == 126:
        length = struct.unpack("!H", _recv_exact(conn, 2))[0]
    elif length == 127:
        length = struct.unpack("!Q", _recv_exact(conn, 8))[0]

    mask_key = _recv_exact(conn, 4) if masked else b""
    payload = _recv_exact(conn, length) if length else b""

    if masked:
        unmasked = bytearray(payload)
        for i in range(len(unmasked)):
            unmasked[i] ^= mask_key[i % 4]
        payload = bytes(unmasked)

    return opcode, payload


def _encode_ws_control_frame(opcode: int, payload: bytes) -> bytes:
    header = bytes([0x80 | (opcode & 0x0F), len(payload)])
    return header + payload


def _encode_ws_text_frame(text: str) -> bytes:
    data = text.encode("utf-8")
    length = len(data)
    if length < 126:
        header = bytes([0x81, length])
    elif length < 65536:
        header = struct.pack("!BBH", 0x81, 126, length)
    else:
        header = struct.pack("!BBQ", 0x81, 127, length)
    return header + data


def build_agent_ack_json(session_id: str) -> str:
    """Helper for tests and local agent clients to serialize an ACK frame."""
    return IpcEnvelope.create(IpcMessageType.ACK, {"ok": True}, session_id=session_id).to_json()
