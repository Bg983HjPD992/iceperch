"""Desktop notifications (M2): phone connected / disconnected, phone hot, and "open the app".

`NotificationPolicy` decides what to say from the service's state once a second (pure, testable);
`Notifier` hands it to `notify-send` in the background. Without notify-send or a notification daemon the
notification is skipped silently: the service never depends on it.

$ICEPERCH_NOTIFY_SEND overrides the command (tests point it at a recorder); set it empty to turn
notifications off.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import threading
from dataclasses import dataclass, field

log = logging.getLogger("iceperch.notify")

APP_NOT_OPEN_AFTER_S = 5.0
MIN_INTERVAL_S = {"connected": 60.0, "disconnected": 60.0, "hot": 600.0, "open-app": 0.0}
SEND_TIMEOUT_S = 5.0


@dataclass
class Note:
    key: str
    summary: str
    body: str = ""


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
    _last_sent: dict[str, float] = field(default_factory=dict)

    def update(self, now: float, *, state: str, waiting_reason: str = "", plug=None,
               info: dict | None = None) -> list[Note]:
        notes: list[Note] = []
        info = info or {}
        if state == "connected" and self._state != "connected":
            what = ", ".join(x for x in (info.get("device"),
                                          f"{info['camera']} camera" if info.get("camera") else None) if x)
            notes.append(Note("connected", "iPhone camera is on", what))
            self._height = info.get("height")
        elif state != "connected" and self._state == "connected":
            notes.append(Note("disconnected", "iPhone disconnected",
                              "Video apps see a placeholder until it is back."))
            self._height = None
        elif state == "connected":
            height = info.get("height")
            if self._height and height and height < self._height and height <= 720:
                notes.append(Note("hot", "iPhone is hot", "Sending 720p until it cools down. "
                                  "Video apps still get 1080p."))
            self._height = height or self._height
        self._state = state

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


class Notifier:
    def __init__(self, enabled: bool = True) -> None:
        override = os.environ.get("ICEPERCH_NOTIFY_SEND")
        if not enabled or override == "":
            self.command = None
        elif override:
            self.command = override
        else:
            self.command = shutil.which("notify-send")
        self._failed_once = False

    def send(self, note: Note) -> None:
        if self.command is None:
            return
        argv = [self.command, "--app-name=Iceperch", "--icon=camera-web", note.summary]
        if note.body:
            argv.append(note.body)
        threading.Thread(target=self._run, args=(argv,), daemon=True, name="notify").start()

    def _run(self, argv: list[str]) -> None:
        try:
            r = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=SEND_TIMEOUT_S)
            ok = r.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            ok = False
        if not ok and not self._failed_once:
            self._failed_once = True  # e.g. no notification daemon (headless, minimal desktops)
            log.info("desktop notifications are not available; skipping them")
