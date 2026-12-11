"""PAUSE/RESUME (PROTOCOL.md, V2-PLAN M2.1): the phone stops sending video while no app has the camera open.

End to end against fakephone, with the camera's viewers set by hand (ManualViewers); test_viewers.py checks
the real device watcher. Target: live video in under 1 s from an app opening the camera.
"""

from __future__ import annotations

import os
import signal
import time
import unittest
from unittest import mock

from iceperch import receiver as R
from iceperch.receiver import Receiver
from iceperch.viewers import ManualViewers

from .test_switching import SwitchingBase

RESUME_TARGET_S = 1.0


class PauseBase(SwitchingBase):
    decoder = "vah264dec"

    def setUp(self):
        super().setUp()
        self.viewers = ManualViewers()

    def connect_receiver(self) -> None:
        self.receiver = Receiver(f"tcp://127.0.0.1:{self.port}", self.out, self.viewers)
        self.receiver.start()

    def wait(self, pred, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if pred():
                return True
            time.sleep(0.02)
        return pred()

    def frames_flowing(self, seconds: float = 0.5) -> bool:
        before = self.receiver.stats.frames
        time.sleep(seconds)
        return self.receiver.stats.frames > before

    def open_camera_and_time_video(self) -> float:
        """Simulate an app opening the camera; seconds until live video leaves the pipeline."""
        t_open = time.monotonic()
        self.viewers.set_viewing(True)
        live = self.rec.wait_live(3.0, after=t_open)
        self.assertIsNotNone(live, "no live video after RESUME\n" + self.dump_phone_logs())
        return live.t - t_open


class PauseResumeTest(PauseBase):
    def test_paused_from_the_start_when_nobody_watches(self):
        self.connect_receiver()
        self.settle_placeholder()
        p = self.phone()
        self.assertTrue(self.wait(lambda: self.receiver.stats.paused is True, 2.0), p.log_text())
        self.assertIn("PAUSE", p.log_text())
        self.assertFalse(self.frames_flowing(1.0), "frames still arriving while paused")
        # Paused for longer than the 2 s frame liveness: the link stays up on PINGs alone.
        time.sleep(R.LIVENESS_S + 1.5)
        self.assertEqual(self.receiver.stats.connects, 1, "a paused phone was dropped as dead")
        self.assertEqual(self.receiver.stats.state, "connected")
        self.assertEqual(self.out.mode(), "placeholder")
        # An app opens the camera: video in under a second, on the same connection.
        took = self.open_camera_and_time_video()
        self.assertLess(took, RESUME_TARGET_S, f"video {took * 1000:.0f} ms after opening")
        self.assertIsNotNone(self.receiver.stats.resume_ms)
        self.assertEqual(self.receiver.stats.connects, 1)
        self.assertIs(self.receiver.stats.paused, False)
        self.assert_output_invariants()

    def test_pauses_only_after_10_s_without_a_viewer(self):
        self.viewers.set_viewing(True)
        self.connect_receiver()
        self.settle_placeholder()
        self.phone()
        self.assertIsNotNone(self.rec.wait_live(3.0))
        self.assertIs(self.receiver.stats.paused, False)
        t_close = time.monotonic()
        self.viewers.set_viewing(False)
        time.sleep(R.PAUSE_AFTER_S - 1.0)
        self.assertTrue(self.frames_flowing(0.3), "paused before 10 s without a viewer")
        self.assertTrue(self.wait(lambda: self.receiver.stats.paused is True, 2.0))
        self.assertAlmostEqual(time.monotonic() - t_close, R.PAUSE_AFTER_S, delta=1.0)
        self.assertFalse(self.frames_flowing(0.5))

    def test_reopening_within_10_s_never_pauses(self):
        self.viewers.set_viewing(True)
        self.connect_receiver()
        self.phone()
        self.assertTrue(self.wait(lambda: self.receiver.stats.paused is False, 3.0))
        self.viewers.set_viewing(False)
        time.sleep(3)
        self.viewers.set_viewing(True)
        time.sleep(R.PAUSE_AFTER_S - 1)
        self.assertEqual(self.receiver.stats.pauses, 0)
        self.assertTrue(self.frames_flowing(0.3))

    def test_ten_open_close_cycles(self):
        """V2-PLAN M2 test: open and close the camera 10 times; pause and resume each time, video < 1 s."""
        with mock.patch.object(R, "PAUSE_AFTER_S", 0.5):
            self.connect_receiver()
            self.settle_placeholder()
            self.phone()
            self.assertTrue(self.wait(lambda: self.receiver.stats.paused is True, 2.0))
            times = []
            for i in range(10):
                times.append(self.open_camera_and_time_video())
                time.sleep(0.5)
                self.viewers.set_viewing(False)
                self.assertTrue(self.wait(lambda: self.receiver.stats.paused is True, 2.0), f"cycle {i}: no PAUSE")
                time.sleep(0.3)
        self.assertEqual(self.receiver.stats.pauses, 11)
        self.assertEqual(self.receiver.stats.connects, 1, "a cycle cost a reconnect")
        self.assertLess(max(times), RESUME_TARGET_S,
                        "video after opening: " + ", ".join(f"{t * 1000:.0f}" for t in times) + " ms")
        self.assert_output_invariants()

    def test_silent_paused_phone_is_declared_dead(self):
        self.connect_receiver()
        p = self.phone()
        self.assertTrue(self.wait(lambda: self.receiver.stats.paused is True, 2.0))
        t_stop = time.monotonic()
        p.signal(signal.SIGSTOP)  # no PINGs, socket stays open: a pulled cable without a close
        try:
            self.assertTrue(self.wait(lambda: self.receiver.stats.state != "connected", R.PAUSED_LIVENESS_S + 2))
            self.assertLess(time.monotonic() - t_stop, R.PAUSED_LIVENESS_S + 1.5)
            self.assertIn("silent", self.receiver.stats.last_error)
        finally:
            p.signal(signal.SIGCONT)


class CompatibilityTest(PauseBase):
    def test_old_phone_is_never_paused(self):
        self.connect_receiver()
        self.settle_placeholder()
        p = self.phone("--old")
        self.assertIsNotNone(self.rec.wait_live(3.0))
        time.sleep(1.0)
        self.assertIsNone(self.receiver.stats.paused)
        self.assertTrue(self.frames_flowing(0.5))
        self.assertNotIn("PAUSE", p.log_text())
        self.assert_output_invariants()

    def test_laptop_that_never_pauses_gets_video(self):
        """A new phone with a laptop that never sends PAUSE (an old one, or no device to watch)."""
        self.receiver = Receiver(f"tcp://127.0.0.1:{self.port}", self.out)  # default Viewers: always viewed
        self.receiver.start()
        self.settle_placeholder()
        p = self.phone()
        self.assertIsNotNone(self.rec.wait_live(3.0))
        self.assertTrue(self.frames_flowing(0.5))
        self.assertNotIn("PAUSE", p.log_text())


class SoftwarePauseTest(PauseBase):
    decoder = "avdec_h264"

    def test_resume_on_the_software_path(self):
        self.connect_receiver()
        self.settle_placeholder()
        self.phone()
        self.assertTrue(self.wait(lambda: self.receiver.stats.paused is True, 2.0))
        time.sleep(R.LIVENESS_S + 0.5)
        took = self.open_camera_and_time_video()
        self.assertLess(took, RESUME_TARGET_S)
        self.assertEqual(self.receiver.stats.connects, 1)


if __name__ == "__main__":
    unittest.main()
