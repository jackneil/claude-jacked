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
        // Legacy shape: bare array. Current shape: {swaps, swaps_last_24h}.
        if (Array.isArray(data)) return data;
        const swaps = Array.isArray(data && data.swaps) ? data.swaps : [];
        if (data && typeof data.swaps_last_24h === 'number') {
            window.jackedState.swapsLast24h = data.swaps_last_24h;
            updateSwapCounter();
        }
        return swaps;
    } catch (e) {
        console.error('Failed to load swap log:', e);
        return [];
    }
}

function updateSwapCounter() {
    const el = document.getElementById('auto-swap-24h-counter');
    if (!el) return;
    const n = window.jackedState.swapsLast24h;
    el.textContent = n == null ? '' : `${n} swaps / 24h`;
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
    });
}
