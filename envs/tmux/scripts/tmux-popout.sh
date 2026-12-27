#!/bin/bash
# tmux-popout.sh  (helper; bind manually if wanted, e.g. prefix + C-o)
#
# Open a NEW window of shells that inherit the active pane's launch-time state
# (cwd + exported environment), then apply the 3-column layout (prefix+6).
# The active pane STAYS PUT -- nothing is broken out or moved.
#
# State copy reads cwd from tmux and exported env from /proc/<pane_pid>/environ;
# the new shells are `bash --norc`. The source pane is not touched.
#
# --capture-state additionally clones the source shell's FULL state (prompt,
# aliases, functions) by typing a shell_state_export command into it (source
# shell-state-export.sh there first). Ctrl-C is sent before it, so a half-typed
# command line is DISCARDED, never submitted. Skipped unless the pane's own bash
# is in the foreground, outside copy mode and the alternate screen.
set -euo pipefail

NPANES=5           # total shells in the pop-out window
CAPTURE_STATE=0
case "${1:-}" in
    "")              ;;
    --capture-state) CAPTURE_STATE=1 ;;
    *) tmux display-message "pop-out: unknown argument '$1'"; exit 0 ;;
esac

# --- source pane (left untouched) --------------------------------------------
src_pane=$(tmux display-message -p '#{pane_id}')
src_pid=$(tmux display-message -p '#{pane_pid}')
src_cwd=$(tmux display-message -p '#{pane_current_path}')
src_win_name=$(tmux display-message -p '#{window_name}')

# --- optionally snapshot the source shell's full interactive state -----------
# shell_state_export must run INSIDE the source pane -- its aliases/functions/
# DEBUG-trap live in that shell's memory, unreadable from /proc. We inject it
# with send-keys, hidden behind the alternate screen buffer (1049h/1049l) so the
# pane shows nothing, with a leading space to keep it out of history. An atomic
# rename signals "snapshot ready". If the pane isn't at a bash prompt, or
# shell_state_export isn't defined there, no file lands and we fall back.
# Ctrl-C first: readline then drops the pending line instead of running it.
snap=""
# Foreground process group of the pane's tty (field 8 of stat; the fields are
# counted after the parenthesised command name). Equal to the pane's own pid
# only when no child job is running.
tpgid=""
if stat=$(cat "/proc/$src_pid/stat" 2>/dev/null); then
    read -r _ _ _ _ _ tpgid _ <<<"${stat##*) }"
fi
if (( CAPTURE_STATE )) && [[ "$tpgid" == "$src_pid" ]] && \
   [[ "$(tmux display-message -p -t "$src_pane" '#{pane_current_command} #{pane_in_mode} #{alternate_on}')" == "bash 0 0" ]]; then
    snap_dir=$(mktemp -d "${TMPDIR:-/tmp}/tmux-popout.XXXXXX")
    snap="$snap_dir/snapshot.rc"
    printf -v snap_part_q '%q' "${snap}.part"
    printf -v snap_q '%q' "$snap"
    inj=" printf '\\033[?1049h'; shell_state_export $snap_part_q >/dev/null 2>&1 && mv -f $snap_part_q $snap_q; printf '\\033[?1049l'"
    tmux send-keys -t "$src_pane" C-c
    sleep 0.2
    tmux send-keys -t "$src_pane" -l "$inj"
    tmux send-keys -t "$src_pane" Enter
    # Wait up to ~2s for the atomic rename; otherwise fall back to --norc.
    for _ in $(seq 1 40); do [[ -f "$snap" ]] && break; sleep 0.05; done
    if [[ ! -f "$snap" ]]; then
        rm -f "${snap}.part"
        rmdir "$snap_dir" 2>/dev/null || true
        snap=""
    fi
fi

if [[ -n "$snap" ]]; then
    shell_cmd=(bash --rcfile "$snap")   # full-state clone
else
    shell_cmd=(bash --norc)             # fast, env+cwd only
fi

# --- hand the exported environment to the new shells -------------------------
# NOT as `-e` arguments: tmux refuses a command over about 16 KB. Each shell
# gets its own NUL-separated file (0600, in a 0700 mktemp dir), which it reads
# and removes; no value is ever parsed by a shell. `env` also carries names that
# are not identifiers (exported functions). tmux's own vars are skipped (the new
# panes must get correct ones from the server), as are bash's startup ones.
env_dir=$(mktemp -d "${TMPDIR:-/tmp}/tmux-popout-env.XXXXXX")
env_files=()
trap 'if (( $? )); then rm -rf -- "$env_dir"; fi' EXIT
for (( i=0; i<NPANES; i++ )); do
    f=$(mktemp "$env_dir/env.XXXXXX")
    env_files+=("$f")
    if [[ -r "/proc/$src_pid/environ" ]]; then
        while IFS= read -r -d '' kv; do
            case "$kv" in
                TMUX=*|TMUX_PANE=*|SHLVL=*|_=*) continue ;;
                *=*) printf '%s\0' "$kv" ;;
            esac
        done < "/proc/$src_pid/environ" >"$f"
    fi
done
# shellcheck disable=SC2016
loader='f=$1; shift; vars=()
while IFS= read -r -d "" v; do vars+=("$v"); done <"$f"
rm -f -- "$f"; rmdir -- "${f%/*}" 2>/dev/null
exec env -- "${vars[@]}" "$@"'
load=(bash --norc --noprofile -c "$loader" popout-env)

# --- build the pop-out window ------------------------------------------------
# First shell = new window (no -d: switch to it). Rest are splits (-d: keep the
# first pane active so the layout formatter centers it).
first=$(tmux new-window -P -F '#{pane_id}' -n "$src_win_name" -c "$src_cwd" "${load[@]}" "${env_files[0]}" "${shell_cmd[@]}")
new_win=$(tmux display-message -p -t "$first" '#{window_id}')
# Keep the launcher's name: without this, automatic-rename resets it to "bash".
tmux set -w -t "$new_win" automatic-rename off
new_panes=("$first")
for (( i=1; i<NPANES; i++ )); do
    p=$(tmux split-window -d -P -F '#{pane_id}' -t "$first" -c "$src_cwd" "${load[@]}" "${env_files[i]}" "${shell_cmd[@]}")
    new_panes+=("$p")
done

# --- 3-column layout, centered on the first pane -----------------------------
# The formatter keys off $TMUX_PANE; ours still points at the (untouched)
# source pane, so override it to a pane in the new window.
tmux select-pane -t "$first"
TMUX_PANE="$first" bash ~/.config/tmux/scripts/tmux-3col-layout.sh

# --- persist reverse-state (window-scoped; dies with the window) -------------
tmux set -w -t "$new_win" @popout_src_pane  "$src_pane"
tmux set -w -t "$new_win" @popout_new_panes "${new_panes[*]}"
tmux set -w -t "$new_win" @popout_snap      "$snap"   # temp rcfile to clean up on pop-in
