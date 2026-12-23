/**
 * jacked web dashboard — shared utility functions
 * HTML escaping, date parsing, time formatting.
 */

// ---------------------------------------------------------------------------
// HTML escaping
// ---------------------------------------------------------------------------
function escapeHtml(str) {
    if (!str) return '';
    const div = document.createElement('div');
    div.textContent = str;
    return div.innerHTML.replace(/"/g, '&quot;');
}

function parseUTCDate(isoStr) {
    if (!isoStr) return null;
    if (/[Zz]$/.test(isoStr) || /[+-]\d{2}:\d{2}$/.test(isoStr)) return new Date(isoStr);
    return new Date(isoStr + 'Z');
}

// ---------------------------------------------------------------------------
// Date formatting
// ---------------------------------------------------------------------------
function formatResetTime(isoStr) {
    if (!isoStr) return '';
    try {
        const d = new Date(isoStr);
        const now = new Date(Date.now());

        // Past reset — no active usage window
        if (d <= now) return 'no active window';

        // Same day? Show time only
        if (d.toDateString() === now.toDateString()) {
            return 'resets ' + d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
        }

        // Different day — show short date + time
        return 'resets ' + d.toLocaleDateString([], { month: 'short', day: 'numeric' }) + ' ' + d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
    } catch {
        return '';
    }
}

function timeAgo(isoStr) {
    if (!isoStr) return 'never';
    try {
        const d = new Date(isoStr);
        const seconds = Math.floor((Date.now() - d.getTime()) / 1000);
        if (seconds < 60) return 'just now';
        if (seconds < 3600) return Math.floor(seconds / 60) + 'm ago';
        if (seconds < 86400) return Math.floor(seconds / 3600) + 'h ago';
        return Math.floor(seconds / 86400) + 'd ago';
    } catch {
        return 'unknown';
    }
}

// ---------------------------------------------------------------------------
// Unix timestamp wrappers
// ---------------------------------------------------------------------------
function formatUnixResetTime(unixSeconds) {
    if (!unixSeconds) return '';
    return formatResetTime(new Date(unixSeconds * 1000).toISOString());
}

// ---------------------------------------------------------------------------
// Token expiry time remaining (used by token pills)
// ---------------------------------------------------------------------------
const SECS_PER_DAY = 86400;
const SECS_PER_WEEK = 604800;
const TOKEN_EXPIRY_WARN_SECS = 3600;

function formatTimeRemaining(seconds) {
    if (seconds == null || isNaN(seconds) || seconds <= 0) return null;
    if (seconds < 60) return '< 1m';
    if (seconds < 3600) return `${Math.floor(seconds / 60)}m`;
    if (seconds < SECS_PER_DAY) {
        const h = Math.floor(seconds / 3600);
        const m = Math.floor((seconds % 3600) / 60);
        return m > 0 ? `${h}h ${m}m` : `${h}h`;
    }
    if (seconds < SECS_PER_WEEK) return `${Math.floor(seconds / SECS_PER_DAY)}d`;
    return '2w+';
}

// ---------------------------------------------------------------------------
// Time values in rendered markup
//
// A text that changes with the clock ("5m ago", a countdown, a time left)
// renders as an empty element with an absolute time in data-ts (epoch
// milliseconds) and a format kind in data-fmt. formatTimeElements() fills the
// text. So the markup of a view changes only when its data changes, and the
// accounts view can skip a rebuild with the same markup (accounts-gate.js).
//
// A branch or a class that changes with the clock stays in the markup. The
// render notes the time of each such change with noteTimeBoundary(), and the
// accounts view renders again at the earliest one.
// ---------------------------------------------------------------------------
const _timeBoundaries = { at: Infinity, fadeAt: Infinity };

/**
 * Note a future time (epoch ms) at which the rendered markup changes. A
 * fade time (fade = true) is the time at which a shown session passes the
 * staleness setting: the page then reads the session states again.
 * A time that is not in the future is ignored, except for a fade time.
 */
function noteTimeBoundary(ms, fade) {
    const t = Number(ms);
    if (!Number.isFinite(t)) return;
    if (fade) {
        if (t < _timeBoundaries.fadeAt) _timeBoundaries.fadeAt = t;
        return;
    }
    if (t <= Date.now()) return;
    if (t < _timeBoundaries.at) _timeBoundaries.at = t;
}

/** Forget the noted times. Call this before a full render. */
function resetTimeBoundaries() {
    _timeBoundaries.at = Infinity;
    _timeBoundaries.fadeAt = Infinity;
}

/** The earliest noted times: {at, fadeAt} (Infinity when none). */
function takeTimeBoundaries() {
    return { at: _timeBoundaries.at, fadeAt: _timeBoundaries.fadeAt };
}

/** Epoch ms of an ISO time (no zone reads as UTC), or NaN. */
function isoToMs(isoStr) {
    if (!isoStr) return NaN;
    const d = parseUTCDate(String(isoStr));
    return d ? d.getTime() : NaN;
}

/**
 * The markup of one time value: an empty span that formatTimeElements()
 * fills. attrs holds more data-* attributes (prefix, empty, interval, tier).
 * @param {number} ms - Epoch milliseconds.
 * @param {string} fmt - The format kind (see timeValueText).
 * @param {object} [attrs] - Name (without "data-") to value.
 * @param {string} [cls] - The class attribute.
 */
function timeValueSpan(ms, fmt, attrs, cls) {
    let extra = '';
    for (const [k, v] of Object.entries(attrs || {})) {
        if (v === null || v === undefined || v === '') continue;
        extra += ` data-${k}="${escapeHtml(String(v))}"`;
    }
    const clsAttr = cls ? ` class="${cls}"` : '';
    const ts = Number.isFinite(Number(ms)) ? String(Math.round(Number(ms))) : '';
    return `<span${clsAttr} data-ts="${ts}" data-fmt="${fmt}"${extra}></span>`;
}

/** The text kinds that formatTimeElements() fills. */
const TIME_VALUE_KINDS = ['ago', 'updated', 'remaining', 'countdown', 'pause-left'];

/**
 * The text of one time value at nowMs.
 *   ago       "just now", "5m ago", "3h ago", "2d ago"; '' for a future time
 *   updated   the same, but a future time reads "just now"
 *   remaining the time left until ts ("2h 5m"); '' when ts is past
 *   countdown seconds to the next active poll: ts is the last poll,
 *             data.interval the poll interval (s), data.tier the poll tier
 *   pause-left the auto-swap pause time left, in whole minutes up
 *             ("1h 5m", "12m"); '' when ts is past
 * data.prefix goes before a text that is not empty; data.empty replaces an
 * empty text.
 */
function timeValueText(fmt, tsMs, nowMs, data) {
    const d = data || {};
    const ts = Number(tsMs);
    const has = tsMs !== '' && tsMs !== null && Number.isFinite(ts);
    let text = '';
    if (fmt === 'ago' || fmt === 'updated') {
        if (has) {
            const diff = nowMs - ts;
            if (diff < 0) {
                text = fmt === 'updated' ? 'just now' : '';
            } else {
                const mins = Math.floor(diff / 60000);
                if (mins < 1) text = 'just now';
                else if (mins < 60) text = `${mins}m ago`;
                else if (mins < 1440) text = `${Math.floor(mins / 60)}h ago`;
                else text = `${Math.floor(mins / 1440)}d ago`;
            }
        }
    } else if (fmt === 'remaining') {
        if (has) text = formatTimeRemaining(Math.floor((ts - nowMs) / 1000)) || '';
    } else if (fmt === 'pause-left') {
        if (has && ts > nowMs) {
            const remainMin = Math.ceil((ts - nowMs) / 60000);
            text = remainMin >= 60 ? `${Math.floor(remainMin / 60)}h ${remainMin % 60}m` : `${remainMin}m`;
        }
    } else if (fmt === 'countdown') {
        if (!has || ts <= 0) {
            text = 'starting…';
        } else {
            const published = Number(d.interval);
            const interval = Number.isFinite(published) && published > 0 ? published : 300;
            const age = Math.floor(nowMs / 1000) - Math.floor(ts / 1000);
            const rem = Math.max(0, interval - age);
            const tier = d.tier ? ' (' + d.tier + ')' : '';
            if (rem > 0) text = rem + 's' + tier;
            else if (age > 2 * interval) text = 'delayed';
            else text = 'checking…';
        }
    }
    if (text && d.prefix) text = d.prefix + text;
    if (!text && d.empty) text = d.empty;
    return text;
}

/**
 * Fill each time value under root for the time nowMs (default: now). It
 * writes only the textContent of [data-ts] elements, and only when the text
 * changes. The elapsed marker of a usage bar (data-fmt="elapsed") gets its
 * left offset (style.left) instead: no element is made or removed.
 */
function formatTimeElements(root, nowMs) {
    if (!root || typeof root.querySelectorAll !== 'function') return;
    const now = (nowMs === undefined || nowMs === null) ? Date.now() : nowMs;
    const els = root.querySelectorAll('[data-ts]');
    for (let i = 0; i < els.length; i++) {
        const el = els[i];
        const data = el.dataset || {};
        if (data.fmt === 'elapsed') {
            // The same math as the render (usage-windows.js computeElapsedFraction and
            // elapsedMarkerLeft). After the reset passes there is no marker:
            // the formatter hides it until the boundary render removes it.
            if (typeof computeElapsedFraction !== 'function' || typeof elapsedMarkerLeft !== 'function' || !el.style) continue;
            const left = elapsedMarkerLeft(computeElapsedFraction(Number(data.ts), Number(data.window), now));
            if (left === null) {
                if (el.style.display !== 'none') el.style.display = 'none';
                continue;
            }
            if (el.style.display === 'none') el.style.display = '';
            if (el.style.left !== left) el.style.left = left;
            continue;
        }
        // An element of another kind (or of none) is not ours: leave it.
        if (!TIME_VALUE_KINDS.includes(data.fmt)) continue;
        const text = timeValueText(data.fmt, data.ts === '' ? NaN : Number(data.ts), now, data);
        if (el.textContent !== text) el.textContent = text;
    }
}

// ---------------------------------------------------------------------------
// Token expiry from absolute times
// ---------------------------------------------------------------------------
/**
 * The token times of an account at nowMs, from the absolute times that the
 * accounts API returns (expires_at, cc_expires_at: epoch seconds). The
 * server-computed is_expired, expires_in_seconds and cc_needs_auth are true
 * only for the moment of the answer: an open page reads them again only on
 * an accounts event. Without expires_at (an older server) the server fields
 * apply. Notes each future threshold (warning, expiry) as a time boundary.
 * @returns {{isExpired: boolean, expiresInSecs: (number|null), ccNeedsAuth: boolean, ccExpiresInSecs: (number|null), ccExpiresAtMs: (number|null), expiresAtMs: (number|null)}}
 */
function accountTokenClock(acct, nowMs) {
    const a = acct || {};
    const now = (nowMs === undefined || nowMs === null) ? Date.now() : nowMs;
    const warnMs = TOKEN_EXPIRY_WARN_SECS * 1000;
    const exp = Number(a.expires_at);
    let isExpired = !!a.is_expired;
    let expiresInSecs = a.expires_in_seconds === undefined ? null : a.expires_in_seconds;
    let expiresAtMs = null;
    if (Number.isFinite(exp) && exp > 0) {
        expiresAtMs = exp * 1000;
        isExpired = now >= expiresAtMs;
        expiresInSecs = Math.max(0, Math.floor((expiresAtMs - now) / 1000));
        if (!a.has_refresh_token) {
            noteTimeBoundary(expiresAtMs - warnMs);
            noteTimeBoundary(expiresAtMs);
        }
    }
    const ccExp = Number(a.cc_expires_at);
    let ccExpiresAtMs = null;
    let ccExpiresInSecs = null;
    // The server rule (routes/auth.py): a CC access token with no CC refresh
    // token and no primary refresh token needs auth from cc_expires_at on.
    let ccNeedsAuth = !!a.cc_needs_auth;
    if (Number.isFinite(ccExp) && ccExp > 0) {
        ccExpiresAtMs = ccExp * 1000;
        ccExpiresInSecs = Math.floor((ccExpiresAtMs - now) / 1000);
        if (!a.has_cc_refresh_token) {
            noteTimeBoundary(ccExpiresAtMs - warnMs);
            noteTimeBoundary(ccExpiresAtMs);
            if (a.has_cc_token && !a.has_refresh_token && now >= ccExpiresAtMs) ccNeedsAuth = true;
        }
    }
    return { isExpired, expiresInSecs, expiresAtMs, ccNeedsAuth, ccExpiresInSecs, ccExpiresAtMs };
}

// ---------------------------------------------------------------------------
// UUID generation
//
// crypto.randomUUID() only exists in a secure context (https, or http on
// localhost/127.0.0.1). With remote access on, the dashboard is served over
// plain http on a hostname or tailnet IP, where the property is undefined and
// calling it throws a TypeError. crypto.getRandomValues() is available in
// every context, so build the v4 UUID from raw bytes when randomUUID is gone.
// ---------------------------------------------------------------------------
function generateUuid() {
    if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
        return crypto.randomUUID();
    }
    if (typeof crypto === 'undefined' || typeof crypto.getRandomValues !== 'function') {
        throw new Error('This browser cannot generate a request id.');
    }
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = (bytes[6] & 0x0f) | 0x40;  // version 4
    bytes[8] = (bytes[8] & 0x3f) | 0x80;  // RFC 4122 variant
    const hex = [];
    for (let i = 0; i < bytes.length; i++) {
        hex.push(bytes[i].toString(16).padStart(2, '0'));
    }
    const s = hex.join('');
    return `${s.slice(0, 8)}-${s.slice(8, 12)}-${s.slice(12, 16)}-${s.slice(16, 20)}-${s.slice(20)}`;
}

