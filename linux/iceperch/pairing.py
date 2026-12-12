"""Pairing and the per-connection proof (PROTOCOL.md "Pairing and authentication", proto 2).

The handshake functions are shared by the service, tools/fakephone and ios/tools/phoneprobe, and match
ios/IceperchKit's Pairing.swift byte for byte (test vectors in tests/test_pairing.py and PairingTests.swift).

- Pairing: X25519 between the laptop and the phone, with the laptop committing to its public value first, so a
  go-between cannot steer the 6-digit code. Both sides derive the code and the key from the shared secret and
  a transcript of everything said. The key is never sent.
- Every connection: HMAC-SHA256 challenge and response over both sides' fresh nonces, before the phone says
  anything about itself or sends any video.

X25519 needs the `cryptography` package (python3-cryptography on Ubuntu); only `x25519()` and
`generate_keypair()` use it, so the rest (and `iceperch status`) work without it.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import math
import os
import re
import secrets
import socket
import struct
import tempfile
import threading
import time
import unicodedata
from typing import Callable

from . import protocol as P

log = logging.getLogger("iceperch.pairing")

NONCE_LEN = 32
KEY_LEN = 32
ID_HEX_LEN = 32          # ids are 16 random bytes, lowercase hex
NAME_MAX = 63            # characters of a laptop name shown on the phone

_ID_RE = re.compile(r"[0-9a-f]{32}")
_HEX_RE = re.compile(r"[0-9a-f]*")


HANDSHAKE_STEP_S = 2.0   # each answer in the handshake must come within this
PAIR_WAIT_S = 185.0      # for the user to compare codes and tap Pair (the phone gives up after 180 s)
PAIR_WINDOW_S = 300.0    # pairing is allowed this long after the user clicks Pair (or runs `iceperch pair`)


class PairingError(P.ProtocolError):
    """A pairing or authentication message that is malformed or does not check out."""


class NeedsUpdate(PairingError):
    """The other side speaks another proto. `which` is the side to update: "phone" or "laptop"."""

    def __init__(self, which: str, message: str) -> None:
        super().__init__(message)
        self.which = which


class Refused(PairingError):
    """REFUSED from the phone: busy, declined, timeout, unknown, bad-mac, proto."""

    def __init__(self, reason: str, retry_s: float | None = None) -> None:
        self.reason, self.retry_s = reason, retry_s
        super().__init__(REFUSED_TEXT.get(reason, f"the iPhone refused the connection ({reason})"))


class WaitBeforePairing(PairingError):
    """Pairing attempts with this laptop ended early several times (the laptop's own attempt limit)."""

    def __init__(self, message: str, retry_s: float) -> None:
        super().__init__(message)
        self.retry_s = retry_s


class NeedsPairing(PairingError):
    """A phone this laptop has no working key for: pairing waits for the user to allow it here (the
    notification's Pair button, or `iceperch pair`). The laptop never starts pairing on its own."""

    def __init__(self, phone_id: str) -> None:
        super().__init__(NEEDS_PAIRING)
        self.phone_id = phone_id


NEEDS_PAIRING = ("an iPhone wants to pair with this computer: click Pair in the notification, "
                 "or run `iceperch pair`")
REFUSED_TEXT = {
    "busy": "the iPhone is already showing a pairing prompt; trying again shortly",
    "declined": "pairing was cancelled on the iPhone",
    "timeout": "nobody tapped Pair on the iPhone in time",
    "unknown": "the iPhone doesn't know this computer (it was forgotten there)",
    "bad-mac": "the iPhone's key for this computer doesn't match",
    "proto": "the Iceperch app on the iPhone is newer than this computer's Iceperch: update it (iceperch.com/linux)",
}
PHONE_TOO_OLD = "the Iceperch app on the iPhone is too old for this computer: update it from the App Store"
LAPTOP_TOO_OLD = "the Iceperch app on the iPhone is newer than this computer's Iceperch: update it (iceperch.com/linux)"


# -- encoding ------------------------------------------------------------------

def enc(field: bytes) -> bytes:
    """Length-prefixed field (u16 BE length + bytes), so concatenations are unambiguous."""
    if len(field) > 0xFFFF:
        raise ValueError("field too long")
    return struct.pack(">H", len(field)) + field


def new_id() -> str:
    return secrets.token_hex(16)


def new_nonce() -> bytes:
    return secrets.token_bytes(NONCE_LEN)


def check_id(value) -> str:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):  # fullmatch: "$" allows a trailing "\n"
        raise PairingError("bad id")
    return value


