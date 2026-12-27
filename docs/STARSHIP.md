# Starship: measured behavior

Everything here was **measured against the binary shipped at the time** (starship
1.27.0; the payload now ships 1.28.0, not re-measured), on a host where `/bin/sh -> bash`), not taken from the docs. Re-verify with the
commands in each section — they take seconds. Recorded 2026-10-22 because the
first pass at this cost an hour of exploration.

Shipped config: **one file**, `envs/starship/starship.toml` (installed as
`~/.config/starship/starship.toml`), read by the bash, zsh AND tcsh envs. There
is no per-shell variant: starship has no config-time env-var substitution
(§4), so the tcsh-only path colour is applied by
`envs/tcsh/global/helpers/prompt-markers` after starship renders (§4b).

---

## 1. `STARSHIP_SHELL` controls TWO things

It is not just "which shell runs the module commands". It also selects the
**zero-width marker syntax** starship emits. That is why no single value is
right for every shell, and why this is per-env:

| `STARSHIP_SHELL` | markers emitted | shell `when`/`command` run under |
|---|---|---|
| `bash` | readline `\[ \]` | bash |
| `zsh` | `%{ %}` | zsh |
| `tcsh` | `%{ %}` | **tcsh** |
| `sh` | **none** | POSIX sh |
| unset | none | `sh` |

```sh
for s in bash zsh tcsh sh; do
  printf '%-5s -> ' "$s"
  STARSHIP_SHELL=$s STARSHIP_CONFIG=envs/starship/starship.toml \
    TERM=xterm-256color starship prompt | cat -v | head -1 | cut -c1-50
done
```

Note `TERM=xterm-256color` (or any real TERM) — under `TERM=dumb` starship
prints nothing and says so.

## 1b. A per-module `shell = [...]` OVERRIDES `STARSHIP_SHELL` — for `when` too

This is the load-bearing mechanism that keeps a prompt render from ever
invoking a shell rc. Measured: with `STARSHIP_SHELL=/bin/zsh` and
`shell = ["/bin/bash"]` on the module, BOTH the `when` expression and the
`command` ran under `/usr/bin/bash` (control, no per-module `shell`: both ran
under `/usr/bin/zsh`).

Every `[custom.*]` in the shared config therefore carries `shell = ["/bin/bash"]`.
That is what makes the prompt cost independent of `STARSHIP_SHELL` — see §1c.

## 1c. The 4-second prompt: shelling out to tcsh/zsh re-enters that shell's rc

**Symptom (reported from a deployment system):** the tcsh prompt took ~4 s to
render — "the tcsh rc sequence was 2 s × run twice".

**Mechanism:** starship runs each module's `when` AND `command` as a
subprocess of `STARSHIP_SHELL`. If that is `tcsh`, each spawn is a `tcsh -c`
that **sources `~/.tcshrc`** (tcsh sources it for non-interactive shells too),
i.e. the whole loadout rc, per module, per prompt. Same class for `zsh`:
`zsh -c` **sources `~/.zshenv`** even non-interactively (`starship init zsh`
sets `STARSHIP_SHELL=zsh` itself, so the zsh pin is now exported AFTER the
init eval or it is silently overwritten).

**Measured** with a `sleep 1` injected at the tcshrc's interactive guard to
simulate the slow box (delete it afterwards — it is only for this test):

| config | prompt render |
|---|---|
| `pin=tcsh`, no per-module `shell` — **the old bug** | **3.84 s** |
| `pin=tcsh` + `shell = ["/bin/bash"]` | 1.52 s |
| `pin=sh` + `shell = ["/bin/bash"]` | 1.52 s |
| `pin=sh`, no per-module `shell` | 1.52 s |

So the per-module `shell` is the structural fix: it removes the dependence on
`STARSHIP_SHELL` entirely. **A prompt render must never invoke a shell that
sources an rc** — and with `shell = ["/bin/bash"]` plus a non-rc shell for
`STARSHIP_SHELL` (`sh`), none can.

**How starship actually spawns it (1.27.0, `strace -f -e execve`):** the module
shell is executed with **no arguments**, and the command is fed on **stdin** --
`execve("/usr/bin/tcsh", ["/usr/bin/tcsh"])`. Measured consequence: `tcsh`
reading a script from stdin does NOT source `~/.tcshrc`, while `tcsh -c` DOES:

```sh
printf 'true\n' | tcsh            # no ~/.tcshrc
tcsh -c true                       # sources ~/.tcshrc
```

So on this version a tcsh module shell-out does not re-enter the rc by itself;
a different starship/tcsh combination can. The per-module `shell = ["/bin/bash"]`
is the guarantee either way, and that is what `tests/prompt-no-rc` asserts: the
module's command must run under bash **even when `STARSHIP_SHELL` is forced to
`tcsh`/`zsh` in the user layer**, with an rc instrumented to log and sleep 1 s
as a second, independent tripwire.

