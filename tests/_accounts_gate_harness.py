"""The node harness of the accounts view gate tests.

The web UI is plain browser JS with no bundler, so the gate tests drive
``node`` from pytest. One eval loads the real scripts of SOURCES in one
scope, as the browser loads them. The harness gives them a fake clock, a fake
``WebSocket``, a ``fetch`` that answers from test data, and a small DOM: the
``innerHTML`` setter of ``#content`` counts each write and makes the elements
of the written markup that the gate reads (the ``[data-ts]`` elements and
the elements with an id).

The tests that use it: test_web_js_accounts_rerender_gate.py (the write and
the skip), test_web_js_accounts_gate_boundaries.py (the time boundaries and
the elapsed marker), test_web_js_accounts_gate_patch.py (a usage patch
keeps the gate in step) and test_web_js_decision_log_rerender.py (the
decision log writes only when its markup changes).
"""

import json
import subprocess
from pathlib import Path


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
    WEB_JS / "components" / "accounts.js",
    WEB_JS / "components" / "account-status.js",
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



# eval is safe here: it only executes first-party source checked into this
# repo, and it is the only way to load non-module browser scripts in node.
_HARNESS = r"""
const realSetImmediate = setImmediate;

// Every error that a timer callback, an event handler or a promise throws.
// The page code catches handler errors and logs them, so the harness reads
// console.error too. _run() fails a test whose list is not the expected one.
const errors = [];
const noteError = (e) => errors.push(String((e && e.stack) || e).split('\n')[0]);
process.on('unhandledRejection', noteError);

// Fake clock: timer callbacks run only when the test advances time.
let now = __START__;
let nextTimerId = 1;
const timers = new Map();  // id -> { at, fn, every }
global.setTimeout = (fn, ms) => {
    const id = nextTimerId++;
    timers.set(id, { at: now + (ms || 0), fn, every: 0 });
    return id;
};
global.setInterval = (fn, ms) => {
    const id = nextTimerId++;
    timers.set(id, { at: now + ms, fn, every: ms });
    return id;
};
global.clearTimeout = (id) => { timers.delete(id); };
global.clearInterval = (id) => { timers.delete(id); };
Date.now = () => now;
const flush = async () => {
    for (let i = 0; i < 20; i++) await new Promise((resolve) => realSetImmediate(resolve));
};
async function advance(ms) {
    const end = now + ms;
    for (;;) {
        await flush();
        let dueId = null;
        let due = null;
        for (const [id, t] of timers) {
            if (t.at <= end && (due === null || t.at < due.at)) { dueId = id; due = t; }
        }
        if (due === null) break;
        now = Math.max(now, due.at);
        if (due.every > 0) due.at = now + due.every; else timers.delete(dueId);
        try {
            const r = due.fn();
            if (r && typeof r.catch === 'function') r.catch(noteError);
        } catch (e) {
            noteError(e);
        }
    }
    now = end;
    await flush();
}

// Fake WebSocket, as in tests/_push_inventory_harness.py.
const sockets = [];
class FakeWebSocket {
    constructor() { this.readyState = FakeWebSocket.CONNECTING; sockets.push(this); }
    close() {
        if (this.readyState >= FakeWebSocket.CLOSING) return;
        this.readyState = FakeWebSocket.CLOSING;
        setTimeout(() => {
            this.readyState = FakeWebSocket.CLOSED;
            if (this.onclose) this.onclose({ type: 'close' });
        }, 0);
    }
    _serverOpen() {
        if (this.readyState !== FakeWebSocket.CONNECTING) return;
        this.readyState = FakeWebSocket.OPEN;
        if (this.onopen) this.onopen({ type: 'open' });
    }
    _serverMessage(obj) {
        if (this.readyState === FakeWebSocket.OPEN && this.onmessage) {
            this.onmessage({ data: JSON.stringify(obj) });
        }
    }
}
FakeWebSocket.CONNECTING = 0;
FakeWebSocket.OPEN = 1;
FakeWebSocket.CLOSING = 2;
FakeWebSocket.CLOSED = 3;
global.WebSocket = FakeWebSocket;
const serverSend = (obj) => sockets.forEach((s) => s._serverMessage(obj));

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
        get firstElementChild() { return /<[a-zA-Z]/.test(this._html) ? makeEl(null) : null; },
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
    const plan = makeEl(null), cache = makeEl(null);
    const card = makeEl(null);
    card.querySelector = (sel) => {
        if (sel === '[data-usage-container]') return skip.has('usage') ? null : usage;
        if (sel === '[data-plan-label]') return skip.has('plan') ? null : plan;
        if (sel === '[data-cache-age]') return skip.has('cache') ? null : cache;
        return null;
    };
    return card;
}
function elFromTag(attrs) {
    const el = makeEl(null);
    const re = /([a-zA-Z-]+)="([^"]*)"/g;
    let m;
    while ((m = re.exec(attrs)) !== null) {
        if (m[1].startsWith('data-')) el.dataset[camel(m[1].slice(5))] = m[2];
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
const content = makeEl('content');
Object.defineProperty(content, 'innerHTML', {
    get: () => html,
    set: (v) => {
        writes++;
        html = String(v);
        timeEls = [];
        idEls = {};
        const re = /<([a-zA-Z]+)\b([^>]*)>/g;
        let m;
        while ((m = re.exec(html)) !== null) {
            if (!/\s(data-ts|id)="/.test(m[2])) continue;
            const el = elFromTag(m[2]);
            if ('ts' in el.dataset) timeEls.push(el);
            if (el.id) idEls[el.id] = el;
        }
    },
});
content.querySelectorAll = (sel) => (sel === '[data-ts]' ? timeEls : []);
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
        return m ? (cards[m[1]] || null) : null;
    },
    querySelectorAll: () => [],
    createElement: () => makeEl(null),
    createElementNS: () => makeEl(null),
    body: makeEl('body'),
};
global.localStorage = { getItem: (k) => (k === 'jacked_tip_dismissed' ? '1' : null), setItem() {}, removeItem() {} };
global.window = { location: { hash: '#accounts' }, addEventListener() {}, innerWidth: 1280 };
global.location = { protocol: 'http:', host: 'dashboard.test' };
console.log = () => {};
console.warn = () => {};
console.error = (...args) => noteError(args.map((a) => (a && a.stack) ? String(a.stack).split('\n')[0] : String(a)).join(' '));

// fetch answers from the test data and records each path.
const DAY = 86400000;
const iso = (ms) => new Date(ms).toISOString();
let accountRows = [];
let sessionRows = [];
let swapSettings = { auto_swap_enabled: true };
let swapsLast24hCount = 0;
let decisionRows = [];
const fetches = [];
global.fetch = async (path) => {
    fetches.push(path);
    let body = {};
    if (path.startsWith('/api/auth/accounts?')) body = accountRows;
    else if (path.startsWith('/api/auth/session-states')) body = { sessions: sessionRows, desired_global: null };
    else if (path.startsWith('/api/auth/active-credential')) body = { account_id: 1, allow_credential_activation: true };
    else if (path.startsWith('/api/settings/swap-settings')) body = swapSettings;
    else if (path.startsWith('/api/settings/swap-log')) body = { swaps: [], swaps_last_24h: swapsLast24hCount };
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

const out = (o) => process.stdout.write('\n' + JSON.stringify(Object.assign({}, o, { __errors: errors })) + '\n');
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
(async () => {
__SNIPPET__
})().catch((e) => { process.stderr.write(String(e && e.stack || e)); process.exit(1); });
"""



