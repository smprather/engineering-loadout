# Payload compression re-tune: bzip2 -> xz

Date: 2026-12-08
Status: design (approach A approved: full switch)
Release class: **C** (installer + payload-wide change), so the Tier 3 container gate
runs before the release that carries it.

## Intent

The shipped payload is ~2.0 GB of bzip2-compressed artifacts (bins, lib64, runtime
tars, portable-python, tree-sitter parsers). bzip2 is both bulky and slow to
decompress. Measured on a representative 126 MB artifact (node):

| | bzip2 | xz -6 | xz -9 | zstd -19 |
|---|---|---|---|---|
| size (38 MB baseline) | 38 MB | 29 MB | 28 MB | 32 MB |
| decompress | 2.89 s | 0.13 s | 0.42 s | 0.11 s |

xz -6 cuts ~25% of the bytes AND decompresses ~20x faster than bzip2, using only
Python's stdlib `lzma`. zstd is faster still but is not stdlib (would add a
runtime dependency on every target host), and -9 buys only 3-7% more size for
3x slower decompression and a 65 MB dictionary.

A second, independent win: stock AlmaLinux 8.10 ships `xz` but NOT `bzip2`, so
`./loadout`'s cold bootstrap (documented as needing bzip2+tar) currently fails on
a bare node. xz removes that requirement.

## Goals

- Every bzip2-compressed payload artifact becomes xz: `bin/*`, `lib64/*`,
  `runtime/*.tar.xz`, `portable-python-*.tar.xz`, tree-sitter parser `.so.xz`.
- The installer reads xz through stdlib `lzma`; no new dependency.
- The `.part-NNN` chunking protocol is unchanged (chunk size, naming shape,
  concatenated-stream reads).
- Build scripts emit xz; the strip tool processes xz tars; the shim bootstraps
  with xz.
- Full payload chain regenerated and the whole suite green, then a release.

## Non-goals

- Wheels (`.whl`) and fonts (`.zip`) -- already zip; recompressing gains nothing.
- The nvim plugin stash release asset (`nvim-plugin-stash.tar.bz2`) -- its name
  is part of the release-asset and fetch-stash protocol; a separate change if
  wanted later.
- zstd or any non-stdlib format.
- Compressing `envs/` sources (installed as plain files by design).
- Dual-format support: installer and payload ship together in one release, so
  there is no mixed tree to support.

## Constraints

- Only Python stdlib `lzma` in the installer (the bundled interpreter has it,
  verified) plus the `xz`/`tar` commands in the shim (xz is on stock EL8).
- EL8 glibc floor and all existing strip/manifest rules unchanged, including
  NOSTRIP for portable-python and the zipfs-bearing Tcl/Tk libs.
- The pre-commit hook's 40 MiB chunking of payload files keeps working.
- Payload files are produced by build scripts, so each script's packaging line
  must change too -- not just a one-off conversion.

## Decisions

**D1 -- format and preset.** `.xz`, `xz -6 -T1` for every payload artifact. The
explicit `-T1` matters: multithreaded xz produces different bytes, and
single-threaded output matches Python's `lzma.compress(preset=6)`, which the
strip tool uses -- without the pin, a build outside the EL8 container yields
different payload hashes. Preset rationale: same size as -9 within 3-7%, 3x
faster to decompress, 8 MB dictionary instead of 64 MB (farm nodes with
per-process memory limits).

**D2 -- naming and chunking.** Logical name `<name>.xz`; chunks
`<name>.xz.part-NNN`. The 40 MiB chunk threshold is unchanged. Concatenated xz
streams are valid input to `lzma.open`, exactly as concatenated bz2 streams were
to `bz2.open`, so the rejoin-then-decompress path keeps working.

**D3 -- installer.** `_Bz2Store` becomes `_ArchiveStore` (instance `_archive`),
`.bz2` matching replaced by `.xz`, `bz2.open` by `lzma.open`, and
`write_bz2_atomic` becomes `write_archive_atomic` (lzma). `find()` matches `.xz`
and `.xz.part-000`. The zip handling in `open_logical` (fonts/wheels) is
unchanged. No legacy bz2 path is kept -- honest names, one format.

