"""Decoder selection (V2-PLAN M1): VA-API, then NVIDIA, then software; the choice and why in status/doctor."""

from __future__ import annotations

import faulthandler
import os
import tempfile
import time
import unittest
from unittest import mock

from iceperch import doctor as DR
from iceperch import pipeline as PL
from iceperch import status as ST
from iceperch.pipeline import OutputPipeline

from .support import LoopThread


class ChooseDecoderTest(unittest.TestCase):
    def test_order(self):
        self.assertEqual(PL.choose_decoder(["vah264dec", "nvh264dec", "avdec_h264"])[0], "vah264dec")
        self.assertEqual(PL.choose_decoder(["nvh264dec", "avdec_h264"])[0], "nvh264dec")
        name, why = PL.choose_decoder(["avdec_h264"])
        self.assertEqual(name, "avdec_h264")
        self.assertTrue(why.startswith("no GPU decoder"), why)

    def test_openh264_when_there_is_no_ffmpeg_decoder(self):
        # Fedora without RPM Fusion: no avdec_h264, but Cisco's OpenH264 is enabled by default.
        self.assertEqual(PL.choose_decoder(["avdec_h264", "openh264dec"])[0], "avdec_h264")
        name, why = PL.choose_decoder(["openh264dec"])
        self.assertEqual(name, "openh264dec")
        self.assertTrue(why.startswith("no GPU decoder"), why)
        self.assertEqual(PL.choose_decoder(["vah264dec", "openh264dec"])[0], "vah264dec")

    def test_none(self):
        with self.assertRaisesRegex(RuntimeError, "gstreamer1.0-libav.*openh264"):
            PL.choose_decoder([])

    def test_this_machine_follows_the_order(self):
        have = PL.available_decoders()
        if not have:
            self.skipTest("no decoder")
        self.assertEqual(PL.choose_decoder()[0], [d for d in PL.DECODERS if d in have][0])


class ChooseConvertTest(unittest.TestCase):
    def pick(self, decoder, gpu_convert=None, va=False, cuda=False):
        with mock.patch.object(PL, "gpu_convert_available", return_value=va), \
                mock.patch.object(PL, "cuda_convert_available", return_value=cuda):
            return PL.choose_convert(decoder, gpu_convert)

    def test_choices(self):
        self.assertEqual(self.pick("vah264dec", va=True), "vapostproc")
        self.assertEqual(self.pick("avdec_h264", va=True), "vapostproc")
        self.assertEqual(self.pick("nvh264dec", va=True, cuda=True), "vapostproc")
        self.assertEqual(self.pick("nvh264dec", cuda=True), "cuda")
        self.assertEqual(self.pick("avdec_h264", cuda=True), "cpu")  # CUDA only pays off behind nvh264dec
        self.assertEqual(self.pick("nvh264dec"), "cpu")
        self.assertEqual(self.pick("vah264dec", gpu_convert=False, va=True), "cpu")
        with self.assertRaises(RuntimeError):
            self.pick("avdec_h264", gpu_convert=True)


