/**
 * Where a sign-in prompt is drawn.
 *
 * Add Account has no card yet, so its prompt stays in #oauth-flow-status
 * at the top of the accounts page. Re-auth of an account that is on screen
 * lands in that card's [data-auth-for] slot, under the name, so a one-time
 * code is next to the account you clicked.
 *
 * Loaded before oauth-flows.js. Callers look these names up at call time.
 */

function rememberAuthFlowAccount(provider, accountId) {
    const state = (window.jackedState = window.jackedState || {});
    const map = (state._authFlowAccount = state._authFlowAccount || {});
    if (accountId == null || accountId === '') delete map[provider];
    else map[provider] = String(accountId);
}

function authFlowAccount(provider) {
    const map = window.jackedState && window.jackedState._authFlowAccount;
    return (map && map[provider]) || null;
}

function _authForSelector(accountId) {
    const id = accountId == null ? '' : String(accountId);
    return /^\d+$/.test(id) ? '[data-auth-for="' + id + '"]' : null;
}

/** The card slot for a numeric account id, or the page banner. */
function authStatusSlot(accountId) {
    const page = typeof document !== 'undefined' ? document.getElementById('oauth-flow-status') : null;
    const sel = _authForSelector(accountId);
    if (sel && document.querySelector) {
        const slot = document.querySelector(sel);
        if (slot) return slot;
    }
    return page;
}

/** The slot for the account a provider re-auth is aimed at, else the page banner. */
function providerAuthSlot(provider) {
    return authStatusSlot(authFlowAccount(provider));
}

/** Bring a card slot into view once it has the prompt. A page banner is left alone. */
function pinAuthSlot(slot) {
    if (!slot || !slot.hasAttribute || !slot.hasAttribute('data-auth-for')) return;
    if (typeof slot.scrollIntoView === 'function') {
        slot.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    }
}

/**
 * The re-login pill on a Codex, Grok or Antigravity card. The menu row and
 * this pill start the same sign-in.
 */
function startCliRelogin(provider, id, email) {
    const starters = {
        codex: typeof startCodexReauthFlow === 'function' ? startCodexReauthFlow : null,
        grok: typeof startGrokReauthFlow === 'function' ? startGrokReauthFlow : null,
        antigravity: typeof startReauthAntigravityFlow === 'function' ? startReauthAntigravityFlow : null,
    };
    const start = starters[provider];
    if (!start) return;
    if (window.jackedState && window.jackedState._accountActionInFlight) {
        if (typeof showToast === 'function') showToast('Another action is in progress', 'warning', 2000);
        return;
    }
    start(id, email);
}

if (typeof document !== 'undefined' && document.addEventListener && !document._jackedCliRelogin) {
    document._jackedCliRelogin = true;
    document.addEventListener('click', (e) => {
        const pill = e.target && e.target.closest && e.target.closest('button.token-pill[data-action="relogin"]');
        if (!pill) return;
        startCliRelogin(pill.getAttribute('data-provider'), pill.getAttribute('data-account-id'), pill.getAttribute('data-email') || '');
    });
}
