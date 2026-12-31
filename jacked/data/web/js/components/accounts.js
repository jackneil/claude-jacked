/**
 * jacked web dashboard — accounts component (rendering)
 * Account list, cards, usage bars, expandable details.
 * Action handlers live in account-actions.js.
 */

// Model display name mapping
const MODEL_DISPLAY_NAMES = {
    sonnet: 'Sonnet',
    opus: 'Opus',
    oauth_apps: 'OAuth Apps',
    cowork: 'Cowork',
};

/**
 * Get subscription display text: "<plan> subscription". The plan name is the
 * one the server resolved (acct.plan.label: the provider's own plan name,
 * else the plan catalog's), so a renamed plan ("Max 20x" is now "Ultra")
 * needs no change here. A payload from an older server has no plan object:
 * then the subscription type, capitalized.
 */
function getSubDisplay(acct) {
    const plan = acct && acct.plan;
    let label = plan && typeof plan.label === 'string' ? plan.label.trim() : '';
    if (!label) {
        const sub = String((acct && acct.subscription_type) || '').trim();
        label = sub ? sub.charAt(0).toUpperCase() + sub.slice(1) : 'Unknown';
    }
    return label + ' subscription' + (typeof planOfferSuffix === 'function' ? planOfferSuffix(acct) : '');
}

// Hover text of a plan label when the account does not match the plan catalog
// that ships with this jacked release (acct.plan.drift). Only a jacked update
// changes the catalog. No em-dashes: this is user-facing copy.
const PLAN_DRIFT_HINT = 'The plan catalog in this jacked release does not match this account. Update jacked.';

/**
 * Render the plan label of the card info row. The hover gives the former plan
 * name ("Formerly Max 20x") and, on catalog drift, the update hint; a drift
 * label is underlined (dotted) so the hover can be found.
 * NOTE: data-plan-label is a DOM contract: _usageUpdateCardDOM (usage-card-patch.js)
 * replaces this span when a WebSocket event carries a plan.
 */
function renderPlanLabel(acct) {
    const plan = (acct && acct.plan) || {};
    // A provider with no plan that jacked can read (Grok) gets no label:
    // "Unknown subscription" would say nothing. Claude keeps "Unknown", because
    // its plan comes from the profile and can still arrive.
    const known = (typeof plan.label === 'string' && plan.label.trim()) || (acct && acct.subscription_type);
    if (!known && String((acct && acct.provider) || 'claude').toLowerCase() !== 'claude') return '';
    const parts = [];
    if (plan.formerly) parts.push('Formerly ' + plan.formerly);
    const drift = Array.isArray(plan.drift) && plan.drift.length > 0;
    if (drift) parts.push(PLAN_DRIFT_HINT);
    const title = parts.concat(typeof planOfferTitle === 'function' ? planOfferTitle(acct) : []).filter(Boolean).join('. ');
    const cls = 'text-xs text-slate-400' + (drift ? ' underline decoration-dotted underline-offset-2 cursor-help' : '');
    const titleAttr = title ? ` title="${escapeHtml(title)}"` : '';
    return `<span class="${cls}" data-plan-label${titleAttr}>${escapeHtml(getSubDisplay(acct))}</span>`;
}

/**
 * Get priority badge HTML.
 */
function getPriorityBadge(priority) {
    if (priority === 0) {
        return '<span class="badge badge-primary" title="First in the priority order">#1</span>';
    }
    return `<span class="badge badge-muted">#${priority + 1}</span>`;
}

/** The backend's default usage check interval (usage_check_interval, seconds). */
const USAGE_POLL_DEFAULT_SECS = 300;

/**
 * Render cache age display.
 * NOTE: data-cache-age is a DOM contract — queried by _usageUpdateCardDOM (usage-card-patch.js)
 * for surgical updates during usage refresh. Do not rename without updating consumers.
 * The age ("5m ago") and the next-check countdown are time values
 * (timeValueSpan, utils.js): formatTimeElements() fills their text, so the
 * markup changes only when the data changes.
 */
