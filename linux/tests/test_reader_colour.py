"""Per-app colour (V2-PLAN M2.5): the camera's Y'CbCr matrix follows the app that has it open.

colour.py says which apps read the camera as BT.709. Switching changes the live lane's conversion and which
placeholder copy shows; the sink caps must never change, and no odd frame (black, half-converted) may go out.
"""

from __future__ import annotations

import faulthandler
import threading
import time
import unittest

import gi

gi.require_version("Gst", "1.0")
from gi.repository import Gst  # noqa: E402

from iceperch import pipeline as PL
from iceperch.colour import matrix_for
from iceperch.pipeline import OutputPipeline
from iceperch.receiver import Receiver
from iceperch.viewers import ManualViewers

from .support import LoopThread
from .test_client import BT709, PHONE_601, ClientBase
from .test_colour import RED_601, RED_709, TOLERANCE, encode_solid_red


class TableTest(unittest.TestCase):
    def test_matrix_for(self):
        self.assertEqual(matrix_for([]), "bt601")
        self.assertEqual(matrix_for(["firefox-bin"]), "bt601")
        self.assertEqual(matrix_for(["zoom"]), "bt601")
        self.assertEqual(matrix_for(["chrome"]), "bt709")
        self.assertEqual(matrix_for(["chromium"]), "bt709")
        self.assertEqual(matrix_for(["obs"]), "bt709")
        self.assertEqual(matrix_for(["somethingnew"]), "bt601")      # unknown: what v1 did
        self.assertEqual(matrix_for(["chrome", "firefox-bin"]), "bt601")  # 0.12, two readers: the default
        self.assertEqual(matrix_for(["chrome", "obs"]), "bt709")


def centre(sample: Gst.Sample) -> tuple[int, int, int]:
    buf = sample.get_buffer()
    y, cb, _, cr = buf.extract_dup((540 * 1920 + 960) * 2, 4)
    return y, cb, cr


def close(got, want) -> bool:
    return all(abs(a - b) <= TOLERANCE for a, b in zip(got, want))


class SwitchTest(unittest.TestCase):
    decoder = "vah264dec"
    gpu_convert = True

    def setUp(self):
        if self.decoder not in PL.available_decoders():
            self.skipTest(f"{self.decoder} not available")
        if self.gpu_convert and not PL.gpu_convert_available():
            self.skipTest("vapostproc not available")
        faulthandler.dump_traceback_later(60, exit=True)
        self.frames: list[tuple[float, tuple[int, int, int], str]] = []
        self.lock = threading.Lock()

        def on_frame(sample):
            with self.lock:
                self.frames.append((time.monotonic(), centre(sample), sample.get_caps().to_string()))

        self.out = OutputPipeline(sink="app", decoder=self.decoder, on_frame=on_frame, gpu_convert=self.gpu_convert)
        self.loop = LoopThread()
        self.out.start()

    def tearDown(self):
        self.out.stop()
        self.loop.stop()
        faulthandler.cancel_dump_traceback_later()

    def snapshot(self, t0: float = 0.0):
        with self.lock:
            return [f for f in self.frames if f[0] >= t0]

    def test_placeholder_switches_cleanly(self):
        time.sleep(1.0)
        p601 = self.snapshot()[-1][1]
        for matrix in ("bt709", "bt601", "bt709", "bt601"):
            self.out.set_values_matrix(matrix)
            time.sleep(0.4)
        frames = self.snapshot(time.monotonic() - 1.7)
        values = {f[1] for f in frames}
        self.assertLessEqual(len(values), 2, f"odd frames while switching the placeholder: {values}")
        self.assertEqual(self.snapshot()[-1][1], p601)
        self.assertEqual(len({f[2] for f in self.snapshot()}), 1, "sink caps changed")
        gaps = [b[0] - a[0] for a, b in zip(frames, frames[1:])]
        self.assertLess(max(gaps), 0.15)

    def test_live_video_switches_cleanly(self):
        aus = encode_solid_red("bt709", frames=150)  # 5 s of red
        branch = self.out.open_branch({"camera": "switch-test"})
        marks = {}

        def feed():
            for au, key in aus:
                branch.push(au, key)
                time.sleep(1 / 30)

        t = threading.Thread(target=feed)
        t.start()
        time.sleep(1.2)
        marks["709"] = time.monotonic()
        self.out.set_values_matrix("bt709")
        time.sleep(1.5)
        marks["601"] = time.monotonic()
        self.out.set_values_matrix("bt601")
        time.sleep(1.5)
        t.join()
        live = lambda f: f[1][2] > 200  # Cr high: red, not the placeholder  # noqa: E731
        before = [f for f in self.snapshot() if live(f) and f[0] < marks["709"]]
        as709 = [f for f in self.snapshot(marks["709"] + 0.2) if live(f) and f[0] < marks["601"]]
        as601 = [f for f in self.snapshot(marks["601"] + 0.2) if live(f)]
        self.assertTrue(before and as709 and as601, "no live frames in some phase")
        self.assertTrue(all(close(f[1], RED_601) for f in before), before[-1])
        self.assertTrue(all(close(f[1], RED_709) for f in as709), as709[-1])
        self.assertTrue(all(close(f[1], RED_601) for f in as601), as601[-1])
        # Around each switch: only red in one matrix or the other, never black or anything in between.
        window = self.snapshot(marks["709"] - 0.2)
        odd = [f[1] for f in window if live(f) and not (close(f[1], RED_601) or close(f[1], RED_709))]
        self.assertFalse(odd, f"half-converted frames: {odd[:3]}")
        dark = [f for f in window if f[0] < marks["601"] + 1.0 and f[1][0] < 30]
        self.assertFalse(dark, "black frame during a switch")
        self.assertEqual(len({f[2] for f in self.snapshot()}), 1, "sink caps changed")


class SwitchSoftwareTest(SwitchTest):
    decoder = "avdec_h264"
    gpu_convert = False


class ReaderColourEndToEnd(ClientBase):
    """Software decoding: the phone is asked for the reader's matrix, so the CPU never converts."""
    decoder = "avdec_h264"
    gpu_convert = False

    def connect_receiver(self) -> None:
        self.viewers = ManualViewers(on_change=lambda names: names and self.out.set_values_matrix(matrix_for(names)))
        self.receiver = Receiver(f"tcp://127.0.0.1:{self.port}", self.out, self.viewers)
        self.receiver.start()

    def test_chrome_then_firefox(self):
        self.connect_receiver()
        self.settle_placeholder()
        p = self.phone()
        self.assertTrue(self.wait_for(lambda: self.receiver.stats.paused is True, 2.0), p.log_text())
        self.viewers.set_viewing(True, ["chrome"])
        self.assertIsNotNone(self.rec.wait_live(1.5), p.log_text())
        self.assertEqual(self.wait_colorimetry(BT709, 2.0), BT709)
        self.assertEqual(self.receiver.stats.matrix, "bt709")
        self.assertEqual(self.out.values_matrix, "bt709")
        self.viewers.set_viewing(False)
        time.sleep(0.5)
        self.viewers.set_viewing(True, ["firefox-bin"])
        self.assertEqual(self.wait_colorimetry(PHONE_601, 2.0), PHONE_601, p.log_text())
        self.assertEqual(self.receiver.stats.matrix, "bt601")
        self.assertEqual(self.out.values_matrix, "bt601")
        self.assertEqual(self.receiver.stats.connects, 1)
        self.assert_output_invariants()

    def wait_for(self, pred, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if pred():
                return True
            time.sleep(0.02)
        return pred()


if __name__ == "__main__":
    unittest.main()
