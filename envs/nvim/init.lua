-- Phase 0: Must be set before lazy.nvim and before any plugin spec evaluates them.
vim.g.mapleader      = " "
vim.g.maplocalleader = " "
vim.g.loaded_netrw       = 1
vim.g.loaded_netrwPlugin = 1

local LAYERS = { "global", "user" }

local function layer_dir(layer)
    return vim.fn.stdpath("config") .. "/lua/" .. layer
end
local function source_layer(layer, mod)
    -- A missing layer module is normal (most layers are user-created); any
    -- other failure is a broken layer file and must not vanish silently.
    local name = layer .. "." .. mod
    local ok, err = pcall(require, name)
    if not ok and not tostring(err):find("module '" .. name .. "' not found", 1, true) then
        vim.schedule(function()
            vim.notify(("loadout layer '%s' failed to load:\n%s"):format(name, err), vim.log.levels.WARN)
        end)
    end
end

-- Phase 1: Config variables — global defaults, then user overrides.
for _, layer in ipairs(LAYERS) do
    source_layer(layer, "config")
end

-- Phase 2: Bootstrap lazy.nvim (offline-safe: skips plugin setup if git clone fails).
--
-- With an offline stash installed, lazy.nvim is cloned FROM THE STASH and every plugin
-- resolves through it (see loadout_git_opts below) -- no github, no network. Without a
-- stash, this is the stock upstream bootstrap and online installs behave as before.
local loadout_paths = require("global.paths")
local loadout_stash = loadout_paths.stash()
local have_git = loadout_paths.ensure_git()   -- private git for nvim only; never on the user's PATH

local lazypath = vim.fn.stdpath("data") .. "/lazy/lazy.nvim"
local loadout_plugins_enabled = true
if not (vim.uv or vim.loop).fs_stat(lazypath) then
    local out
    local clone_ok = false
    -- No stash and offline: the only clone source is github, so do not try.
    local offline = not loadout_stash and not vim.g.cfg_online
    if have_git and not offline then
        local lazy_url = loadout_stash
            and (loadout_stash .. "/folke/lazy.nvim.git")
            or "https://github.com/folke/lazy.nvim.git"
        -- From the local stash mirror: NO --filter -- a partial clone cannot
        -- be served by the stash's shallow mirrors (the clone hangs; see the
        -- filter=false note below), and a local clone hardlinks objects
        -- anyway. The blob filter is upstream-only, where --branch=stable
        -- also lives (a local mirror has no such branch).
        local clone
        if loadout_stash then
            clone = { "git", "clone", lazy_url, lazypath }
        else
            clone = { "git", "clone", "--filter=blob:none", "--branch=stable", lazy_url, lazypath }
        end
        -- Bounded wait: a stalled clone must not hang startup forever.
        local ok, res = pcall(function()
            return vim.system(clone, { text = true }):wait(120000)
        end)
        if ok and res.code == 0 then
            clone_ok = true
        else
            out = ok and (res.stderr or "clone timed out") or tostring(res)
            -- Remove the partial clone: leaving it behind makes the fs_stat
            -- above treat a broken tree as installed on every later start.
            pcall(vim.fn.delete, lazypath, "rf")
        end
    end
    -- No git at all: a git-less system() would raise E475 and abort this
    -- file, so options, keymaps and LSP would never load. Skip plugins.
    if not clone_ok then
        loadout_plugins_enabled = false
        vim.g.loadout_lazy_bootstrap_error = out
            or (not have_git and "no git found (system or loadout git-nvim)")
            or "offline and no plugin stash"
        local why = (not have_git and " (no git found)")
            or (offline and " (offline and no plugin stash)")
            or ""
        vim.api.nvim_create_autocmd("VimEnter", {
            once     = true,
            callback = function()
                vim.notify("lazy.nvim unavailable" .. why .. "; plugin setup skipped", vim.log.levels.WARN)
            end,
        })
    end
end
vim.g.loadout_plugins_enabled = loadout_plugins_enabled

-- Phase 3: Collect plugin specs from all layers that have a plugins/ dir.
if loadout_plugins_enabled then
    vim.opt.rtp:prepend(lazypath)

    local specs = {}
    for _, layer in ipairs(LAYERS) do
        -- loadout_user_plugins_only (user/config.lua) drops the bundled set.
        -- A layer may use a plugins/ directory or a single plugins.lua.
        local skip = layer == "global" and vim.g.loadout_user_plugins_only
        local base = layer_dir(layer) .. "/plugins"
        if not skip and (vim.fn.isdirectory(base) == 1 or vim.fn.filereadable(base .. ".lua") == 1) then
            table.insert(specs, { import = layer .. ".plugins" })
        end
    end

    -- Point lazy at the offline stash when one exists: plugins are then cloned from
    -- local bare mirrors and `:Lazy update` fetches from them. url_format receives the
    -- plugin's "owner/repo" shorthand, which is exactly how the stash is laid out.
    -- filter=false is load-bearing, not a preference. lazy defaults to
    -- `--filter=blob:none` (a partial clone), which git CANNOT serve from a shallow
    -- local mirror -- the clone hangs forever, and the stash's catalog mirrors are
    -- shallow (full history for all 55 would triple the payload). A partial clone buys
    -- nothing from a local path anyway: git hardlinks the objects instead of copying.
    local loadout_git_opts = loadout_stash
        and { url_format = loadout_stash .. "/%s.git", filter = false }
        or nil

    require("lazy").setup(specs, {
        git = loadout_git_opts,
        -- Same rule as the bootstrap: never fetch missing plugins from github
        -- while offline.
        install = { missing = loadout_stash ~= nil or vim.g.cfg_online == true },
        checker = {
            enabled = vim.g.cfg_online and not vim.g.cfg_offline,
            notify  = vim.g.cfg_online and not vim.g.cfg_offline,
        },
        ui = {
            icons = vim.g.have_nerd_font and {} or {
                cmd     = "⌘", config  = "🛠", event   = "📅", ft      = "📂",
                init    = "⚙", keys    = "🗝", plugin  = "🔌", runtime = "💻",
                require = "🌙", source  = "📄", start   = "🚀", task    = "📌",
                lazy    = "💤 ",
            },
        },
        performance = {
            rtp = {
                disabled_plugins = {
                    "matchit", "matchparen", "netrwPlugin",
                    "tarPlugin", "tohtml", "tutor", "zipPlugin",
                },
            },
        },
    })
else
    vim.api.nvim_create_user_command("Lazy", function()
        vim.notify("lazy.nvim unavailable; plugin setup skipped", vim.log.levels.WARN)
    end, {})
end

-- Phase 4: Behavior — options, keymaps, autocmds, LSP (global first, then user overrides).
for _, layer in ipairs(LAYERS) do
    source_layer(layer, "init")
end

-- vim: tabstop=4 softtabstop=4 shiftwidth=4 expandtab
