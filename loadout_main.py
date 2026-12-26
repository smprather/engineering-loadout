#!/usr/bin/env python3.15
"""loadout -- package-manager installer body.

Invoked via the POSIX-sh shim `loadout`, which resolves the bundled
portable Python 3.15 and execs this module under it. Direct execution
under any other interpreter is rejected.
"""

import os
import sys
import tomllib

if sys.version_info < (3, 14):  # noqa: UP036 -- defensive: direct invocation under wrong interpreter
    version = ".".join(str(part) for part in sys.version_info[:3])
    print(
        f"Error: loadout_main.py requires Python >= 3.14; found {version}.\n"
        "Run via the './loadout' shim, which bootstraps the bundled "
        "portable Python automatically.",
        file=sys.stderr,
    )
    raise SystemExit(1)

# Vendor path: installer_vendor/ next to this script (rich lives here).
_VENDOR_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "installer_vendor")
if os.path.isdir(_VENDOR_DIR):
    sys.path.insert(0, _VENDOR_DIR)

try:
    from rich.console import Console as _RichConsole
    from rich.progress import (
        BarColumn,
        MofNCompleteColumn,
        TextColumn,
        TimeElapsedColumn,
    )
    from rich.progress import (
        Progress as _RichProgress,
    )
    from rich.table import Table as _RichTable

    _RICH = True
    _console = _RichConsole(highlight=False)
except Exception:
    _RICH = False
    _console = None

# CLI: vendored click + rich-click (in installer_vendor/). rich-click is a drop-in
# replacement for click that renders help text via Rich panels. If either fails to
# import we surface a clear error at startup -- the CLI cannot function without it.
try:
    import rich_click as click

    click.rich_click.USE_RICH_MARKUP = True
    click.rich_click.STYLE_OPTION = "bold cyan"
    click.rich_click.STYLE_ARGUMENT = "bold cyan"
    click.rich_click.STYLE_COMMAND = "bold cyan"
    click.rich_click.STYLE_HELPTEXT = ""
    click.rich_click.STYLE_HELPTEXT_FIRST_LINE = "bold"
    click.rich_click.MAX_WIDTH = 100
except ImportError as exc:
    print(
        f"Error: loadout requires vendored 'click' + 'rich-click' under {_VENDOR_DIR}. Import failed: {exc}",
        file=sys.stderr,
    )
    raise SystemExit(1) from exc


_VERBOSE = False  # set by the top-level --verbose flag in cli()


def _vprint(msg):
    """Per-file progress line. Printed when --verbose is given or when rich is
    unavailable (rich normally replaces this noise with a progress bar)."""
    if _VERBOSE or not _RICH:
        print(msg)


class _ItemProgress:
    """Per-item rich progress bar: one line per name, with the description
    column padded to the widest name given up front so the bar/counter/timer
    stay pinned at a fixed column instead of jittering left and right as
    short and long names alternate.

    Every method is a safe no-op when rich is unavailable, so callers never
    need `if progress:` guards around step()/advance()/stop() -- that
    per-call-site guard, and the per-call-site max-width computation it used
    to require, is exactly how two of the six progress bars in this file
    (GObject typelibs, Python tools) ended up missing the padding fix the
    other four got by hand. Check `.active` only if you need to know whether
    rich is actually driving a visible bar (e.g. to fall back to per-item
    print()s the way extract_font_zip does).

        p = _ItemProgress("Installing libraries", [names...])
        for name in names:
            p.step(name)     # set the description for the item about to run
            ...
            p.advance()      # bump the N/M counter once it's done
        p.stop()
    """

    def __init__(self, description, item_names, total=None):
        """`item_names` drives the description column's fixed width (and, when
        `total` is not given, the bar's total too -- the common case, where
        the names ARE the items being iterated). Pass `total` explicitly when
        the bar advances once per some OTHER unit than the named items whose
        width you want (e.g. pv_extract_tar advances once per tar member but
        never calls .step(), so it passes item_names=() and total=len(members))."""
        item_names = list(item_names)
        self._width = max((len(n) for n in item_names), default=0)
        self._progress = None
        self._task = None
        self.active = bool(_RICH)
        if self.active:
            self._progress = _RichProgress(
                TextColumn("[cyan]{task.description}"),
                BarColumn(),
                MofNCompleteColumn(),
                TimeElapsedColumn(),
                console=_console,
                transient=True,
            )
            self._progress.start()
            self._task = self._progress.add_task(description, total=len(item_names) if total is None else total)

    def step(self, name, prefix="  "):
        if self._progress is not None:
            self._progress.update(self._task, description=f"{prefix}{name.ljust(self._width)}")

    def advance(self):
        if self._progress is not None:
            self._progress.advance(self._task)

    def stop(self):
        if self._progress is not None:
            self._progress.stop()


def _show_cursor():
    """Re-emit the DECTCEM show-cursor sequence (ESC[?25h) on exit.

    Rich's transient Progress hides the cursor (ESC[?25l) on .start() and
    restores it on .stop(). On laggy remote terminals (ThinLinc/VNC/SSH) the
    restore can be dropped or reordered across many rapid Progress cycles, and
    an exception mid-extract skips .stop() entirely -- either way the cursor is
    left invisible after the installer exits ('reset' fixes it). Registered via
    atexit so it fires on every normal exit and on sys.exit() (incl. the SIGINT
    handler). Writes to the REAL terminal (sys.__stdout__, not the tee wrapper);
    no-op when that is not a TTY (piped/teed/redirected output).
    """
    try:
        f = sys.__stdout__
        if f is not None and f.isatty():
            f.write("\x1b[?25h")
            f.flush()
    except Exception:
        pass


import atexit
import contextlib
import datetime
import errno
import fcntl
import fnmatch
import getpass
import glob
import grp
import hashlib
import io
import json
import lzma
import pwd
import types

try:
    import pwd
except ImportError:  # pragma: no cover - Linux installer path has pwd.
    pwd = None
import re
import shlex
import shutil
import signal
import socket
import stat
import subprocess
import tarfile
import tempfile
import time
import traceback
import zipfile

FONT_EXCLUDES = (
    "*.bdf",
    "*.eot",
    "*.fon",
    "*.otf",
    "*.pcf",
    "*.ttc",
    "*.ttf",
    "*.woff",
    "*.woff2",
)

CONFIG_LAYERS = ("corp", "site", "team", "project", "user")
BASH_ENTRYPOINTS = (".bashrc", ".bash_profile")
# Shell-env settings that were removed or renamed. Maps each retired name to its
# replacement setting, or to text starting "removed:". Retired settings are cut
# over, never aliased; tests/env-shell-parity fails if an env source still uses one.
RETIRED_SHELL_SETTINGS = {
    "LOADOUT_CFG_ATTACH_TO_TMUX": "removed: tmux auto-attach was retired",
    "LOADOUT_CFG_ATTACH_TO_TMUX_WITH_DETACH_OTHERS": "removed: tmux auto-attach was retired",
    "LOADOUT_CFG_ENABLE_FASTNVIM": "removed: nothing ever read it",
    "LOADOUT_CFG_WEZTERM_SHELL_INTEGRATION": "removed: the integration script is found automatically",
    "LOADOUT_CFG_ENABLE_ONLINE_UPDATES": "LOADOUT_CFG_ONLINE_DETECT",
    "LOADOUT_ONLINE_CACHE_TTL": "LOADOUT_CFG_ONLINE_CACHE_TTL",
    "LOADOUT_CFG_PREFERRED_BASH": "LOADOUT_CFG_INTERACTIVE_SHELL",
    "LOADOUT_CFG_PREFERRED_ZSH": "LOADOUT_CFG_INTERACTIVE_SHELL",
    "LOADOUT_CFG_PREFERRED_TCSH": "LOADOUT_CFG_INTERACTIVE_SHELL",
}
# ~/.profile is NOT a link to the bash-only bashrc. RHEL-family X sessions read it
# -- /etc/X11/xinit/Xsession (#!/bin/bash) sources xinitrc-common, which runs
# `[ -r $HOME/.profile ] && . $HOME/.profile` -- while POSIX login shells (dash)
# read it too and die on bash syntax (`Syntax error: "(" unexpected`). It gets
# its own POSIX shim (envs/bash/profile), which sources the bash env only under
# bash.
BASH_PROFILE_ENTRYPOINT = ".profile"
# Retired (2026-10-08, W3): bash reads only the first existing of
# .bash_profile/.bash_login/.profile and .bash_profile is always created, so
# .bash_login is unreachable. tcsh prefers .tcshrc, and plain csh (the only reader
# of .cshrc) is not a supported shell here. Pruned on install; both stay in the
# backup/restore lists for one release (P4).
BASH_ENTRYPOINTS_RETIRED = (".bash_login",)
TCSH_ENTRYPOINTS = (".tcshrc",)
TCSH_ENTRYPOINTS_RETIRED = (".cshrc",)
# Helper scripts written once, in the bash env (envs/bash/global/helpers), and
# run by every shell env. The tcsh installer COPIES each one into its own
# global/helpers -- not a link: env-tcsh installs without env-bash.
SHARED_ENV_HELPERS = ("delete",)
NVIM_LAYERS = ("user",)

# Repo-relative payload home: platform dirs, packages.json, fonts,
# treesitter prebuilt/vendor, pending-daemon. Renamed from the
# historical "pre_built" in the 2026-07 reorg.
PAYLOAD_DIR = "payload"

# The bundled portable-python's minor version -- the ONE place it is spelled.
# tests/payload-interpreter-abi fails when it stops matching the payload
# archive, so a minor bump cannot silently FAIL the Python-tools phase.
_BUNDLED_PY = "3.15"
_BUNDLED_PY_BIN = f"python{_BUNDLED_PY}"
_BUNDLED_SITE = f"lib/python{_BUNDLED_PY}/site-packages"


SUPPORTED_SCHEMA_VERSION = 3


def _tmp_root():
    """Return the root for loadout temp state.

    tempfile.gettempdir() honors TMPDIR (then TEMP/TMP) and falls back only when
    the requested directory is unusable. Keep all loadout-owned scratch under
    this root instead of hardcoding /tmp.
    """
    return tempfile.gettempdir()


def _tmp_path(name):
    return os.path.join(_tmp_root(), name)


def _load_tool_registry(repo_dir):
    """Load payload/packages.json. Returns {} if missing or unreadable.

    Required top-level shape (schema_version 3):
        {"schema_version": 3, "packages": {name: entry, ...}, ...}

    Per-entry fields (all optional unless noted otherwise):
      kind         -- package type: 'bin', 'lib-bundle', 'runtime', 'typelib',
                     'python-base', 'python-tool', 'python-suite', 'env', 'font',
                     'data', 'group'. 'python-suite' is a curated venv built from a
                     private wheelhouse + lock (python-loaded; install_python_suite).
                     Defaults to 'bin' when absent.
      platforms    -- list of platforms where the entry is valid: 'linux'
                     (sole platform; the project is 100% Linux-only).
                     Reserved for the resolver.
      depends      -- list of hard-dependency package names. Reserved for the
                     resolver.
      recommends   -- list of soft-dependency package names. Reserved for the
                     resolver.
      bins         -- bin/*.xz stems exclusively owned by this entry.
      libs         -- lib64/*.xz stems exclusively owned by this entry.
                     Omit or leave empty for libs shared by multiple tools.
      typelibs     -- typelibs/*.typelib files documented as required.
      wheels       -- Python wheel basenames bundled offline.
      uv_tool      -- package name passed to 'uv tool install'.
      uv_tools     -- distribution names installed as separate uv tools for one
                     registry package (a monorepo's self-contained projects).
                     Mutually exclusive with uv_tool; uv_extras applies to the
                     single uv_tool form only.
      uv_extras    -- optional extras included in the uv tool requirement.
      requires_python -- PEP 440 specifier the install interpreter must
                     satisfy for a python-tool: '==3.15.*' when any wheel in the
                     entry's closure is ABI-locked (cp315-cp315), else the
                     upstream floor ('>=3.11'). Required on every python-tool;
                     checked against _BUNDLED_PY by the resolver
                     (_python_requires_error), so a mismatch aborts the install
                     with the package named instead of producing a venv that
                     cannot import.
      disabled     -- if true, the package is DISABLED: it is excluded from every
                     sweep (@shared, @shared-all, @envs-all, @all) and installing
                     it by name is a hard error. Use this for a tool whose
                     payload is known-broken on the current platform and whose
                     repair needs a heavy rebuild -- the package stays in the
                     registry (so `loadout info` still documents it) but it
                     cannot be pulled into a deployment. Optional string
                     "disabled_reason" explains why, and is shown by the error.

    Files not claimed by any entry are unregistered and always installed.
    """
    path = os.path.join(repo_dir, PAYLOAD_DIR, "packages.json")
    if not os.path.isfile(path):
        return {}
    try:
        with open(path) as _f:
            raw = json.load(_f)
        if not isinstance(raw, dict) or "schema_version" not in raw or not isinstance(raw.get("packages"), dict):
            warn(f"unsupported packages.json shape; expected schema_version {SUPPORTED_SCHEMA_VERSION}")
            return {}
        version = raw.get("schema_version")
        if version != SUPPORTED_SCHEMA_VERSION:
            warn(
                f"packages.json schema_version is {version!r}; "
                f"installer requires {SUPPORTED_SCHEMA_VERSION}. Tool selection disabled."
            )
            return {}
        entries = raw["packages"]
        return {k: v for k, v in entries.items() if isinstance(v, dict) and not k.startswith("_")}
    except (OSError, ValueError) as _e:
        warn(f"could not read payload/packages.json: {_e}; tool selection disabled")
        return {}


class ResolverError(Exception):
    pass


def _current_platform():
    """Return the current OS platform key used by the resolver.

    The project is 100% Linux-only (multi-platform Linux); 'linux' is the
    sole platform value. Windows/macOS support was retired 2026-08-31 and
    offloaded to the windows-dotfiles repo.
    """
    return "linux"


def _parse_namelist(raw):
    """Split CLI name lists into trimmed names.

    Accepts one comma-separated string, or an iterable of them (a repeatable
    click option hands over a tuple), so `--skip a,b --skip c` and
    `--skip a,b,c` are equivalent.
    """
    if not raw:
        return []
    chunks = (raw,) if isinstance(raw, str) else raw
    return [t.strip() for chunk in chunks for t in chunk.split(",") if t.strip()]


def _expand_glob_names(names, registry):
    """Expand glob tokens in a selector list into matching registry keys.

    Only tokens containing glob metacharacters (*, ?, [) are treated as
    patterns; every other name passes through untouched. Matching is
    case-sensitive against package and @group names, so a pattern can select
    a group that expand_groups() then expands. A pattern with no matches is
    passed through as-is: expand_groups() emits its usual unknown-package
    warning, and --skip stays a no-op.
    """
    out = []
    for name in names:
        if not any(ch in name for ch in "*?["):
            out.append(name)
            continue
        matched = sorted(n for n in registry if fnmatch.fnmatchcase(n, name))
        out.extend(matched or [name])
    return out


# Synthetic groups are computed at runtime (not stored in packages.json).
# expand_groups() special-cases each name below; the descriptions here drive
# `list --groups` and `describe`.
_SYNTHETIC_GROUPS = {
    "@shared": "Every non-env, non-optional package -- install set for a shared/read-only tree.",
    "@shared-all": "@shared plus every non-env optional package (surfer, cicwave, openssh, ...).",
    "@envs": "Bash + tcsh configuration plus Xfce Terminal settings and its VTE-padding gtk.css block (env-bash, env-tcsh, env-xfce4-terminal); install other per-user config bundles explicitly.",
    "@envs-all": "Every per-user env config bundle, including optional ones (env-tcsh).",
    "@all": "Literally everything: @shared-all plus @envs-all. No exceptions, no optionals held back.",
}

# Groups that were removed but are still likely to be typed. Expand them to a
# loud pointer instead of the generic "unknown group" warning: a silent no-op
# would resolve an empty set, and an empty selection is worse than an error.
_RETIRED_GROUPS = {
    "@engineering-loadout": (
        "@engineering-loadout was retired: it mixed the shared tool tree with per-user\n"
        "  shell configs, which dragged ~/.config into --dest-dir trees.\n"
        "  Install the two halves explicitly:\n"
        "    ./loadout install @shared-all    # bundled tools (shared tree)\n"
        "    ./loadout install @envs-all      # per-user shell configs ($HOME)"
    ),
}


def disabled_packages(registry):
    """The set of packages that cannot be installed, and why.

    A package is disabled when the registry says so ("disabled": true), or
    when it HARD-depends on a package that is disabled -- a tool whose required
    dependency is not installable cannot be installed either. That cascade
    runs UP the dependency chain only (dependents of a disabled package), and
    only through HARD dependencies: a soft "recommends" edge never forces
    anything, so it never takes a package out of service.

    Returns {package_name: reason}. The reason for an explicitly disabled
    package is its "disabled_reason"; for a package taken out of service by
    the cascade it names the dependency that put it there.
    """
    explicit = {
        name: entry.get("disabled_reason") or "disabled" for name, entry in registry.items() if entry.get("disabled")
    }
    disabled = dict(explicit)
    # Iterate to a fixed point: the cascade can be several levels deep.
    changed = True
    while changed:
        changed = False
        for name, entry in registry.items():
            if name in disabled or name.startswith("@"):
                continue
            for dep in entry.get("depends", []):
                # A @group dependency counts as depending on its MEMBERS: a
                # package that hard-depends on a group holding a disabled
                # member cannot be installed either.
                candidates = [dep]
                if dep.startswith("@"):
                    candidates = list(registry.get(dep, {}).get("members", []))
                for candidate in candidates:
                    if candidate in disabled:
                        disabled[name] = f"hard-depends on '{candidate}', which is disabled ({disabled[candidate]})"
                        changed = True
                        break
                if changed:
                    break
    return disabled


def expand_groups(names, registry, _stack=None, _disabled=None):
    """Expand @group references recursively into leaf package names.

    @shared is special: every non-group package except per-user "env" config
    bundles -- i.e. everything you install into a shared/read-only tree. @envs
    installs the two majority shells' config (env-bash + env-tcsh). Other env
    packages are installed by name or via @envs-all for the complete set. @shared skips packages flagged "optional": true; those
    install only when named explicitly or pulled in by a group that lists them
    (e.g. surfer, env-tcsh). @shared-all and @envs-all fold
    optional packages back in.

    There is no bare `all`: it used to mean "every NON-optional package", which is
    the opposite of what the -all suffix means everywhere else. Use `@shared-all`
    for the bundled tools and `@envs-all` for the per-user shell configs.

    The full sweeps are:

        @shared      non-env, non-optional        @envs      env-bash + env-tcsh + env-xfce4-terminal (+ env-bash's recommends)
        @shared-all  non-env, optional included   @envs-all  every env, optional included

    Cycles in the group graph raise ResolverError.
    Unknown package names produce a warning and are dropped.
    """
    if _stack is None:
        _stack = ()
    if _disabled is None:
        _disabled = disabled_packages(registry)
    out = set()
    for name in names:
        if name == "all":
            # Removed: "all" meant "every NON-optional package", which contradicts the
            # -all suffix everywhere else (@shared-all / @envs-all = "+ optionals").
            # A name that means the opposite of what it says is a trap; say what you mean.
            raise ResolverError(
                "bare 'all' is not a group -- did you mean '@all'?\n"
                "  (the old bare 'all' meant 'every NON-optional package', the opposite of\n"
                "   what the -all suffix means everywhere else, so it was removed. '@all' now\n"
                "   means literally everything.)\n"
                "  bundled tools    : @shared-all\n"
                "  shell configs    : @envs-all\n"
                "  shells + desktop: @envs\n"
                "  truly everything : @all"
            )
        if name == "@shared":
            out |= {
                n
                for n, e in registry.items()
                if not n.startswith("@") and e.get("kind") != "env" and not e.get("optional") and n not in _disabled
            }
            continue
        if name == "@shared-all":
            # @shared but optionals INCLUDED -- the full shared/read-only tree.
            # Offline packages are excluded here too: "everything installable
            # right now", not "everything, including what is known broken".
            out |= {
                n
                for n, e in registry.items()
                if not n.startswith("@") and e.get("kind") != "env" and n not in _disabled
            }
            continue
        if name == "@envs":
            # env-bash plus env-tcsh: tcsh is the majority interactive shell on
            # the target EE farm nodes, so the default per-user shell setup
            # covers both majors. env-starship rides along through env-bash's
            # recommends. env-xfce4-terminal is config-only (no GUI dependency)
            # and carries the VTE-padding gtk.css block, so a headless node gets
            # inert seed files and GUI nodes get the terminal settings without
            # naming the bundle. Other env bundles stay explicit (@envs-all).
            for bundle in ("env-bash", "env-tcsh", "env-xfce4-terminal"):
                if bundle not in registry:
                    continue
                if bundle in _disabled:
                    # A disabled bundle leaves the sweep like every other
                    # synthetic group (warn + skip); installing it by sweep
                    # would put an out-of-service package back in service.
                    head = _disabled[bundle].split(".")[0][:70]
                    warn(f"skipping disabled package '{bundle}' ({head}...)")
                    continue
                out.add(bundle)
            continue
        if name == "@envs-all":
            # Full per-user env set, including optional env packages.
            out |= {
                n
                for n, e in registry.items()
                if not n.startswith("@") and e.get("kind") == "env" and n not in _disabled
            }
            continue
        if name == "@all":
            # Literally everything. Defined as the union of the two full sweeps
            # rather than as its own filter, so there can never be a third
            # answer to "what is everything?" that drifts from those two.
            #
            # There is deliberately NO "@all minus the offline caches" variant.
            # The caches (nvim-plugin-stash, treesitter-parsers) are
            # a large share of the payload and it is tempting to treat them as
            # an optimisation for connected machines. They are not: this project
            # ships a KNOWN-WORKING configuration of tools and their external
            # dependencies, the way a distribution does. The pinned plugin set
            # and the pinned parser set ARE the product. Dropping them does not
            # yield a lighter loadout, it yields a different one that drifts
            # against whatever upstream serves that day -- which is the problem
            # this repo exists to solve. Someone online who wants newer plugins
            # can still run `:Lazy update`.
            out |= expand_groups(["@shared-all", "@envs-all"], registry, _stack + (name,))
            continue
        if name in _RETIRED_GROUPS:
            raise ResolverError(_RETIRED_GROUPS[name])
        if name.startswith("@"):
            if name in _stack:
                raise ResolverError("group cycle detected: {} -> {}".format(" -> ".join(_stack), name))
            entry = registry.get(name)
            if entry is None:
                warn(f"unknown group '{name}' (ignored)")
                continue
            members = entry.get("members", [])
            out |= expand_groups(members, registry, _stack + (name,), _disabled)
            continue
        if name not in registry:
            warn(f"unknown package '{name}' (ignored)")
            continue
        if name in _disabled:
            # A DISABLED package pulled in by a group is SKIPPED (a group is a
            # sweep, not a demand); the same package named DIRECTLY is an
            # error, because the user asked for it by name.
            reason = _disabled[name]
            if _stack:
                head = reason.split(".")[0][:70]
                warn(f"skipping disabled package '{name}' ({head}...)")
                continue
            raise ResolverError(
                f"package '{name}' is DISABLED and cannot be installed.\n"
                f"  reason: {reason}\n"
                f"  Fix the package first, or drop 'disabled' from its entry in\n"
                f"  payload/packages.json to put it back in service."
            )
        out.add(name)
    return out


def _requirement_version(text):
    """Numeric release tuple of a version string ("3.15" -> (3, 15), "" on junk).

    PEP 440 pre/post/local suffixes are irrelevant here: the only thing a
    python-tool's `requires_python` is compared against is the bundled MINOR.
    """
    match = re.match(r"\s*(\d+(?:\.\d+)*)", text or "")
    return tuple(int(part) for part in match.group(1).split(".")) if match else ()


def _python_spec_satisfied(spec, version):
    """True when `version` satisfies a comma-separated PEP 440 specifier.

    Supports the operators a registry `requires_python` actually uses: ==, !=,
    <=, >=, <, > (with an `X.Y.*` wildcard), and ~=. Anything else raises
    ValueError, so a typo in payload/packages.json is a loud error instead of a
    constraint that silently never applies. The installer stays stdlib-only:
    `packaging` is not importable from the bundled interpreter.
    """
    want = _requirement_version(version)
    if not want:
        raise ValueError(f"unparseable Python version {version!r}")

    def clamp(pairs):
        width = max(len(p) for p in pairs)
        return tuple((p + (0,) * width)[:width] for p in pairs)

    for clause in (part.strip() for part in spec.split(",")):
        if not clause:
            # An empty clause (leading/trailing/doubled comma, or an empty
            # spec) is a typo, not "no constraint": silently skipping it
            # would let `==3.15.*,` mean something its author did not write.
            raise ValueError(f"empty specifier clause in {spec!r}")
        match = re.fullmatch(r"(===|==|!=|<=|>=|~=|<|>)\s*([0-9][0-9A-Za-z.*+!-]*)", clause)
        if not match:
            raise ValueError(f"unparseable specifier clause {clause!r} in {spec!r}")
        op, raw = match.group(1), match.group(2)
        if raw.endswith(".*"):
            # Prefix match: ==3.15.* is CPython 3.15, any patch.
            prefix = _requirement_version(raw[:-2])
            if op not in ("==", "!=") or not prefix:
                raise ValueError(f"'{raw}' is not a valid wildcard clause in {spec!r}")
            hit = want[: len(prefix)] == prefix
            if hit != (op == "=="):
                return False
            continue
        target = _requirement_version(raw)
        if not target:
            raise ValueError(f"unparseable version {raw!r} in {spec!r}")
        if op == "~=":
            # ~=3.14.0 means >=3.14.0, ==3.14.* -- and 3.15 satisfies it only
            # after padding, since (3, 15) < (3, 15, 0) as plain tuples.
            prefix = target[:-1]
            left, right = clamp((want, target))
            if want[: len(prefix)] != prefix or left < right:
                return False
            continue
        left, right = clamp((want, target))
        if op == "==" and left != right:
            return False
        if op == "!=" and left == right:
            return False
        if op == "<" and not left < right:
            return False
        if op == "<=" and not left <= right:
            return False
        if op == ">" and not left > right:
            return False
        if op == ">=" and not left >= right:
            return False
        if op == "===" and version.strip() != raw:
            return False
    return True


def _python_requires_error(name, entry):
    """Why `entry` cannot be installed under the bundled interpreter, or None.

    A python-tool's wheels are ABI-locked to one CPython minor (`cp315-cp315`
    cannot be installed by 3.16) but the registry used to carry no such
    constraint: `depends` is a list of NAMES, so `depends: ["portable-python"]`
    said nothing about which interpreter the wheels need. That gap is only
    discovered at the first import, on the user's machine -- see
    docs/superpowers/plans/2026-11-06-python-tool-interpreter-contract.md.
    """
    spec = entry.get("requires_python")
    if not isinstance(spec, str) or not spec.strip():
        return (
            f"'{name}' declares no requires_python, so the interpreter its wheels need is "
            f'undeclared. Add e.g. "requires_python": "=={_BUNDLED_PY}.*" to its '
            f"payload/packages.json entry."
        )
    try:
        if _python_spec_satisfied(spec, _BUNDLED_PY):
            return None
    except ValueError as exc:
        return f"'{name}' has an unusable requires_python {spec!r}: {exc}"
    return (
        f"'{name}' requires Python {spec}; the bundle ships CPython {_BUNDLED_PY} "
        f"(bin/{_BUNDLED_PY_BIN}) and its wheels are built for that minor."
    )


def walk_depends(names, registry, forbidden=None, force=False, disabled=None):
    """Return names plus the transitive closure of hard 'depends'.

    forbidden: a set of pkg names the user has skipped. If a depended-upon pkg
               is in forbidden, raise ResolverError (unless force is True).
    disabled:  the out-of-service set, explicit flags AND the hard-dependency
               cascade (default: disabled_packages(registry)).
    """
    if forbidden is None:
        forbidden = set()
    if disabled is None:
        disabled = disabled_packages(registry)
    out = set()
    pending = list(names)
    while pending:
        name = pending.pop()
        if name in out:
            continue
        out.add(name)
        entry = registry.get(name, {})
        for dep in entry.get("depends", []):
            if dep.startswith("@"):
                dep_set = expand_groups([dep], registry)
            else:
                dep_set = {dep}
            for d in dep_set:
                if d not in registry:
                    # An unknown hard dep is a registry bug: warn loudly and
                    # drop it rather than carrying a ghost name into the
                    # selection (where every phase would silently skip it).
                    warn(f"package '{name}' hard-depends on unknown package '{d}' (dropped; fix payload/packages.json)")
                    continue
                if d in forbidden:
                    if force:
                        warn(f"package '{name}' hard-depends on '{d}' which is excluded (--force: continuing)")
                        continue
                    raise ResolverError(
                        f"package '{name}' hard-depends on '{d}', but '{d}' is excluded "
                        f"(--skip or the persistent `exclude` policy). Either stop excluding it, "
                        f"drop '{name}' from the selection, or pass --no-deps / --force."
                    )
                # A DISABLED package cannot be pulled in as a hard
                # dependency either: the install would be broken by
                # construction. Same treatment as a --skip'd dep, but the
                # message names the real cause.
                if d in disabled:
                    reason = disabled[d] if isinstance(disabled, dict) else "disabled"
                    if force:
                        warn(f"package '{name}' hard-depends on disabled '{d}' ({reason}) (--force: continuing)")
                        continue
                    raise ResolverError(
                        f"package '{name}' hard-depends on '{d}', but '{d}' is DISABLED.\n"
                        f"  reason: {reason}\n"
                        f"  Either drop '{name}' from the selection, or put '{d}' back in service."
                    )
                if d not in out:
                    pending.append(d)
    return out


def walk_recommends(names, registry, forbidden=None, disabled=None):
    """Add transitive soft 'recommends'. Silently drop forbidden / unknown /
    out of service (disabled: explicit flags and the cascade; default
    disabled_packages(registry)), and a recommend whose own hard deps are
    forbidden or disabled: adding it would make the next walk_depends raise
    for a package the user never asked for."""
    if forbidden is None:
        forbidden = set()
    if disabled is None:
        disabled = disabled_packages(registry)
    out = set(names)
    pending = list(names)
    while pending:
        name = pending.pop()
        entry = registry.get(name, {})
        for rec in entry.get("recommends", []):
            if rec.startswith("@"):
                rec_set = expand_groups([rec], registry)
            else:
                rec_set = {rec}
            for r in rec_set:
                if r in forbidden or r in out or r not in registry:
                    continue
                # A soft dependency on a DISABLED package is dropped, exactly
                # like a soft dependency on a --skip'd one: "recommended" never
                # forces anything, and a disabled package cannot be installed.
                if r in disabled:
                    continue
                try:
                    walk_depends({r}, registry, forbidden=forbidden, disabled=disabled)
                except ResolverError:
                    continue
                out.add(r)
                pending.append(r)
    return out


def filter_by_platform(names, registry, platform):
    """Drop pkgs whose 'platforms' list excludes the current platform."""
    out = set()
    for n in names:
        entry = registry.get(n, {})
        plats = entry.get("platforms", ["linux"])
        if platform in plats:
            out.add(n)
    return out


def _exclusion_policy():
    """The persistent package exclusions: [(source, tokens), ...].

    Two sources, unioned (never overriding each other): config.toml `exclude`
    (a list of strings) and LOADOUT_CFG_EXCLUDE (comma-separated), so a
    distribution can set the policy without writing into $HOME. Wrong types are
    ignored like dest_dir/prefer; tokens may be names, @groups or globs.
    """
    policy = []
    value = _loadout_config().get("exclude")
    if isinstance(value, list):
        tokens = [v.strip() for v in value if isinstance(v, str) and v.strip()]
        if tokens:
            policy.append(("config.toml exclude", tokens))
    tokens = _parse_namelist(os.environ.get("LOADOUT_CFG_EXCLUDE", ""))
    if tokens:
        policy.append(("LOADOUT_CFG_EXCLUDE", tokens))
    return policy


def _expand_selection(tokens, registry):
    """expand_groups() for the names asked for, with glob tokens as SWEEPS.

    A literal name is a demand (a disabled one is an error); a pattern drops its
    disabled matches with one note, like a group does. A pattern matching
    nothing passes through for the usual unknown-package warning."""
    disabled = disabled_packages(registry)
    out = set()
    dropped = set()
    for token in tokens:
        if token.startswith("@") or not any(ch in token for ch in "*?["):
            out |= expand_groups([token], registry)
            continue
        matched = _expand_glob_names([token], registry)
        off = {n for n in matched if n in disabled and not n.startswith("@")}
        dropped |= off
        out |= expand_groups([n for n in matched if n not in off], registry, _stack=(token,))
    if dropped:
        eprint(f"  note: skipped disabled package(s): {', '.join(sorted(dropped))}")
    return out


def resolve_tool_selection(args, registry, exclude=None):
    """Resolve CLI selectors into a frozenset of package names.

    Resolution steps:
      1. Parse --skip (groups expanded, glob patterns matched against
         registry keys), then union the persistent policy list (`exclude`:
         the config.toml `exclude` key and LOADOUT_CFG_EXCLUDE, already
         labelled per source by _exclusion_policy()).
      2. Build initial set from --only / --add (groups expanded).
         At least one of --only or --add must be non-empty; the caller is
         responsible for enforcing that.
      3. Subtract --skip and the policy set.
      4. Walk hard 'depends' (error if any dep is in that set, unless --no-deps/--force).
      5. Walk soft 'recommends' (silently drop anything in that set).
      6. Filter by current platform.

    `exclude=None` means "no policy": the resolver stays pure, so a unit test
    never depends on the developer's config.toml. A directly named (literal,
    non-glob, non-group) package the policy excludes is an error, even when
    other names accompany it; a group or glob drop installs the rest with one
    note; a sweep the policy empties is a no-op.

    When the registry is empty (legacy / missing JSON) returns None as before.
    """
    if not registry:
        return None  # sentinel: no registry -> install everything

    no_deps = bool(getattr(args, "no_deps", False))
    force = bool(getattr(args, "force", False))

    # --skip is a SUBTRACTION, never a demand: naming a package that is not
    # installable (unknown, or disabled) must be a no-op, not an error. A
    # non-empty stack selects the warn-and-continue branch of expand_groups
    # for a DISABLED name, so `--skip klayout` on a tree where klayout is
    # already out of service says so and carries on. Glob patterns are
    # expanded first (see _expand_glob_names), so a sweep can be subtracted
    # without naming every family: `--skip 'font-*'`.
    skip_set = (
        expand_groups(
            _expand_glob_names(_parse_namelist(args.skip), registry),
            registry,
            _stack=("--skip",),
        )
        if args.skip
        else set()
    )
    cli_skip_set = set(skip_set)  # --skip alone, before the policy union below

    # The persistent policy is the SAME subtraction, just remembered: a
    # distribution or consumer that never wants a package says so once. Each
    # source is expanded on its own so a stale name or a bad group is reported
    # against the file or the variable that produced it. Unknown package names
    # are warned here and filtered out first: expand_groups() would otherwise
    # warn again, without the source. `all` is forwarded so expand_groups()
    # raises its own "bare 'all' is not a group" error: expansion errors are
    # never swallowed (a silently ignored `all` would install exactly what the
    # consumer meant to exclude).
    policy_set = set()
    policy_sources = []
    for source, tokens in exclude or ():
        policy_sources.append(source)
        known = []
        for name in _expand_glob_names(tokens, registry):
            if name in registry or name.startswith("@") or name == "all":
                known.append(name)
            else:
                warn(f"{source}: unknown package '{name}' (ignored)")
        policy_set |= expand_groups(known, registry, _stack=(source,))
    skip_set |= policy_set

    only = getattr(args, "only", None)
    add = getattr(args, "add", None)
    if only:
        if add:
            warn("--only overrides --add; --add is ignored")
        selected = _expand_selection(_parse_namelist(only), registry)
    elif add:
        selected = _expand_selection(_parse_namelist(add), registry)
    else:
        raise ResolverError("no packages specified")

    selected_before = set(selected)
    selected -= skip_set
    if selected_before and not selected and selected_before <= cli_skip_set:
        # --skip excluded everything that was asked for: an explicit this-run
        # contradiction, reported as an error -- never a silent rc-0 no-op
        # ("install tmux --skip tmux" used to resolve 0 packages and exit 0,
        # and the dry-run label even called it "(all)"). A PERSISTENT policy
        # emptying a sweep stays the documented no-op below: that is a
        # remembered distribution preference, not this run's request.
        raise ResolverError(
            "selection emptied by --skip: every requested package is also excluded:\n"
            f"  {', '.join(sorted(selected_before))}\n"
            "  Remove the name(s) from --skip to install."
        )

    # A DEMAND is different from a SWEEP: `install tool` is a request for that
    # package by name, so a policy entry that blocks it must fail loudly, even
    # when other names rode along in the same request, rather than resolve a
    # smaller set and call it success (D5). The ratio this used to test -- every
    # literal token blocked -- also counted names the resolver cannot deliver,
    # so `install tool,ghost` with `tool` excluded slipped through to an empty
    # selection. A group or glob drop is the sweep path instead: install the
    # rest and print one note; a sweep the policy empties is the documented
    # no-op, because the caller asked for "everything except what I exclude".
    requested = _parse_namelist(only or add or "")
    demanded = list(dict.fromkeys(n for n in requested if not n.startswith("@") and not any(c in n for c in "*?[")))
    blocked = [n for n in demanded if n in policy_set]
    if blocked:
        raise ResolverError(
            "package(s) excluded by the persistent policy:\n"
            f"  {', '.join(sorted(blocked))}\n"
            f"  source: {' + '.join(policy_sources)}\n"
            "  Remove the entry from ~/.config/engineering-loadout/config.toml\n"
            "  `exclude` (or LOADOUT_CFG_EXCLUDE) to install it."
        )
    dropped = selected_before & policy_set
    if dropped:
        eprint(f"  note: excluded by policy ({' + '.join(policy_sources)}): {', '.join(sorted(dropped))}")

    if not no_deps:
        # Alternate to a fixed point: a recommended package can carry hard
        # depends of its own (and those can recommend further), so one pass of
        # each left a recommended package without its required deps.
        disabled = disabled_packages(registry)
        while True:
            grown = walk_depends(selected, registry, forbidden=skip_set, force=force, disabled=disabled)
            grown = walk_recommends(grown, registry, forbidden=skip_set, disabled=disabled)
            if grown == selected:
                break
            selected = grown

    selected = filter_by_platform(selected, registry, _current_platform())

    # The interpreter contract: every python-tool is installed with `uv tool
    # install --python <prefix>/bin/python3.15`, and its wheels are built for
    # one CPython minor. Check the DECLARED requirement here, before the
    # resolver returns, so `resolve`, `--dry-run` and a real install all fail
    # the same way -- naming the package and the bundled minor -- instead of
    # leaving a venv that cannot import (issue #16).
    blocked_python = [
        msg
        for name in sorted(selected)
        if _uv_tool_entries(registry.get(name) or {}) and (msg := _python_requires_error(name, registry[name]))
    ]
    if blocked_python:
        raise ResolverError(
            "python-tool interpreter requirement not satisfied:\n  "
            + "\n  ".join(blocked_python)
            + f"\n  The installer runs every python-tool under the bundled CPython {_BUNDLED_PY}."
        )

    return frozenset(selected)


def _tool_bin_sets(selected_tools, registry):
    """Return (allowed_bins, registered_bins) for install-time filtering.

    allowed_bins    -- bin stems that should be installed.
    registered_bins -- every bin stem claimed by any tool entry.

    Bins that appear in no tool entry are unregistered and always installed.
    When selected_tools is None the registry is not consulted (install all).
    """
    registered_bins = set()
    allowed_bins = set()
    for name, info in registry.items():
        bins = info.get("bins", [])
        registered_bins.update(bins)
        if selected_tools is None or name in selected_tools:
            allowed_bins.update(bins)
    return allowed_bins, registered_bins


def _tool_lib_sets(selected_tools, registry):
    """Return (allowed_libs, registered_libs) for install-time filtering.

    Only lib64 stems in a tool's "libs" entry are managed; everything else
    is always installed (shared deps with no single declared owner).
    When selected_tools is None the registry is not consulted (install all).
    """
    registered_libs = set()
    allowed_libs = set()
    for name, info in registry.items():
        libs = info.get("libs", [])
        registered_libs.update(libs)
        if selected_tools is None or name in selected_tools:
            allowed_libs.update(libs)
    return allowed_libs, registered_libs


_STALE_OPENSSH_CLIENT_SHA256 = {
    # OpenSSH 10.4p1 payloads that used to shadow host ssh/scp/sftp. Mainline
    # OpenSSH cannot parse RHEL crypto-policy's GSSAPIKexAlgorithms directive.
    "ssh": "40fb56d1294c1c6672e45f92849d59536088b4c3b19df29c5bfe53dbb7c97fe9",
    "scp": "e21fa1d5a8b2752737b3feef6a775bb03dbb16fd7ef0f42d0446002ebefe58ff",
    "sftp": "dd47a4b719acb3c82aeb02186a89b3ea8b2c7715fac1cd41db17eca6ad8a818a",
}


def remove_stale_pyright_python_shims(dest_bin_dir):
    """Remove uv-tool launchers from the retired PyPI pyright wrapper.

    pyright used to ship as a uv_tool python-tool; its PyPI wheel resolves
    node at RUNTIME and (air-gapped, no bundled node on PATH) downloads one
    via nodeenv. pyright is now a pure Node runtime archive exec'ing the
    bundled node by absolute path, so these shims are dead weight that would
    silently resurrect the download-on-first-run behavior. Gated on content
    (must reference this install's uv tools venv) so a user's unrelated
    script of the same name is never touched.
    """
    for name in ("pyright-python", "pyright-python-langserver"):
        path = os.path.join(dest_bin_dir, name)
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "rb") as fh:
                head = fh.read(4096)
        except OSError as exc:
            warn(f"could not inspect stale pyright shim {path}: {exc}")
            continue
        if b"uv/tools/pyright" not in head and b"uv\\tools\\pyright" not in head:
            continue
        try:
            os.remove(path)
            print(f"  removed stale PyPI-pyright shim: {path}")
        except OSError as exc:
            warn(f"could not remove stale pyright shim {path}: {exc}")


def remove_stale_openssh_clients(dest_bin_dir):
    for name, digest in sorted(_STALE_OPENSSH_CLIENT_SHA256.items()):
        path = os.path.join(dest_bin_dir, name)
        if not os.path.isfile(path):
            continue
        try:
            actual = _sha256_file(path)
        except OSError as exc:
            warn(f"could not inspect stale OpenSSH client {path}: {exc}")
            continue
        if actual != digest:
            continue
        try:
            os.remove(path)
            print(f"  removed stale OpenSSH client: {path}")
        except OSError as exc:
            warn(f"could not remove stale OpenSSH client {path}: {exc}")


_ENV_CARGO_MARKER = "# Managed by loadout (env-cargo)"
# Source-table keys whose value is a directory cargo must be able to open.
_ENV_CARGO_PATH_KEYS = ("local-registry", "directory")


def _env_cargo_config(marker_path):
    """(managed, missing_paths) for a cargo config file.

    `managed` says loadout's RETIRED `env-cargo` env wrote this file -- only
    then is it ours to touch, and only the marker line proves that (a user who
    wrote their own `[source]` tables must keep them). `missing_paths` are the
    source-replacement directories the file declares that do not exist: those
    are what make every cargo command die with
    "local registry path is not a directory", an error that blames the
    registry rather than the seven-month-old config that is the actual cause.

    An unparsable or comment-only managed file yields no missing paths: it is
    inert (the current generation of the env-cargo config is comments plus
    stock crates.io access), so it is reported, never moved.
    """
    try:
        with open(marker_path, encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        return False, []
    if not any(line.startswith(_ENV_CARGO_MARKER) for line in text.splitlines()):
        return False, []
    missing = []
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError, ValueError:
        data = {}
    # A relative `directory`/`local-registry` is resolved against the config's
    # own directory (that is what cargo does), not against our cwd.
    base = os.path.dirname(marker_path)

    def _absent(value):
        target = os.path.expanduser(value)
        if not os.path.isabs(target):
            target = os.path.join(base, target)
        return not os.path.isdir(target)

    for table in (data.get("source") or {}).values():
        if not isinstance(table, dict):
            continue
        for key in _ENV_CARGO_PATH_KEYS:
            value = table.get(key)
            if isinstance(value, str) and value and _absent(value):
                missing.append(value)
    if not data:
        # Unparsable fallback: the old env wrote exactly one such line.
        for match in re.finditer(r'^\s*local-registry\s*=\s*"([^"]+)"', text, re.MULTILINE):
            value = match.group(1)
            if _absent(value):
                missing.append(value)
    return True, sorted(set(missing))


def remove_stale_env_cargo_config(home):
    """Park a `~/.cargo/config.toml` left by the retired `env-cargo` env.

    `env-cargo` was deleted from the tree (commit b1aac32), and nothing since
    has owned the file it wrote -- so it survives every upgrade and keeps
    pointing cargo at a `local-registry` directory that went away with the
    crate store. Every `cargo fetch`/`build`/`install` on such a box fails with
    "local registry path is not a directory", which reads like "the store is
    missing, rebuild it" and sends the reader looking for a design that no
    longer exists (issue #21).

    The file is PARKED rather than deleted, and only when BOTH hold: the
    env-cargo marker is present (so it is loadout's, not the user's) AND a
    source-replacement directory it names is gone (so it actually breaks
    cargo). A managed config whose store exists is functional and is left
    alone. Returns "parked" | "ok" | "absent".
    """
    path = os.path.join(home, ".cargo", "config.toml")
    if not os.path.exists(path):
        return "absent"
    managed, missing = _env_cargo_config(path)
    if not managed or not missing:
        return "ok"
    parked = path + ".stale-env-cargo"
    suffix = 1
    while os.path.exists(parked):
        parked = f"{path}.stale-env-cargo.{suffix}"
        suffix += 1
    try:
        os.replace(path, parked)
    except OSError as exc:
        warn(f"could not park the retired env-cargo config {path}: {exc}")
        return "ok"
    warn(
        f"parked the retired env-cargo config: {path} -> {parked} "
        f"(its source replacement {', '.join(missing)} no longer exists, which made every "
        "cargo command fail; delete the parked file once you no longer need it)"
    )
    return "parked"


def _doctor_retired_state(home):
    """Report state a RETIRED env left in $HOME (issue #21).

    Read-only: doctor never parks anything. A managed config whose
    source-replacement path is missing breaks every cargo command, so it is
    called out with the exact remedy; anything else is just named.
    """
    path = os.path.join(home, ".cargo", "config.toml")
    managed, missing = _env_cargo_config(path)
    if not managed:
        print("Retired env state: none found in $HOME.")
        return
    if missing:
        print(f"Retired env-cargo config: {path} [BROKEN]")
        print(f"  source replacement absent: {', '.join(missing)}")
        print("  every cargo command fails until it goes: `loadout install` parks it as")
        print(f"  {os.path.basename(path)}.stale-env-cargo, or delete it yourself.")
    else:
        # "absent", not "missing"/"unresolved": tests/check-installer greps
        # doctor's output for those words to mean a REPO defect, and this line
        # reports host state that is benign.
        print(f"Retired env-cargo config: {path} (kept -- it names no absent directory)")
    print()


def eprint(*args):
    print(*args, file=sys.stderr)


def warn(msg):
    eprint(f"  WARNING: {msg}")


def _find_tool(*candidates):
    """Return the first candidate path that is an executable file, or None."""
    for path in candidates:
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


def _archive_matches_dest(archive_file, dest_file):
    """True iff decompressed archive_file is byte-identical to dest_file.

    Used to skip deferred-binary install when the bundled archive matches
    what's already on disk (avoids spawning the pending-ops daemon for a
    no-op). Returns False on any I/O error rather than raising.
    """
    if not os.path.isfile(dest_file):
        return False
    try:
        with lzma.open(archive_file, "rb") as src, open(dest_file, "rb") as dst:
            while True:
                a = src.read(64 * 1024)
                b = dst.read(64 * 1024)
                if a != b:
                    return False
                if not a:
                    return True
    except OSError, EOFError, lzma.LZMAError:
        return False


# --- install stamps (ROB-6) --------------------------------------------------
# A no-op `install @shared --dest-dir` over a tree it had just installed took
# 207 s (2026-10-28; the fresh install took 202 s): every runtime archive was
# re-extracted, every bin/lib archive decompressed just to compare it with the
# installed copy, and the plugin stash re-extracted. A step that placed files
# now leaves a stamp, and a later install whose stamp still matches skips it.
#
# uv tool venvs are stamped too (uv-tool/<dist>.json): `uv tool install` MUST
# carry --force (without it uv no-ops on an already-installed tool whatever the
# bundled wheel carries -- see install_python_tools), so every install re-ran a
# ~24 s reinstall of every selected tool even when nothing had changed. The
# stamp records the tool's wheel digest plus a state scan of the venv tree, so
# a stamped tool is provably what this installer produced and skips uv.
_IGNORE_INSTALL_STAMPS = False  # set by `reinstall`: every step does its full work
_STAMP_VERSION = 1
_INSTALLER_DIGEST = None


def _stamp_key(*parts):
    """Key for a multi-file step: the parts (source hashes, destination,
    registry entry) plus this installer's own sha256, so a stamp written by
    any other installer version -- whose extraction or relocation logic may
    differ -- never matches."""
    global _INSTALLER_DIGEST
    if _INSTALLER_DIGEST is None:
        _INSTALLER_DIGEST = _sha256_file(os.path.abspath(__file__))
    blob = json.dumps([_STAMP_VERSION, _INSTALLER_DIGEST, *parts], sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


def _file_state(path):
    """Comparable state of an installed entry: a regular file's
    [size, mtime_ns, inode, mode] (any rewrite or inode swap changes it; the
    mode because the installer owns its tree's modes, so a hand `chmod a-w`
    must not survive an install), a symlink's target; None when absent or
    anything else."""
    try:
        st = os.lstat(path)
    except OSError:
        return None
    if stat.S_ISLNK(st.st_mode):
        return ["l", os.readlink(path)]
    if stat.S_ISREG(st.st_mode):
        return ["f", st.st_size, st.st_mtime_ns, st.st_ino, stat.S_IMODE(st.st_mode)]
    return None


class _InstallStamps:
    """Install stamps under <prefix>/.loadout-stamps/: proof that this
    installer already placed exactly these source bytes, and that nothing has
    touched them since.

    files.json maps each single installed file (bins, libs, parsers, fonts) to
    a digest of its source (the archive's sha256; for a font, the zip's plus the
    member name) and the dest's _file_state() right after it was written. <group>/<name>.json
    covers one multi-file step (a runtime archive, the plugin stash): a
    _stamp_key() plus every placed entry's state once the step finished
    (relocation included). uv tool venvs use the same slot with a different
    body: {"key": ..., "tree": [...]} -- the tree-wide scan of a venv that no
    named-file list can describe (tree_current/record_tree). A stamp is only a
    shortcut -- missing, unreadable or mismatched means do the full step -- and
    `reinstall` ignores them all (_IGNORE_INSTALL_STAMPS)."""

    def __init__(self, prefix):
        self.dir = os.path.join(prefix, ".loadout-stamps")
        self._files = None
        self._dirty = False

    @staticmethod
    def _load(path):
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except OSError, ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    @staticmethod
    def _store(path, data):
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            _write_stream_atomic(io.BytesIO(json.dumps(data, sort_keys=True).encode()), path, 0o644)
        except OSError:
            pass  # a lost stamp only costs the next install a full step

    def _file_map(self):
        if self._files is None:
            self._files = self._load(os.path.join(self.dir, "files.json"))
        return self._files

    def file_current(self, dest, src_digest):
        """dest is untouched since record_file(dest, src_digest) saw it."""
        if _IGNORE_INSTALL_STAMPS:
            return False
        entry = self._file_map().get(os.path.abspath(dest))
        return isinstance(entry, dict) and entry.get("src") == src_digest and entry.get("state") == _file_state(dest)

    def record_file(self, dest, src_digest):
        state = _file_state(dest)
        if state is not None:
            self._file_map()[os.path.abspath(dest)] = {"src": src_digest, "state": state}
            self._dirty = True

    def save(self):
        if self._dirty:
            self._store(os.path.join(self.dir, "files.json"), self._files)
            self._dirty = False

    def _step_path(self, group, name):
        return os.path.join(self.dir, group, name + ".json")

    def step_current(self, group, name, key, root):
        if _IGNORE_INSTALL_STAMPS:
            return False
        data = self._load(self._step_path(group, name))
        entries = data.get("files")
        if data.get("key") != key or not isinstance(entries, dict) or not entries:
            return False
        return all(_file_state(os.path.join(root, rel)) == state for rel, state in entries.items())

    def step_rels(self, group, name):
        """The entries (relative to the step's root) a recorded step placed."""
        entries = self._load(self._step_path(group, name)).get("files")
        return list(entries) if isinstance(entries, dict) else []

    def forget_step(self, group, name):
        """Drop a step's stamp before redoing the step, so an interrupted
        step can never leave a stamp that vouches for a half-placed tree."""
        with contextlib.suppress(OSError):
            os.unlink(self._step_path(group, name))

    def record_step(self, group, name, key, root, rels):
        entries = {}
        for rel in rels:
            state = _file_state(os.path.join(root, rel))
            if state is None:
                # A placed entry is gone (or not a file/link): the step did
                # not fully land. Stamping the surviving subset would let a
                # later install skip a step whose tree is incomplete --
                # forget any prior stamp and record nothing.
                self.forget_step(group, name)
                return
            entries[rel] = state
        if entries:
            self._store(self._step_path(group, name), {"key": key, "files": entries})

    def tree_current(self, group, name, key, state):
        """The tree scanned at record_tree(group, name, key, state) is unchanged.

        `state` is the caller's own comparable scan (see _uv_tool_tree_state);
        None means "no tree there", which is never current."""
        if _IGNORE_INSTALL_STAMPS:
            return False
        data = self._load(self._step_path(group, name))
        return state is not None and data.get("key") == key and data.get("tree") == state

    def record_tree(self, group, name, key, state):
        """Stamp a whole tree by scan. A tree that is gone (None) is not
        stamped: there is nothing to vouch for."""
        if state is not None:
            self._store(self._step_path(group, name), {"key": key, "tree": state})


def _dest_current(archive_src, dest_file, stamps, mode):
    """True iff dest_file already holds archive_src's bytes at the intended
    mode. A stamp answers without decompressing; a miss falls back to the
    byte compare and, on a match AT THE INTENDED MODE, seeds the stamp.

    The mode condition is load-bearing: the fallback used to re-stamp a
    hand-chmod'ed dest as current (recording its wrong mode), so mode
    healing -- and `reinstall`, which must rewrite everything -- silently
    stopped applying to that file forever. Under _IGNORE_INSTALL_STAMPS
    neither the stamp nor the byte compare answers."""
    if _IGNORE_INSTALL_STAMPS:
        return False
    digest = _sha256_file(archive_src)
    if stamps.file_current(dest_file, digest):
        return True
    if not _archive_matches_dest(archive_src, dest_file):
        return False
    try:
        if stat.S_IMODE(os.lstat(dest_file).st_mode) != mode:
            return False
    except OSError:
        return False
    stamps.record_file(dest_file, digest)
    return True


def _fsync_dir(dirpath):
    """fsync a directory so a rename into it is durable across power loss."""
    try:
        fd = os.open(dirpath, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def write_archive_atomic(archive_file, dest_file, mode):
    """Decompress archive_file into dest_file via an atomic rename.

    Writing through a temp file in the same directory means the rename is
    always on the same filesystem (no EXDEV) and the running process keeps
    its mmap to the old inode -- preventing SIGBUS when overwriting in-use
    shared libraries.
    """
    dest_dir = os.path.dirname(dest_file)
    fd, tmp_path = tempfile.mkstemp(dir=dest_dir, prefix=".archive-tmp.")
    try:
        with os.fdopen(fd, "wb") as tmp_fh, lzma.open(archive_file, "rb") as src_fh:
            shutil.copyfileobj(src_fh, tmp_fh)
            tmp_fh.flush()
            os.fsync(tmp_fh.fileno())
        os.chmod(tmp_path, mode)
        os.rename(tmp_path, dest_file)
        tmp_path = None
        _fsync_dir(dest_dir)
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _write_stream_atomic(fileobj, dest, mode):
    """Write fileobj's bytes to dest by inode swap: a same-directory temp file,
    then os.replace. The write_archive_atomic rule for every installed file: a
    process holding the old file mmap'd keeps the old inode (no SIGBUS, no
    mixed pages), and a running executable is replaced without ETXTBSY. A
    directory in the way is removed first."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(dest) or ".", prefix=".loadout-tmp.")
    try:
        with os.fdopen(fd, "wb") as out:
            shutil.copyfileobj(fileobj, out)
            out.flush()
            os.fsync(out.fileno())
        os.chmod(tmp, mode)
        if os.path.isdir(dest) and not os.path.islink(dest):
            remove_path(dest)
        os.replace(tmp, dest)
        tmp = None
        _fsync_dir(os.path.dirname(dest) or ".")
    finally:
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _copy_atomic(src, dest, mode):
    """_write_stream_atomic from a source file."""
    with open(src, "rb") as fh:
        _write_stream_atomic(fh, dest, mode)


class ContentVerificationError(Exception):
    """A payload file's sha256 does not match the committed .content-manifest."""


_VERIFY_CONTENT = True  # set False by install/upgrade --no-verify
_ALLOW_ONLINE_PLUGIN_SYNC = False  # set True by install/upgrade --allow-online-plugin-sync
# Per-install roots, set by cmd_install: SimpleNamespace(user_home, install_root,
# env_home, shared_prefix, staging). None outside an install (helper fallbacks).
_INSTALL_PATHS = None
_CONTENT_MANIFEST = None  # {repo-rel-path: sha256}; lazy-loaded
_CONTENT_MANIFEST_REPO = None


_SHA256_MEMO = {}


def _sha256_file(path):
    """sha256 of a file, hashed once per run: verification, install stamps and
    pending-op pruning all ask for the same payload files. Keyed on the file's
    identity and (size, mtime_ns), so a file rewritten mid-run is re-hashed."""
    st = os.stat(path)
    memo_key = (os.path.abspath(path), st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
    digest = _SHA256_MEMO.get(memo_key)
    if digest is None:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(chunk)
        digest = _SHA256_MEMO[memo_key] = h.hexdigest()
    return digest


def _load_content_manifest(repo_dir):
    """Load .content-manifest, then .content-manifest.fetched on top of it.

    .content-manifest is the committed allowlist, covered by the signed release tag.
    .content-manifest.fetched (gitignored) records payload that is NOT shipped in the
    repo -- today just the nvim plugin stash, which is a 328 MB release ASSET rather
    than a git payload (committing it added ~328 MB to history on every refresh).

    A fetched entry is written ONLY by ./tools/fetch-stash, and only after it has verified the
    downloaded bytes against sha256sums.txt from the release, which is itself covered by
    the signed tag. So the trust chain is unbroken:

        signed tag -> sha256sums.txt -> stash bytes -> .content-manifest.fetched

    The allowlist property is preserved: _verify_source_files still hard-errors on any
    file that appears in NEITHER manifest. Nothing is trusted that was not verified.
    """
    global _CONTENT_MANIFEST, _CONTENT_MANIFEST_REPO
    _CONTENT_MANIFEST_REPO = repo_dir
    _CONTENT_MANIFEST = {}
    for index, name in enumerate((".content-manifest", ".content-manifest.fetched")):
        path = os.path.join(repo_dir, name)
        if not os.path.isfile(path):
            continue
        with open(path) as fh:
            lines = fh.read().splitlines()
        for line in lines:
            if not line or line.startswith("#"):
                continue
            parts = line.split(None, 2)
            if len(parts) == 3 and parts[0] == "sha256":
                if index == 1 and parts[2] in _CONTENT_MANIFEST:
                    # Fetched entries may only ADD paths (the stash). Letting
                    # them override a signed entry would let a local
                    # .fetched writer re-hash ANY payload file, breaking the
                    # signed-tag trust chain at its strongest link.
                    warn(
                        f".content-manifest.fetched entry for {parts[2]} ignored: "
                        "already covered by the signed .content-manifest"
                    )
                    continue
                _CONTENT_MANIFEST[parts[2]] = parts[1]


def _verify_source_files(files):
    """Hash each on-disk source file against .content-manifest. Raises
    ContentVerificationError on any mismatch. Files with no manifest entry are
    a hard error too (an unlisted payload file must not be silently trusted).
    Skips entirely when verification is disabled or no manifest was loaded."""
    if not _VERIFY_CONTENT or not _CONTENT_MANIFEST:
        return
    for f in files:
        rel = os.path.relpath(f, _CONTENT_MANIFEST_REPO)
        expected = _CONTENT_MANIFEST.get(rel)
        if expected is None:
            raise ContentVerificationError(f"payload file not in .content-manifest: {rel}")
        actual = _sha256_file(f)
        if actual != expected:
            raise ContentVerificationError(
                f"sha256 mismatch for {rel}: manifest {expected[:12]}.. != disk {actual[:12]}.."
            )


def _verify_tree(src_dir):
    """_verify_source_files over every regular file under src_dir (skipping
    .git). For phases that copy or sync a whole payload tree rather than
    resolving single artifacts: Tree-sitter parsers and queries, the vendored
    nvim-treesitter Lua. Raises ContentVerificationError."""
    files = []
    for root, dirs, names in os.walk(src_dir):
        dirs[:] = sorted(d for d in dirs if d != ".git")
        for name in sorted(names):
            path = os.path.join(root, name)
            if os.path.isfile(path) and not os.path.islink(path):
                files.append(path)
    _verify_source_files(files)


class _PartsReader(io.RawIOBase):
    """Read-only, seekable view of chunk files (`<name>.part-000`, `-001`, ...)
    as one file, so zipfile can read a chunked font zip in place -- no rejoined
    copy is ever written to the temp root. `name` is the logical path."""

    def __init__(self, logical, parts):
        super().__init__()
        self.name = logical
        self._files = []
        self._starts = []
        size = 0
        try:
            for part in parts:
                fh = open(part, "rb")
                self._files.append(fh)
                self._starts.append(size)
                size += os.fstat(fh.fileno()).st_size
        except OSError:
            self.close()
            raise
        self._size = size
        self._pos = 0

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self._pos

    def seek(self, offset, whence=os.SEEK_SET):
        bases = {os.SEEK_SET: 0, os.SEEK_CUR: self._pos, os.SEEK_END: self._size}
        if whence not in bases:
            raise ValueError(f"invalid whence ({whence}, must be os.SEEK_SET, os.SEEK_CUR, or os.SEEK_END)")
        self._pos = max(0, bases[whence] + offset)
        return self._pos

    def readinto(self, buf):
        # Fill buf completely unless EOF: zipfile treats a short header read as
        # a truncated file, and a read can straddle a part boundary.
        view = memoryview(buf).cast("B")
        done = 0
        while done < len(view) and self._pos < self._size:
            i = 0
            while i + 1 < len(self._starts) and self._starts[i + 1] <= self._pos:
                i += 1
            fh = self._files[i]
            end = self._starts[i + 1] if i + 1 < len(self._starts) else self._size
            fh.seek(self._pos - self._starts[i])
            got = fh.readinto(view[done : done + min(len(view) - done, end - self._pos)])
            if not got:
                break
            done += got
            self._pos += got
        return done

    def close(self):
        for fh in self._files:
            fh.close()
        self._files = []
        super().close()


class _ArchiveStore:
    """Transparent split-archive resolver and directory scanner.

    Tracks temp files created when rejoining split parts and removes them
    on process exit.
    """

    def __init__(self):
        self._tmpfiles = []
        atexit.register(self._cleanup)

    def resolve(self, path):
        """Return real filesystem path for logical archive path.

        Returns *path* directly when it exists as a plain file.
        When *path* does not exist but ``path + ".part-000"`` does, rejoins
        all ``.part-NNN`` siblings into a temp file and returns that path.
        Returns ``None`` when neither the file nor its parts are present.
        """
        if os.path.isfile(path):
            # Verify the as-stored bytes against the committed manifest before
            # anything decompresses/extracts them.
            _verify_source_files([path])
            return path
        part0 = path + ".part-000"
        if not os.path.isfile(part0):
            return None
        parts = glob_paths_glob(glob.escape(path) + ".part-*")
        # Hash each chunk as stored -- the manifest records per-chunk sha256.
        _verify_source_files(parts)
        # Dot-hidden prefix: never matches the `clean --all` temp-root sweep
        # ("loadout-*"), so a concurrent clean cannot delete a mid-extraction
        # temp from another running install.
        fd, tmp = tempfile.mkstemp(
            prefix=".loadout-rejoin.",
            suffix="." + os.path.basename(path),
            dir=_tmp_root(),
        )
        self._tmpfiles.append(tmp)
        with os.fdopen(fd, "wb") as out:
            for p in parts:
                with open(p, "rb") as inp:
                    shutil.copyfileobj(inp, out)
        return tmp

    def sources(self, path):
        """The on-disk files behind a logical payload path: [path] itself, its
        sorted .part-NNN chunks, or None when neither exists. Nothing is
        verified or rejoined -- for callers that hash before deciding."""
        if os.path.isfile(path):
            return [path]
        if os.path.isfile(path + ".part-000"):
            return glob_paths_glob(glob.escape(path) + ".part-*")
        return None

    def open_logical(self, path):
        """Open a logical payload path for reading, verified, WITHOUT rejoining.

        A plain file is opened directly; a chunked one (``path + ".part-000"``)
        is read through _PartsReader over its parts in order. For readers that
        take a file object (zipfile): nothing lands in the temp root. Returns
        ``None`` when neither the file nor its parts are present."""
        if os.path.isfile(path):
            _verify_source_files([path])
            return open(path, "rb")
        if not os.path.isfile(path + ".part-000"):
            return None
        parts = glob_paths_glob(glob.escape(path) + ".part-*")
        _verify_source_files(parts)
        return _PartsReader(path, parts)

    def release(self, path):
        """Delete a rejoined temp file as soon as its caller is done with it.

        Without this every rejoined runtime archive and font zip stayed in the
        temp root until process exit, so an @shared-all install accumulated
        them all on tmpfs at once. A no-op for anything resolve() did not
        create (a plain payload path)."""
        if path in self._tmpfiles:
            self._tmpfiles.remove(path)
            try:
                os.unlink(path)
            except OSError:
                pass

    def find(self, dir_path):
        """Return sorted list of logical .xz paths in *dir_path*.

        Includes both real .xz files and virtual .xz paths synthesised from
        ``.xz.part-000`` sentinels.  Deduplicates when both exist (real wins).
        """
        seen = set()
        results = []
        for name in sorted(os.listdir(dir_path)):
            if name.endswith(".xz") and ".part-" not in name:
                results.append(os.path.join(dir_path, name))
                seen.add(name)
            elif name.endswith(".xz.part-000"):
                base = name[: -len(".part-000")]
                if base not in seen:
                    results.append(os.path.join(dir_path, base))
                    seen.add(base)
        return sorted(results)

    def _cleanup(self):
        for p in self._tmpfiles:
            try:
                os.unlink(p)
            except OSError:
                pass


_archive = _ArchiveStore()


def _prepare_wheels_dir(wheels_dir):
    """Return a directory where all wheels are available as whole (non-chunked) files.

    If wheels_dir contains any *.whl.part-000 chunk files, a temp directory is
    created, all wheels (chunked or whole) are assembled there, and its path is
    returned alongside a cleanup callable.  If no chunks exist, returns the
    original wheels_dir directly with a no-op cleanup.

    Usage::

        effective_dir, cleanup = _prepare_wheels_dir(wheels_dir)
        try:
            # pass effective_dir to uv --find-links
        finally:
            cleanup()
    """
    # uv installs whatever --find-links offers, so every wheel and every chunk is
    # hashed against the manifest before uv can see it.
    wheels_glob = glob.escape(wheels_dir)  # a "[" in the repo path is not a pattern
    _verify_source_files(
        sorted(glob.glob(os.path.join(wheels_glob, "*.whl")) + glob.glob(os.path.join(wheels_glob, "*.whl.part-*")))
    )
    chunked = glob.glob(os.path.join(wheels_glob, "*.whl.part-000"))
    if not chunked:
        return wheels_dir, lambda: None

    tmp_dir = tempfile.mkdtemp(prefix=".loadout-wheels.", dir=_tmp_root())

    # Copy whole wheels directly.
    for whl in glob.glob(os.path.join(wheels_glob, "*.whl")):
        shutil.copy2(whl, tmp_dir)

    # Rejoin chunked wheels.
    for part0 in chunked:
        base = part0[: -len(".part-000")]  # logical .whl path
        dest = os.path.join(tmp_dir, os.path.basename(base))
        parts = sorted(glob.glob(glob.escape(base) + ".part-*"))
        print(f"  Rejoining: {os.path.basename(base)} ({len(parts)} parts)")
        with open(dest, "wb") as out:
            for part in parts:
                with open(part, "rb") as inp:
                    shutil.copyfileobj(inp, out)

    def _cleanup():
        shutil.rmtree(tmp_dir, ignore_errors=True)

    return tmp_dir, _cleanup


FINAL_NOTICES = []
INSTALL_RESULTS = []
INSTALL_BLOCKERS = []
_SILENT_AREAS = set()  # area names whose non-FAIL results are omitted from install results table
# Maps an internal phase name to a package name for re-labelling summary-table
# rows when the selection is a single package: "ruff" instead of
# "pre-built binaries", with the phase name demoted to the Detail column.
# Populated by install_prebuilt_binaries; empty for multi-package installs,
# which keep the honest phase-level view.
_RESULT_PKG_LABELS = {}


class InstallRefused(Exception):
    pass


def _is_home_root(home):
    """True when `home` is the real user HOME (the legacy layout).

    A failed realpath means we cannot prove it is a prefix tree, so treat it as
    HOME: keeping '.local' is the conservative choice (it never places files at
    an unexpected depth).
    """
    try:
        return os.path.realpath(home) == os.path.realpath(os.path.expanduser("~"))
    except OSError:
        return True


def _path_under(path, root):
    """True when `path` resolves to `root` or a directory below it."""
    try:
        path = os.path.realpath(path)
        root = os.path.realpath(root)
        return os.path.commonpath([path, root]) == root
    except OSError, ValueError:
        return False


def _path_under_lexical(path, root):
    """True when `path` is `root` or below it WITHOUT resolving symlinks.

    _path_under resolves the whole path, so a symlinked ~/.config makes an
    entrypoint link appear to land outside HOME even when its text points
    inside it."""
    try:
        path = os.path.normpath(os.path.abspath(path))
        root = os.path.normpath(os.path.abspath(root))
        return os.path.commonpath([path, root]) == root
    except ValueError:
        return False


def _local_root(home):
    """Tree holding bin/lib/share under an install root.

    HOME keeps the dotted '.local' (where per-user installs have always lived).
    Every other root is a plain prefix (like /usr/local), so the '.local'
    component is dropped rather than renamed to an un-dotted 'local/'.
    """
    return os.path.join(home, ".local") if _is_home_root(home) else home


def _resolve_install_to(raw, home):
    """Anchor a packages.json 'install_to' (e.g. '~/.local/share/helix') to the
    install root.

    In HOME mode a leading '.local' component stays; for prefix roots it is
    dropped, so '~/.local/x' resolves to '<prefix>/x'. Absolute values pass
    through unchanged.
    """
    if raw.startswith("~"):
        rel = raw[1:].lstrip("/")
    elif os.path.isabs(raw):
        return raw
    else:
        rel = raw
    parts = [p for p in rel.split("/") if p]
    if parts and parts[0] == ".local" and not _is_home_root(home):
        parts.pop(0)
    return os.path.join(home, *parts)


def display_name(path):
    home = os.path.expanduser("~")
    try:
        if path == home:
            return "~"
        if path.startswith(home + os.sep):
            return "~/" + os.path.relpath(path, home)
    except ValueError:
        pass
    return path


def nearest_existing_parent(path):
    path = os.path.abspath(path)
    while path and not os.path.exists(path):
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    return path


def _seal_managed(path):
    """Clear write bits on an installer-managed path (recursive for dirs).

    Managed config and vendored content are replaced by the next install, not
    edited in place: only the user layers stay owner-writable. Read and execute
    bits are kept, so scripts/plugins keep running. Symlinks are skipped (their
    effective permission is the parent directory's).
    """
    try:
        if os.path.islink(path):
            return
        if os.path.isdir(path):
            for entry in os.scandir(path):
                _seal_managed(entry.path)
        mode = stat.S_IMODE(os.stat(path).st_mode)
        if mode & 0o222:
            os.chmod(path, mode & ~0o222)
    except OSError as exc:
        warn(f"could not make managed path read-only: {path}: {exc}")


def _grant_owner_write(path):
    """Enforce the installer's intended permission on one path it owns.

    Every file and directory the installer writes must stay owner-writable:
    copy2/copystat preserve source modes (a read-only source would poison the
    target), and a user-hardened tree (chmod -R a-w) must not break the next
    install or later in-place rewrites (prefix bake, relocation tokens).
    Only bits are ever ADDED (u+w; u+x too for directories so the tree stays
    traversable) -- executable and group/other bits are preserved. Symlinks
    are skipped (effective permission is the parent directory's). Never
    raises: returns True when path is owner-writable afterwards, False when
    the bit could not be set (foreign owner, read-only mount).
    """
    try:
        if os.path.islink(path):
            return True
        if os.path.realpath(path) == os.path.abspath(os.sep):
            return False
        mode = os.stat(path).st_mode
        want = stat.S_IWUSR | (stat.S_IXUSR if os.path.isdir(path) else 0)
        if mode & want == want:
            return True
        os.chmod(path, mode | want)
        return True
    except OSError:
        return False


def _heal_writable_dir(path):
    """Re-add owner-write (+x) to an existing directory, then re-check access."""
    if not os.path.isdir(path) or os.path.islink(path):
        return False
    _grant_owner_write(path)
    return os.access(path, os.W_OK | os.X_OK)


def require_writable_dir(path, thing):
    target = os.path.abspath(path)
    existing = target if os.path.exists(target) else nearest_existing_parent(target)
    if not existing:
        existing = os.path.abspath(os.sep)
    if os.path.exists(target) and not os.path.isdir(target):
        existing = os.path.dirname(target)
    # Self-heal before refusing: the blocking directory may be our own tree
    # marked read-only (user hardening or a previous install from RO sources).
    # Reinstalling over it must stay idempotent, so re-add owner-write when we
    # can and only refuse when we cannot (foreign owner, read-only mount).
    if (not os.path.isdir(existing) or not os.access(existing, os.W_OK | os.X_OK)) and not _heal_writable_dir(existing):
        raise InstallRefused(f"{thing} target directory is not writable: {display_name(existing)}")
    if os.path.isdir(target) and not os.access(target, os.W_OK | os.X_OK) and not _heal_writable_dir(target):
        raise InstallRefused(f"{thing} target directory is not writable: {display_name(target)}")


def require_writable_parent(path, thing):
    require_writable_dir(os.path.dirname(os.path.abspath(path)) or ".", thing)


def record_result(thing, status, detail=""):
    INSTALL_RESULTS.append((thing, status, detail))


_INTERRUPT_REQUESTED = False
_INTERRUPT_PHASE = None  # "backup" while backup_existing is running, else None
_ACTIVE_BACKUP_DIR = None  # set by backup_existing for sigint cleanup
_ACTIVE_SUBPROCESS = None  # set by run() so handler can SIGTERM child before cleanup
_FOLLOW_SYMLINKS = "auto"  # "yes"|"no"|"auto" -- set by --install-follows-symlinks


def _sigint_handler(signum, frame):
    global _INTERRUPT_REQUESTED
    if _INTERRUPT_PHASE == "backup":
        eprint("\n^C during backup -- removing partial backup and exiting.")
        # Kill any active subprocess still writing into the backup dir.
        # so cleanup doesn't race against its writes. Use os.kill rather than
        # proc.wait() since main thread is already blocked inside communicate().
        proc = _ACTIVE_SUBPROCESS
        if proc is not None:
            try:
                os.kill(proc.pid, signal.SIGKILL)
            except OSError:
                pass
            # Brief settle so the kernel reaps the writes already in flight.
            time.sleep(0.1)
        if _ACTIVE_BACKUP_DIR and os.path.isdir(_ACTIVE_BACKUP_DIR):
            try:
                shutil.rmtree(_ACTIVE_BACKUP_DIR)
                eprint(f"Removed: {_ACTIVE_BACKUP_DIR}")
            except OSError as exc:
                eprint(f"Warning: could not remove {_ACTIVE_BACKUP_DIR}: {exc}")
        _close_run_log("interrupted-during-backup")
        # Silence any post-mortem death-rattle from dying subprocesses
        # "broken pipe" on stderr) -- the install is already aborted, the noise is just noise.
        try:
            sys.stderr.flush()
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, 2)
            os.close(devnull)
        except OSError:
            pass
        sys.exit(130)
    if _INTERRUPT_REQUESTED:
        eprint("\n^C^C -- force exit.")
        _close_run_log("interrupted-force")
        sys.exit(130)
    _INTERRUPT_REQUESTED = True
    eprint("\n^C received -- finishing current step then exiting. (Press Ctrl-C again to force quit.)")


@contextlib.contextmanager
def _interruptible_prompt():
    """Make Ctrl-C raise KeyboardInterrupt while waiting at a prompt.

    _sigint_handler only records the request, so input() resumed and a bare
    ENTER then accepted the very thing the user had just tried to abort. A ^C
    already pending when the prompt comes up aborts too."""
    previous = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        if _INTERRUPT_REQUESTED:
            raise KeyboardInterrupt
        yield
    finally:
        signal.signal(signal.SIGINT, previous)


def run_install_step(thing, func, *args, **kwargs):
    silent = kwargs.pop("silent", False)
    if silent:
        _SILENT_AREAS.add(thing)
    # No eager "Installing X..." banner -- phases that do work print their own
    # concise line; phases that no-op stay silent (package-manager style).
    try:
        result = func(*args, **kwargs)
        if not any(row[0] == thing for row in INSTALL_RESULTS):
            record_result(thing, "OK", "")
    except InstallRefused as exc:
        warn(str(exc))
        record_result(thing, "FAIL", str(exc))
        result = None
    except KeyboardInterrupt:
        record_result(thing, "FAIL", "interrupted by user (Ctrl-C)")
        global _INTERRUPT_REQUESTED
        _INTERRUPT_REQUESTED = True
        result = None
    except (OSError, subprocess.CalledProcessError) as exc:
        if isinstance(exc, OSError) and exc.errno == errno.ETXTBSY:
            path = _os_error_path(exc)
            artifact = os.path.basename(os.path.normpath(path)) if path else thing
            record_in_use_blocker(thing, artifact, path)
            detail = f"{thing} failed: in use"
            if path:
                detail += f": {path}"
            warn(detail)
            record_result(thing, "FAIL", detail)
            result = None
            if _INTERRUPT_REQUESTED:
                eprint(f"Stopping after '{thing}' step due to Ctrl-C.")
                print_install_results()
                print_install_blockers()
                _close_run_log(130)
                sys.exit(130)
            return result
        detail = f"{thing} failed: {exc}"
        warn(detail)
        traceback.print_exc()
        record_result(thing, "FAIL", detail)
        result = None
    except (RuntimeError, tarfile.TarError, zipfile.BadZipFile, ValueError, lzma.LZMAError, EOFError) as exc:
        # A bad archive (unsafe member, corrupt tar/zip/xz) or bad value must be
        # one FAIL row, not a traceback that aborts every later phase and the
        # summary. lzma.LZMAError is not an OSError (bz2's corrupt-stream error
        # was), and a truncated xz raises EOFError, so both belong here. The
        # traceback goes to the run log for diagnosis.
        detail = f"{thing} failed: {type(exc).__name__}: {exc}"
        warn(detail)
        _log("".join(traceback.format_exception(exc)))
        record_result(thing, "FAIL", detail)
        result = None
    if _INTERRUPT_REQUESTED:
        eprint(f"Stopping after '{thing}' step due to Ctrl-C.")
        print_install_results()
        print_install_blockers()
        _close_run_log(130)
        sys.exit(130)
    return result


def skipped(reason, consequence=None):
    # Intentionally silent on the console. A phase that is not selected (or has
    # no artifact to install) is not news -- package managers don't announce what
    # they skipped. Genuine problems go through warn()/FAIL rows/the blockers
    # table instead. The reason/consequence still land in the run-log so a
    # post-mortem can see why a phase did nothing.
    if consequence:
        _log(f"skipped: {reason} -- {consequence}")
    else:
        _log(f"skipped: {reason}")


# --- run-log: when invoked from inside a repo clone, tee every print/eprint
# and every subprocess invocation into repo/.loadout-logs/install-<ts>-<pid>.log
# so an AI assistant (or the user) can review post-mortem. Setup happens in
# main() once we know repo_dir; before then this stays None and is a no-op.
_RUN_LOG_FILE = None
_RUN_LOG_PATH = ""


def _log(msg):
    """Append one timestamped line to the run-log if it is open."""
    if _RUN_LOG_FILE is None:
        return
    try:
        ts = datetime.datetime.now().strftime("%H:%M:%S.%f")[:-3]
        _RUN_LOG_FILE.write(f"[{ts}] {msg}\n")
        _RUN_LOG_FILE.flush()
    except OSError, ValueError:
        pass


class _TeeStream:
    """Wraps a stdio stream; mirrors output into the run-log with timestamps."""

    def __init__(self, original, kind):
        self._original = original
        self._kind = kind
        self._buf = ""

    def write(self, s):
        self._original.write(s)
        if _RUN_LOG_FILE is None:
            return
        self._buf += s
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            try:
                ts = datetime.datetime.now().strftime("%H:%M:%S.%f")[:-3]
                _RUN_LOG_FILE.write(f"[{ts}] [{self._kind}] {line}\n")
                _RUN_LOG_FILE.flush()
            except OSError, ValueError:
                pass

    def flush(self):
        self._original.flush()
        if _RUN_LOG_FILE is not None:
            try:
                _RUN_LOG_FILE.flush()
            except OSError, ValueError:
                pass

    def __getattr__(self, name):
        return getattr(self._original, name)


def _tmp_user():
    """Name for per-user temp-root state. getpass.getuser() raises OSError when
    USER/LOGNAME are unset and the uid has no passwd entry (containers, env -i),
    and the installer must still start there, so fall back to the uid."""
    try:
        return getpass.getuser()
    except OSError, KeyError:
        return str(os.getuid())


def _group_is_private(gid):
    """True when gid is this user's private group (UPG: a group named after
    the user), so its group write bit lets nobody else in."""
    try:
        return grp.getgrgid(gid).gr_name == pwd.getpwuid(os.getuid()).pw_name
    except KeyError:
        return False


def _secure_private_dir(path):
    """True when `path` is a directory only this user can write: created 0700
    when absent, otherwise a real directory (never a symlink) owned by our uid
    that no one else could have written, tightened to 0700. Anything else
    warns and returns False.

    RHEL's UPG umask 002 leaves our own dirs 0775 with our PRIVATE group, so
    that group write bit is ours to remove. Other write, or group write with a
    shared group (a site umask 002 with a team primary group), is refused and
    left alone: tightening would trust content a co-tenant may already have
    planted (a newer bin/eza the bash wrapper keeps reusing, .pyc files,
    pending.json).

    The temp root is shared and world-writable, and our state lives at
    predictable names there, so a co-tenant can create the path first. Using
    such a directory would hand them the files we write and, for the pending
    dir, the daemon script we execute."""
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    except OSError as exc:
        warn(f"could not create {path}: {exc}")
        return False
    try:
        st = os.lstat(path)
    except OSError as exc:
        warn(f"could not stat {path}: {exc}")
        return False
    if (
        not stat.S_ISDIR(st.st_mode)
        or st.st_uid != os.getuid()
        or st.st_mode & stat.S_IWOTH
        or (st.st_mode & stat.S_IWGRP and not _group_is_private(st.st_gid))
    ):
        warn(f"{path} is not private to this user (owner/mode/symlink); not using it")
        return False
    if stat.S_IMODE(st.st_mode) != 0o700:
        try:
            os.chmod(path, 0o700)
        except OSError as exc:
            warn(f"could not tighten {path} to 0700: {exc}")
            return False
    return True


def _open_private_append(path):
    """Open `path` for appending without following a symlink, creating it 0600.
    Returns None when the open fails or the file belongs to someone else, so a
    pre-planted file in the shared temp root never receives our output."""
    try:
        # O_NONBLOCK first: a pre-planted FIFO would otherwise block this
        # open forever (no reader), hanging every install before it starts.
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, 0o600)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if st.st_uid != os.getuid() or not stat.S_ISREG(st.st_mode):
            os.close(fd)
            return None
        # Regular file confirmed: restore blocking writes for the fdopen.
        flags = fcntl.fcntl(fd, fcntl.F_GETFL)
        fcntl.fcntl(fd, fcntl.F_SETFL, flags & ~os.O_NONBLOCK)
        return os.fdopen(fd, "a", buffering=1)
    except OSError:
        os.close(fd)
        return None


# Per-user suffix on shared temp-root state so concurrent users on one farm node
# don't collide on (or fail to open) each other's log/pending files.
_TMP_USER = _tmp_user()

_RUN_LOG_FIXED_PATH = _tmp_path(f"loadout.{_TMP_USER}.log")


def _setup_run_log(repo_dir, argv):
    """If repo_dir is a git clone, append this run's activity to the single
    rolling per-user log file (see _RUN_LOG_FIXED_PATH)."""
    global _RUN_LOG_FILE, _RUN_LOG_PATH
    if not os.path.isdir(os.path.join(repo_dir, ".git")):
        return
    _RUN_LOG_PATH = _RUN_LOG_FIXED_PATH
    _RUN_LOG_FILE = _open_private_append(_RUN_LOG_PATH)
    if _RUN_LOG_FILE is None:
        sys.stderr.write(f"Note: not logging to {_RUN_LOG_PATH} (cannot open it, or it is a symlink/not ours)\n")
        return
    # Per-run header -- separator + metadata so successive runs are distinguishable
    # when grep-ing/tailing the rolling log.
    _RUN_LOG_FILE.write("\n")
    _RUN_LOG_FILE.write("================================================================\n")
    _RUN_LOG_FILE.write("# loadout run\n")
    _RUN_LOG_FILE.write(f"# started: {datetime.datetime.now().isoformat()}\n")
    _RUN_LOG_FILE.write(f"# repo:    {repo_dir}\n")
    _RUN_LOG_FILE.write("# argv:    {}\n".format(" ".join(argv)))
    _RUN_LOG_FILE.write(f"# pid:     {os.getpid()}\n")
    _RUN_LOG_FILE.write(f"# cwd:     {os.getcwd()}\n")
    _RUN_LOG_FILE.write("================================================================\n")
    _RUN_LOG_FILE.flush()
    # Replace stdio so all print/eprint output flows in.
    sys.stdout = _TeeStream(sys.stdout, "out")
    sys.stderr = _TeeStream(sys.stderr, "err")
    # No "Run log: ..." print -- path is fixed per user (_RUN_LOG_FIXED_PATH).


def _close_run_log(exit_code):
    global _RUN_LOG_FILE
    if _RUN_LOG_FILE is None:
        return
    try:
        _RUN_LOG_FILE.write("#\n")
        _RUN_LOG_FILE.write(f"# ended:   {datetime.datetime.now().isoformat()}\n")
        _RUN_LOG_FILE.write(f"# exit:    {exit_code}\n")
        _RUN_LOG_FILE.flush()
        _RUN_LOG_FILE.close()
    except OSError, ValueError:
        pass
    _RUN_LOG_FILE = None


def run(cmd, cwd=None, env=None, check=True, stdout=None, stderr=None, timeout=None):
    """Run cmd in its own session. On timeout the WHOLE session is killed
    (os.killpg: the child may have spawned helpers, e.g. nvim's git jobs),
    reaped, and subprocess.TimeoutExpired is re-raised."""
    global _ACTIVE_SUBPROCESS
    # start_new_session=True isolates the child from the terminal's process group
    # so a Ctrl-C at the keyboard only reaches the installer, not child processes.
    # The installer's SIGINT handler decides whether to SIGKILL the child (backup
    # cleanup) or let it finish (other steps).
    if _RUN_LOG_FILE is not None:
        _log(f"subprocess.run: cwd={cwd or os.getcwd()} cmd={cmd}")
    _t0 = time.time()
    proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=stdout, stderr=stderr, start_new_session=True)
    _ACTIVE_SUBPROCESS = proc
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        proc.communicate()
        if _RUN_LOG_FILE is not None:
            _log(f"subprocess.timeout after {timeout}s cmd={cmd[0] if cmd else ''}")
        raise
    finally:
        _ACTIVE_SUBPROCESS = None
    if _RUN_LOG_FILE is not None:
        _log(
            "subprocess.done rc={} dur={:.2f}s cmd={}".format(proc.returncode, time.time() - _t0, cmd[0] if cmd else "")
        )
    if check and proc.returncode != 0:
        raise subprocess.CalledProcessError(proc.returncode, cmd, output=out, stderr=err)
    completed = subprocess.CompletedProcess(cmd, proc.returncode, stdout=out, stderr=err)
    return completed


def output(cmd, cwd=None, env=None, check=True):
    if _RUN_LOG_FILE is not None:
        _log(f"subprocess.output: cwd={cwd or os.getcwd()} cmd={cmd}")
    proc = subprocess.run(cmd, cwd=cwd, env=env, check=check, capture_output=True)
    if _RUN_LOG_FILE is not None:
        _log("subprocess.output done rc={} cmd={}".format(proc.returncode, cmd[0] if cmd else ""))
    return proc.stdout.decode("utf-8", "replace")


def _rmtree_healing(path):
    """shutil.rmtree that can delete inside the installer's own sealed trees.

    Managed env config is sealed 0555/0444 (_seal_managed), and nothing can be
    unlinked from a directory without its write bit, so a plain rmtree died
    with PermissionError (snapshot restore; sync_dir dropping a sealed subdir).
    On PermissionError the failing entry's parent and the entry itself get
    owner-write back (_grant_owner_write) and the operation is retried once;
    any other error, or a second failure (foreign owner, read-only mount),
    re-raises.

    A directory rmtree cannot READ (a hardened 000/0100/0300 dir) fails in
    os.open/os.scandir, which take more than a path, and rmtree abandons that
    subtree -- so it gets u+rwx and is removed by a nested rmtree instead."""
    retried = set()

    def _onexc(func, failed, exc):
        if not isinstance(exc, PermissionError):
            raise exc
        _grant_owner_write(os.path.dirname(failed))
        _grant_owner_write(failed)
        if func in (os.unlink, os.rmdir):
            func(failed)
        elif os.path.isdir(failed) and not os.path.islink(failed) and failed not in retried:
            retried.add(failed)
            os.chmod(failed, os.stat(failed).st_mode | stat.S_IRWXU)
            shutil.rmtree(failed, onexc=_onexc)
        else:
            raise exc

    shutil.rmtree(path, onexc=_onexc)


def remove_path(path):
    require_writable_parent(path, "remove")
    if os.path.islink(path) or os.path.isfile(path):
        os.unlink(path)
    elif os.path.isdir(path):
        _rmtree_healing(path)


def lns(target, link_name, unsafe=False, verbose=False):
    require_writable_parent(link_name, "symlink")
    if os.path.lexists(link_name):
        if os.path.isdir(link_name) and not os.path.islink(link_name):
            if not unsafe:
                # Refuse this step, not the whole process: sys.exit here skipped
                # the results table and left the backup uncompressed.
                raise InstallRefused(f"'{link_name}' exists as a directory; not replacing it with a symlink")
            if verbose and not _RICH:
                eprint(f"rm -rf '{link_name}'")
            _rmtree_healing(link_name)
        else:
            if verbose and not _RICH:
                eprint(f"rm -f '{link_name}'")
            os.unlink(link_name)
    if verbose and not _RICH:
        eprint(f"ln -s {target} {link_name}")
    os.symlink(target, link_name)


def mkdirn(base_dir):
    require_writable_dir(os.path.dirname(os.path.abspath(base_dir)), "backup")
    counter = 1
    while True:
        target_dir = f"{base_dir}.{counter}"
        archive = target_dir + ".tar.bz2"
        if not os.path.exists(target_dir) and not os.path.exists(archive):
            try:
                os.makedirs(target_dir)
                return target_dir
            except FileExistsError:
                pass  # concurrent run claimed this number -- keep counting
        counter += 1


def _is_excluded(rel_path, excludes):
    rel_path = rel_path.strip("/")
    if not rel_path:
        return False
    base = os.path.basename(rel_path)
    parts = rel_path.split("/")
    for pattern in excludes or ():
        if fnmatch.fnmatch(rel_path, pattern) or fnmatch.fnmatch(base, pattern):
            return True
        if any(fnmatch.fnmatch(part, pattern) for part in parts):
            return True
    return False


def _copy_tree_item(src, dest, excludes=(), rel_path=""):
    if _is_excluded(rel_path, excludes):
        return
    # Match rsync's behavior for a source entry that disappears between listdir()
    # and copy/stat, which can happen when another session edits generated trees.
    if not os.path.lexists(src):
        return
    if os.path.islink(src):
        if os.path.lexists(dest):
            remove_path(dest)
        ensure_dir(os.path.dirname(dest))
        try:
            link_target = os.readlink(src)
        except FileNotFoundError:
            return
        os.symlink(link_target, dest)
        try:
            shutil.copystat(src, dest, follow_symlinks=False)
        except FileNotFoundError, OSError:
            pass
        return
    if os.path.isdir(src):
        if os.path.lexists(dest) and not os.path.isdir(dest):
            remove_path(dest)
        ensure_dir(dest)
        try:
            names = os.listdir(src)
        except FileNotFoundError:
            return
        for name in names:
            child_rel = os.path.join(rel_path, name) if rel_path else name
            _copy_tree_item(os.path.join(src, name), os.path.join(dest, name), excludes, child_rel)
        try:
            shutil.copystat(src, dest)
        except FileNotFoundError, OSError:
            pass
        # copystat preserves the source dir mode -- a read-only source would
        # leave the target un-enterable for later writes. Enforce intent.
        _grant_owner_write(dest)
        return
    # Inode swap, never remove-then-copy at the final path: an interrupt
    # mid-copy2 used to leave the dest absent or truncated. Mode is the
    # source's bits plus owner-write (the installer rewrites some installed
    # files in place afterwards: shared-prefix bake, relocation tokens).
    ensure_dir(os.path.dirname(dest))
    try:
        _copy_atomic(src, dest, stat.S_IMODE(os.lstat(src).st_mode) | 0o200)
    except FileNotFoundError:
        return


def _capture_source_dep(src):
    """Capture an envs/ source the installer copies, when the marker is armed.

    install_path()/sync_dir() are the choke points for every env-file copy,
    and the T2 `--deps auto` tests must re-run when an env source they install
    changes -- the hole that let `install-env-zsh` stay CACHED PASS across a
    real zshrc edit. The repo root is derived from the repo-local marker file
    (`env -i` in the tests strips env vars, so the marker is the only switch);
    the result is cached per process. Capture is best-effort and diagnostic:
    it must never break an install.
    """
    global _CAPTURE_REPO_DIR
    if _CAPTURE_REPO_DIR is None:
        d = os.path.dirname(os.path.abspath(src))
        found = ""
        while d not in ("", "/"):
            if os.path.exists(os.path.join(d, _DEP_CAPTURE_MARKER)):
                found = d
                break
            d = os.path.dirname(d)
        _CAPTURE_REPO_DIR = found
    if _CAPTURE_REPO_DIR:
        _dep_capture_add([src], _CAPTURE_REPO_DIR)


def sync_dir(src, dest, delete=False, excludes=None):
    _capture_source_dep(src)
    excludes = tuple(excludes or ())
    if os.path.islink(dest):
        require_writable_parent(dest, "copy")
        remove_path(dest)
    src_real = os.path.realpath(src)
    dest_real = os.path.realpath(dest)
    if src_real == dest_real:
        return
    try:
        common = os.path.commonpath([src_real, dest_real])
    except ValueError:
        common = ""
    if common in (src_real, dest_real):
        raise InstallRefused(f"copy source and destination overlap: {display_name(src)} -> {display_name(dest)}")
    require_writable_dir(dest if os.path.isdir(dest) else os.path.dirname(dest), "copy")
    ensure_dir(dest)
    if delete and os.path.isdir(dest):
        try:
            src_names = set(os.listdir(src)) if os.path.isdir(src) else set()
        except FileNotFoundError:
            src_names = set()
        for name in os.listdir(dest):
            if name in src_names or _is_excluded(name, excludes):
                continue
            remove_path(os.path.join(dest, name))
    try:
        names = os.listdir(src)
    except FileNotFoundError:
        return
    for name in names:
        _copy_tree_item(os.path.join(src, name), os.path.join(dest, name), excludes, name)


def install_path(src, dest, links_mode):
    _capture_source_dep(src)
    if links_mode:
        lns(src, dest, verbose=True)
        return

    require_writable_parent(dest, "install")
    if os.path.isdir(src) and not os.path.islink(src):
        if os.path.islink(dest):
            os.unlink(dest)
        ensure_dir(dest, "install")
        sync_dir(src, dest, delete=True)
        _vprint(f"  copy: {src}/ -> {dest}/")
    else:
        parent = os.path.dirname(dest)
        if parent:
            ensure_dir(parent)
        # Inode swap (same rule as _copy_tree_item): never remove-then-copy
        # at the final path. Mode is the source's bits plus owner-write.
        _copy_atomic(src, dest, stat.S_IMODE(os.lstat(src).st_mode) | 0o200)
        _vprint(f"  cp: {src} -> {dest}")


def backup_item(src, dest):
    require_writable_parent(dest, "backup")
    ensure_dir(os.path.dirname(dest))
    _copy_tree_item(src, dest, FONT_EXCLUDES)


def is_wsl():
    try:
        with open("/proc/version") as fh:
            return re.search(r"microsoft|wsl", fh.read(), re.IGNORECASE) is not None
    except OSError:
        return False


def _is_online(timeout=2.0):
    """Return True if we appear to have internet access.

    Checks LOADOUT_ONLINE env var first (set by bash loadout_detect_online).
    Falls back to a direct TCP probe to github.com:443.
    """
    env_val = os.environ.get("LOADOUT_ONLINE", "")
    if env_val == "1":
        return True
    if env_val == "0":
        return False
    try:
        conn = socket.create_connection(("github.com", 443), timeout=timeout)
        conn.close()
        return True
    except OSError:
        return False


_UNAME = _find_tool("/usr/bin/uname")
_LDD = _find_tool("/usr/bin/ldd")
_GETCONF = _find_tool("/usr/bin/getconf")
_PGREP = _find_tool("/usr/bin/pgrep")
_CP = _find_tool("/usr/bin/cp")
_GIT = _find_tool("/usr/bin/git", "/usr/local/bin/git")


def _get_version(repo_dir):
    """Return version string for this installer.

    Tries `git describe --tags --always --long --dirty` from the repo dir --
    `--long` keeps the `-N-g<hash>` suffix even exactly on a tag, so a git
    checkout is always distinguishable from a release tarball. Git-less trees
    (extracted GitHub release source archives) instead read
    `.release-version`, which `git archive` stamps via the export-subst
    attribute as the bare tag; an unexpanded `$Format...` placeholder (plain
    file copy of a checkout) is not a version. Falls back to "unknown".
    """
    if _GIT and os.path.isdir(os.path.join(repo_dir, ".git")):
        try:
            described = output(
                [_GIT, "-C", repo_dir, "describe", "--tags", "--always", "--long", "--dirty"],
                check=False,
            ).strip()
            if described:
                return described
        except OSError, subprocess.CalledProcessError:
            pass
    try:
        with open(os.path.join(repo_dir, ".release-version"), encoding="utf-8") as fh:
            stamped = fh.read().strip()
        if stamped and not stamped.startswith("$Format"):
            return stamped
    except OSError:
        pass
    return "unknown"


def _exes_by_path(path):
    """Return list of PIDs whose /proc/<pid>/exe resolves to path."""
    pids = []
    path = os.path.realpath(path)
    try:
        for entry in os.listdir("/proc"):
            if not entry.isdigit():
                continue
            try:
                exe = os.readlink(f"/proc/{entry}/exe")
            except OSError:
                continue
            # Kernel appends " (deleted)" when the inode was replaced after exec.
            if exe == path or exe == path + " (deleted)":
                pids.append(int(entry))
    except OSError:
        pass
    return pids


def _pid_owner(pid):
    try:
        with open(f"/proc/{pid}/status") as fh:
            for line in fh:
                if line.startswith("Uid:"):
                    uid = int(line.split()[1])
                    if pwd is not None:
                        try:
                            return pwd.getpwuid(uid).pw_name
                        except KeyError:
                            pass
                    return str(uid)
    except OSError, ValueError:
        pass
    return "unknown"


def _pid_command(pid):
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as fh:
            raw = fh.read().rstrip(b"\0")
        if raw:
            cmd = raw.replace(b"\0", b" ").decode("utf-8", "replace")
            return cmd if len(cmd) <= 180 else cmd[:177] + "..."
    except OSError:
        pass
    try:
        with open(f"/proc/{pid}/comm") as fh:
            return fh.read().strip()
    except OSError:
        return "unknown"


def _process_records_for_path(path):
    records = []
    for pid in _exes_by_path(path):
        records.append({"pid": str(pid), "owner": _pid_owner(pid), "command": _pid_command(pid)})
    if not records:
        records.append({"pid": "unknown", "owner": "unknown", "command": "process exited or hidden"})
    return records


def _install_blocker_key(row):
    return (row["area"], row["artifact"], row["path"], row["pid"], row["command"])


def record_in_use_blocker(area, artifact, path):
    """Record processes blocking an install path. Tmux is reported separately."""
    path = os.path.normpath(path) if path else ""
    if artifact == "tmux" or os.path.basename(path) == "tmux":
        return

    seen = {_install_blocker_key(row) for row in INSTALL_BLOCKERS}
    records = (
        _process_records_for_path(path) if path else [{"pid": "unknown", "owner": "unknown", "command": "unknown"}]
    )
    for rec in records:
        row = {
            "area": area,
            "artifact": artifact,
            "path": path,
            "reason": "in use",
            "pid": rec.get("pid", "unknown"),
            "owner": rec.get("owner", "unknown"),
            "command": rec.get("command", "unknown"),
        }
        key = _install_blocker_key(row)
        if key not in seen:
            INSTALL_BLOCKERS.append(row)
            seen.add(key)


def _os_error_path(exc):
    return getattr(exc, "filename", None) or getattr(exc, "filename2", None) or ""


def uname(flag):
    return output([_UNAME, flag]).strip()


def ldd_is_musl():
    if not _LDD:
        return False
    proc = subprocess.run([_LDD, "--version"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    return b"musl" in proc.stdout.lower()


def treesitter_platform_id():
    libc = "musl" if ldd_is_musl() else "glibc"
    return "{}-{}-{}".format(uname("-s").lower(), uname("-m"), libc)


def glibc_version_id():
    if _GETCONF:
        try:
            text = output([_GETCONF, "GNU_LIBC_VERSION"], check=False).strip()
            parts = text.split()
            if len(parts) >= 2:
                return parts[1]
        except OSError:
            pass
    if _LDD:
        proc = subprocess.run([_LDD, "--version"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        match = re.search(rb"[0-9]+\.[0-9]+", proc.stdout)
        if match:
            return match.group(0).decode("ascii")
    return ""


def glibc_version_num(version):
    match = re.match(r"^([0-9]+)\.([0-9]+)", version or "")
    if not match:
        return 0
    return int(match.group(1)) * 1000 + int(match.group(2))


def read_os_release():
    data = {}
    try:
        with open("/etc/os-release") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                data[key] = value.strip().strip('"')
    except OSError:
        pass
    return data


def prebuilt_exact_platform_ids():
    arch = uname("-m")
    if ldd_is_musl():
        return [f"linux.{arch}.musl", f"linux-{arch}-musl"]

    glibc_version = glibc_version_id()
    glibc_id = "glibc{}".format(glibc_version.replace(".", "p")) if glibc_version else ""
    osr = read_os_release()
    distro_id = osr.get("ID", "")
    id_like = osr.get("ID_LIKE", "")
    version_id = osr.get("VERSION_ID", "")
    platform_id = osr.get("PLATFORM_ID", "")
    el_id = ""

    if platform_id.startswith("platform:el"):
        el_id = platform_id[len("platform:") :]
    elif any(
        x in (" " + distro_id + " " + id_like + " ") for x in (" rhel ", " centos ", " almalinux ", " rocky ", " ol ")
    ):
        el_id = "el{}".format(version_id.split(".", 1)[0])

    ids = []
    if el_id and glibc_id:
        ids.append(f"{el_id}.{arch}.{glibc_id}")
    if glibc_id:
        ids.append(f"linux.{arch}.{glibc_id}")
    ids.append(f"linux.{arch}.glibc")
    ids.append(f"linux-{arch}-glibc")
    return ids


def select_prebuilt_platform_dir(root_dir):
    for candidate in prebuilt_exact_platform_ids():
        path = os.path.join(root_dir, candidate)
        if os.path.isdir(path):
            return path

    arch = uname("-m")
    host_num = glibc_version_num(glibc_version_id())
    if not host_num:
        return None

    best_dir = None
    best_num = 0
    if not os.path.isdir(root_dir):
        return None
    for name in os.listdir(root_dir):
        path = os.path.join(root_dir, name)
        if not os.path.isdir(path):
            continue
        if not (fnmatch.fnmatch(name, f"el*.{arch}.glibc*p*") or fnmatch.fnmatch(name, f"linux.{arch}.glibc*p*")):
            continue
        match = re.search(r"\.glibc([0-9]+)p([0-9]+)$", name)
        if not match:
            continue
        build_num = glibc_version_num(f"{match.group(1)}.{match.group(2)}")
        if build_num <= host_num and build_num > best_num:
            best_num = build_num
            best_dir = path
    return best_dir


_PENDING_DIR = _tmp_path(f"loadout-pending-{_TMP_USER}")
_PENDING_TIMEOUT_SECS = 7 * 24 * 3600  # 1 week


def _pending_json_path():
    return os.path.join(_PENDING_DIR, "pending.json")


def _now_utc_iso():
    return datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@contextlib.contextmanager
def _pending_lock():
    """Exclusive flock on pending.lock -- serialises installer and daemon JSON writes."""
    lock_path = os.path.join(_PENDING_DIR, "pending.lock")
    try:
        fh = open(lock_path, "w")
    except OSError as exc:
        # Fail closed: proceeding unlocked lets installer and daemon race
        # pending.json read-modify-write and lose ops silently. The caller
        # surfaces this as a loud failure instead.
        raise OSError(f"cannot open pending lock {lock_path}: {exc}") from exc
    try:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fh, fcntl.LOCK_UN)
        fh.close()


def _read_pending_state():
    """Return (ops_by_dest, last_activity_iso) without holding any lock."""
    try:
        with open(_pending_json_path()) as f:
            data = json.load(f)
        ops = {op["dest"]: op for op in data.get("ops", []) if "dest" in op}
        last_activity = data.get("last_activity", "")
        return ops, last_activity
    except OSError, ValueError:
        return {}, ""


def _write_pending_state(ops_by_dest, last_activity_iso):
    """Atomically write pending.json. Caller must hold _pending_lock()."""
    tmp = _pending_json_path() + ".tmp"
    with open(tmp, "w") as f:
        json.dump(
            {
                "schema_version": 1,
                "last_activity": last_activity_iso,
                "ops": list(ops_by_dest.values()),
            },
            f,
            indent=2,
        )
        f.flush()
        os.fsync(f.fileno())
    os.rename(tmp, _pending_json_path())


def _pid_is_pending_daemon(pid):
    """True iff /proc/<pid>/cmdline names the pending daemon. A saved pid can
    be recycled by an unrelated process long after the daemon died; kill(pid, 0)
    alone would then report a live daemon that does not exist (and never spawn
    a real one)."""
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as fh:
            cmdline = fh.read().decode("utf-8", "replace")
    except OSError:
        return False
    return "loadout-pending-daemon" in cmdline or ("daemon.py" in cmdline and "pending" in cmdline)


def stage_pending_ops(blocked_binaries, bin_dir, dest_bin_dir, repo_dir):
    """Stage blocked binaries to the temp root and spawn the pending-ops daemon."""
    if not blocked_binaries:
        return

    files_dir = os.path.join(_PENDING_DIR, "files")
    if not _secure_private_dir(_PENDING_DIR):
        warn(
            f"pending-ops directory {_PENDING_DIR} is not private (owner/mode/symlink); "
            "deferred binaries were not staged"
        )
        return
    try:
        if not os.path.isdir(files_dir):
            os.makedirs(files_dir)
    except OSError as exc:
        warn(f"could not create pending dir {_PENDING_DIR}: {exc}")
        return

    # Decompress staged files outside the lock (potentially slow I/O).
    # Record the compressed source archive hash at staging time so a later run
    # can tell that an old pending entry's payload went stale (source changed or
    # vanished) and prune it, rather than letting the daemon apply an outdated
    # binary.
    staged_map = {}  # name -> (staged_path, archive_path, src_sha256, staged_sha256)
    for name in sorted(blocked_binaries):
        archive_path = os.path.join(bin_dir, name + ".xz")
        if not os.path.isfile(archive_path):
            continue
        # A fresh file name per staging: the daemon unlinks what it applied,
        # and a fixed name would let that delete a newer staging of this binary.
        staged = None
        try:
            fd, staged = tempfile.mkstemp(prefix=name + ".", dir=files_dir)
            os.close(fd)
            write_archive_atomic(archive_path, staged, 0o755)
        except (OSError, lzma.LZMAError, EOFError) as exc:
            warn(f"could not stage {name}: {exc}")
            if staged is not None:
                with contextlib.suppress(OSError):
                    os.unlink(staged)
            continue
        try:
            src_sha = _sha256_file(archive_path)
            staged_sha = _sha256_file(staged)
        except OSError as exc:
            warn(f"could not hash staged source for {name}: {exc}")
            try:
                os.unlink(staged)
            except OSError:
                pass
            continue
        staged_map[name] = (staged, archive_path, src_sha, staged_sha)
        print(f"  staged pending op: {staged} -> {os.path.join(dest_bin_dir, name)}")

    if not staged_map:
        return

    # Merge into pending.json under lock; new entry supersedes old by dest path.
    # Prune stale entries first: an install_binary entry whose staged file or
    # recorded source archive has disappeared, or whose source archive no longer
    # hashes to what was staged, would otherwise let the daemon eventually
    # install an outdated build. Entries written by older installers (no
    # src_archive field) are left untouched -- the daemon drops them itself when
    # their staged file goes away.
    now = _now_utc_iso()
    with _pending_lock():
        existing, _ = _read_pending_state()
        for dest, op in list(existing.items()):
            if op.get("type") != "install_binary":
                continue
            # src_bz2 is the pre-xz field name: read it so an entry staged by an
            # older installer is still pruned when its payload goes stale.
            src_archive = op.get("src_archive") or op.get("src_bz2")
            if not src_archive:
                continue
            staged = op.get("staged", "")
            stale = not os.path.isfile(staged) or not os.path.isfile(src_archive)
            if not stale:
                try:
                    stale = _sha256_file(src_archive) != op.get("src_sha256")
                except OSError:
                    stale = True
            if stale:
                del existing[dest]
                if staged and os.path.exists(staged):
                    try:
                        os.unlink(staged)
                    except OSError:
                        pass
                warn(f"pruned stale pending op for {os.path.basename(dest)} (payload changed)")
        for name, (staged, archive_path, src_sha, staged_sha) in staged_map.items():
            dest = os.path.join(dest_bin_dir, name)
            superseded = existing.get(dest, {}).get("staged")
            if superseded and superseded != staged:
                with contextlib.suppress(OSError):
                    os.unlink(superseded)
            existing[dest] = {
                "type": "install_binary",
                "dest": dest,
                "staged": staged,
                "mode": 0o755,
                "src_archive": archive_path,
                "src_sha256": src_sha,
                "staged_sha256": staged_sha,
                "block": {"type": "proc_exe_absent", "path": dest},
            }
        _write_pending_state(existing, now)

    # Copy daemon script to pending dir and spawn if not already running.
    daemon_src = os.path.join(repo_dir, PAYLOAD_DIR, "pending-daemon", "loadout-pending-daemon")
    daemon_dst = os.path.join(_PENDING_DIR, "daemon.py")
    daemon_outdated = False
    if os.path.isfile(daemon_src):
        # Executed below with sys.executable: verify it like any payload file.
        _verify_source_files([daemon_src])
        try:
            daemon_outdated = os.path.isfile(daemon_dst) and _sha256_file(daemon_dst) != _sha256_file(daemon_src)
            shutil.copy2(daemon_src, daemon_dst)
        except OSError as exc:
            warn(f"could not copy daemon script: {exc}")
            return
    elif not os.path.isfile(daemon_dst):
        warn(f"daemon script not found at {daemon_src} -- pending ops will not auto-apply")
        return

    # Pidfile check + spawn both happen under the pending lock so two
    # concurrent installs cannot race into spawning two daemons. The daemon
    # only takes this lock once its poll loop starts, long after Popen
    # returns, so holding it here cannot deadlock.
    with _pending_lock():
        pid_file = os.path.join(_PENDING_DIR, "daemon.pid")
        running_pid = None
        try:
            with open(pid_file) as f:
                pid = int(f.read().strip())
            os.kill(pid, 0)
            if _pid_is_pending_daemon(pid):
                running_pid = pid
        except OSError, ValueError:
            pass
        # A daemon from another version may not understand these entries (the
        # pre-staged_sha256 one drops every op), so replace it.
        if running_pid is not None and daemon_outdated:
            try:
                os.kill(running_pid, signal.SIGTERM)
                os.unlink(pid_file)
                running_pid = None
            except OSError as exc:
                warn(f"could not stop the outdated pending-ops daemon (pid {running_pid}): {exc}")
        if running_pid is not None:
            print(f"  pending-ops daemon already running (pid {running_pid})")
            return

        log_file = os.path.join(_PENDING_DIR, "daemon.log")
        log_fh = None
        try:
            log_fh = open(log_file, "a")
            proc = subprocess.Popen(
                [sys.executable, daemon_dst],
                stdout=log_fh,
                stderr=log_fh,
                close_fds=True,
                start_new_session=True,
            )
            print(f"  pending-ops daemon spawned (pid {proc.pid}), log: {log_file}")
        except OSError as exc:
            warn(f"could not spawn pending-ops daemon: {exc}")
        finally:
            if log_fh is not None:
                log_fh.close()


def install_prebuilt_binaries(repo_dir, home, selected_tools=None):
    root_dir = os.path.join(repo_dir, PAYLOAD_DIR)
    dest_bin_dir = os.path.join(_local_root(home), "bin")
    dest_lib64_dir = os.path.join(_local_root(home), "lib64")

    # Single-package selection (e.g. `loadout install ruff`): report this
    # phase's summary row under the package name instead of "pre-built
    # binaries" -- users think in packages, not installer phases.
    if selected_tools is not None and len(selected_tools) == 1:
        _RESULT_PKG_LABELS["pre-built binaries"] = next(iter(selected_tools))

    if not os.path.isdir(root_dir):
        skipped(
            "pre-built binaries (no payload/ directory in repo)",
            "eza, fd, rg, tmux and other bundled tools will NOT be installed",
        )
        record_result("pre-built binaries", "SKIP", "no payload/ directory")
        return set()

    src_dir = select_prebuilt_platform_dir(root_dir)
    if not src_dir:
        skipped(
            "pre-built binaries (no matching platform)",
            "eza, fd, rg, tmux and other bundled tools will NOT be installed",
        )
        eprint("  Checked platform IDs: {}".format(" ".join(prebuilt_exact_platform_ids())))
        record_result("pre-built binaries", "SKIP", "no matching platform")
        return set()

    # blocked_deferred: tmux detected running by exe path -> staged for daemon.
    # blocked_failed: other binaries still in use after 10s retry -> name -> "PID,..." string.
    blocked_deferred = set()
    blocked_failed = {}

    _registry = _load_tool_registry(repo_dir)
    _allowed_bins, _registered_bins = _tool_bin_sets(selected_tools, _registry)
    _allowed_libs, _registered_libs = _tool_lib_sets(selected_tools, _registry)

    if selected_tools is not None and not _allowed_bins and not _allowed_libs:
        # Selection contributes no binary or shared library (e.g. an env-only
        # install) -- don't touch ~/.local/bin or ~/.local/lib64 at all, not even
        # the always-on base libs that only exist to support binaries.
        skipped("pre-built binaries (no binaries or libraries selected)", "")
        record_result("pre-built binaries", "SKIP", "no bin/lib packages selected")
        return set()

    def _bin_selected(stem):
        # Unregistered stems (not claimed by any tool) are always installed.
        return stem not in _registered_bins or stem in _allowed_bins

    def _lib_selected(stem):
        return stem not in _registered_libs or stem in _allowed_libs

    bin_dir = os.path.join(src_dir, "bin")
    _bin_archive_files = []
    _lib64_archive_files = []
    _bins_unchanged = 0
    _libs_unchanged = 0
    stamps = _InstallStamps(_local_root(home))
    if os.path.isdir(bin_dir):
        ensure_dir(dest_bin_dir, "pre-built binaries")
        remove_stale_openssh_clients(dest_bin_dir)
        # Long-running session binaries: detected by exe path (not name), deferred via
        # the pending-ops daemon so the user never has to manually re-run the installer.
        # tmux: server/client must be same version; NFS atomic rename still leaves old
        #       server running with the old inode while new clients exec the new binary.
        # bash: safe to replace live -- write_archive_atomic uses os.rename (atomic inode swap),
        #       so the running shell keeps its old inode and new shells get the new binary.
        #       No bash->bash IPC, so no version-mismatch risk.
        _DEFERRED_BINARIES = {"tmux"}

        _bin_archive_files = sorted(
            f for f in _archive.find(bin_dir) if _bin_selected(os.path.basename(f).removesuffix(".xz"))
        )

        # Don't silently "succeed" when a selected package has no built artifact.
        # Only flag genuine bin packages: skip those whose bins come from a runtime
        # archive (e.g. nodejs -> node.tar.xz) and python-tools (uv launchers).
        if selected_tools is not None:
            _present_stems = {os.path.basename(f).removesuffix(".xz") for f in _archive.find(bin_dir)}
            for _pname in sorted(selected_tools):
                _e = _registry.get(_pname, {})
                if _e.get("kind") != "bin" or _e.get("archive") or "uv_tool" in _e or "uv_tools" in _e:
                    continue
                _claimed = _e.get("bins", [])
                if _claimed and not any(b in _present_stems for b in _claimed):
                    warn(
                        "selected '{}' has no bundled artifact (none of {} present in bin/) -- not installed".format(
                            _pname, "/".join(_claimed[:3]) + ("..." if len(_claimed) > 3 else "")
                        )
                    )
        _bp = _ItemProgress(
            "Installing binaries", (os.path.basename(f).removesuffix(".xz") for f in _bin_archive_files)
        )

        for archive_file in _bin_archive_files:
            dest_file = os.path.join(dest_bin_dir, os.path.basename(archive_file).removesuffix(".xz"))
            name = os.path.basename(dest_file)
            archive_src = _archive.resolve(archive_file)
            if archive_src is None:
                warn(f"skipping {name} -- archive or split parts missing at {archive_file}")
                continue

            _bp.step(name)

            if name in _DEFERRED_BINARIES:
                pids = _exes_by_path(dest_file)
                if pids:
                    # Only defer if the bundled archive actually differs from what's
                    # already installed. Otherwise a no-op rerun would needlessly
                    # spawn a daemon + ask the user to restart their tmux server.
                    if _dest_current(archive_src, dest_file, stamps, 0o755):
                        print(f"  {name} already current, skipping")
                        _bp.advance()
                        continue
                    blocked_deferred.add(name)
                    warn(
                        "skipping {} -- running at {} (PIDs: {})".format(
                            name, dest_file, ", ".join(str(p) for p in pids)
                        )
                    )
                    _bp.advance()
                    continue
                # Not running from this path; attempt install normally and fall through.

            # Skip no-op installs: when dest already byte-identical to the bundled
            # archive, avoid the decompress + atomic-rename + chmod + fsync. Cuts disk
            # churn on re-runs (matters for restic/rsync delta noise downstream).
            # A stamp answers without decompressing (_dest_current).
            if _dest_current(archive_src, dest_file, stamps, 0o755):
                _bins_unchanged += 1
                _vprint(f"  unchanged: {name}")
                _bp.advance()
                continue

            try:
                require_writable_parent(dest_file, "pre-built binaries")
                write_archive_atomic(archive_src, dest_file, 0o755)
            except OSError as exc:
                if exc.errno != errno.ETXTBSY:
                    _bp.stop()
                    raise
                if name in _DEFERRED_BINARIES:
                    # Proactive check passed but rename raced with a new exec; defer anyway.
                    blocked_deferred.add(name)
                    warn(f"could not replace {dest_file} (ETXTBSY race) -- deferring")
                    _bp.advance()
                    continue
                # Non-deferred binary: retry once/second for up to 10 seconds.
                replaced = False
                for _attempt in range(10):
                    time.sleep(1)
                    try:
                        write_archive_atomic(archive_src, dest_file, 0o755)
                        replaced = True
                        break
                    except OSError as retry_exc:
                        if retry_exc.errno != errno.ETXTBSY:
                            _bp.stop()
                            raise
                if not replaced:
                    pids = _exes_by_path(dest_file)
                    pid_str = ", ".join(str(p) for p in pids) if pids else "unknown"
                    blocked_failed[name] = pid_str
                    record_in_use_blocker("pre-built binaries", name, dest_file)
                    warn(f"could not replace {dest_file} after 10s: in use (PIDs: {pid_str})")
                    _bp.advance()
                    continue
            except (lzma.LZMAError, EOFError) as exc:
                # A corrupt or truncated .xz is not an OSError, so it used to
                # escape this loop (and the phase) as an uncaught traceback.
                # One bad artifact is one FAIL row; later binaries and phases
                # still run.
                detail = f"{name}: corrupt archive ({type(exc).__name__})"
                warn(f"{detail}: {exc}")
                record_result("pre-built binaries", "FAIL", detail)
                _bp.advance()
                continue
            stamps.record_file(dest_file, _sha256_file(archive_src))
            if not _bp.active:
                print(f"  xz: {archive_file} -> {dest_file}")
            _bp.advance()

        _bp.stop()

    lib64_dir = os.path.join(src_dir, "lib64")
    if os.path.isdir(lib64_dir):
        ensure_dir(dest_lib64_dir, "pre-built libraries")
        # Remove any previously deployed glibc libs -- they must never be bundled because
        # they must match the system ld-linux.so.2 exactly; a mismatch causes GLIBC_PRIVATE
        # symbol lookup errors at runtime.
        _GLIBC_LIBS = ("libc.so.6", "libm.so.6", "libpthread.so.0", "libdl.so.2", "librt.so.1")
        for _glib in _GLIBC_LIBS:
            _glib_path = os.path.join(dest_lib64_dir, _glib)
            if os.path.isfile(_glib_path):
                os.remove(_glib_path)
                print(f"  removed stale glibc lib: {_glib_path}")
        _lib64_archive_files = sorted(
            f for f in _archive.find(lib64_dir) if _lib_selected(os.path.basename(f).removesuffix(".xz"))
        )
        _lp = _ItemProgress(
            "Installing libraries", (os.path.basename(f).removesuffix(".xz") for f in _lib64_archive_files)
        )
        for archive_file in _lib64_archive_files:
            dest_file = os.path.join(dest_lib64_dir, os.path.basename(archive_file).removesuffix(".xz"))
            archive_src = _archive.resolve(archive_file)
            if archive_src is None:
                warn(f"skipping {os.path.basename(dest_file)} -- archive or split parts missing at {archive_file}")
                continue
            _lp.step(os.path.basename(dest_file))
            # Skip no-op installs: dest already byte-identical to bundled archive.
            if _dest_current(archive_src, dest_file, stamps, 0o644):
                _libs_unchanged += 1
                _vprint(f"  unchanged: {os.path.basename(dest_file)}")
                _lp.advance()
                continue
            require_writable_parent(dest_file, "pre-built libraries")
            try:
                write_archive_atomic(archive_src, dest_file, 0o644)
            except (lzma.LZMAError, EOFError) as exc:
                detail = f"{os.path.basename(dest_file)}: corrupt archive ({type(exc).__name__})"
                warn(f"{detail}: {exc}")
                record_result("pre-built libraries", "FAIL", detail)
                _lp.advance()
                continue
            stamps.record_file(dest_file, _sha256_file(archive_src))
            _vprint(f"  xz: {archive_file} -> {dest_file}")
            _lp.advance()
        _lp.stop()

    # NOTE: the shared-library (ldd) check is deliberately NOT run here. Some binaries
    # link libs that a LATER runtime-archive phase provides -- e.g. zsh needs
    # libzsh-5.9.so, which ships in the zsh runtime's lib/zsh/, extracted after this
    # phase. Running ldd now produced false "this binary may not run" warnings on every
    # @shared install. The check now runs once at the end of the whole install, after
    # every runtime archive has extracted (see the main install flow).
    stamps.save()
    # Test-only dep capture: the ACTUAL bin/lib files this phase processed,
    # including unclaimed lib stems no package declares. See _record_install_deps.
    _dep_capture_add(_bin_archive_files + _lib64_archive_files, repo_dir)

    _bin_count = len(_bin_archive_files)
    _lib_count = len(_lib64_archive_files)
    _unchanged_note = ""
    if _bins_unchanged or _libs_unchanged:
        _unchanged_note = f" ({_bins_unchanged} binaries + {_libs_unchanged} libraries already current, skipped)"
    print(
        f"  Installed {_bin_count} binaries, {_lib_count} libraries from {src_dir} -> {_local_root(home)}/{_unchanged_note}"
    )
    blocked_all = blocked_deferred | set(blocked_failed.keys())
    if blocked_deferred:
        stage_pending_ops(blocked_deferred, bin_dir, dest_bin_dir, repo_dir)
        # Staged for the pending daemon: a successful deferral, not a failure.
        # print_install_results reports it as DEFERRED and cmd_install still
        # exits 0 -- only genuine FAIL rows make the install exit nonzero.
        record_result(
            "pre-built binaries",
            "DEFERRED",
            "in use, staged for later install: {}".format(", ".join(sorted(blocked_deferred))),
        )
    if blocked_failed:
        record_result("pre-built binaries", "FAIL", "in use: {}".format(", ".join(sorted(blocked_failed))))
    # The binaries this run placed (written or already current), for the
    # end-of-install shared-library check.
    installed_bins = {os.path.basename(f).removesuffix(".xz") for f in _bin_archive_files} - blocked_all
    return blocked_deferred, blocked_failed, installed_bins


def install_portable_python(repo_dir, home, selected_tools=None):
    if selected_tools is not None and "portable-python" not in selected_tools:
        skipped("portable Python (portable-python not selected)", "")
        record_result("portable Python", "SKIP", "portable-python not in selected packages")
        return
    root_dir = os.path.join(repo_dir, PAYLOAD_DIR)
    if not os.path.isdir(root_dir):
        skipped("portable Python (no payload/ directory in repo)", "")
        record_result("portable Python", "SKIP", "no payload/ directory")
        return

    src_dir = select_prebuilt_platform_dir(root_dir)
    if not src_dir:
        skipped("portable Python (no matching platform)", "")
        record_result("portable Python", "SKIP", "no matching platform")
        return

    archives = sorted(f for f in os.listdir(src_dir) if f.startswith("portable-python-") and f.endswith(".tar.xz"))
    if not archives:
        skipped(f"portable Python (no portable-python-*.tar.xz in {src_dir})", "")
        record_result("portable Python", "SKIP", "no archive found")
        return

    # Through the store so the archive is hashed against the manifest before
    # anything extracts or runs it (its install.sh is executed below).
    archive = _archive.resolve(os.path.join(src_dir, archives[-1]))
    tmp_dir = tempfile.mkdtemp(prefix=".loadout-python-install.", dir=_tmp_root())
    try:
        print(f"  extracting {archive}...")
        pv_extract_tar(archive, tmp_dir, fresh=True)

        extracted_dirs = [
            os.path.join(tmp_dir, d) for d in os.listdir(tmp_dir) if os.path.isdir(os.path.join(tmp_dir, d))
        ]
        if not extracted_dirs:
            warn("portable Python archive extracted no directories")
            record_result("portable Python", "FAIL", "empty archive")
            return

        installer = os.path.join(extracted_dirs[0], "install.sh")
        if not os.path.isfile(installer):
            warn("portable Python archive missing install.sh")
            record_result("portable Python", "FAIL", "no install.sh")
            return

        prefix = _local_root(home)
        cmd = ["/bin/sh", installer, "--prefix", prefix, "--force", "--no-test"]
        print("  running: {}".format(" ".join(cmd)))
        proc = run(cmd, check=False, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        out = proc.stdout.decode("utf-8", "replace")
        err = proc.stderr.decode("utf-8", "replace")
        for line in out.splitlines():
            print(f"  {line}")
        if proc.returncode != 0:
            for line in err.splitlines():
                eprint(f"  {line}")
            warn(f"portable Python install.sh exited with code {proc.returncode}")
            record_result("portable Python", "FAIL", f"install.sh exit {proc.returncode}")
            return
    finally:
        shutil.rmtree(tmp_dir)

    record_result("portable Python", "OK", "")
    print(f"  Installed portable Python -> {_local_root(home)}/")
    _suite_warn_abi_drift(home)


_SUITE_INSTALL_TO = "~/.local/share/python-loaded"


def _suite_lock_meta(lock_path):
    """The three header lines of requirements.lock.txt."""
    meta = {}
    with open(lock_path, encoding="utf-8") as fh:
        for line in fh:
            if line.startswith("# python-loaded lock "):
                meta["version"] = line.strip().rsplit(" ", 1)[-1]
            elif line.startswith("# abi: "):
                meta["abi"] = line[len("# abi: ") :].strip()
            elif line.startswith("# python: "):
                meta["python"] = line[len("# python: ") :].strip()
    return meta


def _suite_abi(python_bin):
    """`cpython-315` for the given interpreter, or '' when it cannot run."""
    if not os.path.isfile(python_bin):
        return ""
    proc = subprocess.run(
        [python_bin, "-c", "import sys;print(sys.implementation.cache_tag)"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    return proc.stdout.decode("utf-8", "replace").strip() if proc.returncode == 0 else ""


def _suite_abi_error(interp_abi, lock_abi):
    """The hard-fail message for a minor-version mismatch, or ''."""
    if interp_abi == lock_abi:
        return ""
    return (
        f"python-loaded: suite lock is {lock_abi}, interpreter is {interp_abi}. "
        "Regenerate the lock and wheelhouse in the same release that bumps "
        "portable-python (`./build/build-python-loaded.sh`)."
    )


def _suite_stamp_path(dest):
    return os.path.join(dest, "suite.lock.json")


def _suite_stamp_matches(stamp, lock_sha, abi):
    return (
        isinstance(stamp, dict)
        and stamp.get("abi") == abi
        and stamp.get("lock_sha256") == lock_sha
        and stamp.get("schema") == 1
    )


def _suite_python_bin(home):
    """The interpreter to probe and build with.

    `install.sh --force` removes `<prefix>/bin/python3.15` when a new minor
    lands, so the versioned name is absent exactly when the ABI gate must
    speak. The generic `bin/python3` link always points at the shipped
    interpreter (it is also what the uv launcher pins).
    """
    prefix = _local_root(home)
    generic = os.path.join(prefix, "bin", "python3")
    if os.path.isfile(generic):
        return generic
    return os.path.join(prefix, "bin", _BUNDLED_PY_BIN)


def _suite_version_dir(dest, version, lock_sha):
    return os.path.join(dest, "versions", f"{version}-{lock_sha[:8]}")


def _suite_build_dir(dest, version_dir):
    """A build target that is never the live version directory.

    A corrupt/missing stamp triggers a rebuild into the same name; tearing
    that directory down first would destroy the working environment before
    the replacement is proven. Build beside it and let the post-swap cleanup
    remove the old tree.
    """
    live = os.path.realpath(os.path.join(dest, "venv"))
    if os.path.realpath(version_dir) == live:
        return f"{version_dir}-rebuild-{int(time.time())}"
    return version_dir


def _suite_swap_symlink(dest, target_rel):
    """Atomically point <dest>/venv at target_rel."""
    link = os.path.join(dest, "venv")
    temp = link + ".tmp"
    if os.path.lexists(temp):
        os.remove(temp)
    os.symlink(target_rel, temp)
    os.replace(temp, link)


def _suite_fix_shebangs(venv_bin, python_bin):
    """Point literal `#!/usr/bin/env python` scripts at the venv interpreter.

    A few wheels ship `scripts/` files (SQLObject does) that installers copy
    verbatim; on a deployed node those would run the HOST python and fail.
    Generated entry points already carry the venv path and are untouched.
    """
    pattern = re.compile(r"#!\s*(/usr/bin/env\s+python3?|/usr/bin/python3?|/usr/local/bin/python3?)")
    rewritten = []
    for name in sorted(os.listdir(venv_bin)):
        path = os.path.join(venv_bin, name)
        if not os.path.isfile(path):
            continue
        with open(path, "rb") as fh:
            if fh.read(2) != b"#!":
                continue
        with open(path, encoding="utf-8", errors="surrogateescape") as fh:
            text = fh.read()
        first, _sep, rest = text.partition("\n")
        if not pattern.fullmatch(first.strip()):
            continue
        with open(path, "w", encoding="utf-8", errors="surrogateescape") as fh:
            fh.write(f"#!{python_bin}\n{rest}")
        os.chmod(path, 0o755)
        rewritten.append(name)
    return rewritten


def _suite_warn_abi_drift(home):
    """Warn when an installed suite's ABI no longer matches the interpreter."""
    dest = _resolve_install_to(_SUITE_INSTALL_TO, home)
    stamp_path = _suite_stamp_path(dest)
    if not os.path.isfile(stamp_path):
        return
    try:
        with open(stamp_path, encoding="utf-8") as fh:
            stamp = json.load(fh)
    except OSError, ValueError:
        return
    abi = _suite_abi(_suite_python_bin(home))
    if abi and stamp.get("abi") and stamp["abi"] != abi:
        warn(
            f"python-loaded was built for {stamp['abi']} but the interpreter is {abi}; "
            "run './loadout install python-loaded' after this release"
        )


def install_python_suite(repo_dir, home, selected_tools, registry):
    """Create/refresh the curated python-loaded venv from the private wheelhouse."""
    if selected_tools is not None and "python-loaded" not in selected_tools:
        skipped("Python suite (python-loaded not selected)", "")
        record_result("Python suite", "SKIP", "python-loaded not in selected packages")
        return

    entry = registry.get("python-loaded", {})
    lock_path = os.path.join(repo_dir, entry.get("lock", ""))
    wheels_dir = os.path.join(repo_dir, entry.get("wheels_dir", ""))
    if not entry.get("lock") or not os.path.isfile(lock_path):
        warn(f"python-loaded lock missing: {lock_path}")
        record_result("Python suite", "FAIL", "lock missing")
        return
    # The lock decides which wheels get installed, so it is verified like them.
    _verify_source_files([lock_path])
    if not entry.get("wheels_dir") or not os.path.isdir(wheels_dir):
        warn(f"python-loaded wheelhouse missing: {wheels_dir}")
        record_result("Python suite", "FAIL", "private wheelhouse missing")
        return

    prefix = _local_root(home)
    python_bin = _suite_python_bin(home)
    uv_bin = os.path.join(prefix, "bin", "uv")
    if not os.path.isfile(python_bin):
        warn("python-loaded needs portable-python (bin/python3 is absent)")
        record_result("Python suite", "FAIL", "no bundled interpreter")
        return
    if not os.path.isfile(uv_bin):
        warn("python-loaded needs uv (bin/uv is absent)")
        record_result("Python suite", "FAIL", "uv not installed")
        return

    meta = _suite_lock_meta(lock_path)
    interp_abi = _suite_abi(python_bin)
    abi_error = _suite_abi_error(interp_abi, meta.get("abi", ""))
    if abi_error:
        warn(abi_error)
        record_result("Python suite", "FAIL", "lock ABI does not match the interpreter")
        return
    if not meta.get("version"):
        warn(f"python-loaded lock has no version header: {lock_path}")
        record_result("Python suite", "FAIL", "lock header incomplete")
        return

    lock_sha = _sha256_file(lock_path)
    dest = _resolve_install_to(_SUITE_INSTALL_TO, home)
    stamp = {}
    if os.path.isfile(_suite_stamp_path(dest)):
        try:
            with open(_suite_stamp_path(dest), encoding="utf-8") as fh:
                stamp = json.load(fh)
        except OSError, ValueError:
            stamp = {}
    stable_python = os.path.join(dest, "venv", "bin", "python3")
    if _suite_stamp_matches(stamp, lock_sha, interp_abi) and _suite_abi(stable_python) == interp_abi:
        record_result("Python suite", "SKIP", "up to date")
        return

    version_dir = _suite_build_dir(dest, _suite_version_dir(dest, meta["version"], lock_sha))
    new_venv = os.path.join(version_dir, "venv")
    print(f"  Building python-loaded {meta['version']} ({interp_abi}) ...")
    shutil.rmtree(version_dir, ignore_errors=True)
    ensure_dir(version_dir, "python-loaded version dir")

    install_env = os.environ.copy()
    # Pin the interpreter by construction: an inherited UV_PYTHON must not
    # outrank the explicit --python below (its precedence over .python-
    # version is exactly why the modulefiles refuse to export it).
    install_env.pop("UV_PYTHON", None)
    install_env["UV_PYTHON_DOWNLOADS"] = "never"
    proc = run(
        [uv_bin, "venv", "--python", python_bin, new_venv],
        check=False,
        env=install_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if proc.returncode != 0:
        eprint(proc.stderr.decode("utf-8", "replace"))
        shutil.rmtree(version_dir, ignore_errors=True)
        record_result("Python suite", "FAIL", "uv venv failed")
        return

    effective_wheels, cleanup_wheels = _prepare_wheels_dir(wheels_dir)
    try:
        proc = run(
            [
                uv_bin,
                "pip",
                "install",
                "--python",
                os.path.join(new_venv, "bin", "python"),
                "--no-index",
                "--find-links",
                effective_wheels,
                "--no-cache",
                "--offline",
                "--require-hashes",
                "-r",
                lock_path,
            ],
            check=False,
            env=install_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    finally:
        cleanup_wheels()
    if proc.returncode != 0:
        eprint(proc.stderr.decode("utf-8", "replace"))
        shutil.rmtree(version_dir, ignore_errors=True)
        record_result("Python suite", "FAIL", "offline install failed")
        return

    for name in _suite_fix_shebangs(os.path.join(new_venv, "bin"), os.path.join(new_venv, "bin", "python")):
        _vprint(f"  Rewrote suite shebang: {name}")

    _suite_swap_symlink(dest, os.path.relpath(new_venv, dest))
    stamp_path = _suite_stamp_path(dest)
    temp_stamp = stamp_path + ".tmp"
    with open(temp_stamp, "w", encoding="utf-8") as fh:
        json.dump(
            {
                "schema": 1,
                "abi": interp_abi,
                "python": meta.get("python", ""),
                "lock_sha256": lock_sha,
                "built_at": int(time.time()),
            },
            fh,
            indent=2,
        )
        fh.write("\n")
    os.replace(temp_stamp, stamp_path)

    versions_dir = os.path.join(dest, "versions")
    current = os.path.basename(version_dir)
    for name in sorted(os.listdir(versions_dir)):
        if name != current:
            shutil.rmtree(os.path.join(versions_dir, name), ignore_errors=True)

    record_result("Python suite", "OK", f"{meta['version']} ({interp_abi})")
    print(f"  Installed python-loaded {meta['version']} -> {dest}/venv")


def install_typelibs(repo_dir, home, selected_tools=None):
    """Copy *.typelib files from payload/<platform>/typelibs/ to ~/.local/lib/girepository-1.0/."""
    if selected_tools is not None and "gobject-typelibs" not in selected_tools:
        skipped("GObject typelibs (gobject-typelibs not selected)", "")
        record_result("GObject typelibs", "SKIP", "gobject-typelibs not in selected packages")
        return
    platform_dir = select_prebuilt_platform_dir(os.path.join(repo_dir, PAYLOAD_DIR))
    if not platform_dir:
        skipped("GObject typelibs (no matching platform)", "")
        record_result("GObject typelibs", "SKIP", "no matching platform")
        return

    src_dir = os.path.join(platform_dir, "typelibs")
    if not os.path.isdir(src_dir):
        skipped("GObject typelibs (no typelibs/ in platform dir)", "")
        record_result("GObject typelibs", "SKIP", "no typelibs directory")
        return

    typelib_files = sorted(f for f in os.listdir(src_dir) if f.endswith(".typelib"))
    if not typelib_files:
        skipped(f"GObject typelibs (no *.typelib files in {src_dir})", "")
        record_result("GObject typelibs", "SKIP", "no typelib files")
        return

    _verify_source_files([os.path.join(src_dir, f) for f in typelib_files])
    dest_dir = os.path.join(_local_root(home), "lib", "girepository-1.0")
    ensure_dir(dest_dir, "GObject typelibs")

    _p = _ItemProgress("GObject typelibs", typelib_files)
    for name in typelib_files:
        src = os.path.join(src_dir, name)
        dest = os.path.join(dest_dir, name)
        _p.step(name)
        require_writable_parent(dest, "GObject typelibs")
        _copy_atomic(src, dest, 0o644)
        _vprint(f"  cp: {src} -> {dest}")
        _p.advance()
    _p.stop()

    record_result("GObject typelibs", "OK", f"{len(typelib_files)} files")
    print(f"  Installed {len(typelib_files)} typelibs -> {dest_dir}/")


def _uv_tool_spec(info):
    """Return the requirement passed to ``uv tool install`` for a registry entry.

    Keep ``uv_tool`` as the base distribution name: installer wheel-presence
    checks need that name, while extras select optional dependency closures.
    """
    package = info["uv_tool"]
    extras = info.get("uv_extras", [])
    return f"{package}[{','.join(extras)}]" if extras else package


def _uv_tool_entries(info):
    """[(distribution, requirement)] for the uv tools a registry entry installs.

    A package normally installs one tool (``uv_tool``). A monorepo may publish
    several self-contained distributions that belong to one registry package
    (``uv_tools``, e.g. open-eda-file-tools); each is installed as its OWN uv
    tool, so every distribution keeps its own venv and launchers. ``uv_extras``
    applies only to the single ``uv_tool`` form.
    """
    tools = info.get("uv_tools")
    if tools:
        return [(tool, tool) for tool in tools]
    if "uv_tool" in info:
        return [(info["uv_tool"], _uv_tool_spec(info))]
    return []


# Launchers a wheel installs that CANNOT work in this bundle, keyed by uv_tool
# distribution name. `uv tool install` creates an entry point for every console
# script the wheel declares, including ones whose imports we deliberately do not
# ship -- so without this the loadout puts a permanently-broken command on every
# user's PATH. Each entry records why the launcher is dead.
_UV_TOOL_DEAD_LAUNCHERS = {
    "jupyterlab": {
        "jupyter-labhub": (
            "JupyterHub-only entry point; jupyterhub is a multi-user server and "
            "is deliberately not bundled, so the launcher dies with "
            "\"No module named 'jupyterhub'\""
        ),
    },
}


def _prune_dead_uv_launchers(pkg_name, bin_home):
    """Remove launchers that a wheel ships but this bundle cannot support.

    Returns the list of launcher names actually removed.
    """
    removed = []
    for launcher in _UV_TOOL_DEAD_LAUNCHERS.get(pkg_name, {}):
        path = os.path.join(bin_home, launcher)
        if os.path.lexists(path):
            try:
                os.remove(path)
            except OSError as exc:
                warn(f"could not remove dead launcher {path}: {exc}")
            else:
                removed.append(launcher)
    return removed


# uv_tool packages whose LAUNCHER must export PYTHONPATH, keyed by uv_tool
# distribution name. Value = the registry `bins` entry to wrap and the
# directory (under the tool venv's site-packages, derived at install time) that
# must become importable.
#
# WHY: certain flows run helper PYTHON scripts through a *different* interpreter
# than the tool's own venv -- LibreLane's `odbpy`/`pyosys` steps shell out to
# `openroad -python` and `yosys -y`, both of which execute the script with the
# EMBEDDED portable-python (librelane/steps/odb.py sets PYTHONPATH itself, but
# only to append its scripts dir). portable-python is deliberately minimal, so
# `import click` / `import rich` / `import yaml` inside those scripts fail with
# "No module named 'click'" and the flow dies at the first Odb.* step. The
# upstream image has no such gap because its openroad embeds a python whose
# site-packages carries the flow's dependencies.
#
# A venv's site-packages is NOT on a subprocess's sys.path -- only PYTHONPATH
# crosses that boundary -- so the launcher prepends it. Prepending (not
# replacing) keeps any caller PYTHONPATH intact, which LibreLane relies on when
# it appends its own scripts dir.
_UV_TOOL_LAUNCHER_PYTHONPATH = {
    "librelane": {
        "launcher": "librelane",
        # Relative to the tool venv root (<tools>/<dist>): every wheel's top
        # level lands here.
        "site_packages": _BUNDLED_SITE,
    },
}


# Source patches applied to an installed uv_tool's own files, keyed by package.
#
# These exist for UPSTREAM INCOMPATIBILITIES with the toolchain we ship, not as
# a general patching mechanism: each entry is one bug with a measured cause, and
# the shipped WHEEL BYTES STAY PRISTINE (the artifact in payload/ is the pinned
# upstream wheel, hash-covered by .content-manifest), so the trust chain over
# what we ship is untouched. The patch only ever touches the INSTALLED copy,
# which is a derived artifact uv recreates on every install (`uv tool install
# --force`), so the patch is re-applied on every install by design.
#
# Each patch must be:
#   * IDEMPOTENT -- re-running finds the new text and does nothing;
#   * GUARDED -- if neither the old nor the new text is present (upstream moved
#     the code), we warn and leave the file alone rather than blind-writing;
#   * SELF-CONTAINED -- it must not depend on a private import of this module.
#
# Current entries:
#   librelane / io_place.py -- dbTechLayer.getArea() unit change (see the
#     comment on the patch body below).
# Named constants so the table below reads as data and each fragment can be
# unit-checked on its own.
#
# The defect: dbTechLayer::getArea() changed its return units between OpenROAD
# 24Q3 (double, um^2) and 26Q1+ (int64_t, dbu^2) -- a breaking change to the
# SWIG binding, still unfixed upstream (librelane master, 2026-09-27).
# io_place.py multiplies the area by micron_in_units^2, which assumes um^2, so
# against a >=26Q1 OpenROAD the computed pin length inflates by ~1e6 and
# Odb.CustomIOPlacement puts signal pins ~120 million dbu off-die. The placer
# then reports astronomic HPWL (4.6e6 um instead of 1.8e3), the resizer
# inserts 4374 buffers, and the flow dies at OpenROAD.RepairDesignPostGPL with
# DPL-0038 (utilization > 100%). Each patch normalizes a dbu^2-scale area back
# to um^2 first; the 1000 threshold sits far above any real layer area in um^2
# and far below any dbu^2 area.
#
# TWO entries, not one: upstream computes H_LENGTH and V_LENGTH from two
# different layers in two separate blocks. Patching only the V branch leaves
# half the pins mis-placed -- measured GPL HPWL 6.0e5 instead of 1.8e3, still
# far off the reference. Both branches must be normalized.
_LIBRELANE_IO_PLACE_REL = f"{_BUNDLED_SITE}/librelane/scripts/odbpy/io_place.py"

IO_PLACE_H_OLD = """\
    else:
        H_LENGTH = max(
            int(
                math.ceil(
                    H_LAYER.getArea() * micron_in_units * micron_in_units / H_WIDTH
                )
            ),
            H_WIDTH,
        )"""

IO_PLACE_H_NEW = """\
    else:
        # LOADOUT PATCH: getArea() returns dbu^2 on OpenROAD >= 26Q1 (um^2 before).
        _loadout_h_area = H_LAYER.getArea()
        if _loadout_h_area > 1000:  # dbu^2 -> um^2
            _loadout_h_area = _loadout_h_area / (micron_in_units * micron_in_units)
        H_LENGTH = max(
            int(
                math.ceil(
                    _loadout_h_area * micron_in_units * micron_in_units / H_WIDTH
                )
            ),
            H_WIDTH,
        )"""

IO_PLACE_V_OLD = """\
    if ver_length is not None:
        V_LENGTH = int(micron_in_units * ver_length)
    else:
        V_LENGTH = max(
            int(
                math.ceil(
                    V_LAYER.getArea() * micron_in_units * micron_in_units / V_WIDTH
                )
            ),
            V_WIDTH,
        )"""

IO_PLACE_V_NEW = """\
    if ver_length is not None:
        V_LENGTH = int(micron_in_units * ver_length)
    else:
        # LOADOUT PATCH: getArea() returns dbu^2 on OpenROAD >= 26Q1 (um^2 before).
        _loadout_v_area = V_LAYER.getArea()
        if _loadout_v_area > 1000:  # dbu^2 -> um^2
            _loadout_v_area = _loadout_v_area / (micron_in_units * micron_in_units)
        V_LENGTH = max(
            int(
                math.ceil(
                    _loadout_v_area * micron_in_units * micron_in_units / V_WIDTH
                )
            ),
            V_WIDTH,
        )"""

_UV_TOOL_SOURCE_PATCHES = {
    "librelane": [
        {
            "path": _LIBRELANE_IO_PLACE_REL,
            "old": IO_PLACE_H_OLD,
            "new": IO_PLACE_H_NEW,
        },
        {
            "path": _LIBRELANE_IO_PLACE_REL,
            "old": IO_PLACE_V_OLD,
            "new": IO_PLACE_V_NEW,
        },
    ],
}


def _wrap_uv_tool_launchers(pkg_name, bin_home, tools_home):
    """Rewrite a uv_tool launcher so helper scripts can import the venv's deps.

    uv creates <bin_home>/<name> as a symlink to the venv's own console script
    (whose shebang is the venv python). We replace that symlink with a tiny sh
    wrapper that exports PYTHONPATH=<venv site-packages> and then execs the
    original script, which stays exactly where uv put it.

    Returns the list of launcher names actually wrapped.
    """
    spec = _UV_TOOL_LAUNCHER_PYTHONPATH.get(pkg_name)
    if not spec:
        return []
    launcher = spec["launcher"]
    path = os.path.join(bin_home, launcher)
    if not os.path.lexists(path):
        return []
    venv_root = os.path.join(tools_home, pkg_name)
    site_packages = os.path.join(venv_root, spec["site_packages"])
    if not os.path.isdir(site_packages):
        warn(
            f"not wrapping {launcher} launcher: {site_packages} does not exist "
            "(helper scripts may fail to import their dependencies)"
        )
        return []
    # The real console script: follow the symlink uv made. Refuse to wrap a
    # second time (a re-run over an already-wrapped launcher), which would nest
    # wrappers and, worse, could end up exec'ing itself forever.
    if not os.path.islink(path):
        return []
    target = os.path.realpath(path)
    if not os.path.isfile(target):
        return []
    try:
        with open(target, "rb") as fh:
            if b"_LOADOUT_PYTHONPATH_WRAPPER" in fh.read(4096):
                return []
    except OSError as exc:
        warn(f"could not inspect uv launcher target {target}: {exc}")
        return []
    wrapper = _pythonpath_wrapper_text(site_packages, target)
    try:
        os.remove(path)
        with open(path, "w") as fh:
            fh.write(wrapper)
        os.chmod(path, 0o755)
    except OSError as exc:
        warn(f"could not write PYTHONPATH wrapper for {launcher}: {exc}")
        return []
    return [launcher]


def _pythonpath_wrapper_text(site_packages, target):
    """The sh wrapper _wrap_uv_tool_launchers writes. Paths are shlex.quote'd:
    an install root with spaces, $, quotes or backticks must still exec the
    right target with the right PYTHONPATH."""
    return (
        "#!/bin/sh\n"
        "# _LOADOUT_PYTHONPATH_WRAPPER -- generated by the loadout installer.\n"
        "#\n"
        "# Exports the tool venv's site-packages on PYTHONPATH before exec'ing\n"
        "# the real launcher. Helper scripts this tool runs through ANOTHER\n"
        "# interpreter (e.g. LibreLane's `openroad -python` odbpy steps, which\n"
        "# execute under the embedded portable-python) resolve their imports\n"
        "# (click/rich/yaml) from there. Prepended, never replacing, so the\n"
        "# tool's own PYTHONPATH handling keeps working. Regenerated on every\n"
        "# install; do not edit by hand.\n"
        f"PYTHONPATH={shlex.quote(site_packages)}${{PYTHONPATH:+:$PYTHONPATH}}\n"
        "export PYTHONPATH\n"
        f'exec {shlex.quote(target)} "$@"\n'
    )


def _patch_uv_tool_sources(pkg_name, tools_home):
    """Apply the registered source patches to an installed uv_tool's files.

    Runs after every `uv tool install` (which recreates the venv, so the patch
    must be re-applied each time). Idempotent: a file already carrying the new
    text is left alone. Guarded: if the expected old text is absent AND the new
    text is absent too, upstream moved the code -- warn and leave it alone
    rather than blind-writing, because a blind write into unexpected upstream
    code is how a packaging fix becomes an outage.

    Returns the list of "path:status" strings actually acted on.
    """
    patches = _UV_TOOL_SOURCE_PATCHES.get(pkg_name)
    if not patches:
        return []
    venv_root = os.path.join(tools_home, pkg_name)
    results = []
    for patch in patches:
        rel = patch["path"]
        target = os.path.join(venv_root, rel)
        label = f"{pkg_name}/{rel}"
        if not os.path.isfile(target):
            warn(f"cannot patch {label}: {target} does not exist")
            results.append(f"{label}: missing")
            continue
        try:
            with open(target, encoding="utf-8") as fh:
                text = fh.read()
        except OSError as exc:
            warn(f"cannot read {label} for patching: {exc}")
            results.append(f"{label}: unreadable")
            continue
        if patch["new"] in text:
            results.append(f"{label}: already-patched")
            continue
        if text.count(patch["old"]) != 1:
            warn(
                f"cannot patch {label}: expected text not found exactly once "
                f"({text.count(patch['old'])} matches) -- upstream changed; "
                "leaving the file untouched"
            )
            results.append(f"{label}: anchor-miss")
            continue
        patched = text.replace(patch["old"], patch["new"])
        # Never write a file we would then have to parse: a syntax error in a
        # tool's own source is silent until that step runs, hours later.
        try:
            compile(patched, target, "exec")
        except SyntaxError as exc:
            warn(f"refusing to patch {label}: result is not valid Python ({exc})")
            results.append(f"{label}: would-break-syntax")
            continue
        tmp = f"{target}.loadout-patch.tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(patched)
            # Keep the original mode/ownership: uv created it, and a
            # read-only or group-writable venv must not gain a surprise.
            shutil.copymode(target, tmp)
            os.replace(tmp, target)
        except OSError as exc:
            warn(f"could not write patched {label}: {exc}")
            try:
                os.unlink(tmp)
            except OSError:
                pass
            results.append(f"{label}: write-failed")
            continue
        results.append(f"{label}: patched")
    return results


# Proves a uv tool's venv can LOAD what it ships, under its own interpreter.
#
# `uv tool install` exits 0 for a wheel whose ABI does not match the
# interpreter (uv accepts a cp313 wheel under 3.15 for forward compatibility)
# and the extension then fails at the first import, on the user's machine.
# Importing every console-script module is the wrong probe: jupyterlab's
# `labhubapp` needs JupyterHub (deliberately unbundled, launcher pruned) and a
# GUI package's module import needs libGL from the bundled gui_libs -- both are
# false positives on a headless install. What the ABI lock actually means is
# narrower and checkable without a display: every compiled extension that
# belongs to the distribution itself must be tagged for THIS interpreter's ABI,
# and must import.
_UV_TOOL_ABI_PROBE = """
import importlib
import importlib.metadata
import os
import sys

dist = sys.argv[1]
mine = "cpython-{}{}".format(*sys.version_info[:2])
info = importlib.metadata.distribution(dist)
own = {line.strip() for line in (info.read_text("top_level.txt") or "").splitlines() if line.strip()}
mismatched, loaded = [], []
for rel in (str(f) for f in (info.files or [])):
    name = os.path.basename(rel)
    if not name.endswith(".so"):
        continue
    top = rel.split("/", 1)[0]
    if own and top not in own:
        continue  # a dependency's extension (PyQt6, ...) is not this ABI proof
    stem = rel.split(".cpython-")[0] if ".cpython-" in rel else name[: -len(".so")]
    if stem.endswith(".abi3"):
        stem = stem[: -len(".abi3")]
    elif ".cpython-" in rel and mine not in name:
        mismatched.append(rel)
        continue
    importlib.import_module(stem.replace("/", "."))
    loaded.append(stem.replace("/", "."))
if mismatched:
    raise SystemExit("extension module(s) built for another CPython ABI: " + ", ".join(sorted(mismatched)))
print(", ".join(sorted(loaded)) or "no compiled extensions")
"""


def _assert_uv_tool_imports(tool_name, tools_home, timeout=60):
    """(ok, detail) for "this tool's venv can load its own compiled code".

    detail is what was imported on success, or the reason on failure.
    """
    python_bin = os.path.join(tools_home, tool_name, "bin", "python")
    if not os.path.isfile(python_bin):
        return False, f"no venv interpreter at {python_bin}"
    try:
        proc = run(
            [python_bin, "-c", _UV_TOOL_ABI_PROBE, tool_name],
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return False, f"importing its console scripts timed out after {timeout}s"
    if proc.returncode != 0:
        lines = proc.stderr.decode("utf-8", "replace").strip().splitlines()
        return False, lines[-1] if lines else f"import probe exited {proc.returncode}"
    return True, proc.stdout.decode("utf-8", "replace").strip()


def _uv_tool_wheel_files(wheels_dir, tool_name):
    """The wheel files one distribution installs from: the whole .whl when the
    wheelhouse ships one, else its chunk parts in join order.

    Same name patterns the install loop has always matched (the declared tool
    name and its normalized form), so a wheel is found here exactly when uv
    can find it. The chunk-part sort is numeric: a 100-part wheel must digest
    in part order, not in lexicographic name order."""
    norm = tool_name.lower().replace("-", "_").replace(".", "_")
    files = []
    for stem in dict.fromkeys((tool_name, norm)):
        whole = sorted(glob.glob(os.path.join(glob.escape(wheels_dir), stem + "-*.whl")))
        if whole:
            files.extend(f for f in whole if f not in files)
            continue
        parts = glob.glob(os.path.join(glob.escape(wheels_dir), stem + "-*.whl.part-*"))
        for base in sorted({p.rsplit(".part-", 1)[0] for p in parts}):
            files.extend(
                sorted(
                    (p for p in parts if p.rsplit(".part-", 1)[0] == base),
                    key=lambda p: int(p.rsplit(".part-", 1)[1]),
                )
            )
    return files


# A tool venv changes under us in exactly one expected way: bytecode caches
# appear the first time anything imports the tool's modules. They are derived
# from the sources the stamp already covers, so they are not part of its state.
_UV_TOOL_TREE_SKIP_DIRS = frozenset({"__pycache__"})
_UV_TOOL_TREE_SKIP_SUFFIXES = (".pyc",)


def _uv_tool_tree_state(venv_dir):
    """Comparable state of a uv tool venv: [[rel path, kind, ...identity]].

    A single sorted scandir walk with no content hashing -- the same identities
    as _file_state() (size, mtime_ns, inode, mode for regular files; link
    target for symlinks; mode for directories), which a rewrite, an inode swap,
    a chmod or a relink all change. None when there is no tree there.

    __pycache__ and *.pyc are excluded: they appear lazily on first import, so
    including them would invalidate every stamp the moment the tool ran."""
    if not os.path.isdir(venv_dir):
        return None
    state = []

    def walk(directory, prefix):
        try:
            entries = os.scandir(directory)
        except OSError:
            return
        with entries:
            for entry in sorted(entries, key=lambda e: e.name):
                rel = prefix + entry.name
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if stat.S_ISLNK(st.st_mode):
                    try:
                        state.append([rel, "l", os.readlink(entry.path)])
                    except OSError:
                        state.append([rel, "l", None])
                elif stat.S_ISDIR(st.st_mode):
                    if entry.name in _UV_TOOL_TREE_SKIP_DIRS:
                        continue
                    state.append([rel, "d", stat.S_IMODE(st.st_mode)])
                    walk(entry.path, rel + "/")
                elif stat.S_ISREG(st.st_mode):
                    if entry.name.endswith(_UV_TOOL_TREE_SKIP_SUFFIXES):
                        continue
                    state.append([rel, "f", st.st_size, st.st_mtime_ns, st.st_ino, stat.S_IMODE(st.st_mode)])

    walk(venv_dir, "")
    return state


def _uv_tool_launcher_state(venv_dir, bin_home):
    """The tool's console scripts as they stand in `bin_home`.

    Only the interpreter plumbing is skipped (python/pip/activate/pydoc); every
    real entry point is recorded, including one the bundle deliberately prunes
    (recorded as absent, so it must STAY absent). Without this a launcher deleted
    or rewritten by hand would leave a stamp that still matched, and the next
    install would skip uv -- leaving the tool on PATH broken, which is the one
    thing the pre-stamp `--force` reinstall used to repair.
    """
    if not os.path.isdir(venv_dir):
        return None
    try:
        names = sorted(os.listdir(os.path.join(venv_dir, "bin")))
    except OSError:
        return None
    state = {}
    for name in names:
        if name.startswith(("python", "pip", "activate", "Activate", "pydoc")):
            continue
        state[name] = _file_state(os.path.join(bin_home, name))
    return state


def _uv_tool_state(venv_dir, bin_home):
    """The full stamp state of one tool venv, or None when it is not there."""
    tree = _uv_tool_tree_state(venv_dir)
    if tree is None:
        return None
    return {"tree": tree, "bins": _uv_tool_launcher_state(venv_dir, bin_home)}


def _uv_tool_closure_state(wheels_dir):
    """Cheap identity of the whole wheelhouse: [[name, size, mtime_ns], ...].

    The key must move when ANY wheel changes, not just the tool's own: a release
    that bumps a shared dependency (rich, click, pydantic, ...) without touching
    the tool's wheel would otherwise leave the old dependency inside the venv
    this installer built -- exactly the bug the mandatory `--force` exists to
    prevent. A scandir of the payload wheelhouse is milliseconds (241 entries),
    and the safe direction here is a spurious reinstall.
    """
    entries = []
    try:
        with os.scandir(wheels_dir) as it:
            for entry in it:
                name = entry.name
                if not (name.endswith(".whl") or ".whl.part-" in name):
                    continue
                try:
                    st = entry.stat()
                except OSError:
                    continue
                entries.append([name, st.st_size, st.st_mtime_ns])
    except OSError:
        return []
    return sorted(entries)


def _uv_tool_stamp_key(tool_name, install_spec, python_bin, wheel_files, wheels_dir):
    """Key for a tool venv stamp: what this installer would build it from.

    The wheel digests are the point: a bumped or replaced wheel (a version
    bump, `./loadout upgrade`, a re-rolled rolling-git build) must miss the
    stamp and reinstall, and that includes a chunked wheel, digested part by
    part in join order (that is the joined file's digest). The wheelhouse-wide
    identity covers the other direction -- a DEPENDENCY wheel bumping on its
    own -- see _uv_tool_closure_state()."""
    return _stamp_key(
        "uv-tool",
        tool_name,
        install_spec,
        os.path.realpath(python_bin),
        [(os.path.basename(path), _sha256_file(path)) for path in wheel_files],
        _uv_tool_closure_state(wheels_dir),
    )


def install_python_tools(repo_dir, home, selected_tools, registry):
    """Install Python tools via 'uv tool install' using bundled offline wheels.

    A tool whose uv-tool install stamp still matches (same wheels, same bundled
    python, venv tree untouched since this installer left it) skips uv entirely:
    `uv tool install` must carry --force, so without a stamp every run would
    rebuild every venv for nothing."""
    platform_dir = select_prebuilt_platform_dir(os.path.join(repo_dir, PAYLOAD_DIR))
    if not platform_dir:
        skipped("Python tools (no matching platform)", "")
        record_result("Python tools", "SKIP", "no matching platform")
        return

    # Compute the selected uv_tool set FIRST -- if nothing needs Python tools, this
    # is a clean SKIP, not a FAIL for a missing uv/python the caller never asked for.
    tools_to_install = []
    for name, info in registry.items():
        if selected_tools is not None and name not in selected_tools:
            continue
        for dist, spec in _uv_tool_entries(info):
            tools_to_install.append((name, dist, spec))

    if not tools_to_install:
        skipped("Python tools (no selected tools require uv_tool)", "")
        record_result("Python tools", "SKIP", "no uv_tool entries selected")
        return

    wheels_dir = os.path.join(platform_dir, "wheels")
    if not os.path.isdir(wheels_dir):
        skipped("Python tools (no wheels/ in platform dir)", "")
        record_result("Python tools", "SKIP", "no wheels directory")
        return

    # Verify (and rejoin any chunked wheels into a temp dir so uv can find whole
    # files) before anything else looks at the wheelhouse.
    effective_wheels_dir, _wheels_cleanup = _prepare_wheels_dir(wheels_dir)

    uv_bin = os.path.join(_local_root(home), "bin", "uv")
    python_bin = os.path.join(_local_root(home), "bin", _BUNDLED_PY_BIN)
    if not os.path.isfile(uv_bin):
        _wheels_cleanup()
        warn(f"uv not found at {uv_bin} -- Python tools will NOT be installed")
        record_result("Python tools", "FAIL", "uv not installed")
        return
    if not os.path.isfile(python_bin):
        _wheels_cleanup()
        warn(f"{_BUNDLED_PY_BIN} not found at {python_bin} -- Python tools will NOT be installed")
        record_result("Python tools", "FAIL", f"{_BUNDLED_PY_BIN} not installed")
        return

    # uv tool venvs live under the install root's share/, next to the stamps;
    # the launchers land in its bin/ (a stamped tool's states are recorded there).
    bin_home = os.path.join(_local_root(home), "bin")
    tools_home = os.path.join(_local_root(home), "share", "uv", "tools")
    stamps = _InstallStamps(_local_root(home))
    installed = []
    unchanged = []
    failed = []
    skipped_tools = []
    progress = _ItemProgress("Python tools", (t[1] for t in tools_to_install))
    try:
        for _pkg_name, tool_name, install_spec in tools_to_install:
            progress.step(tool_name, prefix="Python tools: ")
            try:
                # Check if a wheel for this distribution exists (whole or chunked) before install.
                wheel_files = _uv_tool_wheel_files(wheels_dir, tool_name)
                if not wheel_files:
                    warn(f"skipping {install_spec} -- no wheel found in {wheels_dir}")
                    skipped_tools.append(tool_name)
                    continue
                venv_dir = os.path.join(tools_home, tool_name)
                stamp_key = _uv_tool_stamp_key(tool_name, install_spec, python_bin, wheel_files, wheels_dir)
                if stamps.tree_current("uv-tool", tool_name, stamp_key, _uv_tool_state(venv_dir, bin_home)):
                    # The venv is exactly what this installer leaves from these
                    # wheels, wrapping and source patches included: skip
                    # `uv tool install`, which -- with its mandatory --force --
                    # would rebuild the same venv from scratch.
                    unchanged.append(tool_name)
                    _vprint(f"  Python tool {tool_name}: unchanged (stamp {stamp_key[:12]})")
                    continue
                # Drop the stale stamp before uv runs: an install that dies
                # halfway must never leave a stamp from an earlier run vouching
                # for the tree it did not finish building.
                stamps.forget_step("uv-tool", tool_name)
                cmd = [
                    uv_bin,
                    "tool",
                    "install",
                    install_spec,
                    # WITHOUT --force, `uv tool install` NO-OPS on an already-installed
                    # tool -- it prints "`<pkg>` is already installed" and exits 0,
                    # whatever version the bundled wheel carries. That exit 0 was then
                    # reported below as "Installed Python tool: <name>", so `./loadout
                    # upgrade <python-tool>` could not upgrade ANY of the uv_tool
                    # packages and said it had. Found 2026-08-09 on a box pinned at
                    # tmux-path-store 1.0.0 across two releases that shipped 1.0.1 and
                    # 1.1.0. The rolling-git tools are the worst affected -- they move
                    # most often. --force stays unconditional on this path: the stamp
                    # above is what decides whether to run uv at all, and a version
                    # comparison would be unreliable anyway (rolling-git packages
                    # carry `git describe` strings in the registry `version` while
                    # their wheels carry PEP440).
                    "--force",
                    "--python",
                    python_bin,
                    "--no-index",
                    "--find-links",
                    effective_wheels_dir,
                    "--no-cache",
                ]
                # Force uv to install into the destination root (matters for --dest-dir runs;
                # uv tool uses HOME-derived XDG paths for the tools dir and launcher symlinks).
                _env = os.environ.copy()
                _env.pop("UV_PYTHON", None)  # explicit --python must win; see suite env above
                _env["UV_PYTHON_DOWNLOADS"] = "never"
                _env["HOME"] = home
                _env["XDG_DATA_HOME"] = os.path.join(_local_root(home), "share")
                _env["XDG_BIN_HOME"] = bin_home
                _vprint("  running: {}".format(" ".join(cmd)))
                proc = run(cmd, check=False, env=_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                out = proc.stdout.decode("utf-8", "replace")
                err = proc.stderr.decode("utf-8", "replace")
                for line in out.splitlines():
                    _vprint(f"  {line}")
                if proc.returncode != 0:
                    for line in err.splitlines():
                        eprint(f"  {line}")
                    warn(f"uv tool install {install_spec} exited {proc.returncode}")
                    failed.append(tool_name)
                else:
                    imported, detail = _assert_uv_tool_imports(tool_name, tools_home)
                    if not imported:
                        # A venv that cannot import its own launchers is not an
                        # install. Name the interpreter and the reason; the
                        # wheels are built for _BUNDLED_PY by construction.
                        warn(
                            f"Python tool {tool_name} (for {_pkg_name}) is installed but "
                            f"does not import under {python_bin}: {detail}"
                        )
                        failed.append(tool_name)
                        continue
                    installed.append(tool_name)
                    _vprint(
                        f"  Installed Python tool: {tool_name} -> {bin_home} (imports {detail} under {_BUNDLED_PY_BIN})"
                    )
                    for launcher in _prune_dead_uv_launchers(tool_name, bin_home):
                        _vprint(f"  Removed unsupported launcher: {launcher}")
                    for launcher in _wrap_uv_tool_launchers(tool_name, bin_home, tools_home):
                        _vprint(
                            f"  Wrapped {launcher} launcher with the tool venv's PYTHONPATH (helper scripts need it)"
                        )
                    for outcome in _patch_uv_tool_sources(tool_name, tools_home):
                        _vprint(f"  Source patch: {outcome}")
                        if outcome.endswith(": patched"):
                            print(f"  Patched {outcome.rsplit(': ', 1)[0]} (upstream/toolchain incompatibility)")
                    # Last, so the stamp describes the FINAL tree: uv's install,
                    # then launcher pruning/wrapping and the source patches. A
                    # failure above never reaches here (the venv is not what this
                    # installer would leave), and a stamp of an earlier state would
                    # make the next run skip a tool this installer did not build.
                    stamps.record_tree("uv-tool", tool_name, stamp_key, _uv_tool_state(venv_dir, bin_home))
            finally:
                progress.advance()
    finally:
        progress.stop()
        _wheels_cleanup()

    if failed:
        record_result("Python tools", "FAIL", "failed: {}".format(", ".join(failed)))
    elif installed or unchanged:
        detail = []
        if installed:
            detail.append("installed: {}".format(", ".join(installed)))
        if unchanged:
            detail.append("unchanged: {}".format(", ".join(unchanged)))
        record_result("Python tools", "OK", "; ".join(detail))
    else:
        record_result("Python tools", "SKIP", "no wheels available for: {}".format(", ".join(skipped_tools)))


def check_prebuilt_binary_dependencies(dest_bin_dir, names=None):
    """ldd the binaries this run installed (names; None = every bin there).

    Checking the whole bin/ was slow and noisy: an env-only install re-checked
    every tool installed earlier, and reported their problems as this run's."""
    if names is not None and not names:
        return
    if not _LDD:
        warn("ldd is not available -- shared library dependency check skipped")
        return

    # Env-only or lib-only selections install no binaries -- nothing to check, say nothing.
    if not os.path.isdir(dest_bin_dir) or not os.listdir(dest_bin_dir):
        return

    missing = False
    candidates = sorted(os.listdir(dest_bin_dir)) if os.path.isdir(dest_bin_dir) else []
    if names is not None:
        candidates = [n for n in candidates if n in names]
    for name in candidates:
        binary = os.path.join(dest_bin_dir, name)
        if not os.path.isfile(binary) or not os.access(binary, os.X_OK):
            continue
        proc = subprocess.run([_LDD, binary], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        out = proc.stdout.decode("utf-8", "replace")
        if "not found" in out:
            missing = True
            warn(f"missing shared libraries for {binary} -- this binary may not run")
            for line in out.splitlines():
                if "not found" in line:
                    # Print the whole ldd line: handles both the missing-file
                    # format ("libX.so => not found") and the version-mismatch
                    # format ("<binary>: /path/lib.so: version `Z' not found
                    # (required by ...)"), where split()[0] would wrongly print
                    # the binary path instead of the offending library.
                    eprint(f"    {line.strip()}")
    if not missing:
        print("  Shared library check OK")


def add_prebuilt_binary_retry_notice(blocked_deferred, blocked_failed):
    # Per-tool deferred messages -- shown even when the daemon was already running,
    # because the user needs to know what will happen and when.
    if "tmux" in blocked_deferred:
        FINAL_NOTICES.append(
            "tmux: a newer version is staged and will install automatically the next time "
            "all running tmux servers shut down."
        )
    other_deferred = blocked_deferred - {"tmux"}
    if other_deferred:
        FINAL_NOTICES.append(
            "Deferred (pending daemon): {}. Will install automatically when those processes exit.".format(
                ", ".join(sorted(other_deferred))
            )
        )
    for name, pid_str in sorted(blocked_failed.items()):
        FINAL_NOTICES.append(
            f"{name} was not installed: binary in use by process(es) {pid_str} "
            "-- kill or wait for them to exit, then re-run the installer."
        )


def print_final_notices():
    if not FINAL_NOTICES:
        return
    print("")
    print("Important final notices:")
    for notice in FINAL_NOTICES:
        print(f"  - {notice}")


def print_install_results():
    # Report what was actually done and any failures -- not what was skipped.
    # Returns the FAIL count: cmd_install maps any FAIL row to a nonzero exit
    # so automation can see a failed install. DEFERRED rows (binaries staged
    # for the pending daemon because a process is running them) are shown but
    # are not failures and do not affect the exit code.
    if not INSTALL_RESULTS:
        return 0
    rows = []
    for thing, status, detail in INSTALL_RESULTS:
        if status == "FAIL":
            rows.append((thing, "FAILED", detail or ""))
        elif status == "DEFERRED":
            rows.append((thing, "deferred", detail or ""))
        elif status == "OK":
            if thing in _SILENT_AREAS:
                continue
            rows.append((thing, "done", detail or ""))
        # SKIP (and anything else) is omitted -- a not-selected phase is not news.
    n_fail = sum(1 for r in rows if r[1] == "FAILED")
    n_deferred = sum(1 for r in rows if r[1] == "deferred")

    # Phase rows can be re-labelled as package names for small selections
    # (see install_prebuilt_binaries): "ruff" instead of "pre-built binaries",
    # with the internal phase name demoted to the Detail column.
    def _display(row):
        pkg = _RESULT_PKG_LABELS.get(row[0])
        if pkg is None:
            return row
        return (pkg, row[1], row[2] or row[0])

    rows = [_display(r) for r in rows]
    first_header = "Package" if rows and all(r[0] in _RESULT_PKG_LABELS.values() for r in rows) else "Area"

    def _final(line, error):
        if _RICH:
            assert _console is not None
            _console.print(f"[bold {'red' if error else 'green'}]{line}[/bold {'red' if error else 'green'}]")
        else:
            print(line)

    if not rows:
        _final("Nothing to do.", error=False)
        return 0

    if _RICH:
        t = _RichTable(title="Summary", show_lines=False, highlight=False)
        t.add_column(first_header, style="cyan", no_wrap=True)
        t.add_column("Result", justify="center")
        t.add_column("Detail", style="dim")
        _status_style = {"done": "green", "FAILED": "bold red", "deferred": "yellow"}
        for thing, result, detail in rows:
            style = _status_style.get(result, "")
            t.add_row(thing, f"[{style}]{result}[/{style}]", detail)
        assert _console is not None
        _console.print()
        _console.print(t)
    else:
        widths = [
            max(len(first_header), *(len(row[0]) for row in rows)),
            max(len("Result"), *(len(row[1]) for row in rows)),
            max(len("Detail"), *(len(row[2]) for row in rows)),
        ]
        print("")
        print("Summary:")
        print("  {:{}}  {:{}}  {:{}}".format(first_header, widths[0], "Result", widths[1], "Detail", widths[2]))
        print("  {}  {}  {}".format("-" * widths[0], "-" * widths[1], "-" * widths[2]))
        for thing, result, detail in rows:
            print("  {:{}}  {:{}}  {:{}}".format(thing, widths[0], result, widths[1], detail, widths[2]))

    if n_fail:
        _final(f"Completed with {n_fail} problem(s) -- see above.", error=True)
    elif n_deferred:
        _final(f"Complete. {n_deferred} item(s) deferred -- see above.", error=False)
    else:
        _final("Complete.", error=False)
    return n_fail


def print_install_blockers():
    if not INSTALL_BLOCKERS:
        return
    rows = sorted(INSTALL_BLOCKERS, key=lambda r: (r["area"], r["path"], r["pid"]))

    if _RICH:
        t = _RichTable(title="Processes Blocking Installation", show_lines=False, highlight=False)
        t.add_column("Area", style="cyan", no_wrap=True)
        t.add_column("Artifact", no_wrap=True)
        t.add_column("Reason", no_wrap=True)
        t.add_column("Owner", no_wrap=True)
        t.add_column("PID", justify="right", no_wrap=True)
        t.add_column("Path", style="dim")
        t.add_column("Command", style="dim")
        for row in rows:
            t.add_row(
                row["area"],
                row["artifact"],
                row["reason"],
                row["owner"],
                row["pid"],
                row["path"],
                row["command"],
            )
        assert _console is not None
        _console.print()
        _console.print(t)
        return

    print("")
    print("Processes Blocking Installation")
    headers = ("Area", "Artifact", "Reason", "Owner", "PID", "Path", "Command")
    data = [(r["area"], r["artifact"], r["reason"], r["owner"], r["pid"], r["path"], r["command"]) for r in rows]
    widths = [max(len(headers[i]), *(len(row[i]) for row in data)) for i in range(len(headers))]
    fmt = "  ".join("{:<" + str(w) + "}" for w in widths)
    print(fmt.format(*headers))
    print(fmt.format(*("-" * w for w in widths)))
    for row in data:
        print(fmt.format(*row))


def font_member(name):
    lower = name.lower()
    return lower.endswith((".ttf", ".otf", ".pcf", ".bdf", ".pcf.gz", ".bdf.gz"))


def font_zip_members(zip_src):
    """Font members of a zip; `zip_src` is a path or a seekable file object."""
    with zipfile.ZipFile(zip_src, "r") as zf:
        return [member for member in zf.namelist() if font_member(member) and os.path.basename(member)]


def extract_font_zip(zip_src, user_fonts_dir, members=None, progress=None, stamps=None, zip_digest=None):
    """Extract the font members of `zip_src` (a path or a seekable file
    object, e.g. _ArchiveStore.open_logical()) flat into user_fonts_dir. With
    `stamps` and the zip's `zip_digest`, a member whose installed copy is
    untouched since this installer wrote it is not decompressed again."""
    if progress is None:
        print(f"  Extracting: {getattr(zip_src, 'name', zip_src)} -> {user_fonts_dir}/")
    members = members if members is not None else font_zip_members(zip_src)
    with zipfile.ZipFile(zip_src, "r") as zf:
        for member in members:
            dest = os.path.join(user_fonts_dir, os.path.basename(member))
            if progress is not None:
                progress.step(os.path.basename(member))
            digest = f"{zip_digest}:{member}" if zip_digest else None
            if stamps is None or digest is None or not stamps.file_current(dest, digest):
                require_writable_parent(dest, "fonts")
                if os.path.isdir(dest) and not os.path.islink(dest):
                    # _write_stream_atomic would rmtree a real directory in
                    # the way: a user directory that merely shares a font
                    # member's name must survive (decision D-B).
                    raise InstallRefused(
                        f"font member {os.path.basename(member)} collides with existing directory {dest}; leaving it alone"
                    )
                with zf.open(member) as src:
                    _write_stream_atomic(src, dest, 0o644)
                if stamps is not None and digest is not None:
                    stamps.record_file(dest, digest)
            if progress is not None:
                progress.advance()


def _logical_zip_name(archive):
    """fonts/Hack.zip -> 'Hack.zip'; fonts/IosevkaTerm.zip.part-* -> 'IosevkaTerm.zip'."""
    b = os.path.basename(archive or "")
    i = b.find(".zip")
    return b[: i + 4] if i != -1 else b


# Installs before 2026-10-27 moved the whole fonts dir to fonts.bak[.N] on every
# reinstall (~2 GB each, unbounded) -- and with it the user's own fonts, out of
# fontconfig's path. The fonts phase no longer does that (decision D-B); these
# helpers find the copies left behind and remove only what the bundle supplies.


def _font_dirs(install_root, user_home):
    """The live fonts dirs an install can own: the per-user one and, for a
    shared tree, <prefix>/share/fonts. Deduplicated by realpath."""
    dirs = []
    for root in (user_home, install_root):
        d = os.path.join(_local_root(root), "share", "fonts")
        if all(os.path.realpath(d) != os.path.realpath(x) for x in dirs):
            dirs.append(d)
    return dirs


def _font_backup_dirs(fonts_dirs):
    """[(backup_dir, live_dir)]: every real `fonts.bak` / `fonts.bak.N` dir
    beside each live fonts dir, in name order."""
    found = []
    for live in fonts_dirs:
        parent, base = os.path.split(live)
        try:
            names = sorted(os.listdir(parent))
        except OSError:
            continue
        for name in names:
            if name != base + ".bak" and not re.fullmatch(re.escape(base) + r"\.bak\.\d+", name):
                continue
            path = os.path.join(parent, name)
            if os.path.isdir(path) and not os.path.islink(path):
                found.append((path, live))
    return found


def _bundled_font_names(repo_dir):
    """Basenames of every font member in the payload's font zips (any of them
    may sit in an old backup, nested or flat)."""
    names = set()
    fonts = os.path.join(repo_dir, PAYLOAD_DIR, "fonts")
    try:
        entries = sorted(os.listdir(fonts))
    except OSError:
        return names
    logical = {os.path.join(fonts, n[: -len(".part-000")] if n.endswith(".part-000") else n) for n in entries}
    for path in sorted(p for p in logical if p.endswith(".zip")):
        src = _archive.open_logical(path)
        if src is None:
            continue
        try:
            names.update(os.path.basename(m) for m in font_zip_members(src))
        except zipfile.BadZipFile, OSError:
            pass
        finally:
            src.close()
    return names


# Index files mkfontscale/mkfontdir/fc-cache generate in any font dir.
_FONT_DIR_METADATA = {".uuid", "fonts.dir", "fonts.scale"}


def _scan_font_backup(backup, live, bundle_names):
    """(superseded, kept, superseded_bytes) for one backup dir. A file is
    superseded when the live (flat) fonts dir has its basename, a bundled zip
    ships it, or it is generated font-dir metadata (_FONT_DIR_METADATA).
    Everything else may be the user's own and is kept."""
    try:
        live_names = set(os.listdir(live))
    except OSError:
        live_names = set()
    superseded, kept, size = [], [], 0
    for root, dirs, files in os.walk(backup):
        dirs.sort()
        for name in sorted(files):
            path = os.path.join(root, name)
            if name in live_names or name in bundle_names or name in _FONT_DIR_METADATA:
                superseded.append(path)
                with contextlib.suppress(OSError):
                    size += os.lstat(path).st_size
            else:
                kept.append(path)
    return superseded, kept, size


def _clean_font_backups(fonts_dirs, bundle_names):
    """Remove the superseded files from every font backup, then every dir left
    empty (the backup itself included). Returns
    [(backup_dir, removed_count, removed_bytes, kept_paths)]."""
    rows = []
    for backup, live in _font_backup_dirs(fonts_dirs):
        superseded, kept, size = _scan_font_backup(backup, live, bundle_names)
        removed = 0
        for path in superseded:
            try:
                os.unlink(path)
                removed += 1
            except PermissionError:
                _grant_owner_write(os.path.dirname(path))
                with contextlib.suppress(OSError):
                    os.unlink(path)
                    removed += 1
            except OSError:
                pass
        for root, _dirs, _files in sorted(os.walk(backup, topdown=False), key=lambda t: -len(t[0])):
            with contextlib.suppress(OSError):
                os.rmdir(root)
        rows.append((backup, removed, size, kept))
    return rows


def _doctor_font_backups(install_root, user_home, repo_dir=None):
    """Doctor lines for old font backups; returns the number of backup dirs."""
    backups = _font_backup_dirs(_font_dirs(install_root, user_home))
    if not backups:
        return 0
    bundle_names = _bundled_font_names(repo_dir or os.path.dirname(os.path.abspath(__file__)))
    total = 0
    lines = []
    for backup, live in backups:
        superseded, kept, size = _scan_font_backup(backup, live, bundle_names)
        total += size
        extra = f", {len(kept)} file(s) not from the bundle" if kept else ""
        lines.append(f"    {display_name(backup)}  {_human_size(size)} superseded{extra}")
    print(f"  old font backups from installs before 2026-10-27 ({len(backups)}, {_human_size(total)} superseded):")
    for line in lines:
        print(line)
    print("    `loadout clean --font-backups` removes the bundle copies; files not from the bundle stay")
    return len(backups)


def _write_fontconfig_snippet(fonts_dir, shared_root):
    """Point fontconfig at a shared fonts dir without writing anything in a $HOME.

    The generated config re-includes the system one (so /etc/fonts/conf.d and the
    user's own ~/.config/fontconfig/fonts.conf keep working) and appends the shared
    dir. The shell layer exports FONTCONFIG_FILE when this file exists, so every user
    of the tree sees the fonts with no per-user copy and no per-user dotfile.
    """
    conf_dir = os.path.join(_local_root(shared_root), "etc", "fonts")
    conf_path = os.path.join(conf_dir, "loadout-fonts.conf")
    marker = "Generated by engineering-loadout"
    if os.path.exists(conf_path):
        try:
            with open(conf_path, encoding="utf-8") as fh:
                if marker not in fh.read():
                    warn(f"fontconfig snippet: {conf_path} exists and is not loadout-owned; leaving it alone")
                    return conf_path
        except OSError:
            pass
    escaped = fonts_dir.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    body = (
        '<?xml version="1.0"?>\n'
        '<!DOCTYPE fontconfig SYSTEM "fonts.dtd">\n'
        "<fontconfig>\n"
        f"  <!-- {marker}: fonts shared from the loadout tree.\n"
        "       The shell layer exports FONTCONFIG_FILE when this file exists. -->\n"
        '  <include ignore_missing="yes">/etc/fonts/fonts.conf</include>\n'
        f"  <dir>{escaped}</dir>\n"
        "</fontconfig>\n"
    )
    require_writable_parent(conf_path, "fontconfig snippet")
    ensure_dir(conf_dir, "fontconfig snippet")
    fd, tmp = tempfile.mkstemp(prefix=".loadout-fontsconf.", dir=conf_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(body)
        # mkstemp creates 0600 and os.replace keeps it; the snippet is read by every
        # user of the shared tree through FONTCONFIG_FILE, so publish it world-readable.
        os.chmod(tmp, 0o644)
        os.replace(tmp, conf_path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise
    return conf_path


def install_fonts(repo_dir, home, selected_tools=None, registry=None, no_backup=False, shared_root=None):
    """Install the bundled fonts.

    `home` is the per-user root -- normally the real $HOME, so fonts land in
    ~/.local/share/fonts. `shared_root`, when given, is the install root of a tree
    that lives OUTSIDE the caller's HOME (a multi-user / --dest-dir tree): fonts are
    then installed ONCE into <shared_root>/share/fonts and a fontconfig snippet is
    written for the shell layer, keeping ~2 GB of fonts off every user's home
    directory and its disk quota.

    `no_backup` is accepted for the caller's uniform signature but no longer
    changes anything: the fonts dir is never moved aside (decision D-B).
    """
    # Which specific font archives to install. selected_tools=None -> install all
    # (non-selective). When a selection is given, map each selected font-* package
    # to its archive basename and install ONLY those -- otherwise --only font-hack
    # would still install every font.
    selected_zip_names = None
    if selected_tools is not None:
        font_pkgs = [n for n in selected_tools if n.startswith("font-")]
        if not font_pkgs:
            skipped("fonts (no font-* packages selected)", "")
            record_result("fonts", "SKIP", "no font-* packages in selected set")
            return
        selected_zip_names = set()
        for n in font_pkgs:
            entry = (registry or {}).get(n, {})
            archive = entry.get("archive", "")
            if archive:
                selected_zip_names.add(_logical_zip_name(archive))
    vendor_fonts_dir = os.path.join(repo_dir, PAYLOAD_DIR, "fonts")
    fonts_root = shared_root if shared_root is not None else home
    fonts_dir = os.path.join(_local_root(fonts_root), "share", "fonts")

    if not os.path.isdir(vendor_fonts_dir):
        print("Installing fonts...")
        skipped("fonts (no payload/fonts/ directory in repo)", f"Nerd Fonts will NOT be installed to {fonts_dir}")
        record_result("fonts", "SKIP", "no payload/fonts/ directory")
        return

    if os.path.islink(fonts_dir):
        # A symlink here is deliberate configuration -- almost always one font set
        # shared between users or filesystems, which is exactly what this phase would
        # otherwise duplicate. Leave it alone unless it is dead or points back into the
        # repo (writing into the source tree is never intended).
        target = os.path.realpath(fonts_dir)
        if os.path.isdir(target) and not _path_under(target, repo_dir):
            print(f"  Fonts dir is a symlink to {target}; leaving it alone (already shared/managed).")
            record_result("fonts", "SKIP", f"{fonts_dir} is a symlink to {target}; not overwriting")
            return
        require_writable_parent(fonts_dir, "fonts")
        print(f"  Removing stale symlink: {fonts_dir} -> {os.readlink(fonts_dir)}")
        os.unlink(fonts_dir)
    elif os.path.isdir(fonts_dir):
        # Never moved aside: that cost ~2 GB per reinstall (an unbounded
        # fonts.bak.N series) and took the user's own fonts out of fontconfig's
        # path. The bundle's files are replaced in place by inode swap
        # (extract_font_zip); every other file in the dir is left alone.
        require_writable_dir(fonts_dir, "fonts")
    ensure_dir(fonts_dir, "fonts")

    # Handles whole zips and chunked zips (.zip.part-000 sentinel). A chunked
    # zip is read in place through _archive.open_logical() -- never rejoined into
    # the temp root (the zips run to ~1 GB on what is often a tmpfs /tmp).
    # Each archive is verified once, when opened. Filter to the selected font
    # archives when a selection was given.
    seen_zips = set()
    zip_jobs = []
    _p = None
    stamps = _InstallStamps(_local_root(fonts_root))
    try:
        for name in sorted(os.listdir(vendor_fonts_dir)):
            if name.endswith(".zip"):
                zip_logical = os.path.join(vendor_fonts_dir, name)
            elif name.endswith(".zip.part-000"):
                zip_logical = os.path.join(vendor_fonts_dir, name[: -len(".part-000")])
            else:
                continue
            if zip_logical in seen_zips:
                continue
            seen_zips.add(zip_logical)
            if selected_zip_names is not None and os.path.basename(zip_logical) not in selected_zip_names:
                continue
            zip_src = _archive.open_logical(zip_logical)
            if zip_src is None:
                continue
            # open_logical verified the sources, so these hashes are memoized.
            zip_digest = hashlib.sha256(
                "".join(_sha256_file(p) for p in _archive.sources(zip_logical)).encode()
            ).hexdigest()
            zip_jobs.append((zip_src, font_zip_members(zip_src), zip_digest))

        _font_names = [os.path.basename(member) for _, members, _ in zip_jobs for member in members]
        _p = _ItemProgress("Installing fonts", _font_names) if _font_names else None
        for zip_src, members, zip_digest in zip_jobs:
            if members:
                extract_font_zip(zip_src, fonts_dir, members, _p, stamps=stamps, zip_digest=zip_digest)
            zip_src.close()
    finally:
        for zip_src, _, _ in zip_jobs:
            zip_src.close()
        if _p is not None:
            _p.stop()
        stamps.save()

    if shared_root is not None:
        conf_path = _write_fontconfig_snippet(fonts_dir, shared_root)
        print(f"  Shared fonts: {fonts_dir}")
        print(f"  fontconfig snippet: {conf_path}  (the shell layer exports FONTCONFIG_FILE for it)")
        record_result("fonts", "OK", f"{len(_font_names)} files -> {fonts_dir} (shared tree)")

    for name, path in (("mkfontscale", "/usr/bin/mkfontscale"), ("mkfontdir", "/usr/bin/mkfontdir")):
        tool = _find_tool(path)
        if tool:
            proc = run([tool, fonts_dir], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if proc.returncode != 0:
                warn(f"{name} failed for {fonts_dir} -- font metrics may be incomplete")

    fc_cache = _find_tool("/usr/bin/fc-cache")
    if fc_cache:
        proc = run([fc_cache, "-f", fonts_dir], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if proc.returncode != 0:
            warn(f"fc-cache failed for {fonts_dir} -- fontconfig cache may be stale")
    else:
        warn(
            "fc-cache is not available -- fontconfig cache was NOT refreshed; fonts may not appear until you run fc-cache manually"
        )

    old_backups = _font_backup_dirs([fonts_dir])
    if old_backups:
        print(
            f"  {len(old_backups)} old fonts.bak dir(s) from earlier installs sit beside {fonts_dir}; "
            "`loadout clean --font-backups` removes the bundle copies (see `loadout doctor`)."
        )

    if is_wsl():
        print("  WSL note: Linux GUI apps use these fonts through fontconfig.")


def _validate_tar_members(members, dest_real):
    """Shared safety check for tar extraction.

    Python <3.12 lacks tarfile's `filter='data'` parameter, so we have to
    enforce these rules ourselves. Even on 3.12+ we run the same check
    pre-extract to fail fast with a clear error before any side-effects.

    Rules:
      1. member.name must resolve inside dest_real (no absolute paths,
         no `..` escapes).
      2. symlinks and hardlinks must have linknames whose resolved target
         also stays inside dest_real (otherwise the planted link itself
         is fine but follow-on writes can escape).
      3. Reject device, FIFO, and char-special members on the legacy
         (no-filter) extraction path -- we never legitimately ship these.
    """
    for member in members:
        # Use normpath (not realpath) so pre-existing symlinks in dest don't cause false
        # positives -- e.g. ~/.terminfo -> /usr/share/terminfo would fail realpath but the
        # member name ./.terminfo is safe. normpath still catches absolute paths and .. escapes.
        target_norm = os.path.normpath(os.path.join(dest_real, member.name))
        if not (target_norm == dest_real or target_norm.startswith(dest_real + os.sep)):
            raise RuntimeError(f"unsafe tar member path: {member.name}")
        if member.issym() or member.islnk():
            linkname = member.linkname or ""
            # Symlinks resolve relative to the symlink's own directory; hardlinks
            # resolve relative to the archive root (which is dest_real for us).
            if member.issym():
                base = os.path.dirname(os.path.join(dest_real, member.name))
            else:
                base = dest_real
            link_real = os.path.realpath(os.path.join(base, linkname))
            if not (link_real == dest_real or link_real.startswith(dest_real + os.sep)):
                raise RuntimeError(f"unsafe tar link target: {member.name} -> {linkname}")


def _remove_symlinks_blocking_dirs(members, dest_dir):
    """Before extracting, unlink any symlinks in dest that would block directory members.

    Python 3.12+ tarfile filter='data' refuses to follow existing symlinks, but a
    symlink like ~/.terminfo -> /usr/share/terminfo still has to be removed first
    so a directory member by that name can be created in its place.

    Behaviour controlled by --install-follows-symlinks:
      no            -- always unlink, replace with real dir.
      yes           -- never unlink, follow all symlinks.
      auto (default) -- follow only if the symlink target is writable by the
                        current user; otherwise unlink and replace.
    """
    if _FOLLOW_SYMLINKS == "yes":
        return
    for member in members:
        if not member.isdir():
            continue
        dest_path = os.path.join(dest_dir, member.name)
        dest_norm = os.path.normpath(dest_path)
        if os.path.islink(dest_norm):
            if _FOLLOW_SYMLINKS == "auto" and os.access(dest_norm, os.W_OK):
                continue  # writable target -- follow
            os.unlink(dest_norm)


def safe_extract_tar(tf, dest_dir):
    require_writable_dir(dest_dir, "archive extraction")
    dest_real = os.path.realpath(dest_dir)
    members = tf.getmembers()
    _validate_tar_members(members, dest_real)
    _remove_symlinks_blocking_dirs(members, dest_dir)
    tf.extractall(dest_dir, filter="data")


def _place_staged_tree(stage, dest_dir):
    """Move an extracted staging tree into dest_dir entry by entry.

    Directories are created (or kept, including a symlinked dir that
    _remove_symlinks_blocking_dirs chose to follow); files and symlinks move
    into place with os.replace -- an inode swap. A non-directory that would
    replace a real directory is refused, never rmtree'd: extractall failed
    loudly on that clash, and the directory may hold user or foreign content in
    the prefix. Only directories created here get a mode, deepest-first after
    their children are placed, so a read-only archive directory cannot block its
    own contents. An existing directory keeps its mode (the staged one is just
    the installer's umask) and only gains owner write/execute.
    Returns the entries placed."""
    placed = 0
    dir_modes = []
    for root, dirs, files in os.walk(stage):
        rel = os.path.relpath(root, stage)
        target_root = dest_dir if rel == "." else os.path.join(dest_dir, rel)
        descend = []
        for name in dirs:
            src = os.path.join(root, name)
            tgt = os.path.join(target_root, name)
            if os.path.islink(src):
                files.append(name)  # a symlink to a dir is placed like a file
                continue
            if os.path.isdir(tgt):
                _grant_owner_write(tgt)
            else:
                if os.path.lexists(tgt):
                    remove_path(tgt)
                os.mkdir(tgt)
                dir_modes.append((tgt, stat.S_IMODE(os.lstat(src).st_mode)))
            descend.append(name)
            placed += 1
        dirs[:] = descend
        for name in files:
            src = os.path.join(root, name)
            tgt = os.path.join(target_root, name)
            if os.path.isdir(tgt) and not os.path.islink(tgt):
                raise InstallRefused(
                    f"archive entry '{os.path.relpath(tgt, dest_dir)}' would replace an existing directory; "
                    "move it aside and re-run"
                )
            try:
                os.replace(src, tgt)
            except OSError as exc:
                # A followed symlinked dir can sit on another filesystem.
                if exc.errno != errno.EXDEV or os.path.islink(src):
                    raise
                _copy_atomic(src, tgt, stat.S_IMODE(os.lstat(src).st_mode))
            placed += 1
    for tgt, mode in reversed(dir_modes):
        try:
            # mkdir inherited setgid from the parent; keep it.
            setgid = os.lstat(tgt).st_mode & stat.S_ISGID
            os.chmod(tgt, mode | setgid | stat.S_IWUSR | stat.S_IXUSR)
        except OSError:
            pass
    return placed


def extract_tar_replacing(archive_path, dest_dir):
    """Extract into dest_dir by inode swap, never by truncating files in place.

    Members are validated as before, extracted (filter="data") into a
    dot-hidden staging dir inside dest_dir -- same filesystem, so the moves
    are renames -- and then placed by _place_staged_tree. A running process
    with an old library mmap'd keeps the old inode. The staging dir is always
    removed, so a refused or interrupted archive leaves dest_dir unchanged
    except for entries already placed. Returns the archive's non-directory
    entries (relative paths) -- what an install stamp snapshots."""
    require_writable_dir(dest_dir, "archive extraction")
    dest_real = os.path.realpath(dest_dir)
    with tarfile.open(archive_path, "r:*") as tf:
        members = tf.getmembers()
        _validate_tar_members(members, dest_real)
        _remove_symlinks_blocking_dirs(members, dest_dir)
        stage = tempfile.mkdtemp(prefix=".loadout-stage.", dir=dest_dir)
        p = _ItemProgress("  " + os.path.basename(archive_path), (), total=len(members)) if _RICH else None
        # try/finally: a raised tf.extract must still stop the Progress, else its
        # cursor-hide (ESC[?25l) is never restored and the terminal cursor vanishes.
        try:
            for member in members:
                tf.extract(member, stage, filter="data")
                if p is not None:
                    p.advance()
            _place_staged_tree(stage, dest_dir)
            if p is not None:
                p.advance()
        finally:
            if p is not None:
                p.stop()
            if os.path.lexists(stage):
                _rmtree_healing(stage)
    return [os.path.normpath(mb.name) for mb in members if not mb.isdir()]


def pv_extract_tar(archive_path, dest_dir, fresh=False):
    """Extract a tar archive with a Rich member-count progress bar.

    Install destinations go through extract_tar_replacing (inode swap).
    fresh=True is for a brand-new private temp dir (portable-python's
    install.sh staging), where nothing can be mapped and a direct extract is
    enough."""
    if not fresh:
        return extract_tar_replacing(archive_path, dest_dir)
    require_writable_dir(dest_dir, "archive extraction")
    dest_real = os.path.realpath(dest_dir)

    with tarfile.open(archive_path, "r:*") as tf:
        members = tf.getmembers()
        _validate_tar_members(members, dest_real)
        _remove_symlinks_blocking_dirs(members, dest_dir)

        if not _RICH:
            safe_extract_tar(tf, dest_dir)
            return

        p = _ItemProgress("  " + os.path.basename(archive_path), (), total=len(members))
        # try/finally: a raised tf.extract must still stop the Progress, else its
        # cursor-hide (ESC[?25l) is never restored and the terminal cursor vanishes.
        try:
            for member in members:
                tf.extract(member, dest_dir, filter="data")
                p.advance()
            p.advance()
        finally:
            p.stop()


# The build-time placeholder every relocatable artifact carries in place of its
# deployed local root. Runtime archives declare it per package as
# `relocate_token` in packages.json (modules, verilator, iverilog, taplo); this
# constant is for the one artifact the registry cannot cover -- envs/helix's
# languages.toml, a `kind: env` config file rather than an archive member. Keep
# the two spellings identical.
RELOCATION_TOKEN = "/__LOADOUT_RELOC_ROOT__"


def _relocate_root_error(relocate_root):
    """Return a message if *relocate_root* is not a safe relative subtree, else None.

    Shared by the install-time scope resolver (which raises) and the startup
    registry gate (which collects messages), so both agree on exactly what a
    valid ``relocate_root`` is: a non-empty relative path that normalizes to a
    real subdirectory and cannot escape upward.
    """
    if not isinstance(relocate_root, str) or not relocate_root:
        return "relocate_root must be a non-empty relative path"
    if os.path.isabs(relocate_root):
        return "relocate_root must be relative, not absolute"
    normalized = os.path.normpath(relocate_root)
    if normalized in ("", ".", "..") or normalized.startswith(".." + os.sep):
        return f"unsafe relocate_root: {relocate_root!r}"
    return None


def _runtime_relocation_scope(install_to, relocate_root, pkg_name):
    """Return a safe, non-symlinked package subtree for token relocation.

    Runtime archives share an install root (normally ``~/.local``), so token
    replacement must never walk that whole tree: it could rewrite unrelated
    packages. ``relocate_root`` is registry metadata relative to ``install_to``
    and selects only files owned by this runtime package.
    """
    err = _relocate_root_error(relocate_root)
    if err:
        raise RuntimeError(f"{pkg_name} runtime: {err}")
    normalized = os.path.normpath(relocate_root)

    install_real = os.path.realpath(install_to)
    scope = os.path.join(install_to, normalized)
    scope_real = os.path.realpath(scope)
    if not (scope_real == install_real or scope_real.startswith(install_real + os.sep)):
        raise RuntimeError(f"{pkg_name} runtime: relocate_root escapes install target: {relocate_root!r}")
    if os.path.islink(scope):
        raise RuntimeError(f"{pkg_name} runtime: relocate_root must not be a symlink: {scope}")
    if not os.path.isdir(scope):
        raise RuntimeError(f"{pkg_name} runtime: relocation scope was not extracted: {scope}")
    return scope


def _iter_relocation_files(scope):
    """Yield regular non-symlink files below *scope* without following links."""
    for dirpath, dirnames, filenames in os.walk(scope, topdown=True, followlinks=False):
        # os.walk does not follow links by default, but pruning them explicitly
        # makes the non-traversal guarantee obvious and stable across callers.
        dirnames[:] = [name for name in dirnames if not os.path.islink(os.path.join(dirpath, name))]
        for filename in filenames:
            path = os.path.join(dirpath, filename)
            try:
                mode = os.lstat(path).st_mode
            except FileNotFoundError:
                # A concurrently removed file is not a valid complete runtime;
                # the final residual scan will surface it if it mattered.
                continue
            if stat.S_ISREG(mode):
                yield path


def relocate_runtime_token(install_to, pkg_name, token, relocate_root):
    """Replace a runtime archive's build token with its deployed local root.

    The archive builder proves the token occurs only in text files. Recheck
    that invariant at install time before writing anything: a token in an ELF
    or NUL-containing file is a packaging error, never something to patch.
    Returns the number of files rewritten and raises ``RuntimeError`` on a
    malformed or silently-unpatched runtime.
    """
    if not isinstance(token, str) or not token:
        raise RuntimeError(f"{pkg_name} runtime: relocate_token must be a non-empty string")
    try:
        token_bytes = token.encode("ascii")
    except UnicodeEncodeError as exc:
        raise RuntimeError(f"{pkg_name} runtime: relocate_token must be ASCII") from exc
    if b"\0" in token_bytes:
        raise RuntimeError(f"{pkg_name} runtime: relocate_token must not contain NUL")

    local_root = os.path.abspath(install_to)
    if token in local_root:
        raise RuntimeError(f"{pkg_name} runtime: deployment root unexpectedly contains relocation token")
    replacement = local_root.encode("utf-8")
    scope = _runtime_relocation_scope(install_to, relocate_root, pkg_name)

    # Preflight every replacement before mutation. This makes a malformed
    # archive fail loudly instead of partially relocating its text files.
    replacements = []
    for path in _iter_relocation_files(scope):
        with open(path, "rb") as fh:
            data = fh.read()
        if token_bytes not in data:
            continue
        if data.startswith(b"\x7fELF"):
            raise RuntimeError(f"{pkg_name} runtime: relocation token found in ELF: {path}")
        if b"\0" in data:
            raise RuntimeError(f"{pkg_name} runtime: relocation token found in binary data: {path}")
        try:
            data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise RuntimeError(f"{pkg_name} runtime: relocation token found in non-UTF-8 text: {path}") from exc
        replacements.append((path, data.replace(token_bytes, replacement), os.stat(path).st_mode))

    if not replacements:
        raise RuntimeError(f"{pkg_name} runtime: relocation token was not found under {scope}")

    for path, data, mode in replacements:
        require_writable_parent(path, f"{pkg_name} runtime relocation")
        fd, tmp_path = tempfile.mkstemp(prefix=".loadout-relocate.", dir=os.path.dirname(path))
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            os.chmod(tmp_path, stat.S_IMODE(mode))
            os.replace(tmp_path, path)
        except BaseException:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(tmp_path)
            raise

    residual = []
    for path in _iter_relocation_files(scope):
        with open(path, "rb") as fh:
            if token_bytes in fh.read():
                residual.append(path)
    if residual:
        shown = ", ".join(residual[:3])
        raise RuntimeError(f"{pkg_name} runtime: relocation token remains after patch: {shown}")
    return len(replacements)


# zsh is built with --prefix set to this placeholder (see build/build-zsh.sh,
# which asserts the length). zsh bakes the prefix into libzsh as its default
# module_path AND fpath, and MODULE_PATH from the environment is ignored, so
# no wrapper can redirect it -- the bytes are patched to the deployed prefix
# at install time by _relocate_zsh_prefix below.
_ZSH_PREFIX_TOKEN = "/tmp/__LOADOUT_ZSH_PREFIX__/" + "x" * 68


def _relocate_zsh_prefix(install_to):
    """Rewrite zsh's build-prefix placeholder to the deployed install prefix.

    ELF files get an in-place same-size patch (real prefix + NUL pad --
    offsets must not move); text files a full rewrite. Lengths never grow.
    Raises RuntimeError -- a loud phase FAIL, never a silently broken shell --
    when the real prefix does not fit the placeholder or any token remains
    afterwards. Returns the number of files patched; 0 when the token is
    absent (pre-placeholder payloads, or an already-relocated tree).
    """
    token = _ZSH_PREFIX_TOKEN.encode("ascii")
    root = os.path.abspath(install_to)
    try:
        real = root.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise RuntimeError(f"zsh runtime: install prefix is not UTF-8: {root!r}") from exc
    if b"\0" in real:
        raise RuntimeError(f"zsh runtime: install prefix contains NUL: {root!r}")
    if len(real) > len(token):
        raise RuntimeError(
            f"zsh runtime: install prefix {root!r} ({len(real)} bytes) "
            f"does not fit the {len(token)}-byte build placeholder -- refusing "
            "to ship a shell whose modules cannot load"
        )

    subtrees = (os.path.join(root, "bin", "zsh"), os.path.join(root, "lib", "zsh"), os.path.join(root, "share", "zsh"))
    candidates = []
    for base in subtrees:
        if os.path.isfile(base) and not os.path.islink(base):
            candidates.append(base)
        elif os.path.isdir(base) and not os.path.islink(base):
            for dirpath, _dirnames, filenames in os.walk(base):
                for name in filenames:
                    full = os.path.join(dirpath, name)
                    # Never patch through a symlink: its target is patched via
                    # its own path (or is outside the tree entirely).
                    if not os.path.islink(full):
                        candidates.append(full)
    targets = []
    for path in candidates:
        try:
            with open(path, "rb") as fh:
                if token in fh.read():
                    targets.append(path)
        except OSError:
            continue
    if not targets:
        return 0

    # The token is always a PREFIX of a longer NUL-terminated baked path
    # (token + b"/lib/zsh/5.9", token + b"/share/zsh/..."). Patching the
    # token alone would NUL-terminate the string early and amputate the
    # suffix (module_path would become the bare prefix). Rewrite each whole
    # occurrence as real + suffix, NUL-padded to its original length.
    token_re = re.compile(re.escape(token) + rb"([^\0]*)")

    def _patch_elf_occurrence(match):
        new = real + match.group(1)
        if len(new) > len(match.group(0)):
            raise RuntimeError(
                f"zsh runtime: patched path does not fit ({len(new)} > {len(match.group(0))}) -- refusing"
            )
        return new + b"\0" * (len(match.group(0)) - len(new))

    for path in targets:
        require_writable_parent(path, "zsh runtime relocation")
        with open(path, "rb") as fh:
            data = fh.read()
        mode = stat.S_IMODE(os.stat(path).st_mode)
        if data.startswith(b"\x7fELF"):
            patched = token_re.sub(_patch_elf_occurrence, data)
            assert len(patched) == len(data)
            with open(path, "rb+") as fh:
                fh.write(patched)
        else:
            if b"\0" in data:
                raise RuntimeError(f"zsh runtime: placeholder found in binary data: {path}")
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise RuntimeError(f"zsh runtime: placeholder found in non-UTF-8 text: {path}") from exc
            patched = text.replace(_ZSH_PREFIX_TOKEN, root).encode("utf-8")
            fd, tmp_path = tempfile.mkstemp(prefix=".loadout-zsh.", dir=os.path.dirname(path))
            try:
                with os.fdopen(fd, "wb") as fh:
                    fh.write(patched)
                os.chmod(tmp_path, mode)
                os.replace(tmp_path, path)
            except BaseException:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(tmp_path)
                raise

    residual = []
    for path in candidates:
        try:
            with open(path, "rb") as fh:
                if token in fh.read():
                    residual.append(path)
        except OSError:
            continue
    if residual:
        shown = ", ".join(residual[:3])
        raise RuntimeError(f"zsh runtime: placeholder remains after patch: {shown}")
    return len(targets)


def install_runtime_archives(repo_dir, home, selected_tools, registry):
    """Generic runtime archive installer driven by packages.json metadata.

    Handles packages where 'sentinel' + 'install_to' are set, following the
    standard pattern: find runtime/<archive_name>.tar.xz, extract to
    install_to, verify sentinel path.

    Optional fields per package entry:
      archive_name: filename override (default: "<pkg_name>.tar.xz")
      remove_before_extract: str or list of paths (relative to install_to) to
                             remove before extracting (avoids stale files)
      chmod_sentinel: bool -- chmod 755 on sentinel file after extraction
      missing_hint: str -- shown when archive not found
      relocate_token: distinctive ASCII build-path token to replace after extract
      relocate_root: package-relative subtree to scan for relocate_token (never
                     scan an entire shared install root)

    Packages with non-trivial post-extract logic stay in dedicated functions:
      vim (rename step), mate-terminal (glib-compile-schemas), nvim-qt (shim copy).

    Returns the names the archives placed (or found current) in <prefix>/bin,
    for the end-of-install ldd check.
    """
    bins = set()
    platform_dir = select_prebuilt_platform_dir(os.path.join(repo_dir, PAYLOAD_DIR))
    if not platform_dir:
        warn("No pre-built platform directory found; skipping runtime archives")
        return bins

    for pkg_name, entry in registry.items():
        if pkg_name.startswith("@"):
            continue
        sentinel_rel = entry.get("sentinel", "")
        install_to_raw = entry.get("install_to", "")
        if not sentinel_rel or not install_to_raw:
            continue

        if selected_tools is not None and pkg_name not in selected_tools:
            record_result(f"{pkg_name} runtime", "SKIP", "not in selected tools")
            continue

        try:
            bins |= _install_runtime_archive(pkg_name, entry, platform_dir, home, sentinel_rel, install_to_raw) or set()
        except (OSError, RuntimeError, tarfile.TarError, InstallRefused, lzma.LZMAError, EOFError) as exc:
            # One bad archive must not abort every runtime archive after it.
            # lzma.LZMAError is not an OSError, and a truncated xz raises
            # EOFError, so both need naming here.
            # ContentVerificationError is none of these and still propagates.
            detail = f"{type(exc).__name__}: {exc}"
            if isinstance(exc, OSError) and exc.errno == errno.ETXTBSY:
                path = _os_error_path(exc)
                record_in_use_blocker(f"{pkg_name} runtime", os.path.basename(path or pkg_name), path)
            warn(f"{pkg_name} runtime: {detail}")
            record_result(f"{pkg_name} runtime", "FAIL", detail)
    return bins


def _install_runtime_archive(pkg_name, entry, platform_dir, home, sentinel_rel, install_to_raw):
    """One package of install_runtime_archives: resolve, extract, relocate,
    check the sentinel, record the row. Returns its <prefix>/bin names."""
    archive_name = entry.get("archive_name", f"{pkg_name}.tar.xz")
    archive_logical = os.path.join(platform_dir, "runtime", archive_name)
    sources = _archive.sources(archive_logical)
    if sources is None:
        hint = entry.get("missing_hint", "")
        skipped(
            f"{pkg_name} runtime (no {archive_name} in payload/<platform>/runtime/)",
            hint,
        )
        record_result(f"{pkg_name} runtime", "SKIP", f"no bundled {archive_name}")
        return

    install_to = _resolve_install_to(install_to_raw, home)
    _verify_source_files(sources)
    stamps = _InstallStamps(_local_root(home))
    key = _stamp_key("runtime", pkg_name, [_sha256_file(p) for p in sources], os.path.realpath(install_to), entry)
    if stamps.step_current("runtime", pkg_name, key, install_to):
        record_result(f"{pkg_name} runtime", "OK", f"unchanged ({archive_name} already in {install_to})")
        _vprint(f"  unchanged: {pkg_name} runtime")
        return _prefix_bin_names(home, install_to, stamps.step_rels("runtime", pkg_name))
    stamps.forget_step("runtime", pkg_name)
    archive = _archive.resolve(archive_logical)
    # finally: a rejoined chunked archive is not kept until exit, even when
    # extraction fails and the phase moves on to the next archive.
    try:
        ensure_dir(install_to, f"{pkg_name} runtime")

        rbe = entry.get("remove_before_extract")
        if rbe:
            if isinstance(rbe, str):
                rbe = [rbe]
            for rel in rbe:
                remove_if_exists(os.path.join(install_to, rel))

        placed = pv_extract_tar(archive, install_to)
    finally:
        _archive.release(archive)
    bins = _prefix_bin_names(home, install_to, placed)

    if pkg_name == "pyright":
        remove_stale_pyright_python_shims(os.path.join(install_to, "bin"))

    if pkg_name == "zsh":
        # libzsh bakes the build prefix as its default module_path/fpath
        # (MODULE_PATH env is ignored) -- patch the placeholder the build
        # script baked in to this deployment's prefix. Loud FAIL on any
        # misfit: a zsh whose modules cannot load must never ship silent.
        try:
            relocated = _relocate_zsh_prefix(install_to)
        except (InstallRefused, OSError, RuntimeError) as exc:
            detail = f"prefix relocation failed: {exc}"
            warn(f"{pkg_name} runtime: {detail}")
            record_result(f"{pkg_name} runtime", "FAIL", detail)
            return bins
        if relocated:
            print(f"  Relocated {pkg_name} prefix: {relocated} files")

    relocate_token = entry.get("relocate_token")
    if relocate_token is not None:
        try:
            relocated = relocate_runtime_token(
                install_to,
                pkg_name,
                relocate_token,
                entry.get("relocate_root"),
            )
        except (InstallRefused, OSError, RuntimeError) as exc:
            detail = f"relocation failed: {exc}"
            warn(f"{pkg_name} runtime: {detail}")
            record_result(f"{pkg_name} runtime", "FAIL", detail)
            return bins
        print(f"  Relocated {pkg_name} runtime: {relocated} text files")

    sentinel = os.path.join(install_to, sentinel_rel)
    sentinel_ok = os.path.isfile(sentinel) or os.path.isdir(sentinel)

    if entry.get("chmod_sentinel") and os.path.isfile(sentinel):
        os.chmod(sentinel, 0o755)

    if sentinel_ok:
        stamps.record_step("runtime", pkg_name, key, install_to, placed or [])
        record_result(f"{pkg_name} runtime", "OK", f"{archive} -> {install_to}")
        print(f"  Installed: {archive} -> {install_to}/")
    else:
        warn(f"{pkg_name} runtime: {archive_name} extracted but {sentinel} not found")
        record_result(f"{pkg_name} runtime", "FAIL", f"sentinel not found at {sentinel}")
    return bins


_PYTHON_MODULE_FAMILY_BLOCK = (
    'if {[info commands family] ne ""} {\n    family python\n} else {\n    conflict python\n}\n'
)


def _python_modulefile_text(prefix, minor):
    """The exact Environment Modules file for one bundled interpreter.

    LOADOUT_PYTHON is the uv launcher's pin source; UV_PYTHON_DOWNLOADS covers
    a user's own uv. Nothing here exports PYTHONPATH, PYTHONHOME,
    LD_LIBRARY_PATH or UV_PYTHON: UV_PYTHON outranks a project's
    .python-version and redirects `uv pip` inside an activated venv, and the
    Python* variables leak into every child Python (EDA tools' own builds).
    `family python` (EM 5.1+) degrades to `conflict python` on older host EM.
    """
    return (
        "#%Module1.0\n"
        "##\n"
        f"## python/{minor} -- loadout-managed CPython {minor}\n"
        "##\n"
        "proc ModulesHelp { } {\n"
        f'    puts stderr "CPython {minor} from loadout ({prefix}/opt/python/{minor})"\n'
        "}\n"
        f'module-whatis "CPython {minor} (loadout)"\n'
        + _PYTHON_MODULE_FAMILY_BLOCK
        + f"prepend-path PATH {{{prefix}/opt/python/{minor}/bin}}\n"
        f"setenv LOADOUT_PYTHON {{{prefix}/opt/python/{minor}/bin/python3}}\n"
        "setenv UV_PYTHON_DOWNLOADS never\n"
    )


def _python_loaded_modulefile_text(prefix, minor, calver):
    """Environment Modules file for the curated python-loaded venv.

    Lives under the same `python/` root (`python/loaded/<minor>/<calver>`) so
    one-argument `module switch` works between base interpreters and the suite,
    and `<4.5` `conflict python` covers both without extra root names. Never
    exports VIRTUAL_ENV: PEP 405 resolves pyvenv.cfg from argv[0], while
    VIRTUAL_ENV would let bare `uv pip install` mutate the shared suite and
    make the uv launcher skip project `.venv` discovery.
    """
    venv = f"{prefix}/share/python-loaded/venv"
    return (
        "#%Module1.0\n"
        "##\n"
        f"## python/loaded/{minor}/{calver} -- loadout-managed python-loaded {calver} (CPython {minor})\n"
        "##\n"
        "proc ModulesHelp { } {\n"
        f'    puts stderr "python-loaded {calver} (CPython {minor}) from loadout ({venv})"\n'
        "}\n"
        f'module-whatis "python-loaded {calver} on CPython {minor} (loadout)"\n'
        + _PYTHON_MODULE_FAMILY_BLOCK
        + f"prepend-path PATH {{{venv}/bin}}\n"
        f"setenv LOADOUT_PYTHON {{{venv}/bin/python3}}\n"
        "setenv UV_PYTHON_DOWNLOADS never\n"
    )


def _stage_primary_python_opt_bin(prefix, minor):
    """Populate <prefix>/opt/python/<minor>/bin with symlinks to <prefix>/bin's
    Python entrypoints so `python/<minor>` can prepend PATH without hoisting
    every non-Python tool in <prefix>/bin or stripping <prefix>/bin on unload.
    """
    src_bin = os.path.join(prefix, "bin")
    opt_bin = os.path.join(prefix, "opt", "python", minor, "bin")
    ensure_dir(opt_bin, f"python-{minor} opt bin")
    names = (
        f"python{minor}",
        "python3",
        f"python{minor}-config",
        "python3-config",
        f"pip{minor}",
        "pip3",
        "pip",
        f"idle{minor}",
        "idle3",
        f"pydoc{minor}",
        "pydoc3",
    )
    for name in names:
        src = os.path.join(src_bin, name)
        if not os.path.lexists(src):
            continue
        target = os.path.join("..", "..", "..", "..", "bin", name)
        link = os.path.join(opt_bin, name)
        try:
            if os.path.islink(link) and os.readlink(link) == target:
                continue
        except OSError:
            pass
        tmp_link = f"{link}.tmp.{os.getpid()}"
        remove_if_exists(tmp_link)
        os.symlink(target, tmp_link)
        os.replace(tmp_link, link)
    py_link = os.path.join(opt_bin, "python")
    py_target = (
        os.path.join("..", "..", "..", "..", "bin", "python")
        if os.path.lexists(os.path.join(src_bin, "python"))
        else "python3"
    )
    try:
        if not (os.path.islink(py_link) and os.readlink(py_link) == py_target):
            tmp_link = f"{py_link}.tmp.{os.getpid()}"
            remove_if_exists(tmp_link)
            os.symlink(py_target, tmp_link)
            os.replace(tmp_link, py_link)
    except OSError:
        pass


def _write_modulefile_if_changed(dest, text, result_name):
    try:
        with open(dest, encoding="utf-8") as fh:
            if fh.read() == text:
                record_result(result_name, "OK", f"unchanged ({dest})")
                _vprint(f"  unchanged: {result_name}")
                return
    except OSError:
        pass
    ensure_dir(os.path.dirname(dest), result_name)
    _write_stream_atomic(io.BytesIO(text.encode()), dest, 0o644)
    record_result(result_name, "OK", dest)
    print(f"  Installed: modulefile {dest}")


def _sync_python_modulerc(mf_root):
    if not os.path.isdir(mf_root):
        return
    lines = ["#%Module1.0\n"]
    if os.path.isfile(os.path.join(mf_root, _BUNDLED_PY)):
        lines.append(f"module-version python/{_BUNDLED_PY} default\n")
    loaded_root = os.path.join(mf_root, "loaded")
    if os.path.isdir(loaded_root):
        for minor in sorted(os.listdir(loaded_root)):
            minor_dir = os.path.join(loaded_root, minor)
            if os.path.isdir(minor_dir) and any(
                os.path.isfile(os.path.join(minor_dir, f)) for f in os.listdir(minor_dir)
            ):
                lines.append(f"module-alias python/{minor}-loaded python/loaded/{minor}\n")
    text = "".join(lines)
    dest = os.path.join(mf_root, ".modulerc")
    try:
        with open(dest, encoding="utf-8") as fh:
            if fh.read() == text:
                return
    except OSError:
        pass
    _write_stream_atomic(io.BytesIO(text.encode()), dest, 0o644)


def install_python_modulefiles(repo_dir, home, selected_tools, registry):
    """Write <prefix>/share/modulefiles/python/... for installed base Pythons
    (including portable-python 3.15) and python-loaded, plus python/.modulerc.

    Skipped when a package is not selected or its interpreter is absent (a
    modulefile pointing at nothing is worse than none). Files are rewritten
    only when their content changed, through the same atomic inode swap as
    every other installed file, so an already-loaded module in a running shell
    keeps its loaded interpreter.
    """
    prefix = _local_root(home)
    reg = registry or {}
    mf_root = os.path.join(prefix, "share", "modulefiles", "python")
    python_pkgs = {"portable-python", "python-loaded"} | {
        name
        for name, entry in reg.items()
        if not name.startswith("@") and entry.get("kind") == "python-base" and entry.get("python_version")
    }
    any_python_selected = selected_tools is None or bool(python_pkgs & set(selected_tools))

    if "portable-python" in reg:
        result_name = "portable-python modulefile"
        explicitly_selected = selected_tools is None or "portable-python" in selected_tools
        primary_bin = os.path.join(prefix, "bin", _BUNDLED_PY_BIN)
        if not os.access(primary_bin, os.X_OK):
            primary_bin = os.path.join(prefix, "bin", "python3")
        if not explicitly_selected and not (any_python_selected and os.access(primary_bin, os.X_OK)):
            record_result(result_name, "SKIP", "not in selected tools")
        elif not os.access(primary_bin, os.X_OK):
            skipped(
                f"{result_name} (no interpreter at {primary_bin})",
                f"`module load python/{_BUNDLED_PY}` will NOT work",
            )
            record_result(result_name, "SKIP", f"no interpreter at {primary_bin}")
        else:
            _stage_primary_python_opt_bin(prefix, _BUNDLED_PY)
            dest = os.path.join(mf_root, _BUNDLED_PY)
            _write_modulefile_if_changed(dest, _python_modulefile_text(prefix, _BUNDLED_PY), result_name)

    for pkg_name, entry in reg.items():
        if pkg_name.startswith("@") or entry.get("kind") != "python-base":
            continue
        minor = entry.get("python_version")
        if not minor:
            continue
        result_name = f"{pkg_name} modulefile"
        explicitly_selected = selected_tools is None or pkg_name in selected_tools
        interpreter = os.path.join(_resolve_install_to(entry.get("install_to", ""), home), "bin", "python3")
        if not explicitly_selected and not (any_python_selected and os.access(interpreter, os.X_OK)):
            record_result(result_name, "SKIP", "not in selected tools")
            continue
        if not os.access(interpreter, os.X_OK):
            skipped(
                f"{result_name} (no interpreter at {interpreter})",
                f"`module load python/{minor}` will NOT work",
            )
            record_result(result_name, "SKIP", f"no interpreter at {interpreter}")
            continue
        dest = os.path.join(mf_root, minor)
        _write_modulefile_if_changed(dest, _python_modulefile_text(prefix, minor), result_name)

    if "python-loaded" in reg:
        suite_entry = reg["python-loaded"]
        result_name = "python-loaded modulefile"
        explicitly_selected = selected_tools is None or "python-loaded" in selected_tools
        suite_dest = _resolve_install_to(_SUITE_INSTALL_TO, home)
        suite_py = os.path.join(suite_dest, "venv", "bin", "python3")
        if not explicitly_selected and not (any_python_selected and os.access(suite_py, os.X_OK)):
            record_result(result_name, "SKIP", "not in selected tools")
        else:
            lock_rel = suite_entry.get("lock", "")
            lock_path = os.path.join(repo_dir, lock_rel) if lock_rel else ""
            meta = _suite_lock_meta(lock_path) if lock_path and os.path.isfile(lock_path) else {}
            calver = meta.get("version") or suite_entry.get("version", "")
            py_ver = meta.get("python", "")
            minor = ".".join(py_ver.split(".")[:2]) if py_ver and "." in py_ver else _BUNDLED_PY
            if not os.access(suite_py, os.X_OK) or not calver:
                skipped(
                    f"{result_name} (no suite interpreter at {suite_py})",
                    f"`module load python/loaded/{minor}` will NOT work",
                )
                record_result(result_name, "SKIP", f"no suite interpreter at {suite_py}")
            else:
                loaded_dir = os.path.join(mf_root, "loaded", minor)
                dest = os.path.join(loaded_dir, calver)
                _write_modulefile_if_changed(dest, _python_loaded_modulefile_text(prefix, minor, calver), result_name)
                if os.path.isdir(loaded_dir):
                    for name in sorted(os.listdir(loaded_dir)):
                        if name != calver:
                            remove_if_exists(os.path.join(loaded_dir, name))
    _sync_python_modulerc(mf_root)


def _prefix_bin_names(home, root, rels):
    """Names of the entries in rels (relative to root) that sit directly in
    <prefix>/bin: a runtime archive's share of the end-of-install ldd check
    (node from node.tar.xz is the libatomic.so.1 case)."""
    bin_dir = os.path.normpath(os.path.join(_local_root(home), "bin"))
    return {
        os.path.basename(rel) for rel in rels if os.path.dirname(os.path.normpath(os.path.join(root, rel))) == bin_dir
    }


def _registry_archive_name(registry, pkg_name, fallback):
    """Basename of a package's 'archive' registry field, or `fallback`.

    Keeps the dedicated runtime installers reading the same archive path the
    registry documents (and `doctor` verifies) instead of a second hardcoded
    copy that can drift.
    """
    entry = (registry or {}).get(pkg_name) or {}
    name = os.path.basename(entry.get("archive", ""))
    return name or fallback


def install_vim_runtime(repo_dir, home, selected_tools=None, registry=None):
    if selected_tools is not None and "vim" not in selected_tools and "gvim" not in selected_tools:
        skipped("Vim runtime (vim/gvim not selected)", "")
        record_result("Vim runtime", "SKIP", "vim/gvim not in selected tools")
        return
    archive_name = _registry_archive_name(registry, "vim", "vim92.tar.xz")
    sources = None
    platform_dir = select_prebuilt_platform_dir(os.path.join(repo_dir, PAYLOAD_DIR))
    if platform_dir:
        archive_logical = os.path.join(platform_dir, "runtime", archive_name)
        sources = _archive.sources(archive_logical)
    if sources is None:
        skipped(
            f"Vim runtime (no {archive_name} in payload/<platform>/runtime/)",
            "vim will NOT have the vendored runtime at ~/.local/share/vim/vim92",
        )
        record_result("Vim runtime", "SKIP", "no bundled runtime archive")
        return

    vim_share_dir = os.path.join(_local_root(home), "share", "vim")
    runtime_dir = os.path.join(vim_share_dir, "runtime")
    vim92_dir = os.path.join(vim_share_dir, "vim92")
    _verify_source_files(sources)
    stamps = _InstallStamps(_local_root(home))
    key = _stamp_key("vim-runtime", [_sha256_file(p) for p in sources], os.path.realpath(vim92_dir))
    if stamps.step_current("runtime", "vim", key, vim92_dir):
        _vprint("  unchanged: Vim runtime")
        return
    stamps.forget_step("runtime", "vim")
    archive = _archive.resolve(archive_logical)
    # Stage beside the live tree and swap only after the sentinel proves
    # out in staging: deleting vim92 first (the old flow) left NO vim
    # runtime behind when the extract failed halfway.
    ensure_dir(vim_share_dir, "Vim runtime")
    remove_if_exists(runtime_dir)  # stale staging name from the pre-staging flow
    stage_dir = tempfile.mkdtemp(dir=vim_share_dir, prefix=".vim-stage.")
    swapped = False
    try:
        pv_extract_tar(archive, stage_dir)
        staged_runtime = os.path.join(stage_dir, "runtime")
        if os.path.isfile(os.path.join(staged_runtime, "filetype.vim")):
            remove_if_exists(vim92_dir)
            os.rename(staged_runtime, vim92_dir)
            swapped = True
    finally:
        _archive.release(archive)  # a rejoined chunked archive is not kept until exit
        remove_path(stage_dir)

    sentinel = os.path.join(vim92_dir, "filetype.vim")
    # The sentinel must prove THIS archive, in staging -- checking only the
    # final path would pass on the surviving old tree after a bad swap.
    if swapped and os.path.isfile(sentinel):
        placed = [os.path.relpath(os.path.join(r, f), vim92_dir) for r, _d, files in os.walk(vim92_dir) for f in files]
        stamps.record_step("runtime", "vim", key, vim92_dir, placed)
        print(f"  Installed: {archive} -> {vim92_dir}/")
    else:
        warn(f"Vim runtime archive did not install {sentinel} as expected")
        record_result("Vim runtime", "FAIL", f"sentinel not found at {sentinel}")


def install_mate_terminal_runtime(repo_dir, home, selected_tools, registry=None):
    """Install the mate-terminal shanghai bundle.

    Bundle (from `payload/<platform>/runtime/mate-terminal.tar.xz`) contains:
      bin/mate-terminal            POSIX-sh launcher (sets XDG_DATA_DIRS +
                                    GSETTINGS_BACKEND=keyfile, then execs the ELF)
      bin/mate-terminal.bin        the actual ELF, RPATH=$ORIGIN/../lib64
      share/glib-2.0/schemas/      mate-terminal + org.mate.interface schema XML

    After extraction we run `glib-compile-schemas` against the bundled schema
    dir so GSettings can find the compiled file at runtime. The keyfile
    backend means mate-terminal does not need dconf-service or a session bus
    to launch -- preferences persist to `~/.config/glib-2.0/settings/keyfile`.

    The two non-gui_libs NEEDED libs (libvte-2.91.so.0, libdconf.so.1) ship
    separately as `lib64/*.xz` payloads listed in the package entry.
    """
    if selected_tools is not None and "mate-terminal" not in selected_tools:
        skipped("mate-terminal runtime (mate-terminal not selected)", "")
        record_result("mate-terminal runtime", "SKIP", "mate-terminal not in selected tools")
        return
    archive_name = _registry_archive_name(registry, "mate-terminal", "mate-terminal.tar.xz")
    archive = None
    platform_dir = select_prebuilt_platform_dir(os.path.join(repo_dir, PAYLOAD_DIR))
    if platform_dir:
        archive = _archive.resolve(os.path.join(platform_dir, "runtime", archive_name))
    if archive is None:
        skipped(
            f"mate-terminal runtime (no {archive_name} in payload/<platform>/runtime/)",
            "mate-terminal will NOT be installed",
        )
        record_result("mate-terminal runtime", "SKIP", "no bundled runtime archive")
        return

    local_dir = _local_root(home)
    try:
        ensure_dir(local_dir, "mate-terminal runtime")

        # No pre-removal: extraction replaces every bundle file by inode swap,
        # so a failed extract leaves the previous install in place.
        placed = pv_extract_tar(archive, local_dir)
    finally:
        _archive.release(archive)  # a rejoined chunked archive is not kept until exit
    bins = _prefix_bin_names(home, local_dir, placed)  # mate-terminal.bin, for the ldd check

    # Ensure launcher is executable.
    mt_launcher = os.path.join(local_dir, "bin", "mate-terminal")
    if os.path.isfile(mt_launcher):
        os.chmod(mt_launcher, 0o755)

    # Compile gsettings schemas. glib-compile-schemas ships with glib2 on every
    # supported base system; without the compiled file mate-terminal aborts on
    # startup with "Settings schema 'org.mate.terminal.window' is not installed"
    # or "Settings schema 'org.mate.interface' is not installed".
    schema_dir = os.path.join(local_dir, "share", "glib-2.0", "schemas")
    glib_compile = _find_tool("/usr/bin/glib-compile-schemas")
    schemas_ok = False
    if glib_compile and os.path.isdir(schema_dir):
        try:
            run([glib_compile, schema_dir])
            schemas_ok = os.path.isfile(os.path.join(schema_dir, "gschemas.compiled"))
        except subprocess.CalledProcessError as exc:
            warn(f"glib-compile-schemas failed for {schema_dir}: {exc}")
    if not schemas_ok:
        # Without gschemas.compiled the binary aborts on startup, so a missing
        # or failed compile is an install failure, not a cosmetic warning.
        detail = (
            f"gschemas.compiled missing in {schema_dir}"
            if glib_compile
            else "glib-compile-schemas not found on this system"
        )
        warn(f"mate-terminal will not start: {detail}")
        record_result("mate-terminal runtime", "FAIL", detail)
        return bins

    sentinel = os.path.join(local_dir, "bin", "mate-terminal.bin")
    if os.path.isfile(sentinel):
        record_result("mate-terminal runtime", "OK", f"mate-terminal 1.26.1 -> {local_dir}/")
        print(f"  Installed: {archive} -> {local_dir}/")
    else:
        warn(f"mate-terminal runtime archive did not install {local_dir}/bin/mate-terminal.bin as expected")
        record_result("mate-terminal runtime", "FAIL", "archive extracted but mate-terminal.bin not found")
    return bins


def install_nvim_qt_runtime(repo_dir, home, selected_tools, registry=None):
    if selected_tools is not None and "nvim-qt" not in selected_tools:
        skipped("nvim-qt runtime (nvim-qt not selected)", "")
        record_result("nvim-qt runtime", "SKIP", "nvim-qt not in selected tools")
        return
    archive_name = _registry_archive_name(registry, "nvim-qt", "nvim-qt-runtime.tar.xz")
    archive = None
    platform_dir = select_prebuilt_platform_dir(os.path.join(repo_dir, PAYLOAD_DIR))
    if platform_dir:
        archive = _archive.resolve(os.path.join(platform_dir, "runtime", archive_name))
    if archive is None:
        skipped(
            f"nvim-qt runtime (no {archive_name} in payload/<platform>/runtime/)",
            "nvim-qt :Gui* commands (GuiFont, GuiTabline, etc.) will NOT be available",
        )
        record_result("nvim-qt runtime", "SKIP", "no bundled runtime archive")
        return

    # Extract archive to ~/.local/share/nvim-qt/ (keeps runtime/ available for
    # NVIM_QT_RUNTIME_PATH), then also copy the shim plugin directly into
    # ~/.local/share/nvim/site/plugin/ -- that dir is on nvim's default runtimepath
    # unconditionally, which is more reliable than the NVIM_QT_RUNTIME_PATH env var.
    nvim_qt_share = os.path.join(_local_root(home), "share", "nvim-qt")
    runtime_dir = os.path.join(nvim_qt_share, "runtime")
    try:
        ensure_dir(nvim_qt_share, "nvim-qt runtime")
        remove_if_exists(runtime_dir)

        pv_extract_tar(archive, nvim_qt_share)
    finally:
        _archive.release(archive)  # a rejoined chunked archive is not kept until exit

    shim_src = os.path.join(runtime_dir, "plugin", "nvim_gui_shim.vim")
    if not os.path.isfile(shim_src):
        warn(f"nvim-qt runtime archive did not install {shim_src} as expected")
        record_result("nvim-qt runtime", "FAIL", "archive extracted but nvim_gui_shim.vim not found")
        return

    # Install shim into nvim site/plugin so it loads unconditionally in all nvim sessions.
    site_plugin_dir = os.path.join(_local_root(home), "share", "nvim", "site", "plugin")
    ensure_dir(site_plugin_dir, "nvim-qt runtime (site plugin)")
    shim_dest = os.path.join(site_plugin_dir, "nvim_gui_shim.vim")
    _copy_atomic(shim_src, shim_dest, 0o644)
    record_result("nvim-qt runtime", "OK", f"shim -> {shim_dest}")
    print(f"  Installed: {shim_src} -> {shim_dest}")


def _prune_stale_parsers(parser_dest, wanted):
    """Remove installed parsers whose language the payload no longer ships."""
    pruned = 0
    if not os.path.isdir(parser_dest):
        return 0
    for name in sorted(os.listdir(parser_dest)):
        path = os.path.join(parser_dest, name)
        if name.endswith(".so") and name not in wanted and not os.path.isdir(path):
            remove_path(path)
            pruned += 1
    return pruned


def install_treesitter_parsers(repo_dir, home, selected_tools=None):
    if selected_tools is not None and "treesitter-parsers" not in selected_tools:
        skipped("Tree-sitter parsers (treesitter-parsers not selected)", "")
        record_result("Tree-sitter parsers", "SKIP", "treesitter-parsers not in selected packages")
        return
    platform = treesitter_platform_id()
    src_dir = os.path.join(repo_dir, PAYLOAD_DIR, "treesitter", "prebuilt", platform)
    dest_dir = os.path.join(_local_root(home), "share", "nvim", "tree-sitter-parsers")

    if not os.path.isdir(os.path.join(src_dir, "parser")):
        skipped(
            f"Tree-sitter parsers (no prebuilt parsers for {platform})",
            "Neovim Tree-sitter highlighting will NOT work offline",
        )
        record_result("Tree-sitter parsers", "SKIP", f"no prebuilt parsers for {platform}")
        return

    # Parsers are native code nvim dlopens: hash the whole platform tree before
    # copying any of it.
    _verify_tree(src_dir)
    for subdir in ("queries", "build-info", "parser-info", "registry"):
        src = os.path.join(src_dir, subdir)
        if os.path.isdir(src):
            dest = os.path.join(dest_dir, subdir)
            ensure_dir(dest, "Tree-sitter parsers")
            # Loadout-owned trees: delete=True so queries for languages the
            # payload dropped do not accumulate and shadow current ones.
            sync_dir(src, dest, delete=True)

    parser_src = os.path.join(src_dir, "parser")
    parser_dest = os.path.join(dest_dir, "parser")
    ensure_dir(parser_dest, "Tree-sitter parsers")
    parser_files = [
        n
        for n in sorted(os.listdir(parser_src))
        if os.path.isfile(os.path.join(parser_src, n)) and (n.endswith(".so.xz") or n.endswith(".so"))
    ]
    _p = _ItemProgress(
        "Tree-sitter parsers",
        (n.replace(".so.xz", "").replace(".so", "") for n in parser_files),
    )
    stamps = _InstallStamps(_local_root(home))
    unchanged = 0
    for name in parser_files:
        src = os.path.join(parser_src, name)
        _p.step(name.replace(".so.xz", "").replace(".so", ""))
        dest = os.path.join(parser_dest, name.removesuffix(".xz") if name.endswith(".so.xz") else name)
        digest = _sha256_file(src)  # hashed once by _verify_tree above
        if stamps.file_current(dest, digest):
            unchanged += 1
        elif name.endswith(".so.xz"):
            require_writable_parent(dest, "Tree-sitter parsers")
            # Inode swap: a running nvim keeps its mmap of the old parser.
            try:
                write_archive_atomic(src, dest, 0o644)
            except (lzma.LZMAError, EOFError) as exc:
                # Corrupt parser .xz: one FAIL row, keep installing the rest.
                detail = f"{name.removesuffix('.xz')}: corrupt archive ({type(exc).__name__})"
                warn(f"{detail}: {exc}")
                record_result("Tree-sitter parsers", "FAIL", detail)
                _p.advance()
                continue
            stamps.record_file(dest, digest)
            _vprint(f"  xz: {src} -> {dest}")
        else:
            require_writable_parent(dest, "Tree-sitter parsers")
            _copy_atomic(src, dest, 0o644)
            stamps.record_file(dest, digest)
            _vprint(f"  cp: {src} -> {dest}")
        _p.advance()
    _p.stop()
    # Prune parsers for languages the payload no longer ships: without this
    # they accumulate forever and can shadow updated ones.
    wanted = {n.removesuffix(".xz") if n.endswith(".so.xz") else n for n in parser_files}
    pruned = _prune_stale_parsers(parser_dest, wanted)
    stamps.save()
    note = f" ({unchanged} already current)" if unchanged else ""
    if pruned:
        note += f" ({pruned} stale pruned)"
    print(f"  Installed {len(parser_files)} parsers -> {parser_dest}/{note}")


def install_nvim_treesitter_vendor(repo_dir, home, selected_tools=None):
    if selected_tools is not None and "treesitter-parsers" not in selected_tools:
        skipped("vendored nvim-treesitter (treesitter-parsers not selected)", "")
        record_result("nvim-treesitter vendor", "SKIP", "treesitter-parsers not in selected packages")
        return
    src_root = os.path.join(repo_dir, PAYLOAD_DIR, "treesitter", "vendor")
    dest_root = os.path.join(_local_root(home), "share", "nvim", "loadout", "vendor")
    if not (
        os.path.isdir(os.path.join(src_root, "nvim-treesitter"))
        and os.path.isdir(os.path.join(src_root, "treesitter-parser-registry"))
    ):
        skipped(
            "vendored nvim-treesitter (missing from payload/treesitter/vendor/)",
            "Neovim Tree-sitter plugin will NOT be available offline",
        )
        record_result("nvim-treesitter vendor", "SKIP", "missing payload/treesitter/vendor/")
        return

    _verify_tree(os.path.join(src_root, "nvim-treesitter"))
    _verify_tree(os.path.join(src_root, "treesitter-parser-registry"))
    ensure_dir(dest_root, "nvim-treesitter vendor")
    sync_dir(
        os.path.join(src_root, "nvim-treesitter"),
        os.path.join(dest_root, "nvim-treesitter"),
        delete=True,
        excludes=(".git",),
    )
    sync_dir(
        os.path.join(src_root, "treesitter-parser-registry"),
        os.path.join(dest_root, "treesitter-parser-registry"),
        delete=True,
        excludes=(".git",),
    )
    print(f"  Installed: {src_root}/ -> {dest_root}/")


def _resolve_nvim_stash(home):
    """Locate the offline plugin stash: the install root first, then this home, then
    the shared prefix. The stash is shared state, so with the two-root model it
    lives under install_root even though lazy/ is per-user."""
    rel = os.path.join("share", "nvim", "loadout", "vendor", "plugin-stash")
    roots = []
    if _INSTALL_PATHS is not None:
        roots.append(_local_root(_INSTALL_PATHS.install_root))
    roots.append(_local_root(home))
    prefix = os.environ.get("LOADOUT_CFG_SHARED_PREFIX", "").strip()
    if not prefix and _INSTALL_PATHS is not None:
        prefix = _INSTALL_PATHS.shared_prefix
    if prefix:
        roots.append(os.path.expanduser(prefix))
    for root in roots:
        candidate = os.path.join(root, rel)
        if os.path.isdir(candidate):
            return candidate
    return ""


def _resolve_loadout_nvim_bin(home):
    """Locate the loadout nvim binary in this install root, then a shared prefix.

    Do not fall back to an arbitrary system `nvim`: the headless Lazy pass must validate
    the exact loadout runtime/config pairing the user just installed.
    """
    roots = []
    if _INSTALL_PATHS is not None:
        roots.append(_local_root(_INSTALL_PATHS.install_root))
    roots.append(_local_root(home))
    prefix = os.environ.get("LOADOUT_CFG_SHARED_PREFIX", "").strip()
    if not prefix and _INSTALL_PATHS is not None:
        prefix = _INSTALL_PATHS.shared_prefix
    if prefix:
        roots.append(os.path.expanduser(prefix))
    for root in roots:
        candidate = os.path.join(root, "bin", "nvim")
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return ""


def _nvim_config_present(home):
    return os.path.isfile(os.path.join(home, ".config", "nvim", "init.lua"))


def _nvim_phase_relevant(selected_tools):
    if selected_tools is None:
        return True
    return bool({"nvim", "env-nvim", "nvim-plugin-stash", "git-nvim"} & set(selected_tools))


def _nvim_headless_env(home):
    env = os.environ.copy()
    local_prefix = _local_root(home)
    env["HOME"] = home
    env["XDG_CONFIG_HOME"] = os.path.join(home, ".config")
    env["XDG_DATA_HOME"] = os.path.join(local_prefix, "share")
    env["XDG_STATE_HOME"] = os.path.join(local_prefix, "state")
    env["XDG_CACHE_HOME"] = os.path.join(home, ".cache")
    if not env.get("LOADOUT_CFG_SHARED_PREFIX", "").strip():
        # nvim's helper discovers the private git-nvim binary and the shared stash
        # through LOADOUT_CFG_SHARED_PREFIX. Supply the resolved shared prefix so
        # headless sync works on stock hosts with no system git, without changing
        # the user's shell environment.
        env["LOADOUT_CFG_SHARED_PREFIX"] = _INSTALL_PATHS.shared_prefix if _INSTALL_PATHS is not None else local_prefix
    env["GIT_TERMINAL_PROMPT"] = "0"
    env.setdefault("GIT_ASKPASS", "/bin/true")
    return env


def _process_output_tail(proc, lines=20):
    chunks = []
    for stream in (proc.stdout, proc.stderr):
        if not stream:
            continue
        if isinstance(stream, bytes):
            chunks.append(stream.decode("utf-8", "replace"))
        else:
            chunks.append(str(stream))
    text = "\n".join(chunk.strip() for chunk in chunks if chunk.strip())
    if not text:
        return ""
    return "\n".join(text.splitlines()[-lines:])


def _resolve_git(home):
    """Find a git to clone the stash with -- WITHOUT ever putting one on the user's PATH.

    Order: the system git, then the loadout's private git (the optional `git-nvim`
    package, installed under lib/loadout-git/bin/git and deliberately NOT linked into
    bin/). A loadout `git` on PATH would shadow the corp git and silently break its
    subcommands, credential helpers and git-lfs -- the same failure the openssh package
    documents (it ships `ssh10` so /usr/bin/ssh keeps winning). nvim is the only
    consumer of the private git.
    """
    # _find_tool takes absolute candidates on purpose (it must never resolve a binary
    # this installer is in the middle of writing). git is not a loadout-owned bin, so a
    # PATH lookup is safe as a fallback.
    system = _find_tool("/usr/bin/git", "/bin/git", "/usr/local/bin/git") or shutil.which("git")
    if system:
        return system
    prefix = os.environ.get("LOADOUT_CFG_SHARED_PREFIX", "").strip()
    if not prefix and _INSTALL_PATHS is not None:
        prefix = _INSTALL_PATHS.shared_prefix
    roots = []
    if _INSTALL_PATHS is not None:
        roots.append(_local_root(_INSTALL_PATHS.install_root))
    roots.append(_local_root(home))
    if prefix:
        roots.append(os.path.expanduser(prefix))
    for root in roots:
        candidate = os.path.join(root, "lib", "loadout-git", "bin", "git")
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return ""


def install_nvim_plugin_stash(repo_dir, home, selected_tools=None):
    """Install the offline git stash -- bare mirrors of every bundled nvim plugin.

    Lands at <root>/share/nvim/loadout/vendor/plugin-stash, laid out by upstream slug:

        <stash>/folke/snacks.nvim.git
        <stash>/Saghen/blink.cmp.git

    nvim points lazy.nvim's `git.url_format` at this directory, so lazy CLONES each
    plugin from the local mirror into the user's lazy/ and `:Lazy update` fetches from
    it -- offline, no github. The plugins previously shipped as plain directories with
    no .git (the pre-commit hook strips embedded .git dirs), so :Lazy update/sync were
    silent no-ops and lazy-lock.json's pins were decorative.

    This is the SHARED half of the two-tier design (`kind: data`, so it rides with
    @shared): the stash is read-only and installed once per tree; the per-user clones
    that come out of it live in each user's writable lazy/.
    """
    if selected_tools is not None and "nvim-plugin-stash" not in selected_tools:
        skipped("nvim plugin stash (nvim-plugin-stash not selected)", "")
        record_result("nvim plugin stash", "SKIP", "nvim-plugin-stash not in selected packages")
        return
    stash_logical = os.path.join(repo_dir, "envs", "nvim", "vendor", "plugins", "nvim-plugin-stash.tar.bz2")
    sources = _archive.sources(stash_logical)
    if sources is None:
        # Loud, not console-silent: a split @shared-only install used to skip
        # the stash invisibly, and the per-user stage then had no offline
        # plugin source -- exactly the silent-empty-editor case the bundle
        # phase warns about.
        warn(
            "nvim plugin stash archive not found in this checkout (release asset, not git payload) "
            "-- offline Neovim plugins will NOT be available; run ./tools/fetch-stash to fetch and verify it"
        )
        skipped("nvim plugin stash (no stash archive in envs/nvim/vendor/plugins/)", "")
        record_result("nvim plugin stash", "SKIP", "no stash archive")
        return

    dest = os.path.join(_local_root(home), "share", "nvim", "loadout", "vendor", "plugin-stash")
    _verify_source_files(sources)
    stamps = _InstallStamps(_local_root(home))
    key = _stamp_key("nvim-plugin-stash", [_sha256_file(p) for p in sources], os.path.realpath(dest))
    if stamps.step_current("data", "nvim-plugin-stash", key, dest):
        mirrors = sum(len([d for d in dirs if d.endswith(".git")]) for _r, dirs, _f in os.walk(dest))
        record_result("nvim plugin stash", "OK", f"unchanged ({mirrors} bare mirrors in {dest})")
        _vprint("  unchanged: nvim plugin stash")
        return
    stamps.forget_step("data", "nvim-plugin-stash")
    archive = _archive.resolve(stash_logical)
    require_writable_parent(dest, "nvim plugin stash")
    ensure_dir(os.path.dirname(dest), "nvim plugin stash")
    staging = dest + ".new"
    remove_if_exists(staging)
    try:
        ensure_dir(staging, "nvim plugin stash")
        with tarfile.open(archive, "r:bz2") as tf:
            safe_extract_tar(tf, staging)
        remove_if_exists(dest)
        os.rename(staging, dest)
    finally:
        _archive.release(archive)
        remove_if_exists(staging)

    placed = [os.path.relpath(os.path.join(r, f), dest) for r, _dirs, files in os.walk(dest) for f in files]
    stamps.record_step("data", "nvim-plugin-stash", key, dest, placed)
    mirrors = sum(len([d for d in dirs if d.endswith(".git")]) for _r, dirs, _f in os.walk(dest))
    record_result("nvim plugin stash", "OK", f"{mirrors} bare mirrors -> {dest}")
    print(f"  Installed nvim plugin stash: {mirrors} bare git mirrors -> {dest}/")


def install_nvim_plugin_bundle(repo_dir, home, selected_tools=None):
    """Clone the bundled nvim plugins from the offline stash into the USER's lazy/.

    lazy/ is per-user state: nvim resolves it from stdpath("data") -- always $HOME --
    and `:Lazy update` writes to it. So this phase is gated on actual prerequisites:
    relevant nvim package selection, env-nvim config in this HOME, and an installed
    stash in either this tree or LOADOUT_CFG_SHARED_PREFIX. A split @shared install
    can therefore unpack the shared stash without seeding shared lazy/ state, while
    the later per-user env-nvim install seeds the writable HOME lazy/ tree.

    Each plugin is a real `git clone` from the stash's bare mirror, checked out at its
    lazy-lock.json pin. That is what makes `:Lazy update` / `:Lazy restore` work with no
    network: origin points at the stash, not github. Refreshing the stash on a connected
    build box is how an air-gapped fleet gets new plugin versions.

    Requires git. The loadout does not put a git on the user's PATH (a loadout git would
    shadow the corp git and break its subcommands/credential helpers -- the same reason
    the openssh package ships `ssh10` and never a bare `ssh`). We use, in order: the
    system git, then the optional private git-nvim package. With neither, the plugin
    phase is skipped with an explicit warning -- nvim core still starts.

    Plugins already present in lazy/ are left alone, so re-running the installer never
    clobbers one the user updated via `:Lazy update`.
    """
    if not _nvim_phase_relevant(selected_tools):
        skipped("nvim plugin bundle (nvim/env-nvim not selected)", "")
        record_result("nvim plugin bundle", "SKIP", "nvim/env-nvim not in selected packages")
        return
    if not _nvim_config_present(home):
        skipped("nvim plugin bundle (env-nvim config not installed)", "")
        record_result("nvim plugin bundle", "SKIP", "no ~/.config/nvim/init.lua")
        return

    stash = _resolve_nvim_stash(home)
    if not stash:
        # Two DIFFERENT causes land here, and they need different fixes. Telling a
        # user to run ./tools/fetch-stash when they already have the archive sends
        # them round the same loop again -- observed exactly that way: fetch-stash
        # reported success, the very next install repeated "no plugin stash found",
        # and nothing in the message hinted that the missing piece was a package
        # SELECTION rather than the file.
        #
        # _resolve_nvim_stash looks only at the INSTALLED tree. Getting the archive
        # into the repo is step one; extracting it is install_nvim_plugin_stash,
        # which is gated on the `nvim-plugin-stash` package. That package is
        # `kind: data` and belongs to no group, so `@shared` reaches it only through
        # the synthetic "every non-group, non-optional, non-env package" rule --
        # and `@envs` / `@envs-all`, being env-only by definition, never do.
        archive_rel = os.path.join("envs", "nvim", "vendor", "plugins", "nvim-plugin-stash.tar.bz2")
        have_archive = os.path.isfile(os.path.join(repo_dir, archive_rel))
        if have_archive:
            warn(
                "nvim plugins: the plugin stash is in the repo but was NOT INSTALLED, so\n"
                "  NO PLUGINS were installed. This selection did not include the package\n"
                "  that unpacks it -- `nvim-plugin-stash` is a data package, and env-only\n"
                "  groups (@envs, @envs-all) never contain it.\n"
                "  Name it explicitly:\n"
                "    ./loadout install nvim-plugin-stash\n"
                "  or use a selection that already includes it:\n"
                "    ./loadout install @shared-all               # shared/read-only tree\n"
                "  Do NOT re-run ./tools/fetch-stash -- the archive is already here."
            )
            record_result(
                "nvim plugins",
                "SKIP",
                "stash archive present but nvim-plugin-stash was not selected",
            )
            return
        warn(
            "nvim plugins: no plugin stash found, so NO PLUGINS were installed.\n"
            "  The stash (bare git mirrors, ~328 MB) ships as a release ASSET, not in the repo.\n"
            "  Get it with:\n"
            "    ./tools/fetch-stash                      # online: from the latest release\n"
            "    ./tools/fetch-stash --from-file <file> --sums <sha256sums.txt>\n"
            "                                       # air-gapped: a copy you brought in\n"
            "  Then install the package that unpacks it -- fetching alone is not enough:\n"
            "    ./loadout install nvim-plugin-stash\n"
            "  nvim itself works fine in the meantime."
        )
        record_result("nvim plugins", "SKIP", "no plugin stash (fetch it: ./tools/fetch-stash)")
        return

    git_bin = _resolve_git(home)
    if not git_bin:
        # Not an install FAILURE: git is an optional capability here, and git-nvim is
        # deliberately optional (@shared-all only) so a loadout git never shadows the
        # corp one. nvim core works fine; only the plugin clones need git. Say so
        # loudly and name the fix, but do not mark the install failed.
        warn(
            "nvim plugins: no git found, so the plugins were NOT installed.\n"
            "  nvim itself works; plugins are cloned from the offline stash and that needs git.\n"
            "  Fix: install the 'git-nvim' package (it ships in @shared-all, and is private to\n"
            "  nvim -- it never goes on your PATH), or make a system git available, then re-run."
        )
        record_result("nvim plugins", "SKIP", "no git available to clone from the stash")
        return

    lock = {}
    lockfile = os.path.join(repo_dir, "envs", "nvim", "lazy-lock.json")
    if os.path.isfile(lockfile):
        try:
            with open(lockfile) as f:
                lock = json.load(f)
        except (OSError, json.JSONDecodeError) as exc:
            record_result("nvim plugins", "FAIL", f"cannot read lazy-lock.json: {exc}")
            return
    if not lock:
        # No pins: the two-tier seeding below would fall back to cloning the
        # whole stash catalog for every user. A missing/empty lockfile is a
        # broken tree (it ships committed in envs/nvim/), not a user choice.
        record_result(
            "nvim plugins",
            "FAIL",
            "lazy-lock.json missing or empty -- plugin pins are decorative; expected a committed envs/nvim/lazy-lock.json",
        )
        return

    nvim_share = os.path.join(_local_root(home), "share", "nvim")
    lazy_dir = os.path.join(nvim_share, "lazy")
    ensure_dir(lazy_dir, "nvim plugins")

    mirrors = {}
    for root, dirs, _files in os.walk(stash):
        for d in list(dirs):
            if d.endswith(".git"):
                mirrors[d[: -len(".git")]] = os.path.join(root, d)
                dirs.remove(d)

    # Seed ONLY the active set -- the plugins pinned in lazy-lock.json. The stash also
    # carries the ~55 catalog plugins (envs/nvim/lua/global/plugins/catalog.lua), which
    # are opt-in and must NOT be installed for everyone: when a user enables one in their
    # layer, lazy clones it from the stash itself (init.lua points git.url_format there).
    # That is the two-tier promise -- the library is shared, and a copy lands in $HOME
    # only for what the user actually runs.
    active = {n: mirrors[n] for n in lock if n in mirrors}

    cloned, kept, failed = [], [], []
    for name, mirror in sorted(active.items()):
        dst = os.path.join(lazy_dir, name)
        if os.path.exists(dst):
            kept.append(name)
            continue
        # --shared would point the clone's objects at the stash: fast, but it breaks the
        # moment the shared tree is unmounted. A plain local clone hardlinks where it can
        # and stays self-contained.
        res = subprocess.run(
            [git_bin, "clone", "--quiet", "--origin", "origin", mirror, dst],
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            # A failed clone can leave a partial dir; the next install would
            # count it as "kept" and report OK forever, unpinned.
            shutil.rmtree(dst, ignore_errors=True)
            failed.append(f"{name}: {res.stderr.strip().splitlines()[-1] if res.stderr.strip() else 'clone failed'}")
            continue
        pin = (lock.get(name) or {}).get("commit")
        if pin:
            co = subprocess.run(
                [git_bin, "-C", dst, "checkout", "--quiet", "--detach", pin],
                capture_output=True,
                text=True,
            )
            if co.returncode != 0:
                shutil.rmtree(dst, ignore_errors=True)
                failed.append(f"{name}: pinned commit {pin[:10]} not in the stash mirror")
                continue
        cloned.append(name)

    if failed:
        for f in failed:
            warn(f"nvim plugins: {f}")
        record_result("nvim plugins", "FAIL", f"{len(failed)} of {len(active)} failed to clone")
        return

    detail = f"cloned {len(cloned)} active from the stash ({len(mirrors) - len(active)} catalog plugins left in the stash, opt-in)"
    if kept:
        detail += f"; {len(kept)} already present, kept"
    record_result("nvim plugins", "OK", detail)
    print(f"  Cloned {len(cloned)} plugin(s) from the offline stash -> {lazy_dir}/ ({len(kept)} kept)")


# Upper bound on a headless `Lazy! sync` / `Lazy! restore`. A partial clone
# from a shallow local mirror hangs forever (the documented hang class); the
# installer must report that as a FAIL row, not hang with it.
_NVIM_HEADLESS_TIMEOUT = 600


def _run_nvim_headless(cmd, env, thing, label):
    """run() a headless nvim under _NVIM_HEADLESS_TIMEOUT. Returns the
    CompletedProcess, or None after recording a timed-out FAIL row."""
    try:
        return run(
            cmd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            timeout=_NVIM_HEADLESS_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        detail = f"timed out after {_NVIM_HEADLESS_TIMEOUT}s"
        warn(f"{label} {detail}; the nvim process was killed. Run it by hand to see where it stops.")
        record_result(thing, "FAIL", detail)
        return None


def install_nvim_lazy_update(repo_dir, home, selected_tools=None):
    """Run headless nvim so Lazy is settled before the user's first interactive launch.

    Normal path is offline: env-nvim points lazy.nvim at the installed plugin stash,
    and the user's lazy/ clones have stash origins. A split deployment therefore works:
    nvim can live in LOADOUT_CFG_SHARED_PREFIX while env-nvim and lazy/ live in $HOME.

    Network restore remains opt-in. Default install must not fetch unreviewed plugin
    code from GitHub just because the machine is online.
    """
    if not _nvim_phase_relevant(selected_tools):
        skipped("Neovim Lazy sync (nvim/env-nvim not selected)", "")
        record_result("Neovim Lazy sync", "SKIP", "nvim/env-nvim not in selected packages")
        return
    if not _nvim_config_present(home):
        skipped("Neovim Lazy sync (env-nvim config not installed)", "")
        record_result("Neovim Lazy sync", "SKIP", "no ~/.config/nvim/init.lua")
        return
    nvim_bin = _resolve_loadout_nvim_bin(home)
    if not nvim_bin:
        skipped("Neovim Lazy sync (nvim binary not found)", "install nvim first")
        record_result("Neovim Lazy sync", "SKIP", "nvim binary not found")
        return
    _env = _nvim_headless_env(home)
    stash = _resolve_nvim_stash(home)
    if stash:
        print("  Running nvim --headless '+Lazy! sync' (offline plugin stash) ...")
        res = _run_nvim_headless(
            [nvim_bin, "--headless", "-n", "+Lazy! sync", "+qa"], _env, "Neovim Lazy sync", "Neovim Lazy sync"
        )
        if res is None:
            return
        if res.returncode == 0:
            record_result("Neovim Lazy sync", "OK", "headless Lazy sync completed from offline stash")
        else:
            tail = _process_output_tail(res)
            detail = f"Neovim Lazy sync exited rc={res.returncode}; first nvim launch may still show plugin errors"
            warn(detail + (f"\n{tail}" if tail else ""))
            record_result("Neovim Lazy sync", "FAIL", f"Lazy sync rc={res.returncode}")
        return

    # Security default: do NOT pull plugin code from GitHub at install time. The
    # vetted plugin stash is authoritative for offline/squeaky installs; fetching over
    # the network bypasses repo-side review and release-asset verification. Opt in
    # with --allow-online-plugin-sync, which restores the committed lazy-lock.json pins.
    if not _ALLOW_ONLINE_PLUGIN_SYNC:
        skipped(
            "Neovim Lazy sync (no offline plugin stash installed)",
            "install nvim-plugin-stash for a quiet offline first run; network restore needs --allow-online-plugin-sync",
        )
        record_result("Neovim Lazy sync", "SKIP", "no plugin stash; online restore disabled")
        return
    if not _is_online():
        skipped("Neovim Lazy restore (offline)", "run :Lazy restore manually when online")
        record_result("Neovim Lazy restore", "SKIP", "offline")
        return
    lockfile = os.path.join(home, ".config", "nvim", "lazy-lock.json")
    if not os.path.isfile(lockfile):
        skipped("Neovim Lazy restore (no lazy-lock.json)", "commit envs/nvim/lazy-lock.json to enable pinned restore")
        record_result("Neovim Lazy restore", "SKIP", "no committed lazy-lock.json")
        return
    print("  Running nvim --headless '+Lazy! restore' (network opt-in, pinned to lazy-lock.json) ...")
    res = _run_nvim_headless(
        [nvim_bin, "--headless", "-n", "+Lazy! restore", "+qa"], _env, "Neovim Lazy restore", "Neovim Lazy restore"
    )
    if res is None:
        return
    if res.returncode == 0:
        record_result("Neovim Lazy restore", "OK", "plugins restored to lazy-lock.json pins")
    else:
        tail = _process_output_tail(res)
        detail = f"Neovim Lazy restore exited rc={res.returncode}; run :Lazy restore manually"
        warn(detail + (f"\n{tail}" if tail else ""))
        record_result("Neovim Lazy restore", "FAIL", f"Lazy restore rc={res.returncode}")


def _extract_snapshot(tf, dest_dir):
    """Extract a snapshot archive, keeping its symlinks exactly as stored.

    A backed-up link may point anywhere (a stow ~/.vimrc), which both the
    "data" filter and _validate_tar_members refuse. Symlinks are therefore
    created here, AFTER every other member went through the data filter, and no
    member (nor hardlink target) may pass through one: nothing is ever written
    or read through a link the archive supplied.
    """

    def clean(name):
        if os.path.isabs(name) or ".." in name.split("/"):
            raise RuntimeError(f"unsafe tar member path: {name}")
        return os.path.normpath(name)

    members = tf.getmembers()
    links = {clean(m.name): m for m in members if m.issym()}
    if len(links) != sum(m.issym() for m in members):
        raise RuntimeError("unsafe snapshot: duplicate symlink member")
    others = [m for m in members if not m.issym()]
    for member in members:
        paths = [clean(member.name)]
        if member.islnk():
            paths.append(clean(member.linkname))
        for index, path in enumerate(paths):
            parts = path.split("/")
            through = any("/".join(parts[:i]) in links for i in range(1, len(parts)))
            # Only a symlink member itself may be named by a link path.
            if through or (path in links and (index or not member.issym())):
                raise RuntimeError(f"unsafe tar member path through a symlink: {member.name}")
    tf.extractall(dest_dir, members=others, filter="data")
    for name, member in links.items():
        path = os.path.join(dest_dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        os.symlink(member.linkname, path)


def restore_backup(backup_path, home, registry=None):
    try:
        _restore_backup(backup_path, home, registry)
    except (OSError, RuntimeError, EOFError, tarfile.TarError, subprocess.CalledProcessError, InstallRefused) as exc:
        eprint(f"Error: cannot restore {backup_path}: {' '.join(str(exc).split())}")
        sys.exit(1)


def _restore_backup(backup_path, home, registry):
    if os.path.isfile(backup_path) and backup_path.endswith(".tar.bz2"):
        tmp_dir = tempfile.mkdtemp(prefix=".loadout-restore_", dir=_tmp_root())
        try:
            with tarfile.open(backup_path, "r:bz2") as tf:
                _extract_snapshot(tf, tmp_dir)
            inner = os.path.basename(backup_path)[: -len(".tar.bz2")]
            extracted = os.path.join(tmp_dir, inner)
            if not os.path.isdir(extracted) or os.path.islink(extracted):
                entries = [
                    e
                    for e in os.listdir(tmp_dir)
                    if os.path.isdir(os.path.join(tmp_dir, e)) and not os.path.islink(os.path.join(tmp_dir, e))
                ]
                if not entries:
                    eprint(f"Error: Backup archive is empty: {backup_path}")
                    sys.exit(1)
                extracted = os.path.join(tmp_dir, entries[0])
            _restore_backup_dir(extracted, home, source_display=backup_path, registry=registry)
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)
        return

    if not os.path.isdir(backup_path):
        eprint(f"Error: Backup not found: {backup_path}")
        sys.exit(1)
    _restore_backup_dir(backup_path, home, source_display=backup_path, registry=registry)


# HOME-relative paths a snapshot covers -- ONE table for backup_existing and
# _restore_backup_dir. They used to keep separate lists, so tcsh/zsh entrypoints
# were never backed up and restore collided with symlinks it had not removed.
# Only loadout-managed paths: user layers under ~/.config/{bash,tcsh,zsh,st}
# are not listed and survive a restore untouched. Retired entrypoints stay for
# one release (W3/P4): the prune runs later in an install, so the numbered
# backup is the safety net for files it is about to delete.
_ENV_SNAPSHOT_STATIC = (
    *BASH_ENTRYPOINTS,
    BASH_PROFILE_ENTRYPOINT,
    *BASH_ENTRYPOINTS_RETIRED,
    *TCSH_ENTRYPOINTS,
    *TCSH_ENTRYPOINTS_RETIRED,
    ".zshenv",
    ".zshrc",
    ".zprofile",
    ".vimrc",
    ".vim",
    ".tmux",
    ".tmux.conf",
    ".tmux.local.conf",
    ".editorconfig",
    ".config/vim",
    ".config/nvim",
    ".config/tmux",
    ".config/starship",
    ".config/editorconfig",
    ".config/bash/global",
    ".config/bash/functions.sh",
    ".config/bash/README.md",
    ".config/bash/bashrc",
    ".config/bash/profile",
    ".config/tcsh/global",
    ".config/tcsh/tcshrc",
    ".config/zsh/global",
    ".config/zsh/site-functions",
    ".config/zsh/zshrc",
    ".config/st/global",
    ".config/helix/config.toml",
    ".config/helix/languages.toml",
    ".config/pip/pip.conf",
    ".config/btop/btop.conf",
    # User-owned, but env-xfce4-terminal appends its padding block to it.
    ".config/gtk-3.0/gtk.css",
)


def _in_snapshot(backup_dir, rel):
    """True when the snapshot holds `rel` itself, not something reached through
    a symlinked parent inside the snapshot (which would copy from outside it)."""
    path = backup_dir
    for part in rel.split("/")[:-1]:
        path = os.path.join(path, part)
        if os.path.islink(path):
            return False
    return os.path.lexists(os.path.join(backup_dir, rel))


def _env_snapshot_targets(registry=None):
    """The static table plus every generic env package's install_to (env
    packages with no ENV_HANDLERS entry install exactly that one path)."""
    targets = list(_ENV_SNAPSHOT_STATIC)
    for name, entry in sorted((registry or {}).items()):
        if not isinstance(entry, dict) or entry.get("kind") != "env" or name in ENV_HANDLERS:
            continue
        install_to = entry.get("install_to", "")
        if install_to.startswith("~/"):
            rel = install_to[2:].rstrip("/")
            if rel and rel not in targets:
                targets.append(rel)
    return targets


def _restore_backup_dir(backup_dir, home, source_display=None, registry=None):
    display = source_display or backup_dir
    print(f"Restoring config bundles from backup: {display}")
    print("")
    print("Removing current config bundles...")
    bash_config = os.path.join(home, ".config", "bash")
    if os.path.islink(bash_config) and os.path.lexists(os.path.join(backup_dir, ".config", "bash")):
        os.unlink(bash_config)

    # Remove exactly what this snapshot can put back (lexists() includes
    # backed-up symlinks): a current file the snapshot never captured -- a
    # user-owned ~/.bash_login, a ~/.tmux.local.conf from before the tmux
    # migration -- is left alone.
    for rel in _env_snapshot_targets(registry):
        if not _in_snapshot(backup_dir, rel):
            continue
        path = os.path.join(home, rel)
        if os.path.lexists(path):
            print(f"  Removing: {path}")
            remove_path(path)

    print("")
    print("Restoring files from backup...")
    # Copy ONLY the managed targets present in this snapshot, per target.
    # The removal pass above already bounds deletes to the same table; the
    # copy must be bounded too -- copying every top-level entry let a
    # hostile snapshot archive plant arbitrary HOME paths (~/.ssh, ...)
    # that safe_extract_tar's traversal filter cannot see. Non-target
    # entries are reported and left in the backup, not restored.
    targets = _env_snapshot_targets(registry)
    present = [rel for rel in targets if _in_snapshot(backup_dir, rel)]
    if not present:
        eprint("Error: Backup directory is empty")
        sys.exit(1)
    ignored = [
        name
        for name in sorted(os.listdir(backup_dir))
        if not any(rel == name or rel.startswith(name + "/") for rel in present)
    ]
    if ignored:
        warn(
            "snapshot restore: ignoring {} entr{} not in the managed target set: {}".format(
                len(ignored), "y" if len(ignored) == 1 else "ies", ", ".join(ignored)
            )
        )
    # cp -rPp . home refuses when a backup directory lands on a symlink to
    # one (a symlinked ~/.config): "cannot overwrite non-directory with
    # directory". Copy source/. into dest/ for that shape; every other
    # entry keeps the plain cp form.
    for rel in present:
        src = os.path.join(backup_dir, rel)
        dest = os.path.join(home, rel)
        parent = os.path.dirname(dest)
        if parent:
            os.makedirs(parent, exist_ok=True)
        if os.path.isdir(src) and not os.path.islink(src) and os.path.islink(dest) and os.path.isdir(dest):
            run([_CP, "-rPp", os.path.join(src, "."), dest + os.sep])
        else:
            run([_CP, "-rPp", src, parent + os.sep])
    print("")
    print("Backup restored successfully!")
    print("")
    print(f"Restored from: {display}")


def remove_if_exists(path):
    if os.path.exists(path) or os.path.islink(path):
        remove_path(path)


def ensure_dir(path, thing="directory"):
    """Create directory at path, first removing any dangling or non-directory symlink."""
    require_writable_dir(path, thing)
    if os.path.islink(path) and not os.path.isdir(path):
        require_writable_parent(path, thing)
        print(f"  Removing stale symlink: {path}")
        os.unlink(path)
    os.makedirs(path, exist_ok=True)


def preserve_layers_from_symlink(home, config_name, layers, label):
    """Materialize ~/.config/<config_name> without losing user layers.

    A managed config directory may be a symlink into a shared tree. Unlinking it
    and creating a fresh directory used to discard every layer the user kept at
    the link target (corp/site/team/project/user). Copy those layers aside
    first, then replace the link with a real directory and move them back.
    `layers` are paths relative to the config dir; each may be a dir or a file.
    The link target is only read.
    """
    config = os.path.join(home, ".config", config_name)
    saved = {}
    if os.path.islink(config):
        for layer in layers:
            src = os.path.join(config, layer)
            if os.path.exists(src):
                tmp = tempfile.mkdtemp(prefix=".loadout-layer-", dir=_tmp_root())
                copy = os.path.join(tmp, "layer")
                if os.path.isdir(src):
                    shutil.copytree(src, copy, symlinks=True)
                else:
                    shutil.copy2(src, copy)
                saved[layer] = copy
        require_writable_parent(config, label)
        os.unlink(config)
        ensure_dir(config, label)
        for layer, copy in saved.items():
            dest = os.path.join(config, layer)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.move(copy, dest)
            os.rmdir(os.path.dirname(copy))
    else:
        ensure_dir(config, label)


def preserve_bash_layers_from_symlink(home):
    preserve_layers_from_symlink(home, "bash", CONFIG_LAYERS, "bash config")


def install_bash(repo_dir, home, links_mode):
    bash_config = os.path.join(home, ".config", "bash")
    preserve_bash_layers_from_symlink(home)
    install_path(os.path.join(repo_dir, "envs", "bash", "global"), os.path.join(bash_config, "global"), links_mode)
    install_path(
        os.path.join(repo_dir, "envs", "bash", "functions.sh"), os.path.join(bash_config, "functions.sh"), links_mode
    )
    install_path(
        os.path.join(repo_dir, "envs", "bash", "README.md"), os.path.join(bash_config, "README.md"), links_mode
    )
    install_path(os.path.join(repo_dir, "envs", "bash", "bashrc"), os.path.join(bash_config, "bashrc"), links_mode)
    install_path(os.path.join(repo_dir, "envs", "bash", "profile"), os.path.join(bash_config, "profile"), links_mode)
    # The five override layers are user-created and survive a reinstall (only
    # global/ is synced with delete semantics). Create them on a fresh HOME:
    # the shipped bashrc sources them unconditionally, and a post-install
    # hardening step (psg-env) makes ~/.config/bash read-only, after which the
    # user can no longer create ~/.config/bash/user for their overrides.
    for layer in CONFIG_LAYERS:
        ensure_dir(os.path.join(bash_config, layer), "bash config layer")
    for entrypoint in BASH_ENTRYPOINTS:
        lns(".config/bash/bashrc", os.path.join(home, entrypoint), verbose=True)
    lns(".config/bash/profile", os.path.join(home, BASH_PROFILE_ENTRYPOINT), verbose=True)


def _backup_symlink_target(link_target, home, rel):
    """The link text to store in a backup for `home/rel`.

    Absolute links that live in HOME are stored relative, because restore
    extracts with the tarfile "data" filter, which refuses absolute link
    targets. The relpath is computed LEXICALLY from the link text: resolving
    first follows a symlinked ~/.config to a directory outside HOME, so the
    relative form either escaped the backup or could not be produced at all.
    Only a target that we can map back into HOME is rewritten; anything else
    keeps its original text. A relative text is already what the filter
    accepts, and resolving it here would go against the CWD (cmd_install's is
    the install root, inside HOME by default), not the link's directory."""
    if not os.path.isabs(link_target):
        return link_target
    home_abs = os.path.abspath(home)
    link_dir = os.path.dirname(os.path.join(home_abs, rel))
    target = os.path.normpath(link_target)
    if _path_under_lexical(target, home_abs):
        return os.path.relpath(target, link_dir)
    home_real = os.path.realpath(home)
    real_target = os.path.realpath(link_target)
    if _path_under(real_target, home_real):
        mapped = os.path.join(home_abs, os.path.relpath(real_target, home_real))
        return os.path.relpath(mapped, link_dir)
    return link_target


def backup_existing(home, repo_dir, registry=None):
    global _INTERRUPT_PHASE, _ACTIVE_BACKUP_DIR
    backup_rel = mkdirn(os.path.join(home, "loadout_backups", "backup"))
    backup_dir = os.path.abspath(backup_rel)
    _INTERRUPT_PHASE = "backup"
    _ACTIVE_BACKUP_DIR = backup_dir
    try:
        print(f"Making backups in: {backup_dir}")
        for rel in _env_snapshot_targets(registry):
            path = os.path.join(home, rel)
            if not os.path.lexists(path):
                continue
            dest = os.path.join(backup_dir, rel)
            if os.path.islink(path):
                link_target = os.readlink(path)
                real = os.path.realpath(path) if os.path.exists(path) else ""
                if _path_under(os.path.join(os.path.dirname(path), link_target), repo_dir) or (
                    real and _path_under(real, repo_dir)
                ):
                    print(f"  Skipping (points to repo): {rel}")
                    continue
                # An absolute link into this HOME (older tcsh/zsh entrypoints)
                # is stored relative: restore extracts archives with the
                # tarfile "data" filter, which refuses absolute link targets.
                stored_target = _backup_symlink_target(link_target, home, rel)
                if stored_target != link_target:
                    print(f"  Backing up: {rel}")
                    require_writable_parent(dest, "backup")
                    ensure_dir(os.path.dirname(dest))
                    os.symlink(stored_target, dest)
                    continue
            print(f"  Backing up: {rel}")
            backup_item(path, dest)
        print("")
        return backup_dir
    finally:
        _INTERRUPT_PHASE = None
        _ACTIVE_BACKUP_DIR = None


def compress_backup(backup_dir):
    if not backup_dir or not os.path.isdir(backup_dir):
        skipped("compress backup (no backup dir)", "")
        return ""
    if not os.listdir(backup_dir):
        # Nothing was backed up (fresh HOME): an empty .tar.bz2 only
        # happened to look like a snapshot. Drop the empty dir instead.
        skipped("compress backup (empty backup dir)", "")
        remove_path(backup_dir)
        return ""
    archive_path = backup_dir + ".tar.bz2"
    if os.path.exists(archive_path):
        i = 1
        while os.path.exists(f"{backup_dir}.{i}.tar.bz2"):
            i += 1
        archive_path = f"{backup_dir}.{i}.tar.bz2"
    base = os.path.basename(backup_dir)
    print(f"Compressing backup: {backup_dir} -> {archive_path}")
    # Write beside the target and rename: an interrupted compress must not
    # leave a truncated archive that looks complete.
    tmp_path = archive_path + ".tmp"
    with tarfile.open(tmp_path, "w:bz2") as tf:
        tf.add(backup_dir, arcname=base)
    os.replace(tmp_path, archive_path)
    _fsync_dir(os.path.dirname(archive_path) or ".")
    shutil.rmtree(backup_dir)
    return archive_path


def _nvim_migration_notice(nvim_config):
    """Report preserved config that the current global/user dispatcher will not load."""
    lua_root = os.path.join(nvim_config, "lua")
    retired_populated = []
    for layer in ("corp", "site", "team", "project"):
        layer_dir = os.path.join(lua_root, layer)
        for root, dirs, files in os.walk(layer_dir):
            if files or any(os.path.islink(os.path.join(root, name)) for name in dirs):
                retired_populated.append(layer)
                break
    if retired_populated:
        warn(
            "Neovim no longer loads the retired layer(s) "
            + ", ".join(retired_populated)
            + "; files were preserved. Move desired overrides into "
            "~/.config/nvim/lua/user/."
        )

    # The older custom/plugins path predates the layer dispatcher. Preserve
    # non-trivial content and remove only the inert stock placeholder.
    custom = os.path.join(nvim_config, "lua", "custom")
    if not os.path.isdir(custom):
        return
    custom_init = os.path.join(custom, "plugins", "init.lua")
    if os.path.isfile(custom_init):
        try:
            with open(custom_init) as f:
                content = f.read().strip()
            if content and content != "return {}":
                warn(
                    "lua/custom/plugins/init.lua has user content -- migrate it to "
                    "~/.config/nvim/lua/user/plugins/ (the new user layer). "
                    f"Old path preserved: {custom_init}"
                )
                return
        except OSError:
            pass
    shutil.rmtree(custom, ignore_errors=True)


def _csh_quote(value):
    """Return a tcsh-safe double-quoted scalar."""
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("$", "\\$")
        .replace("`", "\\`")
        .replace("!", "\\!")
        .replace("\n", "")
    )
    return f'"{escaped}"'


def _rewrite_shared_prefix_line(cfg, pattern, replacement, label, val):
    """Rewrite one installed config file with the shared prefix if present."""
    # Edit only a real installed file -- never follow a symlink back into the repo.
    if not os.path.isfile(cfg) or os.path.islink(cfg):
        return False
    with open(cfg) as f:
        text = f.read()
    new_text, n = re.subn(
        pattern,
        lambda _m: replacement,
        text,
        count=1,
        flags=re.M,
    )
    if not n:
        eprint(f"  WARNING: LOADOUT_CFG_SHARED_PREFIX line not found in {cfg}; not baked")
        return False
    # Atomic rewrite with the source mode preserved (+owner-write): the
    # installed copy may be read-only when the install source tree is
    # (copy2 preserves mode), and an in-place open("w") would die with
    # PermissionError. Same pattern as relocate_runtime_token.
    mode = stat.S_IMODE(os.stat(cfg).st_mode) | stat.S_IWUSR
    fd, tmp = tempfile.mkstemp(prefix=".loadout-cfg.", dir=os.path.dirname(cfg))
    try:
        with os.fdopen(fd, "w") as f:
            f.write(new_text)
        os.chmod(tmp, mode)
        os.replace(tmp, cfg)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise
    print(f"  LOADOUT_CFG_SHARED_PREFIX baked into {label}: {val}")
    return True


def _mirror_shared_prefix(home, shells=("bash", "tcsh")):
    """Bake $LOADOUT_CFG_SHARED_PREFIX into installed shell config defaults.

    The shared/read-only tree is installed separately (`loadout install @shared
    --dest-dir /foo/bar`), by a different run -- often a different user -- than the
    per-user `loadout install @envs`. Nothing else carries that path across, so the
    @envs run reads LOADOUT_CFG_SHARED_PREFIX from its own environment and stamps it
    into the per-user bash/tcsh config defaults, where shells (PATH/TERMINFO_DIRS)
    can derive from it.

    Only installed copies are stamped; repo sources keep empty defaults. When the
    environment does not carry the prefix, the install's resolved shared prefix is
    baked instead (the shells' fallback cannot know a configured or staged root).
    """
    val = os.environ.get("LOADOUT_CFG_SHARED_PREFIX", "").strip()
    if not val and _INSTALL_PATHS is not None:
        val = _INSTALL_PATHS.shared_prefix
    if not val:
        return
    val = os.path.abspath(os.path.expanduser(val))
    if not os.path.isdir(val):
        eprint(f"  WARNING: LOADOUT_CFG_SHARED_PREFIX={val} is not a directory (baking anyway)")

    if "bash" in shells:
        _rewrite_shared_prefix_line(
            os.path.join(home, ".config", "bash", "global", "config.sh"),
            r"^export LOADOUT_CFG_SHARED_PREFIX=.*$",
            "export LOADOUT_CFG_SHARED_PREFIX=" + shlex.quote(val),
            "bash/global/config.sh",
            val,
        )
    if "tcsh" in shells:
        _rewrite_shared_prefix_line(
            os.path.join(home, ".config", "tcsh", "global", "config.csh"),
            r"^if \( ! \$\?LOADOUT_CFG_SHARED_PREFIX \)[ \t]+.*$",
            "if ( ! $?LOADOUT_CFG_SHARED_PREFIX )       setenv LOADOUT_CFG_SHARED_PREFIX " + _csh_quote(val),
            "tcsh/global/config.csh",
            val,
        )


PREFER_SHIM_MARKER = "# loadout prefer shim"


def _prefer_config():
    """prefer/prefer_off from config.toml; wrong types are ignored like dest_dir."""
    cfg = _loadout_config()

    def as_set(key):
        value = cfg.get(key)
        if not isinstance(value, list):
            return set()
        return {v.strip() for v in value if isinstance(v, str) and v.strip()}

    return as_set("prefer"), as_set("prefer_off")


def _prefer_shim_body(install_root, tool):
    target = os.path.join(_local_root(install_root), "bin", tool)
    return f'#!/bin/sh\n{PREFER_SHIM_MARKER}\nexec {shlex.quote(target)} "$@"\n'


def _active_prefer_tools(registry, env_home, selected_tools=None):
    """Registry defaults (env package selected now or installed in env_home),
    plus config.toml `prefer`, minus `prefer_off`."""
    adds, offs = _prefer_config()
    defaults = set()
    for name, entry in registry.items():
        if entry.get("kind") != "env":
            continue
        tools = entry.get("prefer") or []
        if not tools:
            continue
        installed = name in (selected_tools or ())
        if not installed:
            install_to = entry.get("install_to", "")
            if install_to:
                installed = os.path.lexists(_resolve_install_to(install_to, env_home))
        if installed:
            defaults.update(t for t in tools if isinstance(t, str))
    return (defaults | adds) - offs


def install_prefer_shims(install_root, env_home, registry, selected_tools=None):
    """Reconcile <install_root>/prefer/ shims so opted-in tools win on PATH.

    Defaults come from installed env packages that declare `prefer`; the user
    adds/removes more via config.toml. Only shims carrying PREFER_SHIM_MARKER are
    pruned or overwritten -- a foreign file with a colliding name is reported and
    left alone. A read-only root warns and returns instead of failing the install.
    """
    prefix = _local_root(install_root)
    bin_dir = os.path.join(prefix, "bin")
    if not os.path.isdir(bin_dir):
        return
    prefer_dir = os.path.join(prefix, "prefer")
    active = _active_prefer_tools(registry, env_home, selected_tools)

    existing = {}
    if os.path.isdir(prefer_dir):
        for name in os.listdir(prefer_dir):
            path = os.path.join(prefer_dir, name)
            if os.path.islink(path) or not os.path.isfile(path):
                continue
            try:
                with open(path, encoding="utf-8", errors="replace") as fh:
                    head = fh.read(256)
            except OSError:
                continue
            if PREFER_SHIM_MARKER in head:
                existing[name] = path
            else:
                warn(f"prefer: leaving foreign file in place: {path}")

    try:
        if active:
            ensure_dir(prefer_dir, "prefer shims")
        applied = set()
        for tool in sorted(active):
            target = os.path.join(bin_dir, tool)
            if not os.path.isfile(target) or not os.access(target, os.X_OK):
                warn(f"prefer: '{tool}' is not installed in {bin_dir}; preference not applied")
                continue
            path = os.path.join(prefer_dir, tool)
            if os.path.exists(path) and tool not in existing:
                warn(f"prefer: {path} exists and is not a loadout shim; leaving it alone")
                continue
            fd, tmp = tempfile.mkstemp(prefix=".loadout-prefer.", dir=prefer_dir)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(_prefer_shim_body(install_root, tool))
                os.chmod(tmp, 0o755)
                os.replace(tmp, path)
            except BaseException:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(tmp)
                raise
            applied.add(tool)
        for tool, path in existing.items():
            if tool not in active:
                os.unlink(path)
        if os.path.isdir(prefer_dir) and not os.listdir(prefer_dir):
            os.rmdir(prefer_dir)
    except (OSError, InstallRefused) as exc:
        warn(f"prefer: could not update {prefer_dir}: {exc}")
        return
    if applied:
        print(f"  prefer shims: {', '.join(sorted(applied))}")


def _install_env_bash(repo_dir, home):
    # Sweep live and retired entrypoints (install_bash() recreates only the live
    # ones): this heals a legacy ~/.profile -> bashrc link to the POSIX shim and
    # drops the unreachable ~/.bash_login.
    for entrypoint in BASH_ENTRYPOINTS + (BASH_PROFILE_ENTRYPOINT,) + BASH_ENTRYPOINTS_RETIRED:
        remove_if_exists(os.path.join(home, entrypoint))
    install_bash(repo_dir, home, links_mode=False)
    _mirror_shared_prefix(home, ("bash",))
    # Managed config is read-only; the corp..user layer directories stay
    # writable for the user's own overrides. Seal after _mirror_shared_prefix,
    # which rewrites global/config.sh in place.
    for managed in ("global", "functions.sh", "README.md", "bashrc", "profile"):
        _seal_managed(os.path.join(home, ".config", "bash", managed))


def _install_env_nvim(repo_dir, home):
    nvim_src = os.path.join(repo_dir, "envs", "nvim")
    nvim_config = os.path.join(home, ".config", "nvim")
    # A symlinked config (stow-style dotfiles) must not be written through: the
    # delete-syncs below would remove the user's files and the backup holds only
    # the link. Materialize it, carrying over what is the user's.
    linked = os.path.islink(nvim_config)
    keep = [os.path.join("lua", name) for name in ("user", "corp", "site", "team", "project", "custom")]
    keep += [os.path.join("after", "ftplugin"), "lazy-lock.json"]
    preserve_layers_from_symlink(home, "nvim", keep, "Neovim config")
    ensure_dir(os.path.join(nvim_config, "after", "lsp"), "Neovim config")
    ensure_dir(os.path.join(nvim_config, "after", "ftplugin"), "Neovim config")
    ensure_dir(os.path.join(nvim_config, "lsp"), "Neovim config")
    install_path(os.path.join(nvim_src, "init.lua"), os.path.join(nvim_config, "init.lua"), False)
    # Commit-pinned plugin lockfile: makes a user's later `:Lazy restore`
    # (and the opt-in --allow-online-plugin-sync path) reproduce exactly the
    # vetted plugin commits, not upstream HEAD.
    _lock_src = os.path.join(nvim_src, "lazy-lock.json")
    # The user's pins carried over from a symlinked config survive this run.
    if os.path.isfile(_lock_src) and not (linked and os.path.isfile(os.path.join(nvim_config, "lazy-lock.json"))):
        install_path(_lock_src, os.path.join(nvim_config, "lazy-lock.json"), False)
    install_path(os.path.join(nvim_src, "lua", "global"), os.path.join(nvim_config, "lua", "global"), False)
    sync_dir(os.path.join(nvim_src, "lsp"), os.path.join(nvim_config, "lsp"), delete=True)
    # after/ftplugin is user-adjacent (users add their own ftplugins there):
    # install the shipped files individually, never sync delete=True, which
    # deleted user-added ftplugins on every reinstall. (The vim handler's
    # after/ rule; a shipped ftplugin removed upstream simply stays behind
    # as a user file.)
    _ftplugin_src = os.path.join(nvim_src, "after", "ftplugin")
    if os.path.isdir(_ftplugin_src):
        for _ft_name in sorted(os.listdir(_ftplugin_src)):
            install_path(
                os.path.join(_ftplugin_src, _ft_name),
                os.path.join(nvim_config, "after", "ftplugin", _ft_name),
                False,
            )
    sync_dir(os.path.join(nvim_src, "after", "lsp"), os.path.join(nvim_config, "after", "lsp"), delete=True)
    for layer in NVIM_LAYERS:
        ensure_dir(os.path.join(nvim_config, "lua", layer), f"Neovim {layer} layer")
    _nvim_migration_notice(nvim_config)
    # Managed config is read-only; lua/user stays writable. after/ftplugin is
    # user-adjacent, so only the shipped files there are sealed.
    for managed in ("init.lua", os.path.join("lua", "global"), "lsp", os.path.join("after", "lsp")):
        _seal_managed(os.path.join(nvim_config, managed))
    _shipped_after = os.path.join(nvim_src, "after", "ftplugin")
    if os.path.isdir(_shipped_after):
        for name in os.listdir(_shipped_after):
            _seal_managed(os.path.join(nvim_config, "after", "ftplugin", name))
    # lazy-lock.json intentionally stays writable: :Lazy sync/restore rewrites
    # it, and it is the user's pin file for `:Lazy restore`.


def _install_env_vim(repo_dir, home):
    # Vim uses its XDG vimrc and packpath ONLY when no ~/.vimrc and no
    # ~/.vim/vimrc exist (see $VIMRUNTIME/doc/starting.txt, *xdg-vimrc*), so the
    # pre-XDG layout (~/.vimrc -> .config/vim/vimrc plus a ~/.vim symlink) is
    # retired: config and plugins live under ~/.config/vim and vim finds them
    # natively. The legacy paths are still pruned here and stay in the backup
    # list for one release.
    remove_if_exists(os.path.join(home, ".vimrc"))
    remove_if_exists(os.path.join(home, ".vim"))
    vim_config = os.path.join(home, ".config", "vim")
    if os.path.islink(vim_config):
        os.unlink(vim_config)
    # Retired nested tree: ~/.config/vim/vim/{pack,after} -> ~/.config/vim/.
    remove_if_exists(os.path.join(vim_config, "vim"))
    ensure_dir(os.path.join(vim_config, "pack", "vendor", "start"), "Vim config")
    ensure_dir(os.path.join(vim_config, "pack", "vendor", "opt"), "Vim config")
    for start_or_opt in ("start", "opt"):
        sync_dir(
            os.path.join(repo_dir, "envs", "vim", "pack", "vendor", start_or_opt),
            os.path.join(vim_config, "pack", "vendor", start_or_opt),
            delete=True,
        )
    install_path(os.path.join(repo_dir, "envs", "vim", "vimrc"), os.path.join(vim_config, "vimrc"), False)
    # after/ is user-adjacent (users add their own ftplugins there), so the
    # shipped files go in individually -- never sync_dir(delete=True). Add any
    # new shipped after/ file to this tuple or it is silently never installed.
    for rel in ("after/ftplugin/markdown.vim",):
        dest = os.path.join(vim_config, rel)
        ensure_dir(os.path.dirname(dest), "Vim after directory")
        install_path(os.path.join(repo_dir, "envs", "vim", rel), dest, False)
        _seal_managed(dest)
    # Managed vimrc and vendored packs are read-only; the after/ directory
    # stays writable so users can add their own ftplugins.
    _seal_managed(os.path.join(vim_config, "vimrc"))
    _seal_managed(os.path.join(vim_config, "pack", "vendor"))


def _install_tmux_user_layer(repo_dir, home, tmux_config):
    """Seed the user layer or safely offer migration from the legacy name."""
    tmux_user = os.path.join(tmux_config, "tmux-user.conf")
    tmux_legacy = os.path.join(home, ".tmux.local.conf")
    # Pre-rename managed name (dotted); moved forward so user content survives.
    tmux_dotted = os.path.join(tmux_config, "tmux.user.conf")
    user_exists = os.path.lexists(tmux_user)
    legacy_exists = os.path.lexists(tmux_legacy)

    if not user_exists and os.path.isfile(tmux_dotted) and not os.path.islink(tmux_dotted):
        require_writable_parent(tmux_dotted, "previous tmux user layer")
        require_writable_parent(tmux_user, "tmux user layer")
        shutil.move(tmux_dotted, tmux_user)
        print("  Moved ~/.config/tmux/tmux.user.conf -> ~/.config/tmux/tmux-user.conf")
        user_exists = True

    if user_exists:
        if not os.path.isfile(tmux_user):
            detail = "~/.config/tmux/tmux-user.conf exists but is not a regular file tmux can load; it was preserved."
            warn(detail)
            return
        if legacy_exists:
            warn(
                "Both ~/.tmux.local.conf and ~/.config/tmux/tmux-user.conf exist; "
                "neither was changed. Reconcile them manually; tmux-user.conf is active."
            )
        return

    if not legacy_exists:
        install_path(os.path.join(repo_dir, "envs", "tmux", "tmux-user.conf"), tmux_user, False)
        return

    fallback = (
        "Legacy ~/.tmux.local.conf was preserved but is no longer loaded; move its "
        "contents into ~/.config/tmux/tmux-user.conf manually."
    )
    if os.path.islink(tmux_legacy):
        warn("Legacy ~/.tmux.local.conf is a symlink, so it was not moved automatically. " + fallback)
        return
    if not os.path.isfile(tmux_legacy):
        warn("Legacy ~/.tmux.local.conf is not a regular file, so it was not moved automatically. " + fallback)
        return
    if not sys.stdin.isatty():
        warn(fallback)
        return

    print("Legacy tmux user config found at ~/.tmux.local.conf.\nThe new user layer is ~/.config/tmux/tmux-user.conf.")
    try:
        with _interruptible_prompt():
            answer = input("Move it now [Y/n]: ").strip().lower()
    except EOFError:
        answer = "n"
    if answer in ("", "y", "yes"):
        require_writable_parent(tmux_legacy, "legacy tmux user config")
        require_writable_parent(tmux_user, "tmux user layer")
        shutil.move(tmux_legacy, tmux_user)
        print("  Moved ~/.tmux.local.conf -> ~/.config/tmux/tmux-user.conf")
    else:
        warn(fallback)


def _seed_tmux_settings_user(repo_dir, tmux_config):
    """Seed the settings user layer when absent or empty; it holds the theme choice."""
    dest = os.path.join(tmux_config, "tmux-settings-user.conf")
    if os.path.lexists(dest):
        try:
            if os.path.getsize(dest) > 0:
                return
        except OSError:
            return
    install_path(os.path.join(repo_dir, "envs", "tmux", "tmux-settings-user.conf"), dest, False)


_TMUX_AUTOSAVE_UNIT = "tmux-persist-autosave.service"
_TMUX_AUTOSAVE_DROPIN = "50-loadout-plugin-path.conf"


def _systemd_manager_owns_home(home):
    """True when `home` is the live user manager's home, not a staged tree.

    env-only `--dest-dir` installs stage a whole HOME under a temporary root;
    the operator's live manager cannot see that drop-in, so reloading it there
    would be a real side effect with no matching unit.
    """
    if _INSTALL_PATHS is None:
        return True
    if getattr(_INSTALL_PATHS, "staging", False):
        return False
    try:
        return os.path.realpath(home) == os.path.realpath(_INSTALL_PATHS.user_home)
    except OSError:
        return False


def _reload_systemd_user_manager():
    """Apply a user-unit drop-in without making the operator run systemctl."""
    systemctl = shutil.which("systemctl")
    manual = "run 'systemctl --user daemon-reload' to apply the tmux-persist autosave drop-in"
    if not systemctl:
        warn(f"systemctl not found; {manual}")
        return
    try:
        proc = subprocess.run(
            [systemctl, "--user", "daemon-reload"],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        warn(f"could not reload the systemd user manager ({exc}); {manual}")
        return
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()
        reason = f": {detail[0]}" if detail else ""
        warn(f"could not reload the systemd user manager{reason}; {manual}")
        return
    print("  Reloaded systemd user manager; the autosave drop-in is active.")


def _seed_tmux_autosave_plugin_path(home, tmux_config):
    """Point a pre-existing tmux-persist-autosave unit at the XDG plugin tree.

    persist-autosave.sh is an external companion, not vendored here. Its
    default plugin directory is the pre-XDG ~/.tmux/plugins/tmux-persist; once
    env-tmux moves the tree, every timer tick logs `skipped` and exits 0, so
    systemd reports success while nothing is saved. When the user already
    installed both the helper and its unit, add a drop-in instead of editing
    either (a later drop-in can still override ours).
    """
    helper = os.path.join(home, ".local", "bin", "persist-autosave.sh")
    unit = os.path.join(home, ".config", "systemd", "user", _TMUX_AUTOSAVE_UNIT)
    if not (os.path.isfile(helper) and os.path.isfile(unit)):
        return
    reload_manager = _systemd_manager_owns_home(home)
    plugin_dir = os.path.join(tmux_config, "plugins", "tmux-persist")
    try:
        relative = os.path.relpath(plugin_dir, home)
    except ValueError:
        relative = ""
    if not relative or relative == ".." or relative.startswith(".." + os.sep):
        value = plugin_dir
    else:
        value = "%h/" + relative.replace(os.sep, "/")
    content = (
        "# Managed by loadout (env-tmux). persist-autosave.sh defaults to the\n"
        "# retired ~/.tmux/plugins/tmux-persist, where it exits 0 with 'skipped'\n"
        "# after the plugin tree moved to the XDG location.\n"
        "[Service]\n"
        f"Environment=TMUX_PERSIST_PLUGIN_DIR={value}\n"
    )
    drop_in_dir = os.path.join(home, ".config", "systemd", "user", _TMUX_AUTOSAVE_UNIT + ".d")
    drop_in = os.path.join(drop_in_dir, _TMUX_AUTOSAVE_DROPIN)
    try:
        if os.path.isfile(drop_in) and not os.path.islink(drop_in):
            with open(drop_in, encoding="utf-8") as fh:
                if fh.read() == content:
                    _grant_owner_write(drop_in)
                    if reload_manager:
                        _reload_systemd_user_manager()
                    return
        require_writable_parent(drop_in, "tmux-persist autosave drop-in")
        ensure_dir(drop_in_dir, "tmux-persist autosave drop-in")
        if os.path.lexists(drop_in) and (os.path.islink(drop_in) or not os.path.isfile(drop_in)):
            remove_path(drop_in)
        with open(drop_in, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.chmod(drop_in, 0o644)
    except (OSError, InstallRefused) as exc:
        # The timer is user-installed and optional: never fail env-tmux over it.
        warn(f"tmux-persist autosave drop-in not written: {exc}")
        return
    print(f"  tmux-persist autosave: TMUX_PERSIST_PLUGIN_DIR={display_name(plugin_dir)}")
    if reload_manager:
        _reload_systemd_user_manager()


def _install_env_tmux(repo_dir, home):
    remove_if_exists(os.path.join(home, ".tmux.conf"))
    # Legacy pre-XDG layout, retired 2026-10-08: ~/.tmux was a symlink to
    # .config/tmux/tmux, the plugin tree lived one level deeper, and
    # ~/.tmux.conf pointed at the XDG dispatcher. tmux >= 3.1 reads
    # ~/.config/tmux/tmux.conf natively, so nothing creates those paths again;
    # the backup phase still lists them to preserve an old tree on first
    # reinstall.
    remove_if_exists(os.path.join(home, ".tmux"))
    tmux_config = os.path.join(home, ".config", "tmux")
    if os.path.islink(tmux_config):
        os.unlink(tmux_config)
    # Retired nested tree: ~/.config/tmux/tmux/plugins -> ~/.config/tmux/plugins.
    remove_if_exists(os.path.join(tmux_config, "tmux"))
    ensure_dir(os.path.join(tmux_config, "plugins"), "tmux config")
    sync_dir(
        os.path.join(repo_dir, "envs", "tmux", "vendor", "plugins"),
        os.path.join(tmux_config, "plugins"),
        delete=True,
    )
    # Local (non-vendored) plugins: a writable home for user-managed clones,
    # separate from the sealed plugins/ tree that sync_dir replaces wholesale.
    # Created empty and left alone afterwards (never pruned, never sealed), so
    # run-shell entries in tmux-user.conf keep working across reinstalls.
    local_plugins = os.path.join(tmux_config, "plugins-local")
    existed = os.path.isdir(local_plugins)
    ensure_dir(local_plugins, "tmux local plugins")
    if not existed and not os.path.islink(local_plugins):
        try:
            os.chmod(local_plugins, 0o755)
        except OSError as exc:
            warn(f"could not set {display_name(local_plugins)} to 0755: {exc}")
    _seed_tmux_autosave_plugin_path(home, tmux_config)
    install_path(os.path.join(repo_dir, "envs", "tmux", "tmux.conf"), os.path.join(tmux_config, "tmux.conf"), False)
    install_path(
        os.path.join(repo_dir, "envs", "tmux", "tmux-global.conf"),
        os.path.join(tmux_config, "tmux-global.conf"),
        False,
    )
    install_path(
        os.path.join(repo_dir, "envs", "tmux", "tmux-settings-global.conf"),
        os.path.join(tmux_config, "tmux-settings-global.conf"),
        False,
    )
    _install_tmux_user_layer(repo_dir, home, tmux_config)
    _seed_tmux_settings_user(repo_dir, tmux_config)
    scripts_dir = os.path.join(tmux_config, "scripts")
    ensure_dir(scripts_dir, "tmux scripts")
    for helper in (
        "shell-state-export.sh",
        "tmux-3col-layout.sh",
        "tmux-popin.sh",
        "tmux-popout.sh",
        "tmux-word-separators",
    ):
        install_path(
            os.path.join(repo_dir, "envs", "tmux", "scripts", helper),
            os.path.join(scripts_dir, helper),
            False,
        )
    install_path(
        os.path.join(repo_dir, "envs", "tmux", "word-separators.conf"),
        os.path.join(tmux_config, "word-separators.conf"),
        False,
    )
    for theme in ("tmux-theme-loadout1.conf", "tmux-theme-loadout2.conf"):
        install_path(
            os.path.join(repo_dir, "envs", "tmux", "themes", theme),
            os.path.join(tmux_config, "themes", theme),
            False,
        )
    # Prune superseded pre-rename managed files from the config top level.
    for stale in (
        "tmux.global.conf",
        "tmux-word-separators",
        "tmux-3col-layout.sh",
        "shell-state-export.sh",
        "tmux-popin.sh",
        "tmux-popout.sh",
    ):
        remove_if_exists(os.path.join(tmux_config, stale))
    # Permission contract: the managed dispatcher, settings/global layers,
    # themes, helpers and vendored plugins are read-only; only the two user
    # layers (and the top-level directory that holds them) stay writable.
    for managed in (
        "tmux.conf",
        "tmux-global.conf",
        "tmux-settings-global.conf",
        "word-separators.conf",
        "plugins",
        "scripts",
        "themes",
    ):
        _seal_managed(os.path.join(tmux_config, managed))
    for user_file in ("tmux-user.conf", "tmux-settings-user.conf"):
        _grant_owner_write(os.path.join(tmux_config, user_file))


def _install_env_editorconfig(repo_dir, home):
    remove_if_exists(os.path.join(home, ".editorconfig"))
    editorconfig_dir = os.path.join(home, ".config", "editorconfig")
    if os.path.islink(editorconfig_dir):
        os.unlink(editorconfig_dir)
    ensure_dir(editorconfig_dir, "editorconfig")
    install_path(
        os.path.join(repo_dir, "envs", "editorconfig", "editorconfig"),
        os.path.join(editorconfig_dir, "editorconfig"),
        False,
    )
    lns(".config/editorconfig/editorconfig", os.path.join(home, ".editorconfig"), verbose=True)
    _seal_managed(os.path.join(editorconfig_dir, "editorconfig"))


def _install_env_pip(repo_dir, home):
    _pip_conf_src = os.path.join(repo_dir, "envs", "pip", "pip.conf")
    if not os.path.isfile(_pip_conf_src):
        return
    _pip_cfg_dir = os.path.join(home, ".config", "pip")
    ensure_dir(_pip_cfg_dir, "pip config")
    _pip_conf_dest = os.path.join(_pip_cfg_dir, "pip.conf")
    install_path(_pip_conf_src, _pip_conf_dest, False)
    _seal_managed(_pip_conf_dest)


def _install_env_starship(repo_dir, home):
    starship_dir = os.path.join(home, ".config", "starship")
    if os.path.islink(starship_dir):
        os.unlink(starship_dir)
    ensure_dir(starship_dir, "starship config")
    install_path(
        os.path.join(repo_dir, "envs", "starship", "config-schema.json"),
        os.path.join(starship_dir, "config-schema.json"),
        False,
    )
    install_path(
        os.path.join(repo_dir, "envs", "starship", "starship.toml"),
        os.path.join(starship_dir, "starship.toml"),
        False,
    )
    # Retired: the per-OS variant (the project is Linux-only, and the config is
    # shared by bash/zsh/tcsh now). Left behind it is a stale duplicate a user
    # could edit instead of starship.toml -- prune it the way the retired
    # ~/.cshrc and .bash_login entrypoints are pruned.
    remove_if_exists(os.path.join(starship_dir, "starship.linux.toml"))
    for managed in ("config-schema.json", "starship.toml"):
        _seal_managed(os.path.join(starship_dir, managed))


def _install_env_helix(repo_dir, home):
    # Per-file on purpose: install_path() on the directory would sync with
    # delete semantics and wipe anything the user keeps beside these (the
    # env-st lesson). Add new shipped helix files to this tuple -- a file left
    # out of it is silently never installed, which is how languages.toml was
    # missed when it was first added.
    _shipped = ("config.toml", "languages.toml")
    _src_dir = os.path.join(repo_dir, "envs", "helix")
    _present = [name for name in _shipped if os.path.isfile(os.path.join(_src_dir, name))]
    if not _present:
        return
    ensure_dir(os.path.join(home, ".config", "helix"), "helix config")
    for name in _present:
        install_path(os.path.join(_src_dir, name), os.path.join(home, ".config", "helix", name), False)
    _relocate_helix_languages(home)
    # Seal after relocation, which rewrites languages.toml in place.
    for name in _present:
        _seal_managed(os.path.join(home, ".config", "helix", name))


def _relocate_helix_languages(home):
    """Rewrite the relocation token in the installed helix languages.toml.

    helix's languages.toml is static TOML with no `~` or `$VAR` expansion, so
    taplo's offline schema catalog -- which taplo requires as an ABSOLUTE
    file:// URL -- cannot be expressed portably in the shipped file. It carries
    the same token the runtime archives use, and this rewrites it to whichever
    tree actually holds the catalog.

    The catalog belongs to the `taplo` package, which may live in a separate
    shared/read-only tree installed by a different run than this per-user
    @envs one; LOADOUT_CFG_SHARED_PREFIX is how that path is carried across
    (see _mirror_shared_prefix). Falls back to this install's own local root.

    Silent no-op when the token is absent -- an env-only install whose helix
    config predates taplo is not an error.
    """
    path = os.path.join(home, ".config", "helix", "languages.toml")
    # Only ever edit a real installed file, never follow a symlink back into
    # the repo and rewrite the shipped source.
    if not os.path.isfile(path) or os.path.islink(path):
        return
    shared = os.environ.get("LOADOUT_CFG_SHARED_PREFIX", "").strip()
    root = os.path.abspath(os.path.expanduser(shared)) if shared else _resolve_install_to("~/.local", home)
    try:
        with open(path) as fh:
            text = fh.read()
        if RELOCATION_TOKEN not in text:
            return
        mode = stat.S_IMODE(os.stat(path).st_mode) | stat.S_IWUSR
        fd, tmp = tempfile.mkstemp(prefix=".loadout-helix.", dir=os.path.dirname(path))
        try:
            with os.fdopen(fd, "w") as fh:
                fh.write(text.replace(RELOCATION_TOKEN, root))
            os.chmod(tmp, mode)
            os.replace(tmp, path)
        except BaseException:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(tmp)
            raise
    except OSError as exc:
        warn(f"helix languages.toml: could not resolve the schema catalog path: {exc}")
        return
    print(f"  helix languages.toml: schema catalog -> {root}/share/taplo/schemas/")


def _install_env_st(repo_dir, home):
    """Install the st config layers.

    global/ is loadout-owned and synced with delete semantics. user/ is seeded
    from the shipped template exactly once and never touched again -- it is the
    file the user edits. Sibling layers (corp/site/team/project) are user-created
    and must survive every reinstall, which is why this cannot use the generic
    directory handler: install_path() on a dir syncs with delete=True and would
    wipe them.
    """
    src = os.path.join(repo_dir, "envs", "st")
    if not os.path.isdir(src):
        return
    st_dir = os.path.join(home, ".config", "st")
    preserve_layers_from_symlink(home, "st", CONFIG_LAYERS, "st config")
    install_path(
        os.path.join(src, "global"),
        os.path.join(st_dir, "global"),
        False,
    )
    user_dir = os.path.join(st_dir, "user")
    ensure_dir(user_dir, "st user config")
    user_cfg = os.path.join(user_dir, "st.xresources")
    if not os.path.lexists(user_cfg):
        install_path(
            os.path.join(src, "user", "st.xresources.template"),
            user_cfg,
            False,
        )
        print(f"  st user config seeded -> {user_cfg}")
    # Managed global layer is read-only; user/ (and the sibling layers) stay
    # writable for the user's own resources.
    _seal_managed(os.path.join(st_dir, "global"))


def _ensure_marked_css_block(src, dest, thing):
    """Merge the marked block in src into dest, preserving existing content.

    Used for GTK3's user gtk.css: Noctalia/theme generators own the imports and
    colours, and a theme-generated file must keep them. The block is idempotent:
    absent markers -> append; present markers -> leave (a user edit inside the
    block, e.g. a different padding, is preserved); an unmarked VTE padding rule
    already in the file is left alone rather than duplicated.
    """
    with open(src, encoding="utf-8") as fh:
        block = fh.read()
    if not os.path.isfile(dest):
        ensure_dir(os.path.dirname(dest), thing)
        install_path(src, dest, False)
        return
    if os.path.islink(dest):
        return
    with open(dest, encoding="utf-8") as fh:
        text = fh.read()
    if "/* BEGIN loadout vte-padding */" in text and "/* END loadout vte-padding */" in text:
        return
    if "vte-terminal" in text and "padding-left" in text:
        return
    if text and not text.endswith("\n"):
        text += "\n"
    text += "\n" + block
    mode = stat.S_IMODE(os.stat(dest).st_mode)
    _write_stream_atomic(io.BytesIO(text.encode()), dest, mode)


def _install_env_xfce4_terminal(repo_dir, home):
    """Install Xfce Terminal settings in both upstream storage formats.

    xfce4-terminal 1.0.x (the loadout build) reads
    ~/.config/xfce4/terminal/terminalrc; 1.1.0+ reads the xfconf channel
    persisted at ~/.config/xfce4/xfconf/xfce-perchannel-xml/xfce4-terminal.xml.
    Both shipped files carry the same settings.

    Install each file separately: install_path() on ~/.config/xfce4 would sync
    with delete=True and remove unrelated apps' xfconf channels and config.

    The files are seeded once and then user-owned: xfce4-terminal itself
    rewrites them when preferences change, so a reinstall must not clobber the
    current settings. They stay owner-writable; only this seeding step creates
    them.

    Also merges the VTE-padding block into ~/.config/gtk-3.0/gtk.css:
    xfce4-terminal has no padding preference and VTE exposes no padding
    property, so GTK3's user-CSS file is the supported way to keep terminal
    text clear of the left edge for easier drag selection.
    """
    src = os.path.join(repo_dir, "envs", "xfce4-terminal")
    if not os.path.isdir(src):
        return
    xfce_config = os.path.join(home, ".config", "xfce4")
    shipped = (
        ("terminalrc", os.path.join(xfce_config, "terminal", "terminalrc")),
        (
            "xfce4-terminal.xml",
            os.path.join(xfce_config, "xfconf", "xfce-perchannel-xml", "xfce4-terminal.xml"),
        ),
    )
    for name, dest in shipped:
        if os.path.lexists(dest):
            continue
        src_file = os.path.join(src, name)
        if os.path.isfile(src_file):
            ensure_dir(os.path.dirname(dest), "xfce4-terminal config")
            install_path(src_file, dest, False)
    gtk_css = os.path.join(src, "gtk.css")
    if os.path.isfile(gtk_css):
        _ensure_marked_css_block(gtk_css, os.path.join(home, ".config", "gtk-3.0", "gtk.css"), "gtk3 css")
    # Deliberately not sealed: these are seed-once user files (the terminal
    # rewrites them), so the read-only rule for managed config does not apply.


def _install_env_btop(repo_dir, home):
    """Seed ~/.config/btop/btop.conf once, user-owned (not sealed).

    btop rewrites its config whenever options or themes change, so the
    generic handler's read-only seal made user settings unpersistable --
    and a reinstall must not clobber current settings either. Seed-once
    like env-xfce4-terminal; deliberately not sealed.
    """
    src = os.path.join(repo_dir, "envs", "btop", "btop.conf")
    dest = os.path.join(home, ".config", "btop", "btop.conf")
    if os.path.lexists(dest) or not os.path.isfile(src):
        return
    ensure_dir(os.path.dirname(dest), "btop config")
    install_path(src, dest, False)


def _install_env_tcsh(repo_dir, home):
    """Install the tcsh config layers and point ~/.tcshrc at them.

    global/ is loadout-owned and synced with delete semantics; the five override
    layers are user-created and must survive a reinstall, so this cannot use the
    generic directory handler (install_path() on a dir syncs with delete=True).
    The retired ~/.cshrc link is pruned (W3): only plain csh reads it.
    """
    src = os.path.join(repo_dir, "envs", "tcsh")
    if not os.path.isdir(src):
        return
    tcsh_dir = os.path.join(home, ".config", "tcsh")
    preserve_layers_from_symlink(home, "tcsh", CONFIG_LAYERS, "tcsh config")
    install_path(os.path.join(src, "global"), os.path.join(tcsh_dir, "global"), False)
    for name in SHARED_ENV_HELPERS:
        install_path(
            os.path.join(repo_dir, "envs", "bash", "global", "helpers", name),
            os.path.join(tcsh_dir, "global", "helpers", name),
            False,
        )
    install_path(os.path.join(src, "tcshrc"), os.path.join(tcsh_dir, "tcshrc"), False)
    _mirror_shared_prefix(home, ("tcsh",))
    for layer in CONFIG_LAYERS:
        ensure_dir(os.path.join(tcsh_dir, layer), "tcsh config layer")
    for entrypoint in TCSH_ENTRYPOINTS:
        dest = os.path.join(home, entrypoint)
        remove_if_exists(dest)
        # Relative, like the bash entrypoints: the link survives a moved HOME and
        # a snapshot archive (restore refuses absolute link targets).
        lns(os.path.join(".config", "tcsh", "tcshrc"), dest, verbose=True)
    for entrypoint in TCSH_ENTRYPOINTS_RETIRED:
        # Prune the retired LINK only. A regular ~/.cshrc is the user's file
        # (tcsh ignores it while ~/.tcshrc exists), and --no-backup must not
        # make deleting it permanent.
        dest = os.path.join(home, entrypoint)
        if os.path.islink(dest):
            os.unlink(dest)
    # Managed config is read-only; the five override layers stay writable.
    for managed in ("global", "tcshrc"):
        _seal_managed(os.path.join(tcsh_dir, managed))


def _install_env_zsh(repo_dir, home):
    """Install the zsh config layers and point ~/.zshrc / ~/.zprofile at them.

    global/ and site-functions/ are loadout-owned and synced with delete
    semantics; the five override layers are user-created and must survive a
    reinstall, so this cannot use the generic handler. _install_env_generic
    calls install_path() on the whole source dir, which syncs with delete=True
    -- that DELETED ~/.config/zsh/{corp,site,team,project,user} on every
    reinstall while the shipped zshrc went on sourcing them. Same failure the
    env-st and env-tcsh handlers exist to prevent.
    """
    src = os.path.join(repo_dir, "envs", "zsh")
    if not os.path.isdir(src):
        return
    zsh_dir = os.path.join(home, ".config", "zsh")
    preserve_layers_from_symlink(home, "zsh", CONFIG_LAYERS, "zsh config")
    install_path(os.path.join(src, "global"), os.path.join(zsh_dir, "global"), False)
    install_path(os.path.join(src, "site-functions"), os.path.join(zsh_dir, "site-functions"), False)
    install_path(os.path.join(src, "zshrc"), os.path.join(zsh_dir, "zshrc"), False)
    for layer in CONFIG_LAYERS:
        ensure_dir(os.path.join(zsh_dir, layer), "zsh config layer")
    # .zshenv is the one zsh reads for NON-interactive shells (a plain
    # `zsh script.zsh` reads it and nothing else), so a script gets PATH and
    # the exported environment. .zshrc is interactive-only and .zprofile is
    # login-only; linking just those two left scripts with no loadout env at
    # all. The entry point guards against the resulting double-source.
    for entrypoint in (".zshenv", ".zshrc", ".zprofile"):
        dest = os.path.join(home, entrypoint)
        remove_if_exists(dest)
        lns(os.path.join(".config", "zsh", "zshrc"), dest, verbose=True)
    # Managed config is read-only; the five override layers stay writable.
    for managed in ("global", "site-functions", "zshrc"):
        _seal_managed(os.path.join(zsh_dir, managed))


ENV_HANDLERS = {
    "env-bash": _install_env_bash,
    "env-nvim": _install_env_nvim,
    "env-vim": _install_env_vim,
    "env-tmux": _install_env_tmux,
    "env-editorconfig": _install_env_editorconfig,
    "env-pip": _install_env_pip,
    "env-starship": _install_env_starship,
    "env-helix": _install_env_helix,
    "env-st": _install_env_st,
    "env-tcsh": _install_env_tcsh,
    "env-zsh": _install_env_zsh,
    "env-xfce4-terminal": _install_env_xfce4_terminal,
    "env-btop": _install_env_btop,
}


# Order matters: bash first (sets up .bashrc symlinks), then everything else.
ENV_INSTALL_ORDER = (
    "env-bash",
    "env-nvim",
    "env-vim",
    "env-tmux",
    "env-editorconfig",
    "env-pip",
    "env-starship",
    "env-helix",
    "env-st",
    "env-tcsh",
    "env-zsh",
    "env-xfce4-terminal",
    "env-btop",
)

# Package names hardcoded as phase gates elsewhere in this file (per-phase
# selected-tools checks, _DEFERRED_BINARIES, dedicated runtime installers).
# A rename in packages.json would otherwise make the phase silently skip
# forever; _validate_registry_gates turns that into a loud startup error.
_HARDCODED_GATE_PKGS = frozenset(
    {
        "portable-python",
        "gobject-typelibs",
        "vim",
        "gvim",
        "mate-terminal",
        # "nvim-qt" deliberately excluded here (not a rename): pulled from the
        # registry 2026-08-30 -- see build/ADDING_BINARIES.md's "nvim-qt build
        # notes" -- because its libQt5Network.so.5 dependency needs OpenSSL 1.1,
        # absent on Arch/CachyOS. install_nvim_qt_runtime()'s own
        # `"nvim-qt" not in selected_tools` check already no-ops cleanly when
        # the package can never be selected, so this omission is deliberate,
        # not a gap -- re-add "nvim-qt" here when the package comes back.
        "treesitter-parsers",
        "nvim-plugin-stash",
        "env-nvim",
        "tmux",
    }
)


def _validate_registry_gates(registry):
    """Fail loud when a hardcoded gate package name is missing from the registry."""
    if not registry:
        return
    missing = sorted((_HARDCODED_GATE_PKGS | set(ENV_HANDLERS)) - set(registry))
    if missing:
        raise SystemExit(
            "packages.json is missing package name(s) hardcoded in loadout_main.py: "
            + ", ".join(missing)
            + " (renamed in the registry without updating the installer gates?)"
        )
    bad_relocation = []
    for pkg_name, entry in registry.items():
        has_token = "relocate_token" in entry
        has_root = "relocate_root" in entry
        if has_token != has_root:
            bad_relocation.append(f"{pkg_name}: relocate_token and relocate_root must be declared together")
            continue
        if not has_token:
            continue
        token = entry["relocate_token"]
        root = entry["relocate_root"]
        if not isinstance(token, str) or not token or not token.isascii():
            bad_relocation.append(f"{pkg_name}: relocate_token must be non-empty ASCII text")
        root_err = _relocate_root_error(root)
        if root_err:
            bad_relocation.append(f"{pkg_name}: {root_err}")
    if bad_relocation:
        raise SystemExit("Invalid runtime relocation metadata: " + "; ".join(bad_relocation))
    bad_prefer = []
    for pkg_name, entry in registry.items():
        prefs = entry.get("prefer")
        if prefs is None:
            continue
        if entry.get("kind") != "env" or not isinstance(prefs, list) or not prefs:
            bad_prefer.append(f"{pkg_name}: prefer requires kind='env' and a non-empty list")
            continue
        for pref in prefs:
            if not isinstance(pref, str) or not pref:
                bad_prefer.append(f"{pkg_name}: prefer entries must be non-empty strings")
                continue
            target = registry.get(pref)
            if target is None:
                bad_prefer.append(f"{pkg_name}: prefer -> {pref} is not in the registry")
            elif target.get("kind") in ("env", "group"):
                bad_prefer.append(f"{pkg_name}: prefer -> {pref} has kind '{target.get('kind')}'")
    if bad_prefer:
        raise SystemExit("Invalid prefer metadata: " + "; ".join(bad_prefer))


def _install_env_generic(pkg_name, pkg_entry, repo_dir, home):
    """Fallback installer for kind='env' entries that declare a simple
    source + install_to shape but have no custom handler in ENV_HANDLERS.

    Reuses install_path() (recursive copy for dirs, atomic copy for files). Lets
    new single-file or simple-tree env entries land without writing a
    bespoke handler each time. Custom handlers (env-bash, env-nvim, ...)
    still take precedence because the caller checks ENV_HANDLERS first.
    """
    source = pkg_entry.get("source", "")
    install_to = pkg_entry.get("install_to", "")
    if not source or not install_to:
        return False
    src = os.path.join(repo_dir, source)
    dest = os.path.expanduser(install_to)
    if dest.startswith("~"):
        dest = os.path.join(home, dest.lstrip("~/"))
    elif not os.path.isabs(dest):
        dest = os.path.join(home, dest)
    # Anchor ~/-prefixed installs to the install root (--dest-dir aware).
    home_real = os.path.realpath(home)
    expanded_home = os.path.expanduser("~")
    if dest.startswith(expanded_home + os.sep) and home_real != os.path.realpath(expanded_home):
        dest = home_real + dest[len(expanded_home) :]
    # Containment: this handler copies whatever the registry declares, so the
    # declaration must stay inside the repo (source) and the staged home
    # (dest). An absolute source discards repo_dir in the join above --
    # refuse rather than copy an arbitrary host file into a sealed config
    # path. Directory sources are refused too: syncing one from here would
    # endanger user layers; a directory source needs a custom handler.
    repo_real = os.path.realpath(repo_dir)
    src_real = os.path.realpath(src)
    if src_real != repo_real and not src_real.startswith(repo_real + os.sep):
        warn(f"env package '{pkg_name}': source {source!r} resolves outside the repo ({src_real}); refusing")
        return False
    if os.path.isdir(src) and not os.path.islink(src):
        warn(
            f"env package '{pkg_name}': directory source {source!r} needs a custom handler "
            "(generic copy would endanger user layers); refusing"
        )
        return False
    dest_real = os.path.realpath(dest)
    if dest_real != home_real and not dest_real.startswith(home_real + os.sep):
        warn(
            f"env package '{pkg_name}': install_to {install_to!r} resolves outside the target home ({dest_real}); refusing"
        )
        return False
    if not os.path.exists(src):
        warn(f"env package '{pkg_name}': source not found at {src}")
        return False
    print(f"  Installing env: {pkg_name} ({source} -> {install_to})")
    install_path(src, dest, links_mode=False)
    # Generic env packages are managed config: read-only so an edit cannot be
    # silently lost to the next install. A package that needs app-rewritten or
    # user-editable files needs a custom handler (see env-xfce4-terminal).
    _seal_managed(dest)
    return True


def install_copy_mode(repo_dir, home, selected_pkgs=None, registry=None):
    """Install env-kind packages.

    Registered handlers (ENV_INSTALL_ORDER) run first, in that fixed order.
    Then any selected env package not in ENV_INSTALL_ORDER falls through to
    the generic source/install_to copy fallback.

    When selected_pkgs is None, install every env that has a Linux handler.
    """
    for pkg_name in ENV_INSTALL_ORDER:
        if selected_pkgs is not None and pkg_name not in selected_pkgs:
            continue
        ENV_HANDLERS[pkg_name](repo_dir, home)
        record_result(pkg_name, "OK", "")

    if selected_pkgs is None or registry is None:
        return
    handled = set(ENV_INSTALL_ORDER)
    for pkg_name in sorted(selected_pkgs):
        if pkg_name in handled:
            continue
        entry = registry.get(pkg_name) or {}
        if entry.get("kind") != "env":
            continue
        if _install_env_generic(pkg_name, entry, repo_dir, home):
            handled.add(pkg_name)
            record_result(pkg_name, "OK", "")
        else:
            # A selected package that installed nothing must not exit 0.
            record_result(pkg_name, "FAIL", "not installed: refused or no usable source")


def run_post_install_hooks(hooks, repo_dir, home, args, backup_dir, install_root=None):
    for hook in hooks:
        print(f"Running post-install hook: {hook}")
        env = os.environ.copy()
        env.update(
            {
                "LOADOUT_REPO": repo_dir,
                "LOADOUT_HOME": home,
                "LOADOUT_BACKUP_DIR": backup_dir,
                "LOADOUT_NO_BACKUP": "1" if args.no_backup else "0",
                "LOADOUT_DEST_DIR": install_root or home,
            }
        )
        run([hook], env=env)


def run_layer_install_scripts(home):
    ran = []
    for layer in CONFIG_LAYERS:
        install_script = os.path.join(home, ".config", "bash", layer, "install.sh")
        if os.path.isfile(install_script) and os.access(install_script, os.R_OK):
            print(f"Sourcing '{install_script}' ...")
            run(["/bin/bash", "-c", 'source "$1"', "/bin/bash", install_script])
            ran.append(layer)
    if ran:
        record_result("layer install scripts", "OK", "ran: {}".format(", ".join(ran)))
    else:
        record_result("layer install scripts", "SKIP", "no layer install.sh present")


def _comma_wrap(s, width):
    """Wrap comma-separated groups so each non-last line ends with ','."""
    items = [g.strip() for g in s.split(",") if g.strip()]
    if not items:
        return [s] if s else [""]
    lines = []
    current = []
    for idx, item in enumerate(items):
        is_last = idx == len(items) - 1
        candidate = ", ".join(current + [item]) + ("," if not is_last else "")
        if not current or len(candidate) <= width:
            current.append(item)
        else:
            lines.append(", ".join(current) + ",")
            current = [item]
    if current:
        lines.append(", ".join(current))
    return lines or [""]


def _word_wrap(s, width):
    """Word-wrap s to width; long words are never split."""
    if not s or width <= 0:
        return [s or ""]
    words = s.split()
    if not words:
        return [""]
    lines, cur = [], words[0]
    for word in words[1:]:
        if len(cur) + 1 + len(word) <= width:
            cur += " " + word
        else:
            lines.append(cur)
            cur = word
    lines.append(cur)
    return lines


def _list_table(rows, columns):
    """Render rows as a table (rich when available, plain otherwise).

    rows: list of tuples matching `columns` order.
    columns: list of dicts: {"name", "style", "max_width", "no_wrap", "ratio",
                              "min_width", "wrap"}.
    Columns with "wrap": "comma" or "wrap": "word" are treated as elastic:
    their widths are jointly optimised to minimise total output lines.
    Content wraps (never truncates); GROUPS column breaks only at commas.
    """
    import shutil

    if not rows:
        print("(no rows)")
        return

    n = len(columns)
    sep = 2
    term_cols = shutil.get_terminal_size(fallback=(160, 24)).columns

    # -- Width computation --------------------------------------------------
    # Fixed cols: natural width (capped by max_width when set).
    # Elastic cols: those with a "wrap" key -- share remaining terminal space.
    elastic_indices = [i for i, c in enumerate(columns) if c.get("wrap")]
    fixed_indices = [i for i in range(n) if i not in elastic_indices]

    fixed_widths = {}
    for i in fixed_indices:
        col = columns[i]
        w = max(len(col["name"]), *(len(str(r[i])) for r in rows))
        if col.get("max_width"):
            w = min(w, col["max_width"])
        fixed_widths[i] = w

    # Total chars consumed by fixed columns and all separators.
    fixed_total = sum(fixed_widths.values()) + sep * (n - 1)
    available = term_cols - fixed_total  # shared among elastic cols (no extra sep: already counted)

    # Optimise elastic col widths by minimising total output lines.
    #
    # Search bounds (content-derived, not terminal-derived):
    #   min_g  = longest single group item -- a group that won't fit in less
    #   max_g  = longest full groups string -- beyond this GROUPS never wraps,
    #            only DESCRIPTION gets squeezed; no benefit to going wider
    # Stop early once total_lines stops improving.
    if len(elastic_indices) == 2:
        gi, di = elastic_indices
        g_fn = _comma_wrap if columns[gi].get("wrap") == "comma" else _word_wrap
        d_fn = _word_wrap

        min_g = max(
            max(
                (max((len(x.strip()) for x in str(r[gi]).split(",") if x.strip()), default=1) for r in rows), default=8
            ),
            len(columns[gi]["name"]),
        )
        min_d = max(columns[di].get("min_width", 20), len(columns[di]["name"]))
        # Natural ceiling: widest groups string -- no wrap savings beyond this
        natural_g = max((len(str(r[gi])) for r in rows), default=min_g)
        max_g = min(natural_g, available - min_d)

        best_g, best_lines = min_g, float("inf")
        for w_g in range(min_g, max(max_g + 1, min_g + 1)):
            w_d = available - w_g
            if w_d < min_d:
                break
            total = sum(max(len(g_fn(str(r[gi]), w_g)), len(d_fn(str(r[di]), w_d))) for r in rows)
            if total < best_lines:
                best_lines, best_g = total, w_g
            elif total > best_lines:
                break  # past the minimum; further widening only hurts

        elastic_widths = {gi: best_g, di: available - best_g}
        wrap_fns = {gi: g_fn, di: d_fn}

    elif len(elastic_indices) == 1:
        (ei,) = elastic_indices
        elastic_widths = {ei: max(available, len(columns[ei]["name"]))}
        wrap_fns = {ei: (_comma_wrap if columns[ei].get("wrap") == "comma" else _word_wrap)}

    else:
        # No elastic cols: fixed widths only.
        elastic_widths = {}
        wrap_fns = {}

    widths = {i: fixed_widths.get(i, elastic_widths.get(i, 0)) for i in range(n)}

    # -- Pre-wrap all cells -------------------------------------------------
    # Each cell becomes a list of lines.
    def _cell_lines(r, i):
        s = str(r[i])
        if i in wrap_fns:
            return wrap_fns[i](s, widths[i])
        return [s]

    # -- Render ------------------------------------------------------------
    if _RICH and _console is not None:
        t = _RichTable(
            box=None,
            show_header=True,
            header_style="bold",
            pad_edge=False,
            show_edge=False,
            expand=False,
            padding=(0, 1),
            collapse_padding=True,
        )
        for i, col in enumerate(columns):
            t.add_column(
                col["name"],
                style=col.get("style", ""),
                no_wrap=True,
                min_width=widths[i],
                max_width=widths[i],
                overflow="fold",
            )
        for r in rows:
            cells = ["\n".join(_cell_lines(r, i)) for i in range(n)]
            t.add_row(*cells)
        _console.print(t)
        return

    # Plain fallback.
    header = "  ".join("{:<{}}".format(columns[i]["name"], widths[i]) for i in range(n))
    rule = "  ".join("-" * widths[i] for i in range(n))
    print(header)
    print(rule)
    for r in rows:
        cell_lines = [_cell_lines(r, i) for i in range(n)]
        row_h = max(len(cl) for cl in cell_lines)
        for k in range(row_h):
            parts = []
            for i in range(n):
                line = cell_lines[i][k] if k < len(cell_lines[i]) else ""
                parts.append("{:<{}}".format(line, widths[i]))
            print("  ".join(parts))


def _matches_name_filters(name, patterns):
    """Return whether *name* matches any case-insensitive list filter."""
    lowered_name = name.lower()
    return not patterns or any(pattern.lower() in lowered_name for pattern in patterns)


def _direct_pkg_groups(registry):
    """Map member name -> sorted registry @groups that name it directly.

    Direct membership only, matching cmd_describe's 'groups:' line. Groups may
    themselves be members of other groups (e.g. @editor-cli in @editor-suite).
    """
    pkg_groups = {}
    for gname, gentry in registry.items():
        if gentry.get("kind") != "group":
            continue
        for m in gentry.get("members", []):
            pkg_groups.setdefault(m, []).append(gname)
    return pkg_groups


def _synthetic_pkg_groups(registry):
    """Map package name -> sorted synthetic @groups (@shared, @all, ...) holding it.

    The synthetic groups expand at runtime; each is expanded once per call.
    Their members are leaf packages only, so group entries never appear here.
    """
    syn_groups = {}
    for gname in _SYNTHETIC_GROUPS:
        members = expand_groups([gname], registry)
        if gname == "@envs":
            # @envs installs env-bash's recommends as well (env-starship
            # rides along -- see expand_groups): search/list membership must
            # show the ride-along, not just the three charter bundles.
            members = walk_recommends(members, registry)
        for member in members:
            syn_groups.setdefault(member, []).append(gname)
    return syn_groups


def cmd_list(args, registry):
    """Print package or group table, optionally filtered by name."""
    patterns = getattr(args, "patterns", ())
    if args.list_groups:
        rows = []
        for n in sorted(registry):
            if not n.startswith("@"):
                continue
            if not _matches_name_filters(n, patterns):
                continue
            entry = registry[n]
            members = entry.get("members", [])
            rows.append((n, str(len(members)), entry.get("description", "")))
        for n, desc in _SYNTHETIC_GROUPS.items():
            if not _matches_name_filters(n, patterns):
                continue
            rows.append((n, str(len(expand_groups([n], registry))), desc + " (synthetic)"))
        rows.sort(key=lambda r: r[0])
        _list_table(
            rows,
            [
                {"name": "GROUP", "style": "bold cyan"},
                {"name": "MEMBERS"},
                {"name": "DESCRIPTION"},
            ],
        )
        return 0
    tag = args.tag
    # Reverse map: pkg name -> sorted list of @groups that directly name it
    # (matches cmd_describe's 'groups:' line).
    pkg_groups = _direct_pkg_groups(registry)
    rows = []
    for n in sorted(registry):
        entry = registry[n]
        if entry.get("kind") == "group":
            continue
        if not _matches_name_filters(n, patterns):
            continue
        if tag is not None and tag not in entry.get("tags", []):
            continue
        rows.append(
            (
                n,
                entry.get("kind", ""),
                entry.get("version", ""),
                ", ".join(sorted(pkg_groups.get(n, []))),
                entry.get("description", ""),
            )
        )
    _list_table(
        rows,
        [
            {"name": "PACKAGE", "style": "bold cyan"},
            {"name": "KIND"},
            {"name": "VERSION"},
            {"name": "GROUPS", "wrap": "comma"},
            {"name": "DESCRIPTION", "wrap": "word", "min_width": 30},
        ],
    )
    return 0


def cmd_describe(args, registry):
    """Print full metadata for a package or @group."""
    if not args.positional:
        eprint("Usage: loadout info <package-or-@group>")
        return 1
    name = args.positional[0]
    if name in _SYNTHETIC_GROUPS:
        members = sorted(expand_groups([name], registry))
        print(name)
        print("=" * len(name))
        print("kind:        group (synthetic)")
        print(f"description: {_SYNTHETIC_GROUPS[name]}")
        print(f"members ({len(members)}):")
        for m in members:
            print(f"  - {m}")
        return 0
    entry = registry.get(name)
    if entry is None:
        eprint(f"Unknown package: {name}")
        return 1
    print(f"{name}")
    print("=" * len(name))
    print("kind:        {}".format(entry.get("kind", "(missing)")))
    if entry.get("kind") == "group":
        print("description: {}".format(entry.get("description", "")))
        members = entry.get("members", [])
        print(f"members ({len(members)}):")
        for m in members:
            print(f"  - {m}")
        return 0
    print("version:     {}".format(entry.get("version", "")))
    print("platforms:   {}".format(", ".join(entry.get("platforms", ["linux"]))))
    # A disabled package is out of service: say so, and why, before anything
    # else -- an operator who asks about it must not have to read the
    # registry to learn it cannot be installed.
    disabled = disabled_packages(registry)
    if name in disabled:
        explicit = entry.get("disabled")
        state = "DISABLED" if explicit else "DISABLED (cascade)"
        print(f"status:      {state}")
        print(f"reason:      {disabled[name]}")
    if entry.get("tags"):
        print("tags:        {}".format(", ".join(entry["tags"])))
    print("description: {}".format(entry.get("description", "")))
    if entry.get("depends"):
        print("depends:     {}".format(", ".join(entry["depends"])))
    if entry.get("recommends"):
        print("recommends:  {}".format(", ".join(entry["recommends"])))
    if entry.get("kind") == "python-suite":
        repo_dir = os.path.dirname(os.path.abspath(__file__))
        lock_path = os.path.join(repo_dir, entry.get("lock", ""))
        if os.path.isfile(lock_path):
            meta = _suite_lock_meta(lock_path)
            pins = 0
            with open(lock_path, encoding="utf-8") as fh:
                pins = sum(1 for line in fh if "--hash=sha256:" in line)
            tops = 0
            requirements = os.path.join(repo_dir, entry.get("requirements", ""))
            if os.path.isfile(requirements):
                with open(requirements, encoding="utf-8") as fh:
                    tops = sum(1 for line in fh if line.strip() and not line.lstrip().startswith("#"))
            print(f"lock:        {meta.get('version', '')}")
            print(f"abi:         {meta.get('abi', '')}")
            print(f"pins:        {pins}")
            print(f"tops:        {tops}")
            wheels_dir = os.path.join(repo_dir, entry.get("wheels_dir", ""))
            if os.path.isdir(wheels_dir):
                size = sum(
                    os.path.getsize(os.path.join(root, name))
                    for root, _dirs, names in os.walk(wheels_dir)
                    for name in names
                )
                print(f"wheelhouse:  {size / 1024 / 1024:.1f} MiB")
        dest = _resolve_install_to(_SUITE_INSTALL_TO, _resolve_home(None))
        stamp_path = _suite_stamp_path(dest)
        if os.path.isfile(stamp_path):
            try:
                with open(stamp_path, encoding="utf-8") as fh:
                    stamp = json.load(fh)
                print(f"installed:   {stamp.get('python', '')} ({stamp.get('abi', '')})")
            except OSError, ValueError:
                print("installed:   (unreadable stamp)")
        else:
            print("installed:   (not installed for this user)")
    for fkey in (
        "bins",
        "libs",
        "wheels",
        "typelibs",
        "uv_tool",
        "uv_tools",
        "uv_extras",
        "archive",
        "archive_name",
        "source",
        "install_to",
        "sentinel",
        "chmod_sentinel",
        "remove_before_extract",
        "relocate_token",
        "relocate_root",
        "missing_hint",
    ):
        if fkey in entry:
            v = entry[fkey]
            if isinstance(v, list):
                if v:
                    print("{:12} {}".format(fkey + ":", ", ".join(str(x) for x in v)))
            else:
                print("{:12} {}".format(fkey + ":", v))
    # Reverse deps
    rdeps = [n for n, e in registry.items() if name in e.get("depends", []) or name in e.get("recommends", [])]
    if rdeps:
        print("rdeps:       {}".format(", ".join(sorted(rdeps))))
    # Group memberships
    groups = [n for n, e in registry.items() if e.get("kind") == "group" and name in e.get("members", [])]
    if groups:
        print("groups:      {}".format(", ".join(sorted(groups))))
    return 0


def _print_resolved(selected, registry):
    """Print a resolved selection: sentinel line, count header, by-kind groups.

    Split out of cmd_resolve so an `install --dry-run` can print the SAME
    listing from the set it already resolved, instead of resolving a second
    time -- a second resolution would repeat the policy note and any
    expansion warning.
    """
    if selected is None:
        print("(empty registry; resolver returned None -> install-everything sentinel)")
        return
    print(f"Resolved {len(selected)} packages:")
    by_kind = {}
    for n in sorted(selected):
        k = registry.get(n, {}).get("kind", "?")
        by_kind.setdefault(k, []).append(n)
    for k in sorted(by_kind):
        pkgs = by_kind[k]
        print("  [{}] ({}): {}".format(k, len(pkgs), ", ".join(pkgs)))


def cmd_resolve(args, registry):
    """Resolve selection (treating positional args as --add) and print sorted set."""
    if args.positional and not args.only and not args.add:
        args.add = ",".join(args.positional)
    try:
        selected = resolve_tool_selection(args, registry, exclude=_exclusion_policy())
    except ResolverError as _err:
        eprint(f"Resolver error: {_err}")
        return 1
    _print_resolved(selected, registry)
    return 0


# --- system-newer report (doctor, read-only) -----------------------------------
#
# Phase 4 of the system-package-precedence methodology: report-only. Installing
# a payload binary into ~/.local/bin shadows any same-named system binary that
# sorts later on PATH -- including when the system copy is NEWER. This section
# lists payload bins for which a newer system copy exists. It never changes
# install behavior and never fails doctor: unparseable versions on either side
# are silently skipped, i.e. fail closed toward installing.
#
# Probe flags are intentionally (--version, -V) only: -v means "verbose" or
# "vi mode" for several tools and can hang or spew. Detection is PATH-based
# and fully offline. Loadout-managed bin dirs are excluded by realpath, so the
# installer never compares the payload against itself.

_SYSTEM_VERSION_FLAGS = ("--version", "-V")
_SYSTEM_PROBE_TIMEOUT = 4
# Bins whose version probe would START the program instead of printing a
# version. `wish` (the shipped Tk shell) treats both flags as a script name and
# enters Tk's event loop, so on a desktop host `loadout doctor` opened a real
# wish window for the whole timeout -- twice, once per flag (observed
# 2026-11-09: two ~4 s windows). tests/prebuilt-binaries excludes the same
# binary for the same reason; any other interactive-Tk entry belongs here too.
# (The probe also strips DISPLAY below, so this is belt-and-braces for the one
# binary verified to enter an event loop: gtkwave prints its usage for both
# flags and xschem prints a version, so neither belongs here.)
_SYSTEM_PROBE_SKIP = {"wish": "interactive Tk shell: neither flag is a version flag"}
_VERSION_TOKEN = re.compile(r"(\d+(?:\.\d+)+|\d+)")


def _ver_tuple(text):
    """First version-like token in text as an int tuple, else None.

    A match preceded by a letter is skipped (so the "64" in "base64" never
    parses as a version), except after "v"/"V" ("v1.2.3" is a version).
    """
    if not text:
        return None
    for m in _VERSION_TOKEN.finditer(str(text)):
        prev = text[m.start() - 1] if m.start() > 0 else ""
        if prev.isalpha() and prev not in ("v", "V"):
            continue
        return tuple(int(p) for p in m.group(1).split("."))
    return None


def _ver_cmp(a, b):
    """Compare int version tuples with zero-padding; returns -1, 0 or 1."""
    n = max(len(a), len(b))
    pa = a + (0,) * (n - len(a))
    pb = b + (0,) * (n - len(b))
    return (pa > pb) - (pa < pb)


def _default_loadout_bin_dirs():
    """Realpaths of every dir this installer manages (never system candidates).

    Covers the legacy HOME tree (~/.local/bin), the built-in XDG root
    ($XDG_DATA_HOME/loadout), a configured/flag root, the shared prefix, and
    each tree's prefer/ shim dir.
    """
    dirs = {os.path.realpath(os.path.join(os.path.expanduser("~"), ".local", "bin"))}
    shared = os.environ.get("LOADOUT_CFG_SHARED_PREFIX", "").strip()
    for root in (_resolve_home(None), os.path.expanduser(shared)):
        if not root:
            continue
        local = _local_root(root)
        dirs.add(os.path.realpath(os.path.join(local, "bin")))
        dirs.add(os.path.realpath(os.path.join(local, "prefer")))
    return dirs


def _find_system_bin(name, path_str, skip_dirs):
    """First PATH copy of name outside skip_dirs, else None.

    skip_dirs holds dir realpaths; the candidate file's own realpath is
    checked too, so a symlink in /usr/bin pointing back into ~/.local/bin
    does not count as a system copy.
    """
    for d in path_str.split(os.pathsep):
        if not d:
            continue
        try:
            if os.path.realpath(d) in skip_dirs:
                continue
            cand = os.path.join(d, name)
            if not (os.path.isfile(cand) and os.access(cand, os.X_OK)):
                continue
            if os.path.dirname(os.path.realpath(cand)) in skip_dirs:
                continue
        except OSError:
            continue
        return cand
    return None


def _probe_bin_version(path):
    """Version tuple from `<bin> --version|-V` (stdout or stderr), else None.

    The probe runs WITHOUT DISPLAY/WAYLAND_DISPLAY. A GUI binary whose flags
    are not version flags can otherwise start its event loop and put a real
    window on the user's desktop for the whole timeout (observed 2026-11-09:
    `loadout doctor` opened two 4 s Tk `wish` windows, one per flag). Headless,
    such a binary fails instantly with "no display name", which is the
    no-version answer this function already handles; a CLI tool is unaffected.
    """
    env = os.environ.copy()
    for var in ("DISPLAY", "WAYLAND_DISPLAY"):
        env.pop(var, None)
    for flag in _SYSTEM_VERSION_FLAGS:
        try:
            proc = subprocess.run(
                [path, flag],
                capture_output=True,
                text=True,
                errors="replace",
                timeout=_SYSTEM_PROBE_TIMEOUT,
                env=env,
            )
        except OSError, subprocess.SubprocessError:
            continue
        text = (proc.stdout or "").strip() or (proc.stderr or "").strip()
        if not text:
            continue
        ver = _ver_tuple(text.splitlines()[0])
        if ver is not None:
            return ver
    return None


def _system_newer_rows(registry, path_str=None, loadout_dirs=None):
    """Rows (pkg, bin, payload_ver, sys_path, sys_ver, standing) where a newer
    system copy of a payload bin exists. Read-only; unparseable versions on
    either side are skipped. `standing` is payload-wins (loadout bin dir sorts
    first on PATH, so installing shadows the system copy), system-wins, or
    off-path (loadout bin dir not on PATH at all).
    """
    if path_str is None:
        path_str = os.environ.get("PATH", "")
    if loadout_dirs is None:
        loadout_dirs = _default_loadout_bin_dirs()
    path_dirs = []
    for d in path_str.split(os.pathsep):
        if not d:
            continue
        try:
            path_dirs.append(os.path.realpath(d))
        except OSError:
            continue
    rows = []
    for pkg in sorted(registry):
        entry = registry[pkg]
        payload_ver = _ver_tuple(entry.get("version", ""))
        if payload_ver is None or not entry.get("bins"):
            continue
        for b in entry["bins"]:
            if b in _SYSTEM_PROBE_SKIP:
                continue
            sys_path = _find_system_bin(b, path_str, loadout_dirs)
            if sys_path is None:
                continue
            sys_ver = _probe_bin_version(sys_path)
            if sys_ver is None or _ver_cmp(sys_ver, payload_ver) <= 0:
                continue
            # The PATH directory holding the copy, not its symlink target's dir:
            # a link into a dir off PATH (alternatives, /usr/local/bin -> /opt)
            # is still found through this PATH entry, which path_dirs holds.
            sys_dir = os.path.realpath(os.path.dirname(sys_path))
            # Earliest EL-managed dir on PATH decides the standing; set iteration
            # order would otherwise pick an arbitrary one when several are known.
            el_positions = [(i, d) for i, d in enumerate(path_dirs) if d in loadout_dirs]
            if not el_positions:
                standing = "off-path"
            elif el_positions[0][0] < path_dirs.index(sys_dir):
                standing = "payload-wins"
            else:
                standing = "system-wins"
            rows.append((pkg, b, entry["version"], sys_path, ".".join(map(str, sys_ver)), standing))
    return rows


def _stale_tmux_autosave_refs(user_home):
    """User units/drop-ins still pointing persist-autosave at ~/.tmux/plugins."""
    root = os.path.join(user_home, ".config", "systemd", "user")
    hits = []
    # Stock TPM legitimately uses ~/.tmux/plugins; only flag the reference when
    # the loadout's XDG tree is actually present (env-tmux installed).
    if not os.path.isdir(os.path.join(user_home, ".config", "tmux", "plugins")):
        return hits
    if not os.path.isdir(root):
        return hits
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames):
            if not (name.endswith(".service") or name.endswith(".conf")):
                continue
            path = os.path.join(dirpath, name)
            try:
                with open(path, encoding="utf-8", errors="replace") as fh:
                    for lineno, line in enumerate(fh, 1):
                        text = line.strip()
                        if not (text.startswith("ExecStart=") or text.startswith("Environment=")):
                            continue
                        if ".tmux/plugins" not in text:
                            continue
                        hits.append((path, lineno, text))
            except OSError:
                continue
    return hits


def _resolve_interactive_shell(value, shared_prefix, path):
    """Python mirror of loadout_resolve_interactive_shell (envs/bash/functions.sh).

    Returns (resolved, source) for a LOADOUT_CFG_INTERACTIVE_SHELL value, or
    None. resolved is the absolute path; source says where it matched:
    "absolute" (the value itself), "prefix" (<shared_prefix>/bin) or "path" (an
    entry of `path`, the directory of resolved). Empty or whitespace-bearing
    values and relative paths with a slash never resolve; a bare name is looked
    up in <shared_prefix>/bin, then in the absolute entries of `path` (relative
    and empty entries are skipped).
    """

    def _runnable(candidate):
        return os.path.isfile(candidate) and os.access(candidate, os.X_OK)

    if not value or any(ch.isspace() for ch in value):
        return None
    if value.startswith("/"):
        return (value, "absolute") if _runnable(value) else None
    if "/" in value:
        return None
    candidate = os.path.join(shared_prefix, "bin", value)
    if _runnable(candidate):
        return candidate, "prefix"
    for entry in (path or "").split(":"):
        if not entry.startswith("/"):
            continue
        candidate = f"{entry}/{value}"
        if _runnable(candidate):
            return candidate, "path"
    return None


def _shell_family(path):
    """Return "bash", "zsh" or "tcsh" (csh maps to tcsh) for a shell path, else None.

    The path's own basename is tried first, then the realpath's, so a link named
    `mysh` pointing at a file named `bash` is bash.
    """
    for candidate in (path, os.path.realpath(path)):
        base = os.path.basename(candidate)
        if base == "csh":
            base = "tcsh"
        if base in ("bash", "zsh", "tcsh"):
            return base
    return None


_SHELL_FAMILY_CONFIG = {"bash": "config.sh", "zsh": "config.zsh", "tcsh": "config.csh"}
_CSH_UNSAFE_CHARS = re.compile(r"[^-A-Za-z0-9_./+@%,:=]")


def _shell_config_roots(family, user_home, environ):
    """Config roots for a shell family: ~/.config/<family> plus $<FAMILY>_CONFIG_DIR.

    The variable was renamed from `<FAMILY>_CONFIG_ROOT_DIR` on 2026-11-09 (one
    consumer, migrated in the same change), so only the new spelling is read:
    a stale export must not silently look authoritative while the rcfiles
    resolve their own default.
    """
    roots, seen = [], set()
    candidates = [os.path.join(user_home, ".config", family)]
    extra = environ.get(f"{family.upper()}_CONFIG_DIR")
    if extra:
        candidates.append(extra)
    for root in candidates:
        real = os.path.realpath(root)
        if real not in seen:
            seen.add(real)
            roots.append(root)
    return roots


def _shell_layer_files(family, user_home, environ):
    """Yield every existing corp..user layer config file of a family, across its roots."""
    for root in _shell_config_roots(family, user_home, environ):
        for layer in CONFIG_LAYERS:
            path = os.path.join(root, layer, _SHELL_FAMILY_CONFIG[family])
            if os.path.isfile(path):
                yield path


def _read_lines(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read().splitlines()
    except OSError:
        return []


def _doctor_shell_audit(user_home, environ, passwd_shell=None):
    """Read-only report on the interactive-shell setting. Returns the finding count.

    Informational only -- findings never change doctor's exit status. passwd_shell
    overrides the account's login shell (tests).
    """
    findings = 0
    print("Interactive shell:")
    if passwd_shell is None:
        try:
            passwd_shell = pwd.getpwuid(os.getuid()).pw_shell or "unknown"
        except KeyError:
            passwd_shell = "unknown"
    pw_family = _shell_family(passwd_shell) if passwd_shell != "unknown" else None

    def _env_installed(family):
        roots = _shell_config_roots(family, user_home, environ)
        return os.path.isdir(os.path.join(roots[0], "global"))

    el_rc = bool(pw_family) and _env_installed(pw_family)
    print(f"  passwd shell: {passwd_shell} (EL rc: {'yes' if el_rc else 'no'})")

    for family in _SHELL_FAMILY_CONFIG:
        for path in _shell_layer_files(family, user_home, environ):
            for lineno, line in enumerate(_read_lines(path), 1):
                for name, replacement in RETIRED_SHELL_SETTINGS.items():
                    if re.search(rf"(?<![A-Za-z0-9_]){name}(?![A-Za-z0-9_])", line):
                        print(f"  retired setting {name} in {path}:{lineno} -> {replacement}")
                        findings += 1

    value = environ.get("LOADOUT_CFG_INTERACTIVE_SHELL", "")
    if not value:
        return findings

    prefix = environ.get("LOADOUT_CFG_SHARED_PREFIX") or os.path.join(user_home, ".local/share/loadout")
    match = _resolve_interactive_shell(value, prefix, environ.get("PATH", ""))
    if match is None:
        print(f"  LOADOUT_CFG_INTERACTIVE_SHELL={value} does not resolve to an executable; the shells ignore it")
        findings += 1
    else:
        resolved, source = match
        print(f"  LOADOUT_CFG_INTERACTIVE_SHELL={value} -> {resolved}")
        if source == "path":
            # A note, not a finding: doctor searched its own (finished) PATH,
            # which may hold directories the rc files added after the switch.
            print(
                f"    found via PATH entry {os.path.dirname(resolved)}; the switch searches the PATH your"
                " session starts with, so use an absolute path if your config adds that directory"
            )
        base = os.path.basename(resolved)
        flags = ["-f"] if base in ("zsh", "tcsh", "csh") else ["--no-config"] if base == "fish" else []
        try:
            ok = (
                subprocess.run(
                    [resolved, *flags, "-c", ":"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=10,
                ).returncode
                == 0
            )
        except OSError, subprocess.SubprocessError:
            ok = False
        if not ok:
            print(
                f"  LOADOUT_CFG_INTERACTIVE_SHELL={value} resolves to {resolved} but does not run on this host;"
                " the shells silently stay put"
            )
            findings += 1
        target_family = _shell_family(resolved)
        if target_family and not _env_installed(target_family):
            print(f"  env-{target_family} is not installed; the {target_family} you switch to has no EL rc")
            findings += 1
        if pw_family == "tcsh" and (_CSH_UNSAFE_CHARS.search(value) or _CSH_UNSAFE_CHARS.search(resolved)):
            print(
                f"  csh/tcsh cannot use LOADOUT_CFG_INTERACTIVE_SHELL={value}: a character outside"
                " [-A-Za-z0-9_./+@%,:=] in the value or the resolved path makes tcsh ignore it"
            )
            findings += 1

    if pw_family:
        families = {"bash": ["bash"], "zsh": ["bash", "zsh"], "tcsh": ["tcsh"]}[pw_family]
        pattern = re.compile(r"(?<![A-Za-z0-9_])LOADOUT_CFG_INTERACTIVE_SHELL(?![A-Za-z0-9_])")
        is_set = any(
            pattern.search(line) and not line.lstrip().startswith("#")
            for family in families
            for path in _shell_layer_files(family, user_home, environ)
            for line in _read_lines(path)
        )
        if not is_set:
            print(
                f"  LOADOUT_CFG_INTERACTIVE_SHELL is not set in the {pw_family} layers;"
                " your login shell will not honor the environment value"
            )
            findings += 1
    return findings


def _doctor_exclusions(registry, install_root):
    """Read-only report on the persistent `exclude` policy.

    A policy that silently drops packages is invisible: nothing on the command
    line names the package the user is missing. So doctor prints the policy
    (labelled per source), expands each token, and flags binaries still present
    under the tree from an install made before the policy existed.

    Informational only, like the layout audit: a stale token prints its own
    error line and the rest of the report continues. Never changes doctor's
    exit status, and never raises on a bad config.
    """
    policy = _exclusion_policy()
    if not policy:
        return
    print("Exclusions ({}):".format(", ".join(source for source, _ in policy)))
    bin_dir = os.path.join(_local_root(install_root), "bin")
    for source, tokens in policy:
        # Expand per token, not per source: one retired group must not hide the
        # packages named on the tokens after it. A token that cannot resolve is
        # reported here rather than handed to expand_groups, whose only signal
        # is a source-less stderr warning -- the section would otherwise print
        # nothing for a dead name. Retired groups DO reach expand_groups: their
        # own multi-line error is the useful text.
        names = set()
        for token in _expand_glob_names(tokens, registry):
            if token not in registry and token not in _RETIRED_GROUPS and token not in _SYNTHETIC_GROUPS:
                print(f"  {token}: invalid (unknown package or group)")
                continue
            try:
                names |= expand_groups([token], registry, _stack=(source,))
            except ResolverError as exc:
                print(f"  {token}: invalid ({exc})")
        for name in sorted(names):
            bins = registry.get(name, {}).get("bins") or []
            leftover = [path for path in (os.path.join(bin_dir, b) for b in bins) if os.path.isfile(path)]
            line = f"  {name}: excluded by policy"
            if leftover:
                line += "; still installed: {}".format(", ".join(leftover))
            print(line)
    print()


def _doctor_layout_audit(repo_dir, registry, install_root, user_home):
    """Read-only report: install layout, legacy copies, prefer shims, PATH shadows.

    Informational only -- findings never change doctor's exit status. Catches the
    class of bug where EL binaries silently outrank system ones from a directory
    the user forgot about.
    """
    findings = 0
    prefix = _local_root(install_root)
    if _is_home_root(install_root):
        mode = "legacy HOME ($HOME/.local)"
    elif _config_dest_dir():
        mode = "configured (config.toml dest_dir)"
    else:
        mode = "XDG default ($XDG_DATA_HOME/loadout)"
    print("Install layout:")
    print(f"  root:         {install_root}")
    print(f"  mode:         {mode}")
    print(f"  shared tree:  {prefix}")
    print(f"  user HOME:    {user_home}")

    managed = set()
    for entry in registry.values():
        managed.update(entry.get("bins", []) or [])

    prefer_dir = os.path.join(prefix, "prefer")
    shims = []
    if os.path.isdir(prefer_dir):
        for name in sorted(os.listdir(prefer_dir)):
            path = os.path.join(prefer_dir, name)
            if os.path.islink(path) or not os.path.isfile(path):
                continue
            try:
                with open(path, encoding="utf-8", errors="replace") as fh:
                    if PREFER_SHIM_MARKER not in fh.read(256):
                        continue
            except OSError:
                continue
            target = os.path.join(prefix, "bin", name)
            shims.append((name, target, os.path.isfile(target) and os.access(target, os.X_OK)))
    if shims:
        print(f"  prefer shims ({len(shims)}):")
        for name, target, ok in shims:
            suffix = "" if ok else "  [TARGET MISSING]"
            print(f"    {name} -> {target}{suffix}")
            if not ok:
                findings += 1

    legacy_bin = os.path.join(user_home, ".local", "bin")
    current_bin = os.path.join(prefix, "bin")
    legacy_copies = []
    if os.path.realpath(legacy_bin) != os.path.realpath(current_bin) and os.path.isdir(legacy_bin):
        legacy_copies = sorted(
            n for n in os.listdir(legacy_bin) if n in managed and os.path.isfile(os.path.join(legacy_bin, n))
        )
    if legacy_copies:
        shown = ", ".join(legacy_copies[:8])
        if len(legacy_copies) > 8:
            shown += f" ... (+{len(legacy_copies) - 8})"
        print(f"  legacy EL copies in ~/.local/bin ({len(legacy_copies)}): {shown}")
        print("    these win on PATH until pruned; see docs/INSTALLATION.md 'Migrating an existing install'")
        findings += len(legacy_copies)

    stale_autosave = _stale_tmux_autosave_refs(user_home)
    if stale_autosave:
        print(f"  tmux-persist autosave references to the retired ~/.tmux/plugins ({len(stale_autosave)}):")
        for path, lineno, line in stale_autosave[:8]:
            print(f"    {display_name(path)}:{lineno}: {line}")
        if len(stale_autosave) > 8:
            print(f"    ... (+{len(stale_autosave) - 8})")
        print("    the plugin tree is ~/.config/tmux/plugins; reinstall env-tmux or set TMUX_PERSIST_PLUGIN_DIR")
        findings += len(stale_autosave)

    path_dirs = [os.path.realpath(d) for d in os.environ.get("PATH", "").split(os.pathsep) if d]
    system_dirs = {os.path.realpath(p) for p in ("/usr/bin", "/bin", "/usr/local/bin")}
    first_system = next((i for i, d in enumerate(path_dirs) if d in system_dirs), len(path_dirs))
    el_bin_dirs = {os.path.realpath(current_bin), os.path.realpath(legacy_bin)}
    shadowed = set()
    for d in path_dirs[:first_system]:
        if d == os.path.realpath(prefer_dir) or d not in el_bin_dirs or not os.path.isdir(d):
            continue
        for n in os.listdir(d):
            if n in managed and n not in shadowed and os.path.isfile(os.path.join(d, n)):
                shadowed.add(n)
    if shadowed:
        names = ", ".join(sorted(shadowed)[:8])
        if len(shadowed) > 8:
            names += f" ... (+{len(shadowed) - 8})"
        print(f"  EL-managed names ahead of system dirs on this PATH ({len(shadowed)}): {names}")
        print("    PATH order alone decides the winner; prefer/ shims are the intentional exception")
        findings += len(shadowed)
    findings += _doctor_font_backups(install_root, user_home, repo_dir)
    findings += _doctor_shell_audit(user_home, os.environ)
    print()
    return findings


def _doctor_host_contract_gaps(registry, install_root):
    """Installed packages whose host-contract soname this host cannot supply.

    tests/needed-closure HOST_CONTRACT lists sonames deliberately left to
    the host. When the package is installed but ldconfig has no such soname,
    the package dies at startup with a bare loader error -- doctor should
    name it instead. A co-located copy in the package's own library dir
    (the firefox fix shape) clears the gap. Read-only; doctor's exit code
    is unchanged by design.
    """
    # (soname, package, the package's library dir under the install root)
    contracts = (("libasound.so.2", "firefox", os.path.join("lib", "firefox")),)
    ldconfig = shutil.which("ldconfig") or _find_tool("/sbin/ldconfig", "/usr/sbin/ldconfig")
    if not ldconfig:
        return []
    try:
        out = subprocess.run([ldconfig, "-p"], capture_output=True, text=True, timeout=30).stdout
    except OSError, subprocess.TimeoutExpired:
        return []
    host_sonames = {line.split()[0] for line in out.splitlines()[1:] if line.strip()}
    gaps = []
    for soname, pkg, lib_dir in contracts:
        if pkg not in registry or soname in host_sonames:
            continue
        pkg_dir = os.path.join(_local_root(install_root), lib_dir)
        if not os.path.isdir(pkg_dir):
            continue  # not installed here; nothing to fail yet
        if os.path.exists(os.path.join(pkg_dir, soname)):
            continue  # co-located copy serves it
        gaps.append((soname, pkg))
    return gaps


def cmd_doctor(args, registry, repo_dir):
    """Platform detection + per-package archive sanity check."""
    print(f"Platform:    {_current_platform()}")
    print(f"Repo dir:    {repo_dir}")
    platform_dir = select_prebuilt_platform_dir(os.path.join(repo_dir, PAYLOAD_DIR))
    print("Pre-built:   {}".format(platform_dir or "(none matched)"))
    print()

    missing = []
    stash_unfetched = False
    checked = 0
    for name in sorted(registry):
        entry = registry[name]
        kind = entry.get("kind")
        # Every entry that declares an archive must have it in the payload --
        # including a rolling python-tool whose archive is its source tree.
        if entry.get("archive") or kind in ("runtime", "data", "font", "python-base"):
            archive = entry.get("archive", "")
            if not archive:
                continue
            checked += 1
            # Resolve TS_PLATFORM (treesitter-specific) first, then PLATFORM (binary platform)
            resolved = archive
            if "TS_PLATFORM" in resolved:
                resolved = resolved.replace("TS_PLATFORM", treesitter_platform_id())
            if "PLATFORM" in resolved and platform_dir:
                resolved = resolved.replace("PLATFORM", os.path.basename(platform_dir))
            # Glob with shell-style wildcards
            full_path = os.path.join(glob.escape(repo_dir), resolved)
            matches = glob_paths_glob(full_path)
            if not matches:
                # Large archives are auto-chunked into .part-NNN by
                # strip-all-elf-binaries; the bare archive file disappears
                # once that happens. Accept the chunks as a present archive.
                matches = glob_paths_glob(full_path + ".part-*")
            if not matches:
                if name == "nvim-plugin-stash":
                    stash_unfetched = True
                else:
                    missing.append((name, kind, resolved))
    if missing:
        print(f"Missing archives ({len(missing)} of {checked} checked):")
        for n, k, p in missing:
            print(f"  [{k}] {n}: {p}")
    else:
        present = checked - 1 if stash_unfetched else checked
        print(f"All {present} bundled runtime/data/font/python-base archives present.")
    if stash_unfetched:
        # A release asset, not git payload: every fresh clone starts without it,
        # so its absence is a note and never a damaged payload.
        print("nvim-plugin-stash is a release asset and is not fetched yet: run ./tools/fetch-stash")
    print()

    # Bin/lib artifact check. doctor previously only validated runtime archives, so a
    # registry entry whose bin/*.xz or lib64/*.xz was never built passed silently --
    # and --only <pkg> "succeeded" while installing nothing. Verify them here.
    def _artifact_present(sub, stem):
        if not platform_dir:
            return True  # can't verify without a platform dir; not this check's job
        base = os.path.join(platform_dir, sub, stem + ".xz")
        return os.path.exists(base) or os.path.exists(base + ".part-000")

    missing_artifacts = []
    for name in sorted(registry):
        entry = registry[name]
        kind = entry.get("kind")
        # bins are bin/*.xz ONLY for bin-kind packages that are not python-tools
        # (uv-created launchers) and do not unpack from a runtime archive (e.g.
        # nodejs node/npm live inside node.tar.xz, already checked above).
        if kind == "bin" and not entry.get("archive"):
            for b in entry.get("bins", []):
                if not _artifact_present("bin", b):
                    missing_artifacts.append((name, "bin/" + b + ".xz"))
        # libs are real lib64/*.xz artifacts regardless of kind.
        for lib in entry.get("libs", []):
            if not _artifact_present("lib64", lib):
                missing_artifacts.append((name, "lib64/" + lib + ".xz"))
    if missing_artifacts:
        bypkg = {}
        for n, art in missing_artifacts:
            bypkg.setdefault(n, []).append(art)
        print(f"Missing bin/lib artifacts ({len(missing_artifacts)} files across {len(bypkg)} packages):")
        for n in sorted(bypkg):
            items = bypkg[n]
            shown = ", ".join(items[:6]) + (f" ... (+{len(items) - 6})" if len(items) > 6 else "")
            print(f"  {n}: {shown}")
    else:
        print("All bin/lib artifacts present.")
    print()

    contract_gaps = _doctor_host_contract_gaps(registry, _resolve_home(None))
    for soname, pkg in contract_gaps:
        print(
            f"Host-contract gap: {pkg} is installed but this host has no {soname} "
            f"(left to the host by design) -- {pkg} will fail to start until the "
            f"host package providing {soname} is installed."
        )
    if contract_gaps:
        print()

    # Registry sanity
    unknown_deps = []
    for n, e in registry.items():
        for field in ("depends", "recommends"):
            for ref in e.get(field, []):
                if ref.startswith("@"):
                    if ref not in registry and ref not in _SYNTHETIC_GROUPS:
                        unknown_deps.append((n, field, ref))
                elif ref not in registry:
                    unknown_deps.append((n, field, ref))
    if unknown_deps:
        print("Unresolved references:")
        for n, f, r in unknown_deps:
            print(f"  {n} -> {f} -> {r}")
    else:
        print("All depends/recommends resolve to known packages.")
    print()

    # Env-handler sanity: every env package selectable on the current
    # platform must either have a registered handler in ENV_HANDLERS or a
    # generic-installable shape (source + install_to). Catches
    # env-wezterm-style omissions at registration time.
    current_plat = _current_platform()
    handler_missing = []
    for n, e in registry.items():
        if e.get("kind") != "env":
            continue
        platforms = e.get("platforms") or ["linux"]
        if current_plat not in platforms:
            continue
        if n in ENV_HANDLERS:
            continue
        if e.get("source") and e.get("install_to"):
            continue
        handler_missing.append(n)
    if handler_missing:
        print(f"env packages without handler or installable shape on {current_plat}:")
        for n in handler_missing:
            print(f"  {n}")
        print("  (either register an ENV_HANDLERS entry or add 'source' + 'install_to'.)")
    else:
        print(f"All env packages installable on {current_plat}.")
    print()

    # Unregistered payload stems: bin/lib64 .xz files no package claims.
    # They install with EVERY selection (unregistered = always installed), so
    # a forgotten registry entry silently bloats all installs -- warn here.
    unregistered = []
    if platform_dir:
        _, registered_bins = _tool_bin_sets(None, registry)
        _, registered_libs = _tool_lib_sets(None, registry)
        for sub, registered in (("bin", registered_bins), ("lib64", registered_libs)):
            subdir = os.path.join(platform_dir, sub)
            if not os.path.isdir(subdir):
                continue
            stems = set()
            for f in os.listdir(subdir):
                if f.endswith(".xz"):
                    stems.add(f[: -len(".xz")])
                elif f.endswith(".xz.part-000"):
                    stems.add(f[: -len(".xz.part-000")])
            for stem in sorted(stems - registered):
                if sub == "bin":
                    unregistered.append(f"{sub}/{stem}.xz")
    if unregistered:
        print(f"Unregistered bin payloads ({len(unregistered)}) -- installed with every selection:")
        for art in unregistered:
            print(f"  {art}")
        print("  (add a packages.json entry so they are selectable/skippable.)")
    else:
        print("All bin payloads are registered.")

    # System-newer report (read-only): payload bins for which a NEWER system
    # copy exists on PATH. payload-wins rows are where a loadout bin dir comes
    # first on PATH (a prefer shim, or a PATH the user reordered). Never fails
    # doctor; see _system_newer_rows.
    newer_rows = _system_newer_rows(registry)
    if newer_rows:
        print(
            f"System binaries newer than payload ({len(newer_rows)}) -- payload-wins rows run the older payload copy first on PATH:"
        )
        for pkg, b, pver, spath, sver, standing in newer_rows:
            print(f"  {pkg}: {b} payload {pver} < {spath} {sver} [{standing}]")
    else:
        print("No system binary is newer than its payload counterpart.")
    print()

    _doctor_retired_state(os.path.expanduser("~"))
    _doctor_exclusions(registry, _resolve_home(None))
    _doctor_layout_audit(repo_dir, registry, _resolve_home(None), os.path.expanduser("~"))

    # Optional content verification: hash every shipped payload file against
    # the committed .content-manifest.
    verify_failed = False
    if getattr(args, "verify", False):
        print()
        _load_content_manifest(repo_dir)
        if not _CONTENT_MANIFEST:
            print("content verification: no .content-manifest found")
            verify_failed = True
        else:
            drift = []
            for rel, digest in _CONTENT_MANIFEST.items():
                full = os.path.join(repo_dir, rel)
                if not os.path.isfile(full):
                    drift.append(f"MISSING  {rel}")
                elif _sha256_file(full) != digest:
                    drift.append(f"MISMATCH {rel}")
            if drift:
                print(f"content-manifest drift ({len(drift)} of {len(_CONTENT_MANIFEST)}):")
                for d in drift[:20]:
                    print(f"  {d}")
                if len(drift) > 20:
                    print(f"  ... (+{len(drift) - 20})")
                verify_failed = True
            else:
                print(f"content-manifest verified: {len(_CONTENT_MANIFEST)} files match")

    failed = missing or missing_artifacts or unknown_deps or handler_missing or verify_failed
    return 2 if failed else 0


def glob_paths_glob(pattern):
    """Glob with shell-style wildcards (handles 'archive.zip.part-*' and similar)."""
    return sorted(glob.glob(pattern))


# --- transaction summary + confirmation ------------------------------------
#
# Modelled on dnf: what you asked for and what got pulled in are listed
# SEPARATELY, each package appearing exactly once, with a total at the end.

_SIZE_UNITS = (("G", 1024**3), ("M", 1024**2), ("k", 1024))


def _human_size(n):
    """dnf-style short size: '39 M', '1.2 G', '512 k'."""
    for suffix, scale in _SIZE_UNITS:
        if n >= scale:
            val = n / scale
            return f"{val:.0f} {suffix}" if val >= 10 else f"{val:.1f} {suffix}"
    return f"{n} B"


def _artifact_paths(entry, repo_dir, platform_dir):
    """Every payload file a package reads, as a SET of absolute paths.

    A set, not a total, because python-tool wheels are SHARED -- a dozen tools
    each list `anyio`, `click`, `platformdirs` -- so adding per-package sizes
    would count the same file repeatedly. Callers union these and size the union
    once. Mirrors the artifact locations doctor validates; keep the two in step.
    """
    out = set()

    def _add(pattern):
        if pattern.startswith(repo_dir):  # the repo path itself is literal
            pattern = glob.escape(repo_dir) + pattern[len(repo_dir) :]
        for pat in (pattern, pattern + ".part-*"):
            for p in glob_paths_glob(pat):
                if os.path.isfile(p):
                    out.add(p)

    archive = entry.get("archive", "")
    if archive:
        resolved = archive
        if "TS_PLATFORM" in resolved:
            resolved = resolved.replace("TS_PLATFORM", treesitter_platform_id())
        if "PLATFORM" in resolved and platform_dir:
            resolved = resolved.replace("PLATFORM", os.path.basename(platform_dir))
        _add(os.path.join(repo_dir, resolved))

    if platform_dir:
        # Count bin/*.xz whenever the file EXISTS, rather than only for
        # archive-less packages the way doctor does. gtkwave has both: 16
        # separate bin/*.xz AND an archive carrying only share/, so doctor's
        # carve-out silently dropped all 16 and reported gtkwave as 444 k.
        # Packages whose bins really do live inside the archive (nodejs) have no
        # bin/*.xz to glob, so this cannot double-count them.
        for b in entry.get("bins", []):
            _add(os.path.join(platform_dir, "bin", b + ".xz"))
        for lib in entry.get("libs", []):
            _add(os.path.join(platform_dir, "lib64", lib + ".xz"))
        for dist in entry.get("wheels", []):
            # Wheel filenames normalise '-' and '.' to '_'; try both spellings.
            _add(os.path.join(platform_dir, "wheels", dist + "-*.whl"))
            _add(os.path.join(platform_dir, "wheels", re.sub(r"[-.]+", "_", dist) + "-*.whl"))

    wheels_dir = entry.get("wheels_dir", "")
    if wheels_dir:
        resolved = wheels_dir
        if "PLATFORM" in resolved and platform_dir:
            resolved = resolved.replace("PLATFORM", os.path.basename(platform_dir))
        full = os.path.join(repo_dir, resolved)
        if os.path.isdir(full):
            for root, _dirs, files in os.walk(full):
                for name in files:
                    if name.endswith(".whl") or ".whl.part-" in name:
                        out.add(os.path.join(root, name))

    src = entry.get("source")
    if src:
        abs_src = os.path.join(repo_dir, src)
        if os.path.isdir(abs_src) and not os.path.islink(abs_src):
            for root, _dirs, files in os.walk(abs_src):
                for f in files:
                    out.add(os.path.join(root, f))
        elif os.path.lexists(abs_src):
            # File source (wezterm/editorconfig/pip): os.walk on a file yields
            # nothing, so the package sized as 0 B. Add it directly.
            out.add(abs_src)
    return out


# Test-only dependency capture. tests/run-all caches each integration test's
# PASS keyed on the exact payload/installer files that test touched, instead
# of a single all-payload superset (which re-ran every test whenever ANY one
# payload byte changed). The capture is gated on a marker file inside the
# repo, so production installs never write anything: `env -i` in the tests
# strips env vars, so an env-var switch would not reach the installer -- a
# repo-local marker does, regardless of the test's environment.
_DEP_CAPTURE_MARKER = ".loadout-dep-capture"
_DEP_CAPTURE_LOG = ".loadout-deps.log"
# CONCURRENCY-SAFE records. `.loadout-deps.log` is one append-only file, so two
# installs writing at once produce an interleaved log nobody can attribute to a
# test -- which is exactly why tests/run-all used to run every installer-driven
# test alone. Instead, the installer also writes one file per INSTALL ROOT under
# `<repo>/.loadout-deps.d/<sha256(dest)[:16]>.log`, each line
# `<real install root>\t<repo-relative path>`. The runner gives every test its
# own TMPDIR, so every dest root a test installs into is prefixed by that
# test's private root and the records are attributable by prefix -- no shared
# mutable state, no serialization.
_DEP_CAPTURE_DIR = ".loadout-deps.d"
# Install root of the CURRENT command, used to key those per-root records.
# Set once per install command; capture stays best-effort and diagnostic.
_CAPTURE_DEST = ""
# Repo root resolved from the marker by _capture_source_dep, cached per process.
_CAPTURE_REPO_DIR = None


def _dep_capture_add(paths, repo_dir):
    """Record repo-relative paths as this install's dependencies, if armed.

    Writes both protocols: the legacy append-only `.loadout-deps.log` (one
    install at a time; `tests/dep-capture` pins it) and the per-install-root
    file under `.loadout-deps.d/` that lets tests/run-all attribute records to
    one test while several installs overlap.

    Best-effort: capture is diagnostic and must never break an install. The
    release-asset nvim plugin stash is excluded -- gitignored, absent on many
    boxes, and its own test cache already excludes it.
    """
    try:
        if not os.path.exists(os.path.join(repo_dir, _DEP_CAPTURE_MARKER)):
            return
        rels = sorted(os.path.relpath(p, repo_dir) for p in paths if os.path.exists(p) and "nvim-plugin-stash" not in p)
        if not rels:
            return
        with open(os.path.join(repo_dir, _DEP_CAPTURE_LOG), "a") as fh:
            fh.write("\n".join(rels) + "\n")
        if _CAPTURE_DEST:
            root = os.path.realpath(_CAPTURE_DEST)
            capture_dir = os.path.join(repo_dir, _DEP_CAPTURE_DIR)
            os.makedirs(capture_dir, exist_ok=True)
            key = hashlib.sha256(root.encode("utf-8", "replace")).hexdigest()[:16]
            with open(os.path.join(capture_dir, key + ".log"), "a") as fh:
                fh.write("".join(f"{root}\t{rel}\n" for rel in rels))
    except Exception:  # noqa: BLE001 - capture is diagnostic, never fatal
        pass


def _record_install_deps(selected, registry, repo_dir):
    """Capture the files a selection depends on, if the marker is armed.

    Uses the same _artifact_paths() the transaction-size and doctor checks
    use, plus the installer and registry (so an installer or registry change
    invalidates every installer-driven test). The binary phase additionally
    captures the ACTUAL bin/lib files it processes (see
    install_prebuilt_binaries), which covers the unclaimed lib stems
    (libssl/libcrypto/readline/...) that no package declares.
    """
    try:
        if not os.path.exists(os.path.join(repo_dir, _DEP_CAPTURE_MARKER)):
            return
        platform_dir = select_prebuilt_platform_dir(os.path.join(repo_dir, PAYLOAD_DIR))
        paths = set()
        for name in selected or ():
            entry = registry.get(name, {})
            paths |= _artifact_paths(entry, repo_dir, platform_dir)
            # Directory archives (treesitter prebuilt/) are not files; walk them.
            arch = entry.get("archive", "")
            if arch:
                resolved = arch
                if "TS_PLATFORM" in resolved:
                    resolved = resolved.replace("TS_PLATFORM", treesitter_platform_id())
                if "PLATFORM" in resolved and platform_dir:
                    resolved = resolved.replace("PLATFORM", os.path.basename(platform_dir))
                full = os.path.join(repo_dir, resolved)
                if os.path.isdir(full) and not os.path.islink(full):
                    for root, _dirs, files in os.walk(full):
                        for f in files:
                            paths.add(os.path.join(root, f))
        for fixed in ("loadout_main.py", "loadout", os.path.join("payload", "packages.json")):
            paths.add(os.path.join(repo_dir, fixed))
        _dep_capture_add(paths, repo_dir)
    except Exception:  # noqa: BLE001 - capture is diagnostic, never fatal
        pass


_INSTALLED_SIZES = None
_INSTALLED_SIZES_OK = False
_PART_SUFFIX_RE = re.compile(r"\.part-\d+$")


def _load_installed_sizes(repo_dir):
    """Load payload/installed-sizes.json (path -> uncompressed bytes).

    Precomputed by build/gen-installed-sizes because xz carries no
    uncompressed length: learning it means decompressing, and doing that for
    ~3 GB on every install is not acceptable. Same reason DEB bakes
    Installed-Size and RPM bakes RPMTAG_SIZE at package time.
    """
    global _INSTALLED_SIZES, _INSTALLED_SIZES_OK
    if _INSTALLED_SIZES is not None:
        return _INSTALLED_SIZES
    _INSTALLED_SIZES = {}
    try:
        with open(os.path.join(repo_dir, PAYLOAD_DIR, "installed-sizes.json")) as fh:
            _INSTALLED_SIZES = json.load(fh).get("sizes", {}) or {}
        _INSTALLED_SIZES_OK = bool(_INSTALLED_SIZES)
    except OSError, ValueError:
        _INSTALLED_SIZES_OK = False
    return _INSTALLED_SIZES


def _bytes_of(paths, repo_dir):
    """Installed (uncompressed) bytes for a set of artifact paths.

    Chunked artifacts collapse to their logical name first, so a three-part
    archive is counted once rather than three times.
    """
    sizes = _load_installed_sizes(repo_dir)
    logical = {_PART_SUFFIX_RE.sub("", os.path.relpath(p, repo_dir)) for p in paths}
    if _INSTALLED_SIZES_OK:
        return sum(sizes.get(rel, 0) for rel in logical)
    # No precomputed map: fall back to on-disk (compressed) bytes rather than
    # reporting nothing. render_transaction labels which one it showed.
    total = 0
    for rel in logical:
        try:
            total += os.path.getsize(os.path.join(repo_dir, rel))
        except OSError:
            pass
    return total


def render_transaction(requested, selected, registry, repo_dir):
    """Print a dnf-style transaction table. Returns (n_packages, total_bytes)."""
    platform_dir = select_prebuilt_platform_dir(os.path.join(repo_dir, PAYLOAD_DIR))

    # What the user literally asked for (groups expanded) vs what the dependency
    # walk added. Every package lands in exactly one bucket -- no double-listing.
    try:
        asked = expand_groups(requested, registry) & set(selected)
    except ResolverError:
        asked = set(selected)
    deps = set(selected) - asked

    paths = {n: _artifact_paths(registry.get(n, {}), repo_dir, platform_dir) for n in selected}
    all_paths = set()
    for s in paths.values():
        all_paths |= s
    total = _bytes_of(all_paths, repo_dir)
    sum_rows = sum(_bytes_of(paths[n], repo_dir) for n in selected)

    width = max([len(n) for n in selected] + [24]) if selected else 24

    def _section(title, names):
        if not names:
            return
        print(f"\n{title}:")
        for n in sorted(names):
            e = registry.get(n, {})
            print(
                " {}  {}  {}  {:>9}".format(
                    n.ljust(width),
                    (e.get("kind") or "").ljust(12),
                    (str(e.get("version") or "")).ljust(16),
                    _human_size(_bytes_of(paths[n], repo_dir)),
                )
            )

    print("\n{}  {}  {}  {:>9}".format("Package".ljust(width), "Kind".ljust(12), "Version".ljust(16), "Installed"))
    _section("Installing", asked)
    _section("Installing dependencies", deps)

    print("\nTransaction Summary")
    print("=" * (width + 45))
    print(
        f"Install  {len(selected)} package{'s' if len(selected) != 1 else ''}"
        f" ({len(asked)} requested, {len(deps)} dependenc{'ies' if len(deps) != 1 else 'y'})"
    )
    print(f"\nTotal installed size: {_human_size(total)}")
    if sum_rows > total:
        # Not an arithmetic error worth hiding: python-tool wheels are shared, so
        # the rows legitimately overlap. The total is the honest number.
        print(f"  (rows sum to {_human_size(sum_rows)}; shared files counted once above)")
    if not _INSTALLED_SIZES_OK:
        print("WARNING: payload/installed-sizes.json missing or unreadable --")
        print("         sizes above are COMPRESSED payload bytes, not installed size.")
        print("         Regenerate with: python3.15 build/gen-installed-sizes")
    return len(selected), total


def confirm_transaction(assume_yes):
    """dnf-style [Y/n]. Capitalised letter is what bare ENTER selects."""
    if assume_yes:
        return True
    if not sys.stdin.isatty():
        # dnf's behaviour, deliberately: a non-interactive caller gets EOF on the
        # prompt and the transaction aborts. Assuming yes here would mean
        # `loadout install @all | tee log` installs 8 GB without ever being
        # asked, and a pipe is not consent. Automation states intent with -y.
        print("Is this ok [Y/n]: ")
        eprint("Error: stdin is not a terminal, so the transaction cannot be confirmed.")
        eprint("       Pass -y (--assumeyes / --yes) to confirm non-interactively,")
        eprint("       or --dry-run to see the transaction without installing.")
        return False
    try:
        with _interruptible_prompt():
            answer = input("Is this ok [Y/n]: ").strip().lower()
    except EOFError:
        print()
        return False
    return answer in ("", "y", "yes")


def cmd_install(args, registry, selected_tools, repo_dir, home):
    """The default install verb."""
    global _FOLLOW_SYMLINKS, _VERIFY_CONTENT, _ALLOW_ONLINE_PLUGIN_SYNC, _IGNORE_INSTALL_STAMPS
    _FOLLOW_SYMLINKS = getattr(args, "install_follows_symlinks", "auto") or "auto"
    _ALLOW_ONLINE_PLUGIN_SYNC = bool(getattr(args, "allow_online_plugin_sync", False))
    # `reinstall` redoes every step; install/upgrade skip steps an install
    # stamp proves are already done (_InstallStamps).
    _IGNORE_INSTALL_STAMPS = bool(getattr(args, "reinstall", False))

    # Content verification: hash every payload archive against the committed,
    # signed .content-manifest before extracting it. Default-on; --no-verify
    # escapes. Load the manifest here so _archive.resolve() can enforce it.
    _VERIFY_CONTENT = not getattr(args, "no_verify", False)
    if _VERIFY_CONTENT:
        _load_content_manifest(repo_dir)
        if not _CONTENT_MANIFEST:
            # Fail closed: with no manifest nothing can be verified, and the
            # old warn-and-continue installed every payload file unchecked.
            eprint(
                "content verification: .content-manifest not found -- refusing to install "
                "unverified payload (pass --no-verify to override)"
            )
            return 1

    if args.dry_run:
        print(
            "DRY RUN: would install {} packages.".format(len(selected_tools) if selected_tools is not None else "(all)")
        )
        _print_resolved(selected_tools, registry)
        return 0

    # Test-only dependency capture (no-op unless tests/run-all armed the marker).
    _record_install_deps(selected_tools, registry, repo_dir)

    print(f"Loadout repo: {repo_dir}")
    if args.dest_dir:
        print(f"Destination: {home}")

    # --- two-root routing -------------------------------------------------
    # Config/cache never enter the install root. `home` stays the shared tree;
    # env packages and per-user data resolve under the real user HOME, except
    # for the env-only + explicit --dest-dir case, which stages a whole HOME
    # (tests and previews depend on it).
    user_home = os.path.expanduser("~")
    kinds = {registry.get(name, {}).get("kind") for name in (selected_tools or ())}
    env_only = bool(selected_tools) and kinds <= {"env"}
    staging = bool(getattr(args, "dest_dir_explicit", False)) and env_only
    env_home = home if staging else user_home
    global _INSTALL_PATHS
    _INSTALL_PATHS = types.SimpleNamespace(
        user_home=user_home,
        install_root=home,
        env_home=env_home,
        shared_prefix=_local_root(home),
        staging=staging,
    )
    if env_only and not staging and getattr(args, "dest_dir", None):
        print(f"note: env bundles always install under $HOME; ignoring dest_dir={home} for this install")

    hooks = []
    for hook in args.post_install_hook:
        if not os.path.isfile(hook) or not os.access(hook, os.X_OK):
            eprint(f"Error: Post-install hook is not executable: {hook}")
            return 1
        hooks.append(os.path.abspath(hook))

    if env_only and not staging:
        # Nothing shared is selected: do not create a configured-but-ignored root.
        work_root = user_home
    else:
        ensure_dir(home, "install destination")
        work_root = home
    print(f"Changing directory to {work_root}")
    os.chdir(work_root)

    backup_dir = ""
    # Backups exist to protect user-owned config files in $HOME / $XDG_CONFIG_HOME
    # that the env-* packages overwrite. When the selection contains no
    # env-* package -- e.g. a `@shared` install into a release tree, or a
    # pure tool-only selection -- nothing user-owned is touched, so the
    # backup phase has nothing to protect and the --no-backup warning
    # ("existing files will be overwritten") has nothing to warn about.
    # Skip both silently in that case.
    selecting_env_pkgs = any(registry.get(name, {}).get("kind") == "env" for name in (selected_tools or ()))
    if not selecting_env_pkgs:
        pass
    elif args.no_backup:
        warn("no backup taken (--no-backup): existing files will be overwritten")
    else:
        backup_dir = run_install_step("backup", backup_existing, env_home, repo_dir, registry) or ""
        # The env handlers overwrite (and delete-sync) what the backup was to
        # hold: without one, stop before anything is replaced.
        failed = [detail for thing, status, detail in INSTALL_RESULTS if thing == "backup" and status == "FAIL"]
        if failed:
            eprint(f"Error: {failed[0]}")
            eprint("       Nothing was installed. Fix the cause and re-run, or pass --no-backup to")
            eprint("       install without a backup (existing files are then overwritten).")
            eprint(f"       A partial backup may remain under {os.path.join(env_home, 'loadout_backups')}.")
            return 1

    # $HOME state a RETIRED env wrote is nobody's job but ours (issue #21): park
    # the env-cargo cargo config while it still points at a store that is gone,
    # so the next `cargo` command works instead of blaming a missing registry.
    # Both the install root and the invoking user's home are checked: with
    # --dest-dir they differ, and the file belongs to whichever home it is in.
    for _base in dict.fromkeys((home, os.path.expanduser("~"))):
        remove_stale_env_cargo_config(_base)

    _prebuilt_result = run_install_step("pre-built binaries", install_prebuilt_binaries, repo_dir, home, selected_tools)
    if isinstance(_prebuilt_result, tuple):
        blocked_deferred, blocked_failed, installed_bins = _prebuilt_result
    else:
        blocked_deferred, blocked_failed, installed_bins = set(), {}, set()
    add_prebuilt_binary_retry_notice(blocked_deferred, blocked_failed)

    run_install_step("config files", install_copy_mode, repo_dir, env_home, selected_tools, registry, silent=True)
    run_install_step("prefer shims", install_prefer_shims, home, env_home, registry, selected_tools, silent=True)
    # Fonts are identical for every user of a shared tree and cost ~2 GB per home.
    # When the install root lives outside the real HOME, install them once into the
    # tree (plus the fontconfig snippet the shells point FONTCONFIG_FILE at) instead of
    # into each user's ~/.local/share/fonts.
    fonts_shared_root = None if _path_under(home, user_home) else home
    run_install_step(
        "fonts",
        install_fonts,
        repo_dir,
        env_home,
        selected_tools,
        registry,
        args.no_backup,
        fonts_shared_root,
    )
    run_install_step("portable Python", install_portable_python, repo_dir, home, selected_tools)
    run_install_step("Python suite", install_python_suite, repo_dir, home, selected_tools, registry)
    run_install_step("GObject typelibs", install_typelibs, repo_dir, home, selected_tools)
    run_install_step("Python tools", install_python_tools, repo_dir, home, selected_tools, registry)
    runtime_bins = run_install_step(
        "runtime archives", install_runtime_archives, repo_dir, home, selected_tools, registry, silent=True
    )
    run_install_step("Python modulefiles", install_python_modulefiles, repo_dir, home, selected_tools, registry)
    run_install_step("Vim runtime", install_vim_runtime, repo_dir, home, selected_tools, registry, silent=True)
    mate_terminal_bins = run_install_step(
        "mate-terminal runtime", install_mate_terminal_runtime, repo_dir, home, selected_tools, registry, silent=True
    )
    run_install_step("nvim-qt runtime", install_nvim_qt_runtime, repo_dir, home, selected_tools, registry, silent=True)
    run_install_step(
        "nvim-treesitter vendor", install_nvim_treesitter_vendor, repo_dir, home, selected_tools, silent=True
    )
    # Stash (shared bare mirrors) before the plugin phase: the per-user clones come
    # out of it.
    run_install_step("nvim plugin stash", install_nvim_plugin_stash, repo_dir, home, selected_tools, silent=True)
    run_install_step("nvim plugin bundle", install_nvim_plugin_bundle, repo_dir, env_home, selected_tools, silent=True)
    run_install_step("Tree-sitter parsers", install_treesitter_parsers, repo_dir, home, selected_tools, silent=True)
    run_install_step("Neovim Lazy sync", install_nvim_lazy_update, repo_dir, env_home, selected_tools)

    # Shared-library (ldd) check runs LAST, after every runtime archive has extracted.
    # Doing it in the binary phase warned falsely about libs a later runtime provides
    # (e.g. zsh's libzsh-5.9.so from the zsh runtime's lib/zsh/). Only this run's
    # binaries -- payload bin/*.xz plus what runtime archives put in bin/ (node,
    # whose libatomic.so.1 RUNPATH was lost twice) -- and as a step so a failure
    # is a row, not a traceback.
    run_install_step(
        "shared-library check",
        check_prebuilt_binary_dependencies,
        os.path.join(_local_root(home), "bin"),
        installed_bins | (runtime_bins or set()) | (mate_terminal_bins or set()),
        silent=True,
    )
    if hooks:
        run_install_step(
            "post-install hooks", run_post_install_hooks, hooks, repo_dir, env_home, args, backup_dir, home
        )
    else:
        record_result("post-install hooks", "SKIP", "none requested")
    run_install_step("layer install scripts", run_layer_install_scripts, env_home)
    if backup_dir:
        run_install_step("compress backup", compress_backup, backup_dir)
    print_final_notices()
    n_fail = print_install_results()
    print_install_blockers()
    # When a shared tree (non-env content) lands in a --dest-dir, tell the admin
    # the exact prefix to export so per-user `@envs` installs resolve against it.
    if getattr(args, "dest_dir", None) and any(
        registry.get(name, {}).get("kind") not in ("env", "group") for name in (selected_tools or ())
    ):
        shared_root = _resolve_install_to("~/.local", home)
        print("")
        print("Shared tree installed. For per-user shells, run each user's env install with:")
        print(f"  LOADOUT_CFG_SHARED_PREFIX={shlex.quote(shared_root)} loadout install @envs")
    # Any FAIL row fails the install: automation must not see rc 0 for a
    # corrupt archive or a refused phase. DEFERRED rows (staged binaries) do
    # not count -- they are a successful outcome, reported in the summary.
    return 1 if n_fail else 0


def _expand_positional_globs(pkgs, registry):
    """Expand glob-pattern positionals (`install 'tm*'`) against registry
    keys, like --skip patterns already expand. A pattern matching nothing is
    left untouched so the caller's unknown-name check errors on it by name."""
    out = []
    for tok in pkgs:
        if not tok.startswith("@") and any(c in tok for c in "*?["):
            matched = sorted(n for n in registry if fnmatch.fnmatchcase(n, tok))
            if matched:
                out.extend(matched)
                continue
        out.append(tok)
    return out


def _adapt_install_args(args):
    """Map the click-built SimpleNamespace onto fields the legacy install/resolve
    handlers read directly (args.only, args.add, args.positional). Mutates in
    place; idempotent."""
    if not hasattr(args, "only"):
        pkgs = list(getattr(args, "packages", None) or [])
        args.only = ",".join(pkgs) if pkgs else None
        args.add = None
        args.positional = list(pkgs)
    if not hasattr(args, "skip"):
        args.skip = None
    if not hasattr(args, "no_deps"):
        args.no_deps = False
    if not hasattr(args, "force"):
        args.force = False


def cmd_install_v2(args, registry, repo_dir, home):
    """Thin shim: adapt new-CLI args -> legacy cmd_install."""
    # Key this command's dependency-capture records on the install root it is
    # writing into (see _dep_capture_add). Every install root a test uses lives
    # under that test's private TMPDIR, which is how tests/run-all attributes
    # records to one test while several installer tests run concurrently.
    global _CAPTURE_DEST
    _CAPTURE_DEST = home
    pkgs = list(getattr(args, "packages", None) or [])
    args.packages = pkgs
    if not pkgs:
        eprint("Error: no package specified")
        eprint("Run 'loadout install <PKG> [<PKG>...]' to install packages.")
        eprint("Run 'loadout list' to browse, 'loadout search <pattern>' to search.")
        return 1
    if "@default" in pkgs:
        eprint(
            "Error: @default no longer exists. Use 'loadout install "
            "@shared-all' plus 'loadout install @envs-all', or name packages explicitly."
        )
        return 1
    if not registry:
        # The resolver's "no registry" sentinel means EVERYTHING: installing
        # on it would turn any @group into every env config, unprompted and
        # with no backup.
        eprint("Error: payload/packages.json is missing, unreadable, empty or of an unsupported schema.")
        eprint("       Refusing to install. Update or re-clone this checkout.")
        return 1
    _adapt_install_args(args)
    try:
        selected_tools = resolve_tool_selection(args, registry, exclude=_exclusion_policy())
    except ResolverError as _err:
        eprint(f"Resolver error: {_err}")
        return 1
    # Catch unknown package names before we proceed (resolver silently drops
    # them with a warn; package managers exit non-zero).
    # A glob that matched nothing survives expansion and errors by name here.
    named = _expand_positional_globs(pkgs, registry)
    unknown = [n for n in named if not n.startswith("@") and n != "all" and n not in registry]
    if unknown:
        for n in unknown:
            eprint(f"Error: no match for argument: {n}")
        return 1

    if not selected_tools and not getattr(args, "dry_run", False):
        # A sweep that policy or "disabled" emptied: a no-op. Running the
        # phases anyway printed an install summary for nothing.
        print("Nothing to install.")
        return 0

    if selected_tools:
        requested = [n for n in named if n.startswith("@") or n in selected_tools]
        render_transaction(requested, selected_tools, registry, repo_dir)
        # --dry-run falls THROUGH to cmd_install, which prints the by-kind
        # "Resolved N packages" listing and stops. The table augments that
        # output rather than replacing it -- tests/check-installer parses the
        # listing, and it stays useful to a human besides.
        if not getattr(args, "dry_run", False):
            if not confirm_transaction(bool(getattr(args, "assume_yes", False))):
                print("Operation aborted.")
                return 1

    return cmd_install(args, registry, selected_tools, repo_dir, home)


def cmd_resolve_v2(args, registry):
    """Adapter for the new positional-args resolve verb."""
    pkgs = list(getattr(args, "packages", None) or [])
    args.packages = pkgs
    if not pkgs:
        eprint("Error: no package specified")
        eprint("Run 'loadout resolve <PKG> [<PKG>...]' to dry-resolve a selection.")
        return 1
    _adapt_install_args(args)
    return cmd_resolve(args, registry)


def cmd_search(args, registry):
    """Case-insensitive substring search over package name, description, tags.

    Name hits ranked above description/tag hits (dnf-style). Groups included.
    The GROUPS column shows each hit's membership: direct registry groups plus
    the synthetic sweeps (@shared, @shared-all, @envs, @envs-all, @all).
    """
    pat = args.pattern.lower()
    tag = getattr(args, "tag", None)
    pkg_groups = _direct_pkg_groups(registry)
    syn_groups = _synthetic_pkg_groups(registry)
    name_hits = []
    desc_hits = []
    for name in sorted(registry):
        entry = registry[name]
        if entry.get("kind") == "group":
            # groups have name + description but no tags; still searchable
            pass
        if tag and tag not in entry.get("tags", []):
            continue
        desc = entry.get("description", "")
        tags = entry.get("tags", [])
        haystack_desc = (desc + " " + " ".join(tags)).lower()
        if pat in name.lower():
            name_hits.append((name, entry))
        elif pat in haystack_desc:
            desc_hits.append((name, entry))
    rows = []
    for name, entry in name_hits + desc_hits:
        groups = sorted(set(pkg_groups.get(name, [])) | set(syn_groups.get(name, [])))
        rows.append(
            (
                name,
                entry.get("kind", ""),
                entry.get("version", ""),
                ", ".join(groups),
                entry.get("description", ""),
            )
        )
    if not rows:
        print(f"No matches for '{args.pattern}'.")
        return 1
    _list_table(
        rows,
        [
            {"name": "PACKAGE", "style": "bold cyan"},
            {"name": "KIND"},
            {"name": "VERSION"},
            {"name": "GROUPS", "wrap": "comma"},
            {"name": "DESCRIPTION", "wrap": "word", "min_width": 30},
        ],
    )
    return 0


def cmd_info(args, registry):
    """dnf-style 'info': delegate to cmd_describe with a positional shim."""
    args.positional = [args.name]
    return cmd_describe(args, registry)


def cmd_snapshot(args, repo_dir, home):
    """Dispatcher for snapshot create/restore/list."""
    sub = getattr(args, "snapshot_cmd", None)
    if sub == "create":
        ensure_dir(home, "snapshot destination")
        os.chdir(home)
        backup_dir = backup_existing(home, repo_dir, _load_tool_registry(repo_dir))
        if not backup_dir or not os.listdir(backup_dir):
            if backup_dir:
                os.rmdir(backup_dir)
            eprint("Error: nothing to snapshot (no existing files to back up).")
            return 1
        archive = compress_backup(backup_dir)
        if archive:
            print(f"Snapshot: {archive}")
        return 0
    if sub == "restore":
        restore_backup(args.path, home, _load_tool_registry(repo_dir))
        return 0
    if sub == "list":
        backups_dir = os.path.join(home, "loadout_backups")
        if not os.path.isdir(backups_dir):
            print("(no snapshots)")
            return 0
        entries = []
        for name in os.listdir(backups_dir):
            full = os.path.join(backups_dir, name)
            try:
                st = os.stat(full)
            except OSError:
                continue
            entries.append((st.st_mtime, name, full, os.path.isdir(full)))
        if not entries:
            print("(no snapshots)")
            return 0
        entries.sort(reverse=True)
        rows = []
        for mtime, name, full, is_dir in entries:
            kind = "dir" if is_dir else "archive"
            try:
                size = (
                    "{:.1f} MiB".format(
                        sum(os.path.getsize(os.path.join(dp, f)) for dp, _, fs in os.walk(full) for f in fs)
                        / (1024 * 1024)
                    )
                    if is_dir
                    else f"{os.path.getsize(full) / (1024 * 1024):.1f} MiB"
                )
            except OSError:
                size = "?"
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(mtime))
            rows.append((name, kind, size, when))
        _list_table(
            rows,
            [
                {"name": "NAME", "style": "bold cyan"},
                {"name": "KIND"},
                {"name": "SIZE"},
                {"name": "MTIME"},
            ],
        )
        return 0
    eprint("Usage: loadout snapshot {create|restore|list}")
    return 1


def cmd_clean(args):
    """Remove stale loadout temp-root state. Refuses to touch ~/loadout_backups/.

    --logs    -> delete <temp-root>/loadout.<user>.log
    --pending -> delete <temp-root>/loadout-pending-<user>/ (only if daemon PID is dead)
    --all     -> both, plus any stale <temp-root>/loadout-* tempdirs owned by this user
    --font-backups -> drop the bundle copies from old fonts.bak[.N] dirs (explicit only;
                 never part of --all: files not from the bundle stay, and are listed)
    """
    do_logs = args.logs or args.clean_all
    do_pending = args.pending or args.clean_all
    do_extra = args.clean_all
    do_fonts = getattr(args, "font_backups", False)
    if not (do_logs or do_pending or do_extra or do_fonts):
        eprint("Usage: loadout clean [--logs] [--pending] [--all] [--font-backups]")
        return 1
    removed = []
    reported = False
    failed = False
    if do_fonts:
        repo_dir = os.path.dirname(os.path.abspath(__file__))
        dirs = _font_dirs(_resolve_home(None), os.path.expanduser("~"))
        bundle_names = _bundled_font_names(repo_dir)
        for backup, count, size, kept in _clean_font_backups(dirs, bundle_names):
            reported = True
            state = "kept" if os.path.isdir(backup) else "removed"
            print(f"font backup {state}: {backup} ({count} bundle file(s), {_human_size(size)} freed)")
            for path in kept[:20]:
                print(f"  not from the bundle, kept: {path}")
            if len(kept) > 20:
                print(f"  ... (+{len(kept) - 20} more kept)")
        for backup, live in _font_backup_dirs(dirs):
            if _scan_font_backup(backup, live, bundle_names)[0]:
                eprint(f"Could not remove every bundle file from {backup}")
                failed = True
    if do_logs:
        for path in (_RUN_LOG_FIXED_PATH,):
            if os.path.exists(path):
                try:
                    os.unlink(path)
                    removed.append(path)
                except OSError as exc:
                    eprint(f"Could not remove {path}: {exc}")
                    failed = True
    if do_pending:
        try:
            pst = os.lstat(_PENDING_DIR)
        except OSError:
            pst = None
        if pst is not None and (not stat.S_ISDIR(pst.st_mode) or pst.st_uid != os.getuid()):
            eprint(f"Refusing to clean {_PENDING_DIR}: it is a symlink or not owned by this user.")
            return 1
        if pst is not None:
            if _pending_daemon_alive():
                eprint(f"Refusing to clean {_PENDING_DIR}: pending-ops daemon is running.")
                return 1
            try:
                shutil.rmtree(_PENDING_DIR)
                removed.append(_PENDING_DIR)
            except OSError as exc:
                eprint(f"Could not remove {_PENDING_DIR}: {exc}")
                failed = True
    if do_extra:
        tmp_root = _tmp_root()
        for name in os.listdir(tmp_root):
            if name.startswith("loadout-") and name != os.path.basename(_PENDING_DIR):
                full = os.path.join(tmp_root, name)
                try:
                    if os.lstat(full).st_uid != os.getuid():
                        continue  # another user's state -- not ours to clean
                except OSError:
                    continue
                try:
                    if os.path.isdir(full):
                        shutil.rmtree(full)
                    else:
                        os.unlink(full)
                    removed.append(full)
                except OSError as exc:
                    eprint(f"Could not remove {full}: {exc}")
                    failed = True
    for path in removed:
        print(f"removed: {path}")
    if not removed and not reported and not failed:
        print("(nothing to clean)")
    return 1 if failed else 0


def _pending_daemon_alive():
    """True if the pending-ops daemon PID file points at a live process."""
    pid_path = os.path.join(_PENDING_DIR, "daemon.pid")
    try:
        with open(pid_path) as fh:
            pid = int(fh.read().strip())
    except OSError, ValueError:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return _pid_is_pending_daemon(pid)


# Aliases (e.g. `update` -> `upgrade`, `describe` -> `info`) are declared on the
# command itself via rich-click's native `aliases=[...]` kwarg -- no custom Group
# subclass needed.


def _selection_options(f):
    """Decorator stack: positional PKG list + dnf-style selection flags."""
    f = click.option(
        "--force",
        is_flag=True,
        help="Continue past resolver errors (record FAIL, keep going). Does not override a directly-named DISABLED package.",
    )(f)
    f = click.option(
        "--no-deps",
        "no_deps",
        is_flag=True,
        help="Do not walk depends/recommends.",
    )(f)
    f = click.option(
        "--skip",
        multiple=True,
        metavar="NAME|PATTERN,...",
        help=(
            "Remove packages, @groups, or glob patterns (e.g. 'font-*') from the install set. "
            "Repeatable; occurrences are unioned."
        ),
    )(f)
    f = click.argument("packages", nargs=-1, metavar="PKG...")(f)
    return f


def _install_options(f):
    """Decorator stack: install-like verbs (install, reinstall, upgrade)."""
    f = click.option(
        "-y",
        "--assumeyes",
        "--yes",
        "assume_yes",
        is_flag=True,
        help="Answer yes to the transaction prompt (dnf spells it --assumeyes, apt --yes; both work).",
    )(f)
    f = click.option(
        "--post-install-hook",
        "post_install_hook",
        multiple=True,
        metavar="FILE",
        help="Run a corp/site/user hook after global install steps (repeatable).",
    )(f)
    f = click.option(
        "--install-follows-symlinks",
        "install_follows_symlinks",
        type=click.Choice(["yes", "no", "auto"]),
        default="auto",
        show_default=True,
        help=(
            "How to handle existing directory symlinks during archive extraction. "
            "auto: follow if the symlink target is writable, else replace with a real dir. "
            "yes: always follow. no: always replace."
        ),
    )(f)
    f = click.option(
        "--no-backup",
        "no_backup",
        is_flag=True,
        help="Skip the pre-install snapshot.",
    )(f)
    f = click.option(
        "--no-verify",
        "no_verify",
        is_flag=True,
        help="Skip sha256 verification of payload archives against .content-manifest.",
    )(f)
    f = click.option(
        "--allow-online-plugin-sync",
        "allow_online_plugin_sync",
        is_flag=True,
        help="Allow install to restore Neovim plugins from lazy-lock.json over the network (default: use the bundled pinned set).",
    )(f)
    f = click.option(
        "--dry-run",
        "dry_run",
        is_flag=True,
        help="Resolve and print the plan; no files written.",
    )(f)
    return f


def _ctx_args(ctx, **extra):
    """Build a SimpleNamespace from command-level kwargs.

    The legacy handler functions (cmd_install_v2, cmd_list, cmd_describe, ...) read
    fields like args.packages, args.skip, args.dest_dir straight off the object;
    this shim lets the click decorators feed them without rewriting every handler.
    Verbs that take --dest-dir pass it via **extra.
    """
    return types.SimpleNamespace(**extra)


def _loadout_config():
    """Read the persistent user config at ~/.config/engineering-loadout/config.toml.

    Returns a dict; an absent or unreadable file is not an error, it just means
    "no defaults". Only keys we know about are honoured, and a malformed file
    falls back to empty rather than aborting an install.
    """
    path = os.path.join(os.path.expanduser("~"), ".config", "engineering-loadout", "config.toml")
    try:
        with open(path, "rb") as fh:
            data = tomllib.load(fh)
    except OSError, tomllib.TOMLDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _config_dest_dir():
    """The configured install root, or None when unset.

    Mirrors the --dest-dir spelling so the file key and the flag name stay in
    lockstep. A leading '~' is expanded here so a config can say '~/.loadout'.
    """
    value = _loadout_config().get("dest_dir")
    if not isinstance(value, str) or not value.strip():
        return None
    return os.path.expanduser(value.strip())


def _xdg_data_home():
    """$XDG_DATA_HOME when it is set and absolute, else the XDG fallback.

    The XDG spec says relative values are invalid; treating them as unset keeps
    a bad environment from installing into a directory relative to $PWD.
    """
    val = os.environ.get("XDG_DATA_HOME", "").strip()
    if val and os.path.isabs(val):
        return val
    return os.path.join(os.path.expanduser("~"), ".local", "share")


def _default_install_root():
    """Built-in install root: an installed tool tree is XDG data, not config."""
    return os.path.join(_xdg_data_home(), "loadout")


def _resolve_home(dest_dir):
    """Resolve the install root: the --dest-dir value, else config.toml's
    dest_dir, else the built-in XDG default ($XDG_DATA_HOME/loadout).

    Precedence is explicit flag > config file > XDG default, so a one-off
    `--dest-dir /tmp/test-home` still works unchanged on a machine that pins a
    persistent root. `dest_dir = "~"` in config.toml restores the legacy
    $HOME layout.
    """
    chosen = dest_dir or _config_dest_dir()
    return os.path.abspath(chosen) if chosen else _default_install_root()


def _snapshot_target(ctx, dest_dir):
    """Where snapshot create/list/restore operate.

    Snapshots protect per-user config (the backup list is HOME-relative), so the
    target is the real HOME unless --dest-dir was typed on the command line -- a
    config dest_dir is a shared-tree setting and must not relocate the backup of
    $HOME.
    """
    if ctx.get_parameter_source("dest_dir") == click.core.ParameterSource.COMMANDLINE:
        return _resolve_home(dest_dir)
    return os.path.expanduser("~")


def _dest_dir_option(f):
    """Decorator: attach --dest-dir to verbs that act on the install destination."""
    default = _config_dest_dir()
    return click.option(
        "--dest-dir",
        "dest_dir",
        metavar="DIR",
        default=default,
        show_default=bool(default),
        help="Install root (default: $XDG_DATA_HOME/loadout).",
    )(f)


def _print_version_and_exit(ctx, param, value):
    if not value or ctx.resilient_parsing:
        return
    repo_dir = os.path.dirname(os.path.abspath(__file__))
    click.echo(_get_version(repo_dir))
    ctx.exit(0)


@click.group(
    invoke_without_command=True,
    context_settings={"help_option_names": ["-h", "--help"]},
)
@click.option(
    "--version",
    "-V",
    is_flag=True,
    expose_value=False,
    is_eager=True,
    callback=_print_version_and_exit,
    help="Print version (git describe or release stamp) and exit.",
)
@click.option("--verbose", is_flag=True, help="Verbose progress output.")
@click.pass_context
def cli(ctx, verbose):
    """loadout -- offline-first package manager.

    Installs bundled packages into the destination directory. Bare 'loadout' and
    bare 'loadout install' both print usage and exit non-zero (dnf parity); always
    name packages or @groups explicitly. Use [bold]@shared-all[/] for the bundled
    tools and [bold]@envs-all[/] for the per-user shell configs.

    `--dest-dir` lives on the verbs that act on the install destination
    (`install`, `reinstall`, `upgrade`, and the `snapshot` subcommands); read-only
    verbs (`list`, `search`, `info`, `resolve`, `doctor`, `clean`) never touch the
    destination.
    """
    repo_dir = os.path.dirname(os.path.abspath(__file__))
    ctx.ensure_object(dict)
    ctx.obj.update(repo_dir=repo_dir, verbose=verbose, registry=None)
    global _VERBOSE
    _VERBOSE = bool(verbose)
    if ctx.invoked_subcommand is None:
        click.echo(ctx.get_help())
        ctx.exit(1)
    # Defer registry load + run-log setup until we know a real subcommand fired.
    _setup_run_log(repo_dir, ["loadout"] + sys.argv[1:])
    ctx.obj["registry"] = _load_tool_registry(repo_dir)
    _validate_registry_gates(ctx.obj["registry"])


@cli.command(name="install", short_help="Install packages.")
@_selection_options
@_install_options
@_dest_dir_option
@click.pass_context
def cli_install(
    ctx,
    packages,
    skip,
    no_deps,
    force,
    dry_run,
    no_backup,
    no_verify,
    allow_online_plugin_sync,
    install_follows_symlinks,
    post_install_hook,
    assume_yes,
    dest_dir,
):
    """Install the named packages or @groups.

    Examples:

      loadout install gvim

      loadout install @core-cli vim nvim

      loadout install @shared-all --skip @fonts-all

      loadout install @shared-all --dest-dir /opt/loadout/2026.06.11

    Environment:

      LOADOUT_CFG_SHARED_PREFIX -- set in the environment of an `@envs` install
      to the root of a separately-installed shared/read-only tree (the dir
      holding bin/share/lib64 -- for `@shared --dest-dir /foo/bar` that is
      /foo/bar itself). It is baked into the user's config.sh so PATH and
      TERMINFO_DIRS resolve against it. Example:

      LOADOUT_CFG_SHARED_PREFIX=/foo/bar loadout install @envs
    """
    _cli_install_impl(
        ctx,
        _dest_dir_typed(ctx),
        packages=packages,
        skip=skip,
        no_deps=no_deps,
        force=force,
        dry_run=dry_run,
        no_backup=no_backup,
        no_verify=no_verify,
        allow_online_plugin_sync=allow_online_plugin_sync,
        install_follows_symlinks=install_follows_symlinks,
        post_install_hook=post_install_hook,
        assume_yes=assume_yes,
        dest_dir=dest_dir,
    )


def _dest_dir_typed(ctx):
    """True when --dest-dir was typed on THIS verb's command line.

    A config-supplied dest_dir is a click default, not user intent: the
    env-only rule only stages under an explicitly typed --dest-dir. Each verb
    asks its own context -- reinstall/upgrade used to ctx.invoke(cli_install),
    which loses the parameter source, so an explicit --dest-dir there was taken
    for a config value and an env-only install went into the real HOME."""
    return ctx.get_parameter_source("dest_dir") == click.core.ParameterSource.COMMANDLINE


def _cli_install_impl(ctx, dest_dir_explicit, **params):
    """Shared body of install / reinstall / upgrade."""
    params["packages"] = list(params["packages"])
    params["post_install_hook"] = list(params["post_install_hook"])
    args = _ctx_args(ctx, dest_dir_explicit=dest_dir_explicit, **params)
    ctx.exit(cmd_install_v2(args, ctx.obj["registry"], ctx.obj["repo_dir"], _resolve_home(params["dest_dir"])))


@cli.command(name="reinstall", short_help="Re-install packages, redoing every step.")
@_selection_options
@_install_options
@_dest_dir_option
@click.pass_context
def cli_reinstall(
    ctx,
    packages,
    skip,
    no_deps,
    force,
    dry_run,
    no_backup,
    no_verify,
    allow_online_plugin_sync,
    install_follows_symlinks,
    post_install_hook,
    assume_yes,
    dest_dir,
):
    """Re-install named packages, redoing every step. `install` skips a step
    whose install stamp shows its files are already in place and untouched
    (an up-to-date @shared tree: seconds instead of minutes); `reinstall`
    ignores the stamps and re-extracts, rewrites and re-relocates everything."""
    _cli_install_impl(
        ctx,
        _dest_dir_typed(ctx),
        reinstall=True,
        packages=packages,
        skip=skip,
        no_deps=no_deps,
        force=force,
        dry_run=dry_run,
        no_backup=no_backup,
        no_verify=no_verify,
        allow_online_plugin_sync=allow_online_plugin_sync,
        install_follows_symlinks=install_follows_symlinks,
        post_install_hook=post_install_hook,
        assume_yes=assume_yes,
        dest_dir=dest_dir,
    )


@cli.command(name="upgrade", aliases=["update"], short_help="Targeted re-extract of named packages.")
@_selection_options
@_install_options
@_dest_dir_option
@click.pass_context
def cli_upgrade(
    ctx,
    packages,
    skip,
    no_deps,
    force,
    dry_run,
    no_backup,
    no_verify,
    allow_online_plugin_sync,
    install_follows_symlinks,
    post_install_hook,
    assume_yes,
    dest_dir,
):
    """Re-extract the named packages from the current checkout.

    `update` is an alias for this command.
    """
    _cli_install_impl(
        ctx,
        _dest_dir_typed(ctx),
        packages=packages,
        skip=skip,
        no_deps=no_deps,
        force=force,
        dry_run=dry_run,
        no_backup=no_backup,
        no_verify=no_verify,
        allow_online_plugin_sync=allow_online_plugin_sync,
        install_follows_symlinks=install_follows_symlinks,
        post_install_hook=post_install_hook,
        assume_yes=assume_yes,
        dest_dir=dest_dir,
    )


@cli.command(name="list", short_help="Show packages/groups, optionally name-filtered.")
@click.argument("patterns", nargs=-1, metavar="[PATTERN]...")
@click.option("--groups", "list_groups", is_flag=True, help="Show groups instead of packages.")
@click.option("--tag", default=None, help="Filter packages by tag.")
@click.option(
    "--installed",
    is_flag=True,
    help="Stub: warns and falls back to the normal listing (no persisted state yet).",
)
@click.pass_context
def cli_list(ctx, patterns, list_groups, tag, installed):
    """Print package or @group table, optionally filtered by name."""
    args = _ctx_args(
        ctx,
        patterns=list(patterns),
        list_groups=list_groups,
        tag=tag,
        installed=installed,
    )
    ctx.exit(cmd_list(args, ctx.obj["registry"]))


@cli.command(name="search", short_help="Search packages by name, description, tags (shows groups).")
@click.argument("pattern")
@click.option("--tag", default=None, help="Filter results by tag.")
@click.pass_context
def cli_search(ctx, pattern, tag):
    """Case-insensitive substring search across package name, description, and tags.

    Each hit's GROUPS column lists the @groups that contain it -- direct
    registry groups plus the synthetic sweeps (@shared, @envs, ...).
    """
    args = _ctx_args(ctx, pattern=pattern, tag=tag)
    ctx.exit(cmd_search(args, ctx.obj["registry"]))


@cli.command(name="info", aliases=["describe"], short_help="Show package metadata.")
@click.argument("name")
@click.pass_context
def cli_info(ctx, name):
    """Show full metadata for a package or @group: kind, version, deps, reverse-deps,
    file lists, group memberships."""
    args = _ctx_args(ctx, name=name)
    ctx.exit(cmd_info(args, ctx.obj["registry"]))


@cli.command(name="resolve", short_help="Dry resolver: print the resolved package set.")
@_selection_options
@click.pass_context
def cli_resolve(ctx, packages, skip, no_deps, force):
    """Resolve the named packages/@groups and print the result grouped by kind."""
    args = _ctx_args(ctx, packages=list(packages), skip=skip, no_deps=no_deps, force=force)
    ctx.exit(cmd_resolve_v2(args, ctx.obj["registry"]))


@cli.command(name="doctor", short_help="Platform + registry sanity check.")
@click.option(
    "--verify", "verify", is_flag=True, help="Also sha256-verify every payload file against .content-manifest."
)
@click.pass_context
def cli_doctor(ctx, verify):
    """Verify platform detection, registry integrity, archive presence, and env-handler
    coverage. Exits 0 on a healthy tree; exits 2 if any check fails.

    With --verify, additionally hash every shipped payload file and confirm it
    matches the committed .content-manifest."""
    args = _ctx_args(ctx, verify=verify)
    ctx.exit(cmd_doctor(args, ctx.obj["registry"], ctx.obj["repo_dir"]))


@cli.group(name="snapshot", cls=click.RichGroup, short_help="Manage destination snapshots.")
def cli_snapshot():
    """Manage snapshots of the destination directory (~/loadout_backups)."""


@cli_snapshot.command(name="create", short_help="Snapshot the destination without installing.")
@_dest_dir_option
@click.pass_context
def cli_snapshot_create(ctx, dest_dir):
    """Take a snapshot of the destination directory without performing an install."""
    args = _ctx_args(ctx, snapshot_cmd="create", dest_dir=dest_dir)
    ctx.exit(cmd_snapshot(args, ctx.obj["repo_dir"], _snapshot_target(ctx, dest_dir)))


@cli_snapshot.command(name="restore", short_help="Restore a snapshot.")
@click.argument("path")
@_dest_dir_option
@click.pass_context
def cli_snapshot_restore(ctx, path, dest_dir):
    """Restore a snapshot from a directory or a .tar.bz2 archive."""
    args = _ctx_args(ctx, snapshot_cmd="restore", path=path, dest_dir=dest_dir)
    ctx.exit(cmd_snapshot(args, ctx.obj["repo_dir"], _snapshot_target(ctx, dest_dir)))


@cli_snapshot.command(name="list", short_help="List existing snapshots.")
@_dest_dir_option
@click.pass_context
def cli_snapshot_list(ctx, dest_dir):
    """List existing snapshots under <dest>/loadout_backups, newest first."""
    args = _ctx_args(ctx, snapshot_cmd="list", dest_dir=dest_dir)
    ctx.exit(cmd_snapshot(args, ctx.obj["repo_dir"], _snapshot_target(ctx, dest_dir)))


@cli.command(name="clean", short_help="Remove stale loadout temp-root state.")
@click.option("--logs", is_flag=True, help="Delete <temp-root>/loadout.<user>.log.")
@click.option(
    "--pending",
    is_flag=True,
    help="Delete <temp-root>/loadout-pending-<user>/ (only when the pending-ops daemon is dead).",
)
@click.option("--all", "clean_all", is_flag=True, help="Delete logs + pending + stale loadout-* tempdirs.")
@click.option(
    "--font-backups",
    is_flag=True,
    help="Remove the bundle copies from old fonts.bak[.N] dirs; files not from the bundle stay.",
)
@click.pass_context
def cli_clean(ctx, logs, pending, clean_all, font_backups):
    """Remove stale loadout temp-root state. Refuses to touch ~/loadout_backups/ and
    refuses to clean <temp-root>/loadout-pending-<user>/ while the pending-ops daemon is alive.
    --font-backups (explicit only) empties the fonts.bak[.N] dirs that installs before
    2026-10-27 left beside the fonts dir, keeping any file the bundle does not ship."""
    args = _ctx_args(ctx, logs=logs, pending=pending, clean_all=clean_all, font_backups=font_backups)
    ctx.exit(cmd_clean(args))


# Bash completion template. Placeholders __PKGS__/__GROUPS__/__TAGS__ are filled
# from the registry by _render_bash_completion. The script is self-contained: it
# computes cur/prev itself rather than depending on bash-completion's
# _init_completion, and only borrows _filedir when that library happens to be
# loaded (falling back to compgen otherwise). Meant to be saved statically and
# sourced at startup -- not eval'd live -- so it must be regenerated when the
# CLI verbs/flags or the package registry change.
_BASH_COMPLETION_TEMPLATE = """\
# loadout(1) bash completion -- GENERATED by `loadout completion bash`.
# Static snapshot of subcommands, flags, and registry names. Do not hand-edit;
# regenerate with `loadout completion bash > loadout.bash` when the CLI verbs,
# flags, or the package registry change.

__loadout_filedir() {
    if declare -F _filedir >/dev/null 2>&1; then
        _filedir
    else
        mapfile -t COMPREPLY < <(compgen -f -- "$cur")
    fi
}

_loadout_complete() {
    local cur prev words cword i
    COMPREPLY=()
    cur="${COMP_WORDS[COMP_CWORD]}"
    prev="${COMP_WORDS[COMP_CWORD-1]}"
    words=("${COMP_WORDS[@]}")
    cword=$COMP_CWORD

    local verbs="install reinstall upgrade update list search info describe resolve doctor snapshot clean completion"
    local pkgs="__PKGS__"
    local groups="__GROUPS__"
    local list_groups="__LIST_GROUPS__"
    local tags="__TAGS__"

    # Option that takes an argument -> complete the argument, not a new word.
    case "$prev" in
        --skip)
            mapfile -t COMPREPLY < <(compgen -W "$pkgs $groups" -- "$cur"); return ;;
        --tag)
            mapfile -t COMPREPLY < <(compgen -W "$tags" -- "$cur"); return ;;
        --dest-dir|--post-install-hook)
            __loadout_filedir; return ;;
        --install-follows-symlinks)
            mapfile -t COMPREPLY < <(compgen -W "yes no auto" -- "$cur"); return ;;
    esac

    # Locate the subcommand: first non-dash word after argv[0].
    local cmd=""
    for (( i=1; i < cword; i++ )); do
        case "${words[i]}" in
            -*) ;;
            *) cmd="${words[i]}"; break ;;
        esac
    done

    if [[ -z "$cmd" ]]; then
        if [[ "$cur" == -* ]]; then
            mapfile -t COMPREPLY < <(compgen -W "-h --help -V --version --verbose" -- "$cur")
        else
            mapfile -t COMPREPLY < <(compgen -W "$verbs" -- "$cur")
        fi
        return
    fi

    case "$cmd" in
        install|reinstall|upgrade|update)
            if [[ "$cur" == -* ]]; then
                mapfile -t COMPREPLY < <(compgen -W "--skip --no-deps --force --dry-run --no-backup --no-verify --allow-online-plugin-sync --post-install-hook --install-follows-symlinks --dest-dir -y --assumeyes --yes -h --help" -- "$cur")
            else
                mapfile -t COMPREPLY < <(compgen -W "$pkgs $groups" -- "$cur")
            fi
            ;;
        resolve)
            if [[ "$cur" == -* ]]; then
                mapfile -t COMPREPLY < <(compgen -W "--skip --no-deps --force -h --help" -- "$cur")
            else
                mapfile -t COMPREPLY < <(compgen -W "$pkgs $groups" -- "$cur")
            fi
            ;;
        info|describe)
            mapfile -t COMPREPLY < <(compgen -W "$pkgs $groups -h --help" -- "$cur")
            ;;
        list)
            if [[ "$cur" == -* ]]; then
                mapfile -t COMPREPLY < <(compgen -W "--groups --tag --installed -h --help" -- "$cur")
            elif [[ " ${words[*]} " == *" --groups "* ]]; then
                mapfile -t COMPREPLY < <(compgen -W "$list_groups" -- "$cur")
            else
                mapfile -t COMPREPLY < <(compgen -W "$pkgs" -- "$cur")
            fi
            ;;
        search)
            [[ "$cur" == -* ]] && mapfile -t COMPREPLY < <(compgen -W "--tag -h --help" -- "$cur")
            ;;
        doctor)
            mapfile -t COMPREPLY < <(compgen -W "-h --help" -- "$cur")
            ;;
        clean)
            mapfile -t COMPREPLY < <(compgen -W "--logs --pending --all --font-backups -h --help" -- "$cur")
            ;;
        completion)
            mapfile -t COMPREPLY < <(compgen -W "bash -h --help" -- "$cur")
            ;;
        snapshot)
            local sub="" j
            for (( j=i+1; j < cword; j++ )); do
                case "${words[j]}" in
                    -*) ;;
                    *) sub="${words[j]}"; break ;;
                esac
            done
            if [[ -z "$sub" ]]; then
                if [[ "$cur" == -* ]]; then
                    mapfile -t COMPREPLY < <(compgen -W "-h --help" -- "$cur")
                else
                    mapfile -t COMPREPLY < <(compgen -W "create restore list" -- "$cur")
                fi
            elif [[ "$sub" == "restore" && "$cur" != -* ]]; then
                __loadout_filedir
            else
                mapfile -t COMPREPLY < <(compgen -W "--dest-dir -h --help" -- "$cur")
            fi
            ;;
    esac
}
complete -F _loadout_complete loadout
complete -F _loadout_complete ./loadout
"""


def _render_bash_completion(registry):
    """Build the static bash completion script with registry names baked in."""
    pkgs = sorted(n for n, e in registry.items() if not n.startswith("@") and e.get("kind") != "group")
    groups = sorted(n for n in registry if n.startswith("@"))
    # Synthetic groups expand at runtime (not registry keys) but are valid CLI names.
    all_groups = sorted(set(groups) | set(_SYNTHETIC_GROUPS) | {"all"})
    list_groups = sorted(set(groups) | set(_SYNTHETIC_GROUPS))
    tags = sorted({t for e in registry.values() for t in e.get("tags", [])})
    return (
        _BASH_COMPLETION_TEMPLATE.replace("__PKGS__", " ".join(pkgs))
        .replace("__GROUPS__", " ".join(all_groups))
        .replace("__LIST_GROUPS__", " ".join(list_groups))
        .replace("__TAGS__", " ".join(tags))
    )


@cli.command(name="completion", short_help="Emit a static shell completion script.")
@click.argument("shell", type=click.Choice(["bash"]))
@click.pass_context
def cli_completion(ctx, shell):
    """Print a shell completion script to stdout (currently bash only).

    The output is a static snapshot meant to be saved to a file and sourced at
    shell startup (e.g. bash/global/completions/loadout.bash) -- not eval'd live.
    Regenerate it when the CLI verbs/flags or the package registry change.
    """
    click.echo(_render_bash_completion(ctx.obj["registry"]), nl=False)
    ctx.exit(0)


def main(argv):
    signal.signal(signal.SIGINT, _sigint_handler)
    # Guarantee the terminal cursor is restored on exit -- Rich transient progress
    # bars can leave it hidden on remote terminals (see _show_cursor docstring).
    atexit.register(_show_cursor)

    try:
        rc = cli.main(args=list(argv), prog_name="loadout", standalone_mode=False)
    except click.exceptions.UsageError as exc:
        exc.show()
        return exc.exit_code or 2
    except click.exceptions.Abort:
        return 130
    except click.exceptions.ClickException as exc:
        exc.show()
        return exc.exit_code or 1
    except InstallRefused as exc:
        # Raised outside a run_install_step row (an unwritable install root,
        # snapshot target): a refusal, not a crash.
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except ContentVerificationError as exc:
        # The content manifest is the tamper-evidence boundary. When it trips, say so in
        # plain words -- a Python traceback is the worst possible way to report that the
        # bytes on disk do not match the signed release. Print what DID happen first:
        # earlier phases completed, and their rows were otherwise never shown.
        if INSTALL_RESULTS:
            print_install_results()
            print_install_blockers()
        print(f"\nCONTENT VERIFICATION FAILED: {exc}", file=sys.stderr)
        print(
            "  The payload on disk does not match .content-manifest (or is not listed in it).\n"
            "  Nothing was installed from that file; earlier phases completed and are in\n"
            "  the summary above. The install stopped here.\n"
            "  If this is the nvim plugin stash: it is a release ASSET, not a git payload --\n"
            "  fetch it with ./tools/fetch-stash, which verifies it against the signed release and\n"
            "  records the hash in .content-manifest.fetched.\n"
            "  Otherwise your checkout may be corrupt or modified: re-clone, or re-run\n"
            "  ./build/strip-all-elf-binaries if you changed the payload deliberately.",
            file=sys.stderr,
        )
        return 1
    except SystemExit as exc:
        # SystemExit("some message") carries the MESSAGE in .code. Returning 1 without
        # printing it turns every fail-loud guard (e.g. _validate_registry_gates, which
        # exists precisely to shout when a hardcoded package name goes stale) into a
        # silent exit-1 that tells the user nothing -- every command just goes quiet.
        if exc.code is None:
            return 0
        if isinstance(exc.code, int):
            return exc.code
        print(f"ERROR: {exc.code}", file=sys.stderr)
        return 1
    # In non-standalone mode, click returns the exit code from ctx.exit(...);
    # individual command callbacks return None (their work is the side effect),
    # in which case 0 is success.
    return rc if isinstance(rc, int) else 0


if __name__ == "__main__":
    _rc = 1
    try:
        _rc = main(sys.argv[1:])
    except SystemExit as _se:
        _rc = _se.code if isinstance(_se.code, int) else 1
        _close_run_log(_rc)
        raise
    except BaseException:
        _close_run_log("exception")
        raise
    _close_run_log(_rc)
    sys.exit(_rc)
