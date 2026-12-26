return {
    "folke/tokyonight.nvim",
    lazy = false,
    priority = 1000,
    dependencies = {
        {
            "xiyaowong/transparent.nvim",
            lazy = false,
            opts = {
                extra_groups  = { "NormalFloat", "NvimTreeNormal" },
                exclude_groups = {},
            },
        },
    },
    config = function()
        require("tokyonight").setup({
            style       = "night",
            transparent = true,
            styles      = {
                sidebars = "transparent",
                floats   = "transparent",
                comments = { italic = true },
            },
        })
        -- A scheme that will not load must not leave the editor unstyled.
        if not pcall(vim.cmd.colorscheme, vim.g.cfg_colorscheme or "tokyonight-night") then
            vim.cmd.colorscheme("tokyonight-night")
        end
        vim.api.nvim_set_hl(0, "Comment",                    { fg = "#EECC99" })
        vim.api.nvim_set_hl(0, "DiagnosticUnderlineError",   { sp = "Red",  undercurl = true })
        vim.api.nvim_set_hl(0, "DiagnosticUnderlineWarn",    { sp = "Cyan", undercurl = true })
    end,
}
