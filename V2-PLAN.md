# Iceperch v2 — Plan

Written 2026-12-09, after v1 (USB only) was finished and tested on the Latitude 7420 with an iPhone 14 Pro.
The goal is a version good enough to hand to strangers: it works on Linux machines other than the one it
was built on, and it does more without adding a single setting.

Revised 2026-12-10 after the security review of v1 and the decision to add a Pro tier:

- **Pairing moves out of the Wi-Fi milestone, into 1.1, and covers USB too.** The review found that the phone's
  port has no authentication, so another app on the same phone could read the stream. That is tolerable
  for camera-only v1 (and is stated in PRIVACY.md) but not once a microphone exists.
- **The microphone is free for everyone**, on USB and Wi-Fi, and has an on/off switch on the phone.
- **Wi-Fi is the Pro feature**: a one-time unlock in the iPhone app. Everything else stays free.

The product rules in CLAUDE.md still hold. Every feature below either decides something automatically or
removes a step for the user. v2 adds exactly three controls, each because the alternative is worse: a
microphone switch (M5), a menu button (M4) and a pairing prompt that appears only when a laptop asks
(M4). None of them changes how the camera behaves. Layout: see "The phone screen" below.

## Who it is for

- **The owner's own case:** a capable older desktop bought used, whose built-in camera is poor. It is not
  the Latitude, so v2 has to run on hardware it wasn't developed on (GPU and distro unknown so far).
- **Everyone else:** Linux users with an iPhone who need a better camera than the one they have, or a camera
  for a desktop that has none. They install from the App Store and one Linux package, and never read docs.

## Releases

| Release | Contents | Who sees it |
|---|---|---|
| **1.1** (M1–M5) | Runs on other machines, pauses when idle, Live indicator, notifications, `iceperch doctor`, packages, pairing, phone microphone over USB | The owner, plus a TestFlight beta of 5–20 people |
| **2.0** (M6–M7) | Wi-Fi (Pro, with a free trial), automatic framing and lens choice | Public launch (see ROLLOUT.md) |

Decided 2026-12-10: the microphone goes into the 1.1 beta over USB, to get feedback from real calls
(echo, sync, the switch) before Wi-Fi exists. Pairing comes with it, since audio is never sent unpaired.

What is free and what is Pro in 2.0:

| | Free | Pro (one-time unlock) |
|---|---|---|
| Camera over USB, 1080p, both cameras, portrait or landscape | yes | yes |
| Pairing and the authenticated connection | yes | yes |
| Phone microphone (USB) | yes | yes |
| Automatic framing and lens choice | yes | yes |
| Camera and microphone over Wi-Fi, automatic USB/Wi-Fi switching | no | yes |

The free version must never feel cut down: nothing is watermarked, capped or nagged. Pro is offered in one
place only (see M6).

Nothing goes public before 2.0 passes the M8 checks. 1.1 is a private beta whose job is to find hardware
and distros the owner doesn't have.

## The phone screen (from 1.1)

Decided 2026-12-10. The same pattern as Apple's Camera app: controls in a bar along the bottom in portrait
and down the right-hand side in landscape; everywhere else, a tap flips front/rear.

```
Portrait                          Landscape (island side varies)
┌─────────────────────┐          ┌──────────────────────────┬─────┐
│                     │          │                          │[mic]│
│   tap: flip camera  │          │     tap: flip camera     │     │
│                     │          │  (pairing card appears   │dead │
│                     │          │   centred when needed)   │     │
├─────────────────────┤          │                          │ [⋯] │
│[mic] Live·front [⋯] │          └──────────────────────────┴─────┘
│      (or Pair 4821) │
└─────────────────────┘
```

- **Portrait bar:** mic on the left, the status line in the centre, the menu on the right. The centre slot
  turns into the pairing prompt ("Pair with <hostname>? Code 4821", Pair / Cancel) only while a request is
  waiting.
- **Landscape column**, on the right: mic at the top, menu at the bottom, dead space between. The Dynamic
  Island sits mid-way along one short edge (which one depends on the rotation), so the pairing prompt is a
  centred card in landscape, not a slot in the column.
