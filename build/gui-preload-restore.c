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
 * No DT_NEEDED on fontconfig and no dlopen: this shim is deliberately inert
 * beyond the environment, so it also works for apps that never touch
 * fontconfig.
 *
 * Build: build/build-gui-preload-restore.sh (inside build/build-shell).
 */
#include <stdlib.h>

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
}
