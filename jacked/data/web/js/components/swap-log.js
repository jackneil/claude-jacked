/**
 * jacked web dashboard: the swap log
 * Read the swap log, fill the 24h swap counter, and draw the swap history
 * into its container with no rebuild of the accounts view. The swap log
 * table (renderSwapLogTable) is in components/auto-swap.js. Load it after
 * auto-swap.js.
 */

// ---------------------------------------------------------------------------
// Data loading
// ---------------------------------------------------------------------------
async function loadSwapLog() {
    try {
        const data = await api.get('/api/settings/swap-log?limit=20');
        // Legacy shape: bare array. Current shape: {swaps, swaps_last_24h,
        // swaps_last_24h_times}; an older server sends no times.
        if (Array.isArray(data)) return data;
        const swaps = Array.isArray(data && data.swaps) ? data.swaps : [];
        if (data && typeof data.swaps_last_24h === 'number') {
            window.jackedState.swapsLast24h = data.swaps_last_24h;
            const times = Array.isArray(data.swaps_last_24h_times) ? data.swaps_last_24h_times : null;
            window.jackedState.swapTimes24h = times && times.map((t) => isoToMs(t)).filter(Number.isFinite);
            updateSwapCounter();
        }
        return swaps;
    } catch (e) {
        console.error('Failed to load swap log:', e);
        return [];
    }
}

// The trailing window of the counter, as on the server (swap_times_last_24h:
// timestamp >= now - 24 hours).
const SWAP_COUNTER_WINDOW_MS = 24 * 3600 * 1000;

/** The swap count at nowMs: the times still in the window, else the server count. */
function _swapCountAt(nowMs) {
    const times = window.jackedState.swapTimes24h;
    if (!Array.isArray(times)) return window.jackedState.swapsLast24h;
    return times.filter((t) => t + SWAP_COUNTER_WINDOW_MS >= nowMs).length;
}

/**
 * Note the time at which the oldest swap in the window leaves it: the
 * boundary timer (accounts-gate.js) then fills the counter again.
 */
function noteSwapCounterBoundary() {
    const times = window.jackedState.swapTimes24h;
    if (!Array.isArray(times) || typeof noteTimeBoundary !== 'function') return;
    for (const t of times) noteTimeBoundary(t + SWAP_COUNTER_WINDOW_MS + 1);
}

/** Fill the 24h swap counter. It writes only when the text changes. */
function updateSwapCounter() {
    const el = document.getElementById('auto-swap-24h-counter');
    if (!el) return;
    const n = _swapCountAt(Date.now());
    const text = n == null ? '' : `${n} swaps / 24h`;
    if (el.textContent !== text) el.textContent = text;
}

// ---------------------------------------------------------------------------
// Reload into the accounts view
// ---------------------------------------------------------------------------
/**
 * Read the swap log and the decision log again into their containers. The
 * socket's open handler calls this: the page can have missed their events
 * while the socket was closed. A rebuild of the accounts view keeps the
 * drawn logs; it does not read them again.
 */
function reloadAccountsLogs() {
    if (window.jackedState.activeRoute !== 'accounts') return Promise.resolve();
    const jobs = [];
    if (document.getElementById('swap-history-container')) jobs.push(reloadSwapLog());
    if (document.getElementById('decision-log-container') && typeof renderDecisionLog === 'function') {
        jobs.push(renderDecisionLog('decision-log-container'));
    }
    return Promise.all(jobs);
}

/**
 * Fetch the swap history and draw it into its container. Only the
 * container changes: the rest of the accounts view stays as it is.
 * renderSwapLogTable escapes all user data.
 */
function reloadSwapLog() {
    if (typeof loadSwapLog !== 'function' || typeof renderSwapLogTable !== 'function') {
        return Promise.resolve();
    }
    return loadSwapLog().then(entries => {
        const el = document.getElementById('swap-history-container');
        if (!el) return;
        el.textContent = '';
        const w = document.createElement('div');
        w.innerHTML = renderSwapLogTable(entries);
        el.appendChild(w);
        // New swap times: add the time that the oldest leaves the window.
        noteSwapCounterBoundary();
        if (typeof onAccountsViewPatched === 'function') onAccountsViewPatched(el);
    });
}
