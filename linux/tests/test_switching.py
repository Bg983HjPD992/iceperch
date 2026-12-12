"""End-to-end: fakephone → receiver → output pipeline (appsink), checking the product rules:

- the output always runs at 30 fps in one fixed format, phone or no phone;
- placeholder with no phone; live within 3 s of the phone appearing;
- on loss: the last frame held for 2 s, then the placeholder;
- reconnects, stalls, resolution changes and decoder garbage never interrupt the output.
"""

from __future__ import annotations

import faulthandler
import os
import signal
import time
import unittest

from iceperch import pipeline as PL
from iceperch.pipeline import OutputPipeline
from iceperch.receiver import Receiver

from .support import FakePhoneProcess, FrameRecorder, LoopThread, free_port

EXPECTED_CAPS = "video/x-raw, format=(string)YUY2, width=(int)1920, height=(int)1080, framerate=(fraction)30/1"
MAX_OUTPUT_GAP = 0.15  # seconds; 30 fps is 0.033, allow scheduler jitter but never a stall


class SwitchingBase(unittest.TestCase):
    decoder: str | None = None
    gpu_convert: bool | None = None  # None: what the service picks (GPU when vapostproc exists)

    def setUp(self):
        faulthandler.dump_traceback_later(60, exit=True)  # a hang dumps every thread's stack and fails
        if self.decoder and self.decoder not in PL.available_decoders():
            self.skipTest(f"{self.decoder} not available")
        if self.gpu_convert and not PL.gpu_convert_available():
            self.skipTest("vapostproc not available")
        self.rec = FrameRecorder()
        self.out = OutputPipeline(sink="app", decoder=self.decoder, on_frame=self.rec,
                                  on_fatal=lambda m: self.fail(f"fatal pipeline error: {m}"),
                                  gpu_convert=self.gpu_convert)
        self.loop = LoopThread()
        self.out.start()
        self.port = free_port()
        self.phones: list[FakePhoneProcess] = []
        self.receiver: Receiver | None = None
        self.t_start = time.monotonic()

    def tearDown(self):
        if self.receiver:
            self.receiver.stop()
            self.receiver.join(3)
        for p in self.phones:
            p.kill()
        self.out.stop()
        self.loop.stop()
        faulthandler.cancel_dump_traceback_later()

    # helpers
    def phone(self, *args: str) -> FakePhoneProcess:
        p = FakePhoneProcess(self.port, *args)
        self.phones.append(p)
        return p

    def connect_receiver(self) -> None:
        self.receiver = Receiver(f"tcp://127.0.0.1:{self.port}", self.out)
        self.receiver.start()

    def settle_placeholder(self) -> None:
        time.sleep(1.0)
        self.rec.learn_placeholder()

    def assert_output_invariants(self) -> None:
        frames = self.rec.snapshot()
        self.assertGreater(len(frames), 10)
        caps = self.rec.caps_seen()
        self.assertEqual(len(caps), 1, f"sink caps changed: {caps}")
        seen = caps.pop()
        self.assertTrue(PL.Gst.Caps.from_string(seen).is_subset(PL.Gst.Caps.from_string(EXPECTED_CAPS)), seen)
        self.assertIn("framerate=(fraction)30/1", frames[0].caps)
        # skip the first 0.5 s (pipeline preroll) for gap/rate checks
        steady_from = frames[0].t + 0.5
        gap = self.rec.max_gap(steady_from)
        self.assertLess(gap, MAX_OUTPUT_GAP, f"output stalled for {gap * 1000:.0f} ms")
        steady = self.rec.between(steady_from, frames[-1].t)
        fps = (len(steady) - 1) / (steady[-1].t - steady[0].t)
        self.assertAlmostEqual(fps, 30, delta=1.5, msg=f"output ran at {fps:.1f} fps")

    def dump_phone_logs(self) -> str:
        return "\n".join(p.log_text() for p in self.phones)


