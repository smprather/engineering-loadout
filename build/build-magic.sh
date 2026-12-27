#!/usr/bin/env bash
# Build Magic VLSI layout tool 8.3.x for el8.x86_64.glibc2p28.
#
# Magic is the Berkeley layout editor (interactive layout, DRC, extraction,
# SPICE netlisting) and the @eda complement to KLayout / OpenROAD /
# xschem+ngspice.  It is a Tcl/Tk APPLICATION: magicexec is a wish
# replacement, the UI/command layer is lib/magic/tcl/magic.tcl and the
# netlisting/extraction engine is dlopen'd out of tclmagic.so.
#
# WHY Tcl/Tk 9 FROM THE PAYLOAD (not a private 8.6 like xschem)
# -------------------------------------------------------------
# Magic 8.3.710 has explicit Tcl 9 support (#if TCL_MAJOR_VERSION < 9 guards
# in database/, graphics/, dbwind/), and loadout already ships Tcl/Tk 9.0.3
# as the `tcl`/`tk` packages.  One Tcl/Tk story per host beats a third private
# copy (~20 MB), so this script links the PAYLOAD's own bytes:
#
#   payload/<platform>/lib64/libtcl9.0.so
#   payload/<platform>/lib64/libtcl9tk9.0.so   (Tk, combined with Tcl's ABI)
#
# TCL AND TK HEADERS are not shipped in the payload, so the pinned 9.0.3
# source tarballs are fetched and CONFIGURED only (never built/installed):
# configure generates tclConfig.sh/tkConfig.sh plus the generic/ headers the
# magic build includes.
#
# THE COMBINED TK LIB HAS NO SONAME.  Linking `-ltk9.0` against a file named
# libtk9.0.so would record NEEDED=libtk9.0.so -- a name nothing installs.  Tk
# 9's own configure names the library libtcl9tk9.0.so (TK_LIB_FILE), so the
# link line resolves to exactly the name the `tk` package installs.  This
# script ASSERTS magicexec's NEEDED entries name libtcl9tk9.0.so and
# libtcl9.0.so and never libtk9.0.so.
#
# NEVER STRIP OR PATCHELF libtcl9tk9.0.so.  It embeds Tk's script library in a
# zipfs image; a post-link rewrite shifts bytes and breaks the zip central
# directory (it shipped broken once).  It is owned by the `tk` package and is
# NOT part of Magic's archive -- this script asserts no copy is shipped here.
# (The Tk script tree the payload installs at <prefix>/lib/tk9.0 is the
# companion piece from the `tk` package; see build-tk.sh.)
#
# WHY CAD_ROOT + TK_LIBRARY IN THE LAUNCHER
# -----------------------------------------
# Magic resolves its runtime tree from $CAD_ROOT: $CAD_ROOT/magic/sys (tech
# files, .magicrc) and $CAD_ROOT/magic/tcl (magic.tcl, tclmagic.so).  It is
# exported as <prefix>/lib by our launcher, derived from $0 -- never a build
# prefix -- so a shared-prefix, ~/.local or --dest-dir/fake-HOME install all
# work after relocation.  The binary's compiled-in CAD_DIR/TCL_DIR/BIN_DIR
# fallbacks are configured to a neutral /usr/local and installed with
# `make install DESTDIR=...`, so the build machine's path is never baked in
# (asserted below).
#
# Tk's own executable-relative library search cannot work here: the real ELF
# lives at <prefix>/lib/magic/tcl/magicexec, so Tk looks for
# <prefix>/lib/magic/lib/tk9.0 instead of <prefix>/lib/tk9.0.  The launcher
# therefore exports TK_LIBRARY=<prefix>/lib/tk9.0 when that directory exists
# (Tcl needs no such variable: Tcl 9 embeds its script library in zipfs).
#
# PREREQUISITES (all baked into build/Dockerfile): gcc/g++, make, m4,
# X11/cairo/readline/zlib headers, tcl-devel/tk-devel (for the X11 build
# closure only -- we link the payload's 9.0.3, never the system 8.6),
# patchelf, xz, git, curl, Xvfb/xdpyinfo/xwininfo for the GUI smoke.
#
# Usage (run from any directory, inside the EL8 build container):
#   build/build-shell build/build-magic.sh --tag 8.3.710
#
# Measured build (2026-12-07, loadout-build container, 24 CPUs):
#   ~43 s end to end: Tcl/Tk configure + stub archives, magic compile +
#   install, batch + Xvfb GUI stage-verify, packaging, and the payload
#   strip/repack chain.

