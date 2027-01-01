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
// The pages that another app's window does not show (`jacked webux --hosted`).
const HOSTED_HIDDEN_ROUTES = ['installations', 'settings', 'logs'];

/** Whether another app hosts this dashboard: the server marks the page, and /api/version says it too. */
function isHostedDashboard() {
    return document.documentElement?.dataset?.hosted === '1' || window.jackedState.version?.hosted === true;
}

/** The pages this dashboard shows. */
function visibleRoutes() {
    return isHostedDashboard() ? ROUTES.filter((route) => !HOSTED_HIDDEN_ROUTES.includes(route)) : ROUTES;
}

function hideHostedNavLinks() {
    if (!isHostedDashboard()) return;
    document.querySelectorAll('.nav-link').forEach((link) => {
        link.classList.toggle('hidden', !visibleRoutes().includes(link.getAttribute('data-route')));
    });
}
hideHostedNavLinks();  // now, from the page marker: /api/version can take seconds

function getRoute() {
    const raw = window.location.hash.replace('#', '') || 'accounts';
    const route = raw.split('?')[0];
    return visibleRoutes().includes(route) ? route : 'accounts';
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
 */
async function renderRoute(route) {
    const content = document.getElementById('content');
    const routeChanged = window.jackedState.activeRoute !== route;

    // Clean up any active OAuth polling when the user leaves a route. A
    // render of the route that is open keeps the flow: drawAccountsView()
    // carries its banner across a rebuild.
    if (routeChanged) {
        if (typeof window.jackedState._cancelOAuthFlow === 'function') {
            window.jackedState._cancelOAuthFlow();
        } else if (window.jackedState.flowPolling) {
            clearInterval(window.jackedState.flowPolling);
            window.jackedState.flowPolling = null;
        }
        window.jackedState._accountActionInFlight = false;
    }

    window.jackedState.activeRoute = route;
    // A write for another route clears the accounts gate.
    if (route !== 'accounts') forgetAccountsView();
    if (route !== 'logs' && typeof _srvResetPending === 'function') _srvResetPending();
    if (route !== 'analytics' && typeof destroyUsageTrendsChart === 'function') destroyUsageTrendsChart();
    updateNavHighlight(route);

    // Save active tab to localStorage
    localStorage.setItem('jacked_active_tab', route);

    switch (route) {
        case 'accounts':
            if (typeof renderAccounts === 'function') {
                drawAccountsView();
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
// The active poll schedule. Only the usage_poll_updated push carries it:
// the accounts API has none of these fields.
const POLL_SCHEDULE_FIELDS = ['_poll_interval', '_poll_tier', '_last_poll_at'];

/**
 * Copy the poll schedule of the account that the last poll read from the
 * rows before a refetch into the new rows. An older schedule of another
 * account is not copied: it would count down from an old poll time.
 */
function _keepPollSchedule(before, after) {
    let polled = null;
    for (const a of before || []) {
        if (a && a._last_poll_at && (!polled || a._last_poll_at > polled._last_poll_at)) polled = a;
    }
    const row = polled && (after || []).find((a) => a && a.id === polled.id);
    if (!row) return;
    for (const f of POLL_SCHEDULE_FIELDS) {
        if (!(f in row) && f in polled) row[f] = polled[f];
    }
}

// A push and a switch can read concurrently. Never let the older response
// undo a login already confirmed by the newer one.
let accountsRead = 0, accountsApplied = 0;
async function loadAccounts() {
    const read = ++accountsRead;
    try {
        const data = await api.get('/api/auth/accounts?include_inactive=true');
        if (read < accountsApplied) return;
        accountsApplied = read;
        const rows = data.accounts || data || [];
        // Read the old rows after the await: a poll can land during it.
        _keepPollSchedule(window.jackedState.accounts, rows);
        window.jackedState.accounts = rows;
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
        hideHostedNavLinks();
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
        typeof loadProviderCatalog === 'function' ? loadProviderCatalog() : Promise.resolve(),
        typeof loadActiveCredential === 'function' ? loadActiveCredential() : Promise.resolve(),
        typeof loadAutoSwapSettings === 'function' ? loadAutoSwapSettings() : Promise.resolve(),
        typeof loadKeepAwake === 'function' ? loadKeepAwake() : Promise.resolve(),
    ]);
}

async function refreshAndRender() {
    await loadAllData();
    renderRoute(getRoute());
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
// (websocket.js, account-push.js), so the page does not poll. The socket's open handler stops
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

    // Connect WebSocket event bus (handlers defined in websocket.js and account-push.js)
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

    // Mobile sidebar toggle (components/sidebar.js)
    if (typeof bindSidebar === 'function') bindSidebar();
});
