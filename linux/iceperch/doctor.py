"""`iceperch doctor`: walk the chain from kernel module to frames, and say what is wrong and what to type.

Read-only. It never opens the camera device, never connects to the phone's port (that would compete with the
service), and never changes the service. It reads /sys, /proc and /etc/modprobe.d, asks usbmuxd which phones
are attached (ListDevices) and whether they trust this computer (ReadPairRecord; the record itself is
discarded unread), and reads the service's status snapshot.

The output is meant to be pasted into a public issue: no hostname, no user name, no home paths, and the
phone's serial only as its last 4 characters.

Exit code: 0 when nothing failed (notes and warnings allowed), 1 otherwise.
"""

from __future__ import annotations

import glob
import os
import platform
import shutil
import socket
import subprocess
from dataclasses import dataclass, field

from . import __version__
from . import status as ST
from . import loopback as LB
from . import usbmux

CAMERA_LABEL = "iPhone Camera"
OUR_MODPROBE_CONF = "iceperch.conf"
OLD_MODPROBE_CONF = "phonecam.conf"
GOOD_FPS = 25.0

OK, NOTE, WARN, FAIL, SKIP = "ok", "note", "warn", "FAIL", "skip"


@dataclass
class Check:
    status: str
    text: str
    fix: list[str] = field(default_factory=list)


@dataclass
class Env:
    """Where doctor looks. Tests point these at fixture directories and fake daemons."""
    root: str = "/"                     # prefix for /sys, /etc, /proc, /usr
    usbmux_socket: str = usbmux.DEFAULT_SOCKET
    status_socket: str = field(default_factory=ST.default_socket_path)
    label: str = CAMERA_LABEL
    device: str | None = None           # check this device instead of the one labelled `label`
    unit_paths: tuple[str, ...] = ()    # where an installed iceperch.service may be

    def p(self, path: str) -> str:
        return os.path.join(self.root, path.lstrip("/"))


def _read(path: str) -> str | None:
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


def _version_tuple(v: str | None) -> tuple[int, ...]:
    parts = []
    for x in (v or "").split(".")[:2]:
        if not x.isdigit():
            return ()
        parts.append(int(x))
    return tuple(parts)


# -- system ------------------------------------------------------------------

def os_name(env: Env) -> str:
    text = _read(env.p("/etc/os-release")) or ""
    fields = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
    return fields.get("PRETTY_NAME", "").strip('"') or "unknown Linux"


def distro_family(env: Env) -> str:
    text = (_read(env.p("/etc/os-release")) or "").lower()
    ids = " ".join(line.split("=", 1)[1] for line in text.splitlines() if line.startswith(("id=", "id_like=")))
    if "fedora" in ids or "rhel" in ids:
        return "fedora"
    if "arch" in ids:
        return "arch"
    return "debian"


def install_cmd(env: Env, package: dict[str, str]) -> str:
    fam = distro_family(env)
    return {"fedora": f"sudo dnf install {package['fedora']}", "arch": f"sudo pacman -S {package['arch']}"}.get(
        fam, f"sudo apt install {package['debian']}")


def secure_boot(env: Env) -> bool | None:
    """True/False from the SecureBoot EFI variable; None when not an EFI boot or unreadable."""
    for path in glob.glob(env.p("/sys/firmware/efi/efivars/SecureBoot-*")):
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError:
            return None
        if len(data) >= 5:
            return data[4] == 1  # 4 bytes of attributes, then the value
    return None


# -- the kernel module and its devices -----------------------------------------

def loopback_devices(env: Env) -> list[tuple[str, str]]:
    found = []
    def number(path: str) -> int:
        n = os.path.basename(path)[len("video"):]
        return int(n) if n.isdigit() else 0

    for d in sorted(glob.glob(env.p("/sys/class/video4linux/video*")), key=number):
        if os.path.exists(os.path.join(d, "max_openers")):
            found.append(("/dev/" + os.path.basename(d), _read(os.path.join(d, "name")) or ""))
    return found


