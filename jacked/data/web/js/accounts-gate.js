/**
 * jacked web dashboard: the accounts view gate
 * One gate for each write of the accounts view to #content, and the timer
 * that renders the view at its next time boundary. app.js (renderRoute) and
 * the push handlers draw the view through this gate. Load it after app.js.
 */

// ---------------------------------------------------------------------------
// The accounts view: one gate for each write to #content
// ---------------------------------------------------------------------------
// Each rebuild of the accounts view (content.innerHTML = ...) leaves Blink
// heap behind, so the view is written only when its markup changes. The gate
// keeps the compared markup of the last write or skip (one string, no
// history). The compared markup has no time values: a text that changes with
// the clock renders as a time value (utils.js timeValueSpan), and its
// data-ts value is blanked here. A skip writes the new data-ts values into
// the elements in place and runs the formatter.
//
// A time-dependent branch or class stays in the markup (the token-expiry
// status, a reset that passed). The render notes the time of each one
// (noteTimeBoundary, utils.js). ONE timer renders through the gate at the
// earliest of these times, a shown session's fade time and local midnight.

const _accountsGate = {
    markup: null,        // the compared markup of the last write or skip
    boundaries: null,    // {at, fadeAt} that the last render noted
    timer: null,         // the next-time-boundary setTimeout
    fadeRead: null,      // the fade time that the page last read the sessions for
};

// The shortest wait of the boundary timer. At a fade time the server can
// still return the session (its cutoff is "after", and a remote page's
// clock can run ahead): the timer then waits this long, not 0 ms.
const _TIME_BOUNDARY_MIN_MS = 1000;
// The timer fires this long after a noted time, so that the render reads
// the new side of a comparison such as "less than one hour left".
const _TIME_BOUNDARY_SLACK_MS = 50;
const _FADE_RETRY_MS = 60000;

const _TIME_VALUE_RE = /data-ts="[^"]*"/g;
// Only the dashboard marker, which carries data-fmt="elapsed" (usage.js
// renderUsageBar): no other style is blanked.
const _MARKER_LEFT_RE = /(class="elapsed-marker" style="left: )[^"]*("(?= data-ts="[^"]*" data-fmt="elapsed"))/g;

/** The markup that the gate compares: the time values blanked. */
function accountsCompareKey(markup) {
    return String(markup).replace(_TIME_VALUE_RE, 'data-ts=""').replace(_MARKER_LEFT_RE, '$1$2');
}

/** The data-ts values of a markup string, in document order. */
function _timeValuesOf(markup) {
    const values = [];
    const re = /data-ts="([^"]*)"/g;
    let m;
    while ((m = re.exec(markup)) !== null) values.push(m[1]);
    return values;
}

/**
 * Write the data-ts values of a skipped markup into the elements that show
 * them. Returns false when the page holds another count of time values
 * than the markup (the DOM is not the last written markup): the caller then
 * writes the view.
 */
function _patchTimeValues(content, markup) {
    if (!content || typeof content.querySelectorAll !== 'function') return true;
    const values = _timeValuesOf(markup);
    const els = content.querySelectorAll('[data-ts]');
    if (els.length !== values.length) return false;
    for (let i = 0; i < els.length; i++) {
        const el = els[i];
        if (el.dataset && el.dataset.ts !== values[i]) {
            if (typeof el.setAttribute === 'function') el.setAttribute('data-ts', values[i]);
            el.dataset.ts = values[i];
        }
    }
    return true;
}

/** Forget the accounts gate: the next accounts write is a full write. */
function forgetAccountsView() {
    if (typeof closeAccountMenu === 'function') closeAccountMenu();
    _accountsGate.markup = null;
    _accountsGate.boundaries = null;
    if (_accountsGate.timer !== null) {
        clearTimeout(_accountsGate.timer);
        _accountsGate.timer = null;
    }
}

/** Epoch ms of the next local midnight after nowMs. */
function _nextLocalMidnight(nowMs) {
    const d = new Date(nowMs);
    d.setHours(24, 0, 0, 0);
    return d.getTime();
}

/**
 * Set the one boundary timer again, from the times that the last render
 * noted. It does not run while the page is hidden; the visibility handler
 * sets it again.
 */
