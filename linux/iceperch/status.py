"""`iceperch status`: the service publishes a JSON snapshot on a Unix socket; the CLI prints it.

Wire format: connect to the socket, read one JSON object terminated by a newline; the service then closes
the connection. The snapshot is rebuilt once a second on the main loop (rates over the last few seconds),
so serving it never touches pipeline state from another thread.
"""

from __future__ import annotations

import collections
import json
import logging
import os
import resource
import socket
import stat
import threading
import time
from typing import Callable

log = logging.getLogger("iceperch.status")

RATE_WINDOW_S = 5.0
SOCKET_NAME = "iceperch.sock"
FD_TARGET = 65536     # soft RLIMIT_NOFILE the service asks for (see raise_fd_limit)
FD_WARN_FRACTION = 0.8


def raise_fd_limit(target: int = FD_TARGET) -> tuple[int, int]:
    """Raise the soft open-file limit towards `target` (never above the hard limit). Returns (soft, hard).

    GStreamer 1.24's vah264dec leaks one dmabuf fd per phone connection. The usual soft limit of 1024 would
    run out after a few hundred connections; 65536 lasts for tens of thousands.
    """
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    want = target if hard == resource.RLIM_INFINITY else min(target, hard)
    if soft != resource.RLIM_INFINITY and soft < want:
        resource.setrlimit(resource.RLIMIT_NOFILE, (want, hard))
        soft = want
    return soft, hard


def open_fd_count() -> int | None:
    try:
        return len(os.listdir("/proc/self/fd"))
    except OSError:
        return None


def default_socket_path() -> str:
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime and os.path.isdir(runtime):
        return os.path.join(runtime, SOCKET_NAME)
    return f"/tmp/iceperch-{os.getuid()}.sock"


class AlreadyRunning(RuntimeError):
    pass