def module_file(env: Env) -> str | None:
    """Where modprobe would load v4l2loopback from, or None if no module is installed for this kernel."""
    if env.root != "/":
        hits = glob.glob(env.p(f"/lib/modules/{platform.release()}/**/v4l2loopback.ko*"), recursive=True)
        return hits[0] if hits else None
    try:
        r = subprocess.run(["modinfo", "-n", "v4l2loopback"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None


def other_loopback_configs(env: Env) -> list[str]:
    """modprobe.d files other than ours that set v4l2loopback options (Iriun ships one)."""
    return LB.other_configs(env.root)


def check_module(env: Env) -> tuple[Check, bool]:
    if not os.path.isdir(env.p("/sys/module/v4l2loopback")):
        mod = module_file(env)
        sb = secure_boot(env)
        if mod is None:
            fix = [install_cmd(env, {"debian": "v4l2loopback-dkms", "fedora": "akmod-v4l2loopback",
                                     "arch": "v4l2loopback-dkms"}),
                   "then restart the computer" if LB.packaged(env.root) else
                   "then run linux/install/install.sh from the Iceperch source and reboot"]
            return Check(FAIL, "The v4l2loopback kernel module is not installed for this kernel "
                               f"({platform.release()}). It provides the virtual camera.", fix), False
        fix = ["sudo modprobe v4l2loopback"]
        text = "The v4l2loopback kernel module is installed but not loaded."
        if sb and "/updates/" in mod:
            text += (" Secure Boot is on and this module was built locally (DKMS), so the kernel refuses it "
                     "until its signing key is enrolled.")
            fix = ["sudo mokutil --import /var/lib/shim-signed/mok/MOK.der   (choose a one-time password)",
                   "reboot, choose \"Enroll MOK\" on the blue screen, enter that password, then reboot",
                   "sudo modprobe v4l2loopback"]
        elif sb is not None:
            text += f" Secure Boot is {'on' if sb else 'off'}."
        return Check(FAIL, text, fix), False
    v = _read(env.p("/sys/module/v4l2loopback/version"))
    if _version_tuple(v) < (0, 13):
        return Check(WARN, f"v4l2loopback {v or '(unknown version, probably 0.12)'} is loaded. Before 0.13, a "
                           "second camera app closing can end the first app's video.",
                     ["restart the computer: Iceperch prefers the kernel's own newer v4l2loopback when it has "
                      "one (Ubuntu 24.04 and later); older releases only have 0.12, which works with that caveat"]
                     if LB.packaged(env.root) else
                     ["run linux/install/install.sh from the Iceperch source, then reboot"]), True
    return Check(OK, f"v4l2loopback {v} loaded"), True


def check_device(env: Env) -> tuple[Check, str | None]:
    devs = loopback_devices(env)
    listing = ", ".join(f"{d} \"{lb}\"" for d, lb in devs) or "none"
    if env.device:
        match = [d for d, _ in devs if d == env.device]
        if not match:
            return Check(FAIL, f"{env.device} is not a v4l2loopback device (loopback devices: {listing})."), None
        return Check(OK, f"checking {env.device} (loopback devices: {listing})"), env.device
    match = [d for d, lb in devs if lb == env.label]
    if len(match) > 1:
        return Check(WARN, f"{len(match)} devices are called \"{env.label}\" ({listing}); video apps may pick "
                           "the wrong one. Iceperch uses the first.",
                     ["reboot (the extra devices were added by hand or by another app)"]), match[0]
    if match:
        extra = f" (all loopback devices: {listing})" if len(devs) > 1 else ""
        return Check(OK, f"camera \"{env.label}\" is {match[0]}{extra}"), match[0]
    why = LB.missing_camera_reason(env.root, env.label)
    text = why.status if why else f"no camera is called \"{env.label}\" (loopback devices: {listing})"
    return Check(FAIL, text[0].upper() + text[1:] + ".", why.fix if why else ["restart the computer"]), None


def check_other_configs(env: Env, camera_ok: bool = False) -> Check:
    others = other_loopback_configs(env)
    if not others:
        return Check(OK, "no other app's v4l2loopback settings")
    names = ", ".join(others)
    if camera_ok:
        return Check(NOTE, f"another app's v4l2loopback settings are installed ({names}); both cameras exist, "
                           "so this is fine")
    fix = (["uninstall the other webcam app (Iceperch never changes its files), or add its camera next to "
            "Iceperch's: restart the computer"] if LB.packaged(env.root) else
           ["linux/install/install.sh --disable-conflicting   (moves them aside, never deletes; "
            "--uninstall puts them back)", "then reboot"])
    return Check(WARN, f"Another app's v4l2loopback settings are installed ({names}; Iriun Webcam ships one). "
                       "Whichever the kernel reads last decides the camera's name.", fix)


def readers(env: Env, device: str, exclude_pids: set[int]) -> list[str]:
    """Names of processes (visible to this user) that have `device` open, besides the service."""
    try:
        target = os.stat(env.p(device)).st_rdev
    except OSError:
        return []
    names = set()
    for fd_dir in glob.glob(env.p("/proc/[0-9]*/fd")):
        pid = int(fd_dir.rstrip("/").split("/")[-2])
        if pid in exclude_pids or pid == os.getpid():
            continue
        try:
            fds = os.listdir(fd_dir)
        except OSError:
            continue
        for fd in fds:
            try:
                st = os.stat(os.path.join(fd_dir, fd))
            except OSError:
                continue
            if st.st_rdev == target and (st.st_mode & 0o170000) == 0o020000:
                names.add(_read(os.path.join(os.path.dirname(fd_dir), "comm")) or f"pid {pid}")
                break
    return sorted(names)


# -- usbmuxd and the phone -----------------------------------------------------

def _usbmux_request(path: str, msg: dict, timeout: float = 2.0) -> dict:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        s.connect(path)
        usbmux.send_plist(s, {**msg, **usbmux._CLIENT})
        return usbmux.recv_plist(s)


def usb_phones(path: str) -> list[dict]:
    reply = _usbmux_request(path, {"MessageType": "ListDevices"})
    out = []
    for entry in reply.get("DeviceList", []):
        props = entry.get("Properties", {})
        if props.get("ConnectionType", "USB") == "USB":
            out.append(props)
    return out


def phone_trusted(path: str, serial: str) -> bool:
    """usbmuxd holds a pair record for each phone that tapped Trust on this computer. Only its presence is
    used; the record (keys) is never kept or printed."""
    reply = _usbmux_request(path, {"MessageType": "ReadPairRecord", "PairRecordID": serial})
    return reply.get("MessageType") != "Result" and bool(reply.get("PairRecordData"))


def usbmuxd_installed(env: Env) -> bool:
    if env.root == "/":
        return shutil.which("usbmuxd", path="/usr/sbin:/usr/bin:/sbin:/bin") is not None
    return any(os.path.exists(env.p(d + "/usbmuxd")) for d in ("/usr/sbin", "/usr/bin", "/sbin", "/bin"))


def short_serial(serial: str) -> str:
    return f"...{serial[-4:]}" if serial else "?"


# -- the walk ------------------------------------------------------------------

def run_checks(env: Env) -> list[Check]:
    checks: list[Check] = []
    add = checks.append

    module, loaded = check_module(env)
    add(module)
    device = None
    if loaded:
        dev_check, device = check_device(env)
        add(dev_check)
    add(check_other_configs(env, camera_ok=device is not None and not env.device))

    # The service.
    snap = None
    try:
        snap = ST.read_status(env.status_socket)
    except (FileNotFoundError, ConnectionRefusedError):
        installed = any(os.path.exists(p) for p in env.unit_paths)
        add(Check(FAIL, "The Iceperch service is not running.",
                  ["systemctl --user start iceperch   (logs: journalctl --user -u iceperch)"] if installed else
                  ["reinstall the iceperch package, then log out and back in"] if LB.packaged(env.root) else
                  ["run linux/install/install.sh from the Iceperch source"]))
    except (OSError, ValueError) as e:
        add(Check(FAIL, f"The Iceperch service did not answer properly ({e.__class__.__name__}).",
                  ["systemctl --user restart iceperch", "if it keeps happening: journalctl --user -u iceperch"]))
    else:
        if snap.get("starting"):
            add(Check(WARN, "The Iceperch service is still starting; run doctor again in a few seconds."))
            snap = None
        elif snap.get("standby"):
            reason = snap["standby"]
            add(Check(WARN, f"The Iceperch service is standing by: {reason}.",
                      ["only the user at the screen gets the camera: switch to the session that should use it"]
                      if "another user" in reason else
                      ["the device check above says why and what to do"] if reason.startswith("no virtual camera")
                      else ["log in on the computer's own screen (desktop sessions get the camera)",
                            "or add the user to the video group: sudo usermod -aG video $USER, then log in again"]
                      if "no permission" in reason else
                      ["another program or user's service still holds the camera; it should free it within "
                       "seconds", "if this stays: systemctl --user restart iceperch, and report it"]))
            snap = None
        else:
            cam = snap.get("camera", {})
            text = f"service running (Iceperch {snap.get('version')}, up {ST._fmt_duration(snap.get('uptime_s'))})"
            if device and cam.get("device") and cam.get("device") != device:
                add(Check(WARN, f"{text}, but it writes {cam.get('device')}, not {device}.",
                          ["systemctl --user restart iceperch"]))
            elif not cam.get("device") and loaded:
                add(Check(WARN, f"{text}, but writes to no camera device (test mode)."))
            else:
                add(Check(OK, text))

    # usbmuxd and the phone, straight from usbmuxd (read-only requests).
    phone = snap.get("phone", {}) if snap else {}
    over_usb = not snap or phone.get("target", "").startswith("USB")
    phones: list[dict] = []
    if not usbmuxd_installed(env):
        add(Check(FAIL, "usbmuxd is not installed. It is the system service that talks to iPhones over USB.",
                  [install_cmd(env, {"debian": "usbmuxd", "fedora": "usbmuxd", "arch": "usbmuxd"})]))
    elif not os.path.exists(env.usbmux_socket):
        add(Check(FAIL if over_usb else NOTE,
                  "usbmuxd is not running, so no iPhone is plugged in (it starts when one is).",
                  ["plug the iPhone in with a USB cable that carries data (some are charge-only)",
                   "if it is plugged in: unplug it, wait 3 s, plug it in again"]))
    else:
        try:
            phones = usb_phones(env.usbmux_socket)
        except (OSError, ValueError) as e:
            add(Check(FAIL, f"usbmuxd is running but did not answer ({e.__class__.__name__}).",
                      ["sudo systemctl restart usbmuxd"]))
        else:
            if not phones:
                add(Check(FAIL if over_usb else NOTE, "usbmuxd is running, but it sees no iPhone on USB.",
                          ["unlock the iPhone and plug it in again; try another cable or port"]))
            else:
                serial = str(phones[-1].get("SerialNumber", ""))
                more = f" ({len(phones)} iPhones; Iceperch uses the one plugged in last)" if len(phones) > 1 else ""
                add(Check(OK, f"iPhone {short_serial(serial)} on USB{more}"))
                try:
                    trusted = phone_trusted(env.usbmux_socket, serial)
                except (OSError, ValueError):
                    trusted = None
                if trusted is False:
                    add(Check(FAIL, "The iPhone does not trust this computer yet.",
                              ["unlock the iPhone and tap Trust (enter the passcode if asked)",
                               "no prompt? unplug, plug in again with the phone unlocked"]))
                elif trusted:
                    add(Check(OK, "the iPhone trusts this computer"))
                else:
                    add(Check(NOTE, "could not ask usbmuxd whether the iPhone trusts this computer"))

    # The app, decoder, frames: what the service sees.
    if snap:
        cam, sm = snap.get("camera", {}), snap.get("stream", {})
        connected = phone.get("state") == "connected"
        if connected:
            info = phone.get("info") or {}
            what = ", ".join(str(x) for x in (
                info.get("device"), f"{info['camera']} camera" if info.get("camera") else None,
                f"{info.get('width')}x{info.get('height')}@{info.get('fps')}" if info.get("width") else None,
                f"app {info['app']}" if info.get("app") else None) if x)
            if phone.get("paused"):
                add(Check(OK, f"the Iceperch app is connected and paused, because no app is using the camera; "
                              f"it resumes when one opens it ({what or 'details unknown'})"))
            else:
                add(Check(OK, f"the Iceperch app is streaming ({what or 'details unknown'})"))
        else:
            why = phone.get("waiting_reason") or "connecting"
            if "not open" in why:
                add(Check(FAIL, "The iPhone is plugged in, but the Iceperch app is not open on it.",
                          ["open Iceperch on the iPhone and leave it on screen (iOS stops the camera in the "
                           "background)"]))
            elif phones or not over_usb:
                last = f"; last connection ended: {phone['last_error']}" if phone.get("last_error") else ""
                add(Check(FAIL, f"The service is not receiving video: {why}{last}.",
                          ["open Iceperch on the iPhone", "if it is open: systemctl --user restart iceperch"]))
        decoder = cam.get("decoder")
        why = cam.get("decoder_reason") or ""
        gpu = {"vapostproc": ", colour on the GPU", "cuda": ", colour on the GPU (CUDA)"}.get(cam.get("convert"), "")
        if decoder in ("avdec_h264", "openh264dec"):
            fixes = []
            if why.startswith("fell back"):
                fixes = ["the GPU decoder failed during this run; systemctl --user restart iceperch tries it again",
                         "if it keeps failing, report it with this output"]
            elif why.startswith("no GPU decoder"):
                fixes = ["Intel: " + install_cmd(env, {"debian": "gstreamer1.0-plugins-bad intel-media-va-driver",
                                                       "fedora": "gstreamer1-plugins-bad-free intel-media-driver",
                                                       "arch": "gst-plugin-va intel-media-driver"}),
                         "AMD: " + install_cmd(env, {"debian": "gstreamer1.0-plugins-bad mesa-va-drivers",
                                                     "fedora": "gstreamer1-plugins-bad-free mesa-va-drivers",
                                                     "arch": "gst-plugin-va libva-mesa-driver"}),
                         "NVIDIA with its own driver (nvcodec plugin): " + install_cmd(env, {"debian": "gstreamer1.0-plugins-bad",
                                                                            "fedora": "gstreamer1-plugins-bad-freeworld",
                                                                            "arch": "gst-plugins-bad"}),
                         "then: systemctl --user restart iceperch"]
            add(Check(NOTE, f"decoding in software ({decoder}): works, but uses more CPU than a GPU decoder"
                      + (f" ({why})" if why and not fixes else "") + gpu, fixes))
        elif decoder:
            add(Check(OK, f"decoder {decoder}{gpu}" + (f" ({why})" if why else "")))
        fps = cam.get("output_fps")
        mode = cam.get("mode")
        if fps is None:
            add(Check(NOTE, "the service has only just started; frame rate not measured yet"))
        elif fps < GOOD_FPS:
            add(Check(WARN, f"the camera is getting {fps:.1f} frames/s (should be 30).",
                      ["close other heavy apps; if it stays low: systemctl --user restart iceperch, and report it"]))
        else:
            shows = {"live": "live video", "held": "the last frame (phone just went away or paused)",
                     "placeholder": "the placeholder (no phone video)"}.get(mode, mode)
            add(Check(OK, f"camera output {fps:.0f} frames/s, showing {shows}"))
        if connected and not phone.get("paused"):
            rx = sm.get("fps_received")
            if rx is not None and rx < 15:
                add(Check(WARN, f"the phone is sending only {rx:.1f} frames/s.",
                          ["keep the phone cool and on a charger; try another cable"]))

    # Who is watching.
    if device:
        pids = {snap["pid"]} if snap and isinstance(snap.get("pid"), int) else set()
        names = readers(env, device, pids)
        if names:
            add(Check(OK, f"camera in use by: {', '.join(names)}"))
        else:
            add(Check(NOTE, "no app has the camera open right now (open it in your video app, then run "
                            "doctor again to check that part)"))
    return checks


def header(env: Env) -> list[str]:
    sb = secure_boot(env)
    return [f"Iceperch doctor {__version__}",
            f"  system   {os_name(env)}, kernel {platform.release()}, Secure Boot "
            f"{'on' if sb else 'off' if sb is False else 'unknown'}"]


def format_report(env: Env, checks: list[Check]) -> str:
    lines = header(env)
    for c in checks:
        lines.append(f"  {c.status:<4}  {c.text}")
        for i, f in enumerate(c.fix):
            lines.append(f"        {'fix:' if i == 0 else '    '} {f}")
    failed = sum(c.status == FAIL for c in checks)
    warned = sum(c.status == WARN for c in checks)
    if failed:
        lines.append(f"{failed} problem{'s' if failed != 1 else ''} found. Fix the first one first: "
                     "later checks often fail because of it.")
    elif warned:
        lines.append("Working, with warnings above.")
    else:
        lines.append("Everything looks fine.")
    return "\n".join(lines)


def default_unit_paths() -> tuple[str, ...]:
    home = os.path.expanduser("~")
    return (os.path.join(home, ".config/systemd/user/iceperch.service"), "/usr/lib/systemd/user/iceperch.service",
            "/etc/systemd/user/iceperch.service")


def main(env: Env) -> int:
    checks = run_checks(env)
    print(format_report(env, checks))
    return 1 if any(c.status == FAIL for c in checks) else 0
