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

from . import pairing as PA
from . import protocol as P
from . import usbmux
from .pipeline import OutputPipeline
from .viewers import Viewers

log = logging.getLogger("iceperch.receiver")

LIVENESS_S = 2.0          # PROTOCOL.md: no FRAME for 2 s -> link dead
PAUSED_LIVENESS_S = 3.0   # while paused there are no FRAMEs: no message at all (PINGs are 1 s apart) -> dead
PAUSE_AFTER_S = 10.0      # V2-PLAN M2.1: PAUSE once no app has had the camera open for this long
PING_INTERVAL_S = 1.0     # laptop -> phone PING, for round-trip time (PROTOCOL.md: either side may PING)
CONNECT_TIMEOUT_S = 1.0
BACKOFF_S = (0.25, 0.5, 1.0)  # capped at 1 s so video is back within the 3 s milestone target
MISMATCH_BACKOFF_S = 5.0  # the phone or this laptop needs an update: no point retrying every second
UNPAIRED_RETRY_S = 2.0  # a phone waiting for the user to allow pairing: look again this often (a click wakes it)
RECV_SIZE = 256 * 1024
RECV_TIMEOUT_S = 0.1      # loop period while nothing arrives (paused): how soon a RESUME goes out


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
    last_error: str = ""           # why the last connection ended
    waiting_reason: str = ""       # why there is no connection right now ("" while connected)
    matrix: str | None = None      # what the last CLIENT asked the phone for ("bt709" / "bt601")
    paused: bool | None = None     # True after PAUSE, False after RESUME; None: phone can't pause (rev < 2)
    pauses: int = 0
    resume_ms: float | None = None  # last: camera opened -> first keyframe from the phone
    pair_code: str | None = None   # pairing: the code the phone's prompt should show, while it waits for a tap
    # A phone that needs pairing, waiting for the user to allow it here (PA.NeedsPairing); None otherwise.
    wants_pairing: str | None = None
    phone_id: str | None = None    # the connected phone's pairing id


class NoPhone(Exception):
    """No connection possible right now; the message says why, in words for `iceperch status`."""


class TcpConnector:
    """tcp://host:port: fakephone, or a phone port forwarded by `iproxy`."""

    def __init__(self, host: str, port: int) -> None:
        self.host, self.port = host, port

    def describe(self) -> str:
        return f"tcp://{self.host}:{self.port}"

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def open(self) -> socket.socket:
        try:
            return socket.create_connection((self.host, self.port), timeout=CONNECT_TIMEOUT_S)
        except OSError as e:
            raise NoPhone(f"nothing answers at {self.host}:{self.port} ({e.strerror or e})") from None

    def wait(self, timeout: float, stopping: threading.Event) -> None:
        stopping.wait(timeout)


class UsbmuxConnector:
    """usbmux[:///path/to/usbmuxd.sock]: the newest iPhone attached over USB, port 7341, via usbmuxd."""

    def __init__(self, socket_path: str = usbmux.DEFAULT_SOCKET, port: int = P.DEFAULT_PORT) -> None:
        self.port = port
        self.watcher = usbmux.DeviceWatcher(socket_path)

    def describe(self) -> str:
        return "USB (usbmuxd)"

    def start(self) -> None:
        self.watcher.start()

    def stop(self) -> None:
        self.watcher.stop()

    def open(self) -> socket.socket:
        dev = self.watcher.newest()
        if dev is None:
            raise NoPhone("no iPhone plugged in over USB")
        try:
            sock = usbmux.connect_device(dev.device_id, self.port, self.watcher.socket_path)
        except usbmux.UsbmuxError as e:
            if e.number == usbmux.RESULT_CONNREFUSED:
                raise NoPhone("iPhone plugged in, but the Iceperch app is not open") from None
            raise NoPhone(f"iPhone plugged in, but {e}") from None
        except OSError as e:
            raise NoPhone(f"iPhone plugged in, but usbmuxd is not answering ({e.strerror or e})") from None
        sock.settimeout(CONNECT_TIMEOUT_S)
        return sock

    def wait(self, timeout: float, stopping: threading.Event) -> None:
        # Wake as soon as a phone is plugged in or unplugged, not just at the end of the backoff.
        deadline = time.monotonic() + timeout
        while not stopping.is_set() and (left := deadline - time.monotonic()) > 0:
            if self.watcher.changed.wait(min(left, 0.1)):
                self.watcher.changed.clear()
                return


def parse_target(target: str) -> TcpConnector | UsbmuxConnector:
    u = urlparse(target)
    if u.scheme == "tcp" and u.hostname:
        return TcpConnector(u.hostname, u.port or P.DEFAULT_PORT)
    if target == "usbmux":
        return UsbmuxConnector()
    if u.scheme == "usbmux" and u.path:
        return UsbmuxConnector(u.path)
    raise ValueError(f"unsupported --connect target {target!r} (use usbmux, usbmux:///path/to/socket "
                     "or tcp://host:port)")


