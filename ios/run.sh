#!/bin/sh
# Build Iceperch, install it on the iPhone and launch it. Run from anywhere. The phone may be on USB or,
# once paired, on the same Wi-Fi (e.g. plugged into the Linux laptop for testing).
#   ios/run.sh            build + install + launch
#   ios/run.sh build      build only
# Signing: the paid Apple Developer team. The team id is kept out of the repo, in ios/.team
# (one line, e.g. AB12CD34EF). Find it with: security find-identity -v -p codesigning (the "(XXXXXXXXXX)").
set -eu
cd "$(dirname "$0")"

[ -s .team ] || { echo "ios/.team is missing: put your signing team id in it (see the top of this script)" >&2; exit 1; }
TEAM=$(tr -d ' \n' < .team)
# Build for the plugged-in phone itself: that also registers it with the signing team for provisioning.
DEVICE=$(xcrun devicectl list devices 2>/dev/null | awk '/iPhone/ && /physical/ && (/connected/ || /available/) {for (i=1;i<=NF;i++) if ($i ~ /^[0-9A-F]{8}-[0-9A-F]{16}$/) {print $i; exit}}')
[ -n "$DEVICE" ] || { echo "no connected iPhone found (xcrun devicectl list devices)" >&2; exit 1; }
DD="${ICEPERCH_DERIVED_DATA:-$HOME/Library/Developer/Xcode/DerivedData/iceperch-cli}"

xcodebuild -project phonecam.xcodeproj -scheme phonecam -configuration Debug \
  -destination "id=$DEVICE" -derivedDataPath "$DD" \
  -allowProvisioningUpdates -allowProvisioningDeviceRegistration DEVELOPMENT_TEAM="$TEAM" build -quiet

[ "${1:-}" = build ] && exit 0

# phonecam.app: named after the Xcode target, which keeps its pre-rename name until it is renamed on the Mac.
APP="$DD/Build/Products/Debug-iphoneos/phonecam.app"

xcrun devicectl device install app --device "$DEVICE" "$APP"
xcrun devicectl device process launch --terminate-existing --device "$DEVICE" com.iceperch.webcam
