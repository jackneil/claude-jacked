/**
 * jacked web dashboard: the pause block of the auto-swap panel
 * The pause notice, the badge with the time left, and the pause menu or the
 * Resume button. auto-swap.js draws it in the panel and draws it again in
 * place after a pause change. Load it right after auto-swap.js.
 */

// The pause block of the panel: the notice, the badge, and the pause menu or
// the Resume button. It renders inside #swap-pause-state, so a pause change
// renders this block again in place (_refreshSwapPauseState) and an open
// panel stays open.
function renderSwapPauseState(s) {
    const pausedUntil = s.auto_swap_paused_until || null;

    // Compute pause status
    let pauseLabel = '';
    let pausedUntilTime = '';
    let isPaused = false;
    if (pausedUntil) {
        const pauseEnd = new Date(pausedUntil);
        const nowMs = Date.now();
        const remainMs = pauseEnd.getTime() - nowMs;
        if (remainMs > 0) {
            isPaused = true;
            pausedUntilTime = pauseEnd.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
            // The notice and the badge go away at the pause end.
            if (typeof noteTimeBoundary === 'function') noteTimeBoundary(pauseEnd.getTime());
            // The time left is a time value (utils.js): formatTimeElements()
            // fills it, so the markup does not change each minute.
            pauseLabel = typeof timeValueSpan === 'function'
                ? timeValueSpan(pauseEnd.getTime(), 'pause-left')
                : escapeHtml(timeValueTextFallback(remainMs));
        }
    }

    // UI-initiated pauses are tracked in _uiPauseUntil this session; any
    // other pause came from the backend's 15-min post-manual-switch hold.
    const isManualSwitchPause = isPaused && window.jackedState._uiPauseUntil !== pausedUntil;
    const pausedNotice = isPaused
        ? `<div class="text-xs text-amber-400">Auto-swap paused until ${escapeHtml(pausedUntilTime)}${isManualSwitchPause ? ' (manual switch)' : ''}</div>`
        : '';

    return `
        ${pausedNotice}
        <!-- Pause / Snooze -->
        <div class="flex items-center justify-between">
            <div class="flex items-center gap-2">
                <span class="text-slate-400 text-sm">Pause Auto-Swap</span>
                ${isPaused ? `<span class="text-xs px-2 py-0.5 bg-amber-600/20 text-amber-400 border border-amber-600/30 rounded">Paused: ${pauseLabel} left</span>` : ''}
            </div>
            <div class="flex items-center gap-1.5">
                ${isPaused
                    ? '<button id="btn-swap-resume" class="text-xs px-2.5 py-1 bg-teal-600/20 text-teal-400 border border-teal-600/30 rounded hover:bg-teal-600/30 transition active:scale-[0.96]">Resume</button>'
                    : `<select id="sel-swap-pause" class="bg-slate-700 border border-slate-600 text-slate-300 text-xs rounded px-2 py-1 cursor-pointer hover:border-slate-500 transition-colors">
                            <option value="">Not paused</option>
                            <option value="30">30 min</option>
                            <option value="60">1 hour</option>
                            <option value="120">2 hours</option>
                        </select>`}
            </div>
        </div>
    `;
}

/** The pause time left ("1h 5m", "12m") when utils.js is not loaded. */
function timeValueTextFallback(remainMs) {
    const remainMin = Math.ceil(remainMs / 60000);
    return remainMin >= 60 ? `${Math.floor(remainMin / 60)}h ${remainMin % 60}m` : `${remainMin}m`;
}
