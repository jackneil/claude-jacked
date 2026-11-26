/**
 * jacked web dashboard — main application module
 * Router, global state, API client, polling
 */

// ---------------------------------------------------------------------------
// Global state
// ---------------------------------------------------------------------------
window.jackedState = {
    accounts: [],
    installations: [],
    settings: {},
    version: { current: '', latest: '', outdated: false },
    activeRoute: 'accounts',
    activeCredentialAccountId: null,
    activeSessions: {},
    polling: null,
    flowPolling: null,
    _accountActionInFlight: false,
    logsPaused: false,
    logsInFlight: false,
    // Session display preferences (persisted via localStorage)
    sessionStalenessMs: parseInt(localStorage.getItem('jacked_session_staleness') || '3600000'),
    sessionGroupByRepo: localStorage.getItem('jacked_session_group_repo') === '1',
    sessionShowSubagents: localStorage.getItem('jacked_session_show_subagents') !== '0',
    expandedRepoGroups: new Set(),
    sessionLookupResult: null,
};

// ---------------------------------------------------------------------------
// API Client
// ---------------------------------------------------------------------------
// Default per-request timeout. Without one, a hung server route leaves the fetch
// promise unsettled forever — finally blocks never run and in-flight flags
// (_usageRefreshInProgress, _singleRefreshInFlight) stick until a page reload.
const API_DEFAULT_TIMEOUT_MS = 60000;

const api = {
    async _request(method, path, body, { timeout = API_DEFAULT_TIMEOUT_MS, headers = {} } = {}) {
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), timeout);
        const opts = {
            method,
            headers: { 'Content-Type': 'application/json', ...headers },
            // Bypass browser cache — stale responses after OAuth flows cause UI desync
            cache: 'no-store',
            signal: controller.signal,
        };
        if (body !== undefined) {
            opts.body = JSON.stringify(body);
        }
        try {
            const res = await fetch(path, opts);
            if (!res.ok) {
                const err = await res.json().catch(() => ({ error: { message: res.statusText } }));
                const apiError = new ApiError(
                    err.error?.message || err.message || res.statusText,
                    res.status,
                    err.error?.code,
                );
                apiError.payload = err;
                throw apiError;
            }
            // 204 No Content
            if (res.status === 204) return null;
            return await res.json();
        } catch (e) {
            if (e instanceof ApiError) throw e;
            if (e.name === 'AbortError') {
                throw new ApiError('Request timed out', 0, 'TIMEOUT');
            }
            throw new ApiError(e.message || 'Network error', 0, 'NETWORK_ERROR');
        } finally {
            clearTimeout(timer);
        }
    },

    get(path, options) { return this._request('GET', path, undefined, options); },
    post(path, body, options) { return this._request('POST', path, body, options); },
    patch(path, body, options) { return this._request('PATCH', path, body, options); },
    put(path, body, options) { return this._request('PUT', path, body, options); },
    delete(path, options) { return this._request('DELETE', path, undefined, options); },
};

class ApiError extends Error {
    constructor(message, status, code) {
        super(message);
        this.name = 'ApiError';
        this.status = status;
        this.code = code;
    }
}

// ---------------------------------------------------------------------------
// Router
// ---------------------------------------------------------------------------
const ROUTES = ['accounts', 'installations', 'settings', 'logs', 'analytics'];

function getRoute() {
    const raw = window.location.hash.replace('#', '') || 'accounts';
    const route = raw.split('?')[0];
    return ROUTES.includes(route) ? route : 'accounts';
}

function navigateTo(route) {
    window.location.hash = route;
}

function updateNavHighlight(route) {
    document.querySelectorAll('.nav-link').forEach(link => {
        const linkRoute = link.getAttribute('data-route');
        if (linkRoute === route) {
            link.classList.add('active');
        } else {
            link.classList.remove('active');
        }
    });
}

/**
 * Draw a route into #content. The accounts route goes through the gate of
 * drawAccountsView(): a call with the same markup does no DOM work.
 * opts.force: rebuild the accounts view even when its markup is the same.
 */
