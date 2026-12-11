"""CLIENT (PROTOCOL.md, V2-PLAN M1): the laptop tells the phone which colour matrix to send.

BT.709 when decoding and the 709->601 step both run on the GPU; BT.601 otherwise, so the CPU never does the
matrix conversion. Checked end to end against fakephone, which honours CLIENT like the phone does: the
decoder's output colorimetry is what the stream's SPS VUI says.
"""

from __future__ import annotations

import time
import unittest

import gi

gi.require_version("Gst", "1.0")
from gi.repository import GLib, Gst  # noqa: E402

from iceperch import pipeline as PL

from .test_switching import SwitchingBase

# GStreamer colorimetry strings (range:matrix:transfer:primaries) as the decoder reports them.
PHONE_601 = "2:4:5:4"   # limited range, BT.601 matrix, BT.709 transfer, SMPTE 170M primaries: the phone's 601
BT709 = "bt709"


class ClientBase(SwitchingBase):
    def decoded_colorimetry(self) -> str | None:
        branch = self.out.branches[-1] if self.out.branches else None
        if branch is None or branch.removed:
            return None
        caps = branch.decoder.get_static_pad("src").get_current_caps()
        return caps.get_structure(0).get_string("colorimetry") if caps else None

    def wait_colorimetry(self, want: str, timeout: float) -> str | None:
        deadline = time.monotonic() + timeout
        got = None
        while time.monotonic() < deadline:
            got = self.decoded_colorimetry()
            if got == want:
                return got
            time.sleep(0.05)
        return got

    def start_live(self, *phone_args: str):
        self.connect_receiver()
        self.settle_placeholder()
        p = self.phone(*phone_args)
        self.assertIsNotNone(self.rec.wait_live(3.0, after=p.ready_at), self.dump_phone_logs())
        return p


class SoftwareAsksFor601(ClientBase):
    decoder = "avdec_h264"
    gpu_convert = False

    def test_software_path_gets_bt601_from_the_phone(self):
        p = self.start_live()
        got = self.wait_colorimetry(PHONE_601, 3.0)
        self.assertEqual(got, PHONE_601, "stream never switched to BT.601\n" + p.log_text())
        self.assertEqual(self.receiver.stats.matrix, "bt601")
        self.assertIn("CLIENT {'matrix': 'bt601'", p.log_text())
        self.assertNotIn("FORMAT", p.log_text(), "a matrix change must not send FORMAT")
        time.sleep(1.0)
        recent = self.rec.between(time.monotonic() - 1.0, time.monotonic())
        self.assertGreater(len({f.crc for f in recent}), 10, "video froze after the matrix change")
        self.assertEqual(self.receiver.stats.connects, 1, "the matrix change cost a reconnect")
        self.assert_output_invariants()

    def test_old_phone_ignores_client_and_still_streams(self):
        p = self.start_live("--old")
        time.sleep(1.5)
        self.assertEqual(self.decoded_colorimetry(), BT709)
        self.assertEqual(self.receiver.stats.matrix, "bt601")  # asked; an old phone skips it
        recent = self.rec.between(time.monotonic() - 1.0, time.monotonic())
        self.assertGreater(len({f.crc for f in recent}), 10, p.log_text())
        self.assert_output_invariants()


class GpuKeeps709(ClientBase):
    decoder = "vah264dec"
    gpu_convert = True

    def test_gpu_path_keeps_bt709(self):
        p = self.start_live()
        time.sleep(1.5)
        self.assertEqual(self.receiver.stats.matrix, "bt709")
        self.assertEqual(self.decoded_colorimetry(), BT709)
        self.assertIn("CLIENT {'matrix': 'bt709'", p.log_text())

    def test_va_failure_mid_run_switches_the_phone_to_601(self):
        """A VA decoder error switches the service to avdec_h264; the phone is asked for BT.601."""
        p = self.start_live()
        branch = self.out.branches[-1]
        err = GLib.Error.new_literal(Gst.StreamError.quark(), "injected VA failure", Gst.StreamError.DECODE)
        branch.decoder.post_message(Gst.Message.new_error(branch.decoder, err, "test"))
        deadline = time.monotonic() + 3
        while self.out.decoder != "avdec_h264" and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(self.out.decoder, "avdec_h264")
        self.assertEqual(self.wait_colorimetry(PHONE_601, 4.0), PHONE_601, p.log_text())
        self.assertEqual(self.receiver.stats.matrix, "bt601")
        live = self.rec.wait_live(2.0)
        self.assertIsNotNone(live, "no live video after the fallback")
        self.assert_output_invariants()


class MatrixChoice(unittest.TestCase):
    def test_phone_matrix_rule(self):
        out = PL.OutputPipeline.__new__(PL.OutputPipeline)  # the rule only; no pipeline needed
        for decoder, gpu, reader, want in [
                ("vah264dec", True, "bt601", "bt709"), ("vah264dec", True, "bt709", "bt709"),
                ("vah264dec", False, "bt601", "bt601"), ("avdec_h264", True, "bt601", "bt601"),
                ("avdec_h264", False, "bt601", "bt601"), ("nvh264dec", True, "bt601", "bt709"),
                ("nvh264dec", False, "bt601", "bt601"),
                # software paths: whatever the reader wants, so the CPU never converts between matrices
                ("avdec_h264", False, "bt709", "bt709"), ("vah264dec", False, "bt709", "bt709")]:
            out.decoder, out.gpu_convert, out.values_matrix = decoder, gpu, reader
            self.assertEqual(out.phone_matrix(), want, (decoder, gpu, reader))


if __name__ == "__main__":
    unittest.main()