class PlaceholderTest(SwitchingBase):
    def test_placeholder_at_30fps_without_phone(self):
        time.sleep(2.0)
        self.rec.learn_placeholder()
        self.assertEqual(self.out.mode(), "placeholder")
        self.assert_output_invariants()


class LifecycleMixin:
    """The main scenario, run once per decoder."""

    def test_connect_resize_unplug_hold_replug(self):
        self.connect_receiver()      # service starts first, as it does at login
        self.settle_placeholder()

        # Phone appears -> live within 3 s.
        p1 = self.phone()
        live = self.rec.wait_live(3.0, after=p1.ready_at)
        self.assertIsNotNone(live, "no live video within 3 s of the phone appearing\n" + self.dump_phone_logs())
        time.sleep(1.5)
        self.assertEqual(self.out.mode(), "live")
        recent = self.rec.between(time.monotonic() - 1.0, time.monotonic())
        self.assertFalse(any(self.rec.is_placeholder(f) for f in recent))
        self.assertGreater(len({f.crc for f in recent}), 10, "live frames are not changing")

        # Heat step-down: phone switches to 720p. Output format must not change; video continues.
        p1.signal(signal.SIGUSR1)
        t_hot = time.monotonic()
        time.sleep(2.0)
        after_hot = self.rec.between(t_hot + 1.0, time.monotonic())
        self.assertGreater(len({f.crc for f in after_hot}), 10, "video froze after 720p switch")
        self.assertGreaterEqual(self.receiver.stats.keyframes, 2)

        # Cable yanked: last frame held ~2 s, then placeholder.
        t_kill = p1.kill()
        ph = self.rec.wait_for(self.rec.is_placeholder, 4.0, after=t_kill)
        self.assertIsNotNone(ph, "placeholder never came back after the phone went away")
        held = self.rec.between(t_kill + 0.3, ph.t)
        self.assertTrue(held and len({f.crc for f in held}) == 1 and not self.rec.is_placeholder(held[0]),
                        "expected one frozen live frame during the hold; got "
                        + self.rec.describe(t_kill - 0.2, ph.t + 0.1, t_kill))
        self.assertAlmostEqual(ph.t - t_kill, PL.HOLD_S, delta=0.45,
                               msg=f"placeholder after {ph.t - t_kill:.2f} s, want {PL.HOLD_S}")

        # Replug: live again within 3 s.
        p2 = self.phone("--camera", "front")
        live2 = self.rec.wait_live(3.0, after=p2.ready_at)
        self.assertIsNotNone(live2, "no live video within 3 s of replug\n" + self.dump_phone_logs())
        time.sleep(0.5)

        self.assert_output_invariants()
        self.assertEqual(self.receiver.stats.connects, 2)


class LifecycleVA(LifecycleMixin, SwitchingBase):
    decoder = "vah264dec"


class LifecycleSoftware(LifecycleMixin, SwitchingBase):
    decoder = "avdec_h264"


class LifecycleOpenH264(LifecycleMixin, SwitchingBase):
    """Fedora's software decoder without RPM Fusion."""
    decoder = "openh264dec"


class LifecycleCPUConvert(LifecycleMixin, SwitchingBase):
    """No vapostproc: videoconvertscale converts in the live lane."""
    decoder = "avdec_h264"
    gpu_convert = False