**D4 -- producers, all of them.** Not just `build/build-*.sh`: the sweep
covers every producer of payload artifacts -- build scripts, `build/update`
(rolling source archive + taplo driver), `build/taplo/fetch-schemas.py`,
`build/import-portable-python`, `build/import-nodejs`, `build/update-prebuilt`,
`build/repatch-binaries`, `build/verify-binaries` -- and every CONSUMER that
would otherwise go silently wrong: `build/gen-installed-sizes` (would record
compressed size as installed size), `build/scan-for-malware` (would scan
compressed bytes), `build/gen-parser-locks` (globs `.so.bz2`),
`tests/needed-closure` and `tests/payload-interpreter-abi` (would scan zero
artifacts and pass vacuously). `loadout_package_bin` in `build/lib.sh` and every
`bzip2` invocation become `xz -6 -T1`; `.bz2` suffixes become `.xz` (archives via
`tar cf - ... | xz -6 -T1`). Build-script smoke code that READS payload with
`tar xjf` becomes `tar xJf`. A new T1 guard fails when any tracked file under
`payload/` ends in `.bz2`, so a missed producer is loud, never a mixed tree.

**D5 -- strip tool.** `build/strip-all-elf-binaries` opens `.xz` (ELF inside
.xz and `.tar.xz`), rewrites tars as `.tar.xz`, and re-records
`.strip-manifest` wholesale. NOSTRIP prefixes are unchanged.

**D6 -- migration.** A one-shot `build/migrate-payload-to-xz` converts every
existing `.bz2` payload artifact (rejoining parts, decompressing, recompressing
at -6) so no upstream rebuild is needed, then the standard chain runs
(strip -> installed sizes -> content manifest -> both `--check`s). It stays in
`build/` as documentation of how the migration happened. `payload/packages.json`
`archive` fields move `.tar.bz2` -> `.tar.xz`; `payload/installed-sizes.json`
and `.content-manifest` are regenerated (keys change with the extension).

**D6b -- assurance re-pin is part of this change.** `build/gen-parser-locks`
regenerates `assurance/treesitter-parser-locks.json` from the new `.so.xz`
names; the four records that pin payload paths and hashes (`nvim`, `rust`,
`treesitter`, `git-nvim`) are re-pinned after an honest re-run of the scan and
the network-isolated dynamic detonation
(`tests/prebuilt-binaries-almalinux8 --no-build --dynamic`, then
`python3.15 tests/assurance-check`). A recompress keeps the contents, but the
record is a claim about exact bytes and paths, so it is updated deliberately,
not left stale and Tier-1-red.

**D7 -- shim.** `./loadout` requires `xz` instead of `bzip2`
(`xz -dc "$archive"` piped to tar with the same marker-file failure check, since
POSIX sh has no pipefail). The glob becomes `portable-python-*.tar.xz`. Header
comment updated: xz and tar are present on stock EL8 (the Tier 3 image proves
it), on EL7/9 and SUSE too; bzip2 was the less available one. No fallback is
added -- if bzip2 was an acceptable requirement, xz is strictly more available.

**D8 -- tests and docs.** Every test referencing a `.bz2` payload path or
extension is updated (e.g. `env-helix-config`'s hx.bin path is already gone;
`needed-closure`, `prebuilt-binaries`, `install-*` tests stream/inspect
archives). `AGENTS.md`, `build/ADDING_BINARIES.md`, `docs/INSTALLATION.md`,
`README.md` and the shim doc mention the new format and the xz requirement.
`tests/payload-interpreter-abi` keeps pinning the bundled minor.

## Risks

- A build script that shells `tar xjf` on a payload archive during its smoke
  would fail loudly at build time, not silently -- acceptable, but it means the
  sweep must run every affected build at least in check mode.
- `.strip-manifest` `tar-meta` entries and `.content-manifest` hashes all
  change; both are regenerated, and Tier 1's `--check` gates prove them.
- The pre-commit hook's chunker splits by size, extension-agnostic -- verified
  in the plan's first task.
- xz -6 needs ~94 MB at COMPRESS time (build box only); decompress needs 9 MB.

## Verification

- `./tests/run-all` full pass (T1+T2), then `--container` (class C).
- `bash -n loadout` and a cold-bootstrap smoke of the shim on a tree without
  bzip2 (proving the xz path).
- Payload size comparison recorded (bz2 total -> xz total).
- Release after the work, following docs/RELEASE.md.
