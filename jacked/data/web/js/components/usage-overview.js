/**
 * jacked web dashboard — token usage overview tab
 *
 * Diagnosis-first view: health banner, anomaly flags, project breakdown.
 * Exports: renderUsageOverview(container), and the helpers the sessions and
 * trends tabs share: _usagePct, _usageTokens, _decodeProjectName
 * (index.html loads this file before them).
 */

async function renderUsageOverview(container) {
    // 1. Check scan status first
    try {
        const status = await api.get('/api/analytics/usage-scan-status');
        if (!status.ready) {
            container.innerHTML = _renderScanProgress(status);
            return;
        }
    } catch (e) {
        container.innerHTML = _renderScanProgress({ status: 'scanning' });
        return;
    }

    // 2. Fetch overview data
    const [overviewResp, flagsResp] = await Promise.all([
        api.get('/api/analytics/usage-overview?days=1').catch(() => null),
        api.get('/api/analytics/usage-flags').catch(() => null),
    ]);

    const overview = overviewResp?.overview || {};
    const flags = flagsResp?.flags || [];

    // 3. Render
    container.innerHTML = `
        <div class="usage-top">
            ${_renderHealthBanner(overview)}
            ${_renderTodaySummary(overview)}
        </div>
        ${_renderFlags(flags)}
        ${_renderProjectBreakdown(overview.project_breakdown || [])}
    `;

    // Bind flag dismiss/snooze buttons
    _bindFlagActions();
}

// --- Health Banner ---

function _renderHealthBanner(overview) {
    const totalTokens = overview.total_tokens || 0;
    // Round once and grade the shown number, so "90%" never sits beside a B
    const cacheRatio = Math.round(_usagePct(overview.cache_hit_ratio));
    // No usage is not a failing cache: a quiet day (or a failed fetch) gets a neutral card, not a red F
    const grade = totalTokens === 0 ? '-' : cacheRatio >= 90 ? 'A' : cacheRatio >= 80 ? 'B' : cacheRatio >= 70 ? 'C' : cacheRatio >= 50 ? 'D' : 'F';
    const tone = grade === '-' ? 'none' : 'AB'.includes(grade) ? 'good' : grade === 'C' ? 'fair' : 'poor';
    const gradeColor = { none: 'text-slate-400', good: 'text-teal-400', fair: 'text-yellow-400', poor: 'text-red-400' }[tone];
    const bgColor = {
        none: 'bg-slate-800/30 border-slate-700',
        good: 'bg-teal-900/30 border-teal-800',
        fair: 'bg-yellow-900/30 border-yellow-800',
        poor: 'bg-red-900/30 border-red-800',
    }[tone];
    const headline = grade === '-'
        ? 'No usage in the last 24 hours'
        : `Cache health: <span class="tabular-nums">${cacheRatio}%</span> hit rate`;
    const costStr = '$' + (overview.total_cost_usd || 0).toFixed(2);

    return `
        <div class="usage-health ${bgColor} border rounded-lg">
            <div class="usage-section-label">Last 24 hours</div>
            <div class="usage-health-body flex items-center gap-4">
                <div class="usage-grade ${gradeColor}" role="img" aria-label="Cache health grade ${grade === '-' ? 'none' : grade}">${grade}</div>
                <div class="min-w-0 flex-1">
                    <div class="text-lg font-semibold text-slate-100">${headline}</div>
                    <div class="text-sm text-slate-400 text-pretty"><span class="tabular-nums">${_usageTokens(totalTokens)}</span> tokens &middot; <span class="tabular-nums">${costStr}</span> estimated &middot; <span class="tabular-nums">${overview.session_count || 0}</span> sessions</div>
                </div>
                <div id="usage-live-pulse"></div>
            </div>
        </div>`;
}

// --- Flags Section ---

