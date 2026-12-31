/**
 * jacked web dashboard: the Add Account > Codex and Codex Re-auth flows.
 *
 * Loaded by index.html right after oauth-flows.js. Reads names from other
 * scripts only at call time: buildOAuthBanner, OAUTH_ACCENT_BLUE and
 * isRemoteDashboard (oauth-flows.js), and api, showToast and
 * refreshAndRender (app.js). account-actions.js calls startAddCodexFlow and
 * startCodexReauthFlow.
 *
 * All server strings (error messages, device verification URLs, and user
 * codes) are rendered node by node via createElement + textContent and never
 * reach innerHTML.
 */

const CODEX_ADD_REFUSED_CLASS = 'bg-amber-900/30 border border-amber-700 rounded-lg px-4 py-3 text-sm text-amber-200 space-y-1';
const CODEX_ADD_CODE_CLASS = 'font-mono text-amber-100';
const CODEX_ADD_RETRY = [' Click Add Account. In the dialog, click Codex.'];
const CODEX_DEVICE_CODE_PILL_CLASS = 'inline-flex items-center px-2.5 py-1 rounded bg-slate-900 border border-blue-600/60 font-mono text-sm font-semibold text-white tracking-wider tabular-nums select-all';
const CODEX_COPY_BTN_CLASS = 'px-2.5 py-1 rounded bg-blue-600 hover:bg-blue-500 text-white text-xs font-medium transition active:scale-[0.96]';

function codexFixLocation(remote) {
    return remote
        ? 'Do these steps on the computer that runs jacked, not on this computer.'
        : 'Do these steps on this computer.';
}

function codexAddRefusalLines(error, remote) {
    const code = error && error.code;
    const where = codexFixLocation(remote);
    if (code === 'CODEX_STORE_UNSWITCHABLE') {
        return [
            [error.message],
            [where + ' Set ', { code: 'cli_auth_credentials_store = "file"' }, ' in ',
             { code: '~/.codex/config.toml' }, '. Run ', { code: 'codex login' },
             ' in a terminal.'].concat(CODEX_ADD_RETRY),
        ];
    }
    if (code === 'CODEX_LOGIN_REQUIRED') {
        return [
            ['jacked cannot find a Codex sign-in that it can use.'],
            [where + ' Run ', { code: 'codex login' }, ' in a terminal.'].concat(CODEX_ADD_RETRY),
        ];
    }
    return [[(error && error.message) || 'jacked could not add the Codex account.']];
}

function codexCopyText(parts) {
    return parts.map((part) => (typeof part === 'string' ? part : part.code)).join('');
}

function codexCopyLine(parts) {
    const line = document.createElement('div');
    parts.forEach((part) => {
        if (typeof part === 'string') {
            line.appendChild(document.createTextNode(part));
            return;
        }
        const code = document.createElement('code');
        code.className = CODEX_ADD_CODE_CLASS;
        code.textContent = part.code;
        line.appendChild(code);
    });
    return line;
}

function _codexSlot() {
    return (typeof providerAuthSlot === 'function' && providerAuthSlot('codex'))
        || document.getElementById('oauth-flow-status');
}

function showCodexAddRefusal(error) {
    const lines = codexAddRefusalLines(error, isRemoteDashboard());
    const known = error && (error.code === 'CODEX_STORE_UNSWITCHABLE' || error.code === 'CODEX_LOGIN_REQUIRED');
    const slot = _codexSlot();
    if (!slot) {
        showToast(lines.map(codexCopyText).join(' '), known ? 'warning' : 'error', 10000);
        return;
    }
    slot.textContent = '';
    const banner = document.createElement('div');
    banner.className = CODEX_ADD_REFUSED_CLASS;
    lines.forEach((parts) => banner.appendChild(codexCopyLine(parts)));
    slot.appendChild(banner);
}

function _isSafeHttpsUrl(url) {
    return typeof url === 'string' && /^https:\/\/[^\s<>]+$/i.test(url);
}

function _renderCodexDeviceCodeRow(parent, url, userCode, linkText) {
    if (!parent || !userCode) return;
    let existing = parent.querySelector ? parent.querySelector('[data-codex-device-box]') : null;
    if (!existing && Array.isArray(parent.children)) {
        existing = parent.children.find((c) => c._attrs && c._attrs['data-codex-device-box']);
    }
    if (existing && typeof existing.remove === 'function') existing.remove();

    const row = document.createElement('div');
    row.className = 'mt-2 flex flex-wrap items-center gap-2';
    row.setAttribute('data-codex-device-box', 'true');

    const label = document.createElement('span');
    label.className = 'text-xs text-blue-200';
    label.textContent = 'One-time code:';
    row.appendChild(label);

    const pill = document.createElement('code');
    pill.className = CODEX_DEVICE_CODE_PILL_CLASS;
    pill.textContent = userCode;
    row.appendChild(pill);

    const copyBtn = document.createElement('button');
    copyBtn.type = 'button';
    copyBtn.className = CODEX_COPY_BTN_CLASS;
    copyBtn.textContent = 'Copy code';
    copyBtn.addEventListener('click', async () => {
        try {
            if (navigator && navigator.clipboard && navigator.clipboard.writeText) {
                await navigator.clipboard.writeText(userCode);
            }
            copyBtn.textContent = 'Copied';
            setTimeout(() => { copyBtn.textContent = 'Copy code'; }, 2000);
        } catch (err) {
            copyBtn.textContent = 'Select code';
        }
    });
    row.appendChild(copyBtn);

    if (_isSafeHttpsUrl(url)) {
        const link = document.createElement('a');
        link.href = url;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        link.className = OAUTH_ACCENT_BLUE.link;
        link.textContent = linkText || 'Open Codex sign-in';
        row.appendChild(link);
    }
    parent.appendChild(row);
}