async function renderRoute(route, opts) {
    const content = document.getElementById('content');
    const routeChanged = window.jackedState.activeRoute !== route;

    // Clean up any active OAuth polling when the user leaves a route. A
    // render of the route that is open keeps the flow: drawAccountsView()
    // carries its banner across a rebuild.
    if (routeChanged && window.jackedState.flowPolling) {
        clearInterval(window.jackedState.flowPolling);
        window.jackedState.flowPolling = null;
        window.jackedState._accountActionInFlight = false;
    }

    window.jackedState.activeRoute = route;
    // A write for another route clears the accounts gate.
    if (route !== 'accounts') forgetAccountsView();
    updateNavHighlight(route);

    // Save active tab to localStorage
    localStorage.setItem('jacked_active_tab', route);

    switch (route) {
        case 'accounts':
            if (typeof renderAccounts === 'function') {
                drawAccountsView(opts);
                // Auto-validate stale accounts (it validates only accounts
                // whose last check is older than one hour).
                autoValidateStaleAccounts();
            }
            break;
        case 'installations':
            if (typeof renderInstallations === 'function') {
                content.innerHTML = renderInstallations();
                if (typeof bindInstallationEvents === 'function') bindInstallationEvents();
            }
            break;
        case 'settings':
            if (typeof renderSettings === 'function') {
                content.innerHTML = renderSettings(window.jackedState.settings);
                if (typeof bindSettingsEvents === 'function') bindSettingsEvents();
            }
            break;
        case 'logs':
            if (typeof renderLogs === 'function') {
                content.innerHTML = renderLogs();
                if (typeof bindLogsEvents === 'function') bindLogsEvents();
            }
            break;
        case 'analytics':
            if (typeof renderAnalytics === 'function') {
                content.innerHTML = renderAnalytics();
                if (typeof bindAnalyticsEvents === 'function') bindAnalyticsEvents();
            }
            break;
        default:
            content.innerHTML = '<div class="text-slate-500 p-8">Unknown route</div>';
    }
}

// ---------------------------------------------------------------------------
// Data loading
// ---------------------------------------------------------------------------
async function loadAccounts() {
    try {
        const data = await api.get('/api/auth/accounts?include_inactive=true');
        window.jackedState.accounts = data.accounts || data || [];
    } catch (e) {
        console.error('Failed to load accounts:', e);
        showToast('Failed to load accounts', 'error');
    }
}

async function loadInstallations() {
    try {
        const data = await api.get('/api/installations');
        window.jackedState.installations = data.installations || data || [];
    } catch (e) {
        console.error('Failed to load installations:', e);
    }
}

async function loadSettings() {
    try {
        const data = await api.get('/api/settings');
        window.jackedState.settings = data.settings || data || {};
    } catch (e) {
        console.error('Failed to load settings:', e);
    }
}

async function loadVersion() {
    try {
        const data = await api.get('/api/version');
        window.jackedState.version = data;
        if (typeof updateVersionDisplay === 'function') {
            updateVersionDisplay(data);
        }
    } catch (e) {
        console.error('Failed to load version:', e);
    }
}

async function loadActiveSessions() {
    try {
        const mins = Math.round(window.jackedState.sessionStalenessMs / 60000) || 60;
        const data = await api.get(`/api/auth/session-states?staleness=${mins}`);
        const rows = Array.isArray(data.sessions) ? data.sessions : [];
        const grouped = {};
        for (const row of rows) {
            const accountId = row.observed_configuration?.account_id
                ?? row.started_as?.account_id
                ?? 'unknown';
            const key = String(accountId);
            if (!grouped[key]) grouped[key] = [];
            grouped[key].push(row);
        }
        window.jackedState.activeSessions = grouped;
        window.jackedState.desiredGlobalAccount = data.desired_global || null;
    } catch (e) {
        console.error('Failed to load active sessions:', e);
    }
}

async function loadAllData() {
    await Promise.all([
        loadAccounts(),
        loadActiveSessions(),
        loadSettings(),
        loadVersion(),
        typeof loadActiveCredential === 'function' ? loadActiveCredential() : Promise.resolve(),
        typeof loadAutoSwapSettings === 'function' ? loadAutoSwapSettings() : Promise.resolve(),
    ]);
}

async function refreshAndRender(opts) {
    await loadAllData();
    renderRoute(getRoute(), opts);
}

