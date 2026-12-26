# Bash Configuration

## Layer system

```
envs/bash/global/    <- upstream, managed here -- do not modify locally
envs/bash/corp/      <- corporation-level overrides  (user-created)
envs/bash/site/      <- site-level overrides         (user-created)
envs/bash/team/      <- team-level overrides          (user-created)
envs/bash/project/   <- project-level overrides      (user-created)
envs/bash/user/      <- personal overrides            (user-created)
```

Layer order (lowest -> highest precedence):
`global -> corp -> site -> team -> project -> user`.

Each layer sources `config.sh` (preferences) then `bashrc` (aliases/prompt).
Override any `LOADOUT_CFG_*` variable in your layer's `config.sh`:

```bash
# envs/bash/user/config.sh
export LOADOUT_CFG_PREFERRED_VI=nvim
export LOADOUT_CFG_ENABLE_STARSHIP=1
export LOADOUT_CFG_ENABLE_FZF=1
export LOADOUT_CFG_INTERACTIVE_SHELL=zsh   # switch interactive shells (see below)
```

## Interactive shell

`LOADOUT_CFG_INTERACTIVE_SHELL` (default empty) names the shell a top-level
interactive bash replaces itself with, once, right after the config layers and
before `global/bashrc` touches PATH: a bare name resolves through
`${LOADOUT_CFG_SHARED_PREFIX:-$HOME/.local/share/loadout}/bin` and then the
inherited PATH; an absolute path is used as is; a relative path, a value with
arguments, anything that does not resolve, or a target that fails a one-time
`-c :` probe (it cannot run on this host) is ignored silently. A login bash
starts the target with `-l`. The exported `LOADOUT_SHELL_EXEC` marker keeps
every later shell in the session -- a typed `bash`, `t`, a tmux pane -- where it
is. The zsh env runs the same function (`loadout_exec_interactive_shell` in
`functions.sh`). The full user-facing rules are in README "Choosing your
interactive shell".

It replaces `LOADOUT_CFG_PREFERRED_BASH`, which re-exec'd *every* interactive
bash into the preferred one, so a typed `bash` or `t` used to land there too.
Now a typed shell stays on whichever bash PATH finds; set the variable to the
preferred bash's absolute path to get it in new sessions.

## Non-interactive shells

`envs/bash/global/bashrc` exports everything scripts need (PATH, the config
variables, the GUI/runtime variables) and then returns early when the shell is
not interactive (`ssh host cmd`, `bash -l` jobs, cron). That return clears only
loadout's own `_lo_*`/`_loadout_*` scratch variables through `unset_bashrc_local_vars`, which
skips exported names, so inherited exports such as Environment Modules'
`_LMFILES_` or `_JAVA_OPTIONS` reach the job intact. `tests/env-bash-runtime`
pins it, along with the plain-`ls` fallback's per-call option expansion and the
ERR trap (a failed command naming a directory cds into it; nothing else).

## Private runtime dirs

`LOADOUT_CFG_SHM_DIR` (default `/dev/shm`) is the fast scratch root for the
`XDG_RUNTIME_DIR` fallback, `PYTHONPYCACHEPREFIX` and the eza copy `ls` runs.
Each per-user directory there is used only when `loadout_private_dir` says it
is private to you (you own it, no one else could have written it, and it is
tightened to 0700);
otherwise loadout falls back to a HOME path. The table of fallbacks is in
`envs/bash/global/README.md` ("Private runtime dirs").

## Hook injection points

Insert code at precise points in the shell startup sequence:

| Hook | Fires after |
|------|-------------|
| `global_hooks/1.sh` | Functions loaded |
| `global_hooks/2.sh` | glibc detection |
| `global_hooks/3.sh` | PATH setup |
| `global_hooks/4.sh` | Prompt configured |
| `global_hooks/5.sh` | Before completions |
| `global_hooks/6.sh` | Completions loaded |
| `global_hooks/7.sh` | Late / final |

Example -- inject a site-specific EDA tool path at hook 3:

```bash
# envs/bash/site/global_hooks/3.sh
path_prepend_if_dir /tools/cadence/bin
path_prepend_if_dir /tools/synopsys/bin
```

## Prompt & shell integration

The prompt is configured in `envs/bash/global/bashrc` and serves the whole terminal
matrix (raw wezterm, tmux-in-wezterm, tmux-in-st, st/xterm, `dumb`/`linux`) with
login and `exec bash` behaving identically.

