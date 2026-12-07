# Magic VLSI layout tool Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship Magic 8.3.710 as `@eda` package linked against the payload Tcl/Tk 9.0.3, repairing Tk's missing script tree so `wish` and Magic's `Tk_Init` work, then cut release `2026.12.1`.

**Architecture:** Magic is an autotools Tcl/Tk application installed as a runtime tree (`lib/magic/{tcl,sys}`) behind a small relocatable launcher. Tcl/Tk headers come from the pinned 9.0.3 source at build time; the runtime libs are the payload's own bytes. The Tk repair is a data-only runtime archive (`lib/tk9.0`) at the path Tk already searches; the zipfs-bearing `libtcl9tk9.0.so` is never touched.

**Tech Stack:** POSIX sh/bash build scripts, autoconf, Tcl/Tk 9.0.3, X11 + cairo, EL8 build container (`build/build-shell`).

**Spec:** `docs/superpowers/specs/2026-12-07-magic-package-design.md`

## Global Constraints

- Build/payload work ONLY in the EL8 container (`build/build-shell`), never on the CachyOS host.
- Stable tagged release only: magic `8.3.710`; Tcl/Tk `9.0.3` from the pinned sources.
- NEVER `patchelf` or `strip` `libtcl9tk9.0.so` (zipfs central directory breaks silently).
- Never bundle glibc, libstdc++/libgcc_s, or GL dispatchers.
- Strip BEFORE patchelf, always; payload bz2 made with EL8 bzip2.
- Registry sentinel/sha256: `.content-manifest` is the source of truth; regenerate with `python3.15 build/gen-content-manifest`, sizes first.
- No `dnf install` inside build scripts: a real prerequisite is added to `build/Dockerfile` in the same change.
- Every non-trivial command is timed (`time`) and long gate timings land in `~/.cache/engineering-loadout/ci-runtimes.tsv` automatically.
- Commit messages: conventional (`feat(tk): ...`, `feat(magic): ...`, `docs: ...`).

## Review Focus

Inputs/conditions the spec implies but no single step's happy path covers, most likely to bite first:

1. **Tk search path from Magic's deep executable location** -- `magicexec` lives at `<prefix>/lib/magic/tcl/`, so Tk's executable-relative search cannot see `<prefix>/lib/tk9.0`; the launcher must export `TK_LIBRARY` when that dir exists.
2. **`tclmagic.so` dlopen RPATH** -- it is loaded at runtime, not linked; it needs `$ORIGIN` plus the prefix lib64/lib elements.
3. **`CAD_ROOT` after relocation** -- a moved tree must still find `magic/sys` and `magic/tcl`; no baked build prefix anywhere.
4. **The fragile Tk `.so`** -- a strip/patchelf of `libtcl9tk9.0.so` breaks zipfs; the repair must not rewrite it.
5. **GUI-less environments** -- Xvfb-absent must skip with a note, never fail the build; batch mode must work with no DISPLAY at all.

---

### Task 1: Tk script-tree runtime archive

**Files:**
- Modify: `build/build-tk.sh` (header lines 1-40 and packaging tail near line 255)
- Create: `payload/el8.x86_64.glibc2p28/runtime/tk.tar.bz2`
- Modify: `payload/packages.json` (`tk` entry)
- Modify: `tests/prebuilt-binaries` (`NO_EXEC["wish"]` comment only -- wish stays NO_EXEC, see below)

**Interfaces:**
- Produces: archive `payload/PLATFORM/runtime/tk.tar.bz2` whose root is `lib/tk9.0/` (contains `tk.tcl`), installed by the normal bin-kind archive phase to `<install_to>/lib/tk9.0`.
- Produces: `tk` registry fields `archive`, `sentinel: "lib/tk9.0/tk.tcl"`, `install_to: "~/.local"`, `remove_before_extract: ["lib/tk9.0"]`.

- [ ] **Step 1: Generate the Tk library tree in the EL8 container**

Run (inside `build/build-shell`; adapt `WORK` to `/cache/tk-runtime`):

```sh
set -e
WORK=/cache/tk-runtime; rm -rf "$WORK"; mkdir -p "$WORK"; cd "$WORK"
curl -fL -o tcl.tar.gz https://github.com/tcltk/tcl/releases/download/core-9-0-3/tcl9.0.3-src.tar.gz
curl -fL -o tk.tar.gz  https://downloads.sourceforge.net/project/tcl/Tcl/9.0.3/tk9.0.3-src.tar.gz
tar xzf tcl.tar.gz; tar xzf tk.tar.gz
mkdir -p tclinst && (cd tcl9.0.3/unix && ./configure --prefix="$WORK/tclinst" >/dev/null)
(cd tk9.0.3/unix && ./configure --prefix="$WORK/tkinst" --libdir="$WORK/tkinst/lib" \
    --with-tcl="$WORK/tclinst/lib" >/dev/null && make install-libraries)
ls "$WORK/tkinst/lib/tk9.0/tk.tcl"
```