def from_hex(value, length: int, what: str) -> bytes:
    """Exactly `length` bytes as lowercase hex (bytes.fromhex alone accepts spaces and capitals)."""
    if not isinstance(value, str) or len(value) != 2 * length or not _HEX_RE.fullmatch(value):
        raise PairingError(f"bad {what}")
    return bytes.fromhex(value)


def clean_name(name) -> str:
    """A laptop name fit to show on the phone: printable characters only, at most NAME_MAX of them."""
    if not isinstance(name, str):
        return "computer"
    kept = "".join(c for c in name if unicodedata.category(c)[0] not in "CZ" or c == " ")
    kept = " ".join(kept.split())[:NAME_MAX]
    return kept or "computer"


def laptop_name() -> str:
    return clean_name(socket.gethostname())


# -- crypto --------------------------------------------------------------------

def hkdf_sha256(ikm: bytes, salt: bytes, info: bytes, length: int) -> bytes:
    """RFC 5869 HKDF with SHA-256."""
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    out, block, counter = b"", b"", 1
    while len(out) < length:
        block = hmac.new(prk, block + info + bytes([counter]), hashlib.sha256).digest()
        out += block
        counter += 1
    return out[:length]


def generate_keypair() -> tuple[bytes, bytes]:
    """(private, public) raw 32-byte X25519 keys."""
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, PublicFormat

    key = X25519PrivateKey.generate()
    private = key.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
    public = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return private, public


def public_from_private(private: bytes) -> bytes:
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    return X25519PrivateKey.from_private_bytes(private).public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)


def x25519(private: bytes, peer_public: bytes) -> bytes:
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey

    try:
        shared = X25519PrivateKey.from_private_bytes(private).exchange(X25519PublicKey.from_public_bytes(peer_public))
    except ValueError as e:  # e.g. a low-order point: all-zero shared secret
        raise PairingError(f"bad public key: {e}") from None
    return shared


def commitment(laptop_pub: bytes, laptop_nonce: bytes) -> bytes:
    """The laptop's PAIR_REQ commits to its public value before it sees the phone's."""
    return hashlib.sha256(b"iceperch-commit-1" + enc(laptop_pub) + enc(laptop_nonce)).digest()


def transcript(*, phone_id: str, laptop_id: str, name: str, phone_nonce: bytes, laptop_nonce: bytes,
               laptop_pub: bytes, phone_pub: bytes) -> bytes:
    return hashlib.sha256(
        b"iceperch-pair-1" + enc(phone_id.encode()) + enc(laptop_id.encode()) + enc(name.encode())
        + enc(phone_nonce) + enc(laptop_nonce) + enc(laptop_pub) + enc(phone_pub)
    ).digest()


def pair_code(shared: bytes, transcript_hash: bytes) -> str:
    """The 6-digit code both sides show (as "482 193": see `spaced`)."""
    n = int.from_bytes(hkdf_sha256(shared, transcript_hash, b"iceperch code", 4), "big")
    return f"{n % 1_000_000:06d}"


def spaced(code: str) -> str:
    """"482193" -> "482 193", for reading and comparing."""
    return f"{code[:3]} {code[3:]}" if len(code) == 6 else code


def pair_key(shared: bytes, transcript_hash: bytes) -> bytes:
    return hkdf_sha256(shared, transcript_hash, b"iceperch key", KEY_LEN)


def pair_ok_mac(key: bytes, transcript_hash: bytes) -> bytes:
    """PAIR_OK: the phone shows it derived the same key (and that the user tapped Pair)."""
    return hmac.new(key, b"iceperch-pair-ok" + transcript_hash, hashlib.sha256).digest()


def auth_mac(key: bytes, role: str, *, phone_id: str, laptop_id: str, phone_nonce: bytes,
             laptop_nonce: bytes) -> bytes:
    """AUTH (role "laptop") and AUTH_OK (role "phone"). Different labels, so neither can be replayed as
    the other."""
    if role not in ("laptop", "phone"):
        raise ValueError(role)
    msg = (f"iceperch-auth-{role}".encode() + enc(phone_id.encode()) + enc(laptop_id.encode())
           + enc(phone_nonce) + enc(laptop_nonce))
    return hmac.new(key, msg, hashlib.sha256).digest()