class FailureModesTest(SwitchingBase):
    def test_stall_shows_placeholder_after_2s_then_recovers(self):
        self.connect_receiver()
        self.settle_placeholder()
        p = self.phone("--stall-after", "2")
        self.assertIsNotNone(self.rec.wait_live(3.0, after=p.ready_at))
        # Phone keeps the socket and PINGs but stops sending frames.
        ph = self.rec.wait_for(self.rec.is_placeholder, 5.0)
        self.assertIsNotNone(ph, "a stalled link never fell back to the placeholder")
        # The stall began at the last frame that differed from the one before it.
        frames = self.rec.between(0, ph.t)
        stall_began = frames[max(i for i in range(1, len(frames)) if frames[i].crc != frames[i - 1].crc)].t
        self.assertAlmostEqual(ph.t - stall_began, PL.HOLD_S, delta=0.45)
        # The receiver declares the link dead, reconnects, the phone streams again (stall is per connection).
        self.assertIsNotNone(self.rec.wait_live(3.5, after=ph.t), "no recovery after stall")
        self.assertGreaterEqual(self.receiver.stats.connects, 2)

    def test_every_hold_ends_straight_on_the_placeholder(self):
        """Each live -> placeholder change goes held frame -> placeholder, nothing in between.

        The lane is hidden by setting its compositor pad's alpha to 0. Done from the main thread, that once
        raced the compositor and sent out one black frame at the end of the hold (2026-12-08).
        """
        self.connect_receiver()
        self.settle_placeholder()
        self.phone("--stall-after", "0.7")  # every connection: 0.7 s live, then stall -> hold -> placeholder
        transitions = 0
        deadline = time.monotonic() + 40
        while transitions < 8 and time.monotonic() < deadline:
            time.sleep(1.0)
            frames = self.rec.snapshot()
            transitions = sum(1 for a, b in zip(frames, frames[1:])
                              if not self.rec.is_placeholder(a) and self.rec.is_placeholder(b))
        self.assertGreaterEqual(transitions, 8, "too few live -> placeholder transitions")
        frames = self.rec.snapshot()
        for i in range(10, len(frames)):
            if self.rec.is_placeholder(frames[i]) and not self.rec.is_placeholder(frames[i - 1]):
                before = frames[i - 10:i]
                self.assertEqual(len({f.crc for f in before}), 1,
                                 "the hold did not end straight on the placeholder: "
                                 + self.rec.describe(before[0].t, frames[i].t + 0.01, frames[i].t))
        self.assert_output_invariants()

    def test_five_quick_unplug_replug_cycles_never_show_placeholder(self):
        # SPEC milestone 2: unplug/replug 5 times; video back within 3 s each time.
        # Here each connection drops after 1.5 s and the receiver reconnects in ~0.25 s, inside the
        # 2 s hold, so the viewer should see a brief freeze but never the placeholder.
        self.connect_receiver()
        self.settle_placeholder()
        p = self.phone("--drop-after", "1.5")
        first = self.rec.wait_live(3.0, after=p.ready_at)
        self.assertIsNotNone(first)
        deadline = time.monotonic() + 15
        while self.receiver.stats.connects < 6 and time.monotonic() < deadline:
            time.sleep(0.1)
        time.sleep(1.0)
        self.assertGreaterEqual(self.receiver.stats.connects, 6, self.dump_phone_logs())
        after_first = self.rec.between(first.t, time.monotonic())
        self.assertFalse(any(self.rec.is_placeholder(f) for f in after_first),
                         "placeholder flashed during a quick reconnect")
        # old branches must have been cleaned up, not piled up in the compositor
        self.assertLessEqual(len(self.out.branches), 2)
        self.assertLessEqual(len(self.out.mix.sinkpads), 3)
        self.assert_output_invariants()

    def test_garbage_into_decoder_does_not_disturb_output(self):
        self.settle_placeholder()
        branch = self.out.open_branch({"camera": "test"})
        junk = os.urandom(50_000)
        for i in range(60):
            if not branch.push(b"\x00\x00\x00\x01\x65" + junk[i * 700:(i + 1) * 700 + 20000], keyframe=True):
                break
            time.sleep(1 / 30)
        deadline = time.monotonic() + PL.NO_OUTPUT_TIMEOUT_S + 2
        while not branch.removed and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertTrue(branch.removed, "branch fed garbage was never retired")
        self.assertEqual(self.out.mode(), "placeholder")
        recent = self.rec.between(time.monotonic() - 0.5, time.monotonic())
        self.assertTrue(recent and all(self.rec.is_placeholder(f) for f in recent))
        self.assert_output_invariants()


if __name__ == "__main__":
    unittest.main()
