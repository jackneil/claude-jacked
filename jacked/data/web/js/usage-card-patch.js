/**
 * jacked web dashboard: the usage view of one account card
 * The overlay that a usage refresh shows on a card, and the in-place patch of
 * the usage bars, the plan label and the cache age (_usageUpdateCardDOM). The
 * usage handlers in websocket.js and account-push.js call these functions.
 * Load it after websocket.js.
 */

// ---------------------------------------------------------------------------
// Usage refresh — overlay banner helpers (DOM API, no innerHTML)
// ---------------------------------------------------------------------------

/**
 * Create an SVG icon element from a path definition.
 * @param {string} pathD - SVG path d attribute.
 * @param {string} [cls] - Additional CSS classes.
 * @returns {SVGElement}
 */
function _usageCreateIcon(pathD, cls) {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('class', 'status-icon w-3.5 h-3.5' + (cls ? ' ' + cls : ''));
    svg.setAttribute('fill', 'none');
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('aria-hidden', 'true');
    const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
    path.setAttribute('stroke-linecap', 'round');
    path.setAttribute('stroke-linejoin', 'round');
    path.setAttribute('stroke-width', '2');
    path.setAttribute('d', pathD);
    svg.appendChild(path);
    return svg;
}

// SVG path data for status icons
const _USAGE_ICON_PATHS = {
    queued: 'M12 8v4l3 3m6-3a9 9 0 11-18 0 9 9 0 0118 0z',       // clock
    done: 'M5 13l4 4L19 7',                                          // checkmark
    failed: 'M6 18L18 6M6 6l12 12',                                  // X
};

// Overlay display durations (ms) — also referenced by account-actions.js
const _OVERLAY_DONE_MS = 2000;
const _OVERLAY_FAILED_MS = 3000;
const _OVERLAY_FADE_FALLBACK_MS = 500;  // Must be >= CSS overlayFadeOut duration (400ms)

/**
 * Inject a status overlay banner at the top of a card.
 * Uses DOM API exclusively — no innerHTML.
 */
function _usageInjectOverlay(card, status, text) {
    const existing = card.querySelector('.usage-status-overlay');
    if (existing) existing.remove();

    const overlay = document.createElement('div');
    overlay.className = 'usage-status-overlay status-' + status;
    overlay.setAttribute('role', status === 'failed' ? 'alert' : 'status');
    overlay.setAttribute('aria-live', status === 'failed' ? 'assertive' : 'polite');

    // Icon: spinner div for checking, SVG for others
    if (status === 'checking') {
        const spinner = document.createElement('div');
        spinner.className = 'status-spinner';
        overlay.appendChild(spinner);
    } else if (_USAGE_ICON_PATHS[status]) {
        overlay.appendChild(_usageCreateIcon(_USAGE_ICON_PATHS[status]));
    }

    const span = document.createElement('span');
    span.textContent = text;
    overlay.appendChild(span);

    card.prepend(overlay);
}

/**
 * Remove overlay with fade-out animation.
 */
function _usageRemoveOverlay(card) {
    const overlay = card.querySelector('.usage-status-overlay');
    if (!overlay) return;
    overlay.classList.add('removing');
    overlay.addEventListener('animationend', () => overlay.remove(), { once: true });
    // Fallback if animation doesn't fire (reduced motion, etc.)
    setTimeout(() => { if (overlay.parentNode) overlay.remove(); }, _OVERLAY_FADE_FALLBACK_MS);
}

/**
 * The account fields that an in-place usage patch draws, and only those.
 * _usageUpdateCardDOM draws them into the bars (the values, the resets and
 * the windows), the binding bar (usage.binding_model, from _binding_model or
 * usage), the plan label (plan), the reset chip (reset_credits) and the cache
 * age (usage_cached_at and the poll fields). The details section (usage.per_model, usage.extra_usage) is
 * drawn only by the accounts_usage_changed path. keeper_state is not here:
 * the bars read it, but the menu dot draws it too, and the patch does not
 * draw the dot. The gate (accounts-gate.js syncAccountsGateAfterPatch) reads this
 * list: it follows a patch only when these fields explain all of the change.
 */
const USAGE_PATCH_FIELDS = [
    'cached_usage_5h', 'cached_usage_7d', 'cached_5h_resets_at', 'cached_7d_resets_at',
    'windows', 'plan', 'usage_cached_at', '_binding_model', 'reset_credits',
    '_poll_interval', '_poll_tier', '_last_poll_at',
];

