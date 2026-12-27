# envs/bash/global

Canonical upstream bash config. Changes here should be upstreamed to the repo,
not made locally -- use a layer override instead (`envs/bash/user/`, `envs/bash/corp/`, etc.).

## PATH and the shared prefix

The install root is the shared tool tree (default `$XDG_DATA_HOME/loadout`,
i.e. `~/.local/share/loadout`; `~/.local` only in legacy `dest_dir = "~"` mode).
`global/bashrc` derives it once:

```bash
_loadout_prefix="${LOADOUT_CFG_SHARED_PREFIX:-$HOME/.local/share/loadout}"
path_append_if_dir  "$_loadout_prefix/bin"     # system copies keep priority
path_prepend_if_dir "$_loadout_prefix/prefer"  # managed shims win over system
```

The shared `bin` is **appended**, not prepended: the loadout ships its own
coreutils/bash/node/python and those builds are not always newer than the
distribution's, so the distribution's copies must keep priority. The one
deliberate exception is `<prefix>/prefer`, a directory of small exec shims the
installer writes for explicitly preferred tools (`env-tmux` -> `tmux`, plus
`prefer`/`prefer_off` in `~/.config/engineering-loadout/config.toml`). It is
prepended *after* `~/.local/bin`, so it outranks any stale legacy copy.

`LOADOUT_CFG_SHARED_PREFIX` is baked by a split/shared env install; when it is
unset the fallback is the XDG default. `TERMINFO_DIRS`, the Qt plugin path,
`GI_TYPELIB_PATH`, `NVIM_QT_RUNTIME_PATH`, `FONTCONFIG_FILE` (only when
`<prefix>/etc/fonts/loadout-fonts.conf` exists, which a shared tree's font
install writes) and the gnuplot driver dir all hang
off the same prefix, so a `--dest-dir` or shared install needs no extra
environment. A caller-set `FONTCONFIG_FILE` wins. `TERMINFO_DIRS` ends with the
system dirs (`/etc`, `/lib` and `/usr/share/terminfo`), because the bundled EL8
ncurses does not look in `/lib/terminfo`, where Debian and Ubuntu keep
`xterm-256color`.


## Private runtime dirs (`LOADOUT_CFG_SHM_DIR`)

Per-user state in a world-writable scratch root is used only from a directory
that is private to you. The names are predictable (`$LOADOUT_CFG_SHM_DIR/$USER`,
`$LOADOUT_CFG_SHM_DIR/<uid>`), so a co-tenant could create them first and then
swap what is kept there. `loadout_private_dir DIR` (envs/bash/functions.sh,
shared with zsh) creates DIR 0700 when absent and succeeds only for a real
directory (never a symlink) you own that no one else could have written,
tightened to 0700. An own 0775 dir from RHEL's UPG umask 002 is fixed: its
group is your private group. Other write, or group write with a shared group
(a site umask 002 with a team primary group), is refused and the dir left
alone -- tightening it would trust whatever a co-tenant already planted there
(the eza copy, .pyc files). It prints nothing.

