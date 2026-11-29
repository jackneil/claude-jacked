// Tailwind CSS config for the dashboard. scripts/build_css.sh reads this file
// and writes css/tailwind.css. Run that script after you change this file, or
// after an edit adds or removes a class-like word in a page or a script
// (scripts/tailwind_inputs.py defines the words).
//
// The theme is the config that index.html gave the Play runtime before this
// build replaced it.
module.exports = {
    content: {
        relative: true,
        files: ['./*.html', './js/**/*.js', '!./js/vendor/**'],
    },
    darkMode: 'class',
    theme: {
        extend: {
            colors: {
                slate: {
                    850: '#172033',
                },
            },
        },
    },
    // Each class below reaches the page through a run-time value: a variable,
    // a map, a constant or a ternary that a script puts into a class context.
    // The CLI also finds each one as a whole word in the source, so this list
    // is the audit record and a guard: a class stays in the CSS when its
    // source changes shape. Each entry names the file and the symbol (a
    // constant, a variable, a map key or a function) that holds the literal,
    // and where the value lands. One entry for each class, at its first
    // source. tests/unit/test_web_tailwind_classes.py checks that the symbol
    // and the class are still in that file.
    safelist: [
        'bg-blue-900', // js/app.js colors.info: toast color map
        'border-blue-700', // js/app.js colors.info: toast color map
        'text-blue-200', // js/app.js colors.info: toast color map
        'bg-green-900', // js/app.js colors.success: toast color map
        'border-green-700', // js/app.js colors.success: toast color map
        'text-green-200', // js/app.js colors.success: toast color map
        'bg-red-900', // js/app.js colors.error: toast color map
        'border-red-700', // js/app.js colors.error: toast color map
        'text-red-200', // js/app.js colors.error: toast color map
        'bg-yellow-900', // js/app.js colors.warning: toast color map
        'border-yellow-700', // js/app.js colors.warning: toast color map
        'text-yellow-200', // js/app.js colors.warning: toast color map
        'border', // js/app.js showToast(): toast class, joined with the color map
        'rounded-lg', // js/app.js showToast(): toast class, joined with the color map
        'px-4', // js/app.js showToast(): toast class, joined with the color map
        'py-3', // js/app.js showToast(): toast class, joined with the color map
        'text-sm', // js/app.js showToast(): toast class, joined with the color map
        'shadow-lg', // js/app.js showToast(): toast class, joined with the color map
        'max-w-full', // js/app.js showToast(): toast class, joined with the color map
        'md:max-w-sm', // js/app.js showToast(): toast class, joined with the color map
        'text-xs', // js/components/accounts.js renderPlanLabel(): its cls, plan label cls
        'text-slate-400', // js/components/accounts.js renderPlanLabel(): its cls, plan label cls
        'underline', // js/components/accounts.js renderPlanLabel(): its cls, plan label cls
        'decoration-dotted', // js/components/accounts.js renderPlanLabel(): its cls, plan label cls
        'underline-offset-2', // js/components/accounts.js renderPlanLabel(): its cls, plan label cls
        'cursor-help', // js/components/accounts.js renderPlanLabel(): its cls, plan label cls
        'text-teal-500', // js/components/accounts.js renderCacheAge(): countdown cls, used in js/utils.js
        'text-slate-300', // js/components/accounts.js renderAccountMenuItem(): its color, menu item default color
        'hover:bg-slate-700/60', // js/components/accounts.js renderAccountMenuItem(): its color, menu item default color
        'text-red-400', // js/components/accounts.js renderAccountMenu(): delete menu item color
        'hover:text-red-300', // js/components/accounts.js renderAccountMenu(): delete menu item color
        'hover:bg-red-900/30', // js/components/accounts.js renderAccountMenu(): delete menu item color
        'px-3', // js/components/accounts.js renderActionButtons(): its base, Use button base
        'py-1.5', // js/components/accounts.js renderActionButtons(): its base, Use button base
        'bg-teal-600/20', // js/components/accounts.js renderActionButtons(): its base, Use button base
        'text-teal-400', // js/components/accounts.js renderActionButtons(): its base, Use button base
        'border-teal-600/30', // js/components/accounts.js renderActionButtons(): its base, Use button base
        'rounded', // js/components/accounts.js renderActionButtons(): its base, Use button base
        'font-medium', // js/components/accounts.js renderActionButtons(): its base, Use button base
        'transition', // js/components/accounts.js renderActionButtons(): its base, Use button base
        'hover:bg-teal-600/40', // js/components/accounts.js setActiveHtml: Use button hover, after ${base}
        'opacity-60', // js/components/accounts.js disabledClass
        'rotate-180', // js/components/analytics.js _section(): section chevron ternary
        'rounded-b-lg', // js/components/analytics.js _section(): section body ternary
        'hidden', // js/components/analytics.js _section(): section body ternary
        'text-teal-300', // js/components/analytics.js renderAnalytics(): sub-tab ternary
        'hover:text-white', // js/components/analytics.js renderAnalytics(): sub-tab ternary
        'hover:bg-slate-800', // js/components/analytics.js renderAnalytics(): sub-tab ternary
        'bg-blue-600', // js/components/analytics.js _loadUsageAnalytics(): usage tab ternary
        'text-white', // js/components/analytics.js _loadUsageAnalytics(): usage tab ternary
        'text-green-400', // js/components/analytics.js renderHookStats(): its c, hook success color
        'text-yellow-400', // js/components/analytics.js renderHookStats(): its c, hook success color
        'border-t', // js/components/auto-swap.js renderDecisionLogTable(): rowClass of a decision row
        'border-slate-700/30', // js/components/auto-swap.js renderDecisionLogTable(): rowClass of a decision row
        'cursor-pointer', // js/components/auto-swap.js renderDecisionLogTable(): rowClass of a decision row
        'hover:bg-slate-800/50', // js/components/auto-swap.js renderDecisionLogTable(): rowClass of a decision row
        'bg-amber-900/30', // js/components/codex-add-flow.js CODEX_ADD_REFUSED_CLASS
        'border-amber-700', // js/components/codex-add-flow.js CODEX_ADD_REFUSED_CLASS
        'text-amber-200', // js/components/codex-add-flow.js CODEX_ADD_REFUSED_CLASS
        'space-y-1', // js/components/codex-add-flow.js CODEX_ADD_REFUSED_CLASS
        'font-mono', // js/components/codex-add-flow.js CODEX_ADD_CODE_CLASS
        'text-amber-100', // js/components/codex-add-flow.js CODEX_ADD_CODE_CLASS
        'bg-green-900/50', // js/components/installations.js renderGlobalInstallationCard(): its color, hook chip color
        'text-green-300', // js/components/installations.js renderGlobalInstallationCard(): its color, hook chip color
        'bg-slate-800', // js/components/installations.js renderGlobalInstallationCard(): its color, hook chip color
        'text-slate-500', // js/components/installations.js renderGlobalInstallationCard(): its color, hook chip color
        'border-slate-700', // js/components/installations.js renderGlobalInstallationCard(): its color, hook chip color
        'bg-blue-900/50', // js/components/installations.js renderGlobalInstallationCard(): its color, knowledge chip color
        'text-blue-300', // js/components/installations.js renderGlobalInstallationCard(): its color, knowledge chip color
        'bg-violet-900/50', // js/components/installations.js renderGlobalInstallationCard(): its color, skill chip color
        'text-violet-300', // js/components/installations.js renderGlobalInstallationCard(): its color, skill chip color
        'border-violet-700', // js/components/installations.js renderGlobalInstallationCard(): its color, skill chip color
        'bg-red-900/30', // js/components/installations-lessons.js strikeColor
        'border-red-700/50', // js/components/installations-lessons.js strikeColor
        'bg-yellow-900/30', // js/components/installations-lessons.js strikeColor
        'border-yellow-700/50', // js/components/installations-lessons.js strikeColor
        'bg-slate-700/50', // js/components/installations-lessons.js strikeColor
        'border-slate-600/50', // js/components/installations-lessons.js strikeColor
        'bg-red-900/10', // js/components/logs-hooks.js loadHookLogsData(): hook row ternaries
        'text-red-300', // js/components/logs-server.js _SRV_LEVEL_CLASS.CRITICAL: _SRV_LEVEL_CLASS
        'font-bold', // js/components/logs-server.js _SRV_LEVEL_CLASS.CRITICAL: _SRV_LEVEL_CLASS
        'text-amber-400', // js/components/logs-server.js _SRV_LEVEL_CLASS.WARNING: _SRV_LEVEL_CLASS
        'py-0.5', // js/components/logs-server.js _srvCreateLine(): log line class, joined with filterCls
        'hover:bg-slate-900/50', // js/components/logs-server.js _srvCreateLine(): log line class, joined with filterCls
        'break-all', // js/components/logs-server.js _srvCreateLine(): log line class, joined with filterCls
        'w-2', // js/components/logs-server.js _srvTogglePause(): server pause dot, paused
        'h-2', // js/components/logs-server.js _srvTogglePause(): server pause dot, paused
        'rounded-full', // js/components/logs-server.js _srvTogglePause(): server pause dot, paused
        'bg-amber-400', // js/components/logs-server.js _srvTogglePause(): server pause dot, paused
        'bg-green-400', // js/components/logs-server.js _srvTogglePause(): server pause dot, live
        'bg-red-800', // js/components/logs.js showLogsToast(): logs toast ternary
        'text-red-100', // js/components/logs.js showLogsToast(): logs toast ternary
        'border-red-600', // js/components/logs.js showLogsToast(): logs toast ternary
        'bg-green-800', // js/components/logs.js showLogsToast(): logs toast ternary
        'text-green-100', // js/components/logs.js showLogsToast(): logs toast ternary
        'border-green-600', // js/components/logs.js showLogsToast(): logs toast ternary
        'border-t-2', // js/components/logs.js renderLogs(): log sub-tab ternary, active
        'border-x', // js/components/logs.js renderLogs(): log sub-tab ternary, active
        'border-t-blue-500', // js/components/logs.js renderLogs(): log sub-tab ternary, active
        'border-x-slate-700', // js/components/logs.js renderLogs(): log sub-tab ternary, active
        '-mb-px', // js/components/logs.js renderLogs(): log sub-tab ternary, active
        'hover:text-slate-200', // js/components/logs.js renderLogs(): log sub-tab ternary, idle
        'bg-green-900/30', // js/components/oauth-flows.js OAUTH_SUCCESS_CLASS
        'bg-blue-900/30', // js/components/oauth-flows.js OAUTH_ACCENT_BLUE.banner
        'flex', // js/components/oauth-flows.js OAUTH_ACCENT_BLUE.banner
        'items-center', // js/components/oauth-flows.js OAUTH_ACCENT_BLUE.banner
        'gap-3', // js/components/oauth-flows.js OAUTH_ACCENT_BLUE.banner
        'mt-1', // js/components/oauth-flows.js OAUTH_ACCENT_BLUE.subtitle
        'inline-block', // js/components/oauth-flows.js OAUTH_ACCENT_BLUE.link
        'hover:text-blue-200', // js/components/oauth-flows.js OAUTH_ACCENT_BLUE.link
        'mt-2', // js/components/oauth-flows.js OAUTH_ACCENT_BLUE.link
        'bg-orange-900/30', // js/components/oauth-flows.js OAUTH_ACCENT_ORANGE.banner
        'border-orange-700', // js/components/oauth-flows.js OAUTH_ACCENT_ORANGE.banner
        'text-orange-200', // js/components/oauth-flows.js OAUTH_ACCENT_ORANGE.banner
        'text-orange-300', // js/components/oauth-flows.js OAUTH_ACCENT_ORANGE.subtitle
        'hover:text-orange-200', // js/components/oauth-flows.js OAUTH_ACCENT_ORANGE.link
        'flex-1', // js/components/oauth-flows.js OAUTH_CODE_INPUT_CLASS
        'min-w-0', // js/components/oauth-flows.js OAUTH_CODE_INPUT_CLASS
        'bg-slate-900', // js/components/oauth-flows.js OAUTH_CODE_INPUT_CLASS
        'border-slate-600', // js/components/oauth-flows.js OAUTH_CODE_INPUT_CLASS
        'px-2', // js/components/oauth-flows.js OAUTH_CODE_INPUT_CLASS
        'py-1', // js/components/oauth-flows.js OAUTH_CODE_INPUT_CLASS
        'placeholder-slate-500', // js/components/oauth-flows.js OAUTH_CODE_INPUT_CLASS
        'focus:outline-none', // js/components/oauth-flows.js OAUTH_CODE_INPUT_CLASS
        'focus:border-blue-500', // js/components/oauth-flows.js OAUTH_CODE_INPUT_CLASS
        'hover:bg-blue-500', // js/components/oauth-flows.js OAUTH_CODE_BUTTON_CLASS
        'active:scale-[0.96]', // js/components/oauth-flows.js OAUTH_CODE_BUTTON_CLASS
        'disabled:opacity-40', // js/components/oauth-flows.js OAUTH_CODE_BUTTON_CLASS
        'disabled:cursor-not-allowed', // js/components/oauth-flows.js OAUTH_CODE_BUTTON_CLASS
        'cursor-not-allowed', // js/components/remote-access.js rowState
        'border-blue-500', // js/components/remote-access.js _remoteAccessScopePickerHTML(): tailnet row ternary
        'bg-blue-900/20', // js/components/remote-access.js _remoteAccessScopePickerHTML(): tailnet row ternary
        'hover:border-slate-600', // js/components/remote-access.js _remoteAccessScopePickerHTML(): tailnet row ternary
        'border-red-500', // js/components/remote-access.js _remoteAccessScopePickerHTML(): all-interfaces row ternary
        'bg-red-900/20', // js/components/remote-access.js _remoteAccessScopePickerHTML(): all-interfaces row ternary
        'border-red-900/40', // js/components/remote-access.js _remoteAccessScopePickerHTML(): all-interfaces row ternary
        'hover:border-red-700', // js/components/remote-access.js _remoteAccessScopePickerHTML(): all-interfaces row ternary
        'text-slate-600', // js/components/sessions.js renderSessionLookupResult(): age cls, used in js/utils.js
        'border-slate-700/50', // js/components/settings.js _integrityPanel(): integrity tone
        'bg-slate-900/50', // js/components/settings.js _integrityPanel(): integrity tone
        'border-yellow-600/50', // js/components/settings.js _integrityPanel(): integrity tone
        'bg-yellow-900/20', // js/components/settings.js _integrityPanel(): integrity tone
        'flex-shrink-0', // js/components/settings.js labelClasses: joined at js/components/settings.js
        'bg-blue-700', // js/components/settings.js renderList(): permission scope ternary
        'bg-slate-700', // js/components/settings.js renderList(): permission scope ternary
        'ring-2', // js/components/settings.js renderAppearanceTab(): appearance ternary
        'ring-blue-500', // js/components/settings.js renderAppearanceTab(): appearance ternary
        'w-full', // js/components/settings.js OAUTH_BROWSER_SELECT_CLASS
        'py-2', // js/components/settings.js OAUTH_BROWSER_SELECT_CLASS
        'mb-3', // js/components/settings.js renderOAuthBrowserCard(): _oauthBrowserText class
        'text-balance', // js/components/settings.js renderOAuthBrowserCard(): _oauthBrowserText class
        'text-pretty', // js/components/settings.js renderOAuthBrowserCard(): _oauthBrowserText class
        'bg-teal-900/30', // js/components/usage-overview.js bgColor
        'border-teal-800', // js/components/usage-overview.js bgColor
        'border-yellow-800', // js/components/usage-overview.js bgColor
        'border-red-800', // js/components/usage-overview.js bgColor
        'text-slate-100', // js/components/usage.js usageTextClass(): (America 250), used in js/components/accounts.js and usage.js
        'opacity-40', // js/components/usage.js trackDim
        'w-3.5', // js/usage-card-patch.js _usageCreateIcon(): usage status icon, setAttribute
        'h-3.5', // js/usage-card-patch.js _usageCreateIcon(): usage status icon, setAttribute
    ],
};
