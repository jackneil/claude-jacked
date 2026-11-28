"""Each push event makes the page refetch its endpoint, and the poll runs only
while the socket is closed.

The web UI is plain browser JS with no bundler, so these tests drive ``node``
from pytest. One eval loads the real scripts of SOURCES in one scope, as the
browser loads them into one global scope. The harness gives them a fake
``WebSocket``, a fake clock (``setTimeout`` and ``setInterval``), a minimal
DOM and a ``fetch`` that records each path. ``#content`` counts each
``innerHTML`` write, which is one rebuild of the view. Skipped when node is
not on PATH.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

WEB_JS = Path(__file__).resolve().parents[2] / "jacked" / "data" / "web" / "js"
SOURCES = [
    WEB_JS / "app.js",
    WEB_JS / "accounts-gate.js",
    WEB_JS / "components" / "auto-swap.js",
    WEB_JS / "components" / "auto-swap-pause.js",
    WEB_JS / "components" / "account-actions.js",
    WEB_JS / "websocket.js",
    WEB_JS / "account-push.js",
    WEB_JS / "usage-card-patch.js",
]

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")

ACCOUNTS = "/api/auth/accounts?include_inactive=true"
SESSIONS = "/api/auth/session-states?staleness=60"
CREDENTIAL = "/api/auth/active-credential"
SWAP_LOG = "/api/settings/swap-log?limit=20"
DECISION_LOG = "/api/settings/decision-log?limit=100&action=swap&action=manual_switch"
POLL_PATHS = {ACCOUNTS, SESSIONS, CREDENTIAL}

# eval is safe here: it only executes first-party source checked into this
# repo, and it is the only way to load non-module browser scripts in node.
_HARNESS = r"""
const fs = require('fs');
const realSetImmediate = setImmediate;

// Every error that a timer callback, an event handler or a promise throws.
// The page code catches handler errors and logs them, so the harness reads
// console.error too. _run() fails a test whose list is not the expected one.
const errors = [];
const noteError = (e) => errors.push(String((e && e.stack) || e).split('\n')[0]);
process.on('unhandledRejection', noteError);

// Fake clock: timer callbacks run only when the test advances time.
let now = 0;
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
const intervalCount = () => [...timers.values()].filter((t) => t.every > 0).length;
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

// Fake WebSocket, as in test_web_js_websocket_single_socket.py.
const sockets = [];
class FakeWebSocket {
    constructor(url) {
        this.readyState = FakeWebSocket.CONNECTING;
        sockets.push(this);
    }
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
    _serverDrop() {
        if (this.readyState === FakeWebSocket.CLOSED) return;
        this.readyState = FakeWebSocket.CLOSED;
        if (this.onclose) this.onclose({ type: 'close' });
    }
}
FakeWebSocket.CONNECTING = 0;
FakeWebSocket.OPEN = 1;
FakeWebSocket.CLOSING = 2;
FakeWebSocket.CLOSED = 3;
global.WebSocket = FakeWebSocket;
const serverAcceptAll = () => sockets.forEach((s) => s._serverOpen());
const serverSend = (obj) => sockets.forEach((s) => s._serverMessage(obj));
const serverDropAll = () => sockets.forEach((s) => s._serverDrop());

