# Architecture

Internal design of the Engineering Loadout package manager and configuration system.
For installation and usage, see the [README](../README.md).

---

## Package Registry

The installer is driven by `payload/packages.json` (`schema_version: 3`) -- a typed
registry that names every installable thing: binary, library bundle, runtime archive,
config bundle, font, data cache, Python tool.

### Package kinds (`kind` field)

| Kind | Description |
|------|-------------|
| `bin` | Pre-built binary/binaries (`.xz` -> `<prefix>/bin`) |
| `lib-bundle` | Group of shared libraries (`.xz` -> `<prefix>/lib64`) |
| `runtime` | Runtime archive (`.tar.xz` -> unpacked destination) |
| `typelib` | GObject `.typelib` file -> `<prefix>/lib/girepository-1.0/` |
| `python-base` | Portable Python archive, installed via bundled `install.sh` |
| `python-tool` | PyPI tool installed via `uv tool install` from bundled wheels |
| `python-suite` | One curated Python environment (`uv venv`) from a private wheelhouse; no shared-bin launchers; `standalone` (explicit install only) |
| `env` | Per-user config bundle (shell rc, editor configs) |
| `font` | Font archive -> `~/.local/share/fonts/` (shared tree: once to `<prefix>/share/fonts/` + `<prefix>/etc/fonts/loadout-fonts.conf`) |
| `data` | Data archive (Tree-sitter parsers, etc.) |
| `group` | Virtual group -- no artifacts; just a `members` list |

Every package also declares:
- `platforms: [linux]` -- resolver filters by current platform; `'linux'` is the sole
  value (windows/macos vocabulary retired 2026-08-31)
- `tags: [...]` -- free-form labels for `list --tag T`
- Per-kind artifact fields: `bins`, `libs`, `archive`, `wheels`, `uv_tool`,
  `requirements`, `lock`, `wheels_dir`, etc.
- `requires_python` (python-tool only): the PEP 440 specifier the install
  interpreter must satisfy (`==3.15.*` when the entry's wheels are ABI-locked
  to one CPython minor, else the upstream floor). The resolver compares it with
  the bundled interpreter and aborts before any phase runs.
- `version`, `description`, `homepage`
- Optional upstream version tracking: `version_url`, `version_pattern`,
  `version_url_accept`, `version_url_ua`

There is no "default install" -- the user always names packages or groups explicitly.

### Groups

