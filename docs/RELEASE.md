# Release Procedure

The authoritative, ordered procedure for cutting a release. Release knowledge
used to live scattered across `AGENTS.md`, `docs/SECURITY.md`,
`docs/MAINTENANCE.md`, `docs/HANDOFF.md` and the `./build/release` docstring; every
release then reconstructed it from memory and missed something different. This
file is the single source. If you change the release process, change it here.

**`./build/release` is not the procedure.** It runs the *gates* — malware scan, binary
smoke, version table, checksums + SBOM, secret scan, vulnerability scan, tag, publish.
Everything that makes the payload correct in the first place happens before you invoke
it, and `./build/release` cannot tell that you forgot it.

---

## 0. Pick the release class

The class decides which gates are mandatory. Be honest about it — the whole
point of the classes is that "it's a small change" is exactly when things get
skipped that should not have been.

| class | what changed | Tier 3 container | assurance re-pin | currency sweep |
|---|---|---|---|---|
| **A — no payload** | docs, tests, build tooling only (`build/` is export-ignored) | not required | no | no |
| **B — small payload** | one or more package artifacts, installer untouched | recommended | only if the package has a record | only the bumped packages |
| **C — full** | installer/registry/layout change, or a scheduled release | **required** | **yes** | **yes** |

Anything touching `loadout_main.py`, `payload/packages.json` group membership,
install paths, or repo layout is class C regardless of diff size. A one-line
change to what a group resolves to silently altered ~580 MB of install behavior
once (see *Failure catalogue*, entry 1).

A **scheduled/periodic release is always class C.** That is where the currency
and security work below actually gets done; if you never cut a class C, the
bundle quietly rots.

---

## 1. Authentication first, before any slow work

Settle every credential at kickoff, while you are still at the keyboard. The
gates take ~10 minutes and an unattended prompt at the end does not fail — it
**hangs**.

```bash
gh auth status                       # must be logged in, 'repo' scope
```

Tag signing needs a live ssh-agent holding the key, at a socket the releasing
process can actually reach. **Use the fixed socket** — `~/.ssh/loadout-agent.sock`:

```bash
SSH_AUTH_SOCK="$HOME/.ssh/loadout-agent.sock" /usr/bin/ssh-add -l   # already loaded?

# if not:
rm -f ~/.ssh/loadout-agent.sock
/usr/bin/ssh-agent -a "$HOME/.ssh/loadout-agent.sock" >/dev/null
SSH_AUTH_SOCK="$HOME/.ssh/loadout-agent.sock" /usr/bin/ssh-add ~/.ssh/id_ed25519
```

**Absolute paths on both binaries are required, not stylistic.** The owner's
`~/.config/bash/user/bashrc` shadows `ssh-add`, and the version that shipped
until 2026-08-17 expanded to
`eval "$(ssh-agent -s)" && command ssh-add ~/.ssh/id_ed25519` — so typing
`ssh-add ~/.ssh/id_ed25519` spawned a *brand-new* agent and loaded the key into
that, leaving any agent the release could see keyless. It now defines a function
using the fixed socket above and reusing a live agent, but a bare `ssh-add` is
still not to be trusted on an unknown box.

**Why fixed rather than discovered.** `eval "$(ssh-agent -s)"` puts the socket
at a random `/tmp/ssh-XXXX/agent.N` and exports `SSH_AUTH_SOCK` into that shell
only. Anything not descended from that shell — an agent-driven release, CI —
cannot know which socket to use. On 2026-08-17 the owner had a correctly loaded
agent and the release still could not sign, because its socket was not
discoverable from the releasing process: all ten sockets under `/tmp/ssh-*/`
were stale and refused connection, while the real one was not visible there at
all. A known path is addressable by everyone; a random one is addressable only
by the shell that made it.

Fallback, for a box where the fixed socket was never set up — probe for whoever
holds the key, and treat "no match" as *no usable agent* rather than as a
reason to skip signing:

```bash
FP=$(ssh-keygen -lf ~/.ssh/id_ed25519.pub | awk '{print $2}')
for s in /tmp/ssh-*/agent.*; do
  SSH_AUTH_SOCK=$s /usr/bin/ssh-add -l 2>/dev/null | grep -qF "$FP" && echo "USE: $s"
done
```