Expected: `tk.tcl` exists under `tkinst/lib/tk9.0/`.

- [ ] **Step 2: Pack it as the payload runtime archive**

In the container, from the repo:

```sh
(cd /cache/tk-runtime/tkinst/lib && tar cf - tk9.0) | bzip2 -9 \
  > /repo/payload/el8.x86_64.glibc2p28/runtime/tk.tar.bz2
```

Then verify: `tar tjf payload/el8.x86_64.glibc2p28/runtime/tk.tar.bz2 | grep -x 'tk9.0/tk.tcl'`.

- [ ] **Step 3: Teach `build-tk.sh` to emit it**

Replace the stale header line claiming `runtime/tk.tar.bz2` with the real behavior, and at the packaging tail (where it currently prints "No runtime archive ...") add:

```sh
echo "==> Packaging Tk script library ..."
(cd "$TK_INST_DIR/lib" && tar cf - tk9.0) | bzip2 -9 \
    > "$REPO/payload/el8.x86_64.glibc2p28/runtime/tk.tar.bz2"
```

Keep the zipfs proof exactly as is (it proves the embedded copy; the archive is the fallback the deployed host actually uses because the shipped `.so` was stripped in the past).

- [ ] **Step 4: Registry entry for `tk`**

In `payload/packages.json`, add to the `tk` entry (keep `kind`, `bins`, `libs`, `depends`, version):

```json
"archive": "payload/PLATFORM/runtime/tk.tar.bz2",
"sentinel": "lib/tk9.0/tk.tcl",
"install_to": "~/.local",
"remove_before_extract": ["lib/tk9.0"]
```

- [ ] **Step 5: Prove `wish` works on a deployed-shaped tree**