def macs_equal(a: bytes, b: bytes) -> bool:
    return hmac.compare_digest(a, b)


class LaptopPairing:
    """The laptop's side of one pairing exchange: PAIR_REQ, then PAIR_REVEAL once PAIR_KEY came."""

    def __init__(self, *, laptop_id: str, name: str, phone_id: str, phone_nonce: bytes) -> None:
        self.laptop_id, self.name, self.phone_id, self.phone_nonce = laptop_id, name, phone_id, phone_nonce
        self.private, self.public = generate_keypair()
        self.nonce = new_nonce()
        self.code: str | None = None
        self.key: bytes | None = None
        self.transcript: bytes | None = None

    def request(self) -> dict:
        return {"proto": 2, "id": self.laptop_id, "name": self.name,
                "commit": commitment(self.public, self.nonce).hex()}

    def reveal(self, pair_key_msg: dict) -> dict:
        """Takes PAIR_KEY, works out the code and key, returns PAIR_REVEAL."""
        phone_pub = from_hex(pair_key_msg.get("pub"), 32, "public key")
        shared = x25519(self.private, phone_pub)
        self.transcript = transcript(phone_id=self.phone_id, laptop_id=self.laptop_id, name=self.name,
                                     phone_nonce=self.phone_nonce, laptop_nonce=self.nonce,
                                     laptop_pub=self.public, phone_pub=phone_pub)
        self.code = pair_code(shared, self.transcript)
        self.key = pair_key(shared, self.transcript)
        return {"pub": self.public.hex(), "nonce": self.nonce.hex()}

    def confirm(self, pair_ok_msg: dict) -> bytes:
        """Checks PAIR_OK; returns the key to keep."""
        mac = from_hex(pair_ok_msg.get("mac"), 32, "mac")
        if self.key is None or not macs_equal(mac, pair_ok_mac(self.key, self.transcript)):
            raise PairingError("the phone's PAIR_OK does not match: not pairing")
        return self.key


class PhonePairing:
    """The phone's side of one pairing exchange (tools/fakephone; the app does the same in Swift)."""

    def __init__(self, *, phone_id: str, phone_nonce: bytes, request: dict) -> None:
        self.phone_id, self.phone_nonce = phone_id, phone_nonce
        if request.get("proto") != 2:
            raise PairingError(f"laptop speaks proto {request.get('proto')}")
        self.laptop_id = check_id(request.get("id"))
        raw = request.get("name")
        if not isinstance(raw, str) or not 0 < len(raw.encode()) <= 255:
            raise PairingError("bad name")
        self.raw_name = raw                 # bound into the transcript as sent
        self.name = clean_name(raw)         # what the prompt shows
        self.commit = from_hex(request.get("commit"), 32, "commitment")
        self.private, self.public = generate_keypair()
        self.code: str | None = None
        self.key: bytes | None = None
        self.transcript: bytes | None = None

    def key_message(self) -> dict:
        return {"pub": self.public.hex()}

    def reveal(self, reveal_msg: dict) -> str:
        """Checks PAIR_REVEAL against the commitment; returns the code to show."""
        laptop_pub = from_hex(reveal_msg.get("pub"), 32, "public key")
        laptop_nonce = from_hex(reveal_msg.get("nonce"), NONCE_LEN, "nonce")
        if not macs_equal(commitment(laptop_pub, laptop_nonce), self.commit):
            raise PairingError("PAIR_REVEAL does not match the PAIR_REQ commitment")
        shared = x25519(self.private, laptop_pub)
        self.transcript = transcript(phone_id=self.phone_id, laptop_id=self.laptop_id, name=self.raw_name,
                                     phone_nonce=self.phone_nonce, laptop_nonce=laptop_nonce,
                                     laptop_pub=laptop_pub, phone_pub=self.public)
        self.code = pair_code(shared, self.transcript)
        self.key = pair_key(shared, self.transcript)
        return self.code

    def ok_message(self) -> dict:
        return {"mac": pair_ok_mac(self.key, self.transcript).hex()}


# -- the laptop's whole handshake -------------------------------------------------

