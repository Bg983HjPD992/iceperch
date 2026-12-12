# Iceperch — Spec

Source: "iPhone Webcam for Linux — Scope" doc, as of Nov 25, 2026. Keep the Decisions table current.

## Goal and design principles

Build a two-part tool: an iPhone app plus a Linux background service that turns an iPhone 14 Pro into a steady, sharp webcam for the Latitude 7420. You open the app, prop up the phone, and a camera appears in every video app with no further input.

**Principles**

- **No settings screen.** The app makes every image decision itself. A hidden debug view is fine; a user-facing control panel is not.
- **The camera never disappears.** The Linux side always shows a camera called "iPhone Camera", with a placeholder frame when no phone is connected. Browsers and meeting apps never lose the device mid-call.
- **Best connection wins, automatically.** USB when plugged in, Wi-Fi otherwise, switching without user input. v1 is USB only; Wi-Fi follows.
- **Steady beats clever.** Smooth, consistent exposure and focus beat a picture that is sharper but keeps pulsing.
- **One resolution, one format.** 1080p at 30 fps out of the virtual camera, always. Quality changes happen inside the stream, never in the format apps see.

**Out of scope for v1**

- Audio. Use the laptop mic or a headset.
- Effects: background blur, beauty filters, overlays. Meeting apps already do these.
- Windows or Mac clients, App Store release, other users.
- Bluetooth as a video link (see Connection).

## How it works

The phone does all the image work and serves a compressed stream. The laptop service receives it and keeps a virtual camera running full time, whether or not a phone is connected.

```
iPhone app                                   Linux laptop: iceperch service
-----------                                  ------------------------------
Rear or front camera                         Browser, Teams, Zoom
  (auto portrait crop, 24-30 fps)              (see an ordinary webcam)
        |                                              ^
Automatic image control                      Virtual camera: "iPhone Camera"
  (face exposure, HDR, heat step-down)         (v4l2loopback; placeholder if no phone)
        |                                              ^
Hardware H.264 encoder                       Decoder
  (low latency, bitrate set by the link)       (Intel VA-API, software fallback)
        |                                              ^
Stream server  ---- USB, 20-25 Mbps ---->    Receiver
  (skips frames    - - Wi-Fi, later - - ->     (finds phone via usbmuxd; Avahi later)
   when the link backs up)
```

Video runs down the phone, across the cable, and up through the laptop to your meeting apps. The virtual camera never goes away, so apps never lose it.

## Connection

Use USB as the primary link and Wi-Fi as the fallback, both carrying the same stream protocol. v1 ships USB only; Wi-Fi comes after. Bluetooth is out: it moves about 1–2 Mbps in practice, and a good 1080p stream needs 8–25 Mbps.

| Link | How it works | Bitrate target | Why |
| --- | --- | --- | --- |
| USB (primary) | The phone listens on a TCP port. Linux reaches it through Apple's USB channel (`usbmuxd`, via `libusbmuxd` or `iproxy`). This is the same method Camo and EpocCam use. | 20–25 Mbps, fixed | Highest quality, lowest lag, charges the phone, works on any network or none |
| Wi-Fi (fallback, after v1) | The phone advertises itself on the local network (Bonjour). The Linux service finds it through Avahi and connects. | 6–15 Mbps, adaptive | No cable, but depends on the network allowing device-to-device traffic |

**One protocol for both links.** The phone is always the server and the laptop always the client. The stream is H.264 frames, each with a small header (length, timestamp, keyframe flag), over TCP. One code path means one set of bugs. Details: `PROTOCOL.md`.

**Handling a congested link.** TCP never drops data, so a slow Wi-Fi moment turns into growing lag. The phone watches its send queue, and when frames back up it skips frames, lowers the bitrate, and sends a fresh keyframe. Lag stays bounded instead of creeping.

**Switching.** The Linux service prefers USB whenever a trusted iPhone is plugged in. It falls back to Wi-Fi when the cable comes out, and moves back when it returns. The virtual camera keeps running throughout.

**Pairing and security.**

- **USB:** the first time, the phone asks "Trust this computer?" That trust is the pairing.
- **Wi-Fi:** accepts only a laptop that has connected over USB at least once. That USB session hands over a shared key, and Wi-Fi connections must present it and are encrypted with it. Without this, anyone on the same network could view the camera.
- **Networks that block it:** guest and enterprise Wi-Fi often block device-to-device traffic, so Wi-Fi mode may simply not connect there. USB is the answer in those places.

## iPhone app

The app's job is to capture from the camera, let Apple's image processing do the heavy work, steer it toward faces, and hand off a clean, steady H.264 stream. It has one screen: a status line and a dimmed preview.

**Camera setup**

- **Cameras:** rear wide (1×) by default, front camera available. Each is used as a fixed physical camera, never Apple's combined multi-lens camera, which can jump to the macro or ultra-wide lens when you lean in and cause visible pops.
- **The one control:** tapping the preview flips between front and rear, and the app remembers your choice. That is the only control in the app.
- **Orientation, detected automatically:**
    - Landscape: capture 1080p and use the full frame.
    - Portrait: capture in 4K (2160×3840), cut a 16:9 strip from the middle (2160×1215), and scale it to 1920×1080. Full 1080p sharpness, but a narrower head-and-shoulders view (roughly 45° across instead of 75°) and a warmer phone.
