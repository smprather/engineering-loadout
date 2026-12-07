# Magic VLSI layout tool as a loadout package

Date: 2026-12-07
Status: design (approved: link Tcl/Tk 9.0.3 and repair the Tk runtime tree)
Request: include <https://github.com/RTimothyEdwards/magic.git>
Release class: **C** (new payload artifact + registry entry), so the Tier 3
container gate runs before the release.

## Intent

Ship Magic (the Berkeley VLSI layout editor: interactive layout, DRC,
extraction, SPICE netlisting) in `@eda`, so the RTL-to-GDS and analog flows we
already ship have a layout editor that reads and writes the same `.mag` cells
and technology files. It is the long-standing open-source counterpart to
KLayout and complements OpenROAD (placement/routing) and xschem/ngspice
(schematic/simulation).

## Goals

- `./loadout install magic` gives a working `magic` on PATH, batch and GUI,
  on EL8 and on any newer host.
- Fully relocatable runtime tree: works from `~/.local`, from a shared prefix,
  and from `--dest-dir` / fake-HOME installs (never a baked build prefix).
- Link the payload's Tcl/Tk **9.0.3** (approach A) -- no third private Tcl copy.
- Repair the shipped Tk runtime tree first: Tk 9.0.3's script library
  (`lib/tk9.0`) is not installed, so `wish` cannot start (`Can't find a usable
  tk.tcl`; a documented gap in `docs/HANDOFF.md`) and Magic's `Tk_Init()`
  would abort. The repair is data-only: ship the Tk script tree at a path Tk
  already searches; the zipfs-bearing `.so` is never patched or stripped.
- Functional smoke, not `--version`: a batch cell load + extract + SPICE
  netlist, and a GUI start under Xvfb with a working Tk console.

## Non-goals

- BLT (optional tree view in the console), IRSIM module, OpenGL device.
- LaTeX documentation regeneration: install the shipped PostScript/man pages.
- Windows/macOS (retired for this repo).
- Bumping magic to a git HEAD: stable tag **8.3.710** only.

## Constraints

- EL8 build machine (`build/build-shell`), glibc 2.28 floor. Tcl/Tk 9.0.3
  headers are fetched at build time (payload ships no headers); the exact
  payload `.so` bytes are decompressed to a staging lib dir and linked against.
- Never bundle glibc, libstdc++, or GL dispatchers.
- Payload tcl/tk 9.0.3: **Tcl** is self-contained (Tcl 9 embeds its script
  library via zipfs -- `tcl_library=//zipfs:/lib/tcl/tcl_library` on a deployed
  tree), so `Tcl_Init` needs no external `init.tcl`. **Tk is not**: its embedded
  zipfs copy does not mount at runtime, and no `lib/tk9.0` tree is installed, so
  `Tk_Init` fails. The repair ships the script tree on the filesystem (Tk
  searches `<prefix>/lib/tk9.0`); `libtcl9tk9.0.so` has no SONAME, so Magic is
  linked against the exact payload filename.
- The zipfs-bearing `libtcl9tk9.0.so` is FRAGILE: never `patchelf`, never
  `strip` it (a post-link rewrite shifts bytes and breaks the embedded zip
  central directory -- it shipped broken once).
- Magic's Tcl sources have explicit Tcl 9 support (`#if TCL_MAJOR_VERSION < 9`
  guards in `database/`, `graphics/`, `dbwind/`).

## Approaches (decided)

- **A (chosen).** Link against the shipped Tcl/Tk 9.0.3 and repair Tk's missing
  script tree; `depends: [tcl, tk]`. One Tcl/Tk story per host, and `wish`
  becomes usable again.
- **B (fallback only).** A private Tcl/Tk 8.6.16 co-located like xschem.
  Rejected as the default: a third Tcl/Tk copy (~20 MB). Revisit only if Tk 9
  still breaks Magic after the script-tree repair.

## Decisions

**D1 -- install shape.** `kind: bin`, `bins: ["magic"]`, a runtime archive
`payload/PLATFORM/runtime/magic.tar.bz2`, `install_to: ~/.local`,
`sentinel: lib/magic/tcl/magic.tcl`, `remove_before_extract: ["lib/magic"]`.
The tree mirrors upstream `make install`: `bin/magic` (our launcher),
`bin/ext2spice`, `bin/ext2sim`, and `lib/magic/{tcl,sys,doc/man,...}`.

**D2 -- launcher.** Our own small `sh` wrapper (house style, not upstream
`magic.sh`): derive `prefix` from `$0` (never `$HOME`), set
`CAD_ROOT=$prefix/lib` (upstream's `$prefix/lib` convention, so magic finds
`$CAD_ROOT/magic/{sys,tcl}`), compose `build/gui-wrapper-env.sh`, and exec
`$CAD_ROOT/magic/tcl/magicexec -- "$@"`. `--version`/`--commit`/`--prefix`
route to `magicdnull` like upstream's launcher. `ext2spice`/`ext2sim` get the
same treatment if upstream's installed scripts bake paths.

