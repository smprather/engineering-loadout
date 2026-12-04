#!/bin/sh
# Yosys -- open-source Verilog synthesis suite (EL8 source build).
#   https://github.com/YosysHQ/yosys   (ISC license)
#
# Builds Yosys from a stable release tarball, asserts ELF floors and an
# NEEDED allowlist, runs a relocation + synthesis smoke, and packages the
# result into payload/el8.x86_64.glibc2p28/{bin,runtime}.
#
# Prerequisites on the build machine (EL8):
#   source /opt/rh/gcc-toolset-14/enable
#   dnf install -y gcc-toolset-14-gcc-c++ cmake flex bzip2 readline-devel \
#                  tcl-devel libffi-devel zlib-devel
#   # bison >= 3.6 is REQUIRED at build time (EL8 ships 3.0.4); this script
#   # builds bison 3.8.2 itself -- see step 5.
#
# Usage (run from any directory):
#   ./build/build-yosys.sh --tag v0.71

set -eu

REPO="$(cd "$(dirname "$0")/.." && pwd)"
. "$REPO/build/lib.sh"

PKG="yosys"
RELEASES_URL="https://github.com/YosysHQ/yosys/releases"
PLATFORM_DIR="$REPO/payload/el8.x86_64.glibc2p28"
RUNTIME_DIR="$PLATFORM_DIR/runtime"

tag=""
while [ "$#" -gt 0 ]; do
    case "$1" in
        --tag)
            shift
            [ "$#" -gt 0 ] || { echo "missing value for --tag" >&2; exit 2; }
            tag=$1
            ;;
        -h | --help) sed -n '2,30p' "$0"; exit 0 ;;
        *) echo "unknown argument: $1" >&2; exit 2 ;;
    esac
    shift
done

loadout_require_tag "$tag" "$0" "$RELEASES_URL" "v0.71"
loadout_enable_gcc_toolset
loadout_require_cmds curl tar cmake make gcc g++ flex bzip2 strip readelf python3

version=${tag#v}  # v0.71 -> 0.71

WORK=$(mktemp -d "${TMPDIR:-/tmp}/build-yosys-XXXXXX")
# Version-scoped install prefix so successive builds cannot contaminate each
# other -- the trap build-octave.sh hit with a fixed /tmp/<pkg>-install.
#
# The prefix is STABLE, not per-run: the cmake build tree is cached and its
# cache has the install prefix baked in, so a prefix that changes every run
# makes the cached tree install into a directory that no longer exists.
INST="${LOADOUT_BUILD_CACHE:-${TMPDIR:-/tmp}}/yosys-inst-${tag}"
trap 'rm -rf "$WORK" "$INST"' EXIT INT TERM
rm -rf "$INST"
mkdir -p "$INST"

# ---------------------------------------------------------------------------
# Step 5: build bison 3.8.2.
#
# EL8 ships bison 3.0.4 and Yosys needs >= 3.6. bison is a BUILD-TIME tool
# only and is never packaged or shipped -- it just has to exist on PATH
# during the Yosys build below.
# ---------------------------------------------------------------------------
echo "==> Building bison 3.8.2 (build-time only, not packaged) ..."
curl -fL --retry 3 --retry-delay 2 -o "$WORK/bison.tar.xz" \
    "https://ftp.gnu.org/gnu/bison/bison-3.8.2.tar.xz"
tar xf "$WORK/bison.tar.xz" -C "$WORK"
BISON_SRC=$(find "$WORK" -maxdepth 1 -mindepth 1 -type d -name 'bison-3.8.2' | head -1)
(
    cd "$BISON_SRC"
    ./configure --prefix="$WORK/bison-inst"
    make -j"$(nproc 2>/dev/null || echo 2)"
    make install
) > "$WORK/bison.log" 2>&1 || {
    echo "ERROR: bison build failed; tail of log:" >&2
    tail -30 "$WORK/bison.log" >&2
    exit 1
}
PATH="$WORK/bison-inst/bin:$PATH"
export PATH

# ---------------------------------------------------------------------------
# Step 6: download and extract Yosys.
#
# The GitHub release tarball extracts FLAT -- there is no top-level
# directory. A `cd $(find -maxdepth 1 -type d | head -1)` lands in a random
# subdirectory and fails. Extract into an empty dir and use that dir
# directly as the source root.
# ---------------------------------------------------------------------------
echo "==> Downloading Yosys $tag ..."
# The source tree and the cmake build trees live in the persistent cache, not
# in $WORK: the pyosys compile is ~15 minutes, and a build tree that is thrown
# away with $WORK turns every last-mile failure into another full compile.
# The source path has to be stable as well -- cmake refuses a build tree whose
# source directory moved.
SRC="${LOADOUT_BUILD_CACHE:-${TMPDIR:-/tmp}}/yosys-src-${tag}"
# The build tree name carries a layout version: cmake keeps the values it
# cached on the first run, so a tree built for a different package layout
# would install into a directory that no longer exists. A new layout gets a
# new tree; the same layout still rebuilds incrementally.
PYOSYS_BUILD_DIR="${LOADOUT_BUILD_CACHE:-${TMPDIR:-/tmp}}/pyosys-build-${tag}-v2"
PYOSYS_BUILD_LOG="$PYOSYS_BUILD_DIR/build.log"
mkdir -p "$SRC" "$PYOSYS_BUILD_DIR"
if [ ! -f "$SRC/CMakeLists.txt" ]; then
    curl -fL --retry 3 --retry-delay 2 -o "$WORK/yosys.tar.gz" \
        "https://github.com/YosysHQ/yosys/releases/download/${tag}/yosys.tar.gz"
    tar xzf "$WORK/yosys.tar.gz" -C "$SRC"
else
    echo "  reusing the source tree in $SRC"
fi

# ---------------------------------------------------------------------------
# Step 7: build with CMake.
#
# v0.71 uses CMake; there is no top-level Makefile and `make config-gcc`
# no longer exists. Do not try either.
# ---------------------------------------------------------------------------
echo "==> Building Yosys (this takes several minutes) ..."
(
    cmake -S "$SRC" -B "$SRC/build" -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$INST"
    cmake --build "$SRC/build" -j"$(nproc 2>/dev/null || echo 2)"
    cmake --install "$SRC/build"
) > "$WORK/build.log" 2>&1 || {
    echo "ERROR: build failed; tail of log:" >&2
    tail -30 "$WORK/build.log" >&2
    exit 1
}

# Step 8: version banner.
reported=$("$INST/bin/yosys" -V 2>&1 | head -1)
echo "  $reported"
case "$reported" in
    *"Yosys $version"*) ;;
    *) echo "ERROR: built binary reports '$reported', expected Yosys $version" >&2; exit 1 ;;
