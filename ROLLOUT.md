# phonecam — Rollout plan

Written 2026-12-09. Budget: the Apple Developer Program ($99/yr) and nothing else. No advertising: the plan
is to be easy to find for people already searching, and to be good enough that they tell others.

## 1. Name

Chosen 2026-12-09: **Iceperch**. A perch on the ice is where a penguin stands and where the phone sits; the
penguin icon supplies the bird. It is a coined name: no product, project or trademark uses it in any check so
far. Rejected: "phonecam" (github.com/mortie/phonecam exists), "Tethercam" (four GitHub projects, two of them
iPhone USB webcams), "Penguin Lens" (penguinlens.com is a live tech-news site; Snapchat filters share the name;
PENGUIN trademark owners in class 9), "Tuxcam" (github.com/gcnewbief/Tuxcam, a Linux webcam tool, already
uses it). Backup: "Snowwaddle" (also clean). App Store names may not include "iPhone".

Checked: iceperch.com and iceperch.dev have no DNS record (likely free); no GitHub repo or account, no PyPI or
npm package, no App Store app, no ICEPERCH trademark found; on the web the phrase appears only in ice-fishing
articles. Still to do: reserve the name in App Store Connect, register iceperch.dev, claim the GitHub org, run
the USPTO search, and check the AUR, Ubuntu packages and social handles by hand.

App Store name: "Webcam for Linux: Iceperch" (keyword first, brand last; "for Linux" describes compatibility,
so no Linux Foundation sublicense is needed). Rename in one commit: app display name, bundle id
(`dev.k7q2.iceperch`), command, service, socket, config paths, Bonjour type, repo. Keep the virtual device
label "iPhone Camera".

## 2. Logo

Chosen 2026-12-09: a hand-drawn penguin by the developer's kid, traced from the original marker drawing (the pen
lines are theirs). One eye is a big monocle that reads as a camera lens; inside it is tinted light blue. Sky-blue
background, navy ink, white belly, orange beak and feet. A second drawing (the penguin perched on an ice ledge in
the sun) is reserved for the website header and the first App Store screenshot.

- `brand/logo.svg` (source) and `brand/logo-1024.png` (App Store size, opaque, square; iOS rounds the corners).
- `brand/logo-dark.svg` and `brand/logo-tinted.svg`: dark (transparent background, lighter navy) and tinted
  (grayscale) appearances.
- `ios/phonecam/Assets.xcassets/AppIcon.appiconset`: Any, Dark and Tinted, wired up with
  `ASSETCATALOG_COMPILER_APPICON_NAME = AppIcon`.
- `brand/web/`: favicon (SVG and ICO, cropped tighter), apple-touch-icon and 192/512 px icons for the site.

Palette: navy #0E1B2C, white #F4F8FB, orange #F29A38, lens #BFE0FA, sky #9CCDF0 to #5D9CD4.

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
