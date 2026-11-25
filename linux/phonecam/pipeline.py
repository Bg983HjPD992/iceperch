"""The always-open virtual camera: one long-lived GStreamer pipeline.

    placeholder: videotestsrc(1 frame) → textoverlay → videoconvert → imagefreeze(is-live) ─┐
    live branch: [appsrc → h264parse → decoder → queue → videoconvertscale → YUY2 1080p] ──┤ compositor(force-live)
    (one bin per phone connection, added and removed while PLAYING)                         └→ YUY2 1920x1080 30/1 → v4l2sink

The compositor is clocked by the pipeline, so the sink gets exactly 30 fps whatever the phone does.
A compositor pad with no new data repeats its last frame: that is the "hold last frame". After the hold,
the branch's pad is released and the placeholder underneath shows again. The sink, placeholder and
compositor never change state, caps or get flushed. See linux/PLAN.md for the reasoning.

Threading: every topology change runs on the GLib main loop thread. LiveBranch.push() may be called
from any thread.
"""

from __future__ import annotations

import glob
import itertools
import logging
import os
import threading
import time
from typing import Callable

import gi

gi.require_version("Gst", "1.0")
from gi.repository import GLib, Gst  # noqa: E402

log = logging.getLogger("phonecam.pipeline")

WIDTH, HEIGHT, FPS = 1920, 1080, 30
# Colorimetry and chroma siting are pinned too, on every input as well as the output. Otherwise the
# compositor adopts them from whichever input it sees, and the sink gets new caps when the phone comes
# and goes. That is a runtime renegotiation, which the product rules forbid.
# The *label* is whatever the device accepts: v4l2loopback 0.12 only offers 2:4:7:1 (its default sRGB
# colorspace, nominally a BT.601 matrix).
# The *values* are BT.601 limited range. Measured 2026-11-25 with known Y'CbCr patches: browsers ignore the
# label; Firefox (the meeting browser) displays this camera as BT.601, Chrome as BT.709. We favour Firefox.
# The phone sends standard BT.709 HD; the branch converts it to BT.601 (on the GPU for VA) and the result is
# then only relabelled to the device's colorimetry, never converted again.
DEFAULT_COLORIMETRY = "2:4:7:1"
VALUES_COLORIMETRY = "bt601"
OUT_CAPS_BASE = f"video/x-raw,format=YUY2,width={WIDTH},height={HEIGHT},framerate={FPS}/1,pixel-aspect-ratio=1/1"


def color_fields(colorimetry: str) -> str:
    return f"colorimetry={colorimetry},chroma-site=mpeg2"


def out_caps(colorimetry: str = DEFAULT_COLORIMETRY) -> str:
    return f"{OUT_CAPS_BASE},interlace-mode=progressive,{color_fields(colorimetry)}"


def branch_caps(colorimetry: str = DEFAULT_COLORIMETRY) -> str:
    return (f"video/x-raw,format=YUY2,width={WIDTH},height={HEIGHT},pixel-aspect-ratio=1/1,"
            f"interlace-mode=progressive,{color_fields(colorimetry)}")


def device_colorimetry(device_caps: Gst.Caps) -> str:
    """The colorimetry a v4l2 device will take for our output format; raises if it takes none."""
    usable = device_caps.intersect(Gst.Caps.from_string(f"{OUT_CAPS_BASE},interlace-mode=progressive"))
    if usable.is_empty():
        raise RuntimeError(f"device cannot take {OUT_CAPS_BASE}; it offers {device_caps.to_string()}")
    # Label the device with what the pixels really are when it lets us (v4l2loopback >= 0.13 does;
    # 0.12 only offers 2:4:7:1), so readers that honour the label decode correctly.
    if usable.can_intersect(Gst.Caps.from_string(f"video/x-raw,colorimetry={VALUES_COLORIMETRY}")):
        return VALUES_COLORIMETRY
    return usable.fixate().get_structure(0).get_string("colorimetry") or DEFAULT_COLORIMETRY
H264_CAPS = "video/x-h264,stream-format=byte-stream,alignment=au"
FRAME_NS = Gst.SECOND // FPS

HOLD_S = 2.0               # SPEC: hold the last live frame 2 s, then placeholder
NO_OUTPUT_TIMEOUT_S = 5.0  # data arriving but nothing decoded for this long -> decoder failure
LIVE_RECENT_S = 0.25       # a frame newer than this counts as "live" (vs "held") in status