def traffic_keys(key: bytes, *, phone_id: str, laptop_id: str, phone_nonce: bytes,
                 laptop_nonce: bytes) -> tuple[bytes, bytes]:
    """(phone → laptop, laptop → phone) keys for one connection (PROTOCOL.md "Encryption"): from the pairing
    key and this connection's AUTH nonces, so every connection has its own."""
    ids = enc(phone_id.encode()) + enc(laptop_id.encode())
    salt = phone_nonce + laptop_nonce
    return (hkdf_sha256(key, salt, b"iceperch-traffic-phone" + ids, KEY_LEN),
            hkdf_sha256(key, salt, b"iceperch-traffic-laptop" + ids, KEY_LEN))


def _nonce(counter: int) -> bytes:
    return b"\0\0\0\0" + struct.pack(">Q", counter)


class Sealer:
    """Seals whole messages in send order: ChaCha20-Poly1305, nonce = message counter, the header (with the
    sealed length) as associated data."""

    def __init__(self, key: bytes) -> None:
        from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
        self._aead = ChaCha20Poly1305(key)
        self.counter = 0

    def seal(self, data: bytes) -> bytes:
        out, pos = [], 0
        while pos < len(data):  # one or more whole messages
            magic, msg_type, flags, length = P.HEADER.unpack_from(data, pos)
            body = data[pos + P.HEADER_SIZE:pos + P.HEADER_SIZE + length]
            if len(body) != length:
                raise ValueError("seal: not a whole message")
            header = P.HEADER.pack(magic, msg_type, flags, length + P.SEAL_OVERHEAD)
            out += [header, self._aead.encrypt(_nonce(self.counter), body, header)]
            self.counter += 1
            pos += P.HEADER_SIZE + length
        return b"".join(out)


class Opener:
    """MessageReader.opener: the receiving half of Sealer. Any failure (a changed, dropped, replayed or
    reordered message) raises ProtocolError, and the connection is closed."""

    def __init__(self, key: bytes, peer: str = "the phone") -> None:
        from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
        self._aead = ChaCha20Poly1305(key)
        self.counter = 0
        self.peer = peer

    def __call__(self, msg_type: int, flags: int, payload: bytes) -> bytes:
        from cryptography.exceptions import InvalidTag
        header = P.HEADER.pack(P.MAGIC, msg_type, flags, len(payload))
        try:
            plain = self._aead.decrypt(_nonce(self.counter), payload, header)
        except InvalidTag:
            raise P.ProtocolError(f"a message from {self.peer} failed its integrity check") from None
        self.counter += 1
        return plain


class Channel:
    """The socket to the phone, sealing what is sent once the handshake is done. Everything else is the
    socket's. Sends are serialised, so message counters follow the order on the wire."""

    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock
        self.sealer: Sealer | None = None
        self._lock = threading.Lock()

    def sendall(self, data: bytes) -> None:
        with self._lock:
            self.sock.sendall(self.sealer.seal(data) if self.sealer else data)

    def __getattr__(self, name):
        return getattr(self.sock, name)


class MessageIO:
    """Blocking reads of whole messages with a deadline, answering the phone's PINGs and sending our own
    every second, so neither side's silence timeout fires while the user reads a pairing prompt."""

    def __init__(self, sock: socket.socket, reader: P.MessageReader, stopping=None) -> None:
        self.sock, self.reader, self.stopping = sock, reader, stopping
        self.next_ping = time.monotonic() + 1.0
        # Between AUTH and AUTH_OK the laptop sends nothing, not even PING or PONG: the phone reads
        # everything after AUTH as sealed (PROTOCOL.md "Encryption").
        self.quiet = False

    def send_json(self, msg_type: int, obj: dict) -> None:
        self.sock.sendall(P.pack_json(msg_type, obj))

    def expect(self, wanted: tuple[int, ...], within: float) -> P.Message:
        deadline = time.monotonic() + within
        while True:
            for msg in self.reader:
                if msg.type == P.MsgType.PING:
                    if not self.quiet:
                        self.sock.sendall(P.pack(P.MsgType.PONG, msg.payload))
                elif msg.type in wanted or msg.type == P.MsgType.REFUSED:
                    return msg
                elif msg.type in (P.MsgType.FRAME, P.MsgType.HELLO, P.MsgType.FORMAT, P.MsgType.PAIR_KEY,
                                  P.MsgType.PAIR_OK, P.MsgType.AUTH_OK):
                    raise PairingError(f"unexpected message type {msg.type:#x} during the handshake")
                # PONG and unknown types: skip
            now = time.monotonic()
            if self.stopping is not None and self.stopping.is_set():
                raise TimeoutError("stopping")
            if now >= deadline:
                names = "/".join(P.MsgType(t).name for t in wanted)
                raise TimeoutError(f"no {names} from the phone")
            if now >= self.next_ping and not self.quiet:
                self.sock.sendall(P.pack_ping())
                self.next_ping = now + 1.0
            self.sock.settimeout(max(0.01, min(deadline, self.next_ping) - now))
            try:
                data = self.sock.recv(65536)
            except socket.timeout:
                continue
            if not data:
                raise ConnectionError("phone closed the connection")
            self.reader.feed(data)


