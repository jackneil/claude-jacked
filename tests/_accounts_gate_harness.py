"""The node harness of the accounts view gate tests.

The web UI is plain browser JS with no bundler, so the gate tests drive
``node`` from pytest. One eval loads the real scripts of SOURCES in one
scope, as the browser loads them. The shared core (the fake clock, the fake
``WebSocket`` and the error list) is in tests/_node_page_harness.py. This
harness adds a ``fetch`` that answers from test data, and a small DOM: the
``innerHTML`` setter of ``#content`` counts each write and makes the elements
of the written markup that the gate reads: the ``[data-ts]`` elements, the
elements with an id, and the elements whose expansion a rebuild keeps (an
account's details and a repo group, with a real class list).

The tests that use it: test_web_js_accounts_rerender_gate.py (the write and
the skip), test_web_js_accounts_gate_boundaries.py (the time boundaries and
the elapsed marker), test_web_js_accounts_gate_patch.py (a usage patch
keeps the gate in step) and test_web_js_decision_log_rerender.py (the
decision log writes only when its markup changes).
"""

from pathlib import Path

from tests._node_page_harness import node_program, run_node


WEB_JS = Path(__file__).resolve().parents[1] / "jacked" / "data" / "web" / "js"
SOURCES = [
    WEB_JS / "utils.js",
    WEB_JS / "util" / "provider.js",
    WEB_JS / "components" / "usage.js",
    WEB_JS / "components" / "usage-windows.js",
    WEB_JS / "components" / "token-pills.js",
    WEB_JS / "components" / "auto-swap.js",
    WEB_JS / "components" / "auto-swap-pause.js",
    WEB_JS / "components" / "decision-detail.js",
    WEB_JS / "components" / "swap-log.js",
    WEB_JS / "components" / "accounts.js",
    WEB_JS / "components" / "account-identity.js",
    WEB_JS / "components" / "account-menu.js",
    WEB_JS / "components" / "account-status.js",
    WEB_JS / "components" / "account-switch-hint.js",
    WEB_JS / "components" / "sessions.js",
    WEB_JS / "components" / "account-actions.js",
    WEB_JS / "app.js",
    WEB_JS / "accounts-gate.js",
    WEB_JS / "websocket.js",
    WEB_JS / "account-push.js",
    WEB_JS / "usage-card-patch.js",
]



SESSIONS = "/api/auth/session-states?staleness=60"
SWAP_LOG = "/api/settings/swap-log?limit=20"