- **Frame rate:** 30 fps, dropping to 24 fps in dim rooms. 60 fps is possible but not worth it. Meeting apps send at most 30 fps, and at 60 fps each frame gets half the light, so the picture is noisier indoors.
- **Output:** 1920×1080 landscape whatever the mounting. Stabilization off (it crops and adds lag on a mount). No mirroring; meeting apps mirror your self-view on their own.

**Automatic image quality (no user input)**

| Situation | What the app does |
| --- | --- |
| Normal room | Continuous autofocus, exposure and white balance: Apple's defaults, which are already better than any laptop webcam. |
| Face in frame | Turns on face-driven exposure and focus, so the face is correctly exposed even if the room isn't. |
| Window behind you | Video HDR on automatically where the camera mode supports it, plus face-driven exposure. This is the fix for the classic backlit silhouette. |
| Dim room | Lets exposure time stretch so frame rate can fall to 24 fps instead of raising sensor gain. Less noise, slightly softer motion. |
| Light pulsing or hunting | Uses Apple's built-in smoothing only. No extra exposure tweaking from the app, since adding a second control loop is what causes pulsing. |
| Phone getting hot | Watches the phone's temperature warnings. At "serious", drops to 720p and a lower bitrate; recovers when the phone cools down. |

**Encoding**

- Use the iPhone's hardware H.264 encoder in real-time, low-latency mode: no B-frames and a keyframe every 2 seconds, plus a keyframe on request.
- Choose H.264 over HEVC for v1, because H.264 has the low-latency bitrate control and is simplest to decode on Linux. HEVC can come later if the bitrate becomes a limit on Wi-Fi.
- Bitrate is fixed on USB and adaptive on Wi-Fi (see Connection).

**Staying alive**

- iOS suspends the camera when an app goes to the background or the screen locks. This is a hard platform limit, so the app must stay in the foreground with the screen on.
- Stop the screen from auto-locking, and dim it to minimum brightness with a black overlay after 20 seconds (10 s until 2026-12-11: too quick in use). Tapping the screen wakes the preview. The dark screen keeps one small line at the bottom, "● Live · tap to wake" while an app on the laptop is viewing ("Connected · tap to wake" in grey while the laptop has paused the phone), so the camera never looks off while it is on. While viewing, a thin red border runs round the screen, dimmed or not (v2). The border and the dimmed line fade slowly between full and ~35% opacity (4 s each way), so they don't burn into the OLED over a long call.
- Start the camera the moment the app opens. When no laptop is connected, show "Waiting for laptop"; once connected, show "Live via USB" or "Live via Wi-Fi" while an app on the laptop is viewing, and "Connected via USB" while the laptop has paused the phone because nobody is (v2, PROTOCOL.md "Pause": the phone then encodes nothing but keeps the camera running, so video is back in under 1 s).
- Keep the phone on a charger for long calls. USB mode charges it automatically.

## Laptop side

A small background service, `iceperch`, starts at login and owns the virtual camera full time. That fixes the problem where browsers only see a v4l2loopback camera while something is already writing video to it.

**What it does**

1. Creates one v4l2loopback device named "iPhone Camera" with `exclusive_caps=1`, set up once in `/etc/modprobe.d/`.
2. Immediately writes a placeholder frame to it at 30 fps: the penguin-on-the-ice artwork reading "Waiting for iPhone… Plug it in and open Iceperch." (`brand/placeholder-1920x1080.png`, shipped in the package as `linux/iceperch/placeholder.png`, decoded once and converted to the fixed 1920×1080 YUY2 output with the same BT.601 values as live video). To every app, the camera always exists.
3. Watches for the phone: `usbmuxd` reports a trusted iPhone plugged in (Avahi on Wi-Fi, after v1). It connects to whichever is available, preferring USB.
4. Decodes the H.264 stream using the laptop's Intel graphics hardware (VA-API on the 11th-gen Iris Xe), falling back to software decoding. It converts to one fixed format and writes frames to the camera.
5. On a dropped connection: holds the last good frame for 2 seconds, then switches to the placeholder, keeps reconnecting, and resumes. Video apps never notice.

**Implementation**

- Python service orchestrating a GStreamer pipeline: `appsrc → h264parse → vah264dec (or avdec_h264) → videoconvert → v4l2sink`. Python handles discovery, reconnection and switching; GStreamer handles video.
- Output format fixed at 1920×1080, 30 fps, YUYV. That is the format meeting apps and browsers accept most reliably.
- If the phone drops to 720p when it gets hot, the service scales back up to 1080p, so the camera's format never changes.
- Runs as a systemd user service. Install puts the modprobe config, the service file and a `usbmuxd` dependency in place.
- One command for checking on it, `iceperch status`, showing the link, bitrate, frame rate, lag and drops. No tray icon and no window.