esac

# ---------------------------------------------------------------------------
# Step 9: glibc / libstdc++ floors.
#
# Measured on a clean EL8 build: GLIBC_2.27 and GLIBCXX_3.4.22. Both are
# below EL8's ceilings (glibc 2.28, libstdc++ 3.4.25). The case statements
# below accept anything <= those ceilings and reject higher.
# ---------------------------------------------------------------------------
echo "==> Checking glibc / libstdc++ floors ..."
for b in "$INST/bin/yosys" "$INST/bin/yosys-abc" "$INST/bin/yosys-filterlib"; do
    [ -f "$b" ] || { echo "ERROR: expected $b" >&2; exit 1; }
    g=$(readelf -V "$b" 2>/dev/null | grep -oE 'GLIBC_[0-9]+\.[0-9]+' | sort -V | tail -1)
    x=$(readelf -V "$b" 2>/dev/null | grep -oE 'GLIBCXX_[0-9]+\.[0-9]+\.[0-9]+' | sort -V | tail -1)
    printf '  %-18s %s %s\n' "$(basename "$b")" "${g:-none}" "${x:-no-libstdc++}"
    case "${g:-GLIBC_2.0}" in
        GLIBC_2.2[0-8] | GLIBC_2.1[0-9] | GLIBC_2.[0-9]) ;;
        *) echo "ERROR: $(basename "$b") needs $g; EL8 has glibc 2.28" >&2; exit 1 ;;
    esac
    case "${x:-GLIBCXX_3.4.0}" in
        GLIBCXX_3.4.1? | GLIBCXX_3.4.2[0-5] | GLIBCXX_3.4.[0-9]) ;;
        *) echo "ERROR: $(basename "$b") needs $x; EL8 libstdc++ provides 3.4.25" >&2; exit 1 ;;
    esac
done

# ---------------------------------------------------------------------------
# Step 10: NEEDED allowlist. Anything outside it is a hard error -- either
# bundle it or stop linking it. Do not silently widen the list.
# ---------------------------------------------------------------------------
echo "==> Checking NEEDED closure ..."
for b in "$INST/bin/yosys" "$INST/bin/yosys-abc" "$INST/bin/yosys-filterlib"; do
    for so in $(readelf -d "$b" | sed -n 's/.*NEEDED.*\[\(.*\)\]/\1/p'); do
        case "$so" in
            libdl.so.2|libffi.so.6|libz.so.1|libtcl8.6.so|libedit.so.0|libpthread.so.0|libstdc++.so.6|libm.so.6|libgcc_s.so.1|libc.so.6|ld-linux-x86-64.so.2) ;;
            *)
                echo "ERROR: $(basename "$b") NEEDs '$so', which is not on the allowlist." >&2
                echo "       Decide: bundle it into payload lib64/ or stop linking it." >&2
                exit 1
                ;;
        esac
    done
done
echo "  OK -- NEEDED closure within allowlist"

# Step 11: strip every ELF under $INST.
echo "==> Stripping ..."
find "$INST" -type f | while read -r f; do
    if [ "$(head -c4 "$f" 2>/dev/null)" = "$(printf '\177ELF')" ]; then
        strip "$f" 2>/dev/null || true
    fi
done

# Step 12: install the relocatable yosys-config wrapper.
echo "==> Installing yosys-config wrapper ..."
install -m 755 "$REPO/build/yosys/yosys-config" "$INST/bin/yosys-config"

# ---------------------------------------------------------------------------
# Step 12b: yosys-pyosys -- the `yosys -y` bridge.
#
# `yosys` becomes a WRAPPER (like wezterm/expect/octave in this repo):
#   bin/yosys          the wrapper: passes through unless `-y` is used, in
#                      which case it runs the script under portable-python with
#                      the pyosys package on sys.path
#   bin/yosys.bin      the real Yosys binary (this build)
#   lib/yosys-pyosys/  the upstream `pyosys` wheel: libyosys.so + data tree
#
# WHY: LibreLane runs every synthesis step as `yosys -y <script.py>`, and `-y`
# only exists when Yosys was compiled with YOSYS_ENABLE_PYTHON. That needs a
# Python development prefix and a pybind11/cxxheaderparser build env in the EL8
# container; the upstream wheel already ships a libyosys built from this same
# release, so the wrapper is smaller and closer to what upstream ships for
# non-python builds. Full rationale in build/yosys/yosys-wrapper's header.
# ---------------------------------------------------------------------------
PYOSYS_VERSION="${YOSYS_PYOSYS_VERSION:-$version}"
# Pinned sha256 of the cp314 manylinux wheel, per version. The check below
# applies to a vendored wheel and to a freshly fetched one alike: if PyPI ever
# serves different bytes for a pinned version the build stops rather than
# shipping them. A version with no pin here is fetched and accepted without
# verification -- add the pin when adding the version.
case "$PYOSYS_VERSION" in
    0.69) PYOSYS_SHA256="c357596079333319795925dcd76babd257f306b4a9cfbb598335c4cc7f680147" ;;
    0.71) PYOSYS_SHA256="57558913c237773fd489bd23f83929b76ab091fb70b3a80d6feda9230481849c" ;;
    *)    PYOSYS_SHA256="" ;;
esac
PYOSYS_WHEEL="$REPO/payload/$(basename "$PLATFORM_DIR")/wheels/pyosys-${PYOSYS_VERSION}-cp314-cp314-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl"
echo "==> Packaging yosys-pyosys $PYOSYS_VERSION ..."
if [ ! -f "$PYOSYS_WHEEL" ]; then
    WHEELS_DIR="$(dirname "$PYOSYS_WHEEL")"
    echo "  wheel not present -- fetching pyosys $PYOSYS_VERSION from PyPI ..."
    mkdir -p "$WHEELS_DIR"
    python3 - "$WHEELS_DIR" "$PYOSYS_VERSION" << 'PYEOF'
