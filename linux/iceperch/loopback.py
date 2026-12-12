"""The "iPhone Camera" v4l2loopback device: add it without disturbing other apps' devices, and say plainly
why it is missing.

Adding (root only, run by the package's iceperch-camera.service at boot and by its postinst):
v4l2loopback 0.13+ has a control device, /dev/v4l2loopback, that adds a loopback device to the loaded
module. That never unloads the module, so another app's devices (Iriun, OBS) keep working, and it works
while the module is busy, when a reload would fail. Our modprobe options still create the camera at boot
when they are the only ones; this covers the cases they can't: another app's options that the kernel reads
after ours (Iriun's card_label wins), and the module already loaded when the package is installed.
0.12 has no control device: there the answer is a restart (or the conflict report).

    python3 -m iceperch.loopback add       add "iPhone Camera" if no device has that name (root)
    python3 -m iceperch.loopback diagnose  print why there is no camera (any user)

Diagnosing (any user): `missing_camera_reason()` turns the state of /sys and modprobe.d into one of a
few cases, each with a sentence for `iceperch status`, a desktop notification and a fix for doctor.
"""

from __future__ import annotations

import fcntl
import glob
import os
import platform
import struct
import subprocess
import sys
from dataclasses import dataclass

CAMERA_LABEL = "iPhone Camera"
CONTROL = "/dev/v4l2loopback"
OUR_CONFS = ("iceperch.conf", "phonecam.conf")
MODPROBE_DIRS = ("/etc/modprobe.d", "/run/modprobe.d", "/usr/local/lib/modprobe.d", "/usr/lib/modprobe.d",
                 "/lib/modprobe.d")
PACKAGE_MARKER = "/usr/lib/iceperch"  # the .deb/.rpm/AUR install puts the program here

# struct v4l2_loopback_config (v4l2loopback.h, 0.13+): output_nr, unused, card_label[32], min/max
# width/height, max_buffers, max_openers, debug, announce_all_caps.
_CONFIG = struct.Struct("=ii32sIIIIiiii")
_IOC_WRITE = 1
CTL_ADD = (_IOC_WRITE << 30) | (_CONFIG.size << 16) | (ord("~") << 8) | 1


def _read(path: str) -> str | None:
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


def p(root: str, path: str) -> str:
    return os.path.join(root, path.lstrip("/"))


def loopback_devices(root: str = "/") -> list[tuple[str, str]]:
    """(/dev/videoN, card label) of every v4l2loopback device, in device order."""
    def number(path: str) -> int:
        n = os.path.basename(path)[len("video"):]
        return int(n) if n.isdigit() else 0

    found = []
    for d in sorted(glob.glob(p(root, "/sys/class/video4linux/video*")), key=number):
        if os.path.exists(os.path.join(d, "max_openers")):
            found.append(("/dev/" + os.path.basename(d), _read(os.path.join(d, "name")) or ""))
    return found


def version_tuple(v: str | None) -> tuple[int, ...]:
    parts = []
    for x in (v or "").split(".")[:2]:
        if not x.isdigit():
            return ()
        parts.append(int(x))
    return tuple(parts)


def other_configs(root: str = "/") -> list[str]:
    """modprobe.d files other than ours that set v4l2loopback options (Iriun ships one)."""
    found = []
    for d in MODPROBE_DIRS:
        for f in sorted(glob.glob(p(root, d) + "/*.conf")):
            if os.path.basename(f) in OUR_CONFS:
                continue
            for line in (_read(f) or "").splitlines():
                words = line.split()
                if len(words) >= 2 and words[0] == "options" and words[1] == "v4l2loopback":
                    found.append(d + "/" + os.path.basename(f))
                    break
    return found


def our_config_installed(root: str = "/") -> bool:
    return any(os.path.exists(p(root, f"{d}/{OUR_CONFS[0]}")) for d in MODPROBE_DIRS)


def packaged(root: str = "/") -> bool:
    return os.path.isdir(p(root, PACKAGE_MARKER))


