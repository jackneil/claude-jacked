/**
 * jacked web dashboard: the parts of a decision log entry
 * The action badge and the account of a row, and its detail row: the active
 * account, the table of candidates that the check evaluated (tier, target,
 * deficit, best and wall), the fields of a credential switch, and the
 * decision flags that the entry carries. renderDecisionLogTable in
 * auto-swap.js calls decisionActionBadge, decisionAccountLabel and
 * buildDecisionDetailHtml. Load it right after auto-swap.js.
 */

// The badge of each action. A credential transaction writes two rows
// (jacked/web/credential_repository.py): credential_switch_committed and
// credential_switch_outcome. Another action is an auto-swap check.
const DECISION_BADGES = {
    swap: { label: 'swap', cls: 'bg-teal-900/50 text-teal-300' },
    manual_switch: { label: 'manual', cls: 'bg-blue-900/50 text-blue-300' },
    credential_switch_committed: { label: 'switch', cls: 'bg-green-900/50 text-green-300' },
    credential_switch_outcome: { label: 'switch result', cls: 'bg-slate-900/50 text-slate-300' },
};
const DECISION_CHECK_BADGE = { label: 'check', cls: 'bg-slate-700/50 text-slate-400' };

function decisionActionBadge(action) {
    const badge = DECISION_BADGES[action] || DECISION_CHECK_BADGE;
    return '<span class="px-1.5 py-0.5 rounded text-[10px] font-medium ' + badge.cls + '">' +
        escapeHtml(badge.label) + '</span>';
}

/**
 * The account of a row: the active account of a check, else the account
 * that the row names by id (target_id, then account_id), from the accounts
 * on the page. An id with no account on the page shows as "#<id>".
 */
function decisionAccountLabel(e) {
    const active = e.detail && typeof e.detail === 'object' ? e.detail.active : null;
    if (active) return active.label || active.email || '-';
    const id = e.target_id != null ? e.target_id : e.account_id;
    if (id == null) return '-';
    const accounts = (window.jackedState && window.jackedState.accounts) || [];
    const acct = accounts.find((a) => a.id === id);
    return acct ? (acct.display_name || acct.email || '#' + id) : '#' + id;
}

// The detail fields of a credential switch row, with their labels.
const DECISION_SWITCH_FIELDS = [
    ['operation_id', 'Operation'],
    ['credential_revision', 'Credential revision'],
    ['message', 'Message'],
];

const TIER_LABELS = {
    0: 'T0 (<24h)',
    1: 'T1 (24-48h)',
    2: 'T2 (48h-4d)',
    3: 'T3 (4-7d)',
    4: 'T?',
};

const TIER_TOOLTIPS = {
    0: 'Tier 0: 7d window expires in under 24 hours. Drain to 100%. Capacity that is not used is lost.',
    1: 'Tier 1: 7d window expires in 24-48 hours. Drive to 90% (10% buffer for last-day work).',
    2: 'Tier 2: 7d window expires in 2-4 days. Stay slightly ahead of the white bar (week-elapsed line).',
    3: 'Tier 3: 7d window expires in 4-7 days. Do not go past the white bar. Save capacity for later.',
    4: 'No 7d data, or the window already expired. Excluded from selection.',
};

// The Wall column of the candidate table (#224i): why the wall filter
// rejects a candidate. A walled departure reason (wall) shows its first
// word: "weekly critical: ..." gives "weekly", "model weekly critical: ..."
// gives "model", and the full reason is the tooltip. A candidate that cannot
// serve the model of the active account (serves_model false) shows "model".
// Else a plain "-": a row logged before these fields has neither.
const WALL_NO_MODEL_TITLE = 'This account cannot serve the model of the active account.';

function candidateWall(c) {
    if (c.wall) {
        const reason = String(c.wall);
        return { label: reason.trim().split(/[\s:]/)[0], title: reason };
    }
    if (c.serves_model === false) return { label: 'model', title: WALL_NO_MODEL_TITLE };
    return { label: '-', title: '' };
}

