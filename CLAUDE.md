# Iceperch

Turns an iPhone 14 Pro into a simple, fire-and-forget webcam for an Ubuntu laptop (Dell Latitude 7420,
Intel Iris Xe). Two parts: an iOS app (`ios/`) that captures, encodes and serves H.264, and a Linux
user service (`linux/`) that receives it and feeds a v4l2loopback virtual camera.

- Full design: `SPEC.md` (exported from the scope doc). Read it before changing behaviour.
- Wire contract: `PROTOCOL.md`. Both sides must match it; change it only with both sides in the same commit.

## Product rules (don't break these)

- No settings. In v1 the only control in the app is tap-to-flip front/rear. V2-PLAN.md adds exactly three, each
  argued there: the mic button, the menu button (paired laptops, Pro, help, about; no behaviour switches) and
  the pairing prompt that appears only when a laptop asks. They live in a bottom bar (portrait) / right-hand
  column (landscape); everywhere else a tap flips. Layout in V2-PLAN.md "The phone screen". Don't add others. The Linux side has no UI beyond `iceperch status` (and `iceperch doctor`, M1).
- Wi-Fi is the only Pro feature (a $0.99 one-time unlock on the phone). Never gate anything on the Linux side,
  and never watermark, cap or nag the free version.
- The virtual camera "iPhone Camera" always exists and always produces frames (placeholder when no phone).
  Video apps must never lose the device.
- Output to v4l2loopback is fixed: 1920×1080, 30 fps, YUYV. Never renegotiate the sink format at runtime.
- v1 is USB only (usbmuxd). Wi-Fi, audio and multi-client are out of scope for v1 (V2-PLAN.md schedules
  pairing and the microphone for 1.1, Wi-Fi for 2.0). Audio is never sent to an unpaired peer.

## Repo layout

```
README.md  LICENSE  PRIVACY.md  SPEC.md  PROTOCOL.md  CLAUDE.md
linux/
  iceperch/        Python package: service, receiver, pipeline, status socket
  tools/fakephone  test sender implementing the phone side of PROTOCOL.md
  install/         modprobe config, systemd user unit, install.sh
  tests/
docs/              iceperch.com (GitHub Pages; plain HTML/CSS; privacy page mirrors PRIVACY.md)
ios/               iOS app (built on the Mac only); see ios/PLAN.md
  Iceperch.xcodeproj, Iceperch/  Xcode project and app sources (synchronized folder)
  IceperchKit/     Swift package: PROTOCOL.md framing, `swift test` on the Mac
  tools/phoneprobe checks the app's stream over USB from the Mac
  run.sh           build + install + launch on the plugged-in iPhone
```

## Linux side

- Ubuntu 24.04, Python 3.12, GStreamer 1.x via PyGObject (`gi.repository.Gst`).
- Decode: chosen at startup, `vah264dec` (VA-API) → `nvh264dec` (NVIDIA) → `avdec_h264`; a GPU decoder that fails
  falls back to software for the run. `iceperch status`/`doctor` show the choice and why.
- The sink must stay open across phone connects/disconnects: build ONE long-lived pipeline that
  switches between a placeholder source and the live decode branch (e.g. `input-selector` or
  `compositor`), rather than tearing down `v4l2sink`. This is the main technical risk; prototype it first.
- On disconnect: hold the last live frame 2 s, then placeholder; reconnect with backoff.
- Runs as a systemd **user** service. `iceperch status` talks to it over a Unix socket. With several users
  logged in, only the active session's service holds the camera and the phone; the others stand by.
- v4l2loopback: `options v4l2loopback exclusive_caps=1 card_label="iPhone Camera" devices=1`.
  `exclusive_caps=1` is required for Chrome; it also means browsers only see the device while a
  producer is writing, which is why the placeholder must run from service start.
- Machine notes: Iriun Webcam is currently installed and ships its own
  `/etc/modprobe.d/iriunwebcam-options.conf` (card_label "Iriun Webcam"). `install.sh` must detect
  and report that conflict, not silently delete it. Secure Boot lockdown is off, so DKMS modules load unsigned.
- Develop and test without the phone using `linux/tools/fakephone` + `--connect tcp://127.0.0.1:7341`.

## iOS side (Mac only)

- Xcode 27 on Apple silicon; free Apple ID signing for now (app expires after 7 days; reinstall).
- AVFoundation: physical wide-angle cameras only (never the virtual multi-lens device), stabilization off,
  face-driven AE/AF, automatic video HDR, 24–30 fps, portrait = 4K capture + centre 16:9 crop.
- VideoToolbox H.264, real-time, low-latency rate control, no frame reordering. Convert AVCC → Annex B
  and prepend SPS/PPS to every IDR (see PROTOCOL.md).
- Foreground only (iOS stops the camera in background): disable idle timer, dim screen after 10 s.

## Git and machines

- Remote `origin` = the user's private Forgejo (see `git remote -v`), branch `main`. It will be open-sourced
  on GitHub (MIT). Keep personal details (names, emails, hostnames, IPs, signing team IDs) out of the repo.
- Commit identity: `seamas <74572050+Bg983HjPD992@users.noreply.github.com>` only. Never the personal
  email (the global git config holds it). In a fresh clone, set it repo-locally and check
  `git config user.email` before the first commit. Pushing to Forgejo is fine.
- Linux work happens on the Latitude (the iPhone is plugged in there to test video). iOS work happens on the
  Mac. Status: `linux/PLAN.md`, `ios/PLAN.md`. Handoff notes: `HANDOFF.md`.
- Firefox is the user's meeting browser (Zoom/Teams run in it), so browser checks go Firefox first.

## Working rules

- Small commits, one milestone step at a time; update SPEC.md decisions if behaviour changes.
- Every Linux feature gets a test that runs against fakephone. No feature is done until it has been
  checked in a real browser camera test page.