set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=build/lib.sh
. "$REPO/build/lib.sh"

CLONE_URL="https://github.com/RTimothyEdwards/magic.git"
RELEASES_URL="https://github.com/RTimothyEdwards/magic/tags"
PLATFORM_DIR="$REPO/payload/el8.x86_64.glibc2p28"
RUNTIME_DIR="$PLATFORM_DIR/runtime"
WORK_DIR="${MAGIC_WORKDIR:-${LOADOUT_BUILD_CACHE:-/cache}/magic-build}"
PATCHELF="${LOADOUT_PATCHELF:-/usr/bin/patchelf}"

# Pinned Tcl/Tk 9.0.3 sources -- the SAME tarballs the payload's tcl/tk were
# built from (Task 1's build-tk.sh uses these URLs).  Headers/config only.
TCL_VERSION="9.0.3"
TCL_URL="https://github.com/tcltk/tcl/releases/download/core-9-0-3/tcl9.0.3-src.tar.gz"
TK_URL="https://downloads.sourceforge.net/project/tcl/Tcl/9.0.3/tk9.0.3-src.tar.gz"
TCL_SHA256="2537ba0c86112c8c953f7c09d33f134dd45c0fb3a71f2d7f7691fd301d2c33a6"
TK_SHA256="bf344efadb618babb7933f69275620f72454d1c8220130da93e3f7feb0efbf9b"

tag=""
while [ "$#" -gt 0 ]; do
    case "$1" in
        --tag)
            shift
            [ "$#" -gt 0 ] || { echo "missing value for --tag" >&2; exit 2; }
            tag="$1"
            ;;
        -h|--help)
            sed -n '2,/^# Usage/p' "$0"
            exit 0
            ;;
        *) echo "unknown option: $1" >&2; exit 2 ;;
    esac
    shift
done

loadout_require_tag "$tag" "$0" "$RELEASES_URL" "8.3.710"
loadout_require_cmds git curl sha256sum tar xz make gcc m4 strip readelf file
[ -x "$PATCHELF" ] || { echo "ERROR: patchelf not found at $PATCHELF" >&2; exit 2; }

MAGIC_SRC="$WORK_DIR/magic-src"
MAGIC_BUILD="$WORK_DIR/magic-build"
MAGIC_INST="$WORK_DIR/magic-inst"
# The prefix magic is CONFIGURED for.  It is deliberately a neutral system
# path, and the real install is staged with `make install DESTDIR=...`: the
# compiled-in CAD_DIR/TCL_DIR/BIN_DIR fallbacks (used only when CAD_ROOT is
# unset) must never name the build machine.  The launcher always exports
# CAD_ROOT, so these defaults are inert on a deployed host.
MAGIC_COMPILE_PREFIX="/usr/local"
MAGIC_TREE="$MAGIC_INST$MAGIC_COMPILE_PREFIX"
STAGE_LIB="$WORK_DIR/stage-lib"
STAGE="$WORK_DIR/stage"
VERIFY="$WORK_DIR/verify"

mkdir -p "$WORK_DIR"
cd "$WORK_DIR"

# -- fetch + verify the pinned Tcl/Tk 9.0.3 sources ---------------------------
fetch_verified() {
    local url="$1" sha="$2" out="$3"
    if [ ! -f "$out" ] || [ "$(sha256sum "$out" | cut -d' ' -f1)" != "$sha" ]; then
        echo "==> Fetching $out ..."
        curl -fsSL "$url" -o "$out.tmp"
        echo "$sha  $out.tmp" | sha256sum -c -
        mv "$out.tmp" "$out"
    else
        echo "  cached $out (sha256 $sha)"
    fi
}

# Always re-extract and re-configure: cheap (seconds) and immune to a stale
# config.sh generated against a different WORK_DIR.
echo "==> Staging Tcl/Tk ${TCL_VERSION} sources ..."
fetch_verified "$TCL_URL" "$TCL_SHA256" "tcl${TCL_VERSION}-src.tar.gz"
fetch_verified "$TK_URL" "$TK_SHA256" "tk${TCL_VERSION}-src.tar.gz"
rm -rf "tcl${TCL_VERSION}" "tk${TCL_VERSION}"
tar xzf "tcl${TCL_VERSION}-src.tar.gz"
tar xzf "tk${TCL_VERSION}-src.tar.gz"

