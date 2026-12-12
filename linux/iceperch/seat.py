"""Which logged-in user owns the camera (V2-PLAN M1, "more than one user logged in").

There is one virtual camera and one phone, but the package enables the service for every user. Only the user
whose session is in the foreground on the seat (logind's User.State == "active") keeps the device and the
phone; every other user's service stands by and takes over when its session becomes active (fast user
switching). Without logind (no system bus, containers) there is nobody to share with: always active.
"""

from __future__ import annotations

import logging
import os

log = logging.getLogger(__name__)


LOGIND = "org.freedesktop.login1"
TIMEOUT_MS = 250  # logind answers in ~0.2 ms; a hung one must not hold anything up


class SeatWatcher:
    """active() -> (True/False, why). Called every second on the main loop; never blocks it.

    logind's User.State has no change signal (EmitsChangedSignal=false), so it is polled. Only the first read,
    at startup, waits for an answer (at most TIMEOUT_MS) so the service starts in the right mode. After that
    active() returns the last answer and asks again in the background; the reply lands on the main loop before
    the next call. A hung logind therefore delays nothing: the last known state simply stays.
    """

    def __init__(self, state_file: str | None = None) -> None:
        # state_file: tests stand in for logind with a file holding a User.State word ("active", "online").
        self.state_file = state_file
        self._bus = None
        self._user_path: str | None = None
        self._pending = False
        self._warned = False
        self._state: str | None = None
        if not state_file:
            self._state = self._read_blocking()

    def state(self) -> str | None:
        """The latest known User.State (None: no logind), and start a fresh query."""
        if self.state_file:
            try:
                with open(self.state_file) as f:
                    return f.read().strip() or None
            except OSError:
                return None
        self._refresh()
        return self._state

    def active(self) -> tuple[bool, str]:
        st = self.state()
        if st is None:
            return True, "no logind: this user owns the camera"
        if st == "active":
            return True, "this user's session is active"
        # "online": logged in but not in front (another user's session is, or this login is ssh/remote only);
        # "lingering": no login at all, only the user manager.
        return False, ("another user's session is active, or this user is not logged in at the screen "
                       f"(logind: {st})")

    # -- logind -----------------------------------------------------------
    def _failed(self, e: Exception) -> None:
        # No bus, no logind, user object gone: behave as a single-user machine.
        self._user_path = None
        self._state = None
        if not self._warned:
            self._warned = True
            log.info("cannot ask logind which session is active (%s); keeping the camera", e)

    def _read_blocking(self) -> str | None:
        try:
            from gi.repository import Gio, GLib

            self._bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
            r = self._bus.call_sync(LOGIND, "/org/freedesktop/login1", "org.freedesktop.login1.Manager", "GetUser",
                                    GLib.Variant("(u)", (os.getuid(),)), GLib.VariantType("(o)"),
                                    Gio.DBusCallFlags.NONE, TIMEOUT_MS, None)
            self._user_path = r.unpack()[0]
            r = self._bus.call_sync(LOGIND, self._user_path, "org.freedesktop.DBus.Properties", "Get",
                                    GLib.Variant("(ss)", ("org.freedesktop.login1.User", "State")),
                                    GLib.VariantType("(v)"), Gio.DBusCallFlags.NONE, TIMEOUT_MS, None)
            return r.unpack()[0]
        except Exception as e:
            self._failed(e)
            return None

    def _refresh(self) -> None:
        """Start one async query (GetUser first if needed); its reply updates _state on the main loop."""
        if self._pending or self._bus is None:
            return
        from gi.repository import Gio, GLib

        self._pending = True
        if self._user_path is None:
            self._bus.call(LOGIND, "/org/freedesktop/login1", "org.freedesktop.login1.Manager", "GetUser",
                           GLib.Variant("(u)", (os.getuid(),)), GLib.VariantType("(o)"),
                           Gio.DBusCallFlags.NONE, TIMEOUT_MS, None, self._on_user)
        else:
            self._bus.call(LOGIND, self._user_path, "org.freedesktop.DBus.Properties", "Get",
                           GLib.Variant("(ss)", ("org.freedesktop.login1.User", "State")),
                           GLib.VariantType("(v)"), Gio.DBusCallFlags.NONE, TIMEOUT_MS, None, self._on_state)

    def _on_user(self, bus, result) -> None:
        self._pending = False
        try:
            self._user_path = bus.call_finish(result).unpack()[0]
        except Exception as e:
            self._failed(e)
            return
        self._refresh()

    def _on_state(self, bus, result) -> None:
        self._pending = False
        try:
            self._state = bus.call_finish(result).unpack()[0]
        except Exception as e:
            self._failed(e)
