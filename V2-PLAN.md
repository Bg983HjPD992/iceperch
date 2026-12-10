# Iceperch v2 — Plan

Written 2026-12-09, after v1 (USB only) was finished and tested on the Latitude 7420 with an iPhone 14 Pro.
The goal is a version good enough to hand to strangers: it works on Linux machines other than the one it
was built on, and it does more without adding a single setting.

The product rules in CLAUDE.md still hold. Every feature below either decides something automatically or
removes a step for the user. Nothing here adds a control.

## Who it is for

- **The owner's own case:** a capable older desktop bought used, whose built-in camera is poor. It is not
  the Latitude, so v2 has to run on hardware it wasn't developed on (GPU and distro unknown so far).
- **Everyone else:** Linux users with an iPhone who need a better camera than the one they have, or a camera
  for a desktop that has none. They install from the App Store and one Linux package, and never read docs.

## Releases

| Release | Contents | Who sees it |
|---|---|---|
| **1.1** (M1–M3) | Runs on other machines, pauses when idle, Live indicator, notifications, `iceperch doctor`, packages | The owner, plus a TestFlight beta of 5–20 people |
| **2.0** (M4–M6) | Wi-Fi, phone microphone, automatic framing and lens choice | Public launch (see ROLLOUT.md) |

Nothing goes public before 2.0 passes the M7 checks. 1.1 is a private beta whose job is to find hardware
and distros the owner doesn't have.

## Milestones

Each milestone ends with tests that take a few minutes, as in v1. Linux features get a fakephone test,
iOS features a phoneprobe check, and anything visible gets a real browser check (Firefox first).

### M1 — Runs on other machines

v1 assumes Ubuntu 24.04, Intel graphics and v4l2loopback 0.15.3. That covers one laptop.

- **Decoding:** pick the decoder at startup, in this order: VA-API (Intel, AMD), `nvh264dec` (NVIDIA with
  the proprietary driver), software. Record the choice in `iceperch status`. The GPU 709→601 colour step
  needs a matching path on each (or a software conversion that stays under ~30% of a core).
- **v4l2loopback:** handle 0.12 (Debian, older Ubuntu, Mint), 0.13+ and the module missing entirely, with a
  clear message in each case. Never break another app's loopback device.
- **usbmuxd:** check it is installed and running from udev on Fedora and Arch as well as Ubuntu.
- **Desktops:** no battery or lid, and the phone may sit further away; nothing in the service should assume
  a laptop.
- Test: the full v1 test suite plus a browser check on (a) the owner's desktop, (b) one AMD machine or VM
  with GPU passthrough, (c) Fedora and Arch in VMs with software decoding. Fill in a support table in the
  README from the results.

### M2 — Usability

1. **Pause when nobody is watching.** The service sees when an app opens and closes the virtual camera (to
   check: how v4l2loopback 0.13+ reports readers; fall back to watching for open fds on the device). With
   no reader for 10 s it sends a new `PAUSE` message; the phone stops encoding, keeps the camera warm, and
   dims. An app opening the camera sends `RESUME`, and the phone starts with an IDR. Target: live video in
   under 1 s from the app opening the camera.
   PROTOCOL.md change (both sides in one commit, version bump in HELLO).
2. **Live indicator on the phone.** A thin red border while a laptop app is actually viewing (between
   RESUME and PAUSE), a neutral "Connected" line otherwise. No new controls.
3. **Desktop notifications** (via `notify-send` / the freedesktop D-Bus API, ignored if unavailable): phone
   connected, phone disconnected (only if it was live), "phone is hot, dropped to 720p". Rate-limited.
4. **`iceperch doctor`:** walks the chain and says in plain words what is wrong and what to type: module
   loaded, device label, usbmuxd, phone seen, phone trusted, app open, decoder, a reader open, frames
   arriving. Exit code 0 when everything is fine.
5. **Colour for every browser.** Today live video is converted to BT.601 because Firefox treats the device
   that way, so Chrome is ~10% off. First measure Chrome, Chromium, Zoom's native app and OBS with the
   patch test. Then either find one conversion acceptable to all, or choose per reader (the reader's process
   name is visible when it opens the device). Pick the simplest option that keeps Firefox within 2 units.
- Test: open and close the camera in Firefox 10 times: the phone pauses and resumes each time, video in
  < 1 s, the indicator matches. `iceperch doctor` reports correctly with each link in the chain broken in turn.

### M3 — Packaging and the App Store

- **Linux packages:** a `.deb` (GitHub Releases, then a Launchpad PPA), an Arch AUR package and a Fedora
  COPR repository. Each one declares its dependencies, installs the modprobe config and the user service,
  and starts it on first login. `install.sh` stays for everything else.
- **iPhone:** join the Apple Developer Program ($99/yr), move signing off the free team, then TestFlight.
  App Store review notes explain the companion Linux service and give a reviewer a way to see it work
  (a short screen recording, since reviewers have no Linux machine).
- App Store listing: the name may not contain "iPhone"; mention Linux in the subtitle and keywords.
- PRIVACY.md is already written; add the local-network permission for M4.
- Test: install from each package on a clean VM; a TestFlight build installed by someone without a Mac
  works with a packaged service on their machine.

