#!/bin/sh
# mate-terminal launcher -- loadout shanghai bundle.
# Composed of: XDG/GSETTINGS header + build/gui-wrapper-env.sh + build/gtk3-launcher-env.sh.
# To regenerate: re-run this composition (header below) after fragment changes.
#
# Resolves the loadout install prefix from the installed path so
# the bundled gsettings schemas are discoverable, and forces the keyfile
# GSettings backend so no running dconf-service or session bus is needed.

# Follow a symlink to this launcher (~/bin/x -> <prefix>/bin/x).
_self=$0
[ -L "$_self" ] && _self=$(readlink -f -- "$_self")
prefix=$(CDPATH= cd -- "$(dirname -- "$_self")/.." && pwd -P)
export XDG_DATA_DIRS="$prefix/share:${XDG_DATA_DIRS:-/usr/local/share:/usr/share}"

# build/gui-wrapper-env.sh -- shared env-adaptation block for GUI wrappers.
#
# Build scripts inline this file into their wrapper heredocs (cat it in; the
# installed wrapper must stay a self-contained script with no repo runtime
# dependency). Inlining keeps one source of truth for a block every GUI
# launcher needs.
#
# The problem it solves (derived from three shipped regressions, all masked on
# EL8 build boxes): loadout bundles GUI client libs (gui_libs) + Mesa vendor
# side (mesa3d_libs) for headless farm nodes that have NO GL/GUI stack. On
# hosts that DO have their own GL stack, unconditionally pointing the loader
# at the loadout lib64 area shadows host libs with EL8-era copies and breaks
# both the GUI and every child it spawns (flatpak: undefined symbol
# g_once_init_leave_pointer from EL8 glib 2.56; host grep vs old bundled
# libpcre2; pages of fontconfig parse errors from bundled 2.13 reading newer
# hosts' configs). Universal-host rule (see AGENTS.md): the HOST copy wins
# wherever the host can supply the soname; loadout libs step in only when the
# host cannot.
#
# Env-driven adaptation knobs (all optional; defaults are probes):
#   LOADOUT_GUI_HOST_GL=auto|1|0
#       auto (default): probe ldconfig for host libEGL.so.1; GL present means
#       the host stack owns GL -> NO lib64 export at all (children inherit a
#       clean environment). 1: assume host GL (same, skip the probe). 0: force
#       the loadout Mesa/GLVND fallback even if the host has GL (farm nodes,
#       or a broken host stack you want to bypass).
#   LOADOUT_GUI_HOST_FONTCONFIG=auto|0|<abs-path>
#       auto (default): if the host provides libfontconfig.so.1, LD_PRELOAD it
#       so the host lib+config pair stays version-consistent (the bundled EL8
#       2.13 cannot parse newer hosts' /etc/fonts and warns/errors on every
#       launch). LD_PRELOAD pins exactly this SONAME -- nothing else is
#       shadowed. 0: never preload (bundled copy via RUNPATH serves). An
#       absolute path: preload exactly that file.
#   LOADOUT_GUI_LIB64=<dir>
#       Overrides the loadout lib64 location probed from the wrapper's prefix
#       (rare; for split-prefix layouts where lib64 is not <prefix>/lib64).
#
# The host-fontconfig preload would also follow the app into its CHILDREN:
# terminals hand it to tmux, shells and bsub jobs, and every spawned tool then
# loads the host fontconfig whether it wants to or not. The block therefore
# preloads libloadout-preload-restore.so (shipped by gui_libs) FIRST and
# records the caller's LD_PRELOAD in LOADOUT_CALLER_LD_PRELOAD (set, possibly
# empty) or LOADOUT_CALLER_LD_PRELOAD_UNSET. That shim's constructor runs
# after ld.so has mapped every preload but before main(), and restores the
# caller's value there -- exec'd children get the caller's environment back,
# while the wrapped process keeps the already-bound host fontconfig. Children
# also never see the two LOADOUT_CALLER_* variables (the constructor unsets
# them). LOADOUT_GUI_HOST_FONTCONFIG=0 exports nothing at all.
#
# LD_PRELOAD is a space- or colon-separated list with no quoting, so a shim
# path containing either separator cannot be expressed at all. The block then
# keeps the old pin-without-restore path (children inherit it) rather than
# emitting an unloadable entry that would print ld.so warnings on every launch.
# A caller-supplied LOADOUT_GUI_LIB64 with a space takes the same fallback.
#
# RPATH note: binaries carry RUNPATH (patchelf default), and LD_LIBRARY_PATH
# outranks RUNPATH in the loader -- so direct exec of the real binary still
# resolves everything via its baked RUNPATH, while this block can override
# resolution per-host without rebuilds. NEVER --force-rpath these payloads;
# that would invert the precedence and remove the escape hatch.
#
# Caller contract: the wrapper must have set $prefix (install root) before
# inlining this block. All exports are additive; caller-set values (including
# pre-set LD_LIBRARY_PATH/LD_PRELOAD/LIBGL_DRIVERS_PATH) are always preserved.

