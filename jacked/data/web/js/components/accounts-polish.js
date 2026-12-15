/**
 * jacked web dashboard: accounts view polish.
 *
 * Loaded after accounts.js. Adds provider filter chips above the account
 * cards and remembers the open/closed state of the Swap History and Decision
 * Log accordions (closed by default, so the cards stay front and center).
 * Events are delegated on document, so the accounts view needs no extra
 * binding call after each render.
 */

const _PROVIDER_FILTER_LABELS = { claude: 'Claude', codex: 'Codex', grok: 'Grok', antigravity: 'Antigravity' };
const _ACCORDION_STORAGE_KEYS = {
    'swap-history': 'jacked_accordion_swap_history',
    'decision-log': 'jacked_accordion_decision_log',
};
const _FILTER_CHIP_BASE = 'provider-filter-chip inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-medium border transition-colors active:scale-[0.96]';
const _FILTER_CHIP_ON = 'bg-blue-600/20 border-blue-500 text-blue-100';
const _FILTER_CHIP_OFF = 'bg-slate-800 border-slate-700 text-slate-300 hover:border-slate-500 hover:text-white';

function _accountProvider(acct) {
    return String((acct && acct.provider) || 'claude').toLowerCase();
}

function currentProviderFilter() {
    const st = (typeof window !== 'undefined' && window.jackedState) || {};
    return st.providerFilter || 'all';
}

/**
 * The accounts that the provider filter keeps. A filter that matches no
 * account (its last account was removed) resets to all.
 */
function filterAccountsByProvider(accounts) {
    const list = Array.isArray(accounts) ? accounts : [];
    const filter = currentProviderFilter();
    if (filter === 'all') return list;
    const kept = list.filter((a) => _accountProvider(a) === filter);
    if (kept.length === 0 && window.jackedState) {
        window.jackedState.providerFilter = 'all';
        return list;
    }
    return kept;
}

/**
 * The account id order after moving one card up (-1) or down (+1), or null
 * when it cannot move. Under a provider filter the card trades places with
 * the next card that is SHOWN, never with a hidden account of another
 * provider (that swap would change nothing on screen).
 */
function priorityOrderAfterMove(accounts, accountId, direction) {
    const sorted = (Array.isArray(accounts) ? accounts : [])
        .filter((a) => !a.is_deleted)
        .sort((a, b) => (a.priority || 0) - (b.priority || 0));
    const shown = filterAccountsByProvider(sorted);
    const pos = shown.findIndex((a) => String(a.id) === String(accountId));
    const neighbor = pos < 0 ? undefined : shown[pos + direction];
    if (!neighbor) return null;
    const i = sorted.indexOf(shown[pos]);
    const j = sorted.indexOf(neighbor);
    [sorted[i], sorted[j]] = [sorted[j], sorted[i]];
    return sorted.map((a) => a.id);
}

/** Filter chips, shown only when the accounts span two or more providers. */
function renderProviderFilterBar(accounts) {
    const counts = {};
    (Array.isArray(accounts) ? accounts : []).forEach((a) => {
        const p = _accountProvider(a);
        counts[p] = (counts[p] || 0) + 1;
    });
    const providers = Object.keys(counts);
    const filter = currentProviderFilter();
    if (providers.length < 2 && filter === 'all') return '';
    const total = providers.reduce((n, p) => n + counts[p], 0);
    const chip = (key, label, count) => {
        const on = filter === key;
        return `<button type="button" class="${_FILTER_CHIP_BASE} ${on ? _FILTER_CHIP_ON : _FILTER_CHIP_OFF}" ` +
            `data-provider-filter="${escapeHtml(key)}" aria-pressed="${on}">${escapeHtml(label)}` +
            `<span class="tabular-nums text-slate-400">${count}</span></button>`;
    };
    const chips = [chip('all', 'All', total)].concat(
        providers.map((p) => chip(p, _PROVIDER_FILTER_LABELS[p] || p, counts[p]))
    );
    return `<div class="flex flex-wrap items-center gap-2 mb-3" role="toolbar" aria-label="Filter accounts by provider">${chips.join('')}</div>`;
}

/** The ` open` attribute of a remembered accordion, or '' when closed. */
function accordionOpenAttr(key) {
    const storageKey = _ACCORDION_STORAGE_KEYS[key];
    try {
        return storageKey && localStorage.getItem(storageKey) === '1' ? ' open' : '';
    } catch (e) {
        return '';
    }
}

function _onProviderFilterClick(ev) {
    const target = ev.target && ev.target.closest ? ev.target.closest('[data-provider-filter]') : null;
    if (!target || !window.jackedState) return;
    const next = target.getAttribute('data-provider-filter') || 'all';
    if (next === currentProviderFilter()) return;
    window.jackedState.providerFilter = next;
    if (typeof rerenderAccountsView === 'function') rerenderAccountsView();
}

// Session ids whose evidence details are open. Every refresh rebuilds the
// cards; without this an open details toggle snaps shut under the reader.
const _openSessionEvidence = new Set();

/** The ` open` attribute of a session's evidence details (sessions.js), or ''. */
function sessionEvidenceOpenAttr(sessionId) {
    return sessionId && _openSessionEvidence.has(String(sessionId)) ? ' open' : '';
}

function _onAccordionToggle(ev) {
    const el = ev.target;
    const sid = el && el.getAttribute ? el.getAttribute('data-session-id') : null;
    if (sid && el.classList && el.classList.contains('session-evidence-details')) {
        if (el.open) _openSessionEvidence.add(sid); else _openSessionEvidence.delete(sid);
        return;
    }
    const key = el && el.getAttribute ? el.getAttribute('data-accordion') : null;
    const storageKey = key ? _ACCORDION_STORAGE_KEYS[key] : null;
    if (!storageKey) return;
    try {
        localStorage.setItem(storageKey, el.open ? '1' : '0');
    } catch (e) {
        /* no storage: the state lasts for this page only */
    }
}

if (typeof document !== 'undefined' && document.addEventListener) {
    document.addEventListener('click', _onProviderFilterClick);
    // toggle does not bubble; the capture phase still sees it.
    document.addEventListener('toggle', _onAccordionToggle, true);
}

if (typeof module !== 'undefined' && module.exports) {
    module.exports = {
        filterAccountsByProvider, renderProviderFilterBar, accordionOpenAttr, priorityOrderAfterMove, sessionEvidenceOpenAttr,
    };
}
