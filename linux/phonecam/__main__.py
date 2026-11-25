"""phonecam command line.

    python3 -m phonecam run [--connect tcp://127.0.0.1:7341] [--device /dev/videoN] [--decoder NAME]

`phonecam status` arrives with the status socket (linux/PLAN.md step 6).
"""

from __future__ import annotations

import argparse
import logging
import signal
import sys

import gi

gi.require_version("Gst", "1.0")
from gi.repository import GLib, Gst  # noqa: E402

from . import __version__  # noqa: E402
from .pipeline import CAMERA_LABEL, DECODERS, OutputPipeline, find_loopback_device, list_loopback_devices  # noqa: E402
from .receiver import Receiver  # noqa: E402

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
    Gst.init(None)
    device = args.device
    if args.sink == "v4l2" and device is None:
        device = find_loopback_device(CAMERA_LABEL)
        if device is None:
            others = ", ".join(f"{d} ({label})" for d, label in list_loopback_devices()) or "none"
            log.error("no v4l2loopback device labelled %r (loopback devices: %s). Load v4l2loopback "
                      "with card_label=\"%s\" or pass --device /dev/videoN", CAMERA_LABEL, others, CAMERA_LABEL)
            return 2
    if args.sink == "v4l2":
        warn_old_loopback()

    loop = GLib.MainLoop()
    exit_code = 0

    def fatal(message: str) -> None:
        nonlocal exit_code
        exit_code = 1
        loop.quit()

    output = OutputPipeline(sink=args.sink, device=device, decoder=args.decoder, on_fatal=fatal)
    output.start()
    receiver = Receiver(args.connect, output)
    receiver.start()

    def quit_(*_):
        loop.quit()
        return GLib.SOURCE_REMOVE

    for sig in (signal.SIGINT, signal.SIGTERM):
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, quit_)
    if args.stats:
        def print_stats() -> bool:
            s = receiver.stats
            log.info("mode=%s link=%s frames=%d gated=%d rtt=%s out=%d", output.mode(), s.state, s.frames,
                     s.gated_frames, f"{s.rtt_ms:.1f}ms" if s.rtt_ms is not None else "-",
                     output.output_frames)
            return GLib.SOURCE_CONTINUE
        GLib.timeout_add_seconds(args.stats, print_stats)

    loop.run()
    receiver.stop()
    output.stop()
    receiver.join(timeout=2)
    return exit_code


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="phonecam", description="iPhone webcam service for Linux")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run", help="run the service in the foreground")
    run.add_argument("--connect", default="tcp://127.0.0.1:7341",
                     help="phone address (default tcp://127.0.0.1:7341: fakephone, or iproxy 7341 7341)")
    run.add_argument("--device", help=f"v4l2loopback device (default: the one labelled {CAMERA_LABEL!r})")
    run.add_argument("--sink", choices=("v4l2", "fake"), default="v4l2", help="fake: no device, for testing")
    run.add_argument("--decoder", choices=DECODERS, help="force a decoder (default: VA-API if available)")
    run.add_argument("--stats", type=int, default=0, metavar="S", help="log stats every S seconds")
    run.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")
    return cmd_run(args)


if __name__ == "__main__":
    sys.exit(main())