/**
 * Read the swap log and the decision log again into their containers. The
 * socket's open handler calls this: the page can have missed their events
 * while the socket was closed. A rebuild of the accounts view keeps the
 * drawn logs; it does not read them again.
 */
function reloadAccountsLogs() {
    if (window.jackedState.activeRoute !== 'accounts') return Promise.resolve();
    const jobs = [];
    if (document.getElementById('swap-history-container')) jobs.push(reloadSwapLog());
    if (document.getElementById('decision-log-container') && typeof renderDecisionLog === 'function') {
        jobs.push(renderDecisionLog('decision-log-container'));
    }
    return Promise.all(jobs);
}

/**
 * Fetch the swap history and draw it into its container. Only the
 * container changes: the rest of the accounts view stays as it is.
 * renderSwapLogTable escapes all user data.
 */
function reloadSwapLog() {
    if (typeof loadSwapLog !== 'function' || typeof renderSwapLogTable !== 'function') {
        return Promise.resolve();
    }
    return loadSwapLog().then(entries => {
        const el = document.getElementById('swap-history-container');
        if (!el) return;
        el.textContent = '';
        const w = document.createElement('div');
        w.innerHTML = renderSwapLogTable(entries);
        el.appendChild(w);
    });
}

// ---------------------------------------------------------------------------
// The accounts view: one gate for each write to #content
// ---------------------------------------------------------------------------
// Each rebuild of the accounts view (content.innerHTML = ...) leaves Blink
// heap behind, so the view is written only when its markup changes. The gate
// keeps the compared markup of the last write or skip (one string, no
// history). The compared markup has no time values: a text that changes with
// the clock renders as a time value (utils.js timeValueSpan), and its
// data-ts value is blanked here. A skip writes the new data-ts values into
// the elements in place and runs the formatter.
//
// A time-dependent branch or class stays in the markup (the token-expiry
// status, a reset that passed). The render notes the time of each one
// (noteTimeBoundary, utils.js). ONE timer renders through the gate at the
// earliest of these times, a shown session's fade time and local midnight.

const _accountsGate = {
    markup: null,        // the compared markup of the last write or skip
    boundaries: null,    // {at, fadeAt} that the last render noted
    timer: null,         // the next-time-boundary setTimeout
    fadeRead: null,      // the fade time that the page last read the sessions for
};

// The shortest wait of the boundary timer. At a fade time the server can
// still return the session (its cutoff is "after", and a remote page's
// clock can run ahead): the timer then waits this long, not 0 ms.
const _TIME_BOUNDARY_MIN_MS = 1000;
// The timer fires this long after a noted time, so that the render reads
// the new side of a comparison such as "less than one hour left".
const _TIME_BOUNDARY_SLACK_MS = 50;
const _FADE_RETRY_MS = 60000;

const _TIME_VALUE_RE = /data-ts="[^"]*"/g;
// Only the dashboard marker, which carries data-fmt="elapsed" (usage.js
// renderUsageBar): no other style is blanked.
const _MARKER_LEFT_RE = /(class="elapsed-marker" style="left: )[^"]*("(?= data-ts="[^"]*" data-fmt="elapsed"))/g;

/** The markup that the gate compares: the time values blanked. */
function accountsCompareKey(markup) {
    return String(markup).replace(_TIME_VALUE_RE, 'data-ts=""').replace(_MARKER_LEFT_RE, '$1$2');
}

/** The data-ts values of a markup string, in document order. */
function _timeValuesOf(markup) {
    const values = [];
    const re = /data-ts="([^"]*)"/g;
    let m;
    while ((m = re.exec(markup)) !== null) values.push(m[1]);
    return values;
}

/**
 * Write the data-ts values of a skipped markup into the elements that show
 * them. Returns false when the page holds another count of time values
 * than the markup (the DOM is not the last written markup): the caller then
 * writes the view.
 */
function _patchTimeValues(content, markup) {
    if (!content || typeof content.querySelectorAll !== 'function') return true;
    const values = _timeValuesOf(markup);
    const els = content.querySelectorAll('[data-ts]');
    if (els.length !== values.length) return false;
    for (let i = 0; i < els.length; i++) {
        const el = els[i];
        if (el.dataset && el.dataset.ts !== values[i]) {
            if (typeof el.setAttribute === 'function') el.setAttribute('data-ts', values[i]);
            el.dataset.ts = values[i];
        }
    }
    return true;
}