PLACEHOLDER_TEXT = "iPhone not connected"
PLACEHOLDER_ARGB = 0xFF2B2B2B  # dark grey
CAMERA_LABEL = "iPhone Camera"

DECODERS = ("vah264dec", "avdec_h264")


def find_loopback_device(label: str = CAMERA_LABEL) -> str | None:
    """The /dev/videoN whose v4l2 card name is `label` (v4l2loopback's card_label)."""
    for name_file in sorted(glob.glob("/sys/class/video4linux/video*/name")):
        try:
            with open(name_file) as f:
                if f.read().strip() == label:
                    return "/dev/" + os.path.basename(os.path.dirname(name_file))
        except OSError:
            continue
    return None


def list_loopback_devices() -> list[tuple[str, str]]:
    """(device, card label) for every v4l2loopback node. Loopback nodes have a `max_openers` sysfs file."""
    found = []
    for d in sorted(glob.glob("/sys/class/video4linux/video*")):
        if os.path.exists(os.path.join(d, "max_openers")):
            try:
                with open(os.path.join(d, "name")) as f:
                    found.append(("/dev/" + os.path.basename(d), f.read().strip()))
            except OSError:
                continue
    return found


def available_decoders() -> list[str]:
    return [d for d in DECODERS if Gst.ElementFactory.find(d) is not None]


class LiveBranch:
    """Decode chain for one phone connection, living in its own bin on a compositor request pad."""

    def __init__(self, output: "OutputPipeline", index: int, decoder: str, info: dict) -> None:
        self.output = output
        self.index = index
        self.decoder_name = decoder
        self.info = info
        self.created_at = time.monotonic()
        self.first_push_at: float | None = None
        self.first_frame_at: float | None = None  # first decoded frame left the branch
        self.on_screen_at: float | None = None    # compositor took its first frame: it is what viewers see
        self.last_frame_at: float | None = None
        self.mixpad: Gst.Pad | None = None
        self.frames_in = 0
        self.frames_out = 0
        self.closed = False   # the connection feeding this branch has ended
        self.removed = False  # the branch has been taken out of the pipeline
        self.retire_reason = ""

        self.bin = Gst.Bin.new(f"live{index}")
        self.appsrc = _make("appsrc", "src")
        self.appsrc.set_property("caps", Gst.Caps.from_string(H264_CAPS))
        self.appsrc.set_property("format", Gst.Format.TIME)
        self.appsrc.set_property("is-live", True)
        self.appsrc.set_property("do-timestamp", True)
        self.appsrc.set_property("block", False)
        self.appsrc.set_property("max-bytes", 8 * 1024 * 1024)
        Gst.util_set_object_arg(self.appsrc, "leaky-type", "downstream")  # never block the receiver

        parse = _make("h264parse", "parse")
        self.decoder = _make(decoder, "dec")
        if decoder == "avdec_h264":
            # Frame threading adds a frame of latency per thread; slice threading adds none.
            Gst.util_set_object_arg(self.decoder, "thread-type", "slice")
        queue = _make("queue", "q")
        queue.set_property("max-size-buffers", 2)
        queue.set_property("max-size-bytes", 0)
        queue.set_property("max-size-time", 0)
        if decoder == "vah264dec" and Gst.ElementFactory.find("vapostproc") is not None:
            # GPU scale + NV12->YUY2 + 709->601 matrix + download: ~14% of a core at 1080p30.
            convert = _make("vapostproc", "convert")
        else:
            convert = _make("videoconvertscale", "convert")  # 709 stream -> 601: ~70% of a core at 1080p30
            convert.set_property("n-threads", 4)
        values = _make("capsfilter", "values")  # what the pixels are: BT.601 (see VALUES_COLORIMETRY)
        values.set_property("caps", Gst.Caps.from_string(branch_caps(VALUES_COLORIMETRY)))
        relabel = _make("capssetter", "relabel")  # what the device calls them; pixels untouched
        relabel.set_property("caps", Gst.Caps.from_string(f"video/x-raw,colorimetry={output.colorimetry}"))
        relabel.set_property("join", True)
        relabel.set_property("replace", False)
        caps = _make("capsfilter", "caps")
        caps.set_property("caps", Gst.Caps.from_string(branch_caps(output.colorimetry)))

        chain = [self.appsrc, parse, self.decoder, queue, convert, values, relabel, caps]
        for el in chain:
            self.bin.add(el)
        for a, b in itertools.pairwise(chain):
            if not a.link(b):
                raise RuntimeError(f"cannot link {a.get_name()} -> {b.get_name()}")
        out = caps.get_static_pad("src")
        self.bin.add_pad(Gst.GhostPad.new("src", out))
        out.add_probe(Gst.PadProbeType.BUFFER, self._on_output)

    def push(self, access_unit: bytes | memoryview, keyframe: bool) -> bool:
        """Queue one Annex B access unit for decoding. False once the branch is gone: reconnect."""
        if self.removed:
            return False
        buf = Gst.Buffer.new_wrapped(bytes(access_unit))
        if not keyframe:
            buf.set_flags(Gst.BufferFlags.DELTA_UNIT)
        if self.first_push_at is None:
            self.first_push_at = time.monotonic()
        self.frames_in += 1
        ret = self.appsrc.emit("push-buffer", buf)
        return ret == Gst.FlowReturn.OK and not self.removed

    def close(self) -> None:
        """The connection ended. The pipeline keeps showing the last frame for HOLD_S, then retires us."""
        self.closed = True

    def _on_output(self, pad: Gst.Pad, info: Gst.PadProbeInfo) -> Gst.PadProbeReturn:
        # Restamp to "now" so the compositor shows the newest decoded frame on its next tick,
        # whatever timing the phone and decoder produced.
        buf = info.get_buffer()
        now_rt = self.output.running_time()
        if now_rt is not None:
            buf.pts = now_rt
            buf.dts = Gst.CLOCK_TIME_NONE
            buf.duration = FRAME_NS
        now = time.monotonic()
        self.last_frame_at = now
        self.frames_out += 1
        self.output.decoded_frames += 1
        if self.first_frame_at is None:
            self.first_frame_at = now
        return Gst.PadProbeReturn.OK

    def _on_consumed(self, mixpad: Gst.Pad, buf: Gst.Buffer) -> None:
        # Streaming thread. Fires when the compositor takes our buffer as this pad's current frame.
        # Only from here on does our pad cover older branches, so only now may they be removed;
        # retiring them at first *decode* left one tick with nothing over the placeholder.
        if self.on_screen_at is None:
            self.on_screen_at = time.monotonic()
            GLib.idle_add(self.output._on_branch_on_screen, self)

    def contains(self, obj: Gst.Object | None) -> bool:
        while obj is not None:
            if obj is self.bin:
                return True
            obj = obj.get_parent()
        return False