TCL_BUILD="$WORK_DIR/tcl${TCL_VERSION}/unix"
TK_BUILD="$WORK_DIR/tk${TCL_VERSION}/unix"
TCL_GENERIC="$WORK_DIR/tcl${TCL_VERSION}/generic"
TK_GENERIC="$WORK_DIR/tk${TCL_VERSION}/generic"
TCL_PREFIX="$WORK_DIR/tcl-prefix"
TK_PREFIX="$WORK_DIR/tk-prefix"

# Decompress the PAYLOAD's own Tcl/Tk shared objects into a staging lib dir.
# These exact bytes are what installs on a user's machine; the magic link
# resolves against them, never against the container's system Tcl/Tk 8.6.
# libtcl9tk9.0.so is only READ here -- never strip/patchelf (see header).
echo "==> Staging payload Tcl/Tk libraries for linking ..."
rm -rf "$STAGE_LIB"
mkdir -p "$STAGE_LIB"
for l in libtcl9.0.so libtcl9tk9.0.so; do
    xz -dc "$PLATFORM_DIR/lib64/$l.xz" > "$STAGE_LIB/$l"
done

echo "==> Configuring Tcl ${TCL_VERSION} (headers/config.sh only, no build) ..."
(
    cd "$TCL_BUILD"
    ./configure --prefix="$TCL_PREFIX" > "$WORK_DIR/tcl-configure.log" 2>&1 || {
        echo "ERROR: Tcl configure failed" >&2
        tail -30 "$WORK_DIR/tcl-configure.log" >&2
        exit 1
    }
)
[ -f "$TCL_BUILD/tclConfig.sh" ] || { echo "ERROR: tclConfig.sh not generated" >&2; exit 1; }

echo "==> Configuring Tk ${TCL_VERSION} (headers/config.sh only, no build) ..."
# Tk's configure link-tests against Tcl, which we did not build: point the
# linker at the staged payload libtcl9.0.so.
(
    cd "$TK_BUILD"
    LDFLAGS="-L$STAGE_LIB" ./configure --prefix="$TK_PREFIX" \
        --with-tcl="$TCL_BUILD" --with-tclinclude="$TCL_GENERIC" \
        > "$WORK_DIR/tk-configure.log" 2>&1 || {
        echo "ERROR: Tk configure failed" >&2
        tail -30 "$WORK_DIR/tk-configure.log" >&2
        exit 1
    }
)
[ -f "$TK_BUILD/tkConfig.sh" ] || { echo "ERROR: tkConfig.sh not generated" >&2; exit 1; }

# The stub archives are what tclmagic.so links: magic compiles its Tcl module
# with -DUSE_TCL_STUBS/-DUSE_TK_STUBS, so tclStubsPtr/tkStubsPtr must be
# DEFINED in tclmagic.so (the payload libs do not export them -- verified).
# These are two single-file archives, not a Tcl/Tk build.
echo "==> Building the Tcl/Tk stub archives (needed by tclmagic.so) ..."
make -C "$TCL_BUILD" libtclstub.a > /dev/null
make -C "$TK_BUILD" libtkstub.a > /dev/null

# Point the config.sh library specs at the staged payload bytes / stub
# archives instead of the never-installed scratch prefixes.  Idempotent sed.
set_config_var() {
    local file="$1" var="$2" value="$3"
    sed -i "s|^${var}=.*|${var}='${value}'|" "$file"
    grep -q "^${var}='${value}'$" "$file" || {
        echo "ERROR: could not set ${var} in $file" >&2
        exit 1
    }
}
set_config_var "$TCL_BUILD/tclConfig.sh" TCL_LIB_SPEC "-L$STAGE_LIB -ltcl9.0"
set_config_var "$TCL_BUILD/tclConfig.sh" TCL_STUB_LIB_SPEC "-L$TCL_BUILD -ltclstub"
set_config_var "$TCL_BUILD/tclConfig.sh" TCL_INCLUDE_SPEC "-I$TCL_GENERIC"
set_config_var "$TK_BUILD/tkConfig.sh" TK_LIB_SPEC "-L$STAGE_LIB -ltcl9tk9.0"
set_config_var "$TK_BUILD/tkConfig.sh" TK_STUB_LIB_SPEC "-L$TK_BUILD -ltkstub"
set_config_var "$TK_BUILD/tkConfig.sh" TK_INCLUDE_SPEC "-I$TK_GENERIC"

# -- fetch Magic --------------------------------------------------------------
echo "==> Checking out magic ${tag} ..."
if [ ! -d "$MAGIC_SRC/.git" ]; then
    git clone --quiet "$CLONE_URL" "$MAGIC_SRC"
