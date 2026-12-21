/**
 * jacked — compact usage panel
 *
 * One component rendered into BOTH the menu-bar dropdown (NSPopover) and the
 * pinned side panel (NSPanel). Reuses the dashboard's bar component (compact
 * mode of renderUsageBar + .elapsed-marker, usage.js) and the shared grouping
 * util (groupAccountsByLogin, account-grouping.js) so the panel can never
 * diverge from the dashboard. Self-contained fetch — deliberately does NOT pull
 * the full dashboard app.js.
 *
 * Layout is tuned for a narrow (~360px) popover with many accounts: the EMAIL
 * is the primary identifier, single-org logins collapse to one identity line,
 * only multi-org logins get a header + connecting rail, each account shows how
 * fresh its numbers are, and the ACTIVE account shows a live countdown to its
 * next refresh (the backend's real poll schedule, from /api/menubar-summary).
 */

const PANEL_REFRESH_MS = 15000;
const PANEL_WS_HEARTBEAT_MS = 60000;
let _lastPanelLoadAt = 0;

// Color theme. This webview is created inside the jacked process, so its
// localStorage is a DIFFERENT store from the browser the dashboard runs in — a
// theme picked in the dashboard can only reach us through the server. So the
// server setting 'color_theme' is the source of truth and localStorage here is
// only the pre-paint cache that panel.html's <head> snippet reads (no flash).
const PANEL_COLOR_THEME_KEY = 'jacked_color_theme';
const PANEL_COLOR_THEME_SETTING = 'color_theme';

/** Minimal JSON fetch wrapper (panel is standalone; no app.js `api`). */
async function panelFetch(path) {
    const resp = await fetch(path, { headers: { Accept: 'application/json' } });
    if (!resp.ok) throw new Error('HTTP ' + resp.status + ' for ' + path);
    return resp.json();
}

/** Read 'color_theme' from a GET /api/settings payload, or null when unset. */
function panelColorThemeFromSettings(settings) {
    if (!Array.isArray(settings)) return null;
    const row = settings.find((r) => r && r.key === PANEL_COLOR_THEME_SETTING);
    if (!row || row.value === undefined || row.value === null) return null;
    const value = String(row.value).replace(/^"(.*)"$/, '$1');
    return value === 'classic' || value === 'america250' ? value : null;
}

/** Paint a theme on this webview and refresh its pre-paint cache.
 * Returns true when the painted theme actually changed. */
function applyPanelColorTheme(theme) {
    const wantA250 = theme !== 'classic';
    const root = document.documentElement;
    const changed = root.classList.contains('theme-america250') !== wantA250;
    root.classList.toggle('theme-america250', wantA250);
    try {
        localStorage.setItem(PANEL_COLOR_THEME_KEY, wantA250 ? 'america250' : 'classic');
    } catch (e) {
        /* no storage — only the next pre-paint loses out */
    }
    return changed;
}

/** Plan badge text: the plan name the server resolved (org.plan.label, for
 * example "Ultra", "Max", "Team"), else the capitalized subscription type of
 * a payload from an older server, else ''. */
function planLabel(org) {
    const plan = org && org.plan;
    let label = plan && typeof plan.label === 'string' ? plan.label.trim() : '';
    if (!label) {
        const sub = String((org && org.subscription_type) || '').trim();
        label = sub ? sub.charAt(0).toUpperCase() + sub.slice(1) : '';
    }
    if (!label) return '';
    return label + (typeof planOfferSuffix === 'function' ? planOfferSuffix(org) : '');
}

/** Short data-freshness label from usage_cached_at (unix seconds): now/5m/2h/3d. */
function freshnessLabel(org) {
    const ts = org.usage_cached_at;
    if (!ts) return '';
    const secs = Math.floor(Date.now() / 1000) - ts;
    if (secs < 60) return 'now';
    if (secs < 3600) return Math.floor(secs / 60) + 'm';
    if (secs < 86400) return Math.floor(secs / 3600) + 'h';
    return Math.floor(secs / 86400) + 'd';
}