Then export the socket for the whole session and run `./build/release` with it.
`./build/release`'s `_preflight()` re-proves signing by signing a throwaway tag with no
tty, no askpass and no `DISPLAY`, and greps the object for a signature block — a
zero exit from the signer is not proof. It blocks the release unless
`--allow-unsigned`. Do not pass that flag; an unsigned tag breaks the top link of
the trust chain (`signed tag -> sha256sums.txt -> payload bytes`).

---

## 2. Currency sweep (class C; bumped packages only for class B)

### 2a. What is behind upstream

```bash
build/check-versions --outdated-only     # bundled vs upstream, GitHub + PyPI
./build/update --list-outdated                 # same, plus how each package updates
```

`./build/update --list` classifies every package: `automated`, `rolling-git`,
`build`, `import-script`, `download`. That classification tells you the work:

- **automated** (`yara-rules`, `nodejs`, `tmux-plugins`, `taplo-schemas`, `env-nvim`,
  `python-loaded`)
  — `./build/update <name>` does it end to end. `env-nvim` is the expensive one: it
  re-mirrors all 78 plugins from upstream (~339 MB, network-bound), so do not
  run it casually. It is also the one with no safety net — the stash is
  gitignored *and* excluded from `.content-manifest`, so a bad rebuild has no
  local baseline to diff and turns no gate red; recovery is `./tools/fetch-stash`
  against a published release. `./build/update` now delegates to
  `build/build-nvim-plugin-stash` and asserts the result really is
  `<org>/<plugin>.git` bare mirrors, after a version that repacked this box's
  `~/.local/share/nvim/lazy` over the stash and shrank it 328 MB → 47 MB.
  Skipping it is defensible when `envs/nvim/lazy-lock.json` has not moved:
  the pins are the source of truth, so an unchanged lockfile means an
  equivalent stash. Say so in the release notes if you skip it.
- **rolling-git** (`open-eda-file-tools`, `text-serdes`, `time-plot`) —
  first-party; `./build/update <name>` rebuilds from
  source HEAD when the commit moved, `--rebuild` forces. The ones with a Rust
  extension must run INSIDE the container (`build/build-shell ./build/update <name>`,
  after `build/build-shell build/container-rust`) — `./build/update` refuses on a
  host whose glibc is newer than EL8's, because maturin rejects the wheel. A repo
  that ships several distributions under one package lists them in
  `rolling_subdirs` (no package does today).
- **build** — needs `build/build-<tool>.sh --tag vX.Y.Z` in the EL8 build
  container (`build/build-shell`).
- **download** / **import-script** — `./build/update <name>` prints the exact recipe.

Bumping any of `nvim`, `rust`, `treesitter`, or `git-nvim`
**also requires an assurance re-pin** — see §4.

### 2b. Security data must be current, not merely present

```bash
./build/update yara-rules              # YARA-Forge ruleset -> build/yara/ (dev tooling)
sudo freshclam                   # ClamAV signatures (needs sudo; do it yourself)
```

A scan against stale signatures is a green light that means nothing. Check the
ClamAV DB date before trusting a CLEAN verdict; `docs/SECURITY.md` covers what
each layer does and what the allowlisted false positive is.

`./build/update yara-rules` records the download in `assurance/downloads.log`
(append-only TSV: ISO-8601 UTC timestamp, URL, sha256). That is trust-on-first-use
provenance — it records what was fetched, it does not verify it against a
published hash.

---

## 3. Build and bump

Run the per-package build script for each `build`-class bump. Two failure modes
recur here and both are silent if you are not looking:

**Patches drift.** A `build/<tool>/*.patch` is textual and its *context* breaks
on unrelated upstream churn — an import re-sort is enough. When a patch fails to
apply, do not mechanically re-roll it. Ask first whether it is still needed:
upstream may have absorbed it (parity-plot v0.7.0 did exactly that), in which
case **delete the patch** rather than rewriting it, and make sure a test asserts
the behavior the patch used to force. A patch only forces an input; a test
checks the result.

**Breaking CLI changes.** A version bump can change the tool's interface
(parity-plot v0.6.0 went TOML-only). The package's own test is what catches it —
run it directly, not just as part of the suite, so you see the failure clearly.

Never bundle from git HEAD, nightlies, or dev builds. Stable tagged releases
only; `build/*.sh` enforce `--tag`. The sole exception is the first-party
`rolling-git` set.

---

## 4. The post-payload chain — MANDATORY, IN THIS ORDER

