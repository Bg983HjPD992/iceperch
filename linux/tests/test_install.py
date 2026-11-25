"""install.sh, run for real in its test mode: system files go under a temporary root, user files under a
temporary HOME, and no sudo, depmod, modprobe or systemctl command is executed (only printed)."""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

LINUX = Path(__file__).resolve().parent.parent
INSTALL_SH = LINUX / "install" / "install.sh"
IRIUN_CONF = 'options v4l2loopback exclusive_caps=1 devices=1 card_label="Iriun Webcam"\n'
KERNELS = ("7.0.0-43-generic", "7.0.0-44-generic")


def tree(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


class InstallTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="phonecam-install-"))
        self.root = self.tmp / "root"
        self.home = self.tmp / "home"
        self.home.mkdir()
        (self.root / "etc/modprobe.d").mkdir(parents=True)
        (self.root / "etc/modprobe.d/iriunwebcam-options.conf").write_text(IRIUN_CONF)
        (self.root / "etc/modprobe.d/alsa-base.conf").write_text("options snd-usb-audio index=-2\n")
        for k in KERNELS:
            (self.root / "lib/modules" / k).mkdir(parents=True)
            (self.root / "lib/modules" / k / "modules.dep").write_text("")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_sh(self, *args: str) -> subprocess.CompletedProcess:
        env = {**os.environ, "HOME": str(self.home), "PHONECAM_SYSROOT": str(self.root),
               "PHONECAM_SKIP_GST_CHECK": "1"}
        return subprocess.run([str(INSTALL_SH), *args], env=env, capture_output=True, text=True, timeout=60)

    @property
    def etc(self) -> Path:
        return self.root / "etc"

    def test_refuses_on_conflicting_config_and_changes_nothing(self):
        before_root, before_home = tree(self.root), tree(self.home)
        res = self.run_sh()
        self.assertEqual(res.returncode, 3, res.stdout + res.stderr)
        self.assertIn("iriunwebcam-options.conf", res.stdout)
        self.assertIn("--disable-conflicting", res.stdout)
        self.assertEqual(tree(self.root), before_root)
        self.assertEqual(tree(self.home), before_home)

    def test_install_rerun_and_uninstall(self):
        res = self.run_sh("--disable-conflicting")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

        # Iriun's file renamed, never deleted; unrelated configs untouched.
        self.assertFalse((self.etc / "modprobe.d/iriunwebcam-options.conf").exists())
        self.assertEqual((self.etc / "modprobe.d/iriunwebcam-options.conf.disabled-by-phonecam").read_text(),
                         IRIUN_CONF)
        self.assertTrue((self.etc / "modprobe.d/alsa-base.conf").exists())
        # System files.
        self.assertIn('card_label="iPhone Camera"', (self.etc / "modprobe.d/phonecam.conf").read_text())
        self.assertIn("exclusive_caps=1", (self.etc / "modprobe.d/phonecam.conf").read_text())
        self.assertIn("v4l2loopback", (self.etc / "modules-load.d/phonecam.conf").read_text())
        self.assertIn("override v4l2loopback * ubuntu/dkms/v4l2loopback",
                      (self.etc / "depmod.d/phonecam.conf").read_text())
        for k in KERNELS:
            self.assertIn(f"sudo depmod -a {k}", res.stdout)
        self.assertIn("systemctl --user enable phonecam.service", res.stdout)
        # User files: a package copy without bytecode, a working command, the unit.
        share = self.home / ".local/share/phonecam/phonecam"
        self.assertTrue((share / "__main__.py").exists())
        self.assertEqual(list(share.rglob("__pycache__")), [])
        unit = (self.home / ".config/systemd/user/phonecam.service").read_text()
        self.assertIn("ExecStart=%h/.local/bin/phonecam run", unit)
        self.assertIn("Restart=always", unit)
        cmd = self.home / ".local/bin/phonecam"
        self.assertTrue(os.access(cmd, os.X_OK))
        ver = subprocess.run([str(cmd), "--version"], capture_output=True, text=True, timeout=30,
                             env={**os.environ, "HOME": str(self.home)}, cwd=self.tmp)
        self.assertEqual(ver.returncode, 0, ver.stderr)
        self.assertRegex(ver.stdout.strip(), r"^\d+\.\d+\.\d+$")

        # Rerun (an update): succeeds, no conflict left, nothing duplicated.
        res = self.run_sh()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("(unchanged)", res.stdout)
        self.assertNotIn("+ sudo", res.stdout)  # an update with unchanged system files needs no sudo
        self.assertEqual(len(list((self.etc / "modprobe.d").glob("*disabled-by-phonecam"))), 1)

        # Uninstall: everything of ours gone, Iriun's file back exactly as it was.
        res = self.run_sh("--uninstall")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual((self.etc / "modprobe.d/iriunwebcam-options.conf").read_text(), IRIUN_CONF)
        self.assertEqual(list((self.etc / "modprobe.d").glob("*disabled-by-phonecam")), [])
        for f in ("modprobe.d/phonecam.conf", "modules-load.d/phonecam.conf", "depmod.d/phonecam.conf"):
            self.assertFalse((self.etc / f).exists(), f)
        self.assertEqual(tree(self.home), {})
        self.assertIn("systemctl --user disable --now phonecam.service", res.stdout)

    def test_dry_run_changes_nothing(self):
        before_root, before_home = tree(self.root), tree(self.home)
        for args in (("--dry-run", "--disable-conflicting"), ("--dry-run", "--uninstall")):
            res = self.run_sh(*args)
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertIn("dry run", res.stdout)
        self.assertEqual(tree(self.root), before_root)
        self.assertEqual(tree(self.home), before_home)

    def test_unknown_option(self):
        self.assertEqual(self.run_sh("--bogus").returncode, 2)

    @unittest.skipUnless(shutil.which("modprobe"), "no modprobe")
    def test_modprobe_reads_our_options(self):
        (self.etc / "modprobe.d/iriunwebcam-options.conf").unlink()
        self.assertEqual(self.run_sh().returncode, 0)
        res = subprocess.run(["modprobe", "-C", str(self.etc / "modprobe.d"), "-c"],
                             capture_output=True, text=True, timeout=30)
        opts = [line for line in res.stdout.splitlines() if line.startswith("options v4l2loopback")]
        self.assertEqual(opts, ['options v4l2loopback devices=1 exclusive_caps=1 card_label="iPhone Camera"'])

    @unittest.skipUnless(shutil.which("depmod") and Path("/etc/depmod.d/ubuntu.conf").exists()
                         and Path(f"/lib/modules/{platform.release()}/ubuntu/dkms/v4l2loopback").exists(),
                         "no Ubuntu kernel copy of v4l2loopback to prefer")
    def test_depmod_prefers_kernel_copy(self):
        (self.etc / "modprobe.d/iriunwebcam-options.conf").unlink()
        self.assertEqual(self.run_sh().returncode, 0)
        conf = self.tmp / "depmod.d"
        conf.mkdir()
        shutil.copy("/etc/depmod.d/ubuntu.conf", conf)  # the stock "search updates ubuntu built-in"
        shutil.copy(self.etc / "depmod.d/phonecam.conf", conf)
        res = subprocess.run(["depmod", "-n", "-C", str(conf), platform.release()],
                             capture_output=True, text=True, timeout=120)
        line = next(x for x in res.stdout.splitlines() if x.split(":")[0].endswith(("v4l2loopback.ko",
                                                                                      "v4l2loopback.ko.zst")))
        self.assertTrue(line.startswith("ubuntu/dkms/v4l2loopback/"), line)


if __name__ == "__main__":
    unittest.main()
