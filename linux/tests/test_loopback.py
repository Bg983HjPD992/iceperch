"""The "iPhone Camera" device: the control-device ioctl layout, each reason it can be missing, and the
service waiting for it (status and one notification) instead of exiting."""

from __future__ import annotations

import os
import platform
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from iceperch import loopback as LB
from iceperch import status as ST

from .test_doctor import Tree, wait_for

LINUX = Path(__file__).resolve().parent.parent


class ControlStructTest(unittest.TestCase):
    def test_matches_v4l2loopback_h(self):
        # 2 ints + char[32] + 4 u32 + 4 ints = 72 bytes; _IOW('~', 1, struct v4l2_loopback_config).
        self.assertEqual(LB._CONFIG.size, 72)
        self.assertEqual(LB.CTL_ADD, 0x40487E01)
        cfg = LB._CONFIG.unpack(LB._CONFIG.pack(-1, -1, b"iPhone Camera", 0, 0, 0, 0, -1, -1, 0, 0))
        self.assertEqual(cfg[2].rstrip(b"\0"), b"iPhone Camera")


class ReasonTest(unittest.TestCase):
    def setUp(self):
        self.t = Tree()
        self.addCleanup(self.t.cleanup)

    def reason(self):
        return LB.missing_camera_reason(str(self.t.root))

    def test_camera_present(self):
        self.t.module()
        self.t.loopback(0, "iPhone Camera")
        self.assertIsNone(self.reason())

    def test_module_missing(self):
        m = self.reason()
        self.assertEqual(m.key, "module-missing")
        self.assertIn(platform.release(), m.status)
        self.assertIn("v4l2loopback-dkms", m.fix[0])

    def test_module_not_loaded(self):
        self.t.write(f"lib/modules/{platform.release()}/kernel/v4l2loopback.ko.zst", "")
        m = self.reason()
        self.assertEqual((m.key, m.summary), ("module-not-loaded", "Restart to finish setting up Iceperch"))

    def test_other_app_settings_won(self):
        self.t.module()
        self.t.loopback(0, "Iriun Webcam")
        self.t.write("usr/lib/modprobe.d/iceperch.conf", 'options v4l2loopback card_label="iPhone Camera"\n')
        self.t.write("etc/modprobe.d/iriunwebcam-options.conf", 'options v4l2loopback card_label="Iriun Webcam"\n')
        m = self.reason()
        self.assertEqual(m.key, "other-app")
        self.assertIn("/etc/modprobe.d/iriunwebcam-options.conf", m.status)
        self.assertNotIn("iceperch.conf", m.status)

    def test_loaded_before_our_settings(self):
        self.t.module()
        self.t.loopback(0, "OBS Virtual Camera")
        self.t.write("usr/lib/modprobe.d/iceperch.conf", 'options v4l2loopback card_label="iPhone Camera"\n')
        m = self.reason()
        self.assertEqual(m.key, "restart")
        self.assertIn('/dev/video0 "OBS Virtual Camera"', m.status)
        self.assertEqual(m.fix[0], "restart the computer")

    def test_not_installed(self):
        self.t.module()
        self.assertEqual(self.reason().key, "not-installed")
        self.assertIn("install.sh", self.reason().fix[0])
        self.t.write("usr/lib/iceperch/iceperch/__init__.py", "")
        self.assertEqual(self.reason().fix, ["reinstall the iceperch package"])

    def test_add_refuses_without_control_device(self):
        with self.assertRaises(OSError):
            LB.add_camera("Iceperch Test Nothing", control=str(self.t.root / "no-such-control"))


class ServiceWaitsForCameraTest(unittest.TestCase):
    """A service with no camera stays up, says why in status, notifies once, and never exits (it used to
    exit 2, and systemd restarted it every 2 s for good)."""

    def test_waits_with_reason_and_one_notification(self):
        tmp = Path(tempfile.mkdtemp(prefix="iceperch-lb-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        sock, record = str(tmp / "status.sock"), tmp / "notes.txt"
        notify = tmp / "notify-send"
        notify.write_text(f'#!/bin/sh\nshift 3; echo "$1" >> {record}\n')
        notify.chmod(0o755)
        env = {**os.environ, "ICEPERCH_NOTIFY_SEND": str(notify), "ICEPERCH_OPEN": "true"}
        svc = subprocess.Popen([sys.executable, "-m", "iceperch", "run", "--label", "Iceperch No Such Camera",
                                "--connect", "tcp://127.0.0.1:9", "--status-socket", sock],
                               cwd=LINUX, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)

        def stop():
            if svc.poll() is None:
                svc.send_signal(signal.SIGTERM)
                svc.communicate(timeout=10)
        self.addCleanup(stop)
        self.assertTrue(wait_for(lambda: os.path.exists(sock)))
        st = wait_for(lambda: (lambda s: s if s.get("standby") else None)(ST.read_status(sock)))
        self.assertTrue(st["standby"].startswith("no virtual camera: "), st)
        self.assertIn("fix: ", st["standby"])
        self.assertIn("as soon as the device appears", ST.format_status(st))
        time.sleep(4)  # several retries: still one notification, still running
        self.assertIsNone(svc.poll())
        self.assertEqual(len(record.read_text().splitlines()), 1)
        svc.send_signal(signal.SIGTERM)
        _, err = svc.communicate(timeout=10)
        self.assertEqual(svc.returncode, 0)
        self.assertEqual(err.count("no camera called"), 1)
        self.assertNotIn("Traceback", err)

    def test_no_permission_is_said_once(self):
        tmp = Path(tempfile.mkdtemp(prefix="iceperch-lb-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        dev, sock = tmp / "video99", str(tmp / "status.sock")
        dev.write_text("")
        dev.chmod(0)
        if os.access(dev, os.W_OK):
            self.skipTest("running as root")
        env = {**os.environ, "ICEPERCH_NOTIFY_SEND": ""}
        svc = subprocess.Popen([sys.executable, "-m", "iceperch", "run", "--device", str(dev),
                                "--connect", "tcp://127.0.0.1:9", "--status-socket", sock],
                               cwd=LINUX, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: svc.poll() is None and svc.kill())
        self.assertTrue(wait_for(lambda: os.path.exists(sock)))
        st = wait_for(lambda: (lambda s: s if s.get("standby") else None)(ST.read_status(sock)))
        self.assertIn("no permission to use", st["standby"])
        time.sleep(3)
        svc.send_signal(signal.SIGTERM)
        _, err = svc.communicate(timeout=10)
        self.assertEqual(err.count("cannot take the camera yet"), 1)


if __name__ == "__main__":
    unittest.main()