def _json(msg: P.Message) -> dict:
    obj = P.parse_json(msg.payload)
    if msg.type == P.MsgType.REFUSED:
        retry = obj.get("retry_s")
        ok = isinstance(retry, (int, float)) and not isinstance(retry, bool) and math.isfinite(retry)
        raise Refused(str(obj.get("reason", "?"))[:20], min(max(float(retry), 0.0), 300.0) if ok else None)
    return obj


class LaptopAuth:
    """Runs the laptop's side of PROTOCOL.md's handshake on a fresh connection: HELLO, AUTH with the key
    this laptop has for the phone (if any), pairing if it has none or the phone refused it, then AUTH,
    AUTH_OK, FORMAT.

    Pairing only happens inside the window the user opens on the laptop (`allow_pairing`: the notification's
    Pair button or `iceperch pair`), and the window closes at the first answer on the phone (Pair, Cancel or
    the prompt timing out). Without it, a phone that needs pairing raises NeedsPairing and nothing is sent:
    a fake phone can't make the laptop pair over and over (review 2026-12-11). Attempts that end before the
    phone answers count against the laptop's own PairingLimiter. A REFUSED never deletes a key: it is not
    authenticated; only a new pairing replaces one."""

    def __init__(self, store: KeyStore, name: str | None = None) -> None:
        self.store = store
        self.name = name or laptop_name()
        self.window_until = float("-inf")
        self.last_refusal: str | None = None  # the reason of the last REFUSED of a known key
        self.limiter = PairingLimiter()
        self._lock = threading.Lock()

    def allow_pairing(self, seconds: float = PAIR_WINDOW_S) -> None:
        with self._lock:
            self.window_until = time.monotonic() + seconds

    def pairing_allowed(self) -> bool:
        with self._lock:
            return time.monotonic() < self.window_until

    def close_window(self) -> None:
        with self._lock:
            self.window_until = float("-inf")

    def handshake(self, sock: socket.socket, reader: P.MessageReader, *, stopping=None,
                  on_code: Callable[[str | None], None] = lambda code: None) -> tuple[str, dict]:
        """Returns (phone id, the phone's FORMAT: what HELLO carried in proto 1). Pass a Channel to keep
        talking to the phone afterwards: from AUTH_OK on, it seals what is sent and `reader` opens what
        arrives (PROTOCOL.md "Encryption")."""
        io = MessageIO(sock if isinstance(sock, Channel) else Channel(sock), reader, stopping)
        reader.max_payload = P.MAX_PAYLOAD_BEFORE_AUTH  # small messages only until the phone proved itself
        hello = P.parse_json(io.expect((P.MsgType.HELLO,), HANDSHAKE_STEP_S).payload)
        proto = hello.get("proto")
        if proto == 1:
            raise NeedsUpdate("phone", PHONE_TOO_OLD)
        if proto != P.PROTO_VERSION:
            raise NeedsUpdate("laptop", LAPTOP_TOO_OLD)
        phone_id = check_id(hello.get("id"))
        phone_nonce = from_hex(hello.get("nonce"), NONCE_LEN, "nonce")
        # Say something at once: a phone that sees a connection close before the laptop sent anything takes
        # it for a proto 1 laptop refusing its HELLO, and shows "update Iceperch on the computer".
        io.sock.sendall(P.pack_ping())
        io.next_ping = time.monotonic() + 1.0

        key = self.store.key_for(phone_id)
        if key is not None:
            try:
                return phone_id, self._auth(io, phone_id, phone_nonce, key)
            except Refused as e:
                if e.reason not in ("unknown", "bad-mac"):
                    raise
                # The phone keeps the connection open after these, for pairing on it (PROTOCOL.md).
                self.last_refusal = e.reason
                log.info("the iPhone refused this computer's key (%s); it needs pairing again", e.reason)
        key = self._pair(io, phone_id, phone_nonce, on_code)
        return phone_id, self._auth(io, phone_id, phone_nonce, key)

    def _auth(self, io: MessageIO, phone_id: str, phone_nonce: bytes, key: bytes) -> dict:
        laptop_id = self.store.laptop_id
        nonce = new_nonce()
        io.send_json(P.MsgType.AUTH, {
            "proto": P.PROTO_VERSION, "id": laptop_id, "nonce": nonce.hex(),
            "mac": auth_mac(key, "laptop", phone_id=phone_id, laptop_id=laptop_id, phone_nonce=phone_nonce,
                            laptop_nonce=nonce).hex()})
        io.quiet = True
        try:
            ok = _json(io.expect((P.MsgType.AUTH_OK,), HANDSHAKE_STEP_S))
        finally:
            io.quiet = False  # after REFUSED, pairing goes on in the clear on the same connection
        mac = from_hex(ok.get("mac"), 32, "mac")
        want = auth_mac(key, "phone", phone_id=phone_id, laptop_id=laptop_id, phone_nonce=phone_nonce,
                        laptop_nonce=nonce)
        if not macs_equal(mac, want):
            raise PairingError("the phone could not prove it holds this computer's key: not using it")
        # From here on everything is sealed, both ways.
        from_phone, to_phone = traffic_keys(key, phone_id=phone_id, laptop_id=laptop_id,
                                            phone_nonce=phone_nonce, laptop_nonce=nonce)
        io.sock.sealer = Sealer(to_phone)
        io.reader.opener = Opener(from_phone)
        fmt = P.parse_json(io.expect((P.MsgType.FORMAT,), HANDSHAKE_STEP_S).payload)
        io.reader.max_payload = P.MAX_PAYLOAD
        if isinstance(fmt.get("device"), str):
            self.store.note_device(phone_id, fmt["device"])
        return fmt

    def _pair(self, io: MessageIO, phone_id: str, phone_nonce: bytes, on_code) -> bytes:
        if not self.pairing_allowed():
            raise NeedsPairing(phone_id)
        wait = self.limiter.wait(time.monotonic())
        if wait > 0:
            raise WaitBeforePairing(f"pairing attempts with the iPhone keep ending early; trying again in "
                                    f"{wait:.0f} s", wait)
        pairing = LaptopPairing(laptop_id=self.store.laptop_id, name=self.name, phone_id=phone_id,
                                phone_nonce=phone_nonce)
        io.send_json(P.MsgType.PAIR_REQ, pairing.request())
        answered = False
        try:
            io.send_json(P.MsgType.PAIR_REVEAL, pairing.reveal(_json(io.expect((P.MsgType.PAIR_KEY,),
                                                                                  HANDSHAKE_STEP_S))))
            on_code(pairing.code)
            key = pairing.confirm(_json(io.expect((P.MsgType.PAIR_OK,), PAIR_WAIT_S)))
            answered = True
        except Refused as e:
            # Cancel or the prompt timing out are the user's answer: the window closes, a new click is
            # needed. "busy" is the phone's own limit, not an attempt of ours.
            answered = e.reason in ("declined", "timeout")
            if e.reason != "busy" and not answered:
                self.limiter.aborted(time.monotonic())
            raise
        except BaseException:
            self.limiter.aborted(time.monotonic())  # ended before the phone answered (closed, timed out, bad)
            raise
        finally:
            on_code(None)
            if answered:
                self.close_window()
        self.store.add(phone_id, key)
        return key