function armAccountsBoundaryTimer() {
    if (_accountsGate.timer !== null) {
        clearTimeout(_accountsGate.timer);
        _accountsGate.timer = null;
    }
    if (window.jackedState.activeRoute !== 'accounts' || _accountsGate.markup === null) return;
    if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
    const now = Date.now();
    const b = _accountsGate.boundaries || { at: Infinity, fadeAt: Infinity };
    // A fade time that passed and that the page read the sessions for is a
    // session that the server still returned: ask again after a wait, not in
    // a loop. A fade time that passed while the page was hidden is read at once.
    let fadeAt = b.fadeAt;
    if (fadeAt <= now) fadeAt = fadeAt === _accountsGate.fadeRead ? now + _FADE_RETRY_MS : now;
    const at = Math.min(b.at, _nextLocalMidnight(now), fadeAt);
    if (!Number.isFinite(at)) return;
    const fade = fadeAt <= at;
    const fadeTime = b.fadeAt;
    const delay = Math.max(_TIME_BOUNDARY_MIN_MS, at - now + _TIME_BOUNDARY_SLACK_MS);
    _accountsGate.timer = setTimeout(() => {
        _accountsGate.timer = null;
        if (fade) _accountsGate.fadeRead = fadeTime;
        // onAccountsTimeBoundary sets the timer again after a failed read;
        // the failure is logged here, not left unhandled.
        Promise.resolve(onAccountsTimeBoundary(fade)).catch((e) => {
            console.error('Time boundary render failed:', e);
        });
    }, delay);
}

/**
 * A noted time is here. At a fade time the page reads the session states
 * again: the server leaves out the sessions that passed the staleness
 * setting, and keeps a session that had new activity. The page never drops
 * a session from its own old copy. When a usage reset of an account expired,
 * the page reads the accounts again for the count that is left. Then the
 * view renders through the gate.
 */
async function onAccountsTimeBoundary(fade) {
    if (window.jackedState.activeRoute !== 'accounts') return;
    if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
    // Each path below sets the timer again, or leaves that to a draw that
    // follows. A failed read must not leave the timer dead.
    let handedOn = false;
    try {
        if (fade) await loadActiveSessions();
        const expired = typeof resetCreditsExpired === 'function' && (window.jackedState.accounts || []).some(resetCreditsExpired);
        if (expired) await loadAccounts();
        // A bulk usage refresh draws the view, and sets the timer, when it
        // finishes. Setting it here would fire again each second.
        if (window.jackedState._usageRefreshInProgress) {
            handedOn = true;
            return;
        }
        rerenderAccountsView();
        handedOn = true;
    } finally {
        if (!handedOn) armAccountsBoundaryTimer();
    }
}

/**
 * Draw the accounts view through the gate. With the same compared markup
 * as the last write, it does no DOM write: it patches the time values in
 * place. Otherwise it writes #content and keeps the expanded accounts, the
 * repo groups, the lookup text, the OAuth banner, the open account menu and
 * the drawn swap and decision logs. No caller needs a rebuild with the same
 * markup; a time patch that fails rebuilds.
 * @returns {'write'|'skip'}
 */
function drawAccountsView() {
    const content = document.getElementById('content');
    const markup = _renderAccountsMarkup();
    const key = accountsCompareKey(markup);

    if (_accountsGate.markup === key && _patchTimeValues(content, markup)) {
        _afterAccountsDraw(content);
        return 'skip';
    }

    const saved = _saveAccountsViewState(_accountsGate.markup !== null);
    content.innerHTML = markup;
    _accountsGate.markup = key;
    if (typeof bindAccountEvents === 'function') bindAccountEvents();
    if (typeof bindAutoSwapEvents === 'function') bindAutoSwapEvents();

    _restoreAccountsLogs(saved);
    _restoreAccountsViewState(saved);

    _afterAccountsDraw(content);
    return 'write';
}

/**
 * Save what a rebuild of #content must keep: the expanded accounts, the
 * repo groups, the lookup text, the OAuth banner, the open account menu and
 * its focus, and (when the view is mounted) the drawn swap and decision logs.
 * @param {boolean} mounted
 */
