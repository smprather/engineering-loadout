# Tmux pwd-tail window name Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `Prefix+Ctrl-n` renames the current tmux window to the tail of the active pane's `pane_current_path`, prototyped in the personal layer first and then shipped in EL `env-tmux`.

**Architecture:** One bind line using tmux's basename format modifier (`#{b:pane_current_path}`) calls `rename-window`. `rename-window` itself disables `automatic-rename` for that window, so the name sticks with no extra option and no helper script. Task 1 proves the bound key expands the format in the personal layer on a scratch server. Task 2 moves the identical line into the managed layer, deletes the personal copy, pins it with the existing env-tmux install test, and documents it.

**Tech Stack:** tmux 3.8a (local binary, scratch socket only), bash, Python 3 stdlib `pty` for the key-firing probe (throwaway, under `/tmp`, not shipped).

**Spec:** `docs/superpowers/specs/2026-12-11-tmux-pwd-tail-window-name-design.md`

## Global Constraints

- Prototype first in `~/.config/tmux/tmux-user.conf`; move into EL only when the scratch test passes. No EL edit before Task 1 passes.
- Testing uses a private socket only (`tmux -L elpwdprobe ...`). Never `kill-server`, `killall tmux`, or `pkill tmux` against the default socket; it hosts live sessions.
- The installed `~/.config/tmux/plugins/` tree is read-only and loadout-managed. No plugin is needed or added.
- tmux floor is 3.8 (EL themes require it and EL bundles 3.8); `#{b:...}` is verified on 3.8a.
- No edit prompt, no session rename, no global `automatic-rename off`.
- Every non-trivial EL test run is timed (`time`) and its row lands in `~/.cache/engineering-loadout/ci-runtimes.tsv` through the test harness; do not hand-edit `assurance/release-timings.tsv` for this change.
- No git commit unless the user asks for one in this session. The plan's commit steps run only under that condition.
- Files use spaces, never tabs (2-space indent in Markdown lists).

## Review Focus

Most likely to bite, most first; each is pinned by a test in its owning task:

1. **Format expands from CLI but not from the bound key** -- the window would be literally named `#{b:pane_current_path}`. Pinned by Task 1, Step 2/4: the probe fires the real prefix+`C-n` keystrokes through an attached pty client and asserts the expanded name.
2. **Root path `/`** -- a basename that expands to empty would blank or error the rename. Pinned by Task 1 probe case `c=/` expecting window name `/` (verified format output on 3.8a: `b=[/]`).
3. **Path with a space** -- a split argument would rename to the first word only. Pinned by Task 1 probe case `-c '/tmp/a b'` expecting `a b`.
4. **Wrong window renamed** -- a multi-window server must rename only the current window, from the active pane. Pinned by Task 1 probe case with a second window in a different directory, asserting the second window's name is unchanged.
5. **Name not sticking** -- if `automatic-rename` stayed on, the next pane command would overwrite the name. Pinned by Task 1 probe asserting `automatic-rename=0` after the rename, and by the Task 2 install test sourcing the shipped global layer without error.

---

### Task 1: Prototype in the personal layer and prove the bound key

**Files:**
- Modify: `~/.config/tmux/tmux-user.conf` (append one comment block + one bind line at end of file)
- Create (throwaway, not shipped): `/tmp/el-tmux-pwd-tail-probe.py`
- Test: `/tmp/el-tmux-pwd-tail-probe.py` against `tmux -L elpwdprobe`

**Interfaces:**
- Consumes: design doc behaviour -- active pane, current window only, literal basename, `/` stays `/`.
- Produces: the exact bind line `bind-key C-n rename-window '#{b:pane_current_path}'` proven in bound-key context. Task 2 copies this line verbatim; do not retype a variant.

- [ ] **Step 1: Write the failing probe**

