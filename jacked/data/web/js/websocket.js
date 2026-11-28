/**
 * jacked web dashboard — WebSocket event bus client
 *
 * General-purpose WebSocket client with exponential backoff reconnect
 * and typed event dispatch.  Any component can register handlers for
 * specific event types (e.g. "credentials_changed") or "*" for all.
 */

// ---------------------------------------------------------------------------
// Usage-checking watchdog
// ---------------------------------------------------------------------------
// Problem: a card that receives `usage_refresh_progress status=checking` but
// never receives the matching `done`/`failed` (WS drop, server-side prune from
// slow-client timeout, tab backgrounded) stays stuck on "Checking usage…"
// forever. Hard reload alone clears it, but if a bulk is actively re-stamping
// the card mid-reload the state can re-appear.
//
// Fix: arm a per-account setTimeout when we show the checking overlay. If no
// terminal event arrives within CHECKING_TIMEOUT_MS, force the card back to
// idle — the user can click refresh again. Both the WS bulk handler and the
// single-account refresh path use this.
const _CHECKING_TIMEOUT_MS = 120_000;
const _checkingWatchdogs = new Map();  // accountId -> setTimeout id

function _armCheckingWatchdog(accountId) {
    if (!Number.isInteger(accountId)) return;
    _clearCheckingWatchdog(accountId);  // re-arm resets timer
    const timerId = setTimeout(() => {
        _checkingWatchdogs.delete(accountId);
        const card = document.querySelector('[data-account-id="' + accountId + '"]');
        if (!card || !card.classList.contains('usage-checking')) return;
        console.warn('[usage] watchdog cleared stuck checking state for account', accountId);
        card.classList.remove('usage-checking', 'usage-queued');
        if (typeof _usageRemoveOverlay === 'function') _usageRemoveOverlay(card);
    }, _CHECKING_TIMEOUT_MS);
    _checkingWatchdogs.set(accountId, timerId);
}

function _clearCheckingWatchdog(accountId) {
    const existing = _checkingWatchdogs.get(accountId);
    if (existing !== undefined) {
        clearTimeout(existing);
        _checkingWatchdogs.delete(accountId);
    }
}

function _clearAllCheckingWatchdogs() {
    for (const timerId of _checkingWatchdogs.values()) clearTimeout(timerId);
    _checkingWatchdogs.clear();
}

// Liveness limits for the dashboard socket. These are timeouts, not data caps.
//
// The opening handshake takes milliseconds on loopback or the tailnet. A
// socket that is still CONNECTING after this time is on a dead path (for
// example a phone that woke on a network that is gone). Chrome waits up to
// 240 s before it fails such a handshake, so the page sets its own deadline.
const _WS_OPEN_DEADLINE_MS = 10_000;
// The server sends a ping every WS_KEEPALIVE_INTERVAL seconds
// (jacked/api/main.py). An OPEN socket that receives no message (pings
// included) for 2.5 intervals is on a dead TCP path: replace it.
const _WS_KEEPALIVE_INTERVAL_MS = 30_000;
const _WS_SILENCE_LIMIT_MS = 2.5 * _WS_KEEPALIVE_INTERVAL_MS;

