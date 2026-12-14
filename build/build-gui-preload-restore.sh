#!/bin/sh
# build-gui-preload-restore.sh -- build the GUI wrapper LD_PRELOAD restore shim.
#
# build/gui-wrapper-env.sh preloads the HOST libfontconfig.so.1 for every GUI
# app it wraps (the bundled EL8 2.13 cannot parse newer hosts' /etc/fonts).
# That pin must not reach the app's children (tmux, shells, bsub jobs, spawned
# tools), so the wrapper preloads this shim FIRST; its constructor restores the
# caller's LD_PRELOAD once ld.so has mapped the preloads, before main().
# Source: build/gui-preload-restore.c.
#
# Payload: payload/el8.x86_64.glibc2p28/lib64/libloadout-preload-restore.so.xz
# Installed with gui_libs (payload/packages.json "libs"), not per app: every
# consumer of the shared block hard-depends on gui_libs, and a missing shim is
# tolerated by the wrapper (it then behaves as before, pin included).
#
# Run inside the EL8 build container -- payload bytes are EL8-only, and the
# shim must link against the glibc floor, never the native host:
#   build/build-shell build/build-gui-preload-restore.sh
#
# Then regenerate every shipped wrapper and the payload bookkeeping (order
# matters: sizes before the manifest, which hashes the sizes file):
#   build/refresh-gui-wrappers        # re-inline the block into every wrapper
#   ./build/strip-all-elf-binaries    # canonical archives + .strip-manifest
#   python3.15 build/gen-installed-sizes
#   python3.15 build/gen-content-manifest
#
# Payload packages.json must list the soname in gui_libs "libs"; this script
# only writes the payload file.

set -eu

REPO="$(cd "$(dirname "$0")/.." && pwd)"
PLATFORM=el8.x86_64.glibc2p28
LIB_DIR="$REPO/payload/$PLATFORM/lib64"
OUT="$LIB_DIR/libloadout-preload-restore.so.xz"
SONAME=libloadout-preload-restore.so
SRC="$REPO/build/gui-preload-restore.c"

command -v cc >/dev/null 2>&1 || {
    echo "ERROR: cc not found -- run this inside build/build-shell" >&2
    exit 1
}
STRIP=/usr/bin/strip
[ -x "$STRIP" ] || { echo "ERROR: $STRIP not found" >&2; exit 1; }
[ -r "$SRC" ] || { echo "ERROR: missing $SRC" >&2; exit 1; }

STAGE=$(mktemp -d "${TMPDIR:-/tmp}/gui-preload-restore-XXXXXX")
trap 'rm -rf "$STAGE"' EXIT

echo "==> Compiling $SONAME ..."
cc -shared -fPIC -O2 -Wl,-soname,"$SONAME" -o "$STAGE/$SONAME" "$SRC"
"$STRIP" "$STAGE/$SONAME"

# System-only closure: the shim is preloaded into arbitrary GUI processes, so
# any other soname would become a new hard dependency those hosts must supply.
echo "==> Checking NEEDED closure ..."
unexpected=""
for soname in $(objdump -p "$STAGE/$SONAME" | awk '/NEEDED/ {print $2}'); do
    case "$soname" in
        libc.so.6 | libdl.so.2) ;;
        *) unexpected="$unexpected $soname" ;;
    esac
done
if [ -n "$unexpected" ]; then
    echo "ERROR: $SONAME needs sonames outside the EL8 base allowlist:" >&2
    printf '  %s\n' $unexpected >&2
    echo "  The shim must stay libc-only (setenv/unsetenv/getenv)." >&2
    exit 1
fi

# Stage-verify the constructor contract before it ships: ld.so has the shim
# loaded in `/bin/sh` by the time the constructor runs, so the exec'd `env`
# must show the caller's value (or no LD_PRELOAD at all), never ours.
echo "==> Verifying the restore contract ..."
got=$(LD_PRELOAD="$STAGE/$SONAME" LOADOUT_CALLER_LD_PRELOAD=/caller/keep.so \
    /bin/sh -c 'exec env' | sed -n 's/^LD_PRELOAD=//p')
[ "$got" = "/caller/keep.so" ] || {
    echo "ERROR: caller LD_PRELOAD was not restored (got '$got')" >&2
    exit 1
}
if LD_PRELOAD="$STAGE/$SONAME" LOADOUT_CALLER_LD_PRELOAD_UNSET=1 \
    /bin/sh -c 'exec env' | grep -q '^LD_PRELOAD='; then
    echo "ERROR: an originally-unset LD_PRELOAD was not unset" >&2
    exit 1
fi
if LD_PRELOAD="$STAGE/$SONAME" /bin/sh -c 'exec env' | grep -q '^LD_PRELOAD='; then
    echo "ERROR: LD_PRELOAD leaked when no caller value was recorded" >&2
    exit 1
fi

echo "==> Writing payload/$PLATFORM/lib64/$SONAME.xz ..."
mkdir -p "$LIB_DIR"
xz -6 -T1 -c "$STAGE/$SONAME" > "$OUT.tmp"
chmod 644 "$OUT.tmp"
mv "$OUT.tmp" "$OUT"
xz -dc "$OUT" | cmp -s - "$STAGE/$SONAME" || {
    echo "ERROR: $OUT does not round-trip the built shim" >&2
    exit 1
}

echo ""
echo "Built:  payload/$PLATFORM/lib64/$SONAME.xz"
echo "Next:   build/refresh-gui-wrappers"
echo "        ./build/strip-all-elf-binaries"
echo "        python3.15 build/gen-installed-sizes"
echo "        python3.15 build/gen-content-manifest"