The probe extracts every line matching `bind-key C-n rename-window` from
`~/.config/tmux/tmux-user.conf` (none today, so the minimal conf binds
nothing and the key must do nothing). It writes `/tmp/el-min.conf`
containing only `set -g prefix 'C-\'`, `unbind C-b`,
`bind 'C-\' send-prefix`, plus the extracted lines. For each case it
starts `tmux -L elpwdprobe -f /tmp/el-min.conf new-session -d -s probe
-c <dir>`, attaches a real client through a pty (`TERM=xterm-256color`,
`tmux -L elpwdprobe attach -t probe`), sends bytes `0x1c` then `0x0e`,
waits 0.5 s, detaches, then asserts via
`tmux -L elpwdprobe list-windows -t probe -F '#{window_name} #{automatic-rename}'`.
Cases: `-c /home/mylesp/tmux-path-store` expects `tmux-path-store`;
`-c /` expects `/`; `-c '/tmp/a b'` expects `a b`. The multi-window case
adds a second window (`new-window -c /tmp`) before firing the key in
window 1 and asserts window 2's name is unchanged. A `finally` block runs
only `tmux -L elpwdprobe kill-server`; the probe refuses any socket name
equal to `default`. The probe takes the conf path as `argv[1]` so Task 2
can point it at the EL global layer's extracted line.

- [ ] **Step 2: Run the probe and the baseline parse check; expect failure**

Run: `time python3 /tmp/el-tmux-pwd-tail-probe.py ~/.config/tmux/tmux-user.conf`
Expected: FAIL. Windows keep their default names because no `C-n` bind
exists yet. This failure is the specification. In the same step, record
the baseline: `tmux -L elpwdprobe -f ~/.config/tmux/tmux.conf start-server`
then `tmux -L elpwdprobe list-keys -T prefix C-n` (expect no match) and
note any pre-existing `source-file` errors from the personal layer (the
`disable-backoff` line is the known candidate on an unpatched binary).
Kill only the scratch server afterwards.

- [ ] **Step 3: Add the bind line to the personal layer**

Append to `~/.config/tmux/tmux-user.conf`, after the last existing block:

```tmux
# --- rename window to pwd tail (Prefix+Ctrl-n) --------------------------------
# Renames the current window to the tail of the active pane's path, e.g.
# /home/mylesp/tmux -> tmux and / -> /. rename-window turns off
# automatic-rename for that window, so the name sticks.
bind-key C-n rename-window '#{b:pane_current_path}'
```

- [ ] **Step 4: Re-run the probe; expect pass**

Run: `time python3 /tmp/el-tmux-pwd-tail-probe.py ~/.config/tmux/tmux-user.conf`
Expected: PASS on all cases (normal tail, `/`, path with a space,
second window untouched, `automatic-rename=0` after rename). If the name
comes out as the literal `#{b:pane_current_path}`, STOP: do not ship,
and fall back to the design's approach B (helper script) as a new
decision for the user.

- [ ] **Step 5: Confirm the full personal chain parses with the bind**

Run: `tmux -L elpwdprobe -f ~/.config/tmux/tmux.conf start-server`
then `tmux -L elpwdprobe list-keys -T prefix C-n`.
Expected: one binding whose command is `rename-window` with the basename
format, and no new `source-file` errors beyond the Step 2 baseline.
Kill only the scratch server (`tmux -L elpwdprobe kill-server`).

- [ ] **Step 6: Commit (only if the user asks)**

No commit: `~/.config/tmux` is not a git repository. Nothing to commit
for this task.

### Task 2: Move the line into EL `env-tmux` and pin it

**Files:**
- Modify: `engineering-loadout/envs/tmux/tmux-global.conf` (one bind line + comment, beside the other prefix bindings after the `r` reload bind at line 36)
- Modify: `engineering-loadout/docs/TMUX.md` (one row in the binding table)
- Modify: `engineering-loadout/tests/install-env-tmux-nvim-layers` (one grep assertion beside the existing bind grep at line 236)
- Modify: `~/.config/tmux/tmux-user.conf` (remove the Task 1 block)
- Test: `engineering-loadout/tests/install-env-tmux-nvim-layers`, `engineering-loadout/tests/tmux-managed-hook-names`, and the Task 1 probe pointed at the EL global layer

**Interfaces:**
- Consumes: Task 1's proven line, verbatim: `bind-key C-n rename-window '#{b:pane_current_path}'`.
- Produces: shipped managed-layer binding. A reinstall of `env-tmux` installs it read-only into `~/.config/tmux/tmux-global.conf`; the personal copy no longer exists.

