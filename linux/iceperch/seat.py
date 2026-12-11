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


class SeatWatcher:
    """active() -> (True/False, why). Cheap enough to call every second."""

    def __init__(self, state_file: str | None = None) -> None:
        # state_file: tests stand in for logind with a file holding a User.State word ("active", "online").
        self.state_file = state_file
        self._bus = None
        self._user_path: str | None = None
        self._warned = False

    def state(self) -> str | None:
        if self.state_file:
            try:
                with open(self.state_file) as f:
                    return f.read().strip() or None
            except OSError:
                return None
        return self._logind_state()

    def active(self) -> tuple[bool, str]:
        st = self.state()
        if st is None:
            return True, "no logind: this user owns the camera"
        if st == "active":
            return True, "this user's session is active"
        return False, "another user's session is active"

    def _logind_state(self) -> str | None:
        try:
            from gi.repository import Gio, GLib

            if self._bus is None:
                self._bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
            if self._user_path is None:
                r = self._bus.call_sync("org.freedesktop.login1", "/org/freedesktop/login1",
                                        "org.freedesktop.login1.Manager", "GetUser",
                                        GLib.Variant("(u)", (os.getuid(),)), GLib.VariantType("(o)"),
                                        Gio.DBusCallFlags.NONE, 1000, None)
                self._user_path = r.unpack()[0]
            r = self._bus.call_sync("org.freedesktop.login1", self._user_path, "org.freedesktop.DBus.Properties",
                                    "Get", GLib.Variant("(ss)", ("org.freedesktop.login1.User", "State")),
                                    GLib.VariantType("(v)"), Gio.DBusCallFlags.NONE, 1000, None)
            return r.unpack()[0]
        except Exception as e:  # no bus, no logind, user object gone: behave as a single-user machine
            self._user_path = None
            if not self._warned:
                self._warned = True
                log.info("cannot ask logind which session is active (%s); keeping the camera", e)
            return None
