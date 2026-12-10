# Handoff: Linux laptop → Mac (2026-12-07)

The Linux side of Iceperch is done and tested. The iOS app is next and needs the Mac. This file has the
project's state to date, the Mac setup, and the prompt that starts a Claude Code session there.

## Where the project stands

**Done (Linux laptop, all in `linux/`, 38 tests passing):**

- **Always-on virtual camera "iPhone Camera".** One GStreamer pipeline that never stops: placeholder
  ("iPhone not connected") ⇄ live video through a `compositor`. It always writes 1920×1080 YUYV at 30 fps.
  On disconnect it holds the last frame 2 s, then shows the placeholder. Browsers never lose the device
  (checked over 5 unplug/replug cycles).
- **Decoding:** VA-API on the GPU (~14–21% of a core live), with a software fallback.
- **Receiver:** PROTOCOL.md client with keyframe gate, KEYFRAME_REQ, PING/PONG round trip, 2 s liveness
  and reconnect within 1 s.
- **USB:** a stdlib usbmuxd client. It sees the phone being plugged in and connects to port 7341. Checked
  against the real iPhone 14 Pro: it reports "iPhone plugged in, but the Iceperch app is not open".
- **`iceperch status`:** mode, fps, Mbps, round trip, drops, decoder and module version.
- **`install.sh`:** module config and a systemd user service. It switched the machine from Iriun's
  v4l2loopback 0.12 to the kernel's 0.15.3, which fixes a second camera app ending the first one's video.
  Iriun's config was renamed, not deleted, and `--uninstall` restores it.
- **Firefox fixes:** colour is converted to BT.601 because Firefox decodes the camera that way, and frames
  are stamped with CLOCK_MONOTONIC (Firefox froze after ~15 s without it).

**Not done:**

- The iOS app: everything in `ios/PLAN.md`.
- On the Mac: build, check the icon in light/dark/tinted, then optionally rename the target/folders/PhonecamKit
  to Iceperch. (2026-12-10: the project was renamed to Iceperch; display name "Iceperch", bundle id
  `com.iceperch.webcam` (first `com.iceperch.app`, held by the free team). The Xcode project, target, `ios/phonecam/` folder and `PhonecamKit` kept their names so
  the Mac build doesn't break. The new bundle id installs as a new app: delete the old "phonecam" one.)
- Linux step 7's reboot check: after the next reboot, confirm the camera and service come back by themselves
  (`iceperch status`), then open the camera in Firefox. Do this on the Linux laptop, in that session.
- Things that need the real stream: lag (< 150 ms target), sharpness vs Iriun, the cold-boot test, and Firefox
  frame rate on an idle machine.

**Key decisions (details in SPEC.md's Decisions table):** USB only for v1. The phone is the server on port
7341 and the laptop the client. H.264 Annex B with SPS/PPS before every IDR and no B-frames. The phone sends
standard BT.709 and the laptop does the colour conversion. No settings anywhere; the only control is
tap-to-flip.

## Mac setup (you, once)

1. Xcode 27 installed and opened once; sign in with your Apple ID (Settings → Accounts).
2. iPhone: plug into the Mac, tap Trust, and turn on **Developer Mode** (Settings → Privacy & Security). It
   appears after Xcode has seen the phone; the phone restarts.
3. Forgejo access: create an SSH key on the Mac (`ssh-keygen -t ed25519`) and add the public key in Forgejo
   (Settings → SSH Keys). Check `ssh -T git@<forgejo-host>`.
4. Clone and set the commit identity (never the personal email):
   ```
   git clone ssh://git@<forgejo-host>/seamas/phonecam.git ~/phonecam
   cd ~/phonecam
   git config user.name seamas
   git config user.email 74572050+Bg983HjPD992@users.noreply.github.com
   ```
5. Optional, for stream checks on the Mac: `brew install ffmpeg` (for `ffplay`/`ffprobe`).
6. Install Claude Code on the Mac, `cd ~/phonecam`, run `claude`, and paste the prompt below.

## Kickoff prompt for the Mac session

```
This repo is Iceperch: an iPhone 14 Pro as a webcam for an Ubuntu laptop. The Linux side is finished and
tested on the laptop; you're on the Mac to build the iOS app. Read CLAUDE.md, SPEC.md, PROTOCOL.md,
HANDOFF.md and ios/PLAN.md first. PROTOCOL.md is the contract and the Linux side already implements it.
linux/tools/fakephone is a working reference for the phone side.

Start with ios/PLAN.md step 1 (Xcode project, free Apple ID signing, build and install from the command
line), then step 2 (the TCP server on port 7341 plus tools/phoneprobe, so you can check the stream from the
Mac over usbmuxd). Before creating the project, ask me for the bundle id prefix. Check the Xcode version,
signing team and that the phone shows up (xcrun devicectl list devices) before writing code.

Rules: commit with the repo-local noreply identity only (check git config user.email first). Small commits,
one step at a time. Update ios/PLAN.md's Steps table as you go and push to origin. I test video on the Linux
laptop: when a step needs that, tell me exactly what to check there.
```