class OutputPipeline:
    """Owns the virtual camera from start to stop. See module docstring."""

    def __init__(
        self,
        sink: str = "v4l2",
        device: str | None = None,
        decoder: str | None = None,
        on_frame: Callable[[Gst.Sample], None] | None = None,
        on_fatal: Callable[[str], None] | None = None,
    ) -> None:
        decoders = available_decoders()
        if decoder is None:
            if not decoders:
                raise RuntimeError("no H.264 decoder: install gstreamer1.0-libav or the VA plugin")
            decoder = decoders[0]
        elif decoder not in decoders:
            raise RuntimeError(f"decoder {decoder} not available (have: {', '.join(decoders) or 'none'})")
        self.decoder = decoder
        self.on_fatal = on_fatal
        self.on_frame = on_frame
        self.branches: list[LiveBranch] = []
        self._next_index = 1
        self._clock: Gst.Clock | None = None
        self._base_time = 0
        self._tick_id = 0
        self.output_frames = 0
        self.decoded_frames = 0  # all branches, ever (for rates)
        self.colorimetry = DEFAULT_COLORIMETRY

        if sink == "v4l2":
            if not device:
                raise ValueError("v4l2 sink needs a device")
            sink_desc = f"v4l2sink name=sink device={device} sync=false"
        elif sink == "app":
            sink_desc = "appsink name=sink emit-signals=true sync=false max-buffers=2 drop=true"
        elif sink == "fake":
            sink_desc = "fakesink name=sink sync=false"
        else:
            raise ValueError(f"unknown sink {sink}")
        self.sink_kind = sink
        self.device = device

        self.pipeline = Gst.parse_launch(
            # Output: compositor clocked by the pipeline (force-live), fixed caps, small leaky queue.
            f"compositor name=mix force-live=true ignore-inactive-pads=true background=black latency=0 start-time-selection=first "
            f"! capsfilter name=outcaps caps=\"{out_caps()}\" "
            f"! queue name=outq max-size-buffers=2 max-size-bytes=0 max-size-time=0 leaky=downstream "
            f"! {sink_desc} "
            # Placeholder: render one frame once, then repeat it as a live stream (near-zero CPU).
            f"videotestsrc num-buffers=1 pattern=solid-color foreground-color={PLACEHOLDER_ARGB} "
            f"! video/x-raw,format=I420,width={WIDTH},height={HEIGHT},framerate={FPS}/1 "
            f"! textoverlay text=\"{PLACEHOLDER_TEXT}\" font-desc=\"Sans 40\" valignment=center "
            f"halignment=center shaded-background=false "
            f"! videoconvert ! capsfilter name=phcaps caps=\"{branch_caps()}\" "
            f"! imagefreeze is-live=true ! video/x-raw,framerate={FPS}/1 ! mix.sink_0"
        )
        self.mix = self.pipeline.get_by_name("mix")
        self.mix.get_static_pad("sink_0").set_property("zorder", 0)
        # Never let anything upstream allocate from the sink's buffer pool. v4l2sink offers the loopback's
        # own mmap buffers, and v4l2loopback has only max_buffers (default 2) of them. When the compositor
        # drew its frames from that pool, it ran dry depending on timing and device state: the pipeline
        # deadlocked (live branch decoded 0 frames, stop() hung). Answering the allocation query here
        # with no pool makes the compositor use its own memory; v4l2sink copies each frame in (~4 MB).
        # (io-mode=rw would avoid the pool too, but then v4l2loopback 0.12 never offers capture to readers.)
        self.pipeline.get_by_name("outcaps").get_static_pad("src").add_probe(
            Gst.PadProbeType.QUERY_DOWNSTREAM, _no_downstream_pool)
        self.sink = self.pipeline.get_by_name("sink")
        self.sink.get_static_pad("sink").add_probe(Gst.PadProbeType.BUFFER, self._count_output)
        if sink == "app" and on_frame is not None:
            self.sink.connect("new-sample", self._on_app_sample)

        bus = self.pipeline.get_bus()
        bus.add_signal_watch()
        bus.connect("message", self._on_bus_message)

    # -- lifecycle --------------------------------------------------------
    def start(self) -> None:
        if self.sink_kind == "v4l2":
            # v4l2sink builds its format list and probed caps lazily, without a lock, on the first caps
            # query. At startup the compositor thread's negotiation and the main thread's latency query
            # used to race there and segfault (libgstvideo4linux2, GStreamer 1.24.2). So open the device
            # (READY) and fill those caches here, before any streaming thread exists.
            if self.pipeline.set_state(Gst.State.READY) == Gst.StateChangeReturn.FAILURE:
                raise RuntimeError(f"cannot open {self.device} for writing")
            device_caps = self.sink.get_static_pad("sink").query_caps(None)
            try:
                self.colorimetry = device_colorimetry(device_caps)
            except RuntimeError as e:
                self.pipeline.set_state(Gst.State.NULL)
                raise RuntimeError(f"{self.device}: {e}") from None
            self.pipeline.get_by_name("outcaps").set_property("caps", Gst.Caps.from_string(out_caps(self.colorimetry)))
            self.pipeline.get_by_name("phcaps").set_property("caps", Gst.Caps.from_string(branch_caps(self.colorimetry)))
        self._pin_timeline_to_monotonic_clock()
        ret = self.pipeline.set_state(Gst.State.PLAYING)
        if ret == Gst.StateChangeReturn.FAILURE:
            raise RuntimeError(f"output pipeline failed to start ({self.sink_kind} {self.device or ''})")
        self._tick_id = GLib.timeout_add(100, self._tick)
        log.info("virtual camera up: %s %s, %s colorimetry %s, decoder %s", self.sink_kind, self.device or "",
                 out_caps(self.colorimetry).split(",colorimetry")[0], self.colorimetry, self.decoder)

    def stop(self) -> None:
        if self._tick_id:
            GLib.source_remove(self._tick_id)
            self._tick_id = 0
        for b in list(self.branches):
            self._retire(b, "shutdown")
        self.pipeline.set_state(Gst.State.NULL)
        self.pipeline.get_bus().remove_signal_watch()

    def _pin_timeline_to_monotonic_clock(self) -> None:
        """Make running time equal CLOCK_MONOTONIC, so every frame's timestamp is a real webcam's.

        v4l2loopback 0.13+ hands the writer's timestamps to readers. With GStreamer's usual base time,
        running time counts from service start, which is not a clock readers know: Firefox showed ~15 s of
        video, then silently dropped every frame once the camera had been up for a while (Chrome ignores
        the timestamps). The pipeline clock is the monotonic system clock, so with base time 0 running
        time *is* CLOCK_MONOTONIC. (Rewriting timestamps at the sink instead is unsafe: frames there are
        shared upstream, and restamping the placeholder's frame in place stopped the output.)
        The compositor starts from its first input (start-time-selection=first), not from running time 0.
        """
        clock = Gst.SystemClock.obtain()
        if clock.get_property("clock-type") != Gst.ClockType.MONOTONIC:
            raise RuntimeError("GStreamer system clock is not CLOCK_MONOTONIC")
        self.pipeline.use_clock(clock)
        self.pipeline.set_start_time(Gst.CLOCK_TIME_NONE)  # never re-derive base time on state changes
        self.pipeline.set_base_time(0)

    def running_time(self) -> int | None:
        if self._clock is None:
            self._clock = self.pipeline.get_clock()
            self._base_time = self.pipeline.get_base_time()
            if self._clock is None:
                return None
        return self._clock.get_time() - self._base_time

    # -- branches ---------------------------------------------------------
    def open_branch(self, info: dict | None = None) -> LiveBranch:
        """Add a live branch for a new connection. Callable from any thread."""
        return _call_in_main(self._open_branch, info or {})

    def _open_branch(self, info: dict) -> LiveBranch:
        branch = LiveBranch(self, self._next_index, self.decoder, info)
        self._next_index += 1
        self.pipeline.add(branch.bin)
        mixpad = self.mix.request_pad_simple("sink_%u")
        mixpad.set_property("zorder", branch.index)  # newer connections draw on top
        mixpad.set_property("emit-signals", True)
        mixpad.connect("buffer-consumed", branch._on_consumed)
        branch.mixpad = mixpad
        if branch.bin.get_static_pad("src").link(mixpad) != Gst.PadLinkReturn.OK:
            self.mix.release_request_pad(mixpad)
            self.pipeline.remove(branch.bin)
            raise RuntimeError("cannot link live branch to compositor")
        branch.bin.sync_state_with_parent()
        self.branches.append(branch)
        log.info("live branch %d opened (%s) %s", branch.index, self.decoder,
                 {k: info[k] for k in ("camera", "width", "height", "fps") if k in info})
        return branch

    def _on_branch_on_screen(self, branch: LiveBranch) -> bool:
        if branch.removed:
            return GLib.SOURCE_REMOVE
        if branch.mixpad is not None:
            branch.mixpad.set_property("emit-signals", False)  # only needed once
        log.info("live branch %d on screen %.0f ms after open", branch.index,
                 (branch.on_screen_at - branch.created_at) * 1000)
        for older in [b for b in self.branches if b.index < branch.index]:
            self._retire(older, f"superseded by branch {branch.index}")
        return GLib.SOURCE_REMOVE

    def _retire(self, branch: LiveBranch, reason: str) -> None:
        if branch.removed:
            return
        branch.removed = True
        branch.retire_reason = reason
        log.info("live branch %d retired: %s (in %d, out %d frames)", branch.index, reason,
                 branch.frames_in, branch.frames_out)
        srcpad = branch.bin.get_static_pad("src")
        mixpad = srcpad.get_peer()
        if mixpad is not None:
            # Releasing the pad flushes it, which unblocks a push in progress; the dying appsrc may
            # then post not-linked, which _on_bus_message ignores for removed branches.
            srcpad.unlink(mixpad)
            self.mix.release_request_pad(mixpad)
        branch.bin.set_state(Gst.State.NULL)
        self.pipeline.remove(branch.bin)
        self.branches.remove(branch)

    def _tick(self) -> bool:
        now = time.monotonic()
        for b in list(self.branches):
            if b.last_frame_at is not None:
                if now - b.last_frame_at >= HOLD_S:
                    self._retire(b, "hold expired" if b.closed else "no decoded frames for 2 s")
            elif b.closed:
                self._retire(b, "closed before first frame")
            elif b.first_push_at is not None and now - b.first_push_at >= NO_OUTPUT_TIMEOUT_S:
                self._retire(b, "decoder produced nothing")
        return GLib.SOURCE_CONTINUE

    # -- status -----------------------------------------------------------
    def mode(self) -> str:
        """'live', 'held' (showing the last frame of a lost or stalled link) or 'placeholder'."""
        now = time.monotonic()
        shown = [b for b in self.branches if b.last_frame_at is not None]
        if not shown:
            return "placeholder"
        top = max(shown, key=lambda b: b.index)
        return "live" if now - top.last_frame_at < LIVE_RECENT_S and not top.closed else "held"

    def snapshot(self) -> dict:
        return {
            "mode": self.mode(),
            "decoder": self.decoder,
            "sink": self.sink_kind,
            "device": self.device,
            "output_frames": self.output_frames,
            "decoded_frames": self.decoded_frames,
            "branches": [
                {"index": b.index, "closed": b.closed, "frames_in": b.frames_in, "frames_out": b.frames_out}
                for b in self.branches
            ],
        }

    # -- callbacks --------------------------------------------------------
    def _count_output(self, pad, info) -> Gst.PadProbeReturn:
        self.output_frames += 1
        return Gst.PadProbeReturn.OK

    def _on_app_sample(self, appsink) -> Gst.FlowReturn:
        sample = appsink.emit("pull-sample")
        if sample is not None and self.on_frame is not None:
            self.on_frame(sample)
        return Gst.FlowReturn.OK

    def _on_bus_message(self, bus: Gst.Bus, msg: Gst.Message) -> None:
        t = msg.type
        if t == Gst.MessageType.ERROR:
            err, dbg = msg.parse_error()
            for b in list(self.branches):
                if b.contains(msg.src):
                    log.warning("live branch %d error from %s: %s", b.index, msg.src.get_name(), err.message)
                    log.debug("%s", dbg)
                    if msg.src is b.decoder and b.decoder_name == "vah264dec" == self.decoder \
                            and "avdec_h264" in available_decoders():
                        log.warning("VA-API decode failed; using avdec_h264 from now on")
                        self.decoder = "avdec_h264"
                    self._retire(b, f"error: {err.message}")
                    return
            if _in_retired_branch(msg.src):
                log.debug("ignoring error from retired branch: %s", err.message)
                return
            log.error("output pipeline error from %s: %s (%s)", msg.src.get_name(), err.message, dbg)
            if self.on_fatal:
                self.on_fatal(err.message)
        elif t == Gst.MessageType.WARNING:
            err, dbg = msg.parse_warning()
            log.debug("warning from %s: %s", msg.src.get_name(), err.message)
        elif t == Gst.MessageType.LATENCY:
            self.pipeline.recalculate_latency()


