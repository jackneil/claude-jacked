/**
 * jacked web dashboard: Ctrl+K / Cmd+K command palette.
 *
 * Loaded after app.js. Opens and closes instantly (no animation: a palette
 * that people open hundreds of times a day must never make them wait).
 * Every label is set with textContent; account names never reach innerHTML.
 * Switching an account goes through activateAccountFromDashboard
 * (account-actions.js), the same guarded path as the Use Account button.
 */

const _PALETTE_ROUTES = [
    ['accounts', 'Go to Accounts'],
    ['analytics', 'Go to Analytics'],
    ['installations', 'Go to Installations'],
    ['logs', 'Go to Logs'],
    ['settings', 'Go to Settings'],
];
const _PROVIDER_NAMES = { claude: 'Claude', codex: 'Codex', grok: 'Grok', antigravity: 'Antigravity' };

let _paletteEl = null;
let _paletteItems = [];
let _paletteIndex = 0;
let _paletteReturnFocus = null;

function _clickWhenReady(id) {
    const now = document.getElementById(id);
    if (now) { now.click(); return; }
    if (typeof navigateTo === 'function') navigateTo('accounts');
    setTimeout(() => { const el = document.getElementById(id); if (el) el.click(); }, 250);
}

async function _paletteSwapCall(path, okText) {
    try {
        await api.post(path);
        showToast(okText, 'success');
        if (typeof refreshAndRender === 'function') await refreshAndRender();
    } catch (e) {
        showToast((e && e.message) || 'The auto-swap change failed.', 'error');
    }
}

/** Every command, in display order. Account switches come last. */
function buildPaletteCommands() {
    const cmds = _PALETTE_ROUTES.map(([route, label]) => ({
        label, hint: 'Navigate', run: () => navigateTo(route),
    }));
    cmds.push(
        { label: 'Add account', hint: 'Action', run: () => _clickWhenReady('btn-add-account') },
        { label: 'Refresh all usage', hint: 'Action', run: () => _clickWhenReady('btn-refresh-all-usage') },
        { label: 'Pause auto-swap for 30 minutes', hint: 'Auto-swap', run: () => _paletteSwapCall('/api/settings/swap-pause?minutes=30', 'Auto-swap paused for 30 minutes') },
        { label: 'Resume auto-swap', hint: 'Auto-swap', run: () => _paletteSwapCall('/api/settings/swap-resume', 'Auto-swap resumed') },
        { label: 'Open quick panel', hint: 'Window', run: () => window.open('/panel', '_blank', 'noopener') },
    );
    const st = window.jackedState || {};
    if (st.credentialActivationAllowed !== false && typeof activateAccountFromDashboard === 'function') {
        (st.accounts || []).forEach((a) => {
            // The accounts whose card shows Use Account (accounts.js
            // renderActionButtons): enabled, and not the account Claude Code uses now.
            if (!a || a.is_deleted || !a.is_active || a.id == null) return;
            if (st.activeCredentialAccountId === a.id) return;
            const name = a.display_name || a.email || `account ${a.id}`;
            const provider = _PROVIDER_NAMES[String(a.provider || 'claude').toLowerCase()] || 'Claude';
            cmds.push({
                label: `Use ${name}`, hint: provider,
                run: () => activateAccountFromDashboard(String(a.id), a.email || name, null),
            });
        });
    }
    return cmds;
}

/** Commands whose label contains every word of the query (case-insensitive). */
function filterPaletteCommands(cmds, query) {
    const words = String(query || '').toLowerCase().split(/\s+/).filter(Boolean);
    if (!words.length) return cmds;
    return cmds.filter((c) => {
        const hay = (c.label + ' ' + (c.hint || '')).toLowerCase();
        return words.every((w) => hay.includes(w));
    });
}

function _renderPaletteList(list, query) {
    _paletteItems = filterPaletteCommands(buildPaletteCommands(), query);
    if (_paletteIndex >= _paletteItems.length) _paletteIndex = Math.max(0, _paletteItems.length - 1);
    list.textContent = '';
    if (!_paletteItems.length) {
        const empty = document.createElement('div');
        empty.className = 'px-4 py-6 text-center text-sm text-slate-500';
        empty.textContent = 'No matching command';
        list.appendChild(empty);
        return;
    }
    _paletteItems.forEach((cmd, i) => {
        const row = document.createElement('button');
        row.type = 'button';
        row.setAttribute('role', 'option');
        row.setAttribute('aria-selected', i === _paletteIndex ? 'true' : 'false');
        row.className = 'w-full flex items-center justify-between gap-3 px-4 py-2 text-left text-sm rounded-md '
            + (i === _paletteIndex ? 'bg-blue-600/25 text-white' : 'text-slate-300 hover:bg-slate-700/60');
        const label = document.createElement('span');
        label.className = 'truncate';
        label.textContent = cmd.label;
        const hint = document.createElement('span');
        hint.className = 'shrink-0 text-xs text-slate-500';
        hint.textContent = cmd.hint || '';
        row.appendChild(label);
        row.appendChild(hint);
        row.addEventListener('mouseenter', () => { _paletteIndex = i; _syncPaletteSelection(list); });
        row.addEventListener('click', () => runPaletteCommand(i));
        list.appendChild(row);
    });
}

