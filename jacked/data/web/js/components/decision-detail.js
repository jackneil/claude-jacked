/**
 * jacked web dashboard: the detail row of a decision log entry
 * The active account, the table of candidates that the check evaluated
 * (tier, target, deficit, best and wall), and the decision flags.
 * renderDecisionLogTable in auto-swap.js calls buildDecisionDetailHtml.
 * Load it right after auto-swap.js.
 */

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
    if (d.candidates && d.candidates.length > 0) {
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

        d.candidates.forEach(function(c) {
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
        parts.push(table);
    }

    // Decision flags
    parts.push(
        '<div class="text-slate-500">should_swap=' +
        escapeHtml(String(d.should_swap)) +
        ' cooldown=' + escapeHtml(String(d.cooldown_active)) +
        '</div>'
    );

    return '<tr id="' + escapeHtml(detailId) + '" class="hidden">' +
        '<td colspan="4" class="py-2 px-3 bg-slate-900/50 border-t border-slate-700/30">' +
        '<div class="text-[11px] font-mono">' + parts.join('') + '</div></td></tr>';
}
