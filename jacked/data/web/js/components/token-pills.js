/**
 * Token pill rendering — status indicators for primary (usage) and CC tokens.
 * Extracted from accounts.js for file-size compliance.
 */

const PILL_SEP = '\u00B7';
const PRIMARY_LABEL = 'Usage Token';
const CC_LABEL = 'CC Token';

/**
 * The label of a token pill. The word " Token" is a span of its own: a narrow
 * card hides it from view (token-pills.css), so the pills stay next to the
 * email. A screen reader still reads the whole label.
 */
function _pillLabel(label) {
    return `<span class="pill-label">${label.replace(/ Token$/, '<span class="pill-label-word"> Token</span>')}</span>`;
}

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
            return `<span class="token-pill"><span class="pill-dot filled green"></span>${_pillLabel(label)}</span>`;
        }
        dotClass = expiresInSecs < TOKEN_EXPIRY_WARN_SECS ? 'filled yellow' : 'filled green';
        // An older server sends no absolute expiry: the text of the answer.
        statusText = Number.isFinite(expiresAtMs) ? timeValueSpan(expiresAtMs, 'remaining') : timeStr;
    }

    const statusHtml = statusText
        ? `<span class="pill-status">${PILL_SEP} ${statusText}</span>`
        : '';
    const chevronHtml = isActionable ? '<span class="pill-chevron">\u203A</span>' : '';

    if (isActionable) {
        const cls = `token-pill actionable ${cssModifier}`;
        return `<button type="button" class="${cls}" data-action="${action}" data-account-id="${accountId}" data-email="${escapeHtml(email)}" aria-label="${ariaLabel}"><span class="pill-dot ${dotClass}"></span>${_pillLabel(label)}${statusHtml}${chevronHtml}</button>`;
    }
    return `<span class="token-pill"><span class="pill-dot ${dotClass}"></span>${_pillLabel(label)}${statusHtml}</span>`;
}

// The signed-out hint for each provider whose CLI owns the login.
const MANAGED_CLI_SIGNED_OUT = {
    codex: 'Signed out of Codex. Sign in again.',
    grok: 'Signed out of Grok. Sign in again.',
    antigravity: 'Signed out of Antigravity. Sign in again.',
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
    let relogin = false;
    if (vs === 'invalid') {
        dot = 'triangle';
        text = 're-login';
        title = MANAGED_CLI_SIGNED_OUT[acct.provider] || ('Signed out of ' + name + '.');
        relogin = true;
    } else if (vs === 'checking') {
        dot = 'pulse';
        text = 'checking…';
        title = 'Checking ' + name + ' sign-in';
    } else {
        dot = 'filled green';
        text = 'signed in';
        title = 'Signed in to ' + name;
    }
    if (relogin) {
        const provider = escapeHtml(acct.provider || '');
        return `<span class="token-pills-container"><button type="button" class="token-pill actionable pill-error" data-action="relogin" data-provider="${provider}" data-account-id="${acct.id}" data-email="${escapeHtml(acct.email || '')}" title="${escapeHtml(title)}" aria-label="${escapeHtml(title)}"><span class="pill-dot ${dot}"></span><span class="pill-label">${text}</span><span class="pill-chevron">\u203A</span></button></span>`;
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
        const label = provider === 'codex' ? 'Codex' : (provider === 'grok' ? 'Grok' : (provider === 'antigravity' ? 'Antigravity' : provider));
        return _renderManagedCliPill(acct, label);
    }
    // The token times from the absolute expiry times (utils.js accountTokenClock).
    const clock = accountTokenClock(acct);
    const primaryPill = _renderSinglePill({
        label: PRIMARY_LABEL,
        isPrimary: true,
        expiresInSecs: clock.expiresInSecs,
        expiresAtMs: clock.expiresAtMs,
        hasToken: true,
        needsAuth: false,
        validationStatus: acct.validation_status,
        isExpired: clock.isExpired,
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
        ccExpiresInSecs = clock.ccExpiresInSecs;
        ccIsExpired = ccExpiresInSecs <= 0;
        ccExpiresAtMs = acct.cc_expires_at * 1000;
    }

    const ccPill = _renderSinglePill({
        label: CC_LABEL,
        isPrimary: false,
        expiresInSecs: ccExpiresInSecs,
        expiresAtMs: ccExpiresAtMs,
        hasToken: acct.has_cc_token,
        needsAuth: clock.ccNeedsAuth,
        validationStatus: null,
        isExpired: ccIsExpired,
        accountId: acct.id,
        email: acct.email || '',
        hasRefreshToken: !!acct.has_cc_refresh_token,
    });

    return `<span class="token-pills-container">${primaryPill}${ccPill}</span>`;
}
