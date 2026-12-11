# Privacy policy

<!-- The website copy, docs/privacy/index.html (iceperch.com/privacy), must say exactly the same.
     Edit this file first, then copy the change there; linux/tests/test_site_privacy.py checks they match. -->

Iceperch (the iPhone app and the Linux service) collects no data.

- **Camera.** The app uses the camera only while it is open on screen, and sends the video only through the
  USB cable to the computer it is plugged into. The app accepts connections on the phone's loopback
  interface only, which is reachable through the cable and not from Wi-Fi or the internet.
- **Who can get the video.** Only a computer you have paired with the phone. The first time
  you plug into a computer, the phone asks "Pair with" that computer and shows a code, which the computer
  shows too; tap Pair only if they match. After that, every connection starts with a cryptographic check
  that the computer holds the key from pairing. Anything else, including another app on the same phone,
  gets no video and nothing about the phone. To stop a computer getting video, tap Forget next to it in the
  app's menu; it then has to pair again. Nothing is sent while Iceperch is closed or in the background.
- **Dark screen.** After 10 seconds the app darkens the screen to save power while the camera keeps
  running. A small "Live" line stays visible whenever video is being sent.
- **No accounts, analytics, ads or tracking.** The app makes no internet connections and contains no
  third-party code.
- **Nothing stored.** Video is not recorded or saved. The app remembers which camera (front or rear)
  you used last, whether it has ever connected to a computer, and the name and pairing key of each paired
  computer (in the phone's Keychain, kept on this phone only and left out of backups). The Linux service
  keeps the pairing key for each paired phone in your home folder, readable only by you.
- **The Linux service** receives the video over USB and hands it to a virtual camera on the same computer.
  It sends nothing anywhere else and keeps no recordings.

Questions: open an issue on the project's repository.

Last updated: 2026-12-11.
