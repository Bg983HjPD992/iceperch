"""Resources must not grow with phone connections: the service runs for weeks and phones come and go.

2026-12-08: the installed service stopped reconnecting after ~23 h ("Too many open files"). Two causes:
- retired branches were never freed (a pad probe and a signal handler held bound methods of the branch,
  a cycle through C that Python's GC cannot see);
- GStreamer 1.24's vapostproc leaks 16 dmabuf fds per start, and it started once per connection.
"""

from __future__ import annotations

import gc
import os
import time
import weakref

from phonecam import pipeline as PL

from .test_switching import SwitchingBase

CONNECTIONS = 12
# vah264dec itself still leaks one dmabuf per start (GStreamer 1.24.2); the systemd unit's LimitNOFILE covers
# that. Anything more per connection is a regression (it was ~21 before the fix).
MAX_FDS_PER_CONNECTION = 1.6


def open_fds() -> int:
    return len(os.listdir("/proc/self/fd"))


class LeakMixin:
    def cycle(self, n: int) -> None:
        self.phone("--drop-after", "1.2")
        self.connect_receiver()
        deadline = time.monotonic() + n * 5
        while self.receiver.stats.connects < n and time.monotonic() < deadline:
            time.sleep(0.2)
        self.assertGreaterEqual(self.receiver.stats.connects, n, "fakephone reconnects stalled")
        time.sleep(PL.HOLD_S + 0.6)  # let the last branch's hold expire

    def test_retired_branches_are_freed(self):
        refs: list[weakref.ref] = []
        orig = self.out._retire

        def retire(branch, reason):
            orig(branch, reason)
            refs.append(weakref.ref(branch))

        self.out._retire = retire
        self.cycle(4)
        gc.collect()
        self.assertGreaterEqual(len(refs), 3)
        alive = [r() for r in refs if r() is not None]
        # The receiver may still hold the branch of the connection it is on.
        self.assertLessEqual(len(alive), 1, f"{len(alive)} retired branches still alive")

    def test_fds_do_not_grow_with_connections(self):
        self.cycle(2)  # warm up: decoder/display setup that happens once
        before = open_fds()
        self.cycle_more(CONNECTIONS)
        per = (open_fds() - before) / CONNECTIONS
        self.assertLessEqual(per, MAX_FDS_PER_CONNECTION, f"{per:.1f} fds leaked per connection")

    def cycle_more(self, n: int) -> None:
        start = self.receiver.stats.connects
        deadline = time.monotonic() + n * 5
        while self.receiver.stats.connects < start + n and time.monotonic() < deadline:
            time.sleep(0.2)
        self.assertGreaterEqual(self.receiver.stats.connects, start + n, "fakephone reconnects stalled")
        time.sleep(PL.HOLD_S + 0.6)


class LeaksVA(LeakMixin, SwitchingBase):
    decoder = "vah264dec"


class LeaksCPUConvert(LeakMixin, SwitchingBase):
    decoder = "avdec_h264"
    gpu_convert = False
