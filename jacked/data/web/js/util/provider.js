/**
 * jacked — provider visual identity (Claude, Codex, Grok, Antigravity).
 *
 * Single source of truth for the per-account provider mark so the dashboard
 * cards, the menu-bar panel rows, and any future surface render the same
 * colored logo + label and can never disagree (same pattern as the shared
 * renderUsageBar). Colors: Claude = violet, Codex = blue — deliberately NOT
 * orange/green/red, which the usage bars use for warning/limit states.
 * Unknown/missing provider falls back to Claude.
 */

function providerMeta(provider) {
    const p = String(provider || 'claude').toLowerCase();
    if (p === 'antigravity') {
        return {
            key: 'antigravity',
            label: 'Antigravity',
            color: '#22d3ee',
            labelColor: '#67e8f9',
            // Four-point sparkle diamond distinct from Claude spokes, Codex hex, and Grok X.
            svg:
                '<svg viewBox="0 0 16 16" width="100%" height="100%" fill="currentColor" aria-hidden="true">' +
                '<path d="M8 1.5 L9.8 6.2 L14.5 8 L9.8 9.8 L8 14.5 L6.2 9.8 L1.5 8 L6.2 6.2 Z"/>' +
                '</svg>',
        };
    }
    if (p === 'grok') {
        return {
            key: 'grok',
            label: 'Grok',
            color: '#e7e5e4',
            labelColor: '#f5f5f4',
            // Two strokes crossing. Not Claude's spokes, not Codex's hexagon.
            svg:
                '<svg viewBox="0 0 16 16" width="100%" height="100%" fill="none" ' +
                'stroke="currentColor" stroke-width="1.6" stroke-linecap="round" aria-hidden="true">' +
                '<path d="M3.2 3.2 L12.8 12.8"/>' +
                '<path d="M12.8 3.2 L3.2 12.8"/>' +
                '</svg>',
        };
    }
    if (p === 'codex') {
        return {
            key: 'codex',
            label: 'Codex',
            color: '#60a5fa',       // blue — chosen to avoid the green/amber/red
            labelColor: '#93c5fd',  // usage palette; light shade clears WCAG AA 4.5:1
            // Enclosed hexagon ring: a CLOSED polygon silhouette, deliberately
            // distinct from Claude's open radial spokes so the two are
            // distinguishable by SHAPE alone (color-blind safe), not just color.
            svg:
                '<svg viewBox="0 0 16 16" width="100%" height="100%" fill="none" ' +
                'stroke="currentColor" stroke-width="1.4" stroke-linejoin="round" aria-hidden="true">' +
                '<polygon points="8,1.6 13.5,4.8 13.5,11.2 8,14.4 2.5,11.2 2.5,4.8"/>' +
                '<circle cx="8" cy="8" r="1.9"/>' +
                '</svg>',
        };
    }
    return {
        key: 'claude',
        label: 'Claude',
        color: '#a78bfa',       // violet — NOT orange (orange reads as a usage
        labelColor: '#c4b5fd',  // warning here); light shade clears WCAG AA 4.5:1
        // Anthropic-style sunburst: open radial spokes from center.
        svg:
            '<svg viewBox="0 0 16 16" width="100%" height="100%" stroke="currentColor" ' +
            'stroke-width="1.5" stroke-linecap="round" aria-hidden="true">' +
            [0, 45, 90, 135]
                .map((a) => `<line x1="8" y1="2.4" x2="8" y2="13.6" transform="rotate(${a} 8 8)"/>`)
                .join('') +
            '</svg>',
    };
}

/** Compact glyph (logo only, brand-colored) — for tight surfaces (the panel). */
function providerGlyph(provider) {
    const m = providerMeta(provider);
    return (
        `<span class="provider-glyph provider-${m.key}" title="${m.label} account" ` +
        `aria-label="${m.label} account" style="color:${m.color}">${m.svg}</span>`
    );
}

/** Full badge (logo + label chip) — for the roomier dashboard cards. The glyph
 * keeps the full brand color (a graphical object, 3:1 is enough); the label text
 * uses the lighter labelColor so it clears WCAG AA 4.5:1 on the tinted chip. */
function providerBadge(provider) {
    const m = providerMeta(provider);
    return (
        `<span class="provider-badge provider-${m.key}" title="${m.label} account" ` +
        `style="--provider-color:${m.color}">` +
        `<span class="provider-glyph" style="color:${m.color}">${m.svg}</span>` +
        `<span class="provider-label" style="color:${m.labelColor}">${m.label}</span></span>`
    );
}

// ---------------------------------------------------------------------------
// The provider catalog of the server (GET /api/providers, jacked/providers.py)
// ---------------------------------------------------------------------------
let _providerCatalog = null;      // provider id -> its entry, or null before a read
let _providerCatalogRead = null;  // the read in flight
// The first draw of the page waits for this read, so it is short.
const PROVIDER_CATALOG_TIMEOUT_MS = 5000;

/** Read the provider catalog once. A read that failed runs again at the next call. */
function loadProviderCatalog() {
    if (_providerCatalog) return Promise.resolve();
    if (!_providerCatalogRead) {
        _providerCatalogRead = api.get('/api/providers', { timeout: PROVIDER_CATALOG_TIMEOUT_MS })
            .then((data) => {
                if (!data || !Array.isArray(data.providers)) return;
                _providerCatalog = Object.fromEntries(data.providers.map((p) => [p.id, p]));
            })
            .catch((e) => console.error('Failed to load the provider catalog:', e))
            .finally(() => { _providerCatalogRead = null; });
    }
    return _providerCatalogRead;
}

/** The provider's own usage page, or '' when the catalog has no https address for it. */
function providerUsageUrl(provider) {
    const entry = _providerCatalog && _providerCatalog[String(provider || 'claude').toLowerCase()];
    const url = entry && entry.usage_url;
    return typeof url === 'string' && url.startsWith('https://') ? url : '';
}

if (typeof module !== 'undefined' && module.exports) {
    module.exports = { providerMeta, providerGlyph, providerBadge };
}