// Shown when the engine refuses a switch with code CC_REAUTH_REQUIRED: jacked's
// row holds no working Claude Code refresh token for the account while a live
// session still does, and the engine does not publish a null token over it.
// One retry can help: the authority can carry the account's rotation under
// another stamp until the guard pass adopts it (about 10 s). A second refusal
// needs a new Claude Code authorization, from the account menu row that
// account-menu.js renders for every Claude account. The dashboard
// (account-actions.js) and /panel (panel-controls.js) both show it.
const CC_REAUTH_REQUIRED_NOTICE = 'Try the switch again in a moment. If jacked refuses it again, authorize the Claude Code token for this account again from the account menu (Authorize Claude Code Token). A running session holds a working token, and jacked does not replace it.';

// Mint the three idempotency ids for one credential switch: the dashboard's
// Use (account-actions.js) and /panel's (panel-controls.js) send the same
// ones. The page-session id outlives the switch, so it is persisted; the
// other two are per-attempt.
function mintSwitchIds() {
    const actionId = generateUuid();
    const operationId = generateUuid();
    let pageSessionId = sessionStorage.getItem('jacked-page-session-id');
    if (!pageSessionId) {
        pageSessionId = generateUuid();
        sessionStorage.setItem('jacked-page-session-id', pageSessionId);
    }
    return { actionId, operationId, pageSessionId };
}
