"""Minimal usbmuxd client: watch for iPhones on USB and open TCP tunnels to a port on one.

usbmuxd (libimobiledevice) owns Apple devices on USB and multiplexes TCP connections to them over the
cable. Its socket speaks 16-byte little-endian headers followed by XML plists (protocol version 1):

    u32 length (header included) | u32 version = 1 | u32 message = 8 (plist) | u32 tag

- Listen: reply {MessageType: Result, Number: 0}, then an event per change on the same connection:
  {MessageType: Attached, DeviceID, Properties: {ConnectionType: USB|Network, SerialNumber, ...}},
  {MessageType: Detached, DeviceID}.
- Connect {DeviceID, PortNumber (network byte order)}: reply Result; 0 means the socket is now a raw
  tunnel to that port on the device.

On Ubuntu, udev starts usbmuxd when an iPhone is plugged in and it exits after the last one is removed,
so the socket often does not exist; the watcher waits for it and treats its loss as "all unplugged".
Only USB devices count: v1 is USB only, and Network entries (Wi-Fi sync) are ignored.
"""

from __future__ import annotations

import logging
import os
import plistlib
import socket
import struct
import threading
import time
from dataclasses import dataclass

log = logging.getLogger("iceperch.usbmux")

DEFAULT_SOCKET = "/var/run/usbmuxd"
_HEADER = struct.Struct("<IIII")
_VERSION_PLIST = 1
_MESSAGE_PLIST = 8
_CLIENT = {"ClientVersionString": "iceperch", "ProgName": "iceperch", "kLibUSBMuxVersion": 3}
SOCKET_POLL_S = 0.5

RESULT_TEXT = {0: "ok", 1: "bad command", 2: "no such device", 3: "connection refused", 6: "bad version"}
RESULT_CONNREFUSED = 3


class UsbmuxError(OSError):
    def __init__(self, number: int, what: str) -> None:
        super().__init__(f"usbmuxd {what}: {RESULT_TEXT.get(number, f'error {number}')}")
        self.number = number


def send_plist(sock: socket.socket, payload: dict, tag: int = 1) -> None:
    body = plistlib.dumps(payload)
    sock.sendall(_HEADER.pack(_HEADER.size + len(body), _VERSION_PLIST, _MESSAGE_PLIST, tag) + body)


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    data = b""
    while len(data) < n:
        chunk = sock.recv(n - len(data))
        if not chunk:
            raise ConnectionError("usbmuxd closed the connection")
        data += chunk
    return data


def recv_plist(sock: socket.socket) -> dict:
    length, version, message, _tag = _HEADER.unpack(_recv_exact(sock, _HEADER.size))
    if version != _VERSION_PLIST or message != _MESSAGE_PLIST or not _HEADER.size <= length <= 1 << 20:
        raise ConnectionError(f"unexpected usbmuxd message (version {version}, type {message}, {length} bytes)")
    return plistlib.loads(_recv_exact(sock, length - _HEADER.size))


def _open(path: str, timeout: float | None) -> socket.socket:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(path)
    except OSError:
        sock.close()
        raise
    return sock


def connect_device(device_id: int, port: int, socket_path: str = DEFAULT_SOCKET,
                   timeout: float = 2.0) -> socket.socket:
    """A socket tunnelled to `port` on the device. Raises UsbmuxError (e.g. connection refused: nothing
    listens on that port, i.e. the app is not open) or OSError (usbmuxd not running)."""
    sock = _open(socket_path, timeout)
    try:
        send_plist(sock, {"MessageType": "Connect", "DeviceID": device_id,
                          "PortNumber": socket.htons(port), **_CLIENT})
        reply = recv_plist(sock)
        number = reply.get("Number", -1)
        if reply.get("MessageType") != "Result" or number != 0:
            raise UsbmuxError(number, f"connect to port {port}")
        sock.settimeout(None)
        return sock
    except BaseException:
        sock.close()
        raise


@dataclass(frozen=True)
class Device:
    device_id: int
    serial: str
    product_id: int | None
    attached_at: float

    @property
    def short_serial(self) -> str:
        """The last 4 characters of the serial, for logs. The full serial is the phone's permanent
        identifier (UDID), and logs get pasted into bug reports."""
        return f"...{self.serial[-4:]}" if self.serial else "?"


class DeviceWatcher(threading.Thread):
    """Keeps the set of iPhones attached over USB, from usbmuxd's Listen events."""

    def __init__(self, socket_path: str = DEFAULT_SOCKET) -> None:
        super().__init__(daemon=True, name="usbmux-watch")
        self.socket_path = socket_path
        self.changed = threading.Event()  # set on every attach/detach; consumers clear it
        self.daemon_running = False
        self._devices: dict[int, Device] = {}
        self._lock = threading.Lock()
        self._stopping = threading.Event()
        self._sock: socket.socket | None = None

    def devices(self) -> list[Device]:
        with self._lock:
            return sorted(self._devices.values(), key=lambda d: d.attached_at)

    def newest(self) -> Device | None:
        devs = self.devices()
        return devs[-1] if devs else None

    def stop(self) -> None:
        self._stopping.set()
        sock = self._sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def run(self) -> None:
        announced_missing = False
        while not self._stopping.is_set():
            if not os.path.exists(self.socket_path):
                if not announced_missing:
                    log.info("usbmuxd not running (no %s); it starts when an iPhone is plugged in", self.socket_path)
                    announced_missing = True
                self._stopping.wait(SOCKET_POLL_S)
                continue
            announced_missing = False
            try:
                self._listen()
            except (OSError, ValueError, plistlib.InvalidFileException) as e:
                if not self._stopping.is_set():
                    log.info("usbmuxd connection ended: %s", e)
            finally:
                self._sock = None
                self.daemon_running = False
                with self._lock:
                    had = bool(self._devices)
                    self._devices.clear()
                if had:
                    self.changed.set()
            self._stopping.wait(SOCKET_POLL_S)

    def _listen(self) -> None:
        sock = _open(self.socket_path, 2.0)
        self._sock = sock
        try:
            send_plist(sock, {"MessageType": "Listen", **_CLIENT})
            reply = recv_plist(sock)
            if reply.get("MessageType") != "Result" or reply.get("Number") != 0:
                raise UsbmuxError(reply.get("Number", -1), "listen")
            sock.settimeout(None)
            self.daemon_running = True
            log.info("watching usbmuxd for iPhones")
            while not self._stopping.is_set():
                self._handle(recv_plist(sock))
        finally:
            sock.close()

    def _handle(self, msg: dict) -> None:
        kind = msg.get("MessageType")
        if kind == "Attached":
            props = msg.get("Properties", {})
            if props.get("ConnectionType", "USB") != "USB":
                return  # Wi-Fi sync entry: v1 is USB only
            dev = Device(int(msg["DeviceID"]), str(props.get("SerialNumber", "")), props.get("ProductID"),
                         time.monotonic())
            with self._lock:
                self._devices[dev.device_id] = dev
            log.info("iPhone attached on USB (device %d, serial %s)", dev.device_id, dev.short_serial)
            self.changed.set()
        elif kind == "Detached":
            with self._lock:
                dev = self._devices.pop(int(msg.get("DeviceID", -1)), None)
            if dev is not None:
                log.info("iPhone detached (device %d)", dev.device_id)
                self.changed.set()
        # "Paired" and anything else: nothing to do.