_HARNESS = r"""
// A small DOM. An element made from markup has the data-* attributes and
// the style of its tag.
const camel = (n) => n.replace(/-([a-z])/g, (m, c) => c.toUpperCase());
function makeEl(id) {
    const el = {
        id, children: [], dataset: {}, style: {}, value: '', _text: '',
        classList: { add() {}, remove() {}, contains: () => false, toggle() {} },
        appendChild(child) { this.children.push(child); return child; },
        prepend(child) { this.children.unshift(child); },
        replaceChildren(...nodes) { this.children = nodes; },
        remove() {}, addEventListener() {},
        setAttribute(n, v) { if (n.startsWith('data-')) this.dataset[camel(n.slice(5))] = String(v); },
        getAttribute(n) { return n.startsWith('data-') ? (this.dataset[camel(n.slice(5))] ?? null) : null; },
        querySelector: () => null, querySelectorAll: () => [],
        get childNodes() { return this.children; },
        set textContent(v) { this.children = []; this._text = String(v); },
        get textContent() { return this._text; },
        innerHTML: '',
        // Enough of the parse for _usageUpdateCardDOM's temp nodes.
        _html: '',
        insertAdjacentHTML(pos, h) { this._html = String(h); },
        get firstElementChild() { return /<[a-zA-Z]/.test(this._html) ? Object.assign(makeEl(null), { markup: this._html }) : null; },
        replaceWith(n) { this.replacedBy = n; },
    };
    return el;
}
// An account card with every part that _usageUpdateCardDOM owns. A test can
// leave a part out.
function fakeCard(omit) {
    const skip = new Set(omit || []);
    const bar5h = makeEl(null), bar7d = makeEl(null), binding = makeEl(null);
    const usage = makeEl(null);
    usage.children = [bar5h, bar7d, binding];
    usage.querySelector = (sel) => (sel === '[data-binding-bar]' ? binding : null);
    const plan = makeEl(null), cache = makeEl(null), resets = makeEl(null);
    const card = makeEl(null);
    card.querySelector = (sel) => {
        if (sel === '[data-usage-container]') return skip.has('usage') ? null : usage;
        if (sel === '[data-plan-label]') return skip.has('plan') ? null : plan;
        if (sel === '[data-cache-age]') return skip.has('cache') ? null : cache;
        if (sel === '[data-reset-credits]') return skip.has('resets') ? null : resets;
        return null;
    };
    return card;
}
// A real class list, for the elements whose expansion a rebuild keeps.
function realClassList(el, value) {
    const set = new Set(String(value || '').split(/\s+/).filter(Boolean));
    el.classList = {
        add: (c) => { set.add(c); }, remove: (c) => { set.delete(c); },
        contains: (c) => set.has(c),
        toggle: (c, force) => { const on = force === undefined ? !set.has(c) : !!force; if (on) set.add(c); else set.delete(c); return on; },
    };
}
// The classes of the elements that the save and the restore of a rebuild
// find (accounts-gate.js drawAccountsView): an expanded account and a repo group.
const TRACKED_CLASSES = ['account-details', 'btn-toggle-details', 'repo-group-sessions', 'repo-group-chevron'];
function elFromTag(attrs) {
    const el = makeEl(null);
    const re = /([a-zA-Z-]+)="([^"]*)"/g;
    let m;
    while ((m = re.exec(attrs)) !== null) {
        if (m[1].startsWith('data-')) el.dataset[camel(m[1].slice(5))] = m[2];
        if (m[1] === 'class') {
            realClassList(el, m[2]);
            if (TRACKED_CLASSES.some((c) => el.classList.contains(c))) el._tracked = true;
        }
        if (m[1] === 'style') {
            const left = /left:\s*([^;]+)/.exec(m[2]);
            if (left) el.style.left = left[1].trim();
        }
        if (m[1] === 'id') el.id = m[2];
    }
    return el;
}
let writes = 0;
let html = '';
let timeEls = [];
let idEls = {};
let classEls = [];
let authSlotEls = [];
// '.name' and '.name:not(.hidden)' over the tracked elements.
function selectAll(sel) {
    const m = /^\.([\w-]+)(:not\(\.hidden\))?$/.exec(sel);
    if (!m) return [];
    return classEls.filter((e) => e.classList.contains(m[1]) && !(m[2] && e.classList.contains('hidden')));
}
// '.name[data-key="value"]' over the tracked elements.
function selectOne(sel) {
    const m = /^\.([\w-]+)\[data-([\w-]+)="([^"]*)"\]$/.exec(sel);
    if (!m) return null;
    return classEls.find((e) => e.classList.contains(m[1]) && e.dataset[camel(m[2])] === m[3]) || null;
}
const content = makeEl('content');
Object.defineProperty(content, 'innerHTML', {
    get: () => html,
    set: (v) => {
        writes++;
        html = String(v);
        timeEls = [];
        idEls = {};
        classEls = [];
        authSlotEls = [];
        const re = /<([a-zA-Z]+)\b([^>]*)>/g;
        let m;
        while ((m = re.exec(html)) !== null) {
            const tracked = TRACKED_CLASSES.some((c) => new RegExp('class="(?:[^"]* )?' + c + '[ "]').test(m[2]));
            const authSlot = /\sdata-auth-for="/.test(m[2]);
            if (!tracked && !authSlot && !/\s(data-ts|id)="/.test(m[2])) continue;
            const el = elFromTag(m[2]);
            if ('ts' in el.dataset) timeEls.push(el);
            if (el.id) idEls[el.id] = el;
            if (authSlot) authSlotEls.push(el);
            if (el._tracked) {
                // The restore writes the state of the button to an attribute.
                el.attrs = {};
                el.setAttribute = (n, v) => { el.attrs[n] = v; };
                classEls.push(el);
            }
        }
    },
});
content.querySelectorAll = (sel) => (sel === '[data-ts]' ? timeEls : selectAll(sel));
const toasts = makeEl('toast-container');
const cards = {};
const docListeners = {};
global.document = {
    visibilityState: 'visible',
    documentElement: { classList: { contains: () => false } },
    addEventListener: (type, fn) => { (docListeners[type] = docListeners[type] || []).push(fn); },
    getElementById: (id) => (id === 'content' ? content : id === 'toast-container' ? toasts : (idEls[id] || null)),
    // An account card, found by data-account-id as the page finds it.
    querySelector: (sel) => {
        const m = /^\[data-account-id="(\d+)"\]$/.exec(sel);
        if (m) return cards[m[1]] || null;
        const auth = /^\[data-auth-for="(\d+)"\]$/.exec(sel);
        if (auth) return authSlotEls.find((e) => e.dataset.authFor === auth[1]) || null;
        return selectOne(sel);
    },
    querySelectorAll: (sel) => sel === '[data-auth-for]' ? authSlotEls.slice() : selectAll(sel),
    createElement: () => makeEl(null),
    createElementNS: () => makeEl(null),
    body: makeEl('body'),
};
global.localStorage = { getItem: (k) => (k === 'jacked_tip_dismissed' ? '1' : null), setItem() {}, removeItem() {} };
global.window = { location: { hash: '#accounts' }, addEventListener() {}, innerWidth: 1280 };
global.location = { protocol: 'http:', host: 'dashboard.test' };

// fetch answers from the test data and records each path.
const DAY = 86400000;
const iso = (ms) => new Date(ms).toISOString();
let accountRows = [];
let sessionRows = [];
let swapSettings = { auto_swap_enabled: true };
let swapsLast24hCount = 0;
// The time of each committed swap in the trailing 24 h (ISO), or null for
// a server that sends only the count.
let swapTimes = null;
let decisionRows = [];
const fetches = [];
// A test can hold the accounts read open: set holdAccounts to a promise.
let holdAccounts = null;
global.fetch = async (path) => {
    fetches.push(path);
    if (holdAccounts && path.startsWith('/api/auth/accounts?')) await holdAccounts;
    let body = {};
    if (path.startsWith('/api/auth/accounts?')) body = accountRows;
    else if (path.startsWith('/api/auth/session-states')) body = { sessions: sessionRows, desired_global: null };
    else if (path.startsWith('/api/auth/active-credential')) body = { account_id: 1, allow_credential_activation: true };
    else if (path.startsWith('/api/settings/swap-settings')) body = swapSettings;
    else if (path.startsWith('/api/settings/swap-log')) {
        body = { swaps: [], swaps_last_24h: swapTimes ? swapTimes.length : swapsLast24hCount };
        if (swapTimes) body.swaps_last_24h_times = swapTimes;
    }
    else if (path.startsWith('/api/settings/decision-log')) {
        // As the server does: the default view asks for swaps and manual
        // switches only, and "show all checks" asks for each entry.
        body = path.includes('action=')
            ? decisionRows.filter((r) => r.action === 'swap' || r.action === 'manual_switch')
            : decisionRows;
    }
    else if (path.startsWith('/api/version')) body = { current: '1', latest: '1', outdated: false };
    return { ok: true, status: 200, json: async () => body };
};

eval(__SOURCES__ + '\n;globalThis.jackedWS = jackedWS;'
    + '\n;bindAccountEvents = function () {}; bindAutoSwapEvents = function () {};');
// A string escape: utils.js escapes through a DOM node that this DOM lacks.
escapeHtml = (s) => (s ? String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;') : '');
window.jackedState.sessionStalenessMs = 3600000;

const take = () => fetches.splice(0, fetches.length);
const textOf = (fmt) => timeEls.filter((e) => e.dataset.fmt === fmt).map((e) => e.textContent);
const tsOf = (fmt) => timeEls.filter((e) => e.dataset.fmt === fmt).map((e) => Number(e.dataset.ts));

// A realistic account: an API-key usage token (time left on its pill), a
// live 5-hour window (its marker moves), a 7-day window and an auto-swap
// countdown. A session is open on it.
function account(over) {
    return Object.assign({
        id: 1, provider: 'claude', email: 'a@example.test', display_name: null,
        is_active: true, is_deleted: false, priority: 0, validation_status: 'valid',
        last_validated_at: Math.floor(now / 1000),
        expires_at: Math.floor(now / 1000) + 3 * 3600, is_expired: false,
        expires_in_seconds: 3 * 3600, has_refresh_token: false,
        has_cc_token: true, has_cc_refresh_token: true,
        cc_expires_at: Math.floor(now / 1000) + 10 * 3600, cc_needs_auth: false,
        cached_usage_5h: 40, cached_5h_resets_at: iso(now + 2 * 3600000),
        cached_usage_7d: 20, cached_7d_resets_at: iso(now + 3 * DAY),
        usage_cached_at: Math.floor(now / 1000) - 60,
        plan: { label: 'Max', drift: [] },
        windows: { five_hour: { state: 'present', seconds: 18000 },
                   seven_day: { state: 'present', seconds: 604800 } },
        usage: { per_model: {}, binding_model: null },
    }, over || {});
}
function session(activityMs, over) {
    return Object.assign({
        session_id: 'abcd1234', repo_path: '/work/repo', is_subagent: false,
        detected_at: iso(activityMs - 60000), last_activity_at: iso(activityMs),
        observed_configuration: { account_id: 1, email: 'a@example.test' },
        started_as: { account_id: 1, email: 'a@example.test' },
        scope: 'global', evidence: 'observer', state: 'observed',
    }, over || {});
}
// Load the data and draw the accounts route once, then clear the counts.
async function mount() {
    await loadAllData();
    await renderRoute('accounts');
    await advance(10);
    take();
    writes = 0;
}
"""



# 2026-11-26 15:00 UTC: a fixed start, so a run does not depend on the date.
_START = "Date.UTC(2026, 10, 26, 15, 0, 0)"


def _run(tmp_path, snippet, start=_START, errors=()):
    """Run a snippet. It fails when the page threw or logged an error that
    is not in ``errors`` (substrings, in order)."""
    sources = "\n;\n".join(p.read_text(encoding="utf-8") for p in SOURCES)
    program = node_program(_HARNESS, snippet, start=start, sources=sources)
    return run_node(tmp_path, program, "gate_harness.js", errors=errors)



_SETUP = r"""
accountRows = [account()];
sessionRows = [session(now - 5 * 60000)];
await mount();
"""