function showCodexDeviceBanner(result) {
    const slot = _codexSlot();
    const msg = (result && result.message) || 'Finish signing in to Codex in the opened browser profile.';
    if (!slot) {
        showToast(msg, 'info', 10000);
        return;
    }
    const textCol = buildOAuthBanner(slot, OAUTH_ACCENT_BLUE, msg);
    if (result && result.user_code) {
        _renderCodexDeviceCodeRow(textCol, result.verification_url || '', result.user_code);
    } else if (_isSafeHttpsUrl(result && result.verification_url)) {
        const link = document.createElement('a');
        link.href = result.verification_url;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        link.className = OAUTH_ACCENT_BLUE.link;
        link.textContent = 'Open Codex sign-in';
        textCol.appendChild(link);
    }
}

async function _runCodexRequest(path, busyText, onImported) {
    window.jackedState._accountActionInFlight = true;
    const statusEl = _codexSlot();
    if (statusEl) buildOAuthBanner(statusEl, OAUTH_ACCENT_BLUE, busyText);
    try {
        const result = await api.post(path);
        if (result && result.profile_login) {
            showCodexDeviceBanner(result);
            return;
        }
        const slot = _codexSlot();
        if (slot) slot.textContent = '';
        await onImported(result || {});
    } catch (e) {
        showCodexAddRefusal(e);
    } finally {
        window.jackedState._accountActionInFlight = false;
    }
}

async function startAddCodexFlow() {
    if (typeof rememberAuthFlowAccount === 'function') rememberAuthFlowAccount('codex', null);
    const opts = arguments[0] || {};
    const qs = opts.newLogin ? '&new_login=true' : '';
    return _runCodexRequest(
        '/api/auth/accounts/add?provider=codex' + qs,
        opts.newLogin ? 'Opening Codex sign-in in a new browser profile…' : 'Checking your signed-in Codex account…',
        async (result) => {
            showToast(`Added Codex account ${result.email || ''}`.trim(), 'success');
            await refreshAndRender();
        },
    );
}

async function startCodexReauthFlow(id, email) {
    if (typeof rememberAuthFlowAccount === 'function') rememberAuthFlowAccount('codex', id);
    return _runCodexRequest(
        `/api/auth/accounts/${encodeURIComponent(id)}/reauth`,
        `Opening Codex sign-in for ${email || 'this account'}…`,
        async () => { await refreshAndRender(); },
    );
}

function handleCodexLoginCode(msg) {
    const payload = (msg && msg.payload) || {};
    if (payload.provider !== 'codex' || !payload.user_code) return;
    if (typeof rememberAuthFlowAccount === 'function' && Object.prototype.hasOwnProperty.call(payload, 'account_id')) {
        rememberAuthFlowAccount('codex', payload.account_id);
    }
    showCodexDeviceBanner({
        profile_login: true,
        provider: 'codex',
        message: 'Enter this one-time code in the opened Codex browser profile:',
        verification_url: payload.verification_url || '',
        user_code: payload.user_code,
    });
}

async function handleCodexLoginFinished(msg) {
    const result = (msg && msg.payload) || {};
    if (result.provider !== 'codex') return;
    const slot = _codexSlot();
    if (result.ok) {
        if (slot) slot.textContent = '';
        const say = (shown) => showToast(shown.message || 'The Codex sign-in is done.', shown.codex_daemon_stale ? 'warning' : 'success', shown.codex_daemon_stale ? 20000 : undefined);
        // A sign-in that became the live login: Codex's background service still holds the old one.
        // Not awaited: this handler runs in the WebSocket queue, and an open question must not hold the page's live events.
        if (typeof offerCodexDaemonRestart === 'function' && result.codex_daemon === 'needs_restart') offerCodexDaemonRestart(result, result.account_id).then(say);
        else say(result);
    } else {
        showCodexAddRefusal({ message: result.message || 'The Codex sign-in did not finish.' });
    }
    if (typeof rememberAuthFlowAccount === 'function') rememberAuthFlowAccount('codex', null);
    await refreshAndRender();
}
