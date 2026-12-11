# Privacy policy

<!-- The website copy, docs/privacy/index.html (iceperch.com/privacy), must say exactly the same.
     Edit this file first, then copy the change there; linux/tests/test_site_privacy.py checks they match. -->

Iceperch (the iPhone app and the Linux service) collects no data.

- **Camera.** The app uses the camera only while it is open on screen, and sends the video only through the
  USB cable to the computer it is plugged into. The app accepts connections on the phone's loopback
  interface only, which is reachable through the cable and not from Wi-Fi or the internet.
- **Who can ask for the video.** The stream has no password or pairing yet. While Iceperch is open on
  screen, a computer the phone is plugged into can receive the video, and so could another app running on
  the same phone, because apps on one phone share the loopback interface. Nothing is sent while Iceperch
  is closed or in the background, so close it when you are not using it, and don't leave it open while
  the phone is plugged into a computer you don't trust.
- **Dark screen.** After 10 seconds the app darkens the screen to save power while the camera keeps
  running. A small "Live" line stays visible whenever video is being sent.
- **No accounts, analytics, ads or tracking.** The app makes no internet connections and contains no
  third-party code.
- **Nothing stored.** Video is not recorded or saved. The only thing the app remembers is which camera
  (front or rear) you used last, on the phone itself.
- **The Linux service** receives the video over USB and hands it to a virtual camera on the same computer.
  It sends nothing anywhere else and keeps no recordings.

Questions: open an issue on the project's repository.

Last updated: 2026-12-10.