function renderCacheAge(usageCachedAt, acctId) {
    if (usageCachedAt === null || usageCachedAt === undefined) {
        return '<span class="text-xs text-slate-500" data-cache-age>Usage: never fetched</span>';
    }
    const ago = timeValueSpan(usageCachedAt * 1000, 'updated');
    let checkHtml = '';
    const ss = window.jackedState.swapSettings || {};
    if (ss.auto_swap_enabled && acctId === window.jackedState.activeCredentialAccountId) {
        var acctArr = window.jackedState.accounts || [];
        var acctObj = acctArr.find(function(a) { return a.id === acctId; });
        // The active-poll WS broadcast publishes the REAL interval, tier and
        // last poll time (_poll_interval, _poll_tier, _last_poll_at). Before
        // the first broadcast, count down from the usage read with the
        // backend default and show no tier: a tier guessed from the 5h value
        // is wrong for a plan with no 5-hour window.
        var published = acctObj ? Number(acctObj._poll_interval) : NaN;
        var pollInterval = Number.isFinite(published) && published > 0 ? published : USAGE_POLL_DEFAULT_SECS;
        var lastPollAt = (acctObj && acctObj._last_poll_at) || usageCachedAt;
        var tier = (acctObj && acctObj._poll_tier) || '';
        var countdown = timeValueSpan(lastPollAt * 1000, 'countdown', { 'next-check': ' ', interval: pollInterval, tier: tier }, 'text-teal-500');
        checkHtml = ' \u00b7 ' + countdown;
    }
    return '<span class="text-xs text-slate-500" data-cache-age>updated ' + ago + checkHtml + '</span>';
}

/**
 * Render per-model usage bars inside expandable details.
 */
function renderPerModelBars(usage) {
    if (!usage || !usage.per_model || Object.keys(usage.per_model).length === 0) {
        return '<div class="text-xs text-slate-500 mb-2">No per-model breakdown available</div>';
    }

    // Not "7-Day": a Codex named limit can have a window of another length.
    let html = '<div class="text-xs text-slate-400 font-medium mb-1.5">Per-Model Breakdown</div>';
    for (const [key, model] of Object.entries(usage.per_model)) {
        // Prefer the provider's display name (e.g. "Fable", "GPT-5.3-Codex-Spark");
        // fall back to the legacy static map, then the raw key. renderModelBar
        // draws the elapsed marker from the entry's own window_seconds.
        const label = model.label || MODEL_DISPLAY_NAMES[key] || key;
        html += renderModelBar(Object.assign({}, model, { label }));
    }
    return html;
}

/**
 * Render the inline "binding model" bar shown right under the 5h/7d bars — the
 * per-model weekly cap the provider flags as the currently-active constraint
 * (e.g. Fable at 92%). Returns a stable [data-binding-bar] wrapper ALWAYS (empty
 * inner when there's no binding model) so usage-card-patch.js can patch it in place and
 * the 5h/7d child indexing in _usageUpdateCardDOM stays fixed.
 */
function renderBindingBar(acct) {
    const bm = acct.usage && acct.usage.binding_model;
    // renderModelBar draws the elapsed marker of the limit's own window.
    const inner = bm ? renderModelBar(bm) : '';
    // Title stays on the wrapper (not the inner bar) so it survives usage-card-patch.js's
    // innerHTML swaps and clarifies that this row is a per-model cap, not
    // another time window like the 5h/7d bars above it. Not "weekly": a Codex
    // named limit can have a window of another length.
    return `<div data-binding-bar title="Per-model usage cap for this account">${inner}</div>`;
}

/**
 * Render extra usage credits section.
 */
function renderExtraUsageCredits(usage) {
    if (!usage || !usage.extra_usage || !usage.extra_usage.is_enabled) {
        return '';
    }

    const extra = usage.extra_usage;
    const used = extra.used_credits;
    const limit = extra.monthly_limit;
    const pct = extra.utilization || 0;

    let creditText;
    if (used !== null && used !== undefined && limit !== null && limit !== undefined) {
        creditText = `$${used.toFixed(2)} / $${limit.toFixed(2)} used`;
    } else {
        creditText = 'Extra usage enabled (no data yet)';
    }

    const colorClass = pct >= 90 ? 'red' : (pct >= 71 ? 'yellow' : 'green');
    // Themed via usageTextClass (usage.js, loaded before this file) so the America
    // 250 scheme recolors the percent label alongside the CSS-themed bar fill.
    const textColor = usageTextClass(colorClass);

    return `
        <div class="mt-2 pt-2 border-t border-slate-700/30">
            <div class="text-xs text-slate-400 font-medium mb-1.5">Extra Usage Credits</div>
            <div class="flex items-center gap-3 mb-1">
                <span class="text-xs text-slate-400 w-14 shrink-0">Credits</span>
                <div class="usage-bar flex-1">
                    <div class="fill ${colorClass}" style="width: ${Math.min(100, pct).toFixed(1)}%"></div>
                </div>
                <span class="text-xs font-mono w-10 text-right tabular-nums ${textColor}">${Math.round(pct)}%</span>
                <span class="text-xs text-slate-500 w-36 text-right tabular-nums">${escapeHtml(creditText)}</span>
            </div>
        </div>
    `;
}


