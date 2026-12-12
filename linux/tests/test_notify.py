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
        for t in range(0, 40, 2):  # flapping cable: on/off every second, always back before 2 s
            keys += [n.key for n in p.update(t, state="connected", info=INFO)]
            keys += [n.key for n in p.update(t + 1, state="waiting")]
        self.assertEqual(keys, ["connected"])
        self.assertEqual(self.run_ticks(p, 40, 30, state="waiting"), ["disconnected"])  # gone for good: once, at 2 s
        keys = [n.key for n in p.update(70, state="connected", info=INFO)]
        self.assertEqual(keys, ["connected"])
        p.update(71, state="waiting")
        self.assertEqual(self.run_ticks(p, 72, 30, state="waiting"), [])  # rate limited

    def test_forget_on_the_phone_shows_only_the_pairing_question(self):
        """Forget on the phone ends the connection, and the laptop learns a moment later that the phone wants
        pairing: no "disconnected" before (or queued behind) the Pair question."""
        p = NT.NotificationPolicy()
        self.assertEqual(self.run_ticks(p, 0, 2, state="connected", info=INFO), ["connected"])
        self.assertEqual(self.run_ticks(p, 2, 1, state="waiting"), [])
        self.assertEqual(self.run_ticks(p, 3, 10, state="waiting", wants_pairing=True), ["pair-ask"])
        self.assertEqual(self.run_ticks(p, 13, 3, state="waiting", wants_pairing=True, pair_code="123456"), ["pair"])
        self.assertEqual(self.run_ticks(p, 16, 2, state="connected", info=INFO), ["pair-done"])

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
        # fakephone pairs on its first connection, so a "Pair iPhone: code" note may come too, depending on
        # whether a status tick fell inside the few ms the pairing took: ignore it here (see ReplacesTest).
        try:
            return [l for l in self.record.read_text().splitlines() if l and "Pair iPhone" not in l]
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


FAKE_SERVER_XML = """<node><interface name="org.freedesktop.Notifications">
<method name="Notify"><arg type="s" direction="in"/><arg type="u" direction="in"/><arg type="s" direction="in"/>
 <arg type="s" direction="in"/><arg type="s" direction="in"/><arg type="as" direction="in"/>
 <arg type="a{sv}" direction="in"/><arg type="i" direction="in"/><arg type="u" direction="out"/></method>
<method name="CloseNotification"><arg type="u" direction="in"/></method>
<method name="GetCapabilities"><arg type="as" direction="out"/></method>
<method name="GetServerInformation"><arg type="s" direction="out"/><arg type="s" direction="out"/>
 <arg type="s" direction="out"/><arg type="s" direction="out"/></method>
</interface></node>"""


class FakeNotificationServer:
    """org.freedesktop.Notifications on a private bus: records Notify and CloseNotification, and clicks."""

    def __init__(self, address: str, caps=("actions", "body")) -> None:
        from gi.repository import Gio, GLib
        self.GLib = GLib
        self.caps = list(caps)
        self.shown: list[tuple] = []   # (id, summary, body, actions, urgency)
        self.closed: list[int] = []
        self.next_id = 7
        self.conn = Gio.DBusConnection.new_for_address_sync(
            address, Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
            None, None)
        iface = Gio.DBusNodeInfo.new_for_xml(FAKE_SERVER_XML).interfaces[0]
        self.conn.register_object(NT.NOTIFY_PATH, iface, self._call)
        self.conn.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "RequestName",
                            GLib.Variant("(su)", (NT.NOTIFY_DEST, 4)), None, Gio.DBusCallFlags.NONE, 2000, None)

    def _call(self, _conn, _sender, _path, _iface, method, params, invocation):
        V = self.GLib.Variant
        if method == "Notify":
            _app, replaces, _icon, summary, body, actions, hints, _t = params.unpack()
            nid = replaces or self.next_id
            if not replaces:
                self.next_id += 1
            self.shown.append((nid, summary, body, actions, hints.get("urgency")))
            invocation.return_value(V("(u)", (nid,)))
        elif method == "CloseNotification":
            self.closed.append(params.unpack()[0])
            invocation.return_value(None)
        elif method == "GetCapabilities":
            invocation.return_value(V("(as)", (self.caps,)))
        else:
            invocation.return_value(V("(ssss)", ("fake", "test", "1", "1.2")))

    def click(self, nid: int, action: str = "pair", conn=None) -> None:
        (conn or self.conn).emit_signal(None, NT.NOTIFY_PATH, NT.NOTIFY_DEST, "ActionInvoked",
                                        self.GLib.Variant("(us)", (nid, action)))


