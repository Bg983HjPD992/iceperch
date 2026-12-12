#!/bin/sh
# Build signed source packages of the committed tree for the Launchpad PPA (ppa:iceperch/ppa), one
# per Ubuntu release. Launchpad builds and signs the binaries; nothing here holds an archive key.
#
#   packaging/ppa/build-source.sh [-n N] [-u] [OUTDIR]
#
# Version: <debian/changelog version>~ubuntu<release>.<N>, e.g. 0.2.0~ubuntu24.04.1. The "~" keeps it
# below the plain 0.2.0 .deb offered on iceperch.com/linux (so Software Updater never offers the same
# build again), and 24.04 < 26.04 keeps release upgrades going forwards. Raise -n (default 1) to
# re-upload the same version. -u leaves the packages unsigned (for a look before signing).
# Then: dput ppa:iceperch/ppa OUTDIR/iceperch_<version>_source.changes, one per release.
set -eu

SERIES="noble:24.04 resolute:26.04"
N=1
SIGN=
while getopts n:u opt; do
    case $opt in
        n) N=$OPTARG ;;
        u) SIGN="-us -uc" ;;
        *) sed -n '2,12p' "$0"; exit 2 ;;
    esac
done
shift $((OPTIND - 1))

top=$(git rev-parse --show-toplevel)
out=$(realpath -m "${1:-$top/../iceperch-ppa}")
cd "$top"
if [ -n "$(git status --porcelain -- debian linux packaging)" ]; then
    echo "uncommitted changes under debian/, linux/ or packaging/: commit first" >&2; exit 1
fi
upstream=$(dpkg-parsechangelog -S Version)
commit=$(git rev-parse --short HEAD)
mkdir -p "$out"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

for s in $SERIES; do
    series=${s%%:*} release=${s#*:}
    version="$upstream~ubuntu$release.$N"
    src="$work/iceperch-$version"
    mkdir -p "$src"
    git archive HEAD | tar -x -C "$src"
    (
        cd "$src"
        DEBFULLNAME=Iceperch DEBEMAIL=hello@iceperch.com \
            dch -b -v "$version" -D "$series" --force-distribution \
            "Build of $upstream (commit $commit) for Ubuntu $release ($series)."
        # -S source only; -d: build dependencies are Launchpad's business, not this machine's.
        dpkg-buildpackage -S -d $SIGN -k"hello@iceperch.com"
    )
    mv "$work"/iceperch_"$version"* "$out"/
    echo "built $out/iceperch_${version}_source.changes"
done