| state | used when private | fallback |
|---|---|---|
| `XDG_RUNTIME_DIR` (only when unset or unreadable) | `$LOADOUT_CFG_SHM_DIR/<uid>` | `~/.cache/loadout/runtime` |
| `PYTHONPYCACHEPREFIX` | `$LOADOUT_CFG_SHM_DIR/$USER/pycache` | unset (Python's own `__pycache__`) |
| eza copy run by `ls` | `$LOADOUT_CFG_SHM_DIR/$USER/bin/eza` | eza in place |
| nvim swap dir / vitmp | `<TMPDIR or shm>/$USER/{vim,vitmp}` | `stdpath("state")/{swap,vitmp}` |
| vim vitmp (same file as nvim's) | `<TMPDIR or shm>/$USER/vitmp` | `~/.cache/vim/vitmp` |

`LOADOUT_CFG_SHM_DIR` defaults to `/dev/shm`; it exists mainly so
`tests/env-private-dirs` can point it at a temp dir. tcsh applies the same rule
through `envs/tcsh/global/helpers/private-dir`, nvim through
`require("global.paths").private_dir`.

## Colour (linelight)

`linelight` (a loadout package, in `@core-cli`) colours the commands it has
profiles for: `df diff dig free lsblk ping ps sensors ss`. bashrc/zshrc run
`linelight init` at interactive startup, which defines a wrapper per command
that calls `linelight run`. A wrapper colours only output going to a terminal;
in a pipe or a redirect it runs the command directly, so `ps aux | grep x` and
`df > f` are byte-identical to the bare command and the exit status is always
the command's.

- Off for everyone: `export LOADOUT_CFG_ENABLE_LINELIGHT=0` in a layer's
  `config.sh`. Off for one shell session: `LINELIGHT_INIT=0`.
- Off for some commands: `~/.config/linelight/adapters.toml` with
  `schema = 1` and `disable = ["ps", "diff"]`.
- Bypass once: `command ps ...` (or `\ps` in tcsh).

Loadout's own `df` adds `--block-size=G` and keeps the colour only when the
adapter wrapped `df`, so the opt-outs above apply to it too. GRC and
`colourify` were retired on 2026-10-31.

## Alias-Safe Function Definitions

Interactive bash expands aliases while parsing sourced files. If `aliases.sh`
defines a function whose name may already be an alias (`df`, `grep`, `cat`,
etc.), clear the alias first:

```bash
unalias df 2>/dev/null || true
df() { command df --block-size=G "$@"; }
```

This is load-bearing. A plain `df() { ... }` can parse as invalid text after
alias expansion in `exec bash`, while `bash -n aliases.sh` still passes.

## Bash Completions (`completions/`)

Bundled completions for offline environments. Sourced automatically by `global/bashrc`.
All `*.bash` files in any layer's `completions/` directory are sourced automatically.

To regenerate a completion from the tool's own generator:
```bash
rg --generate complete-bash > completions/rg.bash
bat --generate-shell-completion bash > completions/bat.bash
```

## github.scop.bash-completion

Vendored [scop/bash-completion](https://github.com/scop/bash-completion) library,
used as the base completion framework loaded before all other completions.
Required for most completion scripts to work correctly in offline environments
where the system bash-completion package may be absent or outdated.

## wezterm/ (vendored shell integration)

`wezterm/wezterm.sh` is a vendored copy of WezTerm's shell integration (OSC 133
semantic zones, OSC 7 cwd reporting, OSC 1337 user vars). It bundles
`bash-preexec` verbatim and self-guards (bash/zsh only, interactive only, skips
`TERM=dumb`/`linux`). See `wezterm/PROVENANCE` for source and update steps.

We **own** this file rather than relying on the system copy because:

- The bundled wezterm runtime archive ships only the binaries + `wezterm
  shell-completion` (tab-completion), not the integration script.
- The only system copy is `/etc/profile.d/wezterm.sh` -- a non-user-writable
  path that also requires a distro wezterm package, both against this loadout's
  no-`/etc`, user-writable, quota-friendly design.

Loaded by `global/bashrc` (when `LOADOUT_CFG_ENABLE_WEZTERM_SHELL_INTEGRATION` is
truthy) through `loadout_find_wezterm_shell_integration` (`envs/bash/functions.sh`).
Resolver order: this vendored
copy -> paths relative to the installed `wezterm` binary -> shared prefix. Never
`/etc`.

Outside a real WezTerm session (`TERM_PROGRAM != WezTerm` and no
`WEZTERM_PANE`), `global/bashrc` sets the integration's skip variables while
sourcing it: semantic zones, user vars, and cwd reporting are disabled, but the
bundled bash-preexec driver remains available for Starship/loadout hooks. This
prevents raw OSC text in GNOME Terminal and avoids prompt stalls in
`wezterm set-working-directory` on plain SSH/tmux sessions where the loadout's
`wezterm` wrapper is visible on `PATH` but no mux/GUI is reachable.

## Prompt & shell integration

> **Read this before touching the prompt block in `global/bashrc`.** It is
> order- and clobber-sensitive, and an "obvious simplification" silently breaks
> the Starship prompt on login shells. This cost real debugging to get right.

### The invariants

1. **The loadout does not own `PROMPT_COMMAND`.** Never `unset` it or overwrite
   it with a fresh value. A preexec framework may be driving the prompt through
   it. Add prompt callbacks with `loadout_add_precmd`, which appends to
   `precmd_functions` when a framework is live and otherwise prepends to
   `PROMPT_COMMAND` -- without clobbering either.
2. **Starship does not always hook via `PROMPT_COMMAND`.** `starship init bash`
   auto-detects an active framework: with `precmd_functions`/`ble.sh` it
   registers `starship_precmd` into the **array** and leaves `PROMPT_COMMAND`
   alone; only with no framework does it use `PROMPT_COMMAND`. So wrapping the
   `eval "$(starship init bash)"` line with `unset`/`export PROMPT_COMMAND` wipes
   the framework's driver and `starship_precmd` never runs.
3. **Echo-restore is `loadout_restore_echo`**, registered via
   `loadout_add_precmd` -- the no-fork, type-ahead-safe replacement for the old
   `stty '$(stty -g)'` snapshot (that snapshot ran an unconditional `tcsetattr`
   every prompt and swallowed the Enter of any type-ahead).

### Why the reset + re-source dance exists

Login shells read `/etc/profile` -> `/etc/profile.d/wezterm.sh` (and `vte.sh`)
**before** our `bashrc`. Those load `bash-preexec`, register `precmd_functions`,
and set `PROMPT_COMMAND` to bash-preexec's install stub. Then our clean-slate
`unset -f $(declare -F ...)` ("clear all functions") **deletes those framework
functions**, leaving dangling references: `PROMPT_COMMAND` calls a now-missing
`__bp_install` ("command not found" every prompt) and `precmd_functions` points
at missing `__wezterm_*`. Non-login shells (`exec bash`) never source
`/etc/profile`, so they have no framework -- which is exactly why the old bug
showed **no Starship prompt at login but a correct one after `exec bash`**.

So the prompt block, in this exact order:

```
1. reset framework state   unset precmd_functions preexec_functions \
                                 __bp_imported bash_preexec_imported PROMPT_COMMAND
2. source loadout wezterm.sh   (re-installs a *working* bash-preexec + wezterm
                                hooks from user-writable space; gives wezterm
                                users semantic zones / OSC7 even without tmux;
                                off-WezTerm shells skip WezTerm output hooks)
3. eval "$(starship init bash)"   (self-hooks onto precmd_functions if present,
                                   else PROMPT_COMMAND -- do NOT touch
                                   PROMPT_COMMAND around it)
4. loadout_add_precmd loadout_restore_echo
```

This converges login and `exec bash` to identical behavior and serves the whole
terminal matrix: raw wezterm, tmux-in-wezterm, tmux-in-st, st/xterm, and
`dumb`/`linux` (where `wezterm.sh` self-skips and Starship uses `PROMPT_COMMAND`).

### How to verify

Use a **real PTY**. `bash -lic '...'` runs a command list with no prompt cycle,
so `precmd_functions` never fire and the bug is invisible:

```bash
tmux new-session -d -s t "env -i HOME=$HOME TERM=xterm bash -li"
sleep 2; tmux send-keys -t t 'echo hi' Enter; sleep 1
tmux capture-pane -p -t t      # expect the Starship prompt, no __bp_install error
tmux kill-session -t t
```

Always test **both** a login shell and `exec bash`.
