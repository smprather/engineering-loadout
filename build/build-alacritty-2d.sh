#!/bin/sh
# Import alacritty-2d (first-party CPU-rendered Alacritty fork) from its
# published EL8 release tarball. Nothing is compiled here: the fork's release
# workflow builds in almalinux:8.10 and checks the glibc 2.28 floor itself.
#
# Produces:
#   payload/<platform>/bin/alacritty-2d.xz       launcher (build/alacritty-2d-launcher.sh)
#   payload/<platform>/bin/alacritty-2d.bin.xz   ELF, RUNPATH $ORIGIN/../lib64:$ORIGIN/../lib
#   payload/<platform>/runtime/alacritty-2d.tar.xz
#       share/licenses/alacritty-2d/   VTE's drawing code is linked in statically
#                                      (LGPL 3): its license must travel along
#       share/alacritty-2d/session-check
#
# The upstream `alacritty` terminfo entry is deliberately not shipped: the
# terminal sets TERM=alacritty wherever it finds one, which remote hosts and
# corporate tools do not know. A host may still have its own entry, so
# envs/alacritty/alacritty.toml pins TERM=xterm-256color as well.
#
# Usage (inside build/build-shell):
#   build/build-alacritty-2d.sh --tag v2026.12.2
#   build/build-alacritty-2d.sh --tag v2026.12.2 --tarball FILE   # FILE.sha256 beside it

set -eu

REPO="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=lib.sh
. "$REPO/build/lib.sh"
RELEASES_URL="https://github.com/smprather/alacritty-2d/releases"

tag=""
tarball=""
while [ "$#" -gt 0 ]; do
    case "$1" in
        --tag|--tarball)
            [ "$#" -gt 1 ] || { echo "missing value for $1" >&2; exit 2; }
            if [ "$1" = --tag ]; then tag="$2"; else tarball="$2"; fi
            shift
            ;;
        -h|--help) sed -n '2,/^$/p' "$0"; exit 0 ;;
        *) echo "unknown option: $1" >&2; exit 2 ;;
    esac
    shift
done

loadout_require_tag "$tag" "$0" "$RELEASES_URL" "v2026.12.2"
loadout_require_cmds curl sha256sum tar xz strip readelf python3

ver="${tag#v}"
name="alacritty-2d-$ver-el8-x86_64"
work=$(mktemp -d "${TMPDIR:-/tmp}/build-alacritty-2d.XXXXXX")
trap 'rm -rf "$work"' EXIT

fail() { echo "ERROR: $*" >&2; exit 1; }

if [ -n "$tarball" ]; then
    cp "$tarball" "$work/$name.tar.gz"
    cp "$tarball.sha256" "$work/$name.tar.gz.sha256"
else
    for suffix in "" .sha256; do
        curl -fsSL -o "$work/$name.tar.gz$suffix" \
            "$RELEASES_URL/download/$tag/$name.tar.gz$suffix" ||
            fail "cannot download $name.tar.gz$suffix from release $tag"
    done
fi
want=$(awk 'NR == 1 { print $1 }' "$work/$name.tar.gz.sha256")
got=$(sha256sum "$work/$name.tar.gz" | awk '{ print $1 }')
[ -n "$want" ] && [ "$want" = "$got" ] || fail "sha256 mismatch: asset $got, published ${want:-(empty)}"
echo "sha256 OK: $got"

mkdir "$work/src"
tar -xzf "$work/$name.tar.gz" -C "$work/src" --no-same-owner
src="$work/src/$name"
elf="$src/bin/alacritty"
[ -f "$elf" ] || fail "no bin/alacritty in $name.tar.gz"

# Guard the import, not just the fork's CI: EL8 symbol floor and no GPU library.
for limit in GLIBC_2.28 GLIBCXX_3.4.25; do
    family=${limit%_*}
    top=$( (readelf -W -V "$elf" | grep -oE "Name: ${family}_[0-9.]+" | sed 's/.*_//'
            echo "${limit#*_}") | sort -V | tail -n 1)
    [ "$top" = "${limit#*_}" ] || fail "needs ${family}_$top, newer than EL8's $limit"
done
needed=$(readelf -d "$elf" | sed -n 's/.*(NEEDED).*\[\(.*\)\]/\1/p')
if echo "$needed" | grep -E '^lib(GL|EGL|GLX|GLdispatch|OpenGL)\.'; then
    fail "linked against a GPU library"
fi

loadout_package_bin "$elf" alacritty-2d.bin

cp "$REPO/build/alacritty-2d-launcher.sh" "$work/alacritty-2d"
xz -6 -T1 "$work/alacritty-2d"
install -m 644 "$work/alacritty-2d.xz" "$LOADOUT_BIN_DIR/alacritty-2d.xz"

stage="$work/stage"
mkdir -p "$stage/share/licenses" "$stage/share/alacritty-2d"
cp -r "$src/share/doc/alacritty/licenses" "$stage/share/licenses/alacritty-2d"
ls "$stage/share/licenses/alacritty-2d/"VTE-COPYING.LGPL3 >/dev/null || fail "VTE's LGPL text is missing"
# Its default is the sibling bin/alacritty of the upstream tarball.
sed 's|^terminal=.*|terminal=${1:-$here/../../bin/alacritty-2d}|' "$src/bin/session-check" \
    >"$stage/share/alacritty-2d/session-check"
grep -q 'bin/alacritty-2d}' "$stage/share/alacritty-2d/session-check" || fail "session-check changed upstream"
chmod 755 "$stage/share/alacritty-2d/session-check"
printf 'Source: https://github.com/smprather/alacritty-2d/tree/%s\n' "$tag" \
    >"$stage/share/licenses/alacritty-2d/SOURCE"

runtime="$REPO/payload/$LOADOUT_PLATFORM/runtime"
tar -C "$stage" --sort=name --owner=0 --group=0 --numeric-owner \
    --mtime="$(date -u -r "$elf" '+%Y-%m-%d %H:%M:%S UTC')" -cf "$work/alacritty-2d.tar" ./share
xz -6 -T1 "$work/alacritty-2d.tar"
install -m 644 "$work/alacritty-2d.tar.xz" "$runtime/alacritty-2d.tar.xz"

loadout_stamp_version alacritty-2d "$ver"
echo "Imported alacritty-2d $ver. NEEDED:"
echo "$needed" | sed 's/^/  /'
echo "Next: build/strip-all-elf-binaries, gen-installed-sizes, gen-content-manifest"
