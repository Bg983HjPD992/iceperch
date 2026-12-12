"""`iceperch status`: the service's status socket, end to end against fakephone, plus the pieces."""

from __future__ import annotations

import os
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from iceperch import status as ST
from iceperch import pipeline as PL

from .support import FakePhoneProcess, free_port

LINUX = Path(__file__).resolve().parent.parent


def iceperch(*args: str, timeout: float = 15) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "iceperch", *args], cwd=LINUX, capture_output=True,
                          text=True, timeout=timeout)


class RateMeterTest(unittest.TestCase):
    def test_rate_over_window(self):
        m = ST.RateMeter(window_s=5)
        self.assertIsNone(m.rate("f"))
        for i in range(11):
            m.add({"f": i * 30}, now=100.0 + i)
        self.assertAlmostEqual(m.rate("f"), 30.0)
        self.assertLessEqual(m.samples[-1][0] - m.samples[0][0], 6)  # old samples dropped
        self.assertIsNone(m.rate("missing"))

    def test_counter_reset_never_goes_negative(self):
        m = ST.RateMeter()
        m.add({"f": 100}, now=0.0)
        m.add({"f": 10}, now=1.0)
        self.assertEqual(m.rate("f"), 0)


class FormatTest(unittest.TestCase):
    def snapshot(self, **phone) -> dict:
        return {
            "version": "0.1.0", "pid": 1, "uptime_s": 3725.0,
            "process": {"open_fds": 312, "fd_limit": 65536},
            "camera": {"device": "/dev/video4", "label": "iPhone Camera", "mode": "live", "decoder": "vah264dec",
                       "colorimetry": "bt601", "output_fps": 30.0, "module_version": "0.15.3"},
            "phone": {"state": "connected", "target": "tcp://127.0.0.1:7341", "connected_s": 65.0, "connects": 2,
                      "info": {"device": "iPhone 14 Pro", "camera": "rear", "width": 1920, "height": 1080,
                               "fps": 30}, "rtt_ms": 1.25, "last_error": "", **phone},
            "stream": {"mbps": 24.5, "fps_received": 29.9, "fps_decoded": 29.9, "frames": 10, "keyframes": 1,
                       "dropped_waiting_for_keyframe": 0},
        }

    def test_connected(self):
        text = ST.format_status(self.snapshot())
        for want in ("running 1h 2m", "iPhone Camera (/dev/video4): live video, 30.0 fps out",
                     "connected 1m 5s: iPhone 14 Pro, rear camera, 1920x1080@30", "24.5 Mbps",
                     "round trip 1.2 ms", "vah264dec (VA-API, GPU)", "2 connections", "v4l2loopback 0.15.3"):
            self.assertIn(want, text)
        self.assertNotIn("older than", text)

    def test_open_files(self):
        st = self.snapshot()
        self.assertIn("312 open files of 65536", ST.format_status(st))
        self.assertNotIn("near the limit", ST.format_status(st))
        st["process"]["open_fds"] = 60000
        self.assertIn("near the limit", ST.format_status(st))
        del st["process"]  # snapshot from an older service: no line, no crash
        self.assertNotIn("open files", ST.format_status(st))

    def test_fd_limit_is_raised(self):
        import resource
        soft, hard = ST.raise_fd_limit(4096)
        self.assertEqual(resource.getrlimit(resource.RLIMIT_NOFILE)[0], soft)
        self.assertGreaterEqual(soft, min(4096, hard))

    def test_disconnected_and_old_module(self):
        st = self.snapshot(state="waiting", connected_s=None, rtt_ms=None, last_error="phone closed the connection",
                           waiting_reason="iPhone plugged in, but the Iceperch app is not open", target="USB (usbmuxd)")
        st["camera"].update(mode="placeholder", module_version=None)
        text = ST.format_status(st)
        self.assertIn("not connected via USB (usbmuxd): iPhone plugged in, but the Iceperch app is not open", text)
        self.assertNotIn("Mbps", text)
        self.assertIn("older than 0.13", text)

    def test_wants_pairing(self):
        st = self.snapshot(state="waiting", wants_pairing=True, notifications="ok")
        text = ST.format_status(st)
        self.assertIn("an iPhone wants to pair with this computer", text)
        self.assertIn("click Pair in the notification, or run `iceperch pair`", text)
        st["phone"]["notifications"] = "off"
        self.assertIn("notifications are switched off", ST.format_status(st))

    def test_stats_line(self):
        self.assertEqual(ST.format_stats_line(self.snapshot()),
                         "mode=live link=connected in=29.9fps decoded=29.9fps out=30.0fps 24.5Mbps rtt=1.2ms gated=0")
        st = self.snapshot(state="waiting", rtt_ms=None)
        st["camera"]["mode"] = "placeholder"
        st["stream"].update(mbps=None, fps_received=None, fps_decoded=None)
        line = ST.format_stats_line(st)
        self.assertEqual(line, "mode=placeholder link=waiting out=30.0fps gated=0")
        self.assertNotIn("None", line)
        # Connected but no rate yet (first seconds): dashes, never "None".
        st = self.snapshot(rtt_ms=None)
        st["stream"].update(mbps=None, fps_received=None)
        self.assertNotIn("None", ST.format_stats_line(st))


class StatusSocketTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="iceperch-status-"))
        self.sock = str(self.tmp / "iceperch.sock")
        self.procs: list[subprocess.Popen] = []
        self.phones: list[FakePhoneProcess] = []

    def tearDown(self):
        for p in self.phones:
            p.kill()
        for p in self.procs:
            if p.poll() is None:
                p.kill()
                p.wait(5)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def start_service(self, port: int) -> subprocess.Popen:
        p = subprocess.Popen([sys.executable, "-m", "iceperch", "run", "--sink", "fake",
                              "--connect", f"tcp://127.0.0.1:{port}", "--status-socket", self.sock],
                             cwd=LINUX, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        self.procs.append(p)
        return p

    def wait_status(self, pred, timeout: float = 10.0) -> dict:
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            try:
                last = ST.read_status(self.sock)
                if not last.get("starting") and pred(last):
                    return last
            except (OSError, ValueError):
                pass
            time.sleep(0.2)
        self.fail(f"status never matched; last: {last}")

    def test_server_survives_accept_errors(self):
        """EMFILE on accept used to end the status thread: the socket stayed bound, nobody answered."""
        import errno
        server = ST.StatusServer(self.sock, {"version": "x", "ok": True})

        class Flaky:
            """The listening socket, but the first accepts fail like a process out of fds."""
            def __init__(self, sock):
                self.sock, self.failures = sock, 3

            def accept(self):
                if self.failures > 0:
                    self.failures -= 1
                    raise OSError(errno.EMFILE, "Too many open files")
                return self.sock.accept()

            def __getattr__(self, name):
                return getattr(self.sock, name)

        server._sock = Flaky(server._sock)
        server.start()
        try:
            time.sleep(1.0)
            self.assertTrue(server.is_alive())
            self.assertEqual(ST.read_status(self.sock, timeout=3.0)["ok"], True)
        finally:
            server.stop()
            server.join(3)

    def test_pair_command(self):
        """`iceperch pair`: a phone that needs pairing waits for the user; the command allows it, prints the
        code to compare and the outcome."""
        port = free_port()
        self.start_service(port)
        self.wait_status(lambda s: s["camera"]["mode"] == "placeholder")
        self.phones.append(FakePhoneProcess(port, "--unpaired", "--pair-delay", "1"))
        st = self.wait_status(lambda s: s["phone"].get("wants_pairing"))
        self.assertIn("wants to pair", ST.format_status(st))
        self.assertIn("iceperch pair", ST.format_status(st))
        time.sleep(1.0)
        self.assertNotIn("PAIR prompt", self.phones[0].log_text(), "paired without being asked to")
        res = iceperch("pair", "--status-socket", self.sock, timeout=20)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        code = self.phones[0].log_text().split("? code ")[1][:7]
        self.assertIn(f"Code {code}", res.stdout)
        self.assertIn("Paired", res.stdout)
        self.assertEqual(self.wait_status(lambda s: s["phone"]["state"] == "connected")["phone"]["wants_pairing"],
                         False)

    def test_not_running(self):
        res = iceperch("status", "--status-socket", self.sock)
        self.assertEqual(res.returncode, 3)
        self.assertIn("not running", res.stderr)

    def test_end_to_end(self):
        port = free_port()
        svc = self.start_service(port)
        st = self.wait_status(lambda s: s["camera"]["mode"] == "placeholder")
        self.assertEqual(st["phone"]["state"], "waiting")
        self.assertEqual(st["camera"]["decoder_reason"], PL.choose_decoder()[1])  # the choice and why
        self.assertEqual(stat.S_IMODE(os.stat(self.sock).st_mode), 0o600)

        # A second service must not start while one answers on the socket (it would fight for the camera).
        second = iceperch("run", "--sink", "fake", "--connect", f"tcp://127.0.0.1:{port}",
                          "--status-socket", self.sock)
        self.assertEqual(second.returncode, 3, second.stderr)
        self.assertIn("already running", second.stderr)

        # Phone connects: rates settle near 30 fps, round trip measured by the laptop's own PINGs.
        self.phones.append(FakePhoneProcess(port))
        st = self.wait_status(lambda s: s["camera"]["mode"] == "live" and s["phone"]["rtt_ms"] is not None
                              and (s["stream"]["fps_received"] or 0) > 25 and s["phone"]["connected_s"] > ST.RATE_WINDOW_S + 3,
                              timeout=20)
        self.assertEqual(st["phone"]["info"]["camera"], "rear")
        self.assertAlmostEqual(st["stream"]["fps_received"], 30, delta=3)
        self.assertAlmostEqual(st["stream"]["fps_decoded"], 30, delta=3)
        self.assertAlmostEqual(st["camera"]["output_fps"], 30, delta=2)
        self.assertGreater(st["stream"]["mbps"], 1)
        self.assertLess(st["phone"]["rtt_ms"], 100)
        res = iceperch("status", "--status-socket", self.sock)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("phone    connected", res.stdout)
        self.assertIn("fps received", res.stdout)

        # Camera flip (FORMAT) shows up in status.
        self.phones[0].signal(signal.SIGUSR2)
        self.wait_status(lambda s: s["phone"]["info"].get("camera") == "front")

        # Phone gone: link waiting, round trip cleared, placeholder after the hold.
        self.phones[0].kill()
        st = self.wait_status(lambda s: s["camera"]["mode"] == "placeholder")
        self.assertEqual(st["phone"]["state"], "waiting")
        self.assertIsNone(st["phone"]["rtt_ms"])
        self.assertIsNone(st["stream"]["mbps"])

        # Clean stop removes the socket.
        svc.send_signal(signal.SIGTERM)
        self.assertEqual(svc.wait(10), 0, svc.stderr.read())
        self.assertFalse(os.path.exists(self.sock))

    def test_stale_socket_is_replaced(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.bind(self.sock)
        s.close()  # a socket file nobody listens on: what a crashed service leaves behind
        self.start_service(free_port())
        self.wait_status(lambda st: st["camera"]["mode"] == "placeholder")


if __name__ == "__main__":
    unittest.main()
