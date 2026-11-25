"""phonecam command line.

    phonecam run [--connect usbmux | tcp://127.0.0.1:7341] [--device /dev/videoN] [--decoder NAME] [--stats S]
    phonecam status [--json]
"""

from __future__ import annotations

import argparse
import json
import logging
import signal
import sys
import time

from . import __version__
from . import status as ST

log = logging.getLogger("phonecam")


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

    Gst.init(None)
    started_at = time.monotonic()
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

    # Claim the status socket first: if another phonecam answers on it, it owns the camera; don't fight it.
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

    output = OutputPipeline(sink=args.sink, device=device, decoder=args.decoder, on_fatal=fatal)
    try:
        output.start()
    except Exception:
        server.stop()
        raise
    receiver = Receiver(args.connect, output)
    receiver.start()
    server.start()
    meter = ST.RateMeter()
    ticks = 0

    def tick() -> bool:
        nonlocal ticks
        snap = ST.build_snapshot(version=__version__, started_at=started_at, output=output, receiver=receiver,
                                 meter=meter, target=receiver.connector.describe(), label=label)
        server.publish(snap)
        ticks += 1
        if args.stats and ticks % args.stats == 0:
            cam, ph, sm = snap["camera"], snap["phone"], snap["stream"]
            log.info("mode=%s link=%s in=%sfps decoded=%sfps out=%sfps %sMbps rtt=%sms gated=%d",
                     cam["mode"], ph["state"], sm["fps_received"], sm["fps_decoded"], cam["output_fps"],
                     sm["mbps"], ph["rtt_ms"], sm["dropped_waiting_for_keyframe"])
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
    receiver.stop()
    output.stop()
    receiver.join(timeout=2)
    return exit_code


def cmd_status(args: argparse.Namespace) -> int:
    try:
        st = ST.read_status(args.status_socket)
    except (FileNotFoundError, ConnectionRefusedError):
        print(f"phonecam is not running (nothing answers on {args.status_socket}).\n"
              "Start it with: systemctl --user start phonecam   (logs: journalctl --user -u phonecam)",
              file=sys.stderr)
        return 3
    except (OSError, ValueError) as e:
        print(f"phonecam did not answer properly on {args.status_socket}: {e}", file=sys.stderr)
        return 4
    if st.get("starting"):
        print("phonecam is starting")
        return 0
    print(json.dumps(st, indent=2) if args.json else ST.format_status(st))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="phonecam", description="iPhone webcam service for Linux")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run", help="run the service in the foreground")
    run.add_argument("--connect", default="usbmux",
                     help="where the phone is: usbmux (default: an iPhone on USB, via usbmuxd), "
                          "usbmux:///path/to/usbmuxd.sock, or tcp://host:port (fakephone: tcp://127.0.0.1:7341)")
    run.add_argument("--device", help="v4l2loopback device (default: the one labelled 'iPhone Camera')")
    run.add_argument("--sink", choices=("v4l2", "fake"), default="v4l2", help="fake: no device, for testing")
    run.add_argument("--decoder", choices=("vah264dec", "avdec_h264"),
                     help="force a decoder (default: VA-API if available)")
    run.add_argument("--stats", type=int, default=0, metavar="S", help="log stats every S seconds")
    run.add_argument("-v", "--verbose", action="store_true")
    status = sub.add_parser("status", help="show what the running service is doing")
    status.add_argument("--json", action="store_true", help="print the raw snapshot")
    for p in (run, status):
        p.add_argument("--status-socket", default=ST.default_socket_path(), metavar="PATH",
                       help="status socket (default: %(default)s)")
    args = ap.parse_args(argv)
    if args.cmd == "status":
        return cmd_status(args)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")
    return cmd_run(args)


if __name__ == "__main__":
    sys.exit(main())