fi
git -C "$MAGIC_SRC" fetch --quiet --tags --force origin
git -C "$MAGIC_SRC" checkout --quiet --force "refs/tags/$tag"
echo "  $(git -C "$MAGIC_SRC" log -1 --oneline)"

# -- configure + build + install ---------------------------------------------
rm -rf "$MAGIC_BUILD" "$MAGIC_INST"
mkdir -p "$MAGIC_BUILD" "$MAGIC_INST"
cd "$MAGIC_BUILD"

echo "==> Configuring magic ..."
"$MAGIC_SRC/configure" --prefix="$MAGIC_COMPILE_PREFIX" \
    --with-tcl="$TCL_BUILD" --with-tk="$TK_BUILD" \
    --with-tclincls="$TCL_GENERIC" --with-tkincls="$TK_GENERIC" \
    --with-tcllibs="$STAGE_LIB" --with-tklibs="$STAGE_LIB" \
    --without-opengl --disable-ccache --disable-magic-builddate \
    > "$WORK_DIR/magic-configure.log" 2>&1 || {
    echo "ERROR: magic configure failed" >&2
    tail -40 "$WORK_DIR/magic-configure.log" >&2
    exit 1
}
tail -16 "$WORK_DIR/magic-configure.log"

# The Tk spec must name the payload's combined Tcl+Tk library.  A fallback to
# libtk9.0.so would record NEEDED=libtk9.0.so (nothing installs that name).
NOSTUB_SPEC=$(sed -n 's/^LIB_SPECS_NOSTUB[[:space:]]*=[[:space:]]*//p' defs.mak)
echo "  LIB_SPECS_NOSTUB: $NOSTUB_SPEC"
case "$NOSTUB_SPEC" in
    *-ltcl9tk9.0*) ;;
    *) echo "ERROR: Tk lib spec does not name libtcl9tk9.0.so: $NOSTUB_SPEC" >&2; exit 1 ;;
esac
case "$NOSTUB_SPEC" in
    *-ltk9.0*) echo "ERROR: Tk lib spec fell back to libtk9.0.so: $NOSTUB_SPEC" >&2; exit 1 ;;
esac
TCL_LIB_DIR=$(sed -n 's/^TCL_LIB_DIR[[:space:]]*=[[:space:]]*//p' defs.mak)
[ "$TCL_LIB_DIR" = "$STAGE_LIB" ] || {
    echo "ERROR: TCL_LIB_DIR is '$TCL_LIB_DIR', expected $STAGE_LIB" >&2
    exit 1
}

echo "==> Building magic (make -j$(nproc)) ..."
make -j"$(nproc)" > "$WORK_DIR/magic-make.log" 2>&1 || {
    echo "ERROR: magic build failed" >&2
    tail -40 "$WORK_DIR/magic-make.log" >&2
    exit 1
}

echo "==> Installing magic into the scratch prefix (DESTDIR) ..."
make install DESTDIR="$MAGIC_INST" > "$WORK_DIR/magic-install.log" 2>&1 || {
    echo "ERROR: magic install failed" >&2
    tail -40 "$WORK_DIR/magic-install.log" >&2
    exit 1
}

for f in bin/magic bin/ext2spice bin/ext2sim \
         lib/magic/tcl/magic.tcl lib/magic/tcl/magicexec \
         lib/magic/tcl/magicdnull lib/magic/tcl/tclmagic.so \
         lib/magic/sys/.magicrc; do
    [ -e "$MAGIC_TREE/$f" ] || { echo "ERROR: $MAGIC_TREE/$f missing after install" >&2; exit 1; }
done

# NEEDED assertion: the names must be the ones the tcl/tk packages install.
MAGICEXEC_NEEDED=$(readelf -d "$MAGIC_TREE/lib/magic/tcl/magicexec" | sed -n 's/.*(NEEDED).*\[\(.*\)\]/\1/p')
echo "  magicexec NEEDED: $(echo "$MAGICEXEC_NEEDED" | tr '\n' ' ')"
for want in libtcl9tk9.0.so libtcl9.0.so; do
    echo "$MAGICEXEC_NEEDED" | grep -qx "$want" || {
        echo "ERROR: magicexec NEEDED is missing $want" >&2
        exit 1
    }
done
if echo "$MAGICEXEC_NEEDED" | grep -qE '^libtk9\.0\.so$|^libtcl8\.6\.so$|^libtk8\.6\.so$'; then
    echo "ERROR: magicexec NEEDED names a library nothing installs: $MAGICEXEC_NEEDED" >&2
    exit 1