function _saveAccountsViewState(mounted) {
    // Save expanded account details
    const expandedDetails = new Set();
    document.querySelectorAll('.account-details:not(.hidden)').forEach(el => {
        expandedDetails.add(el.dataset.detailsId);
    });
    // Save expanded repo groups
    const savedRepoGroups = new Set(window.jackedState.expandedRepoGroups);
    // Save session lookup input value
    const savedLookupValue = document.getElementById('inp-session-lookup')?.value || '';
    // Save the live OAuth banner nodes — an in-flight flow (especially manual
    // code entry, which can sit for minutes) must survive a session-event
    // re-render. Moving the nodes keeps their listeners and any typed code.
    const savedOauthBanner = [...(document.getElementById('oauth-flow-status')?.childNodes || [])];
    // A re-auth prompt lives on the account card. A session event rebuilds
    // the cards, so the code the user is copying has to move with them.
    const savedAuthSlots = {};
    if (typeof document.querySelectorAll === 'function') {
        document.querySelectorAll('[data-auth-for]').forEach((slot) => {
            const id = slot.getAttribute && slot.getAttribute('data-auth-for');
            const nodes = [...(slot.childNodes || [])];
            if (id && nodes.length) savedAuthSlots[id] = nodes;
        });
    }
    // Save the open account (kebab) menu. This runs on routine websocket events
    // (a Claude Code session starting or stopping), so without this the menu
    // vanishes under the user's pointer with no action of their own.
    const savedOpenMenuId = typeof openAccountMenuId === 'function' ? openAccountMenuId() : null;
    const savedMenuFocus = typeof savedAccountMenuFocus === 'function' ? savedAccountMenuFocus() : null;
    // Save the drawn swap log and decision log. Each has its own event
    // (swap_log_changed, decision_log_entry), so a rebuild moves the drawn
    // nodes and reads neither log again.
    const savedLogs = {};
    let savedShowAll = null;  // the decision log filter that the drawn rows use
    if (mounted) {
        for (const id of ['swap-history-container', 'decision-log-container']) {
            const el = document.getElementById(id);
            if (el) savedLogs[id] = [...(el.childNodes || [])];
        }
        const box = document.getElementById('decision-log-container');
        if (box && box.dataset) savedShowAll = box.dataset.showAll;
    }
    return { expandedDetails, savedRepoGroups, savedLookupValue, savedOauthBanner,
             savedAuthSlots, savedOpenMenuId, savedMenuFocus, savedLogs, savedShowAll };
}

/** Put the saved logs back after a rebuild, or read a log that the page has not drawn yet. */
function _restoreAccountsLogs({ savedLogs, savedShowAll }) {
    // Restore the logs, or read a log that the page has not drawn yet.
    const swapBox = document.getElementById('swap-history-container');
    if (swapBox) {
        if (savedLogs['swap-history-container']) {
            swapBox.textContent = '';
            savedLogs['swap-history-container'].forEach(node => swapBox.appendChild(node));
        } else {
            reloadSwapLog();
        }
    }
    const decisionBox = document.getElementById('decision-log-container');
    if (decisionBox) {
        if (savedLogs['decision-log-container']) {
            if (savedShowAll !== null && savedShowAll !== undefined) decisionBox.dataset.showAll = savedShowAll;
            decisionBox.textContent = '';
            savedLogs['decision-log-container'].forEach(node => decisionBox.appendChild(node));
        } else if (typeof renderDecisionLog === 'function') {
            renderDecisionLog('decision-log-container');
        }
    }
}

/** Put the saved view state back on the rebuilt #content (see _saveAccountsViewState). */
function _restoreAccountsViewState({ expandedDetails, savedRepoGroups, savedLookupValue,
                                     savedOauthBanner, savedAuthSlots, savedOpenMenuId, savedMenuFocus }) {
    // Restore expanded details
    expandedDetails.forEach(id => {
        const details = document.querySelector(`.account-details[data-details-id="${id}"]`);
        const btn = document.querySelector(`.btn-toggle-details[data-id="${id}"]`);
        if (details) setAccountDetailsOpen(btn, details, true);
    });
    // Restore session lookup input value
    const restoredInput = document.getElementById('inp-session-lookup');
    if (restoredInput && savedLookupValue) restoredInput.value = savedLookupValue;
    // Restore the OAuth banner into the freshly rendered slot
    if (savedOauthBanner.length) {
        const oauthSlot = document.getElementById('oauth-flow-status');
        if (oauthSlot) savedOauthBanner.forEach(node => oauthSlot.appendChild(node));
    }
    if (savedAuthSlots) {
        Object.keys(savedAuthSlots).forEach((id) => {
            const slot = document.querySelector('[data-auth-for="' + id + '"]');
            if (slot) savedAuthSlots[id].forEach((node) => slot.appendChild(node));
        });
    }
    // Restore the open account menu on the freshly rendered card. bindAccountEvents()
    // (drawAccountsView) dropped the reference to the detached node, so this re-opens against the
    // new DOM. A no-op when that account is gone from the list (deleted or filtered).
    if (savedOpenMenuId !== null && typeof openAccountMenuForId === 'function') {
        openAccountMenuForId(savedOpenMenuId);
    }
    if (typeof restoreAccountMenuFocus === 'function') restoreAccountMenuFocus(savedMenuFocus);
    // Restore repo group expansion
    window.jackedState.expandedRepoGroups = savedRepoGroups;
    savedRepoGroups.forEach(key => {
        const sessionsEl = [...document.querySelectorAll('.repo-group-sessions')].find(el => el.dataset.groupKey === key);
        const chevron = [...document.querySelectorAll('.repo-group-chevron')].find(el => el.dataset.groupKey === key);
        if (sessionsEl) sessionsEl.classList.remove('hidden');
        if (chevron) chevron.classList.add('expanded');
    });
}

