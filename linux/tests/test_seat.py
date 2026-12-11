"""More than one user logged in (V2-PLAN M1): only the active session's service holds the camera and the phone.

Two services stand in for two users: each has its own status socket and a seat file in place of logind's
User.State. Both target the same loopback device ($ICEPERCH_TEST_DEVICE only: never the real camera) and the
same fakephone. Switching the "active" user back and forth, the camera follows, and the device never has two
writers at once.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from iceperch import status as ST
from iceperch.seat import SeatWatcher

from .support import FakePhoneProcess, free_port

LINUX = str(Path(__file__).resolve().parent.parent)
DEVICE = os.environ.get("ICEPERCH_TEST_DEVICE")


class SeatWatcherTest(unittest.TestCase):
    def test_states(self):
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "seat")
            w = SeatWatcher(state_file=f)
            self.assertEqual(w.active(), (True, "no logind: this user owns the camera"))  # no answer: own it
            for state, want in (("active", True), ("online", False), ("lingering", False), ("closing", False)):
                Path(f).write_text(state)
                self.assertEqual(w.active()[0], want, state)

    def test_logind_on_this_machine(self):
        state = SeatWatcher().state()
        self.assertIn(state, (None, "active", "online", "lingering", "closing", "offline"))

    def test_logind_query_never_blocks(self):
        """After the startup read, active() returns at once and the answer arrives on the main loop."""
        from gi.repository import GLib

        w = SeatWatcher()
        if w._bus is None:
            self.skipTest("no system bus")
        first = w.active()
        ctx = GLib.MainContext.default()
        for _ in range(20):
            t = time.perf_counter()
            self.assertEqual(w.active(), first)
            self.assertLess(time.perf_counter() - t, 0.005, "active() waited for logind")
            deadline = time.monotonic() + 1.0
            while w._pending and time.monotonic() < deadline:
                ctx.iteration(False)
            self.assertFalse(w._pending, "logind's reply never arrived")

    def test_hung_logind_keeps_last_state(self):
        """A query that never answers: the last known state stays and no second query piles up."""
        w = SeatWatcher(state_file=None)
        w._state, w._pending = "online", True  # a query in flight that never answers
        sent = []
        if w._bus is not None:
            w._bus = type("Bus", (), {"call": lambda *a: sent.append(a)})()
        for _ in range(3):
            self.assertEqual(w.active()[0], False)
        self.assertEqual(sent, [])


@unittest.skipUnless(DEVICE, "set ICEPERCH_TEST_DEVICE to a spare v4l2loopback device")
class TwoUsersTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="iceperch-seat-"))
        self.port = free_port()
        self.phone = FakePhoneProcess(self.port)
        self.users = {}
        for name, state in (("a", "active"), ("b", "online")):
            seat, sock = self.tmp / f"{name}.seat", str(self.tmp / f"{name}.sock")
            seat.write_text(state)
            log = open(self.tmp / f"{name}.log", "w")
            proc = subprocess.Popen(
                [sys.executable, "-m", "iceperch", "run", "--device", DEVICE, "--connect",
                 f"tcp://127.0.0.1:{self.port}", "--status-socket", sock, "--seat-file", str(seat), "--no-notify"],
                cwd=LINUX, stdout=log, stderr=subprocess.STDOUT)
            self.users[name] = (proc, seat, sock)
            self.addCleanup(log.close)

    def tearDown(self):
        for proc, _, _ in self.users.values():
            if proc.poll() is None:
                proc.terminate()
                proc.wait(10)
        self.phone.kill()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def logs(self) -> str:
        return "\n".join(f"--- {n}\n" + (self.tmp / f"{n}.log").read_text() for n in self.users)

    def status(self, name: str) -> dict | None:
        try:
            st = ST.read_status(self.users[name][2])
        except (OSError, ValueError):
            return None
        return None if st.get("starting") else st

    def holds_device(self, name: str) -> bool:
        pid = self.users[name][0].pid
        try:
            fds = os.listdir(f"/proc/{pid}/fd")
        except FileNotFoundError:
            return False
        for fd in fds:
            try:
                if os.readlink(f"/proc/{pid}/fd/{fd}") == DEVICE:
                    return True
            except OSError:
                pass
        return False

    def wait_owner(self, owner: str, other: str, timeout: float = 15.0) -> None:
        """Until `owner` has the camera and the phone and `other` stands by; fails if both ever hold the device.
        With no app reading the camera the phone is paused (V2 M2.1), so "has the phone" is live video or a
        connected, paused phone."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            both = self.holds_device(owner) and self.holds_device(other)
            self.assertFalse(both, "two services had the camera open at once\n" + self.logs())
            a, b = self.status(owner), self.status(other)
            has_phone = a and not a.get("standby") and (
                a["camera"]["mode"] == "live" or (a["phone"]["state"] == "connected" and a["phone"].get("paused")))
            if has_phone and b and b.get("standby") \
                    and not self.holds_device(other):
                return
            time.sleep(0.05)
        self.fail(f"{owner} never took over: {self.status(owner)} / {self.status(other)}\n" + self.logs())

    def switch_to(self, name: str) -> None:
        for n, (_, seat, _) in self.users.items():
            seat.write_text("active" if n == name else "online")

    def test_camera_follows_the_active_session(self):
        self.wait_owner("a", "b")
        st = self.status("b")
        self.assertIn("another user's session is active", st["standby"])
        text = ST.format_status(st)
        self.assertIn("standing by", text)
        for owner, other in (("b", "a"), ("a", "b"), ("b", "a")):
            t = time.monotonic()
            self.switch_to(owner)
            self.wait_owner(owner, other)
            self.assertLess(time.monotonic() - t, 8, "switch took too long")
        for proc, _, _ in self.users.values():
            self.assertIsNone(proc.poll(), self.logs())


if __name__ == "__main__":
    unittest.main()