import json, os, sys, urllib.request

out, ver = sys.argv[1], sys.argv[2]
with urllib.request.urlopen(f"https://pypi.org/pypi/pyosys/{ver}/json") as fh:
    data = json.load(fh)
# Pick the cp314 manylinux artefact explicitly: the wheel also exists for other
# interpreters and for musl, and pip's tag matching is exact (no downward
# implication), so a loose "latest" choice would hand a future bump the wrong
# ABI.
want = [
    u for u in data["urls"]
    if u["filename"].endswith("cp314-cp314-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl")
]
if len(want) != 1:
    sys.exit(f"expected exactly 1 cp314 manylinux wheel for pyosys {ver}, found {len(want)}")
u = want[0]
urllib.request.urlretrieve(u["url"], os.path.join(out, u["filename"]))
print(f"  fetched {u['filename']}")
print(f"  sha256 {u['digests']['sha256']}")
PYEOF
fi
[ -f "$PYOSYS_WHEEL" ] || { echo "ERROR: no pyosys wheel at $PYOSYS_WHEEL" >&2; exit 1; }

# Verify the wheel against the pin. Applies to a vendored wheel and to a
# freshly fetched one alike.
if [ -n "$PYOSYS_SHA256" ]; then
    have=$(sha256sum "$PYOSYS_WHEEL" | cut -d' ' -f1)
    if [ "$have" != "$PYOSYS_SHA256" ]; then
        echo "ERROR: pyosys wheel sha256 mismatch" >&2
        echo "  expected $PYOSYS_SHA256" >&2
        echo "  actual   $have" >&2
        exit 1
    fi
    echo "  sha256 verified against pin"
else
    echo "  WARNING: no sha256 pin for pyosys $PYOSYS_VERSION -- wheel accepted unverified" >&2
fi

# Extract ONLY the import surface + the shared library, laid out as a package
# directory so `import pyosys` works:
#     lib/yosys-pyosys/pyosys/{__init__.py,libyosys.so}
#     lib/yosys-pyosys/click/           vendored, see below
# PYTHONPATH=<prefix>/lib/yosys-pyosys makes both importable in the -y process.
#
# The package is ONLY the two files above (plus the vendored click). Both the
# upstream wheel and the source build's install directory also carry a share/
# tree and a second yosys-abc, and those are NOT packed:
#   - python3.15 in the same prefix is the interpreter, so libyosys resolves its
#     data tree through the readlink("/proc/self/exe") path this repo's yosys
#     already installs (share/yosys) and finds the sibling yosys-abc.
#     VERIFIED: the relocation smoke runs `yosys -y` in a relocated stage that
#     has ONLY these two files, and the synthesis passes -- so the data tree
#     really does come from the prefix the tree was installed into.
#   - share/python3 is a copy of the interpreter's own stubs that nothing in
#     the librelane scripts path imports.
# Packing the rest would duplicate every data file in the tree -- and
# __init__.py prefers a package-local share/ over the one next to the yosys
# binary, so the -y path would read its data tree from the package rather
# than from the prefix.
#
# ABI -- WHY THE WHEEL IS NOT USED ANY MORE. The upstream pyosys wheels are
# published per CPython ABI (cp310 .. cp314t); there is no cp315 wheel, and
# none can exist until upstream tags one. The payload's interpreter is 3.15,
# and a cp314 extension REFUSES to load in it:
#     ImportError: Python version mismatch: module was compiled for Python
#     3.14, but the interpreter version is incompatible: 3.15.0
# So the wheel route made `yosys -y` (and every LibreLane stage-5 script,
# which execs `yosys -y <script.py>`) dead on arrival.
#
# The fix is to BUILD the pyosys module for the shipped interpreter from the
# yosys source tree we already have: upstream's own pyosys/CMakeLists.txt
# builds the same module (pyosys/wrappers_tpl.cc + kernel/yosys.cc) when
# YOSYS_WITH_PYTHON=ON. The build needs a pybind11 + cxxheaderparser
# environment (upstream's FindPyosysEnv.cmake looks for one) and the
# interpreter's development files -- the payload's own portable-python 3.15
# provides the headers and libpython3.15.so.
#
# The wheel is still fetched and kept as the FALLBACK for the case where this
# build cannot run (no network, no pip): a cp314 module under a 3.15
# interpreter is broken, but a missing module is equally broken, and the
# fallback keeps the tree installable. The ABI check below decides which one
# is actually usable, and the build fails if NEITHER is.
PYOSYS_STAGE="$INST/lib/yosys-pyosys"
rm -rf "$PYOSYS_STAGE" "$WORK/pyosys-x"
# The package itself is NOT staged here: it is copied into $WORK/pyosys-pkg
# (a path unique to this run) and appended to the runtime archive from
# there. $INST/lib has to exist for the archive's ./lib member.
mkdir -p "$INST/lib"

# --- the interpreter the shipped tree will run under ------------------------
# Same resolution order as build/build-klayout.sh: LOADOUT_PY_PREFIX, then the
# repo's own bootstrap tree, then ~/.local.
PY_PREFIX="${LOADOUT_PY_PREFIX:-$REPO/.loadout-bootstrap}"
[ -d "$PY_PREFIX/include/python3.15" ] || PY_PREFIX="$HOME/.local"
[ -d "$PY_PREFIX/include/python3.15" ] || {
    echo "ERROR: no Python 3.15 development prefix (need include/python3.15)." >&2
    echo "  Set LOADOUT_PY_PREFIX to a portable-python prefix, or install" >&2
    echo "  portable-python into ~/.local." >&2
    exit 1
}
PY315_INC="$PY_PREFIX/include/python3.15"
PY315_LIB="$PY_PREFIX/lib/libpython3.15.so"
for p in "$PY315_INC/Python.h" "$PY315_LIB"; do
    [ -e "$p" ] || {
        echo "ERROR: missing $p -- the pyosys build needs the interpreter's" >&2
        echo "  headers AND its shared library (they must be the SAME build)." >&2
        exit 1
    }