/** True when a card has details to show: per-model limits or extra usage credits. */
function hasAccountDetails(acct) {
    const usage = acct.usage;
    return !!(usage && ((usage.per_model && Object.keys(usage.per_model).length > 0)
        || (usage.extra_usage && usage.extra_usage.is_enabled)));
}

/** The "Details" button of row 2, or '' when the card has no details. */
function renderDetailsToggle(acct) {
    if (!hasAccountDetails(acct)) return '';
    return `<button type="button" class="btn-toggle-details text-xs text-slate-400 hover:text-slate-200 transition-colors" data-id="${acct.id}" aria-expanded="false" aria-controls="account-details-${acct.id}">Details <span class="details-arrow" aria-hidden="true">\u25BC</span></button>`;
}

/** The details section, closed, under the usage bars. renderDetailsToggle draws its button. */
function renderExpandableDetails(acct) {
    if (!hasAccountDetails(acct)) return '';
    return `
        <div class="account-details hidden mt-2 pt-2 border-t border-slate-700/30" id="account-details-${acct.id}" data-details-id="${acct.id}">
            ${renderPerModelBars(acct.usage)}
            ${renderExtraUsageCredits(acct.usage)}
        </div>
    `;
}

/** Open or close a details section and make its button say so. The click handler and the restore after a rebuild both use this. */
function setAccountDetailsOpen(btn, details, open) {
    details.classList.toggle('hidden', !open);
    if (!btn) return;
    btn.setAttribute('aria-expanded', String(open));
    const arrow = btn.querySelector('.details-arrow');
    if (arrow) arrow.textContent = open ? '\u25B2' : '\u25BC';
}

/**
 * The usage resets a Codex account can still spend: "2 resets \u00b7 exp Jan 3".
 * Only a count above zero shows; no reading and no resets show nothing. The
 * server leaves out what has expired. The first expiry is a time boundary:
 * an open page then reads the accounts again (onAccountsTimeBoundary).
 * NOTE: the [data-reset-credits] slot is always there, so that
 * _patchResetCredits (usage-card-patch.js) can fill it on an open page.
 */
function renderResetCredits(acct) {
    const credits = acct && acct.reset_credits;
    const count = credits ? credits.available : null;
    const expires = credits && credits.next_expires_at ? new Date(credits.next_expires_at) : null;
    const known = !!expires && Number.isFinite(expires.getTime());
    if (known) noteTimeBoundary(expires.getTime());
    let chip = '';
    if (Number.isInteger(count) && count > 0 && !resetCreditsExpired(acct)) {
        const text = `${count} reset${count === 1 ? '' : 's'}`;
        const when = known ? ' \u00b7 exp ' + expires.toLocaleDateString([], { month: 'short', day: 'numeric' }) : '';
        const title = `${text} available for this account.` + (known
            ? ` The first one expires ${expires.toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' })}.` : '');
        chip = `<span class="reset-chip tabular-nums" title="${escapeHtml(title)}">${escapeHtml(text + when)}</span>`;
    }
    return `<span data-reset-credits>${chip}</span>`;
}

/** True when the first expiry of the resets has passed: the count of the last read is no longer right. */
function resetCreditsExpired(acct) {
    const at = acct && acct.reset_credits && acct.reset_credits.next_expires_at;
    return !!at && Date.now() >= new Date(at).getTime();
}

/**
 * One window bar of a card. A window that the plan does not have draws no row:
 * its hidden element keeps the child positions that the patch reads
 * (usage-card-patch.js draws its bars with this function too). The menu-bar
 * panel keeps its own "none" row.
 * @param {object} acct - Account payload.
 * @param {'five_hour'|'seven_day'} windowKey - The window.
 */
function renderCardWindowBar(acct, windowKey) {
    const hideAbsent = (opts) => (opts && opts.reason && opts.reason.none ? Object.assign({}, opts, { hidden: true }) : opts);
    if (windowKey === 'five_hour') {
        return renderUsageBar(acct.cached_usage_5h, acct.cached_5h_resets_at, windowElapsed(acct, 'five_hour'), '5h limit', hideAbsent(usageBarOpts(acct, 'five_hour')));
    }
    return renderUsageBar(acct.cached_usage_7d, acct.cached_7d_resets_at, windowElapsed(acct, 'seven_day'), '7d limit', hideAbsent(usageBarOpts(acct, 'seven_day')));
}