/** Countdown to the next scheduled refresh (unix seconds): "next 4m" / "next 45s"
 * / "refreshing…" once due. */
function formatCountdown(nextAt) {
    if (!nextAt) return '';
    const secs = Math.round(nextAt - Date.now() / 1000);
    if (secs <= 0) return 'refreshing…';
    if (secs < 60) return 'next ' + secs + 's';
    return 'next ' + Math.floor(secs / 60) + 'm';
}

/** The compact usage bars for an account/org: 5h + 7d, plus the per-model cap
 * (e.g. Fable) whenever the account reports one — shown at any level, so every
 * account's model usage is visible. Accounts with no per-model cap in their
 * payload get just the two window bars. The window key reads the plan's window
 * state and length (org.windows): a plan with no 5-hour window reads "none". */
function orgBarsHtml(org) {
    // A provider with no usage reader: one line, no empty bars.
    if (typeof providerHasUsage === 'function' && !providerHasUsage(org)) {
        return renderNoUsageNote(org, true);
    }
    let html =
        renderUsageBar(org.cached_usage_5h, org.cached_5h_resets_at, windowElapsed(org, 'five_hour'), '5h', usageBarOpts(org, 'five_hour', { compact: true })) +
        renderUsageBar(org.cached_usage_7d, org.cached_7d_resets_at, windowElapsed(org, 'seven_day'), '7d', usageBarOpts(org, 'seven_day', { compact: true }));
    const bm = org.usage && org.usage.binding_model;
    if (bm) {
        html += renderModelBar(bm, { compact: true });
    }
    return html;
}

/** Trailing meta on an identity line: plan badge, active marker, freshness age,
 * active-account countdown, plus quick-control chips/buttons from panel-controls.js. */
function orgMetaHtml(org, nextRefreshAt, panelOpts) {
    const plan = planLabel(org);
    // The former plan name rides the hover ("Formerly Max 20x").
    const formerly = org.plan && org.plan.formerly ? 'Formerly ' + org.plan.formerly : '';
    const extra = typeof planOfferTitle === 'function' ? planOfferTitle(org) : [];
    const planTitleText = [formerly].concat(extra).filter(Boolean).join('. ');
    const planTitle = planTitleText ? ` title="${escapeHtml(planTitleText)}"` : '';
    const planHtml = plan ? `<span class="plan-badge"${planTitle}>${escapeHtml(plan)}</span>` : '';
    const claude = (org.provider || 'claude') === 'claude';
    const activeHtml = org.isActive
        ? `<span class="active-badge" title="${claude ? 'Active in Claude Code' : 'Active CLI login'}">active</span>`
        : '';
    // The provider's own "usage blocked" verdict (a spend limit can block
    // below 100%, so the bars alone do not show it). Same text as the
    // dashboard badge; the short label fits the panel row.
    const block = typeof usageBlockText === 'function' ? usageBlockText(org) : null;
    const blockHtml = block
        ? `<span class="block-badge" title="${escapeHtml(block.title)}">blocked</span>`
        : '';
    const age = freshnessLabel(org);
    const ageHtml = age
        ? `<span class="acct-age" title="Usage updated ${escapeHtml(age)} ago">${escapeHtml(age)}</span>`
        : '';
    let nextHtml = '';
    if (claude && org.isActive && nextRefreshAt) {
        nextHtml =
            `<span class="next-refresh" data-next-at="${nextRefreshAt}"` +
            ` title="Next automatic usage refresh">${escapeHtml(formatCountdown(nextRefreshAt))}</span>`;
    }
    const meta = panelOpts && panelOpts.metaById && org.id != null ? panelOpts.metaById.get(org.id) : null;
    const mergedOrg = meta ? Object.assign({}, org, {
        needs_reauth: meta.needs_reauth,
        live_session_count: meta.live_session_count,
        is_active_account: org.isActive ?? meta.is_active_account,
    }) : org;
    const actionsHtml = typeof renderPanelAccountActions === 'function'
        ? renderPanelAccountActions(mergedOrg, !!(panelOpts && panelOpts.remoteLocked))
        : '';
    return `${planHtml}${activeHtml}${blockHtml}<span class="meta-spacer"></span>${ageHtml}${nextHtml}${actionsHtml}`;
}