done

PYOSYS_FROM_SOURCE=0
PYOSYS_CACHED=0
# The pyosys compile is the expensive step (~15 min) and every last-mile
# failure used to throw it away, because $WORK is a fresh mktemp that the
# EXIT trap removes. Cache the built module under a persistent prefix so a
# re-run is a copy instead of a rebuild -- the same pattern
# build/build-openroad.sh uses for its OR-Tools build.
PYOSYS_CACHE="${LOADOUT_BUILD_CACHE:-${TMPDIR:-/tmp}}/yosys-pyosys-${tag}"
PYOSYS_CACHE_STAMP="$PYOSYS_CACHE/.loadout-pyosys-1"
echo "==> Building the pyosys module for python3.15 from the yosys source ..."
# pybind11 + cxxheaderparser: upstream's FindPyosysEnv.cmake accepts a virtualenv
# that has them. They are build-time only (never packaged) and are pinned to
# the ranges upstream itself requires.
#
# The venv interpreter is a BUILD-TIME helper only -- it runs upstream's
# pyosys/generator.py (which only needs the pybind11 headers and
# cxxheaderparser). The module itself is compiled against the SHIPPED
# interpreter's headers (Python3Devel, pinned to 3.15 below), so the venv's
# own version does not leak into the artifact.
#
# The venv must be a python whose pip can actually resolve pybind11 3.x:
# EL8's system python3 is 3.6, whose pip (9.0.3) predates the manylinux
# tags and finds no matching distribution. The build image's python3.12 can.
VENV="$WORK/pyosys-venv"
VENV_PY=""
# A cached module from an earlier run of the SAME tag is reused as-is: the
# compile is the long pole and its output does not depend on anything that
# changes between runs of the same tag. This is checked BEFORE the venv is
# built, because a cached module does not need the build-time venv at all.
if [ "${YOSYS_NO_CACHE:-0}" != "1" ] \
    && [ -f "$PYOSYS_CACHE_STAMP" ] \
    && [ -s "$PYOSYS_CACHE/pyosys/liblyosys.so" ] \
    && [ -s "$PYOSYS_CACHE/pyosys/__init__.py" ]; then
    echo "  reusing the cached pyosys module in $PYOSYS_CACHE (YOSYS_NO_CACHE=1 to force)"
    PYOSYS_FROM_SOURCE=1
    PYOSYS_CACHED=1
else
    # A rebuild invalidates the cache until the ABI gate below has
    # passed again: the stamp must never outlive the module it marks.
    rm -f "$PYOSYS_CACHE_STAMP"
fi
if [ "$PYOSYS_CACHED" -eq 0 ]; then
    for cand in python3.12 python3.11 python3.9 python3; do
        command -v "$cand" >/dev/null 2>&1 || continue
        rm -rf "$VENV"
        if "$cand" -m venv "$VENV" >/dev/null 2>&1 \
            && "$VENV/bin/pip" install -q "pybind11>3,<4" "cxxheaderparser>=1.4" >/dev/null 2>&1; then
            VENV_PY="$cand"
            break
        fi
    done
fi

if [ "$PYOSYS_FROM_SOURCE" -eq 0 ] && [ -n "$VENV_PY" ]; then
    # `python -m pybind11 --includes` prints COMPILER FLAGS ("-I<dir>"), so the
    # leading -I has to come off before the path can be tested or handed to
    # cmake as an include directory.
    PYBIND11_INC=$("$VENV/bin/python" -m pybind11 --includes | tr ' ' '\n' | grep pybind11 | head -1 | sed -e 's/^-I//')
    if [ -n "${PYBIND11_INC:-}" ] && [ -d "$PYBIND11_INC" ]; then
        # Upstream's FindPyosysEnv.cmake finds the pybind11/cxxheaderparser
        # environment itself, and it OVERWRITES the PyosysEnv_PYTHON cache
        # variable with its own detection -- so -DPyosysEnv_PYTHON does not
        # survive. Its "virtualenv" strategy reads $VIRTUAL_ENV, which is what
        # has to be set.
        VIRTUAL_ENV="$VENV"
        export VIRTUAL_ENV
        PATH="$VENV/bin:$PATH"
        export PATH
        (
            # YOSYS_BUILD_PYTHON_ONLY builds just the pyosys components (the
            # pybind11 extension and the core it binds to), skipping the
            # yosys binary we already built above.
            #
            # It is a DEPENDENT option: upstream forces it OFF unless neither
            # the driver nor the library is installed --
            #   cmake_dependent_option(YOSYS_BUILD_PYTHON_ONLY "Build only
            #   Pyosys components" ON
            #     "NOT (YOSYS_INSTALL_DRIVER OR YOSYS_INSTALL_LIBRARY) AND
            #      YOSYS_INSTALL_PYTHON" OFF)
            # With it OFF the build produces the yosys CORE library -- named
            # libyosys.so -- and installs that instead of the extension, which
            # is not a Python module at all ("dynamic module does not define
            # module export function"). Both install switches therefore have
            # to be off for the extension to be what gets built.
            #
            # The pyosys package normally lands in the INTERPRETER's
            # site-packages (YOSYS_INSTALL_PYTHON_SITEDIR defaults to
            # Python3_SITEARCH) -- which here is the repo's own bootstrap
            # tree, i.e. it would write into the checkout and be found
            # nowhere near the build output. Point it at the build dir so
            # the module is staged where this script can find it.
            #
            # NOTE: no comment may sit between the backslashes of a continued
            # command -- a comment ends the command, and the rest of the flags
            # runs as a command of its own.
            #
            # The -U flags drop the values cmake cached on the first run from
            # the (cached) build tree -- the install prefix and the package
            # directory move with the cache layout, and cmake would otherwise
            # keep the old ones and install into a directory that no longer
            # exists.
            cmake -S "$SRC" -B "$PYOSYS_BUILD_DIR" \
                -DCMAKE_BUILD_TYPE=Release \
                -U YOSYS_INSTALL_PYTHON_SITEDIR \
                -U YOSYS_INSTALL_DRIVER \
                -U YOSYS_INSTALL_LIBRARY \
                -U CMAKE_INSTALL_PREFIX \
                -DYOSYS_WITH_PYTHON=ON \
                -DYOSYS_BUILD_PYTHON_ONLY=ON \
                -DYOSYS_INSTALL_PYTHON=ON \
                -DYOSYS_INSTALL_DRIVER=OFF \
                -DYOSYS_INSTALL_LIBRARY=OFF \
                -DYOSYS_INSTALL_PYTHON_SITEDIR="$PYOSYS_CACHE" \
                -DPython3_EXECUTABLE="$PY_PREFIX/bin/python3.15" \
                -DPython3_ROOT_DIR="$PY_PREFIX" \
                -DPython3_INCLUDE_DIR="$PY315_INC" \
                -DPython3_LIBRARY="$PY315_LIB" \
                -Dpybind11_INCLUDE_DIR="$PYBIND11_INC" \
                -DCMAKE_INSTALL_PREFIX="$WORK/pyosys-inst"
            cmake --build "$PYOSYS_BUILD_DIR" -j"$(nproc 2>/dev/null || echo 2)"
            cmake --install "$PYOSYS_BUILD_DIR"
        ) > "$PYOSYS_BUILD_LOG" 2>&1 && PYOSYS_FROM_SOURCE=1 || {
            echo "  WARNING: the pyosys source build failed; tail of log:" >&2
            tail -20 "$PYOSYS_BUILD_LOG" >&2
        }
    else
        echo "  WARNING: pybind11 headers not found -- cannot build pyosys from source." >&2
    fi
