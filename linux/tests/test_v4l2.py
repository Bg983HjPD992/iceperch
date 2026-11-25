"""The real device: the service writes /dev/videoN, an independent v4l2src reader (standing in for a
browser) stays open the whole time while the phone comes and goes.

Needs a writable v4l2loopback device nobody else is using. Picks $PHONECAM_TEST_DEVICE, else the
"iPhone Camera" loopback, else the only loopback device; skips otherwise.
"""

from __future__ import annotations

import faulthandler
import os
import re
import shutil
import subprocess
import threading
import time
import unittest

import gi

gi.require_version("Gst", "1.0")
from gi.repository import Gst  # noqa: E402

from phonecam import pipeline as PL
from phonecam.pipeline import OutputPipeline
from phonecam.receiver import Receiver

from .support import FakePhoneProcess, FrameRecorder, LoopThread, free_port


def pick_device() -> str | None:
    if os.environ.get("PHONECAM_TEST_DEVICE"):
        return os.environ["PHONECAM_TEST_DEVICE"]
    devices = PL.list_loopback_devices()
    for dev, label in devices:
        if label == PL.CAMERA_LABEL:
            return dev
    return devices[0][0] if len(devices) == 1 else None


DEVICE = pick_device()


@unittest.skipUnless(DEVICE and os.access(DEVICE, os.R_OK | os.W_OK), "no writable v4l2loopback device")
class V4l2DeviceTest(unittest.TestCase):
    def setUp(self):
        faulthandler.dump_traceback_later(60, exit=True)  # a hang dumps every thread's stack and fails
        self.loop = LoopThread()
        self.out = OutputPipeline(sink="v4l2", device=DEVICE,
                                  on_fatal=lambda m: self.reader_errors.append(f"service fatal: {m}"))
        self.reader_errors: list[str] = []
        self.out.start()
        self.port = free_port()
        self.receiver = Receiver(f"tcp://127.0.0.1:{self.port}", self.out)
        self.receiver.start()
        self.phones: list[FakePhoneProcess] = []
        time.sleep(0.5)  # exclusive_caps=1: the device is a capture device only once a producer is writing

        # Reader: what a browser does, minus the browser.
        self.rec = FrameRecorder()
        self.reader = Gst.parse_launch(
            f"v4l2src device={DEVICE} ! video/x-raw,format=YUY2,width=1920,height=1080 "
            f"! appsink name=sink emit-signals=true sync=false max-buffers=2 drop=true")
        sink = self.reader.get_by_name("sink")
        sink.connect("new-sample", lambda s: (self.rec(s.emit("pull-sample")), Gst.FlowReturn.OK)[1])
        bus = self.reader.get_bus()
        bus.add_signal_watch()
        bus.connect("message::error", lambda b, m: self.reader_errors.append(m.parse_error()[0].message))
        bus.connect("message::eos", lambda b, m: self.reader_errors.append("EOS"))
        self.assertNotEqual(self.reader.set_state(Gst.State.PLAYING), Gst.StateChangeReturn.FAILURE,
                            f"cannot open {DEVICE} for reading")

    def tearDown(self):
        self.reader.set_state(Gst.State.NULL)
        self.receiver.stop()
        self.receiver.join(3)
        for p in self.phones:
            p.kill()
        self.out.stop()
        self.loop.stop()
        faulthandler.cancel_dump_traceback_later()

    def test_reader_never_loses_the_device(self):
        time.sleep(1.5)
        self.rec.learn_placeholder()

        p1 = FakePhoneProcess(self.port)
        self.phones.append(p1)
        self.assertIsNotNone(self.rec.wait_live(3.0, after=p1.ready_at), "reader never saw live video")
        time.sleep(1.0)

        t_kill = p1.kill()
        ph = self.rec.wait_for(self.rec.is_placeholder, 4.0, after=t_kill)
        self.assertIsNotNone(ph, "reader never saw the placeholder after unplug")
        self.assertAlmostEqual(ph.t - t_kill, PL.HOLD_S, delta=0.5)

        p2 = FakePhoneProcess(self.port)
        self.phones.append(p2)
        self.assertIsNotNone(self.rec.wait_live(3.0, after=p2.ready_at), "reader never saw video after replug")
        time.sleep(0.5)

        self.assertEqual(self.reader_errors, [], "the reader lost the device")
        caps = self.rec.caps_seen()
        self.assertEqual(len(caps), 1, f"reader saw caps change: {caps}")
        self.assertIn("framerate=(fraction)30/1", caps.pop())
        frames = self.rec.snapshot()
        steady = self.rec.between(frames[0].t + 0.5, frames[-1].t)
        fps = (len(steady) - 1) / (steady[-1].t - steady[0].t)
        self.assertAlmostEqual(fps, 30, delta=1.5, msg=f"reader got {fps:.1f} fps")
        self.assertLess(self.rec.max_gap(frames[0].t + 0.5), 0.2)


@unittest.skipUnless(DEVICE and os.access(DEVICE, os.R_OK | os.W_OK), "no writable v4l2loopback device")
@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
class V4l2TimestampTest(unittest.TestCase):
    """Readers get CLOCK_MONOTONIC frame timestamps, like a real webcam's.

    v4l2loopback 0.13+ passes the writer's timestamps through. Pipeline running time (seconds since the
    service started) made Firefox drop every frame once the camera had been up for a while. ffmpeg with
    `-ts default` reports the raw device timestamp; GStreamer's v4l2src would hide it.
    """

    def test_timestamps_are_monotonic_clock(self):
        faulthandler.dump_traceback_later(60, exit=True)
        loop = LoopThread()
        out = OutputPipeline(sink="v4l2", device=DEVICE)
        try:
            out.start()
            time.sleep(1.5)  # running time is now ~1.5 s; CLOCK_MONOTONIC is the machine's uptime
            before = time.monotonic()
            res = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-ts", "default", "-f", "v4l2",
                                  "-i", DEVICE, "-frames:v", "3", "-f", "null", "-"],
                                 capture_output=True, text=True, timeout=20)
            after = time.monotonic()
            m = re.search(r"start: ([0-9.]+)", res.stderr)
            self.assertIsNotNone(m, f"ffmpeg read no frames: {res.stderr[-400:]}")
            start = float(m.group(1))
            self.assertTrue(before - 1.0 <= start <= after,
                            f"device timestamp {start:.3f} s is not CLOCK_MONOTONIC "
                            f"({before:.3f}..{after:.3f}); a reader would see stale frames")
        finally:
            out.stop()
            loop.stop()
            faulthandler.cancel_dump_traceback_later()


if __name__ == "__main__":
    unittest.main()