**D3 -- Tcl/Tk wiring.** Build-time: fetch `tcl9.0.3-src.tar.gz` and
`tk9.0.3-src.tar.gz` (sha256 pinned), run their `configure` in a scratch prefix
to generate `tclConfig.sh`/`tkConfig.sh`, point magic at
`--with-tcl/--with-tk/--with-tclincls/--with-tkincls/--with-tcllibs/--with-tklibs`
where the libs dir is a staging copy of the payload's `libtcl9.0.so` +
`libtcl9tk9.0.so` (byte-identical to what installs). Because Tk's library has no
SONAME, the link names the exact file (`-l:libtcl9tk9.0.so` or an absolute
path) so the recorded NEEDED is the name the `tk` package installs.

**D3b -- Tk runtime repair.** `tk` gains `runtime/tk.tar.bz2` (the `lib/tk9.0`
script tree from the same pinned Tk source), `sentinel: lib/tk9.0/tk.tcl`,
`install_to: ~/.local`, `remove_before_extract: ["lib/tk9.0"]`; `wish` is
re-probed and its `NO_EXEC` entry dropped once it starts. No ELF is touched:
Tk's own `findLibrary` searches `<prefix>/lib/tk9.0` (it named that path in the
failure). The archive is regenerated with the normal payload chain.

**D4 -- graphics.** X11 plus cairo (`-d XR`), `--without-opengl` (no GL
dispatcher dependency, keeps the closure bundleable; the OGL device is not
needed). BLT stays absent (console degrades, GUI still starts). readline and
zlib stay enabled: EL8's readline 7 / libz.so.1 are covered by the existing
unclaimed-stem / declared-lib rules. `--disable-magic-builddate` for
reproducibility, `--disable-ccache`.

**D5 -- packaging.** Every installed ELF gets `strip` -> `patchelf`
(RPATH `$ORIGIN/../../../lib64:$ORIGIN/../../../lib` from
`lib/magic/tcl/`; `$ORIGIN` first for `tclmagic.so`) -> `bzip2`. Chunk if the
archive exceeds the 40 MiB commit limit. `./build/strip-all-elf-binaries`
then the payload chain (sizes -> manifest) in the documented order.

**D6 -- registry.** `magic` entry: version `8.3.710`,
`version_url https://github.com/RTimothyEdwards/magic/tags`,
`platforms: ["linux"]`, `tags: ["eda","layout","x11"]`,
`depends: ["gui_libs","tcl","tk"]`, `libs: ["libz.so.1"]` (+ readline stems if
the auditor classifies them non-unclaimed), member of `@eda`, `@shared`.

**D7 -- verification.**
- Tk repair: a deployed tree runs `wish` under Xvfb, evaluates a trivial Tk
  script, and exits 0; `tests/prebuilt-binaries` re-enables the `wish` probe.
- `build/build-magic.sh --tag 8.3.710` stage-verifies with the build prefix
  MOVED AWAY: batch `magic -dnull -noconsole` loads a cell, `extract all`,
  `ext2spice`, and asserts a device line in the output; GUI `magic -d XR`
  maps a window under Xvfb AND its Tk console initializes (skip-with-note only
  if Xvfb is absent).
- `tests/prebuilt-binaries` probe entry: `--version` plus the functional batch
  probe if the probe table can express it; otherwise a small T2
  `tests/install-magic` installs into a temp HOME and runs the same netlist.
- Full gates before release: T1, T2, Tier 3 container (`--container`), then
  the release procedure.

**D8 -- docs.** `build/ADDING_BINARIES.md` build notes (mandatory), an
`AGENTS.md` package section, `build/farm-versions` TOOLS entry, README table
via `build/gen-readme-table`, `.github/copilot-instructions.md`, a
`docs/HANDOFF.md` entry, and the release's `sha256sums`/SBOM are automatic.

## Risks

- Tk 9 console quirks in Magic's Tcl scripts (upstream's C guards cover the
  API; the Tcl layer is older). If the GUI is unusable after the script-tree
  repair, the fallback is approach B -- rebuilding Magic entirely against a
  private Tcl/Tk 8.6.16, not a console-only swap (one process, one Tk).
- The Tk script tree must match the `.so` patchlevel exactly (9.0.3) or
  `package require Tk 9.0` fails; both come from the same pinned source.
- Magic's build may want `tcsh` or `blt`; the build script must not `dnf
  install` -- any real prerequisite is absorbed into `build/Dockerfile` in the
  same change.
- `tclmagic.so` is dlopen'd: its own RPATH and the `$ORIGIN` ordering matter.

## Left to the builder

Exact configure flag spellings, the launcher's `--version` plumbing, whether
upstream's `ext2spice`/`ext2sim` scripts need path patching, archive size and
chunking, and the probe-table mechanics -- all settled during implementation
and recorded in `build/ADDING_BINARIES.md`.