# -- the laptop's key store ------------------------------------------------------

class PairingLimiter:
    """The phone's limit on pairing attempts (PAIRING.md "Rate limits"; the app's `PairingLimiter` in
    IceperchKit, mirrored for fakephone). An attempt that got the phone's PAIR_KEY and went away before the
    prompt is what a go-between grinding for a code does: each one makes the next PAIR_REQ wait 3 s,
    doubling, up to 5 minutes, forgotten after 10 quiet minutes. A prompt that ends holds off the next 3 s.
    Times are time.monotonic() seconds."""

    GAP_S = 3.0
    MAX_WAIT_S = 300.0
    FORGET_AFTER_S = 600.0

    def __init__(self) -> None:
        self.not_before = float("-inf")
        self.strikes = 0
        self.last_abort = float("-inf")

    def wait(self, now: float) -> float:
        return max(0.0, self.not_before - now)

    def prompt_ended(self, now: float) -> None:
        self.not_before = max(self.not_before, now + self.GAP_S)

    def aborted(self, now: float) -> None:
        if now - self.last_abort > self.FORGET_AFTER_S:
            self.strikes = 0
        self.strikes += 1
        self.last_abort = now
        self.not_before = max(self.not_before, now + min(self.GAP_S * 2 ** (self.strikes - 1), self.MAX_WAIT_S))