Entries whose keys start with `@` carry a `members` list and expand recursively
with cycle detection. Synthetic groups computed at runtime: `@shared` (every
non-env, non-optional package), `@shared-all` (`@shared` plus the `optional:
true` packages -- the full shared tree), `@envs` (env-bash + env-tcsh + env-xfce4-terminal, plus env-bash's recommends),
`@envs-all` (every env config bundle), and `@all` (literally everything:
`@shared-all` plus `@envs-all`). There is no bare `all` keyword: it
meant "every non-optional package", the opposite of the `-all` suffix used by
`@shared-all` / `@envs-all` ("+ optionals"), so it was removed. The former
curated mega-group is retired: the resolver raises a loud error naming
`@shared-all` (bundled tools) followed by `@envs-all` (per-user shell configs).

### Disabled packages

`disabled: true` (with an optional `disabled_reason`) takes a package out of
service. It is excluded from every sweep (`@shared`, `@shared-all`,
`@envs-all`, `@all`) and refused when named directly, with the reason printed.
The state cascades UP hard `depends` edges only: a package that hard-depends on
a disabled one is disabled too, while a soft `recommends` edge never propagates
and a disabled package reached through a group is skipped with a warning.
`loadout info` prints the status and reason. "Disabled" is never called
"offline" -- in this project offline means "needs no network".

### Dependencies

- `depends` -- hard dep. If a depender is selected and the dep is skipped, the
  resolver raises `ResolverError` (unless `--no-deps` or `--force`).
- `recommends` -- soft dep. Auto-pulled when available; silently dropped if
  skipped, unknown or disabled, or if its own hard deps would make the next
  `walk_depends` raise (the recommendation is soft, so the package is dropped
  rather than the whole resolution failing). Depends and recommends are walked
  alternately until the set stops changing, so a recommended package's own
  hard depends are pulled in too.

---

## Resolver

`resolve_tool_selection(args, registry)` runs at install time:

1. Parse `--skip` (repeatable; each value may be a comma list; glob patterns
   matched against registry keys; groups expand).
2. Build initial set from positional `PKG` args (groups expanded). At least one
   package or group must be named; bare `install` errors with a non-zero exit
   code.
3. Subtract `--skip`.
4. Walk hard `depends` -- raise `ResolverError` on skipped hard dep
   (unless `--no-deps` or `--force`).
5. Walk soft `recommends` -- silently drop skipped/unknown, and a recommend
   whose own hard deps are skipped/disabled.
6. Filter by current platform.

### CLI surface

```bash
# Inspect the registry
./loadout list                                  # all packages
./loadout list vim tmux                         # names matching either filter
./loadout list --groups                         # all @-groups + member counts
./loadout list --groups editor cli              # group names matching either filter
./loadout list --tag editor                     # filter by tag
./loadout search vim                            # substring search; shows @groups
./loadout info gvim                             # metadata + reverse-deps + group memberships
./loadout info @core-cli                        # group members
./loadout resolve gvim                          # dry-run; prints resolved set by kind
./loadout doctor                                # platform + registry integrity check

# Selection (positional PKG args + --skip)
./loadout install octave                        # single package; deps auto-pulled
./loadout install @gui-suite                    # group; expands recursively
./loadout install @shared-all                  # all bundled tools (shared tree)
./loadout install @envs-all                    # all per-user config bundles
./loadout install @shared-all --skip @fonts-all      # drop all font packages
./loadout install @shared-all --skip 'font-*'        # same, by glob
./loadout install @core-cli vim                 # exact set (deps still walked)
./loadout install gvim --no-deps                # skip dep walking
./loadout install gvim --skip gui_libs --force  # warn on conflict, continue
./loadout install octave --dry-run              # resolve + print; no writes
```

---

## Pre-Built Binary Pipeline

All binaries and shared libs are stripped, patchelf'd, and xz-compressed before
commit (`xz -6 -T1` -- the preset is pinned because xz >= 5.6 defaults to `-T0`,
whose multithreaded block layout depends on the host's core count and would make
the same tree compress to different bytes; repo archives are hashed into
`.content-manifest`). The installer is pure decompress + chmod -- no runtime
patchelf needed.

**Order is critical: strip -> patchelf -> xz.**
Patchelf after strip corrupts the binary (patchelf reorganizes ELF segments to fit
the new RPATH string; strip after patchelf sees `.dynstr` outside a `PT_LOAD` segment).

RPATH conventions:
- Executables: `$ORIGIN/../lib64:$ORIGIN/../lib`
- Shared libs (gui_libs group): `$ORIGIN` (libs find each other in the same flat dir)
- Shared libs (exclusively owned): no patchelf needed

The pre-baked `$ORIGIN` token is resolved by `ld.so` at load time, so baking it in
the repo is identical to setting it post-install. Avoids NFS lock issues on running
binaries.

Platform directory: `payload/el8.x86_64.glibc2p28`
- `bin/*.xz` -> `<prefix>/bin`
- `lib64/*.xz` -> `<prefix>/lib64`
- `runtime/*.tar.xz` -> unpacked per runtime installer function
- `wheels/` -> offline PyPI wheels for `uv tool install`

Shared artifacts land under the install root `<prefix>` (default
`$XDG_DATA_HOME/loadout`, i.e. `~/.local/share/loadout`; `~/.local` only in
legacy `dest_dir = "~"` HOME mode). Per-user env config, caches and
Neovim data always land under the real `$HOME`; fonts do too, except on a shared
tree (install root outside `$HOME`), where they go once into
`<prefix>/share/fonts`. See `docs/INSTALLATION.md`
for the resolution order and the `prefer`/`PATH` contract.

Never bundle: `libc.so.6`, `libm.so.6`, `libpthread.so.0`, `libdl.so.2` (glibc --
must match system's `ld-linux.so.2`), `libGL.so.1`/`libGLX.so.0` (OpenGL dispatcher --
must be driver-linked), `libstdc++.so.6`/`libgcc_s.so.1` (C++ runtime).

See `build/ADDING_BINARIES.md` for the full workflow and per-tool build notes.

---

## Configuration Layer System

Shell configuration flows `global -> corp -> site -> team -> project -> user`.
Neovim and tmux intentionally use only `global -> user`. In both models, later
layers override earlier ones without modifying the repo-managed global files.

### Bash

Entry point: `envs/bash/bashrc` sources `config.sh` then `bashrc` for each layer in order.
Layer dirs live at `~/.config/bash/<layer>/` -- user-created, never committed here.

```
~/.config/bash/
  global/      <- repo-managed canonical config
  corp/        <- corporation overrides (user-created)
  site/        <- site overrides
  team/        <- team overrides
  project/     <- project overrides
  user/        <- personal overrides
```

Completions are auto-sourced from each layer's `completions/*.bash`.
See `envs/bash/README.md` for hook injection points (numbered `global_hooks/N.sh`).

### Neovim

Entry point: `envs/nvim/init.lua` -- thin dispatcher with four phases:
1. Source `config.lua` per layer -> sets `vim.g.cfg_*` defaults and overrides.
2. Bootstrap lazy.nvim (offline-safe: skips plugin setup if git clone fails).
3. Collect plugin specs from each layer's `plugins/` dir.
4. Source `init.lua` per layer -> options, keymaps, autocmds, LSP.

Layer dirs live at `~/.config/nvim/lua/<layer>/`.

```
~/.config/nvim/lua/
  global/      <- repo-managed: config.lua, init.lua, plugins/
  user/        <- personal overrides, preserved across reinstall
```

Older `corp/`, `site/`, `team/`, and `project/` directories are left intact on
install but are no longer loaded. The installer warns when any contains files.

### Tmux

tmux reads the managed dispatcher at `~/.config/tmux/tmux.conf` natively (tmux
>= 3.1; no `~/.tmux.conf` symlink). It
sources `tmux-settings-global.conf`, then `tmux-settings-user.conf` (which wins),
then `tmux-global.conf`, then `tmux-user.conf`, then starts TPM so user plugin
declarations are visible. The plugin tree is `~/.config/tmux/plugins/`; the
legacy `~/.tmux` symlink and the nested `.config/tmux/tmux/` level were retired
2026-10-08. The installer refreshes the managed files and preserves
the user files. A legacy `~/.tmux.local.conf` is no longer loaded;
interactive installs offer to migrate it.

---

## Installer Internals

`./loadout` is a POSIX-sh shim (~230 lines) that resolves a Python 3.15
interpreter in this order:

1. `${XDG_DATA_HOME:-~/.local/share}/loadout/bin/python3.15` -- installed at
   the default install root via `loadout install portable-python`.
2. `~/.local/bin/python3.15` -- a legacy HOME-mode install.
3. `<repo>/.loadout-bootstrap/bin/python3.15` -- warm bootstrap cache from a
   prior run, trusted only when `.loadout-bootstrap/.complete` names the
   current payload archive (an interrupted extraction, or a cache from an older
   archive or minor version, is re-extracted).
4. Cold bootstrap: takes an atomic `mkdir .loadout-bootstrap.lock` claim,
   decompresses `payload/<platform>/portable-python-*.tar.xz` into a
   `.loadout-bootstrap.tmp.<host>.<pid>` dir beside the cache, checks the
   interpreter runs, writes the stamp, then moves it into place -- a
   half-written cache is never used, and a concurrent first run waits for the
   published stamp instead of racing the move. A stale claim is reclaimed under
   a separate `.loadout-bootstrap.lock.reclaim` claim that re-reads the owner
   after acquisition, so two waiters cannot both delete (and one cannot remove
   the fresh lock the other just re-acquired). Requires `xz` + `tar` in
   `PATH` only -- both ship with every supported base system.

A config.toml `dest_dir` root is not probed (reading TOML needs Python). The
Python minor version is spelled once in `loadout_main.py` (`_BUNDLED_PY`);
`tests/payload-interpreter-abi` fails when it stops matching the archive, and
`tests/shim-bootstrap` pins the order above.

Once an interpreter is found, the shim execs `loadout_main.py` under it
(shebang `#!/usr/bin/env python3.15`). `loadout_main.py` enforces
Python >= 3.14 via a `sys.version_info` gate. The bootstrap cache is
per-clone (alongside the script, not in `$HOME`), so the boot path never
depends on `~/.local` existing yet. `.loadout-bootstrap/` and its transient
`.loadout-bootstrap.lock/` are gitignored.

All subprocess calls use absolute paths resolved at startup (`_LDD`,
`_UNAME`, `_GETCONF` via `_find_tool()`) to avoid accidentally picking up
binaries being installed.

**Atomic writes:** Every installed file is replaced by an inode swap -- a temp file
in the same directory, then `os.rename`/`os.replace` -- never truncated in place.
xz artifacts use `write_archive_atomic`; runtime archives are extracted into a
dot-hidden `.loadout-stage.*` dir inside the destination and moved into place
entry by entry (`extract_tar_replacing`); Tree-sitter parsers, typelibs and the
nvim-qt shim use `_copy_atomic`/`write_archive_atomic`. A running process that has a
library mmap'd keeps the old inode (no SIGBUS, no mixed pages), and a running
executable is replaced without ETXTBSY. Rejoined chunked archives are deleted as
soon as extraction ends, failed or not (`_ArchiveStore.release`), not held until exit; chunked
font zips are read in place from their parts (`_PartsReader`) and never
rejoined.

**Install stamps:** A step that placed files records them in
`<prefix>/.loadout-stamps/` (`_InstallStamps`): per single file (bins, libs,
parsers, font members) the source digest and the installed file's size, mtime,
inode and mode; per multi-file step (runtime archives, the vim runtime, the plugin
stash) a key over the source hashes, the destination, the registry entry and the
installer's own sha256, plus the state of every placed entry after relocation.
`install` skips a step whose stamp still matches, so a no-op `install @shared`
takes about 14 s instead of 207 s. Anything that differs redoes the step, and
`reinstall` ignores the stamps.

**Per-phase gating:** Each install phase (`install_prebuilt_binaries`, `install_fonts`,
etc.) receives `selected_tools` and short-circuits with a `SKIP`
row when its package(s) are not in the resolved set.

**Platform fallback:** If no exact platform directory exists, the installer may use a
compatible same-arch glibc build whose glibc version is not newer than the host's.

**Layer install scripts:** After the main install, `run_layer_install_scripts` runs
`~/.config/bash/<layer>/install.sh` for each non-global layer that has one.
