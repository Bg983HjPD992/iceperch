"""Colour: live video reaches the device as the reader's Y'CbCr values (BT.601 by default, BT.709 for the apps
in colour.py), whatever the stream's colorimetry.

Firefox displays the loopback as BT.601 limited range whatever its label (measured 2026-11-25, see
pipeline.VALUES_COLORIMETRY). The phone sends standard BT.709 HD, so both decode paths must convert it;
a BT.601 stream must pass through unchanged.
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
from iceperch.pipeline import OutputPipeline

from .support import LoopThread

RED_709 = (63, 102, 240)   # R'G'B' 255,0,0 in BT.709 limited range: what an unconverted stream would give
RED_601 = (81, 90, 240)    # the same red in BT.601 limited range: what the device must get
TOLERANCE = 3
PHONE_601 = "2:4:5:4"  # GStreamer range:matrix:transfer:primaries for the phone's 601 stream


def encode_solid_red(colorimetry: str, frames: int = 20) -> list[tuple[bytes, bool]]:
    """H.264 access units of a solid red 1080p picture encoded and tagged with `colorimetry`."""
    p = Gst.parse_launch(
        f"videotestsrc num-buffers={frames} pattern=solid-color foreground-color=0xffff0000 "
        f"! video/x-raw,format=I420,width=1920,height=1080,framerate=30/1,colorimetry={colorimetry} "
        "! x264enc tune=zerolatency speed-preset=ultrafast bframes=0 key-int-max=30 "
        "! h264parse config-interval=-1 ! video/x-h264,stream-format=byte-stream,alignment=au "
        "! appsink name=out sync=false")
    out = p.get_by_name("out")
    p.set_state(Gst.State.PLAYING)
    aus = []
    while True:
        sample = out.emit("try-pull-sample", 5 * Gst.SECOND)
        if sample is None:
            break
        buf = sample.get_buffer()
        aus.append((buf.extract_dup(0, buf.get_size()), not buf.has_flags(Gst.BufferFlags.DELTA_UNIT)))
    p.set_state(Gst.State.NULL)
    return aus


class ColourTest(unittest.TestCase):
    def check_decoder(self, decoder: str, stream: str, gpu_convert: bool | None = None, target: str = "bt601") -> None:
        if decoder not in PL.available_decoders():
            self.skipTest(f"{decoder} not available")
        if gpu_convert and not PL.gpu_convert_available():
            self.skipTest("vapostproc not available")
        faulthandler.dump_traceback_later(60, exit=True)
        centre: list[tuple[int, int, int]] = []
        lock = threading.Lock()

        def on_frame(sample: Gst.Sample) -> None:
            buf = sample.get_buffer()
            off = (540 * 1920 + 960) * 2  # YUY2: Y0 Cb Y1 Cr at an even pixel in the middle
            y, cb, _, cr = buf.extract_dup(off, 4)
            with lock:
                centre.append((y, cb, cr))

        out = OutputPipeline(sink="app", decoder=decoder, on_frame=on_frame, gpu_convert=gpu_convert)
        loop = LoopThread()
        want = RED_709 if target == "bt709" else RED_601
        try:
            out.start()
            out.set_values_matrix(target)
            aus = encode_solid_red(stream)
            self.assertTrue(aus and aus[0][1], "encoder did not start with a keyframe")
            branch = out.open_branch({"camera": "colour-test"})
            for au, key in aus:
                branch.push(au, key)
                time.sleep(1 / 30)
            time.sleep(0.3)
            with lock:
                live = [c for c in centre if c[2] > 200]  # Cr high = red, not the grey placeholder
            self.assertTrue(live, f"no red frames reached the output ({decoder})")
            got = live[-1]
            self.assertTrue(all(abs(a - b) <= TOLERANCE for a, b in zip(got, want)),
                            f"{decoder}, {stream} stream, {target} reader: device gets Y'CbCr {got}; want {want} "
                            f"(BT.601 {RED_601}, BT.709 {RED_709})")
        finally:
            out.stop()
            loop.stop()
            faulthandler.cancel_dump_traceback_later()

    # GPU conversion after the mix (vapostproc): the normal configuration.
    def test_va_path_converts_bt709_stream(self):
        self.check_decoder("vah264dec", "bt709", gpu_convert=True)

    def test_va_path_passes_bt601_stream(self):
        self.check_decoder("vah264dec", "bt601", gpu_convert=True)

    def test_software_decoder_gpu_convert_converts_bt709_stream(self):
        self.check_decoder("avdec_h264", "bt709", gpu_convert=True)

    def test_software_decoder_gpu_convert_passes_bt601_stream(self):
        self.check_decoder("avdec_h264", "bt601", gpu_convert=True)

    # The phone's BT.601 after CLIENT (PROTOCOL.md): SPS VUI 6/1/6 (SMPTE 170M primaries, BT.709 transfer,
    # BT.601 matrix). Not BT.709 primaries with a 601 matrix: vapostproc gets that one wrong (99,78,241).
    def test_va_path_passes_phone_bt601_stream(self):
        self.check_decoder("vah264dec", PHONE_601, gpu_convert=True)

    def test_software_decoder_gpu_convert_passes_phone_bt601_stream(self):
        self.check_decoder("avdec_h264", PHONE_601, gpu_convert=True)  # after a VA failure

    def test_software_path_passes_phone_bt601_stream(self):
        self.check_decoder("avdec_h264", PHONE_601, gpu_convert=False)

    # A reader that displays the camera as BT.709 (colour.py: Chrome, Chromium, OBS) gets BT.709 values.
    def test_va_path_bt709_reader(self):
        self.check_decoder("vah264dec", "bt709", gpu_convert=True, target="bt709")

    def test_software_decoder_gpu_convert_bt709_reader(self):
        self.check_decoder("avdec_h264", "bt709", gpu_convert=True, target="bt709")

    def test_software_path_bt709_reader(self):
        self.check_decoder("avdec_h264", "bt709", gpu_convert=False, target="bt709")

    def test_software_path_phone_bt601_stream_bt709_reader(self):
        # The phone was asked for 601 for an earlier reader and switches at its next IDR: until then convert.
        self.check_decoder("avdec_h264", PHONE_601, gpu_convert=False, target="bt709")

    def test_va_path_phone_bt601_stream_bt709_reader(self):
        self.check_decoder("vah264dec", PHONE_601, gpu_convert=True, target="bt709")

    # CPU conversion in the branch: the configuration without vapostproc.
    def test_software_path_converts_bt709_stream(self):
        self.check_decoder("avdec_h264", "bt709", gpu_convert=False)

    def test_software_path_passes_bt601_stream(self):
        self.check_decoder("avdec_h264", "bt601", gpu_convert=False)

    # OpenH264 (Fedora without RPM Fusion): it must hand the stream's colour tags on like avdec_h264 does.
    def test_openh264_converts_bt709_stream(self):
        self.check_decoder("openh264dec", "bt709", gpu_convert=False)

    def test_openh264_passes_phone_bt601_stream(self):
        self.check_decoder("openh264dec", PHONE_601, gpu_convert=False)

    def test_openh264_phone_bt601_stream_bt709_reader(self):
        self.check_decoder("openh264dec", PHONE_601, gpu_convert=False, target="bt709")


if __name__ == "__main__":
    unittest.main()
