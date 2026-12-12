"""package-helper's apt source handling, in its sysroot test mode (no root, no apt)."""
import os
import pathlib
import subprocess
import tempfile
import unittest

HELPER = pathlib.Path(__file__).resolve().parents[1] / "install/package/usr/lib/iceperch/package-helper"
KEY = "usr/share/keyrings/iceperch-archive-keyring.gpg"
OURS = "etc/apt/sources.list.d/iceperch.sources"


class AptSource(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self._tmp.name)
        self.write("etc/os-release", 'NAME="Ubuntu"\nUBUNTU_CODENAME=noble\n')
        self.write(KEY, "key")

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, rel, text):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def run_helper(self, cmd):
        env = dict(os.environ, ICEPERCH_SYSROOT=str(self.root), ICEPERCH_HOMES="")
        subprocess.run(["sh", str(HELPER), cmd], env=env, check=True, capture_output=True)

    def test_adds_the_team_ppa_for_this_release(self):
        self.run_helper("add-source")
        text = (self.root / OURS).read_text()
        self.assertIn("URIs: https://ppa.launchpadcontent.net/iceperch/ppa/ubuntu", text)
        self.assertIn("Suites: noble", text)
        self.assertIn("Signed-By: /" + KEY, text)
        self.run_helper("remove-source")
        self.assertFalse((self.root / OURS).exists())

    def test_nothing_without_the_key_or_off_ubuntu(self):
        (self.root / KEY).unlink()
        self.run_helper("add-source")
        self.assertFalse((self.root / OURS).exists())
        self.write(KEY, "key")
        self.write("etc/os-release", 'NAME="Fedora Linux"\n')
        self.run_helper("add-source")
        self.assertFalse((self.root / OURS).exists())

    def test_leaves_a_hand_added_ppa_alone(self):
        self.run_helper("add-source")
        hand = "etc/apt/sources.list.d/iceperch-ubuntu-ppa-noble.sources"
        self.write(hand, "Types: deb\nURIs: https://ppa.launchpadcontent.net/iceperch/ppa/ubuntu/\n")
        self.run_helper("add-source")
        self.assertFalse((self.root / OURS).exists())
        self.assertTrue((self.root / hand).exists())

    def test_a_commented_out_entry_does_not_count(self):
        self.write("etc/apt/sources.list.d/old.list",
                   "# deb https://ppa.launchpadcontent.net/iceperch/ppa/ubuntu noble main\n")
        self.run_helper("add-source")
        self.assertTrue((self.root / OURS).exists())


if __name__ == "__main__":
    unittest.main()