// A minimal DOM.
const elements = {};
function makeEl(id) {
    const el = {
        id, children: [], dataset: {}, style: {}, value: '',
        classList: { add() {}, remove() {}, contains: () => false, toggle() {} },
        appendChild(child) { this.children.push(child); return child; },
        prepend(child) { this.children.unshift(child); },
        remove() {}, setAttribute() {}, addEventListener() {},
        querySelector: () => null, querySelectorAll: () => [],
        get childNodes() { return this.children; },
        set textContent(v) { this.children = []; this._text = v; },
        get textContent() { return this._text || ''; },
        innerHTML: '',
    };
    if (id) elements[id] = el;
    return el;
}
let rebuilds = 0;
const content = makeEl('content');
Object.defineProperty(content, 'innerHTML', {
    get: () => '', set: () => { rebuilds++; },
});
makeEl('swap-history-container');
makeEl('decision-log-container');
const toasts = makeEl('toast-container');
// Account cards, found by data-account-id as the page finds them.
const cards = {};
const docListeners = {};
global.document = {
    visibilityState: 'visible',
    addEventListener: (type, fn) => { (docListeners[type] = docListeners[type] || []).push(fn); },
    getElementById: (id) => elements[id] || null,
    querySelector: (sel) => {
        const m = /^\[data-account-id="(\d+)"\]$/.exec(sel);
        return m ? (cards[m[1]] || null) : null;
    },
    querySelectorAll: () => [],
    createElement: () => makeEl(null),
    body: makeEl('body'),
};
global.localStorage = { getItem: () => null, setItem() {}, removeItem() {} };
global.window = {
    location: { hash: '#accounts' },
    addEventListener() {},
    innerWidth: 1280,
};
global.location = { protocol: 'http:', host: 'dashboard.test' };
global.escapeHtml = (s) => String(s == null ? '' : s);
// The account card renderer (accounts.js) is not under test. Each call
// returns new markup, so each render through the gate writes #content: these
// tests count the renders that an event causes. The gate itself is in
// test_web_js_accounts_rerender_gate.py.
let renderSeq = 0;
global.renderAccounts = () => '<div>' + (++renderSeq) + '</div>';
console.log = () => {};
console.warn = () => {};
console.error = (...args) => noteError(args.map((a) => (a && a.stack) ? String(a.stack).split('\n')[0] : String(a)).join(' '));

// fetch records each path and answers with an empty value of its shape.
// A test can set the account list that /api/auth/accounts answers.
let accountRows = [];
const fetches = [];
// A test can hold the switch POST open: set holdUse to a promise.
let holdUse = null;
global.fetch = async (path) => {
    fetches.push(path);
    if (holdUse && path.endsWith('/use')) await holdUse;
    let body = {};
    if (path.startsWith('/api/auth/accounts')) body = accountRows;
    else if (path.startsWith('/api/auth/session-states')) body = { sessions: [], desired_global: null };
    else if (path.startsWith('/api/auth/active-credential')) body = { account_id: 1, allow_credential_activation: true };
    else if (path.startsWith('/api/settings/swap-log')) body = { swaps: [], swaps_last_24h: 0 };
    else if (path.startsWith('/api/settings/decision-log')) body = [];
    return { ok: true, status: 200, json: async () => body };
};

eval(__SOURCES__ + '\n;globalThis.jackedWS = jackedWS;'
    + '\n;bindAccountEvents = function () {}; bindAutoSwapEvents = function () {};'
    // The one-second time-value tick is not a poll: it reads nothing.
    + '\n;_startCheckCountdown = function () {};');
const window_ = window;
window_.jackedState.sessionStalenessMs = 3600000;

const out = (o) => process.stdout.write('\n' + JSON.stringify(Object.assign({}, o, { __errors: errors })) + '\n');
const take = () => fetches.splice(0, fetches.length);
// Advance the clock while the server sends its keepalive ping every 30 s,
// as jacked/api/main.py does, so the silence watchdog keeps the socket.
async function advanceLive(ms) {
    for (let left = ms; left > 0; left -= 30000) {
        await advance(Math.min(30000, left));
        serverSend({ type: 'ping' });
    }
}
// Open the socket, let the open refresh finish, and clear the counts.
async function openSocket() {
    jackedWS.connect();
    serverAcceptAll();
    await advance(10);
    take();
    rebuilds = 0;
}
(async () => {
__SNIPPET__
})().catch((e) => { process.stderr.write(String(e && e.stack || e)); process.exit(1); });
"""


def _run(tmp_path, snippet, errors=()):
    """Run a snippet. It fails when the page threw or logged an error that
    is not in ``errors`` (substrings, in order)."""
    sources = "\n;\n".join(p.read_text(encoding="utf-8") for p in SOURCES)
    program = _HARNESS.replace("__SOURCES__", json.dumps(sources)).replace("__SNIPPET__", snippet)
    script = tmp_path / "push_harness.js"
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


def _deliver(tmp_path, event, payload=None):
    return _run(tmp_path, f"""