function _syncPaletteSelection(list) {
    Array.from(list.children).forEach((row, i) => {
        if (!row.setAttribute) return;
        const on = i === _paletteIndex;
        row.setAttribute('aria-selected', on ? 'true' : 'false');
        if (row.classList) {
            row.classList.toggle('bg-blue-600/25', on);
            row.classList.toggle('text-white', on);
            row.classList.toggle('text-slate-300', !on);
        }
        if (on && row.scrollIntoView) row.scrollIntoView({ block: 'nearest' });
    });
}

function runPaletteCommand(i) {
    const cmd = _paletteItems[i];
    closeCommandPalette();
    if (cmd) cmd.run();
}

function closeCommandPalette() {
    if (!_paletteEl) return;
    _paletteEl.remove();
    _paletteEl = null;
    if (_paletteReturnFocus && _paletteReturnFocus.focus) _paletteReturnFocus.focus();
    _paletteReturnFocus = null;
}

function openCommandPalette() {
    if (_paletteEl) { closeCommandPalette(); return; }
    _paletteReturnFocus = document.activeElement;
    _paletteIndex = 0;
    const overlay = document.createElement('div');
    overlay.id = 'command-palette';
    overlay.className = 'fixed inset-0 z-[60] flex items-start justify-center bg-black/50 pt-[12vh] px-4';
    overlay.addEventListener('mousedown', (e) => { if (e.target === overlay) closeCommandPalette(); });
    const dialog = document.createElement('div');
    dialog.setAttribute('role', 'dialog');
    dialog.setAttribute('aria-modal', 'true');
    dialog.setAttribute('aria-label', 'Command palette');
    dialog.className = 'w-full max-w-lg overflow-hidden rounded-xl border border-slate-600 bg-slate-800 shadow-2xl';
    const input = document.createElement('input');
    input.type = 'text';
    input.placeholder = 'Type a command or an account name';
    input.setAttribute('aria-label', 'Search commands');
    input.className = 'w-full border-b border-slate-700 bg-transparent px-4 py-3 text-sm text-white placeholder-slate-500 focus:outline-none';
    const list = document.createElement('div');
    list.setAttribute('role', 'listbox');
    list.className = 'max-h-80 overflow-y-auto p-1.5';
    input.addEventListener('input', () => { _paletteIndex = 0; _renderPaletteList(list, input.value); });
    input.addEventListener('keydown', (e) => {
        if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
            e.preventDefault();
            if (!_paletteItems.length) return;
            const step = e.key === 'ArrowDown' ? 1 : -1;
            _paletteIndex = (_paletteIndex + step + _paletteItems.length) % _paletteItems.length;
            _syncPaletteSelection(list);
        } else if (e.key === 'Enter') {
            e.preventDefault();
            runPaletteCommand(_paletteIndex);
        } else if (e.key === 'Escape') {
            e.preventDefault();
            closeCommandPalette();
        }
    });
    dialog.appendChild(input);
    dialog.appendChild(list);
    overlay.appendChild(dialog);
    document.body.appendChild(overlay);
    _paletteEl = overlay;
    _renderPaletteList(list, '');
    input.focus();
}

function _onPaletteHotkey(e) {
    if (!(e.ctrlKey || e.metaKey) || e.altKey || e.shiftKey) return;
    if (String(e.key || '').toLowerCase() !== 'k') return;
    e.preventDefault();
    openCommandPalette();
}

function _mountPaletteTrigger() {
    const refresh = document.getElementById('btn-refresh-all');
    if (!refresh || document.getElementById('btn-command-palette')) return;
    const btn = document.createElement('button');
    btn.id = 'btn-command-palette';
    btn.type = 'button';
    btn.className = 'mb-2 w-full flex items-center justify-between gap-2 px-3 py-2 text-xs text-slate-400 hover:text-white hover:bg-slate-700 rounded border border-slate-700 transition-colors active:scale-[0.96]';
    const label = document.createElement('span');
    label.textContent = 'Search';
    const kbd = document.createElement('kbd');
    kbd.className = 'font-mono text-[10px] text-slate-500';
    kbd.textContent = /Mac|iPhone|iPad/.test(navigator.platform || '') ? 'Cmd K' : 'Ctrl K';
    btn.appendChild(label);
    btn.appendChild(kbd);
    btn.addEventListener('click', openCommandPalette);
    refresh.parentNode.insertBefore(btn, refresh);
}

if (typeof document !== 'undefined' && document.addEventListener) {
    document.addEventListener('keydown', _onPaletteHotkey);
    document.addEventListener('DOMContentLoaded', _mountPaletteTrigger);
}

if (typeof module !== 'undefined' && module.exports) {
    module.exports = { buildPaletteCommands, filterPaletteCommands, openCommandPalette, closeCommandPalette, runPaletteCommand };
}
