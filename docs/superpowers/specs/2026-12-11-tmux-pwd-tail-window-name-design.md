# Design: rename tmux window to pwd tail on Prefix+Ctrl-n

Date: 2026-12-11
Status: design (approach A approved), implemented 2026-12-11; Tier 1 verified, Tier 3 pending the next release gate

## Intent

The user wants a fast way to name the current tmux window after the
directory they are working in. Typing a name by hand is slow and error
prone. One key chord should do it.

Workflow constraint from the user: prototype the feature in the personal
tmux config first. Only when it works, move it into `env-tmux` in EL
(Engineering Loadout). The personal layer is `~/.config/tmux/tmux-user.conf`.
The EL source tree is `envs/tmux/`.

## Goals

- `Prefix+Ctrl-n` renames the current window to the tail of the active
  pane's `pane_current_path`.
- Here `<leader>` is the tmux prefix, `Ctrl-\` (set in
  `envs/tmux/tmux-global.conf`).
- The name must stick. A later pane command change must not overwrite it.
- Edge cases: `/` stays `/`. `/home/mylesp` becomes `mylesp`.
  `/home/mylesp/tmux` becomes `tmux`.

## Non-goals

- No edit prompt. The user asked for an immediate rename, not a prompt
  they then confirm.
- No automatic rename on every `cd`. The rename happens only on the key.
- No session rename, and no rename of other windows.
- No global `automatic-rename off`. Only the renamed window opts out,
  through tmux's own manual-rename behaviour.

## Constraints

- The shared tmux server on the default socket hosts live sessions.
  Testing must use a private socket (`tmux -L <scratch> ...`) and must
  never kill the default server.
- The installed `~/.config/tmux/plugins/` tree is read-only and
  loadout-managed. The prototype must not need a plugin.
- EL requires tmux 3.8 for its themes and bundles tmux 3.8. The chosen
  format modifier exists there.

## Approaches

### A. Pure tmux format, one bind line (picked)

```tmux
bind-key C-n rename-window '#{b:pane_current_path}'
```

`#{b:...}` is tmux's basename format modifier. Verified on tmux 3.8a
against a scratch server: `/home/mylesp` gives `mylesp`, `/` gives `/`.
`rename-window` also turns off `automatic-rename` for that window
(verified: a scratch window went from `auto=1` to `auto=0`), so the
name sticks with no extra option.

Trade-off: it relies on format expansion of the `rename-window`
argument when the key fires. That expansion was verified from the CLI;
the bound-key path must be verified in the prototype test. If it does
not expand there, fall back to approach B before shipping anything.

### B. Helper script under `scripts/` (not picked)

A small script like `scripts/tmux-3col-layout.sh`, bound with
`run-shell`, computing the basename itself. Stronger for odd paths and
directly testable. But it adds a new shipped file for a one-format job.

### C. `command-prompt` prefilled with the tail (dropped)

Lets the user edit the name before confirming. That adds an Enter press
every time. The user did not ask for editing, so this works against the
intent.

## Decided behaviour

User picked approach A on 2026-12-11. Behaviour details are the
builder's calls, stated here so the user can correct them:

- Active pane, current window only. No prompt. No `~` substitution.
- A manual rename sticks because tmux disables automatic rename for
  that window itself. No extra `set-window-option` line.
- `Prefix+Ctrl-n` is free. No existing prefix-table `C-n` binding was
  found in `tmux-global.conf` or the personal layer. `Prefix+Ctrl-s`
  and `Prefix+Ctrl-r` already belong to tmux-persist save/restore.

## Delivery steps (left to the plan)

1. Add the one bind line to the personal layer,
   `~/.config/tmux/tmux-user.conf`.
2. Test on a scratch server with an attached client: fire the real key,
   check the window name and that automatic rename is off. Cover a
   normal path and `/`. Never touch the default server.
3. When the prototype passes, move the line into EL
   `envs/tmux/tmux-global.conf` (the managed layer, next to the other
   prefix bindings), so a fresh install gets it. Remove the prototype
   line from the personal layer at that point, so the shipped line is
   the only copy and cannot drift from it.
4. Document the binding in `docs/TMUX.md` with the other prefix keys.
   Follow the EL commit rule: sync every cold-start doc the change
   touches before any commit. No commit is made unless the user asks.
5. Run the EL gates that cover `env-tmux` (timed, per the EL timing
   requirement) and record the outcome.

## Open risks

- Format expansion in the bound-key context differs from the CLI
  context. The prototype test settles this before anything ships.
- A pane whose `pane_current_path` is stale (a program that never
  reports cwd) renames to that stale tail. Accepted: it matches what
  the status line would show for the same format.
