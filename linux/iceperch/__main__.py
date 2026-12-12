"""iceperch command line.

    iceperch run [--connect usbmux | tcp://127.0.0.1:7341] [--device /dev/videoN] [--decoder NAME] [--stats S]
    iceperch status [--json]
    iceperch doctor [--device /dev/videoN]
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import time

from . import __version__
from . import notify as NT
from . import status as ST

log = logging.getLogger("iceperch")


def warn_old_loopback(version_file: str = "/sys/module/v4l2loopback/version") -> None:
    """v4l2loopback before 0.13 lets a second camera app, on closing, end the first app's video."""
    try:
        with open(version_file) as f:
            version = f.read().strip()
    except OSError:
        version = ""  # 0.12.x builds from v4l2loopback-dkms don't report one
    parts = version.split(".")
    if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit() and (int(parts[0]), int(parts[1])) >= (0, 13):
        log.info("v4l2loopback %s", version)
        return
    log.warning("v4l2loopback %s is older than 0.13: a second camera app closing can end other apps' video. "
                "Run linux/install/install.sh and reboot to use the kernel's newer v4l2loopback.",
                version or "(unknown version)")


def cmd_run(args: argparse.Namespace) -> int:
    import gi

    gi.require_version("Gst", "1.0")
    from gi.repository import GLib, Gst

    from .pipeline import OutputPipeline, find_loopback_device, list_loopback_devices
    from .receiver import Receiver
    from .seat import SeatWatcher

    Gst.init(None)
    started_at = time.monotonic()
    soft, _hard = ST.raise_fd_limit()
    log.info("open-file limit %d", soft)
    device, label = args.device, None
    if args.sink == "v4l2" and device is not None:
        label = dict(list_loopback_devices()).get(device)
        warn_old_loopback()

    # Claim the status socket first: if another iceperch answers on it, it owns the camera; don't fight it.
    try:
        server = ST.StatusServer(args.status_socket, {"version": __version__, "starting": True})
    except ST.AlreadyRunning as e:
        log.error("%s", e)
        return 3

    loop = GLib.MainLoop()
    exit_code = 0

    def fatal(message: str) -> None:
        nonlocal exit_code
        exit_code = 1
        loop.quit()

    from .colour import matrix_for
    from .viewers import DeviceViewers, Viewers

    from . import loopback as LB

    seat = SeatWatcher(state_file=args.seat_file)
    output = receiver = viewers = None
    missing = None  # loopback.Missing: why there is no "iPhone Camera" device yet
    busy = ""       # why the device could not be opened (logged once per distinct reason)
    notifier = NT.Notifier(enabled=not args.no_notify)
    policy = NT.NotificationPolicy()

    def acquire() -> bool:
        """Open the camera and start looking for the phone. False (retry next second) if the device is busy,
        e.g. the previous user's service has not let go of it yet."""
        nonlocal output, receiver, viewers, policy, device, label, missing, busy
        if args.sink == "v4l2" and args.device is None:
            # Looked up each time: the package may add the camera after the service started (loopback.py).
            device = find_loopback_device(args.label)
            if device is None:
                why = LB.missing_camera_reason(label=args.label)
                if why is not None and (missing is None or missing.key != why.key):
                    log.warning("no camera called %r: %s (fix: %s)", args.label, why.status, "; ".join(why.fix))
                    notifier.send(NT.Note("camera-missing", why.summary, why.body))
                missing = why
                return False
            if missing is not None or label is None:
                warn_old_loopback()
            missing, label = None, dict(list_loopback_devices()).get(device)
        def cannot(why: str) -> bool:
            nonlocal busy
            if why != busy:
                log.warning("cannot take the camera yet: %s", why)
            busy = why
            return False

        if args.sink == "v4l2" and not os.access(device, os.R_OK | os.W_OK):
            # Desktop sessions get the camera through logind (uaccess); an ssh login or a session that is
            # not on a seat doesn't, and opening the device would fail every second.
            return cannot(f"no permission to use {device} (this login is not a desktop session on this "
                          "computer, or the user is not in the video group)")
        out = OutputPipeline(sink=args.sink, device=device, decoder=args.decoder, on_fatal=fatal)
        try:
            out.start()
        except RuntimeError as e:
            out.stop()
            return cannot(f"{e} (another program or user's service still holds it)")
        busy = ""

        def readers_changed(names: list[str]) -> None:
            if names:  # convert for the app that opened the camera (colour.py); keep it after it closes
                out.set_values_matrix(matrix_for(names))

        # fake sink: never pause, never a reader
        viewers = DeviceViewers(device, on_change=readers_changed) if args.sink == "v4l2" else Viewers()
        viewers.start()
        output, receiver = out, Receiver(args.connect, out, viewers)
        receiver.start()
        policy = NT.NotificationPolicy()
        return True

    def release() -> None:
        """Let go of the phone and the device, so the active user's service can have them."""
        nonlocal output, receiver, viewers
        if receiver is not None:
            receiver.stop()
            receiver.join(timeout=2)
        if output is not None:
            output.stop()
        if viewers is not None:
            viewers.stop()
        output = receiver = viewers = None

    active, why = seat.active()
    if not active:
        log.info("standing by: %s", why)
    elif not acquire():  # e.g. the user switched to this session before the previous owner let go
        log.info("standing by until the camera is free")
    server.start()
    meter = ST.RateMeter()
    ticks = 0

    def plug_id():
        """Identifies one plug-in of one phone (None when not on usbmux, e.g. fakephone over TCP)."""
        watcher = getattr(receiver.connector, "watcher", None) if receiver else None
        dev = watcher.newest() if watcher else None
        return None if dev is None else (dev.device_id, dev.attached_at)

    def tick() -> bool:
        nonlocal ticks
        active, why = seat.active()
        if output is not None and not active:
            log.info("%s: releasing the camera and the phone", why)
            release()
        if output is None and active:
            if acquire():
                log.info("%s: camera taken", why)
        if output is None:
            reason = why if not active else (
                f"no virtual camera: {missing.status}; fix: {'; '.join(missing.fix)}" if missing is not None
                else f"waiting for the camera: {busy}" if busy else "waiting for the camera to be free")
            server.publish(ST.standby_snapshot(version=__version__, started_at=started_at, reason=reason))
            return GLib.SOURCE_CONTINUE
        snap = ST.build_snapshot(version=__version__, started_at=started_at, output=output, receiver=receiver,
                                 meter=meter, viewers=viewers.names(), target=receiver.connector.describe(), label=label)
        server.publish(snap)
        st = receiver.stats
        for note in policy.update(time.monotonic(), state=st.state, waiting_reason=st.waiting_reason,
                                  plug=plug_id(), info=st.phone):
            notifier.send(note)
        ticks += 1
        if args.stats and ticks % args.stats == 0:
            log.info("%s", ST.format_stats_line(snap))
        return GLib.SOURCE_CONTINUE

    tick()
    GLib.timeout_add_seconds(1, tick)

    def quit_(*_):
        loop.quit()
        return GLib.SOURCE_REMOVE

    for sig in (signal.SIGINT, signal.SIGTERM):
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, quit_)

    loop.run()
    server.stop()
    release()
    return exit_code