# 2026-11-26 15:00 UTC: a fixed start, so a run does not depend on the date.
_START = "Date.UTC(2026, 10, 26, 15, 0, 0)"


def _run(tmp_path, snippet, start=_START, errors=()):
    """Run a snippet. It fails when the page threw or logged an error that
    is not in ``errors`` (substrings, in order)."""
    sources = "\n;\n".join(p.read_text(encoding="utf-8") for p in SOURCES)
    program = (
        _HARNESS.replace("__SOURCES__", json.dumps(sources))
        .replace("__START__", start)
        .replace("__SNIPPET__", snippet)
    )
    script = tmp_path / "gate_harness.js"
    script.write_bytes(program.encode("utf-8"))
    proc = subprocess.run(
        ["node", str(script)], capture_output=True, text=True,
        encoding="utf-8", timeout=60,
    )
    assert proc.returncode == 0, f"node failed:\nstderr={proc.stderr}\nstdout={proc.stdout}"
    lines = [ln for ln in proc.stdout.strip().splitlines() if ln.strip()]
    result = json.loads(lines[-1])
    seen = result.pop("__errors", [])
    assert len(seen) == len(errors) and all(e in s for e, s in zip(errors, seen)), (
        f"unexpected page errors: {seen}")
    return result



_SETUP = r"""
accountRows = [account()];
sessionRows = [session(now - 5 * 60000)];
await mount();
"""
