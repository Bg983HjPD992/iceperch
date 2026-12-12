![Iceperch: A free, open-source iPhone webcam for Linux. Plug it in and it's there.](brand/social-preview.png)

# Iceperch

A free, open-source iPhone webcam for Linux. Plug it in and it's there.

Use an iPhone as a sharp, steady webcam on Linux, over the USB cable. On the App Store (not yet released) it
will be **Webcam for Linux: Iceperch**.

Plug the phone in, open the app, and a camera called **"iPhone Camera"** shows up in Firefox, Chrome, Zoom,
Teams and anything else that uses a webcam. There are no settings: the only control is tapping the phone's
screen to switch between the front and rear cameras.

- 1920×1080 at 30 fps, H.264, hardware-encoded on the phone and hardware-decoded on the laptop (VA-API).
- About 60 ms from the camera to the laptop.
- The camera never disappears from your video apps: with no phone connected it shows an "iPhone not
  connected" picture, and when you plug the phone back in, video comes back on its own.
- Portrait or landscape: the phone can stand either way; the picture is always upright 16:9.
- Face-driven exposure and focus, video HDR, longer exposures instead of noise in dim rooms, and a
  step-down to 720p if the phone gets hot.
- No network, no accounts, nothing recorded (see the [privacy policy](https://iceperch.com/privacy/)).

Website: [iceperch.com](https://iceperch.com). Setup: [iceperch.com/linux](https://iceperch.com/linux/).
Help: [iceperch.com/support](https://iceperch.com/support/) or hello@iceperch.com.

**Status:** early beta. Tested on Ubuntu 24.04 (Intel graphics) with an iPhone 14 Pro only. USB only; no
audio yet. If you're testing it, please [report how it went](https://github.com/Bg983HjPD992/iceperch/issues/new/choose), especially your GPU
and distro, whether it worked or not.

## How it works

```
iPhone app  --H.264 over USB (usbmuxd)-->  iceperch service  -->  v4l2loopback "iPhone Camera"  -->  your apps
```

The app is a small video server on the phone. The Linux service (Python + GStreamer, running as a systemd
user service) connects to it through `usbmuxd`, decodes the video and writes it to a v4l2loopback virtual
camera. The wire format is in [PROTOCOL.md](PROTOCOL.md) and the design in [SPEC.md](SPEC.md).

## Install on Linux (Ubuntu 24.04)

```
sudo apt install git usbmuxd python3-gi gir1.2-gstreamer-1.0 gstreamer1.0-plugins-base \
    gstreamer1.0-plugins-good gstreamer1.0-plugins-bad gstreamer1.0-libav
git clone https://github.com/Bg983HjPD992/iceperch.git iceperch
iceperch/linux/install/install.sh
```

`install.sh` runs as your normal user and asks for your password once, for the virtual camera's module
settings. It checks for missing packages and tells you what to install. It won't silently replace another
app's virtual camera settings (for example Iriun's): it stops and explains, and
`install.sh --disable-conflicting` sets them aside (renamed, never deleted). `install.sh --uninstall`
removes Iceperch and puts them back. If you installed it under its earlier name, phonecam, `install.sh`
stops and disables the old service, replaces it, and tells you what it did.

Check it with:

```
iceperch status
```

If something doesn't work, `iceperch doctor` checks each step from the kernel module to the phone and says
what to fix. Its output is safe to paste into a bug report (no hostname, user name or full phone serial).

## Where it has been tested

Results so far (V2-PLAN M1/M3). "Package" is the package for that system, checked with
`linux/tests/package/pkg-check.sh` in a throwaway VM: install, reinstall, nothing left after removal, upgrade
from `install.sh`, and Iriun Webcam's settings present at install (Iriun's files are never touched). VM rows
were driven by `tools/fakephone`, not a real iPhone.

| System | Kernel, v4l2loopback | Decoding | Install | Result |
|---|---|---|---|---|
| Linux Mint 22.3, Intel Iris Xe (the developer's laptop) | 7.0, 0.15.3 | GPU (VA-API) | `install.sh` | Daily use with an iPhone 14 Pro; Firefox, Chrome, Chromium, Zoom, OBS |
| Ubuntu 24.04, updated (VM) | 7.0 (HWE), 0.15.3 | software | `iceperch.deb` | Package checks pass; with Iriun's settings both cameras appear; with Iriun's `v4l2loopback-dkms` 0.12.7 installed, the kernel's 0.15.3 still loads |
| Ubuntu 24.04, original kernel (VM) | 6.8, 0.12-class | software | `iceperch.deb` | Package checks pass; only one virtual camera possible: with Iriun installed it is Iriun's, and Iceperch says so (notification, `iceperch doctor`) |
| Ubuntu 26.04 (VM) | 7.0, 0.15.3 | software | `iceperch.deb` | Package checks pass; both cameras with Iriun's settings, also after a reboot |
| Fedora 45 (VM) | 7.2, 0.15.4 (RPM Fusion) | software (OpenH264) | `.rpm` | Package checks pass; live 30 fps out |
| Arch Linux (VM) | 7.3, 0.15.4 (`v4l2loopback-dkms`) | software (FFmpeg) | Arch package | Package checks pass; live 29.8 fps out |

Not tested yet: NVIDIA and AMD graphics, a desktop PC, Secure Boot on, a real iPhone on Fedora or Arch. If you
have one of these, a [report](https://github.com/Bg983HjPD992/iceperch/issues/new/choose) with `iceperch doctor`'s
output helps a lot.

## Install on the iPhone

Not on the App Store yet. To build it yourself you need a Mac with Xcode: open `ios/Iceperch.xcodeproj`,
choose your own signing team and bundle identifier, and run it on your phone (iOS 17 or later). With a free
Apple account the app has to be reinstalled every 7 days.

The first time you plug the phone into the laptop, tap **Trust** on the phone.

## Development

- `linux/`: the service. Tests run without a phone, against `linux/tools/fakephone`:
  `cd linux && python3 -m unittest discover -s tests -t .`
- `ios/`: the app (SwiftUI, AVFoundation, VideoToolbox, Network.framework). The protocol framing is a Swift
  package with its own tests: `cd ios/IceperchKit && swift test`.
- `ios/tools/phoneprobe`: checks the app's stream from a computer it's plugged into.
- Build notes and status: [linux/PLAN.md](linux/PLAN.md), [ios/PLAN.md](ios/PLAN.md).

## License

MIT, see [LICENSE](LICENSE). Logo drawn by the developer's kid. iPhone is a trademark of Apple Inc.; this project is not affiliated with Apple.