- **Sizes:** visible buttons 44–50 pt, touch areas about 60 pt (Apple's minimum is 44×44). The bar is the safe
  area plus about 70 pt. Taps in the bar outside a button do nothing, so a slightly-off tap never flips the
  camera or switches the mic. The flip area is roughly 80–85% of the screen.
- **Safe areas:** lay the bar out inside the safe area (SwiftUI's default; don't override it), so a swipe up
  from the home indicator can never hit the mic.
- **Stands:** desk stands often have a lip along the bottom edge, and clamps grip it. Keep the buttons clear
  of the very edge, and ask beta testers whether anything was hidden by their stand.
- **While the pairing prompt is shown,** tap-to-flip is paused, so a stray tap can't do anything.
- **Dimmed:** the bar hides and the first tap anywhere only wakes the screen. The bottom line still reads
  "● Live · tap to wake" while video goes out, with a mic icon added while the mic is on (an indicator only,
  not a button).
- **The menu** (⋯) opens a plain sheet. It holds no switches that change behaviour; resolution, frame rate,
  dim delay and similar never go here, or it becomes a settings screen.
  - *Paired with:* the laptop names, and Forget.
  - *Iceperch Pro* (M6): free / trial with time left / Pro; Try, Buy, and Restore purchase.
  - *Help:* "Set up your computer" (iceperch.com/linux: a first-time App Store user sees "waiting for
    laptop" and needs this) and "Something not working?" (`iceperch doctor`, GitHub issues).
- **First run:** until the phone has ever connected to a laptop, the waiting status reads "First time? On your
  computer, open iceperch.com/linux". Tapping that line (it is in the bar, so the tap never flips the camera) opens a
  small card, because the page is needed on the computer, not the phone:
  - the address in large type, to read off and type;
  - **Share…** (the iOS share sheet: mailing it to yourself is the usual way to get it onto the laptop);
  - **Copy link**;
  - **Open on this phone**, to read the steps on the phone while working on the computer.
  A tap outside closes it. No AirDrop (doesn't reach Linux) and no QR code (the laptop can't scan it).
- **Plugged in, nothing connecting:** if the phone has never connected to a laptop, and it starts charging
  (`UIDevice` battery state) with no laptop connecting within ~10 s, the waiting line becomes "Plugged into a
  computer? Set up Iceperch on it: iceperch.com/linux", with the same tap-for-card. A wall charger looks the
  same, so the wording covers both. It only ever appears inside the open app (iOS gives Iceperch no
  background time, so nothing pops up when the phone is charged with the app closed), and never again once
  the phone has connected to a laptop.
  - *About:* version, "Logo drawn by the developer's kid", open-source licences, privacy policy.

The menu, Help and About can come with the first TestFlight build (M3); pairing and Forget arrive in M4,
the mic button in M5, the Pro entry in M6.

## Early beta (decided 2026-12-10)

Before M1–M3 are finished, a small TestFlight beta for 3–5 technical friends, to get hardware and distro
reports weeks sooner from people who don't mind rough edges. The open, capped beta (above) follows M3.

- **Who:** people with hardware the owner lacks, ideally one each of NVIDIA, AMD, Fedora or Arch, and
  Secure Boot on. Invited by email in TestFlight (no public link yet).
- **What they get:** the current camera-only app over TestFlight, and the Linux side from GitHub with
  `install.sh` (no .deb yet). The README's beta line and the bug-report issue template tell them what to
  send.
- **Needed first:** from M3, the App Store Connect app record (`com.iceperch.webcam`), the privacy manifest,
  a privacy policy URL and a support URL (GitHub Pages: PRIVACY.md and the README are enough), the
  export-compliance answer (no encryption in v1) and a beta description; a tester contact address that is
  not the owner's personal one. Not needed yet: the menu, the .deb, `doctor`, the Paid Applications
  agreement.
- **Ask testers:** GPU, distro, kernel and Secure Boot state; did `install.sh` work first time; did the
  camera appear in their browser and meeting app; anything confusing on the phone.
- Their reports feed M1's support table and decoder work.

## Milestones

Each milestone ends with tests that take a few minutes, as in v1. Linux features get a fakephone test,
iOS features a phoneprobe check, and anything visible gets a real browser check (Firefox first).

### M1 — Runs on other machines

v1 assumes Ubuntu 24.04, Intel graphics and v4l2loopback 0.15.3. That covers one laptop.

- **Decoding:** pick the decoder at startup, in this order: VA-API (Intel, AMD), `nvh264dec` (NVIDIA with
  the proprietary driver), software. Record the choice in `iceperch status`. The GPU 709→601 colour step
  needs a matching path on each (or a software conversion that stays under ~30% of a core).
  *Status 2026-12-11: built (linux/PLAN.md step 12); tested on the VA path only. CUDA colour path for
  nvh264dec untested until an NVIDIA machine.*
- **The phone sends BT.601 when the laptop decodes in software** (decided 2026-12-10). Today the software
  path costs ~70% of a core on the owner's laptop, almost all of it the 709→601 conversion Firefox needs, not
  the decoding; a stream that is already 601 costs ~23% (the laptop already passes a 601-tagged stream
  through unconverted: `test_colour`'s "passes bt601 stream" cases).
  - New laptop → phone message `CLIENT` (UTF-8 JSON), sent once right after HELLO and again if the decoder
    changes (e.g. a VA failure mid-run switches to software): `{"matrix": "bt601"}` with software decoding,
    `{"matrix": "bt709"}` with a hardware path that converts on the GPU. Fields may be added later.
  - The phone converts on its own GPU (`VTPixelTransferSession` or Core Image; the camera delivers 709), tags
    the buffers and the SPS VUI as BT.601, and starts the new matrix at the next IDR. No FORMAT change: the
    laptop reads the colour from the stream, as it already does.
  - Compatibility: unknown message types are skipped, so an older phone ignores `CLIENT` and keeps sending
    709 (the laptop still converts, slower); a newer phone that never receives `CLIENT` keeps sending 709. No
    `proto` bump needed for this alone. PROTOCOL.md change, both sides in one commit.
  - Hardware paths stay on 709: their GPU conversion is cheap, and 709 is the correct HD standard if a later
    output path wants it.
  - Test: fakephone honours `CLIENT` (it can already send 601); the service forced to software sends
    `bt601` and stays under ~30% of a core live; a VA-to-software fallback mid-run switches the phone at the
    next IDR with no visible colour shift in Firefox (colour patches within 2 units, as in v1); phoneprobe
    on the Mac checks the VUI after sending `CLIENT`.
  - *Status 2026-12-11: done* (PROTOCOL.md CLIENT, type 0x11). The laptop asks for `bt601` unless both
    decoding and the colour step run on the GPU (vah264dec + vapostproc). The phone tags its 601 as VUI 6/1/6
    (SMPTE 170M primaries): vapostproc gets a 601 matrix with BT.709 primaries wrong. Real phone: the VUI
    switches 0.07–0.08 s after each CLIENT; Firefox shows 75% bars within 2 units of the laptop-converted
    stream, no visible shift on switching; skin tones fine (user). **CPU target missed, accepted:** with the
    phone's 25 Mbps stream, software decoding alone costs ~50% of a core (601: 50–53%, 709: 59–62%); the ~30%
    figure came from fakephone's 8 Mbps. The owner puts image quality first, so no bitrate cut for software
    decoding.
- **v4l2loopback:** handle 0.12 (Debian, older Ubuntu, Mint), 0.13+ and the module missing entirely, with a
  clear message in each case. Never break another app's loopback device.
  *Status 2026-12-11: done (linux/PLAN.md step 17).* Each case has one explanation shared by status, doctor
  and a notification; the service waits for the camera instead of exiting. On 0.13+ the package adds "iPhone
  Camera" next to another app's camera through `/dev/v4l2loopback` and never reloads the module. Ubuntu
  24.04's original 6.8 kernel ships a 0.12-class module (no control device); its HWE kernel (7.0) and 26.04
  ship 0.15.3.
- **usbmuxd:** check it is installed and running from udev on Fedora and Arch as well as Ubuntu.
  *Status 2026-12-11: same upstream udev rule (SYSTEMD_WANTS) on Ubuntu, Fedora 45 and Arch (step 19); Arch
  needs the package dependency. A real iPhone on Fedora/Arch is still to do.*
- **Desktops:** no battery or lid, and the phone may sit further away; nothing in the service should assume
  a laptop.
  *Status 2026-12-11: nothing in the service checks battery, lid or power; suspend is survived (step 9).
  The owner's desktop is still to test.*
- **More than one user logged in** (the package enables the service for every user). There is one virtual
  camera, and today's "already running" check is per user, so two sessions would fight over it. Only the
  user on the active seat (logind `Active` session) owns the camera and the phone; a background session's
  service waits, and takes over when its session becomes active (fast user switching). Test: two users
  logged in, switch back and forth, the camera follows the active one and never shows two writers.
  *Status 2026-12-11: built and tested with two services and a stand-in for logind (linux/PLAN.md step 13);
  a real two-account fast-user-switch check is still to do.*
- Test: the full v1 test suite plus a browser check on (a) the owner's desktop, (b) one AMD machine or VM
  with GPU passthrough, (c) Fedora and Arch in VMs with software decoding. Fill in a support table in the
  README from the results.
  *Status 2026-12-11: (c) done: Fedora 45 (OpenH264, added as a software decoder: Fedora has no avdec_h264
  without RPM Fusion) and Arch, live from fakephone at 30 fps. README "Where it has been tested" filled in.
  (a), (b) and the two-account switch are still to do.*

### M2 — Usability

1. **Pause when nobody is watching.** The service sees when an app opens and closes the virtual camera (to
   check: how v4l2loopback 0.13+ reports readers; fall back to watching for open fds on the device). With
   no reader for 10 s it sends a new `PAUSE` message; the phone stops encoding, keeps the camera warm, and
   dims. An app opening the camera sends `RESUME`, and the phone starts with an IDR. Target: live video in
   under 1 s from the app opening the camera.
   PROTOCOL.md change (both sides in one commit, version bump in HELLO).
   *Status 2026-12-11: done.* The bump is `"rev": 2`, not `proto` 2: laptops up to v1 refuse any proto but 1,
   so a proto-2 phone would have no video on every beta install (decided with the owner). Readers come from
   inotify on the device node plus doctor's /proc scan (an open closed within 0.1 s, e.g. a browser listing
   cameras, doesn't count). Paused, the laptop keeps the link alive on PINGs and keeps its decoder. Real phone
   through a dev service, Firefox opened and closed 10 times (user): paused and resumed every time on one
   connection, first keyframe 61–151 ms after the camera was opened (23–57 ms after RESUME). The phone does
   not dim on PAUSE (it already dims after 10 s untouched).
2. **Live indicator on the phone.** A thin red border while a laptop app is actually viewing (between
   RESUME and PAUSE), a neutral "Connected" line otherwise. No new controls. The security patch of
   2026-12-10 already keeps a "● Live · tap to wake" line on the dimmed screen; this item replaces its
   wording with the viewing/connected distinction, and the line must stay visible when dimmed.
   *Status 2026-12-11: done.* 4 pt red border (55 pt continuous corners, the 14 Pro's display), taps pass
   through it; "Connected via USB" / "Connected · tap to wake" in grey while paused. With a laptop that never
   pauses (rev 1) the border shows whenever connected, since video is going out. Against OLED burn-in (the
   owner's call) the border and the dimmed line fade slowly between full and 35% opacity, 4 s each way.
   Checked with the 10 Firefox cycles of item 1: the border came and went with each RESUME and PAUSE (user).
3. **Desktop notifications** (via `notify-send` / the freedesktop D-Bus API, ignored if unavailable): phone
   connected, phone disconnected (only if it was live), "phone is hot, dropped to 720p". Rate-limited.
   Plus the one that saves a support question: "iPhone connected. Open Iceperch on it to start the
   camera." when usbmuxd sees the phone but nothing answers on 7341 for ~5 s (the service already knows
   this state; `iceperch status` reports it). Once per plug-in, never repeated while it stays plugged in.
   *Status 2026-12-11: done (linux/PLAN.md step 11). Clicking one opens its entry on the support page.*
4. **`iceperch doctor`:** walks the chain and says in plain words what is wrong and what to type: module
   loaded, device label, usbmuxd, phone seen, phone trusted, app open, decoder, a reader open, frames
   arriving. Exit code 0 when everything is fine.
   *Status 2026-12-10: built and tested (linux/PLAN.md step 10), also reports other v4l2loopback configs and
   Secure Boot; the beta report template asks for it. Firefox reader check passed 2026-12-11.*
5. **Colour for every browser.** Today live video is converted to BT.601 because Firefox treats the device
   that way, so Chrome is ~10% off. First measure Chrome, Chromium, Zoom's native app and OBS with the
   patch test. Then either find one conversion acceptable to all, or choose per reader (the reader's process
   name is visible when it opens the device). Pick the simplest option that keeps Firefox within 2 units.
   *Status 2026-12-11: done, per reader (owner's choice).* Measured with 75% bars read off the screen (real
   windows; headless Chrome draws video differently and misled at first): Firefox and the Zoom desktop app
   read the camera as BT.601, Chrome 159, Chromium 158 and OBS 32.2 (YUYV) as BT.709, so no single
   conversion suits all. `linux/iceperch/colour.py` maps the reader's process name (`chrome`, `chromium`,
   `obs` → 709; anything else → 601, v1's behaviour) and the service switches the lane's conversion and a
   second placeholder copy before the phone resumes; on the software path CLIENT asks the phone for the
   reader's matrix. After: all five within 2 units. OBS's default format (libv4l-emulated BGR3) is
   washed out whatever we send; the support page says to pick YUYV 4:2:2. Still unmeasured: Electron apps
   (Discord, Slack, Signal), Teams/Zoom as Flatpak or Snap, apps using the PipeWire camera portal (they show
   up as the portal and get BT.601).
- Test: open and close the camera in Firefox 10 times: the phone pauses and resumes each time, video in
  < 1 s, the indicator matches. `iceperch doctor` reports correctly with each link in the chain broken in turn.

### M3 — Packaging and the App Store

- **Linux packages: a no-command-line install on Ubuntu** (decided 2026-12-10). Ordinary users never open
  a terminal:
  1. The phone shows where to go (see "The phone screen": first-run line and Help).
  2. iceperch.com/linux offers one download, `iceperch.deb`. Double-click → App Center → Install →
     password. The package depends on the GStreamer packages and usbmuxd, installs the modprobe config,
     loads the module if nothing is using it, and enables the user service globally
     (`/usr/lib/systemd/user`, `systemctl --global enable`) so it starts for each user at login.
  3. **Updates through Ubuntu's Software Updater, from a Launchpad PPA.** The downloaded .deb's only extra
     job is to add the PPA as a source. Not our own apt repository: its signing key could push root code to
     every user's machine, and keeping it safe is a job we don't want. Launchpad builds from the public
     source and signs. Covers Ubuntu, Mint, Pop!_OS and other Ubuntu-based distros.
  4. The user plugs the phone in and taps Trust (usbmuxd ships with Ubuntu).
  - **The package never asks and never touches other apps' files.** App Center shows no installer output, so
    nothing may depend on the user reading it. Another v4l2loopback config (Iriun's) is left alone; the
    conflict, and "restart to finish" when the module was busy, are reported where people look: the phone's
    status line, a desktop notification and `iceperch doctor`.
  - **Secure Boot:** target Ubuntu 24.04+, whose kernel ships v4l2loopback signed, so no module build and no
    key enrolment. Older releases fall back to `v4l2loopback-dkms`; with Secure Boot on that needs the MOK
    screen at the next reboot, which `doctor` explains step by step. Don't promise zero effort there.
  - **Upgrades from `install.sh`:** the package detects an `install.sh` (or old phonecam) install, removes
    its user files and system configs the same way install.sh's migration does, and keeps restoring
    configs it moved aside.
  - Fedora (COPR) and Arch (AUR) packages follow the same rules. `install.sh` stays for developers and
    everything else.
  - Test: on clean Ubuntu 24.04 and 26.04 VMs, double-click install from a downloaded .deb (some early 24.04
    App Center builds had trouble with local .debs: check, and show `sudo apt install ./iceperch.deb` on
    the page as the fallback); an update arrives through Software Updater; with Iriun installed, the
    package changes nothing of Iriun's and the conflict shows on the phone and in `doctor`; uninstall
    leaves no files behind.
  - *Status 2026-12-11:* `iceperch.deb` built (debian/, linux/PLAN.md step 20); package checks pass in VMs on
    Ubuntu 24.04 (6.8 and HWE 7.0) and 26.04: install, reinstall, nothing left after removal (App Center
    uses "remove": enable links are dropped then too), upgrade from install.sh, Iriun's settings untouched.
    Fedora (`packaging/fedora/iceperch.spec`) and Arch (`packaging/arch/PKGBUILD`) pass the same checks.
    iceperch.com/linux offers the download (live when merged to main).
  - *Status 2026-12-13:* the PPA is live: `ppa:iceperch/ppa` (team `iceperch` on Launchpad), source uploads
    from `packaging/ppa/build-source.sh` (version `<version>~<release>.<n>`), built by Launchpad for noble
    and resolute. The package ships the PPA's public key (FDCA 4815 ... 4328 1199) and adds the source;
    pkg-check verifies apt fetches it. Update path checked in VMs on 24.04 and 26.04: the PPA's .2 .deb
    installed as a download, .3 uploaded, apt offered and installed it, service and camera kept. GitHub
    release v0.2.0 (tag on 8b0cb31) carries iceperch.deb (0.2.0, above the PPA's ~ versions); the site's
    download link resolves to it. Still to do: the App Center double-click check and Software Updater's
    own window on a desktop VM (owner's eyes), COPR and AUR uploads.
- **iPhone:** join the Apple Developer Program ($99/yr), move signing off the free team, then TestFlight.
  App Store review notes explain the companion Linux service and give a reviewer a way to see it work
  (a short screen recording, since reviewers have no Linux machine).
- App Store listing: the name may not contain "iPhone"; mention Linux in the subtitle and keywords.
- PRIVACY.md is already written; update it with each of M4 (pairing closes the open-port caveat), M5
  (microphone) and M6 (local network; purchases are handled by Apple, the developer still receives no
  personal data; "the app makes no internet connections" needs rewording once StoreKit is in).
- Add a privacy manifest (`PrivacyInfo.xcprivacy`) declaring the UserDefaults use (a required-reason API).
  Apple has required it since 2024: it must be in the first TestFlight upload.
- Sign Apple's Paid Applications agreement (banking and tax forms) early: in-app purchases cannot even be
  tested in TestFlight without it, and approval can take days.
- Test: install from each package on a clean VM; a TestFlight build installed by someone without a Mac
  works with a packaged service on their machine.

A first TestFlight build can go out here (camera only), so hardware and distro reports start coming in
while M4 and M5 are built.

### M4 — Pairing and an authenticated connection (free, USB included)

This was part of the Wi-Fi milestone. It comes first now, and applies to USB, because of the review
finding: loopback on the phone is shared by every app, so "it came through the cable" proves nothing.

- **Pairing needs a tap on the phone, and a matching code.** On the first USB session the laptop sends
  `PAIR_REQ` with its id and hostname. The phone shows "Pair with <hostname>? Code 4821" and does nothing
  until the user taps Pair. Without the tap, an app on the phone could pair itself. The phone cannot tell
  the laptop's request from one sent by an app on the phone, and the hostname is whatever the requester
  claims, so a well-timed fake prompt could look real. The code closes that: both sides derive a 4-digit
  code from the exchange (a hash of both sides' nonces and public values), the laptop shows it in a desktop
  notification and in `iceperch status`, and the prompt says to tap Pair only if the codes match. Then the phone generates a 32-byte key, stores it in the
  Keychain against the laptop's id, and returns it (`PAIR_OK`). The laptop keeps it in
  `~/.config/iceperch/` (0600).
- **Every connection proves it holds the key**, on USB as well as Wi-Fi: challenge and response with HMAC
  over both sides' nonces, before HELLO. The phone sends no video, audio or device details to a peer that
  has not passed. USB traffic stays unencrypted after that (it never leaves the cable); the proof is what
  matters there.
- **Unpaired peers** get one thing only: the right to send `PAIR_REQ`. Rate-limit it (one prompt at a time,
  a few seconds between prompts) so a hostile app cannot spam the screen.
- The phone shows "Paired with <hostname>" in the menu, with Forget there (see "The phone screen").
- **Upgrading from v1:** a 2.0 phone refuses a v1 service with a clear "update Iceperch on the laptop"
  status, and the reverse. Bump `proto` to 2.
- **Trusted phone on the laptop:** once paired, the service connects only to phones it holds a key for,
  which also settles the review's "decodes video from any iPhone plugged in" point.
- Test: phoneprobe without a key gets no HELLO and no frames; a fakephone-side test that a wrong key is
  refused; pairing prompt appears once and survives an app restart; forget-all works.
- Test also: a `PAIR_REQ` from a second client on the phone's loopback shows a code that matches nothing on
  the laptop.
- Have the handshake (including the pairing code) reviewed before the 1.1 beta goes out, and again with
  M6's encryption.

### M5 — Phone microphone (free)

Needs M4: audio is only ever sent to a paired, authenticated laptop.

- **A switch on the phone, off by default.** The mic button in the control bar (left end in portrait, top of
  the column in landscape; see "The phone screen"). It is never in the menu: its state must be visible at a
  glance and it must turn off with one tap mid-call. The phone decides, never the laptop. The choice is remembered,
  like front/rear.
- **Permission only when first switched on.** No `NSMicrophoneUsageDescription` prompt for people who never
  use audio. If permission is denied the button shows it and points to Settings.
- **Always visible when on:** a microphone icon in the status line and in the dimmed-screen line (iOS adds
  its own orange dot).
- A second virtual device, **"iPhone Microphone"**, provided by a PipeWire node the service creates (falls
  back to a PulseAudio null sink plus monitor source). It is one more input in the meeting app's
  microphone list. With the phone's switch off, the device stays present and silent, so apps don't lose it.
- The phone captures 48 kHz mono, encodes Opus (or AAC-ELD if Opus is awkward on iOS), and sends 20 ms
  packets as a new `AUDIO` message on the same connection: u64 `pts_us` plus one packet. About 32–64 kbit/s,
  negligible beside the video. HELLO/FORMAT gain `"audio": "off" | "on"`.
- **Echo, to verify early:** the phone's voice processing (`AVAudioSession` `.voiceChat`) gives noise
  suppression and gain control, but it can only cancel sound the phone itself plays. It will not remove
  the laptop's speakers. Rely on the meeting app's own echo cancellation and test with speakers on in
  Firefox, Chrome, Zoom and Teams; say so in the README if any of them echoes.
- Sync: audio and video share the phone's capture clock. The laptop delays audio to match video (video is
  the slower path), aiming for lips within ±40 ms.
- Audio is captured and sent only while the switch is on **and** something on the laptop reads the
  microphone (same pause logic as M2).
- Test: the clap test now checks sync as well as lag; 30 min in a Firefox call with no drift; switch off
  mid-call gives silence within 100 ms and the mic indicator goes out; unpaired peer never receives AUDIO.
- Beta questions to ask testers: any echo with speakers on (which app)? lips in sync? did you find the
  switch, and did you ever leave it on by accident?

**1.1 ships here** as a TestFlight beta plus GitHub pre-release packages: everything in M1–M5, USB only.

### M6 — Wi-Fi (Pro)

As in SPEC.md milestone 4, on top of M4's pairing. Details to settle at the start of the milestone and
record in PROTOCOL.md:

- **Service sandbox:** the user unit allows only Unix and netlink sockets (security fixes, 2026-12-10). Wi-Fi
  needs AF_INET (and python-zeroconf needs it for discovery): add it, limited to the local network with
  `IPAddressDeny=any` plus `IPAddressAllow=localhost link-local multicast` and the local subnets.
- **Discovery:** the phone advertises `_iceperch._tcp` with Bonjour; the laptop browses with Avahi
  (`python-zeroconf` or `avahi-browse`). `NSLocalNetworkUsageDescription` and `NSBonjourServices` in the
  app. iOS shows its local-network prompt once.
- **Encryption:** after M4's proof, every message on Wi-Fi (video, audio and control) is sealed with
  ChaCha20-Poly1305 using a per-session key derived with HKDF from the pairing key and both sides' nonces.
  CryptoKit on the phone, `cryptography` on Linux (native code on both sides; the cost is well under 1% of
  a core at these bitrates). USB stays unencrypted. Have this part reviewed before shipping.
- **Adaptive bitrate (the hardest part):** the phone changes `AverageBitRate` on the fly between 4 and
  15 Mbps from send-queue depth and the PING round trip: drop fast (halve), climb slowly (+1 Mbps every few
  seconds of a clear queue). Step 6's frame dropping remains the backstop. Tune on real networks.
- **Make each megabit go further:**
  - Keyframes on demand on Wi-Fi (on `KEYFRAME_REQ`, after FORMAT, after a drop), not every 2 s: one
    keyframe is 0.3–0.6 s of link at USB settings.
  - Mark the connection as interactive video (`NWParameters.serviceClass`), so routers with Wi-Fi
    priority queues favour it.
  - A 20–50 ms jitter buffer on the laptop for Wi-Fi only, sized from measured jitter.
  - HEVC on Wi-Fi if 4–8 Mbps H.264 does not look good enough: about half the bitrate for the same
    picture, hardware on the phone, VA-API on Intel/AMD. Decide after measuring; it doubles the decoder matrix.
  - UDP is out of scope for 2.0. Revisit only if TCP stalls are still visible after the items above.
- **Audio on Wi-Fi** rides the same encrypted connection. When the link is bad, video drops frames first;
  audio packets are never dropped by the sender.
- **The Pro unlock (iPhone app only; the Linux service is never gated):**
  - StoreKit 2, one-time purchase, no subscription, no account. Entitlement checked on the phone: without
    it the app does not advertise on Bonjour or open the Wi-Fi listener. No local-network prompt for free users.
  - Offered in one place: when a paired laptop is known and the cable is unplugged, the status line reads
    "Wi-Fi is part of Iceperch Pro" with the price; tapping it opens Apple's purchase sheet. The menu's Pro
    entry is where to find it again (status, Try, Buy, Restore), not an advert. No other prompts.
  - **Free trial: 72 hours, once, started by the user.** The same line offers "Try Wi-Fi free for 72
    hours". After it has been used the offer is gone and only the purchase remains. Nothing starts
    automatically, so the trial is not used up by installing the app; the user starts it when they are
    ready to test their network and a real call. While it runs, the line shows the time left. Apple has no
    built-in trial for one-time purchases, so the app keeps the trial's start time itself, in the Keychain
    (it currently survives a reinstall; Apple doesn't promise that, so the tests check it on each new iOS). That
    stops casual repeats and nothing more, which is enough at this price.
    The 72 hours run on the clock from the tap, whether or not Wi-Fi is in use.
  - **How far to defend the trial (decided 2026-12-10): basic due diligence only.** The aim is that Pro is
    not free in practice for ordinary users, without costing them anything in usability or security.
    - Do: keep the start time in the Keychain; also keep the latest time the app has seen and count from
      whichever is later, and once the trial has ended store that fact. Setting the clock back then gains
      nothing, and an honest user is never affected.
    - Don't: no server, no device fingerprinting, no jailbreak detection, no obfuscation. The Keychain
      item holds a timestamp and nothing else.
    - Accepted gaps: erasing the phone gives a new trial; self-builds have Wi-Fi (deliberate, see below).
    - Alternative considered: Apple's sanctioned $0 "3-day Trial" in-app purchase (guideline 3.1.1). It
      ties the trial to the Apple account, but developers report extra logic for refunds and reinstalls
      and some user confusion at a $0 purchase sheet. Not worth it at this price; revisit if abuse shows up.
  - "Restore purchase" must exist (App Review requires it for one-time unlocks): in the menu's Pro entry.
  - Family Sharing on, so one purchase covers a household.
  - The Pro code stays in the public MIT repository. People who build the app themselves get Wi-Fi; that
    is accepted. The purchase is for convenience and to support the project.
  - Price: a flat $0.99, one product (decided 2026-12-10).
- **Switching:** the laptop prefers USB. The phone keeps one live client but lets a USB connection from the
  paired laptop replace a Wi-Fi one. The Linux side already switches inputs without losing the camera.
- **Status:** "Live via Wi-Fi" on the phone; link, bitrate and a weak-network hint in `iceperch status` and
  `doctor` (including "this network blocks device-to-device traffic").
- **Battery and heat:** on Wi-Fi the phone isn't charging. Show the battery level in `iceperch status`;
  notify at 20%.
- Tests: SPEC's three (30 min on home Wi-Fi with no freeze over 1 s; cable pulled mid-call → Wi-Fi within
  3 s and back; an unpaired laptop refused) plus `tc netem` runs on Linux (100 ms jitter, 2% loss, a 5 Mbps
  cap): lag stays under 250 ms in normal conditions and bounded under the bad ones.
- Pro tests (StoreKit sandbox): without the purchase nothing is advertised and Wi-Fi never connects;
  buying enables it without restarting the app; restore works on a wiped phone; a refund turns it off.
  Trial: starts only on the tap, Wi-Fi works for 72 hours, it cannot be started a second time (also
  after deleting and reinstalling the app), a call in progress when it ends is not cut
  off (the trial ends at the next disconnect), and buying during the trial just removes the countdown.

### M7 — Automatic framing and lens choice (free)

- **Framing:** use the Vision face rectangles (already used for exposure) to crop a 16:9 window from the 4K
  capture so the face sits about a third from the top at a steady size. Move slowly (a few seconds to settle,
  no reaction to small movements), and with no face for 3 s ease back to the full frame. Works in both
  mountings; in landscape this needs 4K capture too, so watch heat and fall back to the full frame on "serious".
- **Lens choice:** at the start of each session, from face size and distance: ultra-wide when the face is
  very large (phone close on a desk), 2× crop of the main sensor when very small (phone across the room),
  main lens otherwise. Never change lens mid-session.
- Test: walk side to side in front of the camera, the frame follows smoothly without pumping; phone 40 cm
  and 3 m away each pick the expected lens; 60 min with framing on stays out of "serious" heat on the charger.

### M8 — Release checks for 2.0

- All tests from v1 and M1–M7 pass on the support table's machines.
- A second security review of the pairing handshake, the Wi-Fi encryption and the microphone path, on the
  final code, before the App Store submission.
- The free version, used for a week with Pro never bought, shows the Pro line only when unplugged.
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
- What the mic and menu buttons look like over the 0.6-opacity preview (placement is decided: see "The phone
  screen").

Decided 2026-12-10: the Pro price is a flat $0.99, one product.

Decided 2026-12-10: the 1.1 beta is an **open TestFlight link**, capped at 50 testers to start (a limit on
support time, not secrecy; raise it as needed). Nothing about the project is secret, and an open link
brings in hardware the owner doesn't have. With it: a "Beta: tested on Intel + Ubuntu 24.04 only; please
report your GPU and distro" line at the top of the README and the TestFlight notes, and one feedback place
(GitHub issues, with a template asking for `iceperch doctor` output). Each build for outside testers goes
through Apple's beta review (about a day). Testers can try the Pro trial and purchase free (sandbox).