fi

# -- stage the relocatable runtime tree + launchers --------------------------
echo "==> Staging the runtime tree ..."
rm -rf "$STAGE"
mkdir -p "$STAGE/bin" "$STAGE/lib" "$STAGE/share"
cp -a "$MAGIC_TREE/bin/." "$STAGE/bin/"
cp -a "$MAGIC_TREE/lib/magic" "$STAGE/lib/magic"
# Shipped documentation/man pages (the design's non-goal: no LaTeX rebuild;
# install what upstream built).
[ -d "$MAGIC_TREE/share/man" ] && cp -a "$MAGIC_TREE/share/man" "$STAGE/share/man"
# The upstream bin/magic shell script carries a compile-time fallback and
# execs tkcon; ours replaces it (below).
rm -f "$STAGE/bin/magic"

# Inline the shared GUI env-adaptation block at build time: the installed
# launcher must stay self-contained (no repo runtime dependency).
GUI_ENV_BLOCK="$REPO/build/gui-wrapper-env.sh"
[ -r "$GUI_ENV_BLOCK" ] || { echo "ERROR: missing $GUI_ENV_BLOCK" >&2; exit 1; }
# COMPOSITION INVARIANT: every concatenated fragment must end in a newline or
# its last line fuses with the next fragment's first.
[ -n "$(tail -c1 "$GUI_ENV_BLOCK")" ] && {
    echo "ERROR: $GUI_ENV_BLOCK does not end in a newline" >&2
    exit 1
}

{
    printf '#!/bin/sh\n'
    printf '# loadout magic launcher -- relocation + host-env adaptation ONLY.\n'
    printf '# The runtime tree is $prefix/lib/magic; the real ELFs are\n'
    printf '# lib/magic/tcl/{magicexec,magicdnull}. Composed of: prefix header +\n'
    printf '# build/gui-wrapper-env.sh + the CAD_ROOT/TK_LIBRARY handoff.\n'
    # shellcheck disable=SC2016  # writing a shell script: $ must stay literal
    printf '%s\n' '# Follow a symlink to this launcher (~/bin/x -> <prefix>/bin/x).'
    printf '%s\n' '_self=$0'
    printf '%s\n' '[ -L "$_self" ] && _self=$(readlink -f -- "$_self")'
    printf 'prefix=$(CDPATH= cd -- "$(dirname -- "$_self")/.." && pwd -P)\n'
    printf 'CAD_ROOT="$prefix/lib"\n'
    printf 'export CAD_ROOT\n'
    printf '# Tk cannot find its script tree from lib/magic/tcl/ (executable-relative\n'
    printf '# search would look in lib/magic/lib/tk9.0); point it at the tk package.\n'
    printf 'if [ -d "$prefix/lib/tk9.0" ]; then TK_LIBRARY="$prefix/lib/tk9.0"; export TK_LIBRARY; fi\n'
    printf '# tkcon.tcl (the -console path) re-execs itself under wish.\n'
    printf 'if [ -x "$prefix/bin/wish" ]; then MAGIC_WISH="$prefix/bin/wish"; export MAGIC_WISH; fi\n'
    cat "$GUI_ENV_BLOCK"
    printf 'case " $* " in\n'
    printf '    *" --version "*|*" --commit "*|*" --prefix "*)\n'
    printf '        exec "$CAD_ROOT/magic/tcl/magicdnull" -dnull -nowrapper "$@" ;;\n'
    printf '    # Batch mode: mirror upstream magic.sh, which runs magicdnull for -dnull\n'
    printf '    # (magicexec always initializes Tk and needs a display).\n'
    printf '    *" -dnull "*)\n'
    printf '        exec "$CAD_ROOT/magic/tcl/magicdnull" -nowrapper "$@" ;;\n'
    printf 'esac\n'
    printf 'exec "$CAD_ROOT/magic/tcl/magicexec" -- "$@"\n'
} > "$STAGE/bin/magic"
chmod 755 "$STAGE/bin/magic"