await openSocket();
serverSend({{ type: {json.dumps(event)}, payload: {json.dumps(payload or {})} }});
await advance(10);
out({{ fetches: take(), rebuilds }});
""")


# Each event: the endpoints that it must refetch, and whether it renders the
# accounts view (a render keeps the drawn swap log and decision log).
INVENTORY = {
    "accounts_changed": ({ACCOUNTS, CREDENTIAL}, True),
    "credentials_changed": ({CREDENTIAL, ACCOUNTS, SESSIONS}, True),
    "remote_access_changed": ({CREDENTIAL}, True),
    "sessions_changed": ({SESSIONS, ACCOUNTS}, True),
    "swap_log_changed": ({SWAP_LOG}, False),
    "decision_log_entry": ({DECISION_LOG}, False),
}


@pytest.mark.parametrize("event", sorted(INVENTORY))
def test_each_event_makes_the_page_refetch_its_endpoint(tmp_path, event):
    expected, rebuilds = INVENTORY[event]
    result = _deliver(tmp_path, event)
    fetched = set(result["fetches"])
    assert expected <= fetched, result
    assert result["rebuilds"] == (1 if rebuilds else 0), result
    if not rebuilds:
        assert fetched == expected, result


def test_a_usage_poll_update_patches_in_place_with_no_fetch(tmp_path):
    result = _deliver(
        tmp_path, "usage_poll_updated",
        {"account_id": 1, "account_data": {"id": 1, "cached_usage_5h": 10}},
    )
    assert result == {"fetches": [], "rebuilds": 0}


def test_credentials_changed_keeps_the_view_and_does_not_rebuild_the_route(tmp_path):
    """The handler re-renders through rerenderAccountsView (which keeps the
    open menu, the OAuth banner and typed text), not through renderRoute."""
    result = _run(tmp_path, r"""
await openSocket();
let routes = 0;
const realRender = renderRoute;
renderRoute = (...a) => { routes++; return realRender(...a); };
serverSend({ type: 'credentials_changed', payload: {} });
await advance(10);
out({ routes, rebuilds });
""")
    assert result == {"routes": 0, "rebuilds": 1}


def test_a_swap_write_reloads_the_swap_log_without_a_view_rebuild(tmp_path):
    result = _run(tmp_path, r"""
await openSocket();
const box = document.getElementById('swap-history-container');
box.children = [];
serverSend({ type: 'swap_log_changed', payload: {} });
await advance(10);
out({ fetches: take(), rebuilds, drawn: box.children.length });
""")
    assert result == {"fetches": [SWAP_LOG], "rebuilds": 0, "drawn": 1}


def test_a_swap_event_off_the_accounts_view_fetches_nothing(tmp_path):
    result = _run(tmp_path, r"""
await openSocket();
delete elements['swap-history-container'];
serverSend({ type: 'swap_log_changed', payload: {} });
await advance(10);
out({ fetches: take() });
""")
    assert result == {"fetches": []}


def test_no_poll_runs_while_the_socket_is_open(tmp_path):
    result = _run(tmp_path, r"""
startPolling();            // the page starts the poll before the socket opens
await openSocket();
const afterOpen = intervalCount();
startPolling();            // a later caller cannot start it while open
const afterCall = intervalCount();
await advanceLive(30 * 60 * 1000);
out({ afterOpen, afterCall, fetches: take(), rebuilds });
""")
    assert result["afterOpen"] == 0
    assert result["afterCall"] == 0
    assert result["fetches"] == []
    assert result["rebuilds"] == 0


def test_the_poll_runs_while_the_socket_is_closed(tmp_path):
    result = _run(tmp_path, r"""
await openSocket();
serverDropAll();
await advance(10);
const intervals = intervalCount();
take();
// The page reconnects with backoff; the server stays down for 95 s.

for (let i = 0; i < 95; i++) await advance(1000);
const closedFetches = take();
serverAcceptAll();
await advance(10);
take();
await advanceLive(10 * 60 * 1000);
out({ intervals, closedFetches, openFetches: take(), intervalsAfter: intervalCount() });
""")
    assert result["intervals"] == 1
    polled = [p for p in result["closedFetches"] if p in POLL_PATHS]
    # Three 30 s ticks in 95 s, each one reads the three values.
    assert sorted(polled) == sorted(list(POLL_PATHS) * 3), result
    # The logs have only socket events: each tick reads them too.
    assert result["closedFetches"].count(SWAP_LOG) == 3, result
    assert result["closedFetches"].count(DECISION_LOG) == 3, result
    assert result["openFetches"] == []
    assert result["intervalsAfter"] == 0


def test_a_tick_after_the_socket_opened_stops_the_poll(tmp_path):
    """The socket can open between two ticks: the tick then polls nothing."""
    result = _run(tmp_path, r"""
