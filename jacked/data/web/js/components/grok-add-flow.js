/**
 * jacked web dashboard: the Add Account > Grok flow and the Grok Re-auth row.
 *
 * Loaded by index.html after oauth-flows.js and before account-actions.js. It
 * reads names from other scripts only at call time, never at load time:
 * buildOAuthBanner and OAUTH_ACCENT_BLUE (oauth-flows.js), and api,
 * showToast and refreshAndRender (app.js).
 *
 * Grok keeps its own login. Add imports a login that a terminal `grok login`
 * signed in on the computer that runs jacked. Only a new login or Re-auth
 * starts Grok in an isolated home and asks it to open a browser.
 * When the sign-in ends, the server stores the login and pushes the result
 * over the WebSocket (provider_login_finished, websocket.js), and
 * handleProviderLoginFinished shows it. The messages come from the server,
 * so the banner is built node by node and never reaches innerHTML.
 */

const GROK_NOTICE_CLASS = 'bg-amber-900/30 border border-amber-700 rounded-lg px-4 py-3 text-sm text-amber-200';

function _grokSlot() {
    return (typeof providerAuthSlot === 'function' && providerAuthSlot('grok'))
        || document.getElementById('oauth-flow-status');
}

function showGrokNotice(message, extra) {
    // Re-look-up the slot: the accounts view can re-render while the request runs.
    const slot = _grokSlot();
    if (!slot) {
        showToast(message, 'warning', 10000);
        return;
    }
    slot.textContent = '';
    const banner = document.createElement('div');
    banner.className = GROK_NOTICE_CLASS;
    banner.appendChild(document.createTextNode(message));
    const code = extra && extra.user_code;
    if (code && typeof _renderCodexDeviceCodeRow === 'function') {
        _renderCodexDeviceCodeRow(banner, (extra && extra.verification_url) || '', code, 'Open Grok sign-in');
    }
    slot.appendChild(banner);
    if (typeof pinAuthSlot === 'function') pinAuthSlot(slot);
}

async function _runGrokRequest(path, busyText, onImported) {
    window.jackedState._accountActionInFlight = true;
    const statusEl = _grokSlot();
    if (statusEl) buildOAuthBanner(statusEl, OAUTH_ACCENT_BLUE, busyText);
    try {
        const result = await api.post(path);
        if (result && result.profile_login) {
            showGrokNotice(result.message || 'Finish signing in to Grok in your browser.', result);
            return;
        }
        const slot = _grokSlot();
        if (slot) slot.textContent = '';
        await onImported(result || {});
    } catch (e) {
        showGrokNotice((e && e.message) || 'jacked could not start the Grok sign-in.');
    } finally {
        window.jackedState._accountActionInFlight = false;
    }
}

async function startAddGrokFlow() {
    if (typeof rememberAuthFlowAccount === 'function') rememberAuthFlowAccount('grok', null);
    const opts = arguments[0] || {};
    const qs = opts.newLogin ? '&new_login=true' : '';
    return _runGrokRequest(
        '/api/auth/accounts/add?provider=grok' + qs,
        opts.newLogin ? 'Opening Grok sign-in…' : 'Checking your signed-in Grok account…',
        async (result) => {
            showToast(`Connected Grok account ${result.email || ''}`.trim(), 'success');
            await refreshAndRender();
        },
    );
}

async function startGrokReauthFlow(id, email) {
    if (typeof rememberAuthFlowAccount === 'function') rememberAuthFlowAccount('grok', id);
    return _runGrokRequest(
        `/api/auth/accounts/${encodeURIComponent(id)}/reauth`,
        `Opening the Grok sign-in for ${email || 'this account'}…`,
        async () => { await refreshAndRender(); },
    );
}

/**
 * Show the result of a Grok sign-in that the server pushed, then re-render.
 * @param {{payload?: {provider?: string, ok?: boolean, message?: string}}} msg
 */
async function handleProviderLoginFinished(msg) {
    const result = (msg && msg.payload) || {};
    if (result.provider === 'codex' && typeof handleCodexLoginFinished === 'function') {
        return handleCodexLoginFinished(msg);
    }
    if (result.provider === 'antigravity' && typeof handleAntigravityLoginFinished === 'function') {
        return handleAntigravityLoginFinished(msg);
    }
    if (result.provider !== 'grok') return;
    const slot = _grokSlot();
    if (result.ok) {
        if (slot) slot.textContent = '';
        showToast(result.message || 'The Grok sign-in is done.', 'success');
    } else {
        showGrokNotice(result.message || 'The Grok sign-in did not finish.');
    }
    if (typeof rememberAuthFlowAccount === 'function') rememberAuthFlowAccount('grok', null);
    await refreshAndRender();
}

function handleGrokLoginCode(msg) {
    const payload = (msg && msg.payload) || {};
    if (payload.provider !== 'grok' || !payload.user_code) return;
    if (typeof rememberAuthFlowAccount === 'function' && Object.prototype.hasOwnProperty.call(payload, 'account_id')) {
        rememberAuthFlowAccount('grok', payload.account_id);
    }
    showGrokNotice('Enter this one-time code to finish signing in to Grok.', {
        user_code: payload.user_code,
        verification_url: payload.verification_url || '',
    });
}
