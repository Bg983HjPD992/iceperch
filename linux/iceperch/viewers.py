"""Who has the virtual camera open (V2-PLAN M2.1: pause the phone when nobody is watching).

inotify on the device node wakes the watcher on every open and close of it, by anyone; a scan of /proc (the
same one `iceperch doctor` uses) then says whether a process other than the service still has it open.
The scan costs ~15 ms, so it runs only after an event, plus a slow safety rescan. Opens that are closed
again within SETTLE_S (browsers probing devices to list them) are never counted as viewers.
"""

from __future__ import annotations

import ctypes
import logging
import os
import select
import struct
import threading
import time
from typing import Callable

from . import doctor

log = logging.getLogger("iceperch.viewers")

SETTLE_S = 0.1     # scan this long after an open, so a quick probe-and-close is not a viewer
RESCAN_S = 5.0     # safety rescan (inotify misses nothing on a device node, but cheap insurance)

_IN_OPEN, _IN_CLOSE_WRITE, _IN_CLOSE_NOWRITE = 0x20, 0x08, 0x10
_EVENT = struct.Struct("iIII")


class Viewers:
    """The interface the receiver uses. This base class is for when there is no device to watch (fake sink,
    tests): it always counts as viewed, so the phone is never paused."""

    def viewing(self) -> bool:
        return True

    def idle_s(self, now: float | None = None) -> float:
        """Seconds since the last viewer went away; 0 while viewed, inf if there never was a viewer."""
        return 0.0

    def opened_at(self) -> float | None:
        """Monotonic time of the open that started the current viewing, for the resume latency."""
        return None

    def names(self) -> list[str]:
        return []

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass


OnChange = Callable[[list[str]], None]


class ManualViewers(Viewers):
    """For tests: set viewing on and off by hand, optionally with the reader's process names."""

    def __init__(self, on_change: OnChange | None = None) -> None:
        self._viewing = False
        self._since: float | None = None
        self._opened: float | None = None
        self._names: list[str] = []
        self.on_change = on_change

    def set_viewing(self, on: bool, names: list[str] | None = None) -> None:
        names = (names or ["testapp"]) if on else []
        if self.on_change and names != self._names:
            self.on_change(names)  # before viewing() says so, like DeviceViewers
        self._names = names
        if on != self._viewing:
            now = time.monotonic()
            self._viewing = on
            if on:
                self._opened = now
            else:
                self._since = now

    def names(self) -> list[str]:
        return list(self._names)

    def viewing(self) -> bool:
        return self._viewing

    def idle_s(self, now: float | None = None) -> float:
        if self._viewing:
            return 0.0
        if self._since is None:
            return float("inf")
        return (now if now is not None else time.monotonic()) - self._since

    def opened_at(self) -> float | None:
        return self._opened if self._viewing else None


class DeviceViewers(Viewers):
    """Watches a v4l2 device node. Falls back to polling /proc every second if inotify is unavailable."""

    def __init__(self, device: str, exclude_pids: set[int] | None = None, on_change: OnChange | None = None) -> None:
        """on_change(names) runs on the watcher's thread whenever the set of readers changes, before
        viewing() reports it: the colour matrix for the new reader is set before the phone is resumed."""
        self.device = device
        self.on_change = on_change
        self.exclude = set(exclude_pids or ()) | {os.getpid()}
        self._lock = threading.Lock()
        self._names: list[str] = []
        self._idle_since: float | None = None
        self._opened: float | None = None
        self._last_open_event: float | None = None
        self._stopping = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name="viewers")
        self._ino = -1

    # -- Viewers ----------------------------------------------------------
    def viewing(self) -> bool:
        with self._lock:
            return bool(self._names)

    def idle_s(self, now: float | None = None) -> float:
        with self._lock:
            if self._names:
                return 0.0
            if self._idle_since is None:
                return float("inf")
            return (now if now is not None else time.monotonic()) - self._idle_since

    def opened_at(self) -> float | None:
        with self._lock:
            return self._opened if self._names else None

    def names(self) -> list[str]:
        with self._lock:
            return list(self._names)

    def start(self) -> None:
        self._ino = _inotify_watch(self.device)
        if self._ino < 0:
            log.warning("cannot watch %s with inotify; checking for camera apps once a second", self.device)
        self._scan()
        self._thread.start()

    def stop(self) -> None:
        self._stopping.set()
        self._thread.join(2)
        if self._ino >= 0:
            os.close(self._ino)
            self._ino = -1

    # -- internals --------------------------------------------------------
    def _run(self) -> None:
        next_rescan = time.monotonic() + RESCAN_S
        while not self._stopping.is_set():
            if self._ino < 0:
                self._stopping.wait(1.0)
                self._scan()
                continue
            timeout = max(0.0, next_rescan - time.monotonic())
            # poll, not select: select fails once the fd number reaches 1024.
            poller = select.poll()
            poller.register(self._ino, select.POLLIN)
            ready = poller.poll(int(min(timeout, 0.5) * 1000))
            if ready:
                opened = self._drain()
                if opened:
                    # Let a probe-and-close finish first; a real viewer is still there after SETTLE_S.
                    self._stopping.wait(SETTLE_S)
                    self._drain()
                self._scan()
                next_rescan = time.monotonic() + RESCAN_S
            elif time.monotonic() >= next_rescan:
                self._scan()
                next_rescan = time.monotonic() + RESCAN_S

    def _drain(self) -> bool:
        """Read pending inotify events; True if any was an open."""
        opened = False
        try:
            data = os.read(self._ino, 4096)
        except BlockingIOError:
            return False
        except OSError:
            return False
        off = 0
        while off + _EVENT.size <= len(data):
            _wd, mask, _cookie, length = _EVENT.unpack_from(data, off)
            off += _EVENT.size + length
            if mask & _IN_OPEN:
                opened = True
        if opened:
            self._last_open_event = time.monotonic()
        return opened

    def _scan(self) -> None:
        names = doctor.readers(doctor.Env(), self.device, self.exclude)
        if names != self._names and self.on_change is not None:
            try:
                self.on_change(names)
            except Exception:  # noqa: BLE001 - a callback bug must not stop the watcher
                log.exception("viewer change callback failed")
        now = time.monotonic()
        with self._lock:
            before = self._names
            self._names = names
            if names and not before:
                self._opened = self._last_open_event or now
                log.info("camera opened by %s", ", ".join(names))
            elif before and not names:
                self._idle_since = now
                log.info("camera closed (no app has it open)")


def _inotify_watch(path: str) -> int:
    """An inotify fd watching opens and closes of `path`, or -1."""
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        if fd < 0:
            return -1
        if libc.inotify_add_watch(fd, os.fsencode(path), _IN_OPEN | _IN_CLOSE_WRITE | _IN_CLOSE_NOWRITE) < 0:
            os.close(fd)
            return -1
        return fd
    except (OSError, AttributeError):
        return -1
