/**
 * jacked - Antigravity account add & re-auth flows.
 *
 * Mirrors grok-add-flow.js: imports an untracked live `agy login` session or
 * launches isolated-home Google OAuth in the browser and renders the
 * `provider_login_finished` WebSocket result safely via textContent.
 */

const AGY_NOTICE_CLASS = 'bg-amber-900/30 border border-amber-700 rounded-lg px-4 py-3 text-sm text-amber-200';

function _agySlot() {
    return (typeof providerAuthSlot === 'function' && providerAuthSlot('antigravity'))
        || document.getElementById('oauth-flow-status');
}

function showAntigravityNotice(message) {
    const slot = _agySlot();
    if (!slot) {
        showToast(message, 'warning', 10000);
        return;
    }
    slot.textContent = '';
    const banner = document.createElement('div');
    banner.className = AGY_NOTICE_CLASS;
    banner.appendChild(document.createTextNode(message));
    slot.appendChild(banner);
}

async function _runAntigravityRequest(path, busyText, onImported) {
    const statusEl = _agySlot();
    if (statusEl) {
        statusEl.textContent = '';
        const box = document.createElement('div');
        box.className = 'text-xs text-slate-400 py-2';
        box.appendChild(document.createTextNode(busyText));
        statusEl.appendChild(box);
    }
    try {
        const result = await api.post(path);
        if (result && result.imported) {
            if (statusEl) statusEl.textContent = '';
            await onImported(result);
            return;
        }
        const msg = (result && result.message) || 'Finish signing in to Google in the opened browser profile.';
        showAntigravityNotice(msg);
    } catch (err) {
        const msg = (err && (err.message || (err.error && err.error.message))) || 'Antigravity sign-in could not start.';
        showAntigravityNotice(msg);
    }
}

async function startAddAntigravityFlow() {
    if (typeof rememberAuthFlowAccount === 'function') rememberAuthFlowAccount('antigravity', null);
    const opts = arguments[0] || {};
    const qs = opts.newLogin ? '&new_login=true' : '';
    return _runAntigravityRequest(
        '/api/auth/accounts/add?provider=antigravity' + qs,
        opts.newLogin ? 'Opening Google sign-in in a new browser profile...' : 'Checking your signed-in Antigravity account...',
        async (result) => {
            showToast(`Added Antigravity account ${result.email || ''}`.trim(), 'success');
            await refreshAndRender();
        },
    );
}

async function startReauthAntigravityFlow(id, email) {
    if (typeof rememberAuthFlowAccount === 'function') rememberAuthFlowAccount('antigravity', id);
    return _runAntigravityRequest(
        `/api/auth/accounts/${encodeURIComponent(id)}/reauth`,
        `Opening Google sign-in for ${email || 'this account'}...`,
        async () => { await refreshAndRender(); },
    );
}

async function handleAntigravityLoginFinished(msg) {
    const result = (msg && msg.payload) || {};
    if (result.provider !== 'antigravity') return;
    const slot = _agySlot();
    if (result.ok) {
        if (slot) slot.textContent = '';
        showToast(result.message || 'Antigravity sign-in is complete.', 'success');
    } else {
        showAntigravityNotice(result.message || 'Antigravity sign-in did not finish.');
    }
    if (typeof rememberAuthFlowAccount === 'function') rememberAuthFlowAccount('antigravity', null);
    await refreshAndRender();
}

if (typeof module !== 'undefined' && module.exports) {
    module.exports = {
        showAntigravityNotice,
        startAddAntigravityFlow,
        startReauthAntigravityFlow,
        handleAntigravityLoginFinished,
    };
}
