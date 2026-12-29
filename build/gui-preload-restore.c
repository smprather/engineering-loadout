/* gui-preload-restore.c -- keep the GUI wrapper's LD_PRELOAD out of children.
 *
 * build/gui-wrapper-env.sh (inlined into every loadout GUI launcher) preloads
 * the HOST libfontconfig.so.1 so the bundled EL8 2.13 never reads a newer
 * host's /etc/fonts. LD_PRELOAD is a startup-only input to ld.so, but it stays
 * in the process environment, so every child a GUI app spawns inherited the
 * pin: terminals carry it into tmux, interactive shells and LSF/bsub jobs;
 * editors carry it into compilers and every tool they launch.
 *
 * The wrapper preloads this shim FIRST and records the caller's value in
 * LOADOUT_CALLER_LD_PRELOAD (set, possibly empty) or
 * LOADOUT_CALLER_LD_PRELOAD_UNSET (originally unset). ld.so maps and relocates
 * every preloaded object before any constructor runs, so by the time this
 * constructor executes, the host fontconfig is already bound in this process's
 * link map and LD_PRELOAD is no longer needed. Restoring the caller's value
 * here -- before main(), hence before any fork/exec -- gives children exactly
 * the environment the caller had while the wrapped process keeps its binding.
 *
 * The bundled GDK and GIO read their backend choices via g_getenv() well
 * AFTER startup. Limit overrides to those libraries. MATE enumerates
 * environ and looks each name up again via g_getenv() when launching a
 * shell, so an application-wide override leaks for set (even empty) keys.
 *
 * Build: build/build-gui-preload-restore.sh (inside build/build-shell).
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdlib.h>
#include <string.h>

static const char *gdk_backend;
static const char *gio_module_dir;
static const char *gsettings_backend;

static const char *take_override(const char *name)
{
    const char *value = getenv(name);
    if (!value)
        return NULL;
    /* GLib borrows this string for the lifetime of the process. */
    const char *copy = strdup(value);
    unsetenv(name);
    return copy;
}

static int from_library(const void *address, const char *soname)
{
    Dl_info info;
    if (!dladdr(address, &info) || !info.dli_fname)
        return 0;
    const char *base = strrchr(info.dli_fname, '/');
    return strcmp(base ? base + 1 : info.dli_fname, soname) == 0;
}

/* Linux GLib delegates to getenv. Only inspect the calling DSO for a
 * pinned key. All application and VTE lookups see the original environ. */
const char *g_getenv(const char *name)
{
    if (gdk_backend && strcmp(name, "GDK_BACKEND") == 0 &&
        from_library(__builtin_return_address(0), "libgdk-3.so.0"))
        return gdk_backend;
    if (gio_module_dir && strcmp(name, "GIO_MODULE_DIR") == 0 &&
        from_library(__builtin_return_address(0), "libgio-2.0.so.0"))
        return gio_module_dir;
    if (gsettings_backend && strcmp(name, "GSETTINGS_BACKEND") == 0 &&
        from_library(__builtin_return_address(0), "libgio-2.0.so.0"))
        return gsettings_backend;
    return getenv(name);
}

__attribute__((constructor)) static void loadout_restore_ld_preload(void)
{
    const char *caller = getenv("LOADOUT_CALLER_LD_PRELOAD");
    const char *was_unset = getenv("LOADOUT_CALLER_LD_PRELOAD_UNSET");

    if (caller && !was_unset)
        (void)setenv("LD_PRELOAD", caller, 1);
    else
        (void)unsetenv("LD_PRELOAD");

    (void)unsetenv("LOADOUT_CALLER_LD_PRELOAD");
    (void)unsetenv("LOADOUT_CALLER_LD_PRELOAD_UNSET");

    gdk_backend = take_override("LOADOUT_APP_GDK_BACKEND");
    gio_module_dir = take_override("LOADOUT_APP_GIO_MODULE_DIR");
    gsettings_backend = take_override("LOADOUT_APP_GSETTINGS_BACKEND");
}
