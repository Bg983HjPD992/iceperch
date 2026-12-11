"""Desktop notifications: the policy on its own, and the service end to end against fakemux + fakephone,
with notify-send replaced by a recorder (and by a failing command, as with no notification daemon)."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from iceperch import notify as NT
from iceperch import status as ST

from .fakemux import FakeUsbmuxd
from .support import FakePhoneProcess, free_port

LINUX = Path(__file__).resolve().parent.parent
INFO = {"device": "iPhone 14 Pro", "camera": "rear", "width": 1920, "height": 1080}


def wait_for(pred, timeout: float = 10.0, step: float = 0.1):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        v = pred()
        if v:
            return v
        time.sleep(step)
    return pred()


class PolicyTest(unittest.TestCase):
    def run_ticks(self, policy, start, seconds, **state):
        out = []
        for i in range(seconds):
            out += [n.key for n in policy.update(start + i, **state)]
        return out

    def test_open_app_once_per_plug_in_after_5_s(self):
        p = NT.NotificationPolicy()
        st = dict(state="waiting", waiting_reason="iPhone plugged in, but the Iceperch app is not open")
        self.assertEqual(self.run_ticks(p, 0, 5, plug=(1, 10.0), **st), [])
        self.assertEqual(self.run_ticks(p, 5, 1, plug=(1, 10.0), **st), ["open-app"])
        self.assertEqual(self.run_ticks(p, 6, 120, plug=(1, 10.0), **st), [])  # never repeated
        self.assertEqual(self.run_ticks(p, 126, 3, state="waiting", waiting_reason="no iPhone plugged in"), [])
        self.assertEqual(self.run_ticks(p, 129, 6, plug=(2, 129.0), **st), ["open-app"])  # plugged in again

    def test_no_open_app_when_app_answers_in_time(self):
        p = NT.NotificationPolicy()
        st = dict(state="waiting", waiting_reason="iPhone plugged in, but the Iceperch app is not open")
        self.assertEqual(self.run_ticks(p, 0, 3, plug=(1, 0.0), **st), [])
        self.assertEqual(self.run_ticks(p, 3, 1, state="connected", plug=(1, 0.0), info=INFO), ["connected"])
        # app closed later while still plugged in: this plug-in already worked, don't nag
        self.assertEqual(self.run_ticks(p, 4, 30, plug=(1, 0.0), **st), ["disconnected"])

    def test_tcp_targets_never_ask_to_open_the_app(self):
        p = NT.NotificationPolicy()
        self.assertEqual(self.run_ticks(p, 0, 30, state="waiting", waiting_reason="nothing answers", plug=None), [])

    def test_connect_disconnect_rate_limited(self):
        p = NT.NotificationPolicy()
        keys = []
        for t in range(0, 40, 2):  # flapping cable: on/off every second
            keys += [n.key for n in p.update(t, state="connected", info=INFO)]
            keys += [n.key for n in p.update(t + 1, state="waiting")]
        self.assertEqual(keys, ["connected", "disconnected"])
        keys = [n.key for n in p.update(70, state="connected", info=INFO)]
        self.assertEqual(keys, ["connected"])

    def test_disconnect_only_after_live(self):
        p = NT.NotificationPolicy()
        self.assertEqual(self.run_ticks(p, 0, 10, state="waiting", waiting_reason="no iPhone plugged in"), [])

    def test_hot(self):
        p = NT.NotificationPolicy()
        self.assertEqual(self.run_ticks(p, 0, 2, state="connected", info=INFO), ["connected"])
        hot = {**INFO, "width": 1280, "height": 720}
        self.assertEqual(self.run_ticks(p, 2, 5, state="connected", info=hot), ["hot"])
        self.assertEqual(self.run_ticks(p, 7, 5, state="connected", info=INFO), [])
        self.assertEqual(self.run_ticks(p, 12, 5, state="connected", info=hot), [])  # within 10 min
        self.assertEqual(self.run_ticks(p, 700, 1, state="connected", info=INFO), [])
        self.assertEqual(self.run_ticks(p, 701, 1, state="connected", info=hot), ["hot"])

    def test_notifier_disabled_and_missing(self):
        os.environ["ICEPERCH_NOTIFY_SEND"] = ""
        self.assertIsNone(NT.Notifier().command)
        NT.Notifier().send(NT.Note("x", "y"))  # no-op, no error
        self.assertIsNone(NT.Notifier(enabled=False).command)


class ServiceNotificationsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="iceperch-notify-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.mux_path = str(self.tmp / "usbmuxd")
        self.sock = str(self.tmp / "status.sock")
        self.record = self.tmp / "notes.txt"
        self.mux = FakeUsbmuxd(self.mux_path)
        self.addCleanup(self.mux.exit)

    def start_service(self, notify_send: str, opener: str = "true") -> subprocess.Popen:
        env = {**os.environ, "ICEPERCH_NOTIFY_SEND": notify_send, "ICEPERCH_OPEN": opener}
        svc = subprocess.Popen([sys.executable, "-m", "iceperch", "run", "--sink", "fake", "--connect",
                                f"usbmux://{self.mux_path}", "--status-socket", self.sock], cwd=LINUX, env=env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)

        def stop():
            if svc.poll() is None:
                svc.send_signal(signal.SIGTERM)
                svc.communicate(timeout=10)
        self.addCleanup(stop)
        self.assertTrue(wait_for(lambda: os.path.exists(self.sock)))
        return svc

    def script(self, body: str) -> str:
        path = self.tmp / "notify-send"
        path.write_text("#!/bin/sh\n" + body + "\n")
        path.chmod(0o755)
        return str(path)

    def notes(self) -> list[str]:
        try:
            return [l for l in self.record.read_text().splitlines() if l]
        except FileNotFoundError:
            return []

    def waiting_reason(self) -> str:
        try:
            return ST.read_status(self.sock, timeout=1)["phone"]["waiting_reason"]
        except (OSError, ValueError, KeyError):
            return ""

    def test_plug_in_open_app_connect_unplug(self):
        self.start_service(self.script(f'shift 3; echo "$*" | tr "\\n" " " >> {self.record}; echo >> {self.record}'))
        self.mux.attach(1, None)  # plugged in, app closed
        self.assertTrue(wait_for(lambda: "not open" in self.waiting_reason()))
        self.assertFalse(wait_for(lambda: self.notes(), timeout=3.0))  # not before ~5 s
        self.assertTrue(wait_for(lambda: self.notes(), timeout=6.0))
        self.assertEqual(self.notes(), ["iPhone connected Open Iceperch on it to start the camera. Click for more information. "])
        time.sleep(4)
        self.assertEqual(len(self.notes()), 1)  # once per plug-in

        port = free_port()
        phone = FakePhoneProcess(port)
        self.addCleanup(phone.kill)
        self.mux.detach(1)
        self.mux.attach(1, port)  # same phone, plugged in again with the app open
        self.assertTrue(wait_for(lambda: len(self.notes()) == 2))
        self.assertEqual(self.notes()[1], "iPhone camera is on fakephone, rear camera Click for more information. ")
        phone.signal(signal.SIGUSR1)  # fakephone drops to 720p, as a hot phone does
        self.assertTrue(wait_for(lambda: len(self.notes()) == 3))
        self.assertTrue(self.notes()[2].startswith("iPhone is hot Sending 720p"))
        self.mux.detach(1)
        self.assertTrue(wait_for(lambda: len(self.notes()) == 4))
        self.assertEqual(self.notes()[3], "iPhone disconnected Video apps see a placeholder until it is back. Click for more information. ")

        self.mux.attach(2, None)  # a new plug-in, app closed: told again
        self.assertTrue(wait_for(lambda: len(self.notes()) == 5, timeout=10))
        self.assertIn("Open Iceperch", self.notes()[4])

    def test_click_opens_the_help_entry(self):
        opened = self.tmp / "opened.txt"
        opener = self.tmp / "opener"
        opener.write_text(f'#!/bin/sh\necho "$1" >> {opened}\n')
        opener.chmod(0o755)
        # Clicked: notify-send prints the action's name. The action must be offered as the default one.
        notify = self.script(f'echo "$3" >> {self.record}; echo default')
        self.start_service(notify, str(opener))
        self.mux.attach(1, None)
        self.assertTrue(wait_for(lambda: opened.exists(), timeout=10))
        self.assertEqual(self.notes(), ["--action=default=More information"])
        self.assertEqual(opened.read_text().split(), ["https://iceperch.com/support/#app-not-open"])

    def test_help_anchors_exist_on_the_support_page(self):
        page = (LINUX.parent / "docs" / "support" / "index.html").read_text()
        for key, anchor in NT.HELP_ANCHOR.items():
            self.assertIn(f'id="{anchor}"', page, key)
            self.assertTrue(NT.Note(key, "").help_url.startswith(NT.HELP_URL))

    def test_no_notification_daemon(self):
        svc = self.start_service(self.script(f'echo called >> {self.record}; exit 1'))
        self.mux.attach(1, None)
        self.assertTrue(wait_for(lambda: self.notes(), timeout=10))
        port = free_port()
        phone = FakePhoneProcess(port)
        self.addCleanup(phone.kill)
        self.mux.detach(1)
        self.mux.attach(1, port)
        self.assertTrue(wait_for(lambda: ST.read_status(self.sock)["phone"]["state"] == "connected"))
        self.assertIsNone(svc.poll())
        svc.send_signal(signal.SIGTERM)
        _, err = svc.communicate(timeout=10)
        self.assertEqual(err.count("notifications are not available"), 1)
        self.assertNotIn("Traceback", err)

    def test_notify_send_missing(self):
        svc = self.start_service(str(self.tmp / "no-such-notify-send"))
        self.mux.attach(1, None)
        time.sleep(7)
        self.assertIsNone(svc.poll())


if __name__ == "__main__":
    unittest.main()
