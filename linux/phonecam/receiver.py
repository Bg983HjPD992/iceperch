"""Connects to the phone, speaks PROTOCOL.md, and feeds access units into a live branch.

One thread. Each connection gets a fresh LiveBranch; when the connection ends the branch is
closed and the output pipeline holds the last frame, then shows the placeholder.
"""

from __future__ import annotations

import logging
import socket
import threading
import time
from dataclasses import dataclass, field
from urllib.parse import urlparse

from . import protocol as P
from .pipeline import OutputPipeline

log = logging.getLogger("phonecam.receiver")

LIVENESS_S = 2.0          # PROTOCOL.md: no FRAME for 2 s -> link dead
PING_INTERVAL_S = 1.0     # laptop -> phone PING, for round-trip time (PROTOCOL.md: either side may PING)
CONNECT_TIMEOUT_S = 1.0
BACKOFF_S = (0.25, 0.5, 1.0)  # capped at 1 s so video is back within the 3 s milestone target
RECV_SIZE = 256 * 1024


@dataclass
class Stats:
    state: str = "waiting"         # waiting | connected
    connects: int = 0
    frames: int = 0
    keyframes: int = 0
    bytes: int = 0
    gated_frames: int = 0          # dropped while waiting for a keyframe
    rtt_ms: float | None = None
    phone: dict = field(default_factory=dict)
    connected_at: float | None = None
    last_error: str = ""


def parse_target(target: str) -> tuple[str, int]:
    u = urlparse(target)
    if u.scheme != "tcp" or not u.hostname:
        raise ValueError(f"unsupported --connect target {target!r} (v1 supports tcp://host:port)")
    return u.hostname, u.port or P.DEFAULT_PORT


class Receiver(threading.Thread):
    def __init__(self, target: str, output: OutputPipeline) -> None:
        super().__init__(daemon=True, name="receiver")
        self.host, self.port = parse_target(target)
        self.output = output
        self.stats = Stats()
        self._stopping = threading.Event()
        self._sock: socket.socket | None = None

    def stop(self) -> None:
        self._stopping.set()
        sock = self._sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def run(self) -> None:
        attempt = 0
        announced_wait = False
        while not self._stopping.is_set():
            try:
                sock = socket.create_connection((self.host, self.port), timeout=CONNECT_TIMEOUT_S)
            except OSError as e:
                if not announced_wait:
                    log.info("waiting for phone at %s:%d (%s)", self.host, self.port, e.strerror or e)
                    announced_wait = True
                self._stopping.wait(BACKOFF_S[min(attempt, len(BACKOFF_S) - 1)])
                attempt += 1
                continue
            attempt = 0
            announced_wait = False
            try:
                self._session(sock)
            except (OSError, P.ProtocolError, TimeoutError) as e:
                self.stats.last_error = str(e)
                if not self._stopping.is_set():
                    log.info("connection ended: %s", e)
            finally:
                self._sock = None
                sock.close()
                self.stats.state = "waiting"
                self.stats.connected_at = None
                self.stats.rtt_ms = None
            if not self._stopping.is_set():
                self._stopping.wait(BACKOFF_S[0])

    def _session(self, sock: socket.socket) -> None:
        self._sock = sock
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.settimeout(0.5)
        reader = P.MessageReader()

        hello = self._await_hello(sock, reader)
        if hello.get("proto") != P.PROTO_VERSION:
            raise P.ProtocolError(f"phone speaks proto {hello.get('proto')}, we speak {P.PROTO_VERSION}")
        log.info("connected to %s (%s, app %s): %s %sx%s@%s", hello.get("device"), hello.get("camera"),
                 hello.get("app"), hello.get("codec"), hello.get("width"), hello.get("height"), hello.get("fps"))
        self.stats.state = "connected"
        self.stats.connects += 1
        self.stats.phone = hello
        self.stats.connected_at = time.monotonic()

        branch = self.output.open_branch(hello)
        try:
            sock.sendall(P.pack(P.MsgType.KEYFRAME_REQ))
            self._stream(sock, reader, branch)
        finally:
            branch.close()

    def _await_hello(self, sock: socket.socket, reader: P.MessageReader) -> dict:
        deadline = time.monotonic() + LIVENESS_S
        while time.monotonic() < deadline and not self._stopping.is_set():
            if not self._recv(sock, reader):
                continue
            for msg in reader:
                if msg.type != P.MsgType.HELLO:
                    raise P.ProtocolError(f"first message was type {msg.type:#x}, not HELLO")
                return P.parse_json(msg.payload)
        raise TimeoutError("no HELLO from phone")

    def _stream(self, sock: socket.socket, reader: P.MessageReader, branch) -> None:
        last_frame = time.monotonic()
        next_ping = last_frame + PING_INTERVAL_S
        waiting_for_key = True
        while not self._stopping.is_set():
            if time.monotonic() >= next_ping:
                sock.sendall(P.pack_ping())
                next_ping = time.monotonic() + PING_INTERVAL_S
            got = self._recv(sock, reader)
            for msg in reader if got else ():
                if msg.type == P.MsgType.FRAME:
                    last_frame = time.monotonic()
                    _pts_us, au = P.unpack_frame(msg.payload)
                    if waiting_for_key:
                        if not msg.keyframe:
                            self.stats.gated_frames += 1
                            continue
                        waiting_for_key = False
                    self.stats.frames += 1
                    self.stats.keyframes += msg.keyframe
                    self.stats.bytes += len(au)
                    if not branch.push(au, msg.keyframe):
                        raise ConnectionError(f"live branch retired ({branch.retire_reason or 'push failed'})")
                elif msg.type == P.MsgType.PING:
                    sock.sendall(P.pack(P.MsgType.PONG, msg.payload))
                elif msg.type == P.MsgType.PONG:
                    self.stats.rtt_ms = (P.monotonic_us() - P.unpack_u64(msg.payload)) / 1000
                elif msg.type == P.MsgType.FORMAT:
                    fmt = P.parse_json(msg.payload)
                    log.info("phone format change: %s %sx%s@%s", fmt.get("camera"), fmt.get("width"),
                             fmt.get("height"), fmt.get("fps"))
                    self.stats.phone = {**self.stats.phone, **fmt}  # same JSON as HELLO; keep any field a phone omits
                    waiting_for_key = True  # PROTOCOL.md: next FRAME is a keyframe; gate anyway
                elif msg.type == P.MsgType.HELLO:
                    raise P.ProtocolError("unexpected second HELLO")
                # Unknown types: already read and discarded by the reader (PROTOCOL.md).
            if time.monotonic() - last_frame >= LIVENESS_S:
                raise TimeoutError(f"no FRAME for {LIVENESS_S:.0f} s")

    def _recv(self, sock: socket.socket, reader: P.MessageReader) -> bool:
        try:
            data = sock.recv(RECV_SIZE)
        except socket.timeout:
            return False
        if not data:
            raise ConnectionError("phone closed the connection")
        reader.feed(data)
        return True
