"""Test helpers: fakephone subprocess, GLib loop thread, output frame recorder."""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import zlib
from dataclasses import dataclass

import gi

gi.require_version("Gst", "1.0")
from gi.repository import GLib, Gst  # noqa: E402

Gst.init(None)

LINUX_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAKEPHONE = os.path.join(LINUX_DIR, "tools", "fakephone")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class FakePhoneProcess:
    """tools/fakephone as a subprocess. Its log goes to a temp file, shown on failure."""

    def __init__(self, port: int, *args: str) -> None:
        self.port = port
        # Tests that are not about pairing get a phone already paired with the test laptop
        # (ICEPERCH_CONFIG_DIR, see tests/__init__.py), as a user who paired once has.
        if "--state" not in args and "--proto1" not in args and "--unpaired" not in args:
            args = (*args, "--paired-with", os.environ["ICEPERCH_CONFIG_DIR"])
        args = tuple(a for a in args if a != "--unpaired")
        self.log = tempfile.NamedTemporaryFile(prefix="fakephone-", suffix=".log", delete=False)
        self.proc = subprocess.Popen(
            [sys.executable, FAKEPHONE, "--listen", f"127.0.0.1:{port}", *args],
            stdout=subprocess.PIPE, stderr=self.log, text=True,
        )
        line = self.proc.stdout.readline()
        if not line.startswith("READY"):
            self.kill()
            raise RuntimeError(f"fakephone did not start: {line!r}; log {self.log.name}")
        self.ready_at = time.monotonic()

    def signal(self, sig: int) -> None:
        self.proc.send_signal(sig)

    def kill(self) -> float:
        """SIGKILL: the closest thing to yanking the cable. Returns the monotonic time of the kill."""
        t = time.monotonic()
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGKILL)
        self.proc.wait(5)
        # Close our ends, or a long run leaks two fds per phone and hits the 1024 limit.
        self.proc.stdout.close()
        self.log.close()
        return t

    def log_text(self) -> str:
        with open(self.log.name) as f:
            return f.read()


class LoopThread:
    """Runs the default GLib main loop in a background thread (the service's 'main thread')."""

    def __init__(self) -> None:
        self.loop = GLib.MainLoop()
        self.thread = threading.Thread(target=self.loop.run, daemon=True, name="glib")
        self.thread.start()
        while not self.loop.is_running():
            time.sleep(0.01)

    def stop(self) -> None:
        self.loop.quit()
        self.thread.join(5)


@dataclass
class Frame:
    t: float      # monotonic time the frame left the pipeline
    crc: int
    caps: str


class FrameRecorder:
    """on_frame callback for OutputPipeline(sink='app'): records time, CRC and caps of every frame."""

    def __init__(self) -> None:
        self.frames: list[Frame] = []
        self.lock = threading.Lock()
        self.placeholder_crc: int | None = None

    def __call__(self, sample: Gst.Sample) -> None:
        buf = sample.get_buffer()
        ok, info = buf.map(Gst.MapFlags.READ)
        if not ok:
            return
        try:
            crc = zlib.crc32(info.data)
        finally:
            buf.unmap(info)
        with self.lock:
            self.frames.append(Frame(time.monotonic(), crc, sample.get_caps().to_string()))

    def snapshot(self) -> list[Frame]:
        with self.lock:
            return list(self.frames)

    def learn_placeholder(self) -> int:
        """Call while no phone has ever connected: every frame is the placeholder."""
        frames = self.snapshot()[-10:]
        crcs = {f.crc for f in frames}
        assert len(crcs) == 1, f"placeholder frames differ: {crcs}"
        self.placeholder_crc = crcs.pop()
        return self.placeholder_crc

    def is_placeholder(self, f: Frame) -> bool:
        return f.crc == self.placeholder_crc

    def describe(self, t0: float, t1: float, origin: float) -> str:
        """Runs of identical frames between t0 and t1, timed from origin: for failure messages."""
        runs: list[list] = []
        for f in self.between(t0, t1):
            tag = "placeholder" if self.is_placeholder(f) else f"{f.crc:08x}"
            if runs and runs[-1][1] == tag:
                runs[-1][2] += 1
            else:
                runs.append([f.t - origin, tag, 1])
        return "; ".join(f"{t:+.3f}s {tag} x{n}" for t, tag, n in runs)

    def between(self, t0: float, t1: float) -> list[Frame]:
        return [f for f in self.snapshot() if t0 <= f.t < t1]

    def wait_for(self, pred, timeout: float, after: float | None = None) -> Frame | None:
        """First frame (at or after `after`) satisfying pred, waiting up to `timeout` seconds."""
        deadline = time.monotonic() + timeout
        start = after if after is not None else time.monotonic()
        while time.monotonic() < deadline:
            for f in self.between(start, float("inf")):
                if pred(f):
                    return f
            time.sleep(0.02)
        return None

    def wait_live(self, timeout: float, after: float | None = None) -> Frame | None:
        """First frame that is neither the placeholder nor a repeat of the frame before it."""
        def pred(f: Frame) -> bool:
            frames = self.snapshot()
            i = frames.index(f)
            return not self.is_placeholder(f) and i > 0 and frames[i - 1].crc != f.crc
        return self.wait_for(pred, timeout, after)

    def max_gap(self, t0: float = 0.0, t1: float = float("inf")) -> float:
        ts = [f.t for f in self.between(t0, t1)]
        return max((b - a for a, b in zip(ts, ts[1:])), default=0.0)

    def caps_seen(self) -> set[str]:
        return {f.caps for f in self.snapshot()}