/** Single-org login → one compact identity line (email-primary) + bars. */
function buildSingleAccountHtml(group, nextRefreshAt, panelOpts) {
    const org = group.orgs[0];
    // Show a real org name inline; "Personal" is implied by a lone account, omit it.
    const orgTag =
        org.orgLabel && org.orgLabel !== 'Personal'
            ? `<span class="org-tag" title="${escapeHtml(org.orgLabel)}">${escapeHtml(org.orgLabel)}</span>`
            : '';
    const provider = org.provider || 'claude';
    return `
        <section class="acct provider-${provider}${org.isActive ? ' is-active' : ''}" data-account-id="${org.id}">
            <div class="acct-head">
                ${providerBadge(provider)}
                <span class="acct-email" title="${escapeHtml(group.email)}">${escapeHtml(group.email)}</span>
                ${orgTag}
                ${orgMetaHtml(org, nextRefreshAt, panelOpts)}
            </div>
            <div class="org-bars">${orgBarsHtml(org)}</div>
        </section>`;
}

/** Multi-org login → email header (+ "N orgs" chip + rail) and per-org rows. */
function buildMultiOrgLoginHtml(group, nextRefreshAt, panelOpts) {
    const rows = group.orgs
        .map(
            (org) => `
            <div class="org-row provider-${org.provider || 'claude'}${org.isActive ? ' is-active' : ''}" data-account-id="${org.id}">
                <div class="org-row-head">
                    ${providerBadge(org.provider || 'claude')}
                    <span class="org-name" title="${escapeHtml(org.orgLabel)}">${escapeHtml(org.orgLabel)}</span>
                    ${orgMetaHtml(org, nextRefreshAt, panelOpts)}
                </div>
                <div class="org-bars">${orgBarsHtml(org)}</div>
            </div>`
        )
        .join('');
    return `
        <section class="login-group has-rail${group.hasActive ? ' has-active' : ''}">
            <header class="login-header">
                <span class="login-name" title="${escapeHtml(group.email)}">${escapeHtml(group.email)}</span>
                <span class="org-chip">${group.orgCount} orgs</span>
            </header>
            <div class="org-rows">${rows}</div>
        </section>`;
}

/** One login group — collapsed when single-org, header+rail when multi-org. */
function buildLoginGroupHtml(group, nextRefreshAt, panelOpts) {
    return group.orgCount > 1
        ? buildMultiOrgLoginHtml(group, nextRefreshAt, panelOpts)
        : buildSingleAccountHtml(group, nextRefreshAt, panelOpts);
}

/** Full panel body from grouped accounts (empty state when none). nextRefreshAt
 * is the active account's next scheduled refresh (unix seconds) or null. */
function buildPanelHtml(groups, nextRefreshAt, panelOpts) {
    if (!groups || groups.length === 0) return panelEmptyHtml();
    return groups.map((g) => buildLoginGroupHtml(g, nextRefreshAt, panelOpts)).join('');
}

function panelEmptyHtml() {
    return `
        <div class="panel-empty">
            <div class="panel-empty-title">No accounts connected</div>
            <div class="panel-empty-sub">Add one from the dashboard to see usage here.</div>
        </div>`;
}

function panelErrorHtml(message) {
    return `
        <div class="panel-error">
            <div class="panel-error-title">Can't reach jacked</div>
            <div class="panel-error-sub">${escapeHtml(message || 'Service unavailable')}</div>
            <button id="panel-retry" class="panel-retry">Retry</button>
        </div>`;
}