# ext2spice/ext2sim: upstream's installed scripts already locate everything
# through $CAD_ROOT/magic/tcl, but nothing sets CAD_ROOT when they are run
# directly.  Prepend the same $0-derived prefix so they work standalone.
for s in ext2spice ext2sim; do
    [ -f "$STAGE/bin/$s" ] || continue
    {
        head -1 "$STAGE/bin/$s"
        printf '# loadout: derive CAD_ROOT from this script'"'"'s install location.\n'
        # shellcheck disable=SC2016  # writing a shell script: $ must stay literal
        printf '%s\n' '# Follow a symlink to this launcher (~/bin/x -> <prefix>/bin/x).'
        printf '%s\n' '_self=$0'
        printf '%s\n' '[ -L "$_self" ] && _self=$(readlink -f -- "$_self")'
        printf 'prefix=$(CDPATH= cd -- "$(dirname -- "$_self")/.." && pwd -P)\n'
        printf 'CAD_ROOT="$prefix/lib"\n'
        printf 'export CAD_ROOT\n'
        tail -n +2 "$STAGE/bin/$s"
    } > "$STAGE/bin/$s.new"
    mv "$STAGE/bin/$s.new" "$STAGE/bin/$s"
    chmod 755 "$STAGE/bin/$s"
done

# The launcher must not embed any build path.
if grep -q "$WORK_DIR\|$MAGIC_INST" "$STAGE/bin/magic"; then
    echo "ERROR: launcher embeds a build path" >&2
    exit 1
fi