/** The table of the candidates that a check evaluated (tier, target, deficit, best and wall). */
function _decisionCandidatesHtml(candidates) {
    let table = '<div class="mb-2"><span class="text-slate-400">Candidates evaluated:</span></div>' +
        '<table class="w-full text-[10px] mb-2 tabular-nums"><thead><tr class="text-slate-500">' +
        '<th class="text-left pr-2">Account</th>' +
        '<th class="pr-2 text-right">5h</th>' +
        '<th class="pr-2 text-right">7d</th>' +
        '<th class="pr-2">Tier</th>' +
        '<th class="pr-2 text-right">Target</th>' +
        '<th class="pr-2 text-right">Deficit</th>' +
        '<th class="pr-2 text-center">Best</th>' +
        '<th class="pr-2">Wall</th>' +
        '</tr></thead><tbody>';

    candidates.forEach(function(c) {
        const isBest = c.is_best === true;
        const rowCls = isBest ? 'text-teal-300' : 'text-slate-400';
        const tierLabel = TIER_LABELS[c.tier] != null ? TIER_LABELS[c.tier] : '-';
        const fivehStr = c['5h'] != null ? Number(c['5h']).toFixed(1) + '%' : '-';
        const sevendStr = c['7d'] != null ? Number(c['7d']).toFixed(1) + '%' : '-';
        const targetStr = c.target_7d != null ? Number(c.target_7d).toFixed(1) + '%' : '-';
        let deficitStr = '-';
        if (c.deficit != null) {
            const deficit = Number(c.deficit);
            deficitStr = (deficit >= 0 ? '+' : '') + deficit.toFixed(1) + '%';
        }
        const bestStr = isBest ? '\u2713' : '';
        const wall = candidateWall(c);
        const wallCell = wall.title
            ? '<span title="' + escapeHtml(wall.title) + '" class="cursor-help">' + escapeHtml(wall.label) + '</span>'
            : escapeHtml(wall.label);
        table += '<tr class="' + rowCls + '">' +
            '<td class="pr-2">' + escapeHtml(c.label || c.email || '?') + '</td>' +
            '<td class="pr-2 text-right">' + escapeHtml(fivehStr) + '</td>' +
            '<td class="pr-2 text-right">' + escapeHtml(sevendStr) + '</td>' +
            '<td class="pr-2"><span title="' +
            escapeHtml(TIER_TOOLTIPS[c.tier] || '') +
            '" class="cursor-help">' + escapeHtml(tierLabel) + '</span></td>' +
            '<td class="pr-2 text-right">' + escapeHtml(targetStr) + '</td>' +
            '<td class="pr-2 text-right">' + escapeHtml(deficitStr) + '</td>' +
            '<td class="pr-2 text-center text-teal-300">' + bestStr + '</td>' +
            '<td class="pr-2">' + wallCell + '</td>' +
            '</tr>';
    });
    table += '</tbody></table>';
    return table;
}

/**
 * The fields of a credential switch row, and the decision flags that the
 * entry carries. A flag that the entry does not carry is left out.
 */
function _decisionFieldsHtml(d) {
    const parts = DECISION_SWITCH_FIELDS
        .filter(([key]) => d[key] !== undefined && d[key] !== null)
        .map(([key, label]) => '<div class="mb-1"><span class="text-slate-400">' + escapeHtml(label) +
            ':</span> ' + escapeHtml(String(d[key])) + '</div>');
    const flags = [];
    if (d.should_swap !== undefined) flags.push('should_swap=' + escapeHtml(String(d.should_swap)));
    if (d.cooldown_active !== undefined) flags.push('cooldown=' + escapeHtml(String(d.cooldown_active)));
    if (flags.length) parts.push('<div class="text-slate-500">' + flags.join(' ') + '</div>');
    return parts;
}

function buildDecisionDetailHtml(d, detailId) {
    const parts = [];

    // Active account info
    if (d.active) {
        parts.push(
            '<div class="mb-2"><span class="text-slate-400">Active:</span> ' +
            escapeHtml(d.active.label || d.active.email || '?') +
            ' <span class="text-slate-500">(5h=' +
            escapeHtml(String(d.active['5h'] != null ? d.active['5h'] : '?')) +
            '% 7d=' +
            escapeHtml(String(d.active['7d'] != null ? d.active['7d'] : '?')) +
            '%)</span></div>'
        );
    }

    // Candidates table
    if (d.candidates && d.candidates.length > 0) parts.push(_decisionCandidatesHtml(d.candidates));

    parts.push(..._decisionFieldsHtml(d));

    return '<tr id="' + escapeHtml(detailId) + '" class="hidden">' +
        '<td colspan="4" class="py-2 px-3 bg-slate-900/50 border-t border-slate-700/30">' +
        '<div class="text-[11px] font-mono">' + parts.join('') + '</div></td></tr>';
}