/** Fetch accounts + the menu-bar summary (active id + next-refresh) + settings,
 * group, render.
 * Multiple triggers can race (interval, native reload nudge, visibilitychange) —
 * a sequence counter drops any fetch that finished after a newer one started, so
 * a slow stale response never overwrites fresher data.
 *
 * The color theme rides along on this same refresh (no extra polling): a theme
 * change made in the browser reaches the tray within one cycle. It is applied
 * BEFORE the render below, so the JS-emitted percent-label classes (usage.js
 * reads the html class at render time) come out in the new theme too — the panel
 * rebuilds its HTML on every load, so no separate re-render is needed. */
let _loadSeq = 0;
async function loadPanel(container) {
    const seq = ++_loadSeq;
    try {
        const [accounts, summary, settings] = await Promise.all([
            panelFetch('/api/auth/accounts'),
            panelFetch('/api/menubar-summary').catch(() => ({})),
            panelFetch('/api/settings').catch(() => null),
        ]);
        if (seq !== _loadSeq) return; // superseded by a newer load
        const theme = panelColorThemeFromSettings(settings);
        if (theme) applyPanelColorTheme(theme);
        const activeId =
            summary && summary.active_account_id != null ? summary.active_account_id : null;
        const nextRefreshAt =
            summary && summary.active && summary.active.next_refresh_at != null
                ? summary.active.next_refresh_at
                : null;
        const metaById = new Map(
            (summary && Array.isArray(summary.accounts) ? summary.accounts : [])
                .filter((a) => a && a.id != null)
                .map((a) => [a.id, a])
        );
        const remoteLocked = !!(summary && summary.remote_locked);
        const groups = groupAccountsByLogin(accounts, activeId);
        container.innerHTML = buildPanelHtml(groups, nextRefreshAt, { metaById, remoteLocked });
        _lastPanelLoadAt = Date.now();
        const footerEl = document.getElementById('panel-footer');
        if (footerEl && typeof renderPanelAutoSwapFooter === 'function') {
            footerEl.innerHTML = renderPanelAutoSwapFooter(summary && summary.auto_swap, remoteLocked);
            footerEl.hidden = false;
        }
        if (typeof bindPanelControlHandlers === 'function') {
            bindPanelControlHandlers(container, footerEl, () => loadPanel(container));
        }
    } catch (err) {
        if (seq !== _loadSeq) return; // superseded — don't clobber a good render
        container.innerHTML = panelErrorHtml(err && err.message ? err.message : String(err));
        const retry = document.getElementById('panel-retry');
        if (retry) retry.addEventListener('click', () => loadPanel(container));
    }
}

/** Tick the "next refresh" countdown(s) every second so it rolls down smoothly
 * between the 15s data reloads. */
function startCountdownTicker() {
    setInterval(() => {
        const els = document.querySelectorAll('[data-next-at]');
        els.forEach((el) => {
            const at = parseFloat(el.getAttribute('data-next-at'));
            if (at) el.textContent = formatCountdown(at);
        });
    }, 1000);
}

/**
 * Wire the in-panel "⋯" button to open the native actions menu (the right-click
 * equivalent), for users who don't realize they can right-click the icon. It is
 * only revealed when the WKWebView→native bridge is present, so a plain browser
 * (QA / the dashboard) never shows a button that would do nothing.
 */
function setupMenuButton() {
    const btn = document.getElementById('panel-menu-btn');
    if (!btn) return;
    const bridge =
        typeof window !== 'undefined' &&
        window.webkit &&
        window.webkit.messageHandlers &&
        window.webkit.messageHandlers.jacked;
    if (!bridge) return; // not inside the native panel — leave it hidden
    btn.hidden = false;
    btn.addEventListener('click', () => {
        try {
            window.webkit.messageHandlers.jacked.postMessage('show-menu');
        } catch (e) {
            /* bridge went away — nothing to do */
        }
    });
}