def _in_retired_branch(obj: Gst.Object | None) -> bool:
    """True if obj is inside a bin that is no longer part of a pipeline (a retired live branch)."""
    while obj is not None:
        parent = obj.get_parent()
        if isinstance(obj, Gst.Bin) and obj.get_name().startswith("live") and parent is None:
            return True
        obj = parent
    return False


def _no_downstream_pool(pad: Gst.Pad, info: Gst.PadProbeInfo) -> Gst.PadProbeReturn:
    query = info.get_query()
    if query is not None and query.type == Gst.QueryType.ALLOCATION:
        return Gst.PadProbeReturn.HANDLED  # answered: "no pool, no metas" -> upstream allocates its own
    return Gst.PadProbeReturn.OK


def _make(factory: str, name: str) -> Gst.Element:
    el = Gst.ElementFactory.make(factory, name)
    if el is None:
        raise RuntimeError(f"GStreamer element {factory} not available")
    return el


def _call_in_main(fn, *args):
    """Run fn on the GLib main loop thread and return its result (directly if already there)."""
    ctx = GLib.MainContext.default()
    if ctx.is_owner():
        return fn(*args)
    done = threading.Event()
    box: dict = {}

    def run() -> bool:
        try:
            box["result"] = fn(*args)
        except BaseException as e:  # re-raised in the caller's thread
            box["error"] = e
        done.set()
        return GLib.SOURCE_REMOVE

    GLib.idle_add(run)
    if not done.wait(5.0):
        raise TimeoutError(f"main loop did not run {fn.__name__}")
    if "error" in box:
        raise box["error"]
    return box["result"]