function _renderFlags(flags) {
    if (!flags || flags.length === 0) {
        return '<div class="text-sm text-slate-500 mb-4 p-3 bg-slate-800/30 rounded-lg">No anomalies detected. Usage looks healthy.</div>';
    }

    const flagHtml = flags.map(f => {
        const critical = f.severity === 'critical';
        const dotClass = critical ? 'usage-dot is-critical' : 'usage-dot is-warning';
        return `
            <div class="usage-flag-row" role="row">
                <span role="cell"><span class="${dotClass}" role="img" aria-label="${critical ? 'Critical' : 'Warning'}"></span></span>
                <span class="text-sm text-slate-200 min-w-0" role="cell">${escapeHtml(f.message)}</span>
                <span role="cell"><span class="usage-chip">${escapeHtml(f.flag_type || '')}</span></span>
                <span class="text-sm text-slate-400 tabular-nums" role="cell">${_usageTimeAgo(f.created_at)}</span>
                <span class="usage-flag-actions" role="cell">
                    <button class="usage-btn" data-dismiss-flag="${escapeHtml(String(f.id))}">dismiss</button>
                    <button class="usage-btn" data-snooze-flag="${escapeHtml(f.flag_type || '')}">snooze 24h</button>
                </span>
            </div>`;
    }).join('');

    return `
        <div class="mb-4">
            <div class="usage-section-label">Flags <span class="usage-count">${flags.length}</span></div>
            <div class="usage-flags" role="table">
                <div class="usage-flag-row usage-flag-head" role="row">
                    <span role="columnheader">Severity</span><span role="columnheader">Flagged issue</span><span role="columnheader">Category</span><span role="columnheader">Occurred</span><span class="usage-flag-actions" role="columnheader">Actions</span>
                </div>
                ${flagHtml}
            </div>
        </div>`;
}

// --- Project Breakdown ---

function _renderProjectBreakdown(projects) {
    if (!projects || projects.length === 0) return '';

    // project_breakdown carries cost, sessions and messages per project (no tokens)
    const sorted = [...projects].sort((a, b) => (b.cost_usd || 0) - (a.cost_usd || 0));
    const maxCost = Math.max(...sorted.map(p => p.cost_usd || 0));

    const rows = sorted.map(p => {
        const name = _decodeProjectName(p.project_hash);
        const cost = p.cost_usd || 0;
        const pct = maxCost > 0 ? (cost / maxCost * 100) : 0;

        return `
            <div class="grid grid-cols-[2fr_1fr_1fr_0.5fr] gap-2 py-2 px-3 border-t border-slate-700/30 items-center">
                <span class="text-sm text-slate-200 truncate">${escapeHtml(name)}</span>
                <span class="text-xs text-slate-400 text-right tabular-nums">$${cost.toFixed(2)}</span>
                <div class="h-1.5 bg-slate-700 rounded-full overflow-hidden">
                    <div class="h-full bg-teal-500 rounded-full" style="width:${pct}%"></div>
                </div>
                <span class="text-xs text-slate-400 text-right tabular-nums">${p.messages || 0}</span>
            </div>`;
    }).join('');

    return `
        <div class="mb-4">
            <div class="usage-section-label">By project (last 24 hours)</div>
            <div class="bg-slate-800/30 rounded-lg overflow-hidden">
                <div class="grid grid-cols-[2fr_1fr_1fr_0.5fr] gap-2 py-1.5 px-3 text-xs text-slate-500">
                    <span>Project</span><span class="text-right">Cost</span><span></span><span class="text-right">Messages</span>
                </div>
                ${rows}
            </div>
        </div>`;
}

// --- Today Summary (simple stats row) ---

function _renderTodaySummary(overview) {
    const input = overview.total_input_tokens || 0;
    const output = overview.total_output_tokens || 0;
    const cacheRead = overview.total_cache_read_tokens || 0;
    const cacheCreate = overview.total_cache_create_tokens || 0;

    const tile = (label, value) => `
            <div class="usage-total">
                <div class="usage-section-label">${label}</div>
                <div class="text-xl font-semibold text-slate-100 tabular-nums">${_usageTokens(value)}</div>
            </div>`;

    return `
        <div class="usage-totals">
            <div class="usage-section-label">Token totals (last 24 hours)</div>
            <div class="grid grid-cols-2 gap-3">
                ${tile('Input tokens', input)}
                ${tile('Output tokens', output)}
                ${tile('Cache read', cacheRead)}
                ${tile('Cache create', cacheCreate)}
            </div>
        </div>`;
}

// --- Helpers ---

function _decodeProjectName(hash) {
    if (!hash) return 'Unknown';
    // Split, drop empty parts and a Windows drive letter ("C--Github-x" is
    // C:\Github\x), skip common prefixes, take the last 2-3 segments
    const segments = hash.split('-').filter(Boolean);
    if (segments.length > 1 && /^[A-Za-z]$/.test(segments[0])) segments.shift();
    const skip = new Set(['users', 'home', 'documents', 'desktop', 'github', 'repos', 'projects', 'code', 'dev', 'src', 'conductor', 'workspaces']);
    let start = 0;
    for (let i = 0; i < segments.length; i++) {
        if (skip.has(segments[i].toLowerCase())) start = i + 1;
        else break;
    }
    // Also skip username (segment after 'users')
    const meaningful = segments.slice(Math.max(start, segments.length - 3));
    return meaningful.join('-') || hash.slice(0, 20);
}