| Variable | Default | Purpose |
|----------|---------|---------|
| `LOADOUT_CFG_ENABLE_STARSHIP` | `1` | Starship prompt (falls back to the built-in prompt) |
| `LOADOUT_CFG_ENABLE_WEZTERM_SHELL_INTEGRATION` | `1` | Source the loadout-owned `wezterm.sh` (OSC 133 semantic zones, OSC 7 cwd, user vars). Self-skips `dumb`/`linux` and non-interactive shells. Outside real WezTerm, `bashrc` sources it with all WezTerm output hooks skipped, keeping bash-preexec without raw OSC output or `wezterm set-working-directory` prompt stalls |
| `LOADOUT_CFG_ONLINE_DETECT` | `auto` | Startup network verdict exported as `LOADOUT_ONLINE`: `auto` probes (cached per day), `1` forces online, `0` forces offline |
| `LOADOUT_CFG_ONLINE_CACHE_TTL` | `86400` | Seconds the `auto` verdict is cached on disk; `0` disables the cache |

WezTerm shell integration is **vendored** at `envs/bash/global/wezterm/wezterm.sh`
(the WezTerm runtime is no longer bundled with loadout, so the vendored copy is
the only source) and is loaded from user-writable space only -- never
`/etc/profile.d/wezterm.sh`. tmux-in-wezterm needs `set -g allow-passthrough on`
for the OSC sequences to reach wezterm.

When the shell is not running inside WezTerm (`TERM_PROGRAM != WezTerm` and no
`WEZTERM_PANE`), `bashrc` still sources the vendored script for bash-preexec,
but sets `WEZTERM_SHELL_SKIP_SEMANTIC_ZONES`, `WEZTERM_SHELL_SKIP_USER_VARS`,
and `WEZTERM_SHELL_SKIP_CWD` during sourcing. This avoids raw OSC text in
GNOME Terminal and prompt stalls on plain SSH/tmux hosts where a
`wezterm` binary may be on `PATH` (a host-installed copy) but no WezTerm
mux/GUI exists.

> **Editing the prompt block?** It is clobber-sensitive: the loadout does not own
> `PROMPT_COMMAND` and Starship does not always hook through it. The wrong
> "simplification" makes the Starship prompt vanish on login shells while still
> working after `exec bash`. Read **`envs/bash/global/README.md` -> "Prompt & shell
> integration"** for the full rationale, the required ordering, and how to verify
> with a real PTY (not `bash -lic`, which hides the bug).

> **Anything about how Starship itself behaves** — `STARSHIP_SHELL` and its
> per-shell values, the marker syntax it emits, why there is no config-time
> env-var substitution, why `--norc --noprofile` buy nothing — is measured and
> recorded in **`docs/STARSHIP.md`**, with the commands that reproduce every
> finding. Check there before re-deriving it.

## Notable aliases

```bash
b / bb / bbb ...        # cd .. up 1-10 levels
cdd / cddd ...          # cd to Nth most-recently-modified directory
p / cdp               # bookmark cwd / return to it
g                     # ripgrep (falls back to grep -r -i)
f                     # fd (falls back to find .)
vi / vim              # LOADOUT_CFG_PREFERRED_VI
v                     # nvim -n -R - (read stdin, read-only)
fvi                   # fzf file picker -> open in editor
t                     # exec bash (reload shell)
w                     # type -a (where is this defined?)
we                    # watchexec --clear --poll 500
ga / gs / gc / gp     # git add / status / commit / push
gsp                   # git stash, pull, pop
lh / la / lah         # ls --human / --all / both
rs                    # rsync with progress, excludes .snapshot/
du / dum              # disk usage sorted by size (GB / MB)
extract_rpm           # rpm2cpio | cpio -idmv
```

## Alias-Safe Functions

Interactive bash expands aliases while parsing sourced files. If a startup file
defines a function with a name that might already be an alias from `/etc`,
site/corp layers, or an earlier source, clear the alias first:

```bash
unalias df 2>/dev/null || true
df() { command df --block-size=G "$@"; }
```

Without that guard, `exec bash` can fail with `syntax error near unexpected
token '('` even though `bash -n` passes, because noninteractive syntax checks do
not exercise the same alias expansion path.