/**
 * A copy of the accounts before a usage patch, with only the fields that
 * the patch draws (USAGE_PATCH_FIELDS) taken from the accounts now, for the
 * listed ids. withDetails: the patch drew the details section too.
 * @param {Array<object>} beforeAccounts - A copy taken before the merge.
 * @param {Array<number>} ids - The patched accounts.
 * @param {boolean} withDetails
 * @returns {Array<object>}
 */
function usagePatchedCopy(beforeAccounts, ids, withDetails) {
    const nowAccounts = (window.jackedState && window.jackedState.accounts) || [];
    return beforeAccounts.map((a) => {
        if (!ids.includes(a.id)) return a;
        const cur = nowAccounts.find((x) => x.id === a.id);
        if (!cur) return a;
        const copy = Object.assign({}, a);
        for (const f of USAGE_PATCH_FIELDS) {
            // The patch redraws the plan label only for a plan object.
            if (f === 'plan') {
                if (cur.plan && typeof cur.plan === 'object') copy.plan = cur.plan;
                continue;
            }
            if (Object.prototype.hasOwnProperty.call(cur, f)) copy[f] = cur[f];
            else delete copy[f];
        }
        const curUsage = cur.usage || {};
        const usage = Object.assign({}, a.usage || {}, { binding_model: curUsage.binding_model });
        if (withDetails) {
            usage.per_model = curUsage.per_model;
            usage.extra_usage = curUsage.extra_usage;
        }
        copy.usage = (a.usage == null && cur.usage == null) ? cur.usage : usage;
        return copy;
    });
}

/**
 * Merge a usage event into window.jackedState.accounts. Returns the binding
 * model of the event and the merged account (the event alone when the state
 * has no such account).
 */
function _mergeUsageIntoState(acctData) {
    // Resolve the binding model from whichever payload shape arrived: the
    // active-poll payload carries a flat _binding_model; the bulk-refresh
    // payload is the full response with a nested usage.binding_model.
    const resolvedBinding = (acctData._binding_model !== undefined)
        ? acctData._binding_model
        : ((acctData.usage && acctData.usage.binding_model) || null);

    // Merge into window.jackedState.accounts, then normalize to the nested shape.
    // The flat poll payload has no `usage` key, so without this fold a later
    // state-only re-render (e.g. a session-control toggle that doesn't refetch)
    // would read a stale usage.binding_model and resurrect an old inline bar.
    // Note: the poll carries only the compact binding_model, not per_model, so
    // the details-expander list can briefly lag the inline bar until the next
    // full /api/auth/accounts load — freshest data wins for the surfaced bar.
    if (window.jackedState && window.jackedState.accounts) {
        const idx = window.jackedState.accounts.findIndex(a => a.id === acctData.id);
        if (idx >= 0) {
            const acct = window.jackedState.accounts[idx];
            Object.assign(acct, acctData);
            acct.usage = Object.assign({}, acct.usage, { binding_model: resolvedBinding });
        }
    }
    // The merged account from state: a partial event (the poll payload has no
    // keeper_state, provider, plan or windows) keeps what the state knows, so
    // the bars keep their window states and the reset column keeps its reason.
    const merged = (window.jackedState && window.jackedState.accounts || []).find(a => a.id === acctData.id) || acctData;
    return { resolvedBinding, merged };
}

/** Replace the 5h, 7d and binding-model bars of a card. False when a part or a helper is missing. */
function _patchUsageBars(card, merged, resolvedBinding, noUsage) {
    let complete = true;
    // Re-render usage bars with the function that the card draws them with
    const usageContainer = card.querySelector('[data-usage-container]');
    const barHelpers = typeof renderCardWindowBar === 'function' &&
        typeof renderModelBar === 'function';
    if (!noUsage && (!usageContainer || !barHelpers)) complete = false;
    if (usageContainer && !noUsage && barHelpers) {

        // First two children of [data-usage-container] are the 5h and 7d bar wrappers
        const bar5h = usageContainer.children[0];
        const bar7d = usageContainer.children[1];
        if (bar5h && bar7d) {
            const temp5h = document.createElement('div');
            temp5h.insertAdjacentHTML('afterbegin', renderCardWindowBar(merged, 'five_hour'));
            if (temp5h.firstElementChild) bar5h.replaceWith(temp5h.firstElementChild);
            else complete = false;

            const temp7d = document.createElement('div');
            temp7d.insertAdjacentHTML('afterbegin', renderCardWindowBar(merged, 'seven_day'));
            if (temp7d.firstElementChild) bar7d.replaceWith(temp7d.firstElementChild);
            else complete = false;
        } else {
            complete = false;
        }

        // Inline binding-model bar (the [data-binding-bar] child after 7d). The
        // active-poll payload carries a flat _binding_model; the bulk-refresh
        // payload is the full response with a nested usage.binding_model —
        // accept either. Swapping innerHTML (not the wrapper) keeps the 5h/7d
        // child indexing above stable. renderModelBar draws the elapsed marker
        // of the limit's own window (window_seconds).
        const bindingWrap = usageContainer.querySelector('[data-binding-bar]');
        if (bindingWrap) {
            bindingWrap.innerHTML = resolvedBinding ? renderModelBar(resolvedBinding) : '';
        } else {
            complete = false;
        }
    }
    return complete;
}