startPolling();
jackedWS.connect();
const ws = jackedWS.ws;
// Open the socket with no onopen, as if the open event were still queued.
ws.readyState = WebSocket.OPEN;
await advance(30000);
out({ fetches: take().filter((p) => p !== '/api/version'), intervals: intervalCount() });
""")
    assert result == {"fetches": [], "intervals": 0}


_USAGE_SETUP = r"""
await openSocket();
accountRows = [{ id: 1, cached_usage_5h: 20, usage: { per_model: {} } },
               { id: 2, cached_usage_5h: 5, usage: { per_model: {} } }];
await loadAccounts();
cards['1'] = makeEl(null);
cards['2'] = makeEl(null);
const patched = [];
_usageUpdateCardDOM = (card, acct) => { patched.push([acct.id, acct.cached_usage_5h]); };
take();
rebuilds = 0;
"""


def test_a_usage_only_event_fetches_once_and_patches_with_no_rebuild(tmp_path):
    result = _run(tmp_path, _USAGE_SETUP + r"""
accountRows = [{ id: 1, cached_usage_5h: 55, usage: { per_model: {} } },
               { id: 2, cached_usage_5h: 5, usage: { per_model: {} } }];
serverSend({ type: 'accounts_usage_changed', payload: { account_ids: [1] } });
await advance(10);
out({ fetches: take(), rebuilds, patched });
""")
    assert result == {"fetches": [ACCOUNTS], "rebuilds": 0, "patched": [[1, 55]]}


def test_a_usage_change_that_adds_a_block_badge_rebuilds(tmp_path):
    """The usage block badge is outside the in-place patch: the card rebuilds."""
    result = _run(tmp_path, _USAGE_SETUP + r"""
global.renderUsageBlockBadge = (a) => (a.usage_block ? 'blocked' : '');
renderUsageBlockBadge = global.renderUsageBlockBadge;
accountRows = [{ id: 1, cached_usage_5h: 100, usage_block: { reason: 'limit_reached' },
                 usage: { per_model: {} } },
               { id: 2, cached_usage_5h: 5, usage: { per_model: {} } }];
serverSend({ type: 'accounts_usage_changed', payload: { account_ids: [1] } });
await advance(10);
out({ rebuilds, patched });
""")
    assert result == {"rebuilds": 1, "patched": []}


def test_the_page_own_switch_shows_no_credentials_notice(tmp_path):
    result = _run(tmp_path, r"""
await openSocket();
await requestSwitch(1, 'a@example.test', { actionId: 'a', operationId: 'o', pageSessionId: 'p' });
toasts.children = [];
serverSend({ type: 'credentials_changed', payload: {} });
await advance(10);
out({ toasts: toasts.children.length, rebuilds });
""")
    assert result["toasts"] == 0
    assert result["rebuilds"] == 1


def test_an_auto_swap_then_credentials_changed_shows_no_notice(tmp_path):
    result = _run(tmp_path, r"""
await openSocket();
serverSend({ type: 'auto_swap_triggered', payload: { to_account_id: 1, to_label: 'A' } });
await advance(10);
toasts.children = [];
serverSend({ type: 'credentials_changed', payload: {} });
await advance(10);
out({ toasts: toasts.children.length });
""")
    assert result == {"toasts": 0}


def test_an_unexpected_credentials_change_shows_the_notice(tmp_path):
    result = _run(tmp_path, r"""
await openSocket();
// A switch to account 2 was expected; the credential moved to account 1.
noteExpectedCredential(2);
serverSend({ type: 'credentials_changed', payload: {} });
await advance(10);
const wrongTarget = toasts.children.length;
toasts.children = [];
// The page's own switch to account 1, but the change lands after 30 s.
noteExpectedCredential(1);
await advanceLive(31000);
serverSend({ type: 'credentials_changed', payload: {} });
await advance(10);
out({ wrongTarget, late: toasts.children.length });
""")
    assert result == {"wrongTarget": 1, "late": 1}


def test_a_silent_socket_with_a_hung_handshake_starts_the_poll(tmp_path):
    """Open, then 75 s of silence: the watchdog replaces the socket. The new
    handshake hangs for 10 s: the open deadline retires it, and the poll starts."""
    result = _run(tmp_path, r"""
