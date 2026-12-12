"""Desktop notifications (M2): phone connected / disconnected, phone hot, and "open the app".

`NotificationPolicy` decides what to say from the service's state once a second (pure, testable);
`Notifier` hands it to `notify-send` in the background. Without notify-send or a notification daemon the
notification is skipped silently: the service never depends on it.

Clicking a notification (or its "More information" button) opens the matching entry of the support page
(HELP_URL) in the browser with xdg-open: what to do, and why.

Pairing (M4) has one notification of its own, `PairingNotification`, shown over D-Bus rather than through
notify-send, so it can carry a Pair button and be replaced and closed by id: "Pair this iPhone?" with Pair
when a phone that needs pairing turns up, the code once pairing runs, closed when it ends. The service never
pairs until the user clicks Pair there (or runs `iceperch pair`).

$ICEPERCH_NOTIFY_SEND overrides the command (tests point it at a recorder); set it empty to turn
notifications off (the pairing one too). $ICEPERCH_OPEN overrides xdg-open.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

log = logging.getLogger("iceperch.notify")

APP_NOT_OPEN_AFTER_S = 5.0
DISCONNECTED_AFTER_S = 2.0  # the placeholder's delay too
MIN_INTERVAL_S = {"connected": 60.0, "disconnected": 60.0, "hot": 600.0, "open-app": 0.0, "pair": 0.0,
                  "pair-ask": 0.0, "pair-done": 0.0}
PAIRING_KEYS = ("pair-ask", "pair", "pair-done")
CLICK_WAIT_S = 3600.0  # how long a shown notification can still be clicked
NOTIFY_DEST = "org.freedesktop.Notifications"
NOTIFY_PATH = "/org/freedesktop/Notifications"
# Where each notification server keeps "notifications off" (by GetServerInformation's name). Cinnamon with
# it off drops every notification, critical ones included, and keeps none in its tray (checked 2026-12-11).
HIDDEN_SETTING = {"cinnamon": ("org.cinnamon.desktop.notifications", "display-notifications"),
                  "gnome-shell": ("org.gnome.desktop.notifications", "show-banners")}


CLICK_HINT = "Click for more information."
HELP_URL = "https://iceperch.com/support/"
HELP_ANCHOR = {"open-app": "app-not-open", "connected": "connected", "disconnected": "disconnected", "hot": "hot",
               "pair": "pairing"}


@dataclass
class Note:
    key: str
    summary: str
    body: str = ""

    @property
    def help_url(self) -> str:
        return HELP_URL + "#" + HELP_ANCHOR.get(self.key, "faq")


@dataclass
class NotificationPolicy:
    """Feed it the service state every tick; it returns what to show.

    - "iPhone connected. Open Iceperch on it to start the camera.": a phone has been plugged in for 5 s and
      its app is not answering. Once per plug-in, never repeated while it stays plugged in.
    - connected / disconnected (only after it was live), and the phone dropping to 720p because it is hot.
    Each kind is rate-limited (MIN_INTERVAL_S) so a flaky cable can't flood the desktop.
    """
    _state: str = "waiting"
    _height: int | None = None
    _not_open_since: float | None = None
    _not_open_plug: object = None
    _told_plugs: set = field(default_factory=set)
    _pair_code: str | None = None
    _pair_shown: str | None = None  # None, "ask" or "code": what the one pairing notification shows
    _pair_asked: bool = False       # asked once while this phone stays; again after it goes away or connects
    _last_sent: dict[str, float] = field(default_factory=dict)
    _disconnected_at: float | None = None  # "disconnected" waits DISCONNECTED_AFTER_S (see update)

    def update(self, now: float, *, state: str, waiting_reason: str = "", plug=None,
               info: dict | None = None, pair_code: str | None = None, wants_pairing: bool = False) -> list[Note]:
        notes: list[Note] = []
        info = info or {}
        # Pairing (M4): one notification. "Pair this iPhone?" with a Pair button when a phone that needs
        # pairing turns up (once: not again after Cancel or a dismissal while it stays), the code while
        # pairing runs, closed when it ends.
        if state == "connected" or (not wants_pairing and not pair_code and
                                    ("not open" in waiting_reason or "no iPhone" in waiting_reason)):
            self._pair_asked = False
        if pair_code and pair_code != self._pair_code:
            code = f"{pair_code[:3]} {pair_code[3:]}" if len(pair_code) == 6 else pair_code
            notes.append(Note("pair", f"Pair iPhone: code {code}",
                              f"Tap Pair on the iPhone only if it shows {code}."))
            self._pair_shown = "code"
        elif self._pair_shown == "code" and not pair_code:
            notes.append(Note("pair-done", ""))  # paired, cancelled or timed out: take the code off the screen
            self._pair_shown = None
        elif wants_pairing and not pair_code and not self._pair_asked:
            self._pair_asked = True
            notes.append(Note("pair-ask", "Pair this iPhone with this computer?",
                              "Iceperch is open on an iPhone that is not paired here. Click Pair, then compare "
                              "the code on both screens."))
            self._pair_shown = "ask"
        elif self._pair_shown == "ask" and not wants_pairing and not pair_code:
            notes.append(Note("pair-done", ""))
            self._pair_shown = None
        self._pair_code = pair_code
        if state == "connected" and self._state != "connected" and self._disconnected_at is not None:
            self._disconnected_at = None  # back before "disconnected" was shown: say neither
            self._height = info.get("height")
        elif state == "connected" and self._state != "connected":
            what = ", ".join(x for x in (info.get("device"),
                                          f"{info['camera']} camera" if info.get("camera") else None) if x)
            notes.append(Note("connected", "iPhone camera is on", what))
            self._height = info.get("height")
        elif state != "connected" and self._state == "connected":
            self._disconnected_at = now
            self._height = None
        elif state == "connected":
            height = info.get("height")
            if self._height and height and height < self._height and height <= 720:
                notes.append(Note("hot", "iPhone is hot", "Sending 720p until it cools down. "
                                  "Video apps still get 1080p."))
            self._height = height or self._height
        self._state = state
        # "Disconnected" waits as long as the placeholder does. A phone that asks to pair in the meantime (Forget
        # on the phone) gets the pairing notification instead: both at once queue up and confuse.
        if self._disconnected_at is not None:
            if wants_pairing or pair_code:
                self._disconnected_at = None
            elif now - self._disconnected_at >= DISCONNECTED_AFTER_S:
                self._disconnected_at = None
                notes.append(Note("disconnected", "iPhone disconnected",
                                  "Video apps see a placeholder until it is back."))

        # Plugged in, app not answering.
        if state != "connected" and plug is not None and "not open" in waiting_reason:
            if self._not_open_plug != plug:
                self._not_open_plug, self._not_open_since = plug, now
            elif now - self._not_open_since >= APP_NOT_OPEN_AFTER_S and plug not in self._told_plugs:
                self._told_plugs.add(plug)
                notes.append(Note("open-app", "iPhone connected", "Open Iceperch on it to start the camera."))
        else:
            self._not_open_plug = self._not_open_since = None
        if state == "connected" and plug is not None:
            self._told_plugs.add(plug)  # it worked; don't nag about this plug-in later

        out = []
        for n in notes:
            last = self._last_sent.get(n.key)
            if last is not None and now - last < MIN_INTERVAL_S.get(n.key, 60.0):
                continue
            self._last_sent[n.key] = now
            out.append(n)
        return out


class PairingNotification:
    """The pairing notification, over D-Bus (org.freedesktop.Notifications): critical (it stays until acted
    on), replaced and closed by id, with a Pair button whose click calls `on_pair`. Clicks are taken only
    from the notification server (GDBus matches the signal's sender to the name's owner) and only for the
    notification shown. Calls block for at most 2 s; signals arrive on the thread-default main context of
    the thread that first used it (the service's GLib loop).

    Never raises: without a session bus or a notification server it does nothing, and `availability()`
    says so for `iceperch status`."""

    def __init__(self, on_pair: Callable[[], None], bus_address: str | None = None) -> None:
        self.on_pair = on_pair
        self._address = bus_address
        self._bus = None
        self._broken = False
        self.id = 0
        self._avail: tuple[float, str] | None = None

    def _connection(self):
        if self._bus is None and not self._broken:
            from gi.repository import Gio, GLib
            try:
                if self._address:
                    self._bus = Gio.DBusConnection.new_for_address_sync(
                        self._address, Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT |
                        Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)
                else:
                    self._bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            except GLib.Error as e:
                self._broken = True
                log.info("no session bus for the pairing notification (%s); use `iceperch pair`", e.message)
                return None
            for signal, handler in (("ActionInvoked", self._on_action), ("NotificationClosed", self._on_closed)):
                self._bus.signal_subscribe(NOTIFY_DEST, NOTIFY_DEST, signal, NOTIFY_PATH, None,
                                           Gio.DBusSignalFlags.NONE, handler)
        return self._bus

    def _call(self, method: str, params, reply: str | None):
        bus = self._connection()
        if bus is None:
            return None
        from gi.repository import Gio, GLib
        try:
            return bus.call_sync(NOTIFY_DEST, NOTIFY_PATH, NOTIFY_DEST, method, params,
                                 GLib.VariantType(reply) if reply else None, Gio.DBusCallFlags.NONE, 2000, None)
        except GLib.Error as e:
            log.debug("%s failed: %s", method, e.message)
            return None

    def availability(self) -> str:
        """"ok", "off" (switched off in the desktop's settings), "no-buttons" or "none" (no server)."""
        now = time.monotonic()
        if self._avail and now - self._avail[0] < 5:
            return self._avail[1]
        caps = self._call("GetCapabilities", None, "(as)")
        if caps is None:
            result = "none"
        else:
            info = self._call("GetServerInformation", None, "(ssss)")
            setting = HIDDEN_SETTING.get(info.unpack()[0] if info else "")
            if setting and _setting_is_false(*setting):
                result = "off"
            else:
                result = "ok" if "actions" in caps.unpack()[0] else "no-buttons"
        self._avail = (now, result)
        return result

    def show(self, note: Note) -> None:
        if note.key == "pair-done":
            if self.id:
                from gi.repository import GLib
                self._call("CloseNotification", GLib.Variant("(u)", (self.id,)), None)
                self.id = 0
            return
        from gi.repository import GLib
        body = note.body
        actions: list[str] = []
        if note.key == "pair-ask":
            if self.availability() == "no-buttons":
                body += " (Here: run `iceperch pair` in a terminal.)"
            else:
                actions = ["default", "Pair", "pair", "Pair"]  # a click on the notification itself pairs too
        hints = {"urgency": GLib.Variant("y", 2)}  # critical: stays until acted on (and shows in DND on GNOME)
        reply = self._call("Notify", GLib.Variant("(susssasa{sv}i)", (
            "Iceperch", self.id, "camera-web", note.summary, body, actions, hints, 0)), "(u)")
        if reply is not None:
            self.id = reply.unpack()[0]

    def _on_action(self, _conn, _sender, _path, _iface, _signal, params, *_user) -> None:
        nid, action = params.unpack()
        if nid and nid == self.id and action in ("default", "pair"):
            log.info("Pair clicked in the notification")
            self.on_pair()

    def _on_closed(self, _conn, _sender, _path, _iface, _signal, params, *_user) -> None:
        nid, _reason = params.unpack()
        if nid and nid == self.id:
            self.id = 0


def _setting_is_false(schema: str, key: str) -> bool:
    try:
        from gi.repository import Gio
        source = Gio.SettingsSchemaSource.get_default()
        found = source.lookup(schema, True) if source else None
        if found is None or not found.has_key(key):
            return False
        return not Gio.Settings.new(schema).get_boolean(key)
    except Exception:  # noqa: BLE001 - a settings oddity must not break notifications
        return False


class Notifier:
    def __init__(self, enabled: bool = True, on_pair: Callable[[], None] | None = None,
                 bus_address: str | None = None) -> None:
        override = os.environ.get("ICEPERCH_NOTIFY_SEND")
        if not enabled or override == "":
            self.command = None
        elif override:
            self.command = override
        else:
            self.command = shutil.which("notify-send")
        self.opener = os.environ.get("ICEPERCH_OPEN") or shutil.which("xdg-open")
        self._failed_once = False
        # The pairing notification needs a session bus, not notify-send; off with the rest (tests).
        off = not enabled or override == ""
        self.pairing = None if off else PairingNotification(on_pair or (lambda: None), bus_address)

    def pairing_availability(self) -> str:
        return "none" if self.pairing is None else self.pairing.availability()

    def send(self, note: Note) -> None:
        if note.key in PAIRING_KEYS:
            if self.pairing is not None:
                self.pairing.show(note)  # on the caller's thread (the service's GLib loop): see the class
            return
        if self.command is None:
            return
        # "default" is the action a click on the notification itself triggers; with an action, notify-send
        # waits until the notification is clicked or closed and prints the action's name.
        body = (note.body + "\n" if note.body else "") + CLICK_HINT
        argv = [self.command, "--app-name=Iceperch", "--icon=camera-web", "--action=default=More information",
                note.summary, body]
        threading.Thread(target=self._run, args=(argv, note.help_url), daemon=True, name="notify").start()

    def _run(self, argv: list[str], url: str) -> None:
        try:
            r = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               text=True, timeout=CLICK_WAIT_S)
            ok, clicked = r.returncode == 0, r.stdout.strip() == "default"
        except subprocess.TimeoutExpired:
            ok, clicked = True, False  # shown, never clicked or closed: stop waiting
        except OSError:
            ok, clicked = False, False
        if not ok and not self._failed_once:
            self._failed_once = True  # e.g. no notification daemon (headless, minimal desktops)
            log.info("desktop notifications are not available; skipping them")
        if clicked and self.opener:
            try:
                subprocess.Popen([self.opener, url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, start_new_session=True)
            except OSError:
                pass