Any change under `payload/` requires all four, in order. Skipping the manifest
step leaves Tier 1 red, and `./build/update --commit` will happily commit the drift.

```bash
./build/strip-all-elf-binaries                    # 1. strip/normalize/chunk; updates .strip-manifest
./loadout completion bash > envs/bash/global/completions/loadout.bash   # 2. only if verbs/flags/package names changed
python3.15 build/gen-installed-sizes        # 3. re-pin every artifact's UNCOMPRESSED size
python3.15 build/gen-content-manifest       # 4. re-pin every payload sha256
python3.15 build/gen-installed-sizes --check    # 5. prove it
python3.15 build/gen-content-manifest --check   # 6. prove it
```

**Step 3 comes before step 4 and the order is not cosmetic.**
`payload/installed-sizes.json` lives *under* `payload/`, so `.content-manifest`
hashes it; regenerate the sizes map last and the manifest pins the previous
one, turning Tier 1 red on a tree that is otherwise correct. Both have
`--check` modes wired into Tier 1, so getting it wrong fails a gate rather
than shipping.

`./build/update` runs steps 1, 3 and 4 automatically for the paths it mutates. A
manual build script does **not** — you run them.

`.content-manifest` is regenerated **wholesale**; it cannot accept one file and
reject another. So settle any unrelated payload drift in the tree *before*
regenerating, or you will silently bake it in.

**The export gate.** `build/verify-manifest-export` proves the COMMITTED
`.content-manifest` against `git archive HEAD`; it runs in Tier 1, in the
`build/export` preflight, and as release Step 3b. Before it existed, `--check`
compared the working directory only, so a manifest generated on a host that
carried gitignored files under a vendored plugin (`tmux-persist/.agents/`,
`.codex/`, `.claude/`) verified there and failed with 158 MISSING entries in
every clean clone and export. Generation now skips untracked+ignored files
(`git ls-files -o -i --exclude-standard`) and `--check` reports such an entry
as NOT-SHIPPED; the gate is what proves the COMMITTED manifest, which a
dirty-tree `--check` cannot. The nvim stash exception is untouched: it is a
release asset, absent from both the export and the manifest, and verified
through `sha256sums.txt` -> `.content-manifest.fetched`.

**Assurance ledger re-pin** — required when you bumped `nvim`, `rust`,
`treesitter`, or `git-nvim`. Update the
package's `assurance/records/<pkg>.toml` (version, ref, artifact hashes) and
honestly re-run the scan and the dynamic detonation:

```bash
tests/prebuilt-binaries-almalinux8 --no-build --dynamic   # network-isolated
python3.15 tests/assurance-check
```

`assurance-check` detects drift; it does not fix it. The re-pin is manual and
deliberate — it is a claim you are making about provenance.

---

## 5. Documentation sync

Docs drift is not cosmetic here: `AGENTS.md` is the contract the next session
reads, and a wrong statement in it causes wrong work later.

- **README package table** — every row's version must equal
  `payload/packages.json`. Regenerate with `build/gen-readme-table`; never
  hand-edit. `build/gen-readme-table --check` is a Tier 1 gate, so the table
  can no longer silently rot (it once carried 30 stale versions — failure
  catalogue entry 8 — precisely because the instruction to "regenerate" had no
  tool behind it and no gate). Font and `env-*` packages are intentionally
  excluded; rows are only rewritten when the name matches a registry entry.
- **`AGENTS.md`** — package behavior sections, the repo-structure tree, group
  membership, CLI flags. If you deleted a patch or a package, grep for its name.
- **`.github/copilot-instructions.md`** — carries its own per-package pins that
  drift independently of AGENTS.md's.
- **`docs/HANDOFF.md`** — what the next session reads first. Record *why*, not
  just what.
- **`docs/SECURITY.md`** — only claim a control that exists. It claimed the tmux
  plugin lockfile pinned the bundle for weeks while that file had never been
  committed.

Verify every path you write actually exists. The repo reorganised into
`envs/` + `payload/`, and pre-reboot paths still surface in docs.

---

## 6. Test gates

```bash
./tests/run-all --fast        # Tier 1: syntax/lint, resolver, registry, manifests, assurance
./tests/run-all               # + Tier 2: integration installs into temp roots
./tests/run-all --container   # + Tier 3: stock AlmaLinux 8.10 (class C: REQUIRED)
```