**1.1 ships here** as a TestFlight beta plus GitHub pre-release packages.

### M4 — Wi-Fi

As in SPEC.md milestone 4. Details to settle at the start of the milestone and record in PROTOCOL.md:

- **Pairing:** on the first USB session the laptop asks for a key (`PAIR_REQ`); the phone generates a
  32-byte key, stores it in the Keychain against the laptop's id, and returns it. The laptop keeps it in
  `~/.config/iceperch/` (0600). The phone shows "Paired with <hostname>"; a long press on that line
  forgets all laptops (the one exception to "no controls", and only under the status line).
- **Discovery:** the phone advertises `_iceperch._tcp` with Bonjour; the laptop browses with Avahi
  (`python-zeroconf` or `avahi-browse`). `NSLocalNetworkUsageDescription` and `NSBonjourServices` in the
  app. iOS shows its local-network prompt once.
- **Encryption:** the Wi-Fi listener accepts only a connection that proves it holds the key (challenge and
  response with HMAC), then every message is sealed with ChaCha20-Poly1305 using a per-session key derived
  with HKDF from the pairing key and both sides' nonces. CryptoKit on the phone, `cryptography` on Linux.
  USB stays unencrypted (it never leaves the cable). Have this part reviewed before shipping.
- **Adaptive bitrate (the hardest part):** the phone changes `AverageBitRate` on the fly between 4 and
  15 Mbps from send-queue depth and the PING round trip: drop fast (halve), climb slowly (+1 Mbps every few
  seconds of a clear queue). Step 6's frame dropping remains the backstop. Tune on real networks.
- **Switching:** the laptop prefers USB. The phone keeps one live client but lets a USB connection from the
  paired laptop replace a Wi-Fi one. The Linux side already switches inputs without losing the camera.
- **Status:** "Live via Wi-Fi" on the phone; link, bitrate and a weak-network hint in `iceperch status` and
  `doctor` (including "this network blocks device-to-device traffic").
- **Battery and heat:** on Wi-Fi the phone isn't charging. Show the battery level in `iceperch status`;
  notify at 20%.
- Tests: SPEC's three (30 min on home Wi-Fi with no freeze over 1 s; cable pulled mid-call → Wi-Fi within
  3 s and back; an unpaired laptop refused) plus `tc netem` runs on Linux (100 ms jitter, 2% loss, a 5 Mbps
  cap): lag stays under 250 ms in normal conditions and bounded under the bad ones.

### M5 — Phone microphone

- A second virtual device, **"iPhone Microphone"**, provided by a PipeWire node the service creates (falls
  back to a PulseAudio null sink plus monitor source). It is just one more input in the meeting app's
  microphone list, so there is no setting: the user picks it there or doesn't.
- The phone captures 48 kHz mono with voice processing (echo cancellation and noise suppression from
  `AVAudioSession` `.voiceChat`), encodes Opus (or AAC-ELD if Opus is awkward on iOS), and sends 20 ms
  packets as a new `AUDIO` message on the same connection.
- Sync: audio and video share the phone's capture clock. The laptop delays audio to match video (video is
  the slower path), aiming for lips within ±40 ms.
- Audio runs only while something reads the microphone (same pause logic as M2).
- Test: the clap test now checks sync as well as lag; 30 min in a Firefox call with no drift.

### M6 — Automatic framing and lens choice

- **Framing:** use the Vision face rectangles (already used for exposure) to crop a 16:9 window from the 4K
  capture so the face sits about a third from the top at a steady size. Move slowly (a few seconds to settle,
  no reaction to small movements), and with no face for 3 s ease back to the full frame. Works in both
  mountings; in landscape this needs 4K capture too, so watch heat and fall back to the full frame on "serious".
- **Lens choice:** at the start of each session, from face size and distance: ultra-wide when the face is
  very large (phone close on a desk), 2× crop of the main sensor when very small (phone across the room),
  main lens otherwise. Never change lens mid-session.
- Test: walk side to side in front of the camera, the frame follows smoothly without pumping; phone 40 cm
  and 3 m away each pick the expected lens; 60 min with framing on stays out of "serious" heat on the charger.

### M7 — Release checks for 2.0

- All tests from v1 and M1–M6 pass on the support table's machines.
- A clean-install walkthrough by someone who has never seen the project, using only the README and the
  App Store page, with no help.
- A week of the owner's daily use on the desktop with no reinstall, no `iceperch` command typed and no
  surprises.
- Then follow ROLLOUT.md.

## Not in v2

Background blur and effects, any exposure, zoom or white-balance controls, several phones at once, recording,
Windows and macOS clients, Android phones.

## Open questions for the owner

- The desktop's GPU, distro and kernel (sets M1's first target).
- The new name (see ROLLOUT.md): the app, the command, the virtual device label ("iPhone Camera" stays as
  the device name either way, since it describes the hardware), the bundle id, the repo.
- Whether the beta should be open (a public TestFlight link) or invitation only.
