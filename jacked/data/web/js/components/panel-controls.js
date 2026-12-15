/**
 * jacked - compact panel quick controls & live WebSocket sync.
 *
 * Loaded by panel.html right after panel.js. Renders 1-click account
 * switching (Use button honoring remoteLocked), inline re-auth and
 * live-session chips, sticky Auto-swap status footer (Pause 30m / Resume,
 * next target, Dashboard link), and connects to /api/ws for real-time updates.
 *
 * All server-supplied text is escaped via escapeHtml() or set via textContent.
 */

const _PANEL_WS_TOPICS = new Set([
    'usage_poll_updated',
    'usage_refresh_updated',
    'accounts_usage_changed',
    'accounts_changed',
    'credentials_changed',
    'account_switched',
    'auto_swap_triggered',
    'auto_swap_paused',
    'auto_swap_resumed',
    'settings_updated',
    'provider_login_finished',
]);

let _panelWs = null;
let _panelWsOpen = false;
let _panelWsRetryMs = 1000;
let _panelWsTimer = null;
let _panelDebounceTimer = null;
let _panelBound = false;

function isPanelSocketOpen() {
    return _panelWsOpen;
}

function openPanelDashboard() {
    const bridge =
        typeof window !== 'undefined' &&
        window.webkit &&
        window.webkit.messageHandlers &&
        window.webkit.messageHandlers.jacked;
    if (bridge && typeof bridge.postMessage === 'function') {
        try {
            bridge.postMessage('open-dashboard');
            return;
        } catch (e) {
            /* fall back to browser open below */
        }
    }
    if (typeof window !== 'undefined' && typeof window.open === 'function') {
        window.open('/', '_blank', 'noopener');
    }
}

function renderPanelAccountActions(acct, remoteLocked) {
    if (!acct) return '';
    const parts = [];
    if (acct.needs_reauth) {
        parts.push(
            `<button type="button" class="panel-chip-warn panel-open-dash" ` +
            `data-account-id="${escapeHtml(acct.id)}" ` +
            `title="Needs re-authentication on the dashboard">re-auth</button>`
        );
    }
    const liveCount = Number(acct.live_session_count || 0);
    if (liveCount > 0) {
        parts.push(
            `<span class="panel-chip-live" title="${liveCount} live session(s) pinned to this account">${liveCount} live</span>`
        );
    }
    const isActive = !!(acct.isActive || acct.is_active_account);
    if (!isActive && acct.id !== undefined && acct.id !== null) {
        if (remoteLocked) {
            parts.push(
                `<button type="button" class="panel-use-btn" disabled ` +
                `title="Locked for remote access. Enable under Settings &gt; Advanced on the host.">Use</button>`
            );
        } else {
            parts.push(
                `<button type="button" class="panel-use-btn" ` +
                `data-panel-use-id="${escapeHtml(acct.id)}" ` +
                `data-provider="${escapeHtml(acct.provider || 'claude')}" ` +
                `title="Switch active account">Use</button>`
            );
        }
    }
    return parts.join('');
}

function _formatPauseMinutes(seconds) {
    const mins = Math.max(1, Math.ceil((Number(seconds) || 0) / 60));
    return mins >= 60 ? Math.floor(mins / 60) + 'h' : mins + 'm';
}