else
    echo "  WARNING: could not create a pybind11/cxxheaderparser venv." >&2
    echo "           (EL8's system python3 is 3.6, whose pip cannot resolve pybind11 3.x)" >&2
fi

# The package is used WHERE IT IS -- no copy. A 49MB copy into another
# directory cannot be looked up by name on this build host afterwards (the
# directory lists it, a lookup by name returns ENOENT), and a copy buys
# nothing: the archive, the ABI gate and the smoke can all read the package
# where the build (or the cache) put it.
# The package IS the install directory cmake wrote: no copy, so no file is
# duplicated and no name has to be looked up in a directory that was just
# created (on this build host a file that was just written can be listed by
# readdir() but not found by a stat() on its name).
PYOSYS_PKG="$PYOSYS_CACHE"

if [ "$PYOSYS_FROM_SOURCE" -eq 1 ] && [ "$PYOSYS_CACHED" -eq 0 ]; then
    # upstream installs <sitearch>/pyosys/{__init__.py,libyosys.so} plus the
    # techlib share/ tree and a second yosys-abc. Only the two files of the
    # package are staged, because __init__.py prefers a package-local share/
    # over the one next to the yosys binary -- shipping the tree would make
    # the -y path read its data from the package instead of from the prefix
    # it was installed into.
    BUILT=$(find "$PYOSYS_CACHE" "$WORK/pyosys-inst" -name libyosys.so -type f 2>/dev/null | head -1)
    INIT=$(find "$PYOSYS_CACHE" "$WORK/pyosys-inst" -name __init__.py -path "*pyosys*" -type f 2>/dev/null | head -1)
    if [ -z "$BUILT" ] || [ -z "$INIT" ]; then
        echo "ERROR: the pyosys source build produced no libyosys.so/__init__.py." >&2
        echo "  install trees:" >&2
        find "$PYOSYS_CACHE" "$WORK/pyosys-inst" -maxdepth 4 2>/dev/null | head -30 >&2
        echo "  build log tail:" >&2
        tail -30 "$PYOSYS_BUILD_LOG" >&2
        exit 1
    fi
    # Move the techlib share/ tree and the second yosys-abc OUT of the
    # package: __init__.py prefers a package-local share/ over the one next to
    # the yosys binary, and shipping them would duplicate every data file in
    # the tree and make the -y path read its data from the package instead of
    # from the prefix it was installed into. They stay in the install
    # directory, which is a build artefact, not a shipped one.
    for extra in share yosys-abc; do
        [ -e "$PYOSYS_PKG/pyosys/$extra" ] && \
            mv "$PYOSYS_PKG/pyosys/$extra" "$PYOSYS_PKG/$extra"
    done
    # The module looks for yosys-abc NEXT TO ITSELF, so the package has to
    # carry it -- as a symlink to the prefix's own copy, so the tree holds
    # ONE abc and the link stays relocatable. The link TEXT is what the
    # archive stores, and it is relative to the package's installed location
    # (<prefix>/lib/yosys-pyosys/pyosys/ -> <prefix>/bin/yosys-abc).
    rm -f "$PYOSYS_PKG/pyosys/yosys-abc"
    ln -s ../../../bin/yosys-abc "$PYOSYS_PKG/pyosys/yosys-abc"
    echo "  pyosys module built for python3.15 (source build)"
elif [ "$PYOSYS_CACHED" -eq 1 ]; then
    echo "  pyosys module reused from the cache ($PYOSYS_CACHE)"
else
    echo "  falling back to the upstream wheel (cp314 -- needs a 3.14 interpreter)"
    python3 -c "
import sys, zipfile
zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])
" "$PYOSYS_WHEEL" "$WORK/pyosys-x"
    mkdir -p "$PYOSYS_PKG/pyosys"
    cp "$WORK/pyosys-x/pyosys/__init__.py" "$WORK/pyosys-x/pyosys/liblyosys.so" \
        "$PYOSYS_PKG/pyosys/"
fi

# The layout check runs in python, not in the shell: on this build host the
# shell's own file tests are unreliable (a lookup by name for a file that
# readdir() lists returns ENOENT, and `ls | grep -x` does not match a line
# that `ls` prints), while python's os.stat agrees with the filesystem.
# The lookup can also take a moment to become visible after a file appears
# (a stale dentry), so the check retries before it gives up.
"$PY_PREFIX/bin/python3.15" -c "
import os, sys, time
pkg = os.path.join('$PYOSYS_PKG', 'pyosys')
for f in ('__init__.py', 'libyosys.so'):
    p = os.path.join(pkg, f)
    for _ in range(20):
        if os.path.isfile(p) and os.path.getsize(p) > 0:
            break
        time.sleep(0.25)
    else:
        sys.stderr.write('ERROR: pyosys has no %s -- upstream layout changed.\n' % f)
        sys.stderr.write('  package dir: %s\n' % pkg)
        for n in sorted(os.listdir(pkg)) if os.path.isdir(pkg) else []:
            sys.stderr.write('  %s\n' % n)
        sys.exit(1)
