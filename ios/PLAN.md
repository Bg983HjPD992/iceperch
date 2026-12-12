# iOS side — implementation plan (milestone 1 phone half, then milestone 3)

Status as of 2026-12-09: steps 1–3, 5 and 6 done; step 7 built, image checks by hand pending; step 4 is the user's. The Linux side is built and waiting for a real stream (see
`linux/PLAN.md`). This file is the iOS counterpart of that plan; keep its Steps table current.

## What the Linux side already expects (don't re-derive; it's built and tested)

The laptop service is the client from `PROTOCOL.md`, running as a systemd user service:

- It watches usbmuxd. When the iPhone is plugged into the **Linux laptop**, it Connects to device port
  **7341** about once a second. While nothing listens there, `iceperch status` says
  "iPhone plugged in, but the Iceperch app is not open". That was checked against the real 14 Pro on
  2026-11-25. The phone has already trusted the Linux laptop.
- After HELLO it sends **KEYFRAME_REQ** and drops FRAMEs until the first keyframe. It sends a keyframe request
  again after every FORMAT.
- It **PINGs every 1 s** and expects PONG (round-trip stats). It answers the phone's PINGs with PONG.
- **No FRAME for 2 s = link dead:** it closes, holds the last frame 2 s, shows the placeholder and reconnects.
  Reconnect backoff is ≤ 1 s, so the app can be restarted freely during development.
- It decodes with VA-API (`h264parse ! vah264dec`). It needs Annex B, **SPS+PPS before every IDR**, and no
  B-frames. A 1280×720 stream after a FORMAT is scaled up on the laptop; the camera apps never notice.
- **Colour:** send standard **BT.709, video (limited) range**, tagged as such in the SPS VUI. The laptop converts
  to BT.601 for Firefox itself. From v2 (PROTOCOL.md CLIENT) a laptop that decodes in software asks for
  BT.601 instead; only then does the phone convert (VideoEncoder, VUI 6/1/6). Otherwise don't "fix" colour on the phone.
- `HELLO`/`FORMAT` fields are merged and shown by `iceperch status` (device, camera, size, fps).

`linux/tools/fakephone` is a reference phone in ~250 lines of Python. It's the quickest way to see exactly
which bytes go out and in what order (HELLO first, FORMAT before the IDR that follows a change, PING cadence).

## Development loop (two machines, one cable)

1. Build and install from the Mac with the phone plugged into the Mac (`xcodebuild`, or Xcode). Free Apple
   ID signing: the app expires after 7 days; reinstall.
2. Protocol checks **on the Mac**: macOS has its own usbmuxd at `/var/run/usbmuxd`, with the same wire format.
   `linux/iceperch/protocol.py` and `linux/iceperch/usbmux.py` are stdlib-only Python. A small
   `tools/phoneprobe` (step 2) can connect to the app over the cable from the Mac, validate the stream and
   dump it to a `.h264` file for `ffplay`/`ffprobe`. macOS's system Python may be 3.9; those modules use
   `from __future__ import annotations` but check them on the Mac's version.