class RateMeter:
    """Per-second rates of monotonically increasing counters, over the last RATE_WINDOW_S seconds."""

    def __init__(self, window_s: float = RATE_WINDOW_S) -> None:
        self.window_s = window_s
        self.samples: collections.deque[tuple[float, dict[str, int]]] = collections.deque()

    def add(self, counters: dict[str, int], now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        self.samples.append((now, dict(counters)))
        while len(self.samples) > 2 and now - self.samples[1][0] >= self.window_s:
            self.samples.popleft()

    def rate(self, key: str) -> float | None:
        if len(self.samples) < 2:
            return None
        (t0, c0), (t1, c1) = self.samples[0], self.samples[-1]
        if t1 <= t0 or key not in c0 or key not in c1:
            return None
        return max(0, c1[key] - c0[key]) / (t1 - t0)


class StatusServer(threading.Thread):
    """Serves the latest snapshot to anyone who connects to the socket (owner only, mode 0600). After it, a
    client may send one command line; the only one is "pair" (`iceperch pair`: allow pairing, as the
    notification's Pair button does). Anything else is ignored."""

    def __init__(self, path: str, initial: dict, on_command: Callable[[str], None] | None = None) -> None:
        super().__init__(daemon=True, name="status")
        self.path = path
        self.on_command = on_command
        self._payload = (json.dumps(initial) + "\n").encode()
        self._stopping = threading.Event()
        self._sock = self._bind()

    def _bind(self) -> socket.socket:
        if os.path.exists(self.path):
            if not stat.S_ISSOCK(os.lstat(self.path).st_mode):
                raise RuntimeError(f"{self.path} exists and is not a socket")
            try:
                read_status(self.path, timeout=1.0)
            except (OSError, ValueError):
                os.unlink(self.path)  # stale: left by a service that died
            else:
                raise AlreadyRunning(f"another Iceperch is already running (it answers on {self.path})")
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old_umask = os.umask(0o177)
        try:
            sock.bind(self.path)
        finally:
            os.umask(old_umask)
        sock.listen(8)
        sock.settimeout(0.5)
        return sock

    def publish(self, snapshot: dict) -> None:
        self._payload = (json.dumps(snapshot) + "\n").encode()

    def run(self) -> None:
        failing = False
        while not self._stopping.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError as e:
                if self._stopping.is_set():
                    break
                # e.g. EMFILE: keep serving once it clears. Exiting here left the socket bound with
                # nobody accepting, so `iceperch status` timed out (2026-12-08).
                if not failing:
                    log.warning("status socket accept failed: %s (will keep retrying)", e)
                    failing = True
                self._stopping.wait(0.5)
                continue
            failing = False
            with conn:
                try:
                    conn.settimeout(1.0)
                    conn.sendall(self._payload)
                    conn.settimeout(0.2)  # `iceperch status` just closes: recv returns at once
                    command = conn.recv(16)
                except OSError:
                    continue
                if command.strip() == b"pair" and self.on_command is not None:
                    self.on_command("pair")

    def stop(self) -> None:
        self._stopping.set()
        try:
            self._sock.close()
        finally:
            try:
                os.unlink(self.path)
            except FileNotFoundError:
                pass


def read_status(path: str, timeout: float = 3.0, command: str | None = None) -> dict:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        s.connect(path)
        if command:
            s.sendall(command.encode() + b"\n")
        data = b""
        while not data.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            data += chunk
    return json.loads(data)


def loopback_module_version() -> str | None:
    try:
        with open("/sys/module/v4l2loopback/version") as f:
            return f.read().strip() or None
    except OSError:
        return None


def standby_snapshot(*, version: str, started_at: float, reason: str) -> dict:
    """The service is running but does not hold the camera (another user's session is active)."""
    proc = {"open_fds": open_fd_count()}
    return {"version": version, "pid": os.getpid(), "uptime_s": round(time.monotonic() - started_at, 1),
            "standby": reason, "process": proc}


def build_snapshot(*, version: str, started_at: float, output, receiver, meter: RateMeter,
                   target: str, label: str | None, viewers: list[str] | None = None,
                   notifications: Callable[[], str] | None = None) -> dict:
    """Everything `iceperch status` shows. Called on the main loop."""
    s = receiver.stats
    now = time.monotonic()
    out = output.snapshot()
    meter.add({"received": s.frames, "bytes": s.bytes, "decoded": out["decoded_frames"],
               "output": out["output_frames"]}, now)

    def r(key: str, scale: float = 1.0) -> float | None:
        v = meter.rate(key)
        return None if v is None else round(v * scale, 2)

    return {
        "version": version,
        "pid": os.getpid(),
        "uptime_s": round(now - started_at, 1),
        "process": {
            "open_fds": open_fd_count(),
            "fd_limit": resource.getrlimit(resource.RLIMIT_NOFILE)[0],
        },
        "camera": {
            "device": out["device"],
            "label": label,
            "mode": out["mode"],
            "decoder": out["decoder"],
            "decoder_reason": out.get("decoder_reason"),
            "convert": out.get("convert"),
            "colorimetry": getattr(output, "colorimetry", None),
            "output_fps": r("output"),
            "module_version": loopback_module_version(),
            "viewers": viewers or [],
            "values_matrix": out.get("values_matrix"),
        },
        "phone": {
            "state": s.state,
            "target": target,
            "connected_s": None if s.connected_at is None else round(now - s.connected_at, 1),
            "connects": s.connects,
            "info": s.phone,
            "matrix": s.matrix,
            "paused": s.paused,
            "pauses": s.pauses,
            "resume_ms": None if s.resume_ms is None else round(s.resume_ms),
            "rtt_ms": None if s.rtt_ms is None else round(s.rtt_ms, 2),
            "last_error": s.last_error,
            "waiting_reason": s.waiting_reason,
            "pair_code": getattr(s, "pair_code", None),
            "wants_pairing": bool(getattr(s, "wants_pairing", None)),
            # Only asked while a phone waits for pairing: can the user see the notification's Pair button?
            "notifications": (notifications() if notifications and getattr(s, "wants_pairing", None)
                              else None),
        },
        "stream": {
            "mbps": r("bytes", 8 / 1e6) if s.state == "connected" else None,
            "fps_received": r("received") if s.state == "connected" else None,
            "fps_decoded": r("decoded") if s.state == "connected" else None,
            "frames": s.frames,
            "keyframes": s.keyframes,
            "dropped_waiting_for_keyframe": s.gated_frames,
        },
    }


def _fmt_duration(seconds: float | None) -> str:
    if seconds is None:
        return "-"
    seconds = int(seconds)
    d, rem = divmod(seconds, 86400)
    h, rem = divmod(rem, 3600)
    m, s = divmod(rem, 60)
    if d:
        return f"{d}d {h}h"
    if h:
        return f"{h}h {m}m"
    if m:
        return f"{m}m {s}s"
    return f"{s}s"


def _num(v: float | None, fmt: str = "{:.1f}", unit: str = "") -> str:
    return "-" if v is None else fmt.format(v) + unit


def _spaced(code: str) -> str:
    """"482193" -> "482 193" (as pairing.spaced; status stays free of the crypto import)."""
    return f"{code[:3]} {code[3:]}" if len(code) == 6 else code


def format_status(st: dict) -> str:
    if st.get("standby"):
        return (f"Iceperch {st['version']}, running {_fmt_duration(st['uptime_s'])} (pid {st['pid']})\n"
                f"  standing by: {st['standby']}.\n"
                "  This user's service takes the camera and the phone when its session is the active one.")
    cam, ph, sm = st["camera"], st["phone"], st["stream"]
    mode = {"live": "live video", "held": "holding the last frame", "placeholder": "placeholder"}.get(
        cam["mode"], cam["mode"])
    decoder = {"vah264dec": "vah264dec (VA-API, GPU)", "nvh264dec": "nvh264dec (NVIDIA, GPU)",
               "avdec_h264": "avdec_h264 (software)"}.get(cam["decoder"], cam["decoder"])
    lines = [
        f"Iceperch {st['version']}, running {_fmt_duration(st['uptime_s'])} (pid {st['pid']})",
        f"  camera   {cam['label'] or '?'} ({cam['device'] or 'no device'}): {mode}, "
        f"{_num(cam['output_fps'])} fps out",
    ]
    if ph["state"] == "connected":
        info = ph["info"] or {}
        what = ", ".join(x for x in (
            info.get("device"), f"{info['camera']} camera" if info.get("camera") else None,
            f"{info.get('width')}x{info.get('height')}@{info.get('fps')}" if info.get("width") else None) if x)
        lines.append(f"  phone    connected {_fmt_duration(ph['connected_s'])}: {what or '?'}")
        if ph.get("paused"):
            lines.append("  stream   paused: no app is using the camera (resumes when one opens it)")
        else:
            lines.append(f"  stream   {_num(sm['mbps'])} Mbps, {_num(sm['fps_received'])} fps received, "
                         f"{_num(sm['fps_decoded'])} decoded, round trip {_num(ph['rtt_ms'], unit=' ms')}")
    elif ph["state"] == "pairing" and ph.get("pair_code"):
        lines.append(f"  phone    pairing: the iPhone asks whether to pair with this computer. Tap Pair on it "
                     f"only if it shows code {_spaced(ph['pair_code'])}")
    elif ph.get("wants_pairing"):
        lines.append("  phone    an iPhone wants to pair with this computer")
        lines.append({
            "off": "           desktop notifications are switched off, so there is no notification: run "
                   "`iceperch pair` (or turn notifications on and plug the iPhone in again)",
            "none": "           no desktop notifications here: run `iceperch pair`",
            "no-buttons": "           this desktop's notifications have no buttons: run `iceperch pair`",
        }.get(ph.get("notifications") or "", "           click Pair in the notification, or run `iceperch pair`"))
    else:
        why = ph.get("waiting_reason") or (f"last connection ended: {ph['last_error']}" if ph["last_error"]
                                           else "connecting")
        lines.append(f"  phone    not connected via {ph['target']}: {why}")
    convert = {"vapostproc": "colour on the GPU", "cuda": "colour on the GPU (CUDA)",
               "cpu": "colour on the CPU"}.get(cam.get("convert") or "", "")
    asked = {"bt601": "BT.601 asked of the phone", "bt709": "BT.709 asked of the phone"}.get(ph.get("matrix") or "", "")
    lines.append(f"  decoder  {decoder}" + "".join(f", {x}" for x in (convert, asked) if x))
    if cam.get("decoder_reason"):
        lines.append(f"           why: {cam['decoder_reason']}")
    used_by = ", ".join(cam.get("viewers") or [])
    resume = ph.get("resume_ms")
    values = {"bt601": "BT.601", "bt709": "BT.709"}.get(cam.get("values_matrix") or "", "")
    lines.append(f"  viewers  {used_by or 'none'}" + (f" (colour converted to {values})" if values else "")
                 + (f"; last resume: video {resume} ms after the camera was opened" if resume is not None else ""))
    lines.append(f"  drops    {sm['dropped_waiting_for_keyframe']} frames waiting for a keyframe; "
                 f"{ph['connects']} connection{'s' if ph['connects'] != 1 else ''} since start")
    proc = st.get("process") or {}
    fds, limit = proc.get("open_fds"), proc.get("fd_limit")
    if fds is not None:
        near = ""
        if limit and limit > 0 and fds >= FD_WARN_FRACTION * limit:
            near = " (near the limit: restart with systemctl --user restart iceperch, and report it)"
        lines.append(f"  process  {fds} open files" + (f" of {limit}" if limit and limit > 0 else "") + near)
    mv = cam["module_version"]
    old = ""
    if mv is None or tuple(int(x) for x in mv.split(".")[:2] if x.isdigit()) < (0, 13):
        old = " (older than 0.13: another camera app closing can end this camera's video; run install.sh)"
    lines.append(f"  module   v4l2loopback {mv or 'unknown'}{old}")
    return "\n".join(lines)


def format_stats_line(st: dict) -> str:
    """The periodic `--stats` log line. Stream figures only while a phone is connected."""
    cam, ph, sm = st["camera"], st["phone"], st["stream"]
    parts = [f"mode={cam['mode']}", f"link={ph['state']}"]
    if ph.get("paused"):
        parts.append("paused")
    if ph["state"] == "connected":
        parts += [f"in={_num(sm['fps_received'])}fps", f"decoded={_num(sm['fps_decoded'])}fps"]
    parts.append(f"out={_num(cam['output_fps'])}fps")
    if ph["state"] == "connected":
        parts += [f"{_num(sm['mbps'])}Mbps", f"rtt={_num(ph['rtt_ms'])}ms"]
    parts.append(f"gated={sm['dropped_waiting_for_keyframe']}")
    return " ".join(parts)