- [ ] **Step 1: Add the failing assertion to the install test**

Beside the existing assertions in
`engineering-loadout/tests/install-env-tmux-nvim-layers` (after the
line 236 `bind-key 7` grep), add:

```bash
grep -qF "bind-key C-n rename-window '#{b:pane_current_path}'" "$tmux_dir/tmux-global.conf" \
    || fail "Prefix+Ctrl-n rename-window-to-pwd-tail bind not in tmux global layer"
```

Run: `time tests/install-env-tmux-nvim-layers` (from `engineering-loadout/`)
Expected: FAIL with that message, because the shipped layer has no such line yet.

- [ ] **Step 2: Add the bind line to the managed layer**

In `engineering-loadout/envs/tmux/tmux-global.conf`, directly after the
`bind-key r ... source-file` line (line 36), add:

```tmux
# Prefix+Ctrl-n: name the current window after the active pane's directory
# tail (/home/mylesp/tmux -> tmux, / -> /). rename-window disables
# automatic-rename for that window, so the name sticks.
bind-key C-n rename-window '#{b:pane_current_path}'
```

- [ ] **Step 3: Re-run the probe against the EL line**

Run: `time python3 /tmp/el-tmux-pwd-tail-probe.py engineering-loadout/envs/tmux/tmux-global.conf`
Expected: PASS on all Task 1 cases. This proves the shipped text, not
just the personal copy, expands correctly from the bound key.

- [ ] **Step 4: Remove the personal prototype block**

Delete the Task 1 block (comment + bind line) from
`~/.config/tmux/tmux-user.conf`, restoring that file to its pre-task
content. One shipped copy remains, in the managed layer.

- [ ] **Step 5: Document the binding**

Add one row to the binding table at the top of
`engineering-loadout/docs/TMUX.md`, after the `Prefix+r` row:

```markdown
| `Prefix+Ctrl-n` | Rename current window to tail of active pane's path |
```

Per the EL commit rule in `AGENTS.md`, grep `README.md`, `AGENTS.md`, and
`.github/copilot-instructions.md` for the binding table or `Prefix+r`
mentions that enumerate tmux keys; update any that list keys but omit
this one. If none enumerate keys, no other doc changes.

- [ ] **Step 6: Run the EL gates for this change**

Run, from `engineering-loadout/`, timed:
`time tests/install-env-tmux-nvim-layers` and
`time tests/tmux-managed-hook-names`.
Expected: both PASS. The install test installs `env-tmux` into a temp
root, sources the shipped global layer on its own scratch socket, and
checks the layer is refreshed read-only on reinstall; the new grep
assertion pins the bind line in the installed managed file. Then run
`time tests/run-all --fast` if time budget allows and report honestly
which gates ran. Do not pipe any run through `| head` (run-all warns it
kills verdict recording); redirect to a file and read the file.

- [ ] **Step 7: Report and stop before any commit**

Summarise: prototype result, shipped line location, docs row, and each
gate's actual output. Leave all changes uncommitted for the user's
review. If the user then asks for a commit, follow the EL commit rule
(sync cold-start docs first) and use a conventional message such as
`feat(env-tmux): Prefix+Ctrl-n renames window to pwd tail`.

---

## Self-review notes

- Spec coverage: prototype-first workflow (Task 1 before any EL edit),
  scratch-only testing (both tasks), `/` and space and multi-window cases
  (probe cases), stickiness via `automatic-rename=0` (probe assertion),
  managed-layer destination and personal-copy removal (Task 2 Steps 2/4),
  `TMUX.md` row and doc-sync rule (Task 2 Step 5), timed gates (Task 2
  Step 6). Fallback to approach B if bound-key expansion fails is Task 1
  Step 4's STOP rule, matching the spec's open risk.
- Review Focus items 1-5 map to probe cases and assertions in Tasks 1-2
  as listed there; none is left untested.
- The only text copied between tasks is the one bind line, fixed verbatim
  in both tasks and in the test's grep, so no naming drift is possible.
