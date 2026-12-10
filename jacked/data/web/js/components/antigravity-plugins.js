/**
 * jacked - Antigravity plugins & PasserJack coexistence panel (Settings > Plugins).
 */

function renderPasserJackBanner(pj) {
    if (!pj || !pj.hooks_present) {
        return `
            <div class="text-xs text-slate-400 bg-slate-800/50 border border-slate-700/50 rounded-lg px-3 py-2 mb-3">
                PasserJack hooks not detected in <code class="text-slate-300">~/.gemini/config/hooks.json</code>.
            </div>
        `;
    }
    const events = (pj.hooks_events || []).join(', ') || 'configured';
    const stateLabel = pj.hooks_enabled ? 'active' : 'disabled';
    return `
        <div class="flex items-center justify-between bg-slate-800/60 border border-slate-700 rounded-lg px-3 py-2 mb-3">
            <div class="text-xs text-slate-200">
                <span class="font-medium text-cyan-400">PasserJack hooks ${escapeHtml(stateLabel)}</span>
                <span class="text-slate-400 ml-2">(${escapeHtml(events)})</span>
            </div>
            <span class="text-[10px] px-1.5 py-0.5 rounded bg-slate-700 text-slate-300">~/.gemini/config/hooks.json</span>
        </div>
    `;
}

function renderAntigravityPluginCard(p) {
    const desc = p.description ? `<p class="text-xs text-slate-400 mt-1 line-clamp-2">${escapeHtml(p.description)}</p>` : '';
    return `
        <div class="feature-card ${p.enabled ? '' : 'disabled'}">
            <div class="flex items-start justify-between gap-3">
                <div class="min-w-0 flex-1">
                    <span class="text-sm font-medium text-white">${escapeHtml(p.name || p.id)}</span>
                    <span class="text-[10px] px-1.5 py-0.5 rounded bg-slate-700 text-slate-400 ml-2">${escapeHtml(p.id)}</span>
                    ${desc}
                </div>
                <label class="toggle-switch agy-plugin-toggle" data-plugin="${escapeHtml(p.id)}">
                    <input type="checkbox" ${p.enabled ? 'checked' : ''}>
                    <span class="toggle-slider"></span>
                </label>
            </div>
        </div>
    `;
}

async function renderAntigravityPluginsSection(container) {
    if (!container) return;
    container.innerHTML = `<div class="text-xs text-slate-500 py-2">Loading Antigravity plugins...</div>`;
    try {
        const data = await api.get('/api/antigravity/plugins');
        const plugins = (data && data.plugins) || [];
        const pj = (data && data.passerjack) || {};
        const cardsHtml = plugins.length
            ? `<div class="grid grid-cols-1 md:grid-cols-2 gap-3">${plugins.map(renderAntigravityPluginCard).join('')}</div>`
            : `<div class="text-xs text-slate-500 bg-slate-800/50 border border-slate-700/50 rounded-lg px-3 py-4 text-center">No Antigravity plugins found under ~/.gemini/config/plugins/.</div>`;

        container.innerHTML = `
            <div class="border-t border-slate-700/60 pt-5 mt-2">
                <div class="flex items-center justify-between gap-3 mb-3">
                    <div>
                        <h3 class="text-sm font-semibold text-white">Antigravity Plugins</h3>
                        <p class="text-xs text-slate-500">Installed in <code class="text-slate-300">~/.gemini/config/plugins/</code>. Jacked manages only its own hook key and keeps PasserJack intact.</p>
                    </div>
                    <button id="btn-agy-import-claude-plugins" class="px-3 py-1.5 text-xs font-medium bg-blue-600 hover:bg-blue-500 text-white rounded transition active:scale-[0.96]">
                        Import Claude Plugins
                    </button>
                </div>
                ${renderPasserJackBanner(pj)}
                ${cardsHtml}
            </div>
        `;

        container.querySelectorAll('.agy-plugin-toggle[data-plugin]').forEach(toggle => {
            const input = toggle.querySelector('input');
            if (!input) return;
            input.addEventListener('change', async () => {
                const name = toggle.dataset.plugin;
                const enabled = input.checked;
                input.disabled = true;
                try {
                    await api.post(`/api/antigravity/plugins/${encodeURIComponent(name)}/toggle`, { enabled });
                    showToast(`${name} ${enabled ? 'enabled' : 'disabled'} in Antigravity`, 'success');
                    await renderAntigravityPluginsSection(container);
                } catch (err) {
                    input.checked = !enabled;
                    showToast((err && err.message) || 'Plugin toggle failed', 'error');
                } finally {
                    input.disabled = false;
                }
            });
        });

        const importBtn = container.querySelector('#btn-agy-import-claude-plugins');
        if (importBtn) {
            importBtn.addEventListener('click', async () => {
                importBtn.disabled = true;
                try {
                    await api.post('/api/antigravity/plugins/import-claude');
                    showToast('Imported compatible Claude plugins into Antigravity', 'success');
                    await renderAntigravityPluginsSection(container);
                } catch (err) {
                    showToast((err && err.message) || 'Plugin import failed', 'error');
                } finally {
                    importBtn.disabled = false;
                }
            });
        }
    } catch (err) {
        container.innerHTML = `<div class="text-xs text-red-400 py-2">Failed to inspect Antigravity plugins: ${escapeHtml((err && err.message) || 'unknown error')}</div>`;
    }
}

if (typeof module !== 'undefined' && module.exports) {
    module.exports = {
        renderPasserJackBanner,
        renderAntigravityPluginCard,
        renderAntigravityPluginsSection,
    };
}