/** Forget the accounts gate: the next accounts write is a full write. */
function forgetAccountsView() {
    _accountsGate.markup = null;
    _accountsGate.boundaries = null;
    if (_accountsGate.timer !== null) {
        clearTimeout(_accountsGate.timer);
        _accountsGate.timer = null;
    }
}

/** Epoch ms of the next local midnight after nowMs. */
function _nextLocalMidnight(nowMs) {
    const d = new Date(nowMs);
    d.setHours(24, 0, 0, 0);
    return d.getTime();
}

/**
 * Set the one boundary timer again, from the times that the last render
 * noted. It does not run while the page is hidden; the visibility handler
 * sets it again.
 */
function armAccountsBoundaryTimer() {
    if (_accountsGate.timer !== null) {
        clearTimeout(_accountsGate.timer);
        _accountsGate.timer = null;
    }
    if (window.jackedState.activeRoute !== 'accounts' || _accountsGate.markup === null) return;
    if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
    const now = Date.now();
    const b = _accountsGate.boundaries || { at: Infinity, fadeAt: Infinity };
    // A fade time that passed and that the page read the sessions for is a
    // session that the server still returned: ask again after a wait, not in
    // a loop. A fade time that passed while the page was hidden is read at once.
    let fadeAt = b.fadeAt;
    if (fadeAt <= now) fadeAt = fadeAt === _accountsGate.fadeRead ? now + _FADE_RETRY_MS : now;
    const at = Math.min(b.at, _nextLocalMidnight(now), fadeAt);
    if (!Number.isFinite(at)) return;
    const fade = fadeAt <= at;
    const fadeTime = b.fadeAt;
    const delay = Math.max(_TIME_BOUNDARY_MIN_MS, at - now + _TIME_BOUNDARY_SLACK_MS);
    _accountsGate.timer = setTimeout(() => {
        _accountsGate.timer = null;
        if (fade) _accountsGate.fadeRead = fadeTime;
        // onAccountsTimeBoundary sets the timer again after a failed read;
        // the failure is logged here, not left unhandled.
        Promise.resolve(onAccountsTimeBoundary(fade)).catch((e) => {
            console.error('Time boundary render failed:', e);
        });
    }, delay);
}

/**
 * A noted time is here. At a fade time the page reads the session states
 * again: the server leaves out the sessions that passed the staleness
 * setting, and keeps a session that had new activity. The page never drops
 * a session from its own old copy. Then the view renders through the gate.
 */
async function onAccountsTimeBoundary(fade) {
    if (window.jackedState.activeRoute !== 'accounts') return;
    if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
    // Each path below sets the timer again, or leaves that to a draw that
    // follows. A failed read must not leave the timer dead.
    let handedOn = false;
    try {
        if (fade) await loadActiveSessions();
        // A bulk usage refresh draws the view, and sets the timer, when it
        // finishes. Setting it here would fire again each second.
        if (window.jackedState._usageRefreshInProgress) {
            handedOn = true;
            return;
        }
        rerenderAccountsView();
        handedOn = true;
    } finally {
        if (!handedOn) armAccountsBoundaryTimer();
    }
}

/**
 * Draw the accounts view through the gate. With the same compared markup
 * as the last write and no opts.force, it does no DOM write: it patches the
 * time values in place. Otherwise it writes #content and keeps the
 * expanded accounts, the repo groups, the lookup text, the OAuth banner,
 * the open account menu and the drawn swap and decision logs.
 * @param {{force?: boolean}} [opts]
 * @returns {'write'|'skip'}
 */
