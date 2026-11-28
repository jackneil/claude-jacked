"""The Accounts view does DOM work only when what it shows changes.

Each rebuild of the view (``content.innerHTML = renderAccounts(...)``) leaves
Blink heap behind, so the gate (accounts-gate.js) writes ``#content`` only
when the markup changes. The markup has no clock text: a text that changes
with the clock is a time value (``data-ts`` + ``data-fmt``) that
``formatTimeElements`` fills, and one timer renders through the gate at the
next time boundary (a fade time, a token threshold, local midnight).

The web UI is plain browser JS with no bundler, so these tests drive ``node``
from pytest. One eval loads the real scripts of SOURCES in one scope, as the
browser loads them. The harness
gives them a fake clock, a fake ``WebSocket``, a ``fetch`` that answers from
test data, and a small DOM: the ``innerHTML`` setter of ``#content`` counts
each write and makes the elements of the written markup that the gate reads
(the ``[data-ts]`` elements and the elements with an id). Skipped when node
is not on PATH.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

WEB_JS = Path(__file__).resolve().parents[2] / "jacked" / "data" / "web" / "js"
SOURCES = [
    WEB_JS / "utils.js",
    WEB_JS / "util" / "provider.js",
    WEB_JS / "components" / "usage.js",
    WEB_JS / "components" / "usage-windows.js",
    WEB_JS / "components" / "token-pills.js",
    WEB_JS / "components" / "auto-swap.js",
    WEB_JS / "components" / "auto-swap-pause.js",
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

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")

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

// Fake WebSocket, as in test_web_js_push_inventory.py.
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
const fetches = [];
global.fetch = async (path) => {
    fetches.push(path);
    let body = {};
    if (path.startsWith('/api/auth/accounts?')) body = accountRows;
    else if (path.startsWith('/api/auth/session-states')) body = { sessions: sessionRows, desired_global: null };
    else if (path.startsWith('/api/auth/active-credential')) body = { account_id: 1, allow_credential_activation: true };
    else if (path.startsWith('/api/settings/swap-settings')) body = swapSettings;
    else if (path.startsWith('/api/settings/swap-log')) body = { swaps: [], swaps_last_24h: swapsLast24hCount };
    else if (path.startsWith('/api/settings/decision-log')) body = [];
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


def test_a_rerender_with_the_same_data_does_no_dom_write(tmp_path):
    result = _run(tmp_path, _SETUP + r"""
const before = { ago: textOf('ago'), left: textOf('remaining'),
                 marker: timeEls.filter((e) => e.dataset.fmt === 'elapsed').map((e) => e.style.left) };
await advance(7 * 60000);              // the clock moves: ages, time left, the marker
rerenderAccountsView();
await advance(10);
const after = { ago: textOf('ago'), left: textOf('remaining'),
                marker: timeEls.filter((e) => e.dataset.fmt === 'elapsed').map((e) => e.style.left) };
out({ writes, fetches: take(), before, after, countdown: textOf('countdown') });
""")
    assert result["writes"] == 0, result
    assert SWAP_LOG not in result["fetches"], "a skip reads no log"
    assert result["before"]["ago"] == [" \u00b7 5m ago"]
    assert result["after"]["ago"] == [" \u00b7 12m ago"], "the formatter keeps the age current"
    assert result["before"]["left"] == ["3h"] and result["after"]["left"] == ["2h 52m"]
    assert len(result["after"]["marker"]) == 2
    assert result["after"]["marker"] != result["before"]["marker"], "the marker moves"
    # The last read was 8 minutes ago and the poll interval is 5 minutes.
    assert result["countdown"] == ["checking\u2026"]


def test_render_route_on_accounts_with_the_same_data_does_no_dom_write(tmp_path):
    """The visibility handler, the socket's open handler and the end of a bulk
    usage refresh all reach renderRoute() through refreshAndRender()."""
    result = _run(tmp_path, _SETUP + r"""
await advance(3 * 60000);
await refreshAndRender();
await advance(10);
const viaRefresh = writes;
await renderRoute('accounts');
await advance(10);
out({ viaRefresh, writes, fetched: take().includes('/api/auth/accounts?include_inactive=true') });
""")
    assert result == {"viaRefresh": 0, "writes": 0, "fetched": True}


def test_a_rerender_with_a_changed_account_writes_the_dom_once(tmp_path):
    result = _run(tmp_path, _SETUP + r"""