/**
 * The refresh button of a card. It stands beside the menu, at the right end of
 * row 1, because nothing before it there changes its place: people click it on
 * one card after another.
 */
function renderRefreshButton(acct) {
    return `<button class="btn-refresh-single relative p-1.5 rounded text-slate-400 hover:text-slate-200 hover:bg-slate-700 transition-colors" data-id="${acct.id}" title="Refresh usage" aria-label="Refresh usage">
                <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15"/></svg>
            </button>`;
}

/**
 * The right side of row 1: the actions people take often (Use Account and
 * refresh), and everything else behind the kebab (renderAccountMenu, account-menu.js).
 */
function renderActionButtons(acct, hasUsage) {
    const claude = (acct.provider || 'claude') === 'claude';
    const active = claude ? window.jackedState.activeCredentialAccountId === acct.id : acct.is_active_account;
    let setActiveHtml = '';
    if (active) {
        const label = claude ? 'Active in Claude Code' : acct.provider === 'codex'
            ? 'Active Codex login' : `Active in ${providerMeta(acct.provider).label}`;
        setActiveHtml = `<span class="text-xs px-3 py-1.5 bg-green-600/20 text-green-400 border border-green-600/30 rounded font-medium whitespace-nowrap">${escapeHtml(label)}</span>`;
    } else if (acct.is_active) {
        const base = 'text-xs px-3 py-1.5 bg-teal-600/20 text-teal-400 border border-teal-600/30 rounded font-medium whitespace-nowrap transition';
        const data = `data-id="${acct.id}" data-email="${escapeHtml(acct.email || '')}"`;
        if (window.jackedState.credentialActivationAllowed === false) {
            setActiveHtml = `<button class="btn-use-account ${base} opacity-50 cursor-not-allowed" ${data} disabled aria-disabled="true" title="${credentialSwitchHint()}">Use Account</button>`;
        } else if (acct.validation_status === 'invalid') {
            const action = claude ? 'btn-reauth' : `btn-reauth-${escapeHtml(acct.provider)}`;
            setActiveHtml = `<button type="button" class="${action} ${base} hover:bg-teal-600/40" ${data}>Re-auth</button>`;
        } else {
            setActiveHtml = `<button class="btn-use-account ${base} hover:bg-teal-600/40 active:scale-[0.96]" ${data}>Use Account</button>`;
        }
    }

    return `
        <div class="account-actions flex items-center gap-2 shrink-0">
            ${setActiveHtml}
            ${hasUsage ? renderRefreshButton(acct) : ''}
            ${renderAccountMenu(acct)}
        </div>
    `;
}

/** The up and down buttons that change the priority order. */
function renderPriorityButtons(acct, idx, total) {
    if (total <= 1) return '<div class="w-6 mr-2"></div>';
    const upDisabled = idx === 0 ? 'disabled' : '';
    const downDisabled = idx === total - 1 ? 'disabled' : '';
    return `
        <div class="flex flex-col gap-0.5 mr-2">
            <button class="priority-btn btn-priority-up" data-id="${acct.id}" ${upDisabled} title="Move up">
                <svg class="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M5 15l7-7 7 7"/></svg>
            </button>
            <button class="priority-btn btn-priority-down" data-id="${acct.id}" ${downDisabled} title="Move down">
                <svg class="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19 9l-7 7-7-7"/></svg>
            </button>
        </div>
    `;
}

/** Row 2: the subscription, the Codex resets, the usage age, and "Details". */
function renderAccountPlanRow(acct, hasUsage) {
    return `
        <div class="account-plan">
            ${renderPlanLabel(acct)}
            ${renderResetCredits(acct)}
            ${hasUsage ? renderCacheAge(acct.usage_cached_at, acct.id) : ''}
            ${renderDetailsToggle(acct)}
        </div>`;
}

/**
 * Render a single account card: row 1 (who it is, its tokens, Use Account,
 * refresh and the menu), row 2 (the subscription and the usage age), then the usage bars.
 */