3. Video checks **on Linux**: move the cable to the Linux laptop and open the app. `iceperch status` should
   show live, then check the camera in **Firefox** (the user's meeting browser; Chrome second). The user does
   this by hand and reports back, unless the Mac session can SSH to the laptop (ask the user).

## Steps

| # | Step | Check | State |
|---|------|-------|-------|
| 1 | Xcode project in `ios/` (SwiftUI, iOS 17+ (was 27 until 2026-12-09), one screen, bundle id to agree with the user), signs with the free Apple ID, builds and installs from the command line. Camera permission string. Screen stays on (`isIdleTimerDisabled`) | `xcodebuild` build + install onto the phone; app opens | done 2026-12-08 |
| 2 | Stream server: `NWListener` on TCP 7341, one client (a second is closed), PROTOCOL.md framing in Swift, HELLO on connect, PING every 1 s, PONG replies, KEYFRAME_REQ hook. Swift unit tests for the framer. Plus `tools/phoneprobe` on the Mac | Swift tests; phoneprobe over USB from the Mac sees HELLO and PINGs; on Linux, `iceperch status` changes from "app is not open" to connecting / no frames || Mac done 2026-12-08 (12 Swift tests; phoneprobe: HELLO, PINGs 1.00 s apart, RTT ~2 ms, second client refused, silent laptop dropped after 4 s). Linux 2026-12-08: `iceperch status` shows the phone connected with HELLO's device/camera/size and a 1.6 ms round trip, reconnecting every ~2 s as expected with no frames |
| 3 | Capture + encode: `AVCaptureSession`, rear physical wide camera (`builtInWideAngleCamera`, never the virtual multi-camera), 1080p30, stabilization off. `VTCompressionSession` H.264: RealTime, `EnableLowLatencyRateControl`, AllowFrameReordering=false, keyframe every 2 s and on request, ~25 Mbps, BT.709 tags. AVCC→Annex B, SPS/PPS before every IDR, `pts_us` = capture time | phoneprobe dump plays in ffplay; `ffprobe` shows no B-frames and SPS/PPS per IDR; **on Linux: live video in Firefox** || Mac done 2026-12-08: phoneprobe 30.0 fps, IDR every 2.00 s with SPS/PPS, slices I/P only, SPS Constrained High 4.0 1920x1080 BT.709 (1/1/1) video range; an IDR decodes with VideoToolbox. Firefox pending |
| 4 | Milestone 1 tests: sharpness vs Iriun side by side; lag via the clap test (film screen + clap with another phone, target < 150 ms) | manual, user | |
| 5 | Orientation: landscape = 1080p full frame; portrait = 4K capture, centre 16:9 crop, scaled to 1920×1080. FORMAT + IDR on change. Tap preview = flip front/rear (remembered). Dim to black overlay after 10 s (20 s since 2026-12-11), tap wakes. Status line: "Waiting for laptop" / "Live via USB" | on Linux: rotate the phone and flip the camera while Firefox is open; the camera never drops || built 2026-12-09. Checked over SSH: portrait (4K, centre crop, scaled) upright and sharp; front camera; HELLO/FORMAT carry camera + orientation; 30 fps, no problems. 2026-12-09, by hand (user): rotation, tap to flip and dimming all work |
| 6 | Backpressure: send queue > ~0.5 s of video → drop non-IDR frames until drained, then IDR | phoneprobe with a deliberately slow reader || done 2026-12-09: `phoneprobe --slow 4` (4 Mbit/s reader): lag bounded at ~1.2–1.5 s median over 40 s (without it: grew to 15 s in 25 s). Normal: frame age 60 ms capture → laptop |
| 7 | Milestone 3 image quality: face-driven AE/AF, automatic video HDR, low light down to 24 fps (no gain boost), thermal "serious" → 720p + lower bitrate + FORMAT, recover when cool | SPEC.md milestone 3 tests || built 2026-12-09. Heat step-down checked with the test cycle against the real service: FORMAT 1280×720 @ 8 Mbps ↔ 1920×1080 @ 25 Mbps, IDR each time, virtual camera 30 fps out throughout. Overnight 2026-12-08/09: ~2 h streaming on the laptop's charger (cool room) with 15 reconnects, no thermal step-down. Pending, by hand: one-lamp room; backlit face (no bright window available yet) |
| 8 | v2 CLIENT (V2-PLAN M1): `{"matrix": "bt601"}` → `VideoEncoder` converts on the GPU (`VTPixelTransferSession`, matrix only) and rebuilds the session tagged 6/1/6, so the switch starts with an IDR; each connection starts at BT.709 | `swift test` (CLIENT parsing); `phoneprobe --matrix bt601,bt709,bt601` | done 2026-12-11: VUI switched 0.07–0.08 s after each CLIENT, 30 fps, no problems; with the old laptop service it stays 709 and goes live as before |
| 9 | v2 PAUSE/RESUME (V2-PLAN M2.1): HELLO `"rev": 2` (`proto` stays 1); PAUSE → nothing encoded, camera and encoder session kept; RESUME → keyframe | `swift test`; `phoneprobe --pause 6 -t 25` | done 2026-12-11: 6 cycles, no frames while paused, keyframe 28–52 ms after RESUME; with the old laptop service it streams as before |
| 10 | v2 live indicator (V2-PLAN M2.2): thin red border between RESUME and PAUSE (always while connected to a rev-1 laptop), "Connected via USB" otherwise; dimmed line "● Live · tap to wake" / "Connected · tap to wake"; border and dimmed line pulse slowly (35–100% opacity, 4 s each way) against OLED burn-in | Firefox open/close ×10 through a dev service, watching the phone | done 2026-12-11 (user): border showed and pulsed with each open, gone after each PAUSE |
| 11 | v2 phone screen (V2-PLAN "The phone screen", M3 part): bottom bar (portrait) / right column (landscape) with a mic slot (empty until M5), status line and ⋯ menu; taps in the bar never flip. Menu sheet: Help (setup page, support) and About (version, logo, privacy, MIT, source); no switches. First-run line "First time? On your computer, open iceperch.com/linux" until the phone has ever connected, tap → card (large address, Share…, Copy link, Open on this phone); charging 10 s with nothing connecting → "Plugged into a computer? …". No dimming under the menu or card | on the phone, `-everConnected NO` (test launch argument), cable in the Mac | done 2026-12-11 (user): portrait and landscape, card buttons, menu, plugged-in hint after ~10 s, bar taps don't flip, dim/wake. The hint stays after Share (by design: it is the waiting status until a laptop connects). In landscape the status line sits at the bottom of the picture (the column has no room for text); the hint there is a button |
| 12 | v2 pairing (V2-PLAN M4, proto 2): `PhoneHandshake` in IceperchKit (pure; HELLO `{proto, app, id, nonce}` only, PAIR_REQ/KEY/REVEAL/OK, AUTH/AUTH_OK, REFUSED), `PairingStore` (Keychain, this device only), StreamServer: nothing but HELLO/PING/PONG before AUTH, unauthenticated peer dropped after 3 s, one prompt at a time, 3 s gap, 3 min prompt timeout (was 60 s; changed 2026-12-11 after the first real pairing cycled through four codes), proto 1 laptop detected (two silent closes in 10 s) → "Update Iceperch on the computer". Prompt in the bar (portrait) / centred card (landscape); no flip or dimming while it is up. Menu: Paired with + Forget | `swift test` (shared vectors with Python, handshake paths); phoneprobe `--no-key`, pairing, `--wrong-key`, `--pause`, `--matrix`, `--second-client`; Forget in the menu → `unknown` | done 2026-12-11 on the phone (user): HELLO only and dropped after 3.0 s; pairing codes matched (0133, 4266) and Pair worked; Cancel → declined; no flip while the prompt was up; AUTH-only connect 5 ms; wrong key refused; 4 pause cycles and 709/601 switches fine; Forget → refused `unknown`. With the laptop service (dev, /dev/video9): paired, live in Firefox; Forget → paired again. Against the installed open-beta service (proto 1): "Update Iceperch on the computer" (user, 2026-12-11) |
| 13 | Pairing review (2026-12-11, PAIRING.md "Review log"). Step 1: ids/hex checked on UTF-8 bytes (crash fix), limiter saved, 4 handshake places (first AUTH wins), AUTH deadline after PAIR_OK, tap tied to its prompt, "replaces" wording, mismatch messages expire, 4 KiB before AUTH, 6-digit code. Step 2: first failed AUTH answered with REFUSED and the connection kept for pairing; laptop answering and closing twice in 10 s → "Confirm on the computer" (⋯ → Help). Step 3: everything after AUTH_OK sealed (`TrafficSealer`/`TrafficOpener` in `Encryption.swift`, ChaCha20-Poly1305, PROTOCOL.md "Encryption"): `Client` seals at send time (FORMAT is counter 0), opens every message after AUTH before handling it, closes on any failure | `swift test` (44, sealed bytes match the Python vectors); phoneprobe `--abort-limit`, pairing, `--no-key`, `--wrong-key`, and every run checks the connection is sealed | steps 1–2 built 2026-12-11, step 3 2026-12-12; checked on the phone 2026-12-12: phoneprobe pairing (6-digit prompt fits), `--no-key`, `--wrong-key`, `--second-client`, `--pause`, `--matrix`, `--abort-limit`, all sealed; with the laptop: Forget → Pair click and `iceperch pair` (user) |

## Building (step 1 notes)

- Bundle id **`com.iceperch.webcam`** (was `dev.k7q2.phonecam`, then briefly `com.iceperch.app`, which the free signing team
  registered first and still holds; final once uploaded to App Store Connect). Signed with the paid team (ID in `ios/.team`). Display name "Iceperch".
- `ios/run.sh` builds for the plugged-in phone, installs and launches; `ios/run.sh build` builds only.
  It reads the signing team id from `ios/.team` (git-ignored, one line): the free personal team is tied to
  the user's Apple ID, so it stays out of the repo, which will be public.
- Build for the device (`-destination id=<udid>`), not `generic/platform=iOS`: with a free team only a
  device build registers the phone and gets a provisioning profile.
- Free signing, first time per Apple ID: the phone has to trust the developer certificate (Settings → General →
  VPN & Device Management) before the app will launch. Developer Mode must be on.
- The project uses Xcode's synchronized folder group: Swift files added under `ios/Iceperch/` build without
  project edits.
- App Store Connect: the explicit App ID `com.iceperch.webcam` was registered by hand (automatic signing used the
  paid team's wildcard profile, so the New App form's bundle-id list was empty); app record created 2026-12-10.
- Upload: `xcodebuild archive` (Release, `generic/platform=iOS`, team from `ios/.team`) then `-exportArchive`
  with method `app-store-connect`, destination `upload`, `-allowProvisioningUpdates` (uses the Xcode account).
  `ITSAppUsesNonExemptEncryption = NO`, kept after M4 step 3 started encrypting content (decided 2026-12-12,
  user). Why: every cryptographic operation goes through CryptoKit, part of iOS (X25519, HKDF, HMAC,
  ChaCha20-Poly1305), plus the Keychain; no third-party crypto library and no algorithm of our own. Apple
  puts "encryption limited to that within the Apple operating system" in the row that needs no
  documentation, and says to set the key to NO when only exempt encryption is used (developer.apple.com
  "Complying with Encryption Export Regulations" and App Store Connect Help "Export compliance documentation
  for encryption", read 2026-12-12). Revisit if a non-Apple crypto library (e.g. OpenSSL) or a custom
  algorithm is ever added: that moves the app to "standard algorithm not provided by the OS" (YES, French
  declaration if sold in France). Apple notes that exempt use "might" need a US year-end self-classification
  report; believed not to apply to mass-market apps since the 2021 rule change, but not verified. Build 0.1.0 (1) uploaded 2026-12-10; 0.1.0 (2) (phone screen) 2026-12-11. Bump `CURRENT_PROJECT_VERSION` right after every upload, so dev builds never share an uploaded build's number (2026-12-11: a dev build numbered 2 made TestFlight think build 2 was installed). The project now says 3: the next upload is 3.
  ExportOptions.plist (kept out of the repo, it names the team): `method` app-store-connect, `destination` upload,
  `teamID` from `ios/.team`, `signingStyle` automatic.
- `ios/Iceperch/PrivacyInfo.xcprivacy`: no tracking, no collected data types; the one required-reason API is
  UserDefaults (CA92.1: the app's own camera choice and test hooks). Re-check it when adding APIs on Apple's
  required-reason list (file timestamps, system boot time, disk space, active keyboards) or any SDK.

## Stream server (step 2 notes)

- `ios/IceperchKit` is a local Swift package with the PROTOCOL.md framing (`IceperchProtocol`): the app links
  it, and `cd ios/IceperchKit && swift test` runs its tests on the Mac in seconds (no simulator).
- `StreamServer` (Network.framework) listens on **loopback only** (`requiredInterfaceType = .loopback`).
  usbmuxd delivers the laptop's connection to the phone's loopback, so USB works, there is no Local Network
  prompt, and the stream is not reachable over Wi-Fi. Wi-Fi (after v1) needs its own listener (pairing and
  encryption already apply to every connection), plus `NSLocalNetworkUsageDescription`.
- The server runs only while the scene is active (iOS kills sockets in the background) and restarts on return.
- The phone drops a laptop it has not heard from for 4 s (the laptop PINGs every 1 s), so a cable pulled
  mid-connection cannot leave the one client slot taken.
- `ios/tools/phoneprobe` (Python 3.9+, uses `linux/iceperch/protocol.py` and `usbmux.py`) probes the app
  over the Mac's usbmuxd: HELLO, PING cadence, round trip, second-client refusal, and from step 3 the frames
  (Annex B, SPS/PPS before each IDR, keyframe gap, fps, Mbps; `-o out.h264` for ffplay/ffprobe).

## Capture + encode (step 3 notes)

- `CameraPipeline`: `builtInWideAngleCamera` (rear), `.inputPriority` with a 1920×1080 420v format at a fixed
  30 fps (non-binned preferred), `automaticallyConfiguresCaptureDeviceForWideColor = false` and
  `activeColorSpace = .sRGB` so frames are BT.709, stabilization off, no mirroring. Sensor orientation
  (landscape) for now; rotation is step 5.
- `VideoEncoder`: VideoToolbox with `EnableLowLatencyRateControl`, Constrained High (supported by low-latency
  mode, no B-frames), RealTime, no reordering, `MaxKeyFrameInterval` 60 / 2 s, AverageBitRate 25 Mbps,
  BT.709 tags, `ForceKeyFrame` on request. AVCC → Annex B with SPS/PPS before each IDR is
  `AnnexB.fromAVCC` in IceperchKit (tested). `pts_us` = the sample's host-clock time.
- Frames are encoded only while a laptop is connected; each connection starts with a forced IDR.
- AverageBitRate is a ceiling in practice: a still or dark scene came out at ~2.7 Mbps. Judge sharpness in
  step 4 before changing rate control.
- phoneprobe also parses the SPS (profile, size, VUI colour) and slice types, so ffmpeg is not needed on the Mac.
- Browser check on the laptop: `file://` does not get camera access, so serve the page:
  `cd linux && python3 -m http.server 8734 -d tools`, then open http://localhost:8734/camtest.html in Firefox.
  Checked 2026-12-08: crisp and responsive in low light.

## Orientation, flip, dimming (step 5 notes)

- `CameraPipeline` uses `AVCaptureDevice.RotationCoordinator` (physical orientation) and sets the video data
  output's `videoRotationAngle`, so buffers arrive upright. Portrait: a 3840×2160 format rotated to
  2160×3840, centre 16:9 strip (2160×1215) cut with a clean-aperture attachment and scaled to 1920×1080 by
  `VTPixelTransferSession` (`CropSourceToCleanAperture`). Landscape: a 1920×1080 format, used whole.
- The encoder always gets 1920×1080, so only FORMAT + a forced IDR mark a change (camera, mounting, or the
  same mounting turned 180°).
- Tap: when dimmed, wake; otherwise flip rear/front, remembered in `UserDefaults` ("camera").
- Dimming: after 20 s without a touch (10 s until 2026-12-11: too quick in use), a black overlay and screen brightness 0; restored on tap and as soon as the
  app starts to leave the foreground (`.inactive`: by `.background` iOS ignores the change, and the home
  screen stayed dim; fixed 2026-12-11).
- Hidden debug overrides (launch arguments, not settings): `-iceperchForceOrientation portrait|landscape`, and
  `-camera front|rear` (the remembered choice, from the argument domain). Pass them with
  `xcrun devicectl device process launch --console --device <udid> com.iceperch.webcam -- -camera front`
  (`--console` keeps the app attached; in zsh split a variable with `${=args}`).
- Remote testing without moving the cable: with the phone on the Linux laptop, the Mac still sees it over
  Wi-Fi ("available (paired)"): `ios/run.sh` installs and launches over the network, `devicectl` can send the
  app to the background (launch `com.apple.Preferences`) and back, and phoneprobe runs on the laptop over SSH.

## Backpressure (step 6 notes)

- `Client.sendFrame` counts frames handed to the connection but not yet taken by TCP (`contentProcessed`).
  Above 15 (0.5 s) it drops frames; once fewer than 3 are queued it asks for an IDR and sends nothing until
  it comes. Control messages are never dropped.
- The phone cannot see the usbmux and socket buffers downstream, and at the fixed USB bitrate one IDR is
  150–300 KB, so a 4 Mbit/s reader still sees ~1.5 s of lag, bounded. Using the PING round trip as a second
  signal made no difference. A truly slow link needs a lower bitrate: SPEC's adaptive Wi-Fi bitrate, after v1.
  USB is far faster than the stream, so this never triggers there in practice.
- `phoneprobe` reports frame age (capture → received, via the phone's PING clock) and `--slow MBPS`.

## Image quality and heat (step 7 notes)

- Every camera setup: continuous AF/AE/AWB, face-driven AE and AF on (the system default, made explicit),
  video HDR on wherever the format supports it (formats with HDR are preferred; output stays SDR BT.709),
  frame duration 1/30–1/24 s so dim rooms get longer exposures instead of gain, low-light boost off.
  The 14 Pro's 1080p and 4K 420v formats both support video HDR.
- Heat: `ProcessInfo.thermalState` "serious"/"critical" → `CameraPipeline.setHot(true)`: frames scaled to
  1280×720, the encoder rebuilt at 8 Mbps, FORMAT + IDR. Back to 1080p/25 Mbps at "fair"/"nominal". The
  laptop scales 720p back up, so the virtual camera never changes format (covered by Linux test_switching).
- Test hook: launch argument `-iceperchThermalCycle SECONDS` toggles hot/cool on a timer and ignores the real
  thermal state.

**Iceperch build checked (2026-12-10), paid team, `com.iceperch.webcam`, iOS 27.2.1:** the only Iceperch app on
the phone (old phonecam build removed). Icon fine in light, dark and tinted (set under home screen Edit →
Customize; the system Dark setting alone doesn't change icons) and at small sizes. Dimmed screen shows
"● Live · tap to wake"; one tap wakes without flipping. Live in Firefox on camtest.html through the hardened
service (30 fps, VA-API); side by side with the laptop's built-in camera, far sharper.

Open questions to settle with the user when they come up (don't guess): none at the moment.
