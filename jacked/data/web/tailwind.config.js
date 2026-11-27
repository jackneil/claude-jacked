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
    // source changes shape. Each entry gives the line of the literal and the
    // place where the value lands (one entry for each class, at its first
    // source).
    safelist: [
        'bg-blue-900', // js/app.js:752: toast color map, used at js/app.js:759
        'border-blue-700', // js/app.js:752: toast color map, used at js/app.js:759
        'text-blue-200', // js/app.js:752: toast color map, used at js/app.js:759
        'bg-green-900', // js/app.js:753: toast color map, used at js/app.js:759
        'border-green-700', // js/app.js:753: toast color map, used at js/app.js:759
        'text-green-200', // js/app.js:753: toast color map, used at js/app.js:759
        'bg-red-900', // js/app.js:754: toast color map, used at js/app.js:759
        'border-red-700', // js/app.js:754: toast color map, used at js/app.js:759
        'text-red-200', // js/app.js:754: toast color map, used at js/app.js:759
        'bg-yellow-900', // js/app.js:755: toast color map, used at js/app.js:759
        'border-yellow-700', // js/app.js:755: toast color map, used at js/app.js:759
        'text-yellow-200', // js/app.js:755: toast color map, used at js/app.js:759
        'border', // js/app.js:759: toast class, joined with the color map
        'rounded-lg', // js/app.js:759: toast class, joined with the color map
        'px-4', // js/app.js:759: toast class, joined with the color map
        'py-3', // js/app.js:759: toast class, joined with the color map
        'text-sm', // js/app.js:759: toast class, joined with the color map
        'shadow-lg', // js/app.js:759: toast class, joined with the color map
        'max-w-full', // js/app.js:759: toast class, joined with the color map
        'md:max-w-sm', // js/app.js:759: toast class, joined with the color map
        'text-xs', // js/components/accounts.js:108: plan label cls, used at js/components/accounts.js:110
        'text-slate-400', // js/components/accounts.js:108: plan label cls, used at js/components/accounts.js:110
        'underline', // js/components/accounts.js:108: plan label cls, used at js/components/accounts.js:110
        'decoration-dotted', // js/components/accounts.js:108: plan label cls, used at js/components/accounts.js:110
        'underline-offset-2', // js/components/accounts.js:108: plan label cls, used at js/components/accounts.js:110
        'cursor-help', // js/components/accounts.js:108: plan label cls, used at js/components/accounts.js:110
        'text-teal-500', // js/components/accounts.js:156: countdown cls, used at js/utils.js:176
        'text-slate-300', // js/components/accounts.js:300: menu item default color, used at js/components/accounts.js:301
        'hover:bg-slate-700/60', // js/components/accounts.js:300: menu item default color, used at js/components/accounts.js:301
        'text-red-400', // js/components/accounts.js:406: delete menu item color, used at js/components/accounts.js:301
        'hover:text-red-300', // js/components/accounts.js:406: delete menu item color, used at js/components/accounts.js:301
        'hover:bg-red-900/30', // js/components/accounts.js:406: delete menu item color, used at js/components/accounts.js:301
        'px-3', // js/components/accounts.js:471: Use button base, used at js/components/accounts.js:474
        'py-1.5', // js/components/accounts.js:471: Use button base, used at js/components/accounts.js:474
        'bg-teal-600/20', // js/components/accounts.js:471: Use button base, used at js/components/accounts.js:474
        'text-teal-400', // js/components/accounts.js:471: Use button base, used at js/components/accounts.js:474
        'border-teal-600/30', // js/components/accounts.js:471: Use button base, used at js/components/accounts.js:474
        'rounded', // js/components/accounts.js:471: Use button base, used at js/components/accounts.js:474
        'font-medium', // js/components/accounts.js:471: Use button base, used at js/components/accounts.js:474
        'transition', // js/components/accounts.js:471: Use button base, used at js/components/accounts.js:474
        'hover:bg-teal-600/40', // js/components/accounts.js:476: Use button hover, after ${base}
        'opacity-60', // js/components/accounts.js:550: disabledClass, used at js/components/accounts.js:554
        'rotate-180', // js/components/analytics.js:54: section chevron ternary
        'rounded-b-lg', // js/components/analytics.js:58: section body ternary
        'hidden', // js/components/analytics.js:58: section body ternary
        'text-teal-300', // js/components/analytics.js:78: sub-tab ternary, used at js/components/analytics.js:77
        'hover:text-white', // js/components/analytics.js:79: sub-tab ternary, used at js/components/analytics.js:77
        'hover:bg-slate-800', // js/components/analytics.js:79: sub-tab ternary, used at js/components/analytics.js:77
        'bg-blue-600', // js/components/analytics.js:115: usage tab ternary, used at js/components/analytics.js:114
        'text-white', // js/components/analytics.js:115: usage tab ternary, used at js/components/analytics.js:114
        'text-green-400', // js/components/analytics.js:238: hook success color, used at js/components/analytics.js:239
        'text-yellow-400', // js/components/analytics.js:238: hook success color, used at js/components/analytics.js:239
        'border-t', // js/components/auto-swap.js:427: rowClass of a decision row
        'border-slate-700/30', // js/components/auto-swap.js:427: rowClass of a decision row
        'cursor-pointer', // js/components/auto-swap.js:427: rowClass of a decision row
        'hover:bg-slate-800/50', // js/components/auto-swap.js:427: rowClass of a decision row
        'bg-amber-900/30', // js/components/codex-add-flow.js:23: CODEX_ADD_REFUSED_CLASS, used at js/components/codex-add-flow.js:86
        'border-amber-700', // js/components/codex-add-flow.js:23: CODEX_ADD_REFUSED_CLASS, used at js/components/codex-add-flow.js:86
        'text-amber-200', // js/components/codex-add-flow.js:23: CODEX_ADD_REFUSED_CLASS, used at js/components/codex-add-flow.js:86
        'space-y-1', // js/components/codex-add-flow.js:23: CODEX_ADD_REFUSED_CLASS, used at js/components/codex-add-flow.js:86
        'font-mono', // js/components/codex-add-flow.js:24: CODEX_ADD_CODE_CLASS, used at js/components/codex-add-flow.js:68
        'text-amber-100', // js/components/codex-add-flow.js:24: CODEX_ADD_CODE_CLASS, used at js/components/codex-add-flow.js:68
        'bg-green-900/50', // js/components/installations.js:80: hook chip color, used at js/components/installations.js:82
        'text-green-300', // js/components/installations.js:80: hook chip color, used at js/components/installations.js:82
        'bg-slate-800', // js/components/installations.js:80: hook chip color, used at js/components/installations.js:82
        'text-slate-500', // js/components/installations.js:80: hook chip color, used at js/components/installations.js:82
        'border-slate-700', // js/components/installations.js:80: hook chip color, used at js/components/installations.js:82
        'bg-blue-900/50', // js/components/installations.js:86: knowledge chip color, used at js/components/installations.js:88
        'text-blue-300', // js/components/installations.js:86: knowledge chip color, used at js/components/installations.js:88
        'bg-violet-900/50', // js/components/installations.js:92: skill chip color, used at js/components/installations.js:94
        'text-violet-300', // js/components/installations.js:92: skill chip color, used at js/components/installations.js:94
        'border-violet-700', // js/components/installations.js:92: skill chip color, used at js/components/installations.js:94
        'bg-red-900/30', // js/components/installations.js:443: strikeColor, used at js/components/installations.js:448
        'border-red-700/50', // js/components/installations.js:443: strikeColor, used at js/components/installations.js:448
        'bg-yellow-900/30', // js/components/installations.js:444: strikeColor, used at js/components/installations.js:448
        'border-yellow-700/50', // js/components/installations.js:444: strikeColor, used at js/components/installations.js:448
        'bg-slate-700/50', // js/components/installations.js:445: strikeColor, used at js/components/installations.js:448
        'border-slate-600/50', // js/components/installations.js:445: strikeColor, used at js/components/installations.js:448
        'bg-red-900/10', // js/components/logs-hooks.js:77: hook row ternaries
        'text-red-300', // js/components/logs-server.js:16: _SRV_LEVEL_CLASS, used at js/components/logs-server.js:199
        'font-bold', // js/components/logs-server.js:16: _SRV_LEVEL_CLASS, used at js/components/logs-server.js:199
        'text-amber-400', // js/components/logs-server.js:18: _SRV_LEVEL_CLASS, used at js/components/logs-server.js:199
        'py-0.5', // js/components/logs-server.js:186: log line class, joined with filterCls
        'hover:bg-slate-900/50', // js/components/logs-server.js:186: log line class, joined with filterCls
        'break-all', // js/components/logs-server.js:186: log line class, joined with filterCls
        'w-2', // js/components/logs-server.js:227: server pause dot, paused
        'h-2', // js/components/logs-server.js:227: server pause dot, paused
        'rounded-full', // js/components/logs-server.js:227: server pause dot, paused
        'bg-amber-400', // js/components/logs-server.js:227: server pause dot, paused
        'bg-green-400', // js/components/logs-server.js:228: server pause dot, live
        'bg-red-800', // js/components/logs.js:85: logs toast ternary, used at js/components/logs.js:84
        'text-red-100', // js/components/logs.js:85: logs toast ternary, used at js/components/logs.js:84
        'border-red-600', // js/components/logs.js:85: logs toast ternary, used at js/components/logs.js:84
        'bg-green-800', // js/components/logs.js:85: logs toast ternary, used at js/components/logs.js:84
        'text-green-100', // js/components/logs.js:85: logs toast ternary, used at js/components/logs.js:84
        'border-green-600', // js/components/logs.js:85: logs toast ternary, used at js/components/logs.js:84
        'border-t-2', // js/components/logs.js:211: log sub-tab ternary, active
        'border-x', // js/components/logs.js:211: log sub-tab ternary, active
        'border-t-blue-500', // js/components/logs.js:211: log sub-tab ternary, active
        'border-x-slate-700', // js/components/logs.js:211: log sub-tab ternary, active
        '-mb-px', // js/components/logs.js:211: log sub-tab ternary, active
        'hover:text-slate-200', // js/components/logs.js:212: log sub-tab ternary, idle
        'bg-green-900/30', // js/components/oauth-flows.js:14: OAUTH_SUCCESS_CLASS, used at js/components/oauth-flows.js:269
        'bg-blue-900/30', // js/components/oauth-flows.js:21: OAUTH_ACCENT_BLUE.banner, used at js/components/oauth-flows.js:70
        'flex', // js/components/oauth-flows.js:21: OAUTH_ACCENT_BLUE.banner, used at js/components/oauth-flows.js:70
        'items-center', // js/components/oauth-flows.js:21: OAUTH_ACCENT_BLUE.banner, used at js/components/oauth-flows.js:70
        'gap-3', // js/components/oauth-flows.js:21: OAUTH_ACCENT_BLUE.banner, used at js/components/oauth-flows.js:70
        'mt-1', // js/components/oauth-flows.js:22: OAUTH_ACCENT_BLUE.subtitle, used at js/components/oauth-flows.js:111
        'inline-block', // js/components/oauth-flows.js:23: OAUTH_ACCENT_BLUE.link, used at js/components/oauth-flows.js:158
        'hover:text-blue-200', // js/components/oauth-flows.js:23: OAUTH_ACCENT_BLUE.link, used at js/components/oauth-flows.js:158
        'mt-2', // js/components/oauth-flows.js:23: OAUTH_ACCENT_BLUE.link, used at js/components/oauth-flows.js:158
        'bg-orange-900/30', // js/components/oauth-flows.js:26: OAUTH_ACCENT_ORANGE.banner, used at js/components/oauth-flows.js:70
        'border-orange-700', // js/components/oauth-flows.js:26: OAUTH_ACCENT_ORANGE.banner, used at js/components/oauth-flows.js:70
        'text-orange-200', // js/components/oauth-flows.js:26: OAUTH_ACCENT_ORANGE.banner, used at js/components/oauth-flows.js:70
        'text-orange-300', // js/components/oauth-flows.js:27: OAUTH_ACCENT_ORANGE.subtitle, used at js/components/oauth-flows.js:111
        'hover:text-orange-200', // js/components/oauth-flows.js:28: OAUTH_ACCENT_ORANGE.link, used at js/components/oauth-flows.js:158
        'flex-1', // js/components/oauth-flows.js:31: OAUTH_CODE_INPUT_CLASS, used at js/components/oauth-flows.js:192
        'min-w-0', // js/components/oauth-flows.js:31: OAUTH_CODE_INPUT_CLASS, used at js/components/oauth-flows.js:192
        'bg-slate-900', // js/components/oauth-flows.js:31: OAUTH_CODE_INPUT_CLASS, used at js/components/oauth-flows.js:192
        'border-slate-600', // js/components/oauth-flows.js:31: OAUTH_CODE_INPUT_CLASS, used at js/components/oauth-flows.js:192
        'px-2', // js/components/oauth-flows.js:31: OAUTH_CODE_INPUT_CLASS, used at js/components/oauth-flows.js:192
        'py-1', // js/components/oauth-flows.js:31: OAUTH_CODE_INPUT_CLASS, used at js/components/oauth-flows.js:192
        'placeholder-slate-500', // js/components/oauth-flows.js:31: OAUTH_CODE_INPUT_CLASS, used at js/components/oauth-flows.js:192
        'focus:outline-none', // js/components/oauth-flows.js:31: OAUTH_CODE_INPUT_CLASS, used at js/components/oauth-flows.js:192
        'focus:border-blue-500', // js/components/oauth-flows.js:31: OAUTH_CODE_INPUT_CLASS, used at js/components/oauth-flows.js:192
        'hover:bg-blue-500', // js/components/oauth-flows.js:32: OAUTH_CODE_BUTTON_CLASS, used at js/components/oauth-flows.js:137
        'active:scale-[0.96]', // js/components/oauth-flows.js:32: OAUTH_CODE_BUTTON_CLASS, used at js/components/oauth-flows.js:137
        'disabled:opacity-40', // js/components/oauth-flows.js:32: OAUTH_CODE_BUTTON_CLASS, used at js/components/oauth-flows.js:137
        'disabled:cursor-not-allowed', // js/components/oauth-flows.js:32: OAUTH_CODE_BUTTON_CLASS, used at js/components/oauth-flows.js:137
        'cursor-not-allowed', // js/components/remote-access.js:163: rowState, used at js/components/remote-access.js:166
        'border-blue-500', // js/components/remote-access.js:166: tailnet row ternary
        'bg-blue-900/20', // js/components/remote-access.js:166: tailnet row ternary
        'hover:border-slate-600', // js/components/remote-access.js:166: tailnet row ternary
        'border-red-500', // js/components/remote-access.js:176: all-interfaces row ternary
        'bg-red-900/20', // js/components/remote-access.js:176: all-interfaces row ternary
        'border-red-900/40', // js/components/remote-access.js:176: all-interfaces row ternary
        'hover:border-red-700', // js/components/remote-access.js:176: all-interfaces row ternary
        'text-slate-600', // js/components/sessions.js:124: age cls, used at js/utils.js:176
        'border-slate-700/50', // js/components/settings.js:635: integrity tone, used at js/components/settings.js:631
        'bg-slate-900/50', // js/components/settings.js:635: integrity tone, used at js/components/settings.js:631
        'border-yellow-600/50', // js/components/settings.js:648: integrity tone, used at js/components/settings.js:631
        'bg-yellow-900/20', // js/components/settings.js:648: integrity tone, used at js/components/settings.js:631
        'flex-shrink-0', // js/components/settings.js:922: labelClasses, joined at js/components/settings.js:950
        'bg-blue-700', // js/components/settings.js:2049: permission scope ternary
        'bg-slate-700', // js/components/settings.js:2049: permission scope ternary
        'ring-2', // js/components/settings.js:2483: appearance ternary
        'ring-blue-500', // js/components/settings.js:2483: appearance ternary
        'w-full', // js/components/settings.js:2605: OAUTH_BROWSER_SELECT_CLASS, used at js/components/settings.js:2637
        'py-2', // js/components/settings.js:2605: OAUTH_BROWSER_SELECT_CLASS, used at js/components/settings.js:2637
        'mb-3', // js/components/settings.js:2630: _oauthBrowserText class, used at js/components/settings.js:2620
        'text-balance', // js/components/settings.js:2630: _oauthBrowserText class, used at js/components/settings.js:2620
        'text-pretty', // js/components/settings.js:2632: _oauthBrowserText class, used at js/components/settings.js:2620
        'bg-teal-900/30', // js/components/usage-overview.js:48: bgColor, used at js/components/usage-overview.js:55
        'border-teal-800', // js/components/usage-overview.js:48: bgColor, used at js/components/usage-overview.js:55
        'border-yellow-800', // js/components/usage-overview.js:48: bgColor, used at js/components/usage-overview.js:55
        'border-red-800', // js/components/usage-overview.js:48: bgColor, used at js/components/usage-overview.js:55
        'text-slate-100', // js/components/usage.js:37: usageTextClass (America 250), used at js/components/accounts.js:234 and js/components/usage.js:155
        'opacity-40', // js/components/usage.js:127: trackDim, used at js/components/usage.js:151
        'w-3.5', // js/websocket.js:493: usage status icon, setAttribute
        'h-3.5', // js/websocket.js:493: usage status icon, setAttribute
    ],
};