function renderAccountCard(acct, idx, total, peers = []) {
    const provider = acct.provider || 'claude';
    // A provider with no usage reader gets one line in place of the
    // bars, and no usage age or refresh control.
    const hasUsage = typeof providerHasUsage !== 'function' || providerHasUsage(acct);
    const usage5h = hasUsage ? renderCardWindowBar(acct, 'five_hour') : renderNoUsageNote(acct);
    const usage7d = hasUsage ? renderCardWindowBar(acct, 'seven_day') : '';
    const showError = acct.last_error
        && (provider === 'grok' || acct.validation_status === 'invalid' || acct.consecutive_failures > 0);
    const disabledClass = getAccountStatus(acct) === 'disabled' ? ' opacity-60' : '';
    return `
        <div class="bg-slate-800 border border-slate-700 rounded-lg px-4 py-3 card-hover provider-card provider-${provider}${disabledClass}" data-account-id="${acct.id}">
            <div class="account-layout flex items-start">
                ${renderPriorityButtons(acct, idx, total)}
                <div class="account-body flex-1 min-w-0">
                    <div class="account-head">
                        ${renderAccountIdentity(acct, peers)}
                        ${renderActionButtons(acct, hasUsage)}
                    </div>
                    ${renderAccountPlanRow(acct, hasUsage)}
                    ${showError ? `<div class="account-error text-xs text-red-400">${escapeHtml(acct.last_error)}</div>` : ''}
                    <div class="account-auth-slot mb-2" data-auth-for="${acct.id}"></div>
                    <div data-usage-container>
                        ${usage5h}
                        ${usage7d}
                        ${renderBindingBar(acct)}
                        ${renderActiveSessions(acct)}
                        ${renderExpandableDetails(acct)}
                    </div>
                </div>
            </div>
            <div class="delete-confirm-container hidden" data-id="${acct.id}"></div>
        </div>
    `;
}

