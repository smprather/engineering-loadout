#!/bin/sh
# Build spice-subckt-rc-reduce (SPICE .subckt parasitic RC reduction) from
# source for el8.x86_64.glibc2p28.
#
# First-party project (github.com/smprather). Pure Rust, and unusually clean to
# package: Cargo.lock resolves to exactly ONE package -- itself. There are no
# external crates at all, so the build needs no network (and no vendored or
# local-registry dependency source).
#
# The binary NEEDs only glibc and libgcc_s, both of which are on every EL8
# target and both of which the loadout must NEVER bundle (see AGENTS.md ->
# "Never bundle these libs"). So there are no lib64 artifacts either: this is a
# single self-contained binary with no runtime data files, hence no runtime
# tarball.
#
# NAME: package, repo and executable now all agree -- spice-subckt-rc-reduce.
# Up to and including tag v0.1.0 the [[bin]] name was `spice_subckt_rc_reduce`
# (underscores) while the package was dashed, and the registry `bins` entry had to
# use the underscore form. That asymmetry is GONE as of v0.1.1. The stem is read
# out of Cargo.toml below rather than assumed, so a future rename is a loud build
# failure instead of a payload nothing can run; when it moves, `bins` in
# payload/packages.json moves with it and the old bin/<old-name>.bz2 must be
# deleted (loadout_package_bin writes the new stem but does not remove the old,
# and leaving both makes `doctor` report an unregistered payload).
#
# edition = "2024" needs Rust >= 1.85; upstream's README asks for 1.96+.
#
# Policy: stable tagged releases only. `rolling_git` is NOT an option here even
# though this is a first-party project -- ./build/update's rolling path builds Python
# WHEELS (`uv build --wheel`), so it cannot produce a Rust binary.
#   https://github.com/smprather/spice-subckt-rc-reduce/releases
#
# Prerequisites on the build machine (EL8):
#   - rustc + cargo (rustup stable). Tested with 1.96.0.
#   - patchelf at ~/.local/bin/patchelf
#
# Usage (run from any directory):
#   /path/to/build-spice-subckt-rc-reduce.sh --tag v0.1.2

set -eu

REPO="$(cd "$(dirname "$0")/.." && pwd)"
. "$REPO/build/lib.sh"

CLONE_URL="https://github.com/smprather/spice-subckt-rc-reduce.git"
RELEASES_URL="https://github.com/smprather/spice-subckt-rc-reduce/releases"
PKG="spice-subckt-rc-reduce"
EXPECT_BIN="spice-subckt-rc-reduce"

clean=0
tag=""
while [ "$#" -gt 0 ]; do
    case "$1" in
        --clean) clean=1 ;;
        --tag)
            shift
            [ "$#" -gt 0 ] || { echo "missing value for --tag" >&2; exit 2; }
            tag="$1"
            ;;
        -h|--help)
            sed -n '2,/^$/p' "$0"
            exit 0
            ;;
        *) echo "unknown option: $1" >&2; exit 2 ;;
    esac
    shift
done

loadout_require_tag "$tag" "$0" "$RELEASES_URL" "v0.1.2"
loadout_enable_gcc_toolset
loadout_require_cmds cargo rustc git

SRCDIR="/tmp/${PKG}-src-${tag}"

if [ ! -d "$SRCDIR/.git" ]; then
    echo "Cloning $CLONE_URL ..."
    git clone --filter=blob:none "$CLONE_URL" "$SRCDIR"
fi

cd "$SRCDIR"
if ! git rev-parse "$tag" > /dev/null 2>&1; then
    git fetch --tags
fi
git checkout --detach "$tag"

# The executable name comes from upstream. Read it instead of assuming.
BIN_STEM=$(awk '/^\[\[bin\]\]/{f=1;next} f&&/^name[[:space:]]*=/{gsub(/[",]/,"");print $3;exit}' Cargo.toml)
[ -n "$BIN_STEM" ] || BIN_STEM=$(awk '/^\[package\]/{f=1;next} f&&/^name[[:space:]]*=/{gsub(/[",]/,"");print $3;exit}' Cargo.toml)
if [ "$BIN_STEM" != "$EXPECT_BIN" ]; then
    echo "ERROR: upstream declares the executable as '$BIN_STEM', expected '$EXPECT_BIN'." >&2
    echo "  Update EXPECT_BIN here AND the 'bins' entry for $PKG in" >&2
    echo "  payload/packages.json, then delete the stale bin/<old-name>.bz2." >&2
    exit 1
fi
echo "  executable: $BIN_STEM"

# Guard the no-dependency invariant this script's packaging relies on. If
# upstream ever takes a crate dependency, the offline build assumption breaks
# and the build needs a real dependency source (network or vendor) -- fail
# loudly rather than silently reaching for the network on some future build box.
dep_count=$(grep -c '^\[\[package\]\]' Cargo.lock || true)
if [ "$dep_count" -ne 1 ]; then
    echo "ERROR: Cargo.lock now resolves $dep_count packages (expected exactly 1: itself)." >&2
    echo "  Upstream took a crate dependency. This build is no longer dependency-free," >&2
    echo "  so it needs a vendored or local-registry dependency source before it can be bundled." >&2
    exit 1
fi

if [ "$clean" -eq 1 ]; then
    cargo clean
fi

echo "Building $PKG (release) ..."
cargo build --release --locked --offline

BIN="$SRCDIR/target/release/$BIN_STEM"
[ -f "$BIN" ] || { echo "build did not produce $BIN" >&2; exit 1; }

# Default TICER preserves port admittance and can leave an RC mesh intact
# when eliminating a node would require negative capacitance. A purely
# resistive chain can be reduced exactly to its total series resistance.
smoke_dir=$(mktemp -d)
trap 'rm -rf "$smoke_dir"' EXIT
cat > "$smoke_dir/chain.subckt" <<'SPICE'
.subckt chain pin_a pin_b
r1 pin_a mid 100
r2 mid pin_b 200
.ends chain
SPICE
echo ""
echo "Verifying a real reduction ..."
out=$("$BIN" "$smoke_dir/chain.subckt" -o "$smoke_dir/reduced.subckt" --tau 1e-9 -v 2>&1)
echo "$out" | sed 's/^/  /'
if ! printf '%s\n' "$out" | grep -Eq 'Nodes:[[:space:]]+3 -> 2' \
    || ! grep -Eiq '^\.subckt[[:space:]]+chain[[:space:]]+pin_a[[:space:]]+pin_b$' "$smoke_dir/reduced.subckt"; then
    echo "ERROR: the resistive chain did not reduce to its two ports" >&2
    exit 1
fi

# Package: strip -> patchelf -> bzip2 (order is load-bearing; see AGENTS.md).
loadout_package_bin "$BIN" "$BIN_STEM"

ver="${tag#v}"
loadout_stamp_version "$PKG" "$ver"

echo "Running strip-all-elf-binaries ..."
"$REPO/build/strip-all-elf-binaries"

loadout_report_max_glibc "$BIN"

echo ""
echo "NEEDED shared libs (must be glibc/libgcc_s only -- never bundled):"
readelf -d "$BIN" 2>/dev/null | grep NEEDED || true

echo ""
echo "Next:"
echo "  python3.15 build/gen-content-manifest"
echo "  tests/prebuilt-binaries --keep    # or ./build/release --dry-run"
echo "  git add payload/ .strip-manifest build/build-${PKG}.sh \\"
echo "          build/farm-versions build/ADDING_BINARIES.md"