def cmd_status(args: argparse.Namespace) -> int:
    try:
        st = ST.read_status(args.status_socket)
    except (FileNotFoundError, ConnectionRefusedError):
        print(f"Iceperch is not running (nothing answers on {args.status_socket}).\n"
              "Start it with: systemctl --user start iceperch   (logs: journalctl --user -u iceperch)",
              file=sys.stderr)
        return 3
    except (OSError, ValueError) as e:
        print(f"Iceperch did not answer properly on {args.status_socket}: {e}", file=sys.stderr)
        return 4
    if st.get("starting"):
        print("Iceperch is starting")
        return 0
    print(json.dumps(st, indent=2) if args.json else ST.format_status(st))
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    from . import doctor

    env = doctor.Env(usbmux_socket=args.usbmux_socket, status_socket=args.status_socket, device=args.device,
                     unit_paths=doctor.default_unit_paths())
    return doctor.main(env)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="iceperch", description="iPhone webcam service for Linux")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run", help="run the service in the foreground")
    run.add_argument("--connect", default="usbmux",
                     help="where the phone is: usbmux (default: an iPhone on USB, via usbmuxd), "
                          "usbmux:///path/to/usbmuxd.sock, or tcp://host:port (fakephone: tcp://127.0.0.1:7341)")
    run.add_argument("--device", help="v4l2loopback device (default: the one labelled 'iPhone Camera')")
    run.add_argument("--sink", choices=("v4l2", "fake"), default="v4l2", help="fake: no device, for testing")
    run.add_argument("--decoder", choices=("vah264dec", "nvh264dec", "avdec_h264", "openh264dec"),
                     help="force a decoder (default: VA-API, then NVIDIA, then software)")
    run.add_argument("--stats", type=int, default=0, metavar="S", help="log stats every S seconds")
    run.add_argument("--label", default="iPhone Camera", help=argparse.SUPPRESS)  # tests: a camera that isn't there
    run.add_argument("--seat-file", metavar="PATH", help=argparse.SUPPRESS)  # tests: stands in for logind
    run.add_argument("--no-notify", action="store_true", help="no desktop notifications")
    run.add_argument("-v", "--verbose", action="store_true")
    status = sub.add_parser("status", help="show what the running service is doing")
    status.add_argument("--json", action="store_true", help="print the raw snapshot")
    doctor = sub.add_parser("doctor", help="check every link from the kernel module to the phone, and say "
                                           "what to fix (safe to paste into a bug report)")
    doctor.add_argument("--device", help="check this v4l2loopback device (default: the one labelled "
                                         "'iPhone Camera')")
    doctor.add_argument("--usbmux-socket", default="/var/run/usbmuxd", metavar="PATH", help=argparse.SUPPRESS)
    for p in (run, status, doctor):
        p.add_argument("--status-socket", default=ST.default_socket_path(), metavar="PATH",
                       help="status socket (default: %(default)s)")
    args = ap.parse_args(argv)
    if args.cmd == "status":
        return cmd_status(args)
    if args.cmd == "doctor":
        return cmd_doctor(args)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")
    return cmd_run(args)


if __name__ == "__main__":
    sys.exit(main())