// Anthropic complains if you refresh usage more than once a minute, so the
// manual "refresh all" button is rate-limited to one use per 60s — persisted in
// localStorage so closing/reopening the popover can't bypass it.
const REFRESH_COOLDOWN_S = 60;

function _lastManualRefreshAgo() {
    try {
        const t = parseFloat(localStorage.getItem('jacked_panel_last_refresh') || '0');
        return Date.now() / 1000 - t;
    } catch (e) {
        return Infinity;
    }
}

function startRefreshCooldown(btn, secs) {
    btn.disabled = true;
    let rem = Math.ceil(secs);
    const tick = () => {
        if (rem <= 0) {
            btn.disabled = false;
            btn.title = 'Refresh all accounts now';
            return;
        }
        btn.title = 'Refreshed. Wait ' + rem + 's.';
        rem -= 1;
        setTimeout(tick, 1000);
    };
    tick();
}

async function doManualRefresh(btn) {
    if (btn.disabled) return;
    btn.disabled = true;
    btn.classList.add('spinning');
    try {
        await fetch('/api/auth/accounts/refresh-all-usage?user_initiated=true', {
            method: 'POST',
            headers: { Accept: 'application/json' },
        });
    } catch (e) {
        /* the server self-throttles (and fetch_usage caps per account); ignore */
    }
    try {
        localStorage.setItem('jacked_panel_last_refresh', String(Date.now() / 1000));
    } catch (e) {
        /* private mode / no storage — the in-memory cooldown still applies */
    }
    btn.classList.remove('spinning');
    const c = document.getElementById('panel-root');
    if (c) loadPanel(c); // pull the freshly-refreshed numbers
    startRefreshCooldown(btn, REFRESH_COOLDOWN_S);
}

/** Wire the "⟳ refresh all now" button, honoring a persisted 60s cooldown. */
function setupRefreshButton() {
    const btn = document.getElementById('panel-refresh-btn');
    if (!btn) return;
    btn.addEventListener('click', () => doManualRefresh(btn));
    const ago = _lastManualRefreshAgo();
    if (ago < REFRESH_COOLDOWN_S) startRefreshCooldown(btn, REFRESH_COOLDOWN_S - ago);
}

function startPanel() {
    const container = document.getElementById('panel-root');
    if (!container) return;
    setupMenuButton();
    setupRefreshButton();
    loadPanel(container);
    if (typeof connectPanelLiveSocket === 'function') {
        connectPanelLiveSocket(() => loadPanel(container));
    }
    setInterval(() => {
        const wsOpen = typeof isPanelSocketOpen === 'function' && isPanelSocketOpen();
        if (wsOpen && Date.now() - _lastPanelLoadAt < PANEL_WS_HEARTBEAT_MS) return;
        loadPanel(container);
    }, PANEL_REFRESH_MS);
    startCountdownTicker();
    // WKWebView suspends this page's timers while the popover/panel is
    // offscreen, so the interval alone goes stale. The native agent calls
    // __panelReload on show and whenever usage data changes in-process;
    // visibilitychange covers plain browser tabs regaining focus.
    window.__panelReload = () => loadPanel(container);
    document.addEventListener('visibilitychange', () => {
        if (!document.hidden) loadPanel(container);
    });
}

if (typeof document !== 'undefined' && document.addEventListener) {
    document.addEventListener('DOMContentLoaded', startPanel);
}

// CommonJS export for the node test harness; no-op in the browser.
if (typeof module !== 'undefined' && module.exports) {
    module.exports = {
        buildPanelHtml,
        buildLoginGroupHtml,
        buildSingleAccountHtml,
        buildMultiOrgLoginHtml,
        orgBarsHtml,
        orgMetaHtml,
        planLabel,
        freshnessLabel,
        formatCountdown,
        panelEmptyHtml,
        panelErrorHtml,
        setupMenuButton,
        setupRefreshButton,
        doManualRefresh,
        panelColorThemeFromSettings,
        applyPanelColorTheme,
        loadPanel,
    };
}
