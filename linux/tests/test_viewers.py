"""DeviceViewers on a real v4l2loopback device: who has the camera open (V2-PLAN M2.1).

Needs ICEPERCH_TEST_DEVICE (e.g. /dev/video9, the dev camera); never the "iPhone Camera" the installed
service writes to. Readers are child processes: the watcher ignores its own process, as the service's own
v4l2sink must not count as a viewer.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
import unittest

from iceperch.viewers import SETTLE_S, DeviceViewers

DEVICE = os.environ.get("ICEPERCH_TEST_DEVICE")
HOLD = "import sys, time; f = open(sys.argv[1], 'rb'); print('open', flush=True); time.sleep(float(sys.argv[2]))"


@unittest.skipUnless(DEVICE, "set ICEPERCH_TEST_DEVICE=/dev/videoN (a loopback device nothing else uses)")
class DeviceViewersTest(unittest.TestCase):
    def setUp(self):
        self.v = DeviceViewers(DEVICE)
        self.v.start()
        self.assertFalse(self.v.viewing(), f"something already has {DEVICE} open: {self.v.names()}")

    def tearDown(self):
        self.v.stop()

    def hold(self, seconds: float) -> subprocess.Popen:
        p = subprocess.Popen([sys.executable, "-c", HOLD, DEVICE, str(seconds)], stdout=subprocess.PIPE, text=True)
        self.assertEqual(p.stdout.readline().strip(), "open")
        return p

    def wait(self, pred, timeout: float) -> float | None:
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            if pred():
                return time.monotonic() - t0
            time.sleep(0.01)
        return None

    def test_open_and_close_are_seen_quickly(self):
        p = self.hold(30)
        try:
            took = self.wait(self.v.viewing, 1.0)
            self.assertIsNotNone(took, "an open device was not noticed")
            self.assertLess(took, 0.4)
            self.assertTrue(self.v.names())
            self.assertIsNotNone(self.v.opened_at())
        finally:
            p.kill()
            p.wait()
        took = self.wait(lambda: not self.v.viewing(), 1.0)
        self.assertIsNotNone(took, "a closed device still counts as viewed")
        self.assertLess(took, 0.4)
        self.assertLess(self.v.idle_s(), 1.0)

    def test_change_callback_runs_before_viewing_is_reported(self):
        """The colour for a new reader is set before the receiver can see it and RESUME the phone."""
        self.v.stop()
        seen = []
        self.v = DeviceViewers(DEVICE)
        self.v.on_change = lambda names: seen.append((list(names), self.v.viewing()))
        self.v.start()
        p = self.hold(30)
        try:
            self.assertIsNotNone(self.wait(self.v.viewing, 1.0))
        finally:
            p.kill()
            p.wait()
        self.assertIsNotNone(self.wait(lambda: not self.v.viewing(), 1.0))
        self.assertEqual(len(seen), 2, seen)
        self.assertTrue(seen[0][0] and seen[0][1] is False, f"called after viewing was reported: {seen}")
        self.assertEqual(seen[1][0], [])

    def test_quick_probe_is_not_a_viewer(self):
        """Browsers open every camera briefly to list them; that must not resume the phone."""
        seen = []
        for _ in range(5):
            p = self.hold(SETTLE_S / 5)
            p.wait()
            seen.append(self.v.viewing())
            time.sleep(0.2)
        self.assertFalse(any(seen), "a short probe counted as a viewer")
        self.assertEqual(self.v.idle_s(), float("inf"))

    def test_own_process_is_not_a_viewer(self):
        with open(DEVICE, "rb"):
            time.sleep(SETTLE_S + 0.3)
            self.assertFalse(self.v.viewing())


if __name__ == "__main__":
    unittest.main()