accountRows = [account({ display_name: 'Work' })];
await loadAccounts();
rerenderAccountsView();
const first = writes;
rerenderAccountsView();
await advance(10);
out({ first, writes, shown: html.includes('>Work<') });
""")
    assert result == {"first": 1, "writes": 1, "shown": True}


def test_another_route_then_accounts_rebuilds(tmp_path):
    result = _run(tmp_path, _SETUP + r"""
renderSettings = () => '<div>settings</div>';
await renderRoute('settings');
const onSettings = writes;
await renderRoute('accounts');
await advance(10);
out({ onSettings, writes, logRead: take().includes('/api/settings/swap-log?limit=20') });
""")
    # The accounts write after another route reads the swap log again: the
    # page has not drawn it since the route changed.
    assert result == {"onSettings": 1, "writes": 2, "logRead": True}


def test_a_heartbeat_only_change_patches_the_time_and_does_no_dom_write(tmp_path):
    result = _run(tmp_path, _SETUP + r"""
jackedWS.connect();
sockets.forEach((s) => s._serverOpen());
await advance(10);
take();
writes = 0;
const node = timeEls.find((e) => e.dataset.fmt === 'ago');
const beat = now;
sessionRows = [session(beat)];         // only the activity time moved
serverSend({ type: 'sessions_changed', payload: {} });
await advance(10);
const same = timeEls.find((e) => e.dataset.fmt === 'ago');
out({ writes, sameNode: same === node, ts: Number(same.dataset.ts), beat, text: same.textContent,
      fetches: take() });
""")
    assert result["writes"] == 0
    assert result["sameNode"] is True
    assert result["ts"] == result["beat"], "the new activity time is written in place"
    assert result["text"] == " \u00b7 just now"
    assert SESSIONS in result["fetches"]


_FADE_SETUP = r"""
accountRows = [account()];
sessionRows = [session(now - 50 * 60000)];   // fades 10 minutes from now
await mount();
"""


def test_at_a_fade_time_the_page_refetches_and_keeps_a_live_session(tmp_path):
    result = _run(tmp_path, _FADE_SETUP + r"""
// The session had new activity with no event; the server still returns it.
sessionRows = [session(now + 9 * 60000)];
await advance(9 * 60000 + 59000);
const early = take().filter((p) => p === '/api/auth/session-states?staleness=60').length;
await advance(2000);                   // the fade time passes
const atFade = take().filter((p) => p === '/api/auth/session-states?staleness=60').length;
const kept = timeEls.filter((e) => e.dataset.fmt === 'ago').length;
out({ early, atFade, writes, kept, text: textOf('ago') });
""")
    assert result["early"] == 0, "no read before the fade time"
    assert result["atFade"] == 1
    assert result["kept"] == 1, "the live session stays"
    assert result["writes"] == 0, "same markup: the time is patched in place"
    assert result["text"] == [" \u00b7 1m ago"]


def test_at_a_fade_time_an_idle_session_leaves_the_view(tmp_path):
    result = _run(tmp_path, _FADE_SETUP + r"""
// The server leaves the session out from its fade time on.
sessionRows = [];
await advance(9 * 60000);
const before = { writes, shown: html.includes('abcd1234') };
await advance(2 * 60000);
out({ before, writes, shown: html.includes('abcd1234'),
      reads: take().filter((p) => p === '/api/auth/session-states?staleness=60').length });
""")
    assert result["before"] == {"writes": 0, "shown": True}, "the page never drops it from its own copy"
    assert result["writes"] == 1
    assert result["shown"] is False
    assert result["reads"] == 1


def test_a_token_expiry_threshold_changes_the_status_once(tmp_path):
    result = _run(tmp_path, r"""
// An API-key token that reaches its one-hour warning in 5 minutes.
accountRows = [account({ expires_at: Math.floor(now / 1000) + 3600 + 300,
                         expires_in_seconds: 3600 + 300 })];
