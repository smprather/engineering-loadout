# Engineering Loadout

A self-contained, offline-first toolkit for **engineering work environments**.

- Old Linux distros
- Limited or no internet access
- No `sudo` / no root
- Built from 30+ years of engineering workflow experience
- All built on AlmaLinux 8.10 (RHEL 8 clone), glibc 2.28
  - Compatible with RHEL 9.x and beyond

Drop the release tarball onto a locked-down workstation, run two commands,
and you have modern Linux tooling and sane configurations under your `$HOME`
-- no installer, no admin, no internet.

---

## Installation

### Linux

Download the `.tar.gz` release archive from the
[latest release](https://github.com/smprather/engineering-loadout/releases/latest),
then extract and run -- nothing is built or compiled, the archive ships every
binary, library, font, and config file ready to install:

```bash
tar xzf engineering-loadout-v*.tar.gz
cd engineering-loadout-v*/
./tools/fetch-stash --allow-unverified-sums  # Neovim plugins -- see below
./loadout install @shared-all              # bundled tools, fonts, runtimes
./loadout install @envs-all                # per-user shell/editor configs
```

The first install puts the shared tree -- command-line tools, editors,
runtimes, and data -- under `$XDG_DATA_HOME/loadout`
(`~/.local/share/loadout`); the second writes the per-user shell and editor
configuration under `$HOME/.config`. Reload your shell with `exec bash` when
the second finishes. See [Installation](docs/INSTALLATION.md) for the layout,
`PATH` rules, and how to move an existing install.

### Where things go

A default install keeps two trees separate. The shared payload (binaries,
libraries, runtimes, data) lands under the install root --
`$XDG_DATA_HOME/loadout`, i.e. `~/.local/share/loadout` -- while per-user
configuration, caches, and Neovim state always stay under the real `$HOME`
(`~/.config`, `~/.cache`, `~/.local/share/nvim`). Configuration never moves
into the install root, even for a split or `--dest-dir` deployment.

The root is chosen in this order: an explicit `--dest-dir DIR` on the command
line, then `dest_dir` in `~/.config/engineering-loadout/config.toml`, then the
XDG default. Setting `dest_dir = "~"` restores the legacy `$HOME/.local`
layout. A root that is not `$HOME` is used verbatim as a prefix (`<root>/bin`,
`<root>/share`); only a `$HOME` root keeps the dotted `.local` level.

On `PATH`, the shared `bin` is **appended** so the distribution's own copies
keep priority, and `<prefix>/prefer` is **prepended**: the installer writes a
small exec shim there for each explicitly preferred tool. `env-tmux` prefers
the bundled `tmux`; add `prefer = ["firefox"]` or `prefer_off = ["tmux"]` to
`config.toml` to change that, and list packages you never want in `exclude`. See
[Installation](docs/INSTALLATION.md#migrating-an-existing-install) if you are
moving from an older `~/.local` install.

### The Neovim plugin stash is a second download

The plugin stash is a **separate release asset**, not part of the tarball --
it is ~328 MB of bz2'd git packfiles, so committing it would grow every clone
permanently. `./tools/fetch-stash` downloads and verifies it against the release.
Full verification needs a git clone that holds the signed release tag; an
extracted release tarball has no `.git`, hence `--allow-unverified-sums` in the
commands above (trusts GitHub-over-HTTPS only). From a clone, drop the flag.

If this machine cannot reach GitHub, download `nvim-plugin-stash.tar.bz2` and
`sha256sums.txt` from the release on any machine that has GitHub access, copy
both over, and pair them by hand:

```bash
./tools/fetch-stash --from-file /path/to/nvim-plugin-stash.tar.bz2 \
              --sums     /path/to/sha256sums.txt \
              --tag      <release tag>
```

`--sums` and `--tag` are required: the release's signed tag carries the sha256
of its `sha256sums.txt`, and `fetch-stash` checks the sums file against it
(`git verify-tag`, so this needs a clone holding the tag and the release
signer in `gpg.ssh.allowedSignersFile`). Releases before 2026-10-27 do not bind
their sums file; for those, or from a tarball with no `.git`, add
`--allow-unverified-sums`, which trusts GitHub-over-HTTPS only. A stash that
fails its hash is refused and never installed. Do **not** copy
the asset into place manually -- `.content-manifest` is a strict allowlist, so
a hand-placed stash is refused, not silently trusted.

Skipping it is safe only for a core/editor-only Neovim: Neovim still installs,
but the installer cannot run the offline headless Lazy sync that makes the first
interactive launch warning-free. For a normal `env-nvim` install, fetch and
install the stash so Lazy.nvim and the active plugins are cloned from local
mirrors before the user ever starts Neovim.

Re-run the same command against a newer release tarball to update.
Unchanged files are skipped, so re-runs are quick.

> **Deploying to a compute farm or an air-gapped site?** The steps above are the
> single-machine case. For a shared read-only tree, per-user config, the Neovim
> plugin stash, and getting everything across a network whose policy changes ---
> see the [Deployment Runbook](docs/DEPLOYMENT-RUNBOOK.md). Full install details
> are in [Installation](docs/INSTALLATION.md).

### Picking what to install

Name packages or groups the same way `dnf` or `apt` works:

```bash
./loadout install @shared-all                             # all bundled tools (shared tree)
./loadout install @envs-all                               # all per-user config bundles
./loadout install octave                                  # one package
./loadout install @gui-suite                              # a group
./loadout install @shared-all --skip @fonts-all           # all tools minus fonts
./loadout install @shared-all --skip 'font-*'             # same, by glob
./loadout list                                            # browse packages
./loadout list vim helix                                  # name matches either filter
./loadout list --tag editor                               # filter by tag
./loadout search vim                                      # substring search (shows @groups)
./loadout info gvim                                       # details for one package
./loadout install octave --dry-run                        # preview only
./loadout reinstall octave                                # redo every step, even if current
```

`--skip` applies to that one run; to record a permanent exclusion, put
`exclude = ["watchglass", "time-plot"]` in `config.toml` (or set
`LOADOUT_CFG_EXCLUDE`) instead of repeating the flag.

`install` over an up-to-date tree is fast: each step that placed files left an
install stamp (`<prefix>/.loadout-stamps/`), and a step whose source bytes are
unchanged and whose files are untouched (same size, mtime, inode and mode) is
skipped. A no-op `install @shared` takes about 14 s instead of 3.5 minutes. An
edited, deleted, chmod'ed or replaced file, a new payload or a new installer
version redoes the step. `reinstall` ignores the stamps.

---

## What's Inside

| Component | Description |
|-----------|-------------|
| **[Bash](https://www.gnu.org/software/bash/)** | Layered shell config, 100+ aliases, fzf / zoxide / eza / bat integration |
| **[Neovim](https://neovim.io)** | LSP, 326 offline Tree-sitter parsers, curated plugin set |
| **[Vim](https://www.vim.org)** | Vim 9.2 with NERDTree, SimpylFold, and vim-liberty bundled |
| **[Tmux](https://github.com/tmux/tmux)** | Sessions that survive reboot (tmux-persist), `Ctrl-\` prefix |
| **[Helix](https://helix-editor.com)** | Editor config (`hx` binary not bundled) |
| **[Starship](https://starship.rs)** | Cross-shell prompt, one shared config for bash, zsh and tcsh |
| **[Alacritty](https://alacritty.org)** | Terminal emulator config (TOML), for a host Alacritty or the bundled `alacritty-2d` |
| **[WezTerm](https://wezfurlong.org/wezterm/)** | Terminal emulator config |
| **[EditorConfig](https://editorconfig.org)** | Consistent formatting across all editors |
| **Command-line tools** | 100+ modern CLI utilities, ready offline -- see table below |
| **Nerd Fonts** | 11 font families |

---

## Design Goals

**Offline-first.** Plugins, parsers, fonts, and binaries are bundled. Nothing
is fetched at install time. Ship it to an air-gapped workstation and it just
works.

**No root.** Everything lands in a user-owned tree -- by default
`~/.local/share/loadout` for the shared payload plus `$HOME/.config` for
configuration, or a `--dest-dir` prefix. No package manager, no `sudo`, no IT
ticket.

Shared-tree installs stay relocatable: bundled runtime/data assets live under
the install root (`<prefix>/share`, or the staged prefix) and shell init
exports the paths needed for discovery, including `TERMINFO_DIRS` for bundled
`st` terminfo.

**Linux.** What ships today is one payload: x86_64 binaries built on EL8, for
hosts with glibc 2.28 or newer (RHEL 8 / 9 and rebuilds, and newer
distributions). RHEL 7 (older glibc), ARM and PowerPC have no payload. Windows
and macOS are not supported (retired 2026-08-31).

**Layered configuration.** Shell settings flow from lowest to highest precedence:

```
Global -> Corp -> Site -> Team -> Project -> User
```

Each layer overrides the previous without touching the upstream files.
Personal tweaks, team conventions, and corporate defaults all coexist
without forking anything. Pull a loadout update and your overrides still
work. Neovim and tmux use the smaller `Global -> User` chain: loadout updates
the global defaults while personal configuration remains untouched.

**Opinionated but escapable.** Sensible defaults out of the box. Every
preference is a `LOADOUT_CFG_*` variable you can override in your user layer:

```bash
# envs/bash/user/config.sh
export LOADOUT_CFG_PREFERRED_VI=vim        # use vim instead of nvim
export LOADOUT_CFG_ENABLE_STARSHIP=0       # use the built-in prompt
export LOADOUT_CFG_ENABLE_WEZTERM_SHELL_INTEGRATION=0   # disable wezterm OSC integration
```

When Environment Modules is enabled, shell startup restores Loadout's shared
bin directory if clearing stale modules removes it. System tools retain
priority unless a tool is configured to prefer the bundled copy.

---

## Smoke Testing

The whole suite has one entry point:

```bash
tests/run-all               # Tier 1 fast checks + Tier 2 integration installs
tests/run-all --fast        # Tier 1 only
tests/run-all --container   # adds the Tier 3 clean-container smoke (Docker)
```

Stock AlmaLinux 8 is the verification baseline for install behavior -- a
developer machine accumulates packages that mask missing-dependency bugs.

For maximum Linux binary coverage, run the AlmaLinux 8.10 container smoke. It
uses a clean base image, copies this checkout inside the container, installs
`@shared` into a temp `--dest-dir`, and probes every installed executable with
only the staged `<dest>/bin` plus a basic system PATH. The container does not
install Python for the harness; it uses `./loadout` to bootstrap the bundled
Python 3.15 first. The smoke reports deliberate host contracts as skips: `cloc`
needs host Perl, `meld` needs EL8 `/usr/bin/python3.6`, and OpenGL GUI apps need
host GLVND dispatchers such as `libGL.so.1`.

KLayout ships one EL8-compatible build for all supported Linux distributions.
Its launchers prefer host Fontconfig and avoid exporting bundled Mesa paths when
host GL is available. With `DISPLAY` present, Qt defaults to `xcb` (X11/XWayland);
an explicitly set `QT_QPA_PLATFORM` always wins. Native Wayland visibility is not
verified. The shared `LOADOUT_GUI_HOST_GL` and `LOADOUT_GUI_HOST_FONTCONFIG`
overrides also apply to KLayout; no system configuration changes are needed.

The GUI launchers keep Loadout's host-Fontconfig `LD_PRELOAD` out of child
processes: `tmux`, shells, batch jobs and tools started inside a terminal
inherit your environment. The bundled GTK3 launchers also keep their X11
and GIO module settings local to the application. A shell opened in MATE
Terminal inherits your own GSettings backend, even though the terminal uses
its keyfile backend.

```bash
tests/prebuilt-binaries-almalinux8          # binary probe only
tests/prebuilt-binaries-almalinux8 --full   # + doctor, resolvers, unit tests,
                                            #   and both integration installs
```

For the shared-tree deployment model, run the split install smoke. It installs
`@shared` into a temp non-home tree, installs `@envs` into a separate temp
`HOME` with `LOADOUT_CFG_SHARED_PREFIX=<shared>`, then checks Bash startup,
shared `PATH`, terminfo, WezTerm completions, and core tool startup. `@envs`
installs the Bash, tcsh, Starship and Xfce Terminal configuration (the last
also merges a padding block into `~/.config/gtk-3.0/gtk.css`); install other config bundles
explicitly or use `@envs-all` when every shell and editor config is
intentional. Env installs copy config files into `~/.config`; old symlinked
config subdirectories that point back into the repo are replaced with real
directories so installs cannot mutate the checkout.

```bash
tests/install-split-shared-envs
```

---

## Bundled Packages

Each row is a package you can install by name with
`./loadout install <name>`. Groups (`@shared-all`, `@envs-all`, `@gui-suite`,
`@core-cli`, ...) bundle related packages so you can install many at once. The
older curated mega-group is retired; a resolver error points at `@shared-all`
plus `@envs-all` if you type it.
Run `./loadout list` to see every package and every group, or
`./loadout list --groups` to see just the groups.
Add one or more positional filters to match package or group names
case-insensitively; any matching filter includes a row. Descriptions are not
searched, for example: `./loadout list vim helix` or
`./loadout list --groups editor cli`.

The optional `openssh` package provides modern `ssh-keygen` for SSH commit/tag
signing on EL8 and an explicit `ssh10` client. It does not install bare
`ssh`/`scp`/`sftp`, so normal SSH stays the host-integrated system client.
FIDO security keys (`-t ed25519-sk`) and PKCS#11 tokens are not supported by
the bundled binaries (their libexec helpers are not shipped) -- use the system
OpenSSH for those.

| Package | Kind | Version | Description |
|---------|------|---------|-------------|
| amux | bin | 0.0.21 | TUI for orchestrating parallel coding agents via git worktrees + tmux |
| bash | bin | 5.3.20 | Portable GNU Bash ahead of EL8 system version |
| bash-docs | runtime | 5.3.9 | GNU Bash man page (bash.1) and info pages; extracted from bash 5.3 source |
| bat | bin | 0.27.0 | cat clone with syntax highlighting and line numbers |
| biome | bin | 2.6.10 | Fast Rust JSON/JS/TS/CSS formatter, linter, and LSP (static-pie musl build, no glibc dep) |
| broot | bin | 1.62.0 | Interactive tree navigator with fuzzy search |
| gtkwave | bin | 3.3.116 | GTKWave — VCD/FST/LXT2/VZT waveform viewer (GTK3) plus the headless format-converter suite (fst2vcd, vcd2fst, vcd2vzt, ...); Tcl scripting not compiled in |
| ipython | python-tool | 9.19.1 | Enhanced interactive Python REPL (tab completion, magics, history, introspection) |
| klayout | bin | 0.30.14 | KLayout — GDSII/OASIS/DXF/CIF/LEF-DEF mask layout viewer and editor with scriptable DRC/LVS (Qt5); embeds the loadout Ruby 3.3 and portable Python 3.15 |
| verilator | bin | 5.054 | Verilator — Verilog/SystemVerilog to C++ simulator (lint, coverage, cycle-accurate regression models); needs host perl and the user’s own g++ |
| yazi | bin | 26.9.1 | Blazing-fast terminal file manager (static-pie musl build, no glibc dep); ships the `ya` CLI companion |
| btm | bin | 0.15.0 | Cross-platform system resource monitor (TUI) |
| btop | bin | 1.4.8 | Resource monitor with graphs and mouse support, plus the bundled theme set and btop-theme-tour |
| liberty-filter | bin | 1.0.1 | liberty-filter — strip unneeded data from Liberty (.lib) timing files; Rust CLI, system-libs only |
| open-eda-file-tools | python-tool | v2026.11.20-36-g285a41e | open-eda-file-tools — home for open EDA data-file tooling; ships liberty-tools (Rust-backed Liberty parser/query library) with liberty-format and liberty-view CLIs |
| librelane | python-tool | 3.0.16 | **Out of service** (cannot be installed: `klayout` and `zstandard` publish no Python 3.15 wheel). librelane — LibreLane ASIC implementation-flow infrastructure, Python layer only (Classic/Chip flows; EDA tools and PDKs NOT bundled). Ships `librelane` + `librelane.config/env_info/help/state/steps` (or `python -m librelane`); klayout 0.30.12 Python API bundled as an offline wheel. Member of @eda |
| vcd-toggle-profiler | runtime | 891a391 | VCD toggle profiler — C++17 VCD signal toggle analysis with offline self-contained HTML reports |
| pdftotext | bin | 26.04.0 | pdftotext (poppler-utils) — extract plain text from PDF files; static libpoppler, bundles liblcms2+libopenjp2 and poppler-data (CJK CMaps) with a relocatable wrapper |
| p7zip | bin | 16.02 | p7zip — Unix port of 7-Zip; 7za standalone binary (LZMA2, zip, gzip, bzip2, tar, cab, etc.) |
| bzip2 | bin | 1.0.8 | Block-sorting file compressor |
| choose | bin | 1.3.7 | awk/cut alternative for column field selection |
| clang | bin | 23.0git | LLVM/Clang 23 compiler toolchain (clang, lld, clangd, clang-format, clang-tidy, llvm-ar/nm/objcopy/objdump/symbolizer/cov/profdata/link) |
| clang-headers | runtime | 23.0git | clang builtin headers + compiler-rt (`lib/clang/23/{include,lib}`) — a C compiler without them cannot compile a file that includes `<stddef.h>`; installed automatically with `clang` |
| cloc | bin | 2.12 | Count Lines of Code by language (blank/comment/code). Self-contained Perl script; requires host perl |
| scc | bin | 4.1.0 | Sloc, Cloc and Code — fast code counter with complexity estimates (GitHub's counter). Go static binary, no deps |
| tokei | bin | 15.0.0 | Fast code counter by language. Rust; EL8 source build (v14 ships no prebuilt), links system libs only, glibc 2.28 |
| dasel | bin | 3.12.0 | Query and modify YAML/JSON/TOML/XML/CSV data |
| delta | bin | 0.23.0 | Git diff pager with syntax highlighting |
| duf | bin | 0.9.1 | df replacement with colored usage table |
| dust | bin | 1.2.8 | du replacement with visual bar chart |
| expect | bin | 5.45.4 | Tcl-based tool for automating interactive CLI programs |
| eza | bin | 0.23.5 | ls replacement with icons, colors, git status |
| fd | bin | 10.5.2 | Fast and user-friendly find alternative |
| fio | bin | 3.43 | Flexible I/O tester — storage and filesystem performance benchmark |
| fzf | bin | 0.75.0 | General-purpose command-line fuzzy finder |
| gnuplot | bin | 6.0.6 | Command-line graphing and plotting utility |
| glow | bin | 3.1.0 | Terminal markdown renderer/pager with styles |
| gocheat | bin | 0.1.1 | Interactive terminal cheatsheet browser (EL8 source build, CGO_ENABLED=0 static) |
| keyb | bin | 0.8.0 | Customizable TUI cheatsheet for keybindings/aliases; fuzzy filter, fzf/rofi export |
| gping | bin | 1.21.0 | Ping with live graph visualization |
| htop | bin | 3.5.3 | Interactive process viewer and manager |
| hyperfine | bin | 2.0.0 | Command-line benchmarking tool |
| ncdu | bin | 2.9.2 | NCurses disk usage — interactive disk space analyzer (Zig v2) |
| nethogs | bin | 0.9.0 | Per-process network bandwidth monitor (a `top` for network traffic). Ships its own libpcap.so.1 — built from source with rdma/bluetooth/dbus disabled so it needs nothing but libc (the EL8 rpm hard-links libibverbs). Needs root or cap_net_admin/cap_net_raw/cap_dac_read_search/cap_sys_ptrace to capture. |
| openssh | bin | 10.4p1 | OpenSSH 10.4p1 signer tools plus explicit ssh10 client (ssh10/ssh10.bin/ssh-keygen/ssh-add/ssh-agent/ssh-keyscan), EL8 source build linking system libcrypto/zlib; provides `ssh-keygen -Y sign` for git commit/tag signing that stock EL8 8.0p1 lacks. Optional — opt in with `./loadout install openssh`; does not install bare ssh/scp/sftp, so normal ssh stays host-integrated. |
| jq | bin | 1.8.2 | Lightweight JSON processor and formatter |
| just | bin | 1.59.0 | Command runner, ergonomic Makefile alternative |
| lazygit | bin | 0.67.0 | TUI git client for staging, committing, rebasing |
| less | bin | 710 | less pager — the standard terminal file viewer; EL8 ships less 530 from 2017, so this bundles the current upstream release (POSIX regex backend, no gui_libs coupling) |
| linelight | bin | 2026.10.32 | Output colorizer: filter, command runner and shell adapters with embedded profiles; replaces GRC |
| llvm-bolt | bin | 23.0git | LLVM BOLT binary optimizer + perf2bolt profile converter + merge-fdata |
| micro | bin | 2.0.15 | Beginner-friendly terminal text editor |
| miller | bin | 6.24.0 | CSV/TSV/JSON/NDJSON data processor (mlr) |
| mermaid-ascii | bin | 1.6.1 | Terminal mermaid-to-ASCII renderer — flowcharts as text diagrams |
| ninja | bin | 1.13.2 | Fast build system used by CMake and LLVM |
| numr | bin | 0.9.3 | Text calculator for natural-language expressions with a vim-style TUI (units, currency, variables) |
| fresh | bin | 0.5.11 | Fresh text editor (Rust, tree-sitter, TypeScript/JavaScript config) |
| nvim | bin | 0.13.0 | Hyperextensible Vim-based text editor |
| patchelf | bin | 0.12 | Modify ELF RPATH and interpreter in-place |
| pigz | bin | 2.8 | Parallel implementation of gzip |
| procs | bin | 0.14.12 | ps replacement with colors and process tree |
| prettier | bin | 3.8.1 | Opinionated JavaScript/TypeScript/JSON/YAML/CSS formatter — upstream npm package on loadout's bundled Node.js (no npm install); drives conform.nvim for the `javascript` filetype in envs/nvim |
| pv | bin | 1.6.6 | Monitor and show progress of data through a pipe |
| rg | bin | 16.0.0 | Extremely fast grep alternative (ripgrep) |
| restic | bin | 0.19.1 | Fast, secure, user-space backup to a local repo -- content-defined deduplication, zstd compression, incremental snapshots, authenticated encryption. Single static binary, no root. |
| rsync | bin | 3.5.2 | Efficient file sync with delta-transfer algorithm |
| ruby | bin | 3.3.10 | Ruby 3.3 interpreter from the AlmaLinux 8 ruby:3.3 module stream — stdlib, default gems and rubygems, relocated via a RUBYLIB-deriving launcher |
| ruff | bin | 0.17.7 | Extremely fast Python linter and formatter |
| sd | bin | 1.1.0 | sed alternative with simpler regex syntax |
| shfmt | bin | 3.15.0 | Shell script formatter and parser |
| shellcheck | bin | 0.12.0 | Static analysis linter for shell scripts |
| sqlite | bin | 3.55.0 | SQLite database CLI and library — EL8 ships 3.26 from 2018; current upstream with readline line-editing and FTS4/5 + RTREE + session extensions |
| starship | bin | 1.28.0 | Cross-shell customizable minimal prompt |
| strace | bin | 7.3 | System call tracer — EL8 ships 5.18 (2022) with stale syscall tables; current upstream (built without libunwind/libselinux: EPEL-only / absent on newer distros, both unused by strace-ui) |
| strace-ui | bin | b48e51a | Interactive TUI for strace output (Jane Street OxCaml/Bonsai_term) — syscall browser with FD provenance tracking. Opt-in: install with ./loadout install strace-ui |
| stylua | bin | 2.6.0 | Opinionated Lua code formatter |
| tkdiff | bin | 6.0 | Tcl/Tk visual diff and merge tool |
| valgrind | bin | 3.28.0 | Valgrind memory debugging + profiling (memcheck, cachegrind, callgrind, helgrind, massif) — EL8 ships 3.22 from 2022; current upstream with AVX-512 support and six releases of fixes |
| tmux | bin | 3.8 | Terminal multiplexer with session management |
| tree-sitter | bin | 0.27.2 | Incremental parser generator and query tool |
| ty | bin | 1.3.0 | Fast Python type checker (Astral) |
| gnu-coreutils | bin | 9.7 | GNU coreutils — individual binaries (ls, cp, mv, etc.) built from source on EL8 |
| uv | bin | 0.13.14 | Extremely fast Python package and project manager |
| vim | bin | 9.2.1509 | Vi IMproved text editor |
| gvim | bin | 9.2.1509 | GTK3 GUI Vim with clipboard and font rendering |
| surfer | bin | 0.7.0 | Surfer — waveform viewer (VCD/FST/GHW) for digital hardware debugging; egui/OpenGL GUI. Opt-in: install with ./loadout install surfer |
| mesa3d_libs | runtime | 23.1.4 | Mesa 3D userspace runtime — Mesa EGL vendor library, GBM, libglapi, DRI drivers, and LLVM runtime (no GLVND dispatcher libs) |
| gui_libs | lib-bundle |  | Qt5/GTK3/X11/Wayland shared library bundle (for headless compute farm GUI forwarding) |
| xsel | bin | 1.2.1 | X11 clipboard command-line access tool |
| xclip | bin | 0.13 | X11 clipboard command-line access tool — pipe stdin to a selection, stdout from it; member of @gui-suite (NEEDs the gui_libs Xmu/X11 stack) |
| xterm | bin | 414 | X11 terminal emulator with Unicode and color |
| urxvt | bin | 9.31 | rxvt-unicode — X11 terminal with Unicode, Xft, and daemon mode (perl extensions disabled) |
| st | bin | 0.9.3 | suckless st — minimal X11 terminal with undercurl patch (UNDERCURL_CURLY) |
| xephyr | bin | 1.20.11-28.el8_10.3 | Xephyr — nested X server: run another window manager or desktop session in a window inside the session you already have (no root, no display-manager change, no listening port) |
| yank | bin | 1.4.0 | Select terminal output and copy to clipboard |
| yq | bin | 4.54.3 | YAML/JSON/XML/CSV processor (jq for YAML) |
| yamlfmt | bin | 0.21.0 | YAML formatter and fixer (google/yamlfmt) — static Go binary, no glibc dep; drives conform.nvim for the `yaml` filetype in envs/nvim |
| zellij | bin | 0.46.1 | Terminal workspace multiplexer (no-web build; WASM plugins disabled) |
| zoxide | bin | 0.11.0 | Smarter cd with frecency ranking (z/zi) |
| octave | bin | 11.3.0 | GNU scientific computing language (MATLAB-compatible) |
| ngspice | bin | 46 | ngspice — open-source mixed-level SPICE circuit simulator (XSPICE + CIDER enabled, no-X11 headless build); relocatable wrapper loads spinit + codemodels from the install prefix |
| spice-subckt-rc-reduce | bin | 0.1.2 | Reduce parasitic RC networks in SPICE .subckt models with TICER, merge, and lump modes |
| spice-netlist-ls | bin | 2026.8.0 | spice-netlist-ls — `gofmt` for SPICE netlists: formatter, linter, and LSP server for the classic SPICE circuit-simulation netlist format (HSPICE, NGSPICE, Spectre-SPICE, LTspice dialects). Ships `spicefmt` (CLI) + `spice-netlist-ls` (LSP); .scs files get per-section dialect routing. Member of @eda |
| xschem | bin | 3.4.7 | xschem — schematic capture and SPICE/VHDL/Verilog netlister for VLSI and analog design; the front end for the ngspice simulator and the .lib models already here. Ships its own private Tcl/Tk 8.6, so it needs no host Tcl. Member of @eda |
| magic | bin | 8.3.713 | Magic VLSI layout editor — interactive layout, DRC, extraction and SPICE netlisting, linked against the loadout Tcl/Tk 9.0; the launcher derives CAD_ROOT and TK_LIBRARY from its own prefix. Member of @eda |
| visidata | python-tool | 3.5 | TUI spreadsheet for CSV/TSV/JSON data |
| meld | bin | 3.20.4 | GTK3 visual diff and merge tool (shanghai bundle — system py3.6 + bundled PyGObject/GtkSource) |
| mate-terminal | bin | 1.26.1 | MATE Terminal — GTK3 tabbed VTE terminal (shanghai bundle from EL8 EPEL; GSettings keyfile backend, no dconf-service needed) |
| alacritty-2d | bin | 2026.12.2 | Alacritty fork that draws on the CPU for X11 without a GPU (NoMachine, VNC). Opt-in: install with ./loadout install alacritty-2d |
| xfce4-terminal | bin | 1.0.4 | Xfce Terminal — GTK3 tabbed VTE terminal (shanghai bundle from EL8 EPEL; starts and runs without a session bus or xfconfd, preference persistence needs the host's xfconf) |
| firefox | bin | 140.14.0 | Mozilla Firefox ESR (shanghai bundle from EL8 BaseOS; thin POSIX-sh launcher exec's bundled firefox-bin). Ships a decode-only FFmpeg, so H.264/AAC sites (Facebook Reels, AVC YouTube) play on hosts with no system FFmpeg |
| zsh | bin | 5.9 | Z shell — powerful interactive shell with advanced tab completion; dynamically-loaded modules (regex, pcre, mathfunc, stat, mapfile, parameter, complist, zprof, zpty, socket, tcp, zftp, system, cap, clone, datetime, langinfo, terminfo, zutil, files, watch, attr, nearcolor, zselect) shipped via runtime archive |
| fish | bin | 4.9.3 | Fish shell — friendly interactive shell with autosuggestions and syntax highlighting |
| tcl | bin | 9.0.3 | Tcl scripting language — tclsh interpreter and runtime library |
| tclint | python-tool | 0.9.0 | tclint — modern dev tools for Tcl: `tclint` linter, `tclfmt` formatter, and `tclsp` language server (LSP for nvim/helix). Pure-Python wheel; zero-ver project (0ver.org). Covers .tcl and EDA constraint dialects (.sdc/.xdc/.upf). Drives envs/nvim/lsp/tclsp.lua and envs/helix/languages.toml |
| mdformat | python-tool | 1.0.0 | mdformat — opinionated CommonMark Markdown formatter (pure-Python). Drives conform.nvim for the `markdown` filetype in envs/nvim; `--wrap keep` is passed so hand-wrapped prose is never reflowed and code blocks are left untouched. |
| tk | bin | 9.0.3 | Tk GUI toolkit — wish interpreter and embedded Tk runtime |
| nodejs | bin | 26.15.0 | Node.js LTS JavaScript runtime with npm/npx (for LSP servers, JS tooling) |
| jupyterlab | python-tool | 4.6.7 | Web-based interactive development environment for notebooks, code, and data |
| time-plot | python-tool | v2026.9.15 | Plot arbitrary data vs. zero-based time with plugins for custom data file parsers |
| text-serdes | python-tool | 70455c2 | text-serdes — short-lived encrypted text transport for copy/paste workflows (enc/dec) |
| cicwave | python-tool | 0.7.4 | cicwave — PyQtGraph waveform viewer (ngspice/Xyce/VCD/CSV). loadout PyQt6 fork of the upstream PySide6 app (PySide6 has no EL8 glibc-2.28 + Python 3.15 wheel). Opt-in: ./loadout install cicwave |
| parity-plot | python-tool | v0.7.0 | **Out of service** (cannot be installed: `orjson` and `frozenlist` publish no Python 3.15 wheel). 45-degree Plotly parity plots with an offline NiceGUI designer; generated HTML embeds Plotly for air-gapped viewing |
| pygwalker | python-tool | 0.5.0.1 | **Out of service** (cannot be installed: it pins `duckdb<2`, which has no Python 3.15 wheel). Turn pandas DataFrames into an interactive Tableau-style data explorer (Jupyter or `pygwalker serve`) |
| portable-python | python-base | 3.15.0 | BOLT-optimized portable CPython build with bundled install.sh |
| python-loaded | python-suite | 2026.12.10 | Curated EL8 Python 3.15 import environment (50 tops, hashed private wheelhouse, own bin; not on PATH, explicit install only) |
| python-3.12 | python-base | 3.12.16 | CPython 3.12 (python-build-standalone) for version-pinned scripts; `module load python/3.12` |
| python-3.13 | python-base | 3.13.18 | CPython 3.13 (python-build-standalone) for version-pinned scripts; `module load python/3.13` |
| gobject-typelibs | typelib |  | GObject introspection typelibs (GLib/Gtk3/GtkSource3/Pango/Atk/cairo) |
| treesitter-parsers | data |  | Pre-built tree-sitter parsers (.so), queries, parser-info, registry, and build-info for 300+ languages |
| git-nvim | runtime | 2.43.7 | PRIVATE git for nvim/lazy only -- installed to lib/loadout-git/, never on the user's PATH (a loadout git would shadow the corp git and break its subcommands/credential helpers, cf. openssh/ssh10). Optional: @shared-all or by name. nvim uses it only when the system has no git. |
| nvim-plugin-stash | data |  | Offline git stash for nvim plugins -- 78 bare mirrors covering the active set plus catalog, read-only, shared. lazy clones from it into the user's lazy/ and :Lazy update/sync fetches from it, so plugin updates work with no network. The installer runs headless `Lazy! sync` from this stash whenever a loadout nvim binary and env-nvim config are both present. Needs git (system, or the optional git-nvim package). |
| models | bin | 0.14.1 | TUI/CLI to browse AI models + benchmarks from models.dev (needs network for live data) |
| modules | runtime | 5.6.1 | Environment Modules — module load/unload for shell environment management (HPC-style) |
| rust | runtime | 1.96.0 | Rust toolchain — rustc + cargo + std libraries (offline source build target) |
| espresso | bin | 1.1.1 | Berkeley espresso two-level logic minimizer -- reduce a boolean function (PLA truth table) to a minimal sum-of-products |
| rust-analyzer | bin | 410 | Rust language server (LSP) — diagnostics, go-to-def, completions |
| gopls | bin | 0.24.0 | Go language server (LSP) — diagnostics, go-to-def, completions |
| yosys | bin | 0.71 | Yosys — open-source RTL synthesis (Verilog/SystemVerilog → netlist; write_json/write_verilog/write_blif, ABC mapping bundled as yosys-abc). Complements the bundled simulators: iverilog simulates, verilator lints and generates C++ models, yosys synthesises |
| sby | bin | b1a1e98 | SymbiYosys — front-end for Yosys-based formal hardware verification (bmc/prove/cover via yosys-smtbmc + Z3). Pure Python; commit-pinned (upstream has no releases). Member of @eda |
| z3 | bin | 5.1.0.0 | Z3 — SMT solver from Microsoft Research, bundled as sby's prove/bmc engine (also usable standalone). From the official manylinux wheel; runs on stock EL8. Member of @eda |
| bitwuzla | bin | 0.11.1 | Bitwuzla — SMT solver for bit-vectors, floating-point arithmetic, arrays and uninterpreted functions (SMT2/BTOR2 input, model generation, unsat cores). EL8 source build (static GMP 6.3 + MPFR 4.2.2); sby accepts it as an `smtbmc bitwuzla` engine. Member of @eda |
| netlistsvg | bin | 1.0.2 | netlistsvg — Yosys-netlist-to-SVG schematic renderer (`netlistsvg` + `netlistsvg-dumplayout`); upstream npm package plus vendored production deps on loadout's bundled Node.js, fully offline. Member of @eda |
| iverilog | bin | 13.0 | Icarus Verilog — Verilog/SystemVerilog event simulator (`iverilog` compiler driver, `vvp` runtime, `iverilog-vpi` VPI module builder). Compiles to a .vvp file that runs directly; writes VCD for gtkwave/surfer. Unlike verilator this simulates rather than generating a C++ model, so it needs no host g++ to run a design |
| openroad | bin | 26Q3 | OpenROAD — RTL-to-GDS place & route: floorplanning, placement, clock-tree synthesis, global/detailed routing and parasitic extraction, driven from Tcl or Python. Ships `sta` (standalone OpenSTA timing) alongside. Completes the open flow already here: yosys synthesises → openroad places & routes → klayout views the layout |
| openvaf | bin | 23.5.0 | OpenVAF — Verilog-A compiler: compiles Verilog-A compact model files to OSDI shared objects for circuit simulators (ngspice, Melange). GPL-3.0, Rust + statically-linked LLVM (no runtime LLVM dep). Member of @eda |
| lua-language-server | bin | 3.19.2 | Lua language server (LSP) — useful for nvim config and Lua tooling |
| markdown-oxide | bin | 0.25.12 | PKM markdown language server — wikilinks, backlinks, daily notes and unresolved-link creation over a plain directory of markdown. Obsidian-vault compatible (reads a .obsidian root), so it indexes a vault a user maintains with Obsidian installed separately; Obsidian itself is not redistributable and is not bundled. Drives envs/nvim/lsp/markdown_oxide.lua. |
| pyright | bin | 1.1.411 | Python language server (LSP) — type-checking, go-to-def, completions; upstream npm package on loadout's bundled Node.js (no PyPI wrapper, no runtime downloads) |
| typescript-language-server | bin | 6.1.0 | TypeScript/JavaScript language server (LSP) — upstream npm package plus bundled TypeScript 6.x on loadout's bundled Node.js; drives envs/nvim/lsp/ts_ls.lua with no npm install or runtime downloads |
| taplo | bin | 0.10.0 | TOML toolkit — linter, formatter and language server in one binary. Ships an offline JSON Schema catalog (49 SchemaStore schemas: Cargo.toml, pyproject.toml, ruff, uv, rustfmt, starship …) so `taplo lint` validates keys on an air-gapped node instead of silently degrading to grammar-only. Drives envs/nvim/lsp/taplo.lua and envs/helix/languages.toml |
| tmux-path-store | python-tool | 2026.11.1 | Tmux window-name-keyed directory/file path store — shell aliases for per-window path bookmarks |
| watchglass | python-tool | 2026.11.17 | Poll conditions and run actions from login onward — watches, observers, verified relay recipes, JSONL logs and a live TUI |

Portable Python's standard-library `sqlite3` uses its own bundled SQLite,
separate from the `sqlite3` CLI, with FTS5 built into that private library.
To apply the fix on another machine, obtain the updated
checkout/archive, run `./loadout reinstall portable-python -y`, and restart
Python processes, including notebook kernels; already-running processes retain
the old mapped library. Verify with:

```bash
<prefix>/bin/python3.15 -c 'import sqlite3; c = sqlite3.connect(":memory:"); c.execute("CREATE VIRTUAL TABLE probe USING fts5(body)"); print("FTS5 OK")'
```

(`<prefix>` is the install root: `~/.local/share/loadout` by default, or
`~/.local` in legacy `dest_dir = "~"` mode.)

### Parity plots (out of service)

`parity-plot` is currently disabled: `orjson` and `frozenlist`, which it needs,
publish no wheel for the bundled Python 3.15, so `./loadout install parity-plot`
is refused (`./loadout info parity-plot` prints the reason). When it is back in
service it installs the CLI and its local designer, with no Python packages
fetched at install time. `parity-plot plot measurements.csv
--no-open-browser --output parity.html` creates a self-contained HTML report:
the Plotly runtime is embedded so it renders on an air-gapped machine. PNG, SVG,
and PDF export still need a compatible Chrome/Chromium already on the host for
Kaleido; loadout deliberately does not download or bundle a browser.

If your machine doesn't already have GTK3 / Qt5 / X11 / Wayland libraries
installed (common on remote compute nodes), install `gui_libs` alongside
any GUI application:

```bash
./loadout install gvim gui_libs
# Or use the group, which pulls gui_libs for you:
./loadout install @gui-suite
```

GPU-accelerated apps such as `surfer` also pull `mesa3d_libs`, which installs
Mesa's EGL vendor library, GBM, DRI drivers, and LLVM runtime without bundling
host display-driver dispatchers like `libGL.so.1`. WezTerm itself is no longer
bundled: only the `env-wezterm` config package and the vendored WezTerm shell
integration remain, so pair that config with a host-installed terminal.

For X11 sessions without a GPU (NoMachine, VNC) there is `alacritty-2d`, an
Alacritty fork that draws on the CPU. It is optional and reads the
`env-alacritty` config:

```bash
./loadout install alacritty-2d env-alacritty font-hack
```

The profile uses Hack Nerd Font Mono at 11 pt, Catppuccin Mocha on a black
background, and a 100 × 30 window. `env-alacritty` pulls in its theme. You can
omit `font-hack` if the machine already has Hack Nerd Font Mono. Shift+right-click
pastes and a plain right-click reaches tmux when mouse reporting is active.

WezTerm *shell integration* (semantic zones / OSC 7 cwd / user vars) is vendored at
`envs/bash/global/wezterm/wezterm.sh` and sourced by the bash config from
user-writable space (never `/etc`), so wezterm users get it with or without tmux;
toggle with `LOADOUT_CFG_ENABLE_WEZTERM_SHELL_INTEGRATION`. Outside a real
WezTerm session, bash still sources the vendored script for its bash-preexec
driver but disables all WezTerm OSC hooks, so other terminals do not print raw
escape sequences or stall in `wezterm set-working-directory`.

### Python

[Python](https://www.python.org) **3.15.0** -- a portable Python build that
installs under the install root (`<prefix>/bin/python3.15`, default
`~/.local/share/loadout/bin`). Use `python3.15` and `pip3.15` to pin this build.

Optional CPython **3.12** and **3.13** interpreters are bundled for scripts
that cannot move to 3.15: `./loadout install @python-versions`, then
`module load python/3.12` (see [docs/PYTHON-VERSIONS.md](docs/PYTHON-VERSIONS.md)).
The installer also writes `python/3.15` (default for `module load python`) and,
when `python-loaded` is installed, `python/loaded/3.15/<calver>` (aliased as
`python/3.15-loaded`); all share the `python/` module root and `family python`
(with a pre-5.1 `conflict python` fallback), so they are mutually exclusive and
one-argument `module switch` works across all of them.

---

## Neovim -- 326 Offline Tree-sitter Parsers

The full `nvim-treesitter` parser registry is bundled and installs offline
into the shared tree at `<prefix>/share/nvim/tree-sitter-parsers/`; Neovim
resolves it through `paths.lua`, which prefers a per-user copy under
`~/.local/share/nvim/` when one exists. All 326 languages work out of the box,
no internet required. Default LSP integrations are command-guarded,
so installing only `env-nvim` does not produce errors for optional tools you did
not install.

---

## Nerd Fonts

Eleven font families bundled and installed to `~/.local/share/fonts`:

| Font | Notes |
|------|-------|
| [Cascadia Code](https://github.com/microsoft/cascadia-code) | Microsoft coding font |
| [DejaVu Sans Mono](https://dejavu-fonts.github.io/) | Broad Unicode coverage |
| [Envy Code R](https://damieng.com/blog/2008/05/26/envy-code-r-preview-7-coding-font) | Clean, distinctive coding font |
| [Fira Code](https://github.com/tonsky/FiraCode) | Ligature-rich monospace |
| [Hack](https://sourcefoundry.org/hack/) | Designed for source code |
| [Inconsolata](https://levien.com/type/myfonts/inconsolata.html) | Humanist monospace |
| [JetBrains Mono](https://www.jetbrains.com/lp/mono/) | Designed for long coding sessions |
| [Meslo LG](https://github.com/romkatv/powerlevel10k-media) | Powerlevel10k default family |
| [Roboto Mono](https://fonts.google.com/specimen/Roboto+Mono) | Google monospace family |
| [Source Code Pro](https://github.com/adobe-fonts/source-code-pro) | Adobe's open-source workhorse |
| [Ubuntu Mono](https://design.ubuntu.com/font) | Ubuntu monospace family |

Use `./loadout install ... --skip @fonts-all` to skip every font, `--skip
'font-*'` to skip by glob, or `--skip font-firacode` to skip a single family. An existing
`~/.local/share/fonts` directory is used in place: the installer replaces only
the bundled font files (by an atomic rename, so running applications keep the
old file) and leaves every other file there, including your own fonts. It never
moves the directory aside, with or without `--no-backup`. Font extraction uses
the same progress bar style as other bulk install phases.

Installs before 2026-10-27 did move it aside, to `fonts.bak` / `fonts.bak.N`
(about 2 GB each, with your own fonts inside). `./loadout doctor` lists any that
are left; `./loadout clean --font-backups` deletes the bundle's copies from them
and keeps, and lists, every other file.

On a **shared tree** -- any install root outside `$HOME`, typically a
`--dest-dir` deployment -- the fonts install **once** into
`<prefix>/share/fonts` (the eleven families are ~0.9 GB installed, so this is one
copy instead of one per user). The installer also writes
`<prefix>/etc/fonts/loadout-fonts.conf`, and the shell layer exports
`FONTCONFIG_FILE` for it once the per-user config bakes the shared prefix, so
every user of the tree sees the fonts with no per-user copy. An existing
`~/.local/share/fonts` **symlink** is left in place rather than replaced --
pointing it at that shared directory is a supported way to share one font set.

---

## Bash and tcsh Configuration

`@envs` installs both majority-shell configs, plus the Starship config and the
Xfce Terminal settings (which also merges a padding block into
`~/.config/gtk-3.0/gtk.css`): bash leads, and tcsh mirrors the
bash architecture/capability set where tcsh can support it. Both use the same
six-layer override chain (`global -> corp -> site -> team -> project -> user`),
`LOADOUT_CFG_*` knobs, shared-prefix install model, and curated alias surface:

- `b` / `bb` / `bbb` ... -- `cd ..` up 1, 2, 3 levels
- `cdd` / `cddd` ... -- `cd` to the N-th most recently modified directory
- In tcsh, use `cd -- -dir` for a name starting with a dash, `cd -P link` for
  the physical path, and `cd -L link` for the logical path. `cd -` goes back.
- `g` -- ripgrep with sensible defaults (smart case, hidden, no-ignore)
- `f` -- `fd` with sensible defaults, falls back to `find`
- `gs` / `gc` / `gp` / `gd` / `ga` -- git status / commit / push / diff / add
- `vi` / `vim` -- your preferred editor (`nvim` by default)
- `catp` -- `bat` (paged, syntax-highlighted reader; `cat` itself is untouched)
- `ll` / `la` / `lh` -- `ls` variants (sizes, all files, human-readable)
- `delete [-f] PATH...` -- `rm -rf` that gets through read-only directories;
  on NFS, when a process still has a file open (NFS keeps it as `.nfs*` and the
  directory cannot go), it names the processes holding it and offers to kill
  them, then retries

tcsh uses aliases plus POSIX-sh helpers for bash features that need functions,
and keeps home-local override layers active even when `TCSH_CONFIG_DIR`
points at a shared tcsh config root.

### Choosing your interactive shell

Add one line to the user layer of your **login** shell (the shell in your
passwd entry):

| Login shell | File | Line |
|---|---|---|
| bash or zsh | `~/.config/bash/user/config.sh` | `export LOADOUT_CFG_INTERACTIVE_SHELL=zsh` |
| csh or tcsh | `~/.config/tcsh/user/config.csh` | `setenv LOADOUT_CFG_INTERACTIVE_SHELL zsh` |

zsh reads the bash layers, so one line covers bash and zsh logins. A line in
the other family's file never fires. If you set it in both, keep them the same;
the line in your login shell's layer decides. For a zsh
target, install `env-zsh` too (`./loadout install env-zsh`; it is not in
`@envs`), or zsh starts without the loadout config.

Early in startup, before any PATH work, a top-level interactive shell then
replaces itself with the chosen one, once. A login shell starts the target as a
login shell (`-l`, for bash, zsh, tcsh, csh, fish and ksh; any other shell
starts with no arguments), so the target runs its own family's system login
files, as with `chsh`. Nothing outside your home changes: no `chsh`, no
`/etc/shells`, no terminal setting. Deleting the line undoes it for new
sessions.

The value:

- a bare name (`zsh`) is looked up in the loadout tree first
  (`${LOADOUT_CFG_SHARED_PREFIX:-~/.local/share/loadout}/bin/zsh`), so it
  follows the tree across `--dest-dir` and shared-prefix moves, and then on the
  PATH the session started with -- not the PATH loadout builds later. Give a
  shell that only that later PATH reaches, or the system copy when loadout also
  ships one, as an absolute path.
- an absolute path is used as it is.
- empty (the default) keeps the login shell.
- anything else -- a relative path (`bin/zsh`), a value with arguments
  (`zsh -l`), a name that does not resolve, a file that is not executable, or a
  shell that cannot run on this host (a broken `#!` line, another
  architecture, a missing library; the target is tried once with `-c :`
  before the switch) -- is ignored, silently, so a typo never breaks a login.
  Under csh/tcsh (login or not), a value or resolved path with any character
  outside `[-A-Za-z0-9_./+@%,:=]` -- a quote, `$`, `!`, `~`, a blank -- is
  ignored too (see `envs/tcsh/README.md`).

The switch exports `LOADOUT_SHELL_EXEC` (the shell it started) and `SHELL`, and
every shell started inside that session sees the marker and is left alone:

- a shell you type (`bash`, `bash -l`, `t`) is the one you asked for and never
  bounces back. For a one-off switch, run `exec zsh -l`.
- a changed preference takes effect in the next **fresh** session: a new `ssh`
  or console login, a new tmux server, or a terminal started after the change.
- `$SHELL -i -c CMD` (how IDEs read your environment), scripts (including one
  run as `bash -i FILE` or `zsh -i FILE`, or with a `#!/bin/bash -i` line),
  `ssh host cmd` and cron never switch.

From a csh/tcsh login, `~/.login` runs after `~/.tcshrc`, so it stops applying
once the switch happens, unless the target is tcsh/csh: that target starts as a
login shell and reads `~/.login` itself. Any other target could not run its csh
syntax anyway; move what you need into the target's config layer.

tmux panes start `$SHELL` as a login shell. A server started before you set the
variable switches each new pane. A server started from a switched shell runs
the target directly and carries the marker, so after a later change its new
panes keep the old shell. To move it on without killing the server:

```bash
tmux set -g default-shell /path/to/new/shell   # new panes start the new shell
tmux set-environment -gu LOADOUT_SHELL_EXEC    # new panes start the old shell, which then switches
```

Known limits:

- Automation that drives an interactive shell under a PTY (expect, pexpect)
  switches too when it runs outside a switched session, for example from a
  desktop session or a systemd user service: both export your passwd shell as
  `SHELL`, so the shell looks like a top-level spawn. Inside a switched session
  the marker stops it. Give such tools a shell with its rc disabled
  (`bash --norc`, `zsh -f`, `tcsh -f`).
- A non-login origin gives a non-login target, and a non-login bash target gets
  no `/etc/profile.d`, like any non-login loadout bash.
- A script given to `bash -i` or `zsh -i` (or a `#!/bin/bash -i` script) runs
  and does not switch. Whether `tcsh -i FILE` switches is unverified.

Coming from `LOADOUT_CFG_PREFERRED_BASH`: it re-exec'd every interactive bash,
so a typed `bash` or `t` (`exec bash`) landed in the preferred bash. A typed
shell now stays on whichever bash PATH finds; set
`LOADOUT_CFG_INTERACTIVE_SHELL` to the preferred bash's absolute path for new
sessions.

### Retired and renamed settings

Retired settings are cut over, never aliased: setting an old name has no effect.

`./loadout doctor` has an "Interactive shell" section: it reports retired names left in your shell layers, a `LOADOUT_CFG_INTERACTIVE_SHELL` value that does not resolve or does not run on this host, a missing `env-zsh`/`env-tcsh`/`env-bash` for the target, and a value your login shell's layers do not set. When a bare name was found through a PATH entry, it adds a note: doctor searches the PATH it runs with, after your config extended it, while the switch searches the PATH the session starts with, so a shell only a directory your config adds (such as `~/.local/bin`) reaches needs an absolute path. Findings never change doctor's exit status.

| Old name | New name or action |
|---|---|
| `LOADOUT_CFG_ATTACH_TO_TMUX`, `LOADOUT_CFG_ATTACH_TO_TMUX_WITH_DETACH_OTHERS` | Removed. Tmux auto-attach was retired; start tmux yourself. |
| `LOADOUT_CFG_ENABLE_FASTNVIM` | Removed. Nothing ever read it. |
| `LOADOUT_CFG_WEZTERM_SHELL_INTEGRATION` | Removed. The integration script is found automatically; `LOADOUT_CFG_ENABLE_WEZTERM_SHELL_INTEGRATION` still switches it on or off. |
| `LOADOUT_CFG_ENABLE_ONLINE_UPDATES` | `LOADOUT_CFG_ONLINE_DETECT` (`auto`, `1` or `0`). |
| `LOADOUT_ONLINE_CACHE_TTL` | `LOADOUT_CFG_ONLINE_CACHE_TTL` (seconds, default `86400`; `0` disables the cache). |
| `LOADOUT_CFG_PREFERRED_BASH` | `LOADOUT_CFG_INTERACTIVE_SHELL` (see "Choosing your interactive shell"; a typed `bash` or `t` no longer switches). |
| `LOADOUT_CFG_PREFERRED_ZSH` | `LOADOUT_CFG_INTERACTIVE_SHELL`. |
| `LOADOUT_CFG_PREFERRED_TCSH` | `LOADOUT_CFG_INTERACTIVE_SHELL`, set in `~/.config/tcsh/user/config.csh` (the tcsh binary's absolute path; a typed `tcsh` no longer switches). |

---

## Tmux

Prefix `Ctrl-\`. Shift-arrows for pane navigation, Ctrl-arrows for windows,
`Prefix+1`-`5` for layout presets, `Prefix+6` to reapply the custom 3-column
layout, `Prefix+7` for the 3-column layout with the previously-active pane
pinned left, `Prefix+o` to open a new seven-pane 3-column work window, and
`Prefix+v` to capture the pane buffer into nvim, and
`Prefix+Ctrl-n` to rename the current window to the tail of the active pane's path. tmux-persist bundled (the
maintained fork of the abandoned tmux-resurrect) -- it auto-saves pane contents
and layout per session on detach/exit, so your sessions come back after a
reboot.

tmux reads the dispatcher natively from `~/.config/tmux/tmux.conf` (tmux >=
3.1; no `~/.tmux.conf` symlink). That dispatcher loads the managed settings (`tmux-settings-global.conf`),
then your settings (`tmux-settings-user.conf`, which wins), then the managed
`tmux-global.conf`, then the persistent `tmux-user.conf`, and finally
initializes TPM. Plugins live at `~/.config/tmux/plugins/`, and tmux-persist
snapshots live under `~/.local/share/tmux/` (XDG data). A plugin loadout does
not vendor goes in the writable `~/.config/tmux/plugins-local/` and is
`run-shell`ed from your user layer -- `@plugin` cannot install it, because TPM
clones into the read-only `plugins/` tree. The settings layers hold user-facing knobs -- the
`@theme` choice (defaulting to `loadout2`, the fully pinned theme that does not
depend on the terminal background) and `focus-follows-mouse` (on by default;
set it off in your settings layer to opt out) -- and the global layer loads
`themes/tmux-theme-#{@theme}.conf` plus the generated `word-separators.conf`.
Put personal settings and plugin declarations in
`~/.config/tmux/tmux-user.conf`; reinstalling `env-tmux` never overwrites the
user layers. When an older `~/.tmux.local.conf` is found, an interactive
install offers to move it to the new user-layer path. The legacy file is no
longer loaded, so declined or unattended migrations need a manual move.