# -- strip + RPATH every ELF (strip FIRST, patchelf SECOND) -------------------
# ORDER IS LOAD-BEARING: stripping after patchelf moves .dynstr outside
# PT_LOAD and the binary dies with "no version information available" /
# undefined symbols (the payload-wide rule in AGENTS.md).
echo "==> Stripping and setting RPATHs ..."
mapfile -t ELFS < <(find "$STAGE" -type f -print0 | xargs -0 -r file | awk -F: '/ELF/ {print $1}')
[ "${#ELFS[@]}" -gt 0 ] || { echo "ERROR: no ELF found in the staged tree" >&2; exit 1; }
for elf in "${ELFS[@]}"; do
    rel="${elf#"$STAGE"/}"
    case "$rel" in
        lib/magic/tcl/magicexec|lib/magic/tcl/magicdnull)
            # <prefix>/lib/magic/tcl -> ../../../lib64 = <prefix>/lib64
            # shellcheck disable=SC2016  # $ORIGIN is a literal ld.so token
            rpath='$ORIGIN/../../../lib64:$ORIGIN/../../../lib'
            ;;
        lib/magic/tcl/tclmagic.so)
            # dlopen'd: $ORIGIN first (its siblings), then the prefix libs.
            # shellcheck disable=SC2016
            rpath='$ORIGIN:$ORIGIN/../../../lib64:$ORIGIN/../../../lib'
            ;;
        bin/*)
            rpath='$ORIGIN/../lib64:$ORIGIN/../lib'
            ;;
        *)
            echo "ERROR: unclassified ELF in the runtime tree: $rel" >&2
            exit 1
            ;;
    esac
    chmod u+w "$elf"
    strip "$elf"
    "$PATCHELF" --set-rpath "$rpath" "$elf"
    # RUNPATH (not the obsolete DT_RPATH): LD_LIBRARY_PATH must still outrank
    # the baked path, and a DT_RPATH anywhere poisons the whole process.
    if readelf -d "$elf" | grep -q '(RPATH)'; then
        echo "ERROR: DT_RPATH survived in $rel (would disable RUNPATH for the process)" >&2
        exit 1
    fi
    readelf -d "$elf" | grep -q '(RUNPATH)' || {
        echo "ERROR: no RUNPATH in $rel" >&2
        exit 1
    }
done

# NEVER-STrip rule, asserted on the staged tree.
if find "$STAGE" -name 'libtcl9tk9.0.so*' | grep -q .; then
    echo "ERROR: libtcl9tk9.0.so was copied into magic's tree (must stay tk-owned)" >&2
    exit 1
fi

# No shipped file (text or ELF) may name the build prefix: a relocated tree
# must never depend on the build machine.  grep -a reads binaries too.
echo "==> Checking no shipped file embeds the build prefix ..."
while IFS= read -r -d '' f; do
    if grep -aqF "$WORK_DIR" "$f"; then
        echo "ERROR: $f embeds the build prefix $WORK_DIR" >&2
        exit 1
    fi
done < <(find "$STAGE" -type f -print0)

# -- stage-verify: relocate, hide the build prefix, batch + GUI --------------
echo "==> Stage-verify (build prefix moved away) ..."
rm -rf "$VERIFY"
cp -a "$STAGE" "$VERIFY"
# Simulate the dependencies a deployed install has: the payload Tcl/Tk libs in
# <prefix>/lib64 and the Tk script tree from the tk package in <prefix>/lib.
mkdir -p "$VERIFY/lib64"
for l in libtcl9.0.so libtcl9tk9.0.so; do
    xz -dc "$PLATFORM_DIR/lib64/$l.xz" > "$VERIFY/lib64/$l"
done
tar xJf "$PLATFORM_DIR/runtime/tk.tar.xz" -C "$VERIFY"

restore_prefix() {
    [ -d "$MAGIC_INST.hidden" ] && mv "$MAGIC_INST.hidden" "$MAGIC_INST"
    return 0
}
trap restore_prefix EXIT
mv "$MAGIC_INST" "$MAGIC_INST.hidden"

# Every RUNPATH element must resolve.  The container has system X11/cairo, so
# a wrong depth could still pass the smoke here and only break on a host
# without those sonames -- check the paths directly.
for rel in lib/magic/tcl/magicexec lib/magic/tcl/tclmagic.so; do
    rp=$(readelf -d "$VERIFY/$rel" | sed -n 's/.*runpath: \[\(.*\)\]/\1/p')
    echo "  $rel RUNPATH: $rp"
    IFS=: read -r -a rp_parts <<< "$rp"
    for part in "${rp_parts[@]}"; do
        resolved=${part//\$ORIGIN/$(dirname "$VERIFY/$rel")}
        norm=$(realpath -m "$resolved")
        [ -d "$norm" ] || {
            echo "ERROR: RUNPATH element $part resolves to missing dir $norm" >&2
            exit 1
        }
    done
done

cd "$VERIFY"
# A tiny NMOS: polysilicon crossing ndiffusion over a 40x10 diffusion strip.
cat > tiny.mag <<'MAG'
magic
tech scmos
timestamp 0
<< polysilicon >>
rect 10 0 20 30
<< ndiffusion >>
rect 0 0 40 10
<< end >>
MAG

echo "==> Stage-verify: batch extraction + SPICE netlist ..."
printf 'load tiny.mag\nextract all\next2spice\nquit -noprompt\n' \
    | env -u DISPLAY ./bin/magic -dnull -noconsole > "$WORK_DIR/batch.log" 2>&1 || {
    echo "ERROR: batch magic failed" >&2
    tail -30 "$WORK_DIR/batch.log" >&2
    exit 1
}
[ -f tiny.spice ] || {
    echo "ERROR: ext2spice produced no tiny.spice" >&2
    tail -30 "$WORK_DIR/batch.log" >&2
    exit 1
}
grep -Eq '^M[0-9]+ ' tiny.spice || {
    echo "ERROR: no MOSFET device line in the extracted netlist:" >&2
    cat tiny.spice >&2
    exit 1
}
echo "  OK: device line in tiny.spice: $(grep -E '^M[0-9]+ ' tiny.spice | head -1)"

if command -v Xvfb > /dev/null 2>&1 && command -v xwininfo > /dev/null 2>&1; then
    echo "==> Stage-verify: GUI under Xvfb ..."
    disp=""
    for n in 98 97 96 95 94; do
        if [ ! -e "/tmp/.X${n}-lock" ]; then disp=":$n"; break; fi
    done
    [ -n "$disp" ] || { echo "ERROR: no free X display number" >&2; exit 1; }
    Xvfb "$disp" -screen 0 1280x1024x24 > /dev/null 2>&1 &
    xvfb_pid=$!
    trap 'kill $xvfb_pid 2>/dev/null || true; restore_prefix' EXIT
    for _ in $(seq 1 20); do
        DISPLAY="$disp" xdpyinfo > /dev/null 2>&1 && break
        sleep 0.25
    done
    {
        printf 'update\n'
        printf 'puts "TKCMD=[winfo screenwidth .] MAP=[expr {[winfo exists .layout1] && [winfo ismapped .layout1]}]"\n'
        printf 'after 20000 {exit}\n'
    } > gui.cmd
    DISPLAY="$disp" timeout 60 ./bin/magic -d XR -noconsole tiny.mag \
        < gui.cmd > "$WORK_DIR/gui.log" 2>&1 &
    gui_pid=$!
    # Poll for the layout window instead of a fixed sleep: the window is what
    # this check is about, and a slow container must not turn it flaky.
    for _ in $(seq 1 20); do
        DISPLAY="$disp" xwininfo -root -tree > "$WORK_DIR/xwininfo.txt" 2>&1 || true
        grep -q '"tiny"' "$WORK_DIR/xwininfo.txt" && break
        sleep 0.5
    done
    kill "$gui_pid" 2>/dev/null || true
    wait "$gui_pid" 2>/dev/null || true
    kill "$xvfb_pid" 2>/dev/null || true
    wait "$xvfb_pid" 2>/dev/null || true
    trap restore_prefix EXIT

    grep -q 'TKCMD=1280 MAP=1' "$WORK_DIR/gui.log" || {
        echo "ERROR: GUI Tk command failed or layout window not mapped" >&2
        tail -30 "$WORK_DIR/gui.log" >&2
        exit 1
    }
    grep -q '"tiny"' "$WORK_DIR/xwininfo.txt" || {
        echo "ERROR: no mapped Magic layout window for cell tiny in xwininfo" >&2
        head -30 "$WORK_DIR/xwininfo.txt" >&2
        exit 1
    }
    echo "  OK: layout window mapped and Tk command succeeded ($(grep 'TKCMD=' "$WORK_DIR/gui.log"))"
else
    echo "  (Xvfb/xwininfo not present -- skipping GUI stage-verify)"
fi

restore_prefix
trap - EXIT

# -- package ------------------------------------------------------------------
echo "==> Packaging ..."
mkdir -p "$RUNTIME_DIR"
tar --use-compress-program='xz -6 -T1' -cf "$RUNTIME_DIR/magic.tar.xz" -C "$STAGE" ./bin ./lib/magic ./share/man
echo "  Wrote $RUNTIME_DIR/magic.tar.xz ($(wc -c < "$RUNTIME_DIR/magic.tar.xz" | tr -d ' ') bytes)"

tar tJf "$RUNTIME_DIR/magic.tar.xz" > "$WORK_DIR/archive-list.txt"
for f in ./bin/magic ./bin/ext2spice ./bin/ext2sim \
         ./lib/magic/tcl/magic.tcl ./lib/magic/tcl/magicexec \
         ./lib/magic/tcl/magicdnull ./lib/magic/tcl/tclmagic.so \
         ./lib/magic/sys/.magicrc; do
    grep -qxF "$f" "$WORK_DIR/archive-list.txt" || {
        echo "ERROR: $f missing from magic.tar.xz" >&2
        exit 1
    }
done
if grep -q 'libtcl9tk9' "$WORK_DIR/archive-list.txt"; then
    echo "ERROR: magic.tar.xz contains a copy of libtcl9tk9.0.so" >&2
    exit 1
fi

# -- payload chain: strip/repack, then sizes + manifest ----------------------
# strip-all-elf-binaries records the archive in .strip-manifest and regenerates
# installed-sizes.json then .content-manifest in the documented order.  It
# needs the bundled 3.14/3.15 interpreter (PEP 758 syntax).
PY=
for cand in "$REPO/.loadout-bootstrap/bin/python3.15" "$HOME/.local/bin/python3.15" \
            "$(command -v python3.15 || true)" "$(command -v python3 || true)"; do
    if [ -n "$cand" ] && [ -x "$cand" ]; then PY="$cand"; break; fi
done
[ -n "$PY" ] || { echo "ERROR: no python3.15/python3 interpreter found for strip" >&2; exit 1; }
echo "==> Running strip-all-elf-binaries ..."
"$PY" "$REPO/build/strip-all-elf-binaries"
# The payload chain may have repacked the archive: re-check its contents.
# (List to a file first: under `set -o pipefail` a `grep -q` that exits on the
# first match SIGPIPEs tar, and the pipeline would report a false failure.)
tar tJf "$RUNTIME_DIR/magic.tar.xz" > "$WORK_DIR/archive-list-after.txt"
grep -qxF ./lib/magic/tcl/magic.tcl "$WORK_DIR/archive-list-after.txt" || {
    echo "ERROR: magic.tar.xz lost its sentinel after the strip chain" >&2
    exit 1
}
if grep -q 'libtcl9tk9' "$WORK_DIR/archive-list-after.txt"; then
    echo "ERROR: libtcl9tk9.0.so appeared in magic.tar.xz" >&2
    exit 1
fi

echo ""
echo "Done. Produced:"
echo "  $RUNTIME_DIR/magic.tar.xz"
echo ""
echo "Reminders:"
echo "  - verify the payload maps: python3.15 build/gen-installed-sizes --check"
echo "                             python3.15 build/gen-content-manifest --check"
echo "  - the magic registry entry is Task 3's job (payload/packages.json)"
echo "  - build/ADDING_BINARIES.md note is MANDATORY"
