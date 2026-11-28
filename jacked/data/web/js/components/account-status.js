/**
 * jacked web dashboard: the status of an account card
 * The visual status of an account (getAccountStatus), from the token times
 * of the account now (accountTokenClock, utils.js), so the status changes at
 * its threshold on an open page with no event. accounts.js draws the card
 * and the menu with it. Load it right after accounts.js.
 */

/**
 * The token times of an account now (accountTokenClock, utils.js). The
 * server fields apply when utils.js is not loaded.
 */
function _accountClock(acct) {
    if (typeof accountTokenClock === 'function') return accountTokenClock(acct);
    const ccRemaining = acct.cc_expires_at ? acct.cc_expires_at - Math.floor(Date.now() / 1000) : null;
    return {
        isExpired: !!acct.is_expired,
        expiresInSecs: acct.expires_in_seconds === undefined ? null : acct.expires_in_seconds,
        ccNeedsAuth: !!acct.cc_needs_auth,
        ccExpiresInSecs: ccRemaining,
    };
}

/**
 * Determine visual status for an account (worst-of-two: primary + CC).
 * Reads the token times from the absolute expiry times (accountTokenClock),
 * so the status changes at its threshold on an open page with no event.
 * Priority: disabled > expired/invalid > warning > cc-missing > checking > valid > unknown
 */
function getAccountStatus(acct) {
    if (!acct.is_active) return 'disabled';
    const clock = _accountClock(acct);
    // Only flag expired for non-refreshable accounts (API keys); OAuth tokens
    // renew automatically so the card should not show an expired state.
    if (clock.isExpired && !acct.has_refresh_token) return 'expired';
    if (acct.validation_status === 'invalid') return 'invalid';

    // Near-expiry warning (primary < 1h) — only for non-refreshable (API key) accounts.
    // OAuth tokens renew automatically; showing a warning would contradict the pill's "valid".
    if (!acct.has_refresh_token && clock.expiresInSecs != null && clock.expiresInSecs < TOKEN_EXPIRY_WARN_SECS) {
        return 'warning';
    }

    // CC worst-of-two (only if CC fields present — backward compat)
    if (acct.has_cc_token !== undefined) {
        if (!acct.has_cc_token) return 'cc-missing';
        if (clock.ccNeedsAuth) return 'warning';
        // CC expiry check — only flag for non-refreshable CC tokens
        if (acct.cc_expires_at && !acct.has_cc_refresh_token) {
            const ccRemaining = clock.ccExpiresInSecs;
            if (ccRemaining <= 0) return 'expired';
            if (ccRemaining < TOKEN_EXPIRY_WARN_SECS) return 'warning';
        }
    }

    if (acct.validation_status === 'checking') return 'checking';
    if (acct.validation_status === 'valid') return 'valid';
    return 'unknown';
}