/**
 * The markup of the accounts view, and the time boundaries that its render
 * notes. The 24h swap counter is not in the markup (swap-log.js fills it),
 * but its next change is a boundary too.
 */
function _renderAccountsMarkup() {
    if (typeof resetTimeBoundaries === 'function') resetTimeBoundaries();
    const markup = renderAccounts(window.jackedState.accounts);
    if (typeof noteSwapCounterBoundary === 'function') noteSwapCounterBoundary();
    _accountsGate.boundaries = typeof takeTimeBoundaries === 'function' ? takeTimeBoundaries() : null;
    return markup;
}

/** After each write and each skip: fill the time values and the swap counter, set the timer. */
function _afterAccountsDraw(content) {
    if (typeof formatTimeElements === 'function') formatTimeElements(content);
    if (typeof updateSwapCounter === 'function') updateSwapCounter();
    // The tick that keeps the time values current (account-actions.js).
    if (typeof _startCheckCountdown === 'function') _startCheckCountdown();
    armAccountsBoundaryTimer();
}

/**
 * A part of the accounts view was patched in place (a usage card, the
 * auto-swap pause block). Fill its time values, and add the times that its
 * render noted to the boundary timer: the collector still holds the times of
 * the last full render, so the earliest time of both applies. A time that a
 * removed part noted can make one extra render, which the gate skips.
 */
function onAccountsViewPatched(root) {
    if (typeof formatTimeElements === 'function') formatTimeElements(root);
    if (_accountsGate.markup === null || typeof takeTimeBoundaries !== 'function') return;
    _accountsGate.boundaries = takeTimeBoundaries();
    armAccountsBoundaryTimer();
}

/**
 * The gate's view of the page before a usage patch merges new values: the
 * compared markup of the state now and a copy of the accounts. Null when the
 * view is not shown or the gate has no markup. String work only.
 * @returns {{key: string, accounts: Array<object>}|null}
 */
function accountsGateSnapshot() {
    if (window.jackedState.activeRoute !== 'accounts' || _accountsGate.markup === null) return null;
    if (typeof renderAccounts !== 'function') return null;
    const accounts = window.jackedState.accounts || [];
    return {
        key: accountsCompareKey(renderAccounts(accounts)),
        accounts: JSON.parse(JSON.stringify(accounts)),
    };
}

/**
 * Keep the gate in step after an in-place usage patch (_usageUpdateCardDOM).
 * The gate takes the markup of the new state only when all three hold:
 *   - the page was in step before the patch (the snapshot key is the gate's);
 *   - every listed card took the whole patch (the caller checks that);
 *   - the patch drew every change: the pre-patch accounts with ONLY the
 *     fields that the patch draws (usagePatchedCopy, usage-card-patch.js) render
 *     the same markup as the new state. A payload that also changed another
 *     field (a label, a validation status) fails this, and the next render
 *     writes.
 * String work only: no DOM write.
 * @param {{key: string, accounts: Array<object>}|null} snapshot - accountsGateSnapshot() before the merge.
 * @param {Array<number>} ids - The patched accounts.
 * @param {boolean} withDetails - The patch drew the details sections too.
 */
function syncAccountsGateAfterPatch(snapshot, ids, withDetails) {
    if (!snapshot || snapshot.key !== _accountsGate.markup) return;
    if (typeof usagePatchedCopy !== 'function') return;
    const real = window.jackedState.accounts;
    const drawn = usagePatchedCopy(snapshot.accounts, ids, withDetails);
    let drawnKey;
    // Sub-renders read the state (renderCacheAge finds the account there).
    window.jackedState.accounts = drawn;
    try {
        drawnKey = accountsCompareKey(renderAccounts(drawn));
    } finally {
        window.jackedState.accounts = real;
    }
    const fullKey = accountsCompareKey(_renderAccountsMarkup());
    if (drawnKey === fullKey) _accountsGate.markup = fullKey;
    armAccountsBoundaryTimer();
}

/**
 * Re-render the accounts view through the gate (drawAccountsView). A call
 * on another route does nothing.
 */
function rerenderAccountsView() {
    if (window.jackedState.activeRoute !== 'accounts') return;
    if (typeof renderAccounts !== 'function') return;
    drawAccountsView();
}

// The boundary timer does not run while the page is hidden. When the page
// shows again, the timer is set again; a time that passed while the page
// was hidden then fires after the shortest wait.
if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
    document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'hidden') {
            if (_accountsGate.timer !== null) {
                clearTimeout(_accountsGate.timer);
                _accountsGate.timer = null;
            }
            return;
        }
        armAccountsBoundaryTimer();
    });
}