function renderPanelAutoSwapFooter(autoSwap, remoteLocked) {
    const swap = autoSwap || {};
    let pillClass = 'panel-swap-pill is-off';
    let pillLabel = 'Auto-swap OFF';
    if (swap.paused) {
        pillClass = 'panel-swap-pill is-paused';
        pillLabel = 'Paused ' + _formatPauseMinutes(swap.pause_remaining_seconds);
    } else if (swap.enabled) {
        pillClass = 'panel-swap-pill is-on';
        pillLabel = 'Auto-swap ON';
    }

    let nextHtml = '';
    const nt = swap.next_target;
    if (nt && (nt.label || nt.email)) {
        const pct = nt.five_hour !== null && nt.five_hour !== undefined && Number.isFinite(Number(nt.five_hour))
            ? ' ' + Math.round(Number(nt.five_hour)) + '%'
            : '';
        nextHtml = `<span class="panel-footer-next" title="Next auto-swap target">Next: ${escapeHtml(nt.label || nt.email)}${escapeHtml(pct)}</span>`;
    }

    let toggleHtml = '';
    const dis = remoteLocked ? ' disabled title="Locked for remote access"' : '';
    if (swap.paused) {
        toggleHtml = `<button type="button" class="panel-footer-btn" data-panel-swap-action="resume"${dis}>Resume</button>`;
    } else if (swap.enabled) {
        toggleHtml = `<button type="button" class="panel-footer-btn" data-panel-swap-action="pause"${dis}>Pause 30m</button>`;
    }

    return (
        `<div class="panel-footer-row">` +
            `<div class="panel-footer-left">` +
                `<span class="${pillClass}">${escapeHtml(pillLabel)}</span>` +
                nextHtml +
            `</div>` +
            `<div class="panel-footer-actions">` +
                toggleHtml +
                `<button type="button" class="panel-footer-link" data-panel-open-dashboard="true" title="Open full jacked dashboard">Dashboard</button>` +
            `</div>` +
        `</div>`
    );
}

let _panelStatusTimer = null;

function _setPanelStatusMsg(text, isError) {
    const el = typeof document !== 'undefined' ? document.getElementById('panel-status-msg') : null;
    if (!el) return;
    if (_panelStatusTimer) {
        clearTimeout(_panelStatusTimer);
        _panelStatusTimer = null;
    }
    if (!text) {
        el.hidden = true;
        el.textContent = '';
        return;
    }
    el.hidden = false;
    el.className = isError ? 'panel-status-msg is-error' : 'panel-status-msg';
    el.textContent = text;
    // A confirmation goes once it is read; an error stays until the next click.
    if (!isError) _panelStatusTimer = setTimeout(() => _setPanelStatusMsg('', false), 5000);
}

function _panelId() {
    if (typeof generateUuid === 'function') return generateUuid();
    if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') return crypto.randomUUID();
    return Date.now().toString(16) + '-' + Math.random().toString(16).slice(2, 12);
}

// The ids the dashboard's own switch sends (account-actions.js mintSwitchIds).
// The server refuses a Claude switch without a page-session id, and the
// action and operation ids make a retried click safe.
function panelSwitchHeaders() {
    let session = null;
    try {
        session = sessionStorage.getItem('jacked-page-session-id');
        if (!session) {
            session = _panelId();
            sessionStorage.setItem('jacked-page-session-id', session);
        }
    } catch (e) {
        session = session || _panelId();
    }
    return {
        'X-Jacked-Action-Id': _panelId(),
        'X-Jacked-Operation-Id': _panelId(),
        'X-Jacked-Page-Session': session,
    };
}

async function _panelPostJson(url, extraHeaders) {
    const resp = await fetch(url, {
        method: 'POST',
        headers: Object.assign({ Accept: 'application/json' }, extraHeaders || {}),
    });
    let body = {};
    try {
        body = await resp.json();
    } catch (e) {
        body = {};
    }
    if (!resp.ok) {
        // A refused switch carries its notice at the top level (the switch
        // result), every other refusal under error.message.
        const msg = (body && body.error && body.error.message)
            || (body && body.message)
            || ('Request failed (HTTP ' + resp.status + ')');
        throw new Error(msg);
    }
    return body;
}

