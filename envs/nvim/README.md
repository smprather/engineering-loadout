# Neovim Configuration

Layered Neovim configuration for the engineering-loadout offline-first
toolkit. The repo ships a curated set of plugins (Lazy.nvim, locked
versions), 326 prebuilt Tree-sitter parsers, and LSP server entries for
nearly every language Neovim's `vim.lsp.config` can target.

For the install workflow and the prebuilt parser bundle see the top-level
[README](../../README.md). For the architecture deep-dive see
[`docs/ARCHITECTURE.md`](../../docs/ARCHITECTURE.md).

## Layer Dispatcher

`envs/nvim/init.lua` is a thin two-layer dispatcher (`global → user`). The
global layer is managed by loadout; the user layer overrides it without
touching upstream files.

Phases (in order, see `init.lua`):

1. **Config variables.** Source `lua/<layer>/config.lua` for each layer.
   Sets `vim.g.cfg_*` defaults — colorscheme, feature toggles, `offline`
   (offline mode), `online` (network verdict), `swap_dir`, etc. `cfg_online`
   resolves `LOADOUT_ONLINE` → the `$XDG_RUNTIME_DIR/.loadout-net` verdict cache → a
   live 0.15s TCP probe → offline (plugins never stall on timeouts).
2. **Bootstrap lazy.nvim** (offline-safe — if `lazy.nvim` is missing and
   `git` cannot clone it, sets `vim.g.loadout_plugins_enabled = false`
   and continues so the core editor still starts on locked-down machines).
   With no plugin stash and offline, no clone is attempted: plugins are skipped
   with one warning, and lazy.nvim installs nothing that is missing.
3. **Plugin specs.** Collect lazy.nvim specs from each layer's `plugins/`
   directory (or a single `plugins.lua`) via `{ import = "LAYER.plugins" }`.
   `vim.g.loadout_user_plugins_only = true` skips the global ones.
4. **Per-layer `init.lua`.** Source `lua/<layer>/init.lua` for options,
   keymaps, autocmds, and LSP setup.

```
~/.config/nvim/lua/
  global/      ← repo-managed: config.lua, init.lua, plugins/, utils.lua
  user/        ← personal overrides
```

The retired `corp/`, `site/`, `team/`, and `project/` directories are preserved
but not loaded. An install warns when one contains files so its desired content
can be moved into `lua/user/`.

## Bundled Plugins

Repo-managed plugin specs live under `lua/global/plugins/` — one Lua file
per plugin. Versions are locked in `lazy-lock.json`. Notable inclusions:

- `blink.cmp` — completion engine
- `snacks.nvim` — dashboard, picker, notifier (no-argument `nvim` opens the
  dashboard, filetype `snacks_dashboard`)
- `gitsigns.nvim` — git status in the gutter
- `conform.nvim` — formatters
- `nvim-treesitter` (offline parsers via the loadout vendor tree)
- `tokyonight.nvim` — default colorscheme
- `mini.trailspace` — trailing whitespace highlighter
- `lualine.nvim`, `which-key.nvim`, `bufdel.nvim`, `todo-comments.nvim`,
  `indent-blankline.nvim`, `illuminate.nvim`, plus the markdown and
  lazydev plugins

During install, once both a loadout nvim binary and this env-nvim config are
available, `loadout` runs `nvim --headless -n '+Lazy! sync' '+qa'` against the
local/shared plugin stash. That makes the first interactive launch use already
bootstrapped Lazy.nvim and active plugins. Default install stays offline; GitHub
restore requires `--allow-online-plugin-sync`.

## LSP

`envs/nvim/lsp/<server>.lua` files hold one `vim.lsp.config` entry per server.
Coverage is broad — most languages Neovim knows about have an entry here.
Enable in your user layer with `vim.lsp.enable("<server>")`.

The global defaults only enable servers whose command exists on `PATH`. This
keeps env-only installs quiet when optional packages such as `spice-netlist-ls`
or `tclint` have not been installed. The guarded default set includes
loadout-bundled JS/TS support through `ts_ls` when
`typescript-language-server` is installed.

## Tree-sitter — Offline

326 prebuilt parsers ship in `treesitter/prebuilt/<platform>/`. The
installer decompresses matching parsers to
`<prefix>/share/nvim/tree-sitter-parsers/parser/*.so` (`<prefix>` is the install
root, default `~/.local/share/loadout`) and copies queries,
parser-info, registry cache, and build-info into the same tree. Neovim
v0.12+ appends that directory to `runtimepath` and starts native
Tree-sitter highlighting offline.

Rebuild the full set with `./build/treesitter/build_parsers` from the repo root.

## Sanity Check

```bash
XDG_CACHE_HOME="${TMPDIR:-/tmp}/nvim-cache" XDG_STATE_HOME="${TMPDIR:-/tmp}/nvim-state" \
  nvim --headless +qa
```

Use temp writable XDG dirs when checking config from sandboxes whose `$HOME`
is read-only.
