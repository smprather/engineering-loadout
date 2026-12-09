# Payload xz re-tune Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Switch every payload artifact from bzip2 to `xz -6 -T1` (installer, shim, build producers, strip/gen tooling, migration of the existing payload), re-pin assurance, and cut a release.

**Architecture:** The installer's `_Bz2Store` becomes `_ArchiveStore` using stdlib `lzma`; the shim requires `xz` instead of `bzip2` (stock EL8 has xz, not bzip2). Existing payload artifacts are converted in place by a one-shot migration script (no upstream rebuild), then the standard chain (strip -> sizes -> manifest) regenerates the manifests. Every producer/consumer is swept, and a T1 guard fails if any tracked payload file ends in `.bz2`.

**Tech Stack:** Python 3.15 stdlib (`lzma`, `tarfile`), POSIX sh, `xz`, EL8 build container.

**Spec:** `docs/superpowers/specs/2026-12-08-payload-xz-design.md`

## Global Constraints

- Format and preset: `.xz`, `xz -6 -T1` everywhere (the `-T1` is load-bearing for byte stability; Python uses `lzma.compress(preset=6)`).
- Chunking protocol unchanged: logical `<name>.xz`, chunks `<name>.xz.part-NNN`, 40 MiB threshold in the pre-commit hook, 45 MiB default in the split tool.
- No dual-format path in the installer: xz for payload artifacts, zip for fonts/wheels, and the nvim plugin stash stays `.tar.bz2` (release asset protocol).
- Payload-mutating work runs ONLY in the EL8 container (`build/build-shell`).
- `.content-manifest` is the source of truth: sizes first, then manifest, then both `--check`s.
- Never strip/patchelf the zipfs-bearing `libtcl9tk9.0.so`.
- Every non-trivial command is timed (`time`).
- Conventional commit messages.

## Review Focus

Most likely to bite, most first; each is pinned by a test in its owning task:

1. **A producer left emitting `.bz2`** -- the next `./build/update` or import silently reintroduces bz2 into a xz payload. Pinned by the Task 4 guard (`no tracked payload file ends .bz2`) and by a Task 3 grep sweep with zero hits outside the stash.
2. **A consumer reading compressed bytes as content** -- gen-installed-sizes would record compressed size as installed size; scan-for-malware would scan the wrong bytes; needed-closure/payload-interpreter-abi would scan zero artifacts and pass vacuously. Pinned by their `--check`/smoke outputs in Task 1 and the full suite in Task 5.
3. **The stash's `.tar.bz2`** -- it stays bz2 while everything else is xz; a helper that assumes one format for every archive breaks the nvim stash install. Pinned by `tests/install-nvim-shared-stash` and `install-nvim-deployments` in Task 5.
4. **The shim on a bare node** -- cold bootstrap must work with xz and no bzip2. Pinned by a Task 1 shim smoke run with `PATH` lacking bzip2.
5. **A stale assurance record** -- pinned payload paths/hashes make Tier 1 red. Pinned by `tests/assurance-check` in Task 4 after the re-pin.

---

### Task 1: Core machinery -- installer, shim, chain tools

**Files:**
- Modify: `loadout_main.py` (`_Bz2Store` -> `_ArchiveStore`, `import bz2` -> `import lzma`, `write_bz2_atomic` -> `write_archive_atomic`, tarfile xz modes, every `.bz2` literal)
- Modify: `loadout` (shim: xz instead of bzip2)
- Modify: `build/strip-all-elf-binaries`, `build/split-bz2` (rename to `build/split-payload`), `hooks/pre-commit`
- Modify: `build/gen-installed-sizes`, `build/scan-for-malware`, `build/gen-parser-locks`, `tests/needed-closure`, `tests/payload-interpreter-abi`

**Interfaces:**
- Produces: `_ArchiveStore` (instance `_archive`) with `resolve/sources/open_logical/release/find` over `.xz` logical paths; `write_archive_atomic(src, dest, mode)`; the split tool `build/split-payload` (same CLI); the pre-commit hook chunks payload files by SIZE and no longer converts archives to `.tar.bz2`.