async function _handlePanelClick(ev, onRefresh) {
    const target = ev.target && ev.target.closest
        ? ev.target.closest('[data-panel-use-id], [data-panel-swap-action], [data-panel-open-dashboard], .panel-open-dash')
        : null;
    if (!target) return;

    if (target.hasAttribute('data-panel-open-dashboard') || target.classList.contains('panel-open-dash')) {
        openPanelDashboard();
        return;
    }

    const useId = target.getAttribute('data-panel-use-id');
    if (useId) {
        target.disabled = true;
        _setPanelStatusMsg('', false);
        try {
            const res = await _panelPostJson(
                `/api/auth/accounts/${encodeURIComponent(useId)}/use`, panelSwitchHeaders()
            );
            _setPanelStatusMsg((res && res.message) || 'Switched active account.', false);
            if (typeof onRefresh === 'function') await onRefresh();
        } catch (err) {
            _setPanelStatusMsg(err && err.message ? err.message : 'Switch failed.', true);
            target.disabled = false;
        }
        return;
    }

    const action = target.getAttribute('data-panel-swap-action');
    if (action === 'pause' || action === 'resume') {
        target.disabled = true;
        _setPanelStatusMsg('', false);
        try {
            const url = action === 'pause'
                ? '/api/settings/swap-pause?minutes=30'
                : '/api/settings/swap-resume';
            await _panelPostJson(url);
            _setPanelStatusMsg(action === 'pause' ? 'Auto-swap paused for 30m.' : 'Auto-swap resumed.', false);
            if (typeof onRefresh === 'function') await onRefresh();
        } catch (err) {
            _setPanelStatusMsg(err && err.message ? err.message : 'Auto-swap action failed.', true);
            target.disabled = false;
        }
    }
}

function bindPanelControlHandlers(container, footerEl, onRefresh) {
    if (_panelBound) return;
    _panelBound = true;
    const handler = (ev) => _handlePanelClick(ev, onRefresh);
    if (container && container.addEventListener) container.addEventListener('click', handler);
    if (footerEl && footerEl.addEventListener) footerEl.addEventListener('click', handler);
}

function _schedulePanelRefresh(onRefresh) {
    if (_panelDebounceTimer) clearTimeout(_panelDebounceTimer);
    _panelDebounceTimer = setTimeout(() => {
        _panelDebounceTimer = null;
        if (typeof onRefresh === 'function') onRefresh();
    }, 150);
}

function handlePanelSocketMessage(rawData, onRefresh) {
    let parsed = null;
    try {
        parsed = typeof rawData === 'string' ? JSON.parse(rawData) : rawData;
    } catch (e) {
        return false;
    }
    if (!parsed || !_PANEL_WS_TOPICS.has(parsed.type)) return false;
    _schedulePanelRefresh(onRefresh);
    return true;
}

function connectPanelLiveSocket(onRefresh) {
    if (typeof WebSocket === 'undefined' || typeof location === 'undefined') return null;
    if (_panelWsTimer) {
        clearTimeout(_panelWsTimer);
        _panelWsTimer = null;
    }
    const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
    // Only the topics the panel reacts to: a "*" subscriber counts as a live
    // viewer for every server feed (log streaming, the 1 s analytics monitor),
    // and the macOS menu bar keeps this page loaded all the time.
    const topics = encodeURIComponent(Array.from(_PANEL_WS_TOPICS).join(','));
    const url = `${protocol}//${location.host}/api/ws?topics=${topics}`;
    let ws;
    try {
        ws = new WebSocket(url);
    } catch (e) {
        _panelWsOpen = false;
        return null;
    }
    _panelWs = ws;
    ws.onopen = () => {
        if (ws !== _panelWs) return;
        _panelWsOpen = true;
        _panelWsRetryMs = 1000;
    };
    ws.onmessage = (ev) => {
        handlePanelSocketMessage(ev && ev.data, onRefresh);
    };
    const scheduleReconnect = () => {
        if (ws !== _panelWs) return;
        _panelWsOpen = false;
        const delay = _panelWsRetryMs;
        _panelWsRetryMs = Math.min(30000, _panelWsRetryMs * 2);
        _panelWsTimer = setTimeout(() => connectPanelLiveSocket(onRefresh), delay);
    };
    ws.onclose = scheduleReconnect;
    // An error is always followed by a close; scheduling on both doubled
    // the backoff step.
    ws.onerror = () => {
        try { ws.close(); } catch (e) { /* already closing */ }
    };
    return ws;
}

if (typeof module !== 'undefined' && module.exports) {
    module.exports = {
        renderPanelAccountActions,
        renderPanelAutoSwapFooter,
        bindPanelControlHandlers,
        handlePanelSocketMessage,
        connectPanelLiveSocket,
        isPanelSocketOpen,
        openPanelDashboard,
        panelSwitchHeaders,
    };
}
