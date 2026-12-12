#!/usr/bin/env bash
# Install (or remove) Iceperch on Ubuntu: the "iPhone Camera" virtual camera and the user service that
# keeps it open. Run as your normal user from a checkout; it asks for sudo for the system files.
#
#   linux/install/install.sh                        install or update
#   linux/install/install.sh --disable-conflicting  also move aside other v4l2loopback modprobe configs
#                                                   (e.g. Iriun's); renamed, never deleted
#   linux/install/install.sh --uninstall            remove Iceperch, restore anything it moved aside
#
# An install from before the rename (phonecam) is replaced: its user service is stopped and disabled and
# its own installed files are removed. Files it moved aside keep being restored by --uninstall.
#   linux/install/install.sh --dry-run ...          print what would change, change nothing
#
# Test mode: ICEPERCH_SYSROOT=/some/dir puts system files under that directory, never uses sudo, and only
# prints the system and systemctl commands it would run. HOME decides where the user files go.
set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
SRC=$(dirname "$HERE")
LABEL="iPhone Camera"
MOVED_SUFFIX=".disabled-by-iceperch"

SYSROOT=${ICEPERCH_SYSROOT:-}
ETC="$SYSROOT/etc"
MODULES_DIR="$SYSROOT/lib/modules"
MODPROBE_CONF="$ETC/modprobe.d/iceperch.conf"
MODULES_LOAD_CONF="$ETC/modules-load.d/iceperch.conf"
DEPMOD_CONF="$ETC/depmod.d/iceperch.conf"
SHARE="$HOME/.local/share/iceperch"
BIN="$HOME/.local/bin/iceperch"
UNIT="$HOME/.config/systemd/user/iceperch.service"

# The project was called phonecam before 2026-12-10; these are the files that version installed.
OLD_NAME=phonecam
OLD_MOVED_SUFFIX=".disabled-by-$OLD_NAME"
OLD_SYS_FILES=("$ETC/modprobe.d/$OLD_NAME.conf" "$ETC/modules-load.d/$OLD_NAME.conf" "$ETC/depmod.d/$OLD_NAME.conf")
OLD_SHARE="$HOME/.local/share/$OLD_NAME"
OLD_BIN="$HOME/.local/bin/$OLD_NAME"
OLD_UNIT="$HOME/.config/systemd/user/$OLD_NAME.service"

DRY=0 UNINSTALL=0 DISABLE_CONFLICTING=0
for arg in "$@"; do
    case $arg in
        --dry-run) DRY=1 ;;
        --uninstall) UNINSTALL=1 ;;
        --disable-conflicting) DISABLE_CONFLICTING=1 ;;
        -h|--help) sed -n '2,16p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "unknown option: $arg (see --help)" >&2; exit 2 ;;
    esac
done