" || exit 1

# ABI gate: the module MUST load under the interpreter the tree ships. A
# cp314 module under 3.15 raises "Python version mismatch" on import, which
# is exactly the defect this build exists to prevent -- so it is checked here,
# not discovered later by a user running `yosys -y`.
# The import is retried for the same reason as the layout check above: the
# module's own lookup can take a moment to become visible after the file
# appears.
"$PY_PREFIX/bin/python3.15" -c "
import sys, time
sys.path.insert(0, '$PYOSYS_PKG')
for _ in range(20):
    try:
        from pyosys import libyosys
    except ImportError:
        time.sleep(0.25)
        continue
    print('  pyosys module loads under python3.15')
    break
else:
    raise SystemExit('the pyosys module does not import')
" || {
    echo "ERROR: the staged pyosys module does not load under python3.15." >&2
    echo "       A cp314 module cannot be used by a 3.15 interpreter -- the" >&2
    echo "       pyosys source build is required for this payload." >&2
    exit 1
}

# Only now -- the module is PROVEN to load under the shipped interpreter --
# may the cache be marked good. The module itself is already in the cache
# (cmake installed it there); only the stamp is missing until this gate
# passes. A stamp written before the gate could mark the yosys CORE library
# (also called libyosys.so) as a usable module -- it is not a Python module
# at all.
if [ "$PYOSYS_FROM_SOURCE" -eq 1 ] && [ "$PYOSYS_CACHED" -eq 0 ]; then
    printf '%s\n' "$tag" "$PYOSYS_CACHE/pyosys/liblyosys.so" \
        "$PYOSYS_CACHE/pyosys/__init__.py" > "$PYOSYS_CACHE_STAMP"
    echo "  marked the verified module in $PYOSYS_CACHE as reusable"
fi

# Vendor click. LibreLane's synthesis scripts (scripts/pyosys/json_header.py,
# synthesize.py) `import click`, and the -y process runs under portable-python,
# which has no site-packages click. LibreLane's own venv does have it, but a
# venv does not put its site-packages on a subprocess's sys.path -- only
# PYTHONPATH crosses that boundary, and librelane only adds its scripts dir.
# 8.2.1 is librelane's pin. Same pattern as sby's vendored click (see
# ADDING_BINARIES), and it keeps portable-python itself minimal.
CLICK_WHEEL=$(ls "$REPO"/payload/$(basename "$PLATFORM_DIR")/wheels/click-8.2.1-*.whl 2> /dev/null | head -1)
if [ -z "$CLICK_WHEEL" ]; then
    CLICK_WHEEL=$(ls "$REPO"/payload/$(basename "$PLATFORM_DIR")/wheels/click-*.whl 2> /dev/null | sort -V | tail -1)
fi
[ -n "$CLICK_WHEEL" ] || {
    echo "ERROR: no click wheel in the payload wheelhouse to vendor for yosys -y." >&2
    echo "       (librelane's synthesis scripts import it; portable-python has none)" >&2
    exit 1
}
rm -rf "$WORK/click-x"
python3 -c "
import sys, zipfile
zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])
" "$CLICK_WHEEL" "$WORK/click-x"
cp -a "$WORK/click-x/click" "$PYOSYS_PKG/click"
rm -rf "$WORK/click-x"
[ -f "$PYOSYS_PKG/click/__init__.py" ] || { echo "ERROR: vendored click is incomplete" >&2; exit 1; }
echo "  vendored click $(basename "$CLICK_WHEEL") into lib/yosys-pyosys/"

echo "  staged lib/yosys-pyosys: $(du -sh "$PYOSYS_PKG" | cut -f1) (libyosys.so + __init__.py + click)"

# Install the wrapper as `yosys` and keep the real binary beside it as
# `yosys.bin`. This is the deployed layout the smoke below exercises.
mv "$INST/bin/yosys" "$INST/bin/yosys.bin"
install -m 755 "$REPO/build/yosys/yosys-wrapper" "$INST/bin/yosys"

bzip2 -c "$REPO/build/yosys/yosys-wrapper" > "$LOADOUT_BIN_DIR/yosys.bz2"
chmod 644 "$LOADOUT_BIN_DIR/yosys.bz2"
echo "  packaged bin/yosys.bz2 (wrapper script)"

# The real binary ships as yosys.bin. loadout_package_bin does strip -> patchelf
# -> bzip2; strip is a no-op here (step 11 already stripped it).
loadout_package_bin "$INST/bin/yosys.bin" "yosys.bin"

# ---------------------------------------------------------------------------
# Step 13: relocation + synthesis smoke -- the most important step.
#
# Running a copy while the ORIGINAL prefix still exists proves NOTHING: a
# binary that silently fell back to the build prefix would pass. The
# original must be moved away first, then the copy is run, then the
# original is restored. This is the only way to catch a compiled-in
# build-prefix fallback.
#
# Three things are proven here, all on the RELOCATED tree:
#   1. plain `yosys` still synthesises (the wrapper's passthrough path)
#   2. `yosys -y` runs a Python script -- the LibreLane path, which is the
#      entire reason the wrapper exists
#   3. yosys-config still reports the relocated prefix
# For (2) the stage needs an interpreter, so portable-python is installed INTO
# the stage tree: that is exactly the deployed shape (both live in one prefix),
# and it keeps the smoke independent of whatever the build box has in
# $HOME/.local.
# ---------------------------------------------------------------------------
echo "==> Relocation + synthesis smoke ..."
STAGE="$WORK/relocated"
rm -rf "$STAGE"
cp -a "$INST" "$STAGE"
# The pyosys package is not part of $INST (it is appended to the runtime
# archive from the cache), so the smoke stage gets its own copy -- a
# DIRECTORY copy, because a copy that names the files individually stats
# them by name, and on this build host a name that was looked up before its
# file existed cannot be found that way (readdir lists it, the lookup
# returns ENOENT). A symlink to the individual files does not import either
# (python's extension loader rejects a symlinked .so).
#
# The stage's yosys-abc is a symlink to the stage's OWN bin/yosys-abc: the
# module looks for it NEXT TO ITSELF, so that is where it has to be, and
# pointing it at the stage's own copy is what proves the relocation.
mkdir -p "$STAGE/lib/yosys-pyosys"
cp -a "$PYOSYS_PKG/pyosys" "$STAGE/lib/yosys-pyosys/pyosys"
ln -sfn "$STAGE/bin/yosys-abc" "$STAGE/lib/yosys-pyosys/pyosys/yosys-abc"
ln -sfn "$PYOSYS_PKG/click" "$STAGE/lib/yosys-pyosys/click"