class Receiver(threading.Thread):
    def __init__(self, target: str, output: OutputPipeline, viewers: Viewers | None = None,
                 auth: PA.LaptopAuth | None = None) -> None:
        super().__init__(daemon=True, name="receiver")
        self.auth = auth or PA.LaptopAuth(PA.KeyStore())
        self.connector = parse_target(target)
        self.output = output
        self.viewers = viewers or Viewers()  # default: no device to watch, never pause
        self.stats = Stats()
        self._stopping = threading.Event()
        self._wake = threading.Event()
        self._sock: socket.socket | None = None

    def allow_pairing(self) -> None:
        """The user clicked Pair in the notification (or ran `iceperch pair`): pair with the phone that is
        waiting, now, instead of at the next retry."""
        self.auth.allow_pairing()
        log.info("pairing allowed for %.0f s", PA.PAIR_WINDOW_S)
        self._wake.set()

    def stop(self) -> None:
        self._stopping.set()
        self._wake.set()
        sock = self._sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def run(self) -> None:
        self.connector.start()
        try:
            self._run()
        finally:
            self.connector.stop()

    def _run(self) -> None:
        attempt = 0
        sticky = False
        while not self._stopping.is_set():
            try:
                sock = self.connector.open()
            except NoPhone as e:
                self.stats.wants_pairing = None
                if str(e) != self.stats.waiting_reason:
                    log.info("waiting for phone via %s: %s", self.connector.describe(), e)
                    self.stats.waiting_reason = str(e)
                sticky = False
                self.connector.wait(BACKOFF_S[min(attempt, len(BACKOFF_S) - 1)], self._stopping)
                attempt += 1
                continue
            attempt = 0
            pause_s = BACKOFF_S[0]
            if not sticky:  # "no iPhone plugged in" etc. are over; an update or pairing message stays
                self.stats.waiting_reason = ""
            try:
                self._session(sock)
            except (PA.NeedsUpdate, PA.Refused, PA.WaitBeforePairing, PA.NeedsPairing) as e:
                # Not a broken link: something the user can act on. Shown by `iceperch status` until it
                # changes; logged once.
                if str(e) != self.stats.waiting_reason:
                    log.info("phone not connected: %s", e)
                self.stats.waiting_reason = str(e)
                self.stats.last_error = str(e)
                sticky = True
                self.stats.wants_pairing = e.phone_id if isinstance(e, PA.NeedsPairing) else None
                if isinstance(e, PA.NeedsUpdate):
                    pause_s = MISMATCH_BACKOFF_S
                elif isinstance(e, PA.NeedsPairing):
                    pause_s = UNPAIRED_RETRY_S
                elif isinstance(e, (PA.Refused, PA.WaitBeforePairing)) and e.retry_s:
                    pause_s = min(max(e.retry_s, BACKOFF_S[0]), 5.0)
            except (OSError, P.ProtocolError, TimeoutError) as e:
                self.stats.waiting_reason = ""
                sticky = False
                self.stats.last_error = str(e)
                if not self._stopping.is_set():
                    log.info("connection ended: %s", e)
            except Exception as e:  # noqa: BLE001 - one bad connection must never end reconnecting
                self.stats.last_error = f"internal error: {e}"
                log.exception("connection failed unexpectedly; will reconnect")
            finally:
                self._sock = None
                sock.close()
                self.stats.state = "waiting"
                self.stats.connected_at = None
                self.stats.rtt_ms = None
                self.stats.paused = None
                self.stats.pair_code = None
                self.stats.phone_id = None
            if not self._stopping.is_set():
                if self._wake.wait(pause_s):  # pairing just allowed: try again at once
                    self._wake.clear()

    def _session(self, sock: socket.socket) -> None:
        self._sock = sock
        if sock.family in (socket.AF_INET, socket.AF_INET6):  # usbmux tunnels are Unix sockets
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        reader = P.MessageReader()
        # From AUTH_OK on, the channel seals what we send and the reader opens what arrives.
        sock = PA.Channel(sock)

        # PROTOCOL.md proto 2: the phone says nothing about itself and sends no video until this laptop has
        # proved it holds the key from pairing (and pairs first if it has none for this phone).
        self.stats.state = "connecting"
        phone_id, hello = self.auth.handshake(sock, reader, stopping=self._stopping, on_code=self._on_code)
        sock.settimeout(RECV_TIMEOUT_S)
        self.stats.waiting_reason = ""
        self.stats.wants_pairing = None
        self.stats.phone_id = phone_id
        log.info("connected to %s (%s, app %s): %s %sx%s@%s", hello.get("device"), hello.get("camera"),
                 hello.get("app"), hello.get("codec"), hello.get("width"), hello.get("height"), hello.get("fps"))
        self.stats.state = "connected"
        self.stats.connects += 1
        self.stats.phone = hello
        self.stats.connected_at = time.monotonic()

        self._phone_rev = hello.get("rev", 1) if isinstance(hello.get("rev", 1), int) else 1
        branch = self.output.open_branch(hello)
        try:
            sock.sendall(P.pack(P.MsgType.KEYFRAME_REQ))
            self._send_client(sock)
            self._stream(sock, reader, branch)
        finally:
            branch.close()
            self.stats.matrix = None

    def _want_paused(self) -> bool:
        """V2-PLAN M2.1: paused once no app has had the camera open for PAUSE_AFTER_S. A phone that connects
        while nobody has watched for that long (or ever since the service started) is paused straight away."""
        return not self.viewers.viewing() and self.viewers.idle_s() >= PAUSE_AFTER_S

    def _send_client(self, sock: socket.socket) -> None:
        """CLIENT (PROTOCOL.md): after HELLO, and again whenever what we ask for changes (a VA failure
        switches to software decoding). An older phone skips it and keeps sending BT.709."""
        matrix = self.output.phone_matrix()
        if matrix == self.stats.matrix:
            return
        log.info("asking the phone for %s colour", matrix.upper().replace("BT", "BT."))
        sock.sendall(P.pack_json(P.MsgType.CLIENT, {"matrix": matrix, "rev": P.PROTO_REV}))
        self.stats.matrix = matrix

    def _on_code(self, code: str | None) -> None:
        if code:
            log.info("pairing with a new iPhone: tap Pair on it if it shows code %s", PA.spaced(code))
        self.stats.pair_code = code
        self.stats.state = "pairing" if code else "connecting"

    def _stream(self, sock: socket.socket, reader: P.MessageReader, branch) -> None:
        last_frame = last_heard = time.monotonic()
        next_ping = last_frame + PING_INTERVAL_S
        waiting_for_key = True
        can_pause = self._phone_rev >= 2  # an older phone would skip PAUSE and keep streaming anyway
        paused: bool | None = None
        resumed_at: float | None = None
        while not self._stopping.is_set():
            # Before any RESUME: the matrix may just have changed for the app that opened the camera.
            self._send_client(sock)
            if can_pause and (want := self._want_paused()) != paused:
                # PROTOCOL.md: the first PAUSE/RESUME goes right after CLIENT, so the phone knows from the
                # start whether anyone is watching.
                sock.sendall(P.pack(P.MsgType.PAUSE if want else P.MsgType.RESUME))
                if paused is not None or want:
                    log.info("%s the phone (%s)", "pausing" if want else "resuming",
                             "no app has had the camera open for %.0f s" % PAUSE_AFTER_S if want
                             else "opened by " + (", ".join(self.viewers.names()) or "an app"))
                paused = self.stats.paused = want
                branch.set_paused(want)
                if want:
                    self.stats.pauses += 1
                else:
                    # The phone restarts with an IDR; until then no FRAME is late.
                    resumed_at = last_frame = time.monotonic()
                    waiting_for_key = True
            if time.monotonic() >= next_ping:
                sock.sendall(P.pack_ping())
                next_ping = time.monotonic() + PING_INTERVAL_S
            got = self._recv(sock, reader)
            if got:
                last_heard = time.monotonic()
            for msg in reader if got else ():
                if msg.type == P.MsgType.FRAME:
                    last_frame = time.monotonic()
                    if paused:
                        continue  # sent before the phone saw PAUSE
                    _pts_us, au = P.unpack_frame(msg.payload)
                    if waiting_for_key:
                        if not msg.keyframe:
                            self.stats.gated_frames += 1
                            continue
                        waiting_for_key = False
                        if resumed_at is not None:
                            opened = self.viewers.opened_at() or resumed_at
                            self.stats.resume_ms = (last_frame - opened) * 1000
                            log.info("phone resumed: first keyframe %.0f ms after the camera was opened "
                                     "(%.0f ms after RESUME)", self.stats.resume_ms, (last_frame - resumed_at) * 1000)
                            resumed_at = None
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
                elif msg.type in (P.MsgType.HELLO, P.MsgType.AUTH_OK, P.MsgType.PAIR_OK):
                    raise P.ProtocolError(f"unexpected message type {msg.type:#x} after the handshake")
                # Unknown types: already read and discarded by the reader (PROTOCOL.md).
            if paused:
                if time.monotonic() - last_heard >= PAUSED_LIVENESS_S:
                    raise TimeoutError(f"paused phone silent for {PAUSED_LIVENESS_S:.0f} s")
            elif time.monotonic() - last_frame >= LIVENESS_S:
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
