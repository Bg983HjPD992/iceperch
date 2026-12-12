"""`iceperch doctor`: each link of the chain broken in turn, on fixture system trees and against fakemux +
fakephone + a running service. Never touches the real camera: the end-to-end service uses --sink fake, and the
device test needs $ICEPERCH_TEST_DEVICE."""

from __future__ import annotations

import contextlib
import getpass
import io
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from iceperch import doctor as D
from iceperch import status as ST

from .fakemux import FakeUsbmuxd
from .support import FakePhoneProcess, free_port

LINUX = Path(__file__).resolve().parent.parent
SERIAL_1 = "00008120-0000000000000001"


def wait_for(pred, timeout: float = 10.0, step: float = 0.1):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        v = pred()
        if v:
            return v
        time.sleep(step)
    return pred()


class Tree:
    """A fake root: /sys, /etc and /usr as a v4l2loopback system would have them."""

    def __init__(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="iceperch-doctor-"))
        self.write("etc/os-release", 'PRETTY_NAME="Ubuntu 24.04.1 LTS"\nID=ubuntu\nID_LIKE=debian\n')
        self.write("usr/sbin/usbmuxd", "")

    def write(self, rel: str, text: str | bytes) -> Path:
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(text, bytes):
            p.write_bytes(text)
        else:
            p.write_text(text)
        return p

    def module(self, version: str | None = "0.15.3") -> None:
        (self.root / "sys/module/v4l2loopback").mkdir(parents=True, exist_ok=True)
        if version:
            self.write("sys/module/v4l2loopback/version", version + "\n")

    def loopback(self, n: int, label: str) -> None:
        self.write(f"sys/class/video4linux/video{n}/name", label + "\n")
        self.write(f"sys/class/video4linux/video{n}/max_openers", "10\n")

    def webcam(self, n: int) -> None:
        self.write(f"sys/class/video4linux/video{n}/name", "Integrated_Webcam_HD\n")

    def secure_boot(self, on: bool) -> None:
        self.write("sys/firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c",
                   b"\x06\x00\x00\x00" + (b"\x01" if on else b"\x00"))

    def env(self, **kw) -> D.Env:
        kw.setdefault("usbmux_socket", str(self.root / "run/usbmuxd"))
        kw.setdefault("status_socket", str(self.root / "run/iceperch.sock"))
        return D.Env(root=str(self.root), **kw)

    def cleanup(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)


def by_text(checks: list[D.Check], needle: str) -> D.Check:
    hits = [c for c in checks if needle in c.text]
    assert hits, f"no check mentions {needle!r}: {[c.text for c in checks]}"
    return hits[0]


