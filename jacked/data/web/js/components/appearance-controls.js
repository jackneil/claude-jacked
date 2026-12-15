/**
 * jacked web dashboard: Settings > Appearance overlay controls.
 *
 * Loaded after settings.js; renderAppearanceTab() calls
 * renderOverlayAppearanceSection(container) after it draws the color theme
 * picker. Adds the menu-bar pill glance mode (active account, worst account,
 * or icon only) and the desktop Mini-HUD and corner alert switches. Each
 * change saves at once (PUT /api/settings/<key>); the server validates it
 * and pushes settings_updated to the tray, the overlays and /panel.
 */

const _PILL_MODE_OPTIONS = [
    ['active', 'Active account', 'Shows the usage of the account you work in now.'],
    ['worst', 'Worst account', 'Shows the account closest to its limit.'],
    ['icon', 'Icon only', 'Only the colored mark. Hover or click it for numbers.'],
];
const _OVERLAY_TOGGLES = [
    ['desktop_overlay_enabled', 'Floating Mini-HUD', 'A small always-on-top usage pill on Windows. Ctrl+Alt+Shift+J opens its quick controls.'],
    ['desktop_alerts_enabled', 'Corner alerts', 'Short 4 second notices for auto-swaps, stalls and exhausted accounts. They never take focus.'],
];

function _overlayStateFromSummary(summary) {
    const s = summary || {};
    return {
        menubar_pill_mode: ['active', 'worst', 'icon'].includes(s.pill_mode) ? s.pill_mode : 'active',
        desktop_overlay_enabled: s.overlay_enabled !== false,
        desktop_alerts_enabled: s.alerts_enabled !== false,
    };
}

function _overlaySectionHtml(state) {
    const modes = _PILL_MODE_OPTIONS.map(([value, title, desc]) => {
        const on = state.menubar_pill_mode === value;
        return `<button type="button" class="overlay-pill-mode feature-card text-left w-full ${on ? 'ring-2 ring-blue-500 border-blue-500' : ''}" data-pill-mode="${value}" aria-pressed="${on}">
                <div class="flex items-center gap-2"><span class="text-sm font-medium text-white">${title}</span>${on ? '<span class="badge badge-primary">Active</span>' : ''}</div>
                <p class="text-xs text-slate-400 mt-1">${desc}</p>
            </button>`;
    }).join('');
    const toggles = _OVERLAY_TOGGLES.map(([key, title, desc]) => `
            <div class="flex items-start justify-between gap-4 py-3 border-t border-slate-700/60 first:border-t-0">
                <div class="min-w-0"><div class="text-sm font-medium text-white">${title}</div><p class="text-xs text-slate-400 mt-0.5">${desc}</p></div>
                <label class="toggle-switch shrink-0"><input type="checkbox" class="overlay-toggle" data-setting="${key}" aria-label="${title}" ${state[key] ? 'checked' : ''}><span class="toggle-slider"></span></label>
            </div>`).join('');
    return `
        <h3 class="text-sm font-semibold text-slate-200 mt-8 mb-1">Menu-bar pill</h3>
        <p class="text-xs text-slate-400 mb-3">What the tray and menu-bar pill show at a glance.</p>
        <div class="grid grid-cols-1 md:grid-cols-3 gap-3">${modes}</div>
        <h3 class="text-sm font-semibold text-slate-200 mt-8 mb-1">Desktop overlays</h3>
        <div class="bg-slate-800/60 border border-slate-700 rounded-lg px-4">${toggles}</div>`;
}

async function _saveOverlaySetting(key, value) {
    await api.put(`/api/settings/${encodeURIComponent(key)}`, { value });
}

function _bindOverlaySection(section, state) {
    section.querySelectorAll('.overlay-pill-mode').forEach((btn) => {
        btn.addEventListener('click', async () => {
            const mode = btn.dataset.pillMode;
            if (!mode || mode === state.menubar_pill_mode) return;
            const before = state.menubar_pill_mode;
            state.menubar_pill_mode = mode;
            _paintOverlaySection(section, state);
            try {
                await _saveOverlaySetting('menubar_pill_mode', mode);
                showToast('Pill mode saved', 'success');
            } catch (e) {
                state.menubar_pill_mode = before;
                _paintOverlaySection(section, state);
                showToast('Could not save the pill mode' + (e && e.message ? ': ' + e.message : ''), 'error');
            }
        });
    });
    section.querySelectorAll('.overlay-toggle').forEach((input) => {
        input.addEventListener('change', async () => {
            const key = input.dataset.setting;
            const value = !!input.checked;
            try {
                await _saveOverlaySetting(key, value);
                state[key] = value;
                showToast('Saved', 'success');
            } catch (e) {
                input.checked = !value;
                showToast('Could not save the setting' + (e && e.message ? ': ' + e.message : ''), 'error');
            }
        });
    });
}

function _paintOverlaySection(section, state) {
    section.innerHTML = _overlaySectionHtml(state);
    _bindOverlaySection(section, state);
}

/** Append the overlay controls under the color theme picker. */
function renderOverlayAppearanceSection(container) {
    if (!container) return null;
    const section = document.createElement('div');
    section.id = 'appearance-overlay-section';
    container.appendChild(section);
    const state = _overlayStateFromSummary(null);
    _paintOverlaySection(section, state);
    api.get('/api/menubar-summary').then((summary) => {
        if (section.isConnected === false) return;
        Object.assign(state, _overlayStateFromSummary(summary));
        _paintOverlaySection(section, state);
    }).catch(() => { /* defaults stay; a save still works */ });
    return section;
}

if (typeof module !== 'undefined' && module.exports) {
    module.exports = { renderOverlayAppearanceSection, _overlayStateFromSummary, _overlaySectionHtml };
}
