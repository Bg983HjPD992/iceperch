"""The always-open virtual camera: one long-lived GStreamer pipeline.

    placeholder:  placeholder.png → pngdec → videoconvert (BT.601) → imagefreeze(is-live) ─────────┐
    placeholder:  the same as BT.709 values (alpha 1 only while a BT.709 app reads the camera) ────┤
    live lane:    funnel → queue → vapostproc → YUY2 BT.601|709 1080p (alpha 0 until live) ────────┤ compositor(force-live)
                    ↑                                                                               └→ YUY2 1920x1080 30/1 → v4l2sink
    per connection: [appsrc → h264parse → decoder] bin on a funnel request pad

Everything but the per-connection bin is created once and stays PLAYING for the life of the service.
The compositor is clocked by the pipeline, so the sink gets exactly 30 fps whatever the phone does.
The lane's compositor pad repeats its last frame when no new data comes: that is the "hold last frame".
2 s after the last decoded frame the lane pad's alpha goes to 0 and the placeholder underneath shows.
A new connection only swaps the decoder bin in front of the funnel; until its first frame the lane keeps
showing the previous one. The sink, placeholder and compositor never change state, caps or get flushed.

Why the converter (vapostproc, or videoconvertscale without VA) lives in the lane and not in each
connection's bin: GStreamer 1.24's VA plugin leaks 16 dmabuf fds every time a vapostproc starts (measured
2026-12-08), and starting one per connection ran the service out of fds after ~40 connections. vah264dec
still leaks 1 per start; the service raises its fd limit to cover that. Why not after the compositor:
then it converted the placeholder 30 times a second too (idle 21% of a core instead of 7%).

Threading: every topology change runs on the GLib main loop thread. LiveBranch.push() may be called
from any thread. See linux/PLAN.md for the reasoning behind the design.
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

log = logging.getLogger("iceperch.pipeline")

WIDTH, HEIGHT, FPS = 1920, 1080, 30
# Colorimetry and chroma siting are pinned too, on every input as well as the output. Otherwise the
# compositor adopts them from whichever input it sees, and the sink gets new caps when the phone comes
# and goes. That is a runtime renegotiation, which the product rules forbid.
# The *label* is whatever the device accepts: v4l2loopback 0.12 only offers 2:4:7:1 (its default sRGB
# colorspace, nominally a BT.601 matrix).
# The *values* are what the app reading the camera expects (colour.py): apps ignore the label. Firefox and
# Zoom display the camera as BT.601, Chrome, Chromium and OBS as BT.709 (measured 2026-12-11). The lane
# converts the stream to the reader's matrix (on the GPU for VA) and the result is only relabelled to the
# device's colorimetry, never converted again. Switching matrix changes only the lane's internal caps and
# which of two placeholder copies shows; the sink never sees a new format.
DEFAULT_COLORIMETRY = "2:4:7:1"
VALUES_COLORIMETRY = "bt601"   # the default (no reader yet, or one not in colour.py's table)
MATRIX_VALUES = {"bt601": "bt601", "bt709": "bt709"}  # CLIENT/colour.py matrix -> GStreamer colorimetry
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

# The "no phone" frame: 1920x1080 artwork shipped inside the package (a copy of
# brand/placeholder-1920x1080.png), decoded once and repeated.
PLACEHOLDER_PNG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "placeholder.png")
CAMERA_LABEL = "iPhone Camera"

# Decoders in order of preference (V2-PLAN M1): VA-API (Intel, AMD, and NVIDIA via nvidia-vaapi-driver),
# NVDEC (NVIDIA's proprietary driver), software. GStreamer's va and nvcodec plugins only register their
# decoders when a working device was found, so "the element exists" already means "a GPU answered".
# Software: FFmpeg's decoder, else OpenH264 (Fedora without RPM Fusion has no avdec_h264, but enables
# Cisco's openh264 repo by default; OpenH264 2.x decodes the phone's Constrained High stream bit-exactly).
DECODERS = ("vah264dec", "nvh264dec", "avdec_h264", "openh264dec")
HARDWARE_DECODERS = ("vah264dec", "nvh264dec")
SOFTWARE_DECODERS = ("avdec_h264", "openh264dec")
DECODER_LABELS = {"vah264dec": "VA-API (GPU)", "nvh264dec": "NVIDIA NVDEC (GPU)", "avdec_h264": "software",
                  "openh264dec": "software (OpenH264)"}
# Elements of the CUDA colour path used with nvh264dec when there is no vapostproc.
CUDA_CONVERT = ("cudaupload", "cudaconvertscale", "cudadownload")
NO_GPU_HINT = ("no GPU decoder found: for Intel/AMD install the VA plugin (gstreamer1.0-plugins-bad) and a VA "
               "driver (intel-media-va-driver or mesa-va-drivers); for NVIDIA with its own driver, the nvcodec "
               "plugin (gstreamer1.0-plugins-bad)")


def _have(name: str) -> bool:
    return Gst.ElementFactory.find(name) is not None


def gpu_convert_available() -> bool:
    return _have("vapostproc")


def cuda_convert_available() -> bool:
    return all(_have(e) for e in CUDA_CONVERT)


def choose_decoder(available: list[str] | None = None) -> tuple[str, str]:
    """(decoder, why it was chosen), first available in DECODERS order."""
    have = available_decoders() if available is None else available
    if "vah264dec" in have:
        return "vah264dec", "VA-API decoder found"
    if "nvh264dec" in have:
        return "nvh264dec", "no VA-API decoder; NVIDIA decoder found"
    for d in SOFTWARE_DECODERS:
        if d in have:
            return d, NO_GPU_HINT
    raise RuntimeError("no H.264 decoder: install gstreamer1.0-libav (Fedora: gstreamer1-plugin-openh264; "
                       "Arch: gst-libav) or a GPU plugin; " + NO_GPU_HINT)


def choose_convert(decoder: str, gpu_convert: bool | None) -> str:
    """The lane's colour converter: 'vapostproc', 'cuda' or 'cpu'.

    vapostproc takes system memory too, so it serves every decoder when present. The CUDA path only pays off
    behind nvh264dec (frames already on the GPU). gpu_convert False forces the CPU; True requires a GPU path.
    """
    if gpu_convert is False:
        return "cpu"
    if gpu_convert_available():
        return "vapostproc"
    if decoder == "nvh264dec" and cuda_convert_available():
        return "cuda"
    if gpu_convert:
        raise RuntimeError("no GPU colour converter (vapostproc, or the CUDA elements with nvh264dec)")
    return "cpu"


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
    """Decoder for one phone connection: a bin on a request pad of the live lane's funnel."""

    def __init__(self, output: "OutputPipeline", index: int, decoder: str, info: dict) -> None:
        self.output = output
        self.index = index
        self.decoder_name = decoder
        self.info = info
        self.created_at = time.monotonic()
        self.first_push_at: float | None = None
        self.first_frame_at: float | None = None  # first decoded frame left the branch
        self.last_frame_at: float | None = None
        self.lanepad: Gst.Pad | None = None
        self.frames_in = 0
        self.frames_out = 0
        self.closed = False   # the connection feeding this branch has ended
        self.paused = False   # the phone is paused (PROTOCOL.md PAUSE): no frames, but keep the decoder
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
        chain = [self.appsrc, parse, self.decoder]
        for el in chain:
            self.bin.add(el)
        for a, b in itertools.pairwise(chain):
            if not a.link(b):
                raise RuntimeError(f"cannot link {a.get_name()} -> {b.get_name()}")
        out = self.decoder.get_static_pad("src")
        self.bin.add_pad(Gst.GhostPad.new("src", out))
        self._out_pad = out
        self._out_probe = out.add_probe(Gst.PadProbeType.BUFFER, self._on_output)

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

    def set_paused(self, paused: bool) -> None:
        """While paused the branch is never retired for lack of frames. On resume the timeouts start over,
        so a phone that never sends again is still caught (by the receiver's liveness, and here)."""
        if not paused:
            self.first_push_at = None
            self.last_frame_at = None
        self.paused = paused

    def close(self) -> None:
        """The connection ended. The lane keeps showing the last frame for HOLD_S; the bin goes now."""
        self.closed = True

    def _on_output(self, pad: Gst.Pad, info: Gst.PadProbeInfo) -> Gst.PadProbeReturn:
        # Streaming thread: a decoded frame left the decoder.
        now = time.monotonic()
        self.last_frame_at = now
        self.frames_out += 1
        if self.first_frame_at is None:
            self.first_frame_at = now
        return Gst.PadProbeReturn.OK

    def detach_callbacks(self) -> None:
        """Drop GStreamer's reference back to this object (the pad probe).

        It holds a bound method of this branch, and the branch holds the bin, which owns the pad: a cycle
        through C that Python's GC cannot see. Left in place, no retired branch was ever freed (2026-12-08).
        """
        if self._out_probe:
            self._out_pad.remove_probe(self._out_probe)
            self._out_probe = 0
        self.lanepad = None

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
        gpu_convert: bool | None = None,
    ) -> None:
        """gpu_convert: None = a GPU converter in the lane when there is one; False = videoconvertscale (CPU)."""
        decoders = available_decoders()
        if decoder is None:
            decoder, self.decoder_reason = choose_decoder(decoders)
        elif decoder not in decoders:
            raise RuntimeError(f"decoder {decoder} not available (have: {', '.join(decoders) or 'none'})")
        else:
            self.decoder_reason = "chosen with --decoder"
        self.decoder = decoder
        self._hw_no_output = 0  # consecutive branches a hardware decoder decoded nothing in
        self.on_fatal = on_fatal
        self.on_frame = on_frame
        self.branches: list[LiveBranch] = []
        self._next_index = 1
        self._clock: Gst.Clock | None = None
        self._base_time = 0
        self._tick_id = 0
        self.output_frames = 0
        self.decoded_frames = 0  # frames out of the live lane, ever (for rates)
        self.colorimetry = DEFAULT_COLORIMETRY
        self.lane_last_frame_at: float | None = None
        # The lane pad's alpha is only ever changed on the compositor's own thread, between two output
        # frames (see _apply_lane_alpha). Changing it from the main thread raced the compositor: it decided
        # the lane covered the placeholder, then blended the lane at alpha 0, and one black frame went out.
        self._lane_alpha_target = 0.0
        self._lane_alpha = 0.0
        self.values_matrix = "bt601"  # what the lane converts to: the reader's matrix (colour.py)
        self._ph709_alpha_target = 0.0
        self._ph709_alpha = 0.0
        self._lane_shown_logged = False
        self.convert = choose_convert(decoder, gpu_convert)
        self.gpu_convert = self.convert != "cpu"
        # GPU: scale + NV12->YUY2 + 709->601 matrix on the GPU, ~14-21% of a core live at 1080p30 (vapostproc).
        # CUDA: the same with nvh264dec (cudaupload passes CUDA memory through; it also takes system memory
        # after a fall back to software). Not measured: no NVIDIA machine yet.
        # CPU: the same in videoconvertscale, ~70% of a core for a 709 stream.
        convert = {
            "vapostproc": "vapostproc name=post",
            "cuda": "cudaupload ! cudaconvertscale name=post ! cudadownload",
            "cpu": "videoconvertscale name=post n-threads=4",
        }[self.convert]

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
            # Placeholder: decode the PNG once, convert it once, then repeat it as a live stream (near-zero
            # CPU). Like the live lane, its RGB becomes BT.601 values relabelled to the device's colorimetry.
            f"filesrc location=\"{PLACEHOLDER_PNG}\" ! pngdec ! videoconvert "
            f"! capsfilter caps=\"{branch_caps(VALUES_COLORIMETRY)}\" "
            f"! capssetter name=phrelabel caps=\"video/x-raw,colorimetry={DEFAULT_COLORIMETRY}\" join=true replace=false "
            f"! capsfilter name=phcaps caps=\"{branch_caps()}\" "
            f"! imagefreeze is-live=true ! video/x-raw,framerate={FPS}/1 ! mix.sink_0 "
            # The same placeholder as BT.709 values, for apps that read the camera as BT.709. Shown instead of
            # the one above (alpha) while such an app has the camera.
            f"filesrc location=\"{PLACEHOLDER_PNG}\" ! pngdec ! videoconvert "
            f"! capsfilter caps=\"{branch_caps(MATRIX_VALUES['bt709'])}\" "
            f"! capssetter name=phrelabel709 caps=\"video/x-raw,colorimetry={DEFAULT_COLORIMETRY}\" join=true replace=false "
            f"! capsfilter name=phcaps709 caps=\"{branch_caps()}\" "
            f"! imagefreeze is-live=true ! video/x-raw,framerate={FPS}/1 ! mix.sink_2 "
            # Live lane: decoders come and go in front of the funnel; the rest stays up.
            f"funnel name=lanein forward-sticky-events=true "
            f"! queue name=laneq max-size-buffers=2 max-size-bytes=0 max-size-time=0 leaky=downstream "
            f"! {convert} "
            f"! capsfilter name=values caps=\"{branch_caps(VALUES_COLORIMETRY)}\" "  # what the pixels are
            f"! capssetter name=relabel caps=\"video/x-raw,colorimetry={DEFAULT_COLORIMETRY}\" join=true replace=false "
            f"! capsfilter name=lanecaps caps=\"{branch_caps()}\" "  # what the device calls them
            f"! mix.sink_1"
        )
        self.mix = self.pipeline.get_by_name("mix")
        self.mix.get_static_pad("sink_0").set_property("zorder", 0)
        self.ph709pad = self.mix.get_static_pad("sink_2")
        self.ph709pad.set_property("zorder", 1)
        self.ph709pad.set_property("alpha", 0.0)
        self.lanepad = self.mix.get_static_pad("sink_1")
        self.lanepad.set_property("zorder", 2)
        self.lanepad.set_property("alpha", 0.0)
        mix_src = self.mix.get_static_pad("src")
        self._alpha_probe = (mix_src, mix_src.add_probe(Gst.PadProbeType.BUFFER, self._apply_lane_alpha))
        self.funnel = self.pipeline.get_by_name("lanein")
        lane_out = self.pipeline.get_by_name("lanecaps").get_static_pad("src")
        self._lane_probe = (lane_out, lane_out.add_probe(Gst.PadProbeType.BUFFER, self._on_lane_output))
        # Never let anything upstream allocate from the sink's buffer pool. v4l2sink offers the loopback's
        # own mmap buffers, and v4l2loopback has only max_buffers (default 2) of them. When the compositor
        # drew its frames from that pool, it ran dry depending on timing and device state: the pipeline
        # deadlocked (live branch decoded 0 frames, stop() hung). Answering the allocation query here
        # with no pool makes the compositor use its own memory; v4l2sink copies each frame in (~4 MB).
        # (io-mode=rw would avoid the pool too, but then v4l2loopback 0.12 never offers capture to readers.)
        self.pipeline.get_by_name("outcaps").get_static_pad("src").add_probe(
            Gst.PadProbeType.QUERY_DOWNSTREAM, _no_downstream_pool)
        self.sink = self.pipeline.get_by_name("sink")
        self._sink_probe = self.sink.get_static_pad("sink").add_probe(Gst.PadProbeType.BUFFER, self._count_output)
        self._sample_handler = 0
        if sink == "app" and on_frame is not None:
            self._sample_handler = self.sink.connect("new-sample", self._on_app_sample)

        bus = self.pipeline.get_bus()
        bus.add_signal_watch()
        self._bus_handler = bus.connect("message", self._on_bus_message)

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
            for phcaps in ("phcaps", "phcaps709"):
                self.pipeline.get_by_name(phcaps).set_property("caps", Gst.Caps.from_string(branch_caps(self.colorimetry)))
            for relabel in ("relabel", "phrelabel", "phrelabel709"):
                self.pipeline.get_by_name(relabel).set_property(
                    "caps", Gst.Caps.from_string(f"video/x-raw,colorimetry={self.colorimetry}"))
            self.pipeline.get_by_name("lanecaps").set_property("caps", Gst.Caps.from_string(branch_caps(self.colorimetry)))
        self._pin_timeline_to_monotonic_clock()
        ret = self.pipeline.set_state(Gst.State.PLAYING)
        if ret == Gst.StateChangeReturn.FAILURE:
            raise RuntimeError(f"output pipeline failed to start ({self.sink_kind} {self.device or ''})")
        self._tick_id = GLib.timeout_add(100, self._tick)
        log.info("virtual camera up: %s %s, %s colorimetry %s, decoder %s (%s), colour conversion: %s",
                 self.sink_kind, self.device or "", out_caps(self.colorimetry).split(",colorimetry")[0],
                 self.colorimetry, self.decoder, self.decoder_reason, self.convert)

    def stop(self) -> None:
        if self._tick_id:
            GLib.source_remove(self._tick_id)
            self._tick_id = 0
        for b in list(self.branches):
            self._retire(b, "shutdown")
        self.pipeline.set_state(Gst.State.NULL)
        bus = self.pipeline.get_bus()
        bus.remove_signal_watch()
        # Break the pipeline -> callback -> self cycles so a stopped pipeline can be freed (tests make many).
        bus.disconnect(self._bus_handler)
        for pad, probe in (self._lane_probe, self._alpha_probe):
            pad.remove_probe(probe)
        self.sink.get_static_pad("sink").remove_probe(self._sink_probe)
        if self._sample_handler:
            self.sink.disconnect(self._sample_handler)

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
        """Add a decoder for a new connection. Callable from any thread."""
        return _call_in_main(self._open_branch, info or {})

    def _open_branch(self, info: dict) -> LiveBranch:
        branch = LiveBranch(self, self._next_index, self.decoder, info)
        self._next_index += 1
        self.pipeline.add(branch.bin)
        lanepad = self.funnel.request_pad_simple("sink_%u")
        branch.lanepad = lanepad
        if branch.bin.get_static_pad("src").link(lanepad) != Gst.PadLinkReturn.OK:
            self.funnel.release_request_pad(lanepad)
            self.pipeline.remove(branch.bin)
            raise RuntimeError("cannot link live branch to the lane")
        # Older decoders are done (one connection at a time); the lane keeps their last frame on screen
        # until this one decodes, or until the hold runs out.
        for older in list(self.branches):
            self._retire(older, f"superseded by branch {branch.index}")
        branch.bin.sync_state_with_parent()
        self.branches.append(branch)
        log.info("live branch %d opened (%s) %s", branch.index, self.decoder,
                 {k: info[k] for k in ("camera", "width", "height", "fps") if k in info})
        return branch

    def _retire(self, branch: LiveBranch, reason: str) -> None:
        if branch.removed:
            return
        branch.removed = True
        branch.retire_reason = reason
        log.info("live branch %d retired: %s (in %d, out %d frames)", branch.index, reason,
                 branch.frames_in, branch.frames_out)
        srcpad = branch.bin.get_static_pad("src")
        lanepad = srcpad.get_peer()
        if lanepad is not None:
            srcpad.unlink(lanepad)
            self.funnel.release_request_pad(lanepad)
        branch.bin.set_state(Gst.State.NULL)
        self.pipeline.remove(branch.bin)
        self.branches.remove(branch)
        branch.detach_callbacks()  # else the branch and its bin are never freed

    def _on_lane_output(self, pad: Gst.Pad, info: Gst.PadProbeInfo) -> Gst.PadProbeReturn:
        # Streaming thread. Restamp to "now" so the compositor shows the newest frame on its next tick,
        # whatever timing the phone and decoder produced.
        buf = info.get_buffer()
        now_rt = self.running_time()
        if now_rt is not None:
            buf.pts = now_rt
            buf.dts = Gst.CLOCK_TIME_NONE
            buf.duration = FRAME_NS
        self.lane_last_frame_at = time.monotonic()
        self.decoded_frames += 1
        self._lane_alpha_target = 1.0
        return Gst.PadProbeReturn.OK

    def _apply_lane_alpha(self, pad: Gst.Pad, info: Gst.PadProbeInfo) -> Gst.PadProbeReturn:
        # Compositor thread, after it produced a frame and before it starts the next one.
        target = self._lane_alpha_target
        if target != self._lane_alpha:
            self.lanepad.set_property("alpha", target)
            self._lane_alpha = target
        target = self._ph709_alpha_target
        if target != self._ph709_alpha:
            self.ph709pad.set_property("alpha", target)
            self._ph709_alpha = target
        return Gst.PadProbeReturn.OK

    def set_values_matrix(self, matrix: str) -> None:
        """Convert live video (and show the placeholder) as `matrix` values, for the app reading the camera
        (colour.py). Callable from any thread; takes effect within a frame or two. The sink caps never change."""
        if matrix not in MATRIX_VALUES or matrix == self.values_matrix:
            return
        self.values_matrix = matrix
        self.pipeline.get_by_name("values").set_property(
            "caps", Gst.Caps.from_string(branch_caps(MATRIX_VALUES[matrix])))
        self._ph709_alpha_target = 1.0 if matrix == "bt709" else 0.0
        log.info("colour: converting to %s for the app reading the camera", matrix.upper().replace("BT", "BT."))

    @property
    def lane_visible(self) -> bool:
        return self._lane_alpha == 1.0

    def _tick(self) -> bool:
        now = time.monotonic()
        # Hold: the lane pad repeats its last frame; 2 s after the last decoded frame, whatever the cause
        # (clean close, stall, decoder failure), the placeholder shows again.
        if self._lane_alpha_target == 1.0 and (self.lane_last_frame_at is None
                                                or now - self.lane_last_frame_at >= HOLD_S):
            self._lane_alpha_target = 0.0
            log.info("no live frame for %.0f s: placeholder", HOLD_S)
        if self.lane_visible and not self._lane_shown_logged:
            self._lane_shown_logged = True
            newest = self.branches[-1] if self.branches else None
            if newest is not None:
                log.info("live branch %d on screen %.0f ms after open", newest.index,
                         (now - newest.created_at) * 1000)
        elif not self.lane_visible:
            self._lane_shown_logged = False
        for b in list(self.branches):
            if b.closed:
                self._retire(b, "connection closed")
            elif b.paused:
                continue
            elif b.last_frame_at is not None and now - b.last_frame_at >= HOLD_S:
                self._retire(b, "no decoded frames for 2 s")
            elif b.last_frame_at is None and b.first_push_at is not None \
                    and now - b.first_push_at >= NO_OUTPUT_TIMEOUT_S:
                self._retire(b, "decoder produced nothing")
                # A GPU decoder that silently outputs nothing (broken driver) would otherwise keep every
                # connection on the placeholder. Twice in a row: give up on it for this run.
                if b.decoder_name == self.decoder in HARDWARE_DECODERS:
                    self._hw_no_output += 1
                    if self._hw_no_output >= 2:
                        self._fall_back_to_software(f"{self.decoder} decoded nothing twice")
            elif b.first_frame_at is not None and b.decoder_name == self.decoder:
                self._hw_no_output = 0
        return GLib.SOURCE_CONTINUE

    # -- status -----------------------------------------------------------
    def mode(self) -> str:
        """'live', 'held' (showing the last frame of a lost or stalled link) or 'placeholder'."""
        if not self.lane_visible or self.lane_last_frame_at is None:
            return "placeholder"
        newest = self.branches[-1] if self.branches else None
        recent = time.monotonic() - self.lane_last_frame_at < LIVE_RECENT_S
        return "live" if recent and newest is not None and not newest.closed else "held"

    def phone_matrix(self) -> str:
        """The colour matrix to ask the phone for (PROTOCOL.md CLIENT). When decoding and colour both run on
        the GPU: BT.709 (standard HD; the GPU converts for free). Otherwise whatever the app reading the camera
        wants (values_matrix), so the CPU never converts between matrices. Changes when a VA failure switches
        to software, and when an app with another matrix opens the camera."""
        return "bt709" if self.gpu_convert and self.decoder in HARDWARE_DECODERS else self.values_matrix

    def snapshot(self) -> dict:
        return {
            "mode": self.mode(),
            "decoder": self.decoder,
            "decoder_reason": self.decoder_reason,
            "phone_matrix": self.phone_matrix(),
            "values_matrix": self.values_matrix,
            "convert": self.convert,
            "lane_visible": self.lane_visible,
            "sink": self.sink_kind,
            "device": self.device,
            "output_frames": self.output_frames,
            "decoded_frames": self.decoded_frames,
            "branches": [
                {"index": b.index, "closed": b.closed, "frames_in": b.frames_in, "frames_out": b.frames_out}
                for b in self.branches
            ],
        }

    def _fall_back_to_software(self, why: str) -> None:
        """Main thread: later connections decode in software. The lane (and its converter) stays."""
        software = [d for d in available_decoders() if d in SOFTWARE_DECODERS]
        if self.decoder not in HARDWARE_DECODERS or not software:
            return
        log.warning("%s; using %s from now on", why, software[0])
        self.decoder = software[0]
        self.decoder_reason = f"fell back to software: {why}"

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
                    if msg.src is b.decoder and b.decoder_name == self.decoder:
                        self._fall_back_to_software(f"{self.decoder} failed: {err.message}")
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
