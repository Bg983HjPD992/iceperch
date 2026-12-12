# Linux side — implementation plan (milestone 2)

Status as of 2026-12-08. Steps 1–7 are built and tested (step 7's reboot check passed 2026-12-09). Step 8 has the real
phone stream now (iOS app: `ios/PLAN.md`). Step 9 (2026-12-08) fixed an fd leak that stopped reconnects.

## Running it

```
linux/install/install.sh --disable-conflicting   # once: module config, user service (asks for sudo)
Iceperch status                                  # what the installed service is doing
iceperch doctor                                  # every link of the chain, with fixes (read-only)
journalctl --user -u Iceperch -f                 # the installed service's log
systemctl --user stop Iceperch                   # before running the tests (they need the camera free)
cd linux && ICEPERCH_TEST_DEVICE=/dev/video9 python3 -m unittest discover -s tests -t .   # ~140 tests, ~7 min
  # without ICEPERCH_TEST_DEVICE, test_v4l2 picks the "iPhone Camera" device: never while the beta runs on it.
  # Dev camera (once per boot): sudo v4l2loopback-ctl add -n "Iceperch Dev" -x 1 /dev/video9
  #   (the 0.15 tool; Ubuntu/Mint's v4l2loopback-utils 0.12.7 has no `add`: build utils/ from the 0.15.3 tag)
tools/fakephone                                  # phone side on 127.0.0.1:7341 (SIGUSR1 = 720p, SIGUSR2 = flip)
python3 -m Iceperch run --connect tcp://127.0.0.1:7341 --stats 5   # checkout service, fakephone (default: usbmux)
python3 -m http.server 8734 -d tools             # then open http://localhost:8734/camtest.html
```

The installed service runs a *copy* of `iceperch/` (in `~/.local/share/iceperch`); rerun install.sh to update it
(no sudo needed unless its system files changed). A checkout `iceperch run` refuses to start while the
installed one is running (exit 3); stop the installed one first.

## Shape

```
             ┌─────────────── one long-lived Gst.Pipeline (never leaves PLAYING) ──────────────────────┐
placeholder: │ videotestsrc(1 frame) → textoverlay → videoconvert → imagefreeze is-live ───────────┐     │
             │                                                                        compositor ──┼──→ capsfilter (YUY2 1920×1080 30/1,
live lane:   │ funnel → queue → vapostproc (GPU) → YUY2 BT.601 → relabel → caps ──(alpha 0/1)─┘     │    colorimetry pinned) → queue → v4l2sink
             │   ↑  (videoconvertscale when there is no vapostproc)                                   │
per          │ [appsrc → h264parse → vah264dec] one bin per connection on a funnel request pad         │
connection:  │   fallback decoder: avdec_h264                                                         │
             └────────────────────────────────────────────────────────────────────────────────────────┘
receiver thread: usbmux (or TCP) → PROTOCOL.md framing → appsrc push-buffer
main thread:     GLib loop: bus, 100 ms tick (hold, branch cleanup), all topology changes
```

Why `compositor` (with `force-live`) and not `input-selector`:

- Output timing comes from the pipeline clock, not from the phone. The phone runs 24–30 fps, stalls, or
  disappears; the sink still gets exactly 30 fps.
- An aggregator pad with no new data repeats its last buffer, so the 2 s "hold last frame" is free.
- Only the decoder is per connection: a bin on a funnel request pad, added on connect and removed when the
  connection ends. The lane, sink and placeholder never see a flush, caps change or state change. The
  decoder gets fresh state per connection.
- Why the converter is in the long-lived lane (2026-12-08): GStreamer 1.24.2's VA plugin leaks dmabuf fds
  every time an element starts, 16 per vapostproc and 1 per vah264dec, even when the same element is
  restarted (`vah264dec ! vapostproc` reproduces it in a 3-element pipeline). With vapostproc in each
  connection's bin the service hit its 1024-fd soft limit after ~40 connections; after that usbmuxd
  connects, new branches and the status socket all failed. A lane fed by successive decoders through a
  funnel leaks 1 fd per connection (1080p and 720p alternating too). Putting vapostproc after the
  compositor also stopped the leak, but it then converted the placeholder 30 times a second: idle went from
  7% to 21% of a core, live from 19% to 34%. The lane costs the same as before: idle 8%, live 19%.

Rules implemented in `iceperch/pipeline.py`:

- Live buffers are restamped to "now" on the way out of the branch, so the compositor shows the newest
  decoded frame on its next tick (≤ 1 frame added latency).
- Placeholder returns when 2 s have passed since the lane's last frame: the lane pad's alpha goes to 0.
  Clean close and silent stall converge on the same rule, and the frozen frame never shows for longer than 2 s.
- The lane pad's alpha changes only on the compositor's thread (a probe on its src pad applies a target the
  main thread and the lane set). Changed from the main thread it raced the compositor's "this pad covers the
  ones below" check, and one black frame went out at the end of a hold (caught by
  `test_every_hold_ends_straight_on_the_placeholder`).