class FallbackTest(unittest.TestCase):
    """A GPU decoder that fails, or decodes nothing twice running, hands over to software for the run."""

    def setUp(self):
        faulthandler.dump_traceback_later(60, exit=True)
        if "vah264dec" not in PL.available_decoders() or "avdec_h264" not in PL.available_decoders():
            self.skipTest("needs vah264dec and avdec_h264")
        self.out = OutputPipeline(sink="fake", on_fatal=lambda m: self.fail(m))
        self.loop = LoopThread()
        self.out.start()

    def tearDown(self):
        self.out.stop()
        self.loop.stop()
        faulthandler.cancel_dump_traceback_later()

    def test_default_is_va_with_reason(self):
        snap = self.out.snapshot()
        self.assertEqual(snap["decoder"], "vah264dec")
        self.assertEqual(snap["decoder_reason"], "VA-API decoder found")

    def feed_garbage_until_retired(self):
        branch = self.out.open_branch({"camera": "test"})
        junk = os.urandom(30_000)
        deadline = time.monotonic() + PL.NO_OUTPUT_TIMEOUT_S + 3
        while not branch.removed and time.monotonic() < deadline:
            branch.push(b"\x00\x00\x00\x01\x65" + junk, keyframe=True)
            time.sleep(0.1)
        self.assertTrue(branch.removed)
        return branch

    def test_decodes_nothing_twice_falls_back(self):
        self.feed_garbage_until_retired()
        if self.out.decoder == "avdec_h264":  # the VA decoder posted an error on the garbage: also a fallback
            self.assertTrue(self.out.decoder_reason.startswith("fell back"))
            return
        self.assertEqual(self.out.decoder, "vah264dec", "one empty branch is not enough to give up")
        self.feed_garbage_until_retired()
        snap = self.out.snapshot()
        self.assertEqual(snap["decoder"], "avdec_h264")
        self.assertTrue(snap["decoder_reason"].startswith("fell back to software"), snap["decoder_reason"])
        self.assertEqual(snap["convert"], "vapostproc")  # the lane stays as it was


class ReportTest(unittest.TestCase):
    def snapshot(self, decoder: str, reason: str, convert: str) -> dict:
        return {
            "version": "0.1.0", "pid": 1, "uptime_s": 10.0,
            "camera": {"device": "/dev/video9", "label": "iPhone Camera", "mode": "placeholder", "decoder": decoder,
                       "decoder_reason": reason, "convert": convert, "colorimetry": "bt601", "output_fps": 30.0,
                       "module_version": "0.15.3"},
            "phone": {"state": "waiting", "target": "tcp://127.0.0.1:7341", "connects": 0, "info": None,
                      "rtt_ms": None, "last_error": "", "waiting_reason": "connecting"},
            "stream": {"mbps": None, "fps_received": None, "fps_decoded": None, "frames": 0, "keyframes": 0,
                       "dropped_waiting_for_keyframe": 0},
        }

    def test_status_shows_choice_and_why(self):
        text = ST.format_status(self.snapshot("nvh264dec", "no VA-API decoder; NVIDIA decoder found", "cuda"))
        self.assertIn("nvh264dec (NVIDIA, GPU), colour on the GPU (CUDA)", text)
        self.assertIn("why: no VA-API decoder; NVIDIA decoder found", text)

    def doctor_lines(self, snap: dict) -> list[DR.Check]:
        with tempfile.TemporaryDirectory() as d:
            sock = os.path.join(d, "iceperch.sock")
            server = ST.StatusServer(sock, snap)
            server.start()
            try:
                checks = DR.run_checks(DR.Env(root=d, status_socket=sock, usbmux_socket=os.path.join(d, "none")))
            finally:
                server.stop()
        return [c for c in checks if "decod" in c.text]

    def test_doctor_gpu(self):
        [c] = self.doctor_lines(self.snapshot("vah264dec", "VA-API decoder found", "vapostproc"))
        self.assertEqual(c.status, DR.OK)
        self.assertIn("vah264dec, colour on the GPU (VA-API decoder found)", c.text)

    def test_doctor_software_without_gpu_says_what_to_install(self):
        [c] = self.doctor_lines(self.snapshot("avdec_h264", PL.NO_GPU_HINT, "cpu"))
        self.assertEqual(c.status, DR.NOTE)
        self.assertTrue(any("mesa-va-drivers" in f for f in c.fix), c.fix)
        self.assertTrue(any("nvcodec" in f for f in c.fix), c.fix)

    def test_doctor_software_after_fallback(self):
        [c] = self.doctor_lines(self.snapshot("avdec_h264", "fell back to software: vah264dec failed: x", "vapostproc"))
        self.assertIn("restart", c.fix[0])


if __name__ == "__main__":
    unittest.main()