**Lag target.** From camera to screen, aim for under 150 ms on USB and under 250 ms on Wi-Fi. Audio comes from the laptop, so much more than that makes your lips visibly trail your voice.

## Build and install

The iPhone app has to be built, signed and installed from the Mac. Everything on the Linux side can be built anywhere.

- **Mac requirements:** current Xcode (27) needs an Apple silicon Mac running macOS Tahoe 26.6 or later. An Intel Mac can't install apps on an iPhone running iOS 27.
- **Signing:** with a free Apple ID, the app works for 7 days and then has to be reinstalled from the Mac. A $99/yr Apple Developer account extends that to a year. Start free; pay once it proves worth using daily.
- **Permissions the app declares:** camera, plus local network access with its Bonjour service name, for Wi-Fi discovery (after v1).
- **Working remotely:** once the Mac is set up, you can SSH into it and build and install with `xcodebuild` while the phone stays plugged into the Mac. That lets a coding agent work on the Swift code without you sitting at the Mac.
- **Splitting the work:** the Linux service is a good fit for the homelab coding setup. The Swift app is smaller (a few hundred lines), but every change needs a build on the Mac and a test on the phone, so expect more manual time there.

## Milestones

The build runs in four steps, and each one ends with a test you can run in a few minutes. Milestone 1 is the go/no-go point: if a wired stream doesn't clearly beat Iriun, stop there.

1. **Wired proof of concept.** The iPhone app captures, encodes and serves the stream over USB. On the laptop, `iproxy` plus a single GStreamer command feeds v4l2loopback.
    - Test: with the phone in portrait, a meeting preview shows 1080p30 that is visibly sharper and steadier than Iriun, side by side in the same light.
    - Test: a clap on camera shows under 150 ms lag (film the laptop screen and the clap with a second phone).
2. **Always-on laptop service.** `iceperch` runs as a systemd user service, with the placeholder frame, automatic reconnection and hardware decoding.
    - Test: with a meeting open, unplug and replug the phone 5 times. The meeting never loses the camera, and video comes back within 3 seconds each time.
    - Test: from a cold boot, open the app and plug in, touching nothing on the laptop. The video is live in the browser.
3. **Automatic image quality.** Face-driven exposure and focus, HDR, low-light frame rate and heat step-down.
    - Test: with a bright window directly behind you, your face is properly exposed, not a silhouette.
    - Test: in a room lit by one lamp, the image is clean, not grainy, on the rear camera and acceptable on the front.
    - Test: 60 minutes of continuous streaming on the charger with no thermal warning, or a clean drop to 720p and recovery if one occurs.
4. **Wi-Fi (after v1).** Bonjour discovery, the USB-paired key, encryption, adaptive bitrate and automatic USB/Wi-Fi switching.
    - Test: on home Wi-Fi, 30 minutes with no visible freezes longer than 1 second.
    - Test: pulling the cable mid-call switches to Wi-Fi within 3 seconds, and plugging back in returns to USB.
    - Test: a second laptop that never paired over USB cannot connect.

Note: the Linux half of milestone 2 is being built first, against `linux/tools/fakephone`, while the Mac is unavailable.

## Decisions

| Question | Decision | Notes |
| --- | --- | --- |
| Mounting orientation | Portrait and landscape, detected automatically | Portrait crops from 4K, so it keeps full 1080p but narrows the view and warms the phone. |
| Cameras | Rear by default, front available with one tap | The front camera is noticeably noisier in dim light. |
| Wi-Fi | After v1 | v1 is USB only. Milestone 4 moves to a later version. |
| Apple Developer account | Not yet | Free signing: reinstall from the Mac every 7 days. Revisit once it's used daily. |
| Audio | Out of scope | Headphones handle audio. |
| Name | Iceperch | |
| Placeholder/live switching (Linux) | One pipeline; `compositor force-live` with the placeholder on the bottom pad and a long-lived live lane (funnel → GPU colour conversion) on the pad above it. Only the decoder is created per phone connection, on a funnel request pad | Output is clocked at 30 fps whatever the phone does. The lane pad repeats its last frame, which gives the 2 s hold; its alpha then goes to 0. Colorimetry is pinned on every input so the sink caps never change. Prototyped and tested 2026-11-25; the converter moved out of the per-connection bin on 2026-12-08 because GStreamer 1.24's VA plugin leaks fds per start. Details in `linux/PLAN.md`. |
| Hold timing (Linux) | Placeholder returns 2 s after the last *decoded* frame, whatever the cause (clean close, stall, decoder failure) | Stops a silent stall from freezing the picture for the 2 s liveness timeout plus another 2 s hold. |
| Colour (Linux) | Live video reaches the virtual camera as BT.601 limited-range values: the phone's BT.709 HD stream is converted on the laptop (GPU on the VA path), and the device is labelled bt601 where v4l2loopback allows it | Measured: browsers ignore the label; Firefox (the meeting browser) displays the camera as BT.601, Chrome as BT.709, so one must be favoured. Firefox is now exact (every patch within 2 units); Chrome shows saturated colours ~10% off. The phone keeps sending standard BT.709, so PROTOCOL.md is unchanged. 2026-11-25. |