function renderAccounts(accounts) {
    const visible = (accounts || []).filter(a => !a.is_deleted);

    if (visible.length === 0) {
        return renderEmptyState();
    }

    const invalidCount = visible.filter(a => a.validation_status === 'invalid').length;
    let bannerHtml = '';
    if (invalidCount > 0) {
        bannerHtml = `
            <div class="bg-orange-900/30 border border-orange-700 rounded-lg px-4 py-3 mb-4 text-sm text-orange-200">
                <strong>${invalidCount} account${invalidCount > 1 ? 's' : ''}</strong> require${invalidCount === 1 ? 's' : ''} re-authentication.
                Tokens may have expired or been revoked.
            </div>
        `;
    }

    // Session isolation tip banner (dismissible via localStorage)
    let tipHtml = '';
    if (!localStorage.getItem('jacked_tip_dismissed')) {
        tipHtml = `
            <div id="session-tip-banner" class="bg-slate-700/50 border border-slate-600 rounded-lg px-4 py-3 mb-4 text-sm text-slate-300">
                <div class="flex items-start justify-between">
                    <div>
                        <strong>Use Account</strong> changes the login for one provider. Codex keeps its login in a background service: jacked offers to stop it after a switch, and the next Codex window starts on the new account. The Codex app and IDE keep their own copy: restart those yourself. To switch, do not sign out of Codex or run <code class="bg-slate-800 px-1.5 py-0.5 rounded text-teal-400 text-xs">codex login</code>: both kill the saved login.
                        The numbered badge shows priority. The green badge marks the active login.
                        For a separate Claude session, run <code class="bg-slate-800 px-1.5 py-0.5 rounded text-teal-400 text-xs">jacked claude &lt;id&gt;</code> or <code class="bg-slate-800 px-1.5 py-0.5 rounded text-teal-400 text-xs">jacked claude 2 --resume</code>.
                    </div>
                    <button id="btn-dismiss-tip" class="text-slate-500 hover:text-slate-300 ml-3 shrink-0 text-lg leading-none" title="Dismiss">&times;</button>
                </div>
            </div>
        `;
    }

    // One line, muted, only when this browser may not switch accounts — so the
    // greyed-out Use Account buttons below have a stated reason.
    const switchLockedHint = window.jackedState.credentialActivationAllowed === false
        ? `<div id="credential-switch-hint" class="text-xs text-slate-400 mb-4">${credentialSwitchHint()}</div>`
        : '';

    const shown = typeof filterAccountsByProvider === 'function' ? filterAccountsByProvider(visible) : visible;
    const sorted = [...shown].sort((a, b) => (a.priority || 0) - (b.priority || 0));
    const cardsHtml = sorted.map((acct, idx) => renderAccountCard(acct, idx, sorted.length, sorted)).join('');

    return `
        <div class="max-w-[1700px]">
            <div class="accounts-toolbar flex items-center justify-between mb-5">
                <h2 class="text-xl font-semibold text-white text-balance">Accounts</h2>
                <div class="flex items-center gap-2">
                    <button id="btn-refresh-all-usage" class="flex items-center gap-2 px-4 py-2 text-slate-300 hover:text-white hover:bg-slate-700 text-sm font-medium rounded-lg border border-slate-600 transition active:scale-[0.96]">
                        <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15"/></svg>
                        Refresh All Usage
                    </button>
                    <select id="sel-auto-refresh" class="bg-slate-700 border border-slate-600 text-slate-300 text-sm rounded-lg px-3 py-2 cursor-pointer hover:border-slate-500 transition-colors" title="Auto-refresh interval" aria-label="Auto-refresh interval">
                        <option value="0">Auto: Off</option>
                        <option value="120">Auto: 2 min</option>
                        <option value="300">Auto: 5 min</option>
                        <option value="600">Auto: 10 min</option>
                    </select>
                    <button id="btn-add-account" class="flex items-center gap-2 px-4 py-2 bg-blue-600 hover:bg-blue-500 text-white text-sm font-medium rounded-lg transition active:scale-[0.96]">
                        <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 4v16m8-8H4"/></svg>
                        Add Account
                    </button>
                </div>
            </div>
            ${switchLockedHint}
            ${typeof renderAutoSwapPanel === 'function' ? renderAutoSwapPanel() : ''}
            ${tipHtml}
            ${bannerHtml}
            <div id="oauth-flow-status"></div>
            ${typeof renderSessionControls === 'function' ? renderSessionControls() : ''}
            ${typeof renderSessionLookupResult === 'function' ? renderSessionLookupResult() : ''}
            ${typeof renderUnknownSessions === 'function' ? renderUnknownSessions() : ''}
            ${typeof renderProviderFilterBar === 'function' ? renderProviderFilterBar(visible) : ''}
            <!-- Responsive card grid (.accounts-grid in style.css): 2 columns only
                 when each card has a comfortable width. -->
            <div id="accounts-list" class="accounts-grid">
                ${cardsHtml}
            </div>
            <details class="mt-6 bg-slate-800 border border-slate-700 rounded-lg p-4" data-accordion="swap-history"${typeof accordionOpenAttr === 'function' ? accordionOpenAttr('swap-history') : ' open'}>
                <summary class="text-sm font-medium text-slate-300 cursor-pointer select-none">Swap History</summary>
                <div id="swap-history-container" class="overflow-x-auto mt-3">
                    <div class="text-xs text-slate-500">Loading...</div>
                </div>
            </details>
            <details class="mt-6 bg-slate-800 border border-slate-700 rounded-lg p-4" data-accordion="decision-log"${typeof accordionOpenAttr === 'function' ? accordionOpenAttr('decision-log') : ' open'}>
                <summary class="text-sm font-medium text-slate-300 cursor-pointer select-none">Decision Log</summary>
                <div id="decision-log-container" class="overflow-x-auto mt-3" data-show-all="false">
                    <div class="text-xs text-slate-500">Loading...</div>
                </div>
            </details>
        </div>
    `;
}

/**
 * Render empty state when no accounts exist.
 */
function renderEmptyState() {
    return `
        <div class="flex flex-col items-center justify-center py-24 px-8">
            <div class="w-16 h-16 rounded-full bg-slate-800 flex items-center justify-center mb-4">
                <svg class="w-8 h-8 text-slate-500" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M15 7a2 2 0 012 2m4 0a6 6 0 01-7.743 5.743L11 17H9v2H7v2H4a1 1 0 01-1-1v-2.586a1 1 0 01.293-.707l5.964-5.964A6 6 0 1121 9z"/></svg>
            </div>
            <h3 class="text-lg font-semibold text-white mb-1">No accounts connected</h3>
            <p class="text-sm text-slate-400 mb-6">Connect a Claude, Codex, Grok, or Antigravity account to get started</p>
            <button id="btn-add-account" class="flex items-center gap-2 px-6 py-3 bg-blue-600 hover:bg-blue-500 text-white font-medium rounded-lg transition active:scale-[0.96]">
                <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 4v16m8-8H4"/></svg>
                Add Account
            </button>
            <div id="oauth-flow-status" class="mt-4"></div>
        </div>
    `;
}
