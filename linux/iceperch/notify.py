"""Desktop notifications (M2): phone connected / disconnected, phone hot, and "open the app".

`NotificationPolicy` decides what to say from the service's state once a second (pure, testable);
`Notifier` hands it to `notify-send` in the background. Without notify-send or a notification daemon the
notification is skipped silently: the service never depends on it.

Clicking a notification (or its "More information" button) opens the matching entry of the support page
(HELP_URL) in the browser with xdg-open: what to do, and why.

$ICEPERCH_NOTIFY_SEND overrides the command (tests point it at a recorder); set it empty to turn
notifications off. $ICEPERCH_OPEN overrides xdg-open.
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
MIN_INTERVAL_S = {"connected": 60.0, "disconnected": 60.0, "hot": 600.0, "open-app": 0.0, "pair": 0.0,
                  "pair-done": 0.0}
CLICK_WAIT_S = 3600.0  # how long a shown notification can still be clicked
# The pairing code (M4) is shown differently from the rest: it stays on screen until pairing ends (paired,
# cancelled or timed out), and then the service closes it, so an old code never sits next to a new one. It has
# no click action: with one, notify-send prints the notification's id only once it closes, too late to
# replace or close it.
CLOSE_ARGV = ["gdbus", "call", "--session", "--dest", "org.freedesktop.Notifications",
              "--object-path", "/org/freedesktop/Notifications",
              "--method", "org.freedesktop.Notifications.CloseNotification"]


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
    _last_sent: dict[str, float] = field(default_factory=dict)

    def update(self, now: float, *, state: str, waiting_reason: str = "", plug=None,
               info: dict | None = None, pair_code: str | None = None) -> list[Note]:
        notes: list[Note] = []
        info = info or {}
        # Pairing (M4): the code to compare with the phone's prompt, once per pairing attempt.
        if pair_code and pair_code != self._pair_code:
            code = f"{pair_code[:3]} {pair_code[3:]}" if len(pair_code) == 6 else pair_code
            notes.append(Note("pair", f"Pair iPhone: code {code}",
                              f"The iPhone asks whether to pair with this computer. Tap Pair on it only if it "
                              f"shows {code}."))
        elif self._pair_code and not pair_code:
            notes.append(Note("pair-done", ""))  # paired, cancelled or timed out: take the code off the screen
        self._pair_code = pair_code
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
        self.opener = os.environ.get("ICEPERCH_OPEN") or shutil.which("xdg-open")
        close = os.environ.get("ICEPERCH_NOTIFY_CLOSE")  # tests: a recorder instead of the real bus
        self.close_argv = [close] if close else (CLOSE_ARGV if shutil.which("gdbus") else None)
        self._failed_once = False
        self._lock = threading.Lock()
        self._pair_id: str | None = None  # the pairing notification on screen, if any

    def send(self, note: Note) -> None:
        if self.command is None:
            return
        if note.key in ("pair", "pair-done"):
            threading.Thread(target=self._pairing, args=(note,), daemon=True, name="notify").start()
            return
        # "default" is the action a click on the notification itself triggers; with an action, notify-send
        # waits until the notification is clicked or closed and prints the action's name.
        body = (note.body + "\n" if note.body else "") + CLICK_HINT
        argv = [self.command, "--app-name=Iceperch", "--icon=camera-web", "--action=default=More information",
                note.summary, body]
        threading.Thread(target=self._run, args=(argv, note.help_url), daemon=True, name="notify").start()

    def _pairing(self, note: Note) -> None:
        with self._lock:  # one at a time, so a close never overtakes the notification it is closing
            old, self._pair_id = self._pair_id, None
            if note.key == "pair-done":
                if old and self.close_argv:
                    try:
                        subprocess.run(self.close_argv + [old], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, timeout=5)
                    except (OSError, subprocess.TimeoutExpired):
                        pass
                return
            # libnotify 0.8+ prints the id (-p) and replaces a notification by id (-r); an older notify-send
            # refuses the options, so it is asked again plainly.
            base = [self.command, "--app-name=Iceperch", "--icon=camera-web", "--urgency=critical"]
            text = [note.summary, note.body]
            for argv in (base + ["--print-id"] + ([f"--replace-id={old}"] if old else []) + text, base + text):
                try:
                    r = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL, text=True, timeout=10)
                except (OSError, subprocess.TimeoutExpired):
                    break
                if r.returncode == 0:
                    first = r.stdout.strip().splitlines()[:1]
                    self._pair_id = first[0] if first and first[0].isdigit() else None
                    return
            if not self._failed_once:
                self._failed_once = True
                log.info("desktop notifications are not available; skipping them")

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