await mount();
const before = { valid: html.includes('status-dot valid'), yellow: html.includes('filled yellow') };
await advance(4 * 60000);
const early = writes;
await advance(2 * 60000);              // the threshold passes
const after = { warning: html.includes('status-dot warning'), yellow: html.includes('filled yellow') };
const atThreshold = writes;
await advance(10 * 60000);
out({ before, early, after, atThreshold, writes });
""")
    assert result["before"] == {"valid": True, "yellow": False}
    assert result["early"] == 0
    assert result["after"] == {"warning": True, "yellow": True}
    assert result["atThreshold"] == 1
    assert result["writes"] == 1, "the status changes once"


def test_midnight_changes_the_reset_text(tmp_path):
    # 23:50 local time on the start day.
    start = "(() => { const d = new Date(2026, 10, 26, 23, 50, 0, 0); return d.getTime(); })()"
    result = _run(tmp_path, r"""
const reset = new Date(2026, 10, 27, 10, 0, 0, 0).getTime();   // tomorrow 10:00 local
accountRows = [account({ cached_usage_5h: null, cached_5h_resets_at: null,
                         cached_7d_resets_at: iso(reset),
                         usage_cached_at: Math.floor(now / 1000) - 60 })];
await mount();
const time = new Date(reset).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
const sameDay = '>resets ' + time + '</span>';
const before = html.includes(sameDay);
await advance(5 * 60000);
const early = writes;
await advance(10 * 60000);             // local midnight passes
out({ before, early, writes, after: html.includes(sameDay) });
""", start=start)
    assert result["before"] is False, "before midnight the text carries the date"
    assert result["early"] == 0
    assert result["writes"] == 1
    assert result["after"] is True, "after midnight the reset is today: the time only"


def test_the_menu_rows_lookup_text_and_oauth_banner_survive_a_real_rebuild(tmp_path):
    result = _run(tmp_path, "swapsLast24hCount = 4;\n" + _SETUP + r"""
// The user opened the menu of account 1, typed a session id and has a live
// sign-in banner. The swap log is drawn.
openAccountMenuId = () => '1';
const reopened = [];
openAccountMenuForId = (id) => { reopened.push(id); return true; };
document.getElementById('inp-session-lookup').value = 'abcd12';
const banner = makeEl(null);
document.getElementById('oauth-flow-status').appendChild(banner);
const drawnLog = makeEl(null);
const logBox = document.getElementById('swap-history-container');
logBox.textContent = '';
logBox.appendChild(drawnLog);
take();
// A real change: the account gets a label.
accountRows = [account({ display_name: 'Work' })];
await loadAccounts();
rerenderAccountsView();
await advance(10);
out({
    writes,
    reopened,
    menuRows: ['btn-copy-cmd', 'btn-edit-label', 'btn-reauth', 'btn-authorize-cc', 'btn-toggle', 'btn-delete']
        .every((c) => new RegExp('class="' + c + ' account-menu-item[^>]*data-id="1"').test(html)),
    menuFor: html.includes('data-menu-for="1"'),
    lookup: document.getElementById('inp-session-lookup').value,
    banner: document.getElementById('oauth-flow-status').children.includes(banner),
    log: document.getElementById('swap-history-container').children.includes(drawnLog),
    counter: document.getElementById('auto-swap-24h-counter').textContent,
    swapsLast24h: window.jackedState.swapsLast24h,
    logRead: take().includes('/api/settings/swap-log?limit=20'),
    ago: textOf('ago'),
});
""")
    assert result["writes"] == 1
    assert result["reopened"] == ["1"]
    assert result["menuRows"] is True
    assert result["menuFor"] is True
    assert result["lookup"] == "abcd12"
    assert result["banner"] is True
    assert result["log"] is True, "the drawn swap log moves into the new view"
    assert result["swapsLast24h"] == 4
    assert result["counter"] == "4 swaps / 24h", "the rebuild fills the 24h counter from state"
    assert result["logRead"] is False, "a rebuild reads no log"
    assert result["ago"] == [" \u00b7 5m ago"], "the formatter fills the new time values"


def test_the_boundary_timer_does_not_run_while_the_page_is_hidden(tmp_path):
    result = _run(tmp_path, _FADE_SETUP + r"""