def module_installed(root: str = "/") -> bool:
    """Is there a v4l2loopback module for the running kernel?"""
    if root != "/":
        return bool(glob.glob(p(root, f"/lib/modules/{platform.release()}/**/v4l2loopback.ko*"), recursive=True))
    try:
        r = subprocess.run(["modinfo", "-n", "v4l2loopback"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0 and bool(r.stdout.strip())


@dataclass
class Missing:
    """Why there is no "iPhone Camera" device."""
    key: str            # module-missing | module-not-loaded | other-app | restart
    status: str         # a short sentence for `iceperch status`
    summary: str        # notification title
    body: str           # notification text
    fix: list[str]      # doctor's fix lines


def missing_camera_reason(root: str = "/", label: str = CAMERA_LABEL) -> Missing | None:
    """None when a device called `label` exists. Otherwise the most useful explanation."""
    devs = loopback_devices(root)
    if any(lb == label for _, lb in devs):
        return None
    pkg = packaged(root)
    if not os.path.isdir(p(root, "/sys/module/v4l2loopback")):
        if not module_installed(root):
            fix = (["sudo apt install v4l2loopback-dkms   (Fedora: sudo dnf install akmod-v4l2loopback from "
                    "RPM Fusion; Arch: sudo pacman -S v4l2loopback-dkms)", "then restart the computer"])
            return Missing("module-missing",
                           f"the v4l2loopback kernel module is not installed for this kernel ({platform.release()})",
                           "Iceperch needs one more package",
                           "The v4l2loopback kernel module, which provides the virtual camera, is not installed.",
                           fix)
        return Missing("module-not-loaded", "the v4l2loopback kernel module is not loaded",
                       "Restart to finish setting up Iceperch",
                       "The virtual camera appears after a restart.",
                       ["restart the computer", "or: sudo modprobe v4l2loopback"])
    others = other_configs(root)
    if others:
        names = ", ".join(others)
        return Missing("other-app",
                       f"another app's v4l2loopback settings ({names}) named the virtual camera "
                       f"({', '.join(repr(lb) for _, lb in devs) or 'no devices'})",
                       "Another webcam app is using the virtual camera",
                       "Another app (Iriun Webcam?) set up the virtual camera module with its own settings, so "
                       "there is no \"iPhone Camera\".",
                       ["uninstall the other webcam app, or remove its file: " + names,
                        "then restart the computer"] if pkg else
                       ["linux/install/install.sh --disable-conflicting   (moves them aside, never deletes; "
                        "--uninstall puts them back)", "then restart the computer"])
    listing = ", ".join(f"{d} \"{lb}\"" for d, lb in devs) or "none"
    if not our_config_installed(root):
        return Missing("not-installed", f"no camera is called \"{label}\" (loopback devices: {listing}) and "
                                        "Iceperch's module settings are not installed",
                       "Iceperch is not fully installed", "Its virtual camera settings are missing.",
                       ["reinstall the iceperch package"] if pkg else
                       ["run linux/install/install.sh from the Iceperch source, then restart the computer"])
    return Missing("restart", f"no camera is called \"{label}\" (loopback devices: {listing}): the module was "
                              "loaded before Iceperch's settings applied (it was in use during the install, or "
                              "another app loaded it)",
                   "Restart to finish setting up Iceperch",
                   "The virtual camera appears after a restart.",
                   ["restart the computer",
                    "or, with every video app closed: sudo modprobe -r v4l2loopback && sudo modprobe v4l2loopback"])


def add_camera(label: str = CAMERA_LABEL, control: str = CONTROL) -> str:
    """Add a loopback device called `label` (exclusive_caps, like our modprobe options) unless one exists.
    Returns what happened. Raises OSError when it can't (0.12 has no control device; not root)."""
    for dev, lb in loopback_devices():
        if lb == label:
            return f"\"{label}\" is already {dev}"
    cfg = _CONFIG.pack(-1, -1, label.encode()[:31], 0, 0, 0, 0, -1, -1, 0, 0)  # announce_all_caps 0 = exclusive
    fd = os.open(control, os.O_RDWR)
    try:
        nr = fcntl.ioctl(fd, CTL_ADD, bytearray(cfg), True)  # returns the new device's number
    finally:
        os.close(fd)
    return f"added \"{label}\" as /dev/video{nr}"


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else "diagnose"
    if cmd == "add":
        if not os.path.isdir("/sys/module/v4l2loopback"):
            print("v4l2loopback is not loaded; nothing to add to")
            return 0
        if version_tuple(_read("/sys/module/v4l2loopback/version")) < (0, 13):
            print("v4l2loopback is older than 0.13 (no control device); the camera comes from the modprobe options")
            return 0
        try:
            print(add_camera())
        except OSError as e:
            print(f"could not add \"{CAMERA_LABEL}\": {e}", file=sys.stderr)
            return 1
        return 0
    if cmd == "diagnose":
        m = missing_camera_reason()
        print("the camera exists" if m is None else f"{m.key}: {m.status}\n  " + "\n  ".join(m.fix))
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
