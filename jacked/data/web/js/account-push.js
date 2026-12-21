/**
 * jacked web dashboard: the account push handlers
 * The handlers of the push events that change the accounts view
 * (credentials_changed, accounts_changed, accounts_usage_changed,
 * remote_access_changed, swap_log_changed). Each handler reads again what
 * changed and draws the view through the gate (accounts-gate.js). Load it
 * after websocket.js.
 */

// ---------------------------------------------------------------------------
// Account push handlers, registered before connect() is called
// ---------------------------------------------------------------------------
/**
 * Re-render the accounts view after a push event, unless a bulk usage
 * refresh runs: its handler calls refreshAndRender() when it finishes.
 * rerenderAccountsView() keeps the open menu, the expanded accounts, the
 * OAuth banner and the typed text.
 */
function _rerenderAfterPush() {
    if (window.jackedState && window.jackedState._usageRefreshInProgress) return;
    if (typeof rerenderAccountsView === 'function') rerenderAccountsView();
}

// How long a switch that the page knows about (its own switch, or an
// auto-swap that the server announced) explains a credentials_changed.
const _EXPECTED_CREDENTIAL_MS = 30_000;

/**
 * Record that the active credential is about to move to accountId. A
 * credentials_changed that lands on that account inside the window is the
 * known switch, so the page shows no "Credentials changed" notice for it.
 */
function noteExpectedCredential(accountId) {
    if (accountId === null || accountId === undefined || !window.jackedState) return;
    window.jackedState._expectedCredential = {
        accountId: Number(accountId),
        until: Date.now() + _EXPECTED_CREDENTIAL_MS,
    };
}

function _isExpectedCredential() {
    const expected = window.jackedState && window.jackedState._expectedCredential;
    if (!expected || Date.now() >= expected.until) return false;
    return Number(window.jackedState.activeCredentialAccountId) === expected.accountId;
}

/**
 * The last account that the active credential resolved to. A state with no
 * account (a resolver failure, a conflict) does not change it.
 */
function _knownCredentialAccount() {
    const st = window.jackedState;
    const id = st.activeCredentialAccountId;
    if (id !== null && id !== undefined) st._knownCredentialAccountId = Number(id);
    return st._knownCredentialAccountId ?? null;
}

// The active credential identity changed (the session observer sends it).
// The event carries no credential: the page refetches the active credential,
// the accounts and the session states (the selected account is in them).
// The identity key also holds the resolver state and the selected account,
// so the notice shows only when the credential resolves to another account
// than the last one, and the page did not expect that change.
jackedWS.on('credentials_changed', async (msg) => {
    const before = _knownCredentialAccount();
    if (typeof loadActiveCredential === 'function') await loadActiveCredential();
    if (typeof loadAccounts === 'function') await loadAccounts();
    if (typeof loadActiveSessions === 'function') await loadActiveSessions();
    _rerenderAfterPush();
    const after = window.jackedState.activeCredentialAccountId;
    const moved = after !== null && after !== undefined && before !== null && Number(after) !== before;
    _knownCredentialAccount();
    if (moved && !_isExpectedCredential()) showPersistentCredentialToast(msg.timestamp);
});

// A row of the accounts table changed (the accounts watcher sends it). The
// active credential is read again too: a deleted active account makes that
// answer unusable.
jackedWS.on('accounts_changed', async () => {
    if (typeof loadAccounts === 'function') await loadAccounts();
    if (typeof loadActiveCredential === 'function') await loadActiveCredential();
    _rerenderAfterPush();
});

/**
 * The parts of a card that the usage data draws and that
 * _usageUpdateCardDOM() does not patch: the usage block badge, and whether
 * the card has a details section. When one of them changes, the card needs
 * a rebuild.
 */
function _usageCardShape(acct) {
    if (!acct) return null;
    const usage = acct.usage || {};
    return JSON.stringify([
        typeof renderUsageBlockBadge === 'function' ? renderUsageBlockBadge(acct) : null,
        !!(usage.per_model && Object.keys(usage.per_model).length),
        !!(usage.extra_usage && usage.extra_usage.is_enabled),
    ]);
}

