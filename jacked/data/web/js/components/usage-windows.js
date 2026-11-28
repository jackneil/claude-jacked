/**
 * jacked web dashboard: the usage windows
 * The length of each usage window and the elapsed ("now") marker of a bar.
 * usage.js (renderUsageBar), the account cards, the menu-bar panel and the
 * time-value formatter (utils.js) use these functions. Load it right after
 * usage.js.
 */

// ---------------------------------------------------------------------------
// Window lengths and the elapsed ("now") marker
// ---------------------------------------------------------------------------

/**
 * The account fields of each usage window, keyed like the server's
 * acct.windows object. seconds is the length a payload from an older server
 * implies (it sends no windows object): 5 hours and 7 days.
 */
const USAGE_WINDOW_FIELDS = {
    five_hour: { value: 'cached_usage_5h', reset: 'cached_5h_resets_at', seconds: 5 * 3600, short: '5h', long: '5-hour' },
    seven_day: { value: 'cached_usage_7d', reset: 'cached_7d_resets_at', seconds: 7 * 86400, short: '7d', long: '7-day' },
};

/** The fields of a window key, or null for a key that is not a window. */
function _usageWindowFields(windowKey) {
    return Object.prototype.hasOwnProperty.call(USAGE_WINDOW_FIELDS, windowKey)
        ? USAGE_WINDOW_FIELDS[windowKey]
        : null;
}

/** The server's facts about one window of an account (acct.windows[key]):
 *  {state, temporary, seconds, note}, or null when the payload has none. */
function _usageWindowInfo(acct, windowKey) {
    const win = acct && acct.windows && acct.windows[windowKey];
    return win && typeof win === 'object' ? win : null;
}

/**
 * Fraction of a usage window that has elapsed, for the white "now" marker.
 * @param {string} resetsAt - ISO timestamp when the window resets.
 * @param {number} windowSeconds - Length of the window in seconds.
 * @param {number} [nowMs] - Current time in ms (tests).
 * @returns {number|null} 0-1 fraction elapsed; null when there is no reset,
 *   the reset is already past (a lapsed window has no "now" marker to draw),
 *   or the window length is missing or not positive.
 */
function computeElapsedFraction(resetsAt, windowSeconds, nowMs) {
    if (!resetsAt) return null;
    const seconds = Number(windowSeconds);
    if (!Number.isFinite(seconds) || seconds <= 0) return null;
    const resetMs = new Date(resetsAt).getTime();
    if (!Number.isFinite(resetMs)) return null;
    const windowMs = seconds * 1000;
    const now = (nowMs === undefined || nowMs === null) ? Date.now() : nowMs;
    const elapsed = (now - (resetMs - windowMs)) / windowMs;
    if (!Number.isFinite(elapsed) || elapsed >= 1) return null;
    return Math.max(0, elapsed);
}

/**
 * The left offset of the elapsed ("now") marker for an elapsed fraction:
 * "42.0%", or null when there is no marker (no fraction, or one outside
 * 0..1). renderUsageBar and the time-value formatter (utils.js
 * formatTimeElements) both use it, so the marker a render draws and the one
 * the formatter moves cannot differ.
 * @param {number|null} fraction - From computeElapsedFraction.
 * @returns {string|null}
 */
function elapsedMarkerLeft(fraction) {
    if (fraction === null || fraction === undefined || !(fraction >= 0 && fraction <= 1)) return null;
    return (fraction * 100).toFixed(1) + '%';
}

/**
 * Elapsed fraction of an account's 5h or 7d window: its cached reset and the
 * window length the server sent (acct.windows[windowKey].seconds). A payload
 * without a usable length (an older server) uses 5 hours or 7 days.
 * @param {object} acct - Account payload.
 * @param {'five_hour'|'seven_day'} windowKey - The window.
 * @returns {number|null} 0-1 fraction elapsed, or null (no marker).
 */
function windowElapsed(acct, windowKey) {
    const fields = _usageWindowFields(windowKey);
    if (!acct || !fields) return null;
    return computeElapsedFraction(acct[fields.reset], _usageWindowSeconds(acct, windowKey));
}

/** The length (seconds) of an account window: the server's, else 5h or 7d. */
function _usageWindowSeconds(acct, windowKey) {
    const fields = _usageWindowFields(windowKey);
    if (!fields) return null;
    const win = _usageWindowInfo(acct, windowKey);
    const sent = win ? Number(win.seconds) : NaN;
    return Number.isFinite(sent) && sent > 0 ? sent : fields.seconds;
}