say() { printf '%s\n' "$*"; }
step() { printf '\n== %s\n' "$*"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

# A command that changes the user's own files.
run() {
    say "  + $*"
    [ "$DRY" = 1 ] || "$@"
}
# A command that needs root, or touches the running system (module, depmod).
sysrun() {
    say "  + sudo $*"
    if [ "$DRY" = 1 ]; then return 0; fi
    if [ -n "$SYSROOT" ]; then say "    (test mode: not run)"; return 0; fi
    sudo "$@"
}
# systemctl --user; skipped in test mode so tests never touch the real user manager.
userctl() {
    say "  + systemctl --user $*"
    if [ "$DRY" = 1 ]; then return 0; fi
    if [ -n "$SYSROOT" ]; then say "    (test mode: not run)"; return 0; fi
    systemctl --user "$@"
}
# Install a file owned by root (or, in test mode, under SYSROOT). Unchanged files are left alone, so
# updating iceperch needs no sudo unless its system files changed.
SYS_CHANGED=0
sys_install() {  # src dest
    if cmp -s "$1" "$2"; then say "  = $2 (unchanged)"; return 0; fi
    SYS_CHANGED=1
    say "  + install $1 -> $2"
    if [ "$DRY" = 1 ]; then return 0; fi
    if [ -n "$SYSROOT" ]; then mkdir -p "$(dirname "$2")"; install -m 644 "$1" "$2"; else sudo install -D -m 644 "$1" "$2"; fi
}
sys_mv() {  # src dest
    SYS_CHANGED=1
    say "  + mv $1 -> $2"
    if [ "$DRY" = 1 ]; then return 0; fi
    if [ -n "$SYSROOT" ]; then mv "$1" "$2"; else sudo mv "$1" "$2"; fi
}
sys_rm() {
    [ -e "$1" ] || return 0
    say "  + rm $1"
    if [ "$DRY" = 1 ]; then return 0; fi
    if [ -n "$SYSROOT" ]; then rm -f "$1"; else sudo rm -f "$1"; fi
}

# modprobe.d files other than ours that set v4l2loopback options (Iriun ships one). Their options would
# mix with ours: whichever card_label the kernel sees last wins, so the camera may not be "iPhone Camera".
conflicting_configs() {
    local f
    for f in "$ETC"/modprobe.d/*.conf; do
        [ -e "$f" ] && [ "$f" != "$MODPROBE_CONF" ] && [ "$f" != "${OLD_SYS_FILES[0]}" ] || continue
        if grep -Eq '^[[:space:]]*options[[:space:]]+v4l2loopback\b' "$f"; then printf '%s\n' "$f"; fi
    done
    return 0
}

loaded_loopback_labels() {
    local d
    for d in /sys/devices/virtual/video4linux/video*; do
        if [ -e "$d/name" ]; then cat "$d/name"; fi
    done
    return 0
}

distro_family() {
    local ids
    ids=$(. /etc/os-release 2>/dev/null; echo "${ID:-} ${ID_LIKE:-}")
    case " $ids " in
        *" fedora "*|*" rhel "*) echo fedora ;;
        *" arch "*) echo arch ;;
        *) echo debian ;;
    esac
}

# Debian package name -> this distribution's (only the ones preflight can ask for).
pkgname() {
    case "$(distro_family):$1" in
        fedora:python3-gi) echo python3-gobject ;;
        fedora:gir1.2-gstreamer-1.0) echo gstreamer1 ;;
        arch:python3-gi) echo python-gobject ;;
        arch:gir1.2-gstreamer-1.0) echo gstreamer ;;
        *) echo "$1" ;;
    esac
}

preflight() {
    step "Checking requirements"
    local missing=()
    command -v python3 >/dev/null || missing+=(python3)
    if [ -z "${ICEPERCH_SKIP_GST_CHECK:-}" ]; then
        local probe
        probe=$(FAMILY=$(distro_family) PYTHONPATH="$SRC" python3 - <<'EOF' 2>/dev/null
import gi
gi.require_version("Gst", "1.0")
from gi.repository import Gst
Gst.init(None)
import os
fam = os.environ.get("FAMILY", "debian")
base, good, bad = {"fedora": ("gstreamer1-plugins-base", "gstreamer1-plugins-good", "gstreamer1-plugins-bad-free"),
                   "arch": ("gst-plugins-base", "gst-plugins-good", "gst-plugins-bad")}.get(
    fam, ("gstreamer1.0-plugins-base", "gstreamer1.0-plugins-good", "gstreamer1.0-plugins-bad"))
soft = {"fedora": "gstreamer1-plugin-openh264", "arch": "gst-libav"}.get(fam, "gstreamer1.0-libav")
need = {"v4l2sink": good, "compositor": base, "imagefreeze": good, "pngdec": good, "h264parse": bad,
        "capssetter": good, "videoconvertscale": base, "textoverlay": base}
missing = {pkg for el, pkg in need.items() if Gst.ElementFactory.find(el) is None}
if not any(Gst.ElementFactory.find(d) for d in ("avdec_h264", "openh264dec")):
    missing.add(soft)  # a software H.264 decoder (Fedora: OpenH264 from Cisco's repo, enabled by default)
print(" ".join(sorted(missing)))
print("va" if Gst.ElementFactory.find("vah264dec") and Gst.ElementFactory.find("vapostproc") else "no-va")
EOF
) || missing+=($(pkgname python3-gi) $(pkgname gir1.2-gstreamer-1.0))
        if [ -n "$probe" ]; then
            local pkgs va
            pkgs=$(printf '%s\n' "$probe" | sed -n 1p)
            va=$(printf '%s\n' "$probe" | sed -n 2p)
            # shellcheck disable=SC2206
            if [ -n "$pkgs" ]; then missing+=($pkgs); fi
            [ "$va" = va ] && say "  hardware decoding (VA-API): available" \
                || say "  hardware decoding (VA-API): not available; software decoding will be used (more CPU)"
        fi
    fi
    command -v usbmuxd >/dev/null || [ -n "$SYSROOT" ] || missing+=(usbmuxd)
    if [ "${#missing[@]}" -gt 0 ]; then
        local cmd
        cmd=$(case $(distro_family) in fedora) echo "sudo dnf install" ;; arch) echo "sudo pacman -S" ;; *) echo "sudo apt install" ;; esac)
        die "missing packages; install them with:  $cmd ${missing[*]}"
    fi
    say "  ok"
}

# Replace an install from before the rename. It owns the camera and the module config, so it has to go
# before ours starts. Only the files that version's install.sh wrote are removed.
migrate_old_install() {
    local f found=0
    for f in "$OLD_UNIT" "$OLD_BIN" "$OLD_SHARE" "${OLD_SYS_FILES[@]}" "$ETC"/modprobe.d/*"$OLD_MOVED_SUFFIX"; do
        if [ -e "$f" ]; then found=1; fi
    done
    [ "$found" = 1 ] || return 0
    step "Replacing the old phonecam install (Iceperch's previous name)"
    if [ -e "$OLD_UNIT" ]; then
        userctl disable --now "$OLD_NAME.service" || true
        say "  stopped and disabled the old user service $OLD_NAME.service"
    fi
    run rm -f "$OLD_UNIT" "$OLD_BIN"
    run rm -rf "$OLD_SHARE"
    for f in "${OLD_SYS_FILES[@]}"; do
        if [ -e "$f" ]; then SYS_CHANGED=1; sys_rm "$f"; fi
    done
    # Files the old version moved aside (e.g. Iriun's config) are now Iceperch's to restore on --uninstall.
    for f in "$ETC"/modprobe.d/*"$OLD_MOVED_SUFFIX"; do
        if [ -e "$f" ]; then sys_mv "$f" "${f%"$OLD_MOVED_SUFFIX"}$MOVED_SUFFIX"; fi
    done
    say "  removed the old phonecam files; the command is now \"iceperch\" (iceperch status)"
}

do_install() {
    preflight
    migrate_old_install

    step "Checking for other v4l2loopback configuration"
    local conflicts
    conflicts=$(conflicting_configs)
    if [ -n "$conflicts" ]; then
        say "  These files also set v4l2loopback options:"
        printf '    %s\n' $conflicts
        if [ "$DISABLE_CONFLICTING" = 0 ]; then
            say ""
            say "  Both would apply to the same module, so the camera might not be named \"$LABEL\"."
            say "  (Iriun Webcam ships one of these; Iriun would stop finding its camera.)"
            say "  Nothing has been changed. To continue, rerun with --disable-conflicting: each file is"
            say "  renamed to <name>$MOVED_SUFFIX (not deleted), and --uninstall puts it back."
            exit 3
        fi
        local f
        for f in $conflicts; do sys_mv "$f" "$f$MOVED_SUFFIX"; done
    else
        say "  none"
    fi

    step "System files"
    sys_install "$HERE/iceperch-modprobe.conf" "$MODPROBE_CONF"
    sys_install "$HERE/iceperch-modules-load.conf" "$MODULES_LOAD_CONF"
    sys_install "$HERE/iceperch-depmod.conf" "$DEPMOD_CONF"
    # Rebuild the module index of every installed kernel so the depmod override applies to all of them.
    local k
    [ "$SYS_CHANGED" = 1 ] || say "  module index: up to date"
    for k in "$MODULES_DIR"/*/modules.dep; do
        [ "$SYS_CHANGED" = 1 ] || break
        if [ -e "$k" ]; then sysrun depmod -a "$(basename "$(dirname "$k")")"; fi
    done

    step "Iceperch for $(id -un)"
    run mkdir -p "$SHARE" "$(dirname "$BIN")" "$(dirname "$UNIT")"
    run rm -rf "$SHARE/iceperch"
    run cp -r "$SRC/iceperch" "$SHARE/iceperch"
    run find "$SHARE/iceperch" -name __pycache__ -prune -exec rm -rf {} +
    say "  + write $BIN"
    if [ "$DRY" = 0 ]; then
        cat > "$BIN" <<EOF
#!/bin/sh
# Installed by Iceperch install.sh
PYTHONPATH="$SHARE\${PYTHONPATH:+:\$PYTHONPATH}" exec /usr/bin/env python3 -m iceperch "\$@"
EOF
        chmod 755 "$BIN"
    fi
    run install -m 644 "$HERE/iceperch.service" "$UNIT"
    userctl daemon-reload
    userctl enable iceperch.service

    step "Virtual camera"
    local want_version loaded_version labels
    want_version=$(modinfo -F version v4l2loopback 2>/dev/null || true)
    loaded_version=$(cat /sys/module/v4l2loopback/version 2>/dev/null || true)
    labels=$(loaded_loopback_labels)
    if [ -n "$SYSROOT" ]; then
        say "  (test mode: module not reloaded)"
    elif [ -n "$loaded_version" ] && [ "$loaded_version" = "$want_version" ] && [ "$labels" = "$LABEL" ]; then
        say "  already loaded: v4l2loopback $loaded_version, \"$LABEL\""
    else
        say "  loaded: ${loaded_version:-none} (${labels:-no devices}); after install: ${want_version:-?}"
        userctl stop iceperch.service
        if [ -z "$loaded_version" ] || sysrun modprobe -r v4l2loopback; then
            sysrun modprobe v4l2loopback
        else
            say ""
            say "  The module is in use (a browser tab, a video call or Iriun has the camera open)."
            say "  Close those and rerun this script, or just reboot; the new settings apply at boot."
        fi
    fi
    userctl restart iceperch.service

    step "Done"
    if [ -z "$SYSROOT" ] && [ "$DRY" = 0 ]; then
        say "  module:  v4l2loopback $(cat /sys/module/v4l2loopback/version 2>/dev/null || echo 'not loaded')"
        say "  camera:  $(loaded_loopback_labels | paste -sd, -)"
        sleep 2
        say "  service: $(systemctl --user is-active iceperch.service || true)"
    fi
    say "  logs: journalctl --user -u iceperch -f"
}

do_uninstall() {
    step "Stopping the service"
    userctl disable --now iceperch.service || true
    step "Removing Iceperch for $(id -un)"
    run rm -f "$UNIT" "$BIN"
    run rm -rf "$SHARE"
    userctl daemon-reload
    step "System files"
    sys_rm "$MODPROBE_CONF"
    sys_rm "$MODULES_LOAD_CONF"
    sys_rm "$DEPMOD_CONF"
    local f
    for f in "$ETC"/modprobe.d/*"$MOVED_SUFFIX"; do
        if [ -e "$f" ]; then sys_mv "$f" "${f%"$MOVED_SUFFIX"}"; fi
    done
    for f in "$ETC"/modprobe.d/*"$OLD_MOVED_SUFFIX"; do  # moved aside by the old phonecam install
        if [ -e "$f" ]; then sys_mv "$f" "${f%"$OLD_MOVED_SUFFIX"}"; fi
    done
    local k
    for k in "$MODULES_DIR"/*/modules.dep; do
        if [ -e "$k" ]; then sysrun depmod -a "$(basename "$(dirname "$k")")"; fi
    done
    step "Done"
    say "  The camera keeps its current name until the module is reloaded or you reboot."
}

[ "$DRY" = 1 ] && say "(dry run: nothing will be changed)"
if [ "$UNINSTALL" = 1 ]; then do_uninstall; else do_install; fi