sessionRows = [];
document.visibilityState = 'hidden';
(docListeners.visibilitychange || []).forEach((fn) => fn());
await advance(20 * 60000);             // the fade time passes while hidden
const hidden = { reads: take().filter((p) => p === '/api/auth/session-states?staleness=60').length,
                 writes, shown: html.includes('abcd1234') };
// An account action is in flight: the visibility handler reads no data, so
// only the boundary timer can bring the view up to date.
window.jackedState._accountActionInFlight = true;
document.visibilityState = 'visible';
(docListeners.visibilitychange || []).forEach((fn) => fn());
await advance(2000);
out({ hidden, reads: take().filter((p) => p === '/api/auth/session-states?staleness=60').length,
      shown: html.includes('abcd1234') });
""")
    assert result["hidden"] == {"reads": 0, "writes": 0, "shown": True}
    assert result["reads"] == 1, "a fade time that passed while hidden is read at once"
    assert result["shown"] is False


def test_a_session_the_server_still_returns_is_read_again_after_a_wait(tmp_path):
    """At its fade time the server can still return a session (a remote
    page's clock can run ahead). The page asks again after a minute, not in
    a loop."""
    result = _run(tmp_path, _FADE_SETUP + r"""
await advance(10 * 60000 + 2000);      // the fade time passes; the server keeps it
const atFade = take().filter((p) => p === '/api/auth/session-states?staleness=60').length;
await advance(50000);
const soon = take().filter((p) => p === '/api/auth/session-states?staleness=60').length;
sessionRows = [];
await advance(20000);
out({ atFade, soon, later: take().filter((p) => p === '/api/auth/session-states?staleness=60').length,
      shown: html.includes('abcd1234') });
""")
    assert result["atFade"] == 1
    assert result["soon"] == 0
    assert result["later"] == 1
    assert result["shown"] is False


def test_a_rebuild_keeps_the_decision_log_filter_of_its_rows(tmp_path):
    result = _run(tmp_path, _SETUP + r"""
const box = document.getElementById('decision-log-container');
box.dataset.showAll = 'true';
accountRows = [account({ display_name: 'Work' })];
await loadAccounts();
rerenderAccountsView();
await advance(10);
out({ writes, showAll: document.getElementById('decision-log-container').dataset.showAll });
""")
    assert result == {"writes": 1, "showAll": "true"}


def test_an_auto_swap_pause_counts_down_with_no_write_and_ends_once(tmp_path):
    result = _run(tmp_path, r"""
accountRows = [account()];
swapSettings = { auto_swap_enabled: true, auto_swap_paused_until: iso(now + 12 * 60000) };
await mount();
const first = textOf('pause-left');
await advance(5 * 60000);
const later = textOf('pause-left');
const during = writes;
await advance(8 * 60000);              // the pause ends
out({ first, later, during, writes, paused: html.includes('Paused:') });
""")
    assert result["first"] == ["12m"]
    assert result["later"] == ["7m"]
    assert result["during"] == 0
    assert result["writes"] == 1
    assert result["paused"] is False


def test_two_renders_60_s_apart_skip_the_write_and_move_the_marker(tmp_path):
    result = _run(tmp_path, _SETUP + r"""
const markers = () => timeEls.filter((e) => e.dataset.fmt === 'elapsed');
const before = markers().map((e) => e.style.left);
const nodes = markers();
await advance(60000);
rerenderAccountsView();
await advance(10);
out({ writes, before, after: markers().map((e) => e.style.left),
      sameNodes: markers().every((e, i) => e === nodes[i]) });
""")
    assert result["writes"] == 0
    assert result["sameNodes"] is True
    # The 5h marker moves 1 minute of 300 (0.3 %); the 7d marker less than 0.1 %.
    assert result["after"][0] != result["before"][0]
    assert float(result["after"][0].rstrip("%")) == pytest.approx(
        float(result["before"][0].rstrip("%")) + 100 / 300, abs=0.11)


def test_the_formatter_moves_the_marker_with_the_render_math(tmp_path):
    """The left offset the formatter writes equals the one a fresh render
    draws, at each moment, and the marker hides after the reset passes."""
    result = _run(tmp_path, _SETUP + r"""
const resetMs = new Date(window.jackedState.accounts[0].cached_5h_resets_at).getTime();
const el = timeEls.find((e) => e.dataset.fmt === 'elapsed');
const pairs = [];
for (const back of [4 * 3600000, 3600000, 61000, 1000]) {
    const t = resetMs - back;
    formatTimeElements(content, t);
    const drawn = renderUsageBar(40, iso(resetMs), computeElapsedFraction(iso(resetMs), 18000, t), '5h limit',
                                 { windowSeconds: 18000 });
    pairs.push([el.style.left, /style="left: ([^"]*)"/.exec(drawn)[1], el.style.display || '']);
}
formatTimeElements(content, resetMs + 10);
out({ pairs, after: el.style.display });
""")
    for formatted, drawn, display in result["pairs"]:
        assert formatted == drawn
        assert display == ""
    assert result["after"] == "none", "after the reset the render draws no marker"


def test_the_gate_blanks_only_the_dashboard_marker_offset(tmp_path):
    result = _run(tmp_path, r"""
const compact = renderUsageBar(40, iso(now + 3600000), 0.8, '5h', { compact: true, windowSeconds: 18000 });
const dash = renderUsageBar(40, iso(now + 3600000), 0.8, '5h limit', { windowSeconds: 18000 });
const other = '<div class="elapsed-marker" style="left: 12.0%"></div>';
out({ compactSame: accountsCompareKey(compact) === compact,
      otherSame: accountsCompareKey(other) === other,
      dashBlank: /class="elapsed-marker" style="left: " data-ts="" data-fmt="elapsed"/.test(accountsCompareKey(dash)),
      compactHasTs: compact.includes('data-ts') });
""")
    assert result == {"compactSame": True, "otherSame": True, "dashBlank": True, "compactHasTs": False}


_PATCH_SETUP = _SETUP + r"""
jackedWS.connect();
sockets.forEach((s) => s._serverOpen());
await advance(10);
cards['1'] = fakeCard();               // the card that the patch finds
take();
writes = 0;
const poll = (pct, extra) => serverSend({ type: 'usage_poll_updated',
    payload: { account_id: 1, account_data: Object.assign({ id: 1, cached_usage_5h: pct }, extra || {}) } });
"""


def test_a_usage_patch_then_a_same_data_rerender_does_no_write(tmp_path):
    result = _run(tmp_path, _PATCH_SETUP + r"""
poll(45);
await advance(10);
rerenderAccountsView();
await advance(10);
const viaPoll = writes;
accountRows = [account({ cached_usage_5h: 55 })];
serverSend({ type: 'accounts_usage_changed', payload: { account_ids: [1] } });
await advance(10);
rerenderAccountsView();
await advance(10);
out({ viaPoll, writes });
""")
    assert result == {"viaPoll": 0, "writes": 0}


def test_a_usage_patch_while_the_gate_is_out_of_step_still_writes(tmp_path):
    result = _run(tmp_path, _PATCH_SETUP + r"""
// The state changed with no render: the page shows the old label.
accountRows = [account({ display_name: 'Work' })];
await loadAccounts();
poll(45);
await advance(10);
rerenderAccountsView();
await advance(10);
out({ writes, shown: html.includes('>Work<') });
""")
    assert result == {"writes": 1, "shown": True}


def test_a_patch_then_a_refetch_back_to_the_old_values_writes(tmp_path):
    """The page shows the patched 45 %. A full refetch brings back 40 %: the
    render must write, not skip on the old snapshot."""
    result = _run(tmp_path, _PATCH_SETUP + r"""
poll(45);
await advance(10);
accountRows = [account()];             // 40 %, the values before the patch
await loadAccounts();
rerenderAccountsView();
await advance(10);
out({ writes });
""")
    assert result == {"writes": 1}


def test_a_failed_session_read_at_a_fade_time_sets_the_timer_again(tmp_path):
    result = _run(tmp_path, _FADE_SETUP + r"""
let reads = 0;
loadActiveSessions = async () => { reads++; throw new Error('read failed'); };
await advance(10 * 60000 + 2000);      // the fade time: the read fails
const atFade = reads;
await advance(61000);                  // the timer is still alive: it asks again
out({ atFade, reads });
""", errors=("read failed", "read failed"))
    assert result["atFade"] == 1
    assert result["reads"] == 2


def test_the_timer_fires_once_during_a_bulk_usage_refresh(tmp_path):
    result = _run(tmp_path, r"""
// The token warning threshold is 5 s away.
accountRows = [account({ expires_at: Math.floor(now / 1000) + 3600 + 5 })];
await mount();
let fired = 0;
const realBoundary = onAccountsTimeBoundary;
onAccountsTimeBoundary = (fade) => { fired++; return realBoundary(fade); };
window.jackedState._usageRefreshInProgress = true;
await advance(30000);
const during = fired;
window.jackedState._usageRefreshInProgress = false;
await refreshAndRender();              // the refresh end draws and sets the timer
await advance(10);
out({ during, writes, warning: html.includes('status-dot warning') });
""")
    assert result["during"] == 1
    assert result["writes"] == 1
    assert result["warning"] is True


def test_a_reset_that_passes_is_a_boundary_that_writes_out_the_marker(tmp_path):
    """The formatter only hides a marker after its reset (the compare cannot
    see that), so the reset time must be a boundary whose render writes the
    markup with no marker. This fails if the reset leaves the collector."""
    result = _run(tmp_path, r"""
accountRows = [account({ cached_5h_resets_at: iso(now + 90000) })];
await mount();
const markers = () => timeEls.filter((e) => e.dataset.fmt === 'elapsed');
const before = markers().length;
await advance(80000);
const early = writes;
await advance(20000);                  // the 5h reset passes
out({ before, early, writes, after: markers().length,
      hidden: markers().filter((e) => e.style.display === 'none').length });
""")
    assert result["before"] == 2
    assert result["early"] == 0
    assert result["writes"] == 1, "the reset is a time boundary that writes"
    assert result["after"] == 1, "the written markup has no 5h marker"
    assert result["hidden"] == 0


def test_a_usage_poll_that_also_changes_a_label_does_not_hide_it(tmp_path):
    """The poll payload carries more than usage (display_name, for one). The
    patch draws only the usage parts, so the gate must not take the new
    state's markup: the next accounts_changed writes the label."""
    result = _run(tmp_path, _PATCH_SETUP + r"""
poll(45, { display_name: 'Work' });
await advance(10);
accountRows = [account({ cached_usage_5h: 45, display_name: 'Work' })];
serverSend({ type: 'accounts_changed', payload: {} });
await advance(10);
out({ writes, shown: html.includes('>Work<') });
""")
    assert result == {"writes": 1, "shown": True}


def test_a_bulk_progress_payload_that_changes_validation_writes_on_the_final_render(tmp_path):
    result = _run(tmp_path, _PATCH_SETUP + r"""
const patches = [];
const realPatch = _usageUpdateCardDOM;
_usageUpdateCardDOM = (card, data) => { const ok = realPatch(card, data); patches.push(ok); return ok; };
window.jackedState._usageRefreshInProgress = true;
const full = account({ cached_usage_5h: 50, validation_status: 'invalid', last_error: 'token revoked' });
serverSend({ type: 'usage_refresh_progress',
             payload: { account_id: 1, status: 'done', account_data: full } });
await advance(10);
window.jackedState._usageRefreshInProgress = false;
accountRows = [full];
await refreshAndRender();              // the final render of the bulk refresh
await advance(10);
out({ writes, patches, shown: html.includes('token revoked') });
""")
    # The patch ran and returned true (it replaced every part it owns), and
    # the final render shows the new status.
    assert result == {"writes": 1, "patches": [True], "shown": True}


def test_a_card_missing_its_usage_container_gets_no_sync(tmp_path):
    result = _run(tmp_path, _PATCH_SETUP + r"""
cards['1'] = fakeCard(['usage']);
poll(45);
await advance(10);
rerenderAccountsView();
await advance(10);
out({ writes });
""")
    assert result == {"writes": 1}, "the patch drew no bars: the next render writes"


def test_a_plan_that_goes_from_an_object_to_null_writes(tmp_path):
    """The patch redraws the plan label only for a plan object, so a plan
    that becomes null is an undrawn change: the next render writes."""
    result = _run(tmp_path, _PATCH_SETUP + r"""
poll(40, { plan: null });
await advance(10);
rerenderAccountsView();
await advance(10);
out({ writes });
""")
    assert result == {"writes": 1}