- [ ] **Step 1: Installer**

  In `loadout_main.py`: `import bz2` -> `import lzma`; rename the class and instance (`_Bz2Store` -> `_ArchiveStore`, `_bz2` -> `_archive`, `write_bz2_atomic` -> `write_archive_atomic`); replace `bz2.open(...)` with `lzma.open(...)`; `find()` matches `.xz` and `.xz.part-000`; tarfile modes `r|bz2` -> `r|xz` (and any `r:bz2`); every `".bz2"` string literal -> `".xz"`. The zip branches in `open_logical`/`_prepare_wheels_dir` unchanged. KEEP bz2 import only where the stash `.tar.bz2` is read directly -- if that path uses tarfile's auto mode, no bz2 import is needed at all.

- [ ] **Step 2: Shim**

  `./loadout`: glob `portable-python-*.tar.xz`; `command -v xz` check with message `loadout: xz not found; cannot decompress $archive`; `{ xz -dc "$archive" || echo fail >"$tmp/.xz-failed"; } | tar xf - ...`; marker check renamed; header comment: xz and tar are present on stock EL8, EL7/9 and SUSE; bzip2 is not part of a base EL8 install.

- [ ] **Step 3: Chain tools**

  `build/strip-all-elf-binaries`: open `.xz`, rewrite tar archives as `.tar.xz`, keep NOSTRIP rules. `build/split-bz2` -> `build/split-payload` (update its docstring and every caller: `hooks/pre-commit`, docs). `hooks/pre-commit`: the archive-conversion case statement converts to `.tar.xz` (not `.tar.bz2`), the candidate grep covers `.xz`, and chunking stays size-based. `build/gen-installed-sizes`, `build/scan-for-malware`, `build/gen-parser-locks`, `tests/needed-closure`, `tests/payload-interpreter-abi`: payload reads via `.xz`, while `nvim-plugin-stash.tar.bz2` and `build/yara/*` dev-tooling reads keep bz2.

- [ ] **Step 4: Verify**

  `python3.15 -m py_compile loadout_main.py && bash -n loadout`; `./tests/run-all --fast` -- expected red only in tests that read the still-bz2 payload (documented in the ledger); a shim smoke with `PATH` excluding bzip2 and a xz-converted portable-python archive in a scratch tree prints the bootstrap message and extracts.

- [ ] **Step 5: Commit**

  `refactor: switch payload compression to xz (installer, shim, chain tools)`

---

### Task 2: Migrate the existing payload

**Files:**
- Create: `build/migrate-payload-to-xz`
- Modify: `payload/packages.json` (`archive` fields `.tar.bz2` -> `.tar.xz`), the whole `payload/el8.x86_64.glibc2p28/` tree, `payload/installed-sizes.json`, `.content-manifest`, `.strip-manifest`, `assurance/treesitter-parser-locks.json`

**Interfaces:**
- Consumes: Task 1's `_ArchiveStore`/chain tools.
- Produces: a payload with zero `.bz2` artifacts (except none), and manifests consistent with it.

- [ ] **Step 1: Write `build/migrate-payload-to-xz`** (run in the container): walk `payload/`, for every logical `.bz2` path (rejoin `.part-NNN` if chunked) decompress and recompress `xz -6 -T1`, write the `.xz` name, delete the old parts; skip `payload/pending-daemon`, fonts, wheels and `python-loaded/wheels`. Idempotent (skip a logical name whose `.xz` exists). Print a before/after byte total.

- [ ] **Step 2: Run it** in `build/build-shell`, time it, record the size delta.

- [ ] **Step 3: Registry + chain.** Update every `archive` field in `payload/packages.json`; in the container run `./build/strip-all-elf-binaries`, then `python3.15 build/gen-installed-sizes`, `python3.15 build/gen-parser-locks`, `python3.15 build/gen-content-manifest`, then both `--check`s.

