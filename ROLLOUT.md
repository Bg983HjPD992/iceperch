# phonecam — Rollout plan

Written 2026-12-09. Budget: the Apple Developer Program ($99/yr) and nothing else. No advertising: the plan
is to be easy to find for people already searching, and to be good enough that they tell others.

## 1. Name (before the repo goes public)

"phonecam" is already used by an open-source project (github.com/mortie/phonecam), and App Store names
may not include "iPhone". Pick a name that is free on the App Store, GitHub, the AUR, PyPI and as a
`.org`/`.dev` domain (a domain is optional; GitHub Pages is free). Candidates, not yet checked:

| Name | For | Against |
|---|---|---|
| **Tethercam** | Says "phone on a cable as a camera"; easy to spell; works as a command (`tethercam status`) | Sounds USB-only once Wi-Fi arrives (still true in spirit: it's paired to one machine) |
| **Penguin Lens** | Says Linux without saying Linux (Tux); friendly, memorable icon | Two words; command would be `penguinlens` |
| **Steadylens** | Says the product's main promise ("steady beats clever") | Says nothing about Linux; close to "Steadicam" (a trademark), check that first |

Recommendation: **Tethercam** if it is free, Penguin Lens otherwise. Rename in one commit: app display name,
bundle id (`dev.k7q2.<name>`), command, service, socket, config paths, Bonjour type, repo. Keep the virtual
device label "iPhone Camera".

## 2. Logo

`brand/logo.svg` (source) and `brand/logo-1024.png` (App Store size): a camera lens on a deep-blue rounded
square with a cable leaving the bottom, readable at 29 px. It doesn't depend on the name. If the name
becomes Penguin Lens, a small penguin silhouette in the lens's highlight is an easy variant.
App Store icons must be a square with no transparency (iOS rounds the corners itself): export the flat
square from the SVG for Xcode's asset catalogue.

## 3. Before launch (free)

- **GitHub repo** (public mirror of Forgejo): description and topics (`linux`, `webcam`, `iphone`,
  `v4l2loopback`, `virtual-camera`, `ubuntu`), a 20-second GIF at the top of the README (plug in → live in
  Firefox), the support table from V2-PLAN M1, GitHub Releases with the `.deb`.
- **GitHub Sponsors and/or Liberapay** linked from the README and the release page, with one honest line:
  "Donations cover the $99/yr Apple fee that keeps the app on the App Store." No in-app tip.
- **GitHub Pages** site at `<user>.github.io/<name>`: one page, same content as the README, for search
  engines and for the App Store's required support URL and privacy URL.
- **Packages:** Launchpad PPA (Ubuntu, Mint, Pop!_OS), AUR, Fedora COPR. All free.
- **App Store page:** subtitle mentions Linux ("Webcam for Linux over USB and Wi-Fi"), keywords: linux,
  ubuntu, fedora, webcam, usb webcam, virtual camera, zoom, teams. Three screenshots: phone screen live,
  Firefox showing the camera, `phonecam status`. Free, no in-app purchases.
- **Beta (1.1):** TestFlight, 5–20 people, ideally with AMD, NVIDIA and non-Ubuntu machines. Find them in
  places you already are, or in one r/linux "looking for testers" post.

## 4. Launch (2.0)

Do it all within one or two days, so search traffic and posts reinforce each other. Write each post yourself,
plainly: what it is, why you built it (a good used desktop with a poor camera), what it doesn't do, that it's
free and open source.

1. App Store release and GitHub release the same day.
2. **Show HN** post (Hacker News), weekday morning US time. Link to the GitHub repo, not the App Store.
3. **Reddit:** r/linux, r/Ubuntu, r/linuxquestions (only as an answer where it fits), r/iphone if the rules
   allow. One post each, a day apart, no cross-post spam.
4. **Lobsters** if you have or can get an invite.
5. **Tips to Linux news sites** (free, by email or their tip form): OMG! Ubuntu, It's FOSS, Linuxiac,
   GamingOnLinux (webcams for streaming), 9to5Linux. They cover free open-source tools like this often.
6. **Answer existing questions:** Ask Ubuntu / Unix & Linux Stack Exchange and old Reddit threads asking
   "how do I use my iPhone as a webcam on Linux". Only where it actually answers the question, and say it's
   your project.
7. **Directories:** AlternativeTo (as an alternative to Camo, Iriun, DroidCam, EpocCam), the Arch wiki's
   webcam page if appropriate, Flathub is not possible (kernel module), so skip it.

## 5. After launch

- Issues on GitHub only; templates ask for `phonecam doctor` output, which answers most questions.
- Watch the first two weeks closely: install failures on distros you didn't test are the likely problem.
  Fix and release quickly; that matters more than new features.
- Once a year: renew the Apple membership (if donations don't cover it, it's still worth it for the owner's
  own phone), rebuild for the new iOS and Xcode, retest on the current Ubuntu LTS.
- Keep the scope: say no politely to settings, effects and other platforms, and point to SPEC.md's principles.

## Costs

| Item | Cost |
|---|---|
| Apple Developer Program | $99/yr |
| GitHub, Pages, Releases, Sponsors, PPA, AUR, COPR, TestFlight | free |
| Domain (optional) | ~$12/yr |
| Advertising | none |
