// Tailwind CSS config for the dashboard. scripts/build_css.sh reads this file
// and writes css/tailwind.css. Run that script after you change this file or
// a class in a page or a script.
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
    // source. tests/unit/test_web_tailwind_build.py checks that the symbol
    // and the class are still in that file.
    safelist: [
        'bg-blue-900', // js/app.js colors.info: toast color map, used in js/app.js
        'border-blue-700', // js/app.js colors.info: toast color map, used in js/app.js
        'text-blue-200', // js/app.js colors.info: toast color map, used in js/app.js
        'bg-green-900', // js/app.js colors.success: toast color map, used in js/app.js
        'border-green-700', // js/app.js colors.success: toast color map, used in js/app.js
        'text-green-200', // js/app.js colors.success: toast color map, used in js/app.js
        'bg-red-900', // js/app.js colors.error: toast color map, used in js/app.js
        'border-red-700', // js/app.js colors.error: toast color map, used in js/app.js
        'text-red-200', // js/app.js colors.error: toast color map, used in js/app.js
        'bg-yellow-900', // js/app.js colors.warning: toast color map, used in js/app.js
        'border-yellow-700', // js/app.js colors.warning: toast color map, used in js/app.js
        'text-yellow-200', // js/app.js colors.warning: toast color map, used in js/app.js
        'border', // js/app.js showToast(): toast class, joined with the color map
        'rounded-lg', // js/app.js showToast(): toast class, joined with the color map
        'px-4', // js/app.js showToast(): toast class, joined with the color map
        'py-3', // js/app.js showToast(): toast class, joined with the color map
        'text-sm', // js/app.js showToast(): toast class, joined with the color map
        'shadow-lg', // js/app.js showToast(): toast class, joined with the color map
        'max-w-full', // js/app.js showToast(): toast class, joined with the color map
        'md:max-w-sm', // js/app.js showToast(): toast class, joined with the color map
        'text-xs', // js/components/accounts.js cls: plan label cls, used in js/components/accounts.js
        'text-slate-400', // js/components/accounts.js cls: plan label cls, used in js/components/accounts.js
        'underline', // js/components/accounts.js cls: plan label cls, used in js/components/accounts.js
        'decoration-dotted', // js/components/accounts.js cls: plan label cls, used in js/components/accounts.js
        'underline-offset-2', // js/components/accounts.js cls: plan label cls, used in js/components/accounts.js
        'cursor-help', // js/components/accounts.js cls: plan label cls, used in js/components/accounts.js
        'text-teal-500', // js/components/accounts.js renderCacheAge(): countdown cls, used in js/utils.js
        'text-slate-300', // js/components/accounts.js color: menu item default color, used in js/components/accounts.js
        'hover:bg-slate-700/60', // js/components/accounts.js color: menu item default color, used in js/components/accounts.js
        'text-red-400', // js/components/accounts.js renderAccountMenu(): delete menu item color, used in js/components/accounts.js
        'hover:text-red-300', // js/components/accounts.js renderAccountMenu(): delete menu item color, used in js/components/accounts.js
        'hover:bg-red-900/30', // js/components/accounts.js renderAccountMenu(): delete menu item color, used in js/components/accounts.js
        'px-3', // js/components/accounts.js base: Use button base, used in js/components/accounts.js
        'py-1.5', // js/components/accounts.js base: Use button base, used in js/components/accounts.js
        'bg-teal-600/20', // js/components/accounts.js base: Use button base, used in js/components/accounts.js
        'text-teal-400', // js/components/accounts.js base: Use button base, used in js/components/accounts.js
        'border-teal-600/30', // js/components/accounts.js base: Use button base, used in js/components/accounts.js
        'rounded', // js/components/accounts.js base: Use button base, used in js/components/accounts.js
        'font-medium', // js/components/accounts.js base: Use button base, used in js/components/accounts.js
        'transition', // js/components/accounts.js base: Use button base, used in js/components/accounts.js
        'hover:bg-teal-600/40', // js/components/accounts.js setActiveHtml: Use button hover, after ${base}
        'opacity-60', // js/components/accounts.js disabledClass: disabledClass, used in js/components/accounts.js
        'rotate-180', // js/components/analytics.js _section(): section chevron ternary
        'rounded-b-lg', // js/components/analytics.js _section(): section body ternary
        'hidden', // js/components/analytics.js _section(): section body ternary
        'text-teal-300', // js/components/analytics.js renderAnalytics(): sub-tab ternary, used in js/components/analytics.js
        'hover:text-white', // js/components/analytics.js renderAnalytics(): sub-tab ternary, used in js/components/analytics.js
        'hover:bg-slate-800', // js/components/analytics.js renderAnalytics(): sub-tab ternary, used in js/components/analytics.js
        'bg-blue-600', // js/components/analytics.js _loadUsageAnalytics(): usage tab ternary, used in js/components/analytics.js
        'text-white', // js/components/analytics.js _loadUsageAnalytics(): usage tab ternary, used in js/components/analytics.js
        'text-green-400', // js/components/analytics.js c: hook success color, used in js/components/analytics.js
        'text-yellow-400', // js/components/analytics.js c: hook success color, used in js/components/analytics.js
        'border-t', // js/components/auto-swap.js renderDecisionLogTable(): rowClass of a decision row
        'border-slate-700/30', // js/components/auto-swap.js renderDecisionLogTable(): rowClass of a decision row
        'cursor-pointer', // js/components/auto-swap.js renderDecisionLogTable(): rowClass of a decision row
        'hover:bg-slate-800/50', // js/components/auto-swap.js renderDecisionLogTable(): rowClass of a decision row
        'bg-amber-900/30', // js/components/codex-add-flow.js CODEX_ADD_REFUSED_CLASS: CODEX_ADD_REFUSED_CLASS, used in js/components/codex-add-flow.js
        'border-amber-700', // js/components/codex-add-flow.js CODEX_ADD_REFUSED_CLASS: CODEX_ADD_REFUSED_CLASS, used in js/components/codex-add-flow.js
        'text-amber-200', // js/components/codex-add-flow.js CODEX_ADD_REFUSED_CLASS: CODEX_ADD_REFUSED_CLASS, used in js/components/codex-add-flow.js
        'space-y-1', // js/components/codex-add-flow.js CODEX_ADD_REFUSED_CLASS: CODEX_ADD_REFUSED_CLASS, used in js/components/codex-add-flow.js
        'font-mono', // js/components/codex-add-flow.js CODEX_ADD_CODE_CLASS: CODEX_ADD_CODE_CLASS, used in js/components/codex-add-flow.js
        'text-amber-100', // js/components/codex-add-flow.js CODEX_ADD_CODE_CLASS: CODEX_ADD_CODE_CLASS, used in js/components/codex-add-flow.js
        'bg-green-900/50', // js/components/installations.js color: hook chip color, used in js/components/installations.js
        'text-green-300', // js/components/installations.js color: hook chip color, used in js/components/installations.js
        'bg-slate-800', // js/components/installations.js color: hook chip color, used in js/components/installations.js
        'text-slate-500', // js/components/installations.js color: hook chip color, used in js/components/installations.js
        'border-slate-700', // js/components/installations.js color: hook chip color, used in js/components/installations.js
        'bg-blue-900/50', // js/components/installations.js color: knowledge chip color, used in js/components/installations.js
        'text-blue-300', // js/components/installations.js color: knowledge chip color, used in js/components/installations.js
        'bg-violet-900/50', // js/components/installations.js color: skill chip color, used in js/components/installations.js
        'text-violet-300', // js/components/installations.js color: skill chip color, used in js/components/installations.js
        'border-violet-700', // js/components/installations.js color: skill chip color, used in js/components/installations.js
        'bg-red-900/30', // js/components/installations.js strikeColor: strikeColor, used in js/components/installations.js
        'border-red-700/50', // js/components/installations.js strikeColor: strikeColor, used in js/components/installations.js
        'bg-yellow-900/30', // js/components/installations.js strikeColor: strikeColor, used in js/components/installations.js
        'border-yellow-700/50', // js/components/installations.js strikeColor: strikeColor, used in js/components/installations.js
        'bg-slate-700/50', // js/components/installations.js strikeColor: strikeColor, used in js/components/installations.js
        'border-slate-600/50', // js/components/installations.js strikeColor: strikeColor, used in js/components/installations.js
        'bg-red-900/10', // js/components/logs-hooks.js loadHookLogsData(): hook row ternaries
        'text-red-300', // js/components/logs-server.js _SRV_LEVEL_CLASS.CRITICAL: _SRV_LEVEL_CLASS, used in js/components/logs-server.js
        'font-bold', // js/components/logs-server.js _SRV_LEVEL_CLASS.CRITICAL: _SRV_LEVEL_CLASS, used in js/components/logs-server.js
        'text-amber-400', // js/components/logs-server.js _SRV_LEVEL_CLASS.WARNING: _SRV_LEVEL_CLASS, used in js/components/logs-server.js
        'py-0.5', // js/components/logs-server.js _srvCreateLine(): log line class, joined with filterCls
        'hover:bg-slate-900/50', // js/components/logs-server.js _srvCreateLine(): log line class, joined with filterCls
        'break-all', // js/components/logs-server.js _srvCreateLine(): log line class, joined with filterCls
        'w-2', // js/components/logs-server.js _srvTogglePause(): server pause dot, paused
        'h-2', // js/components/logs-server.js _srvTogglePause(): server pause dot, paused
        'rounded-full', // js/components/logs-server.js _srvTogglePause(): server pause dot, paused
        'bg-amber-400', // js/components/logs-server.js _srvTogglePause(): server pause dot, paused
        'bg-green-400', // js/components/logs-server.js _srvTogglePause(): server pause dot, live
        'bg-red-800', // js/components/logs.js showLogsToast(): logs toast ternary, used in js/components/logs.js
        'text-red-100', // js/components/logs.js showLogsToast(): logs toast ternary, used in js/components/logs.js
        'border-red-600', // js/components/logs.js showLogsToast(): logs toast ternary, used in js/components/logs.js
        'bg-green-800', // js/components/logs.js showLogsToast(): logs toast ternary, used in js/components/logs.js
        'text-green-100', // js/components/logs.js showLogsToast(): logs toast ternary, used in js/components/logs.js
        'border-green-600', // js/components/logs.js showLogsToast(): logs toast ternary, used in js/components/logs.js
        'border-t-2', // js/components/logs.js renderLogs(): log sub-tab ternary, active
        'border-x', // js/components/logs.js renderLogs(): log sub-tab ternary, active
        'border-t-blue-500', // js/components/logs.js renderLogs(): log sub-tab ternary, active
        'border-x-slate-700', // js/components/logs.js renderLogs(): log sub-tab ternary, active
        '-mb-px', // js/components/logs.js renderLogs(): log sub-tab ternary, active
        'hover:text-slate-200', // js/components/logs.js renderLogs(): log sub-tab ternary, idle
        'bg-green-900/30', // js/components/oauth-flows.js OAUTH_SUCCESS_CLASS: OAUTH_SUCCESS_CLASS, used in js/components/oauth-flows.js
        'bg-blue-900/30', // js/components/oauth-flows.js OAUTH_ACCENT_BLUE.banner: OAUTH_ACCENT_BLUE.banner, used in js/components/oauth-flows.js
        'flex', // js/components/oauth-flows.js OAUTH_ACCENT_BLUE.banner: OAUTH_ACCENT_BLUE.banner, used in js/components/oauth-flows.js
        'items-center', // js/components/oauth-flows.js OAUTH_ACCENT_BLUE.banner: OAUTH_ACCENT_BLUE.banner, used in js/components/oauth-flows.js
        'gap-3', // js/components/oauth-flows.js OAUTH_ACCENT_BLUE.banner: OAUTH_ACCENT_BLUE.banner, used in js/components/oauth-flows.js
        'mt-1', // js/components/oauth-flows.js OAUTH_ACCENT_BLUE.subtitle: OAUTH_ACCENT_BLUE.subtitle, used in js/components/oauth-flows.js
        'inline-block', // js/components/oauth-flows.js OAUTH_ACCENT_BLUE.link: OAUTH_ACCENT_BLUE.link, used in js/components/oauth-flows.js
        'hover:text-blue-200', // js/components/oauth-flows.js OAUTH_ACCENT_BLUE.link: OAUTH_ACCENT_BLUE.link, used in js/components/oauth-flows.js
        'mt-2', // js/components/oauth-flows.js OAUTH_ACCENT_BLUE.link: OAUTH_ACCENT_BLUE.link, used in js/components/oauth-flows.js
        'bg-orange-900/30', // js/components/oauth-flows.js OAUTH_ACCENT_ORANGE.banner: OAUTH_ACCENT_ORANGE.banner, used in js/components/oauth-flows.js
        'border-orange-700', // js/components/oauth-flows.js OAUTH_ACCENT_ORANGE.banner: OAUTH_ACCENT_ORANGE.banner, used in js/components/oauth-flows.js
        'text-orange-200', // js/components/oauth-flows.js OAUTH_ACCENT_ORANGE.banner: OAUTH_ACCENT_ORANGE.banner, used in js/components/oauth-flows.js
        'text-orange-300', // js/components/oauth-flows.js OAUTH_ACCENT_ORANGE.subtitle: OAUTH_ACCENT_ORANGE.subtitle, used in js/components/oauth-flows.js
        'hover:text-orange-200', // js/components/oauth-flows.js OAUTH_ACCENT_ORANGE.link: OAUTH_ACCENT_ORANGE.link, used in js/components/oauth-flows.js
        'flex-1', // js/components/oauth-flows.js OAUTH_CODE_INPUT_CLASS: OAUTH_CODE_INPUT_CLASS, used in js/components/oauth-flows.js
        'min-w-0', // js/components/oauth-flows.js OAUTH_CODE_INPUT_CLASS: OAUTH_CODE_INPUT_CLASS, used in js/components/oauth-flows.js
        'bg-slate-900', // js/components/oauth-flows.js OAUTH_CODE_INPUT_CLASS: OAUTH_CODE_INPUT_CLASS, used in js/components/oauth-flows.js
        'border-slate-600', // js/components/oauth-flows.js OAUTH_CODE_INPUT_CLASS: OAUTH_CODE_INPUT_CLASS, used in js/components/oauth-flows.js
        'px-2', // js/components/oauth-flows.js OAUTH_CODE_INPUT_CLASS: OAUTH_CODE_INPUT_CLASS, used in js/components/oauth-flows.js
        'py-1', // js/components/oauth-flows.js OAUTH_CODE_INPUT_CLASS: OAUTH_CODE_INPUT_CLASS, used in js/components/oauth-flows.js
        'placeholder-slate-500', // js/components/oauth-flows.js OAUTH_CODE_INPUT_CLASS: OAUTH_CODE_INPUT_CLASS, used in js/components/oauth-flows.js
        'focus:outline-none', // js/components/oauth-flows.js OAUTH_CODE_INPUT_CLASS: OAUTH_CODE_INPUT_CLASS, used in js/components/oauth-flows.js
        'focus:border-blue-500', // js/components/oauth-flows.js OAUTH_CODE_INPUT_CLASS: OAUTH_CODE_INPUT_CLASS, used in js/components/oauth-flows.js
        'hover:bg-blue-500', // js/components/oauth-flows.js OAUTH_CODE_BUTTON_CLASS: OAUTH_CODE_BUTTON_CLASS, used in js/components/oauth-flows.js
        'active:scale-[0.96]', // js/components/oauth-flows.js OAUTH_CODE_BUTTON_CLASS: OAUTH_CODE_BUTTON_CLASS, used in js/components/oauth-flows.js
        'disabled:opacity-40', // js/components/oauth-flows.js OAUTH_CODE_BUTTON_CLASS: OAUTH_CODE_BUTTON_CLASS, used in js/components/oauth-flows.js
        'disabled:cursor-not-allowed', // js/components/oauth-flows.js OAUTH_CODE_BUTTON_CLASS: OAUTH_CODE_BUTTON_CLASS, used in js/components/oauth-flows.js
        'cursor-not-allowed', // js/components/remote-access.js rowState: rowState, used in js/components/remote-access.js
        'border-blue-500', // js/components/remote-access.js _remoteAccessScopePickerHTML(): tailnet row ternary
        'bg-blue-900/20', // js/components/remote-access.js _remoteAccessScopePickerHTML(): tailnet row ternary
        'hover:border-slate-600', // js/components/remote-access.js _remoteAccessScopePickerHTML(): tailnet row ternary
        'border-red-500', // js/components/remote-access.js _remoteAccessScopePickerHTML(): all-interfaces row ternary
        'bg-red-900/20', // js/components/remote-access.js _remoteAccessScopePickerHTML(): all-interfaces row ternary
        'border-red-900/40', // js/components/remote-access.js _remoteAccessScopePickerHTML(): all-interfaces row ternary
        'hover:border-red-700', // js/components/remote-access.js _remoteAccessScopePickerHTML(): all-interfaces row ternary
        'text-slate-600', // js/components/sessions.js renderSessionLookupResult(): age cls, used in js/utils.js
        'border-slate-700/50', // js/components/settings.js _integrityPanel(): integrity tone, used in js/components/settings.js
        'bg-slate-900/50', // js/components/settings.js _integrityPanel(): integrity tone, used in js/components/settings.js
        'border-yellow-600/50', // js/components/settings.js _integrityPanel(): integrity tone, used in js/components/settings.js
        'bg-yellow-900/20', // js/components/settings.js _integrityPanel(): integrity tone, used in js/components/settings.js
        'flex-shrink-0', // js/components/settings.js labelClasses: labelClasses, joined at js/components/settings.js
        'bg-blue-700', // js/components/settings.js renderList(): permission scope ternary
        'bg-slate-700', // js/components/settings.js renderList(): permission scope ternary
        'ring-2', // js/components/settings.js renderAppearanceTab(): appearance ternary
        'ring-blue-500', // js/components/settings.js renderAppearanceTab(): appearance ternary
        'w-full', // js/components/settings.js OAUTH_BROWSER_SELECT_CLASS: OAUTH_BROWSER_SELECT_CLASS, used in js/components/settings.js
        'py-2', // js/components/settings.js OAUTH_BROWSER_SELECT_CLASS: OAUTH_BROWSER_SELECT_CLASS, used in js/components/settings.js
        'mb-3', // js/components/settings.js renderOAuthBrowserCard(): _oauthBrowserText class, used in js/components/settings.js
        'text-balance', // js/components/settings.js renderOAuthBrowserCard(): _oauthBrowserText class, used in js/components/settings.js
        'text-pretty', // js/components/settings.js renderOAuthBrowserCard(): _oauthBrowserText class, used in js/components/settings.js
        'bg-teal-900/30', // js/components/usage-overview.js bgColor: bgColor, used in js/components/usage-overview.js
        'border-teal-800', // js/components/usage-overview.js bgColor: bgColor, used in js/components/usage-overview.js
        'border-yellow-800', // js/components/usage-overview.js bgColor: bgColor, used in js/components/usage-overview.js
        'border-red-800', // js/components/usage-overview.js bgColor: bgColor, used in js/components/usage-overview.js
        'text-slate-100', // js/components/usage.js usageTextClass(): usageTextClass (America 250), used in js/components/accounts.js and usage.js
        'opacity-40', // js/components/usage.js trackDim: trackDim, used in js/components/usage.js
        'w-3.5', // js/websocket.js _usageCreateIcon(): usage status icon, setAttribute
        'h-3.5', // js/websocket.js _usageCreateIcon(): usage status icon, setAttribute
    ],
};