/** Replace the plan label of a card. False when the event carries a plan and the card cannot show it. */
function _patchPlanLabel(card, acctData, merged) {
    let complete = true;
    // Plan label: only an event that carries a plan changes it. An event
    // without one (the active-poll payload from an older server) keeps the
    // label the card has.
    if (acctData.plan && typeof acctData.plan === 'object') {
        const planSpan = card.querySelector('[data-plan-label]');
        if (planSpan && typeof renderPlanLabel === 'function') {
            const tempPlan = document.createElement('div');
            tempPlan.insertAdjacentHTML('afterbegin', renderPlanLabel(merged));
            if (tempPlan.firstElementChild) planSpan.replaceWith(tempPlan.firstElementChild);
            else complete = false;
        } else {
            complete = false;
        }
    }
    return complete;
}

/** Replace the reset chip of a card. False when the event carries the resets and the card has no slot. */
function _patchResetCredits(card, acctData, merged) {
    // The active-poll payload does not carry the resets: the card keeps its chip.
    if (acctData.reset_credits === undefined) return true;
    const slot = card.querySelector('[data-reset-credits]');
    if (!slot || typeof renderResetCredits !== 'function') return false;
    const temp = document.createElement('div');
    temp.insertAdjacentHTML('afterbegin', renderResetCredits(merged));
    if (!temp.firstElementChild) return false;
    slot.replaceWith(temp.firstElementChild);
    return true;
}

/** Replace the cache age of a card. False when a card with usage has no cache age part. */
function _patchCacheAge(card, merged, noUsage) {
    let complete = true;
    // Update cache age text via data attribute. A provider with no usage
    // reader has no cache age on its card.
    if (!noUsage) {
        const cacheSpan = card.querySelector('[data-cache-age]');
        if (cacheSpan && typeof renderCacheAge === 'function') {
            const tempCache = document.createElement('div');
            tempCache.insertAdjacentHTML('afterbegin', renderCacheAge(merged.usage_cached_at, merged.id));
            const newCache = tempCache.firstElementChild;
            if (newCache) cacheSpan.replaceWith(newCache);
            else complete = false;
        } else {
            complete = false;
        }
    }
    return complete;
}

/**
 * Surgically update usage bars + cache age in an existing card DOM
 * without replacing the entire card (preserves event listeners).
 * Returns true only when it replaced every part that it owns (the bars, the
 * binding bar, the plan label when the event carries a plan, the reset chip
 * when the event carries the resets, the cache age).
 * A card that lacks a part, or a missing helper, returns false: the caller
 * then leaves the gate as it is, so the next render writes.
 *
 * Depends on data attributes set in accounts.js card template:
 *   [data-usage-container] — wraps 5h + 7d bar elements (children 0, 1)
 *   [data-binding-bar]     — the inline binding-model bar wrapper
 *   [data-plan-label]      — the plan label in row 2
 *   [data-reset-credits]   — the slot of the reset chip in row 2
 *   [data-cache-age]       — the cache age span in row 2
 */
function _usageUpdateCardDOM(card, acctData) {
    if (!acctData || !card) return false;
    const { resolvedBinding, merged } = _mergeUsageIntoState(acctData);
    // A provider with no usage reader has no bars to replace: its
    // first children are other rows.
    const noUsage = typeof providerHasUsage === 'function' && !providerHasUsage(merged);
    let complete = _patchUsageBars(card, merged, resolvedBinding, noUsage);
    complete = _patchPlanLabel(card, acctData, merged) && complete;
    complete = _patchResetCredits(card, acctData, merged) && complete;
    complete = _patchCacheAge(card, merged, noUsage) && complete;

    // The patched bars and cache age hold time values with no text yet, and
    // their reset times are new time boundaries.
    if (typeof onAccountsViewPatched === 'function') onAccountsViewPatched(card);
    else if (typeof formatTimeElements === 'function') formatTimeElements(card);
    return complete;
}