await openSocket();
const first = jackedWS.ws;
await advance(75000);                 // no ping: the watchdog fires
const replaced = jackedWS.ws !== first && jackedWS.ws.readyState === WebSocket.CONNECTING;
const intervalsWhileConnecting = intervalCount();
await advance(10000);                 // the handshake never finishes
const intervalsAfterDeadline = intervalCount();
take();
await advance(30000);
out({ replaced, intervalsWhileConnecting, intervalsAfterDeadline,
      polled: take().filter((p) => p === '/api/auth/accounts?include_inactive=true'
          || p === '/api/auth/session-states?staleness=60'
          || p === '/api/auth/active-credential').sort() });
""")
    assert result["replaced"] is True
    assert result["intervalsWhileConnecting"] == 0
    assert result["intervalsAfterDeadline"] == 1
    assert result["polled"] == sorted(POLL_PATHS)


def test_a_credentials_change_before_the_switch_answers_shows_no_notice(tmp_path):
    """The observer can send credentials_changed between the commit and the
    HTTP response: the page notes its target before it asks."""
    result = _run(tmp_path, r"""
await openSocket();
let release;
holdUse = new Promise((resolve) => { release = resolve; });
const switching = requestSwitch(1, 'a@example.test',
    { actionId: 'a', operationId: 'o', pageSessionId: 'p' });
await advance(10);
toasts.children = [];
serverSend({ type: 'credentials_changed', payload: {} });
await advance(10);
const beforeAnswer = toasts.children.length;
release();
await switching;
out({ beforeAnswer });
""")
    assert result == {"beforeAnswer": 0}


@pytest.mark.parametrize(
    "before, after",
    [
        ("{ per_model: { opus: { utilization: 10 } } }", "{ per_model: {} }"),
        ("{ per_model: {} }", "{ per_model: { opus: { utilization: 10 } } }"),
        ("{ per_model: {}, extra_usage: { is_enabled: false } }",
         "{ per_model: {}, extra_usage: { is_enabled: true } }"),
        ("{ per_model: {}, extra_usage: { is_enabled: true } }",
         "{ per_model: {}, extra_usage: { is_enabled: false } }"),
    ],
    ids=["per-model-empties", "per-model-returns", "extra-usage-on", "extra-usage-off"],
)
def test_a_usage_change_that_adds_or_removes_the_details_rebuilds(tmp_path, before, after):
    result = _run(tmp_path, _USAGE_SETUP + f"""
accountRows = [{{ id: 1, cached_usage_5h: 20, usage: {before} }}];
await loadAccounts();
rebuilds = 0;
accountRows = [{{ id: 1, cached_usage_5h: 30, usage: {after} }}];
serverSend({{ type: 'accounts_usage_changed', payload: {{ account_ids: [1] }} }});
await advance(10);
out({{ rebuilds, patched }});
""")
    assert result == {"rebuilds": 1, "patched": []}


def test_a_usage_change_patches_the_per_model_list_and_keeps_it_open(tmp_path):
    result = _run(tmp_path, _USAGE_SETUP + r"""
global.renderPerModelBars = (u) => 'models:' + u.per_model.opus.utilization;
global.renderExtraUsageCredits = () => '';
const details = makeEl(null);
details.expanded = true;          // the user opened the section
details.innerHTML = 'models:10';
cards['1'].querySelector = (sel) =>
    (sel === '.account-details[data-details-id="1"]' ? details : null);
accountRows = [{ id: 1, cached_usage_5h: 20, usage: { per_model: { opus: { utilization: 10 } } } }];
await loadAccounts();
rebuilds = 0;
accountRows = [{ id: 1, cached_usage_5h: 30, usage: { per_model: { opus: { utilization: 40 } } } }];
serverSend({ type: 'accounts_usage_changed', payload: { account_ids: [1] } });
await advance(10);
const node = cards['1'].querySelector('.account-details[data-details-id="1"]');
out({ rebuilds, patched, html: details.innerHTML, sameNode: node === details,
      open: details.expanded });
""")
    assert result == {"rebuilds": 0, "patched": [[1, 30]], "html": "models:40",
                      "sameNode": True, "open": True}