Reproduce the slow case:

```sh
# copy envs/tcsh, inject `sleep 1` before the line-anchored `if ( $?prompt ) then`
# (NOT the one in the header comment -- anchoring matters), then time `tcsh -i`.
```


## 2. Each env must pin its own value

| env | pin | why |
|---|---|---|
| bash | `STARSHIP_SHELL=bash` | PS1 needs readline's `\[ \]` to compute the prompt width; unset emits no markers |
| zsh | `STARSHIP_SHELL=sh` | `zsh` re-enters `~/.zshenv` per module (§1c). `sh` is POSIX and marker-free |
| tcsh | `STARSHIP_SHELL=sh` | `tcsh` re-enters `~/.tcshrc` per module (§1c); `bash` emits readline markers that tcsh prints literally |

And **every `[custom.*]` carries `shell = ["/bin/bash"]`**, so the shell-out is
pinned to bash no matter what `STARSHIP_SHELL` says (§1b). `tests/env-shell-parity`
gates the three pins; `tests/env-tcsh-starship` gates that each custom module in
the shared config has the explicit shell.

Measured A/B on prompt width: `STARSHIP_SHELL=sh` (no markers at all) and
`bash` + the `prompt-markers` helper (which rewrites `\[ \]` → `%{ %}`) put the
cursor at the **same column** (104) after 100 typed characters in an 80-column
PTY. So the marker-free prompt does not regress width in practice; the
`%{ %}`-wrapping the repo's hand-rolled prompts do is still the belt — see
`envs/tcsh/global/helpers/prompt-markers`.

**Correction (measured later, and it matters): that width A/B was measuring an
already-broken prompt.** tcsh CARET-ESCAPES unmarked control characters, so
with no markers the prompt renders as literal `^[[1;33m...` text — visible
garbage, not merely a width error:

```sh
set prompt = "RAW:\033[1;31mX\033[0m> "       # displays: RAW:^[[1;31mX^[[0m>
set prompt = "MARKED:%{\033[1;31m%}X%{\033[0m%}> "  # displays: MARKED:X (coloured)
```

The helper therefore wraps every SGR sequence in `%{ ... %}`
(`s/\x1b\[[0-9;]*m/%{&%}/g`), which is what makes the prompt readable AND
keeps those bytes out of the width count. Verify bytes, not `repr`: a correct
tcsh prompt has real `\x1b` and **zero** literal `^[`.

## 3. The tcsh trap: `starship init tcsh` exports `STARSHIP_SHELL=tcsh` itself

```sh
starship init tcsh --print-full-init | head -1     # -> setenv STARSHIP_SHELL tcsh;
```

So "leave it unset" is NOT the same as "set it to `sh`". Unpinned, the shared
config's `when` expressions run under **tcsh**, where
`custom.username`'s `for u in $VAR; do ... done` cannot parse — that module
**silently never appears**, with no error and no missing-username hint.

The tcsh env therefore sets `STARSHIP_SHELL=sh` **after** the `eval` of the
init, so it overrides starship's own export. Order is load-bearing: before the
init, starship overwrites it back to `tcsh`.

Consequences measured in a real PTY tcsh session:

| value | literal `\[` in prompt | literal `%{` in prompt | `custom.username` |
|---|---|---|---|
| `tcsh` (what the init sets) | 0 | 0 (tcsh parses `%{ %}` natively) | **missing** |
| `bash` (the old pin) | **present — garbage** | 0 | renders |
| `sh` (current) | 0 | 0 | renders |

`bash` was the old pin and is the one value that visibly breaks the prompt.
It is also what made `envs/tcsh/global/helpers/prompt-markers` necessary —
that helper exists to handle what the pin produces. With `sh` starship emits
no markers, but tcsh then caret-escapes every unmarked SGR sequence, so the
helper is REQUIRED, not a no-op: it wraps SGR in `%{ %}`, rewrites the path
colour (cyan → yellow, the tcsh-only signal), substitutes the astral-plane
python symbol tcsh drops, and splits the multi-line render (upper lines as
real output, only the last line becomes `$prompt`).

## 4. There is NO config-time environment-variable substitution

`style = "$MY_STYLE"` is emitted verbatim by `print-config` and rendered as a
literal style string. Verified: setting `MY_STYLE` changes nothing.

```sh
printf 'format = "$custom.d"\n[custom.d]\ncommand = "hostname -s"\nstyle = "$MY_STYLE"\n' > /tmp/t.toml
MY_STYLE="bold green" STARSHIP_CONFIG=/tmp/t.toml starship print-config custom.d | grep style
# -> style = "$MY_STYLE"     (unchanged)
```