**Stock EL8 is the verification baseline for install behavior; this box is not.**
The dev machine is far from stock and has repeatedly masked real breakage — the
build box had a new-enough NSS only because the firefox RPM pulled it in; six
scripts with `python3` shebangs contained 3.14-only syntax and "worked" solely
because `~/.local/bin/python3` is 3.14.

Expected Tier 3 skips, all host-contract and all fine: `cloc` (host perl),
`verilator` (host perl), `meld` (host `/usr/bin/python3.6`), GL GUI apps such as
`klayout` (host OpenGL dispatcher), and — since 2026-08-09 — `firefox` (needs
user namespaces; its sandbox calls `clone(CLONE_NEWUSER)` before it will print
`--version`, and Docker blocks that) plus `idle3`/`idle3.15` (need a loadable
Tk; IDLE imports Tkinter before it parses arguments). Those last three are
skipped via a PROBE, not a hardcoded exception, so on a host that has the
capability they must still exit 0.

Before believing any pass, ask what the test would have printed had the feature
been absent.

---

## 7. Commit

The pre-commit hook re-stages only paths the commit already stages (it never
runs `git add -A` since 2026-10-27; hooks/README.md), so what you `git add` is
what ships. Still check `git status` before committing: an untracked payload
file is covered by a regenerated `.content-manifest` only if you add it too.

The hook also runs `ruff format` **before** `ruff check`, so formatting can move
a `# noqa` off the line it was suppressing and fail its own lint step. Prefer a
real fix (e.g. binding loop variables as default args) over a suppression that
reformatting can dislodge.

---

## 8. Release

```bash
SSH_AUTH_SOCK=<keyed-socket> ./build/release --dry-run    # gates only, no tag/publish
SSH_AUTH_SOCK=<keyed-socket> ./build/release              # tag + publish
```

Useful flags: `--tag <tag>` (default: derived, see below), `--no-cache` /
`--clear-cache` (force fresh smoke + scan). Do **not** use `--skip-scan` or
`--allow-unsigned`.

**Tag scheme: `YYYY.M.N`.** No leading `v`; N is a 1-based counter within the
month, unpadded (canonical PEP 440 -- date-based release segments are permitted,
leading zeros are not). A bare run derives the next counter for the current
month: `2026.9.1`, `2026.9.2`, ..., then `2026.10.1` when the month rolls over.
Old `v<YYYY.MM.DD>` tags and releases stay as history -- renaming them would
break the signed trust chain -- and they are never counted.

**Bump vs. overwrite.** These are the only two moves, and the choice is
exposure/trust, not the size of the fix:

| the release being superseded | move |
|---|---|
| **not yet trusted** -- a half-finished run, or a defect found before section 9 verification | **overwrite**: `./build/release --tag 2026.9.N` replaces that release and moves the tag (stash reused when bytes match) |
| **trusted** -- section 9 verified, plausibly consumed | **bump**: bare run, next N, however small the fix |

A bare run refuses to bump when the month's latest tag has no fully published
release (missing, draft, or unreadable state): it prints the exact `--tag`
repair instead of stranding it. Once a release is trusted, never overwrite it:
consumers are offline-first, `-V` cannot distinguish an overwritten tag, so a
new N is the only update signal they get. "No new packages / no CLI change" is a
sanity check on that judgment, not the criterion.

**The branch is pushed before the tag, by the script.** Through v2026.08.09 this
script pushed only the tag, so `origin/main` could still point at the *previous*
release while the new release advertised a commit that was on no remote branch —
reachable only through the tag. Anyone pulling `main` got the pre-release tree.
Section 9's checks all pass while that is true, which is why it survived. The tag
step (Step 6) now runs `_push_release_branch()` first: it refuses a detached HEAD, pushes the
current branch, and re-reads `git ls-remote` to confirm the remote ref actually
moved. Ordering is deliberate — a branch pushed without a release is an ordinary
commit, a release published without its branch is the broken state — so a failure
here blocks the release rather than half-publishing one.

**What is incremental and what is not** (measured 2026-07-25; re-measured
2026-11-07 after the per-artifact verdict work):

- **Stash reuse works and is the big win.** The ~339 MB nvim plugin stash is
  reused when the tag's release already exists and the bytes match (size +
  sha256 from the previous `sha256sums.txt`). Note the gate is
  `_remote_release_exists(tag)` — reuse only fires on a **same-tag re-release**.
  A brand-new tag always re-uploads, no matter how little changed.