const jackedWS = {
    ws: null,
    handlers: {},           // type -> [callback, ...]
    reconnectDelay: 1000,   // Exponential backoff: 1s -> 2s -> 4s -> ... -> 15s max
    maxReconnectDelay: 15000,
    _reconnectTimer: null,
    _openDeadline: null,    // setTimeout id of the open deadline of this.ws
    _silenceTimer: null,    // setTimeout id of the silence watchdog of this.ws
    _lastMessageAt: 0,      // Date.now() of the last message on this.ws
    _disconnectHandled: false,  // true after _onDisconnected() ran for this outage
    _messageQueue: Promise.resolve(),  // Serializes async handler execution

    connect() {
        // Clean up any pending reconnect timer
        if (this._reconnectTimer) {
            clearTimeout(this._reconnectTimer);
            this._reconnectTimer = null;
        }

        // Retire the previous socket before a new one exists. Its handlers go
        // first, so its late close cannot schedule a second reconnect and its
        // late messages cannot run a handler: the page holds one socket.
        this._retire(this.ws);
        this.ws = null;

        const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
        let ws;
        try {
            ws = new WebSocket(`${protocol}//${location.host}/api/ws`);
        } catch (e) {
            console.error('[WS] Failed to create WebSocket:', e);
            this._scheduleReconnect();
            return;
        }
        this.ws = ws;

        // A handshake that does not finish in time is retired, and the
        // backoff timer makes a new socket.
        this._openDeadline = setTimeout(() => {
            this._openDeadline = null;
            if (ws !== this.ws || ws.readyState !== WebSocket.CONNECTING) return;
            console.warn('[WS] Handshake did not finish in', _WS_OPEN_DEADLINE_MS + 'ms; reconnecting');
            this._retire(ws);
            this.ws = null;
            this._scheduleReconnect();
        }, _WS_OPEN_DEADLINE_MS);

        // Each handler closes over its own socket and does nothing after
        // that socket is replaced.
        ws.onopen = () => {
            if (ws !== this.ws) return;
            this._clearSocketTimers();
            this._disconnectHandled = false;
            this._lastMessageAt = Date.now();
            this._armSilenceWatchdog(ws);
            console.log('[WS] Connected');
            this.reconnectDelay = 1000;  // Reset backoff on successful connect
            // Stop the fallback polls now that WS is live: each value on
            // the page has a push event while the socket is open.
            if (typeof stopPolling === 'function') stopPolling();
            if (typeof stopLogsFallbackPolling === 'function') stopLogsFallbackPolling();
            // Fetch fresh account data on reconnect so the countdown
            // has _last_poll_at from the backend immediately. The swap log
            // and the decision log read again too: their events can have
            // gone by while the socket was closed.
            if (typeof refreshAndRender === 'function') {
                refreshAndRender().then(() => {
                    if (typeof reloadAccountsLogs === 'function') return reloadAccountsLogs();
                    return null;
                }).catch((e) => console.error('[WS] Refresh after open failed:', e));
            }
        };

        ws.onmessage = (event) => {
            if (ws !== this.ws) return;
            this._lastMessageAt = Date.now();  // pings count: they prove the path is live
            let msg;
            try {
                msg = JSON.parse(event.data);
            } catch {
                return;
            }
            // Skip server keepalive pings silently
            if (msg.type === 'ping') return;

            const callbacks = this.handlers[msg.type] || [];
            const wildcards = this.handlers['*'] || [];
            const handlers = [...callbacks, ...wildcards];
            this._messageQueue = this._messageQueue.then(async () => {
                for (const cb of handlers) {
                    // A message that waited in the queue while its socket
                    // was replaced is dropped.
                    if (ws !== this.ws) return;
                    try { await cb(msg); } catch (e) { console.error('[WS] Handler error:', e); }
                }
            });
        };

        ws.onclose = () => {
            if (ws !== this.ws) return;
            console.log('[WS] Disconnected — reconnecting in', this.reconnectDelay + 'ms');
            this._clearSocketTimers();
            this._onDisconnected();
            this._scheduleReconnect();
        };

        ws.onerror = () => {
            if (ws !== this.ws) return;
            // onclose will fire after onerror, so just close cleanly
            try { ws.close(); } catch {}
        };
    },

    /**
     * Run the page cleanup for a lost socket. The health poll of an open
     * upgrade modal starts on each disconnect. The other steps (the
     * disconnect marker, the fast poll, the logs fallback poll, the stuck
     * usage states) run once for each outage; the next open resets them.
     */
    _onDisconnected() {
        // The health poll stops after 30 s (header.js _startHealthPolling),
        // and it returns at once while a poll runs. A restart that takes
        // longer than 30 s gets a new poll on the next failed reconnect, so
        // the page still reloads when the new server is up.
        // If upgrade modal is open and WS drops, server is likely restarting — begin health poll.
        // Skip a TERMINAL modal (a remote page that turned remote access off): that page will
        // never reconnect, so polling would only clobber its terminal message and dead-end on a
        // false "taking longer than expected" error.
        const upModal = document.getElementById('upgrade-modal');
        if (upModal && upModal.dataset.terminal !== '1' && typeof _startHealthPolling === 'function') {
            _startHealthPolling();
        }
        if (this._disconnectHandled) return;
        this._disconnectHandled = true;
        // Insert disconnect marker in server logs tab
        if (typeof _srvInsertDisconnectMarker === 'function') _srvInsertDisconnectMarker();
        // Start the fallback poll: no push event arrives while WS is down
        if (typeof startPolling === 'function') startPolling();
        // Start logs fallback polling while WS is down
        if (typeof startLogsFallbackPolling === 'function') startLogsFallbackPolling();
        // Clean up stuck usage refresh states (no completion messages will arrive)
        document.querySelectorAll('[data-account-id].usage-checking, [data-account-id].usage-queued').forEach(
            el => el.classList.remove('usage-checking', 'usage-queued')
        );
        document.querySelectorAll('.usage-status-overlay').forEach(el => el.remove());
        // Cancel any pending watchdogs — they'd clobber the fresh render on reconnect.
        _clearAllCheckingWatchdogs();
    },

    _clearSocketTimers() {
        if (this._openDeadline) {
            clearTimeout(this._openDeadline);
            this._openDeadline = null;
        }
        if (this._silenceTimer) {
            clearTimeout(this._silenceTimer);
            this._silenceTimer = null;
        }
    },

    /**
     * Replace an OPEN socket that received no message for
     * _WS_SILENCE_LIMIT_MS. The timer fires at the limit and checks again.
     */
    _armSilenceWatchdog(ws) {
        const wait = Math.max(0, _WS_SILENCE_LIMIT_MS - (Date.now() - this._lastMessageAt));
        this._silenceTimer = setTimeout(() => {
            this._silenceTimer = null;
            if (ws !== this.ws || ws.readyState !== WebSocket.OPEN) return;
            if (this._isSilent()) {
                console.warn('[WS] No message for', _WS_SILENCE_LIMIT_MS + 'ms; reconnecting');
                this._replace();
                return;
            }
            this._armSilenceWatchdog(ws);
        }, wait);
    },

    /**
     * True when the current socket is OPEN but received no message
     * for _WS_SILENCE_LIMIT_MS.
     */
    _isSilent() {
        return !!this.ws && this.ws.readyState === WebSocket.OPEN
            && Date.now() - this._lastMessageAt >= _WS_SILENCE_LIMIT_MS;
    },

    /**
     * Detach the four handlers of a socket and close it. A retired socket
     * runs no handler, so it cannot schedule a reconnect or handle a message.
     * A socket that was not OPEN can be mid-close with its close event not
     * yet delivered, so its page cleanup runs here.
     */
    _retire(ws) {
        if (!ws) return;
        if (ws === this.ws) this._clearSocketTimers();
        const wasOpen = ws.readyState === WebSocket.OPEN;
        ws.onopen = null;
        ws.onmessage = null;
        ws.onclose = null;
        ws.onerror = null;
        if (ws.readyState === WebSocket.CONNECTING || ws.readyState === WebSocket.OPEN) {
            try { ws.close(); } catch {}
        }
        if (!wasOpen) this._onDisconnected();
    },

    _scheduleReconnect() {
        this._reconnectTimer = setTimeout(() => {
            this._reconnectTimer = null;
            this.connect();
        }, this.reconnectDelay);
        this.reconnectDelay = Math.min(this.reconnectDelay * 2, this.maxReconnectDelay);
    },

    /**
     * Force reconnect — used by visibility change handler when
     * the page comes back to foreground and the socket may be zombie.
     */
    forceReconnect() {
        if (this._reconnectTimer) {
            clearTimeout(this._reconnectTimer);
            this._reconnectTimer = null;
        }
        // A socket that is still connecting gets its own open or close event,
        // or the open deadline retires it. Closing it here would only start
        // a second socket.
        if (this.ws && this.ws.readyState === WebSocket.CONNECTING) return;
        this._replace();
    },

    /**
     * Make a new socket now. connect() retires the current socket first.
     */
    _replace() {
        this._messageQueue = Promise.resolve();  // Discard stale queued messages
        this.reconnectDelay = 1000;
        this.connect();
    },

    /**
     * Check if WebSocket is currently connected.
     */
    isConnected() {
        return this.ws && this.ws.readyState === WebSocket.OPEN;
    },

    /**
     * Register a handler for a specific event type.
     * Use "*" to receive all events.
     */
    on(type, callback) {
        if (!this.handlers[type]) this.handlers[type] = [];
        this.handlers[type].push(callback);
    },

    /**
     * Remove a previously registered handler.
     */
    off(type, callback) {
        if (!this.handlers[type]) return;
        this.handlers[type] = this.handlers[type].filter(cb => cb !== callback);
    },
};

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