// Every analytics endpoint sends cache_hit_ratio as a 0-1 fraction; this is
// the one place it becomes a percent for display.
function _usagePct(ratio) {
    return (Number(ratio) || 0) * 100;
}

// Token counts for every usage page: 1.3B, 412.0M, 96K, 750
function _usageTokens(n) {
    n = Number(n) || 0;
    if (n >= 1e9) return (n / 1e9).toFixed(1) + 'B';
    if (n >= 1e6) return (n / 1e6).toFixed(1) + 'M';
    if (n >= 1e3) return (n / 1e3).toFixed(0) + 'K';
    return String(n);
}

function _usageTimeAgo(isoStr) {
    if (!isoStr) return '';
    const diff = Math.floor((Date.now() - new Date(isoStr).getTime()) / 1000);
    if (diff < 60) return 'just now';
    if (diff < 3600) return Math.floor(diff / 60) + 'm ago';
    if (diff < 86400) return Math.floor(diff / 3600) + 'h ago';
    return Math.floor(diff / 86400) + 'd ago';
}

function _renderScanProgress(status) {
    const pct = status.projects_total > 0 ? Math.round((status.projects_scanned || 0) / status.projects_total * 100) : 0;
    const projectInfo = status.current_project ? '<p class="text-slate-600 text-xs mt-1">' + escapeHtml(_decodeProjectName(status.current_project)) + '</p>' : '';
    const progressBar = status.projects_total > 0
        ? '<div class="w-48 h-1 bg-slate-700 rounded-full mt-3"><div class="h-full bg-teal-500 rounded-full transition-[width]" style="width:' + pct + '%"></div></div>'
        : '';

    return '<div class="flex flex-col items-center justify-center py-16">'
        + '<div class="spinner w-8 h-8 mb-4"></div>'
        + '<p class="text-slate-300 text-sm mb-1">Scanning your Claude Code history...</p>'
        + '<p class="text-slate-500 text-xs">' + (status.projects_scanned || 0) + ' / ' + (status.projects_total || '?') + ' projects &middot; ' + (status.messages_parsed || 0).toLocaleString() + ' messages</p>'
        + projectInfo
        + progressBar
        + '</div>';
}

// --- WebSocket update handlers ---

function updateAnalyticsScanProgress(data) {
    const container = document.getElementById('usage-tab-content');
    if (container) container.innerHTML = _renderScanProgress(data);
}

function onAnalyticsScanComplete() {
    const container = document.getElementById('usage-tab-content');
    if (container && typeof renderUsageOverview === 'function') renderUsageOverview(container);
}

// Debounce live updates — prevent rapid-fire API calls during active sessions
let _liveUpdateTimer = null;
function onAnalyticsLiveUpdate(data) {
    if (_liveUpdateTimer) clearTimeout(_liveUpdateTimer);
    _liveUpdateTimer = setTimeout(() => {
        const container = document.getElementById('usage-tab-content');
        const tab = localStorage.getItem('jacked_usage_tab') || 'overview';
        if (container && tab === 'overview' && typeof renderUsageOverview === 'function') {
            renderUsageOverview(container);
        }
    }, 3000);  // 3-second debounce
}

function onAnalyticsFlagRaised(flag) { onAnalyticsLiveUpdate(); }
function onAnalyticsFlagResolved(data) { onAnalyticsLiveUpdate(); }

function _bindFlagActions() {
    document.querySelectorAll('[data-dismiss-flag]').forEach(btn => {
        btn.addEventListener('click', async () => {
            const flagId = encodeURIComponent(btn.dataset.dismissFlag);
            await api.post('/api/analytics/usage-flag-dismiss/' + flagId).catch(() => null);
            const container = document.getElementById('usage-tab-content');
            if (container) renderUsageOverview(container);
        });
    });
    document.querySelectorAll('[data-snooze-flag]').forEach(btn => {
        btn.addEventListener('click', async () => {
            const flagType = encodeURIComponent(btn.dataset.snoozeFlag);
            await api.post('/api/analytics/usage-flag-snooze/' + flagType + '?hours=24').catch(() => null);
            const container = document.getElementById('usage-tab-content');
            if (container) renderUsageOverview(container);
        });
    });
}