- A new connection's bin retires the previous one at once; the lane keeps showing the last frame until
  the new decoder's first frame, so a quick reconnect never shows the placeholder.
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
- Running time *is* CLOCK_MONOTONIC: the pipeline uses the monotonic system clock with base time pinned to
  0 (compositor `start-time-selection=first`). v4l2loopback 0.13+ passes the writer's frame timestamps to
  readers, and with the usual base time they counted from service start. Firefox then played ~15 s and
  froze for good (track still "live", no event) when the service had been up ~15 min; Chrome ignores the
  timestamps. Rewriting timestamps in a probe at the sink is unsafe: the placeholder's frame is shared
  upstream, and restamping it in place stopped the output after 3 frames. `tests/test_v4l2.py` checks the
  raw device timestamps with ffmpeg `-ts default` (GStreamer's v4l2src would hide them).
- Receiver drops FRAMEs until the first keyframe after connect / FORMAT, and sends KEYFRAME_REQ after HELLO.

Measured on this laptop (service process, % of one core): placeholder 8%, live 1080p30 on VA-API +
vapostproc 14–21% (including the 709->601 conversion), live on the software fallback ~70%. A branch is on screen 65–140 ms after the phone connects.
Re-measured 2026-12-08 with the real iPhone stream (lane design): idle 8%, live 19%; on screen 112–131 ms
after each reconnect; 10 app background/foreground cycles added 10 fds.

## Steps

| # | Step | Test against fakephone | State |
|---|------|------------------------|-------|
| 1 | `iceperch/protocol.py` + `tools/fakephone` | `tests/test_protocol.py` | done |
| 2 | Output pipeline: placeholder ⇄ live switching via compositor | `tests/test_switching.py` (appsink, VA + software) | done |
| 3 | Receiver: TCP connect, backoff (≤ 1 s), 2 s liveness, keyframe gate, PING/PONG | `tests/test_switching.py` | done (minimal) |
| 4 | Real device: `/dev/videoN` read back by an independent reader; browser check | `tests/test_v4l2.py`; headless Chrome via `tools/camtest.html?report=1`: 5 unplug/replug + 720p, track never ended | done |
| 5 | usbmuxd: `iceperch/usbmux.py`, stdlib only (plistlib). A watcher thread waits for `/var/run/usbmuxd` (udev starts usbmuxd on plug-in and it exits after the last unplug), Listens, tracks USB-attached iPhones (Network entries ignored), treats daemon exit as "all unplugged". The receiver Connects to port 7341 on the newest one; plug/unplug wakes it immediately. `--connect usbmux` is the default; `tcp://` stays for fakephone/`iproxy`. Status says why it waits: no iPhone / app not open | `tests/test_usbmux.py` against `tests/fakemux.py` (same wire format, tunnels to fakephone): daemon comes and goes, Wi-Fi entries ignored, PortNumber byte order, refused when the app is closed, full plug/open/unplug/replug through the service | done. Real usbmuxd (iPhone 14 Pro, 2026-11-25): Listen sees the phone on plug-in, Connect to 7341 is refused → "app is not open". A successful tunnel waits for the iOS app |
| 6 | Status: the service rebuilds a JSON snapshot every second (5 s rate window) and serves it on `$XDG_RUNTIME_DIR/iceperch.sock` (0600, one JSON line per connection). `iceperch status [--json]` shows mode, fps out/received/decoded, Mbps, round trip (laptop now PINGs every 1 s), keyframe-gate drops, connections, decoder, module version. A second service refuses to start while one answers on the socket; stale sockets are replaced | `tests/test_status.py`: rate meter, formatting, end to end against fakephone (connect, flip, unplug, second instance, stale socket, SIGTERM cleanup) | done |
| 7 | Install: `install/install.sh` puts modprobe, modules-load and depmod configs in place (depmod override prefers the kernel's v4l2loopback 0.15.3 over the 0.12 dkms build that Iriun's package depends on), refuses on other v4l2loopback configs unless `--disable-conflicting` (renames, never deletes; `--uninstall` restores), installs a user service (`Restart=always`). The service warns if the module is older than 0.13 | `tests/test_install.py`: full install/rerun/uninstall in a temp root, dry run, modprobe and depmod reading our configs | done on this laptop 2026-11-25; reboot check passed 2026-12-09 ("iPhone Camera" is /dev/video0 at boot, service starts at login, phone live 15 s later, GPU decode) |
| 8 | Hardening: `vapostproc` on the GPU (done), colour (done, see open items), lag measurement, cold-boot test | manual + browser | started |
| 9 | Long-running robustness (2026-12-08, after the installed service stopped reconnecting at ~23 h with "Too many open files"): retired branches are freed (a pad probe and a signal handler held bound methods of the branch: a cycle through C), converter moved into a long-lived lane (VA dmabuf leak, see Shape), the service raises its soft fd limit to 65536, the status thread survives accept errors, an unexpected error in one connection no longer ends reconnecting, `iceperch status` shows open files | `tests/test_leaks.py` (branches freed; fds per connection ≤ 1.6, VA and CPU), `test_every_hold_ends_straight_on_the_placeholder`, `test_server_survives_accept_errors`, CPU-mode variants of lifecycle and colour tests; real phone: 10 reconnects, +10 fds | done; `test_v4l2.py` passes on the laptop (2026-12-09). Overnight with the real phone: ~2 h, 15 connections, fds 367 → 390, RSS flat ~115 MB; the service also rode through a laptop suspend (23:35–05:21) and reconnected to the phone after it. Firefox unplug/replug check of the new lane passed 2026-12-09 (user) |
| 10 | `iceperch doctor` (V2 M2.4): module and version, the "iPhone Camera" device among any number of loopback devices (`--device` for another), other v4l2loopback configs, usbmuxd installed/running, phone seen (short serial) and trusted (usbmuxd ListDevices / ReadPairRecord, read-only), service, app open, decoder, frame rate, readers (/proc fds), Secure Boot when the module won't load; a fix line per failure; exit 1 on any failure. Never opens the device or the phone's port | `tests/test_doctor.py`: each link broken in turn on fixture trees, end to end against fakemux + fakephone with a `--sink fake` service, paste-safety (no hostname/user/home/full serial), reader named on `$ICEPERCH_TEST_DEVICE` | done 2026-12-10; real system read-only: correct on this laptop (Mint 22.3, two loopback devices, phone trusted, app closed). Firefox reader check passed 2026-12-11 (user): "camera in use by: firefox-bin" while camtest showed "Iceperch Dev", "no app has the camera open" after closing it |
| 11 | Desktop notifications (V2 M2.3): connected, disconnected (after live), hot (720p), "iPhone connected. Open Iceperch on it to start the camera." after 5 s, once per plug-in. Rate-limited per kind; `notify-send` in a background thread, skipped silently without it or a daemon; `--no-notify` | `tests/test_notify.py`: policy (once per plug-in, flapping cable, hot), service end to end via fakemux + fakephone (SIGUSR1 = 720p) with notify-send replaced by a recorder, a failing one and a missing one | done 2026-12-10; real notify-send from a dev service on /dev/video9: sent without error. On-screen check passed 2026-12-11 (user, Cinnamon); click opens the support page entry (`docs/support/`), body says "Click for more information." Real phone through a dev service on /dev/video9, 2026-12-11 (user): open-app once per plug-in and not repeated, camera on, disconnected with the placeholder in Firefox, live again on reopening: all as expected |
| 12 | Decoder selection (V2 M1): VA-API → `nvh264dec` → `avdec_h264` at startup (the va/nvcodec plugins only register decoders when a device works); lane colour converter `vapostproc` (any decoder), else `cudaupload ! cudaconvertscale ! cudadownload` behind nvh264dec, else CPU. A GPU decoder that errors, or decodes nothing in two branches in a row, hands over to software for the run. Status/doctor show decoder, converter and why; doctor says what to install when there is no GPU decoder | `tests/test_decoder.py`: order, converter choice, two empty branches → software, status and doctor wording; `test_status` end to end checks the reason | done 2026-12-11 on this laptop (VA path; 93 tests). NVIDIA/CUDA path untested: no NVIDIA machine. No PROTOCOL.md change (the `CLIENT` bt601 message is still to do) |
| 13 | More than one user logged in (V2 M1): `iceperch/seat.py` asks logind every second whether this user's session is the active one (`User.State`). An inactive user's service releases the phone and the device and stands by; it takes them when its session becomes active, retrying each second while the device is still held. Without logind it behaves as before. Status and doctor say "standing by" and why | `tests/test_seat.py`: two services (a seat file stands in for logind) on `$ICEPERCH_TEST_DEVICE` and one fakephone, switched a→b→a→b: the camera follows within seconds, live each time, never two writers (fds sampled every 50 ms) | built 2026-12-11; 96 tests pass. Still to do: real fast user switch with two accounts and Firefox open (with `exclusive_caps=1` the device vanishes from browsers for the moment between owners) |
| 14 | CLIENT (V2 M1): after HELLO and whenever it changes, the laptop asks the phone for `bt709` (vah264dec + vapostproc) or `bt601` (anything else, incl. after a VA failure mid-run). `iceperch status` shows what was asked. fakephone honours it (`--old`: ignores it; `--pattern smpte75` for colour checks) | `tests/test_client.py` (601 on the software path, 709 on VA, VA failure mid-run switches the phone, old phone still streams); `test_colour` phone-601 cases (VUI 6/1/6) on all three paths | done 2026-12-11. Firefox, fakephone smpte75, old vs new phone: within 2 units, no visible shift (user). CPU, colour on the CPU: fakephone 8 Mbps 34% → 14%; real phone 25 Mbps 62% → 50% (decoding dominates; accepted, quality first) |
| 15 | Pause when nobody is watching (V2 M2.1): `iceperch/viewers.py` (inotify on the device node, doctor's /proc scan to confirm, 0.1 s settle so a device probe isn't a viewer, 5 s safety rescan); PAUSE after 10 s without a viewer (straight away if none since start), RESUME on open; only to phones with HELLO `rev` ≥ 2; paused: liveness on any message (3 s), decoder branch kept; `iceperch status` shows paused and viewers, doctor treats paused as fine | `tests/test_pause.py` (paused from the start, 10 s rule, reopen within 10 s, 10 open/close cycles < 1 s on one connection, silent paused phone dropped, old phone never paused, laptop that never pauses); `tests/test_viewers.py` on `$ICEPERCH_TEST_DEVICE` (open/close < 0.4 s, probe ignored, own process ignored) | done 2026-12-11. Real phone, dev service on /dev/video9, Firefox opened/closed 10 times (user): every cycle paused and resumed on one connection, first keyframe 61–151 ms after the open |
| 16 | Per-reader colour (V2 M2.5): `iceperch/colour.py` (reader process name → matrix: chrome, chromium, obs → BT.709, others BT.601); `DeviceViewers` calls back with the names before reporting viewing; the lane's `values` caps and a second (BT.709) placeholder copy switch on the compositor thread; CLIENT on the software path asks the phone for the reader's matrix; status shows the conversion | `tests/test_reader_colour.py` (table; placeholder and live switching with no odd or black frame and fixed sink caps, VA and CPU; Chrome then Firefox end to end with CLIENT); `test_colour` BT.709-reader cases on every path; `test_viewers` callback order | done 2026-12-11. 75% bars read off the screen, all within 2 units: Firefox, Chrome, Chromium (real windows), Zoom desktop, OBS YUYV (user). Idle CPU unchanged (8%) |
| 17 | Pairing and AUTH (V2 M4, proto 2): `iceperch/pairing.py` (X25519 with the laptop committing first, 4-digit code, HKDF key, HMAC AUTH both ways; `LaptopAuth` runs the handshake, `KeyStore` keeps `~/.config/iceperch/pairing.json` 0600 in a 0700 dir; needs python3-cryptography). The receiver authenticates before anything; pairing shows the code in a notification and `iceperch status`; Cancel → 30 s wait; REFUSED never deletes a key; proto 1 phone → "update the app" (5 s retry). fakephone plays the phone side (`--pair`, `--state`, `--bad-auth`, `--proto1`) and now asks for a keyframe on every RESUME | `tests/test_pairing.py` (crypto, shared vectors with Swift, MITM codes differ, key store, handshake against an in-process phone); `tests/test_pairing_service.py` (fakephone end to end: pair then AUTH only, code shown, wrong key re-pairs, impostor gives no video, Cancel, proto 1, unpaired peer gets HELLO only) | built 2026-12-11; 153 tests pass on /dev/video9. Real phone through a dev service on /dev/video9 (user, 2026-12-11): codes matched in the notification and on the phone, Pair → live in Firefox camtest, Cancel → new code after 30 s. Found there and fixed: unanswered prompts gave up after 60 s and left one notification per code (now 3 min, and one notification that stays until pairing ends and is then closed; with a click action notify-send prints the id only on closing, so the pairing note has none); checked again by the user: one notification, gone on Cancel and on Pair. The .deb must depend on python3-cryptography (Linux session, packaging) |
| 18 | Pairing review (2026-12-11, PAIRING.md "Review log"). Step 1: strict ids/hex, finite `retry_s`, 4 KiB before AUTH, 6-digit code, key dir tightened. Step 2: the laptop pairs only after a click: `PairingNotification` (D-Bus, critical, Pair button, replaced and closed by id, clicks only from the notification server) asks "Pair this iPhone with this computer?" once per plug-in; the click (or `iceperch pair`, via the status socket's "pair" command) allows pairing for 5 min, until the phone's answer; AUTH first always, pairing on the same connection after `unknown`/`bad-mac`; laptop-side attempt limit; `iceperch status` says when notifications are off (Cinnamon, GNOME settings) and points to `iceperch pair`. fakephone `--paired-with` (tests not about pairing start paired). Step 3: everything after AUTH sealed both ways (`Sealer`/`Opener`/`Channel` in pairing.py, `MessageReader.opener`; PROTOCOL.md "Encryption"); the laptop sends nothing between AUTH and AUTH_OK; fakephone seals too | `test_pairing` (no pairing without the click, same-connection re-pair), `test_pairing_service` (click wakes at once, window closes at the answer), `test_notify` (fake notification server on a private bus: ask → click → code → close, stranger's click ignored, no-buttons text), `test_status` (`iceperch pair` end to end); step 3: `test_pairing` (shared sealed vectors), `test_pairing_service` `Encryption` (a relay sees no FORMAT, CLIENT or video; one changed byte closes the connection; replay and drop refused) | steps 1–2 built 2026-12-11, step 3 2026-12-12; tests pass on the laptop. Real phone (2026-12-12, user): Forget on the phone → only the Pair notification (a "disconnected" one queued in front of it until "disconnected" waited 2 s and gave way to pairing) → click → codes match → live; `iceperch pair` the same; Firefox camtest live |

## Open items

- **For the Linux session, from the Mac session (2026-12-11, on `v2/protocol`; these files are yours, so
  the Mac session left them alone):**
  1. `docs/linux/index.html`, step "Open Iceperch on the phone": "after 10 seconds the screen dims" →
     "after 20 seconds". The phone now dims after 20 s (the user found 10 s too quick); SPEC.md, CLAUDE.md
     and the PLAN files already say 20 s.
  2. Packaging: the service needs `python3-cryptography` for pairing (M4, `iceperch/pairing.py`): add it to
     the .deb's Depends. `gdbus` (libglib2.0-bin) closes the pairing notification when pairing ends:
     Recommends is enough (without it the notification stays until dismissed).
  3. Proto 2 (M4) is not compatible with proto 1: a laptop on the open beta (`main`, proto 1) refuses an
     app with pairing, and the other way round, each with an "update" message. The packages that carry
     pairing must ship with or before the app build that has it.
  4. `gdbus` is no longer used: the pairing notification is sent over D-Bus from Python (Gio), so the
     Recommends in item 2 can go.
  5. `tests/test_decoder.py` `test_decodes_nothing_twice_falls_back` failed 5 runs in a row on 2026-12-11
     (vah264dec stayed; expected the fall back to avdec_h264), then passed on both the pushed commit and the
     Mac session's tree a few minutes later. Intermittent, probably the GPU's state; not touched by pairing.
  6. A full test run leaks about 1200 fds in the test process, almost all `/dmabuf` (353 after
     `test_client` alone; also `test_colour`, `test_pause`, `test_switching`), so it passed the soft limit
     of 1024 once step 2's tests were added and `test_viewers` failed (its inotify fd could not be opened).
     The Mac session raised the tests' soft limit in `tests/__init__.py` as a stopgap. Worth a look in
     `pipeline.py`: is it only an OutputPipeline torn down in tests, or does the service leak too when
     branches open and close (VA decoder / vapostproc buffer pools)? The live service (open beta, in use
     with the phone) held 339 dmabuf fds at 8.5 h and still 339 at 12 h (2026-12-12): steady, so the leak
     looks confined to teardown paths the tests exercise and a long-running service doesn't repeat.
  7. `viewers.py` waits on its inotify fd with `select.select`, which raises "filedescriptor out of range"
     for an fd numbered 1024 or more. In a full test run (open item 6's leak, ~1150 fds by `test_viewers`)
     both `DeviceViewersTest` tests then fail ("an open device was not noticed"); they pass alone. In the
     service the same would stop it noticing camera apps once it holds 1024 fds (the live service: 365).
     Suggested fix: `select.poll()` instead of `select.select` (no fd-number limit). Found 2026-12-12 by
     the Mac session; not changed, as viewers.py is the Linux session's.

- **Colour: superseded 2026-12-11 by per-reader colour (step 16).** History: **BT.601 values, favouring Firefox (2026-11-25).** Measured with known Y'CbCr patches through the
  full chain (`camtest.html?report=1&patches=8`): browsers ignore the device label (tried 2:4:7:1 on
  v4l2loopback 0.12 and bt709 on 0.15.3, confirmed via `VIDIOC_G_FMT`). Firefox displays the camera as
  BT.601, Chrome as BT.709. Firefox is the user's meeting browser, so live video is converted to BT.601:
  `vapostproc` does the 709->601 matrix on the GPU (~14% of a core, unchanged), the software fallback costs
  ~70% for a 709 stream (~23% for a 601 one). Firefox after the change: every patch within 2 units of the
  source (error 7, was 101). Chrome now shows saturated colours ~10% off. The phone keeps sending standard
  BT.709 HD; no protocol change. `tests/test_colour.py` covers 709 and 601 streams on both decode paths.
  Native apps (Zoom) unmeasured.
- **Firefox frame rate (2026-11-25).** The device advertises only 1920x1080 @ 30/1 (ENUM_FRAMEINTERVALS) and
  Firefox's settings say 30 on 0.15.3; the "frameRate 15" seen once was on 0.12. After the timestamp fix:
  5 min in Firefox, no stall, longest gap 115 ms. Firefox's CaptureThread wakes 59-60/s (2 per frame), so
  capture is a steady 30 fps; the preview *presents* 21-30 (avg 27.9) under heavy load (fakephone 1.5
  cores, other apps). A call encodes captured frames, not the preview. Recheck on an idle machine with the
  real phone.
- **Second camera app (v4l2loopback 0.12 vs 0.15.3).** On 0.12, when a `gst v4l2src` reader closes, other
  readers' streams end (Chrome's track ended after a gst one-frame grab). 0.15.3 ships with Ubuntu's kernel
  (`/lib/modules/$(uname -r)/ubuntu/dkms/v4l2loopback/`) but is shadowed by the 0.12.7 `v4l2loopback-dkms`
  package in `updates/dkms/`. On 0.15.3, while one app streams, a second app (gst or ffmpeg) is refused with
  EBUSY and the first is never disturbed, like a real USB webcam. All tests pass on 0.15.3. Step 7 must
  make the 0.15.3 module the one that loads (check whether Iriun needs the dkms package).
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
- **Rename to Iceperch + new placeholder: passed (2026-12-10).** `install.sh` replaced the old phonecam install
  (old service stopped and disabled, its files removed, Iriun's config kept moved aside). All 54 tests pass
  (test_v4l2 with the service stopped). Firefox on camtest.html, real iPhone: the penguin placeholder shows
  with correct colours while unplugged, live video on plug-in, placeholder back after unplug.
- **Notification volume (2026-12-11).** The owner finds them "a bit much" (they keep notifications off) but
  leaves them as they are for the beta. Wait for testers' reports before changing which ones fire.
