"""The "no phone" frame: the packaged PNG, converted once to the fixed YUY2 1920x1080 sink format.

Checks the output pixels against the PNG's own RGB through the BT.601 limited-range matrix (the values
Firefox, the meeting browser, decodes this camera with; see pipeline.py), at points in flat areas.
"""

from __future__ import annotations

import filecmp
import threading
import time
import unittest
from pathlib import Path

import gi

gi.require_version("Gst", "1.0")
from gi.repository import Gst  # noqa: E402

from iceperch import pipeline as PL  # noqa: E402
from iceperch.pipeline import OutputPipeline  # noqa: E402

from .support import LoopThread  # noqa: E402

Gst.init(None)

REPO = Path(__file__).resolve().parents[2]
# Even x (YUY2 shares chroma across a pixel pair) in flat regions: top-left sky, bottom-left sky, ice face.
POINTS = [(40, 40), (40, 1040), (1700, 800)]


def png_rgb() -> tuple[int, int, bytes]:
    p = Gst.parse_launch(f'filesrc location="{PL.PLACEHOLDER_PNG}" ! pngdec ! videoconvert '
                         "! video/x-raw,format=RGB ! appsink name=out sync=false")
    p.set_state(Gst.State.PLAYING)
    sample = p.get_by_name("out").emit("try-pull-sample", 5 * Gst.SECOND)
    p.set_state(Gst.State.NULL)
    s = sample.get_caps().get_structure(0)
    buf = sample.get_buffer()
    # RGB rows of 1920 px are 5760 bytes, already 4-byte aligned: no row padding to skip.
    return s.get_value("width"), s.get_value("height"), buf.extract_dup(0, buf.get_size())


def bt601_limited(r: int, g: int, b: int) -> tuple[float, float, float]:
    y = 16 + (65.481 * r + 128.553 * g + 24.966 * b) / 255
    cb = 128 + (-37.797 * r - 74.203 * g + 112.0 * b) / 255
    cr = 128 + (112.0 * r - 93.786 * g - 18.214 * b) / 255
    return y, cb, cr


class PlaceholderTest(unittest.TestCase):
    def test_packaged_png_matches_brand_artwork(self):
        self.assertTrue(filecmp.cmp(PL.PLACEHOLDER_PNG, REPO / "brand/placeholder-1920x1080.png", shallow=False))

    def test_png_is_1920x1080(self):
        w, h, _ = png_rgb()
        self.assertEqual((w, h), (PL.WIDTH, PL.HEIGHT))

    def test_output_is_the_png_in_bt601_yuy2(self):
        w, _, rgb = png_rgb()
        frames: list[Gst.Sample] = []
        lock = threading.Lock()

        def on_frame(sample: Gst.Sample) -> None:
            with lock:
                if len(frames) < 5:
                    frames.append(sample)

        out = OutputPipeline(sink="app", on_frame=on_frame)
        loop = LoopThread()
        try:
            out.start()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                with lock:
                    if len(frames) >= 5:
                        break
                time.sleep(0.05)
            self.assertEqual(out.mode(), "placeholder")
        finally:
            out.stop()
            loop.stop()
        with lock:
            self.assertGreaterEqual(len(frames), 5, "no placeholder frames came out")
            sample = frames[-1]
        s = sample.get_caps().get_structure(0)
        self.assertEqual(s.get_string("format"), "YUY2")
        self.assertEqual((s.get_value("width"), s.get_value("height")), (1920, 1080))
        buf = sample.get_buffer()
        mapped = buf.extract_dup(0, buf.get_size())
        for x, y in POINTS:
            r, g, b = rgb[(y * w + x) * 3:(y * w + x) * 3 + 3]
            want = bt601_limited(r, g, b)
            off = (y * 1920 + x) * 2
            got_y, got_cb, _, got_cr = mapped[off:off + 4]
            for name, got, exp in zip(("Y", "Cb", "Cr"), (got_y, got_cb, got_cr), want):
                self.assertAlmostEqual(got, exp, delta=3, msg=f"{name} at {(x, y)}: rgb {(r, g, b)}")


if __name__ == "__main__":
    unittest.main()
