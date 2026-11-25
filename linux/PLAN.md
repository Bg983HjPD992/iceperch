# Linux side — implementation plan (milestone 2)

Status as of 2026-11-25. Steps 1–4 are built and tested; step 8 is started; the rest is planned.

## Running it

```
cd linux
python3 -m unittest discover -s tests -t .                  # 15 tests, ~50 s; test_v4l2 needs a free loopback
tools/fakephone                                             # phone side on 127.0.0.1:7341 (SIGUSR1 = 720p, SIGUSR2 = flip)
python3 -m phonecam run --device /dev/video4 --stats 5      # until the loopback is relabelled "iPhone Camera"
python3 -m http.server 8734 -d tools  # then open http://localhost:8734/camtest.html?label=Iriun%20Webcam
```

## Shape

```
             ┌─────────────── one long-lived Gst.Pipeline (never leaves PLAYING) ───────────────┐
placeholder: │ videotestsrc(1 frame) → textoverlay → videoconvert → imagefreeze is-live ──┐      │
             │                                                                compositor ──┼──→ capsfilter (YUY2 1920×1080 30/1,
live branch: │ appsrc → h264parse → vah264dec → queue → vapostproc (GPU) ──→ caps ──────┘      │    colorimetry pinned) → queue → v4l2sink
(a bin per   │   fallback: avdec_h264 → videoconvertscale                                       │
 connection) └───────────────────────────────────────────────────────────────────────────────────┘
receiver thread: TCP (later usbmux) → PROTOCOL.md framing → appsrc push-buffer
main thread:     GLib loop: bus, 100 ms tick (hold/retire), all topology changes
```

Why `compositor` (with `force-live`) and not `input-selector`:

- Output timing comes from the pipeline clock, not from the phone. The phone runs 24–30 fps, stalls, or
  disappears; the sink still gets exactly 30 fps.
- An aggregator pad with no new data repeats its last buffer, so the 2 s "hold last frame" is free.
- A branch is a bin on a request pad: add it on connect, release it after the hold. The sink and the
  placeholder never see a flush, caps change or state change. The decoder gets fresh state per connection.

Rules implemented in `phonecam/pipeline.py`:

- Live buffers are restamped to "now" on the way out of the branch, so the compositor shows the newest
  decoded frame on its next tick (≤ 1 frame added latency).
- Placeholder returns when 2 s have passed since the branch's last *decoded* frame. Clean close and silent
  stall converge on the same rule, and the frozen frame never shows for longer than 2 s.
- A newer branch retires older ones when the compositor *consumes* its first frame (`buffer-consumed`),
  not when it is decoded. Retiring at decode left one tick of placeholder on every quick reconnect.
- A branch that decodes nothing within 5 s of receiving data is retired. An error from the VA decoder
  switches the service to `avdec_h264` for the rest of the run. Errors inside a branch only kill that
  branch; errors elsewhere are fatal (exit non-zero, systemd restarts).
- Caps are pinned completely, colorimetry included, on the output, the placeholder and every branch, using
  the colorimetry the device offers (v4l2loopback 0.12: only `2:4:7:1`, BT.601). Without the pin, the
  compositor renegotiated the sink caps every time the phone came or went.
- With v4l2sink, the device is opened (READY) and caps-queried on the main thread before PLAYING. v4l2sink's
  lazy format probing is not thread-safe, and startup negotiation segfaulted every time without this.
- Nothing upstream may allocate from v4l2sink's pool: a probe answers the ALLOCATION query with no pool.
  v4l2loopback has only `max_buffers` (2) mmap buffers. When the compositor drew frames from them, the pool
  ran dry depending on timing and device state, and the pipeline deadlocked: the live branch decoded 0 frames
  and stop() hung (failed 4 of 5 runs once it started). `io-mode=rw` also avoids the pool, but v4l2loopback
  0.12 then never offers capture to readers.
- Receiver drops FRAMEs until the first keyframe after connect / FORMAT, and sends KEYFRAME_REQ after HELLO.

Measured on this laptop (service process, % of one core): placeholder 8%, live 1080p30 on VA-API +
vapostproc 17–21%, live on the software fallback 85% before the colour fix (conversion is now ~4 ms/frame instead of ~9–20). A branch is on screen 65–140 ms after the phone connects.