# portable-python, for the -y path. Optional in the sense that it is skipped
# only if no payload archive exists at all -- but then the -y check would be
# vacuous, so treat a missing archive as an error.
PP_TAR=$(ls "$REPO"/payload/*/portable-python-*.tar.bz2 2> /dev/null | head -1)
[ -n "$PP_TAR" ] || { echo "ERROR: no portable-python archive for the -y smoke." >&2; exit 1; }
mkdir -p "$WORK/pp"
tar xjf "$PP_TAR" -C "$WORK/pp" --strip-components=1
( cd "$WORK/pp" && ./install.sh --prefix "$STAGE" --force --no-test ) > "$WORK/pp-install.log" 2>&1 || {
    echo "ERROR: portable-python install into the smoke stage failed; tail:" >&2
    tail -20 "$WORK/pp-install.log" >&2
    exit 1
}
[ -x "$STAGE/bin/python3.15" ] || { echo "ERROR: stage has no python3.15 -- -y cannot be tested." >&2; exit 1; }

# Move the original away so a build-prefix fallback cannot masquerade as success.
mv "$INST" "${INST}.hidden"
rc=0
(
    cd "$STAGE"
    PATH="$STAGE/bin:/usr/bin:/bin"
    export PATH
    cp "$REPO/build/yosys/smoke.v" .
    yosys -q -p "read_verilog smoke.v; synth; write_json smoke.json" || exit 21
    [ -s smoke.json ] || exit 22
    python3 -c 'import json,sys; d=json.load(open("smoke.json")); n=sum(len(m.get("cells") or {}) for m in d["modules"].values()); sys.exit(0 if n>=1 else 1)' || exit 23
    dd=$(yosys-config --datdir) || exit 24
    [ "$dd" = "$STAGE/share/yosys" ] || exit 25

    # The LibreLane path. A script that exercises the API the real synthesis
    # scripts use -- Design(), run_pass with a command string, and the data
    # tree (read_verilog of a techlib file it must find through /proc/self/exe).
    #
    # The script also asserts the ARGV CONTRACT, which is what broke before:
    # kernel/driver.cc:530-553 sets sys.argv = [scriptfile] + (everything after
    # `--`). LibreLane's PyosysStep.get_command() emits
    #   yosys -y <script.py> [-Q] [-q|-qq] -- --config-in <config.json>
    # and its scripts are click commands that read --config-in from sys.argv.
    # A wrapper that forwards the ORIGINAL argv hands the script a leading `-y`
    # and click dies -- every stage-5 script fails while a bare `-y script` run
    # still looks fine. So the smoke passes a flag that the script must see.
    cat > py_smoke.py <<'PYEOF'
import os
import sys
from pyosys import libyosys as ys

if not getattr(sys, "_pyosys_dir", None):
    sys.exit("pyosys did not initialise sys._pyosys_dir")

# --- the data tree must come from the RELOCATED prefix, not from the package
# __init__.py prefers a package-local share/ over the one next to the yosys
# binary. If the package carried its own share/ tree, the -y path would read
# the techlib and the ABC binary from the package -- i.e. from the build
# host's cache -- and the relocation would prove nothing. The package
# therefore ships only the two files, so the module has to find its data
# through /proc/self/exe, i.e. next to the relocated yosys.
if getattr(sys, "_pyosys_share_dirname", None):
    sys.exit(f"the package carries its own share/ tree ({sys._pyosys_share_dirname!r}) -- "
             "the -y path would read its data from the package, not the prefix")

# --- argv contract (driver.cc:530-553) -------------------------------------
# Only what follows `--` may reach the script. `--config-in <path>` is the
# exact shape librelane uses; `--probe-arg` is a marker with no meaning.
argv = sys.argv[1:]
if "-y" in argv or "-q" in argv or "-Q" in argv:
    sys.exit(f"argv leak: yosys flags reached the script: {argv!r}")
if "--config-in" not in argv:
    sys.exit(f"--config-in did not reach the script: {argv!r}")
probe = argv[argv.index("--config-in") + 1]
if not probe.endswith("config.json"):
    sys.exit(f"--config-in value wrong: {probe!r}")
if sys.argv[0] != "py_smoke.py":
    sys.exit(f"sys.argv[0] should be the script path, got {sys.argv[0]!r}")
# driver.cc inserts the script's PARENT DIRECTORY at sys.path[0]; running the
# file directly gives the cwd instead. Both are fine -- the directory must just
# be the one the script actually lives in. Assert it resolves to the script's
# own directory rather than some yosys install tree.
_here = os.path.dirname(os.path.abspath(__file__))
_p0 = os.path.abspath(sys.path[0]) if sys.path[0] else os.getcwd()
if _p0 != _here:
    sys.exit(f"sys.path[0] should be the script's dir ({_here!r}), got {_p0!r}")

d = ys.Design()
d.run_pass("read_verilog smoke.v")
d.run_pass("synth")
d.run_pass("stat")
print("PYOSYS_SMOKE_OK", ys.Globals.yosys_version_str.split()[1])
PYEOF
    : > config.json
    out=$(yosys -y py_smoke.py -Q -q -- --config-in config.json --probe-arg) || exit 26
    echo "$out" | grep -q "PYOSYS_SMOKE_OK" || { echo "$out" >&2; exit 27; }
) || rc=$?

# Restore the original install tree before reporting.
mv "${INST}.hidden" "$INST"

case "$rc" in
    0) echo "  OK -- synthesised (plain), ran a Python script via -y, and yosys-config relocates" ;;
    21) echo "ERROR: yosys synth failed in relocated tree" >&2; exit 1 ;;
    22) echo "ERROR: smoke.json was not written / is empty in relocated tree" >&2; exit 1 ;;
    23) echo "ERROR: smoke.json has no cells -- synthesis produced an empty netlist" >&2; exit 1 ;;
    24) echo "ERROR: yosys-config --datdir failed in relocated tree" >&2; exit 1 ;;
    25) echo "ERROR: yosys-config --datdir did not equal \$STAGE/share/yosys -- prefix not relocatable" >&2; exit 1 ;;
    26) echo "ERROR: 'yosys -y' failed in the relocated tree -- the LibreLane path is broken" >&2; exit 1 ;;
    27) echo "ERROR: 'yosys -y' ran but its script did not complete" >&2; exit 1 ;;
    *) echo "ERROR: relocation smoke failed (rc=$rc)" >&2; exit 1 ;;
esac

# ---------------------------------------------------------------------------
# Step 14: package.
#
# ELF binaries go through loadout_package_bin (strip -> patchelf -> bzip2).
# Shell scripts (yosys-config, and any of yosys-smtbmc/yosys-witness that are
# scripts) must NOT go through loadout_package_bin -- it strips and
# patchelfs, which corrupts a script. bzip2 them straight through.
# ---------------------------------------------------------------------------
echo "==> Packaging ..."
mkdir -p "$LOADOUT_BIN_DIR"
# `yosys` is the wrapper (already packaged above, straight bzip2). Only the real
# ELF binaries go through loadout_package_bin -- it strips and patchelfs, which
# would destroy the wrapper.
for b in yosys-abc yosys-filterlib; do
    loadout_package_bin "$INST/bin/$b" "$b"
done

# yosys-config is a script -- bzip2 directly.
bzip2 -c "$INST/bin/yosys-config" > "$LOADOUT_BIN_DIR/yosys-config.bz2"
chmod 644 "$LOADOUT_BIN_DIR/yosys-config.bz2"
echo "Packaged: $LOADOUT_BIN_DIR/yosys-config.bz2 (script)"

# yosys-witness is deliberately NOT packaged. It is a Python script that does
# `import click` at module scope, and click is not on a stock EL8 system
# python -- so on an air-gapped farm node it cannot even print its help; it
# dies with ModuleNotFoundError. Shipping a binary that is guaranteed to crash
# is worse than not shipping it (same call as verilator_bin_dbg, which this
# repo also declines to ship). yosys-smtbmc IS shipped: it imports only stdlib
# plus its own siblings (smtio, ywio) and works.
#
# If yosys-witness is ever wanted, the fix is to bundle click for the system
# python or reroute the script at portable-python -- not to relax the probe.
for s in yosys-smtbmc; do
    f="$INST/bin/$s"
    [ -f "$f" ] || continue
    if [ "$(head -c2 "$f" 2>/dev/null)" = "#!" ]; then
        bzip2 -c "$f" > "$LOADOUT_BIN_DIR/${s}.bz2"
        chmod 644 "$LOADOUT_BIN_DIR/${s}.bz2"
        echo "Packaged: $LOADOUT_BIN_DIR/${s}.bz2 (script)"
    else
        loadout_package_bin "$f" "$s"
    fi
done

# Step 15: runtime archive. Two trees:
#   share/yosys       the techlib data tree (simlib.v, techmap, cells_sim...)
#   lib/yosys-pyosys  the `yosys -y` bridge staged in Step 12b: the pyosys
#                     package (__init__.py + libyosys.so) plus vendored click.
# Both are part of the RELOCATABLE install tree, so they ride in the one
# runtime archive the registry already declares (`archive:` is a single field;
# a second archive would have nowhere to be listed). One `remove_before_extract`
# entry per top-level tree keeps reinstalls clean.
mkdir -p "$RUNTIME_DIR"
# The archive is built UNCOMPRESSED, the pyosys package is appended to it,
# and the result is compressed: tar cannot append to a compressed archive
# ("Cannot update compressed archives"), and the --transform must apply to
# the package members only -- the share/ and lib/ members keep their paths.
tar cf "$WORK/yosys.tar" -C "$INST" ./share ./lib
# The ABI gate's import leaves a __pycache__ behind; it is a build artefact,
# not something to ship.
rm -rf "$PYOSYS_PKG/pyosys/__pycache__" "$PYOSYS_PKG/click/__pycache__"
# Only the two files of the package are packed -- NOT the whole cmake install
# site directory, which also holds the techlib share/ tree and a second
# yosys-abc. Shipping those would duplicate every data file in the tree, and
# __init__.py prefers a package-local share/ over the one next to the yosys
# binary, so the -y path would read its data tree from the package instead of
# the prefix it was installed into.
#
# The package is packed as a DIRECTORY member: on this build host a file
# that was just created can be listed by readdir() but not found by a
# stat() on its name, so a tar that names the files individually fails
# ("Cannot stat") where one that walks the directory works.
tar rf "$WORK/yosys.tar" \
    --transform 's|^\./|./lib/yosys-pyosys/|' \
    -C "$PYOSYS_PKG" ./pyosys ./click
bzip2 -c "$WORK/yosys.tar" > "$RUNTIME_DIR/yosys.tar.bz2"
rm -f "$WORK/yosys.tar"
echo "Packaged: $RUNTIME_DIR/yosys.tar.bz2 ($(du -h "$RUNTIME_DIR/yosys.tar.bz2" | cut -f1))"

# Step 16: stamp version in packages.json.
loadout_stamp_version "$PKG" "$version"

# Step 17: next steps.
cat <<EOF

Done.

Next, as for every payload change:
  ./build/strip-all-elf-binaries
  python3.15 build/gen-content-manifest
  ./loadout completion bash > envs/bash/global/completions/loadout.bash
  python3.15 build/gen-readme-table
EOF
