"""USB discovery and tunnelling through usbmuxd, against a fake usbmuxd that tunnels to fakephone."""

from __future__ import annotations

import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from iceperch import protocol as P
from iceperch import status as ST
from iceperch import usbmux

from .fakemux import FakeUsbmuxd
from .support import FakePhoneProcess, free_port

LINUX = Path(__file__).resolve().parent.parent


def wait_for(pred, timeout: float = 5.0, step: float = 0.05):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        v = pred()
        if v:
            return v
        time.sleep(step)
    return pred()


class UsbmuxClientTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="iceperch-mux-"))
        self.path = str(self.tmp / "usbmuxd")
        self.watcher = usbmux.DeviceWatcher(self.path)
        self.mux: FakeUsbmuxd | None = None

    def tearDown(self):
        self.watcher.stop()
        if self.mux is not None:
            self.mux.exit()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_watcher_follows_daemon_and_devices(self):
        self.watcher.start()
        time.sleep(0.3)
        self.assertIsNone(self.watcher.newest())  # no usbmuxd yet: nothing, no crash

        # Daemon appears with a phone already attached (udev starts it on plug-in).
        self.mux = FakeUsbmuxd(self.path)
        self.mux.attach(1, None)
        dev = wait_for(self.watcher.newest)
        self.assertIsNotNone(dev)
        self.assertEqual(dev.device_id, 1)
        self.assertTrue(dev.serial.startswith("00008120-"))
        self.assertEqual(dev.short_serial, "...0001")  # logs never carry the full serial (UDID)

        # Wi-Fi entries are ignored (v1 is USB only); a second USB phone becomes the newest.
        self.mux.attach(7, None, connection_type="Network")
        self.mux.attach(2, None)
        self.assertTrue(wait_for(lambda: [d.device_id for d in self.watcher.devices()] == [1, 2]))
        self.mux.detach(2)
        self.assertTrue(wait_for(lambda: [d.device_id for d in self.watcher.devices()] == [1]))

        # Daemon exits (last phone unplugged): everything is gone; it comes back with the next plug-in.
        self.watcher.changed.clear()
        self.mux.exit()
        self.assertTrue(wait_for(lambda: self.watcher.devices() == []))
        self.assertTrue(self.watcher.changed.is_set())
        self.mux = FakeUsbmuxd(self.path)
        self.mux.attach(3, None)
        self.assertTrue(wait_for(lambda: (d := self.watcher.newest()) is not None and d.device_id == 3,
                                 timeout=3))

    def test_connect_tunnels_to_port_in_network_order(self):
        echo = socket.create_server(("127.0.0.1", 0))
        port = echo.getsockname()[1]

        def serve():
            c, _ = echo.accept()
            with c:
                c.sendall(c.recv(100).upper())
        threading.Thread(target=serve, daemon=True).start()

        self.mux = FakeUsbmuxd(self.path)
        self.mux.attach(5, port)
        with usbmux.connect_device(5, P.DEFAULT_PORT, self.path) as s:
            s.sendall(b"hello phone")
            self.assertEqual(s.recv(100), b"HELLO PHONE")
        self.assertEqual(self.mux.connect_ports, [P.DEFAULT_PORT])  # PortNumber went out byte-swapped
        echo.close()

    def test_connect_refused_when_app_not_listening(self):
        self.mux = FakeUsbmuxd(self.path)
        self.mux.attach(5, None)
        with self.assertRaises(usbmux.UsbmuxError) as cm:
            usbmux.connect_device(5, P.DEFAULT_PORT, self.path)
        self.assertEqual(cm.exception.number, usbmux.RESULT_CONNREFUSED)
        with self.assertRaises(OSError):
            usbmux.connect_device(99, P.DEFAULT_PORT, self.path)  # no such device


class UsbServiceTest(unittest.TestCase):
    """The whole service with --connect usbmux:///fake/socket, observed through `iceperch status`."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="iceperch-mux-"))
        self.mux_path = str(self.tmp / "usbmuxd")
        self.status_sock = str(self.tmp / "status.sock")
        self.phones: list[FakePhoneProcess] = []
        self.mux: FakeUsbmuxd | None = None
        self.svc = subprocess.Popen(
            [sys.executable, "-m", "iceperch", "run", "--sink", "fake", "--connect", f"usbmux://{self.mux_path}",
             "--status-socket", self.status_sock],
            cwd=LINUX, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)

    def tearDown(self):
        for p in self.phones:
            p.kill()
        if self.svc.poll() is None:
            self.svc.terminate()
            self.svc.wait(10)
        if self.mux is not None:
            self.mux.exit()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def status(self) -> dict | None:
        try:
            st = ST.read_status(self.status_sock)
        except (OSError, ValueError):
            return None
        return None if st.get("starting") else st

    def wait_status(self, pred, timeout: float = 8.0) -> dict:
        st = wait_for(lambda: (s := self.status()) is not None and pred(s) and s, timeout=timeout)
        self.assertTrue(st, f"status never matched; last: {self.status()}")
        return st

    def reason(self, st: dict) -> str:
        return st["phone"]["waiting_reason"]

    def test_plug_in_open_app_unplug(self):
        st = self.wait_status(lambda s: "no iPhone plugged in" in self.reason(s))
        self.assertEqual(st["phone"]["target"], "USB (usbmuxd)")
        self.assertEqual(st["camera"]["mode"], "placeholder")

        # Plugged in, app not open: usbmuxd refuses the port.
        self.mux = FakeUsbmuxd(self.mux_path)
        port = free_port()
        self.mux.attach(1, port)
        self.wait_status(lambda s: "app is not open" in self.reason(s))

        # App opens: live within ~1 s (backoff is capped at 1 s).
        self.phones.append(FakePhoneProcess(port))
        t0 = time.monotonic()
        st = self.wait_status(lambda s: s["camera"]["mode"] == "live", timeout=5)
        self.assertLess(time.monotonic() - t0, 2.5)
        self.assertEqual(st["phone"]["state"], "connected")
        self.assertEqual(self.reason(st), "")
        self.assertIn(P.DEFAULT_PORT, self.mux.connect_ports)

        # Unplug: link drops, placeholder after the hold, waiting for a phone again.
        self.mux.detach(1)
        self.mux.exit()  # Ubuntu's usbmuxd exits with the last phone
        st = self.wait_status(lambda s: s["camera"]["mode"] == "placeholder"
                              and "no iPhone plugged in" in self.reason(s))
        self.assertEqual(st["phone"]["state"], "waiting")

        # Plug back in with the app open: usbmuxd restarts, video returns without any retry delay.
        self.mux = FakeUsbmuxd(self.mux_path)
        t0 = time.monotonic()
        self.mux.attach(2, port)
        self.wait_status(lambda s: s["camera"]["mode"] == "live", timeout=5)
        self.assertLess(time.monotonic() - t0, 2.5)
        self.assertEqual(self.wait_status(lambda s: s["phone"]["connects"] == 2)["phone"]["connects"], 2)


if __name__ == "__main__":
    unittest.main()