// Only the usage columns of some accounts changed (the accounts watcher
// sends their ids, and no value). The page refetches the accounts and
// patches each card in place, as usage_poll_updated does: no rebuild.
jackedWS.on('accounts_usage_changed', async (msg) => {
    const d = msg.payload || {};
    const ids = Array.isArray(d.account_ids) ? d.account_ids.filter(Number.isInteger) : [];
    if (!ids.length || typeof loadAccounts !== 'function') return;
    const find = (id) => (window.jackedState.accounts || []).find((a) => a.id === id);
    const before = new Map(ids.map((id) => [id, _usageCardShape(find(id))]));
    // The same read can reveal an external sign-in on a different card.
    const activeIds = () => (window.jackedState.accounts || []).filter(a => a.is_active_account).map(a => a.id).join(',');
    const previousActive = activeIds();
    // The gate's view of the page before the new values arrive (accounts-gate.js).
    const snapshot = typeof accountsGateSnapshot === 'function' ? accountsGateSnapshot() : null;
    await loadAccounts();
    // A bulk usage refresh draws every card itself when it finishes.
    if (window.jackedState._usageRefreshInProgress) return;
    if (activeIds() !== previousActive || ids.some((id) => _usageCardShape(find(id)) !== before.get(id))) {
        _rerenderAfterPush();
        return;
    }
    let allPatched = true;
    for (const id of ids) {
        const acct = find(id);
        const card = document.querySelector('[data-account-id="' + id + '"]');
        if (!acct || !card) { allPatched = false; continue; }
        if (!_usageUpdateCardDOM(card, acct)) allPatched = false;
        // The per-model list and the extra usage credits, inside the details
        // section. The section node stays, so an expanded section stays open.
        const details = card.querySelector('.account-details[data-details-id="' + id + '"]');
        if (details && typeof renderPerModelBars === 'function' && typeof renderExtraUsageCredits === 'function') {
            details.innerHTML = renderPerModelBars(acct.usage) + renderExtraUsageCredits(acct.usage);
        } else if (details) {
            allPatched = false;
        }
    }
    // Each listed card shows the new values: keep the gate in step.
    if (allPatched && typeof syncAccountsGateAfterPatch === 'function') syncAccountsGateAfterPatch(snapshot, ids, true);
});

// One-time device-auth code (Codex, Grok): updates the account's sign-in
// prompt without another HTTP poll.
jackedWS.on('provider_login_code', (msg) => {
    const provider = ((msg && msg.payload) || {}).provider;
    const handler = provider === 'grok' ? handleGrokLoginCode : handleCodexLoginCode;
    if (typeof handler === 'function') handler(msg);
});

// The remote-access setting changed. The event carries no value, because
// the answer (may this page switch accounts?) depends on the address of
// each page: the page asks the server again.
jackedWS.on('remote_access_changed', async () => {
    if (typeof loadActiveCredential === 'function') await loadActiveCredential();
    _rerenderAfterPush();
});

// The swap log changed (the accounts watcher sends it). Only the swap
// history reloads; the accounts view is not rebuilt.
jackedWS.on('swap_log_changed', async () => {
    if (!document.getElementById('swap-history-container')) return;
    if (typeof reloadSwapLog === 'function') await reloadSwapLog();
});

// ---------------------------------------------------------------------------
// Persistent credential change toast (non-auto-dismissing)
// ---------------------------------------------------------------------------
function showPersistentCredentialToast(timestamp) {
    const container = document.getElementById('toast-container');
    if (!container) return;

    // Remove any existing credential toast (no stacking)
    const existing = container.querySelector('[data-credential-toast]');
    if (existing) existing.remove();

    const time = timestamp
        ? new Date(timestamp * 1000).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit', second: '2-digit' })
        : 'just now';

    const toast = document.createElement('div');
    toast.className = 'toast border rounded-lg px-4 py-3 text-sm shadow-lg max-w-full md:max-w-sm bg-blue-900 border-blue-700 text-blue-200 flex items-center justify-between gap-3';
    toast.setAttribute('data-credential-toast', 'true');
    toast.innerHTML = `
        <span>Credentials changed at ${escapeHtml(time)}</span>
        <button class="text-blue-400 hover:text-white text-xs font-medium px-2 py-1 rounded hover:bg-blue-800 transition-colors" onclick="this.closest('.toast').remove()">Dismiss</button>
    `;
    container.appendChild(toast);
}
