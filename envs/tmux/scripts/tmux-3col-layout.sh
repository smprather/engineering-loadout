#!/bin/bash
# 3-column layout: left panes | active pane (full height) | right panes
# If total panes is even, bottom-right pane gets 2x height.
#
# Modes:
#   (default)        layout 6 -- active pane centered; the other panes split
#                    across the full-height left and right columns.
#                    Column widths 30/40/30.
#   --left-last, 7   layout 7 -- active pane centered, the previously active
#                    pane (the 2nd most recently used, tmux's pane_last)
#                    alone in the full-height left column, and ALL remaining
#                    panes stacked down the right column. Widths 35/35/30.
#
# This runs on a keypress, so it starts as few processes as it can: one tmux
# call to read everything, one to change everything, and no subshells.

MODE=classic
case "${1:-}" in
    "")            MODE=classic   ;;
    --left-last|7) MODE=left-last ;;
    *)
        tmux display-message "3col layout: unknown mode '$1'"
        exit 0
        ;;
esac

# Snapshot the pane list once: pane ids in window pane-list order, plus
# whichever pane carries pane_last. tmux remembers exactly ONE previous pane
# per window and marks it with pane_last, so the active pane is the most
# recently used and pane_last is the 2nd most recently used -- which is what
# layout 7 wants on the left. pane_last is 0 on every pane in a window built
# from `split-window -d` splits, where the active pane never changed.
panes=()
last_pane=""
active=""
while read -r id is_last is_active W H; do
    panes+=("$id")
    [[ "$is_last" == 1 ]] && last_pane="$id"
    [[ "$is_active" == 1 ]] && active="$id"
    size="$W $H"      # read clears W and H at the end of the list
done < <(tmux list-panes -F '#{pane_id} #{pane_last} #{pane_active} #{window_width} #{window_height}')
read -r W H <<<"$size"
n=${#panes[@]}

if (( n < 3 )); then
    tmux display-message "Need at least 3 panes for 3-column layout"
    exit 0
fi

# Move a pane to a given index in the window's pane list. tmux select-layout
# assigns panes to layout cells positionally (pane list order maps to
# depth-first cell order), and swap-pane trades the two panes' positions in
# that list, so swap and mirror the same exchange in "panes". The swaps are
# collected in "changes" and run together with the new layout.
changes=()
move_to_index() {
    local want=$1 idx=$2 i
    [[ -z "$want" ]] && return
    [[ "${panes[$idx]}" == "$want" ]] && return
    for (( i=0; i<n; i++ )); do
        [[ "${panes[$i]}" == "$want" ]] && break
    done
    changes+=(swap-pane -d -s "$want" -t "${panes[$idx]}" ';')
    panes[$i]="${panes[$idx]}"
    panes[$idx]="$want"
}

# Panes per side column.
if [[ "$MODE" == left-last ]]; then
    n_left=1
    n_right=$(( n - 2 ))
else
    n_right=$(( (n - 1) / 2 ))
    n_left=$(( n - 1 - n_right ))
fi

# Column widths.
usable_w=$(( W - 2 ))  # 2 column separators
if [[ "$MODE" == left-last ]]; then
    # 35/35/30: the two single panes take the first two slices, the stack the rest.
    left_w=$(( usable_w * 35 / 100 ))
    center_w=$(( usable_w * 35 / 100 ))
    right_w=$(( usable_w - left_w - center_w ))
else
    # 30/40/30: center 40%, sides split the rest.
    center_w=$(( usable_w * 40 / 100 ))
    side_w=$(( usable_w - center_w ))
    left_w=$(( side_w / 2 ))
    right_w=$(( side_w - left_w ))
fi

# Even total? Bottom-right pane gets 2x height
double_last=$(( n % 2 == 0 ? 1 : 0 ))

# Check the fit BEFORE swapping anything, so a refusal leaves the panes alone.
# A column of k panes needs k rows plus k-1 borders, one more if doubled.
if (( left_w < 1 || center_w < 1 || right_w < 1 ||
      H < 2 * n_left - 1 || H < 2 * n_right - 1 + double_last )); then
    tmux display-message "3col layout: $n panes do not fit in ${W}x${H}"
    exit 0
fi

if [[ "$MODE" == left-last ]]; then
    # Left column: the 2nd most recently used pane, alone and full height.
    # Fall back to the first non-active pane when no pane_last is recorded.
    left_pane="$last_pane"
    [[ "$left_pane" == "$active" ]] && left_pane=""
    if [[ -z "$left_pane" ]]; then
        for (( i=0; i<n; i++ )); do
            [[ "${panes[$i]}" != "$active" ]] && left_pane="${panes[$i]}" && break
        done
    fi
    move_to_index "$left_pane" 0
    move_to_index "$active"    1
else
    move_to_index "$active" "$n_left"
fi

left_x=0
center_x=$(( left_w + 1 ))
right_x=$(( center_x + center_w + 1 ))

# Build a vertical column layout spec, in "spec".
# Args: col_width col_x n_panes double_last start_pane_num
build_col() {
    local cw=$1 cx=$2 np=$3 dbl=$4 sp=$5

    if (( np == 1 )); then
        spec="${cw}x${H},${cx},0,${sp}"
        return
    fi

    local seps=$(( np - 1 ))
    local uh=$(( H - seps ))
    local slots=$np
    (( dbl )) && slots=$(( np + 1 ))
    local unit=$(( uh / slots ))
    local leftover=$(( uh - unit * slots ))

    local result="${cw}x${H},${cx},0["
    local y=0
    for (( i=0; i<np; i++ )); do
        (( i > 0 )) && result+=","
        local ph=$unit
        if (( i == np - 1 )); then
            (( dbl )) && ph=$(( unit * 2 + leftover )) || ph=$(( unit + leftover ))
        fi
        result+="${cw}x${ph},${cx},${y},$(( sp + i ))"
        y=$(( y + ph + 1 ))
    done
    result+="]"
    spec="$result"
}

build_col $left_w $left_x $n_left 0 0
left_spec="$spec"
center_spec="${center_w}x${H},${center_x},0,${n_left}"
build_col $right_w $right_x $n_right $double_last $(( n_left + 1 ))
right_spec="$spec"

layout="${W}x${H},0,0{${left_spec},${center_spec},${right_spec}}"

# Compute tmux layout checksum (required for select-layout)
csum=0
for (( i=0; i<${#layout}; i++ )); do
    printf -v ch '%d' "'${layout:$i:1}"
    csum=$(( (csum >> 1) + ((csum & 1) << 15) + ch ))
    csum=$(( csum & 0xFFFF ))
done

printf -v csum '%04x' "$csum"
tmux "${changes[@]}" select-layout "${csum},${layout}" ';' select-pane -t "$active"