- [ ] **Step 4: Verify** `./tests/run-all --fast` (expected green or only assurance red, handled in Task 4).

- [ ] **Step 5: Commit** `chore(payload): migrate every artifact to xz`

---

### Task 3: Build producers sweep

**Files:**
- Modify: `build/lib.sh` (`loadout_package_bin`), `build/update`, `build/update-prebuilt`, `build/import-portable-python`, `build/import-nodejs`, `build/repatch-binaries`, `build/verify-binaries`, `build/taplo/fetch-schemas.py`, and every `build/build-*.sh` that mentions `bzip2`/`.bz2` (80 files)

**Interfaces:**
- Consumes: the xz payload from Task 2.
- Produces: every build producer emits `.xz`.

- [ ] **Step 1: Shared helper** `build/lib.sh`: `loadout_package_bin` compresses with `xz -6 -T1` and writes `<stem>.xz`.

- [ ] **Step 2: Scripted sweep.** Replace `bzip2` with `xz -6 -T1` and `.bz2` path suffixes with `.xz` in the listed scripts; `tar` creation via `tar cf - ... | xz -6 -T1`; reads of payload archives via `tar xJf`. Never touch `build/yara*` dev-tooling bz2 or the stash.

- [ ] **Step 3: Prove no producer remains** `grep -rn 'bzip2\|\.bz2' build/build-*.sh build/lib.sh build/update build/update-prebuilt build/import-* build/repatch-binaries build/verify-binaries build/taplo/fetch-schemas.py` -- every hit is either the stash or yara dev tooling (expected list recorded in the commit message). Re-run at least one converted build in check mode (`build/build-shell build/build-magic.sh --tag 8.3.710` is cheap and exercises `tar cJ` packaging).

- [ ] **Step 4: Commit** `build: emit xz from every payload producer`

---

### Task 4: Tests, guard, docs, assurance re-pin

**Files:**
- Modify: tests referencing `.bz2` payload paths; `tests/run-all`; `AGENTS.md`; `build/ADDING_BINARIES.md`; `docs/INSTALLATION.md`; `README.md`; `docs/HANDOFF.md`
- Create: `tests/payload-xz-only`
- Modify: `assurance/records/{nvim,rust,treesitter,git-nvim}.toml`

- [ ] **Step 1: Guard test** `tests/payload-xz-only` (T1, `--deps payload`): fail if any tracked file under `payload/` ends in `.bz2` (allowlist: none), and fail if `xz -6 -T1` is not the documented preset in `build/lib.sh`. Wire it into `tests/run-all`.

- [ ] **Step 2: Test sweep** update every test that names a `.bz2` payload path.

- [ ] **Step 3: Assurance re-pin** in the container: `tests/prebuilt-binaries-almalinux8 --no-build --dynamic` (network isolated), update the four records (paths `.xz`, versions unchanged, new sha256), then `python3.15 tests/assurance-check` PASS.

- [ ] **Step 4: Docs** update the format, preset, shim requirement, and the migration note.

- [ ] **Step 5: Verify + commit** `./tests/run-all --fast` PASS; commit `test+docs: pin the xz payload format and re-pin assurance`.

---

### Task 5: Full gates and release

- [ ] **Step 1:** `time ./tests/run-all` -> "All tests passed."
- [ ] **Step 2:** `time ./tests/run-all --container` -> PASS (class C).
- [ ] **Step 3:** `SSH_AUTH_SOCK="$HOME/.ssh/loadout-agent.sock" ./build/release --dry-run` -> gates pass.
- [ ] **Step 4:** `SSH_AUTH_SOCK="$HOME/.ssh/loadout-agent.sock" ./build/release` -> tag + publish.
- [ ] **Step 5:** Verify per docs/RELEASE.md section 9 (release view, `git tag -v`, sums binding, remote branch).