- **The smoke and malware scan are per-artifact now, not all-or-nothing.**
  Each artifact carries a recorded verdict keyed on the exact bytes it covers
  under the current engine/rules/script fingerprint: the scan re-extracts and
  re-scans only changed artifacts, and the smoke re-installs only changed
  artifacts (installer stamps) and re-probes only binaries whose inputs
  changed. A one-wheel change costs seconds-to-a-minute of gates, not ~10
  minutes. The trust model is what makes that sound: detection is a function
  of (bytes, engine, rules), so a recorded clean verdict over unchanged bytes
  under an unchanged fingerprint is exactly as strong as re-running; any
  engine, rules, scanner-script, installer or probe-script change invalidates
  every verdict and forces the full run. `tests/incremental-verdicts` (T1)
  pins the behavior. `--no-cache` on `./build/release` (or on
  `build/scan-for-malware` / `tests/prebuilt-binaries` directly) still forces
  the full smoke and full 11 GiB scan — use it for a periodic deep scan; a
  scheduled/periodic release (class C) gets the full run anyway.

**Dirty tree.** `build/release` refuses one before the gates and again before
tagging (the timing and skip-scan logs are exempt; `--dry-run` only warns).

**Secret scan, vulnerability scan, SBOM.** Every release also runs
`build/secret-scan` (tree + full history), `build/vuln-scan` (the newest
version of each package per wheelhouse; findings must be baselined in `assurance/vuln-baseline.json` with a written
reason), and `build/sbom` (inside the
checksum step, so `sbom.cdx.json` is covered by `sha256sums.txt` and attached
as a fourth asset). None of the three is cached; together they cost about a
minute. Step 3b is uncached too: it verifies `HEAD:.content-manifest` against
`git archive HEAD`, so a manifest that covers files the commit does not contain
blocks the release instead of shipping. See `docs/SECURITY.md` section 8.

---

## 9. Verify after publishing

Never trust the publish exit code. Re-read the release:

```bash
gh release view <tag> --json tagName,isDraft,publishedAt,assets
git tag -v <tag>          # must print a Good signature
git cat-file -p <tag> | grep '^sha256sums.txt sha256 '   # the binding fetch-stash checks
```

Confirm `isDraft=false` — deleting a tag drafts its release, and a draft is
invisible to `/releases/latest`, which is what `./tools/fetch-stash` resolves. Confirm
all four assets are present (`sha256sums.txt`, `default.content-manifest`,
`nvim-plugin-stash.tar.bz2`, `sbom.cdx.json`) and the stash size matches local.

Also confirm the released commit is on the remote branch — every check above can
pass while it is not (see section 8):

```bash
git ls-remote origin refs/heads/main    # must equal `git rev-parse <tag>^{commit}`
```

The 2026-07-22 release shipped an unsigned tag silently because nothing ever
re-read the object. Re-read it.

A release becomes *trusted* for the overwrite policy in section 8 once these
checks pass. Before that, an in-place repair with `--tag <same tag>` is
legitimate; after it, cut the next N -- never move a verified tag.

---

## Failure catalogue

Every entry is a mistake that actually shipped or was caught late. Each names
what now catches it — where nothing does, that is the open risk.

