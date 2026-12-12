"""Wire format from PROTOCOL.md (proto 2). Shared by the service and tools/fakephone.

Every message: magic "PC" | type u8 | flags u8 | length u32 BE | payload.
"""

from __future__ import annotations

import json
import struct
import time
from enum import IntEnum
from typing import Callable, Iterator, NamedTuple

MAGIC = b"PC"
HEADER = struct.Struct(">2sBBI")
HEADER_SIZE = HEADER.size  # 8
MAX_PAYLOAD = 16 * 1024 * 1024
SEAL_OVERHEAD = 16  # the AEAD tag on every message after the handshake (PROTOCOL.md "Encryption")
# Before AUTH only small JSON messages are expected (PAIR_REQ, the largest, is well under 1 KiB): anything
# bigger ends the connection, so an unauthenticated peer cannot make either side buffer 16 MiB.
MAX_PAYLOAD_BEFORE_AUTH = 4096
DEFAULT_PORT = 7341
PROTO_VERSION = 2   # breaking changes only: a peer refuses any other value. 2 = pairing and AUTH before anything
PROTO_REV = 2       # additions both sides can ignore: 2 = CLIENT "rev", PAUSE/RESUME

FLAG_KEYFRAME = 0x01

_U64 = struct.Struct(">Q")


class MsgType(IntEnum):
    HELLO = 0x01
    FRAME = 0x02
    FORMAT = 0x03
    KEYFRAME_REQ = 0x10
    CLIENT = 0x11
    PAUSE = 0x12
    RESUME = 0x13
    PING = 0x20
    PONG = 0x21
    # Pairing and the per-connection proof (proto 2): before them the phone sends only HELLO, PING and PONG.
    PAIR_REQ = 0x30     # laptop -> phone
    PAIR_KEY = 0x31     # phone -> laptop
    PAIR_REVEAL = 0x32  # laptop -> phone
    PAIR_OK = 0x33      # phone -> laptop
    AUTH = 0x34         # laptop -> phone
    AUTH_OK = 0x35      # phone -> laptop
    REFUSED = 0x36      # phone -> laptop, then the phone closes


class ProtocolError(Exception):
    """Bad magic or oversize length: the receiver must close and reconnect."""


class Message(NamedTuple):
    type: int
    flags: int
    payload: bytes

    @property
    def keyframe(self) -> bool:
        return bool(self.flags & FLAG_KEYFRAME)


def monotonic_us() -> int:
    return time.monotonic_ns() // 1000


def pack(msg_type: int, payload: bytes = b"", flags: int = 0) -> bytes:
    if len(payload) > MAX_PAYLOAD:
        raise ValueError(f"payload too large: {len(payload)}")
    return HEADER.pack(MAGIC, msg_type, flags, len(payload)) + payload


def pack_json(msg_type: int, obj: dict) -> bytes:
    return pack(msg_type, json.dumps(obj, separators=(",", ":")).encode())


def pack_frame(pts_us: int, access_unit: bytes, keyframe: bool) -> bytes:
    return pack(MsgType.FRAME, _U64.pack(pts_us) + access_unit, FLAG_KEYFRAME if keyframe else 0)


def unpack_frame(payload: bytes) -> tuple[int, memoryview]:
    if len(payload) < _U64.size:
        raise ProtocolError("FRAME payload shorter than pts")
    return _U64.unpack_from(payload)[0], memoryview(payload)[_U64.size:]


MATRICES = ("bt709", "bt601")  # CLIENT "matrix" values (PROTOCOL.md)


def pack_ping(ts_us: int | None = None) -> bytes:
    return pack(MsgType.PING, _U64.pack(monotonic_us() if ts_us is None else ts_us))


def unpack_u64(payload: bytes) -> int:
    if len(payload) < _U64.size:
        raise ProtocolError("payload shorter than u64")
    return _U64.unpack_from(payload)[0]


def parse_json(payload: bytes) -> dict:
    try:
        obj = json.loads(payload.decode())
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ProtocolError(f"bad JSON payload: {e}") from e
    if not isinstance(obj, dict):
        raise ProtocolError("JSON payload is not an object")
    return obj


class MessageReader:
    """Incremental parser. Feed it whatever recv() returned; iterate complete messages.

    Partial messages stay buffered, so a socket timeout mid-message loses nothing.
    Unknown types are returned like any other; callers ignore them (PROTOCOL.md: skip).
    """

    def __init__(self, max_payload: int = MAX_PAYLOAD) -> None:
        self._buf = bytearray()
        self.max_payload = max_payload
        # Once the handshake is done (PROTOCOL.md "Encryption"): opener(type, flags, sealed payload) returns
        # the plain payload or raises ProtocolError. Set between two messages; it applies from the next one.
        self.opener: Callable[[int, int, bytes], bytes] | None = None

    def feed(self, data: bytes) -> None:
        self._buf += data

    def __iter__(self) -> Iterator[Message]:
        buf = self._buf
        pos = 0
        try:
            while len(buf) - pos >= HEADER_SIZE:
                magic, msg_type, flags, length = HEADER.unpack_from(buf, pos)
                if magic != MAGIC:
                    raise ProtocolError(f"bad magic {bytes(magic)!r}")
                if length > self.max_payload + (SEAL_OVERHEAD if self.opener else 0):
                    raise ProtocolError(f"length {length} over limit")
                end = pos + HEADER_SIZE + length
                if len(buf) < end:
                    break
                payload = bytes(buf[pos + HEADER_SIZE:end])
                pos = end
                if self.opener is not None:
                    payload = self.opener(msg_type, flags, payload)
                yield Message(msg_type, flags, payload)
        finally:
            del buf[:pos]

    @property
    def buffered(self) -> int:
        return len(self._buf)
