/**
 * jacked web dashboard: the Settings table of toggleable features (agents, commands)
 *
 * One row per feature: name, an optional model badge, the description and the
 * toggle. Rows alternate shades and light up on hover, so the name on the left
 * and the toggle on the right of a wide row read as one line. Rows keep
 * data-feature-row and data-display-name, which the filter and the toggle toast
 * read, and the `disabled` class for a feature that is not installed.
 * Needs: escapeHtml (utils.js), renderToggle (settings.js), both called at render time.
 * Exports: renderFeatureTable(items, category, opts)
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
    const rows = items.map(it => {
        const name = it.display_name || it.name;
        const description = it.description || '';
        const badge = it.model ? '<span class="badge badge-info">' + escapeHtml(it.model) + '</span>' : '';
        return `
            <div class="feature-table-row ${it.installed ? '' : 'disabled'}" role="row" data-feature-row data-display-name="${escapeHtml(name)}">
                <span class="feature-table-name font-mono" role="cell" title="${escapeHtml(name)}">${escapeHtml(name)}</span>
                ${showModel ? '<span class="feature-table-model" role="cell">' + badge + '</span>' : ''}
                <p class="feature-table-desc line-clamp-2" role="cell" title="${escapeHtml(description)}">${escapeHtml(description)}</p>
                <span class="feature-table-status" role="cell">${renderToggle(it.name, category, it.installed, it.source_available, name)}</span>
            </div>`;
    }).join('');
    const tableClass = showModel ? 'feature-table with-model' : 'feature-table';
    return '<div class="' + tableClass + '" role="table">' + head + rows + '</div>';
}
