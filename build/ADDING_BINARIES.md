# Adding Pre-Built Binaries

Reference for the build machine and the full workflow for adding a new binary.

## Build Machine

The EL8 build machine is the **`loadout-build` docker container** (`build/Dockerfile`, base `almalinux:8.10`, entered via `build/build-shell [cmd]`). The dev platform moved 2026-09-01 from AlmaLinux 8.10 WSL2 to CachyOS (Arch-family, glibc 2.44, kernel 6.x) — compiling/packaging/payload-mutating work NEVER happens on the native host (cross-compiling from Arch is forbidden: configure/run probes would probe the 6.x kernel / glibc 2.44 host, the build-box-masking bug class; and CachyOS bzip2 1.0.8 doesn't byte-round-trip EL8's 1.0.6). LLVM 23 (portable-python's PGO/LTO/BOLT toolchain) lives at `~/.local/bin` on the host and runs inside the container — bind-mount it read-only. `--network=none` is a TEST-time rule only; image builds + dnf inside the container may use the network.

Platform directory: `el8.x86_64.glibc2p28`

## Payload compression: xz, preset `-6 -T1`

Every payload artifact (binaries, shared libs, runtime/portable archives,
tree-sitter parsers) is **xz**, and every compressor invocation is
**`xz -6 -T1`**: `xz` alone, `tar cJf`, `tar --xz` or `xz -T0` are all wrong.
`-6` matches Python's `lzma` preset 6 in `build/strip-all-elf-binaries`, so
both packaging paths agree; `-T1` is load-bearing because xz >= 5.6 defaults
to `-T0` (one worker per CPU) and multithreaded xz splits the input into a
block layout that depends on the host's core count -- the same tree then
compresses to different bytes and every `.content-manifest` entry churns.
`tests/payload-xz-only` (T1) fails on a `.bz2` under `payload/`, on an
unpinned compressor in `build/`, and if `build/lib.sh` stops using the preset.

The per-tool notes further down were written before the 2026-12-08 migration:
where a recipe still shows `bzip2`/`.bz2`, the packaging step is `xz -6 -T1`
and the artifact ends in `.xz` (size figures there are the original bzip2
measurements, not xz ones).

Inside the container:
```
ldd --version -> ldd (GNU libc) 2.28
gcc --version -> gcc 8.5.0 (base system compiler, too old for most modern software)
cmake --version -> 4.4.3 (Kitware binary tarball, NOT dnf's 3.26 -- EL8's cmake has
                    the nvim-blocking bug class and source-building cmake wastes
                    ~30 min per image rebuild)
ninja --version -> 1.8.2 (dnf; nvim builds use -G Ninja)
```

GCC 14 via gcc-toolset-14 (in the image, enabled per-script via build/lib.sh's `loadout_enable_gcc_toolset`):
```bash
sudo dnf install -y gcc-toolset-14 gcc-toolset-14-gcc-c++
. /opt/rh/gcc-toolset-14/enable
```

Enabled repos: appstream, baseos, epel, extras, powertools + *-source repos (for `dnf download --source`).

### Notable devel packages already installed

X11 full stack, cairo, pango, readline, ncurses, libpng, freetype, fontconfig, xz, bzip2, expat,
uuid, zlib, libwebp, libtiff, libjpeg-turbo, glib2, harfbuzz, fribidi, pixman, pcre/pcre2,
openssl, elfutils, libxml2, xxhash, lz4, zstd, libevent.

**Not available anywhere** (not in appstream/baseos/epel/powertools):
- `libgd-devel` -- must build libgd from source if gd-based terminals needed

## Workflow

### 0. Use build/lib.sh in build scripts

New `build/build-*.sh` scripts should source the shared helper library
instead of re-pasting the boilerplate:

```sh
REPO="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=lib.sh
. "$REPO/build/lib.sh"
...
loadout_require_tag "$tag" "$0" "https://github.com/<org>/<tool>/releases" "vX.Y.Z"
loadout_enable_gcc_toolset
loadout_require_cmds cargo git            # or autoconf gcc make ...
...build...
loadout_package_bin "$BUILT_BIN" <stem>   # strip -> patchelf -> xz -6 -T1 -> payload bin dir
loadout_stamp_version <pkg> "${tag#v}"    # surgical packages.json version bump
loadout_report_max_glibc "$BUILT_BIN"
```

`build-models.sh`, `build-tmux.sh`, and `build-zsh.sh` are the converted
exemplars; the remaining scripts still inline the boilerplate and can be
converted opportunistically when next touched.

### 1. Get the binary

**From repo RPM** (easiest):
```bash
sudo dnf install -y <package>
which <binary>
```

**From source** (when repo version is too old or has unwanted deps):
```bash
cd /tmp
curl -L -o src.tar.gz <url>
tar xzf src.tar.gz && cd <srcdir>
./configure --prefix=/tmp/<name>-install [options]
make -j$(nproc) && make install
```

### 2. Audit dependencies

```bash
ldd /path/to/binary
```

Compare against already-bundled libs in `lib64/`. Anything already there: free.
Anything missing: decide whether to bundle or accept as system dependency.

**NEVER bundle these -- they must come from the system:**

- **glibc components**: `libc.so.6`, `libm.so.6`, `libpthread.so.0`, `libdl.so.2`, `librt.so.1` -- must match the system's `ld-linux.so.2` exactly or you get `undefined symbol: _dl_audit_symbind_alt, version GLIBC_PRIVATE` crashes. Every EL8 system has glibc 2.28; never needed in the bundle.
- **OpenGL dispatcher**: `libGL.so.1`, `libGLX.so.0`, `libGLdispatch.so.0` -- must be the system's display-driver-linked version. Bundling causes crashes or wrong driver selection. Qt5 and GTK3 can be built without OpenGL (use `--no-opengl` or equivalent).
- **C++ runtime**: `libstdc++.so.6`, `libgcc_s.so.1` -- present on all EL8 systems; version mismatches with C++ exceptions are subtle.

If any of these appear in `lib64/` from a previous mistake, remove them and purge from `~/.local/lib64` on deployed systems.

**Safe to bundle**: everything else -- libz, libpng, libX11, libreadline, libncurses, libfreetype, libfontconfig, libevent, libxxhash, Qt5, GTK3, glib2, ICU, pango, cairo, xcb extensions, xkbcommon, Wayland client libs. See `gui_libs` in `packages.json` as a worked example of a large GUI lib bundle.

### 3. Minimize the dep chain

Before bundling 30 libs, check if the binary can be built with fewer features:

- **Qt5**: brings ICU (~75 MB), SSL, kerberos, GL -- never worth it for home-dir installs
- **cairo + pango**: ~15 extra libs. Fine for a dedicated workstation, too heavy for ~4 GB quotas
- **libgd**: not in any EL8 repo; if needed, build from source or skip gd-based terminals
- **Lua**: adds `liblua-5.3.so`; usually optional (`--without-lua`)

For gnuplot specifically: `--without-qt --without-cairo --without-lua --with-x --with-readline=gnu`
gives dumb, x11, svg, postscript, eps, epslatex -- enough for scientific plotting. Only 2 new libs
(readline, ncurses).

### 4. Bundle the binary

```bash
REPO=/path/to/engineering-loadout
BIN_DIR="$REPO/payload/el8.x86_64.glibc2p28/bin"
LIB_DIR="$REPO/payload/el8.x86_64.glibc2p28/lib64"

# Binary -- order: strip -> patchelf -> compress. CRITICAL: always strip BEFORE patchelf.
# patchelf reorganizes ELF segments to fit the new RPATH string; strip after patchelf
# sees .dynstr outside a PT_LOAD segment and corrupts the binary (symptom: "no version
# information available" or symbol lookup errors at runtime).
# $ORIGIN is resolved by ld.so at load time, so baking it in the repo is identical to
# post-install patchelf. Pre-patching means the installer is pure decompress + chmod;
# no patchelf needed on the destination (avoids NFS lock issues on running binaries).
cp /path/to/binary /tmp/mytool_tmp
/usr/bin/strip /tmp/mytool_tmp
~/.local/bin/patchelf --set-rpath '$ORIGIN/../lib64:$ORIGIN/../lib' /tmp/mytool_tmp
xz -6 -T1 /tmp/mytool_tmp
cp /tmp/mytool_tmp.xz "$BIN_DIR/mytool.xz"
chmod 644 "$BIN_DIR/mytool.xz"    # xz inherits source perms; normalize to 644

# Shared lib -- filename must be the SONAME (ldd shows "libfoo.so.3 => ...")
# Standalone libs (only needed by one binary with a fixed RPATH): no patchelf needed.
# GUI libs that must find EACH OTHER (e.g. gui_libs group in lib64/): need RPATH $ORIGIN.
# Order for libs that need patchelf: strip -> patchelf -> xz (same rule as binaries).
cp /lib64/libfoo.so.3.x.y /tmp/libfoo_tmp
/usr/bin/strip /tmp/libfoo_tmp
# If this lib needs to find sibling libs in the same lib64/ dir:
~/.local/bin/patchelf --set-rpath '$ORIGIN' /tmp/libfoo_tmp
xz -6 -T1 /tmp/libfoo_tmp
cp /tmp/libfoo_tmp.xz "$LIB_DIR/libfoo.so.3.xz"
chmod 644 "$LIB_DIR/libfoo.so.3.xz"
```

ALWAYS `xz -6 -T1`, never a bare `xz` or `tar cJf`: xz >= 5.6 defaults to
`-T0` (one worker per CPU), whose block layout depends on the host's core
count, so the same input compresses to different bytes on two machines.
Every payload file is hashed into `.content-manifest`; an unpinned
compressor turns a rebuild into a manifest diff. `-6` matches Python's
`lzma` preset 6 in `build/strip-all-elf-binaries`, so either path agrees.
`tests/payload-xz-only` (T1) enforces both the format and the preset.

The installer decompresses `bin/*.xz` -> `<prefix>/bin` and `lib64/*.xz` -> `<prefix>/lib64`.
RPATH is pre-baked into each binary in the repo (see above), so no post-install patchelf is needed.

### 5. Strip

```bash
./build/strip-all-elf-binaries
```

Strips debug symbols from new `.xz` payloads and records them in `.strip-manifest` so they're
skipped on subsequent runs. Typical savings: 60-75% size reduction before compression.
Never run on `portable-python-*.tar.xz` (BOLT-optimized, in NOSTRIP list).

### 6. Update farm-versions

Add an entry to `TOOLS` in `build/farm-versions`. Entries are
`(binary_name, display_name, homepage, version_strategy)`.

Common strategies:
```python
# Standard --version flag
strategy_flag(["--version"], r"toolname ([0-9]+\.[0-9]+\.[0-9]+)")

# Try multiple approaches
strategy_first(
    strategy_strings(r"toolname ([0-9]+\.[0-9]+\.[0-9]+)"),
    strategy_flag(["--version"], r"([0-9]+\.[0-9]+\.[0-9]+)"),
)

# Custom extraction (e.g. gnuplot: "6.0 patchlevel 2" -> "6.0.2")
lambda binary: (lambda m: re.sub(r" patchlevel ", ".", m.group(1)) if m else None)(
    re.search(r"toolname ([0-9]+\.[0-9]+ patchlevel [0-9]+)", _run([binary, "--version"]))
)
```

### 7. Register in packages.json

Add an entry under `packages` in `payload/packages.json` (`schema_version: 3`):

```json
"mytool": {
  "kind": "bin",
  "bins": ["mytool"],
  "libs": ["libnewdep.so.3"],
  "version": "X.Y.Z",
  "platforms": ["linux"],
  "tags": ["data"],
  "description": "One-line description"
}
```

If the tool should ship in a curated group, also add `"mytool"` to
the relevant group's `members` list (e.g. `@core-cli`). There is no `default`
field in schema 3 -- users always name packages or groups explicitly.

Key rules:
- `kind` -- one of `bin`, `lib-bundle`, `runtime`, `typelib`, `python-base`,
  `python-tool`, `env`, `font`, `data`, `group`. For a normal pre-built binary use `bin`.
- `bins` -- every `bin/*.xz` stem this build produces (e.g. `"vim"` lists `["vim", "vim.bin"]`,
  `"xterm"` lists `["xterm", "resize"]`).
- `libs` -- **only** lib64 stems that are *exclusively* owned by this tool (not needed by any
  other bundled tool). Shared deps (libX11, libncurses, etc.) should be omitted -- they are
  always installed regardless of tool selection.
- `optional: true` -- keep a large or niche tool out of `@shared` (the default
  full-tools sweep). It is still reached by `@shared-all`, `@all`, or by name;
  users opt in with `./loadout install mytool`.
- `platforms` -- `'linux'` (sole value; windows/macos retired 2026-08-31). Resolver filters
  by current platform.
- `tags` -- free-form labels (`search`, `editor`, `monitor`, ...) used by `list --tag T`.
- `depends` -- list of hard-dep package names (or `@group` refs). Resolver auto-pulls them;
  skipping a hard dep raises `ResolverError` unless `--no-deps` or `--force`. Use for
  binary-needs-lib-bundle (e.g. `"gvim"` depends on `"gui_libs"` + `"vim92-runtime"`).
- `recommends` -- list of soft-dep package names. Silently dropped if skipped.
- `uv_extras` -- for `python-tool`: extras appended to `uv_tool` as
  `package[extra,...]`. Bundle the complete locked wheel closure for every extra;
  offline installs cannot fetch it later.
- `uv_tools` -- for a `python-tool` that is ONE registry package over a monorepo's
  self-contained distributions: the distribution names, each installed as its own
  `uv tool` (own venv and launchers). Mutually exclusive with `uv_tool`/`uv_extras`;
  list every distribution's `bins` and the union of their wheel closures.
- `requires_python` -- for every `python-tool`: the PEP 440 specifier the install
  interpreter must satisfy. Use `==3.15.*` when ANY wheel in the entry's closure
  is ABI-locked to one minor (`cp315-cp315`; the lock is in the filename, and a
  `cp314` wheel cannot be installed by 3.15 at all), else the upstream floor
  (`>=3.11`). The resolver compares it with `_BUNDLED_PY` and aborts the install
  naming the package, `./build/update` refuses to copy a rebuilt wheel that
  contradicts it, and `tests/wheelhouse-closure` cross-checks it against the
  wheels' tags and `Requires-Python`. A missing field fails
  `tests/registry-integrity`.
- `rolling_git` + `rolling_subdirs` -- for a `python-tool` built from source HEAD
  instead of a published wheel: `rolling_git` is the clone URL, and
  `./build/update <name>` clones it, stamps `git describe --tags` as `version`,
  builds ONE wheel per listed directory with `uv build` and drops them in the
  wheelhouse. `rolling_subdirs` names the distribution directories when one repo
  hosts several self-contained ones (`open-eda-file-tools`: `.` is liberty-tools,
  `lef_tools/` and `def_tools/` are the other two); omit it when the repo root is
  the only project. The tag still comes from the clone root, so sibling
  distributions of one repo share a version string while their wheel versions come
  from their own `pyproject.toml`.
- `archive` on the same `rolling_git` entry -- ship the SOURCE, not just the wheel.
  `./build/update` exports the same clone at the same commit with
  `git archive HEAD`, xz-compresses it (`xz -6 -T1`) to the declared path, and the generic runtime
  installer extracts it to `install_to` (verified by `sentinel`), exactly like any
  other archive package. The archive is the complete committed tree, so it carries
  `vendor/cargo`/`Cargo.lock` and a user can rebuild the extension offline with
  nothing but a compiler, `cargo` and the interpreter. Point `install_to` at a
  package-owned path under `<prefix>/share/loadout/src/`, never at a directory
  that holds user state; extraction is additive, so an upgrade never deletes a
  file upstream still names.
- packages.json is stored as RAW UTF-8. Any script that re-dumps the whole file
  must pass `ensure_ascii=False`; the default escapes every em-dash and churns
  every description on the next rebuild (regressed twice via new build scripts).
  Prefer the surgical `loadout_stamp_version` from `build/lib.sh`, which only
  rewrites the version string. `tests/registry-integrity` fails on any `\uXXXX`
  escape in the file.

For a tool with a single binary, no exclusive libs, and no deps:
`"mytool": {"kind": "bin", "bins": ["mytool"], "version": "X.Y.Z", "platforms": ["linux"], "description": "..."}`.

There is no `default` field -- the registry is pure opt-in (bare `install` errors). A
plain non-`optional` package is swept into `@shared-all`, so it ships in a full shared
install automatically. Add it to an `@group` `members` list
elsewhere in `packages.json` (e.g. `@core-cli`, `@dev-tools`, `@editor-cli`) to make it
discoverable by group selection. Set `"optional": true` to keep it OUT of `@shared`;
it is then reached only via `@shared-all` / `@all`, by name, or by a group that
lists it (e.g. `surfer`, the `@rust` trio).

### 8. Verify and commit

```bash
# Smoke-test decompressed binary
xz -dc payload/el8.x86_64.glibc2p28/bin/mytool.xz > /tmp/t && chmod +x /tmp/t
ldd /tmp/t | grep "not found"   # must be empty
/tmp/t --version

# Check farm-versions picks it up
build/farm-versions --format text

git add payload/el8.x86_64.glibc2p28/bin/mytool.xz \
        payload/el8.x86_64.glibc2p28/lib64/libnew*.xz \
        build/farm-versions \
        payload/packages.json \
        .strip-manifest
git commit
```

## Neovim build notes (currently shipping v0.12.5 stable; procedure below first recorded for a 2026-05-12 nightly)

Built from source at `~/neovim` (stable tag; the stable-release policy forbids
shipping nightlies -- rebuild from the latest stable tag). CMake flags:
```bash
cmake -B build \
  -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_INSTALL_PREFIX=/usr/local \
  -DENABLE_TRANSLATIONS=OFF \
  -G Ninja
ninja -C build -j$(nproc)
sudo ninja -C build install
```

All deps (libuv, tree-sitter, luajit, libvterm, etc.) are bundled statically by the build
system. The resulting binary links only against glibc components -- no libs to bundle.

Binary: 33 MB unstripped (RelWithDebInfo) -> 5.9 MB stripped -> 2.6 MB compressed.
Runtime archive (`nvim.tar.xz`): 27 MB uncompressed -> 4.8 MB compressed.
Installer extracts runtime to `<prefix>/share/nvim/runtime/`.
See `build/build-nvim.sh` for the full rebuild recipe.

## Gnuplot build notes (6.0.5; first packaged 6.0.2 on 2026-05-10)

**Build:** `build/build-gnuplot.sh --tag 6.0.5`

The script was added 2026-08-09. Until then this note was prose with no script,
so every bump meant re-deriving the configure line by hand -- the gap HANDOFF
called out for the 2026-08-03 sweep. The script encodes the flags below, asserts
the EL8 glibc floor and the dependency closure, packages BOTH artifacts, and
stamps the registry version.

**VERSION-BEARING PATH:** the runtime archive and the registry `sentinel` both
embed MAJOR.MINOR (`libexec/gnuplot/6.0/gnuplot_x11`). A 6.1 bump must move the
sentinel with it; the script prints a reminder.

Built from source to avoid Qt5 dep chain. Configure flags used:
```bash
./configure \
  --prefix=/tmp/gnuplot-install \
  --without-qt \
  --without-lua \
  --without-cairo \
  --without-libcerf \
  --with-readline=gnu \
  --with-x
```

New libs bundled: `libreadline.so.7`, `libncurses.so.6`.
Runtime data (`share/gnuplot/6.0/`) not bundled -- binary works without it for core terminals
(svg, postscript, x11, dumb all tested OK). If help or color palettes are needed later,
package `share/gnuplot/` as `gnuplot-runtime.tar.xz` and add installer support.

### gnuplot_x11 driver (added 2026-06-26)

gnuplot 6's `x11` terminal is **not in-process** -- gnuplot forks a separate helper
`gnuplot_x11` and pipes it a command stream. It resolves the helper via
`$GNUPLOT_DRIVER_DIR/gnuplot_x11`, falling back to the compiled-in
`<prefix>/libexec/gnuplot/6.0/gnuplot_x11`. The original build baked
`--prefix=/tmp/gnuplot-install`, so on a destination machine x11 plots died with
`Couldn't exec expected X11 driver: /tmp/gnuplot-install/libexec/gnuplot/6.0/gnuplot_x11`.
The helper was never bundled (only `bin/gnuplot`). Tools that default to the x11 terminal
(e.g. `tct plot`) failed on every plot.

Fix: bundle the helper as a runtime archive and point gnuplot at it via env var.

```bash
# Helper lives at <build-prefix>/libexec/gnuplot/6.0/gnuplot_x11 after the source build above.
PLAT=el8.x86_64.glibc2p28
STAGE=$(mktemp -d); DEST="$STAGE/libexec/gnuplot/6.0"; mkdir -p "$DEST"
cp /tmp/gnuplot-install/libexec/gnuplot/6.0/gnuplot_x11 "$DEST/gnuplot_x11"
/usr/bin/strip "$DEST/gnuplot_x11"
# Helper installs to <prefix>/libexec/gnuplot/6.0/; sibling libs are in <prefix>/lib64
# -> RPATH up three levels. Falls back to host /lib64 when gui_libs is absent.
~/.local/bin/patchelf --set-rpath '$ORIGIN/../../../lib64:$ORIGIN/../../../lib' "$DEST/gnuplot_x11"
chmod 755 "$DEST/gnuplot_x11"
tar -C "$STAGE" --use-compress-program='xz -6 -T1' -cf "payload/$PLAT/runtime/gnuplot.tar.xz" ./libexec
rm -rf "$STAGE"
./build/strip-all-elf-binaries          # normalizes the archive, records it in .strip-manifest
```

Wiring:
- `packages.json` `gnuplot` entry gains `sentinel`/`install_to`/`archive_name`/`chmod_sentinel`/
  `remove_before_extract`, so the generic `install_runtime_archives` extracts it to
  `<prefix>/libexec/gnuplot/6.0/` (the install root is a plain prefix; the
  un-dotted `local/` level is gone).
- `bash/global/bashrc` exports `GNUPLOT_DRIVER_DIR=$_loadout_local_prefix/libexec/gnuplot/6.0`
  when the helper is present (shared-prefix aware).

The helper links `libX11`/`libxcb`/`libXau`. No hard dep on `gui_libs` is added: the main
gnuplot binary is headless (no X linkage), and the helper resolves X libs from `gui_libs`
(via RPATH) or the host's `/lib64`. Pure compute nodes with no X libs need `gui_libs`.

## Octave build notes (11.3.0; first packaged 11.1.0 on 2026-05-13)

Built without Qt, Java, OpenGL, FLTK, or X11. Plots work via gnuplot backend (already bundled).
RapidJSON disabled to avoid a GCC 14 read-only-member compile error.

```bash
# Enable GCC 14 (required -- GCC 8.5 from base is too old for Octave 11)
. /opt/rh/gcc-toolset-14/enable

./configure \
  --prefix=/tmp/octave-install \
  --without-qt \
  --without-java \
  --without-opengl \
  --without-fltk \
  --without-x \
  --disable-rapidjson \
  CFLAGS="-O2" CXXFLAGS="-O2" FFLAGS="-O2"
make -j$(nproc) && make install
```

See `build/build-octave.sh` for the full bundling recipe.

**Binary layout:**
- `bin/octave.bz2` -- thin 16K launcher (stripped), RPATH = `$ORIGIN/../lib64`
- `lib64/liboctave.so.13.bz2`, `liboctinterp.so.15.bz2`, `liboctmex.so.1.bz2` -- core libs, RPATH = `$ORIGIN`
- 35 exclusive dep libs in `lib64/` (FFTW, HDF5, BLAS, SuiteSparse, GFortran, audio, GLPK, QHull, ...)
- `runtime/octave.tar.bz2` -- m-files (`share/octave/11.3.0/`) + compiled plugins (`lib/octave/11.3.0/oct/`, patchelf'd RPATH = `$ORIGIN/../../../../../lib64`)

**What is NOT bundled:** doc (saves ~5.6 MB), Qt/FLTK/X11 (no display on headless machines).

**Total uncompressed install size:** ~163 MB. Dominated by libopenblas + libopenblasp (~110 MB combined). This is why octave is `optional: true` in `packages.json`.

## Disk quota considerations

Home directory quotas on shared compute systems are typically small (~4-10 GB). Rough sizes after stripping:

| Category                 | Example                          | Approx size (uncompressed) |
|--------------------------|----------------------------------|---------------------------|
| Rust/Go binaries         | rg, fd, bat, eza, starship       | 0.5-3 MB each             |
| C binaries               | gnuplot, htop, tmux              | 0.3-1.5 MB each           |
| Qt5/GTK3 + xcb + Wayland | gui_libs optional package        | ~200 MB total             |
|   `- ICU data alone      | libicudata.so.60                 | ~26 MB                    |
|   `- Qt5 Core            | libQt5Core.so.5                  | ~14 MB                    |
|   `- GTK3                | libgtk-3.so.0                    | ~13 MB                    |
| Cairo+pango chain        | (subset of gui_libs)             | ~15 MB                    |
| gvim (optional)          | GTK3 GUI vim 9.2                 | ~5 MB                     |
| nedit-ng (optional)      | Qt5 NEdit rewrite                | ~8 MB                     |
| Portable Python          | python3.15                       | ~40 MB                    |
| Treesitter parsers       | all platforms                    | ~20 MB                    |
| Octave (optional)        | octave 11.3.0                    | ~163 MB                   |

Future: consider splitting payload into lightweight (-> `~/.local`) and heavyweight
(-> shared filesystem, symlinked from `~/.local`). See memory file `project_prebuilt_bifurcation.md`.

## Windows payload -- RETIRED

The Windows platform was retired 2026-08-31 and offloaded to the windows-dotfiles
repo. The former PowerShell 7.6.3 portable-ZIP packaging notes (bundle under
`payload/windows.x86_64/powershell/`, 45 MiB `.zip.part-NNN` splits, per-version
README with source URL + SHA256) moved with it; do not reintroduce Windows
payload content here.

## vim + gvim build notes (vim 9.2.1225; originally added 2026-05-16 at 9.2.458)

One vim source checkout produces all three artifacts: terminal `vim.bin`,
GUI `gvim.bin`, and the `vim92.tar.bz2` runtime archive. Clone the stable
patch tag: `git clone --depth 1 --branch v9.2.1225 https://github.com/vim/vim`.
Requires gcc-toolset-14 active.

### Terminal vim (vim.bin) + runtime archive

```bash
cd <vim-checkout>
./configure --with-features=huge --enable-gui=no --without-x --without-wayland \
  --disable-pixman --enable-multibyte \
  CFLAGS="-O2 -fno-strength-reduce -Wall -Wno-deprecated-declarations \
          -D_REENTRANT -U_FORTIFY_SOURCE -D_FORTIFY_SOURCE=1"
make -j$(nproc)
# strip -> patchelf '$ORIGIN/../lib64:$ORIGIN/../lib' -> bzip2 -> bin/vim.bin.bz2
```

`--without-wayland` and `--disable-pixman` are load-bearing: vim 9.2.07xx
gained Wayland clipboard support and 9.2.12xx gained Sixel image support, whose
pixman backend auto-enables whenever `pixman-1` is visible via pkg-config.
Either lib would couple terminal vim to `gui_libs`, which plain `vim`
deliberately does not depend on. Expected NEEDED: libm, libtinfo, libselinux,
librt, libdl, libc only. `build-vim.sh` fails the build if wayland or pixman
reappears in the terminal binary.

The runtime archive is packed from the **source tree's `runtime/` directory**
(not `make install` output -- install drops the spell binaries and source-tree
extras), excluding the test bloat:

```bash
cp -a <vim-checkout>/runtime stage/runtime
find stage/runtime -type d -name testdir -prune -exec rm -rf {} +  # ~2200 test files
# sanity: stage/runtime/filetype.vim and stage/runtime/spell/en.utf-8.spl exist
tar cjf payload/el8.x86_64.glibc2p28/runtime/vim92.tar.bz2 -C stage ./runtime
```

### gvim (gvim.bin)

GTK3 GUI build from the same checkout (run `make distclean` in between).

**Prerequisites:**
```bash
sudo dnf install -y gcc make ncurses-devel gtk3-devel libX11-devel libXt-devel libSM-devel libICE-devel
. /opt/rh/gcc-toolset-14/enable
```

**Build:**
```bash
cd <vim-checkout>
make distclean   # important if previously built without GTK3
./configure \
  --with-features=huge \
  --enable-gui=gtk3 \
  --with-x \
  --enable-multibyte \
  CFLAGS="-O2 -fno-strength-reduce -Wall -Wno-deprecated-declarations \
          -D_REENTRANT -U_FORTIFY_SOURCE -D_FORTIFY_SOURCE=1"
make -j$(nproc)
# Binary at src/vim
```

(The old `--disable-perl/--disable-ruby/...` flags were never real configure
options -- vim warns "unrecognized"; those interfaces are simply off by
default. gvim's NEEDED list legitimately includes libwayland-client via GTK3;
gvim depends on gui_libs which bundles it.)

**Packaging (strip -> patchelf -> bzip2):**
```bash
cp src/vim /tmp/gvim_tmp
/usr/bin/strip /tmp/gvim_tmp
~/.local/bin/patchelf --set-rpath '$ORIGIN/../lib64:$ORIGIN/../lib' /tmp/gvim_tmp
bzip2 -k /tmp/gvim_tmp
cp /tmp/gvim_tmp.bz2 payload/el8.x86_64.glibc2p28/bin/gvim.bin.bz2
```

**gvim wrapper** (`gvim.bz2`): shell script that sets `VIM`/`VIMRUNTIME` and execs `gvim.bin -g "$@"` to force GUI mode regardless of argv[0]. Not an ELF -- recorded in `.strip-manifest` as a non-ELF skip.

Binary sizes: 4.5 MB unstripped -> 1.9 MB stripped -> ~740 KB bzip2.
See `build/build-gvim.sh` for the full recipe.

## nedit-ng build notes (v2.0.1, commit 72661f5, added 2026-05-16)

**PULLED FROM THE PAYLOAD as of 2026-08-30**, same reason and same fix path as
flameshot (see that section, above `## flameshot`): nedit-ng directly needs
`libQt5Network.so.5`, which is linked against `libssl.so.1.1`/`libcrypto.so.1.1`
-- absent on Arch/CachyOS, so the binary fails to load at all, not just a
degraded feature. Re-add once `gui_libs`' `libQt5Network.so.5` is fixed (see
flameshot's note for the two paths considered) by restoring the `"nedit-ng"`
entry in `payload/packages.json` (removed 2026-08-30, see git history) and its
membership in `@editor-gui`.

Qt5 CMake rewrite of NEdit. Single self-contained binary -- Qt .qrc embeds all resources, no runtime files needed. Requires gcc-toolset-14 and Qt5 devel packages.

**Prerequisites:**
```bash
sudo dnf install -y cmake gcc-c++ qt5-qtbase-devel qt5-qtsvg-devel qt5-linguist libXt-devel
. /opt/rh/gcc-toolset-14/enable
# qt5-linguist is required for lupdate/lrelease during the CMake build; easy to miss
```

**Build:**
```bash
git clone https://github.com/eteran/nedit-ng /tmp/nedit-ng-src
cd /tmp/nedit-ng-src
cmake -B build \
  -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_CXX_FLAGS="-O2 -Wall"
cmake --build build -j$(nproc)
# Binary at build/nedit-ng
```

**Packaging (strip -> bzip2, no patchelf -- Qt5 libs already in lib64/):**
```bash
cp build/nedit-ng /tmp/nedit_tmp
/usr/bin/strip /tmp/nedit_tmp
bzip2 -k /tmp/nedit_tmp
cp /tmp/nedit_tmp.bz2 payload/el8.x86_64.glibc2p28/bin/nedit-ng.bz2
```

nedit-ng is `optional: true` in `packages.json` because it requires `gui_libs`. Install together:
`./loadout install gui_libs,nedit-ng`.

Binary sizes: 3.8 MB unstripped -> 3.1 MB stripped -> ~1.1 MB bzip2.
See `build/build-nedit-ng.sh` for the full recipe.

## gui_libs bundle notes (added 2026-05-16)

~80 shared libs covering Qt5 5.15.3, GTK3 3.22, ICU 60, cairo, pango, glib2, xcb extensions,
xkbcommon, Wayland client, and X11 client libs. All built from system packages on AlmaLinux 8.10.

**All libs use RPATH `$ORIGIN`** (not `$ORIGIN/../lib64`) so they find each other when installed
flat into `<prefix>/lib64/`. This is different from binaries which use `$ORIGIN/../lib64:$ORIGIN/../lib`.

**Qt5 platform plugins** (`libqxcb.so`, `libqwayland-generic.so`): stored flat in `lib64/`
alongside the other Qt5 libs. `bash/global/bashrc` sets:
```bash
export QT_QPA_PLATFORM_PLUGIN_PATH=$HOME/.local/lib64
```
Qt finds plugins directly in that directory (no `platforms/` subdirectory needed).

**Critical: never bundle** `libGL.so.1`, `libGLX.so.0`, `libGLdispatch.so.0` -- these must be
the system's display-driver version. Qt5 and GTK3 work fine without them for non-OpenGL GUIs.

**Transitive dep closure script** used to find all deps recursively:
```bash
# Recursive ldd with never-bundle filter
seen=(); queue=(/path/to/binary); while [[ ${#queue[@]} -gt 0 ]]; do ...
```
See session history for the full `/tmp/dep_closure.sh` script.

## nvim-qt build notes (v0.2.19, added 2026-05-2x)

**PULLED FROM THE PAYLOAD as of 2026-08-30**, same reason and same fix path as
flameshot (see `## flameshot`, above): nvim-qt directly needs
`libQt5Network.so.5`, which is linked against `libssl.so.1.1`/`libcrypto.so.1.1`
-- absent on Arch/CachyOS, so the binary fails to load at all. Re-add once
`gui_libs`' `libQt5Network.so.5` is fixed by restoring the `"nvim-qt"` entry
in `payload/packages.json` (removed 2026-08-30, along with
`payload/el8.x86_64.glibc2p28/runtime/nvim-qt-runtime.tar.bz2` -- see git
history) and its membership in `@editor-gui`.

Qt5 GUI frontend for Neovim. CMake build -- no Rust, no GPU renderer. No Docker needed.
At runtime the binary resolves Qt5 from `<prefix>/lib64` (gui_libs) via pre-baked RPATH,
so users don't need a system Qt5 install.

**Prerequisites:**
```bash
sudo dnf install -y cmake git gcc gcc-c++ bzip2 qt5-qtbase-devel qt5-qtsvg-devel
sudo dnf config-manager --set-enabled powertools   # needed for qt5-qtsvg-devel
. /opt/rh/gcc-toolset-14/enable
```

**Build:**
```bash
git clone --filter=blob:none https://github.com/equalsraf/neovim-qt.git /tmp/nvim-qt-build-0.2.19
cd /tmp/nvim-qt-build-0.2.19
git fetch --tags && git checkout v0.2.19
cmake -B build -S . \
    -DCMAKE_BUILD_TYPE=Release \
    -DENABLE_TESTS=OFF \
    -DCMAKE_SKIP_RPATH=ON
cmake --build build -j$(nproc)
# Binary at build/bin/nvim-qt
```

**Packaging (strip -> patchelf -> bzip2):**
```bash
cp build/bin/nvim-qt /tmp/nvim-qt_tmp
/usr/bin/strip /tmp/nvim-qt_tmp
~/.local/bin/patchelf --set-rpath '$ORIGIN/../lib64:$ORIGIN/../lib' /tmp/nvim-qt_tmp
bzip2 -k /tmp/nvim-qt_tmp
cp /tmp/nvim-qt_tmp.bz2 payload/el8.x86_64.glibc2p28/bin/nvim-qt.bz2
```

nvim-qt depends on `gui_libs` at runtime. The `packages.json` entry sets
`"depends": ["gui_libs"]` so the resolver auto-pulls gui_libs when nvim-qt is selected.

**WSLg runtime note:** Qt5's XCB backend corrupts XWayland's global cursor state for
all X11 apps (all windows lose their cursor after nvim-qt opens). This is a runtime
issue, not a build issue. Fix: `export QT_QPA_PLATFORM=wayland` in
`~/.config/bash/user/bashrc`. Routes Qt5 through the Wayland compositor instead of
XWayland. Wayland backend is included in gui_libs (`libqwayland-generic.so`).

See `build/build-nvim-qt.sh` for the full recipe.

## xterm build notes (410, added 2026-05-26)

Produces two binaries from a single source build: `xterm` and `resize`.

**Prerequisites:**
```bash
sudo dnf install -y gcc make libX11-devel libXft-devel libXt-devel libXext-devel \
                   fontconfig-devel freetype-devel utempter-devel
. /opt/rh/gcc-toolset-14/enable
```

**Build:**
```bash
curl -fsSL https://invisible-island.net/archives/xterm/xterm-410.tgz | \
    tar xz -C /tmp && cd /tmp/xterm-410
./configure \
    --prefix=/tmp/xterm-install \
    --enable-256-color \
    --enable-wide-chars \
    --with-xft \
    --with-utempter
make -j$(nproc) && make install
# Binaries at /tmp/xterm-install/bin/xterm and /tmp/xterm-install/bin/resize
```

**Packaging (strip -> patchelf -> bzip2, both binaries):**
```bash
for b in xterm resize; do
    cp /tmp/xterm-install/bin/$b /tmp/${b}_tmp
    /usr/bin/strip /tmp/${b}_tmp
    ~/.local/bin/patchelf --set-rpath '$ORIGIN/../lib64:$ORIGIN/../lib' /tmp/${b}_tmp
    bzip2 -k /tmp/${b}_tmp
    cp /tmp/${b}_tmp.bz2 payload/el8.x86_64.glibc2p28/bin/${b}.bz2
done
```

`resize` is listed under the `xterm` packages.json entry (`"bins": ["xterm", "resize"]`).
See `build/build-xterm.sh` for the full recipe.

## expect build notes (5.45.4 + Tcl 8.6.16, added 2026-05-26)

Tcl-based CLI automation tool. Requires Tcl 8.6 built from source into a staging prefix
so `libtcl8.6.so` can be bundled alongside `expect`.

**Two mandatory patches for EL8 + gcc-toolset-14 (GCC 14):**

### Patch 1: GCC 14 implicit-int errors in configure
GCC 14 promotes `-Wimplicit-int`, `-Wimplicit-function-declaration`, and
`-Wincompatible-pointer-types` to errors. expect's autoconf test code is C89-style and
trips all three. Without this fix, the `struct termios` detection fails, PTY detection
fails, and configure selects the wrong `pty_.c` -- the build may succeed but expect won't
work correctly.

Add to CFLAGS for both Tcl and expect configure:
```
-Wno-implicit-int -Wno-implicit-function-declaration -Wno-return-type -Wno-incompatible-pointer-types
```

### Patch 2: exp_chan.c Tcl_ChannelType field order
Modern Tcl (8.6+) requires `TCL_CHANNEL_VERSION_4` as the second field of
`Tcl_ChannelType`. expect 5.45.4 puts `ExpBlockModeProc` there directly (old API).
GCC 14 now errors on the incompatible pointer type. Patch `exp_chan.c` before `make`:

```c
/* Old (broken with GCC 14 + modern Tcl): */
Tcl_ChannelType expChannelType = {
    "exp",
    ExpBlockModeProc,   /* WRONG: this slot is now for version, not blockModeProc */
    ...
};

/* Fixed: */
Tcl_ChannelType expChannelType = {
    "exp",                      /* Type name. */
    TCL_CHANNEL_VERSION_4,      /* Version. */         <- inserted
    ExpCloseProc,               /* Close proc. */
    ExpInputProc,               /* Input proc. */
    ExpOutputProc,              /* Output proc. */
    NULL,                       /* Seek proc. */
    NULL,                       /* Set option proc. */
    NULL,                       /* Get option proc. */
    ExpWatchProc,               /* Initialize notifier. */
    ExpGetHandleProc,           /* Get OS handles out of channel. */
    NULL,                       /* Close2 proc */
    ExpBlockModeProc,           /* Set blocking/nonblocking mode. */ <- moved to slot 12
};
```

`build-expect.sh` applies this patch automatically via embedded Python.

### Build procedure

```bash
# Step 1: Build Tcl 8.6 into a staging prefix
TCL_INSTALL=/tmp/tcl-install-8.6.16
curl -fsSL https://prdownloads.sourceforge.net/tcl/tcl8.6.16-src.tar.gz -o /tmp/tcl8.6.16-src.tar.gz
mkdir -p /tmp/tcl-src-8.6.16 && tar xzf /tmp/tcl8.6.16-src.tar.gz -C /tmp/tcl-src-8.6.16 --strip-components=1
cd /tmp/tcl-src-8.6.16/unix
./configure --prefix=$TCL_INSTALL --enable-shared --disable-static \
    CFLAGS="-O2 -fstack-protector-strong"
make -j$(nproc) && make install

# Step 2: Build expect
curl -fsSL "https://sourceforge.net/projects/expect/files/Expect/5.45.4/expect5.45.4.tar.gz/download" \
    -o /tmp/expect5.45.4.tar.gz
mkdir -p /tmp/expect-src-5.45.4 && tar xzf /tmp/expect5.45.4.tar.gz -C /tmp/expect-src-5.45.4 --strip-components=1
cd /tmp/expect-src-5.45.4

# Apply exp_chan.c patch (see build-expect.sh for the embedded Python patcher)

./configure \
    --prefix=/tmp/expect-install-5.45.4 \
    --with-tcl=$TCL_INSTALL/lib \
    --with-tclinclude=$TCL_INSTALL/include \
    CFLAGS="-O2 -fstack-protector-strong -Wno-implicit-int -Wno-implicit-function-declaration -Wno-return-type -Wno-incompatible-pointer-types"
make -j$(nproc) && make install
```

**Binary location quirk:** `make install` puts the `expect` binary in the **Tcl prefix**
(`$TCL_INSTALL/bin/expect`), not in the expect `--prefix`. Always pick it up from there.

**Packaging:**
```bash
# expect binary (from TCL prefix, not expect prefix)
cp $TCL_INSTALL/bin/expect /tmp/expect_work
/usr/bin/strip /tmp/expect_work
~/.local/bin/patchelf --set-rpath '$ORIGIN/../lib64:$ORIGIN/../lib' /tmp/expect_work
bzip2 -k /tmp/expect_work
cp /tmp/expect_work.bz2 payload/el8.x86_64.glibc2p28/bin/expect.bz2

# libtcl8.6.so (from Tcl staging install)
cp $TCL_INSTALL/lib/libtcl8.6.so /tmp/libtcl86_work
chmod u+w /tmp/libtcl86_work   # make install writes it 555; strip rewrites in place
/usr/bin/strip /tmp/libtcl86_work
~/.local/bin/patchelf --set-rpath '$ORIGIN' /tmp/libtcl86_work
bzip2 -k /tmp/libtcl86_work
cp /tmp/libtcl86_work.bz2 payload/el8.x86_64.glibc2p28/lib64/libtcl8.6.so.bz2

# Private expect runtime (real ELF + Tcl 8.6 script library) -> runtime archive
mkdir -p /tmp/expect-stage/lib/expect/{bin,lib}
cp $TCL_INSTALL/bin/expect /tmp/expect-stage/lib/expect/bin/expect.bin
strip /tmp/expect-stage/lib/expect/bin/expect.bin
~/.local/bin/patchelf --set-rpath '$ORIGIN/../../../lib64:$ORIGIN/../../../lib' \
    /tmp/expect-stage/lib/expect/bin/expect.bin
cp -a $TCL_INSTALL/lib/tcl8.6 $TCL_INSTALL/lib/tcl8 /tmp/expect-stage/lib/expect/lib/
tar cjf payload/el8.x86_64.glibc2p28/runtime/expect.tar.bz2 -C /tmp/expect-stage ./lib
# bin/expect.bz2 is build/expect/expect (POSIX-sh wrapper), bzip2'd as-is
```

**Relocation (do not regress this):** libtcl8.6's compiled `tcl_library` is the
temp build prefix (`/tmp/tcl-install-*/lib/tcl8.6`), dead once deployed. Without
the script library on disk **every expect start fails** with `Tcl_Init failed:
Can't find a usable init.tcl` -- it shipped that way for a while because the
build box still had the temp prefix (classic build-box masking; the Tier 3
container caught it once the probe learned that banner is fatal). Three
constraints shape the fix:

1. The script library must ship, and Tcl's own search falls back to
   `<exedir>/../lib/tcl8.6` -- so the real ELF lives at
   `lib/expect/bin/expect.bin` with the trees at `lib/expect/lib/{tcl8.6,tcl8}`
   and `bin/expect` is a dumb exec wrapper (`build/expect/expect`).
2. **Never install the trees to `<prefix>/lib/tcl8.6`** -- portable-python owns
   that path at a different Tcl patchlevel, and `init.tcl` does
   `package require -exact Tcl <patchlevel>`, so cross-clobbering breaks
   whichever side loses the install-order race.
3. **No `TCL_LIBRARY` export** -- expect spawns child processes for a living
   and the variable would leak into every spawned Tcl program (including the
   bundled Tcl 9 `tclsh`), pinning them to the wrong script library.

Extension dirs (itcl, sqlite3, tdbc*, thread) are deliberately not shipped.
`build-expect.sh` verifies the staged payload with the temp prefix renamed away
so the fallback path is what actually gets exercised.

Max glibc symbol: GLIBC_2.17 -- well within EL8's 2.28 ceiling.

See `build/build-expect.sh` for the full recipe (includes the
exp_chan.c patcher and automatic packages.json version update).

---

## Python wheel packaging notes

### manylinux platform flag for pip download

Wheels are downloaded for the bundled interpreter -- **Python 3.15, cp315** (the
minor is `_BUNDLED_PY` in `loadout_main.py`). Pass **every** acceptable platform
tag, exactly as `./build/update <python-tool>` prints it:

```bash
PIP_REQUIRE_VIRTUALENV=0 pip3.15 download <pkg> \
  --platform manylinux_2_28_x86_64 --platform manylinux2014_x86_64 \
  --platform manylinux2010_x86_64 --platform manylinux1_x86_64 \
  --platform any --python-version 3.15 --only-binary :all: \
  -d payload/el8.x86_64.glibc2p28/wheels/
```

pip matches wheel platform tags EXACTLY; one tag does not imply the older ones
(kaleido was once misdiagnosed as "no wheel" from a single-tag download). The
EL8 floor is glibc 2.28: wheels tagged manylinux_2_29 or newer need RHEL9-era
glibc and will not run on EL8, so never add those tags.

A native wheel must be **cp315** (or abi3): a cp314 wheel cannot install under
the bundled 3.15 interpreter. `tests/wheelhouse-closure` fails on any wheel the
shipped interpreter cannot install, so a leftover cannot ride along. (The 30
cp314 leftovers of the 3.15 sweep, DEBT-1 in docs/archive/HANDOFF-2026-10-01-to-11.md entry 2026-10-11 (1), were pruned
2026-10-28.) If `pip download` fails with every tag above, the package has no
pre-built cp315 wheel compatible with EL8 and must be built from source (see
below).

In the build container use `python3.15 -m pip download ...`: the repo's
`.loadout-bootstrap/bin/pip3.15` carries the portable-python build path as its
shebang and fails with "bad interpreter".

### PyYAML -- locally built pure-Python wheel (PyPI has no 3.15 wheel)

`payload/el8.x86_64.glibc2p28/wheels/pyyaml-6.0.3-py3-none-any.whl` is **built by
us**, not downloaded. PyPI publishes PyYAML 6.0.3 as cp38..cp314 wheels plus
sdists -- **no cp315 and no universal `py3-none-any`** -- so under the shipped
3.15 interpreter this wheel is the only offline source of PyYAML.
`uvicorn[standard]` declares `pyyaml>=5.1`, which is how it reaches every
FastAPI/uvicorn front end (`liberty-view` in liberty-tools, ir-drop-viewer, ...):
without the wheel in the find-links set, `uv tool install` cannot resolve.

Refresh it with **`build/build-pyyaml.sh`** (issue #15; the wheel was previously
load-bearing with no recorded provenance):

```bash
build/build-shell build/build-pyyaml.sh --version 6.0.3
# offline: --sdist /cache/PyYAML-6.0.3.tar.gz
```

It resolves the sdist through the **PyPI JSON API** (the
`files.pythonhosted.org/packages/source/<initial>/<name>/` path is not a stable
contract -- it 404s), checks the download against PyPI's own sha256, builds with
`PYYAML_FORCE_LIBYAML=0 PYYAML_FORCE_YAML=0 python3.15 setup.py -q bdist_wheel`
(installing setuptools/wheel into the payload interpreter if absent;
`SETUPTOOLS_SPEC='setuptools==84.2.1 wheel==0.48.0'` forces the generator
version), then asserts the result is
`pyyaml-<v>-py3-none-any.whl` with no `.so`, a pure-Python `_yaml/__init__.py`
shim, and a working `import yaml` reporting `__with_libyaml__ is False` before
copying it into the wheelhouse. Expect **content-identical, not byte-identical**
output (the 23 files and the `py3-none-any` tag match; a wheel zip records the
sdist files' mtimes and the generator version, so only a fixed epoch and a
pinned setuptools could reproduce the exact bytes). Two dead ends, so nobody re-derives them:

- `pip wheel --no-binary :all: PyYAML==<v>` fails: the sdist's
  `build-system.requires` pins Cython>=3.0 for py3.13+, and Cython has no 3.15
  wheel, so pip tries to build Cython from source.
- `pip wheel --no-build-isolation` fails with `BackendUnavailable: Cannot import
  '_pyyaml_pep517'` -- that shim lives in `packaging/_pyyaml_pep517.py` and is
  importable only through `backend-path`. `setup.py bdist_wheel` sidesteps both.

The trade-off is deliberate and already shipped: **no libyaml acceleration**
(`yaml.__with_libyaml__ == False`) in exchange for an ABI-free wheel that
survives an interpreter minor bump -- the right call for a shared wheelhouse.
`payload/python-loaded/wheels/` carries a second copy that the suite's
`requirements.lock.txt` pins by sha256; the script warns instead of silently
breaking that pin, so a version bump also needs a `build/build-python-loaded.sh`
re-lock. `tests/wheelhouse-closure` (Tier 1) fails if a declared locally-built
wheel loses its script or this section, **and** on any pinned wheel whose sha256
no longer matches the lock -- so a bump that forgets the re-lock goes red before
an install, not inside one.

### Rust extensions (maturin): build inside the container, always

A wheel with a PyO3 cdylib is only `manylinux_2_28` if the **linker** was EL8's.
Built on a newer host, maturin's own audit rejects it:
`lef-tools` on CachyOS referenced `GLIBC_2.30/2.33/2.34` and failed the build,
which is the good outcome -- the bad one is a wheel tagged `linux_x86_64` (or a
hand-forced manylinux tag) that dies on the first RHEL 8 box that imports it.

`./build/update <rolling-git pkg>` now refuses on a host whose glibc is newer
than 2.28 for any maturin backend, and names the fix. The image carries no
rustc/cargo/uv by design, so provision them once into the persistent `/cache`
mount:

```bash
build/build-shell build/container-rust          # rustup + uv into /cache, idempotent
build/build-shell sh -c '. /cache/env; ./build/update open-eda-file-tools'
```

Source `/cache/env`; do not just prepend the PATH. It also exports
`RUSTUP_HOME`/`CARGO_HOME`, and with PATH alone rustup's cargo shim answers
"rustup could not choose a version of cargo to run ... no default is
configured" for every build.

After a rolling rebuild, re-check the DEPENDENCY closure the new wheels demand,
not just their ABI: `v2026.11.4` of open-eda-file-tools moved to
`polars>=2.1.0` while the wheelhouse carried 2.0.0, so `uv tool install
liberty-tools` failed with an unsatisfiable requirement and only
`tests/install-open-eda-file-tools` (T2) noticed -- `tests/wheelhouse-closure`
checks wheel presence, ABI tags and `Requires-Python`, NOT `Requires-Dist`
version floors. Refresh the closure with the `pip download` recipe above and
prune the superseded versions.

`./build/update` sets `UV_PYTHON` to the repo's own 3.15 bootstrap when the
variable is unset, so the wheel is cp315 without extra ceremony. The wheel
version comes from the distribution's `pyproject.toml`; the registry `version`
is `git describe` of the clone root, shared by all distributions of one repo.

**2026-10-28 refresh (DEBT-1).** Fetched in `build/build-shell` with
`--no-deps` and the platform set above, each file's sha256 checked against
PyPI's published digest: `numpy-2.5.4`, `pandas-3.1.0`, `pyqt6_sip-13.13.0`,
`markupsafe-3.0.4` (all cp315). That re-enabled cicwave, jupyterlab and
time-plot (offline `./loadout install` into a scratch dest, each tool run, the
new modules imported). Still blocked on upstream (PyPI checked 2026-10-28):
librelane -> klayout 0.30.12 and zstandard 0.25.0 (cp314 at most); parity-plot
-> orjson 3.13.0 and frozenlist 1.8.0 (cp314 at most; orjson is Rust, so a
source build also needs a Rust toolchain the build image does not carry);
pygwalker -> pins duckdb<2.0.0 and no duckdb 1.x ships cp315.

**2026-10-28 security refresh.** `build/vuln-scan` blocked release 2026.10.8 on
msgpack 1.2.2 (GHSA-j586-36cw-2gc2, unbounded memory leak in the C extension on
a strict_map_key failure; fixed in 1.2.3). Replaced with
`msgpack-1.2.3-cp315-cp315-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl`
(sha256 `1f4ae8bd...ceed49`, matches PyPI) and pruned 1.2.2. Preservation
proof: every enabled python-tool installed offline before and after, and the
per-venv dist-info lists differ ONLY in time-plot's msgpack 1.2.2 -> 1.2.3
(time-plot is the sole consumer; `time-plot --help` runs, msgpack round-trips).
vuln-scan CLEAN with no baseline entries.

**2026-10-31 security refresh.** `build/vuln-scan` blocked release 2026.10.9 on
tornado 6.5.10 (GHSA-pcg2-g6cj-q92c, GHSA-pw9p-v7r6-gx4p, GHSA-r4j5-9xpp-3985;
fixed in 6.6) and pyasn1 0.6.4 (GHSA-2qm8-x737-gmw5, GHSA-9m75-vc3g-4x39,
GHSA-fm9c-5rcf-2q5p, GHSA-mm57-4v3p-rchx; fixed in 0.6.5). Fetched in
`build/build-shell` with `--no-deps` and the platform set above, sha256 checked
against PyPI: `tornado-6.6-cp311-abi3-manylinux1_x86_64.manylinux_2_28_x86_64.manylinux_2_5_x86_64.whl`
(`11bb97c0...70236a`) into the main wheelhouse, and `pyasn1-0.6.5-py3-none-any.whl`
(`4017b0fc...e66587`) into python-loaded's private wheelhouse; the superseded
wheels were pruned. pyasn1 is a python-loaded lock member, so its one
`requirements.lock.txt` line was re-pinned by hand (version + hash) rather than
re-running `build-python-loaded.sh`, which re-resolves the whole suite; the lock
sha256 changed, so existing suite installs rebuild. Preservation proof: all 12
enabled python-tools + python-loaded installed offline before and after, 363
dist-infos each, differing ONLY in jupyterlab's tornado and python-loaded's
pyasn1; `jupyter-lab` served `/api` and `/api/kernelspecs` on tornado 6.6, and
pyasn1 DER round-trips with `pyasn1_modules` importing. vuln-scan CLEAN with no
baseline entries.

### duckdb cp314 status -- resolved in 1.4.2

**Status (verified 2026-05-27):** duckdb added Python 3.14 support in **v1.4.2** (November 2025,
via duckdb/duckdb-python#116). cp314 wheels are available on PyPI for duckdb >= 1.4.2.

The standard `pip download` command works:
```bash
pip3.14 download duckdb --platform manylinux_2_28_x86_64 --python-version 3.14 \
  --only-binary :all: -d payload/el8.x86_64.glibc2p28/wheels/
```

No source build required. pygwalker's duckdb dep is not a blocker.

## Environment Modules (modules)

**Package name:** `modules`  **Kind:** `runtime`  **Version:** 5.6.1  
**Source:** https://github.com/envmodules/modules/releases/tag/v5.6.1

Pure Tcl with one compiled extension (`libtclenvmodules.so`) built against loadout
Tcl 9. Modules 5.6.1 has no Unix relocatable configure mode, so the build uses a
distinctive ASCII placeholder prefix (`/__LOADOUT_RELOC_ROOT__`) and ships the
**full upstream `make install` tree** rooted at `lib/modules/`. The installer's
generic runtime relocation step (`relocate_token` + `relocate_root` registry
fields) replaces the token with the deployed local root in every text file under
`lib/modules` and asserts zero tokens remain. Users select this install the
standard way: `source <local>/lib/modules/init/<shell>`. Do not invoke
`libexec/modulecmd.tcl` directly.

### Prerequisites (EL8)

```bash
sudo dnf install gcc-toolset-14 make autoconf
```

Build Tcl 9 first, then pass its lib dir (containing `tclConfig.sh`):

```bash
./build/build-tcl.sh --tag core-9-0-3
./build/build-modules.sh --tag v5.6.1 \
    --with-tcl /tmp/loadout-tcl-instdir-9.0.3/lib
```

The build script:
1. Downloads the release tarball from GitHub.
2. Configures under `--prefix=/__LOADOUT_RELOC_ROOT__/lib/modules` with
   `--disable-versioning`, disabled PATH/MANPATH mutation, docs/add-ons/example
   modulefiles off, the bundled Tcl 9 as `--with-tclsh` and `--with-tcl`.
3. Runs `make TCLSH=/__LOADOUT_RELOC_ROOT__/bin/tclsh` so generated text bakes
   the deployed tclsh path (the installer rewrites the token), while the
   extension still links against the build-time Tcl.
4. Asserts the relocation token appears in >= 20 text files, in zero ELF files,
   that `libtclenvmodules.so` loads under the bundled Tcl, and that the token
   is absent from the extension.
5. Packs the full `make install` tree into `modules.tar.bz2` rooted at
   `lib/modules/`: `bin/`, `etc/`, `init/{bash,csh,fish,ksh,sh,tcsh,zsh}`,
   `lib/libtclenvmodules.so`, `libexec/modulecmd.tcl`, `modulefiles/`, and
   `share/licenses/modules/COPYING.GPLv2`.

`modules` hard-depends on the loadout `tcl` package.

### Post-build

```bash
./build/strip-all-elf-binaries   # strips the Tcl launcher binaries; updates .strip-manifest
tests/install-modules
git add payload/el8.x86_64.glibc2p28/runtime/modules.tar.bz2 .strip-manifest \
        payload/packages.json build/build-modules.sh
git commit -m 'feat(payload): native Environment Modules 5.6.1 runtime'
```

### Shell integration

Shell integration lives in `envs/bash/global/modules-init.bash`, sourced by
`bashrc` when `LOADOUT_CFG_USE_LOADOUT_MODULES=1`. It is a thin selector that
resolves `${LOADOUT_CFG_SHARED_PREFIX:-$HOME/.local}/lib/modules/init/bash`,
unaliases `module`/`_module_raw`/`ml` (bash alias-parse rule), clears stale
`MODULESHOME`/`MODULES_CMD`, and sources the native init. It does **not** set a
default `MODULEPATH` (upstream init preserves a caller/site-selected one). This
works both in a normal home and in a split `@shared` + `@envs` deployment.

### Install

```bash
./loadout install modules
```

Extracts the full native tree under `<prefix>/lib/modules/` and relocates the
build token to the install root. Enable `LOADOUT_CFG_USE_LOADOUT_MODULES=1` in a
user/site bash config; on next bash start (or `exec bash`) the `module`
function becomes available via the sourced native init.

### Validate

```bash
tests/install-modules              # fresh-home: per-shell init/load/unload
tests/install-split-shared-envs    # split: bash/zsh/fish native init
tests/prebuilt-binaries-almalinux8 --full   # Tier 3: installs tcsh + csh smoke
```

---

## Tcl 9.0.3

**Build script:** `build/build-tcl.sh --tag core-9-0-3`

### Note on tag format

Tcl upstream uses tag format `core-MAJOR-MINOR-PATCH` (e.g. `core-9-0-3`).
The build script derives the version (`9.0.3`) and tarball name (`tcl9.0.3-src.tar.gz`)
from the tag automatically.

### Prerequisites

```bash
# EL8 base packages -- usually already installed
dnf install gcc make
```

No `tcl-devel` needed -- builds only the runtime (no C extension).

### Build output

- `payload/el8.x86_64.glibc2p28/bin/tclsh.bz2` -- tclsh binary (15 KB stub; thin shim that calls into libtcl9.0.so)
- `payload/el8.x86_64.glibc2p28/lib64/libtcl9.0.so.bz2` -- shared library (contains ALL of Tcl including stdlib)

**No runtime archive needed.** Tcl 9.x embeds its entire standard library (`init.tcl`, `auto.tcl`, etc.)
inside `libtcl9.0.so` via zipfs (a built-in virtual filesystem).  At startup, the shared library mounts
its embedded zip as `//zipfs:/lib/tcl/tcl_library` -- no filesystem path required.  This is a fundamental
change from Tcl 8.6 (which required a separate `lib/tcl8.6/` directory).

### Standard library self-location

Tcl 9.0 stdlib is embedded in `libtcl9.0.so`. The `tclsh` stub finds it automatically via the
shared library -- no `TCL_LIBRARY` env var needed, no separate directory to deploy.

### patchelf layout

- `tclsh`: RPATH `$ORIGIN/../lib64` (finds bundled `libtcl9.0.so`)
- `libtcl9.0.so`: RPATH `$ORIGIN`

### tclConfig.sh for downstream builds

The install dir is left at `/tmp/loadout-tcl-instdir-<version>` after build so that
`build-modules.sh` can use `tclConfig.sh` for the C extension:

```bash
./build/build-tcl.sh --tag core-9-0-3
./build/build-modules.sh --tag v5.6.1 \
    --with-tcl /tmp/loadout-tcl-instdir-9.0.3/lib
```

### glibc

Built with gcc on EL8; max glibc symbol verified at GLIBC_2.17 or lower.

### Install

```bash
./loadout install tcl
```

Installs tclsh to `<prefix>/bin/`, `libtcl9.0.so` to `<prefix>/lib64/`.
No separate standard library directory -- stdlib is embedded in libtcl9.0.so.

---

## ngspice 46

**Build script:** `build/build-ngspice.sh --tag ngspice-46`

ngspice releases live on SourceForge, not GitHub. The build script downloads from:
`https://sourceforge.net/projects/ngspice/files/ng-spice-rework/46/ngspice-46.tar.gz/download`

### Prerequisites

```bash
dnf install readline-devel ncurses-devel fftw-devel gcc gcc-c++ make bison flex
# gcc-toolset-14 enabled automatically if present
```

### Build flags

```
./configure --with-readline=yes --without-x \
    --enable-xspice --enable-cider --enable-predictor \
    --disable-debug CFLAGS="-O2 -pipe"
```

- `--without-x`: no X11 Athena widget plot window; batch + interactive text work on headless nodes
- `--enable-xspice`: XSPICE code models (behavioral elements like A-devices)
- `--enable-cider`: CIDER numerical device simulation
- Built with KLU sparse solver (bundled in ngspice itself, no external SuiteSparse needed)

### Build output

- `payload/el8.x86_64.glibc2p28/bin/ngspice.bz2` -- `build/ngspice/ngspice`, a
  POSIX-sh wrapper (prefix-deriving relocation shim)
- `payload/el8.x86_64.glibc2p28/bin/ngspice.bin.bz2` -- the real ELF
- `payload/el8.x86_64.glibc2p28/runtime/ngspice.tar.bz2` -- `./share/ngspice/`
  (spinit + nutmeg scripts) **and** `./lib/ngspice/` (XSPICE `*.cm` codemodels,
  OSDI `*.osdi` models)

### Relocation (do not regress this)

The ELF embeds its configure prefix as `NGSPICEDATADIR`, and the generated
`spinit` embeds absolute `codemodel <prefix>/lib/ngspice/*.cm` paths -- both
point at the vanished temp build prefix once deployed (the Environment Modules
bug class; shipped for a while unnoticed because plain analyses work with a
silently missing spinit). The packaging therefore does three things:

1. `bin/ngspice` wrapper derives the install prefix from its own path, exports
   `SPICE_LIB_DIR=<prefix>/share/ngspice` (spinit is read from
   `$SPICE_LIB_DIR/scripts/spinit`; explicit user value wins), and execs
   `bin/ngspice.bin -D loadout_cmdir=<prefix>/lib/ngspice "$@"`.
2. The build seds `spinit`: absolute codemodel paths become
   `$loadout_cmdir/<name>.cm` (ngspice control-language variable substitution,
   fed by the wrapper's `-D`), and the `if $?xspice_enabled` / `if
   $?osdi_enabled` guards gain `& $?loadout_cmdir` so a direct `ngspice.bin`
   run skips codemodel loading silently instead of erroring per line.
3. The build fails if spinit still contains the temp prefix, if
   `lib/ngspice/analog.cm` is missing, or if a staged wrapper run cannot load
   the XSPICE `gain` codemodel and produce `V(2)=2` from a one-node netlist.

`tests/prebuilt-binaries` repeats the XSPICE gain smoke against the installed
tree -- `--version` probes cannot catch a dead datadir.

### Runtime library requirements

| Library | Source | Action |
|---------|--------|--------|
| `libfftw3.so.3` | Bundled (octave) | RPATH `$ORIGIN/../lib64` picks it up |
| `libreadline.so.7` | EL8 base package | Always available |
| `libncurses.so.6` / `libtinfo.so.6` | EL8 base | Always available |
| `libgomp.so.1` | EL8 gcc package | Always available when gcc installed |
| `libstdc++.so.6` | EL8 system | Never bundle (per policy); GLIBCXX_3.4 only |
| `libgcc_s.so.1` | EL8 system | Never bundle (per policy) |

### patchelf

Binary: RPATH `$ORIGIN/../lib64` (finds bundled libfftw3.so.3 from octave bundle).

### glibc

Max symbol: `GLIBC_2.14`. Max C++ ABI: `GLIBCXX_3.4` (GCC 3.4 era base ABI). Compatible with all EL8 machines.

### Install

```bash
./loadout install ngspice
```

Installs `ngspice` to `<prefix>/bin/` and scripts to `<prefix>/share/ngspice/scripts/`.

---

## less 710

Upstream removed the standalone `lesskey` helper in 710; this package ships
`less` + `lessecho` only.

**Tool:** less -- the standard terminal file pager
**Version:** 710 (upstream RECOMMENDED release)
**Source:** http://www.greenwoodsoftware.com/less/less-710.tar.gz
**Build script:** `build/build-less.sh --tag 710`

### Why 710 and not a git tag

upstream's own download page says "Download RECOMMENDED version 710".
`gwsw/less` publishes ZERO GitHub releases -- the git tags are DEVELOPMENT
tags with no release tarball. This repo's stable-release policy forbids dev
builds, so the RECOMMENDED tarball is the only acceptable source.

### Why POSIX regex and not PCRE2

`--with-regex=posix` is load-bearing. PCRE2 would add `libpcre2-8.so.0` to
NEEDED, and that lib is owned by the `gui_libs` package. Coupling a core CLI
pager to the GUI bundle is wrong -- a headless compute node with no gui_libs
would lose its pager. The POSIX regex backend needs only libc, so minimal
closure wins.

### Prerequisites (EL8)

```bash
source /opt/rh/gcc-toolset-14/enable
dnf install -y gcc make ncurses-devel
# patchelf at ~/.local/bin/patchelf (bundled in this repo)
```

### Configure flags

```bash
./configure \
    --prefix=/tmp/loadout-less-instdir-710 \
    --libexecdir=/tmp/loadout-less-instdir-710/bin \
    --with-regex=posix
```

`--libexecdir=$PREFIX/bin`: upstream installs `lessecho` to libexecdir and
`less` to bindir. Setting libexecdir=bindir puts both in bin/ so they can be
packaged uniformly. The compiled-in `LIBEXECDIR` macro (used by
`less` to find `lessecho` for glob expansion and `less-osc8-open` for OSC8
hyperlink clicks) then points at the temp build prefix, which is dead once
deployed. That is acceptable:
- `lessecho` is installed to `<prefix>/bin/` (on PATH), and the `LESSECHO` env
  var can override the compiled-in path if glob expansion is needed. When the
  dead path fails, `filename.c` falls back gracefully (returns the original
  filename) -- it does not crash.
- `less-osc8-open` is a shell script not shipped (scope: 2 binaries). OSC8
  hyperlink clicking is opt-in via `LESS_OSC8_OPEN_ANY` env var; without it,
  links simply are not clickable -- not a crash, not a regression versus EL8's
  less 530 which predates OSC8 support.

### Packaging (strip -> patchelf -> bzip2, both binaries)

```bash
for b in less lessecho; do
    cp $INST_DIR/bin/$b /tmp/${b}_work
    strip /tmp/${b}_work
    ~/.local/bin/patchelf --set-rpath '$ORIGIN/../lib64' /tmp/${b}_work
    bzip2 -kf /tmp/${b}_work
    cp /tmp/${b}_work.bz2 payload/el8.x86_64.glibc2p28/bin/${b}.bz2
    chmod 644 payload/el8.x86_64.glibc2p28/bin/${b}.bz2
done
```

RPATH `$ORIGIN/../lib64` (repo standard for `bin/` binaries).

### Runtime library requirements

| Library | Source | Notes |
|---------|--------|-------|
| `libtinfo.so.6` | Bundled (lib64/) | RPATH `$ORIGIN/../lib64` picks it up |
| `libc.so.6` | EL8 glibc | Never bundle (per policy) |

Both binaries (`less`, `lessecho`) have the same NEEDED closure:
`libtinfo.so.6`, `libc.so.6`. No `depends` on `gui_libs` or any other package.

### glibc

Max symbol: `GLIBC_2.14`. Compatible with all EL8 machines.

### Functional verification (not --version)

The build script verifies by actually paging: pipes multi-line input through
the built `less` with `-F` (quit-if-one-screen, exits without a tty) and
asserts every input line comes back out. Also runs `lessecho` with real
arguments. A `--version` probe proves nothing -- a mis-built less can
print its banner and fail to page.

### Install

```bash
./loadout install less
```

Installs `less` and `lessecho` to `<prefix>/bin/`. No runtime archive; both are
self-contained binaries. Member of `@core-cli`.

---

## p7zip 16.02

**Tool:** p7zip -- Unix port of 7-Zip; standalone `7za` binary  
**Version:** 16.02 (latest stable; SourceForge project stalled here)  
**Source:** https://sourceforge.net/projects/p7zip/files/p7zip/16.02/  
**Built:** 2026-05-30

### Prerequisites

```bash
dnf install gcc gcc-c++ make
```

gcc-toolset-14 works (with GCC 14 compat patches applied by build script).

### Build

```bash
./build/build-p7zip.sh --tag 16.02
```

Three GCC 14 compat patches applied inline by the script:

1. **`makefile.machine` OPTFLAGS**: add `-Wno-narrowing` -- suppresses narrowing
   warnings from HRESULT enum constants (`E_OUTOFMEMORY`, `E_INVALIDARG`) in
   `ErrorMsg.cpp`. GCC >= 7 treats these as errors.

2. **`CPP/7zip/Archive/7z/7zUpdate.cpp:817`**: change `file.Open(ui.Name)` to
   `file.Open(us2fs(ui.Name))`. `CInFile::Open()` takes `CFSTR` (i.e., `const char*`)
   but `ui.Name` is `UString` (wchar_t-based). The implicit conversion was accepted
   by older GCC but rejected by GCC 14.

3. **`CPP/7zip/Common/FileStreams.h`**: add `SetTime`/`SetMTime` no-op stubs inside
   `#else` of `#ifdef USE_WIN_FILE`. Called unconditionally from
   `ArchiveExtractCallback.cpp` and `Update.cpp`, but only defined under
   `USE_WIN_FILE`. When building `7za`, `makefile.list` defines `UNIX_USE_WIN_FILE`
   which activates `USE_WIN_FILE`, so the real implementations are used and the stubs
   are dead code. Stubs guard the `\!USE_WIN_FILE` case (other bundle targets).

**CRITICAL:** Do NOT pass `LOCAL_FLAGS=` on the make command line -- it overrides the
definition in `CPP/7zip/Bundles/Alone/makefile.list` which sets `-DUNIX_USE_WIN_FILE`,
`-DENV_UNIX`, `-DBREAK_HANDLER`, `-DUNICODE`, etc. All extra flags go in `makefile.machine`'s `OPTFLAGS`.

### Runtime library requirements

| Library | Source | Notes |
|---------|--------|-------|
| `libpthread.so.0` | EL8 glibc | Always available |
| `libstdc++.so.6` | EL8 system | Never bundle (per policy) |
| `libm.so.6` | EL8 glibc | Always available |
| `libgcc_s.so.1` | EL8 system | Never bundle (per policy) |
| `libc.so.6` | EL8 glibc | Always available |

No RPATH needed (zero bundled libs).

### glibc

Max symbol: `GLIBC_2.14`. Compatible with all EL8 machines.

### Install

```bash
./loadout install p7zip
```

Installs `7za` to `<prefix>/bin/`. No runtime archive; binary is self-contained.

---

## freetype 2.14.3 -- shared font rasterizer (EL8 SOURCE build)

**`build/build-freetype.sh` is the version authority for this lib.** `gui_libs`
owns `libfreetype.so.6` and is a `lib-bundle` with an empty `version` field, and
the payload file is named for the SONAME (`libfreetype.so.6.bz2`), so the
`6.20.6` minor is not recoverable from the tree. Bump the version here when you
bump `--tag`.

### Why it stopped being a shanghai'd EL8 lib (2026-08-10)

It was EL8's system freetype 2.9.1, extracted like the other 90 `gui_libs`
members. Two reasons that changed:

- 2.9.1 is a 2018 rasterizer, and it is the shared font engine for **every** GUI
  and terminal tool in the bundle: xterm, st, urxvt, gvim, Qt5, GTK3, cairo,
  pango, `libxul.so` (firefox), Xephyr, the octave fltk plugins.
- It pinned `pdftotext` at poppler 22.12.0 (poppler >= 23.01 wants freetype
  >= 2.10), stranding three years of poppler releases.

### Prerequisites

```bash
source /opt/rh/gcc-toolset-14/enable
sudo dnf install -y gcc make pkg-config bzip2-devel zlib-devel libpng-devel
# patchelf at ~/.local/bin/patchelf (bundled in this repo)
```

### Build

```bash
./build/build-freetype.sh --tag 2.14.3
./build/build-freetype.sh --tag 2.14.3 --deep-check   # + runtime archives, ~4 min
```

Source: `https://download.savannah.gnu.org/releases/freetype/freetype-2.14.3.tar.xz`.
Build is ~9 s. The install tree is deliberately **left behind** at
`/tmp/loadout-freetype-instdir-<TAG>` (version-scoped, per the `build-octave.sh`
lesson about fixed `/tmp` prefixes accumulating versions) because EL8's own
`freetype-devel` is 2.9.1, so anything that must *compile* against the loadout
freetype needs those headers -- see `build-pdftotext.sh --with-freetype`.

### Configure flags, all load-bearing

| Flag | Reason |
|------|--------|
| `--with-harfbuzz=no` | freetype >= 2.10 wants harfbuzz >= 2.0 for the autohinter; EL8 has harfbuzz 1.7.5, and harfbuzz links freetype **back** -- a circular bundled dep. EL8's own freetype is built the same way (the 2.9.1 payload copy had no `libharfbuzz` NEEDED), so this is not a regression. Cost: autohinter loses harfbuzz script coverage for complex scripts. |
| `--with-brotli=no` | WOFF2 only, and it would add `libbrotlidec.so.1` to NEEDED -- a lib this repo does not bundle. Leaving it on is textbook build-box masking: `brotli-devel` is installed on the build box and absent from a stock farm node. |
| `--with-png/zlib/bzip2=yes` | Matches the NEEDED set of the 2.9.1 payload copy exactly; all three are already in `lib64/`. |
| `--disable-static` | Only the shared lib ships. |

### The ABI is safe; the PIXELS are the risk -- so measure them

freetype keeps SONAME `libfreetype.so.6` and stays backwards-compatible across
this span, so the failure mode to expect from a bump is **cosmetic** -- glyph
rendering shifts across every GUI app -- not link errors. `ldd` clean proves
nothing about rendering, and eyeballing GUI apps is unreliable here (WSLg
caveats: Qt goes native Wayland and Weston reparents to an unnamed frame, so
`xwininfo` is not a verification tool either).

`build/freetype/compare-rendering.c` measures it instead. Compile it **once
against the OLD headers** and run it against each lib, which also exercises
the ABI claim directly (an old-header consumer driving the new shared object
-- what every already-built payload binary does after the swap). It reports
bitmap dimensions, pixel bytes and advance **separately**, because those have
very different blast radii.

Measured for 2.9.1 -> 2.14.3, over 8 faces x 24 chars x 7 pixel sizes:

| hint mode | pixels differ | bitmap dims | **advance** |
|---|---|---|---|
| `normal` (antialiased -- what GTK/Qt/cairo use) | 1.9% | 0 | **0** |
| `light` (`hintslight`, common fontconfig default) | 4.3% | 18 | **0** |
| `autohint` (forced) | 3.2% | 6 | 31 |
| `mono` (1-bit, unused by modern toolkits) | 38.4% | 16 | **0** |

Read that as: **no metric movement in the modes real applications use.**
Every advance change is confined to forced-autohint mode *and* to the
proportional `NerdFont-*` faces -- never the `NerdFontMono-*` ones, so a
terminal's cell grid cannot shift. The 38% in `mono` is the v35 -> v40
bytecode-interpreter change and only affects 1-bit unantialiased rendering.
What is left is sub-pixel antialiasing differences on a few percent of glyphs.

**Do not sanity-check a bump with one system font.** `DejaVuSans` and
`DejaVuSansMono` were **bit-identical** across this entire jump while every
`CascadiaCode`/`CaskaydiaCove` face moved -- a DejaVu-only check would have
reported a false all-clear. Test the bundled Nerd Fonts from
`payload/fonts/*.zip`.

2.14.3 removes exactly two exported symbols relative to 2.9.1 --
`FT_Outline_New_Internal` and `FT_Outline_Done_Internal`, both deprecated
internals. **Do not take that on faith on the next bump.** The script's
symbol-closure guard collects every undefined `FT_*` symbol across `bin/` and
`lib64/` (plus the runtime archives under `--deep-check`) and fails if the new
lib does not export one of them. A dropped symbol some consumer imports is an
undefined-symbol crash at first font load on a stock farm node, long after the
release -- precisely the build-box-masking class this repo keeps hitting.
Current closure: **66 distinct `FT_*` imports** from 14 consumers (`libcairo`,
`libXfont2`, `libQt5XcbQpa`, `libQt5WaylandClient`, `libfontconfig`,
`libharfbuzz`, `libpangoft2`, `liboctinterp`, `libXft`, `pdftotext.bin`,
`libpangocairo`, `xterm`, `libxul.so`, the octave fltk `.oct` plugins).

### Packaging

`strip` -> `patchelf --set-rpath '$ORIGIN'` -> `bzip2` ->
`payload/el8.x86_64.glibc2p28/lib64/libfreetype.so.6.bz2` (356K). Note the RPATH
is bare `$ORIGIN`, not the `$ORIGIN/../lib64` a `bin/` binary gets: `lib64/`
libs resolve their siblings in the same directory.

NEEDED: `libbz2.so.1 libpng16.so.16 libz.so.1 libpthread.so.0 libc.so.6`.
Max glibc symbol **GLIBC_2.14**. The script hard-fails on any NEEDED outside
that allowlist, which is what catches an accidental harfbuzz or brotli link.

---

## pdftotext (poppler 26.04.0) -- EL8 source build

**Why 26.04.0, not latest**: the ceiling is now **fontconfig**, not freetype.
poppler's own requirements by release (grep `FREETYPE_VERSION` /
`FONTCONFIG_VERSION` in its `CMakeLists.txt`):

| poppler | freetype | fontconfig | C++ |
|---|---|---|---|
| 23.12 | 2.10 | 2.13 | 17 |
| 24.08 .. 26.04 | 2.11 | 2.13 | 20 / 23 |
| 26.06+ | 2.13 | **2.15** | 23 |

EL8 has fontconfig 2.13.1, so **26.04.0 is the last buildable release**. Going
further means source-building and bundling fontconfig too -- a bigger blast
radius than freetype was, because fontconfig 2.15 also moves the font-cache
format and would force a cache rebuild for every user.

**This needs the loadout freetype, not EL8's.** EL8's `freetype-devel` headers
are 2.9.1, so cmake configures against those and fails the `>= 2.11` check.
`--with-freetype` is mandatory for that reason, and also guards the subtler
case: if a future EL8 point release nudged the system freetype just past the
minimum, the build would silently link against a freetype that is **not** the
one shipped in `lib64/`.

### Prerequisites

```bash
source /opt/rh/gcc-toolset-14/enable
# powertools repo must be enabled for lcms2-devel + openjpeg2-devel
sudo dnf install -y cmake gcc-c++ pkg-config \
    fontconfig-devel freetype-devel libjpeg-turbo-devel libpng-devel \
    libtiff-devel zlib-devel lcms2-devel openjpeg2-devel
```

### Build

```bash
./build/build-freetype.sh --tag 2.14.3              # prerequisite, see above
./build/build-pdftotext.sh --tag 26.04.0 \
    --with-freetype /tmp/loadout-freetype-instdir-2.14.3
./build/build-pdftotext.sh --tag 26.04.0 \
    --with-freetype /tmp/loadout-freetype-instdir-2.14.3 --data-tag 0.4.12
```

Source: `https://poppler.freedesktop.org/poppler-26.04.0.tar.xz` plus
`https://poppler.freedesktop.org/poppler-data-0.4.12.tar.gz`.

### Relocation + poppler-data (do not regress this)

Unix poppler resolves poppler-data (CJK CMaps, cidToUnicode, nameToUnicode,
unicodeMap) only from the compile-time `POPPLER_DATADIR` macro -- here the
temp build prefix, dead once deployed. Without the data, PDFs using
predefined CMaps with no embedded ToUnicode silently extract garbage
(`Missing language pack for 'Adobe-Japan1' mapping`). Three pieces fix it:

1. The build seds `poppler/GlobalParams.cc` so the constructor seeds
   `popplerDataDir` from `getenv("POPPLER_DATADIR")` when the caller passed
   nothing -- the single datadir use site already prefers the constructor
   value, so one line covers all lookups. **The constructor signature is
   version-sensitive**: it took `const char *customPopplerDataDir` through
   poppler 22.x and takes `std::string` by 26.04, so the 22.12-era sed silently
   matched nothing on the first 26.04 attempt. The script greps for the applied
   expression *and* for the injected `#include <cstdlib>` and hard-fails --
   keep both, because a pdftotext built without the patch does not crash, it
   extracts CJK as garbage, so nothing downstream would notice.
2. `bin/pdftotext` is a POSIX-sh wrapper (`build/pdftotext/pdftotext`) that
   exports `POPPLER_DATADIR=<prefix>/share/poppler` (user override wins) and
   execs `bin/pdftotext.bin`; poppler-data ships as
   `runtime/pdftotext.tar.bz2` -> `share/poppler/`.
3. The build and `tests/prebuilt-binaries` both extract a generated
   predefined-CMap PDF (`build/pdftotext/make-cjk-smoke-pdf.py`, UniJIS-UCS2-H,
   no ToUnicode) and require the hiragana back -- `-v` probes cannot catch a
   dead datadir. The build's copy stages the **patchelf'd** binary next to a
   populated `lib64/` and runs it under `env -i`, so it exercises the deployed
   `$ORIGIN/../lib64` resolution rather than whatever the build box has in
   `/usr/lib64`. That matters most for freetype: EL8's 2.9.1 is *older* than
   what this binary links against, so an unpatched staged copy would be tested
   against the wrong lib, or pass here and die on a farm node.

### Key CMake flags

| Flag | Value | Reason |
|------|-------|--------|
| `BUILD_SHARED_LIBS` | OFF | Static libpoppler -> single self-contained binary |
| `ENABLE_UTILS` | ON | Build pdftotext and other utils |
| `ENABLE_GLIB` | OFF | No GLib/GObject bindings needed; avoids glib >= 2.88 dep |
| `ENABLE_QT5/QT6` | OFF | No Qt bindings needed |
| `ENABLE_NSS3` | OFF | No PDF encryption support; avoids NSS dep |
| `ENABLE_GPGME` | OFF | Digital-signature support poppler added after 22.12; wants Gpgmepp >= 1.19, which EL8 has no package for. Configure **errors** rather than degrading, so this is mandatory, not cosmetic. |
| `ENABLE_LIBTIFF` | OFF | poppler >= 25.x wants tiff >= 4.3; EL8 has 4.0.9. TIFF only feeds `pdfimages`/`pdftoppm` output formats, which this package does not ship, so it costs nothing here. |
| `ENABLE_LIBCURL` | OFF | No remote PDF URI support; avoids libcurl and transitive SSL deps |
| `ENABLE_LIBOPENJPEG` | openjpeg2 | JPEG2000 support (bundles libopenjp2.so.7) |
| `ENABLE_CPP` | OFF | No C++ wrapper lib; only utils needed |
| `ENABLE_BOOST` | OFF | No Boost dep |
| `CMAKE_PREFIX_PATH` / `Freetype_ROOT` | `--with-freetype` | Point cmake at the loadout freetype; see above |

### Runtime library table

| Library | Source | On EL8 base? |
|---------|--------|--------------|
| **libfreetype.so.6** | **bundled** (2.14.3, source-built) | EL8's own is 2.9.1 -- too old to link against |
| libfontconfig.so.1 | EL8 system | OK always |
| libjpeg.so.62 | EL8 system | OK always |
| libpng16.so.16 | EL8 system | OK always |
| libpthread.so.0 | EL8 system (glibc) | OK always |
| libm.so.6, libc.so.6 | EL8 system (glibc) | OK always |
| libz.so.1 | EL8 system | OK always |
| libgcc_s.so.1, libstdc++.so.6 | EL8 system | OK always |
| **liblcms2.so.2** | **bundled** | X powertools only |
| **libopenjp2.so.7** | **bundled** | X powertools only |

`libtiff.so.5` and its `libjbig.so.2.1` dep dropped out of NEEDED with
`ENABLE_LIBTIFF=OFF`; `libbz2`/`libexpat`/`libuuid` are no longer direct NEEDED
either (they arrive transitively through fontconfig and the bundled freetype).

Max glibc symbol: **GLIBC_2.17** -- compatible with all EL8 machines.

### Packaging

Build script:
1. Builds libpoppler.a statically (no companion `.so` needed)
2. Builds pdftotext binary linking against static libpoppler + system shared libs
3. Bundles `liblcms2.so.2` and `libopenjp2.so.7` from the EL8 build machine
4. `strip` -> `patchelf --set-rpath '$ORIGIN/../lib64'` -> `bzip2 -kf` -> copy to `payload/el8.x86_64.glibc2p28/bin/pdftotext.bz2`
5. Companion libs stripped -> `bzip2 -kf` -> copy to `payload/el8.x86_64.glibc2p28/lib64/`
6. RPATH `$ORIGIN/../lib64` lets the binary find bundled liblcms2/libopenjp2 when installed at `<prefix>/bin/`

### Install

```bash
./loadout install pdftotext
```

Installs `pdftotext` to `<prefix>/bin/`, `liblcms2.so.2` and `libopenjp2.so.7` to `<prefix>/lib64/`.

### Usage

```bash
pdftotext file.pdf                  # stdout, best-effort encoding
pdftotext -layout file.pdf -        # preserve column layout, stdout
pdftotext -f 3 -l 5 file.pdf -     # pages 3-5 only
pdftotext file.pdf out.txt          # write to file
```

---

## cloc 2.12 -- Count Lines of Code (Perl script, not a build)

cloc is a single self-contained Perl script -- NOT a compiled binary. EL8 ships
perl 5.26.3 (`/usr/bin/perl`), and cloc embeds the few non-core modules it needs
(Regexp::Common, Algorithm::Diff) inside the script itself, so it runs with bare
system perl and zero CPAN deps.

### Add/update

```bash
VER=2.12
curl -fsSL -o cloc \
  "https://github.com/AlDanial/cloc/releases/download/v${VER}/cloc-${VER}.pl"
/usr/bin/perl cloc --version          # sanity: prints the bare version, e.g. 2.12
xz -6 -T1 -c cloc > cloc.xz
cp cloc.xz payload/el8.x86_64.glibc2p28/bin/cloc.xz
chmod 644 payload/el8.x86_64.glibc2p28/bin/cloc.xz
./build/strip-all-elf-binaries              # records cloc.xz as a non-ELF payload, skips stripping
```

- Shebang is `#\!/usr/bin/env perl` -- resolves to EL8's `/usr/bin/perl` at runtime.
- No patchelf, no bundled libs, no RPATH -- it's a script. `strip-all-elf-binaries`
  decompresses, sees a non-ELF payload, records the sha in `.strip-manifest`, and
  skips it on later runs (same handling as the other non-ELF bin payloads).
- packages.json: `kind: bin`, `tags: ["dev","data"]`, no `libs`.
- farm-versions: `strategy_flag(["--version"], r"([0-9]+\.[0-9]+)")` (cloc prints a
  bare two-part version). check-versions resolves latest from the GitHub homepage.

Install: `./loadout install cloc` (also swept into the full `@shared-all` tree).

---

## scc 3.7.0 -- Sloc Cloc and Code (Go static prebuilt)

scc is a Go binary; official releases are statically linked. Just download and
package -- no glibc concern, no patchelf, no libs.

```bash
curl -fsSL -o scc.tgz \
  "https://github.com/boyter/scc/releases/download/v3.7.0/scc_Linux_x86_64.tar.gz"
tar xzf scc.tgz                       # yields ./scc
file scc                              # ELF ... version 1 (SYSV) -> statically linked
bzip2 -kf scc
cp scc.bz2 payload/el8.x86_64.glibc2p28/bin/scc.bz2
chmod 644 payload/el8.x86_64.glibc2p28/bin/scc.bz2
./build/strip-all-elf-binaries
```

packages.json `kind: bin`, `tags: [dev,data]`, no libs.
farm-versions: `strategy_flag(["--version"], r"scc version ([0-9]+\.[0-9]+\.[0-9]+)")`.

## tokei 14.0.0 -- code counter (Rust, EL8 SOURCE build)

tokei's latest stable tag (v14.0.0) ships **no prebuilt binaries**, and v13 is an
alpha (excluded by the stable-only policy). The older v12.1.2 has an official musl
static, but to stay on the latest stable we build v14.0.0 from source on EL8 -- which
also yields a native glibc-2.28 binary. cargo (1.95) is available; crates.io is not in
the sandbox allowlist, so the build needs network outside the sandbox.

```bash
source /opt/rh/gcc-toolset-14/enable
git clone --depth 1 --branch v14.0.0 https://github.com/XAMPPRocky/tokei.git
cd tokei
cargo build --release                 # ~25s; pulls crates from crates.io
TOK=target/release/tokei
readelf -V "$TOK" | grep -oE 'GLIBC_[0-9]+\.[0-9]+' | sort -V | tail -1   # GLIBC_2.28 OK
ldd "$TOK"                             # libgcc_s, libpthread, libdl, libc -- all EL8 base
strip "$TOK"
bzip2 -kf "$TOK"
cp "$TOK.bz2" payload/el8.x86_64.glibc2p28/bin/tokei.bz2   # (copy the stripped+bz2'd file)
chmod 644 payload/el8.x86_64.glibc2p28/bin/tokei.bz2
./build/strip-all-elf-binaries
```

- System libs only -> no bundling, no RPATH. Max glibc 2.28 (native EL8 build).
- packages.json `kind: bin`, `tags: [dev,data]`, no libs.
- farm-versions: `strategy_flag(["--version"], r"tokei ([0-9]+\.[0-9]+\.[0-9]+)")`.
- When tokei resumes shipping prebuilts (>v14) or v14 gets binaries, a download is fine.

Install both: `./loadout install scc,tokei` (both swept into the full `@shared-all` tree).

---

## flameshot 13.3.0 -- GUI screenshot tool (Qt6->Qt5 EL8 back-port)

**PULLED FROM THE PAYLOAD as of 2026-08-30 -- do not re-add without fixing the
root cause first.** flameshot depends on `gui_libs`' `libQt5Network.so.5`,
which EL8's qt5-qtbase RPM builds `-openssl-linked` against system
`libssl.so.1.1`/`libcrypto.so.1.1`. EL8 always has those (openssl-libs-1.1.1);
Arch/CachyOS never does (OpenSSL 3 only, no 1.1 compat by default) -- and
because ELF loading requires *every* NEEDED entry to resolve before a process
can even start, this is not a degraded feature, it is flameshot refusing to
launch at all: `error while loading shared libraries: libssl.so.1.1`.

Attempted fix: rebuild just `libQt5Network.so.5` from the same qt5-qtbase
source+patches, linked against OpenSSL 3 (`openssl3-devel`/`openssl3-libs`
from EPEL, `OPENSSL_LIBS`/`CPATH` env vars -- Qt's own OpenSSL config test is
a hardcoded compile check, not pkg-config, so a PKG_CONFIG_PATH shim is
silently ignored for this one library specifically). That configures and
compiles, but fails at the QtNetwork *link* step:
`undefined reference to 'SSL_get_peer_certificate'`,
`undefined reference to 'EVP_PKEY_base_id'`. Qt 5.15.3 (2021-03) predates
OpenSSL 3.0 (2021-09); its `qsslsocket_openssl_symbols.cpp` resolves every
OpenSSL function by name and doesn't know OpenSSL 3 renamed these. Real fix
exists upstream (later Qt 5.15.x point releases patched the OpenSSL glue for
3.0 compat) but requires sourcing and applying those actual commits, with an
unknown number of further symbol mismatches beyond the first two the linker
reports -- open-ended enough that it was deliberately deferred rather than
attempted blind. See `build/build-qt5network-openssl3.sh` for the full
attempt and exact failure.

The cheaper alternative not yet tried: reconfigure with `-openssl-runtime`
instead of `-openssl-linked` -- QtNetwork would `dlopen()` whatever OpenSSL is
present at actual runtime (1.1 on EL8, 3.x on Arch) with no hard link-time
dependency and no patches needed, gracefully degrading if none is found. This
would fix every `gui_libs` consumer's OpenSSL story at once, not just
flameshot's, and is probably the right first thing to try before attempting
the OpenSSL-3-symbol-compat patches above.

To re-add flameshot: fix `gui_libs`' `libQt5Network.so.5` by one of the above,
then restore the `"flameshot"` entry in `payload/packages.json` (removed
2026-08-30, see git history) and its membership in `@gui-suite`.

**Not the only casualty.** `nedit-ng` and `nvim-qt` hit the identical
`libQt5Network.so.5` dependency and were pulled the same day for the same
reason -- see their own sections (`## nedit-ng build notes`, `## nvim-qt build
notes`). Fixing `libQt5Network.so.5` once restores all three.

---

flameshot >=13.0 is **Qt6-only upstream**, and NO prebuilt channel ships a
glibc<=2.28 binary (fc41/42 = 2.38/2.40, deb = 2.35/2.36/2.39, **AppImage = 2.34**).
EL8 has only Qt5 5.15 (what gui_libs bundles) and no Qt6. So we back-port the
current release to Qt5 with a small, stable patch set and build natively -> glibc 2.27.

**This is a MAINTAINED FORK-PATCH.** `build-flameshot.sh` applies the patches via a
Python block that **fails loudly if any target string is missing** -- so a breaking
upstream change surfaces at build time. Re-derive on each flameshot bump.

### Build

```bash
sudo dnf install -y cmake qt5-qtbase-devel qt5-qtsvg-devel qt5-qttools-devel libxcb-devel
./build/build-flameshot.sh --tag v13.3.0
```

### The Qt6->Qt5 patch set (all stock idioms)

| File | Qt6 -> Qt5 |
|------|-----------|
| `src/CMakeLists.txt` | `qt6_{create,add}_translation` -> `qt5_...` (command names can't be `-D`-parameterized) |
| `src/config/generalconf.cpp` | `QStringDecoder/Encoder(System)` -> `QString::fromLocal8Bit / toLocal8Bit` (both versions) |
| `notifierbox.{h,cpp}`, `pinwidget.{h,cpp}` | `enterEvent(QEnterEvent*)` -> `QEvent*` (guarded `#if QT_VERSION >= 6`) |
| `draggablewidgetmaker.cpp` | `QMouseEvent::globalPosition()` -> `globalPos()` |
| `capturewidget.cpp` | `QList<QPair> << std::pair(` -> `qMakePair(` (Qt6 made `QPair`==`std::pair`) |
| `tools/text/textconfig.cpp` | `QFontDatabase::families()` (static) -> `QFontDatabase().families()` (instance) |
| `main.cpp` | `QLibraryInfo::path` -> `location`; add `#include <QDebug>` |

### CMake flags (set by the script)

`-DQT_VERSION_MAJOR=5 -DQT_DEFAULT_MAJOR_VERSION=5` (flameshot's own CMake is
parameterized by `Qt${QT_VERSION_MAJOR}`), `-DUSE_KDSINGLEAPPLICATION=OFF` (its
find_package is hardcoded `-qt6`; this only loses single-instance enforcement),
`-DUSE_WAYLAND_CLIPBOARD=OFF` (needs KF6GuiAddons, absent on EL8).

### Packaging / runtime

GUI tool, links Qt5 (Core/Gui/Widgets/Network/DBus/Svg) + X11/xcb -- **all from gui_libs**.
strip -> `patchelf --set-rpath '$ORIGIN/../lib64'` -> bzip2. `depends: ["gui_libs"]`,
non-optional, in `@gui-suite`. Needs `DISPLAY`. Max glibc GLIBC_2.27. ~2.2M bin.

Install: `./loadout install gui_libs,flameshot`

## firefox 140.14.0 -- Mozilla Firefox ESR (shanghai bundle from EL8 BaseOS RPM)

Mozilla Firefox does not get a source build -- its Rust + autoconf +
gn build chain is enormous and not in scope for this repo. Instead we
shanghai the EL8 BaseOS/AppStream RPM: refresh the system install to
the freshest ESR, copy the runtime tree, and add a thin POSIX-sh
launcher. **No self-update:** the bundle ships no `updater` binary and
upstream's would need root + the Mozilla install layout -- updates come
from build-firefox.sh bumps only (ESR point releases hit Alma 8
AppStream within days of upstream).

### Build

```bash
sudo dnf upgrade -y firefox
rpm -q firefox                # capture exact version, e.g. firefox-140.14.0-1.el8_10.alma.1.x86_64
./build/build-firefox.sh --tag 140.14.0
```

Offline / non-EL8 host (used for the 140.14.0 bump):

```bash
# download from https://repo.almalinux.org/almalinux/8/AppStream/x86_64/os/Packages/:
#   firefox-<ver>-*.rpm  nspr-*.rpm  nss-3*.rpm  nss-util-*.rpm
#   nss-softokn-*.rpm  nss-softokn-freebl-*.rpm
./build/build-firefox.sh --tag 140.14.0 --from-rpms <dir-with-the-rpms>
```

Script:
- Verifies `rpm -q firefox` matches `--tag` so the bundled version
  and the binaries can't drift (the --from-rpms path checks the rpm
  filename NVR instead).
- Stages `/usr/lib64/firefox/` -> `$STAGE/lib/firefox/` via `cp -a`.
- Drops a thin POSIX-sh wrapper at `$STAGE/bin/firefox` that derives
  prefix from `$0` and exec's `$prefix/lib/firefox/firefox-bin`.
- Rewrites two absolute symlinks the RPM ships:
  - `lib/firefox/dictionaries -> /usr/share/myspell` -- deleted (the
    built-in Firefox dictionaries still ship in the bundle; users
    wanting Hunspell extras install hunspell on the host).
  - `lib/firefox/browser/defaults/preferences -> /usr/lib64/firefox/defaults/preferences`
    -- replaced with a real directory containing a copy of the prefs.
    Why not a relative symlink: `strip-all-elf-binaries`'s tar
    re-creation step uses `os.walk(followlinks=False)` and silently
    drops symlinks-to-directories on rewrite, so the symlink would
    disappear from the bundled archive.
- Copies `/usr/share/applications/firefox.desktop` (best-effort).
- Wipes any stale `firefox.tar.bz2.part-*` chunks before tarring so
  strip-all-elf-binaries' chunk0-sha manifest cache doesn't block a fresh
  rewrite.
- `tar cjf` to `runtime/firefox.tar.bz2`, updates `packages.json`
  version, runs `./build/strip-all-elf-binaries` which strips ELFs inside
  the archive and auto-chunks the final ~136 MB output into
  `firefox.tar.bz2.part-NNN` shards (4 x ~40 MiB).

### Bundle layout

```
./bin/firefox                            # POSIX-sh launcher
./lib/firefox/                           # full /usr/lib64/firefox/ tree
    firefox-bin                          # RPATH=$ORIGIN -- finds bundled libmoz*.so
    libxul.so                            # ~150 MB, all the Mozilla code
    libmozsandbox.so, libgkcodecs.so, ...  # bundled, $ORIGIN-resolved
    libavcodec.so.61, libavutil.so.59, libswresample.so.5  # decode-only FFmpeg
    omni.ja, browser/omni.ja             # packed JS/CSS/XUL frontend
    browser/extensions/langpack-*.xpi    # bundled langpacks
    browser/defaults/preferences/        # real dir (was symlink)
./share/applications/firefox.desktop     # XDG menu entry
```

### H.264 / AAC need a bundled system FFmpeg (Facebook-Reels trap)

Firefox's built-in `ffvpx` decoder covers VP8/VP9/AV1/Opus/Vorbis/FLAC/MP3
and needs nothing from the host. It does **not** cover H.264 or AAC. For
those, `FFmpegRuntimeLinker` `dlopen`s a *system* FFmpeg by soname --
preferred candidate `libavcodec.so.61` first, down to `.53` -- and drives it
through `FFmpegLibWrapper`'s symbol table; `canPlayType('video/mp4;
codecs="avc1..."')` answers `""` without one.

EL8 ships no FFmpeg and no EPEL package exists, so every H.264/AAC source
(Facebook Reels, AVC YouTube, WebRTC H.264) failed with
`NS_ERROR_DOM_MEDIA_METADATA_ERR` while the `--version`-only probe stayed
green -- the fourth firefox universal-host regression of this shape.

`build-firefox.sh` now builds a **decode-only FFmpeg 7.1.5** in the container
and co-locates three libs in `lib/firefox/` (`RPATH=$ORIGIN`, so they resolve
each other; the wrapper already prepends that dir to `LD_LIBRARY_PATH`):

| lib | note |
|---|---|
| `libavcodec.so.61` | macro 61 == Firefox's first dlopen candidate; `--disable-everything --enable-decoder=h264,hevc,aac,aac_latm,mp3,flac,opus,vorbis,av1,vp8,vp9` |
| `libavutil.so.59` | NEEDED by avcodec |
| `libswresample.so.5` | NEEDED by avcodec; AAC resampling |

Why build rather than shanghai: no EL8 rpm exists, and a full upstream build
drags in hundreds of encoders/muxers Firefox never calls. Output is ~5.7 MB
stripped. Tarball pinned by sha256.

**ABI guard, asserted every build** (`build/firefox/check-decode.py`):
`avcodec_version()` macro must be `<= 61` (a `.62` lib is never attempted --
it would be silently ignored) and micro `>= 100` (marks FFmpeg, not LibAV;
`FFmpegLibWrapper` refuses LibAV and anything below 54.35.1); then `h264` and
`aac` decoders must resolve, and both must actually decode committed
elementary-stream vectors through the exact
parser -> `avcodec_send_packet` -> `avcodec_receive_frame` sequence Firefox
uses. Same script runs in stage-verify and in `tests/prebuilt-binaries`
against the installed tree. The vectors (`build/firefox/{h264,aac}.es`) are
raw Annex-B / ADTS, not MP4 -- libavcodec's parser expects elementary
framing, which is also what streamed media presents.

**Never stage these into `$prefix/lib64`.** They would join the loader path
of every application on newer hosts, shadowing the host's own (complete)
FFmpeg with this narrow decode-only build. `lib/firefox/` is private to the
browser.

### NSS / NSPR are BUNDLED (the version-`NSS_3.107`-not-found trap)

Firefox 140's `libxul.so` requires `NSS_3.107`. AlmaLinux 8.10 shipped
`nss-3.90` at GA; the symbol only appears in `nss >= 3.107`. The build
box happened to have `nss-3.112` **only because the firefox RPM pulled
it in as a dep**, so `ldd`/`--version` looked clean here -- classic
build-box masking (same trap as the octave support libs). On an
un-patched farm node firefox aborts at startup:

```
/lib64/libnss3.so: version `NSS_3.107' not found (required by .../libxul.so)
Couldn't load XPCOM.
```

`firefox --version` then silently falls through to the 115-ESR
`/usr/bin/firefox`, which *looks* like "the bundle didn't update."

Fix = carry the NSS runtime closure inside the bundle and force the
loader to prefer it:

- 7 NEEDED: `libnss3 libnssutil3 libsmime3 libssl3 libnspr4 libplc4 libplds4`
- 5 dlopen plugins: `libsoftokn3 libfreebl3 libfreeblpriv3 libnssdbm3`

The build script copies these from `/usr/lib64/` into `lib/firefox/`,
`strip`s then `patchelf --set-rpath '$ORIGIN'` each (strip-before-
patchelf per the ELF rule; the strip-script's `elf_has_rpath` guard
then skips them).

### The trust module must stay SYSTEM-provided (SEC_ERROR_UNKNOWN_ISSUER trap)

`libnssckbi.so` and `libnsssysinit.so` are **NOT bundled** -- on purpose,
with a build-time guard that fails the build if they reappear. This is
also what Mozilla's official Linux tarballs do (they ship no ckbi).

On EL8/Fedora, `/usr/lib64/libnssckbi.so` is an alternatives symlink to
p11-kit's **trust proxy**, which reads the system trust store from
hardcoded distro paths (`/etc/pki/ca-trust/...`). Bundling that proxy
made every HTTPS site fail with `SEC_ERROR_UNKNOWN_ISSUER` on any
non-EL8 distro (Arch-family keeps trust in `/etc/ssl/certs`; the proxy
found no roots at all). Classic build-box masking: works on EL8, zero
TLS trust anywhere else -- and it evaded the dest-dir smoke because a
`--version`/screenshot run against `data:` URLs never verifies a cert.

Without a bundled ckbi, NSS dlopens the **host's** trust module
(`libnssckbi.so` on the default loader path -- classic compiled roots,
or the host's working p11-kit proxy). Every mainstream distro provides
one; the bundle no longer cares where that host keeps its roots.

Smoke (dest-dir shape, `env -i`, on a NON-EL8 host -- this is the only
way the masking gets caught):

```bash
<dest>/bin/firefox --headless --profile /tmp/p \
  --screenshot /tmp/x.png https://example.com
# must render; and no "Not Secure" interstitial for a well-known CA site
```

**RPATH alone is not enough.** The EL8 RPM's `firefox-bin` and
`libxul.so` have **no RPATH/RUNPATH** -- firefox-bin dlopens libxul by
absolute path, but libxul's NEEDED libs (nss, libmoz*) get resolved by
the loader with no app-dir on the search path. So the wrapper must
`export LD_LIBRARY_PATH="$libdir:$LD_LIBRARY_PATH"` (mirrors the stock
`/usr/bin/firefox` launcher) -- and NOTHING else. Do NOT add
`$prefix/lib64` (gui_libs): on hosts newer than EL8 that shadows the
host GTK3/dbus stack with EL8-era copies and breaks theme engines /
spawned helpers (symptom: firefox "reaches outside its install space"
and misbehaves). Keep the loader path inside the bundle; bundle any
soname the host can't supply (next section). Verify after a build
with:

```bash
env -i PATH=/usr/bin:/bin LD_DEBUG=libs <stage>/bin/firefox --version 2>&1 \
  | grep 'libnss3.so' | grep 'calling init'
# must print the BUNDLE path, not /lib64
```

### libffi.so.6 + libjpeg.so.62 are BUNDLED (the soname-gap-on-newer-hosts trap)

`libxul.so` NEEDEDs `libffi.so.6` and `libjpeg.so.62` (EL8 sonames the
build links against). EL8 hosts provide both in `/lib64`, and
`gui_libs` also ships copies to `<prefix>/lib64` -- so the EL8 smoke
never failed. But hosts with newer userlands have **no such sonames at
all** (Arch-family: libffi 3.4 = `.so.8` only, libjpeg-turbo 3 =
`.so.8` only), and with the loader path inside the bundle there is
nothing to resolve them:

```
XPCOMGlueLoad error for file .../lib/firefox/libxul.so:
libffi.so.6: cannot open shared object file: No such file or directory
Couldn't load XPCOM.
```

Fix = bundle the host-gap sonames **co-located** in `lib/firefox/`
with `RPATH=$ORIGIN`, same staging loop as the NSS set (14th/15th
entries: `libffi.so.6`, `libjpeg.so.62`, copied from `/usr/lib64` on
the build box). The wrapper's existing `$libdir` prepend resolves
them. Rule of thumb for adding more: bundle only sonames the TARGET
host cannot provide; everything the host has, the host copy must win
(GTK/dbus/mesa...), which is why `$prefix/lib64` must stay OFF the
wrapper's loader path.

Verify with the dest-dir shape on a host that lacks the sonames --
`env -i` so the dev shell's `LD_LIBRARY_PATH` can't mask a gap:

```bash
<dest>/bin/firefox --version    # must print, not XPCOMGlueLoad
```

and assert the host stack stayed authoritative:

```bash
<dest>/bin/firefox --headless --screenshot /tmp/x.png data:text/html,ok
ldd-with-LD_LIBRARY_PATH=<bundle>/lib/firefox <bundle>/lib/firefox/libxul.so \
  | grep libgtk-3   # must resolve to /usr/lib, not `<prefix>/lib64`
```

### Runtime libs still assumed present on EL8 (NOT bundled)

- glibc + libstdc++ + libgcc_s -- policy
- `libsqlite3.so.0` -- softokn3 dep; EL8 base sqlite (3.26), identical on
  build + dest, never security-bumped, so safe to leave external
- `libtasn1.so.6` -- nssckbi dep; EL8 base, stable
- libasound2 -- alsa-lib, present on every EL8 desktop/farm node
- libfontconfig -- already declared in gui_libs anyway

`libfreetype` used to be on this list. It is now **bundled and source-built**
(2.14.3, see the freetype section) and still reached through `gui_libs`, so
`libxul.so` resolves the loadout copy rather than EL8's 2.9.1.

`libffi.so.6` and `libjpeg.so.62` used to be on this list implicitly
(EL8 base + `gui_libs` lib64 twins). Both are now **bundled
co-located** -- see the soname-gap section above; `libasound2` is the
remaining same-shape entry (every EL8 host has it; on soname-gap hosts
it resolves from the host or needs the same treatment if ever
reported).

`depends: ["gui_libs"]` pulls in the GTK3 / cairo / pango / X11 /
Wayland stack libxul.so dlopens at runtime.

### Packaging / runtime

`kind: bin`, empty `bins` (launcher is inside the archive),
`archive: payload/PLATFORM/runtime/firefox.tar.bz2`, `depends:
["gui_libs"]`. In both `@gui-suite` (explicit member) and
`@shared-all` (via the `@all` synthetic group). Installer
function: `install_firefox_runtime()` in `loadout_main.py`. Needs
`DISPLAY` or `WAYLAND_DISPLAY` for the GUI; `--headless` works too.

The Fedora-shipped `/usr/bin/firefox` launcher is intentionally **not**
carried forward. It hardcodes `/etc/gre.d/gre64.conf`, `/etc/fonts`,
`/etc/firefox` langpack management, and SELinux `restorecon` paths
that don't apply to a relocatable `$HOME` install. firefox-bin
handles its own Wayland/X11 detection (`WAYLAND_DISPLAY` /
`XDG_SESSION_TYPE` env).

Install: `./loadout install gui_libs,firefox` (or just `firefox` --
gui_libs is auto-pulled via depends).

### Updating

```bash
sudo dnf upgrade -y firefox
rpm -q firefox
./build/build-firefox.sh --tag <new-version>
# or, offline / off the EL8 box:
./build/build-firefox.sh --tag <new-version> --from-rpms <rpm-dir>
git add payload/el8.x86_64.glibc2p28/runtime/firefox.tar.bz2.part-* \
        .strip-manifest payload/packages.json README.md
git commit -m 'feat(payload): firefox <version> shanghai bundle'
```

(README.md too -- the package table is Tier-1 sync-gated on the version
via `build/gen-readme-table`.)

The shanghai approach means the bundle is only as fresh as the EL8
RPM. AlmaLinux tracks Firefox ESR closely -- typically only a few
days behind upstream ESR. No special action needed beyond
`dnf upgrade`.

## fio 3.42 -- Flexible I/O tester (storage/filesystem benchmark, EL8 SOURCE build)

fio measures storage and filesystem performance (random/sequential
read/write, IOPS, bandwidth, latency) across many ioengines.

Build script: `build/build-fio.sh --tag fio-3.42`.

### Prerequisites

```bash
sudo dnf install -y libaio-devel zlib-devel    # headers for the two linked libs
. /opt/rh/gcc-toolset-14/enable
```

### Configure flags (the real ones)

```bash
./configure --disable-native --disable-http
```

- `--disable-native` -- no `-march=native`; the binary must run on every
  farm CPU generation, not just the build box.
- `--disable-http` -- **critical.** With curl-devel present, configure
  auto-enables the `http` ioengine and links `libcurl.so.4`, dragging in
  the entire `libssl/libcrypto/libnghttp2/libidn2/libssh/libpsl/krb5/ldap/
  brotli/sasl` closure (~25 extra NEEDED libs) -- heavy, not guaranteed on
  a minimal node, and useless for a filesystem benchmark. Disabling it
  cuts the closure down to libaio + zlib + glibc.

zlib and libaio are auto-detected (both `-devel` installed) and kept --
libaio is the realistic async-I/O engine; zlib is iolog compression.

### Linked libs

After `--disable-http`, `ldd fio` (non-glibc only):

| lib | source | handling |
|-----|--------|----------|
| `libaio.so.1` | EL8 `libaio` RPM (`/usr/lib64/libaio.so.1`) | **bundled** -> `lib64/libaio.so.1.bz2`, soname `libaio.so.1`, RPATH `$ORIGIN` |
| `libz.so.1` | already bundled in `lib64/` | reused (declared in fio's `libs`) |

Everything else (`librt`, `libpthread`, `libm`, `libmvec`, `libdl`,
`libc`) is glibc 2.28 -- present on every EL8 target, never bundled.

> **Self-contained check (octave lesson):** the build box has
> `libaio.so.1` in system `/lib64`, so a naive `ldd` on the build box
> masks a missing RPATH. Always verify against an isolated tree:
> decompress `bin/fio` + `lib64/{libaio,libz}.so.1` into
> `/tmp/x/local/{bin,lib64}` and confirm `ldd` resolves both libs to the
> bundle path, not `/lib64`.

### Packaging

The build script does strip -> patchelf -> bzip2 for both fio and libaio,
then you run the strip normalizer (skips both via the RPATH guard):

```bash
./build/build-fio.sh --tag fio-3.42
./build/strip-all-elf-binaries
git add payload/el8.x86_64.glibc2p28/bin/fio.bz2 \
        payload/el8.x86_64.glibc2p28/lib64/libaio.so.1.bz2 \
        .strip-manifest payload/packages.json \
        build/build-fio.sh \
        build/farm-versions \
        build/ADDING_BINARIES.md
git commit -m 'feat(payload): fio 3.42 storage/filesystem benchmark'
```

### Install / usage

```bash
./loadout install fio
fio --name=test --ioengine=libaio --rw=randread --size=1g --filename=./tf
```

`fio` is in `@shared-all` automatically (`@shared-all`
covers every non-group, non-env package).

---

## numr 0.5.5 -- text calculator with vim-style TUI (Rust, EL8 SOURCE build)

numr is a cargo workspace (`crates/numr-{core,cli,editor,tui}`). The headline
command is the TUI binary `numr`, built from `crates/numr-tui`. It ships no
official EL8 prebuilt (Homebrew/AUR/`cargo install` only), so we build from the
latest stable tag on EL8, which also yields a native glibc-2.28 binary. cargo
(1.95) is available; crates.io is not in the sandbox allowlist, so the build
needs network outside the sandbox.

The whole thing is one self-contained binary -- **no runtime data files**, so
unlike fish there is no runtime tarball.

**TLS/openssl trap (avoided):** numr-tui pulls numr-core with the `fetch`
feature for live currency rates. `fetch` uses reqwest, which would normally drag
in openssl (-> `libssl`/`libcrypto` NEEDED, neither bundled). But the workspace
manifest pins `reqwest = { default-features = false, features = ["json",
"rustls-tls"] }`, so TLS is pure-Rust rustls and the binary has **no openssl
NEEDED entry**. Confirmed below. Live rates simply no-op offline; all other math
(units, variables, static conversions) needs no network.

```bash
build/build-numr.sh --tag v0.5.5
```

What the script does (run from any cwd):

```bash
source /opt/rh/gcc-toolset-14/enable
git clone --filter=blob:none https://github.com/nasedkinpv/numr.git
cd numr && git checkout v0.5.5
cargo build --release -p numr-tui          # produces target/release/numr
N=target/release/numr
readelf -V "$N" | grep -oE 'GLIBC_[0-9]+\.[0-9]+' | sort -V | tail -1   # GLIBC_2.28 OK
readelf -d "$N" | grep NEEDED              # libgcc_s, libpthread, libm, libdl, libc -- all EL8 base
strip "$N"
patchelf --set-rpath '$ORIGIN/../lib64:$ORIGIN/../lib' "$N"
bzip2 -kf "$N"
cp "$N.bz2" payload/el8.x86_64.glibc2p28/bin/numr.bz2
chmod 644 payload/el8.x86_64.glibc2p28/bin/numr.bz2
./build/strip-all-elf-binaries
```

- System libs only (glibc + libgcc_s) -> no bundling. RPATH set anyway, harmless.
- `numr --version` prints `numr-tui 0.5.5` (the package name, not `numr`) --
  farm-versions regex must allow the suffix: `r"numr(?:-tui)? ([0-9]+\.[0-9]+\.[0-9]+)"`.
- packages.json `kind: bin`, `tags: [tui,math]`, no libs; member of `@core-cli`.
- The TUI opens when run with no FILE arg; `numr <file>` opens/persists a sheet.

Install: `./loadout install numr` (also pulled by `@core-cli` and the full
`@shared-all` tree).

---

## shellcheck 0.11.0 -- shell-script static-analysis linter (static prebuilt)

shellcheck is a Haskell binary; building the GHC toolchain on EL8 is a sprawl,
but upstream ships a **fully static** linux.x86_64 release (no `ld-linux`, no
glibc syms -- `ldd` says "not a dynamic executable"). So download and package --
no glibc concern, no patchelf, no libs. The asset is already `strip`ped.

```bash
curl -fsSL -o sc.tar.xz \
  "https://github.com/koalaman/shellcheck/releases/download/v0.11.0/shellcheck-v0.11.0.linux.x86_64.tar.xz"
tar xf sc.tar.xz                                  # yields ./shellcheck-v0.11.0/shellcheck
file shellcheck-v0.11.0/shellcheck                # ELF ... statically linked, stripped
ldd  shellcheck-v0.11.0/shellcheck                # "not a dynamic executable"
bzip2 -kf shellcheck-v0.11.0/shellcheck
cp shellcheck-v0.11.0/shellcheck.bz2 payload/el8.x86_64.glibc2p28/bin/shellcheck.bz2
chmod 644 payload/el8.x86_64.glibc2p28/bin/shellcheck.bz2
./build/strip-all-elf-binaries
```

- packages.json `kind: bin`, `tags: [shell,lint]`, no libs; member of `@dev-tools`
  (next to its formatter sibling `shfmt`).
- `shellcheck --version` prints `version: 0.11.0` -> farm-versions strategy
  `r"version:\s*([0-9]+\.[0-9]+\.[0-9]+)"`.
- The `.tar.gz` and `.tar.xz` assets carry the same binary; `.tar.xz` is smaller.

Install: `./loadout install shellcheck` (also pulled by `@dev-tools` and the full
`@shared-all` tree).

---

## amux 0.0.19 -- TUI for orchestrating parallel coding agents (Go static prebuilt)

amux is a Go binary (goreleaser); the official `linux_amd64` release tarball is
statically linked (`ldd` says "not a dynamic executable", no glibc syms). So it
is a plain download-and-bzip2 -- no glibc concern, no patchelf, no libs. The
`go1.26` toolchain is available if a source build is ever needed
(`go install github.com/andyrewlee/amux/cmd/amux@vX.Y.Z`), but the prebuilt is
preferred.

```bash
curl -fsSL -o amux.tgz \
  "https://github.com/andyrewlee/amux/releases/download/v0.0.19/amux_0.0.19_linux_amd64.tar.gz"
tar xzf amux.tgz                                  # yields ./amux + LICENSE + README.md
file amux                                         # ELF ... statically linked, stripped
ldd  amux                                         # "not a dynamic executable"
bzip2 -kf amux
cp amux.bz2 payload/el8.x86_64.glibc2p28/bin/amux.bz2
chmod 644 payload/el8.x86_64.glibc2p28/bin/amux.bz2
./build/strip-all-elf-binaries
```

- packages.json `kind: bin`, `tags: [agent,tui,dev]`, member of `@dev-tools`.
  `depends: [tmux]` -- amux drives each agent in its own tmux session (needs
  tmux >= 3.2, which the bundled `tmux` provides).
- `amux --version` prints `amux 0.0.19 (commit: ...)` -> farm-versions strategy
  `r"amux ([0-9]+\.[0-9]+\.[0-9]+)"`.
- Runtime: also shells out to coding-agent CLIs (claude/codex/etc.) -- those are
  not bundled; amux works without them, just with fewer agent backends.

Install: `./loadout install amux` (pulls `tmux`; also in `@dev-tools` and the
full `@shared-all` tree).

---

## yazi 26.5.6 -- terminal file manager (Rust, musl static prebuilt)

yazi is a Rust TUI file manager. The official `x86_64-unknown-linux-musl` zip is
**static-pie** (`ldd` says "statically linked", no glibc syms), so it runs on EL8
with no patchelf/libs. The zip carries TWO binaries -- `yazi` (the TUI) and `ya`
(the CLI companion: plugin/package manager, `ya emit`, `ya pub`) -- bundle both.

```bash
curl -fsSL -o yazi.zip \
  "https://github.com/sxyazi/yazi/releases/download/v26.5.6/yazi-x86_64-unknown-linux-musl.zip"
unzip -q yazi.zip                                 # -> yazi-x86_64-unknown-linux-musl/{yazi,ya,README.md,LICENSE}
D=yazi-x86_64-unknown-linux-musl
file "$D/yazi"; ldd "$D/yazi"                      # static-pie, "statically linked"
for b in yazi ya; do
    bzip2 -kf "$D/$b"
    cp "$D/$b.bz2" "payload/el8.x86_64.glibc2p28/bin/$b.bz2"
    chmod 644 "payload/el8.x86_64.glibc2p28/bin/$b.bz2"
done
./build/strip-all-elf-binaries
```

- packages.json `kind: bin`, `bins: [yazi, ya]`, `tags: [nav,tui,file]`, member of
  `@core-cli`. `recommends: [fd, rg, fzf, zoxide]` -- yazi integrates with them for
  find/search/jump (all already bundled); none are required, previews degrade
  gracefully without optional host tools (file, ffmpegthumbnailer, poppler, etc.).
- `yazi --version` prints `Yazi 26.5.6 (...)` -> farm-versions strategy
  `r"Yazi ([0-9]+\.[0-9]+\.[0-9]+)"` (capital Y).

Install: `./loadout install yazi` (also in `@core-cli` and the full
`@shared-all` tree).

---

## glow 2.1.2 -- terminal markdown renderer (Go static prebuilt)

glow is a Go binary (charmbracelet, goreleaser); the official `Linux_x86_64`
release tarball is statically linked (`ldd` says "not a dynamic executable", no
glibc syms). Plain download-and-bzip2 -- no glibc concern, no patchelf, no libs.

```bash
curl -fsSL -o glow.tgz \
  "https://github.com/charmbracelet/glow/releases/download/v2.1.2/glow_2.1.2_Linux_x86_64.tar.gz"
tar xzf glow.tgz                                  # -> glow_2.1.2_Linux_x86_64/glow + docs
D=glow_2.1.2_Linux_x86_64
file "$D/glow"; ldd "$D/glow"                      # statically linked
bzip2 -kf "$D/glow"
cp "$D/glow.bz2" payload/el8.x86_64.glibc2p28/bin/glow.bz2
chmod 644 payload/el8.x86_64.glibc2p28/bin/glow.bz2
./build/strip-all-elf-binaries
```

- packages.json `kind: bin`, `tags: [markdown,viewer,tui]`, member of `@core-cli`.
- `glow --version` prints `glow version 2.1.2 (...)` -> farm-versions strategy
  `r"glow version ([0-9]+\.[0-9]+\.[0-9]+)"`.

Install: `./loadout install glow` (also in `@core-cli` and the full
`@shared-all` tree).

---

## keyb 0.8.0 -- TUI keybinding/alias cheatsheet (Go static prebuilt)

keyb is a Go binary; the official `linux-amd64` release tarball is statically
linked (`ldd` says "not a dynamic executable", no glibc syms). Plain
download-and-bzip2 -- no glibc concern, no patchelf, no libs.

```bash
curl -fsSL -o keyb.tgz \
  "https://github.com/kencx/keyb/releases/download/v0.8.0/keyb-v0.8.0-linux-amd64.tar.gz"
tar xzf keyb.tgz                                  # -> ./keyb + README/CHANGELOG/LICENSE
file keyb; ldd keyb                                # statically linked
bzip2 -kf keyb
cp keyb.bz2 payload/el8.x86_64.glibc2p28/bin/keyb.bz2
chmod 644 payload/el8.x86_64.glibc2p28/bin/keyb.bz2
./build/strip-all-elf-binaries
```

- packages.json `kind: bin`, `tags: [tui,reference]`, member of `@core-cli`.
- `keyb --version` prints `v0.8.0` -> farm-versions `r"v?([0-9]+\.[0-9]+\.[0-9]+)"`.

Install: `./loadout install keyb`.

---

## gocheat 0.1.1 -- interactive terminal cheatsheet (Go, EL8 SOURCE build)

gocheat is pure Go (no `import "C"`), but the **upstream prebuilt does not run on
EL8**: goreleaser builds the official `linux_amd64` tarball with cgo on a newer
host, so it is dynamically linked and needs `GLIBC_2.34` (EL8 has 2.28):

```text
gocheat: /lib64/libc.so.6: version `GLIBC_2.34' not found (required by gocheat)
```

Rebuild from the stable tag with `CGO_ENABLED=0` -> fully static, no glibc dep.
Use the build script (go1.26 + network for the module proxy, outside the sandbox):

```bash
build/build-gocheat.sh --tag v0.1.1
# CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o gocheat .  (asserts static + no glibc syms)
```

- packages.json `kind: bin`, `tags: [tui,reference]`, member of `@core-cli`.
- **Not in farm-versions:** gocheat has no `--version` flag -- any argument drops
  straight into the TUI and opens `/dev/tty` (`could not open a new TTY`), so a
  version probe would hang. Version is tracked only in packages.json.

Install: `./loadout install gocheat`.

---

## models 0.12.3 -- TUI/CLI to browse AI models + benchmarks (Rust, EL8 SOURCE build)

`models` (crate `modelsdev`, github.com/reyamira/models) is a Rust TUI/CLI for
browsing models.dev data. The ONLY official linux prebuilt is `*-linux-gnu`,
built on a modern host -- it needs **GLIBC_2.39** and aborts on EL8 (glibc 2.28):

```text
models: /lib64/libc.so.6: version `GLIBC_2.29' not found (required by models)
```

Source-build to get a native glibc-2.28 binary. The crate also defines an
internal `transform` bin -- build/ship ONLY `models` via `--bin models`.

```bash
build/build-models.sh --tag v0.12.3
# source /opt/rh/gcc-toolset-14/enable
# git clone --depth 1 --branch v0.12.3 https://github.com/reyamira/models.git
# cargo build --release --bin models      # ~90s; max GLIBC symbol 2.28
# strip; patchelf --set-rpath '$ORIGIN/../lib64:$ORIGIN/../lib'; bzip2
```

- System libs only (glibc + libgcc_s) -> no bundling. RPATH set anyway, harmless.
  The TUI fetches data from models.dev over HTTPS (reqwest/rustls -- no openssl
  NEEDED); needs network for live data, starts fine offline.
- packages.json `kind: bin`, `tags: [tui,reference,agent]`, member of `@core-cli`.
- `models --version` prints `models 0.12.3` -> farm-versions
  `r"models ([0-9]+\.[0-9]+\.[0-9]+)"`.
- NOTE: the command name `models` is generic -- watch for PATH collisions with
  other tools of the same name (this is upstream's binary name).

Install: `./loadout install models`.

## zsh 5.9 -- Z shell (EL8 SOURCE build; sandboxed-build probe traps)

zsh has no EL8-compatible official prebuilt (source tarballs only), so it is
built from the tagged release on the EL8 box:

```bash
build/build-zsh.sh --tag 5.9
```

The tag is mapped to the real ref `zsh-5.9` inside the script (a bare `5.9` is
NOT a ref -- an earlier version checked out `5.9`, silently stayed on a dev
commit, and shipped `5.8.0.1-dev`; the script now refuses any `*-dev` build).

**The non-obvious quirk -- FIVE autoconf run-tests misfire under a sandboxed /
no-controlling-tty build environment.** zsh's configure has `AC_TRY_RUN` probes
that COMPILE AND RUN small programs which fork children and poke signals /
process groups / shared-library loading. When the build runs inside a
restricted environment (sandbox, no tty, ptrace/seccomp) those probes get the
wrong answer:

**Signal probes** (set `BROKEN_*` defines):
```text
BROKEN_KILL_ESRCH       (zsh_cv_sys_killesrch=no)
BROKEN_POSIX_SIGSUSPEND (zsh_cv_sys_sigsuspend=no -- nested under killesrch=no)
BROKEN_TCSETPGRP        (zsh_cv_sys_tcsetpgrp=no)
```
`BROKEN_POSIX_SIGSUSPEND` is the killer: it swaps zsh's race-free
`sigsuspend()` child-wait (`Src/signals.c` `signal_suspend()`) for a `pause()`
fallback with a lost-wakeup race -- SIGCHLD is reaped in the handler, then zsh
calls `pause()` waiting for a SIGCHLD that already fired. Result: **every
command substitution `$(...)` and every job-wait hangs forever** (e.g.
`x=$(echo hi)` never returns; `compinit` appears to "hang" because compdump
runs a `$(typeset +fm '_*')` substitution). `strace` shows the final syscall is
`pause(`, not `sigsuspend(`.

**Dynamic-module probes** (set `dynamic=no`, silently disabling ALL
dynamically-loaded modules):
```text
zsh_cv_func_dlsym_needs_underscore=failed  (dlopen probe fails in sandbox)
zsh_cv_shared_environ=no                   (fork/exec environ probe fails)
```
When `dynamic=no`, every `link=dynamic` module (zsh/regex, zsh/pcre,
zsh/mathfunc, zsh/stat, zsh/mapfile, zsh/zprof, zsh/zpty, zsh/socket,
zsh/tcp, zsh/zftp, zsh/system, zsh/cap, zsh/clone, zsh/files, zsh/watch,
zsh/newuser, zsh/nearcolor, zsh/zselect, zsh/attr, zsh/param/private)
gets `link=no` and is never compiled. The `link=either` modules
(parameter, complist, datetime, langinfo, terminfo, zutil) fall back to
static, which works but bloats the binary and prevents `zmodload -u`.

On real EL8 (glibc 2.28) all five probes have correct answers -- they only
failed because of WHERE we built. The build script pre-seeds all five cache
vars on the `./configure` line (the `${var+:}` guard in configure skips the
run-test when the var is already set), baking in the correct target answer:

```sh
zsh_cv_sys_killesrch=yes \
zsh_cv_sys_sigsuspend=yes \
zsh_cv_sys_tcsetpgrp=yes \
zsh_cv_func_dlsym_needs_underscore=no \
zsh_cv_shared_environ=yes \
./configure ...
```

Verify after a build: `grep BROKEN_ config.h` must show all three `#undef`,
`zsh -fc 'x=$(echo hi); print $x'` must print `hi` (not hang), and
`zsh -c 'zmodload zsh/regex; [[ a =~ ^a ]]'` must succeed. If you ever build
another autoconf tool from source on a sandboxed box and it behaves as if
signals/job-control are broken or dynamic modules are missing, suspect the
same class of run-test misdetection.

Other build details:
- `--enable-pcre` (zsh/pcre module); `libpcre.so.1` is bundled (EL8 BaseOS
  package, not guaranteed on every locked-down target).
- Modules are **dynamic** (`.so` files at `lib/zsh/5.9/zsh/`); they ship in
  `runtime/zsh.tar.bz2` alongside the shell **function library** (compinit,
  add-zsh-hook, the `_*` completions at `share/zsh/5.9/functions/`). Module
  RPATH is `$ORIGIN/../../..` (finds `lib64/` deps from `lib/zsh/5.9/zsh/`).
  The binary RPATH is `$ORIGIN/../lib/zsh:$ORIGIN/../lib64:$ORIGIN/../lib`
  (finds `libzsh-5.9.so` at `lib/zsh/` + bundled lib64 deps).
- `libzsh-5.9.so` (the shared zsh core lib) ships at `lib/zsh/`; RPATH
  `$ORIGIN/../..` (finds `lib64/` deps).
- Links `libncursesw.so.6`, `libcap.so.2` (both bundled / EL8 base), `libpcre.so.1` (bundled).
- Config: `loadout install env-zsh` (depends `env-bash` for the shared layers).
- Relocatable prefix (2026-09-09): the old `/tmp/zsh-install-<ver>` prefix
  shipped dead inside libzsh (default module_path + fpath; MODULE_PATH env
  ignored, verified) so zle never loaded anywhere. The build now uses a
  96-byte placeholder prefix (asserted in-script) rewritten at install time
  by `loadout_main._relocate_zsh_prefix` (ELF in place + NUL pad, text
  rewritten, loud FAIL when the real prefix does not fit or any token
  remains; no-op on token-absent trees). Token literal must match on both
  sides. Stage-verify proves the round trip on a relocated copy (negative
  control on the staged tree first): module_path, zle+pcre load, fpath.

## rust 1.96.0 -- Rust toolchain (repacked rustup stable)

`build-rust.sh` repacks the rustup-installed **stable** toolchain. It is an
arch/source archive, NOT stripped/patchelf'd: `rust.tar.xz` is in
`strip-all-elf-binaries`' `NOSTRIP_ARCHIVE_PREFIXES` (stripping
rustc_driver/LLVM corrupts the compiler).

### Toolchain runtime (`payload/<platform>/runtime/rust.tar.xz`, chunked)
- Source: the rustup-installed **stable** toolchain (`rustup default 1.96.0`).
  rustup pulls the official static.rust-lang.org binaries, so the repacked bytes
  ARE the upstream stable release -- this just trims to the compile subset.
- `build-rust.sh --tag 1.96.0` stages:
  `bin/{rustc,cargo}`, `lib/librustc_driver-*.so`, `lib/libLLVM*` (the real lib is
  `libLLVM.so.22.1-rust-<ver>` with NO trailing `.so` plus a 42-byte ld stub --
  copy every `libLLVM*`, an earlier `libLLVM-*.so` glob missed the real object),
  and the full `lib/rustlib/x86_64-unknown-linux-gnu/` (std rlibs + libstd dylib
  + rust-lld + crt objects). Drops docs/clippy/rustfmt/rust-analyzer/src.
- Relocatable as-is: rustc/cargo already carry RPATH `$ORIGIN/../lib`; rustc
  derives its sysroot from `bin/..`. The script smoke-compiles a binary from the
  staged tree (isolated PATH) before packing. ~554 MB staged -> ~126 MB xz ->
  4 `.part-NNN` chunks (build-rust.sh pre-splits at 40 MiB since NOSTRIP archives
  are not chunked by the strip pass; installer rejoins via `_archive.resolve`).
- Host prerequisite at compile time: a C toolchain (`cc`/`ld`) -- rustc shells
  out to a linker driver for the final link. Loadout can supply that itself from
  2026-11-07: `clang` + `clang-headers` + `lld`/`llvm-ar`, driven with
  `CC=clang AR=llvm-ar RUSTFLAGS="-C linker=clang -C link-arg=-fuse-ld=lld"`
  (see the clang section below; `tests/compile-open-eda-from-source` builds a
  Rust workspace that way with every system compiler poisoned). The AlmaLinux
  test image still installs `gcc glibc-devel` for ITS own builds.
- Package: `rust` (kind runtime, sentinel `bin/cargo`, install_to `~/.local`).
  Install with `./loadout install rust`. There is NO bundled registry: bring your
  own dependency source (network, `cargo vendor`, or a private mirror).

(The offline crate store, `env-cargo`, the shell `cargo()` wrapper and the
`@rust` group were retired 2026-10-08: offline Rust development on farm nodes was
aspirational, and the subsystem cost 364 MB of payload plus a per-tool rebuild/
pin treadmill. The toolchain itself is independent and stays.)

## clang 23.0git + clang-headers -- the bundled C toolchain (LLVM resource dir)

Two packages, one toolchain:

| Package | Kind | Installs |
|---|---|---|
| `clang` | bin | `bin/{clang,clang-23,clang++,lld,ld.lld,clangd,clang-format,clang-tidy,llvm-ar,llvm-nm,llvm-objcopy,llvm-objdump,llvm-readobj,llvm-readelf,llvm-symbolizer,llvm-cov,llvm-profdata,llvm-link,llvm-strip,llvm-ranlib}` + `lib64/{libedit.so.0,libxml2.so.2}` |
| `clang-headers` | runtime | `lib/clang/23/{include,lib}` (builtin C/C++ headers + compiler-rt) |

**Provenance:** LLVM `23.0.0git` (`db7f01dc3b3395aebd0565172107ba8045a0da05`),
the LLVM build on the build box (`~/.local`, the same one portable-python's
PGO/LTO/BOLT toolchain comes from, bind-mounted into the container). The
binaries had no build note here until 2026-11-07 -- bin/*.bz2 provenance was
recovered from `clang --version`, exactly the gap liberty-filter hit.

**`clang-headers` exists because the binary alone is not a C compiler.** clang
resolves its builtin headers (`stddef.h`, `stdarg.h`, `stdint.h`, `limits.h`,
`__clang_cuda_*.h`, ...) from `<prefix>/lib/clang/<major>/include` -- the
directory `clang -print-resource-dir` names -- and `cmake --install` puts that
under the INSTALL prefix, not inside the binary. The first packaging shipped
only `bin/*.bz2` + libs, so an installed clang failed on the first include:

```
$ install -y clang; clang -E -x c /dev/null -v
ignoring nonexistent directory ".../loadout/lib/clang/23/include"   <-- the gap
$ printf '#include <stddef.h>\n' > x.c && clang -c x.c
fatal error: 'stddef.h' file not found
```

Every container build stayed green because the EL8 build box's own gcc install
supplied `/usr/lib/gcc/x86_64-redhat-linux/8/include/stddef.h`. Found
2026-11-07 while proving `open-eda-file-tools` compiles from its bundled source
with Loadout's toolchain ALONE (`zstd-sys` compiles vendored C, so the chain is
cargo -> cc-rs -> clang -> `<stddef.h>`).

**Repackage / refresh** (resource dir is version-scoped, so bump both packages
and `build/gen-clang-headers`' member path together):

```sh
cp -a ~/.local/lib/clang/23 ~/.cache/loadout-build/clang-23-resource
build/build-shell build/gen-clang-headers /cache/clang-23-resource 23
```

The script refuses a resource dir without `include/stddef.h`, bzip2s
`lib/clang/23/{include,lib}` into
`payload/<platform>/runtime/clang-headers.tar.bz2` (306 members, 1 MB), checks
the archive's own sentinel, then re-pins `installed-sizes.json` BEFORE the
content manifest. `clang` hard-depends on `clang-headers`, so
`./loadout install clang` cannot produce a half toolchain.

**Using it as the C toolchain for a Rust build** (no gcc anywhere on PATH --
this is what `tests/compile-open-eda-from-source` pins):

```sh
CC=clang CXX=clang++ AR=llvm-ar RANLIB=llvm-ranlib \
RUSTFLAGS="-C linker=clang -C link-arg=-fuse-ld=lld" \
cargo build --release --locked --offline --workspace --lib
```

`-C linker=clang` is load-bearing: rustc's default linker driver is `cc`, so
without it cargo shells out to a name that belongs to the SYSTEM. glibc's own
headers (`stdlib.h`, `stdio.h`) still come from the OS -- upstream lists them as
a system prerequisite, and no compiler package can supply libc's headers.

## vcd-toggle-profiler 891a391 -- VCD signal toggle profiler (C++17, EL8 SOURCE build)

C++17 reimplementation from `github.com/smprather/vcd-toggle-profiler`. Parses a
VCD waveform, counts per-signal toggles, and writes a self-contained offline
HTML report (uPlot charts inlined). Built and packaged by
`build/build-vcd-toggle-profiler.sh`:

```bash
build/build-vcd-toggle-profiler.sh --rev main
# or from an existing checkout:
build/build-vcd-toggle-profiler.sh --source /tmp/vcd-toggle-profiler
```

**Prerequisites:** `git`, EL8 system `/usr/bin/g++` (8.5), `tar`, `bzip2`. No
gcc-toolset, no CMake, no devel packages -- the source is a single translation
unit plus header-only CLI11.

**Why a plain `g++` build, not upstream CMake Release.** Upstream's CMake Release
profile enables `-march=native -mtune=native`, which bakes in the build box's CPU
features and would SIGILL on older farm CPUs. The script compiles one TU with
EL8 base GCC 8 so the artifact stays portable AND the libstdc++ symbol floor
stays at `GLIBCXX_3.4.21` (GCC 8's max) -- no newer-than-EL8 C++ ABI symbol can
sneak in:

```bash
/usr/bin/g++ -std=c++17 -O2 -DNDEBUG -Wall -Wextra \
    -I"$src/third_party/CLI11/include" \
    "$src/src/main.cpp" \
    -lstdc++fs \
    -o vcd-toggle-profiler.bin
```

`-lstdc++fs` is required: GCC 8 keeps `std::filesystem` in the separate
`libstdc++fs` archive (it folded into `libstdc++` only in GCC 9+).

**Why a runtime archive, not a bare `bin/*.bz2`.** Report generation needs the
uPlot JS/CSS at runtime, so the package ships them alongside the ELF and uses a
wrapper. Archive layout (`runtime/vcd-toggle-profiler.tar.bz2`):

```text
bin/vcd-toggle-profiler                          POSIX-sh wrapper
lib/vcd-toggle-profiler/vcd-toggle-profiler.bin  real C++ ELF
share/vcd-toggle-profiler/uplot/uPlot.iife.js    runtime HTML assets
share/vcd-toggle-profiler/uplot/uPlot.min.css
share/licenses/vcd-toggle-profiler/{LICENSE,LICENSE-uPlot.txt,LICENSE-CLI11.txt}
```

The wrapper derives its prefix from `bin/..`, then injects
`--uplot-js <prefix>/share/.../uPlot.iife.js` and the matching `--uplot-css`
**only if the user did not pass them**, so reports work from any cwd while
explicit overrides still win. ELF is a normal dynamic binary (links host
libstdc++/libc), no RPATH/patchelf needed.

**Packaging:** the build script tars the stage tree, stamps
`packages.json` `vcd-toggle-profiler.version` to `git describe --tags --always
--dirty`, then runs `./build/strip-all-elf-binaries` (rewrites/normalizes the tar.bz2
and records its size+mtime in `.strip-manifest`). Package kind `runtime`,
sentinel `bin/vcd-toggle-profiler`, install_to `~/.local`, `recommends pigz` (so
`.vcd.gz` input uses the fast bundled gzip path). Re-run
`./loadout completion bash > bash/global/completions/loadout.bash` after the
registry change.

**Verify:** `ldd lib/vcd-toggle-profiler/vcd-toggle-profiler.bin` (host libs
only), symbol-version floor `GLIBC <= 2.14` / `GLIBCXX <= 3.4.21`, and a wrapper
run against a sample VCD producing an HTML report.

---

## surfer v0.7.0 -- waveform viewer (Rust egui/glow OpenGL GUI, EL8 SOURCE build)

Surfer (`gitlab.com/surfer-project/surfer`) is a VCD/FST/GHW waveform viewer for
digital hardware debugging, written in Rust on `eframe` with the **glow**
(OpenGL) backend + winit (x11 + wayland). Upstream prebuilts target newer glibc,
so we build the latest stable tag from source on EL8 -> native glibc-2.28
binary. Packaged as a `bin`-package pair like gvim (wrapper + real ELF), `optional`
so it stays out of `@shared` (reached only via `@shared-all` or by name).

```bash
build/build-surfer.sh --tag v0.7.0
./build/strip-all-elf-binaries
./loadout completion bash > envs/bash/global/completions/loadout.bash
```

**Prerequisites / quirks (all handled by the build script):**
- **Toolchain:** repo's bundled rust (`cargo 1.96`); surfer MSRV is 1.92. The
  f128 submodule's `__float128` shim wants a quadmath-capable C compiler, so the
  script enables `gcc-toolset-14`. glibc floor stays 2.28 regardless of gcc.
- **Submodules:** the **v0.7.0 tag** vendors `f128` and `instruction-decoder` as
  git submodules (path deps); `main` later switched them to `git =` deps. Clone
  with `--recurse-submodules` or the workspace fails to resolve `f128`.
- **Cargo-config trap:** a caller's `~/.cargo/config.toml` may replace crates-io
  with a private mirror or a stale `replace-with` target that lacks surfer's
  pins (e.g. `camino 1.2.1`). The script sets a fresh `CARGO_HOME` so the build
  hits real crates.io.
- **Build:** `cargo build --release -p surfer`; release profile is `opt-level=3
  lto=true` with **no** `-march/target-cpu=native`, so the ~47 MB binary is
  farm-portable. Pulls extism/wasmtime + reqwest/rustls (plugin + online
  features) -> ~700 crates; first build is slow, LTO link dominates.

**Packaging:** strip, `patchelf --set-rpath '$ORIGIN/../lib64'` (Mesa vendor libs
sit one level up from `bin/`), then bzip2 both the stripped ELF (`surfer.bin.bz2`)
and the POSIX-sh wrapper (`surfer.bz2`) into `payload/<platform>/bin/`. The
wrapper mirrors wezterm's GL block: derive prefix from `bin/..`, prepend
`<prefix>/lib64` to `LD_LIBRARY_PATH`, set `LIBGL_DRIVERS_PATH=<prefix>/lib64/dri`
and `__EGL_VENDOR_LIBRARY_DIRS=<prefix>/share/glvnd/egl_vendor.d`, then exec
`surfer.bin`. packages.json `kind: bin`, `bins: [surfer, surfer.bin]`,
`optional: true`, `depends: [gui_libs, mesa3d_libs]`, tags `gui/opengl/waveform/eda`.

**Runtime libs:** the ELF itself NEEDs only glibc base + `libgcc_s` -- winit/glow
**dlopen** everything else at runtime (`libGL.so.1`, `libX11`, `libwayland-client`,
`libxkbcommon`, ...). X11/Wayland/xkbcommon come from `gui_libs`; the Mesa vendor
side (software `swrast`/`llvmpipe` for headless farm nodes) from `mesa3d_libs`;
the GLVND dispatcher `libGL.so.1` stays host-provided (never bundled). Install:
`./loadout install surfer` (auto-pulls gui_libs + mesa3d_libs).

**Verify:** `readelf -V surfer.bin` glibc floor `<= 2.28`, `ldd` shows host libs
only, and a real-X/WSLg `surfer --version` + a headed launch on a sample
`.vcd`/`.fst`.

---

## parity-plot 0.7.0 -- offline Plotly parity plots + NiceGUI designer

`parity-plot` is the first-party Python CLI at
`https://github.com/smprather/parity-plot`. The bundled snapshot is upstream
stable tag `v0.7.0`. It is a pure
wheel requiring Python 3.14. NiceGUI is a core upstream dependency now, so
`parity-plot design` is usable after an offline install without a separate extra.

### Licensing note

The v0.7.0 upstream tree currently contains no `LICENSE`/`COPYING` file or
project license metadata. Its owner authorized this first-party bundle; do not
claim a license or redistribute it on another party's behalf until upstream
adds explicit terms.

### Offline HTML behavior

There is no loadout patch anymore. Through v0.6.0 we carried a patch that
changed Plotly's CDN reference into an inlined copy, so generated HTML rendered
air-gapped. v0.7.0 adopted that behavior upstream and added
`[output].plotlyjs` control; standalone documents default to inline Plotly.
Keep the behavioral smoke instead of reintroducing a patch:
`tests/install-parity-plot` asserts generated HTML embeds the Plotly runtime and
carries no CDN reference.

PNG/SVG/PDF are a different boundary: Kaleido needs a compatible local
Chrome/Chromium. Do **not** run `plotly_get_chrome` from the installer or add a
network fallback. The package supports static output when the host already has
a browser; it guarantees only HTML rendering entirely offline.

### Build + bundle

```bash
build/build-parity-plot.sh --tag v0.7.0            # repeat the pinned stable release
build/build-parity-plot.sh --tag vNEXT             # deliberate stable-tag update
./loadout completion bash > envs/bash/global/completions/loadout.bash
./build/gen-content-manifest
./tests/install-parity-plot
```

The builder clones/apply-checks the patch, builds the project wheel with `uv`,
exports upstream runtime dependencies, and first validates the already-vendored
lock closure for an offline rebuild. If a release tag has stale lock metadata,
the builder refreshes it only inside the disposable checkout before exporting
hash-locked requirements. A changed lock falls back to downloading its
hash-locked EL8-compatible CPython 3.14 wheels. It replaces only
old `parity_plot-*.whl` root wheels; dependency wheels are shared with other
tools and are additive. It also stamps the registry's exact source tag and
wheel list. Wheels above 40 MiB are split before commit, though this closure
does not currently need splitting.

Registry shape: non-optional `python-tool`, `uv_tool: parity-plot`,
`depends: [portable-python, uv]`; it participates in
`@shared` and `@python-tools-extra`. `tests/install-parity-plot` does a real
offline temp-tree install, generates a small self-contained HTML report, checks
the designer imports and command, then starts/probes the local designer server.
The last probe explicitly skips only where the test host prohibits loopback
socket binding; it is expected to run on a normal host/container.

## cicwave 0.5.2 -- PyQtGraph waveform viewer (Python uv_tool, loadout PyQt6 fork)

cicwave (`github.com/wulffern/cicwave`) is a pure-Python PyQtGraph waveform
viewer (ngspice `.raw` / Xyce `.prn` / VCD / CSV / parquet ...). Upstream imports
**PySide6**, which has **no wheel that is both EL8 (glibc 2.28) and Python 3.14**:

| PySide6 | python | manylinux | EL8 (glibc 2.28)? |
|---------|--------|-----------|-------------------|
| 6.9.3   | `<3.14`| 2_28      | yes, but not 3.14 |
| 6.10.0+ | 3.14 ok| **2_34**  | **no** (needs glibc 2.34 / RHEL9; `QtCore.abi3.so` floor `GLIBC_2.34`) |

6.10 added 3.14 support *and* bumped the glibc floor in the same release -- a
one-way ratchet, so "wait for PySide6" never helps EL8. **PyQt6** does satisfy
both: `PyQt6 6.9.1` is `cp39-abi3` (runs on 3.14), `PyQt6-Qt6 6.9.2` is
`manylinux_2_28` (`libQt6Core.so` floor **GLIBC_2.28**), `PyQt6-sip 13.11.1` is a
`cp314` wheel on ancient manylinux. So we carry a small fork.

### The PyQt6 port patch (`build/cicwave/0001-port-pyside6-to-pyqt6.patch`)

Touches only `wave_pg.py` + `pyproject.toml` (56 +/- lines). Upstream is shiboken
(PySide6), which tolerates unscoped enums; PyQt6 is sip, which **removed** them.
The patch is fully reproducible:

1. **Imports:** `from PySide6.* -> from PyQt6.*`, `from PySide6 import QtCore ->
   from PyQt6 import QtCore`.
2. **Signal:** `from PyQt6.QtCore import Qt, pyqtSignal as Signal, ...` (alias
   keeps the 7 `xxx = Signal(...)` class-attr definitions untouched).
3. **Strict enums (25 distinct tokens, ~58 sites):** scope every one, e.g.
   `Qt.AlignCenter -> Qt.AlignmentFlag.AlignCenter`,
   `Qt.UserRole -> Qt.ItemDataRole.UserRole`,
   `QHeaderView.Stretch -> QHeaderView.ResizeMode.Stretch`,
   `QEvent.Drop -> QEvent.Type.Drop`,
   `QFontDatabase.FixedFont -> QFontDatabase.SystemFont.FixedFont`,
   `QPalette.Text -> QPalette.ColorRole.Text`, `QDialog.Accepted ->
   QDialog.DialogCode.Accepted`, ...
4. **Two dynamic enum lookups** sed cannot see statically:
   `getattr(QPalette, role_name) -> getattr(QPalette.ColorRole, role_name)` (theme
   palette) and `_Qt.ApplicationShortcut -> _Qt.ShortcutContext.ApplicationShortcut`.
5. **pyproject dependency** `PySide6 -> PyQt6` (else the built wheel still
   declares PySide6 and `uv tool install` cannot resolve offline).

### Build + bundle

```bash
build/build-cicwave.sh --tag 0.5.2
./loadout completion bash > envs/bash/global/completions/loadout.bash
```

The script clones the **stable tag**, applies the patch, `uv build`s the wheel
into `wheels/`, downloads the PyQt6 + matplotlib dependency closure as EL8/cp314
wheels, and `split`s any wheel over 40 MiB into `.whl.part-NNN`
(`pyqt6_qt6` is ~79 MB -> 2 parts; the installer's `_prepare_wheels_dir` rejoins
them before `uv tool install`, same as the polars/pyarrow wheels).
numpy/pandas/click/pyyaml/packaging/python_dateutil/six are **reused** from the
existing bundle, not re-fetched. packages.json: `kind: python-tool`,
`uv_tool: cicwave`, `optional: true`, `depends: [portable-python, uv]`.

### Verify (headless)

The GUI can't open in CI, but `QT_QPA_PLATFORM=offscreen` constructs real Qt
widgets, so the enum/API port is exercised by rendering to a file (Qt offscreen
has no GL, so force the raster path with `CICSIM_USE_OPENGL=0`):

```bash
./loadout install cicwave --dest-dir /tmp/t --no-backup   # offline, rejoins + uv tool install
QT_QPA_PLATFORM=offscreen /tmp/t/bin/cicwave --help
# construct window + plot waves + matplotlib export (exercises pen-style/palette enums):
QT_QPA_PLATFORM=offscreen CICSIM_USE_OPENGL=0 <tool-venv>/bin/python -c \
  "from cicwave.wave_pg import CmdWavePg; c=CmdWavePg('time'); c.openFile('s.csv'); \
   c.win._plot_all_visible_waves(); c.exportAndExit('out.png')"
```

Interactive-only paths (drag/drop `QEvent.Type.*`, context menus, keyboard
modifiers) are statically scoped but not headlessly exercised -- smoke them on a
real X/WSLg display after a version bump. **Updating:** re-run
`build-cicwave.sh --tag <new>`; if upstream restructures `wave_pg.py` the patch
may need refreshing (`git apply --reject`, fix `.rej`, regenerate). When PySide6
ships a manylinux_2_28 + python>=3.14 wheel (unlikely; the floor only rises), the
fork could be dropped for a stock PySide6 uv_tool.

## openssh 10.4p1 -- OpenSSH signer tools + ssh10 client (EL8 SOURCE build; enables `git tag -s`)

**Why it exists:** git SSH commit/tag signing shells out to `ssh-keygen -Y sign`,
added in OpenSSH **8.2**. Stock EL8 ships **8.0p1**, whose `ssh-keygen` has no
`-Y` subcommand, so `git tag -s` dies with `unknown option -- Y` and a usage
dump. Bundling modern signer tools gives every node a working `ssh-keygen`.
The package also exposes an explicit `ssh10` client for hosts like GitHub, but
normal `ssh` stays the system `/usr/bin/ssh`. This is the tool that makes
`./build/release` produce a signed tag on EL8 -- see docs/SECURITY.md section 6.

```bash
build/build-openssh.sh --tag V_10_4_P1
```

Tag form is the openssh-portable git tag `V_<maj>_<min>_P<n>`; the script maps
it to the release string `10.4p1` for the registry version and a banner check
(refuses anything whose built `ssh -V` is not `OpenSSH_10.4p1`, and refuses a
`ssh-keygen` with no `-Y`).

**Prereqs (EL8):** `gcc make autoconf automake openssl-devel zlib-devel`
(gcc-toolset-14 optional). The GitHub source tree has no generated `./configure`
(unlike the openbsd.org tarball), so the script runs `autoreconf` first.

**Build shape:**
- Client-only: `make ssh ssh-keygen ssh-add ssh-agent ssh-keyscan` --
  **sshd, scp, and sftp are deliberately not built or shipped.**
- The built `ssh` is packaged as `ssh10.bin`; `ssh10` is a shell wrapper that
  passes `-F ~/.ssh/config` when present, otherwise `-F /dev/null`. A caller's
  explicit `-F` is honored unchanged.
- No bare `ssh` is shipped. Mainline OpenSSH does not understand Red Hat's
  `GSSAPIKexAlgorithms` crypto-policy directive, so a PATH-visible loadout
  `ssh` breaks RHEL hosts that stock `/usr/bin/ssh` handles correctly.
- `--with-ssl-dir=/usr` links the system OpenSSL. No RPATH gymnastics are
  needed: the binaries NEED only glibc 2.28, `libcrypto.so.1.1` (openssl-libs),
  and `libz.so.1` -- all present on every EL8 host and **never bundled** (per
  the glibc/openssl never-bundle policy). So `openssh` declares **no depends**.
- Each binary goes through `loadout_package_bin` (strip -> patchelf RPATH
  `$ORIGIN/../lib64:$ORIGIN/../lib` -> bzip2 -> `payload/<platform>/bin/`).

**Non-obvious quirks:**
- `build-box masking`: the maintainer's own signer came from this same build.
  The dev box only had a working `ssh-keygen -Y sign` after this package existed;
  before it, `./build/release` could not sign on EL8 at all. If you ever build on a
  truly stock EL8 with only 8.0p1, `git tag -s` fails until `<prefix>/bin/ssh-keygen`
  (this package) is on PATH ahead of `/usr/bin`.
- **Passphrase-protected keys**: `ssh-keygen -Y sign` needs the private key
  unlocked. On a headless box with no `$DISPLAY`, it tries `gnome-ssh-askpass`
  and fails. Load the key into an `ssh-agent` first (`ssh-add`), then signing
  is non-interactive.
- **`optional: true`**: the signer is opt-in, but even `@shared-all` is safe:
  the package owns `ssh10`, `ssh10.bin`, `ssh-keygen`, `ssh-add`, `ssh-agent`,
  and `ssh-keyscan`, not bare `ssh`/`scp`/`sftp`. Reinstall removes old
  loadout-owned bare clients by hash so system SSH wins again.

**Updating:** re-run `build-openssh.sh --tag V_<new>`; the version stamp and
banner check derive from the tag. Then `./build/strip-all-elf-binaries` (the script
already calls it) and regenerate the bash completion.

## st 0.9.3 -- suckless terminal (EL8 SOURCE build; undercurl + runtime-config patch)

One source checkout produces the ELF (`st.bin`), the wrapper (`st`), the reload
helper (`st-reload`), and the `st.tar.bz2` terminfo runtime archive. Build with:

```bash
build/build-st.sh --tag 0.9.3
```

**Prerequisites (EL8):**
```bash
sudo dnf install -y gcc make pkg-config patch curl bzip2 ncurses-devel \
                   libX11-devel libXft-devel fontconfig-devel freetype-devel
. /opt/rh/gcc-toolset-14/enable
# patchelf at ~/.local/bin/patchelf (bundled in this repo)
```

Runtime deps are bundled: `libX11`, `libXft`, `libfontconfig`, `libfreetype`,
`libxcb`, `libpng16`, `libICE`, `libSM` (all via the `gui_libs` package, which
`st` depends on). System deps on EL8: `libm`, `librt`, `libutil`, `libc` only.
Never bundle glibc components.

**Upstream:** `https://dl.suckless.org/st/` (tarball) and
`https://st.suckless.org/patches/undercurl/` (undercurl patch). Stable tags
only -- never build from HEAD.

**Patch order on a fresh tree (both applied by `build-st.sh`, in this order):**

1. **Upstream undercurl patch** (`st-undercurl-0.9-20240103.diff`) plus three
   fixups `build-st.sh` performs by hand because the undercurl patch does not
   apply cleanly against st 0.9.3:
   - **fixup 1** (st.c): insert the `readcolonargs()` call after `p = np` in
     `csiparse`. st 0.9.3 added its own colon-subparam SGR handling and the
     patch hunk rejects here.
   - **fixup 2** (st.c): delete st 0.9.3's no-op `case 58:` stub so the patch's
     ucolor-applying SGR 58 case wins.
   - **fixup 3** (st.info): add `Smulx` and `Setulc` terminfo caps to the
     `st-256color` entry so nvim and other apps emit SGR 4:3 / 58:2:r:g:b
     undercurls instead of falling back to plain underline.
   - `UNDERCURL_STYLE` is forced to `UNDERCURL_CURLY` (the classic smooth-wave
     look); available alternatives in the patch are `SPIKY`, `CAPPED`.
   - A fourth, unrelated fixup silences `erresc: unknown csi / set/reset mode`
     stderr spam from modern apps probing features st does not have (mode 2026
     synchronized output, DECLRMM mode 69, etc.).

2. **`build/st/0001-runtime-xresources-config.patch`** -- the loadout
   runtime-config patch. Derived from the upstream `xresources` and
   `xresources-with-reload` patches (MIT-licensed like st), with two loadout
   deltas:
   - `config_init(Display *)` builds one `XrmDatabase` seeded from
     `RESOURCE_MANAGER`, then `XrmCombineFileDatabase()` over each
     colon-separated path in `$ST_XRESOURCES` in order (later file wins;
     missing/unreadable files skipped with `access(path, R_OK)`). Unset
     resources keep their compiled `config.h` defaults, so st with no config
     files behaves exactly as an unpatched build. This keeps per-user config
     in a plain file and works over X-forwarding with no `xrdb`.
   - `Ctrl+Shift+R` calls the same `xreload()` path as `SIGUSR1`.

   The patch must apply cleanly with `patch -p1 --forward`; `build-st.sh` fails
   loudly and points here on reject. If you bump the st tag, re-derive the
   patch against the new tree (re-apply the two upstream diffs, resolve rejects
   by hand, `git diff --cached > build/st/0001-runtime-xresources-config.patch`,
   re-add the provenance header) and re-verify the three undercurl fixups still
   apply -- see *On a tag bump* below.

**The stale `config.h` trap.** st's Makefile only copies `config.def.h` ->
`config.h` when `config.h` is **absent**, and `make clean` does **not** remove
it. A `config.h` left over from an earlier build silently drops every
`config.def.h` change (the reload shortcut, the writable `colorname[]`,
`UNDERCURL_STYLE`) and produces a plausible-looking binary that ignores its own
config. `build-st.sh` does `rm -f config.h` before building -- never remove
that line.

**Packaging (wrapper split, gvim/ngspice style):**

```
bin/st        POSIX-sh wrapper (build/st/st)        -- names the ST_XRESOURCES chain, execs bin/st.bin
bin/st.bin    the real ELF
bin/st-reload POSIX-sh helper (build/st/st-reload)  -- SIGUSR1 to running st
```

The wrapper resolves its install prefix from `$0` and builds `ST_XRESOURCES`
as the six-layer chain under `${XDG_CONFIG_HOME:-$HOME/.config}/st`
(global -> corp -> site -> team -> project -> user). A caller-set
`ST_XRESOURCES` wins untouched. It reads no shell-startup state on purpose so
`st` from a `.desktop` file, dmenu, or `ssh host st` resolves the same config
as an interactive shell.

ELF packaging order is the project-mandated **strip -> patchelf -> bzip2**
(stripping after patchelf corrupts `.dynstr` placement):

```bash
WORK="/tmp/st_work_${tag}"
cp st "$WORK"
strip "$WORK"
~/.local/bin/patchelf --set-rpath '$ORIGIN/../lib64:$ORIGIN/../lib' "$WORK"
bzip2 -kf "$WORK"
cp "${WORK}.bz2" payload/el8.x86_64.glibc2p28/bin/st.bin.bz2

# Plain POSIX-sh scripts -- no strip, no patchelf, just bzip2.
for helper in st st-reload; do
    bzip2 -kfc build/st/$helper > payload/el8.x86_64.glibc2p28/bin/${helper}.bz2
done
```

RPATH is `$ORIGIN/../lib64:$ORIGIN/../lib` so `st.bin` finds the bundled
`gui_libs` shared libs at runtime. `bin/st` and `bin/st-reload` are not ELF --
`.strip-manifest` records them as non-ELF skips.

**Terminfo archive layout.** `build-st.sh` compiles `st.info` with `tic -x`
and packs the entries under `./share/terminfo/s/`:

```bash
tic -x -o "$TI_DIR" st.info
mkdir -p "$STAGING/share/terminfo/s"
cp "$TI_DIR"/s/st* "$STAGING/share/terminfo/s/"
( cd "$STAGING" && tar -cjf "$RUNTIME_DIR/st.tar.bz2" ./share )
```

This path is load-bearing on three counts: the registry sentinel is
`share/terminfo/s/st-256color`, `install_to` is `~/.local` (HOME mode lands at
`~/.local/share/terminfo/s/`; prefix mode at `<prefix>/share/terminfo/s/`), and `envs/bash/global/bashrc` prepends
`$HOME/.local/share/terminfo` to `TERMINFO_DIRS`. An earlier version of this
script staged `./.terminfo/s/` and tarred `./.terminfo`, which disagreed with
both the shipped archive and the sentinel -- the next tag bump would have
installed to `~/.local/.terminfo` and failed its own sentinel check. Do not
revert to `.terminfo`.

`build-st.sh` then runs `./build/strip-all-elf-binaries`, regenerates
`.content-manifest`, and bumps the `st` version in `packages.json`.

**Registry (`payload/packages.json`):**
```json
"st": {
  "kind": "bin",
  "bins": ["st", "st.bin", "st-reload"],
  "depends": ["gui_libs"],
  "version": "0.9.3",
  "archive": "payload/PLATFORM/runtime/st.tar.bz2",
  "sentinel": "share/terminfo/s/st-256color",
  "install_to": "~/.local",
  ...
}
"env-st": {
  "kind": "env",
  "source": "envs/st/",
  "install_to": "~/.config/st",
  ...
}
```

`st` and `env-st` are deliberately decoupled (no cross-dep): `./loadout install st`
gives you the terminal and terminfo; `./loadout install env-st` gives you the
config layer files. Install both for the runtime-config feature.

**Verify after a rebuild:**
```bash
build/verify-binaries st
DEST=$(mktemp -d /tmp/st-dest.XXXXXX)
./loadout install st env-st --dest-dir "$DEST" --no-backup
file "$DEST/bin/st" "$DEST/bin/st.bin"   # POSIX script + ELF
"$DEST/bin/st" -v                              # st 0.9.3
tar -tjf payload/el8.x86_64.glibc2p28/runtime/st.tar.bz2 | head -1   # ./share/...
tests/run-all                                         # st-wrapper, install-env-st, st font list in sync
```

`st` is a GUI app, so `tests/prebuilt-binaries` is an explicit host-contract
skip; the container gate proves the install behavior (wrapper chain, `env-st`
seeding, font-list sync, registry integrity) on stock EL8, not the X render
path. After a build, do the manual X smoke the container cannot:
`./loadout install st env-st`, launch `st`, edit `~/.config/st/user/st.xresources`,
run `st-reload`, and confirm the running window changes.

**On a tag bump:**

1. Re-derive the runtime-config patch against the new tree: download the two
   upstream `xresources` diffs from `https://st.suckless.org/patches/xresources/`
   (upstream renames these per release -- read the page, do not hardcode a
   filename), apply both, resolve the rejects by hand, `git diff --cached >
   build/st/0001-runtime-xresources-config.patch`, and re-prepend the
   provenance header.
2. Re-verify the three undercurl fixups (readcolonargs insertion, SGR 58 stub
   removal, `Smulx`/`Setulc` st.info caps) still apply cleanly -- st 0.9.3's
   SGR handling is what made them necessary and a future tag could shift the
   surrounding lines again.
 3. Rebuild through `build/build-st.sh --tag <new>`; confirm the
   `./share/terminfo/s/` archive layout and the sentinel; run the suite.

## git (shanghai, PRIVATE prefix -- never on PATH)

Shanghai bundle of the EL8 system git, installed to a **private prefix**
(`lib/loadout-git/`) and deliberately never linked into `bin/`. The only
consumer is nvim/lazy; the user's shell never sees it. This is the same
isolation discipline the **openssh** package uses (it ships `ssh10` and
never a bare `ssh`, so `/usr/bin/ssh` keeps winning -- see the openssh
entry above). A loadout `git` on the user's PATH would shadow the
corp-provided git and silently break its subcommands, credential helpers,
and git-lfs, which all resolve against the corp git's exec-path and config.

**Source:** the EL8 system RPM (`git-2.43.7-1.el8_10` / `git-core`) on the
build box itself -- this box IS the EL8 build machine, same shanghai
technique as meld / mate-terminal / firefox. Deps are all EL8 BaseOS
(`libpcre2-8`, `libz`, `libcrypto`/openssl 1.1, glibc) -- nothing is
bundled, per AGENTS.md's never-bundle list. No patchelf/RPATH needed.

**Package:** `git-nvim`, `kind: runtime`, `optional: true`. Reachable via
`@shared-all` or by name; deliberately NOT in `@shared`. Archive:
`payload/el8.x86_64.glibc2p28/runtime/git.tar.bz2` (registry sets
`archive_name = "git.tar.bz2"` because the installer would otherwise
derive `<pkg>.tar.bz2` from the package name). Installs to
`lib/loadout-git/{bin,libexec,share}` under `~/.local` (or the shared tree).
**Nothing is linked into `bin/`.**

**Only consumer:** nvim. `envs/nvim/lua/global/paths.lua` `ensure_git()`
prepends `lib/loadout-git/bin` to *nvim's* `vim.env.PATH`, and only when
the system has no git at all (the user's shell is untouched).

```bash
build/build-git.sh              # bundle the system git
build/build-git.sh --check      # report what would be bundled
```

### Why a wrapper (`bin/git`)

RHEL/AlmaLinux git is built **without `RUNTIME_PREFIX`**, so the binary
hard-codes `/usr/libexec/git-core` as its exec-path. Relocated, it cannot
find its own helpers (`git-remote-https`, `git-fetch-pack`, ...) and even
`git clone` fails. `bin/git` is a POSIX-sh wrapper that derives its prefix
from its own path and exports `GIT_EXEC_PATH` (and `GIT_TEMPLATE_DIR` when
the templates are present) before exec'ing `bin/git.bin`. Explicit user
values for those env vars always win.

### The subtle one -- libexec symlinks and argv[0]

The `git-core` tree has 164 entries; **137 are symlinks to `../../bin/git`**.
In this layout that symlink target is the **wrapper**, and routing the
libexec helpers through it destroys `argv[0]` -- which is exactly how git
dispatches `git-upload-pack`, `git-receive-pack`, etc. (every helper would
run as plain `git` and `git clone` would fail). The build script repoints
those symlinks at the real ELF (`../../bin/git.bin`); invoking a symlink
preserves `argv[0]` = the link name, which is the whole dispatch mechanism.
Without this, `git clone` fails with
`git-upload-pack: ... libexec/bin/git.bin: No such file or directory`.

`cp -a` preserves the hardlinks inside `git-core` (164 entries share a few
inodes; a naive copy would balloon 14 MB into ~500 MB). `scalar` and
`git-shell` are copied because two libexec symlinks point at them.

### Bundle layout

```
./lib/loadout-git/bin/git          POSIX-sh wrapper (derives prefix, exports GIT_EXEC_PATH/GIT_TEMPLATE_DIR)
./lib/loadout-git/bin/git.bin      the real ELF (cp -a of /usr/bin/git)
./lib/loadout-git/bin/scalar       cp -a of /usr/bin/scalar (libexec symlink target)
./lib/loadout-git/bin/git-shell    cp -a of /usr/bin/git-shell (libexec symlink target)
./lib/loadout-git/libexec/git-core full /usr/libexec/git-core tree (hardlinks preserved; symlinks repointed at ../../bin/git.bin)
./lib/loadout-git/share/git-core/templates  cp -a of /usr/share/git-core/templates (only if present)
```

### Verify (these actually prove it works)

```bash
./loadout install git-nvim --dest-dir D
D/lib/loadout-git/bin/git --version
D/lib/loadout-git/bin/git clone <a local bare repo>   # proves libexec + argv[0] dispatch
test ! -e D/bin/git                                   # proves corp git is safe (never linked)
```

## espresso 1.1.1 -- Berkeley two-level logic minimizer (EDA)

Reduces a boolean function (PLA truth table / cover) to a minimal sum-of-products.
The classic UC Berkeley espresso, via the modernized buildable re-host
`classabbyamp/espresso-logic` (MIT + original Berkeley license; repo archived
read-only since 2021, so tags are stable).

**Tag: `v1.1.1`.** Do NOT use `2.0.0` -- despite the higher number it is a broken
mid-history "node project" experiment whose `make` fails at a prepare step; the repo
was "converted back to a plain CLI executable" in commits *after* it. `v1.1.1` is the
last good CLI tag and builds clean on modern gcc with no patches.

**Prerequisites:** `git`, `make`, `cc`, `strip`, `bzip2`. No dev packages -- pure C.

**Build:** `build/build-espresso.sh --tag v1.1.1`. It clones, `make`s
(`espresso-src/`, the Makefile uses plain `cc`), smoke-tests the fresh binary
(3-input majority must minimize to 3 product terms), then strips + bzip2s to
`bin/espresso.bz2`.

**Deps:** links `libc.so.6` ONLY, glibc floor `GLIBC_2.7` (far under EL8's 2.28).
Nothing to bundle, no patchelf, no RPATH -- the simplest possible packaging.

**Registry:** `espresso` (`kind: bin`), member of `@scientific` (so it rides in
`@shared-all`), tags `eda`/`logic`/`minimizer`. Functional smoke in
`tests/prebuilt-binaries` asserts `.p 3` from the majority PLA -- a mis-built binary
could still run and mis-reduce, so `--version` is not enough.

**Verify after building:** `./build/strip-all-elf-binaries && build/gen-content-manifest &&
./loadout completion bash > envs/bash/global/completions/loadout.bash`, then
`./loadout install espresso --dest-dir <d>` and feed it a PLA.

## gtkwave 3.3.116 -- VCD/FST/LXT2/VZT waveform viewer + converters (EL8 SOURCE build, GTK3)

The incumbent open-source waveform viewer. Bundled *alongside* `surfer` (modern
Rust/egui) rather than instead of it, because industrial flows invoke `gtkwave` by
name from Makefiles and regression wrappers, and because the converter suite
(`fst2vcd`, `vcd2fst`, `vcd2vzt`, `vzt2vcd`, `vcd2lxt`, `lxt2vcd`, `fstminer`,
`vztminer`, `lxt2miner`, `evcd2vcd`, `xml2stems`) is used **headless in batch** with
no relation to the GUI.

**WHICH TREE -- this repo has two.** `gtkwave3/` is the GTK2 build; `gtkwave3-gtk3/`
is the GTK3 build and is the one we build, against the GTK3 3.22 stack already in
`gui_libs`. The repo's `master` branch is the **GTK4 rewrite** (gtkwave 4.x): it has
**no stable tag** (only a `nightly` tag and an `lts` branch), and GTK4 is not
bundled, so it is out of scope under the stable-release policy. Do not "upgrade" to
it by moving to `master`.

**Tag: `v3.3.116`** (highest 3.3.x tag). Tag form is enforced -- the script rejects
anything but `v3.3.*` with the GTK4 explanation, so nobody re-derives this.

**Prerequisites:**
```
dnf install gtk3-devel glib2-devel bzip2-devel xz-devel zlib-devel gperf flex bison make gcc
```
`gperf` is a **hard configure error** even though `configure.ac` comments that it is
"only needed if the user updates the gperf data". Install it or configure dies.

**Build:** `build/build-gtkwave.sh --tag v3.3.116`. Real flags:
```
./configure --prefix=/tmp/gtkwave-install-3.3.116 \
    --enable-gtk3 --disable-tcl --disable-mime-update --disable-schemas-compile \
    CFLAGS="-O2 -pipe"
```
- `--disable-mime-update` / `--disable-schemas-compile` stop `make install` from
  touching system-wide `/usr/share/mime` and the GSettings schema cache.
- **Neither `--with-gsettings` nor `--with-gconf`.** Both default off, and that is
  what we want: preferences then live in `~/.gtkwaverc`, needing neither a compiled
  schema nor a settings daemon. Turning on gsettings would drag in the
  `glib-compile-schemas` + `GSETTINGS_BACKEND=keyfile` dance that mate-terminal needs.
- Install prefix is **version-scoped** (`/tmp/gtkwave-install-<VERSION>`) so
  successive builds cannot contaminate each other, as with octave.

**GUI launchers (env-only, no prefix).** The 3 interactive frontends
(gtkwave/twinwave/rtlbrowse) ship as sh launchers over sibling .bin ELFs;
nothing embeds the configure prefix (the prefix-grep guard still enforces
this). The launchers exist for newer-host env adaptation, not relocation:
EL8-era gdk-3 aborts on Wayland sessions of newer GNOME (xsettings
`antialiasing' key gone), so a Wayland+XWayland session forces
`GDK_BACKEND=x11` plus GIO module suppression, composed from the shared
`build/gui-wrapper-env.sh` + `build/gtk3-launcher-env.sh` blocks (same
composition now also covers gvim and mate-terminal). EL8/X11 takes neither
branch. The 13 converters stay bare ELFs.

**Binary set is pinned, not globbed.** `EXPECTED_BINS` lists all 16; the script fails
if upstream drops one *or* installs one not on the list, so a tool-set change is a
build failure rather than a silent payload diff. Keep it in sync with the `bins`
array in `packages.json`.

**KNOWN LIMITATION -- Tcl scripting is off (`--disable-tcl`).** GTKWave's Tcl layer
(`gtkwave -S script.tcl`, the `gtkwave::` command set) links system Tcl 8.6 and then
needs a Tcl script library (`init.tcl`) at run time. The loadout already owns
`<prefix>/lib/tcl8.6` for portable-python at a *different* Tcl patchlevel, and Tcl's
`init.tcl` does `package require -exact`, so a second tcl8.6 script library in that
tree breaks one side or the other -- the exact hazard documented for `expect` above.
Enabling it later means giving GTKWave a private script-library prefix the way
`build/build-expect.sh` does. Failure mode without it is **loud**: `gtkwave -S` exits
with an unrecognized-option error; it does not silently ignore the script.

**Deps:** GTK3/cairo/pango/glib/X11/Wayland from `gui_libs`; `libbz2.so.1`,
`libz.so.1`, `libpcre.so.1` already in payload `lib64/`. The only new system
assumption is **`liblzma.so.5`** (gtkwave's own `-llzma` for VZT), deliberately NOT
bundled: `rpm`'s own `librpmio` links it, so it is on every EL8 node including a
minimal install -- same class as `libsqlite3` / `libgnutls`. Everything else in the
`ldd` closure (systemd, selinux, gnutls, blkid, mount, lz4, gcrypt, ...) arrives
transitively via the glib/gio `gui_libs` already ships, so gtkwave adds nothing else.
Max glibc symbol is `GLIBC_2.14`. The script's closure check walks **every** binary
and not just `gtkwave` -- walking only one binary is how `libfontenc.so.1` shipped
missing for Xephyr.

**Runtime archive** (`runtime/gtkwave.tar.bz2`, ~370 KB): `share/gtkwave-gtk3`
(examples), `share/man` (16 man1 + `gtkwaverc.5`), plus `share/mime`, `share/icons`,
`share/applications` for desktop/MIME registration. The **1.7 MB `gtkwave.odt` user
manual is deleted before tarring**, matching octave's excluded doc tree; the man
pages are the offline reference actually usable from a terminal. man-db finds them
with no `MANPATH` change because `<prefix>/bin` on `PATH` maps to
`<prefix>/share/man`. `remove_before_extract` lists only `share/gtkwave-gtk3` --
`share/man`, `share/mime`, `share/icons`, `share/applications` are shared namespaces
and must not be deleted.

**Registry:** `gtkwave` (`kind: bin`, 16 `bins` + `archive`), `depends: [gui_libs]`,
sentinel `share/gtkwave-gtk3/examples/des.fst`, member of the new **`@eda`** group
which rides in `@shared-all`. No `mesa3d_libs`: GTK3 renders through
cairo/X11 here, same as meld and mate-terminal. Total payload cost ~1.4 MB.

**Smoke: `--version` alone is NOT enough, and the generic probe is actively
misleading here.** `gtkwave --version` does exit 0 headless, but `rtlbrowse`,
`shmidcat` and `twinwave` have no version flag and exit **255** printing
`Could not open '--version'` -- 255 is not in `FATAL_EXIT_CODES`, so
`tests/prebuilt-binaries` scores them green off an error message and a totally
broken FST reader would pass. `smoke_runtime_layout` therefore round-trips the
shipped example: `fst2vcd des.fst` (must produce >1000 lines containing
`$enddefinitions`) -> `vcd2fst` -> `fst2vcd` again. The build script runs the same
round-trip against the staged tree before packaging.

**Verify after building:** `./build/strip-all-elf-binaries && build/gen-content-manifest &&
./loadout completion bash > envs/bash/global/completions/loadout.bash`, then
`./loadout install gtkwave --dest-dir <d>` and, with `<d>/bin` on `PATH`:
`gtkwave --version`, the FST round-trip, `twinwave` (must print usage, proving it
finds gtkwave on `PATH`), `man -w gtkwave`, and -- on a box with a display --
`gtkwave <d>/share/gtkwave-gtk3/examples/des.fst`, which must report
`FSTLOAD | Built 1287 signals and 145 aliases.` and open a window.

## klayout 0.30.10 -- GDSII/OASIS mask layout viewer + editor (EL8 SOURCE build, Qt5)

The standard open-source mask-layout tool: GDS2, OASIS, DXF, CIF, MAG, LEF/DEF; a
scriptable DRC and LVS engine; a Ruby and Python API; and the `strm*` batch
converters. **This is what the `ruby` package was originally added for** -- the ruby
note above calls it "the interpreter KLayout embeds for DRC/LVS scripting" -- but
KLayout itself had never been built. That intent lived only in a build note, never in
`docs/HANDOFF.md` and never in the registry.

**Tag: `v0.30.10`.**

**Prerequisites:**
```
dnf install qt5-qtbase-devel qt5-qtsvg-devel qt5-qtxmlpatterns-devel \
            gcc-c++ make curl cpio rpm-build
./loadout install portable-python     # headers + libpython3.15.so
```
`qt5-qtxmlpatterns-devel` is the easy miss: without it qmake stops with
`Project ERROR: Unknown module(s) in QT: xmlpatterns` after reading ~40 .pro files.

**Build:** `build/build-klayout.sh --tag v0.30.10` (~25 min). Real invocation:
```
./build.sh -qmake /usr/bin/qmake-qt5 -prefix /tmp/klayout-install-0.30.10 -release \
   -rbinc <rbtree>/usr/include -rbinc2 <rbtree>/usr/include \
   -rblib <rbtree>/usr/lib64/libruby.so.3.3.10 -rbvers 30310 \
   -python <prefix>/bin/python3.15 -pyinc <prefix>/include/python3.15 \
   -pylib ~/.local/lib/libpython3.15.so \
   -without-qt-uitools -without-qt-designer -without-qt-multimedia -without-qt-sql \
   -nolibgit2 -jN
```

### The five things that are not obvious

**1. Ruby headers WITHOUT switching the build box's dnf module stream.** EL8's default
ruby stream is 2.5 and the loadout ships 3.3, so
`dnf module reset ruby && dnf module enable ruby:3.3 && dnf install ruby-devel` would
**replace the system interpreter as a side effect**. Instead the script fetches
`ruby-devel`, `ruby-libs`, `ruby` and `rubygems` from the ruby:3.3 stream **by direct
URL** into a temp tree -- the technique `build/build-ruby.sh` already uses -- and
logs each fetch to `assurance/downloads.log`. Nothing on the build machine changes.
All four are needed: devel for headers, libs for the link + stdlib, `ruby` because the
script derives the ABI version code from the real interpreter rather than hardcoding
`30310`, and `rubygems` because ruby's `gem_prelude` requires it at startup.
Probing that interpreter needs **`--disable-gems`**, or it loads the SYSTEM
`/usr/share/rubygems` (2.5's) and dies with
``undefined method `=~' for an instance of Integer``.

**2. `LD_LIBRARY_PATH` is load-bearing at BUILD time.** libpython lives in
`~/.local/lib`, which is not on `ld`'s search path. `libklayout_pya.so` links fine
(shared objects tolerate undefined symbols) but when the `strm*` "buddy" executables
link `-lklayout_pya`, `ld` must resolve its `DT_NEEDED libpython3.15.so.1.0`
transitively, cannot find it, and the build dies with ~200
``undefined reference to `PyList_GetItem'`` **after twenty minutes of compiling**.
Exporting `LD_LIBRARY_PATH=~/.local/lib` fixes it. This is purely a link-time path;
the baked RPATHs are what resolve libpython at run time.

**3. `KLAYOUT_PYTHONHOME`, never `PYTHONHOME`.** `src/pya/pya/pya.cc` **deliberately
unsets `PYTHONHOME`** ("Python is not easily convinced to use an external path
properly. So we simply redirect PYTHONHOME") and honours only `KLAYOUT_PYTHONHOME`
and `KLAYOUT_PYTHONPATH`. Setting `PYTHONHOME` in the launcher is silently discarded
and the embedded interpreter aborts with
```
Could not find platform independent libraries <prefix>
Fatal Python error: Failed to import encodings module
```
because libpython3.15 cannot derive its prefix from `argv[0]` (= `klayout`).

**4. `RUBYLIB` must include `share/rubygems`.** KLayout embeds the loadout's
`libruby.so.3.3`, and EL8's ruby is not built `--enable-load-relative`, so its
compiled-in `$LOAD_PATH` points at `/usr`. Without `RUBYLIB` the embedded 3.3 loads
the system 2.5 stdlib and dies with
`ruby lib version (2.5.9) doesn't match executable version (3.3.10)`. Adding only
`lib64/ruby:share/ruby` is not enough -- `gem_prelude` then reaches
`/usr/share/rubygems` and fails the same way. The launcher exports the same
`RUBYLIB`/`GEM_HOME`/`GEM_PATH` triple `bin/ruby` does.

**5. Qt modules that are off, and why `-without-qt-xml` is NOT among them.** Disabled
because their libs are not bundled: `uitools` (EL8 ships no such lib at all),
`designer`, `multimedia`, `sql`. The cost is that KLayout macros cannot load `.ui`
files at run time; the macro IDE itself still works. `HAVE_QT_XML` is **kept**, which
pulls `Qt5XmlPatterns` -- a lib that was **not** previously bundled, so this build
adds `libQt5XmlPatterns.so.5` to `gui_libs`. Do not "solve" the missing devel package
with `-without-qt-xml`: KLayout reads `.lyp` layer-property files and `.lym` macros as
XML, and with neither QtXml nor expat there is no XML parser at all.

Also `-nolibgit2`: `HAVE_GIT2` defaults ON and drives KLayout's Salt package manager,
which downloads packages over the network -- useless offline, and libgit2 is EPEL-only
on EL8.

### Packaging

KLayout installs **flat**: one directory with the `klayout` binary, 12 `strm*` tools,
~35 `libklayout_*.so` (plus `.so`/`.so.0`/`.so.0.30` symlink chains), `db_plugins/`,
`lay_plugins/`, and `pymod/` (the standalone `import klayout` package). That tree ships
verbatim as `<prefix>/lib/klayout/`, with **13 composed launchers in `bin/`**
that dispatch on their own basename. `build/klayout/klayout` is the template;
`build/build-klayout.sh` replaces its `loadout_gui_env` line with
`build/gui-wrapper-env.sh` at build time. Installed wrappers are self-contained,
with no repository dependency; the shared adaptation logic is not duplicated.

RPATHs are per-depth, because the tree is flat and each level needs its own hop count
back to `<prefix>/lib64` (bundled Qt5/ruby/X11) and `<prefix>/lib` (portable-python's
`libpython3.15.so.1.0`):

| location | RPATH |
|---|---|
| `lib/klayout/` | `$ORIGIN:$ORIGIN/../../lib64:$ORIGIN/../../lib` |
| `lib/klayout/{db,lay}_plugins/` | `$ORIGIN:$ORIGIN/..:$ORIGIN/../../../lib64:$ORIGIN/../../../lib` |
| `lib/klayout/pymod/{klayout,pya}/` | `$ORIGIN:$ORIGIN/../..:$ORIGIN/../../../../lib64:$ORIGIN/../../../../lib` |

The build asserts no RUNPATH still points at the build prefix after patchelf, and that
the tree contains **zero symlinks-to-directories** -- those do not survive
`strip-all-elf-binaries`' re-tar (`add_tree_to_tar` walks with `followlinks=False` and
never re-emits them; the firefox lesson). The ~171 file symlinks are fine.

**Payload: ~53 MB** (186 MB uncompressed, already stripped by the release build), so
`strip-all-elf-binaries` chunks `runtime/klayout.tar.bz2` into `.part-NNN` shards.
Plus `lib64/libQt5XmlPatterns.so.5.bz2`.

**GL:** `libGL.so.1`/`libGLX.so.0`/`libGLdispatch.so.0` are direct NEEDEDs, so the
package `depends` on `mesa3d_libs` for the Mesa vendor side while the GLVND dispatcher
stays host-provided -- the surfer/wezterm arrangement, and the launcher carries the
shared host-GL-gated `LD_LIBRARY_PATH`/`LIBGL_DRIVERS_PATH`/`__EGL_VENDOR_LIBRARY_DIRS`
block. When the host provides GL, no bundled Mesa paths are exported. Host
Fontconfig is preloaded when available so its library matches `/etc/fonts`.
Full `depends`: `gui_libs`, `mesa3d_libs`, `ruby`, `portable-python`.

**LIMITATION -- host GLVND is required even for BATCH use.** The 12 `strm*`
converters link the same `libklayout_lay`/`libklayout_laybasic` set as the GUI, so
on a node with no OpenGL at all *nothing* in this package runs -- not `klayout -zz`,
not `strm2gds`. The clean-container gate showed exactly that: 13 launchers plus the
batch runtime probe all reporting
`libGL.so.1: cannot open shared object file`. That is the same host contract
`nedit-ng`, `nvim-qt`, `flameshot` and `Xephyr` already carry (EL8 provides it via
`mesa-libGL`/`libglvnd-glx`), and it is why those probes SKIP rather than FAIL --
but note it is a stronger constraint here than for a pure GUI app, because the
batch tools inherit it. Splitting the converters off would mean building a
GUI-less second copy of the whole library set; not worth it, but do not promise a
GL-less farm node that `strm2gds` will work.

**The skip needed teaching, and that was a test gap, not a packaging bug.**
`tests/prebuilt-binaries` resolved a wrapper's real ELF only as `bin/<name>.bin`,
which cannot find KLayout's binaries at `lib/klayout/<name>` -- so all 13
launchers exec'd and returned a hard 127 instead of skipping. `real_elf_for_wrapper()`
now also searches `lib/*/<name>[.bin]`. A `lib/<name>/<name>` guess would NOT have
worked: KLayout has one lib dir holding 13 differently-named launchers.

**Assumed present, not bundled** (beyond the usual glibc/libstdc++/GLVND): EL8 base
`libssl.so.1.1`/`libcrypto.so.1.1` and the krb5 set
(`libgssapi_krb5`, `libkrb5`, `libkrb5support`, `libk5crypto`, `libcom_err`,
`libkeyutils`), which openssl/curl pull onto every node. The closure check walks
**every** ELF in the tree, not just `bin/klayout` -- checking one binary is how
`libfontenc.so.1` shipped missing for Xephyr.

**`pymod` is not on `sys.path`.** Standalone `import klayout` from the user's own
Python needs `export PYTHONPATH=<prefix>/lib/klayout/pymod`. It is deliberately not
installed into portable-python's `site-packages`, which another package owns. The
*embedded* interpreter (`klayout -zz -rm script.py`) needs nothing extra.

**Smoke: `klayout -v` proves nothing** -- it prints a compiled-in string without
touching the db plugins, the stream writers, or either interpreter. The build script
instead runs a batch Ruby script (`-zz -r`) that writes a two-layer layout to **both**
GDS2 and OASIS, reads each back, and asserts the layer 1/0 area is exactly 2000000 DBU²
and layer 2/0 has one shape; then `strm2oas` converting GDS -> OASIS; then a batch
**Python** script (`-zz -rm`) that writes a layout, asserting `PYTHON_OK`. `-zz` is
batch mode with no GUI, so all of it runs headless.

**Verify after building:** `./build/strip-all-elf-binaries && build/gen-content-manifest &&
./loadout completion bash > envs/bash/global/completions/loadout.bash`, then
`./loadout install klayout --dest-dir <d>` (pulls gui_libs, mesa3d_libs, ruby,
portable-python) and re-run the Ruby/Python/strm2oas trio through
`<d>/bin/klayout` with **nothing** in the environment -- that is what proves the
launcher's own `RUBYLIB` and `KLAYOUT_PYTHONHOME` derivation, which the build-time
smoke has to supply by hand. On a box with a display, `klayout <file>.gds` should open
the layout window.

## verilator 5.050 -- Verilog/SystemVerilog -> C++ simulator (EL8 SOURCE build)

Compiles synthesizable Verilog/SystemVerilog into a C++ model that the user's own
`g++` then compiles. Positioned here as a **lint / coverage / regression** tool, not
a commercial-simulator replacement: the users this repo serves have paid simulators,
and Verilator does not event-simulate non-synthesizable testbench code.

**Tag: `v5.050`.** Upstream versions are `X.YYY` (not semver), so `farm-versions`
matches `Verilator ([0-9]+\.[0-9]+)`.

**Prerequisites:**
```
dnf install autoconf flex bison help2man gcc-c++ make perl python3
```
**`help2man` is required and easy to miss** -- `make` builds man pages and dies with
`[Makefile:205: verilator_gantt.1] Error 127` without it.

**Build:** `build/build-verilator.sh --tag v5.050` -- `autoconf` (the tag ships no
`configure`), `./configure --prefix=...`, `make`, `make install`. No patches, no
special flags.

**NO WRAPPER -- and it is verified, not assumed.** `bin/verilator` is upstream's Perl
driver and it resolves its own root:
```perl
my $verilator_pkgdatadir_relpath = "../share/verilator";
my $verilator_root = realpath("$RealBin/$verilator_pkgdatadir_relpath");
```
so it works wherever the tree lands, and the shims in `share/verilator/bin/` exec
through a relative `../../../bin`. The build script **proves** this by copying the
staged tree to a completely different path and running a full
RTL -> C++ -> `g++` -> execute cycle there, asserting the model prints `CNT=10`.
`verilator --version` would pass with a dead root, so do not weaken that to a version
check.

**The one non-relocatable artifact is `share/pkgconfig/verilator.pc`**, whose
`prefix=` is an absolute build path and which cannot self-derive. The build rewrites
it to `/__LOADOUT_RELOC_ROOT__` and the registry carries
`relocate_token` + `relocate_root: share/pkgconfig`, so the installer substitutes the
real deployment root -- the same mechanism `modules` uses. `share/pkgconfig` is owned
by no other package, and relocation only rewrites files that actually contain the
token, so scanning that one directory is safe. Leaving the dead prefix instead would
be worse than dropping the file: `pkg-config --cflags verilator` would emit
`-I/tmp/verilator-install-5.050/...` and silently produce a broken build.
`verilator-config.cmake` needs no fixup -- it is already relocatable.

**NOTHING TO BUNDLE.** `verilator_bin` links only `libpthread`/`libm`/`libc`:
Verilator builds with `-static-libstdc++ -static-libgcc`, so there is **no
`libstdc++.so.6` dependency and no `GLIBCXX_*` requirement at all**, and max glibc
symbol is `GLIBC_2.17`. No patchelf, no RPATH -- like espresso. The build script
**asserts** the C++ runtime stays static: if a future release links `libstdc++.so.6`
dynamically it would pick up gcc-toolset-14's newer copy, which this repo never
bundles, and fail on a stock EL8 node. Better to fail the build than ship that.

**HOST REQUIREMENT -- perl.** `bin/verilator` and `bin/verilator_coverage` are
`#!/usr/bin/env perl`; `verilator_gantt`, `verilator_profcfunc` and
`verilator_includer` are Python 3 (which resolves to the loadout's own 3.14). Perl is
not bundled, so both Perl entry points are listed in `HOST_REQUIRED_COMMANDS` in
`tests/prebuilt-binaries` -- the same call already made for `cloc`. Without perl on
PATH the failure is loud: `/usr/bin/env: 'perl': No such file or directory`. Users
also need their own `g++`; EL8's system g++ 8.5 is sufficient and is what the build
script's smoke deliberately uses (not gcc-toolset-14, which a farm node lacks).

**DELIBERATELY NOT SHIPPED -- `verilator_bin_dbg`.** 104 MB unstripped (~25 MB
compressed), which is more than every other file in this package combined. It is the
assertion-enabled build used only by `verilator --debug`, for debugging **Verilator
itself**, not user RTL. Dropping it makes `--debug` fail loudly. `verilator_coverage_bin_dbg`
IS shipped (320 KB): there is no release build of it, so `verilator_coverage` needs it.

**Payload:** 6 `bin/*.bz2` (`verilator`, `verilator_bin`, `verilator_coverage`,
`verilator_coverage_bin_dbg`, `verilator_gantt`, `verilator_profcfunc`; the two ELFs
stripped, the four scripts shipped as non-ELF bz2 like `vim.bz2`) plus
`runtime/verilator.tar.bz2` (~271 KB: `share/verilator/{include,bin,examples}`,
`share/man`, `share/pkgconfig`). ~5 MB total.

**Registry:** `verilator` (`kind: bin`), member of the **`@eda`** group, sentinel
`share/verilator/include/verilated.mk` -- the file whose absence means every
generated model fails to compile.

**Smoke:** `tests/prebuilt-binaries` runs `verilator --lint-only` on a generated
module, then lints a module referencing an **undefined signal** and requires that one
to FAIL. A lint that cannot fail is not a lint. It deliberately does *not* `--build`:
the clean almalinux:8.10 container has no `g++`, and linting already exercises root
resolution plus the whole SystemVerilog front end.

**Verify after building:** `./build/strip-all-elf-binaries && build/gen-content-manifest &&
./loadout completion bash > envs/bash/global/completions/loadout.bash`, then
`./loadout install verilator --dest-dir <d>` and check: `verilator.pc` contains the
real prefix and zero `__LOADOUT_RELOC_ROOT__`; `PKG_CONFIG_PATH=<d>/share/pkgconfig
pkg-config --cflags verilator` resolves; and a full `-cc ... --exe ... --build` cycle
runs and prints `CNT=10`.

## restic 0.19.1 -- user-space backup (dedup / compression / incremental)

Fast, secure backup to a repo on any filesystem: content-defined deduplication, zstd
compression, incremental snapshots, authenticated encryption. Runs fully in user space
-- no root, no FUSE/cron/dbus (the reason backintime was rejected: it is a
system-integrated Python app; restic is a single static Go binary that fits the
loadout's no-root/relocatable model).

**Tag: latest stable (v0.19.1).** BSD-2-Clause.

**Prerequisites:** `git`, `go` (>=1.24; this box has 1.26), `strip`, `bzip2`.

**Build:** `build/build-restic.sh --tag v0.19.1`. It clones, `CGO_ENABLED=0 go build`
(so the binary is fully STATIC -- links no shared libs, runs on any EL8 regardless of
glibc, nothing to bundle/patchelf), asserts the result is `statically linked`, then runs
an init -> backup -> restore -> content-match ROUNDTRIP (a backup tool that runs but
cannot restore is worthless, and `--version` can't detect that), then strips + bzip2s to
`bin/restic.bz2` (~13 MB).

**Registry:** `restic` (`kind: bin`, tags `backup`/`dedup`), a plain bin -> rides the
`@shared` sweep like rsync (no group edit). `tests/prebuilt-binaries` runs the same
roundtrip on the INSTALLED binary.

**Usage:** `restic init --repo /path/repo`; `restic -r /path/repo backup ~/work`;
`restic -r /path/repo snapshots`; `restic -r /path/repo restore latest --target DIR`.

## tmux-path-store 2026.10.4 -- tmux window-name-keyed path store (first-party python-tool)

First-party (github.com/smprather/tmux-path-store). Stores a directory or file path
keyed by the current tmux window name. The shells eval its own hook (`--bash`,
`--zsh`, `--csh`), which defines the `cd0..cd9`, `sd0..sd9`, `f0..f9`, ... and
`tps` shortcuts. (Loadout's `p` / `cdp` aliases are unrelated: they keep one
directory in a temp-root file.) Pure Python with no runtime dependencies
(`Requires-Dist` is empty; the registry still lists `rich`, which is harmless), so
the wheel is `py3-none-any` -- no compiled artifact, nothing platform-specific.

**Current: 2026.10.4** (2026-10-31; was 2026.8.26). Upstream dropped the `v`
from its tags at 2026.10.3, so the tag is the bare version. The hook output is
still one line per shell (loadout's bashrc uses an UNQUOTED `eval $(...)`, which
would mangle a multi-line hook), and the shortcut set is identical to 2026.8.26
apart from bash's internal `_tps_cd` helper function. The build image has no
`uv`, so the payload's own is extracted for the build:

```sh
build/build-shell sh -c 'mkdir -p /tmp/uvbin \
    && bzip2 -dc payload/el8.x86_64.glibc2p28/bin/uv.bin.bz2 >/tmp/uvbin/uv \
    && chmod +x /tmp/uvbin/uv \
    && PATH=/tmp/uvbin:$PATH build/build-tmux-path-store.sh --tag 2026.10.4'
```

**This note exists because the package had none.** Like liberty-filter, it was
bundled with no build script and no entry here, so nothing recorded where its wheel
came from or how to refresh it. Two packages hit this same gap in one session; if
you bundle a wheel by hand, write the script at the same time.

**Tag: `v1.1.0`** (added `--zsh` and `--csh`/`--tcsh` alias emitters alongside
`--bash`; v1.0.1 was the release that renamed the console script to kebab-case, and
it was `tmux_path_store` through v1.0.0).

**Build:** `build/build-tmux-path-store.sh --tag v1.1.0`

**Why v1.1.0 mattered here.** Through v1.0.1 the tool emitted `--bash` only, so
`LOADOUT_CFG_ENABLE_TMUX_PATH_STORE` was a documented gap in both the tcsh and zsh
envs and sat in `tests/env-shell-parity`'s exception table. v1.1.0 closed it, and
all three shells now wire it up: `--bash`, `--zsh`, and `--csh` for tcsh. The csh
emitter escapes its argument marker as `\!*` so csh stores a literal `!` rather
than expanding history -- do not re-quote that at the call site.

**Prerequisites:** `git`, `uv`, `python3.15`. No compiler, no dev packages.

**NOT `rolling_git`.** `./build/update`'s rolling path builds from source HEAD and
stamps a `git describe` version, which is right for the first-party tools upstream
does not tag (`text-serdes`, `time-plot`). This project tags releases, so it is
pinned like `parity-plot`: `--tag` only, no HEAD builds. The script also refuses a
version containing `dev`/`rc`.

### Two things the script checks against the ARTIFACT, not the repo

1. **The console-script name comes from the built wheel's `entry_points.txt`**, not
   from `pyproject.toml` and never assumed. It must be exactly
   `tmux-path-store`, and a mismatch hard-fails naming what was found -- the
   registry `bins` entry names the launcher the installer expects, so a
   disagreement ships a tool the user cannot run. When it changes, `EXPECT_SCRIPT`
   in the script, `bins` in `payload/packages.json`, and the binary-name key in
   `build/farm-versions` all move together.
2. **The runtime dependency closure must already be in the payload wheelhouse.**
   The script parses `Requires-Dist` out of the wheel's `METADATA` (skipping
   `extra` markers) and refuses to bundle anything whose deps are missing. An
   offline install cannot fetch a wheel later, so a new upstream dependency has to
   be bundled deliberately rather than discovered by a user on an air-gapped box.

It also prunes the previous `tmux_path_store-*.whl` before copying the new one: a
stale sibling leaves two versions of the same dist in `--find-links` and lets `uv`
resolve the wrong one.

**Verify after building:** `python3.15 build/gen-content-manifest &&
python3.15 build/gen-readme-table`, then `./loadout install tmux-path-store
--dest-dir <d>` and check `<d>/bin/tmux-path-store --version` reports the
tagged version and that no `tmux_path_store` launcher remains.

## watchglass 2026.11.3 -- poll conditions and run actions (first-party python-tool)

First-party (`github.com/smprather/watchglass`). Runs *watches*: a directory with
a `config.toml`, a check and actions; polls each on its own interval, runs
actions on rise/fall/while-true/while-false, retries with backoff, parks failing
watches offline, and writes every result as JSON lines. Observers watch local
directories, commands or remote directories; built-in recipes move files with
verified scp/sftp transfers and `recipe = "mirror"` syncs a tree in place.
`watchglass tui` is a live view; `p` (and `watchglass poke NAME`) asks the
running service for an off-interval poll. MIT.

**Current: 2026.11.3** (2026-11-03; was 2026.11.2). Tag `v2026.11.3` exists on
GitHub and the same version is published on PyPI. The GitHub *Releases* object
skipped `v2026.11.1` (it still listed 2026.10.31.1), so the entry has no GitHub
`version_url`: `check-versions` reads PyPI for `python-tool`s.

**2026.11.3 delta.** Windows `password_mode = "conpty"` classifier fixes: a
rejected credential now parks on the first auth failure instead of retrying to
`max_failures`; merged-console `-p` warnings and vanished sources classify
correctly; scp's `C:\Program Files\OpenSSH\scp.EXE:` prefix is recognised
without matching a remote `/usr/bin/scp:` lookalike. Linux runtime dependency
closure unchanged, so no wheelhouse additions.

**2026.11.2 delta (previous).** New `poke` command and TUI `p` binding; a poke
overrides the interval, ordinary failure backoff and an ordinary offline
marker, but is refused for `enabled = false`, a user disable or a permanent
credential rejection.

**Shape.** `kind: python-tool`, `uv_tool: watchglass`, `bins: ["watchglass"]`,
`depends: [portable-python, uv]`, non-optional (swept into `@shared`), member of
`@system-monitor`, tags `monitor/automation/polling/systemd/python`. Pure Python
wheel (`py3-none-any`), no compiled artifact.

**Build** (`build/build-watchglass.sh --tag v2026.11.3`). The build image has no
`uv`, so extract the payload's -- the same invocation as tmux-path-store:

```sh
build/build-shell sh -c 'mkdir -p /tmp/uvbin \
    && bzip2 -dc payload/el8.x86_64.glibc2p28/bin/uv.bin.bz2 >/tmp/uvbin/uv \
    && chmod +x /tmp/uvbin/uv \
    && PATH=/tmp/uvbin:$PATH build/build-watchglass.sh --tag v2026.11.3'
```

The script builds the wheel from the tag, refuses a tag/pyproject version
mismatch or a pre-release, checks the wheel's `console_scripts` is exactly
`watchglass`, requires every applicable `Requires-Dist` to already be in the
wheelhouse, and checks the registry `wheels` list still matches the closure.

**New wheelhouse members.** The existing wheels satisfied rich, rich-click,
click, markdown-it-py, mdurl, platformdirs, pygments and typing-extensions.
This package added four distributions (pure Python except watchdog's
platform-tagged wheel; sha256 full):

| wheel | sha256 |
|---|---|
| `textual-8.2.8-py3-none-any.whl` | `267375fd402dc8d981457212efa71f0e3365fd17bba144ba9bb3ed7563cb374a` |
| `watchdog-7.0.0-py3-none-manylinux2014_x86_64.whl` | `edbfd843840fa8a750d79ed69e65ab67965748f9ccfc56ff957e1cee4a8cf796` |
| `linkify_it_py-2.2.0-py3-none-any.whl` | `3adc40eb5af300b2605fcfdb968c24e1d780a90f1f2221af7c15e5111e94d443` |
| `mdit_py_plugins-0.6.1-py3-none-any.whl` | `214c82fb2ac524472ab6a5bcab1de80f73b50443e187f401bfd77efbc7c6481d` |

They were fetched in `build/build-shell` with the standard platform-tag set
(see "manylinux platform flag for pip download") and each hash compared with
PyPI:

```sh
PIP_REQUIRE_VIRTUALENV=0 python3.15 -m pip download \
    textual==8.2.8 watchdog==7.0.0 linkify-it-py==2.2.0 mdit-py-plugins==0.6.1 \
    --platform manylinux_2_28_x86_64 --platform manylinux2014_x86_64 \
    --platform manylinux2010_x86_64 --platform manylinux1_x86_64 \
    --platform any --python-version 3.15 --only-binary :all: -d <tmpdir>
```

Then copy only those four into `payload/el8.x86_64.glibc2p28/wheels/`. Why the
closure is what it is: `textual` requires `markdown-it-py[linkify]`,
`mdit-py-plugins`, `platformdirs<5`, `pygments>=2.19.2` and `rich>=14.2`;
`linkify-it-py` 2.2.0 has no base dependency (`uc-micro-py` is not pulled);
`watchdog` 7.0.0 has no base dependency (PyYAML is only the `watchmedo` extra).
`watchglass`'s `pywinpty` requirement is behind `sys_platform == "win32"` and is
correctly absent. `tests/wheelhouse-closure` walks the whole closure and is the
gate that proves it resolves under the bundled Python 3.15.

**The registry `wheels` list is load-bearing for sizing/manifest.** It names
all 13 distributions (the package's own plus the shared ones) so
`gen-installed-sizes` and the `.content-manifest` allowlist cover every file
uv will read. `_prepare_wheels_dir` verifies every wheel in the directory
against the manifest before uv sees it.

**Do not run `watchglass install` at package-install time.** It registers a
systemd user unit (`systemctl --user`) or a Windows logon task and starts the
service. loadout ships the CLI only; the user opts in. `tests/install-watchglass`
proves the offline install, the launcher version, the bundled reference docs and
a check/validate/dry-run cycle without touching the service.

**Verify:** `python3.15 build/gen-installed-sizes`, then `python3.15
build/gen-content-manifest` (the manifest hashes `installed-sizes.json`, so it
must run last), then `python3.15 build/gen-readme-table`; finally
`tests/install-watchglass` (T2) and the T1 gates `registry-integrity`,
`wheelhouse-closure`, `docs-sync`, `content-manifest-shipped-set`.

## liberty-filter 1.0.1 -- strip unneeded data from Liberty .lib files (EDA)

First-party (github.com/smprather/liberty-filter). Streams a Liberty timing file
and drops groups/cells by regex, so a multi-GB `.lib` becomes something a tool or
a human can actually work with. Reads `.gz` directly.

**A SEPARATE repo from `open-eda-file-tools`** (whose first package is the
`liberty-tools` distribution), which is the thing to get right here: the two ship
related CLIs and share a version lineage, but open-eda-file-tools is a Python wheel
with a PyO3 cdylib (`rolling_git`, built by `./build/update`) while this is a
standalone Rust binary. It cannot use the rolling path -- `./build/update` builds
*wheels*, so it can never produce a Rust binary. Same reason `spice-subckt-rc-reduce`
is not `rolling_git`.

**This note exists because the package had none.** liberty-filter entered the
payload in the `ad63c48` bootstrap snapshot with no build script and no entry here,
so its provenance was recorded nowhere in this repo -- it had to be recovered from
the shipped binary's own strings, which named `/tmp/liberty-rebuild-*/liberty-filter`.
That is exactly what the "every tool gets a note" mandate at the top of this file is
for.

**Tag: `v2026.08.06.1`** (Cargo `version = 1.0.1`).

**Build:** `build/build-liberty-filter.sh --tag v2026.08.06.1`

**Prerequisites:** `rustc` + `cargo` (tested 1.96.0, `edition = "2021"`),
`patchelf` at `~/.local/bin/patchelf`. No dev packages.

### Offline build with a vendored closure

Unlike spice-subckt-rc-reduce (zero dependencies), this crate depends on `flate2`
and `regex` -- but upstream **vendors the whole closure**: `vendor/` is committed
(466 files) alongside a `.cargo/config.toml` with
`replace-with = "vendored-sources"`. So the build runs `cargo build --release
--locked --offline` and needs neither the network nor a local registry. The script
**asserts** both inputs before building, so a future upstream change that drops the
vendor tree fails loudly here rather than silently reaching for the network on a
build box that happens to have it.

### The executable name is read from upstream, not assumed

It was `liberty_filter` up to and including tag `v2026.06.01.1` and is
`liberty-filter` from commit `1503846` ("Use kebab-case executable names") onward.
The script parses `[[bin]] name` out of `Cargo.toml` and hard-fails if it is not the
expected value, naming the mismatch -- because the registry `bins` entry names the
payload stem `bin/<name>.bz2`, so a disagreement ships a package nothing can run.
**When it changes, three places move together:** `EXPECT_BIN` here, `bins` in
`payload/packages.json`, and both the binary-name key *and* the match regex in
`build/farm-versions`. Renaming a stem also means deleting the old
`bin/<old-name>.bz2`, or `doctor` reports an unregistered payload.

### Version: Cargo's, not the tag's

Upstream tags are date-based (`v2026.08.06.1`) while Cargo carries the semantic
version (`1.0.1`), and `--version` prints the Cargo one. The script stamps **Cargo's**
version so the registry agrees with what the binary reports; otherwise
`check-versions` and `farm-versions` disagree forever. It also **refuses a `-dev`
version**: HEAD after a release is a post-release bump (`1.0.2-dev`) and must not be
shipped as a release. `--rev <ref>` remains available for a `git describe` build of
untagged upstream state -- which is how the other first-party tools already ship
here -- but prefer `--tag`.

**Deps:** NEEDED is `libgcc_s.so.1`, `libpthread.so.0`, `libc.so.6` -- glibc and
libgcc only, both on the never-bundle list in AGENTS.md. Max glibc symbol
`GLIBC_2.28`, exactly the EL8 floor. No lib64 artifacts, no runtime data, so no
runtime tarball.

### Smoke: mind the filter flag semantics

`--filter-in-cells` is an **exception list to `--filter-out-cells`, not a standalone
allowlist**. The drop rule in `src/main.rs` is
`match_filter_out_cell && !match_filter_in_cell`, so `--filter-in-cells '^nand'`
*by itself drops nothing* -- upstream's own unit test pairs `^KEEP$` with
`filter_out_cells: ["."]`. Getting this wrong looks exactly like a pass-through bug
in the tool. "Keep only nand" is:

```sh
liberty-filter --in-file lib.gz --out-file out.lib \
    --filter-out-cells '.' --filter-in-cells '^nand'
```

The build script runs that against the real 1308-cell / 96 MB library upstream
ships and asserts the output shrank (1308 -> 149 cells), that every surviving cell
is a `nand`, and that the `library()` group is intact -- a pass-through or a
truncating write would both sail past `--version`.

**Verify after building:** `python3.15 build/gen-content-manifest &&
python3.15 build/gen-readme-table`, then `./loadout install liberty-filter
--dest-dir <d>` and run the filter above from the installed tree.

## open-eda-file-tools -- one project, one wheel, four CLIs (EDA)

First-party (github.com/smprather/open-eda-file-tools). ONE project, ONE
distribution, ONE wheel: upstream consolidated what used to be three
self-contained projects (`liberty-tools`, `lef-tools`, `def-tools`) into the
root `pyproject.toml` at v2026.11.9.1. The four CLIs are console scripts of that
single wheel:

| Distribution | CLIs |
|---|---|
| `open-eda-file-tools` | `liberty-format`, `liberty-view`, `lef-tools`, `def-tools` |

Registry shape: `uv_tool: "open-eda-file-tools"` -- ONE uv tool, one venv, four
launchers -- plus `rolling_git`. There is no `uv_tools` list and no
`rolling_subdirs` any more: both existed for the old split, and keeping either
would look for a `pyproject.toml` under `lef_tools/`/`def_tools/` that no longer
exists. The registry `version` is the clone's `git describe`, which IS the wheel
version now (one version for the project); the former split entries
`lef-tools`/`def-tools`, the separate `lefdef-tools` repo and the
`def-dump-instances` launcher (folded into `def-tools` subcommands) are gone.

**2026-11-13.1 wheel (`ed884cc`, 52 commits past the tag, built 2026-11-20).**
The wheel now carries **seven** console scripts: `liberty-format`,
`liberty-view`, `liberty-tools`, `pex-tools`, `lef-tools`, `def-tools`,
`sdc-tools`; the registry `bins` list and `tests/install-open-eda-file-tools`
cover all seven. The Rust extension moved to a fat-LTO `[profile.dist]`
(`[tool.maturin] profile = "dist"`; `maturin develop --release` stays thin), the
root `Cargo.toml` is now a workspace with `core/` (`open-eda-file-tools-core`),
and `hashbrown` 0.17.1 is a new vendored crate (`scripts/check_vendored_crates.py`:
119 crates). The in-container dist wheel build was ~1 min of compile after the
toolchain cache; container peak memory was not measured. Also in this build:
`def-tools clock-instances` no longer re-queues a clock cell's nets (quadratic
memory), DEF route geometry/shape fixes, and `( inst pin + SYNTHESIZED )`
connectivity parsing.

**Old split tools on an existing box.** Installing the consolidated wheel takes
over the launchers whose names match, but the old venvs and exclusive launchers
survive. With loadout's dirs (`XDG_DATA_HOME=<root>/share`,
`XDG_BIN_HOME=<root>/bin`): `uv tool uninstall def-tools lef-tools liberty-tools
lefdef-tools`, then reinstall `open-eda-file-tools` (uv's `--force` keeps a
receipt that lists launchers an uninstall removed, so a plain re-install may not
recreate them; `uv tool uninstall open-eda-file-tools` + a loadout reinstall is
the reliable reset).

**Build:** `./build/update open-eda-file-tools` — inside `build/build-shell`,
after `build/build-shell build/container-rust`. Host builds are refused: maturin
requires the EL8 linker for a `manylinux_2_28` tag, and this repo's extensions
are new enough to use `GLIBC_2.30+` symbols when built on a modern host. It builds
the clone root's single wheel (`rolling_subdirs` no longer applies).

**Python floor is 3.14** (`requires-python >=3.14`), so `uv build` must be given
the payload's 3.15 or the wheel lands ABI-locked to the wrong minor.
`./build/update` sets `UV_PYTHON` to `.loadout-bootstrap/bin/python3.15` itself
when the variable is unset; do not override it.

**Upstream defect that used to bite every clean clone (2026-11-05, resolved).**
Their `.gitignore:11` matches `build/` at any depth, which also matches
`vendor/cargo/zstd-sys/zstd/build/**`, so an early vendor refresh shipped those
committed crate sources UNTRACKED while `.cargo-checksum.json` still listed them.
`cargo` then died with `failed to calculate checksum of ... CMakeLists.txt: No
such file or directory`, which looks like a missing dependency and is not. The
negations at the end of their `.gitignore` now keep the whole vendor tree
trackable, `scripts/check_vendored_crates.py` verifies it against every checksum
manifest, and `_run_rolling` runs that checker on any clone with a vendored
source replacement: a verified tree builds from `vendor/` (no crates.io), a
damaged one falls back to crates.io with a printed reason. Verified 2026-11-07
in the EL8 container, `--network none`, empty `CARGO_HOME`, from a plain
`git archive HEAD` export: `liberty_tools_native` and `def_tools` both link
against the vendor tree alone, and removing `.cargo/config.toml` fails with
`no matching package named flate2` -- the negative control that proves the
vendor tree, not a registry cache, supplied the crates.

**Bundled source payload (`archive` on the rolling entry).** The registry entry
also declares
`archive: payload/PLATFORM/runtime/open-eda-file-tools-source.tar.bz2` with
`install_to: ~/.local/share/loadout/src/open-eda-file-tools` and
`sentinel: Cargo.lock`, so installing the package ships the COMPLETE committed
tree next to the wheels: all four projects, `.cargo/config.toml`, `Cargo.lock`,
`uv.lock`, and all 5655 vendored crate files. `./build/update` regenerates it
from the same clone and commit as the wheels (`git archive HEAD | bzip2 -9`,
11.2 MB compressed for 5773 files / 85 MB raw), and refuses to ship an archive
that lacks the declared sentinel. The tree is what makes the deployment
rebuildable rather than merely re-installable:

```bash
SRC="${XDG_DATA_HOME:-$HOME/.local/share}/loadout/src/open-eda-file-tools"
cd "$SRC" && python3 scripts/check_vendored_crates.py      # ok: 119 crates, 5536 files
cd def_tools && CARGO_NET_OFFLINE=true cargo build --release --locked --offline --lib
```

**Extraction is additive, deliberately.** An upgrade overwrites the files the
new archive names and leaves a file upstream DELETED in place -- same contract as
every other archive package (helix, nvim). `remove_before_extract: "."` is not an
option here: each entry is removed as `<install_to>/<rel>`, so `"."` deletes
`install_to` itself -- the directory the archive is then unpacked into -- and a
failed extract would leave the installed tree gone rather than partially
updated. The vendored-crate checksums (`scripts/check_vendored_crates.py`, run
against the installed tree by the install test) catch the case that matters --
a stale or altered vendor tree -- so a lone surviving obsolete source file is
cosmetic, not a correctness hole.

`tests/install-open-eda-file-tools` runs exactly the first line against the
installed tree (with the install's own `python3.15`), so a payload that lost
part of `vendor/cargo` -- the historical `.gitignore` failure mode -- fails the
install test instead of a user's rebuild.

**Closure:** `lef-tools` needs only `click`; `def-tools` needs
`click`, `rich-click`, `rich`, `markdown-it-py`, `mdurl`, `pygments` — all
already in the wheelhouse for `liberty-tools`. `tests/wheelhouse-closure` proves
every distribution resolves offline.

**Verify after building:** `./build/update` already regenerates
`installed-sizes.json` and the content manifest; run `gen-readme-table`, then a
scratch-dest install and `liberty-format --help`, `lef-tools --help` and
`def-tools --help` against the SAME dest. `tests/install-open-eda-file-tools`
pins exactly that: five launchers, three tool venvs, one registry package, and
the bundled source tree's vendored crates.

**Pitfall found while verifying (2026-11-05): unset `UV_TOOL_DIR` /
`UV_TOOL_BIN_DIR` before a scratch install.** The python-tool phase passes the
installer's environment through to `uv tool install`, so those two variables
redirect the venvs and the launchers away from `<dest>` — and the progress table
still reports `installed: liberty-tools, lef-tools, def-tools`. The dest ends up
with the interpreter and `uv`, no launchers, and no `share/uv/tools`. Check for
the launcher files, not the table row.

## spice-subckt-rc-reduce 0.1.2 -- SPICE .subckt parasitic RC reduction (EDA)

First-party Rust tool that simplifies parasitic RC networks inside `.subckt`
models. TICER is the default, merge combines compatible passives, and lump
reduces extracted routing islands for standard-cell simulation.

**Build:** In the EL8 build container, source `/cache/env` (initialized by
`build/container-rust`) and run `build/build-spice-subckt-rc-reduce.sh --tag v0.1.2`.
The script checks out the stable tag and builds with `cargo build --release
--locked --offline`. The lock contains one package and no external crates.
The build uses Rust 1.96 or newer and the standard strip, patchelf, and bzip2
packaging path.

**Payload:** `bin/spice-subckt-rc-reduce.bz2`. The executable and package
names match starting at v0.1.1. The script checks the executable name against
Cargo.toml. The dynamic dependencies come from the EL8 glibc and libgcc
runtime. No libraries or runtime data are bundled. The package belongs to
`@scientific` and is included in `@shared`.

**Smoke:** The tool has no `--version` flag. The build verifies default TICER
on a resistive chain. The installed-binary smoke uses lump mode, checks the
JSON report, and verifies that both ports are preserved. As of 0.1.2, default
TICER protects first-order port admittance and retains nodes when elimination would need negative
capacitance. Use `--approximate` when intentional capacitance
redistribution is acceptable. This distinction is why the older capacitive
mesh is no longer the default smoke fixture.

**Examples:**

```sh
spice-subckt-rc-reduce block.subckt -o reduced.subckt --tau 1e-12 -v
spice-subckt-rc-reduce cell.pex_rc.spice -o lumped.spice --algorithm lump --explain
```

`--explain` emits per-subcircuit JSON. The merge mode still accepts
`--r-threshold` and can apply it across device terminals with
`--short-device-resistors`.

## ruby 3.3.10 -- Ruby interpreter (shanghai from AlmaLinux 8's ruby:3.3 stream)

The user-facing Ruby, and the interpreter KLayout embeds for DRC/LVS scripting.

**Build:** `build/build-ruby.sh --tag 3.3.10-7`

Repacked from AlmaLinux's own module stream rather than source-built, so CVE
fixes arrive by re-running the script against a newer NVR instead of a
source-build babysitting job. Find the current NVR + context with:

```sh
dnf module info ruby:3.3 | tr ' ' '\n' | grep -E '^ruby-0:' | sort -V | tail -3
build/build-ruby.sh --tag 3.3.10-7 --context module_el8.10.0+4210+b037b1ec
```

**Never ship EL8's default ruby stream (2.5)** -- EOL since March 2021, no
security updates. 3.3 is the newest stream AlmaLinux 8 carries.

RPM set: `ruby`, `ruby-libs`, `rubygems`, `ruby-bundled-gems`, and
`rubygem-{irb,json,bigdecimal,io-console,psych,rdoc}`. The `rubygem-*` ones are
**not optional**: in Ruby 3.3 json/psych/bigdecimal moved out of core into
default gems, so without them `require "json"` fails outright.

### Four fixups, each silently fatal if skipped

1. **83 absolute symlinks.** The stdlib entries for default gems are links into
   `/usr`, e.g. `share/ruby/psych.rb -> /usr/share/gems/gems/psych-5.1.2/lib/psych.rb`.
   They dangle the instant the tree leaves `/usr`. The script **materializes**
   them (replaces each with a real copy resolved inside the extracted tree)
   rather than rewriting them relative, because `add_tree_to_tar`'s
   `os.walk(followlinks=False)` never re-emits symlinks-to-directories -- a
   re-tarred archive would silently drop the 5 directory links (the firefox
   lesson).
2. **Split gem extensions.** Fedora/RHEL put compiled gem `.so` files under
   `/usr/lib64/gems/ruby/<g>-<v>/`, but relocated rubygems looks in
   `<prefix>/share/gems/extensions/x86_64-linux/3.3.0/<g>-<v>/`. Left alone,
   every extension gem prints `Ignoring <gem> because its extensions are not
   built` on stderr and fails to load. Do not try to fix this with `RUBYLIB` --
   the `gem.build_complete` marker is what rubygems actually checks.
3. **Not relocatable.** EL8's ruby is not built `--enable-load-relative`.
   `rbconfig`'s `TOPDIR` trick sets `prefix`, but `rubylibdir`/`rubyarchdir`
   stay absolute `/usr` paths, so `$LOAD_PATH` ignores where the tree lives.
   `bin/ruby` is therefore a POSIX-sh wrapper exporting `RUBYLIB` +
   `GEM_HOME`/`GEM_PATH` derived from its own installed path. `bin/{gem,irb,rdbg}`
   ship `#!/usr/bin/ruby` shebangs -- absolute, resolving to the SYSTEM ruby (2.5
   or absent) -- so they become wrappers too, with the real scripts under
   `libexec/ruby/`.
4. **Missing default-gem specs.** EL8 ships `share/gems/specifications/default/`
   **empty**, so psych/irb/debug declare runtime deps (`stringio`, `reline`,
   `date`, `forwardable`, `singleton`, `time`, `net-protocol`) that rubygems
   cannot resolve -- `irb` dies in `activate_bin_path` even though every one of
   those libraries is present and `require`s fine. The script generates the
   specs, reading each library's real `VERSION` at runtime rather than
   hardcoding. They go in `specifications/`, **not** `specifications/default/`:
   `Gem.default_specifications_dir` is a compiled-in `/usr` path that relocation
   cannot move, so anything written to the relocated `default/` dir is never
   scanned.

The script gates on all of this before packaging: it requires 0 remaining
absolute symlinks, 0 unsatisfied gem dependencies, a successful `require` of 13
stdlib/default-gem modules, and **silent stderr** on a clean require.

**Also drops** `lib/.build-id/` -- RPM debuginfo cross-links pointing
`../../../../usr/lib64/...`, which escape the archive root and make
`safe_extract_tar` (correctly) reject the whole tarball.

**Payload:** `bin/{ruby,ruby.bin,gem,irb,rdbg}.bz2`, `lib64/libruby.so.3.3.bz2`
(RPATH `$ORIGIN`, so KLayout and anything else embedding Ruby links this exact
copy), and `runtime/ruby.tar.bz2` (~3.9 MB: stdlib, gems, rubygems, libexec).
Non-optional, so it is in `@shared` and therefore in `@shared-all`.

**Assumed present, not bundled:** `libcrypt.so.1` (libxcrypt, EL8 base -- same
assumption as `libgnutls` for mate-terminal). `libgmp.so.10` and `libz.so.1` are
already bundled by other packages.

**Smoke:** `ruby --version` proves nothing -- the interpreter starts fine with
its entire stdlib unreachable. `tests/prebuilt-binaries` instead requires 13
modules from the *installed* tree, asserts stderr is silent, and checks
`gem env`'s INSTALLATION DIRECTORY resolves inside the staged tree (which is what
catches the wrapper falling through to a system ruby).

## Xephyr 1.20.11-28.el8_10.3 -- nested X server (shanghai from EL8 AppStream RPM)

The `xdesk` session launcher that used to ship alongside it was retired
2026-10-23 (its T2 gate required host `xauth`); the subsection below is kept as
build history. No payload carries `xdesk` today.

Lets a user run a *different* desktop or window manager without root. On a
locked-down host the DE is chosen by root-owned config -- NoMachine's
`/usr/NX/etc/node.cfg` (`DefaultDesktopCommand "... gnome-session --session=gnome"`,
hardcoded, so the usual `~/.xsession` hook via `/etc/X11/xinit/Xsession default`
does **not** apply), or GDM's session list. Xephyr sidesteps all of it: it is an
ordinary client window inside the session the user already has, and an X server
for whatever runs inside it.

**Chosen over Xvnc deliberately.** A user-run `Xvnc` opens a listening TCP port
(590x), which is exactly the thing a security-minded site bans, and the repo's
own `vnc`/`killvnc` aliases imply farm nodes already run one. Xephyr binds no
network socket at all.

**Build:** `build/build-xephyr.sh --tag 1.20.11-28.el8_10.3`

`--tag` takes the full NVR version-release, not a bare upstream version: the
`-28.el8_10.3` release field is where Red Hat's CVE backports live, and the
build rejects a bare `1.20.11`. The script `dnf download`s the RPM into a temp
dir and extracts with `rpm2cpio | cpio` -- no root, and the bundled bits are
pinned to `--tag` rather than to whatever the build box happens to have
installed. `--rpm <file>` takes a hand-carried RPM on an offline box. The
script records every consumed RPM NVR in `build/xephyr/PROVENANCE` and **fails
unless `payload/packages.json` records the same NVR** as `--tag`, so the
registry and the payload cannot drift.

### Library split (the part that decides what ships)

Of Xephyr's 34 `NEEDED` sonames, only **six** needed bundling:
`libXdmcp.so.6 libXfont2.so.2 libfontenc.so.1 libxcb-glx.so.0 libxcb-xf86dri.so.0 libxcb-xv.so.0`.
The six support libs are sourced from their own downloaded RPMs (`libXdmcp`,
`libXfont2`, `libfontenc`, `libxcb`), not copied out of the build box's
`/usr/lib64` -- the old behaviour pinned Xephyr to `--tag` while leaving its
libraries at whatever the build box happened to have installed, so a lib bump
could ship silently. Each consumed RPM NVR is recorded in
`build/xephyr/PROVENANCE`.

`libfontenc` is there for a reason worth remembering: it is **not** a dependency
of the binary, it is a dependency of bundled `libXfont2`. The first cut of this
package checked only the binary's own `NEEDED` list, shipped green through Tier
1 and Tier 2, and was caught by the clean-container gate with
`libfontenc.so.1 => not found` -- the build box had the X libs installed, so
nothing local could see the gap. The closure guard now walks the binary **and
every bundled lib**. (`libXfont2` also pulls `libfreetype.so.6`, which
`gui_libs` already owns, so that one is a depends, not a bundle.)

- **`gui_libs`** already owns libX11, libX11-xcb, libXau, libdbus-1, libepoxy,
  libpixman-1, libfreetype and 9 of the `libxcb-*` extensions -> declared as a
  `depends`.
- **`mesa3d_libs`** already owns `libdrm.so.2` and `libxshmfence.so.1` at the
  same `lib64/` path this package would install to. Declared as a `depends`
  rather than duplicated -- two packages owning one path is a real install
  hazard -- and it has the side benefit of giving the nested server a genuine
  Mesa vendor side for GLX. It is non-optional already, so this adds no weight.
- **GLVND stays host-provided.** `libGL.so.1` / `libGLX.so.0` /
  `libGLdispatch.so.0` are NEEDED but must never be bundled (see AGENTS.md).
  `tests/prebuilt-binaries` skips the exec probe when the host lacks them.

The build script re-derives this closure with `objdump -p` on every run and
**fails** on any NEEDED soname not covered by the bundle, a declared dependency,
or the EL8-base allowlist. Without that guard a new upstream dep would ship
green from a build box that happens to have it (the NSS/firefox trap).

**Assumed present, not bundled:** `/usr/share/X11/xkb` (xkeyboard-config) and
`/usr/bin/xkbcomp`, which the server compiles its keymap through at startup.
Present on any host with an X server or GUI stack; without them Xephyr falls
back to a pre-XKB keymap rather than failing. Also the EL8-base set
(libsystemd, libudev, libaudit, libcap-ng, libselinux, libcrypto, libgcrypt).

### `xdesk` (RETIRED 2026-10-23 -- build history only)

Not shipped: `build/xephyr/xdesk`, `payload/<platform>/bin/xdesk.bz2`, the
`tests/install-xdesk` gate, and the `xdesk` entry in the `xephyr` package are
removed. The notes below describe the launcher that shipped before that date.

`xdesk [-s WxH] [-f] [-d :N] [--no-dbus] [--no-auth] [-k] [-- command...]`.
Picks a free display, starts Xephyr, runs the session, tears the server down.
With no command it tries `$XDESK_SESSION` then autodetects
(`xfce4-session startxfce4 mate-session startlxqt fluxbox icewm openbox i3 dwm twm`).

Three things in it are load-bearing:

1. **MIT-MAGIC-COOKIE auth by default.** A unix-socket X server is *not*
   access-controlled: on a shared farm node any other user could connect to the
   nested display and read its keystrokes. `xdesk` mints a cookie into a private
   state dir under writable `$XDG_RUNTIME_DIR`, writable `$TMPDIR`, or `/tmp`,
   then exports that private dir as `XDG_RUNTIME_DIR` plus `XAUTHORITY`. It
   warns loudly if `xauth`/`mcookie` are missing rather than silently running open.
   `--no-auth` exists for debugging only.
2. **Readiness waits on the right fact.** The first version waited for
   `/tmp/.X11-unix/X$N` to appear and timed out against a perfectly healthy
   server: when `/tmp/.X11-unix` has the wrong mode (WSLg mounts it 0755, and
   hardened hosts do the same) Xephyr logs `failed to create listener for unix`
   and binds **only** the Linux abstract socket. Clients connect through it
   fine. `server_ready()` therefore accepts either the filesystem socket or
   `@/tmp/.X11-unix/X$N` in `/proc/net/unix`; display selection checks both too.
3. **One session bus.** `dbus-launch --exit-with-session` wraps the session,
   except for `start*` launchers (`startxfce4` runs `dbus-launch` itself; a
   second bus would strand half the session's services on the wrong one).

It also warns when the inherited `XDG_RUNTIME_DIR` is not `drwx------`, and
falls back when it is not writable/searchable; read-only `/run/user/$uid`
mounts can appear in constrained test/container sessions.

Two more `xdesk` rules worth recording:

- **`-k/--keep` does not remove the state dir holding the cookie.** An X server
  whose auth file is gone before any client connects applies no access control
  at all -- verified: a cookie-less connection succeeds against a kept server
  whose state dir was deleted. The kept server also inherits xdesk's
  stdout/stderr, so a caller reading xdesk's output through a pipe or `$(...)`
  blocks until the server itself exits; redirect to a file when combining
  `--keep` with output capture.
- **The nested session is forced onto X11 toolkits.** `xdesk` unsets
  `WAYLAND_DISPLAY` and exports `GDK_BACKEND=x11` / `QT_QPA_PLATFORM=xcb` so
  GTK/Qt clients cannot escape to the outer compositor. Without it this repo's
  own guidance to set `QT_QPA_PLATFORM=wayland` on WSLg would send every Qt app
  in the nest to the outer desktop.
- **`-s WxH` is authoritative; do not pass `-resizeable`.** Xephyr honors
  `-screen` only while the window is fixed-size. With `-resizeable` the window
  manager owns the size and assigns it on map (KWin window rules / Plasma Zones
  / any tiling WM), Xephyr's root follows the frame, and an explicit
  `-s 640x480` silently lands at whatever the WM places. Verified on KWin:
  `-screen 640x480 -resizeable` reported 1720x1366; `-screen 640x480` reported
  exactly 640x480. `tests/install-xdesk` asserts the requested size, so this
  regression makes the gate red on any WM-managed host.

### Keyboard grabs -- expect them, they are not a defect

Three layers grab before the nested server sees anything: the local OS and
remote-desktop client (Alt+Tab, the NoMachine magic key `Ctrl+Alt+0`), then the
**outer** desktop's own passive grabs (Super, Super+\*, Alt+Tab, Ctrl+Alt+arrows,
Print). Inside the Xephyr window, **Ctrl+Shift** toggles a full keyboard/pointer
grab, which outranks those passive grabs and routes them into the nested
session. Bind nested WM shortcuts to **Ctrl+Alt+letter** to avoid the collision
outright; do not use Super (outer WM owns it) or Ctrl+Shift (that is the toggle).

### Verified

Nested full XFCE 4.16 session on an EL8 box: `_NET_WM_NAME = "Xfwm4"`, panel,
xfdesktop, Thunar, xfsettingsd, power-manager, clean Logout. `xfwm4` warns
`Unsupported GL renderer (llvmpipe)` and falls back from compositing -- expected
with software GL.

**Nested GNOME does not work, and it is not Xephyr's fault.** `gnome-session`
starts, and every `gsd-*` daemon plus ibus/yelp connect, but `gnome-shell` 3.32
exits with `TypeError: this._userProxy.Display is null` in
`loginManager.js:getCurrentSessionProxy` -- it asks logind for the user's
graphical session and gets nothing on a host where none is registered. No GL
error is involved. Use a WM or a non-GNOME session inside the nest.

**No `build/farm-versions` entry**, on purpose: X servers of this vintage take
single-dash options only, `-version` is unrecognized, and the stripped binary
carries no version string, so every strategy would report a permanent gap. The
version lives in `packages.json` and is enforced against the RPM NVR by
`--tag`.

**Smoke:** `Xephyr -help` (exit 0, no parent display needed), wired into
`PROBE_FLAGS` in `tests/prebuilt-binaries` --
`--version` exits 1 with `Unrecognized option`, which would score red.

`tests/prebuilt-binaries` also gained a general fix here: a **wrapper** script
cannot be ldd-checked, so `bin/Xephyr` was exec-probed in the GL-less container
and returned 127 for a package that was fine, while `bin/Xephyr.bin` skipped
correctly. The loop now resolves a non-ELF `bin/<name>` to its `bin/<name>.bin`
sibling (a repo-wide convention) for the host-`.so` skip decision only -- when
anything is missing that is *not* host-required it still falls through to the
normal exec probe, so the change can only add skips, never mask a real failure.

`tests/install-xdesk` was deleted with the launcher (2026-10-23). Xephyr's only
automated coverage is the `-help` probe in `tests/prebuilt-binaries`; a nested
session is a manual check now.

## htop / rsync / xsel / xclip / yank / yara -- small C tools (EL8 source builds)

These five shipped for months with **no build script and no note here**, which
this file's own mandate forbids. Each bump therefore meant re-deriving the
procedure from scratch; the 2026-08-04 sweep did exactly that and wrote it down.
`xclip` joined 2026-09-22 through the same script and is documented here with
them.

**Build:** `build/build-simple-c.sh --tool <name> --tag <version> --src <tarball>`

**One exception: `yara` is not a shipped package.** It is the engine for
`build/scan-for-malware` (the rules live beside it under `build/yara/`), so the
script writes it to `build/yara/` — export-ignored, git-tracked for the dev box,
never in a release tarball, the installer, or the registry — and stamps
`build/yara/version.txt`. No payload manifest step applies to it.

One script, five recipes, because the configure flags genuinely differ. What is
shared is the packaging contract every loadout binary owes: `strip` ->
`patchelf --set-rpath '$ORIGIN/../lib64:$ORIGIN/../lib'` -> `bzip2`, plus a hard
check that the result needs nothing newer than EL8's **glibc 2.28**. That last
check is not ceremony -- an upstream prebuilt for three of the tools bumped in
the same sweep needed glibc 2.34/2.35/2.39 and would have installed cleanly on
the build box while being dead on a stock farm node.

Per-tool notes, and why each flag is there:

| tool | configure | why |
|---|---|---|
| `yara` | `./bootstrap.sh && ./configure --disable-magic --disable-cuckoo --with-crypto --disable-shared`, with a static libcrypto from the pinned OpenSSL tarball | the magic and cuckoo modules need libmagic and jansson, which the loadout does not bundle and EL8 does not guarantee. Crypto is required: the rules import `hash` and use pe signature fields. Until 2026-12-26 it was built `--without-crypto`, could not compile the rules, and exited 1 without scanning; the scan script read that as CLEAN. The build now compiles the shipped rules as a check. |
| `rsync` | `./configure --disable-md2man` | skips the man-page toolchain. Do **not** disable xxhash/lz4/zstd: `packages.json` ships `libxxhash.so.0` for rsync, and the rest are EL8 base. |
| `htop` | `./autogen.sh && ./configure --disable-unicode --enable-static=no` | dynamic against the bundled ncurses. |
| `xsel` | `./autogen.sh \|\| autoreconf -fi; ./configure` | upstream's `missing` script is older than the host automake, which prints a warning and is harmless. |
| `xclip` | `./bootstrap; ./configure` | GitHub tags ship `configure.ac` + `bootstrap` only (no generated `configure`), so `bootstrap` -> `autoreconf -i` runs first. Needs `libX11-devel` + `libXmu-devel` at build time, both in the image. |
| `yank` | plain `make` | no configure; pure C, `libc` only. |

Verified NEEDED sets at the 2026-08-04 versions (yara 4.5.8, rsync 3.4.4,
htop 3.5.2, xsel 1.2.1, yank 1.4.0):

- `yank` -- `libc` only (max symbol GLIBC_2.3)
- `xsel` -- `libX11`, `libc` (GLIBC_2.14); libX11 comes from `gui_libs`
- `xclip` -- `libXmu`, `libX11`, `libc` (GLIBC_2.14); both X libs come from
  `gui_libs`, so the registry entry carries `depends: [gui_libs]`
- `yara` -- `libm`, `libpthread`, `libc` (GLIBC_2.17)
- `htop` -- `libcap`, `libncurses`, `libtinfo`, `libdl`, `libm`, `libc` (GLIBC_2.17)
- `rsync` -- `libacl`, `libpopt`, `liblz4`, `libzstd`, `libxxhash`, `libcrypto`, `libc` (GLIBC_2.14)

`libpopt`, `liblz4`, `libzstd`, `libcrypto` and `libacl` are EL8 base and are
deliberately not bundled; only `libxxhash.so.0` is, because EL8 has no system
xxhash.

xclip (0.13, 2026-09-22) ships one binary from `github.com/astrand/xclip` tag
`0.13` (`https://github.com/astrand/xclip/archive/refs/tags/0.13.tar.gz`,
sha256 `ca5b8804e3c910a66423a882d79bf3c9450b875ac8528791fb60ec9de667f758`).
Note `--version`/`-V`/`--help` are read as input FILENAMEs by xclip and exit 1;
`-version` is the real flag, so `tests/prebuilt-binaries` pins
`PROBE_FLAGS["xclip"] = [["-version"]]`. The build stamps the registry version
through the same `python3.15 -` block as the other five -- run it with
`/repo/.loadout-bootstrap/bin` on PATH inside the container (the EL8 image has
no system 3.14). Member of `@gui-suite` next to xsel, `farm-versions` entry uses
`-version`.

## lua-language-server 3.19.0 -- LSP server for Lua (upstream linux-x64 prebuilt)

**This note exists because the package had none.** It was bundled with no build
script and no entry here, so nothing recorded where its payload came from or how
to refresh it -- the same provenance gap liberty-filter, tmux-path-store and the
five small C tools had. If you bundle a binary by hand, write the script in the
same change.

**Build:** `build/build-lua-language-server.sh --tag 3.19.0`

**Tag format is a BARE version, no leading `v`** -- that is upstream's convention
(github.com/LuaLS/lua-language-server/releases). The script rejects a `v` prefix
rather than silently 404ing on the asset URL.

**NOT a source build.** Upstream's `lua-language-server-<tag>-linux-x64.tar.gz`
has an ELF floor of `GLIBC_2.17`, comfortably under EL8's 2.28, so the prebuilt
is usable as-is. The script **asserts** that instead of assuming it: a future
release built against a newer toolchain would install cleanly on this box and be
dead on a stock farm node. That is not hypothetical -- the same check rejected
`bottom` (2.34), `fresh` (2.35), `tree-sitter` (2.39 at 0.26.11, 2.35 at
0.26.12) and `htop`, each of which had to become an EL8 source build.

**Packaging shape -- TWO artifacts that must stay in sync:**

| artifact | contents |
|---|---|
| `bin/lua-language-server.bz2` | POSIX-sh wrapper |
| `runtime/lua-language-server.tar.bz2` | `./share/lua-language-server/` tree |

The server is **not a lone binary**: it needs `main.lua`, `meta/`, `script/` and
`locale/` beside it and resolves them relative to its own path. So the real ELF
lives at `share/lua-language-server/bin/lua-language-server` and the wrapper
execs it from there, deriving its prefix from its own installed location so that
`--dest-dir` and shared-tree installs work with no build-time prefix baked in.
The registry `sentinel` is that inner binary, not the wrapper.

**No RPATH and nothing bundled.** The ELF NEEDs only glibc components
(`libc`, `libm`, `libpthread`, `libdl`, `ld-linux`), which are never bundled --
they must match the host `ld.so` exactly. The script fails on any other NEEDED
entry rather than letting a new shared-library dependency be discovered by a
user at runtime.

**Smoke:** run the WRAPPER, not the inner ELF -- `lua-language-server --version`
should print the bare version (`3.19.0`). Running the inner binary directly would
pass even if the wrapper's relative path were wrong.


## ty / mlr -- upstream single-binary prebuilt imports

**Build:** `build/build-prebuilt-bin.sh --tool ty --tag 0.0.70`
and `build/build-prebuilt-bin.sh --tool mlr --tag v6.21.0`.

> **`ty` bumps freely now.** It is a Rust tool, but the crate store and its
> `rust-tool-locks.txt` / `verify-crate-store --check-policy` coupling were
> retired 2026-10-08 (offline Rust development on farm nodes was aspirational).
> `mlr` is Go and was never in the store. Both are plain prebuilt downloads.

**This note exists because both packages had none.** `ty` and `mlr` were each
bundled with no build script and no entry here, so nothing recorded where their
payload came from or how to refresh it — the same provenance gap
`lua-language-server`, `liberty-filter`, `tmux-path-store` and the five small C
tools each had. Multi-tool via `--tool`, following `build-simple-c.sh`.

Neither is a source build: upstream ships x86_64 binaries below EL8's glibc
2.28 floor (`ty` GLIBC_2.17; `mlr` is fully static). The script **asserts** that
rather than assuming it — a release built against a newer toolchain would
install cleanly here and be dead on a farm node, which is how `tree-sitter`,
`bottom` and `fresh` got rejected.

Three things worth not rediscovering:

- **Tag format differs per tool.** `ty` uses a bare version (`0.0.70`), miller
  uses a leading `v` (`v6.21.0`). The registry version is derived by stripping
  the `v`.
- **The binary name and the registry key are not the same for miller**: the
  binary is `mlr`, the `packages.json` key is `miller`. `loadout_package_bin`
  takes the binary name, `loadout_stamp_version` takes the registry key —
  passing the wrong one fails with a bare `KeyError`.
- **`loadout_package_bin` aborts on a static binary.** It always runs
  `patchelf --set-rpath`, which dies with `cannot find section '.dynamic'` on
  static Go binaries like `mlr`. Those take `strip` → `bzip2` with no patchelf
  and no RPATH — they load nothing. The script branches on an empty NEEDED set.

**Smoke is functional, not `--version`.** A type checker that silently passes
everything, or a data processor that emits nothing, both sail through a version
probe. `ty` is given a file with a genuine type error and must report it; `mlr`
must round-trip CSV to JSON. `ty` also publishes a sibling `.sha256` for its
release asset and the script verifies against it; miller publishes none, so the
script prints the hash it computed instead.


## spice-netlist-ls 0.3.0 -- SPICE netlist formatter + linter + LSP (upstream prebuilt, first-party)

**Build:** `build/build-prebuilt-bin.sh --tool spice-netlist-ls --tag v0.3.0`

First-party (smprather), MIT. `gofmt` for SPICE netlists: an opinionated
formatter, linter, and LSP server for the classic SPICE circuit-simulation
netlist format with pluggable dialects (HSPICE, NGSPICE, Spectre-SPICE, LTspice).
Member of `@eda`. Complements the bundled simulators (ngspice/iverilog/verilator)
by formatting+linting the decks they consume.

**Two binaries in one archive.** Upstream's `spice-netlist-ls-x86_64-unknown-linux-musl.tar.xz`
carries both `spicefmt` (the CLI formatter+linter) and `spice-netlist-ls` (the
LSP server). This is the first multi-binary prebuilt the import script handles:
the static-packaging branch was refactored to package each binary under its own
name (`_pkg_static_bin` helper) so a multi-binary tool does not clobber itself.
Both are static-pie musl — no NEEDED, no GLIBC symbols, no patchelf, no RPATH.
`strip` → `bzip2` only, same as `mlr`.

**`.tar.xz` not `.tar.gz`.** The extraction line now falls back to `tar xJf`
when `tar xzf` fails, so xz-compressed release archives work without a separate
code path per tool.

**Version probe is on the CLI binary, not the LSP.** `spicefmt --version`
prints `spicefmt 0.3.0`; `spice-netlist-ls` is an LSP server with no `--version`
or `--help` (bare invocation prints `Error: disconnected channel` and exits
nonzero). The script's version-assertion case branches on `spice-netlist-ls`
and probes `spicefmt`; the `tests/prebuilt-binaries` exec probe lists
`spice-netlist-ls` in `NO_EXEC`, so the generic `--version` loop does not flag
it as a failure. The dedicated LSP smoke drives initialize/initialized/shutdown/
exit over stdio and requires the server capabilities response. The CLI smoke
still covers formatter/linter behaviour.

**Functional smoke (in the import script and in `tests/prebuilt-binaries`).**
Four checks, each catching a distinct silent-failure class:
1. **Format:** a netlist with `R1 1 0   1k` (extra spaces) must come out as
   `R1 1 0 1k` — a formatter that passes input through unchanged sails a
   `--version` probe.
2. **Lint:** a deck with `X1 a b sub` (no matching `.subckt sub`) must report
   `undefined-subckt` — a linter that no-ops is the same hazard.
3. **Idempotency:** `spicefmt | spicefmt` is a fixed point — the formatter
   invariant. A non-idempotent formatter would destabilise every save.
4. **LSP startup:** `spice-netlist-ls` must answer a minimal stdio LSP session
   (`initialize` → `initialized` → `shutdown` → `exit`) with
   `definitionProvider` and `documentFormattingProvider` capabilities. This
   catches a corrupt/wrong-arch LSP binary that the sibling CLI cannot cover.

**Editor wiring.** `envs/nvim/lsp/spice_netlist_ls.lua` (added to
`vim.lsp.enable` in `init.lua`) — `cmd = {"spice-netlist-ls"}`, filetypes
`{spice, cir, scs, subckt}`. nvim's builtin `filetype.lua` maps `.sp`/`.scs`/
`.cir` → `spice` already; `.subckt` is not in its table, so the lsp config
calls `vim.filetype.add({ extension = { subckt = "spice" } })` (runs at config
time, before buffers load). Format-on-save is central: conform.nvim's
`BufWritePre` autocmd in `init.lua` falls back to the LSP server's
`textDocument/formatting` when no conform formatter is registered for the
filetype — no per-ft autocmd needed. Helix: `envs/helix/languages.toml`
registers a `[language-server.spice-netlist-ls]` + a `[[language]] name = "spice"`
block (helix has no built-in spice language, so this adds one rather than
replacing a default).

**`--dialect` / `spicefmt.toml` / `.scs` segmentation.** Dialect is
auto-detected per file (`.control`/`.csparam` → ngspice; `.alter`/`.protect`
→ hspice; `//` comments/paren nodes → spectre; etc), overridable with
`--dialect` or a `spicefmt.toml`. A `.scs` file with `simulator lang=spice` /
`simulator lang=spectre` directives gets per-section dialect routing — each
section is parsed under the dialect its directive selects. This is internal to
the tool; the loadout package does nothing special for it.


## yosys 0.68 -- RTL synthesis (EL8 SOURCE build)

**Build:** `build/build-yosys.sh --tag v0.68`
(ISC licence; upstream publishes **source only** -- no prebuilt binaries --
tarball at `https://github.com/YosysHQ/yosys/releases/download/v0.68/yosys.tar.gz`).

Yosys is the standard open-source RTL **synthesis** tool. It complements the
simulators already bundled: `iverilog` (event simulation) and `verilator`
(lint / C++ model generation). Member of the `@eda` group.

### What ships, and the one thing that does not

Shipped: `yosys`, `yosys-abc`, `yosys-config`, `yosys-filterlib`,
`yosys-smtbmc`, plus the `share/yosys/` techlib tree.

**`yosys-witness` is deliberately NOT shipped.** It is a Python script that does
`import click` at module scope, and click is not present on a stock EL8 system
python -- on an air-gapped farm node it cannot even print its help, it dies with
`ModuleNotFoundError`. Shipping a binary guaranteed to crash is worse than
omitting it (the same call this repo makes for `verilator_bin_dbg`). It was
caught by the Tier 3 clean-container gate, not on the dev box. `yosys-smtbmc`
IS shipped and works: it imports only stdlib plus its own siblings `smtio` and
`ywio`. If `yosys-witness` is ever wanted, the fix is to bundle click for the
system python or reroute the script at portable-python -- **not** to relax the
probe.

### Two binaries need probe metadata, and neither is a defect

- **`yosys-abc`** is ABC with its own CLI. It rejects `--version`/`--help` with
  `unknown option` and takes `-c <cmd>`/`-q <cmd>` instead, so its probe is
  `-c quit`, which exits 0.
- **`yosys-filterlib`** has NO zero-exit invocation at all, so it needs an
  `EXPECT_NONZERO` pin: every flag is read as a rules-file *path*, so `--help`
  fails to open it and prints the usage banner (exit 1) -- and that banner is
  what proves the binary ran. **Do not pin the bare invocation instead**: with
  no arguments it reads the liberty file from **stdin**, which yields a
  different message (`No entries found in liberty file.`) and would block on a
  tty.

### EL8 fit: nothing new to bundle

| check | value |
|---|---|
| max glibc symbol | **GLIBC_2.27** (EL8 provides 2.28) |
| max libstdc++ | **GLIBCXX_3.4.22** (EL8 provides 3.4.25) |
| NEEDED | `libdl.so.2`, `libffi.so.6`, `libz.so.1`, `libtcl8.6.so`, `libedit.so.0`, `libpthread.so.0`, `libstdc++.so.6`, `libm.so.6`, `libgcc_s.so.1`, `libc.so.6` -- `libz`/`libtcl8.6`/`libedit` already in `lib64/`, `libffi.so.6` is EL8 base, the rest are glibc/libstdc++/libgcc_s never bundled by policy |
| payload | 76 MB installed -> 69 MB stripped -> **~22.7 MB** bz2 |

C++20 did **not** push GLIBCXX over EL8's ceiling, so no `-static-libstdc++`
trick is needed (verilator needs one; this does not). **Nothing new is
bundled.** Everything else on EL8 already satisfies Yosys: cmake 4.3.2 (needs
3.28), flex 2.6.1 (needs 2.6), python 3.14 (needs 3.7), and gcc-toolset-14 for
the required **C++20**.

### bison is the only gap -- and it is a BUILD-time gap, not a runtime one

Yosys requires bison >= 3.6; EL8 ships **3.0.4**. The build script builds
**bison 3.8.2** into a temp prefix and prepends it to PATH. Stress that bison
is a **build-time tool only -- it generates the parser and is never packaged or
shipped.** Contrast this with OpenROAD, which was scoped and rejected for EL8
because EIGHT of its *runtime* dependencies are below floor (Boost 1.89 vs
EL8's 1.66, CMake 3.31, SWIG 4.3, spdlog 1.15, Eigen 3.4, OR-Tools 9.14, LEMON
1.3.1, CUDD 3.0). A build-time gap is cheap; a runtime dependency stack is a
project.

### Three traps not in any upstream doc

1. **The release tarball extracts FLAT** -- no top-level directory. Extract
   into an empty dir. A `cd $(find -maxdepth 1 -type d | head -1)` after
   extraction lands in a random subdirectory and fails.
2. **v0.68 moved to CMake.** There is no top-level Makefile and the old
   `make config-gcc` incantation is gone. Any older note or blog post saying
   otherwise is stale.
3. **`abc/` is vendored in the tarball** (47 MB). Older Yosys fetched ABC from
   git during the build, which would have made an offline/reproducible build
   much harder. Do not "clean up" by removing it.

### `yosys` relocates; `yosys-config` does not

**`yosys` itself relocates correctly** -- verified by copying the tree, hiding
the original, and synthesizing successfully from the copy. It resolves
`share/yosys` from its own location, so it needs **no wrapper**.

Installed artifacts: `yosys`, `yosys-abc`, `yosys-config`, `yosys-filterlib`,
`yosys-smtbmc`, `yosys-witness`, plus a `share/yosys/` data tree (techlibs).

**`bin/yosys-config` is the exception and needs a repo-owned replacement**
(`build/yosys/yosys-config`), for TWO reasons:

1. upstream generates it with the build prefix baked in at 5+ places, and
2. it reports `--cxx` as `/opt/rh/gcc-toolset-14/root/usr/bin/c++` -- a path
   that exists only on the build box. A user compiling a Yosys plugin on a
   farm node needs their own `g++`, so the replacement reports `${CXX:-g++}`.

This is the same idiom as `build/iverilog/iverilog-vpi` -- a shell script has
no `/proc/self/exe` trick, so it derives its prefix from `$0`.

### Smoke: `-V` is not enough -- SYNTHESIZE from a relocated copy

`yosys -V` prints a version banner from an install whose `share/yosys` techlib
tree is missing, so the packaging smoke actually **SYNTHESIZES**
`build/yosys/smoke.v` (a 4-bit adder) with `write_json` and requires a
non-empty `cells` object back. The build script runs that smoke against a
**RELOCATED copy with the original build prefix moved away** -- running a
copy while the original still exists proves nothing, because a binary that
silently fell back to the build prefix would pass. Note that this exact
false-green is what bit the `iverilog` packaging (see its section).

### `yosys` is a WRAPPER, and `-y` is why (added 2026-09-22)

`bin/yosys` used to be the raw ELF and it needed no wrapper -- true for
synthesis, false for LibreLane. Every shipped LibreLane flow runs its first two
stages (`Yosys.JsonHeader`, `Yosys.Synthesis`) as `yosys -y <script.py>`, and
`-y` is compile-time-gated in `kernel/driver.cc`: it is registered ONLY under
`YOSYS_ENABLE_PYTHON`, i.e. `-DYOSYS_WITH_PYTHON=ON`. The EL8 build enables
Python in a separate module build, so the native executable alone would exit with
`Error parsing options: Option 'y' does not exist`.

So the tree now ships a wrapper, the same arrangement as wezterm/expect/octave:

| path | what it is |
|---|---|
| `bin/yosys` | the wrapper: `${0%/*}/yosys.bin` unless `-y` is used |
| `bin/yosys.bin` | the real Yosys ELF (this build) |
| `lib/yosys-pyosys/pyosys/{__init__.py,libyosys.so}` | Pyosys module built for portable-python 3.15 |
| `lib/yosys-pyosys/click/` | vendored click (the pyosys scripts are click CLIs) |

On `-y SCRIPT` the wrapper execs `<prefix>/bin/python3.15 SCRIPT "$@"` with
`PYTHONPATH=<prefix>/lib/yosys-pyosys` **prepended** -- prepended because
LibreLane sets `PYTHONPATH` to its own `scripts/pyosys` dir and those sibling
imports must keep resolving. `/proc/self/exe` then points at the prefix's
`python3.15`, so `libyosys` finds the ALREADY-INSTALLED `share/yosys` and
`yosys-abc`. The module ships its two import files and a symlink to the
installed `yosys-abc`.

`build-yosys.sh` builds Pyosys from the Yosys source tree in the EL8
container. CMake uses the bundled Python 3.15 development prefix and a
build-time environment with `pybind11` and `cxxheaderparser`. The script verifies
the module by importing it under the bundled interpreter before stamping the
cache or packaging. The upstream CPython 3.14 wheel is incompatible with this
interpreter and has been removed from the payload wheelhouse.

Both trees ride in the ONE runtime archive the registry declares
(`archive` is a single field, so a second archive has nowhere to be listed):
`tar cjf runtime/yosys.tar.bz2 -C "$INST" ./share ./lib`, with
`remove_before_extract` carrying one entry per top-level tree
(`share/yosys`, `lib/yosys-pyosys`).

The relocation smoke gained a `-y` leg alongside the synthesise leg: a script
using the exact API the LibreLane scripts use (`Design()`,
`run_pass("read_verilog ...")`, `run_pass("synth")`, `run_pass("stat")`,
reading `ys.Globals.yosys_version_str`), run from the relocated copy. This is
the load-bearing smoke: the Tcl/synthesis path cannot catch a broken `-y`, and
a broken `-y` is invisible until stage 5 of an 80-stage flow.


## sby (SymbiYosys, commit-pinned) + z3 5.1.0.0 -- formal verification

**Build:** `build/build-sby.sh --tag <commit>` (one script stages BOTH
artifacts; z3 is sby's solver here, though the `z3` package is usable
standalone). Added 2026-09-11, member of `@eda`.

**No stable release exists** -- no GitHub releases, no PyPI, only yosys-compat
tags (latest `yosys-0.47`; we ship Yosys 0.68). So `--tag` takes the pinned
COMMIT HASH (strace-ui precedent), version-stamped as the 7-char short hash
with a `pin_reason` in packages.json. The build's prove smoke is the
compatibility proof for the pin: sby tracks Yosys main, and a mismatch fails
there, not on a user's box.

**sby is pure Python** (`sbysrc/sby*.py`; `extern/launcher.c` is Windows-only,
no Linux build needed). Install replicates `make install` seds with a
relocatable layout: all sources in `share/sby/` (runtime/sby.tar.bz2),
`bin/sby` sh wrapper deriving prefix from `$0` and exec'ing
`<prefix>/bin/python3.15` (hard dep on portable-python, PATH fallback).
`##yosys-sys-path##` becomes a no-op (siblings are already on sys.path[0]);
`##yosys-release-version##` records the pin.

**click is vendored** (`sby_core` imports it; portable-python is minimal and
must stay that way). Copied -- package AND dist-info, because click 8.4
resolves `__version__` via importlib.metadata -- out of the already-vendored
`click-8.4.2` wheelhouse wheel into `share/sby/`. Pure Python, no deps. Bump
with the wheelhouse and re-verify.

**z3 from the official wheel, no EL8 C++ build.** `z3-solver 5.1.0.0`
`manylinux_2_27` carries `data/bin/z3`, a self-contained 25 MB ELF (NEEDED is
system libs only, no libz3.so -- only `bin/z3.bz2` ships). Pinned by version +
sha256 in the script. Verified by readelf: max GLIBC_2.26 (<= EL8 2.28), max
GLIBCXX_3.4.22 (<= EL8 libstdc++ 3.4.25) -- hard-fails the build otherwise.
Stripped + RPATH `$ORIGIN/../lib64` like every ELF (harmless; it needs only
system libs).

**yosys needed a `libs` fix to make `install sby` work standalone.**
`yosys` declared no `libs` and free-rode on `@shared` for `libffi.so.6`,
`libz.so.1`, `libtcl8.6.so`, `libedit.so.0` -- a minimal `install yosys`
died with `libffi.so.6: cannot open shared object file` on newer hosts
(CachyOS has no .so.6). All four are bundled (gui_libs/clang/expect stems);
yosys now claims them explicitly. No-op for `@shared` (already installed
there), broken-to-working for minimal installs.

**Smoke: `--help` proves nothing -- PROVE from a staged tree.** The build
stages repo Yosys 0.68 (bins + runtime to a temp prefix; the build image has
no yosys), then discharges a real assertion (`sby -f demo.sby`, smtbmc+z3)
and requires `DONE (PASS`. The demo is a 2-bit counter asserting `cnt <= 3`
-- holds from ANY start state (arbitrary initial values included), so both
basecase and induction must pass. An earlier self-checking demo (`y ==
$past(a)`) correctly FAILED from arbitrary start; that proved the flow finds
real bugs but is the wrong shape for a PASS gate. Yosys 0.68 requires options
before files (`read -formal -D FORMAL demo.v`, not `demo.v -D FORMAL`).

Build gotchas hit while packaging (do not reintroduce):
- `rm -rf` the directory the shell is sitting in, then `tar -C` fails with
  `Cannot getcwd` -- `cd /` before cleanup.
- `export PATH=...` REPLACING instead of prepending drops the bootstrap
  python3.15; the sby wrapper then falls back to system python3.6, which dies
  on `from __future__ import annotations` (3.7+). Always prepend.
- `tar` the runtime archive from `$STAGE`, not from a deleted CWD (same bug).


## bitwuzla 0.9.1 -- SMT solver (EL8 SOURCE build)

**Build:** `build/build-bitwuzla.sh --tag 0.9.1`. Added 2026-09-12, member of
`@eda`; a plain single ELF (no wrapper, no runtime tree). The third solver in
the payload beside z3; sby drives it via `smtbmc bitwuzla` with zero changes
(yosys-smtbmc's `smtio.py` has implemented the engine since 0.3 and detects
support by `--lang` in `--help`).

**Why source, not the official zip.** Upstream ships
`Bitwuzla-Linux-x86_64-static.zip`, but "static" means its own deps only: the
binary still NEEDs host `libgmp.so.10`/`libmpfr.so.6` and is built on modern
Ubuntu -- max GLIBC_2.38 / GLIBCXX_3.4.32, dead on EL8.

**Why GMP/MPFR are built from source.** bitwuzla >= 0.9.0 requires
GMP >= 6.3 and MPFR >= 4.2.1 (0.9.0 removed the GMP fallback subproject).
EL8 has gmp 6.1.2 / mpfr 3.1.6 and no newer package in any repo. The script
downloads `gmp-6.3.0.tar.xz` + `mpfr-4.2.2.tar.xz`, builds them
`--disable-shared --enable-static --with-pic` into a private prefix, and links
them statically. Shipped NEEDED is therefore exactly
`libstdc++.so.6, libgcc_s.so.1, libm.so.6, libpthread.so.0, libc.so.6` --
verified by an allowlist in the script and asserted by build/farm-versions
like every other bin.

**The one patch.** `src/main/meson.build` adds `-static` to the executable
link when `default_library=static` (upstream wants a fully static binary on
Linux; CI builds it that way). EL8 cannot supply static libc/libstdc++ under
this repo's policy (host always supplies both; never bundle or static-link
them), so the script removes that single `link_args += ['-static']` line with
an assertion that the target text exists. Everything else is upstream's
default: `-Ddefault_library=static -Dcadical=true` (CaDiCaL comes from the
meson subproject wrap; Kissat is off by default upstream and we keep it off),
`-Dtesting=disabled -Dpython=false -Ddocs=false`. `default_library=static`
also sets `static: true` on the gmp/mpfr pkg-config lookups, which is what
resolves our private `.a` files via PKG_CONFIG_PATH.

**Base gcc 8.5.0 is enough -- do NOT enable gcc-toolset-14.** The codebase is
C++17; base gcc compiles it cleanly (measured, not guessed). GMP/MPFR are C.
Out: GLIBC_2.14 / GLIBCXX_3.4.22, both checked as hard gates. gcc-toolset-14
would raise the GLIBCXX floor for no benefit.

**Meson >= 0.64 is a build-prereq baked into the image.** EL8 powertools ships
meson 0.58.2 and bitwuzla's `meson.build` rejects it. `build/Dockerfile`
installs meson 1.11.1 via `python3.12 -m pip` (python3.12 is in the base image
already); `/usr/local/bin` precedes `/usr/bin` on PATH so it shadows nothing
that matters. This follows the grand-image rule -- the next rebuild must not
`dnf install` anything mid-build.

**Build gotchas.**
- Upstream's `configure.py` workaround (`patch_mpfr_pc`) is unnecessary when
  you point PKG_CONFIG_PATH at a prefix whose own `mpfr.pc` already carries
  `Requires: gmp` (MPFR's configure emits that when built with `--with-gmp`).
- The upstream tag has no `v` prefix (`0.9.1`); `--version` prints the bare
  version with no program name, so the build asserts exact string equality.
- The build RPATHs the executable at `<build-prefix>/lib64` (meson
  `install_rpath`); the script accepts only the build prefix and
  `loadout_package_bin` overwrites it with the repo default. A future upstream
  change that RPATHs a real runtime dep fails the check loudly.
- Stage smoke is functional (sat model + unsat proof on hand-checkable QF_BV
  plus the `--lang` presence check); `--version` proves nothing. The same
  probe (without `--lang`) lives in `tests/prebuilt-binaries`.


## iverilog 13.0 -- Icarus Verilog simulator (EL8 SOURCE build)

**Build:** `build/build-iverilog.sh --tag v13_0`
(upstream's tag format uses an underscore: `v13_0`, `v12_0`.)

Unlike verilator, which lints and emits a C++ model you then compile, iverilog
is an event simulator you run directly:
`iverilog -o sim.vvp design.v && ./sim.vvp`. It needs no host `g++` at runtime.

### EL8 fit: nothing new to bundle

| check | value |
|---|---|
| max glibc symbol | **GLIBC_2.14** (EL8 provides 2.28) |
| max libstdc++ | **GLIBCXX_3.4.21** (EL8 provides 3.4.25) |
| NEEDED | `libbz2`, `libz`, `libreadline.so.7`, `libtinfo.so.6` -- all already in `lib64/` -- plus glibc/libstdc++/libgcc_s, never bundled by policy |
| payload | 79 MB built -> 6.3 MB stripped -> **2.3 MB** (bins + 1.9 MB runtime archive) |

The script asserts both floors and the NEEDED allowlist rather than assuming
them.

### The compiled-in prefix WINS when it exists -- this is the whole story

The `iverilog` ELF has its code-generator tree (`<build-prefix>/lib/ivl`)
compiled in, and derives it from its own location **only when that path does
not exist**. So the build prefix wins whenever it is still on disk. That is
build-box masking *in reverse*: a clean farm node is fine, and the developer's
own machine is the one that silently breaks, because `/tmp/iverilog-inst-v13_0`
is still sitting there from the build.

It is not cosmetic. iverilog reads `lib/ivl/vvp.conf` for `VVP_EXECUTABLE` and
writes that into the **shebang** of the compiled `.vvp`. Resolving the wrong
`lib/ivl` means every `./sim.vvp` gets a dead interpreter path.

So `bin/iverilog` is a wrapper (`build/iverilog/iverilog`) that derives its
prefix from `$0` and passes **`-B <prefix>/lib/ivl`**, removing the ambiguity.
An explicit user `-B` still wins.

**`vvp` is deliberately NOT wrapped.** It is the interpreter named in that
shebang, and Linux does not honour a shebang pointing at another script, so
`bin/vvp` must stay a real ELF.

### Relocation: one token, one root

Three files embed the build prefix; the two ELFs do not count because of the
`-B` wrapper above. Handling:

- `bin/iverilog-vpi` -- upstream generates it with the prefix baked into
  `CFLAGS`/`LDFLAGS` and its `--install-dir` output. Replaced with
  `build/iverilog/iverilog-vpi`, a repo-owned wrapper deriving its prefix from
  `$0` (the ngspice / pdftotext idiom). This removes one relocation root.
- `lib/ivl/vvp.conf`, `lib/ivl/vvp-s.conf` -- rewritten at build time to the
  standard `/__LOADOUT_RELOC_ROOT__` token, substituted at install time via
  `relocate_token` + `relocate_root: lib/ivl`. Because those two files are now
  the *only* thing needing it, `relocate_root` stays a single path, which is
  all the installer accepts.

The ELFs keep the **real** build prefix as an unused fallback and must never
contain the token -- `relocate_runtime_token()` hard-errors on a token found in
an ELF, by design. The script asserts that separation explicitly.

### Smoke: three things `-V` cannot see

`build/iverilog/smoke.v` is compiled and run, and the check requires
`SMOKE_OK sum=42 acc=42` plus a non-empty VCD. Critically it runs the generated
file **both** ways:

1. `vvp smoke.vvp` -- explicit interpreter, and
2. `./smoke.vvp` -- **the only thing that exercises the shebang**, i.e. the
   relocated `VVP_EXECUTABLE`. A smoke that only does (1) cannot see the bug
   this package exists to avoid.

The build script runs that twice: once with the build prefix **present** (the
hostile case that catches a missing `-B`) and once with it moved away (what a
farm node looks like). `tests/prebuilt-binaries` runs the direct-execution form
against the installed tree.

Two shell traps hit while writing the script, both worth not repeating:
`sort` collates `vvp.conf` vs `vvp-s.conf` differently by locale, so the token
placement assertion needs `LC_ALL=C` on **both** sides; and a trailing
`[ test ] && { ...; }` as the last command in a `while` body makes the loop
return non-zero on the common case, which `set -e` then treats as a build
failure (and an `exit` inside a piped `while` runs in a subshell and would not
have stopped the script anyway).


## markdown-oxide 0.25.12 -- PKM language server (upstream x86_64 prebuilt)

**Build:** `build/build-markdown-oxide.sh --tag v0.25.12`
(leading `v` -- upstream's convention, unlike lua-language-server above).

### Why this package exists

`envs/nvim/lsp/markdown_oxide.lua` had shipped for some time with
`cmd = { 'markdown-oxide' }` and
`root_markers = { '.git', '.obsidian', '.moxide.toml' }`, but it was **dead for
two independent reasons**, and fixing only one changes nothing:

1. the binary was never in the payload, so `cmd` resolved to nothing; and
2. `envs/nvim/lsp/` is the **entire upstream nvim-lspconfig catalogue** (~300
   files, almost all inert). A file being present there does not enable it --
   only the explicit `vim.lsp.enable({...})` list in
   `envs/nvim/lua/global/init.lua` does, and `markdown_oxide` was not in it.

Both are fixed together: this package supplies the binary, and the enable list
now names `markdown_oxide`. Result: wikilinks, backlinks, daily notes and
unresolved-link creation over a plain directory of markdown, on an EL8 farm
node. User-facing docs are `docs/KNOWLEDGE-BASE.md`.

**`marksman` was removed from that enable list in the same change.** It is also
a markdown language server, and it was the mirror-image bug: *enabled but never
bundled*, so on an offline node nvim tried to spawn a binary that does not exist
and failed silently. Leaving both enabled would attach two servers to every
markdown buffer and double completions and go-to-definition results. Helix has
the same trap -- its built-in default for markdown is also `marksman` -- so
`envs/helix/languages.toml` names `markdown-oxide` explicitly, and listing
`language-servers` there replaces the default list rather than appending to it.

### Why Obsidian itself is NOT bundled, and cannot be

Obsidian's terms grant a **"non-sublicensable, non-transferable"** license to
install and execute it **"on machines operated by or for you"**, and separately
forbid the customer to **"distribute or share the Services or Software or make
any of them available for access by third parties"**. Bundling it into
`payload/` and publishing that as a GitHub release is exactly what those clauses
prohibit. Being free for commercial *use* is not permission to *redistribute*.

For the record, it would otherwise have fit: the main `obsidian` ELF floors at
**GLIBC_2.25** against EL8's 2.28, its bundled `.so`s at 2.17, and a plain
129 MB `tar.gz` exists in the GitHub release (it is not listed on the download
page). Only the `obsidian-cli` helper, at **GLIBC_2.34**, would have been dead on
EL8. So if an enterprise agreement ever permits internal redistribution, the
packaging path is a shanghai of that tarball -- not a research project.

Users install Obsidian themselves, under their own acceptance of its terms, and
point it at their own vault; markdown-oxide indexes that same vault from
nvim/helix. **The vault is org content and never belongs in this repo** -- that
is what the unbundled `corp/`/`site/`/`team/`/`project/`/`user/` layers and
`--post-install-hook` are for. The loadout ships tools and config, not content.

### Not a source build

Upstream ships an x86_64 binary that is already EL8-clean:

| check | value |
|---|---|
| max glibc symbol | **GLIBC_2.18** (EL8 provides 2.28) |
| NEEDED | `libgcc_s`, `librt`, `libpthread`, `libm`, `libdl`, `libc` |

Every NEEDED is glibc or `libgcc_s` -- all on the never-bundle list -- so
**nothing ships alongside it**: no `lib64/` additions, no wrapper, no runtime
archive. It is the cheapest package shape in the repo, a lone `kind: bin`.

The script **asserts** both properties rather than assuming them. A future
release built against a newer toolchain would install cleanly on the dev box and
be dead on a stock farm node -- how `tree-sitter` and `bottom` got rejected. If
the glibc assertion ever fires, this becomes an EL8 Rust source build (cargo on
the build host, like the other source-built Rust tools), not a download.

### Smoke: `--version` is not enough

`markdown-oxide --version` exits 0 from a binary that cannot resolve a single
wikilink -- the same false-green shape as gtkwave's converters (exit 255 printing
an error, scored OK) and ngspice with a dead datadir (silent). So
`build/markdown-oxide/lsp-smoke.py` drives the real protocol against a two-note
temp vault with an `.obsidian/` root:

```
initialize -> (skip window/logMessage) -> initialized -> didOpen -> textDocument/definition
```

and requires `[[note-b]]` to resolve to `note-b.md`. Two details that bit while
writing it, both fixed and worth not rediscovering: the server emits
`window/logMessage` **before** the initialize result, so the reader must match on
request **id** rather than taking the first message; and the server is spawned
with `cwd=<vault>`, so the binary path must be made **absolute** or a relative
path silently resolves against the temp vault and vanishes. The smoke was
negative-tested against `/bin/cat` (speaks no LSP) and `/bin/true` (exits
immediately); both fail it.


## tree-sitter 0.26.12 -- CLI (EL8 source build, Rust)

**This note exists because the package had none.** tree-sitter was source-built
for 0.26.11 during the 2026-08-04 sweep with no build script and no entry here,
so the procedure existed nowhere at all.

**Build:** `build/build-tree-sitter.sh --tag v0.26.12`

**Tag carries a leading `v`** -- upstream's convention. The script rejects a bare
version rather than failing obscurely on the clone.

**SOURCE BUILD, and not optional.** Upstream ships a `tree-sitter-linux-x64.gz`
prebuilt, but its glibc floor is far above EL8's 2.28 -- **GLIBC_2.39 at 0.26.11,
GLIBC_2.35 at 0.26.12**. Either would install cleanly on the dev box and be dead
on a stock farm node. That is the build-box masking the floor check exists to
catch, and it is why this must never be "simplified" into a download. The script
re-asserts the floor on every build rather than trusting the toolchain.

**Build host needs cargo, nothing else.** The tool is a normal payload bin: the
`--offline` flag builds against whatever the caller's cargo cache/config
provides. (The rust-tool-locks/crate-store machinery that used to pin this
closure was retired 2026-10-08.)

**Nothing bundled.** Rust static-links its own runtime, so the binary NEEDs only
glibc components plus `libgcc_s.so.1`. The script fails on anything else.

**Packaging:** `strip` -> `patchelf --set-rpath` -> `bzip2`, via
`loadout_package_bin`. That order is load-bearing -- never strip after patchelf.

---

## taplo 0.10.0 -- TOML linter + formatter + language server (upstream x86_64 prebuilt)

**Build:** `build/build-taplo.sh --tag 0.10.0`
(**bare version, no leading `v`** -- upstream's CLI-release convention. The
script rejects a `v`-prefixed tag rather than 404-ing obscurely on the download.)

**Refresh the schema cache separately:** `./build/update taplo-schemas`.
The binary and the schemas move on different clocks -- taplo itself is released
roughly yearly, SchemaStore changes weekly.

### What ships

Two payload artifacts, one registry entry (the `st` / `ngspice` shape: a `bin`
package that also carries a runtime archive):

| artifact | what it is |
|---|---|
| `bin/taplo.bin.bz2` | the upstream ELF, stripped |
| `bin/taplo.bz2` | POSIX-sh wrapper, `build/taplo/taplo` |
| `runtime/taplo-schemas.tar.bz2` | 49 JSON schemas + a catalog, ~388 KiB |

`taplo lint`, `taplo format` and `taplo lsp stdio` are one binary, which is why
this single package covers all three of "lint, format, language server".

### NOT a source build -- and the assertion matters

Upstream's `taplo-linux-x86_64.gz` is **static-pie (musl)**: no `NEEDED`
entries at all, no glibc floor to clear, the same shape as the bundled `biome`.
The script does not assume that -- it asserts it, and **fails if a future
release links dynamically**. A glibc build produced by a newer toolchain would
install cleanly on this box and be dead on a stock farm node (the tree-sitter
and bottom rejection, again), and it would also need an RPATH and a bundling
decision that the current packaging path does not make.

Packaging is therefore `strip` -> `bzip2` with **no patchelf** -- `patchelf
--set-rpath` aborts on a binary with no `.dynamic` section, the same reason the
static Go `mlr` is special-cased in `build-prebuilt-bin.sh`.

### The offline schema cache -- the whole point of the wrapper

taplo validates TOML at two independent levels:

* the **grammar**, compiled into the binary, always available; and
* **JSON Schema**, which knows that `[package] nmae = "x"` is a typo in a
  Cargo.toml. Schemas are resolved through a *catalog*, and upstream's default
  catalogs are `schemastore.org` and `taplo.tamasfe.dev`.

On an air-gapped farm node those are dead -- and **a dead catalog does not
error**. taplo quietly drops to grammar-only checking and exits 0 on a file full
of misspelled keys. That silent degrade is the failure class this repo keeps
getting bitten by (gtkwave's converters, ngspice's dead datadir), so the catalog
is vendored and the wrapper points `taplo lint` at it.

Three constraints shape how, and each was found the hard way:

1. **Catalog URLs must be ABSOLUTE `file://`.** A relative URL is rejected
   outright with `data did not match any variant of untagged enum SchemaCatalog`
   -- the catalog schema declares `format: uri`.
2. **Absolute cannot be baked at build time**, because the prefix varies
   (`$HOME/.local`, a `--dest-dir` staging tree, a shared read-only tree). So
   the shipped catalog carries `/__LOADOUT_RELOC_ROOT__` and the installer
   rewrites it, via the same `relocate_token` / `relocate_root` registry fields
   `modules` and `verilator` use.
3. **`taplo lsp stdio` accepts no catalog flag at all**, so the editors cannot
   use the wrapper's mechanism. They pass catalogs as LSP *client settings*
   instead -- see `envs/nvim/lsp/taplo.lua` and `envs/helix/languages.toml`.
   That is a genuinely separate code path, and it is smoke-tested separately.

The wrapper is deliberately narrow: it injects `--schema-catalog` for `lint`
(and its `check`/`validate` aliases) **only**. `taplo format` accepts no schema
options -- passing one is a hard argument error. Any user-supplied
`--schema` / `--schema-catalog` / `--no-schema` / `--default-schema-catalogs`
wins untouched, which is the escape hatch for a networked box that wants live
schemastore. A missing catalog is not an error; taplo then behaves exactly as
the unwrapped upstream binary.

### Which schemas, and why only those

`build/taplo/fetch-schemas.py` filters schemastore's catalog to entries claiming
a `*.toml` file (113 of them) and then keeps only what comes from **one trust
anchor**:

* `https://www.schemastore.org/...` and `https://json.schemastore.org/...`
* `https://raw.githubusercontent.com/SchemaStore/schemastore/...` -- the SAME
  upstream by repo path, and **not a loophole**: pyproject.toml, uv.toml and
  hatch.toml live only under that form and are three of the most valuable
  schemas in the set.
* plus a one-entry allowlist: `starship.rs`, for a tool this repo bundles and
  whose schema it already vendors at `envs/starship/config-schema.json`.

That drops 64 entries across ~20 third-party hosts, most of them
`raw.githubusercontent.com/<user>/<repo>/master` URLs that are mutable by
definition. Vendoring those would mean adopting 20 more upstreams whose bytes
can change under a fixed URL. The skipped hosts are **printed with counts** on
every run, so the exclusion is visible rather than silent. Net result is 49
schemas, 3.6 MiB raw, 388 KiB compressed.

The fetcher refuses to write a cache when fewer than 80% of the planned schemas
download, so a proxy hiccup or a rate limit cannot silently gut the catalog, and
it verifies after tarring that every catalog entry still carries the relocation
token.

### Smoke -- `--version` proves nothing here

`taplo --version` exits 0 from a binary that cannot lint anything, so the build
runs four functional checks, the last two inside a network namespace
(`unshare -Umrn`) where available, so an accidental dependence on schemastore.org
cannot pass on the build box:

1. `format` normalises `a=1` to `a = 1`
2. `lint` rejects a grammatically broken document
3. `lint` rejects an **unknown Cargo.toml key** through a fully staged install
   tree -- wrapper, extracted schema archive, token already rewritten. This is
   the check that catches a catalog shipped with relative URLs. It first asserts
   the fixture is grammatically *valid*, so the test cannot pass for the wrong
   reason.
4. the **LSP** (`build/taplo/lsp-smoke.py`) drives
   `initialize -> didOpen -> textDocument/formatting` plus diagnostics, and with
   a catalog argument also requires the schema diagnostic to arrive over the
   client-settings channel. The whole exchange is capped by `SIGALRM`, because a
   language server that never answers would otherwise wedge a release gate
   forever.

**Watch out when debugging this by hand:** relocating the catalog with
`open(p,"w").write(open(p).read().replace(...))` truncates the file *before*
reading it, leaving an empty catalog and a very confusing
`EOF while parsing a value at line 1 column 0` out of taplo. Read first, write
second.

### Editor wiring

`vim.lsp.enable({...})` in `envs/nvim/lua/global/init.lua` names `taplo`.
`envs/nvim/lsp/tombi.lua` also ships (it is part of the vendored lspconfig
catalogue) and is deliberately **not** enabled -- a second TOML server would
attach to every `.toml` buffer and double completions and diagnostics, exactly
the markdown_oxide/marksman problem. conform formats `toml` with `taplo`.

Helix gets the same server through `envs/helix/languages.toml`, whose catalog
path carries the relocation token and is rewritten by `_install_env_helix()` --
helix's languages.toml is static TOML with no `~` or `$VAR` expansion, so there
is no other way to express an absolute path portably.

## helix (hx) 25.07-984-g079a789e -- modal editor with tree-sitter + LSP (EL8 SOURCE build, Rust)

Build script: `build/build-helix.sh --rev <git-ref>` (or `--source <checkout>`).

### This is the one `--rev` build in the repo. Read this before "fixing" it.

Every other `build-*.sh` requires `--tag vX.Y.Z` and this repo's policy is
stable releases only. helix is a deliberate, documented exception:

* Upstream's newest **release** is `25.07.1`, published **2025-07-18**. Helix
  releases rarely; that tag has been the newest for over a year.
* The config surface `envs/helix/config.toml` depends on **does not exist in
  it**: `[editor.workspace-trust]`, `rainbow-brackets`,
  `[editor.word-completion]`, `auto-document-highlight` and
  `display-progress-messages` are all master-only.
* The binary this replaced was **also a master build** -- `25.07.1 (87d5c05c)`,
  committed 2026-05-03. It entered `payload/` through a bulk snapshot commit
  with no build script, no note here, and no recorded provenance, and
  `packages.json` recorded it as version `25.07.1` as though it were the
  release. This script exists to make that state explicit and reproducible, not
  to introduce it.

**`hx --version` prints the last release tag plus the commit** -- `helix 25.07.1
(079a789e)`. The tag half is not evidence of a release build; the sha is the
only part that identifies what you have. That is precisely how the previous
binary came to be mislabelled, so `build/farm-versions` now captures the whole
string, and `packages.json` carries `git describe` (`25.07-984-g079a789e` --
note master's nearest ancestor tag is `25.07`, not `25.07.1`, which is a patch
release off a side branch).

If upstream ever ships a release carrying the keys above, switch the script back
to `--tag` and delete the exception.

### Prerequisites

```sh
# system gcc (8.5) ONLY -- do NOT enable gcc-toolset-14 for this build.
# Grammars are compiled C/C++; a newer toolset raises the GLIBCXX floor above
# what stock EL8 provides and the .so files die on a farm node.
cargo --version   # 1.96.0 used for this build
```

### Build

```sh
./build/build-helix.sh --rev master
```

What it does, and the three things that are load-bearing:

1. **Fresh `CARGO_HOME`.** A caller's `~/.cargo/config.toml` may replace
   crates.io with a private mirror or a stale `replace-with` target, which
   cannot resolve helix's dependency graph. The script exports a private
   `CARGO_HOME` under its work dir, so the user's cargo config is neither used
   nor modified. Same workaround as `build-surfer.sh`.
2. **Full clone, never `--depth 1`.** `git describe --tags` supplies the version
   string; a shallow clone has no tags and the script hard-fails rather than
   stamping something meaningless.
3. **`runtime/grammars/sources/` is excluded from the archive.** That directory
   is the fetched git checkout of every grammar: **2.2 GB** against ~200 MB of
   built `.so`. The script stages only `grammars/*.so`, `queries/`, `themes/`
   and `tutor`, and fails if `sources` leaks into the stage.

Grammars come from `hx --grammar fetch && hx --grammar build` with
`HELIX_RUNTIME` pointed at the source tree. 301 grammars built for this revision
(the previous payload had 291); the script fails below 200, because a partial
grammar set ships an editor with silently dead highlighting for whatever failed.

### Packaging

gvim-style wrapper split:

| artifact | what |
|---|---|
| `bin/hx.bz2` | POSIX-sh wrapper, source at `build/helix/hx` |
| `bin/hx.bin.bz2` | real ELF, stripped, RPATH `$ORIGIN/../lib64:$ORIGIN/../lib` |
| `runtime/helix.tar.bz2` | `./runtime/{grammars/*.so,queries,themes,tutor}` (~20 MB) |

The wrapper exists because helix resolves its runtime relative to the executable
and a compiled-in prefix, neither of which works for a relocatable `$HOME`
install. It derives the prefix from its own installed path and exports
`HELIX_RUNTIME`; an explicit caller value wins.

Nothing is bundled: the ELF floors at **GLIBC_2.28** (exactly EL8) and its
NEEDED set is glibc plus `libgcc_s` -- all on the never-bundle list. The script
asserts both, because a build that picked up a newer toolchain would run fine on
this box and be dead on a stock farm node.

### Smoke -- why `--version` is not enough

`hx --version` exits 0 from a binary that will discard the entire shipped config
and start as stock helix. The real check is **`hx --health` run against this
repo's `envs/helix/{config,languages}.toml`**:

* helix parses `config.toml` with `deny_unknown_fields`. **One** unrecognised
  key makes it throw away the **whole file** and fall back to defaults, printing
  a message that scrolls past at startup. Theme, keymaps, LSP display, workspace
  trust -- all silently gone, editor still starts, still looks fine.
* `--health` **exits 0 on a malformed config**, so the assertion has to be on
  its text (`Configuration file malformed` / `unknown field`), never the status.

This is not hypothetical. Upstream replaced `[editor] insecure` with the
`[editor.workspace-trust]` table between the old bundled build and this one, so
**binary and config must move together in both directions**: a new binary with
the old config, or the old binary with the new config, silently yields a
stock-default helix. `tests/env-helix-config` runs the same assertion against
the payload binary on every Tier 1 run, and carries a negative control that
injects the retired `insecure` key **inside** the existing `[editor]` table --
appending a second `[editor]` table instead would be a TOML *duplicate-table*
error, which helix also calls malformed, so a control written that way passes
while proving nothing about the rename.

The script also runs `hx --health <lang>` for rust/python/toml/markdown/bash and
requires highlight support, which fails if grammars or queries did not land
where the wrapper looks for them.

### Config posture

`envs/helix/config.toml` is deliberately set to **maximum functionality**,
including `[editor.workspace-trust] level = "insecure"`. The reasoning, the cost
on a shared farm filesystem, and the narrower `level = "servers"` alternative
are all recorded in the comment block at the top of that file -- read it there
rather than duplicating it here.

## OpenROAD 26Q3 -- RTL-to-GDS place & route (EL8 SOURCE build, C++20)

Build script: `build/build-openroad.sh --tag 26Q3` (add `--reuse-build` to
re-package an existing build tree without the ~60-90 min rebuild).

Ships `bin/openroad` + `bin/sta` (standalone OpenSTA) and 10 COIN-OR/SCIP
solver libs in `lib64/`. **No wrapper** -- see the Tcl section below for why
that is a deliberate, verified outcome rather than an oversight.

### Ten dependencies are built from source, and that is not gold-plating

Nothing OpenROAD 26Q3 needs exists on EL8 at a usable version: gcc 8.5 (needs
C++20), bison 3.0.4 (needs >= 3.2), swig 3.0.12 (needs >= 4.3), Boost 1.66 with
no CMake config at all, and no OR-Tools whatsoever. Upstream's own
`DependencyInstaller.sh` has a RHEL-8 branch, but its **x86_64 path 404s**: it
downloads a prebuilt or-tools named for the distro, and google/or-tools
publishes an AlmaLinux-8 asset for **aarch64 only**. The aarch64 branch
source-builds instead, and that is the recipe this script follows.

Version pins that are load-bearing, not arbitrary:

| dep | pin | why not the obvious choice |
|---|---|---|
| Boost | **1.87** | not upstream's 1.89 -- OR-Tools compiles its internals against 1.87, and one Boost in the link beats two ODR-conflicting ones |
| yaml-cpp | **0.6.3** | not 0.8.0 -- 0.8 exports only `yaml-cpp::yaml-cpp`, but OpenROAD links the **bare** `yaml-cpp` target, so 0.8 dies at link with `cannot find -lyaml-cpp`. 0.6.3 is what EL8's EPEL ships and what upstream tests |
| lemon | 1.3.1 **+ patch** | hardcodes `CMAKE_POLICY(SET CMP0048 OLD)`; CMake 4 **removed** that policy, so it is a hard error. Deleting the line is safe -- lemon's `project()` passes no VERSION |
| flex | **not needed** | upstream pins 2.6.4, but `find_package(FLEX)` has no `REQUIRED` and the version line is commented out. (flex 2.6.4 also fails to build under GCC 14 -- wasted effort to discover) |
| gtest | 1.17.0 | required even with `-DENABLE_TESTS=OFF` |

Every `cmake` call passes `-DCMAKE_POLICY_VERSION_MINIMUM=3.5`: this box has
CMake 4.x, which hard-refuses projects declaring `cmake_minimum_required < 3.5`,
and several deps still do.

### TRAP 1 -- OR-Tools must be built with STATIC deps

`cmake/dependencies/CMakeLists.txt` **hardcodes** `set(BUILD_SHARED_LIBS ON)`
for its FetchContent deps. It is not an option, and `-DBUILD_SHARED_LIBS=OFF` at
the top level reaches `libortools` but not them. Left alone, `openroad` needs
**111 shared libraries** -- about 100 of them abseil -- none present on EL8.
Patching that one line (plus `protobuf_BUILD_SHARED_LIBS`) drops the closure to
**26 NEEDED, 15 of which are EL8 base**.

`-DBUILD_ZLIB=OFF` does **not** work: it is a `CMAKE_DEPENDENT_OPTION` forced
back ON by `BUILD_DEPS`. It is harmless only because the static build emits
`libz.a` instead of the `libz.so` whose absence broke an earlier link.

The build script asserts the patch applied and that `libortools.a` exists,
because a silent revert here produces a binary that works perfectly on this box
and cannot start anywhere else.

### TRAP 2 -- the Tcl collision (this is the `expect` hazard, same shape)

`openroad` resolves **both** `libpython3.15.so.1.0` and `libtcl8.6.so` out of
portable-python's lib dir. portable-python owns `<prefix>/lib/tcl8.6` at Tcl
**8.6.17**, and its `init.tcl` does `package require -exact Tcl 8.6.17`. EL8's
system Tcl is **8.6.8**. The two therefore cannot be mixed in either direction:

* portable `libtcl8.6` with no matching script tree -> `Can't find a usable
  init.tcl`, having searched the dead compiled-in prefix
  `/opt/cpython3144-portablelib/lib/tcl8.6`;
* system `libtcl8.6` (8.6.8) with the 8.6.17 script tree -> rejected by the
  exact-version check once installed under `~/.local`.

**Resolution: lean INTO portable-python -- and note the RPATH ORDER.** A full
install holds THREE Tcl 8.6 patchlevels:

| path | version | owner |
|---|---|---|
| `lib64/libtcl8.6.so` | 8.6.16 | bundled for `expect` |
| `lib/libtcl8.6.so` | 8.6.17 | portable-python |
| `lib/tcl8.6/` (scripts) | 8.6.17 | portable-python -- the only script tree on the search path |
| `/usr/lib64/libtcl8.6.so` | 8.6.8 | EL8 system |

`init.tcl` does `package require -exact`, so library and script tree must match,
and only the `lib/` pair does. RPATH is therefore
**`$ORIGIN/../lib:$ORIGIN/../lib64` -- lib FIRST**, deliberately the reverse of
this repo's usual pair. With the usual order the 8.6.16 copy wins and openroad
dies with `Can't find a usable init.tcl`.

**This shipped past a green dev-box smoke and was caught only by the clean
container.** The build script had smoked the BUILD-TREE binary, whose RUNPATH
pointed straight at portable-python's lib dir, rather than the PACKAGED binary,
whose RPATH did not -- it passed for a reason unrelated to what ships. The smoke
now runs after packaging, on the decompressed payload `.bz2` artifacts in a
staged install tree, and fails specifically on `init.tcl` naming the RPATH
order. Verified with **no wrapper and no `TCL_LIBRARY` export**, so this repo's
standing rule against exporting it (see `expect`) survives intact. **Do not
"fix" a future Tcl failure by adding either** -- fix the portable-python depend
or the RPATH order.

### TRAP 3 -- `openroad -version` proves nothing

It prints `26Q3` from a binary that cannot load Tcl, cannot read a LEF, and
would fail on the first real command -- exactly the state trap 2 produces. Both
`build-openroad.sh` and `tests/prebuilt-binaries` instead read a real LEF + DEF
(`build/openroad/gscl45nm.lef`, `design.def`, BSD-3-Clause, from upstream's odb
test data) and require the resulting database to report **12 instances / 24
nets** through the Tcl API. The test also fails specifically on `init.tcl`
appearing in the output, so a Tcl regression is named rather than showing up as
a generic mismatch.

### Bundled libs, and the ICU dependency that was undeclared

`SOLVER_LIBS` in `build-openroad.sh` packages the OR-Tools solvers that stay
shared even in a static build (`libCbcSolver`, `libOsiCbc`, `libCbc`, `libCgl`,
`libClpSolver`, `libOsiClp`, `libClp`, `libOsi`, `libCoinUtils`, `libscip*`),
each stripped and patched to RPATH `$ORIGIN`.

`SHARED_WITH_PAYLOAD` is the separate list of sonames the binary NEEDs that this
script must NOT package, because the payload already carries them from another
package's files:

| soname | why openroad needs it | existing owner |
|---|---|---|
| `libicudata.so.60` | SWIG `*_py` modules link the ICU-using python prefix | `gui_libs` |
| `libicui18n.so.60` | same | `gui_libs` |
| `libicuuc.so.60` | same | `gui_libs` |

Two packages owning one payload path is an accepted pattern here (`libz.so.1`,
`libffi.so.6`, `libpcre2-8.so.0`, ... all already do it). What is NOT optional is
the registry DECLARATION: these three were shipping in the payload but openroad
did not list them, so a minimal `openroad` + `portable-python` install put
nothing named `libicu*` on the loader path and the binary died with
`error while loading shared libraries: libicudata.so.60`. The build script now
also asserts each `SHARED_WITH_PAYLOAD` `.bz2` exists, so declaring a lib whose
payload file is absent fails the build instead of the install.

### TRAP 4 -- the smoke was environment-masked by the container's /usr/lib64

The functional smoke stages the packaged binary, its solver libs and
portable-python into a tree shaped like a real install -- then ran it with the
container's `/usr/lib64` implicitly on the search path. Every host-provided
soname therefore resolved for free, and the smoke stayed GREEN while a deployed
tree could not load at all. That is how the ICU gap above survived to a passing
build.

The smoke now walks each staged binary's DIRECT `DT_NEEDED` entries with
`readelf` -- deliberately not `ldd`, which searches the container's paths and
would re-introduce the masking -- and fails on any soname that is neither
staged, nor in `$SOLVER_LIBS $SHARED_WITH_PAYLOAD`, nor on an explicit
host-provided allowlist (glibc, the C++ runtime, and the EL8-BASEOS compression
/ OpenMP libs `libbz2.so.1`, `liblzma.so.5`, `libzstd.so.1`, `libgomp.so.1`,
each verified with `rpm -qf` inside the container). Negative control: dropping
the ICU claim makes the check flag `libicudata.so.60`, so the declaration is
load-bearing rather than decorative.

### Floors

`-static-libstdc++ -static-libgcc` is mandatory: gcc-toolset-14 is required for
C++20, and without them the binary requires `GLIBCXX` symbols newer than stock
EL8's 3.4.25 -- and would still run fine on this build box. The script asserts
**zero** `GLIBCXX` symbols and a glibc floor at or under 2.28 (currently
`GLIBC_2.27`). Same build-box-masking class as the firefox/NSS and octave
support-lib incidents.

### Not built

`-DBUILD_GUI=OFF` for now. The only blocker is Qt5Charts, and it is cheap: EPEL
ships `qt5-qtcharts 5.15.3-1.el8`, an exact match for the Qt5 already in
`gui_libs`. `find_package(Qt5 ... Charts)` in `src/gui` is QUIET, and
`BUILD_GUI` is a normal option, so enabling it later is additive.

OpenROAD-flow-scripts (ORFS) is a scripts + PDK layer **on top of** this binary;
it changes nothing here and only decides whether the PDK data also ships.

## Portable Python 3.15.0 -- host CA store hook (2026-10-20)

The EL8 build compiles OpenSSL's cert paths to `/opt/cpython3150p/ssl`, which
does not exist after deployment; the build's original `sitecustomize.py` only
probed the RHEL bundle path, so Arch/Debian hosts had zero trusted roots.

`build/import-portable-python` now injects
`build/portable-python-sitecustomize.py` as `local/lib/pythonX.Y/sitecustomize.py`
(the stdlib; a site-packages copy is shadowed by `sys.path` order). It probes
`/etc/ssl/certs/ca-certificates.crt`, `/etc/pki/tls/certs/ca-bundle.crt`, and
`/etc/ssl/cert.pem`, and never overrides a caller-set `SSL_CERT_FILE` or
`SSL_CERT_DIR`. The build's original hook is renamed
`sitecustomize_portable.py` and imported afterwards, preserving
`OPENSSL_MODULES`, `TCL_LIBRARY`, and `TK_LIBRARY`.

Repack and verify (normally inside `loadout-build` for byte-identical bzip2;
host-side is fine for local verification):

```bash
rm -rf /tmp/pp && mkdir -p /tmp/pp
tar -xjf payload/<platform>/portable-python-<ver>.tar.bz2 -C /tmp/pp
./build/import-portable-python /tmp/pp/portable-python-<ver> --platform <platform>
./build/gen-installed-sizes && ./build/gen-content-manifest
./tests/portable-python-ca
```

Full notes -- precedence, stale warm caches, internal CAs, diagnosis, and the
2026-10-20 incident: **`docs/PYTHON-CA-TLS.md`**.

## Portable Python 3.15.0 -- private SQLite FTS5 fix (2026-09-16)

Artifact: `payload/el8.x86_64.glibc2p28/portable-python-3.15.0-el8-clang23.tar.bz2`.
The old archive's `sqlite3` module imported successfully, but its private
SQLite **3.53.1 lacked FTS5**. The separate SQLite **3.53.4 CLI/library in
lib64/** already had FTS5; rebuilding or reinstalling that package cannot fix
Python. `_sqlite3` has NEEDED `libsqlite3.so` and RUNPATH `$ORIGIN/../..`,
resolving `local/lib/libsqlite3.so -> libsqlite3.so.3.53.1` in the archive.
FTS5 must be built into this private library, not loaded as an extension.

### Narrow offline rebuild and import

All compilation, packaging, import, and metadata generation ran **offline in
`loadout-build` (EL8, `--network=none`)**, using the existing image's compiler,
make, zlib headers, strip, patchelf, tar/bzip2, and Python/importer dependencies.
No CPython rebuild and no dynamic dependency installs were needed.

1. Bind-mount the repo at `/repo` and the cached source read-only from
   `/home/mylesp/build-work/ppy147/Python-3.15.0/deps/src/sqlite-autoconf-3530100.tar.gz`.
   Use fresh, disk-backed scratch mounted at `/work`; unpack the source afresh
   rather than reusing configured objects. Extract the existing payload archive
   separately, retaining its `portable-python-3.15.0-el8-clang23` directory name,
   metadata, and symlinks. Set `PORTABLE_DIR` to that extracted directory.
2. From the freshly unpacked SQLite source directory, run exactly:

   ```bash
   ./configure --prefix=/work/deps/prefix --enable-shared --disable-static --enable-fts5
   make libsqlite3.so
   strip --strip-debug libsqlite3.so
   patchelf --set-rpath '$ORIGIN' libsqlite3.so
   install -m 755 libsqlite3.so "$PORTABLE_DIR/local/lib/libsqlite3.so.3.53.1"
   ```

   Replace only the real library; preserve all existing SQLite symlinks. Do
   not strip CPython, libpython, or `_sqlite3` (the archive remains NOSTRIP).
3. Update the extracted archive's `BUILD.md` SQLite configure recipe to include
   `--enable-fts5`, leaving the rest unchanged. The external future-build recipe
   `/home/mylesp/build-work/ppy147/build.sh:59` also adds `--enable-fts5`; it is
   outside this repo and must retain that flag on future full Python builds.
4. From `/repo`, still inside the container, package the extracted directory and
   finish the ordered metadata chain:

   ```bash
   ./build/import-portable-python "$PORTABLE_DIR" --platform el8.x86_64.glibc2p28
   ./build/strip-all-elf-binaries
   python3.15 build/gen-installed-sizes
   python3.15 build/gen-content-manifest
   ```

### Evidence and rollout

- New library NEEDED: glibc components + `libz.so.1` only; maximum symbol
  `GLIBC_2.28`; RUNPATH `$ORIGIN`; **no SONAME**, matching the original.
- Archive-member SHA comparison: only the real SQLite library and `BUILD.md`
  changed; all other **4074** members, including Python, libpython, and
  `_sqlite3`, were untouched. `PRAGMA compile_options` had exactly one delta:
  `ENABLE_FTS5`.
- Offline EL8 Python create/insert/`MATCH` proof passed; CPython `test_sqlite3`
  reported **510 tests, OK (5 skipped)**. `tests/prebuilt-binaries` now has a
  permanent Python FTS5 smoke independent of the tkinter capability skip.
- Strip/size/manifest chain completed in EL8; prior T1 passed. Native
  `tests/prebuilt-binaries`: rc=0, **All 328 binaries OK (1 skipped)**.
  EL8 `tests/prebuilt-binaries-almalinux8 --no-build --full`: rc=0,
  **All 307 binaries OK (22 skipped)**. Python FTS5 passed both; full
  integration green. Ruff + py_compile passed; advisory ty details are in
  `docs/HANDOFF.md`.
- This fix is uncommitted and unreleased; the developer's live `~/.local`
  was intentionally not reinstalled.

On another machine, obtain the updated checkout/archive first, then run
`./loadout reinstall portable-python -y` and restart Python processes (including
notebook kernels): an existing process retains the old mapped library. Verify
with the installed interpreter, not the separate `sqlite3` CLI:

```bash
<prefix>/bin/python3.15 -c 'import sqlite3; c = sqlite3.connect(":memory:"); c.execute("CREATE VIRTUAL TABLE probe USING fts5(body)"); print("FTS5 OK")'
```

## Portable Python 3.15.0 -- `libpython` data symbols broken for embedders (FIXED, 2026-09-22)

**This is a payload DEFECT that breaks every program embedding this
`libpython3.15.so.1.0`.** Found while fixing OpenROAD's `-python` mode (see the
OpenROAD note); it is independent of OpenROAD and will hit anything that links
libpython and takes the ADDRESS of a CPython data object.

### Symptom

A PIE/C program that references `PyExc_TypeError` (or any `Py*_Type`,
`_Py_NoneStruct`, `PyObject_GenericGetAttr` ...) and links this libpython gets
a pointer that is **NULL at runtime**, then SIGSEGVs on first dereference --
e.g. inside `Py_InitializeFromConfig -> pycore_interp_init -> type_ready ->
PyErr_Format`. Programs that never take such an address are unaffected, which
is why the interpreter itself, every `python3.15` invocation, and all 4000+
existing consumers still work: `bin/python3.15` takes zero of these addresses
(0 `A`-class Py symbols) and embeds fine.

### Minimal reproducer (4 lines, no OpenROAD)

The reference must be in a SEPARATE non-static function that RETURNS the
address, and it must not be optimised away -- a `(void)PyExc_TypeError;` inside
a function body is dead-code-eliminated and the bug stays hidden.

```c
#include <Python.h>
#include <stdio.h>
PyObject *py_type_error_address(void) { return PyExc_TypeError; }
int main(int argc, char **argv) {
  PyConfig c; PyConfig_InitPythonConfig(&c);
  PyConfig_SetBytesArgv(&c, argc, argv); c.inspect = 0;
  if (PyStatus_Exception(Py_InitializeFromConfig(&c))) return 2;
  PyConfig_Clear(&c);
  printf("address = %p\n", (void *)py_type_error_address());
  return 0;
}
```

Compile with `-pie` and link it once against the payload libpython and once
against the distro's:

| link target | result |
|---|---|
| `~/.local/lib/libpython3.15.so.1.0` (payload) | **SIGSEGV** (prints nothing) |
| `/usr/lib/libpython3.15.so.1.0` (system, 3.15.0) | `address = 0x7f017d3f7180` |

Same source, same flags, only the library differs. Note the link emits
`warning: creating DT_TEXTREL in a PIE` for BOTH -- that warning is not the
discriminator.

### Root cause

`readelf --dyn-syms` on the payload library:

```
payload: PyExc_TypeError  value=0x67ebb8  OBJECT GLOBAL  shndx=38
system : PyExc_TypeError  value=0x5f7678  OBJECT GLOBAL  shndx=24
```

Section `38` in the payload is **`.rela.data.rel.ro`** -- a RELOCATION
section. Section `24` in the system library is **`.data`**, which is correct.

`readelf --dyn-syms -W` on the FUNC side, same shape:

```
1252: 00000000002227a0  8617 FUNC  GLOBAL DEFAULT  34 PyObject_GenericGetAttr
```

Section `34` is **`.rela.rodata`**. 1822 entries in total: 205 OBJECT and 1617
FUNC.

That invalid `st_shndx` changes the relocation the LINKER emits in the consumer,
and that is the whole bug:

| consumer | relocation emitted | runtime |
|---|---|---|
| linked vs payload | `R_X86_64_PC32` at the exe's own `.bss` slot | slot holds **0** -> NULL deref |
| linked vs system | `R_X86_64_COPY` from libpython | slot holds the real pointer |

A COPY relocation requires the defining library's `.dynsym` entry to name a
**real section**; because the payload's entry points at a relocation section the
linker cannot emit one, falls back to a PC-relative reference to a local
zero-filled `.bss` slot, and nothing ever fills it. Confirmed under gdb: the
payload consumer's slot reads `0x0000000000000000`, the system consumer's holds
the live object.

Scale of the damage: **1822 symbols** in the payload library have `st_shndx`
pointing at `.rela.*` sections -- 205 OBJECT (170 at `.rela.data.rel.ro`, 27 at
`.rela.init_array`, 7 at `.rela.eh_frame`, 1 at `.rela.fini_array`) and 1617
FUNC (all at `.rela.rodata`). The system library has **0**.

The `.symtab` in the payload is FINE (`D PyExc_TypeError`) -- only `.dynsym`,
the table the dynamic linker and every consumer actually use, is wrong. This is
why the bug is invisible to `nm` without `-D`, to `readelf -s` (which merges
both tables), and to anything that never links against the library.

### Almost certainly `--enable-bolt`

The suspect is the BOLT pass in the upstream portable-python recipe
(`--enable-bolt` with `llvm-bolt` + `merge-fdata`, BUILD.md "LLVM and BOLT
requirements"). BOLT's rewrite of `libpython3.15.so.1.0` is what rewrote the
section indices; the EL8 system python (3.6, no BOLT) and the Arch system
python (3.14, no BOLT) both have correct `.dynsym` section indices. BOLT is also
why this archive is in `NOSTRIP_ARCHIVE_PREFIXES`.

**Not yet confirmed** which BOLT invocation causes it. The repair chosen here
sidesteps the question entirely -- see the next section. Two candidate
directions if the archive is ever REBUILT from source, in preference order:

1. Rebuild portable-python WITHOUT `--enable-bolt` (keeps PGO+LTO, loses the
   BOLT layout wins) and confirm the `.dynsym` indices come out correct. This is
   the safe fix and costs only BOLT's few-percent layout improvement.
2. Keep BOLT but post-process `.dynsym` -- or find the BOLT version/flag
   combination that preserves section indices. BOLT is upstream-CPython
   machinery, so this may simply be a bug in the pinned LLVM 23 build.

### The fix, as implemented (2026-09-22)

`./build/repair-libpython-dynsym [--check] FILE` rewrites each bad
`.dynsym st_shndx` from the intact `.symtab` entry of the same name. It refuses
to write unless every bad symbol is present in `.symtab`, the two tables agree
on `st_value` AND on the symbol type, the target section is of the right kind
(executable for a FUNC, an allocated data section with a known object-bearing
name for an OBJECT), and the value lies inside that section; it also refuses a
partial fix and re-checks the file after writing. `--check` is the gate form
(rc=1 when defective).

Measured on the shipped archive: **1822 repairs** -- 205 OBJECT (`.data` 170,
`.bss` 27, `.rodata` 7, `.PyRuntime` 1) and **1617 FUNC** (`.text` 1617).

**Do not repair only the OBJECT symbols.** Functions look harmless because they
normally resolve by name through the PLT/GOT, but a consumer that takes a
function's ADDRESS gets the same `A` shadowing, and CPython's type machinery
does exactly that (`tp_getattro = PyObject_GenericGetAttr`, `tp_new =
PyType_GenericNew`, ...). An OBJECT-only pass left the openroad 26Q3 build with
one surviving `A` symbol -- `PyObject_GenericGetAttr` -- and it still crashed.
A `PyTypeObject` with six function pointers distinguishes the two cases:
OBJECT-only repair -> 6 `A` symbols, core dump; full repair -> 0 `A`, runs.

`./build/repack-portable-python-dynsym.sh` runs the repair **inside the EL8
container** (payload bytes must come from the EL8 userland -- the CachyOS host
bzip2 1.0.8 does not round-trip EL8's 1.0.6, see the Build Machine Mandate) and
repacks the archive. Verified result: **byte-identical member list (4076
entries), exactly one file changed** (`local/lib/libpython3.15.so.1.0`).

### End-state proof on the SHIPPED bytes (2026-09-22)

Run against the archive as committed, not a working copy:

```text
sha256 08cc56011a751b37dd68f0cac10ac80862d911434e9fa0ad9ab1cd3256ff00e4
  (portable-python-3.15.0-el8-clang23.tar.bz2; matches .content-manifest)
repair-libpython-dynsym --check  ->  .dynsym OK   (rc=0)

data-object consumer (PyExc_TypeError):
  R_X86_64_COPY   0000000000404018  PyExc_TypeError + 0
  runs -> 0x404018                      (was: R_X86_64_PC32 -> own .bss -> 0x0 -> SIGSEGV)

function-address consumer (PyObject_GenericGetAttr, the FUNC class):
  absolute (A) symbols in the consumer: NONE   (was: 6 with the OBJECT-only repair)
  runs -> a real .text address
```

The FUNC line is the one that matters for regressions: an OBJECT-only repair
leaves `A` symbols visible in the CONSUMER's symbol table, so that is the cheap
assertion to check if this class of defect ever returns.

Two traps that script records, both of which would corrupt the archive silently:

- **`__pycache__` contamination.** Merely RUNNING the tree's interpreter writes
  `__pycache__/*.pyc` into it, and a repack then ships them. The shipped archive
  has zero such entries. The smoke test runs against a COPY (`-B`,
  `PYTHONDONTWRITEBYTECODE=1`) and the script hard-fails if any appear.
- **`--strip-components=1` on this archive drops the `local/` prefix**, which
  makes `install.sh` nest the tree one level deeper. Extract whole.

`./build/import-portable-python` now calls the repair as a gate before
packaging, so a defective interpreter cannot reach the payload again.

### Verification for any future archive

A rebuild is only correct if a program that takes `&PyExc_TypeError` still works.
Add this to the portable-python import/verify path -- a plain `python3.15 -c
'print(1)'` CANNOT catch it:

```bash
./build/repair-libpython-dynsym --check <prefix>/lib/libpython3.15.so.1.0   # rc must be 0
```

And for the CONSUMER side, the discriminator is NOT the symbol class -- it is
whether a COPY relocation exists to fill the symbol:

```bash
# correct consumer: B/D/R/W Py data symbols ALL have a matching COPY relocation
nm -D --defined-only <bin> | grep -E ' [ABDRW] Py'      # any ' A ' here is fatal
objdump -R <bin> | grep COPY                            # must cover the above
```

A broken link shows the same `B PyExc_TypeError` symbol with NO COPY relocation
for it. `build/build-openroad.sh` implements exactly this check.

### Impact on this repo

- `openroad -python` (Blocker 3 of the librelane audit) was blocked on this, not
  on the PIE link: the PIE change is necessary (it removes a separate failure
  mode) but not sufficient. Fixed 2026-09-22 by the repair above; see
  docs/HANDOFF.md for the verified before/after.
- Every shipped consumer that only embeds Python for `Py_Initialize` and never
  takes a data-object address is fine, which is the majority.
- No other loadout package embeds libpython today. Anything that does -- a
  `gdb` with python support, a Python-embedding editor plugin, `libpython`-based
  tools -- would hit this.

## sqlite 3.53.4 -- SQLite CLI + libsqlite3 (EL8 SOURCE build, C)

Date: 2026-08-22. Build: `./build/build-sqlite.sh --tag 3.53.4` (needs
`readline-devel` + `ncurses-devel` on the host for configure's auto-detect).
Payload:
`payload/el8.x86_64.glibc2p28/bin/sqlite3.bz2` (~928K) and
`payload/el8.x86_64.glibc2p28/lib64/libsqlite3.so.0.bz2` (~752K).

### Why

EL8 ships sqlite 3.26 from 2018. The CLI is the product; `libsqlite3.so.0`
ships with it because the shell links it dynamically, and future packages can
NEEDED against it for free.

### Readline: no NEW dependency, by design

`--enable-readline` is the upstream default and was kept ON. The NEEDED pair
`libreadline.so.7` + `libtinfo.so.6` (+ `libncurses.so.6`) is ALREADY shipped
in payload lib64/ as UNREGISTERED stems -- the installer's rule is "unclaimed
lib64 stem = installed with EVERY selection" (`_lib_selected` in
loadout_main.py), so the binary's RPATH `$ORIGIN/../lib64` resolves them on
any loadout host even though nothing declares an owner. gnuplot / ngspice /
octave / vvp already rely on exactly these libs. Do not read the missing
registry entry as a missing library.

### Extensions: `--all`

Upstream's own bundle (fts4 fts5 rtree geopoly session dbpage dbstat carray).
EL8's system build ships fts5+rtree; shipping a CLI that rejected
`USING fts5` would be a silent regression versus any distro from the last
decade.

### Version encoding trap

sqlite.org tarballs are named `sqlite-autoconf-<N>.tar.gz`, where N encodes
3.X.Y as `3XXYY00` (branch releases 3.X.Y.Z -> `3XXYYZZ`). The build script
derives N from --tag and cross-checks it against the download page's
machine-readable CSV comment (`PRODUCT,<version>,<relative-url>,<size>,<sha3>`),
which also supplies the year-scoped relative URL
(`https://www.sqlite.org/<year>/...`) and the SHA3-256 used for verification.
The CSV row is matched on `<name>.tar.gz,` -- never `,<name>.tar.gz`: the
leading character is the `/` of the year dir.

### Smoke tests that actually bite (house rule: --version proves nothing)

1. insert/select roundtrip on a temp db;
2. fts5 + rtree probes (catches `--all` silently not taking);
3. session changeset capture -- three separate traps, all hit during the first
   bring-up:
   - `.session open` takes an OPEN DATABASE ALIAS (`main`), NOT a filename;
     a filename silently opens a second connection whose writes are never
     recorded, yielding an EMPTY changeset with zero diagnostics;
   - tracked tables need a PRIMARY KEY -- rowid-only tables are silently
     skipped;
   - under `set -e`, an unguarded `printf | sqlite3` pipeline dies silently
     on nonzero exit before reaching the error handlers.
4. readline assertion: configure falls back SILENTLY to no-readline when the
   devel headers are absent; the script hard-fails unless `libreadline.so*`
   appears in NEEDED.

### Packaging notes

strip -> patchelf (`$ORIGIN/../lib64` for the binary, `$ORIGIN` for the lib)
-> bzip2, per repo invariant. The SONAME file ships under its soname
(`libsqlite3.so.0`), not the upstream real name (`libsqlite3.so.3.53.4`);
the linker-name `libsqlite3.so` is deliberately NOT shipped -- add it only if
an offline source build ever needs to compile against this copy.
Registry currency scrapes `SQLite version X.Y.Z` from the download page.

## Node.js 26.12.1 (nodejs) -- runtime archive via build/import-nodejs

`payload/<platform>/runtime/node.tar.bz2` holds `./bin/{node,npm,npx}` and
`./lib/node_modules/npm/`, installed to `<prefix>`. It is the official nvm
build (max symbol `GLIBC_2.28`, audited by the importer), stripped, then
RUNPATH-patched.

Run the import INSIDE the build container. The container pins
`LOADOUT_PATCHELF=/usr/bin/patchelf` and has the EL8 strip. The container sees
only the repo and `/cache`, so stage the nvm prefix into the build cache first:

```bash
mkdir -p ~/.cache/loadout-build/import-nodejs
cp -a ~/.nvm/versions/node/v26.12.1 ~/.cache/loadout-build/import-nodejs/
build/build-shell ./build/import-nodejs /cache/import-nodejs/v26.12.1 \
    --platform el8.x86_64.glibc2p28
build/build-shell ./build/strip-all-elf-binaries   # also regenerates sizes + manifest
```

**The RUNPATH is load-bearing.** `bin/node` NEEDs `libatomic.so.1`. Stock EL8
does not install the `libatomic` rpm, so the payload ships it as
`lib64/libatomic.so.1.bz2` (claimed by `nodejs` in `libs`), and only
`RUNPATH $ORIGIN/../lib64:$ORIGIN/../lib` lets node find it in `<prefix>/lib64`.
Without it, node, npm, npx and every node-launched package (pyright,
typescript-language-server, prettier, netlistsvg) die with
`libatomic.so.1: cannot open shared object file`.

This shipped broken twice, both times from a host import that could not find
patchelf and only warned. 26.8.2 (fixed in `0eefd39`) had patchelf probed only
in `/usr/bin` and `/usr/local/bin`. 26.12.1 (`fb63b2d`, found on a deployed
tree 2026-10-27) had it probed in `~/.local/bin`, which the XDG default install
root no longer populates. The importer now looks in `LOADOUT_PATCHELF`,
`$XDG_DATA_HOME/loadout/bin`, `~/.local/bin`, `/usr/bin`, `/usr/local/bin` and
PATH. It **refuses to package** when patchelf is missing, fails, or leaves a
RUNPATH other than the expected one.

A dev host with its own libatomic resolves the library from `/usr/lib` and hides
the defect from every native check. `tests/nodejs-runpath` (Tier 1) therefore
reads the payload archive directly, and also pins the importer's refusal paths.
To prove a rebuilt archive on the floor platform, unpack it with
`lib64/libatomic.so.1` into a scratch prefix and run `node --version` in
`almalinux:8.10` with `--network=none`. `rpm -q libatomic` must report it is
not installed.

To repair a deployed tree in place without a reinstall, use the tree's own
patchelf on a copy, then rename it over the original so running node processes
keep the old inode:

```bash
cp -p bin/node bin/node.new
bin/patchelf --set-rpath '$ORIGIN/../lib64:$ORIGIN/../lib' bin/node.new
mv bin/node.new bin/node
```

## pyright 1.1.411 -- Python LSP (upstream npm package, pure Node runtime archive)

Date: 2026-08-22. Build: `./build/build-pyright.sh --tag 1.1.411`.
Payload: `payload/el8.x86_64.glibc2p28/runtime/pyright.tar.bz2` (~3.0M).
Registry shape mirrors the nodejs entry: kind bin + `archive` +
`sentinel bin/pyright` + `install_to ~/.local`, hard `depends [nodejs]`.

### Why the PyPI wheel was retired (the offline bug, load-bearing)

The PyPI `pyright` wheel is a PYTHON WRAPPER around the same JS. It bundles
the npm dist (no pyright download at runtime) but resolves NODE at runtime:
(1) `nodejs-wheel-binaries` pkg (never shipped), (2) global `node` on PATH,
(3) fallback `_ensure_node_env()` -> **nodeenv downloads a Node tarball from
nodejs.org**. Air-gapped box + no `<prefix>/bin/node` on PATH = dead, with a
confusing network error. Worse, the failure is masked on any box where the
bashrc put bundled node on PATH -- build-box masking in env-var form.

The new archive removes both Python and the resolution logic: sh wrappers
exec `$PREFIX/bin/node` by ABSOLUTE PATH derived from the wrapper location.
No PATH setup needed (GUI-launched nvim included), no network, no python.

### Packaging notes

- The archive tree must be PURE JS/data; the build script asserts no ELF
  bytes (`od -An -tx1` matching `7f 45 4c 46` -- grep does not interpret
  `\x7f` escapes, and `find -exec` exit status does not reflect per-file
  matches; both were bugs in the first draft of this guard).
- Integrity: verified against the registry metadata's
  `dist.integrity = sha512-<base64>` via `openssl dgst -sha512 -binary |
  openssl base64 -A`.
- Stage-verify needs a node at `$STAGE/bin/node` for the absolute-path
  wrapper to exec; the script symlinks one in and REMOVES it before tar so
  it never reaches the payload.
- typeshed-fallback rides along inside dist/ (asserted); without it pyright
  reports bogus stdlib errors.
- Upgraded installs keep stale uv shims `pyright-python` /
  `pyright-python-langserver`; `remove_stale_pyright_python_shims`
  (loadout_main.py, called from install_runtime_archives) deletes them,
  content-gated on referencing this install's `uv/tools/pyright` venv so an
  unrelated user file of the same name is never touched.
- Old wheels removed from the wheelhouse: pyright-1.1.40x, nodeenv-1.10.0.

## typescript-language-server 6.0.0 -- TypeScript/JavaScript LSP (upstream npm package, pure Node runtime archive)

Date: 2026-08-27. Build:
`./build/build-typescript-language-server.sh --tag 6.0.0 --typescript-tag 6.0.3`.
Payload:
`payload/el8.x86_64.glibc2p28/runtime/typescript-language-server.tar.bz2`.

Registry shape: `kind: bin`, `bins: [typescript-language-server]`,
`archive runtime/typescript-language-server.tar.bz2`, `sentinel
bin/typescript-language-server`, `install_to ~/.local`, hard `depends
[nodejs]`. It is also a member of `@dev-tools`; `@shared-all` reaches
it through the normal `@shared` sweep.

Why a runtime archive: `typescript-language-server` is only the LSP shim. It
wraps `tsserver`, which comes from the separate `typescript` npm package.
Upstream's current install guidance is `npm install -g
typescript-language-server typescript@6`, so the loadout archive carries both
npm tarballs. The server wrapper execs `$PREFIX/bin/node` by absolute path and
therefore works from GUI-launched nvim and env-only shells without relying on
PATH or npm.

Build-script invariants:

- Fetch `typescript-language-server@$TAG` and `typescript@$TYPESCRIPT_TAG`
  from `registry.npmjs.org`.
- Verify npm `dist.integrity` SHA-512 before extracting either tarball.
- Reject any ELF file in the npm packages; pure JS/data only.
- Stage packages under `lib/node_modules/{typescript-language-server,typescript}`.
- Stage only the `typescript-language-server` user-visible wrapper. Do not
  expose `tsc`/`tsserver` unless a separate package decision is made; the
  bundled TypeScript exists to satisfy the language server offline.
- Smoke `typescript-language-server --version`, `typescript/lib/tsc.js
  --version`, and a minimal stdio LSP initialize/shutdown session before
  writing the archive.

Nvim integration: `envs/nvim/lua/global/init.lua` now enables `ts_ls` by
default, guarded by `vim.fn.executable("typescript-language-server")` through
the shared optional-LSP guard. This keeps env-only installs silent until the
package is installed, then enables JS/TS buffers without user config.

## valgrind 3.27.1 -- memcheck/cachegrind/callgrind bundle (EL8 SOURCE build, C)

Date: 2026-08-23. Build: `./build/build-valgrind.sh --tag 3.27.1`.
Payload: `payload/el8.x86_64.glibc2p28/runtime/valgrind.tar.bz2` (~70MB,
extracts to ~108MB).

Upstream ships signed tarballs at sourceware.org/pub/valgrind/. No per-file
sidecar hash; build script prints the sha256 it computed.

### Why from source (not a shanghai of EL8's 3.22.0)

EL8 ships 3.22.0 (2022). 3.27.1 is current stable and carries AVX-512
handling improvements that matter on modern Xeon/EPYC, plus six releases of
bug fixes. Valgrind is **pure userspace** (NEEDED = glibc only), so there is
no kernel-ABI coupling like `perf` has, and bundling is unambiguous.

### Layout after install (paths relative to the install prefix)

- `bin/valgrind` -- thin wrapper exporting `VALGRIND_LIB=<prefix>/libexec/valgrind`
  then exec'ing the real dispatcher.
- `libexec/valgrind/valgrind` -- upstream's real ELF dispatcher (3.27.x
  moved it from being a shell script to a compiled binary; it resolves
  tools via `VALGRIND_LIB`).
- `libexec/valgrind/{memcheck,cachegrind,callgrind,helgrind,...}-amd64-linux`
  -- tool binaries, stripped.
- `libexec/valgrind/*.xml` -- register descriptions (load-bearing; some code
  paths die at trace time without them, not startup).
- `libexec/valgrind/default.supp` -- default suppressions.
- `lib/valgrind/*.a` -- static libs, shipped for completeness.
- `share/valgrind/` -- docs.

### Traps (all hit during development)

1. **Layout changed in 3.27.x**: tools moved from `lib/valgrind/` to
   `libexec/valgrind/`. Configure's `pkglibdir` output is unreliable; the
   installed tree is the truth. Build script uses `libexec/` and asserts
   `memcheck-amd64-linux`, `default.supp`, and XMLs are all present.
2. **`--version` proves nothing** here either: valgrind can report its
   version and still fail to find memcheck. The stage-verify compiles a
   10-line C program with a deliberate `malloc(16)` leak, runs memcheck
   with `--error-exitcode=42`, and requires BOTH exit 42 AND the string
   "definitely lost: 16 bytes" in the log.
3. **NEEDED must be glibc only**. Valgrind's tool binaries are effectively
   self-contained; any NEEDED on libdw/libelf/libcap/etc. indicates the
   build box's devel headers leaked in, and the artifact is dead on a
   clean farm node. The check pattern-matches against el8's base set.
4. **glibc floor is 2.14** -- valgrind is extremely conservative; EL8's
   2.28 has ample headroom.

### perf is deliberately NOT bundled

The request that surfaced Valgrind also mentioned `perf`. `perf` is a
kernel-ABI-tied tool (matches the exact kernel, and its NEEDED
list includes libpython3.6m). This loadout cannot bundle a perf binary
that is correct on both EL8 farm nodes (kernel 4.18) and this dev box
(WSL2 kernel 6.18). Policy: use the system perf matching your kernel.
Documented in README.

---

## tclint 0.9.0 -- Tcl linter, formatter, and language server (pure-Python wheel)

**Tool:** tclint -- modern dev tools for Tcl
**Version:** 0.9.0 (latest stable; zero-ver project, https://0ver.org/)
**Source:** https://github.com/nmoroze/tclint (MIT)
**PyPI:** https://pypi.org/project/tclint/

tclint is a pure-Python package (`py3-none-any` wheel) installed via the
loadout's `uv tool` mechanism (the same path as visidata, ipython, etc.).
No source build, no ELF, no patchelf, no bundled libs. Three launchers are
produced in isolated venvs: `tclint` (linter), `tclfmt` (formatter), and
`tclsp` (language server for editor integration).

### Why a python-tool, not a bin

The wheel is pure Python and `requires-python >= 3.10`, so the loadout's
bundled Python 3.14 drives it. The `uv tool install` path gives isolated
venvs (one per tool), so tclint's deps cannot collide with another
python-tool's pins. The launcher shims resolve the interpreter by absolute
path, so `tclsp` starts under headless nvim and from GUI-launched editors
without PATH.

### Dependencies (the wheel closure)

Direct deps from `pyproject.toml` (pinned `==` / `~=`, so deterministic):

| package | version | note |
|---|---|---|
| ply | 3.11 | PEG parser engine |
| pathspec | 0.11.2 | gitignore-style file matching |
| importlib-metadata | 6.8.0 | entry-point discovery (backport) |
| pygls | 1.3.1 | the LSP framework tclsp is built on |
| voluptuous | 0.15.2 | config schema validation |

Transitive (pulled by pygls/lsprotocol/importlib-metadata):

| package | version |
|---|---|
| lsprotocol | 2023.0.1 |
| cattrs | 26.1.0 |
| zipp | 4.1.0 |

`attrs` and `typing-extensions` are already in the wheelhouse (shared by
many tools). `tomli` is conditional on `python_version < '3.11'` and is
therefore NOT needed for 3.14 (the stdlib `tomllib` covers it).

### Download (the manylinux tag matters)

```bash
PIP_REQUIRE_VIRTUALENV=0 <prefix>/bin/python3.15 -m pip download tclint==0.9.0 \
  --platform manylinux_2_28_x86_64 \
  --platform manylinux2010_x86_64 \
  --platform manylinux2014_x86_64 \
  --platform manylinux1_x86_64 \
  --platform any \
  --python-version 3.14 \
  --only-binary :all: \
  -d payload/el8.x86_64.glibc2p28/wheels/
```

All wheels are `py3-none-any` (pure Python), so the platform tags are
belt-and-suspenders; the `any` tag is what actually matches. Per the
ADDING_BINARIES wheel-download rule, pass EVERY acceptable platform tag --
pip matches tags EXACTLY with no downward implication, and a single-tag
mistake can misdiagnose a wheel as absent.

### Registry entry

`kind: python-tool`, `uv_tool: tclint`, `depends: [portable-python, uv]`.
The `wheels` list is the FULL closure (tclint + 8 deps); the installer
matches each by normalized name (hyphens -> underscores) so
`importlib-metadata` resolves `importlib_metadata-*.whl`. Member of
`@dev-tools` (next to ruff, ty, taplo, shellcheck, stylua). Version
discovery is automatic via `check-versions` (PyPI JSON keyed on
`uv_tool`); no `version_url`/`version_pattern` needed.

### Editor integration (tclsp)

`tclsp` is a stdio LSP server (no args beyond `-l <log-level>`). It covers
`.tcl` and the EDA constraint dialects `.sdc`/`.xdc`/`.upf`. Wired into both
bundled editors:

- **nvim:** `envs/nvim/lsp/tclsp.lua` (new) -- `cmd = { "tclsp" }`,
  `filetypes = { "tcl", "sdc" }` (nvim maps `.sdc` to its own filetype),
  `single_file_support = true`. Added to the `vim.lsp.enable({...})` list
  in `envs/nvim/lua/global/init.lua`.
- **helix:** `envs/helix/languages.toml` -- a `[language-server.tclsp]`
  block and a `[[language]] name = "tcl" language-servers = ["tclsp"]`
  entry. Helix has a built-in `tcl` language (tree-sitter grammar + queries)
  but no language server, so this ADDS one rather than replacing a default.

`tclsp` has no `--version` flag (it is an LSP server, not a CLI), so the
release smoke probes `tclint` itself (the linter) rather than `tclsp`.
`tests/prebuilt-binaries` drives `tclint` against a file with a known
violation and requires the violation to be reported -- a checker that
silently passes everything would sail through a version probe.

### Farm-versions

```python
(
    (
        "tclint",
        "tclint",
        "https://github.com/nmoroze/tclint",
        strategy_flag(["--version"], r"tclint ([0-9]+\.[0-9]+\.[0-9]+)"),
    ),
)
```

`tclint --version` prints `tclint 0.9.0`. `tclfmt --version` prints the
same; `tclsp` rejects `--version` (it is a server).

### Smoke (functional, not --version)

```bash
# Lint a file with a known violation -- a checker that silently passes
# everything would sail through a --version probe.
printf 'if { [expr {$x > 10}] } { puts $x is greater than 10! }\n' > /tmp/t.tcl
tclint /tmp/t.tcl                        # exits nonzero, prints violations
tclint /tmp/t.tcl; echo "rc=$?"          # rc=1 (violations found)
# Clean file exits 0:
printf 'puts "hello"\n' > /tmp/clean.tcl
tclint /tmp/clean.tcl; echo "rc=$?"      # rc=0
# Formatter round-trip:
tclfmt /tmp/t.tcl > /tmp/fmt.tcl
```

### Install

```bash
./loadout install tclint
```

Installs `tclint`, `tclfmt`, `tclsp` launchers to `<prefix>/bin/` (via the
isolated venv at `<prefix>/share/uv/tools/tclint/`). Also pulled by
`@dev-tools` and the full `@shared-all` tree.

### Updating

```bash
# Bump version in packages.json, re-download the wheel closure, run the
# post-payload chain (strip is a no-op for wheels -- pure Python -- but
# sizes + manifest must regenerate because the wheelhouse changed):
PIP_REQUIRE_VIRTUALENV=0 <prefix>/bin/python3.15 -m pip download tclint==<NEW> \
  --platform manylinux_2_28_x86_64 --platform manylinux2010_x86_64 \
  --platform manylinux2014_x86_64 --platform manylinux1_x86_64 --platform any \
  --python-version 3.14 --only-binary :all: \
  -d payload/el8.x86_64.glibc2p28/wheels/
# prune old tclint-*.whl + any stale dep wheels no longer in the closure
# stamp packages.json version -> run gen-installed-sizes -> gen-content-manifest
```

---

## OpenVAF 23.5.0 -- Verilog-A compiler (Rust + LLVM, EL8 SOURCE build)

**Tool:** OpenVAF -- Verilog-A compiler for circuit simulators
**Version:** 23.5.0 (latest stable; tag `OpenVAF-v23.5.0`)
**Source:** https://github.com/pascalkuthe/OpenVAF (GPL-3.0)
**Build script:** `build/build-openvaf.sh --tag OpenVAF-v23.5.0`

OpenVAF compiles Verilog-A compact model files to OSDI shared objects usable
by circuit simulators (ngspice with the OSDI prototype, Melange). It is a Rust
project that links LLVM statically at build time, producing a single
self-contained binary with only glibc + libstdc++ + libgcc_s NEEDED at runtime
-- no bundled libs, no runtime LLVM dep.

### The LLVM version constraint (why a prebuilt LLVM 15 is required)

OpenVAF 23.5.0 targets **LLVM 13-15**. LLVM 16 removed
`llvm/Transforms/IPO/PassManagerBuilder.h` and the corresponding legacy pass
manager C API (`LLVMPassManagerBuilder*`), which OpenVAF's `openvaf/llvm/`
FFI wrapper uses. The build box's `/usr/local` LLVM is version 23 (far too
new), and EL8's `llvm-compat-devel` only goes back to 17 (also too new).

The resolution is upstream's own **prebuilt LLVM 15.0.7** tarball
(`https://openva.fra1.cdn.digitaloceanspaces.com/llvm-15.0.7-x86_64-unknown-linux-gnu-FULL.tar.zst`),
which is built on CentOS 7 and runs on any Linux. The build script fetches it
once to `/tmp/llvm-15.0.7-openvaf/` and points `LLVM_CONFIG` + `LIBCLANG_PATH`
+ `PATH` at it. Static linking means the resulting binary has **zero LLVM
NEEDED** -- the prebuilt LLVM is a build-time-only tool, never shipped.

### Two patches required (both applied by the build script)

**Patch 1: `openvaf/llvm/build.rs` -- robust version parsing.**
The build script's version parser does `version.split('.')` and `parse()` on
each component. Our prebuilt LLVM reports `15.0.7` cleanly, but the build
box `/usr/local` LLVM reports `23.0.0git` and the `git` suffix fails
`u32::parse()`. The patch strips non-numeric characters from the patch
component before parsing:
```rust
// Before:
let patch: Result<u32, _> = patch.parse();
// After:
let patch: Result<u32, _> = patch.chars().take_while(|c| c.is_ascii_digit()).collect::<String>().parse();
```

**Patch 2: `openvaf/osdi/stdlib.c` -- NO_STD function declarations.**
This file compiles with `-DNO_STD` (no standard headers) but calls `strlen`,
`malloc`, `memcpy`, `strcmp`, `realloc`, `log`. Older clang tolerated
implicit declarations; clang 15 (from the prebuilt LLVM) in C99 mode rejects
them as errors. The patch adds `extern` declarations for the six functions
inside the `#ifdef NO_STD` block.

Both patches are applied idempotently (grep before apply) so `--reuse-build`
works. If upstream fixes either, the patch is silently skipped.

### Prerequisites

```bash
source /opt/rh/gcc-toolset-14/enable
# cargo 1.64+ (the loadout's 1.96 works), zstd to decompress the LLVM tarball
# The build script fetches the prebuilt LLVM 15 automatically on first run.
```

### Build

```bash
./build/build-openvaf.sh --tag OpenVAF-v23.5.0
./build/build-openvaf.sh --tag OpenVAF-v23.5.0 --reuse-build   # skip cargo build if tree exists
```

The build takes ~30s with warm deps, ~10 min cold. The release profile has
`debug = true` (for good backtraces), so the unstripped binary is ~230 MB;
after stripping it is ~58 MB.

### Runtime library requirements

| Library | Source | Notes |
|---------|--------|-------|
| `libstdc++.so.6` | EL8 system | Never bundle (per policy); GLIBCXX_3.4 floor |
| `libgcc_s.so.1` | EL8 system | Never bundle (per policy) |
| `libdl.so.2` | EL8 glibc | Always available |
| `libpthread.so.0` | EL8 glibc | Always available |
| `libm.so.6` | EL8 glibc | Always available |
| `libc.so.6` | EL8 glibc | Always available |

No bundled libs. Max glibc symbol: **GLIBC_2.28** (at the EL8 floor exactly).
Max C++ ABI: **GLIBCXX_3.4** (GCC 3.4 era -- no newer-than-EL8 concern).

### Packaging

`strip` -> `patchelf --set-rpath '$ORIGIN/../lib64:$ORIGIN/../lib'` ->
`bzip2` -> `payload/el8.x86_64.glibc2p28/bin/openvaf.bz2`.

RPATH is harmless (no bundled libs to find), set for consistency with the
repo convention. The `loadout_package_bin` helper in `build/lib.sh` handles
the strip -> patchelf -> bzip2 chain.

### Smoke test (functional, not --version)

`--version` prints `openvaf 23.5.0` but proves nothing about compilation. The
build script compiles `integration_tests/CURRENT_SOURCE/current_source.va`
(a simple ideal current source) and asserts a valid OSDI shared object is
produced:
```bash
openvaf integration_tests/CURRENT_SOURCE/current_source.va
# must produce integration_tests/CURRENT_SOURCE/current_source.osdi (ELF shared object)
```

### Install

```bash
./loadout install openvaf
```

Installs `openvaf` to `<prefix>/bin/`. Member of `@eda` (alongside openroad,
iverilog, gtkwave, klayout, verilator, yosys). Also swept into the full
`@shared-all` tree via the `@all` synthetic group.

### Updating

```bash
./build/build-openvaf.sh --tag OpenVAF-v<NEW>
# The script re-fetches the prebuilt LLVM 15 if /tmp/llvm-15.0.7-openvaf is gone.
# Run the post-payload chain after:
./build/strip-all-elf-binaries
python3.15 build/gen-installed-sizes
python3.15 build/gen-content-manifest
```

If a future OpenVAF release drops the legacy pass manager (migrating to the
new LLVM pass manager), the LLVM version constraint loosens and the prebuilt
LLVM 15 fetch can be dropped. Check `openvaf/llvm/wrapper/OpenVafWrapper.cpp`
for `PassManagerBuilder.h` -- if the include is gone, LLVM 16+ is fine.

## GUI wrapper env block (shared, for any bundled GUI launcher)

`build/gui-wrapper-env.sh` is the single source of truth for the
env-adaptation every GUI wrapper needs (host-GL probe + platform-gated
Mesa/GLVND fallback + host-fontconfig LD_PRELOAD + the
LOADOUT_GUI_HOST_GL / LOADOUT_GUI_HOST_FONTCONFIG / LOADOUT_GUI_LIB64
knobs). Consume it by INLINING at build time -- the installed wrapper
must stay a self-contained script with no repo dependency:

```sh
GUI_ENV_BLOCK="$(cd "$(dirname "$0")" && pwd)/gui-wrapper-env.sh"
cat > "$stage/yourtool" <<'HDR'
#!/bin/sh
# ... header comment ...
bin_dir=$(CDPATH= cd "$(dirname "$0")" && pwd -P) || exit 1
prefix=$(CDPATH= cd "$bin_dir/.." && pwd -P) || exit 1
HDR
cat "$GUI_ENV_BLOCK" >> "$stage/yourtool"
cat >> "$stage/yourtool" <<'FTR'

exec "$real_binary" "$@"
FTR
```

The block requires $prefix set beforehand and never tramples
caller-set values. Rationale + failure catalogue: see the block's own
header comment and the AGENTS.md GUI WRAPPER SHARED BLOCK paragraph.

**Composition invariant:** every fragment you concatenate into a wrapper must
end in a newline. A fragment whose last line has no newline fuses with the next
fragment's first line -- `cat gui-wrapper-env.sh gtk3-launcher-env.sh` shipped
`unset _host_fc _fc_mode# build/gtk3-launcher-env.sh ...` in the gtkwave/gvim/
twinwave/rtlbrowse/mate-terminal wrappers: it still runs, but leaks `not a
valid identifier` to stderr and leaves `_fc_mode` set. `tests/prebuilt-binaries`
asserts fragment newline-termination and scans every installed wrapper for the
fused line (found by the marktext composition smoke).

Users of it today: build-surfer.sh, build-klayout.sh (13 launchers, via the
`loadout_gui_env` template marker), build-gvim.sh (source
`build/gvim-launcher.sh`), build-gtkwave.sh (3 frontends), build-xfce4-terminal.sh,
build-magic.sh, build-xschem.sh, and the committed composed
`build/mate-terminal/mate-terminal-launcher.sh`. wezterm and marktext are
retired from the registry.

### Child-environment restore shim (`libloadout-preload-restore.so`)

The host-fontconfig LD_PRELOAD must not follow the app into its children. The
block preloads the shim FIRST and records the caller's LD_PRELOAD in
`LOADOUT_CALLER_LD_PRELOAD` (set, possibly empty) or
`LOADOUT_CALLER_LD_PRELOAD_UNSET`; the shim's constructor restores that value
(or unsets it) after ld.so has mapped the preloads but before main(), then
unsets both helper variables. Source: `build/gui-preload-restore.c`.

Build it inside the EL8 container and install it with `gui_libs` (every
consumer of the block hard-depends on gui_libs; the payload file alone is not
enough -- `payload/packages.json` gui_libs `libs` must list
`libloadout-preload-restore.so`):

```sh
build/build-shell build/build-gui-preload-restore.sh
```

The script compiles with the payload's `cc`/`strip`, asserts the NEEDED
closure is base-only (`libc.so.6` and `libdl.so.2`), stage-verifies the restore contract, and
writes `payload/el8.x86_64.glibc2p28/lib64/libloadout-preload-restore.so.xz`.
No `--tag`: the shim has no upstream version to track.

The GTK3 wrappers also preload this shim when they need to override the
display backend, GIO module directory or MATE keyfile backend, independently
of host Fontconfig. The EL8 GDK and GIO libraries consult `g_getenv` for
these three values. The shim consumes the private `LOADOUT_APP_*` inputs at
startup. It checks the calling library with `dladdr` only for pinned keys.
GDK reads its X11 setting and GIO reads its module or settings override.
MATE enumerates the names in the environment and consults GLib again to
assemble child values. Its own lookups must see the caller's settings, even
when the caller exported an empty value.
Run `build/build-shell build/refresh-gui-wrappers --gtk3` after changing
`build/gtk3-launcher-env.sh`. The MATE launcher source also supplies the
keyfile setting after that block. Verify both fragments with
`tests/gui-preload-restore`, which probes the shipped terminal launchers.

### Refreshing shipped wrappers after a block edit

The block is inlined verbatim, so editing it does not change any wrapper that
was already built. Re-running every app's build script (cargo/Qt/source) just
to rewrite shared shell is the wrong cost; `build/refresh-gui-wrappers`
rewrites only the block, byte-verified:

```sh
build/build-shell build/refresh-gui-wrappers          # apply
build/build-shell build/refresh-gui-wrappers --check  # verify (T1 gate)
```

It reads the previous block from `git show HEAD:build/gui-wrapper-env.sh`
(`--old-block FILE` / `--rev REV` override), rewrites:
`build/gvim-launcher.sh`, `build/mate-terminal/mate-terminal-launcher.sh`,
`payload/<platform>/bin/{gvim,gtkwave,rtlbrowse,surfer,twinwave,xfce4-terminal,xschem}.xz`,
and the wrappers inside `runtime/{klayout,magic,mate-terminal}.tar.xz`. Every
target must contain the old block exactly once or the tool refuses. It then
runs `build/strip-all-elf-binaries`, which re-tars the archives canonically
(pinned mtime/ownership), updates `.strip-manifest`, and regenerates
`payload/installed-sizes.json` + `.content-manifest`. Add a new GUI consumer to
the tool's `DIRECT` / `ARCHIVES` / `SOURCES` tables when one adopts the block;
`tests/gui-preload-restore` fails if a shipped wrapper is left stale.

A wrapper whose tree has no shim (older `gui_libs`) keeps the old pin -- the
block only adds the shim when the file exists, so a partial install never
loses fontconfig rendering. The same fallback applies when the shim path
contains a space or colon: LD_PRELOAD is an unquoted space/colon-separated
list, so such a path cannot be expressed (an install under a prefix with a
space keeps the pre-fix child inheritance).

## strace 7.2 (added 2026-09-05)

EL8 ships strace 5.18 (2022) with stale syscall decode tables; farm nodes
run 6.x kernels where old strace prints bare syscall numbers. Source build,
current upstream: `build/build-strace.sh --tag 7.2` (github releases
tarball, version pinned by the built binary's own `strace -V`).

- `--without-libunwind --without-libselinux`: libunwind is EPEL-only;
  libselinux.so.1 is present on EL8 but ABSENT on newer distros (CachyOS
  ceiling gate: loader hard-fails). Both serve only `-k`/`-Z`, unused by
  strace-ui. Remaining NEEDED is glibc + libtinfo (already an unclaimed
  lib64 stem, resolved via RPATH).
- Stage-verify runs the EXACT flag set strace-ui shells out with (probe
  confirmed EL8's 5.18 also accepts it, but 7.2 decodes modern kernels).
- Payload: `bin/strace.bz2` 488K. Registry: non-optional (lands in @shared).

## strace-ui b48e51a + OxCaml toolchain (added 2026-09-05)

Upstream `janestreet/strace_ui` (branch `oxcaml`): 7 commits, no tags, so
`--tag` takes the commit hash (nedit-ng precedent). Recipe:
`build/build-strace-ui.sh --tag <hash>`. ~35 min (compiler ~10 + ~260 opam
pkgs ~15 + dune). Pins: strace_ui commit + `OX_REPO_COMMIT` (oxcaml
opam-repository -- pins compiler 5.2.0minus39 and the Jane Street set).

Build-time-only closure (never ships): opam 2.5.2 static binary, OxCaml
switch (264 installed pkgs, ~10G, trap-deleted after), dune from the
switch. Dockerfile absorptions (grand-image rule): `rsync` (oxcaml-compiler
`make install` dies 127 without), autoconf 2.72 from GNU source (distro
2.69 fails oxcaml-compiler's configure.ac which needs >= 2.71; installed
to /usr/local so 2.69 stays for everyone else).

- `dune build --profile release`: dev profile fails warning-69-as-error
  in src/virtual_list.ml on this compiler.
- Dune declares `(modes byte exe)`: build emits main.bc (351M, needs
  ocamlrun -- NEVER packaged) and main.exe (native, shipped). Stripped
  76.8M -> 49.9M, bz2 12.7M single file (no chunking).
- Linkage: NEEDED is glibc + libstdc++ + libgcc_s ONLY (re2 static, no
  libunwind). GLIBCXX tops at 3.4.21 inside EL8's 3.4.25 -- host copy wins,
  no static hackery. Script asserts NEEDED allow-list + C++ ceiling +
  glibc <= 2.28 on every rebuild.
- `-version` prints NO_VERSION_UTIL exit 0 by upstream design (smoke probe
  + farm-versions pin the marker; real pin is the commit in packages.json).
- Render proof requires a winsize-set pty (40x120): a 0x0 pty (docker exec
  without -t, bare pty.fork) paints NOTHING -- harness artifact, not a
  binary bug. The build script's inline python driver sets winsize and
  requires a Syscalls/Details/execve frame against the staged strace.
- Registry: optional (niche TUI), `depends: [strace]`. No wrapper needed
  (single native binary, no bundled libs, no env block).

## mermaid-ascii 1.6.1 -- terminal mermaid-to-ASCII renderer (Go static prebuilt, added 2026-09-19)

mermaid-ascii (github.com/AlexanderGrooff/mermaid-ascii) renders mermaid
flowcharts as ASCII boxes on stdin/stdout. Upstream tags carry NO `v` prefix,
so the update-prebuilt URL template spells `{ver}` bare:

```text
source: https://github.com/AlexanderGrooff/mermaid-ascii/releases/download/1.6.1/mermaid-ascii_Linux_x86_64.tar.gz
sha256: 9c2844824635415982a8d34be301a0abb1f64599f019892f7d844c4620ce8d41 (matches the published checksums file)
members: LICENSE, README.md, mermaid-ascii (bare binary name)
```

`file` says statically linked Go, already stripped -- no glibc floor to clear,
no RPATH, no patchelf (the updater prints `static ELF, no patchelf`), no libs.
Packaging is the plain glow-pattern download path, run INSIDE the loadout-build
container (the image ships only python3.6, so drive the updater with the warm
bootstrap interpreter):

```bash
build/build-shell /repo/.loadout-bootstrap/bin/python3.15 ./build/update-prebuilt mermaid-ascii=1.6.1
# download -> extract mermaid-ascii -> strip -> static, no patchelf -> bzip2
# payload/el8.x86_64.glibc2p28/bin/mermaid-ascii.bz2 (13.5 MB installed)
```

Then the standard chain, same container: README row (by hand -- descriptions
are hand-owned), completion regen, strip-all-elf-binaries, gen-installed-sizes,
gen-content-manifest.

- packages.json `kind: bin`, `tags: [diagram,mermaid,ascii]`, member of
  `@core-cli` next to glow; non-optional, so synthetic `@shared` (and
  transitively `@shared-all`) reaches it.
- **Not in build/verify-binaries:** the mirrored registry there covers only a
  subset of update-prebuilt tools -- glow itself has no entry either (absent
  tools report SKIP `not in verify-binaries registry`). No mirror added.
- **Not in farm-versions:** the binary has NO version output at all --
  `--version` prints `Error: unknown flag: --version` and exits nonzero, and
  no other flag reports one either (gocheat precedent: version tracked only in
  packages.json). check-versions lists such packages as n/a, which is accepted.
- Smoke is functional, not flag-based: `printf 'graph LR\nA --> B\n' | mermaid-ascii`
  exits 0 and draws ASCII boxes. The tests/prebuilt-binaries default probe
  (`--version`, `-V`, `-version`, `--help` in order) passes on `--help`.

Install: `./loadout install mermaid-ascii` (also in `@core-cli` and the full
`@shared-all` tree).

## netlistsvg 1.0.2 -- Yosys-netlist-to-SVG renderer (pure-Node runtime archive, added 2026-09-19)

netlistsvg (Neil Turley, github.com/nturley/netlistsvg) renders Yosys
`write_json` netlists as SVG schematics. 1.0.2 (2020, GitHub tag `v1.0.2`) is
still the latest upstream release and the Yosys-ecosystem standard render path.
Upstream ships NO release assets, so the npm tarball IS the source:

```text
source: https://registry.npmjs.org/netlistsvg/-/netlistsvg-1.0.2.tgz
sha512: g6E7Q58HLevr+ls7FZTMf1xT3iXXxUVD+s7I4ijGKH+bhaobjnZbzKAi+Ex1AlNWK7fzujz3x4V3xMKOGiWfQw==
package.json bin map: {"netlistsvg": "bin/netlistsvg.js", "netlistsvg-dumplayout": "bin/exportLayout.js"}
```

Build: `./build/build-netlistsvg.sh --tag 1.0.2`, modeled on
`build-typescript-language-server.sh` (fetch_npm + dist.integrity sha512
verification, ELF guard, absolute-node sh wrappers, tar.bz2 packaging). One
structural difference: the package ships no lockfile, so the script resolves
production deps at build time with the loadout node/npm (network allowed at
build time, container only) via `npm install --omit=dev --no-audit --no-fund`
inside the staged package dir, then vendors the whole tree
(`lib/node_modules/netlistsvg/` with `node_modules/` intact) into
`payload/el8.x86_64.glibc2p28/runtime/netlistsvg.tar.bz2` (2.3M archive,
13601068 B installed). The installed tree is fully offline. Built with loadout
node v26.8.2 / npm 11.19.1, `added 78 packages`. Resolved production closure
(`npm ls --omit=dev`, pinned for reproducibility):

```text
netlistsvg@1.0.2
+-- @types/clone@0.1.30
+-- @types/json5@0.0.30
+-- @types/lodash@4.17.25
+-- ajv-errors@1.0.1
+-- ajv@6.15.0
+-- clone@2.1.2
+-- elkjs@0.3.0
+-- fs-extra@1.0.0
+-- json5@0.5.1
+-- lodash@4.18.1
+-- onml@0.3.1
`-- yargs@6.6.0
```

Wrappers mirror the TLS shape exactly (self-contained sh, exec loadout node by
absolute path so GUI-launched shells need no PATH setup):

```sh
PREFIX=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
exec "$PREFIX/bin/node" "$PREFIX/lib/node_modules/netlistsvg/bin/netlistsvg.js" "$@"
```

`bin/netlistsvg-dumplayout` is the same shape over `bin/exportLayout.js`.

- packages.json `kind: bin`, `bins: [netlistsvg, netlistsvg-dumplayout]`,
  hard `depends: [nodejs]`, `tags: [eda, yosys, svg]`, member of `@eda`;
  non-optional, so synthetic `@shared` (and transitively
  `@shared-all`) reaches it -- verified via `./loadout resolve`.
- **Not in farm-versions:** neither CLI exposes a version -- `--version` and
  `--help` both exit 1 under yargs 6 (the `demand(1)` input-file validation
  fires before help/version handling, printing `usage: ... input_json_file`
  plus `Not enough non-option arguments`). Verified empirically against the
  staged tree with loadout node; gocheat precedent applies (version tracked
  only in packages.json; check-versions reports n/a, accepted).
- Smoke is functional, not flag-based (`--help` proves nothing here either):
  a hand-written Yosys `write_json`-shaped fixture (modules/top, ports a/b/y,
  one `$and` cell, netnames) renders via
  `netlistsvg fixture.json -o out.svg` (exit 0) and the output contains `<svg`
  (build script asserts this; the fixture text lives inline in the script).

Install: `./loadout install netlistsvg` (pulls `nodejs`; also in `@eda` and
the full `@shared-all` tree).

## librelane 3.0.6 -- LibreLane ASIC flow infrastructure (python-tool, added 2026-09-20)

librelane (librelane.org, github.com/librelane/librelane) is the Python-layer
successor to OpenLane 2: Classic/Chip reference flows, configuration DSL, and
step/state/CLI machinery. 3.0.6 ships a pure `py3-none-any` wheel
(`Requires-Python: >=3.10`; ours is 3.14).

Python layer ONLY. Upstream's own Python-only install is documented as
"advanced, not recommended" because flows shell out to compiled EDA tools and
PDKs -- this bundle ships the Python layer with its FULL wheel closure and
none of the tools/PDK. Bring your own OpenROAD/Yosys/KLayout binaries and PDK
(the Nix and Docker installs remain the supported full environments).
Tools/PDK are explicitly out of scope for this package.

### Console scripts (uv launchers come from these)

`librelane-3.0.6.dist-info/entry_points.txt` declares six console scripts, and
`bins` mirrors them 1:1 (the documented `python -m librelane` CLI is the same
`librelane.__main__:cli` object as the `librelane` launcher):

```text
librelane=librelane.__main__:cli
librelane.config=librelane.config.__main__:cli
librelane.env_info=librelane:env_info_cli
librelane.help=librelane.help.__main__:cli
librelane.state=librelane.state.__main__:cli
librelane.steps=librelane.steps.__main__:cli
```

### Wheel closure (29 distributions, machine-verified)

Resolved for cp314/Linux with the `packaging` marker evaluator over the
wheelhouse: 29 visited, zero missing, zero spec conflicts. Bundled versions
(`payload/el8.x86_64.glibc2p28/wheels/`):

```text
librelane 3.0.6, ciel 2.6.1 (<3 bound honored -- pip's unconstrained
resolve picks 3.0.0, which violates librelane's ciel>=2.3.1,<3), click 8.2.1
(<8.3 bound -- the house 8.4.x wheels do NOT satisfy it; both coexist, uv
picks per-env), cloup 3.1.0, deprecated 1.3.1, httpx 0.28.1, klayout 0.30.12,
lln-libparse 0.56.0 (source-built, see below), lxml 6.1.3, psutil 7.2.2,
pyyaml 6.0.3, rapidfuzz 3.14.6, rich 15.0.0, semver 3.1.0, yamlcore 0.0.4,
anyio 4.15.1, certifi 2026.7.22, h11 0.16.0, httpcore 1.0.9, idna 3.20,
typing-extensions 4.16.0, markdown-it-py 4.2.0, mdurl 0.1.2, pcpp 1.30,
pygments 2.21.0, wrapt 2.4.1, zstandard 0.25.0, wheel 0.48.0, packaging 26.3
```

`wheel` + `packaging` are load-bearing, not incidental: lln-libparse's
METADATA has `Requires-Dist: wheel`, and wheel 0.48 requires
`packaging>=24` -- without both, `uv tool install --no-index` fails
resolution. (Two false-positive gaps in a naive METADATA scan:
`exceptiongroup` is `python_version < "3.11"`-gated and `inspect2` is
`python_version < "3"`-gated; neither applies to 3.14.)

Download pattern (all acceptable platform tags, per the wheel-download rule):

```bash
PIP_REQUIRE_VIRTUALENV=0 python3.15 -m pip download "librelane==3.0.6" \
  --platform manylinux_2_28_x86_64 --platform manylinux2010_x86_64 \
  --platform manylinux2014_x86_64 --platform manylinux1_x86_64 \
  --platform any --python-version 3.14 --only-binary :all: \
  -d payload/el8.x86_64.glibc2p28/wheels/ --no-deps
# then each direct dep WITH deps (librelane itself must stay --no-deps:
# lln-libparse is sdist-only and breaks --only-binary resolution)
```

### klayout wheel decision: bundle the upstream wheel, do NOT shim pymod

`klayout==0.30.12` is pinned to match the source-built KLayout 0.30.12 in
this repo. Upstream's
`klayout-0.30.12-cp314-cp314-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl`
is bundled as-is (byte-identical to the previously verified trial download).
Floor evidence: the `manylinux_2_27` tag implies glibc <= 2.27 < 2.28 floor,
and the extension `.so` files are self-contained (RPATH-resolved, no host
beyond glibc/libstdc++). Live proof under our python3.15: `import klayout`
plus `from klayout.rdb import ReportDatabase; ReportDatabase(...)`
constructs. The source-built tree's `lib/klayout/pymod` serves the bundled
runtime's embedded interpreter and is NOT wired into the uv venv.

### lln-libparse 0.56.0: EL8 source build (the one sdist-only dep)

PyPI carries lln-libparse wheels for cp38-cp313 only (manylinux_2_27/2_28,
i.e. upstream itself targets our floor) -- no cp314 wheel exists, so the
cp314 wheel is built from the sdist in the `loadout-build` container:

```bash
sdist: https://files.pythonhosted.org/packages/17/28/70011f1ad509af0d481c581c07243e20ee47e808873709405f28a589d42d/lln_libparse-0.56.0.tar.gz
```

Recipe (base gcc 8.5.0 is sufficient; do NOT enable gcc-toolset-14):
venv from the bootstrap python3.15, `pip install "pybind11==2.13.6"
setuptools wheel` (pybind11 3.x needs CMake; 2.13.6 is setuptools-only),
then `setup.py bdist_wheel` with `CC=gcc CXX=g++`. Two container traps,
both from the bootstrap python baking the portable-python build flags into
sysconfig: (1) the baked `CC` points at the host LLVM/clang path, which does
not exist in the container -- hence the gcc override (without it pybind11's
`auto_cpp_level` dies "Unsupported compiler"); (2) the baked CFLAGS carry
`-fuse-ld=lld`, which setuptools appends to (env `CFLAGS`/`LDFLAGS` do NOT
replace baked flags), and lld is not installed -- hence a `fakebin/ld.lld ->
/usr/bin/ld` symlink on PATH so GNU ld does the final link. Then `strip`
the `_libparse` `.so` and retag `linux_x86_64` ->
`manylinux_2_28_x86_64` (edited `dist-info/WHEEL` Tag + regenerated zip and
RECORD). The retag is honest: audit shows NEEDED = libstdc++/libm/libgcc_s/
libpthread/libc only, no RPATH, max symbol versions GLIBC_2.14,
GLIBCXX_3.4.21, CXXABI_1.3.11 -- same system-only closure class as z3/yosys.

Result: `lln_libparse-0.56.0-cp314-cp314-manylinux_2_28_x86_64.whl`.

### Registry, groups, farm-versions

- packages.json `kind: python-tool`, `uv_tool: librelane`, `bins` = the six
  console scripts, `wheels` = the 29-distribution closure above,
  `version: 3.0.6`, `tags: [eda, flow, asic]`, hard
  `depends: [portable-python, uv]` (satisfies the registry-integrity
  python-tool convention check). Member of `@eda` next to
  yosys/sby/z3/bitwuzla (`./loadout resolve @eda` = 19 packages incl.
  librelane); non-optional, so synthetic `@shared` reaches it.
- farm-versions entry (the CLI exposes a clean parseable version, so no
  gocheat-style skip): `strategy_flag(["--version"],
  r"LibreLane v([0-9]+\.[0-9]+\.[0-9]+)")` against
  https://github.com/librelane/librelane.

### Smoke (level-1, dest-dir install, restricted PATH)

`TMPDIR=/var/tmp ./loadout install librelane --dest-dir
/var/tmp/loadout-librelane-test -y` rc=0 (`installed: librelane`). Through
the installed absolute paths with `env -i PATH=/usr/bin:/bin`: all six
launchers `--help` exit 0, `python -m librelane --help` exit 0,
`python -m librelane --version` prints `LibreLane v3.0.6`,
`Flow.factory.get('Classic')` imports, and
`from klayout.rdb import ReportDatabase` constructs, all exit 0.

### Updating

Re-run the download pattern above (mind the ciel/click upper bounds), check
PyPI for a cp314 lln-libparse wheel first and only rebuild from source if
still absent, then the standard post-payload chain (sizes, manifest,
completion, readme-table --check).

### Re-pinned to 3.0.14, and the end-to-end blockers found behind it (2026-09-22)

Re-pinned from 3.0.6 to **3.0.14** (`librelane-3.0.14-py3-none-any.whl`, same
`py3-none-any` shape, same wheel-closure method; offline install verified).

Running the flow for real then exposed four defects that a version bump and a
`--help` smoke cannot see. All four are fixed; the details are worth keeping
because each is a CLASS of bug, not a one-off.

**1. yosys `-y` argv contract.** LibreLane's `Yosys.JsonHeader` /
`Yosys.Synthesis` steps run `yosys -y <script>`, and `kernel/driver.cc:530-553`
is authoritative: `sys.argv = [scriptfile] + special_args`, where `special_args`
is everything after a literal `--`. The wrapper was passing the whole original
argv, so the script saw the wrong `sys.argv` and dropped into interactive mode.
Fixed in `build/yosys/yosys-wrapper`; the build smoke now runs a script shaped
like the real `scripts/pyosys/json_header.py` and asserts
`sys.argv == [script, --config-in, cfg]`.

**2. The `libpython3.15.so.1.0` `.dynsym` defect.** See the portable-python
section elsewhere in this file -- invalid `st_shndx` on 1822 entries (205 OBJECT
and 1617 FUNC) made `openroad -python` SIGSEGV at stage 16.

**3. `openroad`'s ICU dependency was undeclared.** The binary NEEDs
`libicudata/libicui18n/libicuuc.so.60`. The payload already carried all three
(as `gui_libs`' files) but the openroad registry entry did not list them, so a
minimal install had no ICU on the loader path. Now declared; see the OpenROAD
section elsewhere in this file for why the build script must NOT re-package
them.

**4. `openroad -python` helper scripts could not import their dependencies.**
With 1-3 cleared the flow ran 17 stages and then died at
`Odb.SetPowerConnections`: `librelane/steps/odb.py` runs ODB steps as
`openroad -python <script>`, and openroad executes that script with its EMBEDDED
interpreter -- in this bundle, portable-python, which ships no click/rich/yaml.
The odbpy scripts import all three (`power_utils.py` -> `reader.py`). LibreLane's
own venv has them, but a venv's site-packages is NOT on a subprocess's sys.path:
only PYTHONPATH crosses that boundary, and LibreLane only appends its scripts
dir to it.

Fix lives in the installer, not in more bundling:
`_UV_TOOL_LAUNCHER_PYTHONPATH` + `_wrap_uv_tool_launchers()` in
`loadout_main.py`. After `uv tool install`, uv's `<bin>/librelane` symlink is
replaced by a small sh wrapper that PREPENDS the tool venv's site-packages to
PYTHONPATH and execs the real console script. Prepending (never replacing) is
load-bearing: LibreLane appends its scripts dir to whatever PYTHONPATH it
inherits and must keep resolving. The wrapper is idempotent -- it refuses to
wrap an already-wrapped launcher, so reinstalls are safe -- and adding the same
treatment for another uv_tool package is one table entry.

Result: the smoke advanced from stage 17 to **stage 32**
(`OpenROAD.RepairDesignPostGPL`), i.e. through every Odb.* step.

### Remaining smoke failure is NOT a packaging defect

After all four fixes, `librelane --smoke-test` fails at
`OpenROAD.RepairDesignPostGPL` with `[DPL-0038] Utilization greater than 100%,
impossible to legalize`. Measured against the reference image
(`ghcr.io/librelane/librelane:3.0.14`, which completes the smoke in 73 distinct
stages), the inputs to that stage are identical -- same floorplan utilization
(0.457), same global-placement result (52.040%, Movable area 3294.410 um^2),
same `repair_design -verbose -max_wire_length 0.0 -slew_margin 20.0 -cap_margin
20.0` flags, and the first 32 stages match the reference's first 32 exactly. The
repair then diverges: ours finds 37 slew + 35 cap violations and inserts 4353
buffers; the reference finds 2 slew violations and inserts 25.

So this is a TOOL-VERSION behavior difference, not a broken bundle (packaging is
proven clean by the 32 identical stages):

| tool | this bundle | librelane 3.0.14 image |
|---|---|---|
| Verilator | 5.052 | 5.044 |
| Yosys | 0.69 | 0.62 |
| OpenROAD | 26Q3 (tag) | git `dcf36133` (2026-02-17 snapshot) |

Do not chase the toolchain blindly over this stage; isolate which tool produces
the extra violations first (see HANDOFF for the three options).

## btop 1.4.8 -- theme set + btop-theme-tour (added 2026-09-21)

btop's binary was already a payload member (EL8 source build, dynamic GNU).
What this section documents is everything **around** the binary: the bundled
theme directory, `btop-theme-tour`, and the two silent failure modes that
made them necessary.

### Binary: EL8 source build (upstream musl asset segfaults)

Upstream's `btop-x86_64-unknown-linux-musl.tar.gz` segfaults on `--version`
(exit 139, verified 2026-12-10 on 1.4.8) -- do not ship it via
build/update-prebuilt. Source-build instead, in the EL8 container
(gcc-toolset-14 is required: 1.4.8 needs `-std=c++23`, which base g++ 8.5
rejects; the shipped NEEDEDs stay the EL8 system set):

```bash
git clone --depth 1 --branch v1.4.8 https://github.com/aristocratos/btop /cache/btop-src
build/build-shell sh -c 'source /opt/rh/gcc-toolset-14/enable; cd /cache/btop-src \
  && make -j"$(nproc)" STATIC= GPU_SUPPORT=true RSMI_STATIC= \
  && strip bin/btop && patchelf --set-rpath "$ORIGIN/../lib64:$ORIGIN/../lib" bin/btop'
# then xz-preset-6 bin/btop into payload bin/btop.xz, stamp packages.json,
# and refresh the theme archive: build/build-shell python3.15 ./build/build-btop.py --tag 1.4.8
```

### The two silent failures

1. **Empty theme directory.** btop resolves its theme directory from the REAL
   binary's path -- `/proc/self/exe` -> `<dir>/../share/btop/themes`, then
   `/usr/local/share/btop/themes`, then `/usr/share/btop/themes`
   (`src/btop.cpp`, v1.4.7). The payload installs the binary at
   `<root>/bin/btop`, so the first candidate is
   `<root>/share/btop/themes` -- which the payload never populated. On a
   farm node with no `/usr/share/btop`, btop's Options menu shows a two-entry
   list ("Default"/"TTY") and prints nothing: no error, no warning, no log
   line. `btop --version` stays green throughout.
2. **A config naming a missing theme.** `color_theme` that matches no `.theme`
   stem renders `Default_theme` silently. Only a check that cross-references
   the config against the shipped set catches that pair drifting.

### Layout

| Path | Owner | Notes |
|---|---|---|
| `<root>/bin/btop` | package | real ELF, no wrapper |
| `<root>/bin/btop-theme-tour` | package | script, `bin/*.bz2` |
| `<root>/share/btop/themes/*.theme` | package | 84 themes, from `runtime/btop-themes.tar.bz2` |
| `~/.config/btop/btop.conf` | env-btop | managed config |
| `~/.config/btop/themes/` | user | never touched -- hand-downloaded themes live here |

### Why there is no btop wrapper

Passing `--themes-dir` would have made the bundled directory explicit, but
`Theme::updateThemes()` searches `custom_theme_dir` -> `user_theme_dir` ->
`theme_dir` (`src/btop_theme.cpp`), so the flag OUTRANKS `~/.config/btop/themes`
and would hide the user's own themes -- including the directory btop itself
writes to when a theme is picked from its Options menu. And because
`<real binary>/../share/btop/themes` is already a default, the explicit flag
buys nothing on any host where `/proc/self/exe` resolves. So `bin/btop` stays
the real ELF. Verified with strace under a sized pty: with an empty
`~/.config/btop/themes`, btop opens
`<root>/share/btop/themes/default_black.theme` -- resolved by itself,
no flags.

### Build / repack

`build/build-btop.py --tag 1.4.7` builds both artifacts:

- `payload/<platform>/runtime/btop-themes.tar.bz2` -- the theme tree staged as
  `share/btop/themes/*`, deterministic bytes (sorted entries, zeroed mtime,
  uid/gid 0, `GNU_FORMAT`, pinned bzip2 block size), so repacking unchanged
  themes does not churn `.content-manifest`. No ELF inside, so
  `strip-all-elf-binaries` records it as a tar-meta entry and leaves it alone.
- `payload/<platform>/bin/btop-theme-tour.bz2` -- `build/btop/btop-theme-tour`
  verbatim (plain script: no strip, no patchelf).

`build/build-btop.py --tag 1.4.7 --check` verifies: the archive exists and
holds exactly the shipped themes, every theme byte-matches
`envs/btop/themes/`, the tour bz2 matches its source, `env-btop`'s
`color_theme` exists in the shipped set, and the registry points at the
archive/sentinel/bins this script writes.

Themes are added by dropping a `.theme` file into `envs/btop/themes/` and
re-running the chain (repack -> strip-all -> sizes -> manifest ->
`build-btop.py --check`). Provenance of the 84 files (41 upstream + the
btop/bpytop collections + third-party sets with attribution) is recorded in
`envs/btop/README.md`.

### Smoke

`tests/prebuilt-binaries` carries the permanent regression:

- `btop-theme-tour` gets an explicit `PROBE_FLAGS` entry (`--version` is an
  unknown option, exit 2; `--help` is the real probe).
- `smoke_runtime_layout` proves, from the installed tree with no PATH help,
  that the themes directory holds the shipped set, that `btop-theme-tour
  --list` enumerates exactly those themes (its prefix resolution from argv[0]),
  and -- when `env-btop`'s config is installed alongside -- that the
  configured `color_theme` is one of them.

### Updating

Binary bumps go through `build/update-prebuilt` as before. A theme-set change
only needs `build/build-btop.py --tag <ver>` plus the standard post-payload
chain. The tour script is hand-owned (`build/btop/btop-theme-tour`); keep it
tab-free and shellcheck-clean.

## nethogs 0.9.0 -- per-process network bandwidth monitor (EL8 SOURCE build, C++14, added 2026-09-22)

A `top` for network traffic: per-process TX/RX rates, resolved from
`/proc/net/tcp*` inodes against `proc`'s fd table. Small, two upstream
dependencies (`libpcap` + `ncurses`), and both are handled below in different
ways -- this is the first member of `build-simple-c.sh` that also ships a
runtime LIBRARY, so its libpcap handling is the part worth reading.

Build: `build/build-simple-c.sh --tool nethogs --tag 0.9.0 --src <tarball>`
(run inside `build/build-shell`; `--src` wants the extracted-ready tarball from
`https://github.com/raboof/nethogs/archive/refs/tags/v0.9.0.tar.gz`, sha256
`5961bef2155c05695d2fe7e79aa11194981b5afd1cad9bf1f259c7f30d5487c3`).

### Why the build is trivial and the library is not

`make -C src -f MakeApp.mk nethogs VERSION=0.9.0` -- that is the whole build.
No configure, no autotools; the Makefile is hand-written. Two details:

- **Base gcc, not gcc-toolset-14.** nethogs is C++14 and needs nothing newer,
  so enabling the EL8 gcc 14 toolset would raise its `GLIBCXX` floor for no
  benefit. The script deliberately does NOT call `loadout_enable_gcc_toolset`.
  Result: max glibc symbol `GLIBC_2.17`.
- **`VERSION=` is passed explicitly.** The Makefile otherwise runs
  `./determineVersion.sh`, which does `git describe --tags` in a git checkout
  and falls back to parsing the DIRECTORY NAME (`nethogs-0.9.0` -> `0.9.0`).
  GitHub's tag tarball is not a git repo, so the fallback happens to work --
  but passing the version makes `-V` independent of how the tarball was
  unpacked.

`NEEDED` after the build: `libpcap.so.1 libncurses.so.6 libtinfo.so.6
libstdc++.so.6 libm.so.6 libgcc_s.so.1 libc.so.6`. `libncurses.so.6` and
`libtinfo.so.6` already ship as UNCLAIMED payload lib64 stems (the sqlite
readline arrangement), so the `$ORIGIN/../lib64` RPATH resolves them with
nothing new to bundle.

### The libpcap trap (this is the load-bearing part)

`libpcap.so.1` is NOT on every host: EL8 base ships it, but a newer distro may
not, and a farm node without it cannot capture a single packet. So it ships.

**Do not bundle the EL8 RPM.** It looks perfect -- soname `libpcap.so.1`, glibc
floor 2.28 -- but it carries `NEEDED libibverbs.so.1`, because the EL8 spec
calls `%configure --enable-rdma` (`libpcap.spec:61`). `libibverbs` is not
installed on EL8 base, is ABSENT from the CachyOS dev host, and drags in a
closure of its own. That library loads on neither a stock farm node nor the
ceiling-gate host, and `tests/prebuilt-binaries` would flag it as a loader
failure only at the point someone tried to run nethogs.

**Build the same upstream version with three flags off.** `libpcap 1.9.1` --
byte-identical to the tarball inside EL8's own `libpcap-1.9.1-5.el8.src.rpm`
(sha256 `635237637c5b619bcceba91900666b64d56ecb7be63f298f601ec786ce087094`;
upstream publishes `libpcap-1.9.1.tar.gz.sig`, RSA key
`1F166A5742ABB9E0249A8D30E089DEF1D9C15D0D`) -- configured with:

| flag | removes | why it is needed |
|---|---|---|
| `--disable-rdma` | `libibverbs.so.1` | configure only probes ibverbs when rdma != "no" (`configure:10920-10934`) |
| `--disable-bluetooth` | bluez sniffers | needs `bluetooth/bluetooth.h`, absent on EL8 base |
| `--disable-dbus` | `libdbus-1.so.3` | the BT-monitor probe links D-Bus (`configure:10846-10874`); that soname belongs to `gui_libs` and nethogs is not a GUI tool |

Result: `NEEDED` = `libc.so.6` alone, glibc floor `GLIBC_2.14`, soname
`libpcap.so.1`, 89 `pcap_*` symbols exported.

The script ASSERTS that outcome -- it fails the build if any NEEDED soname
other than `libc.so.6` appears. That guard is the point: a configure probe
finding a build-box library is invisible in the build log and shows up only as
a dead binary on someone else's machine.

Packaged as `payload/<platform>/lib64/libpcap.so.1.bz2`, stripped and with
RPATH `$ORIGIN` (it is a library in `lib64/`, so `$ORIGIN` is the correct rpath
-- the `$ORIGIN/../lib64` form belongs to the binaries). Installed as an
**unclaimed stem**: `_lib_selected` installs any stem no package claims, so it
needs no registry `libs` entry and is present on every install.

### The one thing a smoke test must not do

`nethogs -V` prints only ` version 0.9.0` -- no program name, leading space --
and `--version`/`--help` are NOT accepted (getopt, single dash only; both exit
1 with a usage dump to stdout). `farm-versions` therefore anchors on
`version ([0-9]+\.[0-9]+\.[0-9]+)`, and `tests/prebuilt-binaries` carries a
`PROBE_FLAGS` entry pinning `-V`.

A version probe proves nothing about this tool, though: it exercises no
capture, no inode resolution and no ncurses. The functional check run at
onboarding was

```
sudo ./payload-install/bin/nethogs -t -d 1 -c 2 <real-interface>
```

which must resolve at least one real PID (`unknown TCP/0/0` rows are the
kernel's, not a failure -- but a run that prints ONLY those has resolved
nothing). On the dev host it named a live Chrome NetworkService process, which
is the proof that `/proc` inode resolution works.

### Permissions

Capturing needs root, or `cap_net_admin`, `cap_net_raw`, `cap_dac_read_search`
and `cap_sys_ptrace`. The README and registry description say so; the loader
does not set capabilities (that is a site-policy decision, and file caps do not
survive the bz2/atomic-rename install path anyway).

## MarkText 0.20.0 -- markdown editor (Electron GUI shanghai repack, added 2026-09-23; 0.20.0 2026-10-06)

`marktext/marktext`, official Linux release `marktext-linux-0.20.0.tar.gz`
(148,821,600 bytes, sha256 `1eb1c4926c2e4c57ef5f91697d3be662f036ba6181e6a78210be4dda121278f5`,
from the GitHub release asset digest via `gh release view v0.20.0 --json assets`).
The script pins the tarball hash **per version** and refuses an unknown version
instead of reusing a stale hash -- the first 0.20.0 attempt failed on exactly
that stale-pin mistake.

Stable-release policy selects **v0.20.0** (the current stable release; the
earlier `v0.20.0-rc.5` prerelease was skipped).

### Why a repack and not a source build

Measured floors of the official 0.19.1 bundle (the same two addons were again
the only blockers in 0.20.0, rebuilt and stage-verified under EL8 Xvfb):

| component | upstream requirement | EL8 has | verdict |
|---|---|---|---|
| `marktext` (main ELF) | GLIBC_2.25 | 2.28 | OK |
| NSS usage | NSS_3.30 | 3.90 | OK |
| `ced.node` | **GLIBCXX_3.4.29** | 3.4.25 | FAIL |
| `native-keymap.node` | **GLIBC_2.34** | 2.28 | FAIL |

Both broken addons are loaded by a **top-level `require()`** in the bundled
main process (`out/main/index.js`), so the app cannot start at all on EL8 with
upstream bytes -- it is not a lazily-triggered or feature-gated failure. This
was confirmed the hard way: running the stock bundle on EL8 aborts inside
`Module._load`.

Rebuilding only those two addons against EL8 removes the problem entirely
(both land at GLIBC 2.14 / GLIBCXX 3.4.21). No Electron source build, no
Chromium build.

### Build prerequisites (baked into `build/Dockerfile`)

- **gcc-toolset-14** (`/opt/rh/gcc-toolset-14/enable`) -- both addons'
  `binding.gyp` request `-std=gnu++20`, which base gcc 8.5 rejects
  (`unrecognized command line option '-std=gnu++20'`).
- **python3.15 for node-gyp** -- node-gyp 10's bundled gyp uses PEP 572
  (walrus) syntax that EL8's Python 3.6 cannot even *parse*; `configure` dies
  with `SyntaxError: invalid syntax` inside `gyp/pylib/gyp/common.py`. The
  build script points `npm_config_python` at the loadout payload's
  cold-bootstrapped 3.14 instead of installing a second Python into the image.
- **node** from the loadout payload (`runtime/node.tar.bz2`) -- the image
  carries no system node. Note the payload node NEEDs `libatomic.so.1`, so the
  build script stages `payload/<plat>/lib64/*` onto `LD_LIBRARY_PATH` before
  invoking it.
- **nss, nspr, libsecret, libxkbfile, cups-libs, avahi-libs** runtime rpms
  (to co-locate from). cups-libs/avahi-libs are NOT installed by stock
  almalinux:8.10 -- the first "assume host" cut shipped without libcups and
  the Tier 3 gate caught it (`libcups.so.2: cannot open shared object file`).
- **xorg-x11-server-Xvfb + xdpyinfo** (real-window stage verify).

### Build

```bash
./build/build-shell build/build-marktext.sh --tag v0.20.0
```

Pinned inputs (all sha256-checked in-script):

- release tarball: see above
- `ced@2.0.0` npm tarball: `d6af33f18dd18ab1972b43c274d7b3c756371d48aca6514ad44cffe3d98252b9`
- `native-keymap@3.3.9` npm tarball: `f6f3844be47e4cf8b6f8b9cc7d9b4b1d76922485d5897e77e0e1119168609935`
- Electron headers target `42.1.0` (`NODE_MODULE_VERSION` **146** -- the
  bundle is Electron 42.1.0, so the addon ABI must match that, not the
  payload node's).

The native-keymap rebuild applies **MarkText's own patch**
(`patches/native-keymap+3.3.9.patch`, lifted straight out of the app's asar)
so the rebuild matches what the app expects rather than guessing.

### What the package ships

```
bin/marktext                              wrapper (prefix-derived)
lib/marktext/                             official bundle, 2 addons swapped
lib64/                                    co-located closure (16 libs)
share/applications/marktext.desktop
share/icons/hicolor/256x256/apps/marktext.png
```

### The closure (the load-bearing analysis)

Walking every ELF in the bundle gives 34 NEEDED sonames for the main binary
plus the addons' own. Bucketed:

- **app-local**: `libffmpeg.so` (the bundle's own; main ELF carries
  `RPATH=$ORIGIN`, so no wrapper export is needed to resolve it)
- **payload**: 20 sonames from `gui_libs` + `libgbm.so.1` from `mesa3d_libs`
- **glibc/C++ runtime**: host-provided by policy (7)
- **unbundled**: 9 -- and each got an explicit decision:

| soname | decision | why |
|---|---|---|
| `libnss3/libnssutil3/libsmime3/libssl3/libnspr4/libplc4/libplds4/libsoftokn3/libfreebl3/libfreeblpriv3/libnssdbm3` | **co-locate** | needed by the main ELF; NSS dlopens softoken/freebl from libnss3's own directory, so the family must land in one place |
| `libsecret-1.so.0` | **co-locate** | NEEDed by `keytar.node` |
| `libxkbfile.so.1` | **co-locate** | NEEDed by `native-keymap.node` -- a *new* runtime need created by our own rebuild |
| `libcups.so.2` | **co-locate** | direct NEEDED of the main ELF. EL8 AppStream `cups-libs`, but stock almalinux:8.10 does NOT install it -- the first "assume host" cut failed Tier 3 with `libcups.so.2: cannot open shared object file`. The rest of its closure (krb5/gnutls/selinux/audit/com_err/keyutils/crypt/z) IS in the EL8 base image and on newer hosts |
| `libavahi-client.so.3` / `libavahi-common.so.3` | **co-locate** | NEEDed by the co-located libcups; also absent from stock almalinux:8.10 |
| `libudev.so.1` | assume host | EL8 BaseOS `systemd-libs`, PRESENT in a stock image |
| `libgbm.so.1` | payload | `mesa3d_libs` already ships it (declared dependency) |

The co-located set goes to `<prefix>/lib64` (where `gui_libs` lands), each
stamped `RPATH=$ORIGIN`. `libnssckbi.so` is **deliberately excluded** -- same
hard rule as the firefox bundle: on EL8 it is a p11-kit proxy reading
distro-specific trust paths, and bundling it broke TLS on every non-EL8 host.

### The sandbox (why chrome-sandbox is deleted)

Chromium's setuid helper only works owned root:root mode 4755 -- impossible in
a no-root per-user install -- and Chromium **FATAL-aborts** when it finds the
helper present but misconfigured, instead of degrading. Verified both
directions:

- user namespaces available -> Chromium takes the namespace sandbox and a
  **plain run creates a real 1200x800 window** under Xvfb;
- user namespaces blocked (Docker default seccomp) -> "not configured
  correctly" abort.

So the build **deletes** `chrome-sandbox` from the bundle, making the
namespace path deterministic on any normal host. On a userns-less host the
failure is a clear "No usable sandbox" plus the documented `--no-sandbox`
escape hatch, rather than a bogus configuration complaint.

### Stage verify (four gates, because --version alone is not enough)

1. **Addon dlopen** via `ELECTRON_RUN_AS_NODE=1` + `require()` on each `.node`.
   This matters because `marktext --version` does **not** load
   `native-keymap` (proved by poisoning its soname and watching the run stay
   green) -- a `--version`-only smoke would pass with a broken addon.
2. **Negative controls** (two, because two processes consume the closure):
   prepend a poison dir holding a garbage file named for the co-located
   soname and require failure. The ADDON control poisons only
   `libsecret-1.so.0` + `libxkbfile.so.1` -- the libs the main binary does not
   itself link. Poisoning `libnss3.so` (as the first cut did) kills the
   process before the addons load and proves nothing. The MAIN-process
   control poisons `libcups.so.2` + `libavahi-*` in a separate dir and
   requires `marktext --version` to fail; without it the build container's
   own cups would mask a missing co-located copy -- exactly how the first cut
   shipped, caught only by Tier 3. If either control succeeds, the libs
   resolved from the build container rather than `$STAGE/lib64` and the gate
   is meaningless (AGENTS.md environment-masking lesson; the container has
   its own `libxkbfile.so.1`).
3. **Real window under Xvfb** -- pass condition is a window named
   `Untitled-1` on the root window. This is the only gate that exercises the
   GTK3 stack and window creation.

### Post-build (mandatory, in order)

```bash
./build/build-shell 'bash -c "PATH=/repo/.loadout-bootstrap/bin:\$PATH python3.15 build/gen-installed-sizes"'
./build/build-shell 'bash -c "PATH=/repo/.loadout-bootstrap/bin:\$PATH python3.15 build/gen-content-manifest"'
```

(`strip-all-elf-binaries` runs inside the build script; it auto-chunks the
~114 MB archive into 3 `.part-NNN` shards.)

**Gotcha found the hard way**: the work tree MUST NOT live inside `$REPO`.
`strip-all-elf-binaries` walks the whole repository, so an in-repo scratch dir
gets stripped and recorded into `.strip-manifest` as if it were payload -- a
first attempt using `$REPO/.scratch-marktext/build-work` injected **706 bogus
entries**. The script now uses `mktemp -d` under `TMPDIR`, like every other
build script.

### Install

```bash
./loadout install marktext            # or: @editor-gui (with gvim + meld)
```

Member of `@editor-gui`, non-optional, so it also joins `@shared`.

## xschem 3.4.7 -- schematic capture + SPICE/VHDL/Verilog netlister (added 2026-09-27)

X11 schematic editor and netlist generator for VLSI/analog design. Bundled as the
capture front end for what we already ship: `ngspice` (simulate), the `liberty-*`
tools (models), and `spice-netlist-ls`/`openroad` (netlist hygiene and the RTL
side). Every real analog bring-up starts by drawing the schematic, and xschem is
the incumbent open-source tool for that; its `.sym`/`.sch` library is also what
ngspice-oriented PDK kits expect.

**Build**: `build/build-xschem.sh --tag 3.4.7` in the EL8 container (`build/build-shell`).
Source is Codeberg-only (`https://codeberg.org/stef_xschem/xschem.git`), tags are
bare versions with no release ASSETS -- so it is a mandatory source build
(`build/verify-binaries` has a `_SKIP_REASONS` entry, `build/farm-versions` reads
`xschem -v` -> `XSCHEM V3.4.7`).

The build system is scconfig (a Tcl program that compiles its own interpreter
`scconfig/sccbox` on first `./configure`); `./configure --prefix=...` then
`make` + `make install`. It probes and links cairo, libjpeg, xcb and
**Tcl/Tk 8.6**. Prerequisites are all baked into `build/Dockerfile`; `tk-devel`
was ADDED for this package (xschem's `Makefile.conf.in` requires the tk node, so
`configure` ABORTS with "Node libs/script/tk/* is required but provided
detection callback fails" when only `tcl-devel` is present).

### It is a Tcl/Tk application, and that drives the whole layout

xschem is not a C program with an optional script layer: `xschem.tcl` IS the
netlister and UI, and the binary calls `Tcl_Init`/`Tk_Init` (it imports
`Tk_MainLoop`, `Tk_MainEx`, ...). So the link against `libtk8.6.so` is REQUIRED,
not incidental.

The payload's `tcl`/`tk` packages are **9.0**, and xschem's Tcl layer is 8.6-era
(`winfo containing`, `::tk::unsupported::MacWindowStyle`, `::tk::GetSelection`
for clipboard). Linking 9.0 is not an option, and on EL8 Tcl/Tk 8.6 is an
**AppStream** package, so a host-provided Tk is not acceptable on a minimal farm
node either.

So the build makes it **self-contained**: Tcl 8.6.16 + Tk 8.6.16 are built from
source (pinned tarball sha256s, both from the SourceForge `tcl` project -- note
Tk lives under `/Tcl/`, not `/Tcltk/`) and co-located with the binary:

```
bin/xschem                                  sh launcher (this script)
lib/xschem/bin/xschem.bin                   the real ELF
lib/xschem/lib/libtcl8.6.so                private Tcl 8.6.16
lib/xschem/lib/libtk8.6.so                 private Tk 8.6.16
lib/xschem/lib/{tcl8.6,tcl8,tk8.6}/        Tcl/Tk SCRIPT libraries
share/xschem/                               xschem.tcl, systemlib, xschemrc, devices
share/doc/xschem/{examples,ngspice,logic,pcb,rom8k,...}
share/man/man1/xschem.1
```

**No TCL_LIBRARY/TK_LIBRARY is exported and nothing is installed under
`<prefix>/lib/tcl8.6`**: Tcl and Tk find their script libraries through their own
`<exedir>/../lib/tcl8.6` and `<exedir>/../lib/tk8.6` fallbacks (the compiled-in
prefix is dead once deployed), so the LAYOUT does the work. That also keeps
portable-python's `lib/tcl8.6` (different patchlevel) untouched -- the
`package require -exact` cross-clobber hazard documented for `expect`. Tcl/Tk are
pinned to **8.6.16** to match the payload's existing `libtcl8.6.so` (expect's
copy), so the two same-soname copies in one payload can never skew a script
library's patchlevel check.

The payload ships TWO `libtcl8.6.so` (expect's in `lib64/`, ours in
`lib/xschem/lib/`). That is safe and intentional: each app resolves its own copy
through `$ORIGIN`, and unlike expect's copy, ours is never on the global loader
path. It is the price of not coupling xschem's script library to whatever patch
level expect's build happens to be at.

### Four traps, all of which shipped a broken binary until they were fixed

1. **strip BEFORE patchelf, never after.** The first build stripped the staged
   ELFs after setting the RPATH; the result died at load with `no version
   information available` / `undefined symbol: , version`. Stripping moves
   `.dynstr` outside `PT_LOAD` -- the failure documented in AGENTS.md for the
   whole payload, and immediate here because xschem, Tcl and Tk all carry
   versioned symbol references.
2. **A DT_RPATH anywhere disables the executable's DT_RUNPATH for the whole
   process.** Tcl's build bakes an RPATH pointing at its build tree into
   `libtcl8.6.so`. glibc then switches to legacy RPATH semantics process-wide
   and ignores the executable's RUNPATH, so `$ORIGIN/../../../lib64` (where
   `gui_libs` keeps `libjpeg.so.62`) was never searched and xschem failed with
   `libjpeg.so.62: cannot open shared object file` even with `gui_libs`
   installed. The script now `--remove-rpath`s the private Tcl and ASSERTS no
   DT_RPATH survives in any shipped ELF. (`libtk8.6.so` keeps `$ORIGIN`, because
   DT_RUNPATH of the executable does not apply to a dependency's own
   dependencies -- a RUNPATH, never an RPATH.)
3. **RPATH depth is counted from the ELF, not the prefix.** The ELF lives at
   `<prefix>/lib/xschem/bin/`, so the payload lib64 is `../../../lib64`, not
   `../../lib64` -- a two-level element silently resolves to the nonexistent
   `<prefix>/lib/lib64`. The stage-verify asserts each RUNPATH element resolves
   (and the 3-level depth explicitly), because the build container HAS system
   X11/cairo/jpeg and would netlist happily with a broken element.
4. **Relocation: upstream ships the library path commented out.** The compiled
   `XSCHEM_LIBRARY_PATH` points at the build prefix, and on Unix xschem only
   rebuilds it from `XSCHEM_SHAREDIR` when it thinks it is running from a source
   dir -- so an installed, relocated tree silently loses its symbol library and
   netlists full of `IS MISSING`. Rather than patch the ELF (the zsh
   `_relocate_zsh_prefix` route), the shipped system `xschemrc` gets the path
   derivation uncommented/added -- upstream's own documented customization point,
   keyed on the `XSCHEM_SHAREDIR` the launcher exports. No env pinning, no ELF
   rewriting, and `--dest-dir`/fake-HOME installs work.

### GUI env adaptation

`bin/xschem` is composed from `build/gui-wrapper-env.sh` (same as wezterm /
surfer / gtkwave) plus the `XSCHEM_SHAREDIR` handoff. Without the block, the
payload's EL8 fontconfig 2.13 parses a newer host's `/etc/fonts` and prints a
page of `invalid constant used` warnings on every launch (cairo pulls
fontconfig in) -- measured 4+ warnings on the CachyOS dev host, 0 after.

The script asserts the fragment ends in a newline (the fused-line invariant) and
that the launcher embeds no build path (the no-prefix invariant).

### What ships and what does not

Excluded from the 27 MB upstream install: `xschem_man/` (12 MB HTML/PDF manual)
and `gschem_import/` (7.7 MB gschem symbol converter), like gtkwave's `.odt` and
octave's doc tree -- the `.1` man page is the reference that works offline. The
final archive is ~3.9 MB, under the 40 MiB chunk threshold (no `.part-NNN`).

### Smoke

`xschem -v` proves the loader found the binary and the private Tcl/Tk. The real
proof is a **headless netlist** (`xschem file.sch -q -x -r -n -o out`, no display,
so it runs in the Tier 3 container): a copy of a bundled example is netlisted
under a UNIQUE name, which forces the top level to come from the caller's
directory while its child cell resolves only through the shipped library path.
`tests/prebuilt-binaries` asserts the netlist contains both subckts, zero
`IS MISSING`, and the smoke's own path. The build script proves the same thing
with the BUILD PREFIX MOVED AWAY, and additionally brings the GUI up under Xvfb
(`Tk_Init` + X11 + cairo).

Exit-code note: xschem exits **10** when a netlist completes *with warnings*
(upstream's own `tests/netlisting.tcl` documents 10 as netlisting completion).
Gating on exit 0 alone would fail on a perfectly good netlist; the content is the
assertion.

### Install

```bash
./loadout install xschem          # or: @eda (with yosys, openroad, ngspice peers)
```

Member of `@eda`; non-optional, so it also joins `@shared`. `depends: [gui_libs]`
for the X11/cairo/xcb/jpeg side -- the private Tcl/Tk needs no dependency.

## librelane 3.0.14 -- io_place.py source patch for OpenROAD >= 26Q1 (added 2026-09-27)

**The defect.** `dbTechLayer::getArea()` changed its return units between
OpenROAD 24Q3 and 26Q1: `double` um^2 -> `int64_t` dbu^2 (a breaking change to
the SWIG binding; `db.h` shows `double getArea() const` in 24Q3 and
`int64_t getArea() const` from 26Q1 on). LibreLane 3.0.14's
`scripts/odbpy/io_place.py` (step `Odb.CustomIOPlacement`) computes the IO pin
length as

```python
V_LENGTH = max(ceil(V_LAYER.getArea() * micron_in_units**2 / V_WIDTH), V_WIDTH)
```

which assumes um^2. Against a >=26Q1 OpenROAD the length inflates ~1e6x and
**every signal IO pin lands ~120 million dbu (~60,000 um) below the die**. The
placer then reports astronomic HPWL, the resizer inserts thousands of buffers,
and the flow dies at `OpenROAD.RepairDesignPostGPL` with DPL-0038.

Measured on the same LEF, both binaries:

| | `met2 getArea()` | computed pin length | signal-pin y |
| --- | --- | --- | --- |
| reference (Feb-2026 build) | 0.0676 (um^2) | 280 dbu | +107,180 (die edge) |
| ours (26Q3) | 67600 (dbu^2) | 241,428,572 dbu | -120,714,286 (~60,000 um off-die) |

67600 dbu^2 *is* 0.0676 um^2 -- the same physical area in different units.

**Why a source patch and not an OpenROAD pin.** The alternatives were: rebuild
OpenROAD at 24Q3 (the last tag with the old semantics) -- a ~7-quarter
regression for one field; or wait for upstream librelane, whose **master still
has the unpatched code** (checked 2026-09-27), so there is no release to bump
to. The patch is the minimal fix at the actual incompatibility.

**The patch** (`_UV_TOOL_SOURCE_PATCHES` + `_patch_uv_tool_sources()` in
`loadout_main.py`): after every `uv tool install` (which recreates the venv, so
the patch is re-applied every time by design), rewrite the installed copy of
`io_place.py` so a dbu^2-scale area is normalized back to um^2 before the
multiplication. **Both** the H and V length branches -- patching only V was
caught by the end-to-end run (GPL HPWL 6.0e5 instead of 1.8e3).

The shipped WHEEL BYTES STAY PRISTINE: the artifact in `payload/` is the pinned
upstream wheel, hash-covered by `.content-manifest`, so the trust chain over
what we ship is untouched. The patch only ever touches the installed copy.

Each patch is idempotent (re-run finds the new text and no-ops) and GUARDED (if
the anchor is absent and the new text is absent too, upstream moved the code --
warn and leave it alone rather than blind-write). The result is compile-checked
before writing, and the write is atomic with the original mode preserved.

`tests/python-tool-source-patches` (T1) makes the anchors load-bearing: every
`old` must occur exactly once in the real payload wheel, so a wheel bump that
moves the code fails the gate instead of silently no-op'ing the patch.

**Verified:** A/B on the same input ODB, same LEFs, same config, same binary --
only the patch differs. Pristine upstream `io_place.py` places the signal pin
at y = -120,714,286; the installer-patched one at y = -140 (die edge). Both exit
0, so the script runs either way -- the difference is purely where the pins
land. A real `./loadout install librelane --dest-dir` reports
`Patched librelane/.../io_place.py (upstream/toolchain incompatibility)`.

**Not yet verified:** the full 80-stage flow. Every patched run clears stage 32
(the documented blocker) and reaches 35/47, then dies at a different heavy stage
each time -- consistent with this box's transient SIGKILLs, but unproven. The
end-to-end confirmation is deferred until the RAM upgrade.

## prettier 3.8.1 + yamlfmt 0.21.0 -- the two missing conform.nvim formatters (added 2026-09-29)

`env-nvim`'s conform.nvim config named four formatters the payload never
installed. conform resolves a formatter name to a binary on PATH; finding none
it does not error, it falls through to `lsp_format = "fallback"`, so those
filetypes had **no formatter at all** and nothing said so -- the payload was
complete, the registry was valid, the manifest matched, and every existing gate
stayed green. `markdown` was already fixed (mdformat, python-tool, see the
2026-09-29 HANDOFF entry); this adds the remaining two.

### prettier (javascript / typescript) -- npm runtime archive

Same shape as `pyright` / `netlistsvg` / `typescript-language-server`: the
upstream npm package vendored under `lib/node_modules/prettier` and run on
loadout's bundled Node.js through a prefix-derived sh launcher. Unlike the other
npm packages prettier has **zero runtime dependencies** (single entry point
`bin/prettier.cjs`, `engines.node >= 14`), so the tarball IS the whole payload
-- nothing to vendor alongside it. `depends: [nodejs]`.

Integrity is the npm registry's own `dist.integrity` (sha512, base64), pinned
per version in `build/build-prettier.sh` and recomputed from the downloaded
bytes; a mismatch aborts before the archive is even unpacked.

**The invocation detail that matters (it is not `-`):** conform's built-in
`prettier` formatter reads the buffer on **stdin** and passes
`--stdin-filepath $FILENAME`, because prettier infers the parser (js/ts/json/
yaml/css) from that filename's extension. Passing a bare `-` makes prettier exit
with `No files matching the pattern were found: "-"` and format nothing. The
launcher therefore just execs the cjs entry point and lets conform do the
rest. The build script asserts both the positive form and that a bare `-` is
rejected, so a future prettier that changed this would be noticed.

`prettierd` (fsouza/prettierd) is deliberately NOT shipped: it is a separate
daemon package that only exists to speed up repeated formats, and its conform
entry does config-file discovery (`cwd` walks for `.prettierrc*`). Plain
`prettier` formats correctly without a daemon, so the mapping is just
`javascript = { "prettier" }`.

### yamlfmt (yaml) -- static Go binary, no build

`google/yamlfmt` publishes per-platform tarballs and a `checksums.txt` covering
all of them. The linux/x86_64 archive is verified with `sha256sum -c` against
that file before the binary is used. The binary is **statically linked** (zero
`NEEDED` entries, no glibc involvement), so it is a plain download+strip+bzip2
with no compile step, and the build script asserts it is still static (a dynamic
build would mean upstream changed the release layout and the "no glibc floor"
argument in the header would no longer hold).

conform invokes yamlfmt with `-` (its own stdin convention, unlike prettier),
which the build script smoke-tests end to end.

### What this proves, and what it does not

`tests/nvim-formatters-resolve` (T1) parses conform's `formatters_by_ft` and
requires every named formatter to resolve to a payload bin, a python-tool
console script, or an LSP provider -- RED/GREEN proven on the original `rumdl`
bug. With prettier and yamlfmt shipped, its `KNOWN_EXTERNAL` table is now
EMPTY: every filetype conform maps has a real, installed formatter.

## uv 0.12.17 + uvx -- launcher + pinned interpreter (added 2026-10-06)

`uv` ships as **three payload files** from one package (the
expect/gvim/firefox wrapper pattern):

- `bin/uv` -- launcher (`build/uv-launcher.sh`)
- `bin/uv.bin` -- the real upstream binary (strip -> patchelf -> bzip2)
- `bin/uvx` -- launcher (`build/uvx-launcher.sh`) -> `bin/uv tool run`

The launcher pins `UV_PYTHON` to `<prefix>/bin/python3` (the loadout
interpreter) unless the caller set `UV_PYTHON`, so `uv venv`, `uv tool install`
and `uv run` build against EL's Python instead of the host's system `python3`
(EL8: 3.6) -- that is what makes uv usable offline on a farm node.  An
explicit `--python` always wins.

**The pin is deliberately NOT applied to `uv pip`, nor to `uv run` under an
active virtualenv** -- measured on uv 0.12.17: `UV_PYTHON` outranks
`VIRTUAL_ENV`, so a pinned `uv pip install` inside an activated venv installs
into the loadout's managed Python instead of the venv, and a pinned `uv run`
ignores the active venv.  Dropping the pin for `uv pip` also means a bare
`uv pip install` is refused by uv itself ("No virtual environment found") --
the managed interpreter can never become an accidental pip target, and
`VIRTUAL_ENV` / `--python` / `--system` installs go exactly where the caller
asked.  Upstream `uv tool run` rejects `--version`, so `uvx --version` answers
from uv itself.

Regeneration: `./build/update-prebuilt uv=<version>` downloads the upstream
tarball, writes `bin/uv.bin.bz2`, and re-composes both launcher bz2s from
`build/*-launcher.sh` (the `LAUNCHERS` table there).  Registry `bins` must list
all three stems or the unregistered ones install with every selection;
`build/verify-binaries`'s uv entry carries `"bundled": "uv.bin"` so the
artifact hash check compares the real binary, not the launcher.

`tests/uv-launchers` (T2, offline) pins the behavior: version through both
launchers, the interpreter pin, explicit `--python` override, active-venv
precedence, native pip refusal with no contamination of the managed Python,
wheelhouse installs into both the tree interpreter and a venv, and the uvx
delegation.

## xfce4-terminal 1.0.4 -- GTK3/VTE terminal (EL8 EPEL shanghai repack, added 2026-10-06)

Upstream publishes source tarballs only, and a source build used to mean
building the whole Xfce stack; EPEL8 carries `xfce4-terminal-1.0.4-1.el8`
built against EL8's GTK3/VTE, so the original path is an RPM repack (same
technique as mate-terminal / Xephyr / firefox).

**Build (binary repack):** `build/build-xfce4-terminal.sh --tag 1.0.4` in the
EL8 container. The script `dnf download`s the pinned NVR plus every consumed
lib-provider RPM (no root, no system install), extracts with `rpm2cpio | cpio`,
then strip -> patchelf -> bzip2. `EPEL_RELEASE=1.el8` is pinned at the top --
bump it deliberately. Lib-provider NVRs are recorded but not pinned.

**Build (local source, 2026-11-27):** `build/build-xfce4-terminal.sh --tag 1.0.4
--source`. The checked-out pinned source lives at
`~/xfce4-terminal-1.0.4/xfce4-terminal-1.0.4` (the SRPM, tarball, spec and
checksums sit beside it). `build/sync-xfce4-terminal-src` copies it into
`~/.cache/loadout-build/xfce4-terminal-src`, which `build-shell` mounts as
`/cache/xfce4-terminal-src`; the script builds a throwaway copy with
`./configure --prefix=/usr` + `make install DESTDIR=...` (a stage prefix bakes
its own path into the ELF and fails stage-verify), applies
`build/xfce4-terminal/*.patch`, and takes ONLY the binary from that build.
Support libs still come from the pinned EPEL RPMs, so the SONAME closure is
unchanged. `PROVENANCE` records the local path, tree SHA and patch list.

`build/xfce4-terminal/0001-keep-window-size-on-font-change.patch` fixes the
font/zoom behavior: `terminal_screen_update_font()` used to hold grid_w/grid_h
fixed and resize the window; the patch captures the old cell size, converts the
old terminal pixel area to a new row/column count after the font change, and
lets `terminal_screen_force_resize_window()` keep the window pixels steady.


**Payload:** `bin/xfce4-terminal` (prefix-deriving launcher composed from
`build/gui-wrapper-env.sh` + `build/gtk3-launcher-env.sh`, like mate-terminal) +
`bin/xfce4-terminal.bin` (EL8-built binary, RPATH
`$ORIGIN/../lib64:$ORIGIN/../lib`) + bundled libs in `lib64/`:
`libxfce4ui-2.so.0`, `libxfce4util.so.7`, `libxfconf-0.so.3` (RPATH `$ORIGIN`)
and `libstartup-notification-1.so.0`. `libvte-2.91.so.0` is declared in BOTH
this entry and mate-terminal's `libs` (two owners of one payload path is the
accepted pattern, cf. `libz.so.1`); `gui_libs` covers the GTK3/X11/pango/cairo
closure. Member of `@gui-suite`.

**FcInit shim (`lib64/libloadout-fcinit.so`).** Host fontconfig 2.17+ prints
`Fontconfig warning: using without calling FcInit()` when a client uses
fontconfig before `FcInit()`; the EL8 1.0.4 binary does. The wrapper preloads
host fontconfig (`gui-wrapper-env.sh`) because bundled 2.13 cannot parse newer
hosts' `/etc/fonts`, so the warning is exposed on every launch on a new host.
`build/fcinit-shim.c` is compiled by the build script into a constructor that
`dlopen()`s `libfontconfig.so.1` and calls `FcInit()`; the wrapper appends it to
`LD_PRELOAD` **after** the host libfontconfig. It records no `DT_NEEDED` on
fontconfig, so the `LOADOUT_GUI_HOST_FONTCONFIG=0` (bundled 2.13) path is
unchanged. It is in the package `libs` list; `tests/xfce4-fcinit-shim` proves
the wrapper loads it only with host fontconfig and that it suppresses the
warning for a client that skips `FcInit()` on a real 2.17+ host.

**Why `libstartup-notification-1.so.0` is bundled although it is not a direct
NEEDED:** it is a NEEDED of our own bundled `libxfce4ui-2.so.0`, no other
loadout package owns it, and stock `almalinux:8.10` does not have it (measured:
file absent, package not installed; EL8 AppStream/EPEL). That is the same class
as Xephyr's `libfontenc`, which shipped broken through a green smoke because
the closure check walked only the entry binary -- so the build script's closure
guard walks every shipped ELF and hard-fails on anything not covered by the
bundle, the declared libs, `gui_libs`, or the glibc base.

**Still assumed present (NOT bundled):** a GLVND `libGL` (nothing here needs GL
directly; `gui-wrapper-env.sh` gates the Mesa exports on the host), and
`/usr/share/xfce4/terminal/colorschemes` -- the app starts and runs without it
(measured under Xvfb with the directory absent); only the extra colour schemes
are unavailable. The absent `xfce4-terminal.desktop` costs a one-line
`libxfce4ui` warning on GUI start.

**Session bus / xfconf (measured, not assumed):** the terminal starts, maps
its window and opens Preferences with NO D-Bus session bus at all and no
`xfconfd`; preferences are simply not persisted (nothing written under
`~/.config/xfce4`). `xfconfd` is therefore not bundled -- there is no hard
failure to fix, and bundling a D-Bus-activatable service for one optional
feature is not worth the surface. On a desktop host with a session bus, the
host's xfconf provides persistence.

**Stage-verify:** the script builds a fake HOME, starts Xvfb, launches the
staged wrapper with a payload-lib64-only closure, asserts `--version`
(`xfce4-terminal 1.0.4 (Xfce 4.16)`) and a mapped window
(`0x200003 "Terminal": ("xfce4-terminal.bin" ...) 815x483+0+0`), and hard-fails
if the staged tree still embeds the build prefix. Re-ran 3x: byte-reproducible
(`sha256sum -c` OK).

**Verification wiring:** `build/verify-binaries` carries a `_SKIP_REASONS`
entry (EPEL RPM repack; the pipeline only extracts tar/zip/gz, no RPM support);
`build/farm-versions` probes the installed `xfce4-terminal --version`
(`ok 1.0.4`). `tests/prebuilt-binaries` probes both the wrapper and the binary
via the default `--version` probe (no `PROBE_FLAGS` needed).

**Debt:** extra colour schemes are not shipped; `WM_CLASS` is
`Xfce4-terminal.bin` (cosmetic, same as mate-terminal).

---

## linelight 2026.10.31 -- output colorizer, replaces GRC (upstream glibc-2.28 prebuilt, added 2026-10-31)

First-party (smprather/linelight, MIT, Rust). One executable with embedded
profiles (`df diff dig free log ls lsblk ping ps sensors ss`): `filter` (stdin
-> coloured stdout), `run --profile ID -- CMD` (the command runner the shells
use), `init bash|zsh|tcsh|fish` (wrapper generator), `check`, `explain`,
`profiles`. Upstream's release workflow builds in `almalinux:8`, rejects any
`GLIBC_` version above 2.28, checks NEEDED and smoke-tests on AlmaLinux 8, so
the asset is imported as-is; no EL8 source build. (The first 2026.10.31 asset
was linked on the CI runner's glibc 2.39; linelight#6 fixed that.)

```bash
build/build-shell ./build/update-prebuilt linelight=2026.10.31
build/build-shell ./build/verify-binaries linelight     # PASS = payload == upstream asset after strip+patchelf
```

- Source: `https://github.com/smprather/linelight/releases/download/v2026.10.31/linelight-2026.10.31-x86_64-unknown-linux-gnu.tar.gz`,
  sha256 `2a8b876da8c0950152bcdd2b9621747b3b9bdd8830a32b1c49427bae072c8eb1`.
  `update-prebuilt` checks the archive against the published `<asset>.sha256`
  sidecar before extracting (`SHA256_SIDECARS`; a mismatch or empty sidecar
  aborts). Only `bin/linelight` is taken from the tarball; the profiles are
  compiled in.
- **Moved tag:** upstream re-pointed `v2026.10.31` (3bcc76d -> 71e5e7b) and
  replaced the asset in place when fixing #6, so the version string alone does
  not identify the bytes. The hash above does.
- NEEDED `libgcc_s.so.1 libpthread.so.0 libdl.so.2 libc.so.6`; max symbol
  version `GLIBC_2.28`; RUNPATH `$ORIGIN/../lib64:$ORIGIN/../lib` (the standard
  patchelf, harmless). Verified on stock `almalinux:8.10 --network=none`:
  `--version`, `check`, `filter`, `run` (status, 128+N, 127, direct exec when
  not a tty) and `run --pty` (posix_openpt).
- packages.json `kind: bin`, `tags: [core,color]`, member of `@core-cli`.
- `linelight --version` prints `linelight 2026.10.31` -> farm-versions strategy
  `r"linelight ([0-9][0-9.]*[0-9])"` (calendar versions, possibly 4 fields).
- Smoke: tests/prebuilt-binaries colours a df fixture and requires the bytes
  back after stripping SGR, `check` exit 0, `run` into a pipe = direct exec,
  and `run` returning the command's own status.
- Shell use: bash/zsh/tcsh run `linelight init <shell>` at interactive startup
  behind `LOADOUT_CFG_ENABLE_LINELIGHT` (see envs/bash/global/README.md). tcsh
  sources the output from a private file because upstream's documented
  `eval "`linelight init tcsh`"` defines nothing (csh joins the substitution
  into one line).

## python-3.12 / python-3.13 -- secondary CPython interpreters (python-build-standalone import, added 2026-11-03)

Two optional interpreters beside the 3.15 portable-python, for scripts that
cannot move forward and cannot be rebuilt against 3.15. They are
python-build-standalone `install_only_stripped` builds -- the same artifacts uv
downloads -- not portable-python PGO/LTO/BOLT builds (hours per version, no
benefit for a secondary interpreter). `python-loaded` and EL's own Python tools
stay on 3.15.

```bash
build/build-shell sh -c 'build/build-python-standalone.sh \
    --tag 20261026 --version 3.12.16 && build/build-python-standalone.sh \
    --tag 20261026 --version 3.13.18'
```

| package | PBS asset | sha256 (release asset) | compressed | installed |
|---|---|---|---|---|
| python-3.12 | `cpython-3.12.16+20261026-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz` | `ce4f6d0a6cfdb3bed6e44c2f9affd85943c76a42e25ad3a259002f31d6fb8a20` | 31,212,850 B | 99,018,994 B |
| python-3.13 | `cpython-3.13.18+20261026-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz` | `df15fe60d3ff55bf9dcf25824b5572756bb8816ff93865a273d3301d7066a8b7` | 31,925,122 B | 99,762,037 B |

- Source: `https://github.com/astral-sh/python-build-standalone/releases/download/20261026/`.
  The script checks the asset against its exact `SHA256SUMS` line and aborts on
  a mismatch; the sums file is downloaded from the same tag.
- Layout: the upstream tarball's top level is `python/`; the script repacks
  `bin include lib share LOADOUT_BUILD` from inside it, so the archive extracts
  directly into `<prefix>/opt/python/<minor>` (registry `install_to`). Patch
  updates replace that tree in place, which is what keeps venvs built from
  `opt/python/<minor>/bin/python3` working.
- **CA injection.** PBS compiles OpenSSL's default paths against its own build
  prefix and EL8 has no `/etc/ssl/cert.pem`, so the portable-python CA hook
  (`build/portable-python-sitecustomize.py`) is installed as
  `lib/python<minor>/sitecustomize.py`; it probes `/etc/ssl/certs/ca-certificates.crt`,
  `/etc/pki/tls/certs/ca-bundle.crt` and `/etc/ssl/cert.pem`, and never
  overrides a caller's `SSL_CERT_FILE`/`SSL_CERT_DIR`. A hook the PBS build ever
  starts shipping is renamed `sitecustomize_pbs.py` and still runs (the shared
  hook imports both companion names).
- `LOADOUT_BUILD` records the source URL, tag, version and asset sha256.
- EL8 floor: highest referenced symbol is `GLIBC_2.17` for both interpreters.
- Closure: NEEDED is glibc only (plus PBS's bundled `libtcl9`/`libtcl9tk9` for
  `_tkinter`, resolved inside the archive). `tests/needed-closure` also resolves
  the `$ORIGIN/../lib/libpython3.<minor>.so.1.0` NEEDED that PBS puts on
  `lib/libpython3.so` (other files are unchanged upstream bytes).
- `bin/` holds `python`, `python3`, `python3.<minor>`, `pip*`, `idle3`,
  `pydoc3` and `python3.<minor>-config`; the modulefile prepends the whole bin
  dir, matching PBS's own layout.
- Strip: `python-3.` is in `NOSTRIP_ARCHIVE_PREFIXES` (`build/strip-all-elf-binaries`);
  the archives are already stripped, and a repack would only churn their bytes.
- Registry: `kind: python-base`, `python_version: "<minor>"` (the ABI field
  `tests/payload-interpreter-abi` reads), `optional: true`, group
  `@python-versions`.
- Smoke (both, after extraction): `python3.<minor> -c 'import sys, ssl, sqlite3, zlib'`
  prints the expected version; no `gui_libs` dependency (no X11 NEEDED).

### Modulefiles (installed, not in the archive)

`install_python_modulefiles()` (a phase after `runtime archives`) writes a
single `python/` modulefile hierarchy under `<prefix>/share/modulefiles/python/`:
`python/3.15` (plus `<prefix>/opt/python/3.15/bin` symlinks to `<prefix>/bin`'s
Python 3.15 entrypoints so unloading never removes `<prefix>/bin` from `PATH`),
`python/<minor>` for every installed `python-base` with `python_version`
(`3.12`, `3.13`), `python/loaded/<minor>/<calver>` for `python-loaded` (pruning
superseded `<calver>` modulefiles), and `python/.modulerc` (`python/3.15`
default + `python/<minor>-loaded` alias). Files are rewritten only when content
changed, via `_write_stream_atomic`. The base modulefile text:

```tcl
#%Module1.0
##
## python/<minor> -- loadout-managed CPython <minor>
##
proc ModulesHelp { } {
    puts stderr "CPython <minor> from loadout ({prefix}/opt/python/<minor>)"
}
module-whatis "CPython <minor> (loadout)"
if {[info commands family] ne ""} {
    family python
} else {
    conflict python
}
prepend-path PATH {<prefix>/opt/python/<minor>/bin}
setenv LOADOUT_PYTHON {<prefix>/opt/python/<minor>/bin/python3}
setenv UV_PYTHON_DOWNLOADS never
```

It sets no `VIRTUAL_ENV`, `PYTHONPATH`, `PYTHONHOME`, `LD_LIBRARY_PATH` or
`UV_PYTHON`: those leak into child Pythons (EDA tools' own builds),
`VIRTUAL_ENV` would let bare `uv pip install` mutate `python-loaded` and cause
the uv launcher to skip project `.venv` discovery, and `UV_PYTHON` outranks a
project pin. Putting both base interpreters and `python/loaded/<minor>/<calver>`
under the `python/` root makes one-argument `module switch` work across all of
them in EM 5.4+, while `[info commands family]` degrades cleanly to
`conflict python` on pre-5.1 host EM. Gate: `tests/install-python-versions` and
`tests/python-suite-install`.

### uv launcher policy

`build/uv-launcher.sh` pins `UV_PYTHON` from `$LOADOUT_PYTHON` when it names
an executable, else `<prefix>/bin/python3`, and always exports
`UV_PYTHON_DOWNLOADS=never`. `project_pins_python()` walks the project root
(`--directory`/`--project`, else `$PWD`) to `/` looking for `.python-version`,
`.python-versions`, or a `pyproject.toml` with a `requires-python =`
assignment; for `run`, `sync`, `lock`, `venv`, `add`, `remove`, `build` and
`export` a project pin turns the default OFF (it does not override it). The
subcommand is the first non-option argument, so `uv -q venv` and
`uv --directory D venv` obey the same gate. `uv pip` and `uv run` inside an
activated venv keep their existing carve-outs. Launcher sources are payload files: after changing one,
run `./build/update-prebuilt --launchers-only` (writes `payload/<platform>/bin/uv.bz2`
and `uvx.bz2` without downloading the upstream binary), then regenerate sizes
and the manifest. Gate: `tests/uv-launchers`.

Tier 3 installs `@shared @python-versions` and probes every declared minor
(`probe_python_versions`) for a working interpreter and its modulefile.

## magic 8.3.710 -- VLSI layout editor (added 2026-12-07)

Magic (Berkeley layout: DRC, extraction, SPICE netlisting) is the @eda
complement to KLayout / OpenROAD / xschem+ngspice. It is a Tcl/Tk
APPLICATION: `magicexec` is a wish replacement, the command layer is
`lib/magic/tcl/magic.tcl`, and `tclmagic.so` is dlopen'd.

**Build**: `build/build-magic.sh --tag 8.3.710` in the EL8 container
(`build/build-shell`). Source: `https://github.com/RTimothyEdwards/magic.git`
(stable tag only). Script: `build/build-magic.sh`.

**Prereqs** (all baked into `build/Dockerfile`): `gcc`/`g++`, `make`, `m4`,
X11/cairo/readline/zlib headers, `tcl-devel`/`tk-devel` (X11 build closure
only -- the link is the payload's 9.0.3, never the system 8.6), `patchelf`,
`bzip2`, `git`, `curl`, and `Xvfb`/`xdpyinfo`/`xwininfo` for the GUI smoke.

**Tcl/Tk 9.0.3 from the payload, not a private copy.** Magic 8.3.710 has
explicit Tcl 9 support, and loadout ships Tcl/Tk 9.0.3 as `tcl`/`tk`. The
payload has no headers, so the pinned 9.0.3 tarballs are fetched and
CONFIGURED only (never built/installed) for `tclConfig.sh`/`tkConfig.sh` +
`generic/` headers:

```
tcl https://github.com/tcltk/tcl/releases/download/core-9-0-3/tcl9.0.3-src.tar.gz
tk  https://downloads.sourceforge.net/project/tcl/Tcl/9.0.3/tk9.0.3-src.tar.gz
```

The payload's own `libtcl9.0.so` + `libtcl9tk9.0.so` are decompressed into a
staging lib dir and linked against -- byte-identical to what installs.
`libtcl9tk9.0.so` has NO SONAME: the link must name it (`-ltcl9tk9.0`), or
NEEDED would record a name nothing installs. Asserted: `magicexec` NEEDED
names `libtcl9tk9.0.so` and `libtcl9.0.so`, never `libtk9.0.so`.

**Stub archives.** `tclmagic.so` is compiled with `-DUSE_TCL_STUBS`/
`-DUSE_TK_STUBS`; the payload libs do not export `tclStubsPtr`/`tkStubsPtr`
(verified), so `make libtclstub.a libtkstub.a` in the configured source trees
is required -- two single-file archives, not a Tcl/Tk build.

**Tk script tree.** `tk` ships `runtime/tk.tar.bz2` -> `<prefix>/lib/tk9.0`
(see `build-tk.sh`): the embedded zipfs copy of the script library in the
shipped `libtcl9tk9.0.so` does not mount on a deployed host (the `.so` is NOT
stripped -- `strip-all-elf-binaries` skips zipfs-tailed Tcl/Tk libs and only
records their hash in `.strip-manifest`). The stage-verify extracts that
archive beside the relocated magic tree, so the GUI check runs against the
same layout a deployed host has.

**Configure** (out-of-tree build dir; `--prefix` is a NEUTRAL path and the
install is staged with `make install DESTDIR=...`, so no build-machine path
is baked into CAD_DIR/TCL_DIR/BIN_DIR):

```
./configure --prefix=/usr/local \
    --with-tcl=<tcl unix> --with-tk=<tk unix> \
    --with-tclincls=<tcl generic> --with-tkincls=<tk generic> \
    --with-tcllibs=<staged payload libs> --with-tklibs=<staged payload libs> \
    --without-opengl --disable-ccache --disable-magic-builddate
```

**Launcher** (`bin/magic`, sh): derives `prefix` from `$0`, exports
`CAD_ROOT=$prefix/lib` (magic's `$CAD_ROOT/magic/{sys,tcl}`), exports
`TK_LIBRARY=$prefix/lib/tk9.0` when present (Tk's executable-relative search
cannot see it from `lib/magic/tcl/`), inlines `build/gui-wrapper-env.sh`, and
routes `--version/--commit/--prefix` and `-dnull` to `magicdnull` (batch, no
Tk/display) -- everything else to `magicexec -- "$@"`. `ext2spice`/`ext2sim`
are upstream's scripts with the same `$0`-derived `CAD_ROOT` header.

**RPATHs** (strip FIRST, patchelf SECOND):
- `lib/magic/tcl/{magicexec,magicdnull}`:
  `$ORIGIN/../../../lib64:$ORIGIN/../../../lib`
- `lib/magic/tcl/tclmagic.so`:
  `$ORIGIN:$ORIGIN/../../../lib64:$ORIGIN/../../../lib`
- any `bin/` ELF: `$ORIGIN/../lib64:$ORIGIN/../lib` (none today)

**NEVER strip or patchelf `libtcl9tk9.0.so`** -- it embeds Tk's script library
in zipfs and a post-link rewrite breaks it. It is owned by the `tk` package
and is not in magic's archive (asserted).

**Stage-verify** (build prefix MOVED AWAY): a tiny NMOS cell is loaded,
`extract all` + `ext2spice`, and a `M... nfet` device line is required; under
Xvfb, `magic -d XR` must map the layout window AND evaluate a Tk command
(`winfo screenwidth` / `winfo ismapped .layout1`). GUI is skipped with a note
when Xvfb is absent.

**Measured**: `build/build-shell build/build-magic.sh --tag 8.3.710` ~43 s
end to end on 24 CPUs (2026-12-07), including the payload strip/repack chain.

## tmux 3.8 -- patched EL8 source build (reflow and resize patches added 2026-12-26)

`build/build-shell ./build/build-tmux.sh --tag 3.8` applies every
`build/tmux/<tag>-*.patch` in name order; none depends on another. The tag in
the file name selects them. A bump to a tag without its own patches stops the
build: port the three to the new tag, or pass `--no-patches`.

| patch | effect |
|---|---|
| `3.8-disable-backoff.patch` | server option `disable-backoff` (default on): no output backoff for slow clients |
| `3.8-defer-reflow.patch` | a width change rewraps only the visible lines; older history is rewrapped when something reads it |
| `3.8-faster-resize.patch` | a program hears about its next resize after 100 ms instead of 250 ms |

The last two come from smprather/alacritty-2d `contrib/tmux` (tag v2026.12.1).
`3.8-defer-reflow.patch` here has one fix that copy lacks: pending lines are
rewrapped before `history-limit` trims anything. Without it a pane that was
narrow and then widened counted old lines at their narrow width and lost
scrollback stock tmux keeps (63 of 120 long lines in the case that found it).
That directory also holds `reflow-fuzz`, which drives two binaries with the same
output and layouts and compares text, colours, screen and cursor:

```bash
contrib/tmux/reflow-fuzz OLD_TMUX NEW_TMUX --narrow --strict
```

Measured against the previous payload binary: 32 of 32 runs the same (seeds
500-531, 40 steps); six panes with 10,000 lines of history switch layout in
2.2 ms instead of 29.7 ms. Known: tmux 3.8 garbles some lines with tabs when it
rewraps them, with or without the patches (hence `--narrow`). A running tmux
server keeps the old code until it is restarted.

The 2026-12-26 build ran in a reduced almalinux:8.10 image (only this script's
prerequisites, same gcc-toolset-14) because EPEL was unreachable for the full
`loadout-build` image. NEEDED and RUNPATH equal the previous binary's; max
symbol GLIBC_2.27. 5m50s, nearly all of it strip-all-elf-binaries on a fresh
clone.

## alacritty-2d 2026.12.2 -- first-party EL8 release import (2026-12-26)

First-party Alacritty fork (smprather/alacritty-2d) that draws on the CPU for
X11 without a GPU. The fork's release workflow compiles it in almalinux:8.10
(`packaging/el8/build`); here it is only imported:

```bash
build/build-shell ./build/build-alacritty-2d.sh --tag v2026.12.2
```

The script checks the published sha256, the EL8 symbol ceiling and that no GPU
library is in NEEDED, then strip -> `patchelf --set-rpath
'$ORIGIN/../lib64:$ORIGIN/../lib'` -> `xz -6 -T1`. It also packs the launcher
(`build/alacritty-2d-launcher.sh`, which embeds `build/gui-wrapper-env.sh`) and
`runtime/alacritty-2d.tar.xz` with the licenses and `session-check`. Then the
usual chain: strip-all-elf-binaries, gen-installed-sizes, gen-content-manifest.

- Imported tarball sha256:
  `33aa8e0cdb5217f1aeb5e99bf2b7c7eef547ef60c240b26d65b32a0be9c96ecc`
  (the published v2026.12.2 asset; `--tarball FILE` imports a local copy).
- NEEDED: cairo, pango, fontconfig, freetype, glib (all `gui_libs`), glibc and
  the C++ runtime. X libraries are dlopened, also from `gui_libs`.
- Host supplies `/usr/share/X11/xkb` and a fontconfig setup. Without the first
  it panics (XKBNotFound); without the second it picks a proportional font.
- The upstream terminfo entry is left out, because the terminal sets
  TERM=alacritty wherever it finds one. Hosts can have their own entry (Debian's
  ncurses-term does), so `env-alacritty` also pins `TERM = "xterm-256color"`.
- It reads the same `~/.config/alacritty/alacritty.toml` as Alacritty; an
  `alacritty.lua` beside it wins.
