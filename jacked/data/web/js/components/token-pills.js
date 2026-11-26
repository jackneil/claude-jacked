/**
 * Token pill rendering — status indicators for primary (usage) and CC tokens.
 * Extracted from accounts.js for file-size compliance.
 */

const PILL_SEP = '\u00B7';
const PRIMARY_LABEL = 'Usage Token';
const CC_LABEL = 'CC Token';

/**
 * Render a single token pill (primary or CC).
 * Status pills are <span>, actionable pills are <button> with dashed border + chevron.
 */
function _renderSinglePill(cfg) {
    const { label, isPrimary, expiresInSecs, expiresAtMs, hasToken, needsAuth,
            validationStatus, isExpired, accountId, email, hasRefreshToken } = cfg;

    let dotClass, statusText, isActionable = false, cssModifier = '', action = '', ariaLabel = '';

    if (!isPrimary && hasToken === false) {
        dotClass = 'ring';
        statusText = 'add';
        isActionable = true;
        cssModifier = 'pill-missing';
        action = 'auth-cc';
        ariaLabel = `Add CC token for ${escapeHtml(email)}`;
    } else if (!isPrimary && needsAuth) {
        dotClass = 'filled orange';
        statusText = 're-auth';
        isActionable = true;
        cssModifier = 'pill-warn';
        action = 'auth-cc';
        ariaLabel = `Re-auth CC token for ${escapeHtml(email)}`;
    } else if (isPrimary && validationStatus === 'checking') {
        dotClass = 'pulse';
        statusText = 'refreshing\u2026';
    } else if (isPrimary && validationStatus === 'invalid') {
        // Token confirmed invalid (heal loop has tried and failed) — user must re-auth.
        // Note: fetch_usage success clears this state quickly via clear_account_errors().
        dotClass = 'triangle';
        statusText = 're-auth';
        isActionable = true;
        cssModifier = 'pill-error';
        action = 'reauth-primary';
        ariaLabel = `Re-auth ${label} for ${escapeHtml(email)}`;
    } else if (hasRefreshToken) {
        // OAuth account — background loop handles refresh automatically.
        // Show "valid" even if locally expired; the loop will renew before it matters.
        dotClass = 'filled green';
        statusText = 'valid';
    } else if (isExpired || (expiresInSecs != null && expiresInSecs <= 0)) {
        // Non-refreshable (API key) expired — user must re-auth
        dotClass = 'triangle';
        statusText = 're-auth';
        isActionable = true;
        cssModifier = 'pill-error';
        action = isPrimary ? 'reauth-primary' : 'auth-cc';
        ariaLabel = `Re-auth ${label} for ${escapeHtml(email)}`;
    } else {
        // Non-refreshable (e.g. API key) — show time remaining. The text is
        // a time value (utils.js): the markup holds the expiry time, and
        // formatTimeElements() fills "2h 5m". The color changes at the
        // warning threshold, which the token clock notes as a time boundary.
        const timeStr = formatTimeRemaining(expiresInSecs);
        if (!timeStr) {
            return `<span class="token-pill"><span class="pill-dot filled green"></span><span class="pill-label">${label}</span></span>`;
        }
        dotClass = expiresInSecs < TOKEN_EXPIRY_WARN_SECS ? 'filled yellow' : 'filled green';
        statusText = (Number.isFinite(expiresAtMs) && typeof timeValueSpan === 'function')
            ? timeValueSpan(expiresAtMs, 'remaining')
            : timeStr;
    }

    const statusHtml = statusText
        ? `<span class="pill-status">${PILL_SEP} ${statusText}</span>`
        : '';
    const chevronHtml = isActionable ? '<span class="pill-chevron">\u203A</span>' : '';

    if (isActionable) {
        const cls = `token-pill actionable ${cssModifier}`;
        return `<button type="button" class="${cls}" data-action="${action}" data-account-id="${accountId}" data-email="${escapeHtml(email)}" aria-label="${ariaLabel}"><span class="pill-dot ${dotClass}"></span><span class="pill-label">${label}</span>${statusHtml}${chevronHtml}</button>`;
    }
    return `<span class="token-pill"><span class="pill-dot ${dotClass}"></span><span class="pill-label">${label}</span>${statusHtml}</span>`;
}