function drawAccountsView(opts) {
    const force = !!(opts && opts.force);
    const content = document.getElementById('content');
    if (typeof resetTimeBoundaries === 'function') resetTimeBoundaries();
    const markup = renderAccounts(window.jackedState.accounts);
    _accountsGate.boundaries = typeof takeTimeBoundaries === 'function' ? takeTimeBoundaries() : null;
    const key = accountsCompareKey(markup);

    if (!force && _accountsGate.markup === key && _patchTimeValues(content, markup)) {
        _afterAccountsDraw(content);
        return 'skip';
    }

    const mounted = _accountsGate.markup !== null;
    // Save expanded account details
    const expandedDetails = new Set();
    document.querySelectorAll('.account-details:not(.hidden)').forEach(el => {
        expandedDetails.add(el.dataset.detailsId);
    });
    // Save expanded repo groups
    const savedRepoGroups = new Set(window.jackedState.expandedRepoGroups);
    // Save session lookup input value
    const savedLookupValue = document.getElementById('inp-session-lookup')?.value || '';
    // Save the live OAuth banner nodes — an in-flight flow (especially manual
    // code entry, which can sit for minutes) must survive a session-event
    // re-render. Moving the nodes keeps their listeners and any typed code.
    const savedOauthBanner = [...(document.getElementById('oauth-flow-status')?.childNodes || [])];
    // Save the open account (kebab) menu. This runs on routine websocket events
    // (a Claude Code session starting or stopping), so without this the menu
    // vanishes under the user's pointer with no action of their own.
    const savedOpenMenuId = typeof openAccountMenuId === 'function' ? openAccountMenuId() : null;
    // Save the drawn swap log and decision log. Each has its own event
    // (swap_log_changed, decision_log_entry), so a rebuild moves the drawn
    // nodes and reads neither log again.
    const savedLogs = {};
    let savedShowAll = null;  // the decision log filter that the drawn rows use
    if (mounted) {
        for (const id of ['swap-history-container', 'decision-log-container']) {
            const el = document.getElementById(id);
            if (el) savedLogs[id] = [...(el.childNodes || [])];
        }
        const box = document.getElementById('decision-log-container');
        if (box && box.dataset) savedShowAll = box.dataset.showAll;
    }

    content.innerHTML = markup;
    _accountsGate.markup = key;
    if (typeof bindAccountEvents === 'function') bindAccountEvents();
    if (typeof bindAutoSwapEvents === 'function') bindAutoSwapEvents();

    // Restore the logs, or read a log that the page has not drawn yet.
    const swapBox = document.getElementById('swap-history-container');
    if (swapBox) {
        if (savedLogs['swap-history-container']) {
            swapBox.textContent = '';
            savedLogs['swap-history-container'].forEach(node => swapBox.appendChild(node));
        } else {
            reloadSwapLog();
        }
    }
    const decisionBox = document.getElementById('decision-log-container');
    if (decisionBox) {
        if (savedLogs['decision-log-container']) {
            if (savedShowAll !== null && savedShowAll !== undefined) decisionBox.dataset.showAll = savedShowAll;
            decisionBox.textContent = '';
            savedLogs['decision-log-container'].forEach(node => decisionBox.appendChild(node));
        } else if (typeof renderDecisionLog === 'function') {
            renderDecisionLog('decision-log-container');
        }
    }

    // The 24h swap counter belongs to the swap log: fill it from state.
    if (typeof updateSwapCounter === 'function') updateSwapCounter();

    // Restore expanded details
    expandedDetails.forEach(id => {
        const details = document.querySelector(`.account-details[data-details-id="${id}"]`);
        const btn = document.querySelector(`.btn-toggle-details[data-id="${id}"]`);
        if (details) {
            details.classList.remove('hidden');
            const arrow = btn?.querySelector('.details-arrow');
            if (arrow) arrow.innerHTML = '&#9650;';
            if (btn) btn.childNodes[0].textContent = 'Hide details ';
        }
    });
    // Restore session lookup input value
    const restoredInput = document.getElementById('inp-session-lookup');
    if (restoredInput && savedLookupValue) restoredInput.value = savedLookupValue;
    // Restore the OAuth banner into the freshly rendered slot
    if (savedOauthBanner.length) {
        const oauthSlot = document.getElementById('oauth-flow-status');
        if (oauthSlot) savedOauthBanner.forEach(node => oauthSlot.appendChild(node));
    }
    // Restore the open account menu on the freshly rendered card. bindAccountEvents()
    // above dropped the reference to the detached node, so this re-opens against the
    // new DOM. A no-op when that account is gone from the list (deleted or filtered).
    if (savedOpenMenuId !== null && typeof openAccountMenuForId === 'function') {
        openAccountMenuForId(savedOpenMenuId);
    }
    // Restore repo group expansion
    window.jackedState.expandedRepoGroups = savedRepoGroups;
    savedRepoGroups.forEach(key => {
        const sessionsEl = [...document.querySelectorAll('.repo-group-sessions')].find(el => el.dataset.groupKey === key);
        const chevron = [...document.querySelectorAll('.repo-group-chevron')].find(el => el.dataset.groupKey === key);
        if (sessionsEl) sessionsEl.classList.remove('hidden');
        if (chevron) chevron.classList.add('expanded');
    });

    _afterAccountsDraw(content);
    return 'write';
}