# ---- ldconfig lookup (shared by both probes) --------------------------------
# PATH first; Debian/Ubuntu keep it in /sbin, which is not on a user's PATH.
_ldconfig=$(command -v ldconfig 2>/dev/null) || _ldconfig=
if [ -z "$_ldconfig" ]; then
  for _cand in /sbin/ldconfig /usr/sbin/ldconfig; do
    if [ -x "$_cand" ]; then _ldconfig="$_cand"; break; fi
  done
  unset _cand
fi

# ---- host GL probe + loadout Mesa/GLVND fallback (platform-conditioned) ----
if [ "${LOADOUT_GUI_HOST_GL:-auto}" = "auto" ]; then
  if [ -n "$_ldconfig" ] \
     && ! "$_ldconfig" -p 2>/dev/null | grep -q 'libEGL\.so\.1'; then
    LOADOUT_GUI_HOST_GL=0
  else
    LOADOUT_GUI_HOST_GL=1
  fi
fi
if [ "${LOADOUT_GUI_HOST_GL:-1}" != "1" ]; then
  _gui_lib64="${LOADOUT_GUI_LIB64:-$prefix/lib64}"
  if [ -d "$_gui_lib64" ]; then
    export LD_LIBRARY_PATH="$_gui_lib64${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
    if [ -d "$_gui_lib64/dri" ]; then
      export LIBGL_DRIVERS_PATH="$_gui_lib64/dri${LIBGL_DRIVERS_PATH:+:$LIBGL_DRIVERS_PATH}"
    fi
  fi
  if [ -d "$prefix/share/glvnd/egl_vendor.d" ]; then
    export __EGL_VENDOR_LIBRARY_DIRS="$prefix/share/glvnd/egl_vendor.d${__EGL_VENDOR_LIBRARY_DIRS:+:$__EGL_VENDOR_LIBRARY_DIRS}"
  fi
fi
unset _gui_lib64