// ---------------------------------------------------------------------------
// Default event handlers — registered before connect() is called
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

// The active credential identity changed (the session observer sends it).
// The event carries no credential: the page refetches the active credential,
// the accounts and the session states (the selected account is in them).
// The notice shows only for a change that the page did not expect.
jackedWS.on('credentials_changed', async (msg) => {
    if (typeof loadActiveCredential === 'function') await loadActiveCredential();
    if (typeof loadAccounts === 'function') await loadAccounts();
    if (typeof loadActiveSessions === 'function') await loadActiveSessions();
    _rerenderAfterPush();
    if (!_isExpectedCredential()) showPersistentCredentialToast(msg.timestamp);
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
    // The gate's view of the page before the new values arrive (accounts-gate.js).
    const snapshot = typeof accountsGateSnapshot === 'function' ? accountsGateSnapshot() : null;
    await loadAccounts();
    // A bulk usage refresh draws every card itself when it finishes.
    if (window.jackedState._usageRefreshInProgress) return;
    if (ids.some((id) => _usageCardShape(find(id)) !== before.get(id))) {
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
// Usage refresh — overlay banner helpers (DOM API, no innerHTML)
// ---------------------------------------------------------------------------

/**
 * Create an SVG icon element from a path definition.
 * @param {string} pathD - SVG path d attribute.
 * @param {string} [cls] - Additional CSS classes.
 * @returns {SVGElement}
 */
function _usageCreateIcon(pathD, cls) {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('class', 'status-icon w-3.5 h-3.5' + (cls ? ' ' + cls : ''));
    svg.setAttribute('fill', 'none');
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('aria-hidden', 'true');
    const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
    path.setAttribute('stroke-linecap', 'round');
    path.setAttribute('stroke-linejoin', 'round');
    path.setAttribute('stroke-width', '2');
    path.setAttribute('d', pathD);
    svg.appendChild(path);
    return svg;
}

// SVG path data for status icons
const _USAGE_ICON_PATHS = {
    queued: 'M12 8v4l3 3m6-3a9 9 0 11-18 0 9 9 0 0118 0z',       // clock
    done: 'M5 13l4 4L19 7',                                          // checkmark
    failed: 'M6 18L18 6M6 6l12 12',                                  // X
};

// Overlay display durations (ms) — also referenced by account-actions.js
const _OVERLAY_DONE_MS = 2000;
const _OVERLAY_FAILED_MS = 3000;
const _OVERLAY_FADE_FALLBACK_MS = 500;  // Must be >= CSS overlayFadeOut duration (400ms)

/**
 * Inject a status overlay banner at the top of a card.
 * Uses DOM API exclusively — no innerHTML.
 */
function _usageInjectOverlay(card, status, text) {
    const existing = card.querySelector('.usage-status-overlay');
    if (existing) existing.remove();

    const overlay = document.createElement('div');
    overlay.className = 'usage-status-overlay status-' + status;
    overlay.setAttribute('role', status === 'failed' ? 'alert' : 'status');
    overlay.setAttribute('aria-live', status === 'failed' ? 'assertive' : 'polite');

    // Icon: spinner div for checking, SVG for others
    if (status === 'checking') {
        const spinner = document.createElement('div');
        spinner.className = 'status-spinner';
        overlay.appendChild(spinner);
    } else if (_USAGE_ICON_PATHS[status]) {
        overlay.appendChild(_usageCreateIcon(_USAGE_ICON_PATHS[status]));
    }

    const span = document.createElement('span');
    span.textContent = text;
    overlay.appendChild(span);

    card.prepend(overlay);
}

/**
 * Remove overlay with fade-out animation.
 */
function _usageRemoveOverlay(card) {
    const overlay = card.querySelector('.usage-status-overlay');
    if (!overlay) return;
    overlay.classList.add('removing');
    overlay.addEventListener('animationend', () => overlay.remove(), { once: true });
    // Fallback if animation doesn't fire (reduced motion, etc.)
    setTimeout(() => { if (overlay.parentNode) overlay.remove(); }, _OVERLAY_FADE_FALLBACK_MS);
}

/**
 * The account fields that an in-place usage patch draws, and only those.
 * _usageUpdateCardDOM draws them into the bars (the values, the resets and
 * the windows), the binding bar (usage.binding_model, from _binding_model or
 * usage), the plan label (plan) and the cache age (usage_cached_at and the
 * poll fields). The details section (usage.per_model, usage.extra_usage) is
 * drawn only by the accounts_usage_changed path. keeper_state is not here:
 * the bars read it, but the menu dot draws it too, and the patch does not
 * draw the dot. The gate (accounts-gate.js syncAccountsGateAfterPatch) reads this
 * list: it follows a patch only when these fields explain all of the change.
 */
const USAGE_PATCH_FIELDS = [
    'cached_usage_5h', 'cached_usage_7d', 'cached_5h_resets_at', 'cached_7d_resets_at',
    'windows', 'plan', 'usage_cached_at', '_binding_model',
    '_poll_interval', '_poll_tier', '_last_poll_at',
];

/**
 * A copy of the accounts before a usage patch, with only the fields that
 * the patch draws (USAGE_PATCH_FIELDS) taken from the accounts now, for the
 * listed ids. withDetails: the patch drew the details section too.
 * @param {Array<object>} beforeAccounts - A copy taken before the merge.
 * @param {Array<number>} ids - The patched accounts.
 * @param {boolean} withDetails
 * @returns {Array<object>}
 */
function usagePatchedCopy(beforeAccounts, ids, withDetails) {
    const nowAccounts = (window.jackedState && window.jackedState.accounts) || [];
    return beforeAccounts.map((a) => {
        if (!ids.includes(a.id)) return a;
        const cur = nowAccounts.find((x) => x.id === a.id);
        if (!cur) return a;
        const copy = Object.assign({}, a);
        for (const f of USAGE_PATCH_FIELDS) {
            // The patch redraws the plan label only for a plan object.
            if (f === 'plan') {
                if (cur.plan && typeof cur.plan === 'object') copy.plan = cur.plan;
                continue;
            }
            if (Object.prototype.hasOwnProperty.call(cur, f)) copy[f] = cur[f];
            else delete copy[f];
        }
        const curUsage = cur.usage || {};
        const usage = Object.assign({}, a.usage || {}, { binding_model: curUsage.binding_model });
        if (withDetails) {
            usage.per_model = curUsage.per_model;
            usage.extra_usage = curUsage.extra_usage;
        }
        copy.usage = (a.usage == null && cur.usage == null) ? cur.usage : usage;
        return copy;
    });
}

/**
 * Surgically update usage bars + cache age in an existing card DOM
 * without replacing the entire card (preserves event listeners).
 * Returns true only when it replaced every part that it owns (the bars, the
 * binding bar, the plan label when the event carries a plan, the cache age).
 * A card that lacks a part, or a missing helper, returns false: the caller
 * then leaves the gate as it is, so the next render writes.
 *
 * Depends on data attributes set in accounts.js card template:
 *   [data-usage-container] — wraps 5h + 7d bar elements (children 0, 1)
 *   [data-binding-bar]     — the inline binding-model bar wrapper
 *   [data-plan-label]      — the plan label in the info row
 *   [data-cache-age]       — the cache age span in the info row
 */
function _usageUpdateCardDOM(card, acctData) {
    if (!acctData || !card) return false;
    let complete = true;

    // Resolve the binding model from whichever payload shape arrived: the
    // active-poll payload carries a flat _binding_model; the bulk-refresh
    // payload is the full response with a nested usage.binding_model.
    const resolvedBinding = (acctData._binding_model !== undefined)
        ? acctData._binding_model
        : ((acctData.usage && acctData.usage.binding_model) || null);

    // Merge into window.jackedState.accounts, then normalize to the nested shape.
    // The flat poll payload has no `usage` key, so without this fold a later
    // state-only re-render (e.g. a session-control toggle that doesn't refetch)
    // would read a stale usage.binding_model and resurrect an old inline bar.
    // Note: the poll carries only the compact binding_model, not per_model, so
    // the details-expander list can briefly lag the inline bar until the next
    // full /api/auth/accounts load — freshest data wins for the surfaced bar.
    if (window.jackedState && window.jackedState.accounts) {
        const idx = window.jackedState.accounts.findIndex(a => a.id === acctData.id);
        if (idx >= 0) {
            const acct = window.jackedState.accounts[idx];
            Object.assign(acct, acctData);
            acct.usage = Object.assign({}, acct.usage, { binding_model: resolvedBinding });
        }
    }
    // The merged account from state: a partial event (the poll payload has no
    // keeper_state, provider, plan or windows) keeps what the state knows, so
    // the bars keep their window states and the reset column keeps its reason.
    const merged = (window.jackedState && window.jackedState.accounts || []).find(a => a.id === acctData.id) || acctData;

    // Re-render usage bars using the shared bar helpers (usage.js)
    const usageContainer = card.querySelector('[data-usage-container]');
    // A provider with no usage reader (Grok) has no bars to replace: its
    // first children are other rows.
    const noUsage = typeof providerHasUsage === 'function' && !providerHasUsage(merged);
    const barHelpers = typeof renderUsageBar === 'function' &&
        typeof windowElapsed === 'function' &&
        typeof usageBarOpts === 'function' &&
        typeof renderModelBar === 'function';
    if (!noUsage && (!usageContainer || !barHelpers)) complete = false;
    if (usageContainer && !noUsage && barHelpers) {

        // First two children of [data-usage-container] are the 5h and 7d bar wrappers
        const bar5h = usageContainer.children[0];
        const bar7d = usageContainer.children[1];
        if (bar5h && bar7d) {
            const temp5h = document.createElement('div');
            temp5h.insertAdjacentHTML('afterbegin', renderUsageBar(merged.cached_usage_5h, merged.cached_5h_resets_at, windowElapsed(merged, 'five_hour'), '5h limit', usageBarOpts(merged, 'five_hour')));
            if (temp5h.firstElementChild) bar5h.replaceWith(temp5h.firstElementChild);
            else complete = false;

            const temp7d = document.createElement('div');
            temp7d.insertAdjacentHTML('afterbegin', renderUsageBar(merged.cached_usage_7d, merged.cached_7d_resets_at, windowElapsed(merged, 'seven_day'), '7d limit', usageBarOpts(merged, 'seven_day')));
            if (temp7d.firstElementChild) bar7d.replaceWith(temp7d.firstElementChild);
            else complete = false;
        } else {
            complete = false;
        }

        // Inline binding-model bar (the [data-binding-bar] child after 7d). The
        // active-poll payload carries a flat _binding_model; the bulk-refresh
        // payload is the full response with a nested usage.binding_model —
        // accept either. Swapping innerHTML (not the wrapper) keeps the 5h/7d
        // child indexing above stable. renderModelBar draws the elapsed marker
        // of the limit's own window (window_seconds).
        const bindingWrap = usageContainer.querySelector('[data-binding-bar]');
        if (bindingWrap) {
            bindingWrap.innerHTML = resolvedBinding ? renderModelBar(resolvedBinding) : '';
        } else {
            complete = false;
        }
    }

    // Plan label: only an event that carries a plan changes it. An event
    // without one (the active-poll payload from an older server) keeps the
    // label the card has.
    if (acctData.plan && typeof acctData.plan === 'object') {
        const planSpan = card.querySelector('[data-plan-label]');
        if (planSpan && typeof renderPlanLabel === 'function') {
            const tempPlan = document.createElement('div');
            tempPlan.insertAdjacentHTML('afterbegin', renderPlanLabel(merged));
            if (tempPlan.firstElementChild) planSpan.replaceWith(tempPlan.firstElementChild);
            else complete = false;
        } else {
            complete = false;
        }
    }

    // Update cache age text via data attribute. A provider with no usage
    // reader has no cache age on its card.
    if (!noUsage) {
        const cacheSpan = card.querySelector('[data-cache-age]');
        if (cacheSpan && typeof renderCacheAge === 'function') {
            const tempCache = document.createElement('div');
            tempCache.insertAdjacentHTML('afterbegin', renderCacheAge(merged.usage_cached_at, merged.id));
            const newCache = tempCache.firstElementChild;
            if (newCache) cacheSpan.replaceWith(newCache);
            else complete = false;
        } else {
            complete = false;
        }
    }

    // The patched bars and cache age hold time values with no text yet, and
    // their reset times are new time boundaries.
    if (typeof onAccountsViewPatched === 'function') onAccountsViewPatched(card);
    else if (typeof formatTimeElements === 'function') formatTimeElements(card);
    return complete;
}

// ---------------------------------------------------------------------------
// Usage refresh — WebSocket event handlers
// ---------------------------------------------------------------------------

/** Mark all accounts as queued when bulk refresh starts.
 *  Skips cards already marked queued (avoids double-animation from HTTP + WS race). */
jackedWS.on('usage_refresh_started', (msg) => {
    const d = msg.payload || msg;
    const ids = d.account_ids;
    if (!Array.isArray(ids)) return;

    for (const id of ids) {
        if (!Number.isInteger(id)) continue;
        const card = document.querySelector('[data-account-id="' + id + '"]');
        if (!card || card.classList.contains('usage-queued')) continue;
        card.classList.remove('usage-checking', 'usage-done', 'usage-failed');
        card.classList.add('usage-queued');
        _usageInjectOverlay(card, 'queued', 'Waiting\u2026');
        // Arm watchdog now — queued eventually becomes checking, and without
        // this a slow-client prune mid-bulk could leave the card stuck.
        _armCheckingWatchdog(id);
    }
});

/** Per-account progress: checking → done/failed with immediate data update */
jackedWS.on('usage_refresh_progress', (msg) => {
    const d = msg.payload || msg;
    if (!Number.isInteger(d.account_id)) return;
    const validStatuses = ['checking', 'done', 'failed'];
    if (!validStatuses.includes(d.status)) return;

    const card = document.querySelector('[data-account-id="' + d.account_id + '"]');
    if (card) {
        card.classList.remove('usage-checking', 'usage-done', 'usage-failed', 'usage-queued');
        card.classList.add('usage-' + d.status);

        if (d.status === 'checking') {
            _usageInjectOverlay(card, 'checking', 'Checking usage\u2026');
            _armCheckingWatchdog(d.account_id);
        } else if (d.status === 'done') {
            _clearCheckingWatchdog(d.account_id);
            _usageInjectOverlay(card, 'done', 'Updated!');
            // Surgically patch usage data in the card DOM
            if (d.account_data) {
                const snapshot = typeof accountsGateSnapshot === 'function' ? accountsGateSnapshot() : null;
                if (_usageUpdateCardDOM(card, d.account_data) && typeof syncAccountsGateAfterPatch === 'function') {
                    syncAccountsGateAfterPatch(snapshot, [d.account_id], false);
                }
            }
            setTimeout(() => {
                _usageRemoveOverlay(card);
                card.classList.remove('usage-done');
            }, _OVERLAY_DONE_MS);
        } else if (d.status === 'failed') {
            _clearCheckingWatchdog(d.account_id);
            _usageInjectOverlay(card, 'failed', 'Failed');
            setTimeout(() => {
                _usageRemoveOverlay(card);
                card.classList.remove('usage-failed');
            }, _OVERLAY_FAILED_MS);
        }
    }

    // Update button progress text
    const btn = document.getElementById('btn-refresh-all-usage');
    if (btn && Number.isInteger(d.progress) && Number.isInteger(d.total) && d.total > 0) {
        btn.textContent = '';
        const spinner = typeof _createInlineSpinner === 'function'
            ? _createInlineSpinner()
            : document.createTextNode('');
        btn.appendChild(spinner);
        btn.appendChild(document.createTextNode(' Refreshing '));
        const counter = document.createElement('span');
        counter.className = 'tabular-nums';
        counter.textContent = d.progress + '/' + d.total + '\u2026';
        btn.appendChild(counter);
    }
});

jackedWS.on('logs_changed', (msg) => {
    if (typeof refreshCurrentLogsSubTab === 'function') {
        refreshCurrentLogsSubTab(msg.payload?.tables);
    }
});

jackedWS.on('server_logs_changed', (msg) => {
    if (typeof _srvHandleWsEntries === 'function') {
        _srvHandleWsEntries(msg.payload?.entries);
    }
});

/** Upgrade progress events */
jackedWS.on('upgrade_started', () => {
    if (typeof _showUpgradeModal === 'function') _showUpgradeModal('Upgrading claude-jacked\u2026');
});

jackedWS.on('upgrade_progress', (msg) => {
    const d = msg.payload || msg;
    if (typeof _updateUpgradeModal === 'function') _updateUpgradeModal(d.message || 'Working\u2026');
});

jackedWS.on('upgrade_complete', () => {
    if (typeof _startHealthPolling === 'function') _startHealthPolling();
});

jackedWS.on('upgrade_failed', (msg) => {
    const d = msg.payload || msg;
    if (typeof _showUpgradeError === 'function') _showUpgradeError(d.error || 'Upgrade failed');
    // The route accepted the request, then the task refused (an account
    // switch took the lease first) or the install failed: give the button
    // back so the user can retry without reloading the page.
    const btn = document.getElementById('version-upgrade-btn');
    if (btn) btn.disabled = false;
});

jackedWS.on('upgrade_noop', (msg) => {
    // The package index serves no newer build (#295i). Nothing was installed.
    const d = msg.payload || msg;
    if (typeof _showUpgradeNote === 'function') _showUpgradeNote(d.message || 'Nothing to upgrade.');
    const btn = document.getElementById('version-upgrade-btn');
    if (btn) btn.disabled = false;
});

/** Remote-access restart: the server is re-binding the network. Whether this page
 *  can survive the re-bind is decided by the SHARED window.remoteAccessLockout
 *  rule (defined in components/remote-access.js) so this handler and the settings
 *  confirm dialog can never disagree. The payload carries enabled + scope; the
 *  page's own origin decides. On a lockout (remote access turned OFF, or scope
 *  narrowed to Tailscale-only while this page is on a bare LAN/other IP the
 *  tailnet bind drops) show a terminal message and do NOT poll, because this page
 *  will never reconnect. Otherwise reuse the upgrade modal + health poll to reload
 *  once the server is back on the same origin. */
jackedWS.on('restart_started', (msg) => {
    const d = msg.payload || msg;
    const host = (typeof location !== 'undefined' && location.hostname) ? location.hostname : '';
    const lockout = (typeof window !== 'undefined' && typeof window.remoteAccessLockout === 'function')
        ? window.remoteAccessLockout(d, host)
        : false;
    if (lockout) {
        // Shared message source with remote-access.js so the inline apply and
        // this broadcast handler can never show different terminal copy.
        const term = (typeof window !== 'undefined' && typeof window.remoteAccessTerminalMessage === 'function')
            ? window.remoteAccessTerminalMessage(d)
            : 'Remote access changed; this page will not reconnect. Open the dashboard on the machine itself.';
        if (typeof _showRestartTerminal === 'function') _showRestartTerminal(term);
        else if (typeof _showUpgradeModal === 'function') _showUpgradeModal(term);
        return;
    }
    if (typeof _showUpgradeModal === 'function') _showUpgradeModal(d.message || 'Applying network settings...');
    if (typeof _startHealthPolling === 'function') _startHealthPolling();
});

// A provider sign-in that jacked started (Grok) ended: the server stored the
// login, or says why not (grok-add-flow.js).
jackedWS.on('provider_login_finished', async (msg) => {
    if (typeof handleProviderLoginFinished === 'function') await handleProviderLoginFinished(msg);
});

jackedWS.on('auto_swap_triggered', (msg) => {
    const d = msg.payload || msg;
    const toLabel = d.to_label || d.to_email || 'another account';
    const reason = d.reason || '';
    // Dismiss exhaustion banner — a swap means we found a target
    window.jackedState._exhaustionData = null;
    if (typeof renderExhaustionBanner === 'function') renderExhaustionBanner();
    // Persistent swap banner — dismissible, auto-hides after 5 minutes
    const existing = document.getElementById('swap-banner');
    if (existing) existing.remove();
    const banner = document.createElement('div');
    banner.id = 'swap-banner';
    banner.className = 'fixed top-4 left-1/2 -translate-x-1/2 z-50 bg-teal-900/95 border border-teal-600 rounded-lg px-5 py-3 shadow-lg max-w-lg flex items-center gap-3';
    const text = document.createElement('span');
    text.className = 'text-sm text-teal-100';
    text.textContent = 'Auto-swapped to ' + toLabel + (reason ? ': ' + reason : '');
    const close = document.createElement('button');
    close.className = 'text-teal-400 hover:text-white text-lg leading-none ml-auto';
    close.textContent = '\u00d7';
    close.onclick = function() { banner.remove(); };
    banner.appendChild(text);
    banner.appendChild(close);
    document.body.appendChild(banner);
    setTimeout(function() { if (banner.parentNode) banner.remove(); }, 300000);
    // The session observer sends credentials_changed for this switch too.
    noteExpectedCredential(d.to_account_id);
    if (typeof loadActiveCredential === 'function') loadActiveCredential();
    if (typeof refreshAndRender === 'function') refreshAndRender();
});

jackedWS.on('auto_swap_recommended', (msg) => {
    const data = msg.payload || msg;
    if (typeof showAutoSwapRecommendation === 'function') {
        showAutoSwapRecommendation(data);
    } else if (typeof showToast === 'function') {
        showToast('Account switch recommended. Open Accounts to review it.', 'warning', 8000);
    }
});

jackedWS.on('all_accounts_exhausted', (msg) => {
    const d = msg.payload || msg;
    window.jackedState._exhaustionData = d;
    if (typeof renderExhaustionBanner === 'function') renderExhaustionBanner();
});

jackedWS.on('auto_swap_stall', (msg) => {
    const data = msg.payload || msg;
    if (typeof showStallBanner === 'function') {
        showStallBanner(data);
    } else {
        console.warn('Auto-swap stall detected', data);
    }
});

jackedWS.on('auto_swap_stall_clear', (msg) => {
    const data = msg.payload || msg;
    if (typeof hideStallBanner === 'function') {
        hideStallBanner(data);
    }
});

jackedWS.on('expiring_with_stranded_capacity', (msg) => {
    const data = msg.payload || msg;
    if (typeof handleDrainAdvisorEvent === 'function') {
        handleDrainAdvisorEvent(data);
    } else {
        console.warn('Stranded-capacity advisory (no handler loaded)', data);
    }
});

jackedWS.on('same_tier_deficit_advisory', (msg) => {
    const data = msg.payload || msg;
    if (typeof showSameTierAdvisory === 'function') showSameTierAdvisory(data);
});

jackedWS.on('auto_swap_failed', (msg) => {
    const data = msg.payload || msg;
    console.warn('Auto-swap commit failed:', data);
    if (typeof showToast === 'function') {
        showToast(`Auto-swap to account ${data.to_account_id} failed: ${data.failure || 'unknown'}`,
                  'error');
    }
});

jackedWS.on('usage_poll_updated', (msg) => {
    var d = msg.payload || msg;
    if (!d.account_id || !d.account_data) return;

    // The gate's view of the page before the merge (accounts-gate.js).
    var card = document.querySelector('[data-account-id="' + d.account_id + '"]');
    var snapshot = card && typeof accountsGateSnapshot === 'function' ? accountsGateSnapshot() : null;

    // Update the account in jackedState so countdown reads fresh data
    var accounts = window.jackedState.accounts || [];
    for (var i = 0; i < accounts.length; i++) {
        if (accounts[i].id === d.account_id) {
            Object.assign(accounts[i], d.account_data);
            break;
        }
    }

    // Surgically update the card DOM (usage bars + cache age)
    if (card && typeof _usageUpdateCardDOM === 'function') {
        if (_usageUpdateCardDOM(card, d.account_data) && typeof syncAccountsGateAfterPatch === 'function') {
            syncAccountsGateAfterPatch(snapshot, [d.account_id], false);
        }
    }
});

jackedWS.on('sessions_changed', async () => {
    if (typeof loadActiveSessions === 'function') await loadActiveSessions();
    if (typeof loadAccounts === 'function') await loadAccounts();
    // Suppress re-render during bulk usage refresh — refresh handler calls refreshAndRender() itself
    if (window.jackedState && window.jackedState._usageRefreshInProgress) return;
    if (typeof rerenderAccountsView === 'function') rerenderAccountsView();
});

jackedWS.on('decision_log_entry', (msg) => {
    const container = document.getElementById('decision-log-container');
    if (container) {
        renderDecisionLog('decision-log-container');
    }
});

// --- Token usage analytics WS events ---

jackedWS.on('analytics_scan_progress', (msg) => {
    const d = msg.payload || msg;
    if (typeof updateAnalyticsScanProgress === 'function') updateAnalyticsScanProgress(d);
});

jackedWS.on('analytics_scan_complete', () => {
    if (typeof onAnalyticsScanComplete === 'function') onAnalyticsScanComplete();
});

jackedWS.on('analytics_live_update', (msg) => {
    const d = msg.payload || msg;
    if (typeof onAnalyticsLiveUpdate === 'function') onAnalyticsLiveUpdate(d);
});

jackedWS.on('analytics_flag_raised', (msg) => {
    const d = msg.payload || msg;
    if (typeof onAnalyticsFlagRaised === 'function') onAnalyticsFlagRaised(d);
});

jackedWS.on('analytics_flag_resolved', (msg) => {
    const d = msg.payload || msg;
    if (typeof onAnalyticsFlagResolved === 'function') onAnalyticsFlagResolved(d);
});

// Visibility change handler — reconnect when page comes back to foreground
// (mobile tab suspension, phone screen unlock, etc.)
// Debounced to prevent API hammering on rapid tab switches.
let _lastVisibilityRefresh = 0;
document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') {
        // Page is back in foreground — socket may be zombie
        // An OPEN socket that went silent past the limit is a zombie too.
        // A frozen page (iOS Safari, Chrome tab freezing) can run this check,
        // or a late silence watchdog, before the browser dispatches the pings
        // it buffered. The result is one extra reconnect, and the page still
        // holds one socket. That cost is accepted.
        if (!jackedWS.isConnected() || jackedWS._isSilent()) {
            jackedWS.forceReconnect();
        }
        // Debounce: skip data refresh if we did one within the last 5 seconds
        const now = Date.now();
        if (now - _lastVisibilityRefresh < 5000) return;
        _lastVisibilityRefresh = now;

        // Skip full re-render if bulk usage refresh is in progress — it will call refreshAndRender() itself
        if (window.jackedState && window.jackedState._usageRefreshInProgress) return;
        // Same for an in-flight account action, and the manual OAuth flow is
        // exactly why. A remote dashboard sends the user to Claude's
        // authorization page in ANOTHER TAB, so switching back here fires this
        // handler mid-flow, at the precise moment the user returns holding the
        // code. renderRoute() on the open accounts route now goes through the
        // gate (drawAccountsView, accounts-gate.js), which carries #oauth-flow-status
        // across a rebuild; the guard stays so that no refetch and no rebuild
        // runs under a live flow at all. startPolling() guards on this same
        // flag for the same reason.
        if (window.jackedState && window.jackedState._accountActionInFlight) return;
        if (typeof loadAllData === 'function') {
            loadAllData().then(() => {
                if (typeof renderRoute === 'function' && typeof getRoute === 'function') {
                    renderRoute(getRoute());
                }
            });
        }
    }
});