/** After each write and each skip: fill the time values, set the timer. */
function _afterAccountsDraw(content) {
    if (typeof formatTimeElements === 'function') formatTimeElements(content);
    // The tick that keeps the time values current (account-actions.js).
    if (typeof _startCheckCountdown === 'function') _startCheckCountdown();
    armAccountsBoundaryTimer();
}

/**
 * A part of the accounts view was patched in place (a usage card, the
 * auto-swap pause block). Fill its time values, and add the times that its
 * render noted to the boundary timer: the collector still holds the times of
 * the last full render, so the earliest time of both applies. A time that a
 * removed part noted can make one extra render, which the gate skips.
 */
function onAccountsViewPatched(root) {
    if (typeof formatTimeElements === 'function') formatTimeElements(root);
    if (_accountsGate.markup === null || typeof takeTimeBoundaries !== 'function') return;
    _accountsGate.boundaries = takeTimeBoundaries();
    armAccountsBoundaryTimer();
}

/**
 * The gate's view of the page before a usage patch merges new values: the
 * compared markup of the state now and a copy of the accounts. Null when the
 * view is not shown or the gate has no markup. String work only.
 * @returns {{key: string, accounts: Array<object>}|null}
 */
function accountsGateSnapshot() {
    if (window.jackedState.activeRoute !== 'accounts' || _accountsGate.markup === null) return null;
    if (typeof renderAccounts !== 'function') return null;
    const accounts = window.jackedState.accounts || [];
    return {
        key: accountsCompareKey(renderAccounts(accounts)),
        accounts: JSON.parse(JSON.stringify(accounts)),
    };
}

/**
 * Keep the gate in step after an in-place usage patch (_usageUpdateCardDOM).
 * The gate takes the markup of the new state only when all three hold:
 *   - the page was in step before the patch (the snapshot key is the gate's);
 *   - every listed card took the whole patch (the caller checks that);
 *   - the patch drew every change: the pre-patch accounts with ONLY the
 *     fields that the patch draws (usagePatchedCopy, websocket.js) render
 *     the same markup as the new state. A payload that also changed another
 *     field (a label, a validation status) fails this, and the next render
 *     writes.
 * String work only: no DOM write.
 * @param {{key: string, accounts: Array<object>}|null} snapshot - accountsGateSnapshot() before the merge.
 * @param {Array<number>} ids - The patched accounts.
 * @param {boolean} withDetails - The patch drew the details sections too.
 */
function syncAccountsGateAfterPatch(snapshot, ids, withDetails) {
    if (!snapshot || snapshot.key !== _accountsGate.markup) return;
    if (typeof usagePatchedCopy !== 'function') return;
    const real = window.jackedState.accounts;
    const drawn = usagePatchedCopy(snapshot.accounts, ids, withDetails);
    let drawnKey;
    // Sub-renders read the state (renderCacheAge finds the account there).
    window.jackedState.accounts = drawn;
    try {
        drawnKey = accountsCompareKey(renderAccounts(drawn));
    } finally {
        window.jackedState.accounts = real;
    }
    if (typeof resetTimeBoundaries === 'function') resetTimeBoundaries();
    const fullKey = accountsCompareKey(renderAccounts(real));
    _accountsGate.boundaries = typeof takeTimeBoundaries === 'function' ? takeTimeBoundaries() : null;
    if (drawnKey === fullKey) _accountsGate.markup = fullKey;
    armAccountsBoundaryTimer();
}

/**
 * Re-render the accounts view through the gate (drawAccountsView). A call
 * on another route does nothing.
 * @param {{force?: boolean}} [opts]
 */
function rerenderAccountsView(opts) {
    if (window.jackedState.activeRoute !== 'accounts') return;
    if (typeof renderAccounts !== 'function') return;
    drawAccountsView(opts);
}