def config_dir() -> str:
    """$ICEPERCH_CONFIG_DIR, else $XDG_CONFIG_HOME/iceperch, else ~/.config/iceperch."""
    explicit = os.environ.get("ICEPERCH_CONFIG_DIR")
    if explicit:
        return explicit
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "iceperch")


class KeyStore:
    """~/.config/iceperch/pairing.json (0600, directory 0700): this laptop's id and one key per paired phone.

        {"laptop_id": "<hex>", "phones": {"<phone id>": {"key": "<hex>", "paired": <unix time>,
                                                        "device": "iPhone15,2"}}}
    """

    FILE = "pairing.json"

    def __init__(self, directory: str | None = None) -> None:
        self.directory = directory or config_dir()
        self.path = os.path.join(self.directory, self.FILE)
        self._stamp = None
        self._data = self._load()

    def _stamp_now(self):
        try:
            st = os.stat(self.path)
        except OSError:
            return None
        return (st.st_ino, st.st_mtime_ns, st.st_size)

    def _refresh(self) -> None:
        """Re-read the file if something else wrote it (another KeyStore on the same file: `iceperch pair`
        in another process, the tests' helper), so a key added there is seen here and an id isn't made twice."""
        if self._stamp_now() != self._stamp:
            self._data = self._load()

    def _load(self) -> dict:
        self._stamp = self._stamp_now()
        try:
            with open(self.path) as f:
                data = json.load(f)
        except FileNotFoundError:
            data = {}
        except (OSError, ValueError):
            # Unreadable: start over (phones will ask to pair again) but keep the old file for a look.
            try:
                os.replace(self.path, self.path + ".bad")
            except OSError:
                pass
            data = {}
        if not isinstance(data, dict):
            data = {}
        phones = data.get("phones") if isinstance(data.get("phones"), dict) else {}
        try:
            laptop_id = check_id(data.get("laptop_id"))
        except PairingError:
            laptop_id = None
        return {"laptop_id": laptop_id, "phones": phones}

    @property
    def laptop_id(self) -> str:
        self._refresh()
        if self._data["laptop_id"] is None:
            self._data["laptop_id"] = new_id()
            self._save()
        return self._data["laptop_id"]

    def key_for(self, phone_id: str) -> bytes | None:
        self._refresh()
        entry = self._data["phones"].get(phone_id)
        if not isinstance(entry, dict):
            return None
        try:
            return from_hex(entry.get("key"), KEY_LEN, "key")
        except PairingError:
            return None

    def phones(self) -> dict[str, dict]:
        """Paired phones without their keys: {id: {"paired": t, "device": ...}}."""
        return {pid: {k: v for k, v in e.items() if k != "key"} for pid, e in self._data["phones"].items()
                if isinstance(e, dict)}

    def add(self, phone_id: str, key: bytes) -> None:
        _ = self.laptop_id  # also refreshes
        self._data["phones"][phone_id] = {"key": key.hex(), "paired": int(time.time())}
        self._save()

    def note_device(self, phone_id: str, device: str) -> None:
        entry = self._data["phones"].get(phone_id)
        if isinstance(entry, dict) and isinstance(device, str) and entry.get("device") != device[:40]:
            entry["device"] = device[:40]
            self._save()

    def forget(self, phone_id: str) -> None:
        self._refresh()
        if self._data["phones"].pop(phone_id, None) is not None:
            self._save()

    def _save(self) -> None:
        os.makedirs(self.directory, mode=0o700, exist_ok=True)
        os.chmod(self.directory, 0o700)  # makedirs leaves an existing directory as it was
        fd, tmp = tempfile.mkstemp(prefix=".pairing-", dir=self.directory)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump(self._data, f, indent=1)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