// The signed-out hint for each provider whose CLI owns the login.
const MANAGED_CLI_SIGNED_OUT = {
    codex: 'Signed out of Codex. Run `codex login`, then select Add Account > Codex.',
    grok: 'Signed out of Grok. Open the account menu and select Re-auth.',
};

/**
 * Codex and Grok accounts have no Anthropic "Usage Token" and no Claude Code
 * "CC Token". Those pills are meaningless here. Show a single
 * signed-in/re-login status instead (for Codex, validity = logged in to Codex
 * + the app-server usage works).
 */

function _renderManagedCliPill(acct, name) {
    const vs = acct.validation_status;
    let dot, text, title;
    if (vs === 'invalid') {
        dot = 'triangle';
        text = 're-login';
        title = MANAGED_CLI_SIGNED_OUT[acct.provider] || ('Signed out of ' + name + '.');
    } else if (vs === 'checking') {
        dot = 'pulse';
        text = 'checking…';
        title = 'Checking ' + name + ' sign-in';
    } else {
        dot = 'filled green';
        text = 'signed in';
        title = 'Signed in to ' + name;
    }
    return `<span class="token-pills-container"><span class="token-pill" title="${escapeHtml(title)}"><span class="pill-dot ${dot}"></span><span class="pill-label">${text}</span></span></span>`;
}

/**
 * Render the token pills for an account card. A Codex or Grok account gets a
 * single signed-in pill; Claude accounts get the Usage Token (+ CC Token) pills.
 */
function renderTokenPills(acct) {
    const provider = acct.provider || 'claude';
    if (provider !== 'claude') {
        return _renderManagedCliPill(acct, provider === 'codex' ? 'Codex' : (provider === 'grok' ? 'Grok' : provider));
    }
    // The token times from the absolute expiry times (utils.js), else the
    // server-computed fields of the answer.
    const clock = typeof accountTokenClock === 'function' ? accountTokenClock(acct) : null;
    const primaryPill = _renderSinglePill({
        label: PRIMARY_LABEL,
        isPrimary: true,
        expiresInSecs: clock ? clock.expiresInSecs : acct.expires_in_seconds,
        expiresAtMs: clock ? clock.expiresAtMs : null,
        hasToken: true,
        needsAuth: false,
        validationStatus: acct.validation_status,
        isExpired: clock ? clock.isExpired : acct.is_expired,
        accountId: acct.id,
        email: acct.email || '',
        hasRefreshToken: !!acct.has_refresh_token,
    });

    if (acct.has_cc_token === undefined) {
        return `<span class="token-pills-container">${primaryPill}</span>`;
    }

    let ccExpiresInSecs = null;
    let ccIsExpired = false;
    let ccExpiresAtMs = null;
    if (acct.has_cc_token && acct.cc_expires_at) {
        ccExpiresInSecs = clock ? clock.ccExpiresInSecs : acct.cc_expires_at - Math.floor(Date.now() / 1000);
        ccIsExpired = ccExpiresInSecs <= 0;
        ccExpiresAtMs = acct.cc_expires_at * 1000;
    }

    const ccPill = _renderSinglePill({
        label: CC_LABEL,
        isPrimary: false,
        expiresInSecs: ccExpiresInSecs,
        expiresAtMs: ccExpiresAtMs,
        hasToken: acct.has_cc_token,
        needsAuth: clock ? clock.ccNeedsAuth : acct.cc_needs_auth,
        validationStatus: null,
        isExpired: ccIsExpired,
        accountId: acct.id,
        email: acct.email || '',
        hasRefreshToken: !!acct.has_cc_refresh_token,
    });

    return `<span class="token-pills-container">${primaryPill}${ccPill}</span>`;
}