// The boundary timer does not run while the page is hidden. When the page
// shows again, the timer is set again; a time that passed while the page
// was hidden then fires after the shortest wait.
if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
    document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'hidden') {
            if (_accountsGate.timer !== null) {
                clearTimeout(_accountsGate.timer);
                _accountsGate.timer = null;
            }
            return;
        }
        armAccountsBoundaryTimer();
    });
}

// ---------------------------------------------------------------------------
// Auto-validation for stale accounts
// ---------------------------------------------------------------------------
async function autoValidateStaleAccounts() {
    const now = Math.floor(Date.now() / 1000);
    const oneHourAgo = now - 3600;
    const maxValidations = 5;

    const stale = window.jackedState.accounts.filter(acct => {
        if (!acct.is_active) return false;
        if (acct.validation_status === 'checking') return false;
        if (acct.validation_status === 'invalid') return false;
        if (acct.last_validated_at && acct.last_validated_at > oneHourAgo) return false;
        return true;
    }).slice(0, maxValidations);

    for (const acct of stale) {
        try {
            await api.post(`/api/auth/accounts/${acct.id}/validate`);
        } catch {
            // swallow — validation errors are recorded server-side
        }
        if (stale.indexOf(acct) < stale.length - 1) {
            await new Promise(r => setTimeout(r, 1000));
        }
    }

    if (stale.length > 0) {
        await loadAccounts();
        rerenderAccountsView();
    }
}

// ---------------------------------------------------------------------------
// Fallback polling: every 30 s, and only while the WebSocket is closed
// ---------------------------------------------------------------------------
// While the socket is open, each value on the page has a push event
// (websocket.js), so the page does not poll. The socket's open handler stops
// the poll, and its disconnect handler starts it.
const FALLBACK_POLL_MS = 30000;

function _socketOpen() {
    return typeof jackedWS !== 'undefined' && !!jackedWS.isConnected();
}

function startPolling() {
    stopPolling();
    if (_socketOpen()) return;
    window.jackedState.polling = setInterval(async () => {
        // The socket can open between two ticks.
        if (_socketOpen()) { stopPolling(); return; }
        if (window.jackedState._accountActionInFlight) return;
        if (window.jackedState._usageRefreshInProgress) return;
        await loadAccounts();
        await loadActiveSessions();
        // Re-read who may switch accounts: a scope change made at the host
        // must reach an open remote page on its own, or the page keeps
        // offering a Use Account button the server now refuses.
        await loadActiveCredential();
        rerenderAccountsView();
        // The swap log and the decision log have only socket events, and a
        // rebuild does not read them again: the poll reads them.
        reloadAccountsLogs();
    }, FALLBACK_POLL_MS);
}

function stopPolling() {
    if (window.jackedState.polling) {
        clearInterval(window.jackedState.polling);
        window.jackedState.polling = null;
    }
}

// ---------------------------------------------------------------------------
// Toast notifications
// ---------------------------------------------------------------------------
function showToast(message, type = 'info', duration = 4000) {
    const container = document.getElementById('toast-container');
    if (!container) return;

    const colors = {
        info: 'bg-blue-900 border-blue-700 text-blue-200',
        success: 'bg-green-900 border-green-700 text-green-200',
        error: 'bg-red-900 border-red-700 text-red-200',
        warning: 'bg-yellow-900 border-yellow-700 text-yellow-200',
    };

    const toast = document.createElement('div');
    toast.className = `toast border rounded-lg px-4 py-3 text-sm shadow-lg max-w-full md:max-w-sm ${colors[type] || colors.info}`;
    toast.textContent = message;
    container.appendChild(toast);

    setTimeout(() => {
        toast.classList.add('removing');
        setTimeout(() => toast.remove(), 200);
    }, duration);
}