class ChainOnFixturesTest(unittest.TestCase):
    def setUp(self):
        self.t = Tree()
        self.addCleanup(self.t.cleanup)

    def test_module_not_installed(self):
        checks = D.run_checks(self.t.env())
        c = by_text(checks, "not installed for this kernel")
        self.assertEqual(c.status, D.FAIL)
        self.assertIn("sudo apt install v4l2loopback-dkms", c.fix[0])

    def test_module_missing_on_fedora_says_dnf(self):
        self.t.write("etc/os-release", 'PRETTY_NAME="Fedora Linux 41"\nID=fedora\n')
        c = by_text(D.run_checks(self.t.env()), "not installed")
        self.assertTrue(c.fix[0].startswith("sudo dnf install"))

    def test_module_installed_not_loaded_secure_boot_dkms(self):
        import platform
        self.t.write(f"lib/modules/{platform.release()}/updates/dkms/v4l2loopback.ko.zst", "")
        self.t.secure_boot(True)
        c = by_text(D.run_checks(self.t.env()), "installed but not loaded")
        self.assertEqual(c.status, D.FAIL)
        self.assertIn("Secure Boot is on", c.text)
        self.assertIn("mokutil --import", c.fix[0])
        self.assertIn("Secure Boot on", D.format_report(self.t.env(), []))

    def test_module_installed_not_loaded_plain(self):
        import platform
        self.t.write(f"lib/modules/{platform.release()}/ubuntu/dkms/v4l2loopback/v4l2loopback.ko.zst", "")
        self.t.secure_boot(False)
        c = by_text(D.run_checks(self.t.env()), "installed but not loaded")
        self.assertEqual(c.fix, ["sudo modprobe v4l2loopback"])

    def test_old_module_warns(self):
        self.t.module(version=None)  # 0.12 dkms builds report no version
        self.t.loopback(0, "iPhone Camera")
        c = by_text(D.run_checks(self.t.env()), "Before 0.13")
        self.assertEqual(c.status, D.WARN)

    def test_finds_iphone_camera_among_several_devices(self):
        self.t.module()
        self.t.webcam(1)
        self.t.loopback(9, "Iceperch Dev")
        self.t.loopback(0, "iPhone Camera")
        self.t.loopback(10, "OBS Virtual Camera")
        c = by_text(D.run_checks(self.t.env()), "camera \"iPhone Camera\" is /dev/video0")
        self.assertEqual(c.status, D.OK)
        self.assertIn('/dev/video9 "Iceperch Dev"', c.text)
        self.assertIn('/dev/video10 "OBS Virtual Camera"', c.text)
        self.assertNotIn("Integrated", c.text)

    def test_device_option_checks_that_device(self):
        self.t.module()
        self.t.loopback(0, "iPhone Camera")
        self.t.loopback(9, "Iceperch Dev")
        self.assertEqual(by_text(D.run_checks(self.t.env(device="/dev/video9")), "checking /dev/video9").status,
                         D.OK)
        self.assertEqual(by_text(D.run_checks(self.t.env(device="/dev/video5")), "not a v4l2loopback").status,
                         D.FAIL)

    def test_label_missing_without_our_config(self):
        self.t.module()
        self.t.loopback(0, "Iriun Webcam")
        c = by_text(D.run_checks(self.t.env()), "No camera is called")
        self.assertEqual(c.status, D.FAIL)
        self.assertIn("settings are not installed", c.text)
        self.assertIn("install.sh", c.fix[0])

    def test_label_missing_with_our_config(self):
        self.t.module()
        self.t.loopback(0, "Dummy video device (0x0000)")
        self.t.write("etc/modprobe.d/iceperch.conf", 'options v4l2loopback card_label="iPhone Camera"\n')
        c = by_text(D.run_checks(self.t.env()), "No camera is called")
        self.assertIn("loaded before", c.text)
        self.assertEqual(c.fix[0], "restart the computer")

    def test_two_devices_with_the_label(self):
        self.t.module()
        self.t.loopback(0, "iPhone Camera")
        self.t.loopback(3, "iPhone Camera")
        self.assertEqual(by_text(D.run_checks(self.t.env()), "2 devices are called").status, D.WARN)

    def test_iriun_config_reported_not_ours(self):
        self.t.module()
        self.t.loopback(0, "iPhone Camera")
        self.t.write("etc/modprobe.d/iceperch.conf", 'options v4l2loopback card_label="iPhone Camera"\n')
        self.t.write("etc/modprobe.d/alsa-base.conf", "options snd-hda-intel model=auto\n")
        self.assertEqual(by_text(D.run_checks(self.t.env()), "no other app").status, D.OK)
        self.t.write("etc/modprobe.d/iriunwebcam-options.conf",
                     'options v4l2loopback exclusive_caps=1 card_label="Iriun Webcam"\n')
        # Both cameras exist (the package added ours next to Iriun's): only a note.
        self.t.loopback(1, "Iriun Webcam")
        c = by_text(D.run_checks(self.t.env()), "another app's v4l2loopback settings")
        self.assertEqual(c.status, D.NOTE)
        self.assertIn("/etc/modprobe.d/iriunwebcam-options.conf", c.text)
        # Iriun's settings won and there is no "iPhone Camera": the device check says why, the config check how.
        shutil.rmtree(self.t.root / "sys/class/video4linux/video0")
        checks = D.run_checks(self.t.env())
        dev = by_text(checks, "settings (/etc/modprobe.d/iriunwebcam-options.conf) named")
        self.assertEqual(dev.status, D.FAIL)
        self.assertIn("install.sh --disable-conflicting", dev.fix[0])
        c = by_text(checks, "Whichever the kernel reads last")
        self.assertEqual(c.status, D.WARN)
        self.assertIn("--disable-conflicting", c.fix[0])

    def test_packaged_install_gives_package_fixes_and_reads_vendor_dirs(self):
        self.t.module()
        self.t.write("usr/lib/iceperch/iceperch/__init__.py", "")
        self.t.write("usr/lib/modprobe.d/iceperch.conf", 'options v4l2loopback card_label="iPhone Camera"\n')
        self.t.write("etc/modprobe.d/iriunwebcam-options.conf",
                     'options v4l2loopback exclusive_caps=1 card_label="Iriun Webcam"\n')
        self.t.loopback(0, "Iriun Webcam")
        checks = D.run_checks(self.t.env())
        dev = by_text(checks, "named the virtual camera")
        self.assertIn("uninstall the other webcam app", dev.fix[0])
        self.assertNotIn("install.sh", " ".join(f for c in checks for f in c.fix))
        self.assertNotIn("/usr/lib/modprobe.d/iceperch.conf", dev.text)  # ours is never "another app's"
        # Iriun's file under a vendor directory is found too.
        (self.t.root / "etc/modprobe.d/iriunwebcam-options.conf").rename(self.t.root / "x")
        self.t.write("usr/lib/modprobe.d/iriun.conf", 'options v4l2loopback card_label="Iriun Webcam"\n')
        self.assertIn("/usr/lib/modprobe.d/iriun.conf", by_text(D.run_checks(self.t.env()), "named the").text)

    def test_usbmuxd_missing_and_not_running(self):
        self.t.module()
        self.t.loopback(0, "iPhone Camera")
        self.assertEqual(by_text(D.run_checks(self.t.env()), "usbmuxd is not running").status, D.FAIL)
        os.unlink(self.t.root / "usr/sbin/usbmuxd")
        c = by_text(D.run_checks(self.t.env()), "usbmuxd is not installed")
        self.assertEqual(c.fix, ["sudo apt install usbmuxd"])

    def test_service_not_running(self):
        self.t.module()
        self.t.loopback(0, "iPhone Camera")
        unit = self.t.write("home/.config/systemd/user/iceperch.service", "")
        c = by_text(D.run_checks(self.t.env()), "service is not running")
        self.assertIn("install.sh", c.fix[0])
        c = by_text(D.run_checks(self.t.env(unit_paths=(str(unit),))), "service is not running")
        self.assertIn("systemctl --user start iceperch", c.fix[0])

    def test_exit_code(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(D.main(self.t.env()), 1)
        self.assertIn("problems found", out.getvalue())


class ChainEndToEndTest(unittest.TestCase):
    """The real service (--sink fake) behind fakemux; fakephone plays the app."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="iceperch-doc-e2e-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.mux_path = str(self.tmp / "usbmuxd")
        self.sock = str(self.tmp / "status.sock")
        self.mux = FakeUsbmuxd(self.mux_path)
        self.addCleanup(self.mux.exit)
        self.service: subprocess.Popen | None = None

    def start_service(self) -> None:
        self.service = subprocess.Popen(
            [sys.executable, "-m", "iceperch", "run", "--sink", "fake", "--connect", f"usbmux://{self.mux_path}",
             "--status-socket", self.sock], cwd=LINUX, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(self.stop_service)
        self.assertTrue(wait_for(lambda: self.status() is not None and not self.status().get("starting")))

    def stop_service(self) -> None:
        if self.service and self.service.poll() is None:
            self.service.send_signal(signal.SIGTERM)
            self.service.wait(timeout=10)

    def status(self) -> dict | None:
        try:
            return ST.read_status(self.sock, timeout=1)
        except (OSError, ValueError):
            return None

    def doctor(self) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-m", "iceperch", "doctor", "--usbmux-socket", self.mux_path,
                               "--status-socket", self.sock], cwd=LINUX, capture_output=True, text=True,
                              timeout=30)

    def test_each_link_in_turn(self):
        r = self.doctor()
        self.assertEqual(r.returncode, 1)
        self.assertIn("service is not running", r.stdout)
        self.assertIn("sees no iPhone", r.stdout)

        self.start_service()
        self.mux.attach(1, None)          # plugged in, app closed: Connect is refused
        self.mux.untrusted.add(1)
        self.assertTrue(wait_for(lambda: "not open" in (self.status() or {}).get("phone", {}).get(
            "waiting_reason", "")))
        r = self.doctor()
        self.assertEqual(r.returncode, 1)
        self.assertIn("iPhone ...0001 on USB", r.stdout)
        self.assertIn("does not trust this computer", r.stdout)
        self.assertIn("app is not open", r.stdout)
        self.assertIn("service running", r.stdout)
        self.assertIn("test mode", r.stdout)
        self.assertNotIn(SERIAL_1, r.stdout)

        self.mux.untrusted.clear()
        r = self.doctor()
        self.assertIn("the iPhone trusts this computer", r.stdout)

        port = free_port()
        phone = FakePhoneProcess(port)
        self.addCleanup(phone.kill)
        self.mux.detach(1)
        self.mux.attach(1, port)
        self.assertTrue(wait_for(lambda: (self.status() or {}).get("camera", {}).get("mode") == "live"))
        time.sleep(3)  # let the frame rate settle
        r = self.doctor()
        self.assertIn("app is streaming (fakephone", r.stdout)
        self.assertIn("showing live video", r.stdout)
        self.assertNotIn("app is not open", r.stdout)
        self.check_paste_safe(r.stdout)

        self.stop_service()
        r = self.doctor()
        self.assertIn("service is not running", r.stdout)
        self.assertEqual(r.returncode, 1)

    def check_paste_safe(self, out: str) -> None:
        self.assertNotIn(socket.gethostname(), out)
        self.assertNotIn(getpass.getuser(), out)
        self.assertNotIn(os.path.expanduser("~"), out)
        self.assertNotIn(str(self.tmp), out)


DEVICE = os.environ.get("ICEPERCH_TEST_DEVICE")


@unittest.skipUnless(DEVICE and os.access(DEVICE, os.R_OK | os.W_OK), "set ICEPERCH_TEST_DEVICE to a spare "
                                                                        "v4l2loopback device")
class ReaderTest(unittest.TestCase):
    """A service writing the test device and a GStreamer reader: doctor names the reader."""

    def test_reader_named(self):
        tmp = Path(tempfile.mkdtemp(prefix="iceperch-doc-dev-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        sock = str(tmp / "status.sock")
        port = free_port()
        service = subprocess.Popen([sys.executable, "-m", "iceperch", "run", "--device", DEVICE, "--connect",
                                    f"tcp://127.0.0.1:{port}", "--status-socket", sock], cwd=LINUX,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (service.terminate(), service.wait(10)))
        self.assertTrue(wait_for(lambda: os.path.exists(sock)))
        time.sleep(1.5)  # exclusive_caps=1: readable once the producer writes

        def doctor() -> str:
            return subprocess.run([sys.executable, "-m", "iceperch", "doctor", "--device", DEVICE,
                                   "--status-socket", sock], cwd=LINUX, capture_output=True, text=True,
                                  timeout=30).stdout

        out = doctor()
        self.assertIn(f"checking {DEVICE}", out)
        self.assertIn("no app has the camera open", out)
        reader = subprocess.Popen(["gst-launch-1.0", "-q", "v4l2src", f"device={DEVICE}", "!", "fakesink"],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (reader.terminate(), reader.wait(10)))
        time.sleep(2)
        out = doctor()
        self.assertIn("camera in use by: gst-launch-1.0", out)
        self.assertIn("frames/s", out)


if __name__ == "__main__":
    unittest.main()