# ---- host fontconfig preference (platform-conditioned LD_PRELOAD) -----------
_fc_mode="${LOADOUT_GUI_HOST_FONTCONFIG:-auto}"
if [ "$_fc_mode" != "0" ]; then
  _host_fc=
  case "$_fc_mode" in
    auto)
      if [ -n "$_ldconfig" ]; then
        _host_fc=$("$_ldconfig" -p 2>/dev/null | awk '/libfontconfig\.so\.1 /{print $NF; exit}')
      fi
      ;;
    /*) _host_fc="$_fc_mode" ;;
  esac
  if [ -n "$_host_fc" ] && [ -f "$_host_fc" ]; then
    # Record the caller's LD_PRELOAD (set and unset are distinct: a caller
    # with LD_PRELOAD="" must not come back unset) and preload the restore
    # shim FIRST. An already-recorded value belongs to an outer wrapper and
    # is never overwritten. Without the shim (old tree) the old leak remains
    # rather than losing the fontconfig pin.
    _preload="$_host_fc"
    _restore_shim="${LOADOUT_GUI_LIB64:-$prefix/lib64}/libloadout-preload-restore.so"
    _shim_ok=0
    case "$_restore_shim" in
      *[[:space:]:]*) ;;
      *) if [ -f "$_restore_shim" ]; then _shim_ok=1; fi ;;
    esac
    if [ "$_shim_ok" = "1" ]; then
      if [ "${LOADOUT_CALLER_LD_PRELOAD+set}" != "set" ] \
         && [ "${LOADOUT_CALLER_LD_PRELOAD_UNSET+set}" != "set" ]; then
        if [ "${LD_PRELOAD+set}" = "set" ]; then
          LOADOUT_CALLER_LD_PRELOAD="$LD_PRELOAD"
          export LOADOUT_CALLER_LD_PRELOAD
        else
          LOADOUT_CALLER_LD_PRELOAD_UNSET=1
          export LOADOUT_CALLER_LD_PRELOAD_UNSET
        fi
      fi
      _preload="$_restore_shim:$_preload"
    fi
    LD_PRELOAD="$_preload${LD_PRELOAD:+:$LD_PRELOAD}"
    export LD_PRELOAD
    unset _preload _restore_shim _shim_ok
  fi
fi
unset _host_fc _fc_mode _ldconfig
# build/gtk3-launcher-env.sh -- GTK3-on-newer-hosts adaptation block for GUI
# launchers. Inlined by build scripts (cat it in; the installed wrapper must
# stay a self-contained script with no repo runtime dependency), AFTER
# build/gui-wrapper-env.sh, which owns the host-GL probe and the
# host-fontconfig LD_PRELOAD. This file owns only the two GTK3-specific
# adaptations; fontconfig parse spam is covered by that file.
#
# The problem it solves: the bundled EL8-era gdk-3 reads GNOME xsettings
# over GSettings on the Wayland display path (update_xft_settings), and
# newer GNOME removed the `antialiasing' key from the
# org.gnome.settings-daemon.plugins.xsettings schema. Any bundled-GTK3 app
# that opens a Wayland display therefore dies in GLib-GIO-ERROR before its
# first window -- even `gtkwave --version` aborts (exit 133). The X11 backend
# reads Xrm and is unaffected. A second, non-fatal wart rides along: host
# /usr gio modules are built against newer glib and fail to load against the
# bundled 2.56, printing undefined-symbol noise on every launch.
#
# Response, gated on a Wayland session with XWayland present (honours an
# explicitly set GDK_BACKEND/GIO_MODULE_DIR in all cases; EL8/X11 sessions
# take neither branch and behave exactly as before):
#   1. GDK_BACKEND=x11 -- take the X11 backend, which reads Xrm.
#   2. GIO_MODULE_DIR=<stable empty dir> -- stop loading the incompatible
#      host gio modules. Nothing bundled needs them (no bundled gio modules
#      ship); the apps read no dconf state.
#
# Knob (explicit wins over the probe):
#   LOADOUT_GTK_X11=auto|1|0
#       auto (default): enable when DISPLAY is set and the session looks like
#       Wayland (XDG_SESSION_TYPE=wayland or WAYLAND_DISPLAY set). 1: force
#       on. 0: never (pure passthrough, even on Wayland).

# Give the bundled GTK stack a process-local override through g_getenv().
# The shim consumes the private variables before main. It is needed even
# when host fontconfig is disabled or absent. Old trees and paths that the
# loader cannot represent retain the original exported fallback.
loadout_gtk_pin() {
  _gtk_shim="${LOADOUT_GUI_LIB64:-$prefix/lib64}/libloadout-preload-restore.so"
  case "$_gtk_shim" in
    *[[:space:]:]*) export "$1=$2"; return ;;
  esac
  if [ ! -f "$_gtk_shim" ]; then
    export "$1=$2"
    return
  fi
  if [ "${LOADOUT_CALLER_LD_PRELOAD+set}" != set ] \
     && [ "${LOADOUT_CALLER_LD_PRELOAD_UNSET+set}" != set ]; then
    if [ "${LD_PRELOAD+set}" = set ]; then
      export LOADOUT_CALLER_LD_PRELOAD="$LD_PRELOAD"
    else
      export LOADOUT_CALLER_LD_PRELOAD_UNSET=1
    fi
    export LD_PRELOAD="$_gtk_shim${LD_PRELOAD:+:$LD_PRELOAD}"
  fi
  export "LOADOUT_APP_$1=$2"
}

# ---- GTK3 Wayland-session abort guard (EL8 gdk vs newer GNOME) ----
if [ "${LOADOUT_GTK_X11:-auto}" = "auto" ]; then
  if [ -n "${DISPLAY:-}" ] \
     && { [ "${XDG_SESSION_TYPE:-}" = "wayland" ] || [ -n "${WAYLAND_DISPLAY:-}" ]; }; then
    LOADOUT_GTK_X11=1
  else
    LOADOUT_GTK_X11=0
  fi
fi
if [ "${LOADOUT_GTK_X11:-0}" = "1" ]; then
  if [ -z "${GDK_BACKEND:-}" ]; then
    loadout_gtk_pin GDK_BACKEND x11
  fi
  # GIO loads any module in this directory into the app, so it is used only
  # when it is a real directory of ours, private and empty; otherwise nothing
  # is exported (host-module load noise, never someone else's code).
  if [ -z "${GIO_MODULE_DIR:-}" ]; then
    if [ -n "${XDG_RUNTIME_DIR:-}" ]; then
      _gtk_gio_empty="$XDG_RUNTIME_DIR/loadout-gio-empty"
    else
      _gtk_gio_empty="/tmp/loadout-gio-empty-$(id -u)"
    fi
    [ -d "$_gtk_gio_empty" ] || mkdir -m 700 "$_gtk_gio_empty" 2>/dev/null
    if [ ! -L "$_gtk_gio_empty" ] && [ -d "$_gtk_gio_empty" ] \
       && [ -O "$_gtk_gio_empty" ] && chmod 700 "$_gtk_gio_empty" 2>/dev/null; then
      _gtk_gio_ok=1
      for _gtk_gio_entry in "$_gtk_gio_empty"/* "$_gtk_gio_empty"/.[!.]* "$_gtk_gio_empty"/..?*; do
        if [ -e "$_gtk_gio_entry" ] || [ -L "$_gtk_gio_entry" ]; then _gtk_gio_ok=0; fi
      done
      if [ "$_gtk_gio_ok" = "1" ]; then
        loadout_gtk_pin GIO_MODULE_DIR "$_gtk_gio_empty"
      fi
      unset _gtk_gio_ok _gtk_gio_entry
    fi
    unset _gtk_gio_empty
  fi
fi

# keyfile persists at ~/.config/glib-2.0/settings/keyfile; no D-Bus needed.
loadout_gtk_pin GSETTINGS_BACKEND keyfile
exec "$prefix/bin/mate-terminal.bin" "$@"