// ---------------------------------------------------------------------------
// Init
// ---------------------------------------------------------------------------
document.addEventListener('DOMContentLoaded', async () => {
    // Restore last active tab
    const savedTab = localStorage.getItem('jacked_active_tab');
    if (savedTab && ROUTES.includes(savedTab) && !window.location.hash) {
        window.location.hash = savedTab;
    }

    // Load data and render
    await loadAllData();
    renderRoute(getRoute());

    // One-shot post-upgrade "what changed" panel. Runs on every init, including
    // the post-upgrade reload triggered by _startHealthPolling() -> location.reload().
    // Self-guards via localStorage so it renders at most once per install record.
    if (typeof loadInstallSummary === 'function') {
        loadInstallSummary();
    }

    // Pill handlers are registered via bindAccountEvents() inside renderRoute()
    // No standalone call needed here — it would double-attach on initial load.

    // Start the fallback poll. The socket is not open yet; its open
    // handler stops the poll.
    startPolling();

    // Connect WebSocket event bus (handlers defined in websocket.js)
    if (typeof jackedWS !== 'undefined') {
        jackedWS.connect();
    }

    // Unsaved changes guard — warn on page close/refresh
    window.addEventListener('beforeunload', (e) => {
        if (window._settingsDirty) {
            e.preventDefault();
        }
    });

    // Hash change listener — guard against leaving settings with unsaved changes
    let _suppressHashChange = false;
    window.addEventListener('hashchange', async () => {
        if (_suppressHashChange) { _suppressHashChange = false; return; }
        if (window._settingsDirty) {
            const result = await Swal.fire({
                title: 'Unsaved Changes',
                text: 'You have unsaved settings changes. Leave without saving?',
                icon: 'warning',
                showCancelButton: true,
                confirmButtonText: 'Leave',
                cancelButtonText: 'Stay',
                focusCancel: true,
            });
            if (!result.isConfirmed) {
                _suppressHashChange = true;
                window.location.hash = 'settings';
                return;
            }
            window._settingsDirty = false;
        }
        renderRoute(getRoute());
    });

    // Global refresh button
    const refreshBtn = document.getElementById('btn-refresh-all');
    if (refreshBtn) {
        refreshBtn.addEventListener('click', async () => {
            refreshBtn.disabled = true;
            refreshBtn.innerHTML = '<div class="spinner"></div> Refreshing...';
            await refreshAndRender();
            refreshBtn.disabled = false;
            refreshBtn.innerHTML = '<svg class="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15"/></svg> Refresh All';
            showToast('All data refreshed', 'success');
        });
    }

    // Mobile sidebar toggle
    const sidebar = document.getElementById('sidebar');
    const sidebarToggle = document.getElementById('sidebar-toggle');
    const sidebarBackdrop = document.getElementById('sidebar-backdrop');

    function openSidebar() {
        sidebar.classList.remove('hidden');
        sidebar.classList.add('flex', 'flex-col');
        sidebarBackdrop.classList.remove('hidden');
        document.body.classList.add('overflow-hidden');
    }

    function closeSidebar() {
        sidebar.classList.add('hidden');
        sidebar.classList.remove('flex', 'flex-col');
        sidebarBackdrop.classList.add('hidden');
        document.body.classList.remove('overflow-hidden');
    }

    if (sidebarToggle) {
        sidebarToggle.addEventListener('click', () => {
            if (sidebar.classList.contains('hidden')) {
                openSidebar();
            } else {
                closeSidebar();
            }
        });
    }

    if (sidebarBackdrop) {
        sidebarBackdrop.addEventListener('click', closeSidebar);
    }

    document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape' && !sidebarBackdrop.classList.contains('hidden')) {
            closeSidebar();
        }
    });

    // Close sidebar on nav link click (mobile)
    document.querySelectorAll('.nav-link').forEach(link => {
        link.addEventListener('click', () => {
            if (window.innerWidth < 768) {
                closeSidebar();
            }
        });
    });

    // Reset sidebar state when crossing md breakpoint
    window.matchMedia('(min-width: 768px)').addEventListener('change', (e) => {
        if (e.matches) {
            // Crossed to desktop — reset mobile sidebar state
            sidebar.classList.remove('flex', 'flex-col');
            sidebar.classList.remove('hidden');
            sidebarBackdrop.classList.add('hidden');
            document.body.classList.remove('overflow-hidden');
        } else {
            // Crossed to mobile — hide sidebar
            sidebar.classList.add('hidden');
            sidebar.classList.remove('flex', 'flex-col');
            sidebarBackdrop.classList.add('hidden');
            document.body.classList.remove('overflow-hidden');
        }
    });
});