class PairingNotificationTest(unittest.TestCase):
    """One pairing notification over D-Bus: "Pair this iPhone?" with a Pair button while a phone waits for
    the user, replaced by the code once pairing runs, closed when it ends. A click counts only from the
    notification server and only on the notification shown."""

    def setUp(self):
        from gi.repository import Gio
        from .support import LoopThread
        self.dbus = Gio.TestDBus.new(Gio.TestDBusFlags.NONE)
        self.dbus.up()
        self.addCleanup(self.dbus.down)
        self.loop = LoopThread()
        self.addCleanup(self.loop.stop)
        address = self.dbus.get_bus_address()
        self.server = FakeNotificationServer(address)
        self.clicks = []
        self.n = NT.PairingNotification(lambda: self.clicks.append(1), bus_address=address)
        self.policy = NT.NotificationPolicy()

    def tick(self, t, *, code=None, wants=False, state=None):
        for note in self.policy.update(t, state=state or ("pairing" if code else "waiting"),
                                       waiting_reason="x", pair_code=code, wants_pairing=wants):
            if note.key in NT.PAIRING_KEYS:  # as Notifier.send
                self.n.show(note)

    def test_ask_click_code_close(self):
        self.tick(0.0, wants=True)
        self.assertEqual(len(self.server.shown), 1)
        nid, summary, _body, actions, urgency = self.server.shown[0]
        self.assertIn("Pair this iPhone", summary)
        self.assertEqual(actions, ["default", "Pair", "pair", "Pair"])
        self.assertEqual(urgency, 2)
        self.tick(1.0, wants=True)  # still waiting: nothing new
        self.assertEqual(len(self.server.shown), 1)

        self.server.click(nid + 100)  # someone else's notification
        self.server.click(nid, "other")
        from gi.repository import Gio
        stranger = Gio.DBusConnection.new_for_address_sync(
            self.dbus.get_bus_address(),
            Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)
        self.server.click(nid, conn=stranger)  # right id, but not from the notification server
        time.sleep(0.3)
        self.assertEqual(self.clicks, [])
        self.server.click(nid)
        self.assertTrue(wait_for(lambda: self.clicks == [1], timeout=3))

        self.tick(2.0, code="123456")
        self.assertEqual(self.server.shown[-1][0], nid)  # replaced in place
        self.assertIn("123 456", self.server.shown[-1][1])
        self.assertEqual(self.server.shown[-1][3], [])  # the code has no button
        self.tick(3.0)  # paired: closed
        self.assertEqual(self.server.closed, [nid])
        self.tick(4.0, state="connected")
        self.assertEqual(len(self.server.shown), 2)

    def test_asked_once_while_the_phone_stays(self):
        self.tick(0.0, wants=True)
        self.tick(1.0, code="111111")
        self.tick(2.0, wants=True)  # Cancel on the phone: no new question while it stays
        self.assertEqual(len(self.server.shown), 2)
        self.assertEqual(len(self.server.closed), 1)
        for note in self.policy.update(3.0, state="waiting", waiting_reason="no iPhone plugged in over USB"):
            self.n.show(note)
        self.tick(4.0, wants=True)  # plugged in again: asked again
        self.assertEqual(len(self.server.shown), 3)

    def test_no_buttons_points_to_the_command(self):
        self.server.caps = ["body"]
        self.tick(0.0, wants=True)
        self.assertEqual(self.server.shown[0][3], [])
        self.assertIn("iceperch pair", self.server.shown[0][2])

    def test_availability(self):
        self.assertEqual(self.n.availability(), "ok")
        none = NT.PairingNotification(lambda: None, bus_address="unix:path=/nonexistent/bus")
        self.assertEqual(none.availability(), "none")
        none.show(NT.Note("pair-ask", "x", "y"))  # never raises