So a config **value** cannot follow a `LOADOUT_CFG_*` switch. Only these can:

- `when` — whether the module appears at all (this is how `custom.host`
  honors `LOADOUT_CFG_PROMPT_INCLUDE_HOST` and `custom.lsf` honors `$LSB_JOBID`)
- `command` — what it prints, evaluated at run time in a shell
- a built-in module's `detect_env_vars` — but that tests variable **PRESENCE**,
  not value. Useless for our switches, which are always exported even when `0`.

If a user-tunable color is ever wanted, the only routes are a custom module
whose `command` emits ANSI bytes itself, or generating the config at startup
(the latter breaks the sealed-config invariant — don't).

## 4b. The one per-shell difference: the path colour

Since a config VALUE cannot follow a switch, the tcsh path colour (the "which
shell am I in?" cue) is applied to the rendered prompt. Starship's output
already passes through `envs/tcsh/global/helpers/prompt-markers` (it converts
zero-width markers), and that helper adds one rewrite:

```sh
sed -e 's/\x1b\[1;36m/\x1b[1;33m/g'   # bold cyan -> bold yellow
```

`bold cyan` appears exactly once in the config (the `[directory]` style), so
the mapping is unambiguous. It is NOT hidden magic: `tests/env-tcsh-starship`
parses `[directory] style`, maps it through a `STYLE_SGR` table, and requires
the helper to carry exactly that `s/<from>/<to>/` pair — change the style
without updating the helper and the gate fails.

Measured end to end, all three envs on the same file:

| shell | path SGR | real ESC bytes | literal `^[` |
|---|---|---|---|
| bash | `1;36m` (cyan) | 10 | 0 |
| zsh | `1;36m` (cyan) | 32 | 0 |
| tcsh | `1;33m` (yellow) | 7 | 0 |

The `%{ %}` wrapping is REQUIRED (see §2's correction) — the helper does both
jobs in one pass: recolour, then wrap every SGR in `%{ %}`.

## 5. `--norc --noprofile` do not do what they look like

A non-interactive bash reads **no** startup files already:

```sh
bash -c 'echo ran'          # sources neither ~/.bashrc nor ~/.bash_profile
```

The one file it does read is `$BASH_ENV`, and **neither flag suppresses it**:

```sh
printf 'echo LEAKED\n' > /tmp/leak.sh
BASH_ENV=/tmp/leak.sh bash -c 'echo ran'                    # -> LEAKED / ran
BASH_ENV=/tmp/leak.sh bash --norc --noprofile -c 'echo ran' # -> LEAKED / ran
```

So a per-module `shell = ["/bin/bash", "--norc", "--noprofile"]` buys nothing,
and `STARSHIP_SHELL` cannot carry flags anyway (it is a shell name). The only
thing that closes the `BASH_ENV` hole is `unset BASH_ENV`. Nothing in this
repo or on the dev host sets `BASH_ENV`, so that is not done — it would be
defending against an unobserved variable.

## 5b. An UNBRACED `$custom.x` in `format` leaks literal text

Braces are mandatory around custom-module references in the format string:

```sh
format = "A $custom.host B"     # -> "A H .host B"   (module output PLUS literal ".host")
format = "A ${custom.host} B"   # -> "A H B"
```

This shipped for a while and was invisible by eye: the leaked `.host` ran
straight into `git_branch`'s DEFAULT format (`on [$symbol$branch...]`, verified
in the vendored schema), so the prompt read `.hoston  main` — which scans as a
plausible prefix rather than garbage. It was spotted by a human reading the
prompt; every automated probe looked at the path or counted markers and never
at the head of the line.

`tests/env-tcsh-starship` now fails on an unbraced reference. That gate's
sibling check had the mirror-image bug — its extractor only understood the
UNBRACED form, so bracing the reference made it silently find no modules at
all; it now accepts both and fails when the host module is dropped from the
format.

## 5c. tcsh: csh collapses newlines in a command substitution

`set prompt = "`cmd`"` joins a multi-line command substitution into ONE line.
Starship's own tcsh precmd does exactly that, so by the time `$prompt` exists
the line structure is gone — the path renders on the branch's line. Measured:

```sh
set prompt = "`printf 'A\nB'`"    # -> one line
set prompt = "`printf 'A\nB' | cat`"  # a PIPE inside the backticks keeps the newlines
```

So the tcsh env does NOT read `$prompt`: its precmd renders the prompt itself
and pipes it straight into `helpers/prompt-markers`. Cost: a second
`starship prompt` render, measured at ~4 ms.

**The upper lines must NOT go into `$prompt` either.** tcsh does interpret
`\n` in a prompt, but it draws it as `ESC[80G<2 spaces>CR` -- padding the row
until the terminal autowraps, a SOFT wrap. tmux re-wraps soft-wrapped rows when
a pane's width changes (zoom, split, resize), as does every terminal that
reflows on resize (WezTerm, kitty, VTE, Windows Terminal), so the prompt lines
merged into one row (`~/proj ... ❯`) and scrambled on unzoom. Minimal repro on
a private tmux socket: `set prompt = "AAA\nBBB> "`, then `tmux capture-pane -J`
shows `AAA ... BBB>` joined. bash is unaffected (a PS1 newline is a real LF).

So `prompt-markers` SPLITS the render: every line but the last is printed on
stderr as real output (hard line ends; the precmd's command substitution
captures stdout only), and only the last line becomes `$prompt`. tcsh redraws
only `$prompt` (Ctrl-L, completion lists), so the helper also caches the upper
lines in `$LOADOUT_TCSH_PROMPT_CACHE` (one file per tty in the private runtime
dir) and Ctrl-L is bound (`bindkey -c`) to `helpers/prompt-redraw`, which clears
and reprints them before tcsh redraws the prompt and the typed input. Verified
on tcsh 6.24 and EL8's 6.20. Gates: `tests/env-tcsh-starship` (helper split and
the exact bytes the terminal receives: CRLF, no `ESC[80G` padding) and
`tests/env-tcsh-prompt-resize` (T2: zoom on a private tmux server, Ctrl-L).

**Locale matters:** without a UTF-8 locale tcsh drops the first byte of every
multi-byte glyph in the prompt (`\xee\x82\xa0` renders as `\x82\xa0`). Not a
config bug, but tests must pin `LANG` or they compare garbage.

## 5d. tcsh drops astral (4-byte) glyphs from the prompt -- the python snake

The `$python` module's `🐍` is U+1F40D, a 4-byte UTF-8 sequence. Measured on a
bare `set prompt` with the rc file's bytes verified by `od`:

| glyph | UTF-8 locale (`C.utf8`, `en_US.utf8`) | `C` / no locale vars |
|---|---|---|
| `🐍` U+1F40D (4 bytes) | **dropped** | preserved |
| `😀` U+1F600 (4 bytes) | **dropped** (left a NUL in one run) | preserved |
| `☀` U+2600 (3 bytes) | preserved | preserved |
| `\ue0a0` U+E0A0 (3 bytes) | preserved | preserved |

So with a normal UTF-8 environment tcsh renders `v3.14.8` with no snake; it is
**astral characters**, not multibyte in general, and it is tcsh's prompt code
(the bytes reach it intact -- the same bytes print correctly outside a prompt,
and the helper's output is byte-perfect under `od`).

Practical consequence: the snake is not obtainable there, and a bare `v3.14.8`
says nothing to a new user. The helper therefore substitutes a BMP label:

```sh
-e 's/\xf0\x9f\x90\x8d/python /g'    # 🐍 -> "python "
```

so tcsh shows `python v3.14.8`. The substitution cannot be avoided by passing
the emoji through differently -- `%{ %}`, a variable and a command substitution
were all tried and all dropped it; only a non-UTF-8 locale preserves astral
characters, which would break i18n for the whole shell. bash/zsh keep the real
emoji.

`tests/env-tcsh-starship` ties the two together: it reads `[python] symbol`
from the config, encodes it to its bytes, and requires exactly that `s/…/`
rewrite in the helper -- and it asserts the DISPLAYED prompt for a repo
containing a `.py` file, so the label is covered end to end.

Note also that `tests/env-tcsh-starship`'s exact-match fixture is a repo with
NO python file, so `$python` does not fire there at all -- the snake is absent
from that test by construction, independently of this limitation. That fixture
pins `LANG` to a UTF-8 locale, which is what real sessions have.

## 6. Other measured details worth keeping

- **`starship init <shell>` does not export `STARSHIP_SHELL` for bash or zsh**
  (`grep -c` -> 0 and 1 respectively; zsh's own line 89 does
  `export STARSHIP_SHELL="zsh"`). Only tcsh's init does, and only with
  `--print-full-init`.
- **A custom module with no `when` key renders NOTHING.** The schema default
  is `when = false`, so every `[custom.*]` in our configs carries an explicit
  `when`. This looks exactly like "the module is broken" and cost real time.
- **`shell = [...]` on a custom module does work** (`VecOr_string`: a string or
  a list). It just cannot be set globally.
- **`starship module <name>`** prints one module in isolation — the fastest way
  to debug a single module without a shell session.
- **`STARSHIP_LOG=trace starship prompt`** shows config parsing and per-module
  timing.