| # | mistake | now caught by |
|---|---|---|
| 1 | the retired curated mega-group silently lost 9 env bundles when `@envs` was redefined; the curated install shipped ~580 MB of nvim data with no config to use it | groups now list members explicitly and that mega-group is retired entirely (the resolver points at `@shared-all` + `@envs-all`); **no automated check** — verify `./loadout resolve @shared-all` after any group edit |
| 2 | Six scripts had `python3` shebangs but 3.14-only syntax; dead on stock EL8, masked by the dev box's `~/.local/bin/python3` | `tests/run-all` py_compiles every first-party Python file |
| 3 | `ruff.toml` excludes were pre-reboot paths matching nothing, and `select` replaced ruff's defaults, disabling pyflakes entirely | excludes corrected; `F,E4,E7,E9,B` enabled |
| 4 | Lint gate ran on one file behind `if command -v ruff` — a silent skip | gate covers all first-party Python; missing ruff is a hard FAIL |
| 5 | `.content-manifest` never regenerated after `./build/update` mutated `payload/` | `./build/update` now regenerates it; Tier 1 `gen-content-manifest --check` |
| 6 | Unsigned release tag shipped silently | `_preflight()` proves signing before any gate; post-tag re-read aborts |
| 7 | `docs/SECURITY.md` claimed a tmux plugin pin whose lockfile had never been committed | lockfile now committed; **no automated check** that a documented control exists |
| 8 | README package table: 30 stale versions, 6 missing packages | `build/gen-readme-table`, gated by `--check` in Tier 1 (**fixed** 2026-08-03; it immediately found 16 stale rows) |
| 9 | Release-notes version table reports the **build box's installed binaries**, not the registry — 29 of 93 rows wrong | **FIXED 2026-10-23**: built from `payload/packages.json` (`_version_table_from_registry`), 151 shipped rows, no `farm-versions` dependency |
| 10 | Test version literals (`0.5.0`) went stale on every bump | `tests/install-parity-plot` reads the expected version from `packages.json` |
| 11 | A patch's redundant hunk broke on upstream import re-sorts | patch reduced to the one hunk that carries meaning |
| 12 | `./build/update tmux-plugins` cloned a commented-out `@plugin` line | anchored regex skips comments |
| 13 | v2026.08.09 published with its commit on **no remote branch** — `./build/release` pushed the tag only, so `origin/main` still held the previous release while §9's checks all passed | `_push_release_branch()` runs first in the tag step (Step 6): refuses a detached HEAD, pushes the branch, re-reads `git ls-remote` to confirm |
| 14 | `ty` was in `rust-tool-locks.txt` but absent from **every crate store ever built** — `astral-sh/ty` is a thin repo whose Rust source is a `ruff` submodule, so it had no root `Cargo.lock`, the builder WARNed and skipped it, and exited 0. `surfer` was missing the same way (submodule *path deps*, so its sync failed even though it has a lock). `--check-policy` printed OK throughout, because it compared **refs** to `packages.json` and never store **contents** | builder records per-tool crate counts to `assurance/crate-store-tools.tsv`; `verify-crate-store` gained `check_coverage()`, called from `check_policy()`, which fails on any pinned tool with 0 crates. Submodules are now initialised unconditionally after every clone. **Retired 2026-10-08 with the crate store** -- the pins, coverage TSV and policy gate no longer exist; the lesson (a gate comparing refs, not contents, can false-green) stands |
| 15 | `tests/rust-offline-almalinux8` cloned a **hardcoded ripgrep 15.1.0** while the locks and registry moved to 15.2.0 (`552fb4e`, 2026-08-04), so the offline rebuild could not resolve `globset`'s deps. Broken for 13 days: **nothing in `tests/run-all` ever invoked this test**, at any tier | version now read from `payload/packages.json` and passed as a `--build-arg` (same fix as entry 10); the test is wired into Tier 3, so `--container` runs it. **Retired 2026-10-08 with the crate store and its Tier 3 test.** |
| 16 | 2026.10.2 shipped a `.content-manifest` with 158 entries for gitignored `.agents/`, `.codex/` and `.claude/` files under the vendored tmux-persist tree. `gen-content-manifest --check` passed on the release host (the files were right there) and failed MISSING in every clean clone or `git archive` export; `build/export` refused. A signed tag cannot catch this -- it signs the commit, and the commit's manifest listed files the commit does not contain | generation now excludes untracked+ignored files (`git ls-files -o -i --exclude-standard`); `--check` reports a present-but-unshipped entry as NOT-SHIPPED; `build/verify-manifest-export` verifies `HEAD:.content-manifest` against `git archive HEAD` in Tier 1, `build/export` and release Step 3b; `tests/content-manifest-shipped-set` pins the ignored-vendored-file cases |

### Fixed: release-notes version table (entry 9)

`./build/release` used to build the "Pre-built binary versions" table from
`build/farm-versions --format tsv`, which probes **binaries installed on the
build box**, not `payload/packages.json`. On 2026-07-25 that published a table
claiming parity-plot 0.2.0 while the release shipped 0.7.0; 29 of 93 rows
disagreed with the registry (`vim`/`gvim`, `uv`, `ruff`, `fzf`, `tmux`, …).

**Fixed 2026-10-23:** `_version_table_from_registry` reads
`payload/packages.json` directly. The generated "Shipped package versions"
table covers every non-disabled, versioned registry entry (151 today), including
python tools and fonts, and can no longer describe the builder's box.
`farm-versions` remains the right tool for "what is installed here", which is a
different question.
