#!/bin/bash
# Package checks for iceperch.deb, run inside a throwaway Ubuntu VM (as a user with passwordless sudo, logged
# in, so a systemd user manager runs). Never run it on a real machine: it loads and unloads v4l2loopback,
# writes a fake Iriun config and installs/removes packages.
#
#   deb-check.sh /path/iceperch_X_all.deb /path/to/source-checkout
#
# Scenarios: fresh install; uninstall leaves nothing; upgrade from install.sh with Iriun's config moved aside;
# Iriun's config present at install (left untouched, conflict reported by status and doctor).
set -uo pipefail
DEB=$(realpath "$1") SRC=$(realpath "$2")
IRIUN=/etc/modprobe.d/iriunwebcam-options.conf
FAILS=0
pass() { printf '  ok    %s\n' "$*"; }
fail() { printf '  FAIL  %s\n' "$*"; FAILS=$((FAILS + 1)); }
check() { local what=$1; shift; if "$@" >/dev/null 2>&1; then pass "$what"; else fail "$what"; fi; }
labels() { cat /sys/class/video4linux/video*/name 2>/dev/null | paste -sd, -; }
has_label() { cat /sys/class/video4linux/video*/name 2>/dev/null | grep -qx "$1"; }
apt_() { sudo DEBIAN_FRONTEND=noninteractive apt-get -qq -o Dpkg::Use-Pty=0 "$@" >/dev/null 2>&1; }
wait_status() {  # wait until `iceperch status` mentions $1
    for _ in $(seq 20); do iceperch status 2>/dev/null | grep -q "$1" && return 0; sleep 0.5; done; return 1
}

clean() {
    apt_ purge iceperch
    "$SRC/linux/install/install.sh" --uninstall >/dev/null 2>&1 || true
    sudo rm -f "$IRIUN" "$IRIUN".disabled-by-*
    sudo modprobe -r v4l2loopback 2>/dev/null || true
}

snapshot() {  # every file on the system outside the noise, for "uninstall leaves nothing"
    sudo find /etc /usr /var/lib/systemd "$HOME/.config" "$HOME/.local" -xdev \
        \( -path /var/lib/systemd/timers -o -path '/usr/lib/python3*/__pycache__' -o -name '*.pyc' \
           -o -path /etc/ld.so.cache -o -path /var/lib/systemd/coredump -o -path /var/lib/systemd/catalog \) -prune \
        -o -print 2>/dev/null | sort
}

echo "== fresh install"
clean
apt_ install "$DEB" && apt_ purge iceperch  # dependencies stay: "nothing left" is about our own files
clean
before=$(snapshot)
apt_ install "$DEB"
check "package installed" dpkg -s iceperch
check "module loaded" test -d /sys/module/v4l2loopback
check "camera called \"iPhone Camera\" ($(labels))" has_label "iPhone Camera"
check "user service enabled globally" test -L /etc/systemd/user/default.target.wants/iceperch.service
check "user service running for the logged-in user" systemctl --user is-active iceperch
check "camera unit ran" systemctl is-active iceperch-camera
check "status answers" iceperch status
check "doctor names the camera" sh -c 'iceperch doctor | grep -q "camera \"iPhone Camera\" is"'

echo "== reinstall (upgrade path) keeps it working"
apt_ install --reinstall "$DEB"
check "user service running after reinstall" systemctl --user is-active iceperch
check "still one \"iPhone Camera\" ($(labels))" test "$(labels | tr , '\n' | grep -cx 'iPhone Camera')" = 1

echo "== uninstall leaves nothing"
apt_ remove iceperch
check "user service stopped" sh -c '! systemctl --user is-active iceperch'
after=$(snapshot)
leftover=$(comm -13 <(echo "$before") <(echo "$after"))
if [ -z "$leftover" ]; then pass "no files left after remove"; else fail "files left after remove:"; echo "$leftover" | sed 's/^/        /'; fi
apt_ purge iceperch

echo "== upgrade from an install.sh install (Iriun's config moved aside by --disable-conflicting)"
clean
printf 'options v4l2loopback exclusive_caps=1 card_label="Iriun Webcam"\n' | sudo tee "$IRIUN" >/dev/null
iriun_sum=$(sha256sum < "$IRIUN")
"$SRC/linux/install/install.sh" --disable-conflicting >/dev/null 2>&1
check "install.sh install running" systemctl --user is-active iceperch
check "Iriun's config moved aside" test -e "$IRIUN.disabled-by-iceperch"
apt_ install "$DEB"
check "install.sh unit removed" test ! -e "$HOME/.config/systemd/user/iceperch.service"
check "install.sh command removed" test ! -e "$HOME/.local/bin/iceperch"
check "install.sh program removed" test ! -e "$HOME/.local/share/iceperch"
check "install.sh system configs removed" sh -c '! ls /etc/modprobe.d/iceperch.conf /etc/modules-load.d/iceperch.conf /etc/depmod.d/iceperch.conf'
check "Iriun's config still moved aside" test -e "$IRIUN.disabled-by-iceperch"
check "service now runs the package's program" sh -c 'systemctl --user show -p ExecStart iceperch | grep -q /usr/bin/iceperch'
check "service running" systemctl --user is-active iceperch
apt_ remove iceperch
check "Iriun's config put back on remove" test -e "$IRIUN"
check "Iriun's config unchanged" test "$(sha256sum < "$IRIUN")" = "$iriun_sum"
apt_ purge iceperch

echo "== Iriun's config present (and its camera loaded) at install"
clean
printf 'options v4l2loopback exclusive_caps=1 card_label="Iriun Webcam"\n' | sudo tee "$IRIUN" >/dev/null
iriun_sum=$(sha256sum < "$IRIUN")
sudo modprobe v4l2loopback  # as Iriun's package would at boot: its options only
apt_ install "$DEB"
check "Iriun's config untouched" test "$(sha256sum < "$IRIUN")" = "$iriun_sum"
check "Iriun's camera still there ($(labels))" has_label "Iriun Webcam"
version=$(cat /sys/module/v4l2loopback/version 2>/dev/null || echo 0.12)
if [ -e /dev/v4l2loopback ]; then
    check "v4l2loopback $version: \"iPhone Camera\" added next to it ($(labels))" has_label "iPhone Camera"
    check "service took it" wait_status "camera"
else
    check "v4l2loopback $version: status explains the conflict" wait_status "another app's v4l2loopback settings"
    check "doctor explains the conflict" sh -c 'iceperch doctor | grep -q "iriunwebcam-options.conf) named the virtual camera"'
fi
apt_ purge iceperch
clean

echo
if [ "$FAILS" = 0 ]; then echo "all package checks passed"; else echo "$FAILS check(s) failed"; fi
exit $(( FAILS > 0 ))