Install `tk tcl gui_libs` into a temp root (`./loadout install tk --dest-dir /tmp/tk-proof -y --no-backup` or the test harness's install helper), then under Xvfb run the installed `wish` with a stdin script:

```sh
printf 'puts [package require Tk]\nexit\n' | DISPLAY=:97 wish
```

Expected: prints `9.0.3`, exit 0. Also run with no `DISPLAY`: expected non-zero, no hang.

- [ ] **Step 6: Update the `NO_EXEC["wish"]` comment**

Reword to: Tk runtime is now installed (`lib/tk9.0`), but wish stays NO_EXEC because no zero-exit invocation both proves Tk and avoids the event loop; the T2 magic test exercises it with a stdin script under Xvfb.

- [ ] **Step 7: Payload chain + commit**

Before committing, assert the fragile Tk library was not rewritten:
`git status --short` must NOT list `payload/el8.x86_64.glibc2p28/lib64/libtcl9tk9.0.so.bz2`.

```sh
./build/strip-all-elf-binaries
python3.15 build/gen-installed-sizes
python3.15 build/gen-content-manifest
python3.15 build/gen-installed-sizes --check
python3.15 build/gen-content-manifest --check
git add build/build-tk.sh payload/el8.x86_64.glibc2p28/runtime/tk.tar.bz2 payload/packages.json payload/installed-sizes.json .content-manifest tests/prebuilt-binaries
git commit -m "feat(tk): ship the Tk 9.0 script tree as a runtime archive"
```

---

### Task 2: Magic build script

**Files:**
- Create: `build/build-magic.sh`
- Modify: `build/Dockerfile` only if a real prerequisite is missing (e.g. `tcsh`, `blt-devel`)
- Create: `payload/el8.x86_64.glibc2p28/runtime/magic.tar.bz2`

**Interfaces:**
- Produces: `build/build-magic.sh --tag 8.3.710`, run as `build/build-shell build/build-magic.sh --tag 8.3.710`, writing the runtime archive with `lib/magic/{tcl,sys,...}` and launchers `bin/magic`, `bin/ext2spice`, `bin/ext2sim`.
- Consumes Task 1's installed layout: Tk script tree at `<prefix>/lib/tk9.0`, Tcl/Tk libs at `<prefix>/lib64`.

- [ ] **Step 1: Write the script skeleton** modeled on `build/build-xschem.sh`:

```sh
#!/usr/bin/env bash
# Build Magic VLSI layout tool 8.3.x for el8.x86_64.glibc2p28. ... (header:
# why Tcl/Tk 9 from the payload, why CAD_ROOT, the NEVER-strip rules)
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CLONE_URL="https://github.com/RTimothyEdwards/magic.git"
PLATFORM_DIR="$REPO/payload/el8.x86_64.glibc2p28"
RUNTIME_DIR="$PLATFORM_DIR/runtime"
WORK_DIR="${MAGIC_WORKDIR:-${LOADOUT_BUILD_CACHE:-/cache}/magic-build}"
```

Parse `--tag` (`loadout_require_tag`), require commands, source `build/lib.sh`.

- [ ] **Step 2: Fetch and stage Tcl/Tk 9.0.3**

Fetch the two pinned tarballs (same URLs as Task 1; sha256 in variables, verified with `sha256sum -c`). Run tcl configure (generates `tclConfig.sh`), tk configure (`--with-tcl`), then decompress the payload libs into a staging dir:

```sh
for l in libtcl9.0.so libtcl9tk9.0.so; do
  bzip2 -dc "$PLATFORM_DIR/lib64/$l.bz2" > "$STAGE_LIB/$l"
done
```

- [ ] **Step 3: Configure and build Magic** (tag checked out from `CLONE_URL`):

```sh
./configure --prefix="$MAGIC_INST_DIR" \
    --with-tcl="$TCL_CFG_DIR" --with-tk="$TK_CFG_DIR" \
    --with-tclincls="$TCL_SRC/generic" --with-tkincls="$TK_SRC/generic" \
    --with-tcllibs="$STAGE_LIB" --with-tklibs="$STAGE_LIB" \
    --without-opengl --disable-ccache --disable-magic-builddate
make -j"$(nproc)"
make install
```

Assert after configure: `defs.mak`'s Tk lib spec resolves to `libtcl9tk9.0.so` (not `libtk9.0.so`).

- [ ] **Step 4: Package the tree + launchers**

Copy `$MAGIC_INST_DIR/{bin,lib/magic}` into an archive staging dir. Write `bin/magic` (sh):

```sh
#!/bin/sh
prefix=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
export CAD_ROOT="$prefix/lib"
[ -d "$prefix/lib/tk9.0" ] && export TK_LIBRARY="$prefix/lib/tk9.0"
. "$prefix/share/magic/loadout-gui-env.sh" 2>/dev/null || true   # inlined at build time instead
case " $* " in *" --version "*|*" --commit "*|*" --prefix "*)
    exec "$CAD_ROOT/magic/tcl/magicdnull" -dnull -nowrapper "$@" ;; esac
exec "$CAD_ROOT/magic/tcl/magicexec" -- "$@"
```

Inline `build/gui-wrapper-env.sh` at build time (never a runtime repo dependency). `ext2spice`/`ext2sim`: reuse upstream's installed scripts if they derive paths from `CAD_ROOT`, else write equivalents.

- [ ] **Step 5: RPATH + strip + compress every ELF**

`strip` -> `patchelf --set-rpath '$ORIGIN/../../../lib64:$ORIGIN/../../../lib'` for `lib/magic/tcl/{magicexec,magicdnull}`; `$ORIGIN:$ORIGIN/../../../lib64:$ORIGIN/../../../lib` for `tclmagic.so` (and any other lib); `$ORIGIN/../lib64:$ORIGIN/../lib` for bin ELFs. NEVER touch `libtcl9tk9.0.so` (it is not in this tree; assert the archive contains no copy of it). Then bzip2 the archive.

- [ ] **Step 6: Stage-verify with the build prefix MOVED AWAY**

- Batch: `printf 'load tiny.mag\nextract all\next2spice\nquit\n' | magic -dnull -noconsole` (ship a tiny test cell in the script or the archive's doc dir) -> assert a `M`/`R`/`C` device line in the SPICE output.
- GUI: Xvfb + `magic -d XR` with a timeout -> assert a mapped window (`xdpyinfo`/`xwininfo -root -tree` contains "Magic") and that a Tk command evaluated in its console succeeds (drive with `magic -d XR -noconsole` + stdin if the console is not scriptable).
- Absent Xvfb: print a skip note, do not fail.

- [ ] **Step 7: Run it, fix fallout, commit**

`time build/build-shell build/build-magic.sh --tag 8.3.710`; record the duration in `build/ADDING_BINARIES.md` notes. Commit `build/build-magic.sh` + the archive + any Dockerfile change.

---

### Task 3: Magic registry, launcher install and T2 test

**Files:**
- Modify: `payload/packages.json` (`magic` entry; `@eda` group)
- Modify: `README.md` (generated table), `build/farm-versions`
- Create: `tests/install-magic`
- Modify: `tests/run-all` (test list/docs) and `AGENTS.md` tests list via docs sync

**Interfaces:**
- Consumes: `payload/PLATFORM/runtime/magic.tar.bz2`, sentinel `lib/magic/tcl/magic.tcl`.
- Produces: `magic` on PATH after `./loadout install magic`.

- [ ] **Step 1: Registry entry**

```json
"magic": {
  "kind": "bin", "bins": ["magic"],
  "archive": "payload/PLATFORM/runtime/magic.tar.bz2",
  "sentinel": "lib/magic/tcl/magic.tcl",
  "install_to": "~/.local",
  "remove_before_extract": ["lib/magic"],
  "version": "8.3.710",
  "version_url": "https://github.com/RTimothyEdwards/magic/tags",
  "platforms": ["linux"],
  "tags": ["eda", "layout", "x11"],
  "depends": ["gui_libs", "tcl", "tk"],
  "libs": ["libz.so.1"],
  "description": "VLSI layout editor with DRC, extraction and SPICE netlisting"
}
```

Add `"magic"` to the `@eda` group members. Run `python3.15 build/gen-readme-table` and add a `farm-versions` TOOLS entry (`version` strategy: `magic --version`).

- [ ] **Step 2: Write `tests/install-magic`** following an existing T2 test's harness header (`tests/install-env-xfce4-terminal` is the closest): install `magic` into a temp root/HOME, then assert:
  1. `magic --version` prints `8.3.710` and exits 0.
  2. Batch netlist: `printf 'load ...\nextract all\next2spice\n' | magic -dnull -noconsole` contains a device line.
  3. Under Xvfb (skip with a note if absent): `magic -d XR` maps a window within the timeout; run it with `TK_LIBRARY` unset to prove the launcher supplies it.
  4. No file in the installed tree contains the build prefix (`grep -r` over text files).

- [ ] **Step 3: Run the test directly**

`./tests/install-magic` -> PASS. Then `./tests/run-all --fast` to prove the suite wiring/docs-sync still pass.

- [ ] **Step 4: Payload chain + commit**

Same chain as Task 1 Step 7, staging `payload/packages.json`, archive, sizes, manifest, README, farm-versions, the test.

---

### Task 4: Documentation

**Files:** `build/ADDING_BINARIES.md`, `AGENTS.md`, `.github/copilot-instructions.md`, `docs/HANDOFF.md`

- [ ] **Step 1:** `build/ADDING_BINARIES.md`: magic build notes -- tag, prereqs, configure flags, the Tcl/Tk 9 staging trick, CAD_ROOT/TK_LIBRARY launcher, RPATH values, the never-strip Tk rule, measured build time.
- [ ] **Step 2:** `AGENTS.md`: package behavior section for magic + tk runtime tree; update the tests list with `install-magic`; mention the Tk script tree where Tk is described.
- [ ] **Step 3:** `.github/copilot-instructions.md` per-package pins; `docs/HANDOFF.md` entry (why the Tk repair, what magic links, remaining gaps).
- [ ] **Step 4:** `./tests/run-all --fast` (docs-sync gate) -> PASS; commit `docs: record magic + Tk runtime tree`.

---

### Task 5: Full gates and release 2026.12.1

**Files:** `assurance/release-timings.tsv` (written by the release), tag `2026.12.1`

- [ ] **Step 1: Tier 1+2:** `time ./tests/run-all` -> "All tests passed."
- [ ] **Step 2: Tier 3 (class C):** `time ./tests/run-all --container` -> PASS. If Docker reports the bridge endpoint error: STOP and ask for a reboot (never bypass).
- [ ] **Step 3: Release dry run:**

```sh
SSH_AUTH_SOCK="$HOME/.ssh/loadout-agent.sock" ./build/release --dry-run
```

- [ ] **Step 4: Release:**

```sh
SSH_AUTH_SOCK="$HOME/.ssh/loadout-agent.sock" ./build/release
```

- [ ] **Step 5: Verify (docs/RELEASE.md section 9):**

```sh
gh release view 2026.12.1 --json tagName,isDraft,publishedAt,assets
git tag -v 2026.12.1
git cat-file -p 2026.12.1 | grep '^sha256sums.txt sha256 '
git ls-remote origin refs/heads/main   # == git rev-parse 2026.12.1^{commit}
```

All four assets present, `isDraft=false`, good signature.

- [ ] **Step 6:** Record the trusted release in `docs/HANDOFF.md`; commit `docs: release 2026.12.1` and push.
