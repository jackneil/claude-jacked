/**
 * jacked web dashboard: the Settings tabs Agents and Commands, and their table
 *
 * One row per feature: name (a core agent has a mark), an optional model badge,
 * the description and the toggle. The words "your own copy" beside a toggle say
 * that the installed file is not the one that jacked wrote. Rows alternate
 * shades and light up on hover, so the name on the left and the toggle on the
 * right of a wide row read as one line. Rows keep data-feature-row and
 * data-display-name, which the filter and the toggle toast read, and the
 * `disabled` class for a feature that is off.
 * Needs, at render time: escapeHtml (utils.js), and from settings.js renderToggle,
 * loadFeatures, bindToggleEvents, _renderFeatureFilter and _bindFeatureFilter.
 * Exports: renderFeatureTable(items, category, opts), renderAgentsTab(container),
 * renderCommandsTab(container)
 */

function renderFeatureTable(items, category, opts = {}) {
    const nameHeader = opts.nameHeader || 'Name';
    const showModel = !!opts.showModel;
    const head = '<div class="feature-table-head" role="row">'
        + '<span role="columnheader">' + escapeHtml(nameHeader) + '</span>'
        + (showModel ? '<span role="columnheader">Model</span>' : '')
        + '<span role="columnheader">Description</span>'
        + '<span role="columnheader" class="feature-table-status">Status</span>'
        + '</div>';
    const coreMark = ' <span class="text-[10px] font-normal text-slate-400 border border-slate-600 rounded px-1 py-0.5 ml-1">core</span>';
    const ownCopy = '<span class="text-[11px] text-slate-300 whitespace-nowrap">your own copy</span>';
    const rows = items.map(it => {
        const name = it.display_name || it.name;
        const description = it.description || '';
        const badge = it.model ? '<span class="badge badge-info">' + escapeHtml(it.model) + '</span>' : '';
        return `
            <div class="feature-table-row ${it.installed ? '' : 'disabled'}" role="row" data-feature-row data-display-name="${escapeHtml(name)}">
                <span class="feature-table-name font-mono" role="cell" title="${escapeHtml(name)}">${escapeHtml(name)}${it.core ? coreMark : ''}</span>
                ${showModel ? '<span class="feature-table-model" role="cell">' + badge + '</span>' : ''}
                <p class="feature-table-desc line-clamp-2" role="cell" title="${escapeHtml(description)}">${escapeHtml(description)}</p>
                <span class="feature-table-status" role="cell">${it.own_copy ? ownCopy : ''}${renderToggle(it.name, category, it.installed, it.source_available, name)}</span>
            </div>`;
    }).join('');
    const tableClass = showModel ? 'feature-table with-model' : 'feature-table';
    return '<div class="' + tableClass + '" role="table">' + head + rows + '</div>';
}

// --- Tab: Agents ---

async function renderAgentsTab(container) {
    container.innerHTML = `
        <div class="flex items-center justify-center py-12">
            <div class="spinner"></div>
            <span class="ml-3 text-slate-400 text-sm">Loading agents...</span>
        </div>
    `;

    try {
        const features = await loadFeatures();
        const agents = features.agents || [];

        if (agents.length === 0) {
            container.innerHTML = `<div class="text-center py-12 text-slate-500 text-sm">No agents available.</div>`;
            return;
        }

        container.innerHTML = `
            <p class="text-xs text-slate-500 mb-4 text-pretty">Specialized agents installed to <code class="text-slate-300">~/.claude/agents/</code>. The agents that jacked's own commands use are on by default, and the others are optional. Your choice stays after an upgrade.</p>
            ${_renderFeatureFilter('Filter agents...')}
            ${renderFeatureTable(agents, 'agents', { nameHeader: 'Agent', showModel: true })}
        `;

        bindToggleEvents(container);
        _bindFeatureFilter(container);
    } catch (e) {
        container.innerHTML = `
            <div class="text-center py-12">
                <div class="text-red-400 text-sm mb-3">Failed to load agents: ${escapeHtml(e.message)}</div>
                <button onclick="renderSettingsTab('agents')" class="text-xs text-blue-400 hover:text-blue-300 transition active:scale-[0.96]">Retry</button>
            </div>
        `;
    }
}

// --- Tab: Commands ---

async function renderCommandsTab(container) {
    container.innerHTML = `
        <div class="flex items-center justify-center py-12">
            <div class="spinner"></div>
            <span class="ml-3 text-slate-400 text-sm">Loading commands...</span>
        </div>
    `;

    try {
        const features = await loadFeatures();
        const commands = features.commands || [];

        if (commands.length === 0) {
            container.innerHTML = `<div class="text-center py-12 text-slate-500 text-sm">No commands available.</div>`;
            return;
        }

        container.innerHTML = `
            <p class="text-xs text-slate-500 mb-4 text-pretty">Slash commands installed to <code class="text-slate-300">~/.claude/commands/</code>. Use these with <code class="text-slate-300">/command-name</code> in Claude Code. Skills are slash-invocable too and live under Features.</p>
            ${_renderFeatureFilter('Filter commands...')}
            ${renderFeatureTable(commands, 'commands', { nameHeader: 'Command' })}
        `;

        bindToggleEvents(container);
        _bindFeatureFilter(container);
    } catch (e) {
        container.innerHTML = `
            <div class="text-center py-12">
                <div class="text-red-400 text-sm mb-3">Failed to load commands: ${escapeHtml(e.message)}</div>
                <button onclick="renderSettingsTab('commands')" class="text-xs text-blue-400 hover:text-blue-300 transition active:scale-[0.96]">Retry</button>
            </div>
        `;
    }
}
