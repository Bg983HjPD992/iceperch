"""iceperch command line.

    iceperch run [--connect usbmux | tcp://127.0.0.1:7341] [--device /dev/videoN] [--decoder NAME] [--stats S]
    iceperch status [--json]
    iceperch doctor [--device /dev/videoN]
"""

from __future__ import annotations

import argparse
import json
import logging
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

    from .pipeline import CAMERA_LABEL, OutputPipeline, find_loopback_device, list_loopback_devices
    from .receiver import Receiver
    from .seat import SeatWatcher

    Gst.init(None)
    started_at = time.monotonic()
    soft, _hard = ST.raise_fd_limit()
    log.info("open-file limit %d", soft)
    device, label = args.device, None
    if args.sink == "v4l2":
        if device is None:
            device = find_loopback_device(CAMERA_LABEL)
            if device is None:
                others = ", ".join(f"{d} ({lb})" for d, lb in list_loopback_devices()) or "none"
                log.error("no v4l2loopback device labelled %r (loopback devices: %s). Load v4l2loopback "
                          "with card_label=\"%s\" or pass --device /dev/videoN", CAMERA_LABEL, others,
                          CAMERA_LABEL)
                return 2
        label = dict(list_loopback_devices()).get(device)
        warn_old_loopback()

    def allow_pairing(command: str = "pair") -> None:
        """The notification's Pair button, or `iceperch pair` (any thread)."""
        r = receiver
        if r is None:
            log.info("pairing asked for, but this service is standing by")
            return
        r.allow_pairing()

    # Claim the status socket first: if another iceperch answers on it, it owns the camera; don't fight it.
    try:
        server = ST.StatusServer(args.status_socket, {"version": __version__, "starting": True},
                                 on_command=allow_pairing)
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

    seat = SeatWatcher(state_file=args.seat_file)
    output = receiver = viewers = None
    notifier = NT.Notifier(enabled=not args.no_notify, on_pair=allow_pairing)
    policy = NT.NotificationPolicy()

    def acquire() -> bool:
        """Open the camera and start looking for the phone. False (retry next second) if the device is busy,
        e.g. the previous user's service has not let go of it yet."""
        nonlocal output, receiver, viewers, policy
        out = OutputPipeline(sink=args.sink, device=device, decoder=args.decoder, on_fatal=fatal)
        try:
            out.start()
        except RuntimeError as e:
            out.stop()
            log.warning("cannot take the camera yet: %s", e)
            return False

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
            reason = why if not active else "waiting for the camera to be free"
            server.publish(ST.standby_snapshot(version=__version__, started_at=started_at, reason=reason))
            return GLib.SOURCE_CONTINUE
        snap = ST.build_snapshot(version=__version__, started_at=started_at, output=output, receiver=receiver,
                                 meter=meter, viewers=viewers.names(), target=receiver.connector.describe(), label=label,
                                 notifications=notifier.pairing_availability)
        server.publish(snap)
        st = receiver.stats
        for note in policy.update(time.monotonic(), state=st.state, waiting_reason=st.waiting_reason,
                                  plug=plug_id(), info=st.phone, pair_code=st.pair_code,
                                  wants_pairing=bool(st.wants_pairing)):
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


def cmd_pair(args: argparse.Namespace) -> int:
    """Allow pairing for 5 minutes, as the notification's Pair button does, and follow it in the terminal:
    the code to compare, then the outcome. For desktops where the notification can't be seen."""
    try:
        st = ST.read_status(args.status_socket, command="pair")
    except (FileNotFoundError, ConnectionRefusedError):
        print(f"Iceperch is not running (nothing answers on {args.status_socket}).", file=sys.stderr)
        return 3
    except (OSError, ValueError) as e:
        print(f"Iceperch did not answer properly on {args.status_socket}: {e}", file=sys.stderr)
        return 4
    if st.get("standby"):
        print(f"This user's Iceperch is standing by ({st['standby']}): pair from the active session.")
        return 1
    print("Pairing allowed for 5 minutes. Open Iceperch on the iPhone, with the cable in.")
    code_seen = None
    last_reason = None
    deadline = time.monotonic() + 300
    try:
        while time.monotonic() < deadline:
            ph = st.get("phone") or {}
            code = ph.get("pair_code")
            if code and code != code_seen:
                code_seen = code
                print(f"Code {code[:3]} {code[3:]}: tap Pair on the iPhone only if it shows the same code.")
            if ph.get("state") == "connected":
                print("Paired: the camera is on." if code_seen else "This iPhone is already paired and connected.")
                return 0
            reason = ph.get("waiting_reason") or ""
            if reason != last_reason and reason and not code:
                last_reason = reason
                if code_seen and ("cancelled" in reason or "in time" in reason):
                    print(f"Not paired: {reason}.")
                    return 1
                if "wants to pair" not in reason:
                    print(f"Waiting: {reason}")
            time.sleep(0.5)
            st = ST.read_status(args.status_socket)
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError) as e:
        print(f"Lost Iceperch's status: {e}", file=sys.stderr)
        return 4
    print("Not paired within 5 minutes. Run `iceperch pair` again to try once more.")
    return 1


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
    run.add_argument("--decoder", choices=("vah264dec", "nvh264dec", "avdec_h264"),
                     help="force a decoder (default: VA-API, then NVIDIA, then software)")
    run.add_argument("--stats", type=int, default=0, metavar="S", help="log stats every S seconds")
    run.add_argument("--seat-file", metavar="PATH", help=argparse.SUPPRESS)  # tests: stands in for logind
    run.add_argument("--no-notify", action="store_true", help="no desktop notifications")
    run.add_argument("-v", "--verbose", action="store_true")
    status = sub.add_parser("status", help="show what the running service is doing")
    status.add_argument("--json", action="store_true", help="print the raw snapshot")
    pair = sub.add_parser("pair", help="allow an iPhone to pair with this computer (as the notification's "
                                       "Pair button does) and show its code")
    doctor = sub.add_parser("doctor", help="check every link from the kernel module to the phone, and say "
                                           "what to fix (safe to paste into a bug report)")
    doctor.add_argument("--device", help="check this v4l2loopback device (default: the one labelled "
                                         "'iPhone Camera')")
    doctor.add_argument("--usbmux-socket", default="/var/run/usbmuxd", metavar="PATH", help=argparse.SUPPRESS)
    for p in (run, status, pair, doctor):
        p.add_argument("--status-socket", default=ST.default_socket_path(), metavar="PATH",
                       help="status socket (default: %(default)s)")
    args = ap.parse_args(argv)
    if args.cmd == "status":
        return cmd_status(args)
    if args.cmd == "pair":
        return cmd_pair(args)
    if args.cmd == "doctor":
        return cmd_doctor(args)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")
    return cmd_run(args)


if __name__ == "__main__":
    sys.exit(main())