## Steps

| # | Step | Test against fakephone | State |
|---|------|------------------------|-------|
| 1 | `phonecam/protocol.py` + `tools/fakephone` | `tests/test_protocol.py` | done |
| 2 | Output pipeline: placeholder ⇄ live switching via compositor | `tests/test_switching.py` (appsink, VA + software) | done |
| 3 | Receiver: TCP connect, backoff (≤ 1 s), 2 s liveness, keyframe gate, PING/PONG | `tests/test_switching.py` | done (minimal) |
| 4 | Real device: `/dev/videoN` read back by an independent reader; browser check | `tests/test_v4l2.py`; headless Chrome via `tools/camtest.html?report=1`: 5 unplug/replug + 720p, track never ended | done |
| 5 | usbmuxd: native client for `/var/run/usbmuxd` (Listen for attach/detach, Connect to 7341). No new deps; `iproxy` stays a dev fallback via `--connect tcp://127.0.0.1:7341` | fake usbmuxd socket in tests | todo |
| 6 | Status: JSON over `$XDG_RUNTIME_DIR/phonecam.sock`; `phonecam status` prints link, bitrate, fps, RTT, drops, decoder, mode | unit + fakephone | todo |
| 7 | Install: `/etc/modprobe.d/phonecam.conf`, detect and report Iriun's conf (never delete it), `modules-load.d`, systemd user unit, `install.sh` | shellcheck + dry-run | todo |
| 8 | Hardening: `vapostproc` on the GPU (done), colour (done, see open items), lag measurement, cold-boot test | manual + browser | started |

## Open items

- **Colour: resolved 2026-11-25, no protocol change.** Writing known Y'CbCr patches straight to the loopback
  showed that Chrome displays it as **BT.709** limited range (error 1, against 94 for BT.601), ignoring the
  2:4:7:1 (BT.601) label that v4l2loopback 0.12 insists on. So live video stays BT.709 values and is only
  relabelled (`capssetter`), never converted. The phone keeps sending standard BT.709 HD. Verified through
  the full chain (H.264 patches → service on the software decoder → Chrome): all patches within 1 unit of
  the source colours; the old 709→601 conversion would have been off by up to 39. `tests/test_colour.py`
  guards both decode paths. Firefox and native apps (Zoom) are unmeasured: repeat the check with
  `camtest.html?report=1&patches=8` there before v1.
- **GStreamer readers kill other readers (v4l2loopback 0.12).** When a `gst v4l2src` reader closes, other
  readers' streams end. Reproduced: Chrome's track ended when a gst one-frame grab finished; ffmpeg grabs
  and plain open/close did not. Affects GStreamer camera apps (Cheese, GNOME Snapshot) running beside a
  meeting. Not fixable in phonecam; check whether v4l2loopback 0.13+ fixes it before v1.
- The browser check used headless Chrome 158 with a throwaway profile (`--use-fake-ui-for-media-stream`,
  real device), because the Chrome extension was not connected. Headless Chrome *presented* only 21–26 fps
  while fakephone was encoding (software rendering under CPU contention); the device delivered 30.0 fps
  throughout. Repeat once in a normal Chrome window.
- **Browser check after the pool fix: passed (2026-11-25), normal Chrome window.** The module was reloaded
  as "iPhone Camera" (`insmod ... 'card_label="iPhone Camera"'`; insmod needs the inner quotes). The service
  found the device by label. Over 5 unplug/replug cycles plus a 720p switch, Chrome's track stayed live with
  no mute or ended events, the longest frame gap was 100 ms, and Chrome measured 25.6–30.5 fps (dips while
  fakephone encodes). Before the reload, headless Chrome had stopped seeing the loopback reliably,
  probably because a GStreamer reader was killed mid-`REQBUFS` while being traced. The reload fixed that.
- The loaded loopback is still Iriun's (`/dev/video4`, label "Iriun Webcam"). Relabelling needs the modprobe
  conf changed and the module reloaded (sudo, Iriun stopped). Until step 7, run with `--device /dev/video4`.
- usbmux: write our own small client rather than depend on `pymobiledevice3` (not installed) or shell out to
  `iproxy` (`libusbmuxd-tools`, not installed).